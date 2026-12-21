"""Webhooks de salida M4: avisan al ERP de la empresa cuando una factura queda auditada.

- La configuración vive por empresa en ``webhooks_salida``; el secreto de firma
  se guarda cifrado con la bóveda y solo se muestra una vez al crearlo o al
  rotarlo (cuando cambia la URL).
- Cada factura auditada con resultado nuevo (``LISTO`` o ``EXCEPCION``) deja una
  entrega en ``webhook_entregas``. Reimportar la misma factura con el mismo
  resultado no repite el aviso; si el resultado cambia, sí avisa.
- El despachador del worker reclama entregas pendientes, firma el cuerpo con
  HMAC-SHA256 sobre ``<timestamp>.<cuerpo>`` y hace un POST HTTPS sin seguir
  redirecciones ni conectarse a redes privadas (``red_segura``).
- Los fallos permanentes (4xx salvo 408/425/429, o redirecciones) pasan a
  ``fallido`` sin reintentar; los transitorios respetan ``Retry-After`` y
  reintentan con espera exponencial hasta ``AUDITORIA_WEBHOOK_MAX_INTENTOS``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg.rows import dict_row

import red_segura
from boveda import cifrar_secreto, descifrar_secreto
from servicio import es_contabilidad

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
EVENTO_FACTURA = "factura.auditada"
EVENTO_ESTATUS = "factura.estatus_cambio"
EVENTO_CONCILIACION = "factura.conciliada"
EVENTO_REP = "complemento_pago.registrado"
EVENTOS_VALIDOS = (EVENTO_FACTURA, EVENTO_ESTATUS, EVENTO_CONCILIACION, EVENTO_REP)
EVENTO_PRUEBA = "webhook.prueba"
MAX_WEBHOOKS_POR_EMPRESA = 10
TIMEOUT_ENVIO = 10.0
MAX_BYTES_RESPUESTA = 64 * 1024
MAX_INTENTOS_DEFECTO = 8
MAX_INTENTOS_TOPE = 20
REINTENTO_BASE_SEG = 60
REINTENTO_MAX_SEG = 6 * 3600
RETRY_AFTER_MAX_SEG = 24 * 3600
_SIN_CAMBIOS = object()


class ErrorWebhooks(ValueError):
    """Error de configuración o de consulta de webhooks con estatus HTTP."""

    def __init__(self, mensaje: str, status: int = 400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status


def _entero_entorno(nombre: str, por_omision: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.environ.get(nombre, str(por_omision)))
    except (TypeError, ValueError):
        valor = por_omision
    return max(minimo, min(maximo, valor))


def _iso(valor: Any) -> str | None:
    if valor is None:
        return None
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor)


def url_para_bitacora(url: str) -> str:
    """URL sin query ni fragmento, para no filtrar tokens en la bitácora."""
    try:
        partes = urlsplit(str(url or ""))
        return urlunsplit((partes.scheme, partes.netloc, partes.path, "", ""))
    except ValueError:
        return "(url inválida)"


def firmar(secreto: str, timestamp: str, cuerpo: bytes) -> str:
    """Firma HMAC-SHA256 estilo Stripe: ``sha256=hex(HMAC(secreto, "<ts>.<cuerpo>"))``."""
    mensaje = str(timestamp).encode("ascii") + b"." + cuerpo
    return "sha256=" + hmac.new(secreto.encode("utf-8"), mensaje, hashlib.sha256).hexdigest()


def validar_url(url: str) -> str:
    try:
        datos = red_segura.validar_url_publica(url, exigir_https=True)
    except red_segura.ErrorRed as error:
        raise ErrorWebhooks(str(error), 400) from error
    return datos["url"]


def _normalizar_eventos(valor: object, *, por_omision: list[str] | None = None) -> list[str]:
    """Valida la lista de eventos de un webhook (al menos uno, sin repetidos)."""
    if valor is None:
        if por_omision is None:
            raise ErrorWebhooks("Indica al menos un evento para el webhook.", 400)
        return list(por_omision)
    if not isinstance(valor, (list, tuple)):
        raise ErrorWebhooks("Los eventos del webhook deben ser una lista.", 400)
    limpios: list[str] = []
    for elemento in valor:
        evento = str(elemento or "").strip()
        if evento not in EVENTOS_VALIDOS:
            raise ErrorWebhooks(
                f"Evento de webhook desconocido: {evento!r}. Válidos: {', '.join(EVENTOS_VALIDOS)}.",
                400,
            )
        if evento not in limpios:
            limpios.append(evento)
    if not limpios:
        raise ErrorWebhooks("Indica al menos un evento para el webhook.", 400)
    return limpios


# --- configuración por empresa --------------------------------------------
def _publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "url": fila["url"],
        "descripcion": fila.get("descripcion") or "",
        "activo": bool(fila["activo"]),
        "eventos": list(fila.get("eventos") or []),
        "creado_en": _iso(fila.get("creado_en")),
        "actualizado_en": _iso(fila.get("actualizado_en")),
        "ultimo_envio_en": _iso(fila.get("ultimo_envio_en")),
        "ultimo_codigo_http": fila.get("ultimo_codigo_http"),
        "ultimo_error": fila.get("ultimo_error"),
        "entregas": {
            "pendientes": int(fila.get("pendientes") or 0),
            "enviadas": int(fila.get("enviadas") or 0),
            "fallidas": int(fila.get("fallidas") or 0),
        },
    }


def crear_webhook(
    con,
    tenant_id: str,
    *,
    url: str,
    descripcion: str = "",
    usuario_id: str | None = None,
    eventos: object = None,
) -> dict:
    url_limpia = validar_url(url)
    # Los webhooks nuevos nacen suscritos a ambos eventos; los existentes
    # conservan solo factura.auditada por la migración 035.
    eventos_limpios = _normalizar_eventos(eventos, por_omision=list(EVENTOS_VALIDOS))
    total = con.execute("SELECT count(*) AS n FROM webhooks_salida").fetchone()
    cantidad = int(total["n"] if isinstance(total, dict) else total[0])
    if cantidad >= MAX_WEBHOOKS_POR_EMPRESA:
        raise ErrorWebhooks(f"Puedes registrar hasta {MAX_WEBHOOKS_POR_EMPRESA} webhooks por empresa.", 409)
    secreto = "whsec_" + secrets.token_urlsafe(32)
    try:
        cifrado = cifrar_secreto(secreto)
    except Exception as error:  # noqa: BLE001
        raise ErrorWebhooks("No se pudo cifrar el secreto del webhook.", 500) from error
    fila = con.execute(
        """
        INSERT INTO webhooks_salida (tenant_id, url, descripcion, secreto_cifrado, creado_por, eventos)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id, url, descripcion, activo, eventos, creado_en, actualizado_en,
                  ultimo_envio_en, ultimo_codigo_http, ultimo_error
        """,
        (str(tenant_id), url_limpia, (descripcion or "").strip()[:120], cifrado, usuario_id, eventos_limpios),
    ).fetchone()
    return {"webhook": _publico(dict(fila)), "secreto": secreto}


def listar_webhooks(con, tenant_id: str) -> list[dict]:
    filas = con.execute(
        """
        SELECT w.id, w.url, w.descripcion, w.activo, w.eventos, w.creado_en, w.actualizado_en,
               w.ultimo_envio_en, w.ultimo_codigo_http, w.ultimo_error,
               (SELECT count(*) FROM webhook_entregas e WHERE e.webhook_id = w.id AND e.estado = 'pendiente') AS pendientes,
               (SELECT count(*) FROM webhook_entregas e WHERE e.webhook_id = w.id AND e.estado = 'enviado') AS enviadas,
               (SELECT count(*) FROM webhook_entregas e WHERE e.webhook_id = w.id AND e.estado = 'fallido') AS fallidas
          FROM webhooks_salida w
         WHERE w.tenant_id = %s
         ORDER BY w.creado_en DESC
        """,
        (str(tenant_id),),
    ).fetchall()
    return [_publico(dict(fila)) for fila in filas]


def _webhook_por_id(con, webhook_id: str) -> dict | None:
    fila = con.execute("SELECT * FROM webhooks_salida WHERE id = %s", (str(webhook_id),)).fetchone()
    return dict(fila) if fila else None


def actualizar_webhook(con, tenant_id: str, webhook_id: str, cambios: dict) -> dict:
    actual = _webhook_por_id(con, webhook_id)
    if not actual or str(actual["tenant_id"]) != str(tenant_id):
        raise ErrorWebhooks("Webhook no encontrado.", 404)
    url = actual["url"]
    descripcion = actual["descripcion"] or ""
    activo = bool(actual["activo"])
    eventos = list(actual.get("eventos") or [EVENTO_FACTURA])
    secreto_nuevo: str | None = None
    url_cambio = False
    if "url" in cambios and cambios["url"] is not None:
        nueva = validar_url(str(cambios["url"]))
        if nueva != url:
            url = nueva
            url_cambio = True
            secreto_nuevo = "whsec_" + secrets.token_urlsafe(32)
    if "descripcion" in cambios and cambios["descripcion"] is not None:
        descripcion = str(cambios["descripcion"]).strip()[:120]
    if "activo" in cambios and cambios["activo"] is not None:
        activo = bool(cambios["activo"])
    if "eventos" in cambios and cambios["eventos"] is not None:
        eventos = _normalizar_eventos(cambios["eventos"])
    if url_cambio:
        try:
            cifrado = cifrar_secreto(secreto_nuevo or "")
        except Exception as error:  # noqa: BLE001
            raise ErrorWebhooks("No se pudo cifrar el secreto del webhook.", 500) from error
        con.execute(
            """
            UPDATE webhooks_salida
               SET url = %s, descripcion = %s, activo = %s, eventos = %s, secreto_cifrado = %s, actualizado_en = now()
             WHERE id = %s AND tenant_id = %s
            """,
            (url, descripcion, activo, eventos, cifrado, str(webhook_id), str(tenant_id)),
        )
        # Las entregas pendientes se firmaron para la configuración anterior:
        # no se envían a la URL nueva con un secreto que el destino no conoce.
        con.execute(
            """
            UPDATE webhook_entregas
               SET estado = 'omitido', reclamado_en = NULL,
                   ultimo_error = 'La URL del webhook cambió; se generó un secreto nuevo.',
                   actualizado_en = now()
             WHERE webhook_id = %s AND estado IN ('pendiente', 'enviando')
            """,
            (str(webhook_id),),
        )
    else:
        con.execute(
            """
            UPDATE webhooks_salida
               SET descripcion = %s, activo = %s, eventos = %s, actualizado_en = now()
             WHERE id = %s AND tenant_id = %s
            """,
            (descripcion, activo, eventos, str(webhook_id), str(tenant_id)),
        )
    fila = con.execute(
        """
        SELECT id, url, descripcion, activo, eventos, creado_en, actualizado_en,
               ultimo_envio_en, ultimo_codigo_http, ultimo_error
          FROM webhooks_salida WHERE id = %s
        """,
        (str(webhook_id),),
    ).fetchone()
    return {"webhook": _publico(dict(fila)), "secreto": secreto_nuevo}


def eliminar_webhook(con, tenant_id: str, webhook_id: str) -> dict:
    fila = con.execute(
        "DELETE FROM webhooks_salida WHERE id = %s AND tenant_id = %s RETURNING id, url",
        (str(webhook_id), str(tenant_id)),
    ).fetchone()
    if not fila:
        raise ErrorWebhooks("Webhook no encontrado.", 404)
    return {"ok": True, "id": str(fila["id"]), "url": url_para_bitacora(fila["url"])}


# --- encolar eventos desde la ingesta ------------------------------------
def _filas_dict(cursor) -> list[dict]:
    filas = cursor.fetchall()
    columnas = [getattr(columna, "name", str(columna)) for columna in (cursor.description or [])]
    return [dict(fila) if isinstance(fila, dict) else dict(zip(columnas, fila)) for fila in filas]


def payload_factura(
    entrega_id: str,
    *,
    factura,
    revision,
    empresa: dict,
    ocurrido_en: str,
) -> dict:
    hallazgos: list[dict] = []
    for gate in getattr(revision, "gates", None) or []:
        codigo_gate = getattr(gate, "codigo", "") or ""
        for hallazgo in getattr(gate, "hallazgos", None) or []:
            hallazgos.append(
                {
                    "gate": codigo_gate,
                    "codigo": getattr(hallazgo, "codigo", "") or "",
                    "gravedad": getattr(hallazgo, "gravedad", "") or "",
                    "mensaje": getattr(hallazgo, "mensaje", "") or "",
                    "causante": getattr(hallazgo, "causante", None),
                    "accion": getattr(hallazgo, "accion", None),
                }
            )
    total = getattr(factura, "total", None)
    fecha = getattr(factura, "fecha", None)
    fecha_texto = fecha.isoformat() if hasattr(fecha, "isoformat") else (str(fecha) if fecha else None)
    return {
        "entrega_id": str(entrega_id),
        "evento": EVENTO_FACTURA,
        "ocurrido_en": ocurrido_en,
        "empresa": {"rfc": empresa.get("rfc"), "nombre": empresa.get("nombre")},
        "datos": {
            "uuid_cfdi": str(getattr(factura, "uuid", "") or ""),
            "estado_auditoria": str(getattr(revision, "estado", "") or ""),
            "cuenta": getattr(revision, "cuenta", None),
            "tipo": getattr(factura, "tipo", None),
            "rfc_emisor": getattr(factura, "rfc_emisor", None),
            "nombre_emisor": getattr(factura, "nombre_emisor", None),
            "fecha": fecha_texto,
            "total": str(total) if total is not None else None,
            "moneda": getattr(factura, "moneda", None),
            "metodo_pago": getattr(factura, "metodo_pago", None),
            "bloqueos": sum(1 for h in hallazgos if h["gravedad"] == "BLOQUEO"),
            "alertas": sum(1 for h in hallazgos if h["gravedad"] == "ALERTA"),
            "hallazgos": hallazgos,
        },
    }


def _empresa_de(cursor, tenant_id: str, empresa_nombre: str | None) -> dict:
    cursor.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),))
    fila = cursor.fetchone()
    if fila:
        if isinstance(fila, dict):
            return {"rfc": fila.get("rfc"), "nombre": fila.get("nombre")}
        return {"rfc": fila[0], "nombre": fila[1]}
    return {"rfc": None, "nombre": empresa_nombre}


def _webhooks_suscritos(cursor, tenant_id: str, evento: str) -> list[dict]:
    cursor.execute(
        """
        SELECT id, url, secreto_cifrado
          FROM webhooks_salida
         WHERE tenant_id = %s AND activo AND %s = ANY(eventos)
         ORDER BY creado_en
        """,
        (str(tenant_id), evento),
    )
    return _filas_dict(cursor)


def _ultimo_valor(cursor, webhook_id: str, evento: str, recurso_id: str, campo: str) -> str | None:
    cursor.execute(
        """
        SELECT payload->'datos'->>%s AS valor
          FROM webhook_entregas
         WHERE webhook_id = %s AND evento = %s AND recurso_id = %s
         ORDER BY creado_en DESC
         LIMIT 1
        """,
        (campo, str(webhook_id), evento, recurso_id),
    )
    fila = cursor.fetchone()
    if not fila:
        return None
    return fila.get("valor") if isinstance(fila, dict) else fila[0]


def _insertar_entrega(cursor, tenant_id: str, webhook_id: str, evento: str, recurso_id: str, dedupe: str, payload: dict) -> bool:
    resultado = cursor.execute(
        """
        INSERT INTO webhook_entregas (
            id, tenant_id, webhook_id, evento, recurso_id, dedupe_clave, payload
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (webhook_id, dedupe_clave) DO NOTHING
        """,
        (
            payload["entrega_id"],
            str(tenant_id),
            str(webhook_id),
            evento,
            recurso_id,
            dedupe,
            json.dumps(payload, ensure_ascii=False, default=str),
        ),
    )
    return bool(getattr(resultado, "rowcount", 0))


def encolar_factura(
    cursor,
    tenant_id: str,
    auditoria_id: str,
    factura,
    revision,
    empresa_nombre: str | None = None,
) -> int:
    """Encola una entrega por webhook activo si el resultado de la factura cambió.

    Se llama dentro de la misma transacción que guarda la auditoría y con
    ``rol_app`` y ``app.tenant_id`` fijados. Devuelve cuántas entregas creó.
    """
    if es_contabilidad():
        return 0
    uuid_cfdi = str(getattr(factura, "uuid", "") or "")
    estado = str(getattr(revision, "estado", "") or "")
    if not uuid_cfdi or not estado:
        return 0
    webhooks = _webhooks_suscritos(cursor, tenant_id, EVENTO_FACTURA)
    if not webhooks:
        return 0
    empresa = _empresa_de(cursor, tenant_id, empresa_nombre)
    creadas = 0
    ocurrido = datetime.now(timezone.utc).isoformat()
    for webhook in webhooks:
        if _ultimo_valor(cursor, webhook["id"], EVENTO_FACTURA, uuid_cfdi, "estado_auditoria") == estado:
            continue
        entrega_id = str(uuid.uuid4())
        dedupe = hashlib.sha256(
            f"{EVENTO_FACTURA}|{uuid_cfdi}|{auditoria_id}|{estado}".encode("utf-8")
        ).hexdigest()
        payload = payload_factura(entrega_id, factura=factura, revision=revision, empresa=empresa, ocurrido_en=ocurrido)
        if _insertar_entrega(cursor, tenant_id, webhook["id"], EVENTO_FACTURA, uuid_cfdi, dedupe, payload):
            creadas += 1
    return creadas


def _campo(factura, nombre: str):
    if isinstance(factura, dict):
        return factura.get(nombre)
    return getattr(factura, nombre, None)


def payload_estatus(
    entrega_id: str,
    *,
    factura,
    estatus_anterior: str,
    estatus_nuevo: str,
    estado_sat: str | None,
    codigo: str | None,
    mensaje: str | None,
    consulta_id: str | None,
    empresa: dict,
    ocurrido_en: str,
) -> dict:
    fecha = _campo(factura, "fecha")
    fecha_texto = fecha.isoformat() if hasattr(fecha, "isoformat") else (str(fecha) if fecha else None)
    total = _campo(factura, "total")
    return {
        "entrega_id": str(entrega_id),
        "evento": EVENTO_ESTATUS,
        "ocurrido_en": ocurrido_en,
        "empresa": {"rfc": empresa.get("rfc"), "nombre": empresa.get("nombre")},
        "datos": {
            "uuid_cfdi": str(_campo(factura, "uuid") or _campo(factura, "uuid_cfdi") or ""),
            "estatus_anterior": estatus_anterior,
            "estatus_nuevo": estatus_nuevo,
            "estado_sat": estado_sat,
            "codigo": codigo,
            "mensaje": mensaje,
            "consulta_id": str(consulta_id) if consulta_id else None,
            "rfc_emisor": _campo(factura, "rfc_emisor"),
            "rfc_receptor": _campo(factura, "rfc_receptor"),
            "fecha": fecha_texto,
            "total": str(total) if total is not None else None,
        },
    }


def encolar_estatus(
    cursor,
    tenant_id: str,
    factura,
    estatus_anterior: str,
    estatus_nuevo: str,
    *,
    consulta_id: str | None = None,
    estado_sat: str | None = None,
    codigo: str | None = None,
    mensaje: str | None = None,
    empresa_nombre: str | None = None,
) -> int:
    """Encola ``factura.estatus_cambio`` si el estatus de la factura cambió.

    Se llama dentro de la misma transacción que actualiza ``facturas.estatus_sat``
    y el historial de consultas. No repite el aviso si el último estatus
    notificado a ese webhook ya era el nuevo.
    """
    if es_contabilidad():
        return 0
    uuid_cfdi = str(_campo(factura, "uuid") or _campo(factura, "uuid_cfdi") or "")
    estatus_anterior = str(estatus_anterior or "")
    estatus_nuevo = str(estatus_nuevo or "")
    if not uuid_cfdi or not estatus_nuevo or estatus_anterior == estatus_nuevo:
        return 0
    webhooks = _webhooks_suscritos(cursor, tenant_id, EVENTO_ESTATUS)
    if not webhooks:
        return 0
    empresa = _empresa_de(cursor, tenant_id, empresa_nombre)
    creadas = 0
    ocurrido = datetime.now(timezone.utc).isoformat()
    for webhook in webhooks:
        if _ultimo_valor(cursor, webhook["id"], EVENTO_ESTATUS, uuid_cfdi, "estatus_nuevo") == estatus_nuevo:
            continue
        entrega_id = str(uuid.uuid4())
        dedupe = hashlib.sha256(
            f"{EVENTO_ESTATUS}|{uuid_cfdi}|{estatus_anterior}|{estatus_nuevo}|{consulta_id or ''}".encode("utf-8")
        ).hexdigest()
        payload = payload_estatus(
            entrega_id,
            factura=factura,
            estatus_anterior=estatus_anterior,
            estatus_nuevo=estatus_nuevo,
            estado_sat=estado_sat,
            codigo=codigo,
            mensaje=mensaje,
            consulta_id=consulta_id,
            empresa=empresa,
            ocurrido_en=ocurrido,
        )
        if _insertar_entrega(cursor, tenant_id, webhook["id"], EVENTO_ESTATUS, uuid_cfdi, dedupe, payload):
            creadas += 1
    return creadas


def _iso_campo(valor: Any) -> str | None:
    if valor is None:
        return None
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor)


def payload_conciliacion(
    entrega_id: str,
    *,
    factura_uuid: str,
    movimiento: dict,
    tipo_objetivo: str,
    objetivo_uuid: str,
    origen: str,
    empresa: dict,
    ocurrido_en: str,
) -> dict:
    mov = movimiento if isinstance(movimiento, dict) else {}
    return {
        "entrega_id": str(entrega_id),
        "evento": EVENTO_CONCILIACION,
        "ocurrido_en": ocurrido_en,
        "empresa": {"rfc": empresa.get("rfc"), "nombre": empresa.get("nombre")},
        "datos": {
            "uuid_cfdi": str(factura_uuid),
            "movimiento_id": str(mov.get("id") or ""),
            "cuenta_id": str(mov.get("cuenta_id") or "") or None,
            "fecha": _iso_campo(mov.get("fecha")),
            "tipo": mov.get("tipo"),
            "importe": _iso_campo(mov.get("importe")),
            "moneda": mov.get("moneda"),
            "descripcion": mov.get("descripcion"),
            "referencia": mov.get("referencia"),
            "tipo_objetivo": tipo_objetivo,
            "objetivo_uuid": str(objetivo_uuid),
            "origen": origen,
        },
    }


def encolar_conciliacion(
    cursor,
    tenant_id: str,
    *,
    tipo_objetivo: str,
    objetivo_uuid: str,
    movimiento: dict,
    origen: str = "manual",
    empresa_nombre: str | None = None,
) -> int:
    """Encola ``factura.conciliada`` para las facturas enlazadas a un movimiento.

    Si el enlace es a una factura PUE se avisa por esa factura; si es a un REP
    se avisa por cada factura referida en sus documentos (doctos_pago). No
    repite el aviso si ese movimiento ya se notificó para la misma factura.
    """
    if es_contabilidad():
        return 0
    tipo = str(tipo_objetivo or "")
    objetivo = str(objetivo_uuid or "")
    if tipo not in ("factura", "rep") or not objetivo:
        return 0
    if tipo == "factura":
        facturas = [objetivo]
    else:
        cursor.execute(
            """
            SELECT DISTINCT d.uuid_factura
              FROM doctos_pago d
              JOIN complementos_pago cp ON cp.id = d.complemento_id
             WHERE cp.uuid_rep = %s
             ORDER BY d.uuid_factura
            """,
            (objetivo,),
        )
        facturas = [str(fila["uuid_factura"]) if isinstance(fila, dict) else str(fila[0]) for fila in cursor.fetchall()]
    if not facturas:
        return 0
    webhooks = _webhooks_suscritos(cursor, tenant_id, EVENTO_CONCILIACION)
    if not webhooks:
        return 0
    empresa = _empresa_de(cursor, tenant_id, empresa_nombre)
    mov = movimiento if isinstance(movimiento, dict) else {}
    mov_id = str(mov.get("id") or "")
    creadas = 0
    ocurrido = datetime.now(timezone.utc).isoformat()
    for factura_uuid in facturas:
        for webhook in webhooks:
            cursor.execute(
                """
                SELECT payload->'datos'->>'movimiento_id' AS movimiento_id,
                       payload->'datos'->>'tipo_objetivo' AS tipo_objetivo,
                       payload->'datos'->>'objetivo_uuid' AS objetivo_uuid
                  FROM webhook_entregas
                 WHERE webhook_id = %s AND evento = %s AND recurso_id = %s
                 ORDER BY creado_en DESC
                 LIMIT 1
                """,
                (str(webhook["id"]), EVENTO_CONCILIACION, factura_uuid),
            )
            ultimo = cursor.fetchone()
            if ultimo:
                previo = ultimo if isinstance(ultimo, dict) else {"movimiento_id": ultimo[0], "tipo_objetivo": ultimo[1], "objetivo_uuid": ultimo[2]}
                if (
                    str(previo.get("movimiento_id") or "") == mov_id
                    and str(previo.get("tipo_objetivo") or "") == tipo
                    and str(previo.get("objetivo_uuid") or "") == objetivo
                ):
                    continue
            entrega_id = str(uuid.uuid4())
            dedupe = hashlib.sha256(
                f"{EVENTO_CONCILIACION}|{factura_uuid}|{mov_id}|{tipo}|{objetivo}".encode("utf-8")
            ).hexdigest()
            payload = payload_conciliacion(
                entrega_id,
                factura_uuid=factura_uuid,
                movimiento=mov,
                tipo_objetivo=tipo,
                objetivo_uuid=objetivo,
                origen=origen,
                empresa=empresa,
                ocurrido_en=ocurrido,
            )
            if _insertar_entrega(cursor, tenant_id, webhook["id"], EVENTO_CONCILIACION, factura_uuid, dedupe, payload):
                creadas += 1
    return creadas


def payload_complemento(entrega_id: str, *, rep, empresa: dict, ocurrido_en: str) -> dict:
    doctos = []
    for docto in getattr(rep, "doctos", None) or []:
        doctos.append(
            {
                "uuid_factura": getattr(docto, "uuid", None),
                "imp_pagado": _iso_campo(getattr(docto, "imp_pagado", None)),
                "num_parcialidad": getattr(docto, "num_parcialidad", None),
                "moneda_dr": getattr(docto, "moneda_dr", None),
                "saldo_insoluto": _iso_campo(getattr(docto, "saldo_insoluto", None)),
            }
        )
    return {
        "entrega_id": str(entrega_id),
        "evento": EVENTO_REP,
        "ocurrido_en": ocurrido_en,
        "empresa": {"rfc": empresa.get("rfc"), "nombre": empresa.get("nombre")},
        "datos": {
            "uuid_rep": str(getattr(rep, "uuid", "") or ""),
            "rfc_emisor": getattr(rep, "rfc_emisor", None),
            "rfc_receptor": getattr(rep, "rfc_receptor", None),
            "fecha_pago": _iso_campo(getattr(rep, "fecha_pago", None)),
            "forma_pago": getattr(rep, "forma_pago", None),
            "moneda": getattr(rep, "moneda", None),
            "tipo_cambio": _iso_campo(getattr(rep, "tipo_cambio", None)),
            "monto_total_pagos": _iso_campo(getattr(rep, "monto_total_pagos", None)),
            "doctos": doctos,
        },
    }


def encolar_complemento(cursor, tenant_id: str, rep, empresa_nombre: str | None = None) -> int:
    """Encola ``complemento_pago.registrado`` una vez por UUID de REP.

    Se llama dentro de la transacción que guarda el complemento. Si el mismo
    REP se reimporta con el mismo monto y fecha de pago no se repite el aviso.
    """
    if es_contabilidad():
        return 0
    uuid_rep = str(getattr(rep, "uuid", "") or "")
    if not uuid_rep:
        return 0
    webhooks = _webhooks_suscritos(cursor, tenant_id, EVENTO_REP)
    if not webhooks:
        return 0
    empresa = _empresa_de(cursor, tenant_id, empresa_nombre)
    monto = _iso_campo(getattr(rep, "monto_total_pagos", None))
    fecha_pago = _iso_campo(getattr(rep, "fecha_pago", None))
    creadas = 0
    ocurrido = datetime.now(timezone.utc).isoformat()
    for webhook in webhooks:
        cursor.execute(
            """
            SELECT payload->'datos'->>'monto_total_pagos' AS monto,
                   payload->'datos'->>'fecha_pago' AS fecha_pago
              FROM webhook_entregas
             WHERE webhook_id = %s AND evento = %s AND recurso_id = %s
             ORDER BY creado_en DESC
             LIMIT 1
            """,
            (str(webhook["id"]), EVENTO_REP, uuid_rep),
        )
        ultimo = cursor.fetchone()
        if ultimo:
            previo = ultimo if isinstance(ultimo, dict) else {"monto": ultimo[0], "fecha_pago": ultimo[1]}
            if str(previo.get("monto") or "") == str(monto or "") and str(previo.get("fecha_pago") or "") == str(fecha_pago or ""):
                continue
        entrega_id = str(uuid.uuid4())
        dedupe = hashlib.sha256(f"{EVENTO_REP}|{uuid_rep}|{monto}|{fecha_pago}".encode("utf-8")).hexdigest()
        payload = payload_complemento(entrega_id, rep=rep, empresa=empresa, ocurrido_en=ocurrido)
        if _insertar_entrega(cursor, tenant_id, webhook["id"], EVENTO_REP, uuid_rep, dedupe, payload):
            creadas += 1
    return creadas


# --- despacho --------------------------------------------------------------
def _reclamar(dsn: str, limite: int, ahora: datetime) -> list[dict]:
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute(
            """
            UPDATE webhook_entregas
               SET estado = 'pendiente', reclamado_en = NULL, actualizado_en = %s
             WHERE estado = 'enviando' AND reclamado_en IS NOT NULL AND reclamado_en < %s
            """,
            (ahora, ahora - timedelta(minutes=10)),
        )
        filas = con.execute(
            """
            WITH lote AS (
                SELECT id
                  FROM webhook_entregas
                 WHERE estado = 'pendiente' AND proximo_intento_en <= %s
                 ORDER BY proximo_intento_en, creado_en
                 LIMIT %s
                 FOR UPDATE SKIP LOCKED
            )
            UPDATE webhook_entregas e
               SET estado = 'enviando', reclamado_en = %s, intentos = e.intentos + 1, actualizado_en = %s
              FROM lote
             WHERE e.id = lote.id
            RETURNING e.*
            """,
            (ahora, max(1, int(limite)), ahora, ahora),
        ).fetchall()
        return [dict(fila) for fila in filas]


def _enviar_http(url: str, cuerpo: bytes, cabeceras: dict[str, str], transporte=None) -> tuple[int | None, dict[str, str]]:
    if transporte is not None:
        codigo, cabeceras_respuesta = transporte(url, cuerpo, cabeceras)
        return int(codigo), {str(k).lower(): str(v) for k, v in (cabeceras_respuesta or {}).items()}
    codigo, cabeceras_respuesta, _contenido = red_segura.pedir_http_publica(
        url,
        metodo="POST",
        cabeceras=cabeceras,
        cuerpo=cuerpo,
        timeout=TIMEOUT_ENVIO,
        maximo_bytes=MAX_BYTES_RESPUESTA,
    )
    return int(codigo), {str(k).lower(): str(v) for k, v in (cabeceras_respuesta or {}).items()}


def _permanente(codigo: int) -> bool:
    return 300 <= codigo < 500 and codigo not in (408, 425, 429)


def _retry_after_segundos(cabeceras: dict[str, str]) -> int | None:
    valor = (cabeceras or {}).get("retry-after")
    if not valor:
        return None
    texto = str(valor).strip()
    if texto.isdigit():
        return max(0, min(int(texto), RETRY_AFTER_MAX_SEG))
    try:
        fecha = parsedate_to_datetime(texto)
        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=timezone.utc)
        return max(0, min(int((fecha - datetime.now(timezone.utc)).total_seconds()), RETRY_AFTER_MAX_SEG))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _espera_reintento(intentos: int, retry_after: int | None) -> int:
    if retry_after is not None:
        return retry_after
    base = _entero_entorno("AUDITORIA_WEBHOOK_REINTENTO_SEG", REINTENTO_BASE_SEG, 5, 3600)
    return min(REINTENTO_MAX_SEG, base * (2 ** max(0, intentos - 1)))


def _cabeceras_entrega(entrega: dict, timestamp: str, secreto: str, cuerpo: bytes) -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Auditoria-CFDI-Webhooks/1.0",
        "X-Auditoria-Evento": str(entrega.get("evento") or ""),
        "X-Auditoria-Entrega": str(entrega.get("id") or ""),
        "X-Auditoria-Timestamp": timestamp,
        "X-Auditoria-Firma": firmar(secreto, timestamp, cuerpo),
    }


def despachar_webhooks(
    dsn: str | None = None,
    limite: int = 50,
    ahora: datetime | None = None,
    transporte=None,
) -> dict:
    """Reclama y envía entregas pendientes. Devuelve un resumen de contadores."""
    dsn = dsn or os.environ.get("DATABASE_URL", DSN_POR_OMISION)
    resumen = {"revisadas": 0, "enviados": 0, "reintentados": 0, "fallidos": 0, "omitidos": 0}
    if es_contabilidad():
        return resumen
    if ahora is None:
        # La hora de la base manda: la API programa los reintentos con now() de
        # PostgreSQL y el reloj del proceso puede no coincidir al milisegundo.
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            fila = con.execute("SELECT now() AS ahora").fetchone()
        ahora = fila["ahora"] if isinstance(fila, dict) else fila[0]
    ahora = ahora.astimezone(timezone.utc)
    entregas = _reclamar(dsn, limite, ahora)
    resumen["revisadas"] = len(entregas)
    max_intentos = _entero_entorno("AUDITORIA_WEBHOOK_MAX_INTENTOS", MAX_INTENTOS_DEFECTO, 1, MAX_INTENTOS_TOPE)

    for entrega in entregas:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            webhook = con.execute("SELECT * FROM webhooks_salida WHERE id = %s", (entrega["webhook_id"],)).fetchone()
            webhook = dict(webhook) if webhook else None
        if not webhook or not webhook.get("activo"):
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute(
                    "UPDATE webhook_entregas SET estado = 'omitido', reclamado_en = NULL, ultimo_error = %s, actualizado_en = %s WHERE id = %s",
                    ("Webhook inactivo o eliminado.", ahora, entrega["id"]),
                )
            resumen["omitidos"] += 1
            continue

        try:
            secreto = descifrar_secreto(webhook["secreto_cifrado"])
        except Exception:  # noqa: BLE001
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute(
                    "UPDATE webhook_entregas SET estado = 'fallido', reclamado_en = NULL, ultimo_error = %s, actualizado_en = %s WHERE id = %s",
                    ("No se pudo leer el secreto del webhook.", ahora, entrega["id"]),
                )
            resumen["fallidos"] += 1
            continue

        cuerpo = json.dumps(entrega["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        timestamp = str(int(ahora.timestamp()))
        cabeceras = _cabeceras_entrega(entrega, timestamp, secreto, cuerpo)
        codigo: int | None = None
        cabeceras_respuesta: dict[str, str] = {}
        error: str | None = None
        try:
            codigo, cabeceras_respuesta = _enviar_http(webhook["url"], cuerpo, cabeceras, transporte)
        except Exception as exc:  # noqa: BLE001 - red_segura y transporte
            error = str(exc)[:300] or "No se pudo conectar con el webhook."

        intentos = int(entrega.get("intentos") or 1)
        if codigo is not None and 200 <= codigo < 300:
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute(
                    """
                    UPDATE webhook_entregas
                       SET estado = 'enviado', reclamado_en = NULL, enviado_en = %s, proximo_intento_en = %s,
                           ultimo_codigo_http = %s, ultimo_error = NULL, actualizado_en = %s
                     WHERE id = %s
                    """,
                    (ahora, ahora, codigo, ahora, entrega["id"]),
                )
                con.execute(
                    """
                    UPDATE webhooks_salida
                       SET ultimo_envio_en = %s, ultimo_codigo_http = %s, ultimo_error = NULL, actualizado_en = %s
                     WHERE id = %s
                    """,
                    (ahora, codigo, ahora, webhook["id"]),
                )
            resumen["enviados"] += 1
            continue

        detalle = error or (f"HTTP {codigo}" if codigo is not None else "Sin respuesta del webhook.")
        if codigo is not None and 300 <= codigo < 400:
            detalle = f"HTTP {codigo}: la URL respondió con una redirección que no se sigue."
        permanente = codigo is not None and _permanente(codigo)
        if permanente or intentos >= max_intentos:
            if not permanente and intentos >= max_intentos:
                detalle = f"{detalle} Se alcanzó el máximo de {max_intentos} intento(s)."
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute(
                    """
                    UPDATE webhook_entregas
                       SET estado = 'fallido', reclamado_en = NULL, ultimo_codigo_http = %s,
                           ultimo_error = %s, actualizado_en = %s
                     WHERE id = %s
                    """,
                    (codigo, detalle[:300], ahora, entrega["id"]),
                )
                con.execute(
                    """
                    UPDATE webhooks_salida
                       SET ultimo_codigo_http = %s, ultimo_error = %s, actualizado_en = %s
                     WHERE id = %s
                    """,
                    (codigo, detalle[:300], ahora, webhook["id"]),
                )
            resumen["fallidos"] += 1
            continue

        retry_after = _retry_after_segundos(cabeceras_respuesta) if codigo is not None else None
        espera = _espera_reintento(intentos, retry_after)
        proximo = ahora + timedelta(seconds=espera)
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute(
                """
                UPDATE webhook_entregas
                   SET estado = 'pendiente', reclamado_en = NULL, proximo_intento_en = %s,
                       ultimo_codigo_http = %s, ultimo_error = %s, actualizado_en = %s
                 WHERE id = %s
                """,
                (proximo, codigo, detalle[:300], ahora, entrega["id"]),
            )
            con.execute(
                """
                UPDATE webhooks_salida
                   SET ultimo_codigo_http = %s, ultimo_error = %s, actualizado_en = %s
                 WHERE id = %s
                """,
                (codigo, detalle[:300], ahora, webhook["id"]),
            )
        resumen["reintentados"] += 1
    return resumen


# --- prueba manual y entregas ---------------------------------------------
def enviar_prueba(con, tenant_id: str, webhook_id: str, *, transporte=None) -> dict:
    actual = _webhook_por_id(con, webhook_id)
    if not actual or str(actual["tenant_id"]) != str(tenant_id):
        raise ErrorWebhooks("Webhook no encontrado.", 404)
    try:
        secreto = descifrar_secreto(actual["secreto_cifrado"])
    except Exception as error:  # noqa: BLE001
        raise ErrorWebhooks("No se pudo leer el secreto del webhook.", 500) from error
    fila = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    empresa = {"rfc": fila["rfc"], "nombre": fila["nombre"]} if fila else {"rfc": None, "nombre": None}
    entrega_id = str(uuid.uuid4())
    ahora = datetime.now(timezone.utc)
    payload = {
        "entrega_id": entrega_id,
        "evento": EVENTO_PRUEBA,
        "ocurrido_en": ahora.isoformat(),
        "empresa": empresa,
        "datos": {
            "webhook_id": str(actual["id"]),
            "mensaje": "Prueba de webhook desde Auditoría CFDI. Si recibes esto, la URL y la firma funcionan.",
        },
    }
    cuerpo = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(ahora.timestamp()))
    cabeceras = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Auditoria-CFDI-Webhooks/1.0",
        "X-Auditoria-Evento": EVENTO_PRUEBA,
        "X-Auditoria-Entrega": entrega_id,
        "X-Auditoria-Timestamp": timestamp,
        "X-Auditoria-Firma": firmar(secreto, timestamp, cuerpo),
    }
    codigo: int | None = None
    error: str | None = None
    try:
        codigo, _cabeceras = _enviar_http(actual["url"], cuerpo, cabeceras, transporte)
    except Exception as exc:  # noqa: BLE001
        error = str(exc)[:300] or "No se pudo conectar con el webhook."
    ok = codigo is not None and 200 <= codigo < 300
    if not ok and error is None:
        error = f"El webhook respondió HTTP {codigo}."
    return {"ok": ok, "codigo_http": codigo, "error": None if ok else error, "entrega_id": entrega_id, "evento": EVENTO_PRUEBA}


def _entrega_publica(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "webhook_id": str(fila["webhook_id"]),
        "evento": fila["evento"],
        "recurso_id": fila["recurso_id"],
        "estado": fila["estado"],
        "intentos": int(fila.get("intentos") or 0),
        "proximo_intento_en": _iso(fila.get("proximo_intento_en")),
        "ultimo_codigo_http": fila.get("ultimo_codigo_http"),
        "ultimo_error": fila.get("ultimo_error"),
        "creado_en": _iso(fila.get("creado_en")),
        "enviado_en": _iso(fila.get("enviado_en")),
        "payload": fila.get("payload"),
    }


def listar_entregas(con, tenant_id: str, webhook_id: str, limite: int = 50) -> list[dict]:
    actual = _webhook_por_id(con, webhook_id)
    if not actual or str(actual["tenant_id"]) != str(tenant_id):
        raise ErrorWebhooks("Webhook no encontrado.", 404)
    tope = max(1, min(int(limite or 50), 200))
    filas = con.execute(
        """
        SELECT id, webhook_id, evento, recurso_id, estado, intentos, proximo_intento_en,
               ultimo_codigo_http, ultimo_error, creado_en, enviado_en, payload
          FROM webhook_entregas
         WHERE webhook_id = %s
         ORDER BY creado_en DESC
         LIMIT %s
        """,
        (str(webhook_id), tope),
    ).fetchall()
    return [_entrega_publica(dict(fila)) for fila in filas]


def reintentar_entrega(con, tenant_id: str, entrega_id: str) -> dict:
    fila = con.execute(
        "SELECT * FROM webhook_entregas WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (str(entrega_id), str(tenant_id)),
    ).fetchone()
    if not fila:
        raise ErrorWebhooks("Entrega de webhook no encontrada.", 404)
    if fila["estado"] not in ("fallido", "omitido"):
        raise ErrorWebhooks("Solo se reintentan entregas fallidas u omitidas.", 409)
    actualizada = con.execute(
        """
        UPDATE webhook_entregas
           SET estado = 'pendiente', intentos = 0, reclamado_en = NULL,
               proximo_intento_en = now(), actualizado_en = now()
         WHERE id = %s
        RETURNING id, webhook_id, evento, recurso_id, estado, intentos, proximo_intento_en,
                  ultimo_codigo_http, ultimo_error, creado_en, enviado_en, payload
        """,
        (str(entrega_id),),
    ).fetchone()
    return _entrega_publica(dict(actualizada))


# --- limitador de pruebas manuales (en memoria) ---------------------------
_PRUEBAS: dict[str, deque[float]] = {}
_PRUEBAS_LOCK = threading.Lock()
_PRUEBAS_VENTANA = 3600.0


def permitir_prueba(clave: str) -> tuple[bool, int]:
    try:
        maximo = int(os.environ.get("AUDITORIA_WEBHOOK_PRUEBAS_MAX", "10"))
    except (TypeError, ValueError):
        maximo = 10
    maximo = max(1, min(maximo, 100))
    ahora = time.monotonic()
    with _PRUEBAS_LOCK:
        cola = _PRUEBAS.setdefault(clave, deque())
        while cola and ahora - cola[0] >= _PRUEBAS_VENTANA:
            cola.popleft()
        if len(cola) >= maximo:
            espera = max(1, int(_PRUEBAS_VENTANA - (ahora - cola[0])) + 1)
            return False, espera
        cola.append(ahora)
        return True, 0
