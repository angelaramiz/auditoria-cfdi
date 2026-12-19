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

from boveda import cifrar_secreto
from seguridad import (
    ROLES,
    VIGENCIA_RECUPERACION,
    hash_password,
    huella_token,
    nuevo_secreto_mfa,
    nuevo_token_recuperacion,
    uri_otpauth,
)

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
            (cifrar_secreto(secreto), email),
        ).fetchone()
    if not fila:
        raise ValueError(f"No existe el usuario {email!r} en la empresa {rfc!r}.")
    return {"secreto": secreto, "otpauth": uri_otpauth(secreto, fila["email"])}


def crear_recuperacion(rfc: str, email: str) -> dict:
    """Emite un token de un solo uso para que el usuario restablezca su contraseña.

    Se entrega en consola al administrador; el usuario lo canjea en
    ``POST /api/v1/recuperacion``. En la base solo queda su SHA-256.
    """
    tenant_id = resolver_empresa(rfc)
    email = (email or "").strip().lower()
    token = nuevo_token_recuperacion()
    with _ConexionRol(tenant_id) as con:
        usuario = con.execute("SELECT id, email FROM usuarios WHERE email = %s", (email,)).fetchone()
        if not usuario:
            raise ValueError(f"No existe el usuario {email!r} en la empresa {rfc!r}.")
        fila = con.execute(
            """
            INSERT INTO recuperaciones_password (tenant_id, usuario_id, token_hash, expira_en)
            VALUES (%s, %s, %s, now() + make_interval(secs => %s))
            RETURNING expira_en
            """,
            (tenant_id, usuario["id"], huella_token(token), VIGENCIA_RECUPERACION),
        ).fetchone()
    return {"token": token, "expira_en": fila["expira_en"], "email": email}


def crear_tecnico(email: str, nombre: str, password: str, *, con_mfa: bool = False) -> dict:
    """Crea o actualiza un técnico del panel de soporte (ámbito proveedor)."""
    email = (email or "").strip().lower()
    if "@" not in email or len(email) < 5:
        raise ValueError("Correo inválido.")
    nombre = (nombre or "").strip()
    if not nombre:
        raise ValueError("El nombre es obligatorio.")
    hash_ = hash_password(password)
    secreto = nuevo_secreto_mfa() if con_mfa else None
    sobre = cifrar_secreto(secreto) if secreto else None
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        fila = con.execute(
            """
            INSERT INTO tecnicos_soporte (email, nombre, password_hash, mfa_secreto, mfa_activo, mfa_ultimo_paso)
            VALUES (%s, %s, %s, %s, %s, NULL)
            ON CONFLICT (email) DO UPDATE SET
                nombre = EXCLUDED.nombre,
                password_hash = EXCLUDED.password_hash,
                mfa_secreto = EXCLUDED.mfa_secreto,
                mfa_activo = EXCLUDED.mfa_activo,
                mfa_ultimo_paso = NULL,
                activo = true,
                intentos_fallidos = 0,
                bloqueado_hasta = NULL
            RETURNING id, email, nombre, mfa_activo
            """,
            (email, nombre, hash_, sobre, bool(secreto)),
        ).fetchone()
    resultado = {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "mfa_activo": fila["mfa_activo"],
    }
    if secreto:
        resultado["secreto"] = secreto
        resultado["otpauth"] = uri_otpauth(secreto, email, "Soporte CFDI")
    return resultado


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Alta de empresas, usuarios, técnicos de soporte y MFA.")
    ordenes = analizador.add_subparsers(dest="orden", required=True)

    p_tecnico = ordenes.add_parser("tecnico", help="Crear o actualizar un técnico del panel de soporte")
    p_tecnico.add_argument("--email", required=True)
    p_tecnico.add_argument("--nombre", required=True)
    p_tecnico.add_argument("--password", help="Si se omite, se pide de forma oculta")
    p_tecnico.add_argument("--mfa", action="store_true", help="Activar TOTP y mostrar el secreto una sola vez")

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

    p_rec = ordenes.add_parser("recuperar", help="Emitir un token temporal para restablecer contraseña")
    p_rec.add_argument("--empresa", required=True, help="RFC de la empresa")
    p_rec.add_argument("--email", required=True)

    opciones = analizador.parse_args(argv)
    try:
        if opciones.orden == "tecnico":
            password = opciones.password
            if not password:
                password = getpass.getpass("Contraseña: ")
                repetida = getpass.getpass("Repite la contraseña: ")
                if password != repetida:
                    print("Las contraseñas no coinciden.", file=sys.stderr)
                    return 2
            datos = crear_tecnico(opciones.email, opciones.nombre, password, con_mfa=opciones.mfa)
            print(f"Técnico de soporte guardado: {datos['email']}  ({datos['nombre']})  MFA: {'activo' if datos['mfa_activo'] else 'sin MFA'}")
            if datos.get("secreto"):
                print("Secreto MFA del técnico (mostrar una sola vez):")
                print(f"  {datos['secreto']}")
                print(f"  {datos['otpauth']}")
        elif opciones.orden == "empresa":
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
        elif opciones.orden == "mfa":
            datos = preparar_mfa(opciones.empresa, opciones.email)
            print("Secreto MFA (mostrar una sola vez):")
            print(f"  {datos['secreto']}")
            print("Enlace para la app de códigos:")
            print(f"  {datos['otpauth']}")
            print("Después, activar con POST /api/v1/yo/mfa/activar y un código de 6 dígitos.")
        else:
            datos = crear_recuperacion(opciones.empresa, opciones.email)
            print("Token de recuperación (mostrar una sola vez; vence en 30 minutos):")
            print(f"  {datos['token']}")
            print("El usuario lo canjea en POST /api/v1/recuperacion con su nueva contraseña.")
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
