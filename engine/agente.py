"""Agente: el bucle que convierte una pregunta en llamadas a herramientas.

Importante: aquí no se calcula nada. El planificador solo elige qué herramienta
usar. El `PlanificadorReglas` es un sustituto determinista de un LLM: cumple el
mismo contrato, así que se puede cambiar por un modelo real sin tocar el resto.
"""

from __future__ import annotations

import json
import re

from herramientas import Herramientas

PATRON_UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")


class PlanificadorReglas:
    """Sustituto de LLM. Recibe texto, devuelve llamadas a herramientas."""

    def planificar(self, pregunta: str) -> list[dict]:
        texto = pregunta.lower()
        uuid = PATRON_UUID.search(pregunta)
        llamadas: list[dict] = []

        if "explica" in texto or "qué significa" in texto or "que significa" in texto:
            codigo = re.findall(r"\b[A-Z]{3,}_[A-Z_]+\b", pregunta)
            if codigo:
                return [{"tool": "explicar_hallazgo", "args": {"codigo": codigo[0]}}]

        if uuid:
            ident = uuid.group(0)
            if "saldo" in texto or "pago" in texto:
                llamadas.append({"tool": "saldo_factura", "args": {"uuid": ident}})
            if "correo" in texto or "requerimiento" in texto or "reclama" in texto:
                llamadas.append({"tool": "proponer_requerimiento", "args": {"uuid": ident}})
            llamadas.append({"tool": "auditar_factura", "args": {"uuid": ident}})
            return llamadas

        return [{"tool": "listar_excepciones", "args": {}}]


class AgenteAuditor:
    def __init__(self, herramientas: Herramientas, planificador=None):
        self.herramientas = herramientas
        self.planificador = planificador or PlanificadorReglas()

    def responder(self, pregunta: str, mostrar_traza: bool = True) -> str:
        llamadas = self.planificador.planificar(pregunta)
        resultados = []

        for llamada in llamadas:
            try:
                salida = self.herramientas.ejecutar(llamada["tool"], llamada["args"])
            except Exception as error:  # noqa: BLE001
                salida = {"error": str(error)}
            resultados.append({"tool": llamada["tool"], "resultado": salida})
            if mostrar_traza:
                print(f"  -> {llamada['tool']}({llamada['args']})")

        return self._redactar(pregunta, resultados)

    def _redactar(self, pregunta: str, resultados: list[dict]) -> str:
        if not resultados:
            return "No supe qué hacer con esa pregunta."

        if len(resultados) == 1 and resultados[0]["tool"] == "listar_excepciones":
            pendientes = resultados[0]["resultado"]
            if not pendientes:
                return "No hay excepciones: todo el lote pasó las seis puertas."
            lineas = [f"Hay {len(pendientes)} factura(s) con excepción:"]
            for p in pendientes:
                motivos = ", ".join(p["motivos"][:3])
                lineas.append(f"- {p['proveedor']} por {p['total']}: {motivos}")
            return "\n".join(lineas)

        if len(resultados) == 1 and resultados[0]["tool"] == "explicar_hallazgo":
            r = resultados[0]["resultado"]
            return f"{r['codigo']}: {r['explicacion']}"

        salida = []
        for item in resultados:
            salida.append(f"[{item['tool']}]\n{json.dumps(item['resultado'], ensure_ascii=False, indent=2)}")
        return "\n\n".join(salida)
