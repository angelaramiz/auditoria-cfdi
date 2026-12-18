"""Endpoints de la fuente de verdad: expediente por factura, resumen y descartes.

El expediente contrasta la copia local contra las fuentes de mayor autoridad
(estatus del SAT, verificación criptográfica de sellos, XML original,
recálculo, REP, banco, orden de compra, libro de IVA y contabilidad). Un hecho
``contradicho`` solo puede pasar a ``descartado`` (falso positivo) con un
motivo escrito por administrador o fiscalista; el descarte se ata a la huella
exacta de la contradicción y vence si la evidencia cambia.
"""

from __future__ import annotations

import uuid as _uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import sellos
import verdad


class DescarteEntrada(BaseModel):
    motivo: str = Field(min_length=10, max_length=500)


class PeriodoEntrada(BaseModel):
    anio: int = Field(ge=2000, le=2100)
    mes: int = Field(ge=1, le=12)


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/verdad")

    def _exigir_revision(sesion: dict, mensaje: str) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail=mensaje)

    def _exigir_verificacion(sesion: dict, mensaje: str) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista", "auditor"):
            raise HTTPException(status_code=403, detail=mensaje)

    def _cfdi_uuid(valor: str) -> str:
        try:
            return str(_uuid.UUID(str(valor).strip()))
        except (ValueError, AttributeError, TypeError) as error:
            raise HTTPException(status_code=400, detail="UUID de CFDI inválido.") from error

    def _clave_hecho(clave: str) -> str:
        limpia = str(clave or "").strip()
        if not limpia or len(limpia) > 80:
            raise HTTPException(status_code=400, detail="Clave de hecho inválida.")
        return limpia

    @router.get("/fuentes")
    def fuentes(sesion: dict = Depends(sesion_actual)) -> dict:
        """Jerarquía de fuentes de verdad y causantes que usa el módulo."""
        return {
            "autoridades": [
                {"clave": clave, **datos}
                for clave, datos in sorted(verdad.AUTORIDADES.items(), key=lambda par: -par[1]["rango"])
            ],
            "causantes": list(verdad.CAUSANTES),
            "veredictos_hecho": list(verdad.VEREDICTOS_HECHO),
            "veredictos_expediente": list(verdad.VEREDICTOS_EXPEDIENTE),
            "dias_vigencia_estatus": verdad.dias_vigencia_estatus(),
            "certificados_sat": sellos.estado_certificados(),
        }

    @router.get("/facturas/{uuid_cfdi}")
    def obtener_expediente(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Recalcula y devuelve el expediente de verdad de una factura."""
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return verdad.verificar_factura(con, sesion["tenant_id"], uuid_norm)
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @router.post("/facturas/{uuid_cfdi}/verificar")
    def verificar_factura(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Fuerza la verificación de una factura (mismo resultado que GET)."""
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return verdad.verificar_factura(con, sesion["tenant_id"], uuid_norm)
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @router.post("/facturas/{uuid_cfdi}/hechos/{clave}/descartar")
    def descartar_hecho(
        uuid_cfdi: str,
        clave: str,
        entrada: DescarteEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Marca una contradicción como falso positivo revisado, con motivo."""
        _exigir_revision(sesion, "Solo administrador o fiscalista pueden descartar contradicciones como falso positivo.")
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        clave_limpia = _clave_hecho(clave)
        try:
            with conexion(sesion["tenant_id"]) as con:
                expediente = verdad.descartar_hecho(
                    con, sesion["tenant_id"], uuid_norm, clave_limpia, entrada.motivo, sesion["usuario_id"]
                )
                hecho = next((h for h in expediente["hechos"] if h["clave"] == clave_limpia), None)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "verdad_hecho_descartado",
                    {
                        "factura_uuid": uuid_norm,
                        "clave": clave_limpia,
                        "motivo": entrada.motivo.strip(),
                        "valor_afirmado": hecho.get("valor_afirmado") if hecho else None,
                        "valor_verdad": hecho.get("valor_verdad") if hecho else None,
                        "huella_contradiccion": hecho.get("huella_contradiccion") if hecho else None,
                    },
                )
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.NoDescartable as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {"expediente": expediente, "hecho": hecho}

    @router.delete("/facturas/{uuid_cfdi}/hechos/{clave}/descarte")
    def reabrir_hecho(uuid_cfdi: str, clave: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Quita el descarte de un hecho y reabre la contradicción."""
        _exigir_revision(sesion, "Solo administrador o fiscalista pueden reabrir un hecho descartado.")
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        clave_limpia = _clave_hecho(clave)
        try:
            with conexion(sesion["tenant_id"]) as con:
                expediente = verdad.reabrir_hecho(con, sesion["tenant_id"], uuid_norm, clave_limpia)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "verdad_hecho_reabierto",
                    {"factura_uuid": uuid_norm, "clave": clave_limpia},
                )
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        hecho = next((h for h in expediente["hechos"] if h["clave"] == clave_limpia), None)
        return {"expediente": expediente, "hecho": hecho}

    @router.post("/periodo/verificar")
    def verificar_periodo(entrada: PeriodoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Verifica todas las facturas del mes y devuelve el resumen persistido."""
        _exigir_verificacion(sesion, "Solo administrador, fiscalista o auditor pueden verificar un periodo completo.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                return verdad.verificar_periodo(con, sesion["tenant_id"], entrada.anio, entrada.mes)
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @router.get("/resumen")
    def resumen(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Resumen de verdad del mes con los expedientes persistidos."""
        try:
            with conexion(sesion["tenant_id"]) as con:
                return verdad.resumen_periodo(con, sesion["tenant_id"], anio, mes)
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    return router
