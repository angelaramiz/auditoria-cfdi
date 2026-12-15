"""Base compartida del simulador: dominio de prueba, helpers y Setup.

Los casos del tablero se arman con estos helpers. La verdad esperada sigue
escribiéndose a mano en cada caso; esto solo evita repetir el armado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from configuracion import Setup, Tolerancia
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

RFC_EMISOR = "NDI150203K21"
EMISOR = "NUBE DIGITAL SA DE CV"
RFC_RECEPTOR = "GHA180912Q34"
RECEPTOR = "GRUPO HALCON SA DE CV"
FECHA = date(2026, 11, 20)


# --- armado de casos -------------------------------------------------------
def _uuid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _concepto(
    clave: str = "81111500",
    descripcion: str = "Licencia anual de software",
    valor: str = "1000",
    tasa: str = "0.16",
    exento: bool = False,
) -> Concepto:
    return Concepto(
        clave_prod_serv=clave,
        descripcion=descripcion,
        cantidad=d("1"),
        valor_unitario=d(valor),
        tasa_iva=d(tasa),
        iva_exento=exento,
    )


def _factura(uuid: str, concepto: Concepto, **cambios) -> Factura:
    base = Factura(
        uuid=uuid,
        rfc_emisor=RFC_EMISOR,
        nombre_emisor=EMISOR,
        rfc_receptor=RFC_RECEPTOR,
        fecha=FECHA,
        sub_total=concepto.importe,
        descuento=d("0"),
        total=concepto.importe + concepto.iva + concepto.ieps,
        iva_trasladado=concepto.iva,
        conceptos=[concepto],
    )
    for clave, valor in cambios.items():
        setattr(base, clave, valor)
    return base


def _contexto(
    factura: Factura,
    *,
    oc: str | None = "igual",
    aprobada: bool = True,
    pago: str | None = "igual",
    rep: ComplementoPago | None = None,
    oc_moneda: str = "MXN",
    oc_tipo_cambio: str = "1",
    pago_moneda: str = "MXN",
    pago_tipo_cambio: str = "1",
) -> Contexto:
    """Contexto mínimo: la factura, su orden de compra y su pago.

    `oc=None` deja la factura sin orden de compra; `pago=None` la deja sin pago.
    Un número en texto, como "1100.00", sustituye el monto para simular una
    diferencia o un sobrepago. Las monedas y tipos de cambio de la OC y del
    pago se fijan aquí para probar la consolidación en la moneda base.
    """
    ctx = Contexto(facturas_por_uuid={factura.uuid: factura})
    if oc is not None:
        monto = factura.total if oc == "igual" else d(oc)
        ctx.cotizaciones[factura.uuid] = Cotizacion(
            "OC-001", RFC_EMISOR, monto, aprobada, oc_moneda, d(oc_tipo_cambio)
        )
    if pago is not None:
        monto = factura.total if pago == "igual" else d(pago)
        ctx.pagos.append(
            Pago(
                factura.uuid,
                monto,
                date(2026, 11, 25),
                "TRF-001",
                pago_moneda,
                d(pago_tipo_cambio),
            )
        )
    if rep is not None:
        ctx.complementos.append(rep)
    return ctx


@dataclass
class Caso:
    id: str
    titulo: str
    sector: str
    factura: Factura
    contexto: Contexto
    esperado_estado: str
    esperados: tuple[str, ...]
    nota: str = ""
    tipo_gasto: str = "servicios"
    setup: Setup | None = None
    evidencia_esperada: dict[str, str] = field(default_factory=dict)


def _rep(
    uuid_rep: str,
    factura: Factura,
    *,
    imp_pagado: str,
    saldo_anterior: str,
    saldo_insoluto: str,
    monto_total: str,
    parcialidad: int = 1,
    moneda: str = "MXN",
    moneda_dr: str = "MXN",
    tipo_cambio: str = "1",
    equivalencia: str = "1",
) -> ComplementoPago:
    return ComplementoPago(
        uuid=uuid_rep,
        rfc_emisor=factura.rfc_emisor,
        rfc_receptor=factura.rfc_receptor,
        fecha_pago=date(2026, 11, 25),
        forma_pago="03",
        moneda=moneda,
        tipo_cambio=d(tipo_cambio),
        monto_total_pagos=d(monto_total),
        doctos=[
            DoctoRelacionado(
                uuid=factura.uuid,
                moneda_dr=moneda_dr,
                equivalencia_dr=d(equivalencia),
                num_parcialidad=parcialidad,
                imp_pagado=d(imp_pagado),
                saldo_anterior=d(saldo_anterior),
                saldo_insoluto=d(saldo_insoluto),
            )
        ],
    )


# --- política de prueba (Setup por escenario) -------------------------------
# Igual que en producción: la política se fija antes de auditar, no se deduce
# de la factura. Cada escenario cambia solo lo que el caso necesita probar.
SETUP_MATERIALES = Setup(
    tolerancias={
        "servicios": Tolerancia(0),
        "materiales": Tolerancia(200),
        "flete": Tolerancia(300),
    }
)
SETUP_CENTAVOS = Setup(
    tolerancias={
        "servicios": Tolerancia(0, d("0.50")),
        "materiales": Tolerancia(200),
    }
)
SETUP_SOLO_SERVICIOS = Setup(tolerancias={"servicios": Tolerancia(0)})
SETUP_DIVISAS_DOCUMENTO = Setup(
    moneda_base="MXN",
    fuente_tipos_cambio="documento",
    tipos_cambio={"USD": d("18.50")},
    tolerancias={"servicios": Tolerancia(0), "materiales": Tolerancia(200)},
)
SETUP_DIVISAS_FIJAS = Setup(
    moneda_base="MXN",
    fuente_tipos_cambio="setup",
    tipos_cambio={"USD": d("18.50")},
    tolerancias={"servicios": Tolerancia(0)},
)
SETUP_SIN_USD = Setup(
    moneda_base="MXN",
    fuente_tipos_cambio="setup",
    tipos_cambio={},
    tolerancias={"servicios": Tolerancia(0)},
)


def resumen_setup(setup: Setup | None) -> dict:
    """Setup efectivo del caso, en texto legible para el JSON y los expedientes."""
    s = Setup() if setup is None else setup
    return {
        "moneda_base": s.moneda_base,
        "fuente_tipos_cambio": s.fuente_tipos_cambio,
        "tipos_cambio": {k: format(v, "f") for k, v in s.tipos_cambio.items()},
        "tolerancias": {
            k: {"puntos_base": t.puntos_base, "centavos_fijos": format(t.centavos_fijos, "f")}
            for k, t in sorted(s.tolerancias.items())
        },
    }
