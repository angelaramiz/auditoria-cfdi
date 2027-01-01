"""API de los paneles de monitoreo, análisis y control manual (Auditoría)."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

import calendario_cierre
import exportacion
import facturas_totales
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

    def _horas_texto(horas) -> str:
        if horas is None:
            return "—"
        if horas < 1:
            return f"{round(horas * 60)} min"
        return f"{float(horas):.1f} h"

    def _duracion_texto(segundos) -> str:
        if segundos is None:
            return "Sin datos"
        if segundos < 60:
            return f"{float(segundos):.1f} s"
        minutos = float(segundos) / 60
        if minutos < 60:
            return f"{minutos:.1f} min"
        return f"{minutos / 60:.1f} h"

    def _fecha_hora_texto(valor, zona) -> str:
        fecha = exportacion.fecha_hora_local(valor, zona)
        return fecha.strftime("%d/%m/%Y %H:%M") if fecha else ""

    def _totales_grupos_para_xlsx(totales: dict, filas_totales: list[list]) -> None:
        for grupo in facturas_totales.GRUPOS:
            datos_grupo = (totales.get("grupos") or {}).get(grupo) or {}
            for categoria in facturas_totales.CATEGORIAS:
                datos_categoria = (datos_grupo.get("categorias") or {}).get(categoria) or {}
                cantidad = int(datos_categoria.get("facturas") or 0)
                if cantidad <= 0:
                    continue
                etiqueta = (
                    f"MXN · {facturas_totales.ETIQUETAS_GRUPO.get(grupo, grupo)}"
                    f" · {facturas_totales.ETIQUETAS_CATEGORIA.get(categoria, categoria)}"
                    f" ({cantidad} factura(s); MXN {datos_categoria.get('facturas_mxn', 0)}"
                    f", otra moneda {datos_categoria.get('facturas_otra_moneda', 0)})"
                )
                filas_totales.append([
                    etiqueta,
                    exportacion.importe_decimal(datos_categoria.get("importe_mxn")) or Decimal("0.00"),
                ])
        if int(totales.get("facturas_otra_moneda") or 0) > 0:
            filas_totales.append([
                "Facturas en otra moneda (no suman en MXN)",
                int(totales.get("facturas_otra_moneda") or 0),
            ])

    @router.get("/monitoreo/cfdi/exportacion")
    def exportar_monitoreo_cfdi(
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
    ):
        exportacion.exigir_exportacion(sesion)
        filtros_columna = {
            "fecha": col_fecha, "emisor": col_emisor, "rfc_emisor": col_rfc_emisor,
            "lado": col_lado, "uuid": col_uuid, "total": col_total,
            "moneda": col_moneda, "estatus_sat": col_estatus_sat, "etapa": col_etapa,
            "estado": col_estado, "ultimo_evento": col_ultimo_evento,
            "atraso": col_atraso, "detalle": col_detalle,
        }
        try:
            with conexion(sesion["tenant_id"]) as con:
                datos = paneles_monitoreo.listar_cfdi_monitoreo(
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
                    col_filtros={k: v for k, v in filtros_columna.items() if v is not None},
                    orden=orden,
                    direccion=direccion,
                    pagina=1,
                    limite=100,
                    huso=huso,
                    sin_paginar=True,
                )
        except ErrorPanel as error:
            raise _error(error) from error
        cfdi = datos["cfdi"]
        exportacion.verificar_limite(len(cfdi))
        zona = exportacion.zona_horaria(datos.get("huso"))
        columnas = [
            {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha", "ancho": 12},
            {"clave": "emisor", "etiqueta": "Emisor", "tipo": "texto", "ancho": 34},
            {"clave": "rfc_emisor", "etiqueta": "RFC emisor", "tipo": "texto", "ancho": 16},
            {"clave": "lado", "etiqueta": "Lado", "tipo": "texto", "ancho": 12},
            {"clave": "uuid", "etiqueta": "UUID", "tipo": "texto", "ancho": 38},
            {"clave": "total", "etiqueta": "Total", "tipo": "numero", "ancho": 15},
            {"clave": "moneda", "etiqueta": "Moneda", "tipo": "texto", "ancho": 9},
            {"clave": "estatus_sat", "etiqueta": "Estatus SAT", "tipo": "texto", "ancho": 34},
            {"clave": "etapa", "etiqueta": "Etapa actual", "tipo": "texto", "ancho": 20},
            {"clave": "estado", "etiqueta": "Estado en etapa", "tipo": "texto", "ancho": 18},
            {"clave": "ultimo_evento", "etiqueta": "Último evento", "tipo": "fecha_hora", "ancho": 18},
            {"clave": "atraso", "etiqueta": "Atraso (horas)", "tipo": "numero", "ancho": 14},
        ]
        filas: list[list] = []
        for f in cfdi:
            estatus_code = f.get("estatus_sat_visible") or "sin_consultar"
            estatus_label = facturas_totales.ETIQUETAS_ESTATUS_SAT.get(estatus_code, estatus_code)
            consulta = _fecha_hora_texto(f.get("sat_consultado_en"), zona)
            estatus_texto = (
                f"{estatus_label} · Consulta {consulta}" if consulta else f"{estatus_label} · Sin consulta al SAT"
            )
            if etapa_paso:
                estado_texto = (
                    f.get("estado_paso_etiqueta")
                    if f.get("estado_paso")
                    else "Sin registro en la etapa"
                ) or "Sin registro en la etapa"
                ultimo_evento = f.get("ultimo_evento_paso_en")
            else:
                estado_texto = f.get("estado_etiqueta") or f.get("estado_etapa") or ""
                ultimo_evento = f.get("ultimo_evento_en")
            horas = f.get("horas_atraso")
            atraso_decimal = (
                Decimal(str(horas)).quantize(Decimal("0.01")) if horas is not None else None
            )
            filas.append([
                exportacion.fecha_de_iso(f.get("fecha")),
                f.get("nombre_emisor") or "",
                f.get("rfc_emisor") or "",
                f.get("lado_etiqueta") or "",
                f.get("uuid_cfdi") or "",
                exportacion.importe_decimal(f.get("total")) or None,
                f.get("moneda") or "",
                estatus_texto,
                f.get("etapa_nombre") or f.get("etapa_actual") or "",
                str(estado_texto),
                exportacion.fecha_hora_local(ultimo_evento, zona),
                atraso_decimal,
            ])
        totales = datos["totales"]
        filas_totales: list[list] = [
            ["CFDI filtrados", int(totales.get("cfdi") or 0)],
            ["Con alerta", int(totales.get("con_alerta") or 0)],
            ["Con error", int(totales.get("con_error") or 0)],
            ["Atrasadas", int(totales.get("atrasadas") or 0)],
        ]
        for etapa_clave in paneles_monitoreo.ETAPAS:
            filas_totales.append([
                f"Etapa actual · {paneles_monitoreo.NOMBRES_ETAPA.get(etapa_clave, etapa_clave)}",
                int((totales.get("por_etapa") or {}).get(etapa_clave, 0)),
            ])
        _totales_grupos_para_xlsx(totales, filas_totales)
        for clave, etiqueta in facturas_totales.ETIQUETAS_ESTATUS_SAT.items():
            filas_totales.append([
                f"Estatus SAT · {etiqueta}",
                int((totales.get("por_estatus_sat") or {}).get(clave, 0)),
            ])
        periodo = exportacion.periodo_exportacion(anio, mes)
        respuesta = exportacion.respuesta_xlsx(
            hoja="monitoreo_cfdi",
            periodo=periodo,
            nombre_hoja="CFDI monitoreados",
            columnas=columnas,
            filas=filas,
            totales=filas_totales,
        )
        filtros_log: dict = {
            "etapa": etapa, "etapa_paso": etapa_paso, "estado": estado,
            "texto": texto, "anio": anio, "mes": mes, "moneda": moneda,
            "solo_atrasadas": bool(solo_atrasadas), "orden": (datos.get("orden") or {}).get("clave"),
            "direccion": (datos.get("orden") or {}).get("direccion"), "huso": datos.get("huso"),
        }
        for clave, valor in filtros_columna.items():
            if valor is not None and str(valor).strip():
                filtros_log[f"col_{clave}"] = valor
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "exportacion_excel",
                {
                    "hoja": "monitoreo_cfdi",
                    "periodo": periodo,
                    "filtros": exportacion.sanear_filtros(filtros_log),
                    "filas": len(filas),
                    "formato": "xlsx",
                },
            )
        return respuesta

    @router.get("/monitoreo/etapas/exportacion")
    def exportar_monitoreo_etapas(
        request: Request,
        q: str | None = Query(default=None, max_length=200),
        orden_clave: str | None = Query(default=None, max_length=40),
        orden_direccion: str = Query(default="asc", max_length=4),
        sesion: dict = Depends(sesion_actual),
    ):
        exportacion.exigir_exportacion(sesion)
        direccion = (orden_direccion or "asc").strip().lower()
        if direccion not in ("asc", "desc"):
            raise HTTPException(status_code=422, detail="La dirección debe ser asc o desc.")

        def valor_mas_atrasada(f: dict) -> str:
            m = f.get("mas_atrasada")
            if not m:
                return "Sin pendientes"
            return f"{_horas_texto(m.get('horas'))} · {m.get('nombre_emisor') or str(m.get('uuid_cfdi') or '')[:8]}"

        def filtro_mas_atrasada(f: dict) -> str:
            m = f.get("mas_atrasada")
            if not m:
                return "Sin pendientes"
            return f"{_horas_texto(m.get('horas'))} {m.get('nombre_emisor') or ''} {m.get('rfc_emisor') or ''}"

        specs = [
            {"clave": "nombre", "etiqueta": "Etapa", "tipo": "texto",
             "valor": lambda f: f.get("nombre") or ""},
            {"clave": "en_espera", "etiqueta": "En espera", "tipo": "numero",
             "valor": lambda f: "" if f.get("en_espera") is None else str(f.get("en_espera"))},
            {"clave": "en_proceso", "etiqueta": "En proceso", "tipo": "numero",
             "valor": lambda f: "" if f.get("en_proceso") is None else str(f.get("en_proceso"))},
            {"clave": "terminadas", "etiqueta": "Terminadas", "tipo": "numero",
             "valor": lambda f: "" if f.get("terminadas") is None else str(f.get("terminadas"))},
            {"clave": "con_alerta", "etiqueta": "Con alerta", "tipo": "numero",
             "valor": lambda f: "" if f.get("con_alerta") is None else str(f.get("con_alerta"))},
            {"clave": "con_error", "etiqueta": "Con error", "tipo": "numero",
             "valor": lambda f: "" if f.get("con_error") is None else str(f.get("con_error"))},
            {"clave": "tiempo_promedio_seg", "etiqueta": "Promedio", "tipo": "numero",
             "valor": lambda f: _duracion_texto(f.get("tiempo_promedio_seg")),
             "ordenar": lambda f: f.get("tiempo_promedio_seg")},
            {"clave": "mas_atrasada", "etiqueta": "Más atrasada", "tipo": "numero",
             "valor": valor_mas_atrasada, "filtrar": filtro_mas_atrasada,
             "ordenar": lambda f: (f.get("mas_atrasada") or {}).get("horas")},
        ]
        claves_validas = {col["clave"] for col in specs}
        if orden_clave and orden_clave.strip() and orden_clave.strip() not in claves_validas:
            raise HTTPException(status_code=422, detail="La columna de orden no es válida.")
        filtros_entrada: dict[str, str] = {}
        for clave, valor in request.query_params.items():
            if not clave.startswith("col_"):
                continue
            columna = clave[4:]
            if columna not in claves_validas or not str(valor).strip():
                continue
            if len(str(valor)) > 200:
                raise HTTPException(status_code=422, detail="El filtro de la columna es demasiado largo.")
            filtros_entrada[columna] = str(valor)
        with conexion(sesion["tenant_id"]) as con:
            datos = paneles_monitoreo.monitoreo(con, sesion["tenant_id"], "auditoria")
        etapas = datos.get("etapas") or []
        visibles = exportacion.filtrar_y_ordenar_hoja(
            etapas,
            specs,
            busqueda=q or "",
            filtros=filtros_entrada,
            orden=(orden_clave or "").strip() or None,
            direccion=direccion,
        )
        exportacion.verificar_limite(len(visibles))
        columnas = [
            {"clave": "nombre", "etiqueta": "Etapa", "tipo": "texto", "ancho": 24},
            {"clave": "en_espera", "etiqueta": "En espera", "tipo": "entero", "ancho": 12},
            {"clave": "en_proceso", "etiqueta": "En proceso", "tipo": "entero", "ancho": 12},
            {"clave": "terminadas", "etiqueta": "Terminadas", "tipo": "entero", "ancho": 12},
            {"clave": "con_alerta", "etiqueta": "Con alerta", "tipo": "entero", "ancho": 12},
            {"clave": "con_error", "etiqueta": "Con error", "tipo": "entero", "ancho": 12},
            {"clave": "promedio", "etiqueta": "Promedio", "tipo": "texto", "ancho": 14},
            {"clave": "mas_atrasada", "etiqueta": "Más atrasada", "tipo": "texto", "ancho": 36},
        ]
        filas = [
            [
                f.get("nombre") or "",
                f.get("en_espera"),
                f.get("en_proceso"),
                f.get("terminadas"),
                f.get("con_alerta"),
                f.get("con_error"),
                _duracion_texto(f.get("tiempo_promedio_seg")),
                valor_mas_atrasada(f),
            ]
            for f in visibles
        ]
        resumen = datos.get("resumen") or {}
        filas_totales = [
            ["CFDI monitoreadas", int(resumen.get("total_facturas") or 0)],
            ["Pendientes (sin dictamen)", int(resumen.get("en_proceso") or 0)],
            ["Terminadas", int(resumen.get("terminadas") or 0)],
            ["Con alerta", int(resumen.get("con_alerta") or 0)],
            ["Con error", int(resumen.get("con_error") or 0)],
            ["Trabajos en cola", int(resumen.get("trabajos_pendientes") or 0)],
            ["Trabajos procesando", int(resumen.get("trabajos_procesando") or 0)],
        ]
        respuesta = exportacion.respuesta_xlsx(
            hoja="monitoreo_etapas",
            periodo="todos",
            nombre_hoja="Etapas del flujo",
            columnas=columnas,
            filas=filas,
            totales=filas_totales,
        )
        filtros_log: dict = {
            "hoja": "etapas", "q": q, "orden_clave": (orden_clave or "").strip() or None,
            "orden_direccion": direccion,
        }
        for columna, valor in filtros_entrada.items():
            filtros_log[f"col_{columna}"] = valor
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "exportacion_excel",
                {
                    "hoja": "monitoreo_etapas",
                    "periodo": "todos",
                    "filtros": exportacion.sanear_filtros(filtros_log),
                    "filas": len(visibles),
                    "formato": "xlsx",
                },
            )
        return respuesta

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
