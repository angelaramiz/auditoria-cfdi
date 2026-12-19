"""API del panel de Soporte técnico.

El equipo de soporte (ámbito proveedor) da de alta lo que el usuario final ya
solo usa para iniciar sesión: empresa, usuarios, e.firma en la bóveda y claves
de agente para la CLI. Cada técnico tiene su cuenta propia en
``tecnicos_soporte`` (con TOTP opcional/obligatorio si está activo) y una
sesión opaca; las acciones quedan en la bitácora de la empresa con el correo
del técnico en el detalle.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

try:
    from fastapi import APIRouter, Depends, Header, HTTPException
    from pydantic import BaseModel, Field
except ImportError as error:  # pragma: no cover
    raise SystemExit("Faltan dependencias de la API: pip install fastapi uvicorn") from error

import api_cli
import fiel as modulo_fiel
from bitacora import registrar_evento
from boveda import boveda, cifrar_secreto, descifrar_secreto, es_sobre
from seguridad import (
    MAX_INTENTOS_LOGIN,
    MINUTOS_BLOQUEO_LOGIN,
    ROLES,
    hash_password,
    huella_token,
    verificar_password,
    verificar_totp,
)

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
TIPOS_BOVEDA = ("fiel", "ciec", "pac_llaves")
MAXIMO_BYTES_BOVEDA = 512 * 1024
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")


def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DSN_POR_OMISION)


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


@contextmanager
def _conexion(tenant_id: str | UUID | None = None) -> Iterator[dict]:
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield con


def _tecnico_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "mfa_activo": fila["mfa_activo"],
    }


def _secreto_mfa(sobre: str | None) -> str | None:
    if not sobre:
        return None
    if es_sobre(sobre):
        try:
            return descifrar_secreto(sobre)
        except Exception:  # noqa: BLE001
            return None
    return sobre


def _usuario_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "mfa_activo": fila["mfa_activo"],
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat(),
    }


def _agente_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "nombre": fila["nombre"],
        "descripcion": fila["descripcion"],
        "permisos": list(fila["permisos"] or []),
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat(),
        "revocado_en": fila["revocado_en"].isoformat() if fila["revocado_en"] else None,
        "ultimo_uso_en": fila["ultimo_uso_en"].isoformat() if fila["ultimo_uso_en"] else None,
    }


def _secreto_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "tipo": fila["tipo"],
        "nombre": fila["nombre"],
        "huella_sha256": fila["huella_sha256"],
        "tamano": fila["tamano"],
        "metadata": fila["metadata"] or {},
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def _empresa_o_404(rfc: str) -> str:
    limpio = (rfc or "").strip().upper()
    try:
        return api_cli.resolver_empresa(limpio)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.") from error


class SesionEntrada(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    codigo: str | None = Field(default=None, max_length=16)


class EmpresaEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=200)
    rfc: str = Field(min_length=12, max_length=13)


class UsuarioEntrada(BaseModel):
    email: str = Field(max_length=320)
    nombre: str = Field(min_length=1, max_length=200)
    rol: str = Field(max_length=30)
    password: str = Field(min_length=8, max_length=256)


class UsuarioCambio(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=200)
    rol: str | None = Field(default=None, max_length=30)
    activo: bool | None = None


class PasswordEntrada(BaseModel):
    password: str = Field(min_length=8, max_length=256)


class FielEntrada(BaseModel):
    cer_base64: str = Field(min_length=1)
    key_base64: str = Field(min_length=1)
    password: str = Field(min_length=1, max_length=256)


class AgenteEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    descripcion: str | None = Field(default=None, max_length=500)


def crear_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/soporte", tags=["soporte"])

    # --- sesión del técnico -------------------------------------------------
    def tecnico_actual(authorization: str | None = Header(default=None)) -> dict:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Sesión de soporte requerida.")
        token = authorization.split(" ", 1)[1].strip()
        if not token:
            raise HTTPException(status_code=401, detail="Sesión de soporte requerida.")
        with _conexion() as con:
            fila = con.execute(
                """
                UPDATE sesiones_soporte s
                   SET ultima_actividad = now()
                  FROM tecnicos_soporte t
                 WHERE s.token_hash = %s AND s.tecnico_id = t.id
                   AND s.revocada_en IS NULL AND s.expira_en > now() AND t.activo
                RETURNING t.id, t.email, t.nombre, t.mfa_activo, s.id AS sesion_id
                """,
                (huella_token(token),),
            ).fetchone()
        if not fila:
            raise HTTPException(status_code=401, detail="Sesión de soporte inválida o expirada.")
        return {
            "tecnico_id": fila["id"],
            "email": fila["email"],
            "nombre": fila["nombre"],
            "mfa_activo": fila["mfa_activo"],
            "sesion_id": fila["sesion_id"],
        }

    @router.post("/sesiones", status_code=201)
    def iniciar_sesion(entrada: SesionEntrada) -> dict:
        email = (entrada.email or "").strip().lower()
        generico = "Correo, contraseña o código incorrectos."
        max_intentos = _max_intentos()
        minutos = _minutos_bloqueo()
        error: HTTPException | None = None
        resultado: dict | None = None
        with _conexion() as con:
            tecnico = con.execute(
                "SELECT * FROM tecnicos_soporte WHERE email = %s FOR UPDATE", (email,)
            ).fetchone()
            if not tecnico or not tecnico["activo"]:
                raise HTTPException(status_code=401, detail=generico)
            ahora = datetime.now(timezone.utc)
            if tecnico["bloqueado_hasta"] and tecnico["bloqueado_hasta"] > ahora:
                restan = max(1, int((tecnico["bloqueado_hasta"] - ahora).total_seconds() // 60) + 1)
                raise HTTPException(
                    status_code=429,
                    detail=f"Demasiados intentos. Intenta de nuevo en {restan} minuto(s).",
                )
            valido = verificar_password(entrada.password or "", tecnico["password_hash"])
            if valido and tecnico["mfa_activo"]:
                secreto = _secreto_mfa(tecnico["mfa_secreto"])
                codigo = (entrada.codigo or "").strip()
                if not secreto or not codigo:
                    valido = False
                else:
                    paso = verificar_totp(secreto, codigo, ultimo_paso=tecnico["mfa_ultimo_paso"])
                    if paso is None:
                        valido = False
                    else:
                        con.execute(
                            "UPDATE tecnicos_soporte SET mfa_ultimo_paso = %s WHERE id = %s",
                            (paso, tecnico["id"]),
                        )
            if not valido:
                intentos = tecnico["intentos_fallidos"] + 1
                if intentos >= max_intentos:
                    con.execute(
                        "UPDATE tecnicos_soporte SET intentos_fallidos = 0, bloqueado_hasta = now() + make_interval(mins => %s) WHERE id = %s",
                        (minutos, tecnico["id"]),
                    )
                else:
                    con.execute(
                        "UPDATE tecnicos_soporte SET intentos_fallidos = %s WHERE id = %s",
                        (intentos, tecnico["id"]),
                    )
                error = HTTPException(status_code=401, detail=generico)
            else:
                con.execute(
                    "UPDATE tecnicos_soporte SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s",
                    (tecnico["id"],),
                )
                token = secrets.token_urlsafe(32)
                fila = con.execute(
                    """
                    INSERT INTO sesiones_soporte (tecnico_id, token_hash, expira_en)
                    VALUES (%s, %s, now() + make_interval(hours => %s))
                    RETURNING expira_en
                    """,
                    (tecnico["id"], huella_token(token), _horas_sesion()),
                ).fetchone()
                resultado = {
                    "token": token,
                    "expira_en": fila["expira_en"].isoformat(),
                    "tecnico": _tecnico_publico(tecnico),
                }
        if error is not None:
            raise error
        return resultado  # type: ignore[return-value]

    @router.delete("/sesiones/actual")
    def cerrar_sesion(tecnico: dict = Depends(tecnico_actual)) -> dict:
        with _conexion() as con:
            con.execute(
                "UPDATE sesiones_soporte SET revocada_en = now() WHERE id = %s",
                (tecnico["sesion_id"],),
            )
        return {"ok": True}

    @router.get("/yo")
    def perfil(tecnico: dict = Depends(tecnico_actual)) -> dict:
        return {
            "tecnico": {
                "id": str(tecnico["tecnico_id"]),
                "email": tecnico["email"],
                "nombre": tecnico["nombre"],
                "mfa_activo": tecnico["mfa_activo"],
            }
        }

    # --- empresas -----------------------------------------------------------
    @router.get("/empresas")
    def listar_empresas(tecnico: dict = Depends(tecnico_actual)) -> dict:
        with _conexion() as con:
            filas = con.execute("SELECT * FROM soporte_empresas()").fetchall()
        return {
            "empresas": [
                {
                    "id": str(f["id"]),
                    "nombre": f["nombre"],
                    "rfc": f["rfc"],
                    "creado_en": f["creado_en"].isoformat(),
                    "usuarios": f["usuarios"],
                    "agentes": f["agentes"],
                }
                for f in filas
            ]
        }

    @router.post("/empresas", status_code=201)
    def crear_empresa(entrada: EmpresaEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        nombre = (entrada.nombre or "").strip()
        rfc = (entrada.rfc or "").strip().upper()
        if not RFC_RE.fullmatch(rfc):
            raise HTTPException(status_code=400, detail="El RFC debe tener 12 o 13 caracteres con el formato del SAT.")
        try:
            tenant_id = api_cli.crear_empresa(nombre, rfc)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe una empresa con ese RFC.") from error
        with _conexion(tenant_id) as con:
            registrar_evento(
                con, tenant_id, None, "soporte_empresa_creada",
                {"rfc": rfc, "nombre": nombre, "tecnico": tecnico["email"]},
            )
        return {"empresa": {"id": tenant_id, "nombre": nombre, "rfc": rfc}}

    # --- usuarios -----------------------------------------------------------
    @router.get("/empresas/{rfc}/usuarios")
    def listar_usuarios(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en FROM usuarios ORDER BY creado_en, email"
            ).fetchall()
        return {"usuarios": [_usuario_publico(f) for f in filas]}

    @router.post("/empresas/{rfc}/usuarios", status_code=201)
    def crear_usuario(rfc: str, entrada: UsuarioEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        rol = (entrada.rol or "").strip().lower()
        if rol not in ROLES:
            raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
        try:
            creado = api_cli.crear_usuario(rfc.strip().upper(), entrada.email, entrada.nombre, rol, entrada.password)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe un usuario con ese correo en la empresa.") from error
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en FROM usuarios WHERE id = %s",
                (creado["id"],),
            ).fetchone()
            registrar_evento(
                con, tenant_id, None, "soporte_usuario_creado",
                {"usuario_id": creado["id"], "email": creado["email"], "rol": rol, "tecnico": tecnico["email"]},
            )
        return {"usuario": _usuario_publico(fila)}

    @router.patch("/empresas/{rfc}/usuarios/{usuario_id}")
    def actualizar_usuario(
        rfc: str, usuario_id: UUID, entrada: UsuarioCambio, tecnico: dict = Depends(tecnico_actual)
    ) -> dict:
        tenant_id = _empresa_o_404(rfc)
        cambios: list[str] = []
        valores: list = []
        detalle: dict = {"usuario_id": str(usuario_id), "tecnico": tecnico["email"]}
        if entrada.nombre is not None:
            nombre = entrada.nombre.strip()
            if not nombre:
                raise HTTPException(status_code=400, detail="El nombre no puede quedar vacío.")
            cambios.append("nombre = %s")
            valores.append(nombre)
            detalle["nombre"] = nombre
        if entrada.rol is not None:
            rol = entrada.rol.strip().lower()
            if rol not in ROLES:
                raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
            cambios.append("rol = %s")
            valores.append(rol)
            detalle["rol"] = rol
        if entrada.activo is not None:
            cambios.append("activo = %s")
            valores.append(bool(entrada.activo))
            detalle["activo"] = bool(entrada.activo)
        if not cambios:
            raise HTTPException(status_code=400, detail="No hay cambios que aplicar.")
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "UPDATE usuarios SET " + ", ".join(cambios) + " WHERE id = %s RETURNING id, email, nombre, rol, mfa_activo, activo, creado_en",
                (*valores, str(usuario_id)),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Usuario no encontrado.")
            if entrada.activo is False:
                con.execute(
                    "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                    (str(usuario_id),),
                )
            registrar_evento(con, tenant_id, None, "soporte_usuario_actualizado", detalle)
        return {"usuario": _usuario_publico(fila)}

    @router.post("/empresas/{rfc}/usuarios/{usuario_id}/password")
    def restablecer_password(
        rfc: str, usuario_id: UUID, entrada: PasswordEntrada, tecnico: dict = Depends(tecnico_actual)
    ) -> dict:
        tenant_id = _empresa_o_404(rfc)
        try:
            nuevo_hash = hash_password(entrada.password)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        with _conexion(tenant_id) as con:
            fila = con.execute(
                """
                UPDATE usuarios
                   SET password_hash = %s, intentos_fallidos = 0, bloqueado_hasta = NULL
                 WHERE id = %s
                RETURNING id, email
                """,
                (nuevo_hash, str(usuario_id)),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Usuario no encontrado.")
            con.execute(
                "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                (str(usuario_id),),
            )
            registrar_evento(
                con, tenant_id, None, "soporte_password_restablecida",
                {"usuario_id": str(usuario_id), "email": fila["email"], "tecnico": tecnico["email"]},
            )
        return {"ok": True, "usuario_id": str(usuario_id)}

    # --- bóveda (e.firma) ---------------------------------------------------
    @router.get("/empresas/{rfc}/boveda")
    def listar_boveda(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en "
                "FROM secretos_boveda ORDER BY tipo"
            ).fetchall()
        return {"secretos": [_secreto_publico(f) for f in filas]}

    @router.put("/empresas/{rfc}/boveda/fiel")
    def guardar_fiel(rfc: str, entrada: FielEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        rfc_limpio = rfc.strip().upper()
        try:
            cer = base64.b64decode(entrada.cer_base64, validate=True)
            key = base64.b64decode(entrada.key_base64, validate=True)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="El .cer o el .key no vienen en base64 válido.") from error
        if not cer or not key:
            raise HTTPException(status_code=400, detail="Falta el certificado .cer o la llave privada .key.")
        if len(cer) > MAXIMO_BYTES_BOVEDA or len(key) > MAXIMO_BYTES_BOVEDA:
            raise HTTPException(status_code=413, detail="El .cer o el .key superan el tamaño máximo de la bóveda.")
        try:
            credencial = modulo_fiel.cargar_fiel(cer, key, entrada.password, rfc=rfc_limpio)
        except modulo_fiel.ErrorFiel as error:
            raise HTTPException(status_code=400, detail=f"e.firma inválida: {error}") from error
        paquete = credencial.a_paquete()
        try:
            cifrado = boveda().cifrar(paquete)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="No se pudo cifrar la e.firma en la bóveda.") from error
        huella = hashlib.sha256(paquete).hexdigest()
        metadata = {
            "rfc": credencial.rfc,
            "titular": credencial.titular,
            "numero_certificado": credencial.numero_serie,
            "vigente_hasta": credencial.vigente_hasta.isoformat(),
            "cargado_por_soporte": tecnico["email"],
        }
        with _conexion(tenant_id) as con:
            fila = con.execute(
                """
                INSERT INTO secretos_boveda
                    (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata, creado_por)
                VALUES (%s, 'fiel', %s, %s, %s, %s, %s::jsonb, NULL)
                ON CONFLICT (tenant_id, tipo) DO UPDATE SET
                    nombre = EXCLUDED.nombre,
                    huella_sha256 = EXCLUDED.huella_sha256,
                    tamano = EXCLUDED.tamano,
                    contenido_cifrado = EXCLUDED.contenido_cifrado,
                    metadata = EXCLUDED.metadata,
                    actualizado_en = now()
                RETURNING id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en
                """,
                (
                    tenant_id,
                    f"e.firma {credencial.rfc}",
                    huella,
                    len(paquete),
                    cifrado,
                    json.dumps(metadata, ensure_ascii=False),
                ),
            ).fetchone()
            registrar_evento(
                con, tenant_id, None, "soporte_boveda_fiel_guardada",
                {"huella_sha256": huella, "tamano": len(paquete), "rfc": credencial.rfc, "tecnico": tecnico["email"]},
            )
        return {"secreto": _secreto_publico(fila)}

    @router.delete("/empresas/{rfc}/boveda/{tipo}")
    def borrar_secreto(rfc: str, tipo: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        if tipo not in TIPOS_BOVEDA:
            raise HTTPException(status_code=400, detail="Tipo de secreto inválido. Usa fiel, ciec o pac_llaves.")
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "DELETE FROM secretos_boveda WHERE tipo = %s RETURNING id, nombre", (tipo,)
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="La bóveda no tiene ese secreto.")
            registrar_evento(
                con, tenant_id, None, "soporte_boveda_secreto_borrado",
                {"tipo": tipo, "nombre": fila["nombre"], "tecnico": tecnico["email"]},
            )
        return {"ok": True}

    # --- claves de agente CLI -----------------------------------------------
    @router.get("/empresas/{rfc}/agentes")
    def listar_agentes(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, nombre, descripcion, permisos, activo, creado_en, revocado_en, ultimo_uso_en "
                "FROM agentes_api ORDER BY creado_en DESC, nombre"
            ).fetchall()
        return {"agentes": [_agente_publico(f) for f in filas]}

    @router.post("/empresas/{rfc}/agentes", status_code=201)
    def crear_agente(rfc: str, entrada: AgenteEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        nombre = entrada.nombre.strip()
        if not nombre:
            raise HTTPException(status_code=400, detail="El nombre del agente es obligatorio.")
        clave = "ag_" + secrets.token_urlsafe(32)
        with _conexion(tenant_id) as con:
            try:
                fila = con.execute(
                    """
                    INSERT INTO agentes_api (tenant_id, nombre, descripcion, token_hash, creado_por_tecnico)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, nombre, descripcion, permisos, activo, creado_en, revocado_en, ultimo_uso_en
                    """,
                    (
                        tenant_id,
                        nombre,
                        (entrada.descripcion or "").strip()[:500] or None,
                        huella_token(clave),
                        tecnico["tecnico_id"],
                    ),
                ).fetchone()
            except psycopg.errors.UniqueViolation as error:
                raise HTTPException(status_code=409, detail="Ya existe un agente con ese nombre en la empresa.") from error
            registrar_evento(
                con, tenant_id, None, "soporte_agente_creado",
                {"agente_id": str(fila["id"]), "nombre": nombre, "tecnico": tecnico["email"]},
            )
        return {"agente": _agente_publico(fila), "clave": clave}

    @router.delete("/empresas/{rfc}/agentes/{agente_id}")
    def revocar_agente(rfc: str, agente_id: UUID, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            fila = con.execute(
                """
                UPDATE agentes_api
                   SET activo = false, revocado_en = COALESCE(revocado_en, now())
                 WHERE id = %s
                RETURNING id, nombre
                """,
                (str(agente_id),),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Agente no encontrado.")
            con.execute(
                "UPDATE agentes_solicitudes SET estado = 'revocada' WHERE agente_id = %s AND estado = 'pendiente'",
                (str(agente_id),),
            )
            registrar_evento(
                con, tenant_id, None, "soporte_agente_revocado",
                {"agente_id": str(agente_id), "nombre": fila["nombre"], "tecnico": tecnico["email"]},
            )
        return {"ok": True, "agente_id": str(agente_id)}

    return router
