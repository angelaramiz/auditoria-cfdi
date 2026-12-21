"""Pruebas de integración del flujo en vivo, responsables y correo saliente.

    python engine/pruebas_flujo.py

Requieren PostgreSQL local (mismo .env del proyecto). Cubren:
- directorio de los 7 responsables con Auditoría como remitente;
- registro de cada etapa real de una factura por el worker y snapshot /api/v1/flujo;
- permisos de edición, aislamiento entre empresas y validaciones;
- avisos creados por hallazgo, bloqueo de direcciones de ejemplo, reintento y
  envío real por SMTP contra un servidor falso en memoria;
- configuración de correo con contraseña cifrada que nunca sale por la API ni
  queda en la bitácora.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import urllib.error
from datetime import datetime, timezone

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de flujo.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import flujo  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "FLU260220AA1"
RFC_B = "FLU260220BB2"
PWD = "Clave-Flujo-2026"
PWD_SMTP = "Secreto-SMTP-Flujo-2026!"
PWD_API_RESEND = "re_SecretoResendFlujo2026_abcdef"
PWD_API_BREVO = "xkeysib-SecretoBrevoFlujo2026-abcdef"
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
UUID_01 = "11111111-1111-1111-1111-111111111111"
EMAILS_EJEMPLO = {
    "proveedor": "proveedor@frigorificobajio.example.mx",
    "fiscalista": "fiscalista@frigorificobajio.example.mx",
    "tesoreria": "tesoreria@frigorificobajio.example.mx",
    "compras": "compras@frigorificobajio.example.mx",
    "rh": "rh@frigorificobajio.example.mx",
    "direccion": "direccion@frigorificobajio.example.mx",
    "logistica": "logistica@frigorificobajio.example.mx",
}
cliente = TestClient(aplicacion)


class FakeSMTP:
    enviados: list[dict] = []
    inicios: list[dict] = []

    def __init__(self, host, port, timeout=None, context=None, **kwargs):
        self.host = host
        self.port = port
        self.context = context
        self.quit_llamado = False
        FakeSMTP.inicios.append({"host": host, "port": port, "ssl": context is not None})

    def ehlo(self):
        return 250, b"ok"

    def starttls(self, context=None):
        self.context = context or "starttls"

    def login(self, usuario, password):
        FakeSMTP.inicios[-1]["login"] = (usuario, password)

    def send_message(self, mensaje):
        html = None
        if mensaje.is_multipart():
            parte_texto = mensaje.get_body(preferencelist=("plain",))
            parte_html = mensaje.get_body(preferencelist=("html",))
            cuerpo = parte_texto.get_content() if parte_texto else ""
            html = parte_html.get_content() if parte_html else None
        else:
            cuerpo = mensaje.get_content()
        FakeSMTP.enviados.append(
            {
                "de": str(mensaje["From"]),
                "para": str(mensaje["To"]),
                "asunto": str(mensaje["Subject"]),
                "cuerpo": cuerpo,
                "html": html,
                "crudo": mensaje.as_string(),
                "message_id": str(mensaje["Message-ID"]),
                "reply_to": str(mensaje["Reply-To"] or ""),
            }
        )

    def quit(self):
        self.quit_llamado = True

    def close(self):
        pass


class FakeRespuestaHTTPS:
    def __init__(self, cuerpo: dict, status: int = 200):
        self.status = status
        self._cuerpo = json.dumps(cuerpo).encode("utf-8")

    def read(self):
        return self._cuerpo

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeHTTPS:
    peticiones: list[dict] = []
    respuestas: list[tuple[int, dict]] = []

    @staticmethod
    def abrir(solicitud, timeout=None, context=None):
        datos = json.loads(solicitud.data.decode("utf-8")) if solicitud.data else None
        FakeHTTPS.peticiones.append(
            {
                "url": solicitud.full_url,
                "metodo": solicitud.get_method(),
                "cabeceras": {clave.lower(): valor for clave, valor in solicitud.header_items()},
                "cuerpo": datos,
                "timeout": timeout,
            }
        )
        respuesta = FakeHTTPS.respuestas.pop(0) if FakeHTTPS.respuestas else (200, {"id": "re_fake_000", "messageId": "brevo-fake-000"})
        estado, cuerpo = respuesta[0], respuesta[1]
        cabeceras_respuesta = respuesta[2] if len(respuesta) > 2 else None
        if estado >= 400:
            raise urllib.error.HTTPError(
                solicitud.full_url,
                estado,
                "Error",
                hdrs=cabeceras_respuesta,
                fp=io.BytesIO(json.dumps(cuerpo).encode("utf-8")),
            )
        return FakeRespuestaHTTPS(cuerpo, estado)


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
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {resultado.stderr or resultado.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))


def login(empresa: str, email: str, password: str = PWD) -> str:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": password})
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["token"]


def subir(token: str, nombre: str):
    respuesta = cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (nombre, (FIX / nombre).read_bytes(), "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text
    return respuesta.json()["trabajo"]


def main() -> int:
    aplicar_migraciones()
    limpiar()
    originales = {nombre: getattr(flujo.smtplib, nombre) for nombre in ("SMTP", "SMTP_SSL")}
    original_abrir_https = flujo._abrir_https
    flujo.smtplib.SMTP = FakeSMTP
    flujo.smtplib.SMTP_SSL = FakeSMTP
    flujo._abrir_https = FakeHTTPS.abrir
    resolver_real = flujo.red_segura.resolver_direcciones

    def resolver_prueba(host, puerto, *, permitir_local=None):
        if host in ("smtp.prueba.local",):
            return ["93.184.216.34"]
        return resolver_real(host, puerto, permitir_local=permitir_local)

    flujo.red_segura.resolver_direcciones = resolver_prueba
    print("Preparación")
    empresa_a = str(api_cli.crear_empresa("Empacadora de Prueba Flujo", RFC_A))
    empresa_b = str(api_cli.crear_empresa("Otra Empresa Flujo", RFC_B))
    api_cli.crear_usuario(RFC_A, "admin.flujo@prueba.mx", "Admin Flujo", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal.flujo@prueba.mx", "Fiscal Flujo", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "auditor.flujo@prueba.mx", "Auditor Flujo", "auditor", PWD)
    api_cli.crear_usuario(RFC_A, "captura.flujo@prueba.mx", "Captura Flujo", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin.beta@prueba.mx", "Admin Beta Flujo", "administrador", PWD)
    token_admin = login(RFC_A, "admin.flujo@prueba.mx")
    token_fiscal = login(RFC_A, "fiscal.flujo@prueba.mx")
    token_auditor = login(RFC_A, "auditor.flujo@prueba.mx")
    token_captura = login(RFC_A, "captura.flujo@prueba.mx")
    token_beta = login(RFC_B, "admin.beta@prueba.mx")

    try:
        print("Directorio de responsables")
        r = cliente.get("/api/v1/flujo", headers=cabecera(token_auditor))
        revisar(r.status_code == 200, "un auditor puede consultar el flujo en solo lectura")
        estado = r.json()
        responsables = {item["rol"]: item for item in estado["responsables"]}
        revisar(list(responsables) == list(EMAILS_EJEMPLO), "el directorio tiene los 7 responsables en el orden esperado")
        revisar("auditoria" not in responsables, "Auditoría no es destinatario: opera el sistema y firma los avisos")
        revisar(all(responsables[rol]["email"] == email for rol, email in EMAILS_EJEMPLO.items()), "los correos iniciales son los 7 proporcionados")
        revisar(all(responsables[rol]["es_ejemplo"] for rol in EMAILS_EJEMPLO), "las direcciones .example.mx se marcan como ejemplo")
        revisar(estado["correo"]["configurado"] is False, "sin configuración SMTP el correo saliente no está listo")
        revisar(estado["eventos"] == [] and estado["facturas"] == [], "un flujo nuevo empieza sin eventos ni facturas")
        revisar(flujo.rol_para_hallazgo("proveedor", "FISCAL_TOTAL", "total") == "proveedor", "error del CFDI del emisor va al Proveedor")
        revisar(flujo.rol_para_hallazgo("interno", "CONC_SIN_OC", "sin OC") == "compras", "falta de orden de compra va a Compras")
        revisar(flujo.rol_para_hallazgo("interno", "CONC_PUE_SIN_PAGO", "pago") == "tesoreria", "pago pendiente va a Tesorería")
        revisar(flujo.rol_para_hallazgo("interno", "CONC_OC_NO_APROBADA", "aprobación") == "direccion", "OC sin aprobar va a Dirección")
        revisar(flujo.rol_para_hallazgo("interno", "CONC_DIFERENCIA_OC", "diferencia") == "compras", "diferencia contra OC va a Compras")
        revisar(flujo.rol_para_hallazgo("fiscalista", "CAT_SIN_REGLA", "regla") == "fiscalista", "clasificación pendiente va al Fiscalista")
        revisar(flujo.rol_para_hallazgo("proveedor", "REP_FALTANTE", "REP") == "proveedor", "complemento de pago faltante va al Proveedor")
        revisar(flujo.rol_para_hallazgo("sistema", "CONC_TIPO_GASTO_NO_CONFIGURADO", "setup") == "fiscalista", "tipo de gasto sin configurar va al Fiscalista")
        revisar(flujo.rol_para_hallazgo("interno", "NOMINA_TIMBRADO", "nómina") == "rh", "un hallazgo de nómina va a RH")
        revisar(flujo.rol_para_hallazgo("interno", "ALM_ENTRADA_SIN_MERCANCIA", "almacén") == "logistica", "un hallazgo de almacén va a Logística")
        revisar(flujo.es_email_de_ejemplo("proveedor@frigorificobajio.example.mx") and not flujo.es_email_de_ejemplo("proveedor@empresa.mx"), "el bloqueo de ejemplo solo aplica a dominios de ejemplo")
        revisar(
            flujo.es_host_local("127.0.0.1")
            and flujo.es_host_local("::1")
            and flujo.es_host_local("localhost")
            and not flujo.es_host_local("127.0.0.1.correo.mx")
            and not flujo.es_host_local("localhost.correo.mx")
            and not flujo.es_host_local("smtp.empresa.mx"),
            "solo un loopback real se considera sandbox local",
        )
        try:
            flujo.enviar_correo_smtp(
                {"host": "smtp.prueba.local", "remitente_email": "auditoria@empresa-prueba.mx"},
                "proveedor@empresa.example.mx",
                "prueba",
                "cuerpo",
            )
            bloqueo_externo = False
        except flujo.ErrorFlujo:
            bloqueo_externo = True
        revisar(bloqueo_externo, "el envío directo a una dirección de ejemplo se bloquea fuera del sandbox local")

        revisar(cliente.patch("/api/v1/flujo/responsables/proveedor", headers=cabecera(token_auditor), json={"email": "proveedor@empresa-prueba.mx", "activo": True}).status_code == 403, "un auditor no puede editar responsables")
        revisar(cliente.patch("/api/v1/flujo/responsables/proveedor", headers=cabecera(token_captura), json={"email": "proveedor@empresa-prueba.mx", "activo": True}).status_code == 403, "un capturista no puede editar responsables")
        revisar(cliente.patch("/api/v1/flujo/responsables/proveedor", headers=cabecera(token_admin), json={"email": "no-es-correo", "activo": True}).status_code == 400, "un correo inválido da 400")
        revisar(cliente.patch("/api/v1/flujo/responsables/inventado", headers=cabecera(token_admin), json={"email": "x@empresa-prueba.mx", "activo": True}).status_code == 404, "un área inexistente da 404")
        revisar(cliente.put("/api/v1/flujo/correo", headers=cabecera(token_auditor), json={"host": "smtp.prueba.local", "puerto": 465, "remitente_email": "auditoria@empresa-prueba.mx"}).status_code == 403, "un auditor no puede configurar el correo saliente")

        print("Eventos reales del procesamiento")
        trabajo1 = subir(token_admin, "01_pue_correcta.xml")
        trabajo2 = subir(token_admin, "02_iva_tasa_invalida.xml")
        p1 = worker.procesar_siguiente(tenant_id=empresa_a)
        p2 = worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(p1 is not None and p2 is not None and p1["estado"] == "terminado" and p2["estado"] == "terminado", "el worker procesa las dos facturas")
        revisar(p1["resultado"]["facturas_guardadas"] == 1 and p2["resultado"]["facturas_guardadas"] == 1, "cada factura queda guardada")
        total_avisos = int(p1["resultado"].get("avisos_creados", 0)) + int(p2["resultado"].get("avisos_creados", 0))
        revisar(total_avisos > 0, f"las facturas con hallazgos generan avisos ({total_avisos})")
        revisar(worker.procesar_siguiente(tenant_id=empresa_a) is None, "la cola queda vacía")

        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        eventos_01 = sorted((e for e in estado["eventos"] if e["uuid_cfdi"] == UUID_01), key=lambda e: e["id"])
        revisar(len(eventos_01) == 9, f"la factura 01 registra sus 9 etapas reales (registró {len(eventos_01)})")
        revisar([e["etapa"] for e in eventos_01] == ["recepcion", "lectura", "g1", "g2", "g3", "g4", "g5", "g6", "dictamen"], "las etapas avanzan en orden: recepción, lectura, G1 a G6 y dictamen")
        revisar(eventos_01 and eventos_01[0]["estado"] == "ok" and eventos_01[1]["estado"] == "ok", "recepción y lectura salen en verde")
        revisar(all(e["estado"] in ("ok", "alerta", "bloqueo") for e in eventos_01[2:8]), "cada puerta reporta su estado real")
        revisar(eventos_01 and eventos_01[-1]["etapa"] == "dictamen" and eventos_01[-1]["estado"] in ("ok", "alerta", "excepcion"), "el dictamen cierra el recorrido")
        revisar(eventos_01 and eventos_01[1]["datos"].get("nombre_emisor") and eventos_01[1]["datos"].get("total"), "la ficha trae emisor e importe desde la lectura")
        factura_01 = next((f for f in estado["facturas"] if f["uuid_cfdi"] == UUID_01), None)
        revisar(factura_01 is not None and factura_01["etapa"] == "dictamen" and factura_01["total"] == "1160.00", "la factura aparece en el dictamen con su importe")
        revisar(estado["etapas"]["recepcion"]["total"] >= 2 and estado["etapas"]["dictamen"]["total"] >= 2, "los contadores de nodos reflejan las facturas procesadas")
        revisar(estado["resumen"]["recientes"] >= 2 and estado["resumen"]["en_proceso"] == 0, "el resumen distingue las facturas terminadas de las que siguen en proceso")
        revisar(estado["ultimo_evento_id"] == max(e["id"] for e in estado["eventos"]), "el snapshot informa el último evento para el canal en vivo")
        revisar(len(estado["avisos"]) == min(total_avisos, 80), "los avisos creados aparecen en el snapshot")
        avisos_proveedor = [a for a in estado["avisos"] if a["rol"] == "proveedor"]
        avisos_otros = [a for a in estado["avisos"] if a["rol"] != "proveedor"]
        total_proveedor = len(avisos_proveedor)
        revisar(total_proveedor > 0 and all(a["estado"] == "por_aprobar" for a in avisos_proveedor), "los avisos al proveedor nacen por_aprobar y no salen solos")
        revisar(all(a["estado"] == "pendiente" for a in avisos_otros), "los avisos de las demás áreas nacen pendientes de envío")
        revisar(all(a["destinatario"] in EMAILS_EJEMPLO.values() for a in estado["avisos"]), "cada aviso se dirige al correo configurado de su responsable")
        revisar(all(a["destinatario"] == EMAILS_EJEMPLO[a["rol"]] for a in estado["avisos"]), "el destinatario corresponde al área que puede resolver el hallazgo")
        revisar(all(a["asunto"].startswith("[Auditoría CFDI]") and "Hola, equipo de" in a["cuerpo"] for a in estado["avisos"]), "Auditoría firma el asunto y el cuerpo del aviso")
        revisar(estado["resumen"]["avisos_por_aprobar"] == total_proveedor, "el resumen separa los avisos por aprobar")
        total_despachable = total_avisos - total_proveedor
        revisar(all(isinstance(a["hallazgos"], list) and a["hallazgos"] for a in estado["avisos"]), "cada aviso incluye los hallazgos que lo originan")

        estado_beta = cliente.get("/api/v1/flujo", headers=cabecera(token_beta)).json()
        revisar(estado_beta["eventos"] == [] and estado_beta["facturas"] == [] and estado_beta["avisos"] == [], "otra empresa no ve eventos, facturas ni avisos ajenos")
        revisar(cliente.get("/api/v1/flujo", headers=cabecera(token_beta)) is not None, "la otra empresa consulta su propio flujo")

        print("Correo saliente y bloqueo de direcciones de ejemplo")
        correo = {
            "host": "smtp.prueba.local",
            "puerto": 465,
            "usuario": "auditoria@empresa-prueba.mx",
            "password": PWD_SMTP,
            "remitente_nombre": "Auditoría CFDI",
            "remitente_email": "auditoria@empresa-prueba.mx",
            "seguridad": "ssl",
            "activo": True,
        }
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json=correo)
        revisar(r.status_code == 200 and r.json()["correo"]["configurado"] is True, "el administrador guarda y activa el correo saliente")
        revisar(r.json()["correo"]["password_configurada"] is True and "password" not in r.json()["correo"], "la API reporta que hay contraseña pero no la devuelve")
        revisar(PWD_SMTP not in r.text, "la respuesta de configuración no contiene la contraseña")
        r_mal = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "remitente_email": "auditoria@empresa.example.mx"})
        revisar(r_mal.status_code == 400, "el remitente no puede ser una dirección de ejemplo")
        r_mal2 = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "remitente_email": "correo-malo"})
        revisar(r_mal2.status_code == 400, "un remitente inválido da 400")
        r_mal3 = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "seguridad": "ninguna"})
        revisar(r_mal3.status_code == 400, "un SMTP remoto no acepta envío sin cifrado")
        r_mal4 = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "remitente_nombre": "Malo\r\nBcc: otro@empresa.mx"})
        revisar(r_mal4.status_code == 400, "el nombre del remitente rechaza saltos de línea")
        with psycopg.connect(DSN) as con:
            cifrado = con.execute("SELECT password_cifrado FROM flujo_correo_config WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
        revisar(bool(cifrado) and PWD_SMTP not in cifrado and cifrado != PWD_SMTP, "la contraseña SMTP se guarda cifrada, no en texto plano")
        with psycopg.connect(DSN) as con:
            eventos_bitacora = con.execute(
                "SELECT detalle::text FROM bitacora WHERE tenant_id = %s AND evento = 'flujo_correo_configurado'",
                (empresa_a,),
            ).fetchall()
        revisar(bool(eventos_bitacora) and all(PWD_SMTP not in (fila[0] or "") for fila in eventos_bitacora), "la bitácora registra la configuración sin la contraseña")

        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(estado["correo"]["configurado"] is True and estado["correo"]["password_configurada"] is True, "el snapshot muestra el correo listo y la contraseña guardada")
        revisar(PWD_SMTP not in json.dumps(estado, ensure_ascii=False, default=str), "el snapshot completo nunca incluye la contraseña SMTP")

        primer_rol = next(item for item in estado["responsables"] if item["conteos"]["omitidos"] == 0 and item["conteos"]["pendientes"] > 0)
        r_ret = cliente.post(f"/api/v1/flujo/responsables/{primer_rol['rol']}/reintentar", headers=cabecera(token_admin))
        revisar(r_ret.status_code == 409, "reintentar con una dirección de ejemplo da 409")

        despacho = flujo.despachar_avisos(DSN, limite=100)
        revisar(despacho["omitidos"] == total_despachable and despacho["enviados"] == 0, "con direcciones de ejemplo el despachador omite los avisos despachables")
        revisar(despacho["revisados"] == total_despachable, "los avisos por aprobar del proveedor no los toca el despachador")
        revisar(FakeSMTP.enviados == [], "ningún correo de ejemplo sale al servidor SMTP")
        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(all(a["estado"] == "omitido" for a in estado["avisos"] if a["rol"] != "proveedor"), "los avisos despachables quedan como omitidos y visibles en el panel")
        revisar(all(a["estado"] == "por_aprobar" for a in estado["avisos"] if a["rol"] == "proveedor"), "los del proveedor siguen retenidos aunque no haya correo configurado")
        revisar(all("ejemplo" in (a["ultimo_error"] or "").lower() for a in estado["avisos"] if a["rol"] != "proveedor"), "el motivo explica que la dirección es de ejemplo")
        roles_con_avisos = [item for item in estado["responsables"] if item["conteos"]["omitidos"] > 0]
        revisar(bool(roles_con_avisos), "las tarjetas de responsables muestran los avisos omitidos")

        print("Sandbox local y corrección del directorio")
        sandbox = {
            **correo,
            "host": "127.0.0.1",
            "puerto": 2525,
            "usuario": "auditoria@frigorificobajio.example.mx",
            "password": PWD_SMTP,
            "remitente_email": "auditoria@frigorificobajio.example.mx",
            "seguridad": "ninguna",
            "activo": True,
        }
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json=sandbox)
        revisar(
            r.status_code == 200 and r.json()["correo"]["configurado"] is True and r.json()["correo"]["sandbox_local"] is True,
            "un SMTP local (sandbox) acepta el remitente de ejemplo y queda listo",
        )
        rol_sandbox = primer_rol["rol"]
        avisos_sandbox = next(
            item["conteos"]["omitidos"] for item in estado["responsables"] if item["rol"] == rol_sandbox
        )
        revisar(avisos_sandbox > 0, f"el rol {rol_sandbox} tiene avisos omitidos listos para el sandbox")
        r_ret = cliente.post(f"/api/v1/flujo/responsables/{rol_sandbox}/reintentar", headers=cabecera(token_admin))
        revisar(
            r_ret.status_code == 200 and r_ret.json()["reintentados"] == avisos_sandbox,
            "en sandbox local se pueden reintentar avisos a direcciones de ejemplo",
        )
        despacho = flujo.despachar_avisos(DSN, limite=100)
        revisar(
            despacho["enviados"] == avisos_sandbox and despacho["omitidos"] == 0 and despacho["correos"] == 1,
            f"el sandbox local envía sus {avisos_sandbox} aviso(s) de ejemplo en 1 paquete sin omitirlos",
        )
        correos_sandbox = len(FakeSMTP.enviados)
        revisar(
            correos_sandbox == 1 and FakeSMTP.enviados[0]["para"] == EMAILS_EJEMPLO[rol_sandbox],
            "el correo de ejemplo se entrega al sandbox local y no se bloquea como dirección externa",
        )
        revisar(
            "<table" in (FakeSMTP.enviados[0]["html"] or "") and "| # | Factura (UUID) |" in FakeSMTP.enviados[0]["cuerpo"],
            "el paquete se envía con la tabla de avisos en texto y en HTML",
        )
        inicio_sandbox = FakeSMTP.inicios[-1]
        revisar(
            inicio_sandbox.get("ssl") is False
            and inicio_sandbox.get("port") == 2525
            and inicio_sandbox.get("login") == ("auditoria@frigorificobajio.example.mx", PWD_SMTP),
            "el sandbox usa SMTP plano en el puerto 2525 con AUTH y la contraseña descifrada",
        )

        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "password": None})
        revisar(r.status_code == 400, "cambiar de servidor SMTP sin escribir la contraseña se rechaza para no filtrar la guardada")
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "password": PWD_SMTP})
        revisar(
            r.status_code == 200 and r.json()["correo"]["configurado"] is True and r.json()["correo"]["sandbox_local"] is False,
            "al volver a un SMTP real con su contraseña se desactiva el modo sandbox",
        )
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**correo, "password": None, "remitente_nombre": "Auditoría CFDI"})
        revisar(
            r.status_code == 200 and r.json()["correo"]["password_configurada"] is True,
            "si el destino SMTP no cambia, dejar la contraseña vacía conserva la guardada",
        )
        total_reintentados = avisos_sandbox
        for item in roles_con_avisos:
            rol = item["rol"]
            if rol == rol_sandbox:
                continue
            nuevo = f"{rol}@empresa-prueba.mx"
            r = cliente.patch(f"/api/v1/flujo/responsables/{rol}", headers=cabecera(token_fiscal), json={"email": nuevo, "activo": True})
            revisar(r.status_code == 200 and r.json()["email"] == nuevo and r.json()["es_ejemplo"] is False, f"el fiscalista corrige el correo de {rol}")
            r = cliente.post(f"/api/v1/flujo/responsables/{rol}/reintentar", headers=cabecera(token_fiscal))
            revisar(r.status_code == 200 and r.json()["reintentados"] == item["conteos"]["omitidos"], f"los {item['conteos']['omitidos']} avisos omitidos de {rol} vuelven a la cola")
            total_reintentados += r.json()["reintentados"]
        revisar(total_reintentados == total_despachable, "todos los avisos omitidos despachables se reintentan")

        esperados_directos = total_despachable - avisos_sandbox
        despacho = flujo.despachar_avisos(DSN, limite=100)
        revisar(
            despacho["enviados"] == esperados_directos and despacho["fallidos"] == 0,
            f"el despachador envía los {esperados_directos} avisos reintentados al SMTP real",
        )
        revisar(
            despacho["correos"] == len(roles_con_avisos) - 1,
            f"el despachador manda 1 correo por responsable con avisos ({despacho['correos']} correo(s))",
        )
        revisar(
            len(FakeSMTP.enviados) == correos_sandbox + despacho["correos"],
            "el servidor SMTP recibe un correo por paquete y no uno por aviso",
        )
        normales = FakeSMTP.enviados[correos_sandbox:]
        filas_por_correo = [
            sum(1 for linea in item["cuerpo"].splitlines() if linea.startswith("| ") and linea[2:3].isdigit())
            for item in normales
        ]
        revisar(
            sum(filas_por_correo) == esperados_directos and max(filas_por_correo or [0]) >= 2,
            "los avisos del mismo responsable comparten paquete y tabla",
        )
        revisar(
            all("<table" in (item["html"] or "") and "<th>Factura (UUID)</th>" in (item["html"] or "") for item in normales),
            "cada correo normal incluye la tabla HTML con encabezados de factura",
        )
        revisar(all(item["para"].endswith("@empresa-prueba.mx") and ".example" not in item["para"] for item in normales), "ningún aviso se envía a direcciones de ejemplo fuera del sandbox local")
        revisar(all("auditoria@empresa-prueba.mx" in item["de"] for item in normales), "los avisos salen de la cuenta configurada de Auditoría")
        revisar(all(item["asunto"].startswith("[Auditoría CFDI]") for item in FakeSMTP.enviados), "el asunto identifica a Auditoría CFDI")
        revisar(all("Hola, equipo de" in item["cuerpo"] and "UUID" in item["cuerpo"] for item in FakeSMTP.enviados), "el cuerpo saluda al área y trae los datos de la factura")
        revisar(all(PWD_SMTP not in item["crudo"] for item in FakeSMTP.enviados), "ningún correo enviado contiene la contraseña SMTP")
        revisar(any(inicio.get("login") == ("auditoria@empresa-prueba.mx", PWD_SMTP) for inicio in FakeSMTP.inicios), "el envío se autentica con el usuario y la contraseña descifrada")
        revisar(any(inicio.get("ssl") and inicio.get("port") == 465 for inicio in FakeSMTP.inicios), "la configuración SSL se conecta por SMTP_SSL al puerto indicado")
        revisar(
            FakeSMTP.enviados[0]["reply_to"] == "auditoria@frigorificobajio.example.mx"
            and all(item["reply_to"] == "auditoria@empresa-prueba.mx" for item in normales),
            "los correos llevan Reply-To a la cuenta remitente",
        )
        revisar(all(item["message_id"] for item in FakeSMTP.enviados), "cada correo SMTP sale con Message-ID")

        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(all(a["estado"] == "enviado" and a["enviado_en"] and a["remitente"] for a in estado["avisos"] if a["rol"] != "proveedor"), "los avisos despachables quedan como enviados con fecha y remitente")
        revisar(estado["resumen"]["avisos_enviados"] == total_despachable and estado["resumen"]["avisos_pendientes"] == 0, "el resumen refleja todos los avisos despachables enviados")
        revisar(estado["resumen"]["avisos_por_aprobar"] == total_proveedor, "el resumen mantiene los avisos del proveedor por aprobar")
        revisar(sum(item["conteos"]["enviados"] for item in estado["responsables"]) == total_despachable, "las tarjetas de responsables suman los avisos enviados")
        revisar(all(int(item["conteos"]["fallidos"]) == 0 and int(item["conteos"]["omitidos"]) == 0 for item in estado["responsables"] if item["rol"] != "proveedor"), "ya no quedan avisos con error en los responsables")
        with psycopg.connect(DSN) as con:
            ids_sm = con.execute("SELECT id, mensaje_id FROM flujo_avisos WHERE tenant_id = %s AND estado = 'enviado'", (empresa_a,)).fetchall()
        mensajes_enviados = {str(fila[1]) for fila in ids_sm if fila[1]}
        revisar(bool(ids_sm) and all(fila[1] for fila in ids_sm) and all(item["message_id"] in mensajes_enviados for item in FakeSMTP.enviados), "el Message-ID de cada paquete queda persistido en flujo_avisos")

        print("Aprobación previa de avisos al proveedor")
        r_sin = cliente.post("/api/v1/flujo/responsables/proveedor/aprobar", headers=cabecera(token_auditor))
        revisar(r_sin.status_code == 403, "un auditor no puede aprobar avisos al proveedor")
        revisar(cliente.post("/api/v1/flujo/responsables/compras/aprobar", headers=cabecera(token_admin)).status_code == 400, "solo el proveedor requiere aprobación previa")
        revisar(all(item["para"] != EMAILS_EJEMPLO["proveedor"] for item in FakeSMTP.enviados), "ningún aviso al proveedor salió antes de aprobarse")
        r_ap = cliente.post("/api/v1/flujo/responsables/proveedor/aprobar", headers=cabecera(token_fiscal))
        revisar(r_ap.status_code == 200 and r_ap.json()["aprobados"] == total_proveedor, "el fiscalista aprueba todos los avisos retenidos del proveedor")
        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(estado["resumen"]["avisos_por_aprobar"] == 0 and any(item["rol"] == "proveedor" and item["conteos"]["pendientes"] == total_proveedor for item in estado["responsables"]), "al aprobar, los avisos del proveedor pasan a pendientes de envío")
        revisar(cliente.post("/api/v1/flujo/responsables/proveedor/aprobar", headers=cabecera(token_admin)).json()["aprobados"] == 0, "aprobar dos veces no duplica la autorización")
        r_email_prov = cliente.patch("/api/v1/flujo/responsables/proveedor", headers=cabecera(token_admin), json={"email": "proveedor@empresa-prueba.mx", "activo": True})
        revisar(r_email_prov.status_code == 200, "se corrige la dirección real del proveedor antes de enviar")
        proveedor_enviados_antes = len(FakeSMTP.enviados)
        despacho = flujo.despachar_avisos(DSN, limite=100)
        revisar(despacho["enviados"] == total_proveedor and despacho["correos"] >= 1, "tras aprobar y corregir el correo, los avisos del proveedor salen en paquetes")
        nuevos_prov = FakeSMTP.enviados[proveedor_enviados_antes:]
        revisar(len(nuevos_prov) == despacho["correos"] and all(item["para"] == "proveedor@empresa-prueba.mx" for item in nuevos_prov), "los correos aprobados del proveedor llegan a la dirección real y no a la de ejemplo")
        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(estado["resumen"]["avisos_enviados"] == total_avisos and estado["resumen"]["avisos_pendientes"] == 0, "todos los avisos quedan enviados tras la aprobación del proveedor")

        print("Paquetes del tamaño configurado por empresa")
        r_mal = cliente.put(
            "/api/v1/flujo/correo",
            headers=cabecera(token_admin),
            json={**correo, "password": None, "avisos_por_paquete": 0},
        )
        revisar(r_mal.status_code == 422, "el tamaño de paquete fuera de 1..100 se rechaza")
        with psycopg.connect(DSN, autocommit=True) as con:
            rol_doble = con.execute(
                "SELECT rol FROM flujo_avisos WHERE tenant_id = %s AND rol <> 'proveedor' GROUP BY rol HAVING count(*) >= 2 ORDER BY rol LIMIT 1",
                (empresa_a,),
            ).fetchone()
        revisar(rol_doble is not None, "hay un responsable con al menos dos avisos para probar el tamaño de paquete")
        if rol_doble is not None:
            rol_paquete = rol_doble[0]
            with psycopg.connect(DSN, autocommit=True) as con:
                con.execute(
                    """
                    UPDATE flujo_avisos
                       SET estado = 'pendiente', intentos = 0, ultimo_error = NULL,
                           proximo_intento_en = now(), reclamado_en = NULL, enviado_en = NULL
                     WHERE id IN (
                         SELECT id FROM flujo_avisos
                          WHERE tenant_id = %s AND rol = %s ORDER BY id LIMIT 2
                     )
                    """,
                    (empresa_a, rol_paquete),
                )
            r = cliente.put(
                "/api/v1/flujo/correo",
                headers=cabecera(token_admin),
                json={**correo, "password": None, "avisos_por_paquete": 1},
            )
            revisar(
                r.status_code == 200 and r.json()["correo"]["avisos_por_paquete"] == 1,
                "el administrador configura paquetes de 1 aviso",
            )
            antes = len(FakeSMTP.enviados)
            despacho = flujo.despachar_avisos(DSN, limite=100)
            revisar(
                despacho["enviados"] == 2
                and despacho["correos"] == 2
                and len(FakeSMTP.enviados) == antes + 2,
                "con paquetes de 1 aviso cada aviso sale en su propio correo",
            )
            r = cliente.put(
                "/api/v1/flujo/correo",
                headers=cabecera(token_admin),
                json={**correo, "password": None, "avisos_por_paquete": 25},
            )
            revisar(
                r.status_code == 200 and r.json()["correo"]["avisos_por_paquete"] == 25,
                "se restaura el tamaño de paquete a 25",
            )

        print("Correo de prueba y permisos")
        correos_antes_prueba = len(FakeSMTP.enviados)
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(r.status_code == 200 and len(FakeSMTP.enviados) == correos_antes_prueba + 1, "el administrador envía un correo de prueba a su propia cuenta")
        ultimo = FakeSMTP.enviados[-1]
        revisar(ultimo["para"] == "admin.flujo@prueba.mx" and "Correo de prueba" in ultimo["asunto"] and "configuración del correo saliente funciona" in ultimo["cuerpo"], "el correo de prueba llega al usuario con un asunto claro")
        revisar(PWD_SMTP not in ultimo["crudo"], "el correo de prueba tampoco contiene la contraseña")
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={"destinatario": "proveedor@empresa.example.mx"})
        revisar(r.status_code == 400, "no se puede mandar una prueba a una dirección de ejemplo")
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={"destinatario": "proveedor@empresa-prueba.mx"})
        revisar(r.status_code == 400 and "propia cuenta" in r.json().get("detail", ""), "el correo de prueba solo se envía a la cuenta de la sesión")
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_auditor), json={})
        revisar(r.status_code == 403, "un auditor no puede enviar correos de prueba")
        r = cliente.post("/api/v1/flujo/responsables/proveedor/reintentar", headers=cabecera(token_auditor))
        revisar(r.status_code == 403, "un auditor no puede reintentar avisos")

        revisar(isinstance(flujo.mensaje_error_smtp(flujo.smtplib.SMTPAuthenticationError(535, b"bad")), str), "las fallas de autenticación SMTP se traducen a un mensaje claro")
        mensaje_error = flujo.mensaje_error_smtp(flujo.smtplib.SMTPAuthenticationError(535, b"bad"))
        revisar("credenciales" in mensaje_error and "535" in mensaje_error, "el error de autenticación menciona credenciales y el código 535")
        revisar(flujo.clasificar_fallo_envio(flujo.smtplib.SMTPAuthenticationError(535, b"bad")) == (True, None), "un 535 de SMTP se clasifica como fallo permanente")
        revisar(flujo.clasificar_fallo_envio(flujo.smtplib.SMTPRecipientsRefused({"a@b.mx": (550, b"no existe")}))[0] is True, "un rechazo 5xx del destinatario es permanente")
        revisar(flujo.clasificar_fallo_envio(flujo.smtplib.SMTPRecipientsRefused({"a@b.mx": (450, b"intenta luego")}))[0] is False, "un 4xx del destinatario es transitorio")
        revisar(flujo.clasificar_fallo_envio(flujo.smtplib.SMTPResponseException(451, b"try later")) == (False, None), "un 451 de SMTP es transitorio")
        revisar(flujo.clasificar_fallo_envio(flujo.ErrorCorreoHTTPS(422, "invalid", "resend")) == (True, None), "un 422 del proveedor HTTPS es permanente")
        revisar(flujo.clasificar_fallo_envio(flujo.ErrorCorreoHTTPS(500, "boom", "resend")) == (False, None), "un 500 del proveedor HTTPS es transitorio")
        revisar(flujo.clasificar_fallo_envio(flujo.ErrorCorreoHTTPS(429, "rate", "resend", reintento_en=120)) == (False, 120), "un 429 conserva su Retry-After")

        print("Correo saliente por API HTTPS (Resend y Brevo)")
        resend = {
            "proveedor": "resend",
            "password": PWD_API_RESEND,
            "remitente_nombre": "Auditoría CFDI",
            "remitente_email": "auditoria@empresa-prueba.mx",
            "activo": True,
        }
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**resend, "password": None})
        revisar(r.status_code == 400, "cambiar de SMTP a Resend sin escribir la clave API se rechaza")
        r = cliente.put(
            "/api/v1/flujo/correo",
            headers=cabecera(token_admin),
            json={**resend, "remitente_email": "auditoria@empresa.example.mx"},
        )
        revisar(r.status_code == 400, "Resend rechaza un remitente de ejemplo")
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json=resend)
        revisar(
            r.status_code == 200
            and r.json()["correo"]["proveedor"] == "resend"
            and r.json()["correo"]["host"] == "api.resend.com"
            and r.json()["correo"]["puerto"] == 443
            and r.json()["correo"]["configurado"] is True
            and r.json()["correo"]["password_configurada"] is True,
            "el administrador guarda Resend con clave API y queda listo por HTTPS",
        )
        revisar(
            PWD_API_RESEND not in r.text and "password" not in r.json()["correo"],
            "la API no devuelve la clave API de Resend",
        )
        with psycopg.connect(DSN) as con:
            cifrado_resend, proveedor_db = con.execute(
                "SELECT password_cifrado, proveedor FROM flujo_correo_config WHERE tenant_id = %s",
                (empresa_a,),
            ).fetchone()
        revisar(
            proveedor_db == "resend" and bool(cifrado_resend) and PWD_API_RESEND not in cifrado_resend,
            "la clave API de Resend se guarda cifrada y no en texto plano",
        )
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**resend, "password": None})
        revisar(
            r.status_code == 200 and r.json()["correo"]["password_configurada"] is True,
            "dejar vacía la clave con el mismo proveedor conserva la guardada",
        )
        brevo = {
            "proveedor": "brevo",
            "password": PWD_API_BREVO,
            "remitente_nombre": "Auditoría CFDI",
            "remitente_email": "auditoria@empresa-prueba.mx",
            "activo": True,
        }
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json={**brevo, "password": None})
        revisar(r.status_code == 400, "cambiar de Resend a Brevo sin nueva clave API se rechaza")
        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json=brevo)
        revisar(
            r.status_code == 200
            and r.json()["correo"]["proveedor"] == "brevo"
            and r.json()["correo"]["host"] == "api.brevo.com"
            and r.json()["correo"]["configurado"] is True,
            "el administrador guarda Brevo con su clave API y queda listo por HTTPS",
        )
        estado = cliente.get("/api/v1/flujo", headers=cabecera(token_admin)).json()
        revisar(
            estado["correo"]["proveedor"] == "brevo" and estado["correo"]["configurado"] is True,
            "el snapshot muestra el proveedor HTTPS activo",
        )
        texto_estado = json.dumps(estado, ensure_ascii=False, default=str)
        revisar(
            PWD_API_BREVO not in texto_estado and PWD_API_RESEND not in texto_estado,
            "el snapshot nunca incluye las claves API",
        )
        with psycopg.connect(DSN, autocommit=True) as con:
            cifrado_brevo = con.execute(
                "SELECT password_cifrado FROM flujo_correo_config WHERE tenant_id = %s", (empresa_a,)
            ).fetchone()[0]
        revisar(bool(cifrado_brevo) and PWD_API_BREVO not in cifrado_brevo, "la clave API de Brevo se guarda cifrada")

        with psycopg.connect(DSN, autocommit=True) as con:
            aviso_https = con.execute(
                """
                SELECT id, rol, destinatario FROM flujo_avisos
                 WHERE tenant_id = %s AND destinatario LIKE '%%@empresa-prueba.mx'
                 ORDER BY id LIMIT 1
                """,
                (empresa_a,),
            ).fetchone()
            con.execute(
                """
                UPDATE flujo_avisos
                   SET estado = 'pendiente', intentos = 0, ultimo_error = NULL,
                       proximo_intento_en = now(), reclamado_en = NULL, enviado_en = NULL
                 WHERE id = %s
                """,
                (aviso_https[0],),
            )
        FakeHTTPS.respuestas.append((201, {"messageId": "brevo-aviso-1@brevo"}))
        despacho = flujo.despachar_avisos(DSN, limite=100)
        revisar(
            despacho["enviados"] == 1 and despacho["fallidos"] == 0 and despacho["omitidos"] == 0,
            "el despachador envía un aviso por la API HTTPS de Brevo",
        )
        peticion = FakeHTTPS.peticiones[-1]
        revisar(
            peticion["url"] == "https://api.brevo.com/v3/smtp/email"
            and peticion["metodo"] == "POST"
            and peticion["cabeceras"].get("api-key") == PWD_API_BREVO
            and peticion["cabeceras"].get("content-type") == "application/json",
            "Brevo recibe POST HTTPS con la clave en el encabezado api-key",
        )
        revisar(
            peticion["cuerpo"]["sender"] == {"name": "Auditoría CFDI", "email": "auditoria@empresa-prueba.mx"}
            and [item["email"] for item in peticion["cuerpo"]["to"]] == [aviso_https[2]]
            and peticion["cuerpo"]["subject"].startswith("[Auditoría CFDI]")
            and "Hola, equipo de" in peticion["cuerpo"]["textContent"]
            and "<table" in peticion["cuerpo"].get("htmlContent", "")
            and "<th>Factura (UUID)</th>" in peticion["cuerpo"].get("htmlContent", ""),
            "el cuerpo de Brevo lleva remitente, destinatario real, asunto firmado, texto y tabla HTML del aviso",
        )
        with psycopg.connect(DSN) as con:
            estado_aviso = con.execute(
                "SELECT estado, remitente, ultimo_error, enviado_en, mensaje_id, proveedor_id FROM flujo_avisos WHERE id = %s",
                (aviso_https[0],),
            ).fetchone()
        revisar(
            peticion["cuerpo"].get("headers", {}).get("Message-ID") == estado_aviso[4]
            and peticion["cuerpo"].get("replyTo") == {"email": "auditoria@empresa-prueba.mx"}
            and estado_aviso[5] == "brevo-aviso-1@brevo"
            and bool(estado_aviso[4]),
            "Brevo recibe Message-ID determinista y Reply-To, y se guarda el id devuelto por el proveedor",
        )
        revisar(
            estado_aviso[0] == "enviado"
            and estado_aviso[1] == "auditoria@empresa-prueba.mx"
            and estado_aviso[2] is None
            and estado_aviso[3] is not None,
            "el aviso enviado por HTTPS queda marcado como enviado con su remitente y fecha",
        )
        bloqueo_https = None
        try:
            flujo.enviar_correo(
                {**resend, "password": PWD_API_RESEND},
                "proveedor@frigorificobajio.example.mx",
                "Asunto",
                "Cuerpo",
            )
        except flujo.ErrorFlujo as error:
            bloqueo_https = error.mensaje
        revisar(
            bool(bloqueo_https) and "ejemplo" in (bloqueo_https or "").lower(),
            "la API HTTPS también bloquea destinatarios de ejemplo",
        )

        FakeHTTPS.respuestas.append((201, {"messageId": "brevo-prueba-1"}))
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(
            r.status_code == 200 and r.json()["message_id"] == "brevo-prueba-1",
            "el correo de prueba sale por la API HTTPS de Brevo",
        )
        peticion = FakeHTTPS.peticiones[-1]
        revisar(
            peticion["url"] == "https://api.brevo.com/v3/smtp/email"
            and peticion["cuerpo"]["to"] == [{"email": "admin.flujo@prueba.mx"}]
            and "Correo de prueba" in peticion["cuerpo"]["subject"]
            and "configuración del correo saliente funciona" in peticion["cuerpo"]["textContent"]
            and PWD_API_BREVO not in r.text,
            "la prueba de Brevo llega al usuario con asunto claro y sin exponer la clave",
        )

        r = cliente.put("/api/v1/flujo/correo", headers=cabecera(token_admin), json=resend)
        revisar(
            r.status_code == 200 and r.json()["correo"]["proveedor"] == "resend",
            "se puede volver a Resend escribiendo su clave API",
        )
        FakeHTTPS.respuestas.append((200, {"id": "re_directo_idem"}))
        devuelto_resend = flujo.enviar_correo(
            {**resend}, "admin.flujo@prueba.mx", "Asunto", "Cuerpo", mensaje_id="<idem@empresa-prueba.mx>"
        )
        peticion_idem = FakeHTTPS.peticiones[-1]
        revisar(
            devuelto_resend == "re_directo_idem"
            and peticion_idem["cabeceras"].get("idempotency-key") == "<idem@empresa-prueba.mx>"
            and peticion_idem["cuerpo"].get("reply_to") == "auditoria@empresa-prueba.mx",
            "Resend recibe Idempotency-Key y reply_to, y devuelve el id del proveedor",
        )
        FakeHTTPS.respuestas.append((200, {"id": "re_prueba_1"}))
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(
            r.status_code == 200 and r.json()["message_id"] == "re_prueba_1",
            "el correo de prueba sale por la API HTTPS de Resend",
        )
        peticion = FakeHTTPS.peticiones[-1]
        revisar(
            peticion["url"] == "https://api.resend.com/emails"
            and peticion["metodo"] == "POST"
            and peticion["cabeceras"].get("authorization") == f"Bearer {PWD_API_RESEND}"
            and peticion["cuerpo"]["to"] == ["admin.flujo@prueba.mx"]
            and peticion["cuerpo"]["from"] == "Auditoría CFDI <auditoria@empresa-prueba.mx>"
            and "Correo de prueba" in peticion["cuerpo"]["subject"]
            and "configuración del correo saliente funciona" in peticion["cuerpo"]["text"]
            and peticion["cuerpo"].get("reply_to") == "auditoria@empresa-prueba.mx"
            and PWD_API_RESEND not in r.text,
            "Resend recibe POST HTTPS con Bearer, remitente, destinatario, asunto y texto sin exponer la clave",
        )

        FakeHTTPS.respuestas.append((401, {"message": "API key is invalid"}))
        r = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(
            r.status_code == 502
            and "clave API" in r.json()["detail"]
            and "401" in r.json()["detail"]
            and PWD_API_RESEND not in r.text,
            "una clave API rechazada (401) se explica con claridad y sin exponer la clave",
        )
        FakeHTTPS.respuestas.append((200, {"id": "re_prueba_limite"}))
        peticiones_antes_lim = len(FakeHTTPS.peticiones)
        r_lim_ok = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(r_lim_ok.status_code == 200, "la quinta prueba válida de la hora todavía se envía")
        r_lim = cliente.post("/api/v1/flujo/correo/probar", headers=cabecera(token_admin), json={})
        revisar(r_lim.status_code == 429 and r_lim.headers.get("Retry-After") and len(FakeHTTPS.peticiones) == peticiones_antes_lim + 1, "la sexta prueba en la hora se corta con 429 y Retry-After sin llamar al proveedor")
        mensaje_429 = flujo.mensaje_error_correo(flujo.ErrorCorreoHTTPS(429, "rate limit", "brevo"))
        revisar("limitó" in mensaje_429 and "429" in mensaje_429, "el límite de envíos del proveedor (429) se explica para reintentar")
        revisar(
            "No se pudo conectar" in flujo.mensaje_error_correo(urllib.error.URLError("timed out")),
            "un fallo de conexión con el proveedor se explica sin credenciales",
        )
        with psycopg.connect(DSN) as con:
            eventos_correo = con.execute(
                "SELECT detalle::text FROM bitacora WHERE tenant_id = %s AND evento = 'flujo_correo_configurado'",
                (empresa_a,),
            ).fetchall()
        revisar(
            all(PWD_API_RESEND not in (fila[0] or "") and PWD_API_BREVO not in (fila[0] or "") for fila in eventos_correo)
            and any('"proveedor": "resend"' in (fila[0] or "") for fila in eventos_correo),
            "la bitácora registra el proveedor HTTPS sin guardar las claves API",
        )

        print("Fallos permanentes, Retry-After e idempotencia del despacho")
        with psycopg.connect(DSN) as con:
            aviso_prueba = con.execute(
                "SELECT id FROM flujo_avisos WHERE tenant_id = %s AND estado = 'enviado' AND destinatario LIKE '%%@empresa-prueba.mx' ORDER BY id LIMIT 1",
                (empresa_a,),
            ).fetchone()[0]

        def reabrir_aviso(aviso_id: int) -> None:
            with psycopg.connect(DSN, autocommit=True) as con:
                con.execute(
                    """
                    UPDATE flujo_avisos
                       SET estado = 'pendiente', intentos = 0, proximo_intento_en = now(),
                           reclamado_en = NULL, enviado_en = NULL, ultimo_error = NULL, proveedor_id = NULL
                     WHERE id = %s
                    """,
                    (aviso_id,),
                )

        reabrir_aviso(aviso_prueba)
        FakeHTTPS.respuestas.append((401, {"message": "API key is invalid"}))
        despacho = flujo.despachar_avisos(DSN, limite=100)
        with psycopg.connect(DSN) as con:
            estado_p, intentos_p, prox_p, error_p = con.execute(
                "SELECT estado, intentos, proximo_intento_en, ultimo_error FROM flujo_avisos WHERE id = %s",
                (aviso_prueba,),
            ).fetchone()
        revisar(
            despacho["fallidos"] == 1 and estado_p == "fallido" and intentos_p == 1 and prox_p is None and "clave API" in (error_p or ""),
            "un 401 del proveedor pasa directo a fallido sin reintentar",
        )

        reabrir_aviso(aviso_prueba)
        FakeHTTPS.respuestas.append((429, {"message": "rate limit"}, {"Retry-After": "7200"}))
        ahora_429 = datetime.now(timezone.utc)
        despacho = flujo.despachar_avisos(DSN, limite=100)
        with psycopg.connect(DSN) as con:
            estado_t, intentos_t, prox_t, error_t = con.execute(
                "SELECT estado, intentos, proximo_intento_en, ultimo_error FROM flujo_avisos WHERE id = %s",
                (aviso_prueba,),
            ).fetchone()
        espera_t = (prox_t - ahora_429).total_seconds() if prox_t else 0
        revisar(
            despacho["reintentos"] == 1 and estado_t == "pendiente" and intentos_t == 1 and espera_t > 3600 and "429" in (error_t or ""),
            "un 429 deja el aviso pendiente y respeta Retry-After por encima de la espera normal",
        )

        with psycopg.connect(DSN) as con:
            rol_aviso = con.execute("SELECT rol FROM flujo_avisos WHERE id = %s", (aviso_prueba,)).fetchone()[0]
        mid_esperado = flujo._mensaje_id_paquete(empresa_a, rol_aviso, [aviso_prueba], "auditoria@empresa-prueba.mx")
        revisar(
            mid_esperado == flujo._mensaje_id_paquete(empresa_a, rol_aviso, [aviso_prueba], "auditoria@empresa-prueba.mx")
            and mid_esperado.startswith("<") and mid_esperado.endswith("@empresa-prueba.mx>"),
            "el Message-ID del paquete es determinista y usa el dominio del remitente",
        )
        reabrir_aviso(aviso_prueba)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                """
                UPDATE flujo_avisos
                   SET estado = 'enviando', intentos = 0, mensaje_id = %s,
                       reclamado_en = now() - interval '20 minutes', proximo_intento_en = NULL
                 WHERE id = %s
                """,
                (mid_esperado, aviso_prueba),
            )
        despacho = flujo.despachar_avisos(DSN, limite=100)
        with psycopg.connect(DSN) as con:
            est_r, int_r, mid_r = con.execute(
                "SELECT estado, intentos, mensaje_id FROM flujo_avisos WHERE id = %s", (aviso_prueba,)
            ).fetchone()
        revisar(
            est_r == "pendiente" and int_r == 1 and mid_r == mid_esperado,
            "el rescate de un envío colgado conserva su intento y su Message-ID",
        )
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE flujo_avisos SET proximo_intento_en = now() WHERE id = %s", (aviso_prueba,))
        FakeHTTPS.respuestas.append((200, {"id": "re_rescatado"}))
        despacho = flujo.despachar_avisos(DSN, limite=100)
        peticion_rescate = FakeHTTPS.peticiones[-1]
        with psycopg.connect(DSN) as con:
            prov_r, mid_r2 = con.execute(
                "SELECT proveedor_id, mensaje_id FROM flujo_avisos WHERE id = %s", (aviso_prueba,)
            ).fetchone()
        revisar(
            despacho["enviados"] == 1
            and peticion_rescate["cabeceras"].get("idempotency-key") == mid_esperado
            and peticion_rescate["cuerpo"].get("reply_to") == "auditoria@empresa-prueba.mx"
            and prov_r == "re_rescatado" and mid_r2 == mid_esperado,
            "el reenvío rescatado usa el mismo Message-ID/Idempotency-Key y guarda el id del proveedor",
        )

        entorno_previo = {
            clave: os.environ.get(clave)
            for clave in ("AUDITORIA_CORREO_PROVEEDOR", "AUDITORIA_RESEND_API_KEY", "AUDITORIA_CORREO_REMITENTE", "AUDITORIA_CORREO_PERMITIR_GLOBAL")
        }
        try:
            os.environ.pop("AUDITORIA_CORREO_PERMITIR_GLOBAL", None)
            os.environ["AUDITORIA_CORREO_PROVEEDOR"] = "resend"
            os.environ["AUDITORIA_RESEND_API_KEY"] = "re_env_prueba"
            os.environ["AUDITORIA_CORREO_REMITENTE"] = "auditoria@empresa-prueba.mx"
            cfg_entorno = flujo._config_entorno()
            revisar(
                cfg_entorno is not None
                and cfg_entorno["proveedor"] == "resend"
                and cfg_entorno["password"] == "re_env_prueba"
                and cfg_entorno["host"] == "api.resend.com",
                "las variables de entorno también configuran Resend por HTTPS",
            )
            with psycopg.connect(DSN) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_b,))
                cfg_sin_bandera = flujo.leer_config_correo(con, empresa_b)
            revisar(cfg_sin_bandera is None, "sin bandera explícita una empresa sin configuración no hereda la cuenta global del entorno")
            os.environ["AUDITORIA_CORREO_PERMITIR_GLOBAL"] = "1"
            with psycopg.connect(DSN) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_b,))
                cfg_con_bandera = flujo.leer_config_correo(con, empresa_b)
            revisar(
                cfg_con_bandera is not None and cfg_con_bandera.get("origen") == "entorno" and cfg_con_bandera.get("proveedor") == "resend",
                "con AUDITORIA_CORREO_PERMITIR_GLOBAL=1 se habilita el respaldo global de forma explícita",
            )
        finally:
            for clave, valor in entorno_previo.items():
                if valor is None:
                    os.environ.pop(clave, None)
                else:
                    os.environ[clave] = valor

        print("Reimportación sin avisos duplicados y fallo de preparación")
        with psycopg.connect(DSN, autocommit=True) as con:
            avisos_antes = con.execute("SELECT count(*) FROM flujo_avisos WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
        subir(token_admin, "01_pue_correcta.xml")
        p_dup = worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(
            p_dup is not None and p_dup["estado"] == "terminado" and p_dup["resultado"]["avisos_creados"] == 0,
            "reimportar la misma factura no crea avisos duplicados",
        )
        with psycopg.connect(DSN, autocommit=True) as con:
            avisos_despues = con.execute("SELECT count(*) FROM flujo_avisos WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
        revisar(avisos_despues == avisos_antes, "la bandeja conserva un solo aviso vigente por factura y responsable")

        # Un error al preparar el envío también cuenta intentos y termina en fallido.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE flujo_correo_config SET password_cifrado = 'sobre-corrupto' WHERE tenant_id = %s",
                (empresa_a,),
            )
            aviso_id = con.execute(
                """
                UPDATE flujo_avisos SET estado = 'pendiente', intentos = 4, proximo_intento_en = now(),
                       reclamado_en = NULL, actualizado_en = now()
                 WHERE id = (SELECT min(id) FROM flujo_avisos WHERE tenant_id = %s)
                RETURNING id
                """,
                (empresa_a,),
            ).fetchone()[0]
        despacho = flujo.despachar_avisos(DSN, limite=100)
        with psycopg.connect(DSN, autocommit=True) as con:
            fila_fallo = con.execute(
                "SELECT estado, intentos, ultimo_error FROM flujo_avisos WHERE id = %s", (aviso_id,)
            ).fetchone()
        revisar(
            despacho["fallidos"] == 1 and fila_fallo[0] == "fallido" and fila_fallo[1] == 5,
            "un fallo al preparar el envío cuenta intentos y pasa a fallido al llegar al máximo",
        )
        revisar("No se pudo preparar el envío" in (fila_fallo[2] or ""), "el fallo de preparación deja un motivo visible sin credenciales")
    finally:
        flujo.smtplib.SMTP = originales["SMTP"]
        flujo.smtplib.SMTP_SSL = originales["SMTP_SSL"]
        flujo._abrir_https = original_abrir_https
        flujo.red_segura.resolver_direcciones = resolver_real
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de flujo pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
