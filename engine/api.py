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
import mimetypes
import os
import pathlib
import sys
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

try:  # FastAPI solo hace falta para el servidor HTTP, no para el motor.
    from fastapi import Depends, FastAPI, Header, HTTPException, Query
    from fastapi.exceptions import RequestValidationError
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field
except ImportError as error:  # pragma: no cover
    raise SystemExit("Faltan dependencias de la API: pip install fastapi uvicorn") from error

import almacen
import identidad
import ota
import subir_originales
import webauthn as W
from bitacora import hash_evento as _hash_bitacora, registrar_evento as _bitacora
from boveda import cifrar_secreto, descifrar_secreto, es_sobre
from cripto import generar_llave_firma, verificar_firma_hibrida
from seguridad import (
    ACCIONES_SENSIBLES,
    MAX_INTENTOS_LOGIN,
    MINUTOS_BLOQUEO_LOGIN,
    ROLES,
    VIGENCIA_RECUPERACION,
    VIGENCIA_SOLICITUD,
    accion_sensible,
    es_huella_valida,
    hash_password,
    huella_token,
    nuevo_desafio_webauthn,
    nuevo_secreto_mfa,
    nuevo_token,
    nuevo_token_recuperacion,
    qr_svg,
    tenant_del_token,
    uri_otpauth,
    verificar_password,
    verificar_totp,
)
from servicio import (
    DESCRIPCIONES,
    NOMBRES,
    SERVICIO_PAR,
    SERVICIOS,
    nombre_servicio,
    servicio_actual,
)

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
VERSION = "0.38.0"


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


_WORKER_MOD: Any = None
_WORKER_ERROR: str | None = None


def _worker_en_hilo_configurado() -> bool:
    return os.environ.get("AUDITORIA_WORKER_EN_HILO", "").strip().lower() in ("1", "true", "si")


def _iniciar_worker_si_configurado() -> None:
    """Arranca el worker como hilo de la API cuando el servicio lo pide.

    En Render el plan gratuito no permite un worker de fondo aparte. El hilo
    comparte proceso con uvicorn: si /salud responde, el worker sigue vivo.
    """
    global _WORKER_MOD, _WORKER_ERROR
    if not _worker_en_hilo_configurado():
        return
    try:
        import worker as modulo_worker

        _WORKER_MOD = modulo_worker
        hilo = modulo_worker.iniciar_worker_en_hilo()
        print(f"Worker en hilo iniciado ({hilo.name}).", flush=True)
    except Exception as error:  # noqa: BLE001
        _WORKER_ERROR = f"{type(error).__name__}: {error}"[:500]
        print(f"No se pudo iniciar el worker en hilo: {_WORKER_ERROR}", file=sys.stderr, flush=True)


def _margen_latido_worker() -> float:
    """Segundos tolerados sin latido del worker en hilo antes de degradar /salud."""
    try:
        valor = float(os.environ.get("AUDITORIA_WORKER_LATIDO_MARGEN", "60"))
    except (TypeError, ValueError):
        valor = 60.0
    return max(5.0, min(valor, 3600.0))


def _worker_en_hilo_con_latido(info_worker: dict) -> bool:
    if info_worker.get("en_hilo") is not True:
        return True
    if info_worker.get("vivo") is not True or _WORKER_ERROR:
        return False
    referencia = info_worker.get("ultimo_latido") or info_worker.get("iniciado_en")
    if not referencia:
        return False
    try:
        momento = datetime.fromisoformat(str(referencia).replace("Z", "+00:00"))
    except ValueError:
        return False
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    edad = (datetime.now(timezone.utc) - momento).total_seconds()
    return edad <= _margen_latido_worker()


@asynccontextmanager
async def _ciclo_vida(_aplicacion):
    _iniciar_worker_si_configurado()
    subir_originales.iniciar_en_hilo()
    yield


aplicacion = FastAPI(
    title=f"{NOMBRES[servicio_actual()]} API",
    version=VERSION,
    description=(
        f"{DESCRIPCIONES[servicio_actual()]}. Identidad, MFA y autorizaciones "
        "temporales sobre PostgreSQL con aislamiento por empresa."
    ),
    lifespan=_ciclo_vida,
)


def _respuesta_validacion_segura(error: RequestValidationError) -> JSONResponse:
    """422 con campo y motivo; nunca devuelve el valor recibido ni secretos.

    El manejador por omisión de FastAPI incluye ``input`` (el cuerpo completo
    cuando falta un campo o llega como lista) y ``ctx``; aquí se descartan para
    que contraseñas, llaves y certificados no queden en respuestas ni logs.
    """
    detalle = []
    for item in error.errors():
        ubicacion = item.get("loc") or ()
        detalle.append({
            "type": str(item.get("type") or ""),
            "loc": [parte if isinstance(parte, (str, int)) else str(parte) for parte in ubicacion],
            "msg": str(item.get("msg") or ""),
        })
    return JSONResponse(status_code=422, content={"detail": detalle})


@aplicacion.exception_handler(RequestValidationError)
async def _manejador_validacion(_request, error: RequestValidationError) -> JSONResponse:
    return _respuesta_validacion_segura(error)


@aplicacion.exception_handler(almacen.ErrorAlmacen)
async def _manejador_almacen(_request, error: almacen.ErrorAlmacen) -> JSONResponse:
    """Almacén de originales caído: es pasajero, no un conflicto ni un archivo perdido."""
    print(f"Almacén de originales: {error}", file=sys.stderr, flush=True)
    return JSONResponse(
        status_code=503,
        content={"detail": "El almacén de archivos originales no responde; el archivo no se da por perdido. "
                           "Inténtalo de nuevo en unos minutos."},
    )


