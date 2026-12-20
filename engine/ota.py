"""Canal de actualización OTA del escritorio.

El backend consulta un manifiesto publicado en el canal ``canal-ota`` de GitHub
Releases y responde a cada escritorio si hay una versión más nueva. El
manifiesto incluye el hash SHA-256 y el tamaño de cada ejecutable para que
Electron verifique la descarga antes de ejecutarla.

Variables:
    AUDITORIA_OTA_MANIFEST_URL  URL del manifiesto (por omisión, el del canal
                                estable ``canal-ota`` del repositorio).
"""

from __future__ import annotations

import copy
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from itertools import zip_longest
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

REPO_OTA = "angelaramiz/auditoria-cfdi"
PRODUCTOS = ("auditoria", "contabilidad")
PLATAFORMAS = ("win32", "windows")
HOSTS_GITHUB = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
HOSTS_LOCALES = frozenset({"127.0.0.1", "localhost", "::1"})
URL_MANIFIESTO_POR_OMISION = (
    "https://github.com/angelaramiz/auditoria-cfdi/releases/download/canal-ota/ota-escritorio.json"
)
TTL_CACHE_SEG = 60.0
EDAD_MINIMA_FORZAR_SEG = 5.0
TIMEOUT_SEG = 10
MAX_BYTES_MANIFIESTO = 256 * 1024
MAX_BYTES_ARTEFACTO = 512 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"^\d+(?:\.\d+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

_CACHE_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"url": None, "leido_en": 0.0, "manifiesto": None}

# Compatibilidad con las pruebas existentes.
_TTL_CACHE_SEG = TTL_CACHE_SEG
_EDAD_MINIMA_FORZAR_SEG = EDAD_MINIMA_FORZAR_SEG


class ErrorOTA(ValueError):
    """Error del canal OTA con el código HTTP que debe devolver la API."""

    def __init__(self, mensaje: str, estado: int = 503) -> None:
        super().__init__(mensaje)
        self.estado = estado


def limpiar_cache() -> None:
    """Olvida el manifiesto guardado (pruebas o cambio de configuración)."""
    with _CACHE_LOCK:
        _CACHE.update({"url": None, "leido_en": 0.0, "manifiesto": None})


def _permitir_http_local() -> bool:
    return (os.environ.get("AUDITORIA_OTA_PERMITIR_HTTP") or "").strip() == "1"


def url_manifiesto() -> str:
    return (os.environ.get("AUDITORIA_OTA_MANIFEST_URL") or URL_MANIFIESTO_POR_OMISION).strip()


def _url_destino_permitida(valor: str) -> bool:
    try:
        destino = urlsplit(str(valor or "").strip())
        host = destino.hostname
    except ValueError:
        return False
    if destino.username or destino.password:
        return False
    if destino.scheme == "https" and host in HOSTS_GITHUB:
        return True
    return bool(_permitir_http_local() and destino.scheme == "http" and host in HOSTS_LOCALES)


