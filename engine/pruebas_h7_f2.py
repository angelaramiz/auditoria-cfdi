"""Pruebas H7-F2: pólizas de doble entrada, pagos, aprobación y O-4.

Corre contra PostgreSQL local desechable con datos inventados. Cubre:
- O-4: CheckViolation → ConflictoContable y 40 pares concurrentes;
- factura PUE con doble LISTO aprobada por sistema y sin segundo LISTO propuesta;
- póliza manual con segunda persona, permisos y añadido de aprobada inmutable;
- REP de pago y cobro con Banco en tránsito (102.01.99), sin tocar Banco;
- IVA retenido acreditable en el mes siguiente (C3, E7/E25);
- nota de crédito de mes posterior (caso 6);
- bloqueos D8–D11 y D16 sin póliza parcial;
- reversa espejo, original aprobada y nueva generación tras liberar el hecho;
- comparación de IVA de pólizas contra el Libro de IVA.

    python engine/pruebas_h7_f2.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
import uuid as uuidlib
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []

RFC = "H7F260101AA1"
RFC_POLIZAS = "H7P260101AA1"
PWD = "Clave-H7F2-2026"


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
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC, RFC_POLIZAS))


def _login(cliente, rfc: str, email: str) -> str:
    r = cliente.post("/api/v1/sesiones", json={"empresa": rfc, "email": email, "password": PWD})
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Sin sesión para {email}: {r.status_code} {r.text[:300]}")
    return r.json()["token"]


# ---------------------------------------------------------------------------
# O-4
# ---------------------------------------------------------------------------

def preparar_empresa_o4(dsn: str):
    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    from api import aplicacion

    cliente = TestClient(aplicacion)
    tenant_id = str(api_cli.crear_empresa("Empresa H7-F2", RFC))
    api_cli.crear_usuario(RFC, "admin@h7f2.mx", "Admin H7F2", "administrador", PWD)
    api_cli.crear_usuario(RFC, "fiscal@h7f2.mx", "Fiscal H7F2", "fiscalista", PWD)
    api_cli.crear_usuario(RFC, "captura@h7f2.mx", "Captura H7F2", "capturista", PWD)
    tok_admin = _login(cliente, RFC, "admin@h7f2.mx")
    tok_fiscal = _login(cliente, RFC, "fiscal@h7f2.mx")
    tok_captura = _login(cliente, RFC, "captura@h7f2.mx")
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

    uuid_factura = "f2000000-0000-4000-8000-000000000001"
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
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
            (tenant_id, uuid_factura, RFC, date(2026, 11, 15)),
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
            for fila in con.execute(
                "SELECT email, id FROM usuarios WHERE tenant_id = %s", (tenant_id,)
            ).fetchall()
        }
        con.commit()
    return {
        "cliente": cliente, "tenant_id": tenant_id, "factura_id": str(factura_id),
        "uuid_factura": uuid_factura, "cuentas": cuentas, "items": items,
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
    uuid_factura = ctx["uuid_factura"]

    print("O-4: CheckViolation se traduce a ConflictoContable (409)")
    cliente.put(
        f"/api/v1/contabilidad/cuentas/{cuentas[40]['id']}",
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
        json={"es_agrupacion": True},
    )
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
                con, tenant_id, usuario_id, uuidlib.UUID(ctx["factura_id"]), items[0],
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
        json={"factura_uuid": uuid_factura, "item_clave": items[0],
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
                {"factura_uuid": uuid_factura, "item_clave": item_clave,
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
    revisar(
        len(resultados) == 40 and all(
            list(r.values()).count("ok") == 1
            and set(r.values()) <= {"ok", "ConflictoContable", "ErrorContabilidad"}
            for r in resultados
        ),
        "O-4: los 40 pares quedan registrados con exactamente una operación aplicada y un rechazo de negocio",
    )


# ---------------------------------------------------------------------------
# H7-F2: pólizas
# ---------------------------------------------------------------------------

def _marcar_doble_listo(dsn: str, tenant_id: str, factura_id: str, usuario: dict, *, listo1=True, listo2=True) -> None:
    import psycopg
    from psycopg.rows import dict_row

    import paneles_control
    import segunda_revision

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        factura = dict(con.execute("SELECT * FROM facturas WHERE id = %s", (factura_id,)).fetchone())
        if not usuario.get("id"):
            fila_u = con.execute(
                "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s AND rol IN ('fiscalista', 'administrador') "
                "ORDER BY creado_en, id LIMIT 1",
                (tenant_id,),
            ).fetchone()
            usuario = {"id": str(fila_u["id"]), "email": fila_u["email"], "nombre": fila_u["nombre"]}
        if listo1:
            con.execute(
                "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total) VALUES (%s, %s, 'LISTO', NULL, %s)",
                (tenant_id, factura_id, factura["total"]),
            )
        if not listo2:
            con.commit()
            return
        auto = paneles_control.auditoria_automatica(con, tenant_id, factura_id)
        huella_res = segunda_revision.huella_efectiva(con, tenant_id, factura, automatico=auto, ajustes=[], regreso=None)
        huella_fac = segunda_revision.huella_factura(factura)
        sistema_id = str(uuidlib.uuid4())
        con.execute(
            """
            INSERT INTO flujo_segunda_revision_auditoria
                (id, tenant_id, factura_id, factura_uuid, version_reglas, resultado,
                 resultado_efectivo, huella_resultado, huella_factura, estado)
            VALUES (%s, %s, %s, %s, %s, 'LISTO', 'LISTO', %s, %s, 'vigente')
            """,
            (sistema_id, tenant_id, factura_id, factura["uuid_cfdi"],
             segunda_revision.VERSION_REGLAS, huella_res, huella_fac),
        )
        con.execute(
            """
            INSERT INTO flujo_segunda_revision
                (tenant_id, factura_id, factura_uuid, origen, otorgado_por,
                 otorgado_por_email, otorgado_por_nombre, motivo, huella_resultado,
                 huella_factura, auditoria_sistema_id, sistema_version_reglas,
                 sistema_resultado, estado)
            VALUES (%s, %s, %s, 'usuario', %s, %s, %s, 'Prueba H7-F2', %s, %s, %s, %s, 'LISTO', 'vigente')
            """,
            (tenant_id, factura_id, factura["uuid_cfdi"], str(usuario["id"]),
             usuario["email"], usuario["nombre"], huella_res, huella_fac,
             sistema_id, segunda_revision.VERSION_REGLAS),
        )
        con.commit()


def crear_factura(
    dsn: str, tenant_id: str, empresa_rfc: str, *, uuid_factura: str, fecha: date,
    emitida: bool = True, tipo: str = "I", subtotal: str = "10000.00", descuento: str = "0.00",
    iva: str = "1600.00", ret_iva: str = "0.00", ret_isr: str = "0.00", ieps: str = "0.00",
    total: str | None = None, metodo: str = "PUE", forma: str = "03",
    contraparte_rfc: str | None = None, contraparte_nombre: str | None = "Contraparte H7",
    concepto_importe: str | None = None, concepto_descuento: str | None = None,
    concepto_clave: str = "81111500", concepto_tasa_ieps: str = "0.0000",
    concepto_tasa_iva: str = "0.1600", concepto_iva_exento: bool = False,
    estatus: str = "vigente", listo1: bool = True, listo2: bool = True,
    usuario_id: str | None = None, uuid_relacionado: str | None = None,
) -> str:
    import psycopg

    import api_cli  # noqa: F401 - mantiene disponible el contexto de la API

    if total is None:
        total = str((Decimal(subtotal) - Decimal(descuento) + Decimal(iva) + Decimal(ieps)
                     - Decimal(ret_iva) - Decimal(ret_isr)).quantize(Decimal("0.01")))
    if contraparte_rfc is None:
        contraparte_rfc = "CLI010101AB1" if emitida else "PRV010101AB1"
    if emitida:
        rfc_emisor, nombre_emisor = empresa_rfc, "Empresa H7 Polizas"
        rfc_receptor, nombre_receptor = contraparte_rfc, contraparte_nombre
    else:
        rfc_emisor, nombre_emisor = contraparte_rfc, contraparte_nombre
        rfc_receptor, nombre_receptor = empresa_rfc, "Empresa H7 Polizas"
    importe_concepto = concepto_importe if concepto_importe is not None else str(
        (Decimal(subtotal) - (Decimal(concepto_descuento) if concepto_descuento is not None else Decimal(descuento))).quantize(Decimal("0.01"))
    )
    desc_concepto = concepto_descuento if concepto_descuento is not None else descuento
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        factura_id = con.execute(
            """
            INSERT INTO facturas
                (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
                 fecha, moneda, tipo_cambio, metodo_pago, forma_pago, subtotal, descuento, total,
                 iva_trasladado, iva_retenido, isr_retenido, ieps, estatus_sat, uuid_relacionado)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'MXN', 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                tenant_id, uuid_factura, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
                fecha, metodo, forma, subtotal, descuento, total, iva, ret_iva, ret_isr, ieps,
                estatus, uuid_relacionado,
            ),
        ).fetchone()[0]
        con.execute(
            """
            INSERT INTO conceptos
                (tenant_id, factura_id, clave_prod_serv, descripcion, cantidad, valor_unitario,
                 descuento, tasa_iva, iva_exento, tasa_ieps, importe)
            VALUES (%s, %s, %s, 'Servicio de prueba H7-F2', 1, %s, %s, %s, %s, %s, %s)
            """,
            (tenant_id, str(factura_id), concepto_clave, subtotal, desc_concepto,
             concepto_tasa_iva, bool(concepto_iva_exento), concepto_tasa_ieps, importe_concepto),
        )
        con.commit()
    if listo1 or listo2:
        usuario = {"id": usuario_id or "", "email": "fiscal@h7p.mx", "nombre": "Fiscal H7P"}
        _marcar_doble_listo(dsn, tenant_id, str(factura_id), usuario, listo1=listo1, listo2=listo2)
    return str(factura_id)


