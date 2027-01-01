"""Control manual: pausa del proceso, parámetros seguros, ajustes y reproceso."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from collections import defaultdict
from decimal import Decimal
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

import almacen
import cargador
from configuracion import Setup
from dominio import (
    ComplementoPago,
    Concepto,
    Contexto,
    Cotizacion,
    DoctoRelacionado,
    Factura,
    Impuesto,
    ImpuestoConcepto,
    Pago,
)
from flujo import ETAPAS, ObservadorFlujo
import calendario_cierre
import segunda_revision
from gates import auditar
from paneles import (
    ErrorPanel,
    UMBRALES_PERMITIDOS,
    ajuste_publico,
    ajustes_vigentes,
    auditoria_automatica,
    estado_periodo,
    exigir_periodo_abierto,
    hallazgos_con_vigencia,
    iso,
    parametros_panel,
    periodo_cerrado,
    periodo_valido,
    rechazar_nulo,
    regreso_publico,
    regreso_vigente,
    regresos_factura,
    registrar_regreso_tras_auditoria,
    resultado_efectivo,
    texto,
    usuario_publico,
    validar_uuid,
)


class AlmacenSinRespuesta(ErrorPanel, almacen.ErrorAlmacen):
    """El almacén de originales no responde: no se sabe si el original falta (503)."""

    def __init__(self, archivo: str):
        super().__init__(
            f"El almacén de archivos originales no respondió al buscar «{archivo}». El archivo no se da por perdido y "
            "no se creó una auditoría nueva; inténtalo de nuevo en unos minutos.",
            503,
            "almacen_sin_respuesta",
        )


NOMBRES_IMP = {"001": "ISR", "002": "IVA", "003": "IEPS", "004": "IEH"}
ESTADOS_RESULTADO = ("LISTO", "EXCEPCION")
_CODIGOS_CIERRE_DEFINITIVOS = ("periodo_cerrado",)
_CODIGOS_REINTENTO_CIERRE = ("cierre_en_curso", "cierre_no_verificable")
_CODIGOS_CIERRE = (*_CODIGOS_REINTENTO_CIERRE, *_CODIGOS_CIERRE_DEFINITIVOS)
_CODIGO_PENDIENTE_CIERRE = "REAUDITORIA_PENDIENTE_CIERRE"
_ROTACION_CICLO_TENANTS = 0


def _regreso_es_pendiente_cierre(regreso: dict | None) -> bool:
    if not regreso:
        return False
    bloqueos = regreso.get("bloqueos_detalle") or []
    if isinstance(bloqueos, str):
        try:
            bloqueos = json.loads(bloqueos)
        except json.JSONDecodeError:
            bloqueos = []
    return any(
        isinstance(b, dict) and str(b.get("codigo") or "") == _CODIGO_PENDIENTE_CIERRE
        for b in bloqueos
    )


def _llamar_latido(latido) -> None:
    if latido is None:
        return
    try:
        latido()
    except Exception:  # noqa: BLE001 - el latido no debe cortar el lote
        pass


def _bitacora(registrar, con, tenant_id, usuario_id, evento, detalle):
    registrar(con, tenant_id, usuario_id, evento, detalle)


def _trabajo_publico(fila: dict) -> dict:
    parametros = fila.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    return {
        "id": str(fila["id"]),
        "tipo": fila["tipo"],
        "origen": fila.get("origen") or "panel",
        "estado": fila["estado"],
        "progreso": fila.get("progreso"),
        "parametros": parametros,
        "resultado": fila.get("resultado"),
        "error": fila.get("error"),
        "creado_en": iso(fila.get("creado_en")),
        "iniciado_en": iso(fila.get("iniciado_en")),
        "terminado_en": iso(fila.get("terminado_en")),
    }


def estado_control(con, tenant_id: str, rol: str) -> dict:
    pausa = con.execute(
        "SELECT pausado, motivo, actualizado_por, actualizado_en FROM control_automatico_empresa "
        "WHERE tenant_id = %s",
        (str(tenant_id),),
    ).fetchone()
    params = parametros_panel(con, tenant_id)
    reprocesos = con.execute(
        """
        SELECT * FROM trabajos
         WHERE tenant_id = %s AND tipo = 'reproceso_factura'
         ORDER BY creado_en DESC LIMIT 20
        """,
        (str(tenant_id),),
    ).fetchall()
    return {
        "pausado": bool(pausa and pausa["pausado"]),
        "motivo": pausa["motivo"] if pausa else None,
        "actualizado_por": usuario_publico(con, pausa["actualizado_por"]) if pausa else None,
        "actualizado_en": iso(pausa["actualizado_en"]) if pausa else None,
        "parametros": params,
        "puede_controlar": rol in ("administrador", "fiscalista"),
        "reprocesos": [_trabajo_publico(dict(f)) for f in reprocesos],
    }


def cambiar_pausa(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    *,
    pausado: bool,
    motivo: str,
) -> dict:
    rechazar_nulo(motivo, "El motivo")
    limpio = (motivo or "").strip()
    if len(limpio) < 3:
        raise ErrorPanel("Escribe un motivo de al menos 3 caracteres para pausar o reanudar.", 400, "motivo_requerido")
    actual = con.execute(
        "SELECT pausado FROM control_automatico_empresa WHERE tenant_id = %s FOR UPDATE",
        (str(tenant_id),),
    ).fetchone()
    anterior = bool(actual["pausado"]) if actual else False
    con.execute(
        """
        INSERT INTO control_automatico_empresa (tenant_id, pausado, motivo, actualizado_por, actualizado_en)
        VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (tenant_id) DO UPDATE SET
            pausado = EXCLUDED.pausado,
            motivo = EXCLUDED.motivo,
            actualizado_por = EXCLUDED.actualizado_por,
            actualizado_en = now()
        """,
        (str(tenant_id), bool(pausado), limpio, str(usuario_id) if usuario_id else None),
    )
    evento = "panel_automatico_pausado" if pausado else "panel_automatico_reanudado"
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        evento,
        {"pausado_anterior": anterior, "pausado_nuevo": bool(pausado), "motivo": limpio},
    )
    return {"ok": True, "pausado": bool(pausado), "motivo": limpio, "anterior": anterior}


def actualizar_parametros(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    cambios: dict,
) -> dict:
    actual = parametros_panel(con, tenant_id, crear=True)
    cambios = {k: v for k, v in cambios.items() if v is not None}
    if not cambios:
        raise ErrorPanel("No indicaste ningún parámetro que cambiar.", 400, "sin_cambios")
    desconocidos = set(cambios) - set(UMBRALES_PERMITIDOS)
    if desconocidos:
        raise ErrorPanel(
            "Solo se pueden ajustar los umbrales de monitoreo; los criterios fiscales no son parámetros del panel.",
            400,
            "parametro_no_permitido",
        )
    nuevos = {k: actual[k] for k in UMBRALES_PERMITIDOS}
    detalle_anterior: dict[str, Any] = {}
    detalle_nuevo: dict[str, Any] = {}
    for clave, valor in cambios.items():
        if isinstance(valor, bool):
            raise ErrorPanel(f"{clave} debe ser un número entero.", 400, "parametro_invalido")
        try:
            numero = int(valor)
        except (TypeError, ValueError) as error:
            raise ErrorPanel(f"{clave} debe ser un número entero.", 400, "parametro_invalido") from error
        minimo, maximo = UMBRALES_PERMITIDOS[clave]
        if not (minimo <= numero <= maximo):
            raise ErrorPanel(f"{clave} debe estar entre {minimo} y {maximo}.", 400, "parametro_invalido")
        if numero != actual[clave]:
            detalle_anterior[clave] = actual[clave]
            detalle_nuevo[clave] = numero
        nuevos[clave] = numero
    if not detalle_nuevo:
        raise ErrorPanel("Los valores nuevos son iguales a los actuales.", 400, "sin_cambios")
    con.execute(
        """
        INSERT INTO parametros_panel (
            tenant_id, umbral_etapa_minutos, umbral_worker_segundos, actualizado_por, actualizado_en
        ) VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (tenant_id) DO UPDATE SET
            umbral_etapa_minutos = EXCLUDED.umbral_etapa_minutos,
            umbral_worker_segundos = EXCLUDED.umbral_worker_segundos,
            actualizado_por = EXCLUDED.actualizado_por,
            actualizado_en = now()
        """,
        (
            str(tenant_id),
            nuevos["umbral_etapa_minutos"],
            nuevos["umbral_worker_segundos"],
            str(usuario_id) if usuario_id else None,
        ),
    )
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_parametros_actualizados",
        {"anterior": detalle_anterior, "nuevo": detalle_nuevo},
    )
    return {"ok": True, "parametros": parametros_panel(con, tenant_id), "cambios": detalle_nuevo}


def _factura_por_uuid(con, tenant_id: str, uuid_cfdi: str, *, bloquear: bool = False) -> dict:
    limpio = validar_uuid(uuid_cfdi, "la factura")
    filas = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = %s "
        "ORDER BY (uuid_cfdi = %s) DESC, creado_en, id "
        + (" FOR UPDATE" if bloquear else "") +
        " LIMIT 2",
        (str(tenant_id), limpio.lower(), limpio),
    ).fetchall()
    if not filas:
        raise ErrorPanel("Factura no encontrada en esta empresa.", 404, "factura_no_encontrada")
    if len(filas) > 1:
        raise ErrorPanel(
            "Hay más de una factura con el mismo folio en distinta escritura; no se ajusta a ciegas.",
            409,
            "uuid_ambiguo",
        )
    return dict(filas[0])


def encolar_reproceso(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    uuid_cfdi: str,
    *,
    desde_etapa: str,
    motivo: str,
) -> dict:
    if desde_etapa not in ETAPAS:
        raise ErrorPanel(f"Etapa desconocida: {desde_etapa}.", 400, "etapa_desconocida")
    rechazar_nulo(motivo, "El motivo")
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para reprocesar.", 400, "motivo_requerido")
    uuid_cfdi = validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    uuid_cfdi = factura["uuid_cfdi"]
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    _procedencia_para_reproceso(con, tenant_id, factura)
    existente = con.execute(
        """
        SELECT id, estado FROM trabajos
         WHERE tenant_id = %s AND tipo = 'reproceso_factura'
           AND estado IN ('pendiente', 'procesando')
           AND lower(parametros->>'uuid_cfdi') = lower(%s)
         LIMIT 1
        """,
        (str(tenant_id), uuid_cfdi),
    ).fetchone()
    if existente:
        raise ErrorPanel(
            "Ya hay un reproceso en cola para esta factura; espera a que termine.",
            409,
            "reproceso_en_cola",
        )
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    parametros = {
        "uuid_cfdi": uuid_cfdi,
        "desde_etapa": desde_etapa,
        "motivo": limpio,
        "ajuste_manual_preservado": bool(vigentes),
    }
    trabajo = con.execute(
        """
        INSERT INTO trabajos (tenant_id, usuario_id, tipo, origen, estado, parametros)
        VALUES (%s, %s, 'reproceso_factura', 'panel', 'pendiente', %s::jsonb)
        RETURNING *
        """,
        (
            str(tenant_id),
            str(usuario_id) if usuario_id else None,
            json.dumps(parametros, ensure_ascii=False),
        ),
    ).fetchone()
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_factura_reproceso_encolado",
        {
            "trabajo_id": str(trabajo["id"]),
            "uuid_cfdi": uuid_cfdi,
            "desde_etapa": desde_etapa,
            "motivo": limpio,
            "ajuste_manual_preservado": bool(vigentes),
        },
    )
    return {"ok": True, "trabajo": _trabajo_publico(dict(trabajo)), "manual_preservado": bool(vigentes)}


def _snapshot_automatico(automatico: dict | None, estatus_sat: Any = None, factura: dict | None = None) -> dict:
    base = automatico or {"estado": "SIN_AUDITORIA", "cuenta": None, "auditoria_id": None, "ejecutada_en": None, "alertas": 0}
    bloqueos = [
        h
        for h in hallazgos_con_vigencia(automatico or {"hallazgos": []}, estatus_sat)
        if h.get("gravedad") == "BLOQUEO"
    ]
    snapshot = {
        "auditoria_id": base.get("auditoria_id"),
        "estado": base.get("estado"),
        "cuenta": base.get("cuenta"),
        "ejecutada_en": base.get("ejecutada_en"),
        "bloqueos": len(bloqueos),
        "alertas": base.get("alertas") or 0,
        "bloqueos_detalle": [
            {
                "gate": h.get("gate"),
                "codigo": h.get("codigo"),
                "mensaje": h.get("mensaje"),
                "esperado": h.get("esperado"),
                "encontrado": h.get("encontrado"),
            }
            for h in bloqueos
        ],
    }
    if factura is not None:
        snapshot["version_factura"] = factura.get("xml_hash") or ""
    return snapshot


def detalle_control_factura(con, tenant_id: str, uuid_cfdi: str) -> dict:
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi)
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    filas = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY creado_en DESC, id DESC",
        (str(tenant_id), factura["id"]),
    ).fetchall()
    ajustes = [dict(f) for f in filas]
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(
        automatico,
        ajustes,
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
        version_factura=factura.get("xml_hash"),
    )
    cierre = periodo_cerrado(con, tenant_id, factura.get("fecha"))
    cierre_estado = estado_periodo(con, tenant_id, factura.get("fecha"))
    segunda = segunda_revision.vigente_valida(
        con, tenant_id, factura, automatico=automatico, ajustes=ajustes, regreso=regreso
    )
    return {
        "factura": {
            "id": str(factura["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "rfc_emisor": factura["rfc_emisor"],
            "nombre_emisor": factura["nombre_emisor"],
            "fecha": iso(factura["fecha"]),
            "total": texto(factura["total"]),
            "moneda": factura["moneda"],
            "metodo_pago": factura["metodo_pago"],
            "estatus_sat": factura["estatus_sat"],
        },
        "resultado_automatico": automatico,
        "ajustes": [
            ajuste_publico(a, usuario_publico(con, a.get("creado_por")))
            for a in ajustes
        ],
        "resultado_efectivo": efectivo,
        "regreso_revision": efectivo.get("regreso_revision"),
        "segunda_revision": segunda_revision.segunda_revision_publica(segunda),
        "auditoria_sistema": segunda_revision.auditoria_sistema_publica(
            segunda_revision.auditoria_sistema_valida(
                con, tenant_id, factura, automatico=automatico, ajustes=ajustes, regreso=regreso
            ) or segunda_revision.auditoria_sistema_vigente(con, tenant_id, factura["id"])
        ),
        "motivo_exclusion": segunda_revision.motivo_exclusion(factura, efectivo, con=con, tenant_id=tenant_id),
        "regresos": [
            {
                "id": str(r["id"]),
                "origen": r["origen"],
                "desde": iso(r["desde"]),
                "estado": r["estado"],
                "estado_anterior": r.get("estado_anterior") or "LISTO",
                "bloqueos_detalle": r.get("bloqueos_detalle") or [],
                "ajuste_id": str(r["ajuste_id"]) if r.get("ajuste_id") else None,
                "revisado_en": iso(r.get("revisado_en")),
                "motivo_revision": r.get("motivo_revision"),
                "ajuste_revision_id": str(r["ajuste_revision_id"]) if r.get("ajuste_revision_id") else None,
            }
            for r in regresos_factura(con, tenant_id, factura["id"])
        ],
        "periodo_cerrado": cierre,
        "periodo_cierre": cierre_estado,
        "puede_controlar": True,
    }


def crear_ajuste(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    uuid_cfdi: str,
    *,
    tipo: str,
    valor: str,
    motivo: str,
) -> dict:
    if tipo not in ("resultado", "clasificacion"):
        raise ErrorPanel("El tipo de ajuste debe ser resultado o clasificacion.", 400, "tipo_invalido")
    rechazar_nulo(valor, "El valor")
    rechazar_nulo(motivo, "El motivo")
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para el ajuste manual.", 400, "motivo_requerido")
    nuevo = (valor or "").strip()
    if not nuevo:
        raise ErrorPanel("Indica el valor nuevo del ajuste.", 400, "valor_requerido")
    if tipo == "resultado":
        campo = "estado"
        nuevo = nuevo.upper()
        if nuevo not in ESTADOS_RESULTADO:
            raise ErrorPanel("El resultado manual solo puede ser LISTO o EXCEPCION.", 400, "valor_invalido")
    else:
        campo = "cuenta"
        if len(nuevo) > 120:
            raise ErrorPanel("La clasificación manual no puede exceder 120 caracteres.", 400, "valor_invalido")
    uuid_cfdi = validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    uuid_cfdi = factura["uuid_cfdi"]
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(
        automatico,
        vigentes,
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
        version_factura=factura.get("xml_hash"),
    )
    anterior = efectivo[campo]
    if (anterior or "") == nuevo:
        raise ErrorPanel("El valor nuevo es igual al que ya está vigente.", 409, "sin_cambio")
    previo = next((a for a in vigentes if a["tipo"] == tipo), None)
    nuevo_id = uuid4()
    con.execute(
        "UPDATE flujo_ajustes_manuales SET estado = 'reemplazado' "
        "WHERE tenant_id = %s AND factura_id = %s AND tipo = %s AND estado = 'vigente'",
        (str(tenant_id), str(factura["id"]), tipo),
    )
    fila = con.execute(
        """
        INSERT INTO flujo_ajustes_manuales (
            id, tenant_id, factura_id, factura_uuid, tipo, campo, valor_anterior, valor_nuevo,
            resultado_automatico, motivo, estado, reemplaza_id, creado_por, creado_en
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, 'vigente', %s, %s, now())
        RETURNING *
        """,
        (
            str(nuevo_id),
            str(tenant_id),
            str(factura["id"]),
            uuid_cfdi,
            tipo,
            campo,
            anterior,
            nuevo,
            json.dumps(_snapshot_automatico(automatico, factura.get("estatus_sat"), factura), ensure_ascii=False),
            limpio,
            str(previo["id"]) if previo else None,
            str(usuario_id) if usuario_id else None,
        ),
    ).fetchone()
    if tipo == "resultado" and nuevo == "LISTO":
        con.execute(
            """
            UPDATE flujo_regresos_revision
               SET estado = 'revisado', revisado_por = %s, revisado_en = now(),
                   ajuste_revision_id = %s, motivo_revision = %s
             WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'
            """,
            (
                str(usuario_id) if usuario_id else None,
                str(nuevo_id),
                limpio,
                str(tenant_id),
                str(factura["id"]),
            ),
        )
    segunda_revision.invalidar_auditoria_sistema(
        con, tenant_id, factura["id"], f"Se creó un ajuste manual: {limpio}", usuario_id=usuario_id
    )
    segunda_revision.invalidar_segunda_revision(
        con, tenant_id, factura["id"], f"Se creó un ajuste manual: {limpio}",
        usuario_id=usuario_id, email=(usuario_publico(con, usuario_id).get("email") if usuario_id else None),
    )
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_ajuste_manual_creado",
        {
            "ajuste_id": str(nuevo_id),
            "uuid_cfdi": uuid_cfdi,
            "tipo": tipo,
            "campo": campo,
            "valor_anterior": anterior,
            "valor_nuevo": nuevo,
            "motivo": limpio,
            "resultado_automatico": _snapshot_automatico(automatico, factura.get("estatus_sat"), factura),
        },
    )
    despues = ajustes_vigentes(con, tenant_id, factura["id"])
    regreso_despues = regreso_vigente(con, tenant_id, factura["id"])
    return {
        "ok": True,
        "ajuste": ajuste_publico(dict(fila), usuario_publico(con, usuario_id)),
        "resultado_automatico": automatico,
        "resultado_efectivo": resultado_efectivo(
            automatico,
            despues,
            estatus_sat=factura.get("estatus_sat"),
            regreso=regreso_despues,
            version_factura=factura.get("xml_hash"),
        ),
    }


def deshacer_ajuste(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    ajuste_id: str,
    *,
    motivo: str,
) -> dict:
    rechazar_nulo(motivo, "El motivo")
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para deshacer el ajuste.", 400, "motivo_requerido")
    ajuste_id = validar_uuid(ajuste_id, "el ajuste")
    fila = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (ajuste_id, str(tenant_id)),
    ).fetchone()
    if not fila:
        raise ErrorPanel("Ajuste manual no encontrado en esta empresa.", 404, "ajuste_no_encontrado")
    if fila["estado"] != "vigente":
        raise ErrorPanel("Solo se puede deshacer un ajuste vigente.", 409, "ajuste_no_vigente")
    factura = _factura_por_uuid(con, tenant_id, fila["factura_uuid"])
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    actualizado = con.execute(
        """
        UPDATE flujo_ajustes_manuales
           SET estado = 'anulado', anulado_por = %s, anulado_en = now(), motivo_anulacion = %s
         WHERE id = %s
        RETURNING *
        """,
        (str(usuario_id) if usuario_id else None, limpio, ajuste_id),
    ).fetchone()
    con.execute(
        "UPDATE flujo_regresos_revision SET estado = 'anulado' "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' AND ajuste_id = %s",
        (str(tenant_id), str(factura["id"]), str(fila["id"])),
    )
    segunda_revision.invalidar_auditoria_sistema(
        con, tenant_id, factura["id"], f"Se deshizo el ajuste manual: {limpio}", usuario_id=usuario_id
    )
    segunda_revision.invalidar_segunda_revision(
        con, tenant_id, factura["id"], f"Se deshizo el ajuste manual: {limpio}",
        usuario_id=usuario_id, email=(usuario_publico(con, usuario_id).get("email") if usuario_id else None),
    )
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(
        automatico,
        vigentes,
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
        version_factura=factura.get("xml_hash"),
    )
    valor_automatico = automatico.get(fila["campo"]) if automatico else None
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_ajuste_manual_deshecho",
        {
            "ajuste_id": str(fila["id"]),
            "uuid_cfdi": fila["factura_uuid"],
            "tipo": fila["tipo"],
            "campo": fila["campo"],
            "valor_anterior": fila["valor_nuevo"],
            "valor_nuevo": valor_automatico,
            "motivo": limpio,
        },
    )
    return {
        "ok": True,
        "ajuste": ajuste_publico(dict(actualizado), usuario_publico(con, usuario_id)),
        "resultado_automatico": automatico,
        "resultado_efectivo": efectivo,
    }


def listar_ajustes(con, tenant_id: str, uuid_cfdi: str | None = None) -> dict:
    condiciones = ["a.tenant_id = %s"]
    valores: list[Any] = [str(tenant_id)]
    if uuid_cfdi is not None and uuid_cfdi != "":
        filtro_uuid = validar_uuid(uuid_cfdi, "la factura")
        condiciones.append("lower(a.factura_uuid) = %s")
        valores.append(filtro_uuid.lower())
    filas = con.execute(
        "SELECT a.*, u.email, u.nombre FROM flujo_ajustes_manuales a "
        "LEFT JOIN usuarios u ON u.id = a.creado_por WHERE " + " AND ".join(condiciones) +
        " ORDER BY a.creado_en DESC, a.id DESC LIMIT 200",
        valores,
    ).fetchall()
    return {
        "ajustes": [
            ajuste_publico(
                dict(f),
                {"id": str(f["creado_por"]) if f.get("creado_por") else None, "email": f.get("email"), "nombre": f.get("nombre")},
            )
            for f in filas
        ]
    }




def _reauditar_factura_aislada(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    usuario_id: Any = None,
    *,
    contexto: Contexto | None = None,
    permitir_pendiente: bool = False,
    timeout_estado: float | None = None,
) -> dict | None:
    from bitacora import registrar_evento

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            fila = con.execute(
                "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                (str(tenant_id), uuid_cfdi),
            ).fetchone()
            if not fila:
                return None
            exigir_periodo_abierto(con, tenant_id, fila.get("fecha"), timeout=timeout_estado)
            regreso = regreso_vigente(con, tenant_id, fila["id"])
            regreso_pendiente = None
            if regreso:
                if permitir_pendiente and _regreso_es_pendiente_cierre(regreso):
                    regreso_pendiente = regreso
                else:
                    return None
            datos_factura = dict(fila)
            anterior = con.execute(
                "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                (str(tenant_id), str(fila["id"])),
            ).fetchone()
            previa_estado = anterior["estado"] if anterior else None
            vigentes = ajustes_vigentes(con, tenant_id, fila["id"])
            manual_listo = any(
                a.get("tipo") == "resultado" and a.get("valor_nuevo") == "LISTO" for a in vigentes
            )
            if previa_estado != "LISTO" and not manual_listo:
                return None
            firma_antes = (
                segunda_revision.firma_auditoria_guardada(con, tenant_id, anterior["id"])
                if anterior else segunda_revision.firma_sin_auditoria()
            )
            datos_factura["procedencia"] = _procedencia_para_reproceso(con, tenant_id, datos_factura)
            factura = _factura_dominio(con, datos_factura)
            revision = auditar(
                factura,
                contexto if contexto is not None else _contexto_dominio(con, tenant_id),
                setup=Setup(),
            )
            decisiones_previas: list[dict] = []
            if anterior:
                filas_decision = con.execute(
                    "SELECT btrim(gate) AS gate, codigo, mensaje, esperado, encontrado, "
                    "estado, nota, actualizado_por, actualizado_en FROM hallazgos "
                    "WHERE tenant_id = %s AND auditoria_id = %s "
                    "AND (estado <> 'abierto' OR (nota IS NOT NULL AND btrim(nota) <> ''))",
                    (str(tenant_id), str(anterior["id"])),
                ).fetchall()
                decisiones_previas = [dict(d) for d in filas_decision]
            guardados, auditoria_id, arrastrados = _guardar_revision(
                con, tenant_id, fila["id"], revision, decisiones_previas
            )
            firma_despues = segunda_revision.firma_revision(revision)
            segunda_revision.invalidar_si_cambio_resultado(
                con, tenant_id, fila["id"], firma_antes, firma_despues,
                "La reauditoría cambió el resultado de la factura", usuario_id=usuario_id,
            )
            bloqueos = [
                {
                    "gate": gate.codigo,
                    "codigo": h.codigo,
                    "gravedad": h.gravedad,
                    "mensaje": h.mensaje,
                    "esperado": h.esperado,
                    "encontrado": h.encontrado,
                }
                for gate in revision.gates
                for h in gate.hallazgos
                if h.gravedad == "BLOQUEO"
            ]
            bloqueos = hallazgos_con_vigencia({"hallazgos": bloqueos}, datos_factura.get("estatus_sat"))
            if regreso_pendiente is not None:
                # El aviso provisional se anula solo cuando la reauditoría real
                # termina. Si el resultado sigue bloqueado se registra el
                # regreso real abajo; si ya no hay bloqueo, la factura puede
                # volver a su estado efectivo normal (pendiente de segunda revisión).
                con.execute(
                    "UPDATE flujo_regresos_revision "
                    "   SET estado = 'anulado', revisado_en = now(), motivo_revision = %s "
                    " WHERE tenant_id = %s AND id = %s AND estado = 'vigente'",
                    (
                        "Reintento de reauditoría pendiente: se verificó el periodo y se reauditó la factura",
                        str(tenant_id),
                        str(regreso_pendiente["id"]),
                    ),
                )
            regreso_id = registrar_regreso_tras_auditoria(
                con, tenant_id, datos_factura, auditoria_id, bloqueos, previa_estado,
            )
            registrar_evento(
                con, tenant_id, usuario_id, "panel_factura_reauditada_complemento",
                {
                    "uuid_cfdi": datos_factura["uuid_cfdi"],
                    "auditoria_id": auditoria_id,
                    "estado": revision.estado,
                    "hallazgos_guardados": guardados,
                    "decisiones_arrastradas": arrastrados,
                    "regreso_revision_id": regreso_id,
                    "reintento_pendiente": regreso_pendiente is not None,
                },
            )
            return {
                "uuid_cfdi": datos_factura["uuid_cfdi"],
                "auditoria_id": auditoria_id,
                "estado": revision.estado,
                "regreso_revision_id": regreso_id,
                "reintento_pendiente": regreso_pendiente is not None,
            }


def _retirar_regreso_provisional_cierre(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    usuario_id: Any = None,
) -> bool:
    """Retira el aviso provisional cuando el periodo se confirma cerrado.

    La segunda revisión no se anuló al crear el provisional, así que al anular
    el regreso la factura vuelve a su estado efectivo anterior (LISTO) con su
    segunda revisión vigente.
    """
    from bitacora import registrar_evento

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            fila = con.execute(
                "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                (str(tenant_id), uuid_cfdi),
            ).fetchone()
            if not fila:
                return False
            regreso = con.execute(
                "SELECT * FROM flujo_regresos_revision "
                "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' FOR UPDATE",
                (str(tenant_id), str(fila["id"])),
            ).fetchone()
            if not regreso or not _regreso_es_pendiente_cierre(dict(regreso)):
                return False
            con.execute(
                "UPDATE flujo_regresos_revision "
                "   SET estado = 'anulado', revisado_en = now(), motivo_revision = %s "
                " WHERE tenant_id = %s AND id = %s AND estado = 'vigente'",
                (
                    "Periodo cerrado confirmado: se retira el aviso provisional de reauditoría",
                    str(tenant_id),
                    str(regreso["id"]),
                ),
            )
            registrar_evento(
                con,
                tenant_id,
                usuario_id,
                "panel_factura_reintento_cierre_retirado",
                {
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "regreso_revision_id": str(regreso["id"]),
                    "motivo": "periodo_cerrado",
                },
            )
            return True


def _encolar_pendiente_cierre(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    motivo: str,
    usuario_id: Any = None,
) -> str | None:
    """Guarda un pendiente de reauditoría sin tocar la factura ni el mes.

    Se usa cuando el complemento llega con el mes cerrado o durante un cierre
    en curso. El pendiente se ejecuta cuando el periodo vuelve a estar abierto
    y bloquea cualquier constancia/cierre mientras siga sin resolver.
    """
    from bitacora import registrar_evento

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        tabla = con.execute("SELECT to_regclass('public.flujo_pendientes_cierre') AS tabla").fetchone()
        if not tabla or not (tabla["tabla"] if isinstance(tabla, dict) else tabla[0]):
            return None
        with con.transaction():
            fila = con.execute(
                "SELECT id, uuid_cfdi, fecha FROM facturas "
                " WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                (str(tenant_id), uuid_cfdi),
            ).fetchone()
            if not fila or not fila.get("fecha"):
                return None
            existente = con.execute(
                "SELECT id FROM flujo_pendientes_cierre "
                " WHERE tenant_id = %s AND factura_id = %s "
                "   AND tipo = 'reauditoria_complemento' AND estado = 'pendiente' FOR UPDATE",
                (str(tenant_id), str(fila["id"])),
            ).fetchone()
            if existente:
                pendiente_id = str(existente["id"])
                con.execute(
                    "UPDATE flujo_pendientes_cierre "
                    "   SET motivo = %s, actualizado_en = now() WHERE id = %s",
                    (str(motivo)[:80], pendiente_id),
                )
            else:
                creado = con.execute(
                    "INSERT INTO flujo_pendientes_cierre "
                    " (tenant_id, factura_id, factura_uuid, tipo, periodo_anio, periodo_mes, estado, motivo) "
                    " VALUES (%s, %s, %s, 'reauditoria_complemento', %s, %s, 'pendiente', %s) "
                    " ON CONFLICT (tenant_id, factura_id, tipo) WHERE estado = 'pendiente' DO UPDATE SET "
                    "   motivo = EXCLUDED.motivo, actualizado_en = now() "
                    " RETURNING id",
                    (
                        str(tenant_id), str(fila["id"]), str(fila["uuid_cfdi"]),
                        int(fila["fecha"].year), int(fila["fecha"].month), str(motivo)[:80],
                    ),
                ).fetchone()
                pendiente_id = str(creado["id"])
            registrar_evento(
                con, tenant_id, usuario_id, "panel_complemento_pendiente_cierre",
                {
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "periodo": f"{int(fila['fecha'].year):04d}-{int(fila['fecha'].month):02d}",
                    "motivo": str(motivo)[:80],
                    "pendiente_cierre_id": pendiente_id,
                },
            )
            return pendiente_id


def _marcar_pendiente_resuelto(dsn: str, tenant_id: str, pendiente_id: str) -> None:
    with psycopg.connect(dsn) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            con.execute(
                "UPDATE flujo_pendientes_cierre "
                "   SET estado = 'resuelto', resuelto_en = now(), actualizado_en = now(), "
                "       intentos = intentos + 1 "
                " WHERE tenant_id = %s AND id = %s AND estado = 'pendiente'",
                (str(tenant_id), str(pendiente_id)),
            )


def _actualizar_pendiente_error(dsn: str, tenant_id: str, pendiente_id: str, error: Exception) -> None:
    with psycopg.connect(dsn) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            con.execute(
                "UPDATE flujo_pendientes_cierre "
                "   SET intentos = intentos + 1, ultimo_error = %s, actualizado_en = now() "
                " WHERE tenant_id = %s AND id = %s AND estado = 'pendiente'",
                (
                    f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                    str(tenant_id), str(pendiente_id),
                ),
            )


def _registrar_regreso_por_reauditoria_fallida(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    error: Exception,
    usuario_id: Any = None,
    *,
    pendiente_cierre: bool = False,
) -> dict | None:
    """Regresa la factura a revisión si la reauditoría no se pudo completar.

    Con ``pendiente_cierre`` el aviso es provisional y se guarda sin consultar
    el periodo: el servicio que verifica el cierre no responde o hay un cierre
    en curso, y es mejor bloquear el mes que dejar una factura LISTO sin su
    bloqueo real. El reintento automático sustituye este aviso por el resultado
    verdadero en cuanto el periodo se pueda verificar.
    """
    from bitacora import registrar_evento

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            fila = con.execute(
                "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                (str(tenant_id), uuid_cfdi),
            ).fetchone()
            if not fila:
                return None
            if not pendiente_cierre:
                exigir_periodo_abierto(con, tenant_id, fila.get("fecha"))
            anterior = con.execute(
                "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                (str(tenant_id), str(fila["id"])),
            ).fetchone()
            previa_estado = anterior["estado"] if anterior else None
            vigentes = ajustes_vigentes(con, tenant_id, fila["id"])
            manual_listo = any(
                a.get("tipo") == "resultado" and a.get("valor_nuevo") == "LISTO" for a in vigentes
            )
            if previa_estado != "LISTO" and not manual_listo:
                return None
            if regreso_vigente(con, tenant_id, fila["id"]):
                return None
            mensaje = str(getattr(error, "mensaje", None) or str(error))[:500]
            motivo_cierre = str(getattr(error, "codigo", None) or "")[:80]
            if pendiente_cierre:
                bloqueo = {
                    "gate": "G4",
                    "codigo": _CODIGO_PENDIENTE_CIERRE,
                    "gravedad": "BLOQUEO",
                    "mensaje": (
                        "No se pudo verificar si el periodo está cerrado para reauditar la factura "
                        f"tras el complemento o la pasada ({motivo_cierre or 'cierre no verificable'}): {mensaje}. "
                        "La factura queda pendiente de reintento automático."
                    ),
                    "esperado": "periodo verificable para reauditar",
                    "encontrado": motivo_cierre or "cierre no verificable",
                }
            else:
                bloqueo = {
                    "gate": "G4",
                    "codigo": "REAUDITORIA_NO_VERIFICABLE",
                    "gravedad": "BLOQUEO",
                    "mensaje": f"No se pudo reauditar la factura tras el complemento o la pasada: {mensaje}",
                    "esperado": "reauditoría con procedencia conocida",
                    "encontrado": "procedencia desconocida o archivo no recuperable",
                }
            regreso_id = registrar_regreso_tras_auditoria(
                con, tenant_id, {"id": fila["id"], "uuid_cfdi": fila["uuid_cfdi"]},
                anterior["id"] if anterior else None, [bloqueo],
                previa_estado or ("LISTO" if manual_listo else None),
                invalidar_segunda=not pendiente_cierre,
            )
            registrar_evento(
                con,
                tenant_id,
                usuario_id,
                "panel_factura_reauditoria_pendiente" if pendiente_cierre else "panel_factura_reauditoria_fallida",
                {
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "error": mensaje,
                    "motivo_cierre": motivo_cierre or None,
                    "regreso_revision_id": regreso_id,
                    "pendiente_reintento": bool(pendiente_cierre),
                },
            )
            return {
                "uuid_cfdi": fila["uuid_cfdi"],
                "auditoria_id": None,
                "estado": "EXCEPCION",
                "regreso_revision_id": regreso_id,
                "error": mensaje[:300],
                "motivo_cierre": motivo_cierre or None,
                "pendiente_reintento": bool(pendiente_cierre),
            }


def _resolver_fallo_reauditoria(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    error: Exception,
    usuario_id: Any,
) -> dict:
    """Clasifica un fallo de reauditoría: definitivo, pendiente o no verificado.

    Solo ``periodo_cerrado`` permite omitir la factura para siempre. Los fallos
    transitorios de verificación del cierre (``cierre_no_verificable`` y
    ``cierre_en_curso``) dejan un regreso provisional con código
    ``REAUDITORIA_PENDIENTE_CIERRE`` para que el mes no cierre y el reintento
    automático lo sustituya cuando el periodo se pueda verificar.
    """
    codigo = str(getattr(error, "codigo", None) or "")
    if codigo == "cierre_en_curso":
        try:
            pendiente_id = _encolar_pendiente_cierre(dsn, tenant_id, uuid_cfdi, codigo, usuario_id)
            if pendiente_id is None:
                return {
                    "uuid_cfdi": uuid_cfdi,
                    "omitida": False,
                    "en_cola": False,
                    "motivo_cierre": codigo,
                    "error": "No se pudo guardar el pendiente de cierre (falta la migración 050b o la factura no existe).",
                }
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "en_cola": True,
                "motivo_cierre": codigo,
                "pendiente_cierre_id": pendiente_id,
            }
        except Exception as error_fallback:  # noqa: BLE001
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "en_cola": False,
                "motivo_cierre": codigo,
                "pendiente_reintento": True,
                "error": f"{type(error_fallback).__name__}: {error_fallback}"[:300],
            }
    if codigo in _CODIGOS_REINTENTO_CIERRE:
        try:
            pendiente = _registrar_regreso_por_reauditoria_fallida(
                dsn, tenant_id, uuid_cfdi, error, usuario_id, pendiente_cierre=True
            )
            if pendiente:
                return {**pendiente, "omitida": False, "motivo_cierre": codigo}
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "motivo_cierre": codigo,
                "pendiente_reintento": True,
                "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
            }
        except Exception as error_fallback:  # noqa: BLE001
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "motivo_cierre": codigo,
                "pendiente_reintento": True,
                "error": f"{type(error_fallback).__name__}: {error_fallback}"[:300],
            }
    if codigo in _CODIGOS_CIERRE_DEFINITIVOS:
        try:
            retirado = _retirar_regreso_provisional_cierre(dsn, tenant_id, uuid_cfdi, usuario_id)
        except Exception:  # noqa: BLE001 - el retiro no debe tapar la omisión por cierre
            retirado = False
        try:
            pendiente_id = _encolar_pendiente_cierre(dsn, tenant_id, uuid_cfdi, codigo, usuario_id)
        except Exception:  # noqa: BLE001 - la omisión no debe fallar por no poder encolar
            pendiente_id = None
        if pendiente_id is None:
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "motivo_cierre": codigo,
                "provisional_retirado": bool(retirado),
                "error": "No se pudo guardar el pendiente de cierre (falta la migración 050b o la factura no existe).",
            }
        return {
            "uuid_cfdi": uuid_cfdi,
            "omitida": True,
            "motivo_cierre": codigo,
            "provisional_retirado": bool(retirado),
            "pendiente_cierre_id": pendiente_id,
        }
    try:
        fallback = _registrar_regreso_por_reauditoria_fallida(
            dsn, tenant_id, uuid_cfdi, error, usuario_id
        )
        if fallback:
            return fallback
        return {
            "uuid_cfdi": uuid_cfdi,
            "omitida": False,
            "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
        }
    except ErrorPanel as error_fallback:
        codigo_fb = str(getattr(error_fallback, "codigo", None) or "")
        if codigo_fb == "cierre_en_curso":
            try:
                pendiente_id = _encolar_pendiente_cierre(dsn, tenant_id, uuid_cfdi, codigo_fb, usuario_id)
            except Exception:  # noqa: BLE001
                pendiente_id = None
            if pendiente_id is None:
                return {
                    "uuid_cfdi": uuid_cfdi,
                    "omitida": False,
                    "en_cola": False,
                    "motivo_cierre": codigo_fb,
                    "error": "No se pudo guardar el pendiente de cierre (falta la migración 050b o la factura no existe).",
                }
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": False,
                "en_cola": True,
                "motivo_cierre": codigo_fb,
                "pendiente_cierre_id": pendiente_id,
            }
        if codigo_fb in _CODIGOS_REINTENTO_CIERRE:
            try:
                pendiente = _registrar_regreso_por_reauditoria_fallida(
                    dsn, tenant_id, uuid_cfdi, error_fallback, usuario_id, pendiente_cierre=True
                )
                if pendiente:
                    return {
                        **pendiente,
                        "omitida": False,
                        "motivo_cierre": codigo_fb,
                    }
            except Exception as nested:  # noqa: BLE001
                return {
                    "uuid_cfdi": uuid_cfdi,
                    "omitida": False,
                    "motivo_cierre": codigo_fb,
                    "pendiente_reintento": True,
                    "error": f"{type(nested).__name__}: {nested}"[:300],
                }
        if codigo_fb in _CODIGOS_CIERRE_DEFINITIVOS:
            try:
                retirado = _retirar_regreso_provisional_cierre(dsn, tenant_id, uuid_cfdi, usuario_id)
            except Exception:  # noqa: BLE001
                retirado = False
            try:
                pendiente_id = _encolar_pendiente_cierre(dsn, tenant_id, uuid_cfdi, codigo_fb, usuario_id)
            except Exception:  # noqa: BLE001
                pendiente_id = None
            if pendiente_id is None:
                return {
                    "uuid_cfdi": uuid_cfdi,
                    "omitida": False,
                    "motivo_cierre": codigo_fb,
                    "provisional_retirado": bool(retirado),
                    "error": "No se pudo guardar el pendiente de cierre (falta la migración 050b o la factura no existe).",
                }
            return {
                "uuid_cfdi": uuid_cfdi,
                "omitida": True,
                "motivo_cierre": codigo_fb,
                "provisional_retirado": bool(retirado),
                "pendiente_cierre_id": pendiente_id,
            }
        return {
            "uuid_cfdi": uuid_cfdi,
            "error": f"{type(error_fallback).__name__}: {error_fallback}"[:300],
        }
    except Exception as error_fallback:  # noqa: BLE001
        return {
            "uuid_cfdi": uuid_cfdi,
            "error": f"{type(error_fallback).__name__}: {error_fallback}"[:300],
        }


def reauditar_facturas_afectadas(dsn: str, tenant_id: str, uuids: list[str], usuario_id: Any = None) -> list[dict]:
    """Reaudita facturas LISTO afectadas por un complemento posterior (N2).

    Cada factura se aísla en su propia transacción. Si una no tiene origen
    recuperable, no corta a las demás: registra un regreso a revisión con aviso
    de reauditoría no verificable y sigue con la siguiente. Si el cierre no se
    puede verificar por un fallo pasajero, deja un aviso provisional que el
    reintento automático reemplaza por el bloqueo real.
    """
    resultados: list[dict] = []
    vistos: set[str] = set()
    for uuid_cfdi in uuids:
        clave = str(uuid_cfdi or "").strip().lower()
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        try:
            resultado = _reauditar_factura_aislada(dsn, tenant_id, uuid_cfdi, usuario_id)
            if resultado:
                resultados.append(resultado)
        except ErrorPanel as error:
            resultados.append(_resolver_fallo_reauditoria(dsn, tenant_id, uuid_cfdi, error, usuario_id))
        except Exception as error:  # noqa: BLE001 - se aísla por factura
            resultados.append(_resolver_fallo_reauditoria(dsn, tenant_id, uuid_cfdi, error, usuario_id))
    return resultados


def _contexto_tenant(dsn: str, tenant_id: str) -> Contexto:
    """Carga el contexto de dominio una sola vez para una empresa."""
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        contexto = _contexto_dominio(con, tenant_id)
        con.commit()
        return contexto


def reintentar_reaudiciones_pendientes(
    dsn: str,
    tenant_id: str | None = None,
    usuario_id: Any = None,
    *,
    contexto: Contexto | None = None,
    obtener_contexto=None,
    latido=None,
    presupuesto_segundos: float | None = None,
) -> dict:
    """Reintenta las reauditorías cuyo regreso provisional espera verificación.

    Respeta el presupuesto de tiempo del ciclo y, tras el primer
    ``cierre_no_verificable``, deja los demás pendientes para la siguiente
    vuelta en lugar de esperar una vez por factura. Si el periodo se confirma
    cerrado, retira el provisional sin tocar la segunda revisión.
    """
    inicio = time.monotonic()
    if tenant_id:
        tenants = [str(tenant_id)]
    else:
        with psycopg.connect(dsn) as con:
            tenants = [str(f[0]) for f in con.execute("SELECT id FROM tenants ORDER BY id").fetchall()]
    detalle: list[dict] = []
    resueltas = pendientes = retirados = 0
    interrumpido = corte_por_cierre = False
    for tenant in tenants:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            con.commit()
            filas = con.execute(
                """
                SELECT DISTINCT f.uuid_cfdi
                  FROM facturas f
                  JOIN flujo_regresos_revision r
                    ON r.tenant_id = f.tenant_id AND r.factura_id = f.id
                 WHERE f.tenant_id = %s AND r.estado = 'vigente'
                   AND EXISTS (
                       SELECT 1 FROM jsonb_array_elements(r.bloqueos_detalle) b
                        WHERE b->>'codigo' = %s
                   )
                 ORDER BY f.uuid_cfdi
                """,
                (tenant, _CODIGO_PENDIENTE_CIERRE),
            ).fetchall()
            con.commit()
        if not filas:
            continue
        if presupuesto_segundos is not None and (time.monotonic() - inicio) >= float(presupuesto_segundos):
            interrumpido = True
            pendientes += len(filas)
            break
        ctx = contexto
        if ctx is None:
            ctx = obtener_contexto() if obtener_contexto is not None else _contexto_tenant(dsn, tenant)
        for indice, fila in enumerate(filas):
            if presupuesto_segundos is not None and (time.monotonic() - inicio) >= float(presupuesto_segundos):
                interrumpido = True
                pendientes += len(filas) - indice
                break
            uuid_cfdi = str(fila["uuid_cfdi"])
            _llamar_latido(latido)
            timeout_estado = None
            if presupuesto_segundos is not None:
                timeout_estado = max(
                    0.2, min(8.0, float(presupuesto_segundos) - (time.monotonic() - inicio))
                )
            try:
                resultado = _reauditar_factura_aislada(
                    dsn, tenant, uuid_cfdi, usuario_id, contexto=ctx, permitir_pendiente=True,
                    timeout_estado=timeout_estado,
                )
                if resultado:
                    resueltas += 1
                    detalle.append(resultado)
                else:
                    pendientes += 1
            except Exception as error:  # noqa: BLE001 - si sigue caído, se conserva el provisional
                codigo = str(getattr(error, "codigo", None) or "")
                if codigo in _CODIGOS_CIERRE_DEFINITIVOS:
                    try:
                        retirado = _retirar_regreso_provisional_cierre(dsn, tenant, uuid_cfdi, usuario_id)
                    except Exception:  # noqa: BLE001
                        retirado = False
                    try:
                        pendiente_id = _encolar_pendiente_cierre(dsn, tenant, uuid_cfdi, codigo, usuario_id)
                    except Exception:  # noqa: BLE001
                        pendiente_id = None
                    if pendiente_id is None:
                        pendientes += 1
                        detalle.append({
                            "uuid_cfdi": uuid_cfdi,
                            "pendiente_reintento": True,
                            "motivo_cierre": codigo,
                            "provisional_retirado": bool(retirado),
                            "error": "No se pudo guardar el pendiente de cierre (falta la migración 050b o la factura no existe).",
                        })
                    elif retirado:
                        resueltas += 1
                        retirados += 1
                        detalle.append({
                            "uuid_cfdi": uuid_cfdi,
                            "omitida": True,
                            "motivo_cierre": codigo,
                            "provisional_retirado": True,
                            "pendiente_cierre_id": pendiente_id,
                        })
                    else:
                        pendientes += 1
                        detalle.append({
                            "uuid_cfdi": uuid_cfdi,
                            "pendiente_reintento": True,
                            "motivo_cierre": codigo,
                            "pendiente_cierre_id": pendiente_id,
                            "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                        })
                    continue
                pendientes += 1
                detalle.append({
                    "uuid_cfdi": uuid_cfdi,
                    "pendiente_reintento": True,
                    "motivo_cierre": codigo,
                    "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                })
                restantes = len(filas) - indice - 1
                if codigo == "cierre_no_verificable":
                    pendientes += restantes
                    corte_por_cierre = True
                    interrumpido = True
                    break
                if codigo == "cierre_en_curso":
                    pendientes += restantes
                    break
        if corte_por_cierre or interrumpido:
            break
    return {
        "resueltas": resueltas,
        "pendientes": pendientes,
        "retirados": retirados,
        "interrumpido": interrumpido,
        "corte_por_cierre": corte_por_cierre,
        "detalle": detalle,
    }


def reintentar_pendientes_cierre(
    dsn: str,
    tenant_id: str | None = None,
    usuario_id: Any = None,
    *,
    presupuesto_segundos: float | None = None,
    latido=None,
) -> dict:
    """Ejecuta los complementos encolados por mes cerrado o cierre en curso.

    No toca la factura mientras el periodo siga cerrado o no verificable. En
    cuanto Contabilidad confirma que está abierto, reaudita la factura y marca
    el pendiente como resuelto. Devuelve ``corte_por_cierre`` si Contabilidad
    no responde, para que el ciclo siga con las demás empresas.
    """
    from datetime import date as _date

    inicio = time.monotonic()
    if tenant_id:
        tenants = [str(tenant_id)]
    else:
        with psycopg.connect(dsn) as con:
            tenants = [str(f[0]) for f in con.execute("SELECT id FROM tenants ORDER BY id").fetchall()]
    resueltas = pendientes = 0
    interrumpido = corte_por_cierre = False
    detalle: list[dict] = []
    with psycopg.connect(dsn) as con_tabla:
        tabla = con_tabla.execute("SELECT to_regclass('public.flujo_pendientes_cierre')").fetchone()
        if not tabla or not tabla[0]:
            return {
                "resueltas": 0,
                "pendientes": 0,
                "interrumpido": False,
                "corte_por_cierre": False,
                "migracion_faltante": True,
                "detalle": [],
            }
    for tenant in tenants:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            con.commit()
            filas = con.execute(
                "SELECT id, factura_uuid, periodo_anio, periodo_mes, motivo "
                "  FROM flujo_pendientes_cierre "
                " WHERE tenant_id = %s AND estado = 'pendiente' "
                " ORDER BY CASE WHEN motivo = 'cierre_en_curso' THEN 0 ELSE 1 END, "
                "          periodo_anio DESC, periodo_mes DESC, creado_en, id",
                (tenant,),
            ).fetchall()
            con.commit()
        if not filas:
            continue
        estados: dict[tuple[int, int], dict] = {}
        contexto = None
        for indice, fila in enumerate(filas):
            if presupuesto_segundos is not None and (time.monotonic() - inicio) >= float(presupuesto_segundos):
                interrumpido = True
                pendientes += len(filas) - indice
                break
            clave_periodo = (int(fila["periodo_anio"]), int(fila["periodo_mes"]))
            timeout_estado = None
            if presupuesto_segundos is not None:
                timeout_estado = max(
                    0.2, min(8.0, float(presupuesto_segundos) - (time.monotonic() - inicio))
                )
            if clave_periodo not in estados:
                try:
                    with psycopg.connect(dsn, row_factory=dict_row) as con:
                        con.execute("SET ROLE rol_app")
                        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                        estados[clave_periodo] = estado_periodo(
                            con, tenant, _date(clave_periodo[0], clave_periodo[1], 1),
                            timeout=timeout_estado,
                        )
                        con.commit()
                except Exception as error:  # noqa: BLE001
                    pendientes += len(filas) - indice
                    detalle.append({
                        "uuid_cfdi": str(fila["factura_uuid"]),
                        "pendiente_reintento": True,
                        "error": f"{type(error).__name__}: {error}"[:300],
                    })
                    corte_por_cierre = True
                    break
            estado = estados[clave_periodo].get("estado")
            if estado == "cerrado":
                pendientes += 1
                continue
            if estado == "no_verificable":
                pendientes += len(filas) - indice
                corte_por_cierre = True
                break
            if estado != "abierto":
                pendientes += 1
                continue
            _llamar_latido(latido)
            uuid_cfdi = str(fila["factura_uuid"])
            try:
                if contexto is None:
                    contexto = _contexto_tenant(dsn, tenant)
                resultado = _reauditar_factura_aislada(
                    dsn, tenant, uuid_cfdi, usuario_id, contexto=contexto, permitir_pendiente=False,
                    timeout_estado=timeout_estado,
                )
            except Exception as error:  # noqa: BLE001
                codigo = str(getattr(error, "codigo", None) or "")
                if codigo in ("cierre_en_curso", "cierre_no_verificable", "periodo_cerrado"):
                    try:
                        _actualizar_pendiente_error(dsn, tenant, str(fila["id"]), error)
                    except Exception:  # noqa: BLE001
                        pass
                    pendientes += 1
                    detalle.append({
                        "uuid_cfdi": uuid_cfdi,
                        "pendiente_reintento": True,
                        "motivo_cierre": codigo or None,
                        "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                    })
                    if codigo in ("cierre_en_curso", "cierre_no_verificable"):
                        corte_por_cierre = True
                        pendientes += len(filas) - indice - 1
                        break
                    continue
                # Falla permanente de reauditoría con el periodo abierto: se
                # crea el mismo regreso visible que el camino directo y el
                # pendiente queda atendido para que la factura deje de estar
                # LISTO sin explicación.
                try:
                    respuesta = _resolver_fallo_reauditoria(dsn, tenant, uuid_cfdi, error, usuario_id)
                except Exception as error_resp:  # noqa: BLE001
                    respuesta = {"error": f"{type(error_resp).__name__}: {error_resp}"[:300]}
                if respuesta.get("regreso_revision_id"):
                    _marcar_pendiente_resuelto(dsn, tenant, str(fila["id"]))
                    resueltas += 1
                    detalle.append({"uuid_cfdi": uuid_cfdi, "resuelto": True, **respuesta})
                else:
                    try:
                        _actualizar_pendiente_error(dsn, tenant, str(fila["id"]), error)
                    except Exception:  # noqa: BLE001
                        pass
                    pendientes += 1
                    detalle.append({
                        "uuid_cfdi": uuid_cfdi,
                        "pendiente_reintento": True,
                        "motivo_cierre": codigo or None,
                        "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                    })
                continue
            _marcar_pendiente_resuelto(dsn, tenant, str(fila["id"]))
            resueltas += 1
            detalle.append({"uuid_cfdi": uuid_cfdi, "resuelto": True, "auditoria_id": (resultado or {}).get("auditoria_id")})
        if interrumpido or corte_por_cierre:
            break
    return {
        "resueltas": resueltas,
        "pendientes": pendientes,
        "interrumpido": interrumpido,
        "corte_por_cierre": corte_por_cierre,
        "detalle": detalle,
    }


def reconciliar_listos_historicos(
    dsn: str,
    tenant_id: str | None = None,
    usuario_id: Any = None,
    *,
    omitir_claves: set[str] | None = None,
    crear_regreso_por_fallo: bool = True,
    presupuesto_segundos: float | None = None,
    latido=None,
    progreso=None,
    bloque_avance: int = 25,
) -> dict:
    """Pasada posterior a la migración: reaudita facturas LISTO históricas.

    Atrapa bloqueos previos por complementos malos, cancelaciones o criterios
    que quedaron sin materializar como regreso. No toca XML ni ajustes. Con
    ``crear_regreso_por_fallo=False`` una falla pasajera deja la factura para
    reintento en la siguiente vuelta en lugar de marcarla no verificable.

    Reutiliza un solo contexto de dominio por empresa, late entre facturas y
    puede cortar por tiempo para no acaparar al worker. Las facturas que
    quedaron con un regreso provisional por cierre no verificable se incluyen
    en la siguiente vuelta.
    """
    omitir = {str(k).lower() for k in (omitir_claves or set())}
    inicio = time.monotonic()
    bloque = max(1, int(bloque_avance or 25))
    if tenant_id:
        tenants = [str(tenant_id)]
    else:
        with psycopg.connect(dsn) as con:
            tenants = [str(f[0]) for f in con.execute("SELECT id FROM tenants ORDER BY id").fetchall()]
    total_revisadas = total_regresos = total_omitidas = 0
    errores: list[dict] = []
    procesadas: list[str] = []
    fallidas: list[str] = []
    interrumpida = False
    restantes = 0
    intentos_desde_aviso = 0
    ultimo_aviso = time.monotonic()

    def instantanea() -> dict[str, Any]:
        return {
            "revisadas": total_revisadas,
            "regresos": total_regresos,
            "omitidas_cierre": total_omitidas,
            "errores": list(errores),
            "procesadas": list(procesadas),
            "fallidas": list(fallidas),
        }

    for tenant in tenants:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            con.commit()
            filas = con.execute(
                """
                SELECT f.uuid_cfdi
                  FROM facturas f
                  LEFT JOIN LATERAL (
                      SELECT au.id, au.estado FROM auditorias au
                       WHERE au.tenant_id = f.tenant_id AND au.factura_id = f.id
                       ORDER BY au.ejecutada_en DESC, au.id DESC LIMIT 1
                  ) a ON TRUE
                  LEFT JOIN LATERAL (
                      SELECT am.id, am.valor_nuevo FROM flujo_ajustes_manuales am
                       WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
                         AND am.tipo = 'resultado' AND am.estado = 'vigente'
                       ORDER BY am.creado_en DESC, am.id DESC LIMIT 1
                  ) aj ON TRUE
                  LEFT JOIN LATERAL (
                      SELECT rr.id, rr.bloqueos_detalle FROM flujo_regresos_revision rr
                       WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id
                         AND rr.estado = 'vigente'
                       ORDER BY rr.desde DESC, rr.id DESC LIMIT 1
                  ) r ON TRUE
                 WHERE f.tenant_id = %s
                   AND (
                       r.id IS NULL
                       OR EXISTS (
                           SELECT 1 FROM jsonb_array_elements(r.bloqueos_detalle) b
                            WHERE b->>'codigo' = %s
                       )
                   )
                   AND (a.estado = 'LISTO' OR aj.valor_nuevo = 'LISTO')
                 ORDER BY f.fecha, f.uuid_cfdi
                """,
                (tenant, _CODIGO_PENDIENTE_CIERRE),
            ).fetchall()
            con.commit()
        contexto = None
        for indice, fila in enumerate(filas):
            if presupuesto_segundos is not None and (time.monotonic() - inicio) >= float(presupuesto_segundos):
                interrumpida = True
                restantes += len(filas) - indice
                break
            uuid_cfdi = str(fila["uuid_cfdi"])
            clave_factura = f"{tenant}:{uuid_cfdi.lower()}"
            if clave_factura in omitir:
                continue
            _llamar_latido(latido)
            resultado = None
            fallo = False
            registrada_procesada = False
            omitida_cierre = False
            try:
                if contexto is None:
                    contexto = _contexto_tenant(dsn, tenant)
                resultado = _reauditar_factura_aislada(
                    dsn,
                    tenant,
                    uuid_cfdi,
                    usuario_id,
                    contexto=contexto,
                    permitir_pendiente=True,
                )
            except ErrorPanel as error:
                codigo = str(getattr(error, "codigo", None) or "")
                if codigo in _CODIGOS_CIERRE_DEFINITIVOS:
                    try:
                        _retirar_regreso_provisional_cierre(dsn, tenant, uuid_cfdi, usuario_id)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        _encolar_pendiente_cierre(dsn, tenant, uuid_cfdi, codigo, usuario_id)
                    except Exception:  # noqa: BLE001
                        pass
                    total_omitidas += 1
                    procesadas.append(clave_factura)
                    registrada_procesada = True
                    omitida_cierre = True
                    resultado = None
                elif codigo in _CODIGOS_REINTENTO_CIERRE or crear_regreso_por_fallo:
                    respuesta = _resolver_fallo_reauditoria(dsn, tenant, uuid_cfdi, error, usuario_id)
                    if respuesta.get("regreso_revision_id"):
                        total_regresos += 1
                    if respuesta.get("omitida"):
                        total_omitidas += 1
                        procesadas.append(clave_factura)
                        registrada_procesada = True
                        omitida_cierre = True
                        respuesta = None
                    elif respuesta.get("error") or respuesta.get("pendiente_reintento"):
                        errores.append({"tenant_id": tenant, **respuesta})
                        fallidas.append(clave_factura)
                        fallo = True
                        respuesta = None
                    resultado = respuesta
                else:
                    errores.append({
                        "tenant_id": tenant,
                        "uuid_cfdi": uuid_cfdi,
                        "error": f"{type(error).__name__}: {getattr(error, 'mensaje', error)}"[:300],
                    })
                    fallidas.append(clave_factura)
                    fallo = True
                    resultado = None
            except Exception as error:  # noqa: BLE001 - se aísla por factura
                if crear_regreso_por_fallo:
                    respuesta = _resolver_fallo_reauditoria(dsn, tenant, uuid_cfdi, error, usuario_id)
                    if respuesta.get("regreso_revision_id"):
                        total_regresos += 1
                    if respuesta.get("omitida"):
                        total_omitidas += 1
                        procesadas.append(clave_factura)
                        registrada_procesada = True
                        omitida_cierre = True
                        respuesta = None
                    elif respuesta.get("error") or respuesta.get("pendiente_reintento"):
                        errores.append({"tenant_id": tenant, **respuesta})
                        fallidas.append(clave_factura)
                        fallo = True
                        respuesta = None
                    resultado = respuesta
                else:
                    errores.append({
                        "tenant_id": tenant,
                        "uuid_cfdi": uuid_cfdi,
                        "error": f"{type(error).__name__}: {error}"[:300],
                    })
                    fallidas.append(clave_factura)
                    fallo = True
                    resultado = None
            if resultado is not None:
                if resultado.get("regreso_revision_id"):
                    total_regresos += 1
                if resultado.get("error"):
                    errores.append({"tenant_id": tenant, **resultado})
                    fallidas.append(clave_factura)
                    fallo = True
                    resultado = None
            if not fallo and not registrada_procesada:
                procesadas.append(clave_factura)
            if not omitida_cierre:
                total_revisadas += 1
            intentos_desde_aviso += 1
            ahora = time.monotonic()
            if progreso is not None and (intentos_desde_aviso >= bloque or (ahora - ultimo_aviso) >= 2.0):
                progreso(instantanea())
                intentos_desde_aviso = 0
                ultimo_aviso = ahora
        if interrumpida:
            break
    if progreso is not None and intentos_desde_aviso:
        progreso(instantanea())
    return {
        "revisadas": total_revisadas,
        "regresos": total_regresos,
        "errores": errores,
        "procesadas": procesadas,
        "fallidas": fallidas,
        "omitidas_cierre": total_omitidas,
        "interrumpida": interrumpida,
        "restantes": restantes,
    }


def ejecutar_pasada_posterior_migracion(
    dsn: str,
    tenant_id: str | None = None,
    *,
    presupuesto_segundos: float | None = None,
    latido=None,
    bloque_avance: int = 25,
) -> dict:
    """Corre la reauditoría histórica y deja marca reanudable en la base.

    Guarda avance por bloques y por tiempo. Si falla o se corta el presupuesto,
    deja la marca sin completar para reintentar solo lo pendiente en la
    siguiente vuelta; no repite lo ya procesado.
    """
    if presupuesto_segundos is None:
        try:
            presupuesto_segundos = float(os.environ.get("AUDITORIA_PASADA_PRESUPUESTO_SEGUNDOS", "10"))
        except (TypeError, ValueError):
            presupuesto_segundos = 10.0
    clave = "reauditoria_listos_048" + (f":{tenant_id}" if tenant_id else "")
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SELECT pg_advisory_lock(742049)")
        try:
            fila = con.execute(
                "SELECT detalle FROM flujo_pasadas_panel WHERE clave = %s", (clave,)
            ).fetchone()
            estado: dict[str, Any] = {}
            if fila:
                detalle = fila.get("detalle") or {}
                if isinstance(detalle, str):
                    detalle = json.loads(detalle)
                estado = dict(detalle) if isinstance(detalle, dict) else {}
                if estado.get("completada", True) is not False:
                    return {"omitida": True, "revisadas": 0, "regresos": 0}
            omitir = {str(x).lower() for x in (estado.get("procesadas") or [])}
            intentos = int(estado.get("intentos") or 0)
            base_revisadas = int(estado.get("revisadas") or 0)
            base_regresos = int(estado.get("regresos") or 0)
            con.commit()
            persistidas = set(omitir)
            ultimo_guardado = time.monotonic()

            def guardar_avance(detalle: dict[str, Any]) -> None:
                with psycopg.connect(dsn) as con_avance:
                    con_avance.execute(
                        "INSERT INTO flujo_pasadas_panel (clave, detalle) VALUES (%s, %s::jsonb) "
                        "ON CONFLICT (clave) DO UPDATE SET "
                        "completada_en = now(), detalle = EXCLUDED.detalle",
                        (clave, json.dumps(detalle, ensure_ascii=False)),
                    )
                    con_avance.commit()

            def progreso_parcial(snapshot: dict[str, Any]) -> None:
                nonlocal ultimo_guardado
                actuales = {str(x).lower() for x in (snapshot.get("procesadas") or [])}
                nuevas = actuales - persistidas
                if len(nuevas) < max(1, int(bloque_avance or 25)) and (time.monotonic() - ultimo_guardado) < 2.0:
                    return
                persistidas.update(actuales)
                todas = sorted(persistidas)
                detalle_parcial = {
                    "completada": False,
                    "revisadas": base_revisadas + int(snapshot.get("revisadas") or 0),
                    "regresos": base_regresos + int(snapshot.get("regresos") or 0),
                    "procesadas": todas,
                    "errores": len(snapshot.get("errores") or []),
                    "intentos": intentos + 1,
                    "fallidas": sorted({str(x).lower() for x in (snapshot.get("fallidas") or [])}),
                }
                guardar_avance(detalle_parcial)
                ultimo_guardado = time.monotonic()

            resumen = reconciliar_listos_historicos(
                dsn,
                tenant_id=tenant_id,
                omitir_claves=omitir,
                crear_regreso_por_fallo=False,
                presupuesto_segundos=presupuesto_segundos,
                latido=latido,
                progreso=progreso_parcial,
                bloque_avance=bloque_avance,
            )
            errores = list(resumen.get("errores") or [])
            procesadas = sorted(omitir | {str(x).lower() for x in (resumen.get("procesadas") or [])})
            interrumpida = bool(resumen.get("interrumpida"))
            completada = not errores and not interrumpida
            detalle_nuevo: dict[str, Any] = {
                "completada": completada,
                "revisadas": base_revisadas + int(resumen.get("revisadas") or 0),
                "regresos": base_regresos + int(resumen.get("regresos") or 0),
                "procesadas": procesadas,
                "errores": len(errores),
                "intentos": intentos + 1,
            }
            if errores or interrumpida:
                detalle_nuevo["fallidas"] = sorted(
                    {str(x).lower() for x in (resumen.get("fallidas") or [])}
                )
            guardar_avance(detalle_nuevo)
            return {
                **resumen,
                "omitida": False,
                "completada": completada,
                "intentos": intentos + 1,
            }
        finally:
            try:
                con.rollback()
            except Exception:  # noqa: BLE001
                pass
            con.execute("SELECT pg_advisory_unlock(742049)")


def ejecutar_ciclo_segunda_revision(
    dsn: str,
    *,
    tenant_id: str | None = None,
    hoy=None,
    limite: int = 100,
    presupuesto_segundos: float | None = None,
    latido=None,
) -> dict[str, Any]:
    """Inicia o pone al corriente la auditoría del sistema de la segunda revisión.

    Es idempotente: si la auditoría del sistema o la confirmación vigentes ya
    corresponden a la factura, no crea otra. Filtra en la consulta las que no
    están en LISTO y procesa como máximo ``limite`` auditorías reales por
    vuelta; también corta por tiempo para no acaparar al worker. El contexto de
    dominio se carga una sola vez por empresa y vuelta y se late entre facturas.
    """
    from datetime import date as _date

    try:
        limite_i = int(limite)
    except (TypeError, ValueError):
        limite_i = 100
    limite_i = max(1, min(limite_i, 1000))
    if presupuesto_segundos is None:
        try:
            presupuesto_segundos = float(os.environ.get("AUDITORIA_CICLO_PRESUPUESTO_SEGUNDOS", "10"))
        except (TypeError, ValueError):
            presupuesto_segundos = 10.0
    inicio = time.monotonic()
    agotado = False
    dia_hoy = hoy or calendario_cierre.hoy_mexico()
    with psycopg.connect(dsn) as crudo:
        if tenant_id:
            tenants = [str(tenant_id)]
        else:
            tenants = [str(f[0]) for f in crudo.execute("SELECT id FROM tenants ORDER BY id").fetchall()]
    global _ROTACION_CICLO_TENANTS
    if not tenant_id and len(tenants) > 1:
        offset = _ROTACION_CICLO_TENANTS % len(tenants)
        _ROTACION_CICLO_TENANTS += 1
        tenants = tenants[offset:] + tenants[:offset]
    resumen = {
        "tenants": 0,
        "periodos": 0,
        "candidatas": 0,
        "auditadas": 0,
        "omitidas": 0,
        "errores": 0,
        "restantes": 0,
        "reintentos_pendientes": 0,
        "pendientes_cierre_resueltos": 0,
        "pendientes_cierre": 0,
        "cortes_contabilidad": 0,
        "interrumpido": False,
        "detalle_errores": [],
    }
    for tenant in tenants:
        if agotado:
            break
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            pausa = con.execute(
                "SELECT pausado FROM control_automatico_empresa WHERE tenant_id = %s", (tenant,)
            ).fetchone()
            if pausa and pausa["pausado"]:
                continue
            periodos = con.execute(
                "SELECT DISTINCT EXTRACT(YEAR FROM fecha)::int AS anio, EXTRACT(MONTH FROM fecha)::int AS mes "
                "FROM facturas WHERE tenant_id = %s ORDER BY 1, 2",
                (tenant,),
            ).fetchall()
            con.commit()
        resumen["tenants"] += 1
        contexto_cache: dict[str, Contexto | None] = {"obj": None}

        def obtener_contexto(tenant_actual: str = tenant) -> Contexto:
            if contexto_cache["obj"] is None:
                contexto_cache["obj"] = _contexto_tenant(dsn, tenant_actual)
            return contexto_cache["obj"]  # type: ignore[return-value]

        restante = float(presupuesto_segundos or 0) - (time.monotonic() - inicio)
        if restante <= 0:
            agotado = True
            resumen["interrumpido"] = True
            break
        try:
            reintento = reintentar_reaudiciones_pendientes(
                dsn,
                tenant_id=tenant,
                obtener_contexto=obtener_contexto,
                latido=latido,
                presupuesto_segundos=restante,
            )
            resumen["reintentos_pendientes"] += int(reintento.get("resueltas") or 0)
            if reintento.get("corte_por_cierre"):
                # Contabilidad de esta empresa no responde: se saltan solo sus
                # reintentos y se sigue con las demás dentro del tiempo restante.
                resumen["cortes_contabilidad"] += 1
                resumen["interrumpido"] = True
                continue
            if reintento.get("interrumpido"):
                agotado = True
                resumen["interrumpido"] = True
                break
        except Exception as error:  # noqa: BLE001 - no corta el ciclo normal
            resumen["detalle_errores"].append({"uuid_cfdi": "*", "error": f"reintento: {type(error).__name__}: {error}"[:200]})

        restante = float(presupuesto_segundos or 0) - (time.monotonic() - inicio)
        if restante <= 0:
            agotado = True
            resumen["interrumpido"] = True
            break
        try:
            pendientes_cierre = reintentar_pendientes_cierre(
                dsn,
                tenant_id=tenant,
                latido=latido,
                presupuesto_segundos=restante,
            )
            resumen["pendientes_cierre_resueltos"] += int(pendientes_cierre.get("resueltas") or 0)
            resumen["pendientes_cierre"] += int(pendientes_cierre.get("pendientes") or 0)
            if pendientes_cierre.get("corte_por_cierre"):
                resumen["cortes_contabilidad"] += 1
                resumen["interrumpido"] = True
                continue
            if pendientes_cierre.get("interrumpido"):
                agotado = True
                resumen["interrumpido"] = True
                break
        except Exception as error:  # noqa: BLE001 - no corta el ciclo normal
            resumen["detalle_errores"].append({"uuid_cfdi": "*", "error": f"pendientes_cierre: {type(error).__name__}: {error}"[:200]})

        for periodo in periodos:
            if agotado:
                break
            if (time.monotonic() - inicio) >= float(presupuesto_segundos or 0):
                agotado = True
                resumen["interrumpido"] = True
                break
            a, m = int(periodo["anio"]), int(periodo["mes"])
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                cal = calendario_cierre.calendario(con, tenant, a, m, hoy=dia_hoy)
                if not cal["segunda_revision_iniciada"]:
                    continue
                estado = estado_periodo(con, tenant, _date(a, m, 1))
                if estado.get("estado") == "cerrado":
                    continue
                if estado.get("estado") == "no_verificable" and estado.get("bloquea"):
                    continue
                filas = con.execute(
                    """
                    SELECT f.*
                      FROM facturas f
                      LEFT JOIN LATERAL (
                          SELECT au.estado FROM auditorias au
                           WHERE au.tenant_id = f.tenant_id AND au.factura_id = f.id
                           ORDER BY au.ejecutada_en DESC, au.id DESC LIMIT 1
                      ) a ON TRUE
                      LEFT JOIN LATERAL (
                          SELECT am.valor_nuevo FROM flujo_ajustes_manuales am
                           WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
                             AND am.tipo = 'resultado' AND am.estado = 'vigente'
                           ORDER BY am.creado_en DESC, am.id DESC LIMIT 1
                      ) aj ON TRUE
                     WHERE f.tenant_id = %s AND f.fecha >= %s AND f.fecha < %s
                       AND NOT (
                           COALESCE(UPPER(f.tipo), 'I') = 'T'
                           AND lower(COALESCE(f.procedencia, '')) = 'xml'
                       )
                       AND lower(COALESCE(f.estatus_sat, 'vigente')) = 'vigente'
                       AND NOT EXISTS (
                           SELECT 1 FROM flujo_regresos_revision r
                            WHERE r.tenant_id = f.tenant_id AND r.factura_id = f.id
                              AND r.estado = 'vigente'
                       )
                       AND COALESCE(aj.valor_nuevo, a.estado, 'SIN_AUDITORIA') = 'LISTO'
                     ORDER BY f.fecha, f.uuid_cfdi
                    """,
                    (
                        tenant,
                        _date(a, m, 1),
                        _date(a + 1, 1, 1) if m == 12 else _date(a, m + 1, 1),
                    ),
                ).fetchall()
                evaluados = segunda_revision.evaluar_facturas_lote(
                    con, tenant, [dict(f) for f in filas]
                )
                con.commit()
            resumen["periodos"] += 1
            necesitan: list[str] = []
            for item in evaluados:
                if item.get("exclusion") is not None:
                    continue
                efectivo = item.get("efectivo") or {}
                if (
                    efectivo.get("estado") != "LISTO"
                    or efectivo.get("regreso_revision")
                    or efectivo.get("fuente_estado") == "revision"
                ):
                    continue
                if item.get("sistema") or item.get("revision"):
                    continue
                necesitan.append(str(item["factura"]["uuid_cfdi"]))
            resumen["candidatas"] += len(necesitan)
            lote = necesitan[:limite_i]
            resumen["restantes"] += max(0, len(necesitan) - len(lote))
            for indice_lote, uuid_cfdi in enumerate(lote):
                if (time.monotonic() - inicio) >= float(presupuesto_segundos or 0):
                    agotado = True
                    resumen["interrumpido"] = True
                    resumen["restantes"] += len(lote) - indice_lote
                    break
                _llamar_latido(latido)
                try:
                    resultado = _auditar_sistema_aislada(
                        dsn,
                        tenant,
                        uuid_cfdi,
                        contexto=obtener_contexto(),
                    )
                    if resultado and not resultado.get("omitida"):
                        resumen["auditadas"] += 1
                    elif resultado and resultado.get("omitida"):
                        resumen["omitidas"] += 1
                except ErrorPanel as error:
                    if error.codigo in ("no_listo", "factura_excluida"):
                        continue
                    if error.codigo in _CODIGOS_CIERRE:
                        resumen["restantes"] += len(lote) - indice_lote
                        resumen["detalle_errores"].append({
                            "uuid_cfdi": uuid_cfdi,
                            "error": f"cierre no verificable: {error.codigo}",
                        })
                        break
                    resumen["errores"] += 1
                    resumen["detalle_errores"].append({"uuid_cfdi": uuid_cfdi, "error": error.mensaje[:200]})
                except Exception as error:  # noqa: BLE001
                    resumen["errores"] += 1
                    resumen["detalle_errores"].append({"uuid_cfdi": uuid_cfdi, "error": f"{type(error).__name__}: {error}"[:200]})
            if agotado:
                break
    return resumen


def _error_calendario(error: Exception) -> ErrorPanel:
    return ErrorPanel(
        getattr(error, "mensaje", str(error)),
        getattr(error, "status", 400),
        getattr(error, "codigo", "calendario_invalido"),
    )


def _empresa_pausada(con, tenant_id: str) -> bool:
    fila = con.execute(
        "SELECT pausado FROM control_automatico_empresa WHERE tenant_id = %s",
        (str(tenant_id),),
    ).fetchone()
    return bool(fila and fila["pausado"])


def _hallazgos_revision(revision) -> list[dict]:
    return [
        {
            "gate": gate.codigo,
            "codigo": h.codigo,
            "gravedad": h.gravedad,
            "mensaje": h.mensaje,
            "esperado": h.esperado,
            "encontrado": h.encontrado,
            "causante": getattr(h, "causante", None),
        }
        for gate in revision.gates
        for h in gate.hallazgos
    ]


def _auditar_sistema_en_transaccion(
    con,
    tenant_id: str,
    factura: dict[str, Any],
    usuario_id: Any = None,
    *,
    contexto: Contexto | None = None,
) -> dict[str, Any] | None:
    """Reaudita la factura con el sistema y guarda el resultado del segundo paso.

    Debe llamarse con la fila de la factura bloqueada. No confirma: la
    confirmación de la persona es un acto separado. Si ya existe una segunda
    revisión completa vigente o no aplica, devuelve None.
    """
    from bitacora import registrar_evento

    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(
        automatico,
        vigentes,
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
        version_factura=factura.get("xml_hash"),
    )
    if segunda_revision.vigente_valida(
        con, tenant_id, factura, automatico=automatico, ajustes=vigentes, regreso=regreso
    ):
        return None
    if efectivo.get("estado") != "LISTO" or regreso or efectivo.get("fuente_estado") == "revision":
        return None
    if segunda_revision.motivo_exclusion(factura, efectivo, con=con, tenant_id=tenant_id):
        return None
    existente = segunda_revision.auditoria_sistema_valida(
        con, tenant_id, factura, automatico=automatico, ajustes=vigentes, regreso=regreso
    )
    if existente:
        return {
            "ok": True,
            "omitida": True,
            "auditoria_sistema": segunda_revision.auditoria_sistema_publica(existente),
        }

    datos_factura = dict(factura)
    datos_factura["procedencia"] = _procedencia_para_reproceso(con, tenant_id, datos_factura)
    factura_dom = _factura_dominio(con, datos_factura)
    revision = auditar(
        factura_dom,
        contexto if contexto is not None else _contexto_dominio(con, tenant_id),
        setup=Setup(),
    )
    anterior = con.execute(
        "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura["id"])),
    ).fetchone()
    previa_estado = anterior["estado"] if anterior else None
    decisiones_previas: list[dict] = []
    if anterior:
        filas_decision = con.execute(
            "SELECT btrim(gate) AS gate, codigo, mensaje, esperado, encontrado, "
            "estado, nota, actualizado_por, actualizado_en FROM hallazgos "
            "WHERE tenant_id = %s AND auditoria_id = %s "
            "AND (estado <> 'abierto' OR (nota IS NOT NULL AND btrim(nota) <> ''))",
            (str(tenant_id), str(anterior["id"])),
        ).fetchall()
        decisiones_previas = [dict(d) for d in filas_decision]
    guardados, auditoria_id, arrastrados = _guardar_revision(
        con, tenant_id, factura["id"], revision, decisiones_previas
    )

    # Una nueva pasada del sistema invalida la constancia anterior de
    # confirmación y cualquier auditoría de sistema previa; luego se guarda la
    # nueva. Si el resultado no cambió, el LISTO manual vigente se conserva.
    segunda_revision.invalidar_segunda_revision(
        con, tenant_id, factura["id"], "Se repite la auditoría del sistema para la segunda revisión",
        usuario_id=usuario_id,
    )
    segunda_revision.invalidar_auditoria_sistema(
        con, tenant_id, factura["id"], "Se repite la auditoría del sistema para la segunda revisión",
        usuario_id=usuario_id,
    )
    hallazgos = _hallazgos_revision(revision)
    bloqueos_rev = [h for h in hallazgos if h.get("gravedad") == "BLOQUEO"]
    bloqueos_vig = hallazgos_con_vigencia({"hallazgos": bloqueos_rev}, datos_factura.get("estatus_sat"))
    regreso_id = registrar_regreso_tras_auditoria(
        con, tenant_id, datos_factura, auditoria_id, bloqueos_vig, previa_estado,
    )

    automatico2 = auditoria_automatica(con, tenant_id, factura["id"])
    regreso2 = regreso_vigente(con, tenant_id, factura["id"])
    efectivo2 = resultado_efectivo(
        automatico2,
        vigentes,
        estatus_sat=datos_factura.get("estatus_sat"),
        regreso=regreso2,
        version_factura=datos_factura.get("xml_hash"),
    )
    huella_resultado = segunda_revision.huella_efectiva(
        con, tenant_id, datos_factura, automatico=automatico2, ajustes=vigentes, regreso=regreso2
    )
    huella_factura = segunda_revision.huella_factura(datos_factura)
    listo = (
        efectivo2.get("estado") == "LISTO"
        and not regreso2
        and efectivo2.get("fuente_estado") != "revision"
        and not segunda_revision.motivo_exclusion(datos_factura, efectivo2, con=con, tenant_id=tenant_id)
    )
    fila = con.execute(
        """
        INSERT INTO flujo_segunda_revision_auditoria (
            tenant_id, factura_id, factura_uuid, auditoria_id, version_reglas,
            resultado, resultado_efectivo, hallazgos, bloqueos,
            huella_resultado, huella_factura, estado
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
        RETURNING *
        """,
        (
            str(tenant_id),
            str(factura["id"]),
            factura["uuid_cfdi"],
            str(auditoria_id) if auditoria_id else None,
            segunda_revision.VERSION_REGLAS,
            revision.estado,
            efectivo2.get("estado"),
            json.dumps(hallazgos, ensure_ascii=False, default=str),
            json.dumps(bloqueos_vig, ensure_ascii=False, default=str),
            huella_resultado,
            huella_factura,
            "vigente" if listo else "bloqueada",
        ),
    ).fetchone()
    registrar_evento(
        con,
        tenant_id,
        usuario_id,
        "panel_segunda_revision_sistema",
        {
            "uuid_cfdi": factura["uuid_cfdi"],
            "auditoria_sistema_id": str(fila["id"]),
            "auditoria_id": str(auditoria_id) if auditoria_id else None,
            "version_reglas": segunda_revision.VERSION_REGLAS,
            "resultado": revision.estado,
            "resultado_efectivo": efectivo2.get("estado"),
            "estado_auditoria_sistema": fila["estado"],
            "regreso_revision_id": regreso_id,
            "hallazgos_guardados": guardados,
            "decisiones_arrastradas": arrastrados,
        },
    )
    return {
        "ok": True,
        "omitida": False,
        "auditoria_sistema": segunda_revision.auditoria_sistema_publica(dict(fila)),
        "resultado_efectivo": efectivo2,
        "regreso_revision_id": regreso_id,
    }


def _auditar_sistema_aislada(
    dsn: str,
    tenant_id: str,
    uuid_cfdi: str,
    usuario_id: Any = None,
    *,
    contexto: Contexto | None = None,
) -> dict[str, Any] | None:
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
        con.commit()
        with con.transaction():
            fila = con.execute(
                "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                (str(tenant_id), uuid_cfdi),
            ).fetchone()
            if not fila:
                return None
            exigir_periodo_abierto(con, tenant_id, fila.get("fecha"))
            return _auditar_sistema_en_transaccion(
                con, tenant_id, dict(fila), usuario_id, contexto=contexto
            )


def asegurar_auditoria_sistema(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    rol: str | None,
    uuid_cfdi: str,
    *,
    motivo: str = "",
) -> dict[str, Any]:
    """Pide o reutiliza la auditoría del sistema para la segunda revisión."""
    if not segunda_revision.permitir_segunda_revision(rol):
        raise ErrorPanel(
            "Tu rol no puede solicitar la auditoría del sistema para la segunda revisión; solo administrador o fiscalista.",
            403,
            "rol_sin_permiso",
        )
    rechazar_nulo(motivo, "El motivo")
    uuid_cfdi = validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    try:
        calendario_cierre.exigir_ventana_iniciada(con, tenant_id, factura["fecha"].year, factura["fecha"].month)
    except calendario_cierre.ErrorCalendario as error:
        raise _error_calendario(error) from error
    if _empresa_pausada(con, tenant_id):
        raise ErrorPanel(
            "La empresa está en pausa; la segunda revisión automática espera a que se quite la pausa.",
            409,
            "empresa_pausada",
        )
    resultado = _auditar_sistema_en_transaccion(con, tenant_id, factura, usuario_id)
    if resultado is None:
        automatico = auditoria_automatica(con, tenant_id, factura["id"])
        vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
        regreso = regreso_vigente(con, tenant_id, factura["id"])
        efectivo = resultado_efectivo(
            automatico, vigentes, estatus_sat=factura.get("estatus_sat"),
            regreso=regreso, version_factura=factura.get("xml_hash"),
        )
        if efectivo.get("estado") != "LISTO" or regreso or efectivo.get("fuente_estado") == "revision":
            raise ErrorPanel(
                "Solo se puede auditar para la segunda revisión una factura en LISTO y sin bloqueos posteriores sin revisar.",
                409,
                "no_listo",
            )
        if segunda_revision.motivo_exclusion(factura, efectivo, con=con, tenant_id=tenant_id):
            raise ErrorPanel("La factura está excluida de la segunda revisión por cancelada o traslado.", 409, "factura_excluida")
        confirmacion = segunda_revision.segunda_revision_vigente(con, tenant_id, factura["id"])
        return {
            "ok": True,
            "omitida": True,
            "segunda_revision_completa": True,
            "auditoria_sistema": segunda_revision.auditoria_sistema_publica(
                segunda_revision.auditoria_sistema_vigente(con, tenant_id, factura["id"])
            ),
            "segunda_revision": segunda_revision.segunda_revision_publica(confirmacion),
            "resultado_efectivo": efectivo,
        }
    resultado["factura"] = {
        "id": str(factura["id"]),
        "uuid_cfdi": factura["uuid_cfdi"],
        "fecha": iso(factura.get("fecha")),
    }
    return resultado


def otorgar_segunda_revision(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    rol: str | None,
    uuid_cfdi: str,
    *,
    motivo: str = "",
) -> dict[str, Any]:
    """Confirma la segunda revisión: persona autorizada distinta de la primera.

    Antes debe existir la auditoría vigente del sistema para la versión actual
    de la factura. La persona no puede ser quien dio el primer LISTO cuando
    ese primer LISTO fue manual. Si hay bloqueos aceptados con motivo en la
    primera revisión, la segunda persona escribe su propio motivo.
    """
    if not segunda_revision.permitir_segunda_revision(rol):
        raise ErrorPanel(
            "Tu rol no puede dar el segundo LISTO; solo administrador o fiscalista.",
            403,
            "rol_sin_permiso",
        )
    rechazar_nulo(motivo, "El motivo")
    limpio = (motivo or "").strip()[:500]
    uuid_cfdi = validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    uuid_cfdi = factura["uuid_cfdi"]
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    try:
        calendario_cierre.exigir_ventana_iniciada(con, tenant_id, factura["fecha"].year, factura["fecha"].month)
    except calendario_cierre.ErrorCalendario as error:
        raise _error_calendario(error) from error

    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(
        automatico, vigentes, estatus_sat=factura.get("estatus_sat"),
        regreso=regreso, version_factura=factura.get("xml_hash"),
    )
    if efectivo.get("estado") != "LISTO" or regreso or efectivo.get("fuente_estado") == "revision":
        raise ErrorPanel(
            "Solo se puede dar el segundo LISTO a una factura en LISTO y sin bloqueos posteriores sin revisar.",
            409,
            "no_listo",
        )
    if segunda_revision.motivo_exclusion(factura, efectivo, con=con, tenant_id=tenant_id):
        raise ErrorPanel("La factura está excluida de la segunda revisión por cancelada o traslado.", 409, "factura_excluida")

    primer = segunda_revision.primer_listo(con, tenant_id, factura, automatico, vigentes)
    permitido, codigo = segunda_revision.puede_confirmar_persona(rol, primer, usuario_id)
    if not permitido:
        if codigo == "misma_persona":
            raise ErrorPanel(
                "La segunda revisión debe confirmarla una persona distinta de quien dio el primer LISTO. "
                "Si eres la única persona autorizada, el mes no se podrá cerrar hasta que haya otra persona.",
                403,
                "misma_persona",
            )
        if codigo == "sin_primer_listo":
            raise ErrorPanel("La factura no tiene un primer LISTO vigente.", 409, "no_listo")
        raise ErrorPanel("Tu rol no puede dar el segundo LISTO; solo administrador o fiscalista.", 403, "rol_sin_permiso")

    sistema = segunda_revision.auditoria_sistema_valida(
        con, tenant_id, factura, automatico=automatico, ajustes=vigentes, regreso=regreso
    )
    if not sistema:
        raise ErrorPanel(
            "El sistema todavía no ha reauditado esta factura para la segunda revisión, o la factura cambió después de esa auditoría. "
            "Espera la reauditoría automática o solicítala antes de confirmar.",
            409,
            "sin_auditoria_sistema",
        )

    bloqueos_actuales = [
        h for h in hallazgos_con_vigencia(automatico, factura.get("estatus_sat"))
        if h.get("gravedad") == "BLOQUEO"
    ]
    requiere_motivo = bool(bloqueos_actuales) or bool(
        next(
            (a for a in vigentes if a.get("tipo") == "resultado" and a.get("valor_nuevo") == "LISTO"),
            None,
        )
    )
    if requiere_motivo:
        if len(limpio) < 5:
            raise ErrorPanel(
                "Esta factura tiene una aceptación con motivo en la primera revisión; escribe el motivo propio de la segunda persona (al menos 5 caracteres).",
                400,
                "motivo_requerido",
            )
        motivo_primero = " ".join(str((primer or {}).get("motivo") or "").split()).lower()
        if motivo_primero and " ".join(limpio.split()).lower() == motivo_primero:
            raise ErrorPanel(
                "El motivo de la segunda persona se escribe aparte; no copies el motivo de la primera revisión.",
                400,
                "motivo_no_propio",
            )

    existente = segunda_revision.segunda_revision_vigente(con, tenant_id, factura["id"])
    if existente and segunda_revision.vigente_valida(
        con, tenant_id, factura, automatico=automatico, ajustes=vigentes, regreso=regreso
    ):
        raise ErrorPanel(
            "Esta factura ya cuenta con su segunda revisión vigente.",
            409,
            "segunda_revision_existente",
        )
    if existente:
        segunda_revision.invalidar_segunda_revision(
            con, tenant_id, factura["id"], "La confirmación anterior ya no correspondía a la versión o resultado actual",
        )
    usuario = usuario_publico(con, usuario_id)
    huella = segunda_revision.huella_efectiva(
        con, tenant_id, factura, automatico=automatico, ajustes=vigentes, regreso=regreso
    )
    huella_factura = segunda_revision.huella_factura(factura)
    fila = con.execute(
        """
        INSERT INTO flujo_segunda_revision (
            tenant_id, factura_id, factura_uuid, origen, otorgado_por,
            otorgado_por_email, otorgado_por_nombre, motivo, huella_resultado,
            huella_factura, auditoria_sistema_id, sistema_version_reglas,
            sistema_ejecutada_en, sistema_resultado, estado
        ) VALUES (%s, %s, %s, 'usuario', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'vigente')
        RETURNING *
        """,
        (
            str(tenant_id),
            str(factura["id"]),
            factura["uuid_cfdi"],
            str(usuario_id) if usuario_id else None,
            usuario.get("email"),
            usuario.get("nombre"),
            limpio or None,
            huella,
            huella_factura,
            str(sistema["id"]),
            sistema.get("version_reglas"),
            sistema.get("ejecutada_en"),
            sistema.get("resultado_efectivo") or sistema.get("resultado"),
        ),
    ).fetchone()
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_segunda_revision_otorgada",
        {
            "segunda_revision_id": str(fila["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "motivo": limpio or None,
            "huella_resultado": huella,
            "auditoria_sistema_id": str(sistema["id"]),
            "primer_listo": {
                "origen": (primer or {}).get("origen"),
                "usuario_id": (primer or {}).get("usuario_id"),
            },
        },
    )
    return {
        "ok": True,
        "segunda_revision": segunda_revision.segunda_revision_publica(dict(fila)),
        "auditoria_sistema": segunda_revision.auditoria_sistema_publica(dict(sistema)),
        "factura": {
            "id": str(factura["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "fecha": iso(factura.get("fecha")),
            "total": texto(factura.get("total")),
            "moneda": factura.get("moneda"),
        },
    }


def listar_segunda_revision(
    con,
    tenant_id: str,
    anio: int | None,
    mes: int | None,
    *,
    solo_faltan: bool = False,
    pagina: int = 1,
    limite: int = 100,
    hoy=None,
) -> dict[str, Any]:
    from paneles import limites_periodo

    periodo = periodo_valido(anio, mes)
    if not periodo:
        raise ErrorPanel("Indica año y mes para consultar la segunda revisión.", 400, "periodo_incompleto")
    if isinstance(pagina, bool) or isinstance(limite, bool):
        raise ErrorPanel("La paginación no es válida.", 400, "paginacion_invalida")
    try:
        pagina_i, limite_i = int(pagina), int(limite)
    except (TypeError, ValueError) as error:
        raise ErrorPanel("La paginación no es válida.", 400, "paginacion_invalida") from error
    if pagina_i < 1 or not (1 <= limite_i <= 500):
        raise ErrorPanel("La página debe ser 1 o mayor y el límite estar entre 1 y 500.", 400, "paginacion_invalida")
    inicio, fin = limites_periodo(*periodo)
    cal = calendario_cierre.calendario(con, tenant_id, periodo[0], periodo[1], hoy=hoy)
    filas = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s AND fecha >= %s AND fecha < %s "
        "ORDER BY fecha, uuid_cfdi",
        (str(tenant_id), inicio, fin),
    ).fetchall()
    evaluados = segunda_revision.evaluar_facturas_lote(
        con, tenant_id, [dict(f) for f in filas]
    )
    facturas = []
    excluidas_todas = []
    con_revision = 0
    faltan = 0
    pendientes_confirmar = 0
    en_revision_count = 0
    listas_confirmar = 0
    for item in evaluados:
        factura = item["factura"]
        efectivo = item["efectivo"]
        exclusion = item["exclusion"]
        if exclusion:
            excluidas_todas.append({
                "id": str(factura["id"]),
                "uuid_cfdi": factura["uuid_cfdi"],
                "rfc_emisor": factura["rfc_emisor"],
                "nombre_emisor": factura["nombre_emisor"],
                "fecha": iso(factura.get("fecha")),
                "total": texto(factura.get("total")),
                "moneda": factura.get("moneda"),
                "estado_efectivo": efectivo.get("estado"),
                "motivo_exclusion": exclusion,
            })
            continue
        sistema = item["sistema"]
        revision = item["revision"]
        primer = item["primer"]
        bloqueos = item["bloqueos"]
        motivo = item["motivo"]
        if motivo == "en_revision":
            en_revision_count += 1
        if motivo == "sin_confirmacion":
            listas_confirmar += 1
        if revision:
            con_revision += 1
        else:
            faltan += 1
            if motivo == "sin_confirmacion":
                pendientes_confirmar += 1
        facturas.append({
            "id": str(factura["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "rfc_emisor": factura["rfc_emisor"],
            "nombre_emisor": factura["nombre_emisor"],
            "fecha": iso(factura.get("fecha")),
            "total": texto(factura.get("total")),
            "moneda": factura.get("moneda"),
            "estado_efectivo": efectivo.get("estado"),
            "fuente_estado": efectivo.get("fuente_estado"),
            "segunda_revision": segunda_revision.segunda_revision_publica(revision),
            "auditoria_sistema": segunda_revision.auditoria_sistema_publica(sistema),
            "primer_listo": {
                "origen": (primer or {}).get("origen"),
                "usuario": {
                    "id": (primer or {}).get("usuario_id"),
                    "email": (primer or {}).get("email"),
                    "nombre": (primer or {}).get("nombre"),
                } if primer else None,
                "motivo": (primer or {}).get("motivo"),
            } if primer else None,
            "requiere_motivo_confirmacion": bool(bloqueos) or any(
                a.get("tipo") == "resultado" and a.get("valor_nuevo") == "LISTO"
                for a in item["ajustes"]
            ),
            "bloqueos_pendientes": len(bloqueos),
            "lista_para_confirmar": bool(sistema and not revision and motivo == "sin_confirmacion"),
            "falta": revision is None,
            "motivo": motivo,
            "atrasada": bool(revision is None and cal["cierre_vencido"]),
        })
    total_requeridas = len(facturas)
    visibles = [f for f in facturas if f["falta"]] if solo_faltan else facturas
    total_filtrado = len(visibles)
    paginas = (total_filtrado + limite_i - 1) // limite_i if total_filtrado else 0
    if paginas and pagina_i > paginas:
        pagina_i = paginas
    desde = (pagina_i - 1) * limite_i
    pagina_facturas = visibles[desde:desde + limite_i]
    excluidas = excluidas_todas[:limite_i]
    return {
        "periodo": {"anio": periodo[0], "mes": periodo[1]},
        "total": total_requeridas,
        "total_facturas": total_requeridas + len(excluidas_todas),
        "con_segunda_revision": con_revision,
        "faltan": faltan,
        "porcentaje": round((con_revision / total_requeridas * 100), 2) if total_requeridas else 0.0,
        "pendientes_confirmar": pendientes_confirmar,
        "listas_para_confirmar": listas_confirmar,
        "en_revision": en_revision_count,
        "atrasadas": sum(1 for f in facturas if f["atrasada"]),
        "excluidas": excluidas,
        "numero_excluidas": len(excluidas_todas),
        "solo_faltan": bool(solo_faltan),
        "calendario": cal,
        "dias_restantes": cal["dias_restantes"],
        "fecha_prevista": cal["fecha_prevista"],
        "inicio_segunda_revision": cal["inicio_segunda_revision"],
        "segunda_revision_iniciada": cal["segunda_revision_iniciada"],
        "pagina": pagina_i,
        "limite": limite_i,
        "paginas": paginas,
        "total_filtrado": total_filtrado,
        "paginacion": {
            "pagina": pagina_i,
            "limite": limite_i,
            "total": total_filtrado,
            "paginas": paginas,
            "desde": desde + 1 if pagina_facturas else 0,
            "hasta": desde + len(pagina_facturas),
        },
        "excluidas_mostradas": len(excluidas),
        "facturas": pagina_facturas,
    }


# ---------------------------------------------------------------------------
# Reproceso de una factura desde una etapa (lo ejecuta el worker)
# ---------------------------------------------------------------------------

def _impuesto_dominio(fila: dict) -> ImpuestoConcepto:
    factor = str(fila["tipo_factor"])
    tasa = Decimal(str(fila["tasa_o_cuota"])) if fila.get("tasa_o_cuota") is not None else None
    importe = Decimal(str(fila["importe"])) if fila.get("importe") is not None else None
    return ImpuestoConcepto(
        tipo=str(fila["tipo"]),
        impuesto=str(fila["impuesto"]),
        base=Decimal(str(fila["base"])),
        tipo_factor=factor,
        tasa_o_cuota=tasa,
        importe=importe,
    )


_CLASES_PROCEDENCIA = {"xml": "xml", "excel": "excel", "csv": "csv", "pdf": "pdf", "imagen": "ocr"}


def _es_excel(datos: bytes) -> bool:
    if datos[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(datos)) as paquete:
            return "xl/workbook.xml" in paquete.namelist()
    except zipfile.BadZipFile:
        return False


def _uuid_en_documento(clase: str, nombre: str, datos: bytes, uuid_cfdi: str) -> bool:
    objetivo = uuid_cfdi.strip().lower()
    if not objetivo:
        return False
    if clase == "excel":
        try:
            from tabular import leer_xlsx

            for hoja in leer_xlsx(datos):
                for fila in hoja.filas:
                    for valor in fila.values():
                        if objetivo in str(valor or "").lower():
                            return True
        except Exception:  # noqa: BLE001 - si no se puede leer, no se afirma que coincide
            return False
        return False
    if clase == "csv":
        try:
            from tabular import leer_csv

            hoja = leer_csv(datos)
            for fila in hoja.filas:
                for valor in fila.values():
                    if objetivo in str(valor or "").lower():
                        return True
            return objetivo in datos.decode("utf-8", "ignore").lower()
        except Exception:  # noqa: BLE001
            return False
    return objetivo.encode("ascii", "ignore") in datos.lower()


def _entradas_documento(nombre: str, datos: bytes) -> list[tuple[str, bytes, str]]:
    """Devuelve documentos hoja/XML/PDF dentro de un archivo guardado.

    Un .xlsx es un ZIP por dentro, pero es un solo documento: se reconoce antes
    de abrirlo como paquete. Un ZIP de lote sí se recorre entrada por entrada.
    """
    if _es_excel(datos):
        return [(nombre, datos, "excel")]
    if datos[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(datos)) as paquete:
                salida: list[tuple[str, bytes, str]] = []
                for info in paquete.infolist():
                    if info.is_dir() or info.file_size > 60 * 1024 * 1024:
                        continue
                    with paquete.open(info) as manejador:
                        contenido = manejador.read(60 * 1024 * 1024 + 1)
                    if _es_excel(contenido):
                        salida.append((info.filename, contenido, "excel"))
                        continue
                    clase = cargador.clasificar(info.filename, contenido)
                    if clase in _CLASES_PROCEDENCIA:
                        salida.append((info.filename, contenido, clase))
                return salida
        except zipfile.BadZipFile:
            pass
    clase = cargador.clasificar(nombre, datos)
    if clase in _CLASES_PROCEDENCIA:
        return [(nombre, datos, clase)]
    return []


def _clase_por_nombre(nombre: str) -> str | None:
    """Clase que dice la extensión; None si no basta para saberlo (ZIP u otra)."""
    extension = "." + nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
    if extension in cargador.EXT_XML:
        return "xml"
    if extension in cargador.EXT_PDF:
        return "pdf"
    if extension in cargador.EXT_IMAGEN:
        return "ocr"
    if extension in cargador.EXT_HOJA:
        return "csv" if extension in (".csv", ".tsv") else "excel"
    return None


def _candidatos_guardados(con, tenant_id: str, fila: dict, problemas: list[dict] | None = None) -> list[dict]:
    """Documentos guardados que podrían ser el original de la factura.

    ``problemas`` recibe los originales registrados que faltan, no se pudieron
    leer o cambiaron, para que quien llama lo diga en vez de omitirlos.

    De un original cambiado sólo vale el documento que siga siendo, byte por
    byte, el de la factura (``xml_hash``). Si no lo trae, queda nada más la clase
    que indica el nombre con el que se recibió.
    """
    xml_hash = str(fila.get("xml_hash") or "").strip().lower()
    uuid_cfdi = str(fila.get("uuid_cfdi") or "").strip()
    trabajos = con.execute(
        """
        SELECT t.id, t.parametros, t.estado, t.sha256
          FROM trabajos t
         WHERE t.tenant_id = %s AND t.tipo = 'importacion'
           AND t.estado <> 'fallido'
           AND (
             (%s <> '' AND lower(COALESCE(t.sha256, '')) = %s)
             OR t.resultado->>'importacion_id' IN (
                SELECT ia.importacion_id::text FROM importacion_archivos ia
                 WHERE ia.tenant_id = %s AND lower(COALESCE(ia.uuid_cfdi, '')) = lower(%s)
                   AND COALESCE(ia.estado, '') NOT IN ('ERROR_BD', 'DESCARTADO', 'FALLIDO')
                   AND COALESCE(ia.motivo, '') NOT ILIKE 'duplicado exacto%%'
                   AND COALESCE(ia.motivo, '') NOT ILIKE 'superado por %%'
                   AND COALESCE(ia.motivo, '') NOT ILIKE 'mismo CFDI que %%'
             )
           )
         ORDER BY t.creado_en DESC
         LIMIT 50
        """,
        (str(tenant_id), xml_hash, xml_hash, str(tenant_id), uuid_cfdi),
    ).fetchall()
    candidatos: list[dict] = []
    for trabajo in trabajos:
        parametros = trabajo.get("parametros") or {}
        if isinstance(parametros, str):
            try:
                parametros = json.loads(parametros)
            except json.JSONDecodeError:
                continue
        ruta_relativa = parametros.get("ruta_relativa") if isinstance(parametros, dict) else None
        if not ruta_relativa:
            continue
        nombre_archivo = str(ruta_relativa).rsplit("/", 1)[-1]
        problema = {"archivo": parametros.get("nombre_original") or nombre_archivo, "trabajo_id": str(trabajo["id"])}
        try:
            datos_archivo = almacen.leer(str(ruta_relativa))
        except FileNotFoundError:
            if problemas is not None:
                problemas.append({**problema, "estado": "ausente"})
            continue
        except almacen.ErrorAlmacen:
            if problemas is not None:
                problemas.append({**problema, "estado": "sin_respuesta"})
            continue
        except (ValueError, OSError):
            if problemas is not None:
                problemas.append({**problema, "estado": "ilegible"})
            continue
        esperada = str(trabajo.get("sha256") or "").strip().lower()
        if esperada and almacen.huella(datos_archivo) != esperada:
            if problemas is not None:
                problemas.append({**problema, "estado": "alterado"})
            try:
                exacta = next((
                    _CLASES_PROCEDENCIA.get(clase) for _, datos, clase in _entradas_documento(nombre_archivo, datos_archivo)
                    if xml_hash and hashlib.sha256(datos).hexdigest() == xml_hash
                ), None)
            except Exception:  # noqa: BLE001 - lo que quedó en su lugar puede estar dañado
                exacta = None
            candidatos.append({
                "alterado": exacta is None,
                "clase_final": exacta or _clase_por_nombre(nombre_archivo),
                "coincide_hash": exacta is not None,
                "uuid_presente": False,
                "sospechoso": False,
            })
            continue
        for nombre, datos, clase in _entradas_documento(nombre_archivo, datos_archivo):
            digest = hashlib.sha256(datos).hexdigest()
            candidatos.append({
                "clase": clase,
                "clase_final": _CLASES_PROCEDENCIA.get(clase),
                "coincide_hash": bool(xml_hash) and digest == xml_hash,
                "uuid_presente": _uuid_en_documento(clase, nombre, datos, uuid_cfdi),
                "sospechoso": clase == "xml" and not (bool(xml_hash) and digest == xml_hash),
            })
    return candidatos


def _recuperar_procedencia_guardada(
    con, tenant_id: str, fila: dict, problemas: list[dict] | None = None
) -> str | None:
    """Recupera el origen real del archivo original sin adivinar.

    Orden: primero el documento cuyo sha256 coincide con xml_hash (el XML
    original); si no hay, hojas/CSV/PDF cuyo folio aparezca en sus filas, solo
    si no hay ambigüedad ni un XML sustituido. Un original cambiado no cuenta
    como prueba, y si era de otra clase deja duda. Ante duda devuelve None (409).
    Si el almacén no respondió y lo leído no basta, lanza ``AlmacenSinRespuesta``.
    """
    problemas = problemas if problemas is not None else []
    candidatos = _candidatos_guardados(con, tenant_id, fila, problemas)
    for candidato in candidatos:
        if candidato["coincide_hash"] and candidato["clase_final"]:
            return candidato["clase_final"]
    for problema in problemas:
        if problema["estado"] == "sin_respuesta":
            raise AlmacenSinRespuesta(problema["archivo"])
    if any(c.get("sospechoso") for c in candidatos):
        return None
    validos = {
        c["clase_final"]
        for c in candidatos
        if c.get("clase_final") in ("excel", "csv", "pdf", "ocr") and c.get("uuid_presente")
    }
    alterados = {c["clase_final"] for c in candidatos if c.get("alterado")}
    if len(validos) == 1 and alterados <= validos:
        return next(iter(validos))
    return None


def _mensaje_originales(problemas: list[dict]) -> str:
    textos = {
        "ausente": "se recibió, pero ya no está en el almacén",
        "alterado": "está en el almacén, pero ya no es el mismo que se recibió",
        "ilegible": "se recibió, pero el almacén no lo pudo leer",
    }
    vistos = list(dict.fromkeys((p["archivo"], p["estado"]) for p in problemas))
    partes = [f"«{archivo}» {textos[estado]}" for archivo, estado in vistos[:5]]
    if len(vistos) > 5:
        partes.append(f"y {len(vistos) - 5} más")
    return (
        "No se puede saber si esta factura vino de XML, Excel, CSV o PDF porque falta su archivo original: "
        + "; ".join(partes)
        + ". Vuelve a subir el mismo archivo y reintenta el reproceso; no se creó una auditoría nueva."
    )


def _procedencia_para_reproceso(con, tenant_id: str, fila: dict) -> str:
    """Procedencia real para reprocesar; 409 si no se puede saber, 503 si el almacén no responde."""
    actual = fila.get("procedencia")
    if actual:
        return str(actual).strip().lower()
    if fila.get("desglose_impuestos"):
        return "xml"
    problemas: list[dict] = []
    recuperada = _recuperar_procedencia_guardada(con, tenant_id, fila, problemas)
    if recuperada:
        con.execute(
            "UPDATE facturas SET procedencia = %s WHERE tenant_id = %s AND id = %s",
            (recuperada, str(tenant_id), str(fila["id"])),
        )
        return recuperada
    if problemas:
        raise ErrorPanel(_mensaje_originales(problemas), 409, "procedencia_desconocida")
    raise ErrorPanel(
        "Esta factura es anterior a la migración de procedencia y no se encontró su archivo original "
        "guardado para saber si vino de XML, Excel, CSV o PDF. Vuelve a cargar el archivo original "
        "de esta factura y reintenta el reproceso; no se creó una auditoría nueva.",
        409,
        "procedencia_desconocida",
    )


def _factura_dominio(con, fila: dict) -> Factura:
    conceptos_fila = con.execute(
        "SELECT * FROM conceptos WHERE tenant_id = %s AND factura_id = %s ORDER BY id",
        (str(fila["tenant_id"]), str(fila["id"])),
    ).fetchall()
    impuestos_fila = con.execute(
        "SELECT * FROM concepto_impuestos WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY concepto_id, orden, id",
        (str(fila["tenant_id"]), str(fila["id"])),
    ).fetchall()
    por_concepto: dict[Any, list[dict]] = {}
    for imp in impuestos_fila:
        por_concepto.setdefault(imp["concepto_id"], []).append(dict(imp))
    conceptos: list[Concepto] = []
    for c in conceptos_fila:
        impuestos = [_impuesto_dominio(i) for i in por_concepto.get(c["id"], [])]
        retenciones = [
            Impuesto(
                tipo=NOMBRES_IMP.get(str(i["impuesto"]).strip(), str(i["impuesto"]).strip()),
                naturaleza="retencion",
                tasa=Decimal(str(i["tasa_o_cuota"] or 0)),
                base=Decimal(str(i["base"])),
                importe=Decimal(str(i["importe"] or 0)),
            )
            for i in por_concepto.get(c["id"], [])
            if str(i["tipo"]).strip().lower() == "retencion"
        ]
        conceptos.append(
            Concepto(
                clave_prod_serv=c["clave_prod_serv"],
                descripcion=c["descripcion"],
                cantidad=Decimal(str(c["cantidad"])),
                valor_unitario=Decimal(str(c["valor_unitario"])),
                descuento=Decimal(str(c["descuento"] or 0)),
                tasa_iva=Decimal(str(c["tasa_iva"] or 0)),
                iva_exento=bool(c["iva_exento"]),
                tasa_ieps=Decimal(str(c["tasa_ieps"] or 0)),
                retenciones=retenciones,
                impuestos=impuestos,
                clave_unidad=str(c.get("clave_unidad") or ""),
                objeto_imp=str(c.get("objeto_imp") or ""),
            )
        )
    return Factura(
        uuid=fila["uuid_cfdi"],
        rfc_emisor=fila["rfc_emisor"],
        nombre_emisor=fila["nombre_emisor"],
        rfc_receptor=fila["rfc_receptor"],
        fecha=fila["fecha"],
        sub_total=Decimal(str(fila["subtotal"])),
        descuento=Decimal(str(fila["descuento"] or 0)),
        total=Decimal(str(fila["total"])),
        iva_trasladado=Decimal(str(fila["iva_trasladado"] or 0)),
        iva_retenido=Decimal(str(fila["iva_retenido"] or 0)),
        isr_retenido=Decimal(str(fila["isr_retenido"] or 0)),
        ieps=Decimal(str(fila["ieps"] or 0)),
        moneda=str(fila["moneda"] or "MXN"),
        tipo_cambio=Decimal(str(fila["tipo_cambio"] or 1)),
        metodo_pago=str(fila["metodo_pago"] or "PUE"),
        forma_pago=str(fila["forma_pago"] or "99"),
        tipo=str(fila["tipo"] or "I"),
        regimen_emisor=str(fila.get("regimen_emisor") or ""),
        regimen_receptor=str(fila.get("regimen_receptor") or ""),
        estatus_sat=str(fila.get("estatus_sat") or "vigente"),
        uuid_relacionado=fila.get("uuid_relacionado"),
        fecha_hora=fila.get("fecha_hora"),
        conceptos=conceptos,
        hash_xml=str(fila.get("xml_hash") or ""),
        procedencia=str(fila.get("procedencia") or ("xml" if fila.get("desglose_impuestos") else "excel")),
        nombre_receptor=str(fila.get("nombre_receptor") or ""),
        uso_cfdi=str(fila.get("uso_cfdi") or ""),
        exportacion=str(fila.get("exportacion") or ""),
    )


def _contexto_dominio(con, tenant_id: str) -> Contexto:
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    ctx = Contexto(rfc_empresa=(empresa["rfc"] if empresa else ""))
    facturas_fila = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s ORDER BY fecha, uuid_cfdi",
        (str(tenant_id),),
    ).fetchall()
    for fila in facturas_fila:
        factura = _factura_dominio(con, dict(fila))
        ctx.facturas_por_uuid[factura.uuid] = factura
    complementos = con.execute(
        "SELECT * FROM complementos_pago WHERE tenant_id = %s ORDER BY fecha_pago, uuid_rep",
        (str(tenant_id),),
    ).fetchall()
    for comp in complementos:
        doctos = con.execute(
            "SELECT * FROM doctos_pago WHERE tenant_id = %s AND complemento_id = %s ORDER BY id",
            (str(tenant_id), str(comp["id"])),
        ).fetchall()
        ctx.complementos.append(
            ComplementoPago(
                uuid=comp["uuid_rep"],
                rfc_emisor=comp["rfc_emisor"],
                rfc_receptor=comp["rfc_receptor"],
                fecha_pago=comp["fecha_pago"],
                forma_pago=str(comp["forma_pago"]),
                moneda=str(comp["moneda"]),
                tipo_cambio=Decimal(str(comp["tipo_cambio"] or 1)),
                monto_total_pagos=Decimal(str(comp["monto_total"] or 0)),
                doctos=[
                    DoctoRelacionado(
                        uuid=d["uuid_factura"],
                        moneda_dr=str(d["moneda_dr"]),
                        equivalencia_dr=Decimal(str(d["equivalencia"] or 1)),
                        num_parcialidad=int(d["num_parcialidad"]),
                        imp_pagado=Decimal(str(d["imp_pagado"] or 0)),
                        saldo_anterior=Decimal(str(d["saldo_anterior"] or 0)),
                        saldo_insoluto=Decimal(str(d["saldo_insoluto"] or 0)),
                    )
                    for d in doctos
                ],
            )
        )
    for c in con.execute("SELECT * FROM cotizaciones WHERE tenant_id = %s", (str(tenant_id),)).fetchall():
        ctx.cotizaciones[c["uuid_factura"]] = Cotizacion(
            folio=c["folio"],
            rfc_proveedor=c["rfc_proveedor"],
            monto=Decimal(str(c["monto"])),
            aprobada=bool(c["aprobada"]),
        )
    for p in con.execute("SELECT * FROM pagos WHERE tenant_id = %s", (str(tenant_id),)).fetchall():
        ctx.pagos.append(
            Pago(
                uuid_factura=p["uuid_factura"],
                monto=Decimal(str(p["monto"])),
                fecha=p["fecha"],
                referencia=p.get("referencia") or "",
            )
        )
    return ctx


_RE_NUMERO = re.compile(r"(?<![0-9.])(-?[0-9]+(?:\.[0-9]+)?)(?![0-9.])")


def _normalizar_texto_hallazgo(valor: Any) -> str:
    if valor is None:
        return ""
    limpio = " ".join(str(valor).split())
    def _numero(coincidencia):
        try:
            return format(Decimal(coincidencia.group(1)).normalize(), "f")
        except Exception:  # noqa: BLE001 - si no es decimal, se deja tal cual
            return coincidencia.group(1)
    return _RE_NUMERO.sub(_numero, limpio)


def _clave_hallazgo(gate: Any, codigo: Any, mensaje: Any, esperado: Any, encontrado: Any) -> tuple[str, str, str, str, str]:
    return (
        str(gate or "").strip(),
        str(codigo or "").strip(),
        _normalizar_texto_hallazgo(mensaje),
        _normalizar_texto_hallazgo(esperado),
        _normalizar_texto_hallazgo(encontrado),
    )


def _guardar_revision(con, tenant_id: str, factura_id: Any, revision, previa: list[dict] | None = None) -> tuple[int, str, int]:
    fila = con.execute(
        "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (str(tenant_id), str(factura_id), revision.estado, revision.cuenta, revision.total),
    ).fetchone()
    auditoria_id = str(fila["id"])
    guardados = 0
    insertados: list[dict] = []
    for gate in revision.gates:
        for h in gate.hallazgos:
            nueva = con.execute(
                """
                INSERT INTO hallazgos (
                    tenant_id, auditoria_id, gate, codigo, gravedad, mensaje,
                    esperado, encontrado, causante, accion
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    str(tenant_id), auditoria_id, gate.codigo, h.codigo, h.gravedad, h.mensaje,
                    h.esperado, h.encontrado, h.causante, h.accion,
                ),
            ).fetchone()
            insertados.append(
                {
                    "id": nueva["id"],
                    "gate": gate.codigo,
                    "codigo": h.codigo,
                    "mensaje": h.mensaje,
                    "esperado": h.esperado,
                    "encontrado": h.encontrado,
                }
            )
            guardados += 1
    arrastrados = 0
    if previa:
        nuevos_por_clave: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
        for h in insertados:
            nuevos_por_clave[_clave_hallazgo(h["gate"], h["codigo"], h["mensaje"], h["esperado"], h["encontrado"])].append(h)
        previos_por_clave: dict[tuple[str, str, str, str, str], list[dict]] = defaultdict(list)
        for d in previa:
            previos_por_clave[
                _clave_hallazgo(d.get("gate"), d.get("codigo"), d.get("mensaje"), d.get("esperado"), d.get("encontrado"))
            ].append(d)
        for clave, previos in previos_por_clave.items():
            nuevos = nuevos_por_clave.get(clave, [])
            if len(previos) != 1 or len(nuevos) != 1:
                # Sin correspondencia única no se arrastra ninguna decisión: queda abierto.
                continue
            decision = previos[0]
            nuevo = nuevos[0]
            estado = "abierto" if decision.get("estado") == "resuelto" else decision.get("estado")
            actualizados = con.execute(
                """
                UPDATE hallazgos
                   SET estado = %s, nota = %s, actualizado_por = %s, actualizado_en = %s
                 WHERE tenant_id = %s AND auditoria_id = %s AND id = %s
                """,
                (
                    estado,
                    decision.get("nota"),
                    decision.get("actualizado_por"),
                    decision.get("actualizado_en"),
                    str(tenant_id),
                    auditoria_id,
                    nuevo["id"],
                ),
            ).rowcount
            arrastrados += int(actualizados or 0)
    return guardados, auditoria_id, arrastrados

