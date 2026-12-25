"""Endpoints de negocio de M2: facturas, excepciones, carga y trabajos.

Se registran desde ``api.py`` con ``crear_router`` para compartir la conexión
con RLS, la bitácora y la dependencia de sesión sin importar ``api`` desde aquí
(evita el ciclo).
"""

from __future__ import annotations

import json
import os
import sys
import time
from decimal import Decimal
from typing import Any
from uuid import uuid4

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

import almacen
import verdad
from paneles import (
    ErrorPanel,
    bloqueo_vigencia_sintetico,
    evaluar_cambio_despues_ajuste,
    hallazgos_con_vigencia,
    rechazar_nulo,
    validar_uuid,
)

NOMBRES_GATE = {
    "G1": "Integridad",
    "G2": "Vigencia",
    "G3": "Cuadre aritmético",
    "G4": "Conciliación y complementos",
    "G5": "Categorización",
    "G6": "Pre-flight",
}
ESTADOS_HALLAZGO = ("abierto", "en_revision", "resuelto", "aceptado")
NOMBRES_IMPUESTO = {"001": "ISR", "002": "IVA", "003": "IEPS", "004": "IEH"}


def _texto(v: Any) -> str | None:
    return None if v is None else str(v)


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


class ExcepcionEntrada(BaseModel):
    estado: str = Field(pattern="^(abierto|en_revision|resuelto|aceptado)$")
    nota: str | None = Field(default=None, max_length=1000)


