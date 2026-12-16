"""Almacenamiento local de archivos por empresa (interfaz simple para M2).

En M3 se sustituye o complementa con volumen persistente / S3. Cada archivo
queda bajo ``<AUDITORIA_ARCHIVOS>/<empresa>/<trabajo>/<nombre-seguro>``.
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from pathlib import Path


def _base() -> Path:
    return Path(os.environ.get("AUDITORIA_ARCHIVOS", str(Path(__file__).resolve().parent.parent / "datos" / "archivos")))


def maximo_bytes() -> int:
    try:
        megas = int(os.environ.get("AUDITORIA_MAX_ARCHIVO_MB", "200"))
    except ValueError:
        megas = 200
    return max(1, min(megas, 2048)) * 1024 * 1024


def nombre_seguro(nombre: str) -> str:
    original = os.path.basename((nombre or "archivo").replace("\\", "/"))
    original = unicodedata.normalize("NFKD", original).encode("ascii", "ignore").decode("ascii")
    limpio = re.sub(r"[^A-Za-z0-9._-]+", "_", original).strip("._") or "archivo"
    return limpio[:120]


def guardar(tenant_id: str, trabajo_id: str, nombre: str, datos: bytes) -> dict:
    """Guarda el contenido y devuelve metadatos con ruta relativa segura."""
    if len(datos) > maximo_bytes():
        raise ValueError(f"El archivo supera el máximo de {maximo_bytes() // (1024 * 1024)} MB.")
    seguro = nombre_seguro(nombre)
    relativa = Path(str(tenant_id)) / str(trabajo_id) / seguro
    destino = (_base() / relativa).resolve()
    raiz = _base().resolve()
    if raiz not in destino.parents:
        raise ValueError("Ruta de archivo inválida.")
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(datos)
    return {
        "ruta_relativa": relativa.as_posix(),
        "nombre_original": os.path.basename((nombre or "archivo").replace("\\", "/"))[:200],
        "tamano": len(datos),
        "sha256": hashlib.sha256(datos).hexdigest(),
    }


def resolver(ruta_relativa: str) -> Path:
    raiz = _base().resolve()
    destino = (raiz / ruta_relativa).resolve()
    if destino != raiz and raiz not in destino.parents:
        raise ValueError("La ruta del archivo queda fuera del almacén.")
    if not destino.is_file():
        raise FileNotFoundError(f"No existe el archivo del trabajo: {ruta_relativa}")
    return destino
