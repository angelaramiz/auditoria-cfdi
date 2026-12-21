"""Convierte una hoja de cálculo o un PDF en facturas auditables.

La regla que ordena todo esto: un XML timbrado es la única prueba fiscal. Un
Excel o un PDF es una copia que alguien imprimió o capturó. Sirve para trabajar
hoy, y se marca como tal para que nadie confunda una relación de Excel con un
CFDI válido.

Por eso cada factura que sale de aquí lleva `procedencia` y `confianza`, y el
motor solo recalcula la aritmética de cabecera cuando no hay conceptos: verifica
que subtotal más IVA dé el total, y lo dice, en lugar de inventar líneas.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from decimal import Decimal

from dinero import q
from dominio import Factura, Hallazgo, d
from parser_cfdi import RE_RFC, RE_UUID, MetaCFDI, ResultadoCFDI, parsear
from pdf import extraer_campos, texto_de_pdf, xml_incrustado
from tabular import ErrorMapeo, detectar_tabla, fecha as leer_fecha, leer_csv, leer_xlsx, numero

TIPOS_TEXTO = {
    "i": "I", "ingreso": "I", "factura": "I",
    "e": "E", "egreso": "E", "nota de credito": "E", "nota de crédito": "E",
    "t": "T", "traslado": "T",
    "n": "N", "nomina": "N", "nómina": "N",
    "p": "P", "pago": "P", "complemento de pago": "P",
}
ESTATUS_TEXTO = {
    "vigente": "vigente",
    "cancelada": "cancelada",
    "cancelado": "cancelada",
    "no encontrada": "no encontrada",
    "no encontrado": "no encontrada",
}
FUENTE_LEGIBLE = {
    "excel": "una hoja de cálculo",
    "csv": "un CSV",
    "pdf": "un PDF",
    "ocr": "una lectura por OCR (modelo de visión)",
}


def _decimal(campos: dict[str, str], clave: str) -> Decimal | None:
    return numero(campos.get(clave, ""))


def _rechazo(nombre: str, sha: str, codigo: str, mensaje: str, encontrado: str,
             accion: str, origen: str = "xml") -> ResultadoCFDI:
    return ResultadoCFDI(
        nombre=nombre,
        sha256=sha,
        meta=MetaCFDI(origen=origen, confianza="baja"),
        hallazgos=[
            Hallazgo(codigo, "BLOQUEO", mensaje, "documento legible", encontrado, "proveedor", accion)
        ],
    )


def _armar(
    nombre: str,
    campos: dict[str, str],
    sha: str,
    procedencia: str,
    tenant_rfc: str | None,
) -> ResultadoCFDI:
    """Traduce un diccionario de campos a dominio, sin rellenar huecos a ciegas."""
    hallazgos: list[Hallazgo] = []
    supuestos: list[str] = []

    uuid = re.sub(r"\s+", "", campos.get("uuid", "")).upper()
    if uuid and not RE_UUID.match(uuid):
        hallazgos.append(
            Hallazgo(
                "DOC_UUID_INVALIDO", "BLOQUEO",
                "El UUID encontrado no tiene forma válida; no sirve como llave.",
                "UUID de 36 caracteres", uuid[:40], "proveedor",
                "vincular con el XML del SAT o pedir el CFDI",
            )
        )
        uuid = ""

    rfc_emisor = (campos.get("rfc_emisor", "") or "").upper()
    rfc_receptor = (campos.get("rfc_receptor", "") or "").upper()
    # Régimen fiscal solo si el documento lo imprime; si no, queda vacío y no se
    # inventa (el motor no supone honorarios sin régimen ni concepto).
    regimen_emisor = re.sub(r"\D", "", campos.get("regimen_emisor", "") or "")[:3]
    regimen_receptor = re.sub(r"\D", "", campos.get("regimen_receptor", "") or "")[:3]
    for etiqueta, valor in (("emisor", rfc_emisor), ("receptor", rfc_receptor)):
        if valor and not RE_RFC.match(valor):
            hallazgos.append(
                Hallazgo(
                    "DOC_RFC_INVALIDO", "BLOQUEO",
                    f"El RFC del {etiqueta} no tiene estructura válida.",
                    "12 o 13 caracteres con estructura del SAT", valor, "proveedor",
                    "pedir corrección al proveedor",
                )
            )
    if not rfc_emisor:
        hallazgos.append(
            Hallazgo(
                "DOC_SIN_RFC_EMISOR", "BLOQUEO",
                "No se pudo leer el RFC del emisor.",
                "RFC del emisor", "vacío", "proveedor",
                "pedir el XML o una copia legible de la factura",
            )
        )
    if not rfc_receptor:
        if tenant_rfc:
            rfc_receptor = tenant_rfc
            supuestos.append("RFC del receptor")
            hallazgos.append(
                Hallazgo(
                    "DOC_RECEPTOR_SUPUESTO", "ALERTA",
                    "El documento no imprime el RFC del receptor; se tomó el de la empresa en proceso.",
                    "RFC del receptor impreso", tenant_rfc, "interno",
                    "confirmar que la factura esté a nombre de la empresa",
                )
            )
        else:
            hallazgos.append(
                Hallazgo(
                    "DOC_SIN_RFC_RECEPTOR", "BLOQUEO",
                    "No se pudo leer el RFC del receptor y no hay empresa en proceso.",
                    "RFC del receptor", "vacío", "interno",
                    "indicar la empresa con --tenant o pedir el XML",
                )
            )

    if not uuid:
        hallazgos.append(
            Hallazgo(
                "DOC_SIN_UUID", "BLOQUEO",
                "El documento no trae UUID legible: no se puede amarrar a un CFDI.",
                "UUID de 36 caracteres", "ausente", "proveedor",
                "descargar el XML del SAT y volver a cargarlo",
            )
        )

    total = _decimal(campos, "total")
    subtotal = _decimal(campos, "subtotal")
    if total is None and subtotal is None:
        return _rechazo(
            nombre, sha, "DOC_SIN_MONTO",
            "No se encontró ningún importe en el documento.",
            "sin total ni subtotal", "pedir una copia legible o el XML", procedencia,
        )
    if total is None:
        total = d("0")
        hallazgos.append(
            Hallazgo("DOC_SIN_TOTAL", "BLOQUEO", "Falta el total del documento.",
                     "importe total", "ausente", "proveedor",
                     "pedir una copia legible o el XML")
        )
    if subtotal is None:
        subtotal = d("0")
        hallazgos.append(
            Hallazgo("DOC_SIN_SUBTOTAL", "BLOQUEO", "Falta el subtotal: no se puede verificar el IVA.",
                     "subtotal", "ausente", "proveedor",
                     "pedir una copia legible o el XML")
        )

    ieps = _decimal(campos, "ieps") or d("0")
    iva_retenido = _decimal(campos, "iva_retenido") or d("0")
    isr_retenido = _decimal(campos, "isr_retenido") or d("0")
    descuento = _decimal(campos, "descuento") or d("0")

    iva = _decimal(campos, "iva")
    if iva is None:
        implicado = total - subtotal + iva_retenido + isr_retenido - ieps
        if subtotal > 0 and implicado > 0:
            iva = q(implicado)
            supuestos.append("IVA derivado del total")
            hallazgos.append(
                Hallazgo(
                    "DOC_IVA_DERIVADO", "INFO",
                    "El documento no imprime el IVA; se obtuvo de la diferencia entre total y subtotal.",
                    "IVA impreso", f"${iva:,.2f} derivado", "sistema",
                    "confirmar la tasa contra el XML",
                )
            )
        else:
            iva = d("0")
            supuestos.append("IVA trasladado en cero")

    fecha = leer_fecha(campos.get("fecha", ""))
    if fecha is None:
        fecha = date(1970, 1, 1)
        hallazgos.append(
            Hallazgo("DOC_SIN_FECHA", "BLOQUEO", "No se pudo leer la fecha de emisión.",
                     "fecha de emisión", "ausente", "proveedor",
                     "pedir una copia legible o el XML")
        )
    elif fecha > date.today():
        hallazgos.append(
            Hallazgo("DOC_FECHA_FUTURA", "BLOQUEO", "La fecha leída está en el futuro.",
                     "fecha de hoy o anterior", str(fecha), "proveedor",
                     "revisar la fecha del documento")
        )

    moneda = (campos.get("moneda") or "").upper()
    if not moneda:
        moneda = "MXN"
        supuestos.append("moneda MXN")

    tipo_cambio = _decimal(campos, "tipo_cambio") or d("1")

    metodo = (campos.get("metodo_pago") or "").upper()
    if metodo not in ("PUE", "PPD"):
        metodo = "PUE"
        supuestos.append("método de pago PUE")

    forma = re.sub(r"\D", "", campos.get("forma_pago", "") or "")
    if len(forma) != 2:
        forma = "99"
        supuestos.append("forma de pago 99 (por definir)")

    tipo = TIPOS_TEXTO.get((campos.get("tipo") or "").strip().lower(), "")
    if not tipo:
        tipo = "I"
        supuestos.append("tipo ingreso")

    estatus = ESTATUS_TEXTO.get((campos.get("estatus") or "").strip().lower(), "vigente")
    if not campos.get("estatus"):
        hallazgos.append(
            Hallazgo(
                "DOC_ESTATUS_NO_VERIFICADO", "ALERTA",
                "El estatus no se comprobó contra el SAT: en el documento viene como vigente por omisión.",
                "estatus verificado", "sin verificar", "sistema",
                "consultar la vigencia en el SAT",
            )
        )

    confianza = "baja"
    if uuid and total > 0 and subtotal > 0 and rfc_emisor and fecha.year > 1970:
        confianza = "alta"
    elif uuid and total > 0:
        confianza = "media"

    if supuestos:
        hallazgos.append(
            Hallazgo(
                "DOC_CAMPOS_SUPUESTOS", "INFO",
                "Campos que el documento no traía y se asumieron: " + ", ".join(supuestos) + ".",
                "dato explícito", "supuesto", "sistema",
                "confirmar antes de contabilizar" if "forma de pago 99 (por definir)" in supuestos else "",
            )
        )

    if confianza == "baja":
        hallazgos.append(
            Hallazgo(
                "DOC_CONFIANZA_BAJA", "ALERTA",
                "Lectura incompleta: faltan datos clave del documento.",
                "UUID, importes y RFC legibles", "lectura parcial", "proveedor",
                "pedir el XML timbrado",
            )
        )

    hallazgos.extend(
        [
            Hallazgo(
                "DOC_SIN_TIMBRE", "ALERTA",
                f"Los datos vienen de {FUENTE_LEGIBLE.get(procedencia, procedencia)}: "
                "no hay timbre fiscal que confirme el documento.",
                "XML timbrado", procedencia, "proveedor",
                "vincular con el XML del SAT para cerrar la auditoría",
            ),
            Hallazgo(
                "DOC_SIN_DESGLOSE", "ALERTA",
                "No hay conceptos: se verifica la aritmética de cabecera, no el detalle por línea.",
                "conceptos del CFDI", "sin desglose", "proveedor",
                "pedir el XML para auditar conceptos e impuestos",
            ),
        ]
    )

    factura = Factura(
        uuid=uuid,
        rfc_emisor=rfc_emisor,
        nombre_emisor=" ".join((campos.get("nombre_emisor") or "").split())[:120],
        rfc_receptor=rfc_receptor,
        fecha=fecha,
        sub_total=subtotal,
        descuento=descuento,
        total=total,
        iva_trasladado=iva,
        iva_retenido=iva_retenido,
        isr_retenido=isr_retenido,
        ieps=ieps,
        moneda=moneda,
        tipo_cambio=tipo_cambio,
        metodo_pago=metodo,
        forma_pago=forma,
        tipo=tipo,
        regimen_emisor=regimen_emisor,
        regimen_receptor=regimen_receptor,
        estatus_sat=estatus,
        conceptos=[],
        hash_xml=sha,
        procedencia=procedencia,
        confianza=confianza,
    )

    meta = MetaCFDI(
        tipo=tipo,
        uuid=uuid,
        rfc_emisor=rfc_emisor,
        nombre_emisor=factura.nombre_emisor,
        rfc_receptor=rfc_receptor,
        timbrado=False,
        origen=procedencia,
        confianza=confianza,
    )
    return ResultadoCFDI(nombre=nombre, sha256=sha, factura=factura, meta=meta, hallazgos=hallazgos)


def _desde_tabla(
    nombre: str,
    contenido: bytes,
    clase: str,
    tenant_rfc: str | None,
    mapeo: object | None = None,
) -> list[ResultadoCFDI]:
    sha_archivo = hashlib.sha256(contenido).hexdigest()
    origen_tabla = "csv" if clase == "csv" else "excel"
    try:
        hojas = leer_xlsx(contenido) if clase == "excel" else [leer_csv(contenido)]
    except (ValueError, KeyError) as error:
        return [_rechazo(nombre, sha_archivo, "DOC_NO_LEGIBLE",
                         "No se pudo abrir la hoja de cálculo.", str(error),
                         "guardar como .xlsx o CSV y volver a cargar",
                         origen_tabla)]

    try:
        tabla = detectar_tabla(hojas, mapeo=mapeo)
    except ErrorMapeo as error:
        return [_rechazo(
            nombre, sha_archivo, "DOC_MAPEO_NO_COINCIDE",
            "La plantilla de mapeo no coincide con el archivo.",
            str(error)[:500],
            "revisar la plantilla de columnas o el archivo",
            origen_tabla,
        )]
    if tabla is None:
        return [_rechazo(
            nombre, sha_archivo, "DOC_SIN_CABECERA",
            "No se reconoció una fila de encabezados con UUID, RFC, subtotal o total.",
            "hojas: " + ", ".join(hoja.nombre for hoja in hojas),
            "renombrar las columnas como UUID, RFC emisor, Subtotal, IVA, Total o aplicar una plantilla de mapeo",
            origen_tabla,
        )]

    salida: list[ResultadoCFDI] = []
    for numero_fila, campos in zip(tabla.numeros, tabla.filas):
        firma = hashlib.sha256(
            f"{sha_archivo}|{numero_fila}|{json.dumps(campos, sort_keys=True, ensure_ascii=False)}".encode()
        ).hexdigest()
        resultado = _armar(
            f"{nombre} [{tabla.hoja} fila {numero_fila}]",
            campos,
            firma,
            origen_tabla,
            tenant_rfc,
        )
        if mapeo is not None:
            resultado.hallazgos.append(
                Hallazgo(
                    "DOC_MAPEO_APLICADO", "INFO",
                    "Las columnas se leyeron con la plantilla de mapeo de la empresa.",
                    "columnas de la plantilla",
                    f"hoja {tabla.hoja}, fila de cabecera {tabla.fila_cabecera}",
                    "sistema", "",
                )
            )
        salida.append(resultado)
    return salida


def _desde_pdf(nombre: str, contenido: bytes, tenant_rfc: str | None) -> list[ResultadoCFDI]:
    sha = hashlib.sha256(contenido).hexdigest()

    incrustado = xml_incrustado(contenido)
    if incrustado:
        resultado = parsear(incrustado, nombre=nombre, tenant_rfc=tenant_rfc)
        if resultado.factura is not None or resultado.complementos:
            resultado.hallazgos.append(
                Hallazgo(
                    "DOC_XML_INCRUSTADO", "INFO",
                    "El PDF trae el CFDI como archivo incrustado: se auditó el XML original.",
                    "XML del SAT", "XML incrustado en el PDF", "sistema", "",
                )
            )
            return [resultado]

    texto = texto_de_pdf(contenido)
    if len(texto.strip()) < 40:
        return [_rechazo(
            nombre, sha, "PDF_SIN_TEXTO",
            "El PDF no tiene capa de texto: parece un escaneo o una foto.",
            f"{len(texto.strip())} caracteres legibles",
            "pedir el XML del SAT o pasar el PDF por OCR antes de cargarlo", "pdf",
        )]

    extraccion = extraer_campos(texto, tenant_rfc)
    resultado = _armar(nombre, extraccion.campos, sha, "pdf", tenant_rfc)
    if extraccion.faltantes and resultado.factura is not None:
        resultado.hallazgos.append(
            Hallazgo(
                "DOC_CAMPOS_FALTANTES", "INFO",
                "No se encontraron en el texto: " + ", ".join(extraccion.faltantes) + ".",
                "todos los campos de cabecera", "algunos ausentes", "proveedor",
                "confirmar a mano o pedir el XML",
            )
        )
    return [resultado]


def leer(
    nombre: str,
    contenido: bytes,
    clase: str,
    tenant_rfc: str | None = None,
    *,
    mapeo: object | None = None,
) -> list[ResultadoCFDI]:
    """Entrada única para PDF, Excel y CSV. Nunca lanza por datos del archivo."""
    try:
        if clase == "pdf":
            return _desde_pdf(nombre, contenido, tenant_rfc)
        return _desde_tabla(nombre, contenido, clase, tenant_rfc, mapeo=mapeo)
    except Exception as error:  # el fiscalista no merece un stack trace
        return [_rechazo(
            nombre, hashlib.sha256(contenido).hexdigest(), "DOC_ERROR_LECTURA",
            "El documento no se pudo interpretar.", f"{type(error).__name__}: {error}",
            "revisar el archivo o convertirlo a XML", clase,
        )]


# --- piezas reutilizables por otros lectores (OCR) -----------------------
def armar(
    nombre: str,
    campos: dict[str, str],
    sha: str,
    procedencia: str,
    tenant_rfc: str | None = None,
) -> ResultadoCFDI:
    """Arma una factura desde campos sueltos.

    Público para que un lector externo, como el de visión, produzca el mismo
    resultado que el camino de PDF: mismas validaciones y mismos hallazgos.
    """
    return _armar(nombre, campos, sha, procedencia, tenant_rfc)


def rechazo(
    nombre: str,
    sha: str,
    codigo: str,
    mensaje: str,
    encontrado: str,
    accion: str,
    origen: str = "xml",
) -> ResultadoCFDI:
    """Documento que no se pudo leer, con el motivo a la vista."""
    return _rechazo(nombre, sha, codigo, mensaje, encontrado, accion, origen)