def crear_router(conexion, bitacora, sesion_actual) -> tuple[APIRouter, APIRouter]:
    """Devuelve (router general, router de hallazgos y excepciones).

    El segundo solo lo monta Auditoría; Contabilidad publica únicamente
    trabajos, archivos, facturas y su detalle.
    """
    router = APIRouter()
    router_excepciones = APIRouter()

    def _exigir_escritura(sesion: dict, roles: tuple[str, ...] = ("administrador", "fiscalista", "capturista")) -> None:
        if sesion["rol"] not in roles:
            raise HTTPException(status_code=403, detail="Tu rol es de solo lectura para esta operación.")

    def _parametros_publicos(parametros: Any) -> dict:
        if isinstance(parametros, str):
            parametros = json.loads(parametros or "{}")
        datos = dict(parametros or {})
        datos.pop("ruta_relativa", None)
        return datos

    def _trabajo_publico(fila: dict) -> dict:
        return {
            "id": str(fila["id"]),
            "tipo": fila["tipo"],
            "origen": fila.get("origen") or "escritorio",
            "estado": fila["estado"],
            "progreso": fila["progreso"],
            "parametros": _parametros_publicos(fila.get("parametros")),
            "resultado": fila.get("resultado"),
            "error": fila.get("error"),
            "intentos": fila["intentos"],
            "usuario_id": str(fila["usuario_id"]) if fila.get("usuario_id") else None,
            "creado_en": _iso(fila.get("creado_en")),
            "iniciado_en": _iso(fila.get("iniciado_en")),
            "terminado_en": _iso(fila.get("terminado_en")),
        }

    # --- trabajos y carga ------------------------------------------------
    @router.get("/api/v1/trabajos")
    def listar_trabajos(
        sesion: dict = Depends(sesion_actual),
        estado: str | None = None,
        limite: int = 50,
    ) -> dict:
        limite = max(1, min(limite, 200))
        with conexion(sesion["tenant_id"]) as con:
            if estado:
                filas = con.execute(
                    "SELECT * FROM trabajos WHERE estado = %s ORDER BY creado_en DESC LIMIT %s",
                    (estado, limite),
                ).fetchall()
            else:
                filas = con.execute(
                    "SELECT * FROM trabajos ORDER BY creado_en DESC LIMIT %s", (limite,)
                ).fetchall()
        return {"trabajos": [_trabajo_publico(f) for f in filas]}

    @router.get("/api/v1/trabajos/{trabajo_id}")
    def detalle_trabajo(trabajo_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute("SELECT * FROM trabajos WHERE id = %s", (trabajo_id,)).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Trabajo no encontrado.")
        return {"trabajo": _trabajo_publico(fila)}

    @router.post("/api/v1/archivos", status_code=202)
    async def subir_archivo(
        archivo: UploadFile = File(...),
        usar_ia: bool = Form(False),
        mapeo: str | None = Form(None),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_escritura(sesion)
        nombre = archivo.filename or "archivo"
        limite = almacen.maximo_bytes()
        datos = await archivo.read(limite + 1)
        if not datos:
            raise HTTPException(status_code=400, detail="El archivo está vacío.")
        if len(datos) > limite:
            raise HTTPException(status_code=413, detail="El archivo supera el tamaño máximo permitido.")
        plantilla = (mapeo or "").strip() or None
        if plantilla:
            if len(plantilla) > 80:
                raise HTTPException(status_code=400, detail="El nombre de la plantilla de mapeo es inválido.")
            with conexion(sesion["tenant_id"]) as con:
                existe = con.execute(
                    "SELECT 1 FROM canales_config WHERE tipo = 'excel_mapeo' AND nombre = %s AND activo",
                    (plantilla,),
                ).fetchone()
            if not existe:
                raise HTTPException(status_code=404, detail=f"Plantilla de mapeo no encontrada: {plantilla}.")
        trabajo_id = uuid4()
        try:
            meta = almacen.guardar(str(sesion["tenant_id"]), str(trabajo_id), nombre, datos)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        parametros = {
            "ruta_relativa": meta["ruta_relativa"],
            "nombre_original": meta["nombre_original"],
            "sha256": meta["sha256"],
            "tamano": meta["tamano"],
            "usar_ia": bool(usar_ia),
        }
        if plantilla:
            parametros["mapeo"] = plantilla
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO trabajos (id, tenant_id, usuario_id, tipo, estado, parametros, sha256)
                VALUES (%s, %s, %s, 'importacion', 'pendiente', %s::jsonb, %s)
                RETURNING *
                """,
                (
                    str(trabajo_id),
                    str(sesion["tenant_id"]),
                    sesion["usuario_id"],
                    json.dumps(parametros, ensure_ascii=False),
                    meta["sha256"],
                ),
            ).fetchone()
            pausa = con.execute(
                "SELECT pausado, motivo FROM control_automatico_empresa WHERE tenant_id = %s",
                (str(sesion["tenant_id"]),),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "archivo_cargado",
                {
                    "trabajo_id": str(trabajo_id),
                    "nombre": meta["nombre_original"],
                    "sha256": meta["sha256"],
                    "bytes": meta["tamano"],
                    **({"mapeo": plantilla} if plantilla else {}),
                },
            )
        aviso_pausa = None
        if pausa and pausa["pausado"]:
            aviso_pausa = (
                "La empresa está pausada: el archivo quedó en cola y no se procesará hasta reanudar. "
                f"Motivo: {pausa['motivo'] or 'sin motivo'}"
            )
        return {
            "trabajo": _trabajo_publico(fila),
            "empresa_pausada": bool(pausa and pausa["pausado"]),
            "aviso_pausa": aviso_pausa,
        }

    @router.post("/api/v1/trabajos/{trabajo_id}/reintentar", status_code=202)
    def reintentar_trabajo(trabajo_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_escritura(sesion)
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                UPDATE trabajos
                   SET estado = 'pendiente', progreso = 0, error = NULL, resultado = NULL,
                       iniciado_en = NULL, terminado_en = NULL
                 WHERE id = %s AND estado = 'fallido'
                RETURNING *
                """,
                (trabajo_id,),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=409, detail="Solo se pueden reintentar trabajos fallidos.")
            bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "trabajo_reintentado", {"trabajo_id": trabajo_id})
        return {"trabajo": _trabajo_publico(fila)}

    # --- facturas --------------------------------------------------------
    # La bandeja muestra el resultado vigente: un ajuste manual de resultado o
    # de clasificación (flujo_ajustes_manuales, vigente) manda sobre el
    # automático sin borrarlo. Así el conteo, los filtros y los paneles
    # coinciden, y deshacer devuelve el estado anterior.
    _FROM_FACTURA = """
        FROM facturas f
        LEFT JOIN LATERAL (
            SELECT id, estado, cuenta, ejecutada_en
            FROM auditorias au
            WHERE au.factura_id = f.id
            ORDER BY au.ejecutada_en DESC, au.id DESC
            LIMIT 1
        ) a ON TRUE
        LEFT JOIN LATERAL (
            SELECT id, valor_anterior, valor_nuevo, motivo, creado_en, creado_por, resultado_automatico
            FROM flujo_ajustes_manuales am
            WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
              AND am.tipo = 'resultado' AND am.estado = 'vigente'
            ORDER BY am.creado_en DESC, am.id DESC
            LIMIT 1
        ) aj ON TRUE
        LEFT JOIN LATERAL (
            SELECT valor_nuevo, motivo, creado_en, creado_por
            FROM flujo_ajustes_manuales am
            WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
              AND am.tipo = 'clasificacion' AND am.estado = 'vigente'
            ORDER BY am.creado_en DESC, am.id DESC
            LIMIT 1
        ) ac ON TRUE
        LEFT JOIN LATERAL (
            SELECT id, origen, ajuste_id, auditoria_id, estado_anterior, bloqueos_detalle, desde
            FROM flujo_regresos_revision rr
            WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
            ORDER BY rr.desde DESC, rr.id DESC
            LIMIT 1
        ) r ON TRUE
        LEFT JOIN LATERAL (
            SELECT consultado_en
            FROM sat_estatus_cfdi sc
            WHERE sc.tenant_id = f.tenant_id AND lower(sc.uuid_cfdi) = lower(f.uuid_cfdi)
              AND sc.consultado_en IS NOT NULL
            ORDER BY sc.consultado_en DESC, sc.id DESC
            LIMIT 1
        ) sc ON TRUE
        LEFT JOIN usuarios u ON u.id = aj.creado_por
    """
    _ESTADO_EFECTIVO_SQL = """(
        CASE
            WHEN r.id IS NOT NULL THEN 'EXCEPCION'
            WHEN aj.valor_nuevo = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente'
                 AND NOT COALESCE((aj.resultado_automatico->'bloqueos_detalle') @> '[{"codigo":"VIG_ESTATUS"}]'::jsonb, false)
                THEN 'EXCEPCION'
            WHEN aj.valor_nuevo IS NULL AND a.estado = 'LISTO'
                 AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente'
                THEN 'EXCEPCION'
            ELSE COALESCE(aj.valor_nuevo, a.estado)
        END
    )"""
    _SQL_FACTURA = """
        SELECT f.*,
               a.id AS auditoria_id, a.estado AS estado_automatico, a.cuenta AS cuenta_automatica,
               a.ejecutada_en,
               """ + _ESTADO_EFECTIVO_SQL + """ AS estado_auditoria,
               COALESCE(ac.valor_nuevo, a.cuenta) AS cuenta,
               aj.id AS ajuste_resultado_id,
               aj.valor_anterior AS ajuste_resultado_anterior,
               aj.valor_nuevo AS ajuste_resultado_valor,
               aj.motivo AS ajuste_resultado_motivo,
               aj.creado_en AS ajuste_resultado_creado_en,
               aj.creado_por AS ajuste_resultado_creado_por,
               u.email AS ajuste_resultado_email,
               u.nombre AS ajuste_resultado_nombre,
               ac.valor_nuevo AS ajuste_clasificacion_valor,
               aj.resultado_automatico AS ajuste_resultado_automatico,
               r.id AS regreso_id, r.origen AS regreso_origen, r.ajuste_id AS regreso_ajuste_id,
               r.auditoria_id AS regreso_auditoria_id, r.estado_anterior AS regreso_estado_anterior,
               r.bloqueos_detalle AS regreso_bloqueos_detalle, r.desde AS regreso_desde,
               sc.consultado_en AS sat_consultado_en,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id) AS total_hallazgos,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id AND h.gravedad = 'BLOQUEO') AS bloqueos,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id AND h.gravedad = 'ALERTA') AS alertas,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id
                  AND h.gravedad = 'BLOQUEO' AND h.estado IN ('abierto', 'en_revision')) AS bloqueos_abiertos_automaticos,
               (SELECT COALESCE(json_agg(json_build_object(
                           'gate', h.gate, 'codigo', h.codigo, 'gravedad', h.gravedad,
                           'mensaje', h.mensaje, 'esperado', h.esperado, 'encontrado', h.encontrado
                        ) ORDER BY h.id), '[]'::json)
                  FROM hallazgos h
                 WHERE h.auditoria_id = a.id AND h.gravedad = 'BLOQUEO') AS bloqueos_detalle
        """ + _FROM_FACTURA

    def _cambio_ajuste_fila(f: dict) -> dict:
        automatico = {
            "auditoria_id": str(f["auditoria_id"]) if f.get("auditoria_id") else None,
            "hallazgos": f.get("bloqueos_detalle") or [],
        }
        ajustes = []
        if f.get("ajuste_resultado_id"):
            ajustes = [{
                "tipo": "resultado",
                "estado": "vigente",
                "valor_nuevo": f.get("ajuste_resultado_valor"),
                "resultado_automatico": f.get("ajuste_resultado_automatico"),
            }]
        return evaluar_cambio_despues_ajuste(automatico, ajustes, estatus_sat=f.get("estatus_sat"))

    def _regreso_fila(f: dict, estado_efectivo: str) -> dict | None:
        if f.get("regreso_id"):
            detalle = f.get("regreso_bloqueos_detalle") or []
            if isinstance(detalle, str):
                try:
                    detalle = json.loads(detalle)
                except json.JSONDecodeError:
                    detalle = []
            codigos = ", ".join(sorted({str(h.get("codigo") or "") for h in detalle if isinstance(h, dict) and h.get("codigo")}))
            desde = _iso(f.get("regreso_desde"))
            origen = f.get("regreso_origen") or "automatico"
            return {
                "id": str(f["regreso_id"]),
                "origen": origen,
                "desde": desde,
                "estado_anterior": f.get("regreso_estado_anterior") or "LISTO",
                "bloqueos_detalle": detalle,
                "auditoria_id": str(f["regreso_auditoria_id"]) if f.get("regreso_auditoria_id") else None,
                "ajuste_id": str(f["regreso_ajuste_id"]) if f.get("regreso_ajuste_id") else None,
                "aviso": (
                    f"Regresó a revisión (EXCEPCION) el {desde or 'momento'} por {len(detalle)} bloqueo(s)"
                    + (f": {codigos}" if codigos else "")
                    + ". Un rol autorizado puede volver a marcarla LISTO con motivo."
                ),
            }
        if estado_efectivo != "EXCEPCION":
            return None
        # Regreso detectado al vuelo cuando el estatus SAT cambió directamente
        # en la base antes de materializar el registro de regreso.
        base = f.get("ajuste_resultado_valor") if f.get("ajuste_resultado_id") else (f.get("estado_automatico") or "SIN_AUDITORIA")
        if base != "LISTO":
            return None
        sintetico = bloqueo_vigencia_sintetico(f.get("estatus_sat"))
        if not sintetico:
            return None
        origen = "manual" if f.get("ajuste_resultado_id") else "automatico"
        detalle = [{
            "gate": sintetico["gate"],
            "codigo": sintetico["codigo"],
            "mensaje": sintetico["mensaje"],
            "esperado": sintetico["esperado"],
            "encontrado": sintetico["encontrado"],
        }]
        desde = _iso(f.get("sat_consultado_en") or f.get("ejecutada_en"))
        return {
            "id": None,
            "origen": origen,
            "desde": desde,
            "estado_anterior": "LISTO",
            "bloqueos_detalle": detalle,
            "auditoria_id": str(f["auditoria_id"]) if f.get("auditoria_id") else None,
            "ajuste_id": str(f["ajuste_resultado_id"]) if f.get("ajuste_resultado_id") else None,
            "aviso": (
                f"Regresó a revisión (EXCEPCION) el {desde or 'momento'} por 1 bloqueo: VIG_ESTATUS. "
                "Un rol autorizado puede volver a marcarla LISTO con motivo."
            ),
        }

    def _factura_lista(f: dict) -> dict:
        ajuste_manual = None
        if f.get("ajuste_resultado_id"):
            ajuste_manual = {
                "id": str(f["ajuste_resultado_id"]),
                "valor_anterior": f.get("ajuste_resultado_anterior"),
                "valor_nuevo": f.get("ajuste_resultado_valor"),
                "motivo": f.get("ajuste_resultado_motivo"),
                "creado_en": _iso(f.get("ajuste_resultado_creado_en")),
                "creado_por": {
                    "id": str(f["ajuste_resultado_creado_por"]) if f.get("ajuste_resultado_creado_por") else None,
                    "email": f.get("ajuste_resultado_email"),
                    "nombre": f.get("ajuste_resultado_nombre"),
                },
            }
        estado_manual = f.get("ajuste_resultado_valor")
        estado_auto = f.get("estado_automatico") or "SIN_AUDITORIA"
        estado_efectivo = f.get("estado_auditoria") or "SIN_AUDITORIA"
        regreso = _regreso_fila(f, estado_efectivo)
        fuente_estado = (
            "revision"
            if regreso
            else ("manual" if estado_manual else ("automatico" if f.get("estado_automatico") else "sin_auditoria"))
        )
        cambio = _cambio_ajuste_fila(f)
        if estado_efectivo == "LISTO":
            bloqueos_abiertos = 0 if estado_manual == "LISTO" else int(f["bloqueos_abiertos_automaticos"] or 0)
        elif regreso:
            bloqueos_abiertos = max(
                int(cambio["bloqueos_nuevos_despues_ajuste"] or 0),
                int(f["bloqueos_abiertos_automaticos"] or 0),
                len(regreso.get("bloqueos_detalle") or []),
            )
        else:
            bloqueos_abiertos = int(f["bloqueos_abiertos_automaticos"] or 0)
        return {
            "id": str(f["id"]),
            "uuid_cfdi": f["uuid_cfdi"],
            "tipo": f["tipo"],
            "rfc_emisor": f["rfc_emisor"],
            "nombre_emisor": f["nombre_emisor"],
            "rfc_receptor": f["rfc_receptor"],
            "fecha": f["fecha"].isoformat(),
            "moneda": f["moneda"],
            "tipo_cambio": _texto(f["tipo_cambio"]),
            "metodo_pago": f["metodo_pago"],
            "forma_pago": f["forma_pago"],
            "subtotal": _texto(f["subtotal"]),
            "descuento": _texto(f["descuento"]),
            "total": _texto(f["total"]),
            "iva_trasladado": _texto(f["iva_trasladado"]),
            "iva_retenido": _texto(f["iva_retenido"]),
            "isr_retenido": _texto(f["isr_retenido"]),
            "ieps": _texto(f["ieps"]),
            "estatus_sat": f["estatus_sat"],
            "estado_auditoria": estado_efectivo,
            "estado_automatico": estado_auto,
            "cuenta_automatica": f.get("cuenta_automatica"),
            "fuente_estado": fuente_estado,
            "ajuste_manual": ajuste_manual,
            "cuenta": f["cuenta"],
            "ejecutada_en": _iso(f["ejecutada_en"]),
            "hallazgos": f["total_hallazgos"],
            "bloqueos": f["bloqueos"],
            "alertas": f["alertas"],
            "bloqueos_abiertos": bloqueos_abiertos,
            "bloqueos_abiertos_automaticos": int(f["bloqueos_abiertos_automaticos"] or 0),
            **cambio,
            "regreso_revision": regreso,
            "en_revision_por_bloqueo": bool(regreso),
            "regresada_en": regreso.get("desde") if regreso else None,
            "ajuste_clasificacion": f.get("ajuste_clasificacion_valor"),
            "desglose_impuestos": bool(f.get("desglose_impuestos")),
        }

    @router.get("/api/v1/facturas")
    def listar_facturas(
        sesion: dict = Depends(sesion_actual),
        estado: str | None = None,
        texto: str | None = None,
        limite: int = 100,
        offset: int = 0,
    ) -> dict:
        limite = max(1, min(limite, 500))
        offset = max(0, offset)
        condiciones: list[str] = []
        valores: list[Any] = []
        if estado is not None:
            rechazar_nulo(estado, "El estado")
            if estado:
                condiciones.append(_ESTADO_EFECTIVO_SQL + " = %s")
                valores.append(estado.strip().upper())
        if texto is not None:
            rechazar_nulo(texto, "El texto")
        if texto and texto.strip():
            patron = f"%{texto.strip()}%"
            condiciones.append(
                "(f.uuid_cfdi ILIKE %s OR f.nombre_emisor ILIKE %s OR f.rfc_emisor ILIKE %s OR f.rfc_receptor ILIKE %s)"
            )
            valores.extend([patron, patron, patron, patron])
        donde = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        sql = _SQL_FACTURA + donde + " ORDER BY f.fecha DESC, f.creado_en DESC LIMIT %s OFFSET %s"
        inicio_log = time.perf_counter()
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(sql, (*valores, limite, offset)).fetchall()
            total = con.execute(
                "SELECT count(*) AS n " + _FROM_FACTURA + donde,
                valores,
            ).fetchone()["n"]
        print(
            f"GET /api/v1/facturas estado={estado or 'TODAS'} filas={len(filas)} total={total} "
            f"limite={limite} offset={offset} duracion_ms={(time.perf_counter() - inicio_log) * 1000:.1f}",
            file=sys.stderr, flush=True,
        )
        return {"facturas": [_factura_lista(f) for f in filas], "total": total, "limite": limite, "offset": offset}

    @router.get("/api/v1/facturas/{uuid_cfdi}")
    def detalle_factura(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        try:
            uuid_buscado = validar_uuid(uuid_cfdi, "la factura")
        except ErrorPanel as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        with conexion(sesion["tenant_id"]) as con:
            f = con.execute(
                _SQL_FACTURA + " WHERE f.tenant_id = %s AND lower(f.uuid_cfdi) = %s LIMIT 1",
                (sesion["tenant_id"], uuid_buscado.lower()),
            ).fetchone()
            if not f:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            conceptos = con.execute(
                """
                SELECT id, clave_prod_serv, clave_unidad, objeto_imp, descripcion,
                       cantidad, valor_unitario, descuento, tasa_iva, iva_exento,
                       tasa_ieps, importe
                FROM conceptos WHERE factura_id = %s ORDER BY id
                """,
                (f["id"],),
            ).fetchall()
            filas_impuestos = con.execute(
                """
                SELECT id, concepto_id, orden, tipo, impuesto, base, tipo_factor,
                       tasa_o_cuota, importe
                  FROM concepto_impuestos
                 WHERE tenant_id = %s AND factura_id = %s
                 ORDER BY concepto_id, orden, id
                """,
                (sesion["tenant_id"], f["id"]),
            ).fetchall()
            impuestos_por_concepto: dict[Any, list[dict]] = {}
            for imp in filas_impuestos:
                impuestos_por_concepto.setdefault(imp["concepto_id"], []).append(
                    {
                        "id": str(imp["id"]),
                        "tipo": imp["tipo"],
                        "impuesto": imp["impuesto"],
                        "impuesto_nombre": NOMBRES_IMPUESTO.get(str(imp["impuesto"]).strip(), imp["impuesto"]),
                        "base": _texto(imp["base"]),
                        "tipo_factor": imp["tipo_factor"],
                        "tasa_o_cuota": _texto(imp["tasa_o_cuota"]),
                        "importe": _texto(imp["importe"]),
                    }
                )
            retenciones_concepto = {"isr_retenido": Decimal("0"), "iva_retenido": Decimal("0")}
            for imp in filas_impuestos:
                if str(imp["tipo"]).strip().lower() != "retencion" or imp["importe"] is None:
                    continue
                nombre = NOMBRES_IMPUESTO.get(str(imp["impuesto"]).strip(), str(imp["impuesto"]).strip())
                if nombre == "ISR":
                    retenciones_concepto["isr_retenido"] += Decimal(str(imp["importe"]))
                elif nombre == "IVA":
                    retenciones_concepto["iva_retenido"] += Decimal(str(imp["importe"]))
            retenciones_cabecera = {
                "isr_retenido": Decimal(str(f["isr_retenido"] or 0)),
                "iva_retenido": Decimal(str(f["iva_retenido"] or 0)),
            }
            retenciones_diferencia = {
                clave: retenciones_cabecera[clave] - retenciones_concepto[clave]
                for clave in ("isr_retenido", "iva_retenido")
            }
            retenciones_resumen = {
                "cabecera": {k: _texto(v) for k, v in retenciones_cabecera.items()},
                "concepto": {k: _texto(v) for k, v in retenciones_concepto.items()},
                "diferencia": {k: _texto(v) for k, v in retenciones_diferencia.items()},
                "coincide": all(abs(retenciones_diferencia[k]) <= Decimal("0.01") for k in retenciones_diferencia),
            }
            auditoria = None
            if f["auditoria_id"]:
                hallazgos = con.execute(
                    """
                    SELECT id, gate, codigo, gravedad, mensaje, esperado, encontrado, causante, accion,
                           estado, nota, actualizado_en
                    FROM hallazgos WHERE auditoria_id = %s ORDER BY id
                    """,
                    (f["auditoria_id"],),
                ).fetchall()
                por_gate: dict[str, list[dict]] = {}
                for h in hallazgos:
                    por_gate.setdefault(h["gate"], []).append(
                        {
                            "id": h["id"],
                            "gravedad": h["gravedad"],
                            "codigo": h["codigo"],
                            "mensaje": h["mensaje"],
                            "esperado": h["esperado"],
                            "encontrado": h["encontrado"],
                            "causante": h["causante"],
                            "accion": h["accion"],
                            "estado": h["estado"],
                            "nota": h["nota"],
                            "actualizado_en": _iso(h["actualizado_en"]),
                        }
                    )
                consulta_sat = con.execute(
                    """
                    SELECT estado, consultado_en,
                           GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (now() - consultado_en)) / 86400))::int AS edad_dias
                      FROM sat_estatus_cfdi
                     WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) AND consultado_en IS NOT NULL
                     ORDER BY consultado_en DESC, id DESC
                     LIMIT 1
                    """,
                    (sesion["tenant_id"], f["uuid_cfdi"]),
                ).fetchone()
                limite_estatus = verdad.dias_vigencia_estatus()
                consulta_reciente = bool(
                    consulta_sat and int(consulta_sat["edad_dias"] or 0) <= limite_estatus
                )
                estado_consulta = str(consulta_sat["estado"] or "").strip().lower() if consulta_sat else ""
                estado_local = str(f["estatus_sat"] or "").strip().lower()
                gates = []
                for codigo, nombre in sorted(NOMBRES_GATE.items()):
                    hallazgos_gate = por_gate.get(codigo, [])
                    if any(x["gravedad"] == "BLOQUEO" for x in hallazgos_gate):
                        estado_gate = "FALLA"
                    elif codigo == "G2":
                        # Una cancelación o no encontrado conocido falla aunque la
                        # consulta esté vencida o no haya consulta; la caducidad
                        # solo convierte en Sin verificar un estatus vigente.
                        if estado_local != "vigente" or (consulta_sat and estado_consulta != "vigente"):
                            estado_gate = "FALLA"
                        elif not consulta_sat or not consulta_reciente:
                            estado_gate = "SIN_VERIFICAR"
                        else:
                            estado_gate = "PASA"
                    else:
                        estado_gate = "PASA"
                    gates.append({
                        "codigo": codigo,
                        "nombre": nombre,
                        "estado": estado_gate,
                        "hallazgos": hallazgos_gate,
                    })
                auditoria = {
                    "id": str(f["auditoria_id"]),
                    "estado": f["estado_automatico"],
                    "cuenta": f["cuenta_automatica"],
                    "ejecutada_en": _iso(f["ejecutada_en"]),
                    "verificado_sat_en": _iso(consulta_sat["consultado_en"]) if consulta_sat else None,
                    "gates": gates,
                }
            importaciones = con.execute(
                """
                SELECT i.id AS importacion_id, i.origen, i.creado_en, ia.nombre, ia.estado, ia.motivo
                FROM importacion_archivos ia
                JOIN importaciones i ON i.id = ia.importacion_id
                WHERE ia.tenant_id = %s AND lower(ia.uuid_cfdi) = lower(%s)
                ORDER BY ia.creado_en DESC, ia.id DESC
                LIMIT 10
                """,
                (sesion["tenant_id"], f["uuid_cfdi"]),
            ).fetchall()
        return {
            "factura": _factura_lista(f),
            "conceptos": [
                {
                    "id": str(c["id"]),
                    "clave_prod_serv": c["clave_prod_serv"],
                    "clave_unidad": c.get("clave_unidad") or "",
                    "objeto_imp": c.get("objeto_imp") or "",
                    "descripcion": c["descripcion"],
                    "cantidad": _texto(c["cantidad"]),
                    "valor_unitario": _texto(c["valor_unitario"]),
                    "descuento": _texto(c["descuento"]),
                    "tasa_iva": _texto(c["tasa_iva"]),
                    "iva_exento": c["iva_exento"],
                    "tasa_ieps": _texto(c["tasa_ieps"]),
                    "importe": _texto(c["importe"]),
                    "impuestos": impuestos_por_concepto.get(c["id"], []),
                }
                for c in conceptos
            ],
            "desglose_impuestos": bool(f["desglose_impuestos"]),
            "retenciones": retenciones_resumen,
            "resultado_efectivo": {
                "estado": _factura_lista(f)["estado_auditoria"],
                "cuenta": f["cuenta"],
                "fuente_estado": _factura_lista(f)["fuente_estado"],
                "fuente_cuenta": "manual" if f.get("ajuste_clasificacion_valor") else ("automatico" if f.get("cuenta_automatica") else "sin_auditoria"),
                "ajuste_manual": _factura_lista(f).get("ajuste_manual"),
                "regreso_revision": _factura_lista(f).get("regreso_revision"),
                **_cambio_ajuste_fila(f),
            },
            "auditoria": auditoria,
            "trazabilidad": [
                {
                    "importacion_id": str(i["importacion_id"]),
                    "origen": i["origen"],
                    "creado_en": _iso(i["creado_en"]),
                    "nombre": i["nombre"],
                    "estado": i["estado"],
                    "motivo": i["motivo"],
                }
                for i in importaciones
            ],
        }

    # --- hallazgos y excepciones ----------------------------------------
    _SQL_HALLAZGO = """
        SELECT h.id, h.gate, h.codigo, h.gravedad, h.mensaje, h.esperado, h.encontrado,
               h.causante, h.accion, h.estado, h.nota, h.actualizado_en,
               a.id AS auditoria_id, a.estado AS estado_automatico,
               aj.valor_nuevo AS resultado_manual,
               r.id AS regreso_id,
               """ + _ESTADO_EFECTIVO_SQL + """ AS estado_efectivo,
               f.id AS factura_id, f.uuid_cfdi, f.rfc_emisor,
               f.nombre_emisor, f.fecha, f.total, f.moneda
        FROM hallazgos h
        JOIN auditorias a ON a.id = h.auditoria_id
        JOIN facturas f ON f.id = a.factura_id
        LEFT JOIN LATERAL (
            SELECT am.valor_nuevo, am.resultado_automatico
              FROM flujo_ajustes_manuales am
             WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
               AND am.tipo = 'resultado' AND am.estado = 'vigente'
             ORDER BY am.creado_en DESC, am.id DESC
             LIMIT 1
        ) aj ON TRUE
        LEFT JOIN LATERAL (
            SELECT rr.id
              FROM flujo_regresos_revision rr
             WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
             ORDER BY rr.desde DESC, rr.id DESC
             LIMIT 1
        ) r ON TRUE
        WHERE a.id = (
            SELECT au.id FROM auditorias au
            WHERE au.factura_id = f.id
            ORDER BY au.ejecutada_en DESC, au.id DESC
            LIMIT 1
        )
    """

    def _hallazgo_publico(h: dict) -> dict:
        return {
            "id": h["id"],
            "gate": h["gate"],
            "codigo": h["codigo"],
            "gravedad": h["gravedad"],
            "mensaje": h["mensaje"],
            "esperado": h["esperado"],
            "encontrado": h["encontrado"],
            "causante": h["causante"],
            "accion": h["accion"],
            "estado": h["estado"],
            "nota": h["nota"],
            "actualizado_en": _iso(h["actualizado_en"]),
            "auditoria_id": str(h["auditoria_id"]),
            "factura_estado_efectivo": h.get("estado_efectivo") or h.get("resultado_manual") or h.get("estado_automatico") or "SIN_AUDITORIA",
            "factura_estado_automatico": h.get("estado_automatico") or "SIN_AUDITORIA",
            "factura_fuente_estado": "revision" if h.get("regreso_id") else ("manual" if h.get("resultado_manual") else ("automatico" if h.get("estado_automatico") else "sin_auditoria")),
            "factura_listo_manual": h.get("resultado_manual") == "LISTO",
            "factura_en_revision_por_bloqueo": bool(h.get("regreso_id")),
            "factura": {
                "uuid_cfdi": h["uuid_cfdi"],
                "rfc_emisor": h["rfc_emisor"],
                "nombre_emisor": h["nombre_emisor"],
                "fecha": h["fecha"].isoformat(),
                "total": _texto(h["total"]),
                "moneda": h["moneda"],
            },
        }

    @router_excepciones.get("/api/v1/hallazgos")
    def listar_hallazgos(
        sesion: dict = Depends(sesion_actual),
        gravedad: str | None = None,
        estado: str | None = None,
        causante: str | None = None,
        limite: int = 200,
    ) -> dict:
        limite = max(1, min(limite, 1000))
        condiciones: list[str] = []
        valores: list[Any] = []
        if gravedad:
            condiciones.append("h.gravedad = %s")
            valores.append(gravedad.strip().upper())
        if estado and estado != "todos":
            condiciones.append("h.estado = %s")
            valores.append(estado.strip())
        if causante:
            condiciones.append("h.causante = %s")
            valores.append(causante.strip())
        donde = (" AND " + " AND ".join(condiciones)) if condiciones else ""
        sql = _SQL_HALLAZGO + donde + " ORDER BY f.fecha DESC, h.id DESC LIMIT %s"
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(sql, (*valores, limite)).fetchall()
        return {"hallazgos": [_hallazgo_publico(h) for h in filas]}

    @router_excepciones.get("/api/v1/excepciones")
    def listar_excepciones(
        sesion: dict = Depends(sesion_actual),
        estado: str = "abierto",
        gravedad: str | None = None,
        causante: str | None = None,
        limite: int = 200,
    ) -> dict:
        limite = max(1, min(limite, 1000))
        condiciones = ["h.gravedad IN ('BLOQUEO', 'ALERTA')"]
        valores: list[Any] = []
        if estado and estado != "todos":
            condiciones.append("h.estado = %s")
            valores.append(estado.strip())
        if gravedad:
            condiciones.append("h.gravedad = %s")
            valores.append(gravedad.strip().upper())
        if causante:
            condiciones.append("h.causante = %s")
            valores.append(causante.strip())
        sql = _SQL_HALLAZGO + " AND " + " AND ".join(condiciones) + " ORDER BY h.gravedad, f.fecha DESC, h.id DESC LIMIT %s"
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(sql, (*valores, limite)).fetchall()
        return {"excepciones": [_hallazgo_publico(h) for h in filas]}

    @router_excepciones.patch("/api/v1/excepciones/{hallazgo_id}")
    def actualizar_excepcion(hallazgo_id: int, entrada: ExcepcionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_escritura(sesion, ("administrador", "fiscalista"))
        with conexion(sesion["tenant_id"]) as con:
            actual = con.execute(
                "SELECT id, estado, nota FROM hallazgos WHERE id = %s FOR UPDATE", (hallazgo_id,)
            ).fetchone()
            if not actual:
                raise HTTPException(status_code=404, detail="Excepción no encontrada.")
            fila = con.execute(
                """
                UPDATE hallazgos
                   SET estado = %s, nota = %s, actualizado_en = now(), actualizado_por = %s
                 WHERE id = %s
                RETURNING id, gate, codigo, gravedad, mensaje, esperado, encontrado, causante, accion,
                          estado, nota, actualizado_en
                """,
                (entrada.estado, (entrada.nota or "").strip() or actual["nota"], sesion["usuario_id"], hallazgo_id),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "excepcion_actualizada",
                {
                    "hallazgo_id": hallazgo_id,
                    "estado_anterior": actual["estado"],
                    "estado_nuevo": entrada.estado,
                    "nota": entrada.nota,
                },
            )
        return {
            "id": fila["id"],
            "gate": fila["gate"],
            "codigo": fila["codigo"],
            "gravedad": fila["gravedad"],
            "mensaje": fila["mensaje"],
            "esperado": fila["esperado"],
            "encontrado": fila["encontrado"],
            "causante": fila["causante"],
            "accion": fila["accion"],
            "estado": fila["estado"],
            "nota": fila["nota"],
            "actualizado_en": _iso(fila["actualizado_en"]),
        }

    # --- opciones de archivo para la app ---------------------------------
    @router.get("/api/v1/archivos/limites")
    def limites_archivo(sesion: dict = Depends(sesion_actual)) -> dict:
        return {"maximo_bytes": almacen.maximo_bytes(), "formatos": ["XML", "ZIP", "PDF", "XLSX", "CSV"]}

    return router, router_excepciones
