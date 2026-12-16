"""Criptografía híbrida post-cuántica para la bóveda y las firmas.

Cada operación combina un algoritmo clásico probado con uno del NIST:

- Intercambio de llaves y cifrado en sobre: X25519 + ML-KEM-768 (FIPS 203)
  y AES-256-GCM. Si uno de los dos secretos se rompe, el otro sigue
  protegiendo el dato.
- Firmas: Ed25519 + ML-DSA-65 (FIPS 204). Las dos firmas deben validar.

Los sobres llevan su algoritmo y el identificador de llave (``kid``) para
poder rotar llaves más adelante sin reescribir los datos de golpe.

Requiere ``cryptography>=45`` con soporte de ML-KEM y ML-DSA (probado con 51).
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa, mlkem, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ALG_KEM = "X25519+ML-KEM-768/AES-256-GCM"
ALG_FIRMA = "Ed25519+ML-DSA-65"
PREFIJO_SOBRE = "pqc1:"
_SAL_HIBRIDA = b"auditoria-cfdi/hibrido/v1"
_INFO_KEM = b"auditoria-cfdi/sobre-x25519-mlkem768"
_INFO_FIRMA = b"auditoria-cfdi/firma-ed25519-mldsa65"
_SECRETO_DESARROLLO = "desarrollo-local-auditoria-cfdi"


def _b64(datos: bytes) -> str:
    return base64.b64encode(datos).decode("ascii")


def _de_b64(texto: str) -> bytes:
    return base64.b64decode(texto.encode("ascii"), validate=True)


def _derivar(secreto: bytes, info: bytes, largo: int) -> bytes:
    return HKDF(algorithm=hashes.SHA512(), length=largo, salt=_SAL_HIBRIDA, info=info).derive(secreto)


def _secreto_entorno() -> bytes:
    valor = os.environ.get("AUDITORIA_BOVEDA_LLAVE", "").strip()
    if valor:
        try:
            crudo = base64.b64decode(valor, validate=True)
            if len(crudo) >= 32:
                return crudo[:32]
        except Exception:
            pass
        return _derivar(valor.encode("utf-8"), b"auditoria-cfdi/llave-maestra", 32)
    if os.environ.get("AUDITORIA_ENTORNO", "").lower() in ("produccion", "producción", "prod"):
        raise RuntimeError("Falta AUDITORIA_BOVEDA_LLAVE en producción.")
    return _derivar(_SECRETO_DESARROLLO.encode("utf-8"), b"auditoria-cfdi/llave-maestra", 32)


# --- KEM híbrido -----------------------------------------------------------
@dataclass(frozen=True)
class LlaveKEMPublica:
    x25519: x25519.X25519PublicKey
    mlkem: mlkem.MLKEM768PublicKey

    def bytes(self) -> bytes:
        return self.x25519.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw) + self.mlkem.public_bytes_raw()


class LlaveKEMPrivada:
    def __init__(self, x_privada: x25519.X25519PrivateKey, ml_privada: mlkem.MLKEM768PrivateKey, kid: str):
        self.x25519 = x_privada
        self.mlkem = ml_privada
        self.kid = kid

    @property
    def publica(self) -> LlaveKEMPublica:
        return LlaveKEMPublica(self.x25519.public_key(), self.mlkem.public_key())

    def bytes_publicos(self) -> bytes:
        return self.publica.bytes()

    def decapsular(self, epk: bytes, ct_mlkem: bytes) -> bytes:
        x_pub = x25519.X25519PublicKey.from_public_bytes(epk)
        ss_x = self.x25519.exchange(x_pub)
        ss_ml = self.mlkem.decapsulate(ct_mlkem)
        return _derivar(ss_x + ss_ml, _INFO_KEM, 32)


def kid_de(publica: bytes) -> str:
    digest = hashes.Hash(hashes.SHA256())
    digest.update(publica)
    return digest.finalize()[:8].hex()


def generar_llave_kem(secreto: bytes | None = None) -> LlaveKEMPrivada:
    """Genera (o deriva de forma determinista) la llave híbrida del servidor."""
    material = _secreto_entorno() if secreto is None else secreto
    x_seed = _derivar(material, b"auditoria-cfdi/x25519", 32)
    ml_seed = _derivar(material, b"auditoria-cfdi/ml-kem-768", 64)
    x_priv = x25519.X25519PrivateKey.from_private_bytes(x_seed)
    ml_priv = mlkem.MLKEM768PrivateKey.from_seed_bytes(ml_seed)
    pub = x_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw) + ml_priv.public_key().public_bytes_raw()
    return LlaveKEMPrivada(x_priv, ml_priv, kid_de(pub))


def encapsular(publica: bytes) -> tuple[bytes, bytes, bytes]:
    """Devuelve (secreto_compartido, epk_x25519, ct_mlkem)."""
    if len(publica) < 32 + 1184:
        raise ValueError("Llave pública híbrida incompleta.")
    x_pub = x25519.X25519PublicKey.from_public_bytes(publica[:32])
    ml_pub = mlkem.MLKEM768PublicKey.from_public_bytes(publica[32 : 32 + 1184])
    efimera = x25519.X25519PrivateKey.generate()
    ss_x = efimera.exchange(x_pub)
    epk = efimera.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    # cryptography devuelve (secreto_compartido, texto_cifrado) en encapsulate().
    ss_ml, ct_ml = ml_pub.encapsulate()
    return _derivar(ss_x + ss_ml, _INFO_KEM, 32), epk, ct_ml


# --- cifrado en sobre ------------------------------------------------------
def _cifrar_con_llave(publica: bytes, datos: bytes) -> dict:
    clave, epk, ct_ml = encapsular(publica)
    nonce = os.urandom(12)
    cifrado = AESGCM(clave).encrypt(nonce, datos, ALG_KEM.encode("ascii"))
    return {
        "v": 1,
        "alg": ALG_KEM,
        "kid": kid_de(publica),
        "epk": _b64(epk),
        "ct_mlkem": _b64(ct_ml),
        "nonce": _b64(nonce),
        "dato": _b64(cifrado),
    }


def _descifrar_con_llave(privada: LlaveKEMPrivada, sobre: dict) -> bytes:
    if sobre.get("alg") != ALG_KEM:
        raise ValueError("Algoritmo de sobre no soportado.")
    if sobre.get("kid") != privada.kid:
        raise ValueError("El sobre está cifrado con otra llave (kid distinto).")
    clave = privada.decapsular(_de_b64(sobre["epk"]), _de_b64(sobre["ct_mlkem"]))
    try:
        return AESGCM(clave).decrypt(_de_b64(sobre["nonce"]), _de_b64(sobre["dato"]), ALG_KEM.encode("ascii"))
    except InvalidTag as error:
        raise ValueError("El sobre fue alterado o la llave no corresponde.") from error


class Boveda:
    """Cifra y descifra textos con la llave híbrida del servidor."""

    def __init__(self, llave: LlaveKEMPrivada | None = None):
        self.llave = llave or generar_llave_kem()

    @property
    def kid(self) -> str:
        return self.llave.kid

    def cifrar(self, datos: bytes) -> str:
        sobre = _cifrar_con_llave(self.llave.bytes_publicos(), datos)
        return PREFIJO_SOBRE + json.dumps(sobre, separators=(",", ":"), sort_keys=True)

    def descifrar(self, texto: str) -> bytes:
        if not isinstance(texto, str) or not texto.startswith(PREFIJO_SOBRE):
            raise ValueError("El texto no tiene formato de sobre híbrido.")
        sobre = json.loads(texto[len(PREFIJO_SOBRE) :])
        return _descifrar_con_llave(self.llave, sobre)

    def cifrar_texto(self, texto: str) -> str:
        return self.cifrar(texto.encode("utf-8"))

    def descifrar_texto(self, sobre: str) -> str:
        return self.descifrar(sobre).decode("utf-8")

    def es_sobre(self, texto: str | None) -> bool:
        return bool(texto) and texto.startswith(PREFIJO_SOBRE)


# --- firmas híbridas -------------------------------------------------------
def generar_llave_firma() -> tuple[ed25519.Ed25519PrivateKey, mldsa.MLDSA65PrivateKey]:
    material = _secreto_entorno()
    ed = ed25519.Ed25519PrivateKey.from_private_bytes(_derivar(material, b"auditoria-cfdi/ed25519", 32))
    ml = mldsa.MLDSA65PrivateKey.from_seed_bytes(_derivar(material, b"auditoria-cfdi/ml-dsa-65", 32))
    return ed, ml


def firmar_hibrido(
    datos: bytes,
    privada_ed: ed25519.Ed25519PrivateKey | None = None,
    privada_ml: mldsa.MLDSA65PrivateKey | None = None,
) -> dict:
    if privada_ed is None or privada_ml is None:
        privada_ed, privada_ml = generar_llave_firma()
    return {
        "alg": ALG_FIRMA,
        "ed25519": _b64(privada_ed.sign(datos)),
        "ml_dsa_65": _b64(privada_ml.sign(datos)),
    }


def verificar_firma_hibrida(
    datos: bytes,
    firma: dict,
    publica_ed: ed25519.Ed25519PublicKey,
    publica_ml: mldsa.MLDSA65PublicKey,
) -> bool:
    if not isinstance(firma, dict) or firma.get("alg") != ALG_FIRMA:
        return False
    try:
        publica_ed.verify(_de_b64(firma["ed25519"]), datos)
        publica_ml.verify(_de_b64(firma["ml_dsa_65"]), datos)
        return True
    except (InvalidSignature, KeyError, ValueError, TypeError):
        return False
