"""Pruebas de las correcciones del dictamen c-my2sm0l6-4680 (6d87f1e).

Cubre A1 (candados contra cierre), A2 (hoja no pisa XML y cancelación exige
SAT), M1 (pasada con reintento de fallidas), M2 (lista paginada), M3 (ciclo
reaudita históricos y cambios) y M4 (ciclo no repite trabajo ni frena la cola).

    python engine/pruebas_paneles_dictamen.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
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

PAC_DIR = pathlib.Path(tempfile.mkdtemp(prefix="paneles_dic_pac_"))
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ["AUDITORIA_PAC_MODO"] = "simulado"
os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(PAC_DIR)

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

RFC = "DIC260220DD1"
RFC_M = "DIC260220MM2"
PWD = "Clave-Paneles-Dictamen-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(email: str, rfc: str = RFC) -> str:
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
        con.execute("DELETE FROM tenants WHERE rfc = ANY(%s)", ([RFC, RFC_M],))
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave LIKE 'reauditoria_listos_%'")
        con.execute("DELETE FROM flujo_worker_latido WHERE servicio = 'auditoria'")


def crear_empresa(rfc: str = RFC, nombre: str = "Dictamen Paneles") -> tuple[str, dict[str, str]]:
    tenant = str(api_cli.crear_empresa(nombre, rfc))
    api_cli.crear_usuario(rfc, f"admin.{rfc.lower()}@prueba.mx", "Admin Dict", "administrador", PWD)
    api_cli.crear_usuario(rfc, f"fiscal.{rfc.lower()}@prueba.mx", "Fiscal Dict", "fiscalista", PWD)
    api_cli.crear_usuario(rfc, f"auditor.{rfc.lower()}@prueba.mx", "Auditor Dict", "auditor", PWD)
    api_cli.crear_usuario(rfc, f"captura.{rfc.lower()}@prueba.mx", "Captura Dict", "capturista", PWD)
    return tenant, {
        "admin": login(f"admin.{rfc.lower()}@prueba.mx", rfc),
        "fiscal": login(f"fiscal.{rfc.lower()}@prueba.mx", rfc),
        "auditor": login(f"auditor.{rfc.lower()}@prueba.mx", rfc),
        "captura": login(f"captura.{rfc.lower()}@prueba.mx", rfc),
    }


def subir_xml(token: str, uuid_cfdi: str, nombre_archivo: str = "01_pue_correcta.xml", folio: str = "9801") -> str:
    texto = (FIX / nombre_archivo).read_text(encoding="utf-8")
    original = {
        "01_pue_correcta.xml": "11111111-1111-1111-1111-111111111111",
        "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
    }[nombre_archivo]
    texto = texto.replace(original, uuid_cfdi)
    texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
    )
    assert r.status_code == 202, r.text
    return r.json()["trabajo"]["id"]


def subir_csv(token: str, nombre: str, contenido: str) -> dict:
    r = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (nombre, contenido.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 202, r.text
    return r.json()["trabajo"]


def procesar_empresa(tenant_id: str, veces: int = 1) -> list[dict]:
    salidas = []
    for _ in range(veces):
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
            "VALUES (%s, %s, 'OC-DICT', 'NDI150203K21', %s, true)",
            (tenant_id, uuid_cfdi, monto),
        )


def fila_factura(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return dict(con.execute(
            "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, uuid_cfdi),
        ).fetchone())


def ultima_auditoria(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        a = con.execute(
            "SELECT a.* FROM auditorias a JOIN facturas f ON f.id = a.factura_id "
            "WHERE a.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) "
            "ORDER BY a.ejecutada_en DESC, a.id DESC LIMIT 1",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        return dict(a) if a else None


def evidencia_cancelacion_sat(tenant_id: str, uuid_cfdi: str, estado: str = "cancelado") -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        fila = con.execute(
            "SELECT id, uuid_cfdi, rfc_emisor, rfc_receptor, total FROM facturas "
            "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        assert fila, f"No existe la factura {uuid_cfdi}"
        con.execute(
            "INSERT INTO sat_estatus_cfdi "
            "(tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado, "
            " estado_anterior, codigo, mensaje) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, 'vigente', 'SAT-PRUEBA', 'consulta SAT de prueba')",
            (tenant_id, fila[0], fila[1], fila[2], fila[3], fila[4], estado),
        )
        if estado == "cancelado":
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND id = %s",
                (tenant_id, fila[0]),
            )


def main() -> int:
    aplicar_migraciones()
    limpiar()
    tenant, tok = crear_empresa()
    try:
        print("A1: candados de cambio contra constancia y revalidación")
        u1 = "d1000001-0000-4000-8000-000000000001"
        agregar_oc(tenant, u1)
        subir_xml(tok["admin"], u1, folio="9901")
        procesar_empresa(tenant)
        revisar(ultima_auditoria(tenant, u1)["estado"] == "LISTO", "la factura de prueba A1 parte LISTO sin segunda revisión")
        # Un cambio sostiene el candado compartido; la constancia espera y al
        # obtenerlo vuelve a revisar (aquí falta la segunda revisión).
        resultado_hilo: dict = {}
        with psycopg.connect(DSN, row_factory=dict_row) as con_a:
            con_a.execute("SET ROLE rol_app")
            con_a.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            puente_cierre.bloquear_cambio_periodo(con_a, tenant, 2026, 11)
            def pedir_constancia():
                try:
                    with psycopg.connect(DSN, row_factory=dict_row) as con_b:
                        con_b.execute("SET ROLE rol_app")
                        con_b.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                        resultado_hilo["valor"] = puente_cierre.crear_constancia(con_b, tenant, 2026, 11)
                except Exception as error:  # noqa: BLE001
                    resultado_hilo["error"] = error
            hilo = threading.Thread(target=pedir_constancia)
            hilo.start()
            time.sleep(0.35)
            revisar(hilo.is_alive(), "la constancia espera al candado compartido de un cambio en curso")
            con_a.commit()
        hilo.join(timeout=10)
        revisar(
            not hilo.is_alive() and (resultado_hilo.get("valor") or {}).get("otorgada") is False,
            "al liberar el candado, la constancia revalida y rechaza si falta la segunda revisión",
        )
        # Ahora sí damos segunda revisión y probamos el candado exclusivo.
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
        r_seg = cliente.post(
            f"/api/v1/paneles/control/facturas/{u1}/segunda-revision",
            headers=cabecera(tok["fiscal"]), json={"motivo": "confirmación para prueba de candado A1"},
        )
        revisar(r_seg.status_code == 201, f"la factura queda corroborada antes de probar el cierre ({r_seg.status_code})")
        with psycopg.connect(DSN, row_factory=dict_row) as con_a:
            con_a.execute("SET ROLE rol_app")
            con_a.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            creada = puente_cierre.crear_constancia(con_a, tenant, 2026, 11)
            revisar(creada.get("otorgada") is True, "la constancia se reserva con el candado exclusivo")
            constancia_id = (creada.get("constancia") or {}).get("id")
            admin_id = con_a.execute(
                "SELECT id FROM usuarios WHERE tenant_id = %s AND email = %s",
                (tenant, f"admin.{RFC.lower()}@prueba.mx"),
            ).fetchone()["id"]
            caja: dict = {}
            def intentar_ajuste():
                try:
                    with psycopg.connect(DSN, row_factory=dict_row) as con_b:
                        con_b.execute("SET ROLE rol_app")
                        con_b.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                        caja["valor"] = paneles_control.crear_ajuste(
                            con_b, bitacora.registrar_evento, tenant, admin_id, u1,
                            tipo="resultado", valor="EXCEPCION", motivo="intento durante constancia",
                        )
                except Exception as error:  # noqa: BLE001
                    caja["error"] = error
            hilo2 = threading.Thread(target=intentar_ajuste)
            hilo2.start()
            time.sleep(0.35)
            revisar(hilo2.is_alive(), "un ajuste espera a que termine la constancia en curso")
            con_a.commit()
        hilo2.join(timeout=10)
        error_ajuste = caja.get("error")
        revisar(
            not hilo2.is_alive()
            and getattr(error_ajuste, "status", None) == 409
            and getattr(error_ajuste, "codigo", None) in ("cierre_en_curso", "periodo_cerrado"),
            "al liberar la constancia, el ajuste ve el cierre y responde 409 sin cambiar la factura",
        )
        revisar(ultima_auditoria(tenant, u1)["estado"] == "LISTO", "el ajuste rechazado no deja la factura en EXCEPCIÓN")
        with psycopg.connect(DSN, row_factory=dict_row) as con_b:
            con_b.execute("SET ROLE rol_app")
            con_b.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            puente_cierre.resolver_constancia(con_b, tenant, constancia_id, "liberar")
            con_b.commit()
        # Una carga nueva bajo constancia vigente también se rechaza.
        with psycopg.connect(DSN, row_factory=dict_row) as con_a:
            con_a.execute("SET ROLE rol_app")
            con_a.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            aux = puente_cierre.crear_constancia(con_a, tenant, 2026, 11)
            con_a.commit()
        u_carga = "d1000001-0000-4000-8000-0000000000c1"
        subir_xml(tok["admin"], u_carga, folio="99c1")
        salida_carga = worker.procesar_siguiente(tenant_id=tenant)
        revisar(
            salida_carga is not None and salida_carga["estado"] == "fallido"
            and "cierre" in (salida_carga.get("error") or "").lower(),
            "una carga manual no entra mientras hay constancia de cierre vigente",
        )
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE flujo_cierre_constancias SET estado='liberada', liberada_en=now() WHERE id=%s", (aux["constancia"]["id"],))

        print("A2: hoja no pisa factura con XML y cancelación exige evidencia SAT")
        u2 = "d1000002-0000-4000-8000-000000000002"
        subir_xml(tok["admin"], u2, nombre_archivo="02_iva_tasa_invalida.xml", folio="9902")
        procesar_empresa(tenant)
        antes = fila_factura(tenant, u2)
        audit_antes = ultima_auditoria(tenant, u2)
        revisar(bool(antes.get("xml_hash")) and antes.get("estatus_sat") == "vigente", "factura con XML vigente lista para probar CSV")
        csv_malo = (
            "UUID,RFC emisor,Nombre emisor,RFC receptor,Fecha,Subtotal,IVA,Total,Moneda,Forma pago,Metodo pago,Tipo,Estatus\n"
            f"{u2},NDI150203K21,Proveedor CSV,{RFC},2026-11-20,5000.00,800.00,5800.00,MXN,03,PUE,T,cancelada\n"
        )
        subir_csv(tok["captura"], "captura_maliciosa_9902.csv", csv_malo)
        salida_csv = worker.procesar_siguiente(tenant_id=tenant)
        revisar(salida_csv is not None and salida_csv["estado"] == "terminado", "el CSV se procesa como importación, no rompe el worker")
        despues = fila_factura(tenant, u2)
        revisar(
            all(despues[k] == antes[k] for k in ("subtotal", "total", "iva_trasladado", "estatus_sat", "tipo", "xml_hash", "procedencia")),
            "el CSV no cambia importes, tipo, estatus ni XML de la factura con XML",
        )
        revisar(ultima_auditoria(tenant, u2)["id"] == audit_antes["id"], "el CSV tampoco crea una auditoría nueva sobre la factura con XML")
        # Factura que solo existe en CSV, marcada cancelada por la hoja: no se excluye sin SAT.
        u3 = "d1000003-0000-4000-8000-000000000003"
        csv_solo = (
            "UUID,RFC emisor,Nombre emisor,RFC receptor,Fecha,Subtotal,IVA,Total,Moneda,Forma pago,Metodo pago,Tipo,Estatus\n"
            f"{u3},NDI150203K21,Proveedor CSV,{RFC},2026-11-20,1000.00,160.00,1160.00,MXN,03,PUE,I,cancelada\n"
        )
        subir_csv(tok["captura"], "cancelada_solo_hoja.csv", csv_solo)
        worker.procesar_siguiente(tenant_id=tenant)
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            lista_sin = paneles_control.listar_segunda_revision(con, tenant, 2026, 11, limite=500)
            u3_excl = next((x for x in lista_sin["excluidas"] if x["uuid_cfdi"].lower() == u3.lower()), None)
            u2_excl = next((x for x in lista_sin["excluidas"] if x["uuid_cfdi"].lower() == u2.lower()), None)
            cierre_antes = None
            try:
                cierre_mes.revisar_segunda_revision(con, tenant, 2026, 11)
            except cierre_mes.ConflictoCierre as error:
                cierre_antes = error
        revisar(u2_excl is None and u3_excl is None, "una cancelada solo por hoja no sale en excluidas")
        revisar(
            isinstance(cierre_antes, cierre_mes.ConflictoCierre)
            and any(f["uuid_cfdi"] == u2 for f in cierre_antes.detalles.get("faltantes", [])),
            "el CSV no permite cerrar el mes: la factura con XML sigue requiriendo revisión",
        )
        evidencia_cancelacion_sat(tenant, u3)
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            lista_con = paneles_control.listar_segunda_revision(con, tenant, 2026, 11, limite=500)
        revisar(
            any(x["uuid_cfdi"].lower() == u3.lower() and x["motivo_exclusion"] == "cancelada" for x in lista_con["excluidas"]),
            "con la respuesta del SAT guardada la cancelación sí sale en excluidas",
        )

        print("M1: pasada histórica con fallas pasajeras y reintento de solo fallidas")
        tenant_m1, tok_m1 = crear_empresa(RFC_M, "Dictamen Paneles M1")
        base = "d1000010-0000-4000-8000-0000000000"
        facturas_m1 = [f"{base}{i:02d}" for i in range(1, 5)]
        for i, uu in enumerate(facturas_m1, start=1):
            agregar_oc(tenant_m1, uu)
            subir_xml(tok_m1["admin"], uu, folio=f"99{i:02d}")
        procesar_empresa(tenant_m1, 4)
        revisar(
            all((ultima_auditoria(tenant_m1, uu) or {}).get("estado") == "LISTO" for uu in facturas_m1),
            "cuatro facturas LISTO listas para la pasada histórica",
        )
        original_reauditar = paneles_control._reauditar_factura_aislada
        llamadas = {"n": 0}
        def falla_pasajera(dsn, tenant_id, uuid_cfdi, usuario_id=None, **kwargs):
            llamadas["n"] += 1
            if llamadas["n"] in (1, 3):
                raise psycopg.OperationalError("caída pasajera de prueba")
            return original_reauditar(dsn, tenant_id, uuid_cfdi, usuario_id, **kwargs)
        paneles_control._reauditar_factura_aislada = falla_pasajera
        try:
            r1 = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant_m1)
        finally:
            paneles_control._reauditar_factura_aislada = original_reauditar
        revisar(
            r1.get("omitida") is False and r1.get("completada") is False
            and len(r1.get("errores") or []) == 2 and len(r1.get("fallidas") or []) == 2,
            "la pasada con dos fallas no se marca completada y guarda solo las dos fallidas",
        )
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            det = con.execute(
                "SELECT detalle FROM flujo_pasadas_panel WHERE clave = %s",
                (f"reauditoria_listos_048:{tenant_m1}",),
            ).fetchone()["detalle"]
        revisar(det.get("completada") is False and det.get("errores") == 2 and len(det.get("procesadas") or []) == 2, "el avance de la pasada queda guardado por factura y el conteo de errores")
        r2 = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant_m1)
        revisar(
            r2.get("omitida") is False and r2.get("completada") is True
            and r2.get("revisadas") == 2 and not (r2.get("errores") or []),
            "la segunda corrida recupera únicamente las dos fallidas sin intervención",
        )
        r3 = paneles_control.ejecutar_pasada_posterior_migracion(DSN, tenant_id=tenant_m1)
        revisar(r3.get("omitida") is True, "con la pasada completa la siguiente corrida se omite")
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            det2 = con.execute(
                "SELECT detalle FROM flujo_pasadas_panel WHERE clave = %s",
                (f"reauditoria_listos_048:{tenant_m1}",),
            ).fetchone()["detalle"]
        revisar(det2.get("completada") is True and det2.get("errores") == 0 and len(det2.get("procesadas") or []) == 4, "la pasada completada guarda las cuatro facturas procesadas y cero errores")

        print("M3: el ciclo reaudita segundas revisiones legadas y cambios de factura")
        u_leg = "d1000020-0000-4000-8000-000000000001"
        u_cam = "d1000020-0000-4000-8000-000000000002"
        for uu, folio in ((u_leg, "9921"), (u_cam, "9922")):
            agregar_oc(tenant, uu)
            subir_xml(tok["admin"], uu, folio=folio)
        procesar_empresa(tenant, 2)
        fic_leg = fila_factura(tenant, u_leg)
        with psycopg.connect(DSN, autocommit=True) as con:
            uadmin = con.execute("SELECT id FROM usuarios WHERE tenant_id = %s AND email = %s", (tenant, f"admin.{RFC.lower()}@prueba.mx")).fetchone()[0]
            con.execute(
                "INSERT INTO flujo_segunda_revision "
                "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, motivo, huella_resultado, huella_factura, estado) "
                "VALUES (%s, %s, %s, 'usuario', %s, 'revisión legada 049', %s, %s, 'vigente')",
                (tenant, fic_leg["id"], u_leg, uadmin, "a" * 64, "b" * 64),
            )
        r_ciclo = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
        revisar(r_ciclo.get("auditadas", 0) >= 2, "el ciclo audita la legada sin auditoría del sistema y la factura nueva")
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            sist_leg = segunda_revision.auditoria_sistema_vigente(con, tenant, fic_leg["id"])
            conf_leg = segunda_revision.segunda_revision_vigente(con, tenant, fic_leg["id"])
            sist_cam = segunda_revision.auditoria_sistema_vigente(con, tenant, fila_factura(tenant, u_cam)["id"])
        revisar(
            sist_leg is not None and conf_leg is None,
            "la legada 049 se invalida y recibe auditoría del sistema que permite confirmar después",
        )
        id_cam_antes = str(sist_cam["id"]) if sist_cam else None
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET nombre_emisor = nombre_emisor || ' CAMBIO' "
                "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
                (tenant, u_cam),
            )
        r_ciclo2 = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            fic_cam = dict(con.execute("SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (tenant, u_cam)).fetchone())
            sist_cam2 = segunda_revision.auditoria_sistema_vigente(con, tenant, fic_cam["id"])
        revisar(
            r_ciclo2.get("auditadas", 0) >= 1 and sist_cam2 is not None
            and str(sist_cam2["id"]) != id_cam_antes
            and sist_cam2.get("huella_factura") == segunda_revision.huella_factura(fic_cam),
            "cuando la factura cambia después de la auditoría, el ciclo la reaudita con la huella nueva",
        )
        r_confirmar = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_leg}/segunda-revision",
            headers=cabecera(tok["fiscal"]), json={"motivo": "confirmación tras corregir la legada 049"},
        )
        revisar(r_confirmar.status_code == 201, "tras la reauditoría automática la legada ya se puede confirmar")

        print("M4: ciclo sin trabajo con 3,000 facturas en EXCEPCIÓN por debajo de 1 s")
        u_base = fila_factura(tenant, u1)
        with psycopg.connect(DSN) as con:
            columnas = [
                r[0] for r in con.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'facturas' "
                    "AND column_name NOT IN ('id', 'uuid_cfdi', 'xml_hash', 'fecha') "
                    "AND is_generated = 'NEVER' ORDER BY ordinal_position"
                ).fetchall()
            ]
        cols_sql = ", ".join(columnas)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                f"INSERT INTO facturas (uuid_cfdi, fecha, {cols_sql}) "
                f"SELECT gen_random_uuid()::text, DATE '2026-10-15', {', '.join('f.' + c for c in columnas)} "
                "FROM facturas f CROSS JOIN generate_series(1, 2999) WHERE f.id = %s",
                (u_base["id"],),
            )
            con.execute(
                "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total) "
                "SELECT tenant_id, id, 'EXCEPCION', 'x', total FROM facturas "
                "WHERE tenant_id = %s AND fecha >= DATE '2026-10-01' AND fecha < DATE '2026-11-01' AND id <> %s",
                (tenant, u_base["id"]),
            )
            con.execute("ANALYZE facturas")
            con.execute("ANALYZE auditorias")
        t0 = time.perf_counter()
        r_vacio = paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant)
        duracion = time.perf_counter() - t0
        print(f"        ciclo sin trabajo: {duracion:.3f}s, auditadas={r_vacio.get('auditadas')}, candidatas={r_vacio.get('candidatas')}")
        revisar(
            r_vacio.get("auditadas") == 0 and duracion < 1.0,
            f"el ciclo con 3,000 facturas en EXCEPCIÓN no repite trabajo y tarda menos de 1 s ({duracion:.3f}s)",
        )

        print("M2: lista de segunda revisión paginada")
        r_pag1 = cliente.get(
            "/api/v1/paneles/control/segunda-revision?anio=2026&mes=11&pagina=1&limite=1",
            headers=cabecera(tok["auditor"]),
        )
        pag1 = r_pag1.json()
        r_pag2 = cliente.get(
            "/api/v1/paneles/control/segunda-revision?anio=2026&mes=11&pagina=2&limite=1",
            headers=cabecera(tok["auditor"]),
        ).json()
        revisar(
            r_pag1.status_code == 200 and len(pag1.get("facturas", [])) <= 1
            and pag1.get("limite") == 1 and pag1.get("pagina") == 1
            and (pag1.get("paginas") or 0) >= 1 and pag1.get("paginacion", {}).get("limite") == 1,
            "la lista respeta pagina y limite y devuelve el resumen completo del periodo",
        )
        revisar(
            r_pag1.status_code == 200 and pag1.get("total", 0) >= 2
            and len(pag1["facturas"]) == 1 and len(r_pag2.get("facturas", [])) == 1
            and pag1["facturas"][0]["uuid_cfdi"] != r_pag2["facturas"][0]["uuid_cfdi"],
            "cada página entrega facturas distintas y no crece con el total del mes",
        )
        r_pag_lim = cliente.get(
            "/api/v1/paneles/control/segunda-revision?anio=2026&mes=11&pagina=1&limite=0",
            headers=cabecera(tok["auditor"]),
        )
        revisar(r_pag_lim.status_code == 400, "un límite inválido se rechaza con 400")
    finally:
        limpiar()
    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas del dictamen de paneles pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
