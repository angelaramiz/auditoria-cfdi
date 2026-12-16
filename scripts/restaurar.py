#!/usr/bin/env python3
"""Prueba de restauración de un respaldo cifrado (sin tocar producción).

    python scripts/restaurar.py --entrada respaldos/auditoria-AAAAMMDD-HHMMSS.pqc
    python scripts/restaurar.py --entrada respaldo.pqc --solo-verificar

Descifra con la bóveda híbrida, valida el ZIP, crea una base temporal en el
contenedor de PostgreSQL del compose, restaura el volcado, muestra conteos y
borra la base temporal. Con `--archivos-destino` extrae también los archivos.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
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


def _docker(args: list[str], *, entrada: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=str(RAIZ),
        input=entrada,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _extraer_tar(datos: bytes, destino: Path) -> int:
    destino = destino.resolve()
    destino.mkdir(parents=True, exist_ok=True)
    extraidos = 0
    with tarfile.open(fileobj=io.BytesIO(datos), mode="r:*") as tar:
        for miembro in tar.getmembers():
            if not miembro.isfile():
                continue
            nombre = miembro.name.replace("\\", "/")
            if nombre.startswith("/") or ".." in nombre.split("/"):
                continue
            salida = (destino / nombre).resolve()
            if destino not in salida.parents:
                continue
            salida.parent.mkdir(parents=True, exist_ok=True)
            origen = tar.extractfile(miembro)
            if origen is not None:
                salida.write_bytes(origen.read())
                extraidos += 1
    return extraidos


def main(argv: list[str] | None = None) -> int:
    _cargar_env_local()
    from cripto import Boveda

    analizador = argparse.ArgumentParser(description="Prueba de restauración de un respaldo de Auditoría CFDI.")
    analizador.add_argument("--entrada", required=True, help="Archivo .pqc generado por scripts/respaldo.py")
    analizador.add_argument("--base-destino", default="auditoria_restauracion", help="Base temporal de prueba")
    analizador.add_argument("--usuario", default="auditoria")
    analizador.add_argument("--solo-verificar", action="store_true", help="Solo descifra y lista el contenido, sin conectar a Docker")
    analizador.add_argument("--archivos-destino", default=None, help="Carpeta donde extraer los archivos del respaldo")
    analizador.add_argument("--conservar", action="store_true", help="No borra la base temporal al terminar")
    opciones = analizador.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", opciones.base_destino):
        print("ERROR: nombre de base temporal inválido.", file=sys.stderr)
        return 2
    ruta = Path(opciones.entrada)
    if not ruta.is_file():
        print(f"ERROR: no existe {ruta}", file=sys.stderr)
        return 2

    print("Descifrando sobre híbrido...", flush=True)
    try:
        paquete_bytes = Boveda().descifrar(ruta.read_text(encoding="utf-8").strip())
    except Exception as error:  # noqa: BLE001
        print(f"ERROR: no se pudo descifrar el respaldo con la llave actual: {error}", file=sys.stderr)
        return 2

    with zipfile.ZipFile(io.BytesIO(paquete_bytes)) as paquete:
        nombres = paquete.namelist()
        manifiesto = json.loads(paquete.read("manifiesto.json").decode("utf-8"))
        volcado = paquete.read("base_datos.dump")
        archivos_tar = paquete.read("archivos.tar") if "archivos.tar" in nombres else None
    print(json.dumps({"manifiesto": manifiesto, "contenido": nombres}, ensure_ascii=False, indent=2))
    if opciones.solo_verificar:
        print("Sobre válido y contenido legible (sin restaurar).")
        return 0

    base = opciones.base_destino
    limpiar = _docker(
        ["exec", "-T", "db", "psql", "-U", opciones.usuario, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", f"DROP DATABASE IF EXISTS {base}"]
    )
    crear = _docker(
        ["exec", "-T", "db", "psql", "-U", opciones.usuario, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", f"CREATE DATABASE {base}"]
    )
    if crear.returncode != 0:
        print("ERROR: no se pudo crear la base temporal:", (crear.stderr or crear.stdout).decode("utf-8", "replace"), file=sys.stderr)
        return 2

    try:
        print(f"Restaurando en la base temporal {base}...", flush=True)
        restauracion = _docker(
            ["exec", "-T", "db", "pg_restore", "-U", opciones.usuario, "-d", base, "--no-owner", "--no-privileges", "--exit-on-error"],
            entrada=volcado,
        )
        if restauracion.returncode != 0:
            print("ERROR: pg_restore falló:", (restauracion.stderr or restauracion.stdout).decode("utf-8", "replace")[-1500:], file=sys.stderr)
            return 2
        conteo = _docker(
            [
                "exec", "-T", "db", "psql", "-U", opciones.usuario, "-d", base, "-tAc",
                "SELECT 'facturas='||(SELECT count(*) FROM facturas)||', usuarios='||(SELECT count(*) FROM usuarios)"
                "||', auditorias='||(SELECT count(*) FROM auditorias)||', hallazgos='||(SELECT count(*) FROM hallazgos)",
            ]
        )
        print("Conteo en base restaurada:", (conteo.stdout or b"").decode("utf-8", "replace").strip())
        if archivos_tar is not None and opciones.archivos_destino:
            extraidos = _extraer_tar(archivos_tar, Path(opciones.archivos_destino))
            print(f"Archivos extraídos: {extraidos} en {Path(opciones.archivos_destino).resolve()}")
        print("Restauración de prueba verificada.")
        return 0
    finally:
        if not opciones.conservar:
            _docker(
                ["exec", "-T", "db", "psql", "-U", opciones.usuario, "-d", "postgres", "-c", f"DROP DATABASE IF EXISTS {base}"]
            )


if __name__ == "__main__":
    raise SystemExit(main())
