"""Conciliación de tres vías: compromiso, factura y pago."""

from __future__ import annotations

from decimal import Decimal

from dominio import Contexto, Factura, Hallazgo
from motor_fiscal import m

# Tolerancia por tipo de gasto. Ajustable por tenant.
TOLERANCIAS = {
    "servicios": Decimal("0"),
    "materiales": Decimal("0.02"),
    "flete": Decimal("0.03"),
}


def conciliar(factura: Factura, ctx: Contexto, tipo_gasto: str = "servicios") -> list[Hallazgo]:
    out: list[Hallazgo] = []
    # Una nota de crédito o un traslado no se compran: no se les exige OC.
    if factura.tipo != "I":
        return out
    cotizacion = ctx.cotizaciones.get(factura.uuid)

    if cotizacion is None:
        out.append(
            Hallazgo(
                "CONC_SIN_OC",
                "BLOQUEO",
                "La factura no tiene cotización u orden de compra asociada.",
                "OC o cotización aprobada",
                "ninguna",
                "interno",
                "tarea a quien originó la compra",
            )
        )
    elif not cotizacion.aprobada:
        out.append(
            Hallazgo(
                "CONC_OC_NO_APROBADA",
                "BLOQUEO",
                "La cotización existe pero no está aprobada.",
                "aprobada",
                "pendiente",
                "interno",
                "solicitar aprobación",
            )
        )
    else:
        tolerancia = TOLERANCIAS.get(tipo_gasto, Decimal("0"))
        permitido = cotizacion.monto * tolerancia
        diferencia = factura.total - cotizacion.monto
        if abs(diferencia) > permitido:
            out.append(
                Hallazgo(
                    "CONC_DIFERENCIA_OC",
                    "BLOQUEO",
                    f"El total facturado difiere de la cotización {cotizacion.folio}.",
                    m(cotizacion.monto),
                    m(factura.total),
                    "proveedor",
                    "solicitar sustitución o autorización de la diferencia",
                )
            )
        elif diferencia != 0:
            out.append(
                Hallazgo(
                    "CONC_TOLERANCIA",
                    "ALERTA",
                    f"Diferencia dentro de tolerancia contra {cotizacion.folio}.",
                    m(cotizacion.monto),
                    m(factura.total),
                    "fiscalista",
                    "revisar antes de contabilizar",
                )
            )

    pagos = [p for p in ctx.pagos if p.uuid_factura == factura.uuid]
    pagado = sum((p.monto for p in pagos), Decimal("0"))

    if factura.metodo_pago == "PUE" and not pagos:
        out.append(
            Hallazgo(
                "CONC_PUE_SIN_PAGO",
                "ALERTA",
                "Factura PUE sin pago registrado en el periodo.",
                "pago registrado",
                "ninguno",
                "interno",
                "tarea a tesorería",
            )
        )

    if pagado > factura.total:
        out.append(
            Hallazgo(
                "CONC_SOBREPAGO",
                "BLOQUEO",
                "El pago registrado excede el total facturado.",
                m(factura.total),
                m(pagado),
                "interno",
                "revisar en tesorería, posible pago duplicado",
            )
        )

    return out
