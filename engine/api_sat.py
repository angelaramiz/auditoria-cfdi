"""Endpoints de M6: módulo SAT/PAC (descargas, estatus y complementos).

Primera rebanada con proveedor simulado: las solicitudes se persisten por
empresa con RLS, el worker avanza la descarga y alimenta el contrato único de
ingesta; la consulta de estatus actualiza la factura y deja historial. Las
credenciales reales del SAT (e.firma/CIEC) siguen en la bóveda y el adaptador
real queda pendiente.
"""

from __future__ import annotations

import sys
import uuid as _uuid

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import pac
import sat
import verdad
import webhooks
from paneles import bloqueo_vigencia_sintetico, registrar_regreso_tras_auditoria


class SolicitudDescargaEntrada(BaseModel):
    tipo: str
    anio: int
    mes: int


class ProgramacionEntrada(BaseModel):
    activa: bool
    dia_mes: int
    hora: str


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/sat")

    def _exigir_escritura(sesion: dict, mensaje: str) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail=mensaje)

    def _proveedor_o_503(tenant_id):
        try:
            return pac.proveedor_pac(tenant_id=tenant_id)
        except pac.PacNoConfigurado as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except pac.ErrorPacPermanente as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    def _solicitud_uuid(valor: str) -> str:
        try:
            return str(_uuid.UUID(str(valor)))
        except (ValueError, AttributeError, TypeError) as error:
            raise HTTPException(status_code=404, detail="Solicitud de descarga no encontrada.") from error

    def _cfdi_uuid(valor: str) -> str:
        try:
            return str(_uuid.UUID(str(valor).strip()))
        except (ValueError, AttributeError, TypeError) as error:
            raise HTTPException(status_code=400, detail="UUID de CFDI inválido.") from error

    @router.post("/descargas", status_code=201)
    def solicitar_descarga(entrada: SolicitudDescargaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Crea una solicitud de descarga de un mes y encola su primer paso."""
        _exigir_escritura(sesion, "Solo administrador o fiscalista pueden solicitar descargas del SAT.")
        try:
            tipo, anio, mes = sat.validar_solicitud(entrada.tipo, entrada.anio, entrada.mes)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        _proveedor_o_503(sesion["tenant_id"])
        with conexion(sesion["tenant_id"]) as con:
            existente = con.execute(
                """
                SELECT id FROM sat_solicitudes
                 WHERE tipo = %s AND anio = %s AND mes = %s
                   AND estado IN ('pendiente', 'en_proceso')
                """,
                (tipo, anio, mes),
            ).fetchone()
            if existente:
                raise HTTPException(status_code=409, detail="Ya hay una descarga activa para ese tipo y periodo.")
            try:
                fila = con.execute(
                    """
                    INSERT INTO sat_solicitudes
                        (tenant_id, tipo, anio, mes, estado, proxima_revision_en, creado_por)
                    VALUES (%s, %s, %s, %s, 'pendiente', now(), %s)
                    RETURNING *
                    """,
                    (str(sesion["tenant_id"]), tipo, anio, mes, str(sesion["usuario_id"])),
                ).fetchone()
            except psycopg.errors.UniqueViolation as error:
                raise HTTPException(status_code=409, detail="Ya hay una descarga activa para ese tipo y periodo.") from error
            trabajo_id = sat.encolar_solicitud(con, sesion["tenant_id"], fila["id"], sesion["usuario_id"])
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "sat_descarga_solicitada",
                {
                    "solicitud_id": str(fila["id"]),
                    "tipo": tipo,
                    "anio": anio,
                    "mes": mes,
                    "trabajo_id": trabajo_id,
                },
            )
        return {"solicitud": sat.solicitud_publica(fila), "trabajo_id": trabajo_id}

    @router.get("/descargas")
    def listar_descargas(
        estado: str | None = None,
        tipo: str | None = None,
        anio: int | None = None,
        mes: int | None = None,
        limite: int = Query(default=50),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Lista las solicitudes de la empresa con filtros opcionales."""
        limite = max(1, min(limite, 200))
        condiciones: list[str] = []
        parametros: list = []
        if estado is not None:
            estado_n = estado.strip().lower()
            if estado_n not in sat.ESTADOS_SOLICITUD:
                raise HTTPException(status_code=400, detail="Estado de descarga inválido.")
            condiciones.append("estado = %s")
            parametros.append(estado_n)
        if tipo is not None:
            tipo_n = tipo.strip().lower()
            if tipo_n not in sat.TIPOS_DESCARGA:
                raise HTTPException(status_code=400, detail="Tipo de descarga inválido; usa emitidas o recibidas.")
            condiciones.append("tipo = %s")
            parametros.append(tipo_n)
        if anio is not None:
            if not 2000 <= anio <= 2100:
                raise HTTPException(status_code=400, detail="El año debe estar entre 2000 y 2100.")
            condiciones.append("anio = %s")
            parametros.append(anio)
        if mes is not None:
            if not 1 <= mes <= 12:
                raise HTTPException(status_code=400, detail="El mes debe estar entre 1 y 12.")
            condiciones.append("mes = %s")
            parametros.append(mes)
        where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                f"SELECT * FROM sat_solicitudes {where} ORDER BY creado_en DESC, id DESC LIMIT %s",
                (*parametros, limite),
            ).fetchall()
        return {
            "solicitudes": [sat.solicitud_publica(f) for f in filas],
            "total": len(filas),
            "pac_modo": pac.modo_pac(),
        }

    @router.get("/descargas/{solicitud_id}")
    def obtener_descarga(solicitud_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        sid = _solicitud_uuid(solicitud_id)
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s", (sid,)).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Solicitud de descarga no encontrada.")
        return {"solicitud": sat.solicitud_publica(fila)}

    @router.post("/descargas/{solicitud_id}/reintentar")
    def reintentar_descarga(solicitud_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Reinicia una descarga con error, rechazada o vencida y la encola."""
        _exigir_escritura(sesion, "Solo administrador o fiscalista pueden reintentar descargas del SAT.")
        sid = _solicitud_uuid(solicitud_id)
        _proveedor_o_503(sesion["tenant_id"])
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (sid,)).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Solicitud de descarga no encontrada.")
            if fila["estado"] in sat.ESTADOS_ACTIVOS:
                raise HTTPException(status_code=409, detail="La solicitud ya está activa.")
            if fila["estado"] not in sat.ESTADOS_REINTENTABLES:
                raise HTTPException(
                    status_code=409,
                    detail="La solicitud ya terminó o fue cancelada; crea una nueva descarga si quieres repetir el periodo.",
                )
            estado_anterior = fila["estado"]
            fila = con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = 'pendiente', id_solicitud_pac = NULL, codigo = NULL, mensaje = NULL,
                       intentos = 0, reintentos_error = 0, ultimo_error = NULL,
                       paquetes_procesados = '[]'::jsonb, resumen = NULL,
                       proxima_revision_en = now(), terminado_en = NULL, actualizado_en = now()
                 WHERE id = %s
                RETURNING *
                """,
                (sid,),
            ).fetchone()
            trabajo_id = sat.encolar_solicitud(con, sesion["tenant_id"], fila["id"], sesion["usuario_id"])
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "sat_descarga_reintentada",
                {"solicitud_id": sid, "estado_anterior": estado_anterior, "trabajo_id": trabajo_id},
            )
        return {"solicitud": sat.solicitud_publica(fila), "trabajo_id": trabajo_id}

    @router.post("/descargas/{solicitud_id}/cancelar")
    def cancelar_descarga(solicitud_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Marca cancelada una solicitud activa; los trabajos ya encolados no hacen nada."""
        _exigir_escritura(sesion, "Solo administrador o fiscalista pueden cancelar descargas del SAT.")
        sid = _solicitud_uuid(solicitud_id)
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (sid,)).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Solicitud de descarga no encontrada.")
            if fila["estado"] not in sat.ESTADOS_ACTIVOS:
                raise HTTPException(status_code=409, detail="Solo se puede cancelar una solicitud activa.")
            estado_anterior = fila["estado"]
            fila = con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = 'cancelada', mensaje = %s, proxima_revision_en = NULL,
                       terminado_en = now(), actualizado_en = now()
                 WHERE id = %s
                RETURNING *
                """,
                ("Cancelada por el usuario.", sid),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "sat_descarga_cancelada",
                {"solicitud_id": sid, "estado_anterior": estado_anterior},
            )
        return {"solicitud": sat.solicitud_publica(fila)}

    @router.get("/programacion")
    def obtener_programacion(sesion: dict = Depends(sesion_actual)) -> dict:
        """Devuelve la programación mensual de la empresa (guardada o por defecto)."""
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                "SELECT * FROM sat_programacion WHERE tenant_id = %s", (str(sesion["tenant_id"]),)
            ).fetchone()
        return {"programacion": sat.programacion_publica(fila), "pac_modo": pac.modo_pac()}

    @router.put("/programacion")
    def guardar_programacion(entrada: ProgramacionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Activa o cambia la descarga automática mensual del mes anterior."""
        _exigir_escritura(sesion, "Solo administrador o fiscalista pueden cambiar la descarga automática mensual.")
        try:
            activa, dia, hora = sat.validar_programacion(entrada.activa, entrada.dia_mes, entrada.hora)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO sat_programacion
                    (tenant_id, activa, dia_mes, hora, actualizado_por, actualizado_en)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id) DO UPDATE
                   SET activa = EXCLUDED.activa,
                       dia_mes = EXCLUDED.dia_mes,
                       hora = EXCLUDED.hora,
                       actualizado_por = EXCLUDED.actualizado_por,
                       actualizado_en = now()
                RETURNING *
                """,
                (str(sesion["tenant_id"]), activa, dia, hora, str(sesion["usuario_id"])),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "sat_programacion_guardada",
                {"activa": activa, "dia_mes": dia, "hora": hora},
            )
        return {"programacion": sat.programacion_publica(fila), "pac_modo": pac.modo_pac()}

    @router.post("/estatus/{uuid_cfdi}")
    def consultar_estatus(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Consulta el estatus del CFDI con el PAC y actualiza la factura local."""
        _exigir_escritura(sesion, "Solo administrador o fiscalista pueden consultar el estatus con el PAC.")
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        proveedor = _proveedor_o_503(sesion["tenant_id"])
        with conexion(sesion["tenant_id"]) as con:
            factura = con.execute(
                """
                SELECT id, uuid_cfdi, rfc_emisor, rfc_receptor, fecha, total, estatus_sat
                  FROM facturas WHERE lower(uuid_cfdi) = lower(%s)
                """,
                (uuid_norm,),
            ).fetchone()
        if not factura:
            raise HTTPException(status_code=404, detail="Factura no encontrada en la empresa.")
        try:
            respuesta = proveedor.consultar_estatus(
                factura["uuid_cfdi"], factura["rfc_emisor"], factura["rfc_receptor"], factura["total"]
            )
        except pac.ErrorPacReintentable as error:
            raise HTTPException(status_code=503, detail=f"No se pudo consultar el estatus con el PAC: {error}") from error
        except pac.ErrorPacPermanente as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not isinstance(respuesta, dict):
            raise HTTPException(status_code=502, detail="El PAC devolvió una respuesta inválida.")
        estado = str(respuesta.get("estado") or "").strip().lower()
        if estado not in sat.ESTADOS_CFDI:
            raise HTTPException(status_code=502, detail="El PAC devolvió un estatus de CFDI inválido.")
        codigo = str(respuesta.get("codigo") or "").strip()[:80] or None
        mensaje = str(respuesta.get("mensaje") or "").strip()[:500] or None
        estatus_nuevo = sat.MAPA_ESTATUS_FACTURA[estado]
        with conexion(sesion["tenant_id"]) as con:
            actual = con.execute(
                "SELECT id, estatus_sat FROM facturas WHERE id = %s FOR UPDATE",
                (str(factura["id"]),),
            ).fetchone()
            if not actual:
                raise HTTPException(status_code=404, detail="Factura no encontrada en la empresa.")
            estado_anterior = actual["estatus_sat"]
            con.execute("UPDATE facturas SET estatus_sat = %s WHERE id = %s", (estatus_nuevo, str(actual["id"])))
            historial = con.execute(
                """
                INSERT INTO sat_estatus_cfdi
                    (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total,
                     estado, estado_anterior, codigo, mensaje, consultado_por)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, consultado_en
                """,
                (
                    str(sesion["tenant_id"]),
                    str(actual["id"]),
                    factura["uuid_cfdi"],
                    factura["rfc_emisor"],
                    factura["rfc_receptor"],
                    factura["total"],
                    estado,
                    estado_anterior,
                    codigo,
                    mensaje,
                    str(sesion["usuario_id"]),
                ),
            ).fetchone()
            previa = con.execute(
                "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                (str(sesion["tenant_id"]), str(actual["id"])),
            ).fetchone()
            sintetico = bloqueo_vigencia_sintetico(estatus_nuevo)
            if sintetico:
                registrar_regreso_tras_auditoria(
                    con,
                    sesion["tenant_id"],
                    {"id": actual["id"], "uuid_cfdi": factura["uuid_cfdi"]},
                    previa["id"] if previa else None,
                    [sintetico],
                    previa["estado"] if previa else None,
                )
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "sat_estatus_consultado",
                {
                    "factura_uuid": factura["uuid_cfdi"],
                    "estado": estado,
                    "estado_anterior": estado_anterior,
                    "estatus_factura": estatus_nuevo,
                    "codigo": codigo,
                },
            )
            # El SAT acaba de hablar: se refresca el hecho de estatus en el
            # expediente de verdad para que no quede como no verificado.
            verdad.refrescar_objetivo(con, sesion["tenant_id"], "estatus", factura["uuid_cfdi"])
            if estatus_nuevo != estado_anterior:
                # Webhooks de salida: un fallo al encolar no tumba la consulta
                # de estatus ya guardada (el bloque anidado es un savepoint).
                try:
                    with con.transaction():
                        with con.cursor() as cursor:
                            webhooks.encolar_estatus(
                                cursor,
                                str(sesion["tenant_id"]),
                                factura,
                                estado_anterior,
                                estatus_nuevo,
                                consulta_id=str(historial["id"]),
                                estado_sat=estado,
                                codigo=codigo,
                                mensaje=mensaje,
                            )
                except Exception as error:  # noqa: BLE001
                    print(
                        f"webhooks: no se pudo encolar el cambio de estatus de {factura['uuid_cfdi']}: {error}",
                        file=sys.stderr,
                        flush=True,
                    )
        return {
            "uuid_cfdi": factura["uuid_cfdi"],
            "estado": estado,
            "estado_anterior": estado_anterior,
            "estatus_factura": estatus_nuevo,
            "codigo": codigo,
            "mensaje": mensaje,
            "consulta_id": str(historial["id"]),
            "consultado_en": historial["consultado_en"].isoformat(),
        }

    @router.get("/estatus/{uuid_cfdi}")
    def historial_estatus(uuid_cfdi: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Devuelve el estatus local de la factura y sus últimas consultas al PAC."""
        uuid_norm = _cfdi_uuid(uuid_cfdi)
        with conexion(sesion["tenant_id"]) as con:
            factura = con.execute(
                """
                SELECT uuid_cfdi, estatus_sat, rfc_emisor, rfc_receptor, total
                  FROM facturas WHERE lower(uuid_cfdi) = lower(%s)
                """,
                (uuid_norm,),
            ).fetchone()
            if not factura:
                raise HTTPException(status_code=404, detail="Factura no encontrada en la empresa.")
            filas = con.execute(
                """
                SELECT id, estado, estado_anterior, codigo, mensaje, consultado_por, consultado_en
                  FROM sat_estatus_cfdi
                 WHERE lower(uuid_cfdi) = lower(%s)
                 ORDER BY consultado_en DESC, id DESC
                 LIMIT 20
                """,
                (uuid_norm,),
            ).fetchall()
        return {
            "uuid_cfdi": factura["uuid_cfdi"],
            "estatus_sat": factura["estatus_sat"],
            "consultas": [
                {
                    "id": str(f["id"]),
                    "estado": f["estado"],
                    "estado_anterior": f["estado_anterior"],
                    "codigo": f["codigo"],
                    "mensaje": f["mensaje"],
                    "consultado_por": str(f["consultado_por"]) if f.get("consultado_por") else None,
                    "consultado_en": f["consultado_en"].isoformat(),
                }
                for f in filas
            ],
        }

    return router
