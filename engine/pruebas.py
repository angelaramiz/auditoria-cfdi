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


def _honorarios(**extra) -> Factura:
    """CFDI de honorarios de persona física (612) a persona moral, base 10,000."""
    datos = dict(
        uuid="88888888-8888-4888-8888-888888888888",
        rfc_emisor="RALA850101AB1",
        nombre_emisor="RAMIREZ LOPEZ ANGEL",
        rfc_receptor=RFC_RECEPTOR,
        fecha=date(2026, 11, 22),
        sub_total=d("10000.00"),
        descuento=d("0"),
        total=d("9533.33"),
        iva_trasladado=d("1600.00"),
        iva_retenido=d("1066.67"),
        isr_retenido=d("1000.00"),
        regimen_emisor="612",
        regimen_receptor="601",
        forma_pago="03",
        conceptos=[Concepto("80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"))],
    )
    datos.update(extra)
    return Factura(**datos)


def _buscar(hallazgos, codigo: str):
    return next((h for h in hallazgos if h.codigo == codigo), None)


def test_retenciones_honorarios() -> None:
    print("Retenciones de honorarios (ISR e IVA: 10% y 2/3)")
    from dominio import Impuesto

    # 1. Control positivo: PF 612 -> PM con 10% de ISR y 2/3 del IVA.
    totales, hallazgos = calcular(_honorarios())
    revisar(not hallazgos, "honorarios 612 con 10% de ISR y 2/3 de IVA no generan hallazgos")
    revisar(totales.total == d("9533.33"), "el total con retenciones correctas es 9533.33")

    # 2. Retención de ISR al 5% en lugar de 10%.
    _, hallazgos = calcular(_honorarios(isr_retenido=d("500.00"), total=d("10033.33")))
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_ISR_TASA" in codigos and "FISCAL_RET_ISR_IMPORTE" in codigos, "ISR al 5% falla por tasa y por importe")
    tasa = _buscar(hallazgos, "FISCAL_RET_ISR_TASA")
    revisar(tasa is not None and tasa.esperado == "10%" and tasa.encontrado == "5%", "la tasa de ISR muestra esperado 10% y encontrado 5%")
    importe = _buscar(hallazgos, "FISCAL_RET_ISR_IMPORTE")
    revisar(importe is not None and importe.esperado == "$1,000.00" and importe.encontrado == "$500.00", "el importe de ISR muestra esperado $1,000.00 y encontrado $500.00")
    revisar("FISCAL_RET_IVA_TASA" not in codigos and "FISCAL_RET_IVA_IMPORTE" not in codigos, "la retención de IVA correcta no se marca")

    # 3. Retención de IVA al 8% de la base (50% del IVA) en lugar de 2/3.
    _, hallazgos = calcular(_honorarios(iva_retenido=d("800.00"), total=d("9800.00")))
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_IVA_TASA" in codigos and "FISCAL_RET_IVA_IMPORTE" in codigos, "IVA retenido al 8% falla por tasa y por importe")
    tasa = _buscar(hallazgos, "FISCAL_RET_IVA_TASA")
    revisar(tasa is not None and tasa.esperado == "10.6667%" and tasa.encontrado == "8%", "la tasa de IVA muestra 10.6667% esperado contra 8% encontrado")
    importe = _buscar(hallazgos, "FISCAL_RET_IVA_IMPORTE")
    revisar(importe is not None and importe.esperado == "$1,066.67" and importe.encontrado == "$800.00", "el importe de IVA muestra $1,066.67 esperado contra $800.00")
    revisar("FISCAL_RET_ISR_TASA" not in codigos and "FISCAL_RET_ISR_IMPORTE" not in codigos, "la retención de ISR correcta no se marca")

    # 3b. IVA retenido al 16% completo (no se permite retener todo el IVA).
    _, hallazgos = calcular(_honorarios(iva_retenido=d("1600.00"), total=d("9000.00")))
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_IVA_TASA" in codigos and "FISCAL_RET_IVA_IMPORTE" in codigos, "retener el 100% del IVA falla por tasa y por importe")

    # 4. Retenciones omitidas.
    _, hallazgos = calcular(_honorarios(iva_retenido=d("0"), isr_retenido=d("0"), total=d("11600.00")))
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_OMITIDA_ISR" in codigos and "FISCAL_RET_OMITIDA_IVA" in codigos, "honorarios sin retenciones detectan omisión de ISR y de IVA")
    omitida = _buscar(hallazgos, "FISCAL_RET_OMITIDA_ISR")
    revisar(omitida is not None and omitida.gravedad == "BLOQUEO" and omitida.causante == "proveedor", "la omisión es bloqueo y se atribuye al proveedor")
    revisar(omitida is not None and "sustitución" in omitida.accion, "la acción pide sustituir el CFDI con retenciones")

    # 5. Frontera: IVA 8% y retención de 2/3 (533.33).
    frontera = _honorarios(
        iva_trasladado=d("800.00"), iva_retenido=d("533.33"), total=d("9266.67"),
        conceptos=[Concepto("80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"), tasa_iva=d("0.08"))],
    )
    _, hallazgos = calcular(frontera)
    revisar(not hallazgos, "honorarios en frontera (IVA 8%) con retención de 2/3 no generan hallazgos")

    # 6. RESICO 626: la tasa de ISR es 1.25%, no 10%.
    resico = _honorarios(regimen_emisor="626", isr_retenido=d("125.00"), total=d("10408.33"))
    _, hallazgos = calcular(resico)
    revisar(not hallazgos, "RESICO 626 con 1.25% de ISR no da falso positivo de 10%")
    _, hallazgos = calcular(_honorarios(regimen_emisor="626", isr_retenido=d("1000.00"), total=d("9533.33")))
    codigos = [h.codigo for h in hallazgos]
    tasa = _buscar(hallazgos, "FISCAL_RET_ISR_TASA")
    revisar("FISCAL_RET_ISR_TASA" in codigos and tasa is not None and tasa.esperado == "1.25%" and tasa.encontrado == "10%", "RESICO 626 con 10% de ISR falla y la evidencia dice 1.25%")

    # 7. Persona moral a persona moral: sin obligación de retención de honorarios.
    pm = _honorarios(
        rfc_emisor="NDI150203K21", nombre_emisor="NUBE DIGITAL SA DE CV", regimen_emisor="601",
        isr_retenido=d("0"), iva_retenido=d("0"), total=d("11600.00"),
    )
    _, hallazgos = calcular(pm)
    revisar(not hallazgos, "PM a PM sin retenciones no da falsos positivos")

    # 7b. Emisor 612 que vende mercancía (sin servicios profesionales): no retiene.
    mercancia = _honorarios(
        isr_retenido=d("0"), iva_retenido=d("0"), sub_total=d("5000.00"), iva_trasladado=d("800.00"), total=d("5800.00"),
        conceptos=[Concepto("43211500", "Equipo de cómputo", d("1"), d("5000.00"))],
    )
    _, hallazgos = calcular(mercancia)
    revisar(not hallazgos, "un emisor 612 que solo vende mercancía no se marca como honorarios")

    # 7c. Factura mixta: la retención solo aplica al concepto de servicios profesionales.
    mixta = _honorarios(
        sub_total=d("15000.00"), iva_trasladado=d("2400.00"), total=d("15333.33"),
        conceptos=[
            Concepto("80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00")),
            Concepto("43211500", "Equipo de cómputo", d("1"), d("5000.00")),
        ],
    )
    _, hallazgos = calcular(mixta)
    revisar(not hallazgos, "en una factura mixta la retención se calcula solo sobre los servicios profesionales")

    # 7d. Régimen 608 con honorarios por clave/descripción: se avisa sin bloquear.
    dudoso = _honorarios(regimen_emisor="608", isr_retenido=d("0"), iva_retenido=d("0"), total=d("11600.00"))
    _, hallazgos = calcular(dudoso)
    omitida = _buscar(hallazgos, "FISCAL_RET_OMITIDA_ISR")
    revisar(omitida is not None and omitida.gravedad == "ALERTA", "fuera de los regímenes profesionales la omisión queda como ALERTA")

    # 8. Retenciones por concepto: cuadre con cabecera y tasas por concepto.
    correcto = _honorarios(
        conceptos=[
            Concepto(
                "80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"),
                retenciones=[
                    Impuesto("ISR", "retencion", d("0.10"), d("10000.00"), d("1000.00")),
                    Impuesto("IVA", "retencion", d("0.106667"), d("10000.00"), d("1066.67")),
                ],
            )
        ]
    )
    _, hallazgos = calcular(correcto)
    revisar(not hallazgos, "retenciones por concepto correctas y cuadradas con la cabecera no generan hallazgos")

    descuadre = _honorarios(
        isr_retenido=d("900.00"), total=d("9633.33"),
        conceptos=[
            Concepto(
                "80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"),
                retenciones=[
                    Impuesto("ISR", "retencion", d("0.10"), d("10000.00"), d("1000.00")),
                    Impuesto("IVA", "retencion", d("0.106667"), d("10000.00"), d("1066.67")),
                ],
            )
        ],
    )
    _, hallazgos = calcular(descuadre)
    codigos = [h.codigo for h in hallazgos]
    cabecera = _buscar(hallazgos, "FISCAL_RET_CABECERA")
    revisar("FISCAL_RET_CABECERA" in codigos and cabecera is not None and cabecera.esperado == "$1,000.00" and cabecera.encontrado == "$900.00", "el desglose por concepto que no suma la cabecera bloquea con evidencia")
    revisar("FISCAL_RET_ISR_IMPORTE" in codigos, "la cabecera con menos ISR del que corresponde también se marca")

    tasa_mala = _honorarios(
        isr_retenido=d("500.00"), total=d("10033.33"),
        conceptos=[
            Concepto(
                "80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"),
                retenciones=[
                    Impuesto("ISR", "retencion", d("0.05"), d("10000.00"), d("500.00")),
                    Impuesto("IVA", "retencion", d("0.106667"), d("10000.00"), d("1066.67")),
                ],
            )
        ],
    )
    _, hallazgos = calcular(tasa_mala)
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_ISR_TASA" in codigos and "FISCAL_RET_ISR_IMPORTE" in codigos, "la tasa de ISR por concepto al 5% se compara contra 10%")
    revisar("FISCAL_RET_CABECERA" not in codigos, "si el concepto y la cabecera coinciden en el importe equivocado, solo se marca la tasa")

    iva_mala = _honorarios(
        iva_retenido=d("800.00"), total=d("9800.00"),
        conceptos=[
            Concepto(
                "80111600", "Servicios profesionales de consultoría, honorarios", d("1"), d("10000.00"),
                retenciones=[
                    Impuesto("ISR", "retencion", d("0.10"), d("10000.00"), d("1000.00")),
                    Impuesto("IVA", "retencion", d("0.08"), d("10000.00"), d("800.00")),
                ],
            )
        ],
    )
    _, hallazgos = calcular(iva_mala)
    codigos = [h.codigo for h in hallazgos]
    revisar("FISCAL_RET_IVA_TASA" in codigos and "FISCAL_RET_IVA_IMPORTE" in codigos, "la tasa de IVA por concepto al 8% se compara contra 2/3 del IVA")


