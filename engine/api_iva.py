"""Endpoints de M7: libro de IVA del mes y tratamiento por factura."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

import iva
import puente


class TratamientoEntrada(BaseModel):
    tratamiento: str = Field(pattern="^(acreditable|no_acreditable)$")
    motivo: str = Field(default="", max_length=500)


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/iva")

    @router.get("/libro")
    def obtener_libro(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Libro de IVA causado y acreditable del mes con evidencia por factura."""
        with conexion(sesion["tenant_id"]) as con:
            return iva.libro_iva(con, sesion["tenant_id"], anio, mes)

    @router.put("/facturas/{uuid_cfdi}/tratamiento")
    def fijar_tratamiento(
        uuid_cfdi: str,
        entrada: TratamientoEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista cambian el tratamiento de IVA.")
        motivo = entrada.motivo.strip()
        if entrada.tratamiento == "no_acreditable" and not motivo:
            raise HTTPException(status_code=400, detail="Para marcar una factura como no acreditable indica el motivo.")
        with conexion(sesion["tenant_id"]) as con:
            factura = con.execute(
                "SELECT id, uuid_cfdi FROM facturas WHERE lower(uuid_cfdi) = lower(%s)",
                (uuid_cfdi.strip(),),
            ).fetchone()
            if not factura:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            fila = con.execute(
                """
                INSERT INTO iva_tratamiento_factura (tenant_id, factura_id, tratamiento, motivo, actualizado_por)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, factura_id) DO UPDATE
                   SET tratamiento = EXCLUDED.tratamiento,
                       motivo = EXCLUDED.motivo,
                       actualizado_por = EXCLUDED.actualizado_por,
                       actualizado_en = now()
                RETURNING tratamiento, motivo, actualizado_en
                """,
                (
                    str(sesion["tenant_id"]),
                    str(factura["id"]),
                    entrada.tratamiento,
                    motivo[:500],
                    str(sesion["usuario_id"]),
                ),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "iva_tratamiento_cambiado",
                {"factura_uuid": factura["uuid_cfdi"], "tratamiento": fila["tratamiento"], "motivo": fila["motivo"]},
            )
        return {
            "factura_uuid": factura["uuid_cfdi"],
            "tratamiento": fila["tratamiento"],
            "motivo": fila["motivo"],
            "actualizado_en": fila["actualizado_en"].isoformat(),
        }

    @router.delete("/facturas/{uuid_cfdi}/tratamiento")
    def restablecer_tratamiento(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista cambian el tratamiento de IVA.")
        with conexion(sesion["tenant_id"]) as con:
            factura = con.execute(
                "SELECT id, uuid_cfdi FROM facturas WHERE lower(uuid_cfdi) = lower(%s)",
                (uuid_cfdi.strip(),),
            ).fetchone()
            if not factura:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            con.execute("DELETE FROM iva_tratamiento_factura WHERE factura_id = %s", (str(factura["id"]),))
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "iva_tratamiento_restablecido",
                {"factura_uuid": factura["uuid_cfdi"]},
            )
        return {"ok": True, "factura_uuid": factura["uuid_cfdi"], "tratamiento": "acreditable"}

    return router


def crear_router_puente(conexion) -> APIRouter:
    """Ruta de servicio para que Contabilidad pida el Libro ya calculado.

    No depende de session de usuario: autentica con el token de enlace emitido
    por Auditoría (hash en puente_claves) y resuelve el tenant desde ese token.
    Solo se monta en el servicio de Auditoría.
    """
    router = APIRouter(prefix="/api/v1/puente/iva")

    @router.get("/libro")
    def obtener_libro_puente(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        authorization: str | None = Header(default=None),
    ) -> dict:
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
                libro = iva.libro_iva(con, tenant_id, anio, mes)
                empresa = con.execute(
                    "SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)
                ).fetchone()
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {
            "servicio": "auditoria",
            "version": 1,
            "empresa": {"rfc": empresa["rfc"], "nombre": empresa["nombre"]},
            "periodo": libro["periodo"],
            "libro": libro,
            "procedencia": libro["procedencia"],
        }

    return router
