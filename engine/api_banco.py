"""Endpoints de M7: conciliación bancaria (cuentas, estados, movimientos y cruce)."""

from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

import almacen
import banco
import banco_puente
import puente
import verdad


class CuentaEntrada(BaseModel):
    banco: str = Field(min_length=1, max_length=80)
    nombre: str = Field(default="", max_length=120)
    cuenta: str = Field(min_length=4, max_length=34)
    clabe: str = Field(default="", max_length=18)
    moneda: str = Field(default="MXN", pattern="^[A-Za-z]{3}$")
    mapeo: dict | None = None


class MapeoEntrada(BaseModel):
    mapeo: dict | None = None


class ConciliacionEntrada(BaseModel):
    tipo_objetivo: str = Field(pattern="^(factura|rep)$")
    objetivo_uuid: str = Field(min_length=8, max_length=64)


class ObjetivoReparto(BaseModel):
    tipo_objetivo: str = Field(pattern="^(factura|rep)$")
    objetivo_uuid: str = Field(min_length=8, max_length=64)


class RepartoEntrada(BaseModel):
    objetivos: list[ObjetivoReparto]


def _cortar(error: banco.ErrorBanco) -> HTTPException:
    if isinstance(error, banco.NoEncontrado):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, banco.ConflictoBanco):
        return HTTPException(status_code=409, detail=str(error))
    return HTTPException(status_code=400, detail=str(error))


