"""Pruebas de seguridad.py sin base de datos ni red.

    python pruebas_seguridad.py
"""

from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

import seguridad as S

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def test_password() -> None:
    print("Contraseñas con scrypt")
    almacenado = S.hash_password("correcta-pero-larga")
    revisar(almacenado.startswith("scrypt$"), "formato autocontenido")
    revisar("correcta-pero-larga" not in almacenado, "no guarda la contraseña en claro")
    revisar(S.verificar_password("correcta-pero-larga", almacenado), "acepta la correcta")
    revisar(not S.verificar_password("otra-cosa-distinta", almacenado), "rechaza la incorrecta")
    revisar(not S.verificar_password("", almacenado), "rechaza vacía")
    revisar(not S.verificar_password("x", "basura"), "no explota con hash mal formado")
    otro = S.hash_password("correcta-pero-larga")
    revisar(almacenado != otro, "dos hashes de la misma contraseña son distintos por la sal")
    try:
        S.hash_password("corta")
        revisar(False, "rechaza contraseña corta")
    except ValueError:
        revisar(True, "rechaza contraseña corta")


def test_tokens() -> None:
    print("Tokens opacos")
    tenant = "11111111-2222-3333-4444-555555555555"
    t1 = S.nuevo_token(tenant)
    t2 = S.nuevo_token(tenant)
    revisar(t1 != t2, "dos tokens son distintos")
    revisar(S.tenant_del_token(t1) == tenant, "recupera la empresa del token")
    revisar(S.tenant_del_token("sin-punto") is None, "sin empresa no adivina")
    revisar(S.tenant_del_token("no-es-uuid.abc") is None, "empresa inválida devuelve None")
    revisar(S.huella_token(t1) == S.huella_token(t1), "la huella es estable")
    revisar(len(S.huella_token(t1)) == 64, "la huella es SHA-256 en hexadecimal")
    revisar(S.huella_token(t1) != t1, "la huella no es el token")
    revisar(S.es_huella_valida("a" * 64), "acepta huella de 64 hex")
    revisar(not S.es_huella_valida("a" * 63), "rechaza huella corta")
    revisar(not S.es_huella_valida("g" * 64), "rechaza huella no hexadecimal")


def test_totp() -> None:
    print("TOTP RFC 6238")
    secreto_rfc = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
    revisar(S.codigo_totp(secreto_rfc, paso=1) == "287082", "vector de prueba RFC: 94287082 -> 287082")
    revisar(S.codigo_totp(secreto_rfc, paso=37037036) == "081804", "vector RFC: 07081804 -> 081804")
    revisar(S.verificar_totp(secreto_rfc, "287082", ahora=59) == 1, "acepta el código en su paso")
    revisar(S.verificar_totp(secreto_rfc, "287082", ahora=59, ultimo_paso=1) == 1, "mismo paso dentro de 30 s se acepta")
    revisar(S.verificar_totp(secreto_rfc, "287082", ahora=59, ultimo_paso=2) is None, "paso anterior se rechaza")
    revisar(S.verificar_totp(secreto_rfc, "287082", ahora=200) is None, "fuera de ventana se rechaza")
    revisar(S.verificar_totp(secreto_rfc, "287083", ahora=59) is None, "código incorrecto se rechaza")
    revisar(S.verificar_totp(secreto_rfc, "abcdef", ahora=59) is None, "código no numérico se rechaza")
    revisar(S.verificar_totp("", "287082", ahora=59) is None, "secreto vacío no explota")
    nuevo = S.nuevo_secreto_mfa()
    revisar(len(nuevo) == 32 and "=" not in nuevo, "secreto base32 de 160 bits sin relleno")
    revisar(S.nuevo_secreto_mfa() != nuevo, "cada secreto es distinto")
    codigo = S.codigo_totp(nuevo)
    revisar(S.verificar_totp(nuevo, codigo) is not None, "el código actual del secreto nuevo valida")
    enlace = S.uri_otpauth(nuevo, "ana@halcon.mx")
    revisar(enlace.startswith("otpauth://totp/") and nuevo in enlace, "URI otpauth bien formada")
    qr = S.qr_svg(enlace)
    revisar(qr.startswith("<svg") and "viewBox=" in qr and "<script" not in qr, "QR en SVG autocontenido para el enlace otpauth")


def test_acciones() -> None:
    print("Catálogo de acciones sensibles")
    revisar(S.accion_sensible("no:existe") is None, "acción desconocida es None")
    fiel = S.accion_sensible("fiel:reemplazar")
    revisar(fiel is not None and fiel.requiere_segundo_aprobador, "cambiar e.firma exige segundo aprobador")
    revisar(S.accion_sensible("datos:exportar").requiere_segundo_aprobador is False, "exportar datos no exige segundo aprobador")
    revisar(S.accion_sensible("usuario:rol").requiere_segundo_aprobador, "cambiar rol exige segundo aprobador")
    revisar(S.accion_sensible("fiel:reemplazar").segundos_vigencia == 300, "token de e.firma dura 5 minutos")
    revisar(S.accion_sensible("setup:cambiar").segundos_vigencia == 600, "token de setup dura 10 minutos")
    revisar(S.VIGENCIA_SOLICITUD == 900, "la solicitud previa dura 15 minutos")
    revisar(set(S.ROLES) == {"administrador", "fiscalista", "auditor", "capturista"}, "cuatro roles")


def main() -> int:
    test_password()
    test_tokens()
    test_totp()
    test_acciones()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de seguridad pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
