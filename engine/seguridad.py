"""Identidad y autorización temporal. Solo biblioteca estándar.

- Contraseñas con scrypt y sal por usuario.
- Tokens opacos de 256 bits; en la base solo se guarda su hash SHA-256.
- MFA con TOTP (RFC 6238): 6 dígitos, 30 segundos, ventana de ±1 paso y rechazo
  de códigos de pasos anteriores al último usado.
- Catálogo de acciones sensibles con vigencia y si exigen segundo aprobador.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from dataclasses import dataclass
from urllib.parse import quote

ROLES = ("administrador", "fiscalista", "auditor", "capturista")

# --- contraseñas -----------------------------------------------------------
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
LARGO_MINIMO_PASSWORD = 8
MAXMEM = 64 * 1024 * 1024


def hash_password(password: str) -> str:
    """Devuelve un hash autocontenido: scrypt$n$r$p$sal$clave."""
    if not isinstance(password, str) or len(password) < LARGO_MINIMO_PASSWORD:
        raise ValueError(f"La contraseña debe tener al menos {LARGO_MINIMO_PASSWORD} caracteres.")
    sal = secrets.token_bytes(16)
    clave = hashlib.scrypt(
        password.encode("utf-8"),
        salt=sal,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
        maxmem=MAXMEM,
    )
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
        base64.b64encode(sal).decode("ascii"),
        base64.b64encode(clave).decode("ascii"),
    )


def verificar_password(password: str, almacenado: str) -> bool:
    """Compara en tiempo constante. Nunca lanza por un hash mal formado."""
    try:
        partes = (almacenado or "").split("$")
        if len(partes) != 6 or partes[0] != "scrypt":
            return False
        _, n, r, p, sal_b64, clave_b64 = partes
        sal = base64.b64decode(sal_b64)
        esperada = base64.b64decode(clave_b64)
        actual = hashlib.scrypt(
            (password or "").encode("utf-8"),
            salt=sal,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(esperada),
            maxmem=MAXMEM,
        )
        return hmac.compare_digest(actual, esperada)
    except (ValueError, TypeError, MemoryError):
        return False


# --- tokens ----------------------------------------------------------------
def nuevo_token(tenant_id: str) -> str:
    """Token opaco con la empresa delante para resolver el tenant sin tabla global.

    La empresa es un UUID, no un secreto. La parte aleatoria tiene 256 bits.
    """
    return f"{tenant_id}.{secrets.token_urlsafe(32)}"


def tenant_del_token(token: str) -> str | None:
    """Extrae la empresa del token si tiene forma de UUID; si no, None."""
    if not isinstance(token, str) or "." not in token:
        return None
    prefijo = token.split(".", 1)[0].strip()
    try:
        from uuid import UUID

        return str(UUID(prefijo))
    except (ValueError, AttributeError):
        return None


def huella_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def es_huella_valida(valor: str) -> bool:
    if len(valor) != 64:
        return False
    try:
        int(valor, 16)
        return True
    except ValueError:
        return False


# --- MFA TOTP --------------------------------------------------------------
PASO_TOTP = 30
DIGITOS_TOTP = 6
VENTANA_TOTP = 1


def nuevo_secreto_mfa() -> str:
    """Secreto base32 de 160 bits, sin relleno."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _bytes_base32(secreto: str) -> bytes:
    limpio = (secreto or "").strip().replace(" ", "").upper()
    return base64.b32decode(limpio + "=" * ((8 - len(limpio) % 8) % 8))


