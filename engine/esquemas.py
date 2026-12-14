"""Validación contra los XSD oficiales del SAT.

Los esquemas no viven en el repositorio: se descargan una sola vez a
`engine/esquemas/` y después se usan sin red. Cada archivo queda fijado por su
SHA-256, así que si el SAT publica otra versión la validación avisa en vez de
aceptar en silencio un esquema distinto.

Si falta lxml o faltan los esquemas, la validación devuelve `disponible=False`.
Nunca devuelve "válido" sin haber comprobado: un aprobado falso aquí se convierte
en un gasto no deducible tres meses después.

    python esquemas.py            # descarga y verifica
    python esquemas.py --forzar   # vuelve a bajar aunque ya estén
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.request import urlopen

DIR_ESQUEMAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "esquemas")
MANIFIESTO = os.path.join(DIR_ESQUEMAS, "_procedencia.json")

NS_CFDI = "http://www.sat.gob.mx/cfd/4"
NS_CFDI33 = "http://www.sat.gob.mx/cfd/3"
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
NS_PAGOS20 = "http://www.sat.gob.mx/Pagos20"
NS_PAGOS10 = "http://www.sat.gob.mx/Pagos"

# nombre local: (url oficial, sha256 esperado)
ESQUEMAS: dict[str, tuple[str, str]] = {
    "cfdv40.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/4/cfdv40.xsd",
        "2489b5b535f5cbc6a6c2db6132620de1833f85372512d01deea62880e700e276",
    ),
    "catCFDI.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/catalogos/catCFDI.xsd",
        "6c58936cb77576f839a4d7915953ceaf252b9eb9319f9458fe5bb67ae2bb0bb1",
    ),
    "tdCFDI.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/tipoDatos/tdCFDI/tdCFDI.xsd",
        "b3b81fe4017b95d5477f23a32f47e8b0571683cfddfff1330508c75e02b504cd",
    ),
    "TimbreFiscalDigitalv11.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/TimbreFiscalDigital/TimbreFiscalDigitalv11.xsd",
        "fb3d061fe9914500bef8beb3ea2e8722ee8a8224fa3af63643877a64c0ea05f7",
    ),
    "Pagos20.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/Pagos/Pagos20.xsd",
        "f37dd303a490ecd1b53eff3b6498aa1be9c084afaf903908ca30e8d55c23d14a",
    ),
    "Pagos10.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/Pagos/Pagos10.xsd",
        "217bedbf1d107d20f5cb17eb6fc3b48f744b9d4c7f1e4258cc705f0eb0622d02",
    ),
    "catPagos.xsd": (
        "http://www.sat.gob.mx/sitio_internet/cfd/catalogos/Pagos/catPagos.xsd",
        "72dbaa6e3d6518ac26b1d6a03f44bf4280a4bf1e0361c926bdc714cd3db1dbd6",
    ),
}

# Complemento -> esquema. Lo que no esté aquí se reporta como no auditado.
ESQUEMA_DE_COMPLEMENTO = {
    NS_TFD: "TimbreFiscalDigitalv11.xsd",
    NS_PAGOS20: "Pagos20.xsd",
    NS_PAGOS10: "Pagos10.xsd",
}

MAX_ERRORES = 5
LARGO_MENSAJE = 200


class EsquemaNoDisponible(RuntimeError):
    """No hay esquemas: ni en disco ni descargables."""


class HuellaDistinta(RuntimeError):
    """El archivo descargado no coincide con la huella fijada."""


def ruta(nombre: str) -> str:
    return os.path.join(DIR_ESQUEMAS, nombre)


def _sha256(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _bajar(url: str) -> bytes:
    """Primero por HTTPS. El sitio del SAT todavía sirve parte por HTTP."""
    intentos = [url.replace("http://", "https://", 1), url] if url.startswith("http://") else [url]
    ultimo: Exception | None = None
    for destino in intentos:
        try:
            with urlopen(destino, timeout=45) as respuesta:
                return respuesta.read()
        except Exception as error:  # noqa: BLE001 - se reporta el último intento
            ultimo = error
    raise EsquemaNoDisponible(f"No se pudo descargar {url}: {ultimo}")


def descargar(forzar: bool = False, aceptar_cambio: bool = False) -> list[str]:
    """Trae los esquemas que falten y verifica la huella de todos."""
    os.makedirs(DIR_ESQUEMAS, exist_ok=True)
    mensajes: list[str] = []
    procedencia: dict[str, dict] = {}

    for nombre, (url, esperado) in ESQUEMAS.items():
        destino = ruta(nombre)
        datos: bytes | None = None

        if os.path.exists(destino) and not forzar:
            with open(destino, "rb") as archivo:
                datos = archivo.read()
            if _sha256(datos) == esperado:
                mensajes.append(f"ok        {nombre}")
                procedencia[nombre] = {"url": url, "sha256": _sha256(datos), "origen": "caché"}
                continue
            mensajes.append(f"cambia    {nombre}: la copia local no coincide con la huella")
            datos = None

        if datos is None:
            crudo = _bajar(url)
            if _sha256(crudo) != esperado and not aceptar_cambio:
                raise HuellaDistinta(
                    f"{nombre}: se esperaba {esperado} y llegó {_sha256(crudo)}. "
                    "El SAT actualizó el esquema. Revisa el cambio antes de aceptarlo."
                )
            with open(destino, "wb") as archivo:
                archivo.write(crudo)
            datos = crudo
            mensajes.append(f"baja      {nombre} ({len(datos)} bytes)")
            procedencia[nombre] = {
                "url": url,
                "sha256": _sha256(datos),
                "origen": "descarga",
                "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }

    with open(MANIFIESTO, "w", encoding="utf-8") as archivo:
        json.dump(procedencia, archivo, ensure_ascii=False, indent=2)

    return mensajes


def estado() -> dict[str, str]:
    """Qué esquema está en disco y si su huella cuadra."""
    salida: dict[str, str] = {}
    for nombre, (_, esperado) in ESQUEMAS.items():
        destino = ruta(nombre)
        if not os.path.exists(destino):
            salida[nombre] = "falta"
            continue
        with open(destino, "rb") as archivo:
            salida[nombre] = "ok" if _sha256(archivo.read()) == esperado else "huella distinta"
    return salida


@dataclass
class ResultadoEsquema:
    """Resultado de validar un XML contra los esquemas del SAT."""

    disponible: bool = False
    nucleo_valido: bool | None = None
    nucleo_solo_catalogo: bool = False
    errores: list[str] = field(default_factory=list)
    complementos: dict[str, str] = field(default_factory=dict)  # namespace -> válido/inválido/no auditado
    detalle_complementos: list[str] = field(default_factory=list)

    @property
    def valido(self) -> bool:
        if not self.disponible:
            return False
        if self.nucleo_valido is not True:
            return False
        return not any(valor == "inválido" for valor in self.complementos.values())

    @property
    def complemento_invalido(self) -> bool:
        return any(valor == "inválido" for valor in self.complementos.values())


# --- lxml (opcional) ----------------------------------------------------
try:
    from lxml import etree as _etree
except ImportError:  # pragma: no cover - depende del entorno
    _etree = None

_CACHE: dict[str, object] = {}


class _ResolverLocal(_etree.Resolver if _etree else object):  # type: ignore[misc]
    """Resuelve los schemaLocation del SAT contra la copia local.

    Sin esto, lxml intentaría salir a internet a media validación o, con
    `no_network`, fallaría por un import que sí tenemos en disco.
    """

    def resolve(self, url, pubid, context):  # noqa: D401, ANN001
        nombre = url.rsplit("/", 1)[-1]
        candidato = ruta(nombre)
        if os.path.exists(candidato):
            return self.resolve_filename(candidato, context)
        return None


def _compilar(nombre: str):
    """Compila un esquema una vez por proceso."""
    if nombre in _CACHE:
        return _CACHE[nombre]
    if _etree is None or not os.path.exists(ruta(nombre)):
        return None
    parser = _etree.XMLParser(no_network=True, resolve_entities=False)
    parser.resolvers.add(_ResolverLocal())
    documento = _etree.parse(ruta(nombre), parser)
    esquema = _etree.XMLSchema(documento)
    _CACHE[nombre] = esquema
    return esquema


def _errores(esquema) -> list[str]:  # noqa: ANN001
    salida: list[str] = []
    for entrada in list(esquema.error_log)[:MAX_ERRORES]:
        mensaje = " ".join(str(entrada.message).split())
        if len(mensaje) > LARGO_MENSAJE:
            # Un error de catálogo enumera las miles de claves válidas.
            mensaje = mensaje[: LARGO_MENSAJE - 1] + "…"
        salida.append(f"línea {entrada.line}: {mensaje}")
    total = len(esquema.error_log)
    if total > MAX_ERRORES:
        salida.append(f"... y {total - MAX_ERRORES} error(es) más")
    return salida


def _solo_catalogo(esquema) -> bool:  # noqa: ANN001
    """Un valor fuera de catálogo no invalida la factura, la marca para revisión.

    El SAT actualiza los catálogos con frecuencia (claves de producto, unidades,
    regímenes). Si el esquema local es más viejo que el del proveedor, la factura
    es legítima aunque no pase el XSD. Por eso esto se avisa, no se bloquea.
    """
    entradas = list(esquema.error_log)
    if not entradas:
        return False
    for entrada in entradas:
        texto = str(entrada.message)
        if "enumeration" not in texto and "not an element of the set" not in texto:
            return False
    return True


def validar(contenido: bytes) -> ResultadoEsquema:
    """Valida el comprobante y, aparte, cada complemento conocido.

    Los complementos se extraen antes de validar el comprobante porque el XSD
    del SAT los declara con `xs:any` estricto: sin quitarlos, cualquier
    complemento que no tengamos descargado marcaría el CFDI como inválido.
    """
    resultado = ResultadoEsquema()
    if _etree is None:
        resultado.errores.append("Falta lxml: no se puede validar contra los XSD oficiales.")
        return resultado

    faltantes = [nombre for nombre in ESQUEMAS if not os.path.exists(ruta(nombre))]
    if faltantes:
        resultado.errores.append(
            "Faltan esquemas: " + ", ".join(faltantes) + ". Corre: python engine/esquemas.py"
        )
        return resultado

    try:
        parser = _etree.XMLParser(no_network=True, resolve_entities=False, huge_tree=False)
        arbol = _etree.fromstring(contenido, parser)
    except _etree.XMLSyntaxError as error:
        resultado.disponible = True
        resultado.nucleo_valido = False
        resultado.errores.append(f"XML mal formado: {error}")
        return resultado

    resultado.disponible = True
    ns = arbol.tag.split("}")[0].lstrip("{") if "}" in arbol.tag else ""

    # Se apartan los complementos y se validan por separado.
    complementos: list = []
    nodo_complemento = arbol.find(f"{{{ns}}}Complemento") if ns else None
    if nodo_complemento is not None:
        for hijo in list(nodo_complemento):
            complementos.append(hijo)
            nodo_complemento.remove(hijo)

    esquema_nucleo = _compilar("cfdv40.xsd" if ns == NS_CFDI else "cfdv40.xsd")
    if esquema_nucleo is None:
        resultado.errores.append("No se pudo compilar el esquema del comprobante.")
        return resultado

    resultado.nucleo_valido = bool(esquema_nucleo.validate(arbol))
    if not resultado.nucleo_valido:
        resultado.errores.extend(_errores(esquema_nucleo))
        resultado.nucleo_solo_catalogo = _solo_catalogo(esquema_nucleo)

    for complemento in complementos:
        if "}" in complemento.tag:
            ns_comp = complemento.tag.split("}")[0].lstrip("{")
            etiqueta = complemento.tag.split("}")[1]
        else:
            continue

        archivo = ESQUEMA_DE_COMPLEMENTO.get(ns_comp)
        if archivo is None:
            resultado.complementos[etiqueta] = "no auditado"
            resultado.detalle_complementos.append(f"{etiqueta}: sin esquema local, no se valida")
            continue

        esquema_comp = _compilar(archivo)
        if esquema_comp is None:
            resultado.complementos[etiqueta] = "no auditado"
            continue

        valido = bool(esquema_comp.validate(complemento))
        resultado.complementos[etiqueta] = "válido" if valido else "inválido"
        if not valido:
            resultado.detalle_complementos.extend(
                f"{etiqueta}: {mensaje}" for mensaje in _errores(esquema_comp)
            )

    return resultado


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    forzar = "--forzar" in sys.argv
    aceptar = "--aceptar-cambio" in sys.argv

    try:
        for linea in descargar(forzar=forzar, aceptar_cambio=aceptar):
            print("  " + linea)
    except HuellaDistinta as error:
        print(f"ALTO: {error}")
        raise SystemExit(1) from error
    except EsquemaNoDisponible as error:
        print(f"ALTO: {error}")
        raise SystemExit(2) from error

    print("\nEstado de los esquemas")
    for nombre, valor in estado().items():
        print(f"  {valor:15} {nombre}")
