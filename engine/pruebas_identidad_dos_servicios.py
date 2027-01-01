"""Prueba de los dos servicios con la identidad base compartida.

Levanta el servicio de Contabilidad (base local en el puerto 5434) apuntando a
la misma base `identidad` del servicio de Auditoría (5433) y comprueba que una
cuenta base, su MFA y su teléfono de confianza sirven para los dos servicios:

1. la cuenta se registra y configura en Auditoría; un Dev instala ambos
   servicios y el mismo teléfono cubre las dos PWAs;
2. la empresa de Contabilidad se crea y activa desde su propio panel con el
   mismo token de técnico (la identidad es compartida);
3. la cuenta entra por la API de Contabilidad con su correo, contraseña y TOTP,
   ve su empresa y canjea la sesión base por una sesión de empresa;
4. las rutas /cuenta/, /soporte/ y /aprobaciones/ responden en Contabilidad.

Requiere PostgreSQL local (5433 y 5434). Correr desde la raíz::

    python engine/pruebas_identidad_dos_servicios.py
"""

from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _password() -> str:
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                return linea.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ.get("POSTGRES_PASSWORD", "")


PW = _password()
DSN_AUD = os.environ.get("DATABASE_URL") or f"postgresql://auditoria:{PW}@127.0.0.1:5433/auditoria"
DSN_CON = os.environ.get("AUDITORIA_E2E_DSN_CONTABILIDAD") or f"postgresql://auditoria:{PW}@127.0.0.1:5434/contabilidad"
if ":5433/" not in DSN_AUD and "127.0.0.1" not in DSN_AUD:
    print("Esta prueba necesita las bases locales de los puertos 5433 y 5434.")
    raise SystemExit(2)

os.environ["DATABASE_URL"] = DSN_AUD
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
from api import aplicacion  # noqa: E402
from autenticador_prueba import AutenticadorFalso  # noqa: E402

RFC_CON = "IDS260101CC3"
RFC_AUD = "IDS260101AA1"
CUENTA = "dos.servicios@prueba.mx"
TEC = "dev.dos.servicios@prueba.mx"
PWD = "Clave-Dos-Servicios-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http(metodo: str, url: str, cuerpo: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    cabeceras = {"Content-Type": "application/json"} if cuerpo is not None else {}
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=datos, method=metodo, headers=cabeceras)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return error.code, {}


def _esperar(url: str, segundos: float = 25.0) -> bool:
    limite = time.time() + segundos
    while time.time() < limite:
        try:
            codigo, datos = _http("GET", url + "/salud")
            if codigo == 200 and datos.get("servicio") == "contabilidad":
                return True
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    return False


def _sembrar_fiel(dsn: str, tenant_id: str) -> None:
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        con.execute(
            """
            INSERT INTO secretos_boveda (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata)
            VALUES (%s, 'fiel', 'e.firma dos servicios', %s, 10, 'cifrado-de-prueba', '{}'::jsonb)
            ON CONFLICT (tenant_id, tipo) DO NOTHING
            """,
            (tenant_id, "0" * 64),
        )


def limpiar() -> None:
    identidad.asegurar()
    with identidad.conexion() as ic:
        ic.execute("DELETE FROM cuentas WHERE email = %s", (CUENTA,))
        ic.execute("DELETE FROM tecnicos WHERE email = %s", (TEC,))
    for dsn in (DSN_AUD, DSN_CON):
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_CON, RFC_AUD))


