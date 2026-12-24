"""Pruebas sin base de datos: cripto híbrida, bóveda y WebAuthn.

    python pruebas_cripto.py
"""

from __future__ import annotations

import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
os.environ.setdefault("AUDITORIA_WEBAUTHN_RP_ID", "localhost")
os.environ.setdefault("AUDITORIA_WEBAUTHN_ORIGENES", "http://localhost:5173")

import cbor2
import cripto
import webauthn as W
from autenticador_prueba import AutenticadorFalso
from boveda import Boveda

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def test_kem_hibrido() -> None:
    print("KEM híbrido X25519 + ML-KEM-768")
    secreto = bytes(range(32))
    llave = cripto.generar_llave_kem(secreto)
    publica = llave.bytes_publicos()
    revisar(len(publica) == 32 + 1184, "la llave pública trae X25519 y ML-KEM-768")
    clave, epk, ct = cripto.encapsular(publica)
    revisar(len(clave) == 32 and len(epk) == 32 and len(ct) == 1088, "encapsula con los tamaños correctos")
    revisar(llave.decapsular(epk, ct) == clave, "el servidor recupera el mismo secreto")
    otra = cripto.generar_llave_kem(bytes(32))
    revisar(otra.decapsular(epk, ct) != clave, "otra llave no obtiene el secreto")

    boveda = Boveda(llave)
    sobre = boveda.cifrar_texto("JBSWY3DPEHPK3PXP")
    revisar(sobre.startswith("pqc1:"), "el sobre lleva formato versionado")
    revisar("JBSWY3DPEHPK3PXP" not in sobre, "el texto claro no viaja dentro del sobre")
    revisar(boveda.descifrar_texto(sobre) == "JBSWY3DPEHPK3PXP", "round trip de la bóveda")
    datos = json.loads(sobre[len("pqc1:") :])
    revisar(datos["alg"] == cripto.ALG_KEM and datos["kid"] == llave.kid, "el sobre identifica algoritmo y llave")
    alterado = sobre[:-4] + ("A" if sobre[-4] != "A" else "B") + sobre[-3:]
    try:
        boveda.descifrar_texto(alterado)
        revisar(False, "un sobre alterado se rechaza")
    except Exception:
        revisar(True, "un sobre alterado se rechaza")
    try:
        Boveda(otra).descifrar_texto(sobre)
        revisar(False, "otra llave no descifra el sobre")
    except ValueError:
        revisar(True, "otra llave no descifra el sobre")
    dos = boveda.cifrar_texto("mismo texto")
    revisar(dos != sobre and boveda.descifrar_texto(dos) == "mismo texto", "cada sobre usa nonce y KEM nuevos")


def test_firma_hibrida() -> None:
    print("Firma híbrida Ed25519 + ML-DSA-65")
    ed, ml = cripto.generar_llave_firma()
    datos = b"auditoria-cfdi"
    firma = cripto.firmar_hibrido(datos, ed, ml)
    revisar(firma["alg"] == cripto.ALG_FIRMA, "la firma declara su algoritmo")
    revisar(len(cripto._de_b64(firma["ed25519"])) == 64, "firma Ed25519 presente")
    revisar(len(cripto._de_b64(firma["ml_dsa_65"])) == 3309, "firma ML-DSA-65 presente")
    revisar(cripto.verificar_firma_hibrida(datos, firma, ed.public_key(), ml.public_key()), "ambas firmas validan")
    revisar(not cripto.verificar_firma_hibrida(b"otra-cosa", firma, ed.public_key(), ml.public_key()), "otro mensaje no valida")
    mala = {**firma, "ml_dsa_65": cripto._b64(b"\x00" * 3309)}
    revisar(not cripto.verificar_firma_hibrida(datos, mala, ed.public_key(), ml.public_key()), "si ML-DSA falla, la firma se rechaza")
    mala_ed = {**firma, "ed25519": cripto._b64(b"\x00" * 64)}
    revisar(not cripto.verificar_firma_hibrida(datos, mala_ed, ed.public_key(), ml.public_key()), "si Ed25519 falla, la firma se rechaza")


