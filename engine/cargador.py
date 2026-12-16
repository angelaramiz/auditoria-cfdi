"""Carga de lotes de CFDI: carpeta, archivo suelto o ZIP de la descarga masiva.

El SAT entrega los comprobantes en ZIP con nombres que no dicen nada. Un lote
real trae duplicados, sustituciones, archivos de otro contribuyente y basura de
correo. Este módulo los separa antes de que lleguen al motor.
"""

from __future__ import annotations

import io
import os
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal

from dominio import Contexto, Hallazgo
from lector import leer as leer_documento
from parser_cfdi import MAXIMO_XML, ResultadoCFDI, parsear

MAXIMO_ARCHIVOS = 5000
MAXIMO_LOTE = 500 * 1024 * 1024  # 500 MB descomprimidos por lote
MAXIMO_DOCUMENTO = 60 * 1024 * 1024  # 60 MB por PDF u hoja de cálculo

EXT_XML = {".xml"}
EXT_PDF = {".pdf"}
EXT_HOJA = {".xlsx", ".xlsm", ".csv", ".tsv"}
EXT_IMAGEN = {".jpg", ".jpeg", ".png", ".webp"}
EXT_NO_SOPORTADA = {".xls"}
EXT_AUXILIAR = {".json", ".md", ".yml", ".yaml", ".ini", ".log", ".toml"}


@dataclass
class Lote:
    origen: str
    resultados: list[ResultadoCFDI] = field(default_factory=list)
    omitidos: list[str] = field(default_factory=list)

    def contar(self, estado: str) -> int:
        return sum(1 for r in self.resultados if r.estado == estado)

    @property
    def resumen(self) -> dict[str, int]:
        return {
            "archivos": len(self.resultados),
            "aceptados": self.contar("ACEPTADO"),
            "observados": self.contar("OBSERVADO"),
            "bloqueados": self.contar("BLOQUEADO"),
            "rechazados": self.contar("RECHAZADO"),
            "descartados": sum(1 for r in self.resultados if r.descartado),
            "omitidos": len(self.omitidos),
        }

    def contexto(self) -> Contexto:
        """Arma el contexto que consume la cadena de puertas.

        Un complemento de pago es un CFDI tipo P: no tiene factura propia, pero
        sus documentos relacionados sí alimentan la validación de las facturas
        padre. Por eso se recogen aparte y no se descartan con el filtro.
        """
        ctx = Contexto()
        for resultado in self.resultados:
            if resultado.descartado:
                continue
            if resultado.factura is not None and resultado.factura.uuid:
                ctx.facturas_por_uuid[resultado.factura.uuid] = resultado.factura
            ctx.complementos.extend(resultado.complementos)
        return ctx


# --- lectura de entradas ------------------------------------------------
def _extension(nombre: str) -> str:
    return os.path.splitext(nombre)[1].lower()


def _clase(nombre: str, datos: bytes) -> str:
    """Decide qué es un archivo por su contenido, no por su nombre.

    Un XML renombrado a .txt sigue siendo XML, y un .xlsx es un ZIP: si se
    confiara solo en la extensión, el lote de un cliente se rompe en silencio.
    """
    if datos[:5] == b"%PDF-":
        return "pdf"

    if _es_imagen(datos):
        return "imagen"

    if datos[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(datos)) as paquete:
                if "xl/workbook.xml" in paquete.namelist():
                    return "excel"
        except zipfile.BadZipFile:
            pass

    inicio = datos.lstrip(b"\xef\xbb\xbf \r\n\t")[:400]
    if inicio.startswith(b"<?xml") or b"<cfdi:Comprobante" in inicio or b"<Comprobante" in inicio:
        return "xml"

    if _extension(nombre) in (".csv", ".tsv"):
        return "csv"
    return "desconocido"


def clasificar(nombre: str, datos: bytes) -> str:
    """Clase de un archivo según su contenido: xml, pdf, excel, csv, imagen o desconocido."""
    return _clase(nombre, datos)


