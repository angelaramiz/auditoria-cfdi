"""Pruebas de la corrección del dictamen H7-F2 (P-1 a P-13).

Cada bloque P-n reproduce el criterio de aceptación del dictamen antes de
corregir (rojo) y queda en verde después. Datos sintéticos en PostgreSQL local.

    python engine/pruebas_h7_f2_correccion.py
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid as uuidlib
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []
PREFIJO = "H7F2C"

import pruebas_h7_f2 as base  # noqa: E402


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _nueva(dsn: str) -> dict:
    base._limpiar(dsn)
    return base.preparar_polizas(dsn)


def _cab(ctx: dict, token: str | None = None) -> dict:
    return {"Authorization": f"Bearer {token or ctx['tok_admin']}"}


def _sql(dsn: str, tenant: str, sql: str, params: tuple = ()):
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        cur = con.execute(sql, params)
        filas = cur.fetchall() if cur.description else []
        con.commit()
    return filas


def _factura_id(dsn: str, tenant: str, uuid_factura: str) -> str:
    filas = _sql(dsn, tenant, "SELECT id FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (uuid_factura,))
    return str(filas[0]["id"])


def _set_factura(dsn: str, tenant: str, uuid_factura: str, **campos):
    sets = ", ".join(f"{k} = %s" for k in campos)
    _sql(dsn, tenant, f"UPDATE facturas SET {sets} WHERE lower(uuid_cfdi) = lower(%s)",
         (*[v for v in campos.values()], uuid_factura))


def _set_concepto(dsn: str, tenant: str, uuid_factura: str, **campos):
    sets = ", ".join(f"{k} = %s" for k in campos)
    fid = _factura_id(dsn, tenant, uuid_factura)
    _sql(dsn, tenant, f"UPDATE conceptos SET {sets} WHERE factura_id = %s",
         (*[v for v in campos.values()], fid))


def _set_rep_estatus(dsn: str, tenant: str, uuid_rep: str, estatus: str):
    _sql(dsn, tenant, "UPDATE complementos_pago SET estatus_sat = %s WHERE uuid_rep = %s", (estatus, uuid_rep))


def _manual(ctx: dict, token: str, fecha: str, lineas: list[dict], concepto: str = "Póliza manual de prueba"):
    r = ctx["cliente"].post(
        "/api/v1/contabilidad/polizas/manual", headers=_cab(ctx, token),
        json={"fecha": fecha, "concepto": concepto, "lineas": lineas},
    )
    return r


def _aprobar(ctx: dict, poliza_id: str, token: str | None = None):
    return ctx["cliente"].post(
        f"/api/v1/contabilidad/polizas/{poliza_id}/aprobar",
        headers=_cab(ctx, token or ctx["tok_fiscal"]),
    )


def _reversar(ctx: dict, poliza_id: str, fecha: str | None = None, motivo: str = "Reversa de prueba P",
              token: str | None = None):
    cuerpo = {"motivo": motivo}
    if fecha:
        cuerpo["fecha"] = fecha
    return ctx["cliente"].post(
        f"/api/v1/contabilidad/polizas/{poliza_id}/reversar",
        headers=_cab(ctx, token or ctx["tok_fiscal"]), json=cuerpo,
    )


def _anular(ctx: dict, poliza_id: str, motivo: str = "Anulación de prueba", token: str | None = None):
    return ctx["cliente"].post(
        f"/api/v1/contabilidad/polizas/{poliza_id}/anular",
        headers=_cab(ctx, token or ctx["tok_fiscal"]), json={"motivo": motivo},
    )


def _reversar_y_aprobar(ctx: dict, poliza_id: str, fecha: str | None = None) -> tuple[dict, dict]:
    r = _reversar(ctx, poliza_id, fecha=fecha)
    if r.status_code != 201:
        raise RuntimeError(f"No se creó la reversa: {r.status_code} {r.text[:500]}")
    p = r.json()["poliza"]
    r2 = _aprobar(ctx, p["id"], ctx["tok_admin"])
    if r2.status_code != 200:
        raise RuntimeError(f"No se aprobó la reversa: {r2.status_code} {r2.text[:500]}")
    return r.json(), r2.json()["poliza"]


def _detalle(ctx: dict, poliza_id: str) -> dict:
    r = ctx["cliente"].get(
        f"/api/v1/contabilidad/polizas/{poliza_id}", headers=_cab(ctx, ctx["tok_admin"])
    )
    if r.status_code != 200:
        raise RuntimeError(r.text[:400])
    return r.json()["poliza"]


def _neto_lineas(polizas: list[dict]) -> dict[tuple[str, str], int]:
    neto: dict[tuple[str, str], int] = {}
    for p in polizas:
        for l in p["lineas"]:
            cod = l["cuenta_codigo"]
            neto[(cod, "debe")] = neto.get((cod, "debe"), 0) + int(l["debe_centavos"])
            neto[(cod, "haber")] = neto.get((cod, "haber"), 0) + int(l["haber_centavos"])
    return neto


def _resumen_polizas(polizas: list[dict]) -> dict:
    salida = {}
    for p in polizas:
        clave = (p["tipo"], p.get("factura_uuid"), p.get("rep_uuid") or "")
        lineas = tuple(sorted(
            (l["cuenta_codigo"], int(l["debe_centavos"]), int(l["haber_centavos"]))
            for l in p["lineas"]
        ))
        salida[clave] = lineas
    return salida


def _con_rol(dsn: str, tenant: str, usuario_id: str | None = None, rol: str = "fiscalista"):
    import psycopg
    from psycopg.rows import dict_row

    @contextlib.contextmanager
    def ctx():
        con = psycopg.connect(dsn, row_factory=dict_row)
        try:
            con.execute("SET ROLE rol_app")
            con.execute(
                "SELECT set_config('app.tenant_id', %s, true), set_config('app.rol', %s, true), "
                "set_config('app.usuario_id', %s, true)",
                (tenant, rol, str(usuario_id or "")),
            )
            yield con
        finally:
            con.close()
    return ctx()


def _hilo(fn):
    estado: dict = {}

    def correr():
        try:
            estado["valor"] = fn()
        except Exception as error:  # noqa: BLE001
            estado["error"] = error
        finally:
            estado["listo"] = True

    hilo = threading.Thread(target=correr, daemon=True)
    hilo.start()
    return hilo, estado


# ---------------------------------------------------------------------------
# P-1
# ---------------------------------------------------------------------------

def probar_p1(dsn: str) -> None:
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u0 = "e1000000-0000-4000-8000-000000000001"
    u16 = "e1000000-0000-4000-8000-000000000002"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u0, fecha=date(2026, 11, 5), emitida=False,
        subtotal="1000.00", iva="0.00", total="1000.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", concepto_tasa_iva="0.0000",
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u16, fecha=date(2026, 11, 6), emitida=False,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="PRV010101AB1", usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    comp = base.crear_rep(
        dsn, tenant, rfc, uuid_rep="f1000000-0000-4000-8000-000000000001",
        fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u0, "num_parcialidad": 1, "imp_pagado": "1000.00",
                 "saldo_anterior": "1000.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    try:
        base._generar(ctx, 2026, 11)
    except Exception as error:  # noqa: BLE001
        revisar(False, f"P-1: una compra 0% no impide generar todo el mes ({type(error).__name__}: {error})")
        return
    pols = base._polizas(ctx, anio=2026, mes=11)
    p0 = base._buscar(pols, factura_uuid=u0, tipo="factura")[0]
    p16 = base._buscar(pols, factura_uuid=u16, tipo="factura")[0]
    pago = base._buscar(pols, tipo="pago", documento_ref="f1000000-0000-4000-8000-000000000001")[0]
    revisar(
        p0["cuadra"] and p0["total_debe_centavos"] == p0["total_haber_centavos"] == 100000
        and base._linea_total(p0, "601-001", "debe") == 100000
        and base._linea_total(p0, "201.01", "haber") == 100000
        and base._linea_total(p0, "119.01", "debe") == 0,
        "P-1: compra 0% de 1,000 genera póliza cuadrada sin línea IVA en cero",
    )
    revisar(
        p16["cuadra"] and base._linea_total(p16, "119.01", "debe") == 16000
        and base._linea_total(p16, "201.01", "haber") == 116000,
        "P-1: la compra 16% del mismo mes genera su póliza cuadrada",
    )
    revisar(
        pago["estado"] == "aprobada" and pago["cuadra"]
        and base._linea_total(pago, "201.01", "debe") == 100000
        and base._linea_total(pago, "102.01.99", "haber") == 100000
        and base._linea_total(pago, "118.01", "debe") == 0
        and base._linea_total(pago, "119.01", "haber") == 0,
        "P-1: el pago de la compra 0% carga Proveedores 1,000 y abona tránsito 1,000 sin IVA",
    )
    saldos = base._saldos(ctx, 2026, 11)
    revisar(
        saldos["201.01"]["saldo_centavos"] == -116000
        and saldos["119.01"]["saldo_centavos"] == 16000,
        "P-1: saldos del mes cuadran (Proveedores 1,160 acreedor y 119.01 160)",
    )


# ---------------------------------------------------------------------------
# P-2
# ---------------------------------------------------------------------------

def _conciliar_factura(dsn: str, tenant: str, uuid_factura: str, fecha: date, importe: str) -> None:
    import psycopg

    fid = _factura_id(dsn, tenant, uuid_factura)
    with psycopg.connect(dsn) as con:
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        cuenta = str(uuidlib.uuid4())
        extracto = str(uuidlib.uuid4())
        mov = str(uuidlib.uuid4())
        con.execute(
            "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s,%s,'BBVA','Prueba',%s)",
            (cuenta, tenant, uuidlib.uuid4().hex[:12]),
        )
        con.execute(
            "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
            "VALUES (%s,%s,%s,'e.csv',%s,%s,%s)",
            (extracto, tenant, cuenta, uuidlib.uuid4().hex * 2,
             date(fecha.year, fecha.month, 1), date(fecha.year, fecha.month, 28)),
        )
        con.execute(
            "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, "
            "descripcion, referencia, huella) VALUES (%s,%s,%s,%s,%s,'abono',%s,'MXN','MOV','REF',%s)",
            (mov, tenant, cuenta, extracto, fecha, importe, uuidlib.uuid4().hex * 2),
        )
        con.execute(
            "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, "
            "importe_objetivo, diferencia) VALUES (%s,%s,'factura',%s,'manual',%s,'0.00')",
            (tenant, mov, fid, importe),
        )
        con.commit()


def _escenario_p2(dsn: str, caso: str, orden: str) -> dict:
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    indices = {"venta_ppd": 1, "venta_pue": 2, "compra_ppd": 3, "compra_ppd_pagada": 4}
    uid_f = f"e2000000-0000-4000-8000-{indices[caso]:012d}"
    uid_n = f"e2000000-0000-4000-8001-{indices[caso]:012d}"
    usuario = ctx["usuarios"]["fiscal@h7p.mx"]["id"]

    def crear_rep_si_aplica():
        if caso == "compra_ppd_pagada":
            base.crear_rep(
                dsn, tenant, rfc, uuid_rep="f2000000-0000-4000-8000-000000000001",
                fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
                doctos=[{"uuid_factura": uid_f, "num_parcialidad": 1, "imp_pagado": "11600.00",
                         "saldo_anterior": "11600.00", "saldo_insoluto": "0.00"}],
                estatus="vigente",
            )

    if caso in ("venta_ppd", "venta_pue"):
        base.crear_factura(
            dsn, tenant, rfc, uuid_factura=uid_f, fecha=date(2026, 11, 10), emitida=True,
            subtotal="10000.00", iva="1600.00", total="11600.00",
            metodo="PPD" if caso == "venta_ppd" else "PUE", forma="99" if caso == "venta_ppd" else "03",
            contraparte_rfc="CLI010101AB1", listo1=True, listo2=True, usuario_id=usuario,
        )
        if caso == "venta_pue":
            _conciliar_factura(dsn, tenant, uid_f, date(2026, 11, 20), "11600.00")
    else:
        base.crear_factura(
            dsn, tenant, rfc, uuid_factura=uid_f, fecha=date(2026, 11, 10), emitida=False,
            subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="99",
            contraparte_rfc="PRV010101AB1", listo1=True, listo2=True, usuario_id=usuario,
        )
    fecha_nota = date(2026, 11, 15)
    datos_nota = {
        "dsn": dsn, "tenant_id": tenant, "empresa_rfc": rfc, "uuid_factura": uid_n,
        "fecha": fecha_nota, "emitida": caso.startswith("venta"), "tipo": "E",
        "subtotal": "500.00", "iva": "80.00", "total": "580.00", "metodo": "PUE", "forma": "03",
        "contraparte_rfc": "CLI010101AB1" if caso.startswith("venta") else "PRV010101AB1",
        "uuid_relacionado": uid_f, "listo1": True, "listo2": True, "usuario_id": usuario,
    }
    if orden == "ambos":
        crear_rep_si_aplica()
        base.crear_factura(**datos_nota)
        base._generar(ctx, 2026, 11)
        pols = base._polizas(ctx, anio=2026, mes=11)
    else:
        base._generar(ctx, 2026, 11)  # primero solo la factura (sin nota ni REP)
        crear_rep_si_aplica()
        base.crear_factura(**datos_nota)
        base._generar(ctx, 2026, 11)
        pols = base._polizas(ctx, anio=2026, mes=11)
    return {"ctx": ctx, "pols": pols, "uid_f": uid_f, "uid_n": uid_n}


def probar_p2(dsn: str) -> None:
    for caso in ("venta_ppd", "venta_pue", "compra_ppd", "compra_ppd_pagada"):
        r_ambos = _escenario_p2(dsn, caso, "ambos")
        pols = r_ambos["pols"]
        uid_f, uid_n = r_ambos["uid_f"], r_ambos["uid_n"]
        p_f = base._buscar(pols, factura_uuid=uid_f, tipo="factura")
        p_n = base._buscar(pols, factura_uuid=uid_n, tipo="nota")
        revisar(
            len(p_f) == 1 and len(p_n) == 1
            and p_f[0]["estado"] == "aprobada" and p_n[0]["estado"] == "aprobada",
            f"P-2 ({caso}): con factura y nota del mismo mes entran las dos, no solo la nota",
        )
        if caso == "venta_ppd":
            saldos = base._saldos(r_ambos["ctx"], 2026, 11)
            revisar(
                saldos["105.01"]["saldo_centavos"] == 1102000
                and saldos["209.01"]["saldo_centavos"] == -152000,
                "P-2 (venta PPD): Clientes 11,020.00 y 209.01 1,520.00",
            )
        r_orden = _escenario_p2(dsn, caso, "factura_primero")
        revisar(
            _resumen_polizas(r_ambos["pols"]) == _resumen_polizas(r_orden["pols"]),
            f"P-2 ({caso}): las mismas pólizas en cualquier orden de generación",
        )


# ---------------------------------------------------------------------------
# P-3
# ---------------------------------------------------------------------------

def probar_p3(dsn: str) -> None:
    # Caso 1: factura bloqueada por IEPS (D10), con pago y nota relacionados.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e3000000-0000-4000-8000-000000000001"
    u_nota = "e3000000-0000-4000-8000-000000000002"
    usuario = ctx["usuarios"]["fiscal@h7p.mx"]["id"]
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=False,
        subtotal="1000.00", iva="160.00", ieps="80.00", total="1240.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
        concepto_tasa_ieps="0.0800", listo1=True, listo2=True, usuario_id=usuario,
    )
    rep1 = "f3000000-0000-4000-8000-000000000001"
    base.crear_rep(
        dsn, tenant, rfc, uuid_rep=rep1, fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u_fac, "num_parcialidad": 1, "imp_pagado": "580.00",
                 "saldo_anterior": "1240.00", "saldo_insoluto": "660.00"}],
        estatus="vigente",
    )
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_nota, fecha=date(2026, 11, 15), emitida=False,
        tipo="E", subtotal="500.00", iva="80.00", total="580.00", metodo="PUE", forma="03",
        contraparte_rfc="PRV010101AB1", uuid_relacionado=u_fac,
        listo1=True, listo2=True, usuario_id=usuario,
    )
    base._generar(ctx, 2026, 11)
    pols = base._polizas(ctx, anio=2026, mes=11)
    codigos = {b["origen_tipo"]: b["codigo"] for b in base._bloqueos(ctx, 2026, 11)}
    revisar(
        not base._buscar(pols, factura_uuid=u_fac) and not base._buscar(pols, factura_uuid=u_nota)
        and not base._buscar(pols, tipo="pago", rep_uuid=rep1),
        "P-3 (IEPS D10): sin póliza de factura tampoco entran su pago ni su nota",
    )
    revisar(
        any(b["codigo"] == "factura_sin_poliza_aprobada" for b in base._bloqueos(ctx, 2026, 11)),
        "P-3 (IEPS D10): el pago bloqueado queda con motivo claro",
    )
    saldos = base._saldos(ctx, 2026, 11)
    revisar(
        not saldos or all(c["saldo_centavos"] == 0 for c in saldos.values()),
        "P-3 (IEPS D10): saldos en cero mientras la factura está bloqueada",
    )
    # Resolver IEPS de la factura y regenerar: entran factura, nota y pago.
    _set_factura(dsn, tenant, u_fac, ieps="0.00", total="1160.00")
    _set_concepto(dsn, tenant, u_fac, tasa_ieps="0.0000")
    _sql(dsn, tenant, "UPDATE doctos_pago SET saldo_anterior = '1160.00', saldo_insoluto = '580.00' WHERE uuid_factura = %s", (u_fac,))
    _sql(dsn, tenant, "UPDATE complementos_pago SET monto_total = '580.00' WHERE uuid_rep = %s", (rep1,))
    base._generar(ctx, 2026, 11)
    propuesta = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, tipo="factura")
    if propuesta and propuesta[0]["estado"] == "propuesta":
        _aprobar(ctx, propuesta[0]["id"], ctx["tok_fiscal"])
    base._generar(ctx, 2026, 11)
    pols = base._polizas(ctx, anio=2026, mes=11)
    pagos3 = base._buscar(pols, tipo="pago", rep_uuid=rep1)
    revisar(
        bool(base._buscar(pols, factura_uuid=u_fac, tipo="factura", estado="aprobada"))
        and bool(base._buscar(pols, factura_uuid=u_nota, tipo="nota", estado="aprobada"))
        and len(pagos3) == 1 and pagos3[0]["cuadra"],
        "P-3 (IEPS D10): al resolver la factura entran factura, nota y pago",
    )
    if pagos3 and pagos3[0]["estado"] == "propuesta":
        _aprobar(ctx, pagos3[0]["id"], ctx["tok_fiscal"])
    saldos3 = base._saldos(ctx, 2026, 11)
    revisar(
        saldos3.get("601-001", {}).get("saldo_centavos", 0) != 0
        and saldos3.get("102.01.99", {}).get("saldo_centavos", 0) != 0,
        "P-3 (IEPS D10): aprobado el pago, los saldos ya reflejan factura y pago",
    )

    # Caso 2: cuentas incompletas bloquea factura y pago; al restaurar entran ambos.
    ctx2 = _nueva(dsn)
    tenant2, rfc2 = ctx2["tenant_id"], base.RFC_POLIZAS
    u2 = "e3000000-0000-4000-8000-000000000011"
    rep2 = "f3000000-0000-4000-8000-000000000011"
    base.crear_factura(
        dsn, tenant2, rfc2, uuid_factura=u2, fecha=date(2026, 11, 10), emitida=False,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx2["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant2, rfc2, uuid_rep=rep2, fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u2, "num_parcialidad": 1, "imp_pagado": "1160.00",
                 "saldo_anterior": "1160.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    _sql(dsn, tenant2, "UPDATE cuentas_contables SET es_agrupacion = true WHERE codigo = '119.01'")
    base._generar(ctx2, 2026, 11)
    pols2 = base._polizas(ctx2, anio=2026, mes=11)
    revisar(
        not base._buscar(pols2, factura_uuid=u2) and not base._buscar(pols2, tipo="pago", rep_uuid=rep2),
        "P-3 (cuentas incompletas): factura y pago quedan bloqueados sin pólizas parciales",
    )
    _sql(dsn, tenant2, "UPDATE cuentas_contables SET es_agrupacion = false WHERE codigo = '119.01'")
    base._generar(ctx2, 2026, 11)
    pols2 = base._polizas(ctx2, anio=2026, mes=11)
    revisar(
        bool(base._buscar(pols2, factura_uuid=u2, tipo="factura"))
        and bool(base._buscar(pols2, tipo="pago", rep_uuid=rep2)),
        "P-3 (cuentas incompletas): al resolver la factura entran factura y pago",
    )


# ---------------------------------------------------------------------------
# P-4
# ---------------------------------------------------------------------------

def probar_p4(dsn: str) -> None:
    # Caso A: reversar el pago y volver a generar el mismo REP.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e4000000-0000-4000-8000-000000000001"
    rep_a = "f4000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant, rfc, uuid_rep=rep_a, fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u_fac, "num_parcialidad": 1, "imp_pagado": "11600.00",
                 "saldo_anterior": "11600.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctx, 2026, 11)
    pago = base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago", rep_uuid=rep_a)[0]
    _reversar_y_aprobar(ctx, pago["id"], fecha="2026-11-25")
    base._generar(ctx, 2026, 11)
    pols = base._polizas(ctx, anio=2026, mes=11)
    pagos = [p for p in base._buscar(pols, tipo="pago", rep_uuid=rep_a) if p["id"] != pago["id"]]
    revisar(
        len(pagos) == 1 and pagos[0]["estado"] == "aprobada" and pagos[0]["secuencia"] == 2,
        "P-4: un pago reversado se puede volver a registrar (nueva generación activa)",
    )
    saldos = base._saldos(ctx, 2026, 11)
    revisar(
        saldos["201.01"]["saldo_centavos"] == 0
        and saldos["118.01"]["saldo_centavos"] == 160000
        and base._comparar(ctx, 2026, 11)["coincide"] is True,
        "P-4: con el pago activo Proveedores queda en 0.00 y Libro igual a pólizas",
    )

    # Caso B: REP cancelado, póliza reversada y REP sustituto de la misma parcialidad.
    ctxb = _nueva(dsn)
    tenantb, rfcb = ctxb["tenant_id"], base.RFC_POLIZAS
    u_facb = "e4000000-0000-4000-8000-000000000011"
    rep1 = "f4000000-0000-4000-8000-000000000011"
    rep2 = "f4000000-0000-4000-8000-000000000012"
    base.crear_factura(
        dsn, tenantb, rfcb, uuid_factura=u_facb, fecha=date(2026, 11, 10), emitida=False,
        subtotal="5000.00", iva="800.00", total="5800.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctxb["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenantb, rfcb, uuid_rep=rep1, fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u_facb, "num_parcialidad": 1, "imp_pagado": "5800.00",
                 "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctxb, 2026, 11)
    pago1 = base._buscar(base._polizas(ctxb, anio=2026, mes=11), tipo="pago", rep_uuid=rep1)[0]
    _set_rep_estatus(dsn, tenantb, rep1, "cancelado")
    _reversar_y_aprobar(ctxb, pago1["id"], fecha="2026-11-25")
    base.crear_rep(
        dsn, tenantb, rfcb, uuid_rep=rep2, fecha=date(2026, 11, 26), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u_facb, "num_parcialidad": 1, "imp_pagado": "5800.00",
                 "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctxb, 2026, 11)
    polsb = base._polizas(ctxb, anio=2026, mes=11)
    pago2 = base._buscar(polsb, tipo="pago", rep_uuid=rep2)
    revisar(
        len(pago2) == 1 and pago2[0]["estado"] == "aprobada",
        "P-4: REP sustituto de la misma parcialidad entra tras reversar la póliza anterior",
    )
    saldosb = base._saldos(ctxb, 2026, 11)
    compb = base._comparar(ctxb, 2026, 11)
    revisar(
        saldosb["201.01"]["saldo_centavos"] == 0
        and saldosb["118.01"]["saldo_centavos"] == 80000
        and compb["acreditable"]["coincide"] is True
        and compb["pendiente_pago"]["coincide"] is True
        and compb["acreditable"]["libro_centavos"] == 80000,
        "P-4: tras el sustituto Proveedores queda en 0.00 y Libro igual a pólizas",
    )


# ---------------------------------------------------------------------------
# P-5
# ---------------------------------------------------------------------------

def probar_p5(dsn: str) -> None:
    for caso in ("reversado", "rep_cancelado"):
        ctx = _nueva(dsn)
        tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
        uid_fac = f"e5000000-0000-4000-8000-{1 if caso == 'reversado' else 2:012d}"
        rep = f"f5000000-0000-4000-8000-{1 if caso == 'reversado' else 2:012d}"
        base.crear_factura(
            dsn, tenant, rfc, uuid_factura=uid_fac, fecha=date(2026, 11, 10), emitida=False,
            subtotal="10000.00", iva="1600.00", ret_iva="1066.67", ret_isr="1000.00",
            total="9533.33", metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
            listo1=True, listo2=True, usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
        )
        base.crear_rep(
            dsn, tenant, rfc, uuid_rep=rep, fecha=date(2026, 11, 26), rfc_contraparte="PRV010101AB1",
            doctos=[{"uuid_factura": uid_fac, "num_parcialidad": 1, "imp_pagado": "9533.33",
                     "saldo_anterior": "9533.33", "saldo_insoluto": "0.00"}],
            estatus="vigente",
        )
        base._generar(ctx, 2026, 11)
        pago = base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago", rep_uuid=rep)[0]
        if caso == "reversado":
            _reversar_y_aprobar(ctx, pago["id"], fecha="2026-11-27")
        else:
            _set_rep_estatus(dsn, tenant, rep, "cancelado")
        base._generar(ctx, 2026, 12)
        pols_dic = base._polizas(ctx, anio=2026, mes=12)
        ret = base._buscar(pols_dic, tipo="retencion")
        revisar(
            len(ret) == 0,
            f"P-5 ({caso}): diciembre no libera la retención de 1,066.67 (0 pólizas de retención)",
        )
        comp_dic = base._comparar(ctx, 2026, 12)
        revisar(
            comp_dic["acreditable"]["coincide"] is True
            and comp_dic["acreditable"]["retenido_liberado_centavos"] == 0
            and comp_dic["acreditable"]["polizas_centavos"] == 0,
            f"P-5 ({caso}): diciembre no acredita 1,066.67 ni lo resta como liberado",
        )

    # Retención liberada y luego reversa del pago: aviso y permitir revertir la liberación.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    uid_fac = "e5000000-0000-4000-8000-000000000021"
    rep = "f5000000-0000-4000-8000-000000000021"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=uid_fac, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", ret_iva="1066.67", ret_isr="1000.00",
        total="9533.33", metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
        listo1=True, listo2=True, usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant, rfc, uuid_rep=rep, fecha=date(2026, 11, 26), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": uid_fac, "num_parcialidad": 1, "imp_pagado": "9533.33",
                 "saldo_anterior": "9533.33", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctx, 2026, 11)
    base._generar(ctx, 2026, 12)
    pago = base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago", rep_uuid=rep)[0]
    ret = base._buscar(base._polizas(ctx, anio=2026, mes=12), tipo="retencion")[0]
    _set_rep_estatus(dsn, tenant, rep, "cancelado")
    r = _reversar(ctx, pago["id"], fecha="2026-11-27", motivo="Reversa posterior a la liberación")
    avisos = r.json().get("avisos") if r.status_code == 201 else None
    if avisos is None and r.status_code == 201:
        avisos = (r.json().get("poliza", {}).get("metadata") or {}).get("avisos")
    revisar(
        r.status_code == 201 and any(a.get("codigo") == "retencion_liberada_a_revertir" for a in (avisos or [])),
        "P-5: si la reversa llega después de liberar, se avisa que hay retención liberada por revertir",
    )
    if r.status_code == 201:
        _aprobar(ctx, r.json()["poliza"]["id"], ctx["tok_admin"])
    comp = base._comparar(ctx, 2026, 12)
    revisar(
        comp["coincide"] is False,
        "P-12/P-5: con pago reversado y liberación aún aprobada, diciembre no coincide",
    )
    r = _reversar(ctx, ret["id"], fecha="2026-12-10", motivo="Revertir liberación por pago reversado")
    revisar(r.status_code == 201, "P-5: se permite revertir también la póliza de retención liberada")
    if r.status_code == 201:
        _aprobar(ctx, r.json()["poliza"]["id"], ctx["tok_admin"])
    comp = base._comparar(ctx, 2026, 12)
    revisar(comp["coincide"] is True, "P-5: revertida la liberación, diciembre vuelve a coincidir")


# ---------------------------------------------------------------------------
# P-6
# ---------------------------------------------------------------------------

def _xml_rep_multipago(uuid_rep: str, uuid_factura: str, pagos: list[dict],
                       empresa_rfc: str = base.RFC_POLIZAS, proveedor_rfc: str = "PRV010101AB1") -> bytes:
    total = sum(Decimal(str(p["imp_pagado"])) for p in pagos)
    nodos = []
    for p in pagos:
        nodos.append(
            f'<pago20:Pago FechaPago="{p["fecha"].isoformat()}T12:00:00" FormaDePagoP="{p.get("forma", "03")}" '
            f'MonedaP="MXN" TipoCambioP="1" Monto="{p["imp_pagado"]}">'
            f'<pago20:DoctoRelacionado IdDocumento="{uuid_factura}" MonedaDR="MXN" EquivalenciaDR="1" '
            f'NumParcialidad="{p["num_parcialidad"]}" ImpSaldoAnt="{p["saldo_anterior"]}" '
            f'ImpPagado="{p["imp_pagado"]}" ImpSaldoInsoluto="{p["saldo_insoluto"]}" ObjetoImpDR="02"/>'
            f'</pago20:Pago>'
        )
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:pago20="http://www.sat.gob.mx/Pagos20" Version="4.0" Serie="P" Folio="501" Fecha="{pagos[-1]["fecha"].isoformat()}T13:00:00" NoCertificado="30001000000400002434" Certificado="MIIF0jCCA7qgAwIBAgIUMDAwMDEwMDAwMDA0MDAwMDIzNDQwDQYJKoZIhvcNAQELBQAwggGyMTgwNgYDVQQDDC9BLkMuIGRlbCBTZXJ2aWNpbyBkZSBBZG1pbmlzdHJhY2nDs24gVHJpYnV0YXJpYTE=" SubTotal="0.00" Moneda="MXN" Total="0.00" TipoDeComprobante="P" Exportacion="01" LugarExpedicion="64000" Sello="ZmlybWEgZGUgcHJ1ZWJhIG5vIHZhbGlkYQ==">
  <cfdi:Emisor Rfc="{proveedor_rfc}" Nombre="Proveedor H7" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{empresa_rfc}" Nombre="Empresa H7 Polizas" DomicilioFiscalReceptor="64000" RegimenFiscalReceptor="601" UsoCFDI="CP01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT" Descripcion="Pago" ValorUnitario="0.00" Importe="0.00" ObjetoImp="01"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <pago20:Pagos Version="2.0">
      <pago20:Totales MontoTotalPagos="{total.quantize(Decimal('0.01'))}"/>
      {''.join(nodos)}
    </pago20:Pagos>
    <tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="1.1" UUID="{uuid_rep}" FechaTimbrado="{pagos[-1]["fecha"].isoformat()}T13:01:00" RfcProvCertif="SPR190613I52" SelloCFD="c2VsbG8gZGUgcHJ1ZWJh" NoCertificadoSAT="30001000000400002495" SelloSAT="c2VsbG8gc2F0IGRlIHBydWViYQ=="/>
  </cfdi:Complemento>
</cfdi:Comprobante>
'''
    return xml.encode("utf-8")


def _cargar_xml(dsn: str, tenant: str, contenido: bytes, nombre: str = "rep.xml") -> dict:
    from cargador import cargar
    from ingesta import guardar_lote
    from repositorio import Repositorio

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="h7f2c_xml_"))
    try:
        (tmp / nombre).write_bytes(contenido)
        lote = cargar(str(tmp), tenant_rfc=base.RFC_POLIZAS)
        return guardar_lote(Repositorio(dsn), tenant, lote)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probar_p6(dsn: str) -> None:
    # Caso 1: XML con dos pagos en meses distintos por la carga normal.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e6000000-0000-4000-8000-000000000001"
    rep = "f6000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)  # sólo la factura, antes de que llegue el REP
    xml = _xml_rep_multipago(rep, u_fac, [
        {"fecha": date(2026, 11, 25), "num_parcialidad": 1, "imp_pagado": "5800.00",
         "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
        {"fecha": date(2026, 12, 15), "num_parcialidad": 2, "imp_pagado": "5800.00",
         "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
    ])
    resumen = _cargar_xml(dsn, tenant, xml, "rep_multipago.xml")
    revisar(resumen.get("complementos_guardados") == 1, "P-6: el XML multipago se carga por la carga normal")
    _set_rep_estatus(dsn, tenant, rep, "vigente")
    res_nov = base._generar(ctx, 2026, 11)
    pols_nov = base._polizas(ctx, anio=2026, mes=11)
    pagos_nov = base._buscar(pols_nov, tipo="pago")
    revisar(
        len(pagos_nov) == 0,
        "P-6 (D27): un REP con pagos del 25-nov y 15-dic no genera ninguna póliza de pago en noviembre",
    )
    revisar(
        any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio" for b in base._bloqueos(ctx, 2026, 11)),
        "P-6 (D27): el complemento queda bloqueado con rep_multipago_otro_mes_pendiente_criterio",
    )
    res_dic = base._generar(ctx, 2026, 12)
    revisar(
        len(base._buscar(base._polizas(ctx, anio=2026, mes=12), tipo="pago")) == 0,
        "P-6 (D27): diciembre tampoco genera pólizas del complemento multipago",
    )

    # Caso 2: dos pagos del mismo mes no se bloquean por D27.
    ctx2 = _nueva(dsn)
    tenant2, rfc2 = ctx2["tenant_id"], base.RFC_POLIZAS
    u_fac2 = "e6000000-0000-4000-8000-000000000011"
    rep2 = "f6000000-0000-4000-8000-000000000011"
    base.crear_factura(
        dsn, tenant2, rfc2, uuid_factura=u_fac2, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx2["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    xml2 = _xml_rep_multipago(rep2, u_fac2, [
        {"fecha": date(2026, 11, 10), "num_parcialidad": 1, "imp_pagado": "5800.00",
         "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
        {"fecha": date(2026, 11, 25), "num_parcialidad": 2, "imp_pagado": "5800.00",
         "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
    ])
    _cargar_xml(dsn, tenant2, xml2, "rep_mismo_mes.xml")
    _set_rep_estatus(dsn, tenant2, rep2, "vigente")
    base._generar(ctx2, 2026, 11)
    pagos2 = base._buscar(base._polizas(ctx2, anio=2026, mes=11), tipo="pago")
    revisar(
        len(pagos2) == 2 and all(p["estado"] == "aprobada" for p in pagos2)
        and not any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio"
                    for b in base._bloqueos(ctx2, 2026, 11)),
        "P-6 (D27): dos pagos del mismo mes no se bloquean y generan sus pólizas",
    )

    # Caso 3: complemento ya guardado sin fechas_pago se revisa desde su XML en trabajos.
    ctx3 = _nueva(dsn)
    tenant3, rfc3 = ctx3["tenant_id"], base.RFC_POLIZAS
    u_fac3 = "e6000000-0000-4000-8000-000000000021"
    rep3 = "f6000000-0000-4000-8000-000000000021"
    base.crear_factura(
        dsn, tenant3, rfc3, uuid_factura=u_fac3, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx3["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant3, rfc3, uuid_rep=rep3, fecha=date(2026, 11, 25), rfc_contraparte="PRV010101AB1",
        doctos=[
            {"uuid_factura": u_fac3, "num_parcialidad": 1, "imp_pagado": "5800.00",
             "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
            {"uuid_factura": u_fac3, "num_parcialidad": 2, "imp_pagado": "5800.00",
             "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
        ],
        estatus="vigente", sin_fechas=True,
    )
    xml3 = _xml_rep_multipago(rep3, u_fac3, [
        {"fecha": date(2026, 11, 25), "num_parcialidad": 1, "imp_pagado": "5800.00",
         "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
        {"fecha": date(2026, 12, 15), "num_parcialidad": 2, "imp_pagado": "5800.00",
         "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
    ])
    import almacen

    tmp_arch = pathlib.Path(tempfile.mkdtemp(prefix="h7f2c_arch_"))
    anterior = os.environ.get("AUDITORIA_ARCHIVOS")
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp_arch)
    try:
        trabajo_id = str(uuidlib.uuid4())
        meta = almacen.guardar(tenant3, trabajo_id, "rep_viejo.xml", xml3)
        _sql(
            dsn, tenant3,
            "INSERT INTO trabajos (id, tenant_id, tipo, estado, parametros) "
            "VALUES (%s, %s, 'importacion', 'terminado', %s::jsonb)",
            (str(uuidlib.uuid4()), tenant3,
             json.dumps({"ruta_relativa": meta["ruta_relativa"], "nombre_original": "rep_viejo.xml"})),
        )
        base._generar(ctx3, 2026, 11)
        revisar(
            len(base._buscar(base._polizas(ctx3, anio=2026, mes=11), tipo="pago")) == 0
            and any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio"
                    for b in base._bloqueos(ctx3, 2026, 11)),
            "P-6 (D27): un complemento viejo sin fechas se revisa desde su XML y se bloquea",
        )
    finally:
        if anterior is None:
            os.environ.pop("AUDITORIA_ARCHIVOS", None)
        else:
            os.environ["AUDITORIA_ARCHIVOS"] = anterior
        shutil.rmtree(tmp_arch, ignore_errors=True)


@contextlib.contextmanager
def _archivos_temporales_p6():
    anterior = os.environ.get("AUDITORIA_ARCHIVOS")
    tmp = tempfile.mkdtemp(prefix="h7f2c_p6_")
    os.environ["AUDITORIA_ARCHIVOS"] = tmp
    try:
        yield pathlib.Path(tmp)
    finally:
        if anterior is None:
            os.environ.pop("AUDITORIA_ARCHIVOS", None)
        else:
            os.environ["AUDITORIA_ARCHIVOS"] = anterior
        shutil.rmtree(tmp, ignore_errors=True)


def _zip_con_archivos(archivos: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as paquete:
        for nombre, datos in archivos.items():
            paquete.writestr(nombre, datos)
    return buffer.getvalue()


def _subir_y_procesar_api(dsn: str, ctx: dict, nombre: str, datos: bytes) -> str:
    r = ctx["cliente"].post(
        "/api/v1/archivos",
        headers=_cab(ctx, ctx["tok_fiscal"]),
        files={"archivo": (nombre, datos, "application/octet-stream")},
    )
    if r.status_code != 202:
        raise RuntimeError(f"No se pudo subir {nombre}: {r.status_code} {r.text[:400]}")
    trabajo_id = r.json()["trabajo"]["id"]
    import worker

    procesados = worker.procesar_todos(dsn=dsn, tenant_id=ctx["tenant_id"], limite=25)
    propio = next((p for p in procesados if p["id"] == trabajo_id), None)
    if not propio or propio["estado"] != "terminado":
        raise RuntimeError(f"El worker no terminó {nombre}: {propio}")
    return trabajo_id


def _xml_rep_dos_pagos(uuid_rep: str, uuid_factura: str, primero: date, segundo: date) -> bytes:
    return _xml_rep_multipago(uuid_rep, uuid_factura, [
        {"fecha": primero, "num_parcialidad": 1, "imp_pagado": "5800.00",
         "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
        {"fecha": segundo, "num_parcialidad": 2, "imp_pagado": "5800.00",
         "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
    ])


def _preparar_factura_p6(dsn: str, ctx: dict, uuid_fac: str) -> None:
    base.crear_factura(
        dsn, ctx["tenant_id"], base.RFC_POLIZAS, uuid_factura=uuid_fac,
        fecha=date(2026, 11, 10), emitida=False, subtotal="10000.00", iva="1600.00",
        total="11600.00", metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
        listo1=True, listo2=True, usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)


def _dejar_complemento_legado(dsn: str, tenant: str, uuid_rep: str) -> None:
    _sql(dsn, tenant, "UPDATE complementos_pago SET fechas_pago = NULL WHERE uuid_rep = %s", (uuid_rep,))
    _set_rep_estatus(dsn, tenant, uuid_rep, "vigente")


def probar_p6_aceptacion(dsn: str) -> None:
    import almacen

    with _archivos_temporales_p6():
        # Caso 1: XML dentro de un ZIP subido por la API, complemento legado sin fechas_pago.
        ctx = _nueva(dsn)
        tenant = ctx["tenant_id"]
        u_fac = "e6a00000-0000-4000-8000-000000000001"
        rep = "f6a00000-0000-4000-8000-000000000001"
        _preparar_factura_p6(dsn, ctx, u_fac)
        xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 25), date(2026, 12, 15))
        _subir_y_procesar_api(dsn, ctx, "sat.zip", _zip_con_archivos({"rep.xml": xml}))
        _dejar_complemento_legado(dsn, tenant, rep)
        base._generar(ctx, 2026, 11)
        revisar(
            len(base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")) == 0,
            "P-6 aceptación 1 (ZIP por API): 0 pólizas de pago en noviembre",
        )
        revisar(
            any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio"
                for b in base._bloqueos(ctx, 2026, 11)),
            "P-6 aceptación 1 (ZIP por API): bloqueo D27",
        )

        # Caso 2: el XML existe pero hay 600 cargas posteriores en trabajos.
        ctx = _nueva(dsn)
        tenant = ctx["tenant_id"]
        u_fac = "e6b00000-0000-4000-8000-000000000001"
        rep = "f6b00000-0000-4000-8000-000000000001"
        _preparar_factura_p6(dsn, ctx, u_fac)
        xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 25), date(2026, 12, 15))
        _subir_y_procesar_api(dsn, ctx, "rep_600.xml", xml)
        _dejar_complemento_legado(dsn, tenant, rep)
        _sql(
            dsn, tenant,
            "INSERT INTO trabajos (tenant_id, tipo, estado, parametros, creado_en) "
            "SELECT %s, 'importacion', 'terminado', "
            "jsonb_build_object('ruta_relativa', 'no-existe/' || g || '.xml'), "
            "now() + (g || ' seconds')::interval FROM generate_series(1, 600) AS g",
            (tenant,),
        )
        base._generar(ctx, 2026, 11)
        revisar(
            len(base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")) == 0,
            "P-6 aceptación 2 (600 cargas posteriores): 0 pólizas de pago en noviembre",
        )
        revisar(
            any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio"
                for b in base._bloqueos(ctx, 2026, 11)),
            "P-6 aceptación 2 (600 cargas posteriores): bloqueo D27",
        )

        # Caso 3: el archivo del XML ya no está.
        ctx = _nueva(dsn)
        tenant = ctx["tenant_id"]
        u_fac = "e6c00000-0000-4000-8000-000000000001"
        rep = "f6c00000-0000-4000-8000-000000000001"
        _preparar_factura_p6(dsn, ctx, u_fac)
        xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 25), date(2026, 12, 15))
        trabajo_id = _subir_y_procesar_api(dsn, ctx, "rep_ausente.xml", xml)
        _dejar_complemento_legado(dsn, tenant, rep)
        ruta = _sql(
            dsn, tenant,
            "SELECT parametros->>'ruta_relativa' AS ruta FROM trabajos WHERE id = %s",
            (trabajo_id,),
        )[0]["ruta"]
        almacen.resolver(ruta).unlink()
        base._generar(ctx, 2026, 11)
        revisar(
            len(base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")) == 0,
            "P-6 aceptación 3 (archivo ausente): 0 pólizas de pago en noviembre",
        )
        bloqueo = next(
            (b for b in base._bloqueos(ctx, 2026, 11)
             if b["codigo"] == "rep_fechas_pago_sin_comprobar"), None,
        )
        revisar(
            bloqueo is not None
            and "no se pudieron comprobar las fechas de pago" in bloqueo["motivo"].lower()
            and "vuelve a cargar el xml" in bloqueo["motivo"].lower(),
            "P-6 aceptación 3 (archivo ausente): bloqueo por fechas sin comprobar con motivo claro",
        )
        comparacion = base._comparar(ctx, 2026, 11)
        revisar(
            comparacion["coincide"] is False
            and comparacion.get("estado") != "coincide"
            and comparacion.get("resultado") != "coincide",
            "P-6 aceptación 3 (archivo ausente): la comparación no dice coincide",
        )

        # Caso 4: archivo ausente, aviso de fechas sin comprobar, luego se vuelve a cargar el XML.
        ctx = _nueva(dsn)
        tenant = ctx["tenant_id"]
        u_fac = "e6d00000-0000-4000-8000-000000000001"
        rep = "f6d00000-0000-4000-8000-000000000001"
        _preparar_factura_p6(dsn, ctx, u_fac)
        xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 25), date(2026, 12, 15))
        trabajo_id = _subir_y_procesar_api(dsn, ctx, "rep_vuelve.xml", xml)
        _dejar_complemento_legado(dsn, tenant, rep)
        ruta = _sql(
            dsn, tenant,
            "SELECT parametros->>'ruta_relativa' AS ruta FROM trabajos WHERE id = %s",
            (trabajo_id,),
        )[0]["ruta"]
        almacen.resolver(ruta).unlink()
        base._generar(ctx, 2026, 11)
        revisar(
            any(b["codigo"] == "rep_fechas_pago_sin_comprobar"
                for b in base._bloqueos(ctx, 2026, 11)),
            "P-6 aceptación 4: con el archivo ausente queda el aviso de fechas sin comprobar",
        )
        _subir_y_procesar_api(dsn, ctx, "rep_vuelve_otra_vez.xml", xml)
        _set_rep_estatus(dsn, tenant, rep, "vigente")
        base._generar(ctx, 2026, 11)
        todos = ctx["cliente"].get(
            "/api/v1/contabilidad/polizas/bloqueos",
            params={"anio": 2026, "mes": 11, "estado": "todos"},
            headers=_cab(ctx, ctx["tok_admin"]),
        ).json()["bloqueos"]
        revisar(
            len(base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")) == 0
            and any(b["codigo"] == "rep_fechas_pago_sin_comprobar" and b["estado"] == "resuelto"
                    for b in todos)
            and any(b["codigo"] == "rep_multipago_otro_mes_pendiente_criterio"
                    and b["estado"] == "abierto" for b in todos),
            "P-6 aceptación 4: al recargar el XML se resuelve el aviso anterior y queda D27",
        )

        # Caso 5: ZIP con dos pagos del mismo mes se aprueban sin bloqueo.
        ctx = _nueva(dsn)
        tenant = ctx["tenant_id"]
        u_fac = "e6e00000-0000-4000-8000-000000000001"
        rep = "f6e00000-0000-4000-8000-000000000001"
        _preparar_factura_p6(dsn, ctx, u_fac)
        xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 10), date(2026, 11, 25))
        _subir_y_procesar_api(dsn, ctx, "sat_mismo_mes.zip", _zip_con_archivos({"rep_mes.xml": xml}))
        _dejar_complemento_legado(dsn, tenant, rep)
        base._generar(ctx, 2026, 11)
        pagos = base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")
        bloqueos = base._bloqueos(ctx, 2026, 11)
        revisar(
            len(pagos) == 2 and all(p["estado"] == "aprobada" for p in pagos)
            and not any(b["codigo"] in (
                "rep_multipago_otro_mes_pendiente_criterio",
                "rep_fechas_pago_sin_comprobar",
            ) for b in bloqueos),
            "P-6 aceptación 5 (ZIP mismo mes): se aprueban los dos pagos sin bloqueo",
        )
        fechas = _sql(
            dsn, tenant,
            "SELECT fechas_pago FROM complementos_pago WHERE uuid_rep = %s",
            (rep,),
        )[0]["fechas_pago"]
        revisar(
            isinstance(fechas, list)
            and sorted(str(f)[:10] for f in fechas) == ["2026-11-10", "2026-11-25"],
            "P-6 aceptación 5 (ZIP mismo mes): las fechas se recuperaron del ZIP",
        )

        # Caso 6: el original guardado cambió pero conserva el folio (XML suelto y en ZIP).
        for letra, nombre, envolver in (
            ("1", "rep_cambiado.xml", lambda x: x),
            ("2", "rep_cambiado.zip", lambda x: _zip_con_archivos({"rep.xml": x})),
        ):
            ctx = _nueva(dsn)
            tenant = ctx["tenant_id"]
            u_fac = f"e6f{letra}0000-0000-4000-8000-000000000001"
            rep = f"f6f{letra}0000-0000-4000-8000-000000000001"
            _preparar_factura_p6(dsn, ctx, u_fac)
            datos = envolver(_xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 10), date(2026, 11, 25)))
            trabajo_id = _subir_y_procesar_api(dsn, ctx, nombre, datos)
            _dejar_complemento_legado(dsn, tenant, rep)
            disco = almacen.resolver(_sql(
                dsn, tenant, "SELECT parametros->>'ruta_relativa' AS ruta FROM trabajos WHERE id = %s", (trabajo_id,),
            )[0]["ruta"])
            disco.write_bytes(envolver(_xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 3), date(2026, 11, 4))))
            base._generar(ctx, 2026, 11)
            bloqueo = next((b for b in base._bloqueos(ctx, 2026, 11)
                            if b["codigo"] == "rep_fechas_pago_sin_comprobar"), None)
            guardadas = _sql(dsn, tenant, "SELECT fechas_pago FROM complementos_pago WHERE uuid_rep = %s",
                             (rep,))[0]["fechas_pago"]
            revisar(
                len(base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")) == 0 and not guardadas,
                f"P-6 aceptación 6 ({nombre}): con el original cambiado no hay pólizas ni se guardan sus fechas",
            )
            revisar(
                bloqueo is not None and f"«{nombre}» ya no es el mismo que se recibió" in bloqueo["motivo"],
                f"P-6 aceptación 6 ({nombre}): el bloqueo dice qué archivo cambió",
            )
            disco.write_bytes(datos)
            base._generar(ctx, 2026, 11)
            pagos = base._buscar(base._polizas(ctx, anio=2026, mes=11), tipo="pago")
            guardadas = _sql(dsn, tenant, "SELECT fechas_pago FROM complementos_pago WHERE uuid_rep = %s",
                             (rep,))[0]["fechas_pago"]
            revisar(
                len(pagos) == 2 and not base._bloqueos(ctx, 2026, 11)
                and sorted(str(f)[:10] for f in guardadas or []) == ["2026-11-10", "2026-11-25"],
                f"P-6 aceptación 6 ({nombre}): con el original de vuelta salen las fechas correctas",
            )


# ---------------------------------------------------------------------------
# P-13
# ---------------------------------------------------------------------------

def _zip_cifrado(archivos: dict[str, bytes]) -> bytes:
    datos = bytearray(_zip_con_archivos(archivos))
    for firma, desp in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        pos = 0
        while True:
            pos = datos.find(firma, pos)
            if pos < 0:
                break
            banderas = int.from_bytes(datos[pos + desp:pos + desp + 2], "little") | 0x1
            datos[pos + desp:pos + desp + 2] = banderas.to_bytes(2, "little")
            pos += 4
    return bytes(datos)


def _zip_compresion_no_soportada(archivos: dict[str, bytes]) -> bytes:
    datos = bytearray(_zip_con_archivos(archivos))
    for firma, desp in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        pos = 0
        while True:
            pos = datos.find(firma, pos)
            if pos < 0:
                break
            datos[pos + desp:pos + desp + 2] = (99).to_bytes(2, "little")
            pos += 4
    return bytes(datos)


def _zip_datos_danados(archivos: dict[str, bytes]) -> bytes:
    datos = bytearray(_zip_con_archivos(archivos))
    if datos[:4] != b"PK\x03\x04":
        raise RuntimeError("ZIP de prueba sin encabezado local")
    nombre = int.from_bytes(datos[26:28], "little")
    extra = int.from_bytes(datos[28:30], "little")
    datos[30 + nombre + extra] ^= 0xFF
    return bytes(datos)


def _subir_zip_ilegible_api(dsn: str, ctx: dict, nombre: str, datos: bytes) -> str:
    r = ctx["cliente"].post(
        "/api/v1/archivos",
        headers=_cab(ctx, ctx["tok_fiscal"]),
        files={"archivo": (nombre, datos, "application/zip")},
    )
    if r.status_code != 202:
        raise RuntimeError(f"No se pudo subir {nombre}: {r.status_code} {r.text[:400]}")
    trabajo_id = r.json()["trabajo"]["id"]
    import worker

    procesados = worker.procesar_todos(dsn=dsn, tenant_id=ctx["tenant_id"], limite=25)
    propio = next((p for p in procesados if p["id"] == trabajo_id), None)
    if not propio or propio["estado"] not in ("terminado", "fallido"):
        raise RuntimeError(f"El worker no terminó {nombre}: {propio}")
    return trabajo_id


def _preparar_caso_p13(dsn: str, ctx: dict, numero: int):
    tenant = ctx["tenant_id"]
    u_fac = f"e6f10000-0000-4000-8000-00000000000{numero}"
    u_otra = f"e6f20000-0000-4000-8000-00000000000{numero}"
    rep = f"f6f10000-0000-4000-8000-00000000000{numero}"
    usuario_id = ctx["usuarios"]["fiscal@h7p.mx"]["id"]
    base.crear_factura(
        dsn, tenant, base.RFC_POLIZAS, uuid_factura=u_fac, fecha=date(2026, 11, 10),
        emitida=False, subtotal="10000.00", iva="1600.00", total="11600.00",
        metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=usuario_id,
    )
    base.crear_factura(
        dsn, tenant, base.RFC_POLIZAS, uuid_factura=u_otra, fecha=date(2026, 11, 12),
        emitida=True, subtotal="1000.00", iva="160.00", total="1160.00",
        metodo="PUE", forma="03", contraparte_rfc="CLI010101AB1", listo1=True, listo2=True,
        usuario_id=usuario_id,
    )
    return u_fac, u_otra, rep


def _revisar_caso_p13(dsn: str, ctx: dict, numero: int, etiqueta: str,
                      con_xml_suelto: bool, mal_zip, codigo_bloqueo: str) -> None:
    tenant = ctx["tenant_id"]
    u_fac, u_otra, rep = _preparar_caso_p13(dsn, ctx, numero)
    xml = _xml_rep_dos_pagos(rep, u_fac, date(2026, 11, 25), date(2026, 12, 15))
    if con_xml_suelto:
        _subir_y_procesar_api(dsn, ctx, f"rep_p13_{numero}.xml", xml)
        _dejar_complemento_legado(dsn, tenant, rep)
    else:
        base.crear_rep(
            dsn, tenant, base.RFC_POLIZAS, uuid_rep=rep, fecha=date(2026, 11, 25),
            rfc_contraparte="PRV010101AB1",
            doctos=[
                {"uuid_factura": u_fac, "num_parcialidad": 1, "imp_pagado": "5800.00",
                 "saldo_anterior": "11600.00", "saldo_insoluto": "5800.00"},
                {"uuid_factura": u_fac, "num_parcialidad": 2, "imp_pagado": "5800.00",
                 "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"},
            ],
            estatus="vigente", sin_fechas=True,
        )
    trabajo_zip = _subir_zip_ilegible_api(
        dsn, ctx, f"ilegible_{numero}.zip", mal_zip({"rep_ilegible.xml": xml}),
    )
    _sql(
        dsn, tenant,
        "UPDATE trabajos SET creado_en = now() + interval '5 minutes' WHERE id = %s",
        (trabajo_zip,),
    )
    try:
        base._generar(ctx, 2026, 11)
    except Exception as error:  # noqa: BLE001 - el defecto responde 500
        revisar(
            False,
            f"P-13 caso {numero} ({etiqueta}): generar pólizas responde 200, "
            f"no {type(error).__name__}: {error}",
        )
        return
    polizas = base._polizas(ctx, anio=2026, mes=11)
    pagos = base._buscar(polizas, tipo="pago")
    otra = base._buscar(polizas, factura_uuid=u_otra)
    bloqueos = base._bloqueos(ctx, 2026, 11)
    revisar(
        len(pagos) == 0
        and len(otra) >= 1
        and any(b["codigo"] == codigo_bloqueo for b in bloqueos),
        f"P-13 caso {numero} ({etiqueta}): 200, sin pólizas de pago, "
        f"bloqueo {codigo_bloqueo} y la demás factura del mes con póliza",
    )


def probar_p13_aceptacion(dsn: str) -> None:
    with _archivos_temporales_p6():
        casos = [
            (1, "ZIP con contraseña", _zip_cifrado, True,
             "rep_multipago_otro_mes_pendiente_criterio"),
            (2, "ZIP con compresión no soportada", _zip_compresion_no_soportada, True,
             "rep_multipago_otro_mes_pendiente_criterio"),
            (3, "ZIP con datos dañados", _zip_datos_danados, True,
             "rep_multipago_otro_mes_pendiente_criterio"),
            (4, "complemento solo dentro del ZIP ilegible", _zip_cifrado, False,
             "rep_fechas_pago_sin_comprobar"),
        ]
        for numero, etiqueta, constructor_zip, con_xml_suelto, codigo in casos:
            ctx = _nueva(dsn)
            try:
                _revisar_caso_p13(dsn, ctx, numero, etiqueta, con_xml_suelto, constructor_zip, codigo)
            except Exception as error:  # noqa: BLE001 - una falla no oculta los demás casos
                revisar(
                    False,
                    f"P-13 caso {numero} ({etiqueta}): excepción inesperada "
                    f"{type(error).__name__}: {error}",
                )


# ---------------------------------------------------------------------------
# P-7
# ---------------------------------------------------------------------------

def probar_p7(dsn: str) -> None:
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    usuario = ctx["usuarios"]["fiscal@h7p.mx"]["id"]
    u_fac = "e7000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=False, usuario_id=usuario,
    )
    for _ in range(3):
        base._generar(ctx, 2026, 11)
    propuestas = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, tipo="factura", estado="propuesta")
    revisar(len(propuestas) == 1, "P-7: tres corridas sin segundo LISTO dejan una sola propuesta")
    if len(propuestas) == 1:
        pid = propuestas[0]["id"]
        base._marcar_doble_listo(dsn, tenant, _factura_id(dsn, tenant, u_fac),
                                 {"id": usuario, "email": "fiscal@h7p.mx", "nombre": "Fiscal H7P"},
                                 listo1=False, listo2=True)
        base._generar(ctx, 2026, 11)
        aprobadas = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, tipo="factura", estado="aprobada")
        revisar(
            len(aprobadas) == 1 and aprobadas[0]["id"] == pid and aprobadas[0]["secuencia"] == 1,
            "P-7: al llegar el segundo LISTO se aprueba la misma propuesta existente",
        )
    else:
        revisar(False, "P-7: al llegar el segundo LISTO se aprueba la misma propuesta existente")

    # Pago con REP sin consultar: no se duplica ni se bloquea a sí mismo al quedar vigente.
    ctxb = _nueva(dsn)
    tenantb, rfcb = ctxb["tenant_id"], base.RFC_POLIZAS
    u_facb = "e7000000-0000-4000-8000-000000000011"
    rep = "f7000000-0000-4000-8000-000000000011"
    base.crear_factura(
        dsn, tenantb, rfcb, uuid_factura=u_facb, fecha=date(2026, 11, 10), emitida=False,
        subtotal="5000.00", iva="800.00", total="5800.00", metodo="PPD", forma="99",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctxb["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenantb, rfcb, uuid_rep=rep, fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u_facb, "num_parcialidad": 1, "imp_pagado": "5800.00",
                 "saldo_anterior": "5800.00", "saldo_insoluto": "0.00"}],
        estatus=None,
    )
    base._generar(ctxb, 2026, 11)
    base._generar(ctxb, 2026, 11)
    prop_pago = base._buscar(base._polizas(ctxb, anio=2026, mes=11), tipo="pago", rep_uuid=rep)
    revisar(
        len(prop_pago) == 1 and prop_pago[0]["estado"] == "propuesta",
        "P-7: reintentar un pago con REP sin consultar no duplica ni bloquea la propuesta",
    )
    _set_rep_estatus(dsn, tenantb, rep, "vigente")
    base._generar(ctxb, 2026, 11)
    final = base._buscar(base._polizas(ctxb, anio=2026, mes=11), tipo="pago", rep_uuid=rep)
    revisar(
        len(final) == 1 and final[0]["estado"] == "aprobada" and prop_pago and final[0]["id"] == prop_pago[0]["id"],
        "P-7: al quedar vigente el REP se aprueba la misma propuesta de pago",
    )

    # Anulación con motivo de una propuesta y nueva generación.
    ctxc = _nueva(dsn)
    tenantc, rfcc = ctxc["tenant_id"], base.RFC_POLIZAS
    u_facc = "e7000000-0000-4000-8000-000000000021"
    base.crear_factura(
        dsn, tenantc, rfcc, uuid_factura=u_facc, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=False,
        usuario_id=ctxc["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctxc, 2026, 11)
    prop = base._buscar(base._polizas(ctxc, anio=2026, mes=11), factura_uuid=u_facc, estado="propuesta")[0]
    r = _anular(ctxc, prop["id"], "Propuesta equivocada de prueba")
    revisar(
        r.status_code == 200 and r.json()["poliza"]["estado"] == "anulada"
        and "Propuesta equivocada" in (r.json()["poliza"].get("motivo_anulacion") or ""),
        "P-7: una propuesta se anula con motivo",
    )
    base._generar(ctxc, 2026, 11)
    activas = [p for p in base._buscar(base._polizas(ctxc, anio=2026, mes=11), factura_uuid=u_facc)
               if p["estado"] in ("borrador", "propuesta", "aprobada")]
    revisar(
        len(activas) == 1 and activas[0]["id"] != prop["id"] and activas[0]["secuencia"] == 2,
        "P-7: anulada la propuesta, la siguiente generación crea una nueva activa (secuencia 2)",
    )


# ---------------------------------------------------------------------------
# P-8
# ---------------------------------------------------------------------------

def probar_p8(dsn: str) -> None:
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e8000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=True,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)
    p = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, tipo="factura")[0]
    r_fuera = _reversar(ctx, p["id"], fecha="2026-12-15")
    revisar(r_fuera.status_code in (400, 409), "P-8 (D28): reversa con fecha en otro mes se rechaza")
    r_anterior = _reversar(ctx, p["id"], fecha="2026-11-02")
    revisar(r_anterior.status_code in (400, 409), "P-8 (D28): reversa con fecha anterior al original se rechaza")
    hoy = date.today()
    r_omitida = _reversar(ctx, p["id"], fecha=None)
    if (hoy.year, hoy.month) != (2026, 11):
        revisar(r_omitida.status_code in (400, 409), "P-8 (D28): reversa sin fecha no usa una fecha de otro mes")
    else:
        revisar(r_omitida.status_code == 201, "P-8 (D28): reversa sin fecha dentro del mismo mes se acepta")
    r_ok = _reversar(ctx, p["id"], fecha="2026-11-20")
    revisar(r_ok.status_code == 201 and r_ok.json()["poliza"]["fecha"] == "2026-11-20",
            "P-8 (D28): reversa con fecha dentro del mes del original se acepta")


# ---------------------------------------------------------------------------
# P-9
# ---------------------------------------------------------------------------

def probar_p9(dsn: str) -> None:
    # Caso 1: propuesta con la factura cancelada no se aprueba por una persona.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e9000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=False,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)
    prop = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, estado="propuesta")[0]
    _set_factura(dsn, tenant, u_fac, estatus_sat="cancelada")
    r = _aprobar(ctx, prop["id"], ctx["tok_fiscal"])
    revisar(
        r.status_code == 409 and ("cancelad" in r.text.lower() or "d8" in r.text.lower()),
        "P-9: aprobar una propuesta de factura cancelada responde 409 con motivo D8",
    )

    # Caso 2: factura cancelada después de aprobada: aviso D8 y póliza intacta.
    ctx2 = _nueva(dsn)
    tenant2, rfc2 = ctx2["tenant_id"], base.RFC_POLIZAS
    u_fac2 = "e9000000-0000-4000-8000-000000000011"
    base.crear_factura(
        dsn, tenant2, rfc2, uuid_factura=u_fac2, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=True,
        usuario_id=ctx2["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx2, 2026, 11)
    p = base._buscar(base._polizas(ctx2, anio=2026, mes=11), factura_uuid=u_fac2, tipo="factura")[0]
    antes = _detalle(ctx2, p["id"])
    _set_factura(dsn, tenant2, u_fac2, estatus_sat="cancelada")
    base._generar(ctx2, 2026, 11)
    despues = _detalle(ctx2, p["id"])
    revisar(
        any(b["codigo"] == "cancelacion_pendiente_criterio_d8" for b in base._bloqueos(ctx2, 2026, 11)),
        "P-9: cancelar una factura ya registrada deja aviso D8",
    )
    revisar(
        despues["estado"] == "aprobada"
        and despues["total_debe_centavos"] == antes["total_debe_centavos"]
        and [(l["cuenta_codigo"], l["debe_centavos"], l["haber_centavos"]) for l in despues["lineas"]]
        == [(l["cuenta_codigo"], l["debe_centavos"], l["haber_centavos"]) for l in antes["lineas"]],
        "P-9: la póliza ya aprobada permanece intacta tras la cancelación",
    )


def probar_o40(dsn: str) -> None:
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e0400000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=True,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)
    _set_factura(dsn, tenant, u_fac, estatus_sat="cancelada")
    base._generar(ctx, 2026, 11)
    revisar(
        any(b["codigo"] == "cancelacion_pendiente_criterio_d8" for b in base._bloqueos(ctx, 2026, 11)),
        "O-40: una factura cancelada con póliza aprobada deja aviso D8",
    )
    _set_factura(dsn, tenant, u_fac, estatus_sat="vigente")
    base._generar(ctx, 2026, 11)
    revisar(
        not any(b["codigo"] == "cancelacion_pendiente_criterio_d8" for b in base._bloqueos(ctx, 2026, 11)),
        "O-40: al volver vigente la factura se resuelve el bloqueo D8 anterior",
    )
    comparacion = base._comparar(ctx, 2026, 11)
    revisar(
        comparacion.get("estado") != "con_pendientes" and comparacion["coincide"] is True,
        "O-40: el mes deja de quedar con pendientes por el bloqueo resuelto",
    )


# ---------------------------------------------------------------------------
# P-10
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _cierre_en_curso(dsn: str, tenant: str, anio: int, mes: int):
    import psycopg
    import cierre_mes

    clave = cierre_mes.clave_bloqueo_cierre(tenant, anio, mes)
    con = psycopg.connect(dsn)
    con.execute("SELECT pg_advisory_lock(%s)", (clave,))
    con.execute(
        """
        INSERT INTO cierres_contables
            (tenant_id, periodo_anio, periodo_mes, version, foto, hash, iva_incluido,
             usuario_email, usuario_nombre)
        VALUES (%s, %s, %s, 1, '{}'::jsonb, %s, true, 'cierre@h7p.mx', 'Cierre de prueba')
        ON CONFLICT (tenant_id, periodo_anio, periodo_mes, version) DO NOTHING
        """,
        (tenant, anio, mes, "0" * 64),
    )
    con.execute(
        """
        INSERT INTO cierres_contables_eventos
            (tenant_id, periodo_anio, periodo_mes, version, evento, usuario_email, motivo)
        VALUES (%s, %s, %s, 1, 'cerrado', 'cierre@h7p.mx', 'Cierre en curso de prueba')
        """,
        (tenant, anio, mes),
    )
    con.execute(
        """
        INSERT INTO cierres_contables_estado
            (tenant_id, periodo_anio, periodo_mes, estado, version_actual, version_ultima)
        VALUES (%s, %s, %s, 'cerrado', 1, 1)
        ON CONFLICT (tenant_id, periodo_anio, periodo_mes) DO UPDATE SET
            estado = 'cerrado', version_actual = 1, version_ultima = 1, actualizado_en = now()
        """,
        (tenant, anio, mes),
    )
    con.commit()
    try:
        yield
    finally:
        con.close()


def _reabrir_estado_prueba(dsn: str, tenant: str, anio: int, mes: int) -> None:
    _sql(dsn, tenant, "DELETE FROM cierres_contables_estado WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
         (tenant, anio, mes))
    _sql(dsn, tenant, "DELETE FROM cierres_contables_eventos WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
         (tenant, anio, mes))
    _sql(dsn, tenant, "DELETE FROM cierres_contables WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
         (tenant, anio, mes))


def probar_p10(dsn: str) -> None:
    import polizas_contables
    from contabilidad import ConflictoContable

    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    usuario_fiscal = ctx["usuarios"]["fiscal@h7p.mx"]["id"]
    usuario_admin = ctx["usuarios"]["admin@h7p.mx"]["id"]

    # Aprobación: espera al cierre en curso y luego se rechaza por mes cerrado.
    u_fac = "e10000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=False,
        usuario_id=usuario_fiscal,
    )
    base._generar(ctx, 2026, 11)
    prop = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, estado="propuesta")[0]

    def aprobar_en_hilo():
        with _con_rol(dsn, tenant, usuario_fiscal, "fiscalista") as con:
            polizas_contables.aprobar_poliza(con, tenant, usuario_fiscal, "fiscalista", prop["id"], {})
            con.commit()

    with _cierre_en_curso(dsn, tenant, 2026, 11):
        hilo, estado = _hilo(aprobar_en_hilo)
        time.sleep(0.35)
        revisar(not estado.get("listo"), "P-10 (M3): la aprobación espera mientras el cierre está en curso")
    hilo.join(timeout=8)
    revisar(
        isinstance(estado.get("error"), ConflictoContable)
        and "cerrado" in str(estado.get("error")).lower(),
        "P-10 (M3): liberado el cierre, la aprobación se rechaza por mes cerrado",
    )
    _reabrir_estado_prueba(dsn, tenant, 2026, 11)

    # Alta manual.
    def alta_en_hilo():
        with _con_rol(dsn, tenant, usuario_fiscal, "fiscalista") as con:
            polizas_contables.crear_poliza_manual(con, tenant, usuario_fiscal, {
                "fecha": "2026-11-15", "concepto": "Alta durante cierre",
                "lineas": [
                    {"cuenta_id": ctx["cuentas"]["601-001"]["id"], "debe": "10.00"},
                    {"cuenta_id": ctx["cuentas"]["201.01"]["id"], "haber": "10.00"},
                ],
            })
            con.commit()

    with _cierre_en_curso(dsn, tenant, 2026, 11):
        hilo, estado = _hilo(alta_en_hilo)
        time.sleep(0.35)
        revisar(not estado.get("listo"), "P-10 (M3): el alta de póliza espera al cierre en curso")
    hilo.join(timeout=8)
    revisar(
        isinstance(estado.get("error"), ConflictoContable)
        and "cerrado" in str(estado.get("error")).lower(),
        "P-10 (M3): liberado el cierre, el alta se rechaza por mes cerrado",
    )
    _reabrir_estado_prueba(dsn, tenant, 2026, 11)

    # Generación.
    def generar_en_hilo():
        with _con_rol(dsn, tenant, usuario_fiscal, "fiscalista") as con:
            polizas_contables.generar_polizas(con, tenant, 2026, 11)
            con.commit()

    with _cierre_en_curso(dsn, tenant, 2026, 11):
        hilo, estado = _hilo(generar_en_hilo)
        time.sleep(0.35)
        revisar(not estado.get("listo"), "P-10 (M3): la generación espera al cierre en curso")
    hilo.join(timeout=8)
    revisar(
        isinstance(estado.get("error"), ConflictoContable)
        and "cerrado" in str(estado.get("error")).lower(),
        "P-10 (M3): liberado el cierre, la generación se rechaza por mes cerrado",
    )
    _reabrir_estado_prueba(dsn, tenant, 2026, 11)

    # Reversa: primero una póliza aprobada en noviembre.
    r = _manual(ctx, ctx["tok_admin"], "2026-11-15", [
        {"cuenta_id": ctx["cuentas"]["601-001"]["id"], "debe": "100.00"},
        {"cuenta_id": ctx["cuentas"]["201.01"]["id"], "haber": "100.00"},
    ], "Póliza para reversa con cierre")
    p_manual = r.json()["poliza"]
    _aprobar(ctx, p_manual["id"], ctx["tok_fiscal"])

    def reversa_en_hilo():
        with _con_rol(dsn, tenant, usuario_fiscal, "fiscalista") as con:
            polizas_contables.reversar_poliza(
                con, tenant, usuario_fiscal, p_manual["id"],
                {"fecha": "2026-11-20", "motivo": "Reversa durante cierre"},
            )
            con.commit()

    with _cierre_en_curso(dsn, tenant, 2026, 11):
        hilo, estado = _hilo(reversa_en_hilo)
        time.sleep(0.35)
        revisar(not estado.get("listo"), "P-10 (M3): la reversa espera al cierre en curso")
    hilo.join(timeout=8)
    revisar(
        isinstance(estado.get("error"), ConflictoContable)
        and "cerrado" in str(estado.get("error")).lower(),
        "P-10 (M3): liberado el cierre, la reversa se rechaza por mes cerrado",
    )
    _reabrir_estado_prueba(dsn, tenant, 2026, 11)

    # Varios intentos simultáneos esperan y ninguno queda aprobado fuera del cierre.
    ctx2 = _nueva(dsn)
    tenant2, rfc2 = ctx2["tenant_id"], base.RFC_POLIZAS
    u_fac2 = "e10000000-0000-4000-8000-000000000011"
    base.crear_factura(
        dsn, tenant2, rfc2, uuid_factura=u_fac2, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=False,
        usuario_id=ctx2["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx2, 2026, 11)
    prop2 = base._buscar(base._polizas(ctx2, anio=2026, mes=11), factura_uuid=u_fac2, estado="propuesta")[0]
    intentos = []
    with _cierre_en_curso(dsn, tenant2, 2026, 11):
        for _ in range(20):
            def intento(pid=prop2["id"]):
                with _con_rol(dsn, tenant2, ctx2["usuarios"]["fiscal@h7p.mx"]["id"], "fiscalista") as con:
                    polizas_contables.aprobar_poliza(
                        con, tenant2, ctx2["usuarios"]["fiscal@h7p.mx"]["id"], "fiscalista", pid, {}
                    )
                    con.commit()
            intentos.append(_hilo(intento))
        time.sleep(0.4)
        revisar(all(not e.get("listo") for _, e in intentos),
                "P-10 (M3): 20 intentos simultáneos de aprobación esperan al cierre en curso")
    for hilo, _ in intentos:
        hilo.join(timeout=15)
    revisar(
        all(isinstance(e.get("error"), ConflictoContable) for _, e in intentos),
        "P-10 (M3): liberado el cierre, los 20 intentos simultáneos se rechazan por mes cerrado",
    )
    p2 = _detalle(ctx2, prop2["id"])
    revisar(p2["estado"] == "propuesta", "P-10 (M3): ninguna póliza queda aprobada fuera de la foto del cierre")


# ---------------------------------------------------------------------------
# P-11
# ---------------------------------------------------------------------------

def probar_p11(dsn: str) -> None:
    import psycopg
    from psycopg.rows import dict_row

    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    u_fac = "e11000000-0000-4000-8000-000000000001"
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura=u_fac, fecha=date(2026, 11, 10), emitida=True,
        subtotal="1000.00", iva="160.00", total="1160.00", metodo="PUE", forma="03",
        contraparte_rfc="CLI010101AB1", listo1=True, listo2=True,
        usuario_id=ctx["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base._generar(ctx, 2026, 11)
    aprobada = base._buscar(base._polizas(ctx, anio=2026, mes=11), factura_uuid=u_fac, estado="aprobada")[0]
    r = _manual(ctx, ctx["tok_captura"], "2026-11-15", [
        {"cuenta_id": ctx["cuentas"]["601-001"]["id"], "debe": "50.00"},
        {"cuenta_id": ctx["cuentas"]["201.01"]["id"], "haber": "50.00"},
    ], "Borrador destino para mover línea")
    borrador = r.json()["poliza"]

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        try:
            con.execute(
                "UPDATE polizas_lineas SET poliza_id = %s WHERE poliza_id = %s AND orden = 0",
                (borrador["id"], aprobada["id"]),
            )
            con.rollback()
            revisar(False, "P-11: la base rechaza mover una línea de una póliza aprobada a un borrador")
        except psycopg.errors.CheckViolation:
            con.rollback()
            revisar(True, "P-11: la base rechaza mover una línea de una póliza aprobada a un borrador")
    intacta = _detalle(ctx, aprobada["id"])
    revisar(
        intacta["cuadra"] and intacta["total_debe_centavos"] == intacta["total_haber_centavos"] == 116000
        and len(intacta["lineas"]) == 3,
        "P-11: la póliza aprobada sigue cuadrada y con sus líneas intactas",
    )

    # Borrar una empresa con pólizas aprobadas sigue funcionando.
    with psycopg.connect(dsn, autocommit=True) as con:
        try:
            con.execute("DELETE FROM tenants WHERE id = %s", (tenant,))
            revisar(True, "P-11: borrar una empresa con pólizas aprobadas sigue funcionando")
        except Exception as error:  # noqa: BLE001
            revisar(False, f"P-11: borrar una empresa con pólizas aprobadas falla ({type(error).__name__}: {error})")


# ---------------------------------------------------------------------------
# P-12
# ---------------------------------------------------------------------------

def _comparar_respuesta(ctx: dict, anio: int, mes: int) -> dict:
    return base._comparar(ctx, anio, mes)


def probar_p12(dsn: str) -> None:
    # Caso 1: factura bloqueada por D10 (IEPS) mantiene bloqueo abierto.
    ctx = _nueva(dsn)
    tenant, rfc = ctx["tenant_id"], base.RFC_POLIZAS
    base.crear_factura(
        dsn, tenant, rfc, uuid_factura="e12000000-0000-4000-8000-000000000001",
        fecha=date(2026, 11, 27), emitida=False, subtotal="1000.00", iva="160.00",
        ieps="80.00", total="1240.00", concepto_tasa_ieps="0.0800",
        listo1=False, listo2=False,
    )
    base._generar(ctx, 2026, 11)
    comp = _comparar_respuesta(ctx, 2026, 11)
    motivos = " ".join(str(x) for x in (comp.get("motivos") or [])) + " " + json.dumps(comp, ensure_ascii=False)
    revisar(comp.get("coincide") is False, "P-12 (factura bloqueada): la comparación no dice que coincide")
    revisar(
        any(b.get("codigo") == "ieps_pendiente_criterio_d10" for b in comp.get("bloqueos_abiertos", []))
        and "ieps" in motivos.lower(),
        "P-12 (factura bloqueada): reporta el bloqueo D10 con motivo",
    )

    # Caso 2: póliza manual que mueve 118.01 sin marca de bloque.
    ctx2 = _nueva(dsn)
    tenant2 = ctx2["tenant_id"]
    r = _manual(ctx2, ctx2["tok_admin"], "2026-11-15", [
        {"cuenta_id": ctx2["cuentas"]["118.01"]["id"], "debe": "100.00"},
        {"cuenta_id": ctx2["cuentas"]["201.01"]["id"], "haber": "100.00"},
    ], "Manual que mueve 118.01 sin bloque_iva")
    _aprobar(ctx2, r.json()["poliza"]["id"], ctx2["tok_fiscal"])
    comp = _comparar_respuesta(ctx2, 2026, 11)
    acred = comp.get("acreditable", {})
    motivos = " ".join(str(x) for x in (comp.get("motivos") or []))
    revisar(
        comp.get("coincide") is False and acred.get("polizas_centavos") == 10000
        and "118.01" in motivos and "100.00" in motivos,
        "P-12 (manual 118.01): la comparación por cuenta detecta 100.00 y no coincide",
    )

    # Caso 3: saldos negativos de 119.01 y 209.01.
    ctx3 = _nueva(dsn)
    r = _manual(ctx3, ctx3["tok_admin"], "2026-11-15", [
        {"cuenta_id": ctx3["cuentas"]["209.01"]["id"], "debe": "160.00"},
        {"cuenta_id": ctx3["cuentas"]["601-001"]["id"], "debe": "80.00"},
        {"cuenta_id": ctx3["cuentas"]["105.01"]["id"], "haber": "160.00"},
        {"cuenta_id": ctx3["cuentas"]["119.01"]["id"], "haber": "80.00"},
    ], "Manual con 119.01 y 209.01 negativos")
    _aprobar(ctx3, r.json()["poliza"]["id"], ctx3["tok_fiscal"])
    comp = _comparar_respuesta(ctx3, 2026, 11)
    motivos = " ".join(str(x) for x in (comp.get("motivos") or []))
    revisar(
        comp.get("coincide") is False
        and comp.get("pendiente_cobro", {}).get("saldo_polizas_centavos") == -16000
        and comp.get("pendiente_pago", {}).get("saldo_polizas_centavos") == -8000,
        "P-12 (saldos negativos): detecta 209.01 en -160.00 y 119.01 en -80.00",
    )
    revisar(
        "209.01" in motivos and "160.00" in motivos and "119.01" in motivos and "80.00" in motivos,
        "P-12 (saldos negativos): reporta importe y cuenta negativa en los motivos",
    )

    # Caso 4: pago bloqueado por IVA no acreditable (efectivo > 2,000).
    ctx4 = _nueva(dsn)
    tenant4, rfc4 = ctx4["tenant_id"], base.RFC_POLIZAS
    u4 = "e12000000-0000-4000-8000-000000000041"
    base.crear_factura(
        dsn, tenant4, rfc4, uuid_factura=u4, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", total="11600.00", metodo="PPD", forma="01",
        contraparte_rfc="PRV010101AB1", listo1=True, listo2=True,
        usuario_id=ctx4["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant4, rfc4, uuid_rep="f12000000-0000-4000-8000-000000000041",
        fecha=date(2026, 11, 20), rfc_contraparte="PRV010101AB1", forma="01",
        doctos=[{"uuid_factura": u4, "num_parcialidad": 1, "imp_pagado": "11600.00",
                 "saldo_anterior": "11600.00", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctx4, 2026, 11)
    comp = _comparar_respuesta(ctx4, 2026, 11)
    revisar(
        comp.get("coincide") is False
        and any(b.get("codigo") == "iva_no_acreditable_pendiente_criterio"
                for b in comp.get("bloqueos_abiertos", [])),
        "P-12 (pago no acreditable): la comparación queda con pendientes y no coincide",
    )

    # Caso 5: liberación indebida tras reversar el pago que la originó.
    ctx5 = _nueva(dsn)
    tenant5, rfc5 = ctx5["tenant_id"], base.RFC_POLIZAS
    u5 = "e12000000-0000-4000-8000-000000000051"
    rep5 = "f12000000-0000-4000-8000-000000000051"
    base.crear_factura(
        dsn, tenant5, rfc5, uuid_factura=u5, fecha=date(2026, 11, 10), emitida=False,
        subtotal="10000.00", iva="1600.00", ret_iva="1066.67", ret_isr="1000.00",
        total="9533.33", metodo="PPD", forma="99", contraparte_rfc="PRV010101AB1",
        listo1=True, listo2=True, usuario_id=ctx5["usuarios"]["fiscal@h7p.mx"]["id"],
    )
    base.crear_rep(
        dsn, tenant5, rfc5, uuid_rep=rep5, fecha=date(2026, 11, 26), rfc_contraparte="PRV010101AB1",
        doctos=[{"uuid_factura": u5, "num_parcialidad": 1, "imp_pagado": "9533.33",
                 "saldo_anterior": "9533.33", "saldo_insoluto": "0.00"}],
        estatus="vigente",
    )
    base._generar(ctx5, 2026, 11)
    base._generar(ctx5, 2026, 12)
    pago5 = base._buscar(base._polizas(ctx5, anio=2026, mes=11), tipo="pago", rep_uuid=rep5)[0]
    _reversar_y_aprobar(ctx5, pago5["id"], fecha="2026-11-27")
    comp = _comparar_respuesta(ctx5, 2026, 12)
    revisar(
        comp.get("coincide") is False
        and any("1066.67" in str(x) or "1,066.67" in str(x) for x in (comp.get("motivos") or []))
        or any(abs(x.get("diferencia_centavos", 0)) == 106667 for x in (
            comp.get("acreditable", {}), comp.get("pendiente_pago", {}))),
        "P-12 (liberación indebida): la retención de un pago reversado no dice que coincide",
    )


def main() -> int:
    dsn = base._dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de corrección H7-F2.")
        return 2
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_SERVICIO"] = "contabilidad"
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn}, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    pruebas = [
        ("P-1 compra 0% o exenta", probar_p1),
        ("P-2 factura y nota del mismo mes", probar_p2),
        ("P-3 pago/nota sin póliza de factura", probar_p3),
        ("P-4 pago reversado o sustituido", probar_p4),
        ("P-5 retención de pago reversado o cancelado", probar_p5),
        ("P-6 D27 multipago en meses distintos", probar_p6),
        ("P-6 aceptación del dictamen (ZIP, 600 cargas, ausente y recarga)", probar_p6_aceptacion),
        ("P-13 aceptación del dictamen (ZIP ilegible)", probar_p13_aceptacion),
        ("P-7 propuestas duplicadas y anulación", probar_p7),
        ("P-8 reversa misma fecha/mes (D28)", probar_p8),
        ("P-9 factura cancelada y aviso posterior", probar_p9),
        ("O-40 aviso D8 al volver vigente la factura", probar_o40),
        ("P-10 candado de cierre (M3)", probar_p10),
        ("P-11 líneas de póliza aprobada inmutables", probar_p11),
        ("P-12 comparación con IVA pendiente y bloqueos", probar_p12),
    ]
    try:
        for titulo, funcion in pruebas:
            print(f"\n=== {titulo} ===")
            try:
                funcion(dsn)
            except Exception as error:  # noqa: BLE001
                revisar(False, f"{titulo}: excepción inesperada {type(error).__name__}: {error}")
    finally:
        base._limpiar(dsn)
    if FALLOS:
        print(f"\n{len(FALLOS)} falla(s):")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("\nTodas las pruebas de corrección H7-F2 pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
