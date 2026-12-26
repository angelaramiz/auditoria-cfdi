"""Explicación determinista de por qué una factura quedó en su estado efectivo.

No usa IA ni inventa causas: arma frases con el estado efectivo, el regreso a
revisión, el ajuste manual vigente, la última consulta SAT y los bloqueos
abiertos de las puertas G1-G6. Las contradicciones de Fuente de verdad no
deciden el estado; viven en el bloque de Comprobaciones.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

ESTADO_LISTO = "LISTO"
ESTADO_EXCEPCION = "EXCEPCION"
ESTADO_SIN_AUDITORIA = "SIN_AUDITORIA"

_ETIQUETAS_ESTADO = {
    "LISTO": "Listo",
    "EXCEPCION": "Excepción",
    "SIN_AUDITORIA": "Sin auditoría",
}
_ETIQUETAS_SAT = {
    "cancelada": "Cancelada",
    "cancelado": "Cancelada",
    "no_encontrada": "No encontrada",
    "no_encontrado": "No encontrada",
}
_ESTADOS_ABIERTOS = ("abierto", "en_revision")


def _etiqueta_estado(valor: Any) -> str:
    codigo = str(valor or "").strip().upper()
    return _ETIQUETAS_ESTADO.get(codigo, codigo.title() if codigo else "Sin auditoría")


def _fecha_hora(valor: Any, zona: ZoneInfo | None) -> str:
    if not valor:
        return "fecha no registrada"
    texto = str(valor).strip()
    try:
        fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return texto
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    use_zona = zona or ZoneInfo("America/Mexico_City")
    return fecha.astimezone(use_zona).strftime("%d/%m/%Y %H:%M")


def _bloqueos_regreso(regreso: dict[str, Any]) -> list[dict[str, Any]]:
    return [b for b in (regreso.get("bloqueos_detalle") or []) if isinstance(b, dict)]


def _es_bloqueo_sat(bloqueo: dict[str, Any]) -> bool:
    return str(bloqueo.get("codigo") or "").strip().upper() == "VIG_ESTATUS"


def _bloqueos_abiertos(auditoria: dict[str, Any] | None) -> list[dict[str, Any]]:
    abiertos: list[dict[str, Any]] = []
    for gate in (auditoria or {}).get("gates") or []:
        codigo_gate = str(gate.get("codigo") or "")
        for hallazgo in gate.get("hallazgos") or []:
            if (
                str(hallazgo.get("gravedad") or "").strip().upper() == "BLOQUEO"
                and str(hallazgo.get("estado") or "").strip().lower() in _ESTADOS_ABIERTOS
            ):
                abiertos.append({
                    "gate": codigo_gate,
                    "codigo": hallazgo.get("codigo"),
                    "mensaje": hallazgo.get("mensaje"),
                    "esperado": hallazgo.get("esperado"),
                    "encontrado": hallazgo.get("encontrado"),
                    "causante": hallazgo.get("causante"),
                    "accion": hallazgo.get("accion"),
                    "estado": hallazgo.get("estado"),
                })
    return abiertos


def construir_explicacion(
    factura: dict[str, Any],
    auditoria: dict[str, Any] | None,
    zona: ZoneInfo | None = None,
) -> dict[str, Any]:
    """Devuelve los motivos ordenados que explican el estado efectivo.

    Orden: (1) regreso a revisión, cambio posterior o SAT ya no vigente;
    (2) ajuste manual vigente; (3) todos los bloqueos abiertos de G1-G6;
    (4) si no hay causa, Listo automático, Sin auditoría o el dato que falta.
    """
    estado = str(factura.get("estado_auditoria") or ESTADO_SIN_AUDITORIA).strip().upper()
    regreso = factura.get("regreso_revision") if isinstance(factura.get("regreso_revision"), dict) else None
    ajuste = factura.get("ajuste_manual") if isinstance(factura.get("ajuste_manual"), dict) else None
    items: list[dict[str, Any]] = []
    sat_explicado = False

    if estado == ESTADO_EXCEPCION and regreso:
        bloques = _bloqueos_regreso(regreso)
        bloques_sat = [b for b in bloques if _es_bloqueo_sat(b)]
        otros = [b for b in bloques if not _es_bloqueo_sat(b)]

        # Si el regreso viene de un cambio de estatus SAT sin nueva auditoría,
        # se explica como SAT no vigente y no se atribuye a las puertas ni a
        # un ajuste manual. También se cubre el caso equivalente sin regreso
        # materializado, cuando la factura automática estaba Lista y el SAT la
        # reporta cancelada o no encontrada.
        estatus_sat = str(factura.get("estatus_sat_visible") or "").strip().lower()
        sat_por_consulta = (
            estatus_sat in ("cancelada", "no_encontrada")
            and str(factura.get("estado_automatico") or "").strip().upper() == ESTADO_LISTO
        )
        if bloques_sat or sat_por_consulta or (regreso.get("origen") == "automatico" and not bloques and not ajuste and estatus_sat in ("cancelada", "no_encontrada")):
            etiqueta_sat = _ETIQUETAS_SAT.get(estatus_sat, "no vigente")
            consultado_en = regreso.get("desde") or factura.get("sat_consultado_en")
            fecha_consulta = _fecha_hora(consultado_en, zona)
            estado_anterior = _etiqueta_estado(regreso.get("estado_anterior") or factura.get("estado_automatico") or "LISTO")
            items.append({
                "tipo": "sat_no_vigente",
                "titulo": "El SAT ya no la reporta vigente",
                "texto": (
                    f"El SAT ya no la reporta vigente: su última consulta, del {fecha_consulta}, "
                    f"la reporta {etiqueta_sat}. La factura había quedado {estado_anterior}; "
                    f"por eso su estado efectivo es Excepción."
                ),
                "fecha_consulta": consultado_en,
                "estatus_sat": estatus_sat,
                "estado_anterior": estado_anterior,
            })
            sat_explicado = True

        if otros or not bloques_sat:
            if not (sat_explicado and not otros):
                desde = _fecha_hora(regreso.get("desde"), zona)
                estado_anterior = _etiqueta_estado(regreso.get("estado_anterior") or "LISTO")
                detalle = [
                    {
                        "gate": b.get("gate"),
                        "codigo": b.get("codigo"),
                        "mensaje": b.get("mensaje"),
                    }
                    for b in (otros if bloques_sat else bloques)
                ]
                if detalle:
                    lista = "; ".join(
                        f"{b['gate'] or 'puerta'} · {b['codigo'] or 'bloqueo'}: {b['mensaje'] or 'bloqueo abierto'}"
                        for b in detalle
                    )
                    texto = (
                        f"Regresó a revisión el {desde}: la factura había quedado {estado_anterior} "
                        f"y ahora está en Excepción por {len(detalle)} bloqueo(s): {lista}. "
                        "Un rol autorizado (administrador o fiscalista) puede volver a marcarla Listo con motivo."
                    )
                else:
                    texto = (
                        f"Regresó a revisión el {desde}: la factura había quedado {estado_anterior} "
                        "y ahora está en Excepción por un bloqueo posterior. Un rol autorizado "
                        "(administrador o fiscalista) puede volver a marcarla Listo con motivo."
                    )
                items.append({
                    "tipo": "regreso",
                    "titulo": "Regresó a revisión",
                    "texto": texto,
                    "desde": regreso.get("desde"),
                    "estado_anterior": estado_anterior,
                    "bloqueos": detalle,
                })

    if ajuste:
        quien = (
            (ajuste.get("creado_por") or {}).get("nombre")
            or (ajuste.get("creado_por") or {}).get("email")
            or "un usuario autorizado"
        )
        fecha = _fecha_hora(ajuste.get("creado_en"), zona)
        anterior = _etiqueta_estado(ajuste.get("valor_anterior") or factura.get("estado_automatico") or "SIN_AUDITORIA")
        nuevo = _etiqueta_estado(ajuste.get("valor_nuevo") or estado)
        motivo = str(ajuste.get("motivo") or "sin motivo registrado").strip()
        automatico = _etiqueta_estado(factura.get("estado_automatico") or ajuste.get("valor_anterior") or "SIN_AUDITORIA")
        items.append({
            "tipo": "ajuste_manual",
            "titulo": "Ajuste manual vigente",
            "texto": (
                f"{quien} ajustó el resultado el {fecha}, de {anterior} a {nuevo}, "
                f"con motivo: «{motivo}». El resultado automático se conserva ({automatico}) "
                "y el XML original no se modifica."
            ),
            "autor": quien,
            "fecha": ajuste.get("creado_en"),
            "valor_anterior": anterior,
            "valor_nuevo": nuevo,
            "motivo": motivo,
            "resultado_automatico": automatico,
        })

    if estado == ESTADO_EXCEPCION:
        abiertos = _bloqueos_abiertos(auditoria)
        for bloqueo in abiertos:
            if sat_explicado and str(bloqueo.get("codigo") or "").strip().upper() == "VIG_ESTATUS":
                # La causa SAT ya se explicó como «SAT ya no vigente»; no se
                # duplica como si fuera una puerta distinta.
                continue
            detalles = {
                clave: bloqueo.get(campo)
                for clave, campo in (
                    ("Esperado", "esperado"),
                    ("Encontrado", "encontrado"),
                    ("Causante", "causante"),
                    ("Acción", "accion"),
                )
                if bloqueo.get(campo) not in (None, "")
            }
            items.append({
                "tipo": "bloqueo",
                "titulo": f"{bloqueo.get('gate') or 'Puerta'} · {bloqueo.get('codigo') or 'BLOQUEO'}",
                "texto": str(bloqueo.get("mensaje") or "Bloqueo abierto sin mensaje registrado."),
                "gate": bloqueo.get("gate"),
                "codigo": bloqueo.get("codigo"),
                "detalles": detalles,
                "estado": bloqueo.get("estado"),
            })
        if not items:
            items.append({
                "tipo": "sin_informacion",
                "titulo": "Falta detalle de la Excepción",
                "texto": (
                    "El estado efectivo es Excepción, pero no hay bloqueos abiertos, "
                    "regreso ni ajuste registrados que la expliquen. No se inventa una causa."
                ),
            })
    elif estado == ESTADO_LISTO:
        if not ajuste:
            items.append({
                "tipo": "listo_automatico",
                "titulo": "Listo automático",
                "texto": "Las puertas automáticas G1–G6 pasaron y la factura quedó Lista sin ajuste manual.",
            })
    elif estado == ESTADO_SIN_AUDITORIA:
        items.append({
            "tipo": "sin_auditoria",
            "titulo": "Sin auditoría",
            "texto": "Todavía no hay una auditoría registrada para esta factura.",
        })
    else:
        items.append({
            "tipo": "sin_informacion",
            "titulo": "Estado no reconocido",
            "texto": f"El estado efectivo «{estado}» no tiene una explicación registrada; falta información.",
        })

    return {
        "estado": estado,
        "estado_etiqueta": _etiqueta_estado(estado),
        "items": items,
        "texto": " ".join(item["texto"] for item in items),
    }
