"""Rendimiento de bandeja y análisis con 6000 facturas y 6000 consultas SAT (N1).

    python engine/pruebas_paneles_rendimiento.py

La consulta debe usar factura_id y el índice (tenant_id, factura_id,
consultado_en DESC, id DESC), no lower(uuid_cfdi) por factura.
"""

from __future__ import annotations

import os
import pathlib
import sys
import time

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

        # O-6: siete lecturas seguidas de bandeja y Análisis, con estadísticas
        # al día y resultado guardado; todas deben quedar por debajo de 1 s.
        cliente.get("/api/v1/facturas?limite=100", headers=cabecera(token))
        cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token))
        tiempos_bandeja: list[float] = []
        tiempos_analisis: list[float] = []
        for _ in range(7):
            inicio = time.perf_counter()
            r_band = cliente.get("/api/v1/facturas?limite=100", headers=cabecera(token))
            tiempos_bandeja.append(time.perf_counter() - inicio)
            if r_band.status_code != 200 or r_band.json().get("total") != 6000:
                revisar(False, f"bandeja respondió {r_band.status_code} con {r_band.json().get('total') if r_band.status_code == 200 else 'error'}")
                break
            inicio = time.perf_counter()
            r_an = cliente.get("/api/v1/paneles/analisis?anio=2026&mes=11", headers=cabecera(token))
            tiempos_analisis.append(time.perf_counter() - inicio)
            if r_an.status_code != 200 or r_an.json().get("volumen") != 6000:
                revisar(False, f"análisis respondió {r_an.status_code} con {r_an.json().get('volumen') if r_an.status_code == 200 else 'error'}")
                break
        revisar(
            len(tiempos_bandeja) == 7 and all(t < 1.0 for t in tiempos_bandeja),
            f"O-6: bandeja con 6000 facturas en siete lecturas seguidas, todas en menos de 1 s (máximo {max(tiempos_bandeja, default=0):.3f} s)",
        )
        revisar(
            len(tiempos_analisis) == 7 and all(t < 1.0 for t in tiempos_analisis),
            f"O-6: análisis con 6000 facturas en siete lecturas seguidas, todas en menos de 1 s (máximo {max(tiempos_analisis, default=0):.3f} s)",
        )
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
