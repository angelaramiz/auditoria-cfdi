"""Lectura de tablas de estados de cuenta bancarios en PDF con capa de texto.

No hace OCR ni adivina: extrae los fragmentos de texto con su posicion
aproximada (operadores de texto de PDF), reconoce la fila de encabezados con
los mismos alias que Excel/CSV (fecha, descripcion, referencia, cargo, abono,
monto, tipo, saldo), asigna cada fragmento a la columna mas cercana y devuelve
una ``Hoja`` que sigue el mismo camino que un libro de Excel: el cuadre de
saldos y la normalizacion de importes los hace ``estado_bancario``.

Limites deliberados:

- Un PDF escaneado (sin capa de texto) o cuyas fuentes no dejen texto legible
  se rechaza con un mensaje que pide Excel o CSV.
- Solo se acepta una tabla cuyos encabezados se reconozcan como columnas
  separadas. Si el PDF trae la tabla como texto corrido sin columnas, no se
  parte a ciegas: se rechaza con la explicacion.
- La posicion se toma de los operadores de texto del flujo; no se resuelven
  fuentes CID ni mapas ToUnicode. Si el texto extraido no forma una tabla
  reconocible, el archivo se rechaza en lugar de inventar movimientos.
"""

from __future__ import annotations

import re

import pdf
from tabular import Hoja, normalizar

from estado_bancario import ALIAS_BANCO, INDICE_ALIAS_BANCO  # noqa: F401 - se reexporta el indice

RE_NUMERO = re.compile(rb"[+-]?(?:\d+\.\d*|\.\d+|\d+)")
RE_ESPACIOS_DOBLES = re.compile(r"\s{2,}")
RE_FECHA_CORTA = re.compile(r"\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{2,4}")
RE_FECHA_ISO = re.compile(r"\d{4}\s*-\s*\d{1,2}\s*-\s*\d{1,2}")


class ErrorPdf(ValueError):
    """El PDF no tiene una tabla bancaria legible."""


def _tokens(datos: bytes):
    """Tokeniza un flujo de contenido PDF (numeros, cadenas, nombres y operadores)."""
    i = 0
    n = len(datos)
    delimitadores = b" \t\r\n\f\x00()<>[]{}/%"
    while i < n:
        b = datos[i]
        if b in b" \t\r\n\f\x00":
            i += 1
        elif b == 0x25:  # comentario %
            fin = datos.find(b"\n", i)
            i = n if fin < 0 else fin + 1
        elif b == 0x28:  # cadena literal (...)
            texto, i = pdf._literal(datos, i)
            yield ("str", texto)
        elif b == 0x3C:  # <hex> o <<diccionario>>
            if datos[i:i + 2] == b"<<":
                fin = datos.find(b">>", i + 2)
                i = n if fin < 0 else fin + 2
            else:
                fin = datos.find(b">", i + 1)
                if fin < 0:
                    break
                crudo = re.sub(rb"\s", b"", datos[i + 1:fin])
                yield ("str", pdf._hexadecimal(crudo))
                i = fin + 1
        elif b == 0x3E:  # >
            i += 2 if datos[i:i + 2] == b">>" else 1
        elif b == 0x5B:  # [
            yield ("[", "[")
            i += 1
        elif b == 0x5D:  # ]
            yield ("]", "]")
            i += 1
        elif b == 0x2F:  # /Nombre
            j = i + 1
            while j < n and datos[j] not in delimitadores:
                j += 1
            yield ("name", datos[i + 1:j].decode("latin-1"))
            i = j
        elif b in b"+-." or 0x30 <= b <= 0x39:
            coincidencia = RE_NUMERO.match(datos, i)
            if coincidencia:
                yield ("num", float(coincidencia.group(0)))
                i = coincidencia.end()
            else:
                i += 1
        elif b == 0x27:  # '
            yield ("op", "'")
            i += 1
        elif b == 0x22:  # "
            yield ("op", '"')
            i += 1
        elif b == 0x2A:  # *
            yield ("op", "*")
            i += 1
        else:
            j = i
            while j < n and datos[j] not in delimitadores and datos[j] not in b"'\"":
                j += 1
            if j == i:
                i += 1
                continue
            yield ("op", datos[i:j].decode("latin-1"))
            i = j


