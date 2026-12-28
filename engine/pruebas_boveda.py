"""Pruebas de integración de M5: bóveda de secretos y bitácora firmada.

    python pruebas_boveda.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de bóveda.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import seguridad as S  # noqa: E402
from api import aplicacion  # noqa: E402
from boveda import boveda  # noqa: E402

RFC_A = "TST260505AA1"
RFC_B = "TST260505BB2"
PWD = "Clave-M5-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def aplicar_migraciones() -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))


def login(email: str, empresa: str = RFC_A) -> str:
    r = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def activar_mfa(token: str) -> str:
    inicio = cliente.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token))
    assert inicio.status_code == 200, inicio.text
    secreto = inicio.json()["secreto"]
    activacion = cliente.post(
        "/api/v1/yo/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token)
    )
    assert activacion.status_code == 200, activacion.text
    return secreto


def autorizar(token_solicitante: str, secreto_solicitante: str, token_aprobador: str, secreto_aprobador: str, accion: str, recurso: str) -> str:
    r = cliente.post("/api/v1/autorizaciones", json={"accion": accion, "recurso": recurso}, headers=cabecera(token_solicitante))
    assert r.status_code == 201, r.text
    aut_id = r.json()["id"]
    r = cliente.post(
        f"/api/v1/autorizaciones/{aut_id}/confirmar", json={"codigo": S.codigo_totp(secreto_solicitante)}, headers=cabecera(token_solicitante)
    )
    assert r.status_code == 200, r.text
    r = cliente.post(
        f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": S.codigo_totp(secreto_aprobador)}, headers=cabecera(token_aprobador)
    )
    assert r.status_code == 200, r.text
    r = cliente.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(token_solicitante))
    assert r.status_code == 200, r.text
    return r.json()["token"]


def main() -> int:
    aplicar_migraciones()
    limpiar()
    print("Preparación")
    api_cli.crear_empresa("Bóveda Alfa", RFC_A)
    api_cli.crear_empresa("Bóveda Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin1@boveda.mx", "Admin Uno", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "admin2@boveda.mx", "Admin Dos", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal@boveda.mx", "Fiscal Bóveda", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "auditor@boveda.mx", "Auditor Bóveda", "auditor", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bboveda.mx", "Admin Beta", "administrador", PWD)
    tok1 = login("admin1@boveda.mx")
    tok2 = login("admin2@boveda.mx")
    tok_fiscal = login("fiscal@boveda.mx")
    tok_auditor = login("auditor@boveda.mx")
    tok_b = login("admin@bboveda.mx", RFC_B)
    sec1 = activar_mfa(tok1)
    sec2 = activar_mfa(tok2)

    try:
        print("Bóveda de secretos")
        contenido = b"-----BEGIN PRIVATE KEY-----\nCLAVE-FALSA-DE-PRUEBA-2026\n-----END PRIVATE KEY-----\n"
        b64 = base64.b64encode(contenido).decode("ascii")
        revisar(cliente.get("/api/v1/boveda/secretos", headers=cabecera(tok_fiscal)).status_code == 403, "un fiscalista no lista metadatos de la bóveda")
        revisar(cliente.put("/api/v1/boveda/secretos/ciec", json={"nombre": "CIEC", "contenido_base64": b64}, headers=cabecera(tok1)).status_code == 403, "guardar sin autorización temporal da 403")
        revisar(cliente.put("/api/v1/boveda/secretos/inventado", json={"nombre": "x", "contenido_base64": b64}, headers=cabecera(tok1)).status_code == 400, "tipo de secreto inválido da 400")
        token_ciec = autorizar(tok1, sec1, tok2, sec2, "ciec:cambiar", "boveda:ciec")
        r_put = cliente.put(
            "/api/v1/boveda/secretos/ciec",
            json={"nombre": "CIEC 2026", "contenido_base64": b64, "metadata": {"vigencia": "2027-12-31"}},
            headers={**cabecera(tok1), "X-Autorizacion": token_ciec},
        )
        revisar(r_put.status_code == 200, "el administrador guarda la CIEC con token de cuatro ojos")
        meta = r_put.json()["secreto"]
        revisar(meta["tipo"] == "ciec" and meta["huella_sha256"] == hashlib.sha256(contenido).hexdigest() and meta["tamano"] == len(contenido), "devuelve metadatos y huella, no el contenido")
        revisar("contenido" not in json.dumps(meta) and "PRIVATE KEY" not in r_put.text, "la respuesta no filtra el secreto")
        with psycopg.connect(DSN) as con:
            guardado = con.execute(
                "SELECT contenido_cifrado, huella_sha256 FROM secretos_boveda WHERE tenant_id = (SELECT id FROM tenants WHERE rfc=%s) AND tipo='ciec'",
                (RFC_A,),
            ).fetchone()
        revisar(guardado[0].startswith("pqc1:") and "PRIVATE KEY" not in guardado[0], "en la base el secreto vive cifrado en sobre híbrido")
        revisar(boveda().descifrar(guardado[0]) == contenido, "la bóveda puede descifrarlo para uso interno del servidor")
        revisar(
            cliente.put("/api/v1/boveda/secretos/ciec", json={"nombre": "Otro", "contenido_base64": b64}, headers={**cabecera(tok1), "X-Autorizacion": token_ciec}).status_code == 403,
            "el token de autorización es de un solo uso",
        )
        lista = cliente.get("/api/v1/boveda/secretos", headers=cabecera(tok_auditor))
        revisar(lista.status_code == 200 and len(lista.json()["secretos"]) == 1, "el auditor ve los metadatos de la bóveda")
        revisar("PRIVATE KEY" not in lista.text and "contenido_cifrado" not in lista.text, "el listado nunca devuelve el contenido")
        revisar(cliente.get("/api/v1/boveda/secretos", headers=cabecera(tok_b)).json()["secretos"] == [], "otra empresa no ve secretos ajenos")

        print("Borrado con autorización")
        revisar(cliente.delete("/api/v1/boveda/secretos/ciec", headers=cabecera(tok1)).status_code == 403, "borrar sin autorización da 403")
        token_borrar = autorizar(tok1, sec1, tok2, sec2, "ciec:cambiar", "boveda:ciec")
        revisar(cliente.delete("/api/v1/boveda/secretos/otro", headers={**cabecera(tok1), "X-Autorizacion": token_borrar}).status_code == 400, "tipo inválido al borrar da 400")
        revisar(cliente.delete("/api/v1/boveda/secretos/ciec", headers={**cabecera(tok1), "X-Autorizacion": token_borrar}).status_code == 200, "borra la CIEC con token válido")
        revisar(cliente.get("/api/v1/boveda/secretos", headers=cabecera(tok1)).json()["secretos"] == [], "el secreto borrado ya no está")
        revisar(cliente.delete("/api/v1/boveda/secretos/ciec", headers={**cabecera(tok1), "X-Autorizacion": token_borrar}).status_code == 404, "repetir el borrado responde 404")
        token_ciec2 = autorizar(tok1, sec1, tok2, sec2, "ciec:cambiar", "boveda:ciec")
        revisar(cliente.put("/api/v1/boveda/secretos/ciec", json={"nombre": "CIEC 2", "contenido_base64": b64}, headers={**cabecera(tok1), "X-Autorizacion": token_ciec2}).status_code == 200, "se vuelve a guardar la CIEC")
        revisar(cliente.delete("/api/v1/boveda/secretos/ciec", headers={**cabecera(tok1), "X-Autorizacion": token_borrar}).status_code == 403, "el token de borrado usado no sirve otra vez")

        print("Bitácora encadenada y firmada")
        r_ver = cliente.get("/api/v1/bitacora/verificar", headers=cabecera(tok1))
        revisar(r_ver.status_code == 200 and r_ver.json()["valida"] is True, "la cadena de bitácora verifica")
        revisar(r_ver.json()["verificadas"] >= 8 and len(r_ver.json()["ultima_hash"] or "") == 64, "la verificación cubre los eventos y devuelve el último hash")
        revisar(cliente.get("/api/v1/bitacora/verificar", headers=cabecera(tok_fiscal)).status_code == 403, "un fiscalista no verifica la bitácora")
        with psycopg.connect(DSN) as con:
            fila = con.execute(
                "SELECT hash_previo, hash, firma FROM bitacora WHERE tenant_id = (SELECT id FROM tenants WHERE rfc=%s) ORDER BY id DESC LIMIT 1",
                (RFC_A,),
            ).fetchone()
        revisar(fila[0] and len(fila[0]) == 64 and len(fila[1]) == 64 and json.loads(fila[2])["alg"] == "Ed25519+ML-DSA-65", "cada evento lleva hash previo, hash y firma híbrida")
        with psycopg.connect(DSN, autocommit=True) as con:
            try:
                con.execute(
                    "UPDATE bitacora SET detalle = '{\"alterado\": true}'::jsonb "
                    "WHERE id = (SELECT max(id) FROM bitacora WHERE tenant_id = (SELECT id FROM tenants WHERE rfc=%s))",
                    (RFC_A,),
                )
                revisar(False, "la bitácora append-only rechaza el UPDATE directo")
            except psycopg.Error:
                revisar(True, "la bitácora append-only rechaza el UPDATE directo")
            # Simula corrupción con privilegios de dueño desactivando el trigger;
            # la verificación de la cadena debe detectarla.
            con.execute("ALTER TABLE bitacora DISABLE TRIGGER bitacora_solo_agrega_fila_trg")
            try:
                con.execute(
                    "UPDATE bitacora SET detalle = '{\"alterado\": true}'::jsonb "
                    "WHERE id = (SELECT max(id) FROM bitacora WHERE tenant_id = (SELECT id FROM tenants WHERE rfc=%s))",
                    (RFC_A,),
                )
            finally:
                con.execute("ALTER TABLE bitacora ENABLE TRIGGER bitacora_solo_agrega_fila_trg")
        r_mal = cliente.get("/api/v1/bitacora/verificar", headers=cabecera(tok1))
        revisar(r_mal.status_code == 200 and r_mal.json()["valida"] is False and len(r_mal.json()["errores"]) >= 1, "alterar un evento rompe la verificación")
        r_b = cliente.get("/api/v1/bitacora/verificar", headers=cabecera(tok_b))
        revisar(r_b.status_code == 200 and r_b.json()["valida"] is True and r_b.json()["ultima_hash"] != r_ver.json()["ultima_hash"], "otra empresa no ve ni mezcla la cadena ajena")
    finally:
        limpiar()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de bóveda y bitácora pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
