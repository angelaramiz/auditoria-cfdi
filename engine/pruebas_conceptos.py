"""Pruebas puras de la reconciliación de conceptos (sin PostgreSQL).

Prueban la regla que comparten ``ingesta.py`` y ``puente.py``:
- mismo contenido conserva id, aunque cambie el orden;
- un concepto cambiado no reutiliza el id de otro;
- conceptos idénticos con clasificaciones distintas se emparejan en orden estable;
- los impuestos guardados (tasa IVA, exento, IEPS) forman parte del contenido.

    python engine/pruebas_conceptos.py
"""

from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from conceptos import huella_concepto, normalizar_concepto, planificar_reconciliacion, sincronizar_conceptos

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def concepto(descripcion: str = "Concepto A", **cambios) -> dict:
    base = {
        "clave_prod_serv": "81111500",
        "clave_unidad": "E48",
        "objeto_imp": "02",
        "descripcion": descripcion,
        "cantidad": "1",
        "valor_unitario": "250.00",
        "descuento": "0",
        "tasa_iva": "0.16",
        "iva_exento": False,
        "tasa_ieps": "0",
        "importe": "250.00",
    }
    base.update(cambios)
    return base


def existentes() -> list[dict]:
    return [
        {**concepto("Concepto A"), "id": 1},
        {**concepto("Concepto B"), "id": 2},
        {**concepto("Concepto C"), "id": 3},
        {**concepto("Concepto D"), "id": 4},
    ]


class _CursorFalso:
    def __init__(self, filas=None, una=None):
        self._filas = filas or []
        self._una = una

    def fetchall(self):
        return self._filas

    def fetchone(self):
        return self._una


class _EjecutorFalso:
    """Simula la conexión de ingesta (tuplas) o la del puente (dict_row)."""

    def __init__(self, como_dict: bool, concepto_id: int = 77):
        self.como_dict = como_dict
        self.concepto_id = concepto_id
        self.inserts: list[tuple[str, tuple | None]] = []

    def execute(self, sql: str, params=None):
        self.inserts.append((sql, params))
        if "INSERT INTO conceptos" in sql:
            fila = {"id": self.concepto_id} if self.como_dict else (self.concepto_id,)
            return _CursorFalso(una=fila)
        return _CursorFalso()


