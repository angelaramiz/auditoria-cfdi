#!/usr/bin/env python3
"""Respaldo cifrado (híbrido post-cuántico) de la base y los archivos.

    python scripts/respaldo.py
    python scripts/respaldo.py --salida respaldos/auditoria.pqc
    python scripts/respaldo.py --sin-archivos

Toma un `pg_dump -Fc` de la base del compose, empaqueta también el volumen
`/datos/archivos` si la API está arriba, comprime en ZIP y cifra el paquete con
la bóveda híbrida (X25519+ML-KEM-768 / AES-256-GCM). La llave se toma de
`AUDITORIA_BOVEDA_LLAVE` o del `.env` local; sin llave no hay respaldo legible.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "engine"))


def _cargar_env_local() -> None:
    env = RAIZ / ".env"
    if not env.exists():
        return
    for linea in env.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        clave = clave.strip()
        if clave and clave not in os.environ:
            os.environ[clave] = valor.strip().strip('"').strip("'")


def _docker(args: list[str], *, entrada: bytes | None = None, cwd: Path = RAIZ) -> bytes:
    resultado = subprocess.run(
        ["docker", "compose", *args],
        cwd=str(cwd),
        input=entrada,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if resultado.returncode != 0:
        detalle = (resultado.stderr or resultado.stdout).decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(detalle[-1] if detalle else f"docker compose {' '.join(args)} falló")
    return resultado.stdout


def main(argv: list[str] | None = None) -> int:
    _cargar_env_local()
    from cripto import Boveda

    analizador = argparse.ArgumentParser(description="Respaldo cifrado de Auditoría CFDI.")
    analizador.add_argument("--salida", default=None, help="Archivo .pqc de salida")
    analizador.add_argument("--base", default="auditoria", help="Base de datos del compose")
    analizador.add_argument("--usuario", default="auditoria", help="Usuario de PostgreSQL")
    analizador.add_argument("--sin-archivos", action="store_true", help="Respalda solo la base")
    opciones = analizador.parse_args(argv)

    carpeta = RAIZ / "respaldos"
    carpeta.mkdir(parents=True, exist_ok=True)
    sello = time.strftime("%Y%m%d-%H%M%S")
    salida = Path(opciones.salida) if opciones.salida else carpeta / f"auditoria-{sello}.pqc"
    salida.parent.mkdir(parents=True, exist_ok=True)

    print("Respaldando base de datos...", flush=True)
    volcado = _docker(["exec", "-T", "db", "pg_dump", "-U", opciones.usuario, "-d", opciones.base, "-Fc"])

    archivos_tar: bytes | None = None
    aviso_archivos = None
    if not opciones.sin_archivos:
        try:
            print("Respaldando archivos del volumen /datos/archivos...", flush=True)
            archivos_tar = _docker(["exec", "-T", "api", "tar", "-C", "/datos", "-cf", "-", "archivos"])
        except RuntimeError as error:
            aviso_archivos = f"No se incluyeron archivos: {error}"
            print("Aviso: " + aviso_archivos, file=sys.stderr)

    manifiesto = {
        "formato": "auditoria-cfdi-respaldo-v1",
        "creado_en": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base": opciones.base,
        "incluye_archivos": archivos_tar is not None,
        "aviso_archivos": aviso_archivos,
        "volcado_bytes": len(volcado),
    }
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as paquete:
        paquete.writestr("manifiesto.json", json.dumps(manifiesto, ensure_ascii=False, indent=2))
        paquete.writestr("base_datos.dump", volcado)
        if archivos_tar is not None:
            paquete.writestr("archivos.tar", archivos_tar)
    paquete_bytes = memoria.getvalue()

    print("Cifrando paquete con sobre híbrido post-cuántico...", flush=True)
    sobre = Boveda().cifrar(paquete_bytes)
    salida.write_text(sobre, encoding="utf-8")
    try:
        os.chmod(salida, 0o600)
    except OSError:
        pass
    digest = hashlib.sha256(paquete_bytes).hexdigest()
    print(json.dumps({"archivo": str(salida), "bytes_cifrados": salida.stat().st_size, "sha256_paquete": digest, "manifiesto": manifiesto}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2)