def _es_imagen(datos: bytes) -> bool:
    """Una foto de factura llega como JPG, PNG o WEBP, y se lee con modelo."""
    if datos[:3] == b"\xff\xd8\xff":
        return True
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    return datos[:4] == b"RIFF" and datos[8:12] == b"WEBP"


def _parece_documento(cabecera: bytes) -> bool:
    """Mira los primeros bytes para no descartar un archivo con nombre engañoso."""
    inicio = cabecera.lstrip(b"\xef\xbb\xbf \r\n\t")
    return (
        inicio.startswith(b"%PDF-")
        or inicio.startswith(b"PK")
        or inicio.startswith(b"<?xml")
        or b"<cfdi:Comprobante" in inicio
        or b"<Comprobante" in inicio
        or _es_imagen(cabecera)
    )


def _entradas(ruta: str, omitidos: list[str]):
    """Genera (nombre, bytes) desde una carpeta, un XML o un ZIP."""
    total = 0

    if os.path.isdir(ruta):
        for raiz, _, archivos in os.walk(ruta):
            for archivo in sorted(archivos):
                completa = os.path.join(raiz, archivo)
                relativa = os.path.relpath(completa, ruta)
                extension = _extension(archivo)

                if extension in EXT_AUXILIAR or archivo.startswith("."):
                    continue
                if extension in EXT_NO_SOPORTADA:
                    omitidos.append(f"{relativa}: Excel 97-2003 no soportado, guardar como .xlsx")
                    continue
                if extension not in EXT_XML | EXT_PDF | EXT_HOJA | EXT_IMAGEN:
                    with open(completa, "rb") as manejador:
                        if not _parece_documento(manejador.read(512)):
                            omitidos.append(f"{relativa}: no es XML, PDF, hoja de cálculo ni imagen")
                            continue

                limite = MAXIMO_XML if extension in EXT_XML else MAXIMO_DOCUMENTO
                if os.path.getsize(completa) > limite:
                    omitidos.append(f"{relativa}: supera el tamaño máximo")
                    continue
                if total > MAXIMO_LOTE:
                    omitidos.append("lote truncado: se alcanzó el máximo de 500 MB")
                    return
                with open(completa, "rb") as manejador:
                    datos = manejador.read()
                total += len(datos)
                yield relativa, datos
        return

    if not os.path.exists(ruta):
        omitidos.append(f"{ruta}: no existe")
        return

    extension = _extension(ruta)
    if extension in EXT_HOJA | EXT_PDF | EXT_IMAGEN:
        # Un .xlsx también es un ZIP por dentro: si llegó como archivo suelto
        # es el documento completo, no un lote que haya que desempacar.
        if os.path.getsize(ruta) > MAXIMO_DOCUMENTO:
            omitidos.append(f"{os.path.basename(ruta)}: supera el tamaño máximo")
            return
        with open(ruta, "rb") as manejador:
            yield os.path.basename(ruta), manejador.read()
        return

    if zipfile.is_zipfile(ruta):
        with zipfile.ZipFile(ruta) as paquete:
            for info in paquete.infolist():
                if info.is_dir():
                    continue
                nombre = info.filename
                partes = nombre.replace("\\", "/").split("/")
                if nombre.startswith(("/", "\\")) or ".." in partes:
                    omitidos.append(f"{nombre}: ruta fuera del paquete, se ignora")
                    continue
                extension = _extension(nombre)
                if extension in EXT_AUXILIAR:
                    continue
                if extension in EXT_NO_SOPORTADA:
                    omitidos.append(f"{nombre}: Excel 97-2003 no soportado, guardar como .xlsx")
                    continue
                if extension not in EXT_XML | EXT_PDF | EXT_HOJA | EXT_IMAGEN:
                    with paquete.open(info) as manejador:
                        if not _parece_documento(manejador.read(512)):
                            omitidos.append(f"{nombre}: no es XML, PDF, hoja de cálculo ni imagen")
                            continue
                limite = MAXIMO_XML if extension in EXT_XML else MAXIMO_DOCUMENTO
                if info.file_size > limite:
                    omitidos.append(f"{nombre}: supera el tamaño máximo")
                    continue
                if len(omitidos) > MAXIMO_ARCHIVOS * 2:
                    omitidos.append("lote truncado: demasiados archivos")
                    return
                total += info.file_size
                if total > MAXIMO_LOTE:
                    omitidos.append("lote truncado: se alcanzó el máximo de 500 MB")
                    return
                yield nombre, paquete.read(info)
        return

    with open(ruta, "rb") as manejador:
        yield os.path.basename(ruta), manejador.read()


