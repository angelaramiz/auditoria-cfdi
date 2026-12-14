"""Pruebas de conciliación exacta y del Setup.

Se prueba lo que puede salir caro en producción:

- Límites de tolerancia al centavo (dentro alerta, un centavo más bloquea).
- Monedas distintas consolidadas en la moneda base configurada.
- REP en divisa: ``ImpPagado / EquivalenciaDR × TipoCambioP`` contra
  ``MontoTotalPagos``, con el intervalo exacto de redondeo.
- Cadena de saldos entre varias parcialidades.
- Tesorería contra complementos de pago.
- Setup inmutable y validado al arrancar, no a media operación.
- Propiedades aleatorias con verdad calculada en centavos enteros del test,
  no con el código que se está probando.

Corre con: python pruebas_conciliacion.py
"""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from complementos import validar_cadena_rep, validar_rep
from conciliacion import conciliar, conciliar_detalle
from configuracion import (
    ConfiguracionInvalida,
    Setup,
    TipoGastoNoConfigurado,
    Tolerancia,
    cargar_setup,
)
from dinero import (
    TipoCambioInvalido,
    centavos,
    convertir_a_mxn,
    d,
    q,
    q_fraccion,
    sumar,
)
from dominio import (
    ComplementoPago,
    Concepto,
    Contexto,
    Cotizacion,
    DoctoRelacionado,
    Factura,
    Pago,
)
from gates import auditar

RFC_EMISOR = "NDI150203K21"
RFC_RECEPTOR = "GHA180912Q34"
FECHA = date(2026, 11, 20)

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def _pesos(centavos_enteros: int) -> Decimal:
    return (Decimal(centavos_enteros) / Decimal(100)).quantize(Decimal("0.01"))


def _uuid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _factura(
    total="1160.00",
    *,
    uuid: str | None = None,
    moneda: str = "MXN",
    tipo_cambio="1",
    metodo: str = "PUE",
    tipo: str = "I",
    conceptos: list[Concepto] | None = None,
    sub_total=None,
    iva=None,
) -> Factura:
    return Factura(
        uuid=uuid or _uuid(1),
        rfc_emisor=RFC_EMISOR,
        nombre_emisor="PROVEEDOR SA DE CV",
        rfc_receptor=RFC_RECEPTOR,
        fecha=FECHA,
        sub_total=d(total if sub_total is None else sub_total),
        descuento=d("0"),
        total=d(total),
        iva_trasladado=d(iva if iva is not None else "0"),
        moneda=moneda,
        tipo_cambio=d(tipo_cambio),
        metodo_pago=metodo,
        forma_pago="03" if metodo == "PUE" else "99",
        tipo=tipo,
        conceptos=conceptos or [],
    )


def _ctx(f: Factura) -> Contexto:
    return Contexto(facturas_por_uuid={f.uuid: f})


def _oc(
    ctx: Contexto,
    f: Factura,
    monto=None,
    moneda: str = "MXN",
    tc="1",
    folio: str = "OC-001",
    aprobada: bool = True,
) -> None:
    ctx.cotizaciones[f.uuid] = Cotizacion(
        folio=folio,
        rfc_proveedor=RFC_EMISOR,
        monto=d(f.total if monto is None else monto),
        aprobada=aprobada,
        moneda=moneda,
        tipo_cambio=d(tc),
    )


def _pago(
    ctx: Contexto,
    f: Factura,
    monto=None,
    moneda: str = "MXN",
    tc="1",
    ref: str = "TRF-001",
) -> None:
    ctx.pagos.append(
        Pago(
            uuid_factura=f.uuid,
            monto=d(f.total if monto is None else monto),
            fecha=date(2026, 11, 25),
            referencia=ref,
            moneda=moneda,
            tipo_cambio=d(tc),
        )
    )


def _rep(
    uuid_rep: str,
    f: Factura,
    *,
    imp,
    saldo_ant,
    saldo_insol,
    total=None,
    parcialidad: int = 1,
    moneda: str | None = None,
    moneda_dr: str | None = None,
    tc="1",
    eq="1",
) -> ComplementoPago:
    return ComplementoPago(
        uuid=uuid_rep,
        rfc_emisor=f.rfc_emisor,
        rfc_receptor=f.rfc_receptor,
        fecha_pago=date(2026, 11, 25),
        forma_pago="03",
        moneda=moneda or f.moneda,
        tipo_cambio=d(tc),
        monto_total_pagos=d(imp if total is None else total),
        doctos=[
            DoctoRelacionado(
                uuid=f.uuid,
                moneda_dr=moneda_dr or f.moneda,
                equivalencia_dr=d(eq),
                num_parcialidad=parcialidad,
                imp_pagado=d(imp),
                saldo_anterior=d(saldo_ant),
                saldo_insoluto=d(saldo_insol),
            )
        ],
    )


def _codigos(hallazgos) -> list[str]:
    return [h.codigo for h in hallazgos]


