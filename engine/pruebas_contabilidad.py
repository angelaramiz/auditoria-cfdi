"""Pruebas de M8: contabilidad, estado de resultados, cola de dudas y alertas.

Nivel 1 (sin base): aritmética en centavos, renglones de factura (conceptos,
cabecera y ajuste), reglas con prioridad y ambigüedad, armado del estado de
resultados, exportación de pólizas/balanza y reglas puras de alertas.

Nivel 2 (PostgreSQL, API y XML de ejemplo): dos empresas (receptora GHA y
emisora NDI) más una ajena. Catálogo inicial, reglas, conflicto de prioridad
que se resuelve editando la regla, cola de preguntas de clasificación y
contexto de vehículo, respuestas con regla recordada, clasificación manual y
reclasificación, exportación CSV/JSON, alertas (presupuesto, horario,
combustible, consumo atípico, vigilancia y no deducible sin justificar),
permisos por rol, aislamiento por empresa y bitácora.

    python pruebas_contabilidad.py
"""

from __future__ import annotations

import csv
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, time
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _dsn() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                if clave:
                    return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    return None


FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
GHA_RFC = "GHA180912Q34"
NDI_RFC = "NDI150203K21"

UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_04 = "44444444-4444-4444-4444-444444444444"
UUID_05 = "55555555-5555-5555-5555-555555555555"
UUID_06 = "66666666-6666-6666-6666-666666666666"
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_10 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
UUID_13 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UUID_16 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
UUID_GASOLINA = "a1000000-0000-4000-8000-000000000001"
UUID_PAPEL_1 = "b2000000-0000-4000-8000-000000000001"
UUID_PAPEL_2 = "b2000000-0000-4000-8000-000000000002"
UUID_PAPEL_3 = "b2000000-0000-4000-8000-000000000003"
UUID_PAPEL_GRANDE = "b2000000-0000-4000-8000-000000000004"
UUID_GAS_DIC_1 = "a1000000-0000-4000-8000-000000000011"
UUID_GAS_DIC_2 = "a1000000-0000-4000-8000-000000000012"
UUID_GAS_DIC_3 = "a1000000-0000-4000-8000-000000000013"
UUID_DUP_DIC_1 = "d1000000-0000-4000-8000-000000000011"
UUID_DUP_DIC_2 = "d1000000-0000-4000-8000-000000000012"

FIXTURES_GHA = (
    "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml",
    "04_retenciones_honorarios.xml", "05_usd_sin_tipo_cambio.xml",
    "06_nota_credito_sin_relacion.xml", "08_rep_pago.xml", "09_ppd_factura.xml",
    "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "15_rep_saldo_mal.xml",
    "16_clave_fuera_catalogo.xml",
)
FIXTURES_NDI = (
    "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "06_nota_credito_sin_relacion.xml",
    "07_sin_timbre.xml", "09_ppd_factura.xml", "10_otro_receptor.xml",
    "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "16_clave_fuera_catalogo.xml",
)

_CERTIFICADO = (
    "MIIF0jCCA7qgAwIBAgIUMDAwMDEwMDAwMDA0MDAwMDIzNDQwDQYJKoZIhvcNAQELBQAwggGyMTgwNgYDVQQDDC9B"
    "LkMuIGRlbCBTZXJ2aWNpbyBkZSBBZG1pbmlzdHJhY2nDs24gVHJpYnV0YXJpYTE="
)
_PLANTILLA = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="T" Folio="{folio}" Fecha="{fecha}" FormaPago="03" NoCertificado="30001000000400002434" Certificado="{certificado}" SubTotal="{importe}" Moneda="MXN" Total="{total}" TipoDeComprobante="I" Exportacion="01" MetodoPago="PUE" LugarExpedicion="64000" Sello="ZmlybWEgZGUgcHJ1ZWJhIG5vIHZhbGlkYQ==">
  <cfdi:Emisor Rfc="{rfc_emisor}" Nombre="{nombre_emisor}" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{rfc_receptor}" Nombre="{nombre_receptor}" DomicilioFiscalReceptor="64000" RegimenFiscalReceptor="601" UsoCFDI="G03"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="{clave}" Cantidad="1" ClaveUnidad="E48" Descripcion="{descripcion}" ValorUnitario="{importe}" Importe="{importe}" ObjetoImp="02">
      <cfdi:Impuestos>
        <cfdi:Traslados>
          <cfdi:Traslado Base="{importe}" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="{iva}"/>
        </cfdi:Traslados>
      </cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="{iva}">
    <cfdi:Traslados>
      <cfdi:Traslado Base="{importe}" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="{iva}"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="1.1" UUID="{uuid}" FechaTimbrado="{fecha}" RfcProvCertif="SPR190613I52" SelloCFD="c2VsbG8gZGUgcHJ1ZWJh" NoCertificadoSAT="30001000000400002495" SelloSAT="c2VsbG8gc2F0IGRlIHBydWViYQ=="/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""


def xml_factura(*, uuid: str, fecha: str, rfc_emisor: str, nombre_emisor: str, descripcion: str,
                importe: str = "1000.00", clave: str = "80111600", folio: str = "1",
                rfc_receptor: str = GHA_RFC, nombre_receptor: str = "GRUPO HALCON SA DE CV") -> bytes:
    """Factura de ingreso 16% en MXN armada sobre la plantilla de los fixtures."""
    monto = Decimal(importe)
    iva = (monto * Decimal("0.16")).quantize(Decimal("0.01"))
    return _PLANTILLA.format(
        folio=folio, fecha=fecha, certificado=_CERTIFICADO, importe=f"{monto:.2f}",
        total=f"{monto + iva:.2f}", iva=f"{iva:.2f}", rfc_emisor=rfc_emisor,
        nombre_emisor=nombre_emisor, rfc_receptor=rfc_receptor, nombre_receptor=nombre_receptor,
        clave=clave, descripcion=descripcion, uuid=uuid,
    ).encode("utf-8")


GENERADOS_GHA = (
    ("gasolina_nov.xml", xml_factura(
        uuid=UUID_GASOLINA, fecha="2026-11-21T21:30:00", rfc_emisor="GAS990101AB1",
        nombre_emisor="GASOLINERA DEL NORTE SA DE CV", descripcion="Gasolina Magna 45 litros",
        importe="800.00", clave="15101500", folio="1",
    )),
    ("papeleria_jun.xml", xml_factura(
        uuid=UUID_PAPEL_1, fecha="2026-06-15T10:00:00", rfc_emisor="PAP990101AB1",
        nombre_emisor="PAPELERIA CENTRAL SA DE CV", descripcion="Papel bond y consumibles de oficina",
        clave="44121600", folio="2",
    )),
    ("papeleria_jul.xml", xml_factura(
        uuid=UUID_PAPEL_2, fecha="2026-07-15T10:00:00", rfc_emisor="PAP990101AB1",
        nombre_emisor="PAPELERIA CENTRAL SA DE CV", descripcion="Papel bond y consumibles de oficina",
        clave="44121600", folio="3",
    )),
    ("papeleria_ago.xml", xml_factura(
        uuid=UUID_PAPEL_3, fecha="2026-08-14T10:00:00", rfc_emisor="PAP990101AB1",
        nombre_emisor="PAPELERIA CENTRAL SA DE CV", descripcion="Papel bond y consumibles de oficina",
        clave="44121600", folio="4",
    )),
    ("papeleria_sep.xml", xml_factura(
        uuid=UUID_PAPEL_GRANDE, fecha="2026-09-16T11:00:00", rfc_emisor="PAP990101AB1",
        nombre_emisor="PAPELERIA CENTRAL SA DE CV", descripcion="Papel bond y consumibles de oficina",
        importe="5000.00", clave="44121600", folio="5",
    )),
)


# ---------------------------------------------------------------------------
# Nivel 1: pruebas sin base de datos
# ---------------------------------------------------------------------------

