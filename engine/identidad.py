"""Identidad base compartida por Auditoría CFDI y Contabilidad CFDI.

La cuenta de una persona existe sin empresa: correo, contraseña, MFA TOTP,
passkeys y sus dispositivos de confianza (el teléfono que aprueba en las PWAs).
Solo después, un técnico con rol Dev instala uno o ambos servicios, y Soporte
da de alta la empresa, sube los datos fiscales y vincula la cuenta a esa
empresa con un rol.

Vive en su propia base PostgreSQL (por omisión ``identidad`` en la misma
instancia que los servicios; ver ``db/migraciones_identidad/``). Se configura
con ``AUDITORIA_IDENTIDAD_URL`` o se deriva de ``DATABASE_URL`` cambiando el
nombre de la base por ``identidad``; si no se puede crear, se degrada a usar la
base del propio servicio para no dejar la API sin arrancar.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import secrets
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
from psycopg.rows import dict_row

import avisos_pwa
import webauthn as W
from boveda import cifrar_secreto, descifrar_secreto, es_sobre
from seguridad import (
    MAX_INTENTOS_LOGIN,
    MINUTOS_BLOQUEO_LOGIN,
    ROLES,
    hash_password,
    huella_token,
    nuevo_desafio_webauthn,
    nuevo_secreto_mfa,
    qr_svg,
    uri_otpauth,
    verificar_password,
    verificar_totp,
)
from servicio import SERVICIOS, servicio_actual

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
ROLES_TECNICO = ("soporte", "dev", "admin")
NOMBRE_BASE_IDENTIDAD = "identidad"
RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACIONES_IDENTIDAD = RAIZ / "db" / "migraciones_identidad"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VIGENCIA_VINCULACION_MIN = 15

_URL: str | None = None
_ESQUEMA_LISTO = False
_LOCK = threading.Lock()


class ErrorIdentidad(Exception):
    """Error de identidad con mensaje para la persona y código HTTP sugerido."""

    def __init__(self, mensaje: str, status: int = 400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status


# --- conexión ---------------------------------------------------------------
def reiniciar_url() -> None:
    """Olvida la URL resuelta (pruebas o cambio de entorno)."""
    global _URL, _ESQUEMA_LISTO
    _URL = None
    _ESQUEMA_LISTO = False


def url_identidad() -> str:
    global _URL
    if _URL:
        return _URL
    explicita = (os.environ.get("AUDITORIA_IDENTIDAD_URL") or "").strip()
    if explicita:
        _URL = explicita
        return _URL
    base = os.environ.get("DATABASE_URL", DSN_POR_OMISION)
    partes = urlsplit(base)
    nombre = (os.environ.get("AUDITORIA_IDENTIDAD_DB") or NOMBRE_BASE_IDENTIDAD).strip()
    actual = partes.path.lstrip("/")
    if actual == nombre:
        _URL = base
        return _URL
    candidata = urlunsplit((partes.scheme, partes.netloc, "/" + nombre, partes.query, ""))
    try:
        with psycopg.connect(candidata, connect_timeout=5):
            pass
    except psycopg.OperationalError:
        try:
            with psycopg.connect(base, autocommit=True, connect_timeout=5) as con:
                existe = con.execute("SELECT 1 FROM pg_database WHERE datname = %s", (nombre,)).fetchone()
                if not existe:
                    con.execute(f'CREATE DATABASE "{nombre}"')
        except Exception:  # noqa: BLE001
            # Sin permiso para crear bases: la identidad vive en la base del servicio.
            candidata = base
    _URL = candidata
    return _URL


def asegurar() -> None:
    """Crea el esquema de identidad si hace falta (idempotente, con candado)."""
    global _ESQUEMA_LISTO
    if _ESQUEMA_LISTO:
        return
    with _LOCK:
        if _ESQUEMA_LISTO:
            return
        url = url_identidad()
        archivos = sorted(MIGRACIONES_IDENTIDAD.glob("*.sql"))
        with psycopg.connect(url, autocommit=True, row_factory=dict_row) as con:
            con.execute("SELECT pg_advisory_lock(742027)")
            try:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS identidad_migraciones (
                        nombre      text PRIMARY KEY,
                        aplicada_en timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
                aplicadas = {f["nombre"] for f in con.execute("SELECT nombre FROM identidad_migraciones")}
                for archivo in archivos:
                    if archivo.name in aplicadas:
                        continue
                    with con.transaction():
                        con.execute(archivo.read_text(encoding="utf-8"))
                        con.execute("INSERT INTO identidad_migraciones (nombre) VALUES (%s)", (archivo.name,))
            finally:
                con.execute("SELECT pg_advisory_unlock(742027)")
        _ESQUEMA_LISTO = True


@contextmanager
def conexion() -> Iterator[dict]:
    asegurar()
    with psycopg.connect(url_identidad(), row_factory=dict_row) as con:
        yield con


def _horas_sesion() -> int:
    try:
        horas = int(os.environ.get("AUDITORIA_SESION_HORAS", "12"))
    except ValueError:
        horas = 12
    return max(1, min(horas, 168))


def _max_intentos() -> int:
    try:
        return max(1, int(os.environ.get("AUDITORIA_MAX_INTENTOS", str(MAX_INTENTOS_LOGIN))))
    except ValueError:
        return MAX_INTENTOS_LOGIN


def _minutos_bloqueo() -> int:
    try:
        return max(1, int(os.environ.get("AUDITORIA_BLOQUEO_MIN", str(MINUTOS_BLOQUEO_LOGIN))))
    except ValueError:
        return MINUTOS_BLOQUEO_LOGIN


def _dias_recordar() -> int:
    try:
        dias = int(os.environ.get("AUDITORIA_RECORDAR_DIAS", "90"))
    except ValueError:
        dias = 90
    return max(1, min(dias, 365))


def _dias_sesion_persistente() -> int:
    try:
        dias = int(os.environ.get("AUDITORIA_SESION_PERSISTENTE_DIAS", "30"))
    except ValueError:
        dias = 30
    return max(1, min(dias, 365))


def _dias_sesion_persistente_max() -> int:
    """Vigencia máxima absoluta de una sesión persistente desde su creación."""
    try:
        dias = int(os.environ.get("AUDITORIA_SESION_PERSISTENTE_MAX_DIAS", "90"))
    except ValueError:
        dias = 90
    return max(1, min(dias, 365))


def url_servicio(servicio: str) -> str:
    """URL pública de un servicio (para armar los enlaces de vinculación)."""
    valor = (os.environ.get(f"AUDITORIA_URL_{servicio.upper()}") or "").strip()
    if valor:
        return valor.rstrip("/")
    if (os.environ.get("AUDITORIA_ENTORNO") or "").strip().lower() in ("produccion", "production"):
        return "https://auditoria-cfdi.onrender.com" if servicio == "auditoria" else "https://contabilidad-cfdi.onrender.com"
    return "http://localhost:8080" if servicio == "auditoria" else "http://localhost:8081"


def url_instalador(servicio: str) -> str | None:
    valor = (os.environ.get(f"AUDITORIA_INSTALADOR_{servicio.upper()}") or "").strip()
    return valor or None


# --- utilidades -------------------------------------------------------------
def _secreto_mfa(sobre: str | None) -> str | None:
    if not sobre:
        return None
    if es_sobre(sobre):
        try:
            return descifrar_secreto(sobre)
        except Exception:  # noqa: BLE001
            return None
    return sobre


def registrar_evento(
    con,
    evento: str,
    *,
    cuenta_id: str | None = None,
    tecnico_id: str | None = None,
    servicio: str | None = None,
    detalle: dict | None = None,
) -> None:
    con.execute(
        "INSERT INTO identidad_eventos (cuenta_id, tecnico_id, servicio, evento, detalle) VALUES (%s, %s, %s, %s, %s::jsonb)",
        (cuenta_id, tecnico_id, servicio, evento, json.dumps(detalle or {}, ensure_ascii=False)),
    )


def normalizar_email(email: str) -> str:
    limpio = (email or "").strip().lower()
    if not EMAIL_RE.fullmatch(limpio) or len(limpio) > 320:
        raise ErrorIdentidad("Correo inválido.", 400)
    return limpio


def validar_nombre(nombre: str) -> str:
    limpio = (nombre or "").strip()
    if not limpio:
        raise ErrorIdentidad("El nombre es obligatorio.", 400)
    return limpio[:200]


def cuenta_publica(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "mfa_activo": fila["mfa_activo"],
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat(),
    }


def tecnico_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "mfa_activo": fila["mfa_activo"],
    }


# --- cuentas base -----------------------------------------------------------
def crear_cuenta(con, email: str, nombre: str, password: str, *, activo: bool = True, tecnico_id: str | None = None) -> dict:
    email = normalizar_email(email)
    nombre = validar_nombre(nombre)
    try:
        hash_ = hash_password(password or "")
    except ValueError as error:
        raise ErrorIdentidad(str(error), 400) from error
    existente = con.execute("SELECT id FROM cuentas WHERE email = %s", (email,)).fetchone()
    if existente:
        raise ErrorIdentidad("Ya existe una cuenta con ese correo.", 409)
    fila = con.execute(
        """
        INSERT INTO cuentas (email, nombre, password_hash, activo)
        VALUES (%s, %s, %s, %s)
        RETURNING id, email, nombre, mfa_activo, activo, creado_en, password_hash
        """,
        (email, nombre, hash_, activo),
    ).fetchone()
    registrar_evento(con, "cuenta_creada", cuenta_id=str(fila["id"]), tecnico_id=tecnico_id, detalle={"email": email})
    return fila


def _normalizar_uuid(valor: object) -> str | None:
    """Devuelve la forma canónica del UUID o None si no es un UUID canónico.

    Acepta mayúsculas y minúsculas en la forma 8-4-4-4-12, pero rechaza
    prefijos como ``urn:uuid:`` que ``uuid.UUID`` acepta y PostgreSQL no.
    """
    if not isinstance(valor, str):
        return None
    if valor != valor.strip():
        return None
    texto = valor.lower()
    try:
        canonico = str(uuid.UUID(texto))
    except (ValueError, AttributeError, TypeError):
        return None
    return canonico if texto == canonico else None


def _es_uuid(valor: object) -> bool:
    return _normalizar_uuid(valor) is not None


def obtener_cuenta(con, cuenta_id: str) -> dict:
    cuenta_id = _normalizar_uuid(cuenta_id)
    if not cuenta_id:
        raise ErrorIdentidad("Cuenta no encontrada.", 404)
    fila = con.execute("SELECT * FROM cuentas WHERE id = %s", (cuenta_id,)).fetchone()
    if not fila:
        raise ErrorIdentidad("Cuenta no encontrada.", 404)
    return fila


def actualizar_cuenta(con, cuenta_id: str, *, nombre: str | None = None, activo: bool | None = None) -> dict:
    fila = obtener_cuenta(con, cuenta_id)
    nuevo_nombre = validar_nombre(nombre) if nombre is not None else fila["nombre"]
    nuevo_activo = bool(activo) if activo is not None else fila["activo"]
    fila = con.execute(
        "UPDATE cuentas SET nombre = %s, activo = %s, actualizado_en = now() WHERE id = %s "
        "RETURNING id, email, nombre, mfa_activo, activo, creado_en",
        (nuevo_nombre, nuevo_activo, cuenta_id),
    ).fetchone()
    if activo is False:
        con.execute("UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL", (cuenta_id,))
    return fila


def eliminar_cuenta(con, cuenta_id: str, *, tecnico: dict | None = None) -> dict:
    """Borra la cuenta base y sus accesos (sesiones, passkeys, MFA, servicios y membresías).

    Las empresas, su bóveda y sus usuarios locales no se borran: solo se pierde la
    membresía de esta cuenta, para que otra cuenta pueda vincularlas después.
    """
    fila = obtener_cuenta(con, cuenta_id)
    resumen = {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
    }
    con.execute(
        "INSERT INTO identidad_eventos (cuenta_id, tecnico_id, evento, detalle) VALUES (%s, %s, %s, %s::jsonb)",
        (
            cuenta_id,
            (tecnico or {}).get("tecnico_id") or (tecnico or {}).get("id"),
            "cuenta_eliminada",
            json.dumps({**resumen, "tecnico": (tecnico or {}).get("email")}, ensure_ascii=False),
        ),
    )
    con.execute("DELETE FROM cuentas WHERE id = %s", (cuenta_id,))
    return resumen


def restablecer_password_cuenta(con, cuenta_id: str, nueva: str) -> None:
    obtener_cuenta(con, cuenta_id)
    try:
        nuevo_hash = hash_password(nueva or "")
    except ValueError as error:
        raise ErrorIdentidad(str(error), 400) from error
    con.execute(
        "UPDATE cuentas SET password_hash = %s, intentos_fallidos = 0, bloqueado_hasta = NULL, actualizado_en = now() WHERE id = %s",
        (nuevo_hash, cuenta_id),
    )
    con.execute("UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL", (cuenta_id,))
    con.execute("UPDATE cuentas_recordados SET revocado_en = now() WHERE cuenta_id = %s AND revocado_en IS NULL", (cuenta_id,))
    registrar_evento(con, "password_restablecida", cuenta_id=cuenta_id)


def restablecer_segundo_factor_cuenta(
    con,
    cuenta_id: str,
    *,
    tecnico_id: str | None = None,
    conservar_sesion_id: str | None = None,
) -> dict:
    """Revoca passkeys, dispositivos, TOTP y sesiones por intervención de Soporte.

    Sirve para recuperar el acceso cuando la persona perdió su teléfono o su
    único factor. Deja la cuenta sin ningún segundo factor para que, tras
    verificar su identidad por el canal de soporte, pueda entrar con contraseña
    y hacer el alta inicial de un factor nuevo.
    """
    obtener_cuenta(con, cuenta_id)
    passkeys = con.execute(
        """
        UPDATE cuentas_credenciales SET revocado_en = now()
         WHERE cuenta_id = %s AND revocado_en IS NULL
        """,
        (cuenta_id,),
    ).rowcount
    con.execute(
        "UPDATE cuentas_dispositivos SET estado = 'revocado', confiable = false, revocado_en = now() "
        "WHERE cuenta_id = %s AND revocado_en IS NULL",
        (cuenta_id,),
    )
    con.execute(
        "UPDATE cuentas_vinculaciones SET usado_en = now() WHERE cuenta_id = %s AND usado_en IS NULL",
        (cuenta_id,),
    )
    con.execute(
        "UPDATE cuentas SET mfa_activo = false, mfa_secreto = NULL, mfa_ultimo_paso = NULL, actualizado_en = now() WHERE id = %s",
        (cuenta_id,),
    )
    if conservar_sesion_id:
        con.execute(
            "UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL AND id <> %s",
            (cuenta_id, conservar_sesion_id),
        )
    else:
        con.execute(
            "UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL",
            (cuenta_id,),
        )
    con.execute(
        "UPDATE cuentas_recordados SET revocado_en = now() WHERE cuenta_id = %s AND revocado_en IS NULL",
        (cuenta_id,),
    )
    registrar_evento(
        con,
        "segundo_factor_restablecido",
        cuenta_id=cuenta_id,
        tecnico_id=tecnico_id,
        detalle={"passkeys_revocadas": int(passkeys or 0), "por": "soporte"},
    )
    return {"ok": True, "cuenta_id": cuenta_id, "passkeys_revocadas": int(passkeys or 0)}


def cambiar_password_cuenta(con, cuenta_id: str, actual: str, nueva: str, *, conservar_sesion_id: str | None = None) -> None:
    fila = con.execute("SELECT password_hash FROM cuentas WHERE id = %s FOR UPDATE", (cuenta_id,)).fetchone()
    if not fila or not verificar_password(actual or "", fila["password_hash"]):
        raise ErrorIdentidad("La contraseña actual no es correcta.", 400)
    try:
        nuevo_hash = hash_password(nueva or "")
    except ValueError as error:
        raise ErrorIdentidad(str(error), 400) from error
    con.execute("UPDATE cuentas SET password_hash = %s, actualizado_en = now() WHERE id = %s", (nuevo_hash, cuenta_id))
    if conservar_sesion_id:
        con.execute(
            "UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL AND id <> %s",
            (cuenta_id, conservar_sesion_id),
        )
    else:
        con.execute("UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL", (cuenta_id,))
    con.execute("UPDATE cuentas_recordados SET revocado_en = now() WHERE cuenta_id = %s AND revocado_en IS NULL", (cuenta_id,))
    registrar_evento(con, "password_cambiada", cuenta_id=cuenta_id)


def crear_sesion_cuenta(
    con,
    cuenta_id: str,
    *,
    horas: int | None = None,
    segundo_factor: bool = True,
    persistente: bool = False,
    dispositivo_id: str | None = None,
    credencial_id: str | None = None,
) -> dict:
    """Crea una sesión opaca de la cuenta base.

    Con ``persistente=True`` vence tras varios días de inactividad (no a las
    horas fijas) y ``cuenta_por_token`` vuelve a extender el plazo con cada uso,
    sin rebasar la vida máxima absoluta. Si la sesión nace de una passkey, se
    liga a su dispositivo y credencial para que revocarlos cierre la sesión.
    """
    token = secrets.token_urlsafe(32)
    if persistente:
        dias_inactividad = min(_dias_sesion_persistente(), _dias_sesion_persistente_max())
        fila = con.execute(
            """
            INSERT INTO cuentas_sesiones
                (cuenta_id, token_hash, expira_en, segundo_factor, persistente, dispositivo_id, credencial_id)
            VALUES (%s, %s, now() + make_interval(days => %s), %s, true, %s, %s)
            RETURNING id, expira_en, persistente
            """,
            (cuenta_id, huella_token(token), dias_inactividad, bool(segundo_factor), dispositivo_id, credencial_id),
        ).fetchone()
    else:
        fila = con.execute(
            """
            INSERT INTO cuentas_sesiones
                (cuenta_id, token_hash, expira_en, segundo_factor, persistente, dispositivo_id, credencial_id)
            VALUES (%s, %s, now() + make_interval(hours => %s), %s, false, %s, %s)
            RETURNING id, expira_en, persistente
            """,
            (cuenta_id, huella_token(token), horas or _horas_sesion(), bool(segundo_factor), dispositivo_id, credencial_id),
        ).fetchone()
    return {
        "token": token,
        "expira_en": fila["expira_en"].isoformat(),
        "sesion_id": str(fila["id"]),
        "persistente": bool(fila["persistente"]),
    }


def marcar_sesion_segundo_factor(con, sesion_id: str) -> None:
    """Promueve a sesion completa una sesion de alta tras activar MFA o passkey."""
    con.execute("UPDATE cuentas_sesiones SET segundo_factor = true WHERE id = %s", (str(sesion_id),))


def cuenta_por_token(con, token: str) -> dict | None:
    if not token:
        return None
    fila = con.execute(
        """
        UPDATE cuentas_sesiones s
           SET ultima_actividad = now(),
               expira_en = CASE
                   WHEN s.persistente THEN LEAST(
                       GREATEST(s.expira_en, now() + make_interval(days => %s)),
                       s.creada_en + make_interval(days => %s)
                   )
                   ELSE s.expira_en
               END
          FROM cuentas c
         WHERE s.token_hash = %s AND s.cuenta_id = c.id
           AND s.revocada_en IS NULL AND s.expira_en > now() AND c.activo
           AND (NOT s.persistente OR s.creada_en + make_interval(days => %s) > now())
        RETURNING c.*, s.id AS sesion_id, s.expira_en AS sesion_expira_en,
                  s.segundo_factor AS sesion_segundo_factor,
                  s.persistente AS sesion_persistente
        """,
        (_dias_sesion_persistente(), _dias_sesion_persistente_max(), huella_token(token), _dias_sesion_persistente_max()),
    ).fetchone()
    return fila


def cerrar_sesion_cuenta(con, token: str) -> None:
    con.execute("UPDATE cuentas_sesiones SET revocada_en = now() WHERE token_hash = %s AND revocada_en IS NULL", (huella_token(token),))


def listar_sesiones_cuenta(con, cuenta_id: str, *, sesion_actual_id: str | None = None) -> list[dict]:
    """Sesiones activas de la cuenta (sin tokens), para que la persona las revise."""
    filas = con.execute(
        """
        SELECT s.id, s.creada_en, s.expira_en, s.ultima_actividad, s.persistente,
               s.dispositivo_id, d.nombre AS dispositivo_nombre
          FROM cuentas_sesiones s
          LEFT JOIN cuentas_dispositivos d ON d.id = s.dispositivo_id
         WHERE s.cuenta_id = %s AND s.revocada_en IS NULL AND s.expira_en > now()
         ORDER BY s.ultima_actividad DESC
        """,
        (cuenta_id,),
    ).fetchall()
    return [
        {
            "id": str(f["id"]),
            "actual": bool(sesion_actual_id and str(f["id"]) == str(sesion_actual_id)),
            "creada_en": f["creada_en"].isoformat(),
            "expira_en": f["expira_en"].isoformat(),
            "ultima_actividad": f["ultima_actividad"].isoformat(),
            "persistente": bool(f["persistente"]),
            "dispositivo_id": str(f["dispositivo_id"]) if f["dispositivo_id"] else None,
            "dispositivo": f["dispositivo_nombre"],
        }
        for f in filas
    ]


def cerrar_todas_sesiones_cuenta(con, cuenta_id: str, *, conservar_sesion_id: str | None = None) -> int:
    """Revoca las sesiones activas de la cuenta; devuelve cuántas cerró."""
    if conservar_sesion_id:
        resultado = con.execute(
            "UPDATE cuentas_sesiones SET revocada_en = now() "
            "WHERE cuenta_id = %s AND revocada_en IS NULL AND id <> %s",
            (cuenta_id, str(conservar_sesion_id)),
        )
    else:
        resultado = con.execute(
            "UPDATE cuentas_sesiones SET revocada_en = now() WHERE cuenta_id = %s AND revocada_en IS NULL",
            (cuenta_id,),
        )
    return int(resultado.rowcount or 0)


# --- autenticación de la cuenta --------------------------------------------
def _credenciales_activas(con, cuenta_id: str, servicio: str | None = None) -> list[dict]:
    consulta = "SELECT * FROM cuentas_credenciales WHERE cuenta_id = %s AND revocado_en IS NULL"
    parametros: list = [cuenta_id]
    if servicio:
        consulta += " AND servicio = %s"
        parametros.append(servicio)
    consulta += " ORDER BY creado_en"
    return con.execute(consulta, tuple(parametros)).fetchall()


def _verificar_passkey_con_desafio(
    con,
    cuenta: dict,
    passkey: dict,
    *,
    servicio: str,
    proposito: str,
    referencia: str | None = None,
    permitir_descubierto: bool = False,
) -> str:
    """Verifica una aserción WebAuthn de la cuenta contra un desafío guardado. Devuelve el id de la credencial."""
    credencial_id = passkey.get("id") or passkey.get("rawId") if isinstance(passkey, dict) else None
    if not isinstance(credencial_id, str) or not credencial_id:
        raise ErrorIdentidad("Respuesta de passkey incompleta.", 400)
    guardada = con.execute(
        "SELECT * FROM cuentas_credenciales WHERE cuenta_id = %s AND servicio = %s AND credential_id = %s AND revocado_en IS NULL FOR UPDATE",
        (str(cuenta["id"]), servicio, credencial_id),
    ).fetchone()
    if not guardada:
        raise ErrorIdentidad("La passkey no está registrada para esta cuenta en este servicio.", 400)
    desafio_cliente = W.desafio_de_credential(passkey)
    if not desafio_cliente:
        raise ErrorIdentidad("La passkey no trae un desafío válido.", 400)
    filtro_cuenta = "(cuenta_id = %s OR cuenta_id IS NULL)" if permitir_descubierto else "cuenta_id = %s"
    fila = con.execute(
        f"""
        SELECT id, challenge FROM cuentas_desafios
        WHERE {filtro_cuenta} AND servicio = %s AND proposito = %s AND challenge = %s
          AND usado_en IS NULL AND expira_en > now()
          AND (referencia = %s OR (referencia IS NULL AND %s::text IS NULL))
        ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
        """,
        (str(cuenta["id"]), servicio, proposito, desafio_cliente, referencia, referencia),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("El desafío de passkey no corresponde, expiró o ya se usó.", 400)
    try:
        nuevo_contador = W.verificar_afirmacion(passkey, fila["challenge"], guardada["public_key"], guardada["sign_count"])
    except W.WebAuthnError as error:
        raise ErrorIdentidad(str(error), 400) from error
    con.execute(
        "UPDATE cuentas_credenciales SET sign_count = %s, ultimo_uso_en = now() WHERE id = %s",
        (nuevo_contador, guardada["id"]),
    )
    con.execute("UPDATE cuentas_desafios SET usado_en = now() WHERE id = %s", (fila["id"],))
    if guardada["dispositivo_id"]:
        con.execute("UPDATE cuentas_dispositivos SET ultimo_uso_en = now() WHERE id = %s", (guardada["dispositivo_id"],))
    return str(guardada["id"])


def tiene_segundo_factor(con, cuenta_id: str) -> bool:
    """True si la cuenta ya tiene TOTP activo o alguna passkey vigente."""
    fila = con.execute(
        """
        SELECT c.mfa_activo,
               EXISTS(
                   SELECT 1 FROM cuentas_credenciales p
                    WHERE p.cuenta_id = c.id AND p.revocado_en IS NULL
               ) AS tiene_passkey
          FROM cuentas c
         WHERE c.id = %s
        """,
        (str(cuenta_id),),
    ).fetchone()
    if not fila:
        return False
    return bool(fila["mfa_activo"] or fila["tiene_passkey"])


def autenticar_cuenta(con, email: str, password: str, *, codigo: str | None = None, passkey: dict | None = None, servicio: str) -> dict:
    """Valida correo, contraseña y segundo factor (TOTP o passkey).

    Si la cuenta ya tiene cualquier segundo factor (TOTP activo o al menos una
    passkey vigente), la contraseña sola no basta: hay que verificar ese factor
    en el mismo login. La sesión de alta solo se emite para cuentas que aún no
    tienen ningún factor.
    """
    email = (email or "").strip().lower()
    generico = "Correo, contraseña o código incorrectos."
    cuenta = con.execute("SELECT * FROM cuentas WHERE email = %s FOR UPDATE", (email,)).fetchone()
    if not cuenta or not cuenta["activo"]:
        raise ErrorIdentidad(generico, 401)
    ahora = datetime.now(timezone.utc)
    if cuenta["bloqueado_hasta"] and cuenta["bloqueado_hasta"] > ahora:
        restan = max(1, int((cuenta["bloqueado_hasta"] - ahora).total_seconds() // 60) + 1)
        raise ErrorIdentidad(f"Demasiados intentos. Intenta de nuevo en {restan} minuto(s).", 429)
    valido = verificar_password(password or "", cuenta["password_hash"])
    metodo = "password"
    credencial_id: str | None = None
    dispositivo_id: str | None = None
    requiere_segundo = tiene_segundo_factor(con, str(cuenta["id"]))
    if valido and requiere_segundo:
        if passkey is not None:
            try:
                credencial_id = _verificar_passkey_con_desafio(con, cuenta, passkey, servicio=servicio, proposito="acceso")
                fila_credencial = con.execute(
                    "SELECT dispositivo_id FROM cuentas_credenciales WHERE id = %s", (credencial_id,)
                ).fetchone()
                dispositivo_id = str(fila_credencial["dispositivo_id"]) if fila_credencial and fila_credencial["dispositivo_id"] else None
                metodo = "passkey"
            except ErrorIdentidad:
                valido = False
        elif cuenta["mfa_activo"]:
            secreto = _secreto_mfa(cuenta["mfa_secreto"])
            paso = verificar_totp(secreto, (codigo or "").strip(), ultimo_paso=cuenta["mfa_ultimo_paso"]) if secreto else None
            if paso is None:
                valido = False
            else:
                con.execute("UPDATE cuentas SET mfa_ultimo_paso = %s WHERE id = %s", (paso, cuenta["id"]))
                metodo = "totp"
        else:
            # La cuenta tiene passkey(s) pero no TOTP: sin aserción de passkey
            # no hay segundo factor que verificar.
            valido = False
    if not valido:
        intentos = (cuenta["intentos_fallidos"] or 0) + 1
        if intentos >= _max_intentos():
            minutos = _minutos_bloqueo()
            con.execute(
                "UPDATE cuentas SET intentos_fallidos = 0, bloqueado_hasta = now() + make_interval(mins => %s) WHERE id = %s",
                (minutos, cuenta["id"]),
            )
            registrar_evento(con, "cuenta_bloqueada", cuenta_id=str(cuenta["id"]), servicio=servicio, detalle={"intentos": intentos})
            con.commit()
            raise ErrorIdentidad(f"Demasiados intentos fallidos. La cuenta está bloqueada {minutos} minuto(s).", 429)
        con.execute("UPDATE cuentas SET intentos_fallidos = %s WHERE id = %s", (intentos, cuenta["id"]))
        registrar_evento(con, "acceso_fallido", cuenta_id=str(cuenta["id"]), servicio=servicio, detalle={"email": email[:120]})
        con.commit()
        raise ErrorIdentidad(generico, 401)
    con.execute("UPDATE cuentas SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s", (cuenta["id"],))
    registrar_evento(con, "sesion_iniciada", cuenta_id=str(cuenta["id"]), servicio=servicio, detalle={"metodo": metodo})
    return {**cuenta, "metodo": metodo, "credencial_id": credencial_id, "dispositivo_id": dispositivo_id}


def desafio_acceso_passkey(con, email: str | None, servicio: str) -> dict:
    email = (email or "").strip().lower()
    generico = "No se pudo iniciar con passkey. Entra con correo y contraseña."
    if not email:
        # Sin correo: el autenticador del dispositivo elige una passkey
        # descubrible y el servidor identifica la cuenta al verificar la firma.
        con.execute(
            "DELETE FROM cuentas_desafios WHERE cuenta_id IS NULL AND (usado_en IS NOT NULL OR expira_en < now())"
        )
        desafio = nuevo_desafio_webauthn()
        con.execute(
            """
            INSERT INTO cuentas_desafios (cuenta_id, servicio, proposito, challenge, expira_en)
            VALUES (NULL, %s, 'acceso', %s, now() + interval '5 minutes')
            """,
            (servicio, desafio),
        )
        return {"desafio": desafio, "descubrible": True, "publicKey": W.opciones_autenticacion(desafio)}
    cuenta = con.execute("SELECT * FROM cuentas WHERE email = %s AND activo", (email,)).fetchone()
    credenciales = _credenciales_activas(con, str(cuenta["id"]), servicio) if cuenta else []
    if not cuenta or not credenciales:
        raise ErrorIdentidad(generico, 401)
    desafio = nuevo_desafio_webauthn()
    con.execute(
        """
        INSERT INTO cuentas_desafios (cuenta_id, servicio, proposito, challenge, expira_en)
        VALUES (%s, %s, 'acceso', %s, now() + interval '5 minutes')
        """,
        (str(cuenta["id"]), servicio, desafio),
    )
    opciones = W.opciones_autenticacion(desafio, [{"credential_id": c["credential_id"]} for c in credenciales])
    return {"desafio": desafio, "publicKey": opciones}


def acceso_con_passkey(con, email: str | None, servicio: str, credential: dict) -> dict:
    email = (email or "").strip().lower()
    generico = "No se pudo iniciar con passkey. Entra con correo y contraseña."
    if not email:
        credencial_id = credential.get("id") or credential.get("rawId") if isinstance(credential, dict) else None
        if not isinstance(credencial_id, str) or not credencial_id:
            raise ErrorIdentidad(generico, 401)
        fila = con.execute(
            """
            SELECT c.cuenta_id
              FROM cuentas_credenciales c
              JOIN cuentas cu ON cu.id = c.cuenta_id
             WHERE c.credential_id = %s AND c.servicio = %s
               AND c.revocado_en IS NULL AND cu.activo
            """,
            (credencial_id, servicio),
        ).fetchone()
        if not fila:
            raise ErrorIdentidad(generico, 401)
        cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s", (str(fila["cuenta_id"]),)).fetchone()
        if not cuenta:
            raise ErrorIdentidad(generico, 401)
        respuesta = credential.get("response") if isinstance(credential.get("response"), dict) else {}
        user_handle = respuesta.get("userHandle")
        if user_handle and user_handle != W.b64url(str(cuenta["id"]).encode("utf-8")):
            raise ErrorIdentidad(generico, 401)
        try:
            credencial_id = _verificar_passkey_con_desafio(
                con, cuenta, credential, servicio=servicio, proposito="acceso", permitir_descubierto=True
            )
        except ErrorIdentidad as error:
            con.rollback()
            raise ErrorIdentidad(generico, 401) from error
    else:
        cuenta = con.execute("SELECT * FROM cuentas WHERE email = %s AND activo", (email,)).fetchone()
        if not cuenta:
            raise ErrorIdentidad(generico, 401)
        try:
            credencial_id = _verificar_passkey_con_desafio(con, cuenta, credential, servicio=servicio, proposito="acceso")
        except ErrorIdentidad as error:
            con.rollback()
            raise ErrorIdentidad(generico, 401) from error
    fila_credencial = con.execute(
        "SELECT dispositivo_id FROM cuentas_credenciales WHERE id = %s", (credencial_id,)
    ).fetchone()
    dispositivo_id = str(fila_credencial["dispositivo_id"]) if fila_credencial and fila_credencial["dispositivo_id"] else None
    registrar_evento(con, "sesion_iniciada", cuenta_id=str(cuenta["id"]), servicio=servicio, detalle={"metodo": "passkey"})
    return {**cuenta, "metodo": "passkey", "credencial_id": credencial_id, "dispositivo_id": dispositivo_id}


# --- MFA de la cuenta -------------------------------------------------------
def iniciar_mfa(con, cuenta_id: str) -> dict:
    cuenta = obtener_cuenta(con, cuenta_id)
    if cuenta["mfa_activo"]:
        raise ErrorIdentidad("MFA ya está activo para esta cuenta.", 409)
    secreto = nuevo_secreto_mfa()
    con.execute(
        "UPDATE cuentas SET mfa_secreto = %s, mfa_ultimo_paso = NULL, actualizado_en = now() WHERE id = %s",
        (cifrar_secreto(secreto), cuenta_id),
    )
    enlace = uri_otpauth(secreto, cuenta["email"], "Auditoria CFDI")
    return {"secreto": secreto, "otpauth": enlace, "qr_svg": qr_svg(enlace)}


def activar_mfa(con, cuenta_id: str, codigo: str) -> dict:
    cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s FOR UPDATE", (cuenta_id,)).fetchone()
    if not cuenta:
        raise ErrorIdentidad("Cuenta no encontrada.", 404)
    if not cuenta["mfa_secreto"]:
        raise ErrorIdentidad("Primero inicia el alta de MFA.", 400)
    secreto = _secreto_mfa(cuenta["mfa_secreto"])
    if not secreto:
        raise ErrorIdentidad("El secreto MFA no se pudo leer; reinicia el alta.", 400)
    paso = verificar_totp(secreto, (codigo or "").strip(), ultimo_paso=cuenta["mfa_ultimo_paso"])
    if paso is None:
        raise ErrorIdentidad("Código incorrecto o ya utilizado.", 400)
    con.execute(
        "UPDATE cuentas SET mfa_secreto = %s, mfa_activo = true, mfa_ultimo_paso = %s, actualizado_en = now() WHERE id = %s",
        (cifrar_secreto(secreto), paso, cuenta_id),
    )
    registrar_evento(con, "mfa_activado", cuenta_id=cuenta_id)
    return {"ok": True, "mfa_activo": True}


def desactivar_mfa(con, cuenta_id: str, codigo: str) -> dict:
    """Desactiva TOTP solo si la cuenta demuestra un código vigente."""
    cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s FOR UPDATE", (cuenta_id,)).fetchone()
    if not cuenta:
        raise ErrorIdentidad("Cuenta no encontrada.", 404)
    if not cuenta["mfa_activo"]:
        return {"ok": True, "mfa_activo": False}
    passkeys = con.execute(
        "SELECT count(*) AS n FROM cuentas_credenciales WHERE cuenta_id = %s AND revocado_en IS NULL", (cuenta_id,)
    ).fetchone()["n"]
    if not passkeys:
        raise ErrorIdentidad("No puedes desactivar MFA sin tener una passkey registrada como segundo factor.", 409)
    secreto = _secreto_mfa(cuenta["mfa_secreto"])
    paso = verificar_totp(secreto, (codigo or "").strip(), ultimo_paso=cuenta["mfa_ultimo_paso"]) if secreto else None
    if paso is None:
        raise ErrorIdentidad("Código incorrecto o ya utilizado.", 400)
    con.execute(
        "UPDATE cuentas SET mfa_activo = false, mfa_secreto = NULL, mfa_ultimo_paso = NULL, actualizado_en = now() WHERE id = %s",
        (cuenta_id,),
    )
    registrar_evento(con, "mfa_desactivado", cuenta_id=cuenta_id)
    return {"ok": True, "mfa_activo": False}


def verificar_totp_cuenta(con, cuenta_id: str, codigo: str) -> bool:
    codigo = (codigo or "").strip()
    if len(codigo) != 6 or not codigo.isdigit():
        return False
    cuenta = con.execute("SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM cuentas WHERE id = %s FOR UPDATE", (cuenta_id,)).fetchone()
    if not cuenta or not cuenta["mfa_activo"] or not cuenta["mfa_secreto"]:
        return False
    secreto = _secreto_mfa(cuenta["mfa_secreto"])
    if not secreto:
        return False
    paso = verificar_totp(secreto, codigo, ultimo_paso=cuenta["mfa_ultimo_paso"])
    if paso is None:
        return False
    con.execute("UPDATE cuentas SET mfa_ultimo_paso = %s WHERE id = %s", (paso, cuenta_id))
    return True


# --- passkeys de la cuenta (navegador o dispositivo vinculado) --------------
def listar_passkeys(con, cuenta_id: str, servicio: str) -> list[dict]:
    filas = con.execute(
        """
        SELECT c.id, c.nombre, c.servicio, c.dispositivo_id, c.creado_en, c.ultimo_uso_en,
               d.nombre AS dispositivo_nombre
        FROM cuentas_credenciales c
        LEFT JOIN cuentas_dispositivos d ON d.id = c.dispositivo_id
        WHERE c.cuenta_id = %s AND c.servicio = %s AND c.revocado_en IS NULL
        ORDER BY c.creado_en
        """,
        (cuenta_id, servicio),
    ).fetchall()
    return [
        {
            "id": str(f["id"]),
            "nombre": f["nombre"],
            "servicio": f["servicio"],
            "dispositivo_id": str(f["dispositivo_id"]) if f["dispositivo_id"] else None,
            "dispositivo": f["dispositivo_nombre"],
            "creado_en": f["creado_en"].isoformat(),
            "ultimo_uso_en": f["ultimo_uso_en"].isoformat() if f["ultimo_uso_en"] else None,
        }
        for f in filas
    ]


def iniciar_registro_passkey(con, cuenta_id: str, servicio: str) -> dict:
    cuenta = obtener_cuenta(con, cuenta_id)
    credenciales = _credenciales_activas(con, cuenta_id, servicio)
    desafio = nuevo_desafio_webauthn()
    con.execute(
        """
        INSERT INTO cuentas_desafios (cuenta_id, servicio, proposito, challenge, expira_en)
        VALUES (%s, %s, 'registro', %s, now() + interval '5 minutes')
        """,
        (cuenta_id, servicio, desafio),
    )
    opciones = W.opciones_registro(str(cuenta["id"]), cuenta["email"], cuenta["nombre"], desafio, credenciales)
    return {"desafio": desafio, "publicKey": opciones}


def confirmar_registro_passkey(con, cuenta_id: str, servicio: str, credential: dict, nombre: str) -> dict:
    try:
        desafio_cliente = W.desafio_de_credential(credential)
    except Exception as error:  # noqa: BLE001
        raise ErrorIdentidad("Respuesta de passkey inválida.", 400) from error
    if not desafio_cliente:
        raise ErrorIdentidad("La passkey no trae desafío.", 400)
    fila = con.execute(
        """
        SELECT id FROM cuentas_desafios
        WHERE cuenta_id = %s AND servicio = %s AND proposito = 'registro' AND challenge = %s
          AND usado_en IS NULL AND expira_en > now()
        ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
        """,
        (cuenta_id, servicio, desafio_cliente),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("El desafío de registro expiró o ya se usó.", 400)
    try:
        datos = W.verificar_registro(credential, desafio_cliente, nombre)
    except W.WebAuthnError as error:
        raise ErrorIdentidad(str(error), 400) from error
    if con.execute("SELECT 1 FROM cuentas_credenciales WHERE credential_id = %s", (datos["credential_id"],)).fetchone():
        raise ErrorIdentidad("Esta passkey ya está registrada.", 409)
    creada = con.execute(
        """
        INSERT INTO cuentas_credenciales (cuenta_id, dispositivo_id, servicio, nombre, credential_id, public_key, sign_count)
        VALUES (%s, NULL, %s, %s, %s, %s, %s)
        RETURNING id, nombre, creado_en
        """,
        (cuenta_id, servicio, datos["nombre"], datos["credential_id"], datos["public_key"], datos["sign_count"]),
    ).fetchone()
    con.execute("UPDATE cuentas_desafios SET usado_en = now() WHERE id = %s", (fila["id"],))
    registrar_evento(con, "passkey_registrada", cuenta_id=cuenta_id, servicio=servicio, detalle={"nombre": creada["nombre"]})
    return {"id": str(creada["id"]), "nombre": creada["nombre"], "creado_en": creada["creado_en"].isoformat()}


def _revocar_sesiones_sin_vinculo(con, cuenta_id: str) -> None:
    """Cierra sesiones anteriores a la migracion 005 (sin dispositivo ni credencial).

    No se revocan en la migracion para no sacar a todos los usuarios al
    desplegar; se cierran cuando la cuenta revoca una passkey o un dispositivo.
    """
    con.execute(
        "UPDATE cuentas_sesiones SET revocada_en = now() "
        "WHERE cuenta_id = %s AND dispositivo_id IS NULL AND credencial_id IS NULL AND revocada_en IS NULL",
        (cuenta_id,),
    )


def borrar_credencial(con, cuenta_id: str, credencial_id: str) -> None:
    fila = con.execute(
        "UPDATE cuentas_credenciales SET revocado_en = now() WHERE id = %s AND cuenta_id = %s AND revocado_en IS NULL RETURNING id, dispositivo_id, nombre, servicio",
        (credencial_id, cuenta_id),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("Passkey o dispositivo no encontrado.", 404)
    con.execute(
        "UPDATE cuentas_sesiones SET revocada_en = now() "
        "WHERE cuenta_id = %s AND credencial_id = %s AND revocada_en IS NULL",
        (cuenta_id, fila["id"]),
    )
    _revocar_sesiones_sin_vinculo(con, cuenta_id)
    if fila["dispositivo_id"]:
        _recalcular_confiable(con, cuenta_id)
    registrar_evento(con, "credencial_revocada", cuenta_id=cuenta_id, servicio=fila["servicio"], detalle={"nombre": fila["nombre"]})
    if fila["dispositivo_id"]:
        quedan = con.execute(
            "SELECT count(*) AS n FROM cuentas_credenciales WHERE dispositivo_id = %s AND revocado_en IS NULL",
            (fila["dispositivo_id"],),
        ).fetchone()["n"]
        if not quedan:
            con.execute(
                "UPDATE cuentas_dispositivos SET estado = 'revocado', confiable = false, revocado_en = now() WHERE id = %s AND cuenta_id = %s",
                (fila["dispositivo_id"], cuenta_id),
            )
            con.execute(
                "UPDATE cuentas_sesiones SET revocada_en = now() "
                "WHERE cuenta_id = %s AND dispositivo_id = %s AND revocada_en IS NULL",
                (cuenta_id, fila["dispositivo_id"]),
            )


# --- dispositivo de confianza ----------------------------------------------
def _servicios_habilitados(con, cuenta_id: str) -> list[str]:
    filas = con.execute("SELECT servicio FROM cuentas_servicios WHERE cuenta_id = %s ORDER BY servicio", (cuenta_id,)).fetchall()
    return [f["servicio"] for f in filas]


def _recalcular_confiable(con, cuenta_id: str) -> None:
    requeridos = set(_servicios_habilitados(con, cuenta_id))
    if not requeridos:
        requeridos = {servicio_actual()}
    dispositivos = con.execute(
        "SELECT id FROM cuentas_dispositivos WHERE cuenta_id = %s AND revocado_en IS NULL", (cuenta_id,)
    ).fetchall()
    for d in dispositivos:
        cubiertos = {
            f["servicio"]
            for f in con.execute(
                "SELECT DISTINCT servicio FROM cuentas_credenciales WHERE dispositivo_id = %s AND revocado_en IS NULL",
                (d["id"],),
            ).fetchall()
        }
        confiable = bool(cubiertos) and requeridos <= cubiertos
        con.execute(
            "UPDATE cuentas_dispositivos SET confiable = %s, estado = CASE WHEN %s THEN 'vinculado' ELSE estado END WHERE id = %s",
            (confiable, bool(cubiertos), d["id"]),
        )


def crear_vinculaciones(
    con,
    cuenta_id: str,
    *,
    nombre: str,
    plataforma: str | None = None,
    dispositivo_id: str | None = None,
    servicios: list[str] | None = None,
) -> dict:
    """Genera enlaces de un solo uso (uno por servicio) para vincular el teléfono."""
    obtener_cuenta(con, cuenta_id)
    habilitados = _servicios_habilitados(con, cuenta_id)
    if servicios is None:
        servicios = habilitados or [servicio_actual()]
    servicios = [s for s in dict.fromkeys(servicios) if s in SERVICIOS]
    if not servicios:
        raise ErrorIdentidad("Servicio inválido.", 400)
    permitidos = set(habilitados) if habilitados else {servicio_actual()}
    for s in servicios:
        if s not in permitidos:
            raise ErrorIdentidad(f"El servicio {s} no está instalado para esta cuenta.", 409)
    if dispositivo_id:
        dispositivo = con.execute(
            "SELECT * FROM cuentas_dispositivos WHERE id = %s AND cuenta_id = %s AND revocado_en IS NULL",
            (dispositivo_id, cuenta_id),
        ).fetchone()
        if not dispositivo:
            raise ErrorIdentidad("Dispositivo no encontrado.", 404)
    else:
        dispositivo = con.execute(
            """
            INSERT INTO cuentas_dispositivos (cuenta_id, nombre, plataforma, estado)
            VALUES (%s, %s, %s, 'pendiente')
            RETURNING *
            """,
            (cuenta_id, validar_nombre(nombre)[:80], (plataforma or "").strip()[:120] or None),
        ).fetchone()
    enlaces: dict[str, str] = {}
    expira = None
    for s in servicios:
        con.execute(
            "UPDATE cuentas_vinculaciones SET usado_en = now() WHERE dispositivo_id = %s AND servicio = %s AND usado_en IS NULL",
            (dispositivo["id"], s),
        )
        codigo = secrets.token_urlsafe(24)
        fila = con.execute(
            """
            INSERT INTO cuentas_vinculaciones (cuenta_id, dispositivo_id, servicio, codigo_hash, expira_en)
            VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s))
            RETURNING expira_en
            """,
            (cuenta_id, dispositivo["id"], s, huella_token(codigo), VIGENCIA_VINCULACION_MIN),
        ).fetchone()
        expira = fila["expira_en"].isoformat()
        enlaces[s] = f"{url_servicio(s)}/aprobaciones/?vincular={codigo}"
    registrar_evento(
        con, "vinculacion_generada", cuenta_id=cuenta_id, servicio=",".join(servicios),
        detalle={"dispositivo_id": str(dispositivo["id"]), "nombre": dispositivo["nombre"]},
    )
    return {
        "dispositivo_id": str(dispositivo["id"]),
        "dispositivo": dispositivo["nombre"],
        "expira_en": expira,
        "enlaces": enlaces,
    }


def _vinculacion_por_codigo(con, codigo: str) -> dict:
    if not codigo:
        raise ErrorIdentidad("Enlace de vinculación inválido.", 400)
    fila = con.execute(
        """
        SELECT v.*, d.nombre AS dispositivo_nombre, d.estado AS dispositivo_estado,
               c.email, c.nombre AS cuenta_nombre
        FROM cuentas_vinculaciones v
        JOIN cuentas_dispositivos d ON d.id = v.dispositivo_id
        JOIN cuentas c ON c.id = v.cuenta_id
        WHERE v.codigo_hash = %s
        """,
        (huella_token(codigo.strip()),),
    ).fetchone()
    if not fila or fila["usado_en"] is not None or fila["expira_en"] <= datetime.now(timezone.utc):
        raise ErrorIdentidad("El enlace de vinculación expiró o ya se usó. Genera uno nuevo.", 400)
    if fila["dispositivo_estado"] == "revocado":
        raise ErrorIdentidad("Este dispositivo fue revocado. Genera un enlace nuevo.", 400)
    return fila


def info_vinculacion(con, codigo: str, servicio: str) -> dict:
    v = _vinculacion_por_codigo(con, codigo)
    if v["servicio"] != servicio:
        raise ErrorIdentidad(f"Este enlace es para el servicio {v['servicio']}; ábrelo en su dirección.", 409)
    return {
        "cuenta": {"nombre": v["cuenta_nombre"], "email": v["email"]},
        "dispositivo": v["dispositivo_nombre"],
        "servicio": v["servicio"],
        "expira_en": v["expira_en"].isoformat(),
    }


def desafio_vinculacion(con, codigo: str, servicio: str) -> dict:
    v = _vinculacion_por_codigo(con, codigo)
    if v["servicio"] != servicio:
        raise ErrorIdentidad(f"Este enlace es para el servicio {v['servicio']}; ábrelo en su dirección.", 409)
    cuenta = obtener_cuenta(con, str(v["cuenta_id"]))
    excluir = con.execute(
        "SELECT credential_id, servicio FROM cuentas_credenciales WHERE cuenta_id = %s AND revocado_en IS NULL AND servicio = %s",
        (str(v["cuenta_id"]), servicio),
    ).fetchall()
    desafio = nuevo_desafio_webauthn()
    con.execute(
        """
        INSERT INTO cuentas_desafios (cuenta_id, servicio, proposito, referencia, challenge, expira_en)
        VALUES (%s, %s, 'vinculacion', %s, %s, now() + interval '5 minutes')
        """,
        (str(v["cuenta_id"]), servicio, str(v["id"]), desafio),
    )
    opciones = W.opciones_registro(
        str(cuenta["id"]), cuenta["email"], cuenta["nombre"], desafio,
        [{"credential_id": c["credential_id"]} for c in excluir],
    )
    opciones["rp"]["name"] = "Auditoría CFDI" if servicio == "auditoria" else "Contabilidad CFDI"
    return {
        "desafio": desafio,
        "publicKey": opciones,
        "cuenta": {"nombre": cuenta["nombre"], "email": cuenta["email"]},
        "dispositivo": v["dispositivo_nombre"],
        "servicio": servicio,
    }


def confirmar_vinculacion(con, codigo: str, servicio: str, credential: dict, nombre: str | None = None) -> dict:
    """Registra la passkey del teléfono como dispositivo de confianza y vincula la cuenta."""
    v = _vinculacion_por_codigo(con, codigo)
    if v["servicio"] != servicio:
        raise ErrorIdentidad(f"Este enlace es para el servicio {v['servicio']}; ábrelo en su dirección.", 409)
    cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s FOR UPDATE", (str(v["cuenta_id"]),)).fetchone()
    if not cuenta or not cuenta["activo"]:
        raise ErrorIdentidad("La cuenta no está activa.", 401)
    try:
        desafio_cliente = W.desafio_de_credential(credential)
    except Exception as error:  # noqa: BLE001
        raise ErrorIdentidad("Respuesta de passkey inválida.", 400) from error
    if not desafio_cliente:
        raise ErrorIdentidad("La passkey no trae desafío.", 400)
    fila = con.execute(
        """
        SELECT id FROM cuentas_desafios
        WHERE cuenta_id = %s AND servicio = %s AND proposito = 'vinculacion' AND referencia = %s AND challenge = %s
          AND usado_en IS NULL AND expira_en > now()
        ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
        """,
        (str(cuenta["id"]), servicio, str(v["id"]), desafio_cliente),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("El desafío de vinculación expiró o ya se usó. Genera un enlace nuevo.", 400)
    try:
        datos = W.verificar_registro(credential, desafio_cliente, nombre or v["dispositivo_nombre"])
    except W.WebAuthnError as error:
        raise ErrorIdentidad(str(error), 400) from error
    if con.execute("SELECT 1 FROM cuentas_credenciales WHERE credential_id = %s", (datos["credential_id"],)).fetchone():
        raise ErrorIdentidad("Esta passkey ya está registrada.", 409)
    creada = con.execute(
        """
        INSERT INTO cuentas_credenciales (cuenta_id, dispositivo_id, servicio, nombre, credential_id, public_key, sign_count)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (str(cuenta["id"]), str(v["dispositivo_id"]), servicio, datos["nombre"], datos["credential_id"], datos["public_key"], datos["sign_count"]),
    ).fetchone()
    con.execute("UPDATE cuentas_desafios SET usado_en = now() WHERE id = %s", (fila["id"],))
    con.execute("UPDATE cuentas_vinculaciones SET usado_en = now() WHERE id = %s", (str(v["id"]),))
    con.execute(
        "UPDATE cuentas_dispositivos SET estado = 'vinculado', vinculado_en = COALESCE(vinculado_en, now()), ultimo_uso_en = now() WHERE id = %s",
        (str(v["dispositivo_id"]),),
    )
    _recalcular_confiable(con, str(cuenta["id"]))
    registrar_evento(
        con, "dispositivo_vinculado", cuenta_id=str(cuenta["id"]), servicio=servicio,
        detalle={"dispositivo_id": str(v["dispositivo_id"]), "nombre": v["dispositivo_nombre"]},
    )
    return {
        "cuenta": cuenta,
        "dispositivo_id": str(v["dispositivo_id"]),
        "credencial_id": str(creada["id"]),
    }


