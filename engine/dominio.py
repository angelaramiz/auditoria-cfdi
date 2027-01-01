"""Modelo de dominio del motor de auditoría de CFDI.

Regla del proyecto: aquí no hay IA. Solo datos y aritmética exacta.
Todo importe es Decimal, nunca float.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from dinero import CERO, CENTAVO, d, q


@dataclass
class Impuesto:
    tipo: str            # IVA, IEPS, ISR
    naturaleza: str      # traslado, retencion
    tasa: Decimal
    base: Decimal
    importe: Decimal


@dataclass
class ImpuestoConcepto:
    """Traslado o retención declarado por concepto, tal como viene en el XML."""
    tipo: str                   # traslado o retencion
    impuesto: str               # clave del XML: 001 ISR, 002 IVA, 003 IEPS, ...
    base: Decimal
    tipo_factor: str            # Tasa, Cuota o Exento
    tasa_o_cuota: Decimal | None = None
    importe: Decimal | None = None


@dataclass
class Concepto:
    clave_prod_serv: str
    descripcion: str
    cantidad: Decimal
    valor_unitario: Decimal
    descuento: Decimal = field(default_factory=lambda: d("0"))
    tasa_iva: Decimal = field(default_factory=lambda: d("0.16"))
    iva_exento: bool = False
    tasa_ieps: Decimal = field(default_factory=lambda: d("0"))
    # Retenciones desglosadas en cfdi:Concepto/cfdi:Impuestos/cfdi:Retenciones.
    # Cada una es un Impuesto con naturaleza="retencion" (tipo ISR, IVA o IEPS),
    # su base, tasa e importe tal como vienen en el XML. Los XML que solo traen
    # retenciones en la cabecera dejan esta lista vacía.
    retenciones: list[Impuesto] = field(default_factory=list)
    # Desglose declarado completo del concepto (traslados y retenciones, con
    # tipo de factor y tasa o cuota). Exento conserva importe y tasa en None.
    impuestos: list[ImpuestoConcepto] = field(default_factory=list)
    # Claves del SAT del concepto; se muestran en la conciliación manual.
    clave_unidad: str = ""
    objeto_imp: str = ""

    @property
    def importe(self) -> Decimal:
        return q(self.cantidad * self.valor_unitario - self.descuento)

    @property
    def iva(self) -> Decimal:
        if self.iva_exento:
            return CERO
        return q(self.importe * self.tasa_iva)

    @property
    def ieps(self) -> Decimal:
        return q(self.importe * self.tasa_ieps)

    def retencion(self, tipo: str) -> list[Impuesto]:
        return [r for r in self.retenciones if r.naturaleza == "retencion" and r.tipo == tipo]

    @property
    def isr_retenido(self) -> Decimal:
        importes = [r.importe for r in self.retencion("ISR")]
        return q(sum(importes, CERO)) if importes else CERO

    @property
    def iva_retenido(self) -> Decimal:
        importes = [r.importe for r in self.retencion("IVA")]
        return q(sum(importes, CERO)) if importes else CERO


@dataclass
class Factura:
    uuid: str
    rfc_emisor: str
    nombre_emisor: str
    rfc_receptor: str
    fecha: date
    sub_total: Decimal
    descuento: Decimal
    total: Decimal
    iva_trasladado: Decimal
    iva_retenido: Decimal = field(default_factory=lambda: d("0"))
    isr_retenido: Decimal = field(default_factory=lambda: d("0"))
    ieps: Decimal = field(default_factory=lambda: d("0"))
    moneda: str = "MXN"
    tipo_cambio: Decimal = field(default_factory=lambda: d("1"))
    metodo_pago: str = "PUE"
    forma_pago: str = "03"
    tipo: str = "I"
    # Régimen fiscal del emisor y del receptor (catálogo c_RegimenFiscal). Se usa
    # para validar retenciones de honorarios; los documentos sin XML quedan con
    # cadena vacía y no se inventa régimen.
    regimen_emisor: str = ""
    regimen_receptor: str = ""
    estatus_sat: str = "vigente"
    uuid_relacionado: str | None = None
    # Hora local del atributo Fecha del CFDI (sin zona horaria). Se usa para
    # alertas de horario; los XML que no la traen quedan con None.
    fecha_hora: datetime | None = None
    conceptos: list[Concepto] = field(default_factory=list)
    hash_xml: str = ""
    procedencia: str = "xml"     # xml, excel, csv, pdf: de dónde salieron los datos
    confianza: str = "alta"      # alta, media, baja: qué tanto se pudo verificar
    # Claves del SAT de la cabecera; se guardan al importar para la conciliación.
    nombre_receptor: str = ""
    uso_cfdi: str = ""
    exportacion: str = ""
    # Lugar de expedición del emisor (código postal). Se usa para el control de
    # la tasa 8% de región fronteriza; los documentos sin XML lo dejan vacío.
    lugar_expedicion: str = ""


@dataclass
class DoctoRelacionado:
    uuid: str
    moneda_dr: str
    equivalencia_dr: Decimal
    num_parcialidad: int
    imp_pagado: Decimal
    saldo_anterior: Decimal
    saldo_insoluto: Decimal


@dataclass
class ComplementoPago:
    uuid: str
    rfc_emisor: str
    rfc_receptor: str
    fecha_pago: date
    forma_pago: str
    moneda: str
    tipo_cambio: Decimal
    monto_total_pagos: Decimal
    doctos: list[DoctoRelacionado] = field(default_factory=list)
    fechas_pago: list[date] = field(default_factory=list)


@dataclass
class Cotizacion:
    folio: str
    rfc_proveedor: str
    monto: Decimal
    aprobada: bool = True
    moneda: str = "MXN"
    tipo_cambio: Decimal = field(default_factory=lambda: d("1"))


@dataclass
class Pago:
    uuid_factura: str
    monto: Decimal
    fecha: date
    referencia: str = ""
    moneda: str = "MXN"
    tipo_cambio: Decimal = field(default_factory=lambda: d("1"))


@dataclass
class Hallazgo:
    codigo: str
    gravedad: str        # BLOQUEO, ALERTA, INFO
    mensaje: str
    esperado: str = "-"
    encontrado: str = "-"
    causante: str = "proveedor"   # proveedor, interno, fiscalista, sistema
    accion: str = ""

    def linea(self) -> str:
        return f"[{self.gravedad}] {self.codigo}: {self.mensaje} (esperado {self.esperado}, encontrado {self.encontrado})"


@dataclass
class Contexto:
    """Todo lo que la factura necesita para auditarse, ya reunido."""
    facturas_por_uuid: dict[str, Factura] = field(default_factory=dict)
    complementos: list[ComplementoPago] = field(default_factory=list)
    cotizaciones: dict[str, Cotizacion] = field(default_factory=dict)
    pagos: list[Pago] = field(default_factory=list)
    pagos_previos: dict[str, int] = field(default_factory=dict)
    catalogo_cuentas: dict[str, str] = field(default_factory=dict)
    # RFC de la empresa que audita; permite distinguir emitidas de recibidas.
    rfc_empresa: str = ""
