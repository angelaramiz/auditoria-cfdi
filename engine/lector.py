"""Lector con modelo de visión para lo que ningún parser puede leer.

El orden de autoridad no se negocia, y va de más exacto a menos:

1. XML timbrado           -> parser_cfdi (exacto, gratis, con timbre)
2. PDF con XML incrustado -> parser_cfdi
3. PDF con capa de texto  -> pdf.extraer_campos (exacto, gratis)
4. PDF escaneado o imagen -> modelo de visión, aquí

El modelo nunca es la primera opción: se llama sólo cuando las tres anteriores
no pueden leer. Y lo que devuelve se trata como hipótesis hasta que la
aritmética de la factura la confirma. Un modelo de lenguaje puede "leer" un
dígito que no está; por eso hay una puerta que no depende de él.

Dos modelos, cada uno en lo suyo:

- gpt-6-luna recibe el PDF completo y lo mira como documento.
- hy4-flash recibe la imagen de una foto o un escaneo.

La llave vive en la variable de entorno OPENCODE_API_KEY, nunca en el repo.
Sin llave, el sistema sigue funcionando: sólo dice que no pudo leer el archivo.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

import documentos
from dominio import Hallazgo, d
from parser_cfdi import ResultadoCFDI, parsear

BASE = "https://opencode.ai/inference/go/openai/v1"
VAR_LLAVE = "OPENCODE_API_KEY"
VAR_BASE = "OPENCODE_BASE_URL"
VAR_MODELO_PDF = "OPENCODE_MODELO_PDF"
VAR_MODELO_IMAGEN = "OPENCODE_MODELO_IMAGEN"
MODELO_PDF = "gpt-6-luna"
MODELO_IMAGEN = "hy4-flash"
HOSTS_LOCALES = {"localhost", "127.0.0.1", "::1"}
TIEMPO_LIMITE = 90
MAXIMO_BYTES = 20 * 1024 * 1024


def _host(base: str) -> str:
    return (urlsplit(base).hostname or "").lower()


def es_destino_local(base: str) -> bool:
    """True si el endpoint apunta a la misma máquina: nada sale a la red."""
    return _host(base) in HOSTS_LOCALES


def destino_por_omision() -> str:
    """Endpoint efectivo según el entorno. Útil para avisos antes de leer."""
    return (os.environ.get(VAR_BASE) or BASE).strip()

# USD por millón de tokens: (entrada, salida). Del catálogo, no de la factura.
PRECIOS = {
    MODELO_PDF: (Decimal("0.10"), Decimal("0.50")),
    MODELO_IMAGEN: (Decimal("0.07"), Decimal("0.281")),
}

CAMPOS = (
    "uuid", "rfc_emisor", "rfc_receptor", "nombre_emisor", "fecha",
    "subtotal", "iva", "total", "moneda", "tipo", "metodo_pago", "forma_pago",
)

INSTRUCCIONES = """Lees facturas mexicanas. Devuelve sólo un objeto JSON, sin texto alrededor, con estas claves exactas:

uuid, rfc_emisor, rfc_receptor, nombre_emisor, fecha, subtotal, iva, total, moneda, tipo, metodo_pago, forma_pago