def listar_dispositivos(con, cuenta_id: str) -> list[dict]:
    habilitados = _servicios_habilitados(con, cuenta_id) or [servicio_actual()]
    filas = con.execute(
        """
        SELECT d.*,
               c.id AS credencial_id, c.servicio AS credencial_servicio, c.nombre AS credencial_nombre,
               c.creado_en AS credencial_creada, c.ultimo_uso_en AS credencial_uso
        FROM cuentas_dispositivos d
        LEFT JOIN cuentas_credenciales c
               ON c.dispositivo_id = d.id AND c.revocado_en IS NULL
        WHERE d.cuenta_id = %s AND d.revocado_en IS NULL
        ORDER BY d.creado_en DESC
        """,
        (cuenta_id,),
    ).fetchall()
    agrupados: dict[str, dict] = {}
    for f in filas:
        d = agrupados.setdefault(
            str(f["id"]),
            {
                "id": str(f["id"]),
                "nombre": f["nombre"],
                "plataforma": f["plataforma"],
                "estado": f["estado"],
                "confiable": bool(f["confiable"]),
                "creado_en": f["creado_en"].isoformat(),
                "vinculado_en": f["vinculado_en"].isoformat() if f["vinculado_en"] else None,
                "ultimo_uso_en": f["ultimo_uso_en"].isoformat() if f["ultimo_uso_en"] else None,
                "servicios_requeridos": habilitados,
                "servicios": {
                    s: {"vinculado": False, "credencial_id": None, "nombre": None, "ultimo_uso_en": None, "creado_en": None}
                    for s in habilitados
                },
            },
        )
        if f["credencial_servicio"]:
            d["servicios"][f["credencial_servicio"]] = {
                "vinculado": True,
                "credencial_id": str(f["credencial_id"]),
                "nombre": f["credencial_nombre"],
                "ultimo_uso_en": f["credencial_uso"].isoformat() if f["credencial_uso"] else None,
                "creado_en": f["credencial_creada"].isoformat() if f["credencial_creada"] else None,
            }
    return list(agrupados.values())


