"""Monitoreo por etapa y recorrido completo de cada CFDI."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from paneles import (
    ETAPAS,
    NOMBRES_ETAPA,
    ErrorPanel,
    ahora as _ahora,
    auditoria_automatica,
    ajustes_vigentes,
    iso,
    latido_worker,
    parametros_panel,
    regreso_vigente,
    resultado_efectivo,
    texto,
    validar_uuid,
)


ESTADOS_ALERTA = ("alerta", "bloqueo", "excepcion")


def _normalizar(valor: Any) -> datetime | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)
    try:
        fecha = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    return fecha if fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)


def _segundos(desde: datetime | None, hasta: datetime | None) -> float | None:
    if not desde or not hasta:
        return None
    return round((hasta - desde).total_seconds(), 2)


def _fila_publica(fila: dict) -> dict:
    return {
        "id": fila["id"],
        "uuid_cfdi": fila["uuid_cfdi"],
        "etapa": fila["etapa"],
        "estado": fila["estado"],
        "etiqueta": fila["etiqueta"],
        "detalle": fila["detalle"],
        "datos": fila.get("datos") or {},
        "trabajo_id": str(fila["trabajo_id"]) if fila.get("trabajo_id") else None,
        "creado_en": iso(fila["creado_en"]),
    }


def _eventos_por_factura(con, tenant_id: str) -> tuple[list[dict], dict[tuple[str, str], dict]]:
    """Último evento por CFDI para saber dónde está y último por etapa para métricas."""
    ultimos = con.execute(
        """
        SELECT DISTINCT ON (e.uuid_cfdi)
               e.uuid_cfdi, e.etapa, e.estado, e.etiqueta, e.detalle, e.creado_en,
               f.nombre_emisor, f.rfc_emisor, f.total, f.moneda, f.fecha
          FROM flujo_eventos e
          LEFT JOIN facturas f ON f.uuid_cfdi = e.uuid_cfdi AND f.tenant_id = e.tenant_id
         WHERE e.tenant_id = %s AND e.uuid_cfdi IS NOT NULL
         ORDER BY e.uuid_cfdi, e.id DESC
        """,
        (str(tenant_id),),
    ).fetchall()
    eventos = con.execute(
        """
        SELECT DISTINCT ON (uuid_cfdi, etapa)
               uuid_cfdi, etapa, estado, etiqueta, detalle, creado_en
          FROM flujo_eventos
         WHERE tenant_id = %s AND uuid_cfdi IS NOT NULL
         ORDER BY uuid_cfdi, etapa, id DESC
        """,
        (str(tenant_id),),
    ).fetchall()
    por_etapa = {
        (fila["uuid_cfdi"], fila["etapa"]): {
            "estado": fila["estado"],
            "etiqueta": fila["etiqueta"],
            "detalle": fila["detalle"],
            "creado_en": _normalizar(fila["creado_en"]),
        }
        for fila in eventos
    }
    return [dict(f) for f in ultimos], por_etapa


def monitoreo(con, tenant_id: str, servicio: str = "auditoria", momento: datetime | None = None) -> dict:
    """Devuelve el estado por etapa, alertas de atraso y salud del worker."""
    referencia = _normalizar(momento) or _ahora()
    params = parametros_panel(con, tenant_id)
    umbral_etapa = int(params["umbral_etapa_minutos"])
    umbral_worker = int(params["umbral_worker_segundos"])

    ultimos, eventos_etapa = _eventos_por_factura(con, tenant_id)
    # Duraciones solo entre etapas consecutivas del mismo trabajo: un reproceso
    # parcial desde g3 no debe mezclar su g3 con el g2 antiguo de otro trabajo.
    filas_duracion = con.execute(
        "SELECT uuid_cfdi, etapa, trabajo_id, creado_en FROM flujo_eventos "
        "WHERE tenant_id = %s AND uuid_cfdi IS NOT NULL ORDER BY uuid_cfdi, id",
        (str(tenant_id),),
    ).fetchall()
    max_etapa = len(ETAPAS) - 1
    contadores = {
        etapa: {
            "etapa": etapa,
            "nombre": NOMBRES_ETAPA[etapa],
            "en_espera": 0,
            "en_proceso": 0,
            "terminadas": 0,
            "con_alerta": 0,
            "con_error": 0,
            "tiempo_promedio_seg": None,
            "mas_atrasada": None,
        }
        for etapa in ETAPAS
    }
    duraciones: dict[str, list[float]] = {etapa: [] for etapa in ETAPAS}
    previa = None
    for fila in filas_duracion:
        actual = dict(fila)
        if (
            previa
            and previa["uuid_cfdi"] == actual["uuid_cfdi"]
            and previa.get("trabajo_id") == actual.get("trabajo_id")
            and previa["etapa"] in ETAPAS
            and actual["etapa"] in ETAPAS
            and ETAPAS.index(actual["etapa"]) == ETAPAS.index(previa["etapa"]) + 1
        ):
            delta = _segundos(_normalizar(previa["creado_en"]), _normalizar(actual["creado_en"]))
            if delta is not None and delta >= 0:
                duraciones[previa["etapa"]].append(delta)
        previa = actual
    atrasadas_por_etapa: dict[str, list[dict]] = {etapa: [] for etapa in ETAPAS}
    atoradas: dict[str, dict] = {}

    for factura in ultimos:
        uuid = factura["uuid_cfdi"]
        try:
            indice = ETAPAS.index(factura["etapa"])
        except ValueError:
            indice = -1
        ultimo_evento = _normalizar(factura["creado_en"])
        for i, etapa in enumerate(ETAPAS):
            contador = contadores[etapa]
            if indice < i:
                contador["en_espera"] += 1
            elif indice == i and i < max_etapa:
                contador["en_proceso"] += 1
            else:
                contador["terminadas"] += 1

            evento = eventos_etapa.get((uuid, etapa))
            if evento:
                if evento["estado"] in ESTADOS_ALERTA:
                    contador["con_alerta"] += 1
                if evento["estado"] == "error":
                    contador["con_error"] += 1

            # La más atrasada de la etapa: la factura sin dictamen que lleva más
            # tiempo esperando en esta etapa o en una anterior.
            if indice != max_etapa and indice <= i and ultimo_evento is not None:
                horas = round(max(0.0, (referencia - ultimo_evento).total_seconds() / 3600), 2)
                candidata = {
                    "uuid_cfdi": uuid,
                    "etapa_actual": factura["etapa"],
                    "estado_actual": factura["estado"],
                    "desde": iso(ultimo_evento),
                    "horas": horas,
                    "nombre_emisor": factura.get("nombre_emisor") or "",
                    "rfc_emisor": factura.get("rfc_emisor") or "",
                    "total": texto(factura.get("total")) or "",
                    "moneda": factura.get("moneda") or "MXN",
                }
                atrasadas_por_etapa[etapa].append(candidata)
                if indice == i and i < max_etapa and horas * 60 > umbral_etapa:
                    actual = atoradas.get(etapa)
                    if actual is None or candidata["horas"] > actual["horas"]:
                        atoradas[etapa] = candidata

    for etapa in ETAPAS:
        contador = contadores[etapa]
        lista = duraciones[etapa]
        if lista:
            contador["tiempo_promedio_seg"] = round(sum(lista) / len(lista), 2)
        candidatas = atrasadas_por_etapa[etapa]
        if candidatas:
            contador["mas_atrasada"] = max(candidatas, key=lambda item: item["horas"])

    trabajos = {
        fila["estado"]: int(fila["n"])
        for fila in con.execute(
            "SELECT estado, count(*) AS n FROM trabajos "
            "WHERE tenant_id = %s AND estado IN ('pendiente', 'procesando') GROUP BY estado",
            (str(tenant_id),),
        ).fetchall()
    }
    latido = latido_worker(con, servicio)
    latido_en = _normalizar(latido.get("latido"))
    edad_worker = _segundos(latido_en, referencia)
    reportando = edad_worker is not None and edad_worker <= umbral_worker
    ultimo_evento = max((_normalizar(f["creado_en"]) for f in ultimos), default=None)
    edad_evento = _segundos(ultimo_evento, referencia)
    hay_pendientes = any(f["etapa"] != "dictamen" for f in ultimos) or bool(
        trabajos.get("pendiente", 0) or trabajos.get("procesando", 0)
    )
    # Si no hay nada pendiente, el silencio es normal: basta el latido del worker.
    datos_recientes = bool(
        reportando
        and (
            not hay_pendientes
            or (edad_evento is not None and edad_evento <= umbral_etapa * 60)
        )
    )

    alertas: list[dict] = []
    if not reportando:
        if latido_en is None:
            mensaje = "El worker no ha reportado latido; no se puede confirmar que el proceso esté vivo."
        else:
            mensaje = (
                f"El worker dejó de reportar hace {int(edad_worker or 0)} s "
                f"(umbral {umbral_worker} s)."
            )
        alertas.append(
            {
                "codigo": "worker_sin_latido",
                "gravedad": "alta",
                "etapa": None,
                "mensaje": mensaje,
                "desde": iso(latido_en),
            }
        )
    if ultimo_evento is None:
        alertas.append(
            {
                "codigo": "sin_datos",
                "gravedad": "media",
                "etapa": None,
                "mensaje": "Todavía no hay eventos del flujo; el panel no muestra «todo bien» sin datos.",
                "desde": None,
            }
        )
    elif hay_pendientes and not datos_recientes:
        alertas.append(
            {
                "codigo": "sin_datos_recientes",
                "gravedad": "media",
                "etapa": None,
                "mensaje": (
                    f"El último evento del flujo tiene {int(edad_evento or 0)} s "
                    f"(umbral {umbral_etapa} min); no se puede afirmar que todo esté al día."
                ),
                "desde": iso(ultimo_evento),
            }
        )
    for etapa in ETAPAS:
        atorada = atoradas.get(etapa)
        if atorada:
            alertas.append(
                {
                    "codigo": "etapa_atorada",
                    "gravedad": "alta" if atorada["horas"] * 60 > umbral_etapa * 2 else "media",
                    "etapa": etapa,
                    "uuid_cfdi": atorada["uuid_cfdi"],
                    "mensaje": (
                        f"{NOMBRES_ETAPA[etapa]} tiene una factura detenida hace {atorada['horas']:.1f} h "
                        f"(umbral {umbral_etapa} min)."
                    ),
                    "desde": atorada["desde"],
                }
            )

    terminadas = sum(1 for f in ultimos if f["etapa"] == "dictamen")
    en_proceso = sum(1 for f in ultimos if f["etapa"] != "dictamen")
    con_alerta = sum(
        1 for f in ultimos
        if f["etapa"] == "dictamen" and f["estado"] in ESTADOS_ALERTA
    )
    con_error = sum(1 for f in ultimos if f["etapa"] == "dictamen" and f["estado"] == "error")

    return {
        "servidor_ahora": iso(referencia),
        "parametros": params,
        "worker": {
            "servicio": servicio,
            "latido_en": iso(latido_en),
            "edad_segundos": edad_worker,
            "reportando": reportando,
            "umbral_segundos": umbral_worker,
            "origen": latido.get("origen"),
        },
        "datos_recientes": datos_recientes,
        "ultimo_evento_en": iso(ultimo_evento),
        "estado_general": "alerta" if alertas else ("operando" if datos_recientes else "sin_datos"),
        "alertas": alertas,
        "etapas": [contadores[etapa] for etapa in ETAPAS],
        "resumen": {
            "total_facturas": len(ultimos),
            "en_proceso": en_proceso,
            "terminadas": terminadas,
            "con_alerta": con_alerta,
            "con_error": con_error,
            "trabajos_pendientes": trabajos.get("pendiente", 0),
            "trabajos_procesando": trabajos.get("procesando", 0),
        },
    }


def listar_facturas_etapa(con, tenant_id: str, etapa: str) -> dict:
    if etapa not in ETAPAS:
        raise ErrorPanel(f"Etapa desconocida: {etapa}.", 404, "etapa_desconocida")
    filas = con.execute(
        """
        WITH ultimos AS (
            SELECT DISTINCT ON (uuid_cfdi) uuid_cfdi, etapa, estado, creado_en
              FROM flujo_eventos
             WHERE tenant_id = %s AND uuid_cfdi IS NOT NULL
             ORDER BY uuid_cfdi, id DESC
        ),
        etapa_actual AS (
            SELECT DISTINCT ON (uuid_cfdi)
                   uuid_cfdi, estado, etiqueta, detalle, datos, trabajo_id, creado_en
              FROM flujo_eventos
             WHERE tenant_id = %s AND etapa = %s AND uuid_cfdi IS NOT NULL
             ORDER BY uuid_cfdi, id DESC
        )
        SELECT e.uuid_cfdi, e.estado, e.etiqueta, e.detalle, e.datos, e.trabajo_id, e.creado_en,
               u.etapa AS etapa_actual, u.estado AS estado_actual, u.creado_en AS ultimo_evento_en,
               f.nombre_emisor, f.rfc_emisor, f.total, f.moneda, f.fecha
          FROM etapa_actual e
          JOIN ultimos u ON u.uuid_cfdi = e.uuid_cfdi
          LEFT JOIN facturas f ON f.uuid_cfdi = e.uuid_cfdi AND f.tenant_id = %s
         ORDER BY e.creado_en DESC, e.uuid_cfdi
        """,
        (str(tenant_id), str(tenant_id), etapa, str(tenant_id)),
    ).fetchall()
    return {
        "etapa": etapa,
        "nombre": NOMBRES_ETAPA[etapa],
        "total": len(filas),
        "facturas": [
            {
                "uuid_cfdi": fila["uuid_cfdi"],
                "estado_etapa": fila["estado"],
                "etiqueta": fila["etiqueta"],
                "detalle": fila["detalle"],
                "datos": fila.get("datos") or {},
                "trabajo_id": str(fila["trabajo_id"]) if fila.get("trabajo_id") else None,
                "creado_en": iso(fila["creado_en"]),
                "etapa_actual": fila["etapa_actual"],
                "estado_actual": fila["estado_actual"],
                "ultimo_evento_en": iso(fila["ultimo_evento_en"]),
                "es_etapa_actual": fila["etapa_actual"] == etapa,
                "nombre_emisor": fila.get("nombre_emisor") or "",
                "rfc_emisor": fila.get("rfc_emisor") or "",
                "total_factura": texto(fila.get("total")) or "",
                "moneda": fila.get("moneda") or "MXN",
                "fecha": iso(fila.get("fecha")),
            }
            for fila in filas
        ],
    }


def recorrido_factura(con, tenant_id: str, uuid_cfdi: str, servicio: str = "auditoria") -> dict:
    uuid_cfdi = validar_uuid(uuid_cfdi, "la factura")
    factura = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
        (str(tenant_id), uuid_cfdi),
    ).fetchone()
    if not factura:
        raise ErrorPanel("Factura no encontrada en esta empresa.", 404, "factura_no_encontrada")
    uuid_guardado = factura["uuid_cfdi"]
    eventos = con.execute(
        """
        SELECT id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, trabajo_id, creado_en
          FROM flujo_eventos
         WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)
         ORDER BY id
        """,
        (str(tenant_id), uuid_guardado),
    ).fetchall()
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    ajustes = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY creado_en DESC",
        (str(tenant_id), factura["id"]),
    ).fetchall()
    regreso = regreso_vigente(con, tenant_id, factura["id"])
    sat = con.execute(
        "SELECT consultado_en FROM sat_estatus_cfdi "
        "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) AND consultado_en IS NOT NULL "
        "ORDER BY consultado_en DESC, id DESC LIMIT 1",
        (str(tenant_id), uuid_guardado),
    ).fetchone()
    efectivo = resultado_efectivo(
        automatico,
        [dict(a) for a in ajustes],
        estatus_sat=factura.get("estatus_sat"),
        regreso=regreso,
        sat_desde=sat["consultado_en"] if sat else None,
        version_factura=factura.get("xml_hash"),
    )
    return {
        "factura": {
            "id": str(factura["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "rfc_emisor": factura["rfc_emisor"],
            "nombre_emisor": factura["nombre_emisor"],
            "rfc_receptor": factura["rfc_receptor"],
            "fecha": iso(factura["fecha"]),
            "total": texto(factura["total"]),
            "moneda": factura["moneda"],
            "metodo_pago": factura["metodo_pago"],
            "estatus_sat": factura["estatus_sat"],
        },
        "recorrido": [
            {
                **_fila_publica(dict(e)),
                "hora": iso(e["creado_en"]),
                "resultado": e["estado"],
                "motivo": e["detalle"],
            }
            for e in eventos
        ],
        "resultado_automatico": automatico,
        "ajustes": [dict(a) for a in ajustes],
        "ajustes_vigentes": [dict(v) for v in vigentes],
        "resultado_efectivo": efectivo,
        "worker": {
            "servicio": servicio,
            **{
                k: (iso(v) if k == "latido" else v)
                for k, v in latido_worker(con, servicio).items()
            },
        },
    }
