"""Aritmética de dinero exacta. Un solo lugar para redondear.

Reglas del proyecto, en código:

1. Ningún importe pasa por ``float``. Se acepta ``Decimal``, ``int`` o texto.
2. Todo se redondea a centavos con ``ROUND_HALF_UP``, una sola vez y al final.
3. Las sumas se hacen en centavos enteros (``int``): no hay deriva posible.
4. Las conversiones de moneda se hacen con ``Fraction`` (racional exacto) y se
   redondean al centavo cuando se reportan. Así ``ImpPagado / EquivalenciaDR``
   no arrastra el error de una división decimal periódica.

Los importes del CFDI se manejan a 2 decimales. Monedas sin dos decimales
(JPY, por ejemplo) quedan fuera de este módulo a propósito: mejor no fingir
que se soportan que redondear mal en silencio.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction
import math

CENTAVO = Decimal("0.01")
CERO = Decimal("0.00")
CIEN = Decimal("100")
UNO = Decimal("1")


class TipoCambioInvalido(ValueError):
    """La moneda o el tipo de cambio no permiten una conversión exacta."""


def d(valor) -> Decimal:
    """Convierte a Decimal pasando por texto. Rechaza float y booleanos."""
    if isinstance(valor, Decimal):
        return valor
    if isinstance(valor, bool):
        raise TypeError("Un booleano no es un importe.")
    if isinstance(valor, float):
        raise TypeError("Los importes no se pasan en float; usa texto o Decimal.")
    if isinstance(valor, int):
        return Decimal(valor)
    try:
        return Decimal(str(valor).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Importe inválido: {valor!r}") from exc


def q(valor) -> Decimal:
    """Redondea a centavos con ROUND_HALF_UP."""
    return d(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def centavos(valor) -> int:
    """Redondea a centavos y devuelve el entero de centavos (half-up)."""
    return int((q(valor) * CIEN).to_integral_exact())


def de_centavos(n: int) -> Decimal:
    """Convierte un entero de centavos a Decimal con dos decimales."""
    return (Decimal(n) / CIEN).quantize(CENTAVO)


def sumar(*importes) -> Decimal:
    """Suma exacta en centavos enteros."""
    return de_centavos(sum(centavos(x) for x in importes))


def m(valor) -> str:
    """Formato de pesos para mensajes: $1,234.56"""
    return f"${q(valor):,.2f}"


def monto_texto(valor, moneda: str = "MXN") -> str:
    """Formato de un importe con su moneda, sin confundir dólares con pesos."""
    moneda = (moneda or "MXN").upper()
    if moneda == "MXN":
        return m(valor)
    return f"{moneda} {q(valor):,.2f}"


def tasa_mxn(moneda: str, tipo_cambio=UNO) -> Fraction:
    """Pesos mexicanos por una unidad de la moneda, como fracción exacta.

    Para MXN el tipo de cambio debe ser exactamente 1. Para moneda extranjera
    debe ser mayor que cero. Cualquier otra cosa es un dato inválido, no un
    cero silencioso.
    """
    moneda = (moneda or "MXN").upper()
    tc = d(tipo_cambio)
    if moneda == "MXN":
        if tc != UNO:
            raise TipoCambioInvalido(
                f"La moneda MXN debe llevar tipo de cambio 1, no {tc}."
            )
        return Fraction(1)
    if tc <= 0:
        raise TipoCambioInvalido(
            f"La moneda {moneda} necesita un tipo de cambio mayor que 0, no {tc}."
        )
    return Fraction(tc)


def fraccion_mxn(importe, moneda: str = "MXN", tipo_cambio=UNO) -> Fraction:
    """Equivalente exacto en pesos, sin redondear todavía."""
    return Fraction(d(importe)) * tasa_mxn(moneda, tipo_cambio)


def convertir_a_mxn(importe, moneda: str = "MXN", tipo_cambio=UNO) -> Decimal:
    """Equivalente en pesos redondeado a centavos con ROUND_HALF_UP."""
    return q_fraccion(fraccion_mxn(importe, moneda, tipo_cambio))


def q_fraccion(valor: Fraction) -> Decimal:
    """Redondea una fracción exacta a centavos con ROUND_HALF_UP."""
    with localcontext() as ctx:
        ctx.prec = 60
        decimal = Decimal(valor.numerator) / Decimal(valor.denominator)
        return decimal.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def piso_centavos(valor: Fraction) -> int:
    """Mayor entero de centavos que no supera la fracción exacta."""
    return math.floor(valor * 100)


def techo_centavos(valor: Fraction) -> int:
    """Menor entero de centavos que no queda por debajo de la fracción exacta."""
    return math.ceil(valor * 100)
