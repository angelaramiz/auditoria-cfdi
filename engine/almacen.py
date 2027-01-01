"""Almacén de archivos originales por empresa.

Cada archivo tiene una clave relativa ``<empresa>/<trabajo>/<nombre-seguro>``,
que es lo que guarda la base. El resto del sistema sólo usa las funciones de
este módulo; dónde quedan los bytes lo decide un ``Deposito``:

* ``local`` (por omisión): disco, bajo ``AUDITORIA_ARCHIVOS``.
* ``s3``: un bucket privado con protocolo S3, como Supabase Storage
  (``almacen_s3.py``). Otro servicio se agrega con una clase que cumpla
  ``Deposito`` y su entrada en ``_DEPOSITOS``.

``AUDITORIA_ALMACEN`` elige el depósito. Un valor desconocido es un error: nunca
se guarda en disco en silencio cuando se pidió otra cosa.

Un original que falta no es lo mismo que uno que nunca existió: quien lee debe
distinguir ``ArchivoAusente`` y ``ArchivoAlterado`` y decirlo.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Protocol


class ErrorAlmacen(OSError):
    """El almacén no está disponible o está mal configurado."""


class ArchivoAusente(FileNotFoundError):
    """La base registra el archivo, pero sus bytes ya no están en el almacén."""


class ArchivoAlterado(ValueError):
    """El archivo está, pero su huella no es la que se registró al recibirlo."""


class Deposito(Protocol):
    """Lo mínimo que debe cumplir un lugar donde guardar los originales."""

    def escribir(self, clave: str, datos: bytes) -> None: ...

    def leer(self, clave: str) -> bytes:
        """Devuelve los bytes o lanza ``ArchivoAusente``."""
        ...


def _base() -> Path:
    return Path(os.environ.get("AUDITORIA_ARCHIVOS", str(Path(__file__).resolve().parent.parent / "datos" / "archivos")))


def maximo_bytes() -> int:
    """Tope por archivo: el configurado o el del almacén externo, el que sea menor."""
    try:
        megas = int(os.environ.get("AUDITORIA_MAX_ARCHIVO_MB", "200"))
    except ValueError:
        megas = 200
    limite = max(1, min(megas, 2048)) * 1024 * 1024
    if es_externo():
        import almacen_s3

        limite = min(limite, almacen_s3.tope_bytes())
    return limite


def texto_maximo() -> str:
    return f"El archivo supera el máximo de {maximo_bytes() // (1024 * 1024)} MB."


def clave_valida(clave: str) -> None:
    partes = str(clave).split("/")
    if "\\" in clave or any(p in ("", ".", "..") for p in partes):
        raise ValueError("La ruta del archivo queda fuera del almacén.")


def nombre_seguro(nombre: str) -> str:
    original = os.path.basename((nombre or "archivo").replace("\\", "/"))
    original = unicodedata.normalize("NFKD", original).encode("ascii", "ignore").decode("ascii")
    limpio = re.sub(r"[^A-Za-z0-9._-]+", "_", original).strip("._") or "archivo"
    return limpio[:120]


class DepositoLocal:
    """Disco del servidor. Si el disco es efímero, los originales también."""

    def _ruta(self, clave: str) -> Path:
        raiz = _base().resolve()
        destino = (raiz / clave).resolve()
        if raiz not in destino.parents:
            raise ValueError("La ruta del archivo queda fuera del almacén.")
        return destino

    def escribir(self, clave: str, datos: bytes) -> None:
        destino = self._ruta(clave)
        destino.parent.mkdir(parents=True, exist_ok=True)
        # Se escribe aparte y se cambia de nombre: un corte a la mitad no deja
        # un original incompleto.
        descriptor, temporal = tempfile.mkstemp(prefix=".parcial-", dir=destino.parent)
        try:
            with os.fdopen(descriptor, "wb") as salida:
                salida.write(datos)
            os.replace(temporal, destino)
        except BaseException:
            Path(temporal).unlink(missing_ok=True)
            raise

    def leer(self, clave: str) -> bytes:
        try:
            return self._ruta(clave).read_bytes()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as error:
            raise ArchivoAusente(texto_ausente(clave)) from error


def _deposito_s3() -> Deposito:
    import almacen_s3

    return almacen_s3.DepositoS3()


_DEPOSITOS = {"local": DepositoLocal, "s3": _deposito_s3}


def _nombre_deposito() -> str:
    return (os.environ.get("AUDITORIA_ALMACEN") or "local").strip().lower()


def es_externo() -> bool:
    return _nombre_deposito() == "s3"


def deposito_externo():
    """El depósito externo configurado, para comprobarlo o llenarlo."""
    return _deposito_s3()


def carpeta_local() -> Path:
    return _base()


def comprobar_configuracion() -> None:
    """Lanza ``ErrorAlmacen`` si el almacén elegido no existe o le faltan datos."""
    _deposito()


def _deposito() -> Deposito:
    _avisar_actividad()
    nombre = _nombre_deposito()
    if nombre not in _DEPOSITOS:
        raise ErrorAlmacen(
            f"AUDITORIA_ALMACEN no admite «{nombre}»; opciones: {', '.join(sorted(_DEPOSITOS))}."
        )
    return _DEPOSITOS[nombre]()


_actividad = threading.local()


def al_usar(aviso: Callable[[], None] | None) -> None:
    """Registra para este hilo un aviso por cada uso del almacén.

    El worker lo usa para dar señales de vida mientras guarda un lote por red.
    """
    _actividad.aviso = aviso


def _avisar_actividad() -> None:
    aviso = getattr(_actividad, "aviso", None)
    if aviso:
        aviso()


def huella(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def guardar(tenant_id: str, trabajo_id: str, nombre: str, datos: bytes) -> dict:
    """Guarda el contenido y devuelve metadatos con ruta relativa segura."""
    if len(datos) > maximo_bytes():
        raise ValueError(texto_maximo())
    relativa = (Path(str(tenant_id)) / str(trabajo_id) / nombre_seguro(nombre)).as_posix()
    _deposito().escribir(relativa, datos)
    return {
        "ruta_relativa": relativa,
        "nombre_original": os.path.basename((nombre or "archivo").replace("\\", "/"))[:200],
        "tamano": len(datos),
        "sha256": huella(datos),
    }


def texto_ausente(ruta_relativa: str) -> str:
    return f"El archivo original «{Path(str(ruta_relativa)).name}» ya no está en el almacén; vuelve a subirlo."


def _texto_alterado(ruta_relativa: str) -> str:
    return f"El archivo original «{Path(str(ruta_relativa)).name}» no es el que se recibió; vuelve a subirlo."


def leer(ruta_relativa: str, sha256: str | None = None) -> bytes:
    """Lee un original. Con ``sha256`` exige además que sea el mismo archivo."""
    if not str(ruta_relativa or "").strip():
        raise ArchivoAusente("El trabajo no tiene registrado dónde quedó su archivo original.")
    datos = _deposito().leer(str(ruta_relativa))
    if sha256 and huella(datos) != str(sha256).strip().lower():
        raise ArchivoAlterado(_texto_alterado(ruta_relativa))
    return datos


def reponer(tenant_id: str, ruta_relativa: str, sha256: str, datos: bytes) -> bool:
    """Repone un original perdido o alterado sólo si los bytes son los mismos.

    Devuelve True si lo repuso y False si el original estaba íntegro.
    """
    esperado = str(sha256 or "").strip().lower()
    if not esperado or huella(datos) != esperado:
        raise ArchivoAlterado("El archivo no tiene la misma huella que el original; no se repone.")
    clave = str(ruta_relativa or "")
    partes = clave.split("/")
    if partes[0] != str(tenant_id) or len(partes) != 3 or ".." in partes:
        raise ValueError("El archivo no pertenece a la empresa.")
    try:
        leer(clave, esperado)
        return False
    except (ArchivoAusente, ArchivoAlterado):
        _deposito().escribir(clave, datos)
        return True


@contextmanager
def como_archivo(ruta_relativa: str, sha256: str | None = None) -> Iterator[Path]:
    """Da una ruta de disco con el original, para quien necesita abrir un archivo.

    En el depósito local usa el archivo en su lugar y calcula la huella por
    partes: un ZIP grande no se carga completo en memoria.
    """
    if str(ruta_relativa or "").strip() and isinstance(_deposito(), DepositoLocal):
        ruta = resolver(ruta_relativa)
        if sha256:
            with ruta.open("rb") as entrada:
                actual = hashlib.file_digest(entrada, "sha256").hexdigest()
            if actual != str(sha256).strip().lower():
                raise ArchivoAlterado(_texto_alterado(ruta_relativa))
        yield ruta
        return
    datos = leer(ruta_relativa, sha256)
    with tempfile.TemporaryDirectory(prefix="auditoria-original-") as carpeta:
        ruta = Path(carpeta) / Path(ruta_relativa).name
        ruta.write_bytes(datos)
        yield ruta


def resolver(ruta_relativa: str) -> Path:
    """Ruta en disco del depósito local. Para leer usa ``leer`` o ``como_archivo``."""
    deposito = _deposito()
    if not isinstance(deposito, DepositoLocal):
        raise ErrorAlmacen("El almacén configurado no guarda los archivos en disco.")
    destino = deposito._ruta(str(ruta_relativa))
    if not destino.is_file():
        raise ArchivoAusente(texto_ausente(ruta_relativa))
    return destino
