"""Calificador de borrador para el conjunto de referencia fiscal.

Lee un manifiesto de casos con la verdad esperada (estado, códigos, gravedad,
causante y evidencia numérica opcional) y una salida de resultados del motor
(el JSON que exporta ``simulador.py --json`` o el mismo formato con casos y
hallazgos). Calcula falsos positivos (FP) y falsos negativos (FN) por caso,
por regla y por puerta.

Es un borrador interno: no sustituye la validación de un fiscalista ni
certifica la exactitud del resultado fiscal. No usa base de datos ni red.

47/47 con 0 FP y 0 FN es solo línea base de regresión: los casos salen del
mismo simulador y las respuestas esperadas las escribió el proyecto, así que
no mide exactitud fiscal. Los 4 casos nuevos de IVA llevan nota de criterio
pendiente del fiscalista. Los huecos declarados en ``no_cubiertos`` aparecen
siempre en el reporte (JSON y texto) y no cuentan como acierto ni como FN.

Uso:
    python referencia_eval.py --manifiesto referencia/manifiesto_v0.json \
        --resultados /tmp/simulacion.json [--json-salida reporte.json]
"""

from __future__ import annotations

import argparse
import hashlib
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
# Tablero base (semilla 0): los 47 casos del manifiesto v0.4 (43 originales y
# 4 de IVA), con su resultado_id fijo. Si falta uno, cambia el emparejamiento o se agrega otro,
# el calificador falla cerrado.
CASOS_BASE: dict[str, str] = {
    "S-001": "C01", "S-002": "C02", "S-003": "C03", "S-004": "C04",
    "S-005": "D01", "S-006": "D04", "S-007": "D06", "S-008": "D07",
    "S-009": "D08", "S-010": "D12", "S-011": "D15", "S-012": "D17",
    "S-013": "D18", "S-014": "P03", "S-015": "D21", "S-016": "M05",
    "S-017": "P06", "S-018": "D02", "S-019": "D03", "S-020": "D05",
    "S-021": "D09", "S-022": "D10", "S-023": "D11", "S-024": "D13",
    "S-025": "D14", "S-026": "D16", "S-027": "D19", "S-028": "D20",
    "S-029": "T01", "S-030": "T02", "S-031": "T03", "S-032": "T04",
    "S-033": "T05", "S-034": "T06", "S-035": "M01", "S-036": "M02",
    "S-037": "M03", "S-038": "M04", "S-039": "M06", "S-040": "P01",
    "S-041": "P02", "S-042": "P04", "S-043": "P05",
    "S-044": "C05", "S-045": "C06", "S-046": "D22", "S-047": "C07",
}
# Lista fija de los 11 huecos aprobados. Sustituir un tema por otro es error.
# iva_tasa_cero se retiró en la v0.4 porque el caso 1A (S-044) ya cubre tasa 0%.
TEMAS_NO_CUBIERTOS: tuple[str, ...] = (
    "nomina", "traslado", "efos_69b", "cancelado_sin_consulta_sat",
    "duplicados_globales", "retenciones_no_profesionales",
    "moneda_extranjera_iva_resultados", "no_deducibles_isr",
    "complementos_distintos_pago", "estatus_sat_real_y_efirma",
    "notas_credito_otro_mes",
)
# Exclusiones aprobadas: ninguna. Cualquier caso excluido es error.
EXCLUSIONES_APROBADAS: dict[str, str] = {}
# Huella canónica de estado, hallazgos (código, gravedad, causante),
# evidencia, fundamento de los 47 esperados y tema/motivo de los no cubiertos.
# Un cambio exige actualizarla a propósito tras revisión explícita (y del
# fiscalista cuando esté asignado).
HUELLA_ESPERADOS = "6a31cdcb00faff7add3c6f5bace6e030b4e932ce78f6d2e8c3f53f50cb9afb14"
GRAVEDADES_VALIDAS = ("BLOQUEO", "ALERTA", "INFO")
ADVERTENCIA = (
    "Borrador interno sin validar por fiscalista. 47/47 con 0 FP y 0 FN es "
    "base de regresión, pero no mide exactitud fiscal: los casos salen del "
    "mismo simulador y las respuestas esperadas las escribió el proyecto. "
    "El manifiesto es solo para el tablero base (semilla 0); las semillas "
    "7, 19 y 42 no se evalúan con él."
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


def huella_esperados(manifiesto: dict) -> str:
    """sha256 canónico de esperados, fundamentos y motivos de no cubiertos."""
    casos = manifiesto.get("casos") if isinstance(manifiesto, dict) else []
    if not isinstance(casos, list):
        casos = []
    piezas = []
    for caso in casos:
        if not isinstance(caso, dict):
            continue
        piezas.append({
            "id": caso.get("id"),
            "resultado_id": caso.get("resultado_id"),
            "esperado": caso.get("esperado"),
            "fundamento": caso.get("fundamento"),
        })
    piezas.sort(key=lambda x: str(x.get("id") or ""))
    no_cubiertos = _normalizar_no_cubiertos(manifiesto)
    no_cubiertos.sort(key=lambda x: x["tema"])
    contenido = {"casos": piezas, "no_cubiertos": no_cubiertos}
    texto = json.dumps(contenido, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _leer_json(ruta: str | Path) -> dict:
    try:
        with open(ruta, encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except json.JSONDecodeError as error:
        raise ValueError(f"{ruta}: JSON mal formado ({error.msg}, línea {error.lineno}).") from None
    except OSError as error:
        raise ValueError(f"{ruta}: no se pudo leer ({error.strerror or error}).") from None
    if not isinstance(datos, dict):
        raise ValueError(f"{ruta}: el archivo debe contener un objeto JSON.")
    return datos


def _hallazgos_actuales(caso: dict) -> tuple[list[dict], list[str]]:
    """Normaliza los hallazgos observados de un caso de resultado.

    Acepta ``hallazgos`` (lista de objetos), ``avisos`` (formato del simulador)
    o ``hallados`` (lista de códigos sueltos). No descarta duplicados ni
    entradas sin ``codigo``: devuelve también la lista de entradas inválidas
    para que el calificador las reporte como error en lugar de ignorarlas.
    """
    invalidos: list[str] = []
    if isinstance(caso.get("hallazgos"), list):
        salida = []
        for indice, h in enumerate(caso["hallazgos"]):
            if isinstance(h, dict) and str(h.get("codigo") or "").strip():
                salida.append({
                    "codigo": str(h["codigo"]),
                    "gravedad": h.get("gravedad"),
                    "causante": h.get("causante") or h.get("actor"),
                })
            else:
                invalidos.append(f"hallazgos[{indice}] sin codigo")
        return salida, invalidos
    if isinstance(caso.get("avisos"), list):
        salida = []
        for indice, a in enumerate(caso["avisos"]):
            if isinstance(a, dict) and str(a.get("codigo") or "").strip():
                salida.append({
                    "codigo": str(a["codigo"]),
                    "gravedad": a.get("gravedad"),
                    "causante": a.get("actor") or a.get("causante"),
                })
            else:
                invalidos.append(f"avisos[{indice}] sin codigo")
        return salida, invalidos
    if isinstance(caso.get("hallados"), list):
        salida = []
        for indice, c in enumerate(caso["hallados"]):
            if isinstance(c, (str, int)) and str(c).strip():
                salida.append({"codigo": str(c), "gravedad": None, "causante": None})
            else:
                invalidos.append(f"hallados[{indice}] sin codigo")
        return salida, invalidos
    return [], invalidos


def _buscar_resultado(resultados: dict, caso_manifiesto: dict) -> dict | None:
    clave = caso_manifiesto.get("resultado_id") or caso_manifiesto.get("id")
    for caso in resultados.get("casos", []):
        if isinstance(caso, dict) and caso.get("id") == clave:
            return caso
    return None


def _validar_entrada(manifiesto: dict, resultados: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    """Valida manifiesto y resultados. Devuelve errores, avisos, extra y excluidos."""
    errores: list[str] = []
    avisos: list[str] = []
    resultados_extra: list[str] = []
    excluidos: list[dict] = []

    if not isinstance(manifiesto, dict):
        return ["manifiesto: debe ser un objeto JSON"], avisos, resultados_extra, excluidos
    if not isinstance(resultados, dict):
        errores.append("resultados: debe ser un objeto JSON")
        return errores, avisos, resultados_extra, excluidos

    semilla = resultados.get("semilla")
    if semilla not in (None, 0, "0"):
        avisos.append(
            f"resultados de semilla {semilla}: este manifiesto solo cubre el tablero base (semilla 0)"
        )

    casos = manifiesto.get("casos")
    if not isinstance(casos, list) or not casos:
        errores.append("manifiesto sin casos: se requiere al menos un caso evaluable")
        casos = []

    ids: set[str] = set()
    resultado_ids: set[str] = set()
    mapa_casos: dict[str, str] = {}
    for indice, caso in enumerate(casos):
        if not isinstance(caso, dict):
            errores.append(f"caso #{indice + 1}: debe ser un objeto JSON")
            continue
        cid = str(caso.get("id") or "").strip()
        rid = str(caso.get("resultado_id") or "").strip()
        if not cid:
            errores.append(f"caso #{indice + 1}: falta id")
        elif cid in ids:
            errores.append(f"id de caso duplicado en manifiesto: {cid}")
        else:
            ids.add(cid)
        if not rid:
            errores.append(f"caso {cid or '#' + str(indice + 1)}: falta resultado_id")
        elif rid in resultado_ids:
            errores.append(f"resultado_id duplicado en manifiesto: {rid}")
        else:
            resultado_ids.add(rid)
        if cid and rid:
            mapa_casos[cid] = rid
        cobertura = caso.get("cobertura")
        if cobertura == "no_cubierto":
            errores.append(
                f"caso {cid or '#' + str(indice + 1)}: cobertura no_cubierto solo se permite en no_cubiertos, no en casos"
            )
        elif cobertura in ("excluido", "excluida"):
            motivo = str(caso.get("motivo_exclusion") or "").strip()
            if not motivo:
                errores.append(f"caso {cid or '#' + str(indice + 1)}: excluido sin motivo_exclusion")
            else:
                excluidos.append({"id": cid, "resultado_id": rid, "motivo": motivo})
            if cid not in EXCLUSIONES_APROBADAS:
                errores.append(
                    f"caso {cid or '#' + str(indice + 1)}: excluido no permitido en el tablero base "
                    "(no hay exclusiones aprobadas)"
                )
        elif cobertura not in (None, "evaluado"):
            errores.append(f"caso {cid or '#' + str(indice + 1)}: cobertura desconocida {cobertura!r}")
        esperado = caso.get("esperado")
        if not isinstance(esperado, dict):
            errores.append(f"caso {cid or '#' + str(indice + 1)}: falta esperado")
            continue
        if esperado.get("estado") not in ("LISTO", "EXCEPCION"):
            errores.append(f"caso {cid or '#' + str(indice + 1)}: estado esperado inválido")
        hallazgos = esperado.get("hallazgos", [])
        if not isinstance(hallazgos, list):
            errores.append(f"caso {cid or '#' + str(indice + 1)}: esperado.hallazgos debe ser lista")
            continue
        vistos: set[str] = set()
        for h in hallazgos:
            if not isinstance(h, dict) or not h.get("codigo"):
                errores.append(f"caso {cid or '#' + str(indice + 1)}: hallazgo esperado sin codigo")
                continue
            codigo = str(h["codigo"])
            if codigo in vistos:
                errores.append(f"hallazgo esperado duplicado en {cid or '#' + str(indice + 1)}: {codigo}")
            vistos.add(codigo)
            if str(h.get("gravedad") or "") not in GRAVEDADES_VALIDAS:
                errores.append(
                    f"caso {cid or '#' + str(indice + 1)}: hallazgo esperado {codigo} sin gravedad valida"
                )
            if not str(h.get("causante") or "").strip():
                errores.append(
                    f"caso {cid or '#' + str(indice + 1)}: hallazgo esperado {codigo} sin causante"
                )

    # El tablero base es fijo: los 47 casos con su resultado_id, sin faltantes,
    # cambios de emparejamiento ni casos extra.
    for cid_base, rid_base in CASOS_BASE.items():
        if cid_base not in ids:
            errores.append(f"falta el caso base {cid_base} ({rid_base}) en el manifiesto")
        elif mapa_casos.get(cid_base) != rid_base:
            errores.append(
                f"caso base {cid_base}: resultado_id {mapa_casos.get(cid_base)!r}, se esperaba {rid_base!r}"
            )
    extras_manifiesto = sorted(ids - set(CASOS_BASE))
    if extras_manifiesto:
        errores.append("casos fuera del tablero base: " + ", ".join(extras_manifiesto))
    if len(casos) != len(CASOS_BASE):
        errores.append(f"el manifiesto debe tener exactamente {len(CASOS_BASE)} casos; tiene {len(casos)}")

    huella = huella_esperados(manifiesto)
    if huella != HUELLA_ESPERADOS:
        errores.append(
            "huella de esperados, fundamentos y no cubiertos distinta de la aprobada "
            f"({huella} != {HUELLA_ESPERADOS}): cualquier cambio de esperados o texto fiscal requiere revision explicita"
        )

    no_cub = manifiesto.get("no_cubiertos")
    if not isinstance(no_cub, list) or len(no_cub) != len(TEMAS_NO_CUBIERTOS):
        errores.append(
            f"no_cubiertos: el manifiesto debe declarar exactamente {len(TEMAS_NO_CUBIERTOS)} huecos con tema y motivo"
        )
        if not isinstance(no_cub, list):
            no_cub = []
    temas: set[str] = set()
    for indice, item in enumerate(no_cub):
        if not isinstance(item, dict) or not str(item.get("tema") or "").strip():
            errores.append(f"no_cubiertos #{indice + 1}: falta tema")
            continue
        if not str(item.get("motivo") or "").strip():
            errores.append(f"no_cubiertos {item.get('tema')}: falta motivo")
        tema = str(item.get("tema")).strip()
        if tema in temas:
            errores.append(f"no_cubiertos: tema duplicado {tema}")
        temas.add(tema)
    faltan_temas = sorted(set(TEMAS_NO_CUBIERTOS) - temas)
    sobran_temas = sorted(temas - set(TEMAS_NO_CUBIERTOS))
    if faltan_temas:
        errores.append("no_cubiertos: faltan temas aprobados: " + ", ".join(faltan_temas))
    if sobran_temas:
        errores.append("no_cubiertos: temas no aprobados: " + ", ".join(sobran_temas))

    res_casos = resultados.get("casos")
    if not isinstance(res_casos, list):
        errores.append("resultados sin lista casos")
        res_casos = []
    vistos_res: set[str] = set()
    for indice, res in enumerate(res_casos):
        if not isinstance(res, dict) or not str(res.get("id") or "").strip():
            errores.append(f"resultado #{indice + 1}: falta id")
            continue
        rid = str(res["id"]).strip()
        if rid in vistos_res:
            errores.append(f"resultado duplicado en resultados: {rid}")
        vistos_res.add(rid)
        if rid not in resultado_ids:
            resultados_extra.append(rid)
    if resultados_extra:
        errores.append("resultados sin caso en el manifiesto: " + ", ".join(sorted(resultados_extra)))

    return errores, avisos, resultados_extra, excluidos


def evaluar(manifiesto: dict, resultados: dict) -> dict:
    """Compara el manifiesto contra los resultados y devuelve el reporte.

    Falla cerrado: manifiesto vacío, duplicados, cobertura no_cubierto en un
    caso, resultados duplicados o extra y huecos no declarados son errores que
    dejan ``cumple_criterio_interno`` en falso y hacen que ``main`` salga con
    código distinto de cero.
    """
    if not isinstance(manifiesto, dict):
        manifiesto = {}
    if not isinstance(resultados, dict):
        resultados = {}
    errores, avisos, resultados_extra, excluidos = _validar_entrada(manifiesto, resultados)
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
    duplicados_observados = 0
    hallazgos_sin_codigo = 0
    controles_limpios = 0
    controles_con_bloqueo_inventado = 0
    excepciones_esperadas = 0
    fn_bloqueos_fiscales_vigencia: list[dict] = []
    fn_bloqueos: list[dict] = []
    faltantes_resultado: list[str] = []
    no_cubiertos = _normalizar_no_cubiertos(manifiesto)

    def acumular(regla: dict, clave: str, n: int = 1) -> None:
        regla[clave] = regla.get(clave, 0) + n

    casos = manifiesto.get("casos") if isinstance(manifiesto.get("casos"), list) else []
    for caso in casos:
        if not isinstance(caso, dict):
            continue
        if caso.get("cobertura") in ("excluido", "excluida"):
            continue
        if caso.get("cobertura") == "no_cubierto":
            continue
        cid = str(caso.get("id") or "?")
        esperado = caso.get("esperado") if isinstance(caso.get("esperado"), dict) else {}
        estado_esperado = esperado.get("estado")
        esperados = esperado.get("hallazgos", []) or []
        if not isinstance(esperados, list):
            esperados = []
        evidencia_esperada = esperado.get("evidencia", {}) or {}
        if estado_esperado == "EXCEPCION":
            excepciones_esperadas += 1
        es_control_limpio = estado_esperado == "LISTO" and not esperados
        if es_control_limpio:
            controles_limpios += 1

        resultado = _buscar_resultado(resultados, caso)
        caso_errores: list[str] = []
        if resultado is None:
            faltantes_resultado.append(cid)
            actuales: list[dict] = []
            estado_actual = None
            evidencia_actual: dict = {}
            invalidos: list[str] = []
        else:
            actuales, invalidos = _hallazgos_actuales(resultado)
            estado_actual = resultado.get("estado")
            evidencia_actual = resultado.get("evidencia", {}) or {}
            if not isinstance(evidencia_actual, dict):
                evidencia_actual = {}
                caso_errores.append(f"{cid}: evidencia del resultado no es objeto")
        for invalido in invalidos:
            hallazgos_sin_codigo += 1
            mensaje = f"{cid}: hallazgo observado sin codigo ({invalido})"
            caso_errores.append(mensaje)
            errores.append(mensaje)

        # Duplicados esperados u observados: no se colapsan en silencio.
        cuentas_esperadas: dict[str, int] = {}
        for h in esperados:
            if isinstance(h, dict) and h.get("codigo"):
                codigo = str(h["codigo"])
                cuentas_esperadas[codigo] = cuentas_esperadas.get(codigo, 0) + 1
        duplicados_esperados = sorted(c for c, n in cuentas_esperadas.items() if n > 1)

        cuentas_observadas: dict[str, int] = {}
        for h in actuales:
            codigo = str(h["codigo"])
            cuentas_observadas[codigo] = cuentas_observadas.get(codigo, 0) + 1
        duplicados_caso = sorted(c for c, n in cuentas_observadas.items() if n > 1)
        if duplicados_caso:
            duplicados_observados += len(duplicados_caso)
            mensaje = f"{cid}: hallazgo observado duplicado: {', '.join(duplicados_caso)}"
            caso_errores.append(mensaje)
            errores.append(mensaje)
        if duplicados_esperados:
            caso_errores.append(f"{cid}: hallazgo esperado duplicado: {', '.join(duplicados_esperados)}")

        esperados_por_codigo = {
            str(h["codigo"]): h
            for h in esperados
            if isinstance(h, dict) and h.get("codigo")
        }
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
            esp_g = esp.get("gravedad")
            actual_g = act.get("gravedad")
            if not actual_g:
                discrepancias.append(f"{codigo}: gravedad ausente, se esperaba {esp_g}")
            elif esp_g != actual_g:
                discrepancias.append(f"{codigo}: gravedad {actual_g}, se esperaba {esp_g}")
            esp_c = esp.get("causante")
            actual_c = act.get("causante")
            if not actual_c:
                discrepancias.append(f"{codigo}: causante ausente, se esperaba {esp_c}")
            elif esp_c != actual_c:
                discrepancias.append(f"{codigo}: causante {actual_c}, se esperaba {esp_c}")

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
            "resultado_id": caso.get("resultado_id"),
            "estado_esperado": estado_esperado,
            "estado": estado_actual,
            "estado_ok": estado_ok,
            "acertados": acertados,
            "faltantes": faltantes,
            "sobrantes": sobrantes,
            "duplicados_observados": duplicados_caso,
            "duplicados_esperados": duplicados_esperados,
            "evidencia_fallas": evidencia_fallas,
            "discrepancias": discrepancias,
            "errores": caso_errores,
            "ok": estado_ok and not faltantes and not sobrantes
                  and not evidencia_fallas and not discrepancias
                  and not duplicados_caso and not duplicados_esperados
                  and not invalidos,
        })

    casos_evaluados = len(casos_reporte)
    tasa_fp_sobre_esperados = (
        round(totales["fp"] / totales["esperados"], 4) if totales["esperados"] else 0.0
    )
    tasa_fp_sobre_casos = round(casos_con_fp / casos_evaluados, 4) if casos_evaluados else 0.0
    tasa_fp_sobre_excepciones = (
        round(casos_con_fp / excepciones_esperadas, 4) if excepciones_esperadas else 0.0
    )
    casos_ok = sum(1 for c in casos_reporte if c["ok"])
    # Criterio interno estricto: cualquier FP (aunque sea ALERTA), FN, evidencia
    # desviada, metadato distinto o error de entrada lo deja en falso.
    cumple_criterio = (
        not errores
        and casos_evaluados > 0
        and casos_ok == casos_evaluados
        and not faltantes_resultado
        and len(fn_bloqueos_fiscales_vigencia) == 0
        and len(fn_bloqueos) == 0
        and controles_con_bloqueo_inventado == 0
        and tasa_fp_sobre_esperados == 0.0
        and estados_incorrectos == 0
        and evidencias_fallidas == 0
        and discrepancias_metadatos == 0
        and duplicados_observados == 0
        and hallazgos_sin_codigo == 0
    )

    return {
        "advertencia": ADVERTENCIA,
        "manifiesto": {
            "version": manifiesto.get("version"),
            "estado": manifiesto.get("estado"),
            "base": manifiesto.get("base"),
            "semilla_base": manifiesto.get("semilla_base", 0),
            "huella_esperados": huella_esperados(manifiesto),
            "huella_esperados_aprobada": HUELLA_ESPERADOS,
        },
        "semilla_resultados": resultados.get("semilla"),
        "resumen": {
            "casos_evaluados": casos_evaluados,
            "casos_ok": casos_ok,
            "casos_con_falsos_negativos": casos_con_fn,
            "casos_con_falsos_positivos": casos_con_fp,
            "estados_incorrectos": estados_incorrectos,
            "evidencias_fallidas": evidencias_fallidas,
            "discrepancias_metadatos": discrepancias_metadatos,
            "duplicados_observados": duplicados_observados,
            "hallazgos_sin_codigo": hallazgos_sin_codigo,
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
            "no_evaluados": len(excluidos),
            "errores": len(errores),
        },
        "errores": errores,
        "avisos": avisos,
        "resultados_extra": resultados_extra,
        "no_evaluados": excluidos,
        "por_regla": dict(sorted(por_regla.items())),
        "por_puerta": por_puerta,
        "casos": casos_reporte,
        "no_cubiertos": no_cubiertos,
    }


def formatear_reporte(reporte: dict) -> str:
    r = reporte["resumen"]
    lineas = [
        "CALIFICADOR DE REFERENCIA FISCAL (borrador interno, sin validar por fiscalista)",
        "AVISO: 47/47 (43 base + 4 IVA) con 0 FP y 0 FN es base de regresión, no mide exactitud fiscal:",
        "los casos salen del mismo simulador y las respuestas esperadas las escribió el proyecto.",
        "Este manifiesto es solo para el tablero base (semilla 0); no cubre las semillas 7, 19 ni 42.",
        f"Manifiesto: {reporte['manifiesto'].get('version')} · {reporte['manifiesto'].get('estado')}",
        f"Huella de esperados (sha256): {reporte['manifiesto'].get('huella_esperados')} · "
        f"aprobada: {reporte['manifiesto'].get('huella_esperados_aprobada')}",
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
        f"¿Cumple el criterio interno estricto?: {'SÍ' if r['cumple_criterio_interno'] else 'NO'}",
        f"Errores de entrada o de resultados: {len(reporte.get('errores', []))} · avisos: {len(reporte.get('avisos', []))}",
        f"No evaluados (excluidos con motivo): {len(reporte.get('no_evaluados', []))}",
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
    if reporte.get("no_evaluados"):
        lineas.append("")
        lineas.append("No evaluados (excluidos con motivo):")
        for item in reporte["no_evaluados"]:
            lineas.append(f"  {item.get('id')} ({item.get('resultado_id')}): {item.get('motivo')}")
    if reporte.get("avisos"):
        lineas.append("")
        lineas.append("Avisos:")
        for aviso in reporte["avisos"]:
            lineas.append(f"  {aviso}")
    if reporte.get("errores"):
        lineas.append("")
        lineas.append("Errores (el reporte no es válido):")
        for error in reporte["errores"]:
            lineas.append(f"  {error}")
    if reporte.get("resultados_extra"):
        lineas.append("")
        lineas.append("Resultados sin caso en el manifiesto: " + ", ".join(reporte["resultados_extra"]))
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
        for dup in c.get("duplicados_observados", []):
            lineas.append(f"         hallazgo observado duplicado: {dup}")
        for dup in c.get("duplicados_esperados", []):
            lineas.append(f"         hallazgo esperado duplicado: {dup}")
        for error in c.get("errores", []):
            if "duplicado" not in error:
                lineas.append(f"         error: {error}")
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

    try:
        manifiesto = _leer_json(args.manifiesto)
        resultados = _leer_json(args.resultados)
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    try:
        reporte = evaluar(manifiesto, resultados)
        texto = formatear_reporte(reporte)
    except Exception as error:  # Entrada con estructura inválida: error controlado, sin traza.
        print(f"ERROR: no se pudo evaluar la entrada: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(texto)
    if args.json_salida:
        try:
            Path(args.json_salida).write_text(
                json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as error:
            print(f"ERROR: no se pudo escribir {args.json_salida}: {error}", file=sys.stderr)
            return 1
        print(f"\nReporte escrito en {args.json_salida}")
    r = reporte["resumen"]
    ok = (
        not reporte.get("errores")
        and r["casos_evaluados"] > 0
        and r["casos_ok"] == r["casos_evaluados"]
        and not r["faltantes_sin_resultado"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