class _RedireccionesSeguras(urllib.request.HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        siguiente = urljoin(req.full_url, newurl)
        if not _url_destino_permitida(siguiente):
            raise urllib.error.URLError("El canal OTA intentó redirigir a una dirección no permitida.")
        return super().redirect_request(req, fp, code, msg, headers, siguiente)


def _version_partes(valor: str) -> tuple[tuple[int, int, int, int], str]:
    texto = str(valor or "").strip()
    if texto[:1] in ("v", "V"):
        texto = texto[1:]
    if not _VERSION.match(texto):
        raise ErrorOTA(f"Versión inválida: {valor!r}.", 400)
    sin_build = texto.split("+", 1)[0]
    nucleo, _, pre = sin_build.partition("-")
    numeros = [int(parte) for parte in nucleo.split(".")]
    while len(numeros) < 4:
        numeros.append(0)
    return (numeros[0], numeros[1], numeros[2], numeros[3]), pre


def _comparar_prerelease(izquierda: str, derecha: str) -> int:
    for a, b in zip_longest(izquierda.split("."), derecha.split(".")):
        if a is None:
            return -1
        if b is None:
            return 1
        if a.isdigit() and b.isdigit():
            if int(a) != int(b):
                return 1 if int(a) > int(b) else -1
        elif a.isdigit():
            return -1
        elif b.isdigit():
            return 1
        elif a != b:
            return 1 if a > b else -1
    return 0


def comparar_versiones(izquierda: str, derecha: str) -> int:
    """Devuelve 1 si izquierda > derecha, -1 si menor y 0 si son iguales."""
    num_izq, pre_izq = _version_partes(izquierda)
    num_der, pre_der = _version_partes(derecha)
    if num_izq != num_der:
        return 1 if num_izq > num_der else -1
    if pre_izq == pre_der:
        return 0
    if not pre_izq:
        return 1
    if not pre_der:
        return -1
    return _comparar_prerelease(pre_izq, pre_der)


def _url_artefacto_valida(valor: str, version: str, nombre: str) -> bool:
    try:
        destino = urlsplit(str(valor or "").strip())
        host = destino.hostname
    except ValueError:
        return False
    if _permitir_http_local() and destino.scheme == "http" and host in HOSTS_LOCALES and not destino.username:
        return True
    if destino.scheme != "https" or destino.username or destino.password or destino.query or destino.fragment:
        return False
    if host != "github.com":
        return False
    esperado = f"/{REPO_OTA}/releases/download/escritorio-v{version}/{quote(nombre, safe='')}"
    return destino.path == esperado


def _validar_artefacto(datos: Any, campo: str, producto: str, version: str) -> dict:
    if not isinstance(datos, dict):
        raise ErrorOTA(f"El manifiesto no incluye {campo} válido para {producto}.")
    nombre = str(datos.get("nombre") or "").strip()
    if not nombre or nombre != os.path.basename(nombre) or not nombre.lower().endswith(".exe"):
        raise ErrorOTA(f"El nombre de {campo} de {producto} no es un ejecutable válido.")
    url = str(datos.get("url") or "").strip()
    if not _url_artefacto_valida(url, version, nombre):
        raise ErrorOTA(
            f"La URL de {campo} de {producto} no corresponde al release oficial escritorio-v{version}."
        )
    sha256 = str(datos.get("sha256") or "").strip().lower()
    if not _SHA256.match(sha256):
        raise ErrorOTA(f"El SHA-256 de {campo} de {producto} no es válido.")
    crudo_tamano = datos.get("tamano")
    if isinstance(crudo_tamano, bool):
        raise ErrorOTA(f"El tamaño de {campo} de {producto} no es válido.")
    try:
        tamano = int(crudo_tamano)
    except (TypeError, ValueError) as error:
        raise ErrorOTA(f"El tamaño de {campo} de {producto} no es válido.") from error
    if tamano <= 0 or tamano > MAX_BYTES_ARTEFACTO:
        raise ErrorOTA(f"El tamaño de {campo} de {producto} está fuera del rango permitido.")
    return {"nombre": nombre, "url": url, "sha256": sha256, "tamano": tamano}


def validar_manifiesto(datos: Any) -> dict:
    """Valida y normaliza el manifiesto OTA; lanza ErrorOTA si no sirve."""
    if not isinstance(datos, dict):
        raise ErrorOTA("El manifiesto OTA no es un objeto JSON.")
    version = str(datos.get("version") or "").strip().lstrip("vV")
    try:
        _version_partes(version)
    except ErrorOTA as error:
        raise ErrorOTA("El manifiesto OTA no tiene una versión válida.") from error
    productos_origen = datos.get("productos")
    if not isinstance(productos_origen, dict) or not productos_origen:
        raise ErrorOTA("El manifiesto OTA no contiene productos.")
    productos: dict[str, dict] = {}
    for producto, valor in productos_origen.items():
        if producto not in PRODUCTOS:
            continue
        if not isinstance(valor, dict):
            raise ErrorOTA(f"Los datos de {producto} en el manifiesto no son válidos.")
        artefactos: dict[str, dict] = {
            "instalador": _validar_artefacto(valor.get("instalador"), "instalador", producto, version),
        }
        if valor.get("portable") is not None:
            artefactos["portable"] = _validar_artefacto(valor.get("portable"), "portable", producto, version)
        productos[producto] = artefactos
    if not productos:
        raise ErrorOTA("El manifiesto OTA no contiene un producto conocido.")
    notas = datos.get("notas")
    publicado_en = datos.get("publicado_en")
    return {
        "version": version,
        "notas": str(notas).strip()[:4000] if isinstance(notas, str) else "",
        "publicado_en": str(publicado_en).strip()[:64] if isinstance(publicado_en, str) else None,
        "productos": productos,
    }


def validar_consulta(producto: str, version: str, plataforma: str) -> tuple[str, str, str]:
    """Valida producto, versión y plataforma antes de consultar el manifiesto."""
    producto = str(producto or "").strip().lower()
    if producto not in PRODUCTOS:
        raise ErrorOTA(f"Producto desconocido: {producto or '(vacío)'}.", 404)
    plataforma = str(plataforma or "").strip().lower()
    if plataforma not in PLATAFORMAS:
        raise ErrorOTA(f"No hay actualizaciones para la plataforma {plataforma or '(vacía)'}.", 404)
    version = str(version or "").strip().lstrip("vV")
    _version_partes(version)
    return producto, version, plataforma


def _leer_json(url: str) -> Any:
    if not _url_destino_permitida(url):
        raise ErrorOTA("La URL del manifiesto OTA debe usar HTTPS en GitHub.")
    peticion = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "User-Agent": "Auditoria-CFDI-OTA/1",
        },
    )
    abridor = urllib.request.build_opener(_RedireccionesSeguras())
    with abridor.open(peticion, timeout=TIMEOUT_SEG) as respuesta:
        estado = getattr(respuesta, "status", 200)
        if estado != 200:
            raise ErrorOTA(f"El canal de actualizaciones respondió HTTP {estado}.")
        crudo = respuesta.read(MAX_BYTES_MANIFIESTO + 1)
    if len(crudo) > MAX_BYTES_MANIFIESTO:
        raise ErrorOTA("El manifiesto OTA excede el tamaño permitido.")
    try:
        return json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ErrorOTA("El canal de actualizaciones respondió con JSON inválido.") from error


