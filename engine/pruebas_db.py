"""Pruebas de aislamiento entre empresas. Requieren la base levantada.

    docker compose up -d db
    python engine/pruebas_db.py
"""

from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

try:
    import psycopg
except ImportError:
    print("Falta psycopg. Instala con: pip install \"psycopg[binary]\"")
    raise SystemExit(2)

from repositorio import Repositorio, factura_de_ejemplo

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def main() -> None:
    repo = Repositorio()

    print("Preparación")
    a = repo.crear_empresa("Constructora Halcón", "GHA180912Q34")
    b = repo.crear_empresa("Farmacias del Norte", "FDN200101AB1")
    revisar(a != b, "se crean dos empresas distintas")

    repo.guardar_factura(a, factura_de_ejemplo("AAA11111-1111-1111-1111-111111111111", "1160.00", "Proveedor de A"))
    repo.guardar_factura(b, factura_de_ejemplo("BBB22222-2222-2222-2222-222222222222", "2320.00", "Proveedor de B"))

    print("\nAislamiento de lectura")
    filas_a = repo.listar_facturas(a)
    filas_b = repo.listar_facturas(b)
    revisar(len(filas_a) == 1, "la empresa A ve exactamente su factura")
    revisar(filas_a[0]["nombre_emisor"] == "Proveedor de A", "A no ve la factura de B")
    revisar(len(filas_b) == 1, "la empresa B ve exactamente su factura")
    revisar(filas_b[0]["nombre_emisor"] == "Proveedor de B", "B no ve la factura de A")

    print("\nFail closed")
    revisar(repo.contar_facturas(None) == 0, "sin tenant en la sesión no se ve nada")

    print("\nEscritura cruzada")
    try:
        repo.guardar_factura(a, {
            **factura_de_ejemplo("CCC33333-3333-3333-3333-333333333333", "999.00"),
            "tenant_id": str(b),
        })
        # El tenant_id del diccionario se ignora: se usa el de la sesión.
        revisar(repo.contar_facturas(a) == 2, "la escritura se fuerza al tenant de la sesión")
    except psycopg.Error:
        revisar(True, "la escritura cruzada fue rechazada por la política")

    try:
        with repo.sesion(a) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO facturas (tenant_id, uuid_cfdi, rfc_emisor, nombre_emisor, rfc_receptor, fecha, metodo_pago, forma_pago, subtotal, total) "
                    "VALUES (%s, %s, 'X', 'X', 'Y', now(), 'PUE', '03', 1, 1)",
                    (str(b), "DDD44444-4444-4444-4444-444444444444"),
                )
        revisar(False, "RLS dejó insertar a nombre de otra empresa")
    except psycopg.errors.InsufficientPrivilege:
        revisar(True, "RLS bloquea insertar a nombre de otra empresa")

    print("\nLimpieza")
    repo.borrar_empresa(a)
    repo.borrar_empresa(b)
    revisar(repo.contar_facturas(None) == 0, "al borrar la empresa se borran sus facturas")

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Aislamiento verificado")


if __name__ == "__main__":
    main()
