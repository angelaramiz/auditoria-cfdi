"""Cadena de puertas. Sin pasar la puerta, no avanza al fiscalista."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from categorizacion import clasificar
from complementos import validar_rep
from conciliacion import conciliar
from configuracion import Setup
from dominio import Contexto, Factura, Hallazgo
from motor_fiscal import calcular


@dataclass
class Gate:
    codigo: str
    nombre: str
    estado: str  # PASA, FALLA
    hallazgos: list[Hallazgo] = field(default_factory=list)


@dataclass
class Auditoria:
    uuid: str
    estado: str  # LISTO, EXCEPCION
    cuenta: str | None
    total: Decimal
    gates: list[Gate] = field(default_factory=list)

    @property
    def hallazgos(self) -> list[Hallazgo]:
        return [h for gate in self.gates for h in gate.hallazgos]

    @property
    def bloqueos(self) -> list[Hallazgo]:
        return [h for h in self.hallazgos if h.gravedad == "BLOQUEO"]


def _gate(codigo: str, nombre: str, hallazgos: list[Hallazgo]) -> Gate:
    estado = "PASA" if not any(h.gravedad == "BLOQUEO" for h in hallazgos) else "FALLA"
    return Gate(codigo, nombre, estado, hallazgos)


def _integridad(factura: Factura) -> list[Hallazgo]:
    out: list[Hallazgo] = []

    if len(factura.uuid) < 8:
        out.append(Hallazgo("INT_UUID", "BLOQUEO", "UUID ausente o inválido.", "UUID de 36 caracteres", factura.uuid or "vacío", "proveedor"))

    if len(factura.rfc_emisor) not in (12, 13):
        out.append(Hallazgo("INT_RFC_EMISOR", "BLOQUEO", "RFC del emisor con longitud inválida.", "12 o 13 caracteres", factura.rfc_emisor, "proveedor"))

    if len(factura.rfc_receptor) not in (12, 13):
        out.append(Hallazgo("INT_RFC_RECEPTOR", "BLOQUEO", "RFC del receptor con longitud inválida.", "12 o 13 caracteres", factura.rfc_receptor, "interno"))

    if factura.fecha > date.today():
        out.append(Hallazgo("INT_FECHA_FUTURA", "BLOQUEO", "La factura tiene fecha futura.", "fecha de hoy o anterior", str(factura.fecha), "proveedor"))

    if factura.total <= Decimal("0"):
        out.append(Hallazgo("INT_TOTAL_CERO", "BLOQUEO", "Total en cero o negativo.", "mayor que 0", str(factura.total), "proveedor"))

    return out


def _vigencia(factura: Factura) -> list[Hallazgo]:
    if factura.estatus_sat != "vigente":
        return [
            Hallazgo(
                "VIG_ESTATUS",
                "BLOQUEO",
                f"La factura está {factura.estatus_sat} en el SAT.",
                "vigente",
                factura.estatus_sat,
                "proveedor",
                "no contabilizar, el emisor debe reemitir",
            )
        ]
    return []


def _preflight(factura: Factura, cuenta: str | None, hay_conceptos: bool = True) -> list[Hallazgo]:
    out: list[Hallazgo] = []
    if not factura.rfc_receptor:
        out.append(Hallazgo("PRE_RECEPTOR", "BLOQUEO", "Falta el RFC del receptor.", "RFC", "vacío", "interno"))
    if not cuenta and hay_conceptos:
        out.append(Hallazgo("PRE_CUENTA", "BLOQUEO", "Sin cuenta contable asignada.", "cuenta", "ninguna", "fiscalista"))
    return out


def auditar(
    factura: Factura,
    ctx: Contexto,
    tipo_gasto: str = "servicios",
    setup: Setup | None = None,
) -> Auditoria:
    """Corre la cadena completa. Determinista, sin IA.

    ``setup`` se construye una vez al arrancar y trae la política de moneda,
    tipos de cambio, tipos de gasto y tolerancias. Si se omite, se usa el Setup
    por omisión.
    """
    setup = Setup() if setup is None else setup
    gates: list[Gate] = []

    gates.append(_gate("G1", "Integridad", _integridad(factura)))
    gates.append(_gate("G2", "Vigencia", _vigencia(factura)))

    _, fiscales = calcular(factura)
    gates.append(_gate("G3", "Cuadre aritmético", fiscales))

    conciliacion = conciliar(factura, ctx, tipo_gasto, setup)
    for rep in ctx.complementos:
        if any(docto.uuid == factura.uuid for docto in rep.doctos):
            conciliacion += validar_rep(rep, ctx)
    gates.append(_gate("G4", "Conciliación y complementos", conciliacion))

    # Sin conceptos no hay nada que clasificar. Reclamar regla contable y cuenta
    # ahí sería ruido encima del bloqueo real (FISCAL_SIN_CONCEPTOS) y mandaría
    # al fiscalista una tarea que no puede resolver.
    if factura.conceptos:
        cuenta, hallazgo_cat = clasificar(factura)
    else:
        cuenta, hallazgo_cat = None, None
    gates.append(_gate("G5", "Categorización", [hallazgo_cat] if hallazgo_cat else []))

    gates.append(_gate("G6", "Pre-flight", _preflight(factura, cuenta, bool(factura.conceptos))))

    estado = "LISTO" if all(g.estado == "PASA" for g in gates) else "EXCEPCION"
    return Auditoria(factura.uuid, estado, cuenta, factura.total, gates)