# --- 1. Dinero exacto -------------------------------------------------------
def test_dinero_exacto() -> None:
    print("Dinero exacto: centavos, half-up, sin float")
    revisar(q("0.005") == Decimal("0.01"), "0.005 redondea a 0.01 (half-up)")
    revisar(q("2.675") == Decimal("2.68"), "2.675 redondea a 2.68")
    revisar(centavos("1.005") == 101, "1.005 son 101 centavos")
    revisar(q("-0.005") == Decimal("-0.01"), "empate negativo redondea lejos de cero")
    revisar(sumar("0.10", "0.20") == Decimal("0.30"), "0.10 + 0.20 da 0.30 exacto")

    try:
        d(0.1)
        rechazo_float = False
    except TypeError:
        rechazo_float = True
    revisar(rechazo_float, "d() rechaza float en la frontera del dinero")

    try:
        d(True)
        rechazo_bool = False
    except TypeError:
        rechazo_bool = True
    revisar(rechazo_bool, "d() rechaza booleanos")

    revisar(convertir_a_mxn("100", "USD", "17.5") == Decimal("1750.00"), "USD 100 a 17.50 son $1,750.00")
    revisar(q_fraccion(Fraction(1, 3)) == Decimal("0.33"), "1/3 se reporta como 0.33")
    revisar(q_fraccion(Fraction(2, 3)) == Decimal("0.67"), "2/3 se reporta como 0.67")

    try:
        convertir_a_mxn("100", "MXN", "17.5")
        rechazo_mxn = False
    except TipoCambioInvalido:
        rechazo_mxn = True
    revisar(rechazo_mxn, "MXN con tipo de cambio distinto de 1 se rechaza")

    try:
        convertir_a_mxn("100", "USD", "0")
        rechazo_cero = False
    except TipoCambioInvalido:
        rechazo_cero = True
    revisar(rechazo_cero, "divisa con tipo de cambio 0 se rechaza")

    concepto = Concepto("81111500", "Tres piezas", d("3"), d("0.335"))
    revisar(concepto.importe == Decimal("1.01"), "concepto 3 × 0.335 redondea 1.005 a 1.01 (half-up)")
    concepto_tie = Concepto("81111500", "Fracción", d("1"), d("0.125"))
    revisar(concepto_tie.importe == Decimal("0.13"), "concepto 0.125 redondea a 0.13 (half-up, no half-even)")


# --- 2. Tolerancias y Setup -------------------------------------------------
def test_tolerancias_al_centavo() -> None:
    print("Tolerancias: límite exacto al centavo")
    setup_mat = Setup(tolerancias={"materiales": Tolerancia(200)})

    f = _factura("1020.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1000.00")
    _pago(ctx, f, "1020.00")
    r = conciliar_detalle(f, ctx, "materiales", setup_mat)
    revisar(_codigos(r.hallazgos) == ["CONC_TOLERANCIA"], "2% de 1000 = 20.00: diferencia de 20.00 es alerta, no bloqueo")
    revisar(r.oc is not None and r.oc.diferencia == Decimal("20.00") and r.oc.tolerancia == Decimal("20.00"), "la evidencia dice diferencia 20.00 y tolerancia 20.00")
    revisar(r.oc is not None and not r.oc.excede, "20.00 no excede la tolerancia")

    f = _factura("1020.01")
    ctx = _ctx(f)
    _oc(ctx, f, "1000.00")
    _pago(ctx, f, "1020.01")
    r = conciliar_detalle(f, ctx, "materiales", setup_mat)
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "un centavo más (20.01) bloquea")
    revisar(r.oc is not None and r.oc.excede and r.oc.diferencia == Decimal("20.01"), "la evidencia marca excede y diferencia 20.01")

    # 2% de 333.33 = 6.6666 -> se redondea half-up a 6.67
    f = _factura("340.00")
    ctx = _ctx(f)
    _oc(ctx, f, "333.33")
    _pago(ctx, f, "340.00")
    r = conciliar_detalle(f, ctx, "materiales", setup_mat)
    revisar(_codigos(r.hallazgos) == ["CONC_TOLERANCIA"] and r.oc.tolerancia == Decimal("6.67"), "tolerancia 6.6666 se redondea a 6.67 y permite diferencia 6.67")

    f = _factura("340.01")
    ctx = _ctx(f)
    _oc(ctx, f, "333.33")
    _pago(ctx, f, "340.01")
    r = conciliar_detalle(f, ctx, "materiales", setup_mat)
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "diferencia 6.68 contra límite 6.67 bloquea")

    # Tolerancia fija en centavos, configurada en Setup
    setup_fijo = Setup(tolerancias={"servicios": Tolerancia(0, "0.50")})
    f = _factura("100.50")
    ctx = _ctx(f)
    _oc(ctx, f, "100.00")
    _pago(ctx, f, "100.50")
    r = conciliar_detalle(f, ctx, "servicios", setup_fijo)
    revisar(_codigos(r.hallazgos) == ["CONC_TOLERANCIA"] and r.oc.tolerancia == Decimal("0.50"), "50 centavos fijos permiten diferencia de 0.50")

    f = _factura("100.51")
    ctx = _ctx(f)
    _oc(ctx, f, "100.00")
    _pago(ctx, f, "100.51")
    r = conciliar_detalle(f, ctx, "servicios", setup_fijo)
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "51 centavos contra 50 configurados bloquea")

    # Servicios por omisión: tolerancia cero, sin excepción silenciosa
    f = _factura("1160.01")
    ctx = _ctx(f)
    _oc(ctx, f, "1160.00")
    _pago(ctx, f, "1160.01")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "servicios: un centavo de diferencia bloquea")

    # Tipo de gasto no configurado: bloquea, no supone tolerancia cero
    f = _factura("1160.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1160.00")
    _pago(ctx, f, "1160.00")
    r = conciliar_detalle(f, ctx, "viajes")
    revisar(_codigos(r.hallazgos) == ["CONC_TIPO_GASTO_NO_CONFIGURADO"], "tipo de gasto ausente en Setup bloquea")
    revisar(r.oc is None, "sin tipo de gasto configurado no se compara contra la OC")

    setup_viajes = Setup(tolerancias={"viajes": Tolerancia(0)})
    r = conciliar_detalle(f, ctx, "viajes", setup_viajes)
    revisar(r.hallazgos == [], "con el tipo de gasto configurado en Setup, la misma factura pasa")

    for malo, etiqueta in [((-1, "0"), "puntos base negativos"), ((0, "-0.01"), "centavos fijos negativos")]:
        try:
            Tolerancia(*malo)
            rechazo = False
        except ConfiguracionInvalida:
            rechazo = True
        revisar(rechazo, f"Tolerancia rechaza {etiqueta}")