def _eventos_reproceso(observador, uuid_cfdi: str, factura: Factura, revision, desde_etapa: str) -> None:
    indice_desde = ETAPAS.index(desde_etapa)
    datos_base = {
        "uuid_cfdi": uuid_cfdi,
        "tipo": factura.tipo or "I",
        "nombre_emisor": factura.nombre_emisor,
        "rfc_emisor": factura.rfc_emisor,
        "total": str(factura.total),
        "moneda": factura.moneda or "MXN",
        "fecha": str(factura.fecha),
        "reproceso": True,
        "desde_etapa": desde_etapa,
    }
    if indice_desde <= 0:
        observador.evento("recepcion", "ok", uuid_cfdi=uuid_cfdi, etiqueta="Reproceso manual", detalle="Reproceso encolado desde el panel", datos=datos_base)
    if indice_desde <= 1:
        observador.evento(
            "lectura", "ok", uuid_cfdi=uuid_cfdi, etiqueta="Lectura guardada",
            detalle=f"{factura.tipo or 'I'} · {factura.nombre_emisor or factura.rfc_emisor} · {factura.total} {factura.moneda or 'MXN'}",
            datos=datos_base,
        )
    for gate in revision.gates:
        etapa = gate.codigo.lower()
        if etapa not in ETAPAS or ETAPAS.index(etapa) < indice_desde:
            continue
        estado = "bloqueo" if gate.estado != "PASA" else ("alerta" if gate.hallazgos else "ok")
        detalle = gate.hallazgos[0].mensaje if gate.hallazgos else "Sin observaciones"
        observador.evento(
            etapa, estado, uuid_cfdi=uuid_cfdi, etiqueta=gate.nombre, detalle=detalle,
            datos={
                **datos_base,
                "gate": gate.codigo,
                "hallazgos": [
                    {"codigo": h.codigo, "gravedad": h.gravedad, "mensaje": h.mensaje}
                    for h in gate.hallazgos
                ],
            },
        )
    bloqueos = sum(1 for h in revision.hallazgos if h.gravedad == "BLOQUEO")
    alertas = sum(1 for h in revision.hallazgos if h.gravedad == "ALERTA")
    estado_dictamen = "excepcion" if revision.estado != "LISTO" else ("alerta" if alertas else "ok")
    observador.evento(
        "dictamen", estado_dictamen, uuid_cfdi=uuid_cfdi, etiqueta="Dictamen",
        detalle=f"{revision.estado} · {bloqueos} bloqueo(s), {alertas} alerta(s) (reproceso)",
        datos={**datos_base, "dictamen": revision.estado, "cuenta": revision.cuenta, "bloqueos": bloqueos, "alertas": alertas},
    )


