"""Pruebas de integración de canales M4: claves, API, webhook firmado y cuarentena.

    python pruebas_canales.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de canales.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
_TMP = tempfile.mkdtemp(prefix="auditoria_m4_")
os.environ["AUDITORIA_ARCHIVOS"] = _TMP

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import almacen  # noqa: E402
import api_cli  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "GHA180912Q34"
RFC_B = "TST260404BB2"
PWD = "Clave-M4-2026"
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
cliente = TestClient(aplicacion)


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
        con.execute("DELETE FROM cuarentena_canal")


def login(empresa: str, email: str) -> dict:
    return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})


def cuerpo_canal(nombre: str, datos: bytes) -> bytes:
    return json.dumps(
        {"nombre": nombre, "contenido_base64": base64.b64encode(datos).decode("ascii")},
        ensure_ascii=False,
    ).encode("utf-8")


def firmar(clave: str, cuerpo: bytes) -> str:
    secreto = clave.split(".", 1)[1]
    return "sha256=" + hmac.new(secreto.encode("utf-8"), cuerpo, hashlib.sha256).hexdigest()


def enviar(clave: str, cuerpo: bytes, *, ruta: str = "/api/v1/canales/ingesta", firma: str | None = None):
    headers = {"Content-Type": "application/json", "X-Auditoria-Clave": clave}
    if firma is not None:
        headers["X-Auditoria-Firma"] = firma
    return cliente.post(ruta, content=cuerpo, headers=headers)


def main() -> int:
    aplicar_migraciones()
    limpiar()
    print("Preparación")
    empresa_a = api_cli.crear_empresa("Canal Alfa", RFC_A)
    api_cli.crear_empresa("Canal Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin@canal.mx", "Admin Canal", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal@canal.mx", "Fiscal Canal", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bcanal.mx", "Admin Beta", "administrador", PWD)
    tok_admin = login(RFC_A, "admin@canal.mx").json()["token"]
    tok_fiscal = login(RFC_A, "fiscal@canal.mx").json()["token"]
    tok_b = login(RFC_B, "admin@bcanal.mx").json()["token"]
    cab = lambda t: {"Authorization": f"Bearer {t}"}
    xml1 = (FIX / "01_pue_correcta.xml").read_bytes()
    xml2 = (FIX / "02_iva_tasa_invalida.xml").read_bytes()
    xml3 = (FIX / "03_exento.xml").read_bytes()

    try:
        print("Claves de canal")
        revisar(cliente.post("/api/v1/canales/claves", json={"nombre": "x"}, headers=cab(tok_fiscal)).status_code == 403, "un fiscalista no crea claves de canal")
        r_clave = cliente.post("/api/v1/canales/claves", json={"nombre": "ERP contable"}, headers=cab(tok_admin))
        revisar(r_clave.status_code == 201, "el administrador crea una clave de canal")
        datos_clave = r_clave.json()
        clave = datos_clave["clave"]
        clave_id = datos_clave["id"]
        revisar(clave.startswith("ac_") and "." in clave and datos_clave["prefijo"] in clave, "la clave se entrega una sola vez con prefijo")
        with psycopg.connect(DSN) as con:
            guardado = con.execute("SELECT clave_hash, prefijo FROM claves_canal WHERE id = %s", (clave_id,)).fetchone()
        revisar(len(guardado[0]) == 64 and guardado[0] != clave and clave not in guardado[0], "en la base solo queda el SHA-256 de la clave")
        lista = cliente.get("/api/v1/canales/claves", headers=cab(tok_admin)).json()["claves"]
        revisar(len(lista) == 1 and "clave" not in lista[0] and "clave_hash" not in lista[0], "la lista no vuelve a mostrar la clave")
        revisar(cliente.get("/api/v1/canales/claves", headers=cab(tok_b)).json()["claves"] == [], "otra empresa no ve las claves")

        print("Cuarentena por clave y firma")
        r_sin = cliente.post("/api/v1/canales/ingesta", content=b"{}", headers={"Content-Type": "application/json"})
        revisar(r_sin.status_code == 401, "sin clave de canal responde 401")
        cuerpo_malo = cuerpo_canal("01_pue_correcta.xml", xml1)
        r_mala_firma = enviar(clave, cuerpo_malo, ruta="/api/v1/canales/webhook", firma="sha256=" + "0" * 64)
        revisar(r_mala_firma.status_code == 401, "webhook con firma inválida responde 401")
        with psycopg.connect(DSN) as con:
            cuarentena = con.execute("SELECT motivo, tenant_id FROM cuarentena_canal WHERE tenant_id = %s", (empresa_a,)).fetchall()
        revisar(any(fila[0] == "firma_invalida" for fila in cuarentena), "la firma inválida queda en cuarentena de la empresa")
        r_desconocida = enviar("ac_deadbeef.inventada", cuerpo_malo)
        revisar(r_desconocida.status_code == 401, "clave desconocida responde 401")
        with psycopg.connect(DSN) as con:
            huerfana = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id IS NULL").fetchone()[0]
        revisar(huerfana >= 1, "un remitente desconocido queda en cuarentena del operador")
        r_cuarentena = cliente.get("/api/v1/canales/cuarentena", headers=cab(tok_admin))
        revisar(r_cuarentena.status_code == 200 and len(r_cuarentena.json()["cuarentena"]) == 1, "el administrador ve la cuarentena de su empresa")
        revisar(cliente.get("/api/v1/canales/cuarentena", headers=cab(tok_b)).json()["cuarentena"] == [], "otra empresa no ve la cuarentena ajena")

        print("Ingesta por API y deduplicación")
        firma1 = firmar(clave, cuerpo_malo)
        r_api = enviar(clave, cuerpo_malo, firma=firma1)
        revisar(r_api.status_code == 202 and r_api.json()["duplicado"] is False, "la API acepta el XML firmado y lo encola")
        trabajo_id = r_api.json()["trabajo"]["id"]
        revisar(r_api.json()["trabajo"]["origen"] == "api", "el trabajo recuerda su canal de origen")
        r_repe = enviar(clave, cuerpo_malo, firma=firma1)
        revisar(r_repe.status_code == 200 and r_repe.json()["duplicado"] is True, "el mismo XML repetido se detecta como duplicado")
        with psycopg.connect(DSN) as con:
            trabajos = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
        revisar(trabajos == 1, "el duplicado no crea un segundo trabajo")
        res = worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(res is not None and res["estado"] == "terminado", "el worker procesa el trabajo del canal")
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 1, "la factura del canal aparece en la bandeja")

        print("Webhook firmado")
        r_web = enviar(clave, cuerpo_malo, ruta="/api/v1/canales/webhook", firma=firma1)
        revisar(r_web.status_code == 200 and r_web.json()["duplicado"] is True and r_web.json()["via"] in ("trabajo", "importacion"), "el mismo XML por webhook se detecta como duplicado tras procesarse")
        cuerpo2 = cuerpo_canal("02_iva_tasa_invalida.xml", xml2)
        r_web2 = enviar(clave, cuerpo2, ruta="/api/v1/canales/webhook", firma=firmar(clave, cuerpo2))
        revisar(r_web2.status_code == 202 and r_web2.json()["duplicado"] is False, "un XML nuevo entra firmado por webhook")
        worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 2, "el segundo XML queda auditado")
        revisar(enviar(clave, cuerpo2, ruta="/api/v1/canales/webhook", firma=firmar(clave, cuerpo2 + b" ")).status_code == 401, "alterar el cuerpo invalida la firma")

        print("Mismo XML por escritorio y por canal")
        r_desk = cliente.post("/api/v1/archivos", files={"archivo": ("03_exento.xml", xml3, "application/xml")}, headers=cab(tok_admin))
        revisar(r_desk.status_code == 202, "el XML también se sube por la bandeja normal")
        worker.procesar_siguiente(tenant_id=empresa_a)
        cuerpo3 = cuerpo_canal("03_exento.xml", xml3)
        r_canal3 = enviar(clave, cuerpo3, firma=firmar(clave, cuerpo3))
        revisar(r_canal3.status_code == 200 and r_canal3.json()["duplicado"] is True, "el canal detecta el XML ya procesado por escritorio")
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 3, "no se duplica la factura entre canales")
        revisar(worker.procesar_siguiente(tenant_id=empresa_a) is None, "no queda trabajo extra en la cola")

        print("Almacén de originales caído")

        class DepositoCaido:
            def escribir(self, clave: str, contenido: bytes) -> None:
                raise almacen.ErrorAlmacen("sin conexión con el almacén")

            leer = escribir

        def contar_canal() -> tuple:
            with psycopg.connect(DSN) as con:
                return con.execute(
                    "SELECT (SELECT count(*) FROM trabajos WHERE tenant_id = %s), (SELECT count(*) FROM cuarentena_canal)",
                    (empresa_a,),
                ).fetchone()

        xml4 = (FIX / "04_retenciones_honorarios.xml").read_bytes()
        cuerpo4 = cuerpo_canal("nuevo_con_almacen_caido.xml", xml4)
        antes = contar_canal()
        previo = os.environ.get("AUDITORIA_ALMACEN")
        almacen._DEPOSITOS["caido"] = DepositoCaido
        os.environ["AUDITORIA_ALMACEN"] = "caido"
        try:
            r_caido = enviar(clave, cuerpo4, firma=firmar(clave, cuerpo4))
        finally:
            almacen._DEPOSITOS.pop("caido", None)
            if previo is None:
                os.environ.pop("AUDITORIA_ALMACEN", None)
            else:
                os.environ["AUDITORIA_ALMACEN"] = previo
        revisar(r_caido.status_code == 503 and "no se importó nada" in r_caido.json()["detail"], "con el almacén caído el canal responde 503 y lo dice claro")
        revisar("sin conexión" not in r_caido.text, "la respuesta no muestra el detalle interno del almacén")
        revisar(contar_canal() == antes, "no queda trabajo ni cuarentena a medias")

        print("Configuración cifrada")
        config = {
            "host": "imap.ejemplo.mx",
            "usuario": "compras@ejemplo.mx",
            "password": "S3creto-IMAP",
            "carpeta": "Facturas",
            "remitentes_permitidos": ["ejemplo.mx"],
        }
        r_cfg = cliente.put(
            "/api/v1/canales/configuracion",
            json={"tipo": "imap", "nombre": "Buzón compras", "config": config},
            headers=cab(tok_admin),
        )
        revisar(r_cfg.status_code == 200 and r_cfg.json()["configuracion"]["tipo"] == "imap", "guarda la configuración del canal")
        cfg_id = r_cfg.json()["configuracion"]["id"]
        with psycopg.connect(DSN) as con:
            cifrada = con.execute("SELECT config_cifrada FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0]
        revisar(cifrada.startswith("pqc1:") and "S3creto-IMAP" not in cifrada, "la contraseña del buzón queda cifrada en sobre híbrido")
        r_lista_cfg = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_fiscal))
        revisar(r_lista_cfg.status_code == 200 and "S3creto-IMAP" not in r_lista_cfg.text, "la lista de configuraciones no filtra secretos")
        cfg_publica = next((c for c in r_lista_cfg.json()["configuraciones"] if c["id"] == cfg_id), {})
        publica = cfg_publica.get("config") or {}
        revisar(
            r_cfg.json()["configuracion"]["config"].get("host") == "imap.ejemplo.mx"
            and publica.get("host") == "imap.ejemplo.mx"
            and publica.get("carpeta") == "Facturas"
            and publica.get("remitentes_permitidos") == ["ejemplo.mx"]
            and publica.get("password_configurada") is True
            and "password" not in publica
            and "usuario" not in publica,
            "la configuración expone los datos no secretos del buzón para editarla en el escritorio sin usuario ni contraseña",
        )
        revisar(cliente.delete(f"/api/v1/canales/configuracion/{cfg_id}", headers=cab(tok_fiscal)).status_code == 200, "borra la configuración del canal")

        print("Revocación y bitácora")
        revisar(cliente.delete(f"/api/v1/canales/claves/{clave_id}", headers=cab(tok_b)).status_code == 404, "otra empresa no revoca claves ajenas")
        revisar(cliente.delete(f"/api/v1/canales/claves/{clave_id}", headers=cab(tok_admin)).status_code == 200, "el administrador revoca la clave")
        revisar(enviar(clave, cuerpo_malo, firma=firma1).status_code == 401, "la clave revocada ya no entra")
        eventos = [e["evento"] for e in cliente.get("/api/v1/bitacora", params={"limite": 300}, headers=cab(tok_admin)).json()["eventos"]]
        for esperado in ("clave_canal_creada", "clave_canal_revocada", "archivo_canal", "archivo_canal_duplicado", "cuarentena_canal", "canal_config_guardada"):
            revisar(esperado in eventos, f"queda registrado {esperado}")
        revisar(cliente.get(f"/api/v1/trabajos/{trabajo_id}", headers=cab(tok_admin)).json()["trabajo"]["origen"] == "api", "el detalle del trabajo conserva el origen")
    finally:
        limpiar()
        shutil.rmtree(_TMP, ignore_errors=True)

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de canales pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