# --- 3. Moneda base y fuente de tipos de cambio -----------------------------
def test_oc_multimoneda() -> None:
    print("OC vs factura en monedas distintas")
    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "USD 100 a 18.50 contra OC de $1,850.00 cuadra sin hallazgos")
    revisar(r.oc is not None and r.oc.moneda == "MXN" and r.oc.diferencia == Decimal("0.00"), "la comparación se reporta en moneda base MXN con diferencia 0.00")

    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "1800.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "OC de $1,800 contra factura de USD 100 a 18.50 bloquea")
    revisar(r.oc.diferencia == Decimal("50.00") and r.oc.monto_oc == Decimal("1800.00") and r.oc.monto_factura == Decimal("1850.00"), "la evidencia trae $1,800.00, $1,850.00 y diferencia $50.00")

    # Misma divisa: manda el importe nominal, sin ruido de tipo de cambio
    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "100.00", "USD", tc="18.00")
    _pago(ctx, f, "100.00", "USD", tc="18.50")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "OC en USD 100 contra factura USD 100 cuadra aunque el TC histórico difiera (fuente documento)")
    revisar(r.oc is not None and r.oc.moneda == "USD" and r.oc.monto_oc == Decimal("100.00"), "la comparación queda en USD, no en pesos")

    # Fuente de tipos de cambio = setup: manda la tabla, el documento distinto bloquea
    setup_tasa = Setup(fuente_tipos_cambio="setup", tipos_cambio={"USD": "18.50"})
    f = _factura("100.00", moneda="USD", tipo_cambio="17.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios", setup_tasa)
    revisar(_codigos(r.hallazgos) == ["CONC_TIPO_CAMBIO_DISTINTO"], "con fuente setup, factura a TC 17.00 contra Setup 18.50 bloquea")
    revisar(r.hallazgos[0].esperado == "18.50" and r.hallazgos[0].encontrado == "17.00", "el hallazgo muestra tasa configurada 18.50 contra declarada 17.00")
    revisar(r.oc is not None and r.oc.diferencia == Decimal("0.00"), "la comparación usa la tasa de Setup: USD 100 × 18.50 = $1,850.00")

    f = _factura("100.00", moneda="USD", tipo_cambio="17.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1700.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_DIFERENCIA_OC"], "con fuente documento, la misma factura se compara a TC 17.00 ($1,700) y bloquea")
    revisar(r.oc is not None and r.oc.monto_factura == Decimal("1700.00"), "la comparación con fuente documento usa el TC declarado: $1,700.00")

    # Fuente setup sin la divisa configurada: bloquea, no adivina
    setup_vacio = Setup(fuente_tipos_cambio="setup")
    f = _factura("100.00", moneda="USD", tipo_cambio="17.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios", setup_vacio)
    revisar(r.oc is None and "CONC_MONEDA_INVALIDA" in _codigos(r.hallazgos), "fuente setup sin USD configurado bloquea con CONC_MONEDA_INVALIDA")

    # Moneda base configurable (EUR) con tabla de tasas contra MXN
    setup_eur = Setup(
        moneda_base="EUR",
        fuente_tipos_cambio="setup",
        tipos_cambio={"USD": "18.50", "EUR": "20.00"},
    )
    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "92.50", "EUR", tc="20.00")
    _pago(ctx, f, "100.00", "USD", tc="18.50")
    r = conciliar_detalle(f, ctx, "servicios", setup_eur)
    revisar(r.hallazgos == [], "con moneda base EUR: USD 100 ($1,850) contra OC EUR 92.50 (€1,850) cuadra")
    revisar(r.oc is not None and r.oc.moneda == "EUR" and r.oc.diferencia == Decimal("0.00"), "la comparación se reporta en EUR, la moneda base configurada")

    # Moneda base USD: el Setup exige la tasa de la moneda base contra MXN
    setup_usd = Setup(
        moneda_base="USD",
        fuente_tipos_cambio="setup",
        tipos_cambio={"USD": "18.50"},
    )
    f = _factura("1850.00", moneda="MXN", tipo_cambio="1")
    ctx = _ctx(f)
    _oc(ctx, f, "100.00", "USD", tc="18.50")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios", setup_usd)
    revisar(r.hallazgos == [], "con moneda base USD: factura MXN 1,850 contra OC USD 100 a 18.50 cuadra")
    revisar(r.oc is not None and r.oc.moneda == "USD" and r.oc.diferencia == Decimal("0.00"), "la comparación se reporta en USD")


# --- 4. Pagos en moneda distinta -------------------------------------------
def test_pagos_multimoneda() -> None:
    print("Pagos: conversión exacta a la moneda de la factura")
    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "factura USD 100 pagada con $1,850.00 MXN a 18.50 pasa")
    revisar(r.pagos.pagado_interno == Decimal("100.00") and not r.pagos.sobrepago, "el pago se reporta como USD 100.00, sin sobrepago")

    f = _factura("100.00", moneda="USD", tipo_cambio="18.50")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.01", "MXN")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_SOBREPAGO"], "un centavo de más en MXN sobrepaga la factura en USD")
    revisar(r.pagos.sobrepago and r.pagos.pagado_interno == Decimal("100.00"), "sobrepago marcado; el importe reportado a centavos es 100.00")

    f = _factura("1850.00", moneda="MXN", tipo_cambio="1")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "100.00", "USD", tc="18.50")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [] and r.pagos.pagado_interno == Decimal("1850.00"), "factura MXN 1,850 pagada con USD 100 a 18.50 pasa exacto")

    # Misma divisa: un TC distinto no convierte un pago exacto en sobrepago
    f = _factura("100.00", moneda="USD", tipo_cambio="18.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1800.00", "MXN")
    _pago(ctx, f, "100.00", "USD", tc="19.00")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [] and not r.pagos.sobrepago, "factura USD 100 pagada con USD 100 a otro TC no es sobrepago")
    revisar(r.pagos.pagado_interno == Decimal("100.00"), "el pago en misma divisa se reporta nominal: USD 100.00")

    # PUE con pago incompleto: alerta explícita
    f = _factura("1160.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1160.00")
    _pago(ctx, f, "500.00")
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_PUE_PAGO_PARCIAL"], "PUE con pago de 500 contra 1,160 alerta pago parcial")
    revisar(r.hallazgos[0].gravedad == "ALERTA", "pago parcial PUE es alerta, no bloqueo")


