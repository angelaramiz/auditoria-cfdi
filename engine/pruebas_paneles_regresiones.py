"""Regresiones del dictamen de paneles 0a1e886 (F1, F2, F3 y observaciones).

    python engine/pruebas_paneles_regresiones.py

Cubre:
- F1: un mes cerrado no pierde sus dos revisiones cuando Contabilidad no
  responde o hay un cierre en curso; el provisional no anula la segunda
  revisión y se retira cuando se confirma periodo_cerrado.
- F2: un XML posterior a una hoja conserva el estatus confirmado por el SAT
  (cancelada / no encontrada); una hoja sin consulta SAT sigue tomando el del
  XML.
- F3: el reintento de pendientes respeta presupuesto y se corta tras el primer
  cierre_no_verificable; al volver el servicio resuelve los pendientes.
- La pasada no suma en revisadas las facturas omitidas por mes cerrado.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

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

PAC_DIR = pathlib.Path(tempfile.mkdtemp(prefix="paneles_reg_pac_"))
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ["AUDITORIA_PAC_MODO"] = "simulado"
os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(PAC_DIR)
os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import cierre_mes  # noqa: E402
import paneles_control  # noqa: E402
import puente  # noqa: E402
import puente_cierre  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402
from paneles import ErrorPanel  # noqa: E402

RNC_F1 = "REG260225AA1"
RNC_F1B = "REG260225BB2"
RNC_F1BC = "REG260225BC2"
RNC_F1C = "REG260225CC3"
RNC_F2 = "REG260225DD4"
RNC_F3 = "REG260225EE5"
RNC_A = "REG260225FA1"
RNC_B = "REG260225FB2"
RNC_C = "REG260225FC3"
RNC_B2 = "REG260225FB3"
RNC_E1 = "REG260225FF6"
RNC_DA = "REG260225FD4"
RNC_DB = "REG260225FE5"
RFC_TESTS = (RNC_F1, RNC_F1B, RNC_F1BC, RNC_F1C, RNC_F2, RNC_F3, RNC_A, RNC_B, RNC_B2, RNC_C, RNC_E1, RNC_DA, RNC_DB)
PWD = "Clave-Paneles-Regresiones-2026"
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
    api_cli.crear_usuario(rfc, f"admin.{rfc.lower()}@prueba.mx", "Admin Regresiones", "administrador", PWD)
    api_cli.crear_usuario(rfc, f"fiscal.{rfc.lower()}@prueba.mx", "Fiscal Regresiones", "fiscalista", PWD)
    api_cli.crear_usuario(rfc, f"auditor.{rfc.lower()}@prueba.mx", "Auditor Regresiones", "auditor", PWD)
    api_cli.crear_usuario(rfc, f"captura.{rfc.lower()}@prueba.mx", "Captura Regresiones", "capturista", PWD)
    return tenant, {
        "admin": login(f"admin.{rfc.lower()}@prueba.mx", rfc),
        "fiscal": login(f"fiscal.{rfc.lower()}@prueba.mx", rfc),
        "auditor": login(f"auditor.{rfc.lower()}@prueba.mx", rfc),
        "captura": login(f"captura.{rfc.lower()}@prueba.mx", rfc),
    }


def subir_xml(token: str, rfc: str, uuid_cfdi: str, *, folio: str, fecha: str = "2026-11-20T10:15:30") -> None:
    texto = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
    texto = texto.replace("11111111-1111-1111-1111-111111111111", uuid_cfdi)
    texto = texto.replace('Folio="1001"', f'Folio="{folio}"')
    texto = texto.replace("2026-11-20T10:15:30", fecha)
    texto = texto.replace("GHA180912Q34", rfc)
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
    )
    assert r.status_code == 202, r.text


def subir_csv(token: str, nombre: str, contenido: str) -> None:
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (nombre, contenido.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 202, r.text


def procesar_todo(tenant_id: str, limite: int = 40) -> list[dict]:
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
            "VALUES (%s, %s, 'OC-REG', 'NDI150203K21', %s, true)",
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
        return dict(fila) if fila else None


def detalle_control(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return paneles_control.detalle_control_factura(con, tenant_id, uuid_cfdi)


def segundas_vigentes(tenant_id: str) -> int:
    with psycopg.connect(DSN) as con:
        return int(con.execute(
            "SELECT count(*) FROM flujo_segunda_revision WHERE tenant_id = %s AND estado = 'vigente'",
            (tenant_id,),
        ).fetchone()[0])


def regresos_vigentes(tenant_id: str) -> list[dict]:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        filas = con.execute(
            "SELECT r.id, r.factura_uuid, r.bloqueos_detalle FROM flujo_regresos_revision r "
            "WHERE r.tenant_id = %s AND r.estado = 'vigente' ORDER BY r.factura_uuid",
            (tenant_id,),
        ).fetchall()
        return [dict(f) for f in filas]


def completar_segunda_revision(tenant_id: str, tokens: dict[str, str], uuid_cfdi: str) -> None:
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_id)
    r = cliente.post(
        f"/api/v1/paneles/control/facturas/{uuid_cfdi}/segunda-revision",
        headers=cabecera(tokens["fiscal"]),
        json={"motivo": "confirma la segunda revisión en la prueba"},
    )
    assert r.status_code == 201, r.text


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


def insertar_complemento_rep(tenant_id: str, rfc: str, uuid_cfdi: str, fecha_pago: str = "2026-11-25") -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        comp_id = con.execute(
            "INSERT INTO complementos_pago "
            "(tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda, tipo_cambio, monto_total) "
            "VALUES (%s, gen_random_uuid()::text, 'NDI150203K21', %s, %s, '03', 'MXN', 1, 1160.00) "
            "RETURNING id",
            (tenant_id, rfc, fecha_pago),
        ).fetchone()[0]
        con.execute(
            "INSERT INTO doctos_pago "
            "(tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia, num_parcialidad, "
            " imp_pagado, saldo_anterior, saldo_insoluto) "
            "VALUES (%s, %s, %s, 'MXN', 1, 1, 1160.00, 1160.00, 0.00)",
            (tenant_id, comp_id, uuid_cfdi),
        )


def cerrar_mes(tenant_id: str, mes: int = 11):
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        try:
            return None, cierre_mes.revisar_segunda_revision(con, tenant_id, 2026, mes)
        except cierre_mes.ConflictoCierre as error:
            return error, None


def estado_no_verificable(con, tenant_id, fecha, **kwargs):
    if fecha and int(fecha.year) == 2026 and int(fecha.month) == 11:
        return {
            "estado": "no_verificable", "verificable": False, "bloquea": True,
            "anio": 2026, "mes": 11, "origen": "prueba",
            "mensaje": "Contabilidad no responde (prueba F1).",
        }
    return estado_periodo_original(con, tenant_id, fecha)


def csv_fila(uuid_cfdi: str, rfc: str, *, tipo: str = "I", fecha: str = "2026-11-20") -> str:
    return (
        "uuid,rfc_emisor,nombre_emisor,rfc_receptor,fecha,subtotal,iva,total,moneda,tipo,estatus,estatus_sat\n"
        f"{uuid_cfdi},NDI150203K21,NUBE,{rfc},{fecha},1000.00,160.00,1160.00,MXN,{tipo},vigente,vigente\n"
    )


def confirmar_sat(tenant_id: str, uuid_cfdi: str, estado: str) -> None:
    nuevo = {"cancelado": "cancelada", "no_encontrado": "no_encontrada"}[estado]
    with psycopg.connect(DSN) as con:
        fila = con.execute(
            "SELECT id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estatus_sat FROM facturas "
            "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        assert fila, uuid_cfdi
        con.execute("UPDATE facturas SET estatus_sat = %s WHERE id = %s", (nuevo, fila[0]))
        con.execute(
            "INSERT INTO sat_estatus_cfdi "
            "(tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado, estado_anterior, codigo, mensaje) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'prueba', 'consulta SAT de prueba')",
            (tenant_id, fila[0], fila[1], fila[2], fila[3], fila[4], estado, fila[5]),
        )
        con.commit()


estado_periodo_original = puente_cierre.estado_periodo


def prueba_f1_aviso_local() -> None:
    print("F1a: aviso local cerrado manda si Contabilidad no contesta y no se toca la factura")
    tenant, tok = crear_empresa(RNC_F1, "Regresión F1 aviso")
    u = "e1000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u)
    subir_xml(tok["admin"], RNC_F1, u, folio="9701")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u)
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "INSERT INTO flujo_cierre_contabilidad_aviso (tenant_id, anio, mes, estado, version, actualizado_en) "
            "VALUES (%s, 2026, 11, 'cerrado', 1, now()) "
            "ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET estado = 'cerrado', version = 1, actualizado_en = now()",
            (tenant,),
        )

    original_local = puente_cierre._estado_local
    original_remota = puente_cierre._config_remota
    original_traer = puente.traer_estado_cierre_contabilidad
    puente_cierre._estado_local = lambda *a, **k: None
    puente_cierre._config_remota = lambda *a, **k: ("http://127.0.0.1:9", "token-prueba")
    def contabilidad_caida(*a, **k):
        raise puente.ErrorPuente("Contabilidad no responde (prueba F1).")
    puente.traer_estado_cierre_contabilidad = contabilidad_caida
    try:
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            estado = puente_cierre.estado_periodo(con, tenant, __import__("datetime").date(2026, 11, 20))
        revisar(
            estado.get("estado") == "cerrado",
            f"con aviso local cerrado y Contabilidad caída, estado_periodo devuelve cerrado ({estado.get('estado')})",
        )
        resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u])
    finally:
        puente_cierre._estado_local = original_local
        puente_cierre._config_remota = original_remota
        puente.traer_estado_cierre_contabilidad = original_traer

    revisar(bool(resultados) and resultados[0].get("omitida") is True, f"el complemento de mes cerrado se omite sin provisional ({resultados})")
    revisar(not regresos_vigentes(tenant), "no queda regreso vigente en la factura de mes cerrado")
    revisar(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO", "la factura sigue LISTO")
    revisar(segundas_vigentes(tenant) == 1, "la segunda revisión sigue vigente")


def prueba_f1_provisional_retirable() -> None:
    print("F1b: provisional de mes cerrado se retira en pasada y ciclo conservando la segunda revisión")
    # Pasada: 3 facturas LISTO, mes cerrado, primera vuelta con Contabilidad caída.
    tenant, tok = crear_empresa(RNC_F1B, "Regresión F1 pasada")
    us = ["e2000001-0000-4000-8000-000000000001", "e2000001-0000-4000-8000-000000000002", "e2000001-0000-4000-8000-000000000003"]
    for i, u in enumerate(us, start=1):
        agregar_oc(tenant, u)
        subir_xml(tok["admin"], RNC_F1B, u, folio=f"971{i}")
    procesar_todo(tenant)
    for u in us:
        completar_segunda_revision(tenant, tok, u)
    cerrar_periodo_sql(tenant, 2026, 11)
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave = %s", (f"reauditoria_listos_048:{tenant}",))
    puente_cierre.estado_periodo = estado_no_verificable
    try:
        primera = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant)
    finally:
        puente_cierre.estado_periodo = estado_periodo_original
    revisar(
        primera.get("completada") is False and len(regresos_vigentes(tenant)) == 3,
        f"la primera pasada con Contabilidad caída deja 3 provisionales y no completa ({primera})",
    )
    revisar(segundas_vigentes(tenant) == 3, f"el provisional no anula las segundas revisiones ({segundas_vigentes(tenant)})")
    segunda = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant)
    revisar(
        segunda.get("completada") is True and segunda.get("omitidas_cierre") == 3 and segunda.get("revisadas") == 0,
        f"la segunda pasada confirma cerrado, omite las 3 y no las suma en revisadas ({segunda})",
    )
    revisar(not regresos_vigentes(tenant), "la segunda pasada retira los 3 provisionales")
    revisar(
        all(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO" for u in us)
        and segundas_vigentes(tenant) == 3,
        "las 3 facturas vuelven a LISTO con sus segundas revisiones vigentes",
    )

    # Ciclo: una factura con provisional sobre mes cerrado; al volver Contabilidad se retira.
    tenant_c, tok_c = crear_empresa(RNC_F1BC, "Regresión F1 ciclo")
    uc = "e2100001-0000-4000-8000-000000000001"
    agregar_oc(tenant_c, uc)
    subir_xml(tok_c["admin"], RNC_F1BC, uc, folio="9721")
    procesar_todo(tenant_c)
    completar_segunda_revision(tenant_c, tok_c, uc)
    cerrar_periodo_sql(tenant_c, 2026, 11)
    puente_cierre.estado_periodo = estado_no_verificable
    try:
        resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant_c, [uc])
    finally:
        puente_cierre.estado_periodo = estado_periodo_original
    revisar(
        bool(resultados) and resultados[0].get("pendiente_reintento") is True
        and len(regresos_vigentes(tenant_c)) == 1 and segundas_vigentes(tenant_c) == 1,
        "el provisional del complemento se crea sin anular la segunda revisión",
    )
    ciclo = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_c)
    revisar(
        int(ciclo.get("reintentos_pendientes") or 0) >= 1 and not regresos_vigentes(tenant_c)
        and detalle_control(tenant_c, uc)["resultado_efectivo"]["estado"] == "LISTO"
        and segundas_vigentes(tenant_c) == 1,
        f"el ciclo retira el provisional y devuelve LISTO con segunda revisión ({ciclo.get('reintentos_pendientes')})",
    )


def prueba_f1_cierre_en_curso() -> None:
    print("F1c/A: cierre en curso no libera la constancia; el complemento queda en cola")
    tenant, tok = crear_empresa(RNC_F1C, "Regresión F1 cierre en curso")
    u = "e3000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u)
    subir_xml(tok["admin"], RNC_F1C, u, folio="9731")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u)
    insertar_complemento_rep(tenant, RNC_F1C, u)
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        c1 = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    revisar(bool(c1.get("otorgada")), "la constancia se crea antes del complemento")
    cid = (c1.get("constancia") or {}).get("id")
    resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u])
    revisar(
        bool(resultados) and resultados[0].get("motivo_cierre") == "cierre_en_curso"
        and resultados[0].get("en_cola") is True,
        f"el complemento durante la constancia queda en cola ({resultados})",
    )
    revisar(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO", "la factura sigue LISTO mientras dura el cierre")
    revisar(not regresos_vigentes(tenant), "no se crea regreso provisional que altere la factura")
    revisar(segundas_vigentes(tenant) == 1, "la segunda revisión sigue vigente")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        activa = puente_cierre.constancia_activa(con, tenant, 2026, 11)
        revisar(activa is not None and str(activa["id"]) == str(cid) and activa["estado"] == "vigente", "la constancia sigue vigente; no se libera")
        try:
            puente_cierre.resolver_constancia(con, tenant, cid, "verificar")
            fallo = None
        except ErrorPanel as error:
            fallo = error
        revisar(
            fallo is not None and getattr(fallo, "status", None) == 409,
            f"con pendientes de cierre, la constancia no se puede verificar ({getattr(fallo, 'codigo', None)})",
        )
        con.commit()
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        c2 = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    revisar(
        c2.get("otorgada") is False and c2.get("codigo") == "pendientes_cierre",
        f"no se otorga constancia con un complemento pendiente ({c2.get('otorgada')}, {c2.get('codigo')})",
    )
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        puente_cierre.resolver_constancia(con, tenant, cid, "liberar")
        con.commit()
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        try:
            puente_cierre.resolver_constancia(con, tenant, cid, "usar")
            fallo_usar = None
        except ErrorPanel as error:
            fallo_usar = error
        revisar(
            fallo_usar is not None and getattr(fallo_usar, "status", None) == 409,
            "usar una constancia ya liberada falla con 409",
        )
        con.commit()
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det = detalle_control(tenant, u)
    codigos = [b.get("codigo") for b in ((det.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det["resultado_efectivo"]["estado"] == "EXCEPCION"
        and any(c and c != "REAUDITORIA_PENDIENTE_CIERRE" for c in codigos),
        f"al liberar el cierre, el ciclo procesa el complemento y recupera el bloqueo real ({codigos})",
    )


def prueba_f2_estatus_sat() -> None:
    print("F2: XML posterior a hoja conserva el estatus confirmado por el SAT")
    tenant, tok = crear_empresa(RNC_F2, "Regresión F2 SAT")
    casos = [
        ("e4000001-0000-4000-8000-000000000021", "cancelado", "cancelada"),
        ("e4000001-0000-4000-8000-000000000022", "no_encontrado", "no_encontrada"),
    ]
    for i, (u, estado, esperado) in enumerate(casos, start=1):
        subir_csv(tok["admin"], f"hoja_{i}.csv", csv_fila(u, RNC_F2))
        procesar_todo(tenant)
        confirmar_sat(tenant, u, estado)
        subir_xml(tok["admin"], RNC_F2, u, folio=f"974{i}")
        procesar_todo(tenant)
        fila = fila_factura(tenant, u)
        revisar(
            fila is not None and fila["procedencia"] == "xml" and fila["tipo"] == "I"
            and fila["estatus_sat"] == esperado,
            f"tras el XML {estado} conserva estatus {esperado} ({fila and fila['estatus_sat']})",
        )
        revisar(
            detalle_control(tenant, u)["resultado_efectivo"]["estado"] != "LISTO",
            f"tras el XML {estado} no queda LISTO ({detalle_control(tenant, u)['resultado_efectivo']['estado']})",
        )
    error, _ = cerrar_mes(tenant)
    revisar(isinstance(error, cierre_mes.ConflictoCierre), "el cierre no procede con la no encontrada y la cancelada excluida")
    # Hoja sin consulta SAT: el XML toma su propio estatus.
    u3 = "e4000001-0000-4000-8000-000000000023"
    subir_csv(tok["admin"], "hoja_sin_sat.csv", csv_fila(u3, RNC_F2))
    procesar_todo(tenant)
    subir_xml(tok["admin"], RNC_F2, u3, folio="9743")
    procesar_todo(tenant)
    fila3 = fila_factura(tenant, u3)
    revisar(
        fila3 is not None and fila3["procedencia"] == "xml" and fila3["estatus_sat"] == "vigente",
        f"hoja sin consulta SAT toma el estatus del XML ({fila3 and fila3['estatus_sat']})",
    )


def prueba_f3_reintento_acotado() -> None:
    print("F3: reintento con presupuesto y corte tras el primer cierre_no_verificable")
    tenant, tok = crear_empresa(RNC_F3, "Regresión F3 reintento")
    us = [f"e500000{i}-0000-4000-8000-00000000000{i}" for i in range(1, 9)]
    for i, u in enumerate(us, start=1):
        agregar_oc(tenant, u)
        subir_xml(tok["admin"], RNC_F3, u, folio=f"975{i}")
    procesar_todo(tenant)
    for u in us:
        paneles_control._registrar_regreso_por_reauditoria_fallida(
            DSN, tenant, u, ErrorPanel("Contabilidad no responde (prueba F3).", 409, "cierre_no_verificable"),
            None, pendiente_cierre=True,
        )
    revisar(len(regresos_vigentes(tenant)) == 8, "quedan 8 provisionales de partida")
    llamadas = {"n": 0}
    def colgada(con, tenant_id, fecha, **kwargs):
        llamadas["n"] += 1
        return {
            "estado": "no_verificable", "verificable": False, "bloquea": True,
            "anio": 2026, "mes": 11, "origen": "prueba",
            "mensaje": "Contabilidad colgada (prueba F3).",
        }
    puente_cierre.estado_periodo = colgada
    t0 = time.monotonic()
    try:
        ciclo = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant, presupuesto_segundos=10)
    finally:
        puente_cierre.estado_periodo = estado_periodo_original
    duracion = time.monotonic() - t0
    revisar(llamadas["n"] == 1, f"con 8 pendientes y Contabilidad colgada solo se intenta una vez por ciclo ({llamadas['n']})")
    revisar(duracion < 2.0, f"el ciclo con Contabilidad colgada no espera por los 8 ({duracion:.2f}s)")
    revisar(len(regresos_vigentes(tenant)) == 8, "los 8 pendientes se conservan para el siguiente ciclo")
    # Al volver el servicio se resuelven todos los pendientes.
    resueltos = 0
    for _ in range(20):
        r = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
        resueltos += int(r.get("reintentos_pendientes") or 0)
        if not regresos_vigentes(tenant):
            break
    revisar(
        not regresos_vigentes(tenant) and resueltos >= 8
        and all(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO" for u in us),
        f"al volver el servicio se resuelven los 8 pendientes ({resueltos})",
    )




def prueba_a_cierre_en_curso_no_libera_constancia() -> None:
    print("A: complemento durante cierre en curso queda en cola sin liberar constancia ni alterar otra factura")
    tenant, tok = crear_empresa(RNC_A, "Regresión A cierre en curso")
    u1 = "e6000001-0000-4000-8000-000000000001"
    u2 = "e6000001-0000-4000-8000-000000000002"
    for i, u in enumerate((u1, u2), start=1):
        agregar_oc(tenant, u)
        subir_xml(tok["admin"], RNC_A, u, folio=f"976{i}")
    procesar_todo(tenant)
    for u in (u1, u2):
        completar_segunda_revision(tenant, tok, u)
    insertar_complemento_rep(tenant, RNC_A, u1)
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        creada = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    revisar(bool(creada.get("otorgada")), "la constancia se crea antes del complemento")
    cid = (creada.get("constancia") or {}).get("id")
    resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u1])
    revisar(
        bool(resultados) and resultados[0].get("en_cola") is True
        and resultados[0].get("motivo_cierre") == "cierre_en_curso",
        f"el complemento queda en cola durante el cierre ({resultados})",
    )
    revisar(detalle_control(tenant, u1)["resultado_efectivo"]["estado"] == "LISTO", "u1 sigue LISTO mientras dura el cierre")
    revisar(detalle_control(tenant, u2)["resultado_efectivo"]["estado"] == "LISTO", "u2 sigue LISTO mientras dura el cierre")
    revisar(not regresos_vigentes(tenant), "no se crea regreso provisional durante el cierre")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        activa = puente_cierre.constancia_activa(con, tenant, 2026, 11)
        revisar(activa is not None and str(activa["id"]) == str(cid), "la constancia sigue vigente y no se libera")
        try:
            puente_cierre.resolver_constancia(con, tenant, cid, "verificar")
            fallo = None
        except ErrorPanel as error:
            fallo = error
        revisar(fallo is not None and getattr(fallo, "status", None) == 409, "la reverificación de la constancia detecta el pendiente y falla con 409")
        con.commit()
    # Cambiar otra factura sigue bloqueado por la constancia vigente.
    r_cambio = cliente.post(
        f"/api/v1/paneles/control/facturas/{u2}/ajustes",
        headers=cabecera(tok["admin"]),
        json={"tipo": "resultado", "valor": "EXCEPCION", "motivo": "intento durante cierre en curso"},
    )
    revisar(r_cambio.status_code == 409, f"cambiar el resultado de otra factura sigue en 409 ({r_cambio.status_code})")
    revisar(detalle_control(tenant, u2)["resultado_efectivo"]["estado"] == "LISTO", "u2 conserva LISTO")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        puente_cierre.resolver_constancia(con, tenant, cid, "liberar")
        con.commit()
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det_u1 = detalle_control(tenant, u1)
    codigos = [b.get("codigo") for b in ((det_u1.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det_u1["resultado_efectivo"]["estado"] == "EXCEPCION" and any(c in ("REP_CADENA_SALDOS", "REP_PADRE_PUE") for c in codigos),
        f"al terminar el cierre, el ciclo procesa el complemento y aplica el bloqueo real ({codigos})",
    )
    with psycopg.connect(DSN) as con:
        segunda_u2 = int(con.execute(
            "SELECT count(*) FROM flujo_segunda_revision sr JOIN facturas f ON f.id = sr.factura_id "
            " WHERE sr.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) AND sr.estado = 'vigente'",
            (tenant, u2),
        ).fetchone()[0])
    revisar(detalle_control(tenant, u2)["resultado_efectivo"]["estado"] == "LISTO" and segunda_u2 == 1, "u2 conserva LISTO y su segunda revisión vigente")


def prueba_b_aviso_cerrado_atrasado() -> None:
    print("B: aviso cerrado atrasado deja pendiente que no altera la factura y bloquea el cierre hasta resolverse")
    tenant, tok = crear_empresa(RNC_B, "Regresión B aviso atrasado")
    u = "e7000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u)
    subir_xml(tok["admin"], RNC_B, u, folio="9771")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u)
    insertar_complemento_rep(tenant, RNC_B, u)
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "INSERT INTO flujo_cierre_contabilidad_aviso (tenant_id, anio, mes, estado, version, actualizado_en) "
            "VALUES (%s, 2026, 11, 'cerrado', 1, now()) "
            "ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET estado = 'cerrado', version = 1, actualizado_en = now()",
            (tenant,),
        )
    resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u])
    revisar(
        bool(resultados) and resultados[0].get("omitida") is True,
        f"con aviso cerrado atrasado el complemento se omite ({resultados})",
    )
    revisar(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO", "el pendiente no altera la factura")
    revisar(not regresos_vigentes(tenant) and segundas_vigentes(tenant) == 1, "el pendiente no altera revisiones ni crea regresos")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        constancia = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    revisar(
        constancia.get("otorgada") is False and constancia.get("codigo") == "pendientes_cierre",
        f"el cierre no se otorga con pendiente sin resolver ({constancia.get('otorgada')}, {constancia.get('codigo')})",
    )
    # Contabilidad confirma que el mes está abierto (reapertura): el aviso local se corrige y el pendiente se ejecuta.
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "UPDATE flujo_cierre_contabilidad_aviso SET estado='abierto', version=2, actualizado_en=now() "
            "WHERE tenant_id=%s AND anio=2026 AND mes=11",
            (tenant,),
        )
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det = detalle_control(tenant, u)
    codigos = [b.get("codigo") for b in ((det.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det["resultado_efectivo"]["estado"] == "EXCEPCION" and any(c in ("REP_CADENA_SALDOS", "REP_PADRE_PUE") for c in codigos),
        f"al confirmarse abierto, el pendiente se ejecuta y aparece el bloqueo real ({codigos})",
    )


def prueba_c_reapertura_revisa_complementos() -> None:
    print("C: reabrir el mes revisa los complementos que llegaron con el mes cerrado")
    tenant, tok = crear_empresa(RNC_C, "Regresión C reapertura")
    u = "e8000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u)
    subir_xml(tok["admin"], RNC_C, u, folio="9781")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u)
    insertar_complemento_rep(tenant, RNC_C, u)
    cerrar_periodo_sql(tenant, 2026, 11)
    resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u])
    revisar(
        bool(resultados) and resultados[0].get("omitida") is True,
        f"con el mes cerrado el complemento se omite ({resultados})",
    )
    revisar(detalle_control(tenant, u)["resultado_efectivo"]["estado"] == "LISTO", "sin reabrir, el mes cerrado no cambia")
    revisar(not regresos_vigentes(tenant), "sin reabrir no se crea regreso")
    # Reabrir el periodo: desaparece el estado cerrado local.
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM cierres_contables_estado WHERE tenant_id=%s AND periodo_anio=2026 AND periodo_mes=11", (tenant,))
    paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    det = detalle_control(tenant, u)
    codigos = [b.get("codigo") for b in ((det.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det["resultado_efectivo"]["estado"] == "EXCEPCION" and any(c in ("REP_CADENA_SALDOS", "REP_PADRE_PUE") for c in codigos),
        f"tras reabrir y un ciclo, la factura queda en EXCEPCION con el bloqueo real ({codigos})",
    )
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        constancia = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    revisar(constancia.get("otorgada") is False, "el segundo cierre no procede mientras la factura está en EXCEPCION")


def prueba_b_aviso_abierto_sincroniza() -> None:
    print("B2: si Contabilidad confirma abierto, se corrige el aviso local cerrado")
    tenant, tok = crear_empresa(RNC_B2, "Regresión B aviso abierto")
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "INSERT INTO flujo_cierre_contabilidad_aviso (tenant_id, anio, mes, estado, version, actualizado_en) "
            "VALUES (%s, 2026, 11, 'cerrado', 1, now()) "
            "ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET estado = 'cerrado', version = 1, actualizado_en = now()",
            (tenant,),
        )
    original_remota = puente_cierre._config_remota
    original_traer = puente.traer_estado_cierre_contabilidad
    puente_cierre._config_remota = lambda *a, **k: ("http://127.0.0.1:9", "token-prueba")
    from datetime import datetime, timezone
    puente.traer_estado_cierre_contabilidad = lambda *a, **k: {
        "servicio": "contabilidad",
        "periodo": {"anio": 2026, "mes": 11},
        "cerrado": False,
        "version": 2,
        "generado_en": datetime.now(timezone.utc).isoformat(),
    }
    try:
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            estado = puente_cierre.estado_periodo(con, tenant, __import__("datetime").date(2026, 11, 20))
            con.commit()
    finally:
        puente_cierre._config_remota = original_remota
        puente.traer_estado_cierre_contabilidad = original_traer
    revisar(estado.get("estado") == "abierto", f"estado_periodo devuelve abierto ({estado.get('estado')})")
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        fila = con.execute(
            "SELECT estado, version FROM flujo_cierre_contabilidad_aviso WHERE tenant_id=%s AND anio=2026 AND mes=11",
            (tenant,),
        ).fetchone()
    revisar(fila is not None and fila["estado"] == "abierto", f"el aviso local se actualiza a abierto ({dict(fila) if fila else None})")


def prueba_e1_pendiente_falla_reauditoria_visible() -> None:
    print("E1: pendiente que no se puede reauditar crea regreso visible y el cierre nombra factura y motivo")
    tenant, tok = crear_empresa(RNC_E1, "Regresión E1 pendiente visible")
    u = "ea000001-0000-4000-8000-000000000001"
    agregar_oc(tenant, u)
    subir_xml(tok["admin"], RNC_E1, u, folio="9793")
    procesar_todo(tenant)
    completar_segunda_revision(tenant, tok, u)
    insertar_complemento_rep(tenant, RNC_E1, u)
    cerrar_periodo_sql(tenant, 2026, 11)
    resultados = paneles_control.reauditar_facturas_afectadas(DSN, tenant, [u])
    revisar(bool(resultados) and resultados[0].get("omitida") is True, "el complemento en mes cerrado queda pendiente")
    # La negativa mientras sigue pendiente ya nombra la factura y el motivo.
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        pendiente = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    faltantes = (pendiente.get("resumen") or {}).get("faltantes") or []
    revisar(
        pendiente.get("otorgada") is False and pendiente.get("codigo") == "pendientes_cierre"
        and any(str(f.get("uuid_cfdi", "")).lower() == u.lower() and f.get("motivo") for f in faltantes),
        f"el cierre pendiente incluye faltantes con factura y motivo ({faltantes})",
    )
    # Reabrir y provocar que la reauditoría falle de forma permanente (sin procedencia ni archivo).
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM cierres_contables_estado WHERE tenant_id=%s AND periodo_anio=2026 AND periodo_mes=11", (tenant,))
        con.execute(
            "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
            " WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant, u),
        )
    original_recuperar = paneles_control._recuperar_procedencia_guardada
    paneles_control._recuperar_procedencia_guardada = lambda *a, **k: None
    try:
        for _ in range(2):
            paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
    finally:
        paneles_control._recuperar_procedencia_guardada = original_recuperar
    det = detalle_control(tenant, u)
    codigos = [b.get("codigo") for b in ((det.get("regreso_revision") or {}).get("bloqueos_detalle") or [])]
    revisar(
        det["resultado_efectivo"]["estado"] == "EXCEPCION" and "REAUDITORIA_NO_VERIFICABLE" in codigos,
        f"la falla permanente deja la factura en EXCEPCION con REAUDITORIA_NO_VERIFICABLE ({codigos})",
    )
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        negativa = puente_cierre.crear_constancia(con, tenant, 2026, 11)
        con.commit()
    faltantes2 = (negativa.get("resumen") or {}).get("faltantes") or []
    revisar(
        negativa.get("otorgada") is False
        and any(str(f.get("uuid_cfdi", "")).lower() == u.lower() and f.get("motivo") for f in faltantes2),
        f"el 409 del cierre nombra la factura y el motivo ({negativa.get('codigo')}, {faltantes2})",
    )


def prueba_d_empresas_no_se_bloquean() -> None:
    print("D: tras el corte de una empresa, las demás se revisan en el mismo ciclo")
    from uuid import UUID
    # A con UUID menor que B para reproducir el orden que bloqueaba a B.
    while True:
        ta, tok_a = crear_empresa(RNC_DA, "Regresión D empresa A")
        tb, tok_b = crear_empresa(RNC_DB, "Regresión D empresa B")
        if UUID(ta) < UUID(tb):
            break
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = ANY(%s)", ([RNC_DA, RNC_DB],))
    ua = "e9000001-0000-4000-8000-000000000001"
    agregar_oc(ta, ua)
    subir_xml(tok_a["admin"], RNC_DA, ua, folio="9791")
    procesar_todo(ta)
    completar_segunda_revision(ta, tok_a, ua)
    paneles_control._registrar_regreso_por_reauditoria_fallida(
        DSN, ta, ua, ErrorPanel("Contabilidad A no responde (prueba D).", 409, "cierre_no_verificable"),
        None, pendiente_cierre=True,
    )
    ub = "e9000002-0000-4000-8000-000000000001"
    agregar_oc(tb, ub)
    subir_xml(tok_b["admin"], RNC_DB, ub, folio="9792")
    procesar_todo(tb)
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "INSERT INTO flujo_cierre_parametros (tenant_id, dias_habiles_segunda_revision) VALUES (%s, 30) "
            "ON CONFLICT (tenant_id) DO UPDATE SET dias_habiles_segunda_revision = 30",
            (tb,),
        )
        con.execute(
            "INSERT INTO flujo_cierre_fechas (tenant_id, anio, mes, fecha_prevista) VALUES (%s, 2026, 11, '2026-12-20') "
            "ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET fecha_prevista = '2026-12-20'",
            (tb,),
        )
    llamadas_a = {"n": 0}
    def estado_d(con, tenant_id, fecha, **kwargs):
        if str(tenant_id) == str(ta) and fecha and int(fecha.year) == 2026 and int(fecha.month) == 11:
            llamadas_a["n"] += 1
            return {
                "estado": "no_verificable", "verificable": False, "bloquea": True,
                "anio": 2026, "mes": 11, "origen": "prueba",
                "mensaje": "Contabilidad A caída (prueba D).",
            }
        return estado_periodo_original(con, tenant_id, fecha)
    puente_cierre.estado_periodo = estado_d
    try:
        t0 = time.monotonic()
        ciclo = paneles_control.ejecutar_ciclo_segunda_revision(DSN, presupuesto_segundos=10)
        duracion = time.monotonic() - t0
    finally:
        puente_cierre.estado_periodo = estado_periodo_original
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        sis_b = con.execute(
            "SELECT count(*) AS n FROM flujo_segunda_revision_auditoria WHERE tenant_id=%s", (tb,)
        ).fetchone()["n"]
    revisar(llamadas_a["n"] == 1, f"la empresa A solo intenta una vez en el ciclo ({llamadas_a['n']})")
    revisar(sis_b >= 1, f"la empresa B recibe su revisión en el mismo ciclo ({sis_b})")
    revisar(duracion < 15.0, f"el ciclo termina dentro de 15 s ({duracion:.2f}s)")
    revisar(int(ciclo.get("tenants") or 0) >= 2, f"el ciclo recorrió ambas empresas ({ciclo.get('tenants')})")


def main() -> int:
    aplicar_migraciones()
    limpiar()
    try:
        prueba_f1_aviso_local()
        prueba_f1_provisional_retirable()
        prueba_f1_cierre_en_curso()
        prueba_f2_estatus_sat()
        prueba_f3_reintento_acotado()
        prueba_a_cierre_en_curso_no_libera_constancia()
        prueba_b_aviso_cerrado_atrasado()
        prueba_b_aviso_abierto_sincroniza()
        prueba_c_reapertura_revisa_complementos()
        prueba_e1_pendiente_falla_reauditoria_visible()
        prueba_d_empresas_no_se_bloquean()
    finally:
        limpiar()
    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de regresiones de paneles pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
