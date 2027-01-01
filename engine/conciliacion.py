"""Conciliación de tres vías: compromiso (OC/cotización), factura y pago.

Aquí no hay modelo de lenguaje ni estimaciones: cada decisión sale de una
fórmula y devuelve el importe que la sustenta. Los importes se manejan en
centavos enteros y las conversiones de moneda con fracciones exactas
(``dinero.py``). La política completa (moneda base, fuente de tipos de cambio,
tipos de gasto y tolerancias) llega en un ``Setup`` inmutable construido antes
de operar; esta función no elige nada de eso sobre la marcha.

Fórmulas
--------

Compromiso contra factura (``D`` = diferencia, ``L`` = tolerancia permitida):

- Misma moneda: ``D = total_factura - monto_oc``
- Moneda distinta: se consolidan ambos en ``Setup.moneda_base``
  (conversión exacta con ``Fraction`` y redondeo half-up al reportar)
- ``L = half_up(monto_oc_comparable × puntos_base / 10000) + centavos_fijos``
- Excede si ``|D| > L`` (bloqueo). Si ``0 < |D| <= L``, alerta. Si ``D = 0``,
  no hay hallazgo.

Pagos internos en moneda de la factura:

- ``P = Σ convertir(pago.monto → moneda de la factura)``
- Sobrepago si ``P > total_factura``.
- PUE: sin pagos registrados → alerta. Si ``0 < P < total`` → alerta de pago
  parcial.
- PPD: si hay pagos internos y doctos de REP en la misma moneda, debe cumplirse
  ``P = Σ ImpPagado(REP)``; si no, bloqueo ``CONC_PAGO_NO_COINCIDE``.

La secuencia de parcialidades y la cadena de saldos entre REP se validan en
``complementos.validar_cadena_rep``. Las tolerancias se expresan en puntos base
enteros y centavos fijos, no en porcentajes con coma flotante.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from complementos import validar_cadena_rep
from configuracion import (
    ConfiguracionInvalida,
    Setup,
    TOLERANCIAS_POR_DEFECTO,
    TipoGastoNoConfigurado,
    Tolerancia,
)
from dinero import (
    TipoCambioInvalido,
    centavos,
    d,
    de_centavos,
    monto_texto,
    q,
    q_fraccion,
)
from dominio import Contexto, Cotizacion, Factura, Hallazgo

# Compatibilidad con el nombre anterior; la política real vive en Setup.
TOLERANCIAS = TOLERANCIAS_POR_DEFECTO


@dataclass(frozen=True)
class ComparacionOC:
    """Resultado numérico de comparar la factura contra su orden de compra."""

    folio: str
    moneda: str
    monto_oc: Decimal
    monto_factura: Decimal
    diferencia: Decimal
    tolerancia: Decimal
    excede: bool


@dataclass(frozen=True)
class ResumenPagos:
    """Resultado numérico de la pata de pagos, en moneda de la factura."""

    moneda_factura: str
    total_factura: Decimal
    pagado_interno: Decimal
    pagado_rep: Decimal
    sobrepago: bool
    coincide_rep: bool | None = None


@dataclass(frozen=True)
class ResultadoConciliacion:
    """Hallazgos más la evidencia numérica que los produjo."""

    factura_uuid: str
    tipo_gasto: str
    oc: ComparacionOC | None = None
    pagos: ResumenPagos | None = None
    hallazgos: list[Hallazgo] = field(default_factory=list)


def _a_moneda_factura(
    setup: Setup, importe, moneda_origen, tipo_cambio_origen, factura: Factura
) -> Fraction:
    """Convierte un pago a la moneda de la factura como fracción exacta.

    - Misma moneda: manda el importe nominal; el tipo de cambio no altera una
      obligación en dólares pagada en dólares.
    - Moneda distinta: se cruza por la moneda base del Setup con fracciones
      exactas, sin redondear a media conversión.
    """
    moneda_factura = (factura.moneda or setup.moneda_base).upper()
    moneda_origen = (moneda_origen or setup.moneda_base).upper()

    setup.validar_tasa_documento(moneda_origen, tipo_cambio_origen)
    if moneda_origen == moneda_factura:
        return Fraction(d(importe))
    en_base = setup.fraccion_en_base(importe, moneda_origen, tipo_cambio_origen)
    factor_factura = setup.fraccion_en_base(Decimal("1"), moneda_factura, factura.tipo_cambio)
    return en_base / factor_factura


def _hallazgo_tasa_distinta(
    setup: Setup, moneda: str, tipo_cambio_documento, documento: str, causante: str
) -> Hallazgo | None:
    """En fuente ``setup``, un documento que declara otra tasa es bloqueo."""
    configurada = setup.tasa_configurada_si_difiere(moneda, tipo_cambio_documento)
    if configurada is None:
        return None
    return Hallazgo(
        "CONC_TIPO_CAMBIO_DISTINTO",
        "BLOQUEO",
        f"El tipo de cambio declarado en {documento} para {moneda} no coincide con el configurado en Setup.",
        str(configurada),
        str(d(tipo_cambio_documento)),
        causante,
        "corregir el documento o la configuración de Setup",
    )


def _comparar_oc(
    factura: Factura, cotizacion: Cotizacion, tolerancia: Tolerancia, setup: Setup
) -> tuple[ComparacionOC | None, list[Hallazgo]]:
    moneda_factura = (factura.moneda or setup.moneda_base).upper()
    moneda_oc = (cotizacion.moneda or setup.moneda_base).upper()
    try:
        setup.validar_tasa_documento(moneda_factura, factura.tipo_cambio)
        setup.validar_tasa_documento(moneda_oc, cotizacion.tipo_cambio)
        if moneda_factura == moneda_oc:
            monto_factura = q(factura.total)
            monto_oc = q(cotizacion.monto)
            moneda = moneda_factura
        else:
            monto_factura = q_fraccion(
                setup.fraccion_en_base(factura.total, moneda_factura, factura.tipo_cambio)
            )
            monto_oc = q_fraccion(
                setup.fraccion_en_base(cotizacion.monto, moneda_oc, cotizacion.tipo_cambio)
            )
            moneda = setup.moneda_base
    except (TipoCambioInvalido, ConfiguracionInvalida) as exc:
        return None, [
            Hallazgo(
                "CONC_MONEDA_INVALIDA",
                "BLOQUEO",
                f"No se puede comparar la factura con la cotización {cotizacion.folio}: {exc}",
                "moneda y tipo de cambio válidos según Setup",
                f"factura {moneda_factura} {factura.tipo_cambio} / OC {moneda_oc} {cotizacion.tipo_cambio}",
                "interno",
                "corregir moneda o tipo de cambio en la OC o en la factura",
            )
        ]

    diferencia = q(monto_factura - monto_oc)
    permitido = tolerancia.permitido(monto_oc)
    excede = abs(diferencia) > permitido
    comparacion = ComparacionOC(
        folio=cotizacion.folio,
        moneda=moneda,
        monto_oc=monto_oc,
        monto_factura=monto_factura,
        diferencia=diferencia,
        tolerancia=permitido,
        excede=excede,
    )
    hallazgos: list[Hallazgo] = []

    hallazgo_tasa = _hallazgo_tasa_distinta(
        setup, moneda_oc, cotizacion.tipo_cambio, f"la cotización {cotizacion.folio}", "interno"
    )
    if hallazgo_tasa is not None:
        hallazgos.append(hallazgo_tasa)

    if excede:
        hallazgos.append(
            Hallazgo(
                "CONC_DIFERENCIA_OC",
                "BLOQUEO",
                f"El total facturado difiere de la cotización {cotizacion.folio} en "
                f"{monto_texto(abs(diferencia), moneda)}; la tolerancia es "
                f"{monto_texto(permitido, moneda)}.",
                monto_texto(monto_oc, moneda),
                monto_texto(monto_factura, moneda),
                "proveedor",
                "solicitar sustitución o autorización de la diferencia",
            )
        )
    elif diferencia != 0:
        hallazgos.append(
            Hallazgo(
                "CONC_TOLERANCIA",
                "ALERTA",
                f"Diferencia de {monto_texto(abs(diferencia), moneda)} dentro de tolerancia "
                f"contra {cotizacion.folio} (máximo {monto_texto(permitido, moneda)}).",
                monto_texto(monto_oc, moneda),
                monto_texto(monto_factura, moneda),
                "fiscalista",
                "revisar antes de contabilizar",
            )
        )
    return comparacion, hallazgos


def conciliar_detalle(
    factura: Factura,
    ctx: Contexto,
    tipo_gasto: str = "servicios",
    setup: Setup | None = None,
) -> ResultadoConciliacion:
    """Concilia y devuelve hallazgos más los números que los sustentan.

    ``setup`` debe venir resuelto desde la configuración de la empresa. Si se
    omite se usa el Setup por omisión (MXN, tipos de cambio del documento,
    tolerancias iniciales por tipo de gasto).
    """
    setup = Setup() if setup is None else setup
    if not isinstance(setup, Setup):
        raise ConfiguracionInvalida("setup debe ser una instancia de Setup.")

    if factura.tipo != "I":
        # Una nota de crédito o un traslado no se compran: no se les exige OC.
        return ResultadoConciliacion(factura.uuid, tipo_gasto)

    rfc_empresa = str(getattr(ctx, "rfc_empresa", "") or "").strip().upper()
    es_emitida = bool(rfc_empresa) and str(factura.rfc_emisor or "").strip().upper() == rfc_empresa

    out: list[Hallazgo] = []
    moneda_factura = (factura.moneda or setup.moneda_base).upper()

    hallazgo_tasa_factura = _hallazgo_tasa_distinta(
        setup, moneda_factura, factura.tipo_cambio, "la factura", "proveedor"
    )
    if hallazgo_tasa_factura is not None:
        out.append(hallazgo_tasa_factura)

    tolerancia: Tolerancia | None = None
    try:
        tolerancia = setup.tolerancia_para(tipo_gasto)
    except TipoGastoNoConfigurado as exc:
        configurados = ", ".join(sorted(setup.tolerancias)) or "(ninguno)"
        out.append(
            Hallazgo(
                "CONC_TIPO_GASTO_NO_CONFIGURADO",
                "BLOQUEO",
                f"{exc}",
                f"tipo de gasto configurado en Setup ({configurados})",
                tipo_gasto or "vacío",
                "sistema",
                "configurar el tipo de gasto y su tolerancia en Setup antes de operar",
            )
        )

    comparacion_oc: ComparacionOC | None = None
    cotizacion = ctx.cotizaciones.get(factura.uuid)

    if not es_emitida:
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
        elif tolerancia is not None:
            comparacion_oc, hallazgos_oc = _comparar_oc(factura, cotizacion, tolerancia, setup)
            out.extend(hallazgos_oc)

    total_factura = q(factura.total)
    pagos = [p for p in ctx.pagos if p.uuid_factura == factura.uuid]

    pagado_interno = Fraction(0)
    pagos_convertibles = True
    for pago in pagos:
        hallazgo_tasa = _hallazgo_tasa_distinta(
            setup,
            pago.moneda,
            pago.tipo_cambio,
            f"el pago {pago.referencia or '(sin referencia)'}",
            "interno",
        )
        if hallazgo_tasa is not None:
            out.append(hallazgo_tasa)
        try:
            pagado_interno += _a_moneda_factura(
                setup, pago.monto, pago.moneda, pago.tipo_cambio, factura
            )
        except (TipoCambioInvalido, ConfiguracionInvalida) as exc:
            pagos_convertibles = False
            referencia = f" {pago.referencia}" if pago.referencia else ""
            out.append(
                Hallazgo(
                    "CONC_MONEDA_INVALIDA",
                    "BLOQUEO",
                    f"No se puede convertir el pago{referencia} a {moneda_factura}: {exc}",
                    "moneda y tipo de cambio válidos según Setup",
                    f"{pago.moneda} {pago.tipo_cambio}",
                    "interno",
                    "corregir moneda o tipo de cambio del pago en tesorería o en Setup",
                )
            )

    pagado_interno_dec = q_fraccion(pagado_interno)
    sobrepago = pagado_interno > Fraction(total_factura)
    if sobrepago:
        exceso = q_fraccion(pagado_interno - Fraction(total_factura))
        out.append(
            Hallazgo(
                "CONC_SOBREPAGO",
                "BLOQUEO",
                f"El pago registrado excede el total facturado en {monto_texto(exceso, moneda_factura)}.",
                monto_texto(total_factura, moneda_factura),
                monto_texto(pagado_interno_dec, moneda_factura),
                "interno",
                "revisar en tesorería, posible pago duplicado",
            )
        )

    if factura.metodo_pago == "PUE":
        if not pagos:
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
        elif pagos_convertibles and pagado_interno < Fraction(total_factura):
            faltante = q_fraccion(Fraction(total_factura) - pagado_interno)
            out.append(
                Hallazgo(
                    "CONC_PUE_PAGO_PARCIAL",
                    "ALERTA",
                    f"Factura PUE con pago registrado menor al total; faltan {monto_texto(faltante, moneda_factura)}.",
                    monto_texto(total_factura, moneda_factura),
                    monto_texto(pagado_interno_dec, moneda_factura),
                    "interno",
                    "revisar el pago en tesorería o corregir el método de pago",
                )
            )

    # Doctos de REP que aplican a esta factura, en la moneda de la factura.
    todos_los_doctos = [
        docto
        for rep in ctx.complementos
        for docto in rep.doctos
        if docto.uuid == factura.uuid
    ]
    doctos_rep = [
        docto
        for docto in todos_los_doctos
        if (docto.moneda_dr or "").upper() == moneda_factura
    ]
    # Si un docto trae otra moneda, validar_rep ya lo bloquea (REP_MONEDA_DR).
    # Comparar tesorería contra importes no comparables sería ruido encima.
    monedas_rep_comparables = len(doctos_rep) == len(todos_los_doctos)
    pagado_rep_c = sum(centavos(docto.imp_pagado) for docto in doctos_rep)
    pagado_rep = de_centavos(pagado_rep_c)
    coincide_rep: bool | None = None

    if (
        factura.metodo_pago == "PPD"
        and pagos
        and doctos_rep
        and pagos_convertibles
        and monedas_rep_comparables
    ):
        coincide_rep = pagado_interno == Fraction(pagado_rep_c, 100)
        if not coincide_rep:
            out.append(
                Hallazgo(
                    "CONC_PAGO_NO_COINCIDE",
                    "BLOQUEO",
                    "Los pagos registrados en tesorería no coinciden con los importes de los complementos de pago.",
                    monto_texto(pagado_rep, moneda_factura),
                    monto_texto(pagado_interno_dec, moneda_factura),
                    "interno",
                    "cuadrar tesorería contra los REP antes de conciliar",
                )
            )

    out.extend(validar_cadena_rep(factura, ctx))

    resumen = ResumenPagos(
        moneda_factura=moneda_factura,
        total_factura=total_factura,
        pagado_interno=pagado_interno_dec,
        pagado_rep=pagado_rep,
        sobrepago=sobrepago,
        coincide_rep=coincide_rep,
    )
    return ResultadoConciliacion(
        factura_uuid=factura.uuid,
        tipo_gasto=tipo_gasto,
        oc=comparacion_oc,
        pagos=resumen,
        hallazgos=out,
    )


def conciliar(
    factura: Factura,
    ctx: Contexto,
    tipo_gasto: str = "servicios",
    setup: Setup | None = None,
) -> list[Hallazgo]:
    """Devuelve solo los hallazgos; ``conciliar_detalle`` da también la evidencia."""
    return conciliar_detalle(factura, ctx, tipo_gasto, setup).hallazgos
