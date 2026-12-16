"""Pruebas de plantillas de mapeo para Excel/CSV (M4, segunda rebanada).

Cubre dos niveles:

1. Sin base: un Excel/CSV con encabezados que el cargador no reconoce se lee
   con una plantilla guardada; la plantilla inválida o que no coincide
   devuelve un rechazo claro en vez de una excepción.
2. Con PostgreSQL: la plantilla se guarda cifrada por empresa, se prueba en
   vista previa, se aplica al subir por el escritorio y por la API de canales,
   y el worker produce facturas auditadas. La deduplicación entre canales
   sigue funcionando.

    python pruebas_mapeo.py
"""

from __future__ import annotations

import base64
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


AQUI = pathlib.Path(__file__).resolve().parent
TENANT = "GHA180912Q34"
UUID1 = "11111111-1111-1111-1111-111111111111"
UUID2 = "22222222-2222-2222-2222-222222222222"
UUID3 = "33333333-3333-3333-3333-333333333333"
EMISOR = "NDI150203K21"
EMISOR_NOMBRE = "NUBE DIGITAL SA DE CV"

ENCABEZADOS_RAROS = [
    "UUID Factura", "RFC del Proveedor", "Nombre del Proveedor", "Fecha Emitida",
    "Monto Base", "IVA Causado", "Gran Importe", "Folio Interno",
]

MAPEO = {
    "fila_cabecera": 3,
    "columnas": {
        "uuid": "UUID Factura",
        "rfc_emisor": "RFC del Proveedor",
        "nombre_emisor": "Nombre del Proveedor",
        "fecha": "Fecha Emitida",
        "subtotal": "Monto Base",
        "iva": "IVA Causado",
        "total": "Gran Importe",
    },
}


def filas_excel() -> list[list[str]]:
    return [
        ["CONTROL DE FACTURAS RECIBIDAS"],
        [""],
        ENCABEZADOS_RAROS,
        [UUID1, EMISOR, EMISOR_NOMBRE, "20/11/2026", "1000.00", "160.00", "1160.00", "A-1"],
        [UUID2, EMISOR, EMISOR_NOMBRE, "21/11/2026", "500.00", "80.00", "580.00", "A-2"],
        ["", "", "", "", "", "", "", ""],
        ["TOTALES", "", "", "", "1500.00", "240.00", "1740.00", ""],
    ]


def csv_bytes(filas: list[list[str]]) -> bytes:
    return ("\n".join(",".join(fila) for fila in filas) + "\n").encode("utf-8")


