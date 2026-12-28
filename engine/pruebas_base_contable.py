"""Pruebas H7-F1.5 Base contable: catálogo ampliado, terceros, configuración y bitácora.

Corre contra PostgreSQL local desechable con datos inventados. Cubre:
- migraciones 051–053 aplicadas y reaplicables sin perder datos;
- tipos de balance, naturaleza, jerarquía, agrupación y código agrupador SAT;
- resultados actuales sin cambio al agregar cuentas de balance;
- configuración por empresa con fecha de arranque, cuenta de tránsito, motivo,
  roles y bitácora; inmutabilidad de la fecha tras una apertura o póliza;
- terceros con RFC normalizado, marcas, genéricos, duplicados e aislamiento;
- bitácora append-only, permisos e integridad de la cadena;
- concurrencia de edición/alta de cuentas, cruce de padres, cuenta de tránsito
  y reglas contra marcas de agrupación.

    python engine/pruebas_base_contable.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import uuid
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []

RFC_A = "BAS260101AA1"
RFC_B = "BAS260101BB2"
PWD = "Clave-Base-2026"
UUID_FACTURA = "f1000000-0000-4000-8000-000000000001"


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


def ejecutar_par_simultaneo(dsn: str, tenant_id: str, usuario_id: str, operacion_a, operacion_b) -> dict[str, str]:
    """Corre dos operaciones en conexiones distintas tras una barrera común.

    Devuelve ``{"a": "ok"|"NombreDelError", "b": ...}`` para que las pruebas
    de concurrencia detecten errores crudos de PostgreSQL (deadlocks, checks
    sin traducir) además de comprobar el estado final.
    """
    import threading

    import psycopg
    from psycopg.rows import dict_row

    barrera = threading.Barrier(2)
    resultados: dict[str, str] = {}

    def correr(clave: str, operacion) -> None:
        con = None
        try:
            con = psycopg.connect(dsn, row_factory=dict_row)
            con.execute("SET ROLE rol_app")
            con.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.rol', 'fiscalista', true), "
                "set_config('app.usuario_id', %s, true)",
                (tenant_id, usuario_id),
            )
            barrera.wait(timeout=10)
            operacion(con)
            con.commit()
            resultados[clave] = "ok"
        except Exception as error:  # noqa: BLE001 - la prueba necesita el tipo de error
            if con is not None:
                try:
                    con.rollback()
                except Exception:  # noqa: BLE001
                    pass
            resultados[clave] = type(error).__name__
        finally:
            if con is not None:
                con.close()

    hilos = [
        threading.Thread(target=correr, args=("a", operacion_a), daemon=True),
        threading.Thread(target=correr, args=("b", operacion_b), daemon=True),
    ]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(timeout=30)
    for clave, hilo in zip(("a", "b"), hilos):
        if hilo.is_alive():
            resultados[clave] = "timeout"
    return resultados


def probar_migracion_dueno_sin_bypass(dsn: str) -> None:
    """A-1: 051–053 aplican con un dueño sin BYPASSRLS y cuentas previas.

    Requiere que el usuario de la prueba tenga CREATEROLE y CREATEDB (o sea
    superusuario) para crear el rol y la base temporales.
    """
    import uuid as _uuid
    from urllib.parse import urlsplit, urlunsplit

    import psycopg
    from psycopg import sql

    partes = urlsplit(dsn)
    admin_dsn = urlunsplit((partes.scheme, partes.netloc, "/postgres", "", ""))
    with psycopg.connect(admin_dsn) as _control:
        privilegios = _control.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    if not privilegios or not (privilegios[0] or (privilegios[1] and privilegios[2])):
        raise RuntimeError(
            "La prueba A-1 necesita un usuario con CREATEROLE y CREATEDB (o superusuario) para crear "
            "el rol dueño temporal sin BYPASSRLS y su base; con un usuario limitado se omite con este aviso."
        )
    sufijo = _uuid.uuid4().hex[:8]
    rol = f"h7dueno_{sufijo}"
    clave = f"Clave-{sufijo}"
    base = f"h7mig_{sufijo}"
    netloc = f"{rol}:{clave}@{partes.hostname}:{partes.port or 5432}"
    owner_dsn = urlunsplit((partes.scheme, netloc, "/" + base, "", ""))
    migraciones = sorted((RAIZ / "db" / "migraciones").glob("*.sql"))
    previas = [m for m in migraciones if m.name < "051_"]
    nuevas = [m for m in migraciones if m.name >= "051_"]
    admin = None
    owner = None
    try:
        admin = psycopg.connect(admin_dsn, autocommit=True)
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD {}").format(
                sql.Identifier(rol), sql.Literal(clave)
            )
        )
        admin.execute(sql.SQL("GRANT rol_app TO {} WITH ADMIN OPTION").format(sql.Identifier(rol)))
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(base), sql.Identifier(rol)))
        owner = psycopg.connect(owner_dsn)
        with owner.transaction():
            owner.execute(
                "CREATE TABLE IF NOT EXISTS migraciones_aplicadas ("
                "nombre text PRIMARY KEY, aplicada_en timestamptz NOT NULL DEFAULT now())"
            )
            for archivo in previas:
                owner.execute(archivo.read_text(encoding="utf-8"))
                owner.execute("INSERT INTO migraciones_aplicadas (nombre) VALUES (%s)", (archivo.name,))
        t1, t2 = str(_uuid.uuid4()), str(_uuid.uuid4())
        with owner.transaction():
            owner.execute("INSERT INTO tenants (id, nombre, rfc) VALUES (%s, 'Dueño 1', 'DUO010101AB1')", (t1,))
            owner.execute("INSERT INTO tenants (id, nombre, rfc) VALUES (%s, 'Dueño 2', 'DUO010101AB2')", (t2,))
        with owner.transaction():
            owner.execute("SELECT set_config('app.tenant_id', %s, true)", (t1,))
            owner.execute(
                "INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo) VALUES "
                "(%s, '601-001', 'Gasto de prueba', 'gasto'), (%s, '501-001', 'Costo de prueba', 'costo')",
                (t1, t1),
            )
            owner.execute("SELECT set_config('app.tenant_id', %s, true)", (t2,))
            owner.execute(
                "INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo) VALUES (%s, '401-001', 'Ingreso de prueba', 'ingreso')",
                (t2,),
            )
        for archivo in nuevas:
            try:
                with owner.transaction():
                    owner.execute(archivo.read_text(encoding="utf-8"))
                    owner.execute("INSERT INTO migraciones_aplicadas (nombre) VALUES (%s)", (archivo.name,))
            except Exception as error:  # noqa: BLE001
                revisar(False, f"A-1: {archivo.name} aplica con dueño sin BYPASSRLS y cuentas previas ({type(error).__name__}: {error})")
                return
        filas = []
        with owner.transaction():
            for tenant in (t1, t2):
                owner.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                filas.extend(owner.execute("SELECT codigo, tipo, naturaleza, nivel FROM cuentas_contables ORDER BY codigo").fetchall())
        with owner.transaction():
            rls = owner.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'cuentas_contables'"
            ).fetchone()
            roles = owner.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
        revisar(
            roles == (False, False) and len(filas) == 3
            and {f[0]: (f[2], f[3]) for f in filas} == {
                "601-001": ("deudora", 1), "501-001": ("deudora", 1), "401-001": ("acreedora", 1)
            }
            and rls == (True, True),
            "A-1: 051–053 aplican con dueño sin BYPASSRLS y cuentas previas; naturaleza/nivel y RLS forzado quedan correctos",
        )
        sql_051 = next(m for m in nuevas if m.name.startswith("051_")).read_text(encoding="utf-8")
        try:
            owner.execute(sql_051)
            owner.rollback()
            revisar(True, "A-1: la 051 corregida se puede reaplicar en transacción y revertir con el mismo dueño")
        except Exception as error:  # noqa: BLE001
            owner.rollback()
            revisar(False, f"A-1: reaplicar la 051 corregida con el mismo dueño ({type(error).__name__}: {error})")
    finally:
        if owner is not None:
            owner.close()
        if admin is not None:
            try:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(base)))
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(rol)))
            finally:
                admin.close()


def main() -> int:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de base contable.")
        return 2
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_SERVICIO"] = "contabilidad"

    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    from api import aplicacion

    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))

    limpiar()
    try:
        tenant_a = api_cli.crear_empresa("Base Contable A", RFC_A)
        tenant_b = api_cli.crear_empresa("Base Contable B", RFC_B)
        api_cli.crear_usuario(RFC_A, "admin@base.mx", "Admin Base", "administrador", PWD)
        api_cli.crear_usuario(RFC_A, "fiscal@base.mx", "Fiscal Base", "fiscalista", PWD)
        api_cli.crear_usuario(RFC_A, "auditor@base.mx", "Auditor Base", "auditor", PWD)
        api_cli.crear_usuario(RFC_A, "captura@base.mx", "Captura Base", "capturista", PWD)
        api_cli.crear_usuario(RFC_B, "admin@otra.mx", "Admin Otra", "administrador", PWD)

        def login(empresa: str, email: str) -> str:
            respuesta = cliente.post(
                "/api/v1/sesiones",
                json={"empresa": empresa, "email": email, "password": PWD},
            )
            if respuesta.status_code not in (200, 201):
                raise RuntimeError(f"No se pudo iniciar sesión {email}: {respuesta.status_code} {respuesta.text[:400]}")
            return respuesta.json()["token"]

        tok_admin = login(RFC_A, "admin@base.mx")
        tok_fiscal = login(RFC_A, "fiscal@base.mx")
        tok_auditor = login(RFC_A, "auditor@base.mx")
        tok_captura = login(RFC_A, "captura@base.mx")
        tok_b = login(RFC_B, "admin@otra.mx")

        def cab(token: str) -> dict:
            return {"Authorization": f"Bearer {token}"}

        def json_ok(respuesta, esperado: int = 200):
            if respuesta.status_code != esperado:
                raise RuntimeError(f"Se esperaba {esperado} y llegó {respuesta.status_code}: {respuesta.text[:800]}")
            return respuesta.json()

        def get_json(ruta: str, token: str, params=None):
            return cliente.get(ruta, params=params, headers=cab(token))

        def post_json(ruta: str, token: str, cuerpo=None):
            if cuerpo is None:
                return cliente.post(ruta, headers=cab(token))
            return cliente.post(ruta, json=cuerpo, headers=cab(token))

        def put_json(ruta: str, token: str, cuerpo):
            return cliente.put(ruta, json=cuerpo, headers=cab(token))

        with psycopg.connect(dsn) as con:
            usuarios = {
                fila[0]: str(fila[1])
                for fila in con.execute(
                    "SELECT email, id FROM usuarios WHERE tenant_id = %s", (str(tenant_a),)
                ).fetchall()
            }

        print("Esquema, RLS y catálogo ampliado")
        with psycopg.connect(dsn) as con:
            for tabla in ("cuentas_contables", "configuracion_contable", "contabilidad_terceros", "bitacora"):
                fila = con.execute(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                    (tabla,),
                ).fetchone()
                revisar(bool(fila and fila[0] and fila[1]), f"{tabla} tiene RLS y FORCE ROW LEVEL SECURITY")
            columnas = {
                fila[0] for fila in con.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = 'cuentas_contables'"
                ).fetchall()
            }
            revisar(
                {"naturaleza", "padre_id", "nivel", "codigo_agrupador_sat", "es_agrupacion"} <= columnas,
                "cuentas_contables tiene naturaleza, padre_id, nivel, codigo_agrupador_sat y es_agrupacion",
            )
            revisar(
                con.execute("SELECT to_regclass('public.periodos_contables')").fetchone()[0] is None
                and con.execute("SELECT to_regclass('public.cierres_contables_estado')").fetchone()[0] is not None,
                "el estado del mes sigue en cierres_contables_estado; no existe periodos_contables",
            )
            privilegios = con.execute(
                "SELECT has_table_privilege('rol_app','bitacora','UPDATE'), "
                "has_table_privilege('rol_app','bitacora','DELETE'), "
                "has_table_privilege('rol_app','bitacora','INSERT'), "
                "has_table_privilege('rol_app','bitacora','SELECT')"
            ).fetchone()
            revisar(privilegios == (False, False, True, True), "rol_app solo puede leer y agregar en bitacora")

        inicial = json_ok(get_json("/api/v1/contabilidad/cuentas", tok_auditor))
        revisar(not inicial["cuentas"], "el catálogo arranca vacío en la empresa nueva")
        iniciales = json_ok(post_json("/api/v1/contabilidad/cuentas/iniciales", tok_admin))
        cuentas = {c["codigo"]: c for c in iniciales["cuentas"]}
        revisar(len(iniciales["creadas"]) == 12 and cuentas["601-001"]["naturaleza"] == "deudora" and cuentas["401-001"]["naturaleza"] == "acreedora", "el catálogo inicial conserva 12 cuentas con naturaleza por tipo")
        revisar(cuentas["601-001"]["nivel"] == 1 and cuentas["601-001"]["es_agrupacion"] is False and cuentas["601-001"]["codigo_agrupador_sat"] is None, "las cuentas existentes nacen en nivel 1, sin agrupación ni código SAT asignado")

        # Una factura y una regla para comparar cifras antes y después de las cuentas de balance.
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                """
                INSERT INTO facturas
                    (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, fecha,
                     moneda, metodo_pago, forma_pago, subtotal, descuento, total, iva_trasladado)
                VALUES (%s, %s, 'I', 'PRV010101AB1', 'Proveedor Base SA', %s, %s,
                        'MXN', 'PUE', '03', 1000.00, 0.00, 1160.00, 160.00)
                """,
                (str(tenant_a), UUID_FACTURA, RFC_A, date(2026, 11, 10)),
            )
            factura_id = con.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(tenant_a), UUID_FACTURA),
            ).fetchone()[0]
            con.execute(
                """
                INSERT INTO conceptos
                    (tenant_id, factura_id, clave_prod_serv, descripcion, cantidad,
                     valor_unitario, descuento, tasa_iva, importe)
                VALUES (%s, %s, '81111500', 'Servicios de prueba', 1, 1000.00, 0.00, 0.1600, 1000.00)
                """,
                (str(tenant_a), str(factura_id)),
            )
        regla = json_ok(
            post_json(
                "/api/v1/contabilidad/reglas", tok_admin,
                {"ambito": "recibida", "tipo": "clave_prod_serv", "patron": "81111500",
                 "cuenta_id": cuentas["601-001"]["id"], "prioridad": 100},
            ),
            201,
        )["regla"]
        regla_nula = json_ok(
            put_json(f"/api/v1/contabilidad/reglas/{regla['id']}", tok_admin, {"activa": None})
        )["regla"]
        revisar(regla_nula["activa"] is True, "un null explícito en activa de regla se ignora y no desactiva la regla")
        estado_antes = json_ok(get_json("/api/v1/contabilidad/estado-resultados", tok_admin, {"anio": 2026, "mes": 11}))
        claves_cifras = ("resultado", "ingresos", "costos", "gastos", "utilidad_bruta", "utilidad_operativa", "cuadre", "conteos", "pendientes", "excluidas", "polizas")
        cifras_antes = {clave: estado_antes.get(clave) for clave in claves_cifras}
        revisar(estado_antes["conteos"]["items"] == 1 and estado_antes["gastos"]["total"] == "1000.00" and estado_antes["resultado"] == "-1000.00", "estado de resultados previo: gasto de prueba por 1,000.00 y resultado -1,000.00")

        revisar(post_json("/api/v1/contabilidad/cuentas", tok_captura, {"codigo": "199-001", "nombre": "No puede", "tipo": "activo"}).status_code == 403, "un capturista no crea cuentas")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_auditor, {"codigo": "199-001", "nombre": "No puede", "tipo": "activo"}).status_code == 403, "un auditor no crea cuentas")
        activos = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "100-000", "nombre": "Activos", "tipo": "activo",
                 "codigo_agrupador_sat": "100", "es_agrupacion": True},
            ),
            201,
        )["cuenta"]
        bancos = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_fiscal,
                {"codigo": "102-001", "nombre": "Bancos", "tipo": "activo",
                 "padre_id": activos["id"], "codigo_agrupador_sat": "102"},
            ),
            201,
        )["cuenta"]
        pasivos = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "201-001", "nombre": "Proveedores", "tipo": "pasivo", "naturaleza": "acreedora", "codigo_agrupador_sat": "201"},
            ),
            201,
        )["cuenta"]
        capital = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "301-001", "nombre": "Capital social", "tipo": "capital", "codigo_agrupador_sat": "301"},
            ),
            201,
        )["cuenta"]
        revisar(activos["naturaleza"] == "deudora" and activos["nivel"] == 1 and activos["es_agrupacion"] is True, "cuenta de activo agrupadora: naturaleza deudora y nivel 1")
        revisar(bancos["padre_id"] == activos["id"] and bancos["nivel"] == 2 and bancos["naturaleza"] == "deudora", "subcuenta de bancos: padre, nivel 2 y naturaleza deudora")
        revisar(pasivos["naturaleza"] == "acreedora" and capital["naturaleza"] == "acreedora" and capital["nivel"] == 1, "pasivo y capital: naturaleza acreedora")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "102-001", "nombre": "Otra", "tipo": "activo"}).status_code == 409, "código de cuenta duplicado da 409")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "199-001", "nombre": "Mala", "tipo": "inventado"}).status_code == 400, "tipo de cuenta inventado da 400")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "199-002", "nombre": "Mala", "tipo": "activo", "naturaleza": "otra"}).status_code == 400, "naturaleza inventada da 400")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "199-003", "nombre": "Mala", "tipo": "activo", "codigo_agrupador_sat": "10 2"}).status_code == 400, "código agrupador con espacio da 400")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "199-004", "nombre": "Mala", "tipo": "activo", "padre_id": str(uuid.uuid4())}).status_code == 400, "cuenta padre inexistente da 400")
        revisar(put_json(f"/api/v1/contabilidad/cuentas/{activos['id']}", tok_admin, {"padre_id": bancos["id"]}).status_code == 409, "no se puede reparentar una cuenta con subcuentas")
        with psycopg.connect(dsn) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            con.execute(
                """
                INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo, padre_id)
                VALUES (%s, '199-123', 'Subcuenta de prueba', 'activo', %s)
                """,
                (str(tenant_a), bancos["id"]),
            )
            try:
                con.execute("UPDATE cuentas_contables SET padre_id = NULL WHERE id = %s", (bancos["id"],))
                revisar(False, "la base rechaza quitar el padre a una cuenta con subcuentas")
            except psycopg.errors.CheckViolation:
                revisar(True, "la base rechaza quitar el padre a una cuenta con subcuentas")
            con.rollback()

        # Agrupación: no recibe reglas ni clasificaciones; tampoco las cuentas de balance.
        agrupadora = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "400-000", "nombre": "Ingresos agrupados", "tipo": "ingreso",
                 "es_agrupacion": True, "codigo_agrupador_sat": "400"},
            ),
            201,
        )["cuenta"]
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {"ambito": "emitida", "tipo": "descripcion", "patron": "venta", "cuenta_id": agrupadora["id"]}).status_code == 400, "una regla no puede apuntar a una cuenta de agrupación")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {"ambito": "recibida", "tipo": "descripcion", "patron": "banco", "cuenta_id": bancos["id"]}).status_code == 400, "una regla de resultados no puede apuntar a una cuenta de balance")
        revisar(put_json("/api/v1/contabilidad/cuentas/00000000-0000-0000-0000-000000000000", tok_admin, {"nombre": "Nadie"}).status_code == 404, "editar una cuenta inexistente da 404")
        with psycopg.connect(dsn) as con:
            for cuenta_mala, etiqueta in ((agrupadora, "agrupación"), (bancos, "balance")):
                try:
                    con.execute(
                        """
                        INSERT INTO reglas_contables
                            (tenant_id, ambito, tipo, patron, patron_normalizado, cuenta_id, prioridad)
                        VALUES (%s, 'recibida', 'descripcion', 'prueba directa', 'prueba directa', %s, 100)
                        """,
                        (str(tenant_a), cuenta_mala["id"]),
                    )
                    revisar(False, f"la base rechaza una regla directa sobre cuenta de {etiqueta}")
                except psycopg.errors.CheckViolation:
                    revisar(True, f"la base rechaza una regla directa sobre cuenta de {etiqueta}")
                con.rollback()
        revisar(put_json(f"/api/v1/contabilidad/cuentas/{cuentas['601-001']['id']}", tok_admin, {"tipo": "costo"}).status_code == 409, "no se cambia el tipo de una cuenta de resultado ya usada por una regla")

        estado_despues = json_ok(get_json("/api/v1/contabilidad/estado-resultados", tok_admin, {"anio": 2026, "mes": 11}))
        cifras_despues = {clave: estado_despues.get(clave) for clave in claves_cifras}
        revisar(cifras_despues == cifras_antes, "las cifras de resultados son idénticas antes y después de agregar cuentas de balance y agrupación")
        revisar(all(c["codigo"] not in {"100-000", "102-001", "201-001", "301-001", "400-000"} for seccion in ("ingresos", "costos", "gastos") for c in estado_despues[seccion]["cuentas"]), "las cuentas de balance no aparecen en el estado de resultados")

        print("Configuración contable por empresa")
        revisar(json_ok(get_json("/api/v1/contabilidad/configuracion", tok_auditor))["configuracion"] is None, "la configuración arranca vacía")
        base_config = {"fecha_arranque": "2027-01-01", "motivo": "Fecha de arranque de la empresa de prueba", "cuenta_transito_id": bancos["id"]}
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_captura, base_config).status_code == 403, "un capturista no fija la configuración contable")
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_auditor, base_config).status_code == 403, "un auditor no fija la configuración contable")
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "fecha_arranque": "2027-01-02"}).status_code == 400, "fecha de arranque que no es primer día del mes da 400")
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "motivo": "   "}).status_code in (400, 422), "motivo vacío se rechaza")
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "cuenta_transito_id": str(uuid.uuid4())}).status_code == 400, "cuenta de tránsito inexistente da 400")
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "cuenta_transito_id": agrupadora["id"]}).status_code == 400, "cuenta de tránsito de agrupación da 400")
        inactiva = json_ok(
            post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "199-099", "nombre": "Cuenta inactiva", "tipo": "activo"}),
            201,
        )["cuenta"]
        json_ok(put_json(f"/api/v1/contabilidad/cuentas/{inactiva['id']}", tok_admin, {"activa": False}))
        revisar(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "cuenta_transito_id": inactiva["id"]}).status_code == 400, "cuenta de tránsito inactiva da 400")
        guardada = json_ok(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, base_config))["configuracion"]
        revisar(guardada["fecha_arranque"] == "2027-01-01" and guardada["cuenta_transito_id"] == bancos["id"] and guardada["motivo"] == base_config["motivo"], "fiscalista fija fecha de arranque, cuenta de tránsito y motivo")
        revisar(guardada["fijada_por"] == usuarios["fiscal@base.mx"] and guardada["actualizado_por"] == usuarios["fiscal@base.mx"], "la configuración guarda como actor al usuario de la sesión")
        revisar(json_ok(get_json("/api/v1/contabilidad/configuracion", tok_admin))["configuracion"]["fecha_arranque"] == "2027-01-01", "la configuración guardada se lee igual desde otra sesión de la empresa")
        cambiada = json_ok(put_json("/api/v1/contabilidad/configuracion", tok_admin, {"fecha_arranque": "2027-02-01", "motivo": "Ajuste previo a la apertura"}))["configuracion"]
        revisar(
            cambiada["fecha_arranque"] == "2027-02-01"
            and cambiada["cuenta_transito_id"] == bancos["id"]
            and cambiada["fijada_por"] == usuarios["fiscal@base.mx"]
            and cambiada["actualizado_por"] == usuarios["admin@base.mx"],
            "antes de apertura la fecha se puede corregir con motivo, conserva la cuenta de tránsito y quién la fijó",
        )
        json_ok(put_json("/api/v1/contabilidad/configuracion", tok_admin, {**base_config, "fecha_arranque": "2027-01-01", "motivo": "Fecha definitiva de arranque"}))

        print("Cuenta de tránsito protegida y marcas nulas")
        transito = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "199-120", "nombre": "Cuenta de tránsito de prueba", "tipo": "activo"},
            ),
            201,
        )["cuenta"]
        json_ok(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, {**base_config, "cuenta_transito_id": transito["id"]}))
        for cambios, etiqueta in (
            ({"activa": False}, "desactivar"),
            ({"es_agrupacion": True}, "marcar como agrupación"),
            ({"tipo": "gasto"}, "cambiar de tipo"),
        ):
            revisar(
                put_json(f"/api/v1/contabilidad/cuentas/{transito['id']}", tok_admin, cambios).status_code == 409,
                f"una cuenta de tránsito configurada no se puede {etiqueta}",
            )
        with psycopg.connect(dsn) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            try:
                con.execute("UPDATE cuentas_contables SET activa = false WHERE id = %s", (transito["id"],))
                revisar(False, "la base rechaza desactivar directamente la cuenta de tránsito")
            except psycopg.errors.CheckViolation:
                revisar(True, "la base rechaza desactivar directamente la cuenta de tránsito")
            con.rollback()
        json_ok(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, base_config))
        for cambios, etiqueta in (
            ({"activa": False}, "desactivar"),
            ({"es_agrupacion": True}, "marcar como agrupación"),
            ({"tipo": "gasto"}, "cambiar de tipo"),
        ):
            revisar(
                put_json(f"/api/v1/contabilidad/cuentas/{transito['id']}", tok_admin, cambios).status_code == 200,
                f"fuera de la configuración de tránsito se puede {etiqueta} la cuenta",
            )

        cuenta_b3 = json_ok(
            post_json(
                "/api/v1/contabilidad/cuentas", tok_admin,
                {"codigo": "199-121", "nombre": "Cuenta marcas nulas", "tipo": "activo"},
            ),
            201,
        )["cuenta"]
        tras_nulos = json_ok(
            put_json(
                f"/api/v1/contabilidad/cuentas/{cuenta_b3['id']}", tok_admin,
                {"es_agrupacion": None, "activa": None, "deducible": None},
            )
        )["cuenta"]
        revisar(
            tras_nulos["es_agrupacion"] is False and tras_nulos["activa"] is True and tras_nulos["deducible"] is True,
            "un null explícito en marcas booleanas de cuenta se ignora y no desactiva ni borra marcas",
        )

        print("Concurrencia: cuentas, tránsito y reglas (O-1 a O-3)")
        import contabilidad as motor_contable
        import contabilidad_base as motor_base

        def cuenta_concurrente(codigo: str, tipo: str = "gasto") -> dict:
            return json_ok(
                post_json(
                    "/api/v1/contabilidad/cuentas", tok_admin,
                    {"codigo": codigo, "nombre": f"Cuenta concurrente {codigo}", "tipo": tipo},
                ),
                201,
            )["cuenta"]

        def operar_en_paralelo(operacion_a, operacion_b) -> dict[str, str]:
            return ejecutar_par_simultaneo(
                dsn, str(tenant_a), usuarios["fiscal@base.mx"], operacion_a, operacion_b
            )

        fallos_edicion: list[tuple[int, dict[str, str]]] = []
        for i in range(10):
            padre = cuenta_concurrente(f"190-{i:02d}", "activo")
            resultado = operar_en_paralelo(
                lambda con, padre=padre, i=i: motor_contable.actualizar_cuenta(
                    con, padre["id"], {"nombre": f"Cuenta editada {i}"}
                ),
                lambda con, padre=padre, i=i: motor_contable.crear_cuenta(
                    con, str(tenant_a),
                    {"codigo": f"191-{i:02d}", "nombre": f"Subcuenta concurrente {i}",
                     "tipo": "activo", "padre_id": padre["id"]},
                ),
            )
            if resultado != {"a": "ok", "b": "ok"}:
                fallos_edicion.append((i, resultado))
        revisar(
            not fallos_edicion,
            f"O-1: 10 pares simultáneos de editar una cuenta y crearle una subcuenta sin errores ({fallos_edicion[:2]})",
        )

        fallos_cruce: list[tuple[int, dict[str, str]]] = []
        for i in range(10):
            cuenta_a = cuenta_concurrente(f"192-{i:02d}A", "activo")
            cuenta_b = cuenta_concurrente(f"192-{i:02d}B", "activo")
            resultado = operar_en_paralelo(
                lambda con, a=cuenta_a, b=cuenta_b: motor_contable.actualizar_cuenta(
                    con, a["id"], {"padre_id": b["id"]}
                ),
                lambda con, a=cuenta_a, b=cuenta_b: motor_contable.actualizar_cuenta(
                    con, b["id"], {"padre_id": a["id"]}
                ),
            )
            if sorted(resultado.values()) != ["ConflictoContable", "ok"]:
                fallos_cruce.append((i, resultado))
        revisar(
            not fallos_cruce,
            f"O-1: 10 cruces simultáneos de padre terminan en un 200 y un 409, sin ciclos ni errores crudos ({fallos_cruce[:2]})",
        )

        invalidas_transito: list[int] = []
        inesperados_transito: list[tuple[int, dict[str, str]]] = []
        for i in range(10):
            cuenta = cuenta_concurrente(f"193-{i:02d}", "activo")
            resultado = operar_en_paralelo(
                lambda con, cuenta=cuenta: motor_base.guardar_configuracion(
                    con, str(tenant_a), usuarios["fiscal@base.mx"],
                    {**base_config, "motivo": "Prueba concurrente de tránsito",
                     "cuenta_transito_id": cuenta["id"]},
                ),
                lambda con, cuenta=cuenta: motor_contable.actualizar_cuenta(
                    con, cuenta["id"], {"activa": False}
                ),
            )
            if (
                not set(resultado.values()) <= {"ok", "ConflictoContable", "ErrorContabilidad"}
                or "ok" not in resultado.values()
            ):
                inesperados_transito.append((i, resultado))
            with psycopg.connect(dsn) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                fila = con.execute(
                    "SELECT c.activa, c.es_agrupacion FROM configuracion_contable cfg "
                    "JOIN cuentas_contables c ON c.tenant_id = cfg.tenant_id AND c.id = cfg.cuenta_transito_id "
                    "WHERE cfg.tenant_id = %s",
                    (str(tenant_a),),
                ).fetchone()
                if fila and (not fila[0] or fila[1]):
                    invalidas_transito.append(i)
        json_ok(put_json("/api/v1/contabilidad/configuracion", tok_fiscal, base_config))
        revisar(
            not inesperados_transito and not invalidas_transito,
            f"O-2: 10 pares simultáneos de fijar tránsito y desactivar la cuenta no dejan una cuenta inválida ni errores crudos ({inesperados_transito[:1]} / {invalidas_transito[:3]})",
        )

        fallos_alta_regla: list[tuple[int, dict[str, str]]] = []
        for i in range(10):
            cuenta = cuenta_concurrente(f"194-{i:02d}")
            resultado = operar_en_paralelo(
                lambda con, cuenta=cuenta, i=i: motor_contable.crear_regla(
                    con, str(tenant_a), usuarios["fiscal@base.mx"],
                    {"ambito": "recibida", "tipo": "descripcion",
                     "patron": f"concurrencia-alta-{i}", "cuenta_id": cuenta["id"], "prioridad": 100},
                ),
                lambda con, cuenta=cuenta: motor_contable.actualizar_cuenta(
                    con, cuenta["id"], {"es_agrupacion": True}
                ),
            )
            estados = list(resultado.values())
            if (
                not set(estados) <= {"ok", "ConflictoContable", "ErrorContabilidad"}
                or estados.count("ok") != 1
            ):
                fallos_alta_regla.append((i, resultado))
        revisar(
            not fallos_alta_regla,
            f"O-3: 10 altas de regla simultáneas con marcar agrupación no dejan combinación prohibida ni errores crudos ({fallos_alta_regla[:2]})",
        )

        fallos_edicion_regla: list[tuple[int, dict[str, str]]] = []
        for i in range(10):
            origen = cuenta_concurrente(f"195-{i:02d}A")
            destino = cuenta_concurrente(f"195-{i:02d}B")
            regla = json_ok(
                post_json(
                    "/api/v1/contabilidad/reglas", tok_admin,
                    {"ambito": "recibida", "tipo": "descripcion",
                     "patron": f"concurrencia-edicion-{i}", "cuenta_id": origen["id"], "prioridad": 100},
                ),
                201,
            )["regla"]
            resultado = operar_en_paralelo(
                lambda con, regla=regla, destino=destino: motor_contable.actualizar_regla(
                    con, regla["id"], {"cuenta_id": destino["id"], "prioridad": 101}
                ),
                lambda con, destino=destino: motor_contable.actualizar_cuenta(
                    con, destino["id"], {"es_agrupacion": True}
                ),
            )
            estados = list(resultado.values())
            if (
                not set(estados) <= {"ok", "ConflictoContable", "ErrorContabilidad"}
                or estados.count("ok") != 1
            ):
                fallos_edicion_regla.append((i, resultado))
        revisar(
            not fallos_edicion_regla,
            f"O-3: 10 ediciones de regla simultáneas con marcar agrupación la cuenta destino no dejan combinación prohibida ni errores crudos ({fallos_edicion_regla[:2]})",
        )

        # Rol en base: un capturista no puede fijar configuración directamente.
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_b),))
            con.execute("SELECT set_config('app.rol', 'capturista', true)")
            try:
                con.execute(
                    "INSERT INTO configuracion_contable (tenant_id, fecha_arranque, fecha_arranque_motivo) VALUES (%s, %s, 'prueba directa')",
                    (str(tenant_b), date(2027, 1, 1)),
                )
                revisar(False, "la base rechaza configuración insertada con rol capturista")
            except psycopg.errors.InsufficientPrivilege:
                revisar(True, "la base rechaza configuración insertada con rol capturista")
        revisar(json_ok(get_json("/api/v1/contabilidad/configuracion", tok_b))["configuracion"] is None, "el intento rechazado no dejó configuración en la otra empresa")

        # Inmutabilidad de la fecha cuando ya existe una apertura o póliza.
        with psycopg.connect(dsn) as con:
            if con.execute("SELECT to_regclass('public.hechos_contables')").fetchone()[0] is None:
                con.execute("CREATE TABLE public.hechos_contables (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL)")
                con.execute("INSERT INTO public.hechos_contables (tenant_id) VALUES (%s)", (str(tenant_a),))
                con.execute("SELECT set_config('app.rol', 'fiscalista', true), set_config('app.usuario_id', %s, true)", (usuarios["fiscal@base.mx"],))
                try:
                    con.execute(
                        "UPDATE configuracion_contable SET fecha_arranque = %s, fecha_arranque_motivo = 'cambio tras apertura' WHERE tenant_id = %s",
                        (date(2027, 3, 1), str(tenant_a)),
                    )
                    revisar(False, "la base rechaza cambiar la fecha de arranque después de una apertura o póliza")
                except psycopg.errors.CheckViolation:
                    revisar(True, "la base rechaza cambiar la fecha de arranque después de una apertura o póliza")
                con.rollback()
            else:
                revisar(True, "tabla de hechos contables ya existe; la inmutabilidad se prueba en H7-F2")
        revisar(json_ok(get_json("/api/v1/contabilidad/configuracion", tok_admin))["configuracion"]["fecha_arranque"] == "2027-01-01", "la fecha de arranque permanece en 2027-01-01 tras el intento rechazado")

        print("Terceros")
        revisar(json_ok(get_json("/api/v1/contabilidad/terceros", tok_auditor))["terceros"] == [], "la empresa arranca sin terceros")
        revisar(post_json("/api/v1/contabilidad/terceros", tok_captura, {"rfc": "ABC010101AB1", "nombre": "No puede"}).status_code == 403, "un capturista no crea terceros")
        proveedor = json_ok(
            post_json(
                "/api/v1/contabilidad/terceros", tok_admin,
                {"rfc": " abc010101ab1 ", "nombre": "Cliente Ficticio Base SA", "es_cliente": True, "es_proveedor": True, "regimen_fiscal": "601"},
            ),
            201,
        )["tercero"]
        revisar(proveedor["rfc"] == "ABC010101AB1" and proveedor["es_cliente"] is True and proveedor["es_proveedor"] is True and proveedor["es_generico"] is False, "alta de tercero: RFC normalizado en mayúsculas y sin espacios, con marcas cliente y proveedor")
        revisar(post_json("/api/v1/contabilidad/terceros", tok_admin, {"rfc": "ABC010101AB1", "nombre": "Duplicado SA"}).status_code == 409, "RFC duplicado en la misma empresa da 409")
        revisar(json_ok(get_json("/api/v1/contabilidad/terceros", tok_admin))["terceros"].__len__() == 1, "el intento duplicado no crea otro tercero")
        generico = json_ok(post_json("/api/v1/contabilidad/terceros", tok_admin, {"rfc": "xaxx010101000", "nombre": "Público en general", "es_cliente": True}), 201)["tercero"]
        extranjero = json_ok(post_json("/api/v1/contabilidad/terceros", tok_admin, {"rfc": "XEXX010101000", "nombre": "Extranjero genérico", "es_proveedor": True}), 201)["tercero"]
        revisar(generico["es_generico"] is True and extranjero["es_generico"] is True, "los RFC genéricos XAXX y XEXX se marcan es_generico")
        revisar(post_json("/api/v1/contabilidad/terceros", tok_admin, {"rfc": "NO-ES-RFC", "nombre": "Malo"}).status_code == 400, "RFC con formato inválido da 400")
        revisar(post_json("/api/v1/contabilidad/terceros", tok_admin, {"rfc": "XYZ010101AB1"}).status_code == 422, "tercero sin nombre da 422")
        editado = json_ok(put_json(f"/api/v1/contabilidad/terceros/{proveedor['id']}", tok_fiscal, {"es_cliente": False, "es_proveedor": True, "regimen_fiscal": "603"}))["tercero"]
        revisar(editado["es_cliente"] is False and editado["es_proveedor"] is True and editado["regimen_fiscal"] == "603", "fiscalista edita marcas y régimen del tercero")
        sin_cambio = json_ok(
            put_json(
                f"/api/v1/contabilidad/terceros/{proveedor['id']}", tok_admin,
                {"es_cliente": None, "es_proveedor": None, "activo": None},
            )
        )["tercero"]
        revisar(
            sin_cambio["es_cliente"] is False and sin_cambio["es_proveedor"] is True and sin_cambio["activo"] is True,
            "un null explícito en marcas de tercero se ignora y conserva los valores",
        )
        revisar(put_json(f"/api/v1/contabilidad/terceros/{proveedor['id']}", tok_admin, {"rfc": "XAXX010101000"}).status_code == 409, "cambiar el RFC a uno existente da 409")
        revisar(put_json("/api/v1/contabilidad/terceros/00000000-0000-0000-0000-000000000000", tok_admin, {"activo": False}).status_code == 404, "editar un tercero inexistente da 404")
        b_tercero = json_ok(post_json("/api/v1/contabilidad/terceros", tok_b, {"rfc": "ABC010101AB1", "nombre": "Cliente de la otra empresa", "es_cliente": True}), 201)["tercero"]
        lista_a = json_ok(get_json("/api/v1/contabilidad/terceros", tok_admin))["terceros"]
        lista_b = json_ok(get_json("/api/v1/contabilidad/terceros", tok_b))["terceros"]
        revisar(len(lista_a) == 3 and len(lista_b) == 1 and lista_b[0]["id"] == b_tercero["id"] and all(t["id"] != b_tercero["id"] for t in lista_a), "dos empresas pueden tener el mismo RFC en filas distintas y no se ven entre sí")
        pag1 = json_ok(get_json("/api/v1/contabilidad/terceros", tok_auditor, {"pagina": 1, "limite": 2}))
        pag2 = json_ok(get_json("/api/v1/contabilidad/terceros", tok_auditor, {"pagina": 2, "limite": 2}))
        revisar(
            len(pag1["terceros"]) == 2 and pag1["total"] == 3 and pag1["paginas"] == 2
            and pag1["paginacion"]["desde"] == 1 and pag1["paginacion"]["hasta"] == 2
            and len(pag2["terceros"]) == 1 and pag2["paginacion"]["desde"] == 3 and pag2["paginacion"]["hasta"] == 3,
            "la lista de terceros pagina con pagina, limite, total, paginas y rango visible",
        )
        revisar(
            get_json("/api/v1/contabilidad/terceros", tok_auditor, {"pagina": 0}).status_code == 422
            and get_json("/api/v1/contabilidad/terceros", tok_auditor, {"limite": 501}).status_code == 422,
            "paginación fuera de rango en terceros da 422",
        )
        with psycopg.connect(dsn) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            filas = con.execute("SELECT tenant_id, rfc_normalizado, es_cliente, es_proveedor FROM contabilidad_terceros ORDER BY rfc_normalizado").fetchall()
            revisar(len(filas) == 3 and all(str(f[0]) == str(tenant_a) for f in filas) and {f[1] for f in filas} == {"ABC010101AB1", "XAXX010101000", "XEXX010101000"}, "RLS: rol_app con tenant A solo ve los tres terceros de A")

        print("Bitácora y permisos")
        eventos = json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 500}))["eventos"]
        nombres_eventos = [e["evento"] for e in eventos]
        revisar("contabilidad_configuracion_guardada" in nombres_eventos and "contabilidad_tercero_creado" in nombres_eventos and "contabilidad_tercero_editado" in nombres_eventos, "la bitácora registra configuración y altas/ediciones de terceros")
        texto_eventos = json.dumps(eventos, ensure_ascii=False)
        revisar("ABC010101AB1" not in texto_eventos and "Cliente Ficticio Base SA" not in texto_eventos, "la bitácora no guarda el RFC ni el nombre del tercero")
        detalle_tercero = next(
            e["detalle"] for e in eventos
            if e["evento"] == "contabilidad_tercero_creado"
            and e["detalle"].get("tercero_id") == proveedor["id"]
        )
        revisar(detalle_tercero.get("tercero_id") == proveedor["id"] and "campos" in detalle_tercero, "el evento de tercero guarda su ID interno y los campos cambiados")
        config_eventos = [e for e in eventos if e["evento"] == "contabilidad_configuracion_guardada"]
        revisar(len(config_eventos) >= 3 and all(e["usuario"] in ("fiscal@base.mx", "admin@base.mx") for e in config_eventos), "cada cambio de configuración queda con su actor en la bitácora")
        verificacion = json_ok(get_json("/api/v1/bitacora/verificar", tok_admin))
        revisar(verificacion["valida"] is True and verificacion["verificadas"] >= 1, "la cadena firmada de la bitácora verifica antes de los intentos de alteración")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            try:
                con.execute("UPDATE bitacora SET evento = 'alterado' WHERE tenant_id = %s", (str(tenant_a),))
                revisar(False, "rol_app no puede actualizar la bitácora")
            except psycopg.Error:
                revisar(True, "rol_app no puede actualizar la bitácora")
            try:
                con.execute("DELETE FROM bitacora WHERE tenant_id = %s", (str(tenant_a),))
                revisar(False, "rol_app no puede borrar la bitácora")
            except psycopg.Error:
                revisar(True, "rol_app no puede borrar la bitácora")
        with psycopg.connect(dsn, autocommit=True) as con:
            fila_bitacora = con.execute(
                "SELECT id FROM bitacora WHERE tenant_id = %s ORDER BY id LIMIT 1", (str(tenant_a),)
            ).fetchone()
            try:
                con.execute("UPDATE bitacora SET evento = 'alterado' WHERE id = %s", (fila_bitacora[0],))
                revisar(False, "ni el dueño puede actualizar la bitácora por el trigger append-only")
            except psycopg.Error:
                revisar(True, "ni el dueño puede actualizar la bitácora por el trigger append-only")
            try:
                con.execute("DELETE FROM bitacora WHERE id = %s", (fila_bitacora[0],))
                revisar(False, "ni el dueño puede borrar un evento de la bitácora por el trigger append-only")
            except psycopg.Error:
                revisar(True, "ni el dueño puede borrar un evento de la bitácora por el trigger append-only")
        verificacion_despues = json_ok(get_json("/api/v1/bitacora/verificar", tok_admin))
        revisar(verificacion_despues["valida"] is True and verificacion_despues["verificadas"] == verificacion["verificadas"], "la cadena firmada sigue válida y con el mismo número de eventos tras los intentos")
        with psycopg.connect(dsn) as con:
            try:
                con.execute("DELETE FROM usuarios WHERE id = %s", (usuarios["fiscal@base.mx"],))
                revisar(False, "un usuario con eventos en la bitácora no se puede borrar")
            except psycopg.Error:
                revisar(True, "un usuario con eventos en la bitácora no se puede borrar")
            con.rollback()

        # Matriz de permisos de pólizas manuales preparada para H7-F2.
        import contabilidad_base
        revisar(
            contabilidad_base.puede_capturar_borrador("capturista")
            and contabilidad_base.puede_capturar_borrador("fiscalista")
            and contabilidad_base.puede_capturar_borrador("administrador")
            and not contabilidad_base.puede_capturar_borrador("auditor"),
            "matriz de captura: capturista, fiscalista y administrador crean borradores; auditor no",
        )
        revisar(
            not contabilidad_base.puede_aprobar_manual("capturista", "u1", "u2")
            and not contabilidad_base.puede_aprobar_manual("auditor", "u1", "u2")
            and not contabilidad_base.puede_aprobar_manual("administrador", "u1", "u1")
            and not contabilidad_base.puede_aprobar_manual("fiscalista", "u1", "u1")
            and contabilidad_base.puede_aprobar_manual("fiscalista", "u2", "u1")
            and contabilidad_base.puede_aprobar_manual("administrador", "u2", "u1"),
            "matriz de aprobación manual: fiscalista o administrador distinto de quien capturó; capturista y auditor nunca aprueban",
        )

        # Reaplicar las tres migraciones dentro de una transacción y revertir:
        # comprueba que el SQL es idempotente sin dejar cambios.
        with psycopg.connect(dsn) as con:
            for nombre in (
                "051_catalogo_cuentas_ampliado.sql",
                "052_terceros_contables.sql",
                "053_bitacora_append_only.sql",
            ):
                sql = (RAIZ / "db" / "migraciones" / nombre).read_text(encoding="utf-8")
                con.execute(sql)
            con.rollback()
        revisar(True, "las migraciones 051–053 se pueden reaplicar sin error y la transacción se revierte")
        print("Migración con dueño sin BYPASSRLS y cuentas previas (A-1)")
        probar_migracion_dueno_sin_bypass(dsn)
    finally:
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} falla(s):")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("\nTodas las pruebas de H7-F1.5 Base contable pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
