"""Autenticador WebAuthn de mentira para pruebas locales (ES256 / P-256).

No se usa en producción. Simula lo que devuelve Windows Hello o Touch ID:
atestación ``none`` en el registro y firma ECDSA en la afirmación.
"""

from __future__ import annotations

import hashlib
import json
import os

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from webauthn import ALG_ES256, BANDERA_AT, BANDERA_UP, BANDERA_UV, b64url


class AutenticadorFalso:
    def __init__(self, rp_id: str = "localhost", origen: str = "http://localhost:5173"):
        self.rp_id = rp_id
        self.origen = origen
        self.privada = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(32)
        self.contador = 0
        self.aaguid = b"\x11" * 16

    def _coordenadas(self) -> tuple[bytes, bytes]:
        numeros = self.privada.public_key().public_numbers()
        return numeros.x.to_bytes(32, "big"), numeros.y.to_bytes(32, "big")

    def _client_data(self, tipo: str, desafio: str) -> bytes:
        return json.dumps(
            {"type": tipo, "challenge": desafio, "origin": self.origen, "crossOrigin": False},
            separators=(",", ":"),
        ).encode("utf-8")

    def registro(self, desafio: str) -> dict:
        x, y = self._coordenadas()
        cose = cbor2.dumps({1: 2, 3: ALG_ES256, -1: 1, -2: x, -3: y})
        auth_data = (
            hashlib.sha256(self.rp_id.encode("utf-8")).digest()
            + bytes([BANDERA_UP | BANDERA_UV | BANDERA_AT])
            + (0).to_bytes(4, "big")
            + self.aaguid
            + len(self.credential_id).to_bytes(2, "big")
            + self.credential_id
            + cose
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        cred = b64url(self.credential_id)
        return {
            "id": cred,
            "rawId": cred,
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(self._client_data("webauthn.create", desafio)),
                "attestationObject": b64url(attestation),
            },
        }

    def afirmacion(self, desafio: str, user_handle: str | None = None) -> dict:
        self.contador += 1
        auth_data = (
            hashlib.sha256(self.rp_id.encode("utf-8")).digest()
            + bytes([BANDERA_UP | BANDERA_UV])
            + self.contador.to_bytes(4, "big")
        )
        client_data = self._client_data("webauthn.get", desafio)
        firma = self.privada.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        cred = b64url(self.credential_id)
        respuesta = {
            "clientDataJSON": b64url(client_data),
            "authenticatorData": b64url(auth_data),
            "signature": b64url(firma),
        }
        if user_handle is not None:
            respuesta["userHandle"] = user_handle
        return {
            "id": cred,
            "rawId": cred,
            "type": "public-key",
            "response": respuesta,
        }
