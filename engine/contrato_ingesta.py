"""Contrato único de ingesta de archivos para todos los canales.

La API con clave, el webhook firmado y el worker de correo llaman aquí. El
contrato hace lo mismo para todos: calcula SHA-256, detecta duplicados contra
trabajos activos/terminados o importaciones previas, guarda el archivo en el
almacén por empresa y encola un trabajo de importación con su origen.
"""

from __future__ import annotations

import hashlib
import json
import re
from uuid import uuid4

import almacen

RE_UUID_TIMBRE = re.compile(
    rb'UUID="([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})"'
)


def uuid_de_cfdi(datos: bytes) -> str | None:
    """Devuelve el UUID del timbre de un XML CFDI, o None si no es un CFDI con timbre."""
    if not datos or b"TimbreFiscalDigital" not in datos:
        return None
    coincidencia = RE_UUID_TIMBRE.search(datos)
    return coincidencia.group(1).decode("ascii").lower() if coincidencia else None


def recibir_archivo(
    con,
    tenant_id,
    nombre: str,
    datos: bytes,
    *,
    origen: str,
    usar_ia: bool = False,
    extra_parametros: dict | None = None,
    contexto: dict | None = None,
    bitacora=None,
    usuario_id=None,
) -> dict:
    """Deduplica por huella y encola el archivo en la conexión ya abierta.

    ``bitacora`` es una función ``(con, tenant_id, usuario_id, evento, detalle)``;
    se registra ``archivo_canal`` o ``archivo_canal_duplicado`` con el ``contexto``
    del canal (clave, correo, remitente) para que la trazabilidad sea la misma.
    """
    sha = hashlib.sha256(datos).hexdigest()
    extra = {k: v for k, v in (extra_parametros or {}).items() if v is not None}
    ctx = dict(contexto or {})

    def reponer_original(trabajo_id, ruta) -> bool | None:
        # Mismo archivo: no se vuelve a importar, pero si el original se perdió o
        # cambió en el almacén, se aprovecha para reponerlo.
        # Si no se puede reponer, el duplicado se acepta igual y el fallo se dice.
        if not ruta:
            return None
        try:
            repuesto = almacen.reponer(str(tenant_id), ruta, sha, datos) or None
        except (OSError, ValueError):
            repuesto = False
        if repuesto is not None and bitacora:
            bitacora(
                con, tenant_id, usuario_id,
                "archivo_original_repuesto" if repuesto else "archivo_original_no_repuesto",
                {"sha256": sha, "trabajo_id": str(trabajo_id), "origen": origen, **ctx},
            )
        return repuesto

    existente = con.execute(
        """
        SELECT id, estado, parametros->>'ruta_relativa' AS ruta FROM trabajos
        WHERE sha256 = %s AND estado IN ('pendiente', 'procesando', 'terminado')
        ORDER BY creado_en DESC LIMIT 1
        """,
        (sha,),
    ).fetchone()
    if existente:
        repuesto = reponer_original(existente["id"], existente["ruta"])
        if bitacora:
            bitacora(
                con, tenant_id, usuario_id, "archivo_canal_duplicado",
                {"sha256": sha, "trabajo_id": str(existente["id"]), "origen": origen, **ctx},
            )
        return {
            "duplicado": True,
            "via": "trabajo",
            "trabajo_id": str(existente["id"]),
            "estado": existente["estado"],
            "sha256": sha,
            **({} if repuesto is None else {"original_repuesto": repuesto}),
        }

    previa = con.execute(
        """
        SELECT importacion_id, nombre, estado, creado_en
        FROM importacion_archivos WHERE sha256 = %s
        ORDER BY creado_en DESC LIMIT 1
        """,
        (sha,),
    ).fetchone()
    if previa:
        # Ya se importó, pero su trabajo no quedó vigente (por ejemplo, falló
        # después de importar): su original también se repone.
        guardado = con.execute(
            """
            SELECT id, parametros->>'ruta_relativa' AS ruta FROM trabajos
             WHERE sha256 = %s AND parametros->>'ruta_relativa' IS NOT NULL
             ORDER BY creado_en DESC LIMIT 1
            """,
            (sha,),
        ).fetchone()
        repuesto = reponer_original(guardado["id"], guardado["ruta"]) if guardado else None
        if bitacora:
            bitacora(
                con, tenant_id, usuario_id, "archivo_canal_duplicado",
                {"sha256": sha, "importacion_id": str(previa["importacion_id"]), "origen": origen, **ctx},
            )
        return {
            "duplicado": True,
            "via": "importacion",
            "importacion_id": str(previa["importacion_id"]),
            "archivo": previa["nombre"],
            "estado": previa["estado"],
            "sha256": sha,
            **({} if repuesto is None else {"original_repuesto": repuesto}),
        }

    uuid_cfdi = uuid_de_cfdi(datos) if origen == "sat" else None
    if uuid_cfdi:
        # En descargas del SAT el UUID del CFDI es la llave: si la factura, el
        # REP o su trabajo ya existen, no se vuelve a encolar aunque el XML
        # llegue con otros bytes (otro paquete, otros espacios o comentarios).
        fila = con.execute(
            """
            SELECT 'factura' AS clase, id FROM facturas WHERE uuid_cfdi = %s
            UNION ALL
            SELECT 'rep' AS clase, id FROM complementos_pago WHERE uuid_rep = %s
            LIMIT 1
            """,
            (uuid_cfdi, uuid_cfdi),
        ).fetchone()
        if fila:
            existente_uuid = {"clase": fila["clase"], "trabajo_id": str(fila["id"]), "estado": "terminado"}
        else:
            fila = con.execute(
                """
                SELECT id, estado FROM trabajos
                 WHERE tipo = 'importacion'
                   AND estado IN ('pendiente', 'procesando', 'terminado')
                   AND parametros->>'uuid_cfdi' = %s
                 ORDER BY creado_en DESC LIMIT 1
                """,
                (uuid_cfdi,),
            ).fetchone()
            existente_uuid = (
                {"clase": "trabajo", "trabajo_id": str(fila["id"]), "estado": fila["estado"]}
                if fila else None
            )
        if existente_uuid:
            if bitacora:
                bitacora(
                    con, tenant_id, usuario_id, "archivo_canal_duplicado",
                    {
                        "sha256": sha, "uuid_cfdi": uuid_cfdi, "motivo": "uuid_cfdi",
                        "origen": origen, **ctx,
                    },
                )
            return {
                "duplicado": True,
                "via": "uuid_cfdi",
                "motivo": "uuid_cfdi",
                "uuid_cfdi": uuid_cfdi,
                "sha256": sha,
                **existente_uuid,
            }

    trabajo_id = uuid4()
    meta = almacen.guardar(str(tenant_id), str(trabajo_id), nombre, datos)
    parametros = {
        "ruta_relativa": meta["ruta_relativa"],
        "nombre_original": meta["nombre_original"],
        "sha256": sha,
        "tamano": meta["tamano"],
        "usar_ia": bool(usar_ia),
        "canal": origen,
        **extra,
    }
    if uuid_cfdi:
        parametros["uuid_cfdi"] = uuid_cfdi
    fila = con.execute(
        """
        INSERT INTO trabajos
            (id, tenant_id, usuario_id, tipo, estado, parametros, sha256, origen)
        VALUES (%s, %s, %s, 'importacion', 'pendiente', %s::jsonb, %s, %s)
        RETURNING *
        """,
        (
            str(trabajo_id),
            str(tenant_id),
            str(usuario_id) if usuario_id else None,
            json.dumps(parametros, ensure_ascii=False),
            sha,
            origen,
        ),
    ).fetchone()
    if bitacora:
        bitacora(
            con, tenant_id, usuario_id, "archivo_canal",
            {
                "trabajo_id": str(trabajo_id),
                "nombre": meta["nombre_original"],
                "sha256": sha,
                "bytes": meta["tamano"],
                "origen": origen,
                **ctx,
            },
        )
    publicos = {"nombre_original": meta["nombre_original"], "sha256": sha, "bytes": meta["tamano"]}
    if extra.get("mapeo"):
        publicos["mapeo"] = extra["mapeo"]
    return {
        "duplicado": False,
        "trabajo": {
            "id": str(fila["id"]),
            "tipo": fila["tipo"],
            "estado": fila["estado"],
            "origen": origen,
            "parametros": publicos,
        },
    }
