"""Superficie de herramientas que la IA puede llamar.

Este archivo responde a la pregunta clave: la IA no toca datos crudos ni hace
cuentas, elige herramientas y explica el resultado. El catálogo de aquí es
también el contrato para un agente real (function calling).
"""

from __future__ import annotations

from decimal import Decimal

from dominio import Contexto, Factura, Hallazgo
from gates import Auditoria, auditar
from motor_fiscal import m

EXPLICACIONES = {
    "FISCAL_TOTAL": "El total no coincide con la suma de conceptos más impuestos. Casi siempre es un redondeo mal aplicado o un descuento que no se reflejó.",
    "FISCAL_IVA": "El IVA declarado no corresponde a la tasa aplicada sobre la base. Es el error más común y el más caro.",
    "FISCAL_TASA_INVALIDA": "Se usó una tasa que no existe en el catálogo del SAT. Puede ser un Timbre de otro régimen o un error de captura.",
    "FISCAL_TIPO_CAMBIO": "Factura en dólares u otra moneda con tipo de cambio en 1. El gasto quedaría registrado al valor equivocado.",
    "REP_SALDO_INSOLUTO": "El saldo después del pago está mal calculado. Suele indicar un pago previo que no se registró.",
    "REP_SOBREPAGO": "Se pagó más de lo que quedaba pendiente. Puede ser un pago duplicado de tesorería.",
    "REP_PADRE_PUE": "Se emitió complemento de pago para una factura PUE, que se paga de contado y no lo necesita.",
    "REP_FALTANTE": "Factura a crédito con pago registrado y sin complemento. Sin ese documento el gasto no se puede deducir.",
    "CONC_SIN_OC": "No existe cotización u orden de compra. Alguien compró sin autorización o falta subir el documento.",
    "CONC_DIFERENCIA_OC": "Lo facturado no coincide con lo cotizado. Hay que decidir si se autoriza la diferencia o se pide corrección.",
    "VIG_ESTATUS": "La factura está cancelada en el SAT. No se puede contabilizar ni deducir.",
    "CAT_SIN_REGLA": "Nadie ha definido a qué cuenta va este tipo de gasto. Requiere criterio humano la primera vez.",
}


