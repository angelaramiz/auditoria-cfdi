"""Segunda revisión obligatoria antes de cerrar el mes.

Regla de Angel (25-dic-2026, 2:22 AM UTC-6): antes de cerrar el mes se corrobora
cada factura; mientras a una sola le falte el segundo LISTO, el mes no se
cierra. El segundo LISTO es un dato separado del primero, con quién o qué lo
dio y cuándo; no sustituye al primero ni toca el XML.

La decisión pendiente de Angel sobre quién puede dar el segundo LISTO
(persona distinta de la primera, cualquier persona autorizada o el sistema) vive
aislada en ``permitir_segunda_revision``. Por ahora permite a administrador y
fiscalista; cambiar solo esa función cuando Angel responda.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import paneles


def permitir_segunda_revision(rol: str | None) -> bool:
    """ÚNICO PUNTO de decisión de quién puede dar el segundo LISTO.

    Decisión de Angel pendiente. Valor provisional: cualquier persona
    autorizada para control manual (administrador o fiscalista), sin exigir
    que sea distinta de quien dio el primer LISTO. El sistema también podrá
    emitir un segundo LISTO con origen='sistema' cuando se decida.
    """
    return rol in paneles.ROLES_CONTROL


def _hash_payload(payload: dict[str, Any]) -> str:
    texto = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _payload_resultado(estado: str | None, cuenta: str | None, bloqueos: list[Any]) -> dict[str, Any]:
    claves = sorted(json.dumps(list(clave), ensure_ascii=False, separators=(",", ":")) for clave in bloqueos)
    return {"estado": estado or "SIN_AUDITORIA", "cuenta": cuenta, "bloqueos": claves}


def firma_sin_auditoria() -> str:
    return _hash_payload(_payload_resultado("SIN_AUDITORIA", None, []))


def firma_revision(revision) -> str:
    """Huella estable del resultado de una auditoría recién calculada."""
    bloqueos = []
    for gate in revision.gates:
        for h in gate.hallazgos:
            if getattr(h, "gravedad", None) != "BLOQUEO":
                continue
            bloqueos.append(paneles.clave_hallazgo({
                "gate": gate.codigo,
                "codigo": h.codigo,
                "mensaje": h.mensaje,
                "esperado": h.esperado,
                "encontrado": h.encontrado,
            }))
    return _hash_payload(_payload_resultado(revision.estado, revision.cuenta, bloqueos))


def firma_auditoria_guardada(con, tenant_id: str, auditoria_id: Any) -> str | None:
    if not auditoria_id:
        return None
    fila = con.execute(
        "SELECT estado, cuenta FROM auditorias WHERE tenant_id = %s AND id = %s",
        (str(tenant_id), str(auditoria_id)),
    ).fetchone()
    if not fila:
        return None
    estado_fila = fila["estado"] if isinstance(fila, dict) else fila[0]
    cuenta_fila = fila["cuenta"] if isinstance(fila, dict) else fila[1]
    filas = con.execute(
        "SELECT gate, codigo, mensaje, esperado, encontrado FROM hallazgos "
        "WHERE tenant_id = %s AND auditoria_id = %s AND gravedad = 'BLOQUEO' ORDER BY id",
        (str(tenant_id), str(auditoria_id)),
    ).fetchall()
    bloqueos = []
    for h in filas:
        d = dict(h) if isinstance(h, dict) else {
            "gate": h[0], "codigo": h[1], "mensaje": h[2], "esperado": h[3], "encontrado": h[4]
        }
        bloqueos.append(paneles.clave_hallazgo(d))
    return _hash_payload(_payload_resultado(estado_fila, cuenta_fila, bloqueos))


def huella_efectiva(con, tenant_id: str, factura: dict[str, Any]) -> str:
    """Huella del resultado efectivo actual (incluye regreso vigente)."""
    automatico = paneles.auditoria_automatica(con, tenant_id, factura["id"])
    ajustes = paneles.ajustes_vigentes(con, tenant_id, factura["id"])
    regreso = paneles.regreso_vigente(con, tenant_id, factura["id"])
    efectivo = paneles.resultado_efectivo(
        automatico,
        ajustes,
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
    )
    bloqueos = [
        paneles.clave_hallazgo(h)
        for h in paneles.hallazgos_con_vigencia(automatico, factura.get("estatus_sat"))
        if h.get("gravedad") == "BLOQUEO"
    ]
    payload = _payload_resultado(efectivo.get("estado"), efectivo.get("cuenta"), bloqueos)
    payload["en_revision"] = bool(efectivo.get("regreso_revision"))
    return _hash_payload(payload)


def segunda_revision_vigente(con, tenant_id: str, factura_id: Any) -> dict[str, Any] | None:
    fila = con.execute(
        "SELECT * FROM flujo_segunda_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' "
        "ORDER BY otorgado_en DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    return dict(fila) if fila else None


def segunda_revision_publica(fila: dict[str, Any] | None) -> dict[str, Any] | None:
    if not fila:
        return None
    return {
        "id": str(fila["id"]),
        "factura_uuid": fila.get("factura_uuid"),
        "origen": fila.get("origen") or "usuario",
        "otorgado_por": {
            "id": str(fila["otorgado_por"]) if fila.get("otorgado_por") else None,
            "email": fila.get("otorgado_por_email"),
            "nombre": fila.get("otorgado_por_nombre"),
        } if fila.get("origen", "usuario") == "usuario" else {
            "id": None,
            "email": None,
            "nombre": "Sistema",
        },
        "otorgado_en": paneles.iso(fila.get("otorgado_en")),
        "motivo": fila.get("motivo"),
        "estado": fila.get("estado") or "vigente",
        "huella_resultado": fila.get("huella_resultado"),
    }


def vigente_valida(
    con,
    tenant_id: str,
    factura: dict[str, Any],
    *,
    automatico: dict[str, Any] | None = None,
    ajustes: list[dict[str, Any]] | None = None,
    regreso: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Devuelve la segunda revisión vigente solo si sigue correspondiendo al resultado actual."""
    fila = segunda_revision_vigente(con, tenant_id, factura["id"])
    if not fila:
        return None
    auto = automatico if automatico is not None else paneles.auditoria_automatica(con, tenant_id, factura["id"])
    ajustes_usados = ajustes if ajustes is not None else paneles.ajustes_vigentes(con, tenant_id, factura["id"])
    reg = regreso if regreso is not None else paneles.regreso_vigente(con, tenant_id, factura["id"])
    efectivo = paneles.resultado_efectivo(
        auto,
        ajustes_usados,
        estatus_sat=factura.get("estatus_sat"),
        regreso=reg,
    )
    if efectivo.get("estado") != "LISTO" or efectivo.get("regreso_revision"):
        return None
    bloqueos = [
        paneles.clave_hallazgo(h)
        for h in paneles.hallazgos_con_vigencia(auto, factura.get("estatus_sat"))
        if h.get("gravedad") == "BLOQUEO"
    ]
    payload = _payload_resultado(efectivo.get("estado"), efectivo.get("cuenta"), bloqueos)
    payload["en_revision"] = False
    if _hash_payload(payload) != fila.get("huella_resultado"):
        return None
    return fila


