"""Rutas de servicio para la segunda revisión y el cierre entre Auditoría y Contabilidad.

Se autentican con el token de enlace del puente (no con sesión de usuario):
- Auditoría atiende la constancia de segunda revisión y el aviso de cierre.
- Contabilidad responde si un periodo está cerrado para que Auditoría lo
  consulte en vivo antes de permitir ajustes.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

import cierre_mes
import puente
import puente_cierre


class ConstanciaEntrada(BaseModel):
    anio: int = Field(ge=2000, le=2100)
    mes: int = Field(ge=1, le=12)


class AvisoEntrada(BaseModel):
    anio: int = Field(ge=2000, le=2100)
    mes: int = Field(ge=1, le=12)
    estado: str = Field(pattern="^(abierto|cerrado)$")
    version: int | None = None


def _resolver_token(conexion, authorization: str | None) -> tuple[str, str]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Token de enlace requerido.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        return puente.resolver_clave(conexion, token)
    except puente.ErrorPuente as error:
        raise HTTPException(status_code=401, detail=str(error)) from error


def crear_router_puente_auditoria(conexion) -> APIRouter:
    router = APIRouter(prefix="/api/v1/puente")

    @router.post("/segunda-revision/constancia")
    def solicitar_constancia(
        entrada: ConstanciaEntrada,
        authorization: str | None = Header(default=None),
    ) -> dict:
        tenant_id, clave_id = _resolver_token(conexion, authorization)
        try:
            with conexion(tenant_id) as con:
                con.execute("UPDATE puente_claves SET usado_en = now() WHERE id = %s", (clave_id,))
                return puente_cierre.crear_constancia(con, tenant_id, entrada.anio, entrada.mes)
        except cierre_mes.ErrorCierre as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.post("/segunda-revision/constancia/{constancia_id}/{accion}")
    def resolver_constancia(
        constancia_id: str,
        accion: str,
        authorization: str | None = Header(default=None),
    ) -> dict:
        tenant_id, clave_id = _resolver_token(conexion, authorization)
        try:
            with conexion(tenant_id) as con:
                con.execute("UPDATE puente_claves SET usado_en = now() WHERE id = %s", (clave_id,))
                return puente_cierre.resolver_constancia(con, tenant_id, constancia_id, accion)
        except Exception as error:  # noqa: BLE001
            if hasattr(error, "status") and hasattr(error, "mensaje"):
                raise HTTPException(status_code=int(error.status), detail=error.mensaje) from error
            raise

    @router.post("/cierre/aviso")
    def aviso_cierre(
        entrada: AvisoEntrada,
        authorization: str | None = Header(default=None),
    ) -> dict:
        tenant_id, clave_id = _resolver_token(conexion, authorization)
        try:
            with conexion(tenant_id) as con:
                con.execute("UPDATE puente_claves SET usado_en = now() WHERE id = %s", (clave_id,))
                return puente_cierre.registrar_aviso(
                    con, tenant_id, entrada.anio, entrada.mes, entrada.estado, entrada.version
                )
        except Exception as error:  # noqa: BLE001
            if hasattr(error, "status") and hasattr(error, "mensaje"):
                raise HTTPException(status_code=int(error.status), detail=error.mensaje) from error
            raise

    return router


def crear_router_puente_contabilidad(conexion) -> APIRouter:
    router = APIRouter(prefix="/api/v1/puente")

    @router.get("/cierre/estado")
    def estado_cierre(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        authorization: str | None = Header(default=None),
    ) -> dict:
        tenant_id, clave_id = _resolver_token(conexion, authorization)
        try:
            with conexion(tenant_id) as con:
                con.execute("UPDATE puente_claves SET usado_en = now() WHERE id = %s", (clave_id,))
                fila = con.execute(
                    "SELECT estado, version_actual FROM cierres_contables_estado "
                    "WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
                    (tenant_id, anio, mes),
                ).fetchone()
                ahora = con.execute("SELECT now() AS ahora").fetchone()["ahora"]
        except cierre_mes.ErrorCierre as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        version = int(fila["version_actual"] or 0) if fila else 0
        cerrado = bool(fila and fila["estado"] == "cerrado")
        if ahora.tzinfo is None:
            ahora = ahora.replace(tzinfo=timezone.utc)
        return {
            "servicio": "contabilidad",
            "periodo": {"anio": anio, "mes": mes},
            "cerrado": cerrado,
            "estado": "cerrado" if cerrado else "abierto",
            "hay_cierre": bool(fila),
            "version": version,
            "generado_en": ahora.astimezone(timezone.utc).isoformat(),
        }

    return router