def codigo_totp(secreto: str, *, paso: int | None = None) -> str:
    contador = int(time.time() // PASO_TOTP) if paso is None else int(paso)
    digest = hmac.new(_bytes_base32(secreto), struct.pack(">Q", contador), hashlib.sha1).digest()
    desplazamiento = digest[-1] & 0x0F
    numero = (struct.unpack(">I", digest[desplazamiento : desplazamiento + 4])[0] & 0x7FFFFFFF) % (
        10 ** DIGITOS_TOTP
    )
    return f"{numero:0{DIGITOS_TOTP}d}"


def verificar_totp(
    secreto: str,
    codigo: str,
    *,
    ultimo_paso: int | None = None,
    ahora: float | None = None,
) -> int | None:
    """Devuelve el paso usado si el código es válido; si no, None.

    Rechaza pasos anteriores a ``ultimo_paso`` para que un código viejo no
    sirva dos veces con el mismo usuario. El mismo paso se acepta dentro de su
    ventana de 30 segundos, porque activar MFA y confirmar una operación suelen
    ocurrir seguidos.
    """
    codigo = (codigo or "").strip()
    if len(codigo) != DIGITOS_TOTP or not codigo.isdigit():
        return None
    try:
        paso_actual = int((time.time() if ahora is None else ahora) // PASO_TOTP)
        for paso in range(paso_actual - VENTANA_TOTP, paso_actual + VENTANA_TOTP + 1):
            if ultimo_paso is not None and paso < ultimo_paso:
                continue
            if hmac.compare_digest(codigo_totp(secreto, paso=paso), codigo):
                return paso
    except (ValueError, TypeError, KeyError):
        return None
    return None


def uri_otpauth(secreto: str, email: str, emisor: str = "Auditoria CFDI") -> str:
    etiqueta = quote(f"{emisor}:{email}")
    return (
        f"otpauth://totp/{etiqueta}?secret={secreto}&issuer={quote(emisor)}"
        f"&digits={DIGITOS_TOTP}&period={PASO_TOTP}"
    )


def qr_svg(contenido: str) -> str:
    """QR autocontenido en SVG para escanear el enlace otpauth desde la app de códigos."""
    import segno

    codigo = segno.make(contenido, error="m")
    svg = codigo.svg_inline(scale=4, border=2, dark="#1a1a1a", light="#ffffff", omitsize=True)
    if "xmlns=" not in svg.split(">", 1)[0]:
        svg = svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    return svg


# --- acciones sensibles ----------------------------------------------------
@dataclass(frozen=True)
class AccionSensible:
    codigo: str
    descripcion: str
    segundos_vigencia: int
    requiere_segundo_aprobador: bool


ACCIONES_SENSIBLES: dict[str, AccionSensible] = {
    a.codigo: a
    for a in (
        AccionSensible("fiel:reemplazar", "Alta o cambio de e.firma", 300, True),
        AccionSensible("fiel:baja", "Baja de e.firma", 300, True),
        AccionSensible("fiel:respaldo", "Respaldo cifrado de e.firma", 300, True),
        AccionSensible("ciec:cambiar", "Alta o cambio de CIEC", 300, True),
        AccionSensible("pac:llaves", "Alta o cambio de llaves del PAC", 300, True),
        AccionSensible("datos:borrar", "Borrado de datos de la empresa", 300, True),
        AccionSensible("usuario:rol", "Cambio de rol de un usuario", 300, True),
        AccionSensible("datos:exportar", "Exportación masiva de XML o PDF", 300, False),
        AccionSensible("bitacora:exportar", "Exportación de bitácora", 300, False),
        AccionSensible("setup:cambiar", "Cambio de configuración de la empresa", 600, False),
        AccionSensible("reglas:cambiar", "Cambio de reglas contables o tolerancias", 600, False),
    )
}

VIGENCIA_SOLICITUD = 900  # segundos para completar MFA y aprobación
VIGENCIA_RECUPERACION = 30 * 60  # segundos para canjear un token de recuperación
MAX_INTENTOS_LOGIN = 5
MINUTOS_BLOQUEO_LOGIN = 15


def accion_sensible(codigo: str) -> AccionSensible | None:
    return ACCIONES_SENSIBLES.get((codigo or "").strip())


# --- tokens auxiliares -----------------------------------------------------
def nuevo_token_recuperacion() -> str:
    """Token de recuperación de contraseña: 256 bits aleatorios."""
    return secrets.token_urlsafe(32)


def nuevo_desafio_webauthn() -> str:
    """Desafío WebAuthn: 256 bits aleatorios en base64url."""
    return secrets.token_urlsafe(32)
