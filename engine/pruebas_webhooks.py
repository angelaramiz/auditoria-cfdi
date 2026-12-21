"""Pruebas de webhooks de salida (M4): firma, API, cola, reintentos y aislamiento.

Nivel 1 (sin base): firma HMAC-SHA256 y validación anti-SSRF de URLs.
Nivel 2 (PostgreSQL + worker + servidor HTTP local): alta/edición/borrado de
webhooks, secreto cifrado y mostrado una sola vez, entrega firmada al auditar
una factura, deduplicación, fallos transitorios con Retry-After, fallos
permanentes, máximo de intentos, webhook inactivo, prueba manual, reintento
manual, recuperación de entregas atascadas y aislamiento entre empresas.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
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


def probar_unidad() -> None:
    import red_segura
    import webhooks

    print("Firma y validación de URL")
    firma = webhooks.firmar("whsec_prueba", "1700000000", b'{"a":1}')
    esperada = "sha256=" + hmac.new(b"whsec_prueba", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    revisar(firma == esperada, "la firma HMAC-SHA256 cubre timestamp y cuerpo")
    revisar(webhooks.firmar("otro", "1700000000", b'{"a":1}') != firma, "otro secreto produce otra firma")
    revisar(webhooks.url_para_bitacora("https://erp.mx/hook?token=secreto#x") == "https://erp.mx/hook", "la URL para bitácora quita query y fragmento")

    original = red_segura.resolver_direcciones

    def resolver(host, puerto, *, permitir_local=None):
        if host == "erp.ejemplo.mx":
            return ["93.184.216.34"]
        if host == "interno.ejemplo.mx":
            return ["10.0.0.5"]
        return original(host, puerto, permitir_local=permitir_local)

    red_segura.resolver_direcciones = resolver
    previo = os.environ.get("AUDITORIA_PERMITIR_RED_LOCAL")
    try:
        os.environ.pop("AUDITORIA_PERMITIR_RED_LOCAL", None)
        revisar(webhooks.validar_url("https://erp.ejemplo.mx/webhook") == "https://erp.ejemplo.mx/webhook", "acepta un webhook HTTPS público")
        for url, motivo in (
            ("http://erp.ejemplo.mx/webhook", "HTTP remoto"),
            ("ftp://erp.ejemplo.mx/webhook", "esquema distinto de http(s)"),
            ("https://usuario:clave@erp.ejemplo.mx/webhook", "credenciales en la URL"),
            ("https://10.0.0.5/webhook", "IP privada"),
            ("https://127.0.0.1:9443/webhook", "loopback sin sandbox"),
        ):
            try:
                webhooks.validar_url(url)
                revisar(False, f"rechaza URL de webhook con {motivo}")
            except webhooks.ErrorWebhooks as error:
                revisar(error.status == 400, f"rechaza URL de webhook con {motivo}")
        os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"
        revisar(
            webhooks.validar_url("http://127.0.0.1:9443/webhook").startswith("http://127.0.0.1:9443/"),
            "con sandbox local explícito acepta loopback para pruebas",
        )
    finally:
        red_segura.resolver_direcciones = original
        if previo is None:
            os.environ.pop("AUDITORIA_PERMITIR_RED_LOCAL", None)
        else:
            os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = previo

    print("Clasificación de respuestas")
    revisar(webhooks._permanente(400) and webhooks._permanente(401) and webhooks._permanente(404) and webhooks._permanente(422), "4xx de configuración o credenciales son fallos permanentes")
    revisar(not webhooks._permanente(408) and not webhooks._permanente(425) and not webhooks._permanente(429), "408, 425 y 429 son transitorios")
    revisar(not webhooks._permanente(500) and not webhooks._permanente(503), "5xx son transitorios")
    revisar(webhooks._permanente(302), "una redirección no se sigue y se trata como fallo permanente")
    revisar(webhooks._retry_after_segundos({"retry-after": "120"}) == 120, "lee Retry-After en segundos")
    revisar(webhooks._retry_after_segundos({"retry-after": "99999999"}) == webhooks.RETRY_AFTER_MAX_SEG, "Retry-After se limita a 24 horas")
    revisar(webhooks._espera_reintento(1, None) == 60 and webhooks._espera_reintento(2, None) == 120, "la espera exponencial arranca en 60 s y duplica")

    print("Eventos por webhook")
    revisar(
        webhooks._normalizar_eventos(None, por_omision=list(webhooks.EVENTOS_VALIDOS)) == list(webhooks.EVENTOS_VALIDOS),
        "sin eventos explícitos el webhook nuevo se suscribe a los cuatro eventos",
    )
    revisar(
        webhooks._normalizar_eventos(["factura.estatus_cambio", "factura.auditada", "factura.auditada"]) == ["factura.estatus_cambio", "factura.auditada"],
        "normaliza eventos sin repetidos",
    )
    for malo, motivo in (([], "lista vacía"), (["otro.evento"], "evento desconocido"), ("factura.auditada", "no es lista")):
        try:
            webhooks._normalizar_eventos(malo)
            revisar(False, f"rechaza eventos de webhook con {motivo}")
        except webhooks.ErrorWebhooks as error:
            revisar(error.status == 400, f"rechaza eventos de webhook con {motivo}")


def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de webhooks.")
        raise SystemExit(2)
    tmp = tempfile.mkdtemp(prefix="auditoria_webhooks_")
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = tmp
    os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"
    os.environ["AUDITORIA_SERVICIO"] = "auditoria"
    sys.path.insert(0, str(RAIZ / "engine"))

    import psycopg
    from psycopg.rows import dict_row
    from fastapi.testclient import TestClient

    import api_cli
    import webhooks
    import worker
    from api import aplicacion

    RFC_A = "GHA180912Q34"
    RFC_B = "TST260404BB2"
    PWD = "Clave-Webhooks-2026"
    UUID1 = "11111111-1111-1111-1111-111111111111"
    cliente = TestClient(aplicacion)

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))

    def login(empresa: str, email: str) -> str:
        r = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
        assert r.status_code == 201, r.text
        return r.json()["token"]

    def subir(token: str, nombre: str, datos: bytes):
        return cliente.post("/api/v1/archivos", files={"archivo": (nombre, datos, "application/xml")}, headers=cab(token))

    class ServidorWebhook:
        def __init__(self) -> None:
            self.recibidas: list[dict] = []
            self.respuestas: deque = deque()
            servidor = self

            class Manejador(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    largo = int(self.headers.get("Content-Length") or 0)
                    cuerpo = self.rfile.read(largo)
                    servidor.recibidas.append(
                        {
                            "ruta": self.path,
                            "cabeceras": {k.lower(): v for k, v in self.headers.items()},
                            "cuerpo": cuerpo,
                        }
                    )
                    if servidor.respuestas:
                        codigo, cabeceras, respuesta = servidor.respuestas.popleft()
                    else:
                        codigo, cabeceras, respuesta = 200, {}, b'{"ok":true}'
                    self.send_response(codigo)
                    for clave, valor in cabeceras.items():
                        self.send_header(clave, valor)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(respuesta)))
                    self.end_headers()
                    self.wfile.write(respuesta)

                def log_message(self, *_args):
                    return

            self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
            self.puerto = self.httpd.server_address[1]
            self.hilo = threading.Thread(target=self.httpd.serve_forever, daemon=True)
            self.hilo.start()

        @property
        def url(self) -> str:
            return f"http://127.0.0.1:{self.puerto}/hook"

        def responder(self, codigo: int, cabeceras: dict | None = None, cuerpo: bytes = b"{}") -> None:
            self.respuestas.append((codigo, cabeceras or {}, cuerpo))

        def cerrar(self) -> None:
            self.httpd.shutdown()
            self.httpd.server_close()

    def entregas_db(webhook_id: str | None = None) -> list[dict]:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            if webhook_id:
                return [dict(f) for f in con.execute("SELECT * FROM webhook_entregas WHERE webhook_id = %s ORDER BY creado_en", (webhook_id,)).fetchall()]
            return [dict(f) for f in con.execute("SELECT * FROM webhook_entregas ORDER BY creado_en").fetchall()]

    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    empresa_a = api_cli.crear_empresa("Webhooks Alfa", RFC_A)
    empresa_b = api_cli.crear_empresa("Webhooks Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin@webhook.mx", "Admin Webhooks", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal@webhook.mx", "Fiscal Webhooks", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "captura@webhook.mx", "Captura Webhooks", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bwebhook.mx", "Admin Beta", "administrador", PWD)
    tok_admin = login(RFC_A, "admin@webhook.mx")
    tok_fiscal = login(RFC_A, "fiscal@webhook.mx")
    tok_captura = login(RFC_A, "captura@webhook.mx")
    tok_b = login(RFC_B, "admin@bwebhook.mx")

    servidor = ServidorWebhook()
    servidor_b = ServidorWebhook()
    try:
        print("Configuración de webhooks")
        revisar(cliente.get("/api/v1/webhooks", headers=cab(tok_captura)).status_code == 403, "un capturista no ve los webhooks")
        revisar(cliente.post("/api/v1/webhooks", json={"url": servidor.url}, headers=cab(tok_captura)).status_code == 403, "un capturista no crea webhooks")
        revisar(cliente.post("/api/v1/webhooks", json={"url": "ftp://erp.mx/hook"}, headers=cab(tok_admin)).status_code == 400, "rechaza una URL con esquema distinto de http(s)")
        revisar(cliente.post("/api/v1/webhooks", json={"url": "https://10.0.0.5/hook"}, headers=cab(tok_admin)).status_code == 400, "rechaza una URL que apunta a una IP privada")
        r_crear = cliente.post("/api/v1/webhooks", json={"url": servidor.url, "descripcion": "ERP de pruebas"}, headers=cab(tok_admin))
        revisar(r_crear.status_code == 201 and r_crear.json()["webhook"]["id"] and r_crear.json()["webhook"]["activo"] is True, "el administrador registra un webhook")
        revisar(r_crear.json()["webhook"]["eventos"] == list(webhooks.EVENTOS_VALIDOS), "un webhook nuevo nace suscrito a los cuatro eventos")
        revisar(cliente.post("/api/v1/webhooks", json={"url": servidor.url + "?x=1", "eventos": []}, headers=cab(tok_admin)).status_code == 400, "rechaza un webhook sin eventos")
        revisar(cliente.post("/api/v1/webhooks", json={"url": servidor.url + "?x=2", "eventos": ["otro.evento"]}, headers=cab(tok_admin)).status_code == 400, "rechaza un webhook con evento desconocido")
        webhook_id = r_crear.json()["webhook"]["id"]
        secreto_1 = r_crear.json()["secreto"]
        revisar(secreto_1.startswith("whsec_") and len(secreto_1) > 40 and "una sola vez" in r_crear.json()["aviso"], "el secreto se devuelve una sola vez con el aviso")
        with psycopg.connect(dsn) as con:
            cifrado = con.execute("SELECT secreto_cifrado FROM webhooks_salida WHERE id = %s", (webhook_id,)).fetchone()[0]
        revisar(cifrado.startswith("pqc1:") and secreto_1 not in cifrado, "el secreto queda cifrado en sobre híbrido y nunca en claro")
        r_lista = cliente.get("/api/v1/webhooks", headers=cab(tok_fiscal))
        revisar(r_lista.status_code == 200 and len(r_lista.json()["webhooks"]) == 1 and secreto_1 not in r_lista.text, "la lista muestra el webhook sin filtrar el secreto")
        r_patch = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"descripcion": "ERP producción", "activo": False}, headers=cab(tok_fiscal))
        revisar(r_patch.status_code == 200 and r_patch.json()["webhook"]["activo"] is False and r_patch.json()["webhook"]["descripcion"] == "ERP producción" and "secreto" not in r_patch.json(), "se edita descripción y estado sin rotar el secreto")
        r_on = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"activo": True}, headers=cab(tok_fiscal))
        revisar(r_on.status_code == 200 and r_on.json()["webhook"]["activo"] is True and r_on.json()["webhook"]["eventos"] == list(webhooks.EVENTOS_VALIDOS), "se reactiva el webhook sin perder sus eventos")
        r_solo_aud = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"eventos": ["factura.auditada"]}, headers=cab(tok_admin))
        revisar(r_solo_aud.status_code == 200 and r_solo_aud.json()["webhook"]["eventos"] == ["factura.auditada"], "se editan los eventos de un webhook")
        revisar(cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"eventos": []}, headers=cab(tok_admin)).status_code == 400, "un PATCH con lista de eventos vacía se rechaza")
        revisar(cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"eventos": ["otro.evento"]}, headers=cab(tok_admin)).status_code == 400, "un PATCH con evento desconocido se rechaza")
        r_ambos = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"eventos": list(webhooks.EVENTOS_VALIDOS)}, headers=cab(tok_admin))
        revisar(r_ambos.status_code == 200 and r_ambos.json()["webhook"]["eventos"] == list(webhooks.EVENTOS_VALIDOS), "el webhook vuelve a quedar suscrito a los cuatro eventos")
        r_patch_vacio = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={}, headers=cab(tok_admin))
        revisar(r_patch_vacio.status_code == 400, "un PATCH sin cambios se rechaza")
        r_url = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"url": servidor.url + "?version=2"}, headers=cab(tok_admin))
        revisar(r_url.status_code == 200 and r_url.json().get("secreto") and r_url.json()["secreto"] != secreto_1, "cambiar la URL rota el secreto y lo muestra una sola vez")
        secreto = r_url.json()["secreto"]
        with psycopg.connect(dsn) as con:
            fila = con.execute("SELECT url, secreto_cifrado FROM webhooks_salida WHERE id = %s", (webhook_id,)).fetchone()
        revisar(fila[0].endswith("?version=2") and secreto not in fila[1], "la URL nueva se guarda y el secreto nuevo queda cifrado")
        eventos_bitacora = cliente.get("/api/v1/bitacora", params={"limite": 100}, headers=cab(tok_admin)).json()["eventos"]
        eventos = [e["evento"] for e in eventos_bitacora]
        revisar("webhook_creado" in eventos and "webhook_actualizado" in eventos and "webhook_secreto_rotado" in eventos, "la bitácora registra alta, edición y rotación del secreto")
        revisar(all("version=2" not in json.dumps(e.get("detalle") or {}) for e in eventos_bitacora), "la bitácora no guarda la query de la URL del webhook")

        print("Entrega firmada al auditar una factura")
        xml1 = (FIX / "01_pue_correcta.xml").read_bytes()
        r_sub = subir(tok_admin, "01_pue_correcta.xml", xml1)
        revisar(r_sub.status_code == 202, "el administrador sube un XML")
        procesados = worker.procesar_todos(tenant_id=str(empresa_a))
        revisar(len(procesados) == 1 and procesados[0]["estado"] == "terminado", "el worker procesa el XML")
        resultado = procesados[0]["resultado"]
        revisar(resultado.get("webhooks_encolados") == 1, "la auditoría de la factura encola una entrega de webhook")
        pendientes = entregas_db(webhook_id)
        revisar(len(pendientes) == 1 and pendientes[0]["estado"] == "pendiente" and pendientes[0]["intentos"] == 0, "la entrega nace pendiente y sin intentos")
        entrega = pendientes[0]
        payload_db = entrega["payload"]
        revisar(
            payload_db["evento"] == "factura.auditada" and payload_db["datos"]["uuid_cfdi"] == UUID1
            and payload_db["empresa"]["rfc"] == RFC_A and payload_db["datos"]["estado_auditoria"] in ("LISTO", "EXCEPCION", "listo", "excepcion"),
            "el payload guarda evento, empresa, UUID y resultado de la auditoría",
        )

        enviados = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        revisar(enviados["enviados"] == 1 and enviados["fallidos"] == 0, "el despachador entrega el webhook")
        revisar(len(servidor.recibidas) == 1, "el servidor local recibe exactamente una petición")
        peticion = servidor.recibidas[-1]
        cabeceras = peticion["cabeceras"]
        timestamp = cabeceras.get("x-auditoria-timestamp", "")
        firma_esperada = "sha256=" + hmac.new(secreto.encode("utf-8"), timestamp.encode("ascii") + b"." + peticion["cuerpo"], hashlib.sha256).hexdigest()
        revisar(
            peticion["ruta"] == "/hook?version=2" and cabeceras.get("x-auditoria-evento") == "factura.auditada"
            and cabeceras.get("x-auditoria-entrega") == str(entrega["id"]) and timestamp.isdigit(),
            "la petición lleva evento, entrega, timestamp y la ruta configurada",
        )
        revisar(cabeceras.get("x-auditoria-firma") == firma_esperada, "la firma HMAC-SHA256 verifica con el secreto del webhook sobre timestamp.cuerpo")
        recibido = json.loads(peticion["cuerpo"].decode("utf-8"))
        revisar(recibido["entrega_id"] == str(entrega["id"]) and recibido["datos"]["uuid_cfdi"] == UUID1 and recibido["empresa"]["rfc"] == RFC_A, "el cuerpo firmado trae la factura auditada y su empresa")
        revisar(isinstance(recibido["datos"].get("hallazgos"), list) and isinstance(recibido["datos"].get("bloqueos"), int), "el payload incluye hallazgos, bloqueos y alertas")
        fila = entregas_db(webhook_id)[0]
        revisar(fila["estado"] == "enviado" and fila["intentos"] == 1 and fila["ultimo_codigo_http"] == 200 and fila["enviado_en"] is not None, "la entrega queda enviada con su código HTTP")
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            w = con.execute("SELECT ultimo_envio_en, ultimo_codigo_http, ultimo_error FROM webhooks_salida WHERE id = %s", (webhook_id,)).fetchone()
        revisar(w["ultimo_envio_en"] is not None and w["ultimo_codigo_http"] == 200 and w["ultimo_error"] is None, "el webhook guarda su último envío exitoso")
        r_entregas = cliente.get(f"/api/v1/webhooks/{webhook_id}/entregas", headers=cab(tok_fiscal))
        revisar(r_entregas.status_code == 200 and len(r_entregas.json()["entregas"]) == 1 and r_entregas.json()["entregas"][0]["estado"] == "enviado", "la API muestra las últimas entregas con su estado")

        print("Deduplicación por resultado")
        r_sub2 = subir(tok_admin, "01_pue_correcta.xml", xml1)
        revisar(r_sub2.status_code == 202, "se vuelve a subir el mismo XML")
        procesados2 = worker.procesar_todos(tenant_id=str(empresa_a))
        if procesados2:
            revisar(procesados2[0]["resultado"].get("webhooks_encolados") == 0, "reimportar la misma factura con el mismo resultado no encola otro webhook")
        revisar(len(entregas_db(webhook_id)) == 1, "sigue habiendo una sola entrega para la factura reimportada")

        print("Fallos transitorios, Retry-After y fallo permanente")
        xml3 = (FIX / "03_exento.xml").read_bytes()
        revisar(subir(tok_admin, "03_exento.xml", xml3).status_code == 202, "se sube una segunda factura")
        worker.procesar_todos(tenant_id=str(empresa_a))
        segunda = [e for e in entregas_db(webhook_id) if e["estado"] == "pendiente" and e["payload"]["datos"]["uuid_cfdi"] != UUID1][0]
        servidor.responder(500)
        servidor.responder(429, {"Retry-After": "120"})
        servidor.responder(400)
        t0 = datetime.now(timezone.utc)
        r1 = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=t0)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == segunda["id"])
        espera_1 = (fila["proximo_intento_en"] - t0).total_seconds()
        revisar(r1["reintentados"] == 1 and fila["estado"] == "pendiente" and fila["intentos"] == 1 and fila["ultimo_codigo_http"] == 500, "un 500 deja la entrega pendiente para reintento")
        revisar(55 <= espera_1 <= 65, "la primera espera es de 60 segundos")
        r_antes = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=t0 + timedelta(seconds=30))
        revisar(r_antes["revisadas"] == 0, "no se reintenta antes de la hora programada")
        t2 = t0 + timedelta(seconds=61)
        r2 = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=t2)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == segunda["id"])
        espera_2 = (fila["proximo_intento_en"] - t2).total_seconds()
        revisar(r2["reintentados"] == 1 and fila["estado"] == "pendiente" and fila["intentos"] == 2 and fila["ultimo_codigo_http"] == 429, "un 429 se reintenta")
        revisar(115 <= espera_2 <= 125, "el reintento respeta Retry-After de 120 segundos")
        t3 = t2 + timedelta(seconds=121)
        r3 = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=t3)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == segunda["id"])
        revisar(r3["fallidos"] == 1 and fila["estado"] == "fallido" and fila["intentos"] == 3 and fila["ultimo_codigo_http"] == 400 and "400" in (fila["ultimo_error"] or ""), "un 400 pasa la entrega a fallido sin reintentar")
        r_nunca = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=t3 + timedelta(hours=2))
        revisar(r_nunca["revisadas"] == 0, "una entrega fallida no se vuelve a reclamar sola")

        print("Reintento manual")
        revisar(cliente.post(f"/api/v1/webhooks/entregas/{segunda['id']}/reintentar", headers=cab(tok_captura)).status_code == 403, "un capturista no reintenta entregas")
        r_re = cliente.post(f"/api/v1/webhooks/entregas/{segunda['id']}/reintentar", headers=cab(tok_fiscal))
        revisar(r_re.status_code == 200 and r_re.json()["entrega"]["estado"] == "pendiente" and r_re.json()["entrega"]["intentos"] == 0, "el reintento manual devuelve la entrega a pendiente")
        servidor.responder(200)
        r4 = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == segunda["id"])
        revisar(r4["enviados"] == 1 and fila["estado"] == "enviado", "la entrega reintentada se envía y queda enviada")
        revisar(cliente.post(f"/api/v1/webhooks/entregas/{segunda['id']}/reintentar", headers=cab(tok_fiscal)).status_code == 409, "una entrega ya enviada no se reintenta")
        revisar(cliente.post("/api/v1/webhooks/entregas/00000000-0000-0000-0000-000000000000/reintentar", headers=cab(tok_fiscal)).status_code == 404, "una entrega inexistente da 404")

        print("Máximo de intentos")
        os.environ["AUDITORIA_WEBHOOK_MAX_INTENTOS"] = "2"
        os.environ["AUDITORIA_WEBHOOK_REINTENTO_SEG"] = "5"
        try:
            xml4 = (FIX / "04_retenciones_honorarios.xml").read_bytes()
            subir(tok_admin, "04_retenciones_honorarios.xml", xml4)
            worker.procesar_todos(tenant_id=str(empresa_a))
            cuarta = [e for e in entregas_db(webhook_id) if e["estado"] == "pendiente"][0]
            servidor.responder(503)
            servidor.responder(503)
            ta = datetime.now(timezone.utc)
            ra = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=ta)
            rb = webhooks.despachar_webhooks(dsn=dsn, limite=50, ahora=ta + timedelta(seconds=6))
            fila = next(e for e in entregas_db(webhook_id) if e["id"] == cuarta["id"])
            revisar(ra["reintentados"] == 1 and rb["fallidos"] == 1 and fila["estado"] == "fallido" and fila["intentos"] == 2 and "máximo de 2" in (fila["ultimo_error"] or ""), "al agotar el máximo de intentos la entrega queda fallida")
        finally:
            os.environ.pop("AUDITORIA_WEBHOOK_MAX_INTENTOS", None)
            os.environ.pop("AUDITORIA_WEBHOOK_REINTENTO_SEG", None)

        print("Webhook inactivo y prueba manual")
        xml5 = (FIX / "05_usd_sin_tipo_cambio.xml").read_bytes()
        subir(tok_admin, "05_usd_sin_tipo_cambio.xml", xml5)
        worker.procesar_todos(tenant_id=str(empresa_a))
        quinta = [e for e in entregas_db(webhook_id) if e["estado"] == "pendiente"][0]
        cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"activo": False}, headers=cab(tok_admin))
        recibidas_antes = len(servidor.recibidas)
        r_omit = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == quinta["id"])
        revisar(r_omit["omitidos"] == 1 and fila["estado"] == "omitido" and len(servidor.recibidas) == recibidas_antes, "con el webhook inactivo la entrega queda omitida y no se envía")
        cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"activo": True}, headers=cab(tok_admin))

        servidor.responder(200)
        r_prueba = cliente.post(f"/api/v1/webhooks/{webhook_id}/probar", headers=cab(tok_admin))
        peticion = servidor.recibidas[-1]
        ts = peticion["cabeceras"].get("x-auditoria-timestamp", "")
        firma = "sha256=" + hmac.new(secreto.encode("utf-8"), ts.encode("ascii") + b"." + peticion["cuerpo"], hashlib.sha256).hexdigest()
        revisar(r_prueba.status_code == 200 and r_prueba.json()["ok"] is True and r_prueba.json()["codigo_http"] == 200, "probar envía un webhook de prueba y reporta éxito")
        revisar(peticion["cabeceras"].get("x-auditoria-evento") == "webhook.prueba" and peticion["cabeceras"].get("x-auditoria-firma") == firma, "la prueba va firmada con el secreto vigente")
        servidor.responder(500)
        r_prueba_mal = cliente.post(f"/api/v1/webhooks/{webhook_id}/probar", headers=cab(tok_admin))
        revisar(r_prueba_mal.status_code == 200 and r_prueba_mal.json()["ok"] is False and r_prueba_mal.json()["codigo_http"] == 500, "probar informa el código cuando el destino falla")

        print("Recuperación de entrega atascada")
        xml6 = (FIX / "06_nota_credito_sin_relacion.xml").read_bytes()
        subir(tok_admin, "06_nota_credito_sin_relacion.xml", xml6)
        worker.procesar_todos(tenant_id=str(empresa_a))
        sexta = [e for e in entregas_db(webhook_id) if e["estado"] == "pendiente"][0]
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE webhook_entregas SET estado = 'enviando', reclamado_en = now() - interval '20 minutes', intentos = 1 WHERE id = %s",
                (sexta["id"],),
            )
        servidor.responder(200)
        r_rec = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        fila = next(e for e in entregas_db(webhook_id) if e["id"] == sexta["id"])
        revisar(r_rec["enviados"] == 1 and fila["estado"] == "enviado" and fila["intentos"] == 2, "una entrega atascada en enviando se recupera y se entrega")

        print("Evento factura.estatus_cambio")
        r_solo = cliente.post(
            "/api/v1/webhooks",
            json={"url": servidor.url + "?solo=1", "descripcion": "Solo auditorías", "eventos": ["factura.auditada"]},
            headers=cab(tok_admin),
        )
        revisar(r_solo.status_code == 201 and r_solo.json()["webhook"]["eventos"] == ["factura.auditada"], "se crea un webhook suscrito solo a factura.auditada")
        webhook_solo = r_solo.json()["webhook"]["id"]
        pac_dir = pathlib.Path(tmp) / "pac"
        pac_dir.mkdir(parents=True, exist_ok=True)
        previos_pac = {k: os.environ.get(k) for k in ("AUDITORIA_PAC_MODO", "AUDITORIA_PAC_SIMULADO_DIR")}
        os.environ["AUDITORIA_PAC_MODO"] = "simulado"
        os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pac_dir)
        try:
            (pac_dir / "estatus.json").write_text(json.dumps({UUID1: "cancelado"}), encoding="utf-8")
            r_sat = cliente.post(f"/api/v1/sat/estatus/{UUID1}", headers=cab(tok_admin))
            revisar(
                r_sat.status_code == 200 and r_sat.json()["estado"] == "cancelado"
                and r_sat.json()["estatus_factura"] == "cancelada" and r_sat.json()["estado_anterior"] == "vigente",
                "la consulta de estatus con el PAC simulado marca la factura como cancelada",
            )
            estatus_entregas = [e for e in entregas_db(webhook_id) if e["evento"] == "factura.estatus_cambio"]
            revisar(len(estatus_entregas) == 1 and estatus_entregas[0]["estado"] == "pendiente", "el cambio de estatus encola una entrega factura.estatus_cambio en el webhook suscrito")
            datos_estatus = estatus_entregas[0]["payload"]["datos"]
            revisar(
                estatus_entregas[0]["payload"]["evento"] == "factura.estatus_cambio"
                and datos_estatus["uuid_cfdi"] == UUID1 and datos_estatus["estatus_anterior"] == "vigente"
                and datos_estatus["estatus_nuevo"] == "cancelada" and datos_estatus["estado_sat"] == "cancelado"
                and datos_estatus["codigo"] == "SAT-CANCELADO" and datos_estatus["consulta_id"],
                "el payload del estatus trae UUID, estatus anterior y nuevo, estado SAT, código y consulta",
            )
            revisar(entregas_db(webhook_solo) == [], "el webhook suscrito solo a auditorías no recibe el cambio de estatus")
            servidor.responder(200)
            r_env = webhooks.despachar_webhooks(dsn=dsn, limite=50)
            peticion = servidor.recibidas[-1]
            ts_e = peticion["cabeceras"].get("x-auditoria-timestamp", "")
            firma_e = "sha256=" + hmac.new(secreto.encode("utf-8"), ts_e.encode("ascii") + b"." + peticion["cuerpo"], hashlib.sha256).hexdigest()
            recibido_e = json.loads(peticion["cuerpo"].decode("utf-8"))
            revisar(
                r_env["enviados"] == 1 and peticion["cabeceras"].get("x-auditoria-evento") == "factura.estatus_cambio"
                and peticion["cabeceras"].get("x-auditoria-firma") == firma_e and recibido_e["datos"]["estatus_nuevo"] == "cancelada",
                "la entrega del cambio de estatus llega firmada con HMAC-SHA256",
            )
            r_sat2 = cliente.post(f"/api/v1/sat/estatus/{UUID1}", headers=cab(tok_admin))
            revisar(r_sat2.status_code == 200 and len([e for e in entregas_db(webhook_id) if e["evento"] == "factura.estatus_cambio"]) == 1, "consultar otra vez el mismo estatus no encola otro aviso")
            (pac_dir / "estatus.json").write_text(json.dumps({UUID1: "vigente"}), encoding="utf-8")
            r_sat3 = cliente.post(f"/api/v1/sat/estatus/{UUID1}", headers=cab(tok_admin))
            estatus_entregas = [e for e in entregas_db(webhook_id) if e["evento"] == "factura.estatus_cambio"]
            revisar(r_sat3.status_code == 200 and r_sat3.json()["estatus_factura"] == "vigente" and len(estatus_entregas) == 2, "un cambio posterior de estatus vuelve a encolar el aviso")
            servidor.responder(200)
            r_env2 = webhooks.despachar_webhooks(dsn=dsn, limite=50)
            revisar(r_env2["enviados"] == 1 and json.loads(servidor.recibidas[-1]["cuerpo"])["datos"]["estatus_nuevo"] == "vigente", "la segunda entrega de estatus también se envía firmada")
        finally:
            for clave, valor in previos_pac.items():
                if valor is None:
                    os.environ.pop(clave, None)
                else:
                    os.environ[clave] = valor
        revisar(cliente.delete(f"/api/v1/webhooks/{webhook_solo}", headers=cab(tok_admin)).status_code == 200, "se elimina el webhook auxiliar")

        print("Eventos factura.conciliada y complemento_pago.registrado")
        import banco

        r_todos = cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"eventos": list(webhooks.EVENTOS_VALIDOS)}, headers=cab(tok_admin))
        revisar(r_todos.status_code == 200 and r_todos.json()["webhook"]["eventos"] == list(webhooks.EVENTOS_VALIDOS), "el webhook principal queda suscrito a los cuatro eventos")
        r_solo2 = cliente.post(
            "/api/v1/webhooks",
            json={"url": servidor.url + "?solo=2", "descripcion": "Solo auditorías 2", "eventos": ["factura.auditada"]},
            headers=cab(tok_admin),
        )
        webhook_solo2 = r_solo2.json()["webhook"]["id"]
        uuid_exento = "33333333-3333-3333-3333-333333333333"
        csv_banco = (
            "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
            ",SALDO ANTERIOR,,,,\"$50,000.00\"\n"
            "20/11/2026,PAGO PROVEEDOR EXENTO,SPEI 001,\"$1,000.00\",,\"$49,000.00\"\n"
        ).encode("utf-8")
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            cuenta = banco.crear_cuenta(con, str(empresa_a), {"banco": "Banco Prueba", "nombre": "Cuenta operativa", "cuenta": "0001234567", "moneda": "MXN"})
            importado = banco.importar_estado(con, str(empresa_a), None, "estado.csv", csv_banco, cuenta["id"])
            con.commit()
        revisar(importado["auto_conciliacion"]["conciliados"] == 1, "el movimiento bancario se concilia automáticamente con la factura exenta")
        eventos_conc = [e for e in entregas_db(webhook_id) if e["evento"] == "factura.conciliada"]
        revisar(
            len(eventos_conc) == 1 and eventos_conc[0]["payload"]["datos"]["uuid_cfdi"] == uuid_exento
            and eventos_conc[0]["payload"]["datos"]["movimiento_id"] and eventos_conc[0]["payload"]["datos"]["origen"] == "automatica",
            "la conciliación encola factura.conciliada con la factura, el movimiento y el origen",
        )
        revisar(
            eventos_conc[0]["payload"]["datos"]["importe"] == "1000.00" and eventos_conc[0]["payload"]["datos"]["moneda"] == "MXN",
            "el payload de conciliación trae importe y moneda del movimiento",
        )
        revisar(entregas_db(webhook_solo2) == [], "el webhook suscrito solo a auditorías no recibe la conciliación")
        servidor.responder(200)
        r_conc = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        revisar(r_conc["enviados"] == 1 and json.loads(servidor.recibidas[-1]["cuerpo"])["evento"] == "factura.conciliada", "la entrega factura.conciliada se envía firmada")

        xml_rep = (FIX / "08_rep_pago.xml").read_bytes()
        revisar(subir(tok_admin, "08_rep_pago.xml", xml_rep).status_code == 202, "se sube un complemento de pago (REP)")
        proc_rep = worker.procesar_todos(tenant_id=str(empresa_a))
        revisar(len(proc_rep) == 1 and proc_rep[0]["estado"] == "terminado", "el worker procesa el REP")
        eventos_rep = [e for e in entregas_db(webhook_id) if e["evento"] == "complemento_pago.registrado"]
        revisar(len(eventos_rep) == 1 and eventos_rep[0]["payload"]["datos"]["uuid_rep"] == eventos_rep[0]["recurso_id"], "el complemento de pago encola complemento_pago.registrado con el UUID del REP")
        datos_rep = eventos_rep[0]["payload"]["datos"]
        revisar(
            datos_rep["monto_total_pagos"] and datos_rep["fecha_pago"] and isinstance(datos_rep["doctos"], list) and len(datos_rep["doctos"]) >= 1
            and datos_rep["doctos"][0]["uuid_factura"],
            "el payload del REP trae monto, fecha de pago y documentos relacionados",
        )
        revisar(entregas_db(webhook_solo2) == [], "el webhook suscrito solo a auditorías no recibe el complemento de pago")
        servidor.responder(200)
        r_rep = webhooks.despachar_webhooks(dsn=dsn, limite=50)
        revisar(r_rep["enviados"] == 1 and json.loads(servidor.recibidas[-1]["cuerpo"])["evento"] == "complemento_pago.registrado", "la entrega del REP se envía firmada")
        subir(tok_admin, "08_rep_pago.xml", xml_rep)
        worker.procesar_todos(tenant_id=str(empresa_a))
        revisar(len([e for e in entregas_db(webhook_id) if e["evento"] == "complemento_pago.registrado"]) == 1, "reimportar el mismo REP con el mismo monto y fecha no repite el aviso")
        revisar(cliente.delete(f"/api/v1/webhooks/{webhook_solo2}", headers=cab(tok_admin)).status_code == 200, "se elimina el segundo webhook auxiliar")

        print("Aislamiento entre empresas")
        r_b = cliente.post("/api/v1/webhooks", json={"url": servidor_b.url, "descripcion": "ERP Beta"}, headers=cab(tok_b))
        revisar(r_b.status_code == 201, "la empresa Beta registra su propio webhook")
        webhook_b = r_b.json()["webhook"]["id"]
        secreto_b = r_b.json()["secreto"]
        revisar(cliente.get("/api/v1/webhooks", headers=cab(tok_admin)).json()["webhooks"][0]["id"] == webhook_id and len(cliente.get("/api/v1/webhooks", headers=cab(tok_b)).json()["webhooks"]) == 1, "cada empresa solo ve sus webhooks")
        revisar(cliente.get(f"/api/v1/webhooks/{webhook_id}/entregas", headers=cab(tok_b)).status_code == 404, "Beta no ve las entregas de Alfa")
        revisar(cliente.patch(f"/api/v1/webhooks/{webhook_id}", json={"activo": False}, headers=cab(tok_b)).status_code == 404, "Beta no edita el webhook de Alfa")
        revisar(cliente.delete(f"/api/v1/webhooks/{webhook_id}", headers=cab(tok_b)).status_code == 404, "Beta no borra el webhook de Alfa")
        recibidas_a_antes = len(servidor.recibidas)
        revisar(subir(tok_b, "01_pue_correcta.xml", xml1).status_code == 202, "Beta sube su propio XML")
        procesados_b = worker.procesar_todos(tenant_id=str(empresa_b))
        revisar(len(procesados_b) == 1 and procesados_b[0]["resultado"].get("webhooks_encolados") == 1, "la factura de Beta encola solo en el webhook de Beta")
        revisar(len(entregas_db(webhook_b)) == 1 and len(servidor_b.recibidas) == 0, "la entrega de Beta queda pendiente para su webhook")
        webhooks.despachar_webhooks(dsn=dsn, limite=50)
        revisar(len(servidor_b.recibidas) == 1 and len(servidor.recibidas) == recibidas_a_antes, "la entrega de Beta llega a su servidor y Alfa no recibe nada de Beta")
        peticion_b = servidor_b.recibidas[-1]
        ts_b = peticion_b["cabeceras"].get("x-auditoria-timestamp", "")
        firma_b = "sha256=" + hmac.new(secreto_b.encode("utf-8"), ts_b.encode("ascii") + b"." + peticion_b["cuerpo"], hashlib.sha256).hexdigest()
        revisar(peticion_b["cabeceras"].get("x-auditoria-firma") == firma_b and json.loads(peticion_b["cuerpo"])["empresa"]["rfc"] == RFC_B, "la entrega de Beta va firmada con su secreto y su empresa")
        listado_b = cliente.get("/api/v1/webhooks", headers=cab(tok_b))
        revisar(secreto_b not in listado_b.text and listado_b.json()["webhooks"][0]["entregas"]["enviadas"] == 1, "Beta ve el resumen de sus entregas sin filtrar el secreto")

        print("Borrado del webhook")
        r_del = cliente.delete(f"/api/v1/webhooks/{webhook_id}", headers=cab(tok_fiscal))
        revisar(r_del.status_code == 200 and r_del.json()["ok"] is True, "el fiscalista borra el webhook de Alfa")
        revisar(cliente.get("/api/v1/webhooks", headers=cab(tok_admin)).json()["webhooks"] == [], "el webhook borrado desaparece de la lista")
        revisar(entregas_db(webhook_id) == [], "las entregas del webhook borrado se eliminan en cascada")
        eventos_final = [e["evento"] for e in cliente.get("/api/v1/bitacora", params={"limite": 300}, headers=cab(tok_admin)).json()["eventos"]]
        revisar("webhook_eliminado" in eventos_final and "webhook_prueba" in eventos_final and "webhook_entrega_reintentada" in eventos_final, "la bitácora registra prueba, reintento manual y borrado del webhook")
    finally:
        servidor.cerrar()
        servidor_b.cerrar()
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    probar_unidad()
    print()
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print("  -", fallo)
        return 1
    print("Todas las pruebas de webhooks pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