# --- duplicados y sustituciones ----------------------------------------
def _confirmar_con_xml(resultados: list[ResultadoCFDI]) -> None:
    """Si el mismo UUID viene en XML y en PDF/Excel, manda el XML.

    El documento se conserva como rastro, no se audita dos veces. Y si los dos
    totales no coinciden, eso sí es un hallazgo: alguien capturó mal, o el PDF
    es de otra versión de la factura.
    """
    xml_por_uuid: dict[str, ResultadoCFDI] = {}
    for resultado in resultados:
        factura = resultado.factura
        if not factura or not factura.uuid or resultado.descartado:
            continue
        if resultado.meta.origen != "xml":
            continue
        actual = xml_por_uuid.get(factura.uuid)
        if actual is None or (resultado.meta.fecha_timbrado or "") > (actual.meta.fecha_timbrado or ""):
            xml_por_uuid[factura.uuid] = resultado

    for resultado in resultados:
        factura = resultado.factura
        if not factura or not factura.uuid or resultado.descartado:
            continue
        if resultado.meta.origen == "xml":
            continue
        referencia = xml_por_uuid.get(factura.uuid)
        if referencia is None:
            continue

        resultado.descartado = f"confirmado por {referencia.nombre}"
        diferencia = abs(factura.total - referencia.factura.total)
        if diferencia > Decimal("0.01"):
            resultado.hallazgos.append(
                Hallazgo(
                    "DOC_TOTAL_DISTINTO_XML", "BLOQUEO",
                    "El documento y su XML no coinciden en el total.",
                    f"${referencia.factura.total:,.2f}",
                    f"${factura.total:,.2f}",
                    "interno",
                    "corregir la captura o confirmar qué versión está vigente",
                )
            )
        else:
            resultado.hallazgos.append(
                Hallazgo(
                    "DOC_CONFIRMADO_POR_XML", "INFO",
                    f"El documento coincide con {referencia.nombre}; se audita el XML.",
                    "XML", "coincide", "sistema", "",
                )
            )


