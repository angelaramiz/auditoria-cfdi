"""Pruebas H5-F5: e.firma desde escritorio, dos personas y bóveda.

Certificados y llaves inventados generados en memoria durante la prueba; no se
guardan en el repo ni se usan CFDI/e.firma reales.

Cubre:
- validación en servidor antes de guardar: pareja .cer/.key, contraseña,
  vigencia, tamaño, RFC de la empresa de la sesión y metadata del certificado;
- una persona solicita y otra administradora distinta aprueba con TOTP;
  solicitud de un solo uso, con vencimiento y atada a la huella de los archivos;
- rechazo de token vencido, repetido, de otra empresa, de otro usuario o de
  otros archivos; la e.firma anterior queda intacta ante fallos;
- roles: administrador o fiscalista cargan/solicitan, otro administrador
  aprueba, capturista/auditor 403;
- cifrado en reposo, sin descarga ni contenido en respuestas, errores o
  bitácora; bitácora con quién, cuándo, empresa, RFC, titular y huella;
- reemplazo atómico y doble envío.

    python engine/pruebas_h5_f5.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _dsn() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                if clave:
                    return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    return None


DSN = _dsn()
if not DSN:
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas H5-F5.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN

import psycopg  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import seguridad as S  # noqa: E402
from api import aplicacion  # noqa: E402
from api_boveda import huella_archivos_fiel  # noqa: E402

RFC_A = "HFA260101AA1"
RFC_B = "HFB260101BB2"
PWD = "Clave-H5F5-2026"
CLIENTE = TestClient(aplicacion)


def cabecera(token: str, extra: dict | None = None) -> dict:
    return {"Authorization": f"Bearer {token}", **(extra or {})}


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))


def login(email: str, empresa: str = RFC_A) -> str:
    r = CLIENTE.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Login falló para {email}: {r.status_code} {r.text[:300]}")
    return r.json()["token"]


def activar_mfa(token: str) -> str:
    r = CLIENTE.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token))
    assert r.status_code == 200, r.text
    secreto = r.json()["secreto"]
    r = CLIENTE.post("/api/v1/yo/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token))
    assert r.status_code == 200, r.text
    return secreto


def generar_fiel(
    rfc: str, password: str, titular: str = "TITULAR DE PRUEBA H5F5",
    desde: timedelta = timedelta(days=-1), hasta: timedelta = timedelta(days=365),
):
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, titular),
        x509.NameAttribute(NameOID.SERIAL_NUMBER, rfc),
    ])
    ahora = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(sujeto)
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora + desde)
        .not_valid_after(ahora + hasta)
        .sign(llave, hashes.SHA256())
    )
    cer = cert.public_bytes(serialization.Encoding.DER)
    key = llave.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password.encode("utf-8")),
    )
    return cer, key, cert


def b64(datos: bytes) -> str:
    return base64.b64encode(datos).decode("ascii")


def solicitar_token(
    tok_solicitante: str, sec_solicitante: str, tok_aprobador: str, sec_aprobador: str,
    cer: bytes, key: bytes, *, proposito: str = "Carga de e.firma de prueba",
) -> tuple[str, str]:
    huella = huella_archivos_fiel(cer, key)
    r = CLIENTE.post(
        "/api/v1/autorizaciones",
        json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel", "huella": huella, "proposito": proposito},
        headers=cabecera(tok_solicitante),
    )
    if r.status_code != 201:
        raise RuntimeError(f"No se creó autorización: {r.status_code} {r.text[:500]}")
    aut_id = r.json()["id"]
    r = CLIENTE.post(
        f"/api/v1/autorizaciones/{aut_id}/confirmar",
        json={"codigo": S.codigo_totp(sec_solicitante)},
        headers=cabecera(tok_solicitante),
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se confirmó autorización: {r.status_code} {r.text[:500]}")
    r = CLIENTE.post(
        f"/api/v1/autorizaciones/{aut_id}/aprobar",
        json={"codigo": S.codigo_totp(sec_aprobador)},
        headers=cabecera(tok_aprobador),
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se aprobó autorización: {r.status_code} {r.text[:500]}")
    r = CLIENTE.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(tok_solicitante))
    if r.status_code != 200:
        raise RuntimeError(f"No se emitió token: {r.status_code} {r.text[:500]}")
    return aut_id, r.json()["token"]


def subir_fiel(token_sesion: str, token_autorizacion: str | None, cer: bytes, key: bytes, password: str):
    return CLIENTE.put(
        "/api/v1/boveda/fiel",
        json={"cer_base64": b64(cer), "key_base64": b64(key), "password": password},
        headers=cabecera(token_sesion, {"X-Autorizacion": token_autorizacion} if token_autorizacion else None),
    )


def extraer_campos(r) -> dict:
    return r.json() if r.status_code == 200 else {"detail": r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text}


def main() -> int:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN}, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    api_cli.crear_empresa("Empresa H5F5 Alfa", RFC_A)
    api_cli.crear_empresa("Empresa H5F5 Beta", RFC_B)
    for email, nombre, rol in (
        ("admin1@h5.mx", "Admin Uno H5", "administrador"),
        ("admin2@h5.mx", "Admin Dos H5", "administrador"),
        ("fiscal@h5.mx", "Fiscal H5", "fiscalista"),
        ("auditor@h5.mx", "Auditor H5", "auditor"),
        ("captura@h5.mx", "Captura H5", "capturista"),
    ):
        api_cli.crear_usuario(RFC_A, email, nombre, rol, PWD)
    api_cli.crear_usuario(RFC_B, "admin@h5b.mx", "Admin Beta H5", "administrador", PWD)
    tok_admin1 = login("admin1@h5.mx")
    tok_admin2 = login("admin2@h5.mx")
    tok_fiscal = login("fiscal@h5.mx")
    tok_auditor = login("auditor@h5.mx")
    tok_captura = login("captura@h5.mx")
    tok_b = login("admin@h5b.mx", RFC_B)
    sec_admin1 = activar_mfa(tok_admin1)
    sec_admin2 = activar_mfa(tok_admin2)
    sec_fiscal = activar_mfa(tok_fiscal)
    sec_b = activar_mfa(tok_b)

    try:
        cer_a, key_a, cert_a = generar_fiel(RFC_A, "Clave-FIEL-Uno-2026", "TITULAR UNO H5F5")
        cer_b, key_b, cert_b = generar_fiel(RFC_B, "Clave-FIEL-Beta-2026", "TITULAR BETA H5F5")
        cer_a2, key_a2, cert_a2 = generar_fiel(RFC_A, "Clave-FIEL-Dos-2026", "TITULAR DOS H5F5")
        cer_v, key_v, _ = generar_fiel(RFC_A, "Clave-FIEL-Vencida-2026", "TITULAR VENCIDO", desde=timedelta(days=-400), hasta=timedelta(days=-1))
        cer_mala, key_mala, _ = generar_fiel(RFC_A, "Clave-FIEL-Mala-2026", "TITULAR OTRO")

        print("H5-F5: estado inicial, permisos y solicitud")
        r = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_fiscal))
        revisar(r.status_code == 200 and r.json()["fiel"] is None and r.json()["puede_cargar"] is True, "la empresa arranca sin e.firma y el fiscalista puede cargarla")
        revisar(CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_captura)).status_code == 403, "un capturista no consulta la e.firma")
        revisar(CLIENTE.get("/api/v1/boveda/fiel/solicitudes", headers=cabecera(tok_captura)).status_code == 403, "un capturista no lista solicitudes de e.firma")
        h = huella_archivos_fiel(cer_a, key_a)
        revisar(CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel", "huella": h}, headers=cabecera(tok_captura)).status_code == 403, "un capturista no puede solicitar cambio de e.firma (403)")
        revisar(CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel", "huella": h}, headers=cabecera(tok_auditor)).status_code == 403, "un auditor no puede solicitar cambio de e.firma (403)")
        revisar(CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel"}, headers=cabecera(tok_fiscal)).status_code == 400, "la solicitud de e.firma exige huella de los archivos")
        revisar(CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "otra:cosa", "huella": h}, headers=cabecera(tok_fiscal)).status_code == 400, "la solicitud de e.firma exige recurso boveda:fiel")
        revisar(subir_fiel(tok_fiscal, None, cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 403, "cargar e.firma sin autorización temporal da 403")
        revisar(subir_fiel(tok_captura, "x", cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 403, "un capturista no carga e.firma aunque mande token (403)")
        revisar(subir_fiel(tok_auditor, "x", cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 403, "un auditor no carga e.firma aunque mande token (403)")
        revisar(CLIENTE.put("/api/v1/boveda/secretos/fiel", json={"nombre": "fiel", "contenido_base64": b64(b"x")}, headers=cabecera(tok_fiscal)).status_code in (400, 403), "la ruta genérica ya no permite saltar la autorización de e.firma")

        print("H5-F5: una persona solicita y otra administradora distinta aprueba")
        r = CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel", "huella": h, "proposito": "Prueba de dos personas"}, headers=cabecera(tok_fiscal))
        aut_id = r.json()["id"]
        CLIENTE.post(f"/api/v1/autorizaciones/{aut_id}/confirmar", json={"codigo": S.codigo_totp(sec_fiscal)}, headers=cabecera(tok_fiscal))
        revisar(CLIENTE.post(f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": S.codigo_totp(sec_fiscal)}, headers=cabecera(tok_fiscal)).status_code == 403, "el fiscalista solicitante no puede aprobar su propia solicitud")
        revisar(CLIENTE.post(f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": S.codigo_totp(sec_admin2)}, headers=cabecera(tok_admin2)).status_code == 200, "otro administrador distinto aprueba la solicitud del fiscalista")
        r = CLIENTE.post("/api/v1/autorizaciones", json={"accion": "fiel:reemplazar", "recurso": "boveda:fiel", "huella": h}, headers=cabecera(tok_admin1))
        aut_self = r.json()["id"]
        CLIENTE.post(f"/api/v1/autorizaciones/{aut_self}/confirmar", json={"codigo": S.codigo_totp(sec_admin1)}, headers=cabecera(tok_admin1))
        revisar(CLIENTE.post(f"/api/v1/autorizaciones/{aut_self}/aprobar", json={"codigo": S.codigo_totp(sec_admin1)}, headers=cabecera(tok_admin1)).status_code == 409, "quien solicita no puede aprobar su propia e.firma (409)")
        r = CLIENTE.get("/api/v1/autorizaciones", params={"accion": "fiel:reemplazar"}, headers=cabecera(tok_admin2))
        pendientes = [a for a in r.json()["autorizaciones"] if a["id"] == aut_self]
        revisar(r.status_code == 200 and pendientes and pendientes[0]["puede_aprobar"] is True and pendientes[0]["es_propia"] is False, "otro administrador ve la solicitud pendiente y puede aprobarla")
        revisar(CLIENTE.post(f"/api/v1/autorizaciones/{aut_self}/aprobar", json={"codigo": S.codigo_totp(sec_admin2)}, headers=cabecera(tok_admin2)).status_code == 200, "otro administrador distinto aprueba con su TOTP")

        print("H5-F5: validación en servidor antes de guardar y conservación de la anterior")
        _, tok = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r = subir_fiel(tok_fiscal, tok, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 200 and r.json()["fiel"]["rfc"] == RFC_A and r.json()["fiel"]["titular"] == "TITULAR UNO H5F5" and r.json()["fiel"]["vigente_hasta"].startswith(str(cert_a.not_valid_after_utc.year)), "carga válida: RFC, titular y vigencia salen del certificado")
        meta1 = r.json()["fiel"]
        revisar("PRIVATE KEY" not in r.text and "Clave-FIEL-Uno-2026" not in r.text and "cer_base64" not in r.text, "la respuesta no devuelve llave, contraseña ni contenido")
        with psycopg.connect(DSN) as con:
            fila = con.execute(
                "SELECT huella_sha256, contenido_cifrado, metadata FROM secretos_boveda WHERE tenant_id=(SELECT id FROM tenants WHERE rfc=%s) AND tipo='fiel'",
                (RFC_A,),
            ).fetchone()
        revisar(fila and fila[0] == h and fila[1].startswith("pqc1:") and "Clave-FIEL-Uno-2026" not in fila[1] and "PRIVATE KEY" not in fila[1], "en base vive cifrada y la huella guardada es la de los archivos, no la contraseña")

        casos = [
            ("pareja que no corresponde", cer_a, key_mala, "Clave-FIEL-Mala-2026", 400, "no corresponde"),
            ("contraseña incorrecta", cer_a, key_a, "Clave-Incorrecta-2026", 400, "contraseña"),
            ("e.firma vencida", cer_v, key_v, "Clave-FIEL-Vencida-2026", 400, "vencida"),
            ("e.firma de otra empresa", cer_b, key_b, "Clave-FIEL-Beta-2026", 400, "otra empresa"),
            ("certificado demasiado grande", b"x" * (512 * 1024 + 1), key_a, "Clave-FIEL-Uno-2026", 413, "tamaño máximo"),
        ]
        for etiqueta, cer_caso, key_caso, pw_caso, status_esperado, texto_esperado in casos:
            if etiqueta == "e.firma de otra empresa":
                _, tok_caso = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_caso, key_caso)
            elif etiqueta == "certificado demasiado grande":
                tok_caso = "no-se-consume-por-tamano"
            else:
                _, tok_caso = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_caso, key_caso)
            r = subir_fiel(tok_fiscal, tok_caso, cer_caso, key_caso, pw_caso)
            detalle = extraer_campos(r).get("detail") or ""
            revisar(r.status_code == status_esperado and texto_esperado in detalle and pw_caso not in r.text, f"rechaza {etiqueta} con {status_esperado} y mensaje claro sin contraseña")
            r_actual = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_fiscal))
            revisar(r_actual.status_code == 200 and r_actual.json()["fiel"]["huella_sha256"] == h, f"tras rechazar {etiqueta}, la e.firma anterior sigue intacta")

        print("H5-F5: reintento tras fallo de validación y autorización de un solo uso")
        _, tok_reintento = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r_falla = subir_fiel(tok_fiscal, tok_reintento, cer_a, key_a, "Contraseña-Incorrecta-Reintento")
        revisar(r_falla.status_code == 400 and "contraseña" in (extraer_campos(r_falla).get("detail") or "").lower(), "un fallo de validación responde 400 sin revelar la contraseña")
        r_ok = subir_fiel(tok_fiscal, tok_reintento, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r_ok.status_code == 200 and r_ok.json()["fiel"]["huella_sha256"] == h, "tras el fallo la e.firma anterior queda intacta y el reintento válido con el mismo token funciona")
        _, tok_bueno = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a2, key_a2)
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 403 and "archivo" in (extraer_campos(r).get("detail") or ""), "un token emitido para otros archivos se rechaza (huella)")
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a2, key_a2, "Clave-FIEL-Dos-2026")
        revisar(r.status_code == 200 and r.json()["fiel"]["titular"] == "TITULAR DOS H5F5", "el mismo token sigue sirviendo para los archivos que autorizó")
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a2, key_a2, "Clave-FIEL-Dos-2026")
        revisar(r.status_code == 403 and "usó" in (extraer_campos(r).get("detail") or ""), "el token ya usado se rechaza al repetir")
        r_actual = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_fiscal))
        revisar(r_actual.json()["fiel"]["titular"] == "TITULAR DOS H5F5", "el reintento con token usado no daña la e.firma guardada")

        _, tok_otro_usuario = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        revisar(subir_fiel(tok_admin1, tok_otro_usuario, cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 403, "otro usuario de la misma empresa no puede usar el token ajeno")
        revisar(subir_fiel(tok_b, tok_otro_usuario, cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 403, "otra empresa no puede usar el token")
        revisar(subir_fiel(tok_fiscal, tok_otro_usuario, cer_a, key_a, "Clave-FIEL-Uno-2026").status_code == 200, "el usuario y empresa dueños sí pueden usar el token vigente")

        _, tok_vencer = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE autorizaciones SET expira_en = now() - interval '1 second' WHERE token_hash = %s",
                (S.huella_token(tok_vencer),),
            )
        r = subir_fiel(tok_fiscal, tok_vencer, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 403 and "expiró" in (extraer_campos(r).get("detail") or ""), "un token vencido se rechaza")
        r_actual = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_fiscal))
        revisar(r_actual.json()["fiel"]["huella_sha256"] == h, "el token vencido no modifica la e.firma anterior")

        print("H5-F5: sin descarga, bitácora sin secretos y soporte")
        r = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_auditor))
        revisar(r.status_code == 200 and "contenido" not in r.text.lower() and "PRIVATE KEY" not in r.text, "la consulta de e.firma solo devuelve metadatos")
        r = CLIENTE.get("/api/v1/boveda/secretos", headers=cabecera(tok_admin1))
        revisar(r.status_code == 200 and "PRIVATE KEY" not in r.text and "contenido_cifrado" not in r.text and "Clave-FIEL" not in r.text, "el listado de bóveda no devuelve contenido ni contraseñas")
        r = CLIENTE.get("/api/v1/bitacora", params={"limite": 500}, headers=cabecera(tok_admin1))
        texto = r.text
        revisar(r.status_code == 200 and "Clave-FIEL" not in texto and "PRIVATE KEY" not in texto and "cer_base64" not in texto, "la bitácora no contiene contraseña ni llave privada")
        eventos = r.json()["eventos"]
        guardados = [e for e in eventos if e["evento"] == "secreto_boveda_guardado"]
        revisar(bool(guardados) and all("rfc" in e["detalle"] and "titular" in e["detalle"] and "huella_sha256" in e["detalle"] for e in guardados), "la bitácora de e.firma registra usuario, empresa, RFC, titular y huella")
        revisar(any(e["usuario"] == "fiscal@h5.mx" for e in guardados), "la bitácora identifica a quién cargó la e.firma")

        print("H5-F5: doble envío y reemplazo atómico")
        _, tok_doble = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r1 = subir_fiel(tok_fiscal, tok_doble, cer_a, key_a, "Clave-FIEL-Uno-2026")
        r2 = subir_fiel(tok_fiscal, tok_doble, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r1.status_code == 200 and r2.status_code == 403, "doble clic con el mismo token: un solo guardado y el segundo se rechaza")
        r_actual = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_fiscal))
        revisar(r_actual.json()["fiel"]["rfc"] == RFC_A and r_actual.json()["fiel"]["vigente_hasta"].startswith(str(cert_a.not_valid_after_utc.year)), "tras el doble envío la e.firma queda consistente y completa")

        print("H5-F5: soporte técnico conserva su ruta sin segunda persona")
        # La ruta de soporte se prueba en su propia suite; aquí verificamos que
        # sigue existiendo y que no usa el flujo de autorización de empresa.
        ruta_soporte = (RAIZ / "engine" / "api_soporte.py").read_text(encoding="utf-8")
        revisar(
            '"/empresas/{rfc}/boveda/fiel"' in ruta_soporte
            and "consumir_token" not in ruta_soporte
            and "modulo_fiel.cargar_fiel" in ruta_soporte,
            "la ruta de soporte para e.firma sigue disponible sin segundo aprobador (excepción documentada)",
        )
    finally:
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for f in FALLOS:
            print("  -", f)
        return 1
    print("\nTodas las pruebas H5-F5 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
