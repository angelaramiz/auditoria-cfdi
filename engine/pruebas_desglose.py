"""Pruebas puras del desglose de impuestos y retenciones por concepto.

No necesitan PostgreSQL ni Node. Cubren lectura del XML, normalización del
puente/ingesta y comparación del motor contra lo declarado.

    python engine/pruebas_desglose.py
"""

from __future__ import annotations

import sys
from decimal import Decimal
from xml.sax.saxutils import escape

sys.stdout.reconfigure(encoding="utf-8")

from conceptos import es_impuesto_almacenable, normalizar_concepto, normalizar_impuesto
from dinero import d
from motor_fiscal import calcular
from parser_cfdi import parsear

FALLOS: list[str] = []
RFC_RECEPTOR = "GHA180912Q34"


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _impuestos_concepto(traslados: list[dict], retenciones: list[dict] | None = None) -> str:
    def linea(tag: str, datos: dict) -> str:
        attrs = [f'Base="{datos["base"]}"', f'Impuesto="{datos["impuesto"]}"', f'TipoFactor="{datos["factor"]}"']
        if datos.get("tasa") is not None:
            attrs.append(f'TasaOCuota="{datos["tasa"]}"')
        if datos.get("importe") is not None:
            attrs.append(f'Importe="{datos["importe"]}"')
        return f"<cfdi:{tag} {' '.join(attrs)}/>"

    partes: list[str] = []
    if retenciones:
        partes.append("<cfdi:Retenciones>" + "".join(linea("Retencion", x) for x in retenciones) + "</cfdi:Retenciones>")
    if traslados:
        partes.append("<cfdi:Traslados>" + "".join(linea("Traslado", x) for x in traslados) + "</cfdi:Traslados>")
    return "<cfdi:Impuestos>" + "".join(partes) + "</cfdi:Impuestos>" if partes else ""


def cfdi_xml(
    conceptos: list[dict],
    *,
    subtotal: str,
    total: str,
    descuento: str = "0.00",
    traslados_cabecera: list[dict] | None = None,
    retenciones_cabecera: list[dict] | None = None,
    rfc_emisor: str = "NDI150203K21",
    nombre_emisor: str = "NUBE DIGITAL SA DE CV",
    regimen_emisor: str = "601",
    uuid: str = "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    fecha: str = "2026-11-20T10:15:30",
) -> bytes:
    total_traslados = sum((Decimal(x.get("importe") or "0") for x in (traslados_cabecera or [])), Decimal("0"))
    total_retenciones = sum((Decimal(x.get("importe") or "0") for x in (retenciones_cabecera or [])), Decimal("0"))
    lineas = []
    for c in conceptos:
        impuestos = _impuestos_concepto(c.get("traslados", []), c.get("retenciones"))
        descuento_concepto = ""
        if c.get("descuento") is not None and Decimal(str(c["descuento"])) != 0:
            descuento_concepto = f' Descuento="{c["descuento"]}"'
        lineas.append(
            '    <cfdi:Concepto ClaveProdServ="%s" Cantidad="%s" ClaveUnidad="%s" Descripcion="%s" '
            'ValorUnitario="%s"%s Importe="%s" ObjetoImp="%s">%s</cfdi:Concepto>'
            % (
                c.get("clave", "81111500"), c.get("cantidad", "1"), c.get("clave_unidad", "E48"),
                escape(c["descripcion"]),
                c.get("valor_unitario", c["importe"]), descuento_concepto, c["importe"],
                c.get("objeto_imp", "02"), impuestos,
            )
        )
    cab_traslados = ""
    if traslados_cabecera:
        cab_traslados = "<cfdi:Traslados>" + "".join(
            '<cfdi:Traslado Base="%s" Impuesto="%s" TipoFactor="%s"%s%s/>' % (
                x["base"], x["impuesto"], x["factor"],
                f' TasaOCuota="{x["tasa"]}"' if x.get("tasa") is not None else "",
                f' Importe="{x["importe"]}"' if x.get("importe") is not None else "",
            ) for x in traslados_cabecera
        ) + "</cfdi:Traslados>"
    cab_retenciones = ""
    if retenciones_cabecera:
        cab_retenciones = "<cfdi:Retenciones>" + "".join(
            f'<cfdi:Retencion Impuesto="{x["impuesto"]}" Importe="{x["importe"]}"/>' for x in retenciones_cabecera
        ) + "</cfdi:Retenciones>"
    atributos_impuestos = ""
    if total_traslados:
        atributos_impuestos += f' TotalImpuestosTrasladados="{total_traslados:.2f}"'
    if total_retenciones:
        atributos_impuestos += f' TotalImpuestosRetenidos="{total_retenciones:.2f}"'
    atributos_descuento = ""
    if Decimal(str(descuento)) != 0:
        atributos_descuento = f' Descuento="{descuento}"'
    impuestos_cabecera = (
        f"<cfdi:Impuestos{atributos_impuestos}>{cab_retenciones}{cab_traslados}</cfdi:Impuestos>"
        if cab_retenciones or cab_traslados else ""
    )
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="A" Folio="43" Fecha="{fecha}" FormaPago="03" NoCertificado="30001000000400002434" Certificado="MIIF0jCCA7qgAwIBAgIUMDAwMDEwMDAwMDA0MDAwMDIzNDQwDQYJKoZIhvcNAQELBQAwggGyMTgwNgYDVQQDDC9BLkMuIGRlbCBTZXJ2aWNpbyBkZSBBZG1pbmlzdHJhY2nDs24gVHJpYnV0YXJpYTE=" SubTotal="{subtotal}"{atributos_descuento} Moneda="MXN" Total="{total}" TipoDeComprobante="I" Exportacion="01" MetodoPago="PUE" LugarExpedicion="64000" Sello="ZmlybWEgZGUgcHJ1ZWJhIG5vIHZhbGlkYQ==">
  <cfdi:Emisor Rfc="{rfc_emisor}" Nombre="{escape(nombre_emisor)}" RegimenFiscal="{regimen_emisor}"/>
  <cfdi:Receptor Rfc="{RFC_RECEPTOR}" Nombre="GRUPO HALCON SA DE CV" DomicilioFiscalReceptor="64000" RegimenFiscalReceptor="601" UsoCFDI="G03"/>
  <cfdi:Conceptos>
{chr(10).join(lineas)}
  </cfdi:Conceptos>
  {impuestos_cabecera}
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="1.1" UUID="{uuid}" FechaTimbrado="{fecha[:19]}" RfcProvCertif="SPR190613I52" SelloCFD="c2VsbG8gZGUgcHJ1ZWJh" NoCertificadoSAT="30001000000400002495" SelloSAT="c2VsbG8gc2F0IGRlIHBydWViYQ=="/>
  </cfdi:Complemento>