Reglas, en este orden:
1. Copia lo que está impreso. No calcules, no redondees, no completes cifras.
2. Si un dato no aparece en el documento, su valor es null. No lo adivines.
3. Los importes van como número, sin signo de pesos ni separadores: 1160.00
4. La fecha va como AAAA-MM-DD.
5. Si hay varios importes, usa el que diga "total"; el subtotal es el que dice "subtotal" o "base".
6. No agregues claves, comentarios ni explicación."""


class ErrorLector(Exception):
    """Falla de lectura con un código que el motor entiende."""

    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo = codigo
        self.mensaje = mensaje


@dataclass
class Lectura:
    campos: dict[str, str | None]
    modelo: str
    entrada_tokens: int = 0
    salida_tokens: int = 0
    latencia_ms: int = 0
    crudo: str = ""
    destino: str = ""

    @property
    def costo(self) -> Decimal:
        entrada, salida = PRECIOS.get(self.modelo, (Decimal("0"), Decimal("0")))
        total = (Decimal(self.entrada_tokens) * entrada + Decimal(self.salida_tokens) * salida) / Decimal(1_000_000)
        return total.quantize(Decimal("0.000001"))

    @property
    def resumen(self) -> str:
        lugar = f"{self.modelo} en {self.destino}" if self.destino else self.modelo
        return f"{lugar}, {self.entrada_tokens} de entrada y {self.salida_tokens} de salida, ${self.costo}"


# --- transporte -----------------------------------------------------------
def _http(url: str, cabeceras: dict[str, str], cuerpo: bytes) -> tuple[int, dict]:
    """POST con biblioteca estándar. Devuelve (estado, json) y nunca lanza."""
    peticion = urllib.request.Request(url, data=cuerpo, headers=cabeceras, method="POST")
    try:
        with urllib.request.urlopen(peticion, timeout=TIEMPO_LIMITE) as respuesta:
            return respuesta.status, json.loads(respuesta.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        texto = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(texto)
        except json.JSONDecodeError:
            return error.code, {"error": texto[:400]}
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, {"error": f"sin conexión: {error}"}


# --- lector ---------------------------------------------------------------
class LectorOpenCode:
    """Dos modelos del catálogo OpenCode Go, un contrato y ninguna sorpresa."""

    def __init__(
        self,
        llave: str | None = None,
        *,
        base: str | None = None,
        modelo_pdf: str | None = None,
        modelo_imagen: str | None = None,
        transporte=None,
    ):
        self.llave = llave if llave is not None else os.environ.get(VAR_LLAVE, "")
        self.base = (base or os.environ.get(VAR_BASE) or BASE).strip().rstrip("/")
        self.modelo_pdf = modelo_pdf or os.environ.get(VAR_MODELO_PDF) or MODELO_PDF
        self.modelo_imagen = modelo_imagen or os.environ.get(VAR_MODELO_IMAGEN) or MODELO_IMAGEN
        self.transporte = transporte or _http
        self._formato_pdf: int | None = None

    @property
    def es_local(self) -> bool:
        """El endpoint vive en este mismo equipo: el documento no sale a red."""
        return es_destino_local(self.base)

    @property
    def destino(self) -> str:
        return _host(self.base) or self.base

    @property
    def disponible(self) -> bool:
        # Un servidor local (Ollama, vLLM, etc.) no siempre pide llave.
        return self.es_local or bool(self.llave.strip())

    def _validar_base(self) -> None:
        partes = urlsplit(self.base)
        if partes.scheme not in ("http", "https") or not partes.hostname:
            raise ErrorLector("DESTINO_INVALIDO", f"Endpoint de IA inválido: {self.base!r}")
        if partes.scheme != "https" and not self.es_local:
            raise ErrorLector(
                "DESTINO_INSEGURO",
                "Solo se permite http en localhost. Un destino externo debe usar https.",
            )

    # -- piezas de contenido --
    def _partes_pdf(self, nombre: str, contenido: bytes) -> list[dict]:
        datos = "data:application/pdf;base64," + base64.b64encode(contenido).decode("ascii")
        return [
            {"type": "file", "file": {"filename": nombre, "file_data": datos}},
            {"type": "input_file", "filename": nombre, "file_data": datos},
        ]

    def _partes_imagen(self, contenido: bytes) -> list[dict]:
        mime = _mime(contenido)
        datos = f"data:{mime};base64," + base64.b64encode(contenido).decode("ascii")
        return [{"type": "image_url", "image_url": {"url": datos}}]

    # -- llamada --
    def _llamar(self, modelo: str, partes: list[dict]) -> tuple[dict, int, int, str]:
        self._validar_base()
        if not self.disponible:
            raise ErrorLector(
                "SIN_LLAVE",
                f"Falta la llave en {VAR_LLAVE}. Sin ella no se lee una factura escaneada.",
            )

        cuerpo = json.dumps(
            {
                "model": modelo,
                "temperature": 0,
                "max_tokens": 800,
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": INSTRUCCIONES}, *partes],
                    }
                ],
            }
        ).encode("utf-8")
        cabeceras = {"Content-Type": "application/json"}
        if self.llave.strip():
            cabeceras["Authorization"] = f"Bearer {self.llave.strip()}"
        estado, datos = self.transporte(f"{self.base}/chat/completions", cabeceras, cuerpo)

        if estado == 401:
            raise ErrorLector("LLAVE_RECHAZADA", "El proveedor rechazó la llave.")
        if estado == 429:
            raise ErrorLector("LIMITE_PROVEEDOR", "El proveedor pidió esperar: se alcanzó el límite de uso.")
        if estado >= 400 or estado == 0:
            detalle = _detalle(datos)
            raise ErrorLector("ERROR_PROVEEDOR", f"El proveedor no respondió bien ({estado or 'sin red'}): {detalle}")

        try:
            texto = datos["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ErrorLector("RESPUESTA_RARA", "La respuesta no trae contenido legible.") from None

        uso = datos.get("usage") or {}
        return (
            _json_util(texto),
            int(uso.get("prompt_tokens") or 0),
            int(uso.get("completion_tokens") or 0),
            texto,
        )

    def _documento(self, modelo: str, opciones: list[dict], nombre: str) -> Lectura:
        """Prueba los formatos de archivo hasta que uno pase; recuerda el bueno."""
        inicio = time.monotonic()
        errores: list[str] = []
        for indice, parte in enumerate(opciones):
            try:
                campos, entrada, salida, crudo = self._llamar(modelo, [parte])
            except ErrorLector as error:
                if error.codigo == "ERROR_PROVEEDOR" and "400" in error.mensaje:
                    errores.append(error.mensaje)
                    continue
                raise
            return Lectura(
                campos=_sanear(campos),
                modelo=modelo,
                entrada_tokens=entrada,
                salida_tokens=salida,
                latencia_ms=int((time.monotonic() - inicio) * 1000),
                crudo=crudo[:4000],
                destino=self.destino,
            )
        raise ErrorLector(
            "FORMATO_RECHAZADO",
            "El proveedor no aceptó el archivo en ninguno de los formatos conocidos. "
            + (errores[0] if errores else ""),
        )

    def leer_pdf(self, nombre: str, contenido: bytes) -> Lectura:
        _validar_tamano(contenido)
        return self._documento(self.modelo_pdf, self._partes_pdf(nombre, contenido), nombre)

    def leer_imagen(self, nombre: str, contenido: bytes) -> Lectura:
        _validar_tamano(contenido)
        return self._documento(self.modelo_imagen, self._partes_imagen(contenido), nombre)


# --- saneamiento y verificación ------------------------------------------
def _mime(contenido: bytes) -> str:
    if contenido[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if contenido[:4] == b"RIFF" and contenido[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _detalle(datos) -> str:
    if isinstance(datos, dict):
        error = datos.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)[:300]
        if error:
            return str(error)[:300]
    return str(datos)[:300]


def _json_util(texto: str) -> dict:
    """Saca el objeto JSON aunque venga con ```json alrededor o con prosa."""
    limpio = texto.strip()
    if limpio.startswith("```"):
        limpio = limpio.split("\n", 1)[-1]
        if limpio.rstrip().endswith("```"):
            limpio = limpio.rstrip()[:-3]
    inicio = limpio.find("{")
    fin = limpio.rfind("}")
    if inicio < 0 or fin <= inicio:
        raise ErrorLector("SIN_JSON", "El modelo no devolvió un objeto JSON reconocible.")
    try:
        datos = json.loads(limpio[inicio : fin + 1])
    except json.JSONDecodeError as error:
        raise ErrorLector("JSON_ROTO", f"El JSON del modelo no se pudo leer: {error}") from None
    if not isinstance(datos, dict):
        raise ErrorLector("JSON_RARO", "El modelo devolvió una lista donde se esperaba un objeto.")
    return datos