def _traducir_linea(tlm: list[float], tx: float, ty: float) -> list[float]:
    a, b, c, d, e, f = tlm
    return [a, b, c, d, tx * a + ty * c + e, tx * b + ty * d + f]


def _runs_de_flujo(datos: bytes) -> list[dict]:
    """Extrae fragmentos (x, y, texto, tamano) de un flujo de contenido."""
    runs: list[dict] = []
    pila: list[tuple[str, object]] = []
    tm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    tlm = tm[:]
    leading = 0.0
    tamano = 10.0
    en_texto = False
    arreglo: list[tuple[str, object]] | None = None

    def agregar(texto: str) -> None:
        limpio = " ".join(str(texto).split())
        if not limpio or not en_texto:
            return
        runs.append({"x": round(tm[4], 2), "y": round(tm[5], 2), "texto": limpio, "tamano": tamano})

    for tipo_token, valor in _tokens(datos):
        if tipo_token == "[":
            arreglo = []
            continue
        if tipo_token == "]":
            pila.append(("array", arreglo or []))
            arreglo = None
            continue
        if arreglo is not None:
            arreglo.append((tipo_token, valor))
            continue
        if tipo_token != "op":
            pila.append((tipo_token, valor))
            continue
        operador = valor
        if operador == "BT":
            tm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
            tlm = tm[:]
            en_texto = True
        elif operador == "ET":
            en_texto = False
        elif operador == "Tf":
            if pila and pila[-1][0] == "num":
                tamano = abs(float(pila[-1][1])) or 10.0
        elif operador == "TL":
            if pila and pila[-1][0] == "num":
                leading = float(pila[-1][1])
        elif operador in ("Td", "TD"):
            if len(pila) >= 2 and pila[-1][0] == "num" and pila[-2][0] == "num":
                tx, ty = float(pila[-2][1]), float(pila[-1][1])
                tlm = _traducir_linea(tlm, tx, ty)
                tm = tlm[:]
                if operador == "TD":
                    leading = -ty
        elif operador == "Tm":
            if len(pila) >= 6 and all(parte[0] == "num" for parte in pila[-6:]):
                tm = [float(parte[1]) for parte in pila[-6:]]
                tlm = tm[:]
        elif operador == "T*":
            tlm = _traducir_linea(tlm, 0.0, -leading)
            tm = tlm[:]
        elif operador in ("Tj", "'", '"'):
            if operador in ("'", '"'):
                tlm = _traducir_linea(tlm, 0.0, -leading)
                tm = tlm[:]
            if pila and pila[-1][0] == "str":
                agregar(str(pila[-1][1]))
        elif operador == "TJ":
            if pila and pila[-1][0] == "array":
                partes: list[str] = []
                for tipo_parte, valor_parte in pila[-1][1]:  # type: ignore[union-attr]
                    if tipo_parte == "str":
                        partes.append(str(valor_parte))
                    elif tipo_parte == "num" and float(valor_parte) < -120:
                        partes.append(" ")
                agregar("".join(partes))
        pila.clear()
    return _expandir_runs(runs)


def _expandir_runs(runs: list[dict]) -> list[dict]:
    """Si un mismo fragmento trae varias columnas separadas por 2+ espacios, las separa."""
    salida: list[dict] = []
    for run in runs:
        texto = run["texto"]
        partes = [p for p in RE_ESPACIOS_DOBLES.split(texto) if p.strip()]
        if len(partes) <= 1:
            salida.append(run)
            continue
        ancho = max(1.0, run["tamano"] * 0.5)
        posicion = 0
        for parte in partes:
            indice = texto.find(parte, posicion)
            if indice < 0:
                indice = posicion
            salida.append({**run, "x": round(run["x"] + indice * ancho, 2), "texto": " ".join(parte.split())})
            posicion = indice + len(parte)
    return [r for r in salida if r["texto"]]


def _lineas_de_runs(runs: list[dict]) -> list[dict]:
    ordenados = sorted(runs, key=lambda r: (-r["y"], r["x"]))
    lineas: list[dict] = []
    for run in ordenados:
        if lineas and abs(lineas[-1]["y"] - run["y"]) <= max(2.0, run["tamano"] * 0.35):
            lineas[-1]["runs"].append(run)
        else:
            lineas.append({"y": run["y"], "runs": [run]})
    for linea in lineas:
        linea["runs"].sort(key=lambda r: r["x"])
    return lineas


