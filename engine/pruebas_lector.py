"""Pruebas del lector con modelo de visión.

Lo que se comprueba, en orden de importancia:

1. Que el modelo no se llame nunca cuando hay XML o PDF con texto. Pagar por
   leer lo que un parser lee gratis sería una tontería, y peor: cambiaría una
   fuente exacta por una aproximada.
2. Que sin llave el sistema diga "no pude" en lugar de caerse.
3. Que un campo ausente quede ausente, no inventado.
4. Que si la aritmética no cierra, haya bloqueo aunque el modelo se vea seguro.
5. Que el formato del payload sea el correcto para cada modelo.

Corre con: python pruebas_lector.py
Las pruebas no tocan la red: el transporte se inyecta.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")

import lector as L
from documentos import leer as leer_documental
from muestras import crear_pdf

AQUI = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(AQUI, "fixtures_cfdi")
TENANT = "GHA180912Q34"
EMISOR = "NDI150203K21"
UUID2 = "22222222-2222-2222-2222-222222222222"

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def codigos(resultado) -> list[str]:
    return [h.codigo for h in resultado.hallazgos]


def fixture(nombre: str) -> bytes:
    with open(os.path.join(FIXTURES, nombre), "rb") as archivo:
        return archivo.read()


def respuesta(campos: dict, *, entrada: int = 1200, salida: int = 300) -> tuple[int, dict]:
    return 200, {
        "choices": [{"message": {"content": json.dumps(campos)}}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


class TransporteFalso:
    """Guarda lo que se envió y devuelve respuestas en orden."""

    def __init__(self, *respuestas: tuple[int, dict]):
        self.respuestas = list(respuestas)
        self.llamadas: list[dict] = []

    def __call__(self, url: str, cabeceras: dict, cuerpo: bytes):
        self.llamadas.append({"url": url, "cabeceras": cabeceras, "cuerpo": json.loads(cuerpo)})
        if len(self.respuestas) > 1:
            return self.respuestas.pop(0)
        return self.respuestas[0]


class TransporteProhibido:
    """Falla ruidosamente si alguien intenta llamar al modelo."""

    def __init__(self):
        self.llamado = False

    def __call__(self, url: str, cabeceras: dict, cuerpo: bytes):
        self.llamado = True
        raise AssertionError("no debió llamarse al modelo")


def campos_completos() -> dict:
    return {
        "uuid": UUID2,
        "rfc_emisor": EMISOR,
        "rfc_receptor": TENANT,
        "nombre_emisor": "NUBE DIGITAL SA DE CV",
        "fecha": "2026-11-20",
        "subtotal": 1000.0,
        "iva": 160.0,
        "total": 1160.0,
        "moneda": "MXN",
        "tipo": "I",
        "metodo_pago": "PUE",
        "forma_pago": "03",
    }


def pdf_con_texto() -> bytes:
    lineas = [
        "NUBE DIGITAL SA DE CV",
        f"RFC: {EMISOR}",
        "FACTURA A-1002",
        "Fecha de emisión: 20/11/2026",
        f"UUID: {UUID2}",
        f"RFC: {TENANT}",
        "Subtotal: $1,000.00",
        "IVA: $160.00",
        "Total: $1,160.00",
    ]
    ruta = os.path.join(tempfile.gettempdir(), "lector_texto.pdf")
    crear_pdf(ruta, lineas)
    with open(ruta, "rb") as archivo:
        return archivo.read()


def pdf_escaneado() -> bytes:
    ruta = os.path.join(tempfile.gettempdir(), "lector_escaneo.pdf")
    crear_pdf(ruta, ["Factura"])
    with open(ruta, "rb") as archivo:
        return archivo.read()


def imagen() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


# --- pruebas --------------------------------------------------------------
def test_xml_no_llama_modelo() -> None:
    print("XML: lo lee el parser, nunca el modelo")
    prohibido = TransporteProhibido()
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=prohibido)
    resultados = L.leer("01_pue_correcta.xml", fixture("01_pue_correcta.xml"), "xml", TENANT, lector=motor)
    revisar(not prohibido.llamado, "el transporte no se tocó")
    revisar(bool(resultados), "el XML produjo un resultado")


def test_pdf_con_texto_no_llama_modelo() -> None:
    print("PDF con capa de texto: lo lee el extractor, no el modelo")
    prohibido = TransporteProhibido()
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=prohibido)
    resultados = L.leer("factura.pdf", pdf_con_texto(), "pdf", TENANT, lector=motor)
    revisar(not prohibido.llamado, "el transporte no se tocó")
    revisar(any(r.factura is not None for r in resultados), "se armó la factura desde el texto")


def test_pdf_escaneado_usa_luna() -> None:
    print("PDF escaneado: va a gpt-6-luna con el PDF completo")
    transporte = TransporteFalso(respuesta(campos_completos()))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("escaneo.pdf", pdf_escaneado(), "pdf", TENANT, lector=motor)
    resultado = resultados[0]

    revisar(len(transporte.llamadas) == 1, "una sola llamada al modelo")
    revisar(transporte.llamadas[0]["cuerpo"]["model"] == "gpt-6-luna", "usó el modelo de PDF")
    parte = transporte.llamadas[0]["cuerpo"]["messages"][0]["content"][1]
    revisar(parte["type"] == "file", "mandó el archivo como PDF, no como imagen")
    revisar(resultado.factura is not None, "la factura se armó")
    revisar(resultado.factura.total == Decimal("1160.00"), "el total leído se respetó")
    revisar(resultado.factura.procedencia == "ocr", "quedó marcada como lectura por OCR")
    revisar("DOC_SIN_TIMBRE" in codigos(resultado), "avisa que no hay timbre")
    revisar("DOC_LEIDO_POR_MODELO" in codigos(resultado), "deja rastro del modelo usado")


def test_imagen_usa_hy4() -> None:
    print("Imagen: va a hy4-flash como image_url")
    transporte = TransporteFalso(respuesta(campos_completos()))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)

    cuerpo = transporte.llamadas[0]["cuerpo"]
    revisar(cuerpo["model"] == "hy4-flash", "usó el modelo de imagen")
    parte = cuerpo["messages"][0]["content"][1]
    revisar(parte["type"] == "image_url", "mandó la imagen como image_url")
    revisar(parte["image_url"]["url"].startswith("data:image/png;base64,"), "la codificó como data URL")
    revisar(resultados[0].factura is not None, "la factura se armó")


def test_imagen_sin_bandera() -> None:
    print("Imagen con --ia apagado: no se manda nada")
    prohibido = TransporteProhibido()
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=prohibido)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor, permitir_ia=False)
    revisar(not prohibido.llamado, "el transporte no se tocó")
    revisar("IA_DESHABILITADA" in codigos(resultados[0]), "dice por qué no se leyó")


def test_sin_llave() -> None:
    print("Sin llave: rechazo claro, sin excepción")
    motor = L.LectorOpenCode(llave="", transporte=TransporteProhibido())
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar("IA_SIN_LLAVE" in codigos(resultados[0]), "el código es IA_SIN_LLAVE")
    revisar(resultados[0].factura is None, "no inventó una factura")


def test_destino_local_sin_llave() -> None:
    print("Endpoint local: lee sin llave y no manda Authorization")
    transporte = TransporteFalso(respuesta(campos_completos()))
    motor = L.LectorOpenCode(
        llave="",
        base="http://127.0.0.1:11434/v1",
        modelo_imagen="modelo-local",
        transporte=transporte,
    )
    revisar(motor.es_local, "reconoce el destino como local")
    revisar(motor.disponible, "está disponible sin llave")
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar(resultados[0].factura is not None, "leyA3 la imagen con el modelo local")
    revisar(len(transporte.llamadas) == 1, "hizo una sola llamada")
    llamada = transporte.llamadas[0]
    revisar(llamada["url"] == "http://127.0.0.1:11434/v1/chat/completions", "usa el endpoint configurado")
    revisar(llamada["cuerpo"]["model"] == "modelo-local", "usa el modelo configurado")
    revisar("Authorization" not in llamada["cabeceras"], "no inventa cabecera de autorizaciA3n")
    rastro = [h for h in resultados[0].hallazgos if h.codigo == "DOC_LEIDO_POR_MODELO"][0]
    revisar("127.0.0.1" in rastro.encontrado, "el rastro dice a quA� destino se enviA3")


def test_destino_externo_exige_https() -> None:
    print("Endpoint externo por http: rechazo antes de mandar nada")
    transporte = TransporteProhibido()
    motor = L.LectorOpenCode(llave="llave-de-prueba", base="http://api.ejemplo.mx/v1", transporte=transporte)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar("IA_DESTINO_INSEGURO" in codigos(resultados[0]), "el cA3digo es IA_DESTINO_INSEGURO")
    revisar(resultados[0].factura is None, "no inventA3 una factura")


def test_entorno_configura_endpoint_y_modelos() -> None:
    print("Variables de entorno: endpoint y modelos configurables")
    claves = (L.VAR_BASE, L.VAR_MODELO_PDF, L.VAR_MODELO_IMAGEN, L.VAR_LLAVE)
    previas = {clave: os.environ.get(clave) for clave in claves}
    try:
        os.environ[L.VAR_BASE] = "http://localhost:8000/v1"
        os.environ[L.VAR_MODELO_PDF] = "mi-modelo-pdf"
        os.environ[L.VAR_MODELO_IMAGEN] = "mi-modelo-img"
        os.environ.pop(L.VAR_LLAVE, None)
        motor = L.LectorOpenCode(transporte=TransporteProhibido())
        revisar(motor.base == "http://localhost:8000/v1", "toma el endpoint del entorno")
        revisar(
            motor.modelo_pdf == "mi-modelo-pdf" and motor.modelo_imagen == "mi-modelo-img",
            "toma los modelos del entorno",
        )
        revisar(motor.es_local and motor.disponible, "localhost queda como local y disponible sin llave")
    finally:
        for clave, valor in previas.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


def test_json_con_cercas() -> None:
    print("Respuesta con ```json alrededor")
    contenido = "```json\n" + json.dumps(campos_completos()) + "\n```"
    transporte = TransporteFalso((200, {"choices": [{"message": {"content": contenido}}], "usage": {}}))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar(resultados[0].factura is not None, "se parseó el JSON aunque viniera decorado")


def test_no_inventa() -> None:
    print("Campos en null: quedan ausentes, no inventados")
    campos = {"uuid": None, "rfc_emisor": None, "total": None, "subtotal": None, "iva": None}
    transporte = TransporteFalso(respuesta(campos))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar(resultados[0].factura is None, "no fabricó una factura con ceros")
    revisar("DOC_SIN_MONTO" in codigos(resultados[0]), "explica que no hay importe")


def test_aritmetica() -> None:
    print("Modelo que lee mal un dígito: la aritmética lo caza")
    campos = campos_completos()
    campos["iva"] = 150.0  # debería ser 160 para cerrar contra 1,160
    transporte = TransporteFalso(respuesta(campos))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("foto.png", imagen(), "imagen", TENANT, lector=motor)
    revisar("DOC_ARITMETICA_NO_CIERRA" in codigos(resultados[0]), "bloqueó por aritmética")
    revisar(resultados[0].estado == "BLOQUEADO", "el estado es bloqueado")


def test_reintento_de_formato() -> None:
    print("El proveedor rechaza el primer formato y acepta el segundo")
    error = (400, {"error": {"message": "unsupported content type"}})
    transporte = TransporteFalso(error, respuesta(campos_completos()))
    motor = L.LectorOpenCode(llave="llave-de-prueba", transporte=transporte)
    resultados = L.leer("escaneo.pdf", pdf_escaneado(), "pdf", TENANT, lector=motor)
    revisar(len(transporte.llamadas) == 2, "intentó dos formatos")
    revisar(resultados[0].factura is not None, "el segundo formato funcionó")


def test_costo() -> None:
    print("Costo por lectura")
    barato = L.Lectura(campos={}, modelo="hy4-flash", entrada_tokens=1200, salida_tokens=300)
    caro = L.Lectura(campos={}, modelo="gpt-6-luna", entrada_tokens=1200, salida_tokens=300)
    revisar(barato.costo == Decimal("0.000168"), f"hy4 cuesta {barato.costo}")
    revisar(caro.costo == Decimal("0.000270"), f"luna cuesta {caro.costo}")
    revisar(barato.costo < caro.costo, "el de imagen es más barato")


def test_lote_con_ia_apagada() -> None:
    print("Cargador: sin --ia no toca la red aunque haya imagen")
    from cargador import cargar

    carpeta = tempfile.mkdtemp(prefix="lote_lector_")
    with open(os.path.join(carpeta, "foto.png"), "wb") as archivo:
        archivo.write(imagen())
    lote = cargar(carpeta, tenant_rfc=TENANT, usar_ia=False)
    revisar(lote.resumen["archivos"] == 1, "la imagen entró al lote")
    revisar("IA_DESHABILITADA" in codigos(lote.resultados[0]), "quedó marcada como no leída")


def main() -> int:
    test_xml_no_llama_modelo()
    test_pdf_con_texto_no_llama_modelo()
    test_pdf_escaneado_usa_luna()
    test_imagen_usa_hy4()
    test_imagen_sin_bandera()
    test_sin_llave()
    test_json_con_cercas()
    test_no_inventa()
    test_aritmetica()
    test_reintento_de_formato()
    test_costo()
    test_lote_con_ia_apagada()
    test_destino_local_sin_llave()
    test_destino_externo_exige_https()
    test_entorno_configura_endpoint_y_modelos()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        for fallo in fallos:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas del lector pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
