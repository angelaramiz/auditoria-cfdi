"""Genera documentos de ejemplo (.xlsx y .pdf) sin dependencias externas.

Sirve para dos cosas: que las pruebas construyan un Excel y un PDF reales en
lugar de simular su contenido, y que quien clone el repo tenga un lote mixto
para correr sin pedirle facturas a nadie.

Un .xlsx es un ZIP con XML; un PDF es texto con objetos. Escribirlos a mano es
más honesto que bajar una librería de 30 MB para dos archivos.
"""

from __future__ import annotations

import re
import sys
import zipfile
import zlib
from pathlib import Path


def _columna(numero: int) -> str:
    letras = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _escapar_xml(texto: str) -> str:
    return (
        str(texto)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def crear_xlsx(ruta: str | Path, filas: list[list[str]], hoja: str = "Facturas") -> Path:
    """Escribe un .xlsx mínimo pero válido, con cadenas compartidas."""
    textos: list[str] = []
    indices: dict[str, int] = {}

    def compartida(texto: str) -> int:
        if texto not in indices:
            indices[texto] = len(textos)
            textos.append(texto)
        return indices[texto]

    cuerpo: list[str] = []
    for numero, fila in enumerate(filas, start=1):
        celdas: list[str] = []
        for columna, valor in enumerate(fila, start=1):
            if valor is None or valor == "":
                continue
            referencia = f"{_columna(columna)}{numero}"
            if re.fullmatch(r"-?\d+(\.\d+)?", str(valor)):
                celdas.append(f'<c r="{referencia}"><v>{valor}</v></c>')
            else:
                celdas.append(f'<c r="{referencia}" t="s"><v>{compartida(str(valor))}</v></c>')
        cuerpo.append(f'<row r="{numero}">{"".join(celdas)}</row>')

    sst = "".join(
        f'<si><t xml:space="preserve">{_escapar_xml(texto)}</t></si>' for texto in textos
    )
    partes = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{_escapar_xml(hoja)}" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
            "</Relationships>"
        ),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(cuerpo)}</sheetData></worksheet>'
        ),
        "xl/sharedStrings.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'count="{len(textos)}" uniqueCount="{len(textos)}">{sst}</sst>'
        ),
    }

    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as paquete:
        for nombre, contenido in partes.items():
            paquete.writestr(nombre, contenido)
    return destino


def _escapar_pdf(texto: str) -> str:
    return texto.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def crear_pdf(
    ruta: str | Path,
    lineas: list[str],
    *,
    comprimir: bool = True,
    xml: bytes | None = None,
) -> Path:
    """Escribe un PDF de una página con Helvetica y, si se pide, un XML adjunto."""
    contenido = "BT /F1 9 Tf 36 760 Td 14 TL\n"
    for linea in lineas:
        contenido += f"({_escapar_pdf(linea)}) Tj T*\n"
    contenido += "ET"
    datos = contenido.encode("cp1252", "replace")
    filtro = b""
    if comprimir:
        datos = zlib.compress(datos)
        filtro = b"/Filter/FlateDecode "

    objetos: list[bytes] = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
        b"/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length " + str(len(datos)).encode() + b" " + filtro + b">>\nstream\n"
        + datos + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
    ]
    if xml:
        objetos.append(
            b"<</Type/EmbeddedFile/Subtype/application#2Fxml/Length "
            + str(len(xml)).encode() + b">>\nstream\n" + xml + b"\nendstream"
        )

    salida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    posiciones: list[int] = []
    for numero, cuerpo in enumerate(objetos, start=1):
        posiciones.append(len(salida))
        salida += f"{numero} 0 obj\n".encode() + cuerpo + b"\nendobj\n"

    inicio_xref = len(salida)
    salida += f"xref\n0 {len(objetos) + 1}\n".encode()
    salida += b"0000000000 65535 f \n"
    for posicion in posiciones:
        salida += f"{posicion:010d} 00000 n \n".encode()
    salida += (
        f"trailer\n<</Size {len(objetos) + 1}/Root 1 0 R>>\n"
        f"startxref\n{inicio_xref}\n%%EOF\n"
    ).encode()

    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(bytes(salida))
    return destino


# --- lote de demostración ------------------------------------------------
FILAS_EJEMPLO = [
    ["Folio", "UUID", "RFC Emisor", "Proveedor", "Fecha", "Subtotal", "IVA", "Total", "Estatus"],
    [
        "A-1001", "11111111-1111-1111-1111-111111111111", "NDI150203K21",
        "NUBE DIGITAL SA DE CV", "20/11/2026", "1000.00", "160.00", "1160.00", "vigente",
    ],
    [
        "A-1002", "22222222-2222-2222-2222-222222222222", "NDI150203K21",
        "NUBE DIGITAL SA DE CV", "20/11/2026", "1000.00", "160.00", "1160.00", "vigente",
    ],
]

LINEAS_PDF = [
    "NUBE DIGITAL SA DE CV",
    "Emisor: NUBE DIGITAL SA DE CV",
    "RFC: NDI150203K21",
    "Av. Reforma 123, Ciudad de Mexico",
    "FACTURA A-1002",
    "Fecha de emision: 20/11/2026",
    "UUID: 22222222-2222-2222-2222-222222222222",
    "Receptor: GRUPO HALCON SA DE CV",
    "RFC: GHA180912Q34",
    "Subtotal: $1,000.00",
    "IVA 16%: $150.00",
    "Total: $1,150.00",
    "Metodo de pago: PUE",
    "Forma de pago: 03",
]


def generar_ejemplos(carpeta: str | Path) -> list[Path]:
    destino = Path(carpeta)
    destino.mkdir(parents=True, exist_ok=True)

    xlsx = crear_xlsx(destino / "control_facturas.xlsx", FILAS_EJEMPLO)
    pdf = crear_pdf(destino / "factura_impresa.pdf", LINEAS_PDF)
    csv = destino / "facturas_sin_uuid.csv"
    csv.write_text(
        "Folio,Proveedor,Fecha,Subtotal,IVA,Total\n"
        "B-2001,Proveedor Beta SA,18/11/2026,2500.00,400.00,2900.00\n"
        "B-2002,Proveedor Gamma SA,19/11/2026,800.00,128.00,928.00\n",
        encoding="utf-8-sig",
    )
    return [xlsx, pdf, csv]


if __name__ == "__main__":
    ruta = sys.argv[1] if len(sys.argv) > 1 else "ejemplos"
    for archivo in generar_ejemplos(ruta):
        print(archivo)
