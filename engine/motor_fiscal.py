"""Motor fiscal: recalcula la aritmética del CFDI y la compara con lo declarado.

Este archivo es el corazón del proyecto. Si algo aquí se delega a un modelo de
lenguaje, el producto deja de ser auditable.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from dominio import CENTAVO, Factura, Hallazgo, d

TASAS_VALIDAS = {Decimal("0"), Decimal("0.08"), Decimal("0.16")}
TOLERANCIA = Decimal("0.01")
FORMAS_PAGO_VALIDAS = {f"{i:02d}" for i in range(1, 100)}


def q(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def m(valor: Decimal) -> str:
    return f"${valor:,.2f}"


@dataclass
class Totales:
    subtotal: Decimal
    descuento: Decimal
    base_gravada: Decimal
    iva_trasladado: Decimal
    ieps: Decimal
    iva_retenido: Decimal
    isr_retenido: Decimal
    total: Decimal


def calcular(factura: Factura) -> tuple[Totales, list[Hallazgo]]:
    """Recalcula todo desde los conceptos. No confía en el total declarado."""
    if not factura.conceptos and factura.procedencia != "xml":
        return _desde_cabecera(factura)

    hallazgos: list[Hallazgo] = []

    subtotal = Decimal("0")
    descuento = Decimal("0")
    iva = Decimal("0")
    ieps = Decimal("0")

    if not factura.conceptos:
        hallazgos.append(
            Hallazgo(
                "FISCAL_SIN_CONCEPTOS",
                "BLOQUEO",
                "La factura no tiene conceptos, no se puede recalcular.",
                "al menos 1 concepto",
                "0",
                "proveedor",
                "solicitar sustitución",
            )
        )

    for concepto in factura.conceptos:
        subtotal += concepto.cantidad * concepto.valor_unitario
        descuento += concepto.descuento
        iva += concepto.iva
        ieps += concepto.ieps

        if not concepto.iva_exento and concepto.tasa_iva not in TASAS_VALIDAS:
            hallazgos.append(
                Hallazgo(
                    "FISCAL_TASA_INVALIDA",
                    "BLOQUEO",
                    f"Tasa de IVA no válida en '{concepto.descripcion}'.",
                    "16%, 8%, 0% o exento",
                    f"{concepto.tasa_iva}",
                    "proveedor",
                    "solicitar sustitución",
                )
            )

    base = subtotal - descuento
    total = base + iva + ieps - factura.iva_retenido - factura.isr_retenido

    calculado = Totales(
        subtotal=q(subtotal),
        descuento=q(descuento),
        base_gravada=q(base),
        iva_trasladado=q(iva),
        ieps=q(ieps),
        iva_retenido=q(factura.iva_retenido),
        isr_retenido=q(factura.isr_retenido),
        total=q(total),
    )

    comparaciones = [
        ("FISCAL_SUBTOTAL", "Subtotal", calculado.subtotal, q(factura.sub_total)),
        ("FISCAL_DESCUENTO", "Descuento", calculado.descuento, q(factura.descuento)),
        ("FISCAL_IVA", "IVA trasladado", calculado.iva_trasladado, q(factura.iva_trasladado)),
        ("FISCAL_IEPS", "IEPS", calculado.ieps, q(factura.ieps)),
        ("FISCAL_TOTAL", "Total", calculado.total, q(factura.total)),
    ]

    for codigo, etiqueta, esperado, declarado in comparaciones:
        if abs(esperado - declarado) > TOLERANCIA:
            hallazgos.append(
                Hallazgo(
                    codigo,
                    "BLOQUEO",
                    f"{etiqueta} no cuadra con el recálculo de conceptos.",
                    m(esperado),
                    m(declarado),
                    "proveedor",
                    "solicitar sustitución con desglose",
                )
            )

    hallazgos.extend(_coherencia(factura))
    return calculado, hallazgos


def _desde_cabecera(factura: Factura) -> tuple[Totales, list[Hallazgo]]:
    """Cuadre de cabecera para documentos sin conceptos (PDF, Excel, CSV).

    No inventa líneas. Comprueba que subtotal menos descuento más impuestos dé
    el total, y que el IVA implícito sea una tasa legal. Es menos de lo que se
    hace con un XML, y se dice tal cual: por eso queda una alerta.
    """
    hallazgos: list[Hallazgo] = []
    subtotal = q(factura.sub_total)
    descuento = q(factura.descuento)
    iva = q(factura.iva_trasladado)
    ieps = q(factura.ieps)
    base = subtotal - descuento
    total = base + iva + ieps - q(factura.iva_retenido) - q(factura.isr_retenido)

    calculado = Totales(
        subtotal=subtotal,
        descuento=descuento,
        base_gravada=q(base),
        iva_trasladado=iva,
        ieps=ieps,
        iva_retenido=q(factura.iva_retenido),
        isr_retenido=q(factura.isr_retenido),
        total=q(total),
    )

    if subtotal <= 0:
        hallazgos.append(
            Hallazgo(
                "FISCAL_SIN_SUBTOTAL", "BLOQUEO",
                "El documento no trae subtotal: no hay contra qué verificar el total.",
                "subtotal mayor que 0", m(subtotal), "proveedor",
                "pedir el XML o una copia legible",
            )
        )
    else:
        if abs(q(total) - q(factura.total)) > TOLERANCIA:
            hallazgos.append(
                Hallazgo(
                    "FISCAL_TOTAL", "BLOQUEO",
                    "El total no cuadra con subtotal más impuestos menos retenciones.",
                    m(total), m(factura.total), "proveedor",
                    "solicitar sustitución o corregir la captura",
                )
            )
        if iva != 0 and base > 0:
            tasa = iva / base
            if all(abs(tasa - valida) > Decimal("0.005") for valida in TASAS_VALIDAS):
                hallazgos.append(
                    Hallazgo(
                        "FISCAL_IVA_TASA", "BLOQUEO",
                        "El IVA no corresponde a 16%, 8%, 0% ni exento sobre el subtotal.",
                        "16%, 8% o 0%", f"{tasa:.2%}", "proveedor",
                        "revisar el desglose de impuestos en el XML",
                    )
                )

    hallazgos.append(
        Hallazgo(
            "FISCAL_SIN_DESGLOSE", "ALERTA",
            "Sin conceptos: solo se verificó la cabecera (subtotal, IVA y total).",
            "detalle por concepto", "sin desglose", "proveedor",
            "pedir el XML para auditar conceptos e impuestos",
        )
    )

    hallazgos.extend(_coherencia(factura))
    return calculado, hallazgos


def _coherencia(factura: Factura) -> list[Hallazgo]:
    """Reglas de negocio que no son aritmética pura."""
    out: list[Hallazgo] = []

    if factura.forma_pago not in FORMAS_PAGO_VALIDAS:
        out.append(
            Hallazgo(
                "FISCAL_FORMA_PAGO",
                "ALERTA",
                "Forma de pago fuera del catálogo del SAT.",
                "clave 01 a 99",
                factura.forma_pago,
                "proveedor",
            )
        )

    if factura.forma_pago == "99" and factura.metodo_pago != "PPD" and factura.procedencia == "xml":
        out.append(
            Hallazgo(
                "FISCAL_FORMA_PAGO_99",
                "BLOQUEO",
                "Forma de pago 'por definir' solo es válida en PPD.",
                "PPD",
                factura.metodo_pago,
                "proveedor",
            )
        )

    if factura.metodo_pago == "PUE" and factura.forma_pago == "99":
        out.append(
            Hallazgo(
                "FISCAL_PUE_SIN_FORMA",
                "ALERTA",
                "PUE con forma de pago por definir: no se puede comprobar el pago.",
                "forma de pago concreta",
                "99",
                "proveedor",
            )
        )

    if factura.moneda != "MXN" and factura.tipo_cambio == d("1"):
        out.append(
            Hallazgo(
                "FISCAL_TIPO_CAMBIO",
                "BLOQUEO",
                "Factura en moneda extranjera con tipo de cambio 1.",
                "tipo de cambio distinto de 1",
                "1",
                "proveedor",
            )
        )

    if factura.tipo == "E" and not factura.uuid_relacionado:
        out.append(
            Hallazgo(
                "FISCAL_NOTA_SIN_ORIGEN",
                "BLOQUEO",
                "Nota de crédito sin CFDI relacionado.",
                "UUID de la factura original",
                "vacío",
                "proveedor",
            )
        )

    return out
