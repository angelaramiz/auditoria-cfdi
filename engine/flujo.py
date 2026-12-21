"""Flujo en tiempo real, responsables y avisos por correo de Auditoría CFDI.

El worker registra cada etapa real de una factura en ``flujo_eventos`` para que
el escritorio dibuje su recorrido por los nodos. Cuando la auditoría encuentra
hallazgos, aquí se decide qué área responsable debe atenderlos, se redacta el
aviso y se guarda en ``flujo_avisos``. El despachador del worker lo envía por SMTP o por la API HTTPS de Resend o
Brevo y deja rastro de intentos, entregas y errores.

Auditoría es quien opera el sistema y firma los avisos; los destinatarios son
las siete áreas responsables configuradas por empresa.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import smtplib
import ssl
import sys
import threading
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape as _html_escape
from typing import Any

import psycopg
from psycopg.rows import dict_row

import red_segura
from boveda import cifrar_secreto, descifrar_secreto

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
PROVEEDORES_CORREO = ("smtp", "resend", "brevo")
PROVEEDORES_HTTPS: dict[str, dict[str, object]] = {
    "resend": {
        "nombre": "Resend",
        "host": "api.resend.com",
        "puerto": 443,
        "url": "https://api.resend.com/emails",
        "variable_clave": "AUDITORIA_RESEND_API_KEY",
    },
    "brevo": {
        "nombre": "Brevo",
        "host": "api.brevo.com",
        "puerto": 443,
        "url": "https://api.brevo.com/v3/smtp/email",
        "variable_clave": "AUDITORIA_BREVO_API_KEY",
    },
}
AVISOS_POR_PAQUETE_DEFECTO = 25
AVISOS_POR_PAQUETE_MAX = 100
ETAPAS = ("recepcion", "lectura", "g1", "g2", "g3", "g4", "g5", "g6", "dictamen")
NOMBRES_GATE = {
    "g1": "G1 · Integridad",
    "g2": "G2 · Vigencia",
    "g3": "G3 · Cuadre aritmético",
    "g4": "G4 · Conciliación y complementos",
    "g5": "G5 · Categorización",
    "g6": "G6 · Pre-flight",
}

# Directorio inicial. Las direcciones son de ejemplo (.example.mx): el panel
# permite reemplazarlas por los correos reales de cada empresa. El despachador
# nunca manda correo a dominios de ejemplo, aunque estén guardados.
DIRECTORIO_BASE: dict[str, dict[str, str]] = {
    "proveedor": {
        "nombre": "Proveedor",
        "email": "proveedor@frigorificobajio.example.mx",
        "descripcion": "Corrige, aclara o sustituye el CFDI",
    },
    "fiscalista": {
        "nombre": "Fiscalista",
        "email": "fiscalista@frigorificobajio.example.mx",
        "descripcion": "Dudas fiscales, clasificación y datos contables",
    },
    "tesoreria": {
        "nombre": "Tesorería",
        "email": "tesoreria@frigorificobajio.example.mx",
        "descripcion": "Pagos, complementos de pago y conciliación",
    },
    "compras": {
        "nombre": "Compras",
        "email": "compras@frigorificobajio.example.mx",
        "descripcion": "Órdenes de compra, cotizaciones y diferencias con el proveedor",
    },
    "rh": {
        "nombre": "RH",
        "email": "rh@frigorificobajio.example.mx",
        "descripcion": "Nómina y asuntos de personal",
    },
    "direccion": {
        "nombre": "Dirección",
        "email": "direccion@frigorificobajio.example.mx",
        "descripcion": "Aprobaciones y diferencias que requieren autorización",
    },
    "logistica": {
        "nombre": "Logística / Almacén",
        "email": "logistica@frigorificobajio.example.mx",
        "descripcion": "Entradas de mercancía, Carta Porte y resguardos",
    },
}
ROLES_ORDEN = tuple(DIRECTORIO_BASE)
ROLES_VALIDOS = set(ROLES_ORDEN)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ErrorFlujo(Exception):
    """Error de flujo con mensaje claro para la persona y código HTTP sugerido."""

    def __init__(self, mensaje: str, status: int = 400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status


class ErrorCorreoHTTPS(Exception):
    """Falla devuelta por la API HTTPS del proveedor de correo."""

    def __init__(self, status: int, detalle: str, proveedor: str, *, reintento_en: int | None = None):
        super().__init__(detalle)
        self.status = status
        self.detalle = detalle
        self.proveedor = proveedor
        self.reintento_en = reintento_en


def _env_bool(nombre: str, por_omision: bool = False) -> bool:
    valor = os.environ.get(nombre)
    if valor is None:
        return por_omision
    return valor.strip().lower() in ("1", "true", "si", "sí", "yes", "on")


def _segundos_retry_after(valor: Any) -> int | None:
    """Interpreta Retry-After en segundos o fecha HTTP y lo acota a 24 horas."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    if texto.isdigit():
        return max(1, min(int(texto), 86400))
    try:
        from email.utils import parsedate_to_datetime

        fecha = parsedate_to_datetime(texto)
        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=timezone.utc)
        segundos = int((fecha - datetime.now(timezone.utc)).total_seconds())
        return max(1, min(segundos, 86400))
    except (TypeError, ValueError, OverflowError):
        return None


# ---------------------------------------------------------------------------
# Directorio y reglas de responsables
# ---------------------------------------------------------------------------

def validar_email(valor: str) -> str:
    email = (valor or "").strip().lower()
    if not email or len(email) > 254 or "\n" in email or "\r" in email or not _EMAIL_RE.match(email):
        raise ErrorFlujo("El correo del responsable no tiene un formato válido.")
    return email


def es_email_de_ejemplo(valor: str) -> bool:
    """True para direcciones reservadas o de ejemplo que no deben recibir correo."""
    email = (valor or "").strip().lower()
    if "@" not in email:
        return False
    dominio = email.rsplit("@", 1)[1].rstrip(".")
    etiquetas = [etiqueta for etiqueta in dominio.split(".") if etiqueta]
    if not etiquetas:
        return True
    if any(etiqueta in {"example", "invalid", "localhost"} for etiqueta in etiquetas):
        return True
    if etiquetas[-1] in {"test", "localhost", "invalid", "example"}:
        return True
    return False


def es_host_local(host: str | None) -> bool:
    """True solo para un servidor SMTP en loopback (sandbox local de pruebas).

    Las direcciones .example.mx siguen bloqueadas en cualquier servidor real.
    Solo se permiten cuando el envío se queda en la misma máquina (127.0.0.1,
    ::1 o localhost), donde un buzón sandbox puede recibirlas sin salir a
    internet. Así el panel sirve para probar el ciclo completo sin riesgo de
    mandar correo a direcciones reservadas.
    """
    valor = (host or "").strip().lower()
    if valor.startswith("[") and valor.endswith("]"):
        valor = valor[1:-1]
    if not valor:
        return False
    if valor == "localhost" or valor.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(valor).is_loopback
    except ValueError:
        return False


def _filas_dict(cursor) -> list[dict]:
    filas = cursor.fetchall()
    if not filas:
        return []
    if isinstance(filas[0], dict):
        return [dict(f) for f in filas]
    columnas = [descripcion.name for descripcion in cursor.description]
    return [dict(zip(columnas, fila)) for fila in filas]


def _fila_dict(cursor) -> dict | None:
    fila = cursor.fetchone()
    if fila is None:
        return None
    if isinstance(fila, dict):
        return dict(fila)
    columnas = [descripcion.name for descripcion in cursor.description]
    return dict(zip(columnas, fila))


def _leer_directorio(cursor, tenant_id: str) -> dict[str, dict]:
    cursor.execute(
        "SELECT rol, nombre, email, activo FROM flujo_responsables WHERE tenant_id = %s",
        (str(tenant_id),),
    )
    guardados = {fila["rol"]: fila for fila in _filas_dict(cursor)}
    salida: dict[str, dict] = {}
    for rol in ROLES_ORDEN:
        base = DIRECTORIO_BASE[rol]
        fila = guardados.get(rol) or {}
        email = (fila.get("email") or base["email"]).strip().lower()
        salida[rol] = {
            "rol": rol,
            "nombre": fila.get("nombre") or base["nombre"],
            "email": email,
            "descripcion": base["descripcion"],
            "activo": bool(fila.get("activo", True)),
            "es_ejemplo": es_email_de_ejemplo(email),
            "guardado": rol in guardados,
        }
    return salida


def directorio_efectivo(con, tenant_id: str) -> list[dict]:
    with con.cursor() as cursor:
        directorio = _leer_directorio(cursor, str(tenant_id))
    return [directorio[rol] for rol in ROLES_ORDEN]


