"""Pruebas del panel web del simulador.

Comprueban que el diagrama de flujo use la corrida real (sin inventar conteos),
que cada factura recorra las 6 puertas y salga por la bandeja que le toca, que
los avisos se desvíen a la bandeja del responsable correcto y que el HTML
generado sea autocontenido y válido.

Corre con: python pruebas_panel.py
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from panel_simulador import (
    ALTO,
    ANCHO,
    ETQ_PILL,
    GATES_BASE,
    PENDIENTES,
    SEMILLAS_PANEL,
    construir_datos,
    construir_svg,
    generar_html,
    generar_panel_publicado,
    main,
)

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


DATOS = construir_datos()
HTML = generar_html(DATOS)
CASOS = DATOS["casos"]
POR_ID = {c["id"]: c for c in CASOS}
IDS_GATES = [g["id"] for g in GATES_BASE]


def test_datos_reales() -> None:
    print("Datos reales de la corrida")
    r = DATOS["resumen"]
    revisar(len(CASOS) == 47, f"47 casos ({len(CASOS)})")
    revisar(r["avisos"] == 43, f"43 avisos ({r['avisos']})")
    revisar(r["veredictos_correctos"] == 47, "47/47 veredictos correctos")
    revisar(all(c["veredicto"] == "PASA" for c in CASOS), "ningún caso reprueba")

    lineas = DATOS["lineas"]
    esperado = {
        "prov": (24, 29),
        "teso": (9, 9),
        "fisc": (3, 4),
        "sist": (1, 1),
    }
    for clave, (casos, avisos) in esperado.items():
        revisar(
            (lineas[clave]["casos"], lineas[clave]["avisos"]) == (casos, avisos),
            f"bandeja {clave}: {casos} casos y {avisos} avisos "
            f"({lineas[clave]['casos']}, {lineas[clave]['avisos']})",
        )
    total_avisos = sum(len(c["avisos"]) for c in CASOS)
    revisar(total_avisos == r["avisos"], "la suma de avisos por caso coincide con el resumen")

    por_categoria = {"limpia": 0, "alerta": 0, "bloqueo": 0}
    for c in CASOS:
        por_categoria[c["categoria"]] += 1
    revisar(
        por_categoria == {"limpia": 10, "alerta": 4, "bloqueo": 33},
        f"10 limpias, 4 con alerta y 33 rechazadas ({por_categoria})",
    )
    for clave in ["prov", "teso", "fisc", "sist"]:
        revisar(
            DATOS["revision"][clave]["total"] == lineas[clave]["avisos"],
            f"la revisión de {clave} corresponde a sus avisos",
        )
    for cat, ids in {
        "limpia": ["C01", "C02", "C03", "C04", "C05", "C06", "C07", "M01", "M02", "P05"],
        "alerta": ["D17", "T01", "T04", "P01"],
    }.items():
        revisar(DATOS["salidas"][cat]["casos"] == ids, f"salida {cat}: casos esperados ({len(ids)})")
    revisar(DATOS["salidas"]["bloqueo"]["n"] == 33, "salida bloqueo: 33 casos")
    revisar(
        set(PENDIENTES) == {"D05", "M04"},
        "los dos ajustes pendientes están identificados",
    )
    revisar(
        all(c["pendiente"] == PENDIENTES.get(c["id"], "") for c in CASOS),
        "solo D05 y M04 llevan nota de ajuste pendiente",
    )


def test_flujo_por_puertas() -> None:
    print("Flujo por las 6 puertas")
    revisar(
        all([p["gate"] for p in c["pasos"]] == IDS_GATES for c in CASOS),
        "todas las facturas tienen las 6 puertas en orden",
    )
    revisar(
        all(len(c["pasos"]) == 6 for c in CASOS),
        "ninguna factura se salta puertas aunque ya tenga un bloqueo",
    )
    revisar(
        all(g["recibidas"] == 47 for g in DATOS["gates"]),
        "las 6 puertas reciben las 47 facturas",
    )
    esperado_gates = {
        "G1": (5, 5),
        "G2": (1, 1),
        "G3": (7, 12),
        "G4": (23, 23),
        "G5": (1, 1),
        "G6": (1, 1),
    }
    for g in DATOS["gates"]:
        con_hallazgo, avisos = esperado_gates[g["id"]]
        revisar(
            (g["con_hallazgo"], g["avisos"]) == (con_hallazgo, avisos),
            f"{g['id']} {g['nombre']}: {con_hallazgo} casos con hallazgo y {avisos} avisos "
            f"({g['con_hallazgo']}, {g['avisos']})",
        )
        revisar(
            g["bloqueos"] + g["alertas"] == g["avisos"],
            f"{g['id']}: cada aviso es bloqueo o alerta",
        )
    total_hallazgos = sum(len(p["hallazgos"]) for c in CASOS for p in c["pasos"])
    revisar(total_hallazgos == 43, f"43 hallazgos en total ({total_hallazgos})")
    revisar(
        sum(g["avisos"] for g in DATOS["gates"]) == 43,
        "la suma de avisos por puerta da 43",
    )

    # Un caso bloqueado en G1 sigue recorriendo G2..G6; D21 falla en G5 y sigue a G6.
    d01 = POR_ID["D01"]
    revisar(
        d01["pasos"][0]["hallazgos"] and d01["pasos"][0]["hallazgos"][0]["gravedad"] == "BLOQUEO",
        "D01 se bloquea en G1",
    )
    revisar(
        d01["pasos"][5]["gate"] == "G6" and d01["categoria"] == "bloqueo",
        "D01 sigue hasta G6 y termina en la bandeja de rechazados",
    )
    d21 = POR_ID["D21"]
    revisar(
        bool(d21["pasos"][4]["hallazgos"]) and d21["pasos"][5]["estado"] == "FALLA",
        "D21 tiene alerta en G5 y bloqueo en G6: continuó tras el primer hallazgo",
    )
    fallas_sin_bloqueo = [
        f"{c['id']} {paso['gate']}"
        for c in CASOS
        for paso in c["pasos"]
        if paso["estado"] == "FALLA" and not any(h["gravedad"] == "BLOQUEO" for h in paso["hallazgos"])
    ]
    revisar(not fallas_sin_bloqueo, f"cada puerta que falla tiene al menos un bloqueo ({fallas_sin_bloqueo})")
    fallas_sin_hallazgo = [
        f"{c['id']} {paso['gate']}"
        for c in CASOS
        for paso in c["pasos"]
        if paso["estado"] == "PASA" and any(h["gravedad"] == "BLOQUEO" for h in paso["hallazgos"])
    ]
    revisar(not fallas_sin_hallazgo, "una puerta con bloqueo nunca se marca como PASA")
    revisar(
        all(c["tSalida"] > 0 for c in CASOS) and DATOS["tTotal"] > max(c["tSalida"] for c in CASOS),
        "cada factura tiene hora de salida y el recorrido termina después de la última",
    )


def test_avisos_por_gate() -> None:
    print("Avisos y responsables")
    for c in CASOS:
        codigos_pasos = [(p["gate"], h["codigo"], h["gravedad"], h["linea"]) for p in c["pasos"] for h in p["hallazgos"]]
        codigos_avisos = [(a["gate"], a["codigo"], a["gravedad"], a["linea"]) for a in c["avisos"]]
        if codigos_pasos != codigos_avisos:
            revisar(False, f"{c['id']}: los avisos no coinciden con sus hallazgos por puerta")
            break
    else:
        revisar(True, "cada aviso corresponde a su hallazgo y a su puerta")
    revisar(
        all(a["gate"] in IDS_GATES for c in CASOS for a in c["avisos"]),
        "todos los avisos llevan la puerta que los originó",
    )
    revisar(
        all(a["linea"] in ("prov", "teso", "fisc", "sist") for c in CASOS for a in c["avisos"]),
        "todos los avisos llevan la bandeja del responsable",
    )


def test_svg() -> None:
    print("SVG del diagrama")
    svg = construir_svg(DATOS)
    revisar(svg.startswith("<svg") and svg.endswith("</svg>"), "el SVG abre y cierra")
    revisar(f'viewBox="0 0 {ANCHO} {ALTO}"' in svg, "viewBox con las medidas del diagrama")
    revisar(svg.count('class="gate"') == 6, "6 cajas de puerta")
    for gid in IDS_GATES:
        revisar(f'id="gate-{gid}"' in svg and f'data-sel="gate:{gid}"' in svg, f"puerta {gid} presente y clicable")
        revisar(f'id="gate-{gid}-rec"' in svg and f'id="gate-{gid}-pill"' in svg, f"{gid} con contadores en vivo")
    revisar(svg.count('class="bandeja ') == 4, "4 bandejas de responsables")
    for clave in ["prov", "teso", "fisc", "sist"]:
        revisar(f'id="bandeja-{clave}"' in svg, f"bandeja {clave} presente")
        revisar(f'id="barra-{clave}"' in svg, f"barra de avance de {clave}")
    revisar('id="reparto"' in svg, "nodo de reparto de avisos")
    revisar(svg.count('class="ramal-pill-caja"') == 6, "6 ramales de avisos, uno por puerta")
    revisar('id="veredicto"' in svg, "tarjeta de veredicto")
    for d in ["bloqueo", "alerta"]:
        revisar(f'id="decision-{d}"' in svg, f"decisión {d} presente")
    revisar(svg.count('class="diamante"') == 2, "2 diamantes de decisión")
    revisar(
        "<text class=\"dec-tit\"" in svg and "¿Algún bloqueo?" in svg and "¿Alguna alerta?" in svg,
        "los diamantes llevan su pregunta",
    )
    for cat in ["limpia", "alerta", "bloqueo"]:
        revisar(f'id="salida-{cat}"' in svg, f"salida {cat} presente")
        revisar(f'id="out-{cat}-n"' in svg, f"contador de salida {cat}")
    revisar('data-sel="outcome:bloqueo"' in svg, "la bandeja de rechazados es clicable")
    revisar('data-sel="outcome:limpia"' in svg and 'data-sel="outcome:alerta"' in svg, "las otras salidas son clicables")

    chips = re.findall(r'class="chip-caso[^"]*" data-caso="([A-Z]\d{2})"', svg)
    revisar(len(chips) == 47, f"47 fichas de caso en las salidas ({len(chips)})")
    revisar(len(set(chips)) == 47, "cada caso aparece una sola vez en las salidas")
    revisar(svg.count("chip-caso llegada") == 47, "las 47 fichas están encendidas en el HTML estático")
    revisar(svg.count("chip-caso llegada pendiente") == 2, "solo 2 fichas llevan anillo de ajuste pendiente")
    inicio_bloqueo = svg.index('id="salida-bloqueo"')
    bloqueo_svg = svg[inicio_bloqueo:svg.index('class="reparto"', inicio_bloqueo)]
    revisar(len(re.findall(r'data-caso="[A-Z]\d{2}"', bloqueo_svg)) == 33, "33 fichas en la bandeja de rechazados")
    inicio_limpia = svg.index('id="salida-limpia"')
    limpia_svg = svg[inicio_limpia:svg.index('id="salida-bloqueo"', inicio_limpia)]
    revisar(len(re.findall(r'data-caso="[A-Z]\d{2}"', limpia_svg)) == 10, "10 fichas en pasa limpia")
    inicio_alerta = svg.index('id="salida-alerta"')
    alerta_svg = svg[inicio_alerta:svg.index('id="salida-limpia"', inicio_alerta)]
    revisar(len(re.findall(r'data-caso="[A-Z]\d{2}"', alerta_svg)) == 4, "4 fichas en pasa con alerta")

    revisar('id="capa-avisos"' in svg and 'id="capa-fichas"' in svg, "capas móviles de avisos y fichas")
    revisar(svg.index('id="capa-fichas"') > svg.index('id="gate-G6"'), "las fichas se dibujan encima de las puertas")
    revisar(svg.index('id="capa-fichas"') < svg.index('id="decision-bloqueo"'), "el diamante tapa la ficha al cruzar su interior")
    revisar(svg.index('id="capa-avisos"') < svg.index('id="capa-fichas"'), "los avisos vuelan por encima del resto")
    revisar(svg.count('id="gate-G1-hall"') == 1, "sin ids duplicados en los contadores")
    for gid in IDS_GATES:
        revisar(svg.index(f'id="gate-{gid}-rec"') < svg.index(f'id="gate-{gid}-hall"') < svg.index(f'id="gate-{gid}-av"'), f"{gid}: contadores en orden")


def test_diagrama_horizontal() -> None:
    print("Diagrama horizontal")
    geom = DATOS["geom"]
    puertas = [geom["puertas"][g] for g in IDS_GATES]
    revisar(all(a["x"] + a["ancho"] < b["x"] for a, b in zip(puertas, puertas[1:])), "las 6 puertas están en fila de izquierda a derecha")
    revisar(len({p["y"] for p in puertas}) == 1, "las 6 puertas comparten la misma altura")
    revisar(geom["d1_x"] > puertas[-1]["x"] + puertas[-1]["ancho"], "la decisión de bloqueo va a la derecha de la última puerta")
    revisar(geom["d2_x"] > geom["d1_x"], "la decisión de alerta va a la derecha de la de bloqueo")
    bandejas = [geom["bandejas"][k] for k in ("prov", "teso", "fisc", "sist")]
    revisar(len({b["y"] for b in bandejas}) == 1, "las 4 bandejas están en una sola fila")
    revisar(all(a["x"] + a["w"] < b["x"] for a, b in zip(bandejas, bandejas[1:])), "las bandejas van de izquierda a derecha sin traslaparse")
    revisar(geom["reparto"]["y"] > puertas[0]["y"] + puertas[0]["alto"], "el reparto va debajo de las puertas")
    revisar(all(b["y"] > geom["reparto"]["y"] + geom["reparto"]["h"] for b in bandejas), "las bandejas van debajo del reparto")
    revisar(geom["rutas"]["limpia"][0][1] == geom["rutas"]["limpia"][-1][1] == geom["eje"], "la ruta limpia es horizontal de principio a fin")
    revisar(
        geom["rutas"]["bloqueo"][1][0] > geom["rutas"]["bloqueo"][0][0]
        and geom["rutas"]["bloqueo"][-1][1] > geom["rutas"]["bloqueo"][0][1],
        "la ruta de bloqueo avanza a la derecha y baja a rechazados",
    )
    revisar(geom["rutas"]["alerta"][-1][1] > geom["rutas"]["alerta"][0][1], "la ruta de alerta baja a su salida")
    revisar(
        all(" ".join(g["titulo_lineas"]) == g["nombre"] and " ".join(g["sub_lineas"]) == g["sub"] for g in DATOS["gates"]),
        "los textos de cada puerta se parten sin perder palabras",
    )
    svg = construir_svg(DATOS)
    revisar('id="capa-fichas"' in svg and "translate" not in svg.split('id="capa-fichas"')[1].split("</svg>")[0], "las fichas móviles arrancan vacías y las coloca el JS")


def test_html() -> None:
    print("HTML generado")
    revisar(len(HTML) > 50_000, f"el HTML es autocontenido ({len(HTML)} caracteres)")
    revisar("<style>" in HTML and "</style>" in HTML, "CSS incrustado")
    revisar('id="datos-panel"' in HTML and "function render" in HTML, "JS y datos incrustados")
    revisar(not re.search(r"\{\{[A-Z_]+\}\}", HTML), "no quedan marcadores sin reemplazar")
    revisar("http://" not in HTML.replace("http://www.w3.org/2000/svg", ""), "no hay recursos remotos http")
    revisar("https://" not in HTML, "no hay recursos remotos https")

    m = re.search(r'<script id="datos-panel" type="application/json">(.*?)</script>', HTML, re.S)
    revisar(m is not None, "se encontró el bloque JSON")
    if m:
        incrustado = json.loads(m.group(1))
        revisar(len(incrustado["casos"]) == 47, "el JSON incrustado trae los 47 casos")
        revisar(incrustado["resumen"]["avisos"] == 43, "el JSON incrustado conserva el resumen")
        revisar(incrustado["casos"][0]["id"] == "C01", "el orden de generación se conserva")
        revisar(len(incrustado["gates"]) == 6, "el JSON incrustado trae las 6 puertas")
        revisar("geom" in incrustado and "ritmo" in incrustado, "el JSON trae geometría y ritmo para el JS")
        revisar(all("envios" not in c for c in incrustado["casos"]), "el JSON no trae datos calculados por el JS")

    for texto in ["Proveedor", "Tesorería", "Fiscalista", "Sistema", "Pasa limpia", "Pasa con alerta", "Bandeja de rechazados"]:
        revisar(texto in HTML, f"aparece {texto}")
    for etiqueta in ETQ_PILL.values():
        revisar(etiqueta in HTML, f"etiqueta de veredicto: {etiqueta}")
    revisar(HTML.count("<details") == 3, "3 expedientes desplegables por salida")
    revisar(len(re.findall(r'class="feed-item"', HTML)) == 47, "47 filas en el feed estático")
    revisar(HTML.count('class="chip-caso') == 47, "47 chips de caso en el SVG")
    revisar("Ajuste pendiente" in HTML and "$0.01 MXN" in HTML and "Fiscalista" in HTML, "los ajustes pendientes se explican")
    revisar("Toca una puerta" in HTML, "hay una ayuda visible para usar el diagrama")
    revisar("prefers-reduced-motion" in HTML, "el panel respeta la preferencia de menos movimiento")
    revisar("scrollLeft = 0" in HTML, "en pantallas angostas el diagrama arranca por el inicio")
    revisar("centrarMapa" not in HTML, "el diagrama ya no se centra a la mitad en móvil")
    revisar("mapa de tren" not in HTML.lower(), "no quedan restos del mapa de tren")
    revisar("Recorrido por las 6 puertas" in HTML, "el detalle muestra el recorrido por puertas")
    revisar("Última clasificada" in HTML and "P06" in HTML, "el detalle estático arranca con la última clasificada")
    revisar("width: 100%" in HTML and "max-width: none" in HTML, "el panel ocupa todo el ancho de la pantalla")
    revisar("max-width: 1500px" not in HTML, "el panel ya no se encajona en 1500 px")
    revisar("box-sizing: border-box" in HTML, "el relleno del panel no desborda la pantalla")
    revisar("grid-template-columns: repeat(2, minmax(0, 1fr))" in HTML, "detalle y feed van debajo del diagrama en dos columnas")
    revisar("min-width: 1340px" in HTML, "el diagrama horizontal conserva su legibilidad mínima")
    revisar("El flujo corre de izquierda a derecha" in HTML, "la ayuda explica que el flujo es horizontal")


def test_semillas_panel() -> None:
    print("Panel con varias semillas")
    revisiones = []
    for semilla in SEMILLAS_PANEL:
        datos = construir_datos(semilla)
        revisiones.append(datos)
        if semilla == 0:
            revisar(len(datos["casos"]) == 47, "base: 47 casos")
            revisar(all(v.get("revisada") for v in datos["revision"].values()), "base: revisión de agentes registrada")
        else:
            revisar(len(datos["casos"]) >= 47, f"semilla {semilla}: {len(datos['casos'])} casos variados")
            revisar(
                all(not v.get("revisada") for v in datos["revision"].values()),
                f"semilla {semilla}: no se atribuye revisión de agentes a casos nuevos",
            )
            revisar(
                not any("PROCEDE" in v["texto"] for v in datos["revision"].values()),
                f"semilla {semilla}: la bandeja no presume PROCEDE sin revisión",
            )
        revisar(datos["resumen"]["veredictos_correctos"] == len(datos["casos"]), f"semilla {semilla}: todos los casos pasan")
        revisar(
            all(c["veredicto"] == "PASA" for c in datos["casos"]),
            f"semilla {semilla}: ningún veredicto reprueba",
        )
    conteos = {len(d["casos"]) for d in revisiones}
    revisar(len(conteos) == len(revisiones), f"cada semilla del panel tiene distinta cantidad de casos ({sorted(conteos)})")
    firmas = {(len(d["casos"]), tuple(c["id"] for c in d["casos"])) for d in revisiones}
    revisar(len(firmas) == len(revisiones), "las semillas del panel no repiten tablero")

    datos_seed = construir_datos(7)
    html_seed = generar_html(datos_seed)
    revisar('data-semilla="7"' in html_seed, "el panel de una semilla se marca con su número")
    revisar("Pendiente de revisión" in html_seed, "el panel de semilla muestra revisión pendiente")
    revisar("Semilla 7" in html_seed, "el encabezado nombra la semilla")
    revisar(not re.search(r"\{\{[A-Z_]+\}\}", html_seed), "el panel de semilla no deja marcadores sin reemplazar")

    publicado = generar_panel_publicado()
    revisar('class="semillas" id="semillas"' in publicado, "el panel publicado trae la barra de semillas")
    for semilla in SEMILLAS_PANEL:
        revisar(f'data-semilla="{semilla}"' in publicado, f"hay botón para la semilla {semilla}")
        datos = construir_datos(semilla)
        etiqueta = f"Base curada · {len(datos['casos'])} casos" if semilla == 0 else f"Semilla {semilla} · {len(datos['casos'])} casos"
        revisar(etiqueta in publicado, f"la etiqueta de la semilla {semilla} está en el panel")
    revisar(publicado.count('class="semilla-btn') == len(SEMILLAS_PANEL), "un botón por semilla")
    import json as _json
    import re as _re
    m = _re.search(r'<script id="paneles-semilla" type="application/json">(.*?)</script>', publicado, _re.S)
    revisar(m is not None, "el panel publicado incrusta las corridas")
    if m:
        incrustados = _json.loads(m.group(1))
        revisar(set(incrustados) == {str(s) for s in SEMILLAS_PANEL}, "las corridas incrustadas son las semillas pedidas")
        for clave, item in incrustados.items():
            revisar(
                len(item["datos"]["casos"]) >= 47 and 'class="panel" id="panel"' in item["html"],
                f"semilla {clave}: trae datos y HTML propio para intercambiar",
            )
    revisar("function activarSemilla" in publicado, "el cambio de semilla reemplaza el panel completo")
    revisar("if (miGeneracion !== generacionPanel) return;" in publicado, "el bucle anterior se detiene al cambiar de semilla")


def test_salida() -> None:
    print("Salida a archivo")
    with tempfile.TemporaryDirectory() as tmp:
        destino = Path(tmp) / "panel.html"
        codigo = main(["--salida", str(destino)])
        revisar(codigo == 0, "main devuelve 0")
        revisar(destino.exists() and destino.stat().st_size > 50_000, "el archivo se escribió completo")
        if destino.exists():
            revisar(destino.read_text(encoding="utf-8") == generar_panel_publicado(), "el archivo coincide con el panel publicado")
        codigo_malo = main(["--salida"])
        revisar(codigo_malo == 2, "sin ruta después de --salida devuelve error")

        destino_seed = Path(tmp) / "semilla7.html"
        codigo_seed = main(["--salida", str(destino_seed), "--semilla", "7"])
        revisar(codigo_seed == 0, "main con --semilla devuelve 0")
        if destino_seed.exists():
            revisar(destino_seed.read_text(encoding="utf-8") == generar_html(construir_datos(7)), "la semilla pedida genera su panel")
        revisar(main(["--semilla"]) == 2, "sin número después de --semilla devuelve error")


def main_pruebas() -> int:
    test_datos_reales()
    test_flujo_por_puertas()
    test_avisos_por_gate()
    test_svg()
    test_diagrama_horizontal()
    test_html()
    test_semillas_panel()
    test_salida()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        for fallo in fallos:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas del panel pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_pruebas())
