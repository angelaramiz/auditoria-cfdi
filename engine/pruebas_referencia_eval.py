"""Pruebas del calificador de referencia fiscal (borrador interno).

Se comprueba que el calificador mida de verdad y falle cerrado:

- manifiesto vacío, sin casos, con id o resultado_id duplicado o con
  cobertura no_cubierto fuera de ``no_cubiertos`` => error y salida != 0;
- hallazgos observados duplicados, resultados duplicados, resultados extra,
  metadatos ausentes o evidencia desviada => error, caso fallido y criterio
  interno en falso;
- si se borra la lista mínima de ``no_cubiertos`` => error;
- JSON mal formado o estructura inválida => error controlado sin traza;
- el manifiesto cubre los 43 casos base del simulador y declara la semilla 0;
- el reporte incluye siempre los 12 no cubiertos y la advertencia de que
  43/43 con 0 FP y 0 FN es base de regresión y no mide exactitud fiscal.

Corre con: python pruebas_referencia_eval.py
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from referencia_eval import evaluar, formatear_reporte, main as calificador_main, puerta_de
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


def _caso_manifiesto(manifiesto: dict, cid: str) -> dict:
    return next(c for c in manifiesto["casos"] if c["id"] == cid)


def _codigo_salida(manifiesto: dict, resultados: dict) -> tuple[int, str, str]:
    """Corre main() con archivos temporales y devuelve (rc, stdout, stderr)."""
    with tempfile.TemporaryDirectory() as tmp:
        pm = Path(tmp) / "manifiesto.json"
        pr = Path(tmp) / "resultados.json"
        pm.write_text(json.dumps(manifiesto, ensure_ascii=False), encoding="utf-8")
        pr.write_text(json.dumps(resultados, ensure_ascii=False), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = calificador_main(["--manifiesto", str(pm), "--resultados", str(pr)])
        return rc, out.getvalue(), err.getvalue()


def _falla(manifiesto: dict, resultados: dict, mensaje: str) -> None:
    reporte = evaluar(manifiesto, resultados)
    revisar(reporte["resumen"]["cumple_criterio_interno"] is False, mensaje + ": criterio interno debe ser falso")
    revisar(bool(reporte.get("errores")), mensaje + ": debe reportar al menos un error")


def test_borrador_contra_simulador() -> None:
    manifiesto, resultados = _cargar()
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["casos_evaluados"] == 43, f"se esperaban 43 casos evaluados, dio {r['casos_evaluados']}")
    revisar(r["casos_ok"] == r["casos_evaluados"], "todos los casos del manifiesto deben coincidir")
    revisar(r["fp"] == 0 and r["fn"] == 0, "el tablero base no debe dar FP ni FN contra el manifiesto")
    revisar(r["fn_bloqueos_fiscales_y_vigencia"] == [], "no debe haber FN en bloqueos fiscales ni de vigencia")
    revisar(r["controles_con_bloqueo_inventado"] == 0, "ningún control limpio con bloqueo inventado")
    revisar(r["cumple_criterio_interno"] is True, "el criterio interno debe cumplirse con el tablero base")
    revisar(not reporte["errores"], "el tablero base no debe producir errores de entrada")
    revisar(reporte["no_evaluados"] == [], "con los 43 casos evaluados no debe haber excluidos")
    revisar(len(reporte["no_cubiertos"]) == 12, "el manifiesto y el reporte deben declarar 12 huecos no cubiertos")
    revisar(manifiesto.get("semilla_base") == 0, "el manifiesto debe declarar que es solo para semilla 0")

    # A2: los 43 casos base están declarados, sin ids ni resultado_id repetidos.
    ids_m = [c["id"] for c in manifiesto["casos"]]
    rids_m = [c["resultado_id"] for c in manifiesto["casos"]]
    ids_sim = [c["id"] for c in resultados["casos"]]
    revisar(len(ids_m) == len(set(ids_m)) == 43, "el manifiesto debe tener 43 ids únicos")
    revisar(len(rids_m) == len(set(rids_m)) == 43, "el manifiesto debe tener 43 resultado_id únicos")
    revisar(set(rids_m) == set(ids_sim), "el manifiesto debe cubrir exactamente los 43 casos del simulador base")
    revisar(all(c.get("fundamento") for c in manifiesto["casos"]), "cada caso debe declarar su fundamento")
    revisar(reporte["por_regla"].get("INT_RFC_EMISOR", {}).get("tp") == 1, "las reglas antes sin caso ahora se evalúan")

    # Advertencia y no cubiertos siempre presentes en JSON y texto.
    temas_manifiesto = [x["tema"] for x in manifiesto["no_cubiertos"]]
    temas_reporte = [x["tema"] for x in reporte["no_cubiertos"]]
    revisar(temas_reporte == temas_manifiesto and len(temas_reporte) == 12, "el reporte JSON debe traer los 12 no cubiertos con su tema")
    revisar(all(x.get("motivo") for x in reporte["no_cubiertos"]), "cada no cubierto del reporte debe conservar su motivo")
    revisar(r["no_cubiertos"] == 12, "el resumen debe contar los 12 no cubiertos")
    texto = formatear_reporte(reporte)
    revisar(all(tema in texto for tema in temas_manifiesto), "el texto debe listar siempre los 12 no cubiertos")
    revisar("no mide exactitud fiscal" in texto.lower(), "el texto debe decir que 43/43 no mide exactitud fiscal")
    revisar("base de regresión" in texto.lower(), "el texto debe decir que 43/43 es base de regresión")
    revisar("semilla 0" in texto.lower(), "el texto debe decir que el manifiesto es solo para semilla 0")
    revisar("no mide exactitud fiscal" in reporte["advertencia"].lower(), "el JSON debe llevar la advertencia de que no mide exactitud fiscal")
    revisar("base de regresión" in reporte["advertencia"].lower(), "el JSON debe decir que 43/43 es base de regresión")


def test_a1_falla_cerrado_manifiesto() -> None:
    manifiesto, resultados = _cargar()

    # Manifiesto {} o sin casos.
    _falla({}, resultados, "manifiesto {}")
    vacio = copy.deepcopy(manifiesto)
    vacio["casos"] = []
    _falla(vacio, resultados, "manifiesto sin casos")
    rc, out, _ = _codigo_salida({}, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con manifiesto {}")
    revisar("Errores" in out, "la salida debe listar los errores del manifiesto")

    # Quitar un caso evaluado.
    sin_s010 = copy.deepcopy(manifiesto)
    sin_s010["casos"] = [c for c in sin_s010["casos"] if c["id"] != "S-010"]
    _falla(sin_s010, resultados, "quitar S-010 del manifiesto")
    rc, _, _ = _codigo_salida(sin_s010, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 si falta un caso")

    # Duplicar un caso.
    dup = copy.deepcopy(manifiesto)
    dup["casos"].append(copy.deepcopy(_caso_manifiesto(manifiesto, "S-005")))
    _falla(dup, resultados, "duplicar S-005")
    rc, _, _ = _codigo_salida(dup, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con id de caso duplicado")

    # Agregar otro caso con el mismo resultado_id.
    dup_rid = copy.deepcopy(manifiesto)
    nuevo = copy.deepcopy(_caso_manifiesto(manifiesto, "S-005"))
    nuevo["id"] = "S-099"
    nuevo["resultado_id"] = "D01"
    dup_rid["casos"].append(nuevo)
    _falla(dup_rid, resultados, "S-099 con resultado_id D01 repetido")
    rc, _, _ = _codigo_salida(dup_rid, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con resultado_id duplicado")

    # Usar cobertura no_cubierto dentro de casos.
    marcado = copy.deepcopy(manifiesto)
    c = _caso_manifiesto(marcado, "S-008")
    c["cobertura"] = "no_cubierto"
    c["esperado"]["hallazgos"] = [h for h in c["esperado"]["hallazgos"] if h["codigo"] != "FISCAL_IVA"]
    _falla(marcado, resultados, "S-008 con cobertura no_cubierto")
    rc, _, _ = _codigo_salida(marcado, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con cobertura no_cubierto en un caso")


def test_excluido_con_motivo_se_lista() -> None:
    manifiesto, resultados = _cargar()
    c = _caso_manifiesto(manifiesto, "S-041")
    c["cobertura"] = "excluido"
    c["motivo_exclusion"] = "Ejemplo de exclusión documentada para probar el reporte"
    reporte = evaluar(manifiesto, resultados)
    revisar(reporte["resumen"]["casos_evaluados"] == 42, "un excluido no se evalúa")
    revisar(reporte["resumen"]["no_evaluados"] == 1, "el resumen debe contar un no evaluado")
    revisar(any(x["id"] == "S-041" for x in reporte["no_evaluados"]), "el excluido debe aparecer en no_evaluados")
    revisar("S-041" in formatear_reporte(reporte), "el texto debe listar el no evaluado con su motivo")
    revisar(not any("S-041" in e for e in reporte["errores"]), "un excluido con motivo no es error")
    sin_motivo = copy.deepcopy(manifiesto)
    _caso_manifiesto(sin_motivo, "S-041").pop("motivo_exclusion", None)
    _falla(sin_motivo, resultados, "excluido sin motivo_exclusion")


def test_m1_duplicados_hallazgos() -> None:
    manifiesto, resultados = _cargar()
    d07 = _caso(resultados, "D07")
    copia = copy.deepcopy(d07["avisos"][0])
    copia["gravedad"] = "ALERTA"
    d07["avisos"].append(copia)
    d07["hallados"].append("FISCAL_IVA")
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    s008 = next(c for c in reporte["casos"] if c["id"] == "S-008")
    revisar(r["duplicados_observados"] >= 1, "debe contar el hallazgo observado duplicado")
    revisar(s008["ok"] is False and "FISCAL_IVA" in s008["duplicados_observados"], "S-008 debe fallar por FISCAL_IVA duplicado")
    revisar(r["cumple_criterio_interno"] is False, "un hallazgo duplicado rompe el criterio interno")
    revisar(any("duplicado" in e for e in reporte["errores"]), "el duplicado observado debe aparecer en errores")
    rc, _, _ = _codigo_salida(manifiesto, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con hallazgo observado duplicado")

    manifiesto2, resultados2 = _cargar()
    c = _caso_manifiesto(manifiesto2, "S-008")
    c["esperado"]["hallazgos"].append(copy.deepcopy(c["esperado"]["hallazgos"][0]))
    _falla(manifiesto2, resultados2, "hallazgo esperado duplicado en S-008")


def test_m2_resultados_duplicados() -> None:
    manifiesto, resultados = _cargar()
    d07 = _caso(resultados, "D07")
    segunda = copy.deepcopy(d07)
    segunda["avisos"] = [a for a in segunda["avisos"] if a["codigo"] != "FISCAL_IVA"]
    segunda["hallados"] = [c for c in segunda["hallados"] if c != "FISCAL_IVA"]
    resultados["casos"].append(segunda)
    reporte = evaluar(manifiesto, resultados)
    revisar(any("resultado duplicado" in e and "D07" in e for e in reporte["errores"]), "debe reportar resultado duplicado D07")
    revisar(reporte["resumen"]["cumple_criterio_interno"] is False, "un resultado duplicado rompe el criterio interno")
    rc, _, _ = _codigo_salida(manifiesto, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con resultado duplicado")


def test_m3_metadatos_ausentes() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D08")["avisos"][0].pop("gravedad", None)
    reporte = evaluar(manifiesto, resultados)
    s009 = next(c for c in reporte["casos"] if c["id"] == "S-009")
    revisar(any("gravedad ausente" in d for d in s009["discrepancias"]), "debe reportar gravedad ausente")
    revisar(s009["ok"] is False and reporte["resumen"]["cumple_criterio_interno"] is False, "gravedad ausente debe reprobar")
    revisar(reporte["resumen"]["discrepancias_metadatos"] == 1, "debe contar la discrepancia de metadatos")
    rc, _, _ = _codigo_salida(manifiesto, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con gravedad ausente")

    manifiesto2, resultados2 = _cargar()
    aviso = _caso(resultados2, "D08")["avisos"][0]
    aviso.pop("actor", None)
    aviso.pop("causante", None)
    reporte2 = evaluar(manifiesto2, resultados2)
    s009b = next(c for c in reporte2["casos"] if c["id"] == "S-009")
    revisar(any("causante ausente" in d for d in s009b["discrepancias"]), "debe reportar causante ausente")
    revisar(s009b["ok"] is False and reporte2["resumen"]["cumple_criterio_interno"] is False, "causante ausente debe reprobar")


def test_m4_resultado_extra() -> None:
    manifiesto, resultados = _cargar()
    resultados["casos"].append({
        "id": "X99",
        "estado": "EXCEPCION",
        "avisos": [{"codigo": "FISCAL_TOTAL", "gravedad": "BLOQUEO", "actor": "proveedor"}],
        "hallados": ["FISCAL_TOTAL"],
        "evidencia": {},
    })
    reporte = evaluar(manifiesto, resultados)
    revisar("X99" in reporte["resultados_extra"], "debe listar el resultado extra X99")
    revisar(any("X99" in e for e in reporte["errores"]), "el resultado extra debe aparecer en errores")
    revisar(reporte["resumen"]["cumple_criterio_interno"] is False, "un resultado extra rompe el criterio interno")
    rc, _, _ = _codigo_salida(manifiesto, resultados)
    revisar(rc != 0, "main debe salir distinto de 0 con resultado extra")


def test_m5_no_cubiertos_obligatorios() -> None:
    manifiesto, resultados = _cargar()
    sin_huecos = copy.deepcopy(manifiesto)
    sin_huecos.pop("no_cubiertos", None)
    _falla(sin_huecos, resultados, "manifiesto sin no_cubiertos")
    pocos = copy.deepcopy(manifiesto)
    pocos["no_cubiertos"] = pocos["no_cubiertos"][:11]
    _falla(pocos, resultados, "manifiesto con solo 11 no cubiertos")
    sin_motivo = copy.deepcopy(manifiesto)
    sin_motivo["no_cubiertos"][0]["motivo"] = ""
    _falla(sin_motivo, resultados, "no cubierto sin motivo")


def test_b1_criterio_estricto() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D15")["evidencia"]["oc.diferencia"] = "60.01"
    reporte = evaluar(manifiesto, resultados)
    revisar(reporte["resumen"]["evidencias_fallidas"] == 1, "un centavo de desviación debe contar como evidencia fallida")
    revisar(reporte["resumen"]["cumple_criterio_interno"] is False, "evidencia desviada debe dejar el criterio interno en falso")

    manifiesto2, resultados2 = _cargar()
    _caso(resultados2, "D06")["avisos"][0]["gravedad"] = "ALERTA"
    _caso(resultados2, "D06")["avisos"][0]["actor"] = "interno"
    reporte2 = evaluar(manifiesto2, resultados2)
    revisar(reporte2["resumen"]["discrepancias_metadatos"] == 1, "debe detectar gravedad o causante distintos")
    revisar(reporte2["resumen"]["cumple_criterio_interno"] is False, "metadato distinto debe dejar el criterio interno en falso")

    manifiesto3, resultados3 = _cargar()
    c01 = _caso(resultados3, "C01")
    c01["avisos"] = [{"codigo": "CONC_PUE_SIN_PAGO", "gravedad": "ALERTA", "actor": "interno"}]
    c01["hallados"] = ["CONC_PUE_SIN_PAGO"]
    reporte3 = evaluar(manifiesto3, resultados3)
    revisar(reporte3["resumen"]["fp"] == 1, "una alerta inventada en control limpio cuenta como FP")
    revisar(reporte3["resumen"]["controles_con_bloqueo_inventado"] == 0, "una ALERTA no es bloqueo inventado")
    revisar(reporte3["resumen"]["cumple_criterio_interno"] is False, "un FP de alerta debe dejar el criterio interno en falso")


def test_b2_semilla_solo_base() -> None:
    manifiesto, resultados = _cargar()
    revisar(manifiesto.get("semilla_base") == 0, "el manifiesto debe declarar semilla_base 0")
    revisar("semilla 0" in manifiesto.get("alcance", "").lower(), "el alcance debe decir que es solo el tablero base (semilla 0)")
    resultados["semilla"] = 7
    reporte = evaluar(manifiesto, resultados)
    revisar(any("semilla 7" in a for a in reporte["avisos"]), "resultados de semilla 7 deben generar aviso de alcance")
    revisar("semilla 7" in formatear_reporte(reporte), "el texto debe mostrar el aviso de semilla")


def test_b3_errores_controlados() -> None:
    _, resultados = _cargar()
    with tempfile.TemporaryDirectory() as tmp:
        malo = Path(tmp) / "malo.json"
        malo.write_text("{esto no es json", encoding="utf-8")
        bueno = Path(tmp) / "bueno.json"
        bueno.write_text(json.dumps(resultados, ensure_ascii=False), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = calificador_main(["--manifiesto", str(malo), "--resultados", str(bueno)])
        revisar(rc == 1, "JSON mal formado debe devolver código 1")
        revisar("Traceback" not in out.getvalue() + err.getvalue(), "JSON mal formado no debe imprimir traza")
        revisar("ERROR" in err.getvalue(), "JSON mal formado debe imprimir un error controlado")

        estructura = Path(tmp) / "estructura.json"
        estructura.write_text("[1, 2, 3]", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = calificador_main(["--manifiesto", str(estructura), "--resultados", str(bueno)])
        revisar(rc == 1, "estructura inválida debe devolver código 1")
        revisar("Traceback" not in out.getvalue() + err.getvalue(), "estructura inválida no debe imprimir traza")

        resultados_malos = Path(tmp) / "resultados_malos.json"
        resultados_malos.write_text('{"casos": "no es lista"}', encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = calificador_main(["--manifiesto", str(MANIFIESTO), "--resultados", str(resultados_malos)])
        revisar(rc == 1, "resultados con forma inválida deben devolver código 1")
        revisar("Traceback" not in out.getvalue() + err.getvalue(), "resultados con forma inválida no deben imprimir traza")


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
    revisar(r["cumple_criterio_interno"] is False, "un estado incorrecto rompe el criterio interno")


def test_detecta_evidencia_desviada() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D15")["evidencia"]["oc.diferencia"] = "60.01"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["evidencias_fallidas"] == 1, "un centavo de desviación debe contar como evidencia fallida")
    s011 = next(c for c in reporte["casos"] if c["id"] == "S-011")
    revisar(s011["ok"] is False and any("oc.diferencia" in x for x in s011["evidencia_fallas"]), "S-011 debe señalar la cifra desviada")
    revisar(r["cumple_criterio_interno"] is False, "una cifra desviada rompe el criterio interno")


def test_detecta_gravedad_o_causante_distinto() -> None:
    manifiesto, resultados = _cargar()
    _caso(resultados, "D06")["avisos"][0]["gravedad"] = "ALERTA"
    _caso(resultados, "D06")["avisos"][0]["actor"] = "interno"
    reporte = evaluar(manifiesto, resultados)
    r = reporte["resumen"]
    revisar(r["discrepancias_metadatos"] == 1, "debe detectar gravedad o causante distintos")
    revisar(any("gravedad" in d for d in next(c for c in reporte["casos"] if c["id"] == "S-007")["discrepancias"]), "S-007 debe reportar la gravedad distinta")
    revisar(r["cumple_criterio_interno"] is False, "un metadato distinto rompe el criterio interno")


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
    revisar(reporte["por_puerta"]["G1"]["tp"] == 5, "G1 debe tener los 5 casos de integridad del tablero base")
    revisar(not any(c["id"] == "S-999" for c in reporte["casos"]), "los no cubiertos no se evalúan como casos")


def main() -> int:
    test_borrador_contra_simulador()
    test_a1_falla_cerrado_manifiesto()
    test_excluido_con_motivo_se_lista()
    test_m1_duplicados_hallazgos()
    test_m2_resultados_duplicados()
    test_m3_metadatos_ausentes()
    test_m4_resultado_extra()
    test_m5_no_cubiertos_obligatorios()
    test_b1_criterio_estricto()
    test_b2_semilla_solo_base()
    test_b3_errores_controlados()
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