# --- 5. REP: monto total, divisas, totales --------------------------------
def test_rep_multimoneda() -> None:
    print("REP: MontoTotalPagos en pesos y aritmética de parcialidades")

    # REP en USD con Total en MXN: 11,600 USD × 19.6772 = 228,255.52
    f = _factura("11600.00", moneda="USD", tipo_cambio="19.6772", metodo="PPD")
    ctx = _ctx(f)
    _oc(ctx, f, "11600.00", "USD", tc="19.6772")
    _pago(ctx, f, "11600.00", "USD")
    rep = _rep(
        "REP-USD", f,
        imp="11600.00", saldo_ant="11600.00", saldo_insol="0.00",
        total="228255.52", moneda="USD", tc="19.6772", eq="1",
    )
    revisar(validar_rep(rep, ctx) == [], "REP en USD: 11,600 × 19.6772 = $228,255.52 cuadra")
    ctx.complementos.append(rep)
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "factura PPD en USD con pago y REP correctos concilia limpio")
    revisar(r.pagos.pagado_rep == Decimal("11600.00") and r.pagos.coincide_rep is True, "pagado del REP en USD 11,600.00 coincide con tesorería")

    rep_malo = _rep(
        "REP-USD-MALO", f,
        imp="11600.00", saldo_ant="11600.00", saldo_insol="0.00",
        total="228255.51", moneda="USD", tc="19.6772", eq="1",
    )
    hallazgos = validar_rep(rep_malo, ctx)
    revisar(_codigos(hallazgos) == ["REP_MONTO_TOTAL"], "un centavo abajo en MontoTotalPagos bloquea")
    revisar(hallazgos[0].esperado == "$228,255.52" and hallazgos[0].encontrado == "$228,255.51", "el hallazgo muestra $228,255.52 esperado contra $228,255.51 encontrado")

    # Factura USD pagada en MXN: EquivalenciaDR = USD por MXN; ImpPagado / eq = MXN
    f = _factura("100.00", moneda="USD", tipo_cambio="18.50", metodo="PPD")
    ctx = _ctx(f)
    _oc(ctx, f, "1850.00", "MXN")
    _pago(ctx, f, "1850.00", "MXN")
    rep = _rep(
        "REP-MXN", f,
        imp="100.00", saldo_ant="100.00", saldo_insol="0.00",
        total="1850.00", moneda="MXN", tc="1", eq="0.0540540541",
    )
    revisar(validar_rep(rep, ctx) == [], "REP con pago en MXN sobre factura USD: 100 / 0.0540540541 = $1,850.00 entra en el intervalo de centavos")
    ctx.complementos.append(rep)
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [] and r.pagos.coincide_rep is True, "factura USD 100 pagada en MXN con REP cuadra con tesorería")

    rep_malo = _rep(
        "REP-MXN-MALO", f,
        imp="100.00", saldo_ant="100.00", saldo_insol="0.00",
        total="1850.02", moneda="MXN", tc="1", eq="0.0540540541",
    )
    hallazgos = validar_rep(rep_malo, ctx)
    revisar(_codigos(hallazgos) == ["REP_MONTO_TOTAL"], "REP en MXN con total fuera del intervalo de redondeo bloquea")
    revisar(hallazgos[0].esperado == "entre $1,849.99 y $1,850.00", "con la equivalencia declarada, el intervalo exacto es $1,849.99 a $1,850.00")
    revisar(validar_rep(_rep(
        "REP-MXN-BORDE", f,
        imp="100.00", saldo_ant="100.00", saldo_insol="0.00",
        total="1850.00", moneda="MXN", tc="1", eq="0.0540540541",
    ), ctx) == [], "un centavo arriba del exacto ($1,850.00) todavía cabe en el intervalo de redondeo")

    # Factura USD 111.47 pagada en EUR: pago 100 EUR × 1.1147 USD/EUR = 111.47 USD;
    # Total en pesos = 111.47 / 1.1147 × 19.00 = $1,900.00
    f = _factura("111.47", moneda="USD", tipo_cambio="18.50", metodo="PPD")
    ctx = _ctx(f)
    rep = _rep(
        "REP-EUR", f,
        imp="111.47", saldo_ant="111.47", saldo_insol="0.00",
        total="1900.00", moneda="EUR", tc="19.00", eq="1.1147",
    )
    revisar(validar_rep(rep, ctx) == [], "REP en EUR: 111.47 / 1.1147 × 19.00 = $1,900.00 cuadra exacto")
    rep_malo = _rep(
        "REP-EUR-MALO", f,
        imp="111.47", saldo_ant="111.47", saldo_insol="0.00",
        total="1900.01", moneda="EUR", tc="19.00", eq="1.1147",
    )
    revisar(_codigos(validar_rep(rep_malo, ctx)) == ["REP_MONTO_TOTAL"], "REP en EUR con total $1,900.01 bloquea")

    # Equivalencia distinta de 1 con misma moneda: bloqueo
    f = _factura("1160.00", metodo="PPD")
    ctx = _ctx(f)
    rep = _rep("REP-EQ", f, imp="1160.00", saldo_ant="1160.00", saldo_insol="0.00", total="1160.00", eq="1.01")
    hallazgos = validar_rep(rep, ctx)
    revisar("REP_EQUIVALENCIA" in _codigos(hallazgos) and hallazgos[0].gravedad == "BLOQUEO", "equivalencia 1.01 con misma moneda es bloqueo")

    # Moneda del documento relacionado distinta a la factura: bloqueo
    rep = _rep(
        "REP-MONEDA", f,
        imp="1160.00", saldo_ant="1160.00", saldo_insol="0.00",
        total="1160.00", moneda_dr="USD", eq="1",
    )
    hallazgos = validar_rep(rep, ctx)
    revisar(_codigos(hallazgos) == ["REP_MONEDA_DR"] and hallazgos[0].gravedad == "BLOQUEO", "MonedaDR distinta a la factura bloquea")
    ctx_moneda = _ctx(f)
    _oc(ctx_moneda, f, "1160.00")
    _pago(ctx_moneda, f, "1160.00")
    ctx_moneda.complementos = [rep]
    r_moneda = conciliar_detalle(f, ctx_moneda, "servicios")
    revisar("CONC_PAGO_NO_COINCIDE" not in _codigos(r_moneda.hallazgos) and r_moneda.pagos.coincide_rep is None, "con MonedaDR distinta no se compara tesorería contra importes no comparables")

    # Tipo de cambio inválido en REP
    rep = _rep("REP-TC", f, imp="1160.00", saldo_ant="1160.00", saldo_insol="0.00", total="1160.00", tc="1.01")
    hallazgos = validar_rep(rep, ctx)
    revisar(_codigos(hallazgos) == ["REP_TIPO_CAMBIO"], "MXN con TipoCambioP 1.01 bloquea")

    # Pago en cero o negativo
    rep = _rep("REP-CERO", f, imp="0.00", saldo_ant="1160.00", saldo_insol="1160.00", total="0.00")
    hallazgos = validar_rep(rep, ctx)
    revisar("REP_PAGO_INVALIDO" in _codigos(hallazgos), "ImpPagado en cero bloquea")


