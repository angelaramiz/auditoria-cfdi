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


def _bloque_sigue_vigente(bloque: dict[str, Any], auditoria: dict[str, Any] | None) -> bool:
    """Indica si el bloqueo de un regreso antiguo sigue abierto en la auditoría actual."""
    gates = (auditoria or {}).get("gates") or []
    if not gates:
        return True
    codigo = str(bloque.get("codigo") or "").strip().upper()
    gate_codigo = str(bloque.get("gate") or "").strip().upper()
    for gate in gates:
        if gate_codigo and str(gate.get("codigo") or "").strip().upper() != gate_codigo:
            continue
        for hallazgo in gate.get("hallazgos") or []:
            if (
                str(hallazgo.get("codigo") or "").strip().upper() == codigo
                and str(hallazgo.get("gravedad") or "").strip().upper() == "BLOQUEO"
                and str(hallazgo.get("estado") or "abierto").strip().lower() in _ESTADOS_ABIERTOS
            ):
                return True
    return False


def _etiqueta_gate(estado: Any) -> str:
    codigo = str(estado or "").strip().upper()
    return {
        "PASA": "Pasa",
        "FALLA": "Falla",
        "SIN_VERIFICAR": "Sin verificar",
        "NO_APLICA": "No aplica",
    }.get(codigo, codigo.title() if codigo else "Sin verificar")


