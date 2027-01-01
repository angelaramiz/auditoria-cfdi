"""Pruebas de la migración 059: REVOKE de las tablas internas a rol_app y PUBLIC.

Crea bases temporales ``auditoria_mig059_*``, ejecuta ``db/aplicar.py`` sobre
copias del árbol de migraciones y las elimina al terminar.

    python engine/pruebas_migracion_059.py

Cubre:
- base nueva con todas las migraciones: 059 aplicada y registrada;
- ``has_table_privilege`` falso para rol_app (SELECT/INSERT/UPDATE/DELETE/
  TRUNCATE/REFERENCES/TRIGGER) en ``cuarentena_canal`` y
  ``migraciones_aplicadas``, y sin privilegios directos para PUBLIC;
- ``EXECUTE`` intacto para rol_app en ``listar_cuarentena`` y
  ``registrar_cuarentena``, y ambas funciones se ejecutan como rol_app;
- segunda corrida de ``db/aplicar.py`` sin cambios e idempotencia del SQL de
  059 al ejecutarlo de nuevo directamente;
- tablas recreadas después de las migraciones (los privilegios por omisión de
  004_rol_app.sql vuelven a dar acceso directo a rol_app): tras aplicar 059
  quedan revocados otra vez.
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

PERMISOS_TABLA = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
TABLAS_INTERNAS = ("cuarentena_canal", "migraciones_aplicadas")
FUNCIONES = ("listar_cuarentena", "registrar_cuarentena")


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


def _aplicar(dsn: str, migraciones: list[pathlib.Path], *, filtro=None) -> str:
    """Ejecuta db/aplicar.py con una copia temporal de las migraciones elegidas."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_mig059_"))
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


def _privilegios_rol_app(dsn: str, tabla: str) -> dict[str, bool]:
    with psycopg.connect(dsn) as con:
        return {
            permiso: con.execute(
                "SELECT has_table_privilege('rol_app', %s, %s)",
                (f"public.{tabla}", permiso),
            ).fetchone()[0]
            for permiso in PERMISOS_TABLA
        }


def _privilegios_public(dsn: str, tabla: str) -> set[str]:
    with psycopg.connect(dsn) as con:
        filas = con.execute(
            """
            SELECT a.privilege_type
              FROM pg_class c,
                   LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
             WHERE c.oid = ('public.' || %s)::regclass
               AND a.grantee = 0
            """,
            (tabla,),
        ).fetchall()
    return {fila[0] for fila in filas}


def _funcion_ejecutable(dsn: str, nombre: str) -> bool:
    with psycopg.connect(dsn) as con:
        fila = con.execute(
            """
            SELECT has_function_privilege('rol_app', p.oid, 'EXECUTE')
              FROM pg_proc p
              JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.proname = %s
            """,
            (nombre,),
        ).fetchone()
    return bool(fila and fila[0])


def _funciones_como_rol_app(dsn: str) -> bool:
    """Ejecuta registrar_cuarentena y listar_cuarentena como rol_app (y revierte)."""
    tenant = str(uuid.uuid4())
    try:
        with psycopg.connect(dsn) as con:
            con.execute("SET LOCAL ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            con.execute(
                "INSERT INTO tenants (id, nombre, rfc) VALUES (%s, 'Empresa 059', 'EMP590101AB1')",
                (tenant,),
            )
            creado = con.execute(
                """
                SELECT registrar_cuarentena(%s, 'p059', 'motivo_prueba_059', 'a.xml', %s, 12, 'prueba')
                """,
                (tenant, "a" * 64),
            ).fetchone()[0]
            filas = con.execute("SELECT id::text FROM listar_cuarentena(%s)", (tenant,)).fetchall()
            con.rollback()
        return creado is not None and any(str(fila[0]) == str(creado) for fila in filas)
    except Exception as error:  # noqa: BLE001 - la prueba debe reportar el fallo, no abortar
        print(f"    (error al ejecutar como rol_app: {type(error).__name__}: {str(error)[:200]})")
        return False


def _revisar_revocadas(dsn: str, etiqueta: str) -> None:
    for tabla in TABLAS_INTERNAS:
        permisos = _privilegios_rol_app(dsn, tabla)
        revisar(
            not any(permisos.values()),
            f"{etiqueta}: rol_app sin privilegios directos en {tabla} ({permisos})",
        )
        publicos = _privilegios_public(dsn, tabla)
        revisar(not publicos, f"{etiqueta}: PUBLIC sin privilegios directos en {tabla} ({sorted(publicos)})")
    for funcion in FUNCIONES:
        revisar(_funcion_ejecutable(dsn, funcion), f"{etiqueta}: rol_app conserva EXECUTE en {funcion}")
    revisar(_funciones_como_rol_app(dsn), f"{etiqueta}: registrar_cuarentena y listar_cuarentena funcionan como rol_app")