def rol_para_hallazgo(causante: str | None, codigo: str | None, mensaje: str | None = None) -> str:
    """Traduce un hallazgo de las seis puertas al área que puede resolverlo.

    Las reglas parten del causante y afinan por código. Los causantes internos
    se separan entre Compras (compromiso), Tesorería (pago), Dirección
    (aprobación) y RH/Logística para los prefijos de sus materias.
    """
    codigo = (codigo or "").upper()
    causante = (causante or "fiscalista").strip().lower()
    texto = (mensaje or "").lower()

    if codigo.startswith(("NOM_", "NOMINA_", "RH_")):
        return "rh"
    if codigo.startswith(("ALM_", "LOG_", "CARTA_", "CP_")):
        return "logistica"
    if codigo.startswith(("DIR_", "APROBACION_", "AUTORIZACION_")):
        return "direccion"

    if codigo in {"CONC_SIN_OC", "CONC_DIFERENCIA_OC"}:
        return "compras"
    if codigo == "CONC_OC_NO_APROBADA":
        return "direccion"
    if codigo in {
        "CONC_SOBREPAGO",
        "CONC_PUE_SIN_PAGO",
        "CONC_PUE_PAGO_PARCIAL",
        "CONC_PAGO_NO_COINCIDE",
    }:
        return "tesoreria"
    if codigo in {"CONC_MONEDA_INVALIDA", "CONC_TIPO_CAMBIO_DISTINTO"}:
        if causante == "proveedor":
            return "proveedor"
        if "cotizaci" in texto or "orden de compra" in texto:
            return "compras"
        if "pago" in texto or "tesorer" in texto:
            return "tesoreria"
        return "compras"
    if codigo in {"PRE_CUENTA", "CONC_TOLERANCIA", "CONC_TIPO_GASTO_NO_CONFIGURADO", "CAT_SIN_REGLA", "PRE_RECEPTOR", "INT_RFC_RECEPTOR"}:
        return "fiscalista"
    if causante == "proveedor":
        return "proveedor"
    if causante in {"fiscalista", "sistema"}:
        return "fiscalista"
    if causante == "interno":
        return "compras"
    return "fiscalista"


def _dinero(total: Any, moneda: str | None) -> str:
    try:
        texto = f"{total:,.2f}" if total is not None else ""
    except (TypeError, ValueError):
        texto = str(total or "")
    return f"{moneda or 'MXN'} {texto}".strip()


def _asunto_aviso(empresa: str, rol_nombre: str, factura, hallazgos: list[dict]) -> str:
    bloqueos = sum(1 for h in hallazgos if h.get("gravedad") == "BLOQUEO")
    tipo = f"{bloqueos} bloqueo(s)" if bloqueos else "alerta(s)"
    emisor = (getattr(factura, "nombre_emisor", "") or getattr(factura, "rfc_emisor", "") or "proveedor").strip()
    if len(emisor) > 48:
        emisor = emisor[:45].rstrip() + "…"
    return f"[Auditoría CFDI] {empresa}: {rol_nombre}, atender factura de {emisor} ({tipo})"


def _cuerpo_aviso(empresa: str, rol: dict, factura, hallazgos: list[dict], cuenta: str | None) -> str:
    lineas = [
        f"Hola, equipo de {rol['nombre']}:",
        "",
        f"El sistema de auditoría de {empresa} revisó la factura {factura.uuid} "
        f"de {factura.nombre_emisor or factura.rfc_emisor} ({factura.rfc_emisor}) "
        f"por {_dinero(getattr(factura, 'total', ''), getattr(factura, 'moneda', 'MXN'))} "
        f"y encontró {len(hallazgos)} hallazgo(s) que corresponden a tu área.",
        "",
    ]
    for h in hallazgos:
        lineas.append(f"[{h['gravedad']}] {h['gate']} · {h['codigo']}: {h['mensaje']}")
        if h.get("esperado"):
            lineas.append(f"  Esperado: {h['esperado']}")
        if h.get("encontrado"):
            lineas.append(f"  Encontrado: {h['encontrado']}")
        if h.get("accion"):
            lineas.append(f"  Acción sugerida: {h['accion']}")
        lineas.append("")
    lineas.extend(
        [
            "Datos de la factura:",
            f"  UUID: {factura.uuid}",
            f"  Emisor: {factura.nombre_emisor or factura.rfc_emisor} ({factura.rfc_emisor})",
            f"  Fecha: {getattr(factura, 'fecha', '')}",
            f"  Total: {_dinero(getattr(factura, 'total', ''), getattr(factura, 'moneda', 'MXN'))}",
        ]
    )
    if cuenta:
        lineas.append(f"  Cuenta contable: {cuenta}")
    lineas.extend(
        [
            "",
            f"Este aviso lo envía el área de Auditoría desde el sistema de auditoría de facturas de {empresa}.",
            "Si ya lo atendiste o necesitas aclarar algo, responde a este correo para dar seguimiento.",
        ]
    )
    return "\n".join(lineas) + "\n"


def crear_avisos(
    cursor,
    tenant_id: str,
    auditoria_id: str,
    factura,
    revision,
    empresa_nombre: str | None = None,
) -> int:
    """Crea un aviso por cada área responsable con hallazgos en la auditoría.

    Se llama dentro de la misma transacción que guarda la auditoría. La clave
    única (auditoría, rol) evita duplicados si se reintenta el mismo guardado.
    """
    grupos: dict[str, list[dict]] = {}
    for gate in revision.gates:
        for hallazgo in gate.hallazgos:
            rol = rol_para_hallazgo(hallazgo.causante, hallazgo.codigo, hallazgo.mensaje)
            grupos.setdefault(rol, []).append(
                {
                    "gate": gate.codigo,
                    "codigo": hallazgo.codigo,
                    "gravedad": hallazgo.gravedad,
                    "mensaje": hallazgo.mensaje,
                    "esperado": hallazgo.esperado,
                    "encontrado": hallazgo.encontrado,
                    "causante": hallazgo.causante,
                    "accion": hallazgo.accion,
                }
            )
    if not grupos:
        return 0
    if not empresa_nombre:
        cursor.execute("SELECT nombre FROM tenants WHERE id = %s", (str(tenant_id),))
        fila = cursor.fetchone()
        if fila:
            empresa_nombre = fila["nombre"] if isinstance(fila, dict) else fila[0]
        else:
            empresa_nombre = "la empresa"
    directorio = _leer_directorio(cursor, str(tenant_id))
    creados = 0
    for rol in ROLES_ORDEN:
        hallazgos = grupos.get(rol)
        if not hallazgos:
            continue
        destino = directorio[rol]
        if not destino["activo"]:
            continue
        asunto = _asunto_aviso(empresa_nombre, destino["nombre"], factura, hallazgos)
        cuerpo = _cuerpo_aviso(empresa_nombre, destino, factura, hallazgos, getattr(revision, "cuenta", None))
        # Los avisos al proveedor contienen datos fiscales de la empresa y
        # salen solo con aprobacion previa de administrador o fiscalista.
        estado_inicial = "por_aprobar" if rol == "proveedor" else "pendiente"
        cursor.execute(
            """
            INSERT INTO flujo_avisos (
                tenant_id, auditoria_id, uuid_cfdi, rol, destinatario, asunto, cuerpo, hallazgos, estado
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                str(tenant_id),
                str(auditoria_id),
                factura.uuid,
                rol,
                destino["email"],
                asunto,
                cuerpo,
                json.dumps(hallazgos, ensure_ascii=False, default=str),
                estado_inicial,
            ),
        )
        if cursor.rowcount:
            creados += 1
    return creados


# ---------------------------------------------------------------------------
# Observador de etapas por factura
# ---------------------------------------------------------------------------

class ObservadorFlujo:
    """Escribe eventos del flujo en una conexión aparte para que se vean en vivo.

    ``guardar_lote`` trabaja dentro de una transacción que solo se confirma al
    final del lote. Si los eventos se escribieran ahí, el escritorio los vería
    todos juntos al terminar. Este observador abre su propia conexión, acumula
    los eventos de cada factura y los confirma con ``volcar`` al terminar esa
    factura. Un fallo al registrar el flujo nunca tumba la importación.
    """

    def __init__(self, dsn: str | None, tenant_id: str, trabajo_id: str | None = None):
        self.dsn = dsn or os.environ.get("DATABASE_URL", DSN_POR_OMISION)
        self.tenant_id = str(tenant_id)
        self.trabajo_id = str(trabajo_id) if trabajo_id else None
        self._con: psycopg.Connection | None = None
        self._buffer: list[tuple] = []
        self.vistos: set[str] = set()
        self.con_dictamen: set[str] = set()
        self._error_reportado = False

    def _conectar(self) -> psycopg.Connection:
        if self._con is None:
            self._con = psycopg.connect(self.dsn)
            self._con.execute("SET ROLE rol_app")
            self._con.execute("SELECT set_config('app.tenant_id', %s, false)", (self.tenant_id,))
            self._con.commit()
        return self._con

    def evento(
        self,
        etapa: str,
        estado: str,
        *,
        uuid_cfdi: str | None = None,
        etiqueta: str | None = None,
        detalle: str | None = None,
        datos: dict | None = None,
    ) -> None:
        if etapa not in ETAPAS:
            raise ValueError(f"Etapa de flujo desconocida: {etapa}")
        if uuid_cfdi:
            self.vistos.add(str(uuid_cfdi))
            if etapa == "dictamen":
                self.con_dictamen.add(str(uuid_cfdi))
        self._buffer.append(
            (
                self.tenant_id,
                self.trabajo_id,
                str(uuid_cfdi) if uuid_cfdi else None,
                etapa,
                estado,
                etiqueta,
                detalle,
                json.dumps(datos or {}, ensure_ascii=False, default=str),
            )
        )

    def volcar(self) -> None:
        if not self._buffer:
            return
        pendientes = self._buffer
        self._buffer = []
        try:
            con = self._conectar()
            with con.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO flujo_eventos (
                        tenant_id, trabajo_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    """,
                    pendientes,
                )
            con.commit()
        except Exception as error:  # noqa: BLE001
            # Cerrar la conexión rota permite que el siguiente volcar reconecte
            # en vez de reutilizar una conexión que ya no sirve.
            if self._con is not None:
                try:
                    self._con.close()
                except Exception:  # noqa: BLE001
                    pass
                self._con = None
            # Conservar los eventos para reintentar en la siguiente conexión.
            self._buffer = pendientes + self._buffer
            if not self._error_reportado:
                print(f"flujo: no se pudieron registrar eventos: {error}", file=sys.stderr, flush=True)
                self._error_reportado = True

    def abortar(self) -> None:
        """Descarta eventos pendientes cuando la transacción principal no se confirmó."""
        self._buffer = []
        self.con_dictamen.clear()

    def fallar(self, mensaje: str) -> None:
        """Cierra con dictamen de error las facturas que no alcanzaron dictamen."""
        for uuid_cfdi in sorted(self.vistos - self.con_dictamen):
            self.evento(
                "dictamen",
                "error",
                uuid_cfdi=uuid_cfdi,
                etiqueta="Procesamiento fallido",
                detalle=str(mensaje)[:500],
            )
        self.volcar()

    def cerrar(self) -> None:
        self.volcar()
        if self._con is not None:
            try:
                self._con.close()
            except Exception:  # noqa: BLE001
                pass
            self._con = None