def _puertas_no_pasadas(auditoria: dict[str, Any] | None) -> list[str]:
    resultado: list[str] = []
    for gate in (auditoria or {}).get("gates") or []:
        if str(gate.get("estado") or "").strip().upper() != "PASA":
            codigo = str(gate.get("codigo") or "").strip() or "puerta"
            nombre = str(gate.get("nombre") or "").strip()
            etiqueta = _etiqueta_gate(gate.get("estado"))
            base = f"{codigo} {nombre}".strip()
            resultado.append(f"{base} ({etiqueta})")
    return resultado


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
    sat_visible = str(factura.get("estatus_sat_visible") or "").strip().lower()
    sat_consultado_en = factura.get("sat_consultado_en")

    def cuando_texto(valor: Any) -> str:
        if not valor:
            return ""
        fecha = _fecha_hora(valor, zona)
        return "" if fecha == "fecha no registrada" else f" el {fecha}"

    def agregar_cambio_version(desde: Any = None) -> None:
        items.append({
            "tipo": "cambio_version",
            "titulo": "Cambió la versión de la factura",
            "texto": (
                "La factura cambió de versión del XML después del ajuste manual; regresó a revisión"
                f"{cuando_texto(desde)}. La aceptación valía para la versión anterior; por eso su estado "
                "efectivo es Excepción. Un rol autorizado puede revisarla y volver a marcarla Listo con motivo."
            ),
            "desde": desde,
        })

    def agregar_sat_no_vigente(estado_anterior: str) -> None:
        etiqueta_sat = _ETIQUETAS_SAT.get(sat_visible, sat_visible)
        fecha_consulta = _fecha_hora(sat_consultado_en, zona)
        items.append({
            "tipo": "sat_no_vigente",
            "titulo": "El SAT ya no la reporta vigente",
            "texto": (
                f"El SAT ya no la reporta vigente: su última consulta, del {fecha_consulta}, "
                f"la reporta {etiqueta_sat}. La factura había quedado {estado_anterior}; "
                "por eso su estado efectivo es Excepción."
            ),
            "fecha_consulta": sat_consultado_en,
            "estatus_sat": sat_visible,
            "estado_anterior": estado_anterior,
        })

    # La última consulta real al SAT manda: si dice cancelada o no encontrada,
    # se dice siempre con su fecha, aunque exista un regreso anterior por otro
    # motivo (OC, versión del XML) o la factura haya vuelto a Lista y vuelto a caer.
    if (
        estado == ESTADO_EXCEPCION
        and sat_consultado_en
        and sat_visible in ("cancelada", "no_encontrada")
    ):
        estado_previo = (
            regreso.get("estado_anterior")
            if isinstance(regreso, dict)
            else None
        ) or factura.get("estado_automatico") or "LISTO"
        agregar_sat_no_vigente(_etiqueta_estado(estado_previo))
        sat_explicado = True

    if estado == ESTADO_EXCEPCION and regreso:
        bloques = _bloqueos_regreso(regreso)
        bloques_sat = [b for b in bloques if _es_bloqueo_sat(b)]
        otros = [b for b in bloques if not _es_bloqueo_sat(b)]
        estado_anterior = _etiqueta_estado(regreso.get("estado_anterior") or factura.get("estado_automatico") or "LISTO")

        if bloques_sat and not sat_explicado:
            if sat_visible in ("cancelada", "no_encontrada") and sat_consultado_en:
                agregar_sat_no_vigente(estado_anterior)
                sat_explicado = True
            elif sat_visible == "vigente" and sat_consultado_en:
                fecha_consulta = _fecha_hora(sat_consultado_en, zona)
                items.append({
                    "tipo": "regreso",
                    "titulo": "Regresó a revisión; la última consulta la reporta vigente",
                    "texto": (
                        f"Regresó a revisión{cuando_texto(regreso.get('desde'))} porque el estatus SAT de entonces no estaba vigente. "
                        f"La última consulta al SAT, del {fecha_consulta}, la reporta Vigente; falta revisarla "
                        "para confirmar si puede volver a quedar Lista. La factura había quedado "
                        f"{estado_anterior} y su estado efectivo sigue siendo Excepción."
                    ),
                    "fecha_consulta": sat_consultado_en,
                    "fecha_regreso": regreso.get("desde"),
                    "estatus_sat": sat_visible,
                    "estado_anterior": estado_anterior,
                })
                sat_explicado = True
            else:
                # Sin consulta real al SAT: la marca viene de la copia local
                # (CSV) o de un dato sin fecha de consulta. No se inventa una
                # consulta ni una fecha.
                local_raw = ""
                for bloque in bloques_sat:
                    if bloque.get("encontrado"):
                        local_raw = str(bloque.get("encontrado")).strip().lower()
                        break
                if not local_raw:
                    local_raw = str(factura.get("sat_estado") or "cancelada").strip().lower()
                local_txt = {
                    "cancelada": "cancelada",
                    "cancelado": "cancelada",
                    "no_encontrada": "no encontrada",
                    "no_encontrado": "no encontrada",
                }.get(local_raw, "no vigente")
                if sat_consultado_en:
                    items.append({
                        "tipo": "sat_sin_consultar",
                        "titulo": "Falta confirmar el estatus en el SAT",
                        "texto": (
                            f"La factura está marcada como {local_txt} en la copia local; la última consulta "
                            "al SAT no permite confirmar el estatus. Falta revisar el estatus con el SAT; "
                            "mientras tanto su estado efectivo es Excepción."
                        ),
                        "estado_anterior": estado_anterior,
                    })
                else:
                    items.append({
                        "tipo": "sat_sin_consultar",
                        "titulo": f"La copia local la marca {local_txt}; falta consultar al SAT",
                        "texto": (
                            f"La copia local marca la factura como {local_txt}, pero no hay ninguna consulta "
                            "al SAT registrada. Falta consultar al SAT para confirmar el estatus; mientras "
                            "tanto su estado efectivo es Excepción."
                        ),
                        "estado_anterior": estado_anterior,
                    })
                sat_explicado = True

        otros_vigentes = [b for b in otros if _bloque_sigue_vigente(b, auditoria)]
        if otros_vigentes:
            detalle = [
                {
                    "gate": b.get("gate"),
                    "codigo": b.get("codigo"),
                    "mensaje": b.get("mensaje"),
                }
                for b in otros_vigentes
            ]
            lista = "; ".join(
                f"{b['gate'] or 'puerta'} · {b['codigo'] or 'bloqueo'}: "
                f"{str(b['mensaje'] or 'bloqueo abierto').strip().rstrip('.')}"
                for b in detalle
            )
            texto = (
                f"Regresó a revisión{cuando_texto(regreso.get('desde'))}: la factura había quedado {estado_anterior} "
                f"y ahora está en Excepción por {len(detalle)} bloqueo(s): {lista}. "
                "Un rol autorizado (administrador o fiscalista) puede volver a marcarla Listo con motivo."
            )
            items.append({
                "tipo": "regreso",
                "titulo": "Regresó a revisión",
                "texto": texto,
                "desde": regreso.get("desde"),
                "estado_anterior": estado_anterior,
                "bloqueos": detalle,
            })
        elif not bloques_sat:
            if factura.get("cambio_version_factura"):
                agregar_cambio_version(regreso.get("desde"))
            elif not sat_explicado:
                if otros:
                    detalle = [
                        {
                            "gate": b.get("gate"),
                            "codigo": b.get("codigo"),
                            "mensaje": b.get("mensaje"),
                        }
                        for b in otros
                    ]
                    lista = "; ".join(
                        f"{b['gate'] or 'puerta'} · {b['codigo'] or 'bloqueo'}: "
                        f"{str(b['mensaje'] or 'bloqueo').strip().rstrip('.')}"
                        for b in detalle
                    )
                    texto = (
                        f"Regresó a revisión{cuando_texto(regreso.get('desde'))} por "
                        f"{len(detalle)} bloqueo(s): {lista}. "
                        + (
                            "Ese bloqueo ya no está abierto; falta que un rol autorizado la revise "
                            "y la marque Lista."
                            if len(detalle) == 1
                            else "Esos bloqueos ya no están abiertos; falta que un rol autorizado la revise "
                            "y la marque Lista."
                        )
                    )
                    items.append({
                        "tipo": "regreso",
                        "titulo": "Regresó a revisión",
                        "texto": texto,
                        "desde": regreso.get("desde"),
                        "estado_anterior": estado_anterior,
                        "bloqueos": detalle,
                        "bloqueos_ya_no_abiertos": True,
                    })
                else:
                    items.append({
                        "tipo": "regreso",
                        "titulo": "Regresó a revisión",
                        "texto": (
                            f"Regresó a revisión{cuando_texto(regreso.get('desde'))}: la factura había quedado {estado_anterior} "
                            "y ahora está en Excepción. Falta el detalle de los cambios que lo motivaron; "
                            "no se inventa una causa. Un rol autorizado puede volver a marcarla Listo con motivo."
                        ),
                        "desde": regreso.get("desde"),
                        "estado_anterior": estado_anterior,
                        "bloqueos": [],
                    })

    if estado == ESTADO_EXCEPCION and not regreso and factura.get("cambio_version_factura") and ajuste:
        agregar_cambio_version(None)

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
                # La causa SAT ya se explicó; no se duplica como si fuera una
                # puerta distinta.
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
            gates = (auditoria or {}).get("gates") or []
            no_pasadas = _puertas_no_pasadas(auditoria)
            if not gates:
                texto_listo = (
                    "La factura quedó Lista sin ajuste manual, pero no hay detalle de las puertas "
                    "automáticas G1–G6; falta esa verificación y no se afirma que todas hayan pasado."
                )
            elif no_pasadas:
                texto_listo = (
                    "La factura quedó Lista sin ajuste manual. Falta verificar: "
                    f"{', '.join(no_pasadas)}. El resultado Listo no equivale a que todas las puertas "
                    "G1–G6 estén verificadas."
                )
            else:
                texto_listo = "Las puertas automáticas G1–G6 pasaron y la factura quedó Lista sin ajuste manual."
            items.append({
                "tipo": "listo_automatico",
                "titulo": "Listo automático",
                "texto": texto_listo,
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
