"""Fuente de verdad y evidencia por factura.

No existe una verdad «absoluta» creada por el sistema: existe una jerarquía de
fuentes que manda sobre cada hecho y evidencia que se puede volver a leer.
Para cada factura este módulo contrasta lo que afirma la copia local contra:

- el **XML original timbrado** guardado en el almacén (huella SHA-256 y campos);
- el **recálculo aritmético** determinista desde los conceptos;
- el **esquema oficial del SAT** (XSD) cuando está disponible;
- el **estatus del SAT** (última consulta registrada en ``sat_estatus_cfdi``);
- los **complementos de pago (REP)** timbrados y la **conciliación bancaria**;
- la **orden de compra** registrada, si existe.

Cada hecho recibe un veredicto:

- ``confirmado``: la fuente de mayor autoridad disponible coincide.
- ``consistente``: hay evidencia suficiente y no contradice (p. ej. un pago
  parcial documentado con REP), aunque no cierra el hecho al 100 %.
- ``contradicho``: dos fuentes reales no coinciden. Es un hallazgo real.
- ``no_verificable``: falta la fuente o está caducada. Es un dato faltante,
  no una acusación (así se evita el falso positivo).
- ``descartado``: una persona revisó la contradicción y la descartó como falso
  positivo con motivo. El descarte queda atado a la huella exacta de esa
  contradicción: si la evidencia cambia, se reabre solo.

La bitácora y el aislamiento por empresa (RLS) viven en PostgreSQL; este módulo
solo usa la conexión con el rol de aplicación y el tenant ya fijados.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import almacen
import motor_fiscal
import parser_cfdi

# Jerarquía de fuentes: mayor rango manda cuando dos fuentes discrepan sobre el
# mismo hecho. La copia local es solo una afirmación derivada, nunca autoridad.
AUTORIDADES: dict[str, dict[str, Any]] = {
    "sat_estatus": {"nombre": "SAT, consulta de estatus", "rango": 100},
    "xml_original": {"nombre": "XML original timbrado", "rango": 90},
    "recalculo": {"nombre": "Recálculo aritmético desde conceptos", "rango": 80},
    "rep": {"nombre": "Complemento de pago (REP) timbrado", "rango": 70},
    "banco": {"nombre": "Estado de cuenta bancario conciliado", "rango": 70},
    "orden_compra": {"nombre": "Orden de compra registrada", "rango": 60},
    "copia_local": {"nombre": "Copia local en base de datos", "rango": 10},
}

CAUSANTES = ("sistema", "emisor", "interno", "dato_faltante")

VEREDICTOS_HECHO = ("confirmado", "consistente", "contradicho", "no_verificable", "descartado")
VEREDICTOS_EXPEDIENTE = ("verificado", "parcial", "con_contradicciones", "no_verificable")

# sat_estatus_cfdi.estado usa la forma masculina; facturas.estatus_sat la
# forma femenina que consumen IVA, contabilidad y banco (igual que sat.py).
ESTATUS_SAT_A_LOCAL = {"vigente": "vigente", "cancelado": "cancelada", "no_encontrado": "no_encontrada"}

CAMPOS_XML: tuple[tuple[str, str, str, str], ...] = (
    ("uuid_cfdi", "UUID del CFDI", "uuid", "texto"),
    ("rfc_emisor", "RFC emisor", "rfc_emisor", "texto"),
    ("rfc_receptor", "RFC receptor", "rfc_receptor", "texto"),
    ("fecha", "Fecha de emisión", "fecha", "fecha"),
    ("moneda", "Moneda", "moneda", "texto"),
    ("tipo_cambio", "Tipo de cambio", "tipo_cambio", "tasa"),
    ("metodo_pago", "Método de pago", "metodo_pago", "texto"),
    ("forma_pago", "Forma de pago", "forma_pago", "texto"),
    ("subtotal", "Subtotal", "sub_total", "dinero"),
    ("descuento", "Descuento", "descuento", "dinero"),
    ("total", "Total", "total", "dinero"),
    ("iva_trasladado", "IVA trasladado", "iva_trasladado", "dinero"),
    ("iva_retenido", "IVA retenido", "iva_retenido", "dinero"),
    ("isr_retenido", "ISR retenido", "isr_retenido", "dinero"),
    ("ieps", "IEPS", "ieps", "dinero"),
)

_CAMPOS_EXCLUIDOS_VALIDEZ = {"XML_XSD", "XML_XSD_CATALOGO", "XML_XSD_NO_DISPONIBLE"}


class ErrorVerdad(ValueError):
    """Error de uso del módulo de verdad (datos inválidos o estado no permitido)."""


class NoEncontrada(ErrorVerdad):
    """La factura, el hecho o el descarte no existen en la empresa."""


class NoDescartable(ErrorVerdad):
    """Solo se puede descartar una contradicción entre fuentes."""


# ---------------------------------------------------------------------------
# Utilidades de formato y huellas
# ---------------------------------------------------------------------------

def dias_vigencia_estatus() -> int:
    try:
        dias = int(os.environ.get("AUDITORIA_VERDAD_DIAS_ESTATUS", "30"))
    except ValueError:
        dias = 30
    return max(1, min(dias, 3650))


def _dec(valor: Any) -> Decimal:
    if isinstance(valor, Decimal):
        return valor
    if valor is None or valor == "":
        return Decimal("0")
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _fmt_dinero(valor: Any) -> str:
    return f"{_dec(valor).quantize(Decimal('0.01'))}"


def _fmt_tasa(valor: Any) -> str:
    return f"{_dec(valor).quantize(Decimal('0.000001'))}"


def _centavos(valor: Any) -> int:
    return int((_dec(valor) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _fmt_fecha(valor: Any) -> str:
    if valor is None:
        return ""
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor).strip()


def _norm_basico(valor: Any, tipo: str) -> str:
    if tipo == "dinero":
        return _fmt_dinero(valor)
    if tipo == "tasa":
        return _fmt_tasa(valor)
    if tipo == "fecha":
        return _fmt_fecha(valor)
    return "" if valor is None else str(valor).strip()


def _ahora(ahora: datetime | None = None) -> datetime:
    if ahora is None:
        return datetime.now(timezone.utc)
    if ahora.tzinfo is None:
        return ahora.replace(tzinfo=timezone.utc)
    return ahora


def huella_contradiccion(
    clave: str,
    valor_afirmado: str | None,
    valor_verdad: str | None,
    autoridad: str | None,
    causante: str | None,
) -> str:
    """Huella estable de una contradicción concreta para atar los descartes."""
    carga = json.dumps(
        {
            "clave": clave,
            "valor_afirmado": valor_afirmado or "",
            "valor_verdad": valor_verdad or "",
            "autoridad": autoridad or "",
            "causante": causante or "",
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(carga.encode("utf-8")).hexdigest()


def _causante_emisor(hallazgo: Any) -> str:
    mapa = {"proveedor": "emisor", "emisor": "emisor", "interno": "interno", "sistema": "sistema"}
    return mapa.get(str(getattr(hallazgo, "causante", "") or "").strip().lower(), "emisor")


def _hecho(
    clave: str,
    etiqueta: str,
    valor_afirmado: str | None,
    valor_verdad: str | None,
    veredicto: str,
    autoridad: str | None,
    causante: str | None,
    motivo: str,
    evidencia: list[dict[str, Any]],
) -> dict[str, Any]:
    huella = None
    if veredicto == "contradicho":
        huella = huella_contradiccion(clave, valor_afirmado, valor_verdad, autoridad, causante)
    return {
        "clave": clave,
        "etiqueta": etiqueta,
        "valor_afirmado": valor_afirmado,
        "valor_verdad": valor_verdad,
        "veredicto": veredicto,
        "autoridad": autoridad,
        "causante": causante,
        "motivo": motivo,
        "evidencia": evidencia,
        "huella_contradiccion": huella,
    }


def _jsonable(valor: Any) -> Any:
    if isinstance(valor, (str, int, float, bool)) or valor is None:
        return valor
    if isinstance(valor, dict):
        return {str(k): _jsonable(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_jsonable(v) for v in valor]
    if isinstance(valor, Decimal):
        return str(valor)
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor)


def resumir_hechos(hechos: list[dict[str, Any]]) -> dict[str, Any]:
    """Cuenta los veredictos de los hechos y decide el veredicto del expediente."""
    conteo = {v: 0 for v in VEREDICTOS_HECHO}
    for hecho in hechos:
        veredicto = hecho.get("veredicto")
        if veredicto in conteo:
            conteo[veredicto] += 1
    if conteo["contradicho"] > 0:
        veredicto = "con_contradicciones"
    elif conteo["confirmado"] > 0 and conteo["no_verificable"] == 0:
        veredicto = "verificado"
    elif conteo["confirmado"] > 0 or conteo["consistente"] > 0:
        veredicto = "parcial"
    else:
        veredicto = "no_verificable"
    return {
        "veredicto": veredicto,
        "total_hechos": len(hechos),
        "confirmados": conteo["confirmado"],
        "consistentes": conteo["consistente"],
        "contradictorios": conteo["contradicho"],
        "no_verificables": conteo["no_verificable"],
        "descartados": conteo["descartado"],
    }


def _intervalo_mes(anio: int, mes: int) -> tuple[date, date]:
    if not isinstance(anio, int) or not 2000 <= anio <= 2100:
        raise ErrorVerdad("El año debe estar entre 2000 y 2100.")
    if not isinstance(mes, int) or not 1 <= mes <= 12:
        raise ErrorVerdad("El mes debe estar entre 1 y 12.")
    ultimo = calendar.monthrange(anio, mes)[1]
    return date(anio, mes, 1), date(anio, mes, ultimo)


# ---------------------------------------------------------------------------
# Fuentes de evidencia
# ---------------------------------------------------------------------------

def localizar_xml(con, tenant_id, factura: dict[str, Any] | Any) -> tuple[bytes | None, dict[str, Any] | None]:
    """Busca el XML original de la factura en el almacén por huella o UUID."""
    filas = []
    if factura.get("xml_hash"):
        filas = con.execute(
            """
            SELECT id, parametros, sha256, origen, estado
              FROM trabajos
             WHERE tipo = 'importacion'
               AND estado IN ('pendiente', 'procesando', 'terminado')
               AND sha256 = %s
             ORDER BY creado_en ASC
             LIMIT 1
            """,
            (factura["xml_hash"],),
        ).fetchall()
    if not filas:
        filas = con.execute(
            """
            SELECT id, parametros, sha256, origen, estado
              FROM trabajos
             WHERE tipo = 'importacion'
               AND estado IN ('pendiente', 'procesando', 'terminado')
               AND parametros->>'uuid_cfdi' = %s
             ORDER BY creado_en ASC
             LIMIT 1
            """,
            (str(factura.get("uuid_cfdi") or "").strip().lower(),),
        ).fetchall()
    for fila in filas:
        parametros = fila.get("parametros") or {}
        if isinstance(parametros, str):
            try:
                parametros = json.loads(parametros)
            except ValueError:
                continue
        ruta = parametros.get("ruta_relativa")
        if not ruta:
            continue
        try:
            datos = almacen.resolver(str(ruta)).read_bytes()
        except (FileNotFoundError, ValueError, OSError):
            continue
        return datos, {
            "trabajo_id": str(fila["id"]),
            "origen": fila.get("origen"),
            "sha256": fila.get("sha256"),
            "archivo": parametros.get("nombre_original"),
        }
    return None, None


def _hechos_xml(factura, datos: bytes, origen: dict[str, Any], empresa_rfc: str | None) -> list[dict[str, Any]]:
    hechos: list[dict[str, Any]] = []
    sha_archivo = hashlib.sha256(datos).hexdigest()
    huella_local = str(factura.get("xml_hash") or "").strip()

    if huella_local and huella_local == sha_archivo:
        hechos.append(
            _hecho(
                "huella_xml", "Huella del XML original", huella_local, sha_archivo,
                "confirmado", "xml_original", None,
                "El archivo original del almacén coincide con la huella guardada de la factura.",
                [
                    {"fuente": "xml_original", "valor": sha_archivo, "referencia": origen.get("archivo") or "XML original"},
                    {"fuente": "copia_local", "valor": huella_local, "referencia": "facturas.xml_hash"},
                ],
            )
        )
    else:
        hechos.append(
            _hecho(
                "huella_xml", "Huella del XML original", huella_local or "sin huella", sha_archivo,
                "contradicho", "xml_original", "sistema",
                "La huella del archivo original no coincide con la huella guardada en la factura.",
                [
                    {"fuente": "xml_original", "valor": sha_archivo, "referencia": origen.get("archivo") or "XML original"},
                    {"fuente": "copia_local", "valor": huella_local or "sin huella", "referencia": "facturas.xml_hash"},
                ],
            )
        )

    nombre = origen.get("archivo") or "cfdi.xml"
    try:
        resultado = parser_cfdi.parsear(datos, nombre=nombre, tenant_rfc=empresa_rfc)
    except Exception as error:  # noqa: BLE001 - un archivo ilegible no tumba la verificación
        hechos.append(
            _hecho(
                "contenido_xml", "Lectura del XML original", "Factura guardada en base", "XML ilegible",
                "contradicho", "xml_original", "sistema",
                f"El XML original no se pudo leer: {type(error).__name__}: {error}"[:500],
                [{"fuente": "xml_original", "valor": "ilegible", "referencia": nombre}],
            )
        )
        return hechos

    if resultado.factura is None:
        bloqueos = [h for h in resultado.hallazgos if h.gravedad == "BLOQUEO"]
        detalle = "; ".join(f"{h.codigo}: {h.mensaje}" for h in bloqueos[:3]) or "sin comprobante de ingreso o egreso"
        hechos.append(
            _hecho(
                "contenido_xml", "Lectura del XML original", "Factura guardada en base", "XML sin factura legible",
                "contradicho", "xml_original", "sistema",
                f"El XML original no contiene una factura de ingreso o egreso legible ({detalle})."[:500],
                [{"fuente": "xml_original", "valor": [h.codigo for h in bloqueos], "referencia": nombre}],
            )
        )
        return hechos

    factura_xml = resultado.factura

    # 1) Campos de la copia local contra el XML original, campo por campo.
    for clave, etiqueta, atributo, tipo in CAMPOS_XML:
        valor_local = _norm_basico(factura.get(clave), tipo)
        valor_xml = _norm_basico(getattr(factura_xml, atributo, None), tipo)
        evidencia = [
            {"fuente": "copia_local", "valor": valor_local, "referencia": f"facturas.{clave}"},
            {"fuente": "xml_original", "valor": valor_xml, "referencia": nombre},
        ]
        if valor_local == valor_xml:
            hechos.append(
                _hecho(
                    clave, etiqueta, valor_local, valor_xml, "confirmado", "xml_original", None,
                    "La copia local coincide con el XML original.", evidencia,
                )
            )
        else:
            hechos.append(
                _hecho(
                    clave, etiqueta, valor_local, valor_xml, "contradicho", "xml_original", "sistema",
                    f"La base local dice '{valor_local}' y el XML original dice '{valor_xml}'.",
                    evidencia,
                )
            )

    # 2) Reglas del parser sobre el XML (sin el XSD, que va en su propio hecho).
    bloqueos = [
        h for h in resultado.hallazgos
        if h.gravedad == "BLOQUEO" and h.codigo not in _CAMPOS_EXCLUIDOS_VALIDEZ
    ]
    if bloqueos:
        hechos.append(
            _hecho(
                "validez_xml", "Reglas del comprobante", "Factura válida", f"{len(bloqueos)} bloqueo(s)",
                "contradicho", "xml_original", _causante_emisor(bloqueos[0]),
                "; ".join(f"{h.codigo}: {h.mensaje}" for h in bloqueos[:3])[:500],
                [{"fuente": "xml_original", "valor": [h.codigo for h in bloqueos], "referencia": nombre}],
            )
        )
    else:
        hechos.append(
            _hecho(
                "validez_xml", "Reglas del comprobante", "Factura válida", "Sin bloqueos del parser",
                "confirmado", "xml_original", None,
                "El XML cumple las reglas de estructura, timbre, RFC y conceptos del parser.",
                [{"fuente": "xml_original", "valor": "sin bloqueos", "referencia": nombre}],
            )
        )

    # 3) Esquema oficial del SAT. Un catálogo local desactualizado no invalida
    #    el XML: se marca como no verificable, no como contradicción.
    codigos = {h.codigo: h for h in resultado.hallazgos}
    esquema = resultado.esquema
    if "XML_XSD" in codigos:
        h = codigos["XML_XSD"]
        hechos.append(
            _hecho(
                "esquema_xsd", "Esquema oficial del SAT (XSD)", "CFDI conforme al XSD", "Con errores de esquema",
                "contradicho", "xml_original", "emisor", h.mensaje[:500],
                [{"fuente": "xml_original", "valor": "inválido", "referencia": "XSD oficial del SAT"}],
            )
        )
    elif "XML_XSD_CATALOGO" in codigos:
        hechos.append(
            _hecho(
                "esquema_xsd", "Esquema oficial del SAT (XSD)", "CFDI conforme al XSD", "Catálogo local desactualizado",
                "no_verificable", "xml_original", "dato_faltante",
                "El XML usa una clave que el catálogo local no reconoce; puede ser catálogo desactualizado y no un XML inválido.",
                [{"fuente": "xml_original", "valor": codigos["XML_XSD_CATALOGO"].mensaje[:400], "referencia": nombre}],
            )
        )
    elif esquema is None or not esquema.disponible:
        hechos.append(
            _hecho(
                "esquema_xsd", "Esquema oficial del SAT (XSD)", "CFDI conforme al XSD", "Sin esquemas disponibles",
                "no_verificable", "xml_original", "dato_faltante",
                "No se pudo validar contra el esquema oficial del SAT porque los esquemas no están disponibles.",
                [{"fuente": "xml_original", "valor": "sin esquemas", "referencia": nombre}],
            )
        )
    elif esquema.valido:
        hechos.append(
            _hecho(
                "esquema_xsd", "Esquema oficial del SAT (XSD)", "CFDI conforme al XSD", "Válido",
                "confirmado", "xml_original", None,
                "El XML cumple el esquema oficial del SAT.",
                [{"fuente": "xml_original", "valor": "válido", "referencia": "XSD oficial del SAT"}],
            )
        )
    else:
        detalle = " | ".join((esquema.errores[:2] + esquema.detalle_complementos[:1]) or ["ver detalle"])
        hechos.append(
            _hecho(
                "esquema_xsd", "Esquema oficial del SAT (XSD)", "CFDI conforme al XSD", "Inválido",
                "contradicho", "xml_original", "emisor",
                f"El XML no cumple el esquema oficial del SAT: {detalle}"[:500],
                [{"fuente": "xml_original", "valor": detalle[:400], "referencia": "XSD oficial del SAT"}],
            )
        )

    # 4) Recálculo aritmético determinista desde los conceptos.
    totales, fiscales = motor_fiscal.calcular(factura_xml)
    bloqueos_fiscales = [h for h in fiscales if h.gravedad == "BLOQUEO"]
    moneda = (factura.get("moneda") or "MXN").strip() or "MXN"
    detalle_totales = {
        "subtotal": _fmt_dinero(totales.subtotal),
        "descuento": _fmt_dinero(totales.descuento),
        "base_gravada": _fmt_dinero(totales.base_gravada),
        "iva_trasladado": _fmt_dinero(totales.iva_trasladado),
        "ieps": _fmt_dinero(totales.ieps),
        "iva_retenido": _fmt_dinero(totales.iva_retenido),
        "isr_retenido": _fmt_dinero(totales.isr_retenido),
        "total": _fmt_dinero(totales.total),
    }
    evidencia_cuadre = [
        {"fuente": "xml_original", "valor": f"Total declarado {_fmt_dinero(factura_xml.total)} {moneda}", "referencia": "XML original (Comprobante.Total)"},
        {"fuente": "recalculo", "valor": f"Total recalculado {_fmt_dinero(totales.total)} {moneda}", "referencia": "conceptos del XML", "detalle": detalle_totales},
    ]
    afirmado = f"Total declarado {_fmt_dinero(factura_xml.total)} {moneda}"
    verdad = f"Total recalculado {_fmt_dinero(totales.total)} {moneda}"
    if bloqueos_fiscales:
        evidencia_cuadre.append({"fuente": "recalculo", "valor": [h.codigo for h in bloqueos_fiscales], "referencia": "motor fiscal"})
        hechos.append(
            _hecho(
                "cuadre_aritmetico", "Cuadre aritmético (subtotal, impuestos y total)", afirmado, verdad,
                "contradicho", "recalculo", _causante_emisor(bloqueos_fiscales[0]),
                "; ".join(f"{h.codigo}: {h.mensaje} (esperado {h.esperado}, encontrado {h.encontrado})" for h in bloqueos_fiscales[:3])[:600],
                evidencia_cuadre,
            )
        )
    else:
        hechos.append(
            _hecho(
                "cuadre_aritmetico", "Cuadre aritmético (subtotal, impuestos y total)", afirmado, verdad,
                "confirmado", "recalculo", None,
                "El recálculo desde los conceptos coincide con el subtotal, los impuestos y el total declarados.",
                evidencia_cuadre,
            )
        )
    return hechos


def _hecho_estatus_sat(con, factura, ahora: datetime) -> dict[str, Any]:
    local = str(factura.get("estatus_sat") or "").strip()
    fila = con.execute(
        """
        SELECT estado, codigo, mensaje, consultado_en
          FROM sat_estatus_cfdi
         WHERE uuid_cfdi = %s
         ORDER BY consultado_en DESC, id DESC
         LIMIT 1
        """,
        (str(factura["uuid_cfdi"]),),
    ).fetchone()
    evidencia_local = {"fuente": "copia_local", "valor": local, "referencia": "facturas.estatus_sat"}
    if not fila:
        return _hecho(
            "estatus_sat", "Estatus ante el SAT", local, "Sin consulta al SAT",
            "no_verificable", None, "dato_faltante",
            f"El SAT no ha confirmado el estatus de este CFDI; la copia local dice '{local}' pero no es una verificación.",
            [evidencia_local],
        )
    estado_sat = str(fila["estado"] or "").strip().lower()
    verdad = ESTATUS_SAT_A_LOCAL.get(estado_sat, estado_sat)
    consultado_en = fila["consultado_en"]
    if consultado_en.tzinfo is None:
        consultado_en = consultado_en.replace(tzinfo=timezone.utc)
    edad_dias = max(0, int((ahora - consultado_en).total_seconds() // 86400))
    evidencia_sat = {
        "fuente": "sat_estatus", "valor": verdad,
        "referencia": "Consulta de estatus al SAT" + (f" ({fila['codigo']})" if fila.get("codigo") else ""),
        "codigo": fila.get("codigo"), "mensaje": fila.get("mensaje"), "consultado_en": consultado_en.isoformat(),
    }
    limite = dias_vigencia_estatus()
    if edad_dias > limite:
        return _hecho(
            "estatus_sat", "Estatus ante el SAT", local, verdad,
            "no_verificable", "sat_estatus", "dato_faltante",
            f"La última consulta al SAT fue hace {edad_dias} días (más de {limite}); hay que actualizarla para afirmar el estatus.",
            [dict(evidencia_sat), evidencia_local],
        )
    if local == verdad:
        return _hecho(
            "estatus_sat", "Estatus ante el SAT", local, verdad,
            "confirmado", "sat_estatus", None,
            f"El SAT confirma '{verdad}' (consulta de hace {edad_dias} día(s)).",
            [evidencia_sat, evidencia_local],
        )
    return _hecho(
        "estatus_sat", "Estatus ante el SAT", local, verdad,
        "contradicho", "sat_estatus", "sistema",
        f"La copia local dice '{local}' y el SAT informa '{verdad}'.",
        [evidencia_sat, evidencia_local],
    )


def _hecho_pagos_rep(con, factura) -> dict[str, Any] | None:
    moneda = (factura.get("moneda") or "MXN").strip() or "MXN"
    total_c = _centavos(factura.get("total"))
    filas = con.execute(
        """
        SELECT cp.uuid_rep, cp.fecha_pago, cp.moneda AS moneda_pago, cp.monto_total,
               d.moneda_dr, d.imp_pagado, d.num_parcialidad, d.saldo_insoluto
          FROM doctos_pago d
          JOIN complementos_pago cp ON cp.id = d.complemento_id
         WHERE d.uuid_factura = %s
         ORDER BY cp.fecha_pago, d.num_parcialidad, d.id
        """,
        (str(factura["uuid_cfdi"]),),
    ).fetchall()
    es_ppd = str(factura.get("metodo_pago") or "").strip().upper() == "PPD"
    if not filas and not es_ppd:
        return None
    etiqueta = "Pagos con complemento (REP)"
    afirmado_total = f"Total factura {_fmt_dinero(factura.get('total'))} {moneda}"
    if not filas:
        return _hecho(
            "pagos_rep", etiqueta, afirmado_total, "Sin pagos registrados en REP",
            "no_verificable", None, "dato_faltante",
            "No hay complementos de pago (REP) registrados para esta factura; puede estar pendiente de pago, no es una contradicción.",
            [{"fuente": "copia_local", "valor": "0 pagos registrados", "referencia": "doctos_pago"}],
        )
    evidencia = [
        {
            "fuente": "rep",
            "valor": f"{_fmt_dinero(d['imp_pagado'])} {str(d['moneda_dr'] or '').strip()}",
            "referencia": f"REP {d['uuid_rep']} parcialidad {d['num_parcialidad']} ({_fmt_fecha(d['fecha_pago'])})",
            "saldo_insoluto": _fmt_dinero(d["saldo_insoluto"]),
        }
        for d in filas
    ]
    monedas = {str(d["moneda_dr"] or "").strip().upper() for d in filas}
    if monedas != {moneda.upper()}:
        return _hecho(
            "pagos_rep", etiqueta, afirmado_total, "Pagos en otra moneda",
            "no_verificable", "rep", "dato_faltante",
            "Hay pagos en una moneda distinta a la de la factura; no se suman importes sin conversión.",
            evidencia,
        )
    pagado_c = sum(_centavos(d["imp_pagado"]) for d in filas)
    pagado = _fmt_dinero(Decimal(pagado_c) / 100)
    total = _fmt_dinero(factura.get("total"))
    if pagado_c == total_c:
        return _hecho(
            "pagos_rep", etiqueta, f"Pagado con REP {total} {moneda}", f"Pagado con REP {pagado} {moneda}",
            "confirmado", "rep", None,
            "Los complementos de pago registrados suman exactamente el total de la factura.",
            evidencia,
        )
    if pagado_c < total_c:
        return _hecho(
            "pagos_rep", etiqueta, f"Pagado {pagado} de {total} {moneda}", f"Pagado con REP {pagado} {moneda}",
            "consistente", "rep", None,
            f"Pago parcial documentado con REP: saldo pendiente {_fmt_dinero(Decimal(total_c - pagado_c) / 100)} {moneda}. No es una contradicción.",
            evidencia,
        )
    return _hecho(
        "pagos_rep", etiqueta, afirmado_total, f"Pagado con REP {pagado} {moneda}",
        "contradicho", "rep", "emisor",
        f"Los complementos de pago suman {pagado} y exceden el total de la factura ({total} {moneda}).",
        evidencia,
    )


def _hecho_respaldo_bancario(con, factura) -> dict[str, Any] | None:
    tipo = str(factura.get("tipo") or "I").strip().upper()
    if tipo != "I":
        return None
    moneda = (factura.get("moneda") or "MXN").strip() or "MXN"
    total_c = _centavos(factura.get("total"))
    total = _fmt_dinero(factura.get("total"))
    etiqueta = "Respaldo bancario"
    afirmado = f"Total factura {total} {moneda}"
    es_ppd = str(factura.get("metodo_pago") or "").strip().upper() == "PPD"

    if not es_ppd:
        filas = con.execute(
            """
            SELECT c.origen, c.importe_objetivo, c.diferencia, c.conciliado_en,
                   m.fecha, m.importe, m.moneda, m.descripcion, m.referencia
              FROM conciliaciones_bancarias c
              JOIN movimientos_bancarios m ON m.id = c.movimiento_id
             WHERE c.tipo_objetivo = 'factura' AND c.objetivo_id = %s
             ORDER BY c.conciliado_en, m.fecha
            """,
            (str(factura["id"]),),
        ).fetchall()
        if not filas:
            return _hecho(
                "respaldo_bancario", etiqueta, afirmado, "Sin respaldo bancario conciliado",
                "no_verificable", None, "dato_faltante",
                "No hay un movimiento bancario conciliado que respalde esta factura; no se afirma que esté impaga.",
                [{"fuente": "copia_local", "valor": "0 movimientos conciliados", "referencia": "conciliaciones_bancarias"}],
            )
        aplicado_c = 0
        evidencia = []
        for f in filas:
            diferencia_c = _centavos(f["diferencia"])
            objetivo_c = _centavos(f["importe_objetivo"])
            aplicado_c += objetivo_c - diferencia_c
            evidencia.append(
                {
                    "fuente": "banco",
                    "valor": f"{_fmt_dinero(f['importe_objetivo'])} {moneda}",
                    "referencia": f"Movimiento {_fmt_fecha(f['fecha'])} {f['descripcion']} [{f['referencia']}] ({f['origen']})",
                    "diferencia": _fmt_dinero(Decimal(diferencia_c) / 100),
                    "aplicado": _fmt_dinero(Decimal(objetivo_c - diferencia_c) / 100),
                }
            )
        aplicado = Decimal(aplicado_c) / 100
        verdad = f"Respaldado en banco: {_fmt_dinero(aplicado)} {moneda}"
        if aplicado_c == total_c:
            return _hecho(
                "respaldo_bancario", etiqueta, afirmado, verdad,
                "confirmado", "banco", None,
                "El o los movimientos bancarios conciliados respaldan el total al centavo.",
                evidencia,
            )
        motivo = (
            f"El respaldo bancario cubre {_fmt_dinero(aplicado)} de {total} {moneda}; "
            f"diferencia {_fmt_dinero(Decimal(abs(total_c - aplicado_c)) / 100)}. "
            "Puede faltar otro movimiento o un complemento de pago."
            if aplicado_c < total_c
            else f"El respaldo bancario ({_fmt_dinero(aplicado)} {moneda}) excede el total de la factura ({total} {moneda})."
        )
        return _hecho(
            "respaldo_bancario", etiqueta, afirmado, verdad,
            "contradicho", "banco", "interno", motivo, evidencia,
        )

    # PPD: el pago se respalda a través de los REP que abonan a esta factura.
    filas = con.execute(
        """
        SELECT cp.uuid_rep, cp.monto_total, cp.moneda, cp.fecha_pago,
               c.id AS conciliacion_id, c.origen, c.diferencia, c.importe_objetivo,
               m.fecha AS mov_fecha, m.descripcion, m.referencia
          FROM complementos_pago cp
          LEFT JOIN LATERAL (
               SELECT id, origen, diferencia, importe_objetivo, movimiento_id
                 FROM conciliaciones_bancarias
                WHERE tipo_objetivo = 'rep' AND objetivo_id = cp.id
                ORDER BY conciliado_en DESC
                LIMIT 1
          ) c ON TRUE
          LEFT JOIN movimientos_bancarios m ON m.id = c.movimiento_id
         WHERE EXISTS (
               SELECT 1 FROM doctos_pago d
                WHERE d.complemento_id = cp.id AND d.uuid_factura = %s
         )
         ORDER BY cp.fecha_pago, cp.uuid_rep
        """,
        (str(factura["uuid_cfdi"]),),
    ).fetchall()
    if not filas:
        return _hecho(
            "respaldo_bancario", etiqueta, afirmado, "Sin REP que contrastar con el banco",
            "no_verificable", None, "dato_faltante",
            "Sin complementos de pago registrados no hay pago que contrastar con el banco.",
            [{"fuente": "copia_local", "valor": "0 REP", "referencia": "complementos_pago"}],
        )
    enlazados = [f for f in filas if f.get("conciliacion_id")]
    con_diferencia = [f for f in enlazados if _centavos(f["diferencia"]) != 0]
    sin_enlace = [f for f in filas if not f.get("conciliacion_id")]
    evidencia = []
    for f in filas:
        if not f.get("conciliacion_id"):
            respaldo = "sin respaldo bancario conciliado"
            mov = None
        elif _centavos(f["diferencia"]) != 0:
            respaldo = f"conciliado con diferencia {_fmt_dinero(f['diferencia'])}"
            mov = f"Movimiento {_fmt_fecha(f['mov_fecha'])} {f['descripcion']} [{f['referencia']}] ({f['origen']})"
        else:
            respaldo = "conciliado al centavo"
            mov = f"Movimiento {_fmt_fecha(f['mov_fecha'])} {f['descripcion']} [{f['referencia']}] ({f['origen']})"
        evidencia.append(
            {
                "fuente": "rep",
                "valor": f"{_fmt_dinero(f['monto_total'])} {str(f['moneda'] or '').strip()}",
                "referencia": f"REP {f['uuid_rep']} ({_fmt_fecha(f['fecha_pago'])})",
                "respaldo_bancario": respaldo,
                "movimiento": mov,
            }
        )
    if con_diferencia:
        primera = con_diferencia[0]
        moneda_rep = str(primera["moneda"] or moneda).strip() or moneda
        if len(con_diferencia) == 1:
            motivo = (
                f"El movimiento bancario no cubre el REP {primera['uuid_rep']}: "
                f"diferencia {_fmt_dinero(primera['diferencia'])} {moneda_rep}."
            )
        else:
            motivo = f"{len(con_diferencia)} complementos de pago tienen movimiento bancario conciliado con diferencia."
        return _hecho(
            "respaldo_bancario", etiqueta, afirmado, f"REP con diferencia bancaria: {len(con_diferencia)}/{len(filas)}",
            "contradicho", "banco", "interno", motivo, evidencia,
        )
    verdad = f"REP con respaldo bancario: {len(enlazados)}/{len(filas)}"
    if sin_enlace:
        return _hecho(
            "respaldo_bancario", etiqueta, afirmado, verdad,
            "no_verificable", "banco", "dato_faltante",
            f"{len(enlazados)} de {len(filas)} complementos de pago tienen respaldo bancario conciliado; faltan {len(sin_enlace)} por conciliar.",
            evidencia,
        )
    return _hecho(
        "respaldo_bancario", etiqueta, afirmado, verdad,
        "confirmado", "banco", None,
        "Todos los complementos de pago que abonan a esta factura están respaldados por movimientos bancarios al centavo.",
        evidencia,
    )


def _hecho_orden_compra(con, factura) -> dict[str, Any] | None:
    filas = con.execute(
        "SELECT folio, rfc_proveedor, monto, aprobada FROM cotizaciones WHERE uuid_factura = %s ORDER BY folio",
        (str(factura["uuid_cfdi"]),),
    ).fetchall()
    if not filas:
        return None
    moneda = (factura.get("moneda") or "MXN").strip() or "MXN"
    total_c = _centavos(factura.get("total"))
    evidencias = [
        {
            "fuente": "orden_compra",
            "valor": f"{_fmt_dinero(f['monto'])} MXN",
            "referencia": f"OC {f['folio']}",
            "aprobada": bool(f["aprobada"]),
        }
        for f in filas
    ]
    etiqueta = "Orden de compra"
    afirmado = f"Total factura {_fmt_dinero(factura.get('total'))} {moneda}"
    if moneda.upper() != "MXN":
        return _hecho(
            "orden_compra", etiqueta, afirmado, "OC sin moneda",
            "no_verificable", "orden_compra", "dato_faltante",
            "La orden de compra registrada no guarda moneda; no se compara contra una factura en moneda extranjera.",
            evidencias,
        )
    aprobadas = [f for f in filas if f["aprobada"]]
    for f in aprobadas:
        if _centavos(f["monto"]) == total_c:
            return _hecho(
                "orden_compra", etiqueta, afirmado, f"{_fmt_dinero(f['monto'])} MXN",
                "confirmado", "orden_compra", None,
                f"La orden de compra {f['folio']} aprobada coincide con el total de la factura al centavo.",
                evidencias,
            )
    if not aprobadas:
        return _hecho(
            "orden_compra", etiqueta, afirmado, "OC no aprobada",
            "contradicho", "orden_compra", "interno",
            f"La orden de compra {filas[0]['folio']} existe pero no está aprobada.",
            evidencias,
        )
    oc = aprobadas[0]
    diferencia_c = total_c - _centavos(oc["monto"])
    return _hecho(
        "orden_compra", etiqueta, afirmado, f"{_fmt_dinero(oc['monto'])} MXN",
        "contradicho", "orden_compra", "interno",
        f"El total de la factura ({_fmt_dinero(factura.get('total'))} MXN) no coincide con la orden de compra {oc['folio']} aprobada "
        f"({_fmt_dinero(oc['monto'])} MXN); diferencia {_fmt_dinero(Decimal(abs(diferencia_c)) / 100)} MXN.",
        evidencias,
    )


def construir_hechos(con, tenant_id, factura, empresa_rfc: str | None = None, ahora: datetime | None = None) -> list[dict[str, Any]]:
    """Arma los hechos verificables de una factura sin escribir en la base."""
    momento = _ahora(ahora)
    hechos: list[dict[str, Any]] = []
    datos, origen = localizar_xml(con, tenant_id, factura)
    if datos is None:
        hechos.append(
            _hecho(
                "huella_xml", "Huella del XML original", str(factura.get("xml_hash") or "sin huella"), "XML original no disponible",
                "no_verificable", None, "dato_faltante",
                "No se encontró el archivo XML original en el almacén de la empresa; no se puede contrastar la copia local contra la fuente.",
                [{"fuente": "copia_local", "valor": str(factura.get("xml_hash") or "sin huella"), "referencia": "facturas.xml_hash"}],
            )
        )
    else:
        hechos.extend(_hechos_xml(factura, datos, origen or {}, empresa_rfc))

    hechos.append(_hecho_estatus_sat(con, factura, momento))
    pagos = _hecho_pagos_rep(con, factura)
    if pagos is not None:
        hechos.append(pagos)
    respaldo = _hecho_respaldo_bancario(con, factura)
    if respaldo is not None:
        hechos.append(respaldo)
    oc = _hecho_orden_compra(con, factura)
    if oc is not None:
        hechos.append(oc)
    return hechos


# ---------------------------------------------------------------------------
# Persistencia, descartes y consulta
# ---------------------------------------------------------------------------

def _normalizar_uuid(valor: str) -> str:
    import uuid as _uuid

    try:
        return str(_uuid.UUID(str(valor or "").strip()))
    except (ValueError, AttributeError, TypeError) as error:
        raise ErrorVerdad("UUID de CFDI inválido.") from error


def _aplicar_descartes(con, factura_id: str, hechos: list[dict[str, Any]]) -> None:
    filas = con.execute(
        "SELECT id, clave, huella_contradiccion FROM verdad_descartes WHERE factura_id = %s AND activo = true",
        (factura_id,),
    ).fetchall()
    activos = {f["clave"]: f for f in filas}
    aplicados: set[str] = set()
    for hecho in hechos:
        if hecho["veredicto"] != "contradicho":
            continue
        descarte = activos.get(hecho["clave"])
        if descarte and descarte["huella_contradiccion"] == hecho["huella_contradiccion"]:
            hecho["veredicto"] = "descartado"
            aplicados.add(hecho["clave"])
    for clave, descarte in activos.items():
        if clave not in aplicados:
            # La evidencia cambió o ya no hay contradicción: el descarte vence.
            con.execute("UPDATE verdad_descartes SET activo = false WHERE id = %s", (str(descarte["id"]),))


def _guardar_expediente(con, tenant_id, factura, hechos: list[dict[str, Any]]) -> datetime:
    resumen = resumir_hechos(hechos)
    momento = datetime.now(timezone.utc)
    fila = con.execute(
        """
        INSERT INTO verdad_expedientes (
            tenant_id, factura_id, factura_uuid, veredicto, total_hechos, confirmados,
            consistentes, contradictorios, no_verificables, descartados, resumen, calculado_en
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        ON CONFLICT (tenant_id, factura_id) DO UPDATE SET
            factura_uuid = EXCLUDED.factura_uuid,
            veredicto = EXCLUDED.veredicto,
            total_hechos = EXCLUDED.total_hechos,
            confirmados = EXCLUDED.confirmados,
            consistentes = EXCLUDED.consistentes,
            contradictorios = EXCLUDED.contradictorios,
            no_verificables = EXCLUDED.no_verificables,
            descartados = EXCLUDED.descartados,
            resumen = EXCLUDED.resumen,
            calculado_en = EXCLUDED.calculado_en
        RETURNING calculado_en
        """,
        (
            str(tenant_id),
            str(factura["id"]),
            str(factura["uuid_cfdi"]),
            resumen["veredicto"],
            resumen["total_hechos"],
            resumen["confirmados"],
            resumen["consistentes"],
            resumen["contradictorios"],
            resumen["no_verificables"],
            resumen["descartados"],
            json.dumps({"contradicciones": [h["clave"] for h in hechos if h["veredicto"] == "contradicho"]}, ensure_ascii=False),
            momento,
        ),
    ).fetchone()
    claves: list[str] = []
    for hecho in hechos:
        claves.append(hecho["clave"])
        con.execute(
            """
            INSERT INTO verdad_hechos (
                tenant_id, factura_id, clave, etiqueta, valor_afirmado, valor_verdad, veredicto,
                autoridad, causante, motivo, evidencia, huella_contradiccion, actualizado_en
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
            ON CONFLICT (tenant_id, factura_id, clave) DO UPDATE SET
                etiqueta = EXCLUDED.etiqueta,
                valor_afirmado = EXCLUDED.valor_afirmado,
                valor_verdad = EXCLUDED.valor_verdad,
                veredicto = EXCLUDED.veredicto,
                autoridad = EXCLUDED.autoridad,
                causante = EXCLUDED.causante,
                motivo = EXCLUDED.motivo,
                evidencia = EXCLUDED.evidencia,
                huella_contradiccion = EXCLUDED.huella_contradiccion,
                actualizado_en = EXCLUDED.actualizado_en
            """,
            (
                str(tenant_id),
                str(factura["id"]),
                hecho["clave"],
                hecho["etiqueta"],
                hecho.get("valor_afirmado"),
                hecho.get("valor_verdad"),
                hecho["veredicto"],
                hecho.get("autoridad"),
                hecho.get("causante"),
                hecho.get("motivo") or "",
                json.dumps(_jsonable(hecho.get("evidencia") or []), ensure_ascii=False),
                hecho.get("huella_contradiccion"),
                momento,
            ),
        )
    con.execute(
        "DELETE FROM verdad_hechos WHERE factura_id = %s AND NOT (clave = ANY(%s))",
        (str(factura["id"]), claves),
    )
    return fila["calculado_en"]


def _hecho_publico(fila: dict[str, Any], descartes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    autoridad = fila.get("autoridad")
    hecho = {
        "clave": fila["clave"],
        "etiqueta": fila["etiqueta"],
        "valor_afirmado": fila.get("valor_afirmado"),
        "valor_verdad": fila.get("valor_verdad"),
        "veredicto": fila["veredicto"],
        "autoridad": autoridad,
        "autoridad_nombre": AUTORIDADES.get(autoridad, {}).get("nombre") if autoridad else None,
        "causante": fila.get("causante"),
        "motivo": fila.get("motivo") or "",
        "evidencia": fila.get("evidencia") or [],
        "huella_contradiccion": fila.get("huella_contradiccion"),
    }
    if fila["veredicto"] == "descartado":
        descarte = descartes.get(fila["clave"])
        if descarte and descarte.get("huella_contradiccion") == fila.get("huella_contradiccion"):
            hecho["descarte"] = {
                "motivo": descarte["motivo"],
                "descartado_por": str(descarte["descartado_por"]) if descarte.get("descartado_por") else None,
                "descartado_en": descarte["descartado_en"].isoformat() if descarte.get("descartado_en") else None,
            }
    return hecho


def _expediente_publico(con, tenant_id, factura_uuid: str) -> dict[str, Any] | None:
    exp = con.execute(
        "SELECT * FROM verdad_expedientes WHERE factura_id IN (SELECT id FROM facturas WHERE uuid_cfdi = %s)",
        (factura_uuid,),
    ).fetchone()
    if not exp:
        return None
    filas = con.execute(
        "SELECT * FROM verdad_hechos WHERE factura_id = %s ORDER BY id",
        (str(exp["factura_id"]),),
    ).fetchall()
    descartes = {
        f["clave"]: f
        for f in con.execute(
            "SELECT * FROM verdad_descartes WHERE factura_id = %s AND activo = true",
            (str(exp["factura_id"]),),
        ).fetchall()
    }
    return {
        "factura_id": str(exp["factura_id"]),
        "factura_uuid": exp["factura_uuid"],
        "veredicto": exp["veredicto"],
        "total_hechos": exp["total_hechos"],
        "confirmados": exp["confirmados"],
        "consistentes": exp["consistentes"],
        "contradictorios": exp["contradictorios"],
        "no_verificables": exp["no_verificables"],
        "descartados": exp["descartados"],
        "calculado_en": exp["calculado_en"].isoformat(),
        "hechos": [_hecho_publico(f, descartes) for f in filas],
    }


def verificar_factura(
    con,
    tenant_id,
    factura_uuid: str,
    *,
    ahora: datetime | None = None,
    persistir: bool = True,
) -> dict[str, Any]:
    """Recalcula el expediente de verdad de una factura y lo devuelve."""
    uuid_norm = _normalizar_uuid(factura_uuid)
    factura = con.execute("SELECT * FROM facturas WHERE uuid_cfdi = %s", (uuid_norm,)).fetchone()
    if not factura:
        raise NoEncontrada("Factura no encontrada en la empresa.")
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    empresa_rfc = empresa["rfc"] if empresa else None
    hechos = construir_hechos(con, tenant_id, factura, empresa_rfc=empresa_rfc, ahora=ahora)

    if not persistir:
        resumen = resumir_hechos(hechos)
        return {
            "factura_id": str(factura["id"]),
            "factura_uuid": factura["uuid_cfdi"],
            "veredicto": resumen["veredicto"],
            "total_hechos": resumen["total_hechos"],
            "confirmados": resumen["confirmados"],
            "consistentes": resumen["consistentes"],
            "contradictorios": resumen["contradictorios"],
            "no_verificables": resumen["no_verificables"],
            "descartados": resumen["descartados"],
            "calculado_en": None,
            "hechos": hechos,
        }

    _aplicar_descartes(con, str(factura["id"]), hechos)
    _guardar_expediente(con, tenant_id, factura, hechos)
    publico = _expediente_publico(con, tenant_id, uuid_norm)
    # ``hechos`` ya trae los descartes aplicados; se conserva la lectura de la
    # base para que el resultado sea exactamente lo que quedó persistido.
    return publico if publico is not None else {
        "factura_id": str(factura["id"]),
        "factura_uuid": uuid_norm,
        **resumir_hechos(hechos),
        "calculado_en": None,
        "hechos": hechos,
    }


def descartar_hecho(con, tenant_id, factura_uuid: str, clave: str, motivo: str, usuario_id) -> dict[str, Any]:
    """Marca una contradicción como falso positivo revisado, con motivo.

    El descarte se ata a la huella exacta de la contradicción observada. Si la
    evidencia cambia (otro valor, otra fuente, otra autoridad), el descarte
    deja de aplicar y la contradicción vuelve a estar abierta.
    """
    motivo_limpio = str(motivo or "").strip()
    if not 10 <= len(motivo_limpio) <= 500:
        raise ErrorVerdad("El motivo del descarte debe tener entre 10 y 500 caracteres.")
    clave = str(clave or "").strip()
    if not clave or len(clave) > 80:
        raise ErrorVerdad("La clave del hecho es inválida.")
    expediente = verificar_factura(con, tenant_id, factura_uuid)
    hecho = next((h for h in expediente["hechos"] if h["clave"] == clave), None)
    if hecho is None:
        raise NoEncontrada("Hecho no encontrado en el expediente de la factura.")
    if hecho["veredicto"] not in ("contradicho", "descartado"):
        raise NoDescartable(
            f"Solo se puede descartar una contradicción entre fuentes; el hecho '{clave}' está {hecho['veredicto']}."
        )
    if not hecho.get("huella_contradiccion"):
        raise NoDescartable("El hecho no tiene una contradicción vigente que descartar.")
    con.execute(
        """
        INSERT INTO verdad_descartes (
            tenant_id, factura_id, clave, huella_contradiccion, valor_afirmado,
            valor_verdad, motivo, activo, descartado_por, descartado_en
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, true, %s, now())
        ON CONFLICT (tenant_id, factura_id, clave) DO UPDATE SET
            huella_contradiccion = EXCLUDED.huella_contradiccion,
            valor_afirmado = EXCLUDED.valor_afirmado,
            valor_verdad = EXCLUDED.valor_verdad,
            motivo = EXCLUDED.motivo,
            activo = true,
            descartado_por = EXCLUDED.descartado_por,
            descartado_en = now()
        """,
        (
            str(tenant_id),
            expediente["factura_id"],
            clave,
            hecho["huella_contradiccion"],
            hecho.get("valor_afirmado"),
            hecho.get("valor_verdad"),
            motivo_limpio,
            str(usuario_id) if usuario_id else None,
        ),
    )
    return verificar_factura(con, tenant_id, factura_uuid)


def reabrir_hecho(con, tenant_id, factura_uuid: str, clave: str) -> dict[str, Any]:
    """Quita el descarte activo de un hecho y vuelve a verificar la factura."""
    uuid_norm = _normalizar_uuid(factura_uuid)
    factura = con.execute("SELECT id FROM facturas WHERE uuid_cfdi = %s", (uuid_norm,)).fetchone()
    if not factura:
        raise NoEncontrada("Factura no encontrada en la empresa.")
    fila = con.execute(
        """
        UPDATE verdad_descartes
           SET activo = false
         WHERE factura_id = %s AND clave = %s AND activo = true
        RETURNING id
        """,
        (str(factura["id"]), str(clave or "").strip()),
    ).fetchone()
    if not fila:
        raise NoEncontrada("No hay un descarte activo para ese hecho.")
    return verificar_factura(con, tenant_id, uuid_norm)


def verificar_periodo(con, tenant_id, anio: int, mes: int) -> dict[str, Any]:
    """Verifica todas las facturas del mes y devuelve el resumen persistido."""
    desde, hasta = _intervalo_mes(anio, mes)
    filas = con.execute(
        "SELECT uuid_cfdi FROM facturas WHERE fecha >= %s AND fecha <= %s ORDER BY fecha, uuid_cfdi",
        (desde, hasta),
    ).fetchall()
    for fila in filas:
        verificar_factura(con, tenant_id, fila["uuid_cfdi"])
    return resumen_periodo(con, tenant_id, anio, mes)


def resumen_periodo(con, tenant_id, anio: int, mes: int) -> dict[str, Any]:
    """Resume el estado de verdad de las facturas de un mes con lo persistido."""
    desde, hasta = _intervalo_mes(anio, mes)
    facturas = con.execute(
        """
        SELECT f.uuid_cfdi, e.veredicto, e.total_hechos, e.confirmados, e.consistentes,
               e.contradictorios, e.no_verificables, e.descartados, e.calculado_en
          FROM facturas f
          LEFT JOIN verdad_expedientes e ON e.factura_id = f.id
         WHERE f.fecha >= %s AND f.fecha <= %s
         ORDER BY f.fecha, f.uuid_cfdi
        """,
        (desde, hasta),
    ).fetchall()
    veredictos = {"verificado": 0, "parcial": 0, "con_contradicciones": 0, "no_verificable": 0, "sin_verificar": 0}
    hechos = {"total": 0, "confirmados": 0, "consistentes": 0, "contradictorios": 0, "no_verificables": 0, "descartados": 0}
    sin_verificar: list[str] = []
    for f in facturas:
        veredicto = f["veredicto"] or "sin_verificar"
        veredictos[veredicto if veredicto in veredictos else "sin_verificar"] += 1
        if not f["veredicto"]:
            sin_verificar.append(f["uuid_cfdi"])
            continue
        hechos["total"] += int(f["total_hechos"] or 0)
        hechos["confirmados"] += int(f["confirmados"] or 0)
        hechos["consistentes"] += int(f["consistentes"] or 0)
        hechos["contradictorios"] += int(f["contradictorios"] or 0)
        hechos["no_verificables"] += int(f["no_verificables"] or 0)
        hechos["descartados"] += int(f["descartados"] or 0)

    filas = con.execute(
        """
        SELECT f.uuid_cfdi, h.clave, h.etiqueta, h.valor_afirmado, h.valor_verdad, h.veredicto,
               h.autoridad, h.causante, h.motivo, d.motivo AS descarte_motivo,
               d.descartado_en, d.descartado_por
          FROM verdad_hechos h
          JOIN facturas f ON f.id = h.factura_id
          LEFT JOIN verdad_descartes d
                 ON d.factura_id = h.factura_id AND d.clave = h.clave AND d.activo = true
                AND d.huella_contradiccion = h.huella_contradiccion
         WHERE f.fecha >= %s AND f.fecha <= %s
           AND h.veredicto IN ('contradicho', 'descartado', 'no_verificable')
         ORDER BY f.fecha, f.uuid_cfdi, h.id
        """,
        (desde, hasta),
    ).fetchall()
    contradicciones: list[dict[str, Any]] = []
    falsos_positivos: list[dict[str, Any]] = []
    faltantes: dict[str, int] = {}
    for h in filas:
        if h["veredicto"] == "contradicho":
            contradicciones.append(
                {
                    "factura_uuid": h["uuid_cfdi"], "clave": h["clave"], "etiqueta": h["etiqueta"],
                    "valor_afirmado": h["valor_afirmado"], "valor_verdad": h["valor_verdad"],
                    "autoridad": h["autoridad"], "causante": h["causante"], "motivo": h["motivo"],
                }
            )
        elif h["veredicto"] == "descartado":
            falsos_positivos.append(
                {
                    "factura_uuid": h["uuid_cfdi"], "clave": h["clave"], "etiqueta": h["etiqueta"],
                    "valor_afirmado": h["valor_afirmado"], "valor_verdad": h["valor_verdad"],
                    "motivo_descarte": h["descarte_motivo"],
                    "descartado_en": h["descartado_en"].isoformat() if h["descartado_en"] else None,
                }
            )
        else:
            faltantes[h["clave"]] = faltantes.get(h["clave"], 0) + 1
    return {
        "periodo": {"anio": anio, "mes": mes, "desde": desde.isoformat(), "hasta": hasta.isoformat()},
        "facturas": len(facturas),
        "veredictos": veredictos,
        "hechos": hechos,
        "contradicciones": contradicciones,
        "falsos_positivos": falsos_positivos,
        "faltantes_por_clave": faltantes,
        "sin_verificar": sin_verificar,
    }


def verificar_importacion(dsn: str, tenant_id, importacion_id) -> int:
    """Verifica las facturas creadas por una importación (hook del worker)."""
    if not importacion_id:
        return 0
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        filas = con.execute(
            """
            SELECT DISTINCT f.uuid_cfdi
              FROM facturas f
              JOIN importacion_archivos ia ON ia.uuid_cfdi = f.uuid_cfdi
             WHERE ia.importacion_id = %s
            """,
            (str(importacion_id),),
        ).fetchall()
        verificadas = 0
        for fila in filas:
            try:
                verificar_factura(con, tenant_id, fila["uuid_cfdi"])
                verificadas += 1
            except NoEncontrada:
                continue
        return verificadas


def refrescar_objetivo(con, tenant_id, tipo_objetivo: str, objetivo_uuid: str) -> int:
    """Recalcula los expedientes de las facturas afectadas por un pago o su estatus.

    ``tipo_objetivo`` es ``factura``, ``rep`` o ``estatus`` (en este último
    ``objetivo_uuid`` es el UUID del CFDI).
    """
    objetivo = str(objetivo_uuid or "").strip().lower()
    if not objetivo:
        return 0
    uuids: list[str] = []
    if tipo_objetivo in ("factura", "estatus"):
        uuids = [objetivo]
    elif tipo_objetivo == "rep":
        filas = con.execute(
            """
            SELECT DISTINCT d.uuid_factura
              FROM doctos_pago d
              JOIN complementos_pago cp ON cp.id = d.complemento_id
             WHERE cp.uuid_rep = %s
            """,
            (objetivo,),
        ).fetchall()
        uuids = [f["uuid_factura"] for f in filas]
    actualizadas = 0
    for uuid_cfdi in uuids:
        try:
            verificar_factura(con, tenant_id, uuid_cfdi)
            actualizadas += 1
        except NoEncontrada:
            continue
        except ErrorVerdad:
            continue
    return actualizadas
