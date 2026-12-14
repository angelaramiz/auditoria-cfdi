"""Categorización contable: reglas primero, IA solo si no hay regla."""

from __future__ import annotations

from dominio import Factura, Hallazgo

# Catálogo simplificado. En producción viene de la base por tenant.
REGLAS_CLAVE = {
    "81111500": "601-001 Desarrollo de software",
    "81111800": "601-002 Servicios de TI",
    "43211500": "602-001 Equipo de cómputo",
    "50131600": "603-001 Consumibles de cómputo",
    "80111600": "604-001 Servicios profesionales",
    "78102200": "605-001 Mensajería y paquetería",
    "90121500": "606-001 Viajes y viáticos",
}

REGLAS_TEXTO = {
    "software": "601-001 Desarrollo de software",
    "licencia": "601-001 Desarrollo de software",
    "consultor": "604-001 Servicios profesionales",
    "honorario": "604-001 Servicios profesionales",
    "flete": "605-001 Mensajería y paquetería",
    "envio": "605-001 Mensajería y paquetería",
    "hotel": "606-001 Viajes y viáticos",
}


def clasificar(factura: Factura) -> tuple[str | None, Hallazgo | None]:
    """Devuelve la cuenta propuesta y, si no hay certeza, un hallazgo para el fiscalista."""
    for concepto in factura.conceptos:
        cuenta = REGLAS_CLAVE.get(concepto.clave_prod_serv)
        if cuenta:
            return cuenta, None

    for concepto in factura.conceptos:
        texto = concepto.descripcion.lower()
        for palabra, cuenta in REGLAS_TEXTO.items():
            if palabra in texto:
                return cuenta, None

    return None, Hallazgo(
        "CAT_SIN_REGLA",
        "ALERTA",
        "Sin regla contable para esta clave de producto o descripción.",
        "regla asignada",
        "ninguna",
        "fiscalista",
        "clasificar a mano y crear la regla",
    )