def test_webauthn() -> None:
    print("WebAuthn ES256")
    autenticador = AutenticadorFalso()
    opciones = W.opciones_registro("u-1", "ana@halcon.mx", "Ana", "desafio-registro")
    revisar(opciones["rp"]["id"] == "localhost", "rp id en opciones")
    revisar(opciones["pubKeyCredParams"] == [{"type": "public-key", "alg": -7}], "solo ES256")
    cred = autenticador.registro("desafio-registro")
    datos = W.verificar_registro(cred, "desafio-registro", "Laptop de Ana")
    revisar(datos["nombre"] == "Laptop de Ana", "guarda el nombre")
    revisar(datos["public_key"].startswith("{") and len(datos["credential_id"]) > 20, "extrae llave y credencial")
    for malo, motivo in (
        (autenticador.registro("otro-desafio"), "desafío equivocado"),
        (autenticador.afirmacion("desafio-registro"), "ceremonia equivocada"),
    ):
        try:
            W.verificar_registro(malo, "desafio-registro", "x")
            revisar(False, f"rechaza {motivo}")
        except W.WebAuthnError:
            revisar(True, f"rechaza {motivo}")

    reto = "desafio-step-up"
    asercion = autenticador.afirmacion(reto)
    contador = W.verificar_afirmacion(asercion, reto, datos["public_key"], 0)
    revisar(contador == autenticador.contador, "aserción válida devuelve contador nuevo")
    try:
        W.verificar_afirmacion(autenticador.afirmacion("reto-ajeno"), "desafio-step-up", datos["public_key"], 1)
        revisar(False, "rechaza desafío ajeno")
    except W.WebAuthnError:
        revisar(True, "rechaza desafío ajeno")
    repetida = autenticador.afirmacion("desafio-step-up")
    try:
        W.verificar_afirmacion(repetida, "desafio-step-up", datos["public_key"], 99)
        revisar(False, "rechaza contador retrocedido")
    except W.WebAuthnError:
        revisar(True, "rechaza contador retrocedido")

    # M4b: con userVerification "required" no se acepta UP sin UV.
    revisar(
        opciones["authenticatorSelection"].get("userVerification") == "required"
        and W.opciones_autenticacion("reto")["userVerification"] == "required",
        "las opciones piden verificación de usuario (UV) obligatoria",
    )
    sin_uv = autenticador.afirmacion("reto-sin-uv")
    ad = bytearray(W.de_b64url(sin_uv["response"]["authenticatorData"]))
    ad[32] = ad[32] & ~W.BANDERA_UV
    sin_uv = {
        **sin_uv,
        "response": {**sin_uv["response"], "authenticatorData": W.b64url(bytes(ad))},
    }
    try:
        W.verificar_afirmacion(sin_uv, "reto-sin-uv", datos["public_key"], 0)
        revisar(False, "rechaza aserción con UP=1 y UV=0")
    except W.WebAuthnError as error:
        revisar("verificación" in str(error).lower(), "rechaza aserción con UP=1 y UV=0")

    reg_sin_uv = autenticador.registro("registro-sin-uv")
    attestation = cbor2.loads(W.de_b64url(reg_sin_uv["response"]["attestationObject"]))
    ad_reg = bytearray(attestation["authData"])
    ad_reg[32] = ad_reg[32] & ~W.BANDERA_UV
    attestation["authData"] = bytes(ad_reg)
    reg_sin_uv = {
        **reg_sin_uv,
        "response": {
            **reg_sin_uv["response"],
            "attestationObject": W.b64url(cbor2.dumps(attestation)),
        },
    }
    try:
        W.verificar_registro(reg_sin_uv, "registro-sin-uv", "Sin UV")
        revisar(False, "rechaza registro con UP=1 y UV=0")
    except W.WebAuthnError as error:
        revisar("verificación" in str(error).lower(), "rechaza registro con UP=1 y UV=0")


def main() -> int:
    test_kem_hibrido()
    test_firma_hibrida()
    test_webauthn()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de cripto y WebAuthn pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
