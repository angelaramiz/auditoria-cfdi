"""Calificador de borrador para el conjunto de referencia fiscal.

Lee un manifiesto de casos con la verdad esperada (estado, códigos, gravedad,
causante y evidencia numérica opcional) y una salida de resultados del motor
(el JSON que exporta ``simulador.py --json`` o el mismo formato con casos y
hallazgos). Calcula falsos positivos (FP) y falsos negativos (FN) por caso,
por regla y por puerta.

Es un borrador interno: no sustituye la validación de un fiscalista ni
certifica la exactitud del resultado fiscal. No usa base de datos ni red.

17/17 con 0 FP y 0 FN es solo línea base de regresión: los casos salen del
mismo simulador y las respuestas esperadas las escribió el proyecto, así que
no mide exactitud fiscal. Los huecos declarados en ``no_cubiertos`` aparecen
siempre en el reporte (JSON y texto) y no cuentan como acierto ni como FN.

Uso:
    python referencia_eval.py --manifiesto referencia/manifiesto_v0.json \
        --resultados /tmp/simulacion.json [--json-salida reporte.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Prefijo del código -> puerta o etapa que lo produce.
PUERTA_POR_PREFIJO = {
    "XML": "INGESTA",
    "DOC": "INGESTA",
    "INT": "G1",
    "VIG": "G2",
    "FISCAL": "G3",
    "CONC": "G4",
    "REP": "G4",
    "CAT": "G5",
    "PRE": "G6",
}
PUERTAS = ("INGESTA", "G1", "G2", "G3", "G4", "G5", "G6", "OTRA")
ADVERTENCIA = (
    "Borrador interno sin validar por fiscalista. 17/17 con 0 FP y 0 FN sirve "
    "como base de regresión, pero no mide exactitud fiscal: los casos salen "
    "del mismo simulador y las respuestas esperadas las escribió el proyecto."
)


def _normalizar_no_cubiertos(manifiesto: dict) -> list[dict]:
    """Devuelve siempre la lista de huecos declarados, con tema y motivo."""
    salida: list[dict] = []
    for item in manifiesto.get("no_cubiertos", []) or []:
        if isinstance(item, dict):
            salida.append({
                "tema": str(item.get("tema", "sin_nombre")),
                "motivo": str(item.get("motivo", "")),
            })
        else:
            salida.append({"tema": str(item), "motivo": ""})
    return salida


def puerta_de(codigo: str) -> str:
    prefijo = codigo.split("_", 1)[0]
    return PUERTA_POR_PREFIJO.get(prefijo, "OTRA")


def _leer_json(ruta: str | Path) -> dict:
    with open(ruta, encoding="utf-8") as archivo:
        datos = json.load(archivo)
    if not isinstance(datos, dict):
        raise ValueError("El archivo debe contener un objeto JSON.")
    return datos


def _hallazgos_actuales(caso: dict) -> list[dict]:
    """Normaliza los hallazgos observados de un caso de resultado.

    Acepta ``hallazgos`` (lista de objetos), ``avisos`` (formato del simulador)
    o ``hallados`` (lista de códigos sueltos).
    """
    if isinstance(caso.get("hallazgos"), list):
        salida = []
        for h in caso["hallazgos"]:
            if isinstance(h, dict) and h.get("codigo"):
                salida.append({
                    "codigo": str(h["codigo"]),
                    "gravedad": h.get("gravedad"),
                    "causante": h.get("causante") or h.get("actor"),
                })
        return salida
    if isinstance(caso.get("avisos"), list):
        salida = []
        vistos: set[str] = set()
        for a in caso["avisos"]:
            if isinstance(a, dict) and a.get("codigo") and a["codigo"] not in vistos:
                vistos.add(a["codigo"])
                salida.append({
                    "codigo": str(a["codigo"]),
                    "gravedad": a.get("gravedad"),
                    "causante": a.get("actor") or a.get("causante"),
                })
        return salida
    if isinstance(caso.get("hallados"), list):
        return [{"codigo": str(c), "gravedad": None, "causante": None} for c in caso["hallados"]]
    return []


def _buscar_resultado(resultados: dict, caso_manifiesto: dict) -> dict | None:
    clave = caso_manifiesto.get("resultado_id") or caso_manifiesto["id"]
    for caso in resultados.get("casos", []):
        if caso.get("id") == clave:
            return caso
    return None


def evaluar(manifiesto: dict, resultados: dict) -> dict:
    """Compara el manifiesto contra los resultados y devuelve el reporte."""
    por_regla: dict[str, dict] = {}
    por_puerta = {
        p: {"tp": 0, "fp": 0, "fn": 0}
        for p in PUERTAS
    }
    totales = {"esperados": 0, "detectados": 0, "tp": 0, "fp": 0, "fn": 0}
    casos_reporte: list[dict] = []
    casos_con_fp = 0
    casos_con_fn = 0
    estados_incorrectos = 0
    evidencias_fallidas = 0
    discrepancias_metadatos = 0
    controles_limpios = 0
    controles_con_bloqueo_inventado = 0
    excepciones_esperadas = 0
    fn_bloqueos_fiscales_vigencia: list[dict] = []
    fn_bloqueos: list[dict] = []
    faltantes_resultado: list[str] = []
    no_cubiertos = _normalizar_no_cubiertos(manifiesto)

    def acumular(regla: dict, clave: str, n: int = 1) -> None:
        regla[clave] = regla.get(clave, 0) + n

    for caso in manifiesto.get("casos", []):
        if caso.get("cobertura") == "no_cubierto":
            continue
        cid = caso.get("id", "?")
        esperado = caso.get("esperado", {})
        estado_esperado = esperado.get("estado")
        esperados = esperado.get("hallazgos", []) or []
        evidencia_esperada = esperado.get("evidencia", {}) or {}
        if estado_esperado == "EXCEPCION":
            excepciones_esperadas += 1
        es_control_limpio = estado_esperado == "LISTO" and not esperados
        if es_control_limpio:
            controles_limpios += 1

        resultado = _buscar_resultado(resultados, caso)
        if resultado is None:
            faltantes_resultado.append(cid)
            actuales: list[dict] = []
            estado_actual = None
            evidencia_actual: dict = {}
        else:
            actuales = _hallazgos_actuales(resultado)
            estado_actual = resultado.get("estado")
            evidencia_actual = resultado.get("evidencia", {}) or {}

        esperados_por_codigo = {h["codigo"]: h for h in esperados}
        actuales_por_codigo = {h["codigo"]: h for h in actuales}
        codigos_esperados = set(esperados_por_codigo)
        codigos_actuales = set(actuales_por_codigo)

        faltantes = sorted(codigos_esperados - codigos_actuales)
        sobrantes = sorted(codigos_actuales - codigos_esperados)
        acertados = sorted(codigos_esperados & codigos_actuales)

        discrepancias: list[str] = []
        for codigo in acertados:
            esp = esperados_por_codigo[codigo]
            act = actuales_por_codigo[codigo]
            if esp.get("gravedad") and act.get("gravedad") and esp["gravedad"] != act["gravedad"]:
                discrepancias.append(
                    f"{codigo}: gravedad {act['gravedad']}, se esperaba {esp['gravedad']}"
                )
            if esp.get("causante") and act.get("causante") and esp["causante"] != act["causante"]:
                discrepancias.append(
                    f"{codigo}: causante {act['causante']}, se esperaba {esp['causante']}"
                )

        evidencia_fallas = []
        for clave, valor in evidencia_esperada.items():
            observado = evidencia_actual.get(clave, "(ausente)")
            if str(observado) != str(valor):
                evidencia_fallas.append(f"{clave}: {observado}, se esperaba {valor}")

        estado_ok = estado_actual == estado_esperado
        if not estado_ok:
            estados_incorrectos += 1
        if faltantes:
            casos_con_fn += 1
        if sobrantes:
            casos_con_fp += 1
        if evidencia_fallas:
            evidencias_fallidas += 1
        if discrepancias:
            discrepancias_metadatos += 1

        hallazgos_fp = [actuales_por_codigo[c] for c in sobrantes]
        if es_control_limpio:
            inventado = any(
                (h.get("gravedad") == "BLOQUEO")
                or (h.get("gravedad") is None and estado_actual == "EXCEPCION")
                for h in hallazgos_fp
            )
            if inventado:
                controles_con_bloqueo_inventado += 1

        # Totales y desglose por regla y puerta.
        totales["esperados"] += len(codigos_esperados)
        totales["detectados"] += len(codigos_actuales)
        totales["tp"] += len(acertados)
        totales["fp"] += len(sobrantes)
        totales["fn"] += len(faltantes)
        for codigo in acertados:
            regla = por_regla.setdefault(codigo, {"tp": 0, "fp": 0, "fn": 0})
            acumular(regla, "tp")
            acumular(por_puerta[puerta_de(codigo)], "tp")
        for codigo in sobrantes:
            regla = por_regla.setdefault(codigo, {"tp": 0, "fp": 0, "fn": 0})
            acumular(regla, "fp")
            acumular(por_puerta[puerta_de(codigo)], "fp")
        for codigo in faltantes:
            regla = por_regla.setdefault(codigo, {"tp": 0, "fp": 0, "fn": 0})
            acumular(regla, "fn")
            acumular(por_puerta[puerta_de(codigo)], "fn")
            esp = esperados_por_codigo[codigo]
            if esp.get("gravedad") == "BLOQUEO":
                item = {"caso": cid, "codigo": codigo, "puerta": puerta_de(codigo)}
                fn_bloqueos.append(item)
                if puerta_de(codigo) in ("G2", "G3"):
                    fn_bloqueos_fiscales_vigencia.append(item)

        casos_reporte.append({
            "id": cid,
            "estado_esperado": estado_esperado,
            "estado": estado_actual,
            "estado_ok": estado_ok,
            "acertados": acertados,
            "faltantes": faltantes,
            "sobrantes": sobrantes,
            "evidencia_fallas": evidencia_fallas,
            "discrepancias": discrepancias,
            "ok": estado_ok and not faltantes and not sobrantes
                  and not evidencia_fallas and not discrepancias,
        })

    casos_evaluados = len(casos_reporte)
    tasa_fp_sobre_esperados = (
        round(totales["fp"] / totales["esperados"], 4) if totales["esperados"] else 0.0
    )
    tasa_fp_sobre_casos = round(casos_con_fp / casos_evaluados, 4) if casos_evaluados else 0.0
    tasa_fp_sobre_excepciones = (
        round(casos_con_fp / excepciones_esperadas, 4) if excepciones_esperadas else 0.0
    )
    cumple_criterio = (
        len(fn_bloqueos_fiscales_vigencia) == 0
        and controles_con_bloqueo_inventado == 0
        and tasa_fp_sobre_esperados < 0.10
        and estados_incorrectos == 0
        and not faltantes_resultado
    )

    return {
        "advertencia": ADVERTENCIA,
        "manifiesto": {
            "version": manifiesto.get("version"),
            "estado": manifiesto.get("estado"),
            "base": manifiesto.get("base"),
        },
        "resumen": {
            "casos_evaluados": casos_evaluados,
            "casos_ok": sum(1 for c in casos_reporte if c["ok"]),
            "casos_con_falsos_negativos": casos_con_fn,
            "casos_con_falsos_positivos": casos_con_fp,
            "estados_incorrectos": estados_incorrectos,
            "evidencias_fallidas": evidencias_fallidas,
            "discrepancias_metadatos": discrepancias_metadatos,
            "faltantes_sin_resultado": faltantes_resultado,
            "hallazgos_esperados": totales["esperados"],
            "hallazgos_detectados": totales["detectados"],
            "tp": totales["tp"],
            "fp": totales["fp"],
            "fn": totales["fn"],
            "tasa_fp_sobre_hallazgos_esperados": tasa_fp_sobre_esperados,
            "tasa_fp_sobre_casos": tasa_fp_sobre_casos,
            "tasa_fp_sobre_excepciones_esperadas": tasa_fp_sobre_excepciones,
            "controles_limpios": controles_limpios,
            "controles_con_bloqueo_inventado": controles_con_bloqueo_inventado,
            "fn_bloqueos_fiscales_y_vigencia": fn_bloqueos_fiscales_vigencia,
            "fn_bloqueos_total": fn_bloqueos,
            "cumple_criterio_interno": cumple_criterio,
            "no_cubiertos": len(no_cubiertos),
        },
        "por_regla": dict(sorted(por_regla.items())),
        "por_puerta": por_puerta,
        "casos": casos_reporte,
        "no_cubiertos": no_cubiertos,
    }


def formatear_reporte(reporte: dict) -> str:
    r = reporte["resumen"]
    lineas = [
        "CALIFICADOR DE REFERENCIA FISCAL (borrador interno, sin validar por fiscalista)",
        "AVISO: 17/17 con 0 FP y 0 FN es base de regresión, no mide exactitud fiscal:",
        "los casos salen del mismo simulador y las respuestas esperadas las escribió el proyecto.",
        f"Manifiesto: {reporte['manifiesto'].get('version')} · {reporte['manifiesto'].get('estado')}",
        f"Casos evaluados: {r['casos_evaluados']} · OK: {r['casos_ok']}",
        (
            f"Hallazgos: esperados {r['hallazgos_esperados']} · detectados {r['hallazgos_detectados']} · "
            f"TP {r['tp']} · FP {r['fp']} · FN {r['fn']}"
        ),
        (
            "Tasas FP: sobre hallazgos esperados "
            f"{r['tasa_fp_sobre_hallazgos_esperados']:.2%} · sobre casos {r['tasa_fp_sobre_casos']:.2%} · "
            f"sobre excepciones esperadas {r['tasa_fp_sobre_excepciones_esperadas']:.2%}"
        ),
        (
            f"Controles limpios: {r['controles_limpios']} · con bloqueo inventado: "
            f"{r['controles_con_bloqueo_inventado']}"
        ),
        (
            "FN en bloqueos fiscales y de vigencia (G2/G3): "
            f"{len(r['fn_bloqueos_fiscales_y_vigencia'])} · FN en cualquier bloqueo: "
            f"{len(r['fn_bloqueos_total'])}"
        ),
        (
            f"Estados incorrectos: {r['estados_incorrectos']} · evidencias fallidas: "
            f"{r['evidencias_fallidas']} · discrepancias de metadatos: {r['discrepancias_metadatos']}"
        ),
        f"¿Cumple el criterio interno propuesto?: {'SÍ' if r['cumple_criterio_interno'] else 'NO'}",
        f"No cubiertos declarados: {len(reporte['no_cubiertos'])} (no cuentan como acierto ni FN)",
        "",
        "No cubiertos (siempre presentes en el resultado):",
    ]
    no_cubiertos = reporte.get("no_cubiertos") or []
    if no_cubiertos:
        for nc in no_cubiertos:
            if isinstance(nc, dict):
                lineas.append(f"  {nc.get('tema', 'sin_nombre')}: {nc.get('motivo', '')}")
            else:
                lineas.append(f"  {nc}")
    else:
        lineas.append("  (ninguno declarado)")
    lineas += [
        "",
        "Detalle por caso:",
    ]
    for c in reporte["casos"]:
        marca = "OK" if c["ok"] else "FALLA"
        lineas.append(
            f"  {c['id']:<6} {marca:<5} estado {c['estado_esperado']} → {c['estado']}"
            f" · faltantes={c['faltantes']} · sobrantes={c['sobrantes']}"
        )
        for falla in c["evidencia_fallas"]:
            lineas.append(f"         evidencia: {falla}")
        for disc in c["discrepancias"]:
            lineas.append(f"         metadatos: {disc}")
    reglas_con_problemas = [
        (codigo, datos) for codigo, datos in reporte["por_regla"].items() if datos["fp"] or datos["fn"]
    ]
    if reglas_con_problemas:
        lineas.append("")
        lineas.append("Reglas con FP o FN:")
        for codigo, datos in reglas_con_problemas:
            lineas.append(f"  {codigo}: TP {datos['tp']}, FP {datos['fp']}, FN {datos['fn']}")
    if r["faltantes_sin_resultado"]:
        lineas.append("")
        lineas.append("Casos sin resultado: " + ", ".join(r["faltantes_sin_resultado"]))
    return "\n".join(lineas)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(description="Calificador de referencia fiscal (borrador interno)")
    parser.add_argument("--manifiesto", required=True, help="Ruta del manifiesto JSON")
    parser.add_argument("--resultados", required=True, help="Ruta del JSON de resultados del motor")
    parser.add_argument("--json-salida", help="Opcional: escribe el reporte completo en este JSON")
    args = parser.parse_args(argv)

    manifiesto = _leer_json(args.manifiesto)
    resultados = _leer_json(args.resultados)
    reporte = evaluar(manifiesto, resultados)
    print(formatear_reporte(reporte))
    if args.json_salida:
        Path(args.json_salida).write_text(
            json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nReporte escrito en {args.json_salida}")
    r = reporte["resumen"]
    return 0 if (
        r["casos_ok"] == r["casos_evaluados"] and not r["faltantes_sin_resultado"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