def main() -> int:
    try:
        with psycopg.connect(DSN_CON, connect_timeout=4):
            pass
    except psycopg.OperationalError as error:
        print(f"No se pudo conectar a la base local de Contabilidad (5434): {error}")
        return 2
    with psycopg.connect(DSN_CON, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_CON, RFC_AUD))
    limpiar()

    print("1. Cuenta base y teléfono vinculados en los dos servicios")
    r = cliente.post("/api/v1/cuenta/registro", json={"email": CUENTA, "nombre": "Dos Servicios", "password": PWD})
    revisar(r.status_code == 201, "la cuenta base se registra desde Auditoría")
    token = r.json()["token"]
    cid = r.json()["cuenta"]["id"]
    ini = cliente.post("/api/v1/cuenta/mfa/iniciar", headers=cabecera(token)).json()
    secreto = ini["secreto"]
    cliente.post("/api/v1/cuenta/mfa/activar", json={"codigo": S.codigo_totp(secreto)}, headers=cabecera(token))

    datos_dev = api_cli.crear_tecnico(TEC, "Dev Dos Servicios", PWD, rol="dev")
    r = cliente.post("/api/v1/soporte/sesiones", json={"email": TEC, "password": PWD, "codigo": S.codigo_totp(datos_dev["secreto"])})
    tok_dev = r.json()["token"]
    revisar(cliente.post(f"/api/v1/soporte/cuentas/{cid}/servicios", json={"servicio": "auditoria"}, headers=cabecera(tok_dev)).status_code == 201, "el Dev instala Auditoría para la cuenta")
    r = cliente.post(f"/api/v1/soporte/cuentas/{cid}/servicios", json={"servicio": "contabilidad"}, headers=cabecera(tok_dev))
    revisar(r.status_code == 201 and len(r.json()["detalle"]["servicios"]) == 2, "el mismo Dev instala Contabilidad para la cuenta")

    r = cliente.post(f"/api/v1/soporte/cuentas/{cid}/dispositivos", json={"nombre": "Teléfono compartido"}, headers=cabecera(tok_dev))
    enlaces = r.json()["enlaces"]
    revisar(set(enlaces) == {"auditoria", "contabilidad"}, "se generan los dos enlaces de vinculación para el mismo teléfono")
    cod_a = urllib.parse.parse_qs(urllib.parse.urlparse(enlaces["auditoria"]).query)["vincular"][0]
    cod_c = urllib.parse.parse_qs(urllib.parse.urlparse(enlaces["contabilidad"]).query)["vincular"][0]
    auth_a = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8080")
    auth_c = AutenticadorFalso(rp_id="localhost", origen="http://localhost:8081")
    with identidad.conexion() as ic:
        d = identidad.desafio_vinculacion(ic, cod_a, "auditoria")
        identidad.confirmar_vinculacion(ic, cod_a, "auditoria", auth_a.registro(d["desafio"]), "Teléfono compartido")
        d = identidad.desafio_vinculacion(ic, cod_c, "contabilidad")
        identidad.confirmar_vinculacion(ic, cod_c, "contabilidad", auth_c.registro(d["desafio"]), "Teléfono compartido")
    detalle = cliente.get(f"/api/v1/soporte/cuentas/{cid}", headers=cabecera(tok_dev)).json()
    revisar(detalle["dispositivos"][0]["confiable"] is True, "el mismo teléfono queda confiable para Auditoría y Contabilidad")

    print("1b. Login con segundo factor y empresa en Auditoría")
    r = cliente.post(
        "/api/v1/soporte/empresas",
        json={"nombre": "Empresa Dos Servicios Auditoría", "rfc": RFC_AUD, "cuenta_id": cid, "rol": "administrador"},
        headers=cabecera(tok_dev),
    )
    revisar(r.status_code == 201 and r.json()["empresa"]["rfc"] == RFC_AUD, "el Dev crea la empresa de Auditoría ligada a la cuenta base")
    _sembrar_fiel(DSN_AUD, r.json()["empresa"]["id"])
    r = cliente.post(f"/api/v1/soporte/cuentas/{cid}/servicios/auditoria/activar", headers=cabecera(tok_dev))
    revisar(r.status_code == 200 and r.json()["detalle"]["operativo"] is True, "Auditoría activa su operación con la misma cuenta base")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": CUENTA, "password": PWD, "codigo": S.codigo_totp(secreto)})
    revisar(
        r.status_code == 201 and r.json().get("token") and r.json().get("requiere_configurar_segundo_factor") is False,
        "la cuenta base inicia sesión en Auditoría con correo, contraseña y TOTP",
    )
    tok_base_aud = r.json()["token"]
    r = cliente.post("/api/v1/cuenta/acceso", json={"empresa": RFC_AUD}, headers=cabecera(tok_base_aud))
    revisar(
        r.status_code == 201 and r.json().get("token") and r.json()["empresa"]["rfc"] == RFC_AUD and r.json()["servicio"] == "auditoria",
        "la sesión base con TOTP se canjea por una sesión de empresa de Auditoría",
    )
    tok_aud_emp = r.json()["token"]
    revisar(
        cliente.get("/api/v1/yo", headers=cabecera(tok_aud_emp)).status_code == 200
        and cliente.get("/api/v1/puente/estado", headers=cabecera(tok_aud_emp)).status_code == 200,
        "la sesión de empresa de Auditoría opera y consulta el estado del puente",
    )

    print("2. Servicio de Contabilidad con la identidad compartida")
    puerto = _puerto_libre()
    url = f"http://127.0.0.1:{puerto}"
    entorno = {
        **os.environ,
        "DATABASE_URL": DSN_CON,
        "AUDITORIA_IDENTIDAD_URL": identidad.url_identidad(),
        "AUDITORIA_SERVICIO": "contabilidad",
        "AUDITORIA_WEBAUTHN_RP_ID": "localhost",
        "AUDITORIA_WEBAUTHN_ORIGENES": "http://localhost:5173,http://localhost:8000,http://localhost:8080,http://localhost:8081",
        "AUDITORIA_URL_AUDITORIA": "http://localhost:8080",
        "AUDITORIA_URL_CONTABILIDAD": "http://localhost:8081",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    servidor = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api:aplicacion", "--host", "127.0.0.1", "--port", str(puerto), "--log-level", "warning"],
        cwd=str(RAIZ / "engine"), env=entorno, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        revisar(_esperar(url), "el servicio de Contabilidad levanta con la identidad compartida")
        codigo, datos = _http("GET", url + "/api/v1/soporte/yo", token=tok_dev)
        revisar(codigo == 200 and datos["tecnico"]["rol"] == "dev", "el técnico Dev de Auditoría entra al panel de Contabilidad con el mismo token")
        r = cliente.post(f"/api/v1/soporte/cuentas/{cid}/servicios/contabilidad/activar", headers=cabecera(tok_dev))
        revisar(r.status_code == 400, "Contabilidad no se activa desde el panel de Auditoría")

        codigo, datos = _http(
            "POST", url + "/api/v1/soporte/empresas",
            {"nombre": "Empresa Dos Servicios Contable", "rfc": RFC_CON, "cuenta_id": cid, "rol": "administrador"},
            token=tok_dev,
        )
        revisar(codigo == 201 and datos["empresa"]["rfc"] == RFC_CON, "la empresa de Contabilidad se crea vinculada a la misma cuenta base")
        _sembrar_fiel(DSN_CON, datos["empresa"]["id"])
        codigo, datos = _http("POST", url + f"/api/v1/soporte/cuentas/{cid}/servicios/contabilidad/activar", token=tok_dev)
        revisar(codigo == 200 and datos["detalle"]["operativo"] is True, "el checklist de Contabilidad queda completo y se activa su operación")

        print("3. La cuenta base opera en Contabilidad")
        codigo, datos = _http("POST", url + "/api/v1/cuenta/sesiones", {"email": CUENTA, "password": PWD, "codigo": S.codigo_totp(secreto)})
        revisar(codigo == 201 and datos.get("token"), "la cuenta base inicia sesión en Contabilidad con su correo, contraseña y TOTP")
        tok_base = datos["token"]
        codigo, datos = _http("GET", url + "/api/v1/cuenta/accesos", token=tok_base)
        accesos = datos.get("accesos", [])
        revisar(codigo == 200 and len(accesos) == 1 and accesos[0]["empresa"]["rfc"] == RFC_CON, "la cuenta ve su empresa de Contabilidad habilitada")
        codigo, datos = _http("POST", url + "/api/v1/cuenta/acceso", {"empresa": RFC_CON}, token=tok_base)
        revisar(codigo == 201 and datos["empresa"]["rfc"] == RFC_CON and datos["servicio"] == "contabilidad", "la sesión base se canjea por una sesión de empresa de Contabilidad")
        tok_emp = datos["token"]
        codigo, datos = _http("GET", url + "/api/v1/yo", token=tok_emp)
        revisar(codigo == 200 and datos["usuario"]["email"] == CUENTA and datos["usuario"]["mfa_activo"] is True and datos["empresa"]["rfc"] == RFC_CON, "la sesión de Contabilidad responde con la empresa y el MFA de la cuenta base")
        codigo, datos = _http("GET", url + "/api/v1/aprobaciones/pendientes", token=tok_emp)
        revisar(codigo == 200 and datos == {"solicitudes_agente": [], "autorizaciones": []}, "la PWA de Contabilidad lista aprobaciones con la sesión canjeada")

        print("3b. Seguridad + Contabilidad: sesión revocada corta cierre, banco, IVA y puente")
        codigo_iva, _ = _http("GET", url + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_emp)
        codigo_banco, _ = _http("GET", url + "/api/v1/contabilidad/banco/conciliacion?anio=2026&mes=11", token=tok_emp)
        codigo_cierre, _ = _http("POST", url + "/api/v1/contabilidad/periodos/2026/11/cerrar", {}, token=tok_emp)
        codigo_puente, _ = _http("GET", url + "/api/v1/puente/estado", token=tok_emp)
        revisar(
            codigo_iva not in (401, 403) and codigo_banco not in (401, 403)
            and codigo_cierre not in (401, 403) and codigo_puente == 200,
            "con la sesión vigente, IVA, banco, cierre y puente no rechazan por autenticación",
        )
        codigo, datos = _http("DELETE", url + "/api/v1/sesiones/actual", token=tok_emp)
        revisar(codigo == 200, "la sesión de empresa de Contabilidad se revoca")
        revocadas = (
            _http("GET", url + "/api/v1/yo", token=tok_emp)[0],
            _http("GET", url + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_emp)[0],
            _http("GET", url + "/api/v1/contabilidad/banco/conciliacion?anio=2026&mes=11", token=tok_emp)[0],
            _http("POST", url + "/api/v1/contabilidad/periodos/2026/11/cerrar", {}, token=tok_emp)[0],
            _http("GET", url + "/api/v1/puente/estado", token=tok_emp)[0],
            _http("POST", url + "/api/v1/puente/claves", {"etiqueta": "revocada"}, token=tok_emp)[0],
        )
        revisar(
            revocadas == (401, 401, 401, 401, 401, 401),
            "la sesión revocada corta /yo, cierre, banco, IVA y el puente de Contabilidad",
        )
        codigo, datos = _http("POST", url + "/api/v1/cuenta/sesiones", {"email": CUENTA, "password": PWD, "codigo": S.codigo_totp(secreto)})
        revisar(codigo == 201 and datos.get("token") and datos.get("requiere_configurar_segundo_factor") is False, "la cuenta vuelve a iniciar sesión en Contabilidad con TOTP tras revocar")
        codigo, datos = _http("POST", url + "/api/v1/cuenta/acceso", {"empresa": RFC_CON}, token=datos["token"])
        revisar(codigo == 201 and datos.get("token") and datos["servicio"] == "contabilidad", "la sesión nueva se canjea por una sesión de empresa nueva")
        tok_emp_nueva = datos["token"]
        codigo_estado, datos_estado = _http("GET", url + "/api/v1/puente/estado", token=tok_emp_nueva)
        codigo_clave, datos_clave = _http("POST", url + "/api/v1/puente/claves", {"etiqueta": "sesión nueva"}, token=tok_emp_nueva)
        codigo_revocar_clave, _ = _http("DELETE", url + f"/api/v1/puente/claves/{datos_clave.get('id', '')}", token=tok_emp_nueva) if codigo_clave == 201 else (0, {})
        codigo_iva_nueva, _ = _http("GET", url + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_emp_nueva)
        revisar(
            codigo_estado == 200 and datos_estado.get("servicio") == "contabilidad"
            and codigo_clave == 201 and bool(datos_clave.get("token")) and codigo_revocar_clave == 200
            and codigo_iva_nueva not in (401, 403),
            "con la sesión nueva el puente emite y revoca una clave y IVA vuelve a aceptar la autenticación",
        )

        print("4. Archivos estáticos en Contabilidad")
        for ruta, texto in (("/cuenta/", "Mi cuenta"), ("/soporte/", "Soporte técnico"), ("/aprobaciones/", "manifest.webmanifest")):
            with urllib.request.urlopen(url + ruta, timeout=10) as respuesta:
                contenido = respuesta.read().decode("utf-8")
                revisar(respuesta.status == 200 and texto in contenido, f"{ruta} responde en Contabilidad")
    finally:
        servidor.terminate()
        try:
            servidor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            servidor.kill()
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