# --- 6. Cadena de parcialidades --------------------------------------------
def test_cadena_rep() -> None:
    print("Cadena de saldos entre parcialidades")
    f = _factura("1000.00", metodo="PPD")
    ctx = _ctx(f)
    _oc(ctx, f, "1000.00")
    _pago(ctx, f, "1000.00")
    r1 = _rep("R1", f, imp="400.00", saldo_ant="1000.00", saldo_insol="600.00", total="400.00", parcialidad=1)
    r2 = _rep("R2", f, imp="600.00", saldo_ant="600.00", saldo_insol="0.00", total="600.00", parcialidad=2)
    ctx.complementos = [r1, r2]
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "dos parcialidades 400 + 600 sobre 1,000 concilian sin hallazgos")
    revisar(validar_cadena_rep(f, ctx) == [] and validar_rep(r1, ctx) == [] and validar_rep(r2, ctx) == [], "cada REP y la cadena pasan")
    revisar(r.pagos.coincide_rep is True and r.pagos.pagado_rep == Decimal("1000.00"), "suma de REP = 1,000.00 = pagos internos")

    # Eslabón roto: la parcialidad 2 arranca en 500 en lugar de 600.
    # Cada REP es válido por separado; solo la cadena lo detecta.
    ctx2 = _ctx(f)
    _oc(ctx2, f, "1000.00")
    _pago(ctx2, f, "900.00")
    r2_roto = _rep("R2B", f, imp="500.00", saldo_ant="500.00", saldo_insol="0.00", total="500.00", parcialidad=2)
    ctx2.complementos = [r1, r2_roto]
    revisar(validar_rep(r1, ctx2) == [] and validar_rep(r2_roto, ctx2) == [], "cada REP roto pasa su validación individual")
    r = conciliar_detalle(f, ctx2, "servicios")
    cadena = [h for h in r.hallazgos if h.codigo == "REP_CADENA_SALDOS"]
    revisar(len(cadena) == 1, "la cadena detecta el eslabón roto una sola vez")
    revisar(cadena[0].esperado == "$600.00" and cadena[0].encontrado == "$500.00", "esperado $600.00 (insoluto anterior), encontrado $500.00")
    revisar(_codigos(r.hallazgos) == ["REP_CADENA_SALDOS"] and r.pagos.coincide_rep is True, "el único hueco es la cadena: tesorería y suma de REP sí coinciden en 900.00")

    # Primera parcialidad no arranca en el total de la factura
    ctx3 = _ctx(f)
    _oc(ctx3, f, "1000.00")
    _pago(ctx3, f, "400.00")
    r1_malo = _rep("R1M", f, imp="400.00", saldo_ant="900.00", saldo_insol="500.00", total="400.00", parcialidad=1)
    ctx3.complementos = [r1_malo]
    r = conciliar_detalle(f, ctx3, "servicios")
    cadena = [h for h in r.hallazgos if h.codigo == "REP_CADENA_SALDOS"]
    revisar(len(cadena) == 1 and cadena[0].esperado == "$1,000.00" and cadena[0].encontrado == "$900.00", "primera parcialidad con saldo anterior 900 contra total 1,000 bloquea")

    # Parcialidad duplicada
    ctx4 = _ctx(f)
    _oc(ctx4, f, "1000.00")
    _pago(ctx4, f, "1000.00")
    r2_dup = _rep("R2D", f, imp="600.00", saldo_ant="600.00", saldo_insol="0.00", total="600.00", parcialidad=1)
    ctx4.complementos = [r1, r2_dup]
    r = conciliar_detalle(f, ctx4, "servicios")
    revisar(_codigos(r.hallazgos) == ["REP_PARCIALIDAD"], "dos parcialidades número 1 bloquean por parcialidad duplicada")
    revisar("REP_CADENA_SALDOS" not in _codigos(r.hallazgos), "sin secuencia válida no se inventa un hallazgo de saldos")

    # Pagos previos fuera del contexto: la cadena empieza en la parcialidad 2
    ctx5 = _ctx(f)
    _oc(ctx5, f, "1000.00")
    _pago(ctx5, f, "600.00")
    ctx5.pagos_previos[f.uuid] = 1
    ctx5.complementos = [r2]
    r = conciliar_detalle(f, ctx5, "servicios")
    revisar(r.hallazgos == [] and validar_cadena_rep(f, ctx5) == [], "con una parcialidad previa registrada, la cadena continúa en la 2 sin exigir saldo inicial")

    # Hueco de parcialidad: 1 y 3 sin la 2
    ctx6 = _ctx(f)
    _oc(ctx6, f, "1000.00")
    _pago(ctx6, f, "1000.00")
    r3 = _rep("R3", f, imp="600.00", saldo_ant="600.00", saldo_insol="0.00", total="600.00", parcialidad=3)
    ctx6.complementos = [r1, r3]
    r = conciliar_detalle(f, ctx6, "servicios")
    revisar(_codigos(r.hallazgos) == ["REP_PARCIALIDAD"], "parcialidades 1 y 3 sin la 2 bloquean")


