"""Casos del simulador para conciliación exacta, moneda, pagos y Setup.

Cada caso declara su tipo de gasto, su Setup y la evidencia numérica exacta
que debe sustentar los hallazgos. La expectativa se escribe a mano; ningún
valor se deriva del motor que se está probando.
"""

from __future__ import annotations

from datetime import date

from dominio import Pago, d
from simulador_base import (
    SETUP_CENTAVOS,
    SETUP_DIVISAS_DOCUMENTO,
    SETUP_DIVISAS_FIJAS,
    SETUP_MATERIALES,
    SETUP_SIN_USD,
    SETUP_SOLO_SERVICIOS,
    Caso,
    _concepto,
    _contexto,
    _factura,
    _rep,
    _uuid,
)


def construir_casos_conciliacion() -> list[Caso]:
    """Arma los casos T, M y P con su política y evidencia escritas a mano."""
    casos: list[Caso] = []

    # --- Conciliación exacta y Setup (política fijada antes de operar) ------
    # Tolerancia variable: materiales 2.00 %. Total de la factura: $1,020.00
    # (subtotal $879.31 + IVA $140.69). El límite y la diferencia se escriben
    # a mano al centavo; el motor no calcula la expectativa.
    f = _factura(_uuid(31), _concepto(valor="879.31"))
    casos.append(
        Caso(
            "T01", "Material: diferencia de $20.00 contra límite de $20.00", "tolerancia",
            f, _contexto(f, oc="1000.00"), "LISTO", ("CONC_TOLERANCIA",),
            tipo_gasto="materiales", setup=SETUP_MATERIALES,
            evidencia_esperada={
                "oc.monto_oc": "1000.00", "oc.monto_factura": "1020.00",
                "oc.diferencia": "20.00", "oc.tolerancia": "20.00", "oc.excede": "False",
            },
        )
    )

    f = _factura(_uuid(32), _concepto(valor="879.31"))
    casos.append(
        Caso(
            "T02", "Material: un centavo arriba del límite bloquea", "tolerancia",
            f, _contexto(f, oc="999.99"), "EXCEPCION", ("CONC_DIFERENCIA_OC",),
            tipo_gasto="materiales", setup=SETUP_MATERIALES,
            evidencia_esperada={
                "oc.monto_oc": "999.99", "oc.monto_factura": "1020.00",
                "oc.diferencia": "20.01", "oc.tolerancia": "20.00", "oc.excede": "True",
            },
        )
    )

    f = _factura(_uuid(33), _concepto())
    casos.append(
        Caso(
            "T03", "Servicios: un centavo de diferencia ya bloquea", "tolerancia",
            f, _contexto(f, oc="1159.99"), "EXCEPCION", ("CONC_DIFERENCIA_OC",),
            tipo_gasto="servicios", setup=SETUP_MATERIALES,
            evidencia_esperada={
                "oc.diferencia": "0.01", "oc.tolerancia": "0.00", "oc.excede": "True",
            },
        )
    )

    f = _factura(_uuid(34), _concepto())
    casos.append(
        Caso(
            "T04", "Tolerancia fija: 50 centavos de diferencia son alerta", "tolerancia",
            f, _contexto(f, oc="1159.50"), "LISTO", ("CONC_TOLERANCIA",),
            tipo_gasto="servicios", setup=SETUP_CENTAVOS,
            evidencia_esperada={
                "oc.diferencia": "0.50", "oc.tolerancia": "0.50", "oc.excede": "False",
            },
        )
    )

    f = _factura(_uuid(35), _concepto())
    casos.append(
        Caso(
            "T05", "Tolerancia fija: 51 centavos de diferencia bloquean", "tolerancia",
            f, _contexto(f, oc="1159.49"), "EXCEPCION", ("CONC_DIFERENCIA_OC",),
            tipo_gasto="servicios", setup=SETUP_CENTAVOS,
            evidencia_esperada={
                "oc.diferencia": "0.51", "oc.tolerancia": "0.50", "oc.excede": "True",
            },
        )
    )

    f = _factura(_uuid(36), _concepto())
    casos.append(
        Caso(
            "T06", "Tipo de gasto ausente en Setup", "setup",
            f, _contexto(f), "EXCEPCION", ("CONC_TIPO_GASTO_NO_CONFIGURADO",),
            tipo_gasto="viaticos", setup=SETUP_SOLO_SERVICIOS,
        )
    )

    # Moneda: factura en USD (subtotal USD 100.00 + IVA USD 16.00 = USD 116.00)
    # con tipo de cambio 18.50. Equivalente en pesos: $2,146.00.
    f = _factura(_uuid(37), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"))
    casos.append(
        Caso(
            "M01", "Control: factura USD pagada en pesos al cambio exacto", "control",
            f,
            _contexto(f, oc="116.00", oc_moneda="USD", oc_tipo_cambio="18.50",
                       pago="2146.00", pago_moneda="MXN", pago_tipo_cambio="1"),
            "LISTO", (),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "oc.moneda": "USD", "oc.diferencia": "0.00", "oc.tolerancia": "0.00",
                "pagos.moneda_factura": "USD", "pagos.total_factura": "116.00",
                "pagos.pagado_interno": "116.00", "pagos.sobrepago": "False",
            },
        )
    )

    f = _factura(_uuid(38), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"))
    casos.append(
        Caso(
            "M02", "Control: factura USD contra OC en pesos equivalente", "control",
            f,
            _contexto(f, oc="2146.00", oc_moneda="MXN", pago="116.00",
                       pago_moneda="USD", pago_tipo_cambio="18.50"),
            "LISTO", (),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "oc.moneda": "MXN", "oc.monto_oc": "2146.00",
                "oc.monto_factura": "2146.00", "oc.diferencia": "0.00",
                "oc.tolerancia": "0.00", "pagos.pagado_interno": "116.00",
            },
        )
    )

    f = _factura(_uuid(39), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"))
    casos.append(
        Caso(
            "M03", "Factura USD contra OC en pesos con $54.00 de más", "moneda",
            f,
            _contexto(f, oc="2200.00", oc_moneda="MXN", pago="116.00",
                       pago_moneda="USD", pago_tipo_cambio="18.50"),
            "EXCEPCION", ("CONC_DIFERENCIA_OC",),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "oc.moneda": "MXN", "oc.monto_oc": "2200.00",
                "oc.monto_factura": "2146.00", "oc.diferencia": "-54.00",
                "oc.tolerancia": "0.00", "oc.excede": "True",
            },
        )
    )

    f = _factura(_uuid(40), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"))
    casos.append(
        Caso(
            "M04", "Un centavo de más en pago en pesos sobre factura USD", "moneda",
            f,
            _contexto(f, oc="116.00", oc_moneda="USD", oc_tipo_cambio="18.50",
                       pago="2146.01", pago_moneda="MXN", pago_tipo_cambio="1"),
            "EXCEPCION", ("CONC_SOBREPAGO",),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "pagos.moneda_factura": "USD", "pagos.total_factura": "116.00",
                "pagos.sobrepago": "True",
            },
        )
    )

    f = _factura(_uuid(41), _concepto(valor="100"), moneda="USD", tipo_cambio=d("17.00"))
    casos.append(
        Caso(
            "M05", "Fuente Setup: factura declara TC 17.00 y Setup fija 18.50", "setup",
            f,
            _contexto(f, oc="2146.00", oc_moneda="MXN", pago="2146.00",
                       pago_moneda="MXN", pago_tipo_cambio="1"),
            "EXCEPCION", ("CONC_TIPO_CAMBIO_DISTINTO",),
            setup=SETUP_DIVISAS_FIJAS,
            evidencia_esperada={
                "oc.diferencia": "0.00", "oc.tolerancia": "0.00",
                "pagos.pagado_interno": "116.00",
            },
        )
    )

    f = _factura(_uuid(42), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"))
    casos.append(
        Caso(
            "M06", "Fuente Setup sin tipo de cambio para USD", "setup",
            f,
            _contexto(f, oc="2146.00", oc_moneda="MXN", pago="116.00",
                       pago_moneda="USD", pago_tipo_cambio="18.50"),
            "EXCEPCION", ("CONC_MONEDA_INVALIDA",),
            setup=SETUP_SIN_USD,
            evidencia_esperada={
                "pagos.moneda_factura": "USD", "pagos.pagado_interno": "116.00",
            },
        )
    )

    # Pagos, tesorería contra REP y parcialidades.
    f = _factura(_uuid(43), _concepto())
    casos.append(
        Caso(
            "P01", "PUE con pago parcial: faltan $160.00", "pagos",
            f, _contexto(f, pago="1000.00"), "LISTO", ("CONC_PUE_PAGO_PARCIAL",),
            evidencia_esperada={
                "pagos.total_factura": "1160.00", "pagos.pagado_interno": "1000.00",
                "pagos.sobrepago": "False",
            },
        )
    )

    f = _factura(_uuid(44), _concepto(clave="80111600", descripcion="Consultoría de procesos", valor="20000"),
                 metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(931), f, imp_pagado="9000.00", saldo_anterior="23200.00",
               saldo_insoluto="14200.00", monto_total="9000.00")
    casos.append(
        Caso(
            "P02", "PPD: tesorería registra $10,000.00 y el REP declara $9,000.00", "pagos",
            f, _contexto(f, pago="10000.00", rep=rep),
            "EXCEPCION", ("CONC_PAGO_NO_COINCIDE",),
            evidencia_esperada={
                "pagos.pagado_interno": "10000.00", "pagos.pagado_rep": "9000.00",
                "pagos.coincide_rep": "False",
            },
        )
    )

    f = _factura(_uuid(45), _concepto(clave="80111600", descripcion="Consultoría de procesos", valor="20000"),
                 metodo_pago="PPD", forma_pago="99")
    rep1 = _rep(_uuid(932), f, imp_pagado="10000.00", saldo_anterior="23200.00",
                saldo_insoluto="13200.00", monto_total="10000.00", parcialidad=1)
    rep2 = _rep(_uuid(933), f, imp_pagado="13000.00", saldo_anterior="13000.00",
                saldo_insoluto="0.00", monto_total="13000.00", parcialidad=2)
    ctx = _contexto(f, pago="10000.00")
    ctx.pagos.append(Pago(f.uuid, d("13000.00"), date(2026, 11, 26), "TRF-002"))
    ctx.complementos.extend([rep1, rep2])
    casos.append(
        Caso(
            "P03", "PPD con dos parcialidades: el saldo de la segunda no empata", "pagos",
            f, ctx, "EXCEPCION", ("REP_CADENA_SALDOS",),
            evidencia_esperada={
                "pagos.pagado_interno": "23000.00", "pagos.pagado_rep": "23000.00",
                "pagos.coincide_rep": "True",
            },
        )
    )

    f = _factura(_uuid(46), _concepto(clave="80111600", descripcion="Consultoría de procesos", valor="20000"),
                 metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(934), f, imp_pagado="10000.00", saldo_anterior="23200.00",
               saldo_insoluto="13200.00", monto_total="10000.00", parcialidad=2)
    casos.append(
        Caso(
            "P04", "PPD: complemento con parcialidad 2 sin la 1", "pagos",
            f, _contexto(f, pago="10000.00", rep=rep),
            "EXCEPCION", ("REP_PARCIALIDAD",),
            evidencia_esperada={
                "pagos.pagado_interno": "10000.00", "pagos.pagado_rep": "10000.00",
                "pagos.coincide_rep": "True",
            },
        )
    )

    # Control: factura PPD en USD pagada en pesos, con REP en pesos.
    # 116.00 USD / 0.0540540541 = $2,146.00 dentro del intervalo de centavos.
    f = _factura(_uuid(47), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"),
                 metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(935), f, imp_pagado="116.00", saldo_anterior="116.00",
               saldo_insoluto="0.00", monto_total="2146.00", moneda="MXN",
               moneda_dr="USD", tipo_cambio="1", equivalencia="0.0540540541")
    casos.append(
        Caso(
            "P05", "Control: factura PPD en USD pagada en pesos con REP", "control",
            f,
            _contexto(f, oc="116.00", oc_moneda="USD", oc_tipo_cambio="18.50",
                       pago="2146.00", pago_moneda="MXN", pago_tipo_cambio="1", rep=rep),
            "LISTO", (),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "oc.diferencia": "0.00", "pagos.moneda_factura": "USD",
                "pagos.pagado_interno": "116.00", "pagos.pagado_rep": "116.00",
                "pagos.coincide_rep": "True",
            },
        )
    )

    f = _factura(_uuid(48), _concepto(valor="100"), moneda="USD", tipo_cambio=d("18.50"),
                 metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(936), f, imp_pagado="116.00", saldo_anterior="116.00",
               saldo_insoluto="0.00", monto_total="2145.99", moneda="USD",
               moneda_dr="USD", tipo_cambio="18.50", equivalencia="1")
    casos.append(
        Caso(
            "P06", "REP en USD: un centavo abajo del total en pesos bloquea", "complementos",
            f,
            _contexto(f, oc="116.00", oc_moneda="USD", oc_tipo_cambio="18.50",
                       pago="116.00", pago_moneda="USD", pago_tipo_cambio="18.50", rep=rep),
            "EXCEPCION", ("REP_MONTO_TOTAL",),
            setup=SETUP_DIVISAS_DOCUMENTO,
            evidencia_esperada={
                "pagos.pagado_interno": "116.00", "pagos.pagado_rep": "116.00",
                "pagos.coincide_rep": "True",
            },
        )
    )

    return casos
