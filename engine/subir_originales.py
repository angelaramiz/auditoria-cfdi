"""Sube al almacén externo los originales que sigan en el disco del servidor.

    python subir_originales.py              # sólo dice qué haría
    python subir_originales.py --aplicar    # sube lo que falte

Con ``AUDITORIA_ALMACEN=s3`` la API lo corre una vez al arrancar, en segundo
plano. Nunca borra ni cambia el disco, ni pisa un archivo que ya esté en el
almacén con otro contenido: eso se reporta. Se puede repetir sin efecto.
"""

from __future__ import annotations

import re
import sys
import threading

import almacen

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
RE_CLAVE = re.compile(rf"{_UUID}/{_UUID}/[A-Za-z0-9._-]{{1,120}}", re.IGNORECASE)


def subir(aplicar: bool = False) -> dict:
    """Compara por huella cada original del disco con el del almacén externo."""
    resumen: dict = {"subidos": 0, "por_subir": 0, "ya_estaban": 0, "distintos": [], "fallidos": []}
    raiz = almacen.carpeta_local()
    if not raiz.is_dir():
        return resumen
    destino = almacen.deposito_externo()
    for ruta in sorted(raiz.glob("*/*/*")):
        clave = ruta.relative_to(raiz).as_posix()
        if ruta.name.startswith(".parcial-") or not RE_CLAVE.fullmatch(clave) or ruta.is_symlink() or not ruta.is_file():
            continue
        try:
            if ruta.stat().st_size > almacen.maximo_bytes():
                raise ValueError(almacen.texto_maximo())
            datos = ruta.read_bytes()
            try:
                igual = almacen.huella(destino.leer(clave)) == almacen.huella(datos)
                if igual:
                    resumen["ya_estaban"] += 1
                else:
                    resumen["distintos"].append(clave)
            except almacen.ArchivoAusente:
                if aplicar:
                    destino.escribir(clave, datos)
                    resumen["subidos"] += 1
                else:
                    resumen["por_subir"] += 1
        except (OSError, ValueError) as error:
            resumen["fallidos"].append({"archivo": clave, "motivo": str(error)[:200]})
    return resumen


def _texto(resumen: dict) -> str:
    return (
        f"Originales del disco: {resumen['subidos']} subidos, {resumen['por_subir']} por subir, "
        f"{resumen['ya_estaban']} ya estaban, {len(resumen['distintos'])} con otro contenido, "
        f"{len(resumen['fallidos'])} con error."
    )


def _al_arrancar() -> None:
    try:
        almacen.deposito_externo().comprobar()
        print(_texto(subir(aplicar=True)), flush=True)
    except Exception as error:  # noqa: BLE001 - la API sigue; el aviso queda en el registro
        print(f"Almacén de originales: {error}", file=sys.stderr, flush=True)


def iniciar_en_hilo() -> threading.Thread | None:
    """Comprueba el almacén externo y sube lo pendiente sin retrasar el arranque."""
    if not almacen.es_externo():
        return None
    hilo = threading.Thread(target=_al_arrancar, name="subir-originales", daemon=True)
    hilo.start()
    return hilo


def main(argv: list[str]) -> int:
    if argv not in ([], ["--aplicar"]):
        print("Uso: python subir_originales.py [--aplicar]", file=sys.stderr)
        return 2
    try:
        if not almacen.es_externo():
            raise almacen.ErrorAlmacen("AUDITORIA_ALMACEN no apunta a un almacén externo; no hay a dónde subir.")
        if argv:
            almacen.deposito_externo().comprobar()
        resumen = subir(aplicar=bool(argv))
    except (OSError, ValueError) as error:
        print(f"FALLA: {error}", file=sys.stderr)
        return 1
    print(_texto(resumen))
    for clave in resumen["distintos"]:
        print(f"  otro contenido, no se tocó: {clave}")
    for falla in resumen["fallidos"]:
        print(f"  error: {falla['archivo']}: {falla['motivo']}")
    return 1 if resumen["distintos"] or resumen["fallidos"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