def _mapeo_de_texto(texto: str | None):
    if texto is None or not texto.strip():
        return None
    if len(texto) > 20000:
        raise HTTPException(status_code=400, detail="El mapeo es demasiado grande.")
    try:
        return json.loads(texto)
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=400, detail=f"El mapeo no es JSON válido: {error.msg}.") from error


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/banco")

    def _exigir_edicion(sesion: dict, mensaje: str) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail=mensaje)

    async def _leer_archivo(archivo: UploadFile) -> tuple[str, bytes]:
        nombre = archivo.filename or "estado"
        limite = almacen.maximo_bytes()
        datos = await archivo.read(limite + 1)
        if not datos:
            raise HTTPException(status_code=400, detail="El archivo está vacío.")
        if len(datos) > limite:
            raise HTTPException(status_code=413, detail="El archivo supera el tamaño máximo permitido.")
        return nombre, datos

    # --- cuentas ------------------------------------------------------------
    @router.get("/cuentas")
    def listar_cuentas(sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"cuentas": banco.listar_cuentas(con)}

    @router.post("/cuentas", status_code=201)
    def crear_cuenta(entrada: CuentaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista dan de alta cuentas bancarias.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                cuenta = banco.crear_cuenta(con, sesion["tenant_id"], entrada.model_dump())
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "banco_cuenta_creada",
                    {"cuenta_id": cuenta["id"], "banco": cuenta["banco"], "cuenta": cuenta["cuenta"], "moneda": cuenta["moneda"]},
                )
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"cuenta": cuenta}

    @router.put("/cuentas/{cuenta_id}/mapeo")
    def guardar_mapeo(cuenta_id: str, entrada: MapeoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista guardan el mapeo de una cuenta.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                cuenta = banco.guardar_mapeo(con, cuenta_id, entrada.mapeo)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "banco_mapeo_guardado",
                    {"cuenta_id": cuenta["id"], "con_mapeo": cuenta["mapeo"] is not None},
                )
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"cuenta": cuenta}

    # --- estados de cuenta --------------------------------------------------
    @router.post("/estados/analizar")
    async def analizar_estado(
        archivo: UploadFile = File(...),
        cuenta_id: str | None = Form(None),
        mapeo: str | None = Form(None),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Vista previa de un estado de cuenta: no guarda nada."""
        _exigir_edicion(sesion, "Solo administrador o fiscalista analizan estados de cuenta.")
        nombre, datos = await _leer_archivo(archivo)
        mapeo_entrada = _mapeo_de_texto(mapeo)
        try:
            with conexion(sesion["tenant_id"]) as con:
                if cuenta_id:
                    cuenta = banco.obtener_cuenta(con, cuenta_id)
                    if mapeo_entrada is None:
                        mapeo_entrada = cuenta.get("mapeo")
            resultado = banco.leer_estado_bancario(nombre, datos, mapeo_entrada)
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"vista_previa": banco.vista_previa(resultado, limite=50)}

    @router.post("/estados", status_code=201)
    async def importar_estado(
        archivo: UploadFile = File(...),
        cuenta_id: str = Form(...),
        mapeo: str | None = Form(None),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Importa el estado, guarda los movimientos y corre la conciliación automática."""
        _exigir_edicion(sesion, "Solo administrador o fiscalista importan estados de cuenta.")
        nombre, datos = await _leer_archivo(archivo)
        mapeo_entrada = _mapeo_de_texto(mapeo)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = banco.importar_estado(
                    con, sesion["tenant_id"], sesion["usuario_id"], nombre, datos, cuenta_id, mapeo_entrada
                )
                extracto = resultado["extracto"]
                if not resultado["duplicado"]:
                    bitacora(
                        con, sesion["tenant_id"], sesion["usuario_id"], "banco_estado_importado",
                        {
                            "extracto_id": extracto["id"], "cuenta_id": extracto["cuenta_id"],
                            "archivo": extracto["archivo"],
                            "periodo_desde": extracto["periodo_desde"], "periodo_hasta": extracto["periodo_hasta"],
                            "movimientos_nuevos": extracto["movimientos_nuevos"],
                            "movimientos_duplicados": extracto["movimientos_duplicados"],
                            "saldo_cuadra": (extracto.get("cuadre_saldo") or {}).get("cuadra"),
                        },
                    )
                auto = resultado["auto_conciliacion"]
                if auto["conciliados"]:
                    bitacora(
                        con, sesion["tenant_id"], sesion["usuario_id"], "banco_conciliacion_automatica",
                        {"origen": "importacion", "extracto_id": extracto["id"], "conciliados": auto["conciliados"], "ambiguos": auto["ambiguos"]},
                    )
                for enlace in auto.get("detalle", []):
                    verdad.refrescar_objetivo(con, sesion["tenant_id"], enlace["tipo_objetivo"], enlace["objetivo_uuid"])
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return resultado

    @router.get("/estados")
    def listar_estados(
        cuenta_id: str | None = None,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            return {"extractos": banco.listar_extractos(con, cuenta_id)}

    # --- movimientos y conciliación -----------------------------------------
    @router.get("/movimientos")
    def listar_movimientos(
        cuenta_id: str | None = None,
        desde: date | None = None,
        hasta: date | None = None,
        estado: str | None = None,
        texto: str | None = Query(None, max_length=200),
        limite: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if estado not in (None, "", "conciliado", "sin_conciliar"):
            raise HTTPException(status_code=400, detail="estado debe ser 'conciliado' o 'sin_conciliar'.")
        with conexion(sesion["tenant_id"]) as con:
            return banco.listar_movimientos(
                con, sesion["tenant_id"], cuenta_id=cuenta_id, desde=desde, hasta=hasta,
                estado=estado or None, texto=texto, limite=limite, offset=offset,
            )

    @router.get("/documentos")
    def listar_documentos(
        texto: str | None = Query(None, max_length=200),
        tipo: str | None = None,
        direccion: str | None = None,
        moneda: str | None = Query(None, max_length=3),
        disponible: bool | None = None,
        limite: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Facturas y complementos para la conciliación manual, con claves del SAT."""
        try:
            with conexion(sesion["tenant_id"]) as con:
                return banco.listar_documentos_conciliacion(
                    con, sesion["tenant_id"], texto=texto, tipo=tipo, direccion=direccion,
                    moneda=moneda, disponible=disponible, limite=limite, offset=offset,
                )
        except banco.ErrorBanco as error:
            raise _cortar(error) from error

    @router.get("/conciliacion")
    def obtener_conciliacion(
        anio: int = Query(..., ge=2000, le=2100),
        mes: int = Query(..., ge=1, le=12),
        cuenta_id: str | None = None,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        try:
            with conexion(sesion["tenant_id"]) as con:
                return banco.reporte_conciliacion(con, sesion["tenant_id"], anio, mes, cuenta_id)
        except banco.ErrorBanco as error:
            raise _cortar(error) from error

    @router.post("/conciliacion/automatica")
    def conciliar_automatico(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista concilian movimientos bancarios.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = banco.conciliar_automatico(con, sesion["tenant_id"])
                if resultado["conciliados"]:
                    bitacora(
                        con, sesion["tenant_id"], sesion["usuario_id"], "banco_conciliacion_automatica",
                        {"origen": "solicitud", "conciliados": resultado["conciliados"], "ambiguos": resultado["ambiguos"]},
                    )
                for enlace in resultado.get("detalle", []):
                    verdad.refrescar_objetivo(con, sesion["tenant_id"], enlace["tipo_objetivo"], enlace["objetivo_uuid"])
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return resultado

    @router.post("/movimientos/{movimiento_id}/conciliar")
    def conciliar_manual(
        movimiento_id: str,
        entrada: ConciliacionEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista concilian movimientos bancarios.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = banco.conciliar_manual(
                    con, sesion["tenant_id"], sesion["usuario_id"], movimiento_id,
                    entrada.tipo_objetivo, entrada.objetivo_uuid,
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "banco_conciliacion_manual",
                    {
                        "movimiento_id": resultado["movimiento_id"], "tipo_objetivo": resultado["tipo_objetivo"],
                        "objetivo_uuid": resultado["objetivo_uuid"], "diferencia": resultado["diferencia"],
                    },
                )
                verdad.refrescar_objetivo(con, sesion["tenant_id"], resultado["tipo_objetivo"], resultado["objetivo_uuid"])
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"conciliacion": resultado}

    @router.post("/movimientos/{movimiento_id}/repartir")
    def repartir_movimiento(
        movimiento_id: str,
        entrada: RepartoEntrada,
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Reparte un movimiento entre varios documentos PUE/REP si la suma cuadra al centavo."""
        _exigir_edicion(sesion, "Solo administrador o fiscalista reparten movimientos bancarios.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = banco.repartir_manual(
                    con, sesion["tenant_id"], sesion["usuario_id"], movimiento_id,
                    [o.model_dump() for o in entrada.objetivos],
                )
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "banco_reparto_manual",
                    {
                        "movimiento_id": resultado["movimiento_id"],
                        "enlaces": len(resultado["enlaces"]),
                        "importe_movimiento": resultado["importe_movimiento"],
                        "objetivos": [e["objetivo"]["uuid"] for e in resultado["enlaces"]],
                    },
                )
                for enlace in resultado["enlaces"]:
                    verdad.refrescar_objetivo(con, sesion["tenant_id"], enlace["tipo_objetivo"], enlace["objetivo_uuid"])
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"reparto": resultado}

    @router.delete("/movimientos/{movimiento_id}/conciliar")
    def quitar_conciliacion(movimiento_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_edicion(sesion, "Solo administrador o fiscalista desconcilian movimientos bancarios.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = banco.desconciliar(con, movimiento_id)
                bitacora(
                    con, sesion["tenant_id"], sesion["usuario_id"], "banco_conciliacion_eliminada",
                    {
                        "movimiento_id": resultado["movimiento_id"], "tipo_objetivo": resultado["tipo_objetivo"],
                        "objetivo_id": resultado["objetivo_id"], "origen": resultado["origen"],
                    },
                )
                for enlace in resultado.get("enlaces_eliminados", []):
                    verdad.refrescar_objetivo(con, sesion["tenant_id"], enlace["tipo_objetivo"], enlace["objetivo_id"])
        except banco.ErrorBanco as error:
            raise _cortar(error) from error
        return {"ok": True, "conciliacion_eliminada": resultado}

    return router


def crear_router_puente(conexion) -> APIRouter:
    """Ruta de servicio para que Contabilidad consulte la conciliación bancaria.

    No depende de sesión de usuario: autentica con el token de enlace emitido
    por Auditoría (hash en puente_claves) y resuelve el tenant desde ese token.
    Solo se monta en Auditoría. Devuelve el reporte de banco.reporte_conciliacion
    ya saneado (cuenta últimos 4, sin CLABE) y nunca escribe datos bancarios.
    """
    router = APIRouter(prefix="/api/v1/puente/banco")

    @router.get("/conciliacion")
    def obtener_conciliacion_puente(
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
                empresa = con.execute(
                    "SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)
                ).fetchone()
                if not empresa:
                    raise HTTPException(status_code=404, detail="La empresa no existe.")
                sensibles: list[str] = []
                for fila in con.execute("SELECT cuenta, clabe FROM cuentas_bancarias").fetchall():
                    for campo in ("cuenta", "clabe"):
                        valor = fila.get(campo) if isinstance(fila, dict) else None
                        if valor:
                            sensibles.append(str(valor))
                reporte = banco.reporte_conciliacion(con, tenant_id, anio, mes)
        except HTTPException:
            raise
        except banco.NoEncontrado as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except banco.ErrorBanco as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return banco_puente.armar_sobre_auditoria(
            {"rfc": empresa["rfc"], "nombre": empresa["nombre"]}, reporte, sensibles
        )

    return router
