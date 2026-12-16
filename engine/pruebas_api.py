"""Pruebas de integración de la API de identidad, MFA y autorizaciones.

Requieren PostgreSQL (Docker Compose local o DATABASE_URL en el entorno):

    python pruebas_api.py

Si DATABASE_URL no está definida, se intenta leer POSTGRES_PASSWORD de .env
para usar la base local del compose en 127.0.0.1:5433.
"""

from __future__ import annotations

import os
import pathlib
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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de API.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import seguridad as S  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "TST260101AA1"
RFC_B = "TST260101BB2"
PWD = "Clave-Segura-2026"

cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def aplicar_migraciones() -> None:
    entorno = {**os.environ, "DATABASE_URL": DSN}
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env=entorno,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {resultado.stderr or resultado.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))


def login(empresa: str, email: str, password: str = PWD) -> dict:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": password})
    return respuesta


def activar_mfa(token: str) -> str:
    inicio = cliente.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token))
    assert inicio.status_code == 200, inicio.text
    secreto = inicio.json()["secreto"]
    activacion = cliente.post(
        "/api/v1/yo/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token)
    )
    assert activacion.status_code == 200, activacion.text
    return secreto


def codigo(secreto: str) -> str:
    return S.codigo_totp(secreto)


def main() -> int:
    aplicar_migraciones()
    limpiar()
    print("Preparación")
    api_cli.crear_empresa("Prueba API Alfa", RFC_A)
    api_cli.crear_empresa("Prueba API Beta", RFC_B)
    admin1 = api_cli.crear_usuario(RFC_A, "Admin.A@Prueba.mx", "Admin Uno", "administrador", PWD)
    admin2 = api_cli.crear_usuario(RFC_A, "aprobador.a@prueba.mx", "Admin Dos", "administrador", PWD)
    fiscal = api_cli.crear_usuario(RFC_A, "fiscal.a@prueba.mx", "Fiscal Uno", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_B, "admin.b@prueba.mx", "Admin Beta", "administrador", PWD)
    revisar(admin1["email"] == "admin.a@prueba.mx", "el correo se normaliza a minúsculas")
    revisar(admin1["rol"] == "administrador", "se crea el administrador")

    try:
        print("Salud")
        r = cliente.get("/salud")
        revisar(r.status_code == 200 and r.json()["estado"] == "ok", "la API responde y conecta a la base")

        print("Login y sesión")
        revisar(cliente.post("/api/v1/sesiones", json={"empresa": RFC_A, "email": "admin.a@prueba.mx", "password": "mala-mala"}).status_code == 401, "contraseña incorrecta da 401")
        revisar(cliente.post("/api/v1/sesiones", json={"empresa": "XXX010101XX0", "email": "admin.a@prueba.mx", "password": PWD}).status_code == 401, "empresa inexistente da 401")
        r_ok = login(RFC_A, "admin.a@prueba.mx")
        revisar(r_ok.status_code == 201, "login correcto devuelve 201")
        token_admin = r_ok.json()["token"]
        revisar(r_ok.json()["empresa"]["rfc"] == RFC_A, "la sesión trae la empresa correcta")
        revisar(r_ok.json()["usuario"]["rol"] == "administrador", "la sesión trae el rol")
        r_yo = cliente.get("/api/v1/yo", headers=cabecera(token_admin))
        revisar(r_yo.status_code == 200 and r_yo.json()["empresa"]["rfc"] == RFC_A, "/yo devuelve la empresa de la sesión")
        revisar(cliente.get("/api/v1/yo").status_code == 401, "sin token da 401")
        revisar(cliente.get("/api/v1/yo", headers={"Authorization": "Bearer basura"}).status_code == 401, "token basura da 401")
        revisar(cliente.get("/api/v1/yo", headers=cabecera("11111111-1111-1111-1111-111111111111.abc")).status_code == 401, "token inventado da 401")

        token_admin_b = login(RFC_B, "admin.b@prueba.mx").json()["token"]
        token_fiscal = login(RFC_A, "fiscal.a@prueba.mx").json()["token"]

        print("Roles y aislamiento")
        revisar(cliente.get("/api/v1/usuarios", headers=cabecera(token_fiscal)).status_code == 403, "un fiscalista no lista usuarios")
        r_usuarios = cliente.get("/api/v1/usuarios", headers=cabecera(token_admin))
        correos = [u["email"] for u in r_usuarios.json()["usuarios"]]
        revisar(r_usuarios.status_code == 200 and len(correos) == 3, "el administrador ve solo los 3 usuarios de su empresa")
        revisar("admin.b@prueba.mx" not in correos, "no ve usuarios de la otra empresa")
        revisar(cliente.get("/api/v1/bitacora", headers=cabecera(token_fiscal)).status_code == 403, "un fiscalista no ve la bitácora")
        r_bitacora = cliente.get("/api/v1/bitacora", headers=cabecera(token_admin))
        eventos = [e["evento"] for e in r_bitacora.json()["eventos"]]
        revisar(r_bitacora.status_code == 200 and "sesion_iniciada" in eventos, "la bitácora registra el login")
        revisar("sesion_fallida" in eventos, "la bitácora registra el intento fallido")
        revisar(all(e["usuario"] != "admin.b@prueba.mx" for e in r_bitacora.json()["eventos"]), "la bitácora está aislada por empresa")

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            revisar(con.execute("SELECT count(*) FROM usuarios").fetchone()[0] == 0, "RLS: sin empresa en sesión no devuelve usuarios")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (admin1["empresa_id"],))
            total = con.execute("SELECT count(*) FROM usuarios").fetchone()[0]
            ajeno = con.execute("SELECT count(*) FROM usuarios WHERE email = 'admin.b@prueba.mx'").fetchone()[0]
            revisar(total == 3 and ajeno == 0, "RLS: con empresa A solo se ven sus usuarios")

        temporal = login(RFC_A, "fiscal.a@prueba.mx").json()["token"]
        revisar(cliente.delete("/api/v1/sesiones/actual", headers=cabecera(temporal)).status_code == 200, "cerrar sesión responde ok")
        revisar(cliente.get("/api/v1/yo", headers=cabecera(temporal)).status_code == 401, "la sesión cerrada ya no sirve")

        print("MFA")
        inicio = cliente.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token_admin))
        revisar(inicio.status_code == 200 and inicio.json()["otpauth"].startswith("otpauth://totp/"), "inicia el alta de MFA con enlace otpauth")
        secreto_admin = inicio.json()["secreto"]
        revisar(cliente.post("/api/v1/yo/mfa/activar", json={"codigo": "000000"}, headers=cabecera(token_admin)).status_code == 400, "código incorrecto no activa MFA")
        revisar(cliente.post("/api/v1/yo/mfa/activar", json={"codigo": codigo(secreto_admin)}, headers=cabecera(token_admin)).status_code == 200, "código correcto activa MFA")
        revisar(cliente.get("/api/v1/yo", headers=cabecera(token_admin)).json()["usuario"]["mfa_activo"] is True, "el perfil muestra MFA activo")
        revisar(cliente.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token_admin)).status_code == 409, "no se reinicia MFA ya activo")

        print("Autorización temporal con cuatro ojos")
        revisar(cliente.post("/api/v1/autorizaciones", json={"accion": "inventada"}, headers=cabecera(token_admin)).status_code == 400, "acción desconocida da 400")
        revisar(cliente.post("/api/v1/autorizaciones", json={"accion": "usuario:rol", "huella": "zz"}, headers=cabecera(token_admin)).status_code == 400, "huella mal formada da 400")
        revisar(cliente.post("/api/v1/autorizaciones", json={"accion": "usuario:rol"}, headers=cabecera(token_fiscal)).status_code == 400, "sin MFA activo no se crean autorizaciones")

        r_aut = cliente.post(
            "/api/v1/autorizaciones",
            json={"accion": "usuario:rol", "recurso": fiscal["id"], "proposito": "promover a auditor"},
            headers=cabecera(token_admin),
        )
        revisar(r_aut.status_code == 201 and r_aut.json()["requiere_aprobador"] is True, "crea la solicitud en estado pendiente")
        aut_id = r_aut.json()["id"]
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(token_admin)).status_code == 409, "sin MFA confirmado no hay token")
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/confirmar", json={"codigo": "000000"}, headers=cabecera(token_admin)).status_code == 400, "confirmar con código malo da 400")
        r_conf = cliente.post(f"/api/v1/autorizaciones/{aut_id}/confirmar", json={"codigo": codigo(secreto_admin)}, headers=cabecera(token_admin))
        revisar(r_conf.status_code == 200 and r_conf.json()["estado"] == "espera_aprobacion", "primer MFA deja la solicitud esperando aprobador")
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": codigo(secreto_admin)}, headers=cabecera(token_admin)).status_code == 409, "quien solicita no puede aprobar su propia autorización")
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": "123456"}, headers=cabecera(token_fiscal)).status_code == 403, "un no administrador no puede aprobar")
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(token_admin)).status_code == 409, "sin segundo aprobador no hay token")

        secreto_admin2 = activar_mfa(login(RFC_A, "aprobador.a@prueba.mx").json()["token"])
        token_admin2 = login(RFC_A, "aprobador.a@prueba.mx").json()["token"]
        r_apr = cliente.post(f"/api/v1/autorizaciones/{aut_id}/aprobar", json={"codigo": codigo(secreto_admin2)}, headers=cabecera(token_admin2))
        revisar(r_apr.status_code == 200 and r_apr.json()["estado"] == "aprobada", "otro administrador con su MFA aprueba")

        r_tok = cliente.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(token_admin))
        revisar(r_tok.status_code == 200 and r_tok.json()["accion"] == "usuario:rol", "el solicitante recibe su token temporal")
        token_autorizacion = r_tok.json()["token"]
        revisar(cliente.post(f"/api/v1/autorizaciones/{aut_id}/token", headers=cabecera(token_admin)).status_code == 409, "el token no se emite dos veces")

        ruta_rol = f"/api/v1/usuarios/{fiscal['id']}/rol"
        revisar(cliente.patch(ruta_rol, json={"rol": "auditor"}, headers=cabecera(token_admin)).status_code == 403, "cambiar rol sin token da 403")
        revisar(cliente.patch(ruta_rol, json={"rol": "auditor"}, headers={**cabecera(token_admin), "X-Autorizacion": "inventado"}).status_code == 403, "token inventado da 403")
        otra_ruta = f"/api/v1/usuarios/{admin2['id']}/rol"
        revisar(cliente.patch(otra_ruta, json={"rol": "fiscalista"}, headers={**cabecera(token_admin), "X-Autorizacion": token_autorizacion}).status_code == 403, "el token está atado al recurso exacto")
        revisar(cliente.patch(ruta_rol, json={"rol": "superadmin"}, headers={**cabecera(token_admin), "X-Autorizacion": token_autorizacion}).status_code == 400, "rol inválido da 400 sin quemar el token")
        r_cambio = cliente.patch(ruta_rol, json={"rol": "auditor"}, headers={**cabecera(token_admin), "X-Autorizacion": token_autorizacion})
        revisar(r_cambio.status_code == 200 and r_cambio.json()["rol"] == "auditor", "con token válido cambia el rol")
        revisar(cliente.patch(ruta_rol, json={"rol": "fiscalista"}, headers={**cabecera(token_admin), "X-Autorizacion": token_autorizacion}).status_code == 403, "el token ya usado no sirve otra vez")
        revisar(cliente.get("/api/v1/yo", headers=cabecera(token_fiscal)).json()["usuario"]["rol"] == "auditor", "el usuario objetivo refleja el rol nuevo")

        print("Autorización de un solo aprobador")
        r_simple = cliente.post("/api/v1/autorizaciones", json={"accion": "datos:exportar"}, headers=cabecera(token_admin))
        revisar(r_simple.status_code == 201 and r_simple.json()["requiere_aprobador"] is False, "acción simple no pide segundo aprobador")
        simple_id = r_simple.json()["id"]
        r_conf2 = cliente.post(f"/api/v1/autorizaciones/{simple_id}/confirmar", json={"codigo": codigo(secreto_admin)}, headers=cabecera(token_admin))
        revisar(r_conf2.status_code == 200 and r_conf2.json()["estado"] == "aprobada", "con un MFA queda aprobada")
        r_tok2 = cliente.post(f"/api/v1/autorizaciones/{simple_id}/token", headers=cabecera(token_admin))
        revisar(r_tok2.status_code == 200 and r_tok2.json()["accion"] == "datos:exportar", "emite token para la acción simple")

        print("Bitácora de la operación")
        eventos = [e["evento"] for e in cliente.get("/api/v1/bitacora", headers=cabecera(token_admin)).json()["eventos"]]
        for esperado in ("mfa_activado", "autorizacion_creada", "autorizacion_confirmada", "autorizacion_aprobada", "autorizacion_emitida", "rol_cambiado"):
            revisar(esperado in eventos, f"queda registrado {esperado}")

        print("Cierre de sesión")
        revisar(cliente.delete("/api/v1/sesiones/actual", headers=cabecera(token_admin)).status_code == 200, "el administrador cierra su sesión")
        revisar(cliente.get("/api/v1/yo", headers=cabecera(token_admin)).status_code == 401, "el token revocado ya no sirve")
    finally:
        limpiar()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de la API pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
