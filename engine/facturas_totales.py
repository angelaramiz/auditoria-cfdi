"""Reglas compartidas de estatus SAT y totales por grupo para H4-F2.

La bandeja de Facturas y la hoja plana de Monitoreo deben usar la misma
definición para mostrar, filtrar y sumar. Los importes sólo se suman en MXN
dentro de un mismo grupo (emitidas/recibidas/sin lado) y categoría; nunca se
presenta una cifra neta única que mezcle ingresos, notas de crédito y
canceladas. Cada categoría y lado se rotula por separado.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

GRUPOS = ("emitidas", "recibidas", "sin_lado")
CATEGORIAS = ("ingresos", "notas_credito", "otros_tipos", "canceladas", "no_encontradas")

ETIQUETAS_GRUPO = {
    "emitidas": "Emitidas por la empresa",
    "recibidas": "Recibidas por la empresa",
    "sin_lado": "Sin lado identificado",
}

ETIQUETAS_CATEGORIA = {
    "ingresos": "Ingresos (I)",
    "notas_credito": "Notas de crédito (E)",
    "otros_tipos": "Otros comprobantes",
    "canceladas": "Canceladas",
    "no_encontradas": "No encontradas",
}

ETIQUETAS_ESTATUS_SAT = {
    "sin_consultar": "Sin consultar",
    "vigente": "Vigente",
    "cancelada": "Cancelada",
    "no_encontrada": "No encontrada",
}

ETIQUETAS_LADO = {
    "emitidas": "Emitida",
    "recibidas": "Recibida",
    "sin_lado": "Sin lado",
}


def estatus_sat_visible(sat_consultado_en: Any, sat_estado: Any) -> str:
    """Estatus mostrado según la última consulta al SAT, nunca según el default local."""
    if not sat_consultado_en:
        return "sin_consultar"
    estado = str(sat_estado or "").strip().lower()
    if estado == "vigente":
        return "vigente"
    if estado in ("cancelado", "cancelada"):
        return "cancelada"
    if estado in ("no_encontrado", "no_encontrada"):
        return "no_encontrada"
    return "sin_consultar"


def lado_factura(empresa_rfc: Any, rfc_emisor: Any, rfc_receptor: Any) -> str:
    empresa = str(empresa_rfc or "").strip().upper()
    emisor = str(rfc_emisor or "").strip().upper()
    receptor = str(rfc_receptor or "").strip().upper()
    if empresa and emisor == empresa and receptor != empresa:
        return "emitidas"
    if empresa and receptor == empresa and emisor != empresa:
        return "recibidas"
    return "sin_lado"


def categoria_factura(tipo: Any, estatus_visible: str) -> str:
    if estatus_visible == "cancelada":
        return "canceladas"
    if estatus_visible == "no_encontrada":
        return "no_encontradas"
    letra = str(tipo or "").strip().upper()
    if letra == "I":
        return "ingresos"
    if letra == "E":
        return "notas_credito"
    return "otros_tipos"


def _decimal(valor: Any) -> Decimal:
    try:
        return Decimal(str(valor if valor is not None else "0"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _texto_importe(valor: Decimal) -> str:
    return f"{valor.quantize(Decimal('0.01')):.2f}"


def _vacio_categoria() -> dict[str, Any]:
    return {
        "facturas": 0,
        "facturas_mxn": 0,
        "facturas_otra_moneda": 0,
        "importe_mxn": "0.00",
    }


def _vacio_grupo() -> dict[str, Any]:
    return {
        "facturas": 0,
        "facturas_mxn": 0,
        "facturas_otra_moneda": 0,
        "por_moneda": {},
        "categorias": {categoria: _vacio_categoria() for categoria in CATEGORIAS},
    }


def acumular_totales(filas: Iterable[dict[str, Any]], empresa_rfc: Any) -> dict[str, Any]:
    """Acumula conteos y sumas MXN por lado, categoría, estatus y moneda."""
    grupos: dict[str, dict[str, Any]] = {grupo: _vacio_grupo() for grupo in GRUPOS}
    importes: dict[tuple[str, str], Decimal] = {(grupo, categoria): Decimal("0") for grupo in GRUPOS for categoria in CATEGORIAS}
    por_estatus: dict[str, int] = {clave: 0 for clave in ETIQUETAS_ESTATUS_SAT}
    por_tipo: dict[str, int] = {}
    por_moneda: dict[str, int] = {}
    total_facturas = 0

    for fila in filas:
        total_facturas += 1
        estatus = str(fila.get("estatus_sat_visible") or "sin_consultar")
        if estatus not in por_estatus:
            estatus = "sin_consultar"
        grupo_clave = lado_factura(empresa_rfc, fila.get("rfc_emisor"), fila.get("rfc_receptor"))
        categoria = categoria_factura(fila.get("tipo"), estatus)
        moneda = str(fila.get("moneda") or "").strip().upper() or "MXN"
        tipo = str(fila.get("tipo") or "").strip().upper() or "?"
        grupo = grupos[grupo_clave]
        categoria_datos = grupo["categorias"][categoria]

        grupo["facturas"] += 1
        categoria_datos["facturas"] += 1
        grupo["por_moneda"][moneda] = grupo["por_moneda"].get(moneda, 0) + 1
        por_moneda[moneda] = por_moneda.get(moneda, 0) + 1
        por_estatus[estatus] = por_estatus.get(estatus, 0) + 1
        por_tipo[tipo] = por_tipo.get(tipo, 0) + 1
        if moneda == "MXN":
            grupo["facturas_mxn"] += 1
            categoria_datos["facturas_mxn"] += 1
            importes[(grupo_clave, categoria)] += _decimal(fila.get("total"))
        else:
            grupo["facturas_otra_moneda"] += 1
            categoria_datos["facturas_otra_moneda"] += 1

    for grupo_clave, grupo in grupos.items():
        grupo["por_moneda"] = {clave: grupo["por_moneda"][clave] for clave in sorted(grupo["por_moneda"])}
        for categoria in CATEGORIAS:
            grupo["categorias"][categoria]["importe_mxn"] = _texto_importe(importes[(grupo_clave, categoria)])

    facturas_mxn = sum(grupo["facturas_mxn"] for grupo in grupos.values())
    return {
        "facturas": total_facturas,
        "moneda_suma": "MXN",
        "nota": "Los importes se suman sólo en MXN dentro de cada grupo y categoría; no hay una cifra neta única.",
        "facturas_mxn": facturas_mxn,
        "facturas_otra_moneda": total_facturas - facturas_mxn,
        "por_moneda": {clave: por_moneda[clave] for clave in sorted(por_moneda)},
        "por_estatus_sat": por_estatus,
        "por_tipo": {clave: por_tipo[clave] for clave in sorted(por_tipo)},
        "grupos": grupos,
        "etiquetas": {
            "grupos": ETIQUETAS_GRUPO,
            "categorias": ETIQUETAS_CATEGORIA,
            "estatus_sat": ETIQUETAS_ESTATUS_SAT,
        },
    }
