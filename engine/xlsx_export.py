"""Generador mínimo de libros .xlsx reales sin dependencias externas.

Un .xlsx es un ZIP con XML de Office Open XML. Este módulo escribe un libro
con una hoja, cadena compartida, estilos básicos (encabezado en negritas,
importes numéricos con dos decimales, fechas como fecha e inmovilización de la
primera fila). Los textos siempre se escriben como texto: nunca como fórmula,
aunque empiecen con =, +, - o @. Los números negativos son números.
"""

from __future__ import annotations

import re
import zipfile
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAX_TEXTO = 32767


@dataclass(frozen=True)
class ColumnaXlsx:
    clave: str
    etiqueta: str
    tipo: str = "texto"  # texto | numero | entero | fecha
    ancho: int | None = None


def _columna_excel(indice: int) -> str:
    letras = ""
    while indice > 0:
        indice, resto = divmod(indice - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _limpiar_xml(texto: str) -> str:
    # Caracteres de control no permitidos en XML 1.0.
    limpio = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", texto)
    if len(limpio) > MAX_TEXTO:
        limpio = limpio[:MAX_TEXTO]
    return (
        limpio.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _serial_fecha(valor: date | datetime) -> int | float:
    base = date(1899, 12, 30)
    if isinstance(valor, datetime):
        sin_zona = valor.replace(tzinfo=None)
        dias = (sin_zona.date() - base).days
        segundos = sin_zona.hour * 3600 + sin_zona.minute * 60 + sin_zona.second
        return dias + segundos / 86400
    return (valor - base).days


def _numero_texto(valor: Any) -> str:
    if isinstance(valor, int) and not isinstance(valor, bool):
        return str(valor)
    if isinstance(valor, Decimal):
        return format(valor, "f")
    numero = float(valor)
    return format(Decimal(str(numero)), "f")


def _normalizar_nombre_hoja(nombre: str) -> str:
    limpio = re.sub(r"[\[\]:*?/\\]", " ", str(nombre or "Hoja")).strip() or "Hoja"
    return limpio[:31]


@dataclass
class _CeldaXML:
    columna: int
    fila: int
    valor: Any
    tipo: str
    estilo: int


class _Libro:
    def __init__(self, hoja: str, columnas: list[ColumnaXlsx]):
        self.hoja = _normalizar_nombre_hoja(hoja)
        self.columnas = columnas
        self.textos: list[str] = []
        self.indices: dict[str, int] = {}
        self.filas: list[list[_CeldaXML]] = []

    def compartida(self, texto: str) -> int:
        texto = str(texto)
        if texto not in self.indices:
            self.indices[texto] = len(self.textos)
            self.textos.append(texto)
        return self.indices[texto]

    def agregar_fila(self, valores: Iterable[Any], *, estilos: dict[int, str] | None = None) -> None:
        numero_fila = len(self.filas) + 1
        celdas: list[_CeldaXML] = []
        for indice, valor in enumerate(valores, start=1):
            if valor is None or valor == "":
                continue
            columna = self.columnas[indice - 1] if indice - 1 < len(self.columnas) else None
            tipo_columna = columna.tipo if columna else "texto"
            estilo_extra = (estilos or {}).get(indice - 1)
            if isinstance(valor, bool):
                texto = "VERDADERO" if valor else "FALSO"
                celdas.append(_CeldaXML(indice, numero_fila, self.compartida(texto), "s", 0))
            elif isinstance(valor, datetime):
                celdas.append(_CeldaXML(indice, numero_fila, _numero_texto(_serial_fecha(valor)), "n", 8))
            elif isinstance(valor, date):
                celdas.append(_CeldaXML(indice, numero_fila, _serial_fecha(valor), "n", 3))
            elif isinstance(valor, (int, Decimal, float)):
                estilo = estilo_extra or ("entero" if isinstance(valor, int) and tipo_columna == "entero" else "numero")
                celdas.append(_CeldaXML(indice, numero_fila, _numero_texto(valor), "n", _ESTILO_NUM[estilo]))
            else:
                texto = str(valor)
                # Seguridad de celdas: cualquier texto, incluso si empieza con
                # =, +, - o @, se guarda como cadena compartida, nunca fórmula.
                celdas.append(_CeldaXML(indice, numero_fila, self.compartida(texto), "s", _ESTILO_TEXTO.get(estilo_extra or "", 0)))
        self.filas.append(celdas)


_ESTILO_NUM = {"numero": 2, "entero": 6, "fecha": 3, "numero_total": 5, "entero_total": 7}
_ESTILO_TEXTO = {"total": 4, "bloque": 4}


def construir_xlsx(
    hoja: str,
    columnas: list[ColumnaXlsx] | list[dict[str, Any]],
    filas: Iterable[Iterable[Any]],
    *,
    totales: Iterable[Iterable[Any]] | None = None,
) -> bytes:
    """Construye un .xlsx real y devuelve sus bytes.

    ``columnas`` puede ser una lista de ``ColumnaXlsx`` o de diccionarios con
    ``clave``, ``etiqueta``, ``tipo`` y ``ancho``. La primera fila es el
    encabezado legible y queda inmovilizada; las filas de ``totales`` se
    agregan después de una fila en blanco con estilo de total.
    """
    normalizadas: list[ColumnaXlsx] = []
    for columna in columnas:
        if isinstance(columna, ColumnaXlsx):
            normalizadas.append(columna)
        else:
            normalizadas.append(
                ColumnaXlsx(
                    clave=str(columna.get("clave", "")),
                    etiqueta=str(columna.get("etiqueta", columna.get("clave", ""))),
                    tipo=str(columna.get("tipo", "texto")),
                    ancho=columna.get("ancho"),
                )
            )
    libro = _Libro(hoja, normalizadas)
    libro.agregar_fila([c.etiqueta for c in normalizadas], estilos={i: "total" for i in range(len(normalizadas))})
    # La fila de encabezado usa estilo 1, no 4.
    libro.filas[0] = [
        _CeldaXML(c.columna, 1, c.valor, c.tipo, 1) for c in libro.filas[0]
    ]
    for fila in filas:
        libro.agregar_fila(fila)
    totales_lista = list(totales or [])
    if totales_lista:
        libro.filas.append([])  # fila en blanco
        for fila in totales_lista:
            valores = list(fila)
            estilos: dict[int, str] = {}
            if len(valores) == 1:
                estilos[0] = "total"
            else:
                for i, valor in enumerate(valores):
                    if i == 0 and isinstance(valor, str):
                        estilos[i] = "total"
                    elif isinstance(valor, bool):
                        continue
                    elif isinstance(valor, int):
                        estilos[i] = "entero_total"
                    elif isinstance(valor, (Decimal, float)):
                        estilos[i] = "numero_total"
            libro.agregar_fila(valores, estilos=estilos)

    # Anchos de columna estimados a partir de etiqueta, primeras filas y totales.
    anchos = [
        int(columna.ancho) if columna.ancho else max(10, min(60, len(columna.etiqueta) + 2))
        for columna in normalizadas
    ]
    filas_muestra = libro.filas[:200] + (libro.filas[-(len(totales_lista) + 1):] if totales_lista else [])
    for fila in filas_muestra:
        for celda in fila:
            indice = celda.columna - 1
            if indice >= len(anchos):
                continue
            if celda.tipo == "s":
                largo = len(libro.textos[int(celda.valor)])
            else:
                largo = len(str(celda.valor)) + 2
            if not normalizadas[indice].ancho:
                anchos[indice] = max(anchos[indice], min(60, largo + 2))

    columnas_xml = "".join(
        f'<col min="{i}" max="{i}" width="{ancho}" customWidth="1"/>'
        for i, ancho in enumerate(anchos, start=1)
    )
    filas_xml: list[str] = []
    for numero_fila, celdas in enumerate(libro.filas, start=1):
        if not celdas:
            filas_xml.append(f'<row r="{numero_fila}"/>')
            continue
        partes: list[str] = []
        for celda in celdas:
            ref = f"{_columna_excel(celda.columna)}{celda.fila}"
            if celda.tipo == "s":
                partes.append(f'<c r="{ref}" t="s" s="{celda.estilo}"><v>{celda.valor}</v></c>')
            else:
                partes.append(f'<c r="{ref}" s="{celda.estilo}"><v>{_limpiar_xml(str(celda.valor))}</v></c>')
        filas_xml.append(f'<row r="{numero_fila}">{"".join(partes)}</row>')

    ultima_columna = _columna_excel(max(1, len(normalizadas)))
    ultima_fila_datos = max(1, len(libro.filas) - len(totales_lista) - (1 if totales_lista else 0))
    auto_filtro = f'<autoFilter ref="A1:{ultima_columna}{ultima_fila_datos}"/>'
    sst = "".join(f'<si><t xml:space="preserve">{_limpiar_xml(t)}</t></si>' for t in libro.textos)
    referencias_sst = sum(1 for fila in libro.filas for celda in fila if celda.tipo == "s")
    partes_zip = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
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
            f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
            '<bookViews><workbookView xWindow="0" yWindow="0" windowWidth="24000" windowHeight="12000"/></bookViews>'
            f'<sheets><sheet name="{_limpiar_xml(libro.hoja)}" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"
        ),
        "xl/styles.xml": _ESTILOS_XML,
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{NS_MAIN}">'
            f'<dimension ref="A1:{ultima_columna}{max(1, len(libro.filas))}"/>'
            '<sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
            "</sheetView></sheetViews>"
            '<sheetFormatPr defaultRowHeight="15"/>'
            f"<cols>{columnas_xml}</cols>"
            f'<sheetData>{"".join(filas_xml)}</sheetData>'
            f"{auto_filtro}"
            "</worksheet>"
        ),
        "xl/sharedStrings.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<sst xmlns="{NS_MAIN}" count="{referencias_sst}" uniqueCount="{len(libro.textos)}">{sst}</sst>'
        ),
    }
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as paquete:
        for nombre, contenido in partes_zip.items():
            paquete.writestr(nombre, contenido)
    return salida.getvalue()


_ESTILOS_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<styleSheet xmlns="{NS_MAIN}">'
    '<numFmts count="4">'
    '<numFmt numFmtId="164" formatCode="#,##0.00"/>'
    '<numFmt numFmtId="165" formatCode="dd/mm/yyyy"/>'
    '<numFmt numFmtId="166" formatCode="#,##0"/>'
    '<numFmt numFmtId="167" formatCode="dd/mm/yyyy hh:mm"/>'
    "</numFmts>"
    '<fonts count="2">'
    '<font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    "</fonts>"
    '<fills count="3">'
    '<fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFEAE4D8"/><bgColor indexed="64"/></patternFill></fill>'
    "</fills>"
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="9">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"><alignment horizontal="center"/></xf>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="164" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
    '<xf numFmtId="166" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="166" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
    '<xf numFmtId="167" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"><alignment horizontal="center"/></xf>'
    "</cellXfs>"
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)
