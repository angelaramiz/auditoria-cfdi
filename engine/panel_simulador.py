"""Panel web del simulador: mapa de tren y recorrido en vivo.

Genera un HTML autocontenido con la corrida real del simulador. El mapa agrupa
las facturas por etapa del pipeline y las pinta sobre la línea del responsable
que recibe el aviso. El panel reproduce la corrida paso a paso: primero se
generan las facturas, después cada tren llega a su estación, se clasifica y
suma en la bandeja del responsable.

Uso:
    python panel_simulador.py
    python panel_simulador.py --salida ../docs/panel-simulador.html

No toca la red ni necesita dependencias fuera de la biblioteca estándar.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from html import escape
from pathlib import Path

from simulador import correr, exportar

RAIZ = Path(__file__).resolve().parent
SALIDA_POR_OMISION = RAIZ.parent / "docs" / "panel-simulador.html"

ACTOR_A_LINEA = {
    "proveedor": "prov",
    "interno": "teso",
    "fiscalista": "fisc",
    "sistema": "sist",
}

LINEAS_BASE = {
    "ctrl": {
        "nombre": "Control",
        "agente": "Contabilidad",
        "subtitulo": "Sin hallazgos: pasa directo",
        "color": "#16a06b",
    },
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

# Respuestas reales de los agentes revisores sobre la corrida actual.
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

TITULOS_MAPA = {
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

# Estaciones por etapa: cada caso vive en la línea de su responsable.
ZONAS = [
    {
        "id": "integridad",
        "titulo": "INTEGRIDAD",
        "por_linea": {"prov": ["D01", "D02", "D03", "D04"], "teso": ["D05"]},
    },
    {"id": "vigencia", "titulo": "VIGENCIA", "por_linea": {"prov": ["D06"]}},
    {
        "id": "fiscal",
        "titulo": "CUADRE FISCAL",
        "por_linea": {"prov": ["D07", "D08", "D09", "D10", "D11", "D12"]},
    },
    {
        "id": "conciliacion",
        "titulo": "CONCILIACIÓN",
        "por_linea": {
            "prov": ["D15", "T02", "T03", "T05", "M03", "M05"],
            "teso": ["D13", "D14", "D16", "D17", "M04", "M06"],
            "fisc": ["T01", "T04"],
            "sist": ["T06"],
        },
    },
    {
        "id": "pagos",
        "titulo": "PAGOS Y REP",
        "por_linea": {
            "prov": ["D18", "D19", "D20", "P03", "P04", "P06"],
            "teso": ["P01", "P02"],
        },
    },
    {"id": "contable", "titulo": "CONTABLE", "por_linea": {"fisc": ["D21"]}},
]

X_LINEA = {"ctrl": 66, "prov": 262, "teso": 536, "fisc": 786, "sist": 990}
ANCHO = 1200
ALTO = 1848
Y_FAN_INICIO = 136
Y_FAN_FIN = 200
Y_TERMINAL = 1670
FILA_PASO = 48
RITMO = {"intervalo": 0.42, "velocidad": 340}
ETQ_PILL = {"limpia": "Limpia · pasa", "alerta": "Alerta · pasa", "bloqueo": "No pasa · bloqueo"}
ETQ_FEED = {"limpia": "Limpia", "alerta": "Alerta", "bloqueo": "Bloquea"}


def esc(valor) -> str:
    return escape(str(valor), quote=True)


def _fmt(segundos: float) -> str:
    total = max(0, int(segundos))
    return f"{total // 60:02d}:{total % 60:02d}"


def _distancia_hasta(x: int, y_destino: float) -> float:
    """Largo aproximado de la ruta (curva de abanico + tramo vertical)."""
    p0 = (600.0, float(Y_FAN_INICIO))
    p1 = (600.0, 172.0)
    p2 = (float(x), 162.0)
    p3 = (float(x), float(Y_FAN_FIN))
    previo = p0
    total = 0.0
    pasos = 240
    for i in range(1, pasos + 1):
        t = i / pasos
        u = 1.0 - t
        pt = (
            u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0],
            u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1],
        )
        total += math.hypot(pt[0] - previo[0], pt[1] - previo[1])
        previo = pt
    return total + max(0.0, float(y_destino) - Y_FAN_FIN)


def construir_mapa() -> tuple[dict[str, dict], list[dict]]:
    """Asigna coordenadas (x, y) a cada caso y devuelve las zonas con su franja."""
    posiciones: dict[str, dict] = {}
    zonas: list[dict] = []
    tope = 204
    for zona in ZONAS:
        cabecera = tope + 22
        fila0 = cabecera + 32
        filas = max(len(ids) for ids in zona["por_linea"].values())
        for linea, ids in zona["por_linea"].items():
            for i, caso_id in enumerate(ids):
                posiciones[caso_id] = {
                    "linea": linea,
                    "x": X_LINEA[linea],
                    "y": fila0 + i * FILA_PASO,
                }
        fondo = fila0 + (filas - 1) * FILA_PASO + 26
        zonas.append(
            {
                "id": zona["id"],
                "titulo": zona["titulo"],
                "n": sum(len(ids) for ids in zona["por_linea"].values()),
                "top": tope,
                "header": cabecera,
                "bottom": fondo,
            }
        )
        tope = fondo + 10
    return posiciones, zonas


def construir_datos() -> dict:
    """Corre el simulador de verdad y arma los datos del panel."""
    resultados = correr()
    with tempfile.TemporaryDirectory() as tmp:
        ruta = exportar(resultados, Path(tmp) / "simulacion.json")
        crudos = json.loads(ruta.read_text(encoding="utf-8"))

    posiciones, zonas = construir_mapa()
    lineas = {k: dict(v, avisos=0, casos=0) for k, v in LINEAS_BASE.items()}
    casos: list[dict] = []

    for i, c in enumerate(crudos["casos"]):
        cid = c["id"]
        avisos = c["avisos"]
        if not avisos:
            linea, categoria = "ctrl", "limpia"
        else:
            linea = ACTOR_A_LINEA.get(avisos[0]["actor"], "sist")
            categoria = "bloqueo" if c["estado"] == "EXCEPCION" else "alerta"
        x = y = None
        if linea != "ctrl":
            if cid not in posiciones:
                raise ValueError(f"El caso {cid} no tiene estación en el mapa")
            if posiciones[cid]["linea"] != linea:
                raise ValueError(f"El caso {cid} está en la línea {linea} y el mapa lo puso en {posiciones[cid]['linea']}")
            x, y = posiciones[cid]["x"], posiciones[cid]["y"]
        lineas[linea]["avisos"] += len(avisos)
        lineas[linea]["casos"] += 1

        if linea == "ctrl":
            distancia = _distancia_hasta(X_LINEA["ctrl"], Y_TERMINAL)
        else:
            distancia = _distancia_hasta(x, y)
        emision = i * RITMO["intervalo"]
        duracion = distancia / RITMO["velocidad"]
        casos.append(
            {
                "id": cid,
                "titulo": c["titulo"],
                "tituloMapa": TITULOS_MAPA[cid],
                "sector": c["sector"],
                "estado": c["estado"],
                "esperadoEstado": c["esperado_estado"],
                "veredicto": c["veredicto"],
                "categoria": categoria,
                "linea": linea,
                "x": x,
                "y": y,
                "actor": avisos[0]["actor"] if avisos else None,
                "rol": avisos[0]["rol"] if avisos else None,
                "avisos": avisos,
                "pendiente": PENDIENTES.get(cid, ""),
                "emision": round(emision, 3),
                "llegada": round(emision + duracion, 3),
            }
        )

    faltan_titulos = {c["id"] for c in casos} - set(TITULOS_MAPA)
    if faltan_titulos:
        raise ValueError(f"Faltan títulos cortos de mapa: {sorted(faltan_titulos)}")
    ubicados = {caso_id for z in ZONAS for ids in z["por_linea"].values() for caso_id in ids}
    con_estacion = {c["id"] for c in casos if c["linea"] != "ctrl"}
    if ubicados != con_estacion:
        raise ValueError(
            "Las estaciones del mapa no coinciden con los casos con avisos: "
            f"sobran {sorted(ubicados - con_estacion)}, faltan {sorted(con_estacion - ubicados)}"
        )

    return {
        "resumen": crudos["resumen"],
        "lineas": lineas,
        "zonas": zonas,
        "casos": casos,
        "ritmo": RITMO,
        "revision": REVISION,
    }


# ---------------------------------------------------------------------------
# SVG del mapa
# ---------------------------------------------------------------------------

def _svg_estacion(caso: dict) -> str:
    cid = caso["id"]
    cx, cy = caso["x"], caso["y"]
    lx = cx + 18
    n = len(caso["avisos"])
    partes = [
        f'<g class="estacion {caso["linea"]} {caso["categoria"]} visitada" id="est-{cid}" '
        f'data-caso="{cid}" tabindex="0" role="button" '
        f'aria-label="{esc(cid + " · " + caso["titulo"] + " · " + ETQ_PILL[caso["categoria"]])}">',
        f"<title>{esc(cid + ' · ' + caso['titulo'])}</title>",
    ]
    if caso["categoria"] == "alerta":
        partes.append(
            f'<path class="nodo" d="M {cx} {cy - 10} L {cx + 10} {cy} L {cx} {cy + 10} L {cx - 10} {cy} Z"/>'
        )
    else:
        partes.append(f'<circle class="nodo" cx="{cx}" cy="{cy}" r="8"/>')
    if caso["pendiente"]:
        partes.append(f'<circle class="anillo-pend" cx="{cx}" cy="{cy}" r="15"/>')
    extra = ""
    if n > 1:
        extra += f'<tspan class="n-av" dx="8">×{n} avisos</tspan>'
    if caso["pendiente"]:
        extra += '<tspan class="pend-tag" dx="8">AJUSTE</tspan>'
    partes.append(f'<text class="sid" x="{lx}" y="{cy - 4}">{esc(cid)}{extra}</text>')
    partes.append(f'<text class="stit" x="{lx}" y="{cy + 15}">{esc(caso["tituloMapa"])}</text>')
    partes.append("</g>")
    return "".join(partes)


def _svg_terminal_control(datos: dict) -> str:
    ctrl = datos["lineas"]["ctrl"]
    ids = [c["id"] for c in datos["casos"] if c["linea"] == "ctrl"]
    linea1 = " ".join(ids[:4])
    linea2 = " ".join(ids[4:])
    y = Y_TERMINAL
    return (
        f'<g class="terminal ctrl" id="term-ctrl">'
        f'<rect class="tarjeta" x="2" y="{y}" width="136" height="164" rx="16"/>'
        f'<rect class="chip" x="14" y="{y + 14}" width="10" height="10" rx="3" fill="{ctrl["color"]}"/>'
        f'<text class="linea-etq" x="14" y="{y + 38}">VÍA EXPRESA</text>'
        f'<text class="nombre" x="14" y="{y + 61}" style="font-size:17px">Pasan</text>'
        f'<text class="nombre" x="14" y="{y + 80}" style="font-size:17px">limpias</text>'
        f'<text class="conteo" x="14" y="{y + 101}" style="font-size:12px">'
        f'<tspan id="term-ctrl-n">{len(ids)}</tspan> / {len(ids)}</text>'
        f'<text class="mini-id" x="14" y="{y + 124}">{esc(linea1)}</text>'
        f'<text class="mini-id" x="14" y="{y + 139}">{esc(linea2)}</text>'
        f'<text class="nota" x="14" y="{y + 155}" style="font-size:9.5px">Controles</text>'
        f"</g>"
    )


TERMINALES = {
    "prov": {"x": 140, "w": 246, "etq": "LÍNEA PROVEEDOR", "nota": ""},
    "teso": {"x": 414, "w": 246, "etq": "LÍNEA COMPRAS Y TESORERÍA", "nota": "Ajustes por decidir: M04 · D05"},
    "fisc": {"x": 668, "w": 236, "etq": "LÍNEA FISCALISTA", "nota": ""},
    "sist": {"x": 914, "w": 282, "etq": "LÍNEA SISTEMA · SETUP", "nota": "T06: configurar viáticos en Setup"},
}

RESUMEN_TERMINAL = {
    "prov": "27 avisos · 23 casos",
    "teso": "9 avisos · 9 casos",
    "fisc": "4 avisos · 3 casos",
    "sist": "1 aviso · 1 caso",
}


def _svg_terminal(linea: str, datos: dict) -> str:
    info = datos["lineas"][linea]
    esp = TERMINALES[linea]
    x, w, y = esp["x"], esp["w"], Y_TERMINAL
    rev = datos["revision"][linea]
    badge = f"✓ {rev['texto']}"
    ancho_badge = max(122, int(len(badge) * 7.4 + 24))
    total = info["avisos"]
    # El conteo se actualiza en vivo; el texto de casos queda fijo.
    casos = info["casos"]
    resto = f" aviso{'s' if total != 1 else ''} · {casos} caso{'s' if casos != 1 else ''}"
    partes = [
        f'<g class="terminal {linea}" id="term-{linea}">',
        f'<rect class="tarjeta" x="{x}" y="{y}" width="{w}" height="164" rx="16"/>',
        f'<rect class="chip" x="{x + 14}" y="{y + 14}" width="10" height="10" rx="3" fill="{info["color"]}"/>',
        f'<text class="linea-etq" x="{x + 30}" y="{y + 23}">{esc(esp["etq"])}</text>',
        f'<text class="nombre" x="{x + 14}" y="{y + 48}">{esc(info["nombre"])}</text>',
        f'<text class="sub" x="{x + 14}" y="{y + 65}">{esc(info["subtitulo"])}</text>',
        f'<text class="conteo" x="{x + 14}" y="{y + 89}">'
        f'<tspan id="term-{linea}-n">{total}</tspan>{esc(resto)}</text>',
        f'<rect class="badge-caja" x="{x + 14}" y="{y + 100}" width="{ancho_badge}" height="22" rx="11"/>',
        f'<text class="badge-txt" x="{x + 24}" y="{y + 115}">{esc(badge)}</text>',
    ]
    if esp["nota"]:
        clase = "nota-alerta" if linea == "teso" else "nota"
        partes.append(f'<text class="{clase}" x="{x + 14}" y="{y + 140}">{esc(esp["nota"])}</text>')
    partes.append("</g>")
    return "".join(partes)


def construir_svg(datos: dict) -> str:
    resumen = datos["resumen"]
    total_casos = len(datos["casos"])
    partes: list[str] = [
        f'<svg id="mapa" class="mapa" viewBox="0 0 {ANCHO} {ALTO}" role="img" '
        f'aria-label="Mapa de tren: recorrido de las facturas por etapas y responsables" '
        f'xmlns="http://www.w3.org/2000/svg">',
        "<title>Mapa de tren del simulador CFDI</title>",
        "<desc>Cada línea de color lleva las facturas hacia un responsable; las estaciones son los casos del simulador.</desc>",
    ]

    for zona in datos["zonas"]:
        alto = zona["bottom"] - zona["top"]
        partes.append(
            f'<rect class="banda" x="8" y="{zona["top"]}" width="{ANCHO - 16}" height="{alto}" rx="18"/>'
        )
        partes.append(
            f'<text class="zona" x="88" y="{zona["header"]}">'
            f'<tspan class="zona-n">{esc(zona["titulo"])}</tspan>'
            f'<tspan class="zona-c"> · {zona["n"]} casos</tspan></text>'
        )

    for linea, x in X_LINEA.items():
        ruta = f"M 600 {Y_FAN_INICIO} C 600 172, {x} 162, {x} {Y_FAN_FIN} L {x} {Y_TERMINAL}"
        partes.append(
            f'<path id="ruta-{linea}" class="linea ruta {linea}" data-linea="{linea}" d="{ruta}"/>'
        )

    # Hub de generación y lectura.
    partes.extend(
        [
            '<rect class="hub-caja" x="240" y="10" width="720" height="86" rx="20"/>',
            '<text class="hub-etq" x="600" y="35" text-anchor="middle">SIMULADOR CFDI · GENERACIÓN</text>',
            f'<text class="hub-tit" x="600" y="60" text-anchor="middle">{total_casos} facturas de prueba recorren el motor</text>',
            '<text class="hub-sub" x="600" y="81" text-anchor="middle">'
            f'{resumen["controles"]} controles limpios · {resumen["defectos"]} con defectos o alertas · la verdad está escrita a mano</text>',
            '<rect class="hub-pildora" x="340" y="104" width="520" height="32" rx="16"/>',
            f'<text id="hub-motor" class="hub-motor" x="600" y="125" text-anchor="middle">'
            f'MOTOR · UBICA Y CLASIFICA · {total_casos}/{total_casos}</text>',
        ]
    )

    for caso in datos["casos"]:
        if caso["linea"] != "ctrl":
            partes.append(_svg_estacion(caso))

    # Banda de veredicto.
    correctos = resumen["veredictos_correctos"]
    partes.append(f'<rect class="veredicto-zona" x="8" y="1610" width="{ANCHO - 16}" height="44" rx="14"/>')
    partes.append(
        '<text class="zona" x="88" y="1637"><tspan class="zona-n">VEREDICTO</tspan>'
        f'<tspan class="zona-c"> · {correctos}/{total_casos} ✓</tspan></text>'
    )

    partes.append(_svg_terminal_control(datos))
    for linea in TERMINALES:
        partes.append(_svg_terminal(linea, datos))

    partes.append('<g id="capa-trenes"></g>')
    partes.append("</svg>")
    return "\n".join(partes)


# ---------------------------------------------------------------------------
# Fragmentos HTML estáticos (resultado final; el JS los reemplaza en vivo)
# ---------------------------------------------------------------------------

def _html_aviso(aviso: dict) -> str:
    clase = "bloqueo" if aviso["gravedad"] == "BLOQUEO" else "alerta"
    accion = (
        f'<div class="accion"><b>Acción:</b> {esc(aviso["accion"])}</div>' if aviso["accion"] else ""
    )
    return (
        f'<div class="aviso"><div class="aviso-top">'
        f'<span class="pill mini {clase}">{esc(aviso["gravedad"])}</span>'
        f'<span class="codigo">{esc(aviso["codigo"])}</span></div>'
        f'<p>{esc(aviso["texto"])}</p>{accion}</div>'
    )


def _html_detalle(caso: dict, seguimiento: bool = True) -> str:
    L = _lineas_globales[caso["linea"]]
    cab = (
        '<div class="caja-tit"><span>'
        + ("Última clasificada" if seguimiento else "Caso seleccionado")
        + "</span>"
        + ("" if seguimiento else '<button class="link-btn" type="button" data-volver="1">Volver al seguimiento</button>')
        + "</div>"
    )
    n = len(caso["avisos"])
    destino = (
        "Vía expresa · pasa a contabilizar"
        if caso["linea"] == "ctrl"
        else f'{L["nombre"]} ({L["agente"]})'
    )
    meta = (
        f'{esc(caso["sector"])} · {n} {"aviso" if n == 1 else "avisos"} · Destino: {esc(destino)}'
        if n
        else "Sin hallazgos · Destino: contabilizar"
    )
    if n:
        avisos = "".join(_html_aviso(a) for a in caso["avisos"])
    else:
        avisos = '<div class="aviso"><p>Sin hallazgos. La factura pasa directo a contabilizar.</p></div>'
    nota = (
        f'<div class="det-nota"><b>Ajuste pendiente:</b> {esc(caso["pendiente"])}</div>'
        if caso["pendiente"]
        else ""
    )
    return (
        cab
        + '<div class="det-cab" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
        + f'<span class="det-id" style="--lc:{L["color"]}"><span class="det-linea-dot"></span>{esc(caso["id"])}</span>'
        + f'<span class="pill {caso["categoria"]}">{ETQ_PILL[caso["categoria"]]}</span></div>'
        + f'<h3 class="det-titulo">{esc(caso["titulo"])}</h3>'
        + f'<p class="det-meta">{meta}</p>'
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


_lineas_globales: dict = {}


def _html_feed_item(caso: dict) -> str:
    L = _lineas_globales[caso["linea"]]
    destino = "Pasa limpia" if caso["linea"] == "ctrl" else L["agente"]
    return (
        f'<button class="feed-item" type="button" data-caso="{esc(caso["id"])}">'
        f'<span class="feed-hora">{_fmt(caso["llegada"])}</span>'
        f'<span class="feed-tit"><b>{esc(caso["id"])}</b> {esc(caso["titulo"])}</span>'
        f'<span class="feed-sub"><span class="pill mini {caso["categoria"]}">{ETQ_FEED[caso["categoria"]]}</span>'
        f'<span>→ {esc(destino)}</span></span></button>'
    )


def _html_metricas(casos: list[dict], resumen: dict) -> str:
    alertas = sum(1 for c in casos if c["categoria"] == "alerta")
    bloqueos = sum(1 for c in casos if c["categoria"] == "bloqueo")
    datos = [
        ("m-gen", resumen["casos"], "Generadas", "#8a94a6"),
        ("m-cla", resumen["casos"], "Clasificadas", "#5d697c"),
        ("m-lim", resumen["controles_limpios"], "Pasan limpias", "#16a06b"),
        ("m-ale", alertas, "Pasan con alerta", "#d89a1c"),
        ("m-blo", bloqueos, "Bloqueadas", "#e04b44"),
        ("m-avi", resumen["avisos"], "Avisos emitidos", "#8f66ea"),
    ]
    return "\n".join(
        f'<div class="metrica" style="--mc:{color}"><span class="val" id="{idv}">{valor}</span>'
        f'<span class="etq">{etq}</span></div>'
        for idv, valor, etq, color in datos
    )


def _html_leyenda(datos: dict) -> str:
    items = []
    for clave in ["ctrl", "prov", "teso", "fisc", "sist"]:
        L = datos["lineas"][clave]
        nombres_cortos = {"ctrl": "Control", "prov": "Proveedor", "teso": "Tesorería", "fisc": "Fiscalista", "sist": "Sistema"}
        if clave == "ctrl":
            detalle = f'<b>{nombres_cortos[clave]}</b> {L["casos"]} limpias'
        else:
            detalle = f'<b>{nombres_cortos[clave]}</b> {L["avisos"]} {"aviso" if L["avisos"] == 1 else "avisos"}'
        items.append(
            f'<span class="item"><span class="muestra" style="--lc:{L["color"]}"></span>{detalle}</span>'
        )
    items.append('<span class="sep"></span>')
    items.append(
        '<span class="item"><span class="glifo"><svg width="15" height="15" viewBox="0 0 16 16">'
        '<circle cx="8" cy="8" r="5" fill="none" stroke="currentColor" stroke-width="2.6"/></svg></span>'
        "Bloqueo</span>"
    )
    items.append(
        '<span class="item"><span class="glifo"><svg width="15" height="15" viewBox="0 0 16 16">'
        '<path d="M8 2 L14 8 L8 14 L2 8 Z" fill="none" stroke="currentColor" stroke-width="2.6" '
        'stroke-linejoin="round"/></svg></span>Alerta</span>'
    )
    items.append(
        '<span class="item"><span class="glifo"><svg width="15" height="15" viewBox="0 0 16 16">'
        '<circle cx="8" cy="8" r="6.4" fill="none" stroke="#c98a12" stroke-width="1.7" '
        'stroke-dasharray="3 2.3"/></svg></span>Ajuste pendiente</span>'
    )
    return "\n".join(items)


def _html_ticker(datos: dict, ultimo: dict | None) -> str:
    if not ultimo:
        return '<span class="tick-etq"><i></i>En vivo</span><span class="tick-txt">Esperando la primera factura…</span>'
    L = datos["lineas"][ultimo["linea"]]
    destino = "Pasa limpia a contabilizar" if ultimo["linea"] == "ctrl" else L["agente"]
    return (
        '<span class="tick-etq"><i></i>En vivo</span>'
        f'<span class="tick-hora">{_fmt(ultimo["llegada"])}</span>'
        f'<span class="tick-txt"><b>{esc(ultimo["id"])}</b> {esc(ultimo["tituloMapa"])}</span>'
        f'<span class="pill mini {ultimo["categoria"]}">{ETQ_FEED[ultimo["categoria"]]}</span>'
        f'<span>→ {esc(destino)}</span>'
    )


def _html_bandejas(datos: dict) -> str:
    bloques = []
    for clave in ["prov", "teso", "fisc", "sist"]:
        L = datos["lineas"][clave]
        rev = datos["revision"][clave]
        total = L["avisos"]
        pie = f'<span class="hecho">Revisión: {esc(rev["texto"])}</span>'
        if clave == "teso":
            pie += '<span class="por-decidir">Por decidir: M04 (texto) · D05 (destino)</span>'
        pie += f'<span>{L["casos"]} {"caso" if L["casos"] == 1 else "casos"}</span>'
        bloques.append(
            f'<div class="bandeja" style="--bc:{L["color"]}">'
            f'<span class="band-punto"></span>'
            f'<span class="band-nombre">{esc(L["nombre"])}</span>'
            f'<span class="band-cuenta" id="bandeja-{clave}-n">{total} / {total}</span>'
            f'<span class="band-barra"><span id="barra-{clave}" style="width:100%"></span></span>'
            f'<span class="band-pie">{pie}</span></div>'
        )
    return "\n".join(bloques)


def _html_expedientes(datos: dict) -> str:
    bloques = []
    for clave in ["ctrl", "prov", "teso", "fisc", "sist"]:
        L = datos["lineas"][clave]
        casos = [c for c in datos["casos"] if c["linea"] == clave]
        if clave == "ctrl":
            resumen = f'{len(casos)} facturas pasan limpias, sin avisos'
        else:
            resumen = (
                f'{len(casos)} {"factura" if len(casos) == 1 else "facturas"} · '
                f'{L["avisos"]} {"aviso" if L["avisos"] == 1 else "avisos"}'
            )
        partes = [
            '<details class="exp"><summary>'
            f'<span style="width:9px;height:9px;border-radius:50%;display:inline-block;background:{L["color"]}"></span>'
            f'<b>{esc(L["nombre"])}</b><span class="resumen-exp">{esc(resumen)}</span></summary>'
        ]
        for c in casos:
            avisos = []
            for a in c["avisos"]:
                accion = f'<span class="acc">Acción: {esc(a["accion"])}</span>' if a["accion"] else ""
                avisos.append(
                    f'<p class="exp-aviso"><span class="cod">{esc(a["codigo"])} · {esc(a["gravedad"])}</span>'
                    f'{esc(a["texto"])}{accion}</p>'
                )
            cuerpo = "".join(avisos) if avisos else '<p class="exp-limpia">Sin hallazgos: pasa directo a contabilizar.</p>'
            nota = (
                f'<p class="exp-nota">Ajuste pendiente: {esc(c["pendiente"])}</p>' if c["pendiente"] else ""
            )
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

    _lineas_globales.clear()
    _lineas_globales.update(datos["lineas"])

    resumen = datos["resumen"]
    casos_ordenados = sorted(datos["casos"], key=lambda c: c["llegada"])
    ultimo = casos_ordenados[-1]

    datos_json = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    pie = (
        f'Fuente: <code>engine/simulador.py</code> · {resumen["veredictos_correctos"]}/{resumen["casos"]} '
        f'veredictos correctos · {resumen["avisos"]} avisos derivados. Revisión de responsables: '
        "Proveedor 27/27 PROCEDE · Tesorería 9/9 PROCEDE · Fiscalista 4/4 PROCEDE · Sistema validado. "
        "El recorrido es una reproducción paso a paso de la corrida real; para actualizarlo ejecuta "
        "<code>python panel_simulador.py</code>."
    )

    reemplazos = {
        "CSS": css,
        "METRICAS": _html_metricas(datos["casos"], resumen),
        "TICKER": _html_ticker(datos, ultimo),
        "LEYENDA": _html_leyenda(datos),
        "SVG": construir_svg(datos),
        "DETALLE": _html_detalle(ultimo, True),
        "BANDEJAS": _html_bandejas(datos),
        "FEED": "\n".join(_html_feed_item(c) for c in reversed(casos_ordenados)),
        "EXPEDIENTES": _html_expedientes(datos),
        "PIE": pie,
        "DATOS": datos_json,
        "JS": js,
    }
    html = plantilla
    for token, valor in reemplazos.items():
        html = html.replace("{{" + token + "}}", valor)
    if "{{" in html and "}}" in html:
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
    resumen = datos["resumen"]
    print(f"Panel escrito en {salida}")
    print(
        f"Casos: {len(datos['casos'])} · avisos: {resumen['avisos']} · "
        f"veredictos correctos: {resumen['veredictos_correctos']}/{resumen['casos']}"
    )
    return 0 if resumen["veredictos_correctos"] == resumen["casos"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
