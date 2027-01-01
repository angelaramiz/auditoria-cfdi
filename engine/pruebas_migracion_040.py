"""Pruebas de la migración 040 y de su convivencia con 039.

Necesita PostgreSQL local y permiso para crear bases temporales. Crea bases
``auditoria_mig040_*``, ejecuta ``db/aplicar.py`` sobre copias del árbol de
migraciones y las elimina al terminar.

    python engine/pruebas_migracion_040.py

Cubre:
- base nueva con todas las migraciones y segunda corrida sin cambios;
- base en 038 con datos (una fila vieja de puente_contabilidad y un tenant);
- 040 antes que 039 y 039 antes que 040 (cuando la 039 está en el árbol);
- columnas nullable sin DEFAULT, RLS forzado y permisos de la tabla de periodos.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import uuid

sys.stdout.reconfigure(encoding="utf-8")

try:
    import psycopg
except ImportError:
    print('Falta psycopg. Instala con: pip install "psycopg[binary]"')
    raise SystemExit(2)

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACIONES = RAIZ / "db" / "migraciones"
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _dsn_base() -> str | None:
    if os.environ.get("AUDITORIA_DSN_AUDITORIA"):
        return os.environ["AUDITORIA_DSN_AUDITORIA"]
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


def _admin_dsn(dsn: str) -> str:
    return dsn.rsplit("/", 1)[0] + "/postgres"


def _dsn_db(admin_dsn: str, nombre: str) -> str:
    return admin_dsn.rsplit("/", 1)[0] + "/" + nombre


def _numero(nombre: str) -> int:
    try:
        return int(nombre.split("_", 1)[0])
    except ValueError:
        return 9999


def _aplicar(dsn: str, migraciones: list[pathlib.Path], *, filtro=None) -> str:
    """Ejecuta db/aplicar.py con una copia temporal de las migraciones elegidas."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_mig040_"))
    try:
        (tmp / "db" / "migraciones").mkdir(parents=True)
        shutil.copy2(RAIZ / "db" / "aplicar.py", tmp / "db" / "aplicar.py")
        for archivo in migraciones:
            if filtro is None or filtro(archivo):
                shutil.copy2(archivo, tmp / "db" / "migraciones" / archivo.name)
        resultado = subprocess.run(
            [sys.executable, str(tmp / "db" / "aplicar.py")],
            env={**os.environ, "DATABASE_URL": dsn},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if resultado.returncode != 0:
            raise RuntimeError(resultado.stderr or resultado.stdout)
        return resultado.stdout
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _columnas(dsn: str, tabla: str) -> dict[str, tuple[str, str | None]]:
    with psycopg.connect(dsn) as con:
        filas = con.execute(
            """
            SELECT column_name, is_nullable, column_default
              FROM information_schema.columns
             WHERE table_schema = 'public' AND table_name = %s
            """,
            (tabla,),
        ).fetchall()
    return {nombre: (nullable, default) for nombre, nullable, default in filas}


def main() -> int:
    dsn_base = _dsn_base()
    if not dsn_base:
        print("Falta DATABASE_URL o AUDITORIA_DSN_AUDITORIA (o .env con POSTGRES_PASSWORD).")
        return 2
    admin = _admin_dsn(dsn_base)
    migraciones = sorted(MIGRACIONES.glob("*.sql"))
    tiene_039 = any(a.name.startswith("039_") for a in migraciones)
    sufijo = uuid.uuid4().hex[:8]
    creadas: list[str] = []

    def crear_db(etiqueta: str) -> str:
        nombre = f"auditoria_mig040_{etiqueta}_{sufijo}"
        with psycopg.connect(admin, autocommit=True) as con:
            con.execute(f'CREATE DATABASE "{nombre}"')
        creadas.append(nombre)
        return _dsn_db(admin, nombre)

    def borrar_dbs() -> None:
        with contextlib.suppress(Exception):
            with psycopg.connect(admin, autocommit=True) as con:
                for nombre in creadas:
                    con.execute(f'DROP DATABASE IF EXISTS "{nombre}" WITH (FORCE)')

    try:
        print("Base nueva y segunda corrida")
        dsn_nueva = crear_db("nueva")
        salida = _aplicar(dsn_nueva, migraciones)
        revisar("040_puente_contabilidad_marca.sql" in salida, "la base nueva aplica la 040")
        with psycopg.connect(dsn_nueva) as con:
            total_mig = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
            periodo_existe = con.execute("SELECT to_regclass('public.puente_contabilidad_periodos')").fetchone()[0] is not None
            rls = con.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'public.puente_contabilidad_periodos'::regclass"
            ).fetchone()
            permisos = [
                con.execute("SELECT has_table_privilege('rol_app', 'puente_contabilidad_periodos', %s)", (permiso,)).fetchone()[0]
                for permiso in ("SELECT", "INSERT", "UPDATE", "DELETE")
            ]
        columnas_fila = _columnas(dsn_nueva, "puente_contabilidad")
        columnas_periodo = _columnas(dsn_nueva, "puente_contabilidad_periodos")
        revisar(total_mig == len(migraciones), f"la base nueva registra las {len(migraciones)} migraciones del árbol")
        revisar(periodo_existe and rls == (True, True) and all(permisos), "la tabla de periodos existe con RLS forzado y permisos para rol_app")
        revisar(
            columnas_fila.get("paquete_completo") == ("YES", None)
            and columnas_fila.get("paquete_pendientes") == ("YES", None)
            and columnas_periodo.get("paquete_completo") == ("YES", None)
            and columnas_periodo.get("paquete_pendientes") == ("YES", None),
            "las columnas de marca son nullable y no tienen DEFAULT",
        )
        salida2 = _aplicar(dsn_nueva, migraciones)
        with psycopg.connect(dsn_nueva) as con:
            total_mig2 = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
        revisar("Nada pendiente." in salida2 and total_mig2 == total_mig, "la segunda corrida sobre la base nueva no aplica ni cambia nada")

        print("Base en 038 con datos y luego 040")
        dsn_038 = crear_db("desde038")
        hasta_038 = _aplicar(dsn_038, migraciones, filtro=lambda a: _numero(a.name) <= 38)
        revisar("040_" not in hasta_038, "la base de prueba se queda en 038 antes de la 040")
        tenant_id = uuid.uuid4()
        factura_uuid = "77777777-7777-7777-7777-777777770038"
        with psycopg.connect(dsn_038) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            con.execute(
                "INSERT INTO tenants (id, nombre, rfc) VALUES (%s, 'Empresa 038', 'EMP390101AB1')",
                (str(tenant_id),),
            )
            con.execute(
                """
                INSERT INTO puente_contabilidad
                    (tenant_id, factura_uuid, periodo_anio, periodo_mes, base_centavos,
                     lineas, cuentas, sin_clasificar, origen)
                VALUES (%s, %s, 2026, 11, 12345, 1, '{}', 0, 'contabilidad')
                """,
                (str(tenant_id), factura_uuid),
            )
            con.commit()
        salida_040 = _aplicar(dsn_038, migraciones)
        revisar("040_puente_contabilidad_marca.sql" in salida_040, "sobre una base 038 con datos se aplica la 040")
        with psycopg.connect(dsn_038) as con:
            fila = con.execute(
                """
                SELECT tenant_id, base_centavos, paquete_completo, paquete_pendientes
                  FROM puente_contabilidad WHERE factura_uuid = %s
                """,
                (factura_uuid,),
            ).fetchone()
            periodos = con.execute("SELECT count(*) FROM puente_contabilidad_periodos").fetchone()[0]
            total_despues = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
        revisar(fila is not None and str(fila[0]) == str(tenant_id) and fila[1] == 12345 and fila[2] is None and fila[3] is None, "los datos de 038 sobreviven y la fila vieja de puente_contabilidad queda con marca NULL")
        revisar(periodos == 0 and total_despues == len(migraciones), "la 040 no rellena la tabla de periodos ni duplica el registro de migraciones")
        salida_038_2 = _aplicar(dsn_038, migraciones)
        revisar("Nada pendiente." in salida_038_2, "la segunda corrida sobre la base con datos no aplica nada")

        if tiene_039:
            nombre_039 = next(a.name for a in migraciones if a.name.startswith("039_"))
            nombre_040 = next(a.name for a in migraciones if a.name.startswith("040_"))
            sql_040 = (MIGRACIONES / nombre_040).read_text(encoding="utf-8")
            base_38 = len([a for a in migraciones if _numero(a.name) <= 38])

            print("040 antes que 039")
            dsn_040_antes = crear_db("040antes039")
            _aplicar(dsn_040_antes, migraciones, filtro=lambda a: _numero(a.name) <= 38)
            with psycopg.connect(dsn_040_antes, autocommit=True) as con:
                con.execute(sql_040)
                con.execute("INSERT INTO migraciones_aplicadas (nombre) VALUES (%s)", (nombre_040,))
                pendientes = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
            salida_040_antes = _aplicar(dsn_040_antes, migraciones)
            revisar(nombre_039 in salida_040_antes and nombre_040 not in salida_040_antes and pendientes == base_38 + 1, "con la 040 ya aplicada, la siguiente corrida aplica solo la 039")
            with psycopg.connect(dsn_040_antes) as con:
                total = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
            revisar(total == len(migraciones), "después de 040 y luego 039 quedan todas las migraciones registradas")

            print("039 antes que 040")
            dsn_039_antes = crear_db("039antes040")
            _aplicar(dsn_039_antes, migraciones, filtro=lambda a: not a.name.startswith("040_"))
            salida_039_antes = _aplicar(dsn_039_antes, migraciones)
            revisar(nombre_040 in salida_039_antes and nombre_039 not in salida_039_antes, "con la 039 ya aplicada, la siguiente corrida aplica solo la 040")
            with psycopg.connect(dsn_039_antes) as con:
                total = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
            revisar(total == len(migraciones), "después de 039 y luego 040 quedan todas las migraciones registradas")
        else:
            print("  (omitido) este árbol no trae la 039; en la combinación con 0bfb7b0 se prueban ambos órdenes")
    finally:
        borrar_dbs()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Migración 040 verificada")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
