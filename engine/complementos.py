"""Validación de complementos. El CFDI es un árbol, no un documento suelto.

Dos capas, las dos deterministas:

- ``validar_rep``: integridad de un REP contra sus facturas padre (padre, RFC,
  moneda, aritmética de cada parcialidad y monto total del complemento).
- ``validar_cadena_rep``: secuencia de parcialidades y cadena de saldos de una
  factura a través de todos sus complementos de pago.

Fórmulas del Complemento de Pago 2.0 (SAT):

- ``ImpSaldoAnt``, ``ImpPagado`` e ``ImpSaldoInsoluto`` están en ``MonedaDR``.
- ``ImpSaldoInsoluto = ImpSaldoAnt - ImpPagado``, exacto al centavo.
- ``EquivalenciaDR`` son unidades de ``MonedaDR`` por 1 unidad de ``MonedaP``:
  importe en moneda de pago = ``ImpPagado / EquivalenciaDR``.
- ``MontoTotalPagos`` está en pesos:
  ``Σ [(ImpPagado / EquivalenciaDR) × TipoCambioP]``, con ``TipoCambioP = 1``
  cuando ``MonedaP`` es MXN.

Las divisiones se hacen con ``Fraction``, no con Decimal periódico. El monto
total se compara contra el intervalo exacto de centavos de cada partida, así
que un redondeo de la equivalencia nunca se disfraza de pago distinto.
"""

from __future__ import annotations

from fractions import Fraction

from dinero import (
    TipoCambioInvalido,
    centavos,
    d,
    de_centavos,
    m,
    monto_texto,
    piso_centavos,
    tasa_mxn,
    techo_centavos,
)
from dominio import ComplementoPago, Contexto, DoctoRelacionado, Factura, Hallazgo