def main() -> int:
    dsn_base = _dsn_base()
    if not dsn_base:
        print("Falta DATABASE_URL o AUDITORIA_DSN_AUDITORIA (o .env con POSTGRES_PASSWORD).")
        return 2
    admin = _admin_dsn(dsn_base)
    migraciones = sorted(MIGRACIONES.glob("*.sql"))
    nombre_059 = next((a.name for a in migraciones if a.name.startswith("059_")), None)
    resto = [a for a in migraciones if not a.name.startswith("059_")]
    sufijo = uuid.uuid4().hex[:8]
    creadas: list[str] = []

    def crear_db(etiqueta: str) -> str:
        nombre = f"auditoria_mig059_{etiqueta}_{sufijo}"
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
        print("Migración 059 en el árbol")
        revisar(nombre_059 is not None, "existe una migración 059_*.sql en db/migraciones")

        print("Base nueva con todas las migraciones")
        dsn_nueva = crear_db("nueva")
        salida = _aplicar(dsn_nueva, migraciones)
        if nombre_059:
            revisar(nombre_059 in salida, f"la base nueva aplica {nombre_059}")
        with psycopg.connect(dsn_nueva) as con:
            registrada = bool(
                nombre_059
                and con.execute(
                    "SELECT count(*) FROM migraciones_aplicadas WHERE nombre = %s", (nombre_059,)
                ).fetchone()[0]
            )
            total_mig = con.execute("SELECT count(*) FROM migraciones_aplicadas").fetchone()[0]
        revisar(registrada, "la migración 059 queda registrada en migraciones_aplicadas")
        revisar(total_mig == len(migraciones), f"la base nueva registra las {len(migraciones)} migraciones del árbol")
        _revisar_revocadas(dsn_nueva, "base nueva")

        # Los privilegios por omisión de 004 siguen activos para tablas nuevas:
        # por eso hace falta el REVOKE explícito de las tablas internas.
        with psycopg.connect(dsn_nueva) as con:
            con.execute("CREATE TABLE public.prueba_default_059 (id integer)")
            con.commit()
            privilegio_nueva = con.execute(
                "SELECT has_table_privilege('rol_app', 'public.prueba_default_059', 'SELECT')"
            ).fetchone()[0]
            con.execute("DROP TABLE public.prueba_default_059")
            con.commit()
        revisar(privilegio_nueva, "los privilegios por omisión de 004 siguen dando SELECT a rol_app en tablas nuevas")

        print("Segunda corrida de aplicar.py e idempotencia del SQL de 059")
        salida2 = _aplicar(dsn_nueva, migraciones)
        revisar("Nada pendiente." in salida2, "la segunda corrida sobre la base nueva no aplica nada")
        if nombre_059:
            sql_059 = (MIGRACIONES / nombre_059).read_text(encoding="utf-8")
            try:
                with psycopg.connect(dsn_nueva) as con:
                    con.execute(sql_059)
                    con.execute(sql_059)
                    con.commit()
                repetible = True
            except Exception as error:  # noqa: BLE001
                repetible = False
                print(f"    (error al reejecutar 059: {type(error).__name__}: {str(error)[:200]})")
            revisar(repetible, "el SQL de 059 se puede ejecutar de nuevo sin error (idempotente)")
            _revisar_revocadas(dsn_nueva, "tras reejecutar 059")

        print("Producción con REVOKE manual ya aplicado: 059 es no-op")
        dsn_prod = crear_db("produccion")
        _aplicar(dsn_prod, resto)
        with psycopg.connect(dsn_prod) as con:
            con.execute("REVOKE ALL ON TABLE public.cuarentena_canal FROM rol_app")
            con.execute("REVOKE ALL ON TABLE public.cuarentena_canal FROM PUBLIC")
            con.execute("REVOKE ALL ON TABLE public.migraciones_aplicadas FROM rol_app")
            con.execute("REVOKE ALL ON TABLE public.migraciones_aplicadas FROM PUBLIC")
            con.commit()
        _revisar_revocadas(dsn_prod, "estado producción con REVOKE manual")
        if nombre_059:
            salida_prod = _aplicar(dsn_prod, migraciones)
            aplicadas_prod = [
                linea.removeprefix("aplicada  ").strip()
                for linea in salida_prod.splitlines()
                if linea.startswith("aplicada  ")
            ]
            revisar(
                aplicadas_prod == [nombre_059],
                f"con el REVOKE manual ya aplicado, aplicar.py registra solo la 059 sin error ({aplicadas_prod})",
            )
            _revisar_revocadas(dsn_prod, "producción tras aplicar 059")
            salida_prod2 = _aplicar(dsn_prod, migraciones)
            revisar("Nada pendiente." in salida_prod2, "después de la 059 en producción la corrida siguiente es no-op")
            sql_059 = (MIGRACIONES / nombre_059).read_text(encoding="utf-8")
            try:
                with psycopg.connect(dsn_prod) as con:
                    con.execute(sql_059)
                    con.commit()
                noop = True
            except Exception as error:  # noqa: BLE001
                noop = False
                print(f"    (error al reejecutar 059 en producción: {type(error).__name__}: {str(error)[:200]})")
            revisar(noop, "reejecutar 059 sobre tablas ya revocadas no falla (no-op)")
            _revisar_revocadas(dsn_prod, "producción tras reejecutar 059")

        print("PUBLIC con SELECT antes de 059 (O-51)")
        dsn_public = crear_db("public")
        _aplicar(dsn_public, resto)
        with psycopg.connect(dsn_public) as con:
            con.execute("GRANT SELECT ON TABLE public.cuarentena_canal TO PUBLIC")
            con.execute("GRANT SELECT ON TABLE public.migraciones_aplicadas TO PUBLIC")
            con.commit()
        publicos_antes = {tabla: _privilegios_public(dsn_public, tabla) for tabla in TABLAS_INTERNAS}
        revisar(
            all("SELECT" in permisos for permisos in publicos_antes.values()),
            f"antes de 059 PUBLIC tiene SELECT en ambas tablas ({publicos_antes})",
        )
        if nombre_059:
            salida_public = _aplicar(dsn_public, migraciones)
            aplicadas_public = [
                linea.removeprefix("aplicada  ").strip()
                for linea in salida_public.splitlines()
                if linea.startswith("aplicada  ")
            ]
            revisar(
                aplicadas_public == [nombre_059],
                f"la 059 revoca el SELECT de PUBLIC al aplicarse ({aplicadas_public})",
            )
            _revisar_revocadas(dsn_public, "PUBLIC con SELECT antes de 059")

        print("Tablas internas recreadas después de las migraciones")
        dsn_recrea = crear_db("recrea")
        _aplicar(dsn_recrea, resto, filtro=lambda a: not a.name.startswith("059_"))
        with psycopg.connect(dsn_recrea) as con:
            aplicadas = [fila[0] for fila in con.execute("SELECT nombre FROM migraciones_aplicadas").fetchall()]
            con.execute("DROP TABLE public.cuarentena_canal")
            con.execute(
                """
                CREATE TABLE public.cuarentena_canal (
                    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                    tenant_id      uuid REFERENCES tenants(id) ON DELETE CASCADE,
                    prefijo        text,
                    motivo         text NOT NULL,
                    nombre_archivo text,
                    sha256         char(64),
                    bytes          integer,
                    origen         text,
                    recibido_en    timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            con.execute("CREATE INDEX cuarentena_tenant_fecha_idx ON cuarentena_canal (tenant_id, recibido_en DESC)")
            con.execute("DROP TABLE public.migraciones_aplicadas")
            con.execute(
                """
                CREATE TABLE public.migraciones_aplicadas (
                    nombre      text PRIMARY KEY,
                    aplicada_en timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            for nombre in aplicadas:
                con.execute("INSERT INTO migraciones_aplicadas (nombre) VALUES (%s)", (nombre,))
            con.commit()
        antes = {
            tabla: _privilegios_rol_app(dsn_recrea, tabla)["SELECT"]
            and _privilegios_rol_app(dsn_recrea, tabla)["INSERT"]
            for tabla in TABLAS_INTERNAS
        }
        revisar(
            all(antes.values()),
            f"al recrear las tablas, los privilegios por omisión vuelven a dar acceso directo a rol_app ({antes})",
        )
        if nombre_059:
            salida_recrea = _aplicar(dsn_recrea, migraciones)
            aplicadas_recrea = [
                linea.removeprefix("aplicada  ").strip()
                for linea in salida_recrea.splitlines()
                if linea.startswith("aplicada  ")
            ]
            revisar(
                aplicadas_recrea == [nombre_059],
                f"sobre las tablas recreadas la siguiente corrida aplica solo la 059 ({aplicadas_recrea})",
            )
        _revisar_revocadas(dsn_recrea, "tras recrear y aplicar 059")
        salida_recrea2 = _aplicar(dsn_recrea, migraciones)
        revisar("Nada pendiente." in salida_recrea2, "después de 059 la corrida siguiente no aplica nada")
    finally:
        borrar_dbs()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Todas las pruebas de la migración 059 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
