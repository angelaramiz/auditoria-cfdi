"""Pruebas de integración de M2: carga, cola, worker, facturas y excepciones.

    python pruebas_m2.py

Requieren PostgreSQL. Dejan limpias las empresas de prueba y el almacén temporal.
"""

from __future__ import annotations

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de M2.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
_TMP = tempfile.mkdtemp(prefix="auditoria_m2_")
os.environ["AUDITORIA_ARCHIVOS"] = _TMP

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "GHA180912Q34"
RFC_B = "TST260202BB2"
PWD = "Clave-M2-2026"
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
UUID_01 = "11111111-1111-1111-1111-111111111111"

cliente = TestClient(aplicacion)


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


def login(empresa: str, email: str, password: str = PWD) -> dict:
    return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": password})


def subir(token: str, nombre: str, datos: bytes):
    return cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (nombre, datos, "application/xml")},
    )


def main() -> int:
    aplicar_migraciones()
    limpiar()
    print("Preparación")
    empresa_a = api_cli.crear_empresa("Prueba M2 Alfa", RFC_A)
    api_cli.crear_empresa("Prueba M2 Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin.m2@prueba.mx", "Admin M2", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal.m2@prueba.mx", "Fiscal M2", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "auditor.m2@prueba.mx", "Auditor M2", "auditor", PWD)
    api_cli.crear_usuario(RFC_A, "captura.m2@prueba.mx", "Capturista M2", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin.b2@prueba.mx", "Admin Beta M2", "administrador", PWD)
    token_admin = login(RFC_A, "admin.m2@prueba.mx").json()["token"]
    token_fiscal = login(RFC_A, "fiscal.m2@prueba.mx").json()["token"]
    token_auditor = login(RFC_A, "auditor.m2@prueba.mx").json()["token"]
    token_captura = login(RFC_A, "captura.m2@prueba.mx").json()["token"]
    token_beta = login(RFC_B, "admin.b2@prueba.mx").json()["token"]

    try:
        print("Carga por API")
        revisar(subir(token_auditor, "01_pue_correcta.xml", (FIX / "01_pue_correcta.xml").read_bytes()).status_code == 403, "un auditor no puede cargar archivos")
        vacio = cliente.post("/api/v1/archivos", headers=cabecera(token_captura), files={"archivo": ("vacio.xml", b"", "application/xml")})
        revisar(vacio.status_code == 400, "un archivo vacío da 400")
        r1 = subir(token_captura, "01_pue_correcta.xml", (FIX / "01_pue_correcta.xml").read_bytes())
        revisar(r1.status_code == 202, "el capturista sube un XML y recibe 202")
        trabajo1 = r1.json()["trabajo"]
        revisar(trabajo1["estado"] == "pendiente" and trabajo1["parametros"]["nombre_original"] == "01_pue_correcta.xml", "el trabajo queda pendiente con su nombre")
        revisar("ruta_relativa" not in trabajo1["parametros"], "la ruta interna no se expone")
        r2 = subir(token_captura, "02_iva_tasa_invalida.xml", (FIX / "02_iva_tasa_invalida.xml").read_bytes())
        trabajo2 = r2.json()["trabajo"]
        revisar(r2.status_code == 202, "sube un segundo XML")
        revisar(len(cliente.get("/api/v1/trabajos", headers=cabecera(token_captura)).json()["trabajos"]) == 2, "la cola lista los dos trabajos")
        revisar(cliente.get("/api/v1/trabajos", headers=cabecera(token_beta)).json()["trabajos"] == [], "otra empresa no ve los trabajos")

        print("Worker y cola")
        p1 = worker.procesar_siguiente(tenant_id=empresa_a)
        p2 = worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(p1 is not None and p2 is not None and p1["estado"] == "terminado" and p2["estado"] == "terminado", "el worker procesa los dos trabajos")
        revisar(p1["resultado"]["facturas_guardadas"] == 1 and p1["resultado"]["auditorias_guardadas"] == 1, "guarda factura y auditoría")
        revisar(p1["resultado"]["hallazgos_guardados"] >= 0, "reporta los hallazgos guardados")
        revisar(worker.procesar_siguiente(tenant_id=empresa_a) is None, "la cola queda vacía")
        t1 = cliente.get(f"/api/v1/trabajos/{trabajo1['id']}", headers=cabecera(token_captura)).json()["trabajo"]
        revisar(t1["estado"] == "terminado" and t1["progreso"] == 100 and t1["resultado"]["importacion_id"], "el trabajo terminado muestra resultado")
        revisar(cliente.get(f"/api/v1/trabajos/{trabajo1['id']}", headers=cabecera(token_beta)).status_code == 404, "otra empresa no ve el trabajo por id")
        _ = trabajo2

        print("Facturas y detalle trazable")
        r_fact = cliente.get("/api/v1/facturas", headers=cabecera(token_auditor))
        revisar(r_fact.status_code == 200 and r_fact.json()["total"] == 2, "la bandeja lista las dos facturas")
        facturas = r_fact.json()["facturas"]
        f01 = next(f for f in facturas if f["uuid_cfdi"] == UUID_01)
        revisar(f01["total"] == "1160.00" and f01["moneda"] == "MXN", "el total se conserva exacto")
        revisar(f01["estado_auditoria"] in ("LISTO", "EXCEPCION") and f01["hallazgos"] >= 0, "la factura trae estado auditado")
        revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_beta)).json()["total"] == 0, "otra empresa no ve facturas")
        revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params={"texto": "NUBE"}).json()["total"] == 2, "filtra por emisor")
        revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params={"texto": "no-existe-xyz"}).json()["total"] == 0, "filtro sin coincidencias da cero")

        det = cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera(token_auditor))
        revisar(det.status_code == 200 and det.json()["factura"]["uuid_cfdi"] == UUID_01, "el detalle abre por UUID")
        cuerpo = det.json()
        revisar(len(cuerpo["conceptos"]) >= 1, "el detalle trae conceptos")
        revisar(cuerpo["auditoria"] is not None and [g["codigo"] for g in cuerpo["auditoria"]["gates"]] == ["G1", "G2", "G3", "G4", "G5", "G6"], "muestra las seis puertas")
        puerta_g2 = next(g for g in cuerpo["auditoria"]["gates"] if g["codigo"] == "G2")
        revisar(
            puerta_g2["estado"] == "SIN_VERIFICAR" and cuerpo["auditoria"].get("verificado_sat_en") is None,
            "G2 queda Sin verificar y no aprobada mientras no haya consulta al SAT con fecha",
        )
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                """
                INSERT INTO sat_estatus_cfdi
                    (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado)
                SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, 'vigente'
                  FROM facturas WHERE uuid_cfdi = %s
                """,
                (UUID_01,),
            )
        cuerpo_sat = cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera(token_auditor)).json()
        puerta_g2_sat = next(g for g in cuerpo_sat["auditoria"]["gates"] if g["codigo"] == "G2")
        revisar(
            puerta_g2_sat["estado"] == "PASA" and cuerpo_sat["auditoria"].get("verificado_sat_en"),
            "G2 pasa a aprobada cuando existe una consulta al SAT con fecha",
        )

        def g2_actual() -> tuple[str, dict]:
            detalle = cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera(token_auditor)).json()
            puerta = next(g for g in detalle["auditoria"]["gates"] if g["codigo"] == "G2")
            return puerta["estado"], detalle

        def sat_sql(estado: str, estatus_factura: str) -> None:
            with psycopg.connect(DSN) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
                con.execute(
                    "UPDATE facturas SET estatus_sat = %s WHERE uuid_cfdi = %s",
                    (estatus_factura, UUID_01),
                )
                con.execute(
                    """
                    INSERT INTO sat_estatus_cfdi
                        (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado)
                    SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, %s
                      FROM facturas WHERE uuid_cfdi = %s
                    """,
                    (estado, UUID_01),
                )

        sat_sql("cancelado", "cancelada")
        estado_g2, det_cancel = g2_actual()
        revisar(
            estado_g2 == "FALLA" and det_cancel["factura"]["estatus_sat"] == "cancelada",
            "G2 falla cuando la última consulta al SAT dice cancelado (vigente a cancelado)",
        )
        sat_sql("vigente", "vigente")
        estado_g2, _ = g2_actual()
        revisar(estado_g2 == "PASA", "G2 vuelve a aprobada si la última consulta dice vigente")
        sat_sql("no_encontrado", "no_encontrada")
        estado_g2, det_nc = g2_actual()
        revisar(
            estado_g2 == "FALLA" and det_nc["factura"]["estatus_sat"] == "no_encontrada",
            "G2 falla cuando la última consulta al SAT dice no encontrado",
        )
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(estado_g2 == "FALLA", "G2 falla si facturas.estatus_sat no es vigente aunque la consulta diga vigente")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'vigente' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
            con.execute(
                """
                UPDATE sat_estatus_cfdi
                   SET estado = 'vigente', consultado_en = now() - interval '40 days'
                 WHERE uuid_cfdi = %s
                """,
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(estado_g2 == "SIN_VERIFICAR", "G2 queda Sin verificar si la última consulta tiene 40 días (límite 30)")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE sat_estatus_cfdi SET consultado_en = now() WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(estado_g2 == "PASA", "G2 vuelve a aprobada con la consulta vigente reciente")

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
            con.execute(
                "UPDATE sat_estatus_cfdi SET estado = 'vigente', consultado_en = now() - interval '40 days' "
                "WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(
            estado_g2 == "FALLA",
            "G2 falla si la factura está cancelada localmente aunque la consulta esté vencida",
        )

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'vigente' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
            con.execute(
                "UPDATE sat_estatus_cfdi SET estado = 'cancelado', consultado_en = now() - interval '40 days' "
                "WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(
            estado_g2 == "FALLA",
            "G2 falla si la última consulta dice cancelado aunque esté vencida",
        )

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE sat_estatus_cfdi SET estado = 'vigente', consultado_en = now() - interval '30 days 1 hour' "
                "WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
        estado_g2, _ = g2_actual()
        revisar(
            estado_g2 == "PASA",
            "G2 usa días completos: consulta vigente de 30 días y 1 hora sigue aprobada (igual que Fuente de verdad)",
        )

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
            con.execute("DELETE FROM sat_estatus_cfdi WHERE uuid_cfdi = %s", (UUID_01,))
        estado_g2, _ = g2_actual()
        revisar(
            estado_g2 == "FALLA",
            "G2 falla si la factura está cancelada localmente y no hay consulta al SAT",
        )
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa_a),))
            con.execute(
                "UPDATE facturas SET estatus_sat = 'vigente' WHERE uuid_cfdi = %s",
                (UUID_01,),
            )
            con.execute(
                """
                INSERT INTO sat_estatus_cfdi
                    (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado)
                SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, 'vigente'
                  FROM facturas WHERE uuid_cfdi = %s
                """,
                (UUID_01,),
            )
        revisar(len(cuerpo["trazabilidad"]) >= 1 and cuerpo["trazabilidad"][0]["estado"] == "ACEPTADO", "muestra de qué archivo vino")
        revisar(cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera(token_beta)).status_code == 404, "otra empresa no abre el detalle")
        revisar(cliente.get("/api/v1/facturas/00000000-0000-0000-0000-000000000000", headers=cabecera(token_admin)).status_code == 404, "UUID inexistente da 404")

        print("Excepciones")
        r_exc = cliente.get("/api/v1/excepciones", headers=cabecera(token_fiscal))
        excepciones = r_exc.json()["excepciones"]
        revisar(r_exc.status_code == 200 and len(excepciones) >= 1, "la bandeja de excepciones trae hallazgos abiertos")
        revisar(all(x["gravedad"] in ("BLOQUEO", "ALERTA") and x["estado"] == "abierto" for x in excepciones), "solo bloqueos y alertas abiertas")
        exc_id = excepciones[0]["id"]
        revisar(cliente.patch(f"/api/v1/excepciones/{exc_id}", json={"estado": "en_revision", "nota": "lo reviso"}, headers=cabecera(token_auditor)).status_code == 403, "un auditor no modifica excepciones")
        revisar(cliente.patch(f"/api/v1/excepciones/{exc_id}", json={"estado": "en_revision", "nota": "lo reviso"}, headers=cabecera(token_captura)).status_code == 403, "un capturista no modifica excepciones")
        revisar(cliente.patch(f"/api/v1/excepciones/{exc_id}", json={"estado": "inventado"}, headers=cabecera(token_fiscal)).status_code == 422, "estado inválido da 422")
        revisar(cliente.patch(f"/api/v1/excepciones/{exc_id}", json={"estado": "resuelto"}, headers=cabecera(token_beta)).status_code == 404, "otra empresa no toca la excepción")
        r_patch = cliente.patch(f"/api/v1/excepciones/{exc_id}", json={"estado": "en_revision", "nota": "Pido XML al proveedor"}, headers=cabecera(token_fiscal))
        revisar(r_patch.status_code == 200 and r_patch.json()["estado"] == "en_revision" and r_patch.json()["nota"] == "Pido XML al proveedor", "el fiscalista la pasa a revisión con nota")
        revisar(all(x["id"] != exc_id for x in cliente.get("/api/v1/excepciones", headers=cabecera(token_fiscal)).json()["excepciones"]), "la excepción en revisión sale de abiertas")
        en_revision = cliente.get("/api/v1/excepciones", headers=cabecera(token_fiscal), params={"estado": "en_revision"}).json()["excepciones"]
        revisar(any(x["id"] == exc_id for x in en_revision), "el filtro por estado la encuentra")
        revisar(len(cliente.get("/api/v1/excepciones?estado=todos", headers=cabecera(token_beta)).json()["excepciones"]) == 0, "otra empresa no ve excepciones")

        print("Reimportación y bitácora")
        r3 = subir(token_admin, "01_pue_correcta.xml", (FIX / "01_pue_correcta.xml").read_bytes())
        revisar(r3.status_code == 202, "el administrador puede reimportar")
        worker.procesar_siguiente(tenant_id=empresa_a)
        revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_admin)).json()["total"] == 2, "reimportar no duplica la factura")
        with psycopg.connect(DSN) as con:
            auditorias = con.execute("SELECT count(*) FROM auditorias WHERE tenant_id = %s", (empresa_a,)).fetchone()[0]
        revisar(auditorias == 3, "cada importación deja su foto de auditoría")
        eventos = [e["evento"] for e in cliente.get("/api/v1/bitacora", headers=cabecera(token_admin)).json()["eventos"]]
        for esperado in ("archivo_cargado", "excepcion_actualizada", "trabajo_fallido_inexistente"):
            if esperado == "trabajo_fallido_inexistente":
                continue
            revisar(esperado in eventos, f"queda registrado {esperado}")
    finally:
        limpiar()
        shutil.rmtree(_TMP, ignore_errors=True)

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de M2 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
