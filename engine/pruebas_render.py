"""render.yaml: fusionar no publica y ningún servicio depende de auditoria-db.

    python pruebas_render.py
"""

from __future__ import annotations

import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
RENDER = pathlib.Path(__file__).resolve().parent.parent / "render.yaml"
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(f"  {'ok   ' if condicion else 'FALLA'} {mensaje}")
    if not condicion:
        FALLOS.append(mensaje)


def servicios(texto: str) -> dict[str, str]:
    """Bloque de cada servicio web, activo o comentado, sin comentarios sueltos."""
    lineas = [re.sub(r"^#(?= )", "", linea) for linea in texto.splitlines()]
    bloques = re.split(r"(?m)^  - type: web\n", "\n".join(lineas))[1:]
    return {re.search(r"(?m)^    name: (\S+)", b).group(1): b for b in bloques}


def main() -> int:
    texto = RENDER.read_text(encoding="utf-8")
    encontrados = servicios(texto)
    revisar(set(encontrados) == {"auditoria-cfdi", "contabilidad-cfdi"}, f"están los dos servicios ({sorted(encontrados)})")
    for nombre, bloque in encontrados.items():
        publicar = re.findall(r"(?m)^    (autoDeploy|autoDeployTrigger): *(\S+)", bloque)
        revisar(publicar == [("autoDeploy", "false")], f"{nombre}: fusionar no publica ({publicar})")
        revisar(not re.search(r"(?m)^ +fromDatabase:", bloque), f"{nombre}: no toma la conexión de una base de Render")
        for variable in ("DATABASE_URL", "AUDITORIA_IDENTIDAD_URL"):
            valor = re.search(rf"(?m)^      - key: {variable}\n        (.+)$", bloque)
            revisar(bool(valor) and valor.group(1).strip() == "sync: false", f"{nombre}: {variable} se captura a mano en el panel")
    revisar(not re.search(r"postgres(ql)?://", texto), "no hay cadenas de conexión en el archivo")
    print(f"\n{'Todo pasa' if not FALLOS else f'{len(FALLOS)} fallas'}")
    return 1 if FALLOS else 0


if __name__ == "__main__":
    sys.exit(main())
