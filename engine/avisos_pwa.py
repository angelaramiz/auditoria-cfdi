"""Avisos en tiempo real para la PWA de aprobaciones (móvil de confianza).

Canal en memoria por proceso: la PWA escucha por Server-Sent Events las
solicitudes de acceso al escritorio de su cuenta y servicio, sin depender del
código QR. La cola de pendientes permite además recuperar las solicitudes
abiertas si la PWA se abrió después del aviso o perdió la conexión; el pase de
eventos es temporal y solo vive en memoria.

Cada proceso de la API mantiene su propio canal (en Render hay un proceso por
servicio con el worker en hilo). Si el proceso se reinicia, las solicitudes ya
creadas siguen valiendo por su enlace/QR y vencen solas en 5 minutos.
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from datetime import datetime, timezone

PASE_TTL_SEGUNDOS = 600.0
LATIDO_SEGUNDOS = 15.0
MAX_PENDIENTES = 20
MAX_SUSCRIPTORES = 20


class Suscriptor:
    """Cola de eventos de un cliente SSE conectado."""

    __slots__ = ("cuenta_id", "servicio", "bucle", "cola", "vivo")

    def __init__(self, cuenta_id: str, servicio: str, bucle: asyncio.AbstractEventLoop):
        self.cuenta_id = cuenta_id
        self.servicio = servicio
        self.bucle = bucle
        self.cola: asyncio.Queue = asyncio.Queue(maxsize=50)
        self.vivo = True


_lock = threading.Lock()
_suscriptores: dict[tuple[str, str], list[Suscriptor]] = {}
_pendientes: dict[tuple[str, str], dict[str, dict]] = {}
_pases: dict[str, dict] = {}


def _clave(cuenta_id: object, servicio: object) -> tuple[str, str]:
    return (str(cuenta_id), str(servicio or ""))


def _a_epoch(iso: object) -> float:
    """Convierte una fecha ISO a segundos epoch; si no se puede, vence en 5 min."""
    texto = str(iso or "").strip()
    if texto.endswith("Z"):
        texto = texto[:-1] + "+00:00"
    try:
        fecha = datetime.fromisoformat(texto)
    except ValueError:
        return time.time() + 300.0
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.timestamp()


def _limpiar_pendientes(clave: tuple[str, str], ahora: float | None = None) -> dict[str, dict]:
    ahora = time.time() if ahora is None else ahora
    pendientes = _pendientes.get(clave)
    if not pendientes:
        return {}
    for codigo, evento in list(pendientes.items()):
        if float(evento.get("_expira_ts") or 0) <= ahora:
            pendientes.pop(codigo, None)
    if not pendientes:
        _pendientes.pop(clave, None)
    return pendientes


def _publico(evento: dict) -> dict:
    return {k: v for k, v in evento.items() if not k.startswith("_")}


def _poner(suscriptor: Suscriptor, mensaje: dict) -> None:
    if not suscriptor.vivo:
        return
    cola = suscriptor.cola
    try:
        cola.put_nowait(mensaje)
    except asyncio.QueueFull:
        try:
            cola.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            cola.put_nowait(mensaje)
        except asyncio.QueueFull:
            pass


def _enviar(suscriptor: Suscriptor, mensaje: dict) -> None:
    try:
        suscriptor.bucle.call_soon_threadsafe(_poner, suscriptor, mensaje)
    except RuntimeError:
        # El bucle del cliente ya se cerró (pestaña cerrada): se descarta.
        suscriptor.vivo = False


def _difundir(destinos: list[Suscriptor], mensaje: dict) -> None:
    for suscriptor in destinos:
        _enviar(suscriptor, mensaje)


def publicar_solicitud(
    cuenta_id: object,
    servicio: str,
    *,
    codigo: str,
    solicitud_id: object,
    nombre_equipo: str | None,
    expira_en: object,
    metodo: str = "movil",
    origen: str = "login",
    cuenta: dict | None = None,
) -> dict | None:
    """Registra una solicitud de acceso al escritorio y avisa a las PWAs abiertas."""
    if not cuenta_id or not codigo:
        return None
    clave = _clave(cuenta_id, servicio)
    ahora = time.time()
    cuenta = cuenta or {}
    evento = {
        "tipo": "solicitud_escritorio",
        "codigo": str(codigo),
        "solicitud_id": str(solicitud_id),
        "metodo": metodo,
        "origen": origen,
        "nombre_equipo": (nombre_equipo or "").strip()[:120],
        "servicio": str(servicio),
        "expira_en": str(expira_en),
        "cuenta": {
            "nombre": (cuenta.get("nombre") or "")[:200],
            "email": (cuenta.get("email") or "")[:320],
        },
        "_expira_ts": _a_epoch(expira_en),
    }
    with _lock:
        _limpiar_pendientes(clave, ahora)
        pendientes = _pendientes.setdefault(clave, {})
        if len(pendientes) >= MAX_PENDIENTES and evento["codigo"] not in pendientes:
            mas_viejo = min(pendientes, key=lambda c: pendientes[c].get("_expira_ts", 0))
            pendientes.pop(mas_viejo, None)
        pendientes[evento["codigo"]] = evento
        destinos = list(_suscriptores.get(clave, ()))
    publico = _publico(evento)
    _difundir(destinos, {"evento": "solicitud", "datos": publico})
    return publico


def resolver_solicitud(codigo: str, cuenta_id: object | None = None, servicio: str | None = None) -> None:
    """Quita una solicitud ya aprobada o cancelada y avisa a las PWAs."""
    if not codigo:
        return
    destino = {"evento": "resuelta", "datos": {"codigo": str(codigo)}}
    with _lock:
        if cuenta_id and servicio:
            claves = [_clave(cuenta_id, servicio)]
        else:
            claves = list(_pendientes.keys())
        pases = []
        for clave in claves:
            pendientes = _limpiar_pendientes(clave)
            evento = pendientes.pop(codigo, None)
            if not pendientes:
                _pendientes.pop(clave, None)
            for suscriptor in _suscriptores.get(clave, ()):
                pases.append(suscriptor)
            if evento is not None:
                destino["datos"]["solicitud_id"] = evento.get("solicitud_id")
                destino["datos"]["servicio"] = evento.get("servicio")
    _difundir(pases, destino)


def pendientes(cuenta_id: object, servicio: str) -> list[dict]:
    """Solicitudes abiertas de la cuenta y servicio, de la que vence antes a la que más."""
    clave = _clave(cuenta_id, servicio)
    with _lock:
        lista = list(_limpiar_pendientes(clave).values())
    lista.sort(key=lambda e: (e.get("_expira_ts") or 0, e.get("solicitud_id") or ""))
    return [_publico(e) for e in lista]


def suscribir(cuenta_id: object, servicio: str, bucle: asyncio.AbstractEventLoop) -> Suscriptor:
    """Da de alta un oyente SSE para la cuenta y servicio en el bucle indicado."""
    clave = _clave(cuenta_id, servicio)
    suscriptor = Suscriptor(clave[0], clave[1], bucle)
    with _lock:
        lista = _suscriptores.setdefault(clave, [])
        while len(lista) >= MAX_SUSCRIPTORES:
            viejo = lista.pop(0)
            viejo.vivo = False
        if not lista:
            _suscriptores[clave] = lista
        lista.append(suscriptor)
    return suscriptor


def cancelar(suscriptor: Suscriptor) -> None:
    suscriptor.vivo = False
    clave = _clave(suscriptor.cuenta_id, suscriptor.servicio)
    with _lock:
        lista = _suscriptores.get(clave)
        if lista and suscriptor in lista:
            lista.remove(suscriptor)
        if lista == []:
            _suscriptores.pop(clave, None)


def crear_pase(cuenta_id: object, servicio: str) -> dict:
    """Pase temporal (en memoria) para abrir el canal SSE sin exponer la sesión."""
    token = secrets.token_urlsafe(32)
    ahora = time.time()
    expira = ahora + PASE_TTL_SEGUNDOS
    with _lock:
        for pase, datos in list(_pases.items()):
            if datos["expira_ts"] <= ahora:
                _pases.pop(pase, None)
        _pases[token] = {
            "cuenta_id": str(cuenta_id),
            "servicio": str(servicio),
            "expira_ts": expira,
        }
    return {
        "pase": token,
        "expira_en": datetime.fromtimestamp(expira, timezone.utc).isoformat(),
        "segundos": int(PASE_TTL_SEGUNDOS),
    }


def resolver_pase(token: str | None) -> dict | None:
    ahora = time.time()
    with _lock:
        datos = _pases.get(token or "")
        if not datos:
            return None
        if datos["expira_ts"] <= ahora:
            _pases.pop(token or "", None)
            return None
        return {"cuenta_id": datos["cuenta_id"], "servicio": datos["servicio"], "expira_en": datos["expira_ts"]}


def limpiar() -> None:
    """Vacía el canal completo (solo pruebas)."""
    with _lock:
        for lista in _suscriptores.values():
            for suscriptor in lista:
                suscriptor.vivo = False
        _suscriptores.clear()
        _pendientes.clear()
        _pases.clear()
