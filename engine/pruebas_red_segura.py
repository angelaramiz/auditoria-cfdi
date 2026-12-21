"""Pruebas del validador de red compartido (anti-SSRF).

No requieren base de datos. Levantan un servidor HTTP mínimo en loopback para
comprobar que la conexión fijada funciona, que las redirecciones no se siguen
y que el loopback solo se permite en modo sandbox explícito.
"""

from __future__ import annotations

import http.server
import socket
import threading

import red_segura as R

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok  {mensaje}")
    else:
        print(f"  FALLA  {mensaje}")
        FALLOS.append(mensaje)


def main() -> int:
    print("Clasificación de direcciones")
    revisar(R.es_ip_publica("8.8.8.8") and R.es_ip_publica("2606:4700:4700::1111"), "acepta IPv4 e IPv6 públicas")
    for ip in ("127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.10", "169.254.169.254", "100.64.0.1", "::1", "::ffff:127.0.0.1", "fe80::1", "fd00::1", "0.0.0.0"):
        revisar(not R.es_ip_publica(ip), f"rechaza {ip} como dirección pública")

    print("Resolución DNS")
    real_getaddrinfo = socket.getaddrinfo

    def falso(host, puerto, type=0):
        if host == "publico.mx":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", puerto))]
        if host == "mixto.mx":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", puerto)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", puerto)),
            ]
        if host == "metadatos.mx":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", puerto))]
        if host == "ipv6local.mx":
            return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd00::5", puerto, 0, 0))]
        raise socket.gaierror("no existe")

    socket.getaddrinfo = falso
    try:
        revisar(R.resolver_direcciones("publico.mx", 443, permitir_local=False) == ["93.184.216.34"], "devuelve la IP pública resuelta")
        for host in ("mixto.mx", "metadatos.mx", "ipv6local.mx", "noexiste.mx"):
            try:
                R.resolver_direcciones(host, 443, permitir_local=False)
                revisar(False, f"rechaza {host}")
            except R.ErrorRed:
                revisar(True, f"rechaza {host}")
        try:
            R.resolver_direcciones("127.0.0.1", 993, permitir_local=False)
            revisar(False, "bloquea loopback sin sandbox")
        except R.ErrorRed:
            revisar(True, "bloquea loopback sin sandbox")
        revisar(R.resolver_direcciones("127.0.0.1", 993, permitir_local=True) == ["127.0.0.1"], "permite loopback con sandbox explícito")
        try:
            R.resolver_direcciones("10.0.0.9", 993, permitir_local=True)
            revisar(False, "ni el sandbox permite IPs privadas que no sean loopback")
        except R.ErrorRed:
            revisar(True, "ni el sandbox permite IPs privadas que no sean loopback")
        revisar(R.resolver_direcciones("localhost", 1143, permitir_local=True) == ["127.0.0.1"], "localhost es loopback en sandbox")
    finally:
        socket.getaddrinfo = real_getaddrinfo

    print("Validación de URLs")
    socket.getaddrinfo = falso
    try:
        datos = R.validar_url_publica("https://publico.mx/api", permitir_local=False)
        revisar(datos["host"] == "publico.mx" and datos["puerto"] == 443 and datos["ips"] == ["93.184.216.34"], "acepta HTTPS público")
        for url in ("http://publico.mx/api", "https://mixto.mx/api", "https://usuario:clave@publico.mx/api", "ftp://publico.mx/api", "https://127.0.0.1/api"):
            try:
                R.validar_url_publica(url, permitir_local=False)
                revisar(False, f"rechaza {url}")
            except R.ErrorRed:
                revisar(True, f"rechaza {url}")
        try:
            R.validar_url_publica("http://127.0.0.1:8000/api", permitir_local=True)
            revisar(True, "permite http:// loopback en sandbox local")
        except R.ErrorRed:
            revisar(False, "permite http:// loopback en sandbox local")
    finally:
        socket.getaddrinfo = real_getaddrinfo

    print("Petición HTTP fijada, sin redirecciones")
    class Manejador(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", "/destino")
                self.end_headers()
                return
            cuerpo = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *_args):
            return

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    puerto = servidor.server_address[1]
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    try:
        estado, cabeceras, cuerpo = R.pedir_http_publica(
            f"http://127.0.0.1:{puerto}/datos", permitir_local=True, exigir_https=True, timeout=5,
        )
        revisar(estado == 200 and cuerpo == b'{"ok":true}' and cabeceras.get("content-type") == "application/json", "conecta a la IP validada y devuelve la respuesta")
        estado, _cabeceras, _cuerpo = R.pedir_http_publica(
            f"http://127.0.0.1:{puerto}/redir", permitir_local=True, exigir_https=True, timeout=5,
        )
        revisar(estado == 302, "no sigue redirecciones (las devuelve al llamador)")
        try:
            R.pedir_http_publica(f"http://127.0.0.1:{puerto}/datos", permitir_local=False, exigir_https=True, timeout=5)
            revisar(False, "sin sandbox rechaza loopback")
        except R.ErrorRed:
            revisar(True, "sin sandbox rechaza loopback")
    finally:
        servidor.shutdown()
        servidor.server_close()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron")
        return 1
    print("\nTodas las pruebas de red segura pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
