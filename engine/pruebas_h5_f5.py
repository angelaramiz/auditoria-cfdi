"""Pruebas H5-F5: e.firma desde escritorio, dos personas y bóveda.

Certificados y llaves inventados generados en memoria durante la prueba; no se
guardan en el repo ni se usan CFDI/e.firma reales. Los certificados usan el
formato del SAT: RFC en 2.5.4.45 (``RFC / CURP`` o ``RFC empresa / RFC
representante``) y la CURP en 2.5.4.5.

Cubre:
- validación en servidor antes de guardar: pareja .cer/.key, contraseña,
  vigencia, tamaño, RFC de la empresa de la sesión y metadata del certificado;
- H-1: lectura del RFC como lo emite el SAT en la app y en soporte técnico,
  rechazo de otra empresa, del RFC de la empresa solo como representante y de
  certificados sin RFC (aunque se indique uno);
- H-2: los 422 de validación no devuelven contraseña, llave ni valor recibido;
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
import fiel as modulo_fiel  # noqa: E402
import identidad  # noqa: E402
import seguridad as S  # noqa: E402
from api import aplicacion  # noqa: E402
from api_boveda import huella_archivos_fiel  # noqa: E402

RFC_A = "HFA260101AA1"
RFC_B = "HFB260101BB2"
RFC_C = "HFFC260101CC3"
PWD = "Clave-H5F5-2026"
REPRESENTANTE_FALSO = "REPA260101AA1"
CURP_FALSA = "HFA260101HDFXXX01"
TEC_EMAIL = "tecnico.h5f5@example.mx"
SECRETO_CER = "Certificado-H5F5-NoEco-2026"
SECRETO_KEY = "LlavePrivada-H5F5-NoEco-2026"
SECRETO_PWD = "Contrasena-H5F5-NoEco-2026"
SECRETO_PWD_LARGA = SECRETO_PWD + "x" * 300
SECRETOS = (SECRETO_CER, SECRETO_KEY, SECRETO_PWD, SECRETO_PWD_LARGA)
CLIENTE = TestClient(aplicacion)


def cabecera(token: str, extra: dict | None = None) -> dict:
    return {"Authorization": f"Bearer {token}", **(extra or {})}


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (RFC_A, RFC_B, RFC_C))


def limpiar_tecnico() -> None:
    with identidad.conexion() as ic:
        ic.execute("DELETE FROM tecnicos WHERE email = %s", (TEC_EMAIL,))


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
    *, sat: str | None = None, serial: str = CURP_FALSA,
):
    """Certificado inventado con el formato del SAT.

    ``sat`` es el valor de 2.5.4.45: por omisión ``RFC / RFC representante``
    (persona moral). ``serial`` es 2.5.4.5: por omisión una CURP, como lo
    emite el SAT; pasar ``""`` para omitirlo.
    """
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    if sat is None:
        sat = f"{rfc} / {REPRESENTANTE_FALSO}"
    atributos = [x509.NameAttribute(NameOID.COMMON_NAME, titular)]
    if sat:
        atributos.append(x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), sat))
    if serial:
        atributos.append(x509.NameAttribute(NameOID.SERIAL_NUMBER, serial))
    sujeto = x509.Name(atributos)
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


def soporte_subir_fiel(token_soporte: str, rfc: str, cer: bytes, key: bytes, password: str):
    return CLIENTE.put(
        f"/api/v1/soporte/empresas/{rfc}/boveda/fiel",
        json={"cer_base64": b64(cer), "key_base64": b64(key), "password": password},
        headers=cabecera(token_soporte),
    )


def fiel_guardada(token_sesion: str) -> dict:
    r = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(token_sesion))
    if r.status_code != 200:
        return {}
    return r.json().get("fiel") or {}


def extraer_campos(r) -> dict:
    return r.json() if r.status_code == 200 else {"detail": r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text}


def sin_eco_422(respuesta, secretos: tuple[str, ...] = SECRETOS) -> bool:
    """422 con detalle por campo/motivo, sin input, ctx ni valores secretos."""
    if respuesta.status_code != 422:
        return False
    try:
        detalle = respuesta.json().get("detail")
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(detalle, list) or not detalle:
        return False
    for error in detalle:
        if not isinstance(error, dict):
            return False
        if set(error) - {"type", "loc", "msg"}:
            return False
        texto = json.dumps(error, ensure_ascii=False)
        if any(secreto in texto for secreto in secretos):
            return False
    return all(secreto not in respuesta.text for secreto in secretos)


def main() -> int:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN}, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    limpiar_tecnico()
    api_cli.crear_empresa("Empresa H5F5 Alfa", RFC_A)
    api_cli.crear_empresa("Empresa H5F5 Beta", RFC_B)
    api_cli.crear_empresa("Empresa H5F5 Fisica", RFC_C)
    for email, nombre, rol in (
        ("admin1@h5.mx", "Admin Uno H5", "administrador"),
        ("admin2@h5.mx", "Admin Dos H5", "administrador"),
        ("fiscal@h5.mx", "Fiscal H5", "fiscalista"),
        ("auditor@h5.mx", "Auditor H5", "auditor"),
        ("captura@h5.mx", "Captura H5", "capturista"),
    ):
        api_cli.crear_usuario(RFC_A, email, nombre, rol, PWD)
    api_cli.crear_usuario(RFC_B, "admin@h5b.mx", "Admin Beta H5", "administrador", PWD)
    api_cli.crear_usuario(RFC_C, "admin1@h5c.mx", "Admin Uno H5C", "administrador", PWD)
    api_cli.crear_usuario(RFC_C, "admin2@h5c.mx", "Admin Dos H5C", "administrador", PWD)
    tok_admin1 = login("admin1@h5.mx")
    tok_admin2 = login("admin2@h5.mx")
    tok_fiscal = login("fiscal@h5.mx")
    tok_auditor = login("auditor@h5.mx")
    tok_captura = login("captura@h5.mx")
    tok_b = login("admin@h5b.mx", RFC_B)
    tok_c1 = login("admin1@h5c.mx", RFC_C)
    tok_c2 = login("admin2@h5c.mx", RFC_C)
    sec_admin1 = activar_mfa(tok_admin1)
    sec_admin2 = activar_mfa(tok_admin2)
    sec_fiscal = activar_mfa(tok_fiscal)
    sec_b = activar_mfa(tok_b)
    sec_c1 = activar_mfa(tok_c1)
    sec_c2 = activar_mfa(tok_c2)

    try:
        tecnico = api_cli.crear_tecnico(TEC_EMAIL, "Técnico H5F5", PWD, con_mfa=True)
        r_sop = CLIENTE.post(
            "/api/v1/soporte/sesiones",
            json={"email": TEC_EMAIL, "password": PWD, "codigo": S.codigo_totp(tecnico["secreto"])},
        )
        if r_sop.status_code != 201:
            raise RuntimeError(f"No se pudo iniciar sesión de soporte: {r_sop.status_code} {r_sop.text[:300]}")
        tok_soporte = r_sop.json()["token"]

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
        meta1 = (r.json().get("fiel") or {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and meta1.get("rfc") == RFC_A and meta1.get("titular") == "TITULAR UNO H5F5" and str(meta1.get("vigente_hasta", "")).startswith(str(cert_a.not_valid_after_utc.year)), "carga válida: RFC, titular y vigencia salen del certificado")
        revisar("PRIVATE KEY" not in r.text and "Clave-FIEL-Uno-2026" not in r.text and "cer_base64" not in r.text, "la respuesta no devuelve llave, contraseña ni contenido")
        with psycopg.connect(DSN) as con:
            fila = con.execute(
                "SELECT huella_sha256, contenido_cifrado, metadata FROM secretos_boveda WHERE tenant_id=(SELECT id FROM tenants WHERE rfc=%s) AND tipo='fiel'",
                (RFC_A,),
            ).fetchone()
        revisar(bool(fila) and fila[0] == h and fila[1].startswith("pqc1:") and "Clave-FIEL-Uno-2026" not in fila[1] and "PRIVATE KEY" not in fila[1], "en base vive cifrada y la huella guardada es la de los archivos, no la contraseña")

        casos = [
            ("pareja que no corresponde", cer_a, key_mala, "Clave-FIEL-Mala-2026", 400, "no corresponde"),
            ("contraseña incorrecta", cer_a, key_a, "Clave-Incorrecta-2026", 400, "contraseña"),
            ("e.firma vencida", cer_v, key_v, "Clave-FIEL-Vencida-2026", 400, "vencida"),
            ("e.firma de otra empresa", cer_b, key_b, "Clave-FIEL-Beta-2026", 400, "otra empresa"),
            ("certificado demasiado grande", b"x" * (512 * 1024 + 1), key_a, "Clave-FIEL-Uno-2026", 413, "tamaño máximo"),
        ]
        for etiqueta, cer_caso, key_caso, pw_caso, status_esperado, texto_esperado in casos:
            if etiqueta == "certificado demasiado grande":
                tok_caso = "no-se-consume-por-tamano"
            else:
                _, tok_caso = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_caso, key_caso)
            r = subir_fiel(tok_fiscal, tok_caso, cer_caso, key_caso, pw_caso)
            detalle = extraer_campos(r).get("detail") or ""
            revisar(r.status_code == status_esperado and texto_esperado in detalle and pw_caso not in r.text, f"rechaza {etiqueta} con {status_esperado} y mensaje claro sin contraseña")
            actual = fiel_guardada(tok_fiscal)
            revisar(actual.get("huella_sha256") == h, f"tras rechazar {etiqueta}, la e.firma anterior sigue intacta")

        print("H5-F5: reintento tras fallo de validación y autorización de un solo uso")
        _, tok_reintento = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r_falla = subir_fiel(tok_fiscal, tok_reintento, cer_a, key_a, "Contraseña-Incorrecta-Reintento")
        revisar(r_falla.status_code == 400 and "contraseña" in (extraer_campos(r_falla).get("detail") or "").lower(), "un fallo de validación responde 400 sin revelar la contraseña")
        r_ok = subir_fiel(tok_fiscal, tok_reintento, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r_ok.status_code == 200 and ((r_ok.json().get("fiel") or {}).get("huella_sha256") == h), "tras el fallo la e.firma anterior queda intacta y el reintento válido con el mismo token funciona")
        _, tok_bueno = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a2, key_a2)
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 403 and "archivo" in (extraer_campos(r).get("detail") or ""), "un token emitido para otros archivos se rechaza (huella)")
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a2, key_a2, "Clave-FIEL-Dos-2026")
        revisar(r.status_code == 200 and (r.json().get("fiel") or {}).get("titular") == "TITULAR DOS H5F5", "el mismo token sigue sirviendo para los archivos que autorizó")
        r = subir_fiel(tok_fiscal, tok_bueno, cer_a2, key_a2, "Clave-FIEL-Dos-2026")
        revisar(r.status_code == 403 and "usó" in (extraer_campos(r).get("detail") or ""), "el token ya usado se rechaza al repetir")
        revisar(fiel_guardada(tok_fiscal).get("titular") == "TITULAR DOS H5F5", "el reintento con token usado no daña la e.firma guardada")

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
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == h, "el token vencido no modifica la e.firma anterior")

        print("H5-F5: sin descarga, bitácora sin secretos y soporte")
        r = CLIENTE.get("/api/v1/boveda/fiel", headers=cabecera(tok_auditor))
        revisar(r.status_code == 200 and "contenido" not in r.text.lower() and "PRIVATE KEY" not in r.text, "la consulta de e.firma solo devuelve metadatos")
        r = CLIENTE.get("/api/v1/boveda/secretos", headers=cabecera(tok_admin1))
        revisar(r.status_code == 200 and "PRIVATE KEY" not in r.text and "contenido_cifrado" not in r.text and "Clave-FIEL" not in r.text, "el listado de bóveda no devuelve contenido ni contraseñas")
        r = CLIENTE.get("/api/v1/bitacora", params={"limite": 500}, headers=cabecera(tok_admin1))
        texto = r.text
        revisar(r.status_code == 200 and "Clave-FIEL" not in texto and "PRIVATE KEY" not in texto and "cer_base64" not in texto, "la bitácora no contiene contraseña ni llave privada")
        eventos = r.json().get("eventos", [])
        guardados = [e for e in eventos if e["evento"] == "secreto_boveda_guardado"]
        revisar(bool(guardados) and all("rfc" in e["detalle"] and "titular" in e["detalle"] and "huella_sha256" in e["detalle"] for e in guardados), "la bitácora de e.firma registra usuario, empresa, RFC, titular y huella")
        revisar(any(e["usuario"] == "fiscal@h5.mx" for e in guardados), "la bitácora identifica a quién cargó la e.firma")

        print("H5-F5: doble envío y reemplazo atómico")
        _, tok_doble = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r1 = subir_fiel(tok_fiscal, tok_doble, cer_a, key_a, "Clave-FIEL-Uno-2026")
        r2 = subir_fiel(tok_fiscal, tok_doble, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r1.status_code == 200 and r2.status_code == 403, "doble clic con el mismo token: un solo guardado y el segundo se rechaza")
        actual = fiel_guardada(tok_fiscal)
        revisar(actual.get("rfc") == RFC_A and str(actual.get("vigente_hasta", "")).startswith(str(cert_a.not_valid_after_utc.year)), "tras el doble envío la e.firma queda consistente y completa")

        print("H5-F5 H-1: RFC con formato del SAT en la app y en soporte")
        _, tok_moral = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_a, key_a)
        r = subir_fiel(tok_fiscal, tok_moral, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 200 and (r.json().get("fiel") or {}).get("rfc") == RFC_A, "[H-1] app acepta certificado formato SAT de persona moral de la empresa correcta")
        r = soporte_subir_fiel(tok_soporte, RFC_A, cer_a, key_a, "Clave-FIEL-Uno-2026")
        revisar(r.status_code == 200 and ((r.json().get("secreto") or {}).get("metadata") or {}).get("rfc") == RFC_A, "[H-1] soporte acepta certificado formato SAT de persona moral de la empresa correcta")
        huella_ref = fiel_guardada(tok_fiscal).get("huella_sha256")

        cer_c, key_c, _ = generar_fiel(RFC_C, "Clave-FIEL-Fisica-2026", "TITULAR FISICA H5F5", sat=f"{RFC_C} / {CURP_FALSA}", serial=CURP_FALSA)
        _, tok_c = solicitar_token(tok_c1, sec_c1, tok_c2, sec_c2, cer_c, key_c)
        r = subir_fiel(tok_c1, tok_c, cer_c, key_c, "Clave-FIEL-Fisica-2026")
        revisar(r.status_code == 200 and (r.json().get("fiel") or {}).get("rfc") == RFC_C, "[H-1] app acepta certificado formato SAT de persona física de la empresa correcta")
        r = soporte_subir_fiel(tok_soporte, RFC_C, cer_c, key_c, "Clave-FIEL-Fisica-2026")
        revisar(r.status_code == 200 and ((r.json().get("secreto") or {}).get("metadata") or {}).get("rfc") == RFC_C, "[H-1] soporte acepta certificado formato SAT de persona física de la empresa correcta")

        r = soporte_subir_fiel(tok_soporte, RFC_A, cer_b, key_b, "Clave-FIEL-Beta-2026")
        detalle = str(extraer_campos(r).get("detail") or "")
        revisar(r.status_code == 400 and RFC_B in detalle and "Clave-FIEL-Beta-2026" not in r.text, "[H-1] soporte rechaza certificado formato SAT de otra empresa (400)")
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == huella_ref, "[H-1] tras rechazo de otra empresa en soporte, la e.firma anterior queda intacta")
        r_boveda = CLIENTE.get(f"/api/v1/soporte/empresas/{RFC_A}/boveda", headers=cabecera(tok_soporte))
        secretos_boveda = (r_boveda.json().get("secretos") or []) if r_boveda.status_code == 200 else []
        fiel_boveda = next((s for s in secretos_boveda if s.get("tipo") == "fiel"), {})
        revisar(fiel_boveda.get("huella_sha256") == huella_ref and (fiel_boveda.get("metadata") or {}).get("rfc") == RFC_A, "[H-1] la bóveda de soporte conserva la e.firma anterior de la empresa")

        cer_repr, key_repr, _ = generar_fiel(RFC_B, "Clave-FIEL-Repr-2026", "TITULAR REPRESENTANTE", sat=f"{RFC_B} / {RFC_A}", serial=CURP_FALSA)
        _, tok_repr = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_repr, key_repr)
        r = subir_fiel(tok_fiscal, tok_repr, cer_repr, key_repr, "Clave-FIEL-Repr-2026")
        detalle = str(extraer_campos(r).get("detail") or "")
        revisar(r.status_code == 400 and RFC_B in detalle, "[H-1] app rechaza el RFC de la empresa si solo aparece como representante de otra (400)")
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == huella_ref, "[H-1] tras rechazo del representante en la app, la e.firma anterior queda intacta")
        r = soporte_subir_fiel(tok_soporte, RFC_A, cer_repr, key_repr, "Clave-FIEL-Repr-2026")
        detalle = str(extraer_campos(r).get("detail") or "")
        revisar(r.status_code == 400 and RFC_B in detalle, "[H-1] soporte rechaza el RFC de la empresa si solo aparece como representante de otra (400)")
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == huella_ref, "[H-1] tras rechazo del representante en soporte, la e.firma anterior queda intacta")

        cer_sin, key_sin, _ = generar_fiel(RFC_A, "Clave-FIEL-SinRfc-2026", "TITULAR SIN RFC", sat="", serial=CURP_FALSA)
        try:
            modulo_fiel.cargar_fiel(cer_sin, key_sin, "Clave-FIEL-SinRfc-2026", rfc=RFC_A)
            directo_rechaza = False
            mensaje_directo = ""
        except modulo_fiel.ErrorFiel as error:
            directo_rechaza = True
            mensaje_directo = str(error)
        revisar(directo_rechaza and "indícalo" not in mensaje_directo.lower(), "[H-1] cargar_fiel rechaza un certificado sin RFC aunque se indique un RFC")
        _, tok_sin = solicitar_token(tok_fiscal, sec_fiscal, tok_admin2, sec_admin2, cer_sin, key_sin)
        r = subir_fiel(tok_fiscal, tok_sin, cer_sin, key_sin, "Clave-FIEL-SinRfc-2026")
        detalle = str(extraer_campos(r).get("detail") or "")
        revisar(r.status_code == 400 and "indícalo" not in detalle.lower(), "[H-1] app rechaza certificado sin RFC (400)")
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == huella_ref, "[H-1] tras rechazo de certificado sin RFC en la app, la e.firma anterior queda intacta")
        r = soporte_subir_fiel(tok_soporte, RFC_A, cer_sin, key_sin, "Clave-FIEL-SinRfc-2026")
        revisar(r.status_code == 400, "[H-1] soporte rechaza certificado sin RFC aunque la ruta indique el RFC de la empresa (400)")
        revisar(fiel_guardada(tok_fiscal).get("huella_sha256") == huella_ref, "[H-1] tras rechazo de certificado sin RFC en soporte, la e.firma anterior queda intacta")

        cer_leg, key_leg, _ = generar_fiel(RFC_A, "Clave-FIEL-Legado-2026", "TITULAR LEGADO", sat="", serial=RFC_A)
        try:
            rfc_legado = modulo_fiel.cargar_fiel(cer_leg, key_leg, "Clave-FIEL-Legado-2026").rfc
        except modulo_fiel.ErrorFiel:
            rfc_legado = None
        revisar(rfc_legado == RFC_A, "[H-1] 2.5.4.5 se usa solo cuando contiene un RFC (certificado legado)")

        print("H5-F5 H-2: respuestas 422 sin contraseña ni llave")
        base_app_fiel = {"cer_base64": b64(b"certificado"), "key_base64": b64(b"llave"), "password": SECRETO_PWD}
        casos_app_fiel = [
            ("falta cer", {"key_base64": base_app_fiel["key_base64"], "password": SECRETO_PWD}),
            ("falta key", {"cer_base64": base_app_fiel["cer_base64"], "password": SECRETO_PWD}),
            ("cer tipo incorrecto", {**base_app_fiel, "cer_base64": [SECRETO_CER]}),
            ("key tipo incorrecto", {**base_app_fiel, "key_base64": {"valor": SECRETO_KEY}}),
            ("password tipo incorrecto", {**base_app_fiel, "password": {"valor": SECRETO_PWD}}),
            ("cuerpo lista", [base_app_fiel]),
            ("contraseña larga", {**base_app_fiel, "password": SECRETO_PWD_LARGA}),
        ]
        for etiqueta, cuerpo in casos_app_fiel:
            r = CLIENTE.put("/api/v1/boveda/fiel", json=cuerpo, headers=cabecera(tok_fiscal))
            revisar(sin_eco_422(r), f"[H-2] PUT /boveda/fiel ({etiqueta}): 422 sin contraseña ni llave")

        base_sop_fiel = {"cer_base64": b64(b"certificado"), "key_base64": b64(b"llave"), "password": SECRETO_PWD}
        casos_sop_fiel = [
            ("falta cer", {"key_base64": base_sop_fiel["key_base64"], "password": SECRETO_PWD}),
            ("falta key", {"cer_base64": base_sop_fiel["cer_base64"], "password": SECRETO_PWD}),
            ("falta password", {"cer_base64": base_sop_fiel["cer_base64"], "key_base64": base_sop_fiel["key_base64"]}),
            ("cer tipo incorrecto", {**base_sop_fiel, "cer_base64": [SECRETO_CER]}),
            ("key tipo incorrecto", {**base_sop_fiel, "key_base64": {"valor": SECRETO_KEY}}),
            ("password tipo incorrecto", {**base_sop_fiel, "password": {"valor": SECRETO_PWD}}),
            ("cuerpo lista", [base_sop_fiel]),
            ("contraseña larga", {**base_sop_fiel, "password": SECRETO_PWD_LARGA}),
        ]
        for etiqueta, cuerpo in casos_sop_fiel:
            r = CLIENTE.put(f"/api/v1/soporte/empresas/{RFC_A}/boveda/fiel", json=cuerpo, headers=cabecera(tok_soporte))
            revisar(sin_eco_422(r), f"[H-2] PUT soporte /boveda/fiel ({etiqueta}): 422 sin contraseña ni llave")

        base_secreto = {
            "nombre": "ciec",
            "contenido_base64": b64(SECRETO_KEY.encode("utf-8")),
            "metadata": {"nota": SECRETO_PWD},
        }
        casos_secreto = [
            ("falta nombre", {"contenido_base64": base_secreto["contenido_base64"], "metadata": {"nota": SECRETO_PWD}}),
            ("falta contenido", {"nombre": "ciec", "metadata": {"nota": SECRETO_PWD}}),
            ("nombre tipo incorrecto", {**base_secreto, "nombre": [SECRETO_CER]}),
            ("contenido tipo incorrecto", {**base_secreto, "contenido_base64": {"valor": SECRETO_KEY}}),
            ("metadata tipo incorrecto", {**base_secreto, "metadata": [SECRETO_PWD]}),
            ("cuerpo lista", [base_secreto]),
            ("nombre largo", {**base_secreto, "nombre": "x" * 121 + SECRETO_CER}),
        ]
        for etiqueta, cuerpo in casos_secreto:
            r = CLIENTE.put("/api/v1/boveda/secretos/ciec", json=cuerpo, headers=cabecera(tok_fiscal))
            revisar(sin_eco_422(r), f"[H-2] PUT /boveda/secretos/{{tipo}} ({etiqueta}): 422 sin contraseña ni llave")

        rutas_acceso = [
            ("/api/v1/sesiones", {"empresa": RFC_A, "email": "fiscal@h5.mx", "password": SECRETO_PWD}),
            ("/api/v1/cuenta/sesiones", {"email": "fiscal@h5.mx", "password": SECRETO_PWD}),
            ("/api/v1/soporte/sesiones", {"email": TEC_EMAIL, "password": SECRETO_PWD}),
            ("/api/v1/cuenta/registro", {"email": "nuevo.h5@example.mx", "nombre": "Nuevo H5", "password": SECRETO_PWD}),
        ]
        for ruta, base in rutas_acceso:
            casos = [
                ("falta password", {k: v for k, v in base.items() if k != "password"}),
                ("password tipo incorrecto", {**base, "password": {"valor": SECRETO_PWD}}),
                ("cuerpo lista", [base]),
                ("contraseña larga", {**base, "password": SECRETO_PWD_LARGA}),
            ]
            if "email" in base and ruta != "/api/v1/cuenta/registro":
                casos.append(("falta email", {"password": SECRETO_PWD}))
            for etiqueta, cuerpo in casos:
                r = CLIENTE.post(ruta, json=cuerpo)
                revisar(sin_eco_422(r), f"[H-2] POST {ruta} ({etiqueta}): 422 sin contraseña ni llave")

        print("H5-F5: soporte técnico conserva su ruta sin segunda persona")
        # La ruta de soporte no exige segundo aprobador (excepción documentada).
        ruta_soporte = (RAIZ / "engine" / "api_soporte.py").read_text(encoding="utf-8")
        revisar(
            '"/empresas/{rfc}/boveda/fiel"' in ruta_soporte
            and "consumir_token" not in ruta_soporte
            and "modulo_fiel.cargar_fiel" in ruta_soporte,
            "la ruta de soporte para e.firma sigue disponible sin segundo aprobador (excepción documentada)",
        )
    finally:
        limpiar()
        limpiar_tecnico()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for f in FALLOS:
            print("  -", f)
        return 1
    print("\nTodas las pruebas H5-F5 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