def validar_rep(rep: ComplementoPago, ctx: Contexto) -> list[Hallazgo]:
    """Valida un complemento de pago contra sus facturas padre."""
    out: list[Hallazgo] = []

    if not rep.doctos:
        out.append(
            Hallazgo(
                "REP_SIN_DOCTOS",
                "BLOQUEO",
                "El complemento de pago no referencia ninguna factura.",
                "al menos 1 documento relacionado",
                "0",
                "proveedor",
                "solicitar sustitución del REP",
            )
        )
        return out

    moneda_p = (rep.moneda or "MXN").upper()
    try:
        tasa_p = tasa_mxn(moneda_p, rep.tipo_cambio)
        tasa_valida = True
    except TipoCambioInvalido as exc:
        tasa_p = Fraction(1)
        tasa_valida = False
        out.append(
            Hallazgo(
                "REP_TIPO_CAMBIO",
                "BLOQUEO",
                f"Tipo de cambio inválido en el complemento de pago: {exc}",
                "tipo de cambio válido",
                f"{moneda_p} {rep.tipo_cambio}",
                "proveedor",
                "solicitar sustitución del REP",
            )
        )

    suma_min = 0
    suma_max = 0
    total_convertible = tasa_valida

    for docto in rep.doctos:
        padre: Factura | None = ctx.facturas_por_uuid.get(docto.uuid)
        etiqueta = docto.uuid[:8] or "(sin uuid)"

        if padre is None:
            total_convertible = False
            out.append(
                Hallazgo(
                    "REP_PADRE_INEXISTENTE",
                    "BLOQUEO",
                    f"El REP paga la factura {etiqueta}, que no existe en el sistema.",
                    "UUID existente",
                    "no encontrado",
                    "proveedor",
                    "solicitar aclaración al proveedor",
                )
            )
            continue

        if padre.tipo != "I":
            out.append(
                Hallazgo(
                    "REP_PADRE_NO_INGRESO",
                    "BLOQUEO",
                    f"El documento {etiqueta} no es una factura de ingreso.",
                    "tipo I",
                    padre.tipo,
                    "proveedor",
                )
            )

        if padre.metodo_pago != "PPD":
            out.append(
                Hallazgo(
                    "REP_PADRE_PUE",
                    "BLOQUEO",
                    f"El documento {etiqueta} es PUE: no admite complemento de pago.",
                    "PPD",
                    padre.metodo_pago,
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

        if padre.estatus_sat != "vigente":
            out.append(
                Hallazgo(
                    "REP_PADRE_CANCELADO",
                    "BLOQUEO",
                    f"El documento {etiqueta} está {padre.estatus_sat}: el pago no es válido.",
                    "vigente",
                    padre.estatus_sat,
                    "proveedor",
                )
            )

        if padre.rfc_emisor != rep.rfc_emisor or padre.rfc_receptor != rep.rfc_receptor:
            out.append(
                Hallazgo(
                    "REP_RFC_DISTINTO",
                    "BLOQUEO",
                    f"Los RFC del REP no coinciden con la factura {etiqueta}.",
                    f"{padre.rfc_emisor} / {padre.rfc_receptor}",
                    f"{rep.rfc_emisor} / {rep.rfc_receptor}",
                    "proveedor",
                )
            )

        moneda_dr = (docto.moneda_dr or "").upper()
        moneda_factura = (padre.moneda or "MXN").upper()
        if moneda_dr != moneda_factura:
            out.append(
                Hallazgo(
                    "REP_MONEDA_DR",
                    "BLOQUEO",
                    f"La moneda del documento {etiqueta} no coincide con la factura.",
                    moneda_factura,
                    docto.moneda_dr or "vacía",
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

        equivalencia = d(docto.equivalencia_dr)
        conversion_valida = True
        if moneda_dr == moneda_p:
            if equivalencia != 1:
                out.append(
                    Hallazgo(
                        "REP_EQUIVALENCIA",
                        "BLOQUEO",
                        f"Equivalencia distinta de 1 con la misma moneda en {etiqueta}.",
                        "1",
                        str(equivalencia),
                        "proveedor",
                        "solicitar sustitución del REP",
                    )
                )
            # Misma moneda: la conversión es 1 a 1 aunque el campo venga mal.
            en_pago = Fraction(d(docto.imp_pagado))
        elif equivalencia <= 0:
            conversion_valida = False
            en_pago = Fraction(0)
            out.append(
                Hallazgo(
                    "REP_EQUIVALENCIA_CERO",
                    "BLOQUEO",
                    f"Equivalencia inválida en {etiqueta} con monedas distintas.",
                    "mayor que 0",
                    str(equivalencia),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )
        else:
            # EquivalenciaDR = unidades de MonedaDR por una unidad de MonedaP.
            en_pago = Fraction(d(docto.imp_pagado)) / Fraction(equivalencia)

        if conversion_valida and tasa_valida:
            en_mxn = en_pago * tasa_p
            suma_min += piso_centavos(en_mxn)
            suma_max += techo_centavos(en_mxn)
        else:
            total_convertible = False

        imp_pagado_c = centavos(docto.imp_pagado)
        saldo_anterior_c = centavos(docto.saldo_anterior)
        saldo_insoluto_c = centavos(docto.saldo_insoluto)

        if imp_pagado_c <= 0:
            out.append(
                Hallazgo(
                    "REP_PAGO_INVALIDO",
                    "BLOQUEO",
                    f"El importe pagado de {etiqueta} debe ser mayor que cero.",
                    "mayor que $0.00",
                    monto_texto(docto.imp_pagado, moneda_dr or moneda_factura),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

        if imp_pagado_c > saldo_anterior_c:
            out.append(
                Hallazgo(
                    "REP_SOBREPAGO",
                    "BLOQUEO",
                    f"El pago de {etiqueta} excede el saldo pendiente.",
                    monto_texto(de_centavos(saldo_anterior_c), moneda_dr or moneda_factura),
                    monto_texto(de_centavos(imp_pagado_c), moneda_dr or moneda_factura),
                    "proveedor",
                    "revisar posible pago duplicado",
                )
            )

        esperado_saldo_c = saldo_anterior_c - imp_pagado_c
        if saldo_insoluto_c != esperado_saldo_c:
            out.append(
                Hallazgo(
                    "REP_SALDO_INSOLUTO",
                    "BLOQUEO",
                    f"Saldo insoluto mal calculado en {etiqueta}.",
                    monto_texto(de_centavos(esperado_saldo_c), moneda_dr or moneda_factura),
                    monto_texto(de_centavos(saldo_insoluto_c), moneda_dr or moneda_factura),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

    declarado_c = centavos(rep.monto_total_pagos)
    if total_convertible and not (suma_min <= declarado_c <= suma_max):
        if suma_min == suma_max:
            esperado = m(de_centavos(suma_min))
        else:
            esperado = f"entre {m(de_centavos(suma_min))} y {m(de_centavos(suma_max))}"
        out.append(
            Hallazgo(
                "REP_MONTO_TOTAL",
                "BLOQUEO",
                "El monto total del REP no coincide con la suma de sus pagos convertidos a pesos.",
                esperado,
                m(de_centavos(declarado_c)),
                "proveedor",
                "solicitar sustitución del REP",
            )
        )

    return out


def validar_cadena_rep(factura: Factura, ctx: Contexto) -> list[Hallazgo]:
    """Valida parcialidades y saldos de una factura a través de todos sus REP.

    Reglas exactas al centavo, en la moneda de la factura (MonedaDR):

    - Las parcialidades son consecutivas: k+1, k+2, ... donde k son las
      parcialidades ya registradas en ``ctx.pagos_previos``.
    - Si no hay pagos previos, ``ImpSaldoAnt`` de la primera parcialidad es
      igual al total de la factura.
    - ``ImpSaldoAnt`` de cada parcialidad siguiente es igual a
      ``ImpSaldoInsoluto`` de la anterior.

    Con esas tres reglas y la aritmética de cada partida, el saldo final queda
    determinista: total - suma de pagos. No se estima ni se promedia nada.
    """
    out: list[Hallazgo] = []
    if factura.tipo != "I":
        return out

    entradas: list[tuple[ComplementoPago, DoctoRelacionado]] = []
    for rep in ctx.complementos:
        for docto in rep.doctos:
            if docto.uuid == factura.uuid:
                entradas.append((rep, docto))
    if not entradas:
        return out

    moneda_factura = (factura.moneda or "MXN").upper()
    if any((docto.moneda_dr or "").upper() != moneda_factura for _, docto in entradas):
        # validar_rep ya bloquea REP_MONEDA_DR; sin la misma moneda los saldos
        # no son comparables con el total de la factura.
        return out

    entradas.sort(
        key=lambda par: (par[1].num_parcialidad, par[0].fecha_pago, par[0].uuid)
    )
    previos = ctx.pagos_previos.get(factura.uuid, 0)
    esperadas = list(range(previos + 1, previos + 1 + len(entradas)))
    reales = [docto.num_parcialidad for _, docto in entradas]
    if reales != esperadas:
        out.append(
            Hallazgo(
                "REP_PARCIALIDAD",
                "BLOQUEO",
                "Las parcialidades del complemento de pago no son consecutivas: hay un pago duplicado o sin registrar.",
                ", ".join(str(n) for n in esperadas),
                ", ".join(str(n) for n in reales),
                "proveedor",
                "solicitar sustitución del REP",
            )
        )
        # Sin una secuencia válida no hay cadena de saldos que seguir.
        return out

    total_c = centavos(factura.total)
    if previos == 0:
        primero = entradas[0][1]
        if centavos(primero.saldo_anterior) != total_c:
            out.append(
                Hallazgo(
                    "REP_CADENA_SALDOS",
                    "BLOQUEO",
                    "El saldo anterior de la primera parcialidad no coincide con el total de la factura.",
                    monto_texto(de_centavos(total_c), moneda_factura),
                    monto_texto(de_centavos(centavos(primero.saldo_anterior)), moneda_factura),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

    for (_, anterior), (_, siguiente) in zip(entradas, entradas[1:]):
        insoluto_c = centavos(anterior.saldo_insoluto)
        siguiente_anterior_c = centavos(siguiente.saldo_anterior)
        if siguiente_anterior_c != insoluto_c:
            out.append(
                Hallazgo(
                    "REP_CADENA_SALDOS",
                    "BLOQUEO",
                    f"El saldo anterior de la parcialidad {siguiente.num_parcialidad} no coincide con el saldo insoluto de la parcialidad {anterior.num_parcialidad}.",
                    monto_texto(de_centavos(insoluto_c), moneda_factura),
                    monto_texto(de_centavos(siguiente_anterior_c), moneda_factura),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

    return out


def facturas_sin_rep(ctx: Contexto) -> list[Hallazgo]:
    """PPD con pago registrado y sin complemento: gasto bloqueado, no pendiente."""
    out: list[Hallazgo] = []
    uuids_con_rep = {docto.uuid for rep in ctx.complementos for docto in rep.doctos}
    pagados = {pago.uuid_factura for pago in ctx.pagos}

    for uuid, factura in ctx.facturas_por_uuid.items():
        if factura.metodo_pago == "PPD" and uuid in pagados and uuid not in uuids_con_rep:
            out.append(
                Hallazgo(
                    "REP_FALTANTE",
                    "BLOQUEO",
                    f"Factura {uuid[:8]} es PPD, tiene pago registrado y no tiene complemento.",
                    "REP emitido",
                    "sin REP",
                    "proveedor",
                    "requerir complemento de pago",
                )
            )
    return out