# El escritorio Electron usa el esquema propio `app://<producto>` y Vite en
# desarrollo los orígenes de localhost. `null` (file://, iframes sandbox) ya
# no se acepta: la sesión viaja en Authorization y no debe leerla un origen
# opaco ajeno a la app.
_origenes = [
    o.strip()
    for o in os.environ.get(
        "AUDITORIA_ORIGENES",
        "app://auditoria,app://contabilidad,http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if o.strip()
]
if _origenes:
    aplicacion.add_middleware(
        CORSMiddleware,
        allow_origins=_origenes,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "X-Autorizacion", "X-Solicitud"],
        expose_headers=[
            "Content-Disposition",
            "X-Exportacion-Filas",
            "X-Exportacion-Hoja",
            "X-Exportacion-Periodo",
        ],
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
def conexion(
    tenant_id: str | UUID | None = None,
    *,
    aislamiento: str | None = None,
    bloqueo_sesion: int | None = None,
    usuario_id: str | UUID | None = None,
    rol: str | None = None,
) -> Iterator[dict]:
    """Transacción como rol_app con la empresa fijada. RLS hace el resto.

    ``aislamiento`` permite abrir la transacción en REPEATABLE READ para una
    foto consistente sin bloquear escrituras; ``bloqueo_sesion`` toma un
    candado asesor de sesión (se libera al cerrar la conexión) antes de iniciar
    la instantánea, para serializar solo el periodo indicado.
    """
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        # O-6: sin JIT las consultas de bandeja/Análisis con miles de facturas
        # se mantienen por debajo de 1 s y el rendimiento no depende de que
        # PostgreSQL decida compilar al vuelo.
        con.execute("SET jit = off")
        if bloqueo_sesion is not None:
            con.execute("SELECT pg_advisory_lock(%s)", (int(bloqueo_sesion),))
            con.commit()
        if aislamiento:
            if aislamiento not in ("REPEATABLE READ", "SERIALIZABLE"):
                raise ValueError("Nivel de aislamiento no permitido.")
            con.execute(f"SET TRANSACTION ISOLATION LEVEL {aislamiento}")
        con.execute("SET ROLE rol_app")
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        if usuario_id:
            con.execute("SELECT set_config('app.usuario_id', %s, true)", (str(usuario_id),))
        if rol:
            con.execute("SELECT set_config('app.rol', %s, true)", (str(rol),))
        yield con


def _vencida(expira_en: datetime) -> bool:
    return datetime.now(timezone.utc) > expira_en


def _secreto_mfa(sobre: str | None) -> str | None:
    if not sobre:
        return None
    if es_sobre(sobre):
        try:
            return descifrar_secreto(sobre)
        except Exception:  # noqa: BLE001
            return None
    return sobre  # legado en texto claro: se migra al primer uso


def _guardar_secreto_mfa(con, usuario_id, secreto: str, *, activar: bool = False, ultimo_paso=None) -> None:
    sobre = cifrar_secreto(secreto)
    if activar:
        con.execute(
            "UPDATE usuarios SET mfa_secreto = %s, mfa_activo = true, mfa_ultimo_paso = %s WHERE id = %s",
            (sobre, ultimo_paso, usuario_id),
        )
    else:
        con.execute(
            "UPDATE usuarios SET mfa_secreto = %s, mfa_ultimo_paso = %s WHERE id = %s",
            (sobre, ultimo_paso, usuario_id),
        )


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
    codigo: str | None = Field(default=None, max_length=16, description="Código TOTP si el usuario tiene MFA activo")


class CodigoEntrada(BaseModel):
    codigo: str = Field(min_length=6, max_length=6)


class AutorizacionEntrada(BaseModel):
    accion: str = Field(max_length=60)
    recurso: str | None = Field(default=None, max_length=200)
    huella: str | None = Field(default=None, max_length=64)
    proposito: str | None = Field(default=None, max_length=300)


class RolEntrada(BaseModel):
    rol: str


class StepUpEntrada(BaseModel):
    """Confirmar o aprobar con TOTP o con una passkey (uno de los dos)."""

    codigo: str | None = Field(default=None, max_length=6)
    passkey: dict[str, Any] | None = None


class PasskeyRegistroEntrada(BaseModel):
    nombre: str = Field(default="Passkey", max_length=80)
    credential: dict[str, Any]


class PasskeyDesafioEntrada(BaseModel):
    proposito: str = Field(pattern="^(confirmacion|aprobacion)$")
    autorizacion_id: UUID


class RecuperacionEntrada(BaseModel):
    empresa: str = Field(min_length=12, max_length=13)
    email: str = Field(max_length=320)
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=8, max_length=256)


class CambioPasswordEntrada(BaseModel):
    actual: str = Field(max_length=256)
    nueva: str = Field(min_length=8, max_length=256)


# --- dependencia de sesión -------------------------------------------------
def _mfa_de_cuenta(cuenta_id) -> bool | None:
    """Estado de MFA de la cuenta base ligada al usuario local (None si no hay)."""
    if not cuenta_id:
        return None
    try:
        with identidad.conexion() as icon:
            fila = icon.execute("SELECT mfa_activo FROM cuentas WHERE id = %s", (str(cuenta_id),)).fetchone()
        return bool(fila and fila["mfa_activo"])
    except Exception:  # noqa: BLE001
        return False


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
                   u.email, u.nombre, u.rol, u.mfa_activo, u.activo, u.cuenta_id,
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
    resultado = dict(fila)
    mfa_base = _mfa_de_cuenta(resultado.get("cuenta_id"))
    if mfa_base is not None:
        resultado["mfa_activo"] = mfa_base
    return resultado


# --- salud y sesiones ------------------------------------------------------
@aplicacion.get("/salud")
def salud() -> dict:
    with conexion() as con:
        con.execute("SELECT 1")
    servicio = servicio_actual()
    if _WORKER_MOD is not None:
        info_worker = _WORKER_MOD.estado_worker()
    elif _worker_en_hilo_configurado():
        info_worker = {"en_hilo": True, "vivo": False}
    else:
        info_worker = {"en_hilo": False, "vivo": None}
    if _WORKER_ERROR:
        info_worker["error"] = _WORKER_ERROR
    cuerpo = {
        "estado": "ok",
        "version": VERSION,
        "servicio": servicio,
        "nombre": nombre_servicio(servicio),
        "worker": info_worker,
    }
    if not _worker_en_hilo_con_latido(info_worker):
        cuerpo["estado"] = "degradado"
        return JSONResponse(status_code=503, content=cuerpo)
    return cuerpo


@aplicacion.get("/api/v1/escritorio/actualizacion")
def actualizacion_escritorio(
    producto: str = Query(min_length=1, max_length=40),
    version: str = Query(min_length=1, max_length=40),
    plataforma: str = Query(default="win32", min_length=1, max_length=20),
    forzar: bool = Query(default=False),
) -> dict:
    """Canal OTA público: indica si el escritorio tiene una versión más nueva."""
    try:
        producto_ok, version_ok, plataforma_ok = ota.validar_consulta(producto, version, plataforma)
        manifiesto = ota.leer_manifiesto(forzar=forzar)
        return ota.resolver_actualizacion(manifiesto, producto_ok, version_ok, plataforma_ok)
    except ota.ErrorOTA as error:
        raise HTTPException(status_code=error.estado, detail=str(error)) from error