def probar_unidad() -> None:
    import alertas
    import cola_contable
    import contabilidad
    import parser_cfdi
    import resultados

    print("Aritmética, periodos y normalización")
    revisar(resultados.a_centavos(Decimal("1379.31")) == 137931 and resultados.a_centavos("0.005") == 1, "convierte importes a centavos con redondeo half-up")
    revisar(resultados.fmt_centavos(137931) == "1379.31" and resultados.fmt_centavos(-16000) == "-160.00", "formatea centavos con signo")
    revisar(resultados.intervalo_mes(2026, 11) == (date(2026, 11, 1), date(2026, 11, 30)), "noviembre de 2026 termina el día 30")
    revisar(resultados.intervalo_mes(2028, 2)[1] == date(2028, 2, 29), "febrero bisiesto termina el día 29")
    try:
        resultados.intervalo_mes(2026, 13)
        revisar(False, "rechaza mes 13")
    except ValueError:
        revisar(True, "rechaza mes 13")
    revisar(resultados.normalizar_patron("  Honorarios, Consultoría ") == "honorarios consultoria", "normaliza patrón sin acentos ni mayúsculas")
    revisar(resultados.normalizar_patron(" ¡! ") == "", "un patrón sin letras ni números queda vacío")

    print("Hora de emisión en el parser")
    revisar(parser_cfdi._fecha_hora("2026-11-20T10:15:30") == datetime(2026, 11, 20, 10, 15, 30), "lee la hora local del CFDI")
    revisar(parser_cfdi._fecha_hora("2026-11-20") is None and parser_cfdi._fecha_hora("") is None, "sin hora o vacío devuelve None")
    resultado_01 = parser_cfdi.parsear((FIX / "01_pue_correcta.xml").read_bytes(), nombre="01.xml")
    revisar(resultado_01.factura is not None and resultado_01.factura.fecha_hora == datetime(2026, 11, 20, 10, 15, 30), "el parser deja fecha_hora en la factura")

    print("Renglones de factura: conceptos, nota de crédito, cabecera, ajuste y moneda")
    facturas = [
        {"id": "f1", "uuid_cfdi": "u-1", "tipo": "I", "fecha": date(2026, 11, 20), "rfc_emisor": "PROV010101AB1",
         "nombre_emisor": "Proveedor SA", "rfc_receptor": GHA_RFC, "moneda": "MXN", "subtotal": Decimal("150.00"),
         "descuento": Decimal("0.00"), "total": Decimal("174.00"), "tipo_cambio": Decimal("1")},
        {"id": "f2", "uuid_cfdi": "u-2", "tipo": "E", "fecha": date(2026, 11, 21), "rfc_emisor": GHA_RFC,
         "nombre_emisor": "Empresa", "rfc_receptor": "CLI010101AB1", "moneda": "MXN", "subtotal": Decimal("100.00"),
         "descuento": Decimal("0.00"), "total": Decimal("116.00"), "tipo_cambio": Decimal("1")},
        {"id": "f3", "uuid_cfdi": "u-3", "tipo": "I", "fecha": date(2026, 11, 22), "rfc_emisor": "PROV010101AB1",
         "nombre_emisor": "Proveedor SA", "rfc_receptor": GHA_RFC, "moneda": "MXN", "subtotal": Decimal("200.00"),
         "descuento": Decimal("0.00"), "total": Decimal("232.00"), "tipo_cambio": Decimal("1")},
        {"id": "f4", "uuid_cfdi": "u-4", "tipo": "I", "fecha": date(2026, 11, 23), "rfc_emisor": "PROV010101AB1",
         "nombre_emisor": "Proveedor SA", "rfc_receptor": GHA_RFC, "moneda": "USD", "subtotal": Decimal("100.00"),
         "descuento": Decimal("0.00"), "total": Decimal("116.00"), "tipo_cambio": Decimal("1")},
        {"id": "f5", "uuid_cfdi": "u-5", "tipo": "I", "fecha": date(2026, 11, 24), "rfc_emisor": "PROV010101AB1",
         "nombre_emisor": "Proveedor SA", "rfc_receptor": GHA_RFC, "moneda": "MXN", "subtotal": Decimal("116.00"),
         "descuento": Decimal("0.00"), "total": Decimal("116.00"), "tipo_cambio": Decimal("1")},
    ]
    conceptos = {
        "f1": [{"id": 11, "clave_prod_serv": "80111600", "descripcion": "Consultoría", "importe": Decimal("100.00")},
               {"id": 12, "clave_prod_serv": "80111600", "descripcion": "Taller", "importe": Decimal("50.00")}],
        "f2": [{"id": 2, "clave_prod_serv": "81111500", "descripcion": "Bonificación", "importe": Decimal("100.00")}],
        "f3": [{"id": 31, "clave_prod_serv": "81111500", "descripcion": "Licencia", "importe": Decimal("180.00")}],
    }
    items, excluidas, meta = resultados.construir_items(GHA_RFC, facturas, conceptos)
    revisar([i["item_clave"] for i in items] == ["11", "12", "2", "31", "ajuste", "cabecera"], "genera conceptos, nota, ajuste de cabecera y cabecera sin conceptos")
    revisar(items[0]["importe_centavos"] == 10000 and items[0]["ambito"] == "recibida" and items[0]["rfc_contraparte"] == "PROV010101AB1", "concepto recibido: importe positivo y contraparte emisora")
    revisar(items[2]["importe_centavos"] == -10000 and items[2]["signo"] == -1 and items[2]["ambito"] == "emitida", "nota de crédito emitida: signo -1 y contraparte receptora")
    revisar(any(i["item_clave"] == "ajuste" and i["importe_centavos"] == 2000 for i in items), "el ajuste de cabecera absorbe la diferencia sin inventar importes")
    revisar(items[-1]["item_clave"] == "cabecera" and items[-1]["importe_centavos"] == 11600 and items[-1]["descripcion"] == "Cabecera sin conceptos", "factura sin conceptos usa su base declarada como renglón de cabecera")
    revisar(len(excluidas) == 1 and excluidas[0]["factura_uuid"] == "u-4" and "moneda extranjera" in excluidas[0]["motivo"], "la factura en dólares se excluye con motivo")
    revisar(sum(i["importe_centavos"] for i in items) == sum(m["base_declarada_centavos"] for m in meta) == 10000 + 5000 - 10000 + 18000 + 2000 + 11600, "la suma de renglones cuadra con la base declarada de las facturas")
    revisar(items[1]["nombre_contraparte"] == "Proveedor SA" and items[2]["nombre_contraparte"] == "", "la contraparte recibida trae nombre y la emitida queda vacía si no hay dato")

    print("Reglas: coincidencia, prioridad, ambigüedad y override")
    cuentas_por_id = {
        "c1": {"id": "c1", "codigo": "601-001", "nombre": "Software", "tipo": "gasto", "deducible": True, "contexto": None, "presupuesto_mensual": None, "activa": True},
        "c2": {"id": "c2", "codigo": "606-001", "nombre": "Viajes", "tipo": "gasto", "deducible": True, "contexto": None, "presupuesto_mensual": None, "activa": True},
        "c3": {"id": "c3", "codigo": "607-001", "nombre": "Inactiva", "tipo": "gasto", "deducible": True, "contexto": None, "presupuesto_mensual": None, "activa": False},
    }
    item = {"factura_id": "f1", "factura_uuid": "u-x", "item_clave": "9", "ambito": "recibida", "clave_prod_serv": "80111600",
            "descripcion": "Servicios de Consultoría, honorarios", "rfc_contraparte": "RALA850101AB1", "signo": 1,
            "importe_centavos": 10000, "fecha": "2026-11-20", "tipo_cfdi": "I", "concepto_id": 9, "origen_item": "concepto",
            "nombre_contraparte": "Ramírez", "item_clave": "9"}
    reglas = [
        {"id": "r1", "ambito": "recibida", "tipo": "clave_prod_serv", "patron": "80111600", "patron_normalizado": "80111600", "cuenta_id": "c1", "prioridad": 100, "activa": True},
        {"id": "r2", "ambito": "recibida", "tipo": "descripcion", "patron": "consultoría", "patron_normalizado": "consultoria", "cuenta_id": "c2", "prioridad": 100, "activa": True},
        {"id": "r3", "ambito": "emitida", "tipo": "rfc_contraparte", "patron": "RALA850101AB1", "patron_normalizado": "rala850101ab1", "cuenta_id": "c1", "prioridad": 500, "activa": True},
        {"id": "r4", "ambito": "recibida", "tipo": "clave_prod_serv", "patron": "99999999", "patron_normalizado": "99999999", "cuenta_id": "c3", "prioridad": 900, "activa": True},
        {"id": "r5", "ambito": "recibida", "tipo": "descripcion", "patron": "inactiva", "patron_normalizado": "inactiva", "cuenta_id": "c1", "prioridad": 900, "activa": False},
    ]
    revisar(resultados.coincide(reglas[0], item) and resultados.coincide(reglas[1], item), "coincide por clave exacta y por texto sin acentos")
    revisar(not resultados.coincide(reglas[2], item), "una regla de otro ámbito no aplica")
    ambigua = resultados.clasificar_item(item, reglas, cuentas_por_id)
    revisar(ambigua["estado"] == "pendiente" and ambigua["motivo"] == "regla_ambigua" and [o["codigo"] for o in ambigua["opciones"]] == ["601-001", "606-001"], "empate de reglas de cuentas distintas queda pendiente con opciones")
    revisar(len(ambigua["opciones"][0]["reglas"]) == 1 and ambigua["opciones"][1]["reglas"][0]["patron"] == "consultoría", "cada opción lista las reglas que la originan")
    resuelta = resultados.clasificar_item(item, [dict(reglas[0], prioridad=120), reglas[1]], cuentas_por_id)
    revisar(resuelta["estado"] == "clasificado" and resuelta["origen"] == "regla" and resuelta["cuenta"]["id"] == "c1" and resuelta["regla"]["prioridad"] == 120, "la prioridad mayor resuelve el empate")
    solo_inactivas = resultados.clasificar_item(dict(item, clave_prod_serv="99999999", descripcion="Nada"), [reglas[3], reglas[4]], cuentas_por_id)
    revisar(solo_inactivas["estado"] == "pendiente" and solo_inactivas["motivo"] == "sin_regla", "reglas inactivas o con cuenta inactiva se ignoran")
    manual = resultados.clasificar_item(item, reglas, cuentas_por_id, {"cuenta_id": "c2", "justificacion": "Revisado con el área", "pregunta_id": "q-1"})
    revisar(manual["estado"] == "clasificado" and manual["origen"] == "manual" and manual["cuenta"]["id"] == "c2" and manual["justificacion"] == "Revisado con el área" and manual["pregunta_id"] == "q-1", "la respuesta manual tiene prioridad sobre las reglas")

    print("Estado de resultados: secciones, utilidad, pendientes y cuadre")
    cuentas = [
        {"id": "c-ing", "codigo": "401-001", "nombre": "Ventas", "tipo": "ingreso", "deducible": True, "contexto": None, "presupuesto_mensual": None, "activa": True},
        {"id": "c-gas", "codigo": "601-001", "nombre": "Gasto", "tipo": "gasto", "deducible": True, "contexto": None, "presupuesto_mensual": Decimal("1500.00"), "activa": True},
    ]
    reglas_estado = [
        {"id": "r1", "ambito": "emitida", "tipo": "clave_prod_serv", "patron": "81111500", "patron_normalizado": "81111500", "cuenta_id": "c-ing", "prioridad": 100, "activa": True},
        {"id": "r2", "ambito": "recibida", "tipo": "descripcion", "patron": "software", "patron_normalizado": "software", "cuenta_id": "c-gas", "prioridad": 100, "activa": True},
    ]

    def renglon(factura_id, uuid, tipo_cfdi, fecha, ambito, concepto_id, clave, descripcion, signo, importe):
        return {"factura_id": factura_id, "factura_uuid": uuid, "tipo_cfdi": tipo_cfdi, "fecha": fecha, "ambito": ambito,
                "rfc_contraparte": "CLI010101AB1" if ambito == "emitida" else "PROV010101AB1",
                "nombre_contraparte": "" if ambito == "emitida" else "Proveedor", "concepto_id": concepto_id,
                "item_clave": str(concepto_id), "origen_item": "concepto", "clave_prod_serv": clave, "descripcion": descripcion,
                "signo": signo, "importe_centavos": signo * importe}

    items_estado = [
        renglon("f1", "u-1", "I", "2026-11-10", "emitida", 1, "81111500", "Servicio", 1, 200000),
        renglon("f2", "u-2", "E", "2026-11-12", "emitida", 2, "81111500", "Bonificación", -1, 50000),
        renglon("f3", "u-3", "I", "2026-11-11", "recibida", 3, "81111500", "Licencia de Software anual", 1, 160000),
        renglon("f4", "u-4", "E", "2026-11-13", "recibida", 4, "81111500", "Nota de crédito software", -1, 20000),
        renglon("f5", "u-5", "I", "2026-11-14", "recibida", 5, "99999999", "Cosa rara", 1, 30000),
    ]
    meta_estado = [
        {"factura_uuid": i["factura_uuid"], "ambito": i["ambito"], "tipo_cfdi": i["tipo_cfdi"], "base_declarada_centavos": i["importe_centavos"]}
        for i in items_estado
    ]
    estado = resultados.armar_estado(items_estado, cuentas, reglas_estado, {}, meta_estado, [], {})
    revisar(estado["estado"] == "borrador" and estado["completo"] is False, "con un pendiente el estado es borrador")
    revisar(
        estado["polizas"] == {"completa": False, "etiqueta": "incompleta, no contabilizar", "exportable": False, "contabilizable": False, "alcance": "resultados_un_solo_lado"},
        "con un pendiente las pólizas se marcan incompletas, no contabilizar y no exportables",
    )
    revisar(estado["ingresos"]["total"] == "1500.00" and estado["gastos"]["total"] == "1400.00", "ingresos 1,500.00 y gastos 1,400.00 (notas de crédito restan)")
    revisar(estado["utilidad_bruta"] == "1500.00" and estado["utilidad_operativa"] == "100.00" and estado["resultado"] == "100.00", "utilidad bruta 1,500.00 y operativa 100.00")
    revisar(estado["pendientes"]["importe"] == "300.00" and estado["pendientes"]["recibidas_importe"] == "300.00" and estado["pendientes"]["emitidas_importe"] == "0.00", "lo pendiente se separa sin repartirse a ciegas")
    revisar(estado["cuadre"]["cuadra"] is True and estado["cuadre"]["base_total"] == "3200.00" and estado["cuadre"]["base_sin_clasificar"] == "300.00" and estado["cuadre"]["diferencia_vs_facturas"] == "0.00", "el cuadre separa base clasificada y pendiente y cuadra contra facturas")
    revisar(estado["conteos"] == {"items": 5, "clasificados": 4, "por_regla": 4, "manuales": 0, "pendientes": 1}, "conteos del estado: 5 renglones, 4 por regla y 1 pendiente")
    fila_ingreso = estado["ingresos"]["cuentas"][0]["filas"]
    revisar(len(fila_ingreso) == 2 and fila_ingreso[1]["importe"] == "-500.00" and fila_ingreso[1]["tipo_cfdi"] == "E" and fila_ingreso[0]["regla"]["patron"] == "81111500", "el detalle de ingresos abre a factura, signo, tipo y regla")
    pendiente = estado["pendientes"]["filas"][0]
    revisar(pendiente["factura_uuid"] == "u-5" and pendiente["motivo"] == "sin_regla" and pendiente["opciones"] == [] and pendiente["clave_pregunta"] == "clasificacion:u-5:5" and pendiente["pregunta_id"] is None, "el pendiente trae motivo, opciones, clave de pregunta y su factura")
    revisar(estado["gastos"]["cuentas"][0]["presupuesto_mensual"] == "1500.00", "la cuenta del estado expone su presupuesto mensual")

    print("Exportación: pólizas, balanza y CSV")
    polizas_borrador = resultados.generar_polizas(estado)
    revisar(len(polizas_borrador) == 5, "las pólizas incluyen los renglones clasificados y los pendientes")
    fila_ing = next(f for f in polizas_borrador if f["factura_uuid"] == "u-1")
    fila_nota_ing = next(f for f in polizas_borrador if f["factura_uuid"] == "u-2")
    fila_gasto = next(f for f in polizas_borrador if f["factura_uuid"] == "u-3")
    fila_nota_gasto = next(f for f in polizas_borrador if f["factura_uuid"] == "u-4")
    fila_pend = next(f for f in polizas_borrador if f["factura_uuid"] == "u-5")
    revisar(fila_ing["debe"] == "0.00" and fila_ing["haber"] == "2000.00" and fila_ing["tipo_cuenta"] == "ingreso", "ingreso tipo I va al haber")
    revisar(fila_nota_ing["debe"] == "500.00" and fila_nota_ing["haber"] == "0.00", "nota de crédito emitida va al debe")
    revisar(fila_gasto["debe"] == "1600.00" and fila_gasto["haber"] == "0.00", "gasto tipo I va al debe")
    revisar(fila_nota_gasto["debe"] == "0.00" and fila_nota_gasto["haber"] == "200.00", "nota de crédito recibida va al haber")
    revisar(fila_pend["cuenta_codigo"] == "SIN-CLASIFICAR" and fila_pend["debe"] == "300.00" and fila_pend["origen_clasificacion"] == "sin_clasificar" and fila_pend["haber"] == "0.00", "lo pendiente sale marcado como SIN-CLASIFICAR al debe")
    totales_b = resultados.totales_polizas(polizas_borrador)
    revisar(totales_b == {"filas": 5, "debe": "2400.00", "haber": "2200.00"}, "totales de pólizas: debe 2,400.00 y haber 2,200.00")
    balanza_borrador = resultados.generar_balanza(estado)
    sin_clasificar = next(f for f in balanza_borrador if f["cuenta_codigo"] == "SIN-CLASIFICAR")
    revisar(sin_clasificar["debe"] == "300.00" and sin_clasificar["saldo_deudor"] == "300.00" and sin_clasificar["tipo_cuenta"] == "sin_clasificar", "la balanza del borrador incluye la cuenta SIN-CLASIFICAR")
    texto_csv = resultados.filas_a_csv(polizas_borrador, resultados.COLUMNAS_POLIZAS)
    revisar(texto_csv.startswith("\ufeffcuenta_codigo,cuenta_nombre,tipo_cuenta,"), "el CSV lleva BOM y encabezados en el orden documentado")
    filas_csv = list(csv.DictReader(io.StringIO(texto_csv.lstrip("\ufeff"))))
    revisar(len(filas_csv) == 5 and filas_csv[0]["debe"] == "0.00" and filas_csv[0]["haber"] == "2000.00", "el CSV se parsea con 5 filas y debe/haber correctos")

    override = {("f5", "5"): {"cuenta_id": "c-gas", "justificacion": "Revisado con el área", "pregunta_id": "q-1"}}
    completo = resultados.armar_estado(items_estado, cuentas, reglas_estado, override, meta_estado, [], {})
    revisar(completo["estado"] == "completo" and completo["completo"] is True and completo["pendientes"]["filas"] == [] and completo["cuadre"]["cuadra"] is True, "con la respuesta manual el estado queda completo y cuadrado")
    revisar(
        completo["polizas"] == {"completa": True, "etiqueta": "clasificación completa (póliza de resultados, un solo lado)", "exportable": True, "contabilizable": False, "alcance": "resultados_un_solo_lado"},
        "sin pendientes y con cuadre las pólizas quedan completas y exportables",
    )
    revisar(completo["gastos"]["total"] == "1700.00" and completo["utilidad_operativa"] == "-200.00" and completo["resultado"] == "-200.00", "gastos 1,700.00 y resultado -200.00 tras clasificar el pendiente")
    revisar(completo["conteos"]["manuales"] == 1 and completo["conteos"]["por_regla"] == 4 and completo["conteos"]["pendientes"] == 0, "conteos: 4 por regla, 1 manual, 0 pendientes")
    fila_manual = completo["gastos"]["cuentas"][0]["filas"][-1]
    revisar(fila_manual["origen_clasificacion"] == "manual" and fila_manual["justificacion"] == "Revisado con el área" and fila_manual["pregunta_id"] == "q-1" and fila_manual["regla"] is None, "la fila manual explica justificación y pregunta de origen")
    polizas_ok = resultados.generar_polizas(completo)
    balanza_ok = resultados.generar_balanza(completo)
    revisar(len(polizas_ok) == 5 and all(f["cuenta_codigo"] != "SIN-CLASIFICAR" for f in polizas_ok), "sin pendientes desaparece SIN-CLASIFICAR de las pólizas")
    revisar([(f["cuenta_codigo"], f["debe"], f["haber"], f["saldo_deudor"], f["saldo_acreedor"]) for f in balanza_ok] == [
        ("401-001", "500.00", "2000.00", "0.00", "1500.00"),
        ("601-001", "1900.00", "200.00", "1700.00", "0.00"),
    ], "balanza por cuenta: ingreso acreedor 1,500.00 y gasto deudor 1,700.00")
    revisar(resultados.totales_balanza(balanza_ok) == {"cuentas": 2, "debe": "2400.00", "haber": "2200.00", "saldo_deudor": "1700.00", "saldo_acreedor": "1500.00"}, "totales de balanza con saldos deudor y acreedor")
    csv_balanza = resultados.filas_a_csv(balanza_ok, resultados.COLUMNAS_BALANZA)
    revisar(list(csv.DictReader(io.StringIO(csv_balanza.lstrip("\ufeff"))))[1]["saldo_deudor"] == "1700.00", "el CSV de balanza conserva el saldo deudor")

    print("Alertas puras: horario, consumo atípico, presupuesto, no deducible, combustible, vigilancia y RFC genérico")
    parametros = {"hora_inicio": "08:00", "hora_fin": "18:00", "dias_laborales": [1, 2, 3, 4, 5], "factor_atipico": "3.00", "meses_historial": 6, "minimo_facturas_historial": 3}
    facturas_horario = [
        {"uuid_cfdi": "ok-vie", "tipo": "I", "fecha": date(2026, 11, 20), "fecha_hora": datetime(2026, 11, 20, 10, 0), "rfc_emisor": "A", "nombre_emisor": "A SA", "total": Decimal("116.00")},
        {"uuid_cfdi": "ok-limite", "tipo": "I", "fecha": date(2026, 11, 20), "fecha_hora": datetime(2026, 11, 20, 18, 0), "rfc_emisor": "A", "nombre_emisor": "A SA", "total": Decimal("116.00")},
        {"uuid_cfdi": "tarde", "tipo": "I", "fecha": date(2026, 11, 20), "fecha_hora": datetime(2026, 11, 20, 18, 1), "rfc_emisor": "A", "nombre_emisor": "A SA", "total": Decimal("232.00")},
        {"uuid_cfdi": "sabado", "tipo": "I", "fecha": date(2026, 11, 21), "fecha_hora": datetime(2026, 11, 21, 9, 0), "rfc_emisor": "B", "nombre_emisor": "B SA", "total": Decimal("116.00")},
        {"uuid_cfdi": "temprano", "tipo": "E", "fecha": date(2026, 11, 20), "fecha_hora": datetime(2026, 11, 20, 7, 59), "rfc_emisor": "A", "nombre_emisor": "A SA", "total": Decimal("58.00")},
        {"uuid_cfdi": "sin-hora", "tipo": "I", "fecha": date(2026, 11, 20), "fecha_hora": None, "rfc_emisor": "A", "nombre_emisor": "A SA", "total": Decimal("116.00")},
    ]
    alertas_horario, sin_hora = alertas.alertas_fuera_de_horario(facturas_horario, parametros)
    revisar([a["factura_uuid"] for a in alertas_horario] == ["tarde", "sabado", "temprano"] and sin_hora == 1, "fuera de horario: 18:01, sábado y 07:59; 18:00 y 10:00 quedan dentro; sin hora se cuenta aparte")
    revisar(alertas_horario[1]["evidencia"]["dia_nombre"] == "sábado" and "no es día laboral" in alertas_horario[1]["mensaje"] and alertas_horario[0]["gravedad"] == "REVISAR", "la alerta de horario explica día, motivo y gravedad")
    historial = {("P1", "MXN"): (3, 300000)}
    facturas_consumo = [
        {"uuid_cfdi": "justo", "tipo": "I", "fecha": date(2026, 11, 10), "fecha_hora": None, "rfc_emisor": "P1", "nombre_emisor": "P1 SA", "moneda": "MXN", "total": Decimal("3000.00")},
        {"uuid_cfdi": "excede", "tipo": "I", "fecha": date(2026, 11, 11), "fecha_hora": None, "rfc_emisor": "P1", "nombre_emisor": "P1 SA", "moneda": "MXN", "total": Decimal("3000.01")},
        {"uuid_cfdi": "nota", "tipo": "E", "fecha": date(2026, 11, 12), "fecha_hora": None, "rfc_emisor": "P1", "nombre_emisor": "P1 SA", "moneda": "MXN", "total": Decimal("9000.00")},
        {"uuid_cfdi": "poco-historial", "tipo": "I", "fecha": date(2026, 11, 13), "fecha_hora": None, "rfc_emisor": "P2", "nombre_emisor": "P2 SA", "moneda": "MXN", "total": Decimal("9000.00")},
    ]
    atipicas = alertas.alertas_consumo_atipico(facturas_consumo, {("P1", "MXN"): (3, 300000), ("P2", "MXN"): (2, 100000)}, parametros)
    revisar([a["factura_uuid"] for a in atipicas] == ["excede"], "consumo atípico solo cuando supera estrictamente factor por promedio y hay historial mínimo; ignora notas y otra moneda")
    revisar(atipicas[0]["evidencia"]["promedio_historico"] == "1000.00" and atipicas[0]["evidencia"]["facturas_historial"] == 3 and atipicas[0]["evidencia"]["factor_atipico"] == "3.00", "la alerta de consumo atípico trae promedio, conteo y factor")
    estado_presupuesto = {"costos": {"cuentas": []}, "gastos": {"cuentas": [
        {"codigo": "610-001", "nombre": "Refacciones", "importe": "1000.00", "presupuesto_mensual": "800.00", "conceptos": 2},
        {"codigo": "611-001", "nombre": "Justa", "importe": "800.00", "presupuesto_mensual": "800.00", "conceptos": 1},
        {"codigo": "612-001", "nombre": "Sin presupuesto", "importe": "9000.00", "presupuesto_mensual": None, "conceptos": 1},
    ]}}
    alertas_pres = alertas.alertas_presupuesto(estado_presupuesto)
    revisar(len(alertas_pres) == 1 and alertas_pres[0]["id"] == "presupuesto_excedido:610-001" and alertas_pres[0]["importe"] == "200.00" and alertas_pres[0]["evidencia"]["importe_real"] == "1000.00", "presupuesto excedido reporta solo el exceso (200.00) y su evidencia")
    estado_nd = {"costos": {"cuentas": []}, "gastos": {"cuentas": [{"codigo": "609-001", "nombre": "No deducibles", "deducible": False, "filas": [
        {"factura_uuid": "u-1", "item_clave": "1", "concepto_id": 1, "descripcion": "Multa", "importe": "1000.00", "rfc_contraparte": "X", "nombre_contraparte": "X SA", "fecha": "2026-11-20", "origen_clasificacion": "manual", "justificacion": "Multa de tránsito, no deducible por ley"},
        {"factura_uuid": "u-2", "item_clave": "2", "concepto_id": 2, "descripcion": "Recargo", "importe": "500.00", "rfc_contraparte": "X", "nombre_contraparte": "X SA", "fecha": "2026-11-21", "origen_clasificacion": "manual", "justificacion": ""},
    ]}]}}
    alertas_nd = alertas.alertas_no_deducible(estado_nd)
    revisar(len(alertas_nd) == 1 and alertas_nd[0]["factura_uuid"] == "u-2" and alertas_nd[0]["importe"] == "500.00" and alertas_nd[0]["gravedad"] == "ALERTA", "no deducible sin justificar solo alerta el renglón sin justificación escrita")
    estado_comb = {"costos": {"cuentas": []}, "gastos": {"cuentas": [{"codigo": "608-001", "nombre": "Gasolina", "contexto": "vehiculo", "filas": [{"factura_uuid": "g-1", "fecha": "2026-11-21", "descripcion": "Gasolina", "importe": "800.00", "rfc_contraparte": "GAS"}]}]}}
    revisar(len(alertas.alertas_combustible_sin_contexto(estado_comb, None)) == 1, "sin contexto de vehículo alerta el combustible")
    revisar(alertas.alertas_combustible_sin_contexto(estado_comb, {"estado": "respondida", "respuesta": {"unidad": "U-4", "placas": "ABC-123-D", "uso": "Reparto"}}) == [], "con unidad, placas y uso respondidos la alerta de combustible se apaga")
    revisar(len(alertas.alertas_combustible_sin_contexto(estado_comb, {"estado": "respondida", "respuesta": {"unidad": "U-4"}})) == 1, "una respuesta incompleta no apaga la alerta de combustible")
    facturas_vig = [{"uuid_cfdi": "v-1", "tipo": "I", "fecha": date(2026, 11, 22), "fecha_hora": None, "rfc_emisor": "RALA850101AB1", "nombre_emisor": "RAMIREZ LOPEZ ANGEL", "moneda": "MXN", "total": Decimal("9533.33")},
                    {"uuid_cfdi": "v-2", "tipo": "I", "fecha": date(2026, 11, 23), "fecha_hora": None, "rfc_emisor": "XAXX010101000", "nombre_emisor": "PUBLICO EN GENERAL", "moneda": "MXN", "total": Decimal("1160.00")}]
    alertas_vig = alertas.alertas_vigilancia(facturas_vig, {"RALA850101AB1": {"motivo": "Revisión interna", "fuente": "Comité"}})
    revisar(len(alertas_vig) == 1 and alertas_vig[0]["factura_uuid"] == "v-1" and alertas_vig[0]["evidencia"]["motivo"] == "Revisión interna", "lista de vigilancia alerta solo al RFC registrado con motivo y fuente")
    alertas_gen = alertas.alertas_rfc_generico(facturas_vig)
    revisar(len(alertas_gen) == 1 and alertas_gen[0]["factura_uuid"] == "v-2" and "genérico" in alertas_gen[0]["mensaje"], "el RFC genérico de emisor se detecta como proveedor no identificado")
    revisar(alertas._restar_meses(date(2026, 9, 1), 6) == date(2026, 3, 1) and alertas._restar_meses(date(2026, 2, 1), 6) == date(2025, 8, 1), "el historial resta meses cruzando año correctamente")

    print("Validaciones de contabilidad sin base")
    for datos_invalidos, descripcion in [
        ({"codigo": "con espacio", "nombre": "X SA", "tipo": "gasto"}, "código con espacio"),
        ({"codigo": "601", "nombre": "X", "tipo": "gasto"}, "nombre demasiado corto"),
        ({"codigo": "601", "nombre": "Cuenta", "tipo": "inventado"}, "tipo inventado"),
        ({"codigo": "601", "nombre": "Cuenta", "tipo": "ingreso", "deducible": False}, "ingreso no deducible"),
        ({"codigo": "601", "nombre": "Cuenta", "tipo": "gasto", "deducible": False, "presupuesto_mensual": "-1"}, "presupuesto negativo"),
        ({"codigo": "601", "nombre": "Cuenta", "tipo": "gasto", "contexto": "oficina"}, "contexto inventado"),
        ({"codigo": "601", "nombre": "Cuenta", "tipo": "ingreso", "presupuesto_mensual": "100"}, "presupuesto en ingreso"),
    ]:
        try:
            contabilidad._normalizar_cuenta(datos_invalidos)
            revisar(False, f"rechaza {descripcion}")
        except contabilidad.ErrorContabilidad:
            revisar(True, f"rechaza {descripcion}")
    normalizada = contabilidad._normalizar_cuenta({"codigo": " 610-001 ", "nombre": "  Refacciones   varias ", "tipo": "gasto", "deducible": False, "presupuesto_mensual": "800.5"})
    revisar(normalizada["codigo"] == "610-001" and normalizada["nombre"] == "Refacciones varias" and normalizada["presupuesto_mensual"] == Decimal("800.50") and normalizada["deducible"] is False, "normaliza código, nombre y presupuesto de una cuenta")
    revisar(contabilidad._validar_hora("08:00", "Inicio") == time(8, 0), "valida hora HH:MM")
    try:
        contabilidad._validar_hora("8:00", "Inicio")
        revisar(False, "rechaza hora sin dos dígitos")
    except contabilidad.ErrorContabilidad:
        revisar(True, "rechaza hora sin dos dígitos")
    revisar(cola_contable._datos_regla_recordada({"ambito": "recibida", "clave_prod_serv": "80111600", "descripcion": "X"}, "c1", None) == {"ambito": "recibida", "cuenta_id": "c1", "prioridad": 100, "activa": True, "tipo": "clave_prod_serv", "patron": "80111600"}, "una regla recordada usa la clave del producto cuando existe")
    derivada = cola_contable._datos_regla_recordada({"ambito": "recibida", "clave_prod_serv": None, "descripcion": "Papel bond", "origen_item": "concepto"}, "c1", None)
    revisar(derivada["tipo"] == "descripcion" and derivada["patron"] == "Papel bond", "sin clave, la regla recordada usa la descripción")
    try:
        cola_contable._datos_regla_recordada({"ambito": "recibida", "clave_prod_serv": None, "descripcion": "Cabecera sin conceptos", "origen_item": "cabecera"}, "c1", None)
        revisar(False, "rechaza recordar sin regla explícita para una cabecera sin conceptos")
    except contabilidad.ErrorContabilidad:
        revisar(True, "rechaza recordar sin regla explícita para una cabecera sin conceptos")


# ---------------------------------------------------------------------------
# Nivel 2: integración con PostgreSQL, API, worker y XML de ejemplo
# ---------------------------------------------------------------------------