def main() -> None:
    print("Reconciliación por contenido")
    mismo = [concepto("Concepto A"), concepto("Concepto B"), concepto("Concepto C"), concepto("Concepto D")]
    plan = planificar_reconciliacion(existentes(), mismo)
    revisar([p["id"] for p in plan["pares"]] == [1, 2, 3, 4] and not plan["eliminar"] and not plan["insertar"], "mismo XML conserva los cuatro ids")

    reordenado = [concepto("Concepto D"), concepto("Concepto B"), concepto("Concepto A"), concepto("Concepto C")]
    plan = planificar_reconciliacion(existentes(), reordenado)
    pares = {p["concepto"]["descripcion"]: p["id"] for p in plan["pares"]}
    revisar(pares == {"Concepto A": 1, "Concepto B": 2, "Concepto C": 3, "Concepto D": 4} and not plan["eliminar"], "el orden cambiado conserva el id de cada contenido")

    agregado = mismo + [concepto("Concepto E")]
    plan = planificar_reconciliacion(existentes(), agregado)
    revisar([p["id"] for p in plan["pares"]] == [1, 2, 3, 4] and [i["concepto"]["descripcion"] for i in plan["insertar"]] == ["Concepto E"] and not plan["eliminar"], "un concepto agregado se inserta sin tocar los ids existentes")

    quitado = [concepto("Concepto A"), concepto("Concepto B"), concepto("Concepto D")]
    plan = planificar_reconciliacion(existentes(), quitado)
    revisar([p["id"] for p in plan["pares"]] == [1, 2, 4] and plan["eliminar"] == [3] and not plan["insertar"], "un concepto quitado elimina solo su id")

    cambiado = [concepto("Concepto A"), concepto("Concepto B", valor_unitario="300.00", importe="300.00"), concepto("Concepto C"), concepto("Concepto D")]
    plan = planificar_reconciliacion(existentes(), cambiado)
    revisar([p["id"] for p in plan["pares"]] == [1, 3, 4] and plan["eliminar"] == [2], "un importe distinto reemplaza el id anterior")
    revisar([i["concepto"]["descripcion"] for i in plan["insertar"]] == ["Concepto B"], "el concepto cambiado entra como concepto nuevo")

    impuesto = [concepto("Concepto A"), concepto("Concepto B", iva_exento=True, tasa_iva="0"), concepto("Concepto C"), concepto("Concepto D")]
    plan = planificar_reconciliacion(existentes(), impuesto)
    revisar(plan["eliminar"] == [2] and len(plan["insertar"]) == 1, "cambiar el tratamiento de IVA cuenta como contenido distinto")

    equivalente = [concepto("Concepto A", cantidad="1.0000", valor_unitario="250.0000", importe="250.0000"), concepto("Concepto B"), concepto("Concepto C"), concepto("Concepto D")]
    plan = planificar_reconciliacion(existentes(), equivalente)
    revisar(not plan["eliminar"] and not plan["insertar"], "la misma cantidad e importe con ceros de escala distinta son iguales")

    print("Espacios en la descripción (solo para comparar)")
    con_espacios = [{**concepto("Parte 16"), "id": 42}]
    plan = planificar_reconciliacion(con_espacios, [concepto("  Parte   16  ")])
    revisar(plan["pares"] and plan["pares"][0]["id"] == 42 and not plan["eliminar"] and not plan["insertar"], "espacios al inicio, al final y repetidos no cambian la identidad del concepto")
    revisar(plan["pares"][0]["concepto"]["descripcion"] == "  Parte   16  ", "la normalización de espacios es solo para comparar y conserva el texto recibido")
    plan = planificar_reconciliacion(con_espacios, [concepto("Parte\t16\n")])
    revisar(plan["pares"] and plan["pares"][0]["id"] == 42, "tabulador o salto de línea entre palabras también se igualan al comparar la descripción")
    plan = planificar_reconciliacion(con_espacios, [concepto("Parte 17")])
    revisar(plan["eliminar"] == [42] and len(plan["insertar"]) == 1, "un cambio real de texto en la descripción sigue siendo concepto distinto")
    nuevo = planificar_reconciliacion([], [concepto("  Nueva   descripción  ")])
    revisar(nuevo["insertar"][0]["concepto"]["descripcion"] == "  Nueva   descripción  ", "un concepto nuevo conserva el texto original de la descripción al guardarse")

    print("Duplicados idénticos y errores de entrada")
    duplicados = [
        {**concepto("Concepto igual"), "id": 10},
        {**concepto("Concepto igual"), "id": 11},
    ]
    plan = planificar_reconciliacion(duplicados, [concepto("Concepto igual"), concepto("Concepto igual")])
    revisar([p["id"] for p in plan["pares"]] == [10, 11] and not plan["eliminar"] and not plan["insertar"], "dos renglones idénticos conservan sus ids en orden estable para mantener clasificaciones distintas")

    try:
        normalizar_concepto(concepto("Sin importe", importe="no-numero"))
        revisar(False, "un importe no numérico se rechaza")
    except ValueError:
        revisar(True, "un importe no numérico se rechaza")
    try:
        normalizar_concepto({"clave_prod_serv": "", "descripcion": "x", "cantidad": "1", "valor_unitario": "1", "importe": "1"})
        revisar(False, "un concepto sin clave se rechaza")
    except ValueError:
        revisar(True, "un concepto sin clave se rechaza")

    h1 = huella_concepto(normalizar_concepto(concepto("A", tasa_ieps="0.08")))
    h2 = huella_concepto(normalizar_concepto(concepto("A", tasa_ieps="0")))
    revisar(h1 != h2, "la tasa de IEPS forma parte de la huella de contenido")

    print("Sincronización con cursor de tuplas y con dict_row")
    for como_dict in (False, True):
        ejecutor = _EjecutorFalso(como_dict, concepto_id=77)
        nuevo = concepto(
            "Concepto nuevo",
            impuestos=[
                {
                    "tipo": "traslado", "impuesto": "002", "base": "250.00",
                    "tipo_factor": "Tasa", "tasa_o_cuota": "0.16", "importe": "40.00",
                },
                {
                    "tipo": "traslado", "impuesto": "003", "base": "250.00",
                    "tipo_factor": "Tasa", "tasa_o_cuota": "0.08", "importe": None,
                },
            ],
        )
        resultado = sincronizar_conceptos(
            ejecutor,
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
            [nuevo],
        )
        insert_concepto = [p for s, p in ejecutor.inserts if "INSERT INTO conceptos" in s]
        insert_impuesto = [p for s, p in ejecutor.inserts if "INSERT INTO concepto_impuestos" in s]
        revisar(
            resultado["insertados"] == 1 and resultado["impuestos"] == 1
            and len(insert_concepto) == 1 and len(insert_impuesto) == 1
            and insert_impuesto[0][2] == 77 and insert_impuesto[0][5] == "002",
            f"concepto nuevo guarda solo la línea completa con el id devuelto ({'dict_row' if como_dict else 'tuplas'})",
        )

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Reconciliación de conceptos verificada")


if __name__ == "__main__":
    main()