@aplicacion.post("/api/v1/sesiones", status_code=201)
def iniciar_sesion(entrada: LoginEntrada) -> dict:
    rfc = entrada.empresa.strip().upper()
    email = entrada.email.strip().lower()
    generico = "Empresa, correo o contraseña incorrectos."
    with conexion() as con:
        fila = con.execute("SELECT tenant_por_rfc(%s) AS id", (rfc,)).fetchone()
    tenant_id = fila["id"] if fila else None
    if not tenant_id:
        raise HTTPException(status_code=401, detail=generico)

    fallo = False
    bloqueado_hasta: datetime | None = None
    rechazo: HTTPException | None = None
    respuesta: dict = {}
    with conexion(tenant_id) as con:
        usuario = con.execute(
            """
            SELECT id, email, nombre, rol, password_hash, mfa_activo, mfa_secreto, mfa_ultimo_paso, activo,
                   intentos_fallidos, bloqueado_hasta, cuenta_id
            FROM usuarios WHERE email = %s FOR UPDATE
            """,
            (email,),
        ).fetchone()
        ahora = datetime.now(timezone.utc)
        if not usuario or not usuario["activo"]:
            _bitacora(con, tenant_id, usuario["id"] if usuario else None, "sesion_fallida", {"email": email[:120]})
            fallo = True
        elif usuario["cuenta_id"]:
            _bitacora(con, tenant_id, usuario["id"], "sesion_fallida", {"email": email[:120], "motivo": "cuenta_base"})
            rechazo = HTTPException(
                status_code=401,
                detail="Esta cuenta inicia sesión con su cuenta base (correo, contraseña y segundo factor).",
            )
        elif usuario["bloqueado_hasta"] and usuario["bloqueado_hasta"] > ahora:
            bloqueado_hasta = usuario["bloqueado_hasta"]
            _bitacora(con, tenant_id, usuario["id"], "sesion_bloqueada", {"email": email[:120]})
        elif not verificar_password(entrada.password, usuario["password_hash"]):
            intentos = (usuario["intentos_fallidos"] or 0) + 1
            if intentos >= _max_intentos():
                minutos = _minutos_bloqueo()
                bloqueado_hasta = ahora + timedelta(minutes=minutos)
                con.execute(
                    "UPDATE usuarios SET intentos_fallidos = %s, bloqueado_hasta = %s WHERE id = %s",
                    (intentos, bloqueado_hasta, usuario["id"]),
                )
                _bitacora(
                    con, tenant_id, usuario["id"], "sesion_bloqueada",
                    {"email": email[:120], "intentos": intentos, "minutos": minutos},
                )
            else:
                con.execute(
                    "UPDATE usuarios SET intentos_fallidos = %s WHERE id = %s",
                    (intentos, usuario["id"]),
                )
                _bitacora(
                    con, tenant_id, usuario["id"], "sesion_fallida",
                    {"email": email[:120], "intentos": intentos},
                )
                fallo = True
        else:
            mfa_ok = True
            if usuario["mfa_activo"]:
                secreto = _secreto_mfa(usuario["mfa_secreto"])
                paso = (
                    verificar_totp(secreto, (entrada.codigo or "").strip(), ultimo_paso=usuario["mfa_ultimo_paso"])
                    if secreto
                    else None
                )
                if paso is None:
                    mfa_ok = False
                    fallo = True
                    intentos = (usuario["intentos_fallidos"] or 0) + 1
                    if intentos >= _max_intentos():
                        minutos = _minutos_bloqueo()
                        bloqueado_hasta = ahora + timedelta(minutes=minutos)
                        con.execute(
                            "UPDATE usuarios SET intentos_fallidos = %s, bloqueado_hasta = %s WHERE id = %s",
                            (intentos, bloqueado_hasta, usuario["id"]),
                        )
                        _bitacora(
                            con, tenant_id, usuario["id"], "sesion_bloqueada",
                            {"email": email[:120], "intentos": intentos, "minutos": minutos, "motivo": "mfa"},
                        )
                    else:
                        con.execute(
                            "UPDATE usuarios SET intentos_fallidos = %s WHERE id = %s",
                            (intentos, usuario["id"]),
                        )
                        _bitacora(
                            con, tenant_id, usuario["id"], "sesion_fallida",
                            {"email": email[:120], "intentos": intentos, "motivo": "mfa"},
                        )
                else:
                    if es_sobre(usuario["mfa_secreto"]):
                        con.execute("UPDATE usuarios SET mfa_ultimo_paso = %s WHERE id = %s", (paso, usuario["id"]))
                    else:
                        _guardar_secreto_mfa(con, usuario["id"], secreto, ultimo_paso=paso)
            if mfa_ok:
                con.execute(
                    "UPDATE usuarios SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s",
                    (usuario["id"],),
                )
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
    if rechazo is not None:
        raise rechazo
    if bloqueado_hasta is not None:
        espera = max(1, int((bloqueado_hasta - datetime.now(timezone.utc)).total_seconds()))
        raise HTTPException(
            status_code=429,
            detail="Demasiados intentos fallidos. La cuenta está bloqueada temporalmente.",
            headers={"Retry-After": str(espera)},
        )
    if fallo:
        raise HTTPException(status_code=401, detail=generico)
    return respuesta


@aplicacion.delete("/api/v1/sesiones/actual")
def cerrar_sesion(sesion: dict = Depends(sesion_actual)) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        con.execute("UPDATE sesiones SET revocada_en = now() WHERE id = %s", (sesion["sesion_id"],))
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "sesion_cerrada", {"sesion_id": str(sesion["sesion_id"])})
    return {"ok": True}


