"""Pruebas de ingesta de Excel, CSV y PDF.

Lo que se comprueba, en orden de importancia:

1. Que un documento sin timbre nunca se confunda con un CFDI válido.
2. Que los importes se lean bien en los formatos que usan los contadores:
   "$1,160.00", "1.160,00", "(120.00)", y sin inventar ceros donde no hay dato.
3. Que un PDF escaneado se rechace con un motivo claro en vez de adivinar.
4. Que si el mismo UUID llega en XML y en PDF, mande el XML y se note.

Corre con: python pruebas_documentos.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")

from cargador import cargar
from documentos import leer
from dominio import d
from motor_fiscal import calcular
from muestras import crear_pdf, crear_xlsx

AQUI = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(AQUI, "fixtures_cfdi")
TENANT = "GHA180912Q34"
UUID1 = "11111111-1111-1111-1111-111111111111"
UUID2 = "22222222-2222-2222-2222-222222222222"
EMISOR = "NDI150203K21"

LINEAS_PDF = [
    "NUBE DIGITAL SA DE CV",
    "Emisor: NUBE DIGITAL SA DE CV",
    f"RFC: {EMISOR}",
    "FACTURA A-1002",
    "Fecha de emisión: 20/11/2026",
    f"UUID: {UUID2}",
    "Receptor: GRUPO HALCON SA DE CV",
    f"RFC: {TENANT}",
    "Subtotal: $1,000.00",
    "IVA 16%: $150.00",
    "Total: $1,150.00",
    "Método de pago: PUE",
    "Forma de pago: 03",
]

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def codigos(resultado) -> list[str]:
    return [h.codigo for h in resultado.hallazgos]


def fixture(nombre: str) -> bytes:
    with open(os.path.join(FIXTURES, nombre), "rb") as archivo:
        return archivo.read()


def test_excel() -> None:
    print("Excel con encabezados del mundo real")
    filas = [
        ["RELACIÓN DE FACTURAS POR PAGAR"],
        [],
        ["Folio", "UUID", "RFC Emisor", "Proveedor", "Fecha de emisión", "Subtotal", "IVA", "Total"],
        ["A-1", UUID1, EMISOR, "NUBE DIGITAL SA DE CV", "20/11/2026", "$1,000.00", "$160.00", "$1,160.00"],
        ["A-2", "no-es-un-uuid", EMISOR, "NUBE DIGITAL SA DE CV", "21/11/2026", "1.000,00", "160,00", "1.160,00"],
        ["A-3", "", EMISOR, "NUBE DIGITAL SA DE CV", "22/11/2026", "500", "80", "580"],
        ["Total", "", "", "", "", "2500", "400", "2900"],
    ]
    with tempfile.TemporaryDirectory() as carpeta:
        ruta = crear_xlsx(os.path.join(carpeta, "control.xlsx"), filas)
        with open(ruta, "rb") as archivo:
            contenido = archivo.read()

    resultados = leer("control.xlsx", contenido, "excel", TENANT)
    revisar(len(resultados) == 3, f"tres filas de datos, la de totales se ignora (fueron {len(resultados)})")

    primera = resultados[0]
    revisar(primera.factura.uuid == UUID1, "lee el UUID")
    revisar(primera.factura.total == d("1160.00"), "lee '$1,160.00' como 1160")
    revisar(primera.factura.sub_total == d("1000.00"), "lee el subtotal")
    revisar(primera.factura.rfc_receptor == TENANT, "toma el RFC receptor del tenant")
    revisar("DOC_RECEPTOR_SUPUESTO" in codigos(primera), "avisa que el receptor es un supuesto")
    revisar(primera.meta.origen == "excel", "marca la procedencia")
    revisar("DOC_SIN_TIMBRE" in codigos(primera), "avisa que no hay timbre")
    revisar(primera.factura.procedencia == "excel", "la factura sabe de dónde salió")

    segunda = resultados[1]
    revisar(segunda.factura.total == d("1160.00"), "lee '1.160,00' con coma decimal")
    revisar(segunda.factura.uuid == "", "descarta un UUID mal formado en vez de usarlo como llave")
    revisar("DOC_UUID_INVALIDO" in codigos(segunda), "reporta el UUID inválido")

    tercera = resultados[2]
    revisar("DOC_SIN_UUID" in codigos(tercera), "reporta la fila sin UUID")
    revisar(tercera.factura.total == d("580.00"), "conserva el total aunque falte la llave")


def test_csv() -> None:
    print("CSV con punto y coma y acentos")
    texto = (
        "Folio;UUID;RFC Emisor;Proveedor;Fecha;Subtotal;IVA;Total\n"
        f"B-1;{UUID2};{EMISOR};Nube Digital;20-11-2026;1.000,00;160,00;1.160,00\n"
    ).encode("utf-8-sig")
    resultados = leer("control.csv", texto, "csv", TENANT)
    revisar(len(resultados) == 1, "una fila")
    revisar(resultados[0].factura.total == d("1160.00"), "lee importes con separador europeo")
    revisar("DOC_SIN_TIMBRE" in codigos(resultados[0]), "sigue siendo un documento sin timbre")


def test_pdf() -> None:
    print("PDF con capa de texto")
    lineas = LINEAS_PDF
    with tempfile.TemporaryDirectory() as carpeta:
        ruta = crear_pdf(os.path.join(carpeta, "factura.pdf"), lineas, comprimir=True)
        with open(ruta, "rb") as archivo:
            contenido = archivo.read()

    resultados = leer("factura.pdf", contenido, "pdf", TENANT)
    revisar(len(resultados) == 1, "un resultado")
    factura = resultados[0].factura
    revisar(resultados[0].meta.origen == "pdf", "marca la procedencia PDF")
    revisar(factura is not None, "construye la factura")
    revisar(factura.uuid == UUID2, "lee el UUID del texto")
    revisar(factura.total == d("1150.00"), "lee el total")
    revisar(factura.sub_total == d("1000.00"), "lee el subtotal")
    revisar(factura.iva_trasladado == d("150.00"), "lee el IVA")
    revisar(factura.rfc_emisor == EMISOR, "asigna el RFC del bloque emisor")
    revisar(factura.rfc_receptor == TENANT, "asigna el RFC del bloque receptor")
    revisar(factura.fecha.isoformat() == "2026-11-20", "lee la fecha")
    revisar(factura.metodo_pago == "PUE", "lee el método de pago")
    revisar(factura.forma_pago == "03", "lee la forma de pago")
    revisar(factura.nombre_emisor == "NUBE DIGITAL SA DE CV", "lee el nombre del emisor")
    revisar(resultados[0].meta.confianza == "alta", "marca confianza alta")

    _, hallazgos = calcular(factura)
    revisar(
        any(h.codigo == "FISCAL_IVA_TASA" for h in hallazgos),
        "el IVA de 15% se detecta aunque el XSD no exista",
    )
    revisar(
        not any(h.codigo == "FISCAL_SIN_CONCEPTOS" for h in hallazgos),
        "sin conceptos no se bloquea: se verifica la cabecera",
    )


def test_pdf_escaneado() -> None:
    print("PDF sin capa de texto")
    with tempfile.TemporaryDirectory() as carpeta:
        ruta = crear_pdf(os.path.join(carpeta, "escaneo.pdf"), [""])
        with open(ruta, "rb") as archivo:
            contenido = archivo.read()

    resultados = leer("escaneo.pdf", contenido, "pdf", TENANT)
    revisar(resultados[0].factura is None, "no inventa una factura")
    revisar("PDF_SIN_TEXTO" in codigos(resultados[0]), "dice que es un escaneo y pide OCR o XML")
    revisar(resultados[0].meta.origen == "pdf", "el rechazo también dice de dónde venía")


def test_pdf_con_xml() -> None:
    print("PDF que trae el CFDI incrustado")
    with tempfile.TemporaryDirectory() as carpeta:
        ruta = crear_pdf(
            os.path.join(carpeta, "factura_con_xml.pdf"),
            ["FACTURA CON XML ADJUNTO"],
            xml=fixture("01_pue_correcta.xml"),
        )
        with open(ruta, "rb") as archivo:
            contenido = archivo.read()

    resultados = leer("factura_con_xml.pdf", contenido, "pdf", TENANT)
    resultado = resultados[0]
    revisar(resultado.meta.origen == "xml", "se audita el XML, no el texto del PDF")
    revisar(resultado.factura is not None and resultado.factura.uuid == UUID1, "encuentra el UUID del XML")
    revisar(len(resultado.factura.conceptos) == 1, "conserva los conceptos del XML")
    revisar(resultado.estado == "ACEPTADO", "el XML incrustado es válido")
    revisar("DOC_XML_INCRUSTADO" in codigos(resultado), "lo hace notar")


def test_cuadre_cabecera() -> None:
    print("Cuadre de cabecera sin conceptos")
    base = (
        "UUID,RFC Emisor,RFC Receptor,Fecha,Subtotal,IVA,Total\n"
        f"{UUID1},{EMISOR},{TENANT},20/11/2026,"
    )
    casos = [
        ("1000.00,160.00,1160.00", [], "cuadra al 16%"),
        ("1000.00,150.00,1150.00", ["FISCAL_IVA_TASA"], "detecta IVA de 15%"),
        ("1000.00,160.00,1200.00", ["FISCAL_TOTAL"], "detecta total inflado"),
    ]
    for montos, esperados, descripcion in casos:
        resultado = leer("x.csv", (base + montos).encode(), "csv", TENANT)[0]
        _, hallazgos = calcular(resultado.factura)
        bloqueos = {h.codigo for h in hallazgos if h.gravedad == "BLOQUEO"}
        revisar(bloqueos == set(esperados), f"{descripcion} (bloqueos: {bloqueos or 'ninguno'})")
        revisar(
            any(h.codigo == "FISCAL_SIN_DESGLOSE" for h in hallazgos),
            "siempre avisa que no hay desglose",
        )


def test_sin_columna_iva() -> None:
    print("Documento sin columna de IVA")
    texto = (
        "UUID,RFC Emisor,RFC Receptor,Fecha,Subtotal,Total\n"
        f"{UUID1},{EMISOR},{TENANT},20/11/2026,1000.00,1160.00\n"
    ).encode()
    resultado = leer("sin_iva.csv", texto, "csv", TENANT)[0]
    revisar(resultado.factura.iva_trasladado == d("160.00"), "deriva el IVA de la diferencia")
    revisar("DOC_IVA_DERIVADO" in codigos(resultado), "dice que lo derivó")
    _, hallazgos = calcular(resultado.factura)
    revisar(
        not any(h.gravedad == "BLOQUEO" for h in hallazgos),
        "no marca un total falso cuando en realidad faltaba la columna",
    )


def test_reconciliacion() -> None:
    print("El XML manda sobre sus copias")
    with tempfile.TemporaryDirectory() as carpeta:
        with open(os.path.join(carpeta, "factura.xml"), "wb") as archivo:
            archivo.write(fixture("01_pue_correcta.xml"))
        crear_xlsx(
            os.path.join(carpeta, "control.xlsx"),
            [
                ["UUID", "RFC Emisor", "Fecha", "Subtotal", "IVA", "Total"],
                [UUID1, EMISOR, "20/11/2026", "1000.00", "160.00", "999.00"],
            ],
        )
        lote = cargar(carpeta, tenant_rfc=TENANT)

    documento = [r for r in lote.resultados if r.meta.origen == "excel"][0]
    revisar(documento.descartado != "", "la copia de Excel queda descartada")
    revisar(
        "DOC_TOTAL_DISTINTO_XML" in codigos(documento),
        "avisa que el Excel no coincide con el XML",
    )
    vigentes = [r for r in lote.resultados if not r.descartado]
    revisar(len(vigentes) == 1 and vigentes[0].meta.origen == "xml", "solo queda el XML")
    revisar(len(lote.contexto().facturas_por_uuid) == 1, "el contexto no se contamina con la copia")


def test_formatos() -> None:
    print("Detección por contenido y formatos no soportados")
    with tempfile.TemporaryDirectory() as carpeta:
        with open(os.path.join(carpeta, "factura_sin_extension"), "wb") as archivo:
            archivo.write(fixture("01_pue_correcta.xml"))
        crear_pdf(os.path.join(carpeta, "factura_disfrazada.txt"), LINEAS_PDF)
        with open(os.path.join(carpeta, "viejo.xls"), "wb") as archivo:
            archivo.write(b"\xd0\xcf\x11\xe0 datos binarios")
        lote = cargar(carpeta, tenant_rfc=TENANT, validar_esquema=False)

    origenes = sorted(r.meta.origen for r in lote.resultados)
    revisar(origenes == ["pdf", "xml"], f"reconoce XML y PDF aunque el nombre mienta (fueron {origenes})")
    revisar(
        any("Excel 97-2003" in motivo for motivo in lote.omitidos),
        "explica por qué no puede con un .xls",
    )

    with tempfile.TemporaryDirectory() as carpeta:
        crear_xlsx(os.path.join(carpeta, "raro.xlsx"), [["a", "b"], ["1", "2"]])
        lote = cargar(carpeta)
    revisar(
        "DOC_SIN_CABECERA" in codigos(lote.resultados[0]),
        "sin encabezados reconocibles lo dice, no adivina columnas",
    )


def main() -> int:
    test_excel()
    test_csv()
    test_pdf()
    test_pdf_escaneado()
    test_pdf_con_xml()
    test_cuadre_cabecera()
    test_sin_columna_iva()
    test_reconciliacion()
    test_formatos()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        for fallo in fallos:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de documentos pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
