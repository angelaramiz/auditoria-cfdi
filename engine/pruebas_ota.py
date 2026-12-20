"""Pruebas del canal OTA del escritorio.

    python engine/pruebas_ota.py

No requiere base de datos: levanta un servidor HTTP local que simula GitHub
Releases y consulta la API real con TestClient.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
if str(RAIZ / "engine") not in sys.path:
    sys.path.insert(0, str(RAIZ / "engine"))

import ota  # noqa: E402

FALLOS: list[str] = []
HASH_A = "a" * 64
HASH_B = "b" * 64


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def manifiesto(version: str = "0.6.0") -> dict:
    base = f"https://github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v{version}"
    return {
        "version": version,
        "publicado_en": "2026-12-21T12:00:00Z",
        "notas": "Mejoras del escritorio y corrección de avisos.",
        "productos": {
            "auditoria": {
                "instalador": {
                    "nombre": f"Auditoria-CFDI-Setup-{version}.exe",
                    "url": f"{base}/Auditoria-CFDI-Setup-{version}.exe",
                    "tamano": 123456,
                    "sha256": HASH_A,
                },
                "portable": {
                    "nombre": f"Auditoria-CFDI-Portable-{version}.exe",
                    "url": f"{base}/Auditoria-CFDI-Portable-{version}.exe",
                    "tamano": 123000,
                    "sha256": HASH_B,
                },
            },
            "contabilidad": {
                "instalador": {
                    "nombre": f"Contabilidad-CFDI-Setup-{version}.exe",
                    "url": f"{base}/Contabilidad-CFDI-Setup-{version}.exe",
                    "tamano": 123400,
                    "sha256": HASH_B,
                }
            },
        },
    }


class EstadoServidor:
    def __init__(self) -> None:
        self.documento: dict = manifiesto()
        self.estado_http = 200
        self.peticiones = 0
        self.bloqueo = threading.Lock()

    def responder(self) -> tuple[int, dict]:
        with self.bloqueo:
            self.peticiones += 1
            return self.estado_http, self.documento


def iniciar_servidor(estado: EstadoServidor) -> tuple[ThreadingHTTPServer, str]:
    class Manejador(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            codigo, cuerpo = estado.responder()
            datos = json.dumps(cuerpo).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def log_message(self, _formato: str, *_args: object) -> None:
            return

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    puerto = servidor.server_address[1]
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    return servidor, f"http://127.0.0.1:{puerto}/ota-escritorio.json"


def main() -> int:
    print("Versiones")
    revisar(ota.comparar_versiones("0.6.0", "0.5.2") == 1, "una versión mayor es actualización")
    revisar(ota.comparar_versiones("0.5.2", "0.5.2") == 0, "la misma versión no es actualización")
    revisar(ota.comparar_versiones("0.5.1", "0.5.2") == -1, "una versión menor no es actualización")
    revisar(ota.comparar_versiones("0.10.0", "0.9.9") == 1, "compara números, no texto (0.10 > 0.9)")
    revisar(ota.comparar_versiones("1.0.0", "1.0.0-rc.1") == 1, "una estable supera a su candidata")
    revisar(ota.comparar_versiones("1.0.0-alpha.10", "1.0.0-alpha.2") == 1, "ordena pre-releases numéricamente")
    revisar(ota.comparar_versiones("v1.2.3", "1.2.3") == 0, "acepta el prefijo v")
    try:
        ota.comparar_versiones("no-es-version", "1.0.0")
        revisar(False, "rechaza una versión con formato inválido")
    except ota.ErrorOTA:
        revisar(True, "rechaza una versión con formato inválido")

    print("Resolución del manifiesto")
    normalizado = ota.validar_manifiesto(manifiesto())
    revisar(normalizado["version"] == "0.6.0", "normaliza la versión publicada")
    r = ota.resolver_actualizacion(normalizado, "auditoria", "0.5.2")
    revisar(r["hay_actualizacion"] is True, "0.5.2 ve disponible la 0.6.0")
    revisar(r["instalador"]["sha256"] == HASH_A, "devuelve el instalador con su SHA-256")
    revisar(r["portable"]["nombre"].startswith("Auditoria-CFDI-Portable-"), "devuelve también el portable")
    revisar(r["notas"].startswith("Mejoras"), "incluye las notas de la versión")
    r = ota.resolver_actualizacion(normalizado, "contabilidad", "0.5.1")
    revisar(r["hay_actualizacion"] is True and r["portable"] is None, "Contabilidad usa su instalador")
    r = ota.resolver_actualizacion(normalizado, "auditoria", "0.6.0")
    revisar(r["hay_actualizacion"] is False and r["instalador"] is None, "sin actualización no expone instaladores")
    r = ota.resolver_actualizacion(normalizado, "auditoria", "0.7.0")
    revisar(r["hay_actualizacion"] is False, "una versión local más nueva no se degrada")
    for producto, estado_esperado in (("otro", 404), ("auditoria", 404)):
        try:
            ota.resolver_actualizacion(normalizado, producto, "0.5.2", "darwin" if producto == "auditoria" else "win32")
            revisar(False, f"rechaza producto/plataforma inválida ({producto})")
        except ota.ErrorOTA as error:
            revisar(error.estado == estado_esperado, f"rechaza producto/plataforma inválida ({producto})")

    print("Validación de seguridad del manifiesto")
    casos_invalidos = []
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["url"] = "http://ejemplo.mx/instalador.exe"; casos_invalidos.append((malo, "URL sin HTTPS"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["url"] = "https://raw.githubusercontent.com/atacante/repo/main/malware.exe"; casos_invalidos.append((malo, "URL de otro host"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["url"] = malo["productos"]["auditoria"]["instalador"]["url"].replace("/angelaramiz/auditoria-cfdi/", "/atacante/otro-repo/"); casos_invalidos.append((malo, "URL de otro repositorio"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["url"] = malo["productos"]["auditoria"]["instalador"]["url"].replace("escritorio-v0.6.0", "escritorio-v9.9.9"); casos_invalidos.append((malo, "URL de otra versión"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["sha256"] = "abc"; casos_invalidos.append((malo, "SHA-256 inválido"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["tamano"] = 0; casos_invalidos.append((malo, "tamaño cero"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["tamano"] = True; casos_invalidos.append((malo, "tamaño booleano"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["tamano"] = ota.MAX_BYTES_ARTEFACTO + 1; casos_invalidos.append((malo, "tamaño excesivo"))
    malo = manifiesto(); malo["productos"]["auditoria"]["instalador"]["nombre"] = "../malware.exe"; casos_invalidos.append((malo, "nombre con ruta"))
    malo = manifiesto(); malo["version"] = "x"; casos_invalidos.append((malo, "versión inválida"))
    malo = manifiesto(); malo["productos"] = {}; casos_invalidos.append((malo, "sin productos"))
    for documento, etiqueta in casos_invalidos:
        try:
            ota.validar_manifiesto(documento)
            revisar(False, f"rechaza manifiesto con {etiqueta}")
        except ota.ErrorOTA:
            revisar(True, f"rechaza manifiesto con {etiqueta}")

    print("Caché y API")
    estado = EstadoServidor()
    servidor, url = iniciar_servidor(estado)
    anteriores = {
        "AUDITORIA_OTA_MANIFEST_URL": os.environ.get("AUDITORIA_OTA_MANIFEST_URL"),
        "AUDITORIA_OTA_PERMITIR_HTTP": os.environ.get("AUDITORIA_OTA_PERMITIR_HTTP"),
        "TTL": ota._TTL_CACHE_SEG,
        "EDAD": ota._EDAD_MINIMA_FORZAR_SEG,
    }
    try:
        os.environ["AUDITORIA_OTA_MANIFEST_URL"] = url
        os.environ["AUDITORIA_OTA_PERMITIR_HTTP"] = "1"
        ota._TTL_CACHE_SEG = 60.0
        ota._EDAD_MINIMA_FORZAR_SEG = 5.0
        ota.limpiar_cache()
        import api
        from fastapi.testclient import TestClient

        cliente = TestClient(api.aplicacion)
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "0.5.2"})
        revisar(r.status_code == 200, "la API responde 200 en el canal OTA")
        cuerpo = r.json()
        revisar(cuerpo["hay_actualizacion"] is True and cuerpo["version_disponible"] == "0.6.0", "la API informa la versión nueva")
        revisar(estado.peticiones == 1, "la primera consulta lee el manifiesto remoto")
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "0.5.2"})
        revisar(r.status_code == 200 and estado.peticiones == 1, "la segunda consulta usa la caché y no golpea GitHub")
        estado.documento = manifiesto("0.6.1")
        ota._EDAD_MINIMA_FORZAR_SEG = 0.0
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "0.5.2", "forzar": "true"})
        revisar(r.status_code == 200 and r.json()["version_disponible"] == "0.6.1" and estado.peticiones == 2, "forzar actualiza el manifiesto")
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "contabilidad", "version": "0.5.2"})
        revisar(r.status_code == 200 and r.json()["hay_actualizacion"] is True, "Contabilidad consulta el mismo manifiesto")
        ota.limpiar_cache()
        estado.peticiones = 0
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "otro", "version": "0.5.2"})
        revisar(r.status_code == 404, "producto desconocido devuelve 404")
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "0.5.2", "plataforma": "darwin"})
        revisar(r.status_code == 404, "plataforma no soportada devuelve 404")
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "no-valida"})
        revisar(r.status_code == 400, "versión inválida devuelve 400")
        revisar(estado.peticiones == 0, "una consulta inválida no llama a GitHub")
        estado.estado_http = 500
        r = cliente.get("/api/v1/escritorio/actualizacion", params={"producto": "auditoria", "version": "0.5.2"})
        revisar(r.status_code == 503 and "canal de actualizaciones" in r.json().get("detail", ""), "si GitHub falla la API responde 503 con mensaje claro")
        revisar(estado.peticiones == 1, "la consulta válida tras un rechazo sí consulta el manifiesto")
    finally:
        servidor.shutdown()
        servidor.server_close()
        for clave, valor in (
            ("AUDITORIA_OTA_MANIFEST_URL", anteriores["AUDITORIA_OTA_MANIFEST_URL"]),
            ("AUDITORIA_OTA_PERMITIR_HTTP", anteriores["AUDITORIA_OTA_PERMITIR_HTTP"]),
        ):
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor
        ota._TTL_CACHE_SEG = anteriores["TTL"]
        ota._EDAD_MINIMA_FORZAR_SEG = anteriores["EDAD"]
        ota.limpiar_cache()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron.")
        return 1
    print("\nTodas las pruebas OTA pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
