"""Bitácora encadenada por hash y firmada en híbrido (Ed25519 + ML-DSA-65).

Vive en su propio módulo para que la use la API y también el worker (correo,
tareas internas) sin importar FastAPI ni crear ciclos. Cada evento guarda el
hash del evento anterior de la misma empresa, su propio hash y la firma; la
verificación recalcula la cadena completa (ver ``GET /api/v1/bitacora/verificar``).
"""

from __future__ import annotations

import hashlib
import json

from cripto import firmar_hibrido


def hash_evento(hash_previo: str, tenant_id, usuario_id, evento: str, detalle: dict) -> str:
    payload = json.dumps(
        {
            "tenant": str(tenant_id),
            "usuario": str(usuario_id) if usuario_id else None,
            "evento": evento,
            "detalle": detalle or {},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256((hash_previo + "|" + payload).encode("utf-8")).hexdigest()


def registrar_evento(con, tenant_id, usuario_id, evento: str, detalle: dict | None = None) -> None:
    """Agrega un evento a la bitácora de la empresa usando la conexión dada."""
    datos = detalle or {}
    con.execute("SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", (f"bitacora:{tenant_id}",))
    fila = con.execute(
        "SELECT hash FROM bitacora WHERE tenant_id = %s ORDER BY id DESC LIMIT 1", (str(tenant_id),)
    ).fetchone()
    hash_previo = (fila["hash"] if fila and fila["hash"] else "0" * 64)
    hash_actual = hash_evento(hash_previo, tenant_id, usuario_id, evento, datos)
    try:
        firma = json.dumps(firmar_hibrido(hash_actual.encode("utf-8")), ensure_ascii=False, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        firma = None
    con.execute(
        """
        INSERT INTO bitacora (tenant_id, usuario_id, evento, detalle, hash_previo, hash, firma)
        VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
        """,
        (
            str(tenant_id),
            str(usuario_id) if usuario_id else None,
            evento,
            json.dumps(datos, ensure_ascii=False),
            hash_previo,
            hash_actual,
            firma,
        ),
    )
