"""API de la cuenta base (identidad sin empresa) y dispositivo de confianza.

Rutas públicas bajo ``/api/v1/cuenta``:

- registro y login de la persona (correo, contraseña, TOTP o passkey);
- configuración de autenticación (MFA, passkeys);
- vinculación del teléfono como dispositivo de confianza: enlaces de un solo
  uso que se abren en la PWA del servicio y registran la biometría del móvil;
- consulta de servicios/empresas habilitados y canje de la sesión base por una
  sesión de empresa para operar en el escritorio o en la PWA.

La identidad vive en la base compartida ``identidad`` (ver ``identidad.py``);
los datos de empresa siguen en la base de cada servicio con RLS.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

try:
    from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel, Field
except ImportError as error:  # pragma: no cover
    raise SystemExit("Faltan dependencias de la API: pip install fastapi uvicorn") from error

import avisos_pwa
import identidad
from bitacora import registrar_evento as bitacora
from seguridad import huella_token, nuevo_token
from servicio import NOMBRES, servicio_actual

DSN_POR_OMISION = "postgresql://auditoria:auditoria@localhost:5433/auditoria"

# Cookie HttpOnly de la PWA de aprobaciones: el token de la cuenta no se
# guarda en localStorage. Solo se manda a las rutas /api/v1/cuenta.
COOKIE_SESION = "aprobaciones_sesion"
RUTA_COOKIE = "/api/v1/cuenta"


def _es_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _poner_cookie_sesion(response: Response, request: Request, sesion: dict) -> None:
    opciones = {
        "key": COOKIE_SESION,
        "value": sesion["token"],
        "httponly": True,
        "secure": _es_https(request),
        "samesite": "strict",
        "path": RUTA_COOKIE,
    }
    if sesion.get("persistente"):
        try:
            restan = int((datetime.fromisoformat(sesion["expira_en"]) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            restan = 0
        opciones["max_age"] = max(60, min(restan, 366 * 24 * 3600))
    response.set_cookie(**opciones)


def _borrar_cookie_sesion(response: Response, request: Request) -> None:
    response.set_cookie(
        key=COOKIE_SESION,
        value="",
        max_age=0,
        httponly=True,
        secure=_es_https(request),
        samesite="strict",
        path=RUTA_COOKIE,
    )


def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DSN_POR_OMISION)


def _horas_sesion() -> int:
    try:
        horas = int(os.environ.get("AUDITORIA_SESION_HORAS", "12"))
    except ValueError:
        horas = 12
    return max(1, min(horas, 168))


@contextmanager
def _conexion_servicio(tenant_id: str | None = None) -> Iterator[dict]:
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield con


def _empresa_local(tenant_id: str) -> dict | None:
    with _conexion_servicio() as con:
        fila = con.execute("SELECT id, nombre, rfc FROM tenant_publico(%s)", (tenant_id,)).fetchone()
    if not fila:
        return None
    return {"id": str(fila["id"]), "nombre": fila["nombre"], "rfc": fila["rfc"]}


def _usuario_local_activo(tenant_id: str, usuario_local_id: str) -> dict | None:
    with _conexion_servicio(tenant_id) as con:
        fila = con.execute(
            "SELECT id, email, nombre, rol, mfa_activo, activo FROM usuarios WHERE id = %s AND activo",
            (usuario_local_id,),
        ).fetchone()
    return dict(fila) if fila else None


class RegistroEntrada(BaseModel):
    email: str = Field(max_length=320)
    nombre: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=256)


class SesionEntrada(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    codigo: str | None = Field(default=None, max_length=16)
    passkey: dict[str, Any] | None = None
    recordar: bool = False


class PasskeyAccesoEntrada(BaseModel):
    email: str | None = Field(default=None, max_length=320)
    credential: dict[str, Any]
    recordar: bool = False


class PasskeyDesafioEntrada(BaseModel):
    email: str | None = Field(default=None, max_length=320)


class CodigoEntrada(BaseModel):
    codigo: str = Field(min_length=6, max_length=6)


class PasswordEntrada(BaseModel):
    actual: str = Field(max_length=256)
    nueva: str = Field(min_length=8, max_length=256)


class PerfilCambio(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=200)


class PasskeyRegistroEntrada(BaseModel):
    nombre: str = Field(default="Passkey", max_length=80)
    credential: dict[str, Any]


class DispositivoEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)
    plataforma: str | None = Field(default=None, max_length=120)


class VinculacionMasEntrada(BaseModel):
    servicios: list[str] | None = None


class VinculacionConfirmarEntrada(BaseModel):
    credential: dict[str, Any]
    nombre: str | None = Field(default=None, max_length=80)


class AccesoEntrada(BaseModel):
    empresa: str = Field(min_length=12, max_length=13, description="RFC de la empresa")


class RecordadoEntrada(BaseModel):
    nombre_equipo: str = Field(default="Este equipo", max_length=120)
    plataforma: str | None = Field(default=None, max_length=120)


class TokenRecordadoEntrada(BaseModel):
    token: str = Field(min_length=1, max_length=256)


class RecordadoAccesoEntrada(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    metodo: str = Field(min_length=2, max_length=10)
    base_url: str | None = Field(default=None, max_length=500)


class RecordadoRegistroEntrada(BaseModel):
    recordado_id: str = Field(min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=500)


class SolicitudMovilEntrada(BaseModel):
    email: str = Field(max_length=320)
    nombre_equipo: str = Field(default="Este equipo", max_length=120)
    plataforma: str | None = Field(default=None, max_length=120)
    base_url: str | None = Field(default=None, max_length=500)


class AutorizarMovilEntrada(BaseModel):
    nombre_equipo: str = Field(default="Este equipo", max_length=120)
    plataforma: str | None = Field(default=None, max_length=120)
    base_url: str | None = Field(default=None, max_length=500)


class SolicitudResultadoEntrada(BaseModel):
    secreto: str = Field(min_length=1, max_length=256)


class SolicitudPasskeyEntrada(BaseModel):
    credential: dict[str, Any]


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sesión de cuenta requerida.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Sesión de cuenta requerida.")
    return token


def _token_de_sesion(request: Request, authorization: str | None) -> str:
    """Bearer para escritorio/API; cookie HttpOnly para la PWA de aprobaciones."""
    if authorization:
        return _bearer(authorization)
    token = request.cookies.get(COOKIE_SESION)
    if token:
        return token
    raise HTTPException(status_code=401, detail="Sesión de cuenta requerida.")


def crear_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/cuenta", tags=["cuenta"])

    def servicio() -> str:
        return servicio_actual()

    # Con solo contraseña la sesión sirve para dar de alta el segundo factor,
    # no para operar ni canjear accesos. Activar MFA o registrar una passkey
    # promueve la misma sesión a completa.
    _RUTAS_ALTA_SEGUNDO_FACTOR = {
        ("GET", "/api/v1/cuenta/yo"),
        ("GET", "/api/v1/cuenta/yo/passkeys"),
        ("POST", "/api/v1/cuenta/mfa/iniciar"),
        ("POST", "/api/v1/cuenta/mfa/activar"),
        ("POST", "/api/v1/cuenta/yo/passkeys/registro"),
        ("POST", "/api/v1/cuenta/yo/passkeys/registro/confirmar"),
        ("POST", "/api/v1/cuenta/escritorio/autorizar-movil"),
        ("DELETE", "/api/v1/cuenta/sesiones/actual"),
    }

    def sesion_cuenta(request: Request, authorization: str | None = Header(default=None)) -> dict:
        token = _token_de_sesion(request, authorization)
        with identidad.conexion() as con:
            fila = identidad.cuenta_por_token(con, token)
            if fila and not fila.get("sesion_segundo_factor"):
                ya_tiene_factor = identidad.tiene_segundo_factor(con, str(fila["id"]))
            else:
                ya_tiene_factor = False
        if not fila:
            raise HTTPException(status_code=401, detail="La sesión de cuenta no existe, expiró o fue revocada.")
        if not fila.get("sesion_segundo_factor"):
            ruta = (request.method.upper(), request.url.path)
            if ya_tiene_factor and ruta != ("DELETE", "/api/v1/cuenta/sesiones/actual"):
                raise HTTPException(
                    status_code=403,
                    detail="Esta cuenta ya tiene un segundo factor. Inicia sesión con tu passkey o código TOTP.",
                )
            if ruta not in _RUTAS_ALTA_SEGUNDO_FACTOR:
                raise HTTPException(
                    status_code=403,
                    detail="Activa MFA o registra una passkey antes de continuar. Esta sesión solo sirve para configurar tu segundo factor.",
                )
        return {**fila, "token": token}

    def _respuesta_sesion(cuenta: dict, sesion: dict, *, segundo_factor: bool) -> dict:
        return {
            "token": sesion["token"],
            "expira_en": sesion["expira_en"],
            "persistente": bool(sesion.get("persistente")),
            "cuenta": identidad.cuenta_publica(cuenta),
            "requiere_configurar_segundo_factor": not segundo_factor,
        }

    def _resumen(cuenta_id: str) -> dict:
        srv = servicio()
        with identidad.conexion() as con:
            resumen = identidad.resumen_cuenta(con, cuenta_id)
            passkeys = identidad.listar_passkeys(con, cuenta_id, srv)
        for m in resumen["membresias"]:
            if m["servicio"] == srv:
                empresa = _empresa_local(m["tenant_id"])
                m["empresa"] = empresa
            else:
                m["empresa"] = None
        for s in resumen["servicios"]:
            url = identidad.url_servicio(s["servicio"])
            s["url"] = url
            s["pwa_url"] = url + "/aprobaciones/"
            s["panel_url"] = url + "/soporte/"
        resumen["passkeys"] = passkeys
        resumen["accesos"] = [
            m for m in resumen["membresias"]
            if m["servicio"] == srv and m["servicio_estado"] == "operativo" and m["empresa"]
            and _usuario_local_activo(m["tenant_id"], m["usuario_local_id"])
        ]
        resumen["servicio"] = srv
        resumen["nombre_servicio"] = NOMBRES.get(srv, srv)
        return resumen

    # --- registro y sesiones -------------------------------------------------
    @router.post("/registro", status_code=201)
    def registrar(entrada: RegistroEntrada, request: Request, response: Response) -> dict:
        rfc_servicio = servicio()
        try:
            with identidad.conexion() as con:
                cuenta = identidad.crear_cuenta(con, entrada.email, entrada.nombre, entrada.password)
                sesion = identidad.crear_sesion_cuenta(con, str(cuenta["id"]), segundo_factor=False)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo.") from error
        _poner_cookie_sesion(response, request, sesion)
        return {
            "token": sesion["token"],
            "expira_en": sesion["expira_en"],
            "cuenta": identidad.cuenta_publica(cuenta),
            "servicio": rfc_servicio,
            "requiere_configurar_segundo_factor": True,
        }

    @router.post("/sesiones", status_code=201)
    def iniciar_sesion(entrada: SesionEntrada, request: Request, response: Response) -> dict:
        srv = servicio()
        try:
            with identidad.conexion() as con:
                cuenta = identidad.autenticar_cuenta(
                    con, entrada.email, entrada.password, codigo=entrada.codigo, passkey=entrada.passkey, servicio=srv
                )
                completa = cuenta.get("metodo") in ("totp", "passkey")
                sesion = identidad.crear_sesion_cuenta(
                    con,
                    str(cuenta["id"]),
                    segundo_factor=completa,
                    persistente=bool(entrada.recordar),
                    dispositivo_id=cuenta.get("dispositivo_id"),
                    credencial_id=cuenta.get("credencial_id"),
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        _poner_cookie_sesion(response, request, sesion)
        return _respuesta_sesion(cuenta, sesion, segundo_factor=completa)

    @router.post("/sesiones/passkey/desafio")
    def desafio_acceso_passkey(entrada: PasskeyDesafioEntrada | None = None) -> dict:
        """Desafío de acceso: con correo pide esa cuenta; sin correo acepta la passkey que elija el dispositivo."""
        try:
            with identidad.conexion() as con:
                return identidad.desafio_acceso_passkey(con, entrada.email if entrada else None, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/sesiones/passkey", status_code=201)
    def acceso_passkey(entrada: PasskeyAccesoEntrada, request: Request, response: Response) -> dict:
        srv = servicio()
        try:
            with identidad.conexion() as con:
                cuenta = identidad.acceso_con_passkey(con, entrada.email, srv, entrada.credential)
                sesion = identidad.crear_sesion_cuenta(
                    con,
                    str(cuenta["id"]),
                    segundo_factor=True,
                    persistente=bool(entrada.recordar),
                    dispositivo_id=cuenta.get("dispositivo_id"),
                    credencial_id=cuenta.get("credencial_id"),
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        _poner_cookie_sesion(response, request, sesion)
        return _respuesta_sesion(cuenta, sesion, segundo_factor=True)

    @router.delete("/sesiones/actual")
    def cerrar_sesion(request: Request, response: Response, sesion: dict = Depends(sesion_cuenta)) -> dict:
        with identidad.conexion() as con:
            identidad.cerrar_sesion_cuenta(con, sesion["token"])
        _borrar_cookie_sesion(response, request)
        return {"ok": True}

    @router.get("/sesiones")
    def listar_sesiones(sesion: dict = Depends(sesion_cuenta)) -> dict:
        with identidad.conexion() as con:
            return {
                "sesiones": identidad.listar_sesiones_cuenta(
                    con, str(sesion["id"]), sesion_actual_id=str(sesion["sesion_id"])
                )
            }

    @router.delete("/sesiones")
    def cerrar_todas_sesiones(request: Request, response: Response, sesion: dict = Depends(sesion_cuenta)) -> dict:
        """Cierra todas las sesiones activas de la cuenta, incluida la actual."""
        with identidad.conexion() as con:
            cerradas = identidad.cerrar_todas_sesiones_cuenta(con, str(sesion["id"]))
        _borrar_cookie_sesion(response, request)
        return {"ok": True, "cerradas": cerradas}

    # --- perfil, contraseña, MFA y passkeys ---------------------------------
    @router.get("/yo")
    def perfil(sesion: dict = Depends(sesion_cuenta)) -> dict:
        return _resumen(str(sesion["id"]))

    @router.patch("/yo")
    def actualizar_perfil(entrada: PerfilCambio, sesion: dict = Depends(sesion_cuenta)) -> dict:
        if entrada.nombre is None:
            raise HTTPException(status_code=400, detail="No hay cambios que aplicar.")
        try:
            with identidad.conexion() as con:
                identidad.actualizar_cuenta(con, str(sesion["id"]), nombre=entrada.nombre)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}

    @router.post("/yo/password")
    def cambiar_password(entrada: PasswordEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                identidad.cambiar_password_cuenta(
                    con, str(sesion["id"]), entrada.actual, entrada.nueva, conservar_sesion_id=str(sesion["sesion_id"])
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}

    @router.post("/mfa/iniciar")
    def iniciar_mfa(sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.iniciar_mfa(con, str(sesion["id"]))
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/mfa/activar")
    def activar_mfa(entrada: CodigoEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                resultado = identidad.activar_mfa(con, str(sesion["id"]), entrada.codigo)
                identidad.marcar_sesion_segundo_factor(con, str(sesion["sesion_id"]))
                return resultado
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/mfa/desactivar")
    def desactivar_mfa(entrada: CodigoEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.desactivar_mfa(con, str(sesion["id"]), entrada.codigo)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.get("/yo/passkeys")
    def listar_passkeys(sesion: dict = Depends(sesion_cuenta)) -> dict:
        with identidad.conexion() as con:
            return {"passkeys": identidad.listar_passkeys(con, str(sesion["id"]), servicio())}

    @router.post("/yo/passkeys/registro")
    def iniciar_registro_passkey(sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.iniciar_registro_passkey(con, str(sesion["id"]), servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/yo/passkeys/registro/confirmar", status_code=201)
    def confirmar_registro_passkey(entrada: PasskeyRegistroEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                resultado = identidad.confirmar_registro_passkey(
                    con, str(sesion["id"]), servicio(), entrada.credential, entrada.nombre
                )
                identidad.marcar_sesion_segundo_factor(con, str(sesion["sesion_id"]))
                return resultado
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Esta passkey ya está registrada.") from error

    @router.delete("/yo/passkeys/{credencial_id}")
    def borrar_passkey(credencial_id: str, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                identidad.borrar_credencial(con, str(sesion["id"]), credencial_id)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}

    # --- dispositivo de confianza -------------------------------------------
    @router.get("/dispositivos")
    def listar_dispositivos(sesion: dict = Depends(sesion_cuenta)) -> dict:
        with identidad.conexion() as con:
            return {"dispositivos": identidad.listar_dispositivos(con, str(sesion["id"]))}

    @router.post("/dispositivos", status_code=201)
    def vincular_dispositivo(entrada: DispositivoEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                datos = identidad.crear_vinculaciones(
                    con, str(sesion["id"]), nombre=entrada.nombre, plataforma=entrada.plataforma
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {
            **datos,
            "instrucciones": "Abre cada enlace en el mismo teléfono y activa la biometría o passkey; así queda como dispositivo de confianza.",
        }

    @router.post("/dispositivos/{dispositivo_id}/vinculaciones", status_code=201)
    def vincular_servicio_faltante(dispositivo_id: str, entrada: VinculacionMasEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                existente = con.execute(
                    "SELECT nombre, plataforma FROM cuentas_dispositivos WHERE id = %s AND cuenta_id = %s AND revocado_en IS NULL",
                    (dispositivo_id, str(sesion["id"])),
                ).fetchone()
                if not existente:
                    raise identidad.ErrorIdentidad("Dispositivo no encontrado.", 404)
                datos = identidad.crear_vinculaciones(
                    con, str(sesion["id"]), nombre=existente["nombre"], plataforma=existente["plataforma"],
                    dispositivo_id=dispositivo_id, servicios=entrada.servicios,
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return datos

    @router.delete("/dispositivos/{dispositivo_id}")
    def revocar_dispositivo(dispositivo_id: str, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                identidad.revocar_dispositivo(con, str(sesion["id"]), dispositivo_id)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}

    # --- vinculación desde la PWA (público con código de un solo uso) --------
    @router.get("/vinculaciones/{codigo}")
    def info_vinculacion(codigo: str) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.info_vinculacion(con, codigo, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/vinculaciones/{codigo}/passkey/desafio")
    def desafio_vinculacion(codigo: str) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.desafio_vinculacion(con, codigo, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/vinculaciones/{codigo}/confirmar", status_code=201)
    def confirmar_vinculacion(codigo: str, entrada: VinculacionConfirmarEntrada, request: Request, response: Response) -> dict:
        try:
            with identidad.conexion() as con:
                datos = identidad.confirmar_vinculacion(
                    con, codigo, servicio(), entrada.credential, entrada.nombre
                )
                sesion = identidad.crear_sesion_cuenta(
                    con,
                    str(datos["cuenta"]["id"]),
                    dispositivo_id=datos["dispositivo_id"],
                    credencial_id=datos["credencial_id"],
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Esta passkey ya está registrada.") from error
        _poner_cookie_sesion(response, request, sesion)
        return {
            "token": sesion["token"],
            "expira_en": sesion["expira_en"],
            "cuenta": identidad.cuenta_publica(datos["cuenta"]),
            "dispositivo_id": datos["dispositivo_id"],
            "servicio": servicio(),
            "requiere_configurar_segundo_factor": False,
        }

    # --- servicios y empresas habilitadas ------------------------------------
    @router.get("/accesos")
    def listar_accesos(sesion: dict = Depends(sesion_cuenta)) -> dict:
        srv = servicio()
        with identidad.conexion() as con:
            membresias = identidad.listar_membresias(con, str(sesion["id"]), srv, solo_operativas=True)
        accesos = []
        for m in membresias:
            empresa = _empresa_local(m["tenant_id"])
            if not empresa or not _usuario_local_activo(m["tenant_id"], m["usuario_local_id"]):
                continue
            accesos.append(
                {
                    "servicio": srv,
                    "empresa": empresa,
                    "rol": m["rol"],
                    "cuenta_id": str(sesion["id"]),
                    "cuenta_nombre": sesion["nombre"],
                    "cuenta_email": sesion["email"],
                }
            )
        return {"servicio": srv, "nombre_servicio": NOMBRES.get(srv, srv), "accesos": accesos}

    @router.post("/acceso", status_code=201)
    def canjear_acceso(entrada: AccesoEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        """Canjea la sesión base por una sesión de empresa del servicio actual."""
        srv = servicio()
        rfc = (entrada.empresa or "").strip().upper()
        with identidad.conexion() as con:
            membresias = identidad.listar_membresias(con, str(sesion["id"]), srv, solo_operativas=True)
        with _conexion_servicio() as con_srv:
            fila = con_srv.execute("SELECT tenant_por_rfc(%s) AS id", (rfc,)).fetchone()
        tenant_id = str(fila["id"]) if fila and fila["id"] else None
        membresia = next((m for m in membresias if m["tenant_id"] == tenant_id), None)
        if not membresia:
            raise HTTPException(
                status_code=403,
                detail="Tu cuenta no tiene acceso activo a esa empresa en este servicio. Revisa con Soporte técnico.",
            )
        with _conexion_servicio(tenant_id) as con:
            usuario = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo FROM usuarios WHERE id = %s AND activo FOR UPDATE",
                (membresia["usuario_local_id"],),
            ).fetchone()
            if not usuario:
                raise HTTPException(status_code=403, detail="Tu usuario de empresa está inactivo. Contacta a Soporte técnico.")
            empresa = con.execute("SELECT id, nombre, rfc FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
            token = nuevo_token(tenant_id)
            creada = con.execute(
                """
                INSERT INTO sesiones (tenant_id, usuario_id, token_hash, expira_en)
                VALUES (%s, %s, %s, now() + make_interval(hours => %s))
                RETURNING id, expira_en
                """,
                (tenant_id, usuario["id"], huella_token(token), _horas_sesion()),
            ).fetchone()
            bitacora(
                con, tenant_id, usuario["id"], "sesion_iniciada",
                {"sesion_id": str(creada["id"]), "via": "cuenta_base", "cuenta_id": str(sesion["id"])},
            )
        return {
            "token": token,
            "expira_en": creada["expira_en"].isoformat(),
            "usuario": {
                "id": str(usuario["id"]),
                "email": usuario["email"],
                "nombre": usuario["nombre"],
                "rol": usuario["rol"],
                "mfa_activo": usuario["mfa_activo"],
            },
            "empresa": {"id": str(empresa["id"]), "nombre": empresa["nombre"], "rfc": empresa["rfc"]},
            "servicio": srv,
        }

    # --- sesiones recordadas del escritorio (solo passkey) -------------------
    @router.post("/escritorio/recordar", status_code=201)
    def crear_sesion_recordada(entrada: RecordadoEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.crear_recordado(
                    con, str(sesion["id"]), nombre_equipo=entrada.nombre_equipo,
                    plataforma=entrada.plataforma, servicio=servicio(),
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/recordar/estado")
    def estado_sesion_recordada(entrada: TokenRecordadoEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.estado_recordado(con, entrada.token, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/recordar/revocar")
    def revocar_sesion_recordada(entrada: TokenRecordadoEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.revocar_recordado(con, entrada.token, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/recordar/acceso", status_code=201)
    def iniciar_acceso_recordado(entrada: RecordadoAccesoEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.crear_solicitud_recordado(
                    con, entrada.token, entrada.metodo, servicio(), base_url=entrada.base_url
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/solicitud-movil", status_code=201)
    def solicitar_login_movil(entrada: SolicitudMovilEntrada) -> dict:
        """Pide la passkey de un móvil de confianza desde el login, sin contraseña."""
        try:
            with identidad.conexion() as con:
                return identidad.crear_solicitud_movil_publica(
                    con,
                    entrada.email,
                    nombre_equipo=entrada.nombre_equipo,
                    plataforma=entrada.plataforma,
                    servicio=servicio(),
                    base_url=entrada.base_url,
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/autorizar-movil", status_code=201)
    def autorizar_login_movil(entrada: AutorizarMovilEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        """Autoriza el login desde la sesión de alta con la passkey de un dispositivo de confianza."""
        try:
            with identidad.conexion() as con:
                return identidad.crear_solicitud_movil_login(
                    con,
                    str(sesion["id"]),
                    nombre_equipo=entrada.nombre_equipo,
                    plataforma=entrada.plataforma,
                    servicio=servicio(),
                    base_url=entrada.base_url,
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/recordar/registro", status_code=201)
    def iniciar_registro_passkey_equipo(entrada: RecordadoRegistroEntrada, sesion: dict = Depends(sesion_cuenta)) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.crear_ticket_registro(
                    con, str(sesion["id"]), entrada.recordado_id, servicio(), base_url=entrada.base_url
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.get("/escritorio/solicitudes/{codigo}")
    def info_solicitud_acceso_escritorio(codigo: str) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.info_solicitud_escritorio(con, codigo, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/solicitudes/{codigo}/passkey/desafio")
    def desafio_solicitud_acceso_escritorio(codigo: str) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.desafio_solicitud_escritorio(con, codigo, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/escritorio/solicitudes/{codigo}/passkey")
    def confirmar_solicitud_acceso_escritorio(codigo: str, entrada: SolicitudPasskeyEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.confirmar_solicitud_escritorio(con, codigo, servicio(), entrada.credential)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Esta passkey ya está registrada.") from error

    @router.post("/escritorio/solicitudes/{codigo}/resultado")
    def resultado_solicitud_acceso_escritorio(codigo: str, entrada: SolicitudResultadoEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                return identidad.resultado_solicitud_escritorio(con, codigo, entrada.secreto, servicio())
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    # --- avisos en tiempo real para la PWA de aprobaciones ------------------
    @router.post("/eventos/pase")
    def crear_pase_eventos(sesion: dict = Depends(sesion_cuenta)) -> dict:
        """Pase temporal en memoria para abrir el canal SSE sin exponer la sesión."""
        return avisos_pwa.crear_pase(str(sesion["id"]), servicio())

    @router.get("/eventos/pendientes")
    def listar_pendientes_movil(sesion: dict = Depends(sesion_cuenta)) -> dict:
        """Solicitudes de acceso al escritorio abiertas para la cuenta en este servicio."""
        return {"solicitudes": avisos_pwa.pendientes(str(sesion["id"]), servicio())}

    @router.get("/eventos")
    async def flujo_eventos(request: Request, pase: str = "") -> StreamingResponse:
        """Canal SSE: solicitudes de acceso al escritorio en tiempo real para la PWA."""
        datos = avisos_pwa.resolver_pase(pase)
        if not datos:
            raise HTTPException(status_code=401, detail="El pase de eventos no existe o venció.")
        if datos["servicio"] != servicio():
            raise HTTPException(status_code=409, detail="Este pase de eventos es del otro servicio.")
        cuenta_id, srv = datos["cuenta_id"], datos["servicio"]
        suscriptor = avisos_pwa.suscribir(cuenta_id, srv, asyncio.get_running_loop())

        async def generar():
            try:
                inicial = {"solicitudes": avisos_pwa.pendientes(cuenta_id, srv)}
                yield "retry: 5000\n\n"
                yield "event: pendientes\ndata: " + json.dumps(inicial, ensure_ascii=False) + "\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evento = await asyncio.wait_for(suscriptor.cola.get(), timeout=float(avisos_pwa.LATIDO_SEGUNDOS))
                    except asyncio.TimeoutError:
                        yield ": latido\n\n"
                        continue
                    nombre = str(evento.get("evento") or "mensaje")
                    cuerpo = json.dumps(evento.get("datos") or {}, ensure_ascii=False)
                    yield f"event: {nombre}\ndata: {cuerpo}\n\n"
            finally:
                avisos_pwa.cancelar(suscriptor)

        return StreamingResponse(
            generar(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
