"""Datos de demo: seis facturas que cubren los casos que más duelen."""

from __future__ import annotations

from datetime import date

from dominio import (
    ComplementoPago,
    Concepto,
    Contexto,
    Cotizacion,
    DoctoRelacionado,
    Factura,
    Pago,
    d,
)

F1 = "11111111-1111-1111-1111-111111111111"
F2 = "22222222-2222-2222-2222-222222222222"
F3 = "33333333-3333-3333-3333-333333333333"
F4 = "44444444-4444-4444-4444-444444444444"
F5 = "55555555-5555-5555-5555-555555555555"
F6 = "66666666-6666-6666-6666-666666666666"

EMISOR = "NUBE DIGITAL SA DE CV"
RFC_EMISOR = "NDI150203K21"
RECEPTOR = "GRUPO HALCON SA DE CV"
RFC_RECEPTOR = "GHA180912Q34"


def _factura(uuid, total, subtotal, iva, **extra) -> Factura:
    return Factura(
        uuid=uuid,
        rfc_emisor=RFC_EMISOR,
        nombre_emisor=EMISOR,
        rfc_receptor=RFC_RECEPTOR,
        fecha=date(2026, 11, 20),
        sub_total=d(subtotal),
        descuento=d("0"),
        total=d(total),
        iva_trasladado=d(iva),
        **extra,
    )


def construir_contexto() -> Contexto:
    ctx = Contexto()

    # 1. Factura correcta, pago de contado.
    f1 = _factura(F1, "1160.00", "1000.00", "160.00", metodo_pago="PUE", forma_pago="03")
    f1.conceptos = [
        Concepto(
            clave_prod_serv="81111500",
            descripcion="Licencia anual de software de nómina",
            cantidad=d("8"),
            valor_unitario=d("125"),
        )
    ]

    # 2. IVA mal calculado: declara 150 cuando son 160.
    f2 = _factura(F2, "1150.00", "1000.00", "150.00", metodo_pago="PUE", forma_pago="03")
    f2.conceptos = [
        Concepto(
            clave_prod_serv="81111500",
            descripcion="Servicio de implementación",
            cantidad=d("1"),
            valor_unitario=d("1000"),
        )
    ]

    # 3. PPD con complemento de pago correcto.
    f3 = _factura(F3, "23200.00", "20000.00", "3200.00", metodo_pago="PPD", forma_pago="99")
    f3.conceptos = [
        Concepto(
            clave_prod_serv="80111600",
            descripcion="Consultoría de procesos",
            cantidad=d("1"),
            valor_unitario=d("20000"),
        )
    ]

    # 4. PPD con saldo insoluto mal calculado.
    f4 = _factura(F4, "5800.00", "5000.00", "800.00", metodo_pago="PPD", forma_pago="99")
    f4.conceptos = [
        Concepto(
            clave_prod_serv="80111600",
            descripcion="Consultoría de procesos",
            cantidad=d("1"),
            valor_unitario=d("5000"),
        )
    ]

    # 5. Factura sin orden de compra.
    f5 = _factura(F5, "5800.00", "5000.00", "800.00", metodo_pago="PUE", forma_pago="03")
    f5.conceptos = [
        Concepto(
            clave_prod_serv="43211500",
            descripcion="Laptop 14 pulgadas",
            cantidad=d("1"),
            valor_unitario=d("5000"),
        )
    ]

    # 6. Factura cancelada en el SAT.
    f6 = _factura(F6, "1160.00", "1000.00", "160.00", metodo_pago="PUE", forma_pago="03", estatus_sat="cancelado")
    f6.conceptos = [
        Concepto(
            clave_prod_serv="81111500",
            descripcion="Soporte técnico mensual",
            cantidad=d("1"),
            valor_unitario=d("1000"),
        )
    ]

    for f in (f1, f2, f3, f4, f5, f6):
        ctx.facturas_por_uuid[f.uuid] = f

    ctx.cotizaciones = {
        F1: Cotizacion("C-100", RFC_EMISOR, d("1160.00")),
        F2: Cotizacion("C-101", RFC_EMISOR, d("1150.00")),
        F3: Cotizacion("C-102", RFC_EMISOR, d("23200.00")),
        F4: Cotizacion("C-103", RFC_EMISOR, d("5800.00")),
        F6: Cotizacion("C-105", RFC_EMISOR, d("1160.00")),
        # F5 no tiene cotización a propósito.
    }

    ctx.pagos = [
        Pago(F1, d("1160.00"), date(2026, 11, 21), "TRF-8891"),
        Pago(F3, d("10000.00"), date(2026, 11, 25), "TRF-8902"),
        Pago(F4, d("5000.00"), date(2026, 11, 26), "TRF-8903"),
    ]

    ctx.complementos = [
        ComplementoPago(
            uuid="AAAAAAAA-0000-0000-0000-000000000001",
            rfc_emisor=RFC_EMISOR,
            rfc_receptor=RFC_RECEPTOR,
            fecha_pago=date(2026, 11, 25),
            forma_pago="03",
            moneda="MXN",
            tipo_cambio=d("1"),
            monto_total_pagos=d("10000.00"),
            doctos=[
                DoctoRelacionado(
                    uuid=F3,
                    moneda_dr="MXN",
                    equivalencia_dr=d("1"),
                    num_parcialidad=1,
                    imp_pagado=d("10000.00"),
                    saldo_anterior=d("23200.00"),
                    saldo_insoluto=d("13200.00"),
                )
            ],
        ),
        ComplementoPago(
            uuid="AAAAAAAA-0000-0000-0000-000000000002",
            rfc_emisor=RFC_EMISOR,
            rfc_receptor=RFC_RECEPTOR,
            fecha_pago=date(2026, 11, 26),
            forma_pago="03",
            moneda="MXN",
            tipo_cambio=d("1"),
            monto_total_pagos=d("5000.00"),
            doctos=[
                DoctoRelacionado(
                    uuid=F4,
                    moneda_dr="MXN",
                    equivalencia_dr=d("1"),
                    num_parcialidad=1,
                    imp_pagado=d("5000.00"),
                    saldo_anterior=d("5800.00"),
                    saldo_insoluto=d("500.00"),  # debería ser 800.00
                )
            ],
        ),
    ]

    ctx.pagos_previos = {}
    return ctx
