"""Análisis por empresa y periodo; cada cifra se puede abrir a sus CFDI."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from paneles import (
    ErrorPanel,
    iso,
    limites_periodo,
    periodo_valido,
    resultado_efectivo,
    texto,
)

GRUPOS_CATEGORIA = ("volumen", "aprobados", "alertas", "bloqueos", "sin_auditoria")
GRUPOS_RESOLUCION = ("solo", "a_mano", "pendientes")


def _cargar(con, tenant_id: str, anio: int | None, mes: int | None) -> dict:
    filtro_fecha = ""
    valores_fecha: list[Any] = []
    periodo = periodo_valido(anio, mes)
    if periodo:
        inicio, fin = limites_periodo(*periodo)
        filtro_fecha = " AND f.fecha >= %s AND f.fecha < %s"
        valores_fecha = [inicio, fin]
    filas = con.execute(
        f"""
        WITH ultima AS (
            SELECT DISTINCT ON (a.factura_id)
                   a.id, a.factura_id, a.estado, a.cuenta, a.ejecutada_en
              FROM auditorias a
             WHERE a.tenant_id = %s
             ORDER BY a.factura_id, a.ejecutada_en DESC, a.id DESC
        ),
        conteos AS (
            SELECT h.auditoria_id,
                   count(*) FILTER (WHERE h.gravedad = 'BLOQUEO') AS bloqueos,
                   count(*) FILTER (WHERE h.gravedad = 'ALERTA') AS alertas,
                   count(*) AS total_hallazgos
              FROM hallazgos h
              JOIN ultima u ON u.id = h.auditoria_id
             WHERE h.tenant_id = %s
             GROUP BY h.auditoria_id
        )
        SELECT f.id, f.uuid_cfdi, f.rfc_emisor, f.nombre_emisor, f.fecha, f.total, f.moneda,
               f.tipo, f.estatus_sat,
               u.id AS auditoria_id, u.estado AS estado_auto, u.cuenta AS cuenta_auto,
               u.ejecutada_en, COALESCE(c.bloqueos, 0) AS bloqueos,
               COALESCE(c.alertas, 0) AS alertas,
               COALESCE(c.total_hallazgos, 0) AS total_hallazgos,
               sc.consultado_en AS sat_consultado_en
          FROM facturas f
          LEFT JOIN ultima u ON u.factura_id = f.id
          LEFT JOIN conteos c ON c.auditoria_id = u.id
          LEFT JOIN LATERAL (
              SELECT s.consultado_en
                FROM sat_estatus_cfdi s
               WHERE s.tenant_id = f.tenant_id AND s.factura_id = f.id
                 AND s.consultado_en IS NOT NULL
               ORDER BY s.consultado_en DESC, s.id DESC
               LIMIT 1
          ) sc ON TRUE
         WHERE f.tenant_id = %s{filtro_fecha}
         ORDER BY f.fecha DESC, f.uuid_cfdi
        """,
        (str(tenant_id), str(tenant_id), str(tenant_id), *valores_fecha),
    ).fetchall()
    facturas = [dict(f) for f in filas]
    ids = [f["auditoria_id"] for f in facturas if f.get("auditoria_id")]
    hallazgos_por_auditoria: dict[Any, list[dict]] = defaultdict(list)
    if ids:
        filas_h = con.execute(
            """
            SELECT auditoria_id, gate, codigo, gravedad, mensaje, esperado, encontrado
              FROM hallazgos
             WHERE tenant_id = %s AND auditoria_id = ANY(%s)
             ORDER BY id
            """,
            (str(tenant_id), ids),
        ).fetchall()
        for h in filas_h:
            hallazgos_por_auditoria[h["auditoria_id"]].append(dict(h))
    ajustes_filas = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE tenant_id = %s AND estado = 'vigente'",
        (str(tenant_id),),
    ).fetchall()
    ajustes_por_factura: dict[Any, dict[str, dict]] = defaultdict(dict)
    for a in ajustes_filas:
        ajustes_por_factura[a["factura_id"]][a["tipo"]] = dict(a)
    regresos_filas = con.execute(
        "SELECT * FROM flujo_regresos_revision WHERE tenant_id = %s AND estado = 'vigente'",
        (str(tenant_id),),
    ).fetchall()
    regreso_por_factura = {r["factura_id"]: dict(r) for r in regresos_filas}

    for factura in facturas:
        acc = ajustes_por_factura.get(factura["id"], {})
        automatico = None
        if factura.get("auditoria_id"):
            automatico = {
                "auditoria_id": str(factura["auditoria_id"]),
                "estado": factura.get("estado_auto"),
                "cuenta": factura.get("cuenta_auto"),
                "ejecutada_en": factura.get("ejecutada_en"),
                "hallazgos": hallazgos_por_auditoria.get(factura["auditoria_id"], []),
            }
        efectivo = resultado_efectivo(
            automatico,
            list(acc.values()),
            estatus_sat=factura.get("estatus_sat"),
            regreso=regreso_por_factura.get(factura["id"]),
            sat_desde=factura.get("sat_consultado_en"),
            version_factura=factura.get("xml_hash"),
        )
        estado = efectivo["estado"]
        if not factura.get("auditoria_id") and not acc.get("resultado"):
            categoria = "sin_auditoria"
        elif acc.get("resultado"):
            categoria = "bloqueos" if estado == "EXCEPCION" else "aprobados"
        elif estado == "EXCEPCION" or int(factura.get("bloqueos") or 0) > 0:
            categoria = "bloqueos"
        elif int(factura.get("alertas") or 0) > 0:
            categoria = "alertas"
        elif estado == "LISTO":
            categoria = "aprobados"
        else:
            categoria = "sin_auditoria"
        tiene_ajuste = bool(acc)
        if (acc.get("resultado") and estado == "LISTO") or (acc.get("clasificacion") and categoria == "aprobados"):
            resolucion = "a_mano"
        elif categoria == "aprobados":
            resolucion = "solo"
        else:
            resolucion = "pendientes"
        factura["categoria"] = categoria
        factura["resolucion"] = resolucion
        factura["tiene_ajuste"] = tiene_ajuste
        factura["estado_efectivo"] = estado
        factura["cuenta_efectiva"] = efectivo["cuenta"]
        factura["fuente_estado"] = efectivo["fuente_estado"]
        factura["fuente_cuenta"] = efectivo["fuente_cuenta"]
        factura["regreso_revision"] = efectivo.get("regreso_revision")
        factura["hallazgos"] = hallazgos_por_auditoria.get(factura.get("auditoria_id"), [])
        factura["ajustes"] = {
            tipo: {
                "id": str(a["id"]),
                "valor_nuevo": a["valor_nuevo"],
                "motivo": a["motivo"],
            }
            for tipo, a in acc.items()
        }
    return {"periodo": periodo, "facturas": facturas}


def _publica(factura: dict) -> dict:
    return {
        "id": str(factura["id"]),
        "uuid_cfdi": factura["uuid_cfdi"],
        "rfc_emisor": factura["rfc_emisor"],
        "nombre_emisor": factura["nombre_emisor"],
        "fecha": iso(factura["fecha"]),
        "total": texto(factura.get("total")),
        "moneda": factura.get("moneda") or "MXN",
        "categoria": factura["categoria"],
        "resolucion": factura["resolucion"],
        "tiene_ajuste": factura["tiene_ajuste"],
        "estado_automatico": factura.get("estado_auto"),
        "cuenta_automatica": factura.get("cuenta_auto"),
        "bloqueos": int(factura.get("bloqueos") or 0),
        "alertas": int(factura.get("alertas") or 0),
        "estado_efectivo": factura["estado_efectivo"],
        "cuenta_efectiva": factura["cuenta_efectiva"],
        "fuente_estado": factura["fuente_estado"],
        "fuente_cuenta": factura["fuente_cuenta"],
        "ajustes": factura["ajustes"],
    }


def analisis(con, tenant_id: str, empresa: dict, anio: Any = None, mes: Any = None) -> dict:
    datos = _cargar(con, tenant_id, anio, mes)
    facturas = datos["facturas"]
    categoria = {clave: 0 for clave in GRUPOS_CATEGORIA}
    resolucion = {clave: 0 for clave in GRUPOS_RESOLUCION}
    causas: dict[tuple[str, str, str], dict] = {}
    proveedores: dict[str, dict] = {}
    monto_total = Decimal("0")
    montos_por_moneda: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))

    for f in facturas:
        categoria[f["categoria"]] += 1
        resolucion[f["resolucion"]] += 1
        es_ingreso_vigente = (f.get("tipo") or "I") == "I" and str(f.get("estatus_sat") or "vigente").lower() != "cancelada"
        moneda = (f.get("moneda") or "MXN").upper()
        try:
            importe = Decimal(str(f.get("total") or 0))
        except Exception:  # noqa: BLE001
            importe = Decimal("0")
        if es_ingreso_vigente:
            montos_por_moneda[moneda] += importe
            if moneda == "MXN":
                monto_total += importe
        vistos: set[tuple[str, str, str]] = set()
        for h in f["hallazgos"]:
            clave = (h["codigo"], h["gate"], h["gravedad"])
            if clave in vistos:
                continue
            vistos.add(clave)
            item = causas.setdefault(
                clave,
                {"codigo": h["codigo"], "gate": h["gate"], "gravedad": h["gravedad"], "mensaje": h["mensaje"], "total": 0},
            )
            item["total"] += 1
        prov = proveedores.setdefault(
            f["rfc_emisor"],
            {
                "rfc_emisor": f["rfc_emisor"],
                "nombre_emisor": f["nombre_emisor"],
                "total_facturas": 0,
                "incidencias": 0,
                "bloqueos": 0,
                "alertas": 0,
                "monto": Decimal("0"),
            },
        )
        prov["total_facturas"] += 1
        if f["categoria"] in ("bloqueos", "alertas"):
            prov["incidencias"] += 1
        if f["categoria"] == "bloqueos":
            prov["bloqueos"] += 1
        if f["categoria"] == "alertas":
            prov["alertas"] += 1
        if es_ingreso_vigente and moneda == "MXN":
            prov["monto"] += importe

    total = len(facturas)
    causas_lista = sorted(causas.values(), key=lambda x: (-x["total"], x["codigo"]))[:12]
    proveedores_lista = sorted(
        proveedores.values(), key=lambda x: (-x["incidencias"], -x["total_facturas"], x["rfc_emisor"])
    )[:12]
    for p in proveedores_lista:
        p["monto"] = texto(p["monto"])
    periodo = datos["periodo"]
    return {
        "empresa": empresa,
        "periodo": (
            {"anio": periodo[0], "mes": periodo[1], "desde": iso(limites_periodo(*periodo)[0]), "hasta": iso(limites_periodo(*periodo)[1])}
            if periodo else None
        ),
        "volumen": total,
        "monto_total": texto(monto_total),
        "moneda_monto_total": "MXN",
        "montos_por_moneda": {m: texto(v) for m, v in sorted(montos_por_moneda.items())},
        "figuras": [
            {"clave": "volumen", "etiqueta": "Volumen", "total": total, "grupo": "volumen"},
            {"clave": "aprobados", "etiqueta": "Aprobados", "total": categoria["aprobados"], "grupo": "aprobados"},
            {"clave": "alertas", "etiqueta": "Con alertas", "total": categoria["alertas"], "grupo": "alertas"},
            {"clave": "bloqueos", "etiqueta": "Con bloqueos", "total": categoria["bloqueos"], "grupo": "bloqueos"},
            {"clave": "sin_auditoria", "etiqueta": "Sin auditoría", "total": categoria["sin_auditoria"], "grupo": "sin_auditoria"},
        ],
        "causas": causas_lista,
        "proveedores": proveedores_lista,
        "resolucion": {
            "solo": resolucion["solo"],
            "a_mano": resolucion["a_mano"],
            "pendientes": resolucion["pendientes"],
            "total": total,
            "porcentaje_solo": round((resolucion["solo"] / total * 100), 2) if total else 0.0,
            "porcentaje_a_mano": round((resolucion["a_mano"] / total * 100), 2) if total else 0.0,
            "porcentaje_pendientes": round((resolucion["pendientes"] / total * 100), 2) if total else 0.0,
        },
    }


def facturas_analisis(
    con,
    tenant_id: str,
    anio: Any = None,
    mes: Any = None,
    *,
    grupo: str | None = None,
    codigo: str | None = None,
    gate: str | None = None,
    rfc_emisor: str | None = None,
    resolucion: str | None = None,
) -> dict:
    datos = _cargar(con, tenant_id, anio, mes)
    facturas = datos["facturas"]
    grupo_norm = (grupo or "").strip().lower() or None
    if grupo_norm and grupo_norm not in GRUPOS_CATEGORIA + GRUPOS_RESOLUCION + ("proveedor",):
        raise ErrorPanel(f"Grupo de análisis desconocido: {grupo}.", 400, "grupo_invalido")
    if resolucion and resolucion not in GRUPOS_RESOLUCION:
        raise ErrorPanel(f"Resolución desconocida: {resolucion}.", 400, "resolucion_invalida")
    seleccion: list[dict] = []
    for f in facturas:
        if grupo_norm == "volumen":
            pass
        elif grupo_norm in GRUPOS_CATEGORIA and f["categoria"] != grupo_norm:
            continue
        if grupo_norm in GRUPOS_RESOLUCION and f["resolucion"] != grupo_norm:
            continue
        if grupo_norm == "proveedor":
            if f["categoria"] not in ("alertas", "bloqueos"):
                continue
            if rfc_emisor and f["rfc_emisor"] != rfc_emisor:
                continue
        elif rfc_emisor and f["rfc_emisor"] != rfc_emisor:
            continue
        if resolucion and f["resolucion"] != resolucion:
            continue
        if codigo:
            if not any(h["codigo"] == codigo and (not gate or h["gate"] == gate) for h in f["hallazgos"]):
                continue
        seleccion.append(f)
    return {
        "periodo": datos["periodo"],
        "grupo": grupo_norm,
        "codigo": codigo,
        "gate": gate,
        "rfc_emisor": rfc_emisor,
        "resolucion": resolucion,
        "total": len(seleccion),
        "facturas": [_publica(f) for f in seleccion],
    }
