"""Lectura de hojas de cálculo (.xlsx) y CSV a filas con nombre de columna.

Sin dependencias: un .xlsx es un ZIP con XML dentro, y eso lo lee la librería
estándar. Un .xls binario (Excel 97-2003) no se intenta: se avisa y se pide
guardarlo como .xlsx, porque adivinar posiciones en un formato propietario es
la clase de atajo que produce montos equivocados.

Este módulo no decide qué es una factura. Solo entrega filas y columnas
reconocidas; la interpretación fiscal vive en `documentos.py`.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

MAXIMO_FILAS = 20000
MAXIMO_COLUMNAS = 80
EPOCA_EXCEL = date(1899, 12, 30)

# Etiquetas que usan los sistemas contables mexicanos para las mismas columnas.
# El orden importa: la primera coincidencia gana.
ALIAS: dict[str, tuple[str, ...]] = {
    "uuid": ("uuid", "uuid cfdi", "folio fiscal", "folio fiscal cfdi", "id cfdi", "timbre"),
    "rfc_emisor": ("rfc emisor", "rfc_emisor", "rfc proveedor", "rfc del emisor", "emisor rfc"),
    "nombre_emisor": (
        "nombre emisor", "razon social emisor", "nombre del emisor", "emisor",
        "proveedor", "nombre proveedor", "razon social proveedor", "razon social",
    ),
    "rfc_receptor": ("rfc receptor", "rfc_receptor", "rfc cliente", "rfc del receptor", "receptor rfc"),
    "fecha": ("fecha", "fecha emision", "fecha de emision", "fecha factura", "fecha cfdi", "fecha y hora de emision"),
    "subtotal": ("subtotal", "sub total", "sub-total", "base gravable", "base", "importe", "valor"),
    "descuento": ("descuento", "descuentos"),
    "iva": ("iva", "iva trasladado", "iva 16", "iva 16%", "impuesto trasladado", "iva acreditable"),
    "ieps": ("ieps",),
    "iva_retenido": ("iva retenido", "retencion iva", "retencion de iva", "iva ret"),
    "isr_retenido": ("isr retenido", "retencion isr", "retencion de isr", "isr ret"),
    "total": ("total", "importe total", "total factura", "monto total", "gran total", "total mxn", "total a pagar"),
    "moneda": ("moneda", "divisa"),
    "tipo_cambio": ("tipo cambio", "tipo de cambio", "tc", "tipo de cambio mxn"),
    "metodo_pago": ("metodo de pago", "metodo pago"),
    "forma_pago": ("forma de pago", "forma pago"),
    "tipo": ("tipo", "tipo comprobante", "tipo de comprobante", "tipo cfdi"),
    "folio": ("folio", "numero", "no factura", "numero factura", "folio factura", "factura"),
    "estatus": ("estatus", "estatus sat", "estado", "situacion"),
    "orden_compra": ("orden de compra", "oc", "po", "pedido"),
    "descripcion": ("descripcion", "concepto", "conceptos", "detalle"),
}

PESO_CAMPO = {"uuid": 3, "total": 3, "rfc_emisor": 2, "subtotal": 2, "fecha": 1}

INDICE_ALIAS: dict[str, str] = {
    alias: campo for campo, aliases in ALIAS.items() for alias in aliases
}

FILAS_TITULO = {"total", "totales", "suma", "suma total", "gran total", "subtotal", "resumen"}


@dataclass
class Hoja:
    nombre: str
    filas: list[dict[int, str]] = field(default_factory=list)
    numeros: list[int] = field(default_factory=list)


class ErrorMapeo(ValueError):
    """La plantilla de mapeo no sirve o no coincide con el archivo."""


@dataclass
class Tabla:
    """Hoja con cabecera reconocida y filas ya normalizadas por campo."""

    hoja: str
    columnas: dict[str, int]
    filas: list[dict[str, str]]
    fila_cabecera: int
    ignoradas: list[str] = field(default_factory=list)
    numeros: list[int] = field(default_factory=list)

    @property
    def campos(self) -> list[str]:
        return sorted(self.columnas)


def normalizar(texto: str) -> str:
    """Minúsculas, sin acentos y con separadores colapsados."""
    base = unicodedata.normalize("NFKD", str(texto or ""))
    base = "".join(c for c in base if not unicodedata.combining(c))
    base = base.lower().replace("_", " ").replace("-", " ")
    base = re.sub(r"[^a-z0-9%]+", " ", base)
    return " ".join(base.split())


def _columna(referencia: str) -> int:
    letras = re.match(r"[A-Z]+", referencia or "")
    if not letras:
        return 0
    numero = 0
    for letra in letras.group(0):
        numero = numero * 26 + (ord(letra) - 64)
    return numero


def _texto_de_si(nodo) -> str:
    return "".join(t.text or "" for t in nodo.iter(f"{NS}t"))


def _cadenas_compartidas(paquete: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in paquete.namelist():
        return []
    raiz = _xml(paquete.read("xl/sharedStrings.xml"))
    return [_texto_de_si(si) for si in raiz.findall(f"{NS}si")]


def _xml(datos: bytes):
    import xml.etree.ElementTree as ET

    return ET.fromstring(datos)


def _ruta_hoja(paquete: zipfile.ZipFile, destino: str) -> str:
    destino = destino.lstrip("/")
    if destino.startswith("xl/"):
        return destino
    return "xl/" + destino


def _hojas_de(paquete: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Devuelve (nombre visible, ruta interna) de cada hoja, en orden."""
    libro = _xml(paquete.read("xl/workbook.xml"))
    relaciones = {}
    if "xl/_rels/workbook.xml.rels" in paquete.namelist():
        for rel in _xml(paquete.read("xl/_rels/workbook.xml.rels")).findall(f"{NS_REL}Relationship"):
            relaciones[rel.get("Id")] = rel.get("Target")

    salida: list[tuple[str, str]] = []
    nodos = libro.find(f"{NS}sheets")
    for hoja in (nodos.findall(f"{NS}sheet") if nodos is not None else []):
        destino = relaciones.get(hoja.get(f"{NS_R}id"), "")
        if not destino:
            continue
        salida.append((hoja.get("name") or "hoja", _ruta_hoja(paquete, destino)))
    return salida