# --- 7. Tesorería contra REP ------------------------------------------------
def test_pago_contra_rep() -> None:
    print("Tesorería contra complementos de pago")
    f = _factura("1000.00", metodo="PPD")
    ctx = _ctx(f)
    _oc(ctx, f, "1000.00")
    _pago(ctx, f, "400.00", ref="TRF-1")
    _pago(ctx, f, "600.00", ref="TRF-2")
    rep = _rep("REP-1", f, imp="1000.00", saldo_ant="1000.00", saldo_insol="0.00", total="1000.00")
    ctx.complementos = [rep]
    r = conciliar_detalle(f, ctx, "servicios")
    revisar(r.hallazgos == [], "dos pagos internos (400 + 600) contra un REP de 1,000 concilian limpio")
    revisar(r.pagos.pagado_interno == Decimal("1000.00") and r.pagos.coincide_rep is True, "la evidencia suma 1,000.00 y marca coincidencia")

    ctx2 = _ctx(f)
    _oc(ctx2, f, "1000.00")
    _pago(ctx2, f, "900.00")
    ctx2.complementos = [rep]
    r = conciliar_detalle(f, ctx2, "servicios")
    revisar(_codigos(r.hallazgos) == ["CONC_PAGO_NO_COINCIDE"], "tesorería 900 contra REP 1,000 bloquea")
    revisar(r.hallazgos[0].esperado == "$1,000.00" and r.hallazgos[0].encontrado == "$900.00", "esperado $1,000.00 (REP), encontrado $900.00 (tesorería)")
    revisar(r.pagos.coincide_rep is False, "la evidencia marca que no coincide")

    # REP con dos pagos parciales en el mismo complemento
    ctx3 = _ctx(f)
    _oc(ctx3, f, "1000.00")
    _pago(ctx3, f, "400.00")
    rep2 = ComplementoPago(
        uuid="REP-2", rfc_emisor=RFC_EMISOR, rfc_receptor=RFC_RECEPTOR,
        fecha_pago=date(2026, 11, 26), forma_pago="03", moneda="MXN", tipo_cambio=d("1"),
        monto_total_pagos=d("600.00"),
        doctos=[DoctoRelacionado(uuid=f.uuid, moneda_dr="MXN", equivalencia_dr=d("1"),
                                 num_parcialidad=2, imp_pagado=d("600.00"),
                                 saldo_anterior=d("600.00"), saldo_insoluto=d("0.00"))],
    )
    ctx3.complementos = [rep2]
    ctx3.pagos_previos[f.uuid] = 1
    revisar(validar_cadena_rep(f, ctx3) == [], "REP de parcialidad 2 sobre saldo 600 es válido si la parcialidad 1 está registrada como pago previo")


# --- 8. Setup inmutable y carga --------------------------------------------
def test_setup() -> None:
    print("Setup: inmutable, validado y cargable desde JSON")
    s = Setup()
    revisar(s.moneda_base == "MXN" and s.fuente_tipos_cambio == "documento", "Setup por omisión: MXN y tipos de cambio del documento")
    revisar(set(s.tolerancias) == {"servicios", "materiales", "flete"}, "Setup por omisión trae servicios, materiales y flete")

    try:
        s.moneda_base = "USD"  # type: ignore[misc]
        inmutable = False
    except Exception:
        inmutable = True
    revisar(inmutable, "Setup es inmutable: no se cambia la moneda a media operación")

    try:
        s.tolerancias["servicios"] = Tolerancia(9999)  # type: ignore[index]
        congelado = False
    except TypeError:
        congelado = True
    revisar(congelado, "la tabla de tolerancias del Setup está congelada")

    s2 = Setup.desde_dict(
        {
            "moneda_base": "MXN",
            "fuente_tipos_cambio": "documento",
            "tipos_cambio": {"USD": "18.50"},
            "tolerancias": {
                "servicios": {"puntos_base": 0, "centavos_fijos": "0.00"},
                "materiales": {"puntos_base": 250},
                "flete": {"puntos_base": 300},
            },
        }
    )
    revisar(s2.tolerancia_para("materiales").puntos_base == 250, "Setup.desde_dict convierte tolerancias a Tolerancia")
    revisar(s2.tipos_cambio["USD"] == Decimal("18.50"), "Setup.desde_dict guarda tipos de cambio como Decimal")
    revisar(s2.tolerancia_para("MATERIALES").puntos_base == 250, "el tipo de gasto se normaliza sin distinguir mayúsculas")

    ruta = Path(tempfile.gettempdir()) / "setup_prueba_conciliacion.json"
    ruta.write_text(
        json.dumps(
            {
                "moneda_base": "USD",
                "fuente_tipos_cambio": "setup",
                "tipos_cambio": {"USD": "18.50"},
                "tolerancias": {"servicios": {"puntos_base": 0}},
            }
        ),
        encoding="utf-8",
    )
    s3 = cargar_setup(ruta)
    ruta.unlink(missing_ok=True)
    revisar(s3.moneda_base == "USD" and s3.fuente_tipos_cambio == "setup", "cargar_setup lee moneda base y fuente desde JSON")
    revisar(s3.tolerancia_para("servicios").puntos_base == 0, "cargar_setup lee las tolerancias del JSON")

    invalidos = [
        {"campo_raro": 1},
        {"moneda_base": "PESO"},
        {"moneda_base": "XXX"},
        {"fuente_tipos_cambio": "magia"},
        {"tipos_cambio": {"MXN": "17.5"}},
        {"tipos_cambio": {"USD": "0"}},
        {"tipos_cambio": {"USD": "-18"}},
        {"tipos_cambio": {"USD": "abc"}},
        {"moneda_base": "EUR", "tipos_cambio": {}},
        {"tolerancias": {"servicios": {"puntos_base": -1}}},
        {"tolerancias": {"servicios": {"puntos_base": 1.5}}},
        {"tolerancias": {"servicios": {"campo_raro": 1}}},
        {"tolerancias": {"servicios": "mucho"}},
        {"tolerancias": "no es objeto"},
    ]
    for datos in invalidos:
        try:
            Setup.desde_dict(datos)
            rechazo = False
        except ConfiguracionInvalida:
            rechazo = True
        revisar(rechazo, f"Setup rechaza configuración inválida: {datos}")

    try:
        s.tolerancia_para("viajes")
        rechazo_tipo = False
    except TipoGastoNoConfigurado:
        rechazo_tipo = True
    revisar(rechazo_tipo, "tolerancia_para() falla explícitamente si el tipo de gasto no está configurado")


