"""Sube al almacén externo los originales que sigan en el disco del servidor.

    python subir_originales.py              # sólo dice qué haría
    python subir_originales.py --aplicar    # sube lo que falte

Con ``AUDITORIA_ALMACEN=s3`` la API y el worker lo corren al arrancar, en
segundo plano: comprueban que el bucket sea privado, suben lo pendiente y repiten
la comprobación cada cierto tiempo. El worker no toma trabajos hasta que termina
la primera subida. Nunca borra ni cambia el disco, ni pisa un archivo que ya esté
en el almacén con otro contenido: eso se reporta. Se puede repetir sin efecto.
"""

from __future__ import annotations

import re
import sys
import threading
import time

import almacen

REINTENTO = 20.0  # segundos entre intentos mientras algo falle
REVISION = 600.0  # segundos entre comprobaciones cuando todo está bien

_candado = threading.Lock()
_vigilante: threading.Thread | None = None
_subido = threading.Event()  # la primera subida de este proceso terminó

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
RE_CLAVE = re.compile(rf"{_UUID}/{_UUID}/[A-Za-z0-9._-]{{1,120}}", re.IGNORECASE)


def subir(aplicar: bool = False) -> dict:
    """Compara por huella cada original del disco con el del almacén externo."""
    from almacen_s3 import AlmacenSinRespuesta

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
                actual = destino.leer(clave)
            except almacen.ArchivoAusente:
                if not aplicar:
                    resumen["por_subir"] += 1
                    continue
                if destino.crear(clave, datos):
                    resumen["subidos"] += 1
                    continue
                actual = destino.leer(clave)  # otro proceso lo subió mientras tanto
            if almacen.huella(actual) == almacen.huella(datos):
                resumen["ya_estaban"] += 1
            else:
                resumen["distintos"].append(clave)
        except (OSError, ValueError) as error:
            resumen["fallidos"].append({
                "archivo": clave, "motivo": str(error)[:200], "reintentar": isinstance(error, AlmacenSinRespuesta),
            })
    return resumen


def _texto(resumen: dict) -> str:
    return (
        f"Originales del disco: {resumen['subidos']} subidos, {resumen['por_subir']} por subir, "
        f"{resumen['ya_estaban']} ya estaban, {len(resumen['distintos'])} con otro contenido, "
        f"{len(resumen['fallidos'])} con error."
    )


def listo() -> bool:
    """True si ya no hay originales pendientes de subir que el worker daría por perdidos."""
    return not almacen.es_externo() or _subido.is_set()


def preparar() -> None:
    """Comprueba el bucket y, la primera vez, sube lo pendiente. Lanza si debe repetirse."""
    if not almacen.es_externo():
        return
    destino = almacen.deposito_externo()
    destino.comprobar()
    if _subido.is_set():
        return
    resumen = subir(aplicar=True)
    print(_texto(resumen), flush=True)
    if any(f["reintentar"] for f in resumen["fallidos"]):
        raise almacen.ErrorAlmacen("No se terminaron de subir los originales del disco; se reintentará.")
    if resumen["fallidos"]:
        # Rechazos de un archivo en particular no detienen la cola, salvo que
        # en realidad haya fallado el bucket completo.
        destino.comprobar()
    if resumen["fallidos"] or resumen["distintos"]:
        print("Hay originales que no se subieron; `python subir_originales.py` dice cuáles.", file=sys.stderr, flush=True)
    _subido.set()


def _vigilar() -> None:
    aviso = ""
    while almacen.es_externo():
        try:
            preparar()
            if aviso:
                print("Almacén de originales: ya responde y es privado.", flush=True)
            aviso, espera = "", REVISION
        except Exception as error:  # noqa: BLE001 - el servicio sigue sin guardar; se reintenta
            if str(error) != aviso:
                aviso = str(error)
                print(f"Almacén de originales: {aviso}", file=sys.stderr, flush=True)
            espera = REINTENTO
        time.sleep(espera)


def iniciar_en_hilo() -> threading.Thread | None:
    """Prepara y vigila el almacén externo sin retrasar el arranque. Un hilo por proceso."""
    global _vigilante
    if not almacen.es_externo():
        return None
    with _candado:
        if _vigilante is None or not _vigilante.is_alive():
            _vigilante = threading.Thread(target=_vigilar, name="subir-originales", daemon=True)
            _vigilante.start()
        return _vigilante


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
