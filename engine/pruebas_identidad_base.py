"""Pruebas de integración de la identidad base y el onboarding corregido.

Correr desde la raíz con PostgreSQL local::

    python engine/pruebas_identidad_base.py

Cubre el orden nuevo del alta:
1. cuenta base sin empresa (registro, login, MFA, passkeys);
2. dispositivo de confianza (enlaces de un solo uso por servicio, passkey del
   teléfono, mismo dispositivo cubriendo Auditoría y Contabilidad);
3. rol Dev para instalar servicios (soporte no puede, dev sí);
4. empresa + membresía + e.firma y activación de la operación;
5. canje de la sesión base por sesión de empresa y aprobaciones de la PWA con
   TOTP y passkey de la cuenta base.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import urllib.parse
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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de identidad base.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ.setdefault("AUDITORIA_WEBAUTHN_RP_ID", "localhost")
os.environ.setdefault(
    "AUDITORIA_WEBAUTHN_ORIGENES",
    "http://localhost:5173,http://localhost:8000,http://localhost:8080,http://localhost:8081",
)
os.environ["AUDITORIA_URL_AUDITORIA"] = "http://localhost:8080"
os.environ["AUDITORIA_URL_CONTABILIDAD"] = "http://localhost:8081"

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import identidad  # noqa: E402
import seguridad as S  # noqa: E402
from api import VERSION, aplicacion  # noqa: E402
from autenticador_prueba import AutenticadorFalso  # noqa: E402
from webauthn import b64url  # noqa: E402

RFC = "IDE260101AA1"
CUENTA_EMAIL = "ana.base@prueba.mx"
OTRA_EMAIL = "luis.base@prueba.mx"
VINCULAR_EMAIL = "vincular.base@prueba.mx"
PASSKEY_EMAIL = "passkey.solo@prueba.mx"
PWD = "Clave-Identidad-2026"
PWD2 = "Clave-Nueva-Base-2026"
TEC_SOPORTE = "soporte.base@prueba.mx"
TEC_DEV = "dev.base@prueba.mx"
TEC_ADMIN = "admin.base@prueba.mx"
UUID_FALSO = "11111111-1111-1111-1111-111111111111"

cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def limpiar() -> None:
    identidad.asegurar()
    with identidad.conexion() as con:
        con.execute("DELETE FROM cuentas WHERE email IN (%s, %s, %s, %s)", (CUENTA_EMAIL, OTRA_EMAIL, VINCULAR_EMAIL, PASSKEY_EMAIL))
        con.execute("DELETE FROM tecnicos WHERE email IN (%s, %s, %s)", (TEC_SOPORTE, TEC_DEV, TEC_ADMIN))
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))


def codigo_de_enlace(enlace: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(enlace).query)["vincular"][0]


def login_tecnico(email: str, rol: str) -> tuple[str, str]:
    datos = api_cli.crear_tecnico(email, f"Técnico {rol}", PWD, con_mfa=True, rol=rol)
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": email, "password": PWD, "codigo": S.codigo_totp(datos["secreto"])})
    assert r.status_code == 201, r.text
    return r.json()["token"], datos["secreto"]


def reingresar_cuenta(email: str, codigo: str) -> str:
    """Abre una sesión nueva tras una revocación que cierra las sesiones sin vínculo.

    Contraseña+TOTP es una sesión sin vínculo: la regla M2 la cierra cuando la
    cuenta revoca una passkey o un dispositivo. Volver a entrar no cambia lo que
    comprueba la prueba y permite usar la sesión en los pasos siguientes.
    """
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": email, "password": PWD, "codigo": codigo})
    assert r.status_code == 201 and r.json().get("token"), r.text
    return r.json()["token"]


def activar_mfa_cuenta(token: str) -> str:
    inicio = cliente.post("/api/v1/cuenta/mfa/iniciar", headers=cabecera(token))
    assert inicio.status_code == 200, inicio.text
    secreto = inicio.json()["secreto"]
    r = cliente.post("/api/v1/cuenta/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token))
    assert r.status_code == 200, r.text
    return secreto


def main() -> int:
    limpiar()
    print("1. Cuenta base sin empresa: registro y login")
    r = cliente.post("/api/v1/cuenta/registro", json={"email": "Ana.Base@Prueba.mx", "nombre": "Ana Base", "password": PWD})
    revisar(r.status_code == 201 and r.json()["cuenta"]["email"] == CUENTA_EMAIL, "cualquiera se registra sin datos de empresa (correo normalizado)")
    revisar("empresa" not in json.dumps(r.json()["cuenta"]).lower() and "rfc" not in json.dumps(r.json()["cuenta"]).lower(), "la cuenta base no devuelve ni pide datos de empresa")
    token_ana = r.json()["token"]
    revisar(cliente.post("/api/v1/cuenta/registro", json={"email": CUENTA_EMAIL, "nombre": "Otra", "password": PWD}).status_code == 409, "correo repetido da 409")
    revisar(cliente.post("/api/v1/cuenta/registro", json={"email": "malo", "nombre": "X", "password": PWD}).status_code == 400, "correo inválido da 400")
    revisar(cliente.post("/api/v1/cuenta/registro", json={"email": "corta@prueba.mx", "nombre": "X", "password": "123"}).status_code in (400, 422), "contraseña corta se rechaza")
    yo = cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_ana)).json()
    revisar(yo["cuenta"]["mfa_activo"] is False and yo["servicios"] == [] and yo["accesos"] == [] and yo["dispositivos"] == [], "la cuenta nueva no tiene servicios, empresas ni dispositivos")
    revisar(TestClient(aplicacion).get("/api/v1/cuenta/yo").status_code == 401, "sin sesión base no se ve la cuenta")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD})
    revisar(r.status_code == 201 and r.json()["token"], "inicio de sesión base con correo y contraseña")
    revisar(
        r.json().get("requiere_configurar_segundo_factor") is True,
        "el login solo con contraseña avisa que la sesión sirve para configurar el segundo factor",
    )
    revisar(cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": "incorrecta"}).status_code == 401, "contraseña incorrecta da 401")
    revisar(cliente.post("/api/v1/cuenta/sesiones", json={"email": "nadie@prueba.mx", "password": PWD}).status_code == 401, "correo inexistente da el mismo 401 genérico")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD, "recordar": True})
    revisar(r.status_code == 201 and r.json().get("persistente") is True, "el login con «recordar» crea una sesión persistente de la cuenta")
    token_persistente = r.json()["token"]
    revisar(
        datetime.fromisoformat(r.json()["expira_en"]) > datetime.now(timezone.utc) + timedelta(days=29),
        "la sesión persistente vence a 30 días de inactividad",
    )
    with identidad.conexion() as con:
        con.execute(
            "UPDATE cuentas_sesiones SET expira_en = now() + interval '1 day' WHERE token_hash = %s",
            (S.huella_token(token_persistente),),
        )
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_persistente)).status_code == 200, "la sesión persistente sigue activa antes de vencer")
    with identidad.conexion() as con:
        fila = con.execute(
            "SELECT expira_en, persistente FROM cuentas_sesiones WHERE token_hash = %s",
            (S.huella_token(token_persistente),),
        ).fetchone()
    revisar(
        fila["persistente"] is True and fila["expira_en"] > datetime.now(timezone.utc) + timedelta(days=29),
        "cada uso renueva la sesión persistente (sesión deslizante)",
    )
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD})
    revisar(
        r.status_code == 201 and r.json().get("persistente") is False
        and datetime.fromisoformat(r.json()["expira_en"]) <= datetime.now(timezone.utc) + timedelta(hours=13),
        "sin «recordar» la sesión conserva su vigencia corta",
    )

    print("2. Configuración de autenticación: MFA y passkeys")
    inicio = cliente.post("/api/v1/cuenta/mfa/iniciar", headers=cabecera(token_ana))
    revisar(inicio.status_code == 200 and inicio.json().get("secreto") and inicio.json()["otpauth"].startswith("otpauth://totp/"), "se emite secreto TOTP y enlace otpauth")
    revisar(str(inicio.json().get("qr_svg", "")).startswith("<svg") and "viewBox=" in inicio.json()["qr_svg"], "el alta de MFA de la cuenta base incluye el QR en SVG")
    r = cliente.post("/api/v1/cuenta/mfa/activar", json={"codigo": "000000"}, headers=cabecera(token_ana))
    revisar(r.status_code == 400, "código TOTP incorrecto no activa MFA")
    secreto_ana = inicio.json()["secreto"]
    r = cliente.post("/api/v1/cuenta/mfa/activar", json={"codigo": S.codigo_totp(secreto_ana)}, headers=cabecera(token_ana))
    revisar(r.status_code == 200 and r.json()["mfa_activo"] is True, "MFA queda activo con un código válido")
    revisar(cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD}).status_code == 401, "con MFA activo no se entra solo con contraseña")
    revisar(cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD, "codigo": "000000"}).status_code == 401, "código incorrecto da 401")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_ana)})
    revisar(r.status_code == 201 and r.json()["token"], "con MFA activo se entra con correo, contraseña y TOTP")
    revisar(
        r.json().get("requiere_configurar_segundo_factor") is False,
        "el login con TOTP entrega una sesión completa",
    )

    print("2a. M1: vida máxima absoluta de la sesión persistente")
    r = cliente.post(
        "/api/v1/cuenta/sesiones",
        json={"email": CUENTA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_ana), "recordar": True},
    )
    revisar(r.status_code == 201 and r.json().get("persistente") is True, "M1: el login con TOTP y «recordar» crea sesión persistente")
    token_m1_vencida = r.json()["token"]
    dias_max = identidad._dias_sesion_persistente_max()
    with identidad.conexion() as con:
        con.execute(
            "UPDATE cuentas_sesiones SET creada_en = now() - make_interval(days => %s), "
            "expira_en = now() + interval '1 day' WHERE token_hash = %s",
            (dias_max + 1, S.huella_token(token_m1_vencida)),
        )
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_m1_vencida)).status_code == 401,
        "M1: una sesión persistente pasada su vida máxima absoluta se rechaza aunque se haya usado hace poco",
    )
    r = cliente.post(
        "/api/v1/cuenta/sesiones",
        json={"email": CUENTA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_ana), "recordar": True},
    )
    token_m1_tope = r.json()["token"]
    with identidad.conexion() as con:
        con.execute(
            "UPDATE cuentas_sesiones SET creada_en = now() - make_interval(days => %s), "
            "expira_en = now() + interval '1 day' WHERE token_hash = %s",
            (dias_max - 5, S.huella_token(token_m1_tope)),
        )
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_m1_tope)).status_code == 200, "M1: la sesión persistente sigue activa antes de la vida máxima")
    with identidad.conexion() as con:
        fila = con.execute(
            "SELECT creada_en, expira_en FROM cuentas_sesiones WHERE token_hash = %s",
            (S.huella_token(token_m1_tope),),
        ).fetchone()
    revisar(
        fila["expira_en"] <= fila["creada_en"] + timedelta(days=dias_max),
        "M1: renovar por uso no rebasa la vida máxima absoluta desde la creación",
    )

    print("2d. M3: sesión de la PWA en cookie HttpOnly, sin tokens en localStorage")
    cli_cookie = TestClient(aplicacion)
    r = cli_cookie.post(
        "/api/v1/cuenta/sesiones",
        json={"email": CUENTA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_ana), "recordar": True},
    )
    set_cookie = r.headers.get("set-cookie", "")
    revisar(
        r.status_code == 201 and "aprobaciones_sesion=" in set_cookie,
        "M3: el login de la PWA entrega la sesión en una cookie",
    )
    revisar(
        "httponly" in set_cookie.lower() and "samesite=strict" in set_cookie.lower(),
        "M3: la cookie de sesión es HttpOnly y SameSite=Strict",
    )
    revisar(r.json().get("token"), "M3: la API sigue devolviendo el token para el escritorio")
    revisar(
        cli_cookie.get("/api/v1/cuenta/yo").status_code == 200,
        "M3: la cookie HttpOnly autentica la PWA sin que JavaScript lea el token",
    )
    revisar(
        cli_cookie.delete("/api/v1/cuenta/sesiones/actual").status_code == 200,
        "M3: cerrar sesión desde la PWA funciona con la cookie",
    )
    revisar(
        cli_cookie.get("/api/v1/cuenta/yo").status_code == 401,
        "M3: al cerrar sesión se borra la cookie y ya no autentica",
    )

    r = cliente.post("/api/v1/cuenta/mfa/desactivar", json={"codigo": S.codigo_totp(secreto_ana)}, headers=cabecera(token_ana))
    revisar(r.status_code == 409, "no se puede desactivar MFA sin tener otra passkey como segundo factor")

    auth_browser = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    reg = cliente.post("/api/v1/cuenta/yo/passkeys/registro", headers=cabecera(token_ana))
    revisar(reg.status_code == 200 and reg.json()["publicKey"]["rp"]["id"] == "localhost", "se emite desafío para registrar passkey de la cuenta")
    revisar(
        reg.json()["publicKey"]["authenticatorSelection"].get("residentKey") == "required",
        "el registro pide passkey descubrible (residentKey required)",
    )
    r = cliente.post(
        "/api/v1/cuenta/yo/passkeys/registro/confirmar",
        json={"nombre": "Este navegador", "credential": auth_browser.registro(reg.json()["desafio"])},
        headers=cabecera(token_ana),
    )
    revisar(r.status_code == 201 and r.json()["nombre"] == "Este navegador", "la passkey de la cuenta se registra")
    revisar(len(cliente.get("/api/v1/cuenta/yo/passkeys", headers=cabecera(token_ana)).json()["passkeys"]) == 1, "la passkey aparece en la cuenta")
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": CUENTA_EMAIL})
    revisar(des.status_code == 200 and des.json()["publicKey"]["allowCredentials"], "se emite desafío de acceso con passkey")
    r = cliente.post("/api/v1/cuenta/sesiones/passkey", json={"email": CUENTA_EMAIL, "credential": auth_browser.afirmacion(des.json()["desafio"])})
    revisar(r.status_code == 201 and r.json()["token"], "se entra con passkey (biometría) sin escribir código")
    revisar(
        r.json().get("requiere_configurar_segundo_factor") is False,
        "el login con passkey entrega una sesión completa",
    )
    revisar(cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": "nadie@prueba.mx"}).status_code == 401, "passkey para correo inexistente da 401 genérico")

    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={})
    opciones = des.json().get("publicKey", {}) if des.status_code == 200 else {}
    revisar(
        des.status_code == 200 and des.json().get("descubrible") is True and not opciones.get("allowCredentials"),
        "sin correo se emite desafío descubrible (sin lista de credenciales)",
    )
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"credential": auth_browser.afirmacion(des.json()["desafio"]), "recordar": True},
    )
    revisar(
        r.status_code == 201 and r.json().get("persistente") is True and r.json().get("requiere_configurar_segundo_factor") is False,
        "se entra solo con la passkey, sin correo ni contraseña, con sesión persistente",
    )
    revisar(
        cliente.post(
            "/api/v1/cuenta/sesiones/passkey",
            json={"credential": auth_browser.afirmacion(des.json()["desafio"])},
        ).status_code == 401,
        "el desafío descubrible es de un solo uso",
    )
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio")
    revisar(des.status_code == 200 and des.json().get("descubrible") is True, "el desafío descubrible también se emite sin cuerpo")
    mal = auth_browser.afirmacion(des.json()["desafio"], user_handle=b64url(b"otra-cuenta"))
    revisar(
        cliente.post("/api/v1/cuenta/sesiones/passkey", json={"credential": mal}).status_code == 401,
        "una passkey con userHandle de otra cuenta se rechaza",
    )
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"credential": auth_browser.afirmacion(des.json()["desafio"], user_handle=b64url(str(yo["cuenta"]["id"]).encode("utf-8")))},
    )
    revisar(
        r.status_code == 201 and r.json().get("token") and r.json().get("persistente") is False,
        "la passkey descubrible entra con su userHandle correcto y sin «recordar» no persiste",
    )

    print("2b. M2: revocar passkey o dispositivo cierra sus sesiones y se pueden cerrar todas")
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": CUENTA_EMAIL})
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"email": CUENTA_EMAIL, "credential": auth_browser.afirmacion(des.json()["desafio"]), "recordar": True},
    )
    revisar(r.status_code == 201 and r.json().get("persistente") is True, "M2: se abre una sesión persistente con la passkey de Ana")
    token_pk_ana = r.json()["token"]
    passkeys_ana = cliente.get("/api/v1/cuenta/yo/passkeys", headers=cabecera(token_ana)).json()["passkeys"]
    pk_ana = next(p for p in passkeys_ana if p["nombre"] == "Este navegador")
    with identidad.conexion() as con:
        ana_id = str(con.execute("SELECT id FROM cuentas WHERE email = %s", (CUENTA_EMAIL,)).fetchone()["id"])
        sesion_sin_vinculo = identidad.crear_sesion_cuenta(con, ana_id, segundo_factor=True)
    token_sin_vinculo = sesion_sin_vinculo["token"]
    r = cliente.delete(f"/api/v1/cuenta/yo/passkeys/{pk_ana['id']}", headers=cabecera(token_ana))
    revisar(r.status_code == 200, "M2: Ana borra la passkey de su navegador")
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_pk_ana)).status_code == 401,
        "M2: revocar una passkey cierra la sesión creada con ella",
    )
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_sin_vinculo)).status_code == 401,
        "M2: revocar una passkey cierra también las sesiones anteriores a la migración sin vínculo",
    )
    token_ana = reingresar_cuenta(CUENTA_EMAIL, S.codigo_totp(secreto_ana))

    print("2c. A1: cuenta con passkey y sin TOTP no entra solo con contraseña ni registra factores")
    r = cliente.post("/api/v1/cuenta/registro", json={"email": PASSKEY_EMAIL, "nombre": "Passkey Solo", "password": PWD})
    revisar(
        r.status_code == 201 and r.json().get("requiere_configurar_segundo_factor") is True,
        "A1: una cuenta nueva sin factores recibe su sesión de alta",
    )
    token_pk = r.json()["token"]
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_pk)).status_code == 200, "A1: la sesión de alta consulta su cuenta")
    revisar(cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_pk)).status_code == 403, "A1: la sesión de alta todavía no opera")
    auth_solo = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    reg = cliente.post("/api/v1/cuenta/yo/passkeys/registro", headers=cabecera(token_pk))
    r = cliente.post(
        "/api/v1/cuenta/yo/passkeys/registro/confirmar",
        json={"nombre": "Única passkey", "credential": auth_solo.registro(reg.json()["desafio"])},
        headers=cabecera(token_pk),
    )
    revisar(r.status_code == 201, "A1: la cuenta nueva sin factores completa el alta de su primera passkey")
    revisar(cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_pk)).status_code == 200, "A1: al confirmar su primera passkey la sesión de alta queda completa")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": PASSKEY_EMAIL, "password": PWD})
    revisar(
        r.status_code == 401 and "token" not in r.json(),
        "A1: con passkey y sin TOTP, la contraseña sola no da sesión",
    )
    with identidad.conexion() as con:
        passkey_cuenta_id = str(
            con.execute("SELECT id FROM cuentas WHERE email = %s", (PASSKEY_EMAIL,)).fetchone()["id"]
        )
        ses_rest_migrada = identidad.crear_sesion_cuenta(con, passkey_cuenta_id, segundo_factor=False)
    token_rest_migrada = ses_rest_migrada["token"]
    for metodo, ruta, cuerpo in (
        ("GET", "/api/v1/cuenta/yo", None),
        ("GET", "/api/v1/cuenta/accesos", None),
        ("POST", "/api/v1/cuenta/mfa/iniciar", None),
        ("POST", "/api/v1/cuenta/mfa/activar", {"codigo": "000000"}),
        ("POST", "/api/v1/cuenta/yo/passkeys/registro", None),
        (
            "POST",
            "/api/v1/cuenta/yo/passkeys/registro/confirmar",
            {"nombre": "Otra passkey", "credential": auth_solo.registro("desafio-invalido")},
        ),
    ):
        respuesta = cliente.request(metodo, ruta, json=cuerpo, headers=cabecera(token_rest_migrada))
        revisar(
            respuesta.status_code == 403,
            f"A1: una sesión solo-contraseña de una cuenta con passkey recibe 403 en {ruta}",
        )
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": PASSKEY_EMAIL})
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"email": PASSKEY_EMAIL, "credential": auth_solo.afirmacion(des.json()["desafio"])},
    )
    revisar(
        r.status_code == 201 and r.json().get("requiere_configurar_segundo_factor") is False,
        "A1: la misma cuenta con su passkey entra normal",
    )
    token_pk_login = r.json()["token"]
    sesiones_pk = cliente.get("/api/v1/cuenta/sesiones", headers=cabecera(token_pk_login)).json().get("sesiones", [])
    revisar(
        any(s["actual"] for s in sesiones_pk) and len(sesiones_pk) >= 2,
        "M2: la cuenta lista sus sesiones activas y marca la actual",
    )
    r = cliente.delete("/api/v1/cuenta/sesiones", headers=cabecera(token_pk_login))
    revisar(r.status_code == 200 and r.json().get("cerradas", 0) >= 2, "M2: cerrar todas las sesiones revoca las activas")
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_pk_login)).status_code == 401,
        "M2: la sesión actual también queda cerrada al cerrar todas",
    )
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": PASSKEY_EMAIL})
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"email": PASSKEY_EMAIL, "credential": auth_solo.afirmacion(des.json()["desafio"])},
    )
    revisar(r.status_code == 201 and r.json().get("token"), "A1/M2: la cuenta con passkey puede abrir otra sesión con su passkey")
    token_pk_para_reset = r.json()["token"]

    print("3. Dispositivo de confianza antes de instalar servicios")
    r = cliente.post("/api/v1/cuenta/dispositivos", json={"nombre": "Teléfono de Ana", "plataforma": "Android"}, headers=cabecera(token_ana))
    revisar(r.status_code == 201 and "auditoria" in r.json()["enlaces"], "se genera enlace de vinculación para la PWA del servicio actual")
    enlace = r.json()["enlaces"]["auditoria"]
    revisar(enlace.startswith("http://localhost:8080/aprobaciones/?vincular="), "el enlace apunta a /aprobaciones/ con código de un solo uso")
    codigo = codigo_de_enlace(enlace)
    info = cliente.get(f"/api/v1/cuenta/vinculaciones/{codigo}")
    revisar(info.status_code == 200 and info.json()["cuenta"]["email"] == CUENTA_EMAIL and info.json()["servicio"] == "auditoria", "la PWA muestra la cuenta y el dispositivo a vincular")
    revisar(cliente.post("/api/v1/cuenta/vinculaciones/no-existe/passkey/desafio").status_code == 400, "código de vinculación inventado se rechaza")
    des = cliente.post(f"/api/v1/cuenta/vinculaciones/{codigo}/passkey/desafio")
    revisar(des.status_code == 200 and des.json()["publicKey"]["rp"]["name"] == "Auditoría CFDI", "se emite desafío WebAuthn para vincular el teléfono")
    auth_telefono = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    r = cliente.post(
        f"/api/v1/cuenta/vinculaciones/{codigo}/confirmar",
        json={"credential": auth_telefono.registro(des.json()["desafio"]), "nombre": "Teléfono de Ana"},
    )
    revisar(r.status_code == 201 and r.json()["token"] and r.json()["dispositivo_id"], "al confirmar, el teléfono queda vinculado y con sesión base iniciada")
    token_vinculo = r.json()["token"]
    dispositivo_ana = r.json()["dispositivo_id"]
    revisar(cliente.post(f"/api/v1/cuenta/vinculaciones/{codigo}/passkey/desafio").status_code == 400, "el enlace de vinculación no se puede reutilizar")
    yo = cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_ana)).json()
    revisar(len(yo["dispositivos"]) == 1 and yo["dispositivos"][0]["confiable"] is True and yo["dispositivos"][0]["servicios"]["auditoria"]["vinculado"] is True, "el teléfono aparece como dispositivo de confianza vinculado en Auditoría")
    revisar(any(p["dispositivo_id"] for p in yo["passkeys"]), "la passkey del teléfono queda asociada al dispositivo")
    passkey_telefono = next(p for p in yo["passkeys"] if p["dispositivo_id"] == dispositivo_ana)
    with identidad.conexion() as con:
        sesion_vinculo = con.execute(
            "SELECT dispositivo_id::text AS dispositivo_id, credencial_id::text AS credencial_id "
            "FROM cuentas_sesiones WHERE token_hash = %s",
            (S.huella_token(token_vinculo),),
        ).fetchone()
    revisar(
        sesion_vinculo["dispositivo_id"] == dispositivo_ana and sesion_vinculo["credencial_id"] == passkey_telefono["id"],
        "M2: la sesión entregada al vincular el teléfono queda ligada al dispositivo y a su passkey",
    )
    with identidad.conexion() as con:
        ana_id_disp = str(con.execute("SELECT id FROM cuentas WHERE email = %s", (CUENTA_EMAIL,)).fetchone()["id"])
        sesion_sin_vinculo_disp = identidad.crear_sesion_cuenta(con, ana_id_disp, segundo_factor=True)
    token_sin_vinculo_disp = sesion_sin_vinculo_disp["token"]
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_sin_vinculo_disp)).status_code == 200,
        "M2: la sesión sin vínculo funciona antes de revocar el dispositivo",
    )
    revisar(cliente.delete(f"/api/v1/cuenta/dispositivos/{dispositivo_ana}", headers=cabecera(token_ana)).status_code == 200, "Ana revoca el dispositivo de su teléfono")
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_vinculo)).status_code == 401,
        "M2: revocar el dispositivo cierra también la sesión entregada al vincular el teléfono",
    )
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_sin_vinculo_disp)).status_code == 401,
        "M2: revocar el dispositivo cierra también las sesiones sin vínculo",
    )
    token_ana = reingresar_cuenta(CUENTA_EMAIL, S.codigo_totp(secreto_ana))

    print("4. Rol Dev: solo dev/admin instala servicios")
    tok_soporte, _ = login_tecnico(TEC_SOPORTE, "soporte")
    tok_dev, _ = login_tecnico(TEC_DEV, "dev")
    tok_admin, _ = login_tecnico(TEC_ADMIN, "admin")
    revisar(cliente.get("/api/v1/soporte/yo", headers=cabecera(tok_dev)).json()["tecnico"]["rol"] == "dev", "/soporte/yo informa el rol del técnico")
    revisar(
        cliente.post(f"/api/v1/soporte/cuentas/{passkey_cuenta_id}/segundo-factor/restablecer").status_code == 401,
        "A1/Soporte: restablecer el segundo factor exige sesión de técnico",
    )
    r_uuid = cliente.post("/api/v1/soporte/cuentas/no-es-uuid/segundo-factor/restablecer", headers=cabecera(tok_soporte))
    revisar(r_uuid.status_code == 404, "Soporte: restablecer el segundo factor con id que no es UUID da 404 y no 500")
    urn_falso = f"urn:uuid:{UUID_FALSO}"
    revisar(
        cliente.post(f"/api/v1/soporte/cuentas/{urn_falso}/segundo-factor/restablecer", headers=cabecera(tok_soporte)).status_code == 404
        and cliente.get(f"/api/v1/soporte/cuentas/{urn_falso}", headers=cabecera(tok_soporte)).status_code == 404
        and cliente.patch(f"/api/v1/soporte/cuentas/{urn_falso}", json={"nombre": "X"}, headers=cabecera(tok_soporte)).status_code == 404
        and cliente.delete(f"/api/v1/soporte/cuentas/{urn_falso}", headers=cabecera(tok_admin)).status_code == 404
        and cliente.post(f"/api/v1/soporte/cuentas/{urn_falso}/password", json={"password": PWD2}, headers=cabecera(tok_soporte)).status_code == 404,
        "Soporte: un UUID con prefijo urn:uuid: da 404 en todas las rutas y no 500",
    )
    espacios = f"%20{passkey_cuenta_id}%20"
    revisar(
        cliente.get(f"/api/v1/soporte/cuentas/{espacios}", headers=cabecera(tok_soporte)).status_code == 404
        and cliente.patch(f"/api/v1/soporte/cuentas/{espacios}", json={"nombre": "X"}, headers=cabecera(tok_soporte)).status_code == 404
        and cliente.post(f"/api/v1/soporte/cuentas/{espacios}/password", json={"password": PWD2}, headers=cabecera(tok_soporte)).status_code == 404
        and cliente.post(f"/api/v1/soporte/cuentas/{espacios}/segundo-factor/restablecer", headers=cabecera(tok_soporte)).status_code == 404
        and cliente.post(f"/api/v1/soporte/cuentas/{espacios}/dispositivos", json={"nombre": "Teléfono"}, headers=cabecera(tok_soporte)).status_code == 404
        and cliente.delete(f"/api/v1/soporte/cuentas/{espacios}", headers=cabecera(tok_admin)).status_code == 404,
        "Soporte: un UUID con espacios alrededor da 404 en todas las rutas y no 500",
    )
    revisar(
        cliente.post(f"/api/v1/soporte/cuentas/{UUID_FALSO}/dispositivos", json={"nombre": "Teléfono"}, headers=cabecera(tok_soporte)).status_code == 404,
        "Soporte: generar enlaces de vinculación para una cuenta inexistente da 404 y no 500",
    )
    r = cliente.post(
        f"/api/v1/soporte/cuentas/{passkey_cuenta_id}/segundo-factor/restablecer",
        headers=cabecera(tok_soporte),
    )
    revisar(
        r.status_code == 200 and r.json().get("passkeys_revocadas") == 1,
        "A1/Soporte: restablecer el segundo factor revoca la passkey y las sesiones de la cuenta",
    )
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_pk_para_reset)).status_code == 401,
        "A1/Soporte: las sesiones abiertas de la cuenta quedan revocadas",
    )
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": PASSKEY_EMAIL, "password": PWD})
    revisar(
        r.status_code == 201 and r.json().get("requiere_configurar_segundo_factor") is True,
        "A1/Soporte: tras el restablecimiento, la contraseña vuelve a dar sesión de alta",
    )
    revisar(
        cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": PASSKEY_EMAIL}).status_code == 401,
        "A1/Soporte: la passkey revocada ya no permite entrar",
    )
    r = cliente.post("/api/v1/soporte/cuentas", json={"email": "Luis.Base@Prueba.mx", "nombre": "Luis Base", "password": PWD}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 201 and r.json()["cuenta"]["email"] == OTRA_EMAIL, "Soporte crea la cuenta base sin empresa")
    luis_id = r.json()["cuenta"]["id"]
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios", json={"servicio": "auditoria"}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 403 and "Dev" in r.json().get("detail", ""), "un técnico con rol Soporte no puede instalar servicios")
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios", json={"servicio": "auditoria"}, headers=cabecera(tok_dev))
    revisar(r.status_code == 201 and any(s["servicio"] == "auditoria" and s["estado"] == "instalado" for s in r.json()["detalle"]["servicios"]), "un técnico con rol Dev instala Auditoría para la cuenta")
    revisar(r.json()["detalle"]["checklist"]["pasos"]["autenticacion"]["ok"] is False, "el checklist marca pendiente la autenticación de la cuenta")
    revisar(r.json()["detalle"]["checklist"]["pasos"]["autenticacion"]["detalle"] == "Falta activar MFA o registrar una passkey", "sin factores, el checklist explica que falta activar MFA o registrar una passkey")
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios", json={"servicio": "contabilidad"}, headers=cabecera(tok_admin))
    revisar(r.status_code == 201 and len(r.json()["detalle"]["servicios"]) == 2, "admin instala también Contabilidad para la misma cuenta")
    otro = next(s for s in r.json()["detalle"]["servicios"] if s["servicio"] == "contabilidad")
    revisar(otro["es_actual"] is False and otro["panel_url"].endswith(":8081/soporte/"), "el servicio de otro panel indica su URL para continuar ahí")
    revisar(cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios", json={"servicio": "inventado"}, headers=cabecera(tok_dev)).status_code == 400, "servicio desconocido da 400")

    print("5. Empresa, membresía, e.firma y activación de operación")
    r = cliente.post(
        "/api/v1/soporte/empresas",
        json={"nombre": "Empresa Identidad Alfa", "rfc": RFC, "cuenta_id": luis_id, "rol": "administrador"},
        headers=cabecera(tok_soporte),
    )
    revisar(r.status_code == 201 and r.json()["membresia"]["cuenta_id"] == luis_id and r.json()["usuario"]["cuenta_id"] == luis_id, "se crea la empresa y se vincula la cuenta base con rol")
    usuarios = cliente.get(f"/api/v1/soporte/empresas/{RFC}/usuarios", headers=cabecera(tok_soporte)).json()["usuarios"]
    revisar(len(usuarios) == 1 and usuarios[0]["email"] == OTRA_EMAIL and usuarios[0]["cuenta_id"] == luis_id, "el usuario local de la empresa queda ligado a la cuenta base")
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria/activar", headers=cabecera(tok_soporte))
    revisar(r.status_code == 409 and "Falta completar" in r.json().get("detail", ""), "no se activa la operación con el setup incompleto")
    # Autenticación de Luis: MFA en su cuenta base
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": OTRA_EMAIL, "password": PWD})
    revisar(r.status_code == 201, "Luis inicia sesión en su cuenta base")
    revisar(
        r.json().get("requiere_configurar_segundo_factor") is True,
        "la respuesta de login de Luis indica que la sesión es solo de alta del segundo factor",
    )
    token_luis = r.json()["token"]
    r_restringida = cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_luis))
    revisar(r_restringida.status_code == 403 and "MFA" in r_restringida.json().get("detail", ""), "una cuenta base sin segundo factor solo obtiene una sesión para configurar MFA o passkey")
    revisar(cliente.post("/api/v1/cuenta/acceso", json={"empresa": RFC}, headers=cabecera(token_luis)).status_code == 403, "la sesión de alta no puede canjearse por una sesión de empresa")
    auth_luis = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    reg = cliente.post("/api/v1/cuenta/yo/passkeys/registro", headers=cabecera(token_luis))
    r = cliente.post(
        "/api/v1/cuenta/yo/passkeys/registro/confirmar",
        json={"nombre": "Equipo de Luis", "credential": auth_luis.registro(reg.json()["desafio"])},
        headers=cabecera(token_luis),
    )
    revisar(r.status_code == 201, "Luis registra una passkey antes de activar MFA")
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["cuenta"]["mfa_activo"] is False and detalle["cuenta"]["credenciales"] == 1, "el detalle de Soporte refleja MFA inactivo y una credencial")
    revisar(detalle["checklist"]["pasos"]["autenticacion"]["ok"] is True and detalle["checklist"]["pasos"]["autenticacion"]["detalle"] == "Passkey registrada; MFA sin activar", "con passkey y sin MFA el checklist distingue «Passkey registrada; MFA sin activar»")
    secreto_luis = activar_mfa_cuenta(token_luis)
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["cuenta"]["mfa_activo"] is True and detalle["checklist"]["pasos"]["autenticacion"]["detalle"] == "MFA activo", "al activar MFA, el detalle de Soporte lo refleja de inmediato")
    cliente.post("/api/v1/cuenta/sesiones", json={"email": OTRA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_luis)})

    # El teléfono de Luis se vincula a los dos servicios
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/dispositivos", json={"nombre": "Teléfono de Luis"}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 201 and set(r.json()["enlaces"]) == {"auditoria", "contabilidad"}, "Soporte genera enlaces para los dos servicios instalados")
    cod_aud = codigo_de_enlace(r.json()["enlaces"]["auditoria"])
    cod_con = codigo_de_enlace(r.json()["enlaces"]["contabilidad"])
    telefono_luis = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    des = cliente.post(f"/api/v1/cuenta/vinculaciones/{cod_aud}/passkey/desafio")
    r = cliente.post(f"/api/v1/cuenta/vinculaciones/{cod_aud}/confirmar", json={"credential": telefono_luis.registro(des.json()["desafio"])})
    revisar(r.status_code == 201, "el teléfono se vincula primero en Auditoría")
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["dispositivos"][0]["confiable"] is False and detalle["checklist"]["pasos"]["dispositivo_confiable"]["ok"] is True, "con un solo servicio cubierto el checklist local avanza, pero el dispositivo aún no es confiable para ambos")
    # Segundo servicio (Contabilidad) se simula con el mismo código y su origen de WebAuthn
    telefono_luis_con = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8081")
    with identidad.conexion() as ic:
        info = identidad.info_vinculacion(ic, cod_con, "contabilidad")
        des2 = identidad.desafio_vinculacion(ic, cod_con, "contabilidad")
        identidad.confirmar_vinculacion(ic, cod_con, "contabilidad", telefono_luis_con.registro(des2["desafio"]), "Teléfono de Luis")
    revisar(info["servicio"] == "contabilidad", "el enlace de Contabilidad se valida en su propio servicio")
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["dispositivos"][0]["confiable"] is True and detalle["dispositivos"][0]["servicios"]["contabilidad"]["vinculado"] is True, "el mismo teléfono queda como dispositivo de confianza en los dos servicios")

    # e.firma (para la prueba, un secreto 'fiel' directo en la bóveda de la empresa)
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
        con.execute("SET ROLE rol_app")
        tid = con.execute("SELECT tenant_por_rfc(%s) AS id", (RFC,)).fetchone()["id"]
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tid),))
        con.execute(
            """
            INSERT INTO secretos_boveda (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata)
            VALUES (%s, 'fiel', 'e.firma prueba', %s, 10, 'cifrado-de-prueba', '{}'::jsonb)
            ON CONFLICT (tenant_id, tipo) DO NOTHING
            """,
            (str(tid), "0" * 64),
        )
        con.commit()
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["checklist"]["listo"] is True and detalle["checklist"]["pasos"]["datos_fiscales"]["ok"] is True, "el checklist queda completo con e.firma en la bóveda")
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria/activar", headers=cabecera(tok_soporte))
    revisar(r.status_code == 200 and r.json()["detalle"]["operativo"] is True, "Soporte activa la operación de Auditoría")
    revisar(cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios/contabilidad/activar", headers=cabecera(tok_soporte)).status_code == 400, "Contabilidad se activa desde su propio panel, no desde Auditoría")

    print("5b. Vincular una empresa existente a otra cuenta")
    r = cliente.post("/api/v1/soporte/cuentas", json={"email": VINCULAR_EMAIL, "nombre": "Vínculo Base", "password": PWD}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 201, "Soporte crea una cuenta para vincular una empresa existente")
    vincular_id = r.json()["cuenta"]["id"]
    r = cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/empresas", json={"rfc": RFC, "rol": "fiscalista"}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 409 and "instalar" in r.json().get("detail", "").lower(), "no se vincula una empresa si la cuenta aún no tiene el servicio instalado")
    cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/servicios", json={"servicio": "auditoria"}, headers=cabecera(tok_dev))
    revisar(cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/empresas", json={"rfc": "AAA010101AA1", "rol": "fiscalista"}, headers=cabecera(tok_soporte)).status_code == 404, "vincular un RFC inexistente da 404")
    revisar(cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/empresas", json={"rfc": RFC, "rol": "inventado"}, headers=cabecera(tok_soporte)).status_code == 400, "vincular con rol inválido da 400")
    r = cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/empresas", json={"rfc": RFC, "rol": "fiscalista"}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 200 and r.json()["empresa"]["rfc"] == RFC and r.json()["membresia"]["rol"] == "fiscalista", "la empresa existente se vincula a la cuenta con el rol elegido")
    pasos = r.json()["detalle"]["checklist"]["pasos"]
    revisar(pasos["empresa_vinculada"]["ok"] is True and pasos["datos_fiscales"]["ok"] is True, "al vincular la empresa existente se conserva su e.firma en la bóveda")
    usuarios = cliente.get(f"/api/v1/soporte/empresas/{RFC}/usuarios", headers=cabecera(tok_soporte)).json()["usuarios"]
    revisar(any(u["email"] == VINCULAR_EMAIL and u["cuenta_id"] == vincular_id and u["activo"] and u["rol"] == "fiscalista" for u in usuarios), "se crea el usuario local de la empresa ligado a la nueva cuenta")
    r = cliente.post(f"/api/v1/soporte/cuentas/{vincular_id}/empresas", json={"rfc": RFC, "rol": "auditor"}, headers=cabecera(tok_soporte))
    revisar(r.status_code == 200 and r.json()["membresia"]["rol"] == "auditor", "volver a vincular la misma empresa actualiza el rol sin duplicar")

    print("5c. Eliminar una cuenta base sin borrar sus empresas")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{vincular_id}", headers=cabecera(tok_soporte)).status_code == 403, "un técnico sin rol Admin no puede eliminar cuentas base")
    r = cliente.delete(f"/api/v1/soporte/cuentas/{vincular_id}", headers=cabecera(tok_admin))
    revisar(r.status_code == 200 and r.json()["cuenta"]["email"] == VINCULAR_EMAIL, "un Admin elimina la cuenta base y responde qué cuenta borró")
    cuentas = cliente.get("/api/v1/soporte/cuentas", headers=cabecera(tok_admin)).json()["cuentas"]
    revisar(all(c["id"] != vincular_id for c in cuentas), "la cuenta eliminada desaparece de la lista de Soporte")
    revisar(cliente.get(f"/api/v1/soporte/cuentas/{vincular_id}", headers=cabecera(tok_admin)).status_code == 404, "el detalle de la cuenta eliminada ya no existe")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{vincular_id}", headers=cabecera(tok_admin)).status_code == 404, "eliminar dos veces la misma cuenta da 404")
    empresas = cliente.get("/api/v1/soporte/empresas", headers=cabecera(tok_admin)).json()["empresas"]
    revisar(any(e["rfc"] == RFC for e in empresas), "la empresa y su bóveda sobreviven a la eliminación de la cuenta")
    usuarios = cliente.get(f"/api/v1/soporte/empresas/{RFC}/usuarios", headers=cabecera(tok_admin)).json()["usuarios"]
    revisar(any(u["email"] == VINCULAR_EMAIL and u["activo"] is False for u in usuarios), "el usuario local ligado a la cuenta eliminada queda inactivo")

    print("6. Operación: canje de sesión base por sesión de empresa")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": OTRA_EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_luis)})
    token_luis = r.json()["token"]
    accesos = cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_luis)).json()["accesos"]
    revisar(len(accesos) == 1 and accesos[0]["empresa"]["rfc"] == RFC and accesos[0]["rol"] == "administrador", "la cuenta ve su empresa habilitada en el servicio activo")
    r = cliente.post("/api/v1/cuenta/acceso", json={"empresa": RFC}, headers=cabecera(token_luis))
    revisar(r.status_code == 201 and r.json()["empresa"]["rfc"] == RFC and r.json()["usuario"]["email"] == OTRA_EMAIL, "la sesión base se canjea por una sesión de empresa")
    tok_empresa = r.json()["token"]
    yo_emp = cliente.get("/api/v1/yo", headers=cabecera(tok_empresa)).json()
    revisar(yo_emp["usuario"]["email"] == OTRA_EMAIL and yo_emp["usuario"]["mfa_activo"] is True, "/api/v1/yo refleja al usuario y el MFA de la cuenta base")
    revisar(cliente.post("/api/v1/cuenta/acceso", json={"empresa": "AAA010101AA1"}, headers=cabecera(token_luis)).status_code == 403, "no se puede canjear acceso a una empresa ajena")
    revisar(cliente.post("/api/v1/sesiones", json={"empresa": RFC, "email": OTRA_EMAIL, "password": PWD}).status_code == 401, "las cuentas base no pueden saltarse el MFA por el login viejo de empresa")
    revisar(cliente.post("/api/v1/soporte/cuentas", json={"email": "otra.cuenta@prueba.mx", "nombre": "Otra", "password": PWD}, headers=cabecera(tok_soporte)).status_code == 201, "Soporte puede crear más cuentas base")
    with identidad.conexion() as ic:
        ic.execute("DELETE FROM cuentas WHERE email = %s", ("otra.cuenta@prueba.mx",))

    print("7. PWA de aprobaciones con credenciales de la cuenta base")
    r = cliente.post(f"/api/v1/soporte/empresas/{RFC}/agentes", json={"nombre": "Agente Base"}, headers=cabecera(tok_soporte))
    clave_agente = r.json()["clave"]
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/total", "datos": {"motivo": "Solicitud de prueba para aprobar con la cuenta base."}},
        headers=cabecera(clave_agente),
    )
    sol_totp = r.json()["solicitud"]["id"]
    pend = cliente.get("/api/v1/aprobaciones/pendientes", headers=cabecera(tok_empresa))
    revisar(pend.status_code == 200 and [s["id"] for s in pend.json()["solicitudes_agente"]] == [sol_totp], "la PWA lista la solicitud con la sesión de empresa canjeada")
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_totp}/aprobar", json={"codigo": S.codigo_totp(secreto_luis)}, headers=cabecera(tok_empresa))
    revisar(r.status_code == 200 and r.json()["metodo"] == "totp", "el administrador aprueba con el TOTP de su cuenta base")
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/iva_trasladado", "datos": {"motivo": "Segunda solicitud para probar la biometría del teléfono vinculado."}},
        headers=cabecera(clave_agente),
    )
    sol_pk = r.json()["solicitud"]["id"]
    des = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/passkey/desafio", headers=cabecera(tok_empresa))
    revisar(des.status_code == 200 and des.json()["publicKey"]["rpId"] == "localhost", "se emite desafío para aprobar con la passkey del teléfono")
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/aprobar", json={"passkey": telefono_luis.afirmacion(des.json()["desafio"])}, headers=cabecera(tok_empresa))
    revisar(r.status_code == 200 and r.json()["metodo"] == "passkey", "el administrador aprueba con la biometría del dispositivo de confianza")
    revisar(cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_pk}/aprobar", json={"passkey": telefono_luis.afirmacion(des.json()["desafio"])}, headers=cabecera(tok_empresa)).status_code == 409, "la solicitud aprobada no se aprueba dos veces")
    r = cliente.post(
        "/api/v1/agente/solicitudes",
        json={"accion": "verdad:descartar", "recurso": f"{UUID_FALSO}/subtotal", "datos": {"motivo": "Tercera solicitud: la passkey de otro dominio no debe servir aquí."}},
        headers=cabecera(clave_agente),
    )
    sol_mal = r.json()["solicitud"]["id"]
    des = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_mal}/passkey/desafio", headers=cabecera(tok_empresa)).json()
    r = cliente.post(f"/api/v1/aprobaciones/solicitudes/{sol_mal}/aprobar", json={"passkey": telefono_luis_con.afirmacion(des["desafio"])}, headers=cabecera(tok_empresa))
    revisar(r.status_code == 400, "una passkey de otro servicio no aprueba en este")

    print("8. Revocación del dispositivo, pausa y desvinculación")
    des = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": OTRA_EMAIL})
    r = cliente.post(
        "/api/v1/cuenta/sesiones/passkey",
        json={"email": OTRA_EMAIL, "credential": telefono_luis.afirmacion(des.json()["desafio"]), "recordar": True},
    )
    revisar(r.status_code == 201 and r.json().get("persistente") is True, "M2: Luis abre una sesión persistente con la passkey de su teléfono")
    token_luis_disp = r.json()["token"]
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_luis_disp)).status_code == 200,
        "M2: la sesión ligada al dispositivo funciona antes de revocarlo",
    )
    disp_id = detalle["dispositivos"][0]["id"]
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{luis_id}/dispositivos/{disp_id}", headers=cabecera(tok_soporte)).status_code == 200, "Soporte revoca el dispositivo de confianza")
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_luis_disp)).status_code == 401,
        "M2: revocar el dispositivo cierra la sesión abierta en él",
    )
    token_luis = reingresar_cuenta(OTRA_EMAIL, S.codigo_totp(secreto_luis))
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{luis_id}", headers=cabecera(tok_soporte)).json()
    revisar(detalle["dispositivos"] == [] and detalle["checklist"]["pasos"]["dispositivo_confiable"]["ok"] is False, "sin dispositivo el checklist vuelve a quedar incompleto")
    r = cliente.post(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria/pausar", headers=cabecera(tok_soporte))
    revisar(r.status_code == 200 and r.json()["detalle"]["operativo"] is False, "Soporte pausa la operación")
    revisar(cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_luis)).json()["accesos"] == [], "con la operación pausada la cuenta ya no ve acceso")
    revisar(cliente.post("/api/v1/cuenta/acceso", json={"empresa": RFC}, headers=cabecera(token_luis)).status_code == 403, "con la operación pausada no se puede canjear la sesión")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria", headers=cabecera(tok_dev)).status_code == 409, "quitar servicio con membresía activa da 409")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria", headers=cabecera(tok_soporte)).status_code == 403, "un técnico sin rol Dev tampoco puede quitar servicios")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{luis_id}/membresias/auditoria/{RFC}", headers=cabecera(tok_soporte)).status_code == 200, "Soporte desvincula la empresa de la cuenta")
    revisar(cliente.get(f"/api/v1/yo", headers=cabecera(tok_empresa)).status_code == 401, "al desvincular, el usuario local queda inactivo y su sesión se revoca")
    revisar(cliente.delete(f"/api/v1/soporte/cuentas/{luis_id}/servicios/auditoria", headers=cabecera(tok_dev)).status_code == 200, "ya sin empresas, el rol Dev puede quitar el servicio")

    print("9. Archivos estáticos y cierre")
    r = cliente.get("/cuenta/")
    revisar(r.status_code == 200 and "Mi cuenta" in r.text, "/cuenta/ sirve la página de la cuenta base")
    r = cliente.get("/aprobaciones/")
    csp = r.headers.get("content-security-policy", "")
    revisar(
        r.status_code == 200 and "default-src 'self'" in csp and "script-src 'self'" in csp
        and "frame-ancestors 'none'" in csp,
        "M3: /aprobaciones/ envía una CSP estricta",
    )
    revisar(
        r.headers.get("x-content-type-options") == "nosniff" and r.headers.get("x-frame-options") == "DENY",
        "M3: /aprobaciones/ envía X-Content-Type-Options y X-Frame-Options",
    )
    app_js = cliente.get("/aprobaciones/app.js").text
    revisar(
        "localStorage.setItem(CLAVE_CUENTA" not in app_js
        and 'localStorage.setItem("aprobaciones_cuenta_token"' not in app_js
        and 'localStorage.setItem("aprobaciones_token"' not in app_js,
        "M3: app.js de la PWA no guarda tokens en localStorage",
    )
    r = cliente.get("/cuenta/")
    csp_cuenta = r.headers.get("content-security-policy", "")
    revisar(
        r.status_code == 200 and csp_cuenta == csp
        and r.headers.get("x-content-type-options") == "nosniff"
        and r.headers.get("x-frame-options") == "DENY",
        "M3: /cuenta/ envía la misma CSP y cabeceras estrictas que /aprobaciones/",
    )
    app_cuenta = cliente.get("/cuenta/app.js").text
    revisar(
        "localStorage.setItem" not in app_cuenta and "Authorization" not in app_cuenta
        and 'localStorage.getItem("cuenta_token")' not in app_cuenta
        and "credentials: \"same-origin\"" in app_cuenta,
        "M3: /cuenta/app.js usa la cookie HttpOnly y no guarda tokens en localStorage",
    )
    r = cliente.get("/soporte/app.js")
    revisar(r.status_code == 200 and 'cache: opciones.cache || "no-store"' in r.text and 'accion === "actualizar"' in r.text, "/soporte/ consulta sin caché y ofrece Actualizar datos")
    revisar('id="form-vincular-empresa"' in r.text and 'Vincular empresa existente' in r.text, "/soporte/ permite vincular una empresa ya creada a la cuenta")
    revisar('accion === "cuenta-eliminar"' in r.text and 'Eliminar cuenta' in r.text, "/soporte/ permite a un Admin eliminar una cuenta base")
    revisar(cliente.get("/salud").json()["version"] == VERSION, f"/salud reporta la versión {VERSION}")
    revisar(cliente.delete("/api/v1/cuenta/sesiones/actual", headers=cabecera(token_ana)).status_code == 200, "la cuenta base cierra su sesión")
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_ana)).status_code == 401, "la sesión base cerrada ya no sirve")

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
