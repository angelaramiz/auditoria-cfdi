"""API de identidad, MFA y autorizaciones temporales.

Primera rebanada de la Fase 1: autenticación por empresa, sesiones opacas,
roles, MFA con TOTP y autorizaciones de un solo uso con segundo aprobador.

Correr en desarrollo:
    uvicorn api:aplicacion --host 127.0.0.1 --port 8000

Variables de entorno:
    DATABASE_URL              cadena de conexión a PostgreSQL
    AUDITORIA_SESION_HORAS    duración de la sesión (por omisión 12)
    AUDITORIA_ORIGENES        orígenes CORS separados por coma (opcional)
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

try:  # FastAPI solo hace falta para el servidor HTTP, no para el motor.
    from fastapi import Depends, FastAPI, Header, HTTPException
    from fastapi.middleware.cors import CORSMiddleware
    from pydantic import BaseModel, Field
except ImportError as error:  # pragma: no cover
    raise SystemExit("Faltan dependencias de la API: pip install fastapi uvicorn") from error

from seguridad import (
    ACCIONES_SENSIBLES,
    ROLES,
    VIGENCIA_SOLICITUD,
    accion_sensible,
    es_huella_valida,
    huella_token,
    nuevo_secreto_mfa,
    nuevo_token,
    tenant_del_token,
    uri_otpauth,
    verificar_password,
    verificar_totp,
)

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
VERSION = "0.2.0"

aplicacion = FastAPI(
    title="Auditoría CFDI API",
    version=VERSION,
    description="Identidad, MFA y autorizaciones temporales sobre PostgreSQL con aislamiento por empresa.",
)
_origenes = [o.strip() for o in os.environ.get("AUDITORIA_ORIGENES", "").split(",") if o.strip()]
if _origenes:
    aplicacion.add_middleware(
        CORSMiddleware,
        allow_origins=_origenes,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "X-Autorizacion"],
    )


# --- infraestructura -------------------------------------------------------
def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DSN_POR_OMISION)


def _horas_sesion() -> int:
    try:
        horas = int(os.environ.get("AUDITORIA_SESION_HORAS", "12"))
    except ValueError:
        horas = 12
    return max(1, min(horas, 168))


@contextmanager
def conexion(tenant_id: str | UUID | None = None) -> Iterator[dict]:
    """Transacción como rol_app con la empresa fijada. RLS hace el resto."""
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield con


def _bitacora(con, tenant_id, usuario_id, evento: str, detalle: dict | None = None) -> None:
    con.execute(
        "INSERT INTO bitacora (tenant_id, usuario_id, evento, detalle) VALUES (%s, %s, %s, %s::jsonb)",
        (str(tenant_id), str(usuario_id) if usuario_id else None, evento, json.dumps(detalle or {}, ensure_ascii=False)),
    )


def _vencida(expira_en: datetime) -> bool:
    return datetime.now(timezone.utc) > expira_en


def _usuario_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "mfa_activo": fila["mfa_activo"],
    }


# --- modelos ---------------------------------------------------------------
class LoginEntrada(BaseModel):
    empresa: str = Field(min_length=12, max_length=13, description="RFC de la empresa")
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


class CodigoEntrada(BaseModel):
    codigo: str = Field(min_length=6, max_length=6)


class AutorizacionEntrada(BaseModel):
    accion: str = Field(max_length=60)
    recurso: str | None = Field(default=None, max_length=200)
    huella: str | None = Field(default=None, max_length=64)
    proposito: str | None = Field(default=None, max_length=300)


class RolEntrada(BaseModel):
    rol: str


# --- dependencia de sesión -------------------------------------------------
def sesion_actual(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sesión requerida.")
    token = authorization.split(" ", 1)[1].strip()
    tenant_id = tenant_del_token(token)
    if not tenant_id:
        raise HTTPException(status_code=401, detail="Token de sesión inválido.")
    with conexion(tenant_id) as con:
        fila = con.execute(
            """
            SELECT s.id AS sesion_id, s.usuario_id, s.tenant_id, s.expira_en,
                   u.email, u.nombre, u.rol, u.mfa_activo, u.activo,
                   t.nombre AS empresa_nombre, t.rfc AS empresa_rfc
            FROM sesiones s
            JOIN usuarios u ON u.id = s.usuario_id
            JOIN tenants t ON t.id = s.tenant_id
            WHERE s.token_hash = %s AND s.revocada_en IS NULL
              AND s.expira_en > now() AND u.activo
            """,
            (huella_token(token),),
        ).fetchone()
        if not fila:
            raise HTTPException(status_code=401, detail="La sesión no existe, expiró o fue revocada.")
        con.execute("UPDATE sesiones SET ultima_actividad = now() WHERE id = %s", (fila["sesion_id"],))
    return dict(fila)


# --- salud y sesiones ------------------------------------------------------
@aplicacion.get("/salud")
def salud() -> dict:
    with conexion() as con:
        con.execute("SELECT 1")
    return {"estado": "ok", "version": VERSION}


@aplicacion.post("/api/v1/sesiones", status_code=201)
def iniciar_sesion(entrada: LoginEntrada) -> dict:
    rfc = entrada.empresa.strip().upper()
    email = entrada.email.strip().lower()
    with conexion() as con:
        fila = con.execute("SELECT tenant_por_rfc(%s) AS id", (rfc,)).fetchone()
    tenant_id = fila["id"] if fila else None
    if not tenant_id:
        raise HTTPException(status_code=401, detail="Empresa, correo o contraseña incorrectos.")

    fallo = False
    respuesta: dict = {}
    with conexion(tenant_id) as con:
        usuario = con.execute(
            "SELECT id, email, nombre, rol, password_hash, mfa_activo, activo FROM usuarios WHERE email = %s",
            (email,),
        ).fetchone()
        if not usuario or not usuario["activo"] or not verificar_password(entrada.password, usuario["password_hash"]):
            _bitacora(con, tenant_id, usuario["id"] if usuario else None, "sesion_fallida", {"email": email[:120]})
            fallo = True
        else:
            empresa = con.execute("SELECT nombre, rfc FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
            token = nuevo_token(str(tenant_id))
            horas = _horas_sesion()
            creada = con.execute(
                """
                INSERT INTO sesiones (tenant_id, usuario_id, token_hash, expira_en)
                VALUES (%s, %s, %s, now() + make_interval(hours => %s))
                RETURNING id, expira_en
                """,
                (str(tenant_id), usuario["id"], huella_token(token), horas),
            ).fetchone()
            _bitacora(con, tenant_id, usuario["id"], "sesion_iniciada", {"sesion_id": str(creada["id"])})
            respuesta = {
                "token": token,
                "expira_en": creada["expira_en"].isoformat(),
                "usuario": _usuario_publico(usuario),
                "empresa": {"id": str(tenant_id), "nombre": empresa["nombre"], "rfc": empresa["rfc"]},
            }
    if fallo:
        raise HTTPException(status_code=401, detail="Empresa, correo o contraseña incorrectos.")
    return respuesta


@aplicacion.delete("/api/v1/sesiones/actual")
def cerrar_sesion(sesion: dict = Depends(sesion_actual)) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        con.execute("UPDATE sesiones SET revocada_en = now() WHERE id = %s", (sesion["sesion_id"],))
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "sesion_cerrada", {"sesion_id": str(sesion["sesion_id"])})
    return {"ok": True}


@aplicacion.get("/api/v1/yo")
def perfil(sesion: dict = Depends(sesion_actual)) -> dict:
    return {
        "usuario": {
            "id": str(sesion["usuario_id"]),
            "email": sesion["email"],
            "nombre": sesion["nombre"],
            "rol": sesion["rol"],
            "mfa_activo": sesion["mfa_activo"],
        },
        "empresa": {
            "id": str(sesion["tenant_id"]),
            "nombre": sesion["empresa_nombre"],
            "rfc": sesion["empresa_rfc"],
        },
    }


# --- MFA -------------------------------------------------------------------
@aplicacion.post("/api/v1/yo/mfa/iniciar")
def iniciar_mfa(sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion["mfa_activo"]:
        raise HTTPException(status_code=409, detail="MFA ya está activo para este usuario.")
    secreto = nuevo_secreto_mfa()
    with conexion(sesion["tenant_id"]) as con:
        con.execute(
            "UPDATE usuarios SET mfa_secreto = %s, mfa_ultimo_paso = NULL WHERE id = %s",
            (secreto, sesion["usuario_id"]),
        )
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "mfa_iniciado")
    return {"secreto": secreto, "otpauth": uri_otpauth(secreto, sesion["email"])}


@aplicacion.post("/api/v1/yo/mfa/activar")
def activar_mfa(entrada: CodigoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        usuario = con.execute(
            "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
            (sesion["usuario_id"],),
        ).fetchone()
        if not usuario or not usuario["mfa_secreto"]:
            raise HTTPException(status_code=400, detail="Primero inicia el alta de MFA.")
        paso = verificar_totp(usuario["mfa_secreto"], entrada.codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
        if paso is None:
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        con.execute(
            "UPDATE usuarios SET mfa_activo = true, mfa_ultimo_paso = %s WHERE id = %s",
            (paso, sesion["usuario_id"]),
        )
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "mfa_activado")
    return {"ok": True, "mfa_activo": True}


# --- autorizaciones temporales --------------------------------------------
@aplicacion.post("/api/v1/autorizaciones", status_code=201)
def crear_autorizacion(entrada: AutorizacionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    accion = accion_sensible(entrada.accion)
    if not accion:
        raise HTTPException(status_code=400, detail="Acción sensible no reconocida.")
    if not sesion["mfa_activo"]:
        raise HTTPException(status_code=400, detail="Active MFA antes de autorizar operaciones sensibles.")
    huella = (entrada.huella or "").strip().lower() or None
    if huella and not es_huella_valida(huella):
        raise HTTPException(status_code=400, detail="La huella debe ser un SHA-256 en hexadecimal de 64 caracteres.")
    with conexion(sesion["tenant_id"]) as con:
        fila = con.execute(
            """
            INSERT INTO autorizaciones
                (tenant_id, usuario_id, sesion_id, accion, recurso, huella, proposito, requiere_aprobador, expira_en)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))
            RETURNING id, estado, expira_en, requiere_aprobador
            """,
            (
                str(sesion["tenant_id"]),
                sesion["usuario_id"],
                sesion["sesion_id"],
                accion.codigo,
                (entrada.recurso or "").strip()[:200] or None,
                huella,
                (entrada.proposito or "").strip()[:300] or None,
                accion.requiere_segundo_aprobador,
                VIGENCIA_SOLICITUD,
            ),
        ).fetchone()
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "autorizacion_creada",
            {"autorizacion_id": str(fila["id"]), "accion": accion.codigo, "recurso": entrada.recurso},
        )
    return {
        "id": str(fila["id"]),
        "estado": fila["estado"],
        "expira_en": fila["expira_en"].isoformat(),
        "requiere_aprobador": fila["requiere_aprobador"],
        "descripcion": accion.descripcion,
    }


def _autorizacion_propia(con, sesion: dict, autorizacion_id: UUID) -> dict:
    fila = con.execute("SELECT * FROM autorizaciones WHERE id = %s FOR UPDATE", (autorizacion_id,)).fetchone()
    if not fila or str(fila["usuario_id"]) != str(sesion["usuario_id"]):
        raise HTTPException(status_code=404, detail="Autorización no encontrada.")
    return fila


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/confirmar")
def confirmar_autorizacion(
    autorizacion_id: UUID, entrada: CodigoEntrada, sesion: dict = Depends(sesion_actual)
) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        a = _autorizacion_propia(con, sesion, autorizacion_id)
        if a["estado"] != "pendiente":
            raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
        if _vencida(a["expira_en"]):
            raise HTTPException(status_code=400, detail="La solicitud expiró; vuelve a crearla.")
        usuario = con.execute(
            "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
            (sesion["usuario_id"],),
        ).fetchone()
        if not usuario or not usuario["mfa_activo"] or not usuario["mfa_secreto"]:
            raise HTTPException(status_code=400, detail="El usuario no tiene MFA activo.")
        paso = verificar_totp(usuario["mfa_secreto"], entrada.codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
        if paso is None:
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        estado = "espera_aprobacion" if a["requiere_aprobador"] else "aprobada"
        con.execute("UPDATE usuarios SET mfa_ultimo_paso = %s WHERE id = %s", (paso, sesion["usuario_id"]))
        con.execute(
            """
            UPDATE autorizaciones
               SET estado = %s, aprobada_en = CASE WHEN %s = 'aprobada' THEN now() ELSE aprobada_en END
             WHERE id = %s
            """,
            (estado, estado, autorizacion_id),
        )
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "autorizacion_confirmada",
            {"autorizacion_id": str(autorizacion_id), "estado": estado},
        )
    return {"ok": True, "estado": estado}


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/aprobar")
def aprobar_autorizacion(
    autorizacion_id: UUID, entrada: CodigoEntrada, sesion: dict = Depends(sesion_actual)
) -> dict:
    if sesion["rol"] != "administrador":
        raise HTTPException(status_code=403, detail="Solo un administrador puede aprobar.")
    with conexion(sesion["tenant_id"]) as con:
        a = con.execute("SELECT * FROM autorizaciones WHERE id = %s FOR UPDATE", (autorizacion_id,)).fetchone()
        if not a:
            raise HTTPException(status_code=404, detail="Autorización no encontrada.")
        if str(a["usuario_id"]) == str(sesion["usuario_id"]):
            raise HTTPException(status_code=409, detail="Quien solicita no puede aprobar su propia autorización.")
        if a["estado"] != "espera_aprobacion":
            raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
        if _vencida(a["expira_en"]):
            raise HTTPException(status_code=400, detail="La solicitud expiró.")
        usuario = con.execute(
            "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
            (sesion["usuario_id"],),
        ).fetchone()
        if not usuario or not usuario["mfa_activo"] or not usuario["mfa_secreto"]:
            raise HTTPException(status_code=400, detail="El aprobador no tiene MFA activo.")
        paso = verificar_totp(usuario["mfa_secreto"], entrada.codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
        if paso is None:
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        con.execute("UPDATE usuarios SET mfa_ultimo_paso = %s WHERE id = %s", (paso, sesion["usuario_id"]))
        con.execute(
            "UPDATE autorizaciones SET estado = 'aprobada', aprobada_por = %s, aprobada_en = now() WHERE id = %s",
            (sesion["usuario_id"], autorizacion_id),
        )
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "autorizacion_aprobada",
            {"autorizacion_id": str(autorizacion_id), "solicitante": str(a["usuario_id"])},
        )
    return {"ok": True, "estado": "aprobada"}


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/token")
def emitir_token_autorizacion(autorizacion_id: UUID, sesion: dict = Depends(sesion_actual)) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        a = _autorizacion_propia(con, sesion, autorizacion_id)
        if a["estado"] != "aprobada":
            raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
        if _vencida(a["expira_en"]):
            raise HTTPException(status_code=400, detail="La solicitud expiró.")
        accion = accion_sensible(a["accion"])
        segundos = accion.segundos_vigencia if accion else 300
        token = nuevo_token(str(sesion["tenant_id"]))
        fila = con.execute(
            """
            UPDATE autorizaciones
               SET estado = 'emitida', token_hash = %s, emitida_en = now(),
                   expira_en = now() + make_interval(secs => %s)
             WHERE id = %s
             RETURNING expira_en
            """,
            (huella_token(token), segundos, autorizacion_id),
        ).fetchone()
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "autorizacion_emitida",
            {"autorizacion_id": str(autorizacion_id), "accion": a["accion"]},
        )
    return {
        "token": token,
        "expira_en": fila["expira_en"].isoformat(),
        "accion": a["accion"],
        "recurso": a["recurso"],
    }


def _consumir_token(con, sesion: dict, token: str | None, accion: str, recurso: str) -> UUID:
    """Marca la autorización como usada de forma atómica y devuelve su id."""
    if not token:
        raise HTTPException(status_code=403, detail="Esta operación requiere una autorización temporal.")
    fila = con.execute(
        """
        UPDATE autorizaciones
           SET estado = 'usada', usada_en = now()
         WHERE token_hash = %s AND estado = 'emitida' AND expira_en > now()
           AND accion = %s AND recurso = %s
           AND usuario_id = %s AND sesion_id = %s AND tenant_id = tenant_actual()
         RETURNING id
        """,
        (
            huella_token(token),
            accion,
            recurso,
            sesion["usuario_id"],
            sesion["sesion_id"],
        ),
    ).fetchone()
    if not fila:
        raise HTTPException(
            status_code=403,
            detail="La autorización no es válida, expiró, ya se usó o no corresponde a esta operación.",
        )
    return fila["id"]


# --- usuarios y operación sensible de ejemplo ------------------------------
@aplicacion.get("/api/v1/usuarios")
def listar_usuarios(sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion["rol"] != "administrador":
        raise HTTPException(status_code=403, detail="Solo un administrador puede listar usuarios.")
    with conexion(sesion["tenant_id"]) as con:
        filas = con.execute(
            "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en FROM usuarios ORDER BY creado_en, email"
        ).fetchall()
    return {
        "usuarios": [
            {
                **_usuario_publico(fila),
                "activo": fila["activo"],
                "creado_en": fila["creado_en"].isoformat(),
            }
            for fila in filas
        ]
    }


@aplicacion.patch("/api/v1/usuarios/{usuario_id}/rol")
def cambiar_rol(
    usuario_id: UUID,
    entrada: RolEntrada,
    x_autorizacion: str | None = Header(default=None, alias="X-Autorizacion"),
    sesion: dict = Depends(sesion_actual),
) -> dict:
    if sesion["rol"] != "administrador":
        raise HTTPException(status_code=403, detail="Solo un administrador puede cambiar roles.")
    if entrada.rol not in ROLES:
        raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
    with conexion(sesion["tenant_id"]) as con:
        autorizacion_id = _consumir_token(con, sesion, x_autorizacion, "usuario:rol", str(usuario_id))
        objetivo = con.execute("SELECT id, email, rol FROM usuarios WHERE id = %s", (usuario_id,)).fetchone()
        if not objetivo:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")
        con.execute("UPDATE usuarios SET rol = %s WHERE id = %s", (entrada.rol, usuario_id))
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "rol_cambiado",
            {
                "usuario_id": str(usuario_id),
                "rol_anterior": objetivo["rol"],
                "rol_nuevo": entrada.rol,
                "autorizacion_id": str(autorizacion_id),
            },
        )
    return {"ok": True, "usuario_id": str(usuario_id), "rol": entrada.rol}


@aplicacion.get("/api/v1/bitacora")
def ver_bitacora(sesion: dict = Depends(sesion_actual), limite: int = 100) -> dict:
    if sesion["rol"] not in ("administrador", "auditor"):
        raise HTTPException(status_code=403, detail="Solo administradores y auditores pueden ver la bitácora.")
    limite = max(1, min(limite, 500))
    with conexion(sesion["tenant_id"]) as con:
        filas = con.execute(
            """
            SELECT b.id, b.evento, b.detalle, b.creado_en, b.usuario_id, u.email
            FROM bitacora b LEFT JOIN usuarios u ON u.id = b.usuario_id
            ORDER BY b.id DESC LIMIT %s
            """,
            (limite,),
        ).fetchall()
    return {
        "eventos": [
            {
                "id": fila["id"],
                "evento": fila["evento"],
                "detalle": fila["detalle"],
                "usuario": fila["email"],
                "creado_en": fila["creado_en"].isoformat(),
            }
            for fila in filas
        ]
    }


@aplicacion.get("/api/v1/acciones-sensibles")
def listar_acciones(sesion: dict = Depends(sesion_actual)) -> dict:
    return {
        "acciones": [
            {
                "codigo": a.codigo,
                "descripcion": a.descripcion,
                "segundos_vigencia": a.segundos_vigencia,
                "requiere_aprobador": a.requiere_segundo_aprobador,
            }
            for a in ACCIONES_SENSIBLES.values()
        ]
    }