# ---------------------------------------------------------------------------
# Correo saliente (SMTP)
# ---------------------------------------------------------------------------

def _env_int(nombre: str, por_omision: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.environ.get(nombre, str(por_omision)))
    except (TypeError, ValueError):
        valor = por_omision
    return max(minimo, min(maximo, valor))


def _proveedor_correo(valor: str | None) -> str:
    proveedor = (valor or "smtp").strip().lower()
    if proveedor not in PROVEEDORES_CORREO:
        raise ErrorFlujo("El proveedor de correo debe ser smtp, resend o brevo.")
    return proveedor


def _tamano_paquete(valor: Any = None) -> int:
    """Avisos por correo de un mismo responsable (entre 1 y 100)."""
    if valor is None or valor == "":
        return _env_int(
            "AUDITORIA_FLUJO_AVISOS_POR_CORREO",
            AVISOS_POR_PAQUETE_DEFECTO,
            1,
            AVISOS_POR_PAQUETE_MAX,
        )
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        numero = AVISOS_POR_PAQUETE_DEFECTO
    return max(1, min(numero, AVISOS_POR_PAQUETE_MAX))


def _publico_correo(fila: dict | None, origen: str | None) -> dict:
    if not fila:
        tamano = _env_int(
            "AUDITORIA_FLUJO_AVISOS_POR_CORREO",
            AVISOS_POR_PAQUETE_DEFECTO,
            1,
            AVISOS_POR_PAQUETE_MAX,
        )
        return {
            "configurado": False,
            "origen": None,
            "proveedor": "smtp",
            "host": "",
            "puerto": 465,
            "usuario": "",
            "password_configurada": False,
            "remitente_nombre": "Auditoría CFDI",
            "remitente_email": "",
            "seguridad": "ssl",
            "activo": False,
            "sandbox_local": False,
            "avisos_por_paquete": tamano,
            "actualizado_en": None,
        }
    proveedor = (fila.get("proveedor") or "smtp").strip().lower()
    if proveedor not in PROVEEDORES_CORREO:
        proveedor = "smtp"
    activo = bool(fila.get("activo"))
    host = (fila.get("host") or "").strip()
    sandbox_local = proveedor == "smtp" and es_host_local(host)
    remitente = (fila.get("remitente_email") or "").strip()
    credencial = bool(
        fila.get("password_cifrado") or fila.get("password") or fila.get("password_configurada")
    )
    listo = (
        activo
        and bool(remitente)
        and "@" in remitente
        and (sandbox_local or not es_email_de_ejemplo(remitente))
        and (
            (proveedor in PROVEEDORES_HTTPS and credencial)
            or (proveedor == "smtp" and bool(host))
        )
    )
    actualizado = fila.get("actualizado_en")
    return {
        "configurado": listo,
        "origen": origen,
        "proveedor": proveedor,
        "host": host,
        "puerto": int(fila.get("puerto") or 465),
        "usuario": fila.get("usuario") or "",
        "password_configurada": credencial,
        "remitente_nombre": fila.get("remitente_nombre") or "Auditoría CFDI",
        "remitente_email": remitente,
        "seguridad": fila.get("seguridad") or "ssl",
        "activo": activo,
        "sandbox_local": sandbox_local,
        "avisos_por_paquete": _tamano_paquete(fila.get("avisos_por_paquete") if fila.get("avisos_por_paquete") is not None else None),
        "actualizado_en": actualizado.isoformat() if hasattr(actualizado, "isoformat") else actualizado,
    }


def _config_entorno() -> dict | None:
    proveedor = (os.environ.get("AUDITORIA_CORREO_PROVEEDOR") or "smtp").strip().lower()
    if proveedor not in PROVEEDORES_CORREO:
        proveedor = "smtp"
    remitente_nombre = (
        os.environ.get("AUDITORIA_CORREO_REMITENTE_NOMBRE")
        or os.environ.get("AUDITORIA_SMTP_REMITENTE_NOMBRE")
        or "Auditoría CFDI"
    ).strip()
    if proveedor in PROVEEDORES_HTTPS:
        datos = PROVEEDORES_HTTPS[proveedor]
        clave = os.environ.get(str(datos["variable_clave"])) or ""
        remitente_email = (
            os.environ.get("AUDITORIA_CORREO_REMITENTE")
            or os.environ.get("AUDITORIA_SMTP_REMITENTE")
            or ""
        ).strip()
        if not clave and not remitente_email:
            return None
        return {
            "proveedor": proveedor,
            "host": str(datos["host"]),
            "puerto": int(datos["puerto"]),
            "usuario": "",
            "password": clave,
            "password_configurada": bool(clave),
            "remitente_nombre": remitente_nombre,
            "remitente_email": remitente_email,
            "seguridad": "ssl",
            "activo": True,
            "avisos_por_paquete": _tamano_paquete(None),
            "actualizado_en": None,
            "origen": "entorno",
        }
    host = (os.environ.get("AUDITORIA_SMTP_HOST") or "").strip()
    if not host:
        return None
    try:
        puerto = int(os.environ.get("AUDITORIA_SMTP_PUERTO") or os.environ.get("AUDITORIA_SMTP_PORT") or "465")
    except ValueError:
        puerto = 465
    clave_smtp = os.environ.get("AUDITORIA_SMTP_PASSWORD") or ""
    return {
        "proveedor": "smtp",
        "host": host,
        "puerto": puerto,
        "usuario": (os.environ.get("AUDITORIA_SMTP_USUARIO") or "").strip(),
        "password": clave_smtp,
        "password_configurada": bool(clave_smtp),
        "remitente_nombre": remitente_nombre,
        "remitente_email": (
            os.environ.get("AUDITORIA_SMTP_REMITENTE")
            or os.environ.get("AUDITORIA_SMTP_USUARIO")
            or ""
        ).strip(),
        "seguridad": (os.environ.get("AUDITORIA_SMTP_SEGURIDAD") or "ssl").strip().lower(),
        "activo": True,
        "avisos_por_paquete": _tamano_paquete(None),
        "actualizado_en": None,
        "origen": "entorno",
    }


def leer_config_correo(con, tenant_id: str, *, con_password: bool = False) -> dict | None:
    """Configuración guardada de la empresa, o la del entorno si no hay fila."""
    with con.cursor() as cursor:
        cursor.execute(
            """
            SELECT proveedor, host, puerto, usuario, password_cifrado, remitente_nombre, remitente_email,
                   seguridad, activo, avisos_por_paquete, actualizado_en
              FROM flujo_correo_config WHERE tenant_id = %s
            """,
            (str(tenant_id),),
        )
        fila = _fila_dict(cursor)
    if fila is not None:
        datos = dict(fila)
        if con_password:
            sobre = datos.get("password_cifrado")
            datos["password"] = descifrar_secreto(sobre) if sobre else ""
        datos["origen"] = "configuracion"
        return datos
    # La cuenta global del entorno no se comparte en silencio entre empresas:
    # solo se usa si la instalación lo pide de forma explícita (monoempresa).
    if not _env_bool("AUDITORIA_CORREO_PERMITIR_GLOBAL", False):
        return None
    entorno = _config_entorno()
    if entorno is None:
        return None
    if not con_password:
        entorno = dict(entorno)
        entorno["password"] = ""
        entorno["password_cifrado"] = None
    return entorno