def _depurar(resultados: list[ResultadoCFDI]) -> None:
    """Deja un registro por UUID y conserva el rastro de los demás.

    Orden de autoridad: XML timbrado, luego PDF, luego Excel, luego CSV. Un
    mismo UUID con dos XML distintos es una sustitución: se queda el timbre más
    reciente. Nada se borra; se marca como descartado para que el fiscalista
    vea qué llegó y qué se usó.
    """
    _confirmar_con_xml(resultados)

    por_uuid: dict[str, list[ResultadoCFDI]] = {}
    for resultado in resultados:
        if resultado.factura is None or not resultado.factura.uuid or resultado.descartado:
            continue
        por_uuid.setdefault(resultado.factura.uuid, []).append(resultado)

    for _, grupo in por_uuid.items():
        if len(grupo) < 2:
            continue

        xmls = [r for r in grupo if r.meta.origen == "xml"]
        if xmls:
            xmls.sort(
                key=lambda r: (r.meta.fecha_timbrado or "", r.factura.fecha.isoformat()),
                reverse=True,
            )
            vigente = xmls[0]
            for anterior in xmls[1:]:
                identico = anterior.sha256 == vigente.sha256
                distinto = abs(anterior.factura.total - vigente.factura.total) > 0 or (
                    anterior.factura.rfc_emisor != vigente.factura.rfc_emisor
                )
                if identico:
                    codigo, gravedad = "XML_DUPLICADO", "ALERTA"
                elif distinto:
                    codigo, gravedad = "XML_DUPLICADO_DISTINTO", "BLOQUEO"
                else:
                    codigo, gravedad = "XML_SUSTITUCION", "ALERTA"

                anterior.descartado = "duplicado exacto" if identico else f"superado por {vigente.nombre}"
                anterior.hallazgos.append(
                    Hallazgo(
                        codigo,
                        gravedad,
                        (
                            "El archivo es idéntico a otro del lote; se cuenta una sola vez."
                            if identico
                            else "El UUID ya viene con otro contenido; se conserva el timbre más reciente."
                        ),
                        "un registro por UUID",
                        f"{anterior.nombre} por ${anterior.factura.total:,.2f}",
                        "sistema" if identico else "proveedor",
                        "ninguna, se descarta la copia" if identico
                        else "confirmar que la sustitución esté relacionada y cancelada la anterior",
                    )
                )
            for documento in grupo:
                if documento.meta.origen == "xml":
                    continue
                documento.descartado = f"mismo CFDI que {vigente.nombre}"
                documento.hallazgos.append(
                    Hallazgo(
                        "DOC_DUPLICADO_XML", "INFO",
                        "El documento repite un CFDI que ya vino en XML; se audita el XML.",
                        "un registro por UUID", f"{documento.nombre} ({documento.meta.origen})",
                        "sistema", "",
                    )
                )
            continue

        prioridad = {"pdf": 0, "excel": 1, "csv": 2, "ocr": 3}
        grupo.sort(key=lambda r: (prioridad.get(r.meta.origen, 9), r.nombre))
        vigente = grupo[0]
        for otro in grupo[1:]:
            otro.descartado = f"mismo comprobante que {vigente.nombre}"
            diferencia = abs(otro.factura.total - vigente.factura.total)
            otro.hallazgos.append(
                Hallazgo(
                    "DOC_TOTAL_DISTINTO" if diferencia > Decimal("0.01") else "DOC_DUPLICADO",
                    "BLOQUEO" if diferencia > Decimal("0.01") else "INFO",
                    (
                        "Dos copias del mismo UUID traen totales distintos: una está mal capturada."
                        if diferencia > Decimal("0.01")
                        else "El mismo UUID ya viene en otro formato; se conserva uno para no contarlo dos veces."
                    ),
                    f"${vigente.factura.total:,.2f}",
                    f"${otro.factura.total:,.2f}",
                    "interno",
                    "confirmar cuál copia es la buena",
                )
            )


# --- entrada pública ----------------------------------------------------
def cargar(
    ruta: str,
    *,
    tenant_rfc: str | None = None,
    estatus_por_uuid: dict[str, str] | None = None,
    validar_esquema: bool = True,
    usar_ia: bool = False,
    mapeo: object | None = None,
) -> Lote:
    """Carga un lote.

    `usar_ia` está apagado por omisión a propósito: mandar una factura a un
    proveedor externo es una decisión del usuario, no un efecto de cargar una
    carpeta. Con la bandera encendida, sólo los PDF escaneados y las imágenes
    llegan al modelo; el XML y el PDF con texto nunca.

    `mapeo` es una plantilla de columnas guardada por empresa para Excel/CSV.
    """
    lote = Lote(origen=ruta)
    for nombre, contenido in _entradas(ruta, lote.omitidos):
        clase = _clase(nombre, contenido)
        if clase == "xml":
            lote.resultados.append(
                parsear(
                    contenido,
                    nombre=nombre,
                    tenant_rfc=tenant_rfc,
                    estatus_por_uuid=estatus_por_uuid,
                    validar_esquema=validar_esquema,
                )
            )
        elif clase in ("pdf", "excel", "csv", "imagen"):
            lote.resultados.extend(
                leer_documento(nombre, contenido, clase, tenant_rfc, permitir_ia=usar_ia, mapeo=mapeo)
            )
        else:
            lote.omitidos.append(f"{nombre}: formato no reconocido")
            continue

        if len(lote.resultados) >= MAXIMO_ARCHIVOS:
            lote.omitidos.append(f"lote truncado en {MAXIMO_ARCHIVOS} archivos")
            break

    _depurar(lote.resultados)
    return lote