@aplicacion.post("/api/v1/recuperacion")
def recuperar_password(entrada: RecuperacionEntrada) -> dict:
    """Canjea un token emitido en consola por una contraseña nueva (un solo uso)."""
    rfc = entrada.empresa.strip().upper()
    email = entrada.email.strip().lower()
    with conexion() as con:
        fila = con.execute("SELECT tenant_por_rfc(%s) AS id", (rfc,)).fetchone()
    tenant_id = fila["id"] if fila else None
    if not tenant_id:
        raise HTTPException(status_code=400, detail="Token de recuperación inválido o expirado.")
    try:
        nuevo_hash = hash_password(entrada.password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    with conexion(tenant_id) as con:
        recuperacion = con.execute(
            """
            SELECT r.id, r.usuario_id
            FROM recuperaciones_password r
            JOIN usuarios u ON u.id = r.usuario_id
            WHERE r.token_hash = %s AND u.email = %s
              AND r.usada_en IS NULL AND r.expira_en > now()
            FOR UPDATE OF r
            """,
            (huella_token(entrada.token.strip()), email),
        ).fetchone()
        if not recuperacion:
            raise HTTPException(status_code=400, detail="Token de recuperación inválido o expirado.")
        con.execute(
            """
            UPDATE usuarios
               SET password_hash = %s, intentos_fallidos = 0, bloqueado_hasta = NULL
             WHERE id = %s
            """,
            (nuevo_hash, recuperacion["usuario_id"]),
        )
        con.execute("UPDATE recuperaciones_password SET usada_en = now() WHERE id = %s", (recuperacion["id"],))
        con.execute(
            "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
            (recuperacion["usuario_id"],),
        )
        _bitacora(con, tenant_id, recuperacion["usuario_id"], "password_recuperada")
    return {"ok": True}


@aplicacion.post("/api/v1/yo/password")
def cambiar_password(entrada: CambioPasswordEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    try:
        nuevo_hash = hash_password(entrada.nueva)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    with conexion(sesion["tenant_id"]) as con:
        usuario = con.execute(
            "SELECT password_hash FROM usuarios WHERE id = %s FOR UPDATE", (sesion["usuario_id"],)
        ).fetchone()
        if not usuario or not verificar_password(entrada.actual, usuario["password_hash"]):
            raise HTTPException(status_code=400, detail="La contraseña actual no es correcta.")
        con.execute("UPDATE usuarios SET password_hash = %s WHERE id = %s", (nuevo_hash, sesion["usuario_id"]))
        con.execute(
            "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND id <> %s AND revocada_en IS NULL",
            (sesion["usuario_id"], sesion["sesion_id"]),
        )
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "password_cambiada")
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
    if sesion.get("cuenta_id"):
        raise HTTPException(status_code=409, detail="El MFA de esta cuenta se configura en la cuenta base (/api/v1/cuenta/mfa/iniciar).")
    if sesion["mfa_activo"]:
        raise HTTPException(status_code=409, detail="MFA ya está activo para este usuario.")
    secreto = nuevo_secreto_mfa()
    with conexion(sesion["tenant_id"]) as con:
        _guardar_secreto_mfa(con, sesion["usuario_id"], secreto)
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "mfa_iniciado")
    enlace = uri_otpauth(secreto, sesion["email"])
    return {"secreto": secreto, "otpauth": enlace, "qr_svg": qr_svg(enlace)}


