"""Pruebas del simulador.

Además de que el tablero pase, se comprueba que el tablero *puede* fallar:
un auditor que se coma un hallazgo o que invente uno tiene que salir
reprobado. Si el simulador aprobara cualquier cosa, no mediría nada.

Corre con: python pruebas_simulador.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

from dominio import Hallazgo
from gates import Auditoria, Gate
from simulador import construir_casos, correr, evaluar, exportar, informe, resumen
from actores import ACTORES

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def test_tablero_completo() -> None:
    print("Tablero completo")
    resultados = correr()
    datos = resumen(resultados)
    revisar(len(resultados) == 25, f"25 casos armados ({len(resultados)})")
    revisar(datos["controles"] == 4, "4 controles")
    revisar(datos["defectos"] == 21, "21 defectos")
    revisar(datos["veredictos_correctos"] == 25, f"25/25 veredictos correctos ({datos['veredictos_correctos']})")
    revisar(all(r.veredicto == "PASA" for r in resultados), "ningún caso reprueba")
    revisar(all(not r.extra and not r.faltantes for r in resultados), "expectativas exactas: sin faltantes ni sobrantes")


def test_controles_limpios() -> None:
    print("Controles sin un solo hallazgo")
    for r in correr():
        if r.es_control:
            revisar(len(r.hallados) == 0, f"{r.caso.id} {r.caso.titulo}: cero hallazgos")
            revisar(r.auditoria.estado == "LISTO", f"{r.caso.id}: estado LISTO")


def test_avisos() -> None:
    print("Avisos a responsables")
    resultados = correr()
    total = 0
    for r in resultados:
        revisar(not r.problemas_aviso, f"{r.caso.id}: un aviso por hallazgo y al causante correcto")
        revisar(
            all(a.actor == h.causante for a, h in zip(r.avisos, r.auditoria.hallazgos)),
            f"{r.caso.id}: el actor coincide con el causante",
        )
        total += len(r.avisos)
    datos = resumen(resultados)
    revisar(datos["avisos"] == total, f"la bandeja recibió los {total} avisos")
    revisar(set(datos["por_actor"]) == {"proveedor", "interno", "fiscalista"}, "los tres responsables reciben avisos")
    revisar(all(a in ACTORES for a in datos["por_actor"]), "cada actor tiene rol legible")


def test_el_tablero_reprueba() -> None:
    print("El tablero detecta a un auditor roto")
    casos = {c.id: c for c in construir_casos()}

    # Un auditor que no ve nada en una factura con IVA mal.
    caso = casos["D07"]
    ciego = Auditoria(caso.factura.uuid, "LISTO", None, caso.factura.total, gates=[])
    resultado = evaluar(caso, ciego)
    revisar(resultado.veredicto == "FALLA", "un auditor ciego reprueba")
    revisar(any("no detectó" in m for m in resultado.motivos), "el motivo dice qué faltó")

    # Un auditor que inventa un bloqueo en una factura limpia.
    caso = casos["C01"]
    inventado = Hallazgo("FISCAL_IVA", "BLOQUEO", "IVA inventado", "$160.00", "$150.00", "proveedor")
    falso = Auditoria(caso.factura.uuid, "EXCEPCION", None, caso.factura.total, gates=[Gate("G3", "Cuadre", "FALLA", [inventado])])
    resultado = evaluar(caso, falso)
    revisar(resultado.veredicto == "FALLA", "un falso positivo reprueba")
    revisar(any("sobró" in m for m in resultado.motivos), "el motivo dice qué sobró")


def test_cobertura() -> None:
    print("Cobertura de las puertas")
    codigos = {c for caso in construir_casos() for c in caso.esperados}
    criticos = {
        "INT_UUID", "INT_FECHA_FUTURA", "INT_TOTAL_CERO", "VIG_ESTATUS",
        "FISCAL_IVA", "FISCAL_TASA_INVALIDA", "FISCAL_TOTAL", "FISCAL_SIN_CONCEPTOS",
        "FISCAL_TIPO_CAMBIO", "CONC_SIN_OC", "CONC_OC_NO_APROBADA", "CONC_DIFERENCIA_OC",
        "CONC_SOBREPAGO", "CONC_PUE_SIN_PAGO", "REP_SALDO_INSOLUTO", "REP_PADRE_PUE",
        "REP_MONTO_TOTAL", "CAT_SIN_REGLA", "PRE_CUENTA",
    }
    revisar(criticos <= codigos, "todos los códigos críticos tienen al menos un caso")


def test_exportacion() -> None:
    print("Exportación a JSON")
    resultados = correr()
    ruta = os.path.join(tempfile.gettempdir(), "simulacion_prueba.json")
    exportar(resultados, ruta)
    with open(ruta, encoding="utf-8") as archivo:
        datos = json.load(archivo)
    revisar(datos["resumen"]["casos"] == 25, "el resumen trae los 25 casos")
    revisar(len(datos["casos"]) == 25, "el detalle trae los 25 casos")
    revisar(all("avisos" in c and "veredicto" in c for c in datos["casos"]), "cada caso trae avisos y veredicto")
    revisar("SIMULADOR DE AUDITORÍA" in informe(resultados), "el informe en texto se arma")


def main() -> int:
    test_tablero_completo()
    test_controles_limpios()
    test_avisos()
    test_el_tablero_reprueba()
    test_cobertura()
    test_exportacion()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        for fallo in fallos:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas del simulador pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
