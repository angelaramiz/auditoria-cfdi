"""Segunda revisión obligatoria antes de cerrar el mes.

Decisión de Angel (25-dic-2026):
- «sistema y persona distinta»: la segunda revisión son dos pasos. El sistema
  vuelve a auditar la factura y después la confirma una persona con rol que ya
  puede ajustar, distinta de quien dio el primer LISTO. Ninguno de los dos
  pasos basta por sí solo.
- El segundo LISTO es un dato separado del primero, con quién y cuándo; no
  toca el XML ni importes. Si la factura cambia después de la auditoría del
  sistema, se repiten los dos pasos.
- Si el primer LISTO lo dio el sistema (auditoría automática), cualquier
  persona autorizada puede confirmar. Si lo dio una persona, el servidor
  compara identificadores de usuario y rechaza a esa misma persona.
- Canceladas y traslados (comprobante T) no detienen el cierre: salen en una
  lista aparte de excluidas, salvo que estén pendientes de revisión tras una
  cancelación posterior al LISTO.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from psycopg.rows import dict_row

import paneles

VERSION_REGLAS = "2026-12-25.2"


def permitir_segunda_revision(rol: str | None) -> bool:
    """La persona que confirma necesita un rol que ya pueda ajustar."""
    return rol in paneles.ROLES_CONTROL


def _hash_payload(payload: dict[str, Any]) -> str:
    texto = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def huella_factura(factura: dict[str, Any] | None) -> str:
    """Versión estable de la factura para invalidar aceptaciones y auditorías.

    Incluye el XML y los campos que participan en el resultado. Un cambio en la
    factura (reimportación con otro XML o datos) cambia la huella.
    """
    factura = factura or {}
    campos = (
        "uuid_cfdi", "tipo", "rfc_emisor", "nombre_emisor", "rfc_receptor",
        "fecha", "moneda", "tipo_cambio", "metodo_pago", "forma_pago",
        "subtotal", "descuento", "total", "iva_trasladado", "iva_retenido",
        "isr_retenido", "ieps", "estatus_sat", "uuid_relacionado", "xml_hash",
    )
    payload = {}
    for campo in campos:
        valor = factura.get(campo)
        payload[campo] = None if valor is None else str(valor)
    return _hash_payload(payload)


def _payload_resultado(estado: str | None, cuenta: str | None, bloqueos: list[Any], *, en_revision: bool = False) -> dict[str, Any]:
    claves = sorted(json.dumps(list(clave), ensure_ascii=False, separators=(",", ":"), default=str) for clave in bloqueos)
    return {
        "estado": estado or "SIN_AUDITORIA",
        "cuenta": cuenta,
        "bloqueos": claves,
        "en_revision": bool(en_revision),
    }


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


def _bloqueos_actuales(automatico: dict | None, estatus_sat: Any) -> list:
    return [
        paneles.clave_hallazgo(h)
        for h in paneles.hallazgos_con_vigencia(automatico, estatus_sat)
        if h.get("gravedad") == "BLOQUEO"
    ]


def huella_efectiva(
    con,
    tenant_id: str,
    factura: dict[str, Any],
    *,
    automatico: dict[str, Any] | None = None,
    ajustes: list[dict[str, Any]] | None = None,
    regreso: dict[str, Any] | None = None,
) -> str:
    """Huella del resultado efectivo actual (incluye regreso vigente)."""
    auto = automatico if automatico is not None else paneles.auditoria_automatica(con, tenant_id, factura["id"])
    ajustes_usados = ajustes if ajustes is not None else paneles.ajustes_vigentes(con, tenant_id, factura["id"])
    reg = regreso if regreso is not None else paneles.regreso_vigente(con, tenant_id, factura["id"])
    efectivo = paneles.resultado_efectivo(
        auto,
        ajustes_usados,
        estatus_sat=factura.get("estatus_sat"),
        regreso=reg,
        version_factura=factura.get("xml_hash"),
    )
    en_revision = bool(efectivo.get("regreso_revision")) or efectivo.get("fuente_estado") == "revision"
    payload = _payload_resultado(
        efectivo.get("estado"),
        efectivo.get("cuenta"),
        _bloqueos_actuales(auto, factura.get("estatus_sat")),
        en_revision=en_revision,
    )
    return _hash_payload(payload)


# ---------------------------------------------------------------------------
# Quién dio el primer LISTO y exclusiones
# ---------------------------------------------------------------------------

def primer_listo(
    con,
    tenant_id: str,
    factura: dict[str, Any],
    automatico: dict[str, Any] | None,
    ajustes: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Devuelve quién sostiene el primer LISTO vigente de la factura.

    Si hay un ajuste manual de resultado vigente con valor LISTO, la persona
    que lo creó es quien dio el primer LISTO. Si el LISTO es automático, el
    primero lo dio el sistema. Si la factura no está LISTO, devuelve None.
    """
    ajuste = next(
        (
            a for a in ajustes
            if a.get("tipo") == "resultado"
            and a.get("estado", "vigente") == "vigente"
            and a.get("valor_nuevo") == "LISTO"
        ),
        None,
    )
    if ajuste:
        usuario = None
        if ajuste.get("creado_por"):
            fila = con.execute(
                "SELECT email, nombre FROM usuarios WHERE id = %s",
                (str(ajuste["creado_por"]),),
            ).fetchone()
            usuario = dict(fila) if fila else None
        return {
            "origen": "usuario",
            "usuario_id": str(ajuste["creado_por"]) if ajuste.get("creado_por") else None,
            "email": (usuario or {}).get("email"),
            "nombre": (usuario or {}).get("nombre"),
            "motivo": ajuste.get("motivo"),
            "ajuste_id": str(ajuste.get("id")) if ajuste.get("id") else None,
        }
    if automatico and automatico.get("estado") == "LISTO":
        return {
            "origen": "sistema",
            "usuario_id": None,
            "email": None,
            "nombre": "Sistema",
            "motivo": None,
            "ajuste_id": None,
        }
    return None


