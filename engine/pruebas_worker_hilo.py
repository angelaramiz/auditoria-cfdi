"""Prueba que el worker en hilo arranca con la API y publica su latido en /salud.

    python engine/pruebas_worker_hilo.py

Reproduce el arranque de Render: uvicorn con AUDITORIA_WORKER_EN_HILO=1 debe
tener vivo el worker dentro del mismo proceso mientras /salud responde 200.
"""

from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _dsn() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                if clave:
                    return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    return None


def _puerto_libre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def probar_salud_degradada(dsn: str) -> None:
    """Sin latido reciente o con el hilo muerto, /salud responde 503 degradado."""
    from datetime import datetime, timedelta, timezone

    from fastapi.testclient import TestClient

    os.environ["DATABASE_URL"] = dsn
    os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
    os.environ["AUDITORIA_WORKER_LATIDO_MARGEN"] = "5"
    import api

    cliente = TestClient(api.aplicacion)
    original = api._WORKER_MOD
    ahora = datetime.now(timezone.utc)

    class FalsoWorker:
        def __init__(self, info: dict):
            self.info = info

        def estado_worker(self) -> dict:
            return dict(self.info)

    try:
        api._WORKER_MOD = FalsoWorker(
            {
                "en_hilo": True,
                "vivo": True,
                "iniciado_en": (ahora - timedelta(minutes=5)).isoformat(),
                "ultimo_latido": (ahora - timedelta(seconds=30)).isoformat(),
                "intervalo_seg": 2.0,
            }
        )
        r = cliente.get("/salud")
        revisar(
            r.status_code == 503 and r.json().get("estado") == "degradado",
            "/salud responde 503 degradado si el worker no late dentro del margen",
        )
        revisar(r.json().get("worker", {}).get("vivo") is True, "el cuerpo degradado conserva el detalle del worker")
        api._WORKER_MOD = FalsoWorker(
            {
                "en_hilo": True,
                "vivo": False,
                "iniciado_en": ahora.isoformat(),
                "ultimo_latido": ahora.isoformat(),
                "intervalo_seg": 2.0,
            }
        )
        r = cliente.get("/salud")
        revisar(
            r.status_code == 503 and r.json().get("estado") == "degradado",
            "/salud responde 503 degradado si el hilo del worker no está vivo",
        )
        api._WORKER_MOD = FalsoWorker(
            {
                "en_hilo": True,
                "vivo": True,
                "iniciado_en": ahora.isoformat(),
                "ultimo_latido": datetime.now(timezone.utc).isoformat(),
                "intervalo_seg": 2.0,
            }
        )
        r = cliente.get("/salud")
        revisar(
            r.status_code == 200 and r.json().get("estado") == "ok",
            "/salud responde 200 ok cuando el worker late dentro del margen",
        )
    finally:
        api._WORKER_MOD = original
        os.environ.pop("AUDITORIA_WORKER_LATIDO_MARGEN", None)


def main() -> int:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para la prueba del worker en hilo.")
        return 2
    print("Salud degradada sin latido")
    probar_salud_degradada(dsn)
    print("Worker en hilo con uvicorn")
    puerto = _puerto_libre()
    entorno = {
        **os.environ,
        "DATABASE_URL": dsn,
        "AUDITORIA_SERVICIO": "auditoria",
        "AUDITORIA_WORKER_EN_HILO": "1",
        "AUDITORIA_WORKER_INTERVALO": "0.2",
        "PYTHONPATH": str(RAIZ / "engine"),
    }
    proceso = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api:aplicacion", "--host", "127.0.0.1", "--port", str(puerto), "--log-level", "warning"],
        cwd=str(RAIZ / "engine"),
        env=entorno,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    salud = None
    limite = time.time() + 30
    try:
        while time.time() < limite:
            if proceso.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/salud", timeout=2) as respuesta:
                    salud = json.loads(respuesta.read().decode("utf-8"))
                    if salud.get("estado") == "ok" and salud.get("worker", {}).get("ultimo_latido"):
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        revisar(proceso.poll() is None, "uvicorn sigue vivo con el worker en hilo")
        revisar(isinstance(salud, dict) and salud.get("estado") == "ok", "/salud responde 200")
        worker = (salud or {}).get("worker") or {}
        revisar(worker.get("en_hilo") is True, "/salud informa que el worker corre en hilo")
        revisar(worker.get("vivo") is True, "/salud informa que el hilo del worker está vivo")
        revisar(bool(worker.get("ultimo_latido")), "/salud publica el último latido del worker")
        revisar(worker.get("ultimo_error") is None, "el worker no reporta errores al arrancar")
    finally:
        proceso.terminate()
        try:
            salida, _ = proceso.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proceso.kill()
            salida, _ = proceso.communicate(timeout=5)
    if FALLOS:
        print("\nSalida del proceso para diagnóstico:")
        print((salida or "")[-1500:])
        print(f"\n{len(FALLOS)} prueba(s) fallaron.")
        return 1
    print("\nTodas las pruebas del worker en hilo pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
