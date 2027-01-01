"""Endpoints de M8: catálogo, reglas, cola de dudas, resultados, exportación y alertas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

import alertas
import banco_puente
import cierre_mes
import cola_contable
import contabilidad
import contabilidad_base
import exportacion
import iva_contabilidad
import polizas_contables
import resultados
import resultados_hoja


class CuentaEntrada(BaseModel):
    codigo: str = Field(min_length=1, max_length=20)
    nombre: str = Field(min_length=1, max_length=120)
    tipo: str = Field(min_length=1, max_length=10)
    naturaleza: str | None = Field(default=None, max_length=20)
    deducible: bool = True
    contexto: str | None = Field(default=None, max_length=30)
    presupuesto_mensual: Decimal | None = None
    padre_id: str | None = Field(default=None, max_length=64)
    codigo_agrupador_sat: str | None = Field(default=None, max_length=20)
    es_agrupacion: bool = False
    activa: bool = True


class CuentaEdicion(BaseModel):
    codigo: str | None = Field(default=None, max_length=20)
    nombre: str | None = Field(default=None, max_length=120)
    tipo: str | None = Field(default=None, max_length=10)
    naturaleza: str | None = Field(default=None, max_length=20)
    deducible: bool | None = None
    contexto: str | None = Field(default=None, max_length=30)
    presupuesto_mensual: Decimal | None = None
    padre_id: str | None = Field(default=None, max_length=64)
    codigo_agrupador_sat: str | None = Field(default=None, max_length=20)
    es_agrupacion: bool | None = None
    activa: bool | None = None


class ConfiguracionContableEntrada(BaseModel):
    fecha_arranque: date
    motivo: str = Field(min_length=1, max_length=500)
    cuenta_transito_id: str | None = Field(default=None, max_length=64)


class TerceroEntrada(BaseModel):
    rfc: str = Field(min_length=1, max_length=20)
    nombre: str = Field(min_length=1, max_length=200)
    regimen_fiscal: str | None = Field(default=None, max_length=20)
    es_cliente: bool = False
    es_proveedor: bool = False
    es_otro: bool = False
    activo: bool = True


class TerceroEdicion(BaseModel):
    rfc: str | None = Field(default=None, max_length=20)
    nombre: str | None = Field(default=None, max_length=200)
    regimen_fiscal: str | None = Field(default=None, max_length=20)
    es_cliente: bool | None = None
    es_proveedor: bool | None = None
    es_otro: bool | None = None
    activo: bool | None = None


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
    decision: str | None = Field(default=None, max_length=30)
    motivo: str | None = Field(default=None, max_length=500)


class ContextoFacturaEntrada(BaseModel):
    unidad: str | None = Field(default=None, max_length=120)
    placas: str | None = Field(default=None, max_length=30)
    uso: str | None = Field(default=None, max_length=200)
    kilometraje: Decimal | None = None
    responsable: str | None = Field(default=None, max_length=120)
    nota: str | None = Field(default=None, max_length=500)
    tipo_contexto: str | None = Field(default=None, max_length=30)
    item_clave: str = Field(default="", max_length=40)


class ClasificacionEntrada(BaseModel):
    factura_uuid: str = Field(min_length=1, max_length=64)
    item_clave: str = Field(min_length=1, max_length=40)
    cuenta_id: str = Field(min_length=1, max_length=64)
    justificacion: str = Field(default="", max_length=500)
    recordar: bool = False
    regla: dict | None = None


class CerrarEntrada(BaseModel):
    sin_iva: bool = False
    confirmar_sin_iva: bool = False
    confirmar: bool = False
    motivo_sin_iva: str = Field(default="", max_length=500)


class ReabrirEntrada(BaseModel):
    motivo: str = Field(min_length=1, max_length=500)


class RegistroCsvBancoEntrada(BaseModel):
    anio: int = Field(ge=2000, le=2100)
    mes: int = Field(ge=1, le=12)
    filas: int = Field(ge=0, le=500000)
    columnas: int = Field(ge=0, le=100)
    estado: Literal["todos", "conciliado", "sin_conciliar"] = "todos"
    moneda: str = Field(default="todas", pattern=r"^(todas|[A-Z]{3})$")
    con_busqueda: bool = False


class PolizaLineaEntrada(BaseModel):
    cuenta_id: str = Field(min_length=1, max_length=64)
    tercero_id: str | None = Field(default=None, max_length=64)
    debe: Decimal | None = None
    haber: Decimal | None = None
    descripcion: str = Field(default="", max_length=300)
    origen_clave: str | None = Field(default=None, max_length=240)
    bloque_iva: str | None = Field(default=None, max_length=40)
    documento_ref: str | None = Field(default=None, max_length=240)
    metadata: dict | None = None


class PolizaManualEntrada(BaseModel):
    fecha: date
    concepto: str = Field(min_length=1, max_length=500)
    motivo: str | None = Field(default=None, max_length=500)
    lineas: list[PolizaLineaEntrada] = Field(min_length=1, max_length=200)


class ReversaPolizaEntrada(BaseModel):
    motivo: str = Field(min_length=1, max_length=500)
    fecha: date | None = None


class AnularPolizaEntrada(BaseModel):
    motivo: str = Field(min_length=1, max_length=500)


class ConfirmacionPueEntrada(BaseModel):
    factura_uuid: str = Field(min_length=1, max_length=64)
    anio: int | None = Field(default=None, ge=2000, le=2100)
    mes: int | None = Field(default=None, ge=1, le=12)
    direccion: Literal["cobro", "pago"] | None = None
    importe: Decimal | None = None
    motivo: str = Field(min_length=1, max_length=500)


def _error_cierre(error: cierre_mes.ErrorCierre) -> JSONResponse:
    if isinstance(error, cierre_mes.NoEncontradoCierre):
        codigo_http = 404
    elif isinstance(error, cierre_mes.ConflictoCierre):
        codigo_http = 409
    else:
        codigo_http = 400
    contenido = {
        "detail": str(error),
        "motivo": str(error),
        "codigo": getattr(error, "codigo", "error_cierre"),
    }
    if isinstance(error, cierre_mes.ConflictoCierre):
        contenido.update(error.detalles)
    return JSONResponse(status_code=codigo_http, content=contenido)


def _cortar(error: contabilidad.ErrorContabilidad) -> HTTPException:
    if isinstance(error, contabilidad.NoEncontrado):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, contabilidad.ConflictoContable):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, contabilidad.AlmacenSinRespuesta):
        return HTTPException(status_code=503, detail=str(error))
    return HTTPException(status_code=400, detail=str(error))


def _es_error_serializacion(error: BaseException) -> bool:
    """SerializationFailure de PostgreSQL (SQLSTATE 40001) u homólogo de prueba."""
    return getattr(error, "sqlstate", None) == "40001" or type(error).__name__ == "SerializationFailure"


def _conflicto_concurrente() -> JSONResponse:
    return _error_cierre(
        cierre_mes.ConflictoCierre(
            "Otro proceso está cerrando o reabriendo este periodo; vuelve a intentar en unos segundos.",
            codigo="cierre_concurrente",
        )
    )


def _conexion_auditoria(conexion, tenant_id) -> tuple[str, str] | None:
    """Devuelve URL y token descifrado de Auditoría si el puente está configurado."""
    from boveda import descifrar_secreto

    with conexion(tenant_id) as con:
        fila = con.execute(
            "SELECT url, token_cifrado, activo FROM puente_conexiones WHERE servicio_remoto = 'auditoria'"
        ).fetchone()
        if not fila or not fila["activo"]:
            return None
        url = str(fila["url"])
        try:
            token = descifrar_secreto(fila["token_cifrado"])
        except Exception as error:  # noqa: BLE001
            raise cierre_mes.ConflictoCierre(
                "No se pudo leer el token de enlace con Auditoría para verificar la segunda revisión.",
                codigo="segunda_revision_no_disponible",
            ) from error
        return url, token


def _liberar_constancia_silencioso(url: str | None, token: str | None, constancia_id: str | None) -> None:
    if not (url and token and constancia_id):
        return
    import logging

    import puente

    try:
        puente.resolver_constancia_cierre(url, token, constancia_id, "liberar")
    except Exception as error:  # noqa: BLE001 - se libera sola al vencer
        logging.getLogger(__name__).warning("No se pudo liberar la constancia de cierre: %s", type(error).__name__)


def _avisar_cierre_silencioso(url: str | None, token: str | None, anio: int, mes: int, estado: str, version=None) -> None:
    if not (url and token):
        return
    import logging

    import puente

    try:
        puente.enviar_aviso_cierre(url, token, anio, mes, estado, version)
    except Exception as error:  # noqa: BLE001 - la consulta viva sigue funcionando si hay enlace inverso
        logging.getLogger(__name__).warning("No se pudo avisar el cierre a Auditoría: %s", type(error).__name__)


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

    # --- configuración contable y terceros (H7-F1.5) --------------------------
    def _estado_tercero_bitacora(tercero: dict) -> dict:
        return {
            "es_cliente": bool(tercero["es_cliente"]),
            "es_proveedor": bool(tercero["es_proveedor"]),
            "es_otro": bool(tercero["es_otro"]),
            "es_generico": bool(tercero["es_generico"]),
            "activo": bool(tercero["activo"]),
        }

    @router.get("/configuracion")
    def obtener_configuracion(sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"configuracion": contabilidad_base.obtener_configuracion(con, sesion["tenant_id"])}

    @router.put("/configuracion")
    def guardar_configuracion(entrada: ConfiguracionContableEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista fijan la configuración contable.")
        datos = entrada.model_dump(exclude_unset=True)
        datos["fecha_arranque"] = entrada.fecha_arranque.isoformat()
        try:
            with conexion(
                sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]
            ) as con:
                anterior = contabilidad_base.obtener_configuracion(con, sesion["tenant_id"])
                configuracion = contabilidad_base.guardar_configuracion(
                    con, sesion["tenant_id"], sesion["usuario_id"], datos
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_configuracion_guardada",
                    {
                        "fecha_arranque_anterior": anterior["fecha_arranque"] if anterior else None,
                        "fecha_arranque": configuracion["fecha_arranque"],
                        "cuenta_transito_anterior": anterior["cuenta_transito_id"] if anterior else None,
                        "cuenta_transito_id": configuracion["cuenta_transito_id"],
                        "motivo": datos["motivo"],
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"configuracion": configuracion}

    @router.get("/terceros")
    def listar_terceros(
        solo_activos: bool = False,
        pagina: int = Query(1, ge=1),
        limite: int = Query(100, ge=1, le=500),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return contabilidad_base.listar_terceros(
                    con, solo_activos=solo_activos, pagina=pagina, limite=limite
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    @router.post("/terceros", status_code=201)
    def crear_tercero(entrada: TerceroEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican los terceros.")
        cambios = entrada.model_dump()
        try:
            with conexion(
                sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]
            ) as con:
                tercero = contabilidad_base.crear_tercero(con, sesion["tenant_id"], cambios)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_tercero_creado",
                    {
                        "tercero_id": tercero["id"],
                        "campos": sorted(cambios.keys()),
                        "antes": None,
                        "despues": _estado_tercero_bitacora(tercero),
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"tercero": tercero}

    @router.put("/terceros/{tercero_id}")
    def actualizar_tercero(
        tercero_id: str, entrada: TerceroEdicion, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican los terceros.")
        cambios = entrada.model_dump(exclude_unset=True)
        if not cambios:
            raise HTTPException(status_code=400, detail="No se indicó ningún cambio para el tercero.")
        try:
            with conexion(
                sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]
            ) as con:
                anterior = contabilidad_base.obtener_tercero(con, tercero_id)
                tercero = contabilidad_base.actualizar_tercero(con, tercero_id, cambios)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_tercero_editado",
                    {
                        "tercero_id": tercero["id"],
                        "campos": sorted(cambios.keys()),
                        "antes": _estado_tercero_bitacora(anterior),
                        "despues": _estado_tercero_bitacora(tercero),
                    },
                )
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        return {"tercero": tercero}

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

    @router.get("/contextos-gastos")
    def listar_contextos_gastos(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cola_contable.listar_contextos_facturas(con, sesion["tenant_id"], anio, mes)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    @router.put("/contextos-gastos/{factura_uuid}")
    def guardar_contexto_gasto(
        factura_uuid: str,
        entrada: ContextoFacturaEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista registran el contexto por factura.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = cola_contable.guardar_contexto_factura(
                    con, sesion["tenant_id"], sesion["usuario_id"], factura_uuid, entrada.model_dump()
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_contexto_factura_guardado",
                    {
                        "factura_uuid": resultado["factura_uuid"],
                        "unidad": resultado["contexto"]["unidad"],
                        "placas": resultado["contexto"]["placas"],
                        "tipo_contexto": resultado["contexto"]["tipo_contexto"],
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
                detalle_bitacora = {
                    "pregunta_id": pregunta["id"], "tipo": pregunta["tipo"], "clave": pregunta["clave"],
                    "cuenta_codigo": (pregunta.get("respuesta") or {}).get("cuenta_codigo"),
                    "recordar": (pregunta.get("respuesta") or {}).get("recordar"),
                    "regla_id": regla["id"] if regla else None,
                }
                if pregunta["tipo"] == "duplicado":
                    respuesta_dup = pregunta.get("respuesta") or {}
                    detalle_bitacora["decision"] = respuesta_dup.get("decision")
                    detalle_bitacora["motivo"] = respuesta_dup.get("motivo")
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_pregunta_respondida",
                    detalle_bitacora,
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
                return cola_contable.estado_resultados(
                    con, sesion["tenant_id"], anio, mes, conexion=conexion
                )
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    # --- cierre de mes: foto inmutable y versionada --------------------------
    @router.post("/periodos/{anio}/{mes}/cerrar")
    def cerrar_periodo(
        anio: int,
        mes: int,
        entrada: CerrarEntrada | None = None,
        sesion: dict = Depends(sesion_actual),
    ):
        _exigir_edicion(sesion, "Solo administrador o fiscalista cierran el mes.")
        datos = entrada or CerrarEntrada()
        sin_iva = bool(datos.sin_iva or datos.confirmar_sin_iva or datos.confirmar)
        import puente

        url_aud = token_aud = None
        constancia_id = None
        revision_param = None
        try:
            anio_ok, mes_ok = cierre_mes.validar_periodo(anio, mes)
            # El Libro se pide fuera de la transacción: sin candados abiertos ni
            # bloqueo de otras empresas mientras Auditoría responde.
            libro_iva, fallo_libro = cierre_mes.traer_libro_cierre(
                conexion, sesion["tenant_id"], anio_ok, mes_ok
            )
            if sin_iva:
                if libro_iva is not None:
                    raise cierre_mes.ConflictoCierre(
                        "El Libro de IVA de Auditoría está vigente y disponible para este periodo; "
                        "no se omite el IVA en silencio. Vuelve a cerrar sin marcar el cierre sin IVA.",
                        codigo="iva_disponible",
                    )
            # La segunda revisión no se toma de una copia local: con puente
            # configurado se pide a Auditoría una constancia viva. Aplica también
            # cuando el cierre es sin IVA (no hay atajo para la segunda revisión).
            remoto = _conexion_auditoria(conexion, sesion["tenant_id"])
            if remoto:
                url_aud, token_aud = remoto
                try:
                    respuesta = puente.solicitar_constancia_cierre(url_aud, token_aud, anio_ok, mes_ok)
                except Exception as error:  # noqa: BLE001
                    raise cierre_mes.ConflictoCierre(
                        "No se pudo obtener de Auditoría la constancia viva de segunda revisión "
                        f"({str(error)[:200]}). No se cierra sin verificar que todas las facturas estén corroboradas.",
                        codigo="segunda_revision_no_disponible",
                    ) from error
                if not respuesta.get("otorgada"):
                    resumen = respuesta.get("resumen") or {}
                    raise cierre_mes.ConflictoCierre(
                        respuesta.get("mensaje") or "Faltan segundas revisiones por confirmar.",
                        codigo=respuesta.get("codigo") or "segunda_revision_faltante",
                        detalles=resumen,
                    )
                constancia = respuesta.get("constancia") or {}
                constancia_id = constancia.get("id")
                resumen = constancia.get("resumen") or {}
                revision_param = {
                    "generado_en": constancia.get("generado_en"),
                    "expira_en": constancia.get("expira_en"),
                    "constancia_id": constancia_id,
                    "resumen": resumen,
                }
                cierre_mes._constancia_fresca(revision_param)
            with conexion(
                sesion["tenant_id"],
                aislamiento="SERIALIZABLE",
                bloqueo_sesion=cierre_mes.clave_bloqueo_cierre(sesion["tenant_id"], anio_ok, mes_ok),
            ) as con:
                cierre = cierre_mes.cerrar_periodo(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    anio_ok,
                    mes_ok,
                    libro_iva=libro_iva,
                    fallo_libro=fallo_libro,
                    sin_iva=sin_iva,
                    motivo_sin_iva=datos.motivo_sin_iva,
                    segunda_revision=revision_param,
                )
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "contabilidad_periodo_cerrado",
                    {
                        "anio": anio_ok,
                        "mes": mes_ok,
                        "version": cierre["version"],
                        "hash": cierre["hash"],
                        "iva_incluido": cierre["iva_incluido"],
                        "motivo_sin_iva": cierre.get("motivo_sin_iva"),
                        "segunda_revision_constancia_id": constancia_id,
                    },
                )
                if constancia_id and url_aud and token_aud:
                    try:
                        puente.resolver_constancia_cierre(url_aud, token_aud, constancia_id, "verificar")
                    except Exception as error:  # noqa: BLE001 - se revalida justo antes de confirmar
                        raise cierre_mes.ConflictoCierre(
                            "La constancia de segunda revisión ya no está vigente o hay complementos "
                            f"pendientes de reauditoría; no se cerró el periodo. ({str(error)[:300]})",
                            codigo="constancia_no_vigente",
                        ) from error
        except cierre_mes.ErrorCierre as error:
            _liberar_constancia_silencioso(url_aud, token_aud, constancia_id)
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            _liberar_constancia_silencioso(url_aud, token_aud, constancia_id)
            raise _cortar(error) from error
        except Exception as error:  # noqa: BLE001 - mensaje controlado, sin foto a medias
            _liberar_constancia_silencioso(url_aud, token_aud, constancia_id)
            if _es_error_serializacion(error):
                return _conflicto_concurrente()
            import logging

            logging.getLogger(__name__).exception("Error interno al cerrar el periodo %04d-%02d", anio, mes)
            return JSONResponse(
                status_code=500,
                content={
                    "detail": (
                        "No se pudo completar el cierre del periodo por un error interno; "
                        "no se guardó ninguna foto ni se cambió el estado del mes. Intenta de nuevo."
                    ),
                    "codigo": "error_cierre_interno",
                },
            )
        if constancia_id and url_aud and token_aud:
            try:
                puente.resolver_constancia_cierre(url_aud, token_aud, constancia_id, "usar")
            except Exception:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning("La constancia de cierre no se pudo marcar como usada; vence sola.")
            _avisar_cierre_silencioso(url_aud, token_aud, anio_ok, mes_ok, "cerrado", cierre.get("version"))
        return cierre

    @router.post("/periodos/{anio}/{mes}/reabrir")
    def reabrir_periodo(
        anio: int,
        mes: int,
        entrada: ReabrirEntrada,
        sesion: dict = Depends(sesion_actual),
    ):
        _exigir_edicion(sesion, "Solo administrador o fiscalista reabren el mes.")
        try:
            anio_ok, mes_ok = cierre_mes.validar_periodo(anio, mes)
            with conexion(
                sesion["tenant_id"],
                aislamiento="REPEATABLE READ",
                bloqueo_sesion=cierre_mes.clave_bloqueo_cierre(sesion["tenant_id"], anio_ok, mes_ok),
            ) as con:
                resultado = cierre_mes.reabrir_periodo(
                    con, sesion["tenant_id"], sesion["usuario_id"], anio_ok, mes_ok, entrada.motivo
                )
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "contabilidad_periodo_reabierto",
                    {
                        "anio": anio_ok,
                        "mes": mes_ok,
                        "version_reabierta": resultado["version_reabierta"],
                        "motivo": resultado["motivo"],
                    },
                )
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        except Exception as error:  # noqa: BLE001 - la carrera se informa como 409
            if _es_error_serializacion(error):
                return _conflicto_concurrente()
            raise
        try:
            remoto = _conexion_auditoria(conexion, sesion["tenant_id"])
            if remoto:
                _avisar_cierre_silencioso(remoto[0], remoto[1], anio_ok, mes_ok, "abierto", None)
        except Exception:  # noqa: BLE001 - reabrir ya quedó confirmado
            pass
        return resultado

    @router.get("/periodos/{anio}/{mes}/cierre")
    def obtener_cierre_periodo(
        anio: int,
        mes: int,
        version: int | None = Query(default=None, ge=1),
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cierre_mes.obtener_cierre(con, sesion["tenant_id"], anio, mes, version, conexion=conexion)
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)

    @router.get("/cierres/{anio}/{mes}")
    def obtener_cierre(
        anio: int,
        mes: int,
        version: int | None = Query(default=None, ge=1),
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cierre_mes.obtener_cierre(con, sesion["tenant_id"], anio, mes, version, conexion=conexion)
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)

    @router.get("/cierres/{anio}/{mes}/versiones")
    def historial_cierres(
        anio: int,
        mes: int,
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cierre_mes.historial(con, sesion["tenant_id"], anio, mes)
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)

    @router.get("/cierres/{anio}/{mes}/versiones/{version}")
    def obtener_version_cierre(
        anio: int,
        mes: int,
        version: int,
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                return cierre_mes.obtener_cierre(con, sesion["tenant_id"], anio, mes, version, conexion=conexion)
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)

    @router.get("/cierres/{anio}/{mes}/diferencias")
    def diferencias_cierre(
        anio: int,
        mes: int,
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                activo = cierre_mes.foto_activa(con, sesion["tenant_id"], anio, mes)
                if not activo:
                    raise cierre_mes.ConflictoCierre(
                        f"El periodo {mes:02d}/{anio} está abierto; las diferencias solo aplican a un mes cerrado.",
                        codigo="periodo_abierto",
                    )
                dif = cierre_mes.diferencias(
                    con, sesion["tenant_id"], anio, mes, conexion=conexion, verificar_iva=True
                )
                cierre = activo["cierre"]
                return {
                    **dif,
                    "aviso_iva": dif["avisos_iva"][0] if dif["avisos_iva"] else None,
                    "usuario": cierre["usuario"],
                    "usuario_id": cierre.get("usuario_id"),
                    "fecha": cierre["fecha"],
                }
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)

    def _xlsx_polizas_o_balanza(tipo: str, filas: list[dict], totales: dict, anio: int, mes: int) -> Response:
        periodo = exportacion.periodo_exportacion(anio, mes)
        if tipo == "polizas":
            columnas = [
                {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha", "ancho": 12},
                {"clave": "cuenta", "etiqueta": "Cuenta", "tipo": "texto", "ancho": 36},
                {"clave": "tipo_cuenta", "etiqueta": "Tipo de cuenta", "tipo": "texto", "ancho": 14},
                {"clave": "tipo_cfdi", "etiqueta": "Tipo CFDI", "tipo": "texto", "ancho": 9},
                {"clave": "ambito", "etiqueta": "Ámbito", "tipo": "texto", "ancho": 10},
                {"clave": "factura_uuid", "etiqueta": "Factura (UUID)", "tipo": "texto", "ancho": 38},
                {"clave": "contraparte_rfc", "etiqueta": "RFC contraparte", "tipo": "texto", "ancho": 16},
                {"clave": "contraparte_nombre", "etiqueta": "Contraparte", "tipo": "texto", "ancho": 34},
                {"clave": "item_clave", "etiqueta": "Renglón", "tipo": "texto", "ancho": 14},
                {"clave": "clave_prod_serv", "etiqueta": "Clave SAT", "tipo": "texto", "ancho": 12},
                {"clave": "descripcion", "etiqueta": "Descripción", "tipo": "texto", "ancho": 40},
                {"clave": "debe", "etiqueta": "Debe", "tipo": "numero", "ancho": 14},
                {"clave": "haber", "etiqueta": "Haber", "tipo": "numero", "ancho": 14},
                {"clave": "origen_clasificacion", "etiqueta": "Origen", "tipo": "texto", "ancho": 14},
                {"clave": "regla", "etiqueta": "Regla", "tipo": "texto", "ancho": 32},
                {"clave": "justificacion", "etiqueta": "Justificación", "tipo": "texto", "ancho": 40},
                {"clave": "registrado_por", "etiqueta": "Clasificó", "tipo": "texto", "ancho": 26},
                {"clave": "registrado_en", "etiqueta": "Cuándo", "tipo": "fecha_hora", "ancho": 18},
            ]
            rows_xlsx = [
                [
                    exportacion.fecha_de_iso(f.get("fecha")),
                    f"{f.get('cuenta_codigo') or ''} {f.get('cuenta_nombre') or ''}".strip(),
                    f.get("tipo_cuenta") or "",
                    f.get("tipo_cfdi") or "",
                    f.get("ambito") or "",
                    f.get("factura_uuid") or "",
                    f.get("contraparte_rfc") or "",
                    f.get("contraparte_nombre") or "",
                    f.get("item_clave") or "",
                    f.get("clave_prod_serv") or "",
                    f.get("descripcion") or "",
                    exportacion.importe_decimal(f.get("debe")) or Decimal("0.00"),
                    exportacion.importe_decimal(f.get("haber")) or Decimal("0.00"),
                    f.get("origen_clasificacion") or "",
                    f.get("regla") or "",
                    f.get("justificacion") or "",
                    f.get("registrado_por") or "",
                    exportacion.fecha_hora_local(f.get("registrado_en"), None),
                ]
                for f in filas
            ]
            filas_totales = [
                ["Renglones", int(totales.get("filas") or 0)],
                ["Total Debe", exportacion.importe_decimal(totales.get("debe")) or Decimal("0.00")],
                ["Total Haber", exportacion.importe_decimal(totales.get("haber")) or Decimal("0.00")],
            ]
            nombre_hoja = "Pólizas"
        else:
            columnas = [
                {"clave": "cuenta", "etiqueta": "Cuenta", "tipo": "texto", "ancho": 36},
                {"clave": "tipo_cuenta", "etiqueta": "Tipo de cuenta", "tipo": "texto", "ancho": 14},
                {"clave": "debe", "etiqueta": "Debe", "tipo": "numero", "ancho": 14},
                {"clave": "haber", "etiqueta": "Haber", "tipo": "numero", "ancho": 14},
                {"clave": "saldo_deudor", "etiqueta": "Saldo deudor", "tipo": "numero", "ancho": 15},
                {"clave": "saldo_acreedor", "etiqueta": "Saldo acreedor", "tipo": "numero", "ancho": 15},
            ]
            rows_xlsx = [
                [
                    f"{f.get('cuenta_codigo') or ''} {f.get('cuenta_nombre') or ''}".strip(),
                    f.get("tipo_cuenta") or "",
                    exportacion.importe_decimal(f.get("debe")) or Decimal("0.00"),
                    exportacion.importe_decimal(f.get("haber")) or Decimal("0.00"),
                    exportacion.importe_decimal(f.get("saldo_deudor")) or Decimal("0.00"),
                    exportacion.importe_decimal(f.get("saldo_acreedor")) or Decimal("0.00"),
                ]
                for f in filas
            ]
            filas_totales = [
                ["Cuentas", int(totales.get("cuentas") or 0)],
                ["Total Debe", exportacion.importe_decimal(totales.get("debe")) or Decimal("0.00")],
                ["Total Haber", exportacion.importe_decimal(totales.get("haber")) or Decimal("0.00")],
                ["Total Saldo deudor", exportacion.importe_decimal(totales.get("saldo_deudor")) or Decimal("0.00")],
                ["Total Saldo acreedor", exportacion.importe_decimal(totales.get("saldo_acreedor")) or Decimal("0.00")],
            ]
            nombre_hoja = "Balanza"
        exportacion.verificar_limite(len(rows_xlsx))
        return exportacion.respuesta_xlsx(
            hoja=tipo,
            periodo=periodo,
            nombre_hoja=nombre_hoja,
            columnas=columnas,
            filas=rows_xlsx,
            totales=filas_totales,
        )

    @router.get("/exportacion")
    def exportar(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        tipo: Literal["polizas", "balanza"] = "polizas",
        formato: Literal["csv", "json", "xlsx"] = "csv",
        sesion: dict = Depends(sesion_actual),
    ) -> Response:
        if formato in ("csv", "xlsx"):
            exportacion.exigir_exportacion(sesion)
        campos_cierre: dict = {
            "cerrado": False,
            "version": None,
            "usuario": None,
            "fecha": None,
            "hash": None,
            "numero_diferencias": 0,
            "estado_cierre": "borrador",
            "borrador": True,
        }
        try:
            with conexion(sesion["tenant_id"]) as con:
                activo = cierre_mes.foto_activa(con, sesion["tenant_id"], anio, mes)
                if activo:
                    cierre = activo["cierre"]
                    foto = activo["foto"]
                    estado = foto["estado_resultados"]
                    if tipo == "polizas":
                        filas = foto["polizas"]
                        columnas = resultados.COLUMNAS_POLIZAS
                        totales = foto.get("polizas_totales") or resultados.totales_polizas(filas)
                    else:
                        filas = foto["balanza"]
                        columnas = resultados.COLUMNAS_BALANZA
                        totales = foto.get("balanza_totales") or resultados.totales_balanza(filas)
                    diferencias = cierre_mes.diferencias(
                        con, sesion["tenant_id"], anio, mes, conexion=conexion, verificar_iva=True
                    )
                    campos_cierre = cierre_mes.campos_cierre_publicos(
                        cierre,
                        diferencias=diferencias,
                        iva=foto.get("iva") or {},
                        hash_verificado=cierre_mes.verificar_hash_foto(cierre, foto),
                    )
                else:
                    estado = cola_contable.calcular_estado_resultados(
                        con, sesion["tenant_id"], anio, mes
                    )
                    # Borrador: las guardas van antes de generar filas para no
                    # exportar pólizas o balanza incompletas ni sin cuadre. Un
                    # mes con cierre activo no recalcula: sale de su foto.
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
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error
        periodo = exportacion.periodo_exportacion(anio, mes)
        if formato == "csv":
            texto = resultados.filas_a_csv(filas, columnas)
            respuesta = Response(
                content=texto.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{tipo}_{anio}_{mes:02d}.csv"'},
            )
            with conexion(sesion["tenant_id"]) as con:
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "exportacion_csv",
                    {
                        "hoja": tipo,
                        "periodo": periodo,
                        "filtros": {},
                        "filas": len(filas),
                        "formato": "csv",
                    },
                )
            return respuesta
        if formato == "xlsx":
            respuesta = _xlsx_polizas_o_balanza(tipo, filas, totales, anio, mes)
            with conexion(sesion["tenant_id"]) as con:
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "exportacion_excel",
                    {
                        "hoja": tipo,
                        "periodo": periodo,
                        "filtros": {},
                        "filas": len(filas),
                        "formato": "xlsx",
                    },
                )
            return respuesta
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
            **campos_cierre,
        })

    @router.get("/resultados/exportacion")
    def exportar_resultados(
        request: Request,
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        hoja: Literal["cuentas", "detalle"] = "cuentas",
        q: str | None = Query(default=None, max_length=200),
        orden_clave: str | None = Query(default=None, max_length=40),
        orden_direccion: str = Query(default="asc", max_length=4),
        sesion: dict = Depends(sesion_actual),
    ):
        exportacion.exigir_exportacion(sesion)
        direccion = (orden_direccion or "asc").strip().lower()
        if direccion not in ("asc", "desc"):
            raise HTTPException(status_code=422, detail="La dirección debe ser asc o desc.")
        specs = (
            resultados_hoja.COLUMNAS_FILTRO_CUENTAS
            if hoja == "cuentas"
            else resultados_hoja.COLUMNAS_FILTRO_DETALLE
        )
        claves_validas = {col["clave"] for col in specs}
        clave_orden = (orden_clave or "").strip() or None
        if clave_orden is not None and clave_orden not in claves_validas:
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
        try:
            with conexion(sesion["tenant_id"]) as con:
                estado = cola_contable.estado_resultados(
                    con, sesion["tenant_id"], anio, mes, conexion=conexion
                )
                filas_hoja = resultados_hoja.construir_filas(estado)
                originales = filas_hoja[hoja]
                visibles = exportacion.filtrar_y_ordenar_hoja(
                    originales,
                    specs,
                    busqueda=q or "",
                    filtros=filtros_entrada,
                    orden=clave_orden,
                    direccion=direccion,
                )
                exportacion.verificar_limite(len(visibles))
                if hoja == "cuentas":
                    columnas_xlsx = resultados_hoja.COLUMNAS_XLSX_CUENTAS
                    filas_xlsx = resultados_hoja.filas_xlsx_cuentas(visibles)
                    totales = resultados_hoja.totales_xlsx_cuentas(estado, originales, visibles)
                    nombre_hoja = "Estado de resultados"
                    hoja_log = "resultados_cuentas"
                else:
                    columnas_xlsx = resultados_hoja.COLUMNAS_XLSX_DETALLE
                    filas_xlsx = resultados_hoja.filas_xlsx_detalle(visibles)
                    totales = resultados_hoja.totales_xlsx_detalle(estado, originales, visibles)
                    nombre_hoja = "Detalle de resultados"
                    hoja_log = "resultados_detalle"
                periodo = exportacion.periodo_exportacion(anio, mes)
                respuesta = exportacion.respuesta_xlsx(
                    hoja=hoja_log,
                    periodo=periodo,
                    nombre_hoja=nombre_hoja,
                    columnas=columnas_xlsx,
                    filas=filas_xlsx,
                    totales=totales,
                )
                filtros_log: dict = {
                    "hoja": hoja,
                    "q": q,
                    "orden_clave": clave_orden,
                    "orden_direccion": direccion,
                }
                for columna, valor in filtros_entrada.items():
                    filtros_log[f"col_{columna}"] = valor
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "exportacion_excel",
                    {
                        "hoja": hoja_log,
                        "periodo": periodo,
                        "filtros": exportacion.sanear_filtros(filtros_log),
                        "filas": len(visibles),
                        "formato": "xlsx",
                    },
                )
                return respuesta
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    # --- Libro de IVA: un solo cálculo en Auditoría y copia aislada ----------
    @router.get("/iva/libro")
    def obtener_libro_iva(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                activo = cierre_mes.foto_activa(con, sesion["tenant_id"], anio, mes)
                if activo:
                    cierre = activo["cierre"]
                    foto = activo["foto"]
                    iva_info = foto.get("iva") or {}
                    if not iva_info.get("incluido", True) or not isinstance(foto.get("libro_iva"), dict):
                        raise cierre_mes.ConflictoCierre(
                            f"El cierre de {mes:02d}/{anio} no incluye IVA: {iva_info.get('etiqueta') or 'IVA no incluido'}. "
                            "La foto no guarda ceros ni una copia vieja como actual.",
                            codigo="iva_no_incluido",
                        )
                    libro = dict(foto["libro_iva"])
                    diferencias = cierre_mes.diferencias(
                        con, sesion["tenant_id"], anio, mes, conexion=conexion, verificar_iva=True
                    )
                    libro.update(
                        cierre_mes.campos_cierre_publicos(
                            cierre,
                            diferencias=diferencias,
                            iva=iva_info,
                            hash_verificado=cierre_mes.verificar_hash_foto(cierre, foto),
                        )
                    )
                    return libro
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        try:
            return iva_contabilidad.obtener_libro(conexion, sesion["tenant_id"], anio, mes)
        except iva_contabilidad.ErrorIvaContabilidad as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    # --- Conciliación bancaria: solo lectura desde Auditoría (sin copia) -----
    @router.get("/banco/conciliacion")
    def obtener_conciliacion_bancaria(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            return banco_puente.obtener_conciliacion(
                conexion, sesion["tenant_id"], anio, mes
            )
        except banco_puente.ErrorBancoContabilidad as error:
            motivo = str(error).strip() or "No disponible."
            return JSONResponse(
                status_code=503,
                content=banco_puente.respuesta_no_disponible(anio, mes, motivo),
            )
        except Exception as error:  # noqa: BLE001 - no se filtra detalle ni secretos
            import logging

            logging.getLogger(__name__).warning(
                "No se pudo obtener la conciliación bancaria: %s", type(error).__name__
            )
            return JSONResponse(
                status_code=503,
                content=banco_puente.respuesta_no_disponible(
                    anio, mes, "No se pudo consultar la conciliación bancaria en Auditoría."
                ),
            )

    @router.post("/banco/conciliacion/exportacion", status_code=201)
    def registrar_exportacion_csv_banco(
        entrada: RegistroCsvBancoEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        exportacion.exigir_exportacion(sesion)
        periodo = exportacion.periodo_exportacion(entrada.anio, entrada.mes)
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "exportacion_csv",
                {
                    "hoja": "banco_conciliacion",
                    "periodo": periodo,
                    "filtros": {
                        "estado": entrada.estado,
                        "moneda": entrada.moneda,
                        "buscar": "<omitido>" if entrada.con_busqueda else "",
                    },
                    "filas": int(entrada.filas),
                    "columnas": int(entrada.columnas),
                    "formato": "csv",
                },
            )
        return {"ok": True, "periodo": periodo, "filas": int(entrada.filas)}

    @router.get("/alertas")
    def obtener_alertas(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ):
        try:
            with conexion(sesion["tenant_id"]) as con:
                activo = cierre_mes.foto_activa(con, sesion["tenant_id"], anio, mes)
                if activo:
                    cierre = activo["cierre"]
                    foto = activo["foto"]
                    resultado_alertas = dict(foto.get("alertas") or {})
                    diferencias = cierre_mes.diferencias(
                        con, sesion["tenant_id"], anio, mes, conexion=conexion, verificar_iva=True
                    )
                    resultado_alertas.update(
                        cierre_mes.campos_cierre_publicos(
                            cierre,
                            diferencias=diferencias,
                            iva=foto.get("iva") or {},
                            hash_verificado=cierre_mes.verificar_hash_foto(cierre, foto),
                        )
                    )
                    return resultado_alertas
                return alertas.generar_alertas(con, sesion["tenant_id"], anio, mes)
        except cierre_mes.ErrorCierre as error:
            return _error_cierre(error)
        except contabilidad.ErrorContabilidad as error:
            raise _cortar(error) from error

    # --- H7-F2: pólizas de doble entrada, pagos y comparación con el Libro ----
    def _cortar_poliza(error: BaseException) -> HTTPException:
        if isinstance(error, contabilidad.ErrorContabilidad):
            return _cortar(error)
        if isinstance(error, psycopg.errors.CheckViolation):
            mensaje = getattr(error.diag, "message_primary", None) or "La póliza no cumple las reglas de integridad."
            return HTTPException(status_code=409, detail=mensaje)
        if isinstance(error, psycopg.errors.UniqueViolation):
            mensaje = getattr(error.diag, "message_primary", None) or "Ya existe una póliza activa para ese hecho."
            return HTTPException(status_code=409, detail=mensaje)
        if isinstance(error, psycopg.errors.InsufficientPrivilege):
            return HTTPException(status_code=403, detail="La operación requiere rol fiscalista o administrador.")
        if isinstance(error, psycopg.errors.ForeignKeyViolation):
            return HTTPException(status_code=400, detail="La póliza referencia una cuenta, tercero o documento inexistente.")
        return HTTPException(status_code=400, detail=str(error) or "No se pudo procesar la póliza.")

    @router.post("/polizas/catalogo")
    def cargar_catalogo_polizas(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista modifican el catálogo de cuentas.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                resultado = polizas_contables.crear_catalogo_polizas(con, sesion["tenant_id"])
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_catalogo_polizas",
                    {"creadas": [c["codigo"] for c in resultado["creadas"]], "existentes": resultado["existentes"]},
                )
                return resultado
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/periodos/{anio}/{mes}/polizas/generar")
    def generar_polizas_periodo(anio: int, mes: int, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista generan pólizas del periodo.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                resultado = polizas_contables.generar_polizas(con, sesion["tenant_id"], anio, mes)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_polizas_generadas",
                    {
                        "anio": anio, "mes": mes, "creadas": resultado["creadas"],
                        "existentes": resultado["existentes"],
                        "bloqueos": [b["codigo"] for b in resultado["bloqueos"]],
                    },
                )
                return resultado
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.get("/polizas")
    def listar_polizas_contables(
        anio: int | None = Query(default=None, ge=2000, le=2100),
        mes: int | None = Query(default=None, ge=1, le=12),
        estado: str | None = Query(default=None, max_length=20),
        tipo: str | None = Query(default=None, max_length=30),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if (anio is None) != (mes is None):
            raise HTTPException(status_code=400, detail="Indica año y mes juntos o ninguno.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {
                    "polizas": polizas_contables.listar_polizas(
                        con, anio=anio, mes=mes, estado=estado, tipo=tipo
                    )
                }
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.get("/polizas/bloqueos")
    def listar_bloqueos_polizas(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        estado: str = Query(default="abierto", max_length=20),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {"bloqueos": polizas_contables.listar_bloqueos(con, anio, mes, estado)}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.get("/polizas/saldos")
    def saldos_polizas(
        anio: int | None = Query(default=None, ge=2000, le=2100),
        mes: int | None = Query(default=None, ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if (anio is None) != (mes is None):
            raise HTTPException(status_code=400, detail="Indica año y mes juntos o ninguno.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                return polizas_contables.saldos_cuentas(con, sesion["tenant_id"], anio, mes)
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.get("/polizas/comparacion-iva")
    def comparar_iva_polizas(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return polizas_contables.comparar_libro_iva(con, sesion["tenant_id"], anio, mes)
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/polizas/manual", status_code=201)
    def crear_poliza_manual(entrada: PolizaManualEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in polizas_contables.ROLES_MANUAL:
            raise HTTPException(status_code=403, detail="Solo capturista, fiscalista o administrador capturan pólizas manuales.")
        datos = entrada.model_dump(mode="json")
        datos["lineas"] = [
            {**linea, "debe": linea.get("debe"), "haber": linea.get("haber")}
            for linea in datos.get("lineas", [])
        ]
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                poliza = polizas_contables.crear_poliza_manual(
                    con, sesion["tenant_id"], sesion["usuario_id"], datos
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_poliza_manual_creada",
                    {"poliza_id": poliza["id"], "fecha": poliza["fecha"],
                     "total": poliza["total_debe"], "lineas": len(poliza["lineas"])},
                )
                return {"poliza": poliza}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/polizas/pue-pendiente/confirmar")
    def confirmar_pue_pendiente(entrada: ConfirmacionPueEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista confirman una PUE pendiente.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                confirmacion = polizas_contables.confirmar_pue_pendiente(
                    con, sesion["tenant_id"], sesion["usuario_id"], sesion["rol"],
                    entrada.model_dump(mode="json"),
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_pue_pendiente_confirmada",
                    {"confirmacion_id": confirmacion["id"], "factura_uuid": confirmacion["factura_uuid"],
                     "direccion": confirmacion["direccion"], "importe": confirmacion["importe"]},
                )
                return {"confirmacion": confirmacion}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/polizas/{poliza_id}/aprobar")
    def aprobar_poliza_contable(poliza_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in polizas_contables.ROLES_APROBADOR:
            raise HTTPException(status_code=403, detail="Solo fiscalista o administrador aprueban pólizas.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                poliza = polizas_contables.aprobar_poliza(
                    con, sesion["tenant_id"], sesion["usuario_id"], sesion["rol"], poliza_id, {}
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_poliza_aprobada",
                    {"poliza_id": poliza["id"], "tipo": poliza["tipo"], "fecha": poliza["fecha"],
                     "total": poliza["total_debe"]},
                )
                return {"poliza": poliza}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/polizas/{poliza_id}/reversar", status_code=201)
    def reversar_poliza_contable(
        poliza_id: str, entrada: ReversaPolizaEntrada, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        if sesion["rol"] not in polizas_contables.ROLES_APROBADOR:
            raise HTTPException(status_code=403, detail="Solo fiscalista o administrador solicitan reversas.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                poliza = polizas_contables.reversar_poliza(
                    con, sesion["tenant_id"], sesion["usuario_id"], poliza_id,
                    entrada.model_dump(mode="json"),
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_poliza_reversa_creada",
                    {"poliza_id": poliza["id"], "reversa_de_id": poliza["reversa_de_id"]},
                )
                return {"poliza": poliza, "avisos": poliza.get("avisos") or []}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.post("/polizas/{poliza_id}/anular")
    def anular_poliza_contable(
        poliza_id: str, entrada: AnularPolizaEntrada, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        if sesion["rol"] not in polizas_contables.ROLES_APROBADOR:
            raise HTTPException(status_code=403, detail="Solo fiscalista o administrador anulan pólizas.")
        try:
            with conexion(sesion["tenant_id"], usuario_id=sesion["usuario_id"], rol=sesion["rol"]) as con:
                poliza = polizas_contables.anular_poliza(
                    con, sesion["tenant_id"], sesion["usuario_id"], poliza_id,
                    entrada.model_dump(mode="json"),
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "contabilidad_poliza_anulada",
                    {"poliza_id": poliza["id"], "tipo": poliza["tipo"],
                     "motivo_anulacion": poliza.get("motivo_anulacion")},
                )
                return {"poliza": poliza}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    @router.get("/polizas/{poliza_id}")
    def obtener_poliza_contable(poliza_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {"poliza": polizas_contables.obtener_poliza(con, poliza_id)}
        except (contabilidad.ErrorContabilidad, psycopg.errors.Error) as error:
            raise _cortar_poliza(error) from error

    return router