class Herramientas:
    """Caja de herramientas determinista. La IA solo puede llamar esto."""

    def __init__(self, ctx: Contexto, auditorias: dict[str, Auditoria] | None = None):
        self.ctx = ctx
        self.auditorias = auditorias or {}

    # --- utilidades -------------------------------------------------
    def _factura(self, uuid: str) -> Factura:
        if uuid in self.ctx.facturas_por_uuid:
            return self.ctx.facturas_por_uuid[uuid]
        coincidencias = [f for u, f in self.ctx.facturas_por_uuid.items() if u.startswith(uuid)]
        if len(coincidencias) == 1:
            return coincidencias[0]
        raise ValueError(f"No encontré una factura con '{uuid}'.")

    def _auditoria(self, factura: Factura) -> Auditoria:
        if factura.uuid not in self.auditorias:
            self.auditorias[factura.uuid] = auditar(factura, self.ctx)
        return self.auditorias[factura.uuid]

    # --- herramientas -----------------------------------------------
    def consultar_factura(self, uuid: str) -> dict:
        f = self._factura(uuid)
        return {
            "uuid": f.uuid,
            "proveedor": f.nombre_emisor,
            "rfc": f.rfc_emisor,
            "fecha": f.fecha.isoformat(),
            "total": m(f.total),
            "moneda": f.moneda,
            "metodo_pago": f.metodo_pago,
            "estatus_sat": f.estatus_sat,
        }

    def auditar_factura(self, uuid: str) -> dict:
        f = self._factura(uuid)
        a = self._auditoria(f)
        return {
            "uuid": a.uuid,
            "estado": a.estado,
            "cuenta_sugerida": a.cuenta,
            "total": m(a.total),
            "gates": [
                {
                    "gate": g.codigo,
                    "nombre": g.nombre,
                    "estado": g.estado,
                    "hallazgos": [h.linea() for h in g.hallazgos],
                }
                for g in a.gates
            ],
        }

    def listar_excepciones(self) -> list[dict]:
        out = []
        for uuid, f in self.ctx.facturas_por_uuid.items():
            a = self._auditoria(f)
            if a.estado == "EXCEPCION":
                out.append(
                    {
                        "uuid": uuid,
                        "proveedor": f.nombre_emisor,
                        "total": m(f.total),
                        "motivos": [h.codigo for h in a.bloqueos],
                    }
                )
        return out

    def explicar_hallazgo(self, codigo: str) -> dict:
        return {
            "codigo": codigo,
            "explicacion": EXPLICACIONES.get(codigo, "Sin explicación registrada para este código."),
        }

    def saldo_factura(self, uuid: str) -> dict:
        f = self._factura(uuid)
        pagado = Decimal("0")
        saldo = None
        parcialidades = 0

        for rep in self.ctx.complementos:
            for docto in rep.doctos:
                if docto.uuid == f.uuid:
                    pagado += docto.imp_pagado
                    saldo = docto.saldo_insoluto
                    parcialidades = max(parcialidades, docto.num_parcialidad)

        if f.metodo_pago == "PUE":
            return {"uuid": f.uuid, "metodo": "PUE", "nota": "Pago de contado, no lleva complemento."}

        return {
            "uuid": f.uuid,
            "metodo": "PPD",
            "total": m(f.total),
            "pagado": m(pagado),
            "saldo_insoluto": m(saldo) if saldo is not None else m(f.total - pagado),
            "parcialidades": parcialidades,
            "con_rep": saldo is not None,
        }

    def proponer_requerimiento(self, uuid: str) -> dict:
        f = self._factura(uuid)
        a = self._auditoria(f)
        bloqueos = a.bloqueos
        if not bloqueos:
            return {"uuid": uuid, "requerimiento": None, "nota": "No hay nada que reclamar."}

        causante = bloqueos[0].causante
        filas = "\n".join(f"- {h.mensaje} (esperado {h.esperado}, recibido {h.encontrado})" for h in bloqueos)

        if causante == "proveedor":
            texto = (
                f"Asunto: Solicitud de corrección CFDI {f.uuid[:8]} | {f.rfc_emisor}\n\n"
                f"Estimado equipo de {f.nombre_emisor}:\n\n"
                f"Al validar el comprobante con UUID {f.uuid} del {f.fecha.isoformat()} por {m(f.total)}, "
                f"encontramos lo siguiente:\n\n{filas}\n\n"
                f"Para poder registrar el gasto necesitamos la sustitución correspondiente. "
                f"Adjuntamos el XML recibido y el detalle del cálculo.\n\n"
                f"Queda registrado en el folio REQ-{f.uuid[:6].upper()}."
            )
            canal = "externo: requiere aprobación del responsable"
        else:
            texto = (
                f"Asunto: Falta información en la factura {f.uuid[:8]}\n\n"
                f"Necesitamos resolver lo siguiente para la factura de {f.nombre_emisor} por {m(f.total)}:\n\n"
                f"{filas}\n\n"
                f"Folio REQ-{f.uuid[:6].upper()}. Si ya está resuelto, ignora este mensaje."
            )
            canal = "interno: auto-envío"

        return {"uuid": uuid, "requerimiento": texto, "causante": causante, "canal": canal}

    # --- contrato para el modelo -------------------------------------
    def catalogo(self) -> list[dict]:
        return [
            {
                "name": "consultar_factura",
                "description": "Datos básicos de una factura por UUID o prefijo.",
                "parameters": {"uuid": "string"},
            },
            {
                "name": "auditar_factura",
                "description": "Corre las 6 puertas de validación y devuelve el estado.",
                "parameters": {"uuid": "string"},
            },
            {
                "name": "listar_excepciones",
                "description": "Facturas que no pasaron la cadena, con el motivo.",
                "parameters": {},
            },
            {
                "name": "explicar_hallazgo",
                "description": "Traduce un código de hallazgo a lenguaje de negocio.",
                "parameters": {"codigo": "string"},
            },
            {
                "name": "saldo_factura",
                "description": "Pagos aplicados, saldo insoluto y parcialidades.",
                "parameters": {"uuid": "string"},
            },
            {
                "name": "proponer_requerimiento",
                "description": "Redacta la solicitud de corrección con evidencia, sin enviarla.",
                "parameters": {"uuid": "string"},
            },
        ]

    def ejecutar(self, nombre: str, argumentos: dict) -> object:
        permitidas = {
            "consultar_factura": self.consultar_factura,
            "auditar_factura": self.auditar_factura,
            "listar_excepciones": self.listar_excepciones,
            "explicar_hallazgo": self.explicar_hallazgo,
            "saldo_factura": self.saldo_factura,
            "proponer_requerimiento": self.proponer_requerimiento,
        }
        if nombre not in permitidas:
            raise ValueError(f"Herramienta no permitida: {nombre}")
        return permitidas[nombre](**argumentos)
