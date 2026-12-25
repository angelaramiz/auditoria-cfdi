"""Pruebas de integración de los paneles de monitoreo, análisis y control manual.

    python engine/pruebas_paneles.py

Requieren PostgreSQL local (DATABASE_URL o .env del proyecto). Cubren:
- monitoreo por etapa, recorrido completo del CFDI, atraso y worker sin latido;
- permisos por rol en el servidor y aislamiento entre empresas;
- pausa/reanudación del proceso automático y parámetros seguros;
- ajuste manual con motivo, resultado automático conservado, deshacer y bitácora;
- reproceso desde una etapa sin pisar el ajuste manual ni el XML;
- bloqueo de ajustes y reprocesos en un mes cerrado;
- análisis por empresa y periodo donde cada cifra abre exactamente sus CFDI.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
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


DSN = _dsn()
if not DSN:
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de paneles.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import paneles  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "PAN260220AA1"
RFC_B = "PAN260220BB2"
RFC_C = "PAN260220CC3"
PWD = "Clave-Paneles-2026"
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_ARTIFICIAL = "44444444-4444-4444-4444-444444444444"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(empresa: str, email: str, password: str = PWD) -> str:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": password})
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["token"]


def subir(token: str, nombre: str) -> dict:
    respuesta = cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (nombre, (FIX / nombre).read_bytes(), "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text
    return respuesta.json()["trabajo"]


def subir_bytes(token: str, nombre: str, contenido: bytes) -> dict:
    respuesta = cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (nombre, contenido, "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text
    return respuesta.json()["trabajo"]


def hallazgos_ultima(tenant_id: str, uuid_cfdi: str) -> list[dict]:
    with psycopg.connect(DSN) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        filas = con.execute(
            "SELECT h.id, h.gate, h.codigo, h.mensaje, h.esperado, h.encontrado, "
            "h.estado, h.nota, h.actualizado_por, h.actualizado_en "
            "FROM hallazgos h JOIN auditorias a ON a.id = h.auditoria_id AND a.tenant_id = h.tenant_id "
            "JOIN facturas f ON f.id = a.factura_id AND f.tenant_id = a.tenant_id "
            "WHERE a.tenant_id = %s AND f.uuid_cfdi = %s "
            "AND a.id = (SELECT a2.id FROM auditorias a2 JOIN facturas f2 ON f2.id = a2.factura_id "
            "            WHERE a2.tenant_id = a.tenant_id AND f2.uuid_cfdi = f.uuid_cfdi "
            "            ORDER BY a2.ejecutada_en DESC, a2.id DESC LIMIT 1) "
            "ORDER BY h.id",
            (tenant_id, uuid_cfdi),
        ).fetchall()
    return [
        {
            "id": f[0], "gate": f[1], "codigo": f[2], "mensaje": f[3], "esperado": f[4],
            "encontrado": f[5], "estado": f[6], "nota": f[7], "actualizado_por": f[8],
            "actualizado_en": f[9],
        }
        for f in filas
    ]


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
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (RFC_A, RFC_B, RFC_C))
        con.execute("DELETE FROM flujo_worker_latido WHERE servicio = 'auditoria'")


def total_por_estado(tenant_id: str, estado: str) -> int:
    with psycopg.connect(DSN) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return int(
            con.execute("SELECT count(*) FROM bitacora WHERE evento = %s", (estado,)).fetchone()[0]
        )


def bitacora_eventos(tenant_id: str, evento: str) -> list[dict]:
    with psycopg.connect(DSN) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        filas = con.execute(
            "SELECT usuario_id, detalle, creado_en FROM bitacora WHERE evento = %s ORDER BY id", (evento,)
        ).fetchall()
    return [{"usuario_id": f[0], "detalle": f[1], "creado_en": f[2]} for f in filas]


def snapshot_factura(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            "SELECT uuid_cfdi, fecha, subtotal, total, iva_trasladado, xml_hash, estatus_sat "
            "FROM facturas WHERE uuid_cfdi = %s",
            (uuid_cfdi,),
        ).fetchone()
    return {
        "uuid_cfdi": fila[0],
        "fecha": str(fila[1]),
        "subtotal": str(fila[2]),
        "total": str(fila[3]),
        "iva": str(fila[4]),
        "hash": fila[5],
        "estatus": fila[6],
    }


def ultima_auditoria(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            "SELECT a.id, a.estado, a.cuenta FROM auditorias a "
            "JOIN facturas f ON f.id = a.factura_id AND f.tenant_id = a.tenant_id "
            "WHERE a.tenant_id = %s AND f.uuid_cfdi = %s "
            "ORDER BY a.ejecutada_en DESC, a.id DESC LIMIT 1",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        hallazgos = con.execute(
            "SELECT gate, codigo, gravedad, estado, nota FROM hallazgos "
            "WHERE tenant_id = %s AND auditoria_id = %s ORDER BY id",
            (tenant_id, fila[0]),
        ).fetchall()
    return {
        "id": str(fila[0]),
        "estado": fila[1],
        "cuenta": fila[2],
        "codigos": [h[1] for h in hallazgos],
        "hallazgos": [{"gate": h[0], "codigo": h[1], "gravedad": h[2], "estado": h[3], "nota": h[4]} for h in hallazgos],
    }


def cerrar_periodo(tenant_id: str, anio: int, mes: int) -> None:
    foto = {"periodo": {"anio": anio, "mes": mes}, "prueba": True}
    texto = json.dumps(foto, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    huella = hashlib.sha256(texto.encode("utf-8")).hexdigest()
    with psycopg.connect(DSN) as con:
        con.execute(
            """
            INSERT INTO cierres_contables (
                tenant_id, periodo_anio, periodo_mes, version, foto, hash, iva_incluido,
                usuario_email, usuario_nombre
            ) VALUES (%s, %s, %s, 1, %s::jsonb, %s, true, 'fiscal@prueba.mx', 'Fiscal')
            """,
            (tenant_id, anio, mes, texto, huella),
        )
        con.execute(
            """
            INSERT INTO cierres_contables_eventos (
                tenant_id, periodo_anio, periodo_mes, version, evento, usuario_email, motivo
            ) VALUES (%s, %s, %s, 1, 'cerrado', 'fiscal@prueba.mx', 'prueba')
            """,
            (tenant_id, anio, mes),
        )
        con.execute(
            """
            INSERT INTO cierres_contables_estado (
                tenant_id, periodo_anio, periodo_mes, estado, version_actual, version_ultima
            ) VALUES (%s, %s, %s, 'cerrado', 1, 1)
            """,
            (tenant_id, anio, mes),
        )
        con.commit()


def abrir_periodo(tenant_id: str, anio: int, mes: int) -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(
            "DELETE FROM cierres_contables_estado WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
            (tenant_id, anio, mes),
        )
        con.execute(
            "DELETE FROM cierres_contables_eventos WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
            (tenant_id, anio, mes),
        )
        con.execute(
            "DELETE FROM cierres_contables WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
            (tenant_id, anio, mes),
        )


def main() -> int:
    aplicar_migraciones()
    limpiar()
    empresa_a = str(api_cli.crear_empresa("Paneles de Prueba Alfa", RFC_A))
    empresa_b = str(api_cli.crear_empresa("Paneles de Prueba Beta", RFC_B))
    api_cli.crear_usuario(RFC_A, "admin.paneles@prueba.mx", "Admin Paneles", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal.paneles@prueba.mx", "Fiscal Paneles", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "auditor.paneles@prueba.mx", "Auditor Paneles", "auditor", PWD)
    api_cli.crear_usuario(RFC_A, "captura.paneles@prueba.mx", "Captura Paneles", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin.beta.paneles@prueba.mx", "Admin Beta Paneles", "administrador", PWD)
    token_admin = login(RFC_A, "admin.paneles@prueba.mx")
    token_fiscal = login(RFC_A, "fiscal.paneles@prueba.mx")
    token_auditor = login(RFC_A, "auditor.paneles@prueba.mx")
    token_captura = login(RFC_A, "captura.paneles@prueba.mx")
    token_beta = login(RFC_B, "admin.beta.paneles@prueba.mx")

    try:
        print("Preparación de facturas de ejemplo")
        for nombre in ("01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml"):
            subir(token_admin, nombre)
        procesados = [worker.procesar_siguiente(tenant_id=empresa_a) for _ in range(3)]
        revisar(all(p and p["estado"] == "terminado" for p in procesados), "el worker procesa las 3 facturas de ejemplo")
        with psycopg.connect(DSN, autocommit=True) as con:
            filas = con.execute(
                "SELECT uuid_cfdi, fecha FROM facturas WHERE tenant_id = %s ORDER BY uuid_cfdi", (empresa_a,)
            ).fetchall()
        revisar(len(filas) == 3, "quedan 3 facturas en la empresa A")
        fecha_factura = filas[0][1]

        print("Monitoreo por etapa y recorrido completo")
        ahora = datetime.now(timezone.utc)
        paneles.registrar_latido(DSN, "auditoria", ahora)
        r = cliente.get("/api/v1/paneles/monitoreo", headers=cabecera(token_auditor))
        revisar(r.status_code == 200, "un auditor consulta el monitoreo en solo lectura")
        mon = r.json()
        revisar(len(mon["etapas"]) == 9 and [e["etapa"] for e in mon["etapas"]] == list(paneles.ETAPAS), "se muestran las 9 etapas en orden")
        revisar(mon["resumen"]["total_facturas"] == 3 and mon["resumen"]["terminadas"] == 3, "el resumen cuenta las 3 facturas terminadas")
        revisar(mon["worker"]["reportando"] is True and mon["datos_recientes"] is True, "con latido y eventos recientes el panel sí puede afirmar que está al día")
        dictamen = next(e for e in mon["etapas"] if e["etapa"] == "dictamen")
        revisar(dictamen["terminadas"] == 3 and dictamen["en_proceso"] == 0, "la etapa dictamen muestra las facturas terminadas")
        revisar(all("en_espera" in e and "en_proceso" in e and "terminadas" in e and "con_alerta" in e and "con_error" in e and "tiempo_promedio_seg" in e and "mas_atrasada" in e for e in mon["etapas"]), "cada etapa trae espera, proceso, terminadas, alerta, error, tiempo promedio y la más atrasada")
        revisar(mon["alertas"] == [], "sin atrasos ni worker caído no hay alertas")

        r_etapa = cliente.get("/api/v1/paneles/monitoreo/etapas/dictamen/facturas", headers=cabecera(token_auditor))
        revisar(r_etapa.status_code == 200 and r_etapa.json()["total"] == 3, "al abrir dictamen aparecen sus 3 CFDI")
        r_rec = cliente.get(f"/api/v1/paneles/monitoreo/facturas/{UUID_01}", headers=cabecera(token_auditor))
        revisar(r_rec.status_code == 200, "al abrir un CFDI se consulta su recorrido")
        rec = r_rec.json()
        revisar(len(rec["recorrido"]) == 9 and all(e["hora"] and e["resultado"] is not None and e["motivo"] is not None for e in rec["recorrido"]), "el recorrido trae las 9 etapas con hora, resultado y motivo")
        revisar(
            rec["resultado_efectivo"]["fuente_estado"] == "automatico"
            and rec["resultado_efectivo"]["estado"] == rec["resultado_automatico"]["estado"],
            "el recorrido muestra el resultado automático vigente",
        )

        # Factura artificial detenida en g2 desde hace 2 horas: debe alertar atraso.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, creado_en) "
                "VALUES (%s, %s, 'g2', 'ok', 'Vigencia', 'En espera de revisión', %s)",
                (empresa_a, UUID_ARTIFICIAL, ahora - timedelta(hours=2)),
            )
        mon_atraso = cliente.get("/api/v1/paneles/monitoreo", headers=cabecera(token_auditor)).json()
        g2 = next(e for e in mon_atraso["etapas"] if e["etapa"] == "g2")
        revisar(g2["en_proceso"] == 1 and g2["mas_atrasada"] and g2["mas_atrasada"]["uuid_cfdi"] == UUID_ARTIFICIAL, "la etapa g2 muestra su factura en proceso y la más atrasada")
        revisar(any(a["codigo"] == "etapa_atorada" and a["etapa"] == "g2" for a in mon_atraso["alertas"]), "una etapa atorada más allá del umbral genera alerta visible")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM flujo_eventos WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_a, UUID_ARTIFICIAL))

        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE flujo_worker_latido SET latido = now() - interval '10 minutes' WHERE servicio = 'auditoria'"
            )
        mon_caido = cliente.get("/api/v1/paneles/monitoreo", headers=cabecera(token_auditor)).json()
        revisar(mon_caido["worker"]["reportando"] is False and mon_caido["datos_recientes"] is False, "sin latido reciente el worker se marca caído y los datos no se dan por recientes")
        revisar(mon_caido["estado_general"] == "alerta" and any(a["codigo"] == "worker_sin_latido" for a in mon_caido["alertas"]), "el panel avisa que el worker dejó de reportar en vez de mostrar todo bien")
        paneles.registrar_latido(DSN, "auditoria", datetime.now(timezone.utc))

        print("Permisos por rol y aislamiento entre empresas")
        for token, nombre in ((token_auditor, "auditor"), (token_captura, "capturista")):
            revisar(cliente.put("/api/v1/paneles/control/automatico", headers=cabecera(token), json={"pausado": True, "motivo": "prueba"}).status_code == 403, f"un {nombre} no puede pausar el proceso automático")
            revisar(cliente.put("/api/v1/paneles/control/parametros", headers=cabecera(token), json={"umbral_etapa_minutos": 45}).status_code == 403, f"un {nombre} no puede cambiar parámetros")
            revisar(cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/reprocesar", headers=cabecera(token), json={"desde_etapa": "g3", "motivo": "motivo de prueba"}).status_code == 403, f"un {nombre} no puede reprocesar")
            revisar(cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/ajustes", headers=cabecera(token), json={"tipo": "resultado", "valor": "LISTO", "motivo": "motivo de prueba"}).status_code == 403, f"un {nombre} no puede ajustar resultados")
        revisar(cliente.get("/api/v1/paneles/monitoreo").status_code == 401, "sin sesión el panel exige autenticación")
        revisar(cliente.get(f"/api/v1/paneles/monitoreo/facturas/{UUID_01}", headers=cabecera(token_beta)).status_code == 404, "otra empresa no ve el recorrido del CFDI ajeno")
        revisar(cliente.get("/api/v1/paneles/monitoreo/etapas/dictamen/facturas", headers=cabecera(token_beta)).json()["total"] == 0, "otra empresa no ve CFDI en las etapas ajenas")
        revisar(cliente.post(f"/api/v1/paneles/control/facturas/{UUID_01}/ajustes", headers=cabecera(token_beta), json={"tipo": "resultado", "valor": "EXCEPCION", "motivo": "intento ajeno"}).status_code == 404, "otra empresa no puede ajustar una factura ajena")
        revisar(cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_beta)).json()["volumen"] == 0, "el análisis de otra empresa no cuenta facturas ajenas")

        print("Parámetros seguros y pausa/reanudación")
        r_param = cliente.put("/api/v1/paneles/control/parametros", headers=cabecera(token_admin), json={"umbral_etapa_minutos": 45})
        revisar(r_param.status_code == 200 and r_param.json()["parametros"]["umbral_etapa_minutos"] == 45, "el administrador ajusta el umbral de etapa")
        eventos_param = bitacora_eventos(empresa_a, "panel_parametros_actualizados")
        revisar(bool(eventos_param) and eventos_param[-1]["detalle"]["anterior"]["umbral_etapa_minutos"] == 30 and eventos_param[-1]["detalle"]["nuevo"]["umbral_etapa_minutos"] == 45, "el cambio de parámetro queda en bitácora con valor anterior y nuevo")
        revisar(cliente.put("/api/v1/paneles/control/parametros", headers=cabecera(token_admin), json={"umbral_etapa_minutos": 1}).status_code == 400, "un umbral fuera de rango se rechaza")
        revisar(cliente.put("/api/v1/paneles/control/parametros", headers=cabecera(token_admin), json={"umbral_etapa_minutos": 45}).status_code == 400, "repetir el valor actual no genera un cambio falso")
        revisar(cliente.put("/api/v1/paneles/control/parametros", headers=cabecera(token_admin), json={"umbral_etapa_minutos": 30}).status_code == 200, "el umbral vuelve a su valor inicial")
        r_pausa = cliente.put("/api/v1/paneles/control/automatico", headers=cabecera(token_fiscal), json={"pausado": True, "motivo": "revisión manual del lote"})
        revisar(r_pausa.status_code == 200 and r_pausa.json()["pausado"] is True, "el fiscalista pausa el proceso automático con motivo")
        ev_pausa = bitacora_eventos(empresa_a, "panel_automatico_pausado")
        revisar(bool(ev_pausa) and ev_pausa[-1]["detalle"]["motivo"] == "revisión manual del lote" and ev_pausa[-1]["usuario_id"] is not None, "la pausa queda en bitácora con quién, motivo y estado anterior/nuevo")
        with psycopg.connect(DSN, autocommit=True) as con:
            dummy = con.execute(
                "INSERT INTO trabajos (tenant_id, tipo, origen, estado, parametros) "
                "VALUES (%s, 'prueba_pausa', 'prueba', 'pendiente', '{}'::jsonb) RETURNING id",
                (empresa_a,),
            ).fetchone()[0]
        revisar(worker.reclamar_trabajo(dsn=DSN, tenant_id=empresa_a) is None, "con la empresa en pausa el worker no reclama trabajos automáticos")
        r_repro = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/reprocesar", headers=cabecera(token_admin), json={"desde_etapa": "g3", "motivo": "revisar hallazgo de tasa"})
        revisar(r_repro.status_code == 202 and r_repro.json()["trabajo"]["estado"] == "pendiente", "un reproceso manual se encola aunque la empresa esté en pausa")
        revisar(cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/reprocesar", headers=cabecera(token_admin), json={"desde_etapa": "g3", "motivo": "duplicado en cola"}).status_code == 409, "no se encolan dos reprocesos simultáneos de la misma factura")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM trabajos WHERE id = %s", (dummy,))
            con.execute("DELETE FROM trabajos WHERE tenant_id = %s AND tipo = 'reproceso_factura'", (empresa_a,))
        r_reanuda = cliente.put("/api/v1/paneles/control/automatico", headers=cabecera(token_admin), json={"pausado": False, "motivo": "terminó la revisión"})
        revisar(r_reanuda.status_code == 200 and r_reanuda.json()["pausado"] is False, "el administrador reanuda el proceso automático")
        revisar(bool(bitacora_eventos(empresa_a, "panel_automatico_reanudado")), "la reanudación también queda en bitácora")

        print("Ajuste manual, resultado automático conservado, deshacer y bitácora")
        antes_xml = snapshot_factura(empresa_a, UUID_02)
        r_det = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_02}", headers=cabecera(token_admin))
        revisar(r_det.status_code == 200, "el control consulta el detalle de la factura")
        det = r_det.json()
        revisar(det["resultado_automatico"]["estado"] == "EXCEPCION", "la factura 02 nace con resultado automático EXCEPCION")
        revisar(det["resultado_efectivo"]["fuente_estado"] == "automatico" and det["resultado_efectivo"]["vigente"] == "automatico", "sin ajuste manual manda el resultado automático")
        r_ajuste = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/ajustes", headers=cabecera(token_admin), json={"tipo": "resultado", "valor": "LISTO", "motivo": "fiscalista revisó la tasa manualmente"})
        revisar(r_ajuste.status_code == 201, "el administrador registra un ajuste manual de resultado con motivo")
        det2 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_02}", headers=cabecera(token_admin)).json()
        revisar(det2["resultado_automatico"]["estado"] == "EXCEPCION" and det2["resultado_efectivo"]["estado"] == "LISTO", "se conservan ambos: el resultado automático sigue EXCEPCION y el manual LISTO es el vigente")
        revisar(det2["resultado_efectivo"]["fuente_estado"] == "manual" and det2["resultado_efectivo"]["vigente"] == "manual", "el detalle muestra que el resultado manual es el vigente")
        revisar(len(det2["resultado_automatico"]["hallazgos"]) > 0, "el ajuste no borra los hallazgos automáticos")
        ev_ajuste = bitacora_eventos(empresa_a, "panel_ajuste_manual_creado")
        revisar(bool(ev_ajuste) and ev_ajuste[-1]["detalle"]["valor_anterior"] == "EXCEPCION" and ev_ajuste[-1]["detalle"]["valor_nuevo"] == "LISTO" and ev_ajuste[-1]["detalle"]["motivo"] == "fiscalista revisó la tasa manualmente" and ev_ajuste[-1]["usuario_id"] is not None, "el ajuste queda en bitácora con quién, valor anterior, valor nuevo y motivo")
        revisar(snapshot_factura(empresa_a, UUID_02) == antes_xml, "el ajuste manual no modifica el XML ni los importes de la factura")
        r_corta = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/ajustes", headers=cabecera(token_admin), json={"tipo": "resultado", "valor": "EXCEPCION", "motivo": "abc"})
        revisar(r_corta.status_code == 422, "un motivo demasiado corto se rechaza")
        r_clasif = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/ajustes", headers=cabecera(token_admin), json={"tipo": "clasificacion", "valor": "610.01 Servicios", "motivo": "cuenta revisada por el fiscalista"})
        revisar(r_clasif.status_code == 201, "se registra también un ajuste manual de clasificación")
        det3 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_02}", headers=cabecera(token_admin)).json()
        revisar(det3["resultado_efectivo"]["cuenta"] == "610.01 Servicios" and det3["resultado_efectivo"]["fuente_cuenta"] == "manual", "la clasificación manual queda vigente sin borrar la automática")
        ajuste_id = next(a["id"] for a in det3["ajustes"] if a["estado"] == "vigente" and a["tipo"] == "resultado")
        r_deshacer = cliente.post(f"/api/v1/paneles/control/ajustes/{ajuste_id}/deshacer", headers=cabecera(token_fiscal), json={"motivo": "se corrigió el criterio aplicado"})
        revisar(r_deshacer.status_code == 200 and r_deshacer.json()["ajuste"]["estado"] == "anulado", "el fiscalista deshace el ajuste de resultado")
        det4 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_02}", headers=cabecera(token_admin)).json()
        revisar(det4["resultado_efectivo"]["estado"] == "EXCEPCION" and det4["resultado_efectivo"]["fuente_estado"] == "automatico", "al deshacer vuelve a quedar vigente el resultado automático")
        revisar(det4["resultado_efectivo"]["cuenta"] == "610.01 Servicios", "deshacer un ajuste no borra el otro tipo de ajuste vigente")
        revisar(bool(bitacora_eventos(empresa_a, "panel_ajuste_manual_deshecho")), "el deshacer también queda en bitácora")

        print("Reproceso desde una etapa sin pisar el ajuste manual")
        r_repro2 = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/reprocesar", headers=cabecera(token_admin), json={"desde_etapa": "g3", "motivo": "reprobar desde cuadre aritmético"})
        revisar(r_repro2.status_code == 202, "se encola el reproceso desde g3")
        with psycopg.connect(DSN, autocommit=True) as con:
            auditorias_antes = con.execute("SELECT count(*) FROM auditorias WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
            eventos_antes = con.execute("SELECT count(*) FROM flujo_eventos WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_a, UUID_02)).fetchone()[0]
        salida = worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(salida is not None and salida["estado"] == "terminado", f"el worker procesa el reproceso ({salida and salida.get('error')})")
        with psycopg.connect(DSN, autocommit=True) as con:
            auditorias_despues = con.execute("SELECT count(*) FROM auditorias WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
            eventos_despues = con.execute("SELECT count(*) FROM flujo_eventos WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_a, UUID_02)).fetchone()[0]
            etapas_repro = [f[0] for f in con.execute("SELECT etapa FROM flujo_eventos WHERE tenant_id = %s AND uuid_cfdi = %s ORDER BY id DESC LIMIT 5", (empresa_a, UUID_02)).fetchall()][::-1]
        revisar(auditorias_despues == auditorias_antes + 1, "el reproceso guarda una auditoría nueva sin borrar la anterior")
        revisar(eventos_despues == eventos_antes + 5 and etapas_repro == ["g3", "g4", "g5", "g6", "dictamen"], "el reproceso desde g3 registra solo las etapas g3 a dictamen")
        revisar(bool(bitacora_eventos(empresa_a, "panel_factura_reprocesada")), "el reproceso queda en bitácora")
        det5 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_02}", headers=cabecera(token_admin)).json()
        vigente_clasif = [a for a in det5["ajustes"] if a["estado"] == "vigente"]
        revisar(len(vigente_clasif) == 1 and vigente_clasif[0]["tipo"] == "clasificacion", "el reproceso no pisa ni borra el ajuste manual vigente")
        revisar(det5["resultado_efectivo"]["cuenta"] == "610.01 Servicios" and det5["resultado_efectivo"]["fuente_cuenta"] == "manual", "el ajuste manual sigue vigente después de reprocesar")
        revisar(snapshot_factura(empresa_a, UUID_02) == antes_xml, "el reproceso no modifica el XML de la factura")

        print("Mes cerrado: no cambia por ajuste manual ni reproceso")
        det_abierto = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_01}", headers=cabecera(token_admin)).json()
        revisar(det_abierto.get("periodo_cierre", {}).get("estado") == "abierto" and det_abierto["periodo_cierre"].get("origen") == "sin_contabilidad", "sin fila de cierre y sin Contabilidad conectada el detalle muestra abierto (solo Auditoría)")
        cerrar_periodo(empresa_a, fecha_factura.year, fecha_factura.month)
        det_cerrado = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_01}", headers=cabecera(token_admin)).json()
        revisar(det_cerrado.get("periodo_cierre", {}).get("estado") == "cerrado", "con el periodo cerrado el detalle muestra el cierre como cerrado")
        r_cerrado_ajuste = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_01}/ajustes", headers=cabecera(token_admin), json={"tipo": "resultado", "valor": "EXCEPCION", "motivo": "intento en mes cerrado"})
        revisar(r_cerrado_ajuste.status_code == 409 and "cerrado" in r_cerrado_ajuste.json()["detail"].lower(), "un ajuste manual en mes cerrado se bloquea con aviso de reabrir")
        r_cerrado_repro = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_01}/reprocesar", headers=cabecera(token_admin), json={"desde_etapa": "g3", "motivo": "intento en mes cerrado"})
        revisar(r_cerrado_repro.status_code == 409, "un reproceso en mes cerrado también se bloquea")
        vigente_id = vigente_clasif[0]["id"]
        revisar(cliente.post(f"/api/v1/paneles/control/ajustes/{vigente_id}/deshacer", headers=cabecera(token_admin), json={"motivo": "intento en mes cerrado"}).status_code == 409, "deshacer un ajuste en mes cerrado se bloquea")
        abrir_periodo(empresa_a, fecha_factura.year, fecha_factura.month)
        r_abierto = cliente.post(f"/api/v1/paneles/control/ajustes/{vigente_id}/deshacer", headers=cabecera(token_admin), json={"motivo": "mes reabierto para corregir"})
        revisar(r_abierto.status_code == 200, "al reabrir el periodo el ajuste se puede deshacer")

        print("Análisis por empresa y periodo; cada cifra abre sus CFDI")
        r_an = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_auditor))
        revisar(r_an.status_code == 200, "un auditor consulta el análisis")
        an = r_an.json()
        revisar(an["empresa"]["rfc"] == RFC_A and an["periodo"]["anio"] == 2026 and an["periodo"]["mes"] == 11, "el análisis identifica empresa y periodo")
        revisar(an["volumen"] == 3, "el volumen del periodo es 3 facturas")
        figuras = {f["clave"]: f["total"] for f in an["figuras"]}
        revisar(figuras["volumen"] == an["volumen"], "la cifra de volumen muestra el total del periodo")
        revisar(sum(figuras[k] for k in ("aprobados", "alertas", "bloqueos", "sin_auditoria")) == an["volumen"], "aprobados, alertas, bloqueos y sin auditoría suman el volumen")
        revisar(bool(an["causas"]), "las causas frecuentes no están vacías cuando hay hallazgos en el periodo")
        revisar(an["resolucion"]["solo"] + an["resolucion"]["a_mano"] + an["resolucion"]["pendientes"] == an["volumen"], "resuelto solo, a mano y pendiente suma el volumen")
        revisar(an["resolucion"]["a_mano"] == 0, "tras deshacer los ajustes no quedan facturas resueltas a mano")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            suma_total = con.execute(
                "SELECT sum(total) FROM facturas WHERE fecha >= '2026-11-01' AND fecha < '2026-12-01'"
            ).fetchone()[0]
        revisar(str(an["monto_total"]) == str(suma_total), "el monto total coincide con la suma de las facturas del periodo")
        for figura in an["figuras"]:
            r_fig = cliente.get(
                f"/api/v1/paneles/analisis/facturas?anio=2026&mes=11&grupo={figura['clave']}",
                headers=cabecera(token_auditor),
            )
            revisar(r_fig.status_code == 200 and r_fig.json()["total"] == figura["total"] and len(r_fig.json()["facturas"]) == figura["total"], f"la cifra {figura['clave']} abre exactamente sus {figura['total']} CFDI")
            if figura["clave"] == "volumen":
                revisar(figura["total"] == an["volumen"] and r_fig.json()["total"] == an["volumen"], "volumen abre el mismo total del periodo")
        for causa in an["causas"][:4]:
            r_causa = cliente.get(
                "/api/v1/paneles/analisis/facturas",
                headers=cabecera(token_auditor),
                params={"anio": 2026, "mes": 11, "codigo": causa["codigo"], "gate": causa["gate"]},
            )
            revisar(r_causa.status_code == 200 and r_causa.json()["total"] == causa["total"], f"la causa {causa['codigo']} abre exactamente sus {causa['total']} CFDI")
        revisar(bool(an["proveedores"]), "el análisis muestra proveedores del periodo")
        for prov in an["proveedores"]:
            if prov["incidencias"] <= 0:
                continue
            r_prov = cliente.get(
                "/api/v1/paneles/analisis/facturas",
                headers=cabecera(token_auditor),
                params={"anio": 2026, "mes": 11, "grupo": "proveedor", "rfc_emisor": prov["rfc_emisor"]},
            )
            revisar(r_prov.status_code == 200 and r_prov.json()["total"] == prov["incidencias"], f"el proveedor {prov['rfc_emisor']} abre exactamente sus {prov['incidencias']} incidencias")
        for clave in ("solo", "a_mano", "pendientes"):
            r_res = cliente.get(
                f"/api/v1/paneles/analisis/facturas?anio=2026&mes=11&grupo={clave}",
                headers=cabecera(token_auditor),
            )
            revisar(r_res.status_code == 200 and r_res.json()["total"] == an["resolucion"][clave], f"la cifra de resolución {clave} abre exactamente sus {an['resolucion'][clave]} CFDI")
        revisar(cliente.get("/api/v1/paneles/analisis?anio=2026", headers=cabecera(token_auditor)).status_code == 400, "un periodo a medias se rechaza con 400")
        revisar(cliente.get("/api/v1/paneles/analisis?anio=2026&mes=13", headers=cabecera(token_auditor)).status_code == 400, "un mes inválido se rechaza con 400")
        revisar(cliente.get("/api/v1/paneles/analisis?anio=2026&mes=12", headers=cabecera(token_auditor)).json()["volumen"] == 0, "un periodo sin facturas devuelve volumen cero")

        # Un ajuste manual cambia la cifra de aprobados/bloqueos y su drilldown.
        r_aj2 = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_02}/ajustes", headers=cabecera(token_admin), json={"tipo": "resultado", "valor": "LISTO", "motivo": "ajuste para probar análisis"})
        revisar(r_aj2.status_code == 201, "se registra un ajuste para comprobar que el análisis sigue el resultado vigente")
        an2 = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_auditor)).json()
        fig2 = {f["clave"]: f["total"] for f in an2["figuras"]}
        revisar(fig2["aprobados"] == figuras["aprobados"] + 1 and fig2["bloqueos"] == figuras["bloqueos"] - 1, "el ajuste manual mueve la cifra de bloqueos a aprobados")
        revisar(an2["resolucion"]["a_mano"] == 1, "el análisis cuenta la factura como resuelta a mano")
        r_aprob = cliente.get("/api/v1/paneles/analisis/facturas?anio=2026&mes=11&grupo=aprobados", headers=cabecera(token_auditor)).json()
        revisar(r_aprob["total"] == fig2["aprobados"] and any(f["uuid_cfdi"] == UUID_02 and f["fuente_estado"] == "manual" for f in r_aprob["facturas"]), "la cifra de aprobados abre la factura ajustada y muestra su fuente manual")

        print("Reproceso fiel: XML sin conceptos conserva estado y códigos (M1), decisiones arrastradas (B3) y usuario en bitácora (B4)")
        empresa_c = str(api_cli.crear_empresa("Paneles de Prueba Gamma", RFC_C))
        api_cli.crear_usuario(RFC_C, "admin.gamma@prueba.mx", "Admin Gamma", "administrador", PWD)
        token_c = login(RFC_C, "admin.gamma@prueba.mx")
        UUID_13 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        subir(token_c, "13_sin_conceptos.xml")
        procesado_c = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(procesado_c is not None and procesado_c["estado"] == "terminado", "el XML sin conceptos se importa y procesa")
        auto_13 = ultima_auditoria(empresa_c, UUID_13)
        revisar(auto_13["estado"] == "EXCEPCION" and "FISCAL_SIN_CONCEPTOS" in auto_13["codigos"], "al importar, el XML sin conceptos queda en EXCEPCION con FISCAL_SIN_CONCEPTOS y sus bloqueos")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE hallazgos SET estado = 'aceptado', nota = 'excepción aceptada por el fiscalista' "
                "WHERE tenant_id = %s AND auditoria_id = %s AND codigo = 'FISCAL_SIN_CONCEPTOS'",
                (empresa_c, auto_13["id"]),
            )
        r_repro_c = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "comparar importación y reproceso"})
        revisar(r_repro_c.status_code == 202, "se encola el reproceso del XML sin conceptos")
        salida_c = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_c is not None and salida_c["estado"] == "terminado", f"el worker reprocesa el XML sin conceptos ({salida_c and salida_c.get('error')})")
        repro_13 = ultima_auditoria(empresa_c, UUID_13)
        revisar(repro_13["id"] != auto_13["id"], "el reproceso guarda una auditoría nueva")
        revisar(repro_13["estado"] == auto_13["estado"] and sorted(repro_13["codigos"]) == sorted(auto_13["codigos"]), "importar y reprocesar el mismo XML dan igual estado y códigos (M1)")
        aceptado = next((h for h in repro_13["hallazgos"] if h["codigo"] == "FISCAL_SIN_CONCEPTOS"), {})
        revisar(aceptado.get("estado") == "aceptado" and aceptado.get("nota") == "excepción aceptada por el fiscalista", "la decisión y la nota de una excepción aceptada se arrastran al reprocesar (B3)")
        ev_repro_c = bitacora_eventos(empresa_c, "panel_factura_reprocesada")
        revisar(bool(ev_repro_c) and ev_repro_c[-1]["usuario_id"] is not None, "el evento de reproceso registra el usuario del trabajo (B4)")

        print("Clasificación sola no resuelve un bloqueo (B12)")
        r_clas_c = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes", headers=cabecera(token_c), json={"tipo": "clasificacion", "valor": "610.02 Pruebas", "motivo": "solo cuenta contable"})
        revisar(r_clas_c.status_code == 201, "se registra una clasificación manual en la factura bloqueada")
        an_c = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_c)).json()
        revisar(an_c["resolucion"]["a_mano"] == 0 and an_c["resolucion"]["pendientes"] == 1, "ajustar solo la clasificación no cuenta como resuelto a mano un CFDI bloqueado (B12)")

        print("Decisión de Angel: LISTO manual cuenta como listo en la bandeja (y se deshace)")
        r_b_exc = cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c))
        revisar(r_b_exc.status_code == 200 and r_b_exc.json()["total"] == 1 and [f["uuid_cfdi"] for f in r_b_exc.json()["facturas"]] == [UUID_13], "antes del ajuste el CFDI bloqueado está en la bandeja como EXCEPCION una sola vez")
        revisar(cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["total"] == 0, "antes del ajuste no hay listos en la empresa C")
        xml_13_antes = snapshot_factura(empresa_c, UUID_13)
        r_aj_listo = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes", headers=cabecera(token_c), json={"tipo": "resultado", "valor": "LISTO", "motivo": "fiscalista revisó y da por listo"})
        revisar(r_aj_listo.status_code == 201, "se registra el ajuste manual LISTO del CFDI bloqueado")
        r_b_listo = cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c))
        b_listo = r_b_listo.json()
        revisar(r_b_listo.status_code == 200 and b_listo["total"] == 1 and len(b_listo["facturas"]) == 1 and b_listo["facturas"][0]["uuid_cfdi"] == UUID_13, "el LISTO manual entra al conteo y filtro de listos de la bandeja una sola vez")
        f_listo = b_listo["facturas"][0]
        revisar(f_listo["estado_auditoria"] == "LISTO" and f_listo["estado_automatico"] == "EXCEPCION" and f_listo["fuente_estado"] == "manual", "la bandeja distingue el LISTO manual y conserva el resultado automático EXCEPCION")
        revisar(f_listo.get("ajuste_manual", {}).get("motivo") == "fiscalista revisó y da por listo" and f_listo["ajuste_manual"].get("creado_por", {}).get("email") == "admin.gamma@prueba.mx" and f_listo["ajuste_manual"].get("creado_en"), "la bandeja muestra quién, cuándo y motivo del LISTO manual")
        revisar(f_listo["bloqueos_abiertos"] == 0 and f_listo["bloqueos_abiertos_automaticos"] > 0, "para la bandeja el LISTO manual ya no tiene bloqueos abiertos, pero conserva el conteo automático")
        revisar(cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()["total"] == 0, "el filtro EXCEPCION ya no cuenta el CFDI marcado LISTO a mano")
        det_b = cliente.get(f"/api/v1/facturas/{UUID_13}", headers=cabecera(token_c)).json()
        revisar(det_b["factura"]["estado_auditoria"] == "LISTO" and det_b["auditoria"]["estado"] == "EXCEPCION", "el detalle de bandeja muestra el LISTO efectivo y conserva la auditoría automática EXCEPCION")
        revisar(det_b["resultado_efectivo"]["fuente_estado"] == "manual" and det_b["resultado_efectivo"]["ajuste_manual"]["motivo"] == "fiscalista revisó y da por listo", "el detalle de bandeja expone el ajuste manual vigente con su motivo")
        an_c2 = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_c)).json()
        revisar(an_c2["figuras"][1]["total"] == 1 and an_c2["figuras"][3]["total"] == 0 and an_c2["resolucion"]["a_mano"] == 1, "el panel de análisis coincide: aprobados 1, bloqueos 0, resuelto a mano 1")
        det_ctrl_c = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_13}", headers=cabecera(token_c)).json()
        revisar(det_ctrl_c["resultado_efectivo"]["estado"] == "LISTO" and det_ctrl_c["resultado_efectivo"]["fuente_estado"] == "manual", "el panel de control coincide con la bandeja en el LISTO manual")
        revisar(snapshot_factura(empresa_c, UUID_13) == xml_13_antes, "el LISTO manual no modifica el XML ni los importes")
        b_listo_a = cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_admin)).json()
        revisar(all(f["uuid_cfdi"] != UUID_13 for f in b_listo_a["facturas"]), "el ajuste de la empresa C no afecta la bandeja de la empresa A")
        ajuste_listo_id = f_listo["ajuste_manual"]["id"]
        r_deshacer_listo = cliente.post(f"/api/v1/paneles/control/ajustes/{ajuste_listo_id}/deshacer", headers=cabecera(token_c), json={"motivo": "se revisó de nuevo y sigue bloqueado"})
        revisar(r_deshacer_listo.status_code == 200, "se deshace el ajuste LISTO manual")
        r_b_exc2 = cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()
        revisar(r_b_exc2["total"] == 1 and r_b_exc2["facturas"][0]["uuid_cfdi"] == UUID_13 and r_b_exc2["facturas"][0]["estado_automatico"] == "EXCEPCION", "al deshacer, el CFDI vuelve a EXCEPCION en la bandeja")
        revisar(cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["total"] == 0, "al deshacer, el listo manual sale del conteo de listos")
        an_c3 = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_c)).json()
        revisar(an_c3["figuras"][3]["total"] == 1 and an_c3["figuras"][1]["total"] == 0 and an_c3["resolucion"]["a_mano"] == 0, "al deshacer, el análisis corrige los conteos: bloqueos 1, aprobados 0, a mano 0")

        print("Decisión de Angel: la pausa detiene cargas manuales y el motivo se ve; al reanudar se procesa sin perder ni duplicar")
        r_pausa_c = cliente.put("/api/v1/paneles/control/automatico", headers=cabecera(token_c), json={"pausado": True, "motivo": "revisión de cargas manuales"})
        revisar(r_pausa_c.status_code == 200 and r_pausa_c.json()["pausado"] is True, "se pausa la empresa C con motivo")
        with psycopg.connect(DSN, autocommit=True) as con:
            facturas_c_antes = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (empresa_c,)).fetchone()[0]
            trabajos_c_antes = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (empresa_c,)).fetchone()[0]
        r_subida = cliente.post("/api/v1/archivos", headers=cabecera(token_c), files={"archivo": ("02_iva_tasa_invalida.xml", (FIX / "02_iva_tasa_invalida.xml").read_bytes(), "application/xml")})
        revisar(r_subida.status_code == 202 and r_subida.json().get("empresa_pausada") is True and "revisión de cargas manuales" in (r_subida.json().get("aviso_pausa") or ""), "con la empresa pausada la carga manual se acepta en cola y el usuario ve el motivo")
        revisar(worker.procesar_siguiente(tenant_id=empresa_c) is None, "con la empresa pausada el worker no procesa la carga manual")
        with psycopg.connect(DSN, autocommit=True) as con:
            pendientes_c = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND estado = 'pendiente'", (empresa_c,)).fetchone()[0]
            facturas_c_pausa = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (empresa_c,)).fetchone()[0]
        revisar(pendientes_c == 1 and facturas_c_pausa == facturas_c_antes, "la carga manual queda pendiente y no se pierde ni se duplica mientras la empresa está pausada")
        revisar(cliente.get("/api/v1/paneles/control", headers=cabecera(token_admin)).json()["pausado"] is False, "la pausa de la empresa C no afecta a la empresa A")
        r_reanuda_c = cliente.put("/api/v1/paneles/control/automatico", headers=cabecera(token_c), json={"pausado": False, "motivo": "terminó la revisión de cargas"})
        revisar(r_reanuda_c.status_code == 200 and r_reanuda_c.json()["pausado"] is False, "se reanuda la empresa C")
        salida_carga = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_carga is not None and salida_carga["estado"] == "terminado", f"al reanudar, el worker procesa la carga manual ({salida_carga and salida_carga.get('error')})")
        with psycopg.connect(DSN, autocommit=True) as con:
            trabajos_c = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (empresa_c,)).fetchone()[0]
            facturas_c_despues = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (empresa_c,)).fetchone()[0]
        revisar(trabajos_c == trabajos_c_antes + 1 and facturas_c_despues == facturas_c_antes + 1, "al reanudar se procesa una sola vez: no se pierde ni se duplica nada")

        print("Concurrencia (B5) e identificadores inválidos (B6)")
        cliente_seguro = TestClient(aplicacion, raise_server_exceptions=False)
        r_inv_factura = cliente_seguro.post("/api/v1/paneles/control/facturas/NO-ES-UUID/ajustes", headers=cabecera(token_admin), json={"tipo": "resultado", "valor": "LISTO", "motivo": "uuid inválido"})
        revisar(r_inv_factura.status_code in (404, 422), f"un UUID de factura inválido responde 404/422 y no 500 ({r_inv_factura.status_code})")
        r_inv_ajuste = cliente_seguro.post("/api/v1/paneles/control/ajustes/NO-ES-UUID/deshacer", headers=cabecera(token_admin), json={"motivo": "id inválido"})
        revisar(r_inv_ajuste.status_code in (404, 422), f"un id de ajuste inválido responde 404/422 y no 500 ({r_inv_ajuste.status_code})")
        det_03 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_03}", headers=cabecera(token_admin)).json()
        valor_03 = "EXCEPCION" if det_03["resultado_efectivo"]["estado"] != "EXCEPCION" else "LISTO"
        def ajustar(_):
            return cliente_seguro.post(
                f"/api/v1/paneles/control/facturas/{UUID_03}/ajustes",
                headers=cabecera(token_admin),
                json={"tipo": "resultado", "valor": valor_03, "motivo": "prueba de concurrencia"},
            ).status_code
        with ThreadPoolExecutor(max_workers=8) as pool:
            estados_ajuste = list(pool.map(ajustar, range(8)))
        revisar(estados_ajuste.count(201) == 1 and estados_ajuste.count(409) == 7, f"8 ajustes simultáneos: uno se acepta y el resto responde 409 ({estados_ajuste})")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            vigentes_03 = con.execute(
                "SELECT count(*) FROM flujo_ajustes_manuales a JOIN facturas f ON f.id = a.factura_id "
                "WHERE f.uuid_cfdi = %s AND a.estado = 'vigente' AND a.tipo = 'resultado'",
                (UUID_03,),
            ).fetchone()[0]
        revisar(vigentes_03 == 1, "tras la concurrencia queda un solo ajuste vigente sin pérdida")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM trabajos WHERE tenant_id = %s AND tipo = 'reproceso_factura' AND estado = 'pendiente'", (empresa_a,))
        def reprocesar(_):
            return cliente_seguro.post(
                f"/api/v1/paneles/control/facturas/{UUID_03}/reprocesar",
                headers=cabecera(token_admin),
                json={"desde_etapa": "g3", "motivo": "prueba de concurrencia"},
            ).status_code
        with ThreadPoolExecutor(max_workers=8) as pool:
            estados_repro = list(pool.map(reprocesar, range(8)))
        revisar(estados_repro.count(202) == 1 and estados_repro.count(409) == 7, f"8 reprocesos simultáneos: uno se encola y el resto responde 409 ({estados_repro})")
        with psycopg.connect(DSN, autocommit=True) as con:
            pendientes_03 = con.execute(
                "SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'reproceso_factura' AND estado = 'pendiente' AND parametros->>'uuid_cfdi' = %s",
                (empresa_a, UUID_03),
            ).fetchone()[0]
        revisar(pendientes_03 == 1, "tras la concurrencia queda un solo reproceso en cola")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM trabajos WHERE tenant_id = %s AND tipo = 'reproceso_factura' AND estado = 'pendiente'", (empresa_a,))

        print("M1 históricos: recuperar procedencia del archivo guardado o rechazar sin auditar")
        auto_hist = ultima_auditoria(empresa_c, UUID_13)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_c, UUID_13),
            )
        r_hist = cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso histórico tras migración 047"},
        )
        revisar(r_hist.status_code in (202, 409), f"el reproceso histórico se encola o se rechaza claro ({r_hist.status_code})")
        if r_hist.status_code == 202:
            salida_hist = worker.procesar_siguiente(tenant_id=empresa_c)
            revisar(salida_hist is not None and salida_hist["estado"] == "terminado", f"el worker reprocesa el histórico recuperando el origen ({salida_hist and salida_hist.get('error')})")
            repro_hist = ultima_auditoria(empresa_c, UUID_13)
            revisar(repro_hist["id"] != auto_hist["id"] and repro_hist["estado"] == auto_hist["estado"] and sorted(repro_hist["codigos"]) == sorted(auto_hist["codigos"]), "un XML sin conceptos anterior a la 047 conserva estado y bloqueos al reprocesar (M1)")
            with psycopg.connect(DSN, autocommit=True) as con:
                proc_13 = con.execute("SELECT procedencia FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13)).fetchone()[0]
            revisar(proc_13 == "xml", "la procedencia recuperada del XML guardado queda persistida en la factura")

        pue99 = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        pue99 = pue99.replace('FormaPago="03"', 'FormaPago="99"').replace(
            "11111111-1111-1111-1111-111111111111", "dddddddd-dddd-dddd-dddd-dddddddddddd"
        ).replace('Folio="1001"', 'Folio="2001"')
        UUID_PUE99 = "dddddddd-dddd-dddd-dddd-dddddddddddd"
        subir_bytes(token_c, "pue_forma_99.xml", pue99.encode("utf-8"))
        proc_pue99 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_pue99 is not None and proc_pue99["estado"] == "terminado", "se importa el caso PUE con forma de pago 99")
        auto_pue99 = ultima_auditoria(empresa_c, UUID_PUE99)
        revisar(auto_pue99["estado"] == "EXCEPCION" and "FISCAL_FORMA_PAGO_99" in auto_pue99["codigos"], "el PUE con forma 99 queda en EXCEPCION con FISCAL_FORMA_PAGO_99")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_c, UUID_PUE99),
            )
        r_hist_pue = cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_PUE99}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso histórico PUE forma 99"},
        )
        revisar(r_hist_pue.status_code == 202, "se encola el reproceso histórico del PUE forma 99")
        salida_hist_pue = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_hist_pue is not None and salida_hist_pue["estado"] == "terminado", f"el worker reprocesa el PUE histórico sin perder su origen ({salida_hist_pue and salida_hist_pue.get('error')})")
        repro_pue99 = ultima_auditoria(empresa_c, UUID_PUE99)
        revisar(repro_pue99["estado"] == "EXCEPCION" and "FISCAL_FORMA_PAGO_99" in repro_pue99["codigos"], "un PUE forma 99 anterior a la 047 conserva FISCAL_FORMA_PAGO_99 al reprocesar (M1)")

        auto_sin_archivo = ultima_auditoria(empresa_c, UUID_PUE99)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_c, UUID_PUE99),
            )
            con.execute(
                "UPDATE trabajos SET parametros = parametros - 'ruta_relativa' "
                "WHERE tenant_id = %s AND tipo = 'importacion' AND sha256 = %s",
                (empresa_c, snapshot_factura(empresa_c, UUID_PUE99).get("hash") or ""),
            )
        r_sin_archivo = cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_PUE99}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso sin archivo original disponible"},
        )
        revisar(r_sin_archivo.status_code == 409, f"sin archivo guardado ni procedencia responde 409 claro ({r_sin_archivo.status_code})")
        tras_rechazo = ultima_auditoria(empresa_c, UUID_PUE99)
        revisar(tras_rechazo["id"] == auto_sin_archivo["id"], "el rechazo por procedencia desconocida no crea una auditoría nueva")

        print("M4: arrastre uno a uno de decisiones solo al hallazgo equivalente")
        base_tasas = (FIX / "02_iva_tasa_invalida.xml").read_text(encoding="utf-8")
        import re as _re
        conceptos_dos = """<cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="81111500" Cantidad="1" ClaveUnidad="E48" Descripcion="Servicio con tasa quince" ValorUnitario="1000.00" Importe="1000.00" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.150000" Importe="150.00"/></cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
    <cfdi:Concepto ClaveProdServ="81111500" Cantidad="1" ClaveUnidad="E48" Descripcion="Servicio con tasa veinte" ValorUnitario="500.00" Importe="500.00" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado Base="500.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.200000" Importe="100.00"/></cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>"""
        impuestos_dos = """<cfdi:Impuestos TotalImpuestosTrasladados="250.00">
    <cfdi:Traslados>
      <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.150000" Importe="150.00"/>
      <cfdi:Traslado Base="500.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.200000" Importe="100.00"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>"""
        base_tasas = _re.sub(r"<cfdi:Conceptos>.*?</cfdi:Conceptos>", conceptos_dos, base_tasas, flags=_re.S)
        base_tasas = _re.sub(r'<cfdi:Impuestos TotalImpuestosTrasladados=.*?</cfdi:Impuestos>', impuestos_dos, base_tasas, flags=_re.S)
        base_tasas = (
            base_tasas.replace("22222222-2222-2222-2222-222222222222", "cccccccc-cccc-cccc-cccc-cccccccccccc")
            .replace('Folio="1002"', 'Folio="2002"')
            .replace('SubTotal="1000.00"', 'SubTotal="1500.00"')
            .replace('Total="1150.00"', 'Total="1750.00"')
        )
        UUID_TASAS = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        subir_bytes(token_c, "dos_tasas_invalidas.xml", base_tasas.encode("utf-8"))
        proc_tasas = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_tasas is not None and proc_tasas["estado"] == "terminado", "se importa el CFDI con dos tasas inválidas")
        hall_tasas = [h for h in hallazgos_ultima(empresa_c, UUID_TASAS) if h["codigo"] == "FISCAL_TASA_INVALIDA"]
        revisar(len(hall_tasas) == 2, f"el CFDI tiene dos hallazgos FISCAL_TASA_INVALIDA ({len(hall_tasas)})")
        elegido = hall_tasas[0]
        r_acepta_uno = cliente.patch(
            f"/api/v1/excepciones/{elegido['id']}",
            headers=cabecera(token_c),
            json={"estado": "aceptado", "nota": "solo la primera tasa está aceptada"},
        )
        revisar(r_acepta_uno.status_code == 200, "se acepta solo uno de los dos hallazgos de tasa")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_c,))
            prev_tasas = con.execute(
                "SELECT id, estado, nota, actualizado_por, actualizado_en FROM hallazgos WHERE id = %s",
                (elegido["id"],),
            ).fetchone()
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_TASAS}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso para probar arrastre uno a uno"},
        )
        salida_tasas = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_tasas is not None and salida_tasas["estado"] == "terminado", "se reprocesa el CFDI de dos tasas inválidas")
        hall_tasas2 = [h for h in hallazgos_ultima(empresa_c, UUID_TASAS) if h["codigo"] == "FISCAL_TASA_INVALIDA"]
        estados_tasas = sorted(h["estado"] for h in hall_tasas2)
        revisar(len(hall_tasas2) == 2 and estados_tasas == ["abierto", "aceptado"], f"tras reprocesar queda uno aceptado y el otro abierto ({estados_tasas}) (M4a)")
        aceptado_2 = next((h for h in hall_tasas2 if h["estado"] == "aceptado"), {})
        abierto_2 = next((h for h in hall_tasas2 if h["estado"] == "abierto"), {})
        revisar(aceptado_2.get("nota") == "solo la primera tasa está aceptada" and abierto_2.get("nota") in (None, ""), "la nota de la decisión solo se copia al hallazgo equivalente (M4a)")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_c,))
            nuevo_tasas = con.execute(
                "SELECT id, actualizado_por, actualizado_en FROM hallazgos WHERE id = %s",
                (aceptado_2["id"],),
            ).fetchone()
        revisar(prev_tasas[2] == aceptado_2.get("nota") and nuevo_tasas[1] == prev_tasas[3] and nuevo_tasas[2] == prev_tasas[4], "el hallazgo equivalente conserva autor y fecha de la decisión (M4)")

        base_oc = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        base_oc = base_oc.replace("11111111-1111-1111-1111-111111111111", "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee").replace('Folio="1001"', 'Folio="3001"')
        UUID_OC = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
        subir_bytes(token_c, "oc_para_reproceso.xml", base_oc.encode("utf-8"))
        proc_oc = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_oc is not None and proc_oc["estado"] == "terminado", "se importa el CFDI para la prueba de cotización")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
                "VALUES (%s, %s, 'OC-ARR-1', 'NDI150203K21', 1200.00, true)",
                (empresa_c, UUID_OC),
            )
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_OC}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso con cotización 1200"},
        )
        salida_oc1 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_oc1 is not None and salida_oc1["estado"] == "terminado", "se reprocesa con cotización de 1200")
        hall_oc = [h for h in hallazgos_ultima(empresa_c, UUID_OC) if h["codigo"] == "CONC_DIFERENCIA_OC"]
        revisar(len(hall_oc) == 1, "la cotización de 1200 genera CONC_DIFERENCIA_OC")
        r_acepta_oc = cliente.patch(
            f"/api/v1/excepciones/{hall_oc[0]['id']}",
            headers=cabecera(token_c),
            json={"estado": "aceptado", "nota": "diferencia autorizada"},
        )
        revisar(r_acepta_oc.status_code == 200, "se acepta el CONC_DIFERENCIA_OC")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_c,))
            prev_oc = con.execute(
                "SELECT estado, nota, actualizado_por, actualizado_en FROM hallazgos WHERE id = %s",
                (hall_oc[0]["id"],),
            ).fetchone()
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_OC}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso sin cambios de cotización"},
        )
        salida_oc2 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_oc2 is not None and salida_oc2["estado"] == "terminado", "se reprocesa sin cambios la cotización")
        hall_oc2 = [h for h in hallazgos_ultima(empresa_c, UUID_OC) if h["codigo"] == "CONC_DIFERENCIA_OC"]
        revisar(len(hall_oc2) == 1 and hall_oc2[0]["estado"] == "aceptado" and hall_oc2[0]["nota"] == "diferencia autorizada", "sin cambios, la decisión y la nota se conservan")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_c,))
            new_oc = con.execute(
                "SELECT actualizado_por, actualizado_en FROM hallazgos WHERE id = %s",
                (hall_oc2[0]["id"],),
            ).fetchone()
        revisar(new_oc[0] == prev_oc[2] and new_oc[1] == prev_oc[3], "sin cambios, el hallazgo conserva autor y fecha de la decisión")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE cotizaciones SET monto = 100.00 WHERE tenant_id = %s AND uuid_factura = %s", (empresa_c, UUID_OC))
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_OC}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso con cotización cambiada a 100"},
        )
        salida_oc3 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_oc3 is not None and salida_oc3["estado"] == "terminado", "se reprocesa con la cotización cambiada")
        hall_oc3 = [h for h in hallazgos_ultima(empresa_c, UUID_OC) if h["codigo"] == "CONC_DIFERENCIA_OC"]
        revisar(len(hall_oc3) == 1 and hall_oc3[0]["estado"] == "abierto", "si el hallazgo cambia de monto, la nueva versión queda abierta y no hereda la aceptación (M4b)")

        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE hallazgos SET estado = 'resuelto', nota = 'resuelto antes de reprocesar' "
                "WHERE tenant_id = %s AND id = %s",
                (empresa_c, aceptado_2["id"]),
            )
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_TASAS}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso con hallazgo resuelto que reaparece"},
        )
        salida_reabre = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_reabre is not None and salida_reabre["estado"] == "terminado", "se reprocesa con un hallazgo resuelto que reaparece")
        hall_reabre = [h for h in hallazgos_ultima(empresa_c, UUID_TASAS) if h["codigo"] == "FISCAL_TASA_INVALIDA"]
        revisar(len(hall_reabre) == 2 and all(h["estado"] == "abierto" for h in hall_reabre), "un hallazgo resuelto que reaparece se reabre (M4c)")

        print("B6 restante: UUID normalizado, nulos rechazados y filtro de ajustes")
        r_aj_urn_base = cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes",
            headers=cabecera(token_c),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "ajuste para probar UUID urn"},
        )
        revisar(r_aj_urn_base.status_code == 201, "se crea un ajuste para probar el UUID urn")
        ajuste_urn_id = r_aj_urn_base.json()["ajuste"]["id"]
        r_desh_urn = cliente_seguro.post(
            f"/api/v1/paneles/control/ajustes/urn:uuid:{ajuste_urn_id}/deshacer",
            headers=cabecera(token_c),
            json={"motivo": "deshacer con uuid urn normalizado"},
        )
        revisar(r_desh_urn.status_code == 200, f"deshacer acepta urn:uuid y normaliza el identificador ({r_desh_urn.status_code})")
        r_nul_valor = cliente_seguro.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes",
            headers=cabecera(token_c),
            json={"tipo": "clasificacion", "valor": "610.02\x00nulo", "motivo": "motivo válido sin nulo"},
        )
        revisar(r_nul_valor.status_code == 422, f"un carácter nulo en el valor responde 422 y no 500 ({r_nul_valor.status_code})")
        r_nul_motivo = cliente_seguro.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes",
            headers=cabecera(token_c),
            json={"tipo": "clasificacion", "valor": "610.02 Pruebas", "motivo": "motivo con\x00nulo"},
        )
        revisar(r_nul_motivo.status_code == 422, f"un carácter nulo en el motivo responde 422 y no 500 ({r_nul_motivo.status_code})")
        r_nul_mon = cliente_seguro.get("/api/v1/paneles/monitoreo/facturas/%00", headers=cabecera(token_c))
        revisar(r_nul_mon.status_code in (400, 404, 422), f"un carácter nulo en monitoreo/facturas responde 4xx y no 500 ({r_nul_mon.status_code})")
        r_nul_aj = cliente_seguro.get("/api/v1/paneles/control/ajustes?uuid_cfdi=%00", headers=cabecera(token_c))
        revisar(r_nul_aj.status_code in (400, 404, 422), f"un carácter nulo en el filtro de ajustes responde 4xx y no 500 ({r_nul_aj.status_code})")
        r_aj_urn = cliente.get(
            f"/api/v1/paneles/control/ajustes?uuid_cfdi=urn:uuid:{UUID_13}",
            headers=cabecera(token_c),
        )
        revisar(r_aj_urn.status_code == 200 and all(a["factura_uuid"] == UUID_13 for a in r_aj_urn.json()["ajustes"]), "el filtro de ajustes también normaliza urn:uuid")

        print("M5: el LISTO manual no tapa bloqueos nuevos aparecidos después del ajuste")
        r_m5 = cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes",
            headers=cabecera(token_c),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "LISTO manual para probar cambio posterior"},
        )
        revisar(r_m5.status_code == 201, "se crea el LISTO manual para la prueba de M5")
        def fila_m5():
            r = cliente.get("/api/v1/facturas", headers=cabecera(token_c))
            if r.status_code != 200:
                return {}
            return next((f for f in r.json()["facturas"] if f["uuid_cfdi"] == UUID_13), {})
        f_m5_0 = fila_m5()
        revisar(f_m5_0.get("estado_auditoria") == "LISTO" and f_m5_0.get("cambio_despues_ajuste") is False and f_m5_0.get("bloqueos_abiertos") == 0 and not f_m5_0.get("aviso_cambio_ajuste"), "sin cambios tras el ajuste, el LISTO manual no muestra aviso ni bloqueos (M5)")
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso sin cambios tras LISTO manual"},
        )
        salida_m5_sin = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_m5_sin is not None and salida_m5_sin["estado"] == "terminado", "se reprocesa sin cambios la factura con LISTO manual")
        f_m5_1 = fila_m5()
        revisar(f_m5_1.get("estado_auditoria") == "LISTO" and f_m5_1.get("cambio_despues_ajuste") is False and f_m5_1.get("bloqueos_abiertos") == 0 and not f_m5_1.get("aviso_cambio_ajuste"), "reprocesar con los mismos bloqueos mantiene LISTO sin aviso (M5)")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
        cliente.post(
            f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar",
            headers=cabecera(token_c),
            json={"desde_etapa": "recepcion", "motivo": "reproceso tras cancelación sobrevenida"},
        )
        salida_m5 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_m5 is not None and salida_m5["estado"] == "terminado", "se reprocesa la factura con un bloqueo nuevo posterior al ajuste")
        f_m5_2 = fila_m5()
        revisar(f_m5_2.get("estado_auditoria") == "EXCEPCION", "con bloqueo nuevo posterior, el LISTO manual regresa a EXCEPCION (regla de Angel)")
        revisar(f_m5_2.get("cambio_despues_ajuste") is True and f_m5_2.get("bloqueos_nuevos_despues_ajuste", 0) >= 1 and f_m5_2.get("bloqueos_abiertos", 0) >= 1, "con bloqueo nuevo se marca el cambio y se cuentan los bloqueos en la bandeja (M5)")
        revisar("Cambio después del ajuste" in (f_m5_2.get("aviso_cambio_ajuste") or ""), "la bandeja muestra el aviso de cambio después del ajuste (M5)")
        reg_m5 = f_m5_2.get("regreso_revision") or {}
        revisar(reg_m5.get("origen") == "manual" and reg_m5.get("desde") and any(h.get("codigo") == "VIG_ESTATUS" for h in (reg_m5.get("bloqueos_detalle") or [])), "la bandeja muestra qué bloqueo la regresó y desde cuándo, conservando el ajuste manual")
        revisar((f_m5_2.get("ajuste_manual") or {}).get("motivo") == "LISTO manual para probar cambio posterior" and (f_m5_2.get("ajuste_manual") or {}).get("creado_por", {}).get("email") == "admin.gamma@prueba.mx", "el LISTO manual anterior sigue en el historial con quién, cuándo y motivo")
        det_m5 = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_13}", headers=cabecera(token_c)).json()
        re_m5 = det_m5.get("resultado_efectivo") or {}
        revisar(re_m5.get("estado") == "EXCEPCION" and re_m5.get("cambio_despues_ajuste") is True and (re_m5.get("regreso_revision") or {}).get("desde"), "el panel de control también muestra el regreso a revisión con su bloqueo y fecha (M5)")
        r_exc_m5 = cliente.get("/api/v1/excepciones?estado=abierto", headers=cabecera(token_c))
        exc_m5 = [e for e in r_exc_m5.json().get("excepciones", []) if e["factura"]["uuid_cfdi"] == UUID_13 and e["codigo"] == "VIG_ESTATUS"]
        revisar(r_exc_m5.status_code == 200 and bool(exc_m5) and exc_m5[0].get("factura_listo_manual") is True and exc_m5[0].get("factura_estado_efectivo") == "EXCEPCION", "las excepciones muestran la factura regresada a EXCEPCION y conservan que hubo LISTO manual (B14)")

        print("A1: folios en mayúsculas se abren, reprocesan y ajustan sin cambiar el folio guardado")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
        xml_upper = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        UUID_UPPER = "FEDCBA98-7654-3210-FEDC-BA9876543210"
        UUID_LOWER = UUID_UPPER.lower()
        xml_upper = xml_upper.replace("11111111-1111-1111-1111-111111111111", UUID_UPPER).replace('Folio="1001"', 'Folio="7001"')
        subir_bytes(token_c, "mayusculas.xml", xml_upper.encode("utf-8"))
        proc_upper = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_upper is not None and proc_upper["estado"] == "terminado", "se importa XML con folio en mayúsculas")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_c,))
            guardado = con.execute("SELECT uuid_cfdi FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (empresa_c, UUID_UPPER)).fetchone()
        revisar(guardado is not None and guardado[0] == UUID_UPPER, "el folio se conserva tal como llegó, en mayúsculas")
        r_ctrl_up = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_UPPER}", headers=cabecera(token_c))
        revisar(r_ctrl_up.status_code == 200 and r_ctrl_up.json()["factura"]["uuid_cfdi"] == UUID_UPPER, "control abre una factura con folio en mayúsculas sin cambiar el guardado")
        r_mon_up = cliente.get(f"/api/v1/paneles/monitoreo/facturas/{UUID_UPPER}", headers=cabecera(token_c))
        revisar(r_mon_up.status_code == 200, "monitoreo abre una factura con folio en mayúsculas")
        r_repro_up = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_LOWER}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con folio en minúsculas"})
        revisar(r_repro_up.status_code == 202, "reprocesar una factura con folio en mayúsculas usando minúsculas responde 202")
        proc_up2 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_up2 is not None and proc_up2["estado"] == "terminado", "el reproceso de folio en mayúsculas termina bien")
        r_aj_up = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_UPPER}/ajustes", headers=cabecera(token_c), json={"tipo": "resultado", "valor": "LISTO", "motivo": "ajuste con folio en mayúsculas"})
        revisar(r_aj_up.status_code == 201, "ajustar una factura con folio en mayúsculas responde 201")
        r_aj_up_filtro = cliente.get(f"/api/v1/paneles/control/ajustes?uuid_cfdi={UUID_LOWER}", headers=cabecera(token_c))
        revisar(r_aj_up_filtro.status_code == 200 and any(a["factura_uuid"] == UUID_UPPER for a in r_aj_up_filtro.json()["ajustes"]), "el ajuste con folio en mayúsculas aparece en el filtro aunque se consulte en minúsculas")
        r_band_up = cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c))
        revisar(r_band_up.status_code == 200 and any(f["uuid_cfdi"] == UUID_UPPER for f in r_band_up.json()["facturas"]), "la bandeja muestra el folio en mayúsculas y su ajuste")
        r_det_up = cliente.get(f"/api/v1/facturas/{UUID_LOWER}", headers=cabecera(token_c))
        revisar(r_det_up.status_code == 200 and r_det_up.json()["factura"]["uuid_cfdi"] == UUID_UPPER, "el detalle de bandeja abre por minúsculas y devuelve el folio guardado en mayúsculas")

        csv_upper = (
            "UUID,RFC emisor,Nombre emisor,RFC receptor,Fecha,Subtotal,IVA,Total,Moneda,Forma pago,Metodo pago,Tipo\n"
            f"{UUID_UPPER},NDI150203K21,Proveedor CSV,{RFC_C},2026-11-21,100.00,16.00,116.00,MXN,03,PUE,I\n"
        )
        subir_bytes(token_c, "folio_mayusculas.csv", csv_upper.encode("utf-8"))
        proc_csv = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_csv is not None and proc_csv["estado"] == "terminado", "se importa CSV con folio en mayúsculas")
        r_aj_csv = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_UPPER}/ajustes", headers=cabecera(token_c), json={"tipo": "clasificacion", "valor": "610.01 CSV", "motivo": "clasificación de factura CSV en mayúsculas"})
        revisar(r_aj_csv.status_code == 201, "ajustar una factura de CSV con folio en mayúsculas responde 201")
        r_aj_csv_filtro = cliente.get(f"/api/v1/paneles/control/ajustes?uuid_cfdi={UUID_UPPER}", headers=cabecera(token_c))
        revisar(r_aj_csv_filtro.status_code == 200 and any(a["factura_uuid"] == UUID_UPPER and a["valor_nuevo"] == "610.01 CSV" for a in r_aj_csv_filtro.json()["ajustes"]), "el ajuste de la factura CSV aparece en el filtro")

        print("M1: prioridad de huella, Excel/CSV y archivos fallidos al recuperar procedencia")
        import zipfile as _zipfile
        import tempfile as _tempfile
        import muestras as _muestras
        from pathlib import Path as _Path
        import almacen as _almacen

        def _ruta_original(tenant_id: str, uuid_cfdi: str) -> tuple[str, str]:
            with psycopg.connect(DSN) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                fila = con.execute(
                    "SELECT t.id, t.parametros->>'ruta_relativa' FROM trabajos t "
                    "WHERE t.tenant_id = %s AND t.tipo = 'importacion' "
                    "AND t.resultado->>'importacion_id' IN ("
                    "  SELECT ia.importacion_id::text FROM importacion_archivos ia "
                    "  WHERE ia.tenant_id = %s AND lower(ia.uuid_cfdi) = lower(%s)) "
                    "ORDER BY t.creado_en DESC LIMIT 1",
                    (tenant_id, tenant_id, uuid_cfdi),
                ).fetchone()
            return (str(fila[0]), str(fila[1])) if fila else ("", "")

        # a) ZIP con XML y CSV de la misma factura: debe ganar el XML por huella exacta.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET procedencia = NULL, desglose_impuestos = false "
                "WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13),
            )
        job_13, ruta_13 = _ruta_original(empresa_c, UUID_13)
        ruta_13_abs = _almacen.resolver(ruta_13)
        xml_13_orig = ruta_13_abs.read_bytes()
        csv_13 = ("UUID,RFC emisor,Nombre emisor,RFC receptor,Fecha,Subtotal,IVA,Total,Moneda,Forma pago,Metodo pago,Tipo\n"
                  f"{UUID_13},NDI150203K21,Proveedor CSV,{RFC_C},2026-11-21,100.00,16.00,116.00,MXN,03,PUE,I\n").encode()
        with _zipfile.ZipFile(ruta_13_abs, "w", _zipfile.ZIP_DEFLATED) as z:
            z.writestr("factura.xml", xml_13_orig)
            z.writestr("factura.csv", csv_13)
        r_repro_zip = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con ZIP mixto XML y CSV"})
        revisar(r_repro_zip.status_code == 202, "se encola el reproceso del histórico con ZIP mixto")
        salida_zip = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_zip is not None and salida_zip["estado"] == "terminado", f"el ZIP mixto se reprocesa eligiendo el XML ({salida_zip and salida_zip.get('error')})")
        with psycopg.connect(DSN, autocommit=True) as con:
            proc_zip = con.execute("SELECT procedencia FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13)).fetchone()[0]
        repro_zip = ultima_auditoria(empresa_c, UUID_13)
        revisar(proc_zip == "xml", "con ZIP de XML y CSV de la misma factura gana el XML por huella exacta")
        revisar(repro_zip["estado"] == auto_13["estado"] and sorted(repro_zip["codigos"]) == sorted(auto_13["codigos"]), "el ZIP mixto no quita bloqueos ni cambia el estado de la factura (M1a)")

        # b) Excel suelto (es un ZIP por dentro) con folio en mayúsculas dentro de sus filas.
        UUID_XLSX = "ABCDEF01-2345-6789-ABCD-EF0123456789"
        filas_xlsx = [
            ["UUID", "RFC emisor", "Nombre emisor", "RFC receptor", "Fecha", "Subtotal", "IVA", "Total", "Moneda", "Forma pago", "Metodo pago", "Tipo"],
            [UUID_XLSX, "NDI150203K21", "Proveedor Excel", RFC_C, "2026-11-22", "200.00", "32.00", "232.00", "MXN", "03", "PUE", "I"],
        ]
        with _tempfile.TemporaryDirectory() as td:
            ruta_xlsx = _muestras.crear_xlsx(_Path(td) / "facturas.xlsx", filas_xlsx)
            xlsx_bytes = ruta_xlsx.read_bytes()
        subir_bytes(token_c, "facturas_excel.xlsx", xlsx_bytes)
        proc_xlsx = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_xlsx is not None and proc_xlsx["estado"] == "terminado", "se importa un Excel suelto con folio en mayúsculas")
        auto_xlsx = ultima_auditoria(empresa_c, UUID_XLSX)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET procedencia = NULL, desglose_impuestos = false WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_XLSX))
        r_repro_xlsx = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_XLSX}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso de Excel suelto"})
        revisar(r_repro_xlsx.status_code == 202, "se encola el reproceso del Excel suelto")
        salida_xlsx = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_xlsx is not None and salida_xlsx["estado"] == "terminado", f"el Excel suelto se reprocesa sin confundirlo con XML ({salida_xlsx and salida_xlsx.get('error')})")
        with psycopg.connect(DSN, autocommit=True) as con:
            proc_xlsx = con.execute("SELECT procedencia FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_XLSX)).fetchone()[0]
        repro_xlsx = ultima_auditoria(empresa_c, UUID_XLSX)
        revisar(proc_xlsx == "excel", "un Excel suelto se recupera como excel y no como xml (M1b)")
        revisar(repro_xlsx["estado"] == auto_xlsx["estado"] and sorted(repro_xlsx["codigos"]) == sorted(auto_xlsx["codigos"]), "el Excel suelto conserva su estado y códigos, sin bloqueos falsos (M1b)")

        # c) Un CSV fallido (ERROR_BD) más reciente no gana al XML válido; contenido sustituido da 409.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET procedencia = NULL, desglose_impuestos = false WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
            importacion_fallida = con.execute(
                "INSERT INTO importaciones (tenant_id, origen, archivos, aceptados, observados, bloqueados, rechazados) "
                "VALUES (%s, 'prueba_error_bd', 1, 0, 0, 0, 1) RETURNING id", (empresa_c,)
            ).fetchone()[0]
            con.execute(
                "INSERT INTO importacion_archivos (tenant_id, importacion_id, nombre, sha256, estado, uuid_cfdi, motivo) "
                "VALUES (%s, %s, 'fallido.csv', %s, 'ERROR_BD', %s, 'error simulado de base')",
                (empresa_c, importacion_fallida, hashlib.sha256(csv_13).hexdigest(), UUID_13),
            )
            ruta_fallida = _almacen.guardar(empresa_c, str(importacion_fallida), "fallido.csv", csv_13)["ruta_relativa"]
            con.execute(
                "INSERT INTO trabajos (tenant_id, tipo, estado, parametros, sha256, resultado, creado_en) "
                "VALUES (%s, 'importacion', 'terminado', %s::jsonb, %s, %s::jsonb, now() + interval '1 hour')",
                (empresa_c, json.dumps({"ruta_relativa": ruta_fallida}), hashlib.sha256(csv_13).hexdigest(),
                 json.dumps({"importacion_id": str(importacion_fallida)})),
            )
        r_repro_err = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con CSV fallido más reciente"})
        revisar(r_repro_err.status_code == 202, "se encola el reproceso con un CSV fallido más reciente")
        salida_err = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_err is not None and salida_err["estado"] == "terminado", f"el reproceso ignora el CSV ERROR_BD y usa el XML válido ({salida_err and salida_err.get('error')})")
        with psycopg.connect(DSN, autocommit=True) as con:
            proc_err = con.execute("SELECT procedencia FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13)).fetchone()[0]
        repro_err = ultima_auditoria(empresa_c, UUID_13)
        revisar(proc_err == "xml" and sorted(repro_err["codigos"]) == sorted(auto_13["codigos"]), "un CSV ERROR_BD más reciente no gana al XML válido ni quita bloqueos (M1c)")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET procedencia = NULL, desglose_impuestos = false WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
            ruta_13_abs.write_bytes(xml_13_orig + b"<!-- sustituido -->")
        r_repro_sust = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con archivo sustituido"})
        revisar(r_repro_sust.status_code == 409, f"contenido sustituido sin huella original responde 409 sin adivinar ({r_repro_sust.status_code})")
        tras_sust = ultima_auditoria(empresa_c, UUID_13)
        revisar(tras_sust["id"] == repro_err["id"], "el rechazo por archivo sustituido no crea auditoría nueva")
        ruta_13_abs.write_bytes(xml_13_orig)

        print("Regla de Angel: todo LISTO con bloqueo posterior regresa a revisión (EXCEPCION)")
        # Factura automática LISTO; cancelación sobrevenida y reproceso -> EXCEPCION con causa y fecha.
        xml_auto_listo = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        UUID_AUTO = "a1a1a1a1-a1a1-a1a1-a1a1-a1a1a1a1a1a1"
        xml_auto_listo = xml_auto_listo.replace("11111111-1111-1111-1111-111111111111", UUID_AUTO).replace('Folio="1001"', 'Folio="8001"')
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
                "VALUES (%s, %s, 'OC-AUTO', 'NDI150203K21', 1160.00, true)", (empresa_c, UUID_AUTO),
            )
            con.execute(
                "INSERT INTO pagos (tenant_id, uuid_factura, monto, fecha, referencia) "
                "VALUES (%s, %s, 1160.00, '2026-11-20', 'PAGO-AUTO')", (empresa_c, UUID_AUTO),
            )
        subir_bytes(token_c, "auto_listo.xml", xml_auto_listo.encode("utf-8"))
        proc_auto = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_auto is not None and proc_auto["estado"] == "terminado", "se importa una factura con contexto de OC y pago")
        r_listo_auto = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_AUTO}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reprocesar con contexto para quedar LISTO"})
        revisar(r_listo_auto.status_code == 202, "se encola el reproceso que evalúa el contexto de OC y pago")
        proc_auto2 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(proc_auto2 is not None and proc_auto2["estado"] == "terminado", "el reproceso con contexto termina bien")
        auto_auto = ultima_auditoria(empresa_c, UUID_AUTO)
        revisar(auto_auto["estado"] == "LISTO", f"la factura queda LISTO en su auditoría automática ({auto_auto['estado']} {auto_auto['codigos']})")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_AUTO))
        r_band_auto = cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()
        fila_auto_exc = next((f for f in r_band_auto["facturas"] if f["uuid_cfdi"] == UUID_AUTO), {})
        revisar(fila_auto_exc.get("estado_auditoria") == "EXCEPCION" and (fila_auto_exc.get("regreso_revision") or {}).get("desde"), "una cancelación sobrevenida saca de LISTO a la factura automática y muestra desde cuándo")
        revisar(all(f["uuid_cfdi"] != UUID_AUTO for f in cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["facturas"]), "la factura automática con bloqueo posterior sale del filtro y conteo de LISTO")
        cliente.post(f"/api/v1/paneles/control/facturas/{UUID_AUTO}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso tras cancelación automática"})
        salida_auto = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_auto is not None and salida_auto["estado"] == "terminado", "se reprocesa la factura automática cancelada")
        repro_auto = ultima_auditoria(empresa_c, UUID_AUTO)
        revisar(repro_auto["estado"] == "EXCEPCION" and "VIG_ESTATUS" in repro_auto["codigos"], "la auditoría nueva de la factura cancelada queda EXCEPCION con VIG_ESTATUS")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_AUTO))
        cliente.post(f"/api/v1/paneles/control/facturas/{UUID_AUTO}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso tras volver a vigente sin revisión"})
        salida_auto2 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_auto2 is not None and salida_auto2["estado"] == "terminado", "se reprocesa la factura automática ya vigente")
        fila_auto = next((f for f in cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_AUTO), {})
        revisar(fila_auto.get("estado_auditoria") == "EXCEPCION" and (fila_auto.get("regreso_revision") or {}).get("origen") == "automatico", "aunque vuelva a vigente, sigue en revisión hasta que alguien la revise")
        r_rev_auto = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_AUTO}/ajustes", headers=cabecera(token_c), json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada por fiscalista tras cancelación"})
        revisar(r_rev_auto.status_code == 201, "un rol autorizado vuelve a marcar LISTO con motivo tras revisar")
        fila_auto_ok = next((f for f in cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_AUTO), {})
        revisar(fila_auto_ok.get("estado_auditoria") == "LISTO" and fila_auto_ok.get("fuente_estado") == "manual" and not fila_auto_ok.get("regreso_revision"), "tras revisarla, el LISTO con motivo se respeta y sale de revisión")
        cliente.post(f"/api/v1/paneles/control/facturas/{UUID_AUTO}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso sin bloqueos nuevos tras revisión"})
        salida_auto3 = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_auto3 is not None and salida_auto3["estado"] == "terminado", "se reprocesa sin bloqueos nuevos tras revisar")
        fila_auto_ok2 = next((f for f in cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_AUTO), {})
        revisar(fila_auto_ok2.get("estado_auditoria") == "LISTO", "reprocesar sin bloqueos nuevos mantiene LISTO tras la revisión")

        # LISTO manual con bloqueos previos: cancelación sobrevenida regresa a EXCEPCION conservando ajuste.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
        r_aj_manual = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes", headers=cabecera(token_c), json={"tipo": "resultado", "valor": "LISTO", "motivo": "LISTO manual antes de cancelación"})
        revisar(r_aj_manual.status_code == 201, "se crea LISTO manual con bloqueos previos para probar la regla ampliada")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
        r_band_manual = cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()
        fila_manual_exc = next((f for f in r_band_manual["facturas"] if f["uuid_cfdi"] == UUID_13), {})
        revisar(fila_manual_exc.get("estado_auditoria") == "EXCEPCION" and (fila_manual_exc.get("ajuste_manual") or {}).get("motivo") == "LISTO manual antes de cancelación", "con bloqueo posterior, el LISTO manual vuelve a EXCEPCION conservando el ajuste en el historial")
        revisar((fila_manual_exc.get("regreso_revision") or {}).get("origen") == "manual" and any(h.get("codigo") == "VIG_ESTATUS" for h in ((fila_manual_exc.get("regreso_revision") or {}).get("bloqueos_detalle") or [])), "el regreso manual indica el bloqueo que la regresó")
        r_rev_manual = cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/ajustes", headers=cabecera(token_c), json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada la cancelación y aceptada"})
        revisar(r_rev_manual.status_code == 201, "tras revisar el bloqueo, el fiscalista vuelve a marcar LISTO con motivo")
        det_rev = cliente.get(f"/api/v1/paneles/control/facturas/{UUID_13}", headers=cabecera(token_c)).json()
        revisar(det_rev["resultado_efectivo"]["estado"] == "LISTO" and det_rev["resultado_efectivo"]["fuente_estado"] == "manual", "el LISTO posterior a la revisión se respeta en el panel de control")
        historial_aj = cliente.get(f"/api/v1/paneles/control/ajustes?uuid_cfdi={UUID_13}", headers=cabecera(token_c)).json()["ajustes"]
        revisar(any(a["valor_nuevo"] == "LISTO" and a["motivo"] == "LISTO manual antes de cancelación" and a["estado"] != "vigente" for a in historial_aj), "el ajuste LISTO anterior queda en el historial como reemplazado, con motivo y autor")
        # Mismo bloqueo revisado no regresa; un bloqueo distinto sí.
        cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con el mismo bloqueo ya revisado"})
        salida_rev = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_rev is not None and salida_rev["estado"] == "terminado", "se reprocesa con el mismo bloqueo ya revisado")
        fila_rev = next((f for f in cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_13), {})
        revisar(fila_rev.get("estado_auditoria") == "LISTO", "el mismo bloqueo ya revisado no regresa otra vez a EXCEPCION")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'no encontrada' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))
        cliente.post(f"/api/v1/paneles/control/facturas/{UUID_13}/reprocesar", headers=cabecera(token_c), json={"desde_etapa": "recepcion", "motivo": "reproceso con bloqueo distinto"})
        salida_dist = worker.procesar_siguiente(tenant_id=empresa_c)
        revisar(salida_dist is not None and salida_dist["estado"] == "terminado", "se reprocesa con un bloqueo distinto")
        fila_dist = next((f for f in cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_13), {})
        revisar(fila_dist.get("estado_auditoria") == "EXCEPCION" and (fila_dist.get("regreso_revision") or {}).get("desde"), "un bloqueo distinto sí la regresa a revisión")
        # Deshacer tras volver a EXCEPCION: sin estado falso ni conteos descuadrados.
        ajuste_rev_id = (r_rev_manual.json().get("ajuste") or {}).get("id")
        r_desh_rev = cliente.post(f"/api/v1/paneles/control/ajustes/{ajuste_rev_id}/deshacer", headers=cabecera(token_c), json={"motivo": "deshacer tras regresar a revisión"})
        revisar(r_desh_rev.status_code == 200, "se deshace el LISTO tras volver a EXCEPCION")
        b_exc_desh = cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()
        b_listo_desh = cliente.get("/api/v1/facturas?estado=LISTO", headers=cabecera(token_c)).json()
        revisar(any(f["uuid_cfdi"] == UUID_13 and f["estado_auditoria"] == "EXCEPCION" for f in b_exc_desh["facturas"]) and all(f["uuid_cfdi"] != UUID_13 for f in b_listo_desh["facturas"]), "al deshacer después del regreso, no queda estado LISTO falso")
        an_desh = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token_c)).json()
        fig_desh = {f["clave"]: f["total"] for f in an_desh["figuras"]}
        revisar(fig_desh["aprobados"] == len(b_listo_desh["facturas"]) and fig_desh["bloqueos"] == len(b_exc_desh["facturas"]), "tras deshacer, el análisis cuadra con la bandeja: aprobados y bloqueos")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_13))

        # Mes cerrado: el bloqueo sobrevenido señala revisión sin tocar la foto del cierre.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM flujo_regresos_revision WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)", (empresa_c, empresa_c, UUID_AUTO))
        cerrar_periodo(empresa_c, 2026, 11)
        with psycopg.connect(DSN) as con:
            foto_cierre = con.execute("SELECT foto, hash FROM cierres_contables WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11 ORDER BY version DESC LIMIT 1", (empresa_c,)).fetchone()
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_AUTO))
        fila_cierre = next((f for f in cliente.get("/api/v1/facturas?estado=EXCEPCION", headers=cabecera(token_c)).json()["facturas"] if f["uuid_cfdi"] == UUID_AUTO), {})
        revisar(fila_cierre.get("estado_auditoria") == "EXCEPCION" and (fila_cierre.get("regreso_revision") or {}).get("desde"), "en mes cerrado el bloqueo sobrevenido también queda señalado para revisión")
        with psycopg.connect(DSN) as con:
            foto_despues = con.execute("SELECT foto, hash FROM cierres_contables WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11 ORDER BY version DESC LIMIT 1", (empresa_c,)).fetchone()
        revisar(foto_despues[0] == foto_cierre[0] and foto_despues[1] == foto_cierre[1], "la cifra y huella del cierre no cambian solas al señalar la factura para revisión")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (empresa_c, UUID_AUTO))
        abrir_periodo(empresa_c, 2026, 11)

        print("Latido del worker no escribible por rol_app (B13)")
        try:
            with psycopg.connect(DSN) as con:
                con.execute("SET ROLE rol_app")
                con.execute("UPDATE flujo_worker_latido SET latido = now() WHERE servicio = 'auditoria'")
            revisar(False, "rol_app no puede falsificar el latido del worker desde SQL")
        except psycopg.errors.InsufficientPrivilege:
            revisar(True, "rol_app no puede falsificar el latido del worker desde SQL")
    finally:
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de paneles pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
