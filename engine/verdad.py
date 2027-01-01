"""Fuente de verdad y evidencia por factura.

No existe una verdad «absoluta» creada por el sistema: existe una jerarquía de
fuentes que manda sobre cada hecho y evidencia que se puede volver a leer.
Para cada factura este módulo contrasta lo que afirma la copia local contra:

- el **estatus del SAT** (última consulta registrada en ``sat_estatus_cfdi``);
- la **verificación criptográfica** de sellos (``sellos.py``): certificado y
  sello del emisor, sello del SAT/PAC y cadena de confianza;
- el **XML original timbrado** guardado en el almacén (huella SHA-256 y campos);
- el **recálculo aritmético** determinista desde los conceptos;
- el **esquema oficial del SAT** (XSD) cuando está disponible;
- los **complementos de pago (REP)** timbrados y la **conciliación bancaria**;
- la **orden de compra** registrada, si existe;
- el **libro de IVA** y las **pólizas contables** del mes de la factura.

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
import sellos

# Jerarquía de fuentes: mayor rango manda cuando dos fuentes discrepan sobre el
# mismo hecho. La copia local es solo una afirmación derivada, nunca autoridad.
AUTORIDADES: dict[str, dict[str, Any]] = {
    "sat_estatus": {"nombre": "SAT, consulta de estatus", "rango": 100},
    "ocsp": {"nombre": "OCSP, revocación del certificado emisor", "rango": 85},
    "criptografia": {"nombre": "Verificación criptográfica de sellos (RSA-SHA256)", "rango": 95},
    "xml_original": {"nombre": "XML original timbrado", "rango": 90},
    "recalculo": {"nombre": "Recálculo aritmético desde conceptos", "rango": 80},
    "rep": {"nombre": "Complemento de pago (REP) timbrado", "rango": 70},
    "banco": {"nombre": "Estado de cuenta bancario conciliado", "rango": 70},
    "orden_compra": {"nombre": "Orden de compra registrada", "rango": 60},
    "iva_libro": {"nombre": "Libro de IVA del mes", "rango": 50},
    "contabilidad": {"nombre": "Pólizas contables del mes", "rango": 45},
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
    elif conteo["confirmado"] > 0 and conteo["no_verificable"] == 0 and conteo["consistente"] == 0:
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

def localizar_xml(
    con, tenant_id, factura: dict[str, Any] | Any, *, exigir_almacen: bool = True
) -> tuple[bytes | None, dict[str, Any] | None]:
    """Busca el XML original de la factura en el almacén por huella o UUID.

    Revisa todos los envíos del mismo archivo: si uno se perdió y se volvió a
    subir, usa el que sí está. Sin XML devuelve ``(None, {"falta": ...})`` si hay
    constancia de que existió, y ``(None, None)`` si no la hay.

    Si el almacén no responde y ninguna copia íntegra se pudo leer, no se sabe si
    el original falta: lanza ``ErrorAlmacen``. Con ``exigir_almacen=False`` lo
    anota como ``{"falta": "sin_respuesta"}`` para quien sólo refresca de paso.
    """
    filas = []
    if factura.get("xml_hash"):
        filas = con.execute(
            """
            SELECT id, parametros, sha256, origen, estado
              FROM trabajos
             WHERE tipo = 'importacion'
               AND estado IN ('pendiente', 'procesando', 'terminado')
               AND sha256 = %s
             ORDER BY creado_en ASC, id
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
             ORDER BY creado_en ASC, id
            """,
            (str(factura.get("uuid_cfdi") or "").strip().lower(),),
        ).fetchall()
    alterado = None
    falta = None
    sin_respuesta: tuple[almacen.ErrorAlmacen, dict[str, Any]] | None = None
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
        nombre = parametros.get("nombre_original")
        try:
            datos = almacen.leer(str(ruta))
        except FileNotFoundError:
            falta = falta or {"falta": "ausente", "archivo": nombre, "trabajo_id": str(fila["id"])}
            continue
        except almacen.ErrorAlmacen as error:
            sin_respuesta = sin_respuesta or (
                error, {"falta": "sin_respuesta", "archivo": nombre, "trabajo_id": str(fila["id"])}
            )
            continue
        except (ValueError, OSError):
            falta = falta or {"falta": "ilegible", "archivo": nombre, "trabajo_id": str(fila["id"])}
            continue
        origen = {
            "trabajo_id": str(fila["id"]),
            "origen": fila.get("origen"),
            "sha256": fila.get("sha256"),
            "archivo": nombre,
        }
        if not fila.get("sha256") or almacen.huella(datos) == fila["sha256"]:
            return datos, origen
        # Un archivo cambiado sólo se usa si no hay otro íntegro; la comparación
        # de huellas lo señala después.
        alterado = alterado or (datos, origen)
    if sin_respuesta and exigir_almacen:
        raise sin_respuesta[0]
    if alterado:
        return alterado
    if sin_respuesta:
        return None, sin_respuesta[1]
    return None, falta


def _motivo_sin_xml(falta: dict[str, Any] | None) -> str:
    cierre = "no se puede contrastar la copia local contra la fuente."
    if not falta:
        return (
            "No se encontró el archivo XML original en el almacén de la empresa ni registro de que se "
            f"haya recibido suelto; {cierre}"
        )
    nombre = f" «{falta['archivo']}»" if falta.get("archivo") else ""
    if falta["falta"] == "ilegible":
        return f"El archivo XML original{nombre} se recibió, pero el almacén no lo pudo leer; {cierre}"
    if falta["falta"] == "sin_respuesta":
        return (
            f"El almacén de archivos originales no respondió al buscar el XML original{nombre}. El archivo no se da "
            f"por perdido: vuelve a verificar la factura en unos minutos; mientras tanto {cierre}"
        )
    return (
        f"No se encontró el archivo XML original{nombre}: se recibió, pero ya no está en el almacén. "
        f"Vuelve a subir el mismo archivo; mientras tanto {cierre}"
    )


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

    # 5) Verificación criptográfica: certificado y sello del emisor, sello del
    #    timbre y cadena de confianza hasta las autoridades del SAT.
    for hallazgo in sellos.verificar_sellos(datos):
        hechos.append(
            _hecho(
                hallazgo["clave"], hallazgo["etiqueta"], hallazgo.get("valor_afirmado"),
                hallazgo.get("valor_verdad"), hallazgo["veredicto"], "criptografia",
                hallazgo.get("causante"), hallazgo.get("motivo") or "", hallazgo.get("evidencia") or [],
            )
        )
    return hechos


def _ocsp_habilitado() -> bool:
    return os.environ.get("AUDITORIA_OCSP", "").strip().lower() in ("1", "true", "si", "sí", "yes", "on")


def _hecho_revocacion(factura, datos: bytes, ahora: datetime) -> dict[str, Any] | None:
    """Revocación del certificado del emisor por OCSP (solo si AUDITORIA_OCSP está activo)."""
    if not _ocsp_habilitado():
        return None
    import ocsp
    from lxml import etree

    clave = "revocacion_certificado"
    etiqueta = "Revocación del certificado del emisor (OCSP)"
    evidencia_local = [
        {"fuente": "copia_local", "valor": str(factura.get("uuid_cfdi") or ""), "referencia": "facturas.uuid_cfdi"}
    ]
    try:
        raiz = etree.fromstring(datos, parser=etree.XMLParser(resolve_entities=False, no_network=True))
        cert = sellos.cargar_certificado_base64(str(raiz.get("Certificado") or ""))
    except Exception:  # noqa: BLE001
        cert = None
    if cert is None:
        return _hecho(
            clave, etiqueta, "Certificado del emisor", "Sin certificado legible", "no_verificable", "ocsp", "dato_faltante",
            "El comprobante no trae un certificado del emisor legible; no se puede consultar su revocación por OCSP.",
            evidencia_local,
        )
    resultado = ocsp.consultar_revocacion(cert, ahora=ahora)
    evidencia = [{"fuente": "ocsp", "valor": resultado, "referencia": "Respuesta OCSP del certificado del emisor"}]
    estado = resultado.get("estado")
    if estado == "vigente":
        return _hecho(
            clave, etiqueta, "Certificado del emisor",
            f"Vigente según OCSP (consultado {resultado.get('producido_en') or 'sin fecha'})",
            "confirmado", "ocsp", None,
            "El respondedor OCSP confirma que el certificado del emisor no está revocado a la fecha de la consulta.",
            evidencia,
        )
    if estado == "revocado":
        return _hecho(
            clave, etiqueta, "Certificado del emisor",
            f"Revocado según OCSP ({resultado.get('revocado_en') or 'sin fecha'})",
            "contradicho", "ocsp", "emisor",
            f"El respondedor OCSP informa que el certificado del emisor fue revocado "
            f"({resultado.get('motivo_revocacion') or 'sin motivo'}, {resultado.get('revocado_en') or 'sin fecha'}).",
            evidencia,
        )
    motivo = resultado.get("motivo") or (
        "El respondedor OCSP no conoce el estado de este certificado."
        if estado == "desconocido"
        else "No se pudo verificar la revocación del certificado por OCSP."
    )
    return _hecho(
        clave, etiqueta, "Certificado del emisor", "Sin confirmación OCSP", "no_verificable", "ocsp", "dato_faltante",
        motivo, evidencia,
    )


def _hecho_estatus_sat(con, factura, ahora: datetime) -> dict[str, Any]:
    local = str(factura.get("estatus_sat") or "").strip()
    fila = con.execute(
        """
        SELECT estado, codigo, mensaje, consultado_en
          FROM sat_estatus_cfdi
         WHERE lower(uuid_cfdi) = lower(%s)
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


