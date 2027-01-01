"""Pruebas de la sesión recordada del escritorio protegida solo con passkey.

Correr desde la raíz con PostgreSQL local:

    python engine/pruebas_recordar_escritorio.py

Cubre:
1. crear el equipo recordado desde una cuenta base (sin empresa ni RFC);
2. registrar la passkey de esta PC con un ticket de un solo uso;
3. entrar con la passkey de esta PC;
4. entrar pidiendo la passkey a un móvil de confianza (QR de la PWA);
5. revocación al olvidar el equipo y al cambiar la contraseña;
6. rechazo de credenciales que no corresponden al método o al servicio.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.parse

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de sesión recordada.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ.setdefault("AUDITORIA_WEBAUTHN_RP_ID", "localhost")
os.environ.setdefault(
    "AUDITORIA_WEBAUTHN_ORIGENES",
    "http://localhost:5173,http://localhost:8000,http://localhost:8080,http://localhost:8081,http://127.0.0.1:8080",
)
os.environ["AUDITORIA_URL_AUDITORIA"] = "http://localhost:8080"
os.environ["AUDITORIA_URL_CONTABILIDAD"] = "http://localhost:8081"

from fastapi.testclient import TestClient  # noqa: E402

import avisos_pwa  # noqa: E402
import identidad  # noqa: E402
import seguridad as S  # noqa: E402
from api import VERSION, aplicacion  # noqa: E402
from autenticador_prueba import AutenticadorFalso  # noqa: E402
from webauthn import b64url  # noqa: E402

EMAIL = "recordar.escritorio@prueba.mx"
EMAIL_OTRA = "recordar.ajena@prueba.mx"
PWD = "Clave-Recordar-2026"
PWD2 = "Clave-Recordar-Nueva-2026"
BASE = "http://localhost:8080"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def limpiar() -> None:
    avisos_pwa.limpiar()
    identidad.asegurar()
    with identidad.conexion() as con:
        con.execute("DELETE FROM cuentas WHERE email IN (%s, %s)", (EMAIL, EMAIL_OTRA))


def crear_recordado(token_cuenta: str, nombre_equipo: str = "PC de prueba") -> dict:
    r = cliente.post(
        "/api/v1/cuenta/escritorio/recordar",
        json={"nombre_equipo": nombre_equipo, "plataforma": "Windows"},
        headers=cabecera(token_cuenta),
    )
    assert r.status_code == 201, r.text
    return r.json()


def main() -> int:
    limpiar()
    print("1. Crear el equipo recordado desde una cuenta base sin empresa")
    r = cliente.post("/api/v1/cuenta/registro", json={"email": EMAIL, "nombre": "Ana Recordada", "password": PWD})
    revisar(r.status_code == 201 and r.json()["cuenta"]["email"] == EMAIL, "se crea la cuenta base sin RFC ni empresa")
    token_cuenta = r.json()["token"]
    revisar(
        cliente.post("/api/v1/cuenta/escritorio/recordar", json={"nombre_equipo": "X"}, headers=cabecera(token_cuenta)).status_code == 403,
        "una sesión recién registrada solo con contraseña no puede crear equipos recordados hasta tener segundo factor",
    )
    r_sin_movil = cliente.post(
        "/api/v1/cuenta/escritorio/autorizar-movil",
        json={"nombre_equipo": "PC de prueba", "base_url": BASE},
        headers=cabecera(token_cuenta),
    )
    revisar(
        r_sin_movil.status_code == 400 and "móvil de confianza" in r_sin_movil.json().get("detail", ""),
        "sin móvil de confianza la autorización móvil del login se rechaza con indicación clara",
    )
    inicio_mfa = cliente.post("/api/v1/cuenta/mfa/iniciar", headers=cabecera(token_cuenta))
    revisar(inicio_mfa.status_code == 200, "la sesión de alta permite iniciar MFA")
    secreto_cuenta = inicio_mfa.json()["secreto"]
    r_act = cliente.post("/api/v1/cuenta/mfa/activar", json={"codigo": S.codigo_totp(secreto_cuenta)}, headers=cabecera(token_cuenta))
    revisar(r_act.status_code == 200, "al activar MFA la misma sesión se promueve a completa")
    rec = crear_recordado(token_cuenta)
    token_rec = rec["token"]
    recordado_id = rec["id"]
    revisar(
        rec["servicio"] == "auditoria" and rec["nombre_equipo"] == "PC de prueba"
        and rec["cuenta"]["email"] == EMAIL and rec["tiene_pc"] is False and rec["tiene_movil"] is False,
        "el equipo recordado identifica cuenta, servicio y nombre del equipo, aún sin passkeys",
    )
    revisar(
        TestClient(aplicacion).post("/api/v1/cuenta/escritorio/recordar", json={"nombre_equipo": "X"}).status_code == 401,
        "crear el equipo recordado exige la sesión de la cuenta base",
    )

    print("2. Estado del recuerdo y bloqueos sin passkey")
    estado = cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": token_rec})
    revisar(
        estado.status_code == 200 and estado.json()["recordado"]["id"] == recordado_id
        and estado.json()["tiene_pc"] is False and estado.json()["tiene_movil"] is False,
        "el estado del recuerdo responde sin abrir sesión",
    )
    revisar(cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": "inventado"}).status_code == 401, "token recordado inventado da 401")
    revisar(
        cliente.post("/api/v1/cuenta/escritorio/recordar/acceso", json={"token": token_rec, "metodo": "pc"}).status_code == 400,
        "no se puede entrar con passkey de esta PC si no hay una registrada",
    )
    revisar(
        cliente.post("/api/v1/cuenta/escritorio/recordar/acceso", json={"token": token_rec, "metodo": "movil"}).status_code == 400,
        "no se puede pedir la passkey al móvil si no hay un dispositivo de confianza",
    )
    revisar(
        cliente.post("/api/v1/cuenta/escritorio/recordar/acceso", json={"token": token_rec, "metodo": "otro"}).status_code == 400,
        "un método de acceso desconocido da 400",
    )
    revisar(cliente.get("/api/v1/cuenta/escritorio/solicitudes/no-existe").status_code == 400, "una solicitud inventada da 400")
    r = cliente.get("/recordar/")
    revisar(r.status_code == 200 and "Passkey del escritorio" in r.text, "/recordar/ sirve la ventana de passkey del escritorio")
    r = cliente.get("/aprobaciones/app.js")
    revisar(
        r.status_code == 200 and "abrirAccesoEscritorio" in r.text and "aprobar-acceso-escritorio" in r.text
        and "aprobar-movil-realtime" in r.text and "EventSource" in r.text and "/api/v1/cuenta/eventos/pase" in r.text
        and "vistaSolicitudesMoviles" in r.text,
        "la PWA incluye la aprobación del acceso al escritorio con passkey y los avisos en tiempo real",
    )
    r = cliente.get("/aprobaciones/sw.js")
    revisar(
        r.status_code == 200 and "aprobaciones-v8" in r.text and "notificationclick" in r.text,
        "el service worker de la PWA sube a aprobaciones-v8 y atiende el toque de la notificación",
    )

    print("3. Registrar la passkey de esta PC con un ticket de un solo uso")
    for mala in (
        "https://atacante.example",
        "https://auditoria-cfdi.onrender.com@atacante.example",
        "http://192.168.1.5:8080",
        "http://localhost:8080/ruta",
    ):
        r_mala = cliente.post(
            "/api/v1/cuenta/escritorio/recordar/registro",
            json={"recordado_id": recordado_id, "base_url": mala},
            headers=cabecera(token_cuenta),
        )
        revisar(r_mala.status_code == 400, f"el registro de passkey rechaza una base_url ajena ({mala})")
    r = cliente.post(
        "/api/v1/cuenta/escritorio/recordar/registro",
        json={"recordado_id": recordado_id, "base_url": BASE},
        headers=cabecera(token_cuenta),
    )
    revisar(
        r.status_code == 201 and r.json()["url_registro"].startswith(BASE + "/recordar/?registro=")
        and r.json()["codigo"] and r.json()["secreto"],
        "se emite el enlace de un solo uso para crear la passkey de esta PC",
    )
    codigo_reg = r.json()["codigo"]
    secreto_reg = r.json()["secreto"]
    info = cliente.get(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_reg}")
    revisar(
        info.status_code == 200 and info.json()["tipo"] == "registro"
        and info.json()["cuenta"]["email"] == EMAIL and info.json()["nombre_equipo"] == "PC de prueba",
        "la ventana de passkey muestra la cuenta, el equipo y el tipo de solicitud",
    )
    des = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_reg}/passkey/desafio")
    revisar(
        des.status_code == 200 and des.json()["tipo"] == "registro"
        and des.json()["publicKey"]["rp"]["id"] == "localhost"
        and des.json()["publicKey"]["rp"]["name"] == "Auditoría CFDI",
        "se emiten opciones WebAuthn de registro para la passkey del equipo",
    )
    auth_pc = AutenticadorFalso(rp_id="localhost", origen=BASE)
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo_reg}/passkey",
        json={"credential": auth_pc.registro(des.json()["desafio"])},
    )
    revisar(r.status_code == 200 and r.json()["tipo"] == "registro", "la passkey de esta PC queda registrada y ligada al equipo recordado")
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo_reg}/resultado",
        json={"secreto": secreto_reg},
    )
    revisar(r.status_code == 200 and r.json()["estado"] == "aprobado", "el escritorio detecta que la passkey de esta PC quedó lista")
    revisar(
        cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_reg}/passkey/desafio").status_code == 400,
        "el ticket de registro no se puede reutilizar",
    )
    estado = cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": token_rec}).json()
    revisar(estado["tiene_pc"] is True and estado["passkeys_pc"] == 1, "el estado del recuerdo ya muestra la passkey de esta PC")
    with identidad.conexion() as ic:
        fila = ic.execute(
            "SELECT recordado_id, dispositivo_id FROM cuentas_credenciales "
            "WHERE cuenta_id = (SELECT id FROM cuentas WHERE email = %s) AND revocado_en IS NULL",
            (EMAIL,),
        ).fetchone()
    revisar(
        fila is not None and str(fila["recordado_id"]) == recordado_id and fila["dispositivo_id"] is None,
        "la credencial de la PC queda asociada al equipo recordado, no a un móvil",
    )

    print("4. Entrar con la passkey de esta PC")
    r_ajena = cliente.post(
        "/api/v1/cuenta/escritorio/recordar/acceso",
        json={"token": token_rec, "metodo": "pc", "base_url": "https://atacante.example"},
    )
    revisar(r_ajena.status_code == 400, "el acceso recordado no arma enlaces hacia un dominio ajeno")
    r = cliente.post(
        "/api/v1/cuenta/escritorio/recordar/acceso",
        json={"token": token_rec, "metodo": "pc", "base_url": BASE},
    )
    revisar(
        r.status_code == 201 and r.json()["metodo"] == "pc"
        and r.json()["url_pc"].startswith(BASE + "/recordar/?solicitud=")
        and r.json()["qr_svg"] is None,
        "se crea la solicitud de acceso para la passkey de esta PC",
    )
    solicitud = r.json()
    codigo = solicitud["codigo"]
    info = cliente.get(f"/api/v1/cuenta/escritorio/solicitudes/{codigo}")
    revisar(info.status_code == 200 and info.json()["tipo"] == "acceso" and info.json()["metodo"] == "pc", "la solicitud de acceso muestra cuenta, equipo y método")
    des = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/passkey/desafio")
    revisar(
        des.status_code == 200 and des.json()["tipo"] == "acceso"
        and len(des.json()["publicKey"]["allowCredentials"]) == 1,
        "el desafío de acceso permite la passkey de esta PC",
    )
    auth_otro = AutenticadorFalso(rp_id="localhost", origen=BASE)
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/passkey",
        json={"credential": auth_otro.afirmacion(des.json()["desafio"])},
    )
    revisar(r.status_code == 400, "una passkey ajena no entra con la solicitud de esta PC")
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/passkey",
        json={"credential": auth_pc.afirmacion(des.json()["desafio"])},
    )
    revisar(r.status_code == 200 and r.json()["tipo"] == "acceso" and r.json()["metodo"] == "pc", "la passkey de esta PC confirma la solicitud")
    revisar(
        cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/resultado", json={"secreto": "otro"}).status_code == 404,
        "el resultado exige el secreto del escritorio",
    )
    r = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/resultado", json={"secreto": solicitud["secreto"]})
    revisar(
        r.status_code == 200 and r.json()["estado"] == "aprobado" and r.json()["token"]
        and r.json()["cuenta"]["email"] == EMAIL,
        "el escritorio recibe una sesión de cuenta nueva tras la passkey",
    )
    token_sesion = r.json()["token"]
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_sesion)).status_code == 200, "la sesión entregada sirve para la cuenta base")
    revisar(
        cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo}/resultado", json={"secreto": solicitud["secreto"]}).status_code == 409,
        "el resultado de la solicitud se entrega una sola vez",
    )
    with identidad.conexion() as ic:
        try:
            identidad.estado_recordado(ic, token_rec, "contabilidad")
            rechazo_servicio = False
        except identidad.ErrorIdentidad as error:
            rechazo_servicio = error.status == 409
    revisar(rechazo_servicio, "un equipo recordado de Auditoría no sirve en Contabilidad")

    print("5. Entrar pidiendo la passkey al móvil de confianza")
    r = cliente.post("/api/v1/cuenta/dispositivos", json={"nombre": "Teléfono de prueba", "plataforma": "Android"}, headers=cabecera(token_cuenta))
    revisar(r.status_code == 201 and "auditoria" in r.json()["enlaces"], "se genera el enlace para vincular el móvil")
    codigo_vinculo = urllib.parse.parse_qs(urllib.parse.urlparse(r.json()["enlaces"]["auditoria"]).query)["vincular"][0]
    des_v = cliente.post(f"/api/v1/cuenta/vinculaciones/{codigo_vinculo}/passkey/desafio")
    auth_movil = AutenticadorFalso(rp_id="localhost", origen=BASE)
    r = cliente.post(
        f"/api/v1/cuenta/vinculaciones/{codigo_vinculo}/confirmar",
        json={"credential": auth_movil.registro(des_v.json()["desafio"]), "nombre": "Teléfono de prueba"},
    )
    revisar(r.status_code == 201 and r.json()["dispositivo_id"], "el móvil queda vinculado con su passkey de dispositivo de confianza")
    estado = cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": token_rec}).json()
    revisar(estado["tiene_movil"] is True and estado["moviles"] == ["Teléfono de prueba"], "el estado del recuerdo detecta el móvil de confianza")
    r = cliente.post(
        "/api/v1/cuenta/escritorio/recordar/acceso",
        json={"token": token_rec, "metodo": "movil", "base_url": BASE},
    )
    revisar(
        r.status_code == 201 and r.json()["metodo"] == "movil"
        and r.json()["url_movil"].startswith(BASE + "/aprobaciones/?escritorio=")
        and str(r.json()["qr_svg"]).startswith("<svg"),
        "se genera el enlace y el código QR para pedir la passkey al móvil",
    )
    solicitud_m = r.json()
    codigo_m = solicitud_m["codigo"]
    info = cliente.get(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_m}")
    revisar(info.status_code == 200 and info.json()["metodo"] == "movil" and info.json()["tipo"] == "acceso", "la PWA muestra la cuenta y el equipo que piden acceso")
    des_m = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_m}/passkey/desafio")
    revisar(
        des_m.status_code == 200 and len(des_m.json()["publicKey"]["allowCredentials"]) == 1
        and des_m.json()["publicKey"]["allowCredentials"][0]["id"] == b64url(auth_movil.credential_id),
        "el desafío móvil emite opciones para la passkey del dispositivo de confianza",
    )
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo_m}/passkey",
        json={"credential": auth_pc.afirmacion(des_m.json()["desafio"])},
    )
    revisar(r.status_code == 400, "la passkey de la PC no sirve como passkey del móvil de confianza")
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{codigo_m}/passkey",
        json={"credential": auth_movil.afirmacion(des_m.json()["desafio"])},
    )
    revisar(r.status_code == 200 and r.json()["metodo"] == "movil", "el móvil de confianza aprueba el acceso con su passkey")
    r = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{codigo_m}/resultado", json={"secreto": solicitud_m["secreto"]})
    revisar(
        r.status_code == 200 and r.json()["estado"] == "aprobado" and r.json()["token"],
        "el escritorio recibe la sesión cuando el móvil aprueba",
    )
    token_movil = r.json()["token"]
    revisar(cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_movil)).status_code == 200, "la sesión aprobada por el móvil también sirve para la cuenta")
    with identidad.conexion() as con:
        sesion_movil = con.execute(
            "SELECT dispositivo_id, credencial_id FROM cuentas_sesiones WHERE token_hash = %s",
            (S.huella_token(token_movil),),
        ).fetchone()
    revisar(
        sesion_movil["dispositivo_id"] is not None and sesion_movil["credencial_id"] is not None,
        "M2: la sesión del escritorio aprobada por el móvil queda ligada a su dispositivo y passkey",
    )

    print("5a. Tras reinicio de MFA con móvil vinculado, la contraseña sola no abre sesión")
    # Simula el reinicio de MFA de Soporte: la cuenta queda sin TOTP y con su móvil de confianza.
    with identidad.conexion() as con:
        con.execute(
            "UPDATE cuentas SET mfa_activo = false, mfa_secreto = NULL, mfa_ultimo_paso = NULL WHERE email = %s",
            (EMAIL,),
        )
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": EMAIL, "password": PWD})
    revisar(
        r.status_code == 401 and "token" not in r.json(),
        "A1: tras el reinicio de MFA, con passkey de móvil vigente la contraseña sola no da sesión",
    )
    # La sesión de alta ya no autoriza el móvil: el login con el móvil se pide
    # desde la entrada pública (se prueba en 5c). Se crea una sesión de alta
    # directa solo para comprobar que no sirve para operar ni para los avisos.
    with identidad.conexion() as con:
        cuenta_id = str(con.execute("SELECT id FROM cuentas WHERE email = %s", (EMAIL,)).fetchone()["id"])
        sesion_alta = identidad.crear_sesion_cuenta(con, cuenta_id, segundo_factor=False)
    token_alta = sesion_alta["token"]
    revisar(
        cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_alta)).status_code == 403,
        "la sesión de alta con un segundo factor vigente no sirve para operar",
    )
    r = cliente.post(
        "/api/v1/cuenta/escritorio/autorizar-movil",
        json={"nombre_equipo": "PC login móvil", "plataforma": "Windows", "base_url": BASE},
        headers=cabecera(token_alta),
    )
    revisar(
        r.status_code == 403,
        "con una passkey vigente la sesión de alta no autoriza el login con el móvil: se usa la entrada pública por passkey",
    )
    # Restaura el MFA original para el resto de la prueba.
    with identidad.conexion() as con:
        con.execute(
            "UPDATE cuentas SET mfa_activo = true, mfa_secreto = %s, mfa_ultimo_paso = NULL WHERE email = %s",
            (identidad.cifrar_secreto(secreto_cuenta), EMAIL),
        )

    print("5b. En produccion solo se acepta la URL publica del servicio")
    entorno_previo = os.environ.get("AUDITORIA_ENTORNO")
    url_previa = os.environ.get("AUDITORIA_URL_AUDITORIA")
    os.environ["AUDITORIA_ENTORNO"] = "produccion"
    os.environ["AUDITORIA_URL_AUDITORIA"] = "https://auditoria-cfdi.onrender.com"
    try:
        r_prod = cliente.post(
            "/api/v1/cuenta/escritorio/recordar/acceso",
            json={"token": token_rec, "metodo": "pc", "base_url": "https://auditoria-cfdi.onrender.com"},
        )
        revisar(
            r_prod.status_code == 201
            and r_prod.json()["url_pc"].startswith("https://auditoria-cfdi.onrender.com/recordar/?solicitud="),
            "produccion acepta la URL publica configurada",
        )
        for mala in ("https://atacante.example", "http://localhost:8080", "https://localhost:8080", "http://auditoria-cfdi.onrender.com"):
            r_m = cliente.post(
                "/api/v1/cuenta/escritorio/recordar/acceso",
                json={"token": token_rec, "metodo": "pc", "base_url": mala},
            )
            revisar(r_m.status_code == 400, f"produccion rechaza base_url no permitida ({mala})")
        r_sin = cliente.post("/api/v1/cuenta/escritorio/recordar/acceso", json={"token": token_rec, "metodo": "pc"})
        revisar(
            r_sin.status_code == 201
            and r_sin.json()["url_pc"].startswith("https://auditoria-cfdi.onrender.com/recordar/?solicitud="),
            "sin base_url en produccion se usa la URL publica del servicio",
        )
    finally:
        if entorno_previo is None:
            os.environ.pop("AUDITORIA_ENTORNO", None)
        else:
            os.environ["AUDITORIA_ENTORNO"] = entorno_previo
        if url_previa is None:
            os.environ.pop("AUDITORIA_URL_AUDITORIA", None)
        else:
            os.environ["AUDITORIA_URL_AUDITORIA"] = url_previa

    print("5c. Pedir la passkey del móvil desde el login, sin sesión previa")

    def solicitud_publica(email: str, **extra) -> object:
        cuerpo = {
            "email": email, "nombre_equipo": "PC login sin sesión", "plataforma": "Windows", "base_url": BASE,
        }
        cuerpo.update(extra)
        return cliente.post("/api/v1/cuenta/escritorio/solicitud-movil", json=cuerpo)

    r = solicitud_publica("no.existe@prueba.mx")
    revisar(
        r.status_code == 400 and "móvil de confianza" in r.json().get("detail", ""),
        "un correo sin cuenta recibe la misma indicación genérica que una cuenta sin móvil",
    )
    r = solicitud_publica(EMAIL_OTRA)
    revisar(
        r.status_code == 400 and "móvil de confianza" in r.json().get("detail", ""),
        "una cuenta sin móvil de confianza no puede pedir la passkey al móvil",
    )
    revisar(solicitud_publica("").status_code == 400, "sin correo no se pide la passkey al móvil")
    r = solicitud_publica(EMAIL, base_url="https://atacante.example")
    revisar(r.status_code == 400, "la solicitud pública no arma enlaces hacia un dominio ajeno")
    r = solicitud_publica(EMAIL.upper())
    revisar(
        r.status_code == 201 and r.json()["metodo"] == "movil"
        and r.json()["url_movil"].startswith(BASE + "/aprobaciones/?escritorio=")
        and str(r.json()["qr_svg"]).startswith("<svg")
        and bool(r.json().get("recordado", {}).get("token"))
        and r.json()["cuenta"]["nombre"] == "" and r.json()["cuenta"]["email"] == EMAIL,
        "el login sin sesión obtiene enlace, QR y sesión recordada escribiendo solo el correo",
    )
    sol_publica = r.json()
    info = cliente.get(f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}")
    revisar(
        info.status_code == 200 and info.json()["metodo"] == "movil" and info.json()["tipo"] == "acceso"
        and info.json()["nombre_equipo"] == "PC login sin sesión",
        "la PWA muestra el equipo que pide acceso desde el login",
    )

    print("5c-avisos. La PWA recibe la solicitud en tiempo real, sin escanear el QR")
    with identidad.conexion() as con:
        cuenta_id = str(con.execute("SELECT id FROM cuentas WHERE email = %s", (EMAIL,)).fetchone()["id"])
    revisar(
        TestClient(aplicacion).get("/api/v1/cuenta/eventos/pendientes").status_code == 401
        and cliente.get("/api/v1/cuenta/eventos/pendientes", headers=cabecera(token_alta)).status_code == 403,
        "la lista de avisos exige una sesión de cuenta completa",
    )
    revisar(
        cliente.post("/api/v1/cuenta/eventos/pase", headers=cabecera(token_alta)).status_code == 403,
        "la sesión de alta no obtiene pase para el canal de eventos",
    )
    r_pend = cliente.get("/api/v1/cuenta/eventos/pendientes", headers=cabecera(token_cuenta))
    pendientes = r_pend.json().get("solicitudes", []) if r_pend.status_code == 200 else []
    evento_pend = next((s for s in pendientes if s.get("codigo") == sol_publica["codigo"]), None)
    revisar(
        evento_pend is not None and evento_pend.get("nombre_equipo") == "PC login sin sesión"
        and evento_pend.get("origen") == "login" and evento_pend.get("servicio") == "auditoria"
        and evento_pend.get("metodo") == "movil" and evento_pend.get("expira_en")
        and evento_pend.get("cuenta", {}).get("email") == EMAIL,
        "la PWA lista la solicitud abierta con equipo, origen, servicio y cuenta",
    )
    revisar(
        all("secreto" not in s and "recordado" not in s and "codigo_hash" not in s for s in pendientes),
        "el aviso para la PWA no expone el secreto ni la sesión recordada del escritorio",
    )
    revisar(
        avisos_pwa.pendientes("00000000-0000-0000-0000-000000000000", "auditoria") == []
        and avisos_pwa.pendientes(cuenta_id, "contabilidad") == [],
        "los avisos están aislados por cuenta y por servicio",
    )
    r_pase = cliente.post("/api/v1/cuenta/eventos/pase", headers=cabecera(token_cuenta))
    revisar(
        r_pase.status_code == 200 and bool(r_pase.json().get("pase")) and r_pase.json().get("segundos") == 600,
        "la cuenta obtiene un pase temporal para el canal SSE",
    )
    revisar(
        cliente.get("/api/v1/cuenta/eventos", params={"pase": "inventado"}).status_code == 401,
        "un pase inventado no abre el canal de eventos",
    )

    latido_previo = avisos_pwa.LATIDO_SEGUNDOS
    avisos_pwa.LATIDO_SEGUNDOS = 0.2
    try:
        with cliente.stream("GET", "/api/v1/cuenta/eventos", params={"pase": r_pase.json()["pase"]}) as flujo:
            revisar(
                flujo.status_code == 200 and flujo.headers.get("content-type", "").startswith("text/event-stream"),
                "el canal SSE responde text/event-stream",
            )
            lineas = flujo.iter_lines()
            primeras = [next(lineas) for _ in range(4)]
            revisar(
                primeras[0] == "retry: 5000" and primeras[2] == "event: pendientes",
                "el canal SSE saluda con el reintento y la lista de pendientes",
            )
            datos_iniciales = json.loads(primeras[3][len("data: "):])
            revisar(
                any(s.get("codigo") == sol_publica["codigo"] for s in datos_iniciales.get("solicitudes", [])),
                "el saludo del canal SSE incluye la solicitud ya abierta",
            )
            r_aviso = solicitud_publica(EMAIL, nombre_equipo="PC aviso SSE")
            revisar(r_aviso.status_code == 201, "mientras la PWA escucha, el escritorio pide otra passkey al móvil")
            cabecera_evento = ""
            datos_evento = {}
            for _ in range(14):
                linea = next(lineas)
                if linea.startswith("event: "):
                    cabecera_evento = linea[len("event: "):]
                elif linea.startswith("data: ") and cabecera_evento:
                    datos_evento = json.loads(linea[len("data: "):])
                    break
            revisar(
                cabecera_evento == "solicitud" and datos_evento.get("codigo") == r_aviso.json()["codigo"]
                and datos_evento.get("nombre_equipo") == "PC aviso SSE"
                and datos_evento.get("servicio") == "auditoria" and datos_evento.get("origen") == "login"
                and datos_evento.get("expira_en") and "secreto" not in datos_evento,
                "el canal SSE entrega la nueva solicitud en tiempo real con su código para la passkey",
            )
            r_pend_aviso = cliente.get("/api/v1/cuenta/eventos/pendientes", headers=cabecera(token_cuenta)).json()["solicitudes"]
            revisar(
                any(s.get("codigo") == r_aviso.json()["codigo"] for s in r_pend_aviso),
                "la nueva solicitud también aparece en la lista de pendientes",
            )
            avisos_pwa.resolver_solicitud(r_aviso.json()["codigo"], cuenta_id=cuenta_id, servicio="auditoria")
            cabecera_resuelta = ""
            datos_resuelta = {}
            for _ in range(14):
                linea = next(lineas)
                if linea.startswith("event: "):
                    cabecera_resuelta = linea[len("event: "):]
                elif linea.startswith("data: ") and cabecera_resuelta:
                    datos_resuelta = json.loads(linea[len("data: "):])
                    break
            revisar(
                cabecera_resuelta == "resuelta" and datos_resuelta.get("codigo") == r_aviso.json()["codigo"],
                "cuando la solicitud se resuelve el canal SSE avisa a las PWAs",
            )
    finally:
        avisos_pwa.LATIDO_SEGUNDOS = latido_previo
    avisos_pwa.publicar_solicitud(
        cuenta_id, "auditoria", codigo="vencida", solicitud_id="vencida", nombre_equipo="PC vieja",
        expira_en="2020-01-01T00:00:00+00:00",
    )
    revisar(
        all(s.get("codigo") != "vencida" for s in avisos_pwa.pendientes(cuenta_id, "auditoria")),
        "una solicitud vencida no se ofrece a la PWA",
    )
    des_pub = cliente.post(f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}/passkey/desafio")
    revisar(
        des_pub.status_code == 200 and len(des_pub.json()["publicKey"]["allowCredentials"]) == 1,
        "el desafío usa la passkey del móvil de confianza",
    )
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}/passkey",
        json={"credential": auth_pc.afirmacion(des_pub.json()["desafio"])},
    )
    revisar(r.status_code == 400, "una passkey de la PC no autoriza el login pedido al móvil")
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}/passkey",
        json={"credential": auth_movil.afirmacion(des_pub.json()["desafio"])},
    )
    revisar(r.status_code == 200, "el móvil de confianza aprueba el login pedido solo con el correo")
    pendientes_tras = cliente.get("/api/v1/cuenta/eventos/pendientes", headers=cabecera(token_cuenta)).json()["solicitudes"]
    revisar(
        all(s.get("codigo") != sol_publica["codigo"] for s in pendientes_tras),
        "al aprobar con la passkey la solicitud desaparece de la lista de pendientes de la PWA",
    )
    revisar(
        cliente.post(
            f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}/resultado", json={"secreto": "otro"}
        ).status_code == 404,
        "el resultado sigue exigiendo el secreto del escritorio",
    )
    r = cliente.post(
        f"/api/v1/cuenta/escritorio/solicitudes/{sol_publica['codigo']}/resultado",
        json={"secreto": sol_publica["secreto"]},
    )
    revisar(
        r.status_code == 200 and r.json()["estado"] == "aprobado" and r.json()["token"],
        "el escritorio recibe la sesión completa tras aprobar desde el móvil",
    )
    token_publico = r.json()["token"]
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_publico)).status_code == 200
        and cliente.get("/api/v1/cuenta/accesos", headers=cabecera(token_publico)).status_code == 200,
        "la sesión aprobada desde el login es completa",
    )
    estado = cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": sol_publica["recordado"]["token"]})
    revisar(
        estado.status_code == 200 and estado.json()["tiene_movil"] is True,
        "el equipo queda recordado para las próximas aperturas",
    )
    intentos = [solicitud_publica(EMAIL, nombre_equipo=f"PC límite {i}") for i in range(10)]
    revisar(
        any(x.status_code == 429 for x in intentos) and intentos[0].status_code == 201,
        "demasiadas solicitudes seguidas para la misma cuenta se frenan con 429",
    )

    print("5d. Seguridad + aprobaciones: revocar el dispositivo tras aprobar desde el móvil")
    with identidad.conexion() as con:
        fila_dispositivo = con.execute(
            "SELECT id FROM cuentas_dispositivos WHERE cuenta_id = %s AND nombre = %s ORDER BY creado_en DESC LIMIT 1",
            (cuenta_id, "Teléfono de prueba"),
        ).fetchone()
    revisar(fila_dispositivo is not None, "el dispositivo que aprobó el acceso sigue registrado en la cuenta")
    dispositivo_movil = str(fila_dispositivo["id"])
    revocado = cliente.delete(f"/api/v1/cuenta/dispositivos/{dispositivo_movil}", headers=cabecera(token_cuenta))
    revisar(revocado.status_code == 200, "la cuenta revoca el dispositivo de confianza que aprobó el escritorio")
    revisar(
        cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_movil)).status_code == 401
        and cliente.get("/api/v1/cuenta/yo", headers=cabecera(token_publico)).status_code == 401,
        "al revocar el dispositivo se cierran las sesiones de escritorio aprobadas desde el móvil",
    )
    des_revocado = cliente.post("/api/v1/cuenta/sesiones/passkey/desafio", json={"email": EMAIL})
    ofertas_revocado = (des_revocado.json().get("publicKey", {}) or {}).get("allowCredentials", []) if des_revocado.status_code == 200 else []
    revisar(
        des_revocado.status_code == 401
        or all(c.get("id") != b64url(auth_movil.credential_id) for c in ofertas_revocado),
        "la passkey del dispositivo revocado ya no se ofrece para entrar",
    )
    r = cliente.post(
        "/api/v1/cuenta/sesiones",
        json={"email": EMAIL, "password": PWD, "codigo": S.codigo_totp(secreto_cuenta)},
    )
    revisar(
        r.status_code == 201 and bool(r.json().get("token")) and r.json().get("requiere_configurar_segundo_factor") is False,
        "tras revocar el dispositivo la cuenta vuelve a entrar con contraseña y TOTP",
    )
    token_cuenta = r.json()["token"]
    token_sesion = token_cuenta

    print("6. Revocar al olvidar el equipo y al cambiar la contraseña")
    rec2 = crear_recordado(token_cuenta, "PC secundaria")
    r = cliente.post("/api/v1/cuenta/escritorio/recordar/revocar", json={"token": rec2["token"]})
    revisar(r.status_code == 200, "olvidar el equipo revoca el token recordado")
    revisar(cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": rec2["token"]}).status_code == 401, "el equipo revocado ya no se puede usar")
    r = cliente.post("/api/v1/cuenta/yo/password", json={"actual": PWD, "nueva": PWD2}, headers=cabecera(token_sesion))
    revisar(r.status_code == 200, "se cambia la contraseña de la cuenta base")
    revisar(cliente.post("/api/v1/cuenta/escritorio/recordar/estado", json={"token": token_rec}).status_code == 401, "cambiar la contraseña revoca los equipos recordados")
    revisar(cliente.post("/api/v1/cuenta/escritorio/recordar/acceso", json={"token": token_rec, "metodo": "pc"}).status_code == 401, "un equipo recordado revocado no puede pedir acceso")
    r = cliente.post("/api/v1/cuenta/sesiones", json={"email": EMAIL, "password": PWD2, "codigo": S.codigo_totp(secreto_cuenta)})
    revisar(r.status_code == 201, "la cuenta sigue entrando con la contraseña nueva y su TOTP")

    print("7. Cierre")
    r = cliente.get("/salud")
    revisar(r.status_code == 200 and r.json()["version"] == VERSION, f"/salud reporta la versión {VERSION}")
    limpiar()
    print()
    if FALLOS:
        print(f"FALLARON {len(FALLOS)} comprobaciones:")
        for fallo in FALLOS:
            print("  -", fallo)
        return 1
    print("Todo en verde.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