def test_retenciones_sin_conceptos() -> None:
    print("Retenciones declaradas en documentos sin conceptos (PDF/Excel/CSV)")
    pdf = dict(procedencia="pdf", conceptos=[], forma_pago="03", regimen_emisor="", regimen_receptor="")

    coherente = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("1600.00"), iva_retenido=d("1066.67"), isr_retenido=d("1000.00"), total=d("9533.33"))
    _, hallazgos = calcular(coherente)
    codigos = [h.codigo for h in hallazgos]
    revisar(not any(c.startswith("FISCAL_RET_") for c in codigos), "un PDF con retenciones coherentes (10% ISR y 2/3 IVA) no genera alertas de retención")

    iva_incoherente = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("1600.00"), iva_retenido=d("800.00"), isr_retenido=d("1000.00"), total=d("9800.00"))
    _, hallazgos = calcular(iva_incoherente)
    h = _buscar(hallazgos, "FISCAL_RET_IVA_INCOHERENTE")
    revisar(h is not None and h.gravedad == "ALERTA" and h.esperado == "$1,066.67" and h.encontrado == "$800.00", "un PDF con IVA retenido distinto de 2/3 queda como ALERTA con evidencia")

    isr_incoherente = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("1600.00"), iva_retenido=d("1066.67"), isr_retenido=d("500.00"), total=d("10033.33"))
    _, hallazgos = calcular(isr_incoherente)
    h = _buscar(hallazgos, "FISCAL_RET_ISR_INCOHERENTE")
    revisar(h is not None and h.gravedad == "ALERTA" and h.encontrado == "5%", "un PDF con ISR retenido fuera de 10% o 1.25% queda como ALERTA")

    sin_iva = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("0.00"), iva_retenido=d("100.00"), isr_retenido=d("0.00"), total=d("9900.00"))
    _, hallazgos = calcular(sin_iva)
    h = _buscar(hallazgos, "FISCAL_RET_IVA_IMPORTE")
    revisar(h is not None and h.gravedad == "BLOQUEO", "retener IVA sin IVA trasladado en un PDF es BLOQUEO")

    excede = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("1600.00"), iva_retenido=d("0.00"), isr_retenido=d("12000.00"), total=d("-400.00"))
    _, hallazgos = calcular(excede)
    h = _buscar(hallazgos, "FISCAL_RET_ISR_IMPORTE")
    revisar(h is not None and h.gravedad == "BLOQUEO", "una retención de ISR mayor que la base en un PDF es BLOQUEO")

    sin_retenciones = base(**pdf, sub_total=d("10000.00"), iva_trasladado=d("1600.00"), total=d("11600.00"))
    _, hallazgos = calcular(sin_retenciones)
    revisar(not any(c.codigo.startswith("FISCAL_RET_") for c in hallazgos), "un PDF sin retenciones no inventa retenciones ni régimen")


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
    test_retenciones_honorarios()
    test_retenciones_sin_conceptos()
    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Todas las pruebas pasaron")