def _del_cache(cache: dict | None, clave, fabricar):
    if cache is None:
        return fabricar()
    if clave not in cache:
        cache[clave] = fabricar()
    return cache[clave]


def _sin_cruce(clave: str, etiqueta: str, motivo: str, evidencia: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return _hecho(
        clave, etiqueta, "Factura contrastada con el registro del mes", "Sin dato suficiente para afirmar o contradecir",
        "no_verificable", None, "dato_faltante", motivo[:600],
        evidencia or [{"fuente": "copia_local", "valor": "sin registro contrastable", "referencia": "factura"}],
    )


def _comparar_mes_iva(
    etiqueta: str,
    bloque: str,
    suma_base_c: int,
    suma_iva_c: int,
    base_decl_c: int,
    iva_decl_c: int,
    filas: list[dict[str, Any]],
    evidencia_xml: dict[str, Any],
    referencia: str,
    moneda: str,
) -> dict[str, Any]:
    evidencia = [
        {
            "fuente": "iva_libro",
            "valor": f"Base {_fmt_dinero(Decimal(suma_base_c) / 100)} e IVA {_fmt_dinero(Decimal(suma_iva_c) / 100)} ({len(filas)} fila(s))",
            "referencia": referencia,
        },
        evidencia_xml,
    ]
    afirmado = f"Libro de IVA ({bloque}): base {_fmt_dinero(Decimal(suma_base_c) / 100)} e IVA {_fmt_dinero(Decimal(suma_iva_c) / 100)}"
    verdad = f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})"
    if suma_iva_c == iva_decl_c and suma_base_c == base_decl_c:
        return _hecho(
            "iva_libro", etiqueta, afirmado, verdad, "confirmado", "iva_libro", None,
            f"El libro de IVA ({bloque}) del mes registra la misma base e IVA que declara el XML.", evidencia,
        )
    diferencia_iva = suma_iva_c - iva_decl_c
    diferencia_base = suma_base_c - base_decl_c
    return _hecho(
        "iva_libro", etiqueta, afirmado, verdad, "contradicho", "xml_original", "sistema",
        f"El libro de IVA ({bloque}) del mes registra base {_fmt_dinero(Decimal(suma_base_c) / 100)} e IVA {_fmt_dinero(Decimal(suma_iva_c) / 100)}; "
        f"el XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda}). "
        f"Diferencia de base {_fmt_dinero(Decimal(diferencia_base) / 100)} y de IVA {_fmt_dinero(Decimal(diferencia_iva) / 100)}.",
        evidencia,
    )


AVISOS_IVA_CONSISTENTE = {
    "pue_pago_otro_mes", "pue_pago_no_verificable", "pue_sin_cobro_confirmado",
    "pue_sin_pago_conciliado", "pue_pago_parcial", "pue_cobro_excede_total",
    "pue_pago_excede_total", "tasa_8_sin_comprobar", "pago_efectivo",
    "pago_no_bancario", "cobro_anterior_a_factura",
}


def _con_aviso_pue(resultado: dict[str, Any], libro: dict, uuid: str) -> dict[str, Any]:
    """Si el libro tiene un aviso visible de la factura, no la confirma.

    Los importes pueden coincidir con el XML, pero hay un aviso (otro mes,
    pago parcial, sin estado de cuenta, efectivo, tasa 8% u otro control):
    el hecho queda consistente con el aviso visible, no confirmado.
    """
    aviso = next(
        (
            a for a in libro.get("avisos", [])
            if a.get("factura_uuid") == uuid and a.get("tipo") in AVISOS_IVA_CONSISTENTE
        ),
        None,
    )
    if aviso is None or resultado.get("veredicto") != "confirmado":
        return resultado
    resultado["veredicto"] = "consistente"
    cierre = "El libro coincide en importes pero hay un aviso visible para revisión del fiscalista."
    if aviso.get("tipo") == "pue_pago_otro_mes":
        cierre = "El libro coincide en importes pero el pago es de otro mes (periodo distinto); se acredita en el mes del pago."
    elif aviso.get("tipo") in ("pue_sin_cobro_confirmado", "pue_sin_pago_conciliado"):
        cierre = "El libro coincide en importes pero el cobro o pago no se pudo comprobar contra banco."
    elif aviso.get("tipo") in ("pue_pago_parcial", "pue_cobro_excede_total", "pue_pago_excede_total"):
        cierre = "El libro registra un pago parcial o excedido y lo deja visible para revisión."
    resultado["motivo"] = (
        f"{resultado.get('motivo') or ''} Aviso del libro: {aviso.get('mensaje')} {cierre}"
    ).strip()
    resultado["evidencia"] = [
        *resultado.get("evidencia", []),
        {
            "fuente": "iva_libro" if aviso.get("tipo") == "tasa_8_sin_comprobar" else "banco",
            "valor": f"Movimiento o aviso del {aviso.get('fecha_pago') or aviso.get('fecha_corte') or aviso.get('fecha_factura')}",
            "referencia": aviso.get("mensaje"),
        },
    ]
    return resultado


