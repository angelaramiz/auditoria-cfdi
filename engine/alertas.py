"""Alertas fiscales de M8: señales para revisar, siempre con evidencia.

Cada alerta explica el hecho, el importe, la factura o cuenta que la origina y
una sugerencia. Las reglas son explícitas y configurables por empresa; nada se
marca como delito ni se inventan listas externas:

- **No deducible sin justificar**: renglón clasificado en una cuenta marcada
  ``deducible = false`` cuya clasificación manual no trae justificación escrita.
- **Combustible sin contexto**: hay gastos en cuentas con contexto ``vehiculo``
  y alguna factura no tiene contexto completo por factura (unidad, placas y
  uso). La pregunta mensual se conserva como resumen.
- **Posible duplicado**: dos o más facturas recibidas del mismo RFC, fecha,
  moneda, total e IVA con UUID distinto; es una alerta no bloqueante que se
  apaga cuando el fiscalista responde «es un gasto distinto» con motivo.
- **Presupuesto excedido**: el gasto neto del mes en una cuenta supera su
  ``presupuesto_mensual`` (solo cuentas con presupuesto mayor que cero).
- **Fuera de horario**: factura recibida (tipo I o E) cuya hora de emisión cae
  fuera de los días laborales o del rango de horas configurado. Si la factura
  no trae hora (registros anteriores a esta rebanada) no se alerta: se cuenta
  en ``facturas_sin_hora``.
- **Consumo atípico**: factura recibida de tipo I cuyo total supera el factor
  configurado por el promedio de las facturas previas del mismo proveedor y
  moneda en los últimos meses de historial, siempre que haya al menos el mínimo
  de facturas históricas. La comparación es exacta, sin redondeos intermedios.
- **Proveedor en lista de vigilancia**: factura recibida de un RFC que la
  empresa agregó a su lista interna, con el motivo y la fuente.
- **Proveedor con RFC genérico**: factura recibida cuyo emisor es
  ``XAXX010101000`` o ``XEXX010101000``.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

import cola_contable
import contabilidad
import contexto_gastos
from resultados import a_centavos, fmt_centavos

RFC_GENERICOS = {
    "XAXX010101000": "público en general",
    "XEXX010101000": "extranjero",
}
DIAS_SEMANA = {1: "lunes", 2: "martes", 3: "miércoles", 4: "jueves", 5: "viernes", 6: "sábado", 7: "domingo"}
GRAVEDAD_ORDEN = {"ALERTA": 0, "REVISAR": 1}


# ---------------------------------------------------------------------------
# Alertas sobre el estado de resultados clasificado
# ---------------------------------------------------------------------------

def alertas_no_deducible(estado: dict) -> list[dict]:
    alertas: list[dict] = []
    for seccion in ("costos", "gastos"):
        for cuenta in estado[seccion]["cuentas"]:
            if cuenta.get("deducible", True):
                continue
            for fila in cuenta["filas"]:
                if (fila.get("justificacion") or "").strip():
                    continue
                contraparte = fila.get("nombre_contraparte") or fila.get("rfc_contraparte") or "la contraparte"
                alertas.append({
                    "id": f"no_deducible_sin_justificar:{fila['factura_uuid']}:{fila['item_clave']}",
                    "tipo": "no_deducible_sin_justificar",
                    "gravedad": "ALERTA",
                    "titulo": "Gasto no deducible sin justificar",
                    "mensaje": (
                        f"«{fila.get('descripcion') or 'Sin descripción'}» de {contraparte} por ${fila['importe']} "
                        f"está en la cuenta no deducible {cuenta['codigo']} {cuenta['nombre']} y no tiene justificación escrita."
                    ),
                    "importe": fila["importe"],
                    "factura_uuid": fila["factura_uuid"],
                    "concepto_id": fila.get("concepto_id"),
                    "item_clave": fila["item_clave"],
                    "evidencia": {
                        "cuenta_codigo": cuenta["codigo"],
                        "cuenta_nombre": cuenta["nombre"],
                        "descripcion": fila.get("descripcion"),
                        "contraparte_rfc": fila.get("rfc_contraparte"),
                        "fecha": fila.get("fecha"),
                        "origen_clasificacion": fila.get("origen_clasificacion"),
                    },
                    "sugerencia": "Escribe la justificación de la clasificación o mueve el gasto a su cuenta correcta.",
                })
    return alertas


def alertas_combustible_sin_contexto(
    estado: dict, contexto_vehiculo: dict | None, contextos_por_factura: dict | None = None,
) -> list[dict]:
    """Combustible sin contexto: exige unidad, placas y uso por factura.

    Si ``contextos_por_factura`` es None se conserva la regla anterior basada
    en la respuesta mensual para llamadas puras antiguas; las alertas reales
    pasan siempre el mapa por factura.
    """
    return contexto_gastos.alerta_combustible_sin_contexto(
        estado, contexto_vehiculo, contextos_por_factura,
    )


def grupos_duplicados(facturas: list[dict]) -> list[dict]:
    return contexto_gastos.grupos_duplicados(facturas)


def alertas_posible_duplicado(facturas: list[dict], respuestas=None) -> list[dict]:
    return contexto_gastos.alertas_posible_duplicado(facturas, respuestas)


def alertas_presupuesto(estado: dict) -> list[dict]:
    alertas: list[dict] = []
    for seccion in ("costos", "gastos"):
        for cuenta in estado[seccion]["cuentas"]:
            presupuesto = cuenta.get("presupuesto_mensual")
            if presupuesto is None:
                continue
            presupuesto_c = a_centavos(presupuesto)
            if presupuesto_c <= 0:
                continue
            real_c = a_centavos(cuenta["importe"])
            if real_c <= presupuesto_c:
                continue
            exceso_c = real_c - presupuesto_c
            alertas.append({
                "id": f"presupuesto_excedido:{cuenta['codigo']}",
                "tipo": "presupuesto_excedido",
                "gravedad": "ALERTA",
                "titulo": "Presupuesto mensual excedido",
                "mensaje": (
                    f"La cuenta {cuenta['codigo']} {cuenta['nombre']} tiene ${fmt_centavos(real_c)} contra un "
                    f"presupuesto de ${fmt_centavos(presupuesto_c)}; exceso de ${fmt_centavos(exceso_c)}."
                ),
                "importe": fmt_centavos(exceso_c),
                "factura_uuid": None,
                "concepto_id": None,
                "item_clave": None,
                "evidencia": {
                    "cuenta_codigo": cuenta["codigo"],
                    "cuenta_nombre": cuenta["nombre"],
                    "importe_real": fmt_centavos(real_c),
                    "presupuesto_mensual": fmt_centavos(presupuesto_c),
                    "exceso": fmt_centavos(exceso_c),
                    "conceptos": cuenta["conceptos"],
                },
                "sugerencia": "Revisar los gastos de la cuenta o actualizar el presupuesto si el incremento está autorizado.",
            })
    return alertas


# ---------------------------------------------------------------------------
# Alertas sobre las facturas recibidas del mes
# ---------------------------------------------------------------------------

def _total_texto(factura: dict) -> str:
    return fmt_centavos(a_centavos(factura["total"]))


def _fecha_texto(valor) -> str:
    return valor.isoformat() if hasattr(valor, "isoformat") else str(valor or "")


def alertas_fuera_de_horario(facturas: list[dict], parametros: dict) -> tuple[list[dict], int]:
    inicio = time.fromisoformat(parametros["hora_inicio"])
    fin = time.fromisoformat(parametros["hora_fin"])
    dias = {int(dia) for dia in parametros["dias_laborales"]}
    alertas: list[dict] = []
    sin_hora = 0
    for factura in facturas:
        momento = factura.get("fecha_hora")
        if momento is None:
            sin_hora += 1
            continue
        dia = momento.isoweekday()
        hora = momento.time()
        if dia in dias and inicio <= hora <= fin:
            continue
        dia_nombre = DIAS_SEMANA[dia]
        if dia not in dias:
            motivo = f"el {dia_nombre} no es día laboral"
        elif hora < inicio:
            motivo = f"la hora {hora.strftime('%H:%M')} es anterior a las {inicio.strftime('%H:%M')}"
        else:
            motivo = f"la hora {hora.strftime('%H:%M')} es posterior a las {fin.strftime('%H:%M')}"
        total_txt = _total_texto(factura)
        alertas.append({
            "id": f"fuera_de_horario:{factura['uuid_cfdi']}",
            "tipo": "fuera_de_horario",
            "gravedad": "REVISAR",
            "titulo": "Factura recibida fuera de horario",
            "mensaje": (
                f"La factura de {factura.get('nombre_emisor') or factura.get('rfc_emisor')} por ${total_txt} "
                f"se emitió el {momento.strftime('%Y-%m-%d %H:%M')} ({dia_nombre}); {motivo}."
            ),
            "importe": total_txt,
            "factura_uuid": factura["uuid_cfdi"],
            "concepto_id": None,
            "item_clave": None,
            "evidencia": {
                "fecha_hora": momento.strftime("%Y-%m-%dT%H:%M:%S"),
                "dia_semana": dia,
                "dia_nombre": dia_nombre,
                "hora": hora.strftime("%H:%M"),
                "hora_inicio": parametros["hora_inicio"],
                "hora_fin": parametros["hora_fin"],
                "dias_laborales": sorted(dias),
                "zona_horaria": "fecha_hora local del CFDI (atributo Fecha), sin conversión de zona",
                "rfc_emisor": factura.get("rfc_emisor"),
                "nombre_emisor": factura.get("nombre_emisor"),
                "tipo_cfdi": factura.get("tipo"),
            },
            "sugerencia": "Confirmar que la operación corresponde al horario del negocio.",
        })
    return alertas, sin_hora


def alertas_consumo_atipico(facturas_mes: list[dict], historial: dict, parametros: dict) -> list[dict]:
    factor = Decimal(str(parametros["factor_atipico"]))
    minimo = int(parametros["minimo_facturas_historial"])
    meses = int(parametros["meses_historial"])
    alertas: list[dict] = []
    for factura in facturas_mes:
        if factura.get("tipo") != "I":
            continue
        clave = (factura["rfc_emisor"], (factura.get("moneda") or "MXN").strip())
        datos = historial.get(clave)
        if not datos:
            continue
        n, suma_c = datos
        if n < minimo or suma_c <= 0:
            continue
        total_c = a_centavos(factura["total"])
        if Decimal(total_c) * n <= factor * Decimal(suma_c):
            continue
        promedio_c = int((Decimal(suma_c) / Decimal(n)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        total_txt = fmt_centavos(total_c)
        alertas.append({
            "id": f"consumo_atipico:{factura['uuid_cfdi']}",
            "tipo": "consumo_atipico",
            "gravedad": "REVISAR",
            "titulo": "Consumo atípico en un proveedor",
            "mensaje": (
                f"La factura de {factura.get('nombre_emisor') or factura['rfc_emisor']} por ${total_txt} "
                f"supera {format(factor, 'f')} veces el promedio de sus últimas {n} facturas "
                f"(${fmt_centavos(promedio_c)})."
            ),
            "importe": total_txt,
            "factura_uuid": factura["uuid_cfdi"],
            "concepto_id": None,
            "item_clave": None,
            "evidencia": {
                "rfc_emisor": factura["rfc_emisor"],
                "nombre_emisor": factura.get("nombre_emisor"),
                "moneda": factura.get("moneda"),
                "fecha": _fecha_texto(factura.get("fecha")),
                "total": total_txt,
                "promedio_historico": fmt_centavos(promedio_c),
                "facturas_historial": n,
                "suma_historica": fmt_centavos(suma_c),
                "factor_atipico": format(factor, "f"),
                "meses_historial": meses,
            },
            "sugerencia": "Confirmar con el área solicitante; si es un consumo recurrente, revisar el presupuesto o al proveedor.",
        })
    return alertas


def alertas_vigilancia(facturas: list[dict], vigilancia: dict) -> list[dict]:
    alertas: list[dict] = []
    for factura in facturas:
        rfc = (factura.get("rfc_emisor") or "").upper()
        datos = vigilancia.get(rfc)
        if not datos:
            continue
        total_txt = _total_texto(factura)
        nombre = factura.get("nombre_emisor") or rfc
        alertas.append({
            "id": f"proveedor_en_vigilancia:{factura['uuid_cfdi']}",
            "tipo": "proveedor_en_vigilancia",
            "gravedad": "ALERTA",
            "titulo": "Proveedor en lista de vigilancia",
            "mensaje": f"El proveedor {nombre} ({rfc}) está en la lista de vigilancia: {datos['motivo']}.",
            "importe": total_txt,
            "factura_uuid": factura["uuid_cfdi"],
            "concepto_id": None,
            "item_clave": None,
            "evidencia": {
                "rfc_emisor": rfc,
                "nombre_emisor": factura.get("nombre_emisor"),
                "motivo": datos["motivo"],
                "fuente": datos.get("fuente") or "",
                "fecha": _fecha_texto(factura.get("fecha")),
                "tipo_cfdi": factura.get("tipo"),
                "total": total_txt,
            },
            "sugerencia": "Revisar la operación y su documentación de soporte antes de pagar o acreditar.",
        })
    return alertas


def alertas_rfc_generico(facturas: list[dict]) -> list[dict]:
    alertas: list[dict] = []
    for factura in facturas:
        rfc = (factura.get("rfc_emisor") or "").upper()
        if rfc not in RFC_GENERICOS:
            continue
        total_txt = _total_texto(factura)
        nombre = factura.get("nombre_emisor") or rfc
        alertas.append({
            "id": f"proveedor_rfc_generico:{factura['uuid_cfdi']}",
            "tipo": "proveedor_rfc_generico",
            "gravedad": "ALERTA",
            "titulo": "Proveedor con RFC genérico",
            "mensaje": (
                f"La factura de {nombre} por ${total_txt} tiene como emisor el RFC genérico {rfc} "
                f"({RFC_GENERICOS[rfc]}); no identifica a un proveedor real."
            ),
            "importe": total_txt,
            "factura_uuid": factura["uuid_cfdi"],
            "concepto_id": None,
            "item_clave": None,
            "evidencia": {
                "rfc_emisor": rfc,
                "nombre_emisor": factura.get("nombre_emisor"),
                "fecha": _fecha_texto(factura.get("fecha")),
                "total": total_txt,
                "tipo_cfdi": factura.get("tipo"),
            },
            "sugerencia": "Solicitar la factura con el RFC correcto del proveedor.",
        })
    return alertas


# ---------------------------------------------------------------------------
# Orquestador: lee la empresa, calcula el estado y compone las alertas
# ---------------------------------------------------------------------------

def _restar_meses(fecha: date, meses: int) -> date:
    total = fecha.year * 12 + (fecha.month - 1) - meses
    return date(total // 12, total % 12 + 1, 1)


def generar_alertas(con, tenant_id, anio: int, mes: int) -> dict:
    estado = cola_contable.estado_resultados(con, tenant_id, anio, mes)
    parametros = contabilidad.obtener_parametros(con, tenant_id)
    inicio = date.fromisoformat(estado["periodo"]["desde"])
    fin = date.fromisoformat(estado["periodo"]["hasta"])
    rfc_empresa = estado["periodo"]["empresa_rfc"]

    facturas = con.execute(
        """
        SELECT id, uuid_cfdi, tipo, fecha, fecha_hora, rfc_emisor, nombre_emisor, moneda, total, iva_trasladado
          FROM facturas
         WHERE rfc_receptor = %s AND tipo IN ('I', 'E') AND estatus_sat <> 'cancelada'
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, fecha_hora NULLS LAST, uuid_cfdi
        """,
        (rfc_empresa, inicio, fin),
    ).fetchall()
    factura_uuids = [str(fila["uuid_cfdi"]) for fila in facturas]
    contextos_por_factura: dict[str, dict] = {}
    respuestas_duplicado: dict[str, dict] = {}
    if factura_uuids:
        for fila_ctx in con.execute(
            """
            SELECT factura_uuid, unidad, placas, uso
              FROM contextos_gastos
             WHERE factura_uuid = ANY(%s)
             ORDER BY (item_clave = '') DESC, actualizado_en DESC, id
            """,
            (factura_uuids,),
        ).fetchall():
            clave_factura = str(fila_ctx["factura_uuid"])
            contextos_por_factura.setdefault(clave_factura, {
                "unidad": fila_ctx.get("unidad") or "",
                "placas": fila_ctx.get("placas") or "",
                "uso": fila_ctx.get("uso") or "",
            })
    for fila_dup in con.execute(
        """
        SELECT id, clave, estado, respuesta
          FROM preguntas_contables
         WHERE tipo = 'duplicado' AND periodo_anio = %s AND periodo_mes = %s
        """,
        (anio, mes),
    ).fetchall():
        respuestas_duplicado[str(fila_dup["clave"])] = {
            "id": str(fila_dup["id"]),
            "clave": fila_dup["clave"],
            "estado": fila_dup["estado"],
            "respuesta": fila_dup.get("respuesta"),
        }

    meses = int(parametros["meses_historial"])
    inicio_historial = _restar_meses(inicio, meses)
    hasta_historial = inicio - timedelta(days=1)
    historial: dict[tuple[str, str], tuple[int, int]] = {}
    proveedores = sorted({fila["rfc_emisor"] for fila in facturas if fila["tipo"] == "I"})
    if proveedores:
        for fila in con.execute(
            """
            SELECT rfc_emisor, moneda, count(*) AS n, COALESCE(SUM(total), 0) AS suma
              FROM facturas
             WHERE rfc_receptor = %s AND rfc_emisor = ANY(%s) AND tipo = 'I' AND estatus_sat <> 'cancelada'
               AND fecha BETWEEN %s AND %s
             GROUP BY rfc_emisor, moneda
            """,
            (rfc_empresa, proveedores, inicio_historial, hasta_historial),
        ).fetchall():
            historial[(fila["rfc_emisor"], (fila["moneda"] or "MXN").strip())] = (int(fila["n"]), a_centavos(fila["suma"]))

    vigilancia = {fila["rfc"].upper(): fila for fila in contabilidad.listar_vigilancia(con)}

    alertas: list[dict] = []
    alertas.extend(alertas_no_deducible(estado))
    alertas.extend(alertas_combustible_sin_contexto(
        estado, estado.get("contexto_vehiculo"), contextos_por_factura,
    ))
    alertas.extend(alertas_presupuesto(estado))
    alertas_horario, sin_hora = alertas_fuera_de_horario(facturas, parametros)
    alertas.extend(alertas_horario)
    alertas.extend(alertas_consumo_atipico(facturas, historial, parametros))
    alertas.extend(alertas_vigilancia(facturas, vigilancia))
    alertas.extend(alertas_rfc_generico(facturas))
    alertas.extend(contexto_gastos.alertas_posible_duplicado(facturas, respuestas_duplicado))
    alertas.sort(key=lambda alerta: (GRAVEDAD_ORDEN.get(alerta["gravedad"], 9), alerta["tipo"], alerta.get("factura_uuid") or "", alerta["id"]))

    por_tipo: dict[str, int] = {}
    por_gravedad = {"ALERTA": 0, "REVISAR": 0}
    for alerta in alertas:
        por_tipo[alerta["tipo"]] = por_tipo.get(alerta["tipo"], 0) + 1
        por_gravedad[alerta["gravedad"]] = por_gravedad.get(alerta["gravedad"], 0) + 1

    return {
        "periodo": estado["periodo"],
        "parametros": parametros,
        "resumen": {"total": len(alertas), "por_tipo": por_tipo, "por_gravedad": por_gravedad},
        "alertas": alertas,
        "contexto_vehiculo": estado.get("contexto_vehiculo"),
        "facturas_sin_hora": sin_hora,
        "estado_clasificacion": estado["estado_clasificacion"],
        "nota": "Las alertas son señales para revisar con evidencia; no sustituyen el juicio del fiscalista.",
    }