def _sanear(campos: dict) -> dict[str, str | None]:
    """Deja sólo los campos del contrato y en texto, sin inventar nada."""
    salida: dict[str, str | None] = {}
    for clave in CAMPOS:
        valor = campos.get(clave)
        if valor is None or valor == "":
            salida[clave] = None
        elif isinstance(valor, bool):
            salida[clave] = None
        elif isinstance(valor, (int, float)):
            salida[clave] = f"{valor:.2f}" if isinstance(valor, float) else str(valor)
        else:
            salida[clave] = " ".join(str(valor).split())[:120]
    return salida


def _validar_tamano(contenido: bytes) -> None:
    if not contenido:
        raise ErrorLector("ARCHIVO_VACIO", "El archivo llegó vacío.")
    if len(contenido) > MAXIMO_BYTES:
        raise ErrorLector("ARCHIVO_GRANDE", "El archivo supera los 20 MB y no se manda al modelo.")


def verificar_aritmetica(resultado: ResultadoCFDI) -> None:
    """La puerta que no depende del modelo.

    La factura tiene que cerrar sola: subtotal, menos descuento, más IVA y IEPS,
    menos retenciones, tiene que dar el total. Si no cierra, un dígito se movió
    y no importa qué tan seguro se vea el modelo.
    """
    factura = resultado.factura
    if factura is None or factura.total == 0:
        return
    esperado = (
        factura.sub_total
        - factura.descuento
        + factura.iva_trasladado
        + factura.ieps
        - factura.iva_retenido
        - factura.isr_retenido
    )
    if abs(esperado - factura.total) > Decimal("0.01"):
        resultado.hallazgos.append(
            Hallazgo(
                "DOC_ARITMETICA_NO_CIERRA", "BLOQUEO",
                "Los importes leídos no cierran: subtotal e impuestos no dan el total. "
                "Muy probablemente un dígito se leyó mal.",
                f"${esperado:,.2f}",
                f"${factura.total:,.2f}",
                "proveedor",
                "pedir el XML del SAT o revisar la factura a mano",
            )
        )


