"""API de los paneles de monitoreo, análisis y control manual (Auditoría)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import calendario_cierre
import paneles_analisis
import paneles_control
import paneles_monitoreo
from paneles import ErrorPanel, ROLES_CONTROL, ROLES_LECTURA

PREFIJO = "/api/v1/paneles"


class PausaEntrada(BaseModel):
    pausado: bool
    motivo: str = Field(min_length=3, max_length=500)


class ParametrosEntrada(BaseModel):
    model_config = ConfigDict(extra="forbid")

    umbral_etapa_minutos: int | None = None
    umbral_worker_segundos: int | None = None


class ReprocesoEntrada(BaseModel):
    desde_etapa: str = Field(default="recepcion", max_length=20)
    motivo: str = Field(min_length=5, max_length=500)


class ReintentoEntrada(BaseModel):
    desde_etapa: str = Field(default="recepcion", max_length=20)
    motivo: str = Field(min_length=5, max_length=500)


class AjusteEntrada(BaseModel):
    tipo: str = Field(pattern="^(resultado|clasificacion)$")
    valor: str = Field(min_length=1, max_length=120)
    motivo: str = Field(min_length=5, max_length=500)


class DeshacerEntrada(BaseModel):
    motivo: str = Field(min_length=5, max_length=500)


class SegundaRevisionEntrada(BaseModel):
    motivo: str = Field(default="", max_length=500)


class CalendarioEntrada(BaseModel):
    fecha_prevista: str | None = Field(default=None, max_length=10)
    dias_habiles: int | None = None
    motivo: str = Field(min_length=5, max_length=500)


def _error(error: ErrorPanel) -> HTTPException:
    return HTTPException(status_code=error.status, detail=error.mensaje)


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix=PREFIJO, tags=["paneles"])

    def _exigir_lectura(sesion: dict) -> None:
        if sesion.get("rol") not in ROLES_LECTURA:
            raise HTTPException(status_code=403, detail="Tu rol no tiene acceso a los paneles de Auditoría.")

    def _exigir_control(sesion: dict) -> None:
        if sesion.get("rol") not in ROLES_CONTROL:
            raise HTTPException(
                status_code=403,
                detail="Solo administrador o fiscalista pueden pausar, reprocesar o ajustar resultados a mano.",
            )

    @router.get("/monitoreo")
    def monitoreo(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        with conexion(sesion["tenant_id"]) as con:
            return paneles_monitoreo.monitoreo(con, sesion["tenant_id"], "auditoria")

    @router.get("/monitoreo/cfdi")
    def monitoreo_cfdi(
        sesion: dict = Depends(sesion_actual),
        etapa: str | None = None,
        etapa_paso: str | None = None,
        estado: str | None = None,
        texto: str | None = None,
        anio: int | None = None,
        mes: int | None = None,
        moneda: str | None = None,
        solo_atrasadas: bool = False,
        orden: str = "ultimo_evento",
        direccion: str = "desc",
        pagina: int = 1,
        limite: int = 100,
        huso: str | None = None,
        col_fecha: str | None = None,
        col_emisor: str | None = None,
        col_rfc_emisor: str | None = None,
        col_lado: str | None = None,
        col_uuid: str | None = None,
        col_total: str | None = None,
        col_moneda: str | None = None,
        col_estatus_sat: str | None = None,
        col_etapa: str | None = None,
        col_estado: str | None = None,
        col_ultimo_evento: str | None = None,
        col_atraso: str | None = None,
        col_detalle: str | None = None,
    ) -> dict:
        _exigir_lectura(sesion)
        filtros = {
            "fecha": col_fecha,
            "emisor": col_emisor,
            "rfc_emisor": col_rfc_emisor,
            "lado": col_lado,
            "uuid": col_uuid,
            "total": col_total,
            "moneda": col_moneda,
            "estatus_sat": col_estatus_sat,
            "etapa": col_etapa,
            "estado": col_estado,
            "ultimo_evento": col_ultimo_evento,
            "atraso": col_atraso,
            "detalle": col_detalle,
        }
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_monitoreo.listar_cfdi_monitoreo(
                    con,
                    sesion["tenant_id"],
                    empresa_rfc=sesion.get("empresa_rfc"),
                    etapa=etapa,
                    etapa_paso=etapa_paso,
                    estado=estado,
                    texto=texto,
                    anio=anio,
                    mes=mes,
                    moneda=moneda,
                    solo_atrasadas=solo_atrasadas,
                    col_filtros={k: v for k, v in filtros.items() if v is not None},
                    orden=orden,
                    direccion=direccion,
                    pagina=pagina,
                    limite=limite,
                    huso=huso,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/monitoreo/etapas/{etapa}/facturas")
    def monitoreo_etapa(etapa: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_monitoreo.listar_facturas_etapa(con, sesion["tenant_id"], etapa)
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/monitoreo/facturas/{uuid_cfdi}")
    def monitoreo_factura(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_monitoreo.recorrido_factura(con, sesion["tenant_id"], uuid_cfdi.strip(), "auditoria")
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/analisis")
    def analisis(
        sesion: dict = Depends(sesion_actual),
        anio: int | None = None,
        mes: int | None = None,
    ) -> dict:
        _exigir_lectura(sesion)
        empresa = {
            "id": str(sesion["tenant_id"]),
            "nombre": sesion.get("empresa_nombre") or "",
            "rfc": sesion.get("empresa_rfc") or "",
        }
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_analisis.analisis(con, sesion["tenant_id"], empresa, anio, mes)
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/analisis/facturas")
    def analisis_facturas(
        sesion: dict = Depends(sesion_actual),
        anio: int | None = None,
        mes: int | None = None,
        grupo: str | None = None,
        codigo: str | None = None,
        gate: str | None = None,
        rfc_emisor: str | None = None,
        resolucion: str | None = None,
    ) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_analisis.facturas_analisis(
                    con,
                    sesion["tenant_id"],
                    anio,
                    mes,
                    grupo=grupo,
                    codigo=codigo,
                    gate=gate,
                    rfc_emisor=rfc_emisor,
                    resolucion=resolucion,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/control")
    def control(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        with conexion(sesion["tenant_id"]) as con:
            estado = paneles_control.estado_control(con, sesion["tenant_id"], sesion["rol"])
            estado["ajustes_recientes"] = paneles_control.listar_ajustes(con, sesion["tenant_id"])["ajustes"][:20]
            return estado

    @router.put("/control/automatico")
    def control_automatico(entrada: PausaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = paneles_control.cambiar_pausa(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    pausado=entrada.pausado,
                    motivo=entrada.motivo,
                )
                resultado["estado"] = paneles_control.estado_control(con, sesion["tenant_id"], sesion["rol"])
                return resultado
        except ErrorPanel as error:
            raise _error(error) from error

    @router.put("/control/parametros")
    def control_parametros(entrada: ParametrosEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.actualizar_parametros(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    entrada.model_dump(exclude_none=True),
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/control/ajustes")
    def control_ajustes(uuid_cfdi: str | None = None, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.listar_ajustes(con, sesion["tenant_id"], uuid_cfdi.strip() if uuid_cfdi else None)
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/control/facturas/{uuid_cfdi}")
    def control_factura(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                detalle = paneles_control.detalle_control_factura(con, sesion["tenant_id"], uuid_cfdi.strip())
                detalle["puede_controlar"] = sesion["rol"] in ROLES_CONTROL
                return detalle
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/control/segunda-revision")
    def segunda_revision(
        sesion: dict = Depends(sesion_actual),
        anio: int | None = None,
        mes: int | None = None,
        solo_faltan: bool = False,
        pagina: int = 1,
        limite: int = 100,
    ) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = paneles_control.listar_segunda_revision(
                    con,
                    sesion["tenant_id"],
                    anio,
                    mes,
                    solo_faltan=solo_faltan,
                    pagina=pagina,
                    limite=limite,
                )
                resultado["puede_controlar"] = sesion["rol"] in ROLES_CONTROL
                for factura in resultado.get("facturas", []):
                    primer = factura.get("primer_listo") or {}
                    usuario_primer = primer.get("usuario") or {}
                    misma = (
                        primer.get("origen") == "usuario"
                        and str(usuario_primer.get("id") or "") == str(sesion["usuario_id"])
                    )
                    factura["misma_persona_que_primero"] = misma
                    factura["puede_confirmar"] = bool(
                        sesion["rol"] in ROLES_CONTROL
                        and not misma
                        and factura.get("lista_para_confirmar")
                    )
                return resultado
        except ErrorPanel as error:
            raise _error(error) from error

    @router.post("/control/facturas/{uuid_cfdi}/segunda-revision/sistema", status_code=201)
    def auditar_sistema_segunda_revision(
        uuid_cfdi: str,
        entrada: SegundaRevisionEntrada | None = None,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.asegurar_auditoria_sistema(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    sesion.get("rol"),
                    uuid_cfdi.strip(),
                    motivo=(entrada.motivo if entrada else ""),
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.get("/control/calendario-cierre")
    def obtener_calendario_cierre(
        anio: int,
        mes: int,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_lectura(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                cal = calendario_cierre.calendario(con, sesion["tenant_id"], anio, mes)
                cal["historial"] = calendario_cierre.historial(con, sesion["tenant_id"], anio, mes)
                cal["puede_controlar"] = sesion["rol"] in ROLES_CONTROL
                return cal
        except calendario_cierre.ErrorCalendario as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.put("/control/calendario-cierre/{anio}/{mes}")
    def actualizar_calendario_cierre(
        anio: int,
        mes: int,
        entrada: CalendarioEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = calendario_cierre.actualizar(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    anio,
                    mes,
                    fecha_prevista=entrada.fecha_prevista,
                    dias_habiles=entrada.dias_habiles,
                    motivo=entrada.motivo,
                )
                resultado["puede_controlar"] = sesion["rol"] in ROLES_CONTROL
                return resultado
        except calendario_cierre.ErrorCalendario as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/control/facturas/{uuid_cfdi}/segunda-revision", status_code=201)
    def otorgar_segunda_revision(
        uuid_cfdi: str,
        entrada: SegundaRevisionEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.otorgar_segunda_revision(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    sesion.get("rol"),
                    uuid_cfdi.strip(),
                    motivo=entrada.motivo,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    def _encolar(uuid_cfdi: str, desde_etapa: str, motivo: str, sesion: dict) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.encolar_reproceso(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    uuid_cfdi.strip(),
                    desde_etapa=desde_etapa,
                    motivo=motivo,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.post("/control/facturas/{uuid_cfdi}/reprocesar", status_code=202)
    def reprocesar_factura(uuid_cfdi: str, entrada: ReprocesoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        return _encolar(uuid_cfdi, entrada.desde_etapa, entrada.motivo, sesion)

    @router.post("/control/facturas/{uuid_cfdi}/reintentar", status_code=202)
    def reintentar_factura(uuid_cfdi: str, entrada: ReintentoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        return _encolar(uuid_cfdi, entrada.desde_etapa, entrada.motivo, sesion)

    @router.post("/control/facturas/{uuid_cfdi}/ajustes", status_code=201)
    def crear_ajuste(uuid_cfdi: str, entrada: AjusteEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.crear_ajuste(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    uuid_cfdi.strip(),
                    tipo=entrada.tipo,
                    valor=entrada.valor,
                    motivo=entrada.motivo,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    @router.post("/control/ajustes/{ajuste_id}/deshacer")
    def deshacer_ajuste(ajuste_id: str, entrada: DeshacerEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_control(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return paneles_control.deshacer_ajuste(
                    con,
                    bitacora,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    ajuste_id.strip(),
                    motivo=entrada.motivo,
                )
        except ErrorPanel as error:
            raise _error(error) from error

    return router