def config_correo_publica(con, tenant_id: str) -> dict:
    fila = leer_config_correo(con, tenant_id, con_password=False)
    return _publico_correo(fila, fila.get("origen") if fila else None)


def config_correo_para_envio(con, tenant_id: str) -> dict | None:
    fila = leer_config_correo(con, tenant_id, con_password=True)
    if not fila:
        return None
    if not fila.get("activo"):
        return {**fila, "activo": False}
    return fila


def guardar_config_correo(
    con,
    tenant_id: str,
    *,
    proveedor: str = "smtp",
    host: str | None = None,
    puerto: int | None = None,
    usuario: str | None = None,
    password: str | None = None,
    remitente_nombre: str,
    remitente_email: str,
    seguridad: str = "ssl",
    activo: bool,
    usuario_id: str | None,
    avisos_por_paquete: int | None = None,
) -> dict:
    proveedor = _proveedor_correo(proveedor)
    if avisos_por_paquete is not None:
        if isinstance(avisos_por_paquete, bool) or not isinstance(avisos_por_paquete, int) or not (
            1 <= avisos_por_paquete <= AVISOS_POR_PAQUETE_MAX
        ):
            raise ErrorFlujo("Los avisos por paquete deben ser un número entero entre 1 y 100.")
    if proveedor in PROVEEDORES_HTTPS:
        datos = PROVEEDORES_HTTPS[proveedor]
        host = str(datos["host"])
        puerto = int(datos["puerto"])
        usuario = None
        seguridad = "ssl"
    else:
        host = (host or "").strip()
        if not host or any(c in host for c in " \t\r\n/\\") or len(host) > 255:
            raise ErrorFlujo("El servidor SMTP no es válido. Escribe solo el nombre, por ejemplo smtp.gmail.com.")
        if not isinstance(puerto, int) or not (1 <= puerto <= 65535):
            raise ErrorFlujo("El puerto SMTP debe estar entre 1 y 65535.")
        seguridad = (seguridad or "ssl").strip().lower()
        if seguridad not in {"ssl", "starttls", "ninguna"}:
            raise ErrorFlujo("La seguridad SMTP debe ser ssl, starttls o ninguna.")
        if seguridad == "ninguna" and not es_host_local(host):
            raise ErrorFlujo(
                "El envío sin cifrado solo se permite con un servidor SMTP local de pruebas (127.0.0.1 o localhost)."
            )
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            literal_ip = None
        if literal_ip is not None and not red_segura.es_ip_publica(str(literal_ip)) and not (
            seguridad == "ninguna" and red_segura.es_ip_loopback(str(literal_ip))
        ):
            raise ErrorFlujo("El servidor SMTP apunta a una dirección de red no permitida.")
    remitente_email = validar_email(remitente_email)
    if es_email_de_ejemplo(remitente_email) and not es_host_local(host):
        raise ErrorFlujo(
            "El correo remitente no puede ser una dirección de ejemplo. "
            "Solo se permite con un servidor SMTP local de pruebas (sandbox)."
        )
    if any(c in (remitente_nombre or "") for c in "\r\n"):
        raise ErrorFlujo("El nombre del remitente no puede tener saltos de línea.")
    remitente_nombre = (remitente_nombre or "Auditoría CFDI").strip()[:120] or "Auditoría CFDI"
    usuario = (usuario or "").strip() or None
    with con.cursor() as cursor:
        cursor.execute(
            """
            SELECT proveedor, host, puerto, usuario, seguridad, password_cifrado, avisos_por_paquete
              FROM flujo_correo_config WHERE tenant_id = %s
            """,
            (str(tenant_id),),
        )
        fila = _fila_dict(cursor)
        cifrado = fila.get("password_cifrado") if fila else None
        if avisos_por_paquete is None:
            avisos_por_paquete = _tamano_paquete(fila.get("avisos_por_paquete") if fila else None)
        else:
            avisos_por_paquete = _tamano_paquete(avisos_por_paquete)
        proveedor_guardado = (fila.get("proveedor") or "smtp") if fila else None
        if password:
            cifrado = cifrar_secreto(password)
        elif proveedor in PROVEEDORES_HTTPS and not cifrado:
            raise ErrorFlujo(
                f"Escribe la clave API de {PROVEEDORES_HTTPS[proveedor]['nombre']} para activar el envío por HTTPS."
            )
        elif cifrado and fila:
            if proveedor in PROVEEDORES_HTTPS:
                if proveedor_guardado != proveedor:
                    raise ErrorFlujo(
                        "Si cambias de proveedor de correo, vuelve a escribir la clave API. "
                        "No se reutiliza la credencial guardada con otro proveedor."
                    )
            else:
                mismo_destino = (
                    proveedor_guardado == "smtp"
                    and (fila.get("host") or "").strip() == host
                    and int(fila.get("puerto") or 0) == puerto
                    and ((fila.get("usuario") or "").strip() or None) == usuario
                    and (fila.get("seguridad") or "ssl") == seguridad
                )
                if not mismo_destino:
                    raise ErrorFlujo(
                        "Si cambias el servidor, puerto, seguridad o usuario del correo, "
                        "vuelve a escribir la contraseña SMTP. No se reutiliza la contraseña guardada en otro destino."
                    )
        cursor.execute(
            """
            INSERT INTO flujo_correo_config (
                tenant_id, proveedor, host, puerto, usuario, password_cifrado, remitente_nombre,
                remitente_email, seguridad, activo, avisos_por_paquete, actualizado_por, actualizado_en
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (tenant_id) DO UPDATE SET
                proveedor = EXCLUDED.proveedor,
                host = EXCLUDED.host,
                puerto = EXCLUDED.puerto,
                usuario = EXCLUDED.usuario,
                password_cifrado = EXCLUDED.password_cifrado,
                remitente_nombre = EXCLUDED.remitente_nombre,
                remitente_email = EXCLUDED.remitente_email,
                seguridad = EXCLUDED.seguridad,
                activo = EXCLUDED.activo,
                avisos_por_paquete = EXCLUDED.avisos_por_paquete,
                actualizado_por = EXCLUDED.actualizado_por,
                actualizado_en = now()
            """,
            (
                str(tenant_id),
                proveedor,
                host,
                puerto,
                usuario,
                cifrado,
                remitente_nombre,
                remitente_email,
                seguridad,
                bool(activo),
                int(avisos_por_paquete),
                str(usuario_id) if usuario_id else None,
            ),
        )
        # Si el correo saliente se acaba de activar, los avisos que esperaban
        # configuración pueden intentarse en el siguiente ciclo del worker.
        if activo:
            cursor.execute(
                """
                UPDATE flujo_avisos
                   SET proximo_intento_en = now(), actualizado_en = now()
                 WHERE tenant_id = %s AND estado = 'pendiente'
                """,
                (str(tenant_id),),
            )
    return config_correo_publica(con, str(tenant_id))


