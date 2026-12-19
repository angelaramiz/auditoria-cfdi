"""Identidad del servicio que corre esta instancia del motor.

El mismo código y la misma imagen pueden atender dos productos independientes:

- ``auditoria``: auditoría fiscal de CFDI (facturas, excepciones, IVA, banco,
  fuente de verdad). Es el servicio por omisión.
- ``contabilidad``: sistema contable para fiscalistas (catálogo de cuentas,
  clasificación, pólizas, resultados, alertas y conciliación de resultados).

Cada servicio tiene su propia base de datos, su propio worker, su propia API y
su propio escritorio. Se elige con la variable de entorno
``AUDITORIA_SERVICIO``.
"""

from __future__ import annotations

import os

SERVICIOS = ("auditoria", "contabilidad")

NOMBRES = {
    "auditoria": "Auditoría CFDI",
    "contabilidad": "Contabilidad CFDI",
}

DESCRIPCIONES = {
    "auditoria": "Auditoría fiscal y contable de CFDI",
    "contabilidad": "Contabilidad, clasificación, resultados y alertas fiscales",
}

# El otro servicio con el que se puede enlazar cada producto.
SERVICIO_PAR = {"auditoria": "contabilidad", "contabilidad": "auditoria"}


def servicio_actual() -> str:
    """Servicio configurado en esta instancia (por omisión ``auditoria``)."""
    valor = (os.environ.get("AUDITORIA_SERVICIO") or "auditoria").strip().lower()
    return valor if valor in SERVICIOS else "auditoria"


def es_auditoria() -> bool:
    return servicio_actual() == "auditoria"


def es_contabilidad() -> bool:
    return servicio_actual() == "contabilidad"


def nombre_servicio(servicio: str | None = None) -> str:
    return NOMBRES.get(servicio or servicio_actual(), NOMBRES["auditoria"])
