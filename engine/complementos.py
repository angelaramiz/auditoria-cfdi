"""Validación de complementos. El CFDI es un árbol, no un documento suelto."""

from __future__ import annotations

from decimal import Decimal

from dominio import CENTAVO, ComplementoPago, Contexto, Factura, Hallazgo, d
from motor_fiscal import m


def _centavos(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO)


def validar_rep(rep: ComplementoPago, ctx: Contexto) -> list[Hallazgo]:
    """Valida un complemento de pago contra sus facturas padre."""
    out: list[Hallazgo] = []
    suma_pagada = Decimal("0")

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

    for docto in rep.doctos:
        padre: Factura | None = ctx.facturas_por_uuid.get(docto.uuid)
        etiqueta = docto.uuid[:8] or "(sin uuid)"

        if padre is None:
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

        if docto.moneda_dr != padre.moneda:
            out.append(
                Hallazgo(
                    "REP_MONEDA_DR",
                    "ALERTA",
                    f"La moneda del documento {etiqueta} no coincide con la factura.",
                    padre.moneda,
                    docto.moneda_dr,
                    "proveedor",
                )
            )

        esperado_parcialidad = ctx.pagos_previos.get(docto.uuid, 0) + 1
        if docto.num_parcialidad != esperado_parcialidad:
            out.append(
                Hallazgo(
                    "REP_PARCIALIDAD",
                    "BLOQUEO",
                    f"Parcialidad incorrecta en {etiqueta}: hay un pago sin registrar o duplicado.",
                    str(esperado_parcialidad),
                    str(docto.num_parcialidad),
                    "proveedor",
                )
            )

        if docto.imp_pagado > docto.saldo_anterior:
            out.append(
                Hallazgo(
                    "REP_SOBREPAGO",
                    "BLOQUEO",
                    f"El pago de {etiqueta} excede el saldo pendiente.",
                    m(_centavos(docto.saldo_anterior)),
                    m(_centavos(docto.imp_pagado)),
                    "proveedor",
                    "revisar posible pago duplicado",
                )
            )

        esperado_saldo = _centavos(docto.saldo_anterior - docto.imp_pagado)
        if abs(_centavos(docto.saldo_insoluto) - esperado_saldo) > CENTAVO:
            out.append(
                Hallazgo(
                    "REP_SALDO_INSOLUTO",
                    "BLOQUEO",
                    f"Saldo insoluto mal calculado en {etiqueta}.",
                    m(esperado_saldo),
                    m(_centavos(docto.saldo_insoluto)),
                    "proveedor",
                    "solicitar sustitución del REP",
                )
            )

        if docto.moneda_dr == rep.moneda:
            if docto.equivalencia_dr != d("1"):
                out.append(
                    Hallazgo(
                        "REP_EQUIVALENCIA",
                        "ALERTA",
                        f"Equivalencia distinta de 1 con la misma moneda en {etiqueta}.",
                        "1",
                        str(docto.equivalencia_dr),
                        "proveedor",
                    )
                )
        elif docto.equivalencia_dr <= 0:
            out.append(
                Hallazgo(
                    "REP_EQUIVALENCIA_CERO",
                    "BLOQUEO",
                    f"Equivalencia inválida en {etiqueta} con monedas distintas.",
                    "mayor que 0",
                    str(docto.equivalencia_dr),
                    "proveedor",
                )
            )

        suma_pagada += docto.imp_pagado

    declarado = _centavos(rep.monto_total_pagos)
    if abs(_centavos(suma_pagada) - declarado) > CENTAVO:
        out.append(
            Hallazgo(
                "REP_MONTO_TOTAL",
                "BLOQUEO",
                "El monto total del REP no coincide con la suma de sus pagos.",
                m(_centavos(suma_pagada)),
                m(declarado),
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
