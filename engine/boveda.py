"""Fachada de la bóveda para secretos pequeños (MFA, CIEC, llaves).

La llave vive fuera de la base: en ``AUDITORIA_BOVEDA_LLAVE`` (32 bytes en
base64 o frase larga) o, en desarrollo, derivada de una constante local. En
producción el entorno es obligatorio y el arranque falla si falta.

Los sobres llevan algoritmo y ``kid`` para rotar llaves sin reescribir todo de
golpe (ver ``cripto.py``).
"""

from __future__ import annotations

from functools import lru_cache

from cripto import Boveda


@lru_cache(maxsize=1)
def boveda() -> Boveda:
    return Boveda()


def cifrar_secreto(texto: str) -> str:
    if not isinstance(texto, str) or not texto:
        raise ValueError("No hay secreto que cifrar.")
    return boveda().cifrar_texto(texto)


def descifrar_secreto(sobre: str) -> str:
    if not isinstance(sobre, str) or not sobre:
        raise ValueError("No hay sobre que descifrar.")
    return boveda().descifrar_texto(sobre)


def es_sobre(valor: str | None) -> bool:
    return boveda().es_sobre(valor)
