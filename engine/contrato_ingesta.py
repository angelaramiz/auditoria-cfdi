"""Contrato único de ingesta de archivos para todos los canales.

La API con clave, el webhook firmado y el worker de correo llaman aquí. El
contrato hace lo mismo para todos: calcula SHA-256, detecta duplicados contra
trabajos activos/terminados o importaciones previas, guarda el archivo en el
almacén por empresa y encola un trabajo de importación con su origen.
"""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

import almacen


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

    existente = con.execute(
        """
        SELECT id, estado FROM trabajos
        WHERE sha256 = %s AND estado IN ('pendiente', 'procesando', 'terminado')
        ORDER BY creado_en DESC LIMIT 1
        """,
        (sha,),
    ).fetchone()
    if existente:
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