def mensaje_error_smtp(error: Exception) -> str:
    """Traduce una falla de SMTP a un mensaje claro, sin exponer credenciales."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return f"El servidor de correo rechazó las credenciales (código {error.smtp_code}). Revisa el usuario y la contraseña de aplicación."
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "El servidor de correo rechazó al destinatario. Verifica que la dirección exista."
    if isinstance(error, smtplib.SMTPSenderRefused):
        return "El servidor de correo rechazó al remitente. Verifica que la cuenta pueda enviar desde esa dirección."
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return "El servidor de correo no admite la opción de seguridad elegida. Revisa el puerto y el modo SSL o STARTTLS."
    if isinstance(error, (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError, OSError)):
        return "No se pudo conectar con el servidor de correo. Revisa el servidor, el puerto y la seguridad."
    if isinstance(error, smtplib.SMTPResponseException) and error.smtp_code >= 500:
        return f"El servidor de correo rechazó el envío (código {error.smtp_code}). Revisa la configuración de la cuenta."
    return "No se pudo enviar el correo. Revisa la configuración del servidor de correo."


def _permitir_local_smtp(host: str, seguridad: str) -> bool:
    return (seguridad == "ninguna" and es_host_local(host)) or red_segura.permitir_red_local()


def _nombre_remitente_limpio(valor: Any) -> str:
    texto = str(valor or "Auditoría CFDI").replace("\r", " ").replace("\n", " ")
    return " ".join(texto.split())[:120] or "Auditoría CFDI"


def _validar_par_smtp(servidor, permitir_local: bool) -> None:
    sock = getattr(servidor, "sock", None)
    if sock is None:
        return
    try:
        par = sock.getpeername()
        ip = par[0] if isinstance(par, (tuple, list)) and par else ""
    except OSError:
        return
    if ip and not red_segura.ip_permitida(str(ip), permitir_local=permitir_local):
        try:
            servidor.close()
        except Exception:  # noqa: BLE001
            pass
        raise ErrorFlujo("El servidor SMTP apunta a una dirección de red no permitida.")


def enviar_correo_smtp(
    config: dict,
    destinatario: str,
    asunto: str,
    cuerpo: str,
    html: str | None = None,
    *,
    mensaje_id: str | None = None,
    reply_to: str | None = None,
) -> str:
    """Envía un correo de texto (y alternativa HTML opcional) por SMTP."""
    host = (config.get("host") or "").strip()
    if not host:
        raise ErrorFlujo("Falta el servidor SMTP en la configuración de correo saliente.")
    sandbox_local = es_host_local(host)
    destinatario = validar_email(destinatario)
    if es_email_de_ejemplo(destinatario) and not sandbox_local:
        raise ErrorFlujo("La dirección del destinatario es de ejemplo y no puede recibir correo real.")
    remitente = validar_email(config.get("remitente_email") or "")
    if es_email_de_ejemplo(remitente) and not sandbox_local:
        raise ErrorFlujo("El correo remitente es de ejemplo; cambia a una cuenta real antes de enviar.")
    try:
        puerto = int(config.get("puerto") or 465)
    except (TypeError, ValueError) as error:
        raise ErrorFlujo("El puerto SMTP no es válido.") from error
    if not (1 <= puerto <= 65535):
        raise ErrorFlujo("El puerto SMTP no es válido.")
    seguridad = (config.get("seguridad") or "ssl").strip().lower()
    if seguridad == "ninguna" and not sandbox_local:
        raise ErrorFlujo("El envío sin cifrado solo se permite con un servidor SMTP local de pruebas.")
    if seguridad not in {"ssl", "starttls", "ninguna"}:
        raise ErrorFlujo("La seguridad SMTP debe ser ssl, starttls o ninguna.")
    permitir_local = _permitir_local_smtp(host, seguridad)
    try:
        red_segura.resolver_direcciones(host, puerto, permitir_local=permitir_local)
    except red_segura.ErrorRed as error:
        raise ErrorFlujo(str(error)) from error
    timeout = _env_int("AUDITORIA_SMTP_TIMEOUT", 20, 3, 120)
    contexto = ssl.create_default_context()
    mensaje = EmailMessage()
    mensaje["From"] = formataddr((_nombre_remitente_limpio(config.get("remitente_nombre")), remitente))
    mensaje["To"] = destinatario
    mensaje["Reply-To"] = validar_email(reply_to) if reply_to else remitente
    mensaje["Subject"] = asunto
    dominio = remitente.rsplit("@", 1)[-1]
    mensaje["Message-ID"] = mensaje_id or make_msgid(domain=dominio)
    mensaje.set_content(cuerpo)
    if html:
        mensaje.add_alternative(html, subtype="html")

    if seguridad == "ssl":
        servidor = smtplib.SMTP_SSL(host, puerto, timeout=timeout, context=contexto)
    else:
        servidor = smtplib.SMTP(host, puerto, timeout=timeout)
    _validar_par_smtp(servidor, permitir_local)
    try:
        servidor.ehlo()
        if seguridad == "starttls":
            servidor.starttls(context=contexto)
            servidor.ehlo()
        usuario = (config.get("usuario") or "").strip()
        if usuario:
            servidor.login(usuario, config.get("password") or "")
        servidor.send_message(mensaje)
    finally:
        try:
            servidor.quit()
        except Exception:  # noqa: BLE001
            try:
                servidor.close()
            except Exception:  # noqa: BLE001
                pass
    return str(mensaje["Message-ID"])


def _abrir_https(solicitud: urllib.request.Request, timeout: int, contexto: ssl.SSLContext):
    """Abre la petición HTTPS del proveedor (separado para pruebas)."""
    return urllib.request.urlopen(solicitud, timeout=timeout, context=contexto)


def mensaje_error_correo(error: Exception) -> str:
    """Traduce una falla de SMTP o de la API HTTPS a un mensaje claro, sin credenciales."""
    if isinstance(error, ErrorCorreoHTTPS):
        nombre = str(PROVEEDORES_HTTPS.get(error.proveedor, {}).get("nombre", "proveedor"))
        detalle = (error.detalle or "").strip()[:240]
        if error.status in (401, 403):
            return (
                f"{nombre} rechazó la clave API (código {error.status}). "
                "Revisa la clave y que la cuenta est? activa."
            )
        if error.status == 429:
            return f"{nombre} limitó los envíos por ahora (código 429). El aviso se reintentará más adelante."
        if error.status in (400, 404, 422):
            sufijo = f": {detalle}" if detalle else ""
            return (
                f"{nombre} rechazó el mensaje (código {error.status}){sufijo}. "
                "Revisa que el correo remitente est? verificado en el proveedor."
            )
        if error.status in (400, 401, 403, 404, 422):
            return f"{nombre} rechazó la solicitud (código {error.status}). Revisa la configuración de la cuenta."
        sufijo = f": {detalle}" if detalle else ""
        return f"{nombre} respondió con error (código {error.status}){sufijo}"
    if isinstance(error, (urllib.error.URLError, TimeoutError, OSError)) and not isinstance(
        error, smtplib.SMTPException
    ):
        return "No se pudo conectar con el proveedor de correo. Revisa la conexión e inténtalo de nuevo."
    return mensaje_error_smtp(error)


def _clasificar_error_https(error: ErrorCorreoHTTPS) -> tuple[bool, int | None]:
    """(permanente, espera_segundos). Los 4xx de cuota/red se reintentan."""
    if error.status in (400, 401, 403, 404, 405, 411, 413, 414, 415, 422):
        return True, None
    return False, error.reintento_en


def _clasificar_error_smtp(error: Exception) -> tuple[bool, int | None]:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return True, None
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return True, None
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        codigos = [int(datos[0]) for datos in (error.recipients or {}).values() if isinstance(datos, (tuple, list)) and datos]
        return (True, None) if codigos and all(500 <= c < 600 for c in codigos) else (False, None)
    if isinstance(error, smtplib.SMTPSenderRefused):
        return (True, None) if 500 <= int(error.smtp_code or 0) < 600 else (False, None)
    if isinstance(error, smtplib.SMTPResponseException):
        return (True, None) if int(error.smtp_code or 0) >= 500 else (False, None)
    if isinstance(error, ssl.SSLCertVerificationError):
        return True, None
    if isinstance(error, ErrorFlujo):
        return True, None
    return False, None


def clasificar_fallo_envio(error: Exception) -> tuple[bool, int | None]:
    """Separa fallos permanentes de transitorios y respeta Retry-After."""
    if isinstance(error, ErrorCorreoHTTPS):
        return _clasificar_error_https(error)
    if isinstance(error, smtplib.SMTPException) or isinstance(error, ErrorFlujo):
        return _clasificar_error_smtp(error)
    if isinstance(error, ssl.SSLCertVerificationError):
        return True, None
    return False, None


def enviar_correo_https(
    config: dict,
    destinatario: str,
    asunto: str,
    cuerpo: str,
    html: str | None = None,
    *,
    mensaje_id: str | None = None,
    reply_to: str | None = None,
) -> str:
    """Envía un correo de texto (y alternativa HTML opcional) por la API HTTPS de Resend o Brevo."""
    proveedor = _proveedor_correo(config.get("proveedor") or "smtp")
    if proveedor not in PROVEEDORES_HTTPS:
        raise ErrorFlujo("El proveedor de correo HTTPS debe ser Resend o Brevo.")
    datos = PROVEEDORES_HTTPS[proveedor]
    nombre = str(datos["nombre"])
    clave = (config.get("password") or "").strip()
    if not clave:
        raise ErrorFlujo(f"Falta la clave API de {nombre} en la configuración de correo saliente.")
    destinatario = validar_email(destinatario)
    if es_email_de_ejemplo(destinatario):
        raise ErrorFlujo("La dirección del destinatario es de ejemplo y no puede recibir correo real.")
    remitente = validar_email(config.get("remitente_email") or "")
    if es_email_de_ejemplo(remitente):
        raise ErrorFlujo("El correo remitente es de ejemplo; cambia a una cuenta real antes de enviar.")
    remitente_nombre = _nombre_remitente_limpio(config.get("remitente_nombre"))
    respuesta_a = validar_email(reply_to) if reply_to else remitente
    timeout = _env_int("AUDITORIA_CORREO_TIMEOUT", _env_int("AUDITORIA_SMTP_TIMEOUT", 20, 3, 120), 3, 120)
    if proveedor == "resend":
        cabeceras = {
            "Authorization": f"Bearer {clave}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "AuditoriaCFDI/1.0",
        }
        if mensaje_id:
            cabeceras["Idempotency-Key"] = mensaje_id
        carga = {
            "from": f"{remitente_nombre} <{remitente}>",
            "to": [destinatario],
            "subject": asunto,
            "text": cuerpo,
            "reply_to": respuesta_a,
        }
        if html:
            carga["html"] = html
    else:
        cabeceras = {
            "api-key": clave,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "AuditoriaCFDI/1.0",
        }
        carga = {
            "sender": {"name": remitente_nombre, "email": remitente},
            "to": [{"email": destinatario}],
            "subject": asunto,
            "textContent": cuerpo,
            "replyTo": {"email": respuesta_a},
        }
        if mensaje_id:
            carga["headers"] = {"Message-ID": mensaje_id}
        if html:
            carga["htmlContent"] = html
    solicitud = urllib.request.Request(
        str(datos["url"]),
        data=json.dumps(carga, ensure_ascii=False).encode("utf-8"),
        headers=cabeceras,
        method="POST",
    )
    try:
        with _abrir_https(solicitud, timeout, ssl.create_default_context()) as respuesta:
            estado = int(getattr(respuesta, "status", 200) or 200)
            crudo = respuesta.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        detalle = ""
        try:
            crudo_error = error.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            crudo_error = ""
        if crudo_error:
            try:
                cuerpo_error = json.loads(crudo_error)
                if isinstance(cuerpo_error, dict):
                    detalle = str(
                        cuerpo_error.get("message")
                        or cuerpo_error.get("error")
                        or cuerpo_error.get("code")
                        or ""
                    )
                else:
                    detalle = str(cuerpo_error)
            except (TypeError, ValueError):
                detalle = crudo_error
        reintento = _segundos_retry_after(getattr(error, "headers", {}).get("Retry-After") if getattr(error, "headers", None) else None)
        raise ErrorCorreoHTTPS(int(error.code or 0), detalle or str(error.reason or ""), proveedor, reintento_en=reintento) from error
    if estado < 200 or estado >= 300:
        raise ErrorCorreoHTTPS(estado, crudo[:240], proveedor)
    try:
        respuesta_json = json.loads(crudo) if crudo else {}
    except (TypeError, ValueError):
        respuesta_json = {}
    if proveedor == "resend":
        identificador = respuesta_json.get("id") if isinstance(respuesta_json, dict) else None
    else:
        identificador = respuesta_json.get("messageId") if isinstance(respuesta_json, dict) else None
    return str(identificador or mensaje_id or make_msgid(domain=remitente.rsplit("@", 1)[-1]))


def enviar_correo(
    config: dict,
    destinatario: str,
    asunto: str,
    cuerpo: str,
    html: str | None = None,
    *,
    mensaje_id: str | None = None,
    reply_to: str | None = None,
) -> str:
    """Envía por el transporte configurado: SMTP o API HTTPS (Resend/Brevo)."""
    proveedor = _proveedor_correo(config.get("proveedor") or "smtp")
    if proveedor == "smtp":
        return enviar_correo_smtp(config, destinatario, asunto, cuerpo, html=html, mensaje_id=mensaje_id, reply_to=reply_to)
    return enviar_correo_https(config, destinatario, asunto, cuerpo, html=html, mensaje_id=mensaje_id, reply_to=reply_to)


def _con_tenant(dsn: str, tenant_id: str):
    con = psycopg.connect(dsn, row_factory=dict_row)
    con.execute("SET ROLE rol_app")
    con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
    return con


def _solo_fecha(valor: Any) -> str:
    if valor is None:
        return ""
    if hasattr(valor, "isoformat"):
        return str(valor.isoformat())[:10]
    return str(valor)[:10]


def _armar_paquete_aviso(empresa: str, rol_nombre: str, filas: list[dict]) -> tuple[str, str, str]:
    """Devuelve (asunto, texto, html) de un paquete de avisos para un responsable.

    Cada aviso es una fila de la tabla (factura, emisor, fecha, total y
    hallazgos) y debajo va el detalle de cada hallazgo. El texto plano conserva
    la misma información para clientes de correo que no muestran HTML.
    """
    avisos: list[dict] = []
    for fila in filas:
        hallazgos = fila.get("hallazgos") or []
        if isinstance(hallazgos, str):
            try:
                hallazgos = json.loads(hallazgos)
            except (TypeError, ValueError):
                hallazgos = []
        if not isinstance(hallazgos, list):
            hallazgos = []
        hallazgos = [h for h in hallazgos if isinstance(h, dict)]
        emisor = str(fila.get("nombre_emisor") or fila.get("rfc_emisor") or "Proveedor").strip()
        rfc = str(fila.get("rfc_emisor") or "").strip()
        total = fila.get("total")
        moneda = str(fila.get("moneda") or "MXN").strip()
        resumen_partes = []
        for h in hallazgos:
            gravedad = str(h.get("gravedad") or "").strip().upper()
            codigo = str(h.get("codigo") or "").strip()
            if codigo:
                resumen_partes.append(f"{gravedad}: {codigo}" if gravedad else codigo)
            elif h.get("mensaje"):
                resumen_partes.append(str(h.get("mensaje")))
        resumen = "; ".join(resumen_partes[:4])
        if len(resumen_partes) > 4:
            resumen += f" (+{len(resumen_partes) - 4} más)"
        if not resumen:
            resumen = "Sin hallazgos"
        avisos.append(
            {
                "uuid": str(fila.get("uuid_cfdi") or ""),
                "emisor": emisor,
                "rfc": rfc,
                "fecha": _solo_fecha(fila.get("fecha")),
                "total": _dinero(total, moneda) if total is not None else "",
                "cuenta": str(fila.get("cuenta") or "").strip(),
                "hallazgos": hallazgos,
                "resumen": resumen,
                "bloqueos": sum(1 for h in hallazgos if str(h.get("gravedad") or "").upper() == "BLOQUEO"),
                "alertas": sum(1 for h in hallazgos if str(h.get("gravedad") or "").upper() == "ALERTA"),
            }
        )
    if not avisos:
        raise ErrorFlujo("El paquete de avisos está vacío.")
    total = len(avisos)
    total_hallazgos = sum(len(a["hallazgos"]) for a in avisos)
    bloqueos = sum(a["bloqueos"] for a in avisos)
    alertas = sum(a["alertas"] for a in avisos)
    resumen_conteo = f"{bloqueos} bloqueo(s), {alertas} alerta(s)"
    if total == 1:
        emisor_corto = avisos[0]["emisor"]
        if len(emisor_corto) > 48:
            emisor_corto = emisor_corto[:45].rstrip() + "…"
        tipo = f"{bloqueos} bloqueo(s)" if bloqueos else "alerta(s)"
        asunto = f"[Auditoría CFDI] {empresa}: {rol_nombre}, atender factura de {emisor_corto} ({tipo})"
    else:
        asunto = f"[Auditoría CFDI] {empresa}: {rol_nombre}, {total} facturas por atender ({resumen_conteo})"

    lineas = [
        f"Hola, equipo de {rol_nombre}:",
        "",
        f"El sistema de auditoría de {empresa} revisó {total} factura(s) y encontró "
        f"{total_hallazgos} hallazgo(s) ({resumen_conteo}) que corresponden a tu área.",
    ]
    if total > 1:
        lineas.append("Este paquete reúne los avisos en una sola tabla para que los atiendas por orden.")
    lineas.extend(
        [
            "",
            "| # | Factura (UUID) | Emisor | Fecha | Total | Hallazgos |",
            "|---|----------------|--------|-------|-------|-----------|",
        ]
    )
    for indice, aviso in enumerate(avisos, 1):
        emisor_celda = f"{aviso['emisor']} ({aviso['rfc']})" if aviso["rfc"] else aviso["emisor"]
        celdas = [
            str(indice),
            aviso["uuid"],
            emisor_celda.replace("|", "/"),
            aviso["fecha"],
            aviso["total"],
            aviso["resumen"].replace("|", "/"),
        ]
        lineas.append("| " + " | ".join(celdas) + " |")
    lineas.extend(["", "Detalle por factura:", ""])
    for indice, aviso in enumerate(avisos, 1):
        emisor_detalle = f"{aviso['emisor']} ({aviso['rfc']})" if aviso["rfc"] else aviso["emisor"]
        lineas.append(
            f"{indice}. Factura {aviso['uuid']} · {emisor_detalle} · "
            f"{aviso['fecha']} · {aviso['total']}"
        )
        if aviso["cuenta"]:
            lineas.append(f"   Cuenta contable: {aviso['cuenta']}")
        for h in aviso["hallazgos"]:
            lineas.append(
                f"   [{h.get('gravedad', '')}] {h.get('gate', '')} · {h.get('codigo', '')}: {h.get('mensaje', '')}"
            )
            if h.get("esperado"):
                lineas.append(f"     Esperado: {h['esperado']}")
            if h.get("encontrado"):
                lineas.append(f"     Encontrado: {h['encontrado']}")
            if h.get("accion"):
                lineas.append(f"     Acción sugerida: {h['accion']}")
        lineas.append("")
    lineas.extend(
        [
            f"Este paquete lo envía el área de Auditoría desde el sistema de auditoría de facturas de {empresa}.",
            "Si ya lo atendiste o necesitas aclarar algo, responde a este correo para dar seguimiento.",
        ]
    )
    texto = "\n".join(lineas) + "\n"

    def esc(valor: Any) -> str:
        return _html_escape(str(valor if valor is not None else ""))

    filas_html: list[str] = []
    for indice, aviso in enumerate(avisos, 1):
        emisor_html = esc(aviso["emisor"]) + (f" <span style=\"color:#666;\">({esc(aviso['rfc'])})</span>" if aviso["rfc"] else "")
        hallazgos_html = "<br>".join(
            f"<strong>[{esc(h.get('gravedad', ''))}]</strong> {esc(h.get('codigo', ''))}" for h in aviso["hallazgos"]
        ) or "Sin hallazgos"
        filas_html.append(
            "<tr>"
            f"<td style=\"text-align:right;vertical-align:top;\">{indice}</td>"
            f"<td style=\"font-family:Consolas,monospace;font-size:12px;vertical-align:top;word-break:break-all;\">{esc(aviso['uuid'])}</td>"
            f"<td style=\"vertical-align:top;\">{emisor_html}</td>"
            f"<td style=\"white-space:nowrap;vertical-align:top;\">{esc(aviso['fecha'])}</td>"
            f"<td style=\"white-space:nowrap;vertical-align:top;\">{esc(aviso['total'])}</td>"
            f"<td style=\"vertical-align:top;\">{hallazgos_html}</td>"
            "</tr>"
        )
    detalles_html: list[str] = []
    for indice, aviso in enumerate(avisos, 1):
        emisor_html = esc(aviso["emisor"]) + (f" ({esc(aviso['rfc'])})" if aviso["rfc"] else "")
        partes = [
            f"<p style=\"margin:14px 0 4px;\"><strong>{indice}. Factura </strong>"
            f"<span style=\"font-family:Consolas,monospace;font-size:12px;\">{esc(aviso['uuid'])}</span>"
            f" · {emisor_html} · {esc(aviso['fecha'])} · {esc(aviso['total'])}</p>"
        ]
        if aviso["cuenta"]:
            partes.append(f"<p style=\"margin:0 0 4px;color:#555;\">Cuenta contable: {esc(aviso['cuenta'])}</p>")
        if aviso["hallazgos"]:
            partes.append("<ul style=\"margin:4px 0 0 18px;padding:0;\">")
            for h in aviso["hallazgos"]:
                detalle = f"<strong>[{esc(h.get('gravedad', ''))}]</strong> {esc(h.get('gate', ''))} · {esc(h.get('codigo', ''))}: {esc(h.get('mensaje', ''))}"
                extras = []
                if h.get("esperado"):
                    extras.append(f"Esperado: {esc(h['esperado'])}")
                if h.get("encontrado"):
                    extras.append(f"Encontrado: {esc(h['encontrado'])}")
                if h.get("accion"):
                    extras.append(f"Acción sugerida: {esc(h['accion'])}")
                if extras:
                    detalle += "<br><span style=\"color:#555;\">" + " · ".join(extras) + "</span>"
                partes.append(f"<li style=\"margin-bottom:6px;\">{detalle}</li>")
            partes.append("</ul>")
        detalles_html.append("".join(partes))
    html = (
        "<!doctype html><html><head><meta charset=\"utf-8\"></head>"
        "<body style=\"margin:0;padding:18px;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.45;color:#222;\">"
        f"<p style=\"margin:0 0 10px;\">Hola, equipo de <strong>{esc(rol_nombre)}</strong>:</p>"
        f"<p style=\"margin:0 0 10px;\">El sistema de auditoría de {esc(empresa)} revisó {total} factura(s) y encontró "
        f"{total_hallazgos} hallazgo(s) ({esc(resumen_conteo)}) que corresponden a tu área."
        + (" Este paquete reúne los avisos en una sola tabla para que los atiendas por orden." if total > 1 else "")
        + "</p>"
        "<table cellpadding=\"6\" cellspacing=\"0\" border=\"1\" style=\"border-collapse:collapse;width:100%;font-size:13px;border-color:#d0ccc2;\">"
        "<thead><tr style=\"background-color:#f2f0eb;text-align:left;\">"
        "<th>#</th><th>Factura (UUID)</th><th>Emisor</th><th>Fecha</th><th>Total</th><th>Hallazgos</th>"
        "</tr></thead><tbody>"
        + "".join(filas_html)
        + "</tbody></table>"
        "<h3 style=\"margin:18px 0 4px;font-size:15px;\">Detalle por factura</h3>"
        + "".join(detalles_html)
        + f"<p style=\"margin:18px 0 0;color:#666;font-size:12px;\">Este paquete lo envía el área de Auditoría desde el sistema de auditoría de facturas de {esc(empresa)}. "
        "Si ya lo atendiste o necesitas aclarar algo, responde a este correo para dar seguimiento.</p>"
        "</body></html>"
    )
    return asunto, texto, html


def _marcar_grupo_omitido(con, ids: list[int], motivo: str, destinatario: str | None) -> None:
    con.execute(
        """
        UPDATE flujo_avisos
           SET estado = 'omitido', ultimo_error = %s,
               destinatario = COALESCE(%s, destinatario),
               reclamado_en = NULL, proximo_intento_en = NULL, actualizado_en = now()
         WHERE id = ANY(%s)
        """,
        (motivo, destinatario, ids),
    )


def _mensaje_id_paquete(tenant_id: str, rol: str, ids: list[int], remitente: str | None) -> str:
    """Message-ID determinista del paquete para que un rescate no duplique."""
    dominio = (remitente or "").rsplit("@", 1)[-1].strip().lower() or "auditoria.local"
    huella = hashlib.sha256(
        f"{tenant_id}:{rol}:{','.join(str(i) for i in sorted(ids))}".encode("utf-8")
    ).hexdigest()[:32]
    return f"<{huella}@{dominio}>"


def despachar_avisos(dsn: str | None = None, limite: int = 200) -> dict:
    """Reclama avisos pendientes y los envía por paquetes por empresa y responsable.

    Cada paquete reúne hasta ``avisos_por_paquete`` avisos (configurable por
    empresa; 25 por omisión) en un solo correo con una tabla. Los avisos con
    dirección de ejemplo quedan como ``omitido``; si falta configurar el correo
    saliente quedan ``pendiente`` para el siguiente ciclo. Los avisos al
    proveedor no entran aqu? hasta que se aprueban (estado ``por_aprobar``).
    Los contadores ``enviados``, ``omitidos``, ``fallidos`` y ``reintentos``
    cuentan avisos; ``correos`` cuenta los correos físicos enviados.
    """
    dsn = dsn or os.environ.get("DATABASE_URL", DSN_POR_OMISION)
    resumen = {
        "revisados": 0,
        "enviados": 0,
        "omitidos": 0,
        "sin_correo": 0,
        "fallidos": 0,
        "reintentos": 0,
        "correos": 0,
    }
    limite = max(1, min(int(limite), 500))
    max_intentos = _env_int("AUDITORIA_FLUJO_MAX_INTENTOS", 5, 1, 50)
    with psycopg.connect(dsn, row_factory=dict_row) as admin:
        admin.execute(
            """
            UPDATE flujo_avisos
               SET estado = CASE WHEN intentos + 1 >= %s THEN 'fallido' ELSE 'pendiente' END,
                   intentos = intentos + 1,
                   ultimo_error = 'El envío anterior no terminó a tiempo. Se programó un nuevo intento.',
                   proximo_intento_en = CASE WHEN intentos + 1 >= %s THEN NULL ELSE now() + interval '60 seconds' END,
                   reclamado_en = NULL,
                   actualizado_en = now()
             WHERE estado = 'enviando' AND reclamado_en < now() - interval '10 minutes'
            """,
            (max_intentos, max_intentos),
        )
        filas = admin.execute(
            """
            SELECT id, tenant_id, rol FROM flujo_avisos
             WHERE estado = 'pendiente'
               AND (proximo_intento_en IS NULL OR proximo_intento_en <= now())
             ORDER BY tenant_id, rol, id
             FOR UPDATE SKIP LOCKED
             LIMIT %s
            """,
            (limite,),
        ).fetchall()
        if not filas:
            admin.commit()
            return resumen
        ids = [fila["id"] for fila in filas]
        admin.execute(
            """
            UPDATE flujo_avisos
               SET estado = 'enviando', reclamado_en = now(), actualizado_en = now()
             WHERE id = ANY(%s)
            """,
            (ids,),
        )
        admin.commit()

    grupos: list[tuple[str, str, list[int]]] = []
    for fila in filas:
        tenant = str(fila["tenant_id"])
        rol = fila["rol"]
        if grupos and grupos[-1][0] == tenant and grupos[-1][1] == rol:
            grupos[-1][2].append(fila["id"])
        else:
            grupos.append((tenant, rol, [fila["id"]]))

    for tenant_id, rol, ids_grupo in grupos:
        resumen["revisados"] += len(ids_grupo)
        ids_finalizados: set[int] = set()
        try:
            with _con_tenant(dsn, tenant_id) as con:
                directorio = _leer_directorio(con.cursor(), tenant_id)
                destino = directorio.get(rol)
                if not destino or not destino["activo"]:
                    _marcar_grupo_omitido(con, ids_grupo, "El ?rea responsable est? inactiva en el directorio.", None)
                    con.commit()
                    resumen["omitidos"] += len(ids_grupo)
                    ids_finalizados.update(ids_grupo)
                    continue
                destinatario = destino["email"]
                if not _EMAIL_RE.match(destinatario):
                    _marcar_grupo_omitido(
                        con,
                        ids_grupo,
                        "La dirección del responsable no es válida. Corrígela y pulsa Reintentar.",
                        destinatario,
                    )
                    con.commit()
                    resumen["omitidos"] += len(ids_grupo)
                    ids_finalizados.update(ids_grupo)
                    continue
                config = config_correo_para_envio(con, tenant_id)
                sandbox_local = bool(
                    config
                    and (config.get("proveedor") or "smtp") == "smtp"
                    and es_host_local(config.get("host"))
                )
                if es_email_de_ejemplo(destinatario) and not sandbox_local:
                    _marcar_grupo_omitido(
                        con,
                        ids_grupo,
                        "La dirección del responsable es de ejemplo y no puede recibir correo real. "
                        "Escribe su correo verdadero y pulsa Reintentar.",
                        destinatario,
                    )
                    con.commit()
                    resumen["omitidos"] += len(ids_grupo)
                    ids_finalizados.update(ids_grupo)
                    continue
                if not config or not config.get("activo"):
                    con.execute(
                        """
                        UPDATE flujo_avisos
                           SET estado = 'pendiente', reclamado_en = NULL,
                               destinatario = %s,
                               ultimo_error = %s,
                               proximo_intento_en = now() + interval '60 seconds',
                               actualizado_en = now()
                         WHERE id = ANY(%s)
                        """,
                        (
                            destinatario,
                            "Falta configurar el correo saliente (SMTP o API HTTPS). El aviso se enviar? cuando lo actives.",
                            ids_grupo,
                        ),
                    )
                    con.commit()
                    resumen["sin_correo"] += len(ids_grupo)
                    ids_finalizados.update(ids_grupo)
                    continue
                fila_empresa = con.execute("SELECT nombre FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
                empresa_nombre = (fila_empresa["nombre"] if fila_empresa else None) or "la empresa"
                avisos_filas = con.execute(
                    """
                    SELECT a.id, a.uuid_cfdi, a.rol, a.hallazgos,
                           f.nombre_emisor, f.rfc_emisor, f.fecha, f.total, f.moneda,
                           au.cuenta
                      FROM flujo_avisos a
                      LEFT JOIN facturas f
                        ON f.tenant_id = a.tenant_id AND f.uuid_cfdi = a.uuid_cfdi
                      LEFT JOIN auditorias au
                        ON au.id = a.auditoria_id
                     WHERE a.id = ANY(%s)
                     ORDER BY a.id
                    """,
                    (ids_grupo,),
                ).fetchall()
                tamano = _tamano_paquete(config.get("avisos_por_paquete"))
                con.commit()
            for inicio in range(0, len(avisos_filas), tamano):
                paquete = avisos_filas[inicio : inicio + tamano]
                ids_paquete = [int(a["id"]) for a in paquete]
                asunto, cuerpo, html = _armar_paquete_aviso(empresa_nombre, destino["nombre"], paquete)
                mensaje_id = _mensaje_id_paquete(tenant_id, rol, ids_paquete, config.get("remitente_email"))
                with _con_tenant(dsn, tenant_id) as con:
                    con.execute(
                        "UPDATE flujo_avisos SET mensaje_id = %s, actualizado_en = now() WHERE id = ANY(%s)",
                        (mensaje_id, ids_paquete),
                    )
                    con.commit()
                proveedor_id: str | None = None
                error_obj: Exception | None = None
                error_texto: str | None = None
                try:
                    proveedor_id = enviar_correo(
                        config, destinatario, asunto, cuerpo, html=html, mensaje_id=mensaje_id
                    )
                except Exception as error:  # noqa: BLE001
                    error_obj = error
                    error_texto = mensaje_error_correo(error)
                with _con_tenant(dsn, tenant_id) as con:
                    if error_texto is None:
                        con.execute(
                            """
                            UPDATE flujo_avisos
                               SET estado = 'enviado', destinatario = %s, remitente = %s,
                                   asunto = %s, cuerpo = %s, mensaje_id = %s, proveedor_id = %s,
                                   intentos = intentos + 1, ultimo_error = NULL,
                                   enviado_en = now(), proximo_intento_en = NULL,
                                   reclamado_en = NULL, actualizado_en = now()
                             WHERE id = ANY(%s)
                            """,
                            (
                                destinatario, config.get("remitente_email"), asunto, cuerpo,
                                mensaje_id, proveedor_id, ids_paquete,
                            ),
                        )
                        con.commit()
                        resumen["enviados"] += len(ids_paquete)
                        resumen["correos"] += 1
                        ids_finalizados.update(ids_paquete)
                    else:
                        permanente, espera = clasificar_fallo_envio(error_obj) if error_obj else (False, None)
                        for aviso_id in ids_paquete:
                            nuevo_estado = _programar_fallo(
                                con,
                                aviso_id,
                                destinatario=destinatario,
                                remitente=config.get("remitente_email"),
                                error_texto=error_texto,
                                max_intentos=max_intentos,
                                permanente=permanente,
                                espera_segundos=espera,
                            )
                            if nuevo_estado == "fallido":
                                resumen["fallidos"] += 1
                            elif nuevo_estado == "pendiente":
                                resumen["reintentos"] += 1
                            ids_finalizados.add(aviso_id)
                        con.commit()
        except Exception as error:  # noqa: BLE001
            # Si falla la base, el descifrado o el armado del paquete, ningún
            # aviso debe quedar colgado en 'enviando'. Los paquetes ya
            # finalizados de este grupo no se tocan.
            motivo = f"No se pudo preparar el envío: {str(error)[:300]}"
            pendientes = [i for i in ids_grupo if i not in ids_finalizados]
            for aviso_id in pendientes:
                try:
                    with _con_tenant(dsn, tenant_id) as con:
                        nuevo_estado = _programar_fallo(
                            con,
                            aviso_id,
                            destinatario=None,
                            remitente=None,
                            error_texto=motivo,
                            max_intentos=max_intentos,
                        )
                        con.commit()
                        if nuevo_estado == "fallido":
                            resumen["fallidos"] += 1
                        elif nuevo_estado == "pendiente":
                            resumen["reintentos"] += 1
                except Exception:  # noqa: BLE001
                    pass
    return resumen


def _programar_fallo(
    con,
    aviso_id: int,
    *,
    destinatario: str | None,
    remitente: str | None,
    error_texto: str,
    max_intentos: int,
    permanente: bool = False,
    espera_segundos: int | None = None,
) -> str:
    """Incrementa intentos con espera exponencial y devuelve el nuevo estado.

    Un fallo permanente (credenciales rechazadas, 5xx, 400/401/403/422) pasa
    directo a ``fallido``. En los transitorios se respeta ``Retry-After`` si
    el proveedor lo envía, sin bajar de la espera exponencial normal.
    """
    actual = con.execute(
        "SELECT intentos, estado FROM flujo_avisos WHERE id = %s FOR UPDATE", (aviso_id,)
    ).fetchone()
    if not actual:
        return "perdido"
    nuevos = int(actual["intentos"] or 0) + 1
    if permanente or nuevos >= max_intentos:
        nuevo_estado = "fallido"
        proximo = None
    else:
        nuevo_estado = "pendiente"
        espera = min(60 * (2 ** (nuevos - 1)), 3600)
        if espera_segundos is not None:
            espera = max(espera, max(1, min(int(espera_segundos), 86400)))
        proximo = datetime.now(timezone.utc) + timedelta(seconds=espera)
    con.execute(
        """
        UPDATE flujo_avisos
           SET estado = %s,
               destinatario = COALESCE(%s, destinatario),
               remitente = COALESCE(%s, remitente),
               intentos = %s, ultimo_error = %s,
               proximo_intento_en = %s, reclamado_en = NULL,
               actualizado_en = now()
         WHERE id = %s
        """,
        (nuevo_estado, destinatario, remitente, nuevos, error_texto, proximo, aviso_id),
    )
    return nuevo_estado
