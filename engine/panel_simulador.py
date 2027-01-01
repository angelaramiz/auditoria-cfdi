"""Panel web del simulador: diagrama de flujo y recorrido en vivo.

Genera un HTML autocontenido con la corrida real del simulador. El diagrama
muestra el proceso como cajas y nodos: las facturas entran por el inicio,
recorren las 6 puertas del motor en orden y al final bajan a su bandeja: pasa
limpia, bandeja de alertas o bandeja de rechazados. Cuando una puerta encuentra
un hallazgo, un aviso (insignia con "!") cae al reparto y de ahí al área del
responsable; la ficha de la factura sigue su recorrido, igual que gates.py.

El panel reproduce la corrida paso a paso con fichas que avanzan por el flujo
y permite cambiar entre varias semillas sin recargar la página.

Uso:
    python panel_simulador.py
    python panel_simulador.py --salida ../docs/panel-simulador.html
    python panel_simulador.py --semilla 7 --salida semilla7.html

No toca la red ni necesita dependencias fuera de la biblioteca estándar.
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import asdict
from html import escape
from pathlib import Path

from simulador import correr, resumen

RAIZ = Path(__file__).resolve().parent
SALIDA_POR_OMISION = RAIZ.parent / "docs" / "panel-simulador.html"
SEMILLAS_PANEL = [0, 7, 19, 42]

ACTOR_A_LINEA = {
    "proveedor": "prov",
    "interno": "teso",
    "fiscalista": "fisc",
    "sistema": "sist",
}

CLAVES_AGENTE = ["prov", "teso", "fisc", "sist"]

LINEAS_BASE = {
    "prov": {
        "nombre": "Proveedor",
        "agente": "Proveedor",
        "subtitulo": "Emisor de la factura",
        "subtitulo_bandeja": "Emisor de la factura",
        "color": "#e04b44",
    },
    "teso": {
        "nombre": "Compras y tesorería",
        "agente": "Tesorería",
        "subtitulo": "Pagos, OC y tesorería",
        "subtitulo_bandeja": "Pagos, OC y tesorería",
        "color": "#2f7fe8",
    },
    "fisc": {
        "nombre": "Fiscalista",
        "agente": "Fiscalista",
        "subtitulo": "Tolerancias y reglas contables",
        "subtitulo_bandeja": "Tolerancias y reglas",
        "color": "#8f66ea",
    },
    "sist": {
        "nombre": "Sistema · Setup",
        "agente": "Sistema",
        "subtitulo": "Administrador de la configuración",
        "subtitulo_bandeja": "Configuración del Setup",
        "color": "#d89a1c",
    },
}

REVISION = {
    "prov": {"texto": "29/29 PROCEDE", "confirmados": 29, "total": 29, "revisada": True},
    "teso": {"texto": "9/9 PROCEDE", "confirmados": 9, "total": 9, "revisada": True},
    "fisc": {"texto": "4/4 PROCEDE", "confirmados": 4, "total": 4, "revisada": True},
    "sist": {"texto": "Validado por PM", "confirmados": 1, "total": 1, "revisada": True},
}


def _revision_semilla() -> dict:
    """Las variantes generadas no tienen revisión de agentes; no se finge que sí."""
    return {
        clave: {
            "texto": "Pendiente de revisión",
            "confirmados": 0,
            "total": 0,
            "revisada": False,
        }
        for clave in REVISION
    }

# Ajustes que los revisores marcaron y que siguen pendientes de decisión.
PENDIENTES = {
    "D05": "Destino: debe ir a Fiscalista; hoy el aviso llega a Tesorería.",
    "M04": "Texto: el sobrepago real es $0.01 MXN; hoy el aviso muestra USD 0.00.",
}

# Las 6 puertas del motor, en el mismo orden de gates.auditar().
GATES_BASE = [
    {
        "id": "G1",
        "nombre": "Integridad",
        "sub": "UUID, RFC, fecha y total válidos",
        "titulo_lineas": ["Integridad"],
        "sub_lineas": ["UUID, RFC, fecha", "y total válidos"],
    },
    {
        "id": "G2",
        "nombre": "Vigencia",
        "sub": "La factura sigue vigente ante el SAT",
        "titulo_lineas": ["Vigencia"],
        "sub_lineas": ["La factura sigue", "vigente ante el SAT"],
    },
    {
        "id": "G3",
        "nombre": "Cuadre aritmético",
        "sub": "Recalcula conceptos, impuestos, retenciones y total",
        "titulo_lineas": ["Cuadre", "aritmético"],
        "sub_lineas": ["Recalcula conceptos,", "impuestos, retenciones", "y total"],
    },
    {
        "id": "G4",
        "nombre": "Conciliación y complementos",
        "sub": "OC, tolerancias del Setup, pagos, moneda y REP",
        "titulo_lineas": ["Conciliación y", "complementos"],
        "sub_lineas": ["OC, tolerancias", "del Setup, pagos,", "moneda y REP"],
    },
    {
        "id": "G5",
        "nombre": "Categorización",
        "sub": "Busca la regla contable del gasto",
        "titulo_lineas": ["Categorización"],
        "sub_lineas": ["Busca la regla", "contable del gasto"],
    },
    {
        "id": "G6",
        "nombre": "Pre-flight",
        "sub": "Confirma la cuenta contable antes de contabilizar",
        "titulo_lineas": ["Pre-flight"],
        "sub_lineas": ["Confirma la cuenta", "contable antes de", "contabilizar"],
    },
]

RESULTADOS_BASE = {
    "limpia": {
        "titulo": "Pasa limpia",
        "sub": "Directo a contabilizar, sin avisos",
        "etq": "SALIDA · LIMPIA",
    },
    "alerta": {
        "titulo": "Bandeja de alertas",
        "sub": "Pasa con alerta y aviso al responsable",
        "etq": "BANDEJA · ALERTAS",
    },
    "bloqueo": {
        "titulo": "Bandeja de rechazados",
        "sub": "No se contabiliza hasta corregir",
        "etq": "BANDEJA · RECHAZOS",
    },
}

TITULOS_CORTOS = {
    "C01": "Servicio con OC y pago",
    "C02": "Honorarios con retenciones",
    "C03": "Servicio exento de IVA",
    "C04": "Nota de crédito con origen",
    "C05": "Tasa 0% con IVA 0.00",
    "C06": "Exento con IVA 0.00",
    "C07": "Tasa 8% fronteriza",
    "D22": "Exenta con IVA 160.00",
    "D01": "UUID con forma inválida",
    "D02": "RFC del emisor incompleto",
    "D03": "Fecha futura",
    "D04": "Factura en cero",
    "D05": "RFC del receptor incompleto",
    "D06": "Cancelada en el SAT",
    "D07": "IVA 150 donde van 160",
    "D08": "Tasa de IVA de 15%",
    "D09": "Total sumado de más",
    "D10": "Factura sin conceptos",
    "D11": "Dólares con TC 1",
    "D12": "Descuento sin respaldo",
    "D13": "Factura sin OC",
    "D14": "OC sin aprobar",
    "D15": "Factura $60 arriba de la OC",
    "D16": "Pago excede la factura",
    "D17": "PUE sin pago registrado",
    "D18": "REP: saldo insoluto mal",
    "D19": "REP sobre factura PUE",
    "D20": "REP: otro monto total",
    "D21": "Sin regla contable",
    "T01": "Tol. $20.00: alerta",
    "T02": "$20.01 vs límite $20.00",
    "T03": "Servicios: $0.01 bloquea",
    "T04": "Tol. $0.50: alerta",
    "T05": "$0.51 vs límite $0.50",
    "T06": "Gasto fuera de Setup",
    "M01": "USD pagada en pesos exacta",
    "M02": "USD vs OC equivalente",
    "M03": "USD vs OC: $54.00 de más",
    "M04": "Sobrepago de $0.01 MXN",
    "M05": "TC 17.00 vs Setup 18.50",
    "M06": "USD sin tipo de cambio",
    "P01": "PUE: faltan $160.00",
    "P02": "Tesorería $10,000 vs REP $9,000",
    "P03": "Parcialidad: saldo no empata",
    "P04": "Parcialidad 2 sin la 1",
    "P05": "PPD USD pagada en pesos",
    "P06": "REP: un centavo abajo",
}

# ---------------------------------------------------------------------------
# Geometría del diagrama (la comparten el SVG y el JS)
# Flujo horizontal de izquierda a derecha: inicio, 6 puertas, 2 decisiones y
# salidas. Los avisos bajan al reparto y de ahí a la bandeja de su responsable.
# ---------------------------------------------------------------------------
ANCHO = 1800
ALTO = 706
EJE = 170  # altura del carril por donde viajan las fichas
CARRIL_ALTO = 44  # alto de la franja del carril dentro de cada caja
INICIO = {"x": 24, "y": 92, "w": 160, "h": 156}
CAJA_X, CAJA_Y, CAJA_W, CAJA_H, CAJA_PASO = 204, 72, 160, 196, 172
D1 = {"cx": 1306, "cy": EJE, "hw": 64, "hh": 50}
D2 = {"cx": 1458, "cy": EJE, "hw": 56, "hh": 50}
CODO_Y = 292  # altura del codo de la decisión de alerta
LIMPIA_OUT = {"x": 1546, "y": 98, "w": 224, "h": 146}
RECHAZO = {"x": 1126, "y": 332, "w": 360, "h": 188}
ALERTA_OUT = {"x": 1512, "y": 332, "w": 252, "h": 132}
REPARTO = {"x": 24, "y": 332, "w": 1056, "h": 88}
BANDEJAS_X, BANDEJAS_W, BANDEJA_Y, BANDEJA_H, BANDEJA_PASO = 24, 255, 446, 132, 267
VEREDICTO = {"x": 24, "y": 600, "w": 1752, "h": 82}
CHIP_W, CHIP_H, CHIP_GAP = 36, 17, 4

RITMO = {
    "separacion": CAJA_PASO,
    "velocidad": 200,
    "vuelo": 0.85,
    "pausa_aviso": 0.10,
    "paso_aviso": 0.08,
    "margen": 0.8,
}

ETQ_PILL = {"limpia": "Limpia · pasa", "alerta": "Alerta · pasa", "bloqueo": "No pasa · bloqueo"}
ETQ_FEED = {"limpia": "Limpia", "alerta": "Alerta", "bloqueo": "Bloquea"}
ETQ_SALIDA = {
    "limpia": "Pasa limpia",
    "alerta": "Bandeja de alertas",
    "bloqueo": "Bandeja de rechazados",
}


def esc(valor) -> str:
    return escape(str(valor), quote=True)


def _fmt(segundos: float) -> str:
    total = max(0, int(segundos))
    return f"{total // 60:02d}:{total % 60:02d}"


def _geometria() -> dict:
    # La ficha viaja en horizontal por el carril (y = EJE): su posición en x
    # coincide con el centro de cada puerta y con el centro de cada decisión.
    columnas = {}
    puertas = {}
    for i, gate in enumerate(GATES_BASE):
        x = CAJA_X + i * CAJA_PASO
        columnas[gate["id"]] = x + CAJA_W / 2
        puertas[gate["id"]] = {
            "x": x,
            "y": CAJA_Y,
            "ancho": CAJA_W,
            "alto": CAJA_H,
            "centro_x": x + CAJA_W / 2,
        }
    bandejas = {}
    for i, clave in enumerate(CLAVES_AGENTE):
        x = BANDEJAS_X + i * BANDEJA_PASO
        bandejas[clave] = {
            "x": x,
            "y": BANDEJA_Y,
            "w": BANDEJAS_W,
            "h": BANDEJA_H,
            "cx": x + BANDEJAS_W / 2,
            "cy": BANDEJA_Y + BANDEJA_H / 2,
        }
    inicio_x = INICIO["x"] + INICIO["w"]
    alerta_cx = ALERTA_OUT["x"] + ALERTA_OUT["w"] / 2
    rutas = {
        "bloqueo": [[inicio_x, EJE], [D1["cx"], EJE], [D1["cx"], RECHAZO["y"] - 8]],
        "alerta": [
            [inicio_x, EJE],
            [D2["cx"], EJE],
            [D2["cx"], CODO_Y],
            [alerta_cx, CODO_Y],
            [alerta_cx, ALERTA_OUT["y"] - 8],
        ],
        "limpia": [[inicio_x, EJE], [LIMPIA_OUT["x"] - 8, EJE]],
    }
    return {
        "ancho": ANCHO,
        "alto": ALTO,
        "eje": EJE,
        "inicio_x": inicio_x,
        "columnas": columnas,
        "puertas": puertas,
        "d1_x": D1["cx"],
        "d2_x": D2["cx"],
        "codo_y": CODO_Y,
        "rutas": rutas,
        "bandejas": bandejas,
        "reparto": dict(REPARTO),
    }


def _largo_ruta(categoria: str, geom: dict) -> float:
    puntos = geom["rutas"][categoria]
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(puntos, puntos[1:]))


def _tiempo_salida(indice: int, categoria: str, geom: dict) -> float:
    emision = indice * RITMO["separacion"] / RITMO["velocidad"]
    return emision + _largo_ruta(categoria, geom) / RITMO["velocidad"]


# ---------------------------------------------------------------------------
# Datos reales de la corrida
# ---------------------------------------------------------------------------

def construir_datos(semilla: int | None = None) -> dict:
    """Corre el simulador de verdad y arma los datos del panel.

    Sin semilla (o con 0) usa el tablero curado de 47 casos. Con otra semilla
    usa la variante reproducible correspondiente.
    """
    es_base = semilla is None or int(semilla) == 0
    resultados = correr(None if es_base else int(semilla))
    res = resumen(resultados)
    geom = _geometria()
    revision = dict(REVISION) if es_base else _revision_semilla()

    lineas = {k: dict(v, avisos=0, casos=0) for k, v in LINEAS_BASE.items()}
    actores_casos: dict[str, set[str]] = {k: set() for k in CLAVES_AGENTE}
    gates = [dict(g, recibidas=0, con_hallazgo=0, avisos=0, bloqueos=0, alertas=0) for g in GATES_BASE]
    gates_por_id = {g["id"]: g for g in gates}
    salidas = {
        cat: {"titulo": RESULTADOS_BASE[cat]["titulo"], "sub": RESULTADOS_BASE[cat]["sub"], "n": 0, "casos": []}
        for cat in RESULTADOS_BASE
    }
    casos: list[dict] = []

    for indice, r in enumerate(resultados):
        c = r.caso
        cid = c.id
        todos = [h for gate in r.auditoria.gates for h in gate.hallazgos]
        if len(todos) != len(r.avisos):
            raise ValueError(f"{cid}: {len(todos)} hallazgos y {len(r.avisos)} avisos")

        pasos: list[dict] = []
        avisos: list[dict] = []
        k = 0
        for gate in r.auditoria.gates:
            paso_hallazgos = []
            for h in gate.hallazgos:
                av = r.avisos[k]
                if av.codigo != h.codigo or av.actor != h.causante:
                    raise ValueError(f"{cid}: el aviso {k} no corresponde al hallazgo {h.codigo}")
                linea = ACTOR_A_LINEA[av.actor]
                aviso = asdict(av)
                aviso["gate"] = gate.codigo
                aviso["linea"] = linea
                avisos.append(aviso)
                paso_hallazgos.append(
                    {"codigo": h.codigo, "gravedad": h.gravedad, "causante": h.causante, "linea": linea}
                )
                lineas[linea]["avisos"] += 1
                actores_casos[linea].add(cid)
                k += 1
            pasos.append(
                {"gate": gate.codigo, "nombre": gate.nombre, "estado": gate.estado, "hallazgos": paso_hallazgos}
            )
            dato_gate = gates_por_id[gate.codigo]
            dato_gate["recibidas"] += 1
            if paso_hallazgos:
                dato_gate["con_hallazgo"] += 1
                dato_gate["avisos"] += len(paso_hallazgos)
                dato_gate["bloqueos"] += sum(1 for h in paso_hallazgos if h["gravedad"] == "BLOQUEO")
                dato_gate["alertas"] += sum(1 for h in paso_hallazgos if h["gravedad"] == "ALERTA")

        if k != len(r.avisos):
            raise ValueError(f"{cid}: sobraron avisos sin hallazgo")

        if not avisos:
            categoria = "limpia"
        elif r.auditoria.estado == "EXCEPCION":
            categoria = "bloqueo"
        else:
            categoria = "alerta"

        salidas[categoria]["n"] += 1
        salidas[categoria]["casos"].append(cid)

        if cid not in TITULOS_CORTOS and es_base:
            raise ValueError(f"Falta título corto para {cid}")

        casos.append(
            {
                "id": cid,
                "titulo": c.titulo,
                "tituloCorto": TITULOS_CORTOS.get(cid, c.titulo),
                "sector": c.sector,
                "estado": r.auditoria.estado,
                "esperadoEstado": c.esperado_estado,
                "veredicto": r.veredicto,
                "categoria": categoria,
                "pasos": pasos,
                "avisos": avisos,
                "pendiente": PENDIENTES.get(cid, ""),
                "tSalida": round(_tiempo_salida(indice, categoria, geom), 4),
            }
        )

    for clave in CLAVES_AGENTE:
        lineas[clave]["casos"] = len(actores_casos[clave])

    for gate in gates:
        pos = geom["puertas"][gate["id"]]
        gate.update({"x": pos["x"], "y": pos["y"], "centro_x": pos["centro_x"]})
        if gate["recibidas"] != len(resultados):
            raise ValueError(f"{gate['id']}: no todas las facturas recorrieron la puerta")

    total_avisos = sum(g["avisos"] for g in gates)
    if total_avisos != res["avisos"]:
        raise ValueError(f"La suma de avisos por puerta ({total_avisos}) no coincide con el resumen ({res['avisos']})")

    return {
        "semilla": 0 if es_base else int(semilla),
        "esBase": es_base,
        "resumen": res,
        "lineas": lineas,
        "revision": revision,
        "gates": gates,
        "salidas": salidas,
        "casos": casos,
        "pendientes": PENDIENTES,
        "geom": geom,
        "ritmo": RITMO,
        "tTotal": round(max(c["tSalida"] for c in casos) + RITMO["margen"], 3),
    }


# ---------------------------------------------------------------------------
# SVG del diagrama de flujo
# ---------------------------------------------------------------------------

def _flecha_v(x: float, y1: float, y2: float, clase: str = "trazo") -> str:
    return (
        f'<line class="{clase}" x1="{x}" y1="{y1}" x2="{x}" y2="{y2 - 8}"/>'
        f'<polygon class="{clase}-punta" points="{x},{y2} {x - 5},{y2 - 8} {x + 5},{y2 - 8}"/>'
    )


def _flecha_h(y: float, x1: float, x2: float, clase: str = "trazo") -> str:
    return (
        f'<line class="{clase}" x1="{x1}" y1="{y}" x2="{x2 - 7}" y2="{y}"/>'
        f'<polygon class="{clase}-punta" points="{x2},{y} {x2 - 7},{y - 4} {x2 - 7},{y + 4}"/>'
    )


def _carril_path(x: float, y: float, w: float, h: float, r: float = 16) -> str:
    """Franja horizontal del carril dentro de una caja, con esquinas redondeadas."""
    return (
        f"M {x + r} {y} H {x + w - r} A {r} {r} 0 0 1 {x + w} {y + r} "
        f"V {y + h - r} A {r} {r} 0 0 1 {x + w - r} {y + h} H {x + r} "
        f"A {r} {r} 0 0 1 {x} {y + h - r} V {y + r} A {r} {r} 0 0 1 {x + r} {y} Z"
    )


def _y_carril() -> float:
    return EJE - CARRIL_ALTO / 2


def _svg_inicio(datos: dict) -> str:
    total = len(datos["casos"])
    r = datos["resumen"]
    x, y, w, h = INICIO["x"], INICIO["y"], INICIO["w"], INICIO["h"]
    tx = x + 14
    return (
        '<g class="inicio" id="inicio">'
        f'<rect class="inicio-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<path class="inicio-carril" d="{_carril_path(x, _y_carril(), w, CARRIL_ALTO)}"/>'
        f'<text class="inicio-etq" x="{tx}" y="{y + 18}">INICIO · SIMULADOR</text>'
        f'<text class="inicio-tit" x="{tx}" y="{y + 35}">{total} facturas de</text>'
        f'<text class="inicio-tit" x="{tx}" y="{y + 50}">prueba al motor</text>'
        f'<text class="inicio-sub" x="{tx}" y="{y + 114}">{r["controles"]} controles limpios</text>'
        f'<text class="inicio-sub" x="{tx}" y="{y + 126}">{r["defectos"]} con defectos o alertas</text>'
        "</g>"
    )


def _svg_puerta(gate: dict) -> str:
    gid = gate["id"]
    x, y, w, h = gate["x"], gate["y"], CAJA_W, CAJA_H
    cx = gate["centro_x"]
    tx = x + 12
    badge_x, badge_y, badge_w, badge_h = x + 10, y + 8, 34, 21
    etiqueta = (
        f'{gid} · {gate["nombre"]}: {gate["recibidas"]} recibidas, '
        f'{gate["con_hallazgo"]} con hallazgo, {gate["avisos"]} avisos'
    )
    lineas_tit = [
        f'<text class="gate-tit" x="{tx}" y="{y + 46 + i * 16}">{esc(linea)}</text>'
        for i, linea in enumerate(gate["titulo_lineas"])
    ]
    base_sub = y + (134 if len(gate["sub_lineas"]) == 2 else 129)
    lineas_sub = [
        f'<text class="gate-sub" x="{tx}" y="{base_sub + i * 12}">{esc(linea)}</text>'
        for i, linea in enumerate(gate["sub_lineas"])
    ]
    stats = [
        ("rec", gate["recibidas"], "recibidas", x + 34),
        ("hall", gate["con_hallazgo"], "hallazgo", x + 80),
        ("av", gate["avisos"], "avisos", x + 126),
    ]
    bloques_stats = []
    for sufijo, valor, etq, sx in stats:
        bloques_stats.append(
            f'<text class="gate-num" x="{sx}" y="{y + 179}" text-anchor="middle">'
            f'<tspan id="gate-{gid}-{sufijo}">{valor}</tspan></text>'
            f'<text class="gate-etq" x="{sx}" y="{y + 190}" text-anchor="middle">{etq}</text>'
        )
    return (
        f'<g class="gate" id="gate-{gid}" data-sel="gate:{gid}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">'
        f'<rect class="gate-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<path class="gate-carril" d="{_carril_path(x, _y_carril(), w, CARRIL_ALTO)}"/>'
        f'<rect class="gate-badge" x="{badge_x}" y="{badge_y}" width="{badge_w}" height="{badge_h}" rx="7"/>'
        f'<text class="gate-badge-t" x="{badge_x + badge_w / 2}" y="{badge_y + 15}" text-anchor="middle">{gid}</text>'
        + "".join(lineas_tit)
        + "".join(lineas_sub)
        + "".join(bloques_stats)
        + f'<rect class="ramal-pill-caja" x="{cx - 14}" y="{y + h + 9}" width="28" height="15" rx="7.5"/>'
        f'<text class="ramal-pill-t" id="gate-{gid}-pill" x="{cx}" y="{y + h + 20}" '
        f'text-anchor="middle">{gate["avisos"]}</text>'
        "</g>"
    )


def _svg_reparto(datos: dict) -> str:
    x, y, w, h = REPARTO["x"], REPARTO["y"], REPARTO["w"], REPARTO["h"]
    total = datos["resumen"]["avisos"]
    return (
        f'<g class="reparto" id="reparto">'
        f'<rect class="reparto-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<text class="reparto-etq" x="{x + 22}" y="{y + 23}">REPARTO DE AVISOS</text>'
        f'<text class="reparto-tit" x="{x + 22}" y="{y + 46}">Cada hallazgo baja al área de su responsable</text>'
        f'<text class="reparto-sub" x="{x + 22}" y="{y + 64}">Por cada aviso que cae, la factura sigue su recorrido.</text>'
        f'<text class="reparto-pie" x="{x + w - 22}" y="{y + 48}" text-anchor="end">'
        f'<tspan id="reparto-n">{total}</tspan> / {total} avisos entregados</text>'
        "</g>"
    )


def _svg_bandeja(clave: str, datos: dict) -> str:
    L = datos["lineas"][clave]
    rev = datos["revision"][clave]
    pos = datos["geom"]["bandejas"][clave]
    x, y, w, h = pos["x"], pos["y"], pos["w"], pos["h"]
    color = L["color"]
    badge = ("✓ " if rev.get("revisada", True) else "") + rev["texto"]
    ancho_badge = max(108, int(len(badge) * 6.6 + 20))
    etiqueta = f'{L["nombre"]}: {L["avisos"]} avisos en {L["casos"]} casos. Revisión: {rev["texto"]}'
    partes = [
        f'<g class="bandeja {clave}" id="bandeja-{clave}" data-sel="actor:{clave}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">',
        f'<rect class="bandeja-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="14"/>',
        f'<rect class="bandeja-filo" x="{x}" y="{y + 12}" width="5" height="{h - 24}" rx="2.5" fill="{color}"/>',
        f'<circle cx="{x + 25}" cy="{y + 22}" r="5" fill="{color}"/>',
        f'<text class="bandeja-nombre" x="{x + 37}" y="{y + 26.5}">{esc(L["nombre"])}</text>',
        f'<text class="bandeja-cuenta" x="{x + w - 16}" y="{y + 29}" text-anchor="end">'
        f'<tspan id="bandeja-{clave}-n">{L["avisos"]}</tspan></text>',
        f'<text class="bandeja-total" x="{x + w - 16}" y="{y + 43}" text-anchor="end">'
        f'/ {L["avisos"]} avisos</text>',
        f'<text class="bandeja-sub" x="{x + 22}" y="{y + 45}">{esc(L["subtitulo_bandeja"])}</text>',
        f'<rect class="bandeja-badge" x="{x + 22}" y="{y + 54}" width="{ancho_badge}" height="20" rx="10"/>',
        f'<text class="bandeja-badge-t" x="{x + 32}" y="{y + 67.5}">{esc(badge)}</text>',
        f'<text class="bandeja-total" x="{x + w - 16}" y="{y + 68}" text-anchor="end">'
        f'{L["casos"]} {"caso" if L["casos"] == 1 else "casos"}</text>',
    ]
    if clave == "teso":
        partes.append(
            f'<text class="bandeja-pend" x="{x + 22}" y="{y + 89}">Por decidir: M04 · D05</text>'
        )
    partes.extend(
        [
            f'<rect class="bandeja-barra" x="{x + 22}" y="{y + h - 16}" width="{w - 44}" height="5" rx="2.5"/>',
            f'<rect class="bandeja-avance" id="barra-{clave}" x="{x + 22}" y="{y + h - 16}" '
            f'width="{w - 44}" height="5" rx="2.5" fill="{color}"/>',
            "</g>",
        ]
    )
    return "".join(partes)


def _svg_veredicto(datos: dict) -> str:
    x, y, w, h = VEREDICTO["x"], VEREDICTO["y"], VEREDICTO["w"], VEREDICTO["h"]
    r = datos["resumen"]
    total = r["casos"]
    return (
        '<g class="veredicto" id="veredicto">'
        f'<rect class="veredicto-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<text class="veredicto-etq" x="{x + 24}" y="{y + 22}">VEREDICTO DEL SIMULADOR</text>'
        f'<text class="veredicto-big" x="{x + 24}" y="{y + 61}">{r["veredictos_correctos"]}/{total}</text>'
        f'<text class="veredicto-mid" x="{x + 122}" y="{y + 58}">aciertos del auditor</text>'
        f'<line class="veredicto-sep" x1="{x + 300}" y1="{y + 16}" x2="{x + 300}" y2="{y + h - 16}"/>'
        f'<text class="veredicto-linea" x="{x + 322}" y="{y + 38}">'
        f'{r["controles_limpios"]}/{r["controles"]} controles limpios sin falsos positivos</text>'
        f'<text class="veredicto-linea" x="{x + 322}" y="{y + 57}">'
        f'{r["defectos_detectados"]}/{r["defectos"]} defectos o alertas detectados</text>'
        f'<text class="veredicto-nota" x="{x + w - 24}" y="{y + 49}" text-anchor="end">'
        "Un falso positivo o un falso negativo reprueba el caso.</text>"
        "</g>"
    )


def _svg_decision(cx: float, cy: float, hw: float, hh: float, titulo: str, id_si: str, id_no: str, si: int, no: int, clave: str) -> str:
    return (
        f'<g class="decision" id="decision-{clave}">'
        f'<path class="diamante" d="M {cx} {cy - hh} L {cx + hw} {cy} L {cx} {cy + hh} L {cx - hw} {cy} Z"/>'
        f'<text class="dec-tit" x="{cx}" y="{cy - 6}" text-anchor="middle">{esc(titulo)}</text>'
        f'<text class="dec-sub" x="{cx}" y="{cy + 13}" text-anchor="middle">'
        f'<tspan id="{id_si}">{si}</tspan> sí · <tspan id="{id_no}">{no}</tspan> no</text>'
        "</g>"
    )


def _svg_chip(caso_id: str, titulo: str, x: float, y: float, pendiente: str) -> str:
    clases = "chip-caso llegada" + (" pendiente" if pendiente else "")
    etiqueta = f"{caso_id} · {titulo}" + (f" · Ajuste pendiente: {pendiente}" if pendiente else "")
    return (
        f'<g class="{clases}" data-caso="{caso_id}" data-sel="caso:{caso_id}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">'
        f"<title>{esc(etiqueta)}</title>"
        f'<rect x="{x}" y="{y}" width="{CHIP_W}" height="{CHIP_H}" rx="6"/>'
        f'<text x="{x + CHIP_W / 2}" y="{y + 12}" text-anchor="middle">{caso_id}</text>'
        "</g>"
    )


def _svg_salida(
    datos: dict,
    categoria: str,
    caja: dict,
    columnas: int,
    x0: float,
    chips_y: float,
    pie: list[str],
    pie_y: float = 0,
) -> str:
    info = RESULTADOS_BASE[categoria]
    n = datos["salidas"][categoria]["n"]
    total = len(datos["casos"])
    color = _color_salida(categoria)
    x, y, w, h = caja["x"], caja["y"], caja["w"], caja["h"]
    # Las semillas pueden traer más limpias, alertas o rechazos. La caja crece
    # por filas para que las fichas y el pie nunca se traslapen.
    filas = max(1, (len(datos["salidas"][categoria]["casos"]) + columnas - 1) // columnas)
    fin_fichas = chips_y + filas * (CHIP_H + 4) - 4
    pie_y = fin_fichas + 16
    h = max(h, pie_y - y + (len(pie) - 1) * 14 + 12)
    etiqueta = f'{info["titulo"]}: {n} de {total} facturas'
    partes = [
        f'<g class="salida {categoria}" id="salida-{categoria}" data-sel="outcome:{categoria}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">',
        f'<rect class="salida-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>',
        f'<text class="salida-etq" x="{x + 16}" y="{y + 24}" fill="{color}">{esc(info["etq"])}</text>',
        f'<text class="salida-tit" x="{x + 16}" y="{y + 47}">{esc(info["titulo"])}</text>',
        f'<text class="salida-cuenta" x="{x + w - 16}" y="{y + 48}" text-anchor="end">'
        f'<tspan id="out-{categoria}-n">{n}</tspan><tspan class="salida-de"> / {total}</tspan></text>',
        f'<text class="salida-sub" x="{x + 16}" y="{y + 66}">{esc(info["sub"])}</text>',
    ]
    for i, cid in enumerate(datos["salidas"][categoria]["casos"]):
        fila, col = divmod(i, columnas)
        caso = next(c for c in datos["casos"] if c["id"] == cid)
        partes.append(_svg_chip(cid, caso["titulo"], x0 + col * (CHIP_W + CHIP_GAP), chips_y + fila * (CHIP_H + 4), caso["pendiente"]))
    for i, linea in enumerate(pie):
        partes.append(f'<text class="salida-pie" x="{x + 16}" y="{pie_y + i * 14}">{esc(linea)}</text>')
    partes.append("</g>")
    return "".join(partes)


def construir_svg(datos: dict) -> str:
    geom = datos["geom"]
    inicio_x = INICIO["x"] + INICIO["w"]
    g6_fin = CAJA_X + (len(GATES_BASE) - 1) * CAJA_PASO + CAJA_W
    alerta_cx = ALERTA_OUT["x"] + ALERTA_OUT["w"] / 2
    partes: list[str] = [
        f'<svg id="mapa" class="mapa" viewBox="0 0 {ANCHO} {ALTO}" role="img" '
        'aria-label="Diagrama de flujo horizontal: las facturas recorren seis puertas de izquierda a derecha y salen limpias, con alerta o a la bandeja de rechazados" '
        'xmlns="http://www.w3.org/2000/svg">',
        "<title>Diagrama de flujo de la auditoría CFDI</title>",
        "<desc>Cada factura entra por el inicio a la izquierda, pasa por las seis puertas en orden de izquierda a derecha "
        "y al final baja a su bandeja: pasa limpia, bandeja de alertas o bandeja de rechazados. Si una puerta encuentra "
        "un hallazgo, el aviso cae al reparto y de ahí al área del responsable; la factura sigue su recorrido.</desc>",
    ]

    # 1. Flechas principales y ramales de avisos (debajo de las cajas).
    partes.append(_flecha_h(EJE, inicio_x, CAJA_X))
    for i in range(len(GATES_BASE) - 1):
        x_fin = CAJA_X + i * CAJA_PASO + CAJA_W
        x_sig = CAJA_X + (i + 1) * CAJA_PASO
        partes.append(_flecha_h(EJE, x_fin, x_sig))
    partes.append(_flecha_h(EJE, g6_fin, D1["cx"] - D1["hw"]))
    partes.append(_flecha_h(EJE, D1["cx"] + D1["hw"], D2["cx"] - D2["hw"]))
    partes.append(_flecha_h(EJE, D2["cx"] + D2["hw"], LIMPIA_OUT["x"]))

    # Decisiones finales: bloqueo baja recto a rechazados; alerta baja en codo
    # hasta su salida; limpia sigue de largo por el carril.
    partes.append(_flecha_v(D1["cx"], D1["cy"] + D1["hh"], RECHAZO["y"]))
    partes.append(
        f'<path class="trazo" d="M {D2["cx"]} {D2["cy"] + D2["hh"]} V {CODO_Y} H {alerta_cx} V {ALERTA_OUT["y"] - 8}"/>'
        f'<polygon class="trazo-punta" points="{alerta_cx},{ALERTA_OUT["y"]} '
        f'{alerta_cx - 5},{ALERTA_OUT["y"] - 8} {alerta_cx + 5},{ALERTA_OUT["y"] - 8}"/>'
    )

    # Ramales de avisos: de cada puerta al reparto (el de G6 entra en codo).
    reparto_tope = REPARTO["y"]
    for i in range(len(GATES_BASE)):
        cx = CAJA_X + i * CAJA_PASO + CAJA_W / 2
        y0 = CAJA_Y + CAJA_H
        tx = min(cx, REPARTO["x"] + REPARTO["w"] - 30)
        if tx == cx:
            partes.append(
                f'<line class="ramal" x1="{cx}" y1="{y0}" x2="{cx}" y2="{reparto_tope - 8}"/>'
            )
        else:
            codo = y0 + 30
            partes.append(
                f'<path class="ramal" d="M {cx} {y0} V {codo} H {tx} V {reparto_tope - 8}"/>'
            )
        partes.append(
            f'<polygon class="ramal-punta" points="{tx},{reparto_tope} '
            f'{tx - 5},{reparto_tope - 8} {tx + 5},{reparto_tope - 8}"/>'
        )

    # Abanico del reparto a las cuatro bandejas, en fila debajo.
    reparto_base = REPARTO["y"] + REPARTO["h"]
    for clave in CLAVES_AGENTE:
        b = geom["bandejas"][clave]
        cx = b["cx"]
        partes.append(
            f'<line class="ramal" x1="{cx}" y1="{reparto_base}" x2="{cx}" y2="{b["y"] - 8}"/>'
        )
        partes.append(
            f'<polygon class="ramal-punta" points="{cx},{b["y"]} '
            f'{cx - 5},{b["y"] - 8} {cx + 5},{b["y"] - 8}"/>'
        )

    # 2. Cajas del flujo principal, de izquierda a derecha.
    partes.append(_svg_inicio(datos))
    for gate in datos["gates"]:
        partes.append(_svg_puerta(gate))

    total = len(datos["casos"])
    no_bloqueo = total - datos["salidas"]["bloqueo"]["n"]
    clean = datos["salidas"]["limpia"]["n"]
    alerta = datos["salidas"]["alerta"]["n"]
    decisiones = [
        _svg_decision(D1["cx"], D1["cy"], D1["hw"], D1["hh"], "¿Algún bloqueo?", "d1-si", "d1-no", datos["salidas"]["bloqueo"]["n"], no_bloqueo, "bloqueo"),
        _svg_decision(D2["cx"], D2["cy"], D2["hw"], D2["hh"], "¿Alguna alerta?", "d2-si", "d2-no", alerta, clean, "alerta"),
    ]

    # Etiquetas de los ramales de decisión.
    x_no_bloqueo = (D1["cx"] + D1["hw"] + D2["cx"] - D2["hw"]) / 2
    y_no_alerta = (D2["cx"] + D2["hw"] + LIMPIA_OUT["x"]) / 2
    partes.append(f'<text class="etq-flujo" x="{D1["cx"] + 10}" y="{(D1["cy"] + D1["hh"] + RECHAZO["y"]) / 2 + 4}">Sí · bloqueo</text>')
    partes.append(f'<text class="etq-flujo" x="{x_no_bloqueo:.0f}" y="{EJE - 10}" text-anchor="middle">No</text>')
    partes.append(f'<text class="etq-flujo" x="{D2["cx"] + 10}" y="{(D2["cy"] + D2["hh"] + CODO_Y) / 2 + 4}">Sí</text>')
    partes.append(f'<text class="etq-flujo" x="{y_no_alerta:.0f}" y="{EJE - 10}" text-anchor="middle">No</text>')

    # Salidas, en el mismo orden de siempre para conservar los cortes de prueba.
    partes.append(
        _svg_salida(
            datos,
            "alerta",
            ALERTA_OUT,
            columnas=4,
            x0=ALERTA_OUT["x"] + 48,
            chips_y=ALERTA_OUT["y"] + 72,
            pie=["La alerta no detiene el proceso:", "el aviso ya salió al responsable."],
            pie_y=ALERTA_OUT["y"] + 105,
        )
    )
    partes.append(
        _svg_salida(
            datos,
            "limpia",
            LIMPIA_OUT,
            columnas=4,
            x0=LIMPIA_OUT["x"] + 34,
            chips_y=LIMPIA_OUT["y"] + 76,
            pie=["Sin avisos: se contabiliza directo."],
            pie_y=LIMPIA_OUT["y"] + 131,
        )
    )
    partes.append(
        _svg_salida(
            datos,
            "bloqueo",
            RECHAZO,
            columnas=8,
            x0=RECHAZO["x"] + 22,
            chips_y=RECHAZO["y"] + 76,
            pie=["D05 y M04: ajuste pendiente marcado en ámbar."],
            pie_y=RECHAZO["y"] + 174,
        )
    )

    # 3. Franja inferior: reparto, bandejas en fila y veredicto a lo ancho.
    partes.append(_svg_reparto(datos))
    for clave in CLAVES_AGENTE:
        partes.append(_svg_bandeja(clave, datos))
    partes.append(_svg_veredicto(datos))

    # 4. Capas móviles. Las fichas van encima de las puertas y los avisos encima
    #    de todo; los diamantes de decisión tapan la ficha mientras cruza su
    #    interior, para que el texto de la pregunta nunca quede cubierto.
    partes.append('<g id="capa-avisos"></g>')
    partes.append('<g id="capa-fichas"></g>')
    partes.extend(decisiones)
    partes.append("</svg>")
    return "\n".join(partes)


# ---------------------------------------------------------------------------
# Fragmentos HTML estáticos (resultado final; el JS los reemplaza en vivo)
# ---------------------------------------------------------------------------

def _color_salida(categoria: str) -> str:
    return {"limpia": "var(--c-ctrl)", "alerta": "var(--c-alerta)", "bloqueo": "var(--c-bloqueo)"}[categoria]


def _html_aviso(aviso: dict) -> str:
    clase = "bloqueo" if aviso["gravedad"] == "BLOQUEO" else "alerta"
    accion = f'<div class="accion"><b>Acción:</b> {esc(aviso["accion"])}</div>' if aviso["accion"] else ""
    gate = f'<span class="gate-mini">{esc(aviso["gate"])}</span>' if aviso.get("gate") else ""
    return (
        f'<div class="aviso"><div class="aviso-top">'
        f'<span class="pill mini {clase}">{esc(aviso["gravedad"])}</span>'
        f"{gate}<span class=\"codigo\">{esc(aviso['codigo'])}</span></div>"
        f'<p>{esc(aviso["texto"])}</p>{accion}</div>'
    )


def _html_ruta_caso(caso: dict) -> str:
    partes = []
    for paso in caso["pasos"]:
        n = len(paso["hallazgos"])
        hay_bloqueo = any(h["gravedad"] == "BLOQUEO" for h in paso["hallazgos"])
        if n:
            clase = "falla" if hay_bloqueo else "alerta"
            marca = ("×" if hay_bloqueo else "!") + (f" {n}" if n > 1 else "")
            detalle = ", ".join(h["codigo"] for h in paso["hallazgos"])
        else:
            clase, marca, detalle = "pasa", "✓", "sin hallazgos"
        titulo = f'{paso["gate"]} · {paso["nombre"]}: {detalle}'
        partes.append(
            f'<span class="paso-caso {clase}" title="{esc(titulo)}"><b>{esc(paso["gate"])}</b><i>{esc(marca)}</i></span>'
        )
    return '<div class="ruta-caso" aria-label="Puertas recorridas">' + '<span class="paso-flecha">›</span>'.join(partes) + "</div>"


def _html_caso(caso: dict, seguimiento: bool = True) -> str:
    color = _color_salida(caso["categoria"])
    n = len(caso["avisos"])
    cab = (
        '<div class="caja-tit"><span>'
        + ("Última clasificada" if seguimiento else "Caso seleccionado")
        + "</span>"
        + ("" if seguimiento else '<button class="link-btn" type="button" data-volver="1">Volver al seguimiento</button>')
        + "</div>"
    )
    if n:
        meta = (
            f'{esc(caso["sector"])} · {n} {"aviso" if n == 1 else "avisos"} · '
            f'Salida: {esc(ETQ_SALIDA[caso["categoria"]])}'
        )
        avisos = "".join(_html_aviso(a) for a in caso["avisos"])
    else:
        meta = "Sin hallazgos · Salida: contabilizar"
        avisos = '<div class="aviso"><p>Sin hallazgos. Pasó las seis puertas y va directo a contabilizar.</p></div>'
    nota = f'<div class="det-nota"><b>Ajuste pendiente:</b> {esc(caso["pendiente"])}</div>' if caso["pendiente"] else ""
    cuerpo = (
        '<div class="det-cab" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
        f'<span class="det-id" style="--lc:{color}"><span class="det-linea-dot"></span>{esc(caso["id"])}</span>'
        f'<span class="pill {caso["categoria"]}">{ETQ_PILL[caso["categoria"]]}</span></div>'
        f'<h3 class="det-titulo">{esc(caso["titulo"])}</h3>'
        f'<p class="det-meta">{meta}</p>'
        '<div class="ruta-caso-etq">Recorrido por las 6 puertas</div>'
        + _html_ruta_caso(caso)
        + avisos
        + nota
        + '<div class="det-pie"><span>El auditor acertó: esperado '
        + esc(caso["esperadoEstado"])
        + ", obtuvo "
        + esc(caso["estado"])
        + " · veredicto "
        + esc(caso["veredicto"])
        + "</span></div>"
    )
    return cab + '<div class="det-cuerpo">' + cuerpo + "</div>"


def _html_detalle_inicial(datos: dict) -> str:
    ultimo = max(datos["casos"], key=lambda c: c["tSalida"])
    return _html_caso(ultimo, True)


def _html_feed_item(caso: dict) -> str:
    return (
        f'<button class="feed-item" type="button" data-caso="{esc(caso["id"])}">'
        f'<span class="feed-hora">{_fmt(caso["tSalida"])}</span>'
        f'<span class="feed-tit"><b>{esc(caso["id"])}</b> {esc(caso["titulo"])}</span>'
        f'<span class="feed-sub"><span class="pill mini {caso["categoria"]}">{ETQ_FEED[caso["categoria"]]}</span>'
        f'<span>→ {esc(ETQ_SALIDA[caso["categoria"]])}</span></span></button>'
    )


def _html_subtitulo(datos: dict) -> str:
    total = len(datos["casos"])
    return (
        f"{total} facturas de prueba entran al motor, recorren las 6 puertas en orden y al final bajan a su bandeja: "
        "pasa limpia, bandeja de alertas o bandeja de rechazados. Si una puerta encuentra un fallo, el aviso cae al "
        "reparto y al área del responsable mientras la factura sigue su recorrido."
    )


def _html_metricas(casos: list[dict], resumen: dict) -> str:
    alertas = sum(1 for c in casos if c["categoria"] == "alerta")
    bloqueos = sum(1 for c in casos if c["categoria"] == "bloqueo")
    datos = [
        ("m-gen", resumen["casos"], "Generadas", "#8a94a6"),
        ("m-cla", resumen["casos"], "Clasificadas", "#5d697c"),
        ("m-lim", resumen["controles_limpios"], "Pasan limpias", "#16a06b"),
        ("m-ale", alertas, "Pasan con alerta", "#d89a1c"),
        ("m-blo", bloqueos, "Rechazadas", "#e04b44"),
        ("m-avi", resumen["avisos"], "Avisos a responsables", "#8f66ea"),
    ]
    return "\n".join(
        f'<div class="metrica" style="--mc:{color}"><span class="val" id="{idv}">{valor}</span>'
        f'<span class="etq">{etq}</span></div>'
        for idv, valor, etq, color in datos
    )


def _html_leyenda(datos: dict) -> str:
    items = [
        '<span class="item"><span class="glifo ficha-mini">C01</span><b>Factura:</b> recorre las 6 puertas</span>',
        '<span class="item"><span class="glifo aviso-mini">!</span><b>Aviso:</b> cae al reparto y al área de su responsable</span>',
        '<span class="sep"></span>',
    ]
    nombres_cortos = {"prov": "Proveedor", "teso": "Tesorería", "fisc": "Fiscalista", "sist": "Sistema"}
    for clave in CLAVES_AGENTE:
        L = datos["lineas"][clave]
        items.append(
            f'<span class="item"><span class="muestra" style="--lc:{L["color"]}"></span>'
            f'<b>{nombres_cortos[clave]}</b> {L["avisos"]} {"aviso" if L["avisos"] == 1 else "avisos"}</span>'
        )
    items.append('<span class="sep"></span>')
    items.append(
        '<span class="item"><span class="glifo"><svg width="15" height="15" viewBox="0 0 16 16">'
        '<circle cx="8" cy="8" r="6.2" fill="none" stroke="#c98a12" stroke-width="1.7" '
        'stroke-dasharray="3 2.3"/></svg></span>Ajuste pendiente (D05 · M04)</span>'
    )
    return "\n".join(items)


def _html_ticker_inicial(datos: dict) -> str:
    ultimo = max(datos["casos"], key=lambda c: c["tSalida"])
    return (
        '<span class="tick-etq"><i></i>En vivo</span>'
        f'<span class="tick-hora">{_fmt(ultimo["tSalida"])}</span>'
        f'<span class="tick-txt"><b>{esc(ultimo["id"])}</b> completa su recorrido</span>'
        f'<span class="pill mini {ultimo["categoria"]}">{ETQ_FEED[ultimo["categoria"]]}</span>'
        f'<span>→ {esc(ETQ_SALIDA[ultimo["categoria"]])}</span>'
    )


def _html_expedientes(datos: dict) -> str:
    bloques = []
    for categoria in ("limpia", "alerta", "bloqueo"):
        info = RESULTADOS_BASE[categoria]
        ids = datos["salidas"][categoria]["casos"]
        color = _color_salida(categoria)
        partes = [
            '<details class="exp"><summary>'
            f'<span style="width:9px;height:9px;border-radius:50%;display:inline-block;background:{color}"></span>'
            f'<b>{esc(info["titulo"])}</b><span class="resumen-exp">{len(ids)} {"factura" if len(ids) == 1 else "facturas"}</span></summary>'
        ]
        for cid in ids:
            c = next(x for x in datos["casos"] if x["id"] == cid)
            avisos = []
            for a in c["avisos"]:
                accion = f'<span class="acc">Acción: {esc(a["accion"])}</span>' if a["accion"] else ""
                avisos.append(
                    f'<p class="exp-aviso"><span class="cod">{esc(a["gate"])} · {esc(a["codigo"])} · {esc(a["gravedad"])}</span>'
                    f'{esc(a["texto"])}{accion}</p>'
                )
            if avisos:
                cuerpo = "".join(avisos)
            else:
                cuerpo = '<p class="exp-limpia">Sin hallazgos: pasa directo a contabilizar.</p>'
            nota = f'<p class="exp-nota">Ajuste pendiente: {esc(c["pendiente"])}</p>' if c["pendiente"] else ""
            partes.append(
                f'<div class="exp-caso"><h4><b>{esc(c["id"])}</b>'
                f'<span class="pill mini {c["categoria"]}">{ETQ_FEED[c["categoria"]]}</span>'
                f'<span class="tit">{esc(c["titulo"])}</span></h4>{cuerpo}{nota}</div>'
            )
        partes.append("</details>")
        bloques.append("".join(partes))
    return "\n".join(bloques)


# ---------------------------------------------------------------------------
# Ensamblado
# ---------------------------------------------------------------------------

def _etiqueta_semilla(datos: dict) -> tuple[str, str]:
    n = len(datos["casos"])
    if datos.get("esBase", True):
        return f"Base curada · {n} casos", f"Base · {n}"
    semilla = datos["semilla"]
    return f"Semilla {semilla} · {n} casos", f"Semilla {semilla} · {n}"


def _reemplazar(plantilla: str, reemplazos: dict[str, str]) -> str:
    html = plantilla
    for token, valor in reemplazos.items():
        html = html.replace("{{" + token + "}}", valor)
    pendientes = [t for t in reemplazos if "{{" + t + "}}" in html]
    if pendientes:
        raise ValueError(f"Quedaron marcadores sin reemplazar: {pendientes}")
    return html


def _datos_json(valor) -> str:
    return json.dumps(valor, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def _pie(datos: dict) -> str:
    r = datos["resumen"]
    if datos.get("esBase", True):
        revision = (
            "Revisión de responsables: Proveedor 27/27 PROCEDE · Tesorería 9/9 PROCEDE · "
            "Fiscalista 4/4 PROCEDE · Sistema validado. "
        )
    else:
        revision = (
            f"Semilla {datos['semilla']}: facturas, montos y cantidad generados de forma reproducible; "
            "la revisión de responsables de esta variante está pendiente. "
        )
    return (
        f'Fuente: <code>engine/simulador.py</code> · {r["veredictos_correctos"]}/{r["casos"]} '
        f'veredictos correctos · {r["avisos"]} avisos derivados. {revision}'
        "El recorrido es una reproducción paso a paso de la corrida real; para actualizarlo ejecuta "
        "<code>python panel_simulador.py</code>."
    )


def _render_panel(datos: dict) -> str:
    cuerpo = (RAIZ / "panel_cuerpo.html").read_text(encoding="utf-8")
    etiqueta, _ = _etiqueta_semilla(datos)
    resumen_datos = datos["resumen"]
    casos_ordenados = sorted(datos["casos"], key=lambda c: c["tSalida"])
    reemplazos = {
        "SEMILLA_ETQ": esc(etiqueta),
        "SUBTITULO": _html_subtitulo(datos),
        "METRICAS": _html_metricas(datos["casos"], resumen_datos),
        "TICKER": _html_ticker_inicial(datos),
        "LEYENDA": _html_leyenda(datos),
        "SVG": construir_svg(datos),
        "DETALLE": _html_detalle_inicial(datos),
        "FEED": "\n".join(_html_feed_item(c) for c in reversed(casos_ordenados)),
        "EXPEDIENTES": _html_expedientes(datos),
        "PIE": _pie(datos),
    }
    interior = _reemplazar(cuerpo, reemplazos)
    semilla = datos.get("semilla", 0)
    return f'<div class="panel" id="panel" data-semilla="{esc(semilla)}">\n{interior}</div>'


def _documento(datos: dict, panel_html: str, paneles_json: str, barra_semillas: str = "") -> str:
    plantilla = (RAIZ / "panel_plantilla.html").read_text(encoding="utf-8")
    css = (RAIZ / "panel_estilos.css").read_text(encoding="utf-8")
    js = (RAIZ / "panel_gui.js").read_text(encoding="utf-8")
    return _reemplazar(
        plantilla,
        {
            "CSS": css,
            "BARRA_SEMILLAS": barra_semillas,
            "PANEL": panel_html,
            "DATOS": _datos_json(datos),
            "PANELES": paneles_json,
            "JS": js,
        },
    )


def generar_html(datos: dict) -> str:
    """Documento de una sola corrida (sin selector de semillas)."""
    return _documento(datos, _render_panel(datos), "{}")


def generar_html_semillas(lista_datos: list[dict], inicial: int | None = None) -> str:
    """Documento con varias corridas y un selector de semilla que las intercambia."""
    if not lista_datos:
        raise ValueError("Se necesita al menos una corrida para armar el panel")
    preparados: dict[str, dict] = {}
    claves: list[str] = []
    for datos in lista_datos:
        clave = str(datos.get("semilla", 0))
        if clave in preparados:
            raise ValueError(f"Semilla repetida en el panel: {clave}")
        etiqueta, boton = _etiqueta_semilla(datos)
        claves.append(clave)
        preparados[clave] = {
            "etiqueta": etiqueta,
            "boton": boton,
            "html": _render_panel(datos),
            "datos": datos,
        }
    clave_inicial = str(inicial if inicial is not None else (0 if "0" in preparados else claves[0]))
    if clave_inicial not in preparados:
        clave_inicial = claves[0]
    botones = []
    for clave in claves:
        item = preparados[clave]
        activa = clave == clave_inicial
        botones.append(
            f'<button class="semilla-btn{" activa" if activa else ""}" type="button" '
            f'data-semilla="{esc(clave)}" aria-pressed="{"true" if activa else "false"}" '
            f'title="Ver {esc(item["etiqueta"])}">{esc(item["boton"])}</button>'
        )
    barra = (
        '<nav class="semillas" id="semillas" aria-label="Semillas del simulador">'
        '<span class="semillas-etq">Semilla de la corrida</span>'
        + "".join(botones)
        + '<span class="semillas-nota">Cambia la semilla para ver otras facturas, montos, casos y cantidad.</span>'
        "</nav>"
    )
    paneles_json = _datos_json(
        {clave: {"html": item["html"], "datos": item["datos"]} for clave, item in preparados.items()}
    )
    return _documento(preparados[clave_inicial]["datos"], preparados[clave_inicial]["html"], paneles_json, barra)


def generar_panel_publicado(semillas: list[int] | None = None) -> str:
    """Panel que se escribe en docs: incluye el tablero base y varias semillas."""
    elegidas = list(SEMILLAS_PANEL if semillas is None else semillas)
    return generar_html_semillas([construir_datos(s) for s in elegidas], inicial=0 if 0 in elegidas else elegidas[0])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    salida = SALIDA_POR_OMISION
    if "--salida" in argv:
        indice = argv.index("--salida")
        if indice + 1 >= len(argv):
            print("Falta la ruta después de --salida")
            return 2
        salida = Path(argv[indice + 1])
    semilla: int | None = None
    if "--semilla" in argv:
        indice = argv.index("--semilla")
        if indice + 1 >= len(argv):
            print("Falta un número después de --semilla")
            return 2
        try:
            semilla = int(argv[indice + 1])
        except ValueError:
            print(f"La semilla debe ser un número entero, no {argv[indice + 1]!r}")
            return 2

    if semilla is not None:
        datos = construir_datos(semilla)
        html = generar_html(datos)
        res = datos["resumen"]
        print(f"Panel escrito en {salida} (semilla {semilla})")
        print(
            f"Casos: {len(datos['casos'])} · avisos: {res['avisos']} · "
            f"veredictos correctos: {res['veredictos_correctos']}/{res['casos']}"
        )
        correcto = res["veredictos_correctos"] == res["casos"]
    else:
        corridas = [construir_datos(s) for s in SEMILLAS_PANEL]
        html = generar_html_semillas(corridas, inicial=0 if 0 in SEMILLAS_PANEL else SEMILLAS_PANEL[0])
        res = corridas[0]["resumen"]
        print(f"Panel escrito en {salida} (semillas {', '.join(str(s) for s in SEMILLAS_PANEL)})")
        print(
            "Casos por semilla: "
            + ", ".join(f"{c['semilla']}: {len(c['casos'])}" for c in corridas)
            + f" · avisos base: {res['avisos']} · veredictos base: {res['veredictos_correctos']}/{res['casos']}"
        )
        correcto = all(c["resumen"]["veredictos_correctos"] == c["resumen"]["casos"] for c in corridas)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(html, encoding="utf-8")
    return 0 if correcto else 1


if __name__ == "__main__":
    raise SystemExit(main())
