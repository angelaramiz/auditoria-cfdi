#!/usr/bin/env python3
"""Prueba de humo de una API ya levantada.

    python scripts/humo.py --url http://127.0.0.1:8080
    python scripts/humo.py --url https://auditoria.empresa.local --inseguro

Comprueba /salud, /docs y que /api/v1/facturas exija sesión. Sale con código 0
solo si las tres cosas responden como se espera.
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import urllib.error
import urllib.request


def _abrir(url: str, *, inseguro: bool, timeout: float = 8.0) -> tuple[int, bytes]:
    contexto = None
    if url.startswith("https://") and inseguro:
        contexto = ssl._create_unverified_context()  # solo para certificado interno de prueba
    peticion = urllib.request.Request(url, headers={"User-Agent": "auditoria-cfdi-humo/1"})
    try:
        with urllib.request.urlopen(peticion, timeout=timeout, context=contexto) as respuesta:
            return respuesta.status, respuesta.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Prueba de humo de Auditoría CFDI")
    analizador.add_argument("--url", default="http://127.0.0.1:8080")
    analizador.add_argument("--inseguro", action="store_true", help="Acepta certificado TLS interno")
    opciones = analizador.parse_args(argv)
    base = opciones.url.rstrip("/")
    fallos = 0

    try:
        codigo, cuerpo = _abrir(f"{base}/salud", inseguro=opciones.inseguro)
        datos = json.loads(cuerpo.decode("utf-8"))
        ok = codigo == 200 and datos.get("estado") == "ok"
        print(f"{'ok   ' if ok else 'FALLA'} /salud -> {codigo} {datos}")
        fallos += 0 if ok else 1
    except Exception as error:  # noqa: BLE001
        print(f"FALLA /salud -> {error}")
        fallos += 1

    try:
        codigo, _ = _abrir(f"{base}/docs", inseguro=opciones.inseguro)
        ok = codigo == 200
        print(f"{'ok   ' if ok else 'FALLA'} /docs -> {codigo}")
        fallos += 0 if ok else 1
    except Exception as error:  # noqa: BLE001
        print(f"FALLA /docs -> {error}")
        fallos += 1

    try:
        codigo, _ = _abrir(f"{base}/api/v1/facturas", inseguro=opciones.inseguro)
        ok = codigo == 401
        print(f"{'ok   ' if ok else 'FALLA'} /api/v1/facturas sin sesión -> {codigo} (esperado 401)")
        fallos += 0 if ok else 1
    except Exception as error:  # noqa: BLE001
        print(f"FALLA /api/v1/facturas -> {error}")
        fallos += 1

    return 1 if fallos else 0


if __name__ == "__main__":
    raise SystemExit(main())
