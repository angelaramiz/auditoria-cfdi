"""Pruebas de H1-F2: criterios de IVA y REP aprobados por Ángel (27-dic-2026).

Cubre los casos 1, 2, 3, 5, 6, 7 y 8; las dudas A1 a A12; los criterios
REP-1 a REP-5; el tope de efectivo por total de factura (LISR art. 27 fr. III)
en PUE, PPD y REP; combustibles ampliados sin 83101601; la tasa 8% con aviso
de región fronteriza; y el vínculo manual de notas a PPD.

Datos sintéticos en PostgreSQL local. No toca producción.

    python engine/pruebas_iva_h1_f2.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import uuid
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []
HOY = date(2026, 12, 27)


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


def _nuevo() -> str:
    return str(uuid.uuid4())


def _crear_empresa(con, rfc: str) -> str:
    tenant = _nuevo()
    con.execute("INSERT INTO tenants (id, nombre, rfc) VALUES (%s, 'Empresa H1F2', %s)", (tenant, rfc))
    return tenant


def _conceptos(con, tenant: str, factura_id: str, conceptos: list[dict]) -> None:
    for c in conceptos:
        con.execute(
            """
            INSERT INTO conceptos (
                tenant_id, factura_id, clave_prod_serv, clave_unidad, objeto_imp,
                descripcion, cantidad, valor_unitario, descuento, tasa_iva,
                iva_exento, tasa_ieps, importe
            ) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, 0, %s, %s, 0, %s)
            """,
            (
                tenant, factura_id, c.get("clave", "81111500"), "E48", c.get("objeto_imp", "02"),
                c.get("descripcion", "Concepto sintético"), str(c["importe"]),
                str(c.get("tasa_iva", "0.1600")), bool(c.get("iva_exento", False)), str(c["importe"]),
            ),
        )


def _factura(
    con, tenant: str, *, rol: str, rfc_empresa: str, rfc_contraparte: str, fecha: date,
    subtotal: str, iva: str, total: str, tipo: str = "I", metodo: str = "PUE",
    forma: str = "03", descuento: str = "0.00", uuid_relacionado: str | None = None,
    conceptos: list[dict] | None = None, lugar_expedicion: str = "",
) -> tuple[str, str]:
    fid = _nuevo()
    uid = _nuevo()
    if rol == "emitida":
        emisor, receptor = rfc_empresa, rfc_contraparte
        nombre_emisor, nombre_receptor = "Empresa", "Contraparte"
    else:
        emisor, receptor = rfc_contraparte, rfc_empresa
        nombre_emisor, nombre_receptor = "Proveedor", "Empresa"
    con.execute(
        """
        INSERT INTO facturas (
            id, tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
            nombre_receptor, fecha, moneda, tipo_cambio, metodo_pago, forma_pago,
            subtotal, descuento, total, iva_trasladado, estatus_sat,
            uuid_relacionado, lugar_expedicion
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'MXN', 1, %s, %s, %s, %s, %s, %s, 'vigente', %s, %s)
        """,
        (
            fid, tenant, uid, tipo, emisor, nombre_emisor, receptor, nombre_receptor,
            fecha, metodo, forma, subtotal, descuento, total, iva, uuid_relacionado, lugar_expedicion,
        ),
    )
    _conceptos(con, tenant, fid, conceptos or [{"importe": subtotal, "tasa_iva": "0.1600"}])
    return fid, uid


def _conc(con, tenant: str, *, factura_id: str, fecha: date, importe: str, tipo: str = "cargo",
          objetivo: str | None = None, diferencia: str = "0.00",
          extracto_desde: date | None = None, extracto_hasta: date | None = None) -> str:
    cuenta = _nuevo()
    extracto = _nuevo()
    mov = _nuevo()
    con.execute(
        "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', %s)",
        (cuenta, tenant, _nuevo().replace("-", "")[:12]),
    )
    con.execute(
        "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
        "VALUES (%s, %s, %s, 'e.csv', %s, %s, %s)",
        (extracto, tenant, cuenta, uuid.uuid4().hex + uuid.uuid4().hex, extracto_desde or fecha, extracto_hasta or fecha),
    )
    con.execute(
        "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, descripcion, referencia, huella) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'MXN', 'MOV', 'REF', %s)",
        (mov, tenant, cuenta, extracto, fecha, tipo, importe, uuid.uuid4().hex + uuid.uuid4().hex),
    )
    con.execute(
        "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia) "
        "VALUES (%s, %s, 'factura', %s, 'manual', %s, %s)",
        (tenant, mov, factura_id, objetivo or importe, diferencia),
    )
    return mov


def _extracto(con, tenant: str, desde: date, hasta: date) -> str:
    cuenta = _nuevo()
    extracto = _nuevo()
    con.execute(
        "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', %s)",
        (cuenta, tenant, _nuevo().replace("-", "")[:12]),
    )
    con.execute(
        "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
        "VALUES (%s, %s, %s, 'e.csv', %s, %s, %s)",
        (extracto, tenant, cuenta, uuid.uuid4().hex + uuid.uuid4().hex, desde, hasta),
    )
    return extracto


def _pago(
    con, tenant: str, *, uuid_factura: str, fecha: date, importe: str,
    rfc_emisor: str, rfc_receptor: str, forma: str = "03", num: int = 1,
    estatus: str | None = None,
) -> tuple[str, str]:
    cid = _nuevo()
    rep = _nuevo()
    con.execute(
        """
        INSERT INTO complementos_pago (
            id, tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago,
            moneda, tipo_cambio, monto_total, estatus_sat
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'MXN', 1, %s, %s)
        """,
        (cid, tenant, rep, rfc_emisor, rfc_receptor, fecha, forma, importe, estatus),
    )
    con.execute(
        "INSERT INTO doctos_pago (tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia, "
        "num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto) VALUES (%s, %s, %s, 'MXN', 1, %s, %s, %s, 0)",
        (tenant, cid, uuid_factura, num, importe, importe),
    )
    return cid, rep


def _libro(con, tenant: str, anio: int, mes: int, hoy: date = HOY) -> dict:
    import iva

    return iva.libro_iva(con, tenant, anio, mes, hoy=hoy)


def _limpiar(con, rfc: str) -> None:
    con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def _aviso(libro: dict, tipo: str, factura_uuid: str | None = None) -> dict | None:
    return next(
        (a for a in libro.get("avisos", []) if a.get("tipo") == tipo and (factura_uuid is None or a.get("factura_uuid") == factura_uuid)),
        None,
    )


def probar(con, rfc: str, fn) -> None:
    _limpiar(con, rfc)
    try:
        t = _crear_empresa(con, rfc)
        fn(t)
    finally:
        _limpiar(con, rfc)


def probar_con_base() -> None:
    import psycopg
    from psycopg.rows import dict_row

    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL para las pruebas H1-F2")
        FALLOS.append("sin base de datos")
        return
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as con:
        rfc_cli = "CLI240101AA1"
        rfc_prov = "PRO240101AA1"

        # ------------------------------------------------------------ Caso 1
        print("Caso 1: venta PPD cobrada después")
        def caso1(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="2000.00", iva="320.00", total="2320.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=uid, fecha=date(2026, 12, 10), importe="2320.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "320.00",
                    "Caso 1: noviembre no causa y deja 320.00 pendiente de causar")
            revisar(dic["causado"]["total_iva"] == "320.00" and dic["causado"]["total_base"] == "2000.00"
                    and dic["pendiente_causar_iva"] == "0.00",
                    "Caso 1: diciembre causa 320.00 (base 2,000.00) al cobro")
        probar(con, rfc_prov, caso1)

        # ------------------------------------------------------------ Caso 2
        print("Caso 2: venta PPD cobrada en partes (centavos acumulados)")
        def caso2(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="2000.00", iva="320.00", total="2320.00",
                              metodo="PPD", forma="99")
            for fecha, importe in (
                (date(2026, 11, 20), "773.33"),
                (date(2026, 12, 10), "773.33"),
                (date(2027, 1, 10), "773.34"),
            ):
                _pago(con, t, uuid_factura=uid, fecha=fecha, importe=importe,
                      rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            ene = _libro(con, t, 2027, 1)
            revisar(nov["causado"]["total_iva"] == "106.67" and nov["pendiente_causar_iva"] == "213.33",
                    "Caso 2: noviembre causa 106.67 y quedan 213.33 pendientes")
            revisar(dic["causado"]["total_iva"] == "106.66" and dic["pendiente_causar_iva"] == "106.67",
                    "Caso 2: diciembre causa 106.66 y quedan 106.67 pendientes")
            revisar(ene["causado"]["total_iva"] == "106.67" and ene["pendiente_causar_iva"] == "0.00",
                    "Caso 2: enero causa 106.67 y cierra el pendiente")
        probar(con, rfc_prov, caso2)

        # ------------------------------------------------------------ Caso 3
        print("Caso 3: PUE recibida pagada en otro mes")
        def caso3(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 12), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 5), importe="1160.00", tipo="cargo",
                  objetivo="1160.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00",
                    "Caso 3: noviembre no acredita y deja 160.00 pendiente de comprobar pago")
            revisar(dic["acreditable"]["total_iva"] == "160.00" and dic["acreditable"]["total_base"] == "1000.00"
                    and dic["pendiente_pue_iva"] == "0.00",
                    "Caso 3: diciembre acredita 160.00 al mes del pago")
            revisar(_aviso(nov, "pue_pago_otro_mes", uid) is not None,
                    "Caso 3: noviembre avisa que el pago conciliado es de otro mes")
        probar(con, rfc_cli, caso3)

        # ------------------------------------------------------------ Caso 5
        print("Caso 5: nota en noviembre y pago en diciembre")
        def caso5(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                     fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00", total="1160.00",
                     uuid_relacionado=ppd)
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 12, 10), importe="4640.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_ppd_iva"] == "640.00"
                    and len(nov["notas_ppd_aplicadas"]) == 1,
                    "Caso 5: noviembre no acredita y el pendiente baja a 640.00")
            revisar(dic["acreditable"]["total_iva"] == "640.00" and dic["acreditable"]["total_base"] == "4000.00"
                    and dic["pendiente_ppd_iva"] == "0.00",
                    "Caso 5: diciembre acredita 640.00 (base 4,000.00) y cierra pendiente")
        probar(con, rfc_cli, caso5)

        # ------------------------------------------------------------ Caso 6
        print("Caso 6: nota después de haber pagado todo")
        def caso6(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="5800.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                     fecha=date(2026, 12, 5), tipo="E", subtotal="1000.00", iva="160.00", total="1160.00",
                     uuid_relacionado=ppd)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "800.00" and nov["pendiente_ppd_iva"] == "0.00",
                    "Caso 6: noviembre acredita 800.00")
            revisar(dic["acreditable"]["total_iva"] == "-160.00" and dic["acreditable"]["total_base"] == "-1000.00"
                    and dic["pendiente_ppd_iva"] == "0.00",
                    "Caso 6: la nota resta en diciembre -160.00 (base -1,000.00) y no toca noviembre")
        probar(con, rfc_cli, caso6)

        # ------------------------------------------------------------ Caso 7
        print("Caso 7: nota mayor que el saldo después de un pago parcial")
        def caso7(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="4640.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                     fecha=date(2026, 12, 5), tipo="E", subtotal="2000.00", iva="320.00", total="2320.00",
                     uuid_relacionado=ppd)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "640.00" and nov["pendiente_ppd_iva"] == "160.00",
                    "Caso 7: noviembre acredita 640.00 y quedan 160.00 pendientes")
            revisar(dic["acreditable"]["total_iva"] == "-160.00" and dic["acreditable"]["total_base"] == "-1000.00"
                    and dic["pendiente_ppd_iva"] == "0.00",
                    "Caso 7: diciembre resta -160.00 por el excedente de la nota y cierra pendiente")
            acumulado = Decimal(nov["acreditable"]["total_iva"]) + Decimal(dic["acreditable"]["total_iva"])
            revisar(acumulado == Decimal("480.00"), "Caso 7: acumulado neto 480.00")
        probar(con, rfc_cli, caso7)

        # ------------------------------------------------------------ Caso 8
        print("Caso 8: nota emitida sobre venta a crédito sin cobrar")
        def caso8(t):
            _, ppd = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="2000.00", iva="320.00", total="2320.00",
                              metodo="PPD", forma="99")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 11, 15), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=ppd)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "240.00",
                    "Caso 8: noviembre mantiene causado 0.00 y pendiente de causar 240.00")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 12, 10), importe="1740.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            dic = _libro(con, t, 2026, 12)
            revisar(dic["causado"]["total_iva"] == "240.00" and dic["causado"]["total_base"] == "1500.00"
                    and dic["pendiente_causar_iva"] == "0.00",
                    "Caso 8: al cobrar el neto en diciembre se causan 240.00 (base 1,500.00)")
        probar(con, rfc_prov, caso8)

        # ------------------------------------------------------------ A1 / A2
        print("A1 y A2: venta PUE con cobro parcial o excedido en otro mes")
        def a1(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 21), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 15), importe="1000.00", tipo="abono",
                  objetivo="1160.00", diferencia="160.00", extracto_desde=date(2026, 11, 1),
                  extracto_hasta=date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00",
                    "A1: noviembre no causa y deja 160.00 pendientes")
            revisar(dic["causado"]["total_iva"] == "137.93" and dic["causado"]["total_base"] == "862.07"
                    and dic["pendiente_causar_iva"] == "22.07",
                    "A1: diciembre causa 137.93 (base 862.07) y quedan 22.07 pendientes")
        probar(con, rfc_prov, a1)

        def a2(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 21), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 15), importe="1200.00", tipo="abono",
                  objetivo="1160.00", diferencia="-40.00", extracto_desde=date(2026, 11, 1),
                  extracto_hasta=date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            aviso = _aviso(dic, "pue_cobro_excede_total", uid)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00",
                    "A2: noviembre no causa y deja 160.00 pendientes")
            revisar(dic["causado"]["total_iva"] == "160.00" and dic["causado"]["total_base"] == "1000.00"
                    and dic["pendiente_causar_iva"] == "0.00",
                    "A2: diciembre causa 160.00 (base 1,000.00)")
            revisar(aviso is not None and aviso.get("exceso") == "40.00"
                    and aviso.get("base_sugerida") == "34.48" and aviso.get("iva_sugerido") == "5.52",
                    "A2: el exceso de 40.00 queda sin aplicar con aviso de anticipo sugerido")
        probar(con, rfc_prov, a2)

        # ------------------------------------------------------------ A3
        print("A3 y precisión de Ángel: venta PUE sin cobro según banco del mes")
        def a3_banco_sin_cobro(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00",
                    "A3: con extracto del mes y forma bancaria, la PUE sin cobro no se causa")
            aviso = _aviso(nov, "pue_sin_pago_conciliado", uid)
            revisar(aviso is not None and aviso.get("pendiente_causar") is True
                    and "revisar si debió ser PPD" in (aviso.get("mensaje") or ""),
                    "A3: queda aviso de PUE sin cobro y revisar si debió ser PPD")
        probar(con, rfc_prov, a3_banco_sin_cobro)

        def a3_efectivo(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01")
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["pendiente_causar_iva"] == "0.00",
                    "A3: en efectivo se causa en noviembre aunque no haya cobro conciliado")
            revisar(_aviso(nov, "pue_sin_cobro_confirmado", uid) is not None,
                    "A3: el causado en efectivo lleva aviso")
        probar(con, rfc_prov, a3_efectivo)

        def a3_sin_extracto(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            nov = _libro(con, t, 2026, 11)
            aviso = _aviso(nov, "pue_sin_cobro_confirmado", uid)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["pendiente_causar_iva"] == "0.00",
                    "Precisión: venta PUE sin estado de cuenta del mes se causa en el mes de la factura")
            revisar(aviso is not None and "estado de cuenta" in (aviso.get("mensaje") or ""),
                    "Precisión: el aviso explica que falta estado de cuenta del mes")
        probar(con, rfc_prov, a3_sin_extracto)

        def a3_mes_en_curso(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11, hoy=date(2026, 11, 15))
            revisar(nov["causado"]["total_iva"] == "160.00"
                    and _aviso(nov, "pue_sin_cobro_confirmado", uid) is not None,
                    "A3: si el mes aún no termina se causa con aviso")
        probar(con, rfc_prov, a3_mes_en_curso)

        # ------------------------------------------------------------ A4
        print("A4: PUE recibida en efectivo y combustibles")
        def a4_efectivo_menor(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["pendiente_pue_iva"] == "0.00",
                    "A4: PUE recibida en efectivo por 1,160.00 (<= 2,000.00) acredita 160.00")
            revisar(_aviso(nov, "pago_efectivo", uid) is not None, "A4: avisa el pago en efectivo")
        probar(con, rfc_cli, a4_efectivo_menor)

        def a4_efectivo_mayor(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="5000.00", iva="800.00", total="5800.00",
                              forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "0.00"
                    and nov["no_acreditable"]["total_iva"] == "800.00"
                    and nov["no_acreditable"]["total_base"] == "5000.00",
                    "A4: PUE recibida en efectivo por 5,800.00 no es acreditable (800.00) y no queda pendiente")
            revisar(any("mayor a $2,000.00" in (f.get("motivo") or "") for f in nov["no_acreditable"]["filas"]),
                    "A4: la fila no acreditable explica el motivo del tope de efectivo")
        probar(con, rfc_cli, a4_efectivo_mayor)

        def a4_combustible_efectivo(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01",
                              conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600", "clave": "15101505"}])
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["no_acreditable"]["total_iva"] == "160.00",
                    "A4: combustible pagado en efectivo no es acreditable aunque sea <= 2,000.00")
            revisar(any("combustible" in (f.get("motivo") or "").lower() for f in nov["no_acreditable"]["filas"]),
                    "A4: motivo de combustible en efectivo visible")
        probar(con, rfc_cli, a4_combustible_efectivo)

        def combustible_83101601_no_bloquea(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01",
                              conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600", "clave": "83101601"}])
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["no_acreditable"]["total_iva"] == "0.00",
                    "Combustibles: 83101601 queda fuera de la lista y no bloquea el acreditable")
        probar(con, rfc_cli, combustible_83101601_no_bloquea)

        def combustible_banco(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600", "clave": "15101505"}])
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 12), importe="1160.00", tipo="cargo",
                  objetivo="1160.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["no_acreditable"]["total_iva"] == "0.00",
                    "Combustibles: pagado por banco con pago conciliado sí acredita")
        probar(con, rfc_cli, combustible_banco)

        # ------------------------------------------------------------ A5 / A8 / A9
        print("A5, A8 y A9: PUE recibida sin banco, con extracto del mes y pago parcial")
        def a8_extracto_otro_mes(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 12, 1), date(2026, 12, 31))
            nov = _libro(con, t, 2026, 11)
            aviso = _aviso(nov, "pue_sin_pago_conciliado", uid)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00",
                    "A8: un extracto de otro mes no cubre noviembre; la PUE queda pendiente")
            revisar(aviso is not None and aviso.get("motivo_sin_pago") == "sin_estado_de_cuenta",
                    "A8: el aviso dice falta estado de cuenta de noviembre")
        probar(con, rfc_cli, a8_extracto_otro_mes)

        def a8_extracto_mes_sin_pago(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            aviso = _aviso(nov, "pue_sin_pago_conciliado", uid)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00",
                    "A8: con extracto de noviembre y sin pago conciliado, la PUE queda pendiente")
            revisar(aviso is not None and aviso.get("motivo_sin_pago") == "sin_pago_conciliado",
                    "A8: el aviso dice sin pago conciliado al cierre")
        probar(con, rfc_cli, a8_extracto_mes_sin_pago)

        def a9_parcial(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="580.00", tipo="cargo",
                  objetivo="1160.00", diferencia="580.00", extracto_desde=date(2026, 11, 1),
                  extracto_hasta=date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "80.00" and nov["acreditable"]["total_base"] == "500.00"
                    and nov["pendiente_pue_iva"] == "80.00",
                    "A9: PUE pagada a la mitad acredita 80.00 (base 500.00) y deja 80.00 pendientes")
            revisar(_aviso(nov, "pue_pago_parcial", uid) is not None, "A9: aviso de pago parcial en PUE")
        probar(con, rfc_cli, a9_parcial)

        # ------------------------------------------------------------ A7
        print("A7: nota con tasa distinta a la PPD")
        def a7(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="80.00", total="1080.00",
                              metodo="PPD", forma="99", conceptos=[{"importe": "1000.00", "tasa_iva": "0.0800"}])
            _, nota = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                               fecha=date(2026, 11, 15), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                               uuid_relacionado=ppd, conceptos=[{"importe": "500.00", "tasa_iva": "0.1600"}])
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="500.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "-42.96" and nov["pendiente_ppd_iva"] == "42.96",
                    "A7: nota de tasa distinta resta aparte: noviembre -42.96 y pendiente 42.96")
            revisar(nov["notas_ppd_aplicadas"] == [], "A7: la nota no se aplica al saldo de la PPD")
            aviso = _aviso(nov, "nota_ppd_no_aplicada", nota)
            revisar(aviso is not None and aviso.get("motivo_no_aplicacion") == "proporcion_iva_distinta",
                    "A7: aviso de proporción de IVA distinta; pedir sustitución")
        probar(con, rfc_cli, a7)

        # ------------------------------------------------------------ A10
        print("A10: nota y pago el mismo día")
        def a10(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                     fecha=date(2026, 11, 25), tipo="E", subtotal="1000.00", iva="160.00", total="1160.00",
                     uuid_relacionado=ppd)
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="4640.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "640.00" and nov["acreditable"]["total_base"] == "4000.00"
                    and nov["pendiente_ppd_iva"] == "0.00" and len(nov["notas_ppd_aplicadas"]) == 1,
                    "A10: la nota se aplica antes que el pago del mismo día: 640.00 y pendiente 0.00")
        probar(con, rfc_cli, a10)

        # ------------------------------------------------------------ A6 (vínculo manual)
        print("A6: vínculo manual de nota sin relación")
        def a6(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            nota_id, nota_uuid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                          fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                                          total="1160.00", uuid_relacionado=None)
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="4640.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            antes = _libro(con, t, 2026, 11)
            revisar(antes["acreditable"]["total_iva"] == "480.00" and antes["pendiente_ppd_iva"] == "160.00",
                    "A6: sin vínculo la nota no relacionada no se aplica (480.00 y pendiente 160.00)")
            with con.transaction():
                con.execute(
                    "INSERT INTO iva_nota_vinculos (tenant_id, nota_id, factura_id) "
                    "SELECT %s, %s, id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (t, nota_id, t, ppd),
                )
            despues = _libro(con, t, 2026, 11)
            revisar(despues["acreditable"]["total_iva"] == "640.00" and despues["pendiente_ppd_iva"] == "0.00"
                    and len(despues["notas_ppd_aplicadas"]) == 1
                    and despues["notas_ppd_aplicadas"][0].get("vinculo_manual") is True,
                    "A6: al vincularla manualmente se aplica como relacionada: 640.00 y pendiente 0.00")
        probar(con, rfc_cli, a6)

        # ------------------------------------------------------------ A11
        print("A11: nota emitida sobre PUE cobrada en otro mes")
        def a11(t):
            _, pue = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 21), subtotal="1000.00", iva="160.00", total="1160.00",
                              conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}])
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 11, 25), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=pue, conceptos=[{"importe": "500.00", "tasa_iva": "0.1600"}])
            fid = con.execute("SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (t, pue)).fetchone()["id"]
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 15), importe="1160.00", tipo="abono",
                  objetivo="1160.00", extracto_desde=date(2026, 11, 1), extracto_hasta=date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "80.00",
                    "A11: noviembre no causa y queda pendiente el neto de 80.00")
            revisar(dic["causado"]["total_iva"] == "80.00" and dic["causado"]["total_base"] == "500.00"
                    and dic["pendiente_causar_iva"] == "0.00",
                    "A11: diciembre causa 80.00 (base 500.00) tras descontar la nota")
            aviso = _aviso(dic, "pue_cobro_excede_total", pue)
            revisar(aviso is not None and aviso.get("exceso") == "580.00",
                    "A11: el cobro de 1,160.00 excede el neto de 580.00 y avisa el exceso sin aplicarlo")
        probar(con, rfc_prov, a11)

        # ------------------------------------------------------------ A12
        print("A12: cobro anterior a la factura PUE")
        def a12(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 5), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 10, 28), importe="1160.00", tipo="abono",
                  objetivo="1160.00", extracto_desde=date(2026, 10, 1), extracto_hasta=date(2026, 10, 31))
            octu = _libro(con, t, 2026, 10)
            nov = _libro(con, t, 2026, 11)
            revisar(octu["causado"]["total_iva"] == "160.00" and octu["causado"]["total_base"] == "1000.00",
                    "A12: el cobro de octubre causa 160.00 (base 1,000.00) aunque la factura sea de noviembre")
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "0.00",
                    "A12: noviembre no vuelve a causar la factura")
            revisar(_aviso(octu, "cobro_anterior_a_factura", uid) is not None,
                    "A12: aviso informativo de cobro anterior a la factura")
        probar(con, rfc_prov, a12)

        # ------------------------------------------------------------ REP
        print("REP-1, REP-3, REP-4 y REP-5: estatus del complemento de pago")
        def rep_cancelacion(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid, rep_uuid = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            antes = _libro(con, t, 2026, 11)
            revisar(antes["acreditable"]["total_iva"] == "160.00"
                    and _aviso(antes, "rep_estatus_sin_consultar", ppd) is not None,
                    "REP-3: sin consultar estatus se acredita 160.00 y se marca falta consultar")
            con.execute("UPDATE complementos_pago SET estatus_sat = 'cancelado' WHERE id = %s", (cid,))
            cancelado = _libro(con, t, 2026, 11)
            revisar(cancelado["acreditable"]["total_iva"] == "0.00" and cancelado["pendiente_ppd_iva"] == "160.00"
                    and any(r["uuid_rep"] == rep_uuid for r in cancelado.get("reps_excluidos", [])),
                    "REP-1: el REP cancelado deja de acreditar en su mes de pago y vuelve el pendiente 160.00")
            revisar(_aviso(cancelado, "rep_cancelado", ppd) is not None,
                    "REP-1: aviso visible de REP cancelado")
            con.execute("UPDATE complementos_pago SET estatus_sat = 'vigente' WHERE id = %s", (cid,))
            restaurado = _libro(con, t, 2026, 11)
            revisar(restaurado["acreditable"]["total_iva"] == "160.00" and restaurado["pendiente_ppd_iva"] == "0.00",
                    "REP-1: al quedar vigente de nuevo vuelve a acreditar 160.00")
        probar(con, rfc_cli, rep_cancelacion)

        def rep_no_encontrado(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid, rep_uuid = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            con.execute("UPDATE complementos_pago SET estatus_sat = 'no_encontrado' WHERE id = %s", (cid,))
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-01 10:00:00+00')",
                (t, cid, rep_uuid),
            )
            primera = _libro(con, t, 2026, 11)
            revisar(primera["acreditable"]["total_iva"] == "160.00"
                    and _aviso(primera, "rep_no_encontrado_primera", ppd) is not None,
                    "REP-4: primer no encontrado se acredita con alerta")
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-02 10:00:00+00')",
                (t, cid, rep_uuid),
            )
            segunda = _libro(con, t, 2026, 11)
            revisar(segunda["acreditable"]["total_iva"] == "0.00" and segunda["pendiente_ppd_iva"] == "160.00"
                    and _aviso(segunda, "rep_no_encontrado_reiterado", ppd) is not None,
                    "REP-4: segundo no encontrado en otra fecha no acredita y deja pendiente 160.00")
        probar(con, rfc_cli, rep_no_encontrado)

        def rep_sustitucion(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid_orig, rep_orig = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="580.00",
                                       rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, num=1, estatus="vigente")
            cid_sust, rep_sust = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="580.00",
                                       rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, num=2, estatus="cancelado")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "80.00" and libro["pendiente_ppd_iva"] == "80.00"
                    and any(r["uuid_rep"] == rep_sust for r in libro.get("reps_excluidos", []))
                    and all(r["uuid_rep"] != rep_orig for r in libro.get("reps_excluidos", [])),
                    "REP-5: con original vigente y sustituto cancelado cuenta solo el original (80.00)")
            con.execute("UPDATE complementos_pago SET estatus_sat = 'cancelado' WHERE id = %s", (cid_orig,))
            con.execute("UPDATE complementos_pago SET estatus_sat = 'vigente' WHERE id = %s", (cid_sust,))
            libro2 = _libro(con, t, 2026, 11)
            revisar(libro2["acreditable"]["total_iva"] == "80.00" and libro2["pendiente_ppd_iva"] == "80.00",
                    "REP-5: al cancelar el original y quedar vigente el sustituto cuenta el sustituto (80.00)")
        probar(con, rfc_cli, rep_sustitucion)

        # ------------------------------------------------------------ Efectivo PPD/REP
        print("Efectivo en PPD/REP: tope por total de factura")
        def ppd_efectivo_total_mayor(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="10000.00", iva="1600.00", total="11600.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 15), importe="5800.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, forma="01", num=1)
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="5800.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, forma="01", num=2)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["no_acreditable"]["total_iva"] == "1600.00"
                    and nov["pendiente_ppd_iva"] == "0.00",
                    "Efectivo PPD: factura de 11,600.00 pagada en dos parcialidades en efectivo no es acreditable")
            revisar(any("efectivo" in (f.get("motivo") or "").lower() for f in nov["no_acreditable"]["filas"]),
                    "Efectivo PPD: motivo visible en no acreditable")
        probar(con, rfc_cli, ppd_efectivo_total_mayor)

        def ppd_efectivo_menor(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["pendiente_ppd_iva"] == "0.00"
                    and _aviso(nov, "pago_efectivo", ppd) is not None,
                    "Efectivo PPD: factura de 1,160.00 pagada en efectivo sí acredita con aviso")
        probar(con, rfc_cli, ppd_efectivo_menor)

        def ppd_combustible_efectivo(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99",
                              conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600", "clave": "15101514"}])
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["no_acreditable"]["total_iva"] == "160.00",
                    "Efectivo PPD: combustible pagado en efectivo no es acreditable aunque sea <= 2,000.00")
        probar(con, rfc_cli, ppd_combustible_efectivo)

        # ------------------------------------------------------------ Tasa 8%
        print("Caso 12: tasa 8% de región fronteriza con aviso")
        def tasa8_no_comprobada(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 15), subtotal="1000.00", iva="80.00", total="1080.00",
                                lugar_expedicion="64000",
                                conceptos=[{"importe": "1000.00", "tasa_iva": "0.0800"}])
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 15), importe="1080.00", tipo="cargo",
                  objetivo="1080.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "80.00" and nov["acreditable"]["total_base"] == "1000.00",
                    "Caso 12: acredita los 80.00 del CFDI sin recalcular a 16%")
            aviso = _aviso(nov, "tasa_8_sin_comprobar", uid)
            revisar(aviso is not None and "8%" in (aviso.get("mensaje") or ""),
                    "Caso 12: si no se comprueba región fronteriza, acredita con aviso")
        probar(con, rfc_cli, tasa8_no_comprobada)

        def tasa8_comprobada(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 15), subtotal="1000.00", iva="80.00", total="1080.00",
                                lugar_expedicion="22000",
                                conceptos=[{"importe": "1000.00", "tasa_iva": "0.0800"}])
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 15), importe="1080.00", tipo="cargo",
                  objetivo="1080.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "80.00"
                    and _aviso(nov, "tasa_8_sin_comprobar", uid) is None,
                    "Caso 12: con lugar de expedición de Tijuana y vigencia comprobada no hay aviso")
        probar(con, rfc_cli, tasa8_comprobada)

        def tasa8_emitida(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 15), subtotal="1000.00", iva="80.00", total="1080.00",
                              forma="01", lugar_expedicion="22000",
                              conceptos=[{"importe": "1000.00", "tasa_iva": "0.0800"}])
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "80.00"
                    and _aviso(nov, "tasa_8_sin_comprobar", uid) is not None,
                    "Caso 12: en venta, la empresa emisora lleva aviso de tasa 8% por el aviso de estímulo")
        probar(con, rfc_prov, tasa8_emitida)


        # --------------------------------------------------- Mes cerrado y complementaria
        print("Mes cerrado con regla vieja: diferencia visible y complementaria sin contar dos veces")
        def mes_cerrado(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 5), importe="1160.00", tipo="cargo",
                  objetivo="1160.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00"
                    and dic["acreditable"]["total_iva"] == "160.00",
                    "mes cerrado: la regla nueva deja noviembre en 0.00 pendiente y diciembre acredita 160.00")
            # Foto del mes cerrado con la regla vieja: noviembre ya declaró 160.00 acreditados.
            snapshot = {
                "acreditable": {
                    "total_base": "1000.00", "total_iva": "160.00",
                    "por_tasa": {"16%": {"base": "1000.00", "iva": "160.00", "facturas": 1, "filas": 1}},
                    "filas": [],
                },
                "causado": {"total_base": "0.00", "total_iva": "0.00", "por_tasa": {}, "filas": []},
                "no_acreditable": {"total_base": "0.00", "total_iva": "0.00", "por_tasa": {}, "filas": []},
                "pendiente_ppd_iva": "0.00", "pendiente_pue_iva": "0.00", "pendiente_causar_iva": "0.00",
            }
            import cierre_mes
            diferencias, avisos = cierre_mes._diferencias_iva(snapshot, nov)
            cambio = next((d for d in diferencias if d.get("bloque") == "acreditable"
                           and d.get("campo") == "total_iva"), None)
            revisar(cambio is not None and cambio.get("antes") == "160.00" and cambio.get("ahora") == "0.00"
                    and bool(avisos),
                    "mes cerrado: la diferencia de noviembre queda visible (antes 160.00, ahora 0.00) para complementaria")
            complementaria_nov = Decimal(cambio["ahora"]) - Decimal(cambio["antes"])
            total_con_complementaria = Decimal("160.00") + complementaria_nov + Decimal(dic["acreditable"]["total_iva"])
            revisar(total_con_complementaria == Decimal("160.00"),
                    "mes cerrado: declarado 160.00 + complementaria de noviembre (-160.00) + diciembre (160.00) = 160.00, sin doble conteo")
        probar(con, rfc_cli, mes_cerrado)


        # --------------------------------------------------- Dictamen H1-F2: H-1 a H-5 y REP-2
        print("H-1: venta PUE sin cobro conciliado con nota de crédito sigue causando IVA")
        def h1_efectivo_nota_mismo_mes(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 11, 20), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=uid)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "80.00" and nov["pendiente_causar_iva"] == "0.00",
                    "H-1: efectivo 1,160 + nota 580 mismo mes causa 80.00 y no deja pendiente")
            revisar(_aviso(nov, "pue_sin_cobro_confirmado", uid) is not None,
                    "H-1: el efectivo con nota conserva el aviso pue_sin_cobro_confirmado")
        probar(con, rfc_prov, h1_efectivo_nota_mismo_mes)

        def h1_efectivo_nota_otro_mes(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              forma="01")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 12, 5), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=uid)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["causado"]["total_iva"] == "160.00",
                    "H-1: efectivo 1,160 en noviembre causa 160.00")
            revisar(dic["causado"]["total_iva"] == "-80.00",
                    "H-1: la nota 580 en diciembre resta -80.00 en diciembre")
        probar(con, rfc_prov, h1_efectivo_nota_otro_mes)

        def h1_transferencia_nota(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 11, 20), tipo="E", subtotal="100.00", iva="16.00", total="116.00",
                     uuid_relacionado=uid)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "144.00" and nov["pendiente_causar_iva"] == "0.00",
                    "H-1: transferencia sin estado de cuenta y nota 116 causa 144.00")
            revisar(_aviso(nov, "pue_sin_cobro_confirmado", uid) is not None,
                    "H-1: la transferencia sin estado de cuenta con nota conserva el aviso pue_sin_cobro_confirmado")
        probar(con, rfc_prov, h1_transferencia_nota)

        print("H-2: cobertura real del mes por extractos")
        def h2_extracto_toca_un_solo_dia(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 10, 25), date(2026, 11, 1))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["pendiente_causar_iva"] == "0.00",
                    "H-2: extracto 25-oct a 1-nov no cubre la venta del 22-nov; se causa 160.00")
            aviso = _aviso(nov, "pue_sin_cobro_confirmado", uid)
            revisar(aviso is not None and "estado de cuenta" in (aviso.get("mensaje") or ""),
                    "H-2: el aviso explica que falta estado de cuenta del mes")
        probar(con, rfc_prov, h2_extracto_toca_un_solo_dia)

        def h2_extracto_movimientos_3_27(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 11, 3), date(2026, 11, 27))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00"
                    and _aviso(nov, "pue_sin_pago_conciliado", uid) is not None
                    and _aviso(nov, "pue_sin_cobro_confirmado", uid) is None,
                    "H-2: extracto de noviembre con movimientos del 3 al 27 cubre noviembre")
        probar(con, rfc_prov, h2_extracto_movimientos_3_27)

        def h2_dos_extractos_quincena(t):
            _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                              fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 11, 1), date(2026, 11, 15))
            _extracto(con, t, date(2026, 11, 16), date(2026, 11, 30))
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00"
                    and _aviso(nov, "pue_sin_pago_conciliado", uid) is not None,
                    "H-2: dos extractos por quincena cubren noviembre")
        probar(con, rfc_prov, h2_dos_extractos_quincena)

        def h2_recibida_sin_cobertura(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00")
            _extracto(con, t, date(2026, 10, 25), date(2026, 11, 1))
            nov = _libro(con, t, 2026, 11)
            aviso = _aviso(nov, "pue_sin_pago_conciliado", uid)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00"
                    and aviso is not None and aviso.get("motivo_sin_pago") == "sin_estado_de_cuenta",
                    "H-2: PUE recibida con extracto que solo toca noviembre queda sin estado de cuenta")
        probar(con, rfc_cli, h2_recibida_sin_cobertura)

        print("H-2 (dictamen): orillas y huecos de máximo 5 días en la unión de extractos")
        def h2_criterio(extractos, *,
                        cubre: bool, anio: int = 2026, mes: int = 11,
                        fecha_venta: date = date(2026, 11, 22)):
            def caso(t):
                _, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                  fecha=fecha_venta, subtotal="1000.00", iva="160.00", total="1160.00")
                for desde, hasta in extractos:
                    _extracto(con, t, desde, hasta)
                libro = _libro(con, t, anio, mes)
                if cubre:
                    revisar(libro["causado"]["total_iva"] == "0.00"
                            and libro["pendiente_causar_iva"] == "160.00"
                            and _aviso(libro, "pue_sin_pago_conciliado", uid) is not None
                            and _aviso(libro, "pue_sin_cobro_confirmado", uid) is None,
                            f"H-2 criterio: {extractos} cubre el mes y deja 160.00 pendientes")
                else:
                    aviso = _aviso(libro, "pue_sin_cobro_confirmado", uid)
                    revisar(libro["causado"]["total_iva"] == "160.00"
                            and libro["pendiente_causar_iva"] == "0.00"
                            and aviso is not None
                            and "estado de cuenta" in (aviso.get("mensaje") or "")
                            and _aviso(libro, "pue_sin_pago_conciliado", uid) is None,
                            f"H-2 criterio: {extractos} no cubre el mes y causa 160.00 con aviso")
            return caso

        probar(con, rfc_prov, h2_criterio([(date(2026, 11, 1), date(2026, 11, 15))], cubre=False))
        probar(con, rfc_prov, h2_criterio([(date(2026, 11, 16), date(2026, 11, 30))], cubre=False))
        probar(con, rfc_prov, h2_criterio([(date(2026, 11, 6), date(2026, 11, 25))], cubre=True))
        probar(con, rfc_prov, h2_criterio([(date(2026, 11, 7), date(2026, 11, 30))], cubre=False))
        probar(con, rfc_prov, h2_criterio([(date(2026, 11, 1), date(2026, 11, 24))], cubre=False))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 11, 1), date(2026, 11, 10)), (date(2026, 11, 16), date(2026, 11, 30))],
            cubre=True,
        ))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 11, 1), date(2026, 11, 10)), (date(2026, 11, 17), date(2026, 11, 30))],
            cubre=False,
        ))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 2, 1), date(2026, 2, 23))], cubre=True, anio=2026, mes=2,
            fecha_venta=date(2026, 2, 20),
        ))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 2, 1), date(2026, 2, 22))], cubre=False, anio=2026, mes=2,
            fecha_venta=date(2026, 2, 20),
        ))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 2, 1), date(2026, 2, 10)), (date(2026, 2, 16), date(2026, 2, 28))],
            cubre=True, anio=2026, mes=2, fecha_venta=date(2026, 2, 20),
        ))
        probar(con, rfc_prov, h2_criterio(
            [(date(2026, 2, 1), date(2026, 2, 10)), (date(2026, 2, 17), date(2026, 2, 28))],
            cubre=False, anio=2026, mes=2, fecha_venta=date(2026, 2, 20),
        ))

        print("H-6: venta PUE en efectivo causa IVA completo en el mes de la venta")
        def h6_deposito_parcial(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="580.00", tipo="abono",
                  objetivo="1160.00", diferencia="580.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            aviso = _aviso(nov, "pue_sin_cobro_confirmado", uid)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["causado"]["total_base"] == "1000.00"
                    and nov["pendiente_causar_iva"] == "0.00" and dic["causado"]["total_iva"] == "0.00",
                    "H-6: depósito parcial de 580 sobre 1,160 causa IVA completo 160.00 en noviembre")
            revisar(aviso is not None and "efectivo" in (aviso.get("mensaje") or "").lower()
                    and "parcial" in (aviso.get("mensaje") or "").lower()
                    and "no cambia" in (aviso.get("mensaje") or "").lower(),
                    "H-6: el depósito parcial lleva aviso sin cambiar mes ni monto")
        probar(con, rfc_prov, h6_deposito_parcial)

        def h6_deposito_posterior(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 30), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 12, 2), importe="1160.00", tipo="abono",
                  objetivo="1160.00", diferencia="0.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            aviso = _aviso(nov, "pue_sin_cobro_confirmado", uid)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["causado"]["total_base"] == "1000.00"
                    and nov["pendiente_causar_iva"] == "0.00",
                    "H-6: venta del 30-nov en efectivo con depósito del 2-dic causa 160.00 en noviembre")
            revisar(dic["causado"]["total_iva"] == "0.00" and dic["causado"]["total_base"] == "0.00",
                    "H-6: el depósito posterior de diciembre no causa IVA en diciembre")
            revisar(aviso is not None and "efectivo" in (aviso.get("mensaje") or "").lower()
                    and "posterior" in (aviso.get("mensaje") or "").lower()
                    and "no cambia" in (aviso.get("mensaje") or "").lower(),
                    "H-6: el depósito posterior lleva aviso sin cambiar mes ni monto")
        probar(con, rfc_prov, h6_deposito_posterior)

        def h6_deposito_no_coincide(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="1200.00", tipo="abono",
                  objetivo="1160.00", diferencia="-40.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            aviso = _aviso(nov, "pue_sin_cobro_confirmado", uid)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["causado"]["total_base"] == "1000.00"
                    and nov["pendiente_causar_iva"] == "0.00" and dic["causado"]["total_iva"] == "0.00",
                    "H-6: depósito de 1,200 sobre venta de 1,160 causa 160.00 una sola vez")
            revisar(aviso is not None and "efectivo" in (aviso.get("mensaje") or "").lower()
                    and "no coincide" in (aviso.get("mensaje") or "").lower()
                    and "no cambia" in (aviso.get("mensaje") or "").lower()
                    and _aviso(nov, "pue_cobro_excede_total", uid) is None,
                    "H-6: el depósito que no coincide avisa y no genera exceso sobre el IVA")
        probar(con, rfc_prov, h6_deposito_no_coincide)

        def h6_deposito_exacto(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="1160.00", tipo="abono",
                  objetivo="1160.00", diferencia="0.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "160.00" and nov["causado"]["total_base"] == "1000.00"
                    and nov["pendiente_causar_iva"] == "0.00"
                    and _aviso(nov, "pue_sin_cobro_confirmado", uid) is None
                    and _aviso(nov, "pue_cobro_excede_total", uid) is None,
                    "H-6: depósito completo del mismo mes causa 160.00 sin aviso")
        probar(con, rfc_prov, h6_deposito_exacto)

        def h6_parcial_mas_nota_mismo_mes(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="580.00", tipo="abono",
                  objetivo="1160.00", diferencia="580.00")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 11, 22), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=uid)
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "80.00" and nov["pendiente_causar_iva"] == "0.00"
                    and _aviso(nov, "pue_sin_cobro_confirmado", uid) is not None,
                    "H-6: depósito parcial más nota de 580 el mismo mes causa 80.00 con aviso")
        probar(con, rfc_prov, h6_parcial_mas_nota_mismo_mes)

        def h6_nota_en_diciembre(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="01")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="580.00", tipo="abono",
                  objetivo="1160.00", diferencia="580.00")
            _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                     fecha=date(2026, 12, 5), tipo="E", subtotal="500.00", iva="80.00", total="580.00",
                     uuid_relacionado=uid)
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["causado"]["total_iva"] == "160.00" and dic["causado"]["total_iva"] == "-80.00"
                    and dic["causado"]["total_base"] == "-500.00",
                    "H-6: con depósito parcial, la venta causa 160.00 en noviembre y la nota de diciembre -80.00")
        probar(con, rfc_prov, h6_nota_en_diciembre)

        def h6_transferencia_parcial_sigue_igual(t):
            fid, uid = _factura(con, t, rol="emitida", rfc_empresa=rfc_prov, rfc_contraparte=rfc_cli,
                                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="03")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 20), importe="580.00", tipo="abono",
                  objetivo="1160.00", diferencia="580.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["causado"]["total_iva"] == "80.00" and nov["causado"]["total_base"] == "500.00"
                    and nov["pendiente_causar_iva"] == "80.00"
                    and _aviso(nov, "pue_sin_cobro_confirmado", uid) is None,
                    "H-6: transferencia con cobro parcial de 580 sigue en 80.00 causados y 80.00 pendientes")
        probar(con, rfc_prov, h6_transferencia_parcial_sigue_igual)

        print("H-3: regla de efectivo solo para forma 01")
        def h3_pue_forma_05_conciliada(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 11), subtotal="5000.00", iva="800.00", total="5800.00",
                                forma="05")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 12), importe="5800.00", tipo="cargo",
                  objetivo="5800.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "800.00" and nov["no_acreditable"]["total_iva"] == "0.00"
                    and nov["pendiente_pue_iva"] == "0.00",
                    "H-3: PUE 5,800 forma 05 con pago conciliado acredita 800.00")
        probar(con, rfc_cli, h3_pue_forma_05_conciliada)

        def h3_pue_forma_05_sin_conciliar(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="5000.00", iva="800.00", total="5800.00",
                              forma="05")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["no_acreditable"]["total_iva"] == "0.00"
                    and nov["pendiente_pue_iva"] == "800.00",
                    "H-3: PUE 5,800 forma 05 sin pago conciliado queda pendiente, no no acreditable")
        probar(con, rfc_cli, h3_pue_forma_05_sin_conciliar)

        def h3_combustible_forma_05(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                                forma="05",
                                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600", "clave": "15101505"}])
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 12), importe="1160.00", tipo="cargo",
                  objetivo="1160.00")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["no_acreditable"]["total_iva"] == "0.00",
                    "H-3: gasolina 1,160 con monedero electrónico (05) acredita 160.00")
        probar(con, rfc_cli, h3_combustible_forma_05)

        def h3_ppd_forma_05(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="5800.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, forma="05")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "800.00" and nov["no_acreditable"]["total_iva"] == "0.00",
                    "H-3: PPD/REP 5,800 con forma 05 acredita 800.00 sin regla de efectivo")
        probar(con, rfc_cli, h3_ppd_forma_05)

        def h3_efectivo_2000(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1724.14", iva="275.86", total="2000.00",
                              forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "275.86" and nov["no_acreditable"]["total_iva"] == "0.00"
                    and _aviso(nov, "pago_efectivo", uid) is not None,
                    "H-3: efectivo 2,000.00 acredita 275.86 con aviso")
        probar(con, rfc_cli, h3_efectivo_2000)

        def h3_efectivo_2000_01(t):
            _, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 11), subtotal="1724.15", iva="275.86", total="2000.01",
                              forma="01")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["no_acreditable"]["total_iva"] == "275.86",
                    "H-3: efectivo 2,000.01 no acredita y va a no acreditable por 275.86")
        probar(con, rfc_cli, h3_efectivo_2000_01)

        print("H-4: REP-4 mide la otra fecha en hora de México")
        def h4_misma_fecha_mexico(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid, rep_uuid = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            con.execute("UPDATE complementos_pago SET estatus_sat = 'no_encontrado' WHERE id = %s", (cid,))
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-10 23:00:00+00')",
                (t, cid, rep_uuid),
            )
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-11 01:00:00+00')",
                (t, cid, rep_uuid),
            )
            con.execute("SET TIME ZONE 'UTC'")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "160.00" and nov["pendiente_ppd_iva"] == "0.00"
                    and _aviso(nov, "rep_no_encontrado_primera", ppd) is not None
                    and _aviso(nov, "rep_no_encontrado_reiterado", ppd) is None,
                    "H-4: 17:00 y 19:00 del mismo día de México con sesión UTC acreditan 160.00")
        probar(con, rfc_cli, h4_misma_fecha_mexico)

        def h4_dos_dias_mexico(t):
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid, rep_uuid = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            con.execute("UPDATE complementos_pago SET estatus_sat = 'no_encontrado' WHERE id = %s", (cid,))
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-10 23:00:00+00')",
                (t, cid, rep_uuid),
            )
            con.execute(
                "INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, consultado_en) "
                "VALUES (%s, %s, %s, 'no_encontrado', '2026-12-12 01:00:00+00')",
                (t, cid, rep_uuid),
            )
            con.execute("SET TIME ZONE 'UTC'")
            nov = _libro(con, t, 2026, 11)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_ppd_iva"] == "160.00"
                    and _aviso(nov, "rep_no_encontrado_reiterado", ppd) is not None,
                    "H-4: dos días distintos de México no acreditan (0.00)")
        probar(con, rfc_cli, h4_dos_dias_mexico)

        print("H-5: el cuadre del Libro compara contra lo esperado")
        def h5_cuadre_normal_y_alterado(t):
            fid, uid = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00")
            _conc(con, t, factura_id=fid, fecha=date(2026, 11, 12), importe="1160.00", tipo="cargo",
                  objetivo="1160.00")
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                              metodo="PPD", forma="99")
            _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="5800.00",
                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli)
            normal = _libro(con, t, 2026, 11)
            c = normal["cuadre"]
            revisar(c["cuadra"] is True and c["diferencia_causado"] == "0.00"
                    and c["diferencia_pue"] == "0.00" and c["diferencia_ppd"] == "0.00"
                    and c["pue_declarado"] == "160.00" and c["ppd_pagos_iva"] == "800.00",
                    "H-5: caso normal cuadra en 0.00 contra declarado (PUE 160.00, PPD 800.00)")
            import iva
            original = iva._fila_final
            estado = {"tocado": False}

            def fila_alterada(*args, **kwargs):
                fila = original(*args, **kwargs)
                if not estado["tocado"] and Decimal(fila["iva"]) > 0:
                    estado["tocado"] = True
                    fila["iva"] = format(Decimal(fila["iva"]) + Decimal("0.01"), "f")
                return fila

            iva._fila_final = fila_alterada
            try:
                alterado = _libro(con, t, 2026, 11)
            finally:
                iva._fila_final = original
            ca = alterado["cuadre"]
            diffs = [ca["diferencia_causado"], ca["diferencia_pue"], ca["diferencia_ppd"]]
            revisar(ca["cuadra"] is False and "0.01" in diffs and estado["tocado"],
                    "H-5: alterar una fila del Libro en 0.01 da cuadra:false con la diferencia")
        probar(con, rfc_cli, h5_cuadre_normal_y_alterado)

        print("REP-2: REP cancelado en un mes ya declarado se corrige con complementaria de ese mes")
        def rep2_complementaria(t):
            import copy
            import cierre_mes
            _, ppd = _factura(con, t, rol="recibida", rfc_empresa=rfc_cli, rfc_contraparte=rfc_prov,
                              fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                              metodo="PPD", forma="99")
            cid, rep_uuid = _pago(con, t, uuid_factura=ppd, fecha=date(2026, 11, 25), importe="1160.00",
                                  rfc_emisor=rfc_prov, rfc_receptor=rfc_cli, estatus="vigente")
            nov_antes = _libro(con, t, 2026, 11)
            revisar(nov_antes["acreditable"]["total_iva"] == "160.00",
                    "REP-2: con el REP vigente, noviembre acredita 160.00")
            snapshot_nov = copy.deepcopy(nov_antes)
            con.execute("UPDATE complementos_pago SET estatus_sat = 'cancelado' WHERE id = %s", (cid,))
            nov_despues = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov_despues["acreditable"]["total_iva"] == "0.00"
                    and nov_despues["pendiente_ppd_iva"] == "160.00",
                    "REP-2: al cancelar el REP, noviembre (mes del pago) queda en 0.00 y pendiente 160.00")
            revisar(dic["acreditable"]["total_iva"] == "0.00",
                    "REP-2: diciembre no resta el IVA; no se mueve al mes en curso")
            diferencias, avisos = cierre_mes._diferencias_iva(snapshot_nov, nov_despues)
            cambio = next((d for d in diferencias if d.get("bloque") == "acreditable"
                           and d.get("campo") == "total_iva"), None)
            revisar(cambio is not None and cambio.get("antes") == "160.00"
                    and cambio.get("ahora") == "0.00" and bool(avisos),
                    "REP-2: la diferencia queda en noviembre para declaración complementaria")
        probar(con, rfc_cli, rep2_complementaria)


def main() -> int:
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas H1-F2 de IVA y REP pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
