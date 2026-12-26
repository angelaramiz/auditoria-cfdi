"""Monitoreo por etapa y recorrido completo de cada CFDI."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import cmp_to_key
from typing import Any
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import facturas_totales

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
    rechazar_nulo,
    regreso_vigente,
    resultado_efectivo,
    texto,
    validar_uuid,
)


ESTADOS_ALERTA = ("alerta", "bloqueo", "excepcion")
ETIQUETAS_ETAPA_ESTADO = {
    "ok": "Terminada",
    "alerta": "Con alerta",
    "bloqueo": "Con bloqueo",
    "excepcion": "Excepción",
    "omitido": "Omitida",
    "error": "Error",
    "pendiente": "Pendiente",
    "procesando": "En proceso",
    "en_proceso": "En proceso",
}
COLUMNAS_CFDI_MONITOREO = (
    "fecha",
    "emisor",
    "rfc_emisor",
    "lado",
    "uuid",
    "total",
    "moneda",
    "estatus_sat",
    "etapa",
    "estado",
    "ultimo_evento",
    "atraso",
    "detalle",
)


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
    # El pie de Monitoreo muestra el último estado de cada CFDI aunque no haya
    # llegado a Dictamen (p. ej. un error en G3); si se contara sólo Dictamen,
    # el total podría decir 0 con error teniendo una factura detenida en G3.
    con_alerta = sum(1 for f in ultimos if f["estado"] in ESTADOS_ALERTA)
    con_error = sum(1 for f in ultimos if f["estado"] == "error")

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


def listar_cfdi_monitoreo(
    con,
    tenant_id: str,
    *,
    empresa_rfc: str | None = None,
    etapa: str | None = None,
    etapa_paso: str | None = None,
    estado: str | None = None,
    texto: str | None = None,
    anio: int | None = None,
    mes: int | None = None,
    moneda: str | None = None,
    solo_atrasadas: bool = False,
    col_filtros: dict[str, str] | None = None,
    orden: str = "ultimo_evento",
    direccion: str = "desc",
    pagina: int = 1,
    limite: int = 100,
    huso: str | None = None,
    momento: datetime | None = None,
    sin_paginar: bool = False,
) -> dict:
    """Lista plana de CFDI monitoreados con filtros, orden y totales por grupo."""
    if pagina < 1:
        raise ErrorPanel("La página debe ser mayor o igual a 1.", 422, "pagina_invalida")
    if not sin_paginar:
        limite = max(1, min(int(limite), 500))
    alias_orden = {
        "etapa_actual": "etapa",
        "estado_etapa": "estado",
        "nombre_emisor": "emisor",
        "horas_atraso": "atraso",
    }
    orden = alias_orden.get((orden or "ultimo_evento").strip().lower(), (orden or "ultimo_evento").strip().lower())
    if orden not in COLUMNAS_CFDI_MONITOREO:
        raise ErrorPanel("La columna de orden no es válida.", 422, "orden_invalido")
    direccion = (direccion or "desc").strip().lower()
    if direccion not in ("asc", "desc"):
        raise ErrorPanel("La dirección debe ser asc o desc.", 422, "direccion_invalida")
    if etapa is not None:
        rechazar_nulo(etapa, "La etapa")
        etapa = etapa.strip().lower() or None
        if etapa and etapa not in ETAPAS:
            raise ErrorPanel(f"Etapa desconocida: {etapa}.", 422, "etapa_invalida")
    if etapa_paso is not None:
        rechazar_nulo(etapa_paso, "La etapa por la que pasó")
        etapa_paso = etapa_paso.strip().lower() or None
        if etapa_paso and etapa_paso not in ETAPAS:
            raise ErrorPanel(f"Etapa desconocida: {etapa_paso}.", 422, "etapa_invalida")
    if estado is not None:
        rechazar_nulo(estado, "El estado")
        estado = estado.strip().lower() or None
    if texto is not None:
        rechazar_nulo(texto, "El texto")
        texto = texto.strip() or None
    if anio is not None and not (2000 <= anio <= 2100):
        raise ErrorPanel("El año debe estar entre 2000 y 2100.", 422, "anio_invalido")
    if mes is not None and not (1 <= mes <= 12):
        raise ErrorPanel("El mes debe estar entre 1 y 12.", 422, "mes_invalido")
    if moneda is not None:
        rechazar_nulo(moneda, "La moneda")
        moneda = moneda.strip().upper() or None
        if moneda and (len(moneda) != 3 or not moneda.isalpha()):
            raise ErrorPanel("La moneda debe tener tres letras, por ejemplo MXN o USD.", 422, "moneda_invalida")
    if huso is not None:
        rechazar_nulo(huso, "El huso horario")
        huso = huso.strip() or None
    if huso is not None and len(huso) > 64:
        raise ErrorPanel("El huso horario es demasiado largo.", 422, "huso_invalido")
    nombre_huso = huso or "America/Mexico_City"
    try:
        zona = ZoneInfo(nombre_huso)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ErrorPanel(f"El huso horario no es válido: {nombre_huso}.", 422, "huso_invalido") from error

    filtros = {}
    for clave, valor in (col_filtros or {}).items():
        if valor is None:
            continue
        rechazar_nulo(valor, f"El filtro de la columna {clave}")
        limpio = valor.strip()
        if limpio:
            if clave not in COLUMNAS_CFDI_MONITOREO:
                raise ErrorPanel(f"Columna de filtro desconocida: {clave}.", 422, "columna_invalida")
            if len(limpio) > 200:
                raise ErrorPanel("El filtro es demasiado largo.", 422, "filtro_largo")
            filtros[clave] = limpio

    def norm(valor: Any) -> str:
        cadena = unicodedata.normalize("NFD", str(valor or ""))
        return "".join(c for c in cadena if not unicodedata.combining(c)).casefold().strip()

    def fecha_iso(valor: Any) -> str:
        if isinstance(valor, datetime):
            return valor.date().isoformat()
        if isinstance(valor, date):
            return valor.isoformat()
        return str(valor)[:10] if valor else ""

    def fecha_ddmmaaaa(valor: str) -> str:
        if not valor:
            return ""
        try:
            return date.fromisoformat(valor[:10]).strftime("%d/%m/%Y")
        except ValueError:
            return valor

    def fecha_hora_local(valor: Any) -> str:
        fecha_local = _normalizar(valor)
        if not fecha_local:
            return ""
        return fecha_local.astimezone(zona).strftime("%d/%m/%Y %H:%M")

    def importe(valor: Any) -> Decimal:
        try:
            return Decimal(str(valor))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")

    def horas_texto(horas: float | None) -> str:
        if horas is None:
            return "—"
        if horas < 1:
            return f"{round(horas * 60)} min"
        return f"{horas:.1f} h"

    def horas_filtro(horas: float | None) -> str:
        if horas is None:
            return "—"
        if horas < 1:
            return f"{round(horas * 60)} min"
        return f"{horas:.1f} h {format(horas, '.10g')} h"

    parametros = parametros_panel(con, tenant_id)
    umbral_minutos = int(parametros["umbral_etapa_minutos"])
    referencia = _normalizar(momento) or _ahora()
    filas_sql = con.execute(
        """
        WITH ultimos AS (
            SELECT DISTINCT ON (uuid_cfdi)
                   uuid_cfdi, etapa, estado, etiqueta, detalle, creado_en
              FROM flujo_eventos
             WHERE tenant_id = %s AND uuid_cfdi IS NOT NULL
             ORDER BY uuid_cfdi, id DESC
        )
        SELECT u.uuid_cfdi, u.etapa, u.estado, u.etiqueta, u.detalle,
               u.creado_en AS ultimo_evento_en,
               f.tipo, f.fecha, f.nombre_emisor, f.rfc_emisor, f.rfc_receptor,
               f.total, f.moneda, f.estatus_sat,
               sat.estado AS sat_estado, sat.consultado_en AS sat_consultado_en
          FROM ultimos u
          LEFT JOIN facturas f ON f.uuid_cfdi = u.uuid_cfdi AND f.tenant_id = %s
          LEFT JOIN LATERAL (
              SELECT sc.estado, sc.consultado_en
                FROM sat_estatus_cfdi sc
               WHERE sc.tenant_id = f.tenant_id AND sc.factura_id = f.id
                 AND sc.consultado_en IS NOT NULL
               ORDER BY sc.consultado_en DESC, sc.id DESC
               LIMIT 1
          ) sat ON TRUE
         ORDER BY u.creado_en DESC, u.uuid_cfdi
        """,
        (str(tenant_id), str(tenant_id)),
    ).fetchall()

    eventos_paso: dict[str, dict] = {}
    if etapa_paso:
        for evento in con.execute(
            """
            SELECT DISTINCT ON (uuid_cfdi)
                   uuid_cfdi, estado, etiqueta, detalle, creado_en
              FROM flujo_eventos
             WHERE tenant_id = %s AND etapa = %s AND uuid_cfdi IS NOT NULL
             ORDER BY uuid_cfdi, id DESC
            """,
            (str(tenant_id), etapa_paso),
        ).fetchall():
            eventos_paso[evento["uuid_cfdi"]] = dict(evento)

    filas: list[dict] = []
    presentaciones: list[dict[str, str]] = []
    for fila in filas_sql:
        creado = _normalizar(fila["ultimo_evento_en"])
        fecha_factura = fecha_iso(fila.get("fecha"))
        terminada = fila["etapa"] == ETAPAS[-1]
        segundos = (referencia - creado).total_seconds() if creado else None
        horas = round(max(0.0, segundos / 3600), 2) if segundos is not None else None
        atrasada = bool(not terminada and segundos is not None and segundos > umbral_minutos * 60)
        ultimo_iso = iso(creado) if creado else None
        estado_raw = str(fila["estado"] or "")
        estado_label = ETIQUETAS_ETAPA_ESTADO.get(estado_raw.lower(), estado_raw)
        etapa_raw = str(fila["etapa"] or "")
        etapa_nombre = NOMBRES_ETAPA.get(etapa_raw, etapa_raw)
        estatus_visible = facturas_totales.estatus_sat_visible(
            fila.get("sat_consultado_en"), fila.get("sat_estado")
        )
        estatus_label = facturas_totales.ETIQUETAS_ESTATUS_SAT.get(estatus_visible, estatus_visible)
        consulta_local = fecha_hora_local(fila.get("sat_consultado_en"))
        lado = facturas_totales.lado_factura(
            empresa_rfc, fila.get("rfc_emisor"), fila.get("rfc_receptor")
        )
        lado_etiqueta = facturas_totales.ETIQUETAS_LADO.get(lado, lado)

        evento_paso = eventos_paso.get(fila["uuid_cfdi"]) if etapa_paso else None
        paso_creado = _normalizar(evento_paso["creado_en"]) if evento_paso else None
        estado_paso_raw = str(evento_paso["estado"] or "") if evento_paso else ""
        estado_paso_label = (
            ETIQUETAS_ETAPA_ESTADO.get(estado_paso_raw.lower(), estado_paso_raw)
            if estado_paso_raw
            else "Sin registro en la etapa"
        )
        ultimo_paso_iso = iso(paso_creado) if paso_creado else None

        estado_mostrado_raw = estado_paso_raw if etapa_paso else estado_raw
        estado_mostrado_label = estado_paso_label if etapa_paso else estado_label
        detalle_mostrado = (
            str(evento_paso.get("detalle") or "") if evento_paso else ("" if etapa_paso else str(fila.get("detalle") or ""))
        )
        etiqueta_mostrada = (
            str(evento_paso.get("etiqueta") or "") if evento_paso else ("" if etapa_paso else str(fila.get("etiqueta") or ""))
        )
        ultimo_mostrado_iso = ultimo_paso_iso if etapa_paso else ultimo_iso
        ultimo_mostrado_local = (
            fecha_hora_local(paso_creado) if etapa_paso else fecha_hora_local(creado)
        )
        total_texto = "" if fila.get("total") is None else str(fila.get("total"))
        moneda_texto = (fila.get("moneda") or "MXN").upper()
        estado_atraso = "Atrasada" if atrasada else ("Terminada" if terminada else "Al día")

        datos = {
            "uuid_cfdi": fila["uuid_cfdi"],
            "tipo": str(fila.get("tipo") or "").strip().upper(),
            "fecha": fecha_factura,
            "nombre_emisor": fila.get("nombre_emisor") or "",
            "rfc_emisor": fila.get("rfc_emisor") or "",
            "rfc_receptor": fila.get("rfc_receptor") or "",
            "lado": lado,
            "lado_etiqueta": lado_etiqueta,
            "total": total_texto,
            "moneda": moneda_texto,
            "estatus_sat": fila.get("estatus_sat") or "sin_consultar",
            "sat_consultado_en": iso(_normalizar(fila.get("sat_consultado_en"))) if fila.get("sat_consultado_en") else None,
            "sat_estado": fila.get("sat_estado"),
            "estatus_sat_visible": estatus_visible,
            "etapa_actual": etapa_raw,
            "etapa_nombre": etapa_nombre,
            "estado_etapa": estado_raw,
            "estado_etiqueta": estado_label,
            "etiqueta": fila.get("etiqueta") or "",
            "detalle": fila.get("detalle") or "",
            "ultimo_evento_en": ultimo_iso,
            "horas_atraso": None if terminada else horas,
            "atrasada": atrasada,
            "terminada": terminada,
            "etapa_paso": etapa_paso,
            "estado_paso": estado_paso_raw,
            "estado_paso_etiqueta": estado_paso_label,
            "etiqueta_paso": str(evento_paso.get("etiqueta") or "") if evento_paso else "",
            "detalle_paso": str(evento_paso.get("detalle") or "") if evento_paso else "",
            "ultimo_evento_paso_en": ultimo_paso_iso,
            "estado_mostrado": estado_mostrado_label,
            "ultimo_evento_mostrado_en": ultimo_mostrado_iso,
        }
        pres = {
            "fecha": f"{fecha_ddmmaaaa(fecha_factura)} {fecha_factura}".strip(),
            "emisor": datos["nombre_emisor"],
            "rfc_emisor": datos["rfc_emisor"],
            "lado": lado_etiqueta,
            "uuid": datos["uuid_cfdi"],
            "total": total_texto or "0.00",
            "moneda": moneda_texto,
            "estatus_sat": f"{estatus_label} {consulta_local}".strip(),
            "etapa": etapa_nombre,
            "estado": estado_mostrado_label,
            "ultimo_evento": f"{ultimo_mostrado_local} {ultimo_mostrado_iso or ''}".strip(),
            "atraso": f"{estado_atraso} {horas_filtro(horas)}",
            "detalle": detalle_mostrado or etiqueta_mostrada,
        }

        if etapa and etapa_raw != etapa:
            continue
        if etapa_paso and ETAPAS.index(etapa_raw) < ETAPAS.index(etapa_paso):
            continue
        if estado and estado_mostrado_raw.lower() != estado:
            continue
        if texto:
            buscado = norm(texto)
            if (
                buscado not in norm(datos["uuid_cfdi"])
                and buscado not in norm(datos["nombre_emisor"])
                and buscado not in norm(datos["rfc_emisor"])
            ):
                continue
        if anio is not None and (len(fecha_factura) < 4 or fecha_factura[:4] != str(anio)):
            continue
        if mes is not None and (len(fecha_factura) < 7 or fecha_factura[5:7] != f"{mes:02d}"):
            continue
        if moneda and datos["moneda"] != moneda:
            continue
        if solo_atrasadas and not atrasada:
            continue
        coincide = True
        for clave, filtro in filtros.items():
            valor = pres.get(clave, "")
            if clave == "total":
                izquierda = norm(filtro).replace(",", "").replace("$", "").replace(" ", "")
                derecha = norm(valor).replace(",", "").replace(" ", "")
                coincide = izquierda in derecha
            else:
                coincide = norm(filtro) in norm(valor)
            if not coincide:
                break
        if not coincide:
            continue
        filas.append(datos)
        presentaciones.append(pres)

    def clave_orden(fila: dict, pres: dict[str, str]) -> Any:
        if orden == "fecha":
            return fila["fecha"] or None
        if orden == "emisor":
            return norm(pres["emisor"]) or None
        if orden == "rfc_emisor":
            return pres["rfc_emisor"].upper() or None
        if orden == "lado":
            return facturas_totales.GRUPOS.index(fila.get("lado")) if fila.get("lado") in facturas_totales.GRUPOS else None
        if orden == "uuid":
            return pres["uuid"].lower() or None
        if orden == "total":
            return importe(fila["total"]) if fila["total"] not in ("", None) else None
        if orden == "moneda":
            return pres["moneda"] or None
        if orden == "estatus_sat":
            return norm(pres["estatus_sat"]) or None
        if orden == "etapa":
            try:
                return ETAPAS.index(fila["etapa_actual"])
            except ValueError:
                return None
        if orden == "estado":
            return norm(pres["estado"]) or None
        if orden == "ultimo_evento":
            return fila["ultimo_evento_mostrado_en"] or fila["ultimo_evento_en"] or None
        if orden == "atraso":
            return fila["horas_atraso"]
        if orden == "detalle":
            return norm(pres["detalle"]) or None
        return None

    valores = [(clave_orden(f, p), f, p) for f, p in zip(filas, presentaciones)]

    def comparar(a: tuple, b: tuple) -> int:
        va, vb = a[0], b[0]
        vacio_a = va is None or va == ""
        vacio_b = vb is None or vb == ""
        if vacio_a or vacio_b:
            if vacio_a and vacio_b:
                return 0
            return 1 if vacio_a else -1
        try:
            resultado = (va > vb) - (va < vb)
        except TypeError:
            va_txt, vb_txt = str(va), str(vb)
            resultado = (va_txt > vb_txt) - (va_txt < vb_txt)
        return -resultado if direccion == "desc" else resultado

    ordenados = sorted(valores, key=cmp_to_key(comparar))
    filas = [item[1] for item in ordenados]
    presentaciones = [item[2] for item in ordenados]

    por_etapa: dict[str, int] = {}
    con_alerta = 0
    con_error = 0
    atrasadas = 0
    for fila in filas:
        etapa_actual = fila["etapa_actual"]
        por_etapa[etapa_actual] = por_etapa.get(etapa_actual, 0) + 1
        estado_ref = (fila["estado_paso"] if etapa_paso else fila["estado_etapa"]).lower()
        if estado_ref in ESTADOS_ALERTA:
            con_alerta += 1
        if estado_ref == "error":
            con_error += 1
        if fila["atrasada"]:
            atrasadas += 1

    total = len(filas)
    if sin_paginar:
        paginas = 1
        pagina_salida = 1
        limite_salida = total
        cfdi_salida = filas
    else:
        paginas = max(1, (total + limite - 1) // limite)
        inicio = (pagina - 1) * limite
        pagina_salida = pagina
        limite_salida = limite
        cfdi_salida = filas[inicio : inicio + limite]
    totales = facturas_totales.acumular_totales(filas, empresa_rfc)
    totales.update({
        "cfdi": total,
        "por_etapa": por_etapa,
        "con_alerta": con_alerta,
        "con_error": con_error,
        "atrasadas": atrasadas,
    })
    return {
        "servidor_ahora": iso(referencia),
        "cfdi": cfdi_salida,
        "total": total,
        "pagina": pagina_salida,
        "limite": limite_salida,
        "paginas": paginas,
        "orden": {"clave": orden, "direccion": direccion},
        "huso": nombre_huso,
        "totales": totales,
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
