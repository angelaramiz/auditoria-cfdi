"""Superficie de herramientas que la IA puede llamar.

Este archivo responde a la pregunta clave: la IA no toca datos crudos ni hace
cuentas, elige herramientas y explica el resultado. El catálogo de aquí es
también el contrato para un agente real (function calling).
"""

from __future__ import annotations

from configuracion import Setup
from dinero import CERO, sumar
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
    "CONC_TOLERANCIA": "La diferencia contra la orden de compra cabe en la tolerancia configurada, pero requiere revisión antes de contabilizar.",
    "CONC_SOBREPAGO": "Los pagos registrados suman más que el total de la factura. Suele ser un pago duplicado o mal aplicado.",
    "CONC_PUE_SIN_PAGO": "La factura es PUE y no tiene pago registrado en el periodo.",
    "CONC_PUE_PAGO_PARCIAL": "La factura es PUE pero el pago registrado es menor al total.",
    "CONC_PAGO_NO_COINCIDE": "Lo que tesorería registró como pagado no coincide con lo que declaran los complementos de pago.",
    "CONC_MONEDA_INVALIDA": "La moneda o el tipo de cambio no permiten una conversión exacta con la configuración actual.",
    "CONC_TIPO_CAMBIO_DISTINTO": "El documento declara un tipo de cambio distinto al configurado en Setup.",
    "CONC_TIPO_GASTO_NO_CONFIGURADO": "El tipo de gasto no tiene tolerancia configurada en Setup.",
    "REP_CADENA_SALDOS": "El saldo anterior de una parcialidad no coincide con el saldo insoluto de la parcialidad previa.",
    "REP_PARCIALIDAD": "Las parcialidades del complemento de pago están duplicadas o fuera de secuencia.",
    "REP_MONTO_TOTAL": "El monto total del complemento de pago no coincide con la suma de sus pagos convertidos a pesos.",
    "REP_MONEDA_DR": "La moneda del documento relacionado en el REP no coincide con la moneda de la factura.",
    "REP_EQUIVALENCIA": "El complemento de pago trae una equivalencia distinta de 1 entre monedas iguales.",
    "REP_TIPO_CAMBIO": "El tipo de cambio del complemento de pago no es válido.",
    "VIG_ESTATUS": "La factura está cancelada en el SAT. No se puede contabilizar ni deducir.",
    "CAT_SIN_REGLA": "Nadie ha definido a qué cuenta va este tipo de gasto. Requiere criterio humano la primera vez.",
}


class Herramientas:
    """Caja de herramientas determinista. La IA solo puede llamar esto."""

    def __init__(
        self,
        ctx: Contexto,
        auditorias: dict[str, Auditoria] | None = None,
        setup: Setup | None = None,
    ):
        self.ctx = ctx
        self.auditorias = auditorias or {}
        self.setup = Setup() if setup is None else setup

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
            self.auditorias[factura.uuid] = auditar(factura, self.ctx, setup=self.setup)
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
        if f.metodo_pago == "PUE":
            return {"uuid": f.uuid, "metodo": "PUE", "nota": "Pago de contado, no lleva complemento."}

        doctos = [
            docto
            for rep in self.ctx.complementos
            for docto in rep.doctos
            if docto.uuid == f.uuid
        ]
        doctos.sort(key=lambda docto: docto.num_parcialidad)
        pagado = sumar(*(docto.imp_pagado for docto in doctos)) if doctos else CERO
        saldo = doctos[-1].saldo_insoluto if doctos else None
        parcialidades = max((docto.num_parcialidad for docto in doctos), default=0)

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
