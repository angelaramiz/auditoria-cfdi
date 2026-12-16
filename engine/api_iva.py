"""Endpoints de M7: libro de IVA del mes y tratamiento por factura."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import iva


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
                "SELECT id, uuid_cfdi FROM facturas WHERE uuid_cfdi = %s",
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
                "SELECT id, uuid_cfdi FROM facturas WHERE uuid_cfdi = %s",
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
