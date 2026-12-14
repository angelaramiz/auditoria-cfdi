"""Demo del walking skeleton: seis facturas, seis puertas, un agente."""

from __future__ import annotations

import sys

from agente import AgenteAuditor
from datos_demo import construir_contexto
from gates import auditar
from herramientas import Herramientas
from motor_fiscal import m


def linea(char="=", ancho=74):
    return char * ancho


def correr_lote():
    ctx = construir_contexto()
    auditorias = {}

    print(linea())
    print("AUDITORÍA DEL LOTE")
    print(linea())

    for uuid, factura in ctx.facturas_por_uuid.items():
        a = auditar(factura, ctx)
        auditorias[uuid] = a
        marca = "OK " if a.estado == "LISTO" else "EXC"
        gates = " ".join(f"{g.codigo}:{g.estado[0]}" for g in a.gates)
        print(f"{marca} {uuid[:8]}  {m(a.total):>12}  {a.cuenta or '-':<32} {gates}")

    print()
    print(linea())
    print("DETALLE DE UNA EXCEPCIÓN")
    print(linea())

    f2 = ctx.facturas_por_uuid["22222222-2222-2222-2222-222222222222"]
    a2 = auditorias[f2.uuid]
    print(f"Proveedor: {f2.nombre_emisor} ({f2.rfc_emisor})")
    print(f"Total declarado: {m(f2.total)}")
    print(f"Estado: {a2.estado}")
    for gate in a2.gates:
        print(f"  {gate.codigo} {gate.nombre}: {gate.estado}")
        for hallazgo in gate.hallazgos:
            print(f"     {hallazgo.linea()}")
            print(f"     causante: {hallazgo.causante} | acción: {hallazgo.accion}")
    print()

    return ctx, auditorias


def correr_agente(ctx, auditorias):
    herramientas = Herramientas(ctx, auditorias)
    agente = AgenteAuditor(herramientas)

    preguntas = [
        "¿Qué facturas tienen problemas?",
        "¿Cuál es el saldo de la factura 33333333-3333-3333-3333-333333333333?",
        "Redacta el requerimiento para la factura 22222222-2222-2222-2222-222222222222",
        "Explícame qué significa FISCAL_TOTAL",
    ]

    print(linea())
    print("EL AGENTE")
    print(linea())

    for pregunta in preguntas:
        print(f"\nUsuario: {pregunta}")
        respuesta = agente.responder(pregunta)
        print(f"Agente: {respuesta}")

    print()
    print(linea())
    print("HERRAMIENTAS EXPUESTAS AL MODELO")
    print(linea())
    for t in herramientas.catalogo():
        print(f"- {t['name']}: {t['description']}")


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    ctx, auditorias = correr_lote()
    correr_agente(ctx, auditorias)
