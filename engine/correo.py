"""Canal de correo M4: lectura IMAP con contraseña de aplicación u OAuth2.

Reglas de la casa que este módulo hace cumplir:

- Solo se leen cabeceras y adjuntos; el buzón no se copia a la base.
- El remitente propone, el XML decide: los remitentes permitidos se configuran
  por empresa (correo exacto o dominio). Un remitente desconocido va a
  cuarentena visible y su mensaje no entra a la cola.
- Adjuntos con macros o ejecutables se rechazan antes de tocar el cargador.
- Todo adjunto aceptado pasa por el mismo contrato de ingesta que la API y el
  escritorio: mismo SHA-256, misma deduplicación, misma cola y mismo motor.
- Al terminar de procesar un mensaje se marca como leído en el buzón. Si el
  proceso falla a medias, el mensaje sigue sin leer y el reintento no duplica
  lo que ya había entrado.

OAuth2 soporta Gmail y Microsoft 365. La configuración (contraseña o tokens)
vive cifrada en ``canales_config`` y se descifra solo en el worker.
"""

from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import imaplib
import io
import json
import ipaddress
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from email.utils import parseaddr

import red_segura
import almacen
from contrato_ingesta import recibir_archivo

EXT_PERMITIDAS = {".xml", ".pdf", ".zip", ".xlsx", ".csv", ".tsv"}
EXT_PELIGROSAS = {
    ".exe", ".bat", ".cmd", ".com", ".scr", ".pif", ".msi", ".ps1", ".vbs", ".vbe",
    ".js", ".jse", ".wsf", ".wsh", ".hta", ".lnk", ".reg", ".jar", ".docm", ".xlsm",
    ".pptm", ".dotm", ".xlam",
}
EXT_CON_MACROS = {".xlsm", ".docm", ".pptm", ".dotm", ".xlam"}
RE_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
RE_CARPETA = re.compile(r"^[A-Za-z0-9._/\[\] -]{1,80}$")
RE_REMITENTE = re.compile(r"^[A-Za-z0-9._@+*-]+$")
PROVEEDORES_OAUTH = {
    "gmail": {
        "token_url": "https://oauth2.googleapis.com/token",
        "scope": None,
    },
    "microsoft365": {
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scope": "https://outlook.office365.com/IMAP.AccessAsUser.All offline_access",
    },
}
INTERVALO_SONDEO = 300
MAX_MENSAJES = 50
MAX_ADJUNTOS_CORREO = 20
MAX_BYTES_MENSAJE = 25 * 1024 * 1024
_SEGURIDADES_IMAP = ("ssl", "starttls", "ninguna")


def _max_adjuntos_correo() -> int:
    try:
        valor = int(os.environ.get("AUDITORIA_CORREO_MAX_ADJUNTOS", str(MAX_ADJUNTOS_CORREO)))
    except (TypeError, ValueError):
        valor = MAX_ADJUNTOS_CORREO
    return max(1, min(valor, 100))


def _max_bytes_mensaje() -> int:
    try:
        valor = int(os.environ.get("AUDITORIA_CORREO_MAX_BYTES", str(MAX_BYTES_MENSAJE)))
    except (TypeError, ValueError):
        valor = MAX_BYTES_MENSAJE
    return max(1024 * 1024, min(valor, 100 * 1024 * 1024))


class ErrorCorreo(ValueError):
    """Falla de configuración o del buzón con un mensaje legible."""


# --- configuración --------------------------------------------------------
def _texto(valor, campo: str, *, requerido: bool = True, maximo: int = 500) -> str | None:
    if valor is None or valor == "":
        if requerido:
            raise ErrorCorreo(f"Falta el campo {campo} en la configuración del correo.")
        return None
    if not isinstance(valor, str):
        raise ErrorCorreo(f"El campo {campo} debe ser texto.")
    if "\r" in valor or "\n" in valor:
        raise ErrorCorreo(f"El campo {campo} no puede tener saltos de línea.")
    limpio = valor.strip()
    if not limpio and requerido:
        raise ErrorCorreo(f"Falta el campo {campo} en la configuración del correo.")
    if len(limpio) > maximo:
        raise ErrorCorreo(f"El campo {campo} es demasiado largo.")
    return limpio or None


