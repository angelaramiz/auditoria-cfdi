"""Pruebas H7-F2: pólizas de doble entrada, pagos, aprobación y O-4.

Corre contra PostgreSQL local desechable con datos inventados. Empieza con la
regresión O-4 (clasificación manual concurrente con marcar la cuenta como
agrupación) y crece con los criterios de pólizas y pagos de H7-F2.

    python engine/pruebas_h7_f2.py
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import threading
import uuid
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []

RFC = "H7F260101AA1"
PWD = "Clave-H7F2-2026"
UUID_FACTURA = "f2000000-0000-4000-8000-000000000001"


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
    """Corre dos operaciones en conexiones distintas tras una barrera común."""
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
            barrera.wait(timeout=15)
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
        hilo.join(timeout=40)
    for clave, hilo in zip(("a", "b"), hilos):
        if hilo.is_alive():
            resultados[clave] = "timeout"
    return resultados


def _limpiar(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))


def preparar_empresa(dsn: str):
    """Crea la empresa, usuarios, catálogo, 41 cuentas y una factura con 40 conceptos."""
    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    from api import aplicacion

    cliente = TestClient(aplicacion)
    tenant_id = str(api_cli.crear_empresa("Empresa H7-F2", RFC))
    api_cli.crear_usuario(RFC, "admin@h7f2.mx", "Admin H7F2", "administrador", PWD)
    api_cli.crear_usuario(RFC, "fiscal@h7f2.mx", "Fiscal H7F2", "fiscalista", PWD)
    api_cli.crear_usuario(RFC, "captura@h7f2.mx", "Captura H7F2", "capturista", PWD)

    def login(email: str) -> str:
        r = cliente.post("/api/v1/sesiones", json={"empresa": RFC, "email": email, "password": PWD})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Sin sesión para {email}: {r.status_code} {r.text[:300]}")
        return r.json()["token"]

    tok_admin = login("admin@h7f2.mx")
    tok_fiscal = login("fiscal@h7f2.mx")
    tok_captura = login("captura@h7f2.mx")
    cab = {"Authorization": f"Bearer {tok_admin}"}
    r = cliente.post("/api/v1/contabilidad/cuentas/iniciales", headers=cab)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"No se creó catálogo inicial: {r.status_code} {r.text[:400]}")

    cuentas: list[dict] = []
    for i in range(41):
        r = cliente.post(
            "/api/v1/contabilidad/cuentas", headers=cab,
            json={"codigo": f"700-{i:03d}", "nombre": f"Cuenta O-4 {i}", "tipo": "gasto"},
        )
        if r.status_code not in (200, 201):
            raise RuntimeError(f"No se creó cuenta {i}: {r.status_code} {r.text[:400]}")
        cuentas.append(r.json()["cuenta"])

    with psycopg.connect(dsn, autocommit=True) as con:
        factura_id = con.execute(
            """
            INSERT INTO facturas
                (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
                 fecha, moneda, metodo_pago, forma_pago, subtotal, descuento, total,
                 iva_trasladado, estatus_sat)
            VALUES (%s, %s, 'I', 'PRV010101AB1', 'Proveedor O-4 SA', %s,
                    %s, 'MXN', 'PUE', '03', 4000.00, 0.00, 4640.00, 640.00, 'vigente')
            RETURNING id
            """,
            (tenant_id, UUID_FACTURA, RFC, date(2027, 1, 15)),
        ).fetchone()[0]
        items: list[str] = []
        for i in range(40):
            cid = con.execute(
                """
                INSERT INTO conceptos
                    (tenant_id, factura_id, clave_prod_serv, descripcion, cantidad,
                     valor_unitario, descuento, tasa_iva, importe)
                VALUES (%s, %s, '81111500', %s, 1, 100.00, 0.00, 0.1600, 100.00)
                RETURNING id
                """,
                (tenant_id, str(factura_id), f"Servicio O-4 {i}"),
            ).fetchone()[0]
            items.append(str(cid))
        usuarios = {
            fila[0]: str(fila[1])
            for fila in con.execute("SELECT email, id FROM usuarios WHERE tenant_id = %s", (tenant_id,)).fetchall()
        }
    return {
        "cliente": cliente, "tenant_id": tenant_id, "factura_id": str(factura_id),
        "cuentas": cuentas, "items": items,
        "usuarios": usuarios, "tok_admin": tok_admin, "tok_fiscal": tok_fiscal,
        "tok_captura": tok_captura,
    }


def probar_o4(dsn: str, ctx: dict) -> None:
    import psycopg
    from psycopg.rows import dict_row

    import cola_contable
    import contabilidad

    tenant_id = ctx["tenant_id"]
    usuario_id = ctx["usuarios"]["fiscal@h7f2.mx"]
    cuentas = ctx["cuentas"]
    items = ctx["items"]
    cliente = ctx["cliente"]

    print("O-4: CheckViolation se traduce a ConflictoContable (409)")
    # Cuenta ya agrupada: clasificar directo por el motor debe dar ConflictoContable, no CheckViolation.
    cliente.put(
        f"/api/v1/contabilidad/cuentas/{cuentas[40]['id']}",
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
        json={"es_agrupacion": True},
    )
    # El motor llama directo a _upsert_override (sin el prechequeo de
    # _cuenta_para_ambito): ahí el trigger de base lanza CheckViolation y debe
    # salir como ConflictoContable.
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.rol', 'fiscalista', true), "
            "set_config('app.usuario_id', %s, true)",
            (tenant_id, usuario_id),
        )
        tipo_error = "sin_error"
        try:
            cola_contable._upsert_override(
                con, tenant_id, usuario_id, uuid.UUID(ctx["factura_id"]), items[0],
                cuentas[40]["id"], "No debe poder clasificar en agrupación",
            )
        except Exception as error:  # noqa: BLE001
            tipo_error = type(error).__name__
        finally:
            con.rollback()
    revisar(tipo_error == "ConflictoContable", f"O-4: _upsert_override convierte CheckViolation en ConflictoContable (obtenido: {tipo_error})")

    r = cliente.put(
        "/api/v1/contabilidad/clasificaciones",
        headers={"Authorization": f"Bearer {ctx['tok_fiscal']}"},
        json={"factura_uuid": UUID_FACTURA, "item_clave": items[0],
              "cuenta_id": cuentas[40]["id"], "justificacion": "Rechazo limpio por API"},
    )
    revisar(r.status_code in (400, 409), f"O-4: la API rechaza clasificar en cuenta agrupada sin 500 (obtenido: {r.status_code})")

    print("O-4: 40 pares concurrentes de clasificar a mano y agrupar la cuenta")
    resultados: list[dict[str, str]] = []
    prohibidas: list[int] = []
    inesperados: list[tuple[int, dict[str, str]]] = []
    for i in range(40):
        cuenta_id = cuentas[i]["id"]
        item_clave = items[i]

        def clasificar(con, cuenta_id=cuenta_id, item_clave=item_clave):
            cola_contable.clasificar_manual(
                con, tenant_id, usuario_id,
                {"factura_uuid": UUID_FACTURA, "item_clave": item_clave,
                 "cuenta_id": cuenta_id, "justificacion": f"Clasificación manual O-4 par {i}"},
            )

        def agrupar(con, cuenta_id=cuenta_id):
            contabilidad.actualizar_cuenta(con, cuenta_id, {"es_agrupacion": True})

        res = ejecutar_par_simultaneo(dsn, tenant_id, usuario_id, clasificar, agrupar)
        resultados.append(res)
        estados = list(res.values())
        if not set(estados) <= {"ok", "ConflictoContable", "ErrorContabilidad"} or estados.count("ok") != 1:
            inesperados.append((i, res))
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            fila = con.execute(
                """
                SELECT c.es_agrupacion,
                       EXISTS (SELECT 1 FROM clasificaciones_manuales cm
                                WHERE cm.tenant_id = c.tenant_id AND cm.cuenta_id = c.id) AS usada
                  FROM cuentas_contables c
                 WHERE c.tenant_id = %s AND c.id = %s
                """,
                (tenant_id, cuenta_id),
            ).fetchone()
            if fila and fila["es_agrupacion"] and fila["usada"]:
                prohibidas.append(i)
    revisar(
        not inesperados,
        f"O-4: 40 pares concurrentes terminan en 1 ok y 1 rechazo de negocio, sin 500 ni errores crudos ({inesperados[:3]})",
    )
    revisar(
        not prohibidas,
        f"O-4: ninguna cuenta queda agrupada y usada por clasificación manual a la vez ({prohibidas[:5]})",
    )
    revisar(len(resultados) == 40 and all(sorted(r.values()) in (["ConflictoContable", "ok"], ["ErrorContabilidad", "ok"]) for r in resultados),
            "O-4: los 40 pares quedan registrados con exactamente una operación aplicada")


def main() -> int:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas H7-F2.")
        return 2
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_SERVICIO"] = "contabilidad"

    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn}, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)

    _limpiar(dsn)
    try:
        ctx = preparar_empresa(dsn)
        probar_o4(dsn, ctx)
    finally:
        _limpiar(dsn)

    if FALLOS:
        print(f"\n{len(FALLOS)} falla(s):")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("\nTodas las pruebas H7-F2 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
