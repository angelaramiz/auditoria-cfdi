"""Filas, columnas y totales de las hojas de Resultados (H4-F4).

Replica en servidor exactamente las filas que muestran «Estado de resultados
por cuenta» y «Detalle del estado de resultados» y sus subtotales por sección,
para exportar el mismo contenido al centavo.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

import exportacion

CENTAVO = Decimal("0.01")


def _importe(valor: Any) -> Decimal:
    try:
        return Decimal(str(valor if valor is not None else "0")).quantize(CENTAVO)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def _texto_importe(valor: Decimal) -> str:
    return f"{valor.quantize(CENTAVO):.2f}"


def _centavos_importe(valor: Any) -> Decimal:
    return _importe(valor)


def construir_filas(estado: dict) -> dict[str, list[dict[str, Any]]]:
    """Devuelve las filas de las dos hojas tal como las arma la pantalla."""
    cuentas: list[dict[str, Any]] = []
    detalle: list[dict[str, Any]] = []
    grupos = [
        ("Ingresos", estado.get("ingresos") or {}),
        ("Costos", estado.get("costos") or {}),
        ("Gastos", estado.get("gastos") or {}),
    ]
    for grupo, bloque in grupos:
        cuentas_grupo = bloque.get("cuentas") or []
        for c in cuentas_grupo:
            atributos = " · ".join(
                parte for parte in (
                    "" if c.get("deducible", True) else "no deducible",
                    f"contexto {c.get('contexto')}" if c.get("contexto") else "",
                    f"presupuesto {c.get('presupuesto_mensual')}" if c.get("presupuesto_mensual") else "",
                ) if parte
            )
            cuentas.append({
                "grupo": grupo,
                "clave": f"cuenta-{grupo}-{c.get('cuenta_id')}",
                "codigo": c.get("codigo") or "",
                "nombre": c.get("nombre") or "",
                "importe": c.get("importe") if c.get("importe") is not None else "0.00",
                "conceptos": c.get("conceptos") if c.get("conceptos") is not None else 0,
                "facturas": c.get("facturas") if c.get("facturas") is not None else 0,
                "atributos": atributos,
                "resumen": False,
            })
            for f in c.get("filas") or []:
                regla = f.get("regla")
                evidencia = (
                    f"{(regla or {}).get('tipo') or 'regla'}:{(regla or {}).get('patron') or ''} "
                    f"(prioridad {(regla or {}).get('prioridad') if (regla or {}).get('prioridad') is not None else '-'})"
                    if regla else ""
                )
                detalle.append({
                    "seccion": grupo,
                    "cuenta_codigo": c.get("codigo") or "",
                    "cuenta_nombre": c.get("nombre") or "",
                    "fecha": f.get("fecha") or "",
                    "tipo_cfdi": f.get("tipo_cfdi") or "",
                    "ambito": f.get("ambito") or "",
                    "factura_uuid": f.get("factura_uuid") or "",
                    "nombre_contraparte": f.get("nombre_contraparte") or "",
                    "rfc_contraparte": f.get("rfc_contraparte") or "",
                    "descripcion": f.get("descripcion") or "",
                    "clave_prod_serv": f.get("clave_prod_serv") or "",
                    "item_clave": f.get("item_clave") or "",
                    "importe": f.get("importe") if f.get("importe") is not None else "0.00",
                    "origen": "Manual" if f.get("origen_clasificacion") == "manual" else "Regla",
                    "evidencia": evidencia,
                    "justificacion": f.get("justificacion") or "",
                })
        cuentas.append({
            "grupo": grupo,
            "clave": f"total-{grupo}",
            "codigo": "",
            "nombre": f"Total {grupo.lower()}",
            "importe": bloque.get("total") if bloque.get("total") is not None else "0.00",
            "conceptos": sum(int(c.get("conceptos") or 0) for c in cuentas_grupo),
            "facturas": sum(int(c.get("facturas") or 0) for c in cuentas_grupo),
            "atributos": "",
            "resumen": True,
        })
    cuentas.extend([
        {
            "grupo": "Resultado",
            "clave": "utilidad-bruta",
            "codigo": "",
            "nombre": "Utilidad bruta",
            "importe": estado.get("utilidad_bruta") or "0.00",
            "conceptos": "",
            "facturas": "",
            "atributos": "Ingresos − costos",
            "resumen": True,
        },
        {
            "grupo": "Resultado",
            "clave": "utilidad-operativa",
            "codigo": "",
            "nombre": "Utilidad operativa (resultado)",
            "importe": estado.get("resultado") or "0.00",
            "conceptos": "",
            "facturas": "",
            "atributos": "Utilidad bruta − gastos",
            "resumen": True,
        },
    ])
    for f in (estado.get("pendientes") or {}).get("filas") or []:
        detalle.append({
            "seccion": "Pendiente",
            "cuenta_codigo": "SIN-CLASIFICAR",
            "cuenta_nombre": "Pendiente de clasificar",
            "fecha": f.get("fecha") or "",
            "tipo_cfdi": f.get("tipo_cfdi") or "",
            "ambito": f.get("ambito") or "",
            "factura_uuid": f.get("factura_uuid") or "",
            "nombre_contraparte": f.get("nombre_contraparte") or "",
            "rfc_contraparte": f.get("rfc_contraparte") or "",
            "descripcion": f.get("descripcion") or "",
            "clave_prod_serv": f.get("clave_prod_serv") or "",
            "item_clave": f.get("item_clave") or "",
            "importe": f.get("importe") if f.get("importe") is not None else "0.00",
            "origen": "Pendiente",
            "evidencia": "",
            "justificacion": (
                "Regla ambigua: elige la cuenta en la cola de dudas."
                if f.get("motivo") == "regla_ambigua"
                else "Sin regla que coincida: responde la duda o crea una regla."
            ),
        })
    return {"cuentas": cuentas, "detalle": detalle}


def _cuenta_completa(fila: dict[str, Any]) -> str:
    return f"{fila.get('cuenta_codigo') or ''} {fila.get('cuenta_nombre') or ''}".strip()


def _contraparte(fila: dict[str, Any]) -> str:
    return f"{fila.get('nombre_contraparte') or ''} {fila.get('rfc_contraparte') or ''}".strip()


def _evidencia(fila: dict[str, Any]) -> str:
    return f"{fila.get('evidencia') or ''} {fila.get('justificacion') or ''}".strip()


COLUMNAS_FILTRO_CUENTAS: list[dict[str, Any]] = [
    {"clave": "grupo", "etiqueta": "Sección", "tipo": "texto"},
    {"clave": "codigo", "etiqueta": "Código", "tipo": "texto"},
    {"clave": "nombre", "etiqueta": "Cuenta o concepto", "tipo": "texto"},
    {"clave": "importe", "etiqueta": "Importe", "tipo": "numero"},
    {"clave": "conceptos", "etiqueta": "Conceptos", "tipo": "numero"},
    {"clave": "facturas", "etiqueta": "Facturas", "tipo": "numero"},
    {"clave": "atributos", "etiqueta": "Atributos", "tipo": "texto"},
]

COLUMNAS_FILTRO_DETALLE: list[dict[str, Any]] = [
    {"clave": "seccion", "etiqueta": "Sección", "tipo": "texto"},
    {"clave": "cuenta_codigo", "etiqueta": "Cuenta", "tipo": "texto", "valor": _cuenta_completa},
    {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha"},
    {"clave": "tipo_cfdi", "etiqueta": "Tipo", "tipo": "texto"},
    {"clave": "ambito", "etiqueta": "Ámbito", "tipo": "texto"},
    {"clave": "factura_uuid", "etiqueta": "Factura (UUID)", "tipo": "texto"},
    {"clave": "nombre_contraparte", "etiqueta": "Contraparte", "tipo": "texto", "valor": _contraparte},
    {"clave": "descripcion", "etiqueta": "Descripción", "tipo": "texto"},
    {"clave": "clave_prod_serv", "etiqueta": "Clave SAT", "tipo": "texto"},
    {"clave": "item_clave", "etiqueta": "Renglón", "tipo": "texto"},
    {"clave": "importe", "etiqueta": "Importe", "tipo": "numero"},
    {"clave": "origen", "etiqueta": "Origen", "tipo": "texto"},
    {"clave": "evidencia", "etiqueta": "Regla o justificación", "tipo": "texto", "valor": _evidencia},
]

COLUMNAS_XLSX_CUENTAS = [
    {"clave": "grupo", "etiqueta": "Sección", "tipo": "texto", "ancho": 12},
    {"clave": "codigo", "etiqueta": "Código", "tipo": "texto", "ancho": 12},
    {"clave": "nombre", "etiqueta": "Cuenta o concepto", "tipo": "texto", "ancho": 34},
    {"clave": "importe", "etiqueta": "Importe", "tipo": "numero", "ancho": 15},
    {"clave": "conceptos", "etiqueta": "Conceptos", "tipo": "entero", "ancho": 12},
    {"clave": "facturas", "etiqueta": "Facturas", "tipo": "entero", "ancho": 10},
    {"clave": "atributos", "etiqueta": "Atributos", "tipo": "texto", "ancho": 34},
]

COLUMNAS_XLSX_DETALLE = [
    {"clave": "seccion", "etiqueta": "Sección", "tipo": "texto", "ancho": 12},
    {"clave": "cuenta", "etiqueta": "Cuenta", "tipo": "texto", "ancho": 36},
    {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha", "ancho": 12},
    {"clave": "tipo_cfdi", "etiqueta": "Tipo", "tipo": "texto", "ancho": 7},
    {"clave": "ambito", "etiqueta": "Ámbito", "tipo": "texto", "ancho": 10},
    {"clave": "factura_uuid", "etiqueta": "Factura (UUID)", "tipo": "texto", "ancho": 38},
    {"clave": "contraparte", "etiqueta": "Contraparte", "tipo": "texto", "ancho": 36},
    {"clave": "descripcion", "etiqueta": "Descripción", "tipo": "texto", "ancho": 40},
    {"clave": "clave_prod_serv", "etiqueta": "Clave SAT", "tipo": "texto", "ancho": 12},
    {"clave": "item_clave", "etiqueta": "Renglón", "tipo": "texto", "ancho": 14},
    {"clave": "importe", "etiqueta": "Importe", "tipo": "numero", "ancho": 15},
    {"clave": "origen", "etiqueta": "Origen", "tipo": "texto", "ancho": 12},
    {"clave": "evidencia", "etiqueta": "Regla o justificación", "tipo": "texto", "ancho": 40},
]


def _celda_entero(valor: Any) -> int | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, bool):
        return int(valor)
    try:
        return int(valor)
    except (ValueError, TypeError):
        return None


def filas_xlsx_cuentas(filas: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            f.get("grupo") or "",
            f.get("codigo") or "",
            f.get("nombre") or "",
            _importe(f.get("importe")),
            _celda_entero(f.get("conceptos")),
            _celda_entero(f.get("facturas")),
            f.get("atributos") or "",
        ]
        for f in filas
    ]


def filas_xlsx_detalle(filas: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            f.get("seccion") or "",
            _cuenta_completa(f),
            exportacion.fecha_de_iso(f.get("fecha")),
            f.get("tipo_cfdi") or "",
            f.get("ambito") or "",
            f.get("factura_uuid") or "",
            _contraparte(f),
            f.get("descripcion") or "",
            f.get("clave_prod_serv") or "",
            f.get("item_clave") or "",
            _importe(f.get("importe")),
            f.get("origen") or "",
            _evidencia(f),
        ]
        for f in filas
    ]


def subtotales_por_seccion(filas: list[dict[str, Any]], campo: str) -> dict[str, Any]:
    importes = {"Ingresos": Decimal("0.00"), "Costos": Decimal("0.00"), "Gastos": Decimal("0.00")}
    facturas: set[str] = set()
    pendientes = 0
    pendientes_importe = Decimal("0.00")
    for fila in filas:
        seccion = str(fila.get(campo) or "")
        if seccion == "Pendiente":
            pendientes += 1
            pendientes_importe += _centavos_importe(fila.get("importe"))
            continue
        if seccion in importes:
            importes[seccion] += _centavos_importe(fila.get("importe"))
        if fila.get("factura_uuid"):
            facturas.add(str(fila.get("factura_uuid")))
    ingresos, costos, gastos = importes["Ingresos"], importes["Costos"], importes["Gastos"]
    return {
        "ingresos": ingresos.quantize(CENTAVO),
        "costos": costos.quantize(CENTAVO),
        "gastos": gastos.quantize(CENTAVO),
        "resultado": (ingresos - costos - gastos).quantize(CENTAVO),
        "pendientes": pendientes,
        "pendientes_importe": pendientes_importe.quantize(CENTAVO),
        "facturas_unicas": len(facturas),
    }


def _bloque_mes_completo(estado: dict) -> list[list[Any]]:
    pendientes = estado.get("pendientes") or {}
    cuadre = estado.get("cuadre") or {}
    return [
        ["Del mes completo · Ingresos", _importe((estado.get("ingresos") or {}).get("total"))],
        ["Del mes completo · Costos", _importe((estado.get("costos") or {}).get("total"))],
        ["Del mes completo · Gastos", _importe((estado.get("gastos") or {}).get("total"))],
        ["Del mes completo · Utilidad bruta", _importe(estado.get("utilidad_bruta"))],
        ["Del mes completo · Resultado", _importe(estado.get("resultado"))],
        ["Del mes completo · Pendientes de clasificar", _importe(pendientes.get("importe"))],
        ["Del mes completo · Base clasificada", _importe(cuadre.get("base_clasificada"))],
    ]


def totales_xlsx_cuentas(
    estado: dict,
    filas_originales: list[dict[str, Any]],
    filas_visibles: list[dict[str, Any]],
) -> list[list[Any]]:
    cuentas_visibles = [f for f in filas_visibles if not f.get("resumen")]
    subtotales = subtotales_por_seccion(cuentas_visibles, "grupo")
    es_parcial = len(filas_visibles) != len(filas_originales)
    etiqueta_resultado = (
        "Resultado parcial de lo filtrado (ingresos − costos − gastos)"
        if es_parcial
        else "Resultado de lo filtrado (ingresos − costos − gastos)"
    )
    return _bloque_mes_completo(estado) + [
        ["Subtotales de lo filtrado · Ingresos", subtotales["ingresos"]],
        ["Subtotales de lo filtrado · Costos", subtotales["costos"]],
        ["Subtotales de lo filtrado · Gastos", subtotales["gastos"]],
        [etiqueta_resultado, subtotales["resultado"]],
        ["Facturas únicas del mes", _celda_entero((estado.get("cuadre") or {}).get("facturas_incluidas")) or 0],
    ]


def totales_xlsx_detalle(
    estado: dict,
    filas_originales: list[dict[str, Any]],
    filas_visibles: list[dict[str, Any]],
) -> list[list[Any]]:
    subtotales = subtotales_por_seccion(filas_visibles, "seccion")
    es_parcial = len(filas_visibles) != len(filas_originales)
    etiqueta_resultado = (
        "Resultado parcial de lo filtrado (ingresos − costos − gastos)"
        if es_parcial
        else "Resultado de lo filtrado (ingresos − costos − gastos)"
    )
    clasificados = [f for f in filas_visibles if f.get("seccion") != "Pendiente"]
    manuales = sum(1 for f in clasificados if f.get("origen") == "Manual")
    reglas = sum(1 for f in clasificados if f.get("origen") == "Regla")
    filas = _bloque_mes_completo(estado) + [
        ["Subtotales de lo filtrado · Ingresos", subtotales["ingresos"]],
        ["Subtotales de lo filtrado · Costos", subtotales["costos"]],
        ["Subtotales de lo filtrado · Gastos", subtotales["gastos"]],
        [etiqueta_resultado, subtotales["resultado"]],
        ["Facturas únicas visibles", subtotales["facturas_unicas"]],
        ["Renglones clasificados visibles", len(clasificados)],
        ["Renglones clasificados visibles · Manual", manuales],
        ["Renglones clasificados visibles · Regla", reglas],
    ]
    if subtotales["pendientes"] > 0:
        filas.append(["Pendientes fuera de la suma · Renglones", subtotales["pendientes"]])
        filas.append(["Pendientes fuera de la suma · Importe", subtotales["pendientes_importe"]])
    return filas
