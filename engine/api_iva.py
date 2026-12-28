"""Endpoints de M7: libro de IVA del mes y tratamiento por factura."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

import iva
import puente


class TratamientoEntrada(BaseModel):
    tratamiento: str = Field(pattern="^(acreditable|no_acreditable)$")
    motivo: str = Field(default="", max_length=500)


class VinculoNotaEntrada(BaseModel):
    factura_uuid: str = Field(min_length=1, max_length=64)


class EstatusRepEntrada(BaseModel):
    estado: str = Field(pattern="^(vigente|cancelado|no_encontrado)$")
    codigo: str = Field(default="", max_length=80)
    mensaje: str = Field(default="", max_length=500)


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

    @router.post("/notas/{nota_uuid}/vincular")
    def vincular_nota(nota_uuid: str, entrada: VinculoNotaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Vincula manualmente una nota de crédito recibida a una PPD recibida (A6)."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista vinculan notas de crédito.")
        with conexion(sesion["tenant_id"]) as con:
            nota = con.execute(
                "SELECT id, uuid_cfdi, tipo, rfc_emisor FROM facturas WHERE lower(uuid_cfdi) = lower(%s)",
                (nota_uuid.strip(),),
            ).fetchone()
            factura = con.execute(
                "SELECT id, uuid_cfdi, tipo, metodo_pago, rfc_emisor FROM facturas WHERE lower(uuid_cfdi) = lower(%s)",
                (entrada.factura_uuid.strip(),),
            ).fetchone()
            if not nota:
                raise HTTPException(status_code=404, detail="Nota de crédito no encontrada.")
            if not factura:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            if nota["tipo"] != "E":
                raise HTTPException(status_code=400, detail="Solo se puede vincular una nota de crédito (tipo E).")
            if factura["tipo"] != "I" or factura["metodo_pago"] != "PPD":
                raise HTTPException(status_code=400, detail="Solo se puede vincular a una factura PPD recibida.")
            if str(nota["rfc_emisor"]).strip().upper() != str(factura["rfc_emisor"]).strip().upper():
                raise HTTPException(status_code=400, detail="La nota y la factura deben ser del mismo proveedor (RFC emisor).")
            fila = con.execute(
                """
                INSERT INTO iva_nota_vinculos (tenant_id, nota_id, factura_id, creado_por)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, nota_id) DO UPDATE
                   SET factura_id = EXCLUDED.factura_id, creado_por = EXCLUDED.creado_por, creado_en = now()
                RETURNING id, creado_en
                """,
                (str(sesion["tenant_id"]), str(nota["id"]), str(factura["id"]), str(sesion["usuario_id"])),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "iva_nota_vinculada",
                {"nota_uuid": nota["uuid_cfdi"], "factura_uuid": factura["uuid_cfdi"]},
            )
        return {
            "ok": True,
            "nota_uuid": nota["uuid_cfdi"],
            "factura_uuid": factura["uuid_cfdi"],
            "creado_en": fila["creado_en"].isoformat(),
        }

    @router.delete("/notas/{nota_uuid}/vincular")
    def desvincular_nota(nota_uuid: str, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista desvinculan notas de crédito.")
        with conexion(sesion["tenant_id"]) as con:
            nota = con.execute(
                "SELECT id, uuid_cfdi FROM facturas WHERE lower(uuid_cfdi) = lower(%s)",
                (nota_uuid.strip(),),
            ).fetchone()
            if not nota:
                raise HTTPException(status_code=404, detail="Nota de crédito no encontrada.")
            borrada = con.execute(
                "DELETE FROM iva_nota_vinculos WHERE nota_id = %s RETURNING id", (str(nota["id"]),),
            ).fetchone()
            if borrada:
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "iva_nota_desvinculada",
                    {"nota_uuid": nota["uuid_cfdi"]},
                )
        return {"ok": True, "nota_uuid": nota["uuid_cfdi"], "desvinculada": borrada is not None}

    @router.post("/reps/{uuid_rep}/estatus")
    def registrar_estatus_rep(uuid_rep: str, entrada: EstatusRepEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Registra el estatus consultado de un REP (REP-1 a REP-5)."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista registran el estatus de un REP.")
        with conexion(sesion["tenant_id"]) as con:
            rep = con.execute(
                "SELECT id, uuid_rep FROM complementos_pago WHERE lower(uuid_rep) = lower(%s)",
                (uuid_rep.strip(),),
            ).fetchone()
            if not rep:
                raise HTTPException(status_code=404, detail="Complemento de pago no encontrado.")
            con.execute(
                """
                INSERT INTO sat_estatus_rep (tenant_id, complemento_id, uuid_rep, estado, codigo, mensaje, consultado_por)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(sesion["tenant_id"]), str(rep["id"]), rep["uuid_rep"], entrada.estado,
                    entrada.codigo.strip() or None, entrada.mensaje.strip() or None, str(sesion["usuario_id"]),
                ),
            )
            actualizado = con.execute(
                """
                UPDATE complementos_pago
                   SET estatus_sat = %s,
                       estatus_consultado_en = now(),
                       estatus_motivo_cancelacion = CASE WHEN %s = 'cancelado' THEN %s ELSE estatus_motivo_cancelacion END
                 WHERE id = %s
                RETURNING estatus_sat, estatus_consultado_en, estatus_motivo_cancelacion
                """,
                (entrada.estado, entrada.estado, entrada.mensaje.strip() or entrada.codigo.strip() or None, str(rep["id"])),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "iva_rep_estatus_registrado",
                {"uuid_rep": rep["uuid_rep"], "estado": entrada.estado},
            )
        return {
            "ok": True,
            "uuid_rep": rep["uuid_rep"],
            "estado": actualizado["estatus_sat"],
            "consultado_en": actualizado["estatus_consultado_en"].isoformat(),
            "motivo_cancelacion": actualizado["estatus_motivo_cancelacion"],
        }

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