def leer_xlsx(contenido: bytes) -> list[Hoja]:
    """Lee todas las hojas de un .xlsx. Lanza ValueError si no es un libro."""
    if not zipfile.is_zipfile(io.BytesIO(contenido)):
        raise ValueError("el archivo no es un libro de Excel")
    with zipfile.ZipFile(io.BytesIO(contenido)) as paquete:
        nombres = set(paquete.namelist())
        if "xl/workbook.xml" not in nombres:
            raise ValueError("el ZIP no es un libro de Excel (.xlsx)")
        compartidas = _cadenas_compartidas(paquete)
        salida: list[Hoja] = []
        for nombre, ruta in _hojas_de(paquete):
            if ruta not in nombres:
                continue
            pares = list(_filas_de(paquete.read(ruta), compartidas))
            salida.append(
                Hoja(
                    nombre=nombre,
                    filas=[fila for _, fila in pares],
                    numeros=[numero for numero, _ in pares],
                )
            )
    return salida


def _filas_de(datos: bytes, compartidas: list[str]):
    hoja = _xml(datos)
    for numero, fila in enumerate(hoja.iter(f"{NS}row"), start=1):
        celdas: dict[int, str] = {}
        for celda in fila.findall(f"{NS}c"):
            columna = _columna(celda.get("r", ""))
            if columna < 1 or columna > MAXIMO_COLUMNAS:
                continue
            tipo = celda.get("t")
            valor = celda.find(f"{NS}v")
            enlinea = celda.find(f"{NS}is")
            if tipo == "s" and valor is not None:
                try:
                    texto = compartidas[int(valor.text or 0)]
                except (ValueError, IndexError):
                    texto = ""
            elif tipo == "inlineStr" and enlinea is not None:
                texto = "".join(t.text or "" for t in enlinea.iter(f"{NS}t"))
            elif tipo == "b" and valor is not None:
                texto = "VERDADERO" if valor.text == "1" else "FALSO"
            else:
                texto = (valor.text if valor is not None else "") or ""
            texto = texto.strip()
            if texto:
                celdas[columna] = texto
        if celdas:
            yield numero, celdas
        if numero > MAXIMO_FILAS:
            return


def leer_csv(contenido: bytes) -> Hoja:
    """Lee un CSV con separador detectado y codificación tolerante."""
    texto = None
    for codificacion in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            texto = contenido.decode(codificacion)
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        raise ValueError("no se pudo decodificar el CSV")

    primera = next((linea for linea in texto.splitlines() if linea.strip()), "")
    separador = max((",", ";", "\t", "|"), key=primera.count) if primera else ","
    if primera.count(separador) == 0:
        separador = ","

    filas: list[dict[int, str]] = []
    numeros: list[int] = []
    for numero, celdas in enumerate(csv.reader(io.StringIO(texto), delimiter=separador), start=1):
        fila = {i: (c or "").strip() for i, c in enumerate(celdas, start=1) if (c or "").strip()}
        if fila:
            filas.append(fila)
            numeros.append(numero)
        if numero > MAXIMO_FILAS:
            break
    return Hoja(nombre="csv", filas=filas, numeros=numeros)


