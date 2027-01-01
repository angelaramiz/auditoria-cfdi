"""WebAuthn mínimo para passkeys de step-up (ES256 / P-256).

No sustituye al login: es el segundo factor fresco para confirmar o aprobar
autorizaciones sensibles. Solo se acepta atestación ``none`` y credenciales
ES256, que es lo que devuelven Windows Hello, Touch ID, Android y llaves de
seguridad en modo passkey.

Flujo:
1. El servidor guarda un desafío de un solo uso (5 minutos) y manda opciones.
2. El cliente pide al autenticador del sistema crear o usar la passkey.
3. El servidor verifica origen, desafío, rpIdHash, firma y contador.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os

import cbor2
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

ALG_ES256 = -7
BANDERA_UP = 0x01
BANDERA_UV = 0x04
BANDERA_AT = 0x40


class WebAuthnError(ValueError):
    """Error de verificación con mensaje apto para el usuario."""


def b64url(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).decode("ascii").rstrip("=")


def de_b64url(texto: str) -> bytes:
    limpio = (texto or "").strip()
    return base64.urlsafe_b64decode(limpio + "=" * (-len(limpio) % 4))


def rp_id() -> str:
    return os.environ.get("AUDITORIA_WEBAUTHN_RP_ID", "localhost").strip() or "localhost"


def origenes_permitidos() -> list[str]:
    crudo = os.environ.get(
        "AUDITORIA_WEBAUTHN_ORIGENES",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000,"
        "http://localhost:8080,http://127.0.0.1:8080,http://localhost:8081,http://127.0.0.1:8081",
    )
    return [o.strip().rstrip("/") for o in crudo.split(",") if o.strip()]


def _origen_valido(origen: str) -> bool:
    return (origen or "").rstrip("/") in origenes_permitidos()


def opciones_registro(
    usuario_id: str,
    email: str,
    nombre: str,
    desafio: str,
    credenciales: list[dict] | None = None,
) -> dict:
    return {
        "challenge": desafio,
        "rp": {"id": rp_id(), "name": "Auditoría CFDI"},
        "user": {"id": b64url(usuario_id.encode("utf-8")), "name": email, "displayName": nombre or email},
        "pubKeyCredParams": [{"type": "public-key", "alg": ALG_ES256}],
        "timeout": 300000,
        "attestation": "none",
        "authenticatorSelection": {
            "authenticatorAttachment": "platform",
            "residentKey": "required",
            "userVerification": "required",
        },
        "excludeCredentials": [
            {"type": "public-key", "id": c["credential_id"]} for c in (credenciales or [])
        ],
    }


def opciones_autenticacion(desafio: str, credenciales: list[dict] | None = None) -> dict:
    """Opciones de aserción; sin lista de credenciales se acepta cualquier passkey descubrible."""
    opciones = {
        "challenge": desafio,
        "rpId": rp_id(),
        "timeout": 300000,
        "userVerification": "required",
    }
    if credenciales is not None:
        opciones["allowCredentials"] = [
            {"type": "public-key", "id": c["credential_id"]} for c in credenciales
        ]
    return opciones


def _client_data(crudo_b64: str, tipo_esperado: str, desafio: str) -> tuple[dict, bytes]:
    try:
        crudo = de_b64url(crudo_b64)
        datos = json.loads(crudo.decode("utf-8"))
    except Exception as error:  # noqa: BLE001
        raise WebAuthnError("clientDataJSON ilegible.") from error
    if datos.get("type") != tipo_esperado:
        raise WebAuthnError("El tipo de ceremonia WebAuthn no corresponde.")
    if datos.get("challenge") != desafio:
        raise WebAuthnError("El desafío WebAuthn no corresponde o ya expiró.")
    if not _origen_valido(datos.get("origin", "")):
        raise WebAuthnError("El origen del cliente no está permitido para passkeys.")
    if datos.get("crossOrigin") is True:
        raise WebAuthnError("No se aceptan passkeys con crossOrigin.")
    return datos, crudo


def _datos_autenticador(auth_data: bytes) -> tuple[int, int]:
    if len(auth_data) < 37:
        raise WebAuthnError("authenticatorData incompleto.")
    esperado = hashlib.sha256(rp_id().encode("utf-8")).digest()
    if auth_data[:32] != esperado:
        raise WebAuthnError("La passkey no corresponde a este dominio (rpIdHash).")
    banderas = auth_data[32]
    if not (banderas & BANDERA_UP):
        raise WebAuthnError("El autenticador no confirmó presencia del usuario.")
    if not (banderas & BANDERA_UV):
        raise WebAuthnError("El autenticador no confirmó la verificación del usuario (PIN, huella o rostro).")
    contador = int.from_bytes(auth_data[33:37], "big")
    return banderas, contador


def verificar_registro(credential: dict, desafio: str, nombre: str = "Passkey") -> dict:
    """Verifica la respuesta de registro y devuelve la passkey a guardar."""
    try:
        cred_id = credential["id"]
        respuesta = credential["response"]
        crudo_client = respuesta["clientDataJSON"]
        attestation_b64 = respuesta["attestationObject"]
    except (KeyError, TypeError) as error:
        raise WebAuthnError("Respuesta de registro incompleta.") from error

    _client_data(crudo_client, "webauthn.create", desafio)
    try:
        attestation = cbor2.loads(de_b64url(attestation_b64))
        auth_data = attestation["authData"]
        fmt = attestation.get("fmt")
    except Exception as error:  # noqa: BLE001
        raise WebAuthnError("attestationObject ilegible.") from error
    if fmt != "none":
        raise WebAuthnError("Solo se acepta atestación 'none' en passkeys.")

    banderas, contador = _datos_autenticador(auth_data)
    if not (banderas & BANDERA_AT):
        raise WebAuthnError("La respuesta no incluye datos de la credencial.")
    if len(auth_data) < 37 + 16 + 2:
        raise WebAuthnError("attestedCredentialData incompleto.")
    pos = 37
    aaguid = auth_data[pos : pos + 16].hex()
    pos += 16
    largo_id = int.from_bytes(auth_data[pos : pos + 2], "big")
    pos += 2
    cred_id_bytes = auth_data[pos : pos + largo_id]
    pos += largo_id
    if b64url(cred_id_bytes) != cred_id:
        raise WebAuthnError("El id de la passkey no coincide con la credencial.")
    try:
        cose = cbor2.loads(auth_data[pos:])
    except Exception as error:  # noqa: BLE001
        raise WebAuthnError("Llave pública COSE ilegible.") from error
    # Claves COSE: 1=kty, 3=alg, -1=crv, -2=x, -3=y
    if cose.get(1) != 2 or cose.get(3) != ALG_ES256 or cose.get(-1) != 1:
        raise WebAuthnError("Solo se admiten passkeys ES256 sobre P-256.")
    x, y = cose.get(-2), cose.get(-3)
    if not isinstance(x, (bytes, bytearray)) or not isinstance(y, (bytes, bytearray)) or len(x) != 32 or len(y) != 32:
        raise WebAuthnError("Coordenadas de la passkey inválidas.")
    try:
        ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()
    except ValueError as error:
        raise WebAuthnError("La llave pública de la passkey no es válida.") from error

    return {
        "nombre": (nombre or "Passkey").strip()[:80] or "Passkey",
        "credential_id": cred_id,
        "public_key": json.dumps({"kty": "EC", "crv": "P-256", "x": b64url(bytes(x)), "y": b64url(bytes(y))}),
        "sign_count": contador,
        "aaguid": aaguid,
    }


def _llave_publica(public_key_json: str) -> ec.EllipticCurvePublicKey:
    try:
        datos = json.loads(public_key_json)
        x = int.from_bytes(de_b64url(datos["x"]), "big")
        y = int.from_bytes(de_b64url(datos["y"]), "big")
        return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    except Exception as error:  # noqa: BLE001
        raise WebAuthnError("La passkey guardada está dañada.") from error


def verificar_afirmacion(
    credential: dict,
    desafio: str,
    public_key_json: str,
    sign_count_anterior: int,
) -> int:
    """Verifica una aserción y devuelve el contador nuevo."""
    try:
        respuesta = credential["response"]
        crudo_client = respuesta["clientDataJSON"]
        auth_data = de_b64url(respuesta["authenticatorData"])
        firma = de_b64url(respuesta["signature"])
    except (KeyError, TypeError, ValueError) as error:
        raise WebAuthnError("Respuesta de passkey incompleta.") from error

    _, crudo_client_bytes = _client_data(crudo_client, "webauthn.get", desafio)
    _, contador = _datos_autenticador(auth_data)
    if contador != 0 and contador <= sign_count_anterior:
        raise WebAuthnError("El contador de la passkey retrocedió; se rechaza la credencial.")
    firmado = auth_data + hashlib.sha256(crudo_client_bytes).digest()
    try:
        _llave_publica(public_key_json).verify(firma, firmado, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as error:
        raise WebAuthnError("La firma de la passkey no es válida.") from error
    return contador


def desafio_de_credential(credential: dict) -> str:
    """Lee el desafío que el cliente puso en clientDataJSON, sin validarlo aún."""
    try:
        datos = json.loads(de_b64url(credential["response"]["clientDataJSON"]).decode("utf-8"))
        return str(datos.get("challenge", ""))
    except Exception:  # noqa: BLE001
        return ""