# --- 9. Puerta completa: el Setup llega hasta G4 ----------------------------
def test_gates_usan_setup() -> None:
    print("La cadena completa usa el Setup recibido")
    f = Factura(
        uuid=_uuid(77),
        rfc_emisor=RFC_EMISOR,
        nombre_emisor="PROVEEDOR SA DE CV",
        rfc_receptor=RFC_RECEPTOR,
        fecha=FECHA,
        sub_total=d("1000.00"),
        descuento=d("0"),
        total=d("1160.00"),
        iva_trasladado=d("160.00"),
        metodo_pago="PUE",
        forma_pago="03",
        conceptos=[Concepto("81111500", "Licencia anual de software", d("1"), d("1000"), tasa_iva=d("0.16"))],
    )
    ctx = _ctx(f)
    _oc(ctx, f, "1160.00")
    _pago(ctx, f, "1160.00")

    a = auditar(f, ctx, setup=Setup(tolerancias={"servicios": Tolerancia(0)}))
    revisar(a.estado == "LISTO" and a.hallazgos == [], "con Setup que configura servicios, la factura limpia pasa las 6 puertas")

    a = auditar(f, ctx, setup=Setup(tolerancias={"materiales": Tolerancia(200)}))
    codigos = _codigos(a.hallazgos)
    revisar(a.estado == "EXCEPCION" and codigos == ["CONC_TIPO_GASTO_NO_CONFIGURADO"], "si el Setup no configura servicios, G4 bloquea en lugar de suponer tolerancia")

    setup_eur = Setup(
        moneda_base="EUR",
        fuente_tipos_cambio="setup",
        tipos_cambio={"EUR": "20.00"},
    )
    a = auditar(f, ctx, setup=setup_eur)
    revisar(a.estado == "LISTO" and a.hallazgos == [], "con moneda base EUR configurada, una factura MXN con OC y pago en MXN también pasa")


# --- 10. Propiedades aleatorias --------------------------------------------
def test_aleatorio_tolerancias() -> None:
    print("2000 casos aleatorios de tolerancia contra verdad en centavos enteros")
    rng = random.Random(20261214)
    setup_servicios = Setup(tolerancias={"servicios": Tolerancia(0)})
    ok = True
    detalle = ""
    for _ in range(2000):
        oc_c = rng.randint(1, 50_000_000)
        bp = rng.choice([0, 100, 200, 250, 300, 1000])
        permitido_c = (oc_c * bp + 5000) // 10000
        delta = rng.choice(
            [0, 1, -1, permitido_c, permitido_c + 1, -permitido_c, -(permitido_c + 1),
             rng.randint(-permitido_c - 2, permitido_c + 2)]
        )
        total_c = oc_c + delta
        if total_c <= 0:
            continue
        f = _factura(_pesos(total_c))
        ctx = _ctx(f)
        _oc(ctx, f, _pesos(oc_c))
        _pago(ctx, f, _pesos(total_c))
        setup = setup_servicios if bp == 0 else Setup(tolerancias={"servicios": Tolerancia(bp)})
        r = conciliar_detalle(f, ctx, "servicios", setup)
        codes = _codigos(r.hallazgos)
        if abs(delta) > permitido_c:
            esperado = ["CONC_DIFERENCIA_OC"]
        elif delta != 0:
            esperado = ["CONC_TOLERANCIA"]
        else:
            esperado = []
        if (
            codes != esperado
            or r.oc is None
            or r.oc.diferencia != _pesos(delta)
            or r.oc.tolerancia != _pesos(permitido_c)
            or r.oc.excede != (abs(delta) > permitido_c)
        ):
            ok = False
            detalle = f"oc={oc_c} bp={bp} delta={delta} codes={codes} esperado={esperado}"
            break
    revisar(ok, f"2000/2000 límites de tolerancia exactos {detalle}".strip())


