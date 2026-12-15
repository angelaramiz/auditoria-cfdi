"""Pruebas del panel web del simulador.

Comprueban que el panel use la corrida real (sin inventar conteos), que cada
caso con avisos tenga su estación en la línea correcta y que el HTML generado
sea autocontenido y válido.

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
    PENDIENTES,
    ZONAS,
    construir_datos,
    construir_svg,
    generar_html,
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


def test_datos_reales() -> None:
    print("Datos reales de la corrida")
    r = DATOS["resumen"]
    revisar(len(DATOS["casos"]) == 43, f"43 casos ({len(DATOS['casos'])})")
    revisar(r["avisos"] == 41, f"41 avisos ({r['avisos']})")
    revisar(r["veredictos_correctos"] == 43, "43/43 veredictos correctos")
    revisar(all(c["veredicto"] == "PASA" for c in DATOS["casos"]), "ningún caso reprueba")

    lineas = DATOS["lineas"]
    esperado = {
        "ctrl": (7, 0),
        "prov": (23, 27),
        "teso": (9, 9),
        "fisc": (3, 4),
        "sist": (1, 1),
    }
    for clave, (casos, avisos) in esperado.items():
        revisar(
            (lineas[clave]["casos"], lineas[clave]["avisos"]) == (casos, avisos),
            f"línea {clave}: {casos} casos y {avisos} avisos "
            f"({lineas[clave]['casos']}, {lineas[clave]['avisos']})",
        )
    total_avisos = sum(len(c["avisos"]) for c in DATOS["casos"])
    revisar(total_avisos == r["avisos"], "la suma de avisos por caso coincide con el resumen")

    por_categoria = {"limpia": 0, "alerta": 0, "bloqueo": 0}
    for c in DATOS["casos"]:
        por_categoria[c["categoria"]] += 1
    revisar(
        por_categoria == {"limpia": 7, "alerta": 4, "bloqueo": 32},
        f"7 limpias, 4 con alerta y 32 bloqueadas ({por_categoria})",
    )
    for clave in ["prov", "teso", "fisc", "sist"]:
        revisar(
            DATOS["revision"][clave]["total"] == lineas[clave]["avisos"],
            f"la revisión de {clave} corresponde a sus avisos",
        )


def test_mapa() -> None:
    print("Mapa de estaciones")
    con_estacion = [c for c in DATOS["casos"] if c["linea"] != "ctrl"]
    controles = [c for c in DATOS["casos"] if c["linea"] == "ctrl"]
    revisar(len(con_estacion) == 36, "36 estaciones para los casos con avisos")
    revisar(len(controles) == 7, "7 controles viajan por la vía expresa")
    revisar(all(c["x"] is None and c["y"] is None for c in controles), "los controles no ocupan estación")
    revisar(all(isinstance(c["x"], int) and isinstance(c["y"], int) for c in con_estacion), "cada estación tiene coordenadas")
    revisar(len({c["id"] for c in con_estacion}) == 36, "no hay estaciones duplicadas")
    revisar(len({(c["x"], c["y"]) for c in con_estacion}) == 36, "no hay dos estaciones en el mismo punto")
    revisar(all(0 < c["y"] < ALTO for c in con_estacion), "todas las estaciones caben en el alto del SVG")

    ubicados = {cid for z in ZONAS for ids in z["por_linea"].values() for cid in ids}
    revisar(ubicados == {c["id"] for c in con_estacion}, "las zonas cubren exactamente los casos con avisos")
    revisar(all(c["tituloMapa"] for c in DATOS["casos"]), "todos los casos tienen título corto de mapa")
    revisar(all(c["llegada"] > c["emision"] for c in DATOS["casos"]), "cada tren llega después de salir")
    revisar(set(PENDIENTES) == {"D05", "M04"}, "los dos ajustes pendientes están marcados")
    revisar(
        all(c["pendiente"] == PENDIENTES.get(c["id"], "") for c in DATOS["casos"]),
        "solo D05 y M04 llevan nota de ajuste pendiente",
    )


def test_svg() -> None:
    print("SVG")
    svg = construir_svg(DATOS)
    revisar(svg.startswith("<svg") and svg.endswith("</svg>"), "el SVG abre y cierra")
    revisar(f'viewBox="0 0 {ANCHO} {ALTO}"' in svg, "viewBox con las medidas del mapa")
    grupos = svg.count('class="estacion ')
    revisar(grupos == 36, f"36 grupos de estación ({grupos})")
    for linea in ["ctrl", "prov", "teso", "fisc", "sist"]:
        revisar(f'id="ruta-{linea}"' in svg, f"ruta de la línea {linea}")
        revisar(f'id="term-{linea}"' in svg, f"terminal de la línea {linea}")
    revisar(svg.count('class="nodo" d="M') == 4, "4 estaciones con rombo de alerta")
    revisar(svg.count('class="nodo" cx=') == 32, "32 estaciones con círculo de bloqueo")
    revisar(svg.count('class="anillo-pend"') == 2, "2 estaciones con anillo de ajuste pendiente")
    revisar(svg.count('role="button"') == 36, "las estaciones son accesibles por teclado")
    revisar('id="capa-trenes"' in svg, "capa para los trenes en movimiento")
    revisar(svg.index('id="capa-trenes"') > svg.index('id="term-sist"'), "los trenes se dibujan encima de las terminales")
    revisar("D05" in svg and "M04" in svg and "AJUSTE" in svg, "los ajustes pendientes se ven en el mapa")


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
        revisar(len(incrustado["casos"]) == 43, "el JSON incrustado trae los 43 casos")
        revisar(incrustado["resumen"]["avisos"] == 41, "el JSON incrustado conserva el resumen")
        revisar(incrustado["casos"][0]["id"] == "C01", "el orden de generación se conserva")

    for clave in ["Control", "Proveedor", "Tesorería", "Fiscalista", "Sistema"]:
        revisar(clave in HTML, f"aparece {clave}")
    for etiqueta in ETQ_PILL.values():
        revisar(etiqueta in HTML, f"etiqueta de veredicto: {etiqueta}")
    revisar(HTML.count("<details") == 5, "5 expedientes desplegables por línea")
    casos_en_html = re.findall(r'data-caso="[A-Z]\d{2}"', HTML)
    revisar(len(casos_en_html) == 79, f"36 estaciones + 43 filas en el feed ({len(casos_en_html)})")
    revisar("Ajuste pendiente" in HTML and "$0.01 MXN" in HTML and "Fiscalista" in HTML, "los ajustes pendientes se explican")
    revisar("Toca una estación" in HTML, "hay una ayuda visible para usar el mapa")
    revisar("prefers-reduced-motion" in HTML, "el panel respeta la preferencia de menos movimiento")
    revisar("centrarMapa" in HTML, "el mapa se centra en pantallas angostas")


def test_salida() -> None:
    print("Salida a archivo")
    with tempfile.TemporaryDirectory() as tmp:
        destino = Path(tmp) / "panel.html"
        codigo = main(["--salida", str(destino)])
        revisar(codigo == 0, "main devuelve 0")
        revisar(destino.exists() and destino.stat().st_size > 50_000, "el archivo se escribió completo")
        if destino.exists():
            revisar(destino.read_text(encoding="utf-8") == HTML, "el archivo coincide con lo generado")
        codigo_malo = main(["--salida"])
        revisar(codigo_malo == 2, "sin ruta después de --salida devuelve error")


def main_pruebas() -> int:
    test_datos_reales()
    test_mapa()
    test_svg()
    test_html()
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
