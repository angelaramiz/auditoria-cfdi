"""Validador de red compartido para las salidas a Internet del sistema.

Lo usan el puente entre servicios, el correo entrante (IMAP), el correo
saliente (SMTP) y las pruebas de correo. La regla es simple:

- Solo se resuelven y conectan hosts públicos.
- Se bloquean direcciones privadas, loopback, link-local, metadatos de nube,
  CGNAT, reservadas, multicast y no especificadas, tanto IPv4 como IPv6.
- Si el DNS devuelve mezcla de direcciones públicas y privadas, se rechaza.
- La única excepción es un sandbox local *explícito*: loopback cuando el
  llamador lo permite (por ejemplo un SMTP local sin cifrado) o cuando se
  activa ``AUDITORIA_PERMITIR_RED_LOCAL=1``. Aun así nunca se permite una IP
  privada que no sea loopback.
- Las peticiones HTTP del puente fijan la IP ya validada (evita DNS
  rebinding) y no siguen redirecciones.
"""

from __future__ import annotations

import http.client
import ipaddress
import os
import re
import socket
import ssl
from urllib.parse import urlsplit


class ErrorRed(ValueError):
    """Dirección o URL remota rechazada por la política de red."""


_RE_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def permitir_red_local() -> bool:
    """True solo si la instalación activó explícitamente el sandbox local."""
    return os.environ.get("AUDITORIA_PERMITIR_RED_LOCAL", "").strip().lower() in ("1", "true", "si", "sí", "yes", "on")


def normalizar_host(host: str | None) -> str:
    valor = (host or "").strip()
    if valor.startswith("[") and valor.endswith("]"):
        valor = valor[1:-1]
    return valor


def _ip(valor: str):
    try:
        direccion = ipaddress.ip_address(str(valor).strip())
    except ValueError:
        return None
    if isinstance(direccion, ipaddress.IPv6Address) and direccion.ipv4_mapped is not None:
        return direccion.ipv4_mapped
    return direccion


def es_ip_publica(valor: str) -> bool:
    """True solo para una dirección IP pública enrutable por Internet."""
    direccion = _ip(valor)
    if direccion is None:
        return False
    return bool(
        direccion.is_global
        and not direccion.is_private
        and not direccion.is_loopback
        and not direccion.is_link_local
        and not direccion.is_multicast
        and not direccion.is_reserved
        and not direccion.is_unspecified
    )


def es_ip_loopback(valor: str) -> bool:
    direccion = _ip(valor)
    return bool(direccion is not None and direccion.is_loopback)


def _permitida(ip: str, *, permitir_local: bool) -> bool:
    if es_ip_publica(ip):
        return True
    return bool(permitir_local and es_ip_loopback(ip))


def es_host_loopback(host: str | None) -> bool:
    valor = normalizar_host(host).lower()
    if not valor:
        return False
    if valor == "localhost" or valor.endswith(".localhost"):
        return True
    return es_ip_loopback(valor)


def resolver_direcciones(host: str, puerto: int, *, permitir_local: bool | None = None) -> list[str]:
    """Resuelve el host y devuelve sus IP ya validadas, o lanza ErrorRed.

    Se valida *todas* las respuestas del DNS: si alguna es privada, loopback,
    link-local o de metadatos, se rechaza el host completo.
    """
    if permitir_local is None:
        permitir_local = permitir_red_local()
    valor = normalizar_host(host)
    if not valor or len(valor) > 253 or any(c in valor for c in " \t\r\n/\\@"):
        raise ErrorRed("El servidor remoto no tiene un nombre válido.")
    literal = _ip(valor)
    if literal is not None:
        texto = str(literal)
        if not _permitida(texto, permitir_local=permitir_local):
            raise ErrorRed("El servidor apunta a una dirección de red no permitida.")
        return [texto]
    if not _RE_HOST.match(valor):
        raise ErrorRed("El servidor remoto no tiene un nombre válido.")
    if permitir_local and (valor.lower() == "localhost" or valor.lower().endswith(".localhost")):
        # No depende del archivo hosts: el sandbox local siempre es loopback.
        return ["127.0.0.1"]
    try:
        respuestas = socket.getaddrinfo(valor, int(puerto), type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError) as error:
        raise ErrorRed("No se pudo resolver el nombre del servidor remoto.") from error
    direcciones: list[str] = []
    for familia, _tipo, _proto, _canon, sockaddr in respuestas:
        if familia not in (socket.AF_INET, socket.AF_INET6) or not sockaddr:
            continue
        direccion = _ip(str(sockaddr[0]).split("%", 1)[0])
        if direccion is None:
            raise ErrorRed("El servidor resolvió a una dirección IP no válida.")
        texto = str(direccion)
        if texto not in direcciones:
            direcciones.append(texto)
    if not direcciones:
        raise ErrorRed("El servidor remoto no devolvió direcciones IP.")
    for direccion in direcciones:
        if not _permitida(direccion, permitir_local=permitir_local):
            raise ErrorRed("El servidor apunta a una dirección de red no permitida.")
    return direcciones


def ip_permitida(valor: str, *, permitir_local: bool | None = None) -> bool:
    """Comprueba la IP real a la que se conectó un socket."""
    if permitir_local is None:
        permitir_local = permitir_red_local()
    direccion = _ip(str(valor).split("%", 1)[0])
    if direccion is None:
        return False
    return _permitida(str(direccion), permitir_local=permitir_local)