# --- entrada pública ------------------------------------------------------
def _desde_modelo(
    nombre: str,
    contenido: bytes,
    clase: str,
    tenant_rfc: str | None,
    lector: LectorOpenCode | None,
) -> list[ResultadoCFDI]:
    sha = hashlib.sha256(contenido).hexdigest()
    motor = lector or LectorOpenCode()
    try:
        lectura = motor.leer_imagen(nombre, contenido) if clase == "imagen" else motor.leer_pdf(nombre, contenido)
    except ErrorLector as error:
        return [
            documentos.rechazo(
                nombre, sha, f"IA_{error.codigo}",
                "El modelo no pudo leer el documento.",
                error.mensaje, "pedir el XML del SAT o revisar el archivo a mano",
                "ocr",
            )
        ]

    campos = {k: v for k, v in lectura.campos.items() if v is not None}
    resultado = documentos.armar(nombre, campos, sha, "ocr", tenant_rfc)
    resultado.hallazgos.append(
        Hallazgo(
            "DOC_LEIDO_POR_MODELO", "INFO",
            "El documento se leyó con un modelo de visión porque no tenía texto ni XML.",
            "XML timbrado o PDF con texto",
            lectura.resumen,
            "sistema",
            "confirmar contra el XML cuando aparezca",
        )
    )
    verificar_aritmetica(resultado)
    return [resultado]


def leer(
    nombre: str,
    contenido: bytes,
    clase: str,
    tenant_rfc: str | None = None,
    *,
    lector: LectorOpenCode | None = None,
    permitir_ia: bool = True,
    mapeo: object | None = None,
) -> list[ResultadoCFDI]:
    """Entrada única: decide quién lee y sólo llama al modelo si hace falta."""
    if clase == "xml":
        return [parsear(contenido, nombre=nombre, tenant_rfc=tenant_rfc)]

    if clase == "imagen":
        if not permitir_ia:
            return [
                documentos.rechazo(
                    nombre, hashlib.sha256(contenido).hexdigest(), "IA_DESHABILITADA",
                    "Es una imagen y la lectura con modelo está apagada.",
                    "bandera --ia", "activar --ia o pedir el XML", "ocr",
                )
            ]
        return _desde_modelo(nombre, contenido, clase, tenant_rfc, lector)

    if clase == "pdf":
        resultados = documentos.leer(nombre, contenido, "pdf", tenant_rfc)
        sin_texto = any(h.codigo == "PDF_SIN_TEXTO" for r in resultados for h in r.hallazgos)
        if not sin_texto:
            return resultados
        if not permitir_ia:
            return resultados
        return _desde_modelo(nombre, contenido, "pdf", tenant_rfc, lector)

    if clase in ("excel", "csv"):
        return documentos.leer(nombre, contenido, clase, tenant_rfc, mapeo=mapeo)

    return documentos.leer(nombre, contenido, clase, tenant_rfc)
