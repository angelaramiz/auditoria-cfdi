"""Expedientes por responsable para que agentes reales revisen al auditor.

Toma una corrida del simulador y separa los avisos por actor. Cada expediente
trae solo los hechos de las facturas que le tocaron al responsable y los avisos
que recibió. No incluye la respuesta esperada: el responsable debe comprobar
si el auditor tiene razón, no copiar el resultado.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from simulador_base import resumen_setup

NOMBRES_ARCHIVO: dict[str, str] = {
    "proveedor": "expediente_proveedor.md",
    "interno": "expediente_interno.md",
    "fiscalista": "expediente_fiscalista.md",
    "sistema": "expediente_sistema.md",
}

INSTRUCCIONES = """Datos simulados para probar el auditor de CFDI. No son facturas reales
ni personas reales; no contactes a nadie ni modifiques archivos.

Recibiste {avisos} avisos en {casos} casos. Revisa cada aviso contra los hechos
de su factura y la política (Setup). El auditor puede equivocarse: es lo que se
está probando.

Responde a PM con una línea por caso:

- PROCEDE: el auditor tiene razón; di en una frase con qué número o regla lo compruebas.
- NO PROCEDE: el auditor se equivocó; di qué dato o regla lo contradice.
- DUDA: falta un dato; di cuál.