# --- nivel 1: sin base ---------------------------------------------------
def probar_sin_base(carpeta: pathlib.Path) -> None:
    from cargador import cargar
    from documentos import leer
    from muestras import crear_xlsx
    from tabular import ErrorMapeo, normalizar_mapeo

    print("Plantilla de mapeo: validación")
    normalizado = normalizar_mapeo(MAPEO)
    revisar(normalizado["fila_cabecera"] == 3 and "hoja" in normalizado, "normaliza hoja y fila de cabecera")
    revisar(normalizar_mapeo({**MAPEO, "hoja": "Facturas"})["hoja"] == "Facturas", "conserva el nombre de hoja cuando se indica")
    for malo, motivo in (
        ({"columnas": {}}, "plantilla sin columnas"),
        ({"columnas": {"campo_inventado": "Total"}}, "campo canónico desconocido"),
        ({"columnas": {"uuid": "UUID", "total": "uuid"}}, "dos campos a la misma columna"),
        ({"columnas": {"uuid": ""}}, "columna vacía"),
        ({"fila_cabecera": 0, "columnas": {"uuid": "UUID"}}, "fila de cabecera cero"),
        ("no es objeto", "plantilla que no es objeto"),
    ):
        try:
            normalizar_mapeo(malo)
            revisar(False, f"rechaza {motivo}")
        except ErrorMapeo:
            revisar(True, f"rechaza {motivo}")

    print("Excel con encabezados no estándar")
    ruta_xlsx = crear_xlsx(carpeta / "control.xlsx", filas_excel())
    sin_mapeo = cargar(str(ruta_xlsx), tenant_rfc=TENANT)
    revisar(len(sin_mapeo.resultados) == 1 and sin_mapeo.resultados[0].factura is None, "sin plantilla el Excel no se adivina")
    revisar("DOC_SIN_CABECERA" in [h.codigo for h in sin_mapeo.resultados[0].hallazgos], "sin plantilla explica que no reconoció encabezados")

    con_mapeo = cargar(str(ruta_xlsx), tenant_rfc=TENANT, mapeo=MAPEO)
    facturas = [r.factura for r in con_mapeo.resultados if r.factura is not None]
    revisar(len(facturas) == 2, "con plantilla salen dos facturas del Excel")
    revisar({f.uuid for f in facturas} == {UUID1, UUID2}, "los UUID quedan bien leídos")
    revisar(facturas[0].sub_total == 1000 and facturas[0].iva_trasladado == 160 and facturas[0].total == 1160, "subtotal, IVA y total quedan exactos")
    revisar(facturas[0].rfc_emisor == EMISOR and facturas[0].fecha.isoformat() == "2026-11-20", "RFC emisor y fecha quedan bien")
    revisar(all(f.procedencia == "excel" for f in facturas), "la procedencia sigue siendo Excel, no XML timbrado")
    codigos = [h.codigo for h in con_mapeo.resultados[0].hallazgos]
    revisar("DOC_MAPEO_APLICADO" in codigos, "el hallazgo deja rastro de que se aplicó la plantilla")
    revisar("DOC_SIN_TIMBRE" in codigos and "DOC_ESTATUS_NO_VERIFICADO" in codigos, "siguen los avisos de documento sin timbre")

    sin_fila = {k: v for k, v in MAPEO.items() if k != "fila_cabecera"}
    auto = cargar(str(ruta_xlsx), tenant_rfc=TENANT, mapeo=sin_fila)
    revisar(len([r for r in auto.resultados if r.factura is not None]) == 2, "sin fila fija la plantilla encuentra la cabecera")
    con_hoja = cargar(str(ruta_xlsx), tenant_rfc=TENANT, mapeo={**MAPEO, "hoja": "Facturas"})
    revisar(len([r for r in con_hoja.resultados if r.factura is not None]) == 2, "si la plantilla nombra la hoja correcta también funciona")

    print("CSV con la misma plantilla")
    ruta_csv = carpeta / "control.csv"
    ruta_csv.write_bytes(csv_bytes([
        ["CONTROL DE FACTURAS"], [""], ENCABEZADOS_RAROS,
        [UUID1, EMISOR, EMISOR_NOMBRE, "20/11/2026", "1000.00", "160.00", "1160.00", "A-1"],
        [UUID2, EMISOR, EMISOR_NOMBRE, "21/11/2026", "500.00", "80.00", "580.00", "A-2"],
    ]))
    lote_csv = cargar(str(ruta_csv), tenant_rfc=TENANT, mapeo=MAPEO)
    revisar(len([r for r in lote_csv.resultados if r.factura is not None]) == 2, "el CSV con encabezados raros también se lee con la plantilla")
    revisar(all(r.meta.origen == "csv" for r in lote_csv.resultados if r.factura), "el CSV conserva procedencia csv")

    print("Plantilla que no coincide")
    malo_columna = {**MAPEO, "columnas": {**MAPEO["columnas"], "uuid": "Folio Inexistente"}}
    rechazo = cargar(str(ruta_xlsx), tenant_rfc=TENANT, mapeo=malo_columna)
    revisar(len(rechazo.resultados) == 1 and rechazo.resultados[0].factura is None, "si falta la columna mapeada no se inventan facturas")
    revisar(rechazo.resultados[0].hallazgos[0].codigo == "DOC_MAPEO_NO_COINCIDE", "el rechazo tiene código propio de plantilla")
    revisar("Folio Inexistente" in rechazo.resultados[0].hallazgos[0].encontrado, "el rechazo dice qué columna faltó")
    malo_hoja = {**MAPEO, "hoja": "Otra hoja"}
    rechazo_hoja = cargar(str(ruta_xlsx), tenant_rfc=TENANT, mapeo=malo_hoja)
    revisar(rechazo_hoja.resultados[0].hallazgos[0].codigo == "DOC_MAPEO_NO_COINCIDE" and "Facturas" in rechazo_hoja.resultados[0].hallazgos[0].encontrado, "si la hoja no existe, el rechazo lista las disponibles")
    directo = leer("control.xlsx", ruta_xlsx.read_bytes(), "excel", TENANT, mapeo=MAPEO)
    revisar(len([r for r in directo if r.factura is not None]) == 2, "documentos.leer acepta la plantilla directo")


