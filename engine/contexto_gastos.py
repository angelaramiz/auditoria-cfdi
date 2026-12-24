# -*- coding: utf-8 -*-
"""Lógica pura del contexto de vehículo por factura y de posibles duplicados.

No toca PostgreSQL ni FastAPI: valida y normaliza el contexto por factura,
agrupa las facturas de vehículo para pedir su contexto, detecta posibles
duplicados por RFC + fecha + moneda + total + IVA + UUID distinto y arma las
alertas y preguntas no bloqueantes. La persistencia vive en ``cola_contable`` y
las alertas del mes se integran en ``alertas.generar_alertas``.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from resultados import a_centavos, fmt_centavos

TIPOS_CONTEXTO = ("vehiculo", "viaje", "proyecto", "cliente")
CAMPOS_CONTEXTO_OBLIGATORIOS = ("unidad", "placas", "uso")


def _limpiar(texto, maximo: int | None = None) -> str:
    limpio = " ".join(str(texto if texto is not None else "").split())
    return limpio[:maximo] if maximo else limpio


def _fecha_texto(valor) -> str:
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    return str(valor or "").strip()[:10]


def _fila_dict(fila) -> dict:
    if isinstance(fila, dict):
        return fila
    try:
        return dict(fila)
    except Exception:  # noqa: BLE001
        return {}


def normalizar_contexto_factura(datos: dict) -> dict:
    """Valida y normaliza la captura de contexto para una factura."""
    datos = datos if isinstance(datos, dict) else {}
    tipo_contexto = str(datos.get("tipo_contexto") or "vehiculo").strip().lower()
    if tipo_contexto not in TIPOS_CONTEXTO:
        raise ValueError("El tipo de contexto debe ser vehiculo, viaje, proyecto o cliente.")
    unidad = _limpiar(datos.get("unidad"), 120)
    if not unidad:
        raise ValueError("Indica la unidad del vehículo.")
    placas = _limpiar(datos.get("placas"), 30).upper()
    if not placas:
        raise ValueError("Indica las placas del vehículo.")
    uso = _limpiar(datos.get("uso"), 200)
    if not uso:
        raise ValueError("Indica el uso del vehículo.")
    responsable = _limpiar(datos.get("responsable"), 120)
    nota = _limpiar(datos.get("nota"), 500)
    item_clave = _limpiar(datos.get("item_clave"), 40)

    kilometraje_crudo = datos.get("kilometraje")
    if kilometraje_crudo in (None, ""):
        kilometraje = None
    else:
        try:
            kilometraje = Decimal(str(kilometraje_crudo))
        except (InvalidOperation, ValueError, TypeError) as error:
            raise ValueError("El kilometraje debe ser un número válido.") from error
        if not kilometraje.is_finite() or kilometraje < 0 or kilometraje > Decimal("9999999999.9"):
            raise ValueError("El kilometraje debe ser un número mayor o igual a cero.")
        kilometraje = kilometraje.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    return {
        "tipo_contexto": tipo_contexto,
        "unidad": unidad,
        "placas": placas,
        "uso": uso,
        "kilometraje": kilometraje,
        "responsable": responsable,
        "nota": nota,
        "item_clave": item_clave,
    }


def contexto_completo(registro: dict | None) -> bool:
    if not isinstance(registro, dict):
        return False
    return all(bool(_limpiar(registro.get(campo))) for campo in CAMPOS_CONTEXTO_OBLIGATORIOS)


def columnas_faltantes(registro: dict | None) -> list[str]:
    registro = registro if isinstance(registro, dict) else {}
    return [campo for campo in CAMPOS_CONTEXTO_OBLIGATORIOS if not _limpiar(registro.get(campo))]


def contexto_publico(fila) -> dict:
    datos = _fila_dict(fila)
    kilometraje = datos.get("kilometraje")
    respondido_en = datos.get("respondido_en")
    return {
        "id": str(datos["id"]) if datos.get("id") else None,
        "factura_uuid": datos.get("factura_uuid"),
        "item_clave": datos.get("item_clave") or "",
        "tipo_contexto": datos.get("tipo_contexto") or "vehiculo",
        "unidad": datos.get("unidad") or "",
        "placas": datos.get("placas") or "",
        "uso": datos.get("uso") or "",
        "kilometraje": format(Decimal(kilometraje), "f") if kilometraje is not None else None,
        "responsable": datos.get("responsable") or "",
        "nota": datos.get("nota") or "",
        "completo": contexto_completo(datos),
        "respondido_por": str(datos["respondido_por"]) if datos.get("respondido_por") else None,
        "respondido_en": respondido_en.isoformat() if hasattr(respondido_en, "isoformat") else respondido_en,
    }


def facturas_vehiculo(estado: dict) -> list[dict]:
    """Agrupa por factura las filas clasificadas en cuentas con contexto vehiculo."""
    agrupado: dict[str, dict] = {}
    for seccion in ("costos", "gastos"):
        cuentas = (estado.get(seccion) or {}).get("cuentas") or []
        for cuenta in cuentas:
            if cuenta.get("contexto") != "vehiculo":
                continue
            codigo = str(cuenta.get("codigo") or "")
            for fila in cuenta.get("filas") or []:
                uuid = str(fila.get("factura_uuid") or "").strip()
                if not uuid:
                    continue
                registro = agrupado.setdefault(uuid, {
                    "factura_uuid": uuid,
                    "fechas": [],
                    "rfc_contraparte": "",
                    "nombre_contraparte": "",
                    "cuentas": {},
                    "descripciones": [],
                    "importe_centavos": 0,
                    "conceptos": 0,
                })
                registro["importe_centavos"] += a_centavos(fila.get("importe") or "0")
                registro["conceptos"] += 1
                if codigo:
                    registro["cuentas"][codigo] = {
                        "codigo": codigo,
                        "nombre": str(cuenta.get("nombre") or ""),
                    }
                if fila.get("fecha"):
                    fecha = _fecha_texto(fila.get("fecha"))
                    if fecha and fecha not in registro["fechas"]:
                        registro["fechas"].append(fecha)
                if not registro["rfc_contraparte"] and fila.get("rfc_contraparte"):
                    registro["rfc_contraparte"] = str(fila.get("rfc_contraparte") or "")
                if not registro["nombre_contraparte"] and fila.get("nombre_contraparte"):
                    registro["nombre_contraparte"] = str(fila.get("nombre_contraparte") or "")
                descripcion = _limpiar(fila.get("descripcion"), 160)
                if descripcion and descripcion not in registro["descripciones"]:
                    registro["descripciones"].append(descripcion)

    resultado: list[dict] = []
    for registro in agrupado.values():
        cuentas = [registro["cuentas"][codigo] for codigo in sorted(registro["cuentas"])]
        descripciones = registro["descripciones"]
        resultado.append({
            "factura_uuid": registro["factura_uuid"],
            "fecha": registro["fechas"][0] if registro["fechas"] else "",
            "rfc_contraparte": registro["rfc_contraparte"],
            "nombre_contraparte": registro["nombre_contraparte"],
            "cuenta_codigo": cuentas[0]["codigo"] if cuentas else "",
            "cuentas": cuentas,
            "importe": fmt_centavos(registro["importe_centavos"]),
            "importe_centavos": registro["importe_centavos"],
            "conceptos": registro["conceptos"],
            "descripcion": "; ".join(descripciones[:3]) if descripciones else "Gasto de vehículo",
        })
    resultado.sort(key=lambda fila: (fila["fecha"], fila["factura_uuid"]))
    return resultado


def alerta_combustible_sin_contexto(estado: dict, contexto_vehiculo: dict | None, contextos_por_factura: dict | None = None) -> list[dict]:
    """Alerta agrupada de combustible sin contexto completo por factura."""
    filas: list[dict] = []
    cuentas: list[dict] = []
    for seccion in ("costos", "gastos"):
        for cuenta in estado.get(seccion, {}).get("cuentas", []) or []:
            if cuenta.get("contexto") != "vehiculo":
                continue
            if cuenta.get("filas"):
                cuentas.append({"cuenta_codigo": cuenta["codigo"], "cuenta_nombre": cuenta["nombre"]})
            for fila in cuenta.get("filas") or []:
                filas.append({
                    "factura_uuid": fila.get("factura_uuid"),
                    "fecha": _fecha_texto(fila.get("fecha")),
                    "descripcion": fila.get("descripcion"),
                    "importe": fila.get("importe"),
                    "importe_centavos": a_centavos(fila.get("importe") or "0"),
                    "rfc_contraparte": fila.get("rfc_contraparte"),
                })
    if not filas:
        return []

    if contextos_por_factura is None:
        # Compatibilidad con quien llama la función pura sin el mapa por factura:
        # se conserva la regla anterior de la respuesta mensual.
        respuesta = (contexto_vehiculo or {}).get("respuesta") or {}
        if (
            (contexto_vehiculo or {}).get("estado") == "respondida"
            and respuesta.get("unidad") and respuesta.get("placas") and respuesta.get("uso")
        ):
            return []
        pendientes_filas = filas
        pendientes_facturas = sorted({f["factura_uuid"] for f in filas if f.get("factura_uuid")})
        pendientes_info = []
        for uuid in pendientes_facturas:
            propias = [f for f in filas if f.get("factura_uuid") == uuid]
            pendientes_info.append({
                "factura_uuid": uuid,
                "fecha": propias[0]["fecha"],
                "importe": fmt_centavos(sum(f["importe_centavos"] for f in propias)),
                "descripcion": propias[0]["descripcion"],
                "faltantes": list(CAMPOS_CONTEXTO_OBLIGATORIOS),
            })
        contexto_completo_facturas = 0
        total_facturas = len(pendientes_facturas)
        total_pendiente_c = sum(f["importe_centavos"] for f in pendientes_filas)
        mensaje = (
            f"Hay {len(pendientes_filas)} concepto(s) de combustible o vehículos por ${fmt_centavos(total_pendiente_c)} "
            "sin unidad, placas y uso registrados."
        )
        sugerencia = "Responde la pregunta de contexto con la unidad, las placas y el uso del vehículo."
    else:
        contextos_por_factura = contextos_por_factura if isinstance(contextos_por_factura, dict) else {}
        por_factura: dict[str, list[dict]] = {}
        for fila in filas:
            uuid = str(fila.get("factura_uuid") or "").strip()
            por_factura.setdefault(uuid, []).append(fila)
        pendientes_facturas = []
        pendientes_info = []
        pendientes_filas = []
        for uuid in sorted(por_factura):
            registro = contextos_por_factura.get(uuid)
            if contexto_completo(registro):
                continue
            propias = por_factura[uuid]
            pendientes_facturas.append(uuid)
            pendientes_filas.extend(propias)
            pendientes_info.append({
                "factura_uuid": uuid or None,
                "fecha": propias[0]["fecha"],
                "importe": fmt_centavos(sum(f["importe_centavos"] for f in propias)),
                "descripcion": propias[0]["descripcion"],
                "faltantes": columnas_faltantes(registro),
            })
        total_facturas = len(por_factura)
        contexto_completo_facturas = total_facturas - len(pendientes_facturas)
        if not pendientes_facturas:
            return []
        total_pendiente_c = sum(f["importe_centavos"] for f in pendientes_filas)
        mensaje = (
            f"Hay {len(pendientes_filas)} concepto(s) de combustible o vehículos por ${fmt_centavos(total_pendiente_c)} "
            "sin unidad, placas y uso registrados por factura."
        )
        sugerencia = "Registra unidad, placas y uso por cada factura de combustible o vehículo."

    return [{
        "id": "combustible_sin_contexto:vehiculo",
        "tipo": "combustible_sin_contexto",
        "gravedad": "REVISAR",
        "titulo": "Gastos de combustible sin contexto del vehículo",
        "mensaje": mensaje,
        "importe": fmt_centavos(total_pendiente_c),
        "factura_uuid": None,
        "concepto_id": None,
        "item_clave": None,
        "evidencia": {
            "conceptos": len(pendientes_filas),
            "facturas": len(pendientes_facturas),
            "facturas_con_contexto": contexto_completo_facturas,
            "cuentas": cuentas,
            "filas": [
                {
                    "factura_uuid": f["factura_uuid"],
                    "fecha": f["fecha"],
                    "descripcion": f["descripcion"],
                    "importe": f["importe"],
                    "rfc_contraparte": f["rfc_contraparte"],
                }
                for f in pendientes_filas
            ],
            "pendientes": pendientes_info,
        },
        "sugerencia": sugerencia,
    }]


def _factura_duplicado_normalizada(fila) -> dict | None:
    datos = _fila_dict(fila)
    uuid = str(datos.get("uuid_cfdi") or datos.get("factura_uuid") or "").strip()
    if not uuid:
        return None
    tipo = str(datos.get("tipo") or "I").strip().upper()
    if tipo != "I":
        return None
    rfc = str(datos.get("rfc_emisor") or "").strip().upper()
    if not rfc:
        return None
    fecha = _fecha_texto(datos.get("fecha"))
    if not fecha:
        return None
    moneda = str(datos.get("moneda") or "MXN").strip().upper()
    try:
        total_c = a_centavos(datos.get("total") if datos.get("total") is not None else "0")
        iva_c = a_centavos(datos.get("iva_trasladado") if datos.get("iva_trasladado") is not None else "0")
    except Exception:  # noqa: BLE001
        return None
    if total_c <= 0:
        return None
    return {
        "factura_uuid": uuid,
        "tipo": tipo,
        "fecha": fecha,
        "rfc_emisor": rfc,
        "nombre_emisor": _limpiar(datos.get("nombre_emisor"), 180),
        "moneda": moneda,
        "total_centavos": total_c,
        "iva_centavos": iva_c,
    }


def grupos_duplicados(facturas: list[dict]) -> list[dict]:
    """Devuelve grupos de 2+ facturas recibidas con mismo RFC, fecha, moneda, total e IVA."""
    agrupados: dict[tuple, dict[str, dict]] = {}
    for fila in facturas or []:
        factura = _factura_duplicado_normalizada(fila)
        if not factura:
            continue
        clave_grupo = (
            factura["rfc_emisor"], factura["fecha"], factura["moneda"],
            factura["total_centavos"], factura["iva_centavos"],
        )
        agrupados.setdefault(clave_grupo, {}).setdefault(factura["factura_uuid"], factura)

    grupos: list[dict] = []
    for clave_grupo, por_uuid in agrupados.items():
        if len(por_uuid) < 2:
            continue
        rfc, fecha, moneda, total_c, iva_c = clave_grupo
        uuids = sorted(por_uuid)
        canonico = f"{rfc}|{fecha}|{moneda}|{total_c}|{iva_c}|{','.join(uuids)}"
        clave = "duplicado:" + hashlib.sha256(canonico.encode("utf-8")).hexdigest()[:32]
        nombre = next((por_uuid[u]["nombre_emisor"] for u in uuids if por_uuid[u]["nombre_emisor"]), "")
        grupos.append({
            "clave": clave,
            "rfc_emisor": rfc,
            "nombre_emisor": nombre,
            "fecha": fecha,
            "moneda": moneda,
            "total": fmt_centavos(total_c),
            "total_centavos": total_c,
            "iva_trasladado": fmt_centavos(iva_c),
            "iva_centavos": iva_c,
            "facturas": [
                {
                    "factura_uuid": uuid,
                    "fecha": fecha,
                    "tipo": "I",
                    "rfc_emisor": rfc,
                    "nombre_emisor": por_uuid[uuid]["nombre_emisor"],
                    "moneda": moneda,
                    "total": fmt_centavos(total_c),
                    "iva_trasladado": fmt_centavos(iva_c),
                }
                for uuid in uuids
            ],
        })
    grupos.sort(key=lambda g: (g["fecha"], g["rfc_emisor"], g["total_centavos"], g["clave"]))
    return grupos


def _respuestas_por_clave(respuestas) -> dict[str, dict]:
    resultado: dict[str, dict] = {}
    if isinstance(respuestas, dict):
        for clave, revision in respuestas.items():
            if isinstance(revision, dict):
                resultado[str(clave)] = revision
    elif isinstance(respuestas, (list, tuple)):
        for revision in respuestas:
            if isinstance(revision, dict) and revision.get("clave"):
                resultado[str(revision["clave"])] = revision
    return resultado


def alertas_posible_duplicado(facturas: list[dict], respuestas=None) -> list[dict]:
    """Arma alertas no bloqueantes de posible duplicado según las respuestas guardadas."""
    respuestas_por_clave = _respuestas_por_clave(respuestas)
    alertas: list[dict] = []
    for grupo in grupos_duplicados(facturas):
        revision = respuestas_por_clave.get(grupo["clave"]) or {}
        respuesta = revision.get("respuesta") if isinstance(revision.get("respuesta"), dict) else {}
        decision = str(respuesta.get("decision") or "").strip().lower()
        if decision == "gasto_distinto":
            continue
        confirmado = decision == "duplicado"
        motivo = _limpiar(respuesta.get("motivo"), 500)
        etiqueta = grupo["nombre_emisor"] or grupo["rfc_emisor"]
        n = len(grupo["facturas"])
        if confirmado:
            mensaje = (
                f"Las {n} facturas de {etiqueta} del {grupo['fecha']} por ${grupo['total']} "
                f"({grupo['moneda']}) con mismo RFC, fecha, total e IVA se marcaron como duplicado; "
                "no se excluyen automáticamente, revisa su exclusión manual."
            )
            titulo = "Duplicado confirmado por revisar"
        else:
            mensaje = (
                f"Hay {n} facturas de {etiqueta} del {grupo['fecha']} por ${grupo['total']} "
                f"({grupo['moneda']}) con mismo RFC, fecha, total e IVA y UUID distinto; "
                "revisa si una es duplicado."
            )
            titulo = "Posible duplicado de factura"
        evidencia = {
            "clave": grupo["clave"],
            "rfc_emisor": grupo["rfc_emisor"],
            "nombre_emisor": grupo["nombre_emisor"],
            "fecha": grupo["fecha"],
            "moneda": grupo["moneda"],
            "total": grupo["total"],
            "iva_trasladado": grupo["iva_trasladado"],
            "facturas": grupo["facturas"],
            "pregunta_id": str(revision["id"]) if revision.get("id") else None,
            "decision": decision or None,
            "estado_revision": "duplicado_confirmado" if confirmado else "pendiente",
        }
        if motivo:
            evidencia["motivo"] = motivo
        alertas.append({
            "id": "posible_duplicado:" + grupo["clave"].split(":", 1)[1],
            "tipo": "posible_duplicado",
            "gravedad": "ALERTA" if confirmado else "REVISAR",
            "titulo": titulo,
            "mensaje": mensaje,
            "importe": grupo["total"],
            "factura_uuid": None,
            "concepto_id": None,
            "item_clave": None,
            "estado_revision": "duplicado_confirmado" if confirmado else "pendiente",
            "evidencia": evidencia,
            "sugerencia": (
                "Confirma en la revisión si es un gasto distinto (con motivo) o un duplicado; "
                "el sistema no excluye facturas automáticamente."
            ),
        })
    return alertas


def snapshot_pregunta_duplicado(grupo: dict) -> dict:
    """Datos para crear o refrescar la pregunta de posible duplicado."""
    uuids = [f["factura_uuid"] for f in grupo["facturas"]]
    etiqueta = grupo["nombre_emisor"] or grupo["rfc_emisor"]
    descripcion = f"Posible duplicado: {etiqueta} · {grupo['fecha']} · ${grupo['total']}"
    pregunta = (
        f"Hay {len(uuids)} facturas de {etiqueta} ({grupo['rfc_emisor']}) del {grupo['fecha']} "
        f"por ${grupo['total']} {grupo['moneda']} con el mismo IVA trasladado "
        f"(${grupo['iva_trasladado']}) y UUID distinto: {', '.join(uuids)}. "
        "¿Son gastos distintos o una es duplicado? Elige una opción y explica el motivo; "
        "no se excluye ninguna factura automáticamente."
    )
    return {
        "clave": grupo["clave"],
        "tipo": "duplicado",
        "motivo": "posible_duplicado",
        "descripcion": descripcion,
        "rfc_contraparte": grupo["rfc_emisor"],
        "nombre_contraparte": grupo["nombre_emisor"],
        "importe": Decimal(grupo["total"]),
        "signo": 1,
        "factura_uuid": uuids[0] if uuids else None,
        "item_clave": None,
        "ambito": "recibida",
        "opciones": [
            {"valor": "gasto_distinto", "etiqueta": "Es un gasto distinto", "requiere_motivo": True},
            {"valor": "duplicado", "etiqueta": "Es duplicado, excluir", "requiere_motivo": False},
        ],
        "pregunta": pregunta,
    }