Al final indica si algún aviso te llegó por error (no corresponde a tu rol) y
cuántos PROCEDE, NO PROCEDE y DUDA obtuviste.
"""


def _num(valor) -> str:
    if isinstance(valor, Decimal):
        return format(valor, "f")
    return str(valor)


def _hechos(caso) -> list[str]:
    factura = caso.factura
    contexto = caso.contexto
    lineas = [
        f"- Factura `{factura.uuid}`: emisor {factura.rfc_emisor} ({factura.nombre_emisor}); "
        f"receptor {factura.rfc_receptor}; fecha {factura.fecha}; tipo {factura.tipo}; "
        f"estatus SAT {factura.estatus_sat}; método {factura.metodo_pago}; "
        f"forma {factura.forma_pago}; moneda {factura.moneda} (TC {_num(factura.tipo_cambio)}); "
        f"procedencia {factura.procedencia}.",
        f"- Importes declarados: subtotal {_num(factura.sub_total)}; descuento {_num(factura.descuento)}; "
        f"IVA trasladado {_num(factura.iva_trasladado)}; IVA retenido {_num(factura.iva_retenido)}; "
        f"ISR retenido {_num(factura.isr_retenido)}; IEPS {_num(factura.ieps)}; "
        f"total {_num(factura.total)} {factura.moneda}.",
    ]

    if factura.conceptos:
        for c in factura.conceptos:
            lineas.append(
                f"- Concepto: clave {c.clave_prod_serv}; \"{c.descripcion}\"; "
                f"cantidad {_num(c.cantidad)} × valor unitario {_num(c.valor_unitario)}; "
                f"descuento {_num(c.descuento)}; importe {_num(c.importe)}; "
                f"tasa IVA {_num(c.tasa_iva)} (exento: {'sí' if c.iva_exento else 'no'}); "
                f"tasa IEPS {_num(c.tasa_ieps)}."
            )
    else:
        lineas.append("- Conceptos: ninguno.")

    cotizacion = contexto.cotizaciones.get(factura.uuid)
    if cotizacion is None:
        lineas.append("- Orden de compra: ninguna.")
    else:
        lineas.append(
            f"- Orden de compra {cotizacion.folio}: monto {_num(cotizacion.monto)} {cotizacion.moneda} "
            f"(TC {_num(cotizacion.tipo_cambio)}); aprobada: {'sí' if cotizacion.aprobada else 'no'}; "
            f"RFC proveedor {cotizacion.rfc_proveedor}."
        )

    pagos = [p for p in contexto.pagos if p.uuid_factura == factura.uuid]
    if not pagos:
        lineas.append("- Pagos registrados en tesorería: ninguno.")
    else:
        for pago in pagos:
            lineas.append(
                f"- Pago registrado: {pago.fecha} · ref {pago.referencia or '(sin referencia)'} · "
                f"monto {_num(pago.monto)} {pago.moneda} (TC {_num(pago.tipo_cambio)})."
            )

    reps = [rep for rep in contexto.complementos if any(d.uuid == factura.uuid for d in rep.doctos)]
    if not reps:
        lineas.append("- Complementos de pago (REP): ninguno.")
    else:
        for rep in reps:
            lineas.append(
                f"- REP `{rep.uuid}`: moneda {rep.moneda} (TC {_num(rep.tipo_cambio)}); "
                f"MontoTotalPagos {_num(rep.monto_total_pagos)}; forma {rep.forma_pago}; "
                f"fecha de pago {rep.fecha_pago}; RFC {rep.rfc_emisor} -> {rep.rfc_receptor}."
            )
            for docto in rep.doctos:
                if docto.uuid != factura.uuid:
                    continue
                lineas.append(
                    f"  - Docto relacionado: MonedaDR {docto.moneda_dr}; "
                    f"EquivalenciaDR {_num(docto.equivalencia_dr)}; parcialidad {docto.num_parcialidad}; "
                    f"ImpPagado {_num(docto.imp_pagado)}; ImpSaldoAnt {_num(docto.saldo_anterior)}; "
                    f"ImpSaldoInsoluto {_num(docto.saldo_insoluto)}."
                )

    setup = resumen_setup(caso.setup)
    tasas = ", ".join(f"{k}={v}" for k, v in setup["tipos_cambio"].items()) or "(ninguna)"
    tolerancias = ", ".join(
        f"{k}: {v['puntos_base']} puntos base + {v['centavos_fijos']} fijos"
        for k, v in setup["tolerancias"].items()
    ) or "(ninguna)"
    lineas.append(
        f"- Política (Setup): tipo de gasto '{caso.tipo_gasto}'; moneda base {setup['moneda_base']}; "
        f"fuente de tipos de cambio '{setup['fuente_tipos_cambio']}'; tasas: {tasas}; "
        f"tolerancias: {tolerancias}."
    )
    return lineas


def exportar_expedientes(resultados, directorio: str | Path) -> Path:
    """Escribe un expediente Markdown por responsable y devuelve la carpeta."""
    destino = Path(directorio)
    destino.mkdir(parents=True, exist_ok=True)

    # actor -> {caso_id: {"caso": Caso, "avisos": [Aviso, ...]}}
    por_actor: dict[str, dict[str, dict]] = {}
    for resultado in resultados:
        for aviso in resultado.avisos:
            entrada = por_actor.setdefault(aviso.actor, {}).setdefault(
                aviso.caso, {"caso": resultado.caso, "avisos": []}
            )
            entrada["avisos"].append(aviso)

    for actor, casos in por_actor.items():
        nombre_archivo = NOMBRES_ARCHIVO.get(actor, f"expediente_{actor}.md")
        total_avisos = sum(len(entrada["avisos"]) for entrada in casos.values())
        rol = next(iter(casos.values()))["avisos"][0].rol
        lineas = [
            f"# Expediente del responsable: {rol}",
            "",
            INSTRUCCIONES.format(avisos=total_avisos, casos=len(casos)).rstrip(),
            "",
        ]
        for caso_id, entrada in casos.items():
            caso = entrada["caso"]
            lineas += [f"## {caso.id} · {caso.titulo}", ""]
            lineas += _hechos(caso)
            lineas += ["", f"### Avisos recibidos por {rol}", ""]
            for aviso in entrada["avisos"]:
                lineas.append(
                    f"- [{aviso.gravedad}] `{aviso.codigo}` — {aviso.texto} "
                    f"Acción indicada: {aviso.accion or '(sin acción)'}"
                )
            lineas.append("")
        (destino / nombre_archivo).write_text("\n".join(lineas).rstrip() + "\n", encoding="utf-8", newline="\n")

    return destino
