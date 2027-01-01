"""Rendimiento de bandeja y análisis con 6000 facturas y 6000 consultas SAT (N1).

    python engine/pruebas_paneles_rendimiento.py

La consulta debe usar factura_id y el índice (tenant_id, factura_id,
consultado_en DESC, id DESC), no lower(uuid_cfdi) por factura.

Lo que se exige no depende de qué más esté haciendo el equipo: cuántas consultas
hace la API, cuántas filas recorre PostgreSQL para responderlas y cuánto
procesador usa comparado con un trabajo fijo medido en el mismo momento. El
tiempo de reloj se informa, pero no decide.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sys
import time
from decimal import Decimal
from statistics import median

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para la prueba de rendimiento.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
from api import aplicacion  # noqa: E402

RFC = "REN260220PP9"
PWD = "Clave-Rendimiento-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# Con 6000 facturas: lo normal es menos de la mitad de cada tope. Sin el índice,
# o con una consulta por factura, se pasa por mucho.
MAX_ESFUERZO = 12.0  # veces el trabajo de referencia
MAX_CONSULTAS = 40
MAX_FILAS = 300_000


def referencia() -> float:
    """Procesador que cuesta ahora mismo un trabajo fijo parecido al de la API."""
    inicio = time.process_time()
    filas = [{"uuid": f"{i:012d}", "total": Decimal(i) / 7, "fecha": str(i % 365)} for i in range(40_000)]
    filas.sort(key=lambda f: (f["fecha"], f["uuid"]))
    json.dumps([{**f, "total": str(f["total"])} for f in filas])
    return time.process_time() - inicio


@contextlib.contextmanager
def capturar():
    """Anota las lecturas que hace la API, con sus parámetros y si iban con JIT."""
    original, vistas = psycopg.Connection.execute, []

    def espia(con, consulta, parametros=None, **extra):
        if isinstance(consulta, str) and consulta.lstrip().upper().startswith(("SELECT", "WITH")):
            jit = original(con, "SELECT current_setting('jit') AS jit").fetchone()
            vistas.append((consulta, parametros, jit["jit"] if isinstance(jit, dict) else jit[0]))
        return original(con, consulta, parametros, **extra)

    psycopg.Connection.execute = espia
    try:
        yield vistas
    finally:
        psycopg.Connection.execute = original


def _filas(nodo: dict) -> int:
    """Filas que tocó un plan: las que entregó y las que leyó para descartar."""
    propias = sum(nodo.get(c) or 0 for c in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Join Filter"))
    return int(propias * (nodo.get("Actual Loops") or 0)) + sum(_filas(hijo) for hijo in nodo.get("Plans", []))


def filas_recorridas(tenant: str, vistas: list) -> int:
    """Repite las lecturas como la API (rol_app, empresa fijada, sin JIT) y suma su trabajo."""
    total = 0
    with psycopg.connect(DSN) as con:
        con.execute("SET jit = off")
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
        for consulta, parametros, _ in vistas:
            if "set_config" in consulta or "pg_advisory" in consulta:
                continue
            plan = con.execute("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + consulta, parametros).fetchone()[0]
            plan = json.loads(plan) if isinstance(plan, str) else plan
            total += _filas(plan[0]["Plan"])
        con.rollback()
    return total


def main() -> int:
    import subprocess

    subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        check=True,
        capture_output=True,
    )
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))
    tenant = str(api_cli.crear_empresa("Paneles Rendimiento", RFC))
    api_cli.crear_usuario(RFC, "admin.rendimiento@prueba.mx", "Admin Rend", "administrador", PWD)
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": RFC, "email": "admin.rendimiento@prueba.mx", "password": PWD})
    assert respuesta.status_code == 201, respuesta.text
    token = respuesta.json()["token"]

    try:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                """
                INSERT INTO facturas (
                    tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
                    nombre_receptor, fecha, moneda, tipo_cambio, metodo_pago, forma_pago,
                    subtotal, descuento, total, iva_trasladado, estatus_sat, xml_hash,
                    uso_cfdi, exportacion, regimen_emisor, regimen_receptor,
                    desglose_impuestos, procedencia
                )
                SELECT %s,
                       ('b1000000-0000-4000-8000-' || lpad(i::text, 12, '0'))::uuid,
                       'I', 'NDI150203K21', 'Proveedor Rendimiento', %s, 'Cliente Rendimiento',
                       DATE '2026-11-15', 'MXN', 1, 'PUE', '03',
                       100.00, 0.00, 116.00, 16.00, 'vigente', md5(i::text),
                       'G03', '01', '601', '601', true, 'xml'
                  FROM generate_series(1, 6000) AS i
                """,
                (tenant, RFC),
            )
            con.execute(
                """
                INSERT INTO sat_estatus_cfdi (
                    tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor,
                    total, estado, estado_anterior, codigo, mensaje, consultado_en
                )
                SELECT f.tenant_id, f.id, f.uuid_cfdi, f.rfc_emisor, f.rfc_receptor,
                       f.total, 'vigente', 'vigente', 'SAT-OK', 'vigente',
                       TIMESTAMPTZ '2026-11-30 12:00:00+00' - (g.i || ' seconds')::interval
                  FROM facturas f
                  CROSS JOIN LATERAL (SELECT 1::int AS i) g
                 WHERE f.tenant_id = %s
                """,
                (tenant,),
            )
            con.execute("ANALYZE facturas")
            con.execute("ANALYZE sat_estatus_cfdi")
            total_f = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (tenant,)).fetchone()[0]
            total_s = con.execute("SELECT count(*) FROM sat_estatus_cfdi WHERE tenant_id = %s", (tenant,)).fetchone()[0]
        revisar(total_f == 6000 and total_s == 6000, f"se preparan 6000 facturas y 6000 consultas SAT ({total_f}/{total_s})")

        # O-6: siete lecturas seguidas de bandeja y de Análisis.
        for nombre, ruta, campo in (
            ("bandeja", "/api/v1/facturas?limite=100", "total"),
            ("análisis", "/api/v1/paneles/analisis?anio=2026&mes=11", "volumen"),
        ):
            cliente.get(ruta, headers=cabecera(token))
            reloj: list[float] = []
            esfuerzo: list[float] = []
            respondidas = 0
            for _ in range(7):
                antes = referencia()
                inicio, cpu = time.perf_counter(), time.process_time()
                r = cliente.get(ruta, headers=cabecera(token))
                usado = time.process_time() - cpu
                reloj.append(time.perf_counter() - inicio)
                esfuerzo.append(usado * 2 / (antes + referencia()))
                respondidas += r.status_code == 200 and r.json().get(campo) == 6000
            with capturar() as vistas:
                cliente.get(ruta, headers=cabecera(token))
            filas = filas_recorridas(tenant, vistas)
            revisar(respondidas == 7, f"O-6: {nombre} responde bien siete veces seguidas con 6000 facturas ({respondidas}/7)")
            revisar(median(esfuerzo) < MAX_ESFUERZO,
                    f"O-6: {nombre} usa poco procesador ({median(esfuerzo):.1f} veces la referencia, tope {MAX_ESFUERZO:.0f})")
            revisar(0 < len(vistas) <= MAX_CONSULTAS, f"O-6: {nombre} no consulta factura por factura ({len(vistas)} lecturas)")
            revisar(0 < filas <= MAX_FILAS, f"O-6: {nombre} recorre pocas filas en la base ({filas:,} de {MAX_FILAS:,})")
            revisar({v[2] for v in vistas} == {"off"}, f"O-6: {nombre} lee sin que PostgreSQL compile al vuelo (JIT)")
            print(f"        informativo: {nombre} tardó de {min(reloj):.3f} a {max(reloj):.3f} s de reloj")
    finally:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nRendimiento de paneles verificado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
