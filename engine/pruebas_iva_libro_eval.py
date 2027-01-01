"""Pruebas del evaluador de escenarios del Libro de IVA (sin PostgreSQL).

Comprueba que el archivo de escenarios v0.1 sea válido, que los escenarios
activos (2A, 2B y NC-PPD3) pasen al comparar al centavo y cumplan los
invariantes, que un centavo desviado o un invariante roto fallen, y que los
escenarios pendientes del fiscalista no se evalúen ni cuenten como fallo.

Corre con: python pruebas_iva_libro_eval.py
"""

from __future__ import annotations

import copy
import io
import contextlib
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from iva_libro_eval import (
    ESCENARIOS,
    evaluar_escenarios,
    formatear_reporte,
    main as evaluador_main,
    validar_documento,
)

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if not condicion:
        FALLOS.append(mensaje)


def _doc() -> dict:
    return json.loads(Path(ESCENARIOS).read_text(encoding="utf-8"))


def _libro_desde_esperado(escenario: dict, anio: int, mes: int) -> dict:
    valores = escenario["esperado_por_mes"][f"{anio:04d}-{mes:02d}"]
    return {
        "causado": {"total_iva": valores["causado_iva"], "total_base": valores["causado_base"]},
        "acreditable": {"total_iva": valores["acreditable_iva"], "total_base": valores["base_acreditable"]},
        "pendiente_ppd_iva": valores["pendiente_iva"],
        "pendiente_causar_iva": valores["pendiente_causar_iva"],
    }


def test_escenarios_validos() -> None:
    doc = _doc()
    revisar(validar_documento(doc) == [], "el archivo de escenarios v0.1 debe ser válido")
    activos = {e["id"] for e in doc["escenarios"] if e["activo"]}
    inactivos = {e["id"] for e in doc["escenarios"] if not e["activo"]}
    revisar(
        {"LIBRO-2A", "LIBRO-2B", "LIBRO-NC-PPD3", "LIBRO-NC-PPD1", "LIBRO-NC-PPD4"} <= activos,
        "2A, 2B, NC-PPD3 y los casos 4 NC-PPD1/NC-PPD4 deben estar activos",
    )
    revisar(
        {"LIBRO-3", "LIBRO-PPD-E1", "LIBRO-PPD-E2", "LIBRO-PPD-E3", "LIBRO-PPD-E4", "LIBRO-PPD-E5",
         "LIBRO-NC-PPD2"} <= inactivos,
        "los casos pendientes del fiscalista o de cambio de cálculo deben estar inactivos",
    )
    revisar(len(doc["escenarios"]) == len(activos | inactivos), "cada escenario debe tener id único")
    revisar(len(activos) == 5, "deben ser cinco escenarios activos")
    revisar(len(inactivos) == 7, "deben ser siete escenarios inactivos")


def test_activos_pasan_con_lector_esperado() -> None:
    doc = _doc()
    reporte = evaluar_escenarios(doc, lambda esc, a, m: _libro_desde_esperado(esc, a, m))
    r = reporte["resumen"]
    revisar(r["errores"] == 0 and r["cumple"] is True, "los activos con su esperado deben cumplir")
    revisar(r["escenarios_activos"] == 5 and r["evaluados"] == 5 and r["ok"] == 5, "deben evaluarse 5/5 activos")
    revisar(r["no_activados"] == 7, "los 7 escenarios pendientes deben listarse como no activados")
    revisar(r["invariantes_fallidas"] == 0, "los invariantes deben pasar")
    texto = formatear_reporte(reporte)
    revisar("LIBRO-2A" in texto and "LIBRO-NC-PPD3" in texto, "el texto debe nombrar los activos")
    revisar("LIBRO-3" in texto and "LIBRO-PPD-E4" in texto, "el texto debe listar los no activados")


def test_un_centavo_falla() -> None:
    doc = _doc()
    esc = next(e for e in doc["escenarios"] if e["id"] == "LIBRO-2B")
    esc["esperado_por_mes"]["2026-12"]["acreditable_iva"] = "1066.65"

    def lector(e, a, m):
        libro = _libro_desde_esperado(e, a, m)
        if e["id"] == "LIBRO-2B" and (a, m) == (2026, 12):
            libro["acreditable"]["total_iva"] = "1066.66"
        return libro

    reporte = evaluar_escenarios(doc, lector)
    r = reporte["resumen"]
    revisar(r["cumple"] is False and r["ok"] == 4, "un centavo distinto en un mes debe fallar el escenario")
    activo = next(x for x in reporte["activos"] if x["id"] == "LIBRO-2B")
    revisar(any("2026-12.acreditable_iva" in f for f in activo["fallas"]), "la falla debe señalar mes y campo")


