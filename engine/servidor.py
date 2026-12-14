"""API mínima del motor. Solo librería estándar, para que la imagen sea pequeña.

Endpoints:
  GET  /salud          estado del servicio
  GET  /herramientas   catálogo que puede llamar el agente
  GET  /lote           resumen de auditoría de todo el lote
  GET  /excepciones    facturas que no pasaron
  POST /auditar        {"uuid": "..."}  audita una factura
  POST /agente         {"pregunta": "..."}  pregunta en lenguaje natural
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from agente import AgenteAuditor
from datos_demo import construir_contexto
from gates import auditar
from herramientas import Herramientas
from motor_fiscal import m

VERSION = "0.1.0"
MAX_CUERPO = 64 * 1024

CONTEXTO = construir_contexto()
AUDITORIAS = {uuid: auditar(f, CONTEXTO) for uuid, f in CONTEXTO.facturas_por_uuid.items()}
HERRAMIENTAS = Herramientas(CONTEXTO, AUDITORIAS)
AGENTE = AgenteAuditor(HERRAMIENTAS)


class Manejador(BaseHTTPRequestHandler):
    server_version = f"motor-auditoria/{VERSION}"

    def _json(self, datos, codigo: int = 200) -> None:
        cuerpo = json.dumps(datos, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _cuerpo(self) -> dict:
        largo = int(self.headers.get("Content-Length", 0))
        if largo > MAX_CUERPO:
            raise ValueError("Cuerpo demasiado grande")
        if largo == 0:
            return {}
        return json.loads(self.rfile.read(largo).decode("utf-8"))

    def log_message(self, formato: str, *args) -> None:  # silencio en consola
        return

    def do_GET(self) -> None:  # noqa: N802
        ruta = urlparse(self.path).path.rstrip("/") or "/"

        if ruta == "/":
            self._json(
                {
                    "servicio": "motor-auditoria-cfdi",
                    "version": VERSION,
                    "endpoints": ["/salud", "/herramientas", "/lote", "/excepciones", "/auditar", "/agente"],
                }
            )
            return

        if ruta == "/salud":
            self._json({"estado": "ok", "version": VERSION, "facturas": len(CONTEXTO.facturas_por_uuid)})
            return

        if ruta == "/herramientas":
            self._json({"herramientas": HERRAMIENTAS.catalogo()})
            return

        if ruta == "/excepciones":
            self._json({"excepciones": HERRAMIENTAS.listar_excepciones()})
            return

        if ruta == "/lote":
            self._json(
                {
                    "facturas": [
                        {
                            "uuid": a.uuid,
                            "estado": a.estado,
                            "total": m(a.total),
                            "cuenta": a.cuenta,
                            "bloqueos": [h.codigo for h in a.bloqueos],
                        }
                        for a in AUDITORIAS.values()
                    ]
                }
            )
            return

        self._json({"error": "ruta no encontrada"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        ruta = urlparse(self.path).path.rstrip("/")

        try:
            datos = self._cuerpo()
        except (ValueError, json.JSONDecodeError) as error:
            self._json({"error": f"cuerpo inválido: {error}"}, 400)
            return

        try:
            if ruta == "/auditar":
                uuid = datos.get("uuid", "")
                if not uuid:
                    self._json({"error": "falta 'uuid'"}, 400)
                    return
                self._json(HERRAMIENTAS.auditar_factura(uuid))
                return

            if ruta == "/agente":
                pregunta = datos.get("pregunta", "")
                if not pregunta:
                    self._json({"error": "falta 'pregunta'"}, 400)
                    return
                self._json({"respuesta": AGENTE.responder(pregunta, mostrar_traza=False)})
                return
        except ValueError as error:
            self._json({"error": str(error)}, 404)
            return

        self._json({"error": "ruta no encontrada"}, 404)


def main() -> None:
    puerto = int(os.environ.get("PORT", "8080"))
    servidor = ThreadingHTTPServer(("0.0.0.0", puerto), Manejador)
    print(f"Motor de auditoría escuchando en 0.0.0.0:{puerto}", flush=True)
    servidor.serve_forever()


if __name__ == "__main__":
    main()
