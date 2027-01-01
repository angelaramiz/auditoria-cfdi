"""Regresiones de la revisión de paneles 4051b90 (N1, N2, M4b y N3).

    python engine/pruebas_paneles_correccion.py

Cubre:
- N1: cierres transitorios (Contabilidad caída o cierre en curso) dejan la
  factura pendiente de reintento durable, en EXCEPCION y bloqueando el cierre;
  el reintento recupera el bloqueo real. La pasada histórica no las marca como
  procesadas y la siguiente corrida las recupera.
- N2: una hoja no excluye por traslado sin XML; el XML reemplaza todos los
  datos fiscales de la fila (tipo, fecha, importes, RFC, moneda, etc.) con los
  candados de ambos periodos; hoja y XML simultáneos dejan siempre el XML.
- M4b: contexto una vez por empresa y vuelta, corte por tiempo, latido entre
  facturas y avance durable para no repetir lo hecho tras reiniciar.
- N3: un ZIP mixto guarda los meses abiertos y deja las facturas del mes
  cerrado en la lista visible de tardías, sin tocarlas.

    python engine/pruebas_paneles_correccion.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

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


DSN = _dsn()
if not DSN:
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para estas pruebas.")
    raise SystemExit(2)

PAC_DIR = pathlib.Path(tempfile.mkdtemp(prefix="paneles_cor_pac_"))
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ["AUDITORIA_PAC_MODO"] = "simulado"
os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(PAC_DIR)
os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import bitacora  # noqa: E402
import cierre_mes  # noqa: E402
import paneles_control  # noqa: E402
import puente_cierre  # noqa: E402
import segunda_revision  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402
from paneles import ErrorPanel  # noqa: E402

RNC = "COR260225AA1"
RNC_N2 = "COR260225BB2"
RNC_M4 = "COR260225CC3"
RNC_M4_P = "COR260225FF6"
RNC_N3 = "COR260225DD4"
RFC_TESTS = (RNC, RNC_N2, RNC_M4, RNC_M4_P, RNC_N3)
PWD = "Clave-Paneles-Correccion-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(email: str, rfc: str) -> str:
    r = cliente.post("/api/v1/sesiones", json={"empresa": rfc, "email": email, "password": PWD})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def aplicar_migraciones() -> None:
    r = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {r.stderr or r.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = ANY(%s)", (list(RFC_TESTS),))
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave LIKE 'reauditoria_listos_%'")
        con.execute("DELETE FROM flujo_worker_latido WHERE servicio = 'auditoria'")


def crear_empresa(rfc: str, nombre: str) -> tuple[str, dict[str, str]]:
    tenant = str(api_cli.crear_empresa(nombre, rfc))
    api_cli.crear_usuario(rfc, f"admin.{rfc.lower()}@prueba.mx", "Admin Corrección", "administrador", PWD)
    api_cli.crear_usuario(rfc, f"fiscal.{rfc.lower()}@prueba.mx", "Fiscal Corrección", "fiscalista", PWD)
    api_cli.crear_usuario(rfc, f"auditor.{rfc.lower()}@prueba.mx", "Auditor Corrección", "auditor", PWD)
    api_cli.crear_usuario(rfc, f"captura.{rfc.lower()}@prueba.mx", "Captura Corrección", "capturista", PWD)
    return tenant, {
        "admin": login(f"admin.{rfc.lower()}@prueba.mx", rfc),
        "fiscal": login(f"fiscal.{rfc.lower()}@prueba.mx", rfc),
        "auditor": login(f"auditor.{rfc.lower()}@prueba.mx", rfc),
        "captura": login(f"captura.{rfc.lower()}@prueba.mx", rfc),
    }


def subir_xml(
    token: str,
    rfc: str,
    uuid_cfdi: str,
    *,
    nombre_archivo: str = "01_pue_correcta.xml",
    folio: str = "9801",
    fecha: str = "2026-11-20T10:15:30",
) -> dict:
    texto = (FIX / nombre_archivo).read_text(encoding="utf-8")
    original = {
        "01_pue_correcta.xml": "11111111-1111-1111-1111-111111111111",
        "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
    }[nombre_archivo]
    texto = texto.replace(original, uuid_cfdi)
    texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
    texto = texto.replace("2026-11-20T10:15:30", fecha)
    texto = texto.replace("GHA180912Q34", rfc)
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
    )
    assert r.status_code == 202, r.text
    return r.json()["trabajo"]


def subir_csv(token: str, nombre: str, contenido: str) -> dict:
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (nombre, contenido.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 202, r.text
    return r.json()["trabajo"]


def subir_zip(token: str, nombre: str, archivos: dict[str, bytes]) -> dict:
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w") as zf:
        for ruta, datos in archivos.items():
            zf.writestr(ruta, datos)
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (nombre, memoria.getvalue(), "application/zip")},
    )
    assert r.status_code == 202, r.text
    return r.json()["trabajo"]


def procesar_todo(tenant_id: str, limite: int = 30) -> list[dict]:
    salidas = []
    for _ in range(limite):
        salida = worker.procesar_siguiente(tenant_id=tenant_id)
        if salida is None:
            break
        salidas.append(salida)
    return salidas


def agregar_oc(tenant_id: str, uuid_cfdi: str, monto: str = "1160.00") -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)", (tenant_id, uuid_cfdi))
        con.execute(
            "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
            "VALUES (%s, %s, 'OC-COR', 'NDI150203K21', %s, true)",
            (tenant_id, uuid_cfdi, monto),
        )


def fila_factura(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        return dict(fila) if fila else None


def ultima_auditoria(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            "SELECT a.* FROM auditorias a JOIN facturas f ON f.id = a.factura_id "
            "WHERE a.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) "
            "ORDER BY a.ejecutada_en DESC, a.id DESC LIMIT 1",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        if not fila:
            return None
        hallazgos = con.execute(
            "SELECT codigo, gravedad, mensaje FROM hallazgos WHERE auditoria_id = %s ORDER BY id",
            (fila["id"],),
        ).fetchall()
        return {**dict(fila), "hallazgos": [dict(h) for h in hallazgos]}


def detalle_control(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return paneles_control.detalle_control_factura(con, tenant_id, uuid_cfdi)


def cerrar_mes(tenant_id: str, mes: int = 11):
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        try:
            return None, cierre_mes.revisar_segunda_revision(con, tenant_id, 2026, mes)
        except cierre_mes.ConflictoCierre as error:
            return error, None


def completar_segunda_revision(tenant_id: str, tokens: dict[str, str], uuid_cfdi: str) -> None:
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_id)
    r = cliente.post(
        f"/api/v1/paneles/control/facturas/{uuid_cfdi}/segunda-revision",
        headers=cabecera(tokens["fiscal"]),
        json={"motivo": "confirma la segunda revisión en la prueba"},
    )
    assert r.status_code == 201, r.text


def insertar_complemento_rep(tenant_id: str, rfc: str, uuid_cfdi: str) -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        comp_id = con.execute(
            "INSERT INTO complementos_pago "
            "(tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda, tipo_cambio, monto_total) "
            "VALUES (%s, gen_random_uuid()::text, 'NDI150203K21', %s, '2026-11-25', '03', 'MXN', 1, 1160.00) "
            "RETURNING id",
            (tenant_id, rfc),
        ).fetchone()[0]
        con.execute(
            "INSERT INTO doctos_pago "
            "(tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia, num_parcialidad, "
            " imp_pagado, saldo_anterior, saldo_insoluto) "
            "VALUES (%s, %s, %s, 'MXN', 1, 1, 1160.00, 1160.00, 0.00)",
            (tenant_id, comp_id, uuid_cfdi),
        )


def cerrar_periodo_sql(tenant_id: str, anio: int, mes: int) -> None:
    foto = {"periodo": {"anio": anio, "mes": mes}, "prueba": True}
    texto = json.dumps(foto, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    huella = hashlib.sha256(texto.encode("utf-8")).hexdigest()
    with psycopg.connect(DSN) as con:
        con.execute(
            "INSERT INTO cierres_contables "
            "(tenant_id, periodo_anio, periodo_mes, version, foto, hash, iva_incluido, usuario_email, usuario_nombre) "
            "VALUES (%s, %s, %s, 1, %s::jsonb, %s, true, 'fiscal@prueba.mx', 'Fiscal')",
            (tenant_id, anio, mes, texto, huella),
        )
        con.execute(
            "INSERT INTO cierres_contables_eventos "
            "(tenant_id, periodo_anio, periodo_mes, version, evento, usuario_email, motivo) "
            "VALUES (%s, %s, %s, 1, 'cerrado', 'fiscal@prueba.mx', 'prueba')",
            (tenant_id, anio, mes),
        )
        con.execute(
            "INSERT INTO cierres_contables_estado "
            "(tenant_id, periodo_anio, periodo_mes, estado, version_actual, version_ultima) "
            "VALUES (%s, %s, %s, 'cerrado', 1, 1)",
            (tenant_id, anio, mes),
        )
        con.commit()


def texto_complemento(rfc: str, uuid_rep: str, uuid_factura: str, fecha: str = "2026-11-25T12:00:00") -> bytes:
    texto = (FIX / "08_rep_pago.xml").read_text(encoding="utf-8")
    texto = texto.replace("88888888-8888-8888-8888-888888888888", uuid_rep)
    texto = texto.replace("GHA180912Q34", rfc)
    texto = texto.replace("99999999-9999-9999-9999-999999999999", uuid_factura)
    texto = texto.replace("2026-11-25T12:00:00", fecha)
    return texto.encode("utf-8")


def csv_fila(uuid_cfdi: str, rfc: str, *, tipo: str = "I", fecha: str = "2026-11-20", total: str = "1160.00") -> str:
    return (
        "uuid,rfc_emisor,nombre_emisor,rfc_receptor,fecha,subtotal,iva,total,moneda,tipo,estatus,estatus_sat\n"
        f"{uuid_cfdi},NDI150203K21,NUBE,{rfc},{fecha},1000.00,160.00,{total},MXN,{tipo},vigente,vigente\n"
    )


def prueba_n1() -> None:
    print("N1: cierre_no_verificable y cierre_en_curso no pierden la revisión")
    tenant, tok = crear_empresa(RNC, "Corrección N1")

    # Caso a: complemento sobre factura con segunda revisión completa.
    u1 = "c1000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u1)
    subir_xml(tok["admin"], RNC, u1, folio="9101")
    procesar_todo(tenant)
    revisar(ultima_auditoria(tenant, u1)["estado"] == "LISTO", "la factura N1 parte LISTO")
    completar_segunda_revision(tenant, tok, u1)
    error_antes, _ = cerrar_mes(tenant)
    revisar(error_antes is None, "con su segunda revisión completa el mes todavía puede cerrar")

    rep_uuid = "c1000001-0000-4000-8000-0000000000a1"
    subir_complemento = cliente.post(
        "/api/v1/archivos", headers=cabecera(tok["admin"]),
        files={"archivo": ("rep_n1.xml", texto_complemento(RNC, rep_uuid, u1), "application/xml")},
    )
    revisar(subir_complemento.status_code == 202, "se sube el complemento que introduce un bloqueo posterior")

    original_estado = puente_cierre.estado_periodo
    def contabilidad_caida(con, tenant_id, fecha, **kwargs):
        if fecha and int(fecha.year) == 2026 and int(fecha.month) == 11:
            return {
                "estado": "no_verificable", "verificable": False, "bloquea": True,
                "anio": 2026, "mes": 11, "origen": "prueba",
                "mensaje": "Contabilidad no responde (prueba N1).",
            }
        return original_estado(con, tenant_id, fecha)

    puente_cierre.estado_periodo = contabilidad_caida
    try:
        salidas = procesar_todo(tenant)
    finally:
        puente_cierre.estado_periodo = original_estado
    revisar(bool(salidas) and salidas[-1]["estado"] == "terminado", "el complemento se guarda aunque Contabilidad no responda")
    estado_a = detalle_control(tenant, u1)["resultado_efectivo"]["estado"]
    revisar(estado_a == "EXCEPCION", f"con Contabilidad caída la factura queda EXCEPCION y pendiente de reintento ({estado_a})")
    error_a, _ = cerrar_mes(tenant)
    revisar(isinstance(error_a, cierre_mes.ConflictoCierre), "la factura pendiente impide cerrar el mes por la vía normal")

    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det_a = detalle_control(tenant, u1)
    codigos_a = [b.get("codigo") for b in ((det_a.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det_a["resultado_efectivo"]["estado"] == "EXCEPCION"
        and any(c and c != "REAUDITORIA_PENDIENTE_CIERRE" for c in codigos_a),
        f"al volver el servicio el reintento recupera el bloqueo real ({codigos_a})",
    )
    error_a2, _ = cerrar_mes(tenant)
    revisar(isinstance(error_a2, cierre_mes.ConflictoCierre), "tras el reintento el mes sigue bloqueado por el bloqueo real")

    # Caso cierre_en_curso: se simula el código exacto en la reauditoría.
    u2 = "c1000002-0000-4000-8000-000000000002"
    agregar_oc(tenant, u2)
    subir_xml(tok["admin"], RNC, u2, folio="9102")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u2)
    insertar_complemento_rep(tenant, RNC, u2)
    original_exigir = paneles_control.exigir_periodo_abierto
    def cierre_en_curso(con, tenant_id, fecha):
        if fecha and int(fecha.year) == 2026 and int(fecha.month) == 11:
            raise ErrorPanel("Hay un cierre en curso (prueba N1).", 409, "cierre_en_curso")
        return original_exigir(con, tenant_id, fecha)
    paneles_control.exigir_periodo_abierto = cierre_en_curso
    try:
        resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u2])
    finally:
        paneles_control.exigir_periodo_abierto = original_exigir
    revisar(
        bool(resultados) and not resultados[0].get("omitida")
        and resultados[0].get("motivo_cierre") == "cierre_en_curso",
        f"cierre_en_curso queda como reintento durable, no como omitida ({resultados})",
    )
    revisar(
        detalle_control(tenant, u2)["resultado_efectivo"]["estado"] == "LISTO",
        "cierre_en_curso deja la factura en cola, sin alterar su resultado",
    )
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det_2 = detalle_control(tenant, u2)
    codigos_2 = [b.get("codigo") for b in ((det_2.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det_2["resultado_efectivo"]["estado"] == "EXCEPCION"
        and any(c and c != "REAUDITORIA_PENDIENTE_CIERRE" for c in codigos_2),
        f"el reintento con cierre_en_curso recupera el bloqueo real ({codigos_2})",
    )

    # Caso b: pasada histórica con Contabilidad caída y reintento posterior.
    # Usamos facturas nuevas dentro de la misma empresa, todas LISTO y sin regreso.
    u3 = "c1000003-0000-4000-8000-000000000003"
    u4 = "c1000003-0000-4000-8000-000000000004"
    u5 = "c1000003-0000-4000-8000-000000000005"
    for indice, uu in enumerate((u3, u4, u5), start=1):
        agregar_oc(tenant, uu)
        subir_xml(tok["admin"], RNC, uu, folio=f"911{indice}")
    procesar_todo(tenant)
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant, u5),
        )
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave = %s", (f"reauditoria_listos_048:{tenant}",))
    # Quitar regresos de las otras dos si el complemento u2 los dejó: no aplica a estas.
    puente_cierre.estado_periodo = contabilidad_caida
    try:
        primera = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant)
    finally:
        puente_cierre.estado_periodo = original_estado
    revisar(
        primera.get("omitida") is False and primera.get("completada") is False
        and not primera.get("procesadas") and primera.get("omitidas_cierre", 0) == 0,
        f"la pasada con Contabilidad caída no marca procesadas ni completada ({primera})",
    )
    segunda = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant)
    revisar(
        segunda.get("omitida") is False and segunda.get("completada") is True
        and segunda.get("revisadas", 0) == 3 and segunda.get("regresos", 0) >= 1,
        f"la segunda corrida procesa las tres y la cancelada regresa ({segunda})",
    )
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        reg = con.execute(
            "SELECT bloqueos_detalle FROM flujo_regresos_revision r "
            "JOIN facturas f ON f.id = r.factura_id "
            "WHERE r.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) AND r.estado = 'vigente'",
            (tenant, u5),
        ).fetchone()
    revisar(bool(reg) and bool(reg.get("bloqueos_detalle")), "la cancelada conserva su regreso vigente tras la pasada")


def prueba_n2() -> None:
    print("N2: la hoja no decide tipo/fecha y el XML reemplaza todos los datos fiscales")
    tenant, tok = crear_empresa(RNC_N2, "Corrección N2")

    u1 = "c2000001-0000-4000-8000-000000000001"
    subir_csv(tok["admin"], "hoja_t.csv", csv_fila(u1, RNC_N2, tipo="T", fecha="2026-11-20"))
    salida = procesar_todo(tenant)
    revisar(bool(salida) and salida[-1]["estado"] == "terminado", "la hoja T se guarda sin XML")
    fila = fila_factura(tenant, u1)
    revisar(fila is not None and fila["tipo"] == "T" and fila["procedencia"] == "csv", "la hoja T queda como T y csv")
    error, _ = cerrar_mes(tenant)
    revisar(
        isinstance(error, cierre_mes.ConflictoCierre)
        and any(f["uuid_cfdi"].lower() == u1.lower() for f in error.detalles.get("faltantes", [])),
        "una hoja T sin XML no se excluye por traslado y bloquea el cierre",
    )

    subir_xml(tok["admin"], RNC_N2, u1, folio="9201")
    procesar_todo(tenant)
    fila = fila_factura(tenant, u1)
    revisar(
        fila["tipo"] == "I" and fila["procedencia"] == "xml" and fila["fecha"].isoformat() == "2026-11-20"
        and len(str(fila.get("xml_hash") or "")) == 64 and str(fila["total"]) == "1160.00",
        "al llegar el XML I reemplaza tipo, procedencia, fecha, hash y totales de la hoja T",
    )
    error2, _ = cerrar_mes(tenant)
    revisar(
        isinstance(error2, cierre_mes.ConflictoCierre)
        and any(f["uuid_cfdi"].lower() == u1.lower() for f in error2.detalles.get("faltantes", [])),
        "la hoja T más XML I sigue exigiendo la segunda revisión (no se excluye)",
    )

    u2 = "c2000002-0000-4000-8000-000000000002"
    subir_csv(tok["admin"], "hoja_oct.csv", csv_fila(u2, RNC_N2, tipo="T", fecha="2026-10-20"))
    procesar_todo(tenant)
    subir_xml(tok["admin"], RNC_N2, u2, folio="9202", fecha="2026-11-21T09:00:00")
    procesar_todo(tenant)
    fila2 = fila_factura(tenant, u2)
    revisar(
        fila2["fecha"].isoformat() == "2026-11-21" and fila2["tipo"] == "I" and fila2["procedencia"] == "xml",
        "una hoja de octubre más XML de noviembre queda en noviembre y tipo I",
    )

    # El periodo anterior también está protegido por su candado: si octubre
    # se cerró después de guardar la hoja, el XML no la saca de un mes cerrado.
    u3 = "c2000003-0000-4000-8000-000000000003"
    subir_csv(tok["admin"], "hoja_oct_cerrado.csv", csv_fila(u3, RNC_N2, tipo="T", fecha="2026-10-22"))
    procesar_todo(tenant)
    cerrar_periodo_sql(tenant, 2026, 10)
    antes_u3 = fila_factura(tenant, u3)
    trabajo_xml = subir_xml(tok["admin"], RNC_N2, u3, folio="9203", fecha="2026-11-22T09:00:00")
    salida_u3 = procesar_todo(tenant)
    despues_u3 = fila_factura(tenant, u3)
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        tari = con.execute(
            "SELECT estado, motivo FROM importacion_archivos WHERE tenant_id = %s AND uuid_cfdi = %s",
            (tenant, u3),
        ).fetchall()
    revisar(
        antes_u3["fecha"] == despues_u3["fecha"] and antes_u3["procedencia"] == "csv"
        and despues_u3["tipo"] == "T",
        "el XML no modifica una fila cuyo periodo anterior ya está cerrado",
    )
    resultado_tardio = (salida_u3[-1].get("resultado") or {}) if salida_u3 else {}
    revisar(
        any(str(x.get("uuid_cfdi", "")).lower() == u3.lower() for x in (resultado_tardio.get("tardias") or []))
        or any((x.get("estado") == "TARDIA" and "cerrado" in str(x.get("motivo") or "").lower()) for x in tari),
        "el XML rechazado por el mes anterior cerrado queda en la lista visible de tardías",
    )

    # Hoja y XML simultáneos: siempre manda el XML.
    n_sim = int(os.environ.get("N2_SIMULTANEAS", "50"))
    u_sim = []
    for i in range(n_sim):
        uu = f"c2000100-0000-4000-8000-{i:012d}"
        u_sim.append(uu)
        subir_csv(tok["admin"], f"sim_{i}.csv", csv_fila(uu, RNC_N2, tipo="T", fecha="2026-10-20"))
        subir_xml(tok["admin"], RNC_N2, uu, folio=f"93{i:03d}", fecha="2026-11-20T10:15:30")
    with ThreadPoolExecutor(max_workers=4) as ex:
        futuros = [ex.submit(procesar_todo, tenant, 2) for _ in range(n_sim)]
        for futuro in futuros:
            futuro.result()
    # El helper procesa como máximo 2 por llamada pero puede haber cola; drenar.
    while worker.procesar_siguiente(tenant_id=tenant) is not None:
        pass
    mal = []
    for uu in u_sim:
        f = fila_factura(tenant, uu)
        if not f or f["tipo"] != "I" or f["procedencia"] != "xml" or f["fecha"].isoformat() != "2026-11-20" or not f.get("xml_hash"):
            mal.append((uu, None if not f else (f["tipo"], f["procedencia"], f["fecha"].isoformat())))
    revisar(not mal, f"hoja y XML simultáneos ({n_sim} veces): manda siempre el XML (fallas: {mal[:3]})")


def prueba_m4b() -> None:
    print("M4b: contexto una vez por vuelta, corte por tiempo, latido y avance durable")
    tenant, tok = crear_empresa(RNC_M4, "Corrección M4b")
    u_base = "c4000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u_base)
    subir_xml(tok["admin"], RNC_M4, u_base, folio="9401")
    procesar_todo(tenant)
    with psycopg.connect(DSN) as con:
        columnas = [
            r[0] for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'facturas' AND column_name NOT IN ('id', 'uuid_cfdi', 'xml_hash', 'fecha') "
                "AND is_generated = 'NEVER' ORDER BY ordinal_position"
            ).fetchall()
        ]
    cols_sql = ", ".join(columnas)
    n = 60
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            f"INSERT INTO facturas (uuid_cfdi, fecha, {cols_sql}) "
            f"SELECT gen_random_uuid()::text, DATE '2026-11-15', {', '.join('f.' + c for c in columnas)} "
            "FROM facturas f CROSS JOIN generate_series(1, %s) WHERE f.id = %s",
            (n - 1, fila_factura(tenant, u_base)["id"]),
        )
        con.execute(
            "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
            "SELECT tenant_id, uuid_cfdi, 'OC-M4-' || left(uuid_cfdi, 8), rfc_emisor, total, true "
            "FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) <> lower(%s)",
            (tenant, u_base),
        )
        con.execute(
            "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total, ejecutada_en) "
            "SELECT tenant_id, id, 'LISTO', '610.01', total, now() "
            "FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) <> lower(%s)",
            (tenant, u_base),
        )
        con.execute("ANALYZE facturas")
        con.execute("ANALYZE auditorias")

    contador = {"contextos": 0}
    original_contexto = paneles_control._contexto_dominio
    def contexto_contado(con, tenant_id):
        contador["contextos"] += 1
        return original_contexto(con, tenant_id)
    latidos = []
    paneles_control._contexto_dominio = contexto_contado
    try:
        resultado = paneles_control.ejecutar_ciclo_segunda_revision(
            DSN, tenant_id=tenant, limite=10, latido=lambda: latidos.append(time.monotonic()),
        )
    finally:
        paneles_control._contexto_dominio = original_contexto
    revisar(resultado.get("auditadas") == 10, f"el ciclo audita el lote pedido ({resultado.get('auditadas')})")
    revisar(contador["contextos"] == 1, f"el contexto de la empresa se arma una sola vez por vuelta ({contador['contextos']} veces)")
    revisar(len(latidos) >= 10, f"el ciclo late entre facturas ({len(latidos)} latidos)")

    # Corte por tiempo con presupuesto pequeño; el resto queda para la siguiente.
    inicio = time.monotonic()
    parcial = paneles_control.ejecutar_ciclo_segunda_revision(
        DSN, tenant_id=tenant, limite=50, presupuesto_segundos=0.15,
    )
    duracion = time.monotonic() - inicio
    revisar(
        parcial.get("auditadas", 0) < 50 and parcial.get("restantes", 0) > 0 and duracion < 1.5,
        f"el ciclo corta por tiempo aunque queden candidatas ({parcial.get('auditadas')} en {duracion:.2f}s)",
    )
    # Reinicio: la siguiente vuelta no repite las ya auditadas.
    ya = 0
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        ya = con.execute(
            "SELECT count(*) AS n FROM flujo_segunda_revision_auditoria WHERE tenant_id = %s AND estado = 'vigente'",
            (tenant,),
        ).fetchone()["n"]
    restante = paneles_control.ejecutar_ciclo_segunda_revision(
        DSN, tenant_id=tenant, limite=50, presupuesto_segundos=10,
    )
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        duplicadas = con.execute(
            "SELECT count(*) AS n FROM ("
            " SELECT factura_id FROM flujo_segunda_revision_auditoria "
            " WHERE tenant_id = %s AND estado = 'vigente' GROUP BY factura_id HAVING count(*) > 1"
            ") x",
            (tenant,),
        ).fetchone()["n"]
    revisar(
        restante.get("auditadas", 0) > 0 and ya + restante.get("auditadas", 0) <= 60 and duplicadas == 0,
        f"el reinicio no repite lo ya auditado ({ya} previas, {restante.get('auditadas')} nuevas, {duplicadas} duplicadas)",
    )

    # Pasada histórica: contexto una vez y avance reanudable.
    tenant_p, tok_p = crear_empresa(RNC_M4_P, "Corrección M4b pasada")
    pf = [f"c500000{i}-0000-4000-8000-00000000000{i}" for i in range(1, 6)]
    for indice, uu in enumerate(pf, start=1):
        agregar_oc(tenant_p, uu)
        subir_xml(tok_p["admin"], RNC_M4_P, uu, folio=f"950{indice}")
    procesar_todo(tenant_p)
    contador_p = {"n": 0}
    def contexto_p(con, tenant_id):
        contador_p["n"] += 1
        return original_contexto(con, tenant_id)
    paneles_control._contexto_dominio = contexto_p
    try:
        res_p = paneles_control.reconciliar_listos_historicos(DSN, tenant_id=tenant_p)
    finally:
        paneles_control._contexto_dominio = original_contexto
    revisar(res_p.get("revisadas") == 5, f"la pasada directa revisa las cinco ({res_p.get('revisadas')})")
    revisar(contador_p["n"] <= 1, f"la pasada histórica arma el contexto una vez por empresa ({contador_p['n']})")
    # Progreso reanudable: primera corrida con presupuesto mínimo guarda avance;
    # la segunda no repite las procesadas.
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave = %s", (f"reauditoria_listos_048:{tenant_p}",))
        con.execute("DELETE FROM flujo_regresos_revision WHERE tenant_id = %s", (tenant_p,))
        # La pasada directa no dejó marca; las facturas siguen LISTO.
    parcial_p = paneles_control.ejecutar_pasada_posterior_migracion(
        DSN, tenant_id=tenant_p, presupuesto_segundos=0.001,
    )
    revisar(
        parcial_p.get("omitida") is False and parcial_p.get("completada") is False
        and len(parcial_p.get("procesadas") or []) <= 5,
        f"la pasada guarda avance aunque se corte por tiempo ({parcial_p.get('procesadas')})",
    )
    final_p = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant_p)
    revisar(
        final_p.get("completada") is True and final_p.get("revisadas", 0) + len(parcial_p.get("procesadas") or []) == 5,
        f"la segunda vuelta termina sin repetir lo ya procesado ({final_p.get('revisadas')} + {len(parcial_p.get('procesadas') or [])})",
    )


def prueba_n3() -> None:
    print("N3: ZIP mixto guarda meses abiertos y lista las tardías del mes cerrado")
    tenant, tok = crear_empresa(RNC_N3, "Corrección N3")
    cerrar_periodo_sql(tenant, 2026, 11)
    u_nov = "c3000001-0000-4000-8000-000000000001"
    u_dic = "c3000001-0000-4000-8000-000000000002"
    def xml_contenido(uuid_cfdi: str, folio: str, fecha: str) -> bytes:
        texto = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        texto = texto.replace("11111111-1111-1111-1111-111111111111", uuid_cfdi)
        texto = texto.replace('Folio="1001"', f'Folio="{folio}"')
        texto = texto.replace("2026-11-20T10:15:30", fecha)
        texto = texto.replace("GHA180912Q34", RNC_N3)
        return texto.encode("utf-8")
    trabajo = subir_zip(tok["admin"], "mixto_nov_dic.zip", {
        "nov.xml": xml_contenido(u_nov, "9601", "2026-11-20T10:15:30"),
        "dic.xml": xml_contenido(u_dic, "9602", "2026-12-20T10:15:30"),
    })
    salidas = procesar_todo(tenant)
    revisar(bool(salidas) and salidas[-1]["estado"] == "terminado", f"el ZIP mixto se procesa ({salidas and salidas[-1].get('estado')})")
    res = (salidas[-1].get("resultado") or {}) if salidas else {}
    revisar(res.get("facturas_guardadas") == 1, f"se guarda solo la factura del mes abierto ({res.get('facturas_guardadas')})")
    revisar(fila_factura(tenant, u_dic) is not None and fila_factura(tenant, u_nov) is None, "diciembre entra y noviembre no se mete al mes cerrado")
    tardias = res.get("tardias") or []
    revisar(any(str(x.get("uuid_cfdi", "")).lower() == u_nov.lower() and "cerr" in str(x.get("motivo", "")).lower() for x in tardias), f"la factura tardía aparece en la lista visible con aviso ({tardias})")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        archivo = con.execute(
            "SELECT estado, motivo FROM importacion_archivos WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) "
            "ORDER BY id DESC LIMIT 1",
            (tenant, u_nov),
        ).fetchone()
    revisar(
        archivo is not None and archivo["estado"] == "TARDIA" and "cerr" in str(archivo.get("motivo") or "").lower(),
        f"el rastro de la tardía queda visible como TARDIA con motivo ({archivo})",
    )
    det_trabajo = cliente.get(f"/api/v1/trabajos/{trabajo['id']}", headers=cabecera(tok["auditor"])).json()["trabajo"]
    revisar(bool((det_trabajo.get("resultado") or {}).get("tardias")), "el detalle del trabajo muestra la lista visible de tardías")


def main() -> int:
    aplicar_migraciones()
    limpiar()
    try:
        prueba_n1()
        prueba_n2()
        prueba_m4b()
        prueba_n3()
    finally:
        limpiar()
    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de corrección de paneles pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