</cfdi:Comprobante>
'''
    return xml.encode("utf-8")


def parsear_xml(xml: bytes):
    return parsear(xml, "desglose.xml", validar_esquema=False)


def conceptos_ieps() -> tuple[list[dict], list[dict], list[dict]]:
    conceptos = [{
        "descripcion": "Bebida con IEPS",
        "importe": "1000.00",
        "traslados": [
            {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
            {"base": "1080.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "172.80"},
        ],
    }]
    cabecera = [
        {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
        {"base": "1080.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "172.80"},
    ]
    return conceptos, cabecera, []


def test_ieps() -> None:
    print("IEPS 8% y IVA 16% sobre base con IEPS")
    conceptos, cabecera, _ = conceptos_ieps()
    r = parsear_xml(cfdi_xml(conceptos, subtotal="1000.00", total="1252.80", traslados_cabecera=cabecera))
    revisar(r.estado == "ACEPTADO", "el XML de IEPS se lee sin hallazgos de importación")
    detalle = r.factura.conceptos[0].impuestos
    revisar(
        len(detalle) == 2
        and detalle[0].tipo == "traslado" and detalle[0].impuesto == "003"
        and detalle[0].base == d("1000.00") and detalle[0].tasa_o_cuota == d("0.080000")
        and detalle[0].importe == d("80.00")
        and detalle[1].impuesto == "002" and detalle[1].base == d("1080.00")
        and detalle[1].importe == d("172.80"),
        "guarda IEPS e IVA tal como vienen, con su base y tasa",
    )
    totales, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar(not ({"FISCAL_IVA", "FISCAL_TOTAL", "FISCAL_IEPS", "FISCAL_IVA_DESGLOSE"} & codigos), "no marca FISCAL_IVA ni FISCAL_TOTAL si base por tasa coincide")
    revisar(totales.iva_trasladado == d("172.80") and totales.ieps == d("80.00") and totales.total == d("1252.80"), "el total calculado 1252.80 coincide")
    revisar(r.factura.conceptos[0].iva == d("160.00"), "la propiedad histórica del Libro de IVA sigue en 160.00 (no se mueve)")


def test_honorarios() -> None:
    print("Honorarios con retenciones por concepto")
    conceptos = [{
        "clave": "80111600",
        "descripcion": "Servicios profesionales de consultoria, honorarios",
        "importe": "10000.00",
        "traslados": [{"base": "10000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "1600.00"}],
        "retenciones": [
            {"base": "10000.00", "impuesto": "001", "factor": "Tasa", "tasa": "0.100000", "importe": "1000.00"},
            {"base": "10000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.106667", "importe": "1066.67"},
        ],
    }]
    traslados = [{"base": "10000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "1600.00"}]
    retenciones = [{"impuesto": "001", "importe": "1000.00"}, {"impuesto": "002", "importe": "1066.67"}]
    r = parsear_xml(cfdi_xml(
        conceptos, subtotal="10000.00", total="9533.33",
        traslados_cabecera=traslados, retenciones_cabecera=retenciones,
        rfc_emisor="RALA850101AB1", nombre_emisor="RAMIREZ LOPEZ ANGEL", regimen_emisor="612",
    ))
    revisar(r.estado == "ACEPTADO", "el XML de honorarios se lee sin hallazgos de importación")
    detalle = r.factura.conceptos[0].impuestos
    revisar(
        len(detalle) == 3
        and [(x.tipo, x.impuesto, x.importe) for x in detalle] == [
            ("retencion", "001", d("1000.00")),
            ("retencion", "002", d("1066.67")),
            ("traslado", "002", d("1600.00")),
        ],
        "guarda las dos retenciones y el traslado del concepto",
    )
    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "el motor no marca nada con honorarios correctos")
    revisar(totales.iva_retenido == d("1066.67") and totales.isr_retenido == d("1000.00") and totales.total == d("9533.33"), "totales de honorarios al centavo")


def test_ieps_iva_incorrecto() -> None:
    print("IEPS con IVA declarado 160.00")
    conceptos, _, _ = conceptos_ieps()
    conceptos[0]["traslados"][1]["importe"] = "160.00"
    cabecera = [
        {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
        {"base": "1080.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "160.00"},
    ]
    r = parsear_xml(cfdi_xml(conceptos, subtotal="1000.00", total="1240.00", traslados_cabecera=cabecera))
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar("FISCAL_IVA" in codigos and "FISCAL_IVA_DESGLOSE" in codigos, "marca FISCAL_IVA y la línea cuya base por tasa no da el importe")
    revisar("FISCAL_TOTAL" in codigos, "también marca FISCAL_TOTAL cuando el total no cuadra")


def test_varios_impuestos() -> None:
    print("16, 8, 0, Exento, no objeto, dos traslados y IEPS por cuota")
    conceptos = [
        {
            "descripcion": "Dos traslados del mismo impuesto",
            "importe": "1000.00",
            "traslados": [
                {"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "80.00"},
                {"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "80.00"},
            ],
        },
        {
            "descripcion": "Tasa 8%",
            "importe": "1000.00",
            "traslados": [{"base": "1000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"}],
        },
        {
            "descripcion": "Tasa 0%",
            "importe": "500.00",
            "traslados": [{"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.000000", "importe": "0.00"}],
        },
        {
            "descripcion": "Exento",
            "importe": "200.00",
            "traslados": [{"base": "200.00", "impuesto": "002", "factor": "Exento"}],
        },
        {
            "descripcion": "No objeto",
            "importe": "100.00",
            "objeto_imp": "01",
            "traslados": [],
        },
        {
            "descripcion": "IEPS por cuota",
            "cantidad": "10",
            "valor_unitario": "10.00",
            "importe": "100.00",
            "traslados": [{"base": "100.00", "impuesto": "003", "factor": "Cuota", "tasa": "0.500000", "importe": "5.00"}],
        },
    ]
    cabecera = [
        {"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "80.00"},
        {"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "80.00"},
        {"base": "1000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
        {"base": "500.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.000000", "importe": "0.00"},
        {"base": "200.00", "impuesto": "002", "factor": "Exento"},
        {"base": "100.00", "impuesto": "003", "factor": "Cuota", "tasa": "0.500000", "importe": "5.00"},
    ]
    r = parsear_xml(cfdi_xml(conceptos, subtotal="2900.00", total="3145.00", traslados_cabecera=cabecera))
    revisar(r.estado == "ACEPTADO", "el XML mixto se acepta")
    exento = r.factura.conceptos[3].impuestos[0]
    revisar(exento.tipo_factor == "Exento" and exento.tasa_o_cuota is None and exento.importe is None, "Exento guarda tasa e importe nulos, no cero")
    cuota = r.factura.conceptos[5].impuestos[0]
    revisar(cuota.tipo_factor == "Cuota" and cuota.tasa_o_cuota == d("0.500000") and cuota.importe == d("5.00"), "IEPS por cuota se guarda con su cuota e importe")
    revisar(len(r.factura.conceptos[0].impuestos) == 2, "dos traslados del mismo impuesto quedan como dos renglones")
    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "el motor acepta la factura mixta sin hallazgos")
    revisar(totales.iva_trasladado == d("240.00") and totales.ieps == d("5.00") and totales.total == d("3145.00"), "suma IVA, IEPS por cuota y total al centavo")


def test_base_iva_contra_concepto() -> None:
    print("Base declarada del IVA contra el importe del concepto")
    conceptos = [{
        "descripcion": "Base de IVA menor al concepto",
        "importe": "1000.00",
        "traslados": [
            {"base": "900.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "144.00"},
        ],
    }]
    cabecera = [
        {"base": "900.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "144.00"},
    ]
    r = parsear_xml(cfdi_xml(conceptos, subtotal="1000.00", total="1144.00", traslados_cabecera=cabecera))
    totales, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar(
        "FISCAL_IVA_DESGLOSE" in codigos,
        "una base de IVA de 900 sobre un concepto de 1000 se marca aunque 900 x 16% dé 144",
    )
    revisar(
        "FISCAL_IVA" in codigos and "FISCAL_TOTAL" in codigos
        and totales.iva_trasladado == d("160.00") and totales.total == d("1160.00"),
        "la cabecera 144 y total 1144 también se marcan contra el IVA correcto de 160 y total 1160",
    )

    print("Descuento de 100 sobre 1000 con base de IVA 900")
    conceptos = [{
        "descripcion": "Servicio con descuento",
        "valor_unitario": "1000.00",
        "descuento": "100.00",
        "importe": "900.00",
        "traslados": [
            {"base": "900.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "144.00"},
        ],
    }]
    r = parsear_xml(cfdi_xml(
        conceptos, subtotal="1000.00", descuento="100.00", total="1044.00", traslados_cabecera=cabecera,
    ))
    totales, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar(
        not ({"FISCAL_IVA", "FISCAL_IVA_DESGLOSE", "FISCAL_TOTAL", "FISCAL_DESCUENTO"} & codigos),
        "el descuento de 100 sobre 1000 con base de IVA 900 no se marca",
    )
    revisar(totales.iva_trasladado == d("144.00") and totales.total == d("1044.00"), "con descuento el total 1044.00 coincide")


def test_impuesto_incompleto() -> None:
    print("Tasa o cuota sin tasa ni importe")
    base = {
        "tipo": "traslado", "impuesto": "002", "base": "100.00",
        "tipo_factor": "Tasa", "tasa_o_cuota": "0.160000", "importe": "16.00",
    }
    for factor in ("Tasa", "Cuota"):
        for quitar in ("tasa_o_cuota", "importe"):
            datos = {**base, "tipo_factor": factor}
            datos.pop(quitar)
            normalizado = normalizar_impuesto(datos)
            revisar(
                normalizado[quitar] is None and not es_impuesto_almacenable(normalizado),
                f"{factor} sin {quitar} se normaliza pero no se guarda en concepto_impuestos",
            )
    revisar(
        es_impuesto_almacenable(normalizar_impuesto({**base, "tipo_factor": "Exento"})),
        "Exento sí es almacenable con tasa e importe nulos",
    )
    xml_incompleto = cfdi_xml(
        [{
            "descripcion": "IVA sin importe",
            "importe": "100.00",
            "traslados": [{"base": "100.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000"}],
        }],
        subtotal="100.00", total="100.00",
    )
    r = parsear_xml(xml_incompleto)
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar("FISCAL_IVA_DESGLOSE" in codigos, "el motor marca la línea Tasa a la que le falta el importe")


def test_ieps_iva_exento() -> None:
    print("IEPS 8% con IVA Exento")
    conceptos = [{
        "descripcion": "Bebida con IEPS e IVA exento",
        "importe": "1000.00",
        "traslados": [
            {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
            {"base": "1000.00", "impuesto": "002", "factor": "Exento"},
        ],
    }]
    cabecera = [
        {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
        {"base": "1000.00", "impuesto": "002", "factor": "Exento"},
    ]
    r = parsear_xml(cfdi_xml(conceptos, subtotal="1000.00", total="1080.00", traslados_cabecera=cabecera))
    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "IEPS 80.00 con IVA Exento no marca la base de la línea Exento")
    revisar(totales.iva_trasladado == d("0") and totales.ieps == d("80.00") and totales.total == d("1080.00"), "IEPS 80.00 e IVA exento suman total 1080.00")


def _factura_2a(clave: str, cuota_pesos: Decimal, base: str, iva: str, *, fecha: str = "2026-11-20T10:15:30", clave_unidad: str = "LTR"):
    cantidad = Decimal("24.843")
    importe = Decimal("515.82")
    valor_unitario = "20.7632"
    iva_base = Decimal(base)
    iva_importe = Decimal(iva)
    total = importe + iva_importe
    conceptos = [{
        "descripcion": "Combustible",
        "clave": clave,
        "clave_unidad": clave_unidad,
        "cantidad": "24.843",
        "valor_unitario": valor_unitario,
        "importe": f"{importe:.2f}",
        "traslados": [
            {"base": f"{iva_base:.2f}", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": f"{iva_importe:.2f}"},
        ],
    }]
    cabecera = [
        {"base": f"{iva_base:.2f}", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": f"{iva_importe:.2f}"},
    ]
    return parsear_xml(cfdi_xml(
        conceptos, subtotal=f"{importe:.2f}", total=f"{total:.2f}",
        traslados_cabecera=cabecera, fecha=fecha,
    ))


def test_combustibles_2a() -> None:
    print("Gasolinas y diésel con cuota del art. 2o.-A de la LIEPS")
    r = _factura_2a("15101514", Decimal("0.591390"), "501.13", "80.18")
    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "24.843 L de gasolina regular menor a 91 con base 501.13, IVA 80.18 y total 596.00 no tiene hallazgos")
    revisar(totales.base_gravada == d("515.82") and totales.iva_trasladado == d("80.18") and totales.total == d("596.00"), "el IVA se calcula sobre 501.13 y el total da 596.00")

    r = _factura_2a("15101515", Decimal("0.721605"), "497.89", "79.66")
    _, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "gasolina mayor o igual a 91 octanos con la cuota 72.1605 de 2026 es correcta")

    r = _factura_2a("15101505", Decimal("0.490817"), "503.62", "80.58")
    _, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "diésel con la cuota 49.0817 de 2026 es correcto")

    r = _factura_2a("15101514", Decimal("0.591390"), "450.00", "72.00")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar("FISCAL_IVA_DESGLOSE" in codigos and "FISCAL_IVA" in codigos, "la misma gasolina con base 450.00 e IVA 72.00 se marca")

    r = _factura_2a("15101500", Decimal("0.591390"), "501.13", "80.18")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar("FISCAL_IVA_DESGLOSE" in codigos and "FISCAL_IVA" in codigos, "base 501.13 con clave de otro producto se marca")

    r = _factura_2a("15101514", Decimal("0.591390"), "501.13", "80.18", fecha="2022-11-20T10:15:30")
    _, hallazgos = calcular(r.factura)
    gravedades = {h.gravedad for h in hallazgos}
    revisar(
        any(h.codigo == "FISCAL_IVA_DESGLOSE" and h.gravedad == "ALERTA" for h in hallazgos)
        and "BLOQUEO" not in gravedades,
        "sin cuota publicada para la fecha con base plausible se emite solo ALERTA y no BLOQUEO",
    )

    r = _factura_2a("15101514", Decimal("0.591390"), "501.13", "80.18", fecha="2028-06-15T10:15:30")
    _, hallazgos = calcular(r.factura)
    revisar(
        any(h.codigo == "FISCAL_IVA_DESGLOSE" and h.gravedad == "ALERTA" for h in hallazgos)
        and not any(h.gravedad == "BLOQUEO" for h in hallazgos),
        "gasolina de 2028 con base plausible y sin cuota publicada queda solo con ALERTA",
    )

    r = _factura_2a("15101514", Decimal("0.591390"), "450.00", "72.00", fecha="2022-11-20T10:15:30")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    gravedades = {h.gravedad for h in hallazgos}
    revisar(
        any(h.codigo == "FISCAL_IVA_DESGLOSE" and h.gravedad == "ALERTA" for h in hallazgos)
        and {"FISCAL_IVA", "FISCAL_TOTAL"} <= codigos and "BLOQUEO" in gravedades,
        "sin cuota 2022, gasolina con base 450.00 e IVA 72.00 deja ALERTA y BLOQUEO de IVA y total",
    )

    r = _factura_2a("15101514", Decimal("0.591390"), "450.00", "72.00", fecha="2028-06-15T10:15:30")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    gravedades = {h.gravedad for h in hallazgos}
    revisar(
        any(h.codigo == "FISCAL_IVA_DESGLOSE" and h.gravedad == "ALERTA" for h in hallazgos)
        and {"FISCAL_IVA", "FISCAL_TOTAL"} <= codigos and "BLOQUEO" in gravedades,
        "sin cuota 2028, gasolina con base 450.00 e IVA 72.00 deja ALERTA y BLOQUEO de IVA y total",
    )

    r = _factura_2a("15101514", Decimal("0.591390"), "501.13", "70.00", fecha="2022-11-20T10:15:30")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar(
        "FISCAL_IVA" in codigos and any(h.codigo == "FISCAL_IVA_DESGLOSE" and h.gravedad == "ALERTA" for h in hallazgos),
        "sin cuota 2022, gasolina con base correcta e IVA 70.00 sigue bloqueada en FISCAL_IVA",
    )

    r = _factura_2a("15101514", Decimal("0.591390"), "501.13", "80.18", clave_unidad="E48")
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar("FISCAL_IVA_DESGLOSE" in codigos, "la misma clave con unidad distinta de LTR se marca")

    print("IEPS 80.00 con base de IVA 1000.00")
    conceptos = [{
        "descripcion": "IEPS con base de IVA menor",
        "importe": "1000.00",
        "traslados": [
            {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
            {"base": "1000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "160.00"},
        ],
    }]
    cabecera = [
        {"base": "1000.00", "impuesto": "003", "factor": "Tasa", "tasa": "0.080000", "importe": "80.00"},
        {"base": "1000.00", "impuesto": "002", "factor": "Tasa", "tasa": "0.160000", "importe": "160.00"},
    ]
    r = parsear_xml(cfdi_xml(conceptos, subtotal="1000.00", total="1240.00", traslados_cabecera=cabecera))
    _, hallazgos = calcular(r.factura)
    codigos = {h.codigo for h in hallazgos}
    revisar(
        {"FISCAL_IVA_DESGLOSE", "FISCAL_IVA", "FISCAL_TOTAL"} <= codigos,
        "IEPS 80.00 con base de IVA 1000.00 e IVA 160.00 se sigue marcando",
    )


def test_normalizacion_paquete() -> None:
    print("Normalización de paquete nuevo y viejo")
    base = {
        "clave_prod_serv": "81111500", "descripcion": "Concepto", "cantidad": "1",
        "valor_unitario": "100", "descuento": "0", "tasa_iva": "0.16",
        "iva_exento": False, "tasa_ieps": "0", "importe": "100.00",
    }
    nuevo = normalizar_concepto({**base, "impuestos": [
        {"tipo": "traslado", "impuesto": "002", "base": "100.00", "tipo_factor": "Tasa", "tasa_o_cuota": "0.16", "importe": "16.00"},
        {"tipo": "traslado", "impuesto": "002", "base": "100.00", "tipo_factor": "Exento", "tasa_o_cuota": "0", "importe": "0"},
    ]})
    revisar(len(nuevo["impuestos"]) == 2 and nuevo["impuestos"][1]["tasa_o_cuota"] is None and nuevo["impuestos"][1]["importe"] is None, "normaliza el desglose y Exento queda nulo")
    viejo = normalizar_concepto(base)
    revisar(viejo["impuestos"] is None, "un concepto de paquete viejo sin desglose queda como None (sin inventar)")


def main() -> None:
    test_ieps()
    test_honorarios()
    test_ieps_iva_incorrecto()
    test_varios_impuestos()
    test_base_iva_contra_concepto()
    test_impuesto_incompleto()
    test_ieps_iva_exento()
    test_combustibles_2a()
    test_normalizacion_paquete()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Desglose de impuestos por concepto verificado")


if __name__ == "__main__":
    main()