def cancelacion_confirmada_sat(con, tenant_id: str, factura_id: Any) -> bool:
    """True solo si la última consulta SAT guardada para la factura la canceló."""
    if con is None or not tenant_id or not factura_id:
        return False
    fila = con.execute(
        "SELECT estado FROM sat_estatus_cfdi "
        "WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY consultado_en DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    if not fila:
        return False
    estado = fila["estado"] if isinstance(fila, dict) else fila[0]
    return str(estado or "").strip().lower() in ("cancelado", "cancelada")


def motivo_exclusion(
    factura: dict[str, Any],
    efectivo: dict[str, Any],
    *,
    con=None,
    tenant_id: str | None = None,
    cancelada_sat: bool | None = None,
) -> str | None:
    """Motivo por el que una factura no necesita segunda revisión, o None.

    Solo datos comprobados: tipo de comprobante T (traslado) confirmado por un
    XML, o cancelación con respuesta del SAT guardada como evidencia. Una hoja
    de cálculo que diga T no excluye: hasta que llegue el XML es una copia que
    debe revisarse. Una cancelación puesta solo por una hoja tampoco excluye:
    primero alguien debe revisarla. Total cero o no encontrada en el SAT tampoco
    excluyen.
    """
    if efectivo.get("fuente_estado") == "revision" or efectivo.get("regreso_revision"):
        return None
    estatus = str(factura.get("estatus_sat") or "vigente").strip().lower()
    if estatus in ("cancelada", "cancelado"):
        if cancelada_sat is None:
            cancelada_sat = (
                cancelacion_confirmada_sat(con, tenant_id, factura.get("id"))
                if con is not None and tenant_id
                else False
            )
        return "cancelada" if cancelada_sat else None
    if (
        str(factura.get("tipo") or "").strip().upper() == "T"
        and str(factura.get("procedencia") or "").strip().lower() == "xml"
    ):
        return "traslado"
    return None


def puede_confirmar_persona(
    rol: str | None,
    primer: dict[str, Any] | None,
    usuario_id: Any,
) -> tuple[bool, str | None]:
    """Valida rol y que la persona sea distinta de quien dio el primer LISTO."""
    if not permitir_segunda_revision(rol):
        return False, "rol_sin_permiso"
    if not primer:
        return False, "sin_primer_listo"
    if primer.get("origen") == "usuario" and primer.get("usuario_id"):
        if str(primer["usuario_id"]) == str(usuario_id or ""):
            return False, "misma_persona"
    return True, None


# ---------------------------------------------------------------------------
# Auditoría del sistema y confirmación de la persona
# ---------------------------------------------------------------------------

def auditoria_sistema_vigente(con, tenant_id: str, factura_id: Any) -> dict[str, Any] | None:
    fila = con.execute(
        "SELECT * FROM flujo_segunda_revision_auditoria "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' "
        "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    return dict(fila) if fila else None


def auditoria_sistema_publica(fila: dict[str, Any] | None) -> dict[str, Any] | None:
    if not fila:
        return None
    hallazgos = fila.get("hallazgos") or []
    bloqueos = fila.get("bloqueos") or []
    if isinstance(hallazgos, str):
        hallazgos = json.loads(hallazgos)
    if isinstance(bloqueos, str):
        bloqueos = json.loads(bloqueos)
    return {
        "id": str(fila["id"]),
        "auditoria_id": str(fila["auditoria_id"]) if fila.get("auditoria_id") else None,
        "ejecutada_en": paneles.iso(fila.get("ejecutada_en")),
        "version_reglas": fila.get("version_reglas"),
        "resultado": fila.get("resultado"),
        "resultado_efectivo": fila.get("resultado_efectivo"),
        "hallazgos": hallazgos,
        "bloqueos": bloqueos,
        "huella_resultado": fila.get("huella_resultado"),
        "huella_factura": fila.get("huella_factura"),
        "estado": fila.get("estado") or "vigente",
    }


def auditoria_sistema_valida(
    con,
    tenant_id: str,
    factura: dict[str, Any],
    *,
    automatico: dict[str, Any] | None = None,
    ajustes: list[dict[str, Any]] | None = None,
    regreso: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Auditoría del sistema vigente que corresponde a la versión y resultado actuales."""
    fila = auditoria_sistema_vigente(con, tenant_id, factura["id"])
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
        version_factura=factura.get("xml_hash"),
    )
    if (
        efectivo.get("estado") != "LISTO"
        or efectivo.get("regreso_revision")
        or efectivo.get("fuente_estado") == "revision"
        or motivo_exclusion(factura, efectivo, con=con, tenant_id=tenant_id)
    ):
        return None
    if fila.get("huella_factura") != huella_factura(factura):
        return None
    huella = _hash_payload(_payload_resultado(
        efectivo.get("estado"),
        efectivo.get("cuenta"),
        _bloqueos_actuales(auto, factura.get("estatus_sat")),
        en_revision=False,
    ))
    if fila.get("huella_resultado") != huella:
        return None
    return fila


def _consultar_lote(con, sql: str, parametros: tuple) -> list[dict[str, Any]]:
    with con.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql, parametros)
        return [dict(f) for f in cursor.fetchall()]


def evaluar_facturas_lote(con, tenant_id: str, filas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Evalúa segunda revisión de muchas facturas con una consulta por tabla.

    Devuelve un registro por factura de entrada en el mismo orden, con el mismo
    criterio que vigente_valida/auditoria_sistema_valida y motivo_exclusion.
    Evita las decenas de consultas por factura que hacían lenta la lista y la
    constancia de cierre con miles de CFDI.
    """
    if not filas:
        return []
    tenant = str(tenant_id)
    ids = [str(f["id"]) for f in filas]
    auditorias = _consultar_lote(
        con,
        "SELECT DISTINCT ON (factura_id) factura_id, id, estado, cuenta, ejecutada_en "
        "FROM auditorias WHERE tenant_id = %s AND factura_id = ANY(%s::uuid[]) "
        "ORDER BY factura_id, ejecutada_en DESC, id DESC",
        (tenant, ids),
    )
    aud_ids = [str(a["id"]) for a in auditorias]
    hallazgos_por_aud: dict[str, list[dict[str, Any]]] = {}
    if aud_ids:
        for h in _consultar_lote(
            con,
            "SELECT auditoria_id, id, gate, codigo, gravedad, mensaje, esperado, encontrado, "
            "causante, accion, estado, nota, actualizado_en FROM hallazgos "
            "WHERE tenant_id = %s AND auditoria_id = ANY(%s::uuid[]) ORDER BY auditoria_id, id",
            (tenant, aud_ids),
        ):
            h["auditoria_id"] = str(h["auditoria_id"])
            h["actualizado_en"] = paneles.iso(h.get("actualizado_en"))
            hallazgos_por_aud.setdefault(h["auditoria_id"], []).append(h)
    automaticos: dict[str, dict[str, Any]] = {}
    for a in auditorias:
        fid = str(a["factura_id"])
        lista_h = hallazgos_por_aud.get(str(a["id"]), [])
        automaticos[fid] = {
            "auditoria_id": str(a["id"]),
            "estado": a["estado"],
            "cuenta": a["cuenta"],
            "ejecutada_en": paneles.iso(a.get("ejecutada_en")),
            "bloqueos": sum(1 for h in lista_h if h.get("gravedad") == "BLOQUEO"),
            "alertas": sum(1 for h in lista_h if h.get("gravedad") == "ALERTA"),
            "total_hallazgos": len(lista_h),
            "hallazgos": lista_h,
        }
    ajustes_por: dict[str, list[dict[str, Any]]] = {}
    for a in _consultar_lote(
        con,
        "SELECT * FROM flujo_ajustes_manuales WHERE tenant_id = %s AND factura_id = ANY(%s::uuid[]) "
        "AND estado = 'vigente' ORDER BY factura_id, creado_en DESC, id DESC",
        (tenant, ids),
    ):
        ajustes_por.setdefault(str(a["factura_id"]), []).append(a)
    regresos_por: dict[str, dict[str, Any]] = {}
    for r in _consultar_lote(
        con,
        "SELECT * FROM flujo_regresos_revision WHERE tenant_id = %s AND factura_id = ANY(%s::uuid[]) "
        "AND estado = 'vigente' ORDER BY factura_id, desde DESC, id DESC",
        (tenant, ids),
    ):
        regresos_por.setdefault(str(r["factura_id"]), r)
    sistemas_por: dict[str, dict[str, Any]] = {}
    for s in _consultar_lote(
        con,
        "SELECT * FROM flujo_segunda_revision_auditoria WHERE tenant_id = %s "
        "AND factura_id = ANY(%s::uuid[]) AND estado = 'vigente' "
        "ORDER BY factura_id, ejecutada_en DESC, id DESC",
        (tenant, ids),
    ):
        sistemas_por.setdefault(str(s["factura_id"]), s)
    confirmaciones_por: dict[str, dict[str, Any]] = {}
    for c in _consultar_lote(
        con,
        "SELECT * FROM flujo_segunda_revision WHERE tenant_id = %s AND factura_id = ANY(%s::uuid[]) "
        "AND estado = 'vigente' ORDER BY factura_id, otorgado_en DESC, id DESC",
        (tenant, ids),
    ):
        confirmaciones_por.setdefault(str(c["factura_id"]), c)
    sat_cancelada: dict[str, bool] = {}
    for s in _consultar_lote(
        con,
        "SELECT DISTINCT ON (factura_id) factura_id, estado FROM sat_estatus_cfdi "
        "WHERE tenant_id = %s AND factura_id = ANY(%s::uuid[]) "
        "ORDER BY factura_id, consultado_en DESC, id DESC",
        (tenant, ids),
    ):
        sat_cancelada[str(s["factura_id"])] = str(s.get("estado") or "").strip().lower() in ("cancelado", "cancelada")
    usuarios = {
        str(u["id"]): u
        for u in _consultar_lote(
            con, "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s", (tenant,)
        )
    }
    salida: list[dict[str, Any]] = []
    for factura in filas:
        fid = str(factura["id"])
        automatico = automaticos.get(fid)
        ajustes = ajustes_por.get(fid, [])
        regreso = regresos_por.get(fid)
        efectivo = paneles.resultado_efectivo(
            automatico,
            ajustes,
            estatus_sat=factura.get("estatus_sat"),
            regreso=regreso,
            version_factura=factura.get("xml_hash"),
        )
        exclusion = motivo_exclusion(
            factura, efectivo, cancelada_sat=sat_cancelada.get(fid, False)
        )
        h_vigentes = paneles.hallazgos_con_vigencia(automatico, factura.get("estatus_sat"))
        bloqueos = [h for h in h_vigentes if h.get("gravedad") == "BLOQUEO"]
        bloqueos_claves = [paneles.clave_hallazgo(h) for h in bloqueos]
        primer = None
        for a in ajustes:
            if a.get("tipo") == "resultado" and a.get("estado", "vigente") == "vigente" and a.get("valor_nuevo") == "LISTO":
                usuario = usuarios.get(str(a.get("creado_por"))) if a.get("creado_por") else None
                primer = {
                    "origen": "usuario",
                    "usuario_id": str(a["creado_por"]) if a.get("creado_por") else None,
                    "email": (usuario or {}).get("email"),
                    "nombre": (usuario or {}).get("nombre"),
                    "motivo": a.get("motivo"),
                    "ajuste_id": str(a.get("id")) if a.get("id") else None,
                }
                break
        if not primer and automatico and automatico.get("estado") == "LISTO":
            primer = {
                "origen": "sistema",
                "usuario_id": None,
                "email": None,
                "nombre": "Sistema",
                "motivo": None,
                "ajuste_id": None,
            }
        sistema_valido = None
        if exclusion is None:
            sistema = sistemas_por.get(fid)
            if sistema:
                huella_actual = huella_factura(factura)
                huella_esperada = _hash_payload(_payload_resultado(
                    efectivo.get("estado"), efectivo.get("cuenta"), bloqueos_claves, en_revision=False
                ))
                if not (
                    efectivo.get("estado") != "LISTO"
                    or efectivo.get("regreso_revision")
                    or efectivo.get("fuente_estado") == "revision"
                    or sistema.get("huella_factura") != huella_actual
                    or sistema.get("huella_resultado") != huella_esperada
                ):
                    sistema_valido = sistema
        revision_valida = None
        if exclusion is None and sistema_valido is not None:
            conf = confirmaciones_por.get(fid)
            if conf and (conf.get("origen") or "usuario") == "usuario" and conf.get("auditoria_sistema_id") and conf.get("otorgado_por"):
                if (
                    str(conf["auditoria_sistema_id"]) == str(sistema_valido["id"])
                    and efectivo.get("estado") == "LISTO"
                    and not efectivo.get("regreso_revision")
                    and efectivo.get("fuente_estado") != "revision"
                    and (not conf.get("huella_factura") or conf.get("huella_factura") == huella_factura(factura))
                    and not (
                        primer
                        and primer.get("origen") == "usuario"
                        and str(primer.get("usuario_id")) == str(conf.get("otorgado_por"))
                    )
                    and conf.get("huella_resultado") == _hash_payload(_payload_resultado(
                        efectivo.get("estado"), efectivo.get("cuenta"), bloqueos_claves, en_revision=False
                    ))
                ):
                    revision_valida = conf
        motivo = None
        en_revision = bool(
            regreso
            or efectivo.get("regreso_revision")
            or efectivo.get("fuente_estado") == "revision"
        )
        if exclusion is None:
            if efectivo.get("estado") != "LISTO" or en_revision:
                if en_revision:
                    motivo = "en_revision"
                else:
                    estado = efectivo.get("estado") or "SIN_AUDITORIA"
                    motivo = "excepcion" if estado == "EXCEPCION" else (
                        "sin_auditoria" if estado == "SIN_AUDITORIA" else str(estado).lower()
                    )
            elif not sistema_valido:
                motivo = "sin_auditoria_sistema"
            elif not revision_valida:
                motivo = "sin_confirmacion"
        salida.append({
            "factura": factura,
            "automatico": automatico,
            "ajustes": ajustes,
            "regreso": regreso,
            "efectivo": efectivo,
            "exclusion": exclusion,
            "sistema": sistema_valido,
            "revision": revision_valida,
            "primer": primer,
            "bloqueos": bloqueos,
            "motivo": motivo,
        })
    return salida


def invalidar_auditoria_sistema(
    con,
    tenant_id: str,
    factura_id: Any,
    motivo: str,
    *,
    usuario_id: Any = None,
) -> int:
    limpio = str(motivo or "La factura cambió después de la auditoría del sistema")[:500]
    cursor = con.execute(
        """
        UPDATE flujo_segunda_revision_auditoria
           SET estado = 'anulada', anulada_por = %s, anulada_en = now(), motivo_anulacion = %s
         WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'
        """,
        (str(usuario_id) if usuario_id else None, limpio, str(tenant_id), str(factura_id)),
    )
    return int(cursor.rowcount or 0)


def segunda_revision_vigente(con, tenant_id: str, factura_id: Any) -> dict[str, Any] | None:
    fila = con.execute(
        "SELECT * FROM flujo_segunda_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' "
        "ORDER BY otorgado_en DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    return dict(fila) if fila else None


def segunda_revision_publica(con_o_fila, fila: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Forma pública de la confirmación final (compatibilidad: recibe fila o con+fila)."""
    if isinstance(con_o_fila, dict) and fila is None:
        fila = con_o_fila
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
        },
        "otorgado_en": paneles.iso(fila.get("otorgado_en")),
        "motivo": fila.get("motivo"),
        "estado": fila.get("estado") or "vigente",
        "huella_resultado": fila.get("huella_resultado"),
        "huella_factura": fila.get("huella_factura"),
        "auditoria_sistema_id": str(fila["auditoria_sistema_id"]) if fila.get("auditoria_sistema_id") else None,
        "sistema_version_reglas": fila.get("sistema_version_reglas"),
        "sistema_ejecutada_en": paneles.iso(fila.get("sistema_ejecutada_en")),
        "sistema_resultado": fila.get("sistema_resultado"),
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
    """Devuelve la confirmación vigente solo si consta con auditoría del sistema y persona distinta."""
    fila = segunda_revision_vigente(con, tenant_id, factura["id"])
    if not fila:
        return None
    if (fila.get("origen") or "usuario") != "usuario":
        return None
    if not fila.get("auditoria_sistema_id") or not fila.get("otorgado_por"):
        return None
    auto = automatico if automatico is not None else paneles.auditoria_automatica(con, tenant_id, factura["id"])
    ajustes_usados = ajustes if ajustes is not None else paneles.ajustes_vigentes(con, tenant_id, factura["id"])
    reg = regreso if regreso is not None else paneles.regreso_vigente(con, tenant_id, factura["id"])
    sistema = auditoria_sistema_valida(
        con, tenant_id, factura, automatico=auto, ajustes=ajustes_usados, regreso=reg
    )
    if not sistema or str(sistema["id"]) != str(fila["auditoria_sistema_id"]):
        return None
    efectivo = paneles.resultado_efectivo(
        auto,
        ajustes_usados,
        estatus_sat=factura.get("estatus_sat"),
        regreso=reg,
        version_factura=factura.get("xml_hash"),
    )
    if efectivo.get("estado") != "LISTO" or efectivo.get("regreso_revision") or efectivo.get("fuente_estado") == "revision":
        return None
    if fila.get("huella_factura") and fila.get("huella_factura") != huella_factura(factura):
        return None
    primer = primer_listo(con, tenant_id, factura, auto, ajustes_usados)
    if primer and primer.get("origen") == "usuario" and str(primer.get("usuario_id")) == str(fila.get("otorgado_por")):
        return None
    huella = _hash_payload(_payload_resultado(
        efectivo.get("estado"),
        efectivo.get("cuenta"),
        _bloqueos_actuales(auto, factura.get("estatus_sat")),
        en_revision=False,
    ))
    if fila.get("huella_resultado") != huella:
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
    """Anula la confirmación vigente conservando el historial."""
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
    """Pierde el segundo LISTO y la auditoría del sistema si el resultado cambió."""
    if antes == despues:
        return 0
    invalidar_auditoria_sistema(
        con, tenant_id, factura_id, "La factura cambió después de la auditoría del sistema", usuario_id=usuario_id
    )
    return invalidar_segunda_revision(
        con, tenant_id, factura_id, motivo, usuario_id=usuario_id, email=email
    )