def _hecho_iva_libro(con, tenant_id, factura, factura_xml, empresa_rfc: str | None, cache: dict | None = None) -> dict[str, Any] | None:
    """Contrasta el IVA de la factura con el libro de IVA del mes donde se registra."""
    import iva as modulo_iva

    etiqueta = "Libro de IVA del mes"
    uuid = str(factura["uuid_cfdi"])
    tipo = str(getattr(factura_xml, "tipo", "I") or "I").strip().upper()
    if tipo not in ("I", "E"):
        return None
    if not empresa_rfc:
        return _sin_cruce("iva_libro", etiqueta, "No se conoce el RFC de la empresa; no se puede consultar el libro de IVA.")
    rfc_empresa = str(empresa_rfc).strip().upper()
    rfc_emisor = str(getattr(factura_xml, "rfc_emisor", "") or "").strip().upper()
    rfc_receptor = str(getattr(factura_xml, "rfc_receptor", "") or "").strip().upper()
    es_emitida = rfc_emisor == rfc_empresa
    es_recibida = rfc_receptor == rfc_empresa
    if not (es_emitida or es_recibida):
        return _sin_cruce(
            "iva_libro", etiqueta,
            "La empresa no es emisora ni receptora del comprobante según el XML; el libro de IVA no lo incluye.",
        )
    if str(factura.get("estatus_sat") or "").strip().lower() == "cancelada":
        return _sin_cruce("iva_libro", etiqueta, "La factura está marcada como cancelada; el libro de IVA la excluye por diseño.")
    fecha = getattr(factura_xml, "fecha", None)
    if fecha is None:
        return _sin_cruce("iva_libro", etiqueta, "El XML no tiene una fecha de emisión legible para ubicar la factura en el libro de IVA.")
    anio, mes = fecha.year, fecha.month
    signo = 1 if tipo == "I" else -1
    base_decl_c = signo * _centavos(_dec(factura_xml.sub_total) - _dec(factura_xml.descuento))
    iva_decl_c = signo * _centavos(factura_xml.iva_trasladado)
    moneda = str(getattr(factura_xml, "moneda", "MXN") or "MXN").strip().upper()
    metodo = str(getattr(factura_xml, "metodo_pago", "") or "").strip().upper()
    evidencia_xml = {
        "fuente": "xml_original",
        "valor": f"Base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
        "referencia": f"CFDI {uuid} ({tipo}, {metodo or 'sin método'})",
    }
    try:
        libro = _del_cache(cache, ("iva", anio, mes), lambda: modulo_iva.libro_iva(con, tenant_id, anio, mes))
    except Exception as error:  # noqa: BLE001 - un cruce que no se puede calcular no acusa
        return _sin_cruce(
            "iva_libro", etiqueta,
            f"No se pudo calcular el libro de IVA de {mes:02d}/{anio}: {type(error).__name__}: {error}"[:500],
            [evidencia_xml],
        )
    excluida = next((e for e in libro.get("excluidas", []) if e.get("factura_uuid") == uuid), None)
    if excluida:
        return _sin_cruce(
            "iva_libro", etiqueta,
            f"El libro de IVA del mes excluye la factura: {excluida.get('motivo') or 'sin motivo'}. No es una contradicción: es el alcance del libro.",
            [evidencia_xml],
        )

    # Emitidas: IVA causado del mes (al cobro) o pendiente de causar.
    if es_emitida:
        notas_emitidas = [
            n for n in libro.get("notas_ppd_aplicadas", []) or []
            if isinstance(n, dict) and n.get("uuid_relacionado") == uuid
        ]
        notas_base_c = sum(_centavos(n.get("base_absorbido") or "0") for n in notas_emitidas)
        notas_iva_c = sum(_centavos(n.get("iva_absorbido") or "0") for n in notas_emitidas)
        base_cmp_c = base_decl_c - signo * notas_base_c
        iva_cmp_c = iva_decl_c - signo * notas_iva_c
        filas = [f for f in libro["causado"]["filas"] if f.get("factura_uuid") == uuid]
        suma_base_c = sum(_centavos(f["base"]) for f in filas)
        suma_iva_c = sum(_centavos(f["iva"]) for f in filas)
        if not filas:
            reclas = next(
                (
                    r for r in (libro.get("reclasificados") or {}).get("causado", []) or []
                    if isinstance(r, dict) and r.get("factura_uuid") == uuid
                    and r.get("direccion") == "sale" and r.get("periodo_causado")
                ),
                None,
            )
            if reclas:
                try:
                    anio_d, mes_d = (int(p) for p in str(reclas["periodo_causado"]).split("-", 1))
                except (TypeError, ValueError):
                    anio_d, mes_d = 0, 0
                if 2000 <= anio_d <= 2100 and 1 <= mes_d <= 12:
                    try:
                        lib_dest = _del_cache(
                            cache, ("iva", anio_d, mes_d),
                            lambda a=anio_d, m=mes_d: modulo_iva.libro_iva(con, tenant_id, a, m),
                        )
                    except Exception as error:  # noqa: BLE001
                        return _sin_cruce(
                            "iva_libro", etiqueta,
                            f"No se pudo calcular el libro de IVA de {mes_d:02d}/{anio_d} para la PUE cobrada en otro mes: "
                            f"{type(error).__name__}: {error}"[:500],
                            [evidencia_xml],
                        )
                    filas_dest = [
                        f for f in lib_dest["causado"]["filas"] if f.get("factura_uuid") == uuid
                    ]
                    if filas_dest:
                        suma_base_d = sum(_centavos(f["base"]) for f in filas_dest)
                        suma_iva_d = sum(_centavos(f["iva"]) for f in filas_dest)
                        return _comparar_mes_iva(
                            etiqueta, "causado", suma_base_d, suma_iva_d, base_decl_c, iva_decl_c,
                            filas_dest, evidencia_xml,
                            f"Libro de IVA causado {mes_d:02d}/{anio_d} (PUE cobrada en banco en otro mes)",
                            moneda,
                        )
            pendiente_causar = next(
                (
                    p for p in libro.get("pendiente_causar", []) or []
                    if isinstance(p, dict) and p.get("factura_uuid") == uuid
                ),
                None,
            )
            if pendiente_causar is not None:
                p_base_c = _centavos(pendiente_causar.get("base_total"))
                p_iva_c = _centavos(pendiente_causar.get("iva_total"))
                if p_base_c is not None and p_iva_c is not None and (
                    p_base_c != base_decl_c or p_iva_c != iva_decl_c
                ):
                    return _comparar_mes_iva(
                        etiqueta, "causado pendiente", p_base_c, p_iva_c, base_decl_c, iva_decl_c,
                        [], evidencia_xml, f"Libro de IVA causado {mes:02d}/{anio} (pendiente de causar)", moneda,
                    )
                evidencia_pend = [
                    evidencia_xml,
                    {
                        "fuente": "iva_libro",
                        "valor": f"Pendiente de causar: IVA {pendiente_causar.get('iva_pendiente')}",
                        "referencia": f"Libro de IVA causado {mes:02d}/{anio}",
                    },
                ]
                return _hecho(
                    "iva_libro", etiqueta,
                    f"IVA pendiente de causar: {pendiente_causar.get('iva_pendiente')}",
                    f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                    "consistente", "iva_libro", None,
                    f"La venta a crédito (PPD) o la PUE sin cobro conciliado tiene el IVA de "
                    f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} pendiente de causar al cobro; no se registra todavía en el causado del mes. "
                    "No es una contradicción.",
                    evidencia_pend,
                )
            return _hecho(
                "iva_libro", etiqueta, "Sin movimientos en el libro de IVA causado",
                f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                "contradicho", "xml_original", "sistema",
                f"El libro de IVA causado de {mes:02d}/{anio} no registra esta factura emitida ni su pendiente de causar; el XML declara base "
                f"{_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda}).",
                [evidencia_xml, {"fuente": "iva_libro", "valor": "0 filas", "referencia": f"Libro de IVA causado {mes:02d}/{anio}"}],
            )
        return _con_aviso_pue(
            _comparar_mes_iva(
                etiqueta, "causado", suma_base_c, suma_iva_c, base_cmp_c, iva_cmp_c, filas,
                evidencia_xml, f"Libro de IVA causado {mes:02d}/{anio}", moneda,
            ),
            libro,
            uuid,
        )

    # Recibidas PUE y notas de crédito: IVA acreditable o no acreditable del mes de la factura.
    if tipo == "E" or metodo == "PUE":
        if tipo == "E":
            nota_aplicada = next(
                (
                    n for n in libro.get("notas_ppd_aplicadas", []) or []
                    if isinstance(n, dict) and n.get("factura_uuid") == uuid
                ),
                None,
            )
            if nota_aplicada is not None:
                return _hecho(
                    "iva_libro", etiqueta,
                    "Nota de crédito aplicada al saldo de la PPD relacionada",
                    f"XML declara IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                    "consistente", "iva_libro", None,
                    "La nota de crédito se aplica al saldo de la PPD relacionada del mismo mes antes del pago; "
                    "reduce el IVA pendiente por acreditar y no se resta otra vez como fila independiente.",
                    [evidencia_xml],
                )
        notas_pue = [
            n for n in libro.get("notas_ppd_aplicadas", []) or []
            if isinstance(n, dict) and n.get("uuid_relacionado") == uuid
        ]
        notas_base_c = sum(_centavos(n.get("base_absorbido") or "0") for n in notas_pue)
        notas_iva_c = sum(_centavos(n.get("iva_absorbido") or "0") for n in notas_pue)
        base_cmp_c = base_decl_c - signo * notas_base_c
        iva_cmp_c = iva_decl_c - signo * notas_iva_c
        filas = [
            f for f in libro["acreditable"]["filas"] + libro["no_acreditable"]["filas"]
            if f.get("factura_uuid") == uuid
        ]
        suma_base_c = sum(_centavos(f["base"]) for f in filas)
        suma_iva_c = sum(_centavos(f["iva"]) for f in filas)
        pendiente_pue = next(
            (
                p for p in libro.get("pendiente_pue", []) or []
                if isinstance(p, dict) and p.get("factura_uuid") == uuid
            ),
            None,
        )
        if not filas:
            if pendiente_pue is not None:
                p_base_c = _centavos(pendiente_pue.get("base_total"))
                p_iva_c = _centavos(pendiente_pue.get("iva_total"))
                if p_base_c is not None and p_iva_c is not None and (
                    p_base_c != base_decl_c or p_iva_c != iva_decl_c
                ):
                    return _comparar_mes_iva(
                        etiqueta, "acreditable pendiente", p_base_c, p_iva_c, base_decl_c, iva_decl_c,
                        [], evidencia_xml, f"Libro de IVA acreditable {mes:02d}/{anio} (pendiente de pago)", moneda,
                    )
                aviso_pago = next(
                    (
                        a for a in libro.get("avisos", [])
                        if a.get("factura_uuid") == uuid and a.get("tipo") == "pue_pago_otro_mes"
                    ),
                    None,
                )
                evidencia = [
                    evidencia_xml,
                    {
                        "fuente": "iva_libro",
                        "valor": f"Pendiente de comprobar pago: IVA {pendiente_pue.get('iva_pendiente')}",
                        "referencia": f"Libro de IVA {mes:02d}/{anio}",
                    },
                ]
                if aviso_pago is not None:
                    evidencia.append({
                        "fuente": "banco",
                        "valor": f"Pago conciliado {aviso_pago.get('fecha_pago')}",
                        "referencia": aviso_pago.get("fecha_pago"),
                    })
                motivo_pend = (
                    f"Pago conciliado en otro mes (periodo distinto, {aviso_pago.get('fecha_pago')}): el IVA de "
                    f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} queda pendiente en el mes de la factura y se acredita en el mes del pago. "
                    "No es una contradicción y no se confirma el periodo."
                    if aviso_pago is not None else
                    f"Sin pago conciliado en banco para esta PUE recibida: el libro mantiene el IVA de "
                    f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} pendiente de comprobar pago. No es una contradicción."
                )
                return _hecho(
                    "iva_libro", etiqueta,
                    f"IVA pendiente de comprobar pago: {pendiente_pue.get('iva_pendiente')}",
                    f"XML declara IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                    "consistente", "iva_libro", None, motivo_pend, evidencia,
                )
            return _hecho(
                "iva_libro", etiqueta, "Sin movimientos en el libro de IVA acreditable",
                f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                "contradicho", "xml_original", "sistema",
                f"El libro de IVA de {mes:02d}/{anio} no registra esta factura recibida ({tipo}, {metodo or 'sin método'}); el XML declara IVA "
                f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda}).",
                [evidencia_xml, {"fuente": "iva_libro", "valor": "0 filas", "referencia": f"Libro de IVA acreditable {mes:02d}/{anio}"}],
            )
        if pendiente_pue is not None:
            p_base_c = _centavos(pendiente_pue.get("base_total"))
            p_iva_c = _centavos(pendiente_pue.get("iva_total"))
            if p_base_c is not None and p_iva_c is not None and (
                p_base_c != base_decl_c or p_iva_c != iva_decl_c
            ):
                return _comparar_mes_iva(
                    etiqueta, "acreditable pendiente", p_base_c, p_iva_c, base_decl_c, iva_decl_c,
                    [], evidencia_xml, f"Libro de IVA acreditable {mes:02d}/{anio} (pago parcial)", moneda,
                )
            pend_iva_c = _centavos(pendiente_pue.get("iva_pendiente"))
            if pend_iva_c is not None and suma_iva_c + pend_iva_c == iva_decl_c:
                return _hecho(
                    "iva_libro", etiqueta,
                    f"IVA registrado en el libro: {_fmt_dinero(Decimal(suma_iva_c) / 100)}",
                    f"XML declara IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                    "consistente", "iva_libro", None,
                    f"Pago parcial de PUE: el libro acredita {_fmt_dinero(Decimal(suma_iva_c) / 100)} de IVA en proporción a lo pagado y deja "
                    f"{_fmt_dinero(Decimal(pend_iva_c) / 100)} pendientes de pago. No es una contradicción.",
                    [
                        evidencia_xml,
                        {
                            "fuente": "iva_libro",
                            "valor": f"Acreditado {_fmt_dinero(Decimal(suma_iva_c) / 100)}; pendiente {pendiente_pue.get('iva_pendiente')}",
                            "referencia": f"Libro de IVA {mes:02d}/{anio}",
                        },
                    ],
                )
        return _con_aviso_pue(
            _comparar_mes_iva(
                etiqueta, "acreditable/no acreditable", suma_base_c, suma_iva_c, base_cmp_c, iva_cmp_c, filas,
                evidencia_xml, f"Libro de IVA acreditable {mes:02d}/{anio}", moneda,
            ),
            libro,
            uuid,
        )

    # Recibidas PPD: el IVA se registra conforme a los pagos (REP) de cada mes.
    tratamiento = "acreditable"
    motivo_tratamiento = ""
    try:
        fila_tratamiento = con.execute(
            "SELECT tratamiento, motivo FROM iva_tratamiento_factura WHERE factura_id = %s",
            (str(factura["id"]),),
        ).fetchone()
        if fila_tratamiento:
            tratamiento = str(fila_tratamiento.get("tratamiento") or "acreditable")
            motivo_tratamiento = str(fila_tratamiento.get("motivo") or "")
    except Exception as error:  # noqa: BLE001
        return _sin_cruce(
            "iva_libro", etiqueta,
            f"No se pudo leer el tratamiento de IVA de la factura: {type(error).__name__}: {error}"[:500],
            [evidencia_xml],
        )
    meses: set[tuple[int, int]] = {(anio, mes)}
    try:
        for pago in con.execute(
            """
            SELECT DISTINCT c.fecha_pago
              FROM doctos_pago d
              JOIN complementos_pago c ON c.id = d.complemento_id
             WHERE d.uuid_factura = %s
             ORDER BY c.fecha_pago
            """,
            (uuid,),
        ).fetchall():
            fecha_pago = pago.get("fecha_pago")
            if fecha_pago is None:
                continue
            mes_pago = (fecha_pago.year, fecha_pago.month)
            if (anio, mes) <= mes_pago <= (anio + 10, 12):
                meses.add(mes_pago)
    except Exception as error:  # noqa: BLE001
        return _sin_cruce(
            "iva_libro", etiqueta,
            f"No se pudieron leer los pagos de la factura para cruzar el libro de IVA: {type(error).__name__}: {error}"[:500],
            [evidencia_xml],
        )

    total_iva_c = 0
    total_base_c = 0
    filas_totales = 0
    evidencia_meses: list[dict[str, Any]] = []
    for anio_m, mes_m in sorted(meses):
        try:
            lib_mes = libro if (anio_m, mes_m) == (anio, mes) else _del_cache(
                cache, ("iva", anio_m, mes_m), lambda a=anio_m, m=mes_m: modulo_iva.libro_iva(con, tenant_id, a, m)
            )
        except Exception as error:  # noqa: BLE001
            return _sin_cruce(
                "iva_libro", etiqueta,
                f"No se pudo calcular el libro de IVA de {mes_m:02d}/{anio_m} para los pagos de la factura: {type(error).__name__}: {error}"[:500],
                [evidencia_xml],
            )
        if (anio_m, mes_m) != (anio, mes):
            excluida_mes = next((e for e in lib_mes.get("excluidas", []) if e.get("factura_uuid") == uuid), None)
            if excluida_mes:
                continue
        filas_mes = [
            f for f in lib_mes["acreditable"]["filas"] + lib_mes["no_acreditable"]["filas"]
            if f.get("factura_uuid") == uuid and f.get("origen") == "pago_ppd"
        ]
        if not filas_mes:
            continue
        iva_mes_c = sum(_centavos(f["iva"]) for f in filas_mes)
        base_mes_c = sum(_centavos(f["base"]) for f in filas_mes)
        total_iva_c += iva_mes_c
        total_base_c += base_mes_c
        filas_totales += len(filas_mes)
        evidencia_meses.append(
            {
                "fuente": "iva_libro",
                "valor": f"Base {_fmt_dinero(Decimal(base_mes_c) / 100)} e IVA {_fmt_dinero(Decimal(iva_mes_c) / 100)} ({len(filas_mes)} fila(s) de pago PPD)",
                "referencia": f"Libro de IVA {mes_m:02d}/{anio_m}",
            }
        )

    pendiente = next((p for p in libro.get("pendiente_ppd", []) if p.get("factura_uuid") == uuid), None)
    evidencia_iva = [evidencia_xml, *evidencia_meses]
    notas_iva_c = sum(
        (
            _centavos(n.get("iva"))
            for n in libro.get("notas_ppd_aplicadas", []) or []
            if isinstance(n, dict) and n.get("uuid_relacionado") == uuid
        ),
        0,
    )
    if notas_iva_c:
        evidencia_iva.append({
            "fuente": "iva_libro",
            "valor": f"Notas de crédito aplicadas al saldo de la PPD: IVA {_fmt_dinero(Decimal(notas_iva_c) / 100)}",
            "referencia": f"Libro de IVA {mes:02d}/{anio}",
        })
    iva_neto_decl_c = iva_decl_c - notas_iva_c
    if pendiente is not None:
        evidencia_iva.append(
            {
                "fuente": "iva_libro",
                "valor": f"Pendiente PPD: IVA total {pendiente.get('iva_total')}, acumulado {pendiente.get('iva_acreditable_acumulado')}, pendiente {pendiente.get('iva_pendiente')}",
                "referencia": f"Libro de IVA {mes:02d}/{anio}",
            }
        )
        iva_total_c = _centavos(pendiente.get("iva_total"))
        acumulado_c = _centavos(pendiente.get("iva_acreditable_acumulado"))
        pendiente_c = _centavos(pendiente.get("iva_pendiente"))
        if iva_total_c != iva_decl_c:
            return _hecho(
                "iva_libro", etiqueta,
                f"Pendiente PPD del libro: IVA total {_fmt_dinero(Decimal(iva_total_c) / 100)}",
                f"XML declara IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                "contradicho", "xml_original", "sistema",
                f"El pendiente PPD del libro reporta un IVA total de {_fmt_dinero(Decimal(iva_total_c) / 100)} y el XML declara "
                f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda}).",
                evidencia_iva,
            )
        if acumulado_c + pendiente_c + notas_iva_c != iva_total_c:
            return _hecho(
                "iva_libro", etiqueta,
                f"Pendiente PPD: acumulado {_fmt_dinero(Decimal(acumulado_c) / 100)} + pendiente {_fmt_dinero(Decimal(pendiente_c) / 100)}"
                + (f" + notas {_fmt_dinero(Decimal(notas_iva_c) / 100)}" if notas_iva_c else ""),
                f"IVA total de la factura {_fmt_dinero(Decimal(iva_total_c) / 100)}",
                "contradicho", "xml_original", "sistema",
                "El pendiente PPD del libro no cuadra: el IVA acreditable acumulado más el pendiente y las notas aplicadas no suman el IVA total de la factura.",
                evidencia_iva,
            )
    if iva_decl_c == 0 and filas_totales == 0:
        return _hecho(
            "iva_libro", etiqueta, "La factura no traslada IVA", "IVA del XML 0.00", "consistente", "iva_libro", None,
            "La factura PPD no traslada IVA (exenta o tasa 0 %); el libro no registra IVA para ella y no es una contradicción.",
            evidencia_iva,
        )
    if filas_totales == 0:
        if pendiente is not None:
            return _hecho(
                "iva_libro", etiqueta,
                f"IVA pendiente de acreditarse: {_fmt_dinero(Decimal(pendiente_c) / 100)}",
                f"IVA del XML: {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
                "consistente", "iva_libro", None,
                f"Sin pagos registrados en REP para esta factura PPD: el libro mantiene el IVA de "
                f"{_fmt_dinero(Decimal(iva_decl_c) / 100)} pendiente de acreditarse al pago. No es una contradicción.",
                evidencia_iva,
            )
        if tratamiento == "no_acreditable":
            return _hecho(
                "iva_libro", etiqueta, "Factura PPD marcada como no acreditable", "Sin IVA acreditable en el libro",
                "consistente", "iva_libro", None,
                "La factura está marcada como no acreditable" + (f" ({motivo_tratamiento})" if motivo_tratamiento else "")
                + "; el libro no registra IVA acreditable para ella y no es una contradicción.",
                evidencia_iva,
            )
        return _hecho(
            "iva_libro", etiqueta, "Sin registro en el libro de IVA",
            f"XML declara IVA {_fmt_dinero(Decimal(iva_decl_c) / 100)} ({moneda})",
            "contradicho", "xml_original", "sistema",
            f"El libro de IVA de {mes:02d}/{anio} no registra pagos ni IVA pendiente para esta factura PPD, aunque el XML la incluye como recibida.",
            evidencia_iva,
        )
    total_iva_txt = _fmt_dinero(Decimal(total_iva_c) / 100)
    decl_iva_txt = _fmt_dinero(Decimal(iva_decl_c) / 100)
    neto_iva_txt = _fmt_dinero(Decimal(iva_neto_decl_c) / 100)
    if total_iva_c > iva_neto_decl_c:
        return _hecho(
            "iva_libro", etiqueta, f"IVA registrado en el libro: {total_iva_txt}",
            f"XML declara IVA {decl_iva_txt} ({moneda})", "contradicho", "xml_original", "sistema",
            f"El libro de IVA registra {total_iva_txt} de IVA para esta factura PPD a través de sus pagos y excede el IVA neto declarado ({neto_iva_txt} {moneda}).",
            evidencia_iva,
        )
    if total_iva_c == iva_neto_decl_c:
        return _hecho(
            "iva_libro", etiqueta, f"IVA registrado en el libro: {total_iva_txt}",
            f"IVA del XML: {decl_iva_txt} ({moneda})" + (f"; neto de notas: {neto_iva_txt}" if notas_iva_c else ""),
            "confirmado", "iva_libro", None,
            "El libro de IVA registra, a través de los pagos PPD, el IVA total que declara el XML"
            + (" (neto de notas de crédito aplicadas al saldo)" if notas_iva_c else "")
            + (" (no acreditable)." if tratamiento == "no_acreditable" else "."),
            evidencia_iva,
        )
    if pendiente is None and tratamiento != "no_acreditable":
        return _hecho(
            "iva_libro", etiqueta, f"IVA registrado en el libro: {total_iva_txt}",
            f"XML declara IVA {decl_iva_txt} ({moneda})", "contradicho", "xml_original", "sistema",
            f"El libro registra pagos parciales por {total_iva_txt} de IVA, pero no reporta el IVA pendiente en pendiente_ppd (faltan "
            f"{_fmt_dinero(Decimal(iva_neto_decl_c - total_iva_c) / 100)}).",
            evidencia_iva,
        )
    if tratamiento == "no_acreditable":
        motivo_parcial = (
            f"Pagos PPD parciales registrados como no acreditables: el libro registra {total_iva_txt} de {neto_iva_txt} ({moneda}) de IVA; "
            "el resto se registrará conforme se pague. No es una contradicción."
        )
    else:
        motivo_parcial = (
            f"Pagos PPD parciales: el libro registra {total_iva_txt} de {neto_iva_txt} ({moneda}) de IVA; "
            "el resto queda pendiente de acreditarse conforme se pague. No es una contradicción."
        )
    return _hecho(
        "iva_libro", etiqueta, f"IVA registrado en el libro: {total_iva_txt}",
        f"XML declara IVA {decl_iva_txt} ({moneda})", "consistente", "iva_libro", None,
        motivo_parcial,
        evidencia_iva,
    )


