"""Panel web del simulador: diagrama de flujo y recorrido en vivo.

Genera un HTML autocontenido con la corrida real del simulador. El diagrama
muestra el proceso como cajas y nodos: las facturas entran por el inicio,
recorren las 6 puertas del motor en orden y salen limpias, con alerta o a la
bandeja de rechazados. Cuando una puerta encuentra un hallazgo, el aviso se
desvía al reparto y a la bandeja del responsable; la factura sigue su camino
hasta la última puerta, igual que en gates.py.

El panel reproduce la corrida paso a paso con fichas que avanzan por el flujo.

Uso:
    python panel_simulador.py
    python panel_simulador.py --salida ../docs/panel-simulador.html

No toca la red ni necesita dependencias fuera de la biblioteca estándar.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from html import escape
from pathlib import Path

from simulador import correr, resumen

RAIZ = Path(__file__).resolve().parent
SALIDA_POR_OMISION = RAIZ.parent / "docs" / "panel-simulador.html"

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
        "color": "#e04b44",
    },
    "teso": {
        "nombre": "Compras y tesorería",
        "agente": "Tesorería",
        "subtitulo": "Pagos, OC y tesorería",
        "color": "#2f7fe8",
    },
    "fisc": {
        "nombre": "Fiscalista",
        "agente": "Fiscalista",
        "subtitulo": "Tolerancias y reglas contables",
        "color": "#8f66ea",
    },
    "sist": {
        "nombre": "Sistema · Setup",
        "agente": "Sistema",
        "subtitulo": "Administrador de la configuración",
        "color": "#d89a1c",
    },
}

REVISION = {
    "prov": {"texto": "27/27 PROCEDE", "confirmados": 27, "total": 27},
    "teso": {"texto": "9/9 PROCEDE", "confirmados": 9, "total": 9},
    "fisc": {"texto": "4/4 PROCEDE", "confirmados": 4, "total": 4},
    "sist": {"texto": "Validado por PM", "confirmados": 1, "total": 1},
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
    },
    {
        "id": "G2",
        "nombre": "Vigencia",
        "sub": "La factura sigue vigente ante el SAT",
    },
    {
        "id": "G3",
        "nombre": "Cuadre aritmético",
        "sub": "Recalcula conceptos, impuestos, retenciones y total",
    },
    {
        "id": "G4",
        "nombre": "Conciliación y complementos",
        "sub": "OC, tolerancias del Setup, pagos, moneda y REP",
    },
    {
        "id": "G5",
        "nombre": "Categorización",
        "sub": "Busca la regla contable del gasto",
    },
    {
        "id": "G6",
        "nombre": "Pre-flight",
        "sub": "Confirma la cuenta contable antes de contabilizar",
    },
]

RESULTADOS_BASE = {
    "limpia": {
        "titulo": "Pasa limpia",
        "sub": "Directo a contabilizar, sin avisos",
        "etq": "SALIDA · LIMPIA",
    },
    "alerta": {
        "titulo": "Pasa con alerta",
        "sub": "Se contabiliza con aviso",
        "etq": "SALIDA · ALERTA",
    },
    "bloqueo": {
        "titulo": "Bandeja de rechazados",
        "sub": "No se contabiliza hasta corregir",
        "etq": "SALIDA · BLOQUEO",
    },
}

TITULOS_CORTOS = {
    "C01": "Servicio con OC y pago",
    "C02": "Honorarios con retenciones",
    "C03": "Servicio exento de IVA",
    "C04": "Nota de crédito con origen",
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
# ---------------------------------------------------------------------------
ANCHO = 1200
ALTO = 1310
EJE = 173  # centro del carril por donde viajan las fichas
CARRIL_FIN = 206  # borde derecho del carril dentro de cada caja
CAJA_X, CAJA_W = 140, 520
GATE_Y0, GATE_PASO, GATE_H = 140, 120, 94
GATE_CENTRO = 48  # del tope de la caja al centro del ramal de avisos
INICIO = {"x": 140, "y": 20, "w": 520, "h": 86}
TRONCO_X = 704
REPARTO = {"x": 760, "y": 140, "w": 420, "h": 96}
BANDEJAS_X, BANDEJAS_W = 760, 420
BANDEJA_Y0, BANDEJA_H, BANDEJA_PASO = 256, 92, 100
VEREDICTO = {"x": 760, "y": 672, "w": 420, "h": 132}
RECHAZO = {"x": 760, "y": 828, "w": 420, "h": 176}
ALERTA_OUT = {"x": 420, "y": 986, "w": 240, "h": 148}
LIMPIA_OUT = {"x": 23, "y": 1170, "w": 300, "h": 114}
D1 = {"x": 173, "y": 916, "hw": 152, "hh": 56}
D2 = {"x": 173, "y": 1060, "hw": 146, "hh": 56}
CHIP_W, CHIP_H, CHIP_GAP = 36, 17, 4

RITMO = {
    "separacion": GATE_PASO,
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
    "alerta": "Pasa con alerta",
    "bloqueo": "Bandeja de rechazados",
}


def esc(valor) -> str:
    return escape(str(valor), quote=True)


def _fmt(segundos: float) -> str:
    total = max(0, int(segundos))
    return f"{total // 60:02d}:{total % 60:02d}"


def _geometria() -> dict:
    # La ficha viaja en línea recta por el carril (x = EJE): su altura coincide
    # con el centro de cada puerta y con el centro de cada decisión.
    filas = {}
    puertas = {}
    for i, gate in enumerate(GATES_BASE):
        y = GATE_Y0 + i * GATE_PASO
        filas[gate["id"]] = y + GATE_CENTRO
        puertas[gate["id"]] = {
            "y": y,
            "alto": GATE_H,
            "centro": y + GATE_CENTRO,
            "fila": y + GATE_CENTRO,
        }
    bandejas = {}
    for i, clave in enumerate(CLAVES_AGENTE):
        y = BANDEJA_Y0 + i * BANDEJA_PASO
        bandejas[clave] = {
            "x": BANDEJAS_X,
            "y": y,
            "w": BANDEJAS_W,
            "h": BANDEJA_H,
            "cy": y + BANDEJA_H // 2,
        }
    return {
        "ancho": ANCHO,
        "alto": ALTO,
        "eje": EJE,
        "inicio_y": INICIO["y"] + INICIO["h"],
        "filas": filas,
        "puertas": puertas,
        "d1_y": D1["y"],
        "d2_y": D2["y"],
        "salidas": {
            "limpia": [EJE, LIMPIA_OUT["y"] - 4],
            "alerta": [ALERTA_OUT["x"] - 8, D2["y"]],
            "bloqueo": [RECHAZO["x"] - 8, D1["y"]],
        },
        "bandejas": bandejas,
        "reparto_x": REPARTO["x"],
    }


def _largo_ruta(categoria: str, geom: dict) -> float:
    inicio = geom["inicio_y"]
    if categoria == "bloqueo":
        x, _ = geom["salidas"]["bloqueo"]
        return (geom["d1_y"] - inicio) + (x - geom["eje"])
    if categoria == "alerta":
        x, _ = geom["salidas"]["alerta"]
        return (geom["d2_y"] - inicio) + abs(x - geom["eje"])
    return geom["salidas"]["limpia"][1] - inicio


def _tiempo_salida(indice: int, categoria: str, geom: dict) -> float:
    emision = indice * RITMO["separacion"] / RITMO["velocidad"]
    return emision + _largo_ruta(categoria, geom) / RITMO["velocidad"]


# ---------------------------------------------------------------------------
# Datos reales de la corrida
# ---------------------------------------------------------------------------

def construir_datos() -> dict:
    """Corre el simulador de verdad y arma los datos del panel."""
    resultados = correr()
    res = resumen(resultados)
    geom = _geometria()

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

        if cid not in TITULOS_CORTOS:
            raise ValueError(f"Falta título corto para {cid}")

        casos.append(
            {
                "id": cid,
                "titulo": c.titulo,
                "tituloCorto": TITULOS_CORTOS[cid],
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
        gate.update({"y": pos["y"], "centro": pos["centro"], "fila": pos["fila"]})
        if gate["recibidas"] != len(resultados):
            raise ValueError(f"{gate['id']}: no todas las facturas recorrieron la puerta")

    total_avisos = sum(g["avisos"] for g in gates)
    if total_avisos != res["avisos"]:
        raise ValueError(f"La suma de avisos por puerta ({total_avisos}) no coincide con el resumen ({res['avisos']})")

    return {
        "resumen": res,
        "lineas": lineas,
        "revision": REVISION,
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
        f'<line class="{clase}" x1="{x1}" y1="{y}" x2="{x2 - 8}" y2="{y}"/>'
        f'<polygon class="{clase}-punta" points="{x2},{y} {x2 - 8},{y - 5} {x2 - 8},{y + 5}"/>'
    )


def _carril_path(y: float, h: float, r: float = 16) -> str:
    """Franja izquierda de una caja, con las esquinas izquierdas redondeadas."""
    x0, x1 = CAJA_X, CARRIL_FIN
    return (
        f"M {x0 + r} {y} H {x1} V {y + h} H {x0 + r} "
        f"A {r} {r} 0 0 1 {x0} {y + h - r} V {y + r} A {r} {r} 0 0 1 {x0 + r} {y} Z"
    )


def _svg_inicio(datos: dict) -> str:
    total = len(datos["casos"])
    r = datos["resumen"]
    x, y, w, h = INICIO["x"], INICIO["y"], INICIO["w"], INICIO["h"]
    tx = x + 86
    return (
        '<g class="inicio" id="inicio">'
        f'<rect class="inicio-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="18"/>'
        f'<path class="inicio-carril" d="{_carril_path(y, h)}"/>'
        f'<line class="inicio-divisor" x1="{CARRIL_FIN}" y1="{y + 12}" x2="{CARRIL_FIN}" y2="{y + h - 12}"/>'
        f'<text class="inicio-etq" x="{tx}" y="{y + 23}">INICIO · SIMULADOR CFDI</text>'
        f'<text class="inicio-tit" x="{tx}" y="{y + 47}">{total} facturas de prueba entran al motor</text>'
        f'<text class="inicio-sub" x="{tx}" y="{y + 66}">'
        f'{r["controles"]} controles limpios · {r["defectos"]} con defectos o alertas · verdad escrita a mano</text>'
        "</g>"
    )


def _svg_puerta(gate: dict) -> str:
    gid = gate["id"]
    x, y, w, h = CAJA_X, gate["y"], CAJA_W, GATE_H
    c = gate["centro"]
    cx_badge = x + 86
    tx = x + 138
    etiqueta = (
        f'{gid} · {gate["nombre"]}: {gate["recibidas"]} recibidas, '
        f'{gate["con_hallazgo"]} con hallazgo, {gate["avisos"]} avisos'
    )
    return (
        f'<g class="gate" id="gate-{gid}" data-sel="gate:{gid}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">'
        f'<rect class="gate-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<path class="gate-carril" d="{_carril_path(y, h)}"/>'
        f'<line class="gate-divisor" x1="{CARRIL_FIN}" y1="{y + 12}" x2="{CARRIL_FIN}" y2="{y + h - 12}"/>'
        f'<rect class="gate-badge" x="{cx_badge}" y="{y + 14}" width="38" height="38" rx="11"/>'
        f'<text class="gate-badge-t" x="{cx_badge + 19}" y="{y + 38}" text-anchor="middle">{gid}</text>'
        f'<text class="gate-tit" x="{tx}" y="{y + 28}">{esc(gate["nombre"])}</text>'
        f'<text class="gate-sub" x="{tx}" y="{y + 45}">{esc(gate["sub"])}</text>'
        f'<text class="gate-cuenta" x="{tx}" y="{y + 64}">'
        f'Recibidas: <tspan id="gate-{gid}-rec">{gate["recibidas"]}</tspan> · '
        f'Con hallazgo: <tspan id="gate-{gid}-hall">{gate["con_hallazgo"]}</tspan> · '
        f'Avisos: <tspan id="gate-{gid}-av">{gate["avisos"]}</tspan></text>'
        f'<rect class="ramal-pill-caja" x="{TRONCO_X - 36}" y="{c - 21}" width="28" height="15" rx="7.5"/>'
        f'<text class="ramal-pill-t" id="gate-{gid}-pill" x="{TRONCO_X - 22}" y="{c - 10}" '
        f'text-anchor="middle">{gate["avisos"]}</text>'
        "</g>"
    )


def _svg_reparto(datos: dict) -> str:
    x, y, w, h = REPARTO["x"], REPARTO["y"], REPARTO["w"], REPARTO["h"]
    total = datos["resumen"]["avisos"]
    return (
        f'<g class="reparto" id="reparto">'
        f'<rect class="reparto-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
        f'<text class="reparto-etq" x="{x + 22}" y="{y + 24}">REPARTO DE AVISOS</text>'
        f'<text class="reparto-tit" x="{x + 22}" y="{y + 48}">Un aviso por hallazgo, a su responsable</text>'
        f'<text class="reparto-sub" x="{x + 22}" y="{y + 66}">Si una puerta falla, el aviso se desvía; la factura sigue.</text>'
        f'<text class="reparto-pie" x="{x + 22}" y="{y + 85}">'
        f'<tspan id="reparto-n">{total}</tspan> / {total} avisos enviados a bandeja</text>'
        "</g>"
    )


def _svg_bandeja(clave: str, datos: dict) -> str:
    L = datos["lineas"][clave]
    rev = datos["revision"][clave]
    pos = datos["geom"]["bandejas"][clave]
    x, y, w, h = pos["x"], pos["y"], pos["w"], pos["h"]
    color = L["color"]
    badge = f'✓ {rev["texto"]}'
    ancho_badge = max(112, int(len(badge) * 6.9 + 22))
    etiqueta = f'{L["nombre"]}: {L["avisos"]} avisos en {L["casos"]} casos. Revisión: {rev["texto"]}'
    partes = [
        f'<g class="bandeja {clave}" id="bandeja-{clave}" data-sel="actor:{clave}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">',
        f'<rect class="bandeja-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="14"/>',
        f'<rect class="bandeja-filo" x="{x}" y="{y + 12}" width="5" height="{h - 24}" rx="2.5" fill="{color}"/>',
        f'<circle cx="{x + 25}" cy="{y + 22}" r="5" fill="{color}"/>',
        f'<text class="bandeja-nombre" x="{x + 37}" y="{y + 26.5}">{esc(L["nombre"])}</text>',
        f'<text class="bandeja-cuenta" x="{x + w - 18}" y="{y + 31}" text-anchor="end">'
        f'<tspan id="bandeja-{clave}-n">{L["avisos"]}</tspan></text>',
        f'<text class="bandeja-total" x="{x + w - 18}" y="{y + 47}" text-anchor="end">'
        f'/ {L["avisos"]} avisos · {L["casos"]} {"caso" if L["casos"] == 1 else "casos"}</text>',
        f'<text class="bandeja-sub" x="{x + 22}" y="{y + 43}">{esc(L["subtitulo"])}</text>',
        f'<rect class="bandeja-badge" x="{x + 22}" y="{y + 51}" width="{ancho_badge}" height="20" rx="10"/>',
        f'<text class="bandeja-badge-t" x="{x + 32}" y="{y + 64.5}">{esc(badge)}</text>',
    ]
    if clave == "teso":
        partes.append(
            f'<text class="bandeja-pend" x="{x + 22 + ancho_badge + 8}" y="{y + 64.5}">Por decidir: M04 · D05</text>'
        )
    partes.extend(
        [
            f'<rect class="bandeja-barra" x="{x + 22}" y="{y + h - 17}" width="{w - 44}" height="5" rx="2.5"/>',
            f'<rect class="bandeja-avance" id="barra-{clave}" x="{x + 22}" y="{y + h - 17}" '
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
        f'<text class="veredicto-etq" x="{x + 22}" y="{y + 24}">VEREDICTO DEL SIMULADOR</text>'
        f'<text class="veredicto-big" x="{x + 22}" y="{y + 58}">{r["veredictos_correctos"]}/{total}</text>'
        f'<text class="veredicto-mid" x="{x + 120}" y="{y + 55}">aciertos del auditor</text>'
        f'<text class="veredicto-linea" x="{x + 22}" y="{y + 84}">'
        f'{r["controles_limpios"]}/{r["controles"]} controles limpios sin falsos positivos</text>'
        f'<text class="veredicto-linea" x="{x + 22}" y="{y + 102}">'
        f'{r["defectos_detectados"]}/{r["defectos"]} defectos o alertas detectados</text>'
        f'<text class="veredicto-nota" x="{x + 22}" y="{y + 120}">'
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
    etiqueta = f'{info["titulo"]}: {n} de {total} facturas'
    partes = [
        f'<g class="salida {categoria}" id="salida-{categoria}" data-sel="outcome:{categoria}" tabindex="0" role="button" '
        f'aria-label="{esc(etiqueta)}">',
        f'<rect class="salida-caja" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>',
        f'<text class="salida-etq" x="{x + 16}" y="{y + 24}" fill="{color}">{esc(info["etq"])}</text>',
        f'<text class="salida-tit" x="{x + 16}" y="{y + 47}">{esc(info["titulo"])}</text>',
        f'<text class="salida-cuenta" x="{x + w - 16}" y="{y + 49}" text-anchor="end">'
        f'<tspan id="out-{categoria}-n">{n}</tspan><tspan class="salida-de"> / {total}</tspan></text>',
        f'<text class="salida-sub" x="{x + 16}" y="{y + 63}">{esc(info["sub"])}</text>',
    ]
    for i, cid in enumerate(datos["salidas"][categoria]["casos"]):
        fila, col = divmod(i, columnas)
        caso = next(c for c in datos["casos"] if c["id"] == cid)
        partes.append(_svg_chip(cid, caso["titulo"], x0 + col * (CHIP_W + CHIP_GAP), chips_y + fila * (CHIP_H + 4), caso["pendiente"]))
    for i, linea in enumerate(pie):
        partes.append(f'<text class="salida-pie" x="{x + 16}" y="{pie_y + i * 13}">{esc(linea)}</text>')
    partes.append("</g>")
    return "".join(partes)


def construir_svg(datos: dict) -> str:
    geom = datos["geom"]
    g6_y, g6_h = geom["puertas"]["G6"]["y"], GATE_H
    partes: list[str] = [
        f'<svg id="mapa" class="mapa" viewBox="0 0 {ANCHO} {ALTO}" role="img" '
        'aria-label="Diagrama de flujo: las facturas recorren seis puertas y salen limpias, con alerta o a la bandeja de rechazados" '
        'xmlns="http://www.w3.org/2000/svg">',
        "<title>Diagrama de flujo de la auditoría CFDI</title>",
        "<desc>Cada factura entra por el inicio, pasa por las seis puertas en orden y termina en una de tres salidas. "
        "Si una puerta encuentra un hallazgo, el aviso se desvía al responsable y la factura continúa.</desc>",
    ]

    # 1. Flechas principales y ramales de avisos (debajo de las cajas).
    y_rep = REPARTO["y"] + REPARTO["h"] // 2
    partes.append(_flecha_v(EJE, INICIO["y"] + INICIO["h"], GATE_Y0))
    for i in range(len(GATES_BASE) - 1):
        y = GATE_Y0 + i * GATE_PASO
        partes.append(_flecha_v(EJE, y + GATE_H, y + GATE_PASO))
    partes.append(_flecha_v(EJE, g6_y + g6_h, D1["y"] - D1["hh"]))

    for i in range(len(GATES_BASE)):
        c = GATE_Y0 + i * GATE_PASO + GATE_CENTRO
        partes.append(f'<line class="ramal" x1="{CAJA_X + CAJA_W}" y1="{c}" x2="{TRONCO_X}" y2="{c}"/>')
    partes.append(f'<path class="ramal" d="M {TRONCO_X} {GATE_Y0 + 5 * GATE_PASO + GATE_CENTRO} L {TRONCO_X} {y_rep} L {REPARTO["x"] - 8} {y_rep}"/>')
    partes.append(f'<polygon class="ramal-punta" points="{REPARTO["x"]},{y_rep} {REPARTO["x"] - 8},{y_rep - 5} {REPARTO["x"] - 8},{y_rep + 5}"/>')

    # Abanico del reparto a las bandejas.
    for clave in CLAVES_AGENTE:
        cy = geom["bandejas"][clave]["cy"]
        inicio_x, inicio_y = REPARTO["x"] + 18, REPARTO["y"] + REPARTO["h"]
        fin_x = BANDEJAS_X - 9
        partes.append(
            f'<path class="ramal" d="M {inicio_x} {inicio_y} C {inicio_x - 34} {inicio_y + 8}, '
            f'{fin_x - 6} {cy - 14}, {fin_x} {cy}"/>'
        )
        partes.append(f'<polygon class="ramal-punta" points="{BANDEJAS_X},{cy} {fin_x},{cy - 4.5} {fin_x},{cy + 4.5}"/>')

    # Decisiones finales.
    partes.append(_flecha_v(EJE, D1["y"] + D1["hh"], D2["y"] - D2["hh"]))
    partes.append(_flecha_h(D1["y"], EJE + D1["hw"], RECHAZO["x"]))
    partes.append(_flecha_h(D2["y"], EJE - D2["hw"], ALERTA_OUT["x"] + ALERTA_OUT["w"]))
    partes.append(_flecha_v(EJE, D2["y"] + D2["hh"], LIMPIA_OUT["y"]))

    # 2. Cajas del flujo principal.
    partes.append(_svg_inicio(datos))
    for gate in datos["gates"]:
        partes.append(_svg_puerta(gate))

    total = len(datos["casos"])
    no_bloqueo = total - datos["salidas"]["bloqueo"]["n"]
    clean = datos["salidas"]["limpia"]["n"]
    alerta = datos["salidas"]["alerta"]["n"]
    decisiones = [
        _svg_decision(D1["x"], D1["y"], D1["hw"], D1["hh"], "¿Algún bloqueo?", "d1-si", "d1-no", datos["salidas"]["bloqueo"]["n"], no_bloqueo, "bloqueo"),
        _svg_decision(D2["x"], D2["y"], D2["hw"], D2["hh"], "¿Alguna alerta?", "d2-si", "d2-no", alerta, clean, "alerta"),
    ]

    # Etiquetas de los ramales de decisión.
    x_si_bloqueo = (D1["x"] + D1["hw"] + RECHAZO["x"]) / 2
    x_si_alerta = (D2["x"] + D2["hw"] + ALERTA_OUT["x"]) / 2
    partes.append(f'<text class="etq-flujo" x="{x_si_bloqueo:.0f}" y="{D1["y"] - 10}" text-anchor="middle">Sí · bloqueo</text>')
    partes.append(f'<text class="etq-flujo" x="{EJE + 12}" y="{(D1["y"] + D1["hh"] + D2["y"] - D2["hh"]) / 2 + 4}">No</text>')
    partes.append(f'<text class="etq-flujo" x="{x_si_alerta:.0f}" y="{D2["y"] - 11}" text-anchor="middle">Sí</text>')
    partes.append(f'<text class="etq-flujo" x="{EJE + 12}" y="{(D2["y"] + D2["hh"] + LIMPIA_OUT["y"]) / 2 + 4}">No</text>')

    # Salidas.
    partes.append(
        _svg_salida(
            datos,
            "alerta",
            ALERTA_OUT,
            columnas=4,
            x0=ALERTA_OUT["x"] + 16,
            chips_y=ALERTA_OUT["y"] + 78,
            pie=["La alerta no detiene el proceso:", "el aviso ya salió al responsable."],
            pie_y=ALERTA_OUT["y"] + 117,
        )
    )
    partes.append(
        _svg_salida(
            datos,
            "limpia",
            LIMPIA_OUT,
            columnas=7,
            x0=LIMPIA_OUT["x"] + 12,
            chips_y=LIMPIA_OUT["y"] + 76,
            pie=[],
        )
    )
    partes.append(
        _svg_salida(
            datos,
            "bloqueo",
            RECHAZO,
            columnas=8,
            x0=RECHAZO["x"] + 22,
            chips_y=RECHAZO["y"] + 74,
            pie=["D05 y M04: ajuste pendiente marcado en ámbar."],
            pie_y=RECHAZO["y"] + 164,
        )
    )

    # 3. Columna derecha: reparto, bandejas y veredicto.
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
        f"{total} facturas de prueba entran al motor, recorren las 6 puertas en orden y salen limpias, "
        "con alerta o a la bandeja de rechazados. Si una puerta encuentra un fallo, el aviso se desvía "
        "al responsable mientras la factura sigue su camino."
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
    items = []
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
    items.append(
        '<span class="item"><span class="glifo"><svg width="22" height="12" viewBox="0 0 22 12">'
        '<line x1="1" y1="6" x2="21" y2="6" stroke="#94a3b8" stroke-width="1.6" stroke-dasharray="4 4"/></svg></span>'
        "Aviso desviado</span>"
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

def generar_html(datos: dict) -> str:
    plantilla = (RAIZ / "panel_plantilla.html").read_text(encoding="utf-8")
    css = (RAIZ / "panel_estilos.css").read_text(encoding="utf-8")
    js = (RAIZ / "panel_gui.js").read_text(encoding="utf-8")

    resumen_datos = datos["resumen"]
    casos_ordenados = sorted(datos["casos"], key=lambda c: c["tSalida"])
    ultimo = casos_ordenados[-1]

    datos_json = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    pie = (
        f'Fuente: <code>engine/simulador.py</code> · {resumen_datos["veredictos_correctos"]}/{resumen_datos["casos"]} '
        f'veredictos correctos · {resumen_datos["avisos"]} avisos derivados. Revisión de responsables: '
        "Proveedor 27/27 PROCEDE · Tesorería 9/9 PROCEDE · Fiscalista 4/4 PROCEDE · Sistema validado. "
        "El recorrido es una reproducción paso a paso de la corrida real; para actualizarlo ejecuta "
        "<code>python panel_simulador.py</code>."
    )

    reemplazos = {
        "CSS": css,
        "SUBTITULO": _html_subtitulo(datos),
        "METRICAS": _html_metricas(datos["casos"], resumen_datos),
        "TICKER": _html_ticker_inicial(datos),
        "LEYENDA": _html_leyenda(datos),
        "SVG": construir_svg(datos),
        "DETALLE": _html_detalle_inicial(datos),
        "FEED": "\n".join(_html_feed_item(c) for c in reversed(casos_ordenados)),
        "EXPEDIENTES": _html_expedientes(datos),
        "PIE": pie,
        "DATOS": datos_json,
        "JS": js,
    }
    html = plantilla
    for token, valor in reemplazos.items():
        html = html.replace("{{" + token + "}}", valor)
    pendientes = [t for t in reemplazos if "{{" + t + "}}" in html]
    if pendientes:
        raise ValueError(f"Quedaron marcadores sin reemplazar: {pendientes}")
    return html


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
    datos = construir_datos()
    html = generar_html(datos)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(html, encoding="utf-8")
    res = datos["resumen"]
    print(f"Panel escrito en {salida}")
    print(
        f"Casos: {len(datos['casos'])} · avisos: {res['avisos']} · "
        f"veredictos correctos: {res['veredictos_correctos']}/{res['casos']}"
    )
    return 0 if res["veredictos_correctos"] == res["casos"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
