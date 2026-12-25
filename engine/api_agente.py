"""API para agentes CLI y aprobaciones humanas desde la PWA.

Dos superficies en el mismo módulo:

* ``/api/v1/agente/*``: la usa un agente (o su CLI) con una clave ``ag_...``
  emitida por Soporte técnico. Puede leer la empresa y pedir acciones; las
  acciones que escriben no se ejecutan hasta que un administrador las aprueba.
* ``/api/v1/aprobaciones/*``: la usa la PWA de aprobaciones con la sesión de un
  administrador. Lista lo que espera aprobación y permite aprobar con TOTP o
  passkey (biometría) o rechazar.

Cada aprobación es de un solo uso: al ejecutar la acción la solicitud pasa a
``usada``. La bitácora guarda quién aprobó y qué agente lo pidió.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

import identidad
import verdad
import webauthn as W
from seguridad import (
    accion_sensible,
    huella_token,
    nuevo_desafio_webauthn,
)
from servicio import servicio_actual

VIGENCIA_SOLICITUD_AGENTE = 30 * 60

AGENTE_ACCIONES: dict[str, dict[str, Any]] = {
    "verdad:descartar": {
        "descripcion": "Descartar una contradicción de la fuente de verdad como falso positivo revisado",
        "recurso": "<uuid_cfdi>/<clave_del_hecho>",
        "datos": {"motivo": "texto de 10 a 500 caracteres que explica por qué se descarta"},
    },
}


def _texto(valor: Any) -> str:
    if isinstance(valor, Decimal):
        return format(valor, "f")
    return str(valor)


def _iso(valor: Any) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, (datetime, date)):
        return valor.isoformat()
    return str(valor)


def _uuid_cfdi(valor: str) -> str:
    try:
        return str(UUID(str(valor).strip()))
    except (ValueError, AttributeError, TypeError) as error:
        raise HTTPException(status_code=400, detail="UUID de CFDI inválido.") from error


def _normalizar_solicitud(accion: str, recurso: str, datos: dict) -> tuple[str, str, dict]:
    """Valida la acción pedida por el agente y normaliza recurso y datos."""
    accion = (accion or "").strip()
    if accion not in AGENTE_ACCIONES:
        raise HTTPException(
            status_code=400,
            detail=f"Acción de agente no reconocida. Válidas: {', '.join(sorted(AGENTE_ACCIONES))}.",
        )
    if not isinstance(datos, dict):
        raise HTTPException(status_code=400, detail="Los datos de la solicitud deben ser un objeto JSON.")
    recurso = (recurso or "").strip()
    if not recurso or len(recurso) > 300:
        raise HTTPException(status_code=400, detail="El recurso es obligatorio (máximo 300 caracteres).")
    if accion == "verdad:descartar":
        if "/" not in recurso:
            raise HTTPException(status_code=400, detail="El recurso debe ser <uuid_cfdi>/<clave_del_hecho>.")
        uuid_parte, clave = recurso.split("/", 1)
        uuid_norm = _uuid_cfdi(uuid_parte)
        clave = clave.strip()
        if not clave or len(clave) > 80:
            raise HTTPException(status_code=400, detail="La clave del hecho es inválida.")
        motivo = str(datos.get("motivo") or "").strip()
        if not 10 <= len(motivo) <= 500:
            raise HTTPException(status_code=400, detail="El motivo debe tener entre 10 y 500 caracteres.")
        return accion, f"{uuid_norm}/{clave}", {"motivo": motivo}
    return accion, recurso, datos


class SolicitudEntrada(BaseModel):
    accion: str = Field(max_length=80)
    recurso: str = Field(max_length=300)
    descripcion: str | None = Field(default=None, max_length=500)
    datos: dict = Field(default_factory=dict)


class StepUpEntrada(BaseModel):
    codigo: str | None = Field(default=None, max_length=16)
    passkey: dict | None = None


class RechazoEntrada(BaseModel):
    motivo: str | None = Field(default=None, max_length=500)


def crear_router_agente(conexion, bitacora, sesion_actual, verificar_totp_usuario) -> APIRouter:
    router = APIRouter(tags=["agente", "aprobaciones"])

    # ------------------------------------------------------------------ agentes
    def agente_actual(authorization: str | None = Header(default=None)) -> dict:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Clave de agente requerida (Authorization: Bearer ag_...).")
        token = authorization.split(" ", 1)[1].strip()
        if not token.startswith("ag_"):
            raise HTTPException(status_code=401, detail="Clave de agente inválida.")
        hash_ = huella_token(token)
        with conexion() as con:
            fila = con.execute("SELECT agente_tenant_por_token(%s) AS tenant_id", (hash_,)).fetchone()
        if not fila or not fila["tenant_id"]:
            raise HTTPException(status_code=401, detail="Clave de agente inválida o revocada.")
        tenant_id = fila["tenant_id"]
        with conexion(tenant_id) as con:
            agente = con.execute(
                "SELECT id, nombre, descripcion, permisos, tenant_id FROM agentes_api "
                "WHERE token_hash = %s AND activo AND revocado_en IS NULL",
                (hash_,),
            ).fetchone()
            if not agente:
                raise HTTPException(status_code=401, detail="Clave de agente inválida o revocada.")
            con.execute("UPDATE agentes_api SET ultimo_uso_en = now() WHERE id = %s", (agente["id"],))
        return {
            "tenant_id": agente["tenant_id"],
            "agente_id": agente["id"],
            "nombre": agente["nombre"],
            "permisos": list(agente["permisos"] or []),
        }

    def _exigir_permiso(agente: dict, permiso: str) -> None:
        if permiso not in agente["permisos"]:
            raise HTTPException(
                status_code=403, detail=f"La clave de agente no tiene el permiso '{permiso}'."
            )

    def _solicitud_publica(fila: dict) -> dict:
        return {
            "id": str(fila["id"]),
            "accion": fila["accion"],
            "recurso": fila["recurso"],
            "descripcion": fila["descripcion"],
            "datos": fila["datos"] or {},
            "estado": fila["estado"],
            "motivo_rechazo": fila["motivo_rechazo"],
            "expira_en": fila["expira_en"].isoformat(),
            "creada_en": fila["creada_en"].isoformat(),
            "aprobada_en": _iso(fila["aprobada_en"]),
            "usada_en": _iso(fila["usada_en"]),
        }

    @router.get("/api/v1/agente/yo")
    def agente_yo(agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "lectura")
        with conexion(agente["tenant_id"]) as con:
            empresa = con.execute("SELECT id, nombre, rfc FROM tenants WHERE id = %s", (agente["tenant_id"],)).fetchone()
        return {
            "agente": {
                "id": str(agente["agente_id"]),
                "nombre": agente["nombre"],
                "permisos": agente["permisos"],
            },
            "empresa": {
                "id": str(empresa["id"]),
                "nombre": empresa["nombre"],
                "rfc": empresa["rfc"],
            } if empresa else None,
        }

    @router.get("/api/v1/agente/facturas")
    def agente_facturas(
        agente: dict = Depends(agente_actual),
        limite: int = 50,
        offset: int = 0,
        anio: int | None = None,
        mes: int | None = None,
    ) -> dict:
        _exigir_permiso(agente, "lectura")
        limite = max(1, min(limite, 200))
        offset = max(0, offset)
        condiciones: list[str] = []
        valores: list[Any] = []
        if anio is not None:
            condiciones.append("EXTRACT(YEAR FROM f.fecha) = %s")
            valores.append(int(anio))
        if mes is not None:
            if not 1 <= int(mes) <= 12:
                raise HTTPException(status_code=400, detail="El mes debe estar entre 1 y 12.")
            condiciones.append("EXTRACT(MONTH FROM f.fecha) = %s")
            valores.append(int(mes))
        donde = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        with conexion(agente["tenant_id"]) as con:
            filas = con.execute(
                """
                SELECT f.uuid_cfdi, f.tipo, f.rfc_emisor, f.nombre_emisor, f.rfc_receptor, f.fecha,
                       f.moneda, f.subtotal, f.total, f.iva_trasladado, f.estatus_sat,
                       (CASE WHEN r.id IS NOT NULL THEN 'EXCEPCION'
                             WHEN aj.valor_nuevo = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente' THEN 'EXCEPCION'
                             WHEN aj.valor_nuevo IS NULL AND a.estado = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente' THEN 'EXCEPCION'
                             ELSE COALESCE(aj.valor_nuevo, a.estado, 'SIN_AUDITORIA') END) AS estado_auditoria,
                       COALESCE(a.estado, 'SIN_AUDITORIA') AS estado_automatico,
                       CASE WHEN r.id IS NOT NULL THEN 'revision'
                            WHEN aj.id IS NOT NULL THEN 'manual'
                            WHEN a.id IS NOT NULL THEN 'automatico'
                            ELSE 'sin_auditoria' END AS fuente_estado
                FROM facturas f
                LEFT JOIN LATERAL (
                    SELECT au.id, au.estado FROM auditorias au WHERE au.factura_id = f.id
                    ORDER BY au.ejecutada_en DESC, au.id DESC LIMIT 1
                ) a ON TRUE
                LEFT JOIN LATERAL (
                    SELECT am.id, am.valor_nuevo FROM flujo_ajustes_manuales am
                    WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
                      AND am.tipo = 'resultado' AND am.estado = 'vigente'
                    ORDER BY am.creado_en DESC, am.id DESC LIMIT 1
                ) aj ON TRUE
                LEFT JOIN LATERAL (
                    SELECT rr.id FROM flujo_regresos_revision rr
                    WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
                    ORDER BY rr.desde DESC, rr.id DESC LIMIT 1
                ) r ON TRUE
                """
                + donde
                + " ORDER BY f.fecha DESC, f.creado_en DESC LIMIT %s OFFSET %s",
                (*valores, limite, offset),
            ).fetchall()
            total = con.execute("SELECT count(*) AS n FROM facturas f" + donde, valores).fetchone()["n"]
        return {
            "facturas": [
                {
                    "uuid_cfdi": f["uuid_cfdi"],
                    "tipo": f["tipo"],
                    "rfc_emisor": f["rfc_emisor"],
                    "nombre_emisor": f["nombre_emisor"],
                    "rfc_receptor": f["rfc_receptor"],
                    "fecha": _iso(f["fecha"]),
                    "moneda": f["moneda"],
                    "subtotal": _texto(f["subtotal"]),
                    "total": _texto(f["total"]),
                    "iva_trasladado": _texto(f["iva_trasladado"]),
                    "estatus_sat": f["estatus_sat"],
                    "estado_auditoria": f["estado_auditoria"],
                    "estado_automatico": f["estado_automatico"],
                    "fuente_estado": f["fuente_estado"],
                }
                for f in filas
            ],
            "total": total,
            "limite": limite,
            "offset": offset,
        }

    @router.get("/api/v1/agente/facturas/{uuid_cfdi}")
    def agente_factura(uuid_cfdi: str, agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "lectura")
        uuid_norm = _uuid_cfdi(uuid_cfdi)
        with conexion(agente["tenant_id"]) as con:
            f = con.execute(
                """
                SELECT f.id, f.uuid_cfdi, f.tipo, f.rfc_emisor, f.nombre_emisor, f.rfc_receptor, f.fecha,
                       f.moneda, f.tipo_cambio, f.metodo_pago, f.forma_pago, f.subtotal, f.descuento,
                       f.total, f.iva_trasladado, f.iva_retenido, f.isr_retenido, f.ieps, f.estatus_sat,
                       (CASE WHEN r.id IS NOT NULL THEN 'EXCEPCION'
                             WHEN aj.valor_nuevo = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente' THEN 'EXCEPCION'
                             WHEN aj.valor_nuevo IS NULL AND a.estado = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente' THEN 'EXCEPCION'
                             ELSE COALESCE(aj.valor_nuevo, a.estado, 'SIN_AUDITORIA') END) AS estado_auditoria,
                       COALESCE(a.estado, 'SIN_AUDITORIA') AS estado_automatico,
                       CASE WHEN r.id IS NOT NULL THEN 'revision'
                            WHEN aj.id IS NOT NULL THEN 'manual'
                            WHEN a.id IS NOT NULL THEN 'automatico'
                            ELSE 'sin_auditoria' END AS fuente_estado
                FROM facturas f
                LEFT JOIN LATERAL (
                    SELECT au.id, au.estado FROM auditorias au WHERE au.factura_id = f.id
                    ORDER BY au.ejecutada_en DESC, au.id DESC LIMIT 1
                ) a ON TRUE
                LEFT JOIN LATERAL (
                    SELECT am.id, am.valor_nuevo FROM flujo_ajustes_manuales am
                    WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
                      AND am.tipo = 'resultado' AND am.estado = 'vigente'
                    ORDER BY am.creado_en DESC, am.id DESC LIMIT 1
                ) aj ON TRUE
                LEFT JOIN LATERAL (
                    SELECT rr.id FROM flujo_regresos_revision rr
                    WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
                    ORDER BY rr.desde DESC, rr.id DESC LIMIT 1
                ) r ON TRUE
                WHERE f.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) LIMIT 1
                """,
                (agente["tenant_id"], uuid_norm),
            ).fetchone()
            if not f:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            conceptos = con.execute(
                """
                SELECT clave_prod_serv, descripcion, cantidad, valor_unitario, descuento,
                       tasa_iva, iva_exento, tasa_ieps, importe
                FROM conceptos WHERE factura_id = %s ORDER BY id
                """,
                (f["id"],),
            ).fetchall()
        return {
            "factura": {
                "uuid_cfdi": f["uuid_cfdi"],
                "tipo": f["tipo"],
                "rfc_emisor": f["rfc_emisor"],
                "nombre_emisor": f["nombre_emisor"],
                "rfc_receptor": f["rfc_receptor"],
                "fecha": _iso(f["fecha"]),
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
                "estado_auditoria": f["estado_auditoria"],
                "estado_automatico": f["estado_automatico"],
                "fuente_estado": f["fuente_estado"],
            },
            "conceptos": [
                {
                    "clave_prod_serv": c["clave_prod_serv"],
                    "descripcion": c["descripcion"],
                    "cantidad": _texto(c["cantidad"]),
                    "valor_unitario": _texto(c["valor_unitario"]),
                    "descuento": _texto(c["descuento"]),
                    "tasa_iva": _texto(c["tasa_iva"]),
                    "iva_exento": c["iva_exento"],
                    "tasa_ieps": _texto(c["tasa_ieps"]),
                    "importe": _texto(c["importe"]),
                }
                for c in conceptos
            ],
        }

    @router.get("/api/v1/agente/verdad/{uuid_cfdi}")
    def agente_verdad(uuid_cfdi: str, agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "lectura")
        uuid_norm = _uuid_cfdi(uuid_cfdi)
        try:
            with conexion(agente["tenant_id"]) as con:
                expediente = verdad.verificar_factura(con, agente["tenant_id"], uuid_norm)
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {"expediente": expediente}

    @router.get("/api/v1/agente/acciones")
    def agente_acciones(agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "lectura")
        return {"acciones": [{"codigo": codigo, **datos} for codigo, datos in sorted(AGENTE_ACCIONES.items())]}

    @router.post("/api/v1/agente/solicitudes", status_code=201)
    def agente_crear_solicitud(entrada: SolicitudEntrada, agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "solicitar")
        accion, recurso, datos = _normalizar_solicitud(entrada.accion, entrada.recurso, entrada.datos or {})
        descripcion = (entrada.descripcion or "").strip()[:500] or None
        with conexion(agente["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO agentes_solicitudes
                    (tenant_id, agente_id, accion, recurso, descripcion, datos, expira_en)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, now() + make_interval(secs => %s))
                RETURNING *
                """,
                (
                    agente["tenant_id"],
                    agente["agente_id"],
                    accion,
                    recurso,
                    descripcion,
                    json.dumps(datos, ensure_ascii=False),
                    VIGENCIA_SOLICITUD_AGENTE,
                ),
            ).fetchone()
            bitacora(
                con, agente["tenant_id"], None, "agente_solicitud_creada",
                {
                    "solicitud_id": str(fila["id"]),
                    "agente_id": str(agente["agente_id"]),
                    "agente": agente["nombre"],
                    "accion": accion,
                    "recurso": recurso,
                },
            )
        return {"solicitud": _solicitud_publica(fila)}

    @router.get("/api/v1/agente/solicitudes/{solicitud_id}")
    def agente_estado_solicitud(solicitud_id: UUID, agente: dict = Depends(agente_actual)) -> dict:
        _exigir_permiso(agente, "solicitar")
        with conexion(agente["tenant_id"]) as con:
            fila = con.execute(
                "SELECT * FROM agentes_solicitudes WHERE id = %s AND agente_id = %s",
                (str(solicitud_id), agente["agente_id"]),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Solicitud no encontrada para este agente.")
            if fila["estado"] == "pendiente" and fila["expira_en"] <= _ahora_utc():
                con.execute("UPDATE agentes_solicitudes SET estado = 'expirada' WHERE id = %s", (str(solicitud_id),))
                fila = con.execute(
                    "SELECT * FROM agentes_solicitudes WHERE id = %s", (str(solicitud_id),)
                ).fetchone()
        return {"solicitud": _solicitud_publica(fila)}

    @router.post("/api/v1/agente/acciones/{accion}")
    def agente_ejecutar(
        accion: str,
        agente: dict = Depends(agente_actual),
        x_solicitud: str | None = Header(default=None, alias="X-Solicitud"),
    ) -> dict:
        _exigir_permiso(agente, "solicitar")
        if not x_solicitud:
            raise HTTPException(status_code=403, detail="Esta acción requiere una solicitud aprobada (cabecera X-Solicitud).")
        try:
            solicitud_id = str(UUID(x_solicitud.strip()))
        except (ValueError, AttributeError) as error:
            raise HTTPException(status_code=400, detail="X-Solicitud no es un UUID válido.") from error
        with conexion(agente["tenant_id"]) as con:
            fila = con.execute(
                "SELECT * FROM agentes_solicitudes WHERE id = %s AND agente_id = %s FOR UPDATE",
                (solicitud_id, agente["agente_id"]),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Solicitud no encontrada para este agente.")
            if fila["accion"] != accion:
                raise HTTPException(status_code=409, detail="La solicitud aprobada es para otra acción.")
            if fila["estado"] != "aprobada":
                if fila["estado"] == "pendiente":
                    detalle = "La solicitud aún espera aprobación de un responsable humano."
                else:
                    detalle = f"La solicitud está en estado '{fila['estado']}'."
                raise HTTPException(status_code=409, detail=detalle)
            if fila["expira_en"] <= _ahora_utc():
                raise HTTPException(status_code=400, detail="La solicitud expiró; vuelve a pedirla.")
            if not fila["aprobada_por"]:
                raise HTTPException(status_code=409, detail="La solicitud no tiene un aprobador vigente.")
            aprobada_por = fila["aprobada_por"]
            datos = dict(fila["datos"] or {})
            recurso = fila["recurso"]
            con.execute(
                "UPDATE agentes_solicitudes SET estado = 'usada', usada_en = now() WHERE id = %s",
                (solicitud_id,),
            )
        if accion == "verdad:descartar":
            return _ejecutar_verdad_descartar(
                agente, solicitud_id, aprobada_por, recurso, datos
            )
        raise HTTPException(status_code=400, detail="La acción no tiene ejecutor implementado.")

    def _ejecutar_verdad_descartar(agente: dict, solicitud_id: str, aprobada_por, recurso: str, datos: dict) -> dict:
        uuid_parte, clave = recurso.split("/", 1)
        uuid_norm = _uuid_cfdi(uuid_parte)
        motivo = str(datos.get("motivo") or "").strip()
        try:
            with conexion(agente["tenant_id"]) as con:
                expediente = verdad.descartar_hecho(
                    con, agente["tenant_id"], uuid_norm, clave, motivo, aprobada_por
                )
                hecho = next((h for h in expediente["hechos"] if h["clave"] == clave), None)
                bitacora(
                    con, agente["tenant_id"], aprobada_por, "verdad_hecho_descartado",
                    {
                        "factura_uuid": uuid_norm,
                        "clave": clave,
                        "motivo": motivo,
                        "valor_afirmado": hecho.get("valor_afirmado") if hecho else None,
                        "valor_verdad": hecho.get("valor_verdad") if hecho else None,
                        "huella_contradiccion": hecho.get("huella_contradiccion") if hecho else None,
                        "agente_id": str(agente["agente_id"]),
                        "agente": agente["nombre"],
                        "solicitud_id": solicitud_id,
                    },
                )
        except verdad.NoEncontrada as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except verdad.NoDescartable as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except verdad.ErrorVerdad as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {
            "ok": True,
            "solicitud_id": solicitud_id,
            "accion": "verdad:descartar",
            "resultado": {"expediente": expediente, "hecho": hecho},
        }

    # ------------------------------------------------------ aprobaciones (PWA)
    def _exigir_admin(sesion: dict, mensaje: str = "Solo un administrador puede aprobar o rechazar solicitudes.") -> None:
        if sesion["rol"] != "administrador":
            raise HTTPException(status_code=403, detail=mensaje)

    @router.get("/api/v1/aprobaciones/pendientes")
    def pendientes(sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion, "Solo un administrador puede ver las aprobaciones pendientes.")
        with conexion(sesion["tenant_id"]) as con:
            con.execute(
                "UPDATE agentes_solicitudes SET estado = 'expirada' WHERE estado = 'pendiente' AND expira_en <= now()"
            )
            solicitudes = con.execute(
                """
                SELECT s.*, a.nombre AS agente_nombre
                FROM agentes_solicitudes s
                JOIN agentes_api a ON a.id = s.agente_id
                WHERE s.estado = 'pendiente' AND s.expira_en > now()
                ORDER BY s.creada_en
                """
            ).fetchall()
            autorizaciones = con.execute(
                """
                SELECT au.*, u.email AS solicitante_email, u.nombre AS solicitante_nombre
                FROM autorizaciones au
                JOIN usuarios u ON u.id = au.usuario_id
                WHERE au.estado = 'espera_aprobacion' AND au.expira_en > now()
                  AND au.usuario_id <> %s
                ORDER BY au.creada_en
                """,
                (sesion["usuario_id"],),
            ).fetchall()
        return {
            "solicitudes_agente": [
                {
                    **_solicitud_publica(f),
                    "agente": {"id": str(f["agente_id"]), "nombre": f["agente_nombre"]},
                }
                for f in solicitudes
            ],
            "autorizaciones": [
                {
                    "id": str(a["id"]),
                    "accion": a["accion"],
                    "descripcion": (accion_sensible(a["accion"]).descripcion if accion_sensible(a["accion"]) else a["accion"]),
                    "recurso": a["recurso"],
                    "proposito": a["proposito"],
                    "solicitante": {"email": a["solicitante_email"], "nombre": a["solicitante_nombre"]},
                    "creada_en": a["creada_en"].isoformat(),
                    "expira_en": a["expira_en"].isoformat(),
                }
                for a in autorizaciones
            ],
        }

    @router.post("/api/v1/aprobaciones/solicitudes/{solicitud_id}/passkey/desafio")
    def desafio_passkey_solicitud(solicitud_id: UUID, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            a = con.execute(
                "SELECT * FROM agentes_solicitudes WHERE id = %s FOR UPDATE", (str(solicitud_id),)
            ).fetchone()
            if not a:
                raise HTTPException(status_code=404, detail="Solicitud no encontrada.")
            if a["estado"] != "pendiente":
                raise HTTPException(status_code=409, detail=f"La solicitud está en estado '{a['estado']}'.")
            if a["expira_en"] <= _ahora_utc():
                raise HTTPException(status_code=400, detail="La solicitud expiró.")
            if sesion.get("cuenta_id"):
                try:
                    with identidad.conexion() as icon:
                        datos = identidad.crear_desafio_aprobacion(
                            icon, str(sesion["cuenta_id"]), servicio_actual(), str(solicitud_id)
                        )
                except identidad.ErrorIdentidad as error:
                    raise HTTPException(status_code=error.status, detail=error.mensaje) from error
                return {"desafio": datos["desafio"], "publicKey": datos["publicKey"]}
            passkeys = con.execute(
                "SELECT credential_id FROM passkeys WHERE usuario_id = %s", (sesion["usuario_id"],)
            ).fetchall()
            if not passkeys:
                raise HTTPException(status_code=400, detail="Registra una passkey antes de usarla para aprobar.")
            desafio = nuevo_desafio_webauthn()
            con.execute(
                """
                INSERT INTO desafios_aprobacion (tenant_id, usuario_id, solicitud_id, challenge, expira_en)
                VALUES (%s, %s, %s, %s, now() + interval '5 minutes')
                """,
                (str(sesion["tenant_id"]), sesion["usuario_id"], str(solicitud_id), desafio),
            )
            opciones = W.opciones_autenticacion(desafio, [{"credential_id": p["credential_id"]} for p in passkeys])
        return {"desafio": desafio, "publicKey": opciones}

    @router.post("/api/v1/aprobaciones/solicitudes/{solicitud_id}/aprobar")
    def aprobar_solicitud(
        solicitud_id: UUID, entrada: StepUpEntrada, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            a = con.execute(
                "SELECT * FROM agentes_solicitudes WHERE id = %s FOR UPDATE", (str(solicitud_id),)
            ).fetchone()
            if not a:
                raise HTTPException(status_code=404, detail="Solicitud no encontrada.")
            if a["estado"] != "pendiente":
                raise HTTPException(status_code=409, detail=f"La solicitud está en estado '{a['estado']}'.")
            if a["expira_en"] <= _ahora_utc():
                raise HTTPException(status_code=400, detail="La solicitud expiró.")
            metodo = _verificar_stepup_solicitud(con, sesion, entrada, str(solicitud_id))
            con.execute(
                """
                UPDATE agentes_solicitudes
                   SET estado = 'aprobada', aprobada_por = %s, aprobada_en = now(), metodo = %s
                 WHERE id = %s
                """,
                (sesion["usuario_id"], metodo, str(solicitud_id)),
            )
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "aprobacion_agente_otorgada",
                {
                    "solicitud_id": str(solicitud_id),
                    "agente_id": str(a["agente_id"]),
                    "accion": a["accion"],
                    "recurso": a["recurso"],
                    "metodo": metodo,
                },
            )
        return {"ok": True, "estado": "aprobada", "metodo": metodo}

    def _verificar_stepup_solicitud(con, sesion: dict, entrada: StepUpEntrada, solicitud_id: str) -> str:
        if entrada.passkey is not None and sesion.get("cuenta_id"):
            try:
                with identidad.conexion() as icon:
                    identidad.verificar_passkey_aprobacion(
                        icon, str(sesion["cuenta_id"]), servicio_actual(), solicitud_id, entrada.passkey
                    )
            except identidad.ErrorIdentidad as error:
                raise HTTPException(status_code=400, detail=error.mensaje) from error
            return "passkey"
        if entrada.passkey is not None:
            passkey = entrada.passkey
            credencial_id = passkey.get("id") or passkey.get("rawId")
            if not isinstance(credencial_id, str) or not credencial_id:
                raise HTTPException(status_code=400, detail="Respuesta de passkey incompleta.")
            guardada = con.execute(
                "SELECT id, public_key, sign_count FROM passkeys WHERE usuario_id = %s AND credential_id = %s FOR UPDATE",
                (sesion["usuario_id"], credencial_id),
            ).fetchone()
            if not guardada:
                raise HTTPException(status_code=400, detail="La passkey no está registrada para este usuario.")
            desafio_cliente = W.desafio_de_credential(passkey)
            if not desafio_cliente:
                raise HTTPException(status_code=400, detail="La passkey no trae un desafío válido.")
            fila = con.execute(
                """
                SELECT id, challenge FROM desafios_aprobacion
                WHERE usuario_id = %s AND solicitud_id = %s AND challenge = %s
                  AND usado_en IS NULL AND expira_en > now()
                ORDER BY creado_en DESC LIMIT 1 FOR UPDATE
                """,
                (sesion["usuario_id"], solicitud_id, desafio_cliente),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=400, detail="El desafío de passkey no corresponde, expiró o ya se usó.")
            try:
                nuevo_contador = W.verificar_afirmacion(
                    passkey, fila["challenge"], guardada["public_key"], guardada["sign_count"]
                )
            except W.WebAuthnError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            con.execute(
                "UPDATE passkeys SET sign_count = %s, ultimo_uso_en = now() WHERE id = %s",
                (nuevo_contador, guardada["id"]),
            )
            con.execute("UPDATE desafios_aprobacion SET usado_en = now() WHERE id = %s", (fila["id"],))
            return "passkey"
        codigo = (entrada.codigo or "").strip()
        if not codigo:
            raise HTTPException(status_code=400, detail="Envía un código TOTP o una passkey para aprobar.")
        if not verificar_totp_usuario(con, sesion["usuario_id"], codigo):
            raise HTTPException(status_code=400, detail="Código incorrecto o ya utilizado.")
        return "totp"

    @router.post("/api/v1/aprobaciones/solicitudes/{solicitud_id}/rechazar")
    def rechazar_solicitud(
        solicitud_id: UUID, entrada: RechazoEntrada, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            a = con.execute(
                "SELECT * FROM agentes_solicitudes WHERE id = %s FOR UPDATE", (str(solicitud_id),)
            ).fetchone()
            if not a:
                raise HTTPException(status_code=404, detail="Solicitud no encontrada.")
            if a["estado"] != "pendiente":
                raise HTTPException(status_code=409, detail=f"La solicitud está en estado '{a['estado']}'.")
            motivo = (entrada.motivo or "").strip()[:500] or None
            con.execute(
                "UPDATE agentes_solicitudes SET estado = 'rechazada', aprobada_por = %s, aprobada_en = now(), motivo_rechazo = %s WHERE id = %s",
                (sesion["usuario_id"], motivo, str(solicitud_id)),
            )
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "aprobacion_agente_rechazada",
                {
                    "solicitud_id": str(solicitud_id),
                    "agente_id": str(a["agente_id"]),
                    "accion": a["accion"],
                    "motivo": motivo,
                },
            )
        return {"ok": True, "estado": "rechazada"}

    @router.post("/api/v1/aprobaciones/autorizaciones/{autorizacion_id}/rechazar")
    def rechazar_autorizacion(
        autorizacion_id: UUID, entrada: RechazoEntrada, sesion: dict = Depends(sesion_actual)
    ) -> dict:
        _exigir_admin(sesion)
        with conexion(sesion["tenant_id"]) as con:
            a = con.execute(
                "SELECT * FROM autorizaciones WHERE id = %s FOR UPDATE", (str(autorizacion_id),)
            ).fetchone()
            if not a:
                raise HTTPException(status_code=404, detail="Autorización no encontrada.")
            if a["estado"] != "espera_aprobacion":
                raise HTTPException(status_code=409, detail=f"La autorización está en estado '{a['estado']}'.")
            if str(a["usuario_id"]) == str(sesion["usuario_id"]):
                raise HTTPException(status_code=409, detail="Quien solicita no puede rechazar su propia autorización en este flujo.")
            con.execute(
                "UPDATE autorizaciones SET estado = 'rechazada' WHERE id = %s", (str(autorizacion_id),)
            )
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "autorizacion_rechazada",
                {
                    "autorizacion_id": str(autorizacion_id),
                    "solicitante": str(a["usuario_id"]),
                    "accion": a["accion"],
                },
            )
        return {"ok": True, "estado": "rechazada"}

    return router


def _ahora_utc() -> datetime:
    from datetime import timezone

    return datetime.now(timezone.utc)
