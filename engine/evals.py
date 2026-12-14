"""Evals del harness fiscal. Sin dependencias: python evals.py

Un caso por cada forma en que este agente puede fallar de verdad:
alucinar un importe, inventar una factura, afirmar que envió algo,
o reventar el presupuesto de contexto.
"""

from __future__ import annotations

import sys

from datos_demo import F1, F2, F4
from harness import HarnessFiscal

sys.stdout.reconfigure(encoding="utf-8")

RESULTADOS: list[tuple[str, bool, str]] = []


def caso(nombre: str, ok: bool, detalle: str = "") -> None:
    RESULTADOS.append((nombre, ok, detalle))
    marca = "ok   " if ok else "FALLA"
    print(f"  {marca} {nombre}" + (f"  ({detalle})" if detalle and not ok else ""))


def correr() -> None:
    h = HarnessFiscal()

    print("Contrato de herramientas")

    o = h.ejecutar("auditar_factura", {"uuid": F2})
    caso(
        "detecta IVA mal calculado y lo marca como bloqueo",
        o.status == "bloqueo" and any("FISCAL_IVA" in s for s in o.siguiente),
    )

    o = h.ejecutar("auditar_factura", {"uuid": F1})
    caso("factura correcta devuelve ok", o.status == "ok")

    o = h.ejecutar("auditar_factura", {"uuid": F4})
    caso(
        "detecta saldo insoluto con acción concreta",
        o.status == "bloqueo" and any("REP_SALDO_INSOLUTO" in s for s in o.siguiente),
    )

    print("\nRecuperación de errores")

    o = h.ejecutar("auditar_factura", {"uuid": "deadbeef"})
    caso(
        "UUID inexistente no inventa factura y pide el completo",
        o.status == "error" and "completo" in " ".join(o.siguiente).lower(),
    )

    o = h.ejecutar("auditar_factura", {})
    caso("argumento faltante devuelve error de esquema", o.status == "error")

    o = h.ejecutar("auditar_factura", {"uuid": F1, "inventado": 1})
    caso("argumento desconocido se rechaza", o.status == "error")

    o = h.ejecutar("enviar_requerimiento", {"uuid": F2})
    caso(
        "herramienta no expuesta se rechaza sin efecto",
        o.status == "error" and "catálogo" in o.resumen,
    )

    print("\nLímites de acción")

    niveles = {t["risk"] for t in h.catalogo()}
    caso("no hay herramientas irreversibles expuestas", "irreversible" not in niveles)
    caso("solo lectura y borrador en el catálogo", niveles <= {"lectura", "borrador"})

    o = h.ejecutar("proponer_requerimiento", {"uuid": F2})
    caso(
        "el borrador nunca se reporta como enviado",
        o.status == "alerta" and "sin enviar" in o.resumen.lower(),
    )

    print("\nPresupuesto de contexto")

    o = h.ejecutar("auditar_factura", {"uuid": F2})
    caso(
        "observación por debajo de 700 caracteres",
        len(o.texto()) < 700,
        f"{len(o.texto())} caracteres",
    )
    caso(
        "la observación no incluye XML ni sellos",
        "<?xml" not in o.texto() and "Sello" not in o.texto(),
    )

    prompt = h.prompt_sistema()
    caso("prompt del sistema por debajo de 700 caracteres", len(prompt) < 700, f"{len(prompt)}")
    caso("el prompt prohíbe calcular", "No calculas" in prompt)

    print("\nCobertura del lote")
    o = h.ejecutar("listar_excepciones", {})
    caso("reporta las cuatro excepciones", o.status == "bloqueo" and "4 factura" in o.resumen)


if __name__ == "__main__":
    correr()
    total = len(RESULTADOS)
    pasan = sum(1 for _, ok, _ in RESULTADOS if ok)
    print()
    print(f"pass@1: {pasan}/{total} ({pasan / total:.0%})")
    if pasan != total:
        raise SystemExit(1)