def _puerto_valido(puerto: object, por_omision: int) -> int:
    if puerto in (None, ""):
        return por_omision
    if isinstance(puerto, bool):
        raise ErrorRed("El puerto remoto no es válido.")
    try:
        numero = int(puerto)
    except (TypeError, ValueError) as error:
        raise ErrorRed("El puerto remoto no es válido.") from error
    if not (1 <= numero <= 65535):
        raise ErrorRed("El puerto remoto no es válido.")
    return numero


def validar_url_publica(
    url: str,
    *,
    permitir_local: bool | None = None,
    exigir_https: bool = True,
    permitir_http_publico: bool = False,
) -> dict:
    """Valida una URL de salida y devuelve sus partes y las IP permitidas.

    Con ``exigir_https`` (por omisión) solo se acepta https. Si se permite el
    sandbox local, http solo se acepta cuando resuelve exclusivamente a
    loopback. ``permitir_http_publico`` habilita http a IPs públicas para casos
    concretos como OCSP (respuestas firmadas por la CA, sin secretos en la
    petición); nunca permite IPs privadas. Nunca se aceptan credenciales
    embebidas en la URL.
    """
    if permitir_local is None:
        permitir_local = permitir_red_local()
    valor = (url or "").strip()
    if not valor or len(valor) > 500 or any(c in valor for c in "\r\n\t "):
        raise ErrorRed("La URL del servicio remoto no es válida.")
    try:
        partes = urlsplit(valor)
    except ValueError as error:
        raise ErrorRed("La URL del servicio remoto no es válida.") from error
    esquema = (partes.scheme or "").lower()
    if esquema not in ("http", "https"):
        raise ErrorRed("La URL del servicio remoto debe empezar con https:// (o http:// solo en sandbox local).")
    if partes.username is not None or partes.password is not None:
        raise ErrorRed("La URL del servicio remoto no puede incluir usuario ni contraseña.")
    if esquema == "http" and exigir_https and not permitir_local:
        raise ErrorRed("La URL del servicio remoto debe usar https://.")
    host = partes.hostname
    if not host:
        raise ErrorRed("La URL del servicio remoto no incluye servidor.")
    try:
        puerto = _puerto_valido(partes.port, 443 if esquema == "https" else 80)
    except ValueError as error:
        raise ErrorRed("El puerto de la URL remota no es válido.") from error
    ips = resolver_direcciones(host, puerto, permitir_local=permitir_local)
    if esquema == "http" and not permitir_http_publico and not all(es_ip_loopback(ip) for ip in ips):
        raise ErrorRed("El servicio remoto debe usar https://; http:// solo se permite en loopback local.")
    return {"url": valor, "esquema": esquema, "host": host, "puerto": puerto, "ips": ips, "partes": partes}


class _ConexionFijada(http.client.HTTPConnection):
    """HTTP(S) que conecta a la IP ya validada, no a una nueva resolución DNS."""

    def __init__(self, host: str, port: int, *, ips: list[str], timeout: float, contexto: ssl.SSLContext | None = None, tls: bool = False):
        super().__init__(host, port, timeout=timeout)
        self._ips = ips
        self._contexto = contexto
        self._tls = tls

    def connect(self) -> None:
        ultimo: Exception | None = None
        for ip in self._ips:
            familia = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sock = socket.socket(familia, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect((ip, self.port))
                if self._tls:
                    assert self._contexto is not None
                    sock = self._contexto.wrap_socket(sock, server_hostname=self.host)
                self.sock = sock
                return
            except OSError as error:
                ultimo = error
                try:
                    sock.close()
                except OSError:
                    pass
        raise OSError("No se pudo establecer la conexión con el servidor remoto.") from ultimo


def pedir_http_publica(
    url: str,
    *,
    metodo: str = "GET",
    cabeceras: dict[str, str] | None = None,
    cuerpo: bytes | None = None,
    timeout: float = 30.0,
    permitir_local: bool | None = None,
    exigir_https: bool = True,
    permitir_http_publico: bool = False,
    maximo_bytes: int = 20 * 1024 * 1024,
) -> tuple[int, dict[str, str], bytes]:
    """Hace una petición HTTP(S) a una URL pública, sin seguir redirecciones."""
    datos = validar_url_publica(
        url, permitir_local=permitir_local, exigir_https=exigir_https, permitir_http_publico=permitir_http_publico
    )
    partes = datos["partes"]
    ruta = partes.path or "/"
    if partes.query:
        ruta = f"{ruta}?{partes.query}"
    tls = datos["esquema"] == "https"
    contexto = ssl.create_default_context() if tls else None
    conexion = _ConexionFijada(
        datos["host"], datos["puerto"], ips=datos["ips"], timeout=timeout, contexto=contexto, tls=tls,
    )
    try:
        conexion.request(metodo.upper(), ruta, body=cuerpo, headers=cabeceras or {})
        respuesta = conexion.getresponse()
        contenido = respuesta.read(maximo_bytes + 1)
        if len(contenido) > maximo_bytes:
            raise ErrorRed("La respuesta del servidor remoto es demasiado grande.")
        cabeceras_respuesta = {clave.lower(): valor for clave, valor in respuesta.getheaders()}
        return int(respuesta.status), cabeceras_respuesta, contenido
    except ErrorRed:
        raise
    except TimeoutError as error:
        raise ErrorRed("El servidor remoto no respondió a tiempo.") from error
    except (OSError, ssl.SSLError, http.client.HTTPException) as error:
        raise ErrorRed("No se pudo conectar con el servidor remoto.") from error
    finally:
        try:
            conexion.close()
        except OSError:
            pass