@aplicacion.post("/api/v1/yo/mfa/activar")
def activar_mfa(entrada: CodigoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion.get("cuenta_id"):
        raise HTTPException(status_code=409, detail="El MFA de esta cuenta se configura en la cuenta base (/api/v1/cuenta/mfa/activar).")
    with conexion(sesion["tenant_id"]) as con:
        usuario = con.execute(
            "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
            (sesion["usuario_id"],),
        ).fetchone()
        if not usuario or not usuario["mfa_secreto"]:
            raise HTTPException(status_code=400, detail="Primero inicia el alta de MFA.")
        secreto = _secreto_mfa(usuario["mfa_secreto"])
        if not secreto:
            raise HTTPException(status_code=400, detail="El secreto MFA no se pudo leer; reinicia el alta.")
        paso = verificar_totp(secreto, entrada.codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
        if paso is None:
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        _guardar_secreto_mfa(con, sesion["usuario_id"], secreto, activar=True, ultimo_paso=paso)
        _bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "mfa_activado")
    return {"ok": True, "mfa_activo": True}


# --- passkeys (WebAuthn) ---------------------------------------------------
@aplicacion.get("/api/v1/yo/passkeys")
def listar_passkeys(sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion.get("cuenta_id"):
        with identidad.conexion() as icon:
            return {"passkeys": identidad.listar_passkeys(icon, str(sesion["cuenta_id"]), servicio_actual())}
    with conexion(sesion["tenant_id"]) as con:
        filas = con.execute(
            "SELECT id, nombre, creado_en, ultimo_uso_en FROM passkeys WHERE usuario_id = %s ORDER BY creado_en",
            (sesion["usuario_id"],),
        ).fetchall()
    return {
        "passkeys": [
            {
                "id": str(f["id"]),
                "nombre": f["nombre"],
                "creado_en": f["creado_en"].isoformat(),
                "ultimo_uso_en": f["ultimo_uso_en"].isoformat() if f["ultimo_uso_en"] else None,
            }
            for f in filas
        ]
    }


@aplicacion.post("/api/v1/yo/passkeys/registro")
def iniciar_registro_passkey(sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion.get("cuenta_id"):
        try:
            with identidad.conexion() as icon:
                return identidad.iniciar_registro_passkey(icon, str(sesion["cuenta_id"]), servicio_actual())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
    with conexion(sesion["tenant_id"]) as con:
        existentes = con.execute(
            "SELECT credential_id FROM passkeys WHERE usuario_id = %s", (sesion["usuario_id"],)
        ).fetchall()
        desafio = nuevo_desafio_webauthn()
        con.execute(
            """
            INSERT INTO desafios_webauthn (tenant_id, usuario_id, proposito, challenge, expira_en)
            VALUES (%s, %s, 'registro', %s, now() + interval '5 minutes')
            """,
            (str(sesion["tenant_id"]), sesion["usuario_id"], desafio),
        )
    opciones = W.opciones_registro(
        str(sesion["usuario_id"]), sesion["email"], sesion["nombre"], desafio, existentes
    )
    return {"desafio": desafio, "publicKey": opciones}


@aplicacion.post("/api/v1/yo/passkeys/registro/confirmar", status_code=201)
def confirmar_registro_passkey(entrada: PasskeyRegistroEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion.get("cuenta_id"):
        try:
            with identidad.conexion() as icon:
                return identidad.confirmar_registro_passkey(
                    icon, str(sesion["cuenta_id"]), servicio_actual(), entrada.credential, entrada.nombre
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Esta passkey ya está registrada.") from error
    with conexion(sesion["tenant_id"]) as con:
        try:
            desafio_cliente = W.desafio_de_credential(entrada.credential)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="Respuesta de passkey inválida.") from error
        if not desafio_cliente:
            raise HTTPException(status_code=400, detail="La passkey no trae desafío.")
        fila = con.execute(
            """
            SELECT id FROM desafios_webauthn
            WHERE usuario_id = %s AND proposito = 'registro' AND challenge = %s
              AND usado_en IS NULL AND expira_en > now()
            ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
            """,
            (sesion["usuario_id"], desafio_cliente),
        ).fetchone()
        if not fila:
            raise HTTPException(status_code=400, detail="El desafío de registro expiró o ya se usó.")
        try:
            datos = W.verificar_registro(entrada.credential, desafio_cliente, entrada.nombre)
        except W.WebAuthnError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        existe = con.execute(
            "SELECT id FROM passkeys WHERE credential_id = %s", (datos["credential_id"],)
        ).fetchone()
        if existe:
            raise HTTPException(status_code=409, detail="Esta passkey ya está registrada.")
        creada = con.execute(
            """
            INSERT INTO passkeys (tenant_id, usuario_id, nombre, credential_id, public_key, sign_count)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, nombre, creado_en
            """,
            (
                str(sesion["tenant_id"]),
                sesion["usuario_id"],
                datos["nombre"],
                datos["credential_id"],
                datos["public_key"],
                datos["sign_count"],
            ),
        ).fetchone()
        con.execute("UPDATE desafios_webauthn SET usado_en = now() WHERE id = %s", (fila["id"],))
        _bitacora(
            con, sesion["tenant_id"], sesion["usuario_id"], "passkey_registrada",
            {"passkey_id": str(creada["id"]), "nombre": creada["nombre"]},
        )
    return {
        "id": str(creada["id"]),
        "nombre": creada["nombre"],
        "creado_en": creada["creado_en"].isoformat(),
    }


@aplicacion.delete("/api/v1/yo/passkeys/{passkey_id}")
def borrar_passkey(passkey_id: UUID, sesion: dict = Depends(sesion_actual)) -> dict:
    if sesion.get("cuenta_id"):
        try:
            with identidad.conexion() as icon:
                identidad.borrar_credencial(icon, str(sesion["cuenta_id"]), str(passkey_id))
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}
    with conexion(sesion["tenant_id"]) as con:
        fila = con.execute(
            "DELETE FROM passkeys WHERE id = %s AND usuario_id = %s RETURNING id, nombre",
            (passkey_id, sesion["usuario_id"]),
        ).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Passkey no encontrada.")
        _bitacora(
            con, sesion["tenant_id"], sesion["usuario_id"], "passkey_borrada",
            {"passkey_id": str(passkey_id), "nombre": fila["nombre"]},
        )
    return {"ok": True}


# --- autorizaciones temporales --------------------------------------------
@aplicacion.post("/api/v1/autorizaciones", status_code=201)
def crear_autorizacion(entrada: AutorizacionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
    accion = accion_sensible(entrada.accion)
    if not accion:
        raise HTTPException(status_code=400, detail="Acción sensible no reconocida.")
    if accion.codigo == "fiel:reemplazar" and sesion["rol"] not in ("administrador", "fiscalista"):
        raise HTTPException(
            status_code=403,
            detail="Solo administrador o fiscalista pueden solicitar el alta o cambio de e.firma.",
        )
    if not sesion["mfa_activo"]:
        raise HTTPException(status_code=400, detail="Active MFA antes de autorizar operaciones sensibles.")
    huella = (entrada.huella or "").strip().lower() or None
    if huella and not es_huella_valida(huella):
        raise HTTPException(status_code=400, detail="La huella debe ser un SHA-256 en hexadecimal de 64 caracteres.")
    if accion.codigo == "fiel:reemplazar":
        if not huella:
            raise HTTPException(
                status_code=400,
                detail="La solicitud de e.firma debe incluir la huella SHA-256 de los archivos .cer y .key.",
            )
        if (entrada.recurso or "").strip() != "boveda:fiel":
            raise HTTPException(
                status_code=400,
                detail="El recurso de la solicitud de e.firma debe ser boveda:fiel.",
            )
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


@aplicacion.get("/api/v1/autorizaciones")
def listar_autorizaciones(
    estado: str | None = Query(default=None, max_length=30),
    accion: str | None = Query(default=None, max_length=60),
    sesion: dict = Depends(sesion_actual),
) -> dict:
    """Lista autorizaciones de la empresa para la bandeja de aprobaciones."""
    if sesion["rol"] not in ("administrador", "fiscalista"):
        raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven las autorizaciones.")
    condiciones = []
    parametros: list = []
    if estado:
        condiciones.append("a.estado = %s")
        parametros.append(estado)
    if accion:
        if not accion_sensible(accion):
            raise HTTPException(status_code=400, detail="Acción sensible no reconocida.")
        condiciones.append("a.accion = %s")
        parametros.append(accion)
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    with conexion(sesion["tenant_id"]) as con:
        filas = con.execute(
            f"""
            SELECT a.*, u.email AS solicitante_email, u.nombre AS solicitante_nombre,
                   ap.email AS aprobador_email, ap.nombre AS aprobador_nombre
              FROM autorizaciones a
              LEFT JOIN usuarios u ON u.id = a.usuario_id
              LEFT JOIN usuarios ap ON ap.id = a.aprobada_por
              {where}
             ORDER BY a.creada_en DESC
             LIMIT 100
            """,
            tuple(parametros),
        ).fetchall()
    salida = []
    for a in filas:
        propia = str(a["usuario_id"]) == str(sesion["usuario_id"])
        salida.append({
            "id": str(a["id"]),
            "accion": a["accion"],
            "recurso": a["recurso"],
            "huella": a.get("huella"),
            "proposito": a.get("proposito"),
            "estado": a["estado"],
            "requiere_aprobador": bool(a.get("requiere_aprobador")),
            "solicitante": {
                "id": str(a["usuario_id"]) if a.get("usuario_id") else None,
                "email": a.get("solicitante_email"),
                "nombre": a.get("solicitante_nombre"),
            },
            "aprobador": (
                {
                    "id": str(a["aprobada_por"]) if a.get("aprobada_por") else None,
                    "email": a.get("aprobador_email"),
                    "nombre": a.get("aprobador_nombre"),
                }
                if a.get("aprobada_por") else None
            ),
            "creada_en": a["creada_en"].isoformat() if a.get("creada_en") else None,
            "expira_en": a["expira_en"].isoformat() if a.get("expira_en") else None,
            "aprobada_en": a["aprobada_en"].isoformat() if a.get("aprobada_en") else None,
            "usada_en": a["usada_en"].isoformat() if a.get("usada_en") else None,
            "es_propia": propia,
            "puede_aprobar": (
                bool(a.get("requiere_aprobador"))
                and a["estado"] == "espera_aprobacion"
                and sesion["rol"] == "administrador"
                and not propia
            ),
        })
    return {"autorizaciones": salida}


def _autorizacion_propia(con, sesion: dict, autorizacion_id: UUID) -> dict:
    fila = con.execute("SELECT * FROM autorizaciones WHERE id = %s FOR UPDATE", (autorizacion_id,)).fetchone()
    if not fila or str(fila["usuario_id"]) != str(sesion["usuario_id"]):
        raise HTTPException(status_code=404, detail="Autorización no encontrada.")
    return fila


def _verificar_stepup(con, sesion: dict, proposito: str, entrada: StepUpEntrada, autorizacion_id: UUID | None) -> str:
    """Valida TOTP o passkey para un step-up. Devuelve el método usado."""
    if entrada.passkey is not None and sesion.get("cuenta_id"):
        if autorizacion_id is None:
            raise HTTPException(status_code=400, detail="Falta la autorización para verificar la passkey.")
        try:
            with identidad.conexion() as icon:
                identidad.verificar_passkey_aprobacion(
                    icon, str(sesion["cuenta_id"]), servicio_actual(), str(autorizacion_id), entrada.passkey
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=400, detail=error.mensaje) from error
        return "passkey"
    if entrada.passkey is not None:
        passkey = entrada.passkey
        credencial_id = passkey.get("id") or passkey.get("rawId")
        if not isinstance(credencial_id, str) or not credencial_id:
            raise HTTPException(status_code=400, detail="Respuesta de passkey incompleta.")
        guardada = con.execute(
            "SELECT id, public_key, sign_count FROM passkeys WHERE usuario_id = %s AND credential_id = %s FOR UPDATE",
            (sesion["usuario_id"], credencial_id),
        ).fetchone()
        if not guardada:
            raise HTTPException(status_code=400, detail="La passkey no está registrada para este usuario.")
        desafio_cliente = W.desafio_de_credential(passkey)
        if not desafio_cliente:
            raise HTTPException(status_code=400, detail="La passkey no trae un desafío válido.")
        fila = con.execute(
            """
            SELECT id, challenge FROM desafios_webauthn
            WHERE usuario_id = %s AND proposito = %s AND challenge = %s
              AND usado_en IS NULL AND expira_en > now()
              AND (autorizacion_id = %s OR (autorizacion_id IS NULL AND %s::uuid IS NULL))
            ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
            """,
            (sesion["usuario_id"], proposito, desafio_cliente, autorizacion_id, autorizacion_id),
        ).fetchone()
        if not fila:
            raise HTTPException(status_code=400, detail="El desafío de passkey no corresponde, expiró o ya se usó.")
        try:
            nuevo_contador = W.verificar_afirmacion(
                passkey, fila["challenge"], guardada["public_key"], guardada["sign_count"]
            )
        except W.WebAuthnError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        con.execute(
            "UPDATE passkeys SET sign_count = %s, ultimo_uso_en = now() WHERE id = %s",
            (nuevo_contador, guardada["id"]),
        )
        con.execute("UPDATE desafios_webauthn SET usado_en = now() WHERE id = %s", (fila["id"],))
        return "passkey"

    codigo = (entrada.codigo or "").strip()
    if len(codigo) != 6 or not codigo.isdigit():
        raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
    if sesion.get("cuenta_id"):
        with identidad.conexion() as icon:
            valido = identidad.verificar_totp_cuenta(icon, str(sesion["cuenta_id"]), codigo)
        if not valido:
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        return "totp"
    usuario = con.execute(
        "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
        (sesion["usuario_id"],),
    ).fetchone()
    if not usuario or not usuario["mfa_activo"] or not usuario["mfa_secreto"]:
        raise HTTPException(status_code=400, detail="El usuario no tiene MFA activo.")
    secreto = _secreto_mfa(usuario["mfa_secreto"])
    if not secreto:
        raise HTTPException(status_code=400, detail="El secreto MFA no se pudo leer; reinicia el alta.")
    paso = verificar_totp(secreto, codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
    if paso is None:
        raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
    if es_sobre(usuario["mfa_secreto"]):
        con.execute("UPDATE usuarios SET mfa_ultimo_paso = %s WHERE id = %s", (paso, sesion["usuario_id"]))
    else:
        _guardar_secreto_mfa(con, sesion["usuario_id"], secreto, ultimo_paso=paso)
    return "totp"


def _verificar_totp_usuario(con, usuario_id, codigo: str) -> bool:
    """Valida un código TOTP del usuario y avanza su último paso.

    Se usa en las aprobaciones de agentes desde la PWA. Devuelve False si el
    usuario no tiene MFA activo o el código no es válido.
    """
    codigo = (codigo or "").strip()
    if len(codigo) != 6 or not codigo.isdigit():
        return False
    fila_cuenta = con.execute("SELECT cuenta_id FROM usuarios WHERE id = %s", (usuario_id,)).fetchone()
    if fila_cuenta and fila_cuenta.get("cuenta_id"):
        with identidad.conexion() as icon:
            return identidad.verificar_totp_cuenta(icon, str(fila_cuenta["cuenta_id"]), codigo)
    usuario = con.execute(
        "SELECT mfa_secreto, mfa_activo, mfa_ultimo_paso FROM usuarios WHERE id = %s FOR UPDATE",
        (usuario_id,),
    ).fetchone()
    if not usuario or not usuario["mfa_activo"] or not usuario["mfa_secreto"]:
        return False
    secreto = _secreto_mfa(usuario["mfa_secreto"])
    if not secreto:
        return False
    paso = verificar_totp(secreto, codigo, ultimo_paso=usuario["mfa_ultimo_paso"])
    if paso is None:
        return False
    if es_sobre(usuario["mfa_secreto"]):
        con.execute("UPDATE usuarios SET mfa_ultimo_paso = %s WHERE id = %s", (paso, usuario_id))
    else:
        _guardar_secreto_mfa(con, usuario_id, secreto, ultimo_paso=paso)
    return True


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/passkey/desafio")
def desafio_passkey_autorizacion(autorizacion_id: UUID, sesion: dict = Depends(sesion_actual)) -> dict:
    """Emite un desafío WebAuthn atado a esta autorización y a este usuario."""
    with conexion(sesion["tenant_id"]) as con:
        a = con.execute("SELECT * FROM autorizaciones WHERE id = %s FOR UPDATE", (autorizacion_id,)).fetchone()
        if not a:
            raise HTTPException(status_code=404, detail="Autorización no encontrada.")
        propia = str(a["usuario_id"]) == str(sesion["usuario_id"])
        if propia:
            if a["estado"] != "pendiente":
                raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
            proposito = "confirmacion"
        else:
            if sesion["rol"] != "administrador":
                raise HTTPException(status_code=403, detail="Solo un administrador puede aprobar.")
            if a["estado"] != "espera_aprobacion":
                raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
            proposito = "aprobacion"
        if _vencida(a["expira_en"]):
            raise HTTPException(status_code=400, detail="La solicitud expiró.")
        if sesion.get("cuenta_id"):
            try:
                with identidad.conexion() as icon:
                    datos = identidad.crear_desafio_aprobacion(
                        icon, str(sesion["cuenta_id"]), servicio_actual(), str(autorizacion_id)
                    )
            except identidad.ErrorIdentidad as error:
                raise HTTPException(status_code=error.status, detail=error.mensaje) from error
            return {"desafio": datos["desafio"], "proposito": proposito, "publicKey": datos["publicKey"]}
        passkeys = con.execute(
            "SELECT credential_id FROM passkeys WHERE usuario_id = %s", (sesion["usuario_id"],)
        ).fetchall()
        if not passkeys:
            raise HTTPException(status_code=400, detail="Registra una passkey antes de usarla como step-up.")
        desafio = nuevo_desafio_webauthn()
        con.execute(
            """
            INSERT INTO desafios_webauthn (tenant_id, usuario_id, proposito, autorizacion_id, challenge, expira_en)
            VALUES (%s, %s, %s, %s, %s, now() + interval '5 minutes')
            """,
            (str(sesion["tenant_id"]), sesion["usuario_id"], proposito, autorizacion_id, desafio),
        )
        opciones = W.opciones_autenticacion(desafio, [{"credential_id": p["credential_id"]} for p in passkeys])
    return {"desafio": desafio, "proposito": proposito, "publicKey": opciones}


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/confirmar")
def confirmar_autorizacion(
    autorizacion_id: UUID, entrada: StepUpEntrada, sesion: dict = Depends(sesion_actual)
) -> dict:
    with conexion(sesion["tenant_id"]) as con:
        a = _autorizacion_propia(con, sesion, autorizacion_id)
        if a["estado"] != "pendiente":
            raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
        if _vencida(a["expira_en"]):
            raise HTTPException(status_code=400, detail="La solicitud expiró; vuelve a crearla.")
        metodo = _verificar_stepup(con, sesion, "confirmacion", entrada, autorizacion_id)
        estado = "espera_aprobacion" if a["requiere_aprobador"] else "aprobada"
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
            {"autorizacion_id": str(autorizacion_id), "estado": estado, "metodo": metodo},
        )
    return {"ok": True, "estado": estado, "metodo": metodo}


@aplicacion.post("/api/v1/autorizaciones/{autorizacion_id}/aprobar")
def aprobar_autorizacion(
    autorizacion_id: UUID, entrada: StepUpEntrada, sesion: dict = Depends(sesion_actual)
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
        metodo = _verificar_stepup(con, sesion, "aprobacion", entrada, autorizacion_id)
        con.execute(
            "UPDATE autorizaciones SET estado = 'aprobada', aprobada_por = %s, aprobada_en = now() WHERE id = %s",
            (sesion["usuario_id"], autorizacion_id),
        )
        _bitacora(
            con,
            sesion["tenant_id"],
            sesion["usuario_id"],
            "autorizacion_aprobada",
            {"autorizacion_id": str(autorizacion_id), "solicitante": str(a["usuario_id"]), "metodo": metodo},
        )
    return {"ok": True, "estado": "aprobada", "metodo": metodo}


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


def _consumir_token(
    con, sesion: dict, token: str | None, accion: str, recurso: str, huella: str | None = None
) -> UUID:
    """Marca la autorización como usada de forma atómica y devuelve su id.

    Si se indica ``huella``, la autorización debe haberse emitido exactamente
    para esa huella de contenido (por ejemplo los archivos .cer y .key de la
    e.firma); así un token no sirve para otro archivo.
    """
    if not token:
        raise HTTPException(status_code=403, detail="Esta operación requiere una autorización temporal.")
    fila = con.execute(
        """
        UPDATE autorizaciones
           SET estado = 'usada', usada_en = now()
         WHERE token_hash = %s AND estado = 'emitida' AND expira_en > now()
           AND accion = %s AND recurso = %s
           AND usuario_id = %s AND sesion_id = %s AND tenant_id = tenant_actual()
           AND (%s::text IS NULL OR huella = %s)
         RETURNING id
        """,
        (
            huella_token(token),
            accion,
            recurso,
            sesion["usuario_id"],
            sesion["sesion_id"],
            huella,
            huella,
        ),
    ).fetchone()
    if not fila:
        raise HTTPException(
            status_code=403,
            detail="La autorización no es válida, expiró, ya se usó o no corresponde a esta operación o archivo.",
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
            SELECT b.id, b.evento, b.detalle, b.creado_en, b.usuario_id, b.hash, u.email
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
                "hash": fila["hash"],
                "creado_en": fila["creado_en"].isoformat(),
            }
            for fila in filas
        ]
    }


@aplicacion.get("/api/v1/bitacora/verificar")
def verificar_bitacora(sesion: dict = Depends(sesion_actual)) -> dict:
    """Verifica la cadena de hashes y la firma híbrida de cada evento."""
    if sesion["rol"] not in ("administrador", "auditor"):
        raise HTTPException(status_code=403, detail="Solo administradores y auditores pueden verificar la bitácora.")
    with conexion(sesion["tenant_id"]) as con:
        filas = con.execute(
            "SELECT id, usuario_id, evento, detalle, hash_previo, hash, firma FROM bitacora WHERE hash IS NOT NULL ORDER BY id"
        ).fetchall()
    privada_ed, privada_ml = generar_llave_firma()
    publica_ed, publica_ml = privada_ed.public_key(), privada_ml.public_key()
    previo = "0" * 64
    errores: list[str] = []
    verificadas = 0
    for fila in filas:
        if fila["hash_previo"] != previo:
            errores.append(f"id {fila['id']}: el hash previo no encadena")
        esperado = _hash_bitacora(fila["hash_previo"], sesion["tenant_id"], fila["usuario_id"], fila["evento"], fila["detalle"])
        if esperado != fila["hash"]:
            errores.append(f"id {fila['id']}: el hash no coincide con el contenido")
        try:
            firma = json.loads(fila["firma"] or "")
        except (TypeError, ValueError):
            firma = None
        if not isinstance(firma, dict) or not verificar_firma_hibrida(fila["hash"].encode("utf-8"), firma, publica_ed, publica_ml):
            errores.append(f"id {fila['id']}: firma híbrida inválida")
        previo = fila["hash"]
        verificadas += 1
    return {
        "valida": not errores,
        "verificadas": verificadas,
        "ultima_hash": previo if verificadas else None,
        "errores": errores[:20],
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


# --- Montaje por servicio ---------------------------------------------------
# La misma imagen atiende dos productos independientes. AUDITORIA_SERVICIO
# decide qué routers se publican: cada servicio solo expone su especialidad,
# aunque ambos comparten identidad, bóveda (e.firma), SAT y el puente.
from api_negocio import crear_router as _crear_router_negocio  # noqa: E402
from api_boveda import crear_router as _crear_router_boveda  # noqa: E402
from api_sat import crear_router as _crear_router_sat  # noqa: E402
from api_puente import crear_router as _crear_router_puente  # noqa: E402
from api_puente import crear_router_datos as _crear_router_datos_puente  # noqa: E402

_servicio = servicio_actual()
_es_auditoria = _servicio == "auditoria"

_router_negocio, _router_excepciones = _crear_router_negocio(conexion, _bitacora, sesion_actual)
aplicacion.include_router(_router_negocio)
if _es_auditoria:
    aplicacion.include_router(_router_excepciones)
aplicacion.include_router(_crear_router_boveda(conexion, _bitacora, sesion_actual, _consumir_token))
aplicacion.include_router(_crear_router_sat(conexion, _bitacora, sesion_actual))
aplicacion.include_router(_crear_router_puente(conexion, _bitacora, sesion_actual))
aplicacion.include_router(_crear_router_datos_puente(conexion))

if _es_auditoria:
    from api_canales import crear_router as _crear_router_canales  # noqa: E402
    from api_iva import crear_router as _crear_router_iva  # noqa: E402
    from api_iva import crear_router_puente as _crear_router_iva_puente  # noqa: E402
    from api_banco import crear_router as _crear_router_banco  # noqa: E402
    from api_banco import crear_router_puente as _crear_router_banco_puente  # noqa: E402
    from api_verdad import crear_router as _crear_router_verdad  # noqa: E402
    from api_flujo import crear_router as _crear_router_flujo  # noqa: E402
    from api_paneles import crear_router as _crear_router_paneles  # noqa: E402
    from api_webhooks import crear_router as _crear_router_webhooks  # noqa: E402
    from api_puente_servicios import crear_router_puente_auditoria as _crear_router_puente_auditoria  # noqa: E402

    aplicacion.include_router(_crear_router_canales(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_iva(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_iva_puente(conexion))
    aplicacion.include_router(_crear_router_banco(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_banco_puente(conexion))
    aplicacion.include_router(_crear_router_verdad(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_flujo(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_paneles(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_webhooks(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_puente_auditoria(conexion))
else:
    from api_contabilidad import crear_router as _crear_router_contabilidad  # noqa: E402
    from api_puente_servicios import crear_router_puente_contabilidad as _crear_router_puente_contabilidad  # noqa: E402

    aplicacion.include_router(_crear_router_contabilidad(conexion, _bitacora, sesion_actual))
    aplicacion.include_router(_crear_router_puente_contabilidad(conexion))

# --- Cuenta base, soporte técnico, agentes CLI y PWA de aprobaciones -------
from api_cuenta import crear_router as _crear_router_cuenta  # noqa: E402
from api_soporte import crear_router as _crear_router_soporte  # noqa: E402
from api_agente import crear_router_agente as _crear_router_agente  # noqa: E402

aplicacion.include_router(_crear_router_cuenta())
aplicacion.include_router(_crear_router_soporte())
aplicacion.include_router(_crear_router_agente(conexion, _bitacora, sesion_actual, _verificar_totp_usuario))

# Mi cuenta, panel de soporte y PWA servidos por la misma API.
_WEB = pathlib.Path(__file__).resolve().parent / "web"
mimetypes.add_type("application/manifest+json", ".webmanifest")
from fastapi.staticfiles import StaticFiles as _StaticFiles  # noqa: E402

if (_WEB / "cuenta").is_dir():
    aplicacion.mount("/cuenta", _StaticFiles(directory=str(_WEB / "cuenta"), html=True), name="cuenta")
if (_WEB / "soporte").is_dir():
    aplicacion.mount("/soporte", _StaticFiles(directory=str(_WEB / "soporte"), html=True), name="soporte")
if (_WEB / "aprobaciones").is_dir():
    aplicacion.mount(
        "/aprobaciones", _StaticFiles(directory=str(_WEB / "aprobaciones"), html=True), name="aprobaciones"
    )
if (_WEB / "recordar").is_dir():
    aplicacion.mount("/recordar", _StaticFiles(directory=str(_WEB / "recordar"), html=True), name="recordar")


_CSP_APROBACIONES = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "object-src 'none'"
)


@aplicacion.middleware("http")
async def _cabeceras_aprobaciones(request, call_next):
    respuesta = await call_next(request)
    ruta = request.url.path
    if (
        ruta in ("/aprobaciones", "/cuenta")
        or ruta.startswith("/aprobaciones/")
        or ruta.startswith("/cuenta/")
    ):
        respuesta.headers.setdefault("Content-Security-Policy", _CSP_APROBACIONES)
        respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
        respuesta.headers.setdefault("X-Frame-Options", "DENY")
        respuesta.headers.setdefault("Referrer-Policy", "no-referrer")
    return respuesta
