"""Lector mínimo de .xlsx para pruebas: conserva tipo de celda, fórmula y formato."""

from __future__ import annotations

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _letras_columna(ref: str) -> int:
    letras = re.match(r"[A-Z]+", ref or "")
    if not letras:
        return 0
    n = 0
    for letra in letras.group(0):
        n = n * 26 + (ord(letra) - 64)
    return n


def _texto_si(nodo) -> str:
    return "".join(t.text or "" for t in nodo.iter(f"{NS}t"))


def leer_xlsx_crudo(contenido: bytes) -> dict:
    if not zipfile.is_zipfile(io.BytesIO(contenido)):
        raise ValueError("No es un archivo .xlsx (ZIP).")
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        nombres = set(z.namelist())
        if "xl/workbook.xml" not in nombres or "xl/worksheets/sheet1.xml" not in nombres:
            raise ValueError("Faltan partes del libro .xlsx.")
        libro = ET.fromstring(z.read("xl/workbook.xml"))
        hoja_nodo = libro.find(f"{NS}sheets/{NS}sheet")
        hoja_nombre = hoja_nodo.get("name") if hoja_nodo is not None else ""
        compartidas: list[str] = []
        if "xl/sharedStrings.xml" in nombres:
            raiz = ET.fromstring(z.read("xl/sharedStrings.xml"))
            compartidas = [_texto_si(si) for si in raiz.findall(f"{NS}si")]
        formatos: dict[int, str] = {}
        estilos: dict[int, dict] = {}
        if "xl/styles.xml" in nombres:
            raiz = ET.fromstring(z.read("xl/styles.xml"))
            for fmt in raiz.findall(f"{NS}numFmts/{NS}numFmt"):
                formatos[int(fmt.get("numFmtId") or 0)] = fmt.get("formatCode") or ""
            xfs = raiz.findall(f"{NS}cellXfs/{NS}xf")
            for i, xf in enumerate(xfs):
                nf = int(xf.get("numFmtId") or 0)
                estilos[i] = {"numFmtId": nf, "formato": formatos.get(nf, f"builtin:{nf}")}
        sheet_xml = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        congelada = sheet_xml.find(f".//{NS}pane") is not None
        auto_filtro = sheet_xml.find(f"{NS}autoFilter")
        filas: dict[int, dict[int, dict]] = {}
        for row in sheet_xml.iter(f"{NS}row"):
            numero_fila = int(row.get("r") or 0)
            celdas: dict[int, dict] = {}
            for c in row.findall(f"{NS}c"):
                ref = c.get("r") or ""
                col = _letras_columna(ref)
                tipo = c.get("t")
                estilo_idx = int(c.get("s") or 0)
                valor_nodo = c.find(f"{NS}v")
                inline = c.find(f"{NS}is")
                formula = c.find(f"{NS}f") is not None
                bruto = valor_nodo.text if valor_nodo is not None else None
                valor = None
                tipo_real = tipo or "n"
                if formula:
                    tipo_real = "formula"
                    valor = bruto
                elif tipo == "s":
                    try:
                        valor = compartidas[int(bruto or 0)]
                    except (ValueError, IndexError):
                        valor = ""
                elif tipo == "inlineStr" and inline is not None:
                    valor = _texto_si(inline)
                elif tipo == "b":
                    valor = bruto == "1"
                elif tipo == "str":
                    valor = bruto or ""
                else:
                    if bruto not in (None, ""):
                        try:
                            valor = Decimal(bruto)
                        except (InvalidOperation, ValueError):
                            valor = bruto
                    tipo_real = "n"
                celdas[col] = {
                    "ref": ref,
                    "valor": valor,
                    "tipo": tipo_real,
                    "formula": formula,
                    "estilo": estilo_idx,
                    "formato": (estilos.get(estilo_idx) or {}).get("formato", ""),
                }
            filas[numero_fila] = celdas
        return {
            "hoja": hoja_nombre,
            "filas": filas,
            "congelada": congelada,
            "auto_filtro": auto_filtro.get("ref") if auto_filtro is not None else None,
            "nombres_zip": sorted(nombres),
            "estilos": estilos,
            "compartidas": compartidas,
        }
