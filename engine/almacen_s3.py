"""Depósito de originales en un bucket privado con protocolo S3.

Pensado para Supabase Storage (``AUDITORIA_ALMACEN=s3``). Sólo usa la biblioteca
estándar: las dos operaciones que hacen falta (guardar y leer un objeto) se
firman con AWS Signature V4.

Variables de entorno, todas obligatorias salvo la última:

* ``AUDITORIA_S3_ENDPOINT``: en Supabase, ``https://<ref>.storage.supabase.co/storage/v1/s3``.
* ``AUDITORIA_S3_REGION``: la región del proyecto.
* ``AUDITORIA_S3_BUCKET``: el bucket, privado.
* ``AUDITORIA_S3_ACCESS_KEY_ID`` y ``AUDITORIA_S3_SECRET_ACCESS_KEY``.
* ``AUDITORIA_S3_MAX_MB``: tope por archivo del servicio (50 por omisión).

Nunca se escriben en los mensajes de error ni en los registros. El módulo no
genera URLs públicas ni borra objetos.

No se guarda ningún original hasta que ``comprobar`` confirma, en este proceso,
que el bucket es privado. Si una revisión posterior falla, se deja de guardar.

    python almacen_s3.py comprobar   # guarda, lee y confirma que no es público
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from typing import NamedTuple
from urllib.parse import quote, urlsplit

from almacen import ArchivoAusente, ErrorAlmacen, clave_valida, huella, texto_ausente

ESPERA_SOCKET = 20.0
PAUSAS_REINTENTO = (0.3, 1.0)
# Tras agotar los reintentos, las siguientes operaciones fallan de inmediato
# durante este tiempo: recorrer muchos originales no espera por cada uno.
PAUSA_CAIDO = 15.0
CLAVE_PRUEBA = "_comprobacion/prueba.txt"

_hilo = threading.local()
_caido_hasta = 0.0
# Buckets cuya última comprobación pasó. Sólo en ellos se guarda.
_verificados: set[str] = set()
# Buckets que la última comprobación encontró públicos, para explicar el rechazo.
_publicos: set[str] = set()


class AlmacenSinRespuesta(ErrorAlmacen):
    """El servicio no respondió: el mismo guardado puede funcionar más tarde."""


class Configuracion(NamedTuple):
    esquema: str
    anfitrion: str
    ruta_base: str
    region: str
    bucket: str
    llave: str
    secreto: str

    def __repr__(self) -> str:
        return f"Configuracion({self.esquema}://{self.anfitrion}, bucket={self.bucket})"


def configuracion() -> Configuracion:
    nombres = ("ENDPOINT", "REGION", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
    valores = {n: (os.environ.get(f"AUDITORIA_S3_{n}") or "").strip() for n in nombres}
    faltan = [f"AUDITORIA_S3_{n}" for n in nombres if not valores[n]]
    if faltan:
        raise ErrorAlmacen(f"Falta configurar el almacén de originales: {', '.join(faltan)}.")
    try:
        partes = urlsplit(valores["ENDPOINT"])
        partes.port  # un puerto inválido falla aquí
    except ValueError as error:
        raise ErrorAlmacen("AUDITORIA_S3_ENDPOINT no es una dirección válida.") from error
    local = partes.hostname in ("127.0.0.1", "localhost", "::1")
    if (
        not partes.hostname or partes.username or partes.query or partes.fragment
        or not (partes.scheme == "https" or (partes.scheme == "http" and local))
    ):
        raise ErrorAlmacen("AUDITORIA_S3_ENDPOINT debe ser una dirección https sin usuario ni parámetros.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,62}", valores["BUCKET"]):
        raise ErrorAlmacen("AUDITORIA_S3_BUCKET no es un nombre de bucket válido.")
    # Un salto de línea pegado por error haría que la biblioteca HTTP mostrara
    # la llave en su mensaje.
    for nombre in ("REGION", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY"):
        if not re.fullmatch(r"[\x21-\x7e]+", valores[nombre]):
            raise ErrorAlmacen(f"AUDITORIA_S3_{nombre} tiene espacios o caracteres no válidos.")
    return Configuracion(
        partes.scheme, partes.netloc, partes.path.rstrip("/"), valores["REGION"],
        valores["BUCKET"], valores["ACCESS_KEY_ID"], valores["SECRET_ACCESS_KEY"],
    )


def tope_bytes() -> int:
    try:
        megas = int(os.environ.get("AUDITORIA_S3_MAX_MB", "50"))
    except ValueError:
        megas = 50
    return max(1, megas) * 1024 * 1024


def firmar(cfg: Configuracion, metodo: str, ruta: str, sha_cuerpo: str, momento: datetime) -> dict[str, str]:
    """Encabezados de AWS Signature V4 para una petición sin parámetros."""
    fecha = momento.strftime("%Y%m%dT%H%M%SZ")
    encabezados = {"host": cfg.anfitrion, "x-amz-content-sha256": sha_cuerpo, "x-amz-date": fecha}
    firmados = ";".join(encabezados)
    canonica = "\n".join(
        [metodo, ruta, "", *(f"{k}:{v}" for k, v in encabezados.items()), "", firmados, sha_cuerpo]
    )
    alcance = f"{fecha[:8]}/{cfg.region}/s3/aws4_request"
    texto = "\n".join(["AWS4-HMAC-SHA256", fecha, alcance, hashlib.sha256(canonica.encode()).hexdigest()])
    llave = f"AWS4{cfg.secreto}".encode()
    for parte in (fecha[:8], cfg.region, "s3", "aws4_request"):
        llave = hmac.new(llave, parte.encode(), hashlib.sha256).digest()
    firma = hmac.new(llave, texto.encode(), hashlib.sha256).hexdigest()
    return {
        **encabezados,
        "authorization": f"AWS4-HMAC-SHA256 Credential={cfg.llave}/{alcance}, "
                         f"SignedHeaders={firmados}, Signature={firma}",
    }


def _conexion(cfg: Configuracion) -> http.client.HTTPConnection:
    """Una conexión por hilo: un lote de XML no abre una por archivo."""
    destino = (cfg.esquema, cfg.anfitrion)
    if getattr(_hilo, "destino", None) != destino:
        _soltar()
        clase = http.client.HTTPSConnection if cfg.esquema == "https" else http.client.HTTPConnection
        _hilo.conexion, _hilo.destino = clase(cfg.anfitrion, timeout=ESPERA_SOCKET), destino
    return _hilo.conexion


def _soltar() -> None:
    conexion = getattr(_hilo, "conexion", None)
    if conexion is not None:
        conexion.close()
    _hilo.conexion = _hilo.destino = None


def _codigo(cuerpo: bytes) -> str:
    hallado = re.search(rb"<Code>\s*([A-Za-z0-9]{1,60})\s*</Code>", cuerpo[:4096])
    return hallado.group(1).decode() if hallado else ""


class DepositoS3:
    def __init__(self) -> None:
        self.cfg = configuracion()

    def _ruta(self, clave: str) -> str:
        return f"{self.cfg.ruta_base}/{quote(self.cfg.bucket)}/{quote(clave, safe='/-_.~')}"

    def _pedir(self, metodo: str, clave: str, datos: bytes = b"", si_no_existe: bool = False) -> tuple[int, str, bytes]:
        """Hace una petición firmada. Repetir un guardado deja lo mismo."""
        ruta, sha = self._ruta(clave), huella(datos)

        def encabezados() -> dict[str, str]:
            firmados = firmar(self.cfg, metodo, ruta, sha, datetime.now(timezone.utc))
            if metodo == "PUT":
                firmados["content-type"] = "application/octet-stream"
            if si_no_existe:
                firmados["if-none-match"] = "*"
            return firmados

        return self._enviar(metodo, ruta, encabezados, datos)

    def _enviar(self, metodo: str, ruta: str, armar, datos: bytes = b"") -> tuple[int, str, bytes]:
        """Envía con reintentos; ``armar`` da los encabezados de cada intento."""
        global _caido_hasta
        if time.monotonic() < _caido_hasta:
            raise AlmacenSinRespuesta("El almacén de originales no responde; inténtalo en unos segundos.")
        motivo = ""
        for pausa in (*PAUSAS_REINTENTO, None):
            try:
                conexion = _conexion(self.cfg)
                conexion.request(metodo, ruta, body=datos if metodo == "PUT" else None, headers=armar())
                respuesta = conexion.getresponse()
                cuerpo = respuesta.read()
                estado = respuesta.status
            except (OSError, http.client.HTTPException) as error:
                _soltar()
                motivo = type(error).__name__
            else:
                if estado < 500 and estado != 429:
                    return estado, "" if estado == 200 else _codigo(cuerpo), cuerpo
                motivo = f"respuesta {estado}"
            if pausa is not None:
                time.sleep(pausa)
        _caido_hasta = time.monotonic() + PAUSA_CAIDO
        raise AlmacenSinRespuesta(f"El almacén de originales no responde ({motivo}); inténtalo en unos segundos.")

    def _bucket(self) -> str:
        return f"{self.cfg.esquema}://{self.cfg.anfitrion}{self._ruta('')}"

    def verificado(self) -> bool:
        """True si la última comprobación de este proceso confirmó que es privado."""
        return self._bucket() in _verificados

    def _exigir_privado(self) -> None:
        if self._bucket() in _publicos:
            raise ErrorAlmacen("El bucket de originales es PÚBLICO; no se guarda nada hasta que sea privado.")
        if not self.verificado():
            raise AlmacenSinRespuesta(
                "Aún no se confirma que el almacén de originales sea privado; inténtalo en unos segundos."
            )

    def escribir(self, clave: str, datos: bytes) -> None:
        self._exigir_privado()
        self._guardar(clave, datos)

    def crear(self, clave: str, datos: bytes) -> bool:
        """Guarda sólo si la clave no existe; lo decide el servicio, sin carreras.

        Devuelve False si ya había un archivo, sea cual sea su contenido.
        """
        self._exigir_privado()
        return self._guardar(clave, datos, si_no_existe=True)

    def _guardar(self, clave: str, datos: bytes, si_no_existe: bool = False) -> bool:
        clave_valida(clave)
        estado, codigo, _ = self._pedir("PUT", clave, datos, si_no_existe)
        if si_no_existe and estado in (409, 412):
            return False
        if estado == 413 or codigo == "EntityTooLarge":
            raise ValueError("El archivo supera el máximo que admite el almacén de originales.")
        if estado != 200:
            raise self._error("guardar", estado, codigo)
        # Un original sólo cuenta como guardado si al leerlo es el mismo.
        if huella(self.leer(clave)) != huella(datos):
            raise ErrorAlmacen("El archivo no quedó igual en el almacén de originales; inténtalo de nuevo.")
        return True

    def leer(self, clave: str) -> bytes:
        clave_valida(clave)
        estado, codigo, cuerpo = self._pedir("GET", clave)
        if estado == 200:
            return cuerpo
        # Sólo «no existe ese archivo» es un original perdido. Un bucket mal
        # escrito o una llave vencida no deben reportarse como pérdida.
        if estado == 404 and codigo == "NoSuchKey":
            raise ArchivoAusente(texto_ausente(clave))
        raise self._error("leer", estado, codigo)

    @staticmethod
    def _error(accion: str, estado: int, codigo: str) -> ErrorAlmacen:
        return ErrorAlmacen(
            f"El almacén de originales rechazó {accion} el archivo (respuesta {estado}"
            f"{f', {codigo}' if codigo else ''}); revisa su configuración."
        )

    def _publico(self, clave: str) -> bool:
        """True si alguien sin llaves puede leer el archivo."""
        estado, codigo, _ = self._enviar("GET", self._ruta(clave), dict)
        # Si a un desconocido le contesta «no existe», le está dejando mirar.
        if estado < 400 or codigo == "NoSuchKey":
            return True
        if self.cfg.ruta_base.endswith("/s3"):  # Supabase: su dirección pública
            raiz = self.cfg.ruta_base.removesuffix("/s3")
            ruta = f"{raiz}/object/public/{quote(self.cfg.bucket)}/{quote(clave, safe='/-_.~')}"
            # Aquí «no existe» no dice nada: contesta igual en un bucket privado.
            return self._enviar("GET", ruta, dict)[0] < 400
        return False

    def comprobar(self) -> None:
        """Guarda y lee un archivo de prueba y exige que el bucket sea privado.

        Si algo falla, el bucket deja de estar verificado y no se guarda en él.
        """
        bucket = self._bucket()
        try:
            # Antes de escribir detecta el bucket público que ya se usó; después,
            # el que todavía no tenía el archivo de prueba.
            publico = self._publico(CLAVE_PRUEBA)
            if not publico:
                self._guardar(CLAVE_PRUEBA, b"Archivo de prueba del almacen de originales.\n")
                publico = self._publico(CLAVE_PRUEBA)
        except BaseException:
            _verificados.discard(bucket)
            raise
        if publico:
            _publicos.add(bucket)
            _verificados.discard(bucket)
            raise ErrorAlmacen("El bucket de originales es PÚBLICO; debe ser privado.")
        _publicos.discard(bucket)
        _verificados.add(bucket)


def main(argv: list[str]) -> int:
    if argv != ["comprobar"]:
        print("Uso: python almacen_s3.py comprobar", file=sys.stderr)
        return 2
    try:
        DepositoS3().comprobar()
    except (OSError, ValueError) as error:
        print(f"FALLA: {error}", file=sys.stderr)
        return 1
    print("El almacén guarda y lee bien, y el bucket no es público.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
