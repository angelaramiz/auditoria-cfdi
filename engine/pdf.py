"""Extractor de texto y de XML incrustado en un PDF de factura.

Lo que hace y lo que no:

- Lee la capa de texto del PDF (los operadores Tj, TJ y los flujos FlateDecode)
  y busca etiquetas conocidas: UUID, RFC, subtotal, IVA, total, fecha.
- Si el PDF trae el CFDI incrustado como archivo adjunto, lo saca y lo manda al
  parser de XML. Ese es el mejor caso: se audita el original, no una copia.
- Si el PDF es un escaneo sin texto, lo dice y no inventa nada. Un OCR mete
  errores de un dígito que en dinero son caros; eso se resuelve aparte.

No interpreta fuentes CID ni mapas ToUnicode: cuando el texto sale ilegible se
reporta como tal. Mentir con un total es peor que no leerlo.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass, field
from datetime import date

from tabular import numero

RE_STREAM = re.compile(rb"stream\r?\n")
RE_COMPROBANTE = re.compile(rb"<(?:\w+:)?Comprobante[\s>]")
RE_CIERRE = re.compile(rb"</(?:\w+:)?Comprobante\s*>")
RE_RFC = re.compile(r"(?<![A-Z0-9])([A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3})(?![A-Z0-9])")
RE_UUID = re.compile(r"[0-9A-Fa-f]{8}\s*-\s*[0-9A-Fa-f]{4}\s*-\s*[0-9A-Fa-f]{4}\s*-\s*[0-9A-Fa-f]{4}\s*-\s*[0-9A-Fa-f]{12}")
RE_MONTO = re.compile(r"(?<![\d.,])(\d{1,3}(?:[,\s]\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2}))(?![\d])")
RE_FECHA_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
RE_FECHA_LARGA = re.compile(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})")

PATRONES_TOTAL = (
    r"total\s+a\s+pagar",
    r"gran\s+total",
    r"importe\s+total",
    r"total\s+(?:mxn|usd|eur)",
    r"(?<!sub)\btotal\b",
)
PATRONES_SUBTOTAL = (r"sub\s*-?\s*total", r"base\s+gravable", r"valor\s+antes\s+de\s+impuestos")
PATRONES_IVA = (r"iva\s+trasladado", r"i\.?\s*v\.?\s*a\.?", r"iva\s*16\s*%?", r"iva\s*8\s*%?")
PATRONES_IVA_RET = (r"iva\s+retenido", r"retenci[oó]n\s+(?:de\s+)?iva")
PATRONES_ISR_RET = (r"isr\s+retenido", r"retenci[oó]n\s+(?:de\s+)?isr")
RFC_GENERICOS = {"XAXX010101000", "XEXX010101000"}


@dataclass
class Extraccion:
    campos: dict[str, str] = field(default_factory=dict)
    faltantes: list[str] = field(default_factory=list)
    notas: list[str] = field(default_factory=list)
    caracteres: int = 0

    @property
    def vacia(self) -> bool:
        return self.caracteres == 0


# --- flujos del PDF ------------------------------------------------------
def _flujos(contenido: bytes):
    """Genera (cabecera del objeto, datos crudos) por cada stream."""
    for coincidencia in RE_STREAM.finditer(contenido):
        inicio = coincidencia.end()
        fin = contenido.find(b"endstream", inicio)
        if fin < 0:
            continue
        cabecera = contenido[max(0, coincidencia.start() - 1200):coincidencia.start()]
        yield cabecera, contenido[inicio:fin].rstrip(b"\r\n")


def _descomprimir(cabecera: bytes, crudo: bytes) -> bytes | None:
    if b"FlateDecode" not in cabecera:
        return crudo
    for intento in (crudo, crudo[crudo.find(b"\x78"):] if b"\x78" in crudo else b""):
        if not intento:
            continue
        try:
            return zlib.decompress(intento)
        except zlib.error:
            try:
                return zlib.decompressobj().decompress(intento)
            except zlib.error:
                continue
    return None


# --- cadenas del PDF -----------------------------------------------------
def _bytes_a_texto(datos: bytes) -> str:
    if datos[:2] == b"\xfe\xff":
        return datos[2:].decode("utf-16-be", "replace")
    if len(datos) > 2 and datos.count(0) > len(datos) // 4:
        return datos.decode("utf-16-be", "replace")
    try:
        return datos.decode("cp1252")
    except UnicodeDecodeError:
        return datos.decode("latin-1", "replace")


def _literal(datos: bytes, posicion: int) -> tuple[str, int]:
    """Lee una cadena (...) con escapes, incluidos los octales."""
    posicion += 1
    profundidad = 1
    buffer = bytearray()
    mapa = {0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12}
    while posicion < len(datos) and profundidad:
        byte = datos[posicion]
        if byte == 0x5C:  # barra invertida
            posicion += 1
            if posicion >= len(datos):
                break
            escape = datos[posicion]
            if escape in mapa:
                buffer.append(mapa[escape])
                posicion += 1
            elif 0x30 <= escape <= 0x37:
                octal = bytes([escape])
                posicion += 1
                while posicion < len(datos) and 0x30 <= datos[posicion] <= 0x37 and len(octal) < 3:
                    octal += bytes([datos[posicion]])
                    posicion += 1
                buffer.append(int(octal, 8) & 0xFF)
            elif escape in (0x28, 0x29, 0x5C):
                buffer.append(escape)
                posicion += 1
            elif escape in (0x0A, 0x0D):
                if escape == 0x0D and posicion + 1 < len(datos) and datos[posicion + 1] == 0x0A:
                    posicion += 1
                posicion += 1
            else:
                buffer.append(escape)
                posicion += 1
        elif byte == 0x28:
            profundidad += 1
            buffer.append(byte)
            posicion += 1
        elif byte == 0x29:
            profundidad -= 1
            if profundidad:
                buffer.append(byte)
            posicion += 1
        else:
            buffer.append(byte)
            posicion += 1
    return _bytes_a_texto(bytes(buffer)), posicion


def _hexadecimal(crudo: bytes) -> str:
    limpio = re.sub(rb"\s", b"", crudo)
    if len(limpio) % 2:
        limpio += b"0"
    try:
        return _bytes_a_texto(bytes.fromhex(limpio.decode("ascii")))
    except (ValueError, UnicodeDecodeError):
        return ""


def _texto_de_flujo(datos: bytes) -> str:
    salida: list[str] = []
    posicion = 0
    total = len(datos)
    saltos = (b"T*", b"Td", b"TD", b"ET", b"Tm")
    uniones = (b"Tj", b"TJ")
    while posicion < total:
        byte = datos[posicion:posicion + 1]
        if byte == b"(":
            texto, posicion = _literal(datos, posicion)
            salida.append(texto)
        elif byte == b"<" and datos[posicion:posicion + 2] != b"<<":
            fin = datos.find(b">", posicion)
            if fin < 0:
                break
            salida.append(_hexadecimal(datos[posicion + 1:fin]))
            posicion = fin + 1
        elif datos[posicion:posicion + 2] in saltos:
            salida.append("\n")
            posicion += 2
        elif datos[posicion:posicion + 2] in uniones or byte == b"'":
            salida.append(" ")
            posicion += 1
        else:
            posicion += 1
    return "".join(salida)


def _limpiar(texto: str) -> str:
    texto = texto.replace("\r", "\n")
    lineas = []
    for linea in texto.split("\n"):
        limpia = " ".join(linea.split())
        if limpia:
            lineas.append(limpia)
    return "\n".join(lineas)


def texto_de_pdf(contenido: bytes) -> str:
    partes: list[str] = []
    for cabecera, crudo in _flujos(contenido):
        datos = _descomprimir(cabecera, crudo)
        if not datos:
            continue
        if b"BT" not in datos and b"Tj" not in datos and b"TJ" not in datos:
            continue
        partes.append(_texto_de_flujo(datos))
    return _limpiar("\n".join(partes))


def xml_incrustado(contenido: bytes) -> bytes | None:
    """Busca un CFDI dentro del PDF, como adjunto o en un flujo de texto."""
    for cabecera, crudo in _flujos(contenido):
        datos = _descomprimir(cabecera, crudo)
        for candidato in (datos, crudo):
            if not candidato:
                continue
            coincidencia = RE_COMPROBANTE.search(candidato)
            if not coincidencia:
                continue
            cierre = RE_CIERRE.search(candidato, coincidencia.start())
            if cierre:
                return candidato[coincidencia.start():cierre.end()]
    return None


# --- búsqueda de campos --------------------------------------------------
def _monto_tras(texto: str, patrones: tuple[str, ...]):
    for patron in patrones:
        for coincidencia in re.finditer(patron, texto, re.IGNORECASE):
            ventana = texto[coincidencia.end():coincidencia.end() + 90]
            monto = RE_MONTO.search(ventana)
            if monto:
                valor = numero(monto.group(1))
                if valor is not None:
                    return valor
    return None


def _fecha_tras(texto: str, patrones: tuple[str, ...]) -> date | None:
    for patron in patrones:
        for coincidencia in re.finditer(patron, texto, re.IGNORECASE):
            ventana = texto[coincidencia.end():coincidencia.end() + 50]
            iso = RE_FECHA_ISO.search(ventana)
            if iso:
                try:
                    return date(*(int(p) for p in iso.groups()))
                except ValueError:
                    pass
            larga = RE_FECHA_LARGA.search(ventana)
            if larga:
                dia, mes, anio = (int(p) for p in larga.groups())
                if anio < 100:
                    anio += 2000
                try:
                    return date(anio, mes, dia)
                except ValueError:
                    pass
    return None


def _nombre_tras(texto: str, patrones: tuple[str, ...]) -> str:
    for patron in patrones:
        for coincidencia in re.finditer(patron, texto, re.IGNORECASE):
            ventana = texto[coincidencia.end():coincidencia.end() + 200].lstrip(" :#-\n")
            for linea in ventana.split("\n"):
                limpio = linea.strip(" :#-|")
                if not limpio:
                    continue
                if re.match(r"(?i)(rfc|r\.f\.c|regimen|régimen|domicilio|direcci[oó]n|c\.p\.)", limpio):
                    continue
                if not re.search(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3}", limpio):
                    continue
                return limpio[:80]
    return ""


def extraer_campos(texto: str, tenant_rfc: str | None = None) -> Extraccion:
    """Saca los campos de cabecera del texto. Lo que no está, no se inventa."""
    extraccion = Extraccion(caracteres=len(texto))
    alto = texto.upper()

    uuid = ""
    coincidencia = RE_UUID.search(texto)
    if coincidencia:
        uuid = re.sub(r"\s+", "", coincidencia.group(0)).upper()
    else:
        extraccion.faltantes.append("UUID")
    extraccion.campos["uuid"] = uuid

    rfc = RE_RFC.findall(alto)
    emisor = ""
    receptor = ""
    bloque_emisor = re.search(r"(?i)(?:emisor|proveedor|prestador de servicios)", texto)
    bloque_receptor = re.search(r"(?i)(?:receptor|cliente|beneficiario)", texto)

    if bloque_emisor:
        encontrado = RE_RFC.search(alto[bloque_emisor.end():bloque_emisor.end() + 400])
        if encontrado and encontrado.group(1) not in RFC_GENERICOS:
            emisor = encontrado.group(1)
    if bloque_receptor:
        encontrado = RE_RFC.search(alto[bloque_receptor.end():bloque_receptor.end() + 400])
        if encontrado:
            receptor = encontrado.group(1)
    if not receptor and tenant_rfc and tenant_rfc.upper() in rfc:
        receptor = tenant_rfc.upper()
    if not emisor:
        sobrantes = [r for r in rfc if r != receptor and r not in RFC_GENERICOS]
        emisor = sobrantes[0] if sobrantes else ""

    extraccion.campos["rfc_emisor"] = emisor
    extraccion.campos["rfc_receptor"] = receptor
    for nombre, valor in (("RFC del emisor", emisor), ("RFC del receptor", receptor)):
        if not valor:
            extraccion.faltantes.append(nombre)

    extraccion.campos["nombre_emisor"] = _nombre_tras(
        texto, (r"(?i)raz[oó]n social\s*(?:del)?\s*emisor", r"(?i)\bemisor\b", r"(?i)\bproveedor\b")
    )

    total = _monto_tras(texto, PATRONES_TOTAL)
    subtotal = _monto_tras(texto, PATRONES_SUBTOTAL)
    iva = _monto_tras(texto, PATRONES_IVA)
    if total is None:
        extraccion.faltantes.append("total")
    if subtotal is None:
        extraccion.faltantes.append("subtotal")
    if iva is None:
        extraccion.faltantes.append("IVA trasladado")

    extraccion.campos["total"] = "" if total is None else str(total)
    extraccion.campos["subtotal"] = "" if subtotal is None else str(subtotal)
    extraccion.campos["iva"] = "" if iva is None else str(iva)

    for clave, patrones in (
        ("iva_retenido", PATRONES_IVA_RET),
        ("isr_retenido", PATRONES_ISR_RET),
    ):
        valor = _monto_tras(texto, patrones)
        extraccion.campos[clave] = "" if valor is None else str(valor)

    fecha = _fecha_tras(texto, (r"fecha\s+y\s+hora\s+de\s+emisi[oó]n", r"fecha\s+de\s+emisi[oó]n", r"fecha"))
    if fecha is None:
        extraccion.faltantes.append("fecha")
    extraccion.campos["fecha"] = "" if fecha is None else fecha.isoformat()

    moneda = ""
    coincidencia = re.search(r"(?i)\b(MXN|USD|EUR|GBP)\b", texto)
    if coincidencia:
        moneda = coincidencia.group(1).upper()
    extraccion.campos["moneda"] = moneda

    tipo = "I"
    if re.search(r"(?i)nota\s+de\s+cr[eé]dito", texto):
        tipo = "E"
    elif re.search(r"(?i)complemento\s+de\s+pago", texto):
        tipo = "P"
    extraccion.campos["tipo"] = tipo

    if re.search(r"(?i)m[eé]todo\s+de\s+pago", texto):
        metodo = re.search(r"(?i)m[eé]todo\s+de\s+pago\s*:?\s*(PUE|PPD)", texto)
        if metodo:
            extraccion.campos["metodo_pago"] = metodo.group(1).upper()
    if re.search(r"(?i)forma\s+de\s+pago", texto):
        forma = re.search(r"(?i)forma\s+de\s+pago\s*:?\s*(\d{2})", texto)
        if forma:
            extraccion.campos["forma_pago"] = forma.group(1)

    return extraccion
