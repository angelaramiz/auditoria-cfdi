"""Parser de CFDI 4.0 (y 3.3 en modo lectura) a objetos de dominio.

Tres reglas que no se rompen:

1. No lanza excepciones por datos del cliente. Un XML basura devuelve hallazgos,
   no un stack trace en la cara del fiscalista.
2. No inventa importes. Lo que falta queda en cero y se reporta con su nombre.
3. No expande entidades ni descarga nada. Un CFDI es un archivo, no un programa.

La validación contra el XSD oficial vive en `esquemas.py`. Aquí se comprueba lo
que el parser necesita para interpretar, para que también sirva sin lxml.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from dinero import q
from dominio import (
    ComplementoPago,
    Concepto,
    DoctoRelacionado,
    Factura,
    Hallazgo,
    Impuesto,
    ImpuestoConcepto,
    d,
)
from esquemas import NS_CFDI, NS_CFDI33, NS_PAGOS10, NS_PAGOS20, NS_TFD, ResultadoEsquema

MAXIMO_XML = 20 * 1024 * 1024  # 20 MB. Un CFDI normal pesa menos de 100 KB.
RE_ENTIDAD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
RE_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
RE_RFC = re.compile(r"^[A-Z&Ñ]{3,4}[0-9]{2}(0[1-9]|1[012])(0[1-9]|[12][0-9]|3[01])[A-Z0-9]{2}[0-9A]$")

RFC_GENERICOS = {"XAXX010101000": "público en general", "XEXX010101000": "extranjero"}
FORMAS_PAGO_CONOCIDAS = {f"{i:02d}" for i in range(1, 100)}
METODOS_PAGO = {"PUE", "PPD"}
TIPOS = {"I": "ingreso", "E": "egreso", "T": "traslado", "N": "nómina", "P": "pago"}
TOLERANCIA = Decimal("0.01")


@dataclass
class MetaCFDI:
    """Lo que se necesita para operar y no forma parte del cálculo fiscal."""

    version: str = ""
    tipo: str = ""
    uuid: str = ""
    rfc_emisor: str = ""
    nombre_emisor: str = ""
    rfc_receptor: str = ""
    uso_cfdi: str = ""
    exportacion: str = ""
    lugar_expedicion: str = ""
    regimen_emisor: str = ""
    regimen_receptor: str = ""
    objeto_imp: str = ""
    timbrado: bool = False
    fecha_timbrado: str = ""
    rfc_prov_certif: str = ""
    complementos: list[str] = field(default_factory=list)
    relacionados: list[str] = field(default_factory=list)
    pagos: int = 0
    origen: str = "xml"          # xml, pdf, excel, csv
    confianza: str = "alta"      # alta, media, baja

    @property
    def descripcion_tipo(self) -> str:
        return TIPOS.get(self.tipo, self.tipo or "desconocido")


@dataclass
class ResultadoCFDI:
    nombre: str
    sha256: str
    factura: Factura | None = None
    complementos: list[ComplementoPago] = field(default_factory=list)
    meta: MetaCFDI = field(default_factory=MetaCFDI)
    hallazgos: list[Hallazgo] = field(default_factory=list)
    esquema: ResultadoEsquema | None = None
    descartado: str = ""  # duplicado o superado: no cuenta para el contexto
    tardia: str = ""  # no se guardó porque su periodo está cerrado o en cierre

    @property
    def estado(self) -> str:
        if self.factura is None and not self.complementos:
            return "RECHAZADO"
        if any(h.gravedad == "BLOQUEO" for h in self.hallazgos):
            return "BLOQUEADO"
        if any(h.gravedad == "ALERTA" for h in self.hallazgos):
            return "OBSERVADO"
        return "ACEPTADO"

    @property
    def bloqueos(self) -> list[Hallazgo]:
        return [h for h in self.hallazgos if h.gravedad == "BLOQUEO"]


# --- ayudas de lectura ---------------------------------------------------
def _hijo(nodo, ns: str, etiqueta: str):
    if nodo is None:
        return None
    return nodo.find(f"{{{ns}}}{etiqueta}")


def _hijos(nodo, ns: str, etiqueta: str) -> list:
    if nodo is None:
        return []
    return nodo.findall(f"{{{ns}}}{etiqueta}")


def _texto(nodo, atributo: str) -> str:
    if nodo is None:
        return ""
    return (nodo.get(atributo) or "").strip()


def _num(valor: str, defecto: str = "0") -> Decimal:
    if not valor:
        return d(defecto)
    try:
        return Decimal(valor.strip())
    except (InvalidOperation, AttributeError):
        return d(defecto)


def _fecha(valor: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor[:10])
    except ValueError:
        return None


def _fecha_hora(valor: str) -> datetime | None:
    """Hora local del CFDI (``AAAA-MM-DDTHH:MM:SS``), sin zona horaria."""
    if not valor or "T" not in valor:
        return None
    try:
        return datetime.fromisoformat(valor.strip()).replace(tzinfo=None)
    except ValueError:
        return None


class _Lector:
    """Acumula hallazgos mientras lee, sin cortar el parseo."""

    def __init__(self) -> None:
        self.hallazgos: list[Hallazgo] = []

    def falta(self, atributo: str, donde: str, causante: str = "proveedor") -> None:
        self.hallazgos.append(
            Hallazgo(
                "XML_FALTA_ATRIBUTO",
                "BLOQUEO",
                f"Falta el atributo {atributo} en {donde}.",
                f"{atributo} presente",
                "ausente",
                causante,
                "solicitar al proveedor un CFDI completo",
            )
        )

    def aviso(self, codigo: str, mensaje: str, esperado: str, encontrado: str,
              causante: str = "proveedor", accion: str = "", gravedad: str = "ALERTA") -> None:
        self.hallazgos.append(Hallazgo(codigo, gravedad, mensaje, esperado, encontrado, causante, accion))

    def obligatorio(self, nodo, atributo: str, donde: str, causante: str = "proveedor") -> str:
        valor = _texto(nodo, atributo)
        if not valor:
            self.falta(atributo, donde, causante)
        return valor


# --- complemento de pago ------------------------------------------------
def _complementos_de_pago(root, ns: str, uuid_rep: str, lector: _Lector,
                          meta: MetaCFDI) -> list[ComplementoPago]:
    """Junta los pagos de un complemento en un solo objeto.

    Un complemento 2.0 puede traer varios nodos Pago. El motor valida contra
    Totales/MontoTotalPagos y la suma de documentos, así que se consolidan. Se
    pierde la fecha individual de cada pago; se anota el conteo en meta.
    """
    comp = _hijo(root, ns, "Complemento")
    if comp is None:
        return []

    salida: list[ComplementoPago] = []

    for nodo in comp:
        if nodo.tag not in (f"{{{NS_PAGOS20}}}Pagos", f"{{{NS_PAGOS10}}}Pagos"):
            continue

        ns_pago = NS_PAGOS20 if nodo.tag.startswith(f"{{{NS_PAGOS20}}}") else NS_PAGOS10
        nodos_pago = _hijos(nodo, ns_pago, "Pago")
        if not nodos_pago:
            lector.aviso(
                "XML_REP_SIN_PAGO",
                "El complemento de pago no tiene ningún nodo Pago.",
                "al menos 1 pago",
                "0",
                "proveedor",
                "solicitar sustitución del complemento",
                "BLOQUEO",
            )
            continue

        primero = nodos_pago[0]
        moneda = _texto(primero, "MonedaP") or "MXN"
        tipo_cambio = _num(_texto(primero, "TipoCambioP"), "1") or d("1")

        # El modelo consolida los pagos de un REP en un solo complemento. Eso
        # es exacto solo si todos los nodos Pago comparten moneda y tipo de
        # cambio; si no, se bloquea en lugar de sumar peras con manzanas.
        combinaciones = {
            ((_texto(pago, "MonedaP") or "MXN").upper(),
             _num(_texto(pago, "TipoCambioP"), "1") or d("1"))
            for pago in nodos_pago
        }
        if len(combinaciones) > 1:
            lector.aviso(
                "XML_REP_MULTIPAGO_MIXTO",
                "El complemento trae varios pagos con distinta moneda o tipo de cambio; no se pueden consolidar con exactitud.",
                "un solo pago o pagos con la misma moneda y tipo de cambio",
                ", ".join(f"{m} {tc}" for m, tc in sorted(combinaciones)),
                "proveedor",
                "revisar el XML original y emitir un REP por pago",
                "BLOQUEO",
            )

        totales = _hijo(nodo, ns_pago, "Totales")
        if totales is not None and _texto(totales, "MontoTotalPagos"):
            monto = _num(_texto(totales, "MontoTotalPagos"))
        else:
            # MontoTotalPagos es en pesos. Si falta el nodo Totales, se suma el
            # Monto de cada Pago convirtiéndolo a MXN (MonedaP puede ser divisa).
            monto = d("0")
            for pago in nodos_pago:
                moneda_pago = (_texto(pago, "MonedaP") or "MXN").upper()
                tc_pago = _num(_texto(pago, "TipoCambioP"), "1") or d("1")
                importe = _num(_texto(pago, "Monto"))
                monto += importe if moneda_pago == "MXN" or tc_pago <= 0 else importe * tc_pago
            monto = q(monto)

        doctos: list[DoctoRelacionado] = []
        for pago in nodos_pago:
            for docto in _hijos(pago, ns_pago, "DoctoRelacionado"):
                uuid_docto = _texto(docto, "IdDocumento")
                if not uuid_docto:
                    lector.falta("IdDocumento", "DoctoRelacionado")
                if not RE_UUID.match(uuid_docto):
                    lector.aviso(
                        "XML_UUID_INVALIDO",
                        "El documento relacionado del complemento tiene un UUID mal formado.",
                        "UUID de 36 caracteres",
                        uuid_docto or "vacío",
                    )
                doctos.append(
                    DoctoRelacionado(
                        uuid=uuid_docto,
                        moneda_dr=_texto(docto, "MonedaDR") or moneda,
                        equivalencia_dr=_num(_texto(docto, "EquivalenciaDR"), "1") or d("1"),
                        num_parcialidad=int(_num(_texto(docto, "NumParcialidad"), "1") or 1),
                        imp_pagado=_num(_texto(docto, "ImpPagado")),
                        saldo_anterior=_num(_texto(docto, "ImpSaldoAnt")),
                        saldo_insoluto=_num(_texto(docto, "ImpSaldoInsoluto")),
                    )
                )

        meta.pagos += len(nodos_pago)
        if len(nodos_pago) > 1:
            lector.aviso(
                "XML_REP_MULTIPAGO",
                f"El complemento trae {len(nodos_pago)} pagos; se consolidan para validar montos.",
                "1 pago por complemento",
                str(len(nodos_pago)),
                "proveedor",
                "revisar fecha de cada pago en el XML original",
                "INFO",
            )

        fechas_pago = [
            fecha for fecha in (_fecha(_texto(pago, "FechaPago")) for pago in nodos_pago)
            if fecha is not None
        ]
        salida.append(
            ComplementoPago(
                uuid=uuid_rep,
                rfc_emisor=_texto(_hijo(root, ns, "Emisor"), "Rfc"),
                rfc_receptor=_texto(_hijo(root, ns, "Receptor"), "Rfc"),
                fecha_pago=fechas_pago[0] if fechas_pago else date(1970, 1, 1),
                forma_pago=_texto(primero, "FormaDePagoP") or "99",
                moneda=moneda,
                tipo_cambio=tipo_cambio,
                monto_total_pagos=monto,
                doctos=doctos,
                fechas_pago=fechas_pago,
            )
        )

    return salida


# --- parseo principal ---------------------------------------------------
def parsear(
    contenido: bytes,
    nombre: str = "cfdi.xml",
    *,
    tenant_rfc: str | None = None,
    estatus_por_uuid: dict[str, str] | None = None,
    validar_esquema: bool = True,
) -> ResultadoCFDI:
    """Convierte un XML de CFDI en dominio. Nunca lanza por datos del archivo."""
    resultado = ResultadoCFDI(nombre=nombre, sha256=hashlib.sha256(contenido).hexdigest())
    lector = _Lector()

    if len(contenido) > MAXIMO_XML:
        lector.aviso(
            "XML_DEMASIADO_GRANDE",
            "El archivo supera el tamaño máximo aceptado.",
            f"menos de {MAXIMO_XML // (1024 * 1024)} MB",
            f"{len(contenido) / (1024 * 1024):.1f} MB",
            "proveedor",
            "revisar el archivo, un CFDI normal pesa kilobytes",
            "BLOQUEO",
        )
        resultado.hallazgos = lector.hallazgos
        return resultado

    if RE_ENTIDAD.search(contenido):
        lector.aviso(
            "XML_ENTIDAD_PROHIBIDA",
            "El archivo declara una DTD o una entidad. Un CFDI no las usa.",
            "sin DTD ni ENTITY",
            "declaración presente",
            "proveedor",
            "rechazar el archivo y pedir el original del SAT",
            "BLOQUEO",
        )
        resultado.hallazgos = lector.hallazgos
        return resultado

    if not contenido.strip():
        lector.aviso(
            "XML_VACIO", "El archivo está vacío.", "XML de CFDI", "0 bytes", "proveedor",
            "pedir de nuevo el archivo", "BLOQUEO",
        )
        resultado.hallazgos = lector.hallazgos
        return resultado

    try:
        root = ET.fromstring(contenido)
    except ET.ParseError as error:
        lector.aviso(
            "XML_MAL_FORMADO", "El XML no se puede leer.", "XML bien formado", str(error),
            "proveedor", "pedir el XML original, no una copia de correo", "BLOQUEO",
        )
        resultado.hallazgos = lector.hallazgos
        return resultado

    if not root.tag.startswith("{"):
        lector.aviso("XML_RAIZ", "El XML no tiene espacio de nombres de CFDI.", "namespace cfdi",
                     root.tag, "proveedor", "rechazar", "BLOQUEO")
        resultado.hallazgos = lector.hallazgos
        return resultado

    ns = root.tag.split("}")[0].lstrip("{")
    raiz = root.tag.split("}")[1]
    if raiz != "Comprobante" or ns not in (NS_CFDI, NS_CFDI33):
        lector.aviso(
            "XML_RAIZ",
            "El archivo no es un comprobante fiscal.",
            "cfdi:Comprobante versión 4.0 o 3.3",
            f"{ns} {raiz}",
            "proveedor",
            "rechazar el archivo",
            "BLOQUEO",
        )
        resultado.hallazgos = lector.hallazgos
        return resultado

    version = _texto(root, "Version")
    resultado.meta.version = version
    if version not in ("4.0", "3.3"):
        lector.aviso(
            "XML_VERSION",
            "Versión de CFDI no soportada.",
            "4.0 (o 3.3 en lectura)",
            version or "sin Version",
            "proveedor",
            "pedir el CFDI en la versión vigente",
            "BLOQUEO",
        )

    if validar_esquema:
        resultado.esquema = _validar(contenido)

    # --- cabecera ---
    meta = resultado.meta
    meta.tipo = _texto(root, "TipoDeComprobante")
    meta.uso_cfdi = _texto(root, "UsoCFDI") if version == "3.3" else _texto(_hijo(root, ns, "Receptor"), "UsoCFDI")
    meta.exportacion = _texto(root, "Exportacion")
    meta.lugar_expedicion = _texto(root, "LugarExpedicion")

    fecha = _fecha(_texto(root, "Fecha"))
    fecha_hora = _fecha_hora(_texto(root, "Fecha"))
    if fecha is None:
        lector.falta("Fecha", "Comprobante")
        fecha = date(1970, 1, 1)

    tipo = meta.tipo
    if tipo not in TIPOS:
        lector.aviso(
            "XML_TIPO", "Tipo de comprobante desconocido.", "I, E, T, N o P", tipo or "vacío",
            "proveedor", "rechazar", "BLOQUEO",
        )

    metodo_pago = _texto(root, "MetodoPago")
    if not metodo_pago:
        if tipo in ("I", "E", "N"):
            lector.falta("MetodoPago", "Comprobante")
    elif metodo_pago not in METODOS_PAGO:
        lector.aviso(
            "XML_METODO_PAGO", "Método de pago fuera del catálogo.", "PUE o PPD", metodo_pago,
            "proveedor", "solicitar sustitución", "BLOQUEO",
        )

    forma_pago = _texto(root, "FormaPago")
    if not forma_pago:
        if metodo_pago == "PPD":
            # En 4.0 FormaPago es opcional para PPD y equivale a "por definir".
            forma_pago = "99"
        elif tipo in ("I", "E"):
            lector.falta("FormaPago", "Comprobante")
    elif forma_pago not in FORMAS_PAGO_CONOCIDAS:
        lector.aviso(
            "XML_FORMA_PAGO", "Forma de pago fuera del catálogo del SAT.", "clave 01 a 99",
            forma_pago, "proveedor", "solicitar sustitución",
        )

    moneda = _texto(root, "Moneda") or "MXN"
    tipo_cambio = _num(_texto(root, "TipoCambio"), "1") or d("1")
    if moneda != "MXN" and tipo_cambio == d("1"):
        lector.aviso(
            "XML_TIPO_CAMBIO",
            "Factura en moneda extranjera sin tipo de cambio.",
            "tipo de cambio distinto de 1",
            "1",
            "proveedor",
            "solicitar sustitución con el tipo de cambio FIX de la fecha",
            "BLOQUEO",
        )

    emisor = _hijo(root, ns, "Emisor")
    receptor = _hijo(root, ns, "Receptor")
    rfc_emisor = lector.obligatorio(emisor, "Rfc", "Emisor")
    nombre_emisor = lector.obligatorio(emisor, "Nombre", "Emisor")
    rfc_receptor = lector.obligatorio(receptor, "Rfc", "Receptor")
    meta.regimen_emisor = _texto(emisor, "RegimenFiscal")
    meta.regimen_receptor = _texto(receptor, "RegimenFiscalReceptor")
    meta.rfc_emisor = rfc_emisor
    meta.nombre_emisor = nombre_emisor
    meta.rfc_receptor = rfc_receptor

    for rfc, papel in ((rfc_emisor, "Emisor"), (rfc_receptor, "Receptor")):
        if rfc and not RE_RFC.match(rfc):
            lector.aviso(
                "XML_RFC_INVALIDO",
                f"El RFC del {papel} no tiene forma válida.",
                "12 o 13 caracteres con estructura del SAT",
                rfc,
                "proveedor",
                "solicitar corrección",
                "BLOQUEO",
            )

    if rfc_receptor in RFC_GENERICOS:
        lector.aviso(
            "XML_RFC_GENERICO",
            f"El receptor es {RFC_GENERICOS[rfc_receptor]}: no es deducible como gasto de la empresa.",
            "RFC de la empresa",
            rfc_receptor,
            "proveedor",
            "no contabilizar",
            "BLOQUEO",
        )

    if tenant_rfc and rfc_receptor and rfc_receptor != tenant_rfc:
        lector.aviso(
            "XML_RECEPTOR_AJENO",
            "La factura está emitida a nombre de otro contribuyente.",
            tenant_rfc,
            rfc_receptor,
            "proveedor",
            "no contabilizar y pedir refacturación",
            "BLOQUEO",
        )

    # --- relacionados ---
    relacionados = _hijo(root, ns, "CfdiRelacionados")
    uuid_relacionado: str | None = None
    for relacion in _hijos(relacionados, ns, "CfdiRelacionado"):
        uuid = _texto(relacion, "UUID")
        if uuid:
            meta.relacionados.append(uuid)
            if uuid_relacionado is None:
                uuid_relacionado = uuid

    # --- conceptos ---
    conceptos: list[Concepto] = []
    meta.objeto_imp = ""
    for indice, nodo in enumerate(_hijos(_hijo(root, ns, "Conceptos"), ns, "Concepto"), start=1):
        donde = f"Concepto {indice}"
        clave = lector.obligatorio(nodo, "ClaveProdServ", donde)
        descripcion = lector.obligatorio(nodo, "Descripcion", donde)
        cantidad = _num(lector.obligatorio(nodo, "Cantidad", donde))
        valor_unitario = _num(lector.obligatorio(nodo, "ValorUnitario", donde))
        descuento = _num(_texto(nodo, "Descuento"))
        importe_declarado = _num(_texto(nodo, "Importe"))
        objeto_imp = _texto(nodo, "ObjetoImp")
        if objeto_imp:
            meta.objeto_imp = objeto_imp

        tasa_iva = d("0")
        exento = True
        tasa_ieps = d("0")
        tiene_traslados = False
        retenciones_concepto: list[Impuesto] = []
        impuestos_concepto: list[ImpuestoConcepto] = []

        def opcional(nodo_impuesto, atributo: str):
            valor = _texto(nodo_impuesto, atributo)
            return _num(valor) if valor else None

        for retencion in _hijos(_hijo(_hijo(nodo, ns, "Impuestos"), ns, "Retenciones"), ns, "Retencion"):
            codigo_impuesto = _texto(retencion, "Impuesto")
            factor_retencion = _texto(retencion, "TipoFactor")
            base_retencion = _num(_texto(retencion, "Base"))
            if factor_retencion == "Exento":
                tasa_opcional = importe_opcional = None
            else:
                tasa_opcional = opcional(retencion, "TasaOCuota")
                importe_opcional = opcional(retencion, "Importe")
            impuestos_concepto.append(
                ImpuestoConcepto(
                    tipo="retencion",
                    impuesto=codigo_impuesto,
                    base=base_retencion,
                    tipo_factor=factor_retencion,
                    tasa_o_cuota=tasa_opcional,
                    importe=importe_opcional,
                )
            )
            tipo_retencion = {"001": "ISR", "002": "IVA", "003": "IEPS"}.get(codigo_impuesto)
            if not tipo_retencion:
                lector.aviso(
                    "XML_RETENCION_IMPUESTO",
                    f"El concepto '{descripcion[:40]}' trae una retención con Impuesto '{codigo_impuesto or 'vacío'}' desconocido.",
                    "001 (ISR), 002 (IVA) o 003 (IEPS)",
                    codigo_impuesto or "vacío",
                    "proveedor",
                    "revisar manualmente la retención",
                )
                continue
            tasa_retencion = _num(_texto(retencion, "TasaOCuota")) if factor_retencion == "Tasa" else d("0")
            importe_retencion = _num(_texto(retencion, "Importe"))
            retenciones_concepto.append(
                Impuesto(
                    tipo=tipo_retencion,
                    naturaleza="retencion",
                    tasa=tasa_retencion,
                    base=base_retencion,
                    importe=importe_retencion,
                )
            )

        for traslado in _hijos(_hijo(_hijo(nodo, ns, "Impuestos"), ns, "Traslados"), ns, "Traslado"):
            impuesto = _texto(traslado, "Impuesto")
            factor = _texto(traslado, "TipoFactor")
            tasa = _num(_texto(traslado, "TasaOCuota"))
            base = _num(_texto(traslado, "Base"))
            if factor == "Exento":
                tasa_opcional = importe_opcional = None
            else:
                tasa_opcional = opcional(traslado, "TasaOCuota")
                importe_opcional = opcional(traslado, "Importe")
            impuestos_concepto.append(
                ImpuestoConcepto(
                    tipo="traslado",
                    impuesto=impuesto,
                    base=base,
                    tipo_factor=factor,
                    tasa_o_cuota=tasa_opcional,
                    importe=importe_opcional,
                )
            )

            if impuesto == "002":
                tiene_traslados = True
                if factor == "Exento":
                    exento = True
                    tasa_iva = d("0")
                elif factor == "Tasa":
                    exento = False
                    tasa_iva = tasa
                else:
                    lector.aviso(
                        "XML_IVA_CUOTA",
                        f"IVA por cuota en '{descripcion[:40]}': no se recalcula por tasa.",
                        "Tasa o Exento",
                        factor,
                        "proveedor",
                        "revisar manualmente, el motor no calcula cuotas",
                    )
            elif impuesto == "003":
                tiene_traslados = True
                if factor == "Tasa":
                    tasa_ieps = tasa
                    if base and base != importe_declarado:
                        lector.aviso(
                            "XML_IEPS_BASE",
                            f"La base de IEPS de '{descripcion[:40]}' no es el importe del concepto.",
                            str(importe_declarado),
                            str(base),
                            "proveedor",
                            "revisar manualmente: el motor calcula IEPS sobre el importe",
                        )
                elif factor not in ("Cuota", "Exento"):
                    lector.aviso(
                        "XML_IEPS_CUOTA",
                        f"IEPS con tipo de factor '{factor or 'vacío'}' en '{descripcion[:40]}' no reconocido.",
                        "Tasa, Cuota o Exento",
                        factor or "vacío",
                        "proveedor",
                        "revisar manualmente el IEPS del concepto",
                    )

        if objeto_imp == "01" and tiene_traslados:
            lector.aviso(
                "XML_OBJETO_IMP",
                f"El concepto '{descripcion[:40]}' no es objeto de impuesto y trae impuestos trasladados.",
                "ObjetoImp 01 sin impuestos",
                "con impuestos",
                "proveedor",
                "solicitar sustitución",
                "BLOQUEO",
            )
        if objeto_imp == "02" and not tiene_traslados:
            lector.aviso(
                "XML_OBJETO_IMP_SIN_DESGLOSE",
                f"El concepto '{descripcion[:40]}' es objeto de impuesto y no desglosa ninguno.",
                "traslado desglosado",
                "sin traslados",
                "proveedor",
                "revisar antes de contabilizar",
            )

        esperado = q(cantidad * valor_unitario)
        alternativa = q(esperado - descuento)
        if importe_declarado and abs(importe_declarado - esperado) > TOLERANCIA \
                and abs(importe_declarado - alternativa) > TOLERANCIA:
            lector.aviso(
                "XML_CONCEPTO_IMPORTE",
                f"El importe del concepto '{descripcion[:40]}' no es cantidad por valor unitario.",
                f"${esperado:,.2f}",
                f"${importe_declarado:,.2f}",
                "proveedor",
                "solicitar sustitución",
                "BLOQUEO",
            )

        conceptos.append(
            Concepto(
                clave_prod_serv=clave,
                descripcion=descripcion,
                cantidad=cantidad,
                valor_unitario=valor_unitario,
                descuento=descuento,
                tasa_iva=tasa_iva,
                iva_exento=exento,
                tasa_ieps=tasa_ieps,
                retenciones=retenciones_concepto,
                impuestos=impuestos_concepto,
                clave_unidad=_texto(nodo, "ClaveUnidad"),
                objeto_imp=objeto_imp,
            )
        )

    # --- impuestos del comprobante ---
    impuestos = _hijo(root, ns, "Impuestos")
    iva_trasladado = d("0")
    ieps = d("0")
    iva_retenido = d("0")
    isr_retenido = d("0")

    for traslado in _hijos(_hijo(impuestos, ns, "Traslados"), ns, "Traslado"):
        impuesto = _texto(traslado, "Impuesto")
        if impuesto == "002":
            iva_trasladado += _num(_texto(traslado, "Importe"))
        elif impuesto == "003":
            ieps += _num(_texto(traslado, "Importe"))

    for retencion in _hijos(_hijo(impuestos, ns, "Retenciones"), ns, "Retencion"):
        impuesto = _texto(retencion, "Impuesto")
        if impuesto == "002":
            iva_retenido += _num(_texto(retencion, "Importe"))
        elif impuesto == "001":
            isr_retenido += _num(_texto(retencion, "Importe"))

    # --- timbre ---
    uuid = ""
    for complemento in _hijos(_hijo(root, ns, "Complemento"), f"{NS_TFD}", "TimbreFiscalDigital"):
        uuid = _texto(complemento, "UUID")
        meta.timbrado = True
        meta.fecha_timbrado = _texto(complemento, "FechaTimbrado")
        meta.rfc_prov_certif = _texto(complemento, "RfcProvCertif")
        if not RE_UUID.match(uuid):
            lector.aviso(
                "XML_UUID_INVALIDO", "El UUID del timbre no tiene forma válida.",
                "36 caracteres", uuid or "vacío", "proveedor", "rechazar", "BLOQUEO",
            )
        break

    meta.uuid = uuid

    if not meta.timbrado and tipo in ("I", "E", "P"):
        lector.aviso(
            "XML_SIN_TIMBRE",
            "El CFDI no trae timbre fiscal digital.",
            "TimbreFiscalDigital",
            "ausente",
            "proveedor",
            "no contabilizar: no es un CFDI válido ante el SAT",
            "BLOQUEO",
        )

    # --- complementos ---
    complementos_ns: list[str] = []
    complemento_nodo = _hijo(root, ns, "Complemento")
    if complemento_nodo is not None:
        for hijo in complemento_nodo:
            if "}" in hijo.tag:
                complementos_ns.append(hijo.tag.split("}")[1])
    meta.complementos = complementos_ns
    resultado.complementos = _complementos_de_pago(root, ns, uuid, lector, meta)

    for etiqueta in complementos_ns:
        if etiqueta not in ("TimbreFiscalDigital", "Pagos"):
            lector.aviso(
                "XML_COMPLEMENTO_NO_AUDITADO",
                f"El CFDI trae el complemento {etiqueta}, que el motor todavía no audita.",
                "solo pagos y timbre",
                etiqueta,
                "sistema",
                "revisar manualmente ese complemento",
                "INFO",
            )

    if tipo == "N":
        lector.aviso(
            "XML_NOMINA",
            "Es un recibo de nómina, no un gasto por pagar.",
            "comprobante de ingreso o egreso",
            "nómina",
            "interno",
            "procesar en el flujo de nómina",
            "INFO",
        )

    # --- armado ---
    if tipo in ("P", "N"):
        resultado.factura = None
    else:
        resultado.factura = Factura(
            uuid=uuid,
            rfc_emisor=rfc_emisor,
            nombre_emisor=nombre_emisor,
            rfc_receptor=rfc_receptor,
            fecha=fecha,
            fecha_hora=fecha_hora,
            sub_total=_num(_texto(root, "SubTotal")),
            descuento=_num(_texto(root, "Descuento")),
            total=_num(_texto(root, "Total")),
            iva_trasladado=iva_trasladado,
            iva_retenido=iva_retenido,
            isr_retenido=isr_retenido,
            ieps=ieps,
            moneda=moneda,
            tipo_cambio=tipo_cambio,
            metodo_pago=metodo_pago,
            forma_pago=forma_pago,
            tipo=tipo,
            regimen_emisor=meta.regimen_emisor,
            regimen_receptor=meta.regimen_receptor,
            lugar_expedicion=meta.lugar_expedicion,
            nombre_receptor=_texto(receptor, "Nombre"),
            uso_cfdi=meta.uso_cfdi,
            exportacion=meta.exportacion,
            # El XML no trae el estatus del SAT; se asume vigente solo para
            # facturas nuevas. La ingesta preserva un estatus ya consultado
            # (por ejemplo, cancelada) cuando se reimporta el mismo CFDI.
            estatus_sat=(estatus_por_uuid or {}).get(uuid, "vigente"),
            uuid_relacionado=uuid_relacionado,
            conceptos=conceptos,
            hash_xml=resultado.sha256,
        )

    if resultado.esquema is not None and resultado.esquema.disponible:
        if not resultado.esquema.valido:
            detalle = resultado.esquema.errores[:3]
            detalle += [d for d in resultado.esquema.detalle_complementos[:2]]
            texto_detalle = " | ".join(detalle or ["ver detalle"])

            if (
                resultado.esquema.nucleo_valido is False
                and resultado.esquema.nucleo_solo_catalogo
                and not resultado.esquema.complemento_invalido
            ):
                # Catálogo desactualizado, no factura inválida.
                lector.hallazgos.append(
                    Hallazgo(
                        "XML_XSD_CATALOGO",
                        "ALERTA",
                        "El XML usa una clave que no está en el catálogo local: " + texto_detalle,
                        "clave vigente en el catálogo del SAT",
                        "clave desconocida para el esquema local",
                        "sistema",
                        "actualizar esquemas con python engine/esquemas.py --forzar",
                    )
                )
            else:
                lector.hallazgos.append(
                    Hallazgo(
                        "XML_XSD",
                        "BLOQUEO",
                        "El XML no cumple el esquema oficial del SAT: " + texto_detalle,
                        "CFDI conforme al XSD",
                        "con errores de esquema",
                        "proveedor",
                        "solicitar el XML original timbrado",
                    )
                )
    elif resultado.esquema is not None:
        lector.aviso(
            "XML_XSD_NO_DISPONIBLE",
            "No se pudo validar contra el XSD oficial.",
            "esquemas del SAT descargados",
            "sin esquemas",
            "sistema",
            "correr python engine/esquemas.py",
            "INFO",
        )

    resultado.hallazgos = lector.hallazgos
    return resultado


def _validar(contenido: bytes) -> ResultadoEsquema:
    from esquemas import validar

    return validar(contenido)
