"""Aplica las migraciones pendientes, en orden y una sola vez.

    $env:DATABASE_URL="postgresql://usuario:clave@host:puerto/base"
    python db/aplicar.py
"""

from __future__ import annotations

import os
import pathlib
import sys

import psycopg

MIGRACIONES = pathlib.Path(__file__).parent / "migraciones"
TABLA_CONTROL = """
CREATE TABLE IF NOT EXISTS migraciones_aplicadas (
    nombre      text PRIMARY KEY,
    aplicada_en timestamptz NOT NULL DEFAULT now()
)
"""


def main() -> None:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        sys.exit("Falta DATABASE_URL en el entorno.")

    with psycopg.connect(dsn, autocommit=True) as conexion:
        # Varias réplicas (API y worker) pueden arrancar a la vez: solo una migra.
        conexion.execute("SELECT pg_advisory_lock(742026)")
        try:
            conexion.execute(TABLA_CONTROL)
            aplicadas = {fila[0] for fila in conexion.execute("SELECT nombre FROM migraciones_aplicadas")}

            pendientes = [f for f in sorted(MIGRACIONES.glob("*.sql")) if f.name not in aplicadas]
            if not pendientes:
                print("Nada pendiente.")
                return

            for archivo in pendientes:
                sql = archivo.read_text(encoding="utf-8")
                with conexion.transaction():
                    conexion.execute(sql)
                    conexion.execute("INSERT INTO migraciones_aplicadas (nombre) VALUES (%s)", (archivo.name,))
                print(f"aplicada  {archivo.name}")

            print(f"{len(pendientes)} migración(es) aplicadas.")
        finally:
            conexion.execute("SELECT pg_advisory_unlock(742026)")


if __name__ == "__main__":
    main()
