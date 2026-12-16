"""Alta de empresas, usuarios y MFA desde la consola del servidor.

    python api_cli.py empresa --nombre "Constructora Halcón" --rfc GHA180912Q34
    python api_cli.py usuario --empresa GHA180912Q34 --email ana@halcon.mx --nombre "Ana" --rol administrador
    python api_cli.py mfa --empresa GHA180912Q34 --email ana@halcon.mx

La contraseña se pide oculta si no se pasa con --password. Los secretos MFA
se muestran una sola vez; no se guardan en texto claro en ningún archivo.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from seguridad import ROLES, hash_password, nuevo_secreto_mfa, uri_otpauth

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"


def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DSN_POR_OMISION)


class _ConexionRol:
    """Conexión corta como rol_app, con empresa fijada si aplica."""

    def __init__(self, tenant_id: str | None = None):
        self.tenant_id = tenant_id
        self.con = None

    def __enter__(self):
        self.con = psycopg.connect(_dsn(), row_factory=dict_row)
        self.con.execute("SET ROLE rol_app")
        if self.tenant_id:
            self.con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(self.tenant_id),))
        return self.con

    def __exit__(self, tipo, valor, traza):
        try:
            if tipo is None:
                self.con.commit()
            else:
                self.con.rollback()
        finally:
            self.con.close()
        return False


def resolver_empresa(rfc: str) -> str:
    with _ConexionRol() as con:
        fila = con.execute("SELECT tenant_por_rfc(%s) AS id", ((rfc or "").strip(),)).fetchone()
    if not fila or not fila["id"]:
        raise ValueError(f"No existe una empresa con RFC {rfc!r}.")
    return str(fila["id"])


def crear_empresa(nombre: str, rfc: str) -> str:
    nombre = (nombre or "").strip()
    rfc = (rfc or "").strip().upper()
    if not nombre or not rfc:
        raise ValueError("Nombre y RFC son obligatorios.")
    nuevo_id = uuid4()
    with _ConexionRol(str(nuevo_id)) as con:
        con.execute(
            "INSERT INTO tenants (id, nombre, rfc) VALUES (%s, %s, %s)",
            (str(nuevo_id), nombre, rfc),
        )
    return str(nuevo_id)


def crear_usuario(rfc: str, email: str, nombre: str, rol: str, password: str) -> dict:
    rol = (rol or "").strip().lower()
    if rol not in ROLES:
        raise ValueError(f"Rol inválido: {rol!r}. Válidos: {', '.join(ROLES)}.")
    email = (email or "").strip().lower()
    if "@" not in email or len(email) < 5:
        raise ValueError("Correo inválido.")
    nombre = (nombre or "").strip()
    if not nombre:
        raise ValueError("El nombre es obligatorio.")
    tenant_id = resolver_empresa(rfc)
    hash_ = hash_password(password)
    with _ConexionRol(tenant_id) as con:
        fila = con.execute(
            """
            INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, email, nombre, rol
            """,
            (tenant_id, email, nombre, rol, hash_),
        ).fetchone()
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "empresa_id": tenant_id,
    }


def preparar_mfa(rfc: str, email: str) -> dict:
    tenant_id = resolver_empresa(rfc)
    email = (email or "").strip().lower()
    secreto = nuevo_secreto_mfa()
    with _ConexionRol(tenant_id) as con:
        fila = con.execute(
            """
            UPDATE usuarios SET mfa_secreto = %s, mfa_activo = false, mfa_ultimo_paso = NULL
            WHERE email = %s
            RETURNING id, email
            """,
            (secreto, email),
        ).fetchone()
    if not fila:
        raise ValueError(f"No existe el usuario {email!r} en la empresa {rfc!r}.")
    return {"secreto": secreto, "otpauth": uri_otpauth(secreto, fila["email"])}


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Alta de empresas, usuarios y MFA.")
    ordenes = analizador.add_subparsers(dest="orden", required=True)

    p_empresa = ordenes.add_parser("empresa", help="Crear una empresa")
    p_empresa.add_argument("--nombre", required=True)
    p_empresa.add_argument("--rfc", required=True)

    p_usuario = ordenes.add_parser("usuario", help="Crear un usuario en una empresa")
    p_usuario.add_argument("--empresa", required=True, help="RFC de la empresa")
    p_usuario.add_argument("--email", required=True)
    p_usuario.add_argument("--nombre", required=True)
    p_usuario.add_argument("--rol", required=True, choices=ROLES)
    p_usuario.add_argument("--password", help="Si se omite, se pide de forma oculta")

    p_mfa = ordenes.add_parser("mfa", help="Generar o reiniciar el secreto MFA de un usuario")
    p_mfa.add_argument("--empresa", required=True, help="RFC de la empresa")
    p_mfa.add_argument("--email", required=True)

    opciones = analizador.parse_args(argv)
    try:
        if opciones.orden == "empresa":
            nuevo = crear_empresa(opciones.nombre, opciones.rfc)
            print(f"Empresa creada: {nuevo}")
        elif opciones.orden == "usuario":
            password = opciones.password
            if not password:
                password = getpass.getpass("Contraseña: ")
                repetida = getpass.getpass("Repite la contraseña: ")
                if password != repetida:
                    print("Las contraseñas no coinciden.", file=sys.stderr)
                    return 2
            usuario = crear_usuario(opciones.empresa, opciones.email, opciones.nombre, opciones.rol, password)
            print(f"Usuario creado: {usuario['id']}  {usuario['email']}  ({usuario['rol']})")
        else:
            datos = preparar_mfa(opciones.empresa, opciones.email)
            print("Secreto MFA (mostrar una sola vez):")
            print(f"  {datos['secreto']}")
            print("Enlace para la app de códigos:")
            print(f"  {datos['otpauth']}")
            print("Después, activar con POST /api/v1/yo/mfa/activar y un código de 6 dígitos.")
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except psycopg.errors.UniqueViolation:
        print("ERROR: ya existe un registro con esos datos (RFC o correo repetido).", file=sys.stderr)
        return 2
    except psycopg.OperationalError as error:
        print(f"ERROR: no se pudo conectar a la base: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
