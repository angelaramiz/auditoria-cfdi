"""Carga de lotes de CFDI: carpeta, archivo suelto o ZIP de la descarga masiva.

El SAT entrega los comprobantes en ZIP con nombres que no dicen nada. Un lote
real trae duplicados, sustituciones, archivos de otro contribuyente y basura de
correo. Este módulo los separa antes de que lleguen al motor.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field

from dominio import Contexto, Hallazgo
from parser_cfdi import MAXIMO_XML, ResultadoCFDI, parsear

MAXIMO_ARCHIVOS = 5000
MAXIMO_LOTE = 500 * 1024 * 1024  # 500 MB descomprimidos por lote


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
def _es_xml(nombre: str) -> bool:
    return nombre.lower().endswith(".xml")


def _entradas(ruta: str, omitidos: list[str]):
    """Genera (nombre, bytes) desde una carpeta, un XML o un ZIP."""
    total = 0

    if os.path.isdir(ruta):
        for raiz, _, archivos in os.walk(ruta):
            for archivo in sorted(archivos):
                completa = os.path.join(raiz, archivo)
                relativa = os.path.relpath(completa, ruta)
                if not _es_xml(archivo):
                    omitidos.append(f"{relativa}: no es XML")
                    continue
                if os.path.getsize(completa) > MAXIMO_XML:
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
                if not _es_xml(nombre):
                    omitidos.append(f"{nombre}: no es XML")
                    continue
                if info.file_size > MAXIMO_XML:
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
def _depurar(resultados: list[ResultadoCFDI]) -> None:
    """Marca duplicados y sustituciones. El original manda, salvo timbre nuevo.

    Un mismo UUID con dos archivos distintos es el caso normal de una
    sustitución: el proveedor cancela y reemite. Se queda el timbre más
    reciente; el anterior se marca para que quede rastro, no se borra.
    """
    por_uuid: dict[str, list[ResultadoCFDI]] = {}
    for resultado in resultados:
        if resultado.factura is None or not resultado.factura.uuid:
            continue
        por_uuid.setdefault(resultado.factura.uuid, []).append(resultado)

    for uuid, grupo in por_uuid.items():
        if len(grupo) < 2:
            continue

        hashes = {r.sha256 for r in grupo}
        if len(hashes) == 1:
            for repetido in grupo[1:]:
                repetido.descartado = "duplicado exacto"
                repetido.hallazgos.append(
                    Hallazgo(
                        "XML_DUPLICADO",
                        "ALERTA",
                        "El archivo es idéntico a otro del lote; se cuenta una sola vez.",
                        "un archivo por UUID",
                        f"{len(grupo)} copias",
                        "sistema",
                        "ninguna, se descarta la copia",
                    )
                )
            continue

        grupo.sort(key=lambda r: (r.meta.fecha_timbrado or "", r.factura.fecha.isoformat()), reverse=True)
        vigente = grupo[0]
        for anterior in grupo[1:]:
            anterior.descartado = f"superado por {vigente.nombre}"
            distinto = abs(anterior.factura.total - vigente.factura.total) > 0 or (
                anterior.factura.rfc_emisor != vigente.factura.rfc_emisor
            )
            anterior.hallazgos.append(
                Hallazgo(
                    "XML_SUSTITUCION" if not distinto else "XML_DUPLICADO_DISTINTO",
                    "ALERTA" if not distinto else "BLOQUEO",
                    (
                        f"El UUID ya viene en {vigente.nombre} con otro contenido. "
                        "Se conserva el timbre más reciente."
                    ),
                    f"timbre más reciente ({vigente.nombre})",
                    f"{anterior.nombre} por ${anterior.factura.total:,.2f}",
                    "proveedor",
                    "confirmar que la sustitución esté relacionada y cancelada la anterior",
                )
            )


# --- entrada pública ----------------------------------------------------
def cargar(
    ruta: str,
    *,
    tenant_rfc: str | None = None,
    estatus_por_uuid: dict[str, str] | None = None,
    validar_esquema: bool = True,
) -> Lote:
    lote = Lote(origen=ruta)
    for nombre, contenido in _entradas(ruta, lote.omitidos):
        lote.resultados.append(
            parsear(
                contenido,
                nombre=nombre,
                tenant_rfc=tenant_rfc,
                estatus_por_uuid=estatus_por_uuid,
                validar_esquema=validar_esquema,
            )
        )
        if len(lote.resultados) >= MAXIMO_ARCHIVOS:
            lote.omitidos.append(f"lote truncado en {MAXIMO_ARCHIVOS} archivos")
            break

    _depurar(lote.resultados)
    return lote