def crear_rep(
    dsn: str, tenant_id: str, empresa_rfc: str, *, uuid_rep: str, fecha: date,
    doctos: list[dict], rfc_contraparte: str, cobro: bool = False,
    estatus: str | None = "vigente", forma: str = "03", sin_fechas: bool = False,
) -> str:
    import psycopg

    monto_total = sum(Decimal(str(d["imp_pagado"])) for d in doctos)
    rfc_emisor, rfc_receptor = (empresa_rfc, rfc_contraparte) if cobro else (rfc_contraparte, empresa_rfc)
    fechas_pago = None if sin_fechas else json.dumps([fecha.isoformat()])
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        comp_id = con.execute(
            """
            INSERT INTO complementos_pago
                (tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago,
                 moneda, tipo_cambio, monto_total, estatus_sat, fechas_pago)
            VALUES (%s, %s, %s, %s, %s, %s, 'MXN', 1, %s, %s, %s::jsonb)
            RETURNING id
            """,
            (tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha, forma, monto_total, estatus,
             fechas_pago),
        ).fetchone()[0]
        for d in doctos:
            con.execute(
                """
                INSERT INTO doctos_pago
                    (tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia,
                     num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto)
                VALUES (%s, %s, %s, 'MXN', 1, %s, %s, %s, %s)
                """,
                (
                    tenant_id, str(comp_id), d["uuid_factura"], int(d.get("num_parcialidad", 1)),
                    d["imp_pagado"], d.get("saldo_anterior", d["imp_pagado"]),
                    d.get("saldo_insoluto", 0),
                ),
            )
        con.commit()
    return str(comp_id)


