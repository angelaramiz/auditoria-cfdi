"""Pruebas del simulador.

Además de que el tablero pase, se comprueba que el tablero *puede* fallar:
un auditor que se coma un hallazgo, que invente uno, que ignore el Setup o
que dé otra cifra en la evidencia tiene que salir reprobado. Si el simulador
aprobara cualquier cosa, no mediría nada.

Corre con: python pruebas_simulador.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from actores import ACTORES, avisos_de, verificar_avisos
from dominio import Hallazgo, d
from gates import Auditoria, Gate, auditar
from simulador import (
    SETUP_DIVISAS_DOCUMENTO,
    construir_casos,
    correr,
    evaluar,
    exportar,
    informe,
    resumen,
)
from simulador_semillas import construir_casos_semilla
from simulador_expedientes import exportar_expedientes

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
    revisar(len(resultados) == 47, f"47 casos armados ({len(resultados)})")
    revisar(datos["controles"] == 10, "10 controles")
    revisar(datos["defectos"] == 37, "37 casos con defectos o alertas")
    revisar(
        datos["veredictos_correctos"] == 47,
        f"47/47 veredictos correctos ({datos['veredictos_correctos']})",
    )
    revisar(all(r.veredicto == "PASA" for r in resultados), "ningún caso reprueba")
    revisar(
        all(not r.extra and not r.faltantes for r in resultados),
        "expectativas exactas: sin faltantes ni sobrantes",
    )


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
    revisar(datos["avisos"] == total == 43, f"la bandeja recibió los {total} avisos")
    revisar(
        set(datos["por_actor"]) == {"proveedor", "interno", "fiscalista", "sistema"},
        "los cuatro responsables reciben avisos",
    )
    revisar(all(a in ACTORES for a in datos["por_actor"]), "cada actor tiene rol legible")


def test_avisos_duplicados() -> None:
    print("Avisos cuando dos hallazgos comparten código y causante")
    hallazgo = Hallazgo(
        "CONC_MONEDA_INVALIDA", "BLOQUEO", "Sin tipo de cambio", "$", "USD",
        "interno", "corregir Setup",
    )
    auditoria = Auditoria(
        "00000000-0000-4000-8000-000000000099", "EXCEPCION", None, d("116.00"),
        gates=[Gate("G4", "Conciliación", "FALLA", [hallazgo, hallazgo])],
    )
    avisos = avisos_de(auditoria, "X")
    revisar(len(avisos) == 2, "dos hallazgos iguales generan dos avisos")
    revisar(verificar_avisos(auditoria, avisos) == [], "los dos avisos cuentan por separado y pasan")
    problemas = verificar_avisos(auditoria, avisos[:1])
    revisar(
        any("faltan 1 aviso" in p for p in problemas),
        "si falta uno de los dos, se reporta el faltante",
    )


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
    falso = Auditoria(
        caso.factura.uuid, "EXCEPCION", None, caso.factura.total,
        gates=[Gate("G3", "Cuadre", "FALLA", [inventado])],
    )
    resultado = evaluar(caso, falso)
    revisar(resultado.veredicto == "FALLA", "un falso positivo reprueba")
    revisar(any("sobró" in m for m in resultado.motivos), "el motivo dice qué sobró")


def test_setup_no_se_ignora() -> None:
    print("El tablero detecta a un auditor que ignora el Setup")
    casos = {c.id: c for c in construir_casos()}

    # T01 es material con 2% de tolerancia: con la política por omisión de
    # servicios (0%) el mismo caso saldría bloqueado.
    caso = casos["T01"]
    sin_setup = auditar(caso.factura, caso.contexto, "servicios", None)
    resultado = evaluar(caso, sin_setup)
    revisar(resultado.veredicto == "FALLA", "T01 con tolerancia de servicios reprueba")
    revisar("CONC_DIFERENCIA_OC" in resultado.extra, "el motivo es el bloqueo que no tocaba")

    # M05 solo bloquea si se respeta la fuente 'setup' para el tipo de cambio.
    caso = casos["M05"]
    con_documento = auditar(caso.factura, caso.contexto, caso.tipo_gasto, SETUP_DIVISAS_DOCUMENTO)
    resultado = evaluar(caso, con_documento)
    revisar(resultado.veredicto == "FALLA", "M05 con fuente 'documento' en vez de 'setup' reprueba")


def test_evidencia_al_centavo() -> None:
    print("Evidencia numérica exacta")
    por_id = {r.caso.id: r for r in correr()}

    t01 = por_id["T01"].evidencia
    revisar(
        t01["oc.diferencia"] == "20.00" and t01["oc.tolerancia"] == "20.00"
        and t01["oc.excede"] == "False",
        "T01: diferencia 20.00 contra tolerancia 20.00 no excede",
    )
    t02 = por_id["T02"].evidencia
    revisar(
        t02["oc.diferencia"] == "20.01" and t02["oc.tolerancia"] == "20.00"
        and t02["oc.excede"] == "True",
        "T02: 20.01 contra tolerancia 20.00 sí excede",
    )
    t04 = por_id["T04"].evidencia
    t05 = por_id["T05"].evidencia
    revisar(
        t04["oc.diferencia"] == "0.50" and t04["oc.tolerancia"] == "0.50"
        and t05["oc.diferencia"] == "0.51" and t05["oc.tolerancia"] == "0.50",
        "T04/T05: la tolerancia fija de 50 centavos corta exactamente en 0.50",
    )
    m03 = por_id["M03"].evidencia
    revisar(
        m03["oc.moneda"] == "MXN" and m03["oc.monto_factura"] == "2146.00"
        and m03["oc.monto_oc"] == "2200.00" and m03["oc.diferencia"] == "-54.00",
        "M03: USD 116.00 a 18.50 = MXN 2,146.00 contra OC de 2,200.00",
    )
    revisar(
        por_id["M04"].evidencia["pagos.sobrepago"] == "True",
        "M04: un centavo de más en pesos marca sobrepago",
    )
    p02 = por_id["P02"].evidencia
    revisar(
        p02["pagos.pagado_interno"] == "10000.00" and p02["pagos.pagado_rep"] == "9000.00"
        and p02["pagos.coincide_rep"] == "False",
        "P02: tesorería 10,000.00 contra REP 9,000.00 no coincide",
    )
    p03 = por_id["P03"].evidencia
    revisar(
        p03["pagos.pagado_interno"] == "23000.00" and p03["pagos.pagado_rep"] == "23000.00"
        and p03["pagos.coincide_rep"] == "True",
        "P03: tesorería y REP suman 23,000.00 y sí coinciden",
    )
    p05 = por_id["P05"].evidencia
    revisar(
        p05["pagos.moneda_factura"] == "USD" and p05["pagos.pagado_rep"] == "116.00"
        and p05["pagos.coincide_rep"] == "True",
        "P05: REP en pesos sobre factura USD da 116.00 USD exactos",
    )

    # Si la expectativa numérica se mueve un centavo, el caso reprueba aunque
    # los códigos de hallazgo sean los correctos.
    caso = por_id["T01"].caso
    movido = replace(caso, evidencia_esperada={"oc.tolerancia": "20.01"})
    resultado = evaluar(movido, auditar(caso.factura, caso.contexto, caso.tipo_gasto, caso.setup))
    revisar(resultado.veredicto == "FALLA", "una evidencia esperada desviada un centavo reprueba")
    revisar(
        any("evidencia oc.tolerancia" in m for m in resultado.motivos),
        "el motivo nombra la cifra que no coincide",
    )


def test_cobertura() -> None:
    print("Cobertura de las puertas")
    codigos = {c for caso in construir_casos() for c in caso.esperados}
    criticos = {
        "INT_UUID", "INT_FECHA_FUTURA", "INT_TOTAL_CERO", "VIG_ESTATUS",
        "FISCAL_IVA", "FISCAL_TASA_INVALIDA", "FISCAL_TOTAL", "FISCAL_SIN_CONCEPTOS",
        "FISCAL_TIPO_CAMBIO", "CONC_SIN_OC", "CONC_OC_NO_APROBADA", "CONC_DIFERENCIA_OC",
        "CONC_SOBREPAGO", "CONC_PUE_SIN_PAGO", "REP_SALDO_INSOLUTO", "REP_PADRE_PUE",
        "REP_MONTO_TOTAL", "CAT_SIN_REGLA", "PRE_CUENTA",
        "CONC_TOLERANCIA", "CONC_TIPO_GASTO_NO_CONFIGURADO", "CONC_TIPO_CAMBIO_DISTINTO",
        "CONC_MONEDA_INVALIDA", "CONC_PUE_PAGO_PARCIAL", "CONC_PAGO_NO_COINCIDE",
        "REP_CADENA_SALDOS", "REP_PARCIALIDAD",
    }
    revisar(criticos <= codigos, "todos los códigos críticos tienen al menos un caso")


def test_semillas() -> None:
    print("Tableros con otras semillas")
    semillas = [1, 2, 3, 7, 19, 42]
    firmas = set()
    conteos = set()
    for semilla in semillas:
        casos = construir_casos(semilla)
        repetidos = construir_casos(semilla)
        revisar(
            [c.id for c in casos] == [c.id for c in repetidos]
            and [c.factura.total for c in casos] == [c.factura.total for c in repetidos],
            f"semilla {semilla}: la misma semilla reproduce el mismo tablero",
        )
        revisar(len(casos) >= 47, f"semilla {semilla}: {len(casos)} casos con variantes extra")
        revisar(len({c.id for c in casos}) == len(casos), f"semilla {semilla}: IDs de caso únicos")
        revisar(
            len({c.factura.uuid for c in casos}) == len(casos),
            f"semilla {semilla}: UUID de factura únicos",
        )
        resultados = correr(semilla)
        revisar(
            all(r.veredicto == "PASA" for r in resultados),
            f"semilla {semilla}: todos los casos pasan ({sum(r.veredicto == 'PASA' for r in resultados)}/{len(resultados)})",
        )
        revisar(
            all(not r.extra and not r.faltantes and not r.problemas_aviso for r in resultados),
            f"semilla {semilla}: expectativas exactas y avisos bien dirigidos",
        )
        codigos = {c for caso in casos for c in caso.esperados}
        criticos = {"INT_UUID", "FISCAL_IVA", "CONC_SOBREPAGO", "REP_MONTO_TOTAL", "CAT_SIN_REGLA"}
        revisar(criticos <= codigos, f"semilla {semilla}: conserva la cobertura de códigos críticos")
        revisar(
            all(c.setup is not None for c in casos if c.sector in {"tolerancia", "moneda", "setup"}),
            f"semilla {semilla}: tolerancias, moneda y Setup llevan política explícita",
        )
        firmas.add((len(casos), tuple(sorted(c.factura.uuid for c in casos)), sum(c.factura.total for c in casos)))
        conteos.add(len(casos))
    revisar(len(firmas) == len(semillas), "cada semilla produce facturas y montos distintos")
    revisar(len(conteos) >= 3, f"la cantidad de casos cambia entre semillas ({sorted(conteos)})")
    revisar(
        [c.id for c in construir_casos(0)] == [c.id for c in construir_casos()],
        "semilla 0 conserva el tablero base de 47 casos",
    )

    # El tablero con semilla también sabe reprobar: un auditor ciego falla.
    caso = next(c for c in construir_casos(7) if c.id == "D07")
    ciego = Auditoria(caso.factura.uuid, "LISTO", None, caso.factura.total, gates=[])
    revisar(evaluar(caso, ciego).veredicto == "FALLA", "semilla 7: un auditor ciego reprueba")
    revisar(len(construir_casos_semilla(7)) == len(construir_casos(7)), "el atajo de semilla da el mismo tablero")

    # Las variantes de crédito conservan el UUID relacionado y su control pasa.
    control = next(c for c in construir_casos(7) if c.id == "C04")
    revisar(bool(control.factura.uuid_relacionado), "semilla 7: C04 trae UUID relacionado distinto")


def test_expedientes() -> None:
    print("Expedientes por responsable")
    resultados = correr()
    datos = resumen(resultados)
    carpeta = Path(tempfile.mkdtemp(prefix="expedientes_sim_"))
    exportar_expedientes(resultados, carpeta)

    archivos = {
        "proveedor": "expediente_proveedor.md",
        "interno": "expediente_interno.md",
        "fiscalista": "expediente_fiscalista.md",
        "sistema": "expediente_sistema.md",
    }
    textos: dict[str, str] = {}
    for actor, archivo in archivos.items():
        ruta = carpeta / archivo
        revisar(ruta.exists(), f"existe {archivo}")
        textos[actor] = ruta.read_text(encoding="utf-8")
        revisar(
            textos[actor].count("\n- [") == datos["por_actor"][actor],
            f"{actor}: {datos['por_actor'][actor]} avisos en su expediente",
        )

    revisar("## D07" in textos["proveedor"] and "FISCAL_IVA" in textos["proveedor"],
            "Proveedor recibe el caso del IVA mal")
    revisar("## D13" in textos["interno"] and "## D13" not in textos["proveedor"],
            "el caso sin OC va a tesorería y no al proveedor")
    revisar("## P02" in textos["interno"] and "CONC_PAGO_NO_COINCIDE" in textos["interno"],
            "Tesorería recibe la diferencia contra el REP")
    revisar("## T06" in textos["sistema"] and "CONC_TIPO_GASTO_NO_CONFIGURADO" in textos["sistema"],
            "Sistema recibe el tipo de gasto ausente en Setup")
    revisar(
        "tasas: USD=18.50" in textos["proveedor"] and "OC-001" in textos["proveedor"],
        "los hechos traen el Setup y la orden de compra",
    )
    revisar(
        "## M04" in textos["interno"] and "CONC_SOBREPAGO" in textos["interno"],
        "Tesorería recibe el sobrepago de un centavo en pesos",
    )
    revisar(
        "no detectó" not in textos["proveedor"] and "sobró" not in textos["proveedor"],
        "el expediente no filtra la respuesta esperada del tablero",
    )
    revisar(
        "## C01" not in textos["fiscalista"] and "## M01" not in textos["proveedor"],
        "los controles sin hallazgos no generan avisos",
    )


def test_exportacion() -> None:
    print("Exportación a JSON")
    resultados = correr()
    ruta = os.path.join(tempfile.gettempdir(), "simulacion_prueba.json")
    exportar(resultados, ruta)
    with open(ruta, encoding="utf-8") as archivo:
        datos = json.load(archivo)
    revisar(datos["resumen"]["casos"] == 47, "el resumen trae los 47 casos")
    revisar(len(datos["casos"]) == 47, "el detalle trae los 47 casos")
    revisar(
        all("avisos" in c and "veredicto" in c for c in datos["casos"]),
        "cada caso trae avisos y veredicto",
    )
    revisar(
        all("setup" in c and "tipo_gasto" in c and "evidencia" in c for c in datos["casos"]),
        "cada caso trae Setup, tipo de gasto y evidencia",
    )
    t01 = next(c for c in datos["casos"] if c["id"] == "T01")
    revisar(
        t01["setup"]["tolerancias"]["materiales"]["puntos_base"] == 200
        and t01["evidencia"]["oc.tolerancia"] == "20.00",
        "T01 exporta la tolerancia configurada y su cifra exacta",
    )
    revisar(
        datos["resumen"]["por_sector"].get("control") == 10
        and datos["resumen"]["por_sector"].get("tolerancia") == 5,
        "el resumen trae el conteo por sector",
    )
    revisar("SIMULADOR DE AUDITORÍA" in informe(resultados), "el informe en texto se arma")


def main() -> int:
    test_tablero_completo()
    test_controles_limpios()
    test_avisos()
    test_avisos_duplicados()
    test_el_tablero_reprueba()
    test_setup_no_se_ignora()
    test_evidencia_al_centavo()
    test_semillas()
    test_cobertura()
    test_expedientes()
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
