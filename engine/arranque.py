"""Punto de entrada de la imagen: espera la base, migra y arranca API o worker.

    python arranque.py api               # API + migraciones (modo Compose/VPS)
    python arranque.py worker            # worker + migraciones (misma imagen)
    python arranque.py api-con-worker    # API con worker en hilo (Render)
    python arranque.py migrar            # solo migraciones

Variables: DATABASE_URL, PORT, AUDITORIA_ESPERA_DB_SEG (60), AUDITORIA_MIGRAR=1.
Con el modo api, AUDITORIA_WORKER_EN_HILO=1 arranca el worker en un hilo
demonio dentro de uvicorn; /salud publica su latido.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _esperar_base() -> None:
    if os.environ.get("AUDITORIA_ESPERA_DB", "1") not in ("1", "true", "si"):
        return
    try:
        segundos = int(os.environ.get("AUDITORIA_ESPERA_DB_SEG", "60"))
    except ValueError:
        segundos = 60
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("Falta DATABASE_URL en el entorno.")
    try:
        import psycopg
    except ImportError as error:  # pragma: no cover
        raise SystemExit("Falta psycopg en la imagen.") from error
    limite = time.time() + max(5, segundos)
    ultimo = None
    while time.time() < limite:
        try:
            with psycopg.connect(dsn, connect_timeout=3) as con:
                con.execute("SELECT 1")
            return
        except Exception as error:  # noqa: BLE001
            ultimo = error
            time.sleep(2)
    raise SystemExit(f"La base no respondió en {segundos} s: {ultimo}")


def _comprobar_almacen() -> None:
    """Un almacén mal configurado detiene el arranque antes de tocar la base."""
    import almacen

    try:
        almacen.comprobar_configuracion()
    except almacen.ErrorAlmacen as error:
        raise SystemExit(str(error)) from error


def _migrar() -> None:
    if os.environ.get("AUDITORIA_MIGRAR", "1") in ("0", "false", "no"):
        return
    script = RAIZ / "db" / "aplicar.py"
    if not script.exists():
        raise SystemExit(f"No se encontró el script de migraciones: {script}")
    resultado = subprocess.run([sys.executable, str(script)], check=False)
    if resultado.returncode != 0:
        raise SystemExit(f"Las migraciones fallaron con código {resultado.returncode}.")


def main(argv: list[str] | None = None) -> int:
    argumentos = list(sys.argv[1:] if argv is None else argv)
    modo = (argumentos[0] if argumentos else os.environ.get("AUDITORIA_MODO", "api")).strip().lower()
    # En Render o VPS de un solo contenedor: la API lanza el worker como hijo
    # para compartir el mismo disco de archivos (equivalente a api-con-worker).
    if modo == "api" and os.environ.get("AUDITORIA_WORKER_EN_HILO", "").strip().lower() in ("1", "true", "si"):
        modo = "api-con-worker"
    motor = Path(__file__).resolve().parent
    os.chdir(motor)
    _comprobar_almacen()
    _esperar_base()
    _migrar()
    if modo == "migrar":
        return 0
    def _lanzar_api() -> None:
        puerto = os.environ.get("PORT", "8080")
        os.execv(
            sys.executable,
            [sys.executable, "-m", "uvicorn", "api:aplicacion", "--host", "0.0.0.0", "--port", str(puerto), "--proxy-headers"],
        )

    if modo == "api":
        _lanzar_api()
    if modo == "worker":
        os.execv(sys.executable, [sys.executable, str(motor / "worker.py")])
    if modo == "api-con-worker":
        # El worker corre como hilo demonio dentro de uvicorn (lo arranca el
        # evento startup de la API). Antes se lanzaba un proceso hijo antes del
        # execv y en Render podía desaparecer mientras la API seguía viva.
        os.environ["AUDITORIA_WORKER_EN_HILO"] = "1"
        _lanzar_api()
    raise SystemExit(f"Modo desconocido: {modo!r}. Usa api, worker, api-con-worker o migrar.")


if __name__ == "__main__":
    raise SystemExit(main())
