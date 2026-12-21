"""Acceso a datos con aislamiento por empresa.

La seguridad no la pone Python: la pone Postgres con RLS. Este mÃ³dulo solo se
asegura de abrir cada transacciÃ³n con el tenant correcto. Si alguien olvida
ponerlo, la consulta devuelve cero filas, no las de otra empresa.

Requiere psycopg 3:  pip install "psycopg[binary]"
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from decimal import Decimal
from typing import Iterator
from uuid import UUID, uuid4

try:
    import psycopg
except ImportError as error:  # pragma: no cover
    raise SystemExit('Falta el conector. Instala con: pip install "psycopg[binary]"') from error

DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria",
)


class Repositorio:
    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or DSN

    # --- sesiÃ³n ---------------------------------------------------------
    @contextmanager
    def sesion(self, tenant_id: str | UUID | None = None, elevado: bool = False) -> Iterator[psycopg.Connection]:
        """Abre una transacciÃ³n con el tenant fijado.

        Se cambia al rol de aplicaciÃ³n para que RLS aplique de verdad: un
        superusuario verÃ­a todas las filas. `elevado=True` se usa solo para
        tareas de aprovisionamiento, como borrar una empresa de prueba.
        """
        with psycopg.connect(self.dsn) as conexion:
            if not elevado:
                with conexion.cursor() as cursor:
                    cursor.execute("SET ROLE rol_app")
            if tenant_id:
                with conexion.cursor() as cursor:
                    cursor.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            yield conexion

    # --- empresas -------------------------------------------------------
    def crear_empresa(self, nombre: str, rfc: str) -> UUID:
        """El id se genera antes de insertar.

        Hace falta porque RETURNING exige visibilidad de la fila nueva, y la
        polÃ­tica de lectura solo deja ver la empresa de la sesiÃ³n.
        """
        nuevo_id = uuid4()
        with self.sesion(nuevo_id) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO tenants (id, nombre, rfc) VALUES (%s, %s, %s) RETURNING id",
                    (str(nuevo_id), nombre, rfc),
                )
                return cursor.fetchone()[0]

    def nombre_empresa(self, tenant_id: str | UUID) -> str | None:
        with self.sesion(tenant_id) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("SELECT nombre FROM tenants WHERE id = %s", (str(tenant_id),))
                fila = cursor.fetchone()
                return fila[0] if fila else None

    # --- facturas -------------------------------------------------------
    def guardar_factura(self, tenant_id: str | UUID, factura: dict) -> UUID:
        with self.sesion(tenant_id) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO facturas (
                        tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
                        fecha, moneda, tipo_cambio, metodo_pago, forma_pago, subtotal,
                        descuento, total, iva_trasladado, iva_retenido, isr_retenido, ieps,
                        estatus_sat, uuid_relacionado, xml_hash
                    ) VALUES (
                        %(tenant_id)s, %(uuid_cfdi)s, %(tipo)s, %(rfc_emisor)s, %(nombre_emisor)s,
                        %(rfc_receptor)s, %(fecha)s, %(moneda)s, %(tipo_cambio)s, %(metodo_pago)s,
                        %(forma_pago)s, %(subtotal)s, %(descuento)s, %(total)s, %(iva_trasladado)s,
                        %(iva_retenido)s, %(isr_retenido)s, %(ieps)s, %(estatus_sat)s,
                        %(uuid_relacionado)s, %(xml_hash)s
                    )
                    ON CONFLICT (tenant_id, uuid_cfdi) DO UPDATE SET
                        total = EXCLUDED.total,
                        -- Preserva el estatus consultado al SAT (cancelada/no encontrada)
                        -- si el guardado solo aporta el "vigente" por omisión.
                        estatus_sat = CASE
                            WHEN EXCLUDED.estatus_sat = 'vigente' AND facturas.estatus_sat <> 'vigente'
                            THEN facturas.estatus_sat
                            ELSE EXCLUDED.estatus_sat
                        END
                    RETURNING id
                    """,
                    {**factura, "tenant_id": str(tenant_id)},
                )
                return cursor.fetchone()[0]

    def listar_facturas(self, tenant_id: str | UUID) -> list[dict]:
        with self.sesion(tenant_id) as conexion:
            with conexion.cursor(row_factory=psycopg.rows.dict_row) as cursor:
                cursor.execute(
                    """
                    SELECT uuid_cfdi, nombre_emisor, rfc_emisor, fecha, total, estatus_sat
                    FROM facturas
                    ORDER BY fecha DESC
                    """
                )
                return list(cursor.fetchall())

    def contar_facturas(self, tenant_id: str | UUID | None) -> int:
        """Cuenta lo que la sesiÃ³n puede ver. Sin tenant, debe ser 0."""
        with self.sesion(tenant_id) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM facturas")
                return cursor.fetchone()[0]

    def borrar_empresa(self, tenant_id: str | UUID) -> None:
        """Aprovisionamiento, no operaciÃ³n de negocio: va sin RLS."""
        with self.sesion(elevado=True) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("DELETE FROM tenants WHERE id = %s", (str(tenant_id),))


def factura_de_ejemplo(uuid_cfdi: str, total: Decimal | str, emisor: str = "PROVEEDOR SA") -> dict:
    return {
        "uuid_cfdi": uuid_cfdi,
        "tipo": "I",
        "rfc_emisor": "NDI150203K21",
        "nombre_emisor": emisor,
        "rfc_receptor": "GHA180912Q34",
        "fecha": "2026-11-20",
        "moneda": "MXN",
        "tipo_cambio": 1,
        "metodo_pago": "PUE",
        "forma_pago": "03",
        "subtotal": Decimal("1000.00"),
        "descuento": Decimal("0.00"),
        "total": Decimal(str(total)),
        "iva_trasladado": Decimal("160.00"),
        "iva_retenido": Decimal("0.00"),
        "isr_retenido": Decimal("0.00"),
        "ieps": Decimal("0.00"),
        "estatus_sat": "vigente",
        "uuid_relacionado": None,
        "xml_hash": None,
    }
