"""Pruebas del motor. Sin dependencias: python pruebas.py

Cada caso es una regla fiscal que ya nos costó dinero aprender.
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal

from complementos import validar_rep
from datos_demo import F1, F2, F3, F4, F5, F6, RFC_EMISOR, RFC_RECEPTOR, construir_contexto
from dominio import ComplementoPago, Concepto, Contexto, DoctoRelacionado, Factura, d
from gates import auditar
from motor_fiscal import calcular

sys.stdout.reconfigure(encoding="utf-8")

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok   {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def base(**extra) -> Factura:
    datos = dict(
        uuid="99999999-9999-9999-9999-999999999999",
        rfc_emisor=RFC_EMISOR,
        nombre_emisor="Proveedor de prueba",
        rfc_receptor=RFC_RECEPTOR,
        fecha=date(2026, 11, 1),
        sub_total=d("1000"),
        descuento=d("0"),
        total=d("1160"),
        iva_trasladado=d("160"),
    )
    datos.update(extra)
    return Factura(**datos)


def test_iva_16() -> None:
    print("IVA 16%")
    f = base()
    f.conceptos = [Concepto("81111500", "Servicio", d("1"), d("1000"))]
    totales, hallazgos = calcular(f)
    revisar(totales.iva_trasladado == d("160.00"), "calcula 160 de IVA sobre 1000")
    revisar(totales.total == d("1160.00"), "total 1160")
    revisar(not hallazgos, "sin hallazgos")


def test_iva_8() -> None:
    print("IVA 8% frontera")
    f = base(sub_total=d("1000"), iva_trasladado=d("80"), total=d("1080"))
    f.conceptos = [Concepto("50131600", "Insumo", d("1"), d("1000"), tasa_iva=d("0.08"))]
    totales, hallazgos = calcular(f)
    revisar(totales.iva_trasladado == d("80.00"), "calcula 80 de IVA")
    revisar(not hallazgos, "sin hallazgos")


def test_exento() -> None:
    print("Exento")
    f = base(iva_trasladado=d("0"), total=d("1000"))
    f.conceptos = [Concepto("50131600", "Leche", d("1"), d("1000"), iva_exento=True)]
    totales, hallazgos = calcular(f)
    revisar(totales.iva_trasladado == Decimal("0.00"), "no genera IVA")
    revisar(not hallazgos, "sin hallazgos")


def test_descuento() -> None:
    print("Descuento")
    f = base(descuento=d("100"), total=d("1044"), iva_trasladado=d("144"))
    f.conceptos = [Concepto("43211500", "Equipo", d("1"), d("1000"), descuento=d("100"))]
    totales, hallazgos = calcular(f)
    revisar(totales.base_gravada == d("900.00"), "base de 900")
    revisar(totales.iva_trasladado == d("144.00"), "IVA sobre base con descuento")
    revisar(not hallazgos, "sin hallazgos")


def test_iva_mal() -> None:
    print("IVA declarado mal")
    ctx = construir_contexto()
    a = auditar(ctx.facturas_por_uuid[F2], ctx)
    codigos = [h.codigo for h in a.hallazgos]
    revisar(a.estado == "EXCEPCION", "marca la factura como excepción")
    revisar("FISCAL_IVA" in codigos, "detecta IVA incorrecto")
    revisar(a.bloqueos[0].causante == "proveedor", "atribuye la causa al proveedor")


def test_lote() -> None:
    print("Lote completo")
    ctx = construir_contexto()
    estados = {uuid: auditar(f, ctx).estado for uuid, f in ctx.facturas_por_uuid.items()}
    revisar(estados[F1] == "LISTO", "factura correcta pasa")
    revisar(estados[F2] == "EXCEPCION", "IVA mal, excepción")
    revisar(estados[F3] == "LISTO", "PPD con REP correcto pasa")
    revisar(estados[F4] == "EXCEPCION", "saldo insoluto mal, excepción")
    revisar(estados[F5] == "EXCEPCION", "sin OC, excepción")
    revisar(estados[F6] == "EXCEPCION", "cancelada, excepción")

    a4 = auditar(ctx.facturas_por_uuid[F4], ctx)
    revisar(any(h.codigo == "REP_SALDO_INSOLUTO" for h in a4.hallazgos), "detecta saldo insoluto")
    a5 = auditar(ctx.facturas_por_uuid[F5], ctx)
    revisar(any(h.codigo == "CONC_SIN_OC" for h in a5.hallazgos), "detecta falta de OC")
    a6 = auditar(ctx.facturas_por_uuid[F6], ctx)
    revisar(any(h.codigo == "VIG_ESTATUS" for h in a6.hallazgos), "detecta cancelación")


def test_rep_sobrepago() -> None:
    print("REP con sobrepago")
    ctx = Contexto()
    f = base(metodo_pago="PPD", forma_pago="99")
    f.conceptos = [Concepto("80111600", "Servicio", d("1"), d("1000"))]
    ctx.facturas_por_uuid[f.uuid] = f

    rep = ComplementoPago(
        uuid="REP-1",
        rfc_emisor=RFC_EMISOR,
        rfc_receptor=RFC_RECEPTOR,
        fecha_pago=date(2026, 11, 10),
        forma_pago="03",
        moneda="MXN",
        tipo_cambio=d("1"),
        monto_total_pagos=d("2000"),
        doctos=[
            DoctoRelacionado(
                uuid=f.uuid,
                moneda_dr="MXN",
                equivalencia_dr=d("1"),
                num_parcialidad=1,
                imp_pagado=d("2000"),
                saldo_anterior=d("1160"),
                saldo_insoluto=d("0"),
            )
        ],
    )
    ctx.complementos = [rep]
    hallazgos = validar_rep(rep, ctx)
    revisar(any(h.codigo == "REP_SOBREPAGO" for h in hallazgos), "detecta pago mayor al saldo")


def test_rep_padre_pue() -> None:
    print("REP sobre factura PUE")
    ctx = Contexto()
    f = base(metodo_pago="PUE", forma_pago="03")
    f.conceptos = [Concepto("80111600", "Servicio", d("1"), d("1000"))]
    ctx.facturas_por_uuid[f.uuid] = f

    rep = ComplementoPago(
        uuid="REP-2",
        rfc_emisor=RFC_EMISOR,
        rfc_receptor=RFC_RECEPTOR,
        fecha_pago=date(2026, 11, 10),
        forma_pago="03",
        moneda="MXN",
        tipo_cambio=d("1"),
        monto_total_pagos=d("1160"),
        doctos=[
            DoctoRelacionado(
                uuid=f.uuid,
                moneda_dr="MXN",
                equivalencia_dr=d("1"),
                num_parcialidad=1,
                imp_pagado=d("1160"),
                saldo_anterior=d("1160"),
                saldo_insoluto=d("0"),
            )
        ],
    )
    hallazgos = validar_rep(rep, ctx)
    revisar(any(h.codigo == "REP_PADRE_PUE" for h in hallazgos), "detecta REP sobre PUE")


if __name__ == "__main__":
    print("Pruebas del motor de auditoría\n")
    test_iva_16()
    test_iva_8()
    test_exento()
    test_descuento()
    test_iva_mal()
    test_lote()
    test_rep_sobrepago()
    test_rep_padre_pue()
    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Todas las pruebas pasaron")