def validar_config_imap(config: object) -> dict:
    """Valida y normaliza la configuración de un buzón. Lanza ErrorCorreo."""
    if not isinstance(config, dict):
        raise ErrorCorreo("La configuración del buzón debe ser un objeto.")
    host = _texto(config.get("host"), "host", maximo=253)
    if not RE_HOST.match(host):
        raise ErrorCorreo("El servidor IMAP (host) no tiene un formato válido.")
    seguridad = config.get("seguridad") or "ssl"
    if not isinstance(seguridad, str) or seguridad.strip().lower() not in _SEGURIDADES_IMAP:
        raise ErrorCorreo("La seguridad IMAP debe ser ssl, starttls o ninguna.")
    seguridad = seguridad.strip().lower()
    puerto = config.get("puerto")
    if puerto in (None, ""):
        puerto = 993 if seguridad == "ssl" else (1143 if seguridad == "ninguna" else 143)
    if isinstance(puerto, bool) or not isinstance(puerto, int) or not (1 <= puerto <= 65535):
        raise ErrorCorreo("El puerto IMAP debe ser un número entre 1 y 65535.")
    if seguridad == "ssl" and puerto != 993:
        raise ErrorCorreo("El puerto IMAP con SSL debe ser 993.")
    if seguridad == "starttls" and puerto != 143:
        raise ErrorCorreo("El puerto IMAP con STARTTLS debe ser 143.")
    if seguridad == "ninguna":
        if not red_segura.es_host_loopback(host):
            raise ErrorCorreo("El IMAP sin cifrado solo se permite con un servidor local de pruebas (127.0.0.1 o localhost).")
        if not red_segura.permitir_red_local():
            raise ErrorCorreo(
                "El IMAP sin cifrado es un sandbox local: activa AUDITORIA_PERMITIR_RED_LOCAL=1 en este equipo para usarlo."
            )
        if not (1024 <= puerto <= 65535):
            raise ErrorCorreo("El puerto IMAP local sin cifrado debe estar entre 1024 y 65535.")
    literal = None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not red_segura.es_ip_publica(str(literal)) and not (
            red_segura.es_ip_loopback(str(literal)) and red_segura.permitir_red_local()
        ):
            raise ErrorCorreo("El servidor IMAP apunta a una dirección de red no permitida.")
    usuario = _texto(config.get("usuario"), "usuario", maximo=320)
    autenticacion = config.get("autenticacion")
    if autenticacion is None:
        autenticacion = "password" if config.get("password") else "oauth2"
    if autenticacion not in ("password", "oauth2"):
        raise ErrorCorreo("La autenticación del buzón debe ser 'password' u 'oauth2'.")

    normalizada: dict = {
        "host": host,
        "puerto": puerto,
        "seguridad": seguridad,
        "usuario": usuario,
        "autenticacion": autenticacion,
    }
    if autenticacion == "password":
        password = _texto(config.get("password"), "password", maximo=500)
        normalizada["password"] = password
    else:
        oauth = config.get("oauth2")
        if not isinstance(oauth, dict):
            raise ErrorCorreo("La autenticación OAuth2 requiere el objeto oauth2.")
        proveedor = _texto(oauth.get("proveedor"), "oauth2.proveedor", maximo=40).lower()
        if proveedor not in PROVEEDORES_OAUTH:
            raise ErrorCorreo("El proveedor OAuth2 debe ser 'gmail' o 'microsoft365'.")
        access_token = _texto(oauth.get("access_token"), "oauth2.access_token", requerido=False, maximo=4096)
        refresh_token = _texto(oauth.get("refresh_token"), "oauth2.refresh_token", requerido=False, maximo=4096)
        if not access_token and not refresh_token:
            raise ErrorCorreo("OAuth2 requiere access_token o refresh_token.")
        oauth_limpio: dict = {"proveedor": proveedor}
        if access_token:
            oauth_limpio["access_token"] = access_token
        if refresh_token:
            client_id = _texto(oauth.get("client_id"), "oauth2.client_id", maximo=300)
            client_secret = _texto(oauth.get("client_secret"), "oauth2.client_secret", requerido=False, maximo=500) or ""
            oauth_limpio.update({"refresh_token": refresh_token, "client_id": client_id, "client_secret": client_secret})
        normalizada["oauth2"] = oauth_limpio

    carpeta = config.get("carpeta") or "INBOX"
    if not isinstance(carpeta, str) or not RE_CARPETA.match(carpeta.strip()):
        raise ErrorCorreo("La carpeta del buzón tiene caracteres no permitidos.")
    normalizada["carpeta"] = carpeta.strip()

    remitentes = config.get("remitentes_permitidos")
    if not isinstance(remitentes, list) or not remitentes:
        raise ErrorCorreo("Indica al menos un remitente o dominio permitido (remitentes_permitidos).")
    if len(remitentes) > 200:
        raise ErrorCorreo("La lista de remitentes permitidos es demasiado larga.")
    limpios: list[str] = []
    for entrada in remitentes:
        if not isinstance(entrada, str) or not entrada.strip():
            raise ErrorCorreo("Cada remitente permitido debe ser un correo o dominio no vacío.")
        valor = entrada.strip().lower()
        if not RE_REMITENTE.match(valor):
            raise ErrorCorreo(f"Remitente permitido con formato inválido: {entrada!r}.")
        if valor not in limpios:
            limpios.append(valor)
    normalizada["remitentes_permitidos"] = limpios

    mapeo = config.get("mapeo")
    if mapeo not in (None, ""):
        mapeo = _texto(mapeo, "mapeo", maximo=80)
        normalizada["mapeo"] = mapeo
    else:
        normalizada["mapeo"] = None

    intervalo = config.get("intervalo_segundos", INTERVALO_SONDEO)
    if isinstance(intervalo, bool) or not isinstance(intervalo, int) or not (60 <= intervalo <= 86400):
        raise ErrorCorreo("intervalo_segundos debe ser un entero entre 60 y 86400.")
    normalizada["intervalo_segundos"] = intervalo

    maximo = config.get("max_mensajes", MAX_MENSAJES)
    if isinstance(maximo, bool) or not isinstance(maximo, int) or not (1 <= maximo <= 200):
        raise ErrorCorreo("max_mensajes debe ser un entero entre 1 y 200.")
    normalizada["max_mensajes"] = maximo
    return normalizada