def _aporte_contable_centavos(fila: dict[str, Any]) -> int:
    """Aporte de una línea de póliza a la base de resultados con su signo.

    Los ingresos nacen al haber y los costos/gastos al debe; las notas de
    crédito invierten la naturaleza. Sumadas, las líneas de una factura dan su
    base con signo (+ para tipo I, - para tipo E).
    """
    debe = _centavos(fila.get("debe"))
    haber = _centavos(fila.get("haber"))
    es_ingreso = fila.get("tipo_cuenta") == "ingreso" or (
        fila.get("tipo_cuenta") == "sin_clasificar" and fila.get("ambito") == "emitida"
    )
    return (haber - debe) if es_ingreso else (debe - haber)


def _hecho_contabilidad_puente(con, uuid: str, tipo: str, factura_xml, evidencia_xml: dict[str, Any], anio: int, mes: int) -> dict[str, Any] | None:
    """Contrasta la base de la factura con la contabilidad que llegó por el puente.

    Si el servicio de Contabilidad ya sincronizó ese mes con Auditoría, manda
    esa base contable (pólizas reales del fiscalista) en lugar del borrador
    local. Si el mes no se ha sincronizado, devuelve None y sigue el cruce
    local de siempre.
    """
    clave = "contabilidad"
    etiqueta = "Contabilidad: pólizas del mes"
    marca = con.execute(
        """
        SELECT paquete_completo, paquete_pendientes, importado_en
          FROM puente_contabilidad_periodos
         WHERE periodo_anio = %s AND periodo_mes = %s
        """,
        (anio, mes),
    ).fetchone()
    fila = con.execute(
        """
        SELECT count(*) AS total,
               COALESCE(sum(sin_clasificar), 0) AS sin_clasificar,
               count(*) FILTER (WHERE paquete_completo IS TRUE) AS filas_completas,
               count(*) FILTER (WHERE paquete_completo IS NULL) AS filas_sin_marca,
               MAX(paquete_pendientes) AS pendientes_marca
          FROM puente_contabilidad
         WHERE periodo_anio = %s AND periodo_mes = %s
        """,
        (anio, mes),
    ).fetchone()
    total_mes = int(fila["total"] or 0) if fila else 0
    if marca is None and total_mes == 0:
        return None
    sin_clasificar_mes = int(fila["sin_clasificar"] or 0)
    filas_sin_marca = int(fila["filas_sin_marca"] or 0)
    filas_completas = int(fila["filas_completas"] or 0)
    pendientes_filas = int(fila["pendientes_marca"] or 0)
    if marca is not None:
        marca_completo = marca["paquete_completo"]
        try:
            pendientes_periodo = (
                int(marca["paquete_pendientes"]) if marca["paquete_pendientes"] is not None else None
            )
        except (TypeError, ValueError):
            pendientes_periodo = None
        sin_marca = marca_completo is None or (total_mes > 0 and filas_sin_marca > 0)
        filas_coherentes = (
            total_mes == 0
            or (filas_sin_marca == 0 and filas_completas == total_mes)
        )
        pendientes_mes = max(
            [0, sin_clasificar_mes, pendientes_filas]
            + ([pendientes_periodo] if pendientes_periodo is not None else [])
        )
        mes_completo = (
            marca_completo is True
            and pendientes_periodo == 0
            and sin_clasificar_mes == 0
            and pendientes_filas == 0
            and filas_coherentes
        )
    else:
        # Filas de antes de la 040 sin marca de periodo: legado incompleto.
        marca_completo = None
        pendientes_periodo = None
        sin_marca = True
        filas_coherentes = False
        pendientes_mes = max(sin_clasificar_mes, pendientes_filas)
        mes_completo = False
    signo = 1 if tipo == "I" else -1
    base_decl_c = signo * _centavos(_dec(factura_xml.sub_total) - _dec(factura_xml.descuento))
    registro = con.execute(
        """
        SELECT base_centavos, lineas, cuentas, sin_clasificar
          FROM puente_contabilidad
         WHERE factura_uuid = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (uuid, anio, mes),
    ).fetchone()
    verdad_txt = f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} (tipo {tipo})"
    if not registro:
        return _hecho(
            clave, etiqueta, "Sin pólizas para la factura en el mes", verdad_txt,
            "contradicho", "xml_original", "sistema",
            f"La contabilidad de {mes:02d}/{anio} (servicio de Contabilidad) no tiene pólizas para esta factura, "
            f"aunque el XML la incluye con base {_fmt_dinero(Decimal(base_decl_c) / 100)}.",
            [evidencia_xml, {"fuente": "contabilidad", "valor": "0 líneas", "referencia": f"Puente contable {mes:02d}/{anio}"}],
        )
    aporte_c = int(registro["base_centavos"] or 0)
    lineas = int(registro["lineas"] or 0)
    cuentas = [str(c) for c in (registro.get("cuentas") or [])]
    sin_clasificar = int(registro.get("sin_clasificar") or 0)
    evidencia = [
        {
            "fuente": "contabilidad",
            "valor": f"{lineas} línea(s); base con signo {_fmt_dinero(Decimal(aporte_c) / 100)}; "
                     f"cuentas: {', '.join(cuentas[:8])}" + ("…" if len(cuentas) > 8 else ""),
            "referencia": f"Pólizas de resultados {mes:02d}/{anio} (recibidas por el puente)",
            "sin_clasificar": sin_clasificar,
            "mes_completo": mes_completo,
            "pendientes_mes": pendientes_mes,
            "paquete_sin_marca": sin_marca,
            "marca_periodo": marca_completo,
            "origen": "puente_contabilidad",
        },
        evidencia_xml,
    ]
    afirmado = f"Pólizas del mes: base {_fmt_dinero(Decimal(aporte_c) / 100)} en {lineas} línea(s)"
    if aporte_c == base_decl_c:
        if not mes_completo:
            if sin_marca:
                detalle_incompleto = (
                    "el paquete de Contabilidad no trae marca explícita de mes completo "
                    "(versión anterior del puente); no se asume completo"
                )
                if pendientes_mes or sin_clasificar_mes:
                    detalle_incompleto += (
                        f" y se contabilizan {max(pendientes_mes, sin_clasificar_mes)} renglón(es) "
                        "sin clasificar (SIN-CLASIFICAR)"
                    )
            elif marca_completo is True:
                detalle_incompleto = (
                    "el paquete se marcó completo pero sus filas o el conteo de pendientes "
                    "no son coherentes"
                )
            else:
                detalle_incompleto = "el mes está marcado como incompleto"
                if pendientes_mes or sin_clasificar_mes:
                    detalle_incompleto += (
                        f": quedan {max(pendientes_mes, sin_clasificar_mes)} renglón(es) "
                        "pendientes de clasificar (SIN-CLASIFICAR)"
                    )
                else:
                    detalle_incompleto += " por Contabilidad"
            motivo = (
                "Las pólizas del mes (servicio de Contabilidad) registran la misma base con signo que "
                f"declara el XML, pero {detalle_incompleto}. El hecho no se confirma hasta que el mes "
                "esté completo y se vuelva a sincronizar."
            )
            return _hecho(clave, etiqueta, afirmado, verdad_txt, "consistente", "contabilidad", None, motivo, evidencia)
        motivo = "Las pólizas del mes (servicio de Contabilidad) registran la misma base con signo que declara el XML."
        return _hecho(clave, etiqueta, afirmado, verdad_txt, "confirmado", "contabilidad", None, motivo, evidencia)
    diferencia_c = aporte_c - base_decl_c
    return _hecho(
        clave, etiqueta, afirmado, verdad_txt, "contradicho", "xml_original", "sistema",
        f"Las pólizas del mes registran base con signo {_fmt_dinero(Decimal(aporte_c) / 100)} para la factura y el XML declara "
        f"{_fmt_dinero(Decimal(base_decl_c) / 100)}; diferencia {_fmt_dinero(Decimal(diferencia_c) / 100)}.",
        evidencia,
    )


def _hecho_contabilidad(con, tenant_id, factura, factura_xml, empresa_rfc: str | None, cache: dict | None = None) -> dict[str, Any] | None:
    """Contrasta la base de la factura con las pólizas contables del mes."""
    import cola_contable
    import resultados as modulo_resultados

    etiqueta = "Contabilidad: pólizas del mes"
    clave = "contabilidad"
    uuid = str(factura["uuid_cfdi"])
    tipo = str(getattr(factura_xml, "tipo", "I") or "I").strip().upper()
    if tipo not in ("I", "E"):
        return None
    if not empresa_rfc:
        return _sin_cruce(clave, etiqueta, "No se conoce el RFC de la empresa; no se puede consultar la contabilidad del mes.")
    rfc_empresa = str(empresa_rfc).strip().upper()
    rfc_emisor = str(getattr(factura_xml, "rfc_emisor", "") or "").strip().upper()
    rfc_receptor = str(getattr(factura_xml, "rfc_receptor", "") or "").strip().upper()
    if rfc_emisor != rfc_empresa and rfc_receptor != rfc_empresa:
        return _sin_cruce(clave, etiqueta, "La empresa no es emisora ni receptora del comprobante según el XML; la contabilidad no lo incluye.")
    if str(factura.get("estatus_sat") or "").strip().lower() == "cancelada":
        return _sin_cruce(clave, etiqueta, "La factura está marcada como cancelada; el estado de resultados la excluye por diseño.")
    moneda = str(getattr(factura_xml, "moneda", "MXN") or "MXN").strip().upper()
    signo = 1 if tipo == "I" else -1
    base_decl_c = signo * _centavos(_dec(factura_xml.sub_total) - _dec(factura_xml.descuento))
    evidencia_xml = {
        "fuente": "xml_original",
        "valor": f"Base {_fmt_dinero(Decimal(base_decl_c) / 100)} ({moneda}, tipo {tipo})",
        "referencia": f"CFDI {uuid}",
    }
    if moneda != "MXN":
        return _sin_cruce(
            clave, etiqueta,
            f"La contabilidad excluye la factura porque está en moneda extranjera ({moneda}); el estado de resultados solo procesa MXN. No es una contradicción.",
            [evidencia_xml],
        )
    fecha = getattr(factura_xml, "fecha", None)
    if fecha is None:
        return _sin_cruce(clave, etiqueta, "El XML no tiene una fecha de emisión legible para ubicar la factura en la contabilidad.")
    anio, mes = fecha.year, fecha.month
    puente = _hecho_contabilidad_puente(con, uuid, tipo, factura_xml, evidencia_xml, anio, mes)
    if puente is not None:
        return puente
    try:
        estado = _del_cache(cache, ("contabilidad", anio, mes), lambda: cola_contable.estado_resultados(con, tenant_id, anio, mes))
    except Exception as error:  # noqa: BLE001
        return _sin_cruce(
            clave, etiqueta,
            f"No se pudo calcular la contabilidad de {mes:02d}/{anio}: {type(error).__name__}: {error}"[:500],
            [evidencia_xml],
        )
    excluida = next((e for e in estado.get("excluidas", []) if e.get("factura_uuid") == uuid), None)
    if excluida:
        return _sin_cruce(
            clave, etiqueta,
            f"La contabilidad del mes excluye la factura: {excluida.get('motivo') or 'sin motivo'}. No es una contradicción.",
            [evidencia_xml],
        )
    try:
        polizas = modulo_resultados.generar_polizas(estado)
    except Exception as error:  # noqa: BLE001
        return _sin_cruce(
            clave, etiqueta,
            f"No se pudieron generar las pólizas del mes: {type(error).__name__}: {error}"[:500],
            [evidencia_xml],
        )
    filas = [f for f in polizas if f.get("factura_uuid") == uuid]
    aporte_c = sum(_aporte_contable_centavos(f) for f in filas)
    if not filas:
        return _hecho(
            clave, etiqueta, "Sin pólizas para la factura en el mes",
            f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} ({moneda}, tipo {tipo})",
            "contradicho", "xml_original", "sistema",
            f"La contabilidad de {mes:02d}/{anio} no tiene pólizas para esta factura, aunque el XML la incluye con base "
            f"{_fmt_dinero(Decimal(base_decl_c) / 100)} ({moneda}).",
            [evidencia_xml, {"fuente": "contabilidad", "valor": "0 líneas", "referencia": f"Pólizas de resultados {mes:02d}/{anio}"}],
        )
    codigos = sorted({str(f.get("cuenta_codigo") or "") for f in filas})
    sin_clasificar = sum(1 for f in filas if f.get("cuenta_codigo") == "SIN-CLASIFICAR")
    evidencia = [
        {
            "fuente": "contabilidad",
            "valor": f"{len(filas)} línea(s); base con signo {_fmt_dinero(Decimal(aporte_c) / 100)}; cuentas: {', '.join(codigos[:8])}"
            + ("…" if len(codigos) > 8 else ""),
            "referencia": f"Pólizas de resultados {mes:02d}/{anio}",
            "sin_clasificar": sin_clasificar,
            "mes_completo": sin_clasificar == 0,
            "estado_periodo": estado.get("estado"),
        },
        evidencia_xml,
    ]
    afirmado = f"Pólizas del mes: base {_fmt_dinero(Decimal(aporte_c) / 100)} en {len(filas)} línea(s)"
    verdad = f"XML declara base {_fmt_dinero(Decimal(base_decl_c) / 100)} ({moneda}, tipo {tipo})"
    if aporte_c == base_decl_c:
        motivo = "Las pólizas del mes registran la misma base con signo que declara el XML."
        if sin_clasificar:
            motivo += (
                f" Quedan {sin_clasificar} renglón(es) sin clasificar (SIN-CLASIFICAR) en el borrador; "
                "la base ya cuadra, pero el hecho no se confirma hasta completar la clasificación."
            )
            return _hecho(clave, etiqueta, afirmado, verdad, "consistente", "contabilidad", None, motivo, evidencia)
        return _hecho(clave, etiqueta, afirmado, verdad, "confirmado", "contabilidad", None, motivo, evidencia)
    diferencia_c = aporte_c - base_decl_c
    return _hecho(
        clave, etiqueta, afirmado, verdad, "contradicho", "xml_original", "sistema",
        f"Las pólizas del mes registran base con signo {_fmt_dinero(Decimal(aporte_c) / 100)} para la factura y el XML declara "
        f"{_fmt_dinero(Decimal(base_decl_c) / 100)} ({moneda}); diferencia {_fmt_dinero(Decimal(diferencia_c) / 100)}.",
        evidencia,
    )


def construir_hechos(
    con, tenant_id, factura, empresa_rfc: str | None = None, ahora: datetime | None = None,
    cache: dict | None = None, exigir_almacen: bool = True,
) -> list[dict[str, Any]]:
    """Arma los hechos verificables de una factura sin escribir en la base."""
    momento = _ahora(ahora)
    hechos: list[dict[str, Any]] = []
    datos, origen = localizar_xml(con, tenant_id, factura, exigir_almacen=exigir_almacen)
    factura_xml = None
    if datos is None:
        hechos.append(
            _hecho(
                "huella_xml", "Huella del XML original", str(factura.get("xml_hash") or "sin huella"), "XML original no disponible",
                "no_verificable", None, "dato_faltante",
                _motivo_sin_xml(origen),
                [{"fuente": "copia_local", "valor": str(factura.get("xml_hash") or "sin huella"), "referencia": "facturas.xml_hash"}],
            )
        )
    else:
        hechos.extend(_hechos_xml(factura, datos, origen or {}, empresa_rfc))
        revocacion = _hecho_revocacion(factura, datos, momento)
        if revocacion is not None:
            hechos.append(revocacion)
        try:
            leido = parser_cfdi.parsear(
                datos, nombre=(origen or {}).get("archivo") or "cfdi.xml", tenant_rfc=empresa_rfc, validar_esquema=False
            )
            factura_xml = leido.factura
        except Exception:  # noqa: BLE001 - si no se puede leer, el cruce queda fuera y ya hay hechos del XML
            factura_xml = None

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
    if factura_xml is not None:
        cruce_iva = _hecho_iva_libro(con, tenant_id, factura, factura_xml, empresa_rfc, cache)
        if cruce_iva is not None:
            hechos.append(cruce_iva)
        cruce_contable = _hecho_contabilidad(con, tenant_id, factura, factura_xml, empresa_rfc, cache)
        if cruce_contable is not None:
            hechos.append(cruce_contable)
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
        "SELECT * FROM verdad_expedientes WHERE factura_id IN (SELECT id FROM facturas WHERE lower(uuid_cfdi) = lower(%s))",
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
    cache: dict | None = None,
    exigir_almacen: bool = True,
) -> dict[str, Any]:
    """Recalcula el expediente de verdad de una factura y lo devuelve.

    Con el almacén de originales caído lanza ``ErrorAlmacen`` sin guardar nada.
    Los procesos que sólo refrescan el expediente de paso usan
    ``exigir_almacen=False``: su trabajo principal no se pierde por eso.
    """
    uuid_norm = _normalizar_uuid(factura_uuid)
    factura = con.execute("SELECT * FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (uuid_norm,)).fetchone()
    if not factura:
        raise NoEncontrada("Factura no encontrada en la empresa.")
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    empresa_rfc = empresa["rfc"] if empresa else None
    hechos = construir_hechos(
        con, tenant_id, factura, empresa_rfc=empresa_rfc, ahora=ahora, cache=cache, exigir_almacen=exigir_almacen
    )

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
    factura = con.execute("SELECT id FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (uuid_norm,)).fetchone()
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


def verificar_periodo(con, tenant_id, anio: int, mes: int, *, exigir_almacen: bool = True) -> dict[str, Any]:
    """Verifica todas las facturas del mes y devuelve el resumen persistido."""
    desde, hasta = _intervalo_mes(anio, mes)
    filas = con.execute(
        "SELECT uuid_cfdi FROM facturas WHERE fecha >= %s AND fecha <= %s ORDER BY fecha, uuid_cfdi",
        (desde, hasta),
    ).fetchall()
    cache: dict = {}  # el libro de IVA y la contabilidad se calculan una vez por mes
    for fila in filas:
        verificar_factura(con, tenant_id, fila["uuid_cfdi"], cache=cache, exigir_almacen=exigir_almacen)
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
    expedientes: list[dict[str, Any]] = []
    for f in facturas:
        veredicto = f["veredicto"] or "sin_verificar"
        veredictos[veredicto if veredicto in veredictos else "sin_verificar"] += 1
        expedientes.append(
            {
                "factura_uuid": f["uuid_cfdi"],
                "veredicto": veredicto,
                "total_hechos": int(f["total_hechos"] or 0),
                "confirmados": int(f["confirmados"] or 0),
                "consistentes": int(f["consistentes"] or 0),
                "contradictorios": int(f["contradictorios"] or 0),
                "no_verificables": int(f["no_verificables"] or 0),
                "descartados": int(f["descartados"] or 0),
                "calculado_en": f["calculado_en"].isoformat() if f["calculado_en"] else None,
            }
        )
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
        "expedientes": expedientes,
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
                verificar_factura(con, tenant_id, fila["uuid_cfdi"], exigir_almacen=False)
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
            verificar_factura(con, tenant_id, uuid_cfdi, exigir_almacen=False)
            actualizadas += 1
        except NoEncontrada:
            continue
        except ErrorVerdad:
            continue
    return actualizadas