def _cache_vigente(url: str, forzar: bool, ahora: float) -> dict | None:
    if _CACHE["url"] == url and _CACHE["manifiesto"] is not None:
        edad = ahora - float(_CACHE["leido_en"])
        if edad < _TTL_CACHE_SEG and (not forzar or edad < _EDAD_MINIMA_FORZAR_SEG):
            return copy.deepcopy(_CACHE["manifiesto"])
    return None


def leer_manifiesto(forzar: bool = False) -> dict:
    """Devuelve el manifiesto validado, con caché y una sola descarga a la vez."""
    url = url_manifiesto()
    if not _url_destino_permitida(url):
        raise ErrorOTA("La URL del manifiesto OTA debe usar HTTPS en GitHub.")
    with _CACHE_LOCK:
        guardado = _cache_vigente(url, forzar, time.monotonic())
    if guardado is not None:
        return guardado
    # Single-flight: si otra petición ya está descargando, espera y reutiliza su resultado.
    with _FETCH_LOCK:
        with _CACHE_LOCK:
            guardado = _cache_vigente(url, forzar, time.monotonic())
        if guardado is not None:
            return guardado
        try:
            datos = _leer_json(url)
        except ErrorOTA:
            raise
        except urllib.error.HTTPError as error:
            raise ErrorOTA(
                f"No se pudo consultar el canal de actualizaciones (HTTP {error.code})."
            ) from error
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as error:
            raise ErrorOTA("No se pudo consultar el canal de actualizaciones del escritorio.") from error
        manifiesto = validar_manifiesto(datos)
        with _CACHE_LOCK:
            _CACHE.update({"url": url, "leido_en": time.monotonic(), "manifiesto": manifiesto})
        return copy.deepcopy(manifiesto)


def resolver_actualizacion(
    manifiesto: dict,
    producto: str,
    version_actual: str,
    plataforma: str = "win32",
) -> dict:
    """Compara la versión del escritorio con la publicada en el manifiesto."""
    producto, version_actual, _plataforma = validar_consulta(producto, version_actual, plataforma)
    publicado = validar_manifiesto(manifiesto)
    artefactos = publicado["productos"].get(producto)
    if not artefactos:
        raise ErrorOTA(f"El canal no tiene una versión publicada para {producto}.", 404)
    disponible = publicado["version"]
    hay_actualizacion = comparar_versiones(disponible, version_actual) > 0
    return {
        "producto": producto,
        "version_actual": version_actual,
        "version_disponible": disponible,
        "hay_actualizacion": hay_actualizacion,
        "notas": publicado["notas"],
        "publicado_en": publicado["publicado_en"],
        "instalador": artefactos.get("instalador") if hay_actualizacion else None,
        "portable": artefactos.get("portable") if hay_actualizacion else None,
    }