def normalizar_mapeo(config: object) -> dict:
    """Valida y normaliza una plantilla de mapeo guardada por empresa.

    Forma esperada: ``{"hoja": "Facturas", "fila_cabecera": 3, "columnas":
    {"uuid": "Folio Fiscal", ...}}``. ``hoja`` y ``fila_cabecera`` son
    opcionales; ``columnas`` mapea un campo canónico del cargador al título
    exacto que trae el archivo (se compara sin acentos ni mayúsculas).
    """
    if not isinstance(config, dict):
        raise ErrorMapeo("La plantilla de mapeo debe ser un objeto.")
    columnas = config.get("columnas")
    if not isinstance(columnas, dict) or not columnas:
        raise ErrorMapeo("La plantilla de mapeo no tiene columnas.")
    if len(columnas) > 40:
        raise ErrorMapeo("La plantilla de mapeo tiene demasiadas columnas.")
    limpias: dict[str, str] = {}
    for campo, origen in columnas.items():
        if campo not in ALIAS:
            raise ErrorMapeo(f"Campo desconocido en la plantilla: {campo!r}.")
        if not isinstance(origen, str) or not origen.strip():
            raise ErrorMapeo(f"La columna para {campo!r} está vacía.")
        limpias[campo] = origen.strip()[:120]
    vistos: dict[str, str] = {}
    for campo, origen in limpias.items():
        clave = normalizar(origen)
        if clave in vistos:
            raise ErrorMapeo(f"Los campos {vistos[clave]!r} y {campo!r} apuntan a la misma columna.")
        vistos[clave] = campo

    hoja = config.get("hoja")
    if hoja is not None:
        if not isinstance(hoja, str) or not hoja.strip():
            raise ErrorMapeo("El nombre de la hoja debe ser texto.")
        hoja = hoja.strip()[:120]
    fila = config.get("fila_cabecera")
    if fila is not None:
        if isinstance(fila, bool) or not isinstance(fila, int) or fila < 1 or fila > MAXIMO_FILAS:
            raise ErrorMapeo("La fila de cabecera debe ser un número entero positivo.")
    return {"hoja": hoja, "fila_cabecera": fila, "columnas": limpias}


def _numero_fila(hoja: Hoja, indice: int) -> int:
    if indice < len(hoja.numeros):
        return hoja.numeros[indice]
    return indice + 1


def _armar_tabla(hoja: Hoja, indice: int, columnas: dict[str, int]) -> Tabla:
    filas: list[dict[str, str]] = []
    numeros: list[int] = []
    ignoradas: list[str] = []
    for posicion in range(indice + 1, len(hoja.filas)):
        fila = hoja.filas[posicion]
        primera = normalizar(fila.get(min(fila), ""))
        if primera in FILAS_TITULO:
            ignoradas.append(f"fila de totales omitida: {' '.join(fila.values())[:60]}")
            continue
        registro = {
            campo: fila.get(columna, "")
            for campo, columna in columnas.items()
            if fila.get(columna, "")
        }
        if registro:
            filas.append(registro)
            numeros.append(_numero_fila(hoja, posicion))
    return Tabla(
        hoja=hoja.nombre,
        columnas=columnas,
        filas=filas,
        fila_cabecera=_numero_fila(hoja, indice),
        ignoradas=ignoradas,
        numeros=numeros,
    )


def _mapear_fila(fila: dict[int, str], columnas_esperadas: dict[str, str]) -> tuple[dict[str, int], list[str]]:
    por_titulo: dict[str, int] = {}
    for columna, valor in sorted(fila.items()):
        etiqueta = normalizar(valor)
        if etiqueta and etiqueta not in por_titulo:
            por_titulo[etiqueta] = columna
    columnas: dict[str, int] = {}
    faltantes: list[str] = []
    for campo, origen in columnas_esperadas.items():
        columna = por_titulo.get(normalizar(origen))
        if columna is None:
            faltantes.append(origen)
        else:
            columnas[campo] = columna
    return columnas, faltantes


