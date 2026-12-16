"""Pruebas de la ingesta a PostgreSQL: parser, base y aislamiento juntos.

    docker compose up -d db
    python engine/pruebas_ingesta.py

Necesita DATABASE_URL. Deja la base limpia de datos de prueba al terminar.
"""

from __future__ import annotations

import os
import sys
from uuid import UUID

sys.stdout.reconfigure(encoding="utf-8")

try:
    import psycopg
except ImportError:
    print('Falta psycopg. Instala con: pip install "psycopg[binary]"')
    raise SystemExit(2)

from cargador import cargar
from ingesta import guardar_lote
from repositorio import Repositorio

AQUI = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(AQUI, "fixtures_cfdi")
RFC_EMPRESA = "GHA180912Q34"

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def contar(repo: Repositorio, tenant: UUID | None, tabla: str, donde: str = "") -> int:
    consulta = f"SELECT count(*) FROM {tabla}"
    if donde:
        consulta += f" WHERE {donde}"
    with repo.sesion(tenant) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(consulta)
            return cursor.fetchone()[0]


def main() -> None:
    repo = Repositorio()
    empresa = repo.crear_empresa("Grupo Halcón", RFC_EMPRESA)
    otra = repo.crear_empresa("Farmacias del Norte", "FDM200101AB1")

    lote = cargar(FIXTURES, tenant_rfc=RFC_EMPRESA)

    print("Primera importación")
    primero = guardar_lote(repo, empresa, lote)
    revisar(primero["facturas_guardadas"] == 11, f"guarda 11 facturas (guardó {primero['facturas_guardadas']})")
    revisar(primero["conceptos_guardados"] == 10, f"guarda 10 conceptos (guardó {primero['conceptos_guardados']})")
    revisar(primero["complementos_guardados"] == 2, "guarda 2 complementos de pago")

    revisar(contar(repo, empresa, "facturas") == 11, "la tabla facturas tiene 11 filas")
    revisar(contar(repo, empresa, "conceptos") == 10, "la tabla conceptos tiene 10 filas")
    revisar(contar(repo, empresa, "complementos_pago") == 2, "dos complementos en la tabla")
    revisar(contar(repo, empresa, "doctos_pago") == 2, "dos documentos relacionados")
    revisar(contar(repo, empresa, "importaciones") == 1, "un registro de importación")
    revisar(contar(repo, empresa, "importacion_archivos") == 16, "dieciséis archivos con su resultado")
    revisar(contar(repo, empresa, "auditorias") == 11, "una auditoría guardada por factura")
    revisar(contar(repo, empresa, "hallazgos") > 0, "los hallazgos de las seis puertas quedan guardados")

    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                "SELECT total, nombre_emisor, xml_hash FROM facturas WHERE uuid_cfdi = %s",
                ("11111111-1111-1111-1111-111111111111",),
            )
            total, emisor, huella = cursor.fetchone()
    revisar(str(total) == "1160.00", "el total guardado es exacto, sin flotantes")
    revisar(emisor == "NUBE DIGITAL SA DE CV", "guarda el nombre del emisor")
    revisar(bool(huella) and len(huella) == 64, "guarda la huella del XML")

    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                "SELECT estado, codigos FROM importacion_archivos WHERE nombre LIKE '11%'"
            )
            estado, codigos = cursor.fetchone()
    revisar(estado == "RECHAZADO", "el archivo con entidad externa queda como rechazado")
    revisar("XML_ENTIDAD_PROHIBIDA" in codigos, "guarda el código del hallazgo")

    print("\nSegunda importación del mismo lote")
    guardar_lote(repo, empresa, lote)
    revisar(contar(repo, empresa, "facturas") == 11, "no duplica facturas")
    revisar(contar(repo, empresa, "conceptos") == 10, "no duplica conceptos")
    revisar(contar(repo, empresa, "doctos_pago") == 2, "no duplica documentos de pago")
    revisar(contar(repo, empresa, "importaciones") == 2, "deja rastro de las dos importaciones")
    revisar(contar(repo, empresa, "importacion_archivos") == 32, "guarda los 16 archivos de cada lote")
    revisar(contar(repo, empresa, "auditorias") == 22, "la reimportación deja su nueva foto de auditoría")

    print("\nAislamiento")
    revisar(contar(repo, otra, "facturas") == 0, "la otra empresa no ve facturas")
    revisar(contar(repo, otra, "importaciones") == 0, "la otra empresa no ve importaciones")
    revisar(contar(repo, None, "facturas") == 0, "sin tenant en la sesión no se ve nada")

    print("\nLimpieza")
    repo.borrar_empresa(empresa)
    repo.borrar_empresa(otra)
    revisar(contar(repo, None, "facturas") == 0, "al borrar la empresa se van sus facturas")
    revisar(contar(repo, None, "importacion_archivos") == 0, "y sus archivos de importación")

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Ingesta verificada")


if __name__ == "__main__":
    main()