def preparar_polizas(dsn: str) -> dict:
    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    from api import aplicacion

    cliente = TestClient(aplicacion)
    tenant_id = str(api_cli.crear_empresa("Empresa H7 Polizas", RFC_POLIZAS))
    api_cli.crear_usuario(RFC_POLIZAS, "admin@h7p.mx", "Admin H7P", "administrador", PWD)
    api_cli.crear_usuario(RFC_POLIZAS, "fiscal@h7p.mx", "Fiscal H7P", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_POLIZAS, "captura@h7p.mx", "Captura H7P", "capturista", PWD)
    api_cli.crear_usuario(RFC_POLIZAS, "auditor@h7p.mx", "Auditor H7P", "auditor", PWD)
    tok_admin = _login(cliente, RFC_POLIZAS, "admin@h7p.mx")
    tok_fiscal = _login(cliente, RFC_POLIZAS, "fiscal@h7p.mx")
    tok_captura = _login(cliente, RFC_POLIZAS, "captura@h7p.mx")
    tok_auditor = _login(cliente, RFC_POLIZAS, "auditor@h7p.mx")
    cab = lambda token: {"Authorization": f"Bearer {token}"}

    r = cliente.post("/api/v1/contabilidad/cuentas/iniciales", headers=cab(tok_admin))
    if r.status_code not in (200, 201):
        raise RuntimeError(r.text[:400])
    r = cliente.post("/api/v1/contabilidad/polizas/catalogo", headers=cab(tok_admin))
    if r.status_code not in (200, 201):
        raise RuntimeError(r.text[:400])
    balance = {c["codigo"]: c for c in r.json()["cuentas"]}
    if r.json().get("faltantes"):
        raise RuntimeError(f"Catálogo de pólizas incompleto: {r.json()['faltantes']}")
    r = cliente.put(
        "/api/v1/contabilidad/configuracion", headers=cab(tok_fiscal),
        json={"fecha_arranque": "2026-11-01", "motivo": "Arranque de prueba H7-F2",
              "cuenta_transito_id": balance["102.01.99"]["id"]},
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(r.text[:400])
    cuentas = {c["codigo"]: c for c in cliente.get("/api/v1/contabilidad/cuentas", headers=cab(tok_auditor)).json()["cuentas"]}
    for ambito, codigo in (("emitida", "401-001"), ("recibida", "601-001")):
        r = cliente.post(
            "/api/v1/contabilidad/reglas", headers=cab(tok_admin),
            json={"ambito": ambito, "tipo": "clave_prod_serv", "patron": "81111500",
                  "cuenta_id": cuentas[codigo]["id"], "prioridad": 100},
        )
        if r.status_code not in (200, 201):
            raise RuntimeError(r.text[:400])
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        usuarios = {
            fila[0]: {"id": str(fila[1]), "email": fila[0], "nombre": fila[2]}
            for fila in con.execute(
                "SELECT email, id, nombre FROM usuarios WHERE tenant_id = %s", (tenant_id,)
            ).fetchall()
        }
    return {
        "dsn": dsn, "cliente": cliente, "tenant_id": tenant_id, "cuentas": cuentas,
        "usuarios": usuarios, "tok_admin": tok_admin, "tok_fiscal": tok_fiscal,
        "tok_captura": tok_captura, "tok_auditor": tok_auditor,
    }


def _polizas(ctx: dict, *, anio: int | None = None, mes: int | None = None, estado: str | None = None) -> list[dict]:
    params = {}
    if anio is not None:
        params.update({"anio": anio, "mes": mes})
    if estado:
        params["estado"] = estado
    r = ctx["cliente"].get(
        "/api/v1/contabilidad/polizas", params=params,
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se listaron pólizas: {r.status_code} {r.text[:500]}")
    return r.json()["polizas"]


def _generar(ctx: dict, anio: int, mes: int, token: str | None = None) -> dict:
    r = ctx["cliente"].post(
        f"/api/v1/contabilidad/periodos/{anio}/{mes}/polizas/generar",
        headers={"Authorization": f"Bearer {token or ctx['tok_fiscal']}"},
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se generaron pólizas {mes}/{anio}: {r.status_code} {r.text[:800]}")
    return r.json()


def _buscar(polizas: list[dict], *, factura_uuid: str | None = None, tipo: str | None = None,
            rep_uuid: str | None = None, estado: str | None = None, documento_ref: str | None = None) -> list[dict]:
    out = []
    for p in polizas:
        if factura_uuid and p.get("factura_uuid") != factura_uuid:
            continue
        if tipo and p.get("tipo") != tipo:
            continue
        if rep_uuid and p.get("rep_uuid") != rep_uuid:
            continue
        if estado and p.get("estado") != estado:
            continue
        if documento_ref and p.get("documento_ref") != documento_ref:
            continue
        out.append(p)
    return out


def _linea_total(poliza: dict, codigo: str, lado: str = "debe") -> int:
    clave = f"{lado}_centavos"
    return sum(int(l[clave]) for l in poliza["lineas"] if l["cuenta_codigo"] == codigo)


def _saldos(ctx: dict, anio: int | None = None, mes: int | None = None) -> dict[str, dict]:
    params = {"anio": anio, "mes": mes} if anio is not None else {}
    r = ctx["cliente"].get(
        "/api/v1/contabilidad/polizas/saldos", params=params,
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se consultaron saldos: {r.status_code} {r.text[:400]}")
    return {c["codigo"]: c for c in r.json()["cuentas"]}


def _bloqueos(ctx: dict, anio: int, mes: int) -> list[dict]:
    r = ctx["cliente"].get(
        "/api/v1/contabilidad/polizas/bloqueos", params={"anio": anio, "mes": mes},
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
    )
    if r.status_code != 200:
        raise RuntimeError(r.text[:400])
    return r.json()["bloqueos"]


def _comparar(ctx: dict, anio: int, mes: int) -> dict:
    r = ctx["cliente"].get(
        "/api/v1/contabilidad/polizas/comparacion-iva", params={"anio": anio, "mes": mes},
        headers={"Authorization": f"Bearer {ctx['tok_admin']}"},
    )
    if r.status_code != 200:
        raise RuntimeError(f"No se comparó el IVA: {r.status_code} {r.text[:400]}")
    return r.json()


def probar_polizas(dsn: str, ctx: dict) -> None:
    import psycopg

    tenant = ctx["tenant_id"]
    cl = ctx["cliente"]
    cab = lambda token: {"Authorization": f"Bearer {token}"}
    cuentas = ctx["cuentas"]
    usuario_fiscal = ctx["usuarios"]["fiscal@h7p.mx"]
    usuario_admin = ctx["usuarios"]["admin@h7p.mx"]

    print("H7-F2: factura PUE con doble LISTO se aprueba por sistema (D3)")
    uuid_e1 = "a1000000-0000-4000-8000-000000000001"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_e1, fecha=date(2026, 11, 10),
        emitida=True, subtotal="10000.00", iva="1600.00", total="11600.00",
        metodo="PUE", forma="03", contraparte_rfc="CLI010101AB1",
        listo1=True, listo2=True, usuario_id=usuario_fiscal["id"],
    )
    res1 = _generar(ctx, 2026, 11)
    revisar(res1["creadas"] >= 1 and res1["aprobadas"] >= 1, "generar noviembre crea la póliza de la factura PUE")
    p_e1 = _buscar(_polizas(ctx, anio=2026, mes=11), factura_uuid=uuid_e1, tipo="factura")[0]
    revisar(
        p_e1["estado"] == "aprobada" and p_e1["aprobado_por_tipo"] == "sistema"
        and p_e1["aprobado_por"] is None and p_e1["cuadra"] is True,
        "D3: factura con doble LISTO, cuentas completas y cuadre nace aprobada por sistema",
    )
    revisar(
        _linea_total(p_e1, "105.01", "debe") == 1160000
        and _linea_total(p_e1, "401-001", "haber") == 1000000
        and _linea_total(p_e1, "208.01", "haber") == 160000
        and p_e1["total_debe_centavos"] == p_e1["total_haber_centavos"] == 1160000,
        "E1: póliza de venta PUE 11,600 = Clientes 11,600 / Ventas 10,000 + IVA cobrado 1,600",
    )
    res1b = _generar(ctx, 2026, 11)
    revisar(res1b["creadas"] == 0 and res1b["existentes"] >= 1, "regenerar el mismo periodo es idempotente")
    saldos_nov = _saldos(ctx, 2026, 11)
    revisar(
        saldos_nov["105.01"]["saldo_centavos"] == 1160000
        and saldos_nov["401-001"]["saldo_centavos"] == -1000000,
        "saldos de noviembre reflejan Clientes 11,600 y Ventas 10,000",
    )

    print("H7-F2: sin segundo LISTO queda propuesta; aprobación humana y permisos")
    uuid_e1b = "a1000000-0000-4000-8000-000000000002"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_e1b, fecha=date(2026, 11, 11),
        emitida=True, subtotal="1000.00", iva="160.00", total="1160.00",
        metodo="PUE", forma="03", contraparte_rfc="CLI010101AB1",
        listo1=True, listo2=False,
    )
    _generar(ctx, 2026, 11)
    p_e1b = _buscar(_polizas(ctx, anio=2026, mes=11), factura_uuid=uuid_e1b)[0]
    revisar(p_e1b["estado"] == "propuesta" and p_e1b["aprobado_por_tipo"] is None, "sin segundo LISTO la póliza queda en propuesta y no entra a saldos")
    revisar(_saldos(ctx, 2026, 11)["105.01"]["saldo_centavos"] == 1160000, "la propuesta no aparece en saldos")
    revisar(
        cl.post(f"/api/v1/contabilidad/polizas/{p_e1b['id']}/aprobar", headers=cab(ctx["tok_captura"])).status_code == 403,
        "un capturista no puede aprobar pólizas (403)",
    )
    r = cl.post(f"/api/v1/contabilidad/polizas/{p_e1b['id']}/aprobar", headers=cab(ctx["tok_fiscal"]))
    revisar(r.status_code == 200 and r.json()["poliza"]["estado"] == "aprobada" and r.json()["poliza"]["aprobado_por_tipo"] == "usuario", "fiscalista aprueba una propuesta del sistema y queda como aprobación humana")
    revisar(_saldos(ctx, 2026, 11)["105.01"]["saldo_centavos"] == 1276000, "la póliza aprobada ya suma a saldos")
    revisar(cl.post(f"/api/v1/contabilidad/polizas/{p_e1b['id']}/aprobar", headers=cab(ctx["tok_admin"])).status_code == 409, "una póliza ya aprobada no se vuelve a aprobar (409)")
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        try:
            con.execute("UPDATE polizas SET concepto = 'alterado' WHERE id = %s", (p_e1b["id"],))
            revisar(False, "la base rechaza editar una póliza aprobada")
        except psycopg.errors.CheckViolation:
            revisar(True, "la base rechaza editar una póliza aprobada")
        con.rollback()
        try:
            con.execute("DELETE FROM polizas WHERE id = %s", (p_e1b["id"],))
            revisar(False, "la base rechaza borrar una póliza aprobada")
        except psycopg.errors.CheckViolation:
            revisar(True, "la base rechaza borrar una póliza aprobada")
        con.rollback()

    print("H7-F2: póliza manual, segunda persona y captura")
    manual_cap = {
        "fecha": "2026-11-15", "concepto": "Gasto manual de prueba",
        "lineas": [
            {"cuenta_id": cuentas["601-001"]["id"], "debe": "100.00", "descripcion": "Gasto"},
            {"cuenta_id": cuentas["201.01"]["id"], "haber": "100.00", "descripcion": "Proveedor"},
        ],
    }
    revisar(cl.post("/api/v1/contabilidad/polizas/manual", headers=cab(ctx["tok_auditor"]), json=manual_cap).status_code == 403, "un auditor no captura pólizas manuales")
    desbalanceada = {**manual_cap, "lineas": [
        {"cuenta_id": cuentas["601-001"]["id"], "debe": "100.00"},
        {"cuenta_id": cuentas["201.01"]["id"], "haber": "90.00"},
    ]}
    revisar(cl.post("/api/v1/contabilidad/polizas/manual", headers=cab(ctx["tok_captura"]), json=desbalanceada).status_code == 400, "una póliza manual que no cuadra al centavo se rechaza")
    r = cl.post("/api/v1/contabilidad/polizas/manual", headers=cab(ctx["tok_captura"]), json=manual_cap)
    revisar(r.status_code == 201 and r.json()["poliza"]["estado"] == "borrador", "un capturista captura un borrador manual")
    p_manual = r.json()["poliza"]
    revisar(cl.post(f"/api/v1/contabilidad/polizas/{p_manual['id']}/aprobar", headers=cab(ctx["tok_captura"])).status_code == 403, "el capturista que capturó no aprueba (403)")
    r = cl.post(f"/api/v1/contabilidad/polizas/{p_manual['id']}/aprobar", headers=cab(ctx["tok_fiscal"]))
    revisar(r.status_code == 200 and r.json()["poliza"]["estado"] == "aprobada" and r.json()["poliza"]["aprobado_por"] == usuario_fiscal["id"], "otra persona con rol fiscalista aprueba la póliza manual")
    # Misma persona: admin captura y admin intenta aprobar.
    r = cl.post("/api/v1/contabilidad/polizas/manual", headers=cab(ctx["tok_admin"]), json={**manual_cap, "concepto": "Manual de admin"})
    p_admin = r.json()["poliza"]
    revisar(cl.post(f"/api/v1/contabilidad/polizas/{p_admin['id']}/aprobar", headers=cab(ctx["tok_admin"])).status_code == 409, "quien capturó no puede aprobar su propia póliza (409)")
    revisar(cl.post(f"/api/v1/contabilidad/polizas/{p_admin['id']}/aprobar", headers=cab(ctx["tok_fiscal"])).status_code == 200, "otra persona fiscalista aprueba la póliza capturada por el administrador")

    print("H7-F2: pago con REP, Banco en tránsito (102.01.99) y dos parcialidades")
    uuid_e3 = "a1000000-0000-4000-8000-000000000003"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_e3, fecha=date(2026, 11, 10),
        emitida=False, subtotal="10000.00", iva="1600.00", total="11600.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
        listo1=True, listo2=True, usuario_id=usuario_fiscal["id"],
    )
    rep_e4 = "b1000000-0000-4000-8000-000000000001"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_e4, fecha=date(2026, 11, 20),
        rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uuid_e3, "num_parcialidad": 1, "imp_pagado": "5800.00",
                 "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"}],
        estatus="vigente",
    )
    saldos_antes = _saldos(ctx)
    _generar(ctx, 2026, 11)
    polizas_nov = _polizas(ctx, anio=2026, mes=11)
    p_e3 = _buscar(polizas_nov, factura_uuid=uuid_e3, tipo="factura")[0]
    revisar(
        p_e3["estado"] == "aprobada"
        and _linea_total(p_e3, "601-001", "debe") == 1000000
        and _linea_total(p_e3, "119.01", "debe") == 160000
        and _linea_total(p_e3, "201.01", "haber") == 1160000,
        "E3: compra PPD deja Gasto 10,000 + IVA pendiente 1,600 / Proveedores 11,600",
    )
    p_e4 = _buscar(polizas_nov, tipo="pago", rep_uuid=rep_e4)[0]
    revisar(
        p_e4["estado"] == "aprobada" and p_e4["aprobado_por_tipo"] == "sistema"
        and _linea_total(p_e4, "201.01", "debe") == 580000
        and _linea_total(p_e4, "118.01", "debe") == 80000
        and _linea_total(p_e4, "119.01", "haber") == 80000
        and _linea_total(p_e4, "102.01.99", "haber") == 580000
        and p_e4["total_debe_centavos"] == p_e4["total_haber_centavos"] == 660000,
        "E4: REP parcial 5,800 acredita IVA 800 y abona Banco en tránsito 5,800 (sin tocar Banco)",
    )
    saldos_despues = _saldos(ctx)
    delta_transito = (
        saldos_despues.get("102.01.99", {}).get("saldo_centavos", 0)
        - saldos_antes.get("102.01.99", {}).get("saldo_centavos", 0)
    )
    revisar(delta_transito == -580000, "C2/D29: el pago con REP deja Banco en tránsito -5,800")
    revisar(not _buscar(polizas_nov, tipo="pago")[0]["lineas"][0]["cuenta_codigo"].startswith("102.01.0") if False else all(l["cuenta_codigo"] != "102.01" for p in polizas_nov for l in p["lineas"]), "ninguna póliza toca la cuenta Bancos 102.01")

    rep_e5 = "b1000000-0000-4000-8000-000000000002"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_e5, fecha=date(2026, 12, 10),
        rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uuid_e3, "num_parcialidad": 2, "imp_pagado": "5800.00",
                 "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    saldos_antes = _saldos(ctx)
    _generar(ctx, 2026, 12)
    p_e5 = _buscar(_polizas(ctx, anio=2026, mes=12), tipo="pago", rep_uuid=rep_e5)[0]
    revisar(
        p_e5["estado"] == "aprobada" and _linea_total(p_e5, "118.01", "debe") == 80000
        and _linea_total(p_e5, "102.01.99", "haber") == 580000,
        "E5: segundo REP parcial liquida IVA 800 y deja Banco en tránsito -5,800",
    )
    saldos_despues = _saldos(ctx)
    revisar(
        saldos_despues.get("102.01.99", {}).get("saldo_centavos", 0) == -1160000
        and (
            saldos_despues.get("102.01.99", {}).get("saldo_centavos", 0)
            - saldos_antes.get("102.01.99", {}).get("saldo_centavos", 0)
        ) == -580000,
        "después del segundo pago Banco en tránsito acumula -11,600",
    )
    revisar(_comparar(ctx, 2026, 11)["coincide"] is True, "el IVA de las pólizas de noviembre coincide con el Libro")

    print("H7-F2: REP sin estatus, cancelado, duplicado y excedido")
    uuid_rep_sin = "a1000000-0000-4000-8000-000000000004"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_rep_sin, fecha=date(2027, 3, 12),
        emitida=False, subtotal="500.00", iva="80.00", total="580.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
    )
    rep_sin = "b1000000-0000-4000-8000-000000000003"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_sin, fecha=date(2027, 3, 22),
        rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uuid_rep_sin, "num_parcialidad": 1, "imp_pagado": "580.00",
                 "saldo_anterior": "580.00", "saldo_insoluto": "0.00"}],
        estatus=None,
    )
    uuid_rep_canc = "a1000000-0000-4000-8000-000000000005"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_rep_canc, fecha=date(2027, 3, 13),
        emitida=False, subtotal="500.00", iva="80.00", total="580.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
    )
    rep_canc = "b1000000-0000-4000-8000-000000000004"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_canc, fecha=date(2027, 3, 23),
        rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uuid_rep_canc, "num_parcialidad": 1, "imp_pagado": "580.00",
                 "saldo_anterior": "580.00", "saldo_insoluto": "0.00"}],
        estatus="cancelado",
    )
    uuid_rep_dup = "a1000000-0000-4000-8000-000000000006"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_rep_dup, fecha=date(2027, 3, 14),
        emitida=False, subtotal="1000.00", iva="160.00", total="1160.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
    )
    rep_dup_a = "b1000000-0000-4000-8000-000000000005"
    rep_dup_b = "b1000000-0000-4000-8000-000000000006"
    for rep_u, imp in ((rep_dup_a, "580.00"), (rep_dup_b, "580.00")):
        crear_rep(
            dsn, tenant, RFC_POLIZAS, uuid_rep=rep_u, fecha=date(2027, 3, 24),
            rfc_contraparte="PRV010101AB1",
            doctos=[{"uuid_factura": uuid_rep_dup, "num_parcialidad": 1, "imp_pagado": imp,
                     "saldo_anterior": "1160.00", "saldo_insoluto": "580.00"}],
            estatus="vigente",
        )
    uuid_rep_exc = "a1000000-0000-4000-8000-000000000007"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_rep_exc, fecha=date(2027, 3, 15),
        emitida=False, subtotal="1000.00", iva="160.00", total="1160.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
    )
    rep_exc_a = "b1000000-0000-4000-8000-000000000007"
    rep_exc_b = "b1000000-0000-4000-8000-000000000008"
    for num, rep_u, imp, sa, si in (
        (1, rep_exc_a, "1000.00", "1160.00", "160.00"),
        (2, rep_exc_b, "300.00", "160.00", "0.00"),
    ):
        crear_rep(
            dsn, tenant, RFC_POLIZAS, uuid_rep=rep_u, fecha=date(2027, 3, 25),
            rfc_contraparte="PRV010101AB1",
            doctos=[{"uuid_factura": uuid_rep_exc, "num_parcialidad": num, "imp_pagado": imp,
                     "saldo_anterior": sa, "saldo_insoluto": si}],
            estatus="vigente",
        )
    _generar(ctx, 2027, 3)
    polizas = _polizas(ctx, anio=2027, mes=3)
    p_sin = _buscar(polizas, tipo="pago", rep_uuid=rep_sin)[0]
    revisar(p_sin["estado"] == "propuesta" and p_sin["metadata"].get("rep_vigente") is False, "REP sin estatus deja la póliza en propuesta, no se aprueba por sistema")
    revisar(not _buscar(polizas, tipo="pago", rep_uuid=rep_canc), "REP cancelado no genera póliza de pago")
    bloqueos = _bloqueos(ctx, 2027, 3)
    codigos = {b["codigo"] for b in bloqueos}
    revisar("rep_cancelado" in codigos, "REP cancelado queda en bloqueos con motivo")
    revisar("pago_duplicado" in codigos, "dos REP para la misma parcialidad se bloquean como pago duplicado")
    revisar(_buscar(polizas, tipo="pago", factura_uuid=uuid_rep_dup).__len__() == 1, "el pago duplicado no crea una segunda póliza")
    revisar("pago_excede_total" in codigos, "un segundo pago que excede el total se bloquea")
    revisar(_comparar(ctx, 2027, 3)["causado"]["coincide"] is True, "el causado del Libro sigue coincidiendo aun con bloqueos de pagos")

    print("H7-F2: cobro a cliente con REP deja tránsito +11,600 y Clientes 0")
    uuid_e27 = "a1000000-0000-4000-8000-000000000008"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_e27, fecha=date(2026, 11, 21),
        emitida=True, subtotal="10000.00", iva="1600.00", total="11600.00",
        metodo="PPD", forma="99", contraparte_rfc="CLI010101AB1",
    )
    rep_e27 = "b1000000-0000-4000-8000-000000000009"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_e27, fecha=date(2026, 11, 30),
        rfc_contraparte="CLI010101AB1",
        doctos=[{"uuid_factura": uuid_e27, "num_parcialidad": 1, "imp_pagado": "11600.00",
                 "saldo_anterior": "11600.00", "saldo_insoluto": "0.00"}],
        estatus="vigente", cobro=True,
    )
    saldos_antes = _saldos(ctx)
    _generar(ctx, 2026, 11)
    polizas = _polizas(ctx, anio=2026, mes=11)
    p_e27_f = _buscar(polizas, factura_uuid=uuid_e27, tipo="factura")[0]
    p_e27_c = _buscar(polizas, tipo="cobro", rep_uuid=rep_e27)[0]
    revisar(
        p_e27_f["estado"] == "aprobada"
        and _linea_total(p_e27_f, "105.01", "debe") == 1160000
        and _linea_total(p_e27_f, "401-001", "haber") == 1000000
        and _linea_total(p_e27_f, "209.01", "haber") == 160000,
        "venta PPD deja Clientes 11,600 / Ventas 10,000 + IVA no cobrado 1,600",
    )
    revisar(
        p_e27_c["estado"] == "aprobada"
        and _linea_total(p_e27_c, "102.01.99", "debe") == 1160000
        and _linea_total(p_e27_c, "105.01", "haber") == 1160000
        and _linea_total(p_e27_c, "209.01", "debe") == 160000
        and _linea_total(p_e27_c, "208.01", "haber") == 160000
        and p_e27_c["total_debe_centavos"] == p_e27_c["total_haber_centavos"] == 1320000,
        "E27.1: cobro con REP deja Banco en tránsito +11,600, Clientes 0 y reclasifica IVA causado",
    )
    saldos_despues = _saldos(ctx)
    revisar(
        saldos_despues.get("102.01.99", {}).get("saldo_centavos", 0) - saldos_antes.get("102.01.99", {}).get("saldo_centavos", 0) == 1160000,
        "C2/D29: el cobro con REP deja Banco en tránsito +11,600",
    )
    revisar(_comparar(ctx, 2026, 11)["coincide"] is True, "el IVA causado de la venta PPD coincide con el Libro en noviembre")

    print("H7-F2: IVA retenido se acredita en el mes siguiente (C3 / E7-E25)")
    uuid_e24 = "a1000000-0000-4000-8000-000000000009"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_e24, fecha=date(2026, 11, 10),
        emitida=False, subtotal="10000.00", iva="1600.00", ret_iva="1066.67", ret_isr="1000.00",
        total="9533.33", metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
    )
    rep_e25 = "b1000000-0000-4000-8000-000000000010"
    crear_rep(
        dsn, tenant, RFC_POLIZAS, uuid_rep=rep_e25, fecha=date(2026, 11, 26),
        rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uuid_e24, "num_parcialidad": 1, "imp_pagado": "9533.33",
                 "saldo_anterior": "9533.33", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    _generar(ctx, 2026, 11)
    polizas = _polizas(ctx, anio=2026, mes=11)
    p_e24 = _buscar(polizas, factura_uuid=uuid_e24, tipo="factura")[0]
    p_e25 = _buscar(polizas, tipo="pago", rep_uuid=rep_e25)[0]
    revisar(
        _linea_total(p_e24, "601-001", "debe") == 1000000
        and _linea_total(p_e24, "119.01", "debe") == 160000
        and _linea_total(p_e24, "216.10", "haber") == 106667
        and _linea_total(p_e24, "216.04", "haber") == 100000
        and _linea_total(p_e24, "201.01", "haber") == 953333,
        "E24: honorarios PPD con retenciones de IVA 1,066.67 e ISR 1,000; proveedor 9,533.33",
    )
    revisar(
        p_e25["estado"] == "aprobada"
        and _linea_total(p_e25, "201.01", "debe") == 953333
        and _linea_total(p_e25, "118.01", "debe") == 53333
        and _linea_total(p_e25, "119.01", "haber") == 53333
        and _linea_total(p_e25, "102.01.99", "haber") == 953333
        and p_e25["metadata"].get("iva_retenido_diferido_centavos") == 106667
        and p_e25["metadata"].get("iva_retenido_liberacion") == "2026-12",
        "E25: pago en noviembre acredita 533.33 y difiere 1,066.67 a diciembre (C3)",
    )
    _generar(ctx, 2026, 12)
    polizas_dic = _polizas(ctx, anio=2026, mes=12)
    p_ret = _buscar(polizas_dic, tipo="retencion")[0]
    revisar(
        p_ret["estado"] == "aprobada"
        and _linea_total(p_ret, "118.01", "debe") == 106667
        and _linea_total(p_ret, "119.01", "haber") == 106667
        and p_ret["total_debe_centavos"] == p_ret["total_haber_centavos"] == 106667,
        "C3/E7-E25: en diciembre se acredita el IVA retenido pendiente 1,066.67",
    )
    revisar(_comparar(ctx, 2026, 11)["coincide"] is True, "noviembre: 533.33 acreditado + 1,066.67 diferido coincide con el Libro")
    revisar(_comparar(ctx, 2026, 12)["coincide"] is True, "diciembre: el IVA retenido liberado no duplica el acreditamiento contra el Libro")

    print("H7-F2: nota de crédito de mes posterior resta en diciembre (caso 6)")
    uuid_nota = "a1000000-0000-4000-8000-000000000010"
    crear_factura(
        dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_nota, fecha=date(2026, 12, 5),
        emitida=True, tipo="E", subtotal="1000.00", iva="160.00", total="1160.00",
        metodo="PUE", forma="03", contraparte_rfc="CLI010101AB1",
        uuid_relacionado=uuid_e27, listo1=True, listo2=True,
        usuario_id=usuario_fiscal["id"],
    )
    _generar(ctx, 2026, 12)
    polizas_dic = _polizas(ctx, anio=2026, mes=12)
    p_nota = _buscar(polizas_dic, factura_uuid=uuid_nota, tipo="nota")[0]
    revisar(
        p_nota["estado"] == "aprobada"
        and _linea_total(p_nota, "401-001", "debe") == 100000
        and _linea_total(p_nota, "208.01", "debe") == 16000
        and _linea_total(p_nota, "105.01", "haber") == 116000,
        "la nota de crédito de diciembre resta Ventas 1,000 e IVA 160 en diciembre",
    )
    comp_dic = _comparar(ctx, 2026, 12)
    revisar(comp_dic["causado"]["libro_centavos"] == -16000 and comp_dic["causado"]["polizas_centavos"] == -16000 and comp_dic["coincide"] is True, "el causado de diciembre resta -160 y coincide con el Libro")

    print("H7-F2: bloqueos D8-D11 y D16 sin póliza parcial")
    uuid_d8 = "a1000000-0000-4000-8000-000000000011"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_d8, fecha=date(2026, 11, 27), emitida=True, subtotal="1000.00", iva="160.00", total="1160.00", estatus="cancelada", listo1=False, listo2=False)
    uuid_d9 = "a1000000-0000-4000-8000-000000000012"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_d9, fecha=date(2026, 11, 27), emitida=False, subtotal="1000.00", descuento="100.00", iva="160.00", total="1060.00", concepto_importe="1000.00", concepto_descuento="0.00", listo1=False, listo2=False)
    uuid_d10 = "a1000000-0000-4000-8000-000000000013"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_d10, fecha=date(2026, 11, 27), emitida=False, subtotal="1000.00", iva="160.00", ieps="80.00", total="1240.00", concepto_tasa_ieps="0.0800", listo1=False, listo2=False)
    uuid_d11 = "a1000000-0000-4000-8000-000000000014"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_d11, fecha=date(2026, 11, 27), emitida=False, subtotal="0.00", iva="0.00", total="0.00", concepto_importe="0.00", listo1=False, listo2=False)
    uuid_d16 = "a1000000-0000-4000-8000-000000000015"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_d16, fecha=date(2026, 11, 27), emitida=True, subtotal="1000.00", iva="160.00", total="1160.01", listo1=False, listo2=False)
    _generar(ctx, 2026, 11)
    bloqueos = _bloqueos(ctx, 2026, 11)
    bloques_por_uuid = {b["factura_uuid"]: b["codigo"] for b in bloqueos if b.get("factura_uuid")}
    revisar(bloques_por_uuid.get(uuid_d8) == "cancelacion_pendiente_criterio_d8", "D8: factura cancelada queda bloqueada")
    revisar(bloques_por_uuid.get(uuid_d9) == "descuento_global_pendiente_criterio_d9", "D9: descuento global queda bloqueado")
    revisar(bloques_por_uuid.get(uuid_d10) == "ieps_pendiente_criterio_d10", "D10: IEPS queda bloqueado")
    revisar(bloques_por_uuid.get(uuid_d11) == "total_cero_o_factura_propia_pendiente_criterio_d11", "D11: total cero queda bloqueado")
    revisar(bloques_por_uuid.get(uuid_d16) == "redondeo_pendiente_criterio_d16", "D16: descuadre de un centavo queda bloqueado")
    polizas_nov = _polizas(ctx, anio=2026, mes=11)
    revisar(all(not _buscar(polizas_nov, factura_uuid=u) for u in (uuid_d8, uuid_d9, uuid_d10, uuid_d11, uuid_d16)), "los casos bloqueados no generan póliza parcial")

    print("H7-F2: reversa espejo, original aprobada y nueva generación")
    p_orig = _buscar(_polizas(ctx, anio=2026, mes=11), factura_uuid=uuid_e1, tipo="factura")[0]
    r = cl.post(
        f"/api/v1/contabilidad/polizas/{p_orig['id']}/reversar",
        headers=cab(ctx["tok_fiscal"]),
        json={"motivo": "Reversa de prueba por corrección", "fecha": "2026-11-28"},
    )
    revisar(r.status_code == 201 and r.json()["poliza"]["estado"] == "propuesta" and r.json()["poliza"]["tipo"] == "reversa", "se crea la reversa como propuesta")
    p_rev = r.json()["poliza"]
    revisar(
        _linea_total(p_rev, "105.01", "haber") == 1160000
        and _linea_total(p_rev, "401-001", "debe") == 1000000
        and _linea_total(p_rev, "208.01", "debe") == 160000,
        "la reversa invierte cargos y abonos de la póliza original",
    )
    revisar(cl.post(f"/api/v1/contabilidad/polizas/{p_rev['id']}/aprobar", headers=cab(ctx["tok_fiscal"])).status_code == 409, "quien solicitó la reversa no la aprueba")
    r = cl.post(f"/api/v1/contabilidad/polizas/{p_rev['id']}/aprobar", headers=cab(ctx["tok_admin"]))
    revisar(r.status_code == 200 and r.json()["poliza"]["estado"] == "aprobada", "otra persona administradora aprueba la reversa")
    p_orig_despues = cl.get(f"/api/v1/contabilidad/polizas/{p_orig['id']}", headers=cab(ctx["tok_admin"])).json()["poliza"]
    revisar(p_orig_despues["estado"] == "aprobada", "la póliza original sigue aprobada e inmutable tras la reversa")
    _generar(ctx, 2026, 11)
    nuevas = [
        p for p in _buscar(_polizas(ctx, anio=2026, mes=11), factura_uuid=uuid_e1, tipo="factura")
        if p["id"] != p_orig["id"]
    ]
    revisar(len(nuevas) == 1 and nuevas[0]["secuencia"] == 2 and nuevas[0]["estado"] == "aprobada", "tras reversar, el hecho se libera y se registra una nueva generación (secuencia 2)")

    print("H7-F2: confirmación de PUE pendiente y permisos")
    uuid_pue = "a1000000-0000-4000-8000-000000000016"
    crear_factura(dsn, tenant, RFC_POLIZAS, uuid_factura=uuid_pue, fecha=date(2026, 11, 28), emitida=False, subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03", contraparte_rfc="PRV010101AB1", listo1=False, listo2=False)
    r = cl.post(
        "/api/v1/contabilidad/polizas/pue-pendiente/confirmar",
        headers=cab(ctx["tok_captura"]),
        json={"factura_uuid": uuid_pue, "anio": 2026, "mes": 11, "direccion": "pago", "importe": "1160.00", "motivo": "Sigue pendiente de pago"},
    )
    revisar(r.status_code == 403, "un capturista no confirma una PUE pendiente (403)")
    r = cl.post(
        "/api/v1/contabilidad/polizas/pue-pendiente/confirmar",
        headers=cab(ctx["tok_fiscal"]),
        json={"factura_uuid": uuid_pue, "anio": 2026, "mes": 11, "direccion": "pago", "importe": "1160.00", "motivo": "Sigue pendiente de pago"},
    )
    revisar(r.status_code == 200 and r.json()["confirmacion"]["estado"] == "vigente" and r.json()["confirmacion"]["importe"] == "1160.00", "un fiscalista confirma la PUE pendiente con motivo e importe")

    print("H7-F2: base de datos, RLS y permisos")
    with psycopg.connect(dsn) as con:
        for tabla in ("hechos_contables", "polizas", "polizas_lineas", "apertura_saldos", "confirmaciones_pue_pendiente", "polizas_bloqueos"):
            fila = con.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s", (tabla,)
            ).fetchone()
            revisar(bool(fila and fila[0] and fila[1]), f"{tabla} tiene RLS y FORCE ROW LEVEL SECURITY")
    revisiones_bitacora = cl.get("/api/v1/bitacora", headers=cab(ctx["tok_admin"]), params={"limite": 500})
    eventos = {e["evento"] for e in revisiones_bitacora.json()["eventos"]}
    revisar(
        {"contabilidad_catalogo_polizas", "contabilidad_polizas_generadas", "contabilidad_poliza_manual_creada",
         "contabilidad_poliza_aprobada", "contabilidad_poliza_reversa_creada",
         "contabilidad_pue_pendiente_confirmada"} <= eventos,
        "la bitácora registra catálogo, generación, manual, aprobación, reversa y confirmación PUE",
    )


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
        ctx_o4 = preparar_empresa_o4(dsn)
        probar_o4(dsn, ctx_o4)
    finally:
        _limpiar(dsn)
    try:
        ctx = preparar_polizas(dsn)
        probar_polizas(dsn, ctx)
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
