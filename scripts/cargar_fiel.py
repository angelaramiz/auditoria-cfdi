"""Carga la e.firma (.cer/.key) de un contribuyente en la bóveda por la API.

La contraseña de la llave se pide por consola (no va en argumentos ni en el
historial). El script valida localmente la pareja .cer/.key con ``fiel.py`` y
envía los archivos a ``PUT /api/v1/boveda/fiel``, que vuelve a validar en el
servidor antes de cifrar y guardar. Requiere una sesión con rol administrador
o fiscalista y un token temporal ``X-Autorizacion`` de la acción
``fiel:reemplazar`` (cuatro ojos) emitido para la huella SHA-256 de la pareja
.cer/.key. El script no crea la solicitud ni el token.

Uso::

    $env:AUDITORIA_SESION = "<token de sesión>"
    $env:AUDITORIA_AUTORIZACION = "<token temporal de un solo uso>"
    python scripts/cargar_fiel.py --cer ruta/fiel.cer --key ruta/fiel.key --rfc GHA180912Q34

Opcional: ``--servidor http://127.0.0.1:8080`` (o variable ``AUDITORIA_URL``).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import pathlib
import sys

RAIZ = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "engine"))

import fiel as modulo_fiel  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Carga la e.firma a la bóveda por la API.")
    parser.add_argument("--cer", required=True, help="Archivo .cer de la e.firma")
    parser.add_argument("--key", required=True, help="Archivo .key de la e.firma")
    parser.add_argument("--rfc", required=True, help="RFC del contribuyente")
    parser.add_argument("--servidor", default=os.environ.get("AUDITORIA_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--solo-validar", action="store_true", help="Valida la e.firma sin enviarla a la bóveda")
    opciones = parser.parse_args(argv)

    try:
        cer = pathlib.Path(opciones.cer).read_bytes()
        key = pathlib.Path(opciones.key).read_bytes()
    except OSError as error:
        print(f"No se pudo leer el archivo: {error}", file=sys.stderr)
        return 1
    password = getpass.getpass("Contraseña de la llave privada .key: ")
    try:
        credencial = modulo_fiel.cargar_fiel(cer, key, password, rfc=opciones.rfc)
    except modulo_fiel.ErrorFiel as error:
        print(f"e.firma inválida: {error}", file=sys.stderr)
        return 1
    print(
        f"e.firma válida: RFC {credencial.rfc}, titular {credencial.titular}, "
        f"vigente hasta {credencial.vigente_hasta.date().isoformat()}."
    )
    if opciones.solo_validar:
        return 0

    sesion = os.environ.get("AUDITORIA_SESION", "").strip()
    autorizacion = os.environ.get("AUDITORIA_AUTORIZACION", "").strip()
    if not sesion or not autorizacion:
        print(
            "Faltan AUDITORIA_SESION (token de sesión) y AUDITORIA_AUTORIZACION "
            "(token temporal de la acción fiel:reemplazar).",
            file=sys.stderr,
        )
        return 2
    cuerpo = {
        "cer_base64": base64.b64encode(cer).decode("ascii"),
        "key_base64": base64.b64encode(key).decode("ascii"),
        "password": password,
    }
    try:
        import httpx

        respuesta = httpx.put(
            f"{opciones.servidor.rstrip('/')}/api/v1/boveda/fiel",
            headers={
                "Authorization": f"Bearer {sesion}",
                "X-Autorizacion": autorizacion,
                "Content-Type": "application/json",
            },
            content=json.dumps(cuerpo),
            timeout=30.0,
        )
    except Exception as error:  # noqa: BLE001
        print(f"No se pudo conectar con el servidor: {error}", file=sys.stderr)
        return 1
    if respuesta.status_code not in (200, 201):
        detalle = "sin detalle"
        try:
            cuerpo_error = respuesta.json().get("detail")
        except Exception:  # noqa: BLE001 - respuesta no JSON
            cuerpo_error = None
        if isinstance(cuerpo_error, str) and cuerpo_error:
            detalle = cuerpo_error
        elif isinstance(cuerpo_error, list):
            partes = []
            for item in cuerpo_error:
                if not isinstance(item, dict):
                    continue
                campo = ".".join(str(p) for p in item.get("loc", []))
                motivo = str(item.get("msg", ""))
                partes.append(f"{campo}: {motivo}" if campo else motivo)
            if partes:
                detalle = "; ".join(partes)
        print(f"El servidor rechazó la carga ({respuesta.status_code}): {detalle}", file=sys.stderr)
        return 1
    datos = respuesta.json().get("secreto", {})
    print(
        f"e.firma guardada cifrada en la bóveda: tipo {datos.get('tipo')}, "
        f"huella {datos.get('huella_sha256')}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