def _detectar_con_mapeo(hojas: list[Hoja], mapeo: object) -> Tabla:
    reglas = normalizar_mapeo(mapeo)
    if reglas["hoja"]:
        buscada = normalizar(reglas["hoja"])
        candidatas = [h for h in hojas if normalizar(h.nombre) == buscada]
        if not candidatas:
            disponibles = ", ".join(h.nombre for h in hojas) or "ninguna"
            raise ErrorMapeo(
                f"No existe la hoja {reglas['hoja']!r} en el archivo; hojas disponibles: {disponibles}."
            )
    else:
        candidatas = list(hojas)

    mejor: tuple[int, Hoja, int, dict[str, int]] | None = None
    problemas: list[str] = []
    for hoja in candidatas:
        if reglas["fila_cabecera"] is not None:
            objetivo = reglas["fila_cabecera"]
            pares = [
                (indice, fila)
                for indice, fila in enumerate(hoja.filas)
                if _numero_fila(hoja, indice) == objetivo
            ]
            if not pares:
                problemas.append(f"la fila {objetivo} de la hoja {hoja.nombre!r} está vacía o no existe")
                continue
        else:
            pares = list(enumerate(hoja.filas[:50]))
        for indice, fila in pares:
            columnas, faltantes = _mapear_fila(fila, reglas["columnas"])
            if not faltantes:
                if mejor is None or len(columnas) > mejor[0]:
                    mejor = (len(columnas), hoja, indice, columnas)
            else:
                problemas.append(
                    f"hoja {hoja.nombre!r} fila {_numero_fila(hoja, indice)}: "
                    f"faltan columnas {', '.join(repr(x) for x in faltantes)}"
                )

    if mejor is None:
        detalle = problemas[0] if problemas else "no se encontró la fila de cabecera"
        raise ErrorMapeo(f"La plantilla no coincide con el archivo ({detalle}).")
    _, hoja, indice, columnas = mejor
    return _armar_tabla(hoja, indice, columnas)


def detectar_tabla(hojas: list[Hoja], mapeo: object | None = None) -> Tabla | None:
    """Busca la hoja y la fila de cabecera con más columnas reconocidas.

    Con ``mapeo`` (plantilla guardada por empresa) se usan las columnas que
    diga la plantilla en vez de adivinar por alias. Si la plantilla no
    coincide, lanza ``ErrorMapeo`` con el motivo a la vista.
    """
    if mapeo is not None:
        return _detectar_con_mapeo(hojas, mapeo)

    mejor: tuple[int, Hoja, int, dict[str, int]] | None = None

    for hoja in hojas:
        for indice, fila in enumerate(hoja.filas[:30]):
            columnas: dict[str, int] = {}
            for columna, valor in sorted(fila.items()):
                campo = INDICE_ALIAS.get(normalizar(valor))
                if campo and campo not in columnas:
                    columnas[campo] = columna
            puntaje = sum(PESO_CAMPO.get(campo, 1) for campo in columnas)
            if len(columnas) < 3:
                continue
            if mejor is None or puntaje > mejor[0]:
                mejor = (puntaje, hoja, indice, columnas)

    if mejor is None:
        return None

    _, hoja, indice, columnas = mejor
    return _armar_tabla(hoja, indice, columnas)


# --- conversión de celdas ------------------------------------------------
def numero(valor: str) -> Decimal | None:
    """Convierte '$1,234.56', '1.234,56' o '(120.00)' a Decimal."""
    texto = str(valor or "").strip()
    if not texto:
        return None
    negativo = texto.startswith("(") and texto.endswith(")")
    limpio = re.sub(r"[^\d,.\-]", "", texto)
    if not limpio or limpio in ("-", ".", ","):
        return None

    if "," in limpio and "." in limpio:
        if limpio.rfind(",") > limpio.rfind("."):
            limpio = limpio.replace(".", "").replace(",", ".")
        else:
            limpio = limpio.replace(",", "")
    elif "," in limpio:
        decimales = limpio.rsplit(",", 1)[1]
        limpio = limpio.replace(",", "") if len(decimales) == 3 else limpio.replace(",", ".")

    try:
        resultado = Decimal(limpio)
    except InvalidOperation:
        return None
    return -resultado if negativo else resultado


def fecha(valor: str) -> date | None:
    """Acepta ISO, dd/mm/aaaa, dd-mm-aa y el número de serie de Excel."""
    texto = str(valor or "").strip()
    if not texto:
        return None

    if re.fullmatch(r"\d{5}(\.\d+)?", texto):
        serial = int(float(texto))
        if 20000 <= serial <= 80000:
            return EPOCA_EXCEL + timedelta(days=serial)

    coincidencia = re.search(r"(\d{4})-(\d{2})-(\d{2})", texto)
    if coincidencia:
        try:
            return date(*(int(p) for p in coincidencia.groups()))
        except ValueError:
            return None

    coincidencia = re.search(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", texto)
    if coincidencia:
        dia, mes, anio = (int(p) for p in coincidencia.groups())
        if anio < 100:
            anio += 2000
        try:
            return date(anio, mes, dia)
        except ValueError:
            return None
    return None