def _columnas_de_cabecera(linea: dict) -> list[dict] | None:
    encontradas: dict[str, dict] = {}
    for run in linea["runs"]:
        campo = INDICE_ALIAS_BANCO.get(normalizar(run["texto"]))
        if campo and campo not in encontradas:
            ancho = max(1, len(run["texto"])) * run["tamano"] * 0.5
            encontradas[campo] = {
                "campo": campo, "x": run["x"], "texto": run["texto"],
                "centro": run["x"] + ancho / 2,
            }
    if "fecha" not in encontradas:
        return None
    if not (("cargo" in encontradas and "abono" in encontradas) or "monto" in encontradas):
        return None
    return sorted(encontradas.values(), key=lambda c: c["x"])


def _asignar_columnas(linea: dict, columnas: list[dict]) -> dict[str, str]:
    celdas: dict[str, list[tuple[float, str]]] = {}
    for run in linea["runs"]:
        ancho = max(1, len(run["texto"])) * run["tamano"] * 0.5
        centro = run["x"] + ancho / 2
        columna = min(columnas, key=lambda c: abs(c["centro"] - centro))
        celdas.setdefault(columna["campo"], []).append((run["x"], run["texto"]))
    return {
        campo: " ".join(texto for _, texto in sorted(partes, key=lambda p: p[0]))
        for campo, partes in celdas.items()
    }


def _parece_fecha(texto: str) -> bool:
    return bool(RE_FECHA_CORTA.search(texto or "") or RE_FECHA_ISO.search(texto or ""))


def leer_hojas_pdf(datos: bytes) -> list[Hoja]:
    """Convierte las tablas reconocidas de un PDF en hojas con columnas por posicion."""
    if not datos or datos[:5] != b"%PDF-":
        raise ErrorPdf("El archivo no es un PDF válido.")
    paginas: list[list[dict]] = []
    for cabecera, crudo in pdf._flujos(datos):
        contenido = pdf._descomprimir(cabecera, crudo)
        if not contenido:
            continue
        if b"BT" not in contenido and b"Tj" not in contenido and b"TJ" not in contenido:
            continue
        runs = _runs_de_flujo(contenido)
        if runs:
            paginas.append(runs)
    if not paginas:
        raise ErrorPdf(
            "El PDF no tiene una capa de texto legible (parece un escaneo o usa fuentes no interpretables). "
            "Descarga el estado de cuenta en Excel o CSV desde tu banca en línea."
        )

    filas: list[dict[int, str]] = []
    numeros: list[int] = []
    columnas: list[dict] | None = None
    fila_cabecera_vista = False
    for runs in paginas:
        for linea in _lineas_de_runs(runs):
            cabecera = _columnas_de_cabecera(linea)
            if cabecera is not None:
                columnas = cabecera
                if not fila_cabecera_vista:
                    fila_cabecera_vista = True
                    filas.append({
                        indice: columna["texto"]
                        for indice, columna in enumerate(columnas)
                    })
                    numeros.append(len(filas))
                continue
            if columnas is None:
                continue
            celdas = _asignar_columnas(linea, columnas)
            texto_fila = " ".join(celdas.values())
            if not texto_fila.strip():
                continue
            fecha = celdas.get("fecha", "")
            importes = any(celdas.get(c) for c in ("cargo", "abono", "monto", "saldo"))
            es_saldo = "saldo" in normalizar(texto_fila)
            if not (_parece_fecha(fecha) or (es_saldo and importes)):
                continue
            indice_por_campo = {columna["campo"]: indice for indice, columna in enumerate(columnas)}
            fila = {indice_por_campo[campo]: texto for campo, texto in celdas.items() if campo in indice_por_campo}
            filas.append(fila)
            numeros.append(len(filas))

    if not fila_cabecera_vista or len(filas) < 2:
        raise ErrorPdf(
            "No se reconoció una tabla de movimientos en el PDF (encabezados de fecha y cargo/abono o monto en columnas separadas). "
            "Descarga el estado de cuenta en Excel o CSV o guarda un mapeo de columnas para la cuenta."
        )
    return [Hoja(nombre="PDF", filas=filas, numeros=numeros)]
