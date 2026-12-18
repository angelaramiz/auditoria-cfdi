"""Siembra y limpia la empresa de prueba para las pruebas E2E del escritorio.

Uso (lo llama la suite de Playwright; tambien se puede correr a mano):

    python escritorio/e2e/preparar.py preparar --rfc ZZA261218AB1 --fixture ruta.xml
    python escritorio/e2e/preparar.py alterar  --rfc ZZA261218AB1 --uuid <uuid>
    python escritorio/e2e/preparar.py restaurar --rfc ZZA261218AB1 --uuid <uuid>
    python escritorio/e2e/preparar.py limpiar  --rfc ZZA261218AB1

Trabaja sobre la misma base que la API (DATABASE_URL o POSTGRES_PASSWORD de
.env). Crea una empresa aislada con un RFC unico por corrida, copia el CFDI 4.0
de ejemplo cambiando solo el RFC receptor para que la empresa sea la receptora,
y permite alterar la copia local del IVA trasladado para provocar una
contradiccion real desde la pantalla de fuente de verdad.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

RAIZ_REPO = pathlib.Path(__file__).resolve().parents[2]
MOTOR = RAIZ_REPO / "engine"
FIXTURE_BASE = MOTOR / "fixtures_cfdi" / "01_pue_correcta.xml"
RFC_FIXTURE = "GHA180912Q34"
PASSWORD = "Prueba-E2E-2026!"
USUARIOS = (
    ("administrador", "admin@e2e.mx", "Admin E2E"),
    ("capturista", "capturista@e2e.mx", "Capturista E2E"),
)


def _dsn() -> str:
    dsn = os.environ.get("DATABASE_URL")
    if dsn:
        return dsn
    env = RAIZ_REPO / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    raise SystemExit("Falta DATABASE_URL o POSTGRES_PASSWORD en .env para las pruebas E2E.")


def _conectar():
    import psycopg

    return psycopg.connect(_dsn())


def _borrar_empresa(rfc: str) -> None:
    with _conectar() as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def _tenant_id(con, rfc: str) -> str:
    fila = con.execute("SELECT id FROM tenants WHERE rfc = %s", (rfc,)).fetchone()
    if not fila:
        raise SystemExit(f"No existe la empresa de prueba {rfc}. Corriste 'preparar' primero?")
    return str(fila[0])


def preparar(args: argparse.Namespace) -> dict:
    sys.path.insert(0, str(MOTOR))
    os.environ["DATABASE_URL"] = _dsn()
    import api_cli

    rfc = args.rfc.strip().upper()
    _borrar_empresa(rfc)
    nombre = args.nombre or f"Prueba E2E {rfc}"
    api_cli.crear_empresa(nombre, rfc)
    correos: dict[str, str] = {}
    for rol, email, nombre_usuario in USUARIOS:
        api_cli.crear_usuario(rfc, email, nombre_usuario, rol, PASSWORD)
        correos[rol] = email

    xml = FIXTURE_BASE.read_text(encoding="utf-8").replace(RFC_FIXTURE, rfc)
    uuid = re.search(r'UUID="([0-9a-f-]{36})"', xml)
    fecha = re.search(r'Fecha="(\d{4})-(\d{2})-\d{2}', xml)
    if not uuid or not fecha:
        raise SystemExit("El CFDI de ejemplo no tiene UUID o Fecha legibles.")
    destino = pathlib.Path(args.fixture).resolve()
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(xml, encoding="utf-8", newline="\n")

    return {
        "rfc": rfc,
        "empresa": nombre,
        "password": PASSWORD,
        "usuarios": correos,
        "fixture": {
            "ruta": str(destino),
            "nombre": destino.name,
            "uuid": uuid.group(1),
            "anio": int(fecha.group(1)),
            "mes": int(fecha.group(2)),
        },
    }


def cambiar_iva(args: argparse.Namespace, valor: str) -> dict:
    rfc = args.rfc.strip().upper()
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        cursor = con.execute(
            "UPDATE facturas SET iva_trasladado = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
            (valor, tenant_id, args.uuid),
        )
        if cursor.rowcount != 1:
            raise SystemExit(f"No se actualizo la factura {args.uuid} de {rfc} (filas: {cursor.rowcount}).")
    return {"ok": True, "rfc": rfc, "uuid": args.uuid, "iva_trasladado": valor}


def limpiar(args: argparse.Namespace) -> dict:
    rfc = args.rfc.strip().upper()
    _borrar_empresa(rfc)
    return {"ok": True, "rfc": rfc}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Datos de prueba para las E2E del escritorio.")
    ordenes = parser.add_subparsers(dest="orden", required=True)

    p_prep = ordenes.add_parser("preparar")
    p_prep.add_argument("--rfc", required=True)
    p_prep.add_argument("--nombre")
    p_prep.add_argument("--fixture", required=True)

    for nombre in ("alterar", "restaurar"):
        p_iva = ordenes.add_parser(nombre)
        p_iva.add_argument("--rfc", required=True)
        p_iva.add_argument("--uuid", required=True)

    p_limpiar = ordenes.add_parser("limpiar")
    p_limpiar.add_argument("--rfc", required=True)

    args = parser.parse_args(argv)
    try:
        if args.orden == "preparar":
            datos = preparar(args)
        elif args.orden == "alterar":
            datos = cambiar_iva(args, "160.01")
        elif args.orden == "restaurar":
            datos = cambiar_iva(args, "160.00")
        else:
            datos = limpiar(args)
    except Exception as error:  # noqa: BLE001
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(json.dumps(datos, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