def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de contabilidad con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_cont_"))
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")
    # Este archivo prueba la API del servicio de Contabilidad.
    os.environ["AUDITORIA_SERVICIO"] = "contabilidad"

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import worker
    from api import aplicacion

    RFC_B = "CON240516AB1"
    PWD = "Clave-Cont-2026"
    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (GHA_RFC, NDI_RFC, RFC_B))

    def marcar_segunda_revision_prueba(tenant_id: str, anio: int, mes: int) -> int:
        """Simula segundas revisiones completas (sistema + persona) del mes."""
        from datetime import date as _date
        import json as _json

        import paneles as _paneles
        import segunda_revision as _seg

        inicio = _date(anio, mes, 1)
        fin = _date(anio + 1, 1, 1) if mes == 12 else _date(anio, mes + 1, 1)
        marcadas = 0
        with _psycopg.connect(dsn, row_factory=_dict_row) as con_seg:
            con_seg.execute("SET ROLE rol_app")
            con_seg.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            usuario = con_seg.execute(
                "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s ORDER BY creado_en LIMIT 1",
                (str(tenant_id),),
            ).fetchone()
            if not usuario:
                return 0
            facturas = con_seg.execute(
                "SELECT f.* FROM facturas f "
                "WHERE f.tenant_id = %s AND f.fecha >= %s AND f.fecha < %s "
                " AND NOT EXISTS (SELECT 1 FROM flujo_segunda_revision sr "
                "                  WHERE sr.tenant_id = f.tenant_id AND sr.factura_id = f.id "
                "                    AND sr.estado = 'vigente') "
                "ORDER BY f.fecha, f.uuid_cfdi",
                (str(tenant_id), inicio, fin),
            ).fetchall()
            for factura in facturas:
                factura = dict(factura)
                auto = _paneles.auditoria_automatica(con_seg, tenant_id, factura["id"])
                if not auto or auto.get("estado") != "LISTO":
                    aud = con_seg.execute(
                        "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total, ejecutada_en) "
                        "VALUES (%s, %s, 'LISTO', '610.01', %s, now()) RETURNING id",
                        (str(tenant_id), str(factura["id"]), factura["total"]),
                    ).fetchone()
                    auto = _paneles.auditoria_automatica(con_seg, tenant_id, factura["id"])
                ajustes = _paneles.ajustes_vigentes(con_seg, tenant_id, factura["id"])
                regreso = _paneles.regreso_vigente(con_seg, tenant_id, factura["id"])
                # Si la factura tiene un ajuste manual LISTO, la confirmación la
                # da otra persona (fiscalista) para respetar la persona distinta.
                confirmador = usuario
                if any(a.get("creado_por") == usuario["id"] for a in ajustes):
                    otro = con_seg.execute(
                        "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s AND id <> %s "
                        "ORDER BY creado_en LIMIT 1",
                        (str(tenant_id), str(usuario["id"])),
                    ).fetchone()
                    if not otro:
                        continue
                    confirmador = otro
                huella = _seg.huella_efectiva(
                    con_seg, tenant_id, factura, automatico=auto, ajustes=ajustes, regreso=regreso
                )
                huella_fact = _seg.huella_factura(factura)
                sistema_id = con_seg.execute(
                    "INSERT INTO flujo_segunda_revision_auditoria "
                    "(tenant_id, factura_id, factura_uuid, auditoria_id, version_reglas, resultado, "
                    " resultado_efectivo, hallazgos, bloqueos, huella_resultado, huella_factura, estado) "
                    "VALUES (%s, %s, %s, %s, %s, 'LISTO', 'LISTO', '[]'::jsonb, '[]'::jsonb, %s, %s, 'vigente') "
                    "RETURNING id",
                    (str(tenant_id), str(factura["id"]), factura["uuid_cfdi"], str(auto["auditoria_id"]),
                     _seg.VERSION_REGLAS, huella, huella_fact),
                ).fetchone()["id"]
                con_seg.execute(
                    "INSERT INTO flujo_segunda_revision "
                    "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, otorgado_por_email, "
                    " otorgado_por_nombre, motivo, huella_resultado, huella_factura, auditoria_sistema_id, "
                    " sistema_version_reglas, sistema_ejecutada_en, sistema_resultado, estado) "
                    "VALUES (%s, %s, %s, 'usuario', %s, %s, %s, 'segunda revisión de prueba', %s, %s, %s, %s, now(), 'LISTO', 'vigente')",
                    (str(tenant_id), str(factura["id"]), factura["uuid_cfdi"], str(confirmador["id"]),
                     confirmador["email"], confirmador["nombre"], huella, huella_fact, str(sistema_id),
                     _seg.VERSION_REGLAS),
                )
                marcadas += 1
            con_seg.commit()
        return marcadas

    def login(empresa: str, email: str) -> str:
        return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD}).json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def json_ok(respuesta, esperado: int = 200):
        if respuesta.status_code != esperado:
            raise RuntimeError(f"Se esperaba {esperado} y llegó {respuesta.status_code}: {respuesta.text[:800]}")
        return respuesta.json()

    def get_json(ruta, token, params=None):
        return cliente.get(ruta, params=params, headers=cab(token))

    def post_json(ruta, token, cuerpo=None):
        if cuerpo is None:
            return cliente.post(ruta, headers=cab(token))
        return cliente.post(ruta, json=cuerpo, headers=cab(token))

    def put_json(ruta, token, cuerpo):
        return cliente.put(ruta, json=cuerpo, headers=cab(token))

    def del_json(ruta, token, params=None):
        return cliente.delete(ruta, params=params, headers=cab(token))

    def subir(token: str, nombre: str, datos: bytes | None = None) -> None:
        contenido = datos if datos is not None else (FIX / nombre).read_bytes()
        respuesta = cliente.post(
            "/api/v1/archivos", files={"archivo": (nombre, contenido, "application/xml")}, headers=cab(token)
        )
        if respuesta.status_code != 202:
            raise RuntimeError(f"No se pudo subir {nombre}: {respuesta.status_code} {respuesta.text[:400]}")

    def estado(token: str, anio: int = 2026, mes: int = 11) -> dict:
        return json_ok(get_json("/api/v1/contabilidad/estado-resultados", token, {"anio": anio, "mes": mes}))

    def alertas_de(token: str, anio: int = 2026, mes: int = 11) -> dict:
        return json_ok(get_json("/api/v1/contabilidad/alertas", token, {"anio": anio, "mes": mes}))

    def abiertas(token: str, anio: int = 2026, mes: int = 11) -> list[dict]:
        return json_ok(get_json("/api/v1/contabilidad/preguntas", token, {"estado": "abierta", "anio": anio, "mes": mes}))["preguntas"]

    def cuenta_de(est: dict, seccion: str, codigo: str) -> dict | None:
        return next((c for c in est[seccion]["cuentas"] if c["codigo"] == codigo), None)

    def alertas_tipo(resultado: dict, tipo: str) -> list[dict]:
        return [a for a in resultado["alertas"] if a["tipo"] == tipo]

    print("Preparación con base")
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn}, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    rec_id = api_cli.crear_empresa("Receptora GHA", GHA_RFC)
    emi_id = api_cli.crear_empresa("Emisora NDI", NDI_RFC)
    api_cli.crear_empresa("Ajena Contable", RFC_B)
    api_cli.crear_usuario(GHA_RFC, "admin@gha.mx", "Admin GHA", "administrador", PWD)
    api_cli.crear_usuario(GHA_RFC, "fiscal@gha.mx", "Fiscal GHA", "fiscalista", PWD)
    api_cli.crear_usuario(GHA_RFC, "auditor@gha.mx", "Auditor GHA", "auditor", PWD)
    api_cli.crear_usuario(GHA_RFC, "captura@gha.mx", "Captura GHA", "capturista", PWD)
    api_cli.crear_usuario(NDI_RFC, "admin@ndi.mx", "Admin NDI", "administrador", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bcont.mx", "Admin Ajena", "administrador", PWD)
    tok_admin = login(GHA_RFC, "admin@gha.mx")
    tok_fiscal = login(GHA_RFC, "fiscal@gha.mx")
    tok_auditor = login(GHA_RFC, "auditor@gha.mx")
    tok_captura = login(GHA_RFC, "captura@gha.mx")
    tok_ndi = login(NDI_RFC, "admin@ndi.mx")
    tok_b = login(RFC_B, "admin@bcont.mx")

    try:
        print("Carga de facturas de ejemplo y facturas generadas")
        for nombre in FIXTURES_GHA:
            subir(tok_admin, nombre)
        for nombre, datos in GENERADOS_GHA:
            subir(tok_admin, nombre, datos)
        for nombre in FIXTURES_NDI:
            subir(tok_ndi, nombre)
        procesados_gha = worker.procesar_todos(tenant_id=rec_id, limite=100)
        procesados_ndi = worker.procesar_todos(tenant_id=emi_id, limite=100)
        revisar(len(procesados_gha) == 17 and all(p["estado"] == "terminado" for p in procesados_gha), "el worker procesa los 12 XML de ejemplo y 5 facturas generadas de GHA")
        revisar(len(procesados_ndi) == 9 and all(p["estado"] == "terminado" for p in procesados_ndi), "el worker procesa los 9 XML de NDI")
        with psycopg.connect(dsn) as con:
            auto_gha = con.execute("SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
            auto_ndi = con.execute("SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s", (emi_id,)).fetchone()[0]
        revisar(auto_gha >= 1 and auto_ndi >= 1, "el worker de Contabilidad ya preparó la cola de dudas de los meses importados")
        # El resto de esta suite prueba la cola manual desde cero («preparar periodo»).
        with psycopg.connect(dsn) as con:
            con.execute("DELETE FROM preguntas_contables WHERE tenant_id IN (%s, %s)", (rec_id, emi_id))
        with psycopg.connect(dsn) as con:
            total_gha = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
            total_ndi = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (emi_id,)).fetchone()[0]
            hora_01 = con.execute("SELECT fecha_hora FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01)).fetchone()[0]
            hora_mala = con.execute("SELECT fecha_hora FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_PAPEL_GRANDE)).fetchone()[0]
        revisar(total_gha == 15 and total_ndi == 8, "quedan guardadas 15 facturas en GHA y 8 en NDI (la sin timbre no entra)")
        revisar(hora_01 == datetime(2026, 11, 20, 10, 15, 30) and hora_mala == datetime(2026, 9, 16, 11, 0, 0), "la hora de emisión del CFDI queda guardada en facturas")

        print("Estado inicial, catálogo y cuentas")
        inicial = estado(tok_admin)
        revisar(inicial["periodo"] == {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30", "empresa_rfc": GHA_RFC, "empresa_nombre": "Receptora GHA"}, "el estado reporta el periodo y la empresa")
        revisar(inicial["estado"] == "borrador" and inicial["completo"] is False and inicial["conteos"]["items"] == 10 and inicial["conteos"]["pendientes"] == 10, "sin catálogo ni reglas los 10 renglones de noviembre quedan pendientes")
        revisar(inicial["cuadre"]["base_total"] == "39960.00" and inicial["cuadre"]["base_facturas"] == "39960.00" and inicial["cuadre"]["cuadra"] is True and inicial["cuadre"]["facturas_incluidas"] == 10 and inicial["cuadre"]["facturas_excluidas"] == 1, "el cuadre inicial: base 39,960.00, 10 facturas incluidas y 1 excluida")
        revisar(inicial["excluidas"] == [{"factura_uuid": UUID_05, "fecha": "2026-11-23", "tipo": "I", "moneda": "USD", "motivo": "moneda extranjera (USD); el estado solo procesa MXN"}], "la factura en dólares queda excluida con su motivo")
        revisar(inicial["estado_clasificacion"]["pendientes"] == 10 and inicial["estado_clasificacion"]["cola_en_cero"] is False and inicial["resultado"] == "0.00", "sin clasificar: cola abierta, resultado en cero y estado borrador")
        revisar(
            inicial["polizas"] == {"completa": False, "etiqueta": "incompleta, no contabilizar", "exportable": False, "contabilizable": False, "alcance": "resultados_un_solo_lado"},
            "el estado expone las pólizas como incompletas, no contabilizar",
        )
        for tipo_export in ("polizas", "balanza"):
            for formato in ("json", "csv"):
                r_borrador = cliente.get(
                    "/api/v1/contabilidad/exportacion",
                    params={"anio": 2026, "mes": 11, "tipo": tipo_export, "formato": formato},
                    headers=cab(tok_admin),
                )
                revisar(
                    r_borrador.status_code == 409 and "incompleta" in r_borrador.text and "no se contabilizan" in r_borrador.text,
                    f"con dudas pendientes la exportación de {tipo_export} en {formato} responde 409 y explica que las pólizas están incompletas",
                )
        revisar(cliente.get("/api/v1/contabilidad/estado-resultados", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión el estado de resultados responde 401")
        revisar(cliente.get("/api/v1/contabilidad/alertas", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión las alertas responden 401")
        revisar(get_json("/api/v1/contabilidad/estado-resultados", tok_admin, {"anio": 2026, "mes": 13}).status_code in (400, 422), "un mes inválido se rechaza")

        revisar(post_json("/api/v1/contabilidad/cuentas", tok_captura, {"codigo": "699-001", "nombre": "Temporal", "tipo": "gasto"}).status_code == 403, "un capturista no crea cuentas")
        revisar(post_json("/api/v1/contabilidad/cuentas/iniciales", tok_auditor).status_code == 403, "un auditor no carga el catálogo inicial")
        revisar(json_ok(post_json("/api/v1/contabilidad/cuentas", tok_b, {"codigo": "699-001", "nombre": "Temporal", "tipo": "gasto"}), 201)["cuenta"]["codigo"] == "699-001", "otra empresa crea su propia cuenta")
        sin_catalogo_b = estado(tok_b)
        revisar(sin_catalogo_b["catalogo"]["cuentas"] == 1 and not json_ok(get_json("/api/v1/contabilidad/cuentas", tok_admin))["cuentas"], "el catálogo de otra empresa no aparece en GHA")
        iniciales = json_ok(post_json("/api/v1/contabilidad/cuentas/iniciales", tok_admin))
        revisar(len(iniciales["creadas"]) == 12 and iniciales["existentes"] == 0 and len(iniciales["cuentas"]) == 12, "el catálogo sugerido crea 12 cuentas en GHA")
        repetido = json_ok(post_json("/api/v1/contabilidad/cuentas/iniciales", tok_fiscal))
        revisar(repetido["creadas"] == [] and repetido["existentes"] == 12 and len(repetido["cuentas"]) == 12, "cargar otra vez el catálogo inicial es idempotente")
        cuentas = {c["codigo"]: c for c in json_ok(get_json("/api/v1/contabilidad/cuentas", tok_auditor))["cuentas"]}
        revisar(cuentas["608-001"]["contexto"] == "vehiculo" and cuentas["609-001"]["deducible"] is False and cuentas["401-001"]["tipo"] == "ingreso", "el catálogo sugerido marca gasolina con contexto vehículo y gastos no deducibles")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "401-001", "nombre": "Otra", "tipo": "ingreso"}).status_code == 409, "un código de cuenta duplicado da 409")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "698-001", "nombre": "Mala", "tipo": "inventado"}).status_code == 400, "un tipo de cuenta inventado da 400")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "698-001", "nombre": "Mala", "tipo": "ingreso", "deducible": False}).status_code == 400, "una cuenta de ingreso no puede ser no deducible")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "698-001", "nombre": "Mala", "tipo": "gasto", "presupuesto_mensual": "-5"}).status_code == 400, "un presupuesto negativo se rechaza")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "698 001", "nombre": "Mala", "tipo": "gasto"}).status_code == 400, "un código con espacio se rechaza")
        revisar(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "698-001", "nombre": "Mala", "tipo": "gasto", "contexto": "oficina"}).status_code == 400, "un contexto inventado se rechaza")
        insumos = json_ok(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "501-100", "nombre": "Insumos de operación", "tipo": "costo"}), 201)["cuenta"]
        refacciones = json_ok(post_json("/api/v1/contabilidad/cuentas", tok_fiscal, {"codigo": "610-001", "nombre": "Refacciones y consumibles", "tipo": "gasto", "presupuesto_mensual": "800.00"}), 201)["cuenta"]
        temporal = json_ok(post_json("/api/v1/contabilidad/cuentas", tok_admin, {"codigo": "699-001", "nombre": "Cuenta temporal", "tipo": "gasto"}), 201)["cuenta"]
        revisar(refacciones["presupuesto_mensual"] == "800.00" and refacciones["tipo"] == "gasto", "se crea la cuenta de refacciones con presupuesto mensual de 800.00")
        desactivada = json_ok(put_json(f"/api/v1/contabilidad/cuentas/{temporal['id']}", tok_admin, {"activa": False}))["cuenta"]
        revisar(desactivada["activa"] is False and desactivada["codigo"] == "699-001", "el administrador desactiva una cuenta sin borrarla")
        revisar(put_json("/api/v1/contabilidad/cuentas/00000000-0000-0000-0000-000000000000", tok_admin, {"nombre": "Nadie"}).status_code == 404, "editar una cuenta inexistente da 404")

        print("Reglas contables: validación, prioridad y conflicto")
        base_regla = {"ambito": "recibida", "tipo": "clave_prod_serv", "patron": "81111500", "cuenta_id": cuentas["601-001"]["id"], "prioridad": 100}
        revisar(post_json("/api/v1/contabilidad/reglas", tok_captura, base_regla).status_code == 403, "un capturista no crea reglas")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_auditor, base_regla).status_code == 403, "un auditor no crea reglas")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "ambito": "otra"}).status_code == 400, "un ámbito de regla inventado da 400")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "tipo": "raro"}).status_code == 400, "un tipo de regla inventado da 400")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "patron": "   "}).status_code in (400, 422), "un patrón vacío se rechaza")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "ambito": "emitida", "cuenta_id": cuentas["601-001"]["id"]}).status_code == 400, "una regla de emitidas no puede apuntar a cuenta de gasto")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "cuenta_id": cuentas["401-001"]["id"]}).status_code == 400, "una regla de recibidas no puede apuntar a cuenta de ingreso")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "cuenta_id": temporal["id"]}).status_code == 400, "una regla no puede apuntar a una cuenta inactiva")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "prioridad": 1001}).status_code == 400, "una prioridad fuera de rango da 400")

        def crear_regla(cuerpo: dict, token: str = tok_admin) -> dict:
            return json_ok(post_json("/api/v1/contabilidad/reglas", token, cuerpo), 201)["regla"]

        r1 = crear_regla(base_regla)
        revisar(r1["ambito"] == "recibida" and r1["tipo"] == "clave_prod_serv" and r1["cuenta_codigo"] == "601-001" and r1["prioridad"] == 100 and r1["activa"] is True, "se crea la regla de software por clave 81111500")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {**base_regla, "patron": " 81111500 "}).status_code == 409, "una regla duplicada del mismo ámbito, tipo y patrón da 409")
        r2 = crear_regla({"ambito": "recibida", "tipo": "descripcion", "patron": "honorarios", "cuenta_id": cuentas["604-001"]["id"], "nota": "Honorarios profesionales"})
        r3 = crear_regla({"ambito": "recibida", "tipo": "clave_prod_serv", "patron": "50131600", "cuenta_id": insumos["id"]})
        r4 = crear_regla({"ambito": "recibida", "tipo": "clave_prod_serv", "patron": "80111600", "cuenta_id": cuentas["604-001"]["id"]})
        r5 = crear_regla({"ambito": "recibida", "tipo": "descripcion", "patron": "consultoría", "cuenta_id": cuentas["606-001"]["id"], "nota": "Regla amplia que después se ajusta"})
        r6 = crear_regla({"ambito": "recibida", "tipo": "descripcion", "patron": "gasolina", "cuenta_id": cuentas["608-001"]["id"]})
        revisar(r5["patron"] == "consultoría" and r5["cuenta_codigo"] == "606-001", "se guarda el patrón visible y la cuenta de la regla")
        revisar(len(json_ok(get_json("/api/v1/contabilidad/reglas", tok_auditor))["reglas"]) == 6, "el auditor lista las 6 reglas de su empresa")
        revisar(len(json_ok(get_json("/api/v1/contabilidad/reglas", tok_admin, {"ambito": "recibida", "cuenta_id": cuentas["604-001"]["id"]}))["reglas"]) == 2, "el filtro por ámbito y cuenta devuelve las reglas que apuntan a servicios profesionales")
        revisar(len(json_ok(get_json("/api/v1/contabilidad/reglas", tok_b))["reglas"]) == 0, "otra empresa no ve las reglas de GHA")

        est = estado(tok_admin)
        revisar(est["conteos"] == {"items": 10, "clasificados": 5, "por_regla": 5, "manuales": 0, "pendientes": 5}, "con las reglas: 5 renglones clasificados por regla y 5 pendientes")
        revisar(est["cuadre"]["base_clasificada"] == "2800.00" and est["cuadre"]["base_sin_clasificar"] == "37160.00" and est["pendientes"]["importe"] == "37160.00", "base clasificada 2,800.00 y pendiente 37,160.00")
        software = cuenta_de(est, "gastos", "601-001")
        revisar(software is not None and software["importe"] == "1000.00" and software["conceptos"] == 3 and software["facturas"] == 3, "software: 1,000.00 neto por 3 renglones (incluye la nota de crédito)")
        fila_06 = next(f for f in software["filas"] if f["factura_uuid"] == UUID_06)
        revisar(fila_06["tipo_cfdi"] == "E" and fila_06["signo"] == -1 and fila_06["importe"] == "-1000.00" and fila_06["origen_clasificacion"] == "regla" and fila_06["regla"]["patron"] == "81111500", "la nota de crédito recibida resta 1,000.00 en la cuenta de software")
        fila_01 = next(f for f in software["filas"] if f["factura_uuid"] == UUID_01)
        revisar(fila_01["rfc_contraparte"] == NDI_RFC and fila_01["nombre_contraparte"] == "NUBE DIGITAL SA DE CV" and fila_01["clave_prod_serv"] == "81111500" and fila_01["justificacion"] is None and fila_01["pregunta_id"] is None, "cada fila del estado abre a factura, proveedor, concepto y regla")
        insumos_est = cuenta_de(est, "costos", "501-100")
        revisar(insumos_est is not None and insumos_est["importe"] == "1000.00" and insumos_est["filas"][0]["factura_uuid"] == UUID_03, "la factura exenta de leche queda en costos, cuenta 501-100 por 1,000.00")
        gas_est = cuenta_de(est, "gastos", "608-001")
        revisar(gas_est is not None and gas_est["importe"] == "800.00" and gas_est["contexto"] == "vehiculo" and gas_est["filas"][0]["factura_uuid"] == UUID_GASOLINA, "la gasolina generada se clasifica en 608-001 con contexto vehículo")
        pendientes = est["pendientes"]["filas"]
        revisar(sorted(p["factura_uuid"] for p in pendientes) == sorted([UUID_04, UUID_09, UUID_13, UUID_14, UUID_16]), "quedan pendientes las facturas 04, 09, 13, 14 y 16")
        pend_09 = next(p for p in pendientes if p["factura_uuid"] == UUID_09)
        revisar(pend_09["motivo"] == "regla_ambigua" and [o["codigo"] for o in pend_09["opciones"]] == ["604-001", "606-001"] and pend_09["pregunta_id"] is None, "la factura 09 queda ambigua entre servicios profesionales y viajes, con opciones y sin pregunta aún")
        revisar(next(p for p in pendientes if p["factura_uuid"] == UUID_16)["motivo"] == "sin_regla" and next(p for p in pendientes if p["factura_uuid"] == UUID_13)["origen_item"] == "cabecera", "la 16 no tiene regla y la 13 es un renglón de cabecera sin conceptos")
        revisar(est["estado_clasificacion"]["pendientes"] == 5 and est["estado_clasificacion"]["preguntas_abiertas"] == 0 and est["utilidad_bruta"] == "-1000.00" and est["utilidad_operativa"] == "-2800.00", "el estado parcial reporta utilidad bruta de -1,000.00 y operativa de -2,800.00 con 5 pendientes y 0 preguntas abiertas")

        print("Preparar periodo: cola de dudas de clasificación y contexto")
        revisar(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_captura).status_code == 403, "un capturista no prepara el periodo")
        preparado = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_fiscal))
        revisar(preparado["resumen"] == {"creadas": 6, "actualizadas": 0, "reabiertas": 0, "cerradas": 0} and preparado["pendientes"] == 5 and preparado["cola_en_cero"] is False, "preparar crea 6 preguntas: 5 de clasificación y 1 de contexto")
        revisar(len(preparado["preguntas_abiertas"]) == 6 and preparado["periodo"]["empresa_rfc"] == GHA_RFC, "la respuesta de preparar lista las 6 preguntas abiertas")
        cola = abiertas(tok_auditor)
        q_por_factura = {p["factura_uuid"]: p for p in cola if p["tipo"] == "clasificacion"}
        revisar(set(q_por_factura) == {UUID_04, UUID_09, UUID_13, UUID_14, UUID_16}, "la cola de clasificación tiene una pregunta por cada renglón pendiente")
        revisar(q_por_factura[UUID_09]["motivo"] == "regla_ambigua" and len(q_por_factura[UUID_09]["opciones"]) == 2 and q_por_factura[UUID_09]["importe"] == "20000.00" and q_por_factura[UUID_09]["ambito"] == "recibida", "la pregunta de la 09 explica el conflicto, opciones e importe")
        revisar("reglas" in q_por_factura[UUID_04]["pregunta"] and q_por_factura[UUID_16]["motivo"] == "sin_regla" and "99999999" not in q_por_factura[UUID_16]["pregunta"], "el texto de la pregunta es legible y la de sin regla no inventa clave")
        q_contexto = next(p for p in cola if p["tipo"] == "contexto")
        revisar(q_contexto["clave"] == "contexto:vehiculo:2026:11" and q_contexto["motivo"] == "vehiculo" and q_contexto["importe"] == "800.00" and q_contexto["factura_uuid"] is None and "placas" in q_contexto["pregunta"], "la pregunta de contexto pide unidad, placas y uso por el gasto de gasolina de 800.00")
        otra_vez = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_fiscal))
        revisar(otra_vez["resumen"] == {"creadas": 0, "actualizadas": 6, "reabiertas": 0, "cerradas": 0} and len(otra_vez["preguntas_abiertas"]) == 6, "preparar de nuevo no duplica preguntas y refresca las abiertas")
        est_con_cola = estado(tok_admin)
        pend_09_cola = next(p for p in est_con_cola["pendientes"]["filas"] if p["factura_uuid"] == UUID_09)
        revisar(est_con_cola["estado_clasificacion"]["preguntas_abiertas"] == 6 and pend_09_cola["pregunta_id"] == q_por_factura[UUID_09]["id"] and est_con_cola["estado_clasificacion"]["cola_en_cero"] is False, "el estado enlaza cada pendiente con su pregunta abierta")

        print("Editar prioridad de una regla y cerrar dudas por regla")
        revisar(put_json(f"/api/v1/contabilidad/reglas/{r4['id']}", tok_auditor, {"prioridad": 120}).status_code == 403, "un auditor no edita reglas")
        editada = json_ok(put_json(f"/api/v1/contabilidad/reglas/{r4['id']}", tok_fiscal, {"prioridad": 120}))["regla"]
        revisar(editada["prioridad"] == 120 and editada["patron"] == "80111600" and editada["cuenta_codigo"] == "604-001", "el fiscalista sube la prioridad de la regla de la clave 80111600 a 120")
        tras_prioridad = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_fiscal))
        revisar(tras_prioridad["resumen"]["cerradas"] == 3 and tras_prioridad["resumen"]["creadas"] == 0 and tras_prioridad["resumen"]["reabiertas"] == 0 and tras_prioridad["pendientes"] == 2, "al subir la prioridad se cierran solas las 3 dudas ambiguas y quedan 2 pendientes")
        revisar(sorted(p["factura_uuid"] for p in tras_prioridad["preguntas_abiertas"] if p["tipo"] == "clasificacion") == sorted([UUID_13, UUID_16]) and sum(1 for p in tras_prioridad["preguntas_abiertas"] if p["tipo"] == "contexto") == 1, "la cola abierta queda con las preguntas de la 13, la 16 y la de contexto")
        cerradas = json_ok(get_json("/api/v1/contabilidad/preguntas", tok_auditor, {"estado": "cerrada", "anio": 2026, "mes": 11}))["preguntas"]
        revisar(len(cerradas) == 3 and all(p["cierre_motivo"] == "regla" for p in cerradas), "las preguntas cerradas por regla guardan su motivo de cierre")
        est = estado(tok_admin)
        servicios = cuenta_de(est, "gastos", "604-001")
        revisar(servicios is not None and servicios["importe"] == "35000.00" and servicios["conceptos"] == 3 and servicios["filas"][0]["regla"]["prioridad"] == 120, "la regla con prioridad 120 clasifica 04, 09 y 14 en servicios profesionales por 35,000.00")
        revisar(est["conteos"]["pendientes"] == 2 and est["pendientes"]["importe"] == "2160.00" and est["cuadre"]["base_clasificada"] == "37800.00", "quedan 2 pendientes por 2,160.00 (cabecera 13 y refacción 16)")
        revisar(put_json(f"/api/v1/contabilidad/reglas/{r4['id']}", tok_admin, {"cuenta_id": cuentas["401-001"]["id"]}).status_code == 400, "no se puede cambiar una regla de recibidas a una cuenta de ingreso")
        revisar(post_json("/api/v1/contabilidad/reglas", tok_admin, {"ambito": "recibida", "tipo": "descripcion", "patron": "honorarios", "cuenta_id": cuentas["604-001"]["id"]}).status_code == 409, "duplicar una regla de descripción (mismo patrón normalizado) da 409")

        print("Responder preguntas: validaciones, conflicto con rollback y reglas recordadas")
        q13 = next(p for p in cola if p["factura_uuid"] == UUID_13 and p["tipo"] == "clasificacion")
        q16 = next(p for p in cola if p["factura_uuid"] == UUID_16 and p["tipo"] == "clasificacion")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_captura, {"cuenta_id": refacciones["id"]}).status_code == 403, "un capturista no responde preguntas")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_b, {"cuenta_id": refacciones["id"]}).status_code == 404, "otra empresa no ve ni responde preguntas ajenas")
        revisar(post_json("/api/v1/contabilidad/preguntas/00000000-0000-0000-0000-000000000000/responder", tok_admin, {"cuenta_id": refacciones["id"]}).status_code == 404, "una pregunta inexistente da 404")
        revisar(post_json("/api/v1/contabilidad/preguntas/no-es-uuid/responder", tok_admin, {"cuenta_id": refacciones["id"]}).status_code == 404, "un identificador de pregunta mal formado da 404")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_admin, {}).status_code == 400, "responder sin cuenta contable da 400")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_admin, {"cuenta_id": cuentas["401-001"]["id"]}).status_code == 400, "una factura recibida no se clasifica en cuenta de ingreso")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_admin, {"cuenta_id": temporal["id"]}).status_code == 400, "no se responde con una cuenta inactiva")
        conflicto = post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_admin, {
            "cuenta_id": refacciones["id"], "justificacion": "Intento con regla duplicada", "recordar": True,
            "regla": {"tipo": "clave_prod_serv", "patron": "81111500", "prioridad": 100},
        })
        revisar(conflicto.status_code == 409 and "Ya existe una regla" in conflicto.json()["detail"], "recordar una regla que choca con otra existente da 409 con explicación")
        revisar(any(p["id"] == q16["id"] for p in abiertas(tok_admin)) and len(json_ok(get_json("/api/v1/contabilidad/reglas", tok_admin))["reglas"]) == 6, "el conflicto no deja la pregunta respondida a medias ni crea reglas")
        est_rollback = estado(tok_admin)
        revisar(est_rollback["conteos"]["pendientes"] == 2 and next(p for p in est_rollback["pendientes"]["filas"] if p["factura_uuid"] == UUID_16)["pregunta_id"] == q16["id"], "el conflicto tampoco deja la clasificación manual aplicada")

        resp16 = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_fiscal, {
            "cuenta_id": refacciones["id"], "justificacion": "Refacciones para mantenimiento de equipo", "recordar": True,
        }))
        revisar(resp16["pregunta"]["estado"] == "respondida" and resp16["pregunta"]["respuesta"]["cuenta_codigo"] == "610-001" and resp16["pregunta"]["respuesta"]["recordar"] is True, "el fiscalista responde la 16 a refacciones y pide recordar la regla")
        revisar(resp16["regla"] is not None and resp16["regla"]["tipo"] == "clave_prod_serv" and resp16["regla"]["patron"] == "99999999" and resp16["regla"]["cuenta_codigo"] == "610-001" and resp16["pregunta"]["respuesta"]["regla_id"] == resp16["regla"]["id"], "recordar crea la regla clave 99999999 hacia 610-001 y la deja enlazada en la respuesta")
        revisar(resp16["clasificacion"]["cuenta_tipo"] == "gasto" and resp16["clasificacion"]["justificacion"] == "Refacciones para mantenimiento de equipo", "la respuesta guarda la clasificación manual con su justificación")
        revisar(len(json_ok(get_json("/api/v1/contabilidad/reglas", tok_admin))["reglas"]) == 7, "la empresa tiene ahora 7 reglas contables")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q16['id']}/responder", tok_admin, {"cuenta_id": refacciones["id"]}).status_code == 409, "responder otra vez una pregunta ya respondida da 409")

        sin_regla_explicita = post_json(f"/api/v1/contabilidad/preguntas/{q13['id']}/responder", tok_admin, {"cuenta_id": cuentas["604-001"]["id"], "recordar": True})
        revisar(sin_regla_explicita.status_code == 400 and "no tiene clave ni descripción propia" in sin_regla_explicita.json()["detail"], "una cabecera sin conceptros no puede recordar regla automática; pide regla explícita")
        revisar(any(p["id"] == q13["id"] for p in abiertas(tok_admin)), "la pregunta de cabecera sigue abierta tras el intento rechazado")
        resp13 = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{q13['id']}/responder", tok_fiscal, {
            "cuenta_id": cuentas["604-001"]["id"], "justificacion": "Servicios profesionales facturados sin desglose en el CFDI", "recordar": False,
        }))
        revisar(resp13["regla"] is None and resp13["pregunta"]["respuesta"]["recordar"] is False and resp13["clasificacion"]["item_clave"] == "cabecera", "la cabecera de la 13 se clasifica a mano en servicios profesionales sin crear regla")

        est = estado(tok_fiscal)
        servicios = cuenta_de(est, "gastos", "604-001")
        fila_13 = next(f for f in servicios["filas"] if f["factura_uuid"] == UUID_13)
        revisar(servicios["importe"] == "36160.00" and fila_13["origen_item"] == "cabecera" and fila_13["concepto_id"] is None and fila_13["origen_clasificacion"] == "manual" and fila_13["justificacion"] == "Servicios profesionales facturados sin desglose en el CFDI" and fila_13["pregunta_id"] == q13["id"], "la cabecera de la 13 suma 1,160.00 a servicios profesionales con justificación y pregunta de origen")
        ref_est = cuenta_de(est, "gastos", "610-001")
        revisar(ref_est is not None and ref_est["importe"] == "1000.00" and ref_est["presupuesto_mensual"] == "800.00" and ref_est["filas"][0]["origen_clasificacion"] == "manual" and ref_est["filas"][0]["pregunta_id"] == q16["id"], "refacciones queda con 1,000.00, presupuesto 800.00 y clasificación manual de la pregunta 16")
        revisar(est["completo"] is True and est["estado"] == "completo" and est["estado_clasificacion"]["pendientes"] == 0 and est["estado_clasificacion"]["manuales"] == 2 and est["estado_clasificacion"]["por_regla"] == 8, "el estado queda completo: 8 renglones por regla y 2 manuales")
        revisar(est["estado_clasificacion"]["preguntas_abiertas"] == 1 and est["estado_clasificacion"]["preguntas_abiertas_contexto"] == 1 and est["estado_clasificacion"]["cola_en_cero"] is False, "todavía falta responder la pregunta de contexto: la cola no está en cero")
        revisar(est["utilidad_bruta"] == "-1000.00" and est["utilidad_operativa"] == "-39960.00" and est["resultado"] == "-39960.00" and est["pendientes"]["importe"] == "0.00", "resultado del mes antes de contexto: utilidad bruta -1,000.00 y operativa -39,960.00")
        revisar(est["cuadre"] == {"base_total": "39960.00", "base_clasificada": "39960.00", "base_sin_clasificar": "0.00", "base_facturas": "39960.00", "diferencia_vs_facturas": "0.00", "cuadra": True, "facturas_incluidas": 10, "facturas_excluidas": 1}, "el estado completo cuadra al centavo contra la base declarada de las 10 facturas")

        print("Alertas antes de contexto: combustible, presupuesto y horario")
        avisos = alertas_de(tok_admin)
        combustible = alertas_tipo(avisos, "combustible_sin_contexto")
        revisar(len(combustible) == 1 and combustible[0]["importe"] == "800.00" and combustible[0]["evidencia"]["conceptos"] == 1 and combustible[0]["gravedad"] == "REVISAR", "hay alerta de combustible sin contexto por 800.00 con evidencia de su concepto")
        presupuesto = alertas_tipo(avisos, "presupuesto_excedido")
        revisar(len(presupuesto) == 1 and presupuesto[0]["id"] == "presupuesto_excedido:610-001" and presupuesto[0]["importe"] == "200.00" and presupuesto[0]["evidencia"]["importe_real"] == "1000.00" and presupuesto[0]["evidencia"]["presupuesto_mensual"] == "800.00" and presupuesto[0]["gravedad"] == "ALERTA", "presupuesto excedido en refacciones por 200.00 (gasto 1,000.00 contra 800.00)")
        horario = alertas_tipo(avisos, "fuera_de_horario")
        revisar(sorted(a["factura_uuid"] for a in horario) == sorted([UUID_03, UUID_04, UUID_13, UUID_GASOLINA]), "fuera de horario detecta la 03 (sábado), 04 y 13 (domingo) y la gasolina (sábado 21:30)")
        revisar(not any(a["factura_uuid"] in (UUID_01, UUID_02, UUID_09, UUID_16) for a in horario), "las facturas de viernes o lunes en horario no se marcan")
        alerta_gas = next(a for a in horario if a["factura_uuid"] == UUID_GASOLINA)
        revisar(alerta_gas["evidencia"]["dia_nombre"] == "sábado" and "no es día laboral" in alerta_gas["mensaje"] and alerta_gas["importe"] == "928.00" and alertas_de(tok_admin)["facturas_sin_hora"] == 0, "la alerta de horario de la gasolina explica día, motivo e importe; todas las facturas traen hora")
        revisar(alertas_tipo(avisos, "consumo_atipico") == [] and alertas_tipo(avisos, "proveedor_en_vigilancia") == [] and alertas_tipo(avisos, "no_deducible_sin_justificar") == [], "sin historial, vigilancia ni no deducibles no se inventan alertas de esos tipos")
        revisar(avisos["resumen"]["total"] == 6 and avisos["resumen"]["por_tipo"] == {"presupuesto_excedido": 1, "combustible_sin_contexto": 1, "fuera_de_horario": 4} and avisos["resumen"]["por_gravedad"] == {"ALERTA": 1, "REVISAR": 5}, "resumen de alertas: 6 en total, 1 ALERTA y 5 REVISAR")
        revisar(avisos["parametros"]["origen"] == "defecto" and avisos["parametros"]["hora_inicio"] == "08:00" and avisos["estado_clasificacion"]["preguntas_abiertas_contexto"] == 1, "las alertas usan parámetros por defecto y muestran que falta la pregunta de contexto")

        print("Contexto de vehículo: responder, validar y cerrar la cola")
        q_contexto = next(p for p in abiertas(tok_fiscal) if p["tipo"] == "contexto")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q_contexto['id']}/responder", tok_admin, {"unidad": "Unidad 04", "placas": "ABC-123-D"}).status_code == 400, "el contexto de vehículo exige unidad, placas y uso")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q_contexto['id']}/responder", tok_captura, {"unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto"}).status_code == 403, "un capturista no responde la pregunta de contexto")
        ctx_resp = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{q_contexto['id']}/responder", tok_fiscal, {"unidad": "Unidad 04", "placas": "abc-123-d", "uso": "Reparto de mercancías", "responsable": "Juan Pérez"}))
        revisar(ctx_resp["pregunta"]["estado"] == "respondida" and ctx_resp["pregunta"]["respuesta"]["unidad"] == "Unidad 04" and ctx_resp["pregunta"]["respuesta"]["placas"] == "ABC-123-D" and ctx_resp["pregunta"]["respuesta"]["uso"] == "Reparto de mercancías" and ctx_resp["pregunta"]["respuesta"]["responsable"] == "Juan Pérez" and ctx_resp["regla"] is None, "la pregunta de contexto queda respondida con unidad, placas en mayúsculas, uso y responsable")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{q_contexto['id']}/responder", tok_fiscal, {"unidad": "Otra", "placas": "XYZ", "uso": "Otro"}).status_code == 409, "responder otra vez la pregunta de contexto da 409")
        est = estado(tok_auditor)
        revisar(est["contexto_vehiculo"] is not None and est["contexto_vehiculo"]["respuesta"]["unidad"] == "Unidad 04" and est["contexto_vehiculo"]["respuesta"]["responsable"] == "Juan Pérez" and est["contexto_vehiculo"]["pregunta_id"] == q_contexto["id"], "el estado del mes muestra el contexto del vehículo respondido")
        revisar(est["estado_clasificacion"]["completo"] is True and est["estado_clasificacion"]["cola_en_cero"] is True and est["estado_clasificacion"]["preguntas_abiertas"] == 0 and abiertas(tok_auditor) == [], "con clasificación y contexto mensual resueltos la cola de dudas queda en cero")
        avisos = alertas_de(tok_fiscal)
        revisar(len(alertas_tipo(avisos, "combustible_sin_contexto")) == 1 and avisos["contexto_vehiculo"]["respuesta"]["placas"] == "ABC-123-D" and avisos["resumen"]["total"] == 6, "la respuesta mensual queda como resumen y no apaga la alerta de combustible sin contexto por factura")
        ctx_factura_gas = json_ok(put_json(
            f"/api/v1/contabilidad/contextos-gastos/{UUID_GASOLINA}", tok_fiscal,
            {"unidad": "Unidad 04", "placas": "abc-123-d", "uso": "Reparto de mercancías", "responsable": "Juan Pérez"},
        ))
        revisar(ctx_factura_gas["contexto"]["unidad"] == "Unidad 04" and ctx_factura_gas["contexto"]["placas"] == "ABC-123-D" and ctx_factura_gas["contexto"]["completo"] is True, "el contexto de vehículo por factura se guarda con placas en mayúsculas")
        avisos = alertas_de(tok_fiscal)
        revisar(alertas_tipo(avisos, "combustible_sin_contexto") == [] and avisos["contexto_vehiculo"]["respuesta"]["placas"] == "ABC-123-D" and avisos["resumen"]["total"] == 5, "al registrar el contexto de la factura se apaga la alerta de combustible y quedan 5 alertas (presupuesto y horario)")
        revisar(est["ingresos"]["cuentas"] == [] and est["ingresos"]["total"] == "0.00" and est["costos"]["total"] == "1000.00", "GHA no tiene ingresos emitidos y sus costos son 1,000.00")
        gastos = est["gastos"]["cuentas"]
        revisar([c["codigo"] for c in gastos] == ["601-001", "604-001", "608-001", "610-001"] and [c["importe"] for c in gastos] == ["1000.00", "36160.00", "800.00", "1000.00"] and est["gastos"]["total"] == "38960.00", "gastos por cuenta: software 1,000.00, servicios 36,160.00, gasolina 800.00 y refacciones 1,000.00; total 38,960.00")
        revisar(est["conteos"] == {"items": 10, "clasificados": 10, "por_regla": 8, "manuales": 2, "pendientes": 0}, "conteos finales del mes: 10 renglones, 8 por regla y 2 manuales")

        print("Parámetros de alertas y alertas de horario")
        parametros = json_ok(get_json("/api/v1/contabilidad/parametros", tok_auditor))["parametros"]
        revisar(parametros == {"hora_inicio": "08:00", "hora_fin": "18:00", "dias_laborales": [1, 2, 3, 4, 5], "factor_atipico": "3.00", "meses_historial": 6, "minimo_facturas_historial": 3, "origen": "defecto", "actualizado_en": None}, "los parámetros por defecto son 08:00 a 18:00, lunes a viernes, factor 3.00 y 6 meses")
        revisar(put_json("/api/v1/contabilidad/parametros", tok_captura, {"hora_inicio": "09:00"}).status_code == 403, "un capturista no cambia parámetros")
        for invalido, motivo in [
            ({"hora_inicio": "25:00"}, "hora inválida"),
            ({"hora_inicio": "18:00", "hora_fin": "18:00"}, "inicio igual a fin"),
            ({"dias_laborales": []}, "lista de días vacía"),
            ({"dias_laborales": [1, 8]}, "día fuera de 1 a 7"),
            ({"factor_atipico": "0.50"}, "factor menor que 1"),
            ({"meses_historial": 0}, "meses de historial en cero"),
            ({"minimo_facturas_historial": 0}, "mínimo de facturas en cero"),
        ]:
            revisar(put_json("/api/v1/contabilidad/parametros", tok_admin, invalido).status_code == 400, f"rechaza {motivo}")
        revisar(put_json("/api/v1/contabilidad/parametros", tok_admin, {"hora_inicio": None}).status_code == 400, "un parámetro nulo explícito se rechaza")
        nuevos = json_ok(put_json("/api/v1/contabilidad/parametros", tok_fiscal, {"dias_laborales": [1, 2, 3, 4, 5, 6, 7], "hora_inicio": "09:00", "hora_fin": "18:00"}))["parametros"]
        revisar(nuevos["origen"] == "guardado" and nuevos["dias_laborales"] == [1, 2, 3, 4, 5, 6, 7] and nuevos["hora_inicio"] == "09:00" and nuevos["hora_fin"] == "18:00" and nuevos["factor_atipico"] == "3.00" and nuevos["meses_historial"] == 6, "guardar parámetros conserva los campos no enviados")
        horario = alertas_tipo(alertas_de(tok_admin), "fuera_de_horario")
        revisar(sorted(a["factura_uuid"] for a in horario) == sorted([UUID_05, UUID_GASOLINA]), "con lunes a domingo de 09:00 a 18:00 solo quedan fuera la 05 (08:00) y la gasolina (21:30); la 03 a las 09:00 entra")
        alerta_05 = next(a for a in horario if a["factura_uuid"] == UUID_05)
        revisar("anterior a las 09:00" in alerta_05["mensaje"] and alerta_05["evidencia"]["hora"] == "08:00", "la 05 se marca porque su hora 08:00 es anterior al inicio 09:00")
        restaurados = json_ok(put_json("/api/v1/contabilidad/parametros", tok_admin, {"dias_laborales": [1, 2, 3, 4, 5], "hora_inicio": "08:00"}))["parametros"]
        revisar(restaurados["dias_laborales"] == [1, 2, 3, 4, 5] and restaurados["hora_inicio"] == "08:00" and restaurados["hora_fin"] == "18:00", "se restauran los días y la hora de inicio")
        revisar(sorted(a["factura_uuid"] for a in alertas_tipo(alertas_de(tok_admin), "fuera_de_horario")) == sorted([UUID_03, UUID_04, UUID_13, UUID_GASOLINA]), "al restaurar vuelven las 4 alertas de horario originales")

        print("Lista de vigilancia de proveedores")
        revisar(post_json("/api/v1/contabilidad/vigilancia", tok_captura, {"rfc": "RALA850101AB1", "motivo": "Revisión interna"}).status_code == 403, "un capturista no modifica la lista de vigilancia")
        revisar(post_json("/api/v1/contabilidad/vigilancia", tok_admin, {"rfc": "123", "motivo": "Revisión interna"}).status_code == 400, "un RFC con estructura inválida da 400")
        revisar(post_json("/api/v1/contabilidad/vigilancia", tok_admin, {"rfc": "RALA850101AB1", "motivo": "x"}).status_code == 400, "un motivo demasiado corto da 400")
        vigilante = json_ok(post_json("/api/v1/contabilidad/vigilancia", tok_admin, {"rfc": "rala850101ab1", "motivo": "Revisión interna de honorarios", "fuente": "Comité de riesgos"}), 201)["proveedor"]
        revisar(vigilante["rfc"] == "RALA850101AB1" and vigilante["fuente"] == "Comité de riesgos", "agregar a vigilancia normaliza el RFC a mayúsculas")
        revisar(post_json("/api/v1/contabilidad/vigilancia", tok_admin, {"rfc": "RALA850101AB1", "motivo": "Otra vez"}).status_code == 409, "agregar dos veces el mismo RFC da 409")
        revisar(len(json_ok(get_json("/api/v1/contabilidad/vigilancia", tok_auditor))["proveedores"]) == 1, "el auditor lista la lista de vigilancia de su empresa")
        avisos = alertas_de(tok_admin)
        vig = alertas_tipo(avisos, "proveedor_en_vigilancia")
        revisar(len(vig) == 1 and vig[0]["factura_uuid"] == UUID_04 and vig[0]["importe"] == "9533.33" and vig[0]["evidencia"]["motivo"] == "Revisión interna de honorarios" and vig[0]["gravedad"] == "ALERTA", "el proveedor en vigilancia alerta su factura 04 por 9,533.33 con motivo y fuente")
        revisar(post_json("/api/v1/contabilidad/vigilancia", tok_b, {"rfc": "RALA850101AB1", "motivo": "Lista de otra empresa"}).status_code == 201, "otra empresa puede tener su propia lista de vigilancia")
        revisar(len(alertas_tipo(alertas_de(tok_admin), "proveedor_en_vigilancia")) == 1, "la lista de vigilancia de otra empresa no afecta las alertas de GHA")
        revisar(del_json("/api/v1/contabilidad/vigilancia/RALA850101AB1", tok_captura).status_code == 403, "un capturista no quita proveedores de vigilancia")
        quitado = json_ok(del_json("/api/v1/contabilidad/vigilancia/rala850101ab1", tok_fiscal))
        revisar(quitado["ok"] is True and quitado["proveedor_eliminado"]["rfc"] == "RALA850101AB1", "el fiscalista quita el RFC de la lista de vigilancia")
        revisar(del_json("/api/v1/contabilidad/vigilancia/RALA850101AB1", tok_admin).status_code == 404, "quitar un RFC que no está en vigilancia da 404")
        revisar(alertas_tipo(alertas_de(tok_admin), "proveedor_en_vigilancia") == [], "al quitar el RFC desaparece la alerta de vigilancia")

        print("Clasificación manual: no deducible sin justificar, rejustificar y volver")
        est = estado(tok_admin)
        fila_16 = cuenta_de(est, "gastos", "610-001")["filas"][0]
        item_16 = fila_16["item_clave"]
        revisar(put_json("/api/v1/contabilidad/clasificaciones", tok_auditor, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"]}).status_code == 403, "un auditor no clasifica manualmente")
        revisar(put_json("/api/v1/contabilidad/clasificaciones", tok_b, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"]}).status_code == 404, "otra empresa no clasifica facturas ajenas")
        revisar(put_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16, "item_clave": "999999", "cuenta_id": cuentas["609-001"]["id"]}).status_code == 400, "un renglón que no existe en la factura da 400")
        revisar(put_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_05, "item_clave": "1", "cuenta_id": cuentas["609-001"]["id"]}).status_code == 400, "una factura excluida por moneda extranjera no se clasifica")
        revisar(put_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"], "recordar": True, "regla": {"tipo": "clave_prod_serv", "patron": "99999999"}}).status_code == 409, "reclasificar con regla duplicada da 409 y no toca nada")
        a_no_ded = json_ok(put_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"]}))
        revisar(a_no_ded["clasificacion"]["cuenta_codigo"] == "609-001" and a_no_ded["clasificacion"]["cuenta_tipo"] == "gasto" and a_no_ded["regla"] is None and a_no_ded["ambito"] == "recibida", "el administrador mueve la refacción a gastos no deducibles sin justificación")
        est_nd = estado(tok_admin)
        no_ded = cuenta_de(est_nd, "gastos", "609-001")
        revisar(no_ded is not None and no_ded["importe"] == "1000.00" and no_ded["deducible"] is False and cuenta_de(est_nd, "gastos", "610-001") is None and est_nd["cuadre"]["cuadra"] is True, "la cuenta no deducible muestra 1,000.00 y refacciones desaparece del estado; el cuadre sigue en cero")
        avisos = alertas_de(tok_admin)
        sin_just = alertas_tipo(avisos, "no_deducible_sin_justificar")
        revisar(len(sin_just) == 1 and sin_just[0]["factura_uuid"] == UUID_16 and sin_just[0]["importe"] == "1000.00" and sin_just[0]["evidencia"]["cuenta_codigo"] == "609-001" and sin_just[0]["gravedad"] == "ALERTA", "el gasto no deducible sin justificación escrita genera alerta con su cuenta e importe")
        revisar(alertas_tipo(avisos, "presupuesto_excedido") == [], "al salir la refacción de 610-001 ya no hay exceso de presupuesto")
        con_just = json_ok(put_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"], "justificacion": "Multa por infracción, no deducible por ley; se registra para control interno."}))
        revisar(con_just["clasificacion"]["justificacion"].startswith("Multa por infracción"), "se agrega la justificación escrita a la clasificación manual")
        revisar(alertas_tipo(alertas_de(tok_admin), "no_deducible_sin_justificar") == [], "con justificación escrita la alerta de no deducible se apaga")
        revisar(put_json(f"/api/v1/contabilidad/cuentas/{cuentas['609-001']['id']}", tok_admin, {"tipo": "costo"}).status_code == 409, "no se cambia el tipo de una cuenta que ya tiene clasificaciones manuales")
        vuelta = json_ok(put_json("/api/v1/contabilidad/clasificaciones", tok_fiscal, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": refacciones["id"], "justificacion": "Refacciones para mantenimiento de equipo"}))
        revisar(vuelta["clasificacion"]["cuenta_codigo"] == "610-001" and vuelta["regla"] is None, "el fiscalista devuelve la refacción a refacciones con su justificación")
        avisos = alertas_de(tok_admin)
        presupuesto = alertas_tipo(avisos, "presupuesto_excedido")
        revisar(len(presupuesto) == 1 and presupuesto[0]["importe"] == "200.00" and presupuesto[0]["evidencia"]["importe_real"] == "1000.00" and alertas_tipo(avisos, "no_deducible_sin_justificar") == [], "vuelve la alerta de presupuesto por 200.00 y no hay alertas de no deducible")
        revisar(estado(tok_admin)["resultado"] == "-39960.00" and estado(tok_admin)["cuadre"]["cuadra"] is True, "reclasificar no altera el resultado ni el cuadre")

        print("Borrar clasificación manual y caer a la regla recordada")
        revisar(del_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16}).status_code in (400, 422), "borrar clasificación sin item_clave se rechaza")
        borrada = json_ok(del_json("/api/v1/contabilidad/clasificaciones", tok_fiscal, {"factura_uuid": UUID_16, "item_clave": item_16}))
        revisar(borrada["ok"] is True and borrada["factura_uuid"] == UUID_16 and borrada["item_clave"] == item_16, "se borra la clasificación manual de la refacción")
        revisar(del_json("/api/v1/contabilidad/clasificaciones", tok_admin, {"factura_uuid": UUID_16, "item_clave": item_16}).status_code == 404, "borrar otra vez la clasificación manual da 404")
        est = estado(tok_admin)
        fila_16_regla = cuenta_de(est, "gastos", "610-001")["filas"][0]
        revisar(fila_16_regla["origen_clasificacion"] == "regla" and fila_16_regla["regla"]["patron"] == "99999999" and fila_16_regla["justificacion"] is None and fila_16_regla["pregunta_id"] is None, "al borrar la respuesta manual, la refacción se clasifica con la regla recordada 99999999")
        revisar(est["estado_clasificacion"]["pendientes"] == 0 and est["estado_clasificacion"]["manuales"] == 1 and est["estado_clasificacion"]["por_regla"] == 9, "quedan 9 renglones por regla y 1 manual (la cabecera 13)")
        revisar(any(p["factura_uuid"] == UUID_16 and p["estado"] == "abierta" for p in abiertas(tok_admin)) and est["estado_clasificacion"]["cola_en_cero"] is False, "la pregunta de la 16 se reabre mientras no se vuelva a preparar el periodo")
        recierre = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_fiscal))
        revisar(recierre["resumen"]["cerradas"] == 1 and recierre["resumen"]["creadas"] == 0 and recierre["resumen"]["reabiertas"] == 0 and recierre["pendientes"] == 0 and recierre["cola_en_cero"] is True, "preparar cierra la pregunta de la 16 porque la regla ya la resuelve: cola en cero")
        abierta_16 = next(p for p in json_ok(get_json("/api/v1/contabilidad/preguntas", tok_admin, {"estado": "cerrada", "anio": 2026, "mes": 11}))["preguntas"] if p["factura_uuid"] == UUID_16)
        revisar(abierta_16["cierre_motivo"] == "regla", "la pregunta de la 16 queda cerrada con motivo regla")

        print("Exportación de pólizas y balanza")
        est = estado(tok_auditor)
        revisar(est["estado_clasificacion"]["cola_en_cero"] is True and est["conteos"]["manuales"] == 1 and est["conteos"]["por_regla"] == 9, "el mes queda listo para exportar con la cola en cero")
        revisar(cliente.get("/api/v1/contabilidad/exportacion", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión la exportación responde 401")
        revisar(get_json("/api/v1/contabilidad/exportacion", tok_auditor, {"anio": 2026, "mes": 11, "tipo": "otro"}).status_code == 422, "un tipo de exportación inventado da 422")
        resp_pol = cliente.get("/api/v1/contabilidad/exportacion", params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "csv"}, headers=cab(tok_auditor))
        revisar(resp_pol.status_code == 200 and resp_pol.headers["content-type"].startswith("text/csv") and "polizas_2026_11.csv" in resp_pol.headers.get("content-disposition", "") and resp_pol.content.startswith(b"\xef\xbb\xbf"), "las pólizas en CSV salen como descarga con BOM y nombre polizas_2026_11.csv")
        texto_pol = resp_pol.content.decode("utf-8-sig")
        lector = csv.DictReader(io.StringIO(texto_pol))
        filas_pol = list(lector)
        revisar(lector.fieldnames == ["cuenta_codigo", "cuenta_nombre", "tipo_cuenta", "fecha", "tipo_cfdi", "ambito", "factura_uuid", "contraparte_rfc", "contraparte_nombre", "item_clave", "clave_prod_serv", "descripcion", "debe", "haber", "origen_clasificacion", "regla", "justificacion", "registrado_por", "registrado_en"], "el CSV de pólizas trae las columnas documentadas y las de quién y cuándo al final")
        revisar(len(filas_pol) == 10 and all(f["cuenta_codigo"] != "SIN-CLASIFICAR" for f in filas_pol), "las pólizas tienen un renglón por renglón clasificado (10) y ninguno sin clasificar")
        suma_debe = sum(Decimal(f["debe"]) for f in filas_pol)
        suma_haber = sum(Decimal(f["haber"]) for f in filas_pol)
        revisar(suma_debe == Decimal("40960.00") and suma_haber == Decimal("1000.00") and suma_debe - suma_haber == Decimal("39960.00"), "pólizas: debe 40,960.00, haber 1,000.00; el neto 39,960.00 es el gasto del mes")
        p06 = next(f for f in filas_pol if f["factura_uuid"] == UUID_06)
        revisar(p06["cuenta_codigo"] == "601-001" and p06["tipo_cfdi"] == "E" and p06["debe"] == "0.00" and p06["haber"] == "1000.00" and p06["origen_clasificacion"] == "regla" and p06["regla"] == "clave_prod_serv:81111500 (prioridad 100)", "la nota de crédito 06 sale al haber de software con su regla trazable")
        p13 = next(f for f in filas_pol if f["factura_uuid"] == UUID_13)
        revisar(p13["cuenta_codigo"] == "604-001" and p13["item_clave"] == "cabecera" and p13["debe"] == "1160.00" and p13["origen_clasificacion"] == "manual" and p13["regla"] == "" and "sin desglose" in p13["justificacion"], "la cabecera 13 sale al debe de servicios profesionales como manual con su justificación")
        revisar(bool(p13.get("registrado_por")) and bool(p13.get("registrado_en")), "el renglón manual de la 13 muestra quién lo clasificó y cuándo en el CSV")
        p16 = next(f for f in filas_pol if f["factura_uuid"] == UUID_16)
        revisar(p16["cuenta_codigo"] == "610-001" and p16["debe"] == "1000.00" and p16["origen_clasificacion"] == "regla" and p16["regla"] == "clave_prod_serv:99999999 (prioridad 100)", "la refacción 16 sale con la regla recordada 99999999")
        pgas = next(f for f in filas_pol if f["factura_uuid"] == UUID_GASOLINA)
        revisar(pgas["cuenta_codigo"] == "608-001" and pgas["debe"] == "800.00" and pgas["contraparte_rfc"] == "GAS990101AB1" and pgas["contraparte_nombre"] == "GASOLINERA DEL NORTE SA DE CV", "la gasolina sale al debe de 608-001 con su proveedor")
        resp_pol_json = json_ok(get_json("/api/v1/contabilidad/exportacion", tok_auditor, {"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"}))
        revisar(resp_pol_json["tipo"] == "polizas" and len(resp_pol_json["filas"]) == 10 and resp_pol_json["totales"] == {"filas": 10, "debe": "40960.00", "haber": "1000.00"} and resp_pol_json["completo"] is True and resp_pol_json["cola_en_cero"] is True and resp_pol_json["pendientes"]["filas"] == 0, "la exportación JSON de pólizas trae filas, totales, cuadre y cola en cero")
        resp_bal_json = json_ok(get_json("/api/v1/contabilidad/exportacion", tok_auditor, {"anio": 2026, "mes": 11, "tipo": "balanza", "formato": "json"}))
        balanzas = {f["cuenta_codigo"]: f for f in resp_bal_json["filas"]}
        revisar(list(balanzas) == ["501-100", "601-001", "604-001", "608-001", "610-001"], "la balanza lista las 5 cuentas con movimiento en orden de código")
        revisar(balanzas["601-001"]["debe"] == "2000.00" and balanzas["601-001"]["haber"] == "1000.00" and balanzas["601-001"]["saldo_deudor"] == "1000.00" and balanzas["601-001"]["saldo_acreedor"] == "0.00", "balanza de software: debe 2,000.00, haber 1,000.00, saldo deudor 1,000.00")
        revisar(balanzas["604-001"]["debe"] == "36160.00" and balanzas["608-001"]["debe"] == "800.00" and balanzas["610-001"]["debe"] == "1000.00" and balanzas["501-100"]["saldo_deudor"] == "1000.00", "balanza: servicios 36,160.00, gasolina 800.00, refacciones 1,000.00 e insumos 1,000.00")
        revisar(resp_bal_json["totales"] == {"cuentas": 5, "debe": "40960.00", "haber": "1000.00", "saldo_deudor": "39960.00", "saldo_acreedor": "0.00"}, "totales de balanza: 5 cuentas, debe 40,960.00, haber 1,000.00 y saldo deudor 39,960.00")
        resp_bal_csv = cliente.get("/api/v1/contabilidad/exportacion", params={"anio": 2026, "mes": 11, "tipo": "balanza", "formato": "csv"}, headers=cab(tok_fiscal))
        filas_bal_csv = list(csv.DictReader(io.StringIO(resp_bal_csv.content.decode("utf-8-sig"))))
        revisar(resp_bal_csv.status_code == 200 and len(filas_bal_csv) == 5 and filas_bal_csv[1]["saldo_deudor"] == "1000.00" and "balanza_2026_11.csv" in resp_bal_csv.headers.get("content-disposition", ""), "la balanza en CSV se descarga con 5 cuentas y saldos")

        print("H4-F4 Contabilidad: Excel real, permisos de CSV/copia y bitácora sin datos sensibles")
        import json as _json_h4f4
        from xlsx_lector_prueba import leer_xlsx_crudo
        for tipo_export in ("polizas", "balanza"):
            r_capt_csv = cliente.get(
                "/api/v1/contabilidad/exportacion",
                params={"anio": 2026, "mes": 11, "tipo": tipo_export, "formato": "csv"},
                headers=cab(tok_captura),
            )
            revisar(r_capt_csv.status_code == 403, f"el capturista no puede descargar CSV de {tipo_export} (403)")
            r_capt_xlsx = cliente.get(
                "/api/v1/contabilidad/exportacion",
                params={"anio": 2026, "mes": 11, "tipo": tipo_export, "formato": "xlsx"},
                headers=cab(tok_captura),
            )
            revisar(r_capt_xlsx.status_code == 403, f"el capturista no puede descargar Excel de {tipo_export} (403)")
        revisar(
            cliente.get("/api/v1/contabilidad/exportacion", params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"}, headers=cab(tok_captura)).status_code == 200,
            "el capturista conserva la lectura del JSON de pólizas para la pantalla de solo lectura",
        )
        r_csv_admin = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "csv"},
            headers=cab(tok_admin),
        )
        revisar(r_csv_admin.status_code == 200 and "polizas_2026_11.csv" in r_csv_admin.headers.get("content-disposition", ""), "el administrador sí descarga el CSV de pólizas")
        bit = json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 500}))["eventos"]
        ev_csv_pol = next((e for e in bit if e["evento"] == "exportacion_csv" and e["detalle"].get("hoja") == "polizas" and e.get("usuario") == "admin@gha.mx"), None)
        ev_csv_bal = next((e for e in bit if e["evento"] == "exportacion_csv" and e["detalle"].get("hoja") == "balanza" and e.get("usuario") == "fiscal@gha.mx"), None)
        revisar(
            ev_csv_pol is not None and ev_csv_pol["detalle"].get("periodo") == "2026-11"
            and ev_csv_pol["detalle"].get("filas") == 10 and ev_csv_pol["detalle"].get("filtros") == {}
            and ev_csv_bal is not None and ev_csv_bal["detalle"].get("filas") == 5,
            "cada descarga CSV de pólizas y balanza queda en bitácora con usuario, hoja, periodo y filas",
        )
        revisar(
            not any(e["evento"] in ("exportacion_csv", "exportacion_excel") and e.get("usuario") == "captura@gha.mx" for e in bit),
            "el capturista no tiene eventos de exportación contable en bitácora",
        )
        r_xlsx_pol = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "xlsx"},
            headers=cab(tok_auditor),
        )
        libro_pol = leer_xlsx_crudo(r_xlsx_pol.content)
        revisar(
            r_xlsx_pol.status_code == 200
            and "polizas_2026-11.xlsx" in r_xlsx_pol.headers.get("content-disposition", "")
            and libro_pol["hoja"] == "Pólizas"
            and int(r_xlsx_pol.headers.get("x-exportacion-filas", "0")) == 10
            and libro_pol["congelada"],
            "pólizas en .xlsx real con 10 renglones, primera fila fija y nombre hoja+periodo",
        )
        filas_pol_xlsx = libro_pol["filas"]
        revisar(
            [c["valor"] for c in filas_pol_xlsx[1].values()][:4] == ["Fecha", "Cuenta", "Tipo de cuenta", "Tipo CFDI"]
            and filas_pol_xlsx[2][12]["tipo"] == "n" and filas_pol_xlsx[2][13]["tipo"] == "n"
            and all(not c["formula"] for fila in filas_pol_xlsx.values() for c in fila.values()),
            "las columnas Debe y Haber de pólizas son numéricas y no hay fórmulas",
        )
        totales_pol_xlsx = {
            filas_pol_xlsx[n][1]["valor"]: filas_pol_xlsx[n][2]["valor"]
            for n in filas_pol_xlsx
            if n > 2 + 10 and 1 in filas_pol_xlsx[n] and 2 in filas_pol_xlsx[n]
        }
        revisar(
            totales_pol_xlsx.get("Renglones") == Decimal("10")
            and totales_pol_xlsx.get("Total Debe") == Decimal("40960.00")
            and totales_pol_xlsx.get("Total Haber") == Decimal("1000.00"),
            "los totales de pólizas en Excel coinciden al centavo (40,960.00 / 1,000.00)",
        )
        r_xlsx_bal = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "balanza", "formato": "xlsx"},
            headers=cab(tok_fiscal),
        )
        libro_bal = leer_xlsx_crudo(r_xlsx_bal.content)
        revisar(
            r_xlsx_bal.status_code == 200 and "balanza_2026-11.xlsx" in r_xlsx_bal.headers.get("content-disposition", "")
            and int(r_xlsx_bal.headers.get("x-exportacion-filas", "0")) == 5 and libro_bal["hoja"] == "Balanza",
            "balanza en .xlsx real con 5 cuentas",
        )
        estado_h4 = estado(tok_admin)
        r_res_cuentas = cliente.get(
            "/api/v1/contabilidad/resultados/exportacion",
            params={"anio": 2026, "mes": 11, "hoja": "cuentas"},
            headers=cab(tok_auditor),
        )
        libro_cuentas = leer_xlsx_crudo(r_res_cuentas.content)
        filas_cuentas = libro_cuentas["filas"]
        revisar(
            r_res_cuentas.status_code == 200
            and "resultados_cuentas_2026-11.xlsx" in r_res_cuentas.headers.get("content-disposition", "")
            and libro_cuentas["hoja"] == "Estado de resultados"
            and [c["valor"] for c in filas_cuentas[1].values()] == ["Sección", "Código", "Cuenta o concepto", "Importe", "Conceptos", "Facturas", "Atributos"],
            "Estado de resultados descarga .xlsx real con encabezados legibles y periodo",
        )
        totales_cuentas = {
            filas_cuentas[n][1]["valor"]: filas_cuentas[n][2]["valor"]
            for n in filas_cuentas
            if isinstance(filas_cuentas[n].get(1, {}).get("valor"), str)
            and 2 in filas_cuentas[n] and isinstance(filas_cuentas[n][2].get("valor"), Decimal)
        }
        revisar(
            totales_cuentas.get("Del mes completo · Gastos") == Decimal(estado_h4["gastos"]["total"])
            and totales_cuentas.get("Del mes completo · Resultado") == Decimal(estado_h4["resultado"])
            and totales_cuentas.get("Subtotales de lo filtrado · Gastos") == Decimal(estado_h4["gastos"]["total"])
            and totales_cuentas.get("Resultado de lo filtrado (ingresos − costos − gastos)") == Decimal(estado_h4["resultado"]),
            "los totales de Estado de resultados coinciden al centavo con la pantalla",
        )
        r_res_detalle = cliente.get(
            "/api/v1/contabilidad/resultados/exportacion",
            params={"anio": 2026, "mes": 11, "hoja": "detalle", "q": "GASOLINERA", "col_seccion": "Gastos"},
            headers=cab(tok_admin),
        )
        libro_detalle = leer_xlsx_crudo(r_res_detalle.content)
        filas_detalle = libro_detalle["filas"]
        datos_det_xlsx = [
            filas_detalle[n] for n in sorted(filas_detalle)
            if 2 <= n <= 1 + int(r_res_detalle.headers.get("x-exportacion-filas", "0"))
        ]
        revisar(
            r_res_detalle.status_code == 200
            and libro_detalle["hoja"] == "Detalle de resultados"
            and [c["valor"] for c in filas_detalle[1].values()] == ["Sección", "Cuenta", "Fecha", "Tipo", "Ámbito", "Factura (UUID)", "Contraparte", "Descripción", "Clave SAT", "Renglón", "Importe", "Origen", "Regla o justificación"],
            "Detalle de resultados descarga .xlsx real con encabezados legibles",
        )
        revisar(
            len(datos_det_xlsx) >= 1
            and all(fila[4]["tipo"] == "s" for fila in datos_det_xlsx)
            and all(fila[11]["tipo"] == "n" for fila in datos_det_xlsx)
            and all("GASOLINERA DEL NORTE" in str(fila[7]["valor"]) and "GAS990101AB1" in str(fila[7]["valor"]) for fila in datos_det_xlsx)
            and all(fila[3]["tipo"] == "n" for fila in datos_det_xlsx),
            "el detalle filtrado conserva nombre y RFC en celdas, fecha e importe numéricos",
        )
        revisar(
            cliente.get("/api/v1/contabilidad/resultados/exportacion", params={"anio": 2026, "mes": 11, "hoja": "cuentas"}, headers=cab(tok_captura)).status_code == 403
            and cliente.get("/api/v1/contabilidad/resultados/exportacion", params={"anio": 2026, "mes": 11, "hoja": "cuentas"}).status_code == 401
            and cliente.get("/api/v1/contabilidad/resultados/exportacion", params={"anio": 2026, "mes": 11, "hoja": "otra"}, headers=cab(tok_admin)).status_code == 422,
            "Resultados aplica permisos (capturista 403), exige sesión y valida la hoja",
        )
        r_res_vacio = cliente.get(
            "/api/v1/contabilidad/resultados/exportacion",
            params={"anio": 2026, "mes": 11, "hoja": "detalle", "q": "no-existe-xyz"},
            headers=cab(tok_auditor),
        )
        libro_vacio = leer_xlsx_crudo(r_res_vacio.content)
        revisar(
            r_res_vacio.status_code == 200 and r_res_vacio.headers.get("x-exportacion-filas") == "0"
            and not libro_vacio["filas"].get(2),
            "el filtro sin coincidencias exporta cero filas sin arrastrar datos anteriores",
        )
        bit2 = json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 500}))["eventos"]
        ev_res = next(
            (
                e for e in bit2
                if e["evento"] == "exportacion_excel"
                and e["detalle"].get("hoja") == "resultados_detalle"
                and e["detalle"].get("filtros", {}).get("col_seccion") == "Gastos"
            ),
            None,
        )
        ev_res_txt = _json_h4f4.dumps(ev_res, ensure_ascii=False)
        revisar(
            ev_res is not None and ev_res["detalle"].get("periodo") == "2026-11"
            and ev_res["detalle"].get("filtros", {}).get("q") == "<omitido>"
            and "GASOLINERA" not in ev_res_txt and "GAS990101AB1" not in ev_res_txt,
            "la bitácora de Resultados guarda filtros aplicados sin nombres ni RFC",
        )
        r_copia_capt = cliente.post(
            "/api/v1/exportaciones/copia-hoja",
            headers=cab(tok_captura),
            json={"hoja": "resultados_cuentas", "periodo": "2026-11", "filas": 5, "columnas": 7},
        )
        r_copia_admin = cliente.post(
            "/api/v1/exportaciones/copia-hoja",
            headers=cab(tok_admin),
            json={"hoja": "resultados_cuentas", "periodo": "2026-11", "filas": 5, "columnas": 7},
        )
        revisar(r_copia_capt.status_code == 403 and r_copia_admin.status_code == 201, "Copiar hoja queda bloqueado para capturista y permitido para administrador")
        bit3 = json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 100}))["eventos"]
        ev_copia = next((e for e in bit3 if e["evento"] == "hoja_copiada" and e["detalle"].get("hoja") == "resultados_cuentas"), None)
        revisar(
            ev_copia is not None and ev_copia.get("usuario") == "admin@gha.mx"
            and ev_copia["detalle"].get("periodo") == "2026-11" and ev_copia["detalle"].get("filas") == 5,
            "la copia de hoja contable queda registrada con usuario, hoja, periodo y filas",
        )

        print("F4-3: CSV de Banco en Contabilidad con permisos, registro y bitácora sin datos sensibles")
        import json as _json_f43
        ruta_banco_csv = "/api/v1/contabilidad/banco/conciliacion/exportacion"
        cuerpo_banco = {
            "anio": 2026,
            "mes": 11,
            "filas": 8,
            "columnas": 18,
            "estado": "sin_conciliar",
            "moneda": "USD",
            "con_busqueda": True,
            "buscar": "NDI150203K21 NUBE DIGITAL 11111111-1111-1111-1111-111111111111 cuenta 0123456789",
            "nombre": "NUBE DIGITAL",
        }
        revisar(post_json(ruta_banco_csv, None, cuerpo_banco).status_code == 401, "sin sesión, el registro CSV de Banco responde 401")
        r_banco_capt = post_json(ruta_banco_csv, tok_captura, cuerpo_banco)
        revisar(r_banco_capt.status_code == 403, "el capturista no puede descargar CSV de Banco (403)")
        for tok, email in ((tok_admin, "admin@gha.mx"), (tok_fiscal, "fiscal@gha.mx"), (tok_auditor, "auditor@gha.mx")):
            respuesta = post_json(ruta_banco_csv, tok, cuerpo_banco)
            revisar(respuesta.status_code == 201 and respuesta.json().get("ok") is True, f"{email} registra y descarga CSV de Banco")
        bit_banco = json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 200}))["eventos"]
        eventos_banco = [
            e for e in bit_banco
            if e["evento"] == "exportacion_csv" and e["detalle"].get("hoja") == "banco_conciliacion"
        ]
        revisar(
            len(eventos_banco) == 3
            and {e["usuario"] for e in eventos_banco} == {"admin@gha.mx", "fiscal@gha.mx", "auditor@gha.mx"}
            and all(
                e["detalle"].get("periodo") == "2026-11"
                and e["detalle"].get("filas") == 8
                and e["detalle"].get("columnas") == 18
                and e["detalle"].get("formato") == "csv"
                and e["detalle"].get("filtros") == {"estado": "sin_conciliar", "moneda": "USD", "buscar": "<omitido>"}
                for e in eventos_banco
            ),
            "cada descarga de CSV de Banco deja un registro con usuario, periodo, filtros de catálogo y filas",
        )
        revisar(
            "NDI150203K21" not in _json_f43.dumps(eventos_banco, ensure_ascii=False)
            and "NUBE DIGITAL" not in _json_f43.dumps(eventos_banco, ensure_ascii=False)
            and "11111111-1111-1111-1111-111111111111" not in _json_f43.dumps(eventos_banco, ensure_ascii=False)
            and "0123456789" not in _json_f43.dumps(eventos_banco, ensure_ascii=False)
            and not any(e["evento"] == "exportacion_csv" and e["detalle"].get("hoja") == "banco_conciliacion" and e["usuario"] == "captura@gha.mx" for e in bit_banco),
            "la bitácora del CSV de Banco no guarda RFC, nombres, UUID, cuenta ni búsqueda libre",
        )
        revisar(
            post_json(ruta_banco_csv, tok_admin, {**cuerpo_banco, "estado": "inventado"}).status_code == 422
            and post_json(ruta_banco_csv, tok_admin, {**cuerpo_banco, "moneda": "NUBE"}).status_code == 422
            and post_json(ruta_banco_csv, tok_admin, {**cuerpo_banco, "mes": 13}).status_code == 422,
            "el registro CSV de Banco rechaza filtros fuera de catálogo y periodos inválidos",
        )
        bit_ajena = json_ok(get_json("/api/v1/bitacora", tok_b, {"limite": 200}))["eventos"]
        revisar(
            not any(e["evento"] == "exportacion_csv" and e["detalle"].get("hoja") == "banco_conciliacion" for e in bit_ajena),
            "la bitácora del CSV de Banco de GHA no se mezcla con la de otra empresa",
        )

        avisos = alertas_de(tok_auditor)
        revisar(avisos["resumen"]["total"] == 5 and avisos["resumen"]["por_tipo"] == {"presupuesto_excedido": 1, "fuera_de_horario": 4} and avisos["resumen"]["por_gravedad"] == {"ALERTA": 1, "REVISAR": 4} and avisos["estado_clasificacion"]["cola_en_cero"] is True, "alertas finales de noviembre: 1 de presupuesto y 4 de horario; el auditor las lee y la cola está en cero")

        print("Consumo atípico en septiembre")
        sep = alertas_de(tok_admin, 2026, 9)
        atipicas = alertas_tipo(sep, "consumo_atipico")
        revisar(len(atipicas) == 1 and atipicas[0]["factura_uuid"] == UUID_PAPEL_GRANDE and atipicas[0]["importe"] == "5800.00" and atipicas[0]["gravedad"] == "REVISAR", "septiembre alerta la factura grande de papelería por 5,800.00")
        revisar(atipicas[0]["evidencia"]["facturas_historial"] == 3 and atipicas[0]["evidencia"]["promedio_historico"] == "1160.00" and atipicas[0]["evidencia"]["suma_historica"] == "3480.00" and atipicas[0]["evidencia"]["factor_atipico"] == "3.00" and atipicas[0]["evidencia"]["meses_historial"] == 6 and atipicas[0]["evidencia"]["rfc_emisor"] == "PAP990101AB1", "la evidencia del consumo atípico: 3 facturas previas, promedio 1,160.00, suma 3,480.00 y factor 3.00")
        revisar("supera 3.00 veces" in atipicas[0]["mensaje"] and "5580.00" not in atipicas[0]["mensaje"] and "PAPELERIA CENTRAL SA DE CV" in atipicas[0]["mensaje"], "el mensaje de consumo atípico explica proveedor, importe y comparación")
        revisar(json_ok(put_json("/api/v1/contabilidad/parametros", tok_admin, {"factor_atipico": "10.00"}))["parametros"]["factor_atipico"] == "10.00", "se sube el factor atípico a 10.00")
        revisar(alertas_tipo(alertas_de(tok_admin, 2026, 9), "consumo_atipico") == [], "con factor 10.00 la factura de 5,800.00 ya no es atípica frente a 3,480.00")
        revisar(json_ok(put_json("/api/v1/contabilidad/parametros", tok_admin, {"factor_atipico": "3.00"}))["parametros"]["factor_atipico"] == "3.00", "se restaura el factor atípico a 3.00")
        revisar(len(alertas_tipo(alertas_de(tok_admin, 2026, 9), "consumo_atipico")) == 1, "con factor 3.00 la alerta de consumo atípico vuelve")

        print("NDI: ingresos emitidos, reglas recordadas, borrar y recrear regla")
        revision_ndi = worker.procesar_todos(tenant_id=emi_id, limite=100)
        revisar(revision_ndi == [] and len(json_ok(post_json("/api/v1/contabilidad/cuentas/iniciales", tok_ndi))["creadas"]) == 12, "NDI carga su catálogo inicial de 12 cuentas sin reprocesar trabajos")
        cuentas_ndi = {c["codigo"]: c for c in json_ok(get_json("/api/v1/contabilidad/cuentas", tok_ndi))["cuentas"]}
        regla_ndi = json_ok(post_json("/api/v1/contabilidad/reglas", tok_ndi, {"ambito": "emitida", "tipo": "clave_prod_serv", "patron": "81111500", "cuenta_id": cuentas_ndi["401-001"]["id"], "nota": "Licencias de software"}), 201)["regla"]
        revisar(regla_ndi["ambito"] == "emitida" and regla_ndi["cuenta_codigo"] == "401-001" and regla_ndi["cuenta_tipo"] == "ingreso", "NDI crea una regla de emitidas hacia ingresos por la clave 81111500")
        est_ndi = estado(tok_ndi)
        revisar(est_ndi["ingresos"]["total"] == "2000.00" and cuenta_de(est_ndi, "ingresos", "401-001")["importe"] == "2000.00" and cuenta_de(est_ndi, "ingresos", "401-001")["conceptos"] == 4, "NDI clasifica 01, 02, 06 y 10 en ventas y servicios con neto de 2,000.00")
        pend_ndi = est_ndi["pendientes"]
        revisar(pend_ndi["importe"] == "27160.00" and pend_ndi["emitidas_importe"] == "27160.00" and pend_ndi["recibidas_importe"] == "0.00" and est_ndi["cuadre"]["base_total"] == "29160.00" and est_ndi["cuadre"]["cuadra"] is True, "NDI tiene 27,160.00 pendientes de ingresos y su base total cuadra en 29,160.00")
        prep_ndi = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_ndi))
        revisar(prep_ndi["resumen"] == {"creadas": 4, "actualizadas": 0, "reabiertas": 0, "cerradas": 0} and prep_ndi["pendientes"] == 4 and len(prep_ndi["preguntas_abiertas"]) == 4 and all(p["tipo"] == "clasificacion" for p in prep_ndi["preguntas_abiertas"]), "preparar en NDI abre 4 preguntas de clasificación y ninguna de contexto")
        preg_ndi = {p["factura_uuid"]: p for p in abiertas(tok_ndi)}
        revisar(set(preg_ndi) == {UUID_09, UUID_14, UUID_13, UUID_16} and preg_ndi[UUID_09]["ambito"] == "emitida" and preg_ndi[UUID_09]["importe"] == "20000.00", "NDI tiene preguntas para 09, 14, 13 y 16 con ámbito emitida")
        resp_09 = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{preg_ndi[UUID_09]['id']}/responder", tok_ndi, {"cuenta_id": cuentas_ndi["402-001"]["id"], "justificacion": "Consultoría de procesos", "recordar": True}))
        revisar(resp_09["regla"] is not None and resp_09["regla"]["tipo"] == "clave_prod_serv" and resp_09["regla"]["patron"] == "80111600" and resp_09["regla"]["cuenta_codigo"] == "402-001" and resp_09["regla"]["ambito"] == "emitida", "responder la 09 con recordar crea la regla de la clave 80111600 hacia otros ingresos por servicios")
        est_ndi = estado(tok_ndi)
        revisar(cuenta_de(est_ndi, "ingresos", "402-001")["importe"] == "25000.00" and cuenta_de(est_ndi, "ingresos", "402-001")["conceptos"] == 2 and est_ndi["estado_clasificacion"]["pendientes"] == 2, "la regla recordada clasifica también la 14: otros ingresos por servicios suma 25,000.00 y quedan 2 pendientes")
        prep2_ndi = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_ndi))
        revisar(prep2_ndi["resumen"] == {"creadas": 0, "actualizadas": 2, "reabiertas": 0, "cerradas": 1} and prep2_ndi["pendientes"] == 2 and len(prep2_ndi["preguntas_abiertas"]) == 2, "preparar de nuevo cierra la pregunta de la 14 por regla y deja abiertas 13 y 16")
        revisar(post_json(f"/api/v1/contabilidad/preguntas/{preg_ndi[UUID_16]['id']}/responder", tok_ndi, {"cuenta_id": cuentas_ndi["401-001"]["id"], "recordar": True, "regla": {"tipo": "clave_prod_serv", "patron": "81111500"}}).status_code == 409, "en NDI recordar una regla duplicada de la clave 81111500 da 409")
        resp_16_ndi = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{preg_ndi[UUID_16]['id']}/responder", tok_ndi, {"cuenta_id": cuentas_ndi["401-001"]["id"], "justificacion": "Refacción con clave genérica", "recordar": True}))
        revisar(resp_16_ndi["regla"]["patron"] == "99999999" and resp_16_ndi["regla"]["cuenta_codigo"] == "401-001", "la 16 de NDI se responde hacia ventas y servicios con regla 99999999 recordada")
        resp_13_ndi = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{preg_ndi[UUID_13]['id']}/responder", tok_ndi, {"cuenta_id": cuentas_ndi["402-001"]["id"], "justificacion": "Servicios profesionales sin desglose en el CFDI", "recordar": False}))
        revisar(resp_13_ndi["regla"] is None and resp_13_ndi["clasificacion"]["item_clave"] == "cabecera", "la cabecera 13 de NDI se clasifica a mano en otros ingresos por servicios")
        est_ndi = estado(tok_ndi)
        revisar(est_ndi["completo"] is True and est_ndi["estado_clasificacion"]["cola_en_cero"] is True and est_ndi["ingresos"]["total"] == "29160.00" and cuenta_de(est_ndi, "ingresos", "401-001")["importe"] == "3000.00" and cuenta_de(est_ndi, "ingresos", "402-001")["importe"] == "26160.00", "estado de NDI completo: ingresos 29,160.00 (ventas 3,000.00 y otros servicios 26,160.00)")
        revisar(est_ndi["costos"]["total"] == "0.00" and est_ndi["gastos"]["total"] == "0.00" and est_ndi["utilidad_bruta"] == "29160.00" and est_ndi["resultado"] == "29160.00" and est_ndi["cuadre"]["base_facturas"] == "29160.00" and est_ndi["cuadre"]["facturas_incluidas"] == 8, "NDI no tiene costos ni gastos: utilidad bruta y resultado de 29,160.00 contra 8 facturas emitidas")
        reglas_ndi = {r["patron"]: r for r in json_ok(get_json("/api/v1/contabilidad/reglas", tok_ndi))["reglas"]}
        revisar(set(reglas_ndi) == {"81111500", "80111600", "99999999"}, "NDI tiene 3 reglas activas: 81111500, 80111600 y 99999999")
        borrada_regla = json_ok(del_json(f"/api/v1/contabilidad/reglas/{reglas_ndi['80111600']['id']}", tok_ndi))
        revisar(borrada_regla["ok"] is True and borrada_regla["regla_eliminada"]["patron"] == "80111600", "NDI borra la regla de la clave 80111600")
        est_ndi = estado(tok_ndi)
        revisar(est_ndi["completo"] is False and est_ndi["estado_clasificacion"]["pendientes"] == 1 and est_ndi["pendientes"]["filas"][0]["factura_uuid"] == UUID_14 and est_ndi["pendientes"]["importe"] == "5000.00", "sin la regla, la factura 14 vuelve a quedar pendiente por 5,000.00")
        reabre = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_ndi))
        revisar(reabre["resumen"]["reabiertas"] == 1 and reabre["resumen"]["creadas"] == 0 and reabre["pendientes"] == 1 and [p["factura_uuid"] for p in reabre["preguntas_abiertas"]] == [UUID_14], "preparar reabre la pregunta cerrada de la 14 por la regla borrada")
        recreada = json_ok(post_json("/api/v1/contabilidad/reglas", tok_ndi, {"ambito": "emitida", "tipo": "clave_prod_serv", "patron": "80111600", "cuenta_id": cuentas_ndi["402-001"]["id"], "nota": "Recreada"}), 201)["regla"]
        revisar(recreada["patron"] == "80111600" and recreada["cuenta_codigo"] == "402-001", "NDI recrea la regla de la clave 80111600")
        cierre_ndi = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_ndi))
        revisar(cierre_ndi["resumen"]["cerradas"] == 1 and cierre_ndi["resumen"]["reabiertas"] == 0 and cierre_ndi["cola_en_cero"] is True and estado(tok_ndi)["resultado"] == "29160.00", "al recrear la regla se cierra la pregunta de la 14 y el resultado de NDI vuelve a 29,160.00")
        export_ndi = json_ok(get_json("/api/v1/contabilidad/exportacion", tok_ndi, {"anio": 2026, "mes": 11, "tipo": "balanza", "formato": "json"}))
        saldos_ndi = {f["cuenta_codigo"]: f for f in export_ndi["filas"]}
        revisar(saldos_ndi["401-001"]["debe"] == "1000.00" and saldos_ndi["401-001"]["haber"] == "4000.00" and saldos_ndi["401-001"]["saldo_acreedor"] == "3000.00" and saldos_ndi["402-001"]["saldo_acreedor"] == "26160.00" and export_ndi["totales"]["saldo_acreedor"] == "29160.00" and export_ndi["totales"]["saldo_deudor"] == "0.00", "balanza de NDI: ingresos acreedores por 3,000.00 y 26,160.00; total acreedor 29,160.00")

        print("Aislamiento entre empresas y bitácora")
        est_b = estado(tok_b)
        revisar(est_b["conteos"]["items"] == 0 and est_b["ingresos"]["total"] == "0.00" and est_b["gastos"]["total"] == "0.00" and est_b["cuadre"]["cuadra"] is True and est_b["estado_clasificacion"]["cola_en_cero"] is True, "otra empresa ve su estado vacío y cuadrado, sin cifras de GHA")
        avisos_b = alertas_de(tok_b)
        revisar(avisos_b["alertas"] == [] and avisos_b["resumen"]["total"] == 0, "otra empresa no ve alertas ajenas")
        export_b = json_ok(get_json("/api/v1/contabilidad/exportacion", tok_b, {"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"}))
        revisar(export_b["filas"] == [] and export_b["totales"]["filas"] == 0, "la exportación de otra empresa sale vacía")
        revisar(put_json(f"/api/v1/contabilidad/cuentas/{cuentas['601-001']['id']}", tok_b, {"nombre": "Hackeo"}).status_code == 404, "otra empresa no edita cuentas de GHA")
        revisar(put_json(f"/api/v1/contabilidad/reglas/{r1['id']}", tok_b, {"prioridad": 999}).status_code == 404, "otra empresa no edita reglas de GHA")
        revisar(del_json(f"/api/v1/contabilidad/reglas/{r1['id']}", tok_b).status_code == 404, "otra empresa no borra reglas de GHA")
        revisar(del_json("/api/v1/contabilidad/clasificaciones", tok_b, {"factura_uuid": UUID_13, "item_clave": "cabecera"}).status_code == 404, "otra empresa no borra clasificaciones manuales de GHA")
        revisar(not json_ok(get_json("/api/v1/contabilidad/parametros", tok_ndi))["parametros"]["actualizado_en"] and json_ok(get_json("/api/v1/contabilidad/parametros", tok_ndi))["parametros"]["origen"] == "defecto", "NDI conserva sus parámetros por defecto, sin los cambios de GHA")
        revisar(json_ok(get_json("/api/v1/contabilidad/reglas", tok_ndi))["reglas"][0]["ambito"] == "emitida" and all(r["ambito"] == "emitida" for r in json_ok(get_json("/api/v1/contabilidad/reglas", tok_ndi))["reglas"]), "NDI solo ve sus reglas de emisión")
        eventos = [e["evento"] for e in json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 500}))["eventos"]]
        esperados = {
            "contabilidad_cuenta_creada", "contabilidad_cuenta_editada", "contabilidad_catalogo_inicial",
            "contabilidad_regla_creada", "contabilidad_regla_editada", "contabilidad_parametros_guardados",
            "contabilidad_vigilancia_agregada", "contabilidad_vigilancia_eliminada", "contabilidad_periodo_preparado",
            "contabilidad_pregunta_respondida", "contabilidad_clasificacion_manual", "contabilidad_clasificacion_eliminada",
        }
        revisar(esperados.issubset(set(eventos)), "la bitácora de GHA registra los 12 tipos de evento contables")
        eventos_ndi = [e["evento"] for e in json_ok(get_json("/api/v1/bitacora", tok_ndi, {"limite": 500}))["eventos"]]
        revisar("contabilidad_regla_eliminada" in eventos_ndi and "contabilidad_cuenta_creada" not in eventos_ndi, "la bitácora de NDI registra el borrado de su regla y no mezcla eventos de GHA")

        print("Cierre de mes: foto inmutable, versiones, 409, permisos y protección en base")
        import psycopg as _psycopg
        from psycopg.rows import dict_row as _dict_row

        def _paquete_cont(tenant):
            with _psycopg.connect(dsn, row_factory=_dict_row) as con_p:
                con_p.execute("SET ROLE rol_app")
                con_p.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant),))
                paquete = __import__("puente").paquete_contabilidad(con_p, tenant, 2026, 11)
                con_p.commit()
                return paquete

        est_abierto = estado(tok_admin)
        revisar(
            est_abierto["cerrado"] is False and est_abierto["version"] is None
            and est_abierto["estado_cierre"] == "borrador" and est_abierto["borrador"] is True
            and est_abierto["numero_diferencias"] == 0,
            "un mes abierto recalcula como antes y se identifica como borrador",
        )
        resp_pol_abierto = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "csv"},
            headers=cab(tok_admin),
        )
        filas_pol_antes = resp_pol_abierto.content
        polizas_abierto_json = json_ok(get_json(
            "/api/v1/contabilidad/exportacion", tok_admin,
            {"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"},
        ))
        revisar(
            resp_pol_abierto.status_code == 200 and polizas_abierto_json["completo"] is True
            and polizas_abierto_json["polizas"]["completa"] is True
            and polizas_abierto_json["polizas"]["exportable"] is True
            and len(polizas_abierto_json["filas"]) == 10,
            "un borrador completo exporta 200 en CSV y JSON y marca las pólizas como completas y exportables",
        )
        paquete_antes = _paquete_cont(rec_id)
        revisar(
            put_json("/api/v1/contabilidad/clasificaciones", tok_auditor, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"]}).status_code == 403,
            "sin cambio: un auditor no clasifica manualmente",
        )
        # La consulta del Libro exige conexión viva: en esta suite de un solo
        # servicio no hay Auditoría remota, así que cerrar sin IVA exige confirmación.
        mal_sin_iva = post_json("/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal, {})
        revisar(mal_sin_iva.status_code == 409 and "IVA" in mal_sin_iva.text, "cerrar sin Libro de IVA sin confirmación responde 409 con el motivo")
        revisar(
            post_json("/api/v1/contabilidad/periodos/2026/11/cerrar", tok_auditor, {}).status_code == 403
            and post_json("/api/v1/contabilidad/periodos/2026/11/cerrar", tok_captura, {}).status_code == 403,
            "auditor y capturista reciben 403 al cerrar",
        )
        sin_segunda = post_json(
            "/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal,
            {"sin_iva": True, "motivo_sin_iva": "Prueba sin segunda revisión"},
        )
        detalles_sin_seg = {}
        try:
            detalles_sin_seg = sin_segunda.json()
        except ValueError:
            detalles_sin_seg = {}
        revisar(
            sin_segunda.status_code == 409
            and detalles_sin_seg.get("codigo") == "segunda_revision_faltante"
            and bool(detalles_sin_seg.get("faltantes"))
            and all("uuid_cfdi" in f and "motivo" in f for f in detalles_sin_seg.get("faltantes", []))
            and "_" not in str(detalles_sin_seg.get("detail", ""))
            and "_" not in str(detalles_sin_seg.get("motivo", "")),
            "el servidor rechaza cerrar el mes si falta la segunda revisión e indica cuáles y por qué, sin claves internas en el texto",
        )
        revisar(
            marcar_segunda_revision_prueba(rec_id, 2026, 11) >= 11,
            "se preparan las segundas revisiones simuladas de Auditoría para el mes completo",
        )

        import cierre_mes as _cierre_mes
        _evento_original = _cierre_mes._evento

        def _evento_falla(*_args, **_kwargs):
            raise RuntimeError("falla simulada a mitad del cierre")

        _cierre_mes._evento = _evento_falla
        try:
            fallo_mitad = post_json(
                "/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal,
                {"sin_iva": True, "motivo_sin_iva": "Prueba A8 de error interno"},
            )
        finally:
            _cierre_mes._evento = _evento_original
        contenido_fallo = {}
        try:
            contenido_fallo = fallo_mitad.json()
        except ValueError:
            contenido_fallo = {}
        with _psycopg.connect(dsn) as con_sin_resto:
            restos_cierre = con_sin_resto.execute(
                "SELECT count(*) FROM cierres_contables WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11",
                (rec_id,),
            ).fetchone()[0]
        revisar(
            fallo_mitad.status_code == 500 and isinstance(contenido_fallo, dict)
            and bool(contenido_fallo.get("detail")) and contenido_fallo.get("codigo") == "error_cierre_interno"
            and restos_cierre == 0 and estado(tok_admin)["cerrado"] is False,
            "A8: un error interno a mitad del cierre devuelve un mensaje controlado y no deja foto ni estado cerrado",
        )
        cierre_v1 = json_ok(post_json(
            "/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal,
            {"sin_iva": True, "motivo_sin_iva": "Prueba de cierre sin Auditoría remota"},
        ))
        revisar(
            cierre_v1["cerrado"] is True and cierre_v1["version"] == 1 and len(cierre_v1["hash"]) == 64
            and cierre_v1["usuario"] == "fiscal@gha.mx" and bool(cierre_v1["fecha"])
            and cierre_v1["iva_incluido"] is False
            and cierre_v1["foto"]["iva"]["etiqueta"] == "IVA no incluido"
            and cierre_v1["foto"]["libro_iva"] is None,
            "cerrar sin IVA confirmado guarda versión 1, hash, usuario, fecha y la foto dice IVA no incluido sin ceros ni copia vieja",
        )
        est_cerrado = estado(tok_admin)
        revisar(
            est_cerrado["cerrado"] is True and est_cerrado["version"] == 1
            and est_cerrado["usuario"] == "fiscal@gha.mx" and bool(est_cerrado["fecha"])
            and est_cerrado["resultado"] == est_abierto["resultado"]
            and est_cerrado["numero_diferencias"] == 0
            and est_cerrado["libro_iva_incluido"] is False
            and est_cerrado["estado_cierre"] == "cerrado",
            "el mes cerrado muestra la misma forma de respuesta más los campos de cierre sin diferencias iniciales",
        )
        revisar(
            cliente.get("/api/v1/contabilidad/iva/libro", params={"anio": 2026, "mes": 11}, headers=cab(tok_admin)).status_code == 409,
            "un cierre sin IVA no devuelve ceros ni una copia vieja como Libro actual",
        )
        detalle_v1 = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11", tok_admin))
        revisar(
            detalle_v1["version"] == 1 and detalle_v1["hash"] == cierre_v1["hash"]
            and detalle_v1["hash_verificado"] is True and "foto" in detalle_v1,
            "la foto guardada se puede consultar y su hash canónico se verifica",
        )
        revisar(
            post_json("/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal, {"sin_iva": True, "motivo_sin_iva": "otra vez"}).status_code == 409,
            "un segundo cierre del mismo mes sin reabrir responde 409 y no crea otra versión",
        )
        revisar(
            post_json("/api/v1/contabilidad/periodos/2026/11/preparar", tok_fiscal).status_code == 409
            and put_json("/api/v1/contabilidad/clasificaciones", tok_fiscal, {"factura_uuid": UUID_16, "item_clave": item_16, "cuenta_id": cuentas["609-001"]["id"]}).status_code == 409
            and del_json("/api/v1/contabilidad/clasificaciones", tok_fiscal, {"factura_uuid": UUID_16, "item_clave": item_16}).status_code == 409,
            "preparar, clasificar y quitar clasificación en un mes cerrado responden 409 pidiendo reabrir",
        )
        preguntas_cerradas = json_ok(get_json("/api/v1/contabilidad/preguntas", tok_admin, {"estado": "respondida", "anio": 2026, "mes": 11}))["preguntas"]
        if preguntas_cerradas:
            q_cerrada = preguntas_cerradas[0]
            revisar(
                post_json(f"/api/v1/contabilidad/preguntas/{q_cerrada['id']}/responder", tok_fiscal, {"cuenta_id": cuentas["609-001"]["id"]}).status_code == 409,
                "responder una pregunta de un mes cerrado responde 409 pidiendo reabrir",
            )
        # Cambiar una regla en un mes cerrado se acepta, pero no mueve la foto.
        regla_editada = json_ok(put_json(f"/api/v1/contabilidad/reglas/{r1['id']}", tok_admin, {"cuenta_id": cuentas["609-001"]["id"], "prioridad": 1000}))["regla"]
        revisar(regla_editada["cuenta_codigo"] == "609-001" and regla_editada["prioridad"] == 1000, "editar la regla de software después del cierre se acepta")
        est_tras_regla = estado(tok_admin)
        revisar(
            est_tras_regla["resultado"] == est_cerrado["resultado"]
            and est_tras_regla["ingresos"]["total"] == est_cerrado["ingresos"]["total"]
            and est_tras_regla["gastos"]["total"] == est_cerrado["gastos"]["total"],
            "editar una regla después del cierre se acepta y no mueve las cifras de la foto",
        )
        resp_pol_cerrado = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "csv"},
            headers=cab(tok_admin),
        )
        filas_pol_cerrado = resp_pol_cerrado.content
        polizas_cerrado_json = json_ok(get_json(
            "/api/v1/contabilidad/exportacion", tok_admin,
            {"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"},
        ))
        revisar(
            resp_pol_cerrado.status_code == 200 and filas_pol_cerrado == filas_pol_antes
            and polizas_cerrado_json["cerrado"] is True and polizas_cerrado_json["version"] == 1
            and polizas_cerrado_json["hash"] == cierre_v1["hash"]
            and polizas_cerrado_json["hash_verificado"] is True
            and polizas_cerrado_json["filas"] == polizas_abierto_json["filas"],
            "la exportación CSV y JSON de un mes cerrado sale de la foto con el mismo hash verificado y no recalcula aunque cambie la regla",
        )
        paquete_cerrado = _paquete_cont(rec_id)
        revisar(
            paquete_cerrado["cerrado"] is True and paquete_cerrado["version"] == 1
            and paquete_cerrado["facturas"] == paquete_antes["facturas"]
            and paquete_cerrado["resumen"] == paquete_antes["resumen"],
            "el paquete del puente de un mes cerrado sale de la foto con los campos de cierre",
        )
        difs = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/diferencias", tok_admin))
        revisar(
            difs["numero_diferencias"] >= 1 and any(
                d.get("antes") and d.get("ahora") and d.get("importe") for d in difs["diferencias"]
            ) and any(d.get("factura_uuid") == UUID_06 for d in difs["diferencias"]),
            "cambiar la clasificación de una factura después del cierre se lista como diferencia por factura y renglón con antes, ahora e importe",
        )
        est_tras_regla2 = estado(tok_admin)
        revisar(
            est_tras_regla2["resultado"] == est_cerrado["resultado"]
            and est_tras_regla2["numero_diferencias"] == difs["numero_diferencias"],
            "el estado del mes cerrado sigue con las cifras de la foto y reporta el número de diferencias",
        )
        # B1: refrescar el catálogo antes de A7; 501-100 se creó después de leer
        # cuentas y sorted(codigos_foto) lo toma primero, así que sin refrescar
        # el diccionario falla con KeyError.
        cuentas = {
            c["codigo"]: c
            for c in json_ok(get_json("/api/v1/contabilidad/cuentas", tok_auditor))["cuentas"]
        }
        # A7: renombrar una cuenta usada en la foto no lista un cambio de cuenta con antes y ahora iguales.
        est_foto = detalle_v1["foto"]["estado_resultados"]
        codigos_foto = {
            c["codigo"]: c
            for seccion in ("ingresos", "costos", "gastos")
            for c in est_foto[seccion]["cuentas"]
        }
        codigos_vivo = {
            c["codigo"]: c
            for seccion in ("ingresos", "costos", "gastos")
            for c in est_tras_regla2[seccion]["cuentas"]
        }
        codigo_comun = next(
            codigo for codigo in sorted(codigos_foto)
            if codigo in codigos_vivo and codigos_foto[codigo]["nombre"] == codigos_vivo[codigo]["nombre"]
        )
        nombre_original = codigos_vivo[codigo_comun]["nombre"]
        nombre_nuevo = f"{nombre_original} renombrada"
        renombrada = json_ok(put_json(
            f"/api/v1/contabilidad/cuentas/{cuentas[codigo_comun]['id']}", tok_admin, {"nombre": nombre_nuevo}
        ))
        difs_renombre = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/diferencias", tok_admin))
        revisar(
            renombrada["cuenta"]["nombre"] == nombre_nuevo
            and any(
                d.get("tipo") == "cambio_nombre_cuenta"
                and d.get("antes") == codigo_comun and d.get("ahora") == codigo_comun
                and d.get("cuenta_nombre_antes") == nombre_original
                and d.get("cuenta_nombre_ahora") == nombre_nuevo
                for d in difs_renombre["diferencias"]
            ),
            "A7: renombrar una cuenta después del cierre dice que cambió el nombre, con el antes y el ahora distintos",
        )
        put_json(
            f"/api/v1/contabilidad/cuentas/{cuentas[codigo_comun]['id']}", tok_admin, {"nombre": nombre_original}
        )
        # Otra empresa no ve ni consulta el cierre ajeno.
        revisar(
            get_json("/api/v1/contabilidad/cierres/2026/11", tok_b).status_code == 404
            and post_json("/api/v1/contabilidad/periodos/2026/11/reabrir", tok_b, {"motivo": "ajeno"}).status_code == 409,
            "otra empresa no ve ni reabre el cierre de la empresa original",
        )
        # RLS y protección de la foto directamente en la base como rol_app.
        with _psycopg.connect(dsn) as con_protec:
            tenant_b = con_protec.execute("SELECT id FROM tenants WHERE rfc = %s", (RFC_B,)).fetchone()[0]
            con_protec.execute("SET ROLE rol_app")
            con_protec.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_b),))
            visibles_b = con_protec.execute("SELECT count(*) FROM cierres_contables").fetchone()[0]
            con_protec.rollback()
        revisar(visibles_b == 0, "otra empresa no ve las fotos de cierre ajenas por RLS")
        with _psycopg.connect(dsn) as con_protec:
            def _rol_app_protec() -> None:
                con_protec.execute("SET ROLE rol_app")
                con_protec.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))

            falla_update = falla_delete = False
            _rol_app_protec()
            try:
                con_protec.execute("UPDATE cierres_contables SET hash = %s WHERE periodo_anio = 2026 AND periodo_mes = 11", ("0" * 64,))
                con_protec.commit()
            except Exception:
                con_protec.rollback()
                falla_update = True
            _rol_app_protec()
            try:
                con_protec.execute("DELETE FROM cierres_contables WHERE periodo_anio = 2026 AND periodo_mes = 11")
                con_protec.commit()
            except Exception:
                con_protec.rollback()
                falla_delete = True
        revisar(falla_update and falla_delete, "rol_app no puede editar ni borrar la foto de cierre en la base")
        # A5: la base solo acepta versiones consecutivas y cambios de estado con su evento en la misma transacción.
        with _psycopg.connect(dsn) as con_a5:
            con_a5.execute("SET ROLE rol_app")
            con_a5.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
            version_salta_rechazada = False
            try:
                con_a5.execute(
                    """
                    INSERT INTO cierres_contables
                        (tenant_id, periodo_anio, periodo_mes, version, foto, hash, iva_incluido, usuario_email)
                    VALUES (%s, 2026, 11, 99, '{}'::jsonb, %s, true, 'intruso@gha.mx')
                    """,
                    (str(rec_id), "a" * 64),
                )
                con_a5.commit()
            except Exception:
                con_a5.rollback()
                version_salta_rechazada = True
        revisar(version_salta_rechazada, "A5: la base rechaza una versión de cierre no consecutiva aunque la inserte rol_app")
        with _psycopg.connect(dsn) as con_a5:
            con_a5.execute("SET ROLE rol_app")
            con_a5.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
            reabrir_sin_evento_rechazado = False
            try:
                con_a5.execute(
                    """
                    UPDATE cierres_contables_estado
                       SET estado = 'abierto', version_actual = NULL
                     WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11
                    """,
                    (str(rec_id),),
                )
                con_a5.commit()
            except Exception:
                con_a5.rollback()
                reabrir_sin_evento_rechazado = True
        cierre_aun_vigente = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11", tok_admin))
        revisar(
            reabrir_sin_evento_rechazado and cierre_aun_vigente["version"] == 1 and cierre_aun_vigente["vigente"] is True,
            "A5: la base rechaza reabrir un cierre sin su evento en la misma transacción y la foto sigue vigente",
        )
        # A5 API: una foto con hash alterado no se sirve ni se exporta y da error controlado.
        with _psycopg.connect(dsn) as con_tamper:
            con_tamper.execute(
                "UPDATE cierres_contables SET hash = %s WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11 AND version = 1",
                ("0" * 64, rec_id),
            )
            con_tamper.commit()
        try:
            r_det = get_json("/api/v1/contabilidad/cierres/2026/11", tok_admin)
            r_est = get_json("/api/v1/contabilidad/estado-resultados", tok_admin, {"anio": 2026, "mes": 11})
            r_exp = cliente.get(
                "/api/v1/contabilidad/exportacion",
                params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"},
                headers=cab(tok_admin),
            )
            r_iva = get_json("/api/v1/contabilidad/iva/libro", tok_admin, {"anio": 2026, "mes": 11})
            r_ale = get_json("/api/v1/contabilidad/alertas", tok_admin, {"anio": 2026, "mes": 11})
            try:
                contenido_det = r_det.json()
            except ValueError:
                contenido_det = {}
        finally:
            with _psycopg.connect(dsn) as con_tamper:
                con_tamper.execute(
                    "UPDATE cierres_contables SET hash = %s WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11 AND version = 1",
                    (cierre_v1["hash"], rec_id),
                )
                con_tamper.commit()
        revisar(
            all(r.status_code == 409 for r in (r_det, r_est, r_exp, r_iva, r_ale))
            and isinstance(contenido_det, dict) and "foto" not in contenido_det
            and bool(contenido_det.get("detail")) and "Traceback" not in str(contenido_det.get("detail")),
            "A5: la API no sirve ni exporta una foto con hash inválido: responde 409 con mensaje controlado",
        )
        # Reabrir exige motivo y permiso; volver a cerrar crea versión 2 conservando la 1.
        revisar(
            post_json("/api/v1/contabilidad/periodos/2026/11/reabrir", tok_auditor, {"motivo": "sin permiso"}).status_code == 403
            and post_json("/api/v1/contabilidad/periodos/2026/11/reabrir", tok_captura, {"motivo": "sin permiso"}).status_code == 403
            and post_json("/api/v1/contabilidad/periodos/2026/11/reabrir", tok_fiscal, {}).status_code in (400, 422),
            "reabrir exige rol autorizado y motivo; capturista y auditor reciben 403",
        )
        reabierto = json_ok(post_json("/api/v1/contabilidad/periodos/2026/11/reabrir", tok_fiscal, {"motivo": "Reclasificar servicios profesionales"}))
        revisar(
            reabierto["reabierto"] is True and reabierto["version_reabierta"] == 1
            and estado(tok_admin)["borrador"] is True and estado(tok_admin)["cerrado"] is False,
            "reabrir con motivo deja el mes como borrador sin borrar la versión 1",
        )
        reabierto_export = cliente.get(
            "/api/v1/contabilidad/exportacion",
            params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "json"},
            headers=cab(tok_admin),
        )
        revisar(
            reabierto_export.status_code == 200 and reabierto_export.json()["cerrado"] is False
            and reabierto_export.json()["completo"] is True
            and reabierto_export.json()["polizas"]["completa"] is True
            and reabierto_export.json()["polizas"]["exportable"] is True,
            "un mes reabierto sin pendientes vuelve a exportar 200 como borrador completo",
        )
        # Reabierto con un pendiente nuevo: la guarda 409 de Filtros vuelve a aplicar.
        uuid_pendiente_temporal = "00000000-0000-4000-8000-00000000dead"
        with _psycopg.connect(dsn) as con_pend:
            factura_tmp_id = con_pend.execute(
                """
                INSERT INTO facturas
                    (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, fecha,
                     moneda, metodo_pago, forma_pago, subtotal, total, iva_trasladado)
                VALUES (%s, %s, 'I', 'ZZZ990101AB1', 'Proveedor temporal', 'GHA180912Q34', '2026-11-25',
                        'MXN', 'PUE', '03', 1000.00, 1160.00, 160.00)
                RETURNING id
                """,
                (str(rec_id), uuid_pendiente_temporal),
            ).fetchone()[0]
            con_pend.execute(
                """
                INSERT INTO conceptos
                    (tenant_id, factura_id, clave_prod_serv, descripcion, cantidad, valor_unitario, importe)
                VALUES (%s, %s, '00000000', 'Concepto temporal sin regla alguna', 1, 1000.00, 1000.00)
                """,
                (str(rec_id), factura_tmp_id),
            )
            con_pend.commit()
        try:
            reabierto_409 = [
                cliente.get(
                    "/api/v1/contabilidad/exportacion",
                    params={"anio": 2026, "mes": 11, "tipo": tipo_export, "formato": formato},
                    headers=cab(tok_admin),
                )
                for tipo_export in ("polizas", "balanza")
                for formato in ("json", "csv")
            ]
        finally:
            with _psycopg.connect(dsn) as con_pend:
                con_pend.execute(
                    "DELETE FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (str(rec_id), uuid_pendiente_temporal),
                )
                con_pend.commit()
        revisar(
            all(r.status_code == 409 for r in reabierto_409)
            and cliente.get(
                "/api/v1/contabilidad/exportacion",
                params={"anio": 2026, "mes": 11, "tipo": "polizas", "formato": "csv"},
                headers=cab(tok_admin),
            ).status_code == 200,
            "un mes reabierto con pendientes responde 409 en pólizas y balanza (csv/json) y vuelve a 200 al resolverlos",
        )
        revisar(
            post_json("/api/v1/contabilidad/periodos/2026/11/cerrar", tok_fiscal, {}).status_code == 409,
            "reabierto sin Auditoría, cerrar sin confirmar IVA vuelve a responder 409",
        )
        cierre_v2 = json_ok(post_json(
            "/api/v1/contabilidad/periodos/2026/11/cerrar", tok_admin,
            {"sin_iva": True, "motivo_sin_iva": "Prueba de versión 2 sin Auditoría remota"},
        ))
        revisar(
            cierre_v2["version"] == 2 and cierre_v2["hash"] != cierre_v1["hash"]
            and cierre_v2["usuario"] == "admin@gha.mx",
            "volver a cerrar crea la versión 2 con su propio hash y usuario",
        )
        v1_guardada = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/versiones/1", tok_admin))
        v2_actual = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/versiones/2", tok_admin))
        historial = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/versiones", tok_admin))
        revisar(
            v1_guardada["version"] == 1 and v1_guardada["hash"] == cierre_v1["hash"]
            and v1_guardada["hash_verificado"] is True and v1_guardada["vigente"] is False
            and v2_actual["version"] == 2 and v2_actual["vigente"] is True,
            "la versión 1 se conserva consultable con su hash y la 2 queda vigente",
        )
        revisar(
            len(historial["versiones"]) == 2
            and [e["evento"] for e in historial["eventos"]] == ["cerrado", "reabierto", "cerrado"],
            "el historial y los eventos del cierre conservan las dos versiones y la reapertura",
        )
        eventos_final = [e["evento"] for e in json_ok(get_json("/api/v1/bitacora", tok_admin, {"limite": 500}))["eventos"]]
        revisar(
            "contabilidad_periodo_cerrado" in eventos_final and "contabilidad_periodo_reabierto" in eventos_final,
            "cerrar y reabrir quedan registrados en la bitácora",
        )
        put_json(f"/api/v1/contabilidad/reglas/{r1['id']}", tok_admin, {"cuenta_id": cuentas["601-001"]["id"], "prioridad": 100})

        print("B2: comparación de importes y canceladas contra el Libro")
        import copy as _copy
        import cierre_mes as _cierre_b2
        import iva as _iva_b2

        with _psycopg.connect(dsn, row_factory=_dict_row) as con_b2:
            con_b2.execute("SET ROLE rol_app")
            con_b2.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
            libro_b2 = _iva_b2.libro_iva(con_b2, rec_id, 2026, 11)
            sin_discrepancia_b2 = True
            try:
                _cierre_b2._comparar_facturas_libro(con_b2, rec_id, 2026, 11, libro_b2)
            except _cierre_b2.ConflictoCierre:
                sin_discrepancia_b2 = False
            con_b2.execute(
                "UPDATE facturas SET subtotal = subtotal + 1.00, iva_trasladado = iva_trasladado + 0.16 "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(rec_id), UUID_01),
            )
            error_importe_b2 = None
            try:
                _cierre_b2._comparar_facturas_libro(con_b2, rec_id, 2026, 11, libro_b2)
            except _cierre_b2.ConflictoCierre as error_b2:
                error_importe_b2 = error_b2
            con_b2.rollback()
        revisar(
            sin_discrepancia_b2 and error_importe_b2 is not None
            and error_importe_b2.codigo == "libro_desactualizado"
            and UUID_01 in error_importe_b2.detalles.get("importes_distintos", []),
            "B2a: en PostgreSQL, las facturas actuales cuadran con su Libro y cambiar subtotal/IVA de una factura da 409 libro_desactualizado con su UUID",
        )
        with _psycopg.connect(dsn, row_factory=_dict_row) as con_b2:
            con_b2.execute("SET ROLE rol_app")
            con_b2.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
            libro_cancelado_b2 = _copy.deepcopy(_iva_b2.libro_iva(con_b2, rec_id, 2026, 11))
            for bloque_b2 in ("causado", "acreditable", "no_acreditable"):
                libro_cancelado_b2[bloque_b2]["filas"] = [
                    fila for fila in libro_cancelado_b2[bloque_b2]["filas"]
                    if fila.get("factura_uuid") != UUID_01
                ]
            for lista_b2 in ("pendiente_causar", "pendiente_pue", "pendiente_ppd"):
                if isinstance(libro_cancelado_b2.get(lista_b2), list):
                    libro_cancelado_b2[lista_b2] = [
                        item for item in libro_cancelado_b2[lista_b2]
                        if not (isinstance(item, dict) and item.get("factura_uuid") == UUID_01)
                    ]
            if isinstance(libro_cancelado_b2.get("notas_ppd_aplicadas"), list):
                libro_cancelado_b2["notas_ppd_aplicadas"] = [
                    item for item in libro_cancelado_b2["notas_ppd_aplicadas"]
                    if not (isinstance(item, dict) and (
                        item.get("factura_uuid") == UUID_01 or item.get("uuid_relacionado") == UUID_01))
                ]
            libro_cancelado_b2.setdefault("excluidas", []).append({
                "factura_uuid": UUID_01,
                "fecha": "2026-11-20",
                "tipo": "I",
                "moneda": "MXN",
                "motivo": "factura cancelada ante el SAT",
            })
            error_cancelada_b2 = None
            try:
                _cierre_b2._comparar_facturas_libro(con_b2, rec_id, 2026, 11, libro_cancelado_b2)
            except _cierre_b2.ConflictoCierre as error_b2:
                error_cancelada_b2 = error_b2
            con_b2.rollback()
        revisar(
            error_cancelada_b2 is not None and error_cancelada_b2.codigo == "libro_desactualizado"
            and UUID_01 in error_cancelada_b2.detalles.get("faltan_en_libro", []),
            "B2b: en PostgreSQL, una factura cancelada en el Libro (excluidas) y vigente en Contabilidad da 409 libro_desactualizado con su UUID",
        )

        print("B3: carrera de cierre y reapertura sin respuestas 500")
        import threading
        import time as _tiempo
        import cierre_mes as _cierre_b3

        def _forzar_carrera(ruta_b3: str, cuerpo_b3: dict, etiqueta_b3: str) -> dict:
            salida_b3: dict = {}
            listo_b3 = threading.Event()

            def _correr() -> None:
                try:
                    respuesta = TestClient(aplicacion).post(
                        ruta_b3, json=cuerpo_b3,
                        headers={"Authorization": f"Bearer {tok_fiscal}"},
                    )
                    try:
                        datos = respuesta.json()
                    except ValueError:
                        datos = {}
                    salida_b3.update(status=respuesta.status_code, datos=datos, texto=respuesta.text)
                except Exception as error:  # noqa: BLE001
                    salida_b3.update(status=0, datos={}, texto=repr(error))
                finally:
                    listo_b3.set()

            with _psycopg.connect(dsn, row_factory=_dict_row) as con_bloqueo:
                con_bloqueo.execute("SET ROLE rol_app")
                con_bloqueo.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
                fila_estado = con_bloqueo.execute(
                    """
                    SELECT estado, version_actual, version_ultima
                      FROM cierres_contables_estado
                     WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11
                     FOR UPDATE
                    """,
                    (str(rec_id),),
                ).fetchone()
                version_b3 = int(fila_estado["version_actual"])
                hilo = threading.Thread(target=_correr, daemon=True)
                hilo.start()
                esperando = False
                limite = _tiempo.time() + 6.0
                while _tiempo.time() < limite and not esperando:
                    with _psycopg.connect(dsn, autocommit=True) as con_mon:
                        fila_mon = con_mon.execute(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                            "AND query ILIKE %s",
                            ("%cierres_contables_estado%",),
                        ).fetchone()
                    esperando = bool(fila_mon and fila_mon[0])
                    if not esperando:
                        _tiempo.sleep(0.05)
                # El trigger diferido exige un evento de la misma transacción al tocar el estado.
                evento_id = con_bloqueo.execute(
                    """
                    INSERT INTO cierres_contables_eventos
                        (tenant_id, periodo_anio, periodo_mes, version, evento, usuario_email, motivo)
                    VALUES (%s, 2026, 11, %s, 'cerrado', 'prueba.b3@gha.mx', %s)
                    RETURNING id
                    """,
                    (str(rec_id), version_b3, etiqueta_b3),
                ).fetchone()["id"]
                con_bloqueo.execute(
                    """
                    UPDATE cierres_contables_estado
                       SET actualizado_en = now()
                     WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11
                    """,
                    (str(rec_id),),
                )
                con_bloqueo.commit()
            listo_b3.wait(timeout=15)
            hilo.join(timeout=15)
            with _psycopg.connect(dsn) as con_lim:
                con_lim.execute("SELECT set_config('app.tenant_id', %s, true)", (str(rec_id),))
                con_lim.execute("DELETE FROM cierres_contables_eventos WHERE id = %s", (int(evento_id),))
                con_lim.commit()
            salida_b3["esperando"] = esperando
            return salida_b3

        carrera_reabrir = _forzar_carrera(
            "/api/v1/contabilidad/periodos/2026/11/reabrir",
            {"motivo": "Carrera B3 de reapertura"},
            "Carrera B3 reabrir",
        )
        revisar(
            carrera_reabrir.get("esperando") is True
            and carrera_reabrir.get("status") == 409
            and carrera_reabrir.get("datos", {}).get("codigo") == "cierre_concurrente",
            "B3: reabrir en carrera con una transacción concurrente responde 409 cierre_concurrente y nunca 500",
        )
        carrera_cerrar = _forzar_carrera(
            "/api/v1/contabilidad/periodos/2026/11/cerrar",
            {"sin_iva": True, "motivo_sin_iva": "Carrera B3 de cierre"},
            "Carrera B3 cerrar",
        )
        revisar(
            carrera_cerrar.get("esperando") is True
            and carrera_cerrar.get("status") == 409
            and carrera_cerrar.get("datos", {}).get("codigo") == "cierre_concurrente",
            "B3: cerrar en carrera con una transacción concurrente responde 409 cierre_concurrente y nunca 500",
        )
        cierre_b3_tras = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11", tok_admin))
        versiones_b3_tras = json_ok(get_json("/api/v1/contabilidad/cierres/2026/11/versiones", tok_admin))
        revisar(
            cierre_b3_tras["version"] == 2 and cierre_b3_tras["vigente"] is True
            and len(versiones_b3_tras["versiones"]) == 2,
            "B3: las carreras forzadas no crean versiones extra ni mueven la versión 2",
        )

        clave_b3 = _cierre_b3.clave_bloqueo_cierre(rec_id, 2026, 11)
        salida_candado: dict = {}
        listo_candado = threading.Event()

        def _reabrir_tras_candado() -> None:
            try:
                respuesta = TestClient(aplicacion).post(
                    "/api/v1/contabilidad/periodos/2026/11/reabrir",
                    json={"motivo": "Reapertura tras esperar el candado B3"},
                    headers={"Authorization": f"Bearer {tok_fiscal}"},
                )
                try:
                    datos = respuesta.json()
                except ValueError:
                    datos = {}
                salida_candado.update(status=respuesta.status_code, datos=datos)
            except Exception as error:  # noqa: BLE001
                salida_candado.update(status=0, texto=repr(error))
            finally:
                listo_candado.set()

        with _psycopg.connect(dsn, autocommit=True) as con_candado:
            con_candado.execute("SELECT pg_advisory_lock(%s)", (clave_b3,))
            hilo_candado = threading.Thread(target=_reabrir_tras_candado, daemon=True)
            hilo_candado.start()
            esperando_candado = False
            limite_candado = _tiempo.time() + 6.0
            while _tiempo.time() < limite_candado and not esperando_candado:
                with _psycopg.connect(dsn, autocommit=True) as con_mon:
                    fila_mon = con_mon.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                        "AND query ILIKE %s",
                        ("%pg_advisory_lock%",),
                    ).fetchone()
                esperando_candado = bool(fila_mon and fila_mon[0])
                if not esperando_candado:
                    _tiempo.sleep(0.05)
            con_candado.execute("SELECT pg_advisory_unlock(%s)", (clave_b3,))
        listo_candado.wait(timeout=15)
        hilo_candado.join(timeout=15)
        revisar(
            esperando_candado and salida_candado.get("status") == 200
            and salida_candado.get("datos", {}).get("reabierto") is True,
            "B3: reabrir espera el mismo candado por empresa y periodo que cerrar y luego completa 200",
        )

        print("Contexto de vehículo por factura y posibles duplicados (diciembre)")
        for indice, (uuid_dic, fecha_dic, importe_dic, folio_dic) in enumerate([
            (UUID_GAS_DIC_1, "2026-12-04T10:00:00", "1500.00", "101"),
            (UUID_GAS_DIC_2, "2026-12-05T10:00:00", "900.00", "102"),
            (UUID_GAS_DIC_3, "2026-12-06T10:00:00", "600.00", "103"),
        ], 1):
            subir(tok_admin, f"gasolina_dic_{indice}.xml", xml_factura(
                uuid=uuid_dic, fecha=fecha_dic, rfc_emisor="GAS990101AB1",
                nombre_emisor="GASOLINERA DEL NORTE SA DE CV",
                descripcion=f"Gasolina Magna {indice} unidad", importe=importe_dic,
                clave="15101500", folio=folio_dic,
            ))
        for indice, (uuid_dic, folio_dic) in enumerate([(UUID_DUP_DIC_1, "201"), (UUID_DUP_DIC_2, "202")], 1):
            subir(tok_admin, f"duplicado_dic_{indice}.xml", xml_factura(
                uuid=uuid_dic, fecha="2026-12-10T11:00:00", rfc_emisor="DUP990101AB1",
                nombre_emisor="PAPELERIA DUPLICADA SA DE CV",
                descripcion="Licencia duplicada de software", importe="1000.00",
                clave="81111500", folio=folio_dic,
            ))
        procesados_dic = worker.procesar_todos(tenant_id=rec_id, limite=100)
        revisar(
            len(procesados_dic) == 5 and all(p["estado"] == "terminado" for p in procesados_dic),
            "el worker procesa las 3 facturas de gasolina y las 2 posibles duplicadas de diciembre",
        )
        json_ok(post_json("/api/v1/contabilidad/periodos/2026/12/preparar", tok_fiscal))
        preg_dic = json_ok(get_json("/api/v1/contabilidad/preguntas", tok_admin, {
            "estado": "abierta", "anio": 2026, "mes": 12,
        }))["preguntas"]
        q_dup_dic = [p for p in preg_dic if p["tipo"] == "duplicado"]
        q_ctx_dic = [p for p in preg_dic if p["tipo"] == "contexto"]
        revisar(
            len(q_dup_dic) == 1 and q_dup_dic[0]["clave"].startswith("duplicado:")
            and q_dup_dic[0]["motivo"] == "posible_duplicado"
            and UUID_DUP_DIC_1 in q_dup_dic[0]["pregunta"] and UUID_DUP_DIC_2 in q_dup_dic[0]["pregunta"]
            and [o["valor"] for o in q_dup_dic[0]["opciones"]] == ["gasto_distinto", "duplicado"],
            "preparar diciembre crea una pregunta de posible duplicado con ambos UUID y opciones",
        )
        revisar(
            len(q_ctx_dic) == 1 and q_ctx_dic[0]["clave"] == "contexto:vehiculo:2026:12"
            and q_ctx_dic[0]["importe"] == "3000.00",
            "preparar diciembre conserva la pregunta mensual de contexto como resumen por 3,000.00",
        )
        reprep_dic = json_ok(post_json("/api/v1/contabilidad/periodos/2026/12/preparar", tok_fiscal))
        q_dup_repetida = [
            p for p in json_ok(get_json("/api/v1/contabilidad/preguntas", tok_admin, {
                "estado": "abierta", "anio": 2026, "mes": 12,
            }))["preguntas"] if p["tipo"] == "duplicado"
        ]
        revisar(
            len(q_dup_repetida) == 1 and q_dup_repetida[0]["id"] == q_dup_dic[0]["id"]
            and reprep_dic["preguntas_abiertas_duplicados"] == 1 and reprep_dic["pendientes"] == 0,
            "preparar de nuevo no duplica la pregunta de duplicado y esta no bloquea la clasificación",
        )
        ctx_dic = json_ok(get_json("/api/v1/contabilidad/contextos-gastos", tok_admin, {"anio": 2026, "mes": 12}))
        filas_ctx_dic = ctx_dic["contextos"]
        revisar(
            len(filas_ctx_dic) == 3 and all(r["contexto"] is None and r["completo"] is False for r in filas_ctx_dic)
            and sum(Decimal(r["importe"]) for r in filas_ctx_dic) == Decimal("3000.00"),
            "diciembre lista las 3 facturas de vehículo por 3,000.00 sin contexto todavía",
        )
        avisos_dic = alertas_de(tok_admin, 2026, 12)
        comb_dic = alertas_tipo(avisos_dic, "combustible_sin_contexto")
        dup_alertas_dic = alertas_tipo(avisos_dic, "posible_duplicado")
        revisar(
            len(comb_dic) == 1 and comb_dic[0]["importe"] == "3000.00"
            and comb_dic[0]["evidencia"]["facturas"] == 3,
            "la alerta de combustible de diciembre agrupa 3 facturas por 3,000.00",
        )
        revisar(
            len(dup_alertas_dic) == 1 and dup_alertas_dic[0]["gravedad"] == "REVISAR"
            and dup_alertas_dic[0]["importe"] == "1160.00"
            and sorted(f["factura_uuid"] for f in dup_alertas_dic[0]["evidencia"]["facturas"]) == [UUID_DUP_DIC_1, UUID_DUP_DIC_2],
            "la alerta de posible duplicado muestra 1,160.00 y los dos UUID sin excluir ninguna factura",
        )
        revisar(
            put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_1}", tok_captura, {
                "unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto",
            }).status_code == 403,
            "un capturista no registra contexto de vehículo por factura",
        )
        revisar(
            put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_1}", tok_b, {
                "unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto",
            }).status_code == 404,
            "otra empresa no registra contexto sobre una factura ajena",
        )
        revisar(
            put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_1}", tok_admin, {
                "unidad": "Unidad 04", "placas": "ABC-123-D",
            }).status_code == 400
            and put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_1}", tok_admin, {
                "unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto", "kilometraje": "-1",
            }).status_code == 400,
            "el contexto por factura exige unidad, placas y uso y rechaza kilometraje negativo",
        )
        ctx_dic_1 = json_ok(put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_1}", tok_fiscal, {
            "unidad": "Unidad 04", "placas": "abc-123-d", "uso": "Reparto de mercancías",
            "kilometraje": "1200.5", "responsable": "Juan Pérez",
        }))
        revisar(
            ctx_dic_1["contexto"]["unidad"] == "Unidad 04" and ctx_dic_1["contexto"]["placas"] == "ABC-123-D"
            and ctx_dic_1["contexto"]["kilometraje"] == "1200.5" and ctx_dic_1["contexto"]["completo"] is True,
            "el contexto de la factura 1 se guarda con placas en mayúsculas, kilometraje y responsable",
        )
        avisos_parcial = alertas_de(tok_admin, 2026, 12)
        comb_parcial = alertas_tipo(avisos_parcial, "combustible_sin_contexto")
        revisar(
            len(comb_parcial) == 1 and comb_parcial[0]["importe"] == "1500.00"
            and comb_parcial[0]["evidencia"]["facturas"] == 2,
            "con una factura contextualizada quedan pendientes las otras dos por 1,500.00",
        )
        json_ok(put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_2}", tok_fiscal, {
            "unidad": "Unidad 07", "placas": "XYZ-789-A", "uso": "Ventas",
        }))
        json_ok(put_json(f"/api/v1/contabilidad/contextos-gastos/{UUID_GAS_DIC_3}", tok_fiscal, {
            "unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto de mercancías",
        }))
        ctx_dic_final = json_ok(get_json("/api/v1/contabilidad/contextos-gastos", tok_admin, {"anio": 2026, "mes": 12}))["contextos"]
        importe_u04 = sum(Decimal(r["importe"]) for r in ctx_dic_final if r["contexto"]["unidad"] == "Unidad 04")
        importe_u07 = sum(Decimal(r["importe"]) for r in ctx_dic_final if r["contexto"]["unidad"] == "Unidad 07")
        revisar(
            importe_u04 == Decimal("2100.00") and importe_u07 == Decimal("900.00")
            and all(r["completo"] for r in ctx_dic_final),
            "las 3 facturas completas cuadran por unidad: 2,100.00 a Unidad 04 y 900.00 a Unidad 07",
        )
        revisar(
            json_ok(get_json("/api/v1/contabilidad/contextos-gastos", tok_b, {"anio": 2026, "mes": 12}))["contextos"] == []
            and all(
                r["factura_uuid"] not in {UUID_GAS_DIC_1, UUID_GAS_DIC_2, UUID_GAS_DIC_3}
                for r in json_ok(get_json("/api/v1/contabilidad/contextos-gastos", tok_admin, {"anio": 2026, "mes": 11}))["contextos"]
            ),
            "el contexto por factura está aislado por empresa y por mes: otra empresa no ve el de GHA y noviembre no lista el de diciembre",
        )
        with psycopg.connect(dsn) as con_dup_mes:
            dup_nov = con_dup_mes.execute(
                "SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 11 AND tipo = 'duplicado'",
                (str(rec_id),),
            ).fetchone()[0]
            dup_dic = con_dup_mes.execute(
                "SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s AND periodo_anio = 2026 AND periodo_mes = 12 AND tipo = 'duplicado'",
                (str(rec_id),),
            ).fetchone()[0]
        revisar(
            dup_nov == 0 and dup_dic == 1,
            "la pregunta de posible duplicado solo existe en diciembre, no se mezcla con noviembre",
        )
        avisos_dic_completo = alertas_de(tok_admin, 2026, 12)
        revisar(
            alertas_tipo(avisos_dic_completo, "combustible_sin_contexto") == [],
            "al registrar unidad, placas y uso por las 3 facturas se apaga la alerta de combustible",
        )
        revisar(
            post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_captura, {
                "decision": "gasto_distinto", "motivo": "Intento sin permiso",
            }).status_code == 403,
            "un capturista no responde la pregunta de posible duplicado",
        )
        revisar(
            post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_b, {
                "decision": "gasto_distinto", "motivo": "Empresa ajena",
            }).status_code == 404,
            "otra empresa no responde la pregunta de duplicado ajena",
        )
        revisar(
            post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_fiscal, {
                "decision": "gasto_distinto", "motivo": "",
            }).status_code == 400
            and post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_fiscal, {
                "decision": "otra",
            }).status_code == 400,
            "responder gasto distinto exige motivo y la decisión debe ser gasto_distinto o duplicado",
        )
        estado_dic_antes = estado(tok_admin, 2026, 12)
        resp_dup_dic = json_ok(post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_fiscal, {
            "decision": "gasto_distinto",
            "motivo": "Facturas de dos sucursales distintas, mismo importe por promoción",
        }))
        revisar(
            resp_dup_dic["pregunta"]["estado"] == "respondida"
            and resp_dup_dic["pregunta"]["respuesta"]["decision"] == "gasto_distinto"
            and resp_dup_dic["pregunta"]["respuesta"]["motivo"].startswith("Facturas de dos sucursales")
            and resp_dup_dic["regla"] is None,
            "el fiscalista responde gasto distinto con motivo y la pregunta queda respondida",
        )
        estado_dic_despues = estado(tok_admin, 2026, 12)
        revisar(
            estado_dic_antes["cuadre"] == estado_dic_despues["cuadre"]
            and estado_dic_antes["resultado"] == estado_dic_despues["resultado"]
            and estado_dic_antes["conteos"] == estado_dic_despues["conteos"],
            "responder el posible duplicado no excluye facturas ni mueve el estado de resultados",
        )
        revisar(
            alertas_tipo(alertas_de(tok_admin, 2026, 12), "posible_duplicado") == [],
            "responder gasto distinto con motivo apaga la alerta de posible duplicado",
        )
        revisar(
            post_json(f"/api/v1/contabilidad/preguntas/{q_dup_dic[0]['id']}/responder", tok_fiscal, {
                "decision": "duplicado",
            }).status_code == 409,
            "responder otra vez la pregunta de duplicado da 409",
        )
        print("Llave foránea compuesta de contextos_gastos")
        with psycopg.connect(dsn) as con_fk:
            factura_propia = con_fk.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s ORDER BY id LIMIT 1", (rec_id,)
            ).fetchone()[0]
            factura_ajena = con_fk.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s ORDER BY id LIMIT 1", (emi_id,)
            ).fetchone()[0]
        with psycopg.connect(dsn) as con_fk:
            con_fk.execute("SET ROLE rol_app")
            con_fk.execute("SELECT set_config('app.tenant_id', %s, true)", (rec_id,))
            propia_ok = True
            try:
                con_fk.execute(
                    """
                    INSERT INTO contextos_gastos
                        (tenant_id, factura_id, factura_uuid, item_clave, unidad, placas, uso)
                    VALUES (%s, %s, %s, 'prueba-fk', 'Unidad 04', 'ABC-123-D', 'Reparto')
                    """,
                    (rec_id, factura_propia, UUID_GAS_DIC_1),
                )
            except Exception:
                propia_ok = False
            con_fk.rollback()
        with psycopg.connect(dsn) as con_fk:
            con_fk.execute("SET ROLE rol_app")
            con_fk.execute("SELECT set_config('app.tenant_id', %s, true)", (rec_id,))
            ajena_rechazada = False
            try:
                con_fk.execute(
                    """
                    INSERT INTO contextos_gastos
                        (tenant_id, factura_id, factura_uuid, item_clave, unidad, placas, uso)
                    VALUES (%s, %s, %s, 'prueba-fk', 'Unidad 04', 'ABC-123-D', 'Reparto')
                    """,
                    (rec_id, factura_ajena, UUID_GAS_DIC_1),
                )
                con_fk.commit()
            except psycopg.errors.ForeignKeyViolation:
                con_fk.rollback()
                ajena_rechazada = True
            except Exception:
                con_fk.rollback()
                raise
        revisar(
            propia_ok and ajena_rechazada,
            "la FK compuesta (tenant_id, factura_id) de la 045 acepta la factura propia y rechaza apuntar a una factura de otra empresa",
        )
        # Aislamiento de sesiones entre empresas: cerrar una sesión de B no toca a GHA.
        tok_b_sesion = json_ok(post_json("/api/v1/sesiones", None, {"empresa": RFC_B, "email": "admin@bcont.mx", "password": PWD}), 201)["token"]
        revisar(
            json_ok(get_json("/api/v1/yo", tok_b_sesion)).get("empresa", {}).get("rfc") == RFC_B
            and cliente.delete("/api/v1/sesiones/actual", headers=cab(tok_b_sesion)).status_code == 200
            and cliente.get("/api/v1/yo", headers=cab(tok_b_sesion)).status_code == 401
            and cliente.get("/api/v1/yo", headers=cab(tok_admin)).status_code == 200,
            "cerrar la sesión de otra empresa solo invalida su token; la sesión de GHA sigue viva",
        )
        otra_empresa_cerrada = estado(tok_b)
        revisar(
            otra_empresa_cerrada["cuadre"]["base_facturas"] == "0.00"
            and cliente.get("/api/v1/contabilidad/cierres/2026/11", headers=cab(tok_b_sesion)).status_code == 401
            and cliente.get("/api/v1/contabilidad/cierres/2026/11", headers=cab(tok_b)).status_code == 404,
            "otra empresa no lee cifras, cierre ni exportación de GHA; su token revocado da 401 y su sesión activa no ve el cierre ajeno",
        )
    finally:
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    probar_unidad()
    print()
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de contabilidad, resultados y alertas pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
