"""Comprueba FORCE RLS en secretos_boveda y bitacora con un dueño no superusuario.

    python engine/pruebas_rls_boveda_bitacora.py

Restaura el dueño original de las tablas al terminar. También verifica que
sat.encolar_programadas lee la e.firma de la bóveda con rol_app y el tenant
fijado, por lo que las descargas programadas siguen funcionando en modo sat.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []
ROL_PRUEBA = "prueba_dueno_rls"
RFC_A = "RLS260220AA1"
RFC_B = "RLS260220BB2"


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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de RLS.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402

import sat  # noqa: E402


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


def limpiar_rol_y_empresas(con) -> None:
    """Deja las tablas con su dueño original y elimina el rol temporal."""
    for tabla in ("secretos_boveda", "bitacora"):
        dueno = con.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = %s", (tabla,)
        ).fetchone()
        if dueno and dueno[0] == ROL_PRUEBA:
            con.execute(f"ALTER TABLE {tabla} OWNER TO CURRENT_USER")
    existe = con.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROL_PRUEBA,)).fetchone()
    if existe:
        con.execute(f"DROP OWNED BY {ROL_PRUEBA}")
        con.execute(f"DROP ROLE {ROL_PRUEBA}")
    con.execute("DELETE FROM tenants WHERE rfc = ANY(%s)", ([RFC_A, RFC_B],))


def main() -> int:
    aplicar_migraciones()
    with psycopg.connect(DSN, autocommit=True) as con:
        limpiar_rol_y_empresas(con)

    with psycopg.connect(DSN, autocommit=True) as con:
        for tabla in ("secretos_boveda", "bitacora"):
            firme = con.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s", (tabla,)
            ).fetchone()
            revisar(bool(firme and firme[0] and firme[1]), f"{tabla} tiene RLS y FORCE ROW LEVEL SECURITY activos")

        duenos = {
            fila[0]: fila[1]
            for fila in con.execute(
                "SELECT relname, pg_get_userbyid(relowner) FROM pg_class "
                "WHERE relname IN ('secretos_boveda', 'bitacora')"
            ).fetchall()
        }
        id_a = con.execute(
            "INSERT INTO tenants (nombre, rfc) VALUES (%s, %s) RETURNING id",
            ("Prueba RLS Bóveda A", RFC_A),
        ).fetchone()[0]
        id_b = con.execute(
            "INSERT INTO tenants (nombre, rfc) VALUES (%s, %s) RETURNING id",
            ("Prueba RLS Bóveda B", RFC_B),
        ).fetchone()[0]
        bitacora_id = con.execute(
            "INSERT INTO bitacora (tenant_id, evento, detalle) VALUES (%s, %s, '{}'::jsonb) RETURNING id",
            (str(id_a), "prueba_rls"),
        ).fetchone()[0]
        con.execute(
            """
            INSERT INTO secretos_boveda (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado)
            VALUES (%s, 'fiel', 'fiel de prueba', %s, 0, 'sobre-de-prueba')
            """,
            (str(id_a), "0" * 64),
        )
        for tenant in (id_a, id_b):
            con.execute(
                """
                INSERT INTO sat_programacion (tenant_id, activa, dia_mes, hora)
                VALUES (%s, true, 1, '00:00')
                ON CONFLICT (tenant_id) DO UPDATE SET activa = true, dia_mes = 1, hora = '00:00'
                """,
                (str(tenant),),
            )

    try:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(f"CREATE ROLE {ROL_PRUEBA} NOLOGIN NOSUPERUSER NOBYPASSRLS")
            con.execute(f"GRANT USAGE, CREATE ON SCHEMA public TO {ROL_PRUEBA}")
            con.execute(f"ALTER TABLE secretos_boveda OWNER TO {ROL_PRUEBA}")
            con.execute(f"ALTER TABLE bitacora OWNER TO {ROL_PRUEBA}")

        print("Dueño no superusuario sujeto a RLS")
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(f"SET ROLE {ROL_PRUEBA}")
            actual = con.execute(
                "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            revisar(
                actual is not None and actual[0] == ROL_PRUEBA and not actual[1] and not actual[2],
                "la prueba corre como dueño no superusuario y sin BYPASSRLS",
            )
            sin_tenant = (
                con.execute("SELECT count(*) FROM bitacora").fetchone()[0],
                con.execute("SELECT count(*) FROM secretos_boveda").fetchone()[0],
            )
            revisar(
                sin_tenant == (0, 0),
                "el dueño sin app.tenant_id no ve filas de otra empresa en bitacora ni en secretos_boveda",
            )
            con.execute("UPDATE bitacora SET evento = 'alterado' WHERE id = %s", (bitacora_id,))
            revisar(
                con.execute("SELECT evento FROM bitacora WHERE id = %s", (bitacora_id,)).fetchone() is None,
                "el dueño sin app.tenant_id tampoco puede leer ni modificar la bitácora ajena",
            )
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(id_a),))
            con_tenant = (
                con.execute("SELECT count(*) FROM bitacora").fetchone()[0],
                con.execute("SELECT count(*) FROM secretos_boveda").fetchone()[0],
            )
            revisar(con_tenant == (1, 1), "con app.tenant_id fijado el dueño ve solo los datos de su empresa")
            con.execute("RESET ROLE")
            con.execute("SELECT set_config('app.tenant_id', '', false)")

        print("Descargas programadas en modo sat tras restaurar FORCE")
        entorno_previo = os.environ.get("AUDITORIA_PAC_MODO")
        try:
            os.environ["AUDITORIA_PAC_MODO"] = "sat"
            creadas = sat.encolar_programadas(dsn=DSN, ahora=datetime(2027, 6, 1, 12, 0, tzinfo=timezone.utc))
        finally:
            if entorno_previo is None:
                os.environ.pop("AUDITORIA_PAC_MODO", None)
            else:
                os.environ["AUDITORIA_PAC_MODO"] = entorno_previo
        with psycopg.connect(DSN, autocommit=True) as con:
            de_a = con.execute(
                "SELECT tipo, anio, mes FROM sat_solicitudes WHERE tenant_id = %s AND origen = 'programada' ORDER BY tipo",
                (str(id_a),),
            ).fetchall()
            de_b = con.execute(
                "SELECT count(*) FROM sat_solicitudes WHERE tenant_id = %s", (str(id_b),)
            ).fetchone()[0]
        revisar(
            creadas >= 2
            and {(f[0], f[1], f[2]) for f in de_a} == {("emitidas", 2027, 5), ("recibidas", 2027, 5)},
            "la empresa con e.firma en la bóveda recibe sus descargas programadas del mes anterior",
        )
        revisar(de_b == 0, "la empresa sin e.firma no recibe descargas programadas")
    finally:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("SELECT set_config('app.tenant_id', '', false)")
            for tabla, dueno in duenos.items() if "duenos" in locals() else []:
                con.execute(f'ALTER TABLE {tabla} OWNER TO "{dueno}"')
            limpiar_rol_y_empresas(con)

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("RLS forzado en bóveda y bitácora verificado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
