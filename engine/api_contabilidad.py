"""Endpoints de M8: catálogo, reglas, cola de dudas, resultados, exportación y alertas."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

import alertas
import cola_contable
import contabilidad
import resultados


class CuentaEntrada(BaseModel):
    codigo: str = Field(min_length=1, max_length=20)
    nombre: str = Field(min_length=1, max_length=120)
    tipo: str = Field(min_length=1, max_length=10)
    deducible: bool = True
    contexto: str | None = Field(default=None, max_length=30)
    presupuesto_mensual: Decimal | None = None
    activa: bool = True


class CuentaEdicion(BaseModel):
    codigo: str | None = Field(default=None, max_length=20)
    nombre: str | None = Field(default=None, max_length=120)
    tipo: str | None = Field(default=None, max_length=10)
    deducible: bool | None = None
    contexto: str | None = Field(default=None, max_length=30)
    presupuesto_mensual: Decimal | None = None
    activa: bool | None = None


class ReglaEntrada(BaseModel):
    ambito: str = Field(min_length=1, max_length=20)
    tipo: str = Field(min_length=1, max_length=30)
    patron: str = Field(min_length=1, max_length=120)
    cuenta_id: str = Field(min_length=1, max_length=64)
    prioridad: int = 100
    activa: bool = True
    nota: str = Field(default="", max_length=300)


class ReglaEdicion(BaseModel):
    ambito: str | None = Field(default=None, max_length=20)
    tipo: str | None = Field(default=None, max_length=30)
    patron: str | None = Field(default=None, max_length=120)
    cuenta_id: str | None = Field(default=None, max_length=64)
    prioridad: int | None = None
    activa: bool | None = None
    nota: str | None = Field(default=None, max_length=300)


class ParametrosEntrada(BaseModel):
    hora_inicio: str | None = Field(default=None, max_length=8)
    hora_fin: str | None = Field(default=None, max_length=8)
    dias_laborales: list[int] | None = None
    factor_atipico: Decimal | None = None
    meses_historial: int | None = None
    minimo_facturas_historial: int | None = None


class VigilanciaEntrada(BaseModel):
    rfc: str = Field(min_length=1, max_length=20)
    motivo: str = Field(min_length=1, max_length=300)
    fuente: str = Field(default="", max_length=200)


class ResponderEntrada(BaseModel):
    cuenta_id: str | None = Field(default=None, max_length=64)
    justificacion: str = Field(default="", max_length=500)
    recordar: bool = False
    regla: dict | None = None
    unidad: str | None = Field(default=None, max_length=120)
    placas: str | None = Field(default=None, max_length=30)
    uso: str | None = Field(default=None, max_length=200)
    responsable: str | None = Field(default=None, max_length=120)
    nota: str | None = Field(default=None, max_length=500)


class ClasificacionEntrada(BaseModel):
    factura_uuid: str = Field(min_length=1, max_length=64)
    item_clave: str = Field(min_length=1, max_length=40)
    cuenta_id: str = Field(min_length=1, max_length=64)
    justificacion: str = Field(default="", max_length=500)
    recordar: bool = False
    regla: dict | None = None


def _cortar(error: contabilidad.ErrorContabilidad) -> HTTPException:
    if isinstance(error, contabilidad.NoEncontrado):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, contabilidad.ConflictoContable):
        return HTTPException(status_code=409, detail=str(error))
    return HTTPException(status_code=400, detail=str(error))


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/contabilidad")

    def _exigir_edicion(sesion: dict, mensaje: str) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail=mensaje)

    # --- catálogo de cuentas -------------------------------------------------
    @router.get("/cuentas")
    def listar_cuentas(sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"cuentas": contabilidad.listar_cuentas(con)}

    @router.post("/cuentas", status_code=201)
    def crear_cuenta(entrada: CuentaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican el catálogo de cuentas.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                cuenta = contabilidad.crear_cuenta(con, sesion["tenant_id"], entrada.model_dump())
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_cuenta_creada",
                    {"cuenta_id": cuenta["id"], "codigo": cuenta["codigo"], "tipo": cuenta["tipo"], "nombre": cuenta["nombre"]},
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"cuenta": cuenta}

    @router.post("/cuentas/iniciales")
    def cargar_catalogo_inicial(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican el catálogo de cuentas.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = contabilidad.crear_catalogo_inicial(con, sesion["tenant_id"])
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_catalogo_inicial",
                    {"creadas": len(resultado["creadas"]), "existentes": resultado["existentes"]},
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return resultado

    @router.put("/cuentas/{cuenta_id}")
    def actualizar_cuenta(cuenta_id: str, entrada: CuentaEdicion, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican el catálogo de cuentas.")
        cambios = entrada.model_dump(exclude_unset=True)
        if not cambios:
            raise HTTPException(status_code=400, detail="No se indicó ningún cambio para la cuenta.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                cuenta = contabilidad.actualizar_cuenta(con, cuenta_id, cambios)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_cuenta_editada",
                    {"cuenta_id": cuenta["id"], "codigo": cuenta["codigo"], "campos": sorted(cambios.keys())},
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"cuenta": cuenta}

    # --- reglas contables ----------------------------------------------------
    @router.get("/reglas")
    def listar_reglas(
        ambito: str | None = None,
        cuenta_id: str | None = None,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {"reglas": contabilidad.listar_reglas(con, ambito=ambito or None, cuenta_id=cuenta_id or None)}
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    @router.post("/reglas", status_code=201)
    def crear_regla(entrada: ReglaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican las reglas contables.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                regla = contabilidad.crear_regla(con, sesion["tenant_id"], sesion["usuario_id"], entrada.model_dump())
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_regla_creada",
                    {
                        "regla_id": regla["id"], "ambito": regla["ambito"], "tipo": regla["tipo"],
                        "patron": regla["patron"], "cuenta_codigo": regla["cuenta_codigo"], "prioridad": regla["prioridad"],
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"regla": regla}

    @router.put("/reglas/{regla_id}")
    def actualizar_regla(regla_id: str, entrada: ReglaEdicion, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican las reglas contables.")
        cambios = entrada.model_dump(exclude_unset=True)
        if not cambios:
            raise HTTPException(status_code=400, detail="No se indicó ningún cambio para la regla.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                regla = contabilidad.actualizar_regla(con, regla_id, cambios)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_regla_editada",
                    {
                        "regla_id": regla["id"], "ambito": regla["ambito"], "tipo": regla["tipo"],
                        "patron": regla["patron"], "cuenta_codigo": regla["cuenta_codigo"],
                        "prioridad": regla["prioridad"], "activa": regla["activa"], "campos": sorted(cambios.keys()),
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"regla": regla}

    @router.delete("/reglas/{regla_id}")
    def eliminar_regla(regla_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican las reglas contables.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                regla = contabilidad.eliminar_regla(con, regla_id)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_regla_eliminada",
                    {
                        "regla_id": regla["id"], "ambito": regla["ambito"], "tipo": regla["tipo"],
                        "patron": regla["patron"], "cuenta_codigo": regla["cuenta_codigo"],
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"ok": True, "regla_eliminada": regla}

    # --- parámetros de alertas -----------------------------------------------
    @router.get("/parametros")
    def obtener_parametros(sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"parametros": contabilidad.obtener_parametros(con, sesion["tenant_id"])}

    @router.put("/parametros")
    def guardar_parametros(entrada: ParametrosEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican los parámetros de alertas.")
        cambios = entrada.model_dump(exclude_unset=True)
        if not cambios:
            raise HTTPException(status_code=400, detail="No se indicó ningún cambio para los parámetros.")
        # Un null explícito en un parámetro obligatorio se rechaza; no se borran los valores de alerta.
        if any(valor is None for valor in cambios.values()):
            raise HTTPException(status_code=400, detail="Los parámetros de alertas no pueden quedar vacíos.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                parametros = contabilidad.guardar_parametros(con, sesion["tenant_id"], sesion["usuario_id"], cambios)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_parametros_guardados",
                    {
                        "hora_inicio": parametros["hora_inicio"], "hora_fin": parametros["hora_fin"],
                        "dias_laborales": parametros["dias_laborales"], "factor_atipico": parametros["factor_atipico"],
                        "meses_historial": parametros["meses_historial"],
                        "minimo_facturas_historial": parametros["minimo_facturas_historial"],
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"parametros": parametros}

    # --- proveedores en vigilancia -------------------------------------------
    @router.get("/vigilancia")
    def listar_vigilancia(sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"proveedores": contabilidad.listar_vigilancia(con)}

    @router.post("/vigilancia", status_code=201)
    def agregar_vigilancia(entrada: VigilanciaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican la lista de vigilancia de proveedores.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                proveedor = contabilidad.agregar_vigilancia(con, sesion["tenant_id"], sesion["usuario_id"], entrada.model_dump())
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_vigilancia_agregada",
                    {"rfc": proveedor["rfc"], "motivo": proveedor["motivo"], "fuente": proveedor["fuente"]},
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"proveedor": proveedor}

    @router.delete("/vigilancia/{rfc}")
    def quitar_vigilancia(rfc: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican la lista de vigilancia de proveedores.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                proveedor = contabilidad.quitar_vigilancia(con, rfc)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_vigilancia_eliminada",
                    {"rfc": proveedor["rfc"], "motivo": proveedor["motivo"]},
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"ok": True, "proveedor_eliminado": proveedor}

    # --- cola de dudas y respuestas ------------------------------------------
    @router.post("/periodos/{anio}/{mes}/preparar")
    def preparar_periodo(anio: int, mes: int, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista preparan el periodo y responden la cola de dudas.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = cola_contable.preparar_periodo(con, sesion["tenant_id"], anio, mes)
                resumen = resultado["resumen"]
                if resumen["creadas"] or resumen["reabiertas"] or resumen["cerradas"]:
                    bitacora(
                        con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_periodo_preparado",
                        {
                            "anio": anio, "mes": mes, "resumen": resumen, "pendientes": resultado["pendientes"],
                            "cola_en_cero": resultado["cola_en_cero"],
                        },
                    )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return resultado

    @router.get("/preguntas")
    def listar_preguntas(
        estado: str = "abierta",
        tipo: str | None = None,
        anio: int | None = Query(default=None, ge=2000, le=2100),
        mes: int | None = Query(default=None, ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {"preguntas": cola_contable.listar_preguntas(con, estado=estado, tipo=tipo or None, anio=anio, mes=mes)}
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    @router.post("/preguntas/{pregunta_id}/responder")
    def responder_pregunta(pregunta_id: str, entrada: ResponderEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista responden la cola de dudas.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = cola_contable.responder_pregunta(
                    con, sesion["tenant_id"], sesion["usuario_id"], pregunta_id, entrada.model_dump()
                )
                pregunta = resultado["pregunta"]
                regla = resultado.get("regla")
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_pregunta_respondida",
                    {
                        "pregunta_id": pregunta["id"], "tipo": pregunta["tipo"], "clave": pregunta["clave"],
                        "cuenta_codigo": (pregunta.get("respuesta") or {}).get("cuenta_codigo"),
                        "recordar": (pregunta.get("respuesta") or {}).get("recordar"),
                        "regla_id": regla["id"] if regla else None,
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return resultado

    @router.put("/clasificaciones")
    def clasificar_manual(entrada: ClasificacionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista clasifican facturas manualmente.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = cola_contable.clasificar_manual(con, sesion["tenant_id"], sesion["usuario_id"], entrada.model_dump())
                regla = resultado.get("regla")
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_clasificacion_manual",
                    {
                        "factura_uuid": resultado["factura_uuid"], "item_clave": resultado["item_clave"],
                        "cuenta_codigo": resultado["clasificacion"].get("cuenta_codigo"),
                        "recordar": entrada.recordar, "regla_id": regla["id"] if regla else None,
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return resultado

    @router.delete("/clasificaciones")
    def eliminar_clasificacion(
        factura_uuid: str = Query(min_length=1, max_length=64),
        item_clave: str = Query(min_length=1, max_length=40),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista clasifican facturas manualmente.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = cola_contable.eliminar_clasificacion_manual(con, sesion["tenant_id"], factura_uuid, item_clave)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_clasificacion_eliminada",
                    {
                        "factura_uuid": resultado["factura_uuid"], "item_clave": resultado["item_clave"],
                        "cuenta_anterior_id": resultado["cuenta_anterior_id"],
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return resultado

    # --- estado de resultados, exportación y alertas -------------------------
    @router.get("/estado-resultados")
    def estado_resultados(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cola_contable.estado_resultados(con, sesion["tenant_id"], anio, mes)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    @router.get("/exportacion")
    def exportar(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        tipo: Literal["polizas", "balanza"] = "polizas",
        formato: Literal["csv", "json"] = "csv",
        sesion: dict = Depends(sesion_actual),
    ) -> Response:
        try:
            with conexion(sesion["tenant_id"]) as con:
                estado = cola_contable.estado_resultados(con, sesion["tenant_id"], anio, mes)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        if estado["pendientes"]["filas"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    "El periodo está incompleto: hay "
                    f"{len(estado['pendientes']['filas'])} renglón(es) pendiente(s) por "
                    f"{estado['pendientes']['importe']}. Las pólizas están incompletas, no se contabilizan "
                    "ni se exportan ni se cierran hasta responder las dudas."
                ),
            )
        if not estado["cuadre"]["cuadra"]:
            raise HTTPException(
                status_code=409,
                detail="El estado de resultados no cuadra contra las facturas; no se exportan pólizas ni balanza.",
            )
        if tipo == "polizas":
            filas = resultados.generar_polizas(estado)
            columnas = resultados.COLUMNAS_POLIZAS
            totales = resultados.totales_polizas(filas)
        else:
            filas = resultados.generar_balanza(estado)
            columnas = resultados.COLUMNAS_BALANZA
            totales = resultados.totales_balanza(filas)
        if formato == "csv":
            texto = resultados.filas_a_csv(filas, columnas)
            return Response(
                content=texto.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{tipo}_{anio}_{mes:02d}.csv"'},
            )
        return JSONResponse(content={
            "tipo": tipo,
            "periodo": estado["periodo"],
            "completo": estado["completo"],
            "polizas": estado["polizas"],
            "cola_en_cero": estado["estado_clasificacion"]["cola_en_cero"],
            "cuadre": estado["cuadre"],
            "columnas": columnas,
            "filas": filas,
            "totales": totales,
            "pendientes": {
                "importe": estado["pendientes"]["importe"],
                "filas": len(estado["pendientes"]["filas"]),
            },
        })

    @router.get("/alertas")
    def obtener_alertas(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return alertas.generar_alertas(con, sesion["tenant_id"], anio, mes)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    return router
