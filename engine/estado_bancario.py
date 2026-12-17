"""Lectura de estados de cuenta bancarios (Excel .xlsx, CSV o PDF con texto), sin base de datos.

Reconoce las columnas por su encabezado (fecha, descripción, referencia, cargo,
abono, saldo; o bien monto + tipo) o con un mapeo guardado por cuenta, normaliza
cada movimiento y verifica la cadena de saldos al centavo.

Reglas de lectura:

- **Formatos**: .xlsx, CSV (cualquier separador común, UTF-8 o Windows-1252) y
  PDF con capa de texto y tabla de columnas reconocible. Un PDF escaneado, sin
  capa de texto o con la tabla como texto corrido se rechaza con un mensaje que
  dice qué hacer; un .xls antiguo también se rechaza.
- **Fecha**: ISO, dd/mm/aaaa (o mm/dd/aaaa con ``formato_fecha: "mdy"``), mes en
  letra y número de serie de Excel.
- **Importes**: formato mexicano ($1,234.56), europeo (1.234,56), paréntesis o
  menos final. En columnas de cargo/abono el signo se ignora y el tipo lo da la
  columna; en una sola columna de monto el tipo lo da la columna tipo (o el
  signo si el mapeo no trae tipo). Un texto que no es importe en una fila con
  fecha se reporta como fila ignorada con su motivo.
- **Filas de saldo**: una fila sin cargo ni abono cuya descripción dice "saldo
  anterior" o similar se toma como saldo inicial; "saldo final" o similar como
  saldo final declarado. No se convierten en movimientos.
- **Cuadre de saldo**: con saldo legible en todos los movimientos se verifica
  ``saldo anterior + abono - cargo = saldo`` fila por fila. Si se ignoró alguna
  fila con importe o fecha dudosa, la cadena se marca como no verificable.
- **Huella**: cada movimiento lleva un sha256 de sus datos (con un contador de
  ocurrencia para filas idénticas), para no duplicarlo al reimportar.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import tabular
from dinero import q
from tabular import EPOCA_EXCEL, Hoja, normalizar

CENTAVO = Decimal("0.01")

# Días que se permite entre la fecha del documento y la del banco.
VENTANA_FACTURA_PUE = (15, 3)  # documento hasta 15 días antes; hasta 3 días después
VENTANA_REP = (10, 2)
DIAS_PARA_PARECIDOS = 15


class ErrorBanco(ValueError):
    """El estado de cuenta o la operación bancaria no son válidos."""


class NoEncontrado(ErrorBanco):
    """La cuenta, el movimiento o el objetivo no existen en la empresa."""


class ConflictoBanco(ErrorBanco):
    """La operación choca con el estado actual (duplicado, ya conciliado, etc.)."""


# ---------------------------------------------------------------------------
# Lectura del estado de cuenta (sin base de datos)
# ---------------------------------------------------------------------------

ALIAS_BANCO: dict[str, tuple[str, ...]] = {
    "fecha": (
        "fecha", "fecha de operacion", "fecha operacion", "fecha de aplicacion",
        "fecha aplicacion", "fecha del movimiento", "fecha movimiento",
        "fecha transaccion", "fecha de transaccion", "fecha del deposito",
        "fecha de liquidacion", "fecha liquidacion", "fecha de emision",
        "date", "dia", "fecha de cargo", "fecha de abono",
    ),
    "fecha_valor": ("fecha valor", "fecha de valor", "value date", "fecha valoracion"),
    "descripcion": (
        "descripcion", "concepto", "detalle", "descripcion del movimiento",
        "concepto del movimiento", "descripcion de la operacion",
        "descripcion de la transaccion", "movimiento", "operacion",
        "description", "narrativa", "leyenda", "descripcion de la transaccion",
        "detalle del movimiento", "concepto de pago",
    ),
    "referencia": (
        "referencia", "referencia bancaria", "numero de referencia", "no referencia",
        "no de referencia", "referencia numerica", "autorizacion",
        "numero de autorizacion", "no de autorizacion", "folio", "clave de rastreo",
        "rastreo", "reference", "id transaccion", "numero de operacion",
        "no de operacion", "referencia spei", "folio de operacion",
    ),
    "cargo": (
        "cargo", "cargos", "retiro", "retiros", "debito", "debitos", "monto cargo",
        "importe cargo", "monto de cargo", "importe de cargo", "cargo mxn",
        "withdrawal", "withdrawals", "retiro mxn",
    ),
    "abono": (
        "abono", "abonos", "deposito", "depositos", "credito", "creditos",
        "monto abono", "importe abono", "monto de abono", "importe de abono",
        "abono mxn", "deposit", "deposits", "deposito mxn",
    ),
    "monto": (
        "monto", "importe", "monto transaccion", "importe transaccion",
        "monto de la operacion", "importe de la operacion", "monto del movimiento",
        "importe del movimiento", "amount", "monto mxn", "importe mxn",
    ),
    "tipo": (
        "tipo", "tipo de movimiento", "tipo movimiento", "tipo de operacion",
        "tipo operacion", "tipo de transaccion", "tipo transaccion", "naturaleza",
        "cargo abono", "cargo o abono", "d c", "dc", "tipo de cargo abono",
        "type", "debito credito", "credito debito",
    ),
    "saldo": (
        "saldo", "saldo al corte", "saldo final", "saldo despues", "saldo resultante",
        "saldo parcial", "balance", "saldo mxn", "saldo despues del movimiento",
        "saldo al cierre", "saldo corriente", "saldo operacion",
    ),
}

CAMPOS_BANCO = tuple(ALIAS_BANCO)
INDICE_ALIAS_BANCO: dict[str, str] = {
    alias: campo for campo, alias in ALIAS_BANCO.items() for alias in alias
}

TIPOS_CARGO = {"cargo", "cargos", "retiro", "retiros", "debito", "debitos", "d", "dr", "db", "-", "withdrawal", "debit", "out"}
TIPOS_ABONO = {"abono", "abonos", "deposito", "depositos", "credito", "creditos", "c", "cr", "+", "deposit", "credit", "in", "depositos en efectivo"}

MESES = {
    "ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "may": 5,
    "jun": 6, "jul": 7, "ago": 8, "aug": 8, "sep": 9, "sept": 9, "oct": 10,
    "nov": 11, "dic": 12, "dec": 12,
}

_PALABRAS_SALDO_INICIAL = (
    "saldo anterior", "saldo inicial", "saldo de apertura", "saldo al inicio",
    "saldo apertura", "saldo periodo anterior", "previous balance",
    "opening balance", "beginning balance", "saldo inicial del periodo",
)
_PALABRAS_SALDO_FINAL = (
    "saldo final", "saldo al corte", "saldo actual", "saldo de cierre",
    "saldo al cierre", "saldo final del periodo", "closing balance",
    "ending balance", "final balance", "saldo al final",
)


def _centavos(valor) -> int:
    return int((q(Decimal(valor)) * 100).to_integral_value())


def _fmt(centavos: int) -> str:
    return format((Decimal(centavos) / Decimal(100)).quantize(CENTAVO), "f")


def _texto_plano(texto) -> str:
    return " ".join(str(texto or "").split())


def _intervalo_mes(anio: int, mes: int) -> tuple[date, date]:
    if not (2000 <= anio <= 2100) or not (1 <= mes <= 12):
        raise ErrorBanco("El periodo debe ser un año entre 2000 y 2100 y un mes entre 1 y 12.")
    inicio = date(anio, mes, 1)
    siguiente = date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1)
    return inicio, siguiente - timedelta(days=1)


# --- mapeo de columnas ------------------------------------------------------

def normalizar_mapeo_banco(config: object) -> dict:
    """Valida el mapeo de columnas de un estado de cuenta.

    Forma: ``{"hoja": optional, "fila_cabecera": optional, "formato_fecha":
    "dmy"|"mdy", "columnas": {"fecha": "Fecha", "cargo": "Cargo", ...}}``.
    Los títulos se comparan sin acentos, mayúsculas ni signos.
    """
    if not isinstance(config, dict):
        raise ErrorBanco("El mapeo debe ser un objeto JSON.")
    columnas = config.get("columnas")
    if not isinstance(columnas, dict) or not columnas:
        raise ErrorBanco("El mapeo no tiene columnas.")
    if len(columnas) > 20:
        raise ErrorBanco("El mapeo tiene demasiadas columnas.")
    limpias: dict[str, str] = {}
    for campo, origen in columnas.items():
        if campo not in ALIAS_BANCO:
            raise ErrorBanco(
                f"Campo desconocido en el mapeo bancario: {campo!r}. "
                f"Válidos: {', '.join(CAMPOS_BANCO)}."
            )
        if not isinstance(origen, str) or not origen.strip():
            raise ErrorBanco(f"La columna para {campo!r} está vacía.")
        limpias[campo] = origen.strip()[:120]
    if "fecha" not in limpias:
        raise ErrorBanco("El mapeo debe indicar la columna de fecha.")
    if not (("cargo" in limpias and "abono" in limpias) or "monto" in limpias):
        raise ErrorBanco("El mapeo debe indicar cargo y abono, o bien una columna de monto.")
    if "tipo" in limpias and "monto" not in limpias:
        raise ErrorBanco("La columna tipo solo aplica cuando el mapeo usa una columna de monto.")
    vistos: dict[str, str] = {}
    for campo, origen in limpias.items():
        clave = normalizar(origen)
        if clave in vistos:
            raise ErrorBanco(f"Los campos {vistos[clave]!r} y {campo!r} apuntan a la misma columna.")
        vistos[clave] = campo

    hoja = config.get("hoja")
    if hoja is not None:
        if not isinstance(hoja, str) or not hoja.strip():
            raise ErrorBanco("El nombre de la hoja debe ser texto.")
        hoja = hoja.strip()[:120]
    fila_cabecera = config.get("fila_cabecera")
    if fila_cabecera is not None:
        if isinstance(fila_cabecera, bool) or not isinstance(fila_cabecera, int) or not (1 <= fila_cabecera <= tabular.MAXIMO_FILAS):
            raise ErrorBanco("La fila de cabecera debe ser un número entero positivo.")
    formato = config.get("formato_fecha", "dmy")
    if formato not in ("dmy", "mdy"):
        raise ErrorBanco("formato_fecha debe ser 'dmy' (día/mes/año) o 'mdy' (mes/día/año).")
    return {"hoja": hoja, "fila_cabecera": fila_cabecera, "formato_fecha": formato, "columnas": limpias}


def _columnas_por_alias(fila: dict[int, str]) -> dict[str, int]:
    columnas: dict[str, int] = {}
    for columna, valor in sorted(fila.items()):
        campo = INDICE_ALIAS_BANCO.get(normalizar(valor))
        if campo and campo not in columnas:
            columnas[campo] = columna
    return columnas


def _disposicion_valida(columnas: dict[str, int], estricta: bool = True) -> bool:
    if "fecha" not in columnas:
        return False
    if "cargo" in columnas and "abono" in columnas:
        return True
    if "monto" in columnas and ("tipo" in columnas or not estricta):
        return True
    return False


def _mapear_fila_banco(fila: dict[int, str], esperadas: dict[str, str]) -> tuple[dict[str, int], list[str]]:
    por_titulo: dict[str, tuple[int, str]] = {}
    for columna, valor in sorted(fila.items()):
        etiqueta = normalizar(valor)
        if etiqueta and etiqueta not in por_titulo:
            por_titulo[etiqueta] = (columna, _texto_plano(valor))
    columnas: dict[str, int] = {}
    faltantes: list[str] = []
    for campo, origen in esperadas.items():
        par = por_titulo.get(normalizar(origen))
        if par is None:
            faltantes.append(origen)
        else:
            columnas[campo] = par[0]
    return columnas, faltantes


def _detectar_con_mapeo(hojas: list[Hoja], mapeo: object) -> tuple[str, int, dict[str, int], dict[str, str], str]:
    reglas = normalizar_mapeo_banco(mapeo)
    hojas_validas = hojas
    if reglas["hoja"]:
        buscada = normalizar(reglas["hoja"])
        hojas_validas = [h for h in hojas if normalizar(h.nombre) == buscada]
        if not hojas_validas:
            disponibles = ", ".join(h.nombre for h in hojas) or "ninguna"
            raise ErrorBanco(
                f"No existe la hoja {reglas['hoja']!r} en el archivo; hojas disponibles: {disponibles}."
            )
    problemas: list[str] = []
    for hoja in hojas_validas:
        if reglas["fila_cabecera"] is not None:
            objetivo = reglas["fila_cabecera"]
            pares = [
                (indice, fila)
                for indice, fila in enumerate(hoja.filas)
                if hoja.numeros[indice] == objetivo
            ]
            if not pares:
                problemas.append(f"la fila {objetivo} de la hoja {hoja.nombre!r} está vacía o no existe")
                continue
        else:
            pares = list(enumerate(hoja.filas[:50]))
        for indice, fila in pares:
            columnas, faltantes = _mapear_fila_banco(fila, reglas["columnas"])
            if not faltantes:
                titulos = {campo: _texto_plano(fila.get(col, "")) for campo, col in columnas.items()}
                return hoja.nombre, indice, columnas, titulos, reglas["formato_fecha"]
            problemas.append(
                f"hoja {hoja.nombre!r} fila {hoja.numeros[indice]}: faltan columnas {', '.join(repr(x) for x in faltantes)}"
            )
    detalle = problemas[0] if problemas else "no se encontró la fila de cabecera"
    raise ErrorBanco(f"El mapeo no coincide con el archivo ({detalle}).")


def _detectar_sin_mapeo(hojas: list[Hoja]) -> tuple[str, int, dict[str, int], dict[str, str], str]:
    mejor: tuple[int, Hoja, int, dict[str, int]] | None = None
    for hoja in hojas:
        for indice, fila in enumerate(hoja.filas[:40]):
            columnas = _columnas_por_alias(fila)
            if not _disposicion_valida(columnas):
                continue
            puntaje = len(columnas) + (2 if "descripcion" in columnas else 0) + (1 if "saldo" in columnas else 0)
            if mejor is None or puntaje > mejor[0]:
                mejor = (puntaje, hoja, indice, columnas)
    if mejor is None:
        raise ErrorBanco(
            "No se reconoció una fila de encabezados con fecha y cargo/abono (o monto y tipo). "
            "Revisa que el archivo sea el estado de cuenta en Excel o CSV, o guarda un mapeo de columnas para la cuenta."
        )
    _, hoja, indice, columnas = mejor
    titulos = {campo: _texto_plano(hoja.filas[indice].get(col, "")) for campo, col in columnas.items()}
    return hoja.nombre, indice, columnas, titulos, "dmy"


# --- fecha, importes y filas ------------------------------------------------

def _fecha_banco(texto, formato: str = "dmy") -> date | None:
    t = _texto_plano(texto)
    if not t:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", t):
        serial = int(float(t))
        if 20000 <= serial <= 80000:
            return EPOCA_EXCEL + timedelta(days=serial)
        return None
    coincidencia = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if coincidencia:
        try:
            return date(int(coincidencia.group(1)), int(coincidencia.group(2)), int(coincidencia.group(3)))
        except ValueError:
            return None
    coincidencia = re.search(r"(\d{1,2})[\s/\-.]*([A-Za-zÁÉÍÓÚÜáéíóúü]{3,})[\s/\-.,]*(\d{2,4})", t)
    if coincidencia:
        clave = normalizar(coincidencia.group(2))
        mes = MESES.get(clave[:4]) or MESES.get(clave[:3])
        if mes:
            anio = int(coincidencia.group(3))
            if anio < 100:
                anio += 2000
            try:
                return date(anio, mes, int(coincidencia.group(1)))
            except ValueError:
                return None
    coincidencia = re.search(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", t)
    if coincidencia:
        primero, segundo = int(coincidencia.group(1)), int(coincidencia.group(2))
        anio = int(coincidencia.group(3))
        if anio < 100:
            anio += 2000
        dia, mes = (primero, segundo) if formato == "dmy" else (segundo, primero)
        try:
            return date(anio, mes, dia)
        except ValueError:
            return None
    return None


def _numero_banco(texto) -> Decimal | None:
    t = _texto_plano(texto)
    if not t:
        return None
    negativo = (t.startswith("(") and t.endswith(")")) or t.endswith("-")
    base = t.rstrip("-").strip()
    valor = tabular.numero(base)
    if valor is None:
        return None
    if negativo and valor > 0:
        valor = -valor
    return valor


def _normalizar_tipo(texto) -> str | None:
    clave = normalizar(texto)
    if not clave:
        return None
    if clave in TIPOS_CARGO:
        return "cargo"
    if clave in TIPOS_ABONO:
        return "abono"
    return "?"


def _es_saldo_inicial(descripcion: str) -> bool:
    d = normalizar(descripcion)
    return any(frase in d for frase in _PALABRAS_SALDO_INICIAL)


def _es_saldo_final(descripcion: str) -> bool:
    d = normalizar(descripcion)
    return any(frase in d for frase in _PALABRAS_SALDO_FINAL)


def _cuadrar_saldos(movimientos: list[dict], saldo_inicial_detectado: Decimal | None, saldo_final_detectado: Decimal | None) -> dict:
    """Verifica la cadena de saldos del estado de cuenta, al centavo."""
    if not movimientos:
        return {"verificable": False, "cuadra": None, "motivo": "El archivo no tiene movimientos."}
    sin_saldo = [m for m in movimientos if m["saldo"] is None]
    if sin_saldo:
        return {
            "verificable": False, "cuadra": None,
            "motivo": f"{len(sin_saldo)} movimiento(s) no traen saldo legible; no se puede verificar la cadena de saldos.",
        }
    deltas = [
        _centavos(m["importe"]) if m["tipo"] == "abono" else -_centavos(m["importe"])
        for m in movimientos
    ]
    saldos = [_centavos(m["saldo"]) for m in movimientos]
    if saldo_inicial_detectado is not None:
        inicial = _centavos(saldo_inicial_detectado)
        origen_inicial = "archivo"
    else:
        inicial = saldos[0] - deltas[0]
        origen_inicial = "calculado"
    diferencias: list[dict] = []
    anterior = inicial
    for movimiento, delta, saldo in zip(movimientos, deltas, saldos):
        esperado = anterior + delta
        if esperado != saldo and len(diferencias) < 50:
            diferencias.append({
                "fila": movimiento["fila"],
                "fecha": movimiento["fecha"].isoformat(),
                "saldo_esperado": _fmt(esperado),
                "saldo_encontrado": _fmt(saldo),
                "diferencia": _fmt(saldo - esperado),
            })
        anterior = saldo
    total_abonos = sum(d for d in deltas if d > 0)
    total_cargos = -sum(d for d in deltas if d < 0)
    esperado_final = inicial + sum(deltas)
    if saldo_final_detectado is not None and _centavos(saldo_final_detectado) != saldos[-1]:
        if len(diferencias) < 50:
            diferencias.append({
                "fila": None,
                "fecha": movimientos[-1]["fecha"].isoformat(),
                "saldo_esperado": _fmt(_centavos(saldo_final_detectado)),
                "saldo_encontrado": _fmt(saldos[-1]),
                "diferencia": _fmt(saldos[-1] - _centavos(saldo_final_detectado)),
                "motivo": "El saldo final del archivo no coincide con el saldo del último movimiento.",
            })
    return {
        "verificable": True,
        "cuadra": len(diferencias) == 0,
        "saldo_inicial": _fmt(inicial),
        "saldo_inicial_origen": origen_inicial,
        "saldo_final": _fmt(saldos[-1]),
        "saldo_final_esperado": _fmt(esperado_final),
        "total_abonos": _fmt(total_abonos),
        "total_cargos": _fmt(total_cargos),
        "diferencias": diferencias,
    }


def _interpretar_hoja(
    hoja: Hoja, indice_cabecera: int, columnas: dict[str, int], titulos: dict[str, str], formato_fecha: str
) -> dict:
    if "cargo" in columnas and "abono" in columnas:
        disposicion = "cargo_abono"
    elif "monto" in columnas:
        disposicion = "monto_tipo" if "tipo" in columnas else "monto_signo"
    else:  # pragma: no cover - lo impide la detección
        raise ErrorBanco("El archivo no tiene columnas de cargo/abono ni de monto.")

    col_fecha = columnas["fecha"]
    col_fecha_valor = columnas.get("fecha_valor")
    col_descripcion = columnas.get("descripcion")
    col_referencia = columnas.get("referencia")
    col_saldo = columnas.get("saldo")
    col_cargo = columnas.get("cargo")
    col_abono = columnas.get("abono")
    col_monto = columnas.get("monto")
    col_tipo = columnas.get("tipo")

    movimientos: list[dict] = []
    ignoradas: list[dict] = []
    ignoradas_total = 0
    leidas = 0
    omitidas = 0
    saldo_inicial: Decimal | None = None
    saldo_final_declarado: Decimal | None = None
    ocurrencias: dict[str, int] = {}

    def ignorar(fila_numero: int, motivo: str, fila: dict[int, str]) -> None:
        nonlocal ignoradas_total
        ignoradas_total += 1
        if len(ignoradas) < 50:
            texto = " | ".join(_texto_plano(v) for _, v in sorted(fila.items()))[:200]
            ignoradas.append({"fila": fila_numero, "motivo": motivo, "texto": texto})

    for posicion in range(indice_cabecera + 1, len(hoja.filas)):
        fila = hoja.filas[posicion]
        numero = hoja.numeros[posicion] if posicion < len(hoja.numeros) else posicion + 1
        leidas += 1
        descripcion = _texto_plano(fila.get(col_descripcion, ""))[:500] if col_descripcion else ""
        referencia = _texto_plano(fila.get(col_referencia, ""))[:120] if col_referencia else ""
        saldo = _numero_banco(fila.get(col_saldo)) if col_saldo else None
        if saldo is not None:
            saldo = saldo.quantize(CENTAVO)

        tipo: str | None = None
        importe: Decimal | None = None
        problema: str | None = None

        if disposicion == "cargo_abono":
            valor_cargo = _numero_banco(fila.get(col_cargo))
            valor_abono = _numero_banco(fila.get(col_abono))
            if valor_cargo is not None and valor_cargo != 0:
                tipo, importe = "cargo", abs(valor_cargo)
            if valor_abono is not None and valor_abono != 0:
                if tipo is not None:
                    problema = "la fila trae cargo y abono al mismo tiempo"
                else:
                    tipo, importe = "abono", abs(valor_abono)
            if importe is None and problema is None:
                # Fila sin importe: puede ser el saldo anterior/final u otro renglón de texto.
                if _es_saldo_inicial(descripcion) and saldo is not None and saldo_inicial is None:
                    saldo_inicial = saldo
                elif _es_saldo_final(descripcion) and saldo is not None:
                    saldo_final_declarado = saldo
                else:
                    omitidas += 1
                continue
        else:
            valor = _numero_banco(fila.get(col_monto))
            if valor is None or valor == 0:
                if valor is None and _texto_plano(fila.get(col_monto)) not in ("", "-", "--", "N/A", "n/a", "NA"):
                    # Texto que no se pudo leer como importe; solo importa si la fila parece un movimiento.
                    if _fecha_banco(fila.get(col_fecha), formato_fecha) is not None:
                        ignorar(numero, "importe no reconocido", fila)
                    else:
                        omitidas += 1
                    continue
                if _es_saldo_inicial(descripcion) and saldo is not None and saldo_inicial is None:
                    saldo_inicial = saldo
                elif _es_saldo_final(descripcion) and saldo is not None:
                    saldo_final_declarado = saldo
                else:
                    omitidas += 1
                continue
            if disposicion == "monto_tipo":
                etiqueta_tipo = _texto_plano(fila.get(col_tipo, ""))
                tipo = _normalizar_tipo(etiqueta_tipo)
                if tipo is None:
                    tipo = "cargo" if valor < 0 else "abono"
                elif tipo == "?":
                    ignorar(numero, f"tipo de movimiento no reconocido: {etiqueta_tipo[:40]}", fila)
                    continue
            else:
                tipo = "cargo" if valor < 0 else "abono"
            importe = abs(valor)

        if problema is not None:
            ignorar(numero, problema, fila)
            continue
        if importe is None or tipo is None or importe <= 0:  # pragma: no cover - cubierto arriba
            omitidas += 1
            continue
        importe = importe.quantize(CENTAVO)
        fecha = _fecha_banco(fila.get(col_fecha), formato_fecha)
        if fecha is None:
            ignorar(numero, f"fecha no reconocida: {_texto_plano(fila.get(col_fecha, ''))[:40]}", fila)
            continue
        fecha_valor = _fecha_banco(fila.get(col_fecha_valor), formato_fecha) if col_fecha_valor else None

        base = "|".join([
            fecha.isoformat(), tipo, format(importe, "f"),
            " ".join(descripcion.upper().split()),
            " ".join(referencia.upper().split()),
            "" if saldo is None else format(saldo, "f"),
        ])
        ocurrencias[base] = ocurrencias.get(base, 0) + 1
        huella = hashlib.sha256(f"{base}#{ocurrencias[base]}".encode("utf-8")).hexdigest()
        movimientos.append({
            "fila": numero,
            "fecha": fecha,
            "fecha_valor": fecha_valor,
            "tipo": tipo,
            "importe": importe,
            "descripcion": descripcion,
            "referencia": referencia,
            "saldo": saldo,
            "huella": huella,
        })

    if not movimientos:
        detalle = ""
        if ignoradas:
            detalle = f" Motivo de la primera fila ignorada: {ignoradas[0]['motivo']} (fila {ignoradas[0]['fila']})."
        raise ErrorBanco(
            "No se encontraron movimientos en el estado de cuenta. Revisa que el archivo tenga la tabla de movimientos "
            "y, si hace falta, guarda un mapeo de columnas para la cuenta." + detalle
        )

    total_abonos = sum((_centavos(m["importe"]) for m in movimientos if m["tipo"] == "abono"), 0)
    total_cargos = sum((_centavos(m["importe"]) for m in movimientos if m["tipo"] == "cargo"), 0)
    cuadre = _cuadrar_saldos(movimientos, saldo_inicial, saldo_final_declarado)
    if ignoradas_total > 0 and cuadre.get("verificable"):
        # Una fila ignorada con importe o fecha dudosa pudo mover el saldo: la cadena ya no es confiable.
        cuadre = {
            "verificable": False,
            "cuadra": None,
            "motivo": (
                f"Se ignoraron {ignoradas_total} fila(s) con importes o fechas no reconocidas; "
                "la cadena de saldos no se puede verificar completa."
            ),
        }
    fechas = [m["fecha"] for m in movimientos]
    saldo_final = movimientos[-1]["saldo"] if movimientos[-1]["saldo"] is not None else saldo_final_declarado
    return {
        "hoja": hoja.nombre,
        "fila_cabecera": hoja.numeros[indice_cabecera] if indice_cabecera < len(hoja.numeros) else indice_cabecera + 1,
        "disposicion": disposicion,
        "columnas": titulos,
        "formato_fecha": formato_fecha,
        "periodo_desde": min(fechas),
        "periodo_hasta": max(fechas),
        "saldo_inicial": saldo_inicial if saldo_inicial is not None else (
            Decimal(cuadre["saldo_inicial"]) if cuadre.get("verificable") else None
        ),
        "saldo_final": saldo_final,
        "total_abonos": Decimal(_fmt(total_abonos)),
        "total_cargos": Decimal(_fmt(total_cargos)),
        "filas_leidas": leidas,
        "filas_omitidas": omitidas,
        "filas_ignoradas": ignoradas,
        "filas_ignoradas_total": ignoradas_total,
        "cuadre_saldo": cuadre,
        "movimientos": movimientos,
    }


def leer_hojas_estado(datos: bytes) -> tuple[str, list[Hoja]]:
    """Devuelve ('xlsx'|'csv'|'pdf', hojas). Rechaza .xls con mensaje claro."""
    if not datos:
        raise ErrorBanco("El archivo está vacío.")
    if datos[:5] == b"%PDF-":
        try:
            from pdf_bancario import ErrorPdf, leer_hojas_pdf
        except ImportError as error:  # pragma: no cover - módulo siempre presente
            raise ErrorBanco("No se pudo cargar el lector de estados de cuenta en PDF.") from error
        try:
            return "pdf", leer_hojas_pdf(datos)
        except ErrorPdf as error:
            raise ErrorBanco(str(error)) from error
    if datos[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ErrorBanco("El archivo es un Excel antiguo (.xls); ábrelo y guárdalo como .xlsx o CSV.")
    if zipfile.is_zipfile(io.BytesIO(datos)):
        try:
            return "xlsx", tabular.leer_xlsx(datos)
        except ValueError as error:
            raise ErrorBanco(f"El archivo no se pudo leer como libro de Excel: {error}") from error
        except Exception as error:  # noqa: BLE001 - ZIP dañado o XML inesperado
            raise ErrorBanco("El archivo se parece a un ZIP pero no es un Excel válido.") from error
    try:
        hoja = tabular.leer_csv(datos)
    except ValueError as error:
        raise ErrorBanco(f"El archivo no se pudo leer como CSV: {error}") from error
    return "csv", [hoja]


def leer_estado_bancario(nombre: str, datos: bytes, mapeo: object | None = None) -> dict:
    """Lee un estado de cuenta (xlsx, csv o pdf con capa de texto) y devuelve movimientos normalizados.

    No toca la base de datos. ``mapeo`` es opcional; si falta se detectan las
    columnas por alias.
    """
    formato, hojas = leer_hojas_estado(datos)
    if mapeo is not None:
        hoja_nombre, indice, columnas, titulos, formato_fecha = _detectar_con_mapeo(hojas, mapeo)
    else:
        hoja_nombre, indice, columnas, titulos, formato_fecha = _detectar_sin_mapeo(hojas)
    hoja = next(h for h in hojas if h.nombre == hoja_nombre)
    resultado = _interpretar_hoja(hoja, indice, columnas, titulos, formato_fecha)
    resultado["formato"] = formato
    resultado["archivo"] = nombre
    return resultado


def vista_previa(resultado: dict, limite: int = 50) -> dict:
    """Versión JSON de un estado leído, sin guardar nada."""
    def fecha_o_none(valor):
        return valor.isoformat() if valor is not None else None

    return {
        "formato": resultado["formato"],
        "hoja": resultado["hoja"],
        "fila_cabecera": resultado["fila_cabecera"],
        "disposicion": resultado["disposicion"],
        "columnas": resultado["columnas"],
        "formato_fecha": resultado["formato_fecha"],
        "periodo_desde": resultado["periodo_desde"].isoformat(),
        "periodo_hasta": resultado["periodo_hasta"].isoformat(),
        "saldo_inicial": format(resultado["saldo_inicial"], "f") if resultado["saldo_inicial"] is not None else None,
        "saldo_final": format(resultado["saldo_final"], "f") if resultado["saldo_final"] is not None else None,
        "total_abonos": format(resultado["total_abonos"], "f"),
        "total_cargos": format(resultado["total_cargos"], "f"),
        "filas_leidas": resultado["filas_leidas"],
        "filas_omitidas": resultado["filas_omitidas"],
        "filas_ignoradas": resultado["filas_ignoradas"],
        "filas_ignoradas_total": resultado["filas_ignoradas_total"],
        "cuadre_saldo": resultado["cuadre_saldo"],
        "total_movimientos": len(resultado["movimientos"]),
        "movimientos": [
            {
                "fila": m["fila"],
                "fecha": m["fecha"].isoformat(),
                "fecha_valor": fecha_o_none(m["fecha_valor"]),
                "tipo": m["tipo"],
                "importe": format(m["importe"], "f"),
                "descripcion": m["descripcion"],
                "referencia": m["referencia"],
                "saldo": format(m["saldo"], "f") if m["saldo"] is not None else None,
            }
            for m in resultado["movimientos"][: max(0, limite)]
        ],
    }
