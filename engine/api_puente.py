"""API del puente entre los servicios de Auditoría y Contabilidad.

Dos grupos de rutas:

- ``/api/v1/puente/...``: las usa el administrador de cada servicio desde su
  escritorio para emitir claves, guardar la URL/token del servicio par y
  sincronizar un periodo.
- ``/api/v1/puente/datos/{servicio}``: la consume el otro servicio con su
  token de enlace (no usa sesión de usuario). Solo responde el servicio que
  corresponde a los datos pedidos.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

import cierre_mes
import puente
from servicio import NOMBRES, SERVICIO_PAR, servicio_actual


class ClaveEntrada(BaseModel):
    etiqueta: str = Field(default="", max_length=80)


class ConexionEntrada(BaseModel):
    servicio_remoto: str = Field(min_length=4, max_length=20)
    url: str = Field(min_length=8, max_length=300)
    token: str = Field(min_length=20, max_length=300)


class SincronizarEntrada(BaseModel):
    anio: int = Field(ge=2000, le=2100)
    mes: int = Field(ge=1, le=12)


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/puente")

    def _exigir_admin(sesion: dict) -> None:
        if sesion["rol"] != "administrador":
            raise HTTPException(
                status_code=403,
                detail="Solo un administrador puede configurar el puente entre servicios y sincronizar.",
            )

    @router.get("/estado")
    def estado(sesion: dict = Depends(sesion_actual)) -> dict:
        actual = servicio_actual()
        with conexion(sesion["tenant_id"]) as con:
            claves = puente.listar_claves(con)
            conexiones = puente.listar_conexiones(con)
        return {
            "servicio": actual,
            "nombre": NOMBRES[actual],
            "par": SERVICIO_PAR[actual],
            "par_nombre": NOMBRES[SERVICIO_PAR[actual]],
            "claves": claves,
            "conexiones": conexiones,
        }

    @router.post("/claves", status_code=201)
    def emitir_clave(entrada: ClaveEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            try:
                clave = puente.crear_clave(
                    con, sesion["tenant_id"], sesion["usuario_id"], servicio_actual(), entrada.etiqueta
                )
            except puente.ErrorPuente as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "puente_clave_emitida",
                {"clave_id": clave["id"], "etiqueta": clave["etiqueta"]},
            )
        return clave

    @router.delete("/claves/{clave_id}")
    def revocar_clave(clave_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            try:
                resultado = puente.revocar_clave(con, clave_id)
            except puente.ErrorPuente as error:
                raise HTTPException(status_code=404, detail=str(error)) from error
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "puente_clave_revocada", {"clave_id": clave_id}
            )
        return resultado

    @router.put("/conexiones")
    def guardar_conexion(entrada: ConexionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            try:
                resultado = puente.guardar_conexion(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    entrada.servicio_remoto,
                    entrada.url,
                    entrada.token,
                )
            except puente.ErrorPuente as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "puente_conexion_guardada",
                {"servicio_remoto": entrada.servicio_remoto, "url": resultado["url"]},
            )
        return resultado

    @router.delete("/conexiones/{servicio_remoto}")
    def eliminar_conexion(servicio_remoto: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            try:
                resultado = puente.eliminar_conexion(con, servicio_remoto)
            except puente.ErrorPuente as error:
                raise HTTPException(status_code=404, detail=str(error)) from error
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "puente_conexion_eliminada",
                {"servicio_remoto": servicio_remoto},
            )
        return resultado

    @router.post("/sincronizar")
    def sincronizar(entrada: SincronizarEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        try:
            return puente.sincronizar(conexion, sesion["tenant_id"], sesion["usuario_id"], entrada.anio, entrada.mes)
        except puente.ErrorPuente as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    return router


def crear_router_datos(conexion) -> APIRouter:
    """Rutas que consume el servicio par con su token de enlace."""
    router = APIRouter(prefix="/api/v1/puente/datos")

    @router.get("/{servicio_pedido}")
    def datos_del_periodo(
        servicio_pedido: str,
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        authorization: str | None = Header(default=None),
    ) -> dict:
        actual = servicio_actual()
        if servicio_pedido != actual:
            raise HTTPException(status_code=404, detail="Este servicio no expone esos datos.")
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Token de enlace requerido.")
        token = authorization.split(" ", 1)[1].strip()
        try:
            tenant_id, clave_id = puente.resolver_clave(conexion, token)
        except puente.ErrorPuente as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        try:
            with conexion(tenant_id) as con:
                con.execute("UPDATE puente_claves SET usado_en = now() WHERE id = %s", (clave_id,))
                if actual == "auditoria":
                    return puente.paquete_auditoria(con, tenant_id, anio, mes)
                return puente.paquete_contabilidad(con, tenant_id, anio, mes)
        except cierre_mes.ErrorCierre as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except puente.ErrorPuente as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    return router