# --- nivel 2: con PostgreSQL ---------------------------------------------
def _entorno_db() -> tuple[str, pathlib.Path] | None:
    dsn = _dsn()
    if not dsn:
        return None
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_mapeo_"))
    return dsn, tmp


def probar_con_base() -> None:
    entorno = _entorno_db()
    if entorno is None:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de mapeo con base.")
        FALLOS.append("sin base de datos")
        return
    dsn, tmp = entorno
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import tabular
    import worker
    from api import aplicacion
    from muestras import crear_xlsx

    RFC_A = "MPA240516AB1"
    RFC_B = "MPB240516CD2"
    PWD = "Clave-Mapeo-2026"
    NOMBRE = "Control Contpaq"
    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))

    def login(empresa: str, email: str) -> str:
        return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD}).json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    print("Preparación con base")
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    creada_a = api_cli.crear_empresa("Mapeo Alfa", RFC_A)
    api_cli.crear_empresa("Mapeo Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin@mapeo.mx", "Admin Mapeo", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal@mapeo.mx", "Fiscal Mapeo", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "captura@mapeo.mx", "Captura Mapeo", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bmapeo.mx", "Admin Beta", "administrador", PWD)
    tok_admin = login(RFC_A, "admin@mapeo.mx")
    tok_fiscal = login(RFC_A, "fiscal@mapeo.mx")
    tok_captura = login(RFC_A, "captura@mapeo.mx")
    tok_b = login(RFC_B, "admin@bmapeo.mx")

    carpeta = tmp / "docs"
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta_xlsx = crear_xlsx(carpeta / "control.xlsx", filas_excel())
    xlsx = ruta_xlsx.read_bytes()

    try:
        print("Plantilla guardada por empresa")
        revisar(cliente.put("/api/v1/canales/configuracion", json={"tipo": "excel_mapeo", "nombre": NOMBRE, "config": {"columnas": {"campo_raro": "X"}}}, headers=cab(tok_admin)).status_code == 400, "una plantilla con campo desconocido se rechaza al guardar")
        revisar(cliente.put("/api/v1/canales/configuracion", json={"tipo": "excel_mapeo", "nombre": NOMBRE, "config": MAPEO}, headers=cab(tok_captura)).status_code == 403, "un capturista no guarda plantillas")
        r_cfg = cliente.put("/api/v1/canales/configuracion", json={"tipo": "excel_mapeo", "nombre": NOMBRE, "config": MAPEO}, headers=cab(tok_admin))
        revisar(r_cfg.status_code == 200 and r_cfg.json()["configuracion"]["tipo"] == "excel_mapeo", "el administrador guarda la plantilla de mapeo")
        cfg_id = r_cfg.json()["configuracion"]["id"]
        with psycopg.connect(dsn) as con:
            cifrada = con.execute("SELECT config_cifrada FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0]
        revisar(cifrada.startswith("pqc1:") and "UUID Factura" not in cifrada, "la plantilla queda cifrada en la base")
        lista = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_admin))
        revisar(lista.status_code == 200 and "UUID Factura" not in lista.text, "el listado de configuraciones no expone el contenido")
        ver = cliente.get(f"/api/v1/canales/mapeo/{NOMBRE.replace(' ', '%20')}", headers=cab(tok_fiscal))
        revisar(ver.status_code == 200 and ver.json()["configuracion"]["mapeo"]["columnas"]["uuid"] == "UUID Factura", "el fiscalista recupera la plantilla para editarla")
        revisar(cliente.get(f"/api/v1/canales/mapeo/{NOMBRE.replace(' ', '%20')}", headers=cab(tok_captura)).status_code == 403, "un capturista no ve la plantilla")
        revisar(cliente.get(f"/api/v1/canales/mapeo/{NOMBRE.replace(' ', '%20')}", headers=cab(tok_b)).status_code == 404, "otra empresa no ve la plantilla ajena")

        print("Vista previa de mapeo")
        b64 = base64.b64encode(xlsx).decode("ascii")
        r_sin = cliente.post("/api/v1/canales/mapeo/probar", json={"nombre_archivo": "control.xlsx", "contenido_base64": b64}, headers=cab(tok_admin))
        revisar(r_sin.status_code == 400, "sin plantilla la vista previa no adivina encabezados raros")
        r_prev = cliente.post("/api/v1/canales/mapeo/probar", json={"nombre_archivo": "control.xlsx", "contenido_base64": b64, "mapeo": MAPEO}, headers=cab(tok_fiscal))
        revisar(r_prev.status_code == 200, "la vista previa con plantilla responde 200")
        prev = r_prev.json()
        revisar(prev["hoja"] == "Facturas" and prev["fila_cabecera"] == 3, "la vista previa reporta hoja y fila de cabecera")
        revisar(prev["total_filas"] == 2 and len(prev["vista_previa"]) == 2, "la vista previa muestra las filas de datos")
        revisar(prev["columnas"].get("uuid") == "A" and prev["columnas"].get("total") == "G", "la vista previa traduce cada campo a su columna")
        revisar(prev["vista_previa"][0].get("uuid") == UUID1 and prev["vista_previa"][0].get("total") == "1160.00", "la primera fila trae UUID y total")
        revisar(cliente.post("/api/v1/canales/mapeo/probar", json={"nombre_archivo": "malo.xlsx", "contenido_base64": b64, "mapeo": {"columnas": {"uuid": "No existe"}}}, headers=cab(tok_admin)).status_code == 400, "la vista previa explica cuando la plantilla no coincide")
        revisar(cliente.post("/api/v1/canales/mapeo/probar", json={"nombre_archivo": "nota.xml", "contenido_base64": base64.b64encode(b"<x/>").decode(), "mapeo": MAPEO}, headers=cab(tok_fiscal)).status_code == 400, "la vista previa solo acepta Excel o CSV")

        print("Subida desde el escritorio con plantilla")
        revisar(cliente.post("/api/v1/archivos", files={"archivo": ("control.xlsx", xlsx, "application/octet-stream")}, data={"mapeo": "No existe"}, headers=cab(tok_admin)).status_code == 404, "una plantilla inexistente se rechaza al subir")
        r_up = cliente.post("/api/v1/archivos", files={"archivo": ("control.xlsx", xlsx, "application/octet-stream")}, data={"mapeo": NOMBRE}, headers=cab(tok_fiscal))
        revisar(r_up.status_code == 202, "el fiscalista sube el Excel con plantilla")
        trabajo_id = r_up.json()["trabajo"]["id"]
        revisar(r_up.json()["trabajo"]["parametros"].get("mapeo") == NOMBRE, "el trabajo recuerda la plantilla usada")
        res = worker.procesar_siguiente(tenant_id=str(creada_a))
        revisar(res is not None and res["estado"] == "terminado" and res["resultado"].get("mapeo") == NOMBRE, "el worker procesa el trabajo con la plantilla")
        revisar(res["resultado"]["facturas_guardadas"] == 2, "quedan dos facturas guardadas y auditadas")
        bandeja = cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()
        revisar(bandeja["total"] == 2, "la bandeja muestra las dos facturas del Excel")
        uuids = {f["uuid_cfdi"] for f in bandeja["facturas"]}
        revisar(uuids == {UUID1, UUID2}, "las facturas tienen los UUID leídos con la plantilla")
        revisar(all(f["estado_auditoria"] != "SIN_AUDITORIA" for f in bandeja["facturas"]), "cada factura del Excel quedó auditada por el motor")
        detalle = cliente.get(f"/api/v1/facturas/{UUID1}", headers=cab(tok_admin))
        revisar(detalle.status_code == 200 and (detalle.json().get("auditoria") or {}).get("estado") not in (None, "SIN_AUDITORIA"), "el detalle trazable de la factura del Excel responde con su auditoría")
        with psycopg.connect(dsn) as con:
            rastros = con.execute(
                "SELECT codigos FROM importacion_archivos WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(creada_a), UUID1),
            ).fetchall()
        revisar(any("DOC_MAPEO_APLICADO" in (fila[0] or []) for fila in rastros), "el rastro de importación guarda que se aplicó la plantilla")

        print("Canal API con plantilla y duplicados")
        clave = cliente.post("/api/v1/canales/claves", json={"nombre": "ERP mapeo"}, headers=cab(tok_admin)).json()["clave"]

        def enviar(nombre: str, datos: bytes, mapeo: str | None = None):
            cuerpo = {"nombre_archivo": nombre, "contenido_base64": base64.b64encode(datos).decode("ascii")}
            if mapeo:
                cuerpo["mapeo"] = mapeo
            return cliente.post(
                "/api/v1/canales/ingesta",
                content=json.dumps(cuerpo).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Auditoria-Clave": clave},
            )

        r_dup = enviar("control.xlsx", xlsx, NOMBRE)
        revisar(r_dup.status_code == 200 and r_dup.json().get("duplicado") is True, "el mismo Excel por canal se detecta como duplicado")
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 2, "el duplicado no vuelve a contar facturas")
        r_inexistente = enviar("control.xlsx", xlsx, "Plantilla fantasma")
        revisar(r_inexistente.status_code == 404, "el canal rechaza una plantilla inexistente")

        csv_nuevo = csv_bytes([
            ["CONTROL DE FACTURAS"], [""], ENCABEZADOS_RAROS,
            [UUID3, EMISOR, EMISOR_NOMBRE, "22/11/2026", "200.00", "32.00", "232.00", "A-3"],
        ])
        r_csv = enviar("control.csv", csv_nuevo, NOMBRE)
        revisar(r_csv.status_code == 202 and r_csv.json()["trabajo"]["parametros"].get("mapeo") == NOMBRE, "el canal encola un CSV con la plantilla")
        res_csv = worker.procesar_siguiente(tenant_id=str(creada_a))
        revisar(res_csv is not None and res_csv["estado"] == "terminado" and res_csv["resultado"]["facturas_guardadas"] == 1, "el worker audita la factura del CSV")
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 3, "la tercera factura aparece en la bandeja")

        print("Archivo que no coincide con la plantilla")
        csv_ajeno = csv_bytes([
            ["Otro Reporte"], ["Columna A", "Columna B", "Columna C"], ["1", "2", "3"],
        ])
        r_ajeno = cliente.post("/api/v1/archivos", files={"archivo": ("ajeno.csv", csv_ajeno, "text/csv")}, data={"mapeo": NOMBRE}, headers=cab(tok_admin))
        revisar(r_ajeno.status_code == 202, "el archivo ajeno se encola para revisión")
        res_ajeno = worker.procesar_siguiente(tenant_id=str(creada_a))
        revisar(res_ajeno is not None and res_ajeno["estado"] == "terminado" and res_ajeno["resultado"]["rechazados"] == 1, "el archivo ajeno queda rechazado sin tumbar el trabajo")
        revisar(cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()["total"] == 3, "el rechazo no inventa facturas")
        with psycopg.connect(dsn) as con:
            fila = con.execute(
                "SELECT codigos, motivo FROM importacion_archivos WHERE tenant_id = %s ORDER BY creado_en DESC, id DESC LIMIT 1",
                (str(creada_a),),
            ).fetchone()
        revisar(fila is not None and "DOC_MAPEO_NO_COINCIDE" in (fila[0] or []) and "plantilla" in (fila[1] or "").lower(), "el motivo del rechazo queda guardado con el código de plantilla")
        eventos = [e["evento"] for e in cliente.get("/api/v1/bitacora", params={"limite": 300}, headers=cab(tok_admin)).json()["eventos"]]
        revisar("canal_config_guardada" in eventos and "archivo_canal" in eventos, "la bitácora registra la plantilla y la ingesta del canal")
    finally:
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_mapeo_sin_db_"))
    try:
        probar_sin_base(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de plantillas de mapeo pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