def test_aleatorio_cadenas_rep() -> None:
    print("1000 cadenas aleatorias de parcialidades")
    rng = random.Random(20261215)
    ok = True
    detalle = ""
    for i in range(1000):
        k = rng.randint(1, 5)
        total_c = rng.randint(k, 10_000_000)
        if k == 1:
            partes = [total_c]
        else:
            cortes = sorted(rng.sample(range(1, total_c), k - 1))
            partes = [cortes[0]] + [cortes[j] - cortes[j - 1] for j in range(1, len(cortes))] + [total_c - cortes[-1]]
        f = _factura(_pesos(total_c), uuid=_uuid(1000 + i), metodo="PPD")
        ctx = _ctx(f)
        _oc(ctx, f, _pesos(total_c))
        _pago(ctx, f, _pesos(total_c))
        saldo = total_c
        reps: list[ComplementoPago] = []
        for n, parte in enumerate(partes, start=1):
            insoluto = saldo - parte
            rep = _rep(
                f"REP-{i}-{n}", f,
                imp=_pesos(parte), saldo_ant=_pesos(saldo), saldo_insol=_pesos(insoluto),
                total=_pesos(parte), parcialidad=n,
            )
            reps.append(rep)
            saldo = insoluto
        ctx.complementos = reps
        r = conciliar_detalle(f, ctx, "servicios")
        if r.hallazgos or saldo != 0 or r.pagos.coincide_rep is not True:
            ok = False
            detalle = f"caso {i}: total={total_c} partes={partes} hallazgos={_codigos(r.hallazgos)}"
            break
        for rep in reps:
            if validar_rep(rep, ctx):
                ok = False
                detalle = f"caso {i}: validar_rep individual falló"
                break
        if not ok:
            break
        # Romper el saldo insoluto de una parcialidad debe detectarse siempre
        j = rng.randrange(len(reps))
        docto = reps[j].doctos[0]
        docto.saldo_insoluto = docto.saldo_insoluto + Decimal("0.01")
        r_roto = conciliar_detalle(f, ctx, "servicios")
        # Igual que la puerta G4: conciliación más validación de cada REP.
        codes = _codigos(r_roto.hallazgos) + [
            h.codigo for rep in reps for h in validar_rep(rep, ctx)
        ]
        if not ({"REP_SALDO_INSOLUTO", "REP_CADENA_SALDOS"} & set(codes)):
            ok = False
            detalle = f"caso {i}: no detectó saldo roto; códigos={codes}"
            break
    revisar(ok, f"1000/1000 cadenas exactas y toda cadena rota detectada {detalle}".strip())


def test_aleatorio_divisas() -> None:
    print("500 facturas en USD pagadas en MXN contra verdad exacta")
    rng = random.Random(20261216)
    ok = True
    detalle = ""
    for i in range(500):
        usd = Decimal(rng.randint(1, 5000))
        tc = Decimal(rng.randint(1500, 2500)) / Decimal(100)
        mxn = (usd * tc).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        f = _factura(usd, uuid=_uuid(5000 + i), moneda="USD", tipo_cambio=tc, metodo="PPD")
        ctx = _ctx(f)
        _oc(ctx, f, mxn)
        _pago(ctx, f, mxn)
        eq = (Decimal("1") / tc).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
        rep = _rep(
            f"REP-FX-{i}", f,
            imp=usd, saldo_ant=usd, saldo_insol=Decimal("0.00"),
            total=mxn, moneda="MXN", tc="1", eq=eq,
        )
        ctx.complementos = [rep]
        r = conciliar_detalle(f, ctx, "servicios")
        hallazgos_rep = validar_rep(rep, ctx)
        if r.hallazgos or hallazgos_rep or r.pagos.pagado_interno != usd or r.pagos.coincide_rep is not True:
            ok = False
            detalle = f"caso {i}: usd={usd} tc={tc} mxn={mxn} conc={_codigos(r.hallazgos)} rep={_codigos(hallazgos_rep)}"
            break
    revisar(ok, f"500/500 casos USD/MXN exactos {detalle}".strip())


# --- 11. Determinismo y evidencia ------------------------------------------
def test_determinismo_y_evidencia() -> None:
    print("Determinismo y evidencia numérica")
    f = _factura("1020.00")
    ctx = _ctx(f)
    _oc(ctx, f, "1000.00")
    _pago(ctx, f, "1020.00")
    r1 = conciliar_detalle(f, ctx, "materiales")
    r2 = conciliar_detalle(f, ctx, "materiales")
    revisar(r1 == r2 and r1 is not r2, "dos corridas con los mismos datos dan exactamente el mismo resultado")
    revisar(r1.oc is not None and all(isinstance(v, Decimal) for v in (r1.oc.monto_oc, r1.oc.monto_factura, r1.oc.diferencia, r1.oc.tolerancia)), "la evidencia usa Decimal, no float")
    revisar(r1.pagos is not None and r1.pagos.pagado_interno == Decimal("1020.00") and r1.pagos.total_factura == Decimal("1020.00"), "la evidencia de pagos trae total y pagado en Decimal")
    revisar(conciliar(f, ctx, "materiales") == r1.hallazgos, "conciliar() devuelve los mismos hallazgos que conciliar_detalle()")

    f_nota = _factura("1160.00", tipo="E")
    ctx_nota = _ctx(f_nota)
    revisar(conciliar(f_nota, ctx_nota) == [] and conciliar_detalle(f_nota, ctx_nota).oc is None, "nota de crédito no se concilia contra OC")


def main() -> int:
    print("Pruebas de conciliación exacta y Setup\n")
    test_dinero_exacto()
    test_tolerancias_al_centavo()
    test_oc_multimoneda()
    test_pagos_multimoneda()
    test_rep_multimoneda()
    test_cadena_rep()
    test_pago_contra_rep()
    test_setup()
    test_gates_usan_setup()
    test_aleatorio_tolerancias()
    test_aleatorio_cadenas_rep()
    test_aleatorio_divisas()
    test_determinismo_y_evidencia()
    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        return 1
    print("Todas las pruebas de conciliación pasaron")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
