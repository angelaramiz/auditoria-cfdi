"""Pruebas del calificador de referencia fiscal (borrador interno).

Se comprueba que el calificador mida de verdad: cuando el motor se come un
hallazgo (falso negativo), inventa un bloqueo en un control, cambia un estado,
desvía una cifra o altera la gravedad, el reporte debe fallar. También se
corre contra el tablero sintético actual con el manifiesto borrador.

Corre con: python pruebas_referencia_eval.py
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from referencia_eval import evaluar, formatear_reporte, puerta_de
from simulador import correr, exportar

RAIZ = Path(__file__).resolve().parent
MANIFIESTO = RAIZ / "referencia" / "manifiesto_v0.json"
fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if not condicion:
        fallos.append(mensaje)


def _cargar() -> tuple[dict, dict]:
    manifiesto = json.loads(MANIFIESTO.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        ruta = Path(tmp) / "simulacion.json"
        exportar(correr(), ruta)
        resultados = json.loads(ruta.read_text(encoding="utf-8"))
    return manifiesto, resultados


def _caso(resultados: dict, cid: str) -> dict:
    return next(c for c in resultados["casos"] if c["id"] == cid)


def test_borrador_contra_simulador() -> None:
    manifiesto, resultados = _cargar()
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["casos_evaluados"] == 17, f"se esperaban 17 casos evaluados, dio {r['casos_evaluados']}")
    revisar(r["casos_ok"] == r["casos_evaluados"], "todos los casos del borrador deben coincidir")
    revisar(r["fp"] == 0 and r["fn"] == 0, "el tablero actual no debe dar FP ni FN contra el borrador")
    revisar(r["fn_bloqueos_fiscales_y_vigencia"] == [], "no debe haber FN en bloqueos fiscales ni de vigencia")
    revisar(r["controles_con_bloqueo_inventado"] == 0, "ningún control limpio con bloqueo inventado")
    revisar(r["cumple_criterio_interno"] is True, "el criterio interno debe cumplirse con el tablero actual")
    revisar(len(reporte["no_cubiertos"]) >= 10, "el manifiesto debe declarar los huecos como no cubiertos")
    revisar("borrador interno" in formatear_reporte(reporte).lower(), "el reporte debe etiquetarse como borrador interno")
    # Los no cubiertos y la advertencia deben salir siempre en el resultado, no solo en el manifiesto.
    temas_manifiesto = [x["tema"] for x in manifiesto["no_cubiertos"]]
    temas_reporte = [x["tema"] for x in reporte["no_cubiertos"]]
    revisar(temas_reporte == temas_manifiesto and len(temas_reporte) == 12, "el reporte JSON debe traer los 12 no cubiertos con su tema")
    revisar(all(x.get("motivo") for x in reporte["no_cubiertos"]), "cada no cubierto del reporte debe conservar su motivo")
    revisar(r["no_cubiertos"] == 12, "el resumen debe contar los 12 no cubiertos")
    texto = formatear_reporte(reporte)
    revisar(all(tema in texto for tema in temas_manifiesto), "el texto debe listar siempre los 12 no cubiertos")
    revisar("no mide exactitud fiscal" in texto.lower(), "el texto debe decir que 17/17 no mide exactitud fiscal")
    revisar("base de regresión" in texto.lower(), "el texto debe decir que 17/17 es base de regresión")
    revisar("no mide exactitud fiscal" in reporte["advertencia"].lower(), "el JSON debe llevar la advertencia de que no mide exactitud fiscal")
    revisar("base de regresión" in reporte["advertencia"].lower(), "el JSON debe decir que 17/17 es base de regresión")


def test_detecta_falso_negativo() -> None:
    manifiesto, resultados = _cargar()
    d07 = _caso(resultados, "D07")
    d07["avisos"] = [a for a in d07["avisos"] if a["codigo"] != "FISCAL_IVA"]
    d07["hallados"] = [c for c in d07["hallados"] if c != "FISCAL_IVA"]
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["fn"] == 1 and r["casos_con_falsos_negativos"] == 1, "debe detectar un FN al quitar FISCAL_IVA")
    revisar(
        any(x["caso"] == "S-008" and x["codigo"] == "FISCAL_IVA" for x in r["fn_bloqueos_fiscales_y_vigencia"]),
        "el FN de FISCAL_IVA debe contarse como bloqueo fiscal",
    )
    revisar(r["cumple_criterio_interno"] is False, "con un FN fiscal no puede cumplir el criterio interno")
    revisar(reporte["por_regla"]["FISCAL_IVA"]["fn"] == 1, "la regla FISCAL_IVA debe registrar su FN")
    revisar(len(reporte["no_cubiertos"]) == 12, "los 12 no cubiertos siguen en el resultado aunque haya un FN")
    texto = formatear_reporte(reporte)
    revisar(all(x["tema"] in texto for x in reporte["no_cubiertos"]), "el texto lista los no cubiertos aunque haya un FN")


def test_detecta_falso_positivo_y_bloqueo_inventado() -> None:
    manifiesto, resultados = _cargar()
    c01 = _caso(resultados, "C01")
    c01["avisos"] = [{"codigo": "FISCAL_TOTAL", "gravedad": "BLOQUEO", "actor": "proveedor"}]
    c01["hallados"] = ["FISCAL_TOTAL"]
    c01["estado"] = "EXCEPCION"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["fp"] == 1, "debe detectar el hallazgo sobrante como FP")
    revisar(r["controles_con_bloqueo_inventado"] == 1, "debe marcar el control limpio con bloqueo inventado")
    revisar(r["casos_con_falsos_positivos"] == 1, "debe contar el caso con FP")
    revisar(r["estados_incorrectos"] == 1, "el estado EXCEPCION no esperado debe contar como incorrecto")
    revisar(r["cumple_criterio_interno"] is False, "un bloqueo inventado en control limpio rompe el criterio")
    revisar(len(reporte["no_cubiertos"]) == 12, "los 12 no cubiertos siguen en el resultado aunque haya un FP")


def test_detecta_estado_incorrecto() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D01")["estado"] = "LISTO"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["estados_incorrectos"] == 1, "debe detectar el estado incorrecto de D01")
    s005 = next(c for c in reporte["casos"] if c["id"] == "S-005")
    revisar(s005["estado_ok"] is False and s005["ok"] is False, "S-005 debe quedar como caso fallido")


def test_detecta_evidencia_desviada() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D15")["evidencia"]["oc.diferencia"] = "60.01"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["evidencias_fallidas"] == 1, "un centavo de desviación debe contar como evidencia fallida")
    s011 = next(c for c in reporte["casos"] if c["id"] == "S-011")
    revisar(s011["ok"] is False and any("oc.diferencia" in x for x in s011["evidencia_fallas"]), "S-011 debe señalar la cifra desviada")


def test_detecta_gravedad_o_causante_distinto() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D06")["avisos"][0]["gravedad"] = "ALERTA"
    _caso(resultados, "D06")["avisos"][0]["actor"] = "interno"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["discrepancias_metadatos"] == 1, "debe detectar gravedad o causante distintos")
    revisar(any("gravedad" in d for d in next(c for c in reporte["casos"] if c["id"] == "S-007")["discrepancias"]), "S-007 debe reportar la gravedad distinta")


def test_detecta_caso_sin_resultado() -> None:
    manifiesto, resultados = _cargar()
    resultados["casos"] = [c for c in resultados["casos"] if c["id"] != "D12"]
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar("S-010" in r["faltantes_sin_resultado"], "un caso sin resultado debe aparecer como faltante")
    revisar(r["casos_ok"] < r["casos_evaluados"], "un caso sin resultado no puede contar como OK")
    revisar(r["cumple_criterio_interno"] is False, "con un caso sin resultado no se cumple el criterio")


def test_puertas_y_no_cubiertos() -> None:
    revisar(puerta_de("FISCAL_IVA") == "G3", "FISCAL_* pertenece a G3")
    revisar(puerta_de("REP_MONTO_TOTAL") == "G4", "REP_* pertenece a G4")
    revisar(puerta_de("XML_NOMINA") == "INGESTA", "XML_* pertenece a la ingesta")
    revisar(puerta_de("PRE_CUENTA") == "G6", "PRE_* pertenece a G6")
    manifiesto, resultados = _cargar()
    reporte = evaluar(manifiesto, resultados)
    revisar(reporte["por_puerta"]["G3"]["tp"] >= 4, "G3 debe acumular los aciertos fiscales")
    revisar(reporte["por_puerta"]["G4"]["tp"] >= 5, "G4 debe acumular conciliación y REP")
    revisar(reporte["por_puerta"]["G1"]["tp"] == 2, "G1 debe tener los dos casos de integridad del borrador")
    revisar(not any(c["id"] == "S-999" for c in reporte["casos"]), "los no cubiertos no se evalúan como casos")


def main() -> int:
    test_borrador_contra_simulador()
    test_detecta_falso_negativo()
    test_detecta_falso_positivo_y_bloqueo_inventado()
    test_detecta_estado_incorrecto()
    test_detecta_evidencia_desviada()
    test_detecta_gravedad_o_causante_distinto()
    test_detecta_caso_sin_resultado()
    test_puertas_y_no_cubiertos()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        for fallo in fallos:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas del calificador de referencia pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