def ejecutar_reproceso_trabajo(dsn: str, trabajo: dict) -> dict:
    """Reprocesa una factura sin tocar XML ni ajustes manuales; lo llama el worker."""
    from bitacora import registrar_evento

    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    parametros = trabajo.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    uuid_cfdi = str(parametros.get("uuid_cfdi") or "")
    desde_etapa = str(parametros.get("desde_etapa") or "recepcion")
    motivo = str(parametros.get("motivo") or "")
    usuario_id = trabajo.get("usuario_id") or parametros.get("usuario_id")
    if not uuid_cfdi:
        raise ErrorPanel("El trabajo de reproceso no indica la factura.", 400, "sin_factura")
    if desde_etapa not in ETAPAS:
        raise ErrorPanel(f"Etapa desconocida: {desde_etapa}.", 400, "etapa_desconocida")
    observador = ObservadorFlujo(dsn, tenant_id, trabajo_id)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant_id,))
            con.commit()
            with con.transaction():
                fila = con.execute(
                    "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                    (tenant_id, uuid_cfdi),
                ).fetchone()
                if not fila:
                    raise ErrorPanel("Factura no encontrada en esta empresa.", 404, "factura_no_encontrada")
                datos_factura = dict(fila)
                uuid_cfdi = datos_factura["uuid_cfdi"]
                exigir_periodo_abierto(con, tenant_id, fila.get("fecha"))
                datos_factura["procedencia"] = _procedencia_para_reproceso(con, tenant_id, datos_factura)
                factura = _factura_dominio(con, datos_factura)
                contexto = _contexto_dominio(con, tenant_id)
                revision = auditar(factura, contexto, setup=Setup())
                anterior = con.execute(
                    "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                    "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                    (tenant_id, str(fila["id"])),
                ).fetchone()
                previa_estado = anterior["estado"] if anterior else None
                firma_antes = (
                    segunda_revision.firma_auditoria_guardada(con, tenant_id, anterior["id"])
                    if anterior else segunda_revision.firma_sin_auditoria()
                )
                decisiones_previas: list[dict] = []
                if anterior:
                    filas_decision = con.execute(
                        "SELECT btrim(gate) AS gate, codigo, mensaje, esperado, encontrado, "
                        "estado, nota, actualizado_por, actualizado_en FROM hallazgos "
                        "WHERE tenant_id = %s AND auditoria_id = %s "
                        "AND (estado <> 'abierto' OR (nota IS NOT NULL AND btrim(nota) <> ''))",
                        (tenant_id, str(anterior["id"])),
                    ).fetchall()
                    decisiones_previas = [dict(d) for d in filas_decision]
                guardados, auditoria_id, decisiones_arrastradas = _guardar_revision(
                    con, tenant_id, fila["id"], revision, decisiones_previas
                )
                segunda_revision.invalidar_si_cambio_resultado(
                    con, tenant_id, fila["id"], firma_antes,
                    segunda_revision.firma_revision(revision),
                    "El reproceso cambió el resultado de la factura", usuario_id=usuario_id,
                )
                bloqueos_nuevos = [
                    {
                        "gate": gate.codigo,
                        "codigo": h.codigo,
                        "gravedad": h.gravedad,
                        "mensaje": h.mensaje,
                        "esperado": h.esperado,
                        "encontrado": h.encontrado,
                    }
                    for gate in revision.gates
                    for h in gate.hallazgos
                    if h.gravedad == "BLOQUEO"
                ]
                bloqueos_nuevos = [
                    h for h in hallazgos_con_vigencia(
                        {"hallazgos": bloqueos_nuevos}, datos_factura.get("estatus_sat")
                    )
                ]
                regreso_id = registrar_regreso_tras_auditoria(
                    con,
                    tenant_id,
                    datos_factura,
                    auditoria_id,
                    bloqueos_nuevos,
                    previa_estado,
                )
                ajustes_antes = con.execute(
                    "SELECT count(*) AS n FROM flujo_ajustes_manuales "
                    "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'",
                    (tenant_id, str(fila["id"])),
                ).fetchone()["n"]
                registrar_evento(
                    con,
                    tenant_id,
                    usuario_id,
                    "panel_factura_reprocesada",
                    {
                        "trabajo_id": trabajo_id,
                        "uuid_cfdi": uuid_cfdi,
                        "desde_etapa": desde_etapa,
                        "motivo": motivo,
                        "auditoria_id": auditoria_id,
                        "estado": revision.estado,
                        "cuenta": revision.cuenta,
                        "hallazgos_guardados": guardados,
                        "decisiones_arrastradas": decisiones_arrastradas,
                        "ajustes_manuales_preservados": int(ajustes_antes or 0),
                        "regreso_revision_id": regreso_id,
                    },
                )
            _eventos_reproceso(observador, uuid_cfdi, factura, revision, desde_etapa)
            observador.volcar()
        return {
            "uuid_cfdi": uuid_cfdi,
            "desde_etapa": desde_etapa,
            "motivo": motivo,
            "auditoria_id": auditoria_id,
            "estado": revision.estado,
            "cuenta": revision.cuenta,
            "hallazgos_guardados": guardados,
            "decisiones_arrastradas": decisiones_arrastradas,
            "ajustes_manuales_preservados": int(ajustes_antes or 0),
        }
    except Exception:
        observador.abortar()
        raise
    finally:
        observador.cerrar()