def invalidar_segunda_revision(
    con,
    tenant_id: str,
    factura_id: Any,
    motivo: str,
    *,
    usuario_id: Any = None,
    email: str | None = None,
) -> int:
    """Anula la segunda revisión vigente conservando el historial."""
    limpio = str(motivo or "cambió el resultado de la factura")[:500]
    fila = con.execute(
        "SELECT id FROM flujo_segunda_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    if not fila:
        return 0
    cursor = con.execute(
        """
        UPDATE flujo_segunda_revision
           SET estado = 'anulada', anulado_por = %s, anulado_por_email = %s,
               anulado_en = now(), motivo_anulacion = %s
         WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'
        """,
        (
            str(usuario_id) if usuario_id else None,
            email,
            limpio,
            str(tenant_id),
            str(factura_id),
        ),
    )
    return int(cursor.rowcount or 0)


def invalidar_si_cambio_resultado(
    con,
    tenant_id: str,
    factura_id: Any,
    antes: str | None,
    despues: str | None,
    motivo: str,
    *,
    usuario_id: Any = None,
    email: str | None = None,
) -> int:
    """Pierde el segundo LISTO solo si el resultado de la factura cambió."""
    if antes == despues:
        return 0
    return invalidar_segunda_revision(
        con, tenant_id, factura_id, motivo, usuario_id=usuario_id, email=email
    )
