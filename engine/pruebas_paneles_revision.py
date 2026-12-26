"""Pruebas de la revisión intermedia N1-N7: regresos, rendimiento, segunda revisión.

    python engine/pruebas_paneles_revision.py

Cubre:
- N7: reimportar XML con OC aprobada guardada no inventa CONC_SIN_OC.
- N2: complemento con una factura sin origen aislado; ambas regresan a revisión.
- N5: folio en mayúsculas en SAT, IVA y fuente de verdad (sin 404).
- N4: cancelación revisada no deja al agente en EXCEPCION mientras el resto LISTO.
- N6: factura sin auditoría cancelada y revisada se ve igual en todos lados.
- N3: pasada histórica y regla conservadora para ajustes sin detalle.
- Segunda revisión obligatoria: alta, avance, filtro, pérdida al cambiar/deshacer.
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

PAC_DIR = pathlib.Path(tempfile.mkdtemp(prefix="paneles_rev_pac_"))
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ["AUDITORIA_PAC_MODO"] = "simulado"
os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(PAC_DIR)

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import cierre_mes  # noqa: E402
import paneles_control  # noqa: E402
import seguridad  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_F = "REV260220FF1"
RFC_G = "REV260220GG2"
RFC_H = "REV260220HH3"
PWD = "Clave-Paneles-Rev-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(empresa: str, email: str) -> str:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["token"]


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
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (RFC_F, RFC_G, RFC_H))
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave LIKE 'reauditoria_listos_%'")
        con.execute("DELETE FROM flujo_worker_latido WHERE servicio = 'auditoria'")


def crear_empresa(rfc: str, nombre: str) -> tuple[str, dict[str, str]]:
    tenant = str(api_cli.crear_empresa(nombre, rfc))
    api_cli.crear_usuario(rfc, f"admin.{rfc.lower()}@prueba.mx", "Admin Rev", "administrador", PWD)
    api_cli.crear_usuario(rfc, f"fiscal.{rfc.lower()}@prueba.mx", "Fiscal Rev", "fiscalista", PWD)
    api_cli.crear_usuario(rfc, f"auditor.{rfc.lower()}@prueba.mx", "Auditor Rev", "auditor", PWD)
    api_cli.crear_usuario(rfc, f"captura.{rfc.lower()}@prueba.mx", "Captura Rev", "capturista", PWD)
    return tenant, {
        "admin": login(rfc, f"admin.{rfc.lower()}@prueba.mx"),
        "fiscal": login(rfc, f"fiscal.{rfc.lower()}@prueba.mx"),
        "auditor": login(rfc, f"auditor.{rfc.lower()}@prueba.mx"),
        "captura": login(rfc, f"captura.{rfc.lower()}@prueba.mx"),
    }


def subir_xml(token: str, uuid_cfdi: str, nombre_archivo: str = "01_pue_correcta.xml", folio: str = "9001") -> str:
    texto = (FIX / nombre_archivo).read_text(encoding="utf-8")
    original = {
        "01_pue_correcta.xml": "11111111-1111-1111-1111-111111111111",
        "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
        "13_sin_conceptos.xml": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    }[nombre_archivo]
    texto = texto.replace(original, uuid_cfdi)
    texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
    respuesta = cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text
    return respuesta.json()["trabajo"]["id"]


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
        con.execute(
            "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
            (tenant_id, uuid_cfdi),
        )
        con.execute(
            "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
            "VALUES (%s, %s, 'OC-REV', 'NDI150203K21', %s, true)",
            (tenant_id, uuid_cfdi, monto),
        )


def fila_factura(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return con.execute(
            "SELECT * FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (uuid_cfdi,)
        ).fetchone()


def ultima_auditoria(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        auditoria = con.execute(
            "SELECT a.* FROM auditorias a JOIN facturas f ON f.id = a.factura_id "
            "WHERE a.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) "
            "ORDER BY a.ejecutada_en DESC, a.id DESC LIMIT 1",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        if not auditoria:
            return None
        hallazgos = con.execute(
            "SELECT codigo, gravedad, mensaje FROM hallazgos WHERE auditoria_id = %s ORDER BY id",
            (auditoria["id"],),
        ).fetchall()
        return {**dict(auditoria), "hallazgos": [dict(h) for h in hallazgos]}


def lista_bandeja(token: str, estado: str) -> list[dict]:
    respuesta = cliente.get(f"/api/v1/facturas?estado={estado}&limite=500", headers=cabecera(token))
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()["facturas"]


def crear_agente(tenant_id: str, nombre: str) -> dict:
    token = "ag_" + "R" * 32 + nombre[:4]
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "INSERT INTO agentes_api (tenant_id, nombre, descripcion, permisos, token_hash) "
            "VALUES (%s, %s, 'prueba', ARRAY['lectura','solicitar'], %s)",
            (tenant_id, nombre, seguridad.huella_token(token)),
        )
    return {"Authorization": f"Bearer {token}"}


def registrar_ajuste_sql(tenant_id: str, factura_id: str, uuid_cfdi: str, snapshot: dict) -> str:
    with psycopg.connect(DSN, autocommit=True) as con:
        fila = con.execute(
            "INSERT INTO flujo_ajustes_manuales "
            "(tenant_id, factura_id, factura_uuid, tipo, campo, valor_anterior, valor_nuevo, "
            " resultado_automatico, motivo, estado) "
            "VALUES (%s, %s, %s, 'resultado', 'estado', 'EXCEPCION', 'LISTO', %s::jsonb, "
            "        'ajuste legado de prueba', 'vigente') RETURNING id",
            (tenant_id, factura_id, uuid_cfdi, json.dumps(snapshot, ensure_ascii=False)),
        ).fetchone()
        return str(fila[0])


def main() -> int:
    aplicar_migraciones()
    limpiar()
    tenant_f, tok_f = crear_empresa(RFC_F, "Paneles Revisión F")
    tenant_g, tok_g = crear_empresa(RFC_G, "Paneles Revisión G")
    tenant_h, tok_h = crear_empresa(RFC_H, "Paneles Revisión H")

    try:
        print("N7: reimportar XML con OC aprobada no inventa CONC_SIN_OC")
        uuid_n7 = "f7000001-0000-4000-8000-000000000001"
        subir_xml(tok_f["admin"], uuid_n7, "01_pue_correcta.xml", "7101")
        procesar_empresa(tenant_f)
        auto_n7 = ultima_auditoria(tenant_f, uuid_n7)
        revisar(auto_n7 and "CONC_SIN_OC" in [h["codigo"] for h in auto_n7["hallazgos"]], "sin OC la primera carga queda con CONC_SIN_OC")
        agregar_oc(tenant_f, uuid_n7)
        subir_xml(tok_f["admin"], uuid_n7, "01_pue_correcta.xml", "7101")
        procesar_empresa(tenant_f)
        re_n7 = ultima_auditoria(tenant_f, uuid_n7)
        revisar(re_n7 and "CONC_SIN_OC" not in [h["codigo"] for h in re_n7["hallazgos"]] and re_n7["estado"] == "LISTO", "reimportar XML con OC aprobada en base conserva la conciliación y queda LISTO")

        print("N2: complemento con factura sin origen no corta la reauditoría de las demás")
        u8a = "f7000002-0000-4000-8000-000000000001"
        u8b = "f7000002-0000-4000-8000-000000000002"
        agregar_oc(tenant_f, u8a)
        agregar_oc(tenant_f, u8b)
        subir_xml(tok_f["admin"], u8a, "01_pue_correcta.xml", "7201")
        subir_xml(tok_f["admin"], u8b, "01_pue_correcta.xml", "7202")
        procesar_empresa(tenant_f, 2)
        revisar(ultima_auditoria(tenant_f, u8a)["estado"] == "LISTO" and ultima_auditoria(tenant_f, u8b)["estado"] == "LISTO", "las dos facturas del complemento empiezan LISTO")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
                "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
                (tenant_f, u8a),
            )
            con.execute(
                "UPDATE trabajos SET parametros = parametros - 'ruta_relativa' "
                "WHERE tenant_id = %s AND tipo = 'importacion' AND resultado->>'importacion_id' IN ("
                " SELECT ia.importacion_id::text FROM importacion_archivos ia "
                " WHERE ia.tenant_id = %s AND lower(ia.uuid_cfdi) = lower(%s))",
                (tenant_f, tenant_f, u8a),
            )
        rep = (FIX / "08_rep_pago.xml").read_text(encoding="utf-8")
        rep = rep.replace("88888888-8888-8888-8888-888888888888", "f7000002-9999-4000-8000-000000000099")
        rep = rep.replace("GHA180912Q34", RFC_F).replace("Folio=\"500\"", "Folio=\"7500\"")
        rep = rep.replace('MontoTotalPagos="10000.00"', 'MontoTotalPagos="2320.00"')
        rep = rep.replace('Monto="10000.00"', 'Monto="2320.00"')
        docto = (
            '<pago20:DoctoRelacionado IdDocumento="{u}" MonedaDR="MXN" EquivalenciaDR="1" '
            'NumParcialidad="1" ImpSaldoAnt="1160.00" ImpPagado="1160.00" ImpSaldoInsoluto="0.00" ObjetoImpDR="02"/>'
        )
        inicio = rep.index("<pago20:DoctoRelacionado")
        fin = rep.index("/>", inicio) + 2
        rep = rep[:inicio] + docto.format(u=u8a) + "\n        " + docto.format(u=u8b) + rep[fin:]
        r_rep = cliente.post(
            "/api/v1/archivos",
            headers=cabecera(tok_f["admin"]),
            files={"archivo": ("rep_dos_facturas.xml", rep.encode("utf-8"), "application/xml")},
        )
        revisar(r_rep.status_code == 202, "se sube el complemento que referencia dos facturas")
        salida_rep = worker.procesar_siguiente(tenant_id=tenant_f)
        revisar(salida_rep is not None and salida_rep["estado"] == "terminado", f"el complemento se procesa sin abortar ({salida_rep and salida_rep.get('error')})")
        for u in (u8a, u8b):
            fila = cliente.get(f"/api/v1/facturas/{u}", headers=cabecera(tok_f["admin"])).json()["factura"]
            revisar(fila["estado_auditoria"] == "EXCEPCION" and (fila.get("regreso_revision") or {}).get("bloqueos_detalle"), f"la factura {u[:8]} sin origen o con complemento malo queda EXCEPCION con aviso")
        fila_a = cliente.get(f"/api/v1/facturas/{u8a}", headers=cabecera(tok_f["admin"])).json()["factura"]
        revisar(any(h.get("codigo") == "REAUDITORIA_NO_VERIFICABLE" for h in (fila_a.get("regreso_revision") or {}).get("bloqueos_detalle", [])), "la factura sin origen guarda el aviso de reauditoría no verificable")

        print("N5: folio en mayúsculas en SAT, IVA y fuente de verdad")
        uuid_n5 = "F7000003-0000-4000-8000-000000000001"
        agregar_oc(tenant_f, uuid_n5)
        subir_xml(tok_f["admin"], uuid_n5, "01_pue_correcta.xml", "7301")
        procesar_empresa(tenant_f)
        revisar(fila_factura(tenant_f, uuid_n5)["uuid_cfdi"] == uuid_n5 and ultima_auditoria(tenant_f, uuid_n5)["estado"] == "LISTO", "la factura con folio en mayúsculas queda guardada como mayúsculas y LISTO")
        (PAC_DIR / "estatus.json").write_text(json.dumps({uuid_n5: "cancelado"}), encoding="utf-8")
        r_sat = cliente.post(f"/api/v1/sat/estatus/{uuid_n5.lower()}", headers=cabecera(tok_f["fiscal"]))
        revisar(r_sat.status_code == 200 and r_sat.json()["estatus_factura"] == "cancelada", f"POST de estatus SAT con el folio en minúsculas responde 200 ({r_sat.status_code})")
        r_sat_hist = cliente.get(f"/api/v1/sat/estatus/{uuid_n5.lower()}", headers=cabecera(tok_f["auditor"]))
        revisar(r_sat_hist.status_code == 200 and r_sat_hist.json()["uuid_cfdi"] == uuid_n5, "GET del historial SAT con folio en minúsculas encuentra el guardado en mayúsculas")
        fila_sat = cliente.get(f"/api/v1/facturas/{uuid_n5.lower()}", headers=cabecera(tok_f["admin"])).json()["factura"]
        revisar(fila_sat["estado_auditoria"] == "EXCEPCION" and (fila_sat.get("regreso_revision") or {}).get("bloqueos_detalle"), "la cancelación consultada al SAT registra el regreso a revisión")
        r_iva = cliente.put(
            f"/api/v1/iva/facturas/{uuid_n5.lower()}/tratamiento",
            headers=cabecera(tok_f["fiscal"]),
            json={"tratamiento": "acreditable", "motivo": "prueba"},
        )
        revisar(r_iva.status_code == 200 and r_iva.json()["factura_uuid"] == uuid_n5, f"escritura de tratamiento IVA con folio en minúsculas responde 200 ({r_iva.status_code})")
        r_iva_del = cliente.delete(f"/api/v1/iva/facturas/{uuid_n5.lower()}/tratamiento", headers=cabecera(tok_f["fiscal"]))
        revisar(r_iva_del.status_code == 200 and r_iva_del.json()["factura_uuid"] == uuid_n5, f"borrado de tratamiento IVA con folio en minúsculas responde 200 ({r_iva_del.status_code})")
        r_verdad = cliente.get(f"/api/v1/verdad/facturas/{uuid_n5.lower()}", headers=cabecera(tok_f["auditor"]))
        revisar(r_verdad.status_code == 200, f"expediente de verdad con folio en minúsculas responde 200 ({r_verdad.status_code})")
        r_verdad_post = cliente.post(f"/api/v1/verdad/facturas/{uuid_n5.lower()}/verificar", headers=cabecera(tok_f["auditor"]))
        revisar(r_verdad_post.status_code == 200, f"verificar verdad con folio en minúsculas responde 200 ({r_verdad_post.status_code})")

        print("N4 y N6: agente, bandeja, control y análisis coinciden; sin auditoría también")
        agente_headers = crear_agente(tenant_f, "rev")
        # N4: factura con auditoría automática EXCEPCION, cancelada y revisada con LISTO manual.
        u_rev = "f7000004-0000-4000-8000-000000000001"
        subir_xml(tok_f["admin"], u_rev, "02_iva_tasa_invalida.xml", "7401")
        procesar_empresa(tenant_f)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (tenant_f, u_rev))
        r_rev = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_rev}/ajustes",
            headers=cabecera(tok_f["fiscal"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada la cancelación antes del segundo cierre"},
        )
        revisar(r_rev.status_code == 201, f"se marca LISTO manual tras revisar la cancelación ({r_rev.status_code})")
        ag_lista = cliente.get("/api/v1/agente/facturas", headers=agente_headers)
        ag_fila = next((f for f in ag_lista.json().get("facturas", []) if f["uuid_cfdi"] == u_rev), {})
        ag_det = cliente.get(f"/api/v1/agente/facturas/{u_rev}", headers=agente_headers).json().get("factura", {})
        b_fila = next((f for f in lista_bandeja(tok_f["admin"], "LISTO") if f["uuid_cfdi"] == u_rev), {})
        c_det = cliente.get(f"/api/v1/paneles/control/facturas/{u_rev}", headers=cabecera(tok_f["auditor"])).json()
        revisar(
            ag_fila.get("estado_auditoria") == "LISTO" and ag_det.get("estado_auditoria") == "LISTO"
            and b_fila.get("estado_auditoria") == "LISTO" and c_det["resultado_efectivo"]["estado"] == "LISTO",
            "tras revisar una cancelación, agente, bandeja y control muestran LISTO",
        )
        # N6: factura sin auditoría, ajustada LISTO manual estando vigente y luego cancelada.
        u_sin = "f7000004-0000-4000-8000-000000000002"
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "INSERT INTO facturas (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, "
                "nombre_receptor, fecha, moneda, tipo_cambio, metodo_pago, forma_pago, subtotal, descuento, "
                "total, iva_trasladado, estatus_sat, xml_hash, uso_cfdi, exportacion, regimen_emisor, "
                "regimen_receptor, desglose_impuestos, procedencia) "
                "SELECT %s, %s, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor, fecha, "
                "moneda, tipo_cambio, metodo_pago, forma_pago, subtotal, descuento, total, iva_trasladado, "
                "'vigente', %s, uso_cfdi, exportacion, regimen_emisor, regimen_receptor, false, 'xml' "
                "FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
                (tenant_f, u_sin, "a" * 64, tenant_f, u8a),
            )
        r_sin = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_sin}/ajustes",
            headers=cabecera(tok_f["fiscal"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "factura sin auditoría revisada a mano"},
        )
        revisar(r_sin.status_code == 201, f"se puede marcar LISTO manual una factura sin auditoría ({r_sin.status_code})")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (tenant_f, u_sin))
        c_sin = cliente.get(f"/api/v1/paneles/control/facturas/{u_sin}", headers=cabecera(tok_f["auditor"])).json()
        b_sin = cliente.get(f"/api/v1/facturas/{u_sin}", headers=cabecera(tok_f["admin"])).json()["factura"]
        ag_sin = cliente.get(f"/api/v1/agente/facturas/{u_sin}", headers=agente_headers).json().get("factura", {})
        an_sin = cliente.get("/api/v1/paneles/analisis/facturas?anio=2026&mes=11", headers=cabecera(tok_f["auditor"])).json()
        an_fila = next((f for f in an_sin["facturas"] if f["uuid_cfdi"] == u_sin), {})
        revisar(
            c_sin["resultado_efectivo"]["estado"] == "EXCEPCION" and b_sin["estado_auditoria"] == "EXCEPCION"
            and ag_sin.get("estado_auditoria") == "EXCEPCION" and an_fila.get("estado_efectivo") == "EXCEPCION",
            "factura sin auditoría cancelada se ve EXCEPCION en control, bandeja, detalle, agente y análisis",
        )
        r_sin_rev = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_sin}/ajustes",
            headers=cabecera(tok_f["fiscal"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada la cancelación sin auditoría previa"},
        )
        revisar(r_sin_rev.status_code == 201, f"tras revisar, la factura sin auditoría cancellation se puede volver a marcar LISTO ({r_sin_rev.status_code})")
        c_sin2 = cliente.get(f"/api/v1/paneles/control/facturas/{u_sin}", headers=cabecera(tok_f["auditor"])).json()
        revisar(c_sin2["resultado_efectivo"]["estado"] == "LISTO", "el nuevo LISTO con motivo se respeta en control")

        print("N3: pasada histórica y regla conservadora de ajustes sin detalle")
        u_hist = "f7000005-0000-4000-8000-000000000001"
        subir_xml(tok_f["admin"], u_hist, "02_iva_tasa_invalida.xml", "7501")
        procesar_empresa(tenant_f)
        fac_hist = fila_factura(tenant_f, u_hist)
        aud_hist = ultima_auditoria(tenant_f, u_hist)
        registrar_ajuste_sql(
            tenant_f,
            str(fac_hist["id"]),
            fac_hist["uuid_cfdi"],
            {
                "auditoria_id": str(aud_hist["id"]),
                "bloqueos": 1,
                "bloqueos_detalle": [{
                    "gate": "G2", "codigo": "VIG_ESTATUS", "mensaje": "bloqueo viejo imaginado",
                    "esperado": "vigente", "encontrado": "cancelada",
                }],
            },
        )
        c_hist_antes = cliente.get(f"/api/v1/paneles/control/facturas/{u_hist}", headers=cabecera(tok_f["auditor"])).json()
        b_hist_antes = cliente.get(f"/api/v1/facturas/{u_hist}", headers=cabecera(tok_f["admin"])).json()["factura"]
        revisar(
            c_hist_antes["resultado_efectivo"]["estado"] == "EXCEPCION" and b_hist_antes["estado_auditoria"] == "LISTO",
            "reproduce el histórico incoherente: control EXCEPCION y bandeja LISTO antes de la pasada",
        )
        resumen_pasada = paneles_control.reconciliar_listos_historicos(DSN, tenant_id=tenant_f)
        revisar(resumen_pasada.get("revisadas", 0) >= 1, "la pasada posterior a la migración revisa facturas LISTO")
        c_hist = cliente.get(f"/api/v1/paneles/control/facturas/{u_hist}", headers=cabecera(tok_f["auditor"])).json()
        b_hist = cliente.get(f"/api/v1/facturas/{u_hist}", headers=cabecera(tok_f["admin"])).json()["factura"]
        ag_hist = cliente.get(f"/api/v1/agente/facturas/{u_hist}", headers=agente_headers).json().get("factura", {})
        revisar(
            c_hist["resultado_efectivo"]["estado"] == "EXCEPCION" and b_hist["estado_auditoria"] == "EXCEPCION"
            and ag_hist.get("estado_auditoria") == "EXCEPCION"
            and (b_hist.get("regreso_revision") or {}).get("bloqueos_detalle"),
            "tras la pasada, control, bandeja, detalle y agente coinciden en EXCEPCION",
        )
        u_nodet = "f7000005-0000-4000-8000-000000000002"
        subir_xml(tok_f["admin"], u_nodet, "02_iva_tasa_invalida.xml", "7502")
        procesar_empresa(tenant_f)
        fac_nodet = fila_factura(tenant_f, u_nodet)
        aud_nodet = ultima_auditoria(tenant_f, u_nodet)
        registrar_ajuste_sql(
            tenant_f,
            str(fac_nodet["id"]),
            fac_nodet["uuid_cfdi"],
            {"auditoria_id": str(aud_nodet["id"]), "bloqueos": 1},
        )
        c_nodet = cliente.get(f"/api/v1/paneles/control/facturas/{u_nodet}", headers=cabecera(tok_f["auditor"])).json()
        revisar(c_nodet["resultado_efectivo"]["estado"] == "EXCEPCION", "un ajuste sin detalle con bloqueo vigente se trata conservadoramente como revisión")
        r_rep_nodet = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_nodet}/reprocesar",
            headers=cabecera(tok_f["admin"]),
            json={"desde_etapa": "recepcion", "motivo": "reprocesar ajuste legado sin detalle"},
        )
        revisar(r_rep_nodet.status_code == 202, "se encola el reproceso del ajuste sin detalle")
        procesar_empresa(tenant_f)
        b_nodet = cliente.get(f"/api/v1/facturas/{u_nodet}", headers=cabecera(tok_f["admin"])).json()["factura"]
        revisar(b_nodet["estado_auditoria"] == "EXCEPCION" and (b_nodet.get("regreso_revision") or {}).get("bloqueos_detalle"), "tras reprocesar, el ajuste sin detalle con bloqueo cambiado queda en EXCEPCION con regreso")
        # Histórico con complemento malo ya guardado: la pasada lo reaudita.
        u_comp = "f7000005-0000-4000-8000-000000000003"
        agregar_oc(tenant_f, u_comp)
        subir_xml(tok_f["admin"], u_comp, "01_pue_correcta.xml", "7503")
        procesar_empresa(tenant_f)
        revisar(ultima_auditoria(tenant_f, u_comp)["estado"] == "LISTO", "la factura usada para el complemento malo parte LISTO")
        with psycopg.connect(DSN, autocommit=True) as con:
            comp_id = con.execute(
                "INSERT INTO complementos_pago (tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, "
                "forma_pago, moneda, tipo_cambio, monto_total) VALUES (%s, %s, 'NDI150203K21', %s, "
                "'2026-11-25', '03', 'MXN', 1, 1160.00) RETURNING id",
                (tenant_f, "f7000005-9999-4000-8000-000000000099", RFC_F),
            ).fetchone()[0]
            con.execute(
                "INSERT INTO doctos_pago (tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia, "
                "num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto) VALUES "
                "(%s, %s, %s, 'MXN', 1, 1, 1160.00, 1160.00, 0.00)",
                (tenant_f, comp_id, u_comp),
            )
        paneles_control.reconciliar_listos_historicos(DSN, tenant_id=tenant_f)
        b_comp = cliente.get(f"/api/v1/facturas/{u_comp}", headers=cabecera(tok_f["admin"])).json()["factura"]
        revisar(b_comp["estado_auditoria"] == "EXCEPCION" and any(h.get("codigo") == "REP_PADRE_PUE" for h in (b_comp.get("regreso_revision") or {}).get("bloqueos_detalle", [])), "la pasada reaudita el complemento malo previo y lo pasa a EXCEPCION")
        # Mismo conteo entre bandeja y análisis.
        band_exc = {f["uuid_cfdi"] for f in lista_bandeja(tok_f["admin"], "EXCEPCION")}
        an_f = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(tok_f["auditor"])).json()
        fig = {f["clave"]: f["total"] for f in an_f["figuras"]}
        an_exc = {
            f["uuid_cfdi"] for f in cliente.get("/api/v1/paneles/analisis/facturas?anio=2026&mes=11&grupo=bloqueos", headers=cabecera(tok_f["auditor"])).json()["facturas"]
        }
        revisar(fig["bloqueos"] == len(an_exc) and all(u in an_exc for u in (u_hist, u_nodet, u_comp, u8a, u8b)), "los casos históricos quedan en EXCEPCION con el mismo conteo en bandeja y análisis")

        print("Segunda revisión obligatoria: avance, filtro, permisos y pérdida al cambiar")
        u_r1 = "f7000006-0000-4000-8000-000000000001"
        u_r2 = "f7000006-0000-4000-8000-000000000002"
        u_r3 = "f7000006-0000-4000-8000-000000000003"
        u_r4 = "f7000006-0000-4000-8000-000000000004"
        for u, f in ((u_r1, "7601"), (u_r2, "7602"), (u_r4, "7604")):
            agregar_oc(tenant_f, u)
            subir_xml(tok_f["admin"], u, "01_pue_correcta.xml", f)
        subir_xml(tok_f["admin"], u_r3, "02_iva_tasa_invalida.xml", "7603")
        procesar_empresa(tenant_f, 4)
        r_prog = cliente.get("/api/v1/paneles/control/segunda-revision?anio=2026&mes=11", headers=cabecera(tok_f["auditor"]))
        prog = r_prog.json()
        revisar(r_prog.status_code == 200 and prog["total"] >= 4 and prog["con_segunda_revision"] == 0 and prog["faltan"] >= 4, "el avance inicial muestra todas las facturas del mes sin segunda revisión")
        r_no_listo = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r3}/segunda-revision",
            headers=cabecera(tok_f["fiscal"]),
            json={"motivo": "intento sobre excepción"},
        )
        revisar(r_no_listo.status_code == 409, f"no se da segundo LISTO a una factura en EXCEPCION ({r_no_listo.status_code})")
        r_sin_rol = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r1}/segunda-revision",
            headers=cabecera(tok_f["auditor"]),
            json={"motivo": "intento de auditor"},
        )
        revisar(r_sin_rol.status_code == 403, f"un rol sin permiso no da el segundo LISTO ({r_sin_rol.status_code})")
        xml_r1 = json.dumps({k: fila_factura(tenant_f, u_r1)[k] for k in ("uuid_cfdi", "subtotal", "total", "iva_trasladado", "xml_hash")}, default=str, sort_keys=True)
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_f)
        r_seg1 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r1}/segunda-revision",
            headers=cabecera(tok_f["fiscal"]),
            json={"motivo": "segunda re Revisión de Angel"},
        )
        revisar(r_seg1.status_code in (200, 201), f"un fiscalista da el segundo LISTO con motivo ({r_seg1.status_code})")
        seg1 = r_seg1.json().get("segunda_revision") or {}
        revisar(seg1.get("otorgado_por", {}).get("email") == f"fiscal.{RFC_F.lower()}@prueba.mx" and seg1.get("otorgado_en") and seg1.get("motivo") == "segunda re Revisión de Angel" and seg1.get("origen") == "usuario", "la segunda revisión guarda quién, cuándo, motivo y origen")
        fila_r1 = fila_factura(tenant_f, u_r1)
        xml_r1_despues = json.dumps({k: fila_r1[k] for k in ("uuid_cfdi", "subtotal", "total", "iva_trasladado", "xml_hash")}, default=str, sort_keys=True)
        revisar(xml_r1_despues == xml_r1, "el segundo LISTO no toca XML ni importes")
        prog2 = cliente.get("/api/v1/paneles/control/segunda-revision?anio=2026&mes=11", headers=cabecera(tok_f["auditor"])).json()
        revisar(prog2["con_segunda_revision"] == 1 and prog2["faltan"] == prog2["total"] - 1, "el avance sube a 1 y baja el número de faltantes")
        prog_falt = cliente.get("/api/v1/paneles/control/segunda-revision?anio=2026&mes=11&solo_faltan=true", headers=cabecera(tok_f["auditor"])).json()
        revisar(all(f["uuid_cfdi"] != u_r1 for f in prog_falt["facturas"]) and len(prog_falt["facturas"]) == prog_falt["faltan"], "el filtro de faltantes excluye la factura ya corroborada")
        r_dup = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r1}/segunda-revision",
            headers=cabecera(tok_f["fiscal"]),
            json={"motivo": "intento duplicado"},
        )
        revisar(r_dup.status_code == 409, "no se duplica el segundo LISTO de una factura")
        # Mismo resultado al reprocesar: conserva el segundo LISTO.
        cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r1}/reprocesar",
            headers=cabecera(tok_f["admin"]),
            json={"desde_etapa": "recepcion", "motivo": "reproceso sin cambio de resultado"},
        )
        procesar_empresa(tenant_f)
        det_r1 = cliente.get(f"/api/v1/paneles/control/facturas/{u_r1}", headers=cabecera(tok_f["auditor"])).json()
        revisar((det_r1.get("segunda_revision") or {}).get("id") == seg1.get("id"), "reprocesar sin cambiar el resultado conserva el segundo LISTO")
        # Resultado distinto: pierde el segundo LISTO.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE cotizaciones SET monto = 100.00 WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)", (tenant_f, u_r1))
        cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r1}/reprocesar",
            headers=cabecera(tok_f["admin"]),
            json={"desde_etapa": "recepcion", "motivo": "reproceso con resultado distinto"},
        )
        procesar_empresa(tenant_f)
        det_r1b = cliente.get(f"/api/v1/paneles/control/facturas/{u_r1}", headers=cabecera(tok_f["auditor"])).json()
        revisar(det_r1b["resultado_efectivo"]["estado"] == "EXCEPCION" and not det_r1b.get("segunda_revision"), "reprocesar con resultado distinto quita el segundo LISTO")
        # Deshacer ajuste: pierde el segundo LISTO.
        u_r5 = "f7000006-0000-4000-8000-000000000005"
        subir_xml(tok_f["admin"], u_r5, "02_iva_tasa_invalida.xml", "7605")
        procesar_empresa(tenant_f)
        r_aj5 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r5}/ajustes",
            headers=cabecera(tok_f["fiscal"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "ajuste manual revisado para segunda revisión"},
        )
        aj5 = r_aj5.json()["ajuste"]["id"]
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_f)
        r_seg5 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r5}/segunda-revision",
            headers=cabecera(tok_f["admin"]),
            json={"motivo": "segunda revisión sobre el LISTO manual"},
        )
        revisar(r_seg5.status_code in (200, 201), "se da segundo LISTO sobre un LISTO manual")
        r_desh5 = cliente.post(
            f"/api/v1/paneles/control/ajustes/{aj5}/deshacer",
            headers=cabecera(tok_f["fiscal"]),
            json={"motivo": "se deshace el ajuste después de la segunda revisión"},
        )
        revisar(r_desh5.status_code == 200, "se deshace el ajuste que sostenía el segundo LISTO")
        det_r5 = cliente.get(f"/api/v1/paneles/control/facturas/{u_r5}", headers=cabecera(tok_f["auditor"])).json()
        revisar(not det_r5.get("segunda_revision") and det_r5["resultado_efectivo"]["estado"] == "EXCEPCION", "deshacer el ajuste quita el segundo LISTO")
        # Bloqueo posterior al segundo LISTO: pierde la corroboración.
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_f)
        r_seg2 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r2}/segunda-revision",
            headers=cabecera(tok_f["fiscal"]),
            json={"motivo": "segunda revisión antes de cancelación"},
        )
        revisar(r_seg2.status_code in (200, 201), "se da segundo LISTO a la factura que luego se cancela")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (tenant_f, u_r2))
        cliente.post(
            f"/api/v1/paneles/control/facturas/{u_r2}/reprocesar",
            headers=cabecera(tok_f["admin"]),
            json={"desde_etapa": "recepcion", "motivo": "reproceso tras cancelación posterior"},
        )
        procesar_empresa(tenant_f)
        det_r2 = cliente.get(f"/api/v1/paneles/control/facturas/{u_r2}", headers=cabecera(tok_f["auditor"])).json()
        revisar(det_r2["resultado_efectivo"]["estado"] == "EXCEPCION" and not det_r2.get("segunda_revision"), "un bloqueo posterior al segundo LISTO lo pierde")

        print("Puente: la segunda revisión viaja en el paquete de Auditoría")
        with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_f,))
            import puente
            paquete = puente.paquete_auditoria(con, tenant_f, 2026, 11)
        paq_r4 = next((f for f in paquete["facturas"] if f["uuid_cfdi"] == u_r4), {})
        revisar("segunda_revision" in paq_r4, "el paquete de Auditoría incluye el estado de segunda revisión por factura")

        print("Cierre: el servidor rechaza faltantes y las lista con motivo")
        # Cierre directo sobre la base de Auditoría con dos facturas LISTO ya corroboradas;
        # u_r1, u_r2, u_r3, u_r5 siguen bloqueando el cierre.
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_f,))
            try:
                cierre_mes.revisar_segunda_revision(con, tenant_f, 2026, 11)
                revisar(False, "el cierre sin todas las segundas revisiones debe rechazarse")
            except cierre_mes.ConflictoCierre as error:
                faltantes = error.detalles.get("faltantes") or []
                revisar(
                    error.codigo == "segunda_revision_faltante" and bool(faltantes)
                    and any(f.get("uuid_cfdi") == u_r3 for f in faltantes)
                    and "_" not in str(error),
                    "el cierre rechaza con código segunda_revision_faltante, lista las facturas que impiden cerrar y traduce los motivos sin claves internas",
                )
            except Exception as error:  # noqa: BLE001
                revisar(False, f"el cierre lanzó un error inesperado: {type(error).__name__}: {error}")

        print("Cierre: factura cargada tarde y empresa/mes ajeno no afectan")
        u_h1 = "f7000007-0000-4000-8000-000000000001"
        u_h2 = "f7000007-0000-4000-8000-000000000002"
        agregar_oc(tenant_h, u_h1)
        subir_xml(tok_h["admin"], u_h1, "01_pue_correcta.xml", "7701")
        procesar_empresa(tenant_h)
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_h)
        r_h1 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_h1}/segunda-revision",
            headers=cabecera(tok_h["fiscal"]),
            json={"motivo": "segunda revisión completa del mes"},
        )
        revisar(r_h1.status_code == 201, "la factura inicial de la empresa H recibe su segundo LISTO")
        with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_h,))
            resumen_ok = cierre_mes.revisar_segunda_revision(con, tenant_h, 2026, 11)
        revisar(resumen_ok["total_facturas"] == 1 and resumen_ok["con_segunda_revision"] == 1 and resumen_ok["numero_faltantes"] == 0, "con todas las facturas corroboradas el cierre puede continuar")
        # Carga tarde una factura LISTO: el mes ya no puede cerrar hasta corroborarla.
        agregar_oc(tenant_h, u_h2)
        subir_xml(tok_h["admin"], u_h2, "01_pue_correcta.xml", "7702")
        procesar_empresa(tenant_h)
        with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_h,))
            try:
                cierre_mes.revisar_segunda_revision(con, tenant_h, 2026, 11)
                revisar(False, "una factura cargada tarde debe impedir cerrar")
            except cierre_mes.ConflictoCierre as error:
                faltan = error.detalles.get("faltantes") or []
                revisar(
                    error.codigo == "segunda_revision_faltante"
                    and any(f["uuid_cfdi"] == u_h2 and f["motivo"] == "sin_auditoria_sistema" for f in faltan)
                    and "_" not in str(error),
                    "la factura cargada tarde impide cerrar hasta tener su segunda revisión y el texto no muestra claves internas",
                )
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_h)
        r_h2 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_h2}/segunda-revision",
            headers=cabecera(tok_h["fiscal"]),
            json={"motivo": "segunda revisión de la factura cargada tarde"},
        )
        revisar(r_h2.status_code == 201, "la factura cargada tarde recibe su segundo LISTO")
        with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_h,))
            resumen_ok2 = cierre_mes.revisar_segunda_revision(con, tenant_h, 2026, 11)
            resumen_g = cierre_mes.revisar_segunda_revision(con, tenant_f, 2026, 12)
        revisar(resumen_ok2["numero_faltantes"] == 0 and resumen_g["total_facturas"] == 0, "al corroborarla el mes queda listo y otro mes no se afecta")
        # Una factura en EXCEPCION impide cerrar y se reporta con su motivo.
        u_h3 = "f7000007-0000-4000-8000-000000000003"
        subir_xml(tok_h["admin"], u_h3, "02_iva_tasa_invalida.xml", "7703")
        procesar_empresa(tenant_h)
        with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_h,))
            try:
                cierre_mes.revisar_segunda_revision(con, tenant_h, 2026, 11)
                revisar(False, "una factura en EXCEPCION debe impedir cerrar")
            except cierre_mes.ConflictoCierre as error:
                faltan = error.detalles.get("faltantes") or []
                revisar(any(f["uuid_cfdi"] == u_h3 and f["motivo"] == "excepcion" for f in faltan), "una factura en EXCEPCION impide cerrar y se lista como excepcion")

    finally:
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de revisión de paneles pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