def remitente_permitido(remitente: str, permitidos: list[str]) -> bool:
    """True si el correo coincide con un remitente exacto o un dominio permitido."""
    direccion = parseaddr(remitente or "")[1].strip().lower()
    if "@" not in direccion:
        return False
    dominio = direccion.rsplit("@", 1)[1]
    for entrada in permitidos or []:
        valor = str(entrada).strip().lower()
        if not valor:
            continue
        if "@" in valor and not valor.startswith("@"):
            if direccion == valor:
                return True
            continue
        base = valor.lstrip("@*.")
        if base and (dominio == base or dominio.endswith("." + base)):
            return True
    return False


# --- OAuth2 ---------------------------------------------------------------
def _http_form(url: str, campos: dict, cabeceras: dict | None = None) -> tuple[int, dict]:
    datos = urllib.parse.urlencode(campos).encode("utf-8")
    peticion = urllib.request.Request(
        url,
        data=datos,
        headers={"Content-Type": "application/x-www-form-urlencoded", **(cabeceras or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(peticion, timeout=20) as respuesta:
            return respuesta.status, json.loads(respuesta.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        texto = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(texto)
        except json.JSONDecodeError:
            return error.code, {"error": texto[:300]}
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, {"error": f"sin conexión: {error}"}


def obtener_token_oauth(config: dict, transporte_http=None) -> str:
    """Devuelve un access token vigente, renovándolo con refresh_token si hace falta."""
    oauth = config.get("oauth2") or {}
    proveedor = oauth.get("proveedor")
    datos_proveedor = PROVEEDORES_OAUTH.get(proveedor)
    if not datos_proveedor:
        raise ErrorCorreo("Proveedor OAuth2 desconocido.")
    refresh_token = oauth.get("refresh_token")
    if refresh_token and oauth.get("client_id"):
        campos = {
            "client_id": oauth["client_id"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if oauth.get("client_secret"):
            campos["client_secret"] = oauth["client_secret"]
        if datos_proveedor["scope"]:
            campos["scope"] = datos_proveedor["scope"]
        transporte = transporte_http or _http_form
        estado, datos = transporte(datos_proveedor["token_url"], campos)
        if estado != 200 or not isinstance(datos, dict) or not datos.get("access_token"):
            detalle = ""
            if isinstance(datos, dict):
                partes = [str(datos.get(clave)) for clave in ("error", "error_description") if datos.get(clave)]
                detalle = ": ".join(partes)[:300]
            raise ErrorCorreo(f"El proveedor OAuth2 rechazó la renovación del token ({estado}): {detalle}")
        return str(datos["access_token"])
    if oauth.get("access_token"):
        return str(oauth["access_token"])
    raise ErrorCorreo("Falta access_token o refresh_token para OAuth2.")


# --- conexión IMAP --------------------------------------------------------
class BuzonIMAP:
    """Cliente IMAP mínimo: buscar no leídos, leer el mensaje y marcarlo leído."""

    def __init__(self, config: dict, *, transporte_http=None, tiempo_limite: float = 30.0):
        self.config = config
        self.transporte_http = transporte_http
        self.tiempo_limite = tiempo_limite
        self._imap = None

    @staticmethod
    def _verificar_par(imap, permitir_local: bool) -> None:
        sock = getattr(imap, "sock", None)
        if sock is None:
            return
        try:
            par = sock.getpeername()
            ip = par[0] if isinstance(par, (tuple, list)) and par else ""
        except OSError:
            return
        if ip and not red_segura.ip_permitida(str(ip), permitir_local=permitir_local):
            raise ErrorCorreo("El servidor IMAP apunta a una dirección de red no permitida.")

    def conectar(self) -> None:
        config = self.config
        host = config["host"]
        puerto = int(config.get("puerto", 993))
        seguridad = (config.get("seguridad") or "ssl").strip().lower()
        permitir_local = red_segura.permitir_red_local()
        try:
            red_segura.resolver_direcciones(host, puerto, permitir_local=permitir_local)
        except red_segura.ErrorRed as error:
            raise ErrorCorreo(str(error)) from error
        contexto = ssl.create_default_context()
        imap = None
        try:
            if seguridad == "ssl":
                imap = imaplib.IMAP4_SSL(
                    host, puerto, timeout=self.tiempo_limite, ssl_context=contexto,
                )
                self._verificar_par(imap, permitir_local)
            else:
                imap = imaplib.IMAP4(host, puerto, timeout=self.tiempo_limite)
                self._verificar_par(imap, permitir_local)
                if seguridad == "starttls":
                    imap.starttls(ssl_context=contexto)
            if config.get("autenticacion") == "oauth2":
                token = obtener_token_oauth(config, self.transporte_http)
                cadena = f"user={config['usuario']}\x01auth=Bearer {token}\x01\x01".encode("utf-8")
                typ, datos = imap.authenticate("XOAUTH2", lambda _desafio: cadena)
            else:
                typ, datos = imap.login(config["usuario"], config.get("password") or "")
            if typ != "OK":
                raise ErrorCorreo("El buzón rechazó las credenciales.")
            carpeta = config.get("carpeta") or "INBOX"
            if '"' in carpeta or "\\" in carpeta:
                raise ErrorCorreo("La carpeta del buzón no puede contener comillas ni diagonales invertidas.")
            seleccion = f'"{carpeta}"' if " " in carpeta else carpeta
            typ, datos = imap.select(seleccion, readonly=False)
            if typ != "OK":
                raise ErrorCorreo(f"No se pudo abrir la carpeta {carpeta!r} del buzón.")
            self._imap = imap
        except ErrorCorreo:
            self._cerrar_silencioso(imap)
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            self._cerrar_silencioso(imap)
            raise ErrorCorreo(
                "No se pudo conectar o autenticar con el buzón. Revisa el servidor, el puerto, la seguridad y las credenciales."
            ) from error

    @staticmethod
    def _cerrar_silencioso(imap) -> None:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass

    def cerrar(self) -> None:
        if self._imap is not None:
            self._cerrar_silencioso(self._imap)
            self._imap = None

    def __enter__(self) -> "BuzonIMAP":
        self.conectar()
        return self

    def __exit__(self, *_exc) -> bool:
        self.cerrar()
        return False

    def buscar_no_leidos(self) -> list[str]:
        typ, datos = self._imap.uid("search", None, "UNSEEN")
        if typ != "OK":
            raise ErrorCorreo("El buzón no respondió a la búsqueda de mensajes no leídos.")
        salida: list[str] = []
        for parte in datos or []:
            if isinstance(parte, (bytes, bytearray)):
                salida.extend(parte.decode("ascii", "replace").split())
        return salida

    def tamano(self, uid: str) -> int | None:
        """Consulta RFC822.SIZE antes de descargar el mensaje completo."""
        typ, datos = self._imap.uid("fetch", str(uid), "(RFC822.SIZE)")
        if typ != "OK":
            return None
        for elemento in datos or []:
            trozos: list[bytes] = []
            if isinstance(elemento, tuple):
                trozos.extend(x for x in elemento if isinstance(x, (bytes, bytearray)))
            elif isinstance(elemento, (bytes, bytearray)):
                trozos.append(elemento)
            for trozo in trozos:
                encontrado = re.search(rb"RFC822\.SIZE\s+(\d+)", bytes(trozo), re.IGNORECASE)
                if encontrado:
                    return int(encontrado.group(1))
        return None

    def leer(self, uid: str) -> bytes:
        typ, datos = self._imap.uid("fetch", str(uid), "(BODY.PEEK[])")
        if typ != "OK":
            raise ErrorCorreo(f"No se pudo leer el mensaje {uid} del buzón.")
        trozos: list[bytes] = []
        for elemento in datos or []:
            if isinstance(elemento, tuple) and len(elemento) >= 2 and isinstance(elemento[1], (bytes, bytearray)):
                trozos.append(bytes(elemento[1]))
        if not trozos:
            raise ErrorCorreo(f"El mensaje {uid} llegó sin contenido legible.")
        return b"".join(trozos)

    def marcar_leido(self, uid: str) -> None:
        typ, datos = self._imap.uid("store", str(uid), "+FLAGS", "(\\Seen)")
        if typ != "OK":
            raise ErrorCorreo(f"No se pudo marcar como leído el mensaje {uid}.")


def abrir_buzon_imap(config: dict) -> BuzonIMAP:
    return BuzonIMAP(config)


# --- MIME y seguridad de adjuntos -----------------------------------------
def _extraer_adjuntos(crudo: bytes, *, max_adjuntos: int | None = None) -> tuple[str, str, list[tuple[str, bytes]], bool]:
    mensaje = email.message_from_bytes(crudo, policy=email.policy.default)
    remitente = parseaddr(str(mensaje.get("From", "") or ""))[1].strip().lower()
    asunto = " ".join(str(mensaje.get("Subject", "") or "").split())[:200]
    adjuntos: list[tuple[str, bytes]] = []
    excedido = False
    for parte in mensaje.walk():
        if parte.is_multipart():
            continue
        nombre = parte.get_filename()
        if not nombre:
            continue
        nombre_limpio = os.path.basename(str(nombre).replace("\\", "/")).strip()[:180]
        if not nombre_limpio:
            continue
        if max_adjuntos is not None and len(adjuntos) >= max_adjuntos:
            excedido = True
            break
        datos = parte.get_payload(decode=True)
        if datos is None:
            continue
        adjuntos.append((nombre_limpio, bytes(datos)))
    return remitente, asunto, adjuntos, excedido


def extraer_adjuntos(crudo: bytes, *, max_adjuntos: int | None = None) -> tuple[str, str, list[tuple[str, bytes]]]:
    """Devuelve (remitente, asunto, [(nombre, bytes)]) sin guardar el cuerpo.

    Si se indica ``max_adjuntos`` se corta en ese número; el llamador que
    necesite saber si se excedió el tope usa ``_extraer_adjuntos``.
    """
    remitente, asunto, adjuntos, _excedido = _extraer_adjuntos(crudo, max_adjuntos=max_adjuntos)
    return remitente, asunto, adjuntos


def autenticacion_fallida(crudo: bytes) -> str | None:
    """Devuelve el motivo si Authentication-Results reporta SPF/DKIM/DMARC fallido."""
    mensaje = email.message_from_bytes(crudo, policy=email.policy.default)
    cabeceras = [str(valor) for valor in (mensaje.get_all("Authentication-Results") or [])]
    if not cabeceras:
        return None
    texto = " ".join(cabeceras).lower()
    for indicador in ("spf", "dkim", "dmarc"):
        encontrado = re.search(rf"\b{indicador}\s*=\s*(fail|softfail|hardfail|permerror)\b", texto)
        if encontrado:
            return f"{indicador}={encontrado.group(1)}"
    return None


def motivo_peligro(nombre: str, datos: bytes) -> str | None:
    """Motivo por el que un adjunto no debe entrar, o None si es seguro de leer."""
    extension = os.path.splitext(nombre or "")[1].lower()
    if extension in EXT_CON_MACROS:
        return "archivo con macros habilitadas"
    if extension in EXT_PELIGROSAS:
        return f"extensión peligrosa ({extension})"
    cabecera = datos[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if datos[:2] == b"MZ" or datos[:4] == b"\x7fELF" or cabecera.startswith(b"#!"):
        return "parece un ejecutable o script"
    if datos[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(datos)) as paquete:
                for info in paquete.infolist():
                    if info.filename.lower().replace("\\", "/").endswith("vbaproject.bin"):
                        return "el paquete contiene macros (vbaProject.bin)"
        except zipfile.BadZipFile:
            pass
    return None


# --- revisión del buzón ---------------------------------------------------
def _cuarentena(con, tenant_id, motivo: str, nombre: str, sha: str | None, tamano: int, bitacora, extra: dict | None = None) -> None:
    con.execute(
        "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
        (str(tenant_id), "correo", motivo, (nombre or "")[:200], sha, int(tamano), "correo"),
    )
    if bitacora:
        bitacora(
            con, tenant_id, None, "cuarentena_canal",
            {"prefijo": "correo", "motivo": motivo, "nombre": (nombre or "")[:200], **(extra or {})},
        )


def revisar_buzon(
    con,
    tenant_id,
    config_id,
    config: dict,
    *,
    abrir_buzon=None,
    bitacora=None,
) -> dict:
    """Lee los mensajes no leídos del buzón y encola sus adjuntos válidos.

    La conexión ``con`` ya viene con rol_app y la empresa fijada para RLS.
    Devuelve un resumen con contadores; los errores de configuración o del
    buzón lanzan ErrorCorreo y el trabajo queda fallido sin marcar mensajes.
    """
    datos_config = validar_config_imap(config)
    # El commit por mensaje termina la transacción y, con él, un set_config
    # local. Fijamos la empresa a nivel de sesión en esta conexión del worker
    # para que la cuarentena y la bitácora sigan pasando FORCE RLS.
    con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    mapeo = datos_config.get("mapeo")
    if mapeo:
        plantilla = con.execute(
            "SELECT 1 FROM canales_config WHERE tipo = 'excel_mapeo' AND nombre = %s AND activo",
            (mapeo,),
        ).fetchone()
        if not plantilla:
            raise ErrorCorreo(f"La plantilla de mapeo {mapeo!r} no existe o está inactiva.")

    resumen = {
        "correo_config_id": str(config_id),
        "mensajes": 0,
        "adjuntos": 0,
        "encolados": 0,
        "duplicados": 0,
        "cuarentena": 0,
    }
    max_adjuntos = _max_adjuntos_correo()
    max_bytes = _max_bytes_mensaje()
    fabricar = abrir_buzon or abrir_buzon_imap

    def confirmar_y_marcar(buzon, uid: str) -> None:
        # Primero se confirma el mensaje en la base y solo después se marca
        # \Seen. Si el commit falla, el mensaje sigue UNSEEN y se reintenta.
        con.commit()
        buzon.marcar_leido(uid)

    with fabricar(datos_config) as buzon:
        uids = buzon.buscar_no_leidos()[: datos_config["max_mensajes"]]
        for uid in uids:
            tamano = buzon.tamano(uid) if hasattr(buzon, "tamano") else None
            if tamano is not None and int(tamano) > max_bytes:
                _cuarentena(
                    con,
                    tenant_id,
                    "mensaje_grande",
                    f"mensaje {uid}",
                    None,
                    int(tamano),
                    bitacora,
                    {"uid": str(uid), "correo_config_id": str(config_id), "bytes": int(tamano)},
                )
                confirmar_y_marcar(buzon, uid)
                resumen["cuarentena"] += 1
                continue
            crudo = buzon.leer(uid)
            remitente, asunto, adjuntos, excedido = _extraer_adjuntos(crudo, max_adjuntos=max_adjuntos)
            etiqueta = f"{remitente or 'remitente desconocido'} | {asunto or '(sin asunto)'}"[:200]
            sha_mensaje = hashlib.sha256(crudo).hexdigest()
            extra_mensaje = {"remitente": remitente, "asunto": asunto, "uid": str(uid), "correo_config_id": str(config_id)}

            motivo_auth = autenticacion_fallida(crudo)
            if motivo_auth:
                _cuarentena(
                    con, tenant_id, "remitente_no_autenticado", etiqueta, sha_mensaje, len(crudo), bitacora,
                    {**extra_mensaje, "detalle": motivo_auth},
                )
                confirmar_y_marcar(buzon, uid)
                resumen["cuarentena"] += 1
                continue

            if not remitente_permitido(remitente, datos_config["remitentes_permitidos"]):
                _cuarentena(con, tenant_id, "remitente_desconocido", etiqueta, sha_mensaje, len(crudo), bitacora, extra_mensaje)
                confirmar_y_marcar(buzon, uid)
                resumen["cuarentena"] += 1
                continue

            if excedido:
                _cuarentena(
                    con, tenant_id, "demasiados_adjuntos", etiqueta, sha_mensaje, len(crudo), bitacora,
                    {**extra_mensaje, "detalle": f"más de {max_adjuntos} adjuntos"},
                )
                confirmar_y_marcar(buzon, uid)
                resumen["cuarentena"] += 1
                continue

            if not adjuntos:
                _cuarentena(con, tenant_id, "correo_sin_adjuntos", etiqueta, sha_mensaje, len(crudo), bitacora, extra_mensaje)
                confirmar_y_marcar(buzon, uid)
                resumen["cuarentena"] += 1
                continue

            for nombre, datos in adjuntos:
                resumen["adjuntos"] += 1
                peligro = motivo_peligro(nombre, datos)
                sha_adjunto = hashlib.sha256(datos).hexdigest()
                etiqueta_adjunto = f"{remitente}: {nombre}"[:200]
                if peligro:
                    _cuarentena(con, tenant_id, "adjunto_peligroso", etiqueta_adjunto, sha_adjunto, len(datos), bitacora, {**extra_mensaje, "detalle": peligro})
                    resumen["cuarentena"] += 1
                    continue
                extension = os.path.splitext(nombre)[1].lower()
                if extension not in EXT_PERMITIDAS:
                    _cuarentena(con, tenant_id, "adjunto_no_soportado", etiqueta_adjunto, sha_adjunto, len(datos), bitacora, {**extra_mensaje, "detalle": extension or "sin extensión"})
                    resumen["cuarentena"] += 1
                    continue
                if len(datos) > almacen.maximo_bytes():
                    _cuarentena(con, tenant_id, "adjunto_grande", etiqueta_adjunto, sha_adjunto, len(datos), bitacora, extra_mensaje)
                    resumen["cuarentena"] += 1
                    continue
                try:
                    resultado = recibir_archivo(
                        con,
                        tenant_id,
                        nombre,
                        datos,
                        origen="correo",
                        usar_ia=False,
                        extra_parametros={
                            "correo_config_id": str(config_id),
                            "mapeo": mapeo,
                            "remitente": remitente,
                            "mensaje_uid": str(uid),
                        },
                        contexto=extra_mensaje,
                        bitacora=bitacora,
                    )
                except ValueError as error:
                    _cuarentena(con, tenant_id, "adjunto_invalido", etiqueta_adjunto, sha_adjunto, len(datos), bitacora, {**extra_mensaje, "detalle": str(error)[:200]})
                    resumen["cuarentena"] += 1
                    continue
                if resultado.get("duplicado"):
                    resumen["duplicados"] += 1
                else:
                    resumen["encolados"] += 1

            confirmar_y_marcar(buzon, uid)
            resumen["mensajes"] += 1

    return resumen