def test_invariantes() -> None:
    doc = _doc()

    def lector_negativo(e, a, m):
        libro = _libro_desde_esperado(e, a, m)
        if e["id"] == "LIBRO-2A" and (a, m) == (2026, 11):
            libro["pendiente_ppd_iva"] = "-1.00"
        return libro

    reporte = evaluar_escenarios(doc, lector_negativo)
    activo = next(x for x in reporte["activos"] if x["id"] == "LIBRO-2A")
    revisar(any("pendiente_iva negativo" in f for f in activo["invariantes_fallidas"]), "un pendiente negativo debe romper invariante")
    revisar(reporte["resumen"]["cumple"] is False, "un invariante roto debe dejar el reporte sin cumplir")

    def lector_suma_rota(e, a, m):
        libro = _libro_desde_esperado(e, a, m)
        if e["id"] == "LIBRO-2B" and (a, m) == (2026, 12):
            libro["acreditable"]["total_iva"] = "1000.00"
        return libro

    reporte2 = evaluar_escenarios(doc, lector_suma_rota)
    activo2 = next(x for x in reporte2["activos"] if x["id"] == "LIBRO-2B")
    revisar(
        any("!= IVA neto recibido" in f for f in activo2["invariantes_fallidas"]),
        "acreditable + pendiente distinto del IVA neto debe romper invariante",
    )

    def lector_doble_nota(e, a, m):
        libro = _libro_desde_esperado(e, a, m)
        if e["id"] == "LIBRO-NC-PPD3" and (a, m) == (2026, 12):
            libro["acreditable"]["total_iva"] = "-320.00"
        return libro

    reporte3 = evaluar_escenarios(doc, lector_doble_nota)
    activo3 = next(x for x in reporte3["activos"] if x["id"] == "LIBRO-NC-PPD3")
    revisar(bool(activo3["invariantes_fallidas"]), "restar la nota dos veces debe romper invariante")


def test_inactivo_no_se_evalua() -> None:
    doc = _doc()

    def lector(e, a, m):
        if e["id"] == "LIBRO-3":
            raise AssertionError("no se debe leer un escenario inactivo")
        return _libro_desde_esperado(e, a, m)

    reporte = evaluar_escenarios(doc, lector)
    revisar(reporte["resumen"]["evaluados"] == 5, "solo se evalúan los activos")
    revisar(all(x["id"] != "LIBRO-3" for x in reporte["activos"]), "LIBRO-3 no debe evaluarse")
    revisar(any(x["id"] == "LIBRO-3" for x in reporte["no_activados"]), "LIBRO-3 debe aparecer como no activado")


def test_e1_campos_completos_por_mes() -> None:
    doc = _doc()
    esc = next(e for e in doc["escenarios"] if e["id"] == "LIBRO-2A")
    esc["esperado_por_mes"]["2026-11"].pop("pendiente_iva")
    errores = validar_documento(doc)
    revisar(
        any("faltan campos esperados" in e and "pendiente_iva" in e for e in errores),
        "E1: un mes sin pendiente_iva debe fallar la validación",
    )
    reporte = evaluar_escenarios(doc, lambda e, a, m: _libro_desde_esperado(e, a, m))
    revisar(reporte["resumen"]["cumple"] is False, "E1: el documento con un campo faltante no cumple")

    doc2 = _doc()
    esc2 = next(e for e in doc2["escenarios"] if e["id"] == "LIBRO-2B")
    del esc2["esperado_por_mes"]["2026-12"]["base_acreditable"]
    errores2 = validar_documento(doc2)
    revisar(
        any("faltan campos esperados" in e and "base_acreditable" in e for e in errores2),
        "E1: un mes sin base_acreditable también falla",
    )


def test_e2_pendiente_causar_obligatorio() -> None:
    doc = _doc()

    def lector_sin_campo(e, a, m):
        libro = _libro_desde_esperado(e, a, m)
        libro.pop("pendiente_causar_iva", None)
        return libro

    reporte = evaluar_escenarios(doc, lector_sin_campo)
    activo = reporte["activos"][0]
    revisar(activo["ok"] is False, "E2: si el libro no trae pendiente_causar_iva el escenario falla")
    revisar(
        any("pendiente_causar_iva" in f for f in activo["fallas"]),
        "E2: la falla nombra el campo pendiente_causar_iva",
    )
    revisar(reporte["resumen"]["cumple"] is False, "E2: falta del campo deja el reporte sin cumplir")


def test_e3_libro3_anotado() -> None:
    doc = _doc()
    esc = next(e for e in doc["escenarios"] if e["id"] == "LIBRO-3")
    revisar(esc["activo"] is False, "LIBRO-3 sigue inactivo")
    revisar("E3" in (esc.get("descripcion") or ""), "E3: LIBRO-3 anota que no carga pagos ni conciliaciones")
    revisar("conciliacion" in (esc.get("nota_criterio") or "").lower() or "conciliación" in (esc.get("nota_criterio") or "").lower(), "E3: la nota de LIBRO-3 aclara que no hay conciliación bancaria cargada")


def test_documento_invalido_y_cli() -> None:
    for malo in ({}, {"escenarios": []}, {"escenarios": [{"id": "X", "activo": "si"}]}):
        errores = validar_documento(malo)
        revisar(bool(errores), f"documento inválido debe reportar errores: {malo!r}")
        reporte = evaluar_escenarios(malo, lambda e, a, m: {})
        revisar(reporte["resumen"]["cumple"] is False, "documento inválido no debe cumplir")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = evaluador_main(["--escenarios", "/ruta/que/no/existe.json"])
    revisar(rc == 1 and "ERROR" in err.getvalue() and "Traceback" not in err.getvalue(), "archivo inexistente falla con error controlado")


def main() -> int:
    test_escenarios_validos()
    test_activos_pasan_con_lector_esperado()
    test_un_centavo_falla()
    test_invariantes()
    test_inactivo_no_se_evalua()
    test_e1_campos_completos_por_mes()
    test_e2_pendiente_causar_obligatorio()
    test_e3_libro3_anotado()
    test_documento_invalido_y_cli()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print("  -", fallo)
        return 1
    print("Todas las pruebas del evaluador de escenarios del Libro de IVA pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
