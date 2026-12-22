"""Pruebas de integración de Soporte técnico, agentes CLI y PWA de aprobaciones.

Requieren PostgreSQL local (el mismo .env del proyecto) y las dependencias de
la API. Correr desde la raíz::

    python engine/pruebas_soporte_agente.py

Cubre:
- técnico de soporte con MFA TOTP, alta de empresa/usuarios, contraseña,
  activar/desactivar, bóveda e.firma (rechazo de basura) y claves de agente;
- agente con clave ag_...: lecturas, solicitud de acción, bloqueo sin
  aprobación, aprobación por TOTP y por passkey (AutenticadorFalso), rechazo,
  consumo de un solo uso y revocación de la clave;
- PWA de aprobaciones: listado de solicitudes de agentes y autorizaciones de
  usuarios pendientes, rechazo de una autorización;
- archivos estáticos del panel /soporte/ y de la PWA /aprobaciones/;
- CLI cli/agente.py contra un uvicorn real: perfil, facturas, solicitar, esperar
  y ejecutar.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = pathlib.Path(__file__).resolve().parent.parent
CLI = RAIZ / "cli" / "agente.py"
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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de soporte y agentes.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_WEBAUTHN_RP_ID", "localhost")
os.environ.setdefault("AUDITORIA_WEBAUTHN_ORIGENES", "http://localhost:5173,http://localhost:8000")
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import identidad  # noqa: E402
import seguridad as S  # noqa: E402
from api import VERSION, aplicacion  # noqa: E402
from autenticador_prueba import AutenticadorFalso  # noqa: E402

RFC_A = "SOP260101AA1"
RFC_B = "SOP260101BB2"
PWD = "Clave-Soporte-2026"
PWD2 = "Clave-Nueva-2026"
TEC_EMAIL = "tecnico.prueba@example.mx"
LEGACY_TEC = "legacy.tecnico@example.mx"
ADMIN = "admin@prueba.mx"
ADMIN2 = "aprobador@prueba.mx"
FISCAL = "fiscal@prueba.mx"
UUID_FALSO = "11111111-1111-1111-1111-111111111111"

cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def aplicar_migraciones() -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {resultado.stderr or resultado.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))
        con.execute("DELETE FROM tecnicos_soporte WHERE email = %s", (TEC_EMAIL,))
    with identidad.conexion() as icon:
        icon.execute("DELETE FROM tecnicos WHERE email = %s", (LEGACY_TEC,))


def login_usuario(empresa: str, email: str, password: str = PWD):
    return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": password})


def activar_mfa(token: str) -> str:
    inicio = cliente.post("/api/v1/yo/mfa/iniciar", headers=cabecera(token))
    assert inicio.status_code == 200, inicio.text
    secreto = inicio.json()["secreto"]
    activacion = cliente.post(
        "/api/v1/yo/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token)
    )
    assert activacion.status_code == 200, activacion.text
    return secreto


def registrar_passkey(token: str, autenticador: AutenticadorFalso, nombre: str = "Teléfono de prueba"):
    inicio = cliente.post("/api/v1/yo/passkeys/registro", headers=cabecera(token))
    assert inicio.status_code == 200, inicio.text
    credencial = autenticador.registro(inicio.json()["desafio"])
    return cliente.post(
        "/api/v1/yo/passkeys/registro/confirmar",
        json={"nombre": nombre, "credential": credencial},
        headers=cabecera(token),
    )


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _esperar_salud(url: str, segundos: float = 25.0) -> bool:
    limite = time.time() + segundos
    while time.time() < limite:
        try:
            with urllib.request.urlopen(url + "/salud", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    return False


def main() -> int:
    aplicar_migraciones()
    limpiar()

    print("Soporte técnico: cuenta con MFA")
    tecnico = api_cli.crear_tecnico("Tecnico.Prueba@Example.mx", "Técnico Prueba", PWD, con_mfa=True)
    revisar(tecnico["email"] == TEC_EMAIL and tecnico["mfa_activo"] is True and "secreto" in tecnico, "se crea técnico normalizado con MFA activo")
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": TEC_EMAIL, "password": PWD})
    revisar(r.status_code == 401, "técnico con MFA no entra solo con contraseña")
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": TEC_EMAIL, "password": "mala-mala", "codigo": S.codigo_totp(tecnico["secreto"])})
    revisar(r.status_code == 401, "contraseña incorrecta de técnico da 401")
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": TEC_EMAIL, "password": PWD, "codigo": "000000"})
    revisar(r.status_code == 401, "código TOTP incorrecto de técnico da 401")
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": TEC_EMAIL, "password": PWD, "codigo": S.codigo_totp(tecnico["secreto"])})
    revisar(r.status_code == 201 and r.json().get("token"), "técnico entra con contraseña y TOTP")
    tok_tec = r.json()["token"]
    revisar(cliente.get("/api/v1/soporte/yo", headers=cabecera(tok_tec)).json()["tecnico"]["email"] == TEC_EMAIL, "/soporte/yo devuelve al técnico")
    legacy = api_cli.crear_tecnico(LEGACY_TEC, "Técnico Legado", PWD, con_mfa=False)
    revisar(legacy["mfa_activo"] is True and bool(legacy.get("secreto")), "aunque se pida sin MFA, todo técnico nace con TOTP activo")
    with identidad.conexion() as icon:
        icon.execute("UPDATE tecnicos SET mfa_activo = false WHERE email = %s", (LEGACY_TEC,))
    r_legacy = cliente.post("/api/v1/soporte/sesiones", json={"email": LEGACY_TEC, "password": PWD})
    revisar(r_legacy.status_code == 403 and "MFA" in r_legacy.json().get("detail", ""), "un técnico heredado sin MFA no puede entrar a /soporte/")
    revisar(cliente.get("/api/v1/soporte/empresas").status_code == 401, "sin sesión de soporte no se listan empresas")

    print("Soporte técnico: empresas y usuarios")
    r = cliente.post("/api/v1/soporte/empresas", json={"nombre": "Empresa Soporte Alfa", "rfc": RFC_A}, headers=cabecera(tok_tec))
    revisar(r.status_code == 201 and r.json()["empresa"]["rfc"] == RFC_A, "el técnico crea una empresa")
    revisar(cliente.post("/api/v1/soporte/empresas", json={"nombre": "Repetida", "rfc": RFC_A}, headers=cabecera(tok_tec)).status_code == 409, "RFC repetido da 409")
    revisar(cliente.post("/api/v1/soporte/empresas", json={"nombre": "Mala", "rfc": "XXX"}, headers=cabecera(tok_tec)).status_code in (400, 422), "RFC inválido se rechaza")
    cliente.post("/api/v1/soporte/empresas", json={"nombre": "Empresa Soporte Beta", "rfc": RFC_B}, headers=cabecera(tok_tec))
    empresas = cliente.get("/api/v1/soporte/empresas", headers=cabecera(tok_tec)).json()["empresas"]
    revisar({e["rfc"] for e in empresas} >= {RFC_A, RFC_B}, "el listado de soporte ve las empresas creadas")

    base_a = f"/api/v1/soporte/empresas/{RFC_A}"
    r = cliente.post(base_a + "/usuarios", json={"email": "Admin@Prueba.mx", "nombre": "Admin Uno", "rol": "administrador", "password": PWD}, headers=cabecera(tok_tec))
    revisar(r.status_code == 201 and r.json()["usuario"]["email"] == ADMIN and r.json()["usuario"]["rol"] == "administrador", "el técnico crea al administrador (correo normalizado)")
    r = cliente.post(base_a + "/usuarios", json={"email": ADMIN2, "nombre": "Admin Dos", "rol": "administrador", "password": PWD}, headers=cabecera(tok_tec))
    revisar(r.status_code == 201, "el técnico crea al segundo administrador")
    r = cliente.post(base_a + "/usuarios", json={"email": FISCAL, "nombre": "Fiscal Uno", "rol": "fiscalista", "password": PWD}, headers=cabecera(tok_tec))
    revisar(r.status_code == 201, "el técnico crea al fiscalista")
    revisar(cliente.post(base_a + "/usuarios", json={"email": ADMIN, "nombre": "Dup", "rol": "auditor", "password": PWD}, headers=cabecera(tok_tec)).status_code == 409, "correo repetido da 409")
    revisar(cliente.post(base_a + "/usuarios", json={"email": "otro@prueba.mx", "nombre": "Otro", "rol": "jefe", "password": PWD}, headers=cabecera(tok_tec)).status_code == 400, "rol inválido da 400")
    usuarios = cliente.get(base_a + "/usuarios", headers=cabecera(tok_tec)).json()["usuarios"]
    revisar(len(usuarios) == 3 and all(u["mfa_activo"] is False for u in usuarios), "el técnico ve los 3 usuarios de la empresa")

    print("El usuario final solo inicia sesión")
    r_admin = login_usuario(RFC_A, ADMIN)
    revisar(r_admin.status_code == 201 and r_admin.json()["usuario"]["rol"] == "administrador", "el administrador creado por soporte inicia sesión")
    tok_admin = r_admin.json()["token"]
    tok_admin2 = login_usuario(RFC_A, ADMIN2).json()["token"]
    tok_fiscal = login_usuario(RFC_A, FISCAL).json()["token"]
    usuario_id = r_admin.json()["usuario"]["id"]
    r = cliente.patch(base_a + f"/usuarios/{usuario_id}", json={"activo": False}, headers=cabecera(tok_tec))
    revisar(r.status_code == 200 and r.json()["usuario"]["activo"] is False, "el técnico desactiva al usuario")
    revisar(cliente.get("/api/v1/yo", headers=cabecera(tok_admin)).status_code == 401, "desactivar revoca sus sesiones abiertas")
    revisar(login_usuario(RFC_A, ADMIN).status_code == 401, "un usuario desactivado no puede entrar")
    r = cliente.patch(base_a + f"/usuarios/{usuario_id}", json={"activo": True}, headers=cabecera(tok_tec))
    revisar(r.status_code == 200 and r.json()["usuario"]["activo"] is True, "el técnico reactiva al usuario")
    r = cliente.post(base_a + f"/usuarios/{usuario_id}/password", json={"password": PWD2}, headers=cabecera(tok_tec))
    revisar(r.status_code == 200, "el técnico restablece la contraseña")
    revisar(login_usuario(RFC_A, ADMIN, PWD).status_code == 401, "la contraseña vieja ya no sirve")
    r_admin = login_usuario(RFC_A, ADMIN, PWD2)
    revisar(r_admin.status_code == 201, "entra con la contraseña nueva")
    tok_admin = r_admin.json()["token"]
    token_fiscal_activo = login_usuario(RFC_A, FISCAL).json()["token"]

    print("Soporte técnico: bóveda e.firma")
    revisar(cliente.get(base_a + "/boveda", headers=cabecera(tok_tec)).json()["secretos"] == [], "la bóveda de la empresa nueva está vacía")
    r = cliente.put(base_a + "/boveda/fiel", json={"cer_base64": "no-es-base64", "key_base64": "x", "password": "x"}, headers=cabecera(tok_tec))
    revisar(r.status_code == 400, "base64 inválido se rechaza")
    r = cliente.put(base_a + "/boveda/fiel", json={"cer_base64": base64.b64encode(b"basura").decode(), "key_base64": base64.b64encode(b"basura").decode(), "password": "x"}, headers=cabecera(tok_tec))
    revisar(r.status_code == 400 and "e.firma inválida" in r.json().get("detail", ""), "una e.firma inválida se rechaza con mensaje claro")
    revisar(cliente.delete(base_a + "/boveda/fiel", headers=cabecera(tok_tec)).status_code == 404, "borrar una e.firma inexistente da 404")
    revisar(cliente.get(base_a + "/boveda").status_code == 401, "la bóveda de soporte exige sesión de técnico")

    print("Soporte técnico: claves de agente")
    r = cliente.post(base_a + "/agentes", json={"nombre": "Agente Prueba", "descripcion": "CLI de pruebas"}, headers=cabecera(tok_tec))
    revisar(r.status_code == 201 and r.json()["clave"].startswith("ag_"), "el técnico genera una clave ag_...")
    clave_agente = r.json()["clave"]
    agente_id = r.json()["agente"]["id"]
    revisar("token" not in json.dumps(r.json()["agente"]).lower(), "la lista de agentes no expone el hash ni la clave")
    revisar(cliente.post(base_a + "/agentes", json={"nombre": "Agente Prueba"}, headers=cabecera(tok_tec)).status_code == 409, "nombre de agente repetido da 409")
    agentes = cliente.get(base_a + "/agentes", headers=cabecera(tok_tec)).json()["agentes"]
    revisar(len(agentes) == 1 and agentes[0]["permisos"] == ["lectura", "solicitar"], "el agente queda con permisos lectura y solicitar")

    print("Agente CLI: lecturas")
    r = cliente.get("/api/v1/agente/yo", headers=cabecera(clave_agente))
    revisar(r.status_code == 200 and r.json()["empresa"]["rfc"] == RFC_A and r.json()["agente"]["nombre"] == "Agente Prueba", "/agente/yo identifica empresa y agente")
    revisar(cliente.get("/api/v1/agente/yo", headers=cabecera("ag_inventada")).status_code == 401, "clave de agente inventada da 401")
    revisar(cliente.get("/api/v1/agente/yo", headers=cabecera(tok_admin)).status_code == 401, "un token de usuario no sirve como clave de agente")
    r = cliente.get("/api/v1/agente/facturas", headers=cabecera(clave_agente))
    revisar(r.status_code == 200 and r.json()["facturas"] == [] and r.json()["total"] == 0, "el agente lista facturas (vacío en empresa nueva)")
    revisar(cliente.get(f"/api/v1/agente/facturas/{UUID_FALSO}", headers=cabecera(clave_agente)).status_code == 404, "factura inexistente da 404")
    revisar(cliente.get("/api/v1/agente/facturas/no-es-uuid", headers=cabecera(clave_agente)).status_code == 400, "UUID inválido da 400")
    acciones = cliente.get("/api/v1/agente/acciones", headers=cabecera(clave_agente)).json()["acciones"]
    revisar([a["codigo"] for a in acciones] == ["verdad:descartar"], "el catálogo de acciones del agente está disponible")

    print("Agente CLI: solicitud y aprobación humana con TOTP")
    revisar(cliente.get("/api/v1/aprobaciones/pendientes", headers=cabecera(tok_fiscal)).status_code == 403, "un fiscalista no ve aprobaciones pendientes")
    revisar(cliente.post("/api/v1/agente/solicitudes", json={"accion": "inventada", "recurso": "x"}, headers=cabecera(clave_agente)).status_code == 400, "acción de agente desconocida da 400")
    revisar(cliente.post("/api/v1/agente/solicitudes", json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/total", "datos": {"motivo": "corto"}}, headers=cabecera(clave_agente)).status_code == 400, "motivo demasiado corto da 400")
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={
            "accion": "verdad:descartar",
            "recurso": f"{UUID_FALSO}/total",
            "descripcion": "Descartar contradicción de total en factura de prueba",
            "datos": {"motivo": "Ajuste contable autorizado por dirección; se corrige la copia local."},
        },
        headers=cabecera(clave_agente),
    )
    revisar(r.status_code == 201 and r.json()["solicitud"]["estado"] == "pendiente", "el agente crea una solicitud pendiente")
    sol_id = r.json()["solicitud"]["id"]
    revisar(cliente.post("/api/v1/agente/acciones/verdad:descartar", headers=cabecera(clave_agente)).status_code == 403, "sin X-Solicitud la acción del agente se bloquea")
    revisar(cliente.post("/api/v1/agente/acciones/verdad:descartar", json={}, headers={**cabecera(clave_agente), "X-Solicitud": sol_id}).status_code == 409, "con la solicitud pendiente la acción aún no se ejecuta")
    pend = cliente.get("/api/v1/aprobaciones/pendientes", headers=cabecera(tok_admin)).json()
    revisar([s["id"] for s in pend["solicitudes_agente"]] == [sol_id], "la PWA lista la solicitud del agente")
    revisar(pend["solicitudes_agente"][0]["agente"]["nombre"] == "Agente Prueba" and pend["solicitudes_agente"][0]["datos"]["motivo"].startswith("Ajuste"), "la solicitud muestra agente y motivo al aprobador")
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_id}/aprobar", json={}, headers=cabecera(tok_admin)).status_code == 400, "aprobar sin código ni passkey da 400")
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_id}/aprobar", json={"codigo": "000000"}, headers=cabecera(tok_admin)).status_code == 400, "código TOTP incorrecto da 400")
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_id}/passkey/desafio", headers=cabecera(tok_admin)).status_code == 400, "passkey sin passkey registrada da 400")
    secreto_admin = activar_mfa(tok_admin)
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_id}/aprobar", json={"codigo": S.codigo_totp(secreto_admin)}, headers=cabecera(tok_admin))
    revisar(r.status_code == 200 and r.json()["estado"] == "aprobada" and r.json()["metodo"] == "totp", "el administrador aprueba con TOTP")
    r = cliente.get(f"/api/v1/agente/solicitudes/{sol_id}", headers=cabecera(clave_agente))
    revisar(r.status_code == 200 and r.json()["solicitud"]["estado"] == "aprobada", "el agente ve su solicitud aprobada")
    r = cliente.post("/api/v1/agente/acciones/otra:accion", json={}, headers={**cabecera(clave_agente), "X-Solicitud": sol_id})
    revisar(r.status_code == 409 and "otra acción" in r.json().get("detail", ""), "con una acción distinta la solicitud no se ejecuta")
    r = cliente.post("/api/v1/agente/acciones/verdad:descartar", json={}, headers={**cabecera(clave_agente), "X-Solicitud": sol_id})
    revisar(r.status_code == 404 and "no encontrada" in r.json().get("detail", "").lower(), "la acción aprobada se ejecuta y llega al motor (factura de prueba inexistente)")
    revisar(cliente.get(f"/api/v1/agente/solicitudes/{sol_id}", headers=cabecera(clave_agente)).json()["solicitud"]["estado"] == "usada", "la solicitud queda consumida tras ejecutarse")
    revisar(cliente.post("/api/v1/agente/acciones/verdad:descartar", json={}, headers={**cabecera(clave_agente), "X-Solicitud": sol_id}).status_code == 409, "una solicitud usada no se puede reutilizar")

    print("Aprobación con passkey (biometría)")
    auth_admin = AutenticadorFalso()
    revisar(registrar_passkey(tok_admin, auth_admin, "Teléfono de Admin").status_code == 201, "el administrador registra una passkey")
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/iva_trasladado", "datos": {"motivo": "Doble captura en el libro de IVA; se revisó con el XML original."}},
        headers=cabecera(clave_agente),
    )
    sol_pk = r.json()["solicitud"]["id"]
    r_des = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/passkey/desafio", headers=cabecera(tok_admin))
    revisar(r_des.status_code == 200 and r_des.json()["publicKey"]["rpId"] == "localhost", "se emite desafío WebAuthn para la solicitud")
    desafio = r_des.json()["desafio"]
    afirmacion = auth_admin.afirmacion(desafio)
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/aprobar", json={"passkey": {"id": "inventada", "response": {}}}, headers=cabecera(tok_admin)).status_code == 400, "passkey no registrada se rechaza")
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/aprobar", json={"passkey": afirmacion}, headers=cabecera(tok_admin))
    revisar(r.status_code == 200 and r.json()["metodo"] == "passkey", "el administrador aprueba con passkey (biometría)")
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/aprobar", json={"passkey": afirmacion}, headers=cabecera(tok_admin)).status_code == 409, "la solicitud ya aprobada no se aprueba dos veces")

    print("Rechazo y revocación")
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/total", "datos": {"motivo": "Motivo de prueba suficiente para pedir el descarte."}},
        headers=cabecera(clave_agente),
    )
    sol_rech = r.json()["solicitud"]["id"]
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_rech}/rechazar", json={"motivo": "No hay evidencia suficiente"}, headers=cabecera(tok_admin))
    revisar(r.status_code == 200 and r.json()["estado"] == "rechazada", "el administrador rechaza la solicitud con motivo")
    estado_rech = cliente.get(f"/api/v1/agente/solicitudes/{sol_rech}", headers=cabecera(clave_agente)).json()["solicitud"]
    revisar(estado_rech["estado"] == "rechazada" and estado_rech["motivo_rechazo"] == "No hay evidencia suficiente", "el agente ve el rechazo y su motivo")
    revisar(cliente.post("/api/v1/agente/acciones/verdad:descartar", json={}, headers={**cabecera(clave_agente), "X-Solicitud": sol_rech}).status_code == 409, "una solicitud rechazada no se ejecuta")
    r = cliente.post(base_a + "/agentes", json={"nombre": "Agente Temporal"}, headers=cabecera(tok_tec))
    clave_temp = r.json()["clave"]
    agente_temp_id = r.json()["agente"]["id"]
    r = cliente.post("/api/v1/agente/solicitudes", json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/total", "datos": {"motivo": "Solicitud que quedará revocada al retirar la clave."}}, headers=cabecera(clave_temp))
    sol_temp = r.json()["solicitud"]["id"]
    revisar(cliente.delete(base_a + f"/agentes/{agente_temp_id}", headers=cabecera(tok_tec)).status_code == 200, "el técnico revoca la clave de agente")
    revisar(cliente.get("/api/v1/agente/yo", headers=cabecera(clave_temp)).status_code == 401, "la clave revocada ya no sirve")
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
        estado_temp = con.execute("SELECT estado FROM agentes_solicitudes WHERE id = %s", (sol_temp,)).fetchone()["estado"]
    revisar(estado_temp == "revocada", "las solicitudes pendientes del agente revocado pasan a revocadas")

    print("PWA: autorizaciones de usuarios pendientes de segundo aprobador")
    r = cliente.post(
        "/api/v1/autorizaciones",
        json={"accion": "usuario:rol", "recurso": usuario_id, "proposito": "Cambio de rol de prueba"},
        headers=cabecera(tok_admin),
    )
    revisar(r.status_code == 201, "el administrador solicita una autorización sensible")
    aut_id = r.json()["id"]
    r_confirm = cliente.post(f"/api/v1/autorizaciones/{aut_id}/confirmar", json={"codigo": S.codigo_totp(secreto_admin)}, headers=cabecera(tok_admin))
    revisar(r_confirm.status_code == 200 and r_confirm.json()["estado"] == "espera_aprobacion", "la autorización queda esperando segundo aprobador")
    pend2 = cliente.get("/api/v1/aprobaciones/pendientes", headers=cabecera(tok_admin2)).json()
    revisar([a["id"] for a in pend2["autorizaciones"]] == [aut_id] and pend2["autorizaciones"][0]["solicitante"]["email"] == ADMIN, "la PWA lista la autorización para el segundo administrador")
    revisar(cliente.post(f"/api/v1/aprobaciones/autorizaciones/{aut_id}/rechazar", json={"motivo": "No procede"}, headers=cabecera(tok_admin2)).status_code == 200, "el segundo administrador rechaza la autorización")
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
        estado_aut = con.execute("SELECT estado FROM autorizaciones WHERE id = %s", (aut_id,)).fetchone()["estado"]
    revisar(estado_aut == "rechazada", "la autorización rechazada queda en estado rechazada")

    print("Archivos estáticos del panel y la PWA")
    r = cliente.get("/soporte/")
    revisar(r.status_code == 200 and "Soporte técnico" in r.text, "/soporte/ sirve el panel de soporte")
    r = cliente.get("/aprobaciones/")
    revisar(r.status_code == 200 and "manifest.webmanifest" in r.text and "app.js" in r.text, "/aprobaciones/ sirve la PWA")
    r = cliente.get("/aprobaciones/manifest.webmanifest")
    manifiesto = r.json() if r.status_code == 200 else {}
    revisar(r.status_code == 200 and manifiesto.get("display") == "standalone" and manifiesto.get("start_url") == "/aprobaciones/" and len(manifiesto.get("icons", [])) >= 2, "el manifest de la PWA es válido e instalable")
    r = cliente.get("/aprobaciones/sw.js")
    revisar(r.status_code == 200 and "aprobaciones-v5" in r.text, "el service worker de la PWA se sirve")
    r = cliente.get("/aprobaciones/icon-192.png")
    revisar(r.status_code == 200 and r.headers.get("content-type", "").startswith("image/png") and r.content[:8] == b"\x89PNG\r\n\x1a\n", "los iconos PNG de la PWA se sirven")
    revisar(cliente.get("/salud").json()["version"] == VERSION, f"/salud reporta la versión {VERSION}")

    print("CLI cli/agente.py contra un servidor real")
    puerto = _puerto_libre()
    url = f"http://127.0.0.1:{puerto}"
    entorno = {
        **os.environ,
        "DATABASE_URL": DSN,
        "AUDITORIA_SERVICIO": "auditoria",
        "AUDITORIA_WEBAUTHN_RP_ID": "localhost",
        "AUDITORIA_WEBAUTHN_ORIGENES": "http://localhost:5173,http://localhost:8000",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    servidor = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api:aplicacion", "--host", "127.0.0.1", "--port", str(puerto), "--log-level", "warning"],
        cwd=str(RAIZ / "engine"), env=entorno, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        listo = _esperar_salud(url)
        revisar(listo, "uvicorn de prueba levanta en un puerto libre")
        if listo:
            def cli(*argumentos: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, str(CLI), "--url", url, "--clave", clave_agente, *argumentos],
                    env=entorno, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                )

            r = cli("perfil", "--json")
            datos = json.loads(r.stdout) if r.returncode == 0 else {}
            revisar(r.returncode == 0 and datos.get("empresa", {}).get("rfc") == RFC_A, "CLI perfil devuelve la empresa del agente")
            r = cli("facturas", "--json")
            revisar(r.returncode == 0 and json.loads(r.stdout).get("total") == 0, "CLI facturas consulta la API")
            r = cli("acciones")
            revisar(r.returncode == 0 and "verdad:descartar" in r.stdout, "CLI acciones muestra el catálogo")
            r = cli("solicitar", "verdad:descartar", "--recurso", f"{UUID_FALSO}/total", "--datos", '{"motivo":"Solicitud creada desde la CLI para probar el flujo completo."}', "--json")
            datos_cli = json.loads(r.stdout) if r.returncode == 0 else {}
            sol_cli = datos_cli.get("solicitud", {}).get("id")
            revisar(r.returncode == 0 and sol_cli and datos_cli["solicitud"]["estado"] == "pendiente", "CLI solicitar crea la solicitud")
            r_sin = cli("ejecutar", sol_cli)
            revisar(r_sin.returncode == 1 and "aprobada" in r_sin.stderr.lower(), "CLI ejecutar se niega si la solicitud no está aprobada")
            r_ap = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_cli}/aprobar", json={"codigo": S.codigo_totp(secreto_admin)}, headers=cabecera(tok_admin))
            revisar(r_ap.status_code == 200, "el administrador aprueba la solicitud creada por la CLI")
            r = cli("esperar", sol_cli, "--tiempo-limite", "10", "--intervalo", "1", "--json")
            datos_esp = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
            revisar(r.returncode == 0 and datos_esp.get("solicitud", {}).get("estado") == "aprobada", "CLI esperar termina en aprobada")
            r = cli("ejecutar", sol_cli)
            revisar(r.returncode == 1 and "HTTP 404" in r.stderr, "CLI ejecutar llama a la acción aprobada (el motor responde 404 por la factura ficticia)")
            r = cli("estado", sol_cli, "--json")
            revisar(r.returncode == 0 and json.loads(r.stdout)["solicitud"]["estado"] == "usada", "CLI estado confirma que la solicitud quedó usada")
    finally:
        servidor.terminate()
        try:
            servidor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            servidor.kill()

    print("Cierre de sesión de soporte")
    revisar(cliente.delete("/api/v1/soporte/sesiones/actual", headers=cabecera(tok_tec)).status_code == 200, "el técnico cierra su sesión")
    revisar(cliente.get("/api/v1/soporte/empresas", headers=cabecera(tok_tec)).status_code == 401, "la sesión de soporte cerrada ya no sirve")

    limpiar()
    print()
    if FALLOS:
        print(f"FALLARON {len(FALLOS)} comprobaciones:")
        for f in FALLOS:
            print("  -", f)
        return 1
    print("Todo en verde.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