def revocar_dispositivo(con, cuenta_id: str, dispositivo_id: str) -> None:
    obtener_cuenta(con, cuenta_id)
    fila = con.execute(
        "SELECT id, nombre FROM cuentas_dispositivos WHERE id = %s AND cuenta_id = %s AND revocado_en IS NULL",
        (dispositivo_id, cuenta_id),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("Dispositivo no encontrado.", 404)
    con.execute(
        "UPDATE cuentas_credenciales SET revocado_en = now() WHERE dispositivo_id = %s AND revocado_en IS NULL",
        (dispositivo_id,),
    )
    con.execute(
        "UPDATE cuentas_vinculaciones SET usado_en = now() WHERE dispositivo_id = %s AND usado_en IS NULL",
        (dispositivo_id,),
    )
    con.execute(
        "UPDATE cuentas_dispositivos SET estado = 'revocado', confiable = false, revocado_en = now() WHERE id = %s",
        (dispositivo_id,),
    )
    con.execute(
        "UPDATE cuentas_sesiones SET revocada_en = now() "
        "WHERE cuenta_id = %s AND dispositivo_id = %s AND revocada_en IS NULL",
        (cuenta_id, dispositivo_id),
    )
    _revocar_sesiones_sin_vinculo(con, cuenta_id)
    registrar_evento(con, "dispositivo_revocado", cuenta_id=cuenta_id, detalle={"dispositivo_id": dispositivo_id, "nombre": fila["nombre"]})


# --- servicios instalados, membresías y setup -------------------------------
# --- sesiones recordadas del escritorio (solo passkey) ----------------------
def _passkeys_pc(con, cuenta_id: str, servicio: str) -> list[dict]:
    return con.execute(
        """
        SELECT c.id, c.nombre, c.credential_id, c.public_key, c.sign_count, c.recordado_id
        FROM cuentas_credenciales c
        WHERE c.cuenta_id = %s AND c.servicio = %s AND c.revocado_en IS NULL
          AND c.dispositivo_id IS NULL
        ORDER BY c.creado_en
        """,
        (cuenta_id, servicio),
    ).fetchall()


def _passkeys_movil_confiable(con, cuenta_id: str, servicio: str) -> list[dict]:
    return con.execute(
        """
        SELECT c.id, c.nombre, c.credential_id, c.public_key, c.sign_count,
               c.dispositivo_id, d.nombre AS dispositivo_nombre
        FROM cuentas_credenciales c
        JOIN cuentas_dispositivos d ON d.id = c.dispositivo_id
        WHERE c.cuenta_id = %s AND c.servicio = %s AND c.revocado_en IS NULL
          AND d.revocado_en IS NULL AND d.confiable
        ORDER BY c.creado_en
        """,
        (cuenta_id, servicio),
    ).fetchall()


def _origenes_recordar(servicio: str) -> set[str]:
    """Orígenes de confianza donde viven la ventana de passkey y la PWA.

    En producción solo se acepta la URL pública configurada para el servicio.
    En desarrollo se permite además loopback (la app de escritorio y las
    pruebas usan 127.0.0.1/localhost en distintos puertos).
    """
    configurada = urlsplit(url_servicio(servicio))
    permitidos = {f"{configurada.scheme}://{configurada.netloc}".lower()} if configurada.netloc else set()
    entorno = (os.environ.get("AUDITORIA_ENTORNO") or "").strip().lower()
    if entorno not in ("produccion", "production"):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            permitidos.add(f"http://{host}")
            permitidos.add(f"https://{host}")
    return permitidos


def _url_base_recordar(base_url: str | None, servicio: str) -> str:
    valor = (base_url or "").strip().rstrip("/")
    if not valor:
        return url_servicio(servicio).rstrip("/")
    if len(valor) > 500:
        raise ErrorIdentidad("La dirección base del servicio no es válida.", 400)
    partes = urlsplit(valor)
    if (
        partes.scheme not in ("http", "https")
        or not partes.netloc
        or partes.username is not None
        or partes.password is not None
        or partes.path not in ("", "/")
        or partes.query
        or partes.fragment
    ):
        raise ErrorIdentidad("La dirección base del servicio no es válida.", 400)
    origen = f"{partes.scheme}://{partes.netloc}".lower()
    permitidos = _origenes_recordar(servicio)
    host_loopback = (partes.hostname or "").lower() in ("localhost", "127.0.0.1", "::1")
    entorno = (os.environ.get("AUDITORIA_ENTORNO") or "").strip().lower()
    if host_loopback and entorno not in ("produccion", "production") and partes.scheme in ("http", "https"):
        return valor
    if origen not in permitidos:
        raise ErrorIdentidad("La dirección base del servicio no está permitida.", 400)
    return valor


def _recordado_por_token(con, token: str, servicio: str, *, bloquear: bool = False) -> dict:
    if not token:
        raise ErrorIdentidad("Sesión recordada no encontrada o expirada.", 401)
    sufijo = " FOR UPDATE OF r" if bloquear else ""
    fila = con.execute(
        f"""
        SELECT r.*, c.email, c.nombre AS cuenta_nombre, c.activo AS cuenta_activa
        FROM cuentas_recordados r
        JOIN cuentas c ON c.id = r.cuenta_id
        WHERE r.token_hash = %s{sufijo}
        """,
        (huella_token(token.strip()),),
    ).fetchone()
    if (
        not fila
        or fila["revocado_en"] is not None
        or fila["expira_en"] <= datetime.now(timezone.utc)
        or not fila["cuenta_activa"]
    ):
        raise ErrorIdentidad("Sesión recordada no encontrada o expirada.", 401)
    if fila["servicio"] != servicio:
        raise ErrorIdentidad("Esta sesión recordada pertenece al otro servicio.", 409)
    return fila


def _resumen_recordado(con, fila: dict) -> dict:
    pc = _passkeys_pc(con, str(fila["cuenta_id"]), fila["servicio"])
    moviles = _passkeys_movil_confiable(con, str(fila["cuenta_id"]), fila["servicio"])
    nombres_moviles: list[str] = []
    for m in moviles:
        nombre = m["dispositivo_nombre"]
        if nombre not in nombres_moviles:
            nombres_moviles.append(nombre)
    return {
        "recordado": {
            "id": str(fila["id"]),
            "nombre_equipo": fila["nombre_equipo"],
            "servicio": fila["servicio"],
            "expira_en": fila["expira_en"].isoformat(),
            "cuenta": {"nombre": fila["cuenta_nombre"], "email": fila["email"]},
        },
        "tiene_pc": bool(pc),
        "tiene_movil": bool(moviles),
        "passkeys_pc": len(pc),
        "passkeys_movil": len(moviles),
        "moviles": nombres_moviles,
    }


def crear_recordado(con, cuenta_id: str, *, nombre_equipo: str, plataforma: str | None, servicio: str) -> dict:
    cuenta = obtener_cuenta(con, cuenta_id)
    if not cuenta["activo"]:
        raise ErrorIdentidad("La cuenta no está activa.", 401)
    nombre = (nombre_equipo or "").strip()[:120] or "Este equipo"
    plataforma_limpia = (plataforma or "").strip()[:120] or None
    token = secrets.token_urlsafe(32)
    fila = con.execute(
        """
        INSERT INTO cuentas_recordados (cuenta_id, servicio, nombre_equipo, plataforma, token_hash, expira_en)
        VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s))
        RETURNING id, nombre_equipo, servicio, creado_en, expira_en
        """,
        (cuenta_id, servicio, nombre, plataforma_limpia, huella_token(token), _dias_recordar()),
    ).fetchone()
    registrar_evento(
        con, "recordado_creado", cuenta_id=cuenta_id, servicio=servicio,
        detalle={"recordado_id": str(fila["id"]), "nombre_equipo": nombre},
    )
    pc = _passkeys_pc(con, cuenta_id, servicio)
    moviles = _passkeys_movil_confiable(con, cuenta_id, servicio)
    return {
        "id": str(fila["id"]),
        "token": token,
        "nombre_equipo": fila["nombre_equipo"],
        "servicio": servicio,
        "creado_en": fila["creado_en"].isoformat(),
        "expira_en": fila["expira_en"].isoformat(),
        "cuenta": {"nombre": cuenta["nombre"], "email": cuenta["email"]},
        "tiene_pc": bool(pc),
        "tiene_movil": bool(moviles),
        "passkeys_pc": len(pc),
        "passkeys_movil": len(moviles),
    }


def estado_recordado(con, token: str, servicio: str) -> dict:
    fila = _recordado_por_token(con, token, servicio)
    return _resumen_recordado(con, fila)


def revocar_recordado(con, token: str, servicio: str | None = None) -> dict:
    if not token:
        return {"ok": True}
    fila = con.execute(
        """
        UPDATE cuentas_recordados SET revocado_en = now()
        WHERE token_hash = %s AND revocado_en IS NULL
        RETURNING id, cuenta_id, servicio, nombre_equipo
        """,
        (huella_token(token.strip()),),
    ).fetchone()
    if fila and (servicio is None or fila["servicio"] == servicio):
        registrar_evento(
            con, "recordado_revocado", cuenta_id=str(fila["cuenta_id"]), servicio=fila["servicio"],
            detalle={"recordado_id": str(fila["id"]), "nombre_equipo": fila["nombre_equipo"]},
        )
    return {"ok": True}


def crear_solicitud_recordado(con, token: str, metodo: str, servicio: str, base_url: str | None = None) -> dict:
    metodo = (metodo or "").strip().lower()
    if metodo not in ("pc", "movil"):
        raise ErrorIdentidad("Método de acceso inválido.", 400)
    fila = _recordado_por_token(con, token, servicio, bloquear=True)
    if metodo == "pc":
        credenciales = _passkeys_pc(con, str(fila["cuenta_id"]), servicio)
        if not credenciales:
            raise ErrorIdentidad(
                "No hay una passkey de esta PC registrada en la cuenta. Crea una desde la PWA o usa el móvil de confianza.",
                400,
            )
    else:
        credenciales = _passkeys_movil_confiable(con, str(fila["cuenta_id"]), servicio)
        if not credenciales:
            raise ErrorIdentidad(
                "No hay un móvil de confianza con passkey para este servicio. Vincula tu teléfono desde la PWA primero.",
                400,
            )
    base = _url_base_recordar(base_url, servicio)
    codigo = secrets.token_urlsafe(32)
    secreto = secrets.token_urlsafe(32)
    desafio = nuevo_desafio_webauthn()
    solicitud = con.execute(
        """
        INSERT INTO cuentas_recordar_solicitudes
            (recordado_id, cuenta_id, servicio, metodo, codigo_hash, secreto_hash, challenge, nombre_equipo, expira_en)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + interval '5 minutes')
        RETURNING id, expira_en
        """,
        (
            str(fila["id"]), str(fila["cuenta_id"]), servicio, metodo,
            huella_token(codigo), huella_token(secreto), desafio, fila["nombre_equipo"],
        ),
    ).fetchone()
    url_pc = f"{base}/recordar/?solicitud={quote(codigo)}"
    url_movil = f"{base}/aprobaciones/?escritorio={quote(codigo)}" if metodo == "movil" else None
    registrar_evento(
        con, "recordado_acceso_solicitado", cuenta_id=str(fila["cuenta_id"]), servicio=servicio,
        detalle={"recordado_id": str(fila["id"]), "solicitud_id": str(solicitud["id"]), "metodo": metodo},
    )
    if metodo == "movil":
        avisos_pwa.publicar_solicitud(
            str(fila["cuenta_id"]), servicio,
            codigo=codigo, solicitud_id=str(solicitud["id"]), nombre_equipo=fila["nombre_equipo"],
            expira_en=solicitud["expira_en"].isoformat(), metodo="movil", origen="recordar",
            cuenta={"nombre": fila["cuenta_nombre"], "email": fila["email"]},
        )
    return {
        "solicitud_id": str(solicitud["id"]),
        "codigo": codigo,
        "secreto": secreto,
        "metodo": metodo,
        "expira_en": solicitud["expira_en"].isoformat(),
        "url_pc": url_pc,
        "url_movil": url_movil,
        "qr_svg": qr_svg(url_movil) if url_movil else None,
        "nombre_equipo": fila["nombre_equipo"],
        "servicio": servicio,
        "cuenta": {"nombre": fila["cuenta_nombre"], "email": fila["email"]},
    }


def crear_solicitud_movil_login(
    con,
    cuenta_id: str,
    *,
    nombre_equipo: str,
    plataforma: str | None,
    servicio: str,
    base_url: str | None = None,
) -> dict:
    """Pide autorizar el login del escritorio con la passkey de un dispositivo de confianza.

    Sirve para una sesión de cuenta de alta (solo contraseña, sin MFA activo):
    crea la sesión recordada de este equipo y devuelve el enlace y el QR para
    abrirlos en el móvil o dispositivo que ya tiene la passkey. Al aprobar, el
    escritorio recibe una sesión de cuenta completa y guarda la sesión recordada.
    """
    cuenta = obtener_cuenta(con, cuenta_id)
    if not cuenta["activo"]:
        raise ErrorIdentidad("La cuenta no está activa.", 401)
    if not _passkeys_movil_confiable(con, cuenta_id, servicio):
        raise ErrorIdentidad(
            "No hay un móvil de confianza con passkey para este servicio. "
            "Vincula tu teléfono como dispositivo de confianza desde Mi cuenta CFDI o activa MFA con una app autenticadora.",
            400,
        )
    base = _url_base_recordar(base_url, servicio)
    recordado = crear_recordado(
        con, cuenta_id, nombre_equipo=nombre_equipo, plataforma=plataforma, servicio=servicio
    )
    codigo = secrets.token_urlsafe(32)
    secreto = secrets.token_urlsafe(32)
    desafio = nuevo_desafio_webauthn()
    solicitud = con.execute(
        """
        INSERT INTO cuentas_recordar_solicitudes
            (recordado_id, cuenta_id, servicio, metodo, codigo_hash, secreto_hash, challenge, nombre_equipo, expira_en)
        VALUES (%s, %s, %s, 'movil', %s, %s, %s, %s, now() + interval '5 minutes')
        RETURNING id, expira_en
        """,
        (
            recordado["id"], cuenta_id, servicio,
            huella_token(codigo), huella_token(secreto), desafio, recordado["nombre_equipo"],
        ),
    ).fetchone()
    url_movil = f"{base}/aprobaciones/?escritorio={quote(codigo)}"
    registrar_evento(
        con, "recordado_acceso_solicitado", cuenta_id=cuenta_id, servicio=servicio,
        detalle={"recordado_id": recordado["id"], "solicitud_id": str(solicitud["id"]), "metodo": "movil", "origen": "login"},
    )
    avisos_pwa.publicar_solicitud(
        cuenta_id, servicio,
        codigo=codigo, solicitud_id=str(solicitud["id"]), nombre_equipo=recordado["nombre_equipo"],
        expira_en=solicitud["expira_en"].isoformat(), metodo="movil", origen="login",
        cuenta={"nombre": cuenta["nombre"], "email": cuenta["email"]},
    )
    return {
        "solicitud_id": str(solicitud["id"]),
        "codigo": codigo,
        "secreto": secreto,
        "metodo": "movil",
        "expira_en": solicitud["expira_en"].isoformat(),
        "url_pc": None,
        "url_movil": url_movil,
        "qr_svg": qr_svg(url_movil),
        "nombre_equipo": recordado["nombre_equipo"],
        "servicio": servicio,
        "cuenta": {"nombre": cuenta["nombre"], "email": cuenta["email"]},
        "recordado": {
            "id": recordado["id"],
            "token": recordado["token"],
            "nombre_equipo": recordado["nombre_equipo"],
            "servicio": servicio,
            "expira_en": recordado["expira_en"],
        },
    }


SOLICITUDES_MOVIL_LOGIN_MAX = 10
SOLICITUDES_MOVIL_LOGIN_VENTANA_MIN = 10


def crear_solicitud_movil_publica(
    con,
    email: str,
    *,
    nombre_equipo: str,
    plataforma: str | None,
    servicio: str,
    base_url: str | None = None,
) -> dict:
    """Pide la passkey de un móvil de confianza desde el login, sin sesión previa.

    Solo crea la solicitud si la cuenta existe, está activa y tiene una passkey
    de un dispositivo de confianza para este servicio; el mensaje de error es el
    mismo en cualquier otro caso para no revelar qué correos tienen cuenta. La
    autorización real la hace el móvil con WebAuthn: este paso no entrega
    ninguna sesión, solo el enlace/QR y el secreto para recoger el resultado.
    """
    correo = (email or "").strip().lower()
    if not correo:
        raise ErrorIdentidad("Escribe el correo de tu cuenta base.", 400)
    sin_movil = (
        "No hay un móvil de confianza con passkey para esta cuenta en este servicio. "
        "Entra con tu contraseña y código MFA o vincula tu teléfono desde Mi cuenta CFDI."
    )
    fila = con.execute("SELECT * FROM cuentas WHERE email = %s", (correo,)).fetchone()
    if not fila or not fila["activo"]:
        raise ErrorIdentidad(sin_movil, 400)
    cuenta_id = str(fila["id"])
    if not _passkeys_movil_confiable(con, cuenta_id, servicio):
        raise ErrorIdentidad(sin_movil, 400)
    recientes = con.execute(
        """
        SELECT count(*) AS total FROM cuentas_recordar_solicitudes
        WHERE cuenta_id = %s AND servicio = %s AND metodo = 'movil'
          AND creado_en > now() - make_interval(mins => %s)
        """,
        (cuenta_id, servicio, SOLICITUDES_MOVIL_LOGIN_VENTANA_MIN),
    ).fetchone()["total"]
    if recientes >= SOLICITUDES_MOVIL_LOGIN_MAX:
        raise ErrorIdentidad(
            "Demasiadas solicitudes de acceso para esta cuenta. Espera unos minutos e intenta de nuevo.",
            429,
        )
    resultado = crear_solicitud_movil_login(
        con, cuenta_id, nombre_equipo=nombre_equipo, plataforma=plataforma, servicio=servicio, base_url=base_url,
    )
    # El nombre de la persona no se revela a quien solo escribe el correo.
    resultado["cuenta"] = {"nombre": "", "email": correo}
    return resultado


def crear_ticket_registro(con, cuenta_id: str, recordado_id: str, servicio: str, base_url: str | None = None) -> dict:
    fila = con.execute(
        """
        SELECT r.*, c.email, c.nombre AS cuenta_nombre, c.activo AS cuenta_activa
        FROM cuentas_recordados r
        JOIN cuentas c ON c.id = r.cuenta_id
        WHERE r.id = %s AND r.cuenta_id = %s
        FOR UPDATE OF r
        """,
        (recordado_id, cuenta_id),
    ).fetchone()
    if (
        not fila
        or fila["revocado_en"] is not None
        or fila["expira_en"] <= datetime.now(timezone.utc)
        or not fila["cuenta_activa"]
    ):
        raise ErrorIdentidad("Sesión recordada no encontrada o expirada.", 404)
    if fila["servicio"] != servicio:
        raise ErrorIdentidad("Esta sesión recordada pertenece al otro servicio.", 409)
    base = _url_base_recordar(base_url, servicio)
    codigo = secrets.token_urlsafe(32)
    secreto = secrets.token_urlsafe(32)
    desafio = nuevo_desafio_webauthn()
    solicitud = con.execute(
        """
        INSERT INTO cuentas_recordar_solicitudes
            (recordado_id, cuenta_id, servicio, metodo, codigo_hash, secreto_hash, challenge, nombre_equipo, expira_en)
        VALUES (%s, %s, %s, 'registro', %s, %s, %s, %s, now() + interval '5 minutes')
        RETURNING id, expira_en
        """,
        (
            str(fila["id"]), cuenta_id, servicio,
            huella_token(codigo), huella_token(secreto), desafio, fila["nombre_equipo"],
        ),
    ).fetchone()
    url_registro = f"{base}/recordar/?registro={quote(codigo)}"
    registrar_evento(
        con, "recordado_registro_iniciado", cuenta_id=cuenta_id, servicio=servicio,
        detalle={"recordado_id": str(fila["id"]), "solicitud_id": str(solicitud["id"])},
    )
    return {
        "solicitud_id": str(solicitud["id"]),
        "codigo": codigo,
        "secreto": secreto,
        "expira_en": solicitud["expira_en"].isoformat(),
        "url_registro": url_registro,
        "nombre_equipo": fila["nombre_equipo"],
        "servicio": servicio,
        "cuenta": {"nombre": fila["cuenta_nombre"], "email": fila["email"]},
    }


def _fila_solicitud(con, codigo: str, servicio: str, *, bloquear: bool = False) -> dict | None:
    if not codigo:
        return None
    sufijo = " FOR UPDATE OF s" if bloquear else ""
    return con.execute(
        f"""
        SELECT s.*, c.email, c.nombre AS cuenta_nombre, c.activo AS cuenta_activa,
               r.revocado_en AS recordado_revocado, r.expira_en AS recordado_expira
        FROM cuentas_recordar_solicitudes s
        JOIN cuentas c ON c.id = s.cuenta_id
        JOIN cuentas_recordados r ON r.id = s.recordado_id
        WHERE s.codigo_hash = %s{sufijo}
        """,
        (huella_token(codigo.strip()),),
    ).fetchone()


def _solicitud_abierta(con, codigo: str, servicio: str, *, bloquear: bool = False) -> dict:
    fila = _fila_solicitud(con, codigo, servicio, bloquear=bloquear)
    if not fila:
        raise ErrorIdentidad("La solicitud no existe o ya venció.", 400)
    if fila["servicio"] != servicio:
        raise ErrorIdentidad(f"Esta solicitud es para el servicio {fila['servicio']}; ábrela en su dirección.", 409)
    if fila["aprobado_en"] is not None or fila["usado_en"] is not None:
        raise ErrorIdentidad("Esta solicitud ya se usó. Genera una nueva.", 400)
    ahora = datetime.now(timezone.utc)
    if fila["expira_en"] <= ahora:
        raise ErrorIdentidad("La solicitud venció. Genera una nueva.", 400)
    if fila["recordado_revocado"] is not None or fila["recordado_expira"] <= ahora or not fila["cuenta_activa"]:
        raise ErrorIdentidad("La sesión recordada ya no está activa.", 400)
    return fila


def info_solicitud_escritorio(con, codigo: str, servicio: str) -> dict:
    fila = _solicitud_abierta(con, codigo, servicio)
    return {
        "tipo": "registro" if fila["metodo"] == "registro" else "acceso",
        "metodo": fila["metodo"],
        "cuenta": {"nombre": fila["cuenta_nombre"], "email": fila["email"]},
        "nombre_equipo": fila["nombre_equipo"],
        "servicio": fila["servicio"],
        "expira_en": fila["expira_en"].isoformat(),
    }


def desafio_solicitud_escritorio(con, codigo: str, servicio: str) -> dict:
    fila = _solicitud_abierta(con, codigo, servicio)
    cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s", (str(fila["cuenta_id"]),)).fetchone()
    if fila["metodo"] == "registro":
        excluir = con.execute(
            "SELECT credential_id FROM cuentas_credenciales WHERE cuenta_id = %s AND servicio = %s AND revocado_en IS NULL",
            (str(fila["cuenta_id"]), servicio),
        ).fetchall()
        opciones = W.opciones_registro(
            str(cuenta["id"]), cuenta["email"], cuenta["nombre"], fila["challenge"],
            [{"credential_id": c["credential_id"]} for c in excluir],
        )
        tipo = "registro"
    elif fila["metodo"] == "pc":
        credenciales = _passkeys_pc(con, str(fila["cuenta_id"]), servicio)
        if not credenciales:
            raise ErrorIdentidad("No hay una passkey de esta PC registrada en la cuenta.", 400)
        opciones = W.opciones_autenticacion(fila["challenge"], [{"credential_id": c["credential_id"]} for c in credenciales])
        tipo = "acceso"
    else:
        credenciales = _passkeys_movil_confiable(con, str(fila["cuenta_id"]), servicio)
        if not credenciales:
            raise ErrorIdentidad("No hay un móvil de confianza con passkey para este servicio.", 400)
        opciones = W.opciones_autenticacion(fila["challenge"], [{"credential_id": c["credential_id"]} for c in credenciales])
        tipo = "acceso"
    if "rp" in opciones:
        opciones["rp"]["name"] = "Auditoría CFDI" if servicio == "auditoria" else "Contabilidad CFDI"
    return {"desafio": fila["challenge"], "publicKey": opciones, "tipo": tipo, "metodo": fila["metodo"]}


def confirmar_solicitud_escritorio(con, codigo: str, servicio: str, credential: dict) -> dict:
    fila = _solicitud_abierta(con, codigo, servicio, bloquear=True)
    cuenta = con.execute("SELECT * FROM cuentas WHERE id = %s FOR UPDATE", (str(fila["cuenta_id"]),)).fetchone()
    if not cuenta or not cuenta["activo"]:
        raise ErrorIdentidad("La cuenta no está activa.", 401)
    if fila["metodo"] == "registro":
        try:
            datos = W.verificar_registro(credential, fila["challenge"], f"Passkey de {fila['nombre_equipo']}")
        except W.WebAuthnError as error:
            raise ErrorIdentidad(str(error), 400) from error
        if con.execute("SELECT 1 FROM cuentas_credenciales WHERE credential_id = %s", (datos["credential_id"],)).fetchone():
            raise ErrorIdentidad("Esta passkey ya está registrada.", 409)
        creada = con.execute(
            """
            INSERT INTO cuentas_credenciales
                (cuenta_id, dispositivo_id, recordado_id, servicio, nombre, credential_id, public_key, sign_count)
            VALUES (%s, NULL, %s, %s, %s, %s, %s, %s)
            RETURNING id, nombre
            """,
            (
                str(fila["cuenta_id"]), str(fila["recordado_id"]), servicio,
                datos["nombre"], datos["credential_id"], datos["public_key"], datos["sign_count"],
            ),
        ).fetchone()
        con.execute(
            "UPDATE cuentas_recordar_solicitudes SET usado_en = now(), aprobado_en = now() WHERE id = %s",
            (str(fila["id"]),),
        )
        registrar_evento(
            con, "passkey_equipo_registrada", cuenta_id=str(fila["cuenta_id"]), servicio=servicio,
            detalle={"passkey_id": str(creada["id"]), "nombre": creada["nombre"], "recordado_id": str(fila["recordado_id"])},
        )
        return {"ok": True, "tipo": "registro", "passkey_id": str(creada["id"]), "nombre": creada["nombre"]}

    credencial_id = credential.get("id") or credential.get("rawId") if isinstance(credential, dict) else None
    if not isinstance(credencial_id, str) or not credencial_id:
        raise ErrorIdentidad("Respuesta de passkey incompleta.", 400)
    if fila["metodo"] == "pc":
        credenciales = _passkeys_pc(con, str(fila["cuenta_id"]), servicio)
        mensaje_error = "Esta passkey no corresponde a una passkey de esta PC."
    else:
        credenciales = _passkeys_movil_confiable(con, str(fila["cuenta_id"]), servicio)
        mensaje_error = "Esta passkey no corresponde a un móvil de confianza de la cuenta."
    guardada = next((c for c in credenciales if c["credential_id"] == credencial_id), None)
    if not guardada:
        raise ErrorIdentidad(mensaje_error, 400)
    try:
        nuevo_contador = W.verificar_afirmacion(
            credential, fila["challenge"], guardada["public_key"], guardada["sign_count"]
        )
    except W.WebAuthnError as error:
        raise ErrorIdentidad(str(error), 400) from error
    con.execute(
        "UPDATE cuentas_credenciales SET sign_count = %s, ultimo_uso_en = now() WHERE id = %s",
        (nuevo_contador, guardada["id"]),
    )
    if guardada.get("dispositivo_id"):
        con.execute(
            "UPDATE cuentas_dispositivos SET ultimo_uso_en = now() WHERE id = %s",
            (guardada["dispositivo_id"],),
        )
    con.execute(
        """
        UPDATE cuentas_recordar_solicitudes
           SET usado_en = now(), aprobado_en = now(),
               aprobado_credencial_id = %s, aprobado_dispositivo_id = %s,
               expira_en = GREATEST(expira_en, now() + interval '2 minutes')
         WHERE id = %s
        """,
        (guardada["id"], guardada.get("dispositivo_id"), str(fila["id"])),
    )
    registrar_evento(
        con, "recordado_acceso_aprobado", cuenta_id=str(fila["cuenta_id"]), servicio=servicio,
        detalle={"solicitud_id": str(fila["id"]), "metodo": fila["metodo"]},
    )
    avisos_pwa.resolver_solicitud(codigo, cuenta_id=str(fila["cuenta_id"]), servicio=servicio)
    return {"ok": True, "tipo": "acceso", "metodo": fila["metodo"]}


def resultado_solicitud_escritorio(con, codigo: str, secreto: str, servicio: str) -> dict:
    if not codigo or not secreto:
        raise ErrorIdentidad("Solicitud inválida.", 400)
    fila = _fila_solicitud(con, codigo, servicio, bloquear=True)
    if not fila or fila["secreto_hash"] != huella_token(secreto.strip()):
        raise ErrorIdentidad("Solicitud no encontrada.", 404)
    if fila["servicio"] != servicio:
        raise ErrorIdentidad(f"Esta solicitud es para el servicio {fila['servicio']}; ábrela en su dirección.", 409)
    ahora = datetime.now(timezone.utc)
    if fila["metodo"] == "registro":
        if fila["aprobado_en"] is not None:
            return {"estado": "aprobado", "tipo": "registro"}
        if fila["expira_en"] <= ahora:
            return {"estado": "expirado", "tipo": "registro"}
        return {"estado": "pendiente", "tipo": "registro"}
    if fila["entregado_en"] is not None:
        raise ErrorIdentidad("Esta solicitud ya se entregó. Inicia otra.", 409)
    if fila["aprobado_en"] is None:
        if fila["expira_en"] <= ahora:
            return {"estado": "expirado", "tipo": "acceso"}
        return {"estado": "pendiente", "tipo": "acceso"}
    if fila["expira_en"] <= ahora:
        raise ErrorIdentidad("La autorización venció antes de entregarse. Inicia otra.", 400)
    if fila["recordado_revocado"] is not None or fila["recordado_expira"] <= ahora or not fila["cuenta_activa"]:
        raise ErrorIdentidad("La sesión recordada ya no está activa. Entra con tu contraseña.", 401)
    sesion = crear_sesion_cuenta(
        con,
        str(fila["cuenta_id"]),
        dispositivo_id=str(fila["aprobado_dispositivo_id"]) if fila.get("aprobado_dispositivo_id") else None,
        credencial_id=str(fila["aprobado_credencial_id"]) if fila.get("aprobado_credencial_id") else None,
    )
    con.execute(
        "UPDATE cuentas_recordados SET ultimo_uso_en = now(), expira_en = now() + make_interval(days => %s) WHERE id = %s",
        (_dias_recordar(), str(fila["recordado_id"])),
    )
    con.execute(
        "UPDATE cuentas_recordar_solicitudes SET entregado_en = now() WHERE id = %s",
        (str(fila["id"]),),
    )
    registrar_evento(
        con, "sesion_iniciada", cuenta_id=str(fila["cuenta_id"]), servicio=servicio,
        detalle={"metodo": f"passkey_escritorio_{fila['metodo']}", "solicitud_id": str(fila["id"])},
    )
    return {
        "estado": "aprobado",
        "tipo": "acceso",
        "token": sesion["token"],
        "expira_en": sesion["expira_en"],
        "cuenta": {"nombre": fila["cuenta_nombre"], "email": fila["email"]},
    }


def listar_servicios(con, cuenta_id: str) -> list[dict]:
    filas = con.execute(
        "SELECT * FROM cuentas_servicios WHERE cuenta_id = %s ORDER BY servicio", (cuenta_id,)
    ).fetchall()
    return [
        {
            "servicio": f["servicio"],
            "estado": f["estado"],
            "notas": f["notas"],
            "instalado_por": f["instalado_por"],
            "instalado_en": f["instalado_en"].isoformat(),
            "operativo_por": f["operativo_por"],
            "operativo_en": f["operativo_en"].isoformat() if f["operativo_en"] else None,
            "actualizado_en": f["actualizado_en"].isoformat(),
            "instalador_url": url_instalador(f["servicio"]),
        }
        for f in filas
    ]


def instalar_servicio(con, cuenta_id: str, servicio: str, tecnico: dict, notas: str | None = None) -> dict:
    if servicio not in SERVICIOS:
        raise ErrorIdentidad("Servicio inválido. Usa auditoria o contabilidad.", 400)
    obtener_cuenta(con, cuenta_id)
    fila = con.execute(
        """
        INSERT INTO cuentas_servicios (cuenta_id, servicio, estado, notas, instalado_por)
        VALUES (%s, %s, 'instalado', %s, %s)
        ON CONFLICT (cuenta_id, servicio) DO UPDATE SET
            estado = CASE WHEN cuentas_servicios.estado = 'operativo' THEN 'operativo' ELSE 'instalado' END,
            notas = COALESCE(EXCLUDED.notas, cuentas_servicios.notas),
            instalado_por = EXCLUDED.instalado_por,
            instalado_en = now(),
            actualizado_en = now()
        RETURNING *
        """,
        (cuenta_id, servicio, (notas or "").strip()[:500] or None, tecnico.get("email")),
    ).fetchone()
    _recalcular_confiable(con, cuenta_id)
    registrar_evento(
        con, "servicio_instalado", cuenta_id=cuenta_id, tecnico_id=str(tecnico.get("id") or tecnico.get("tecnico_id") or "") or None,
        servicio=servicio, detalle={"por": tecnico.get("email")},
    )
    return {"servicio": fila["servicio"], "estado": fila["estado"]}


def quitar_servicio(con, cuenta_id: str, servicio: str) -> None:
    if servicio not in SERVICIOS:
        raise ErrorIdentidad("Servicio inválido.", 400)
    obtener_cuenta(con, cuenta_id)
    existe = con.execute(
        "SELECT 1 FROM cuentas_membresias WHERE cuenta_id = %s AND servicio = %s AND activo", (cuenta_id, servicio)
    ).fetchone()
    if existe:
        raise ErrorIdentidad("El servicio tiene empresas vinculadas; desvincúlalas antes de quitarlo.", 409)
    con.execute("DELETE FROM cuentas_servicios WHERE cuenta_id = %s AND servicio = %s", (cuenta_id, servicio))
    _recalcular_confiable(con, cuenta_id)
    registrar_evento(con, "servicio_retirado", cuenta_id=cuenta_id, servicio=servicio)


def activar_servicio(con, cuenta_id: str, servicio: str, tecnico: dict) -> dict:
    obtener_cuenta(con, cuenta_id)
    fila = con.execute(
        "SELECT * FROM cuentas_servicios WHERE cuenta_id = %s AND servicio = %s", (cuenta_id, servicio)
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("Primero instala el servicio para esta cuenta.", 409)
    fila = con.execute(
        """
        UPDATE cuentas_servicios
           SET estado = 'operativo', operativo_por = %s, operativo_en = COALESCE(operativo_en, now()), actualizado_en = now()
         WHERE cuenta_id = %s AND servicio = %s
        RETURNING *
        """,
        (tecnico.get("email"), cuenta_id, servicio),
    ).fetchone()
    registrar_evento(con, "servicio_operativo", cuenta_id=cuenta_id, servicio=servicio, detalle={"por": tecnico.get("email")})
    return {"servicio": fila["servicio"], "estado": fila["estado"], "operativo_en": fila["operativo_en"].isoformat()}


def pausar_servicio(con, cuenta_id: str, servicio: str, tecnico: dict) -> dict:
    obtener_cuenta(con, cuenta_id)
    fila = con.execute(
        "UPDATE cuentas_servicios SET estado = 'instalado', actualizado_en = now() WHERE cuenta_id = %s AND servicio = %s RETURNING *",
        (cuenta_id, servicio),
    ).fetchone()
    if not fila:
        raise ErrorIdentidad("El servicio no está instalado para esta cuenta.", 404)
    registrar_evento(con, "servicio_pausado", cuenta_id=cuenta_id, servicio=servicio, detalle={"por": tecnico.get("email")})
    return {"servicio": fila["servicio"], "estado": fila["estado"]}


def crear_membresia(con, cuenta_id: str, servicio: str, tenant_id: str, usuario_local_id: str, rol: str, tecnico_email: str | None = None) -> dict:
    if servicio not in SERVICIOS:
        raise ErrorIdentidad("Servicio inválido.", 400)
    if rol not in ROLES:
        raise ErrorIdentidad(f"Rol inválido. Válidos: {', '.join(ROLES)}.", 400)
    servicio_cuenta = con.execute(
        "SELECT estado FROM cuentas_servicios WHERE cuenta_id = %s AND servicio = %s", (cuenta_id, servicio)
    ).fetchone()
    if not servicio_cuenta:
        raise ErrorIdentidad("Primero instala el servicio para esta cuenta (rol Dev).", 409)
    fila = con.execute(
        """
        INSERT INTO cuentas_membresias (cuenta_id, servicio, tenant_id, usuario_local_id, rol, creado_por)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (cuenta_id, servicio, tenant_id) DO UPDATE SET
            usuario_local_id = EXCLUDED.usuario_local_id,
            rol = EXCLUDED.rol,
            activo = true
        RETURNING *
        """,
        (cuenta_id, servicio, tenant_id, usuario_local_id, rol, tecnico_email),
    ).fetchone()
    registrar_evento(
        con, "membresia_creada", cuenta_id=cuenta_id, servicio=servicio,
        detalle={"tenant_id": str(tenant_id), "rol": rol, "por": tecnico_email},
    )
    return fila


def listar_membresias(con, cuenta_id: str, servicio: str | None = None, *, solo_operativas: bool = False) -> list[dict]:
    consulta = """
        SELECT m.*, COALESCE(s.estado, 'instalado') AS servicio_estado
        FROM cuentas_membresias m
        LEFT JOIN cuentas_servicios s ON s.cuenta_id = m.cuenta_id AND s.servicio = m.servicio
        WHERE m.cuenta_id = %s AND m.activo
    """
    parametros: list = [cuenta_id]
    if servicio:
        consulta += " AND m.servicio = %s"
        parametros.append(servicio)
    if solo_operativas:
        consulta += " AND s.estado = 'operativo'"
    consulta += " ORDER BY m.servicio, m.creado_en"
    filas = con.execute(consulta, tuple(parametros)).fetchall()
    return [
        {
            "id": str(f["id"]),
            "servicio": f["servicio"],
            "servicio_estado": f["servicio_estado"],
            "tenant_id": str(f["tenant_id"]),
            "usuario_local_id": str(f["usuario_local_id"]),
            "rol": f["rol"],
            "activo": f["activo"],
            "creado_en": f["creado_en"].isoformat(),
        }
        for f in filas
    ]


def eliminar_membresia(con, cuenta_id: str, servicio: str, tenant_id: str) -> None:
    obtener_cuenta(con, cuenta_id)
    con.execute(
        "UPDATE cuentas_membresias SET activo = false WHERE cuenta_id = %s AND servicio = %s AND tenant_id = %s",
        (cuenta_id, servicio, tenant_id),
    )
    registrar_evento(con, "membresia_desactivada", cuenta_id=cuenta_id, servicio=servicio, detalle={"tenant_id": str(tenant_id)})


# --- desafíos de aprobación para la PWA (step-up con credenciales base) -----
def crear_desafio_aprobacion(con, cuenta_id: str, servicio: str, referencia: str) -> dict:
    credenciales = _credenciales_activas(con, cuenta_id, servicio)
    if not credenciales:
        raise ErrorIdentidad("Registra una passkey en este dispositivo antes de usarla para aprobar.", 400)
    desafio = nuevo_desafio_webauthn()
    con.execute(
        """
        INSERT INTO cuentas_desafios (cuenta_id, servicio, proposito, referencia, challenge, expira_en)
        VALUES (%s, %s, 'aprobacion', %s, %s, now() + interval '5 minutes')
        """,
        (cuenta_id, servicio, referencia, desafio),
    )
    opciones = W.opciones_autenticacion(desafio, [{"credential_id": c["credential_id"]} for c in credenciales])
    return {"desafio": desafio, "publicKey": opciones}


def verificar_passkey_aprobacion(con, cuenta_id: str, servicio: str, referencia: str, passkey: dict) -> None:
    cuenta = {"id": cuenta_id}
    try:
        _verificar_passkey_con_desafio(con, cuenta, passkey, servicio=servicio, proposito="aprobacion", referencia=referencia)
    except ErrorIdentidad as error:
        raise ErrorIdentidad(error.mensaje, 400) from error


# --- técnicos de soporte (globales) ----------------------------------------
def crear_tecnico(email: str, nombre: str, password: str, *, con_mfa: bool = True, rol: str = "soporte") -> dict:
    """Crea o actualiza un técnico. El MFA TOTP es obligatorio siempre."""
    email = normalizar_email(email)
    nombre = validar_nombre(nombre)
    rol = (rol or "soporte").strip().lower()
    if rol not in ROLES_TECNICO:
        raise ValueError(f"Rol inválido: {rol!r}. Válidos: {', '.join(ROLES_TECNICO)}.")
    hash_ = hash_password(password or "")
    # Todo técnico de soporte nace con TOTP activo: con_mfa se conserva por
    # compatibilidad de la CLI, pero ya no se puede crear un técnico sin MFA.
    del con_mfa
    secreto = nuevo_secreto_mfa()
    sobre = cifrar_secreto(secreto)
    with conexion() as con:
        fila = con.execute(
            """
            INSERT INTO tecnicos (email, nombre, password_hash, rol, mfa_secreto, mfa_activo, mfa_ultimo_paso)
            VALUES (%s, %s, %s, %s, %s, true, NULL)
            ON CONFLICT (email) DO UPDATE SET
                nombre = EXCLUDED.nombre,
                password_hash = EXCLUDED.password_hash,
                rol = EXCLUDED.rol,
                mfa_secreto = EXCLUDED.mfa_secreto,
                mfa_activo = true,
                mfa_ultimo_paso = NULL,
                activo = true,
                intentos_fallidos = 0,
                bloqueado_hasta = NULL
            RETURNING id, email, nombre, rol, mfa_activo
            """,
            (email, nombre, hash_, rol, sobre),
        ).fetchone()
        registrar_evento(con, "tecnico_guardado", tecnico_id=str(fila["id"]), detalle={"email": email, "rol": rol, "mfa": True})
    resultado = tecnico_publico(fila)
    resultado["secreto"] = secreto
    resultado["otpauth"] = uri_otpauth(secreto, email, "Soporte CFDI")
    return resultado


def autenticar_tecnico(con, email: str, password: str, codigo: str | None = None) -> dict:
    email = (email or "").strip().lower()
    generico = "Correo, contraseña o código incorrectos."
    tecnico = con.execute("SELECT * FROM tecnicos WHERE email = %s FOR UPDATE", (email,)).fetchone()
    if not tecnico or not tecnico["activo"]:
        raise ErrorIdentidad(generico, 401)
    ahora = datetime.now(timezone.utc)
    if tecnico["bloqueado_hasta"] and tecnico["bloqueado_hasta"] > ahora:
        restan = max(1, int((tecnico["bloqueado_hasta"] - ahora).total_seconds() // 60) + 1)
        raise ErrorIdentidad(f"Demasiados intentos. Intenta de nuevo en {restan} minuto(s).", 429)
    valido = verificar_password(password or "", tecnico["password_hash"])
    if valido and (not tecnico["mfa_activo"] or not tecnico["mfa_secreto"]):
        # Un técnico dado de alta antes de que el MFA fuera obligatorio no
        # puede entrar a /soporte/ hasta que un Admin regenere su alta.
        raise ErrorIdentidad(
            "Tu cuenta de soporte no tiene MFA configurado. Pide a un Admin que regenere tu alta con api_cli.py tecnico.",
            403,
        )
    if valido:
        secreto = _secreto_mfa(tecnico["mfa_secreto"])
        paso = verificar_totp(secreto, (codigo or "").strip(), ultimo_paso=tecnico["mfa_ultimo_paso"]) if secreto else None
        if paso is None:
            valido = False
        else:
            con.execute("UPDATE tecnicos SET mfa_ultimo_paso = %s WHERE id = %s", (paso, tecnico["id"]))
            tecnico = {**tecnico, "mfa_ultimo_paso": paso}
    if not valido:
        intentos = (tecnico["intentos_fallidos"] or 0) + 1
        if intentos >= _max_intentos():
            con.execute(
                "UPDATE tecnicos SET intentos_fallidos = 0, bloqueado_hasta = now() + make_interval(mins => %s) WHERE id = %s",
                (_minutos_bloqueo(), tecnico["id"]),
            )
        else:
            con.execute("UPDATE tecnicos SET intentos_fallidos = %s WHERE id = %s", (intentos, tecnico["id"]))
        con.commit()
        raise ErrorIdentidad(generico, 401)
    con.execute("UPDATE tecnicos SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s", (tecnico["id"],))
    return tecnico


def crear_sesion_tecnico(con, tecnico_id: str) -> dict:
    token = secrets.token_urlsafe(32)
    fila = con.execute(
        """
        INSERT INTO tecnicos_sesiones (tecnico_id, token_hash, expira_en)
        VALUES (%s, %s, now() + make_interval(hours => %s))
        RETURNING expira_en
        """,
        (tecnico_id, huella_token(token), _horas_sesion()),
    ).fetchone()
    return {"token": token, "expira_en": fila["expira_en"].isoformat()}


def tecnico_por_token(con, token: str) -> dict | None:
    if not token:
        return None
    return con.execute(
        """
        UPDATE tecnicos_sesiones s
           SET ultima_actividad = now()
          FROM tecnicos t
         WHERE s.token_hash = %s AND s.tecnico_id = t.id
           AND s.revocada_en IS NULL AND s.expira_en > now() AND t.activo
           AND t.mfa_activo AND t.mfa_secreto IS NOT NULL
        RETURNING t.id, t.email, t.nombre, t.rol, t.mfa_activo, s.id AS sesion_id
        """,
        (huella_token(token),),
    ).fetchone()


def cerrar_sesion_tecnico(con, sesion_id: str) -> None:
    con.execute("UPDATE tecnicos_sesiones SET revocada_en = now() WHERE id = %s", (sesion_id,))


# --- resúmenes para el panel y la cuenta -----------------------------------
def resumen_cuenta(con, cuenta_id: str) -> dict:
    cuenta = obtener_cuenta(con, cuenta_id)
    credenciales = _credenciales_activas(con, cuenta_id)
    return {
        "cuenta": {
            **cuenta_publica(cuenta),
            "passkeys": len([c for c in credenciales if c["dispositivo_id"] is None]),
            "credenciales": len(credenciales),
        },
        "servicios": listar_servicios(con, cuenta_id),
        "dispositivos": listar_dispositivos(con, cuenta_id),
        "membresias": listar_membresias(con, cuenta_id),
    }


def listar_cuentas(con) -> list[dict]:
    filas = con.execute(
        """
        SELECT c.id, c.email, c.nombre, c.mfa_activo, c.activo, c.creado_en,
               (SELECT count(*) FROM cuentas_credenciales k WHERE k.cuenta_id = c.id AND k.revocado_en IS NULL) AS credenciales,
               (SELECT count(*) FROM cuentas_dispositivos d WHERE d.cuenta_id = c.id AND d.revocado_en IS NULL AND d.confiable) AS dispositivos_confiables,
               (SELECT count(*) FROM cuentas_membresias m WHERE m.cuenta_id = c.id AND m.activo) AS membresias,
               (SELECT array_agg(s.servicio || ':' || s.estado ORDER BY s.servicio) FROM cuentas_servicios s WHERE s.cuenta_id = c.id) AS servicios
        FROM cuentas c
        ORDER BY c.creado_en DESC, c.email
        """
    ).fetchall()
    return [
        {
            **cuenta_publica(f),
            "credenciales": f["credenciales"],
            "dispositivos_confiables": f["dispositivos_confiables"],
            "membresias": f["membresias"],
            "servicios": f["servicios"] or [],
        }
        for f in filas
    ]


def cuenta_por_membresia(con, *, cuenta_email: str | None = None, usuario_local_id: str | None = None, servicio: str | None = None) -> dict | None:
    """Busca la cuenta base de un usuario local (para compatibilidad con sesiones ligadas)."""
    if cuenta_email:
        return con.execute("SELECT * FROM cuentas WHERE email = %s", ((cuenta_email or "").strip().lower(),)).fetchone()
    if usuario_local_id and servicio:
        fila = con.execute(
            "SELECT c.* FROM cuentas_membresias m JOIN cuentas c ON c.id = m.cuenta_id "
            "WHERE m.usuario_local_id = %s AND m.servicio = %s AND m.activo",
            (usuario_local_id, servicio),
        ).fetchone()
        return fila
    return None
