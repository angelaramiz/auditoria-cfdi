"""Motor fiscal: recalcula la aritmética del CFDI y la compara con lo declarado.

Este archivo es el corazón del proyecto. Si algo aquí se delega a un modelo de
lenguaje, el producto deja de ser auditable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

from dinero import CENTAVO, m, q, q_fraccion, sumar
from dominio import Concepto, Factura, Hallazgo, d

CUOTAS_2A_ARCHIVO = Path(__file__).resolve().parent / "referencia" / "cuotas_ieps_2a.json"
_CUOTAS_2A: dict | None = None

TASAS_VALIDAS = {Decimal("0"), Decimal("0.08"), Decimal("0.16")}
TOLERANCIA = Decimal("0.01")
# Margen técnico de revisión (no criterio fiscal) para aceptar como solo ALERTA
# una cuota implícita de gasolina/diésel cuando la fecha no tiene cuota 2-A
# publicada en la tabla de referencia.
MARGEN_CUOTA_2A_SIN_VIGENCIA = Decimal("1.15")
FORMAS_PAGO_VALIDAS = {f"{i:02d}" for i in range(1, 100)}

# --- retenciones de honorarios (persona física -> persona moral) ------------
# Retención de ISR por servicios profesionales. La tabla es determinista y solo
# usa el régimen del emisor; los regímenes que no son profesionales no retienen
# ISR por honorarios.
REGIMENES_ISR_HONORARIOS = {
    "612": Decimal("0.10"),    # Actividades empresariales y profesionales
    "621": Decimal("0.10"),    # Incorporación de personas físicas a actividades productivas
    "626": Decimal("0.0125"),  # RESICO personas físicas
}
TASA_ISR_HONORARIOS_OTROS = Decimal("0.10")
FACTOR_IVA_RETENIDO_HONORARIOS = Fraction(2, 3)
TOLERANCIA_TASA_ISR = Decimal("0.0005")   # 0.05 puntos porcentuales
TOLERANCIA_TASA_IVA = Decimal("0.0001")   # el SAT publica 0.106667 frente a 2/3 exacto de 0.16
CLAVES_SERVICIO_PROFESIONAL = ("8011",)
PALABRAS_SERVICIO_PROFESIONAL = (
    "honorario",
    "servicios profesionales",
    "servicio profesional",
    "consultoria",
    "asesoria",
    "auditoria",
    "servicios contables",
    "servicios legales",
    "servicios medicos",
)
TASAS_ISR_CABECERA_PLAUSIBLES = (Decimal("0.10"), Decimal("0.0125"))


@dataclass
class Totales:
    subtotal: Decimal
    descuento: Decimal
    base_gravada: Decimal
    iva_trasladado: Decimal
    ieps: Decimal
    iva_retenido: Decimal
    isr_retenido: Decimal
    total: Decimal


def _codigo_impuesto(linea) -> str:
    valor = str(getattr(linea, "impuesto", "") or "").strip().upper()
    return {"001": "ISR", "002": "IVA", "003": "IEPS", "004": "IEH"}.get(valor, valor)


def _esperado_con_base(base: Decimal, concepto: Concepto, linea) -> Decimal:
    """Importe que resulta de una base y el factor declarados en la línea."""
    factor = str(getattr(linea, "tipo_factor", "") or "").strip().lower()
    if factor == "exento":
        return Decimal("0.00")
    tasa = getattr(linea, "tasa_o_cuota", None)
    if tasa is None:
        importe = getattr(linea, "importe", None)
        return q(importe) if importe is not None else Decimal("0.00")
    if factor == "cuota":
        return q(concepto.cantidad * tasa)
    return q(base * tasa)


def _esperado_linea(concepto: Concepto, linea) -> Decimal:
    """Importe que resulta de la base y el factor declarados en la línea."""
    base = getattr(linea, "base", None)
    return _esperado_con_base(q(base) if base is not None else Decimal("0.00"), concepto, linea)


def _lineas_traslado(concepto: Concepto, codigo: str) -> list:
    return [
        linea
        for linea in (getattr(concepto, "impuestos", None) or [])
        if str(getattr(linea, "tipo", "") or "").strip().lower() == "traslado"
        and _codigo_impuesto(linea) == codigo
    ]


def _suma_desglose(concepto: Concepto, tipo: str, codigo: str) -> Decimal:
    lineas = [
        linea for linea in (getattr(concepto, "impuestos", None) or [])
        if str(getattr(linea, "tipo", "") or "").strip().lower() == tipo and _codigo_impuesto(linea) == codigo
    ]
    return sumar(*(_esperado_linea(concepto, linea) for linea in lineas))


def _datos_hallazgo_linea(tipo: str, codigo: str) -> tuple[str, str, str]:
    if tipo == "retencion":
        return (
            "FISCAL_RET_DESGLOSE",
            f"retención de {codigo}",
            "solicitar sustitución: la retención por concepto no coincide con su base y tasa",
        )
    if codigo == "IVA":
        return ("FISCAL_IVA_DESGLOSE", "IVA trasladado", "solicitar sustitución con desglose")
    if codigo == "IEPS":
        return ("FISCAL_IEPS_DESGLOSE", "IEPS trasladado", "solicitar sustitución con desglose")
    return ("FISCAL_IMPUESTO_DESGLOSE", f"impuesto {codigo}", "revisar el desglose de impuestos declarado")


def _hallazgos_desglose(concepto: Concepto) -> list[Hallazgo]:
    """Marca líneas declaradas incompletas o cuya base por tasa o cuota no da su importe."""
    out: list[Hallazgo] = []
    for linea in (getattr(concepto, "impuestos", None) or []):
        factor = str(getattr(linea, "tipo_factor", "") or "").strip().lower()
        tipo = str(getattr(linea, "tipo", "") or "").strip().lower()
        codigo = _codigo_impuesto(linea)
        codigo_hallazgo, etiqueta, accion = _datos_hallazgo_linea(tipo, codigo)
        tasa = getattr(linea, "tasa_o_cuota", None)
        importe = getattr(linea, "importe", None)
        if factor in ("tasa", "cuota") and (tasa is None or importe is None):
            out.append(
                Hallazgo(
                    codigo_hallazgo,
                    "BLOQUEO",
                    f"El desglose declarado de {etiqueta} en '{concepto.descripcion[:60]}' no indica tasa o cuota e importe completos.",
                    "tasa o cuota e importe",
                    "faltante",
                    "proveedor",
                    accion,
                )
            )
            continue
        if factor == "exento" or importe is None:
            continue
        esperado = _esperado_linea(concepto, linea)
        if abs(esperado - q(importe)) <= TOLERANCIA:
            continue
        out.append(
            Hallazgo(
                codigo_hallazgo,
                "BLOQUEO",
                f"El importe declarado de {etiqueta} en '{concepto.descripcion[:60]}' no coincide con su base y {factor}.",
                m(esperado),
                m(importe),
                "proveedor",
                accion,
            )
        )
    return out


def _tabla_cuotas_2a() -> dict | None:
    global _CUOTAS_2A
    if _CUOTAS_2A is not None:
        return _CUOTAS_2A
    try:
        with CUOTAS_2A_ARCHIVO.open("r", encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(datos, dict)
        or not isinstance(datos.get("claves"), dict)
        or not isinstance(datos.get("vigencias"), list)
    ):
        return None
    _CUOTAS_2A = datos
    return datos


def _cuota_2a(concepto: Concepto, fecha) -> tuple[Decimal | None, str | None, bool]:
    """Cuota art. 2o.-A LIEPS en pesos por litro para la fecha de la factura.

    Devuelve (cuota, categoria, aplica). ``aplica`` solo es True para las
    claves de gasolina/diésel con unidad LTR. Si la fecha no cae en ninguna
    vigencia publicada, la cuota es None y quien llama debe emitir ALERTA.
    """
    tabla = _tabla_cuotas_2a()
    if not tabla:
        return None, None, False
    clave = str(getattr(concepto, "clave_prod_serv", "") or "").strip()
    unidad = str(getattr(concepto, "clave_unidad", "") or "").strip().upper()
    categoria = tabla["claves"].get(clave)
    if not categoria or unidad != "LTR":
        return None, None, False
    fecha_txt = fecha.isoformat() if hasattr(fecha, "isoformat") else str(fecha or "")[:10]
    for vigencia in tabla["vigencias"]:
        if not isinstance(vigencia, dict):
            continue
        desde = str(vigencia.get("desde") or "")
        hasta = str(vigencia.get("hasta") or "")
        if desde <= fecha_txt <= hasta:
            valor = (vigencia.get("cuotas") or {}).get(categoria)
            if valor is None:
                break
            try:
                return Decimal(str(valor)) / Decimal("100"), categoria, True
            except (InvalidOperation, TypeError, ValueError):
                break
    return None, categoria, True


def _cuota_2a_cercana(concepto: Concepto, fecha) -> Decimal | None:
    """Cuota 2-A en pesos por litro de la vigencia más cercana a la fecha.

    Se usa solo como referencia cuando la fecha de la factura no tiene cuota
    publicada en la tabla, para distinguir una base plausible (ALERTA) de un
    error real de base (BLOQUEO por IVA y total).
    """
    tabla = _tabla_cuotas_2a()
    if not tabla:
        return None
    clave = str(getattr(concepto, "clave_prod_serv", "") or "").strip()
    categoria = tabla["claves"].get(clave)
    if not categoria:
        return None
    fecha_txt = fecha.isoformat() if hasattr(fecha, "isoformat") else str(fecha or "")[:10]
    try:
        from datetime import date as _date
        dia = _date.fromisoformat(fecha_txt[:10])
    except (TypeError, ValueError):
        return None
    mejor: tuple[int, Decimal] | None = None
    for vigencia in tabla["vigencias"]:
        if not isinstance(vigencia, dict):
            continue
        valor = (vigencia.get("cuotas") or {}).get(categoria)
        if valor is None:
            continue
        try:
            desde = _date.fromisoformat(str(vigencia.get("desde") or "")[:10])
            hasta = _date.fromisoformat(str(vigencia.get("hasta") or "")[:10])
            cuota = Decimal(str(valor)) / Decimal("100")
        except (InvalidOperation, TypeError, ValueError):
            continue
        if dia < desde:
            distancia = (desde - dia).days
        elif dia > hasta:
            distancia = (dia - hasta).days
        else:
            distancia = 0
        if mejor is None or distancia < mejor[0]:
            mejor = (distancia, cuota)
    return mejor[1] if mejor is not None else None


def _ieps_trasladado_declarado(concepto: Concepto) -> Decimal:
    total = Decimal("0")
    for linea in _lineas_traslado(concepto, "IEPS"):
        importe = getattr(linea, "importe", None)
        if importe is not None:
            total += q(importe)
        else:
            total += _esperado_linea(concepto, linea)
    return q(total)


def _iva_desde_desglose(concepto: Concepto, fecha) -> tuple[Decimal, list[Hallazgo]]:
    """IVA esperado contrastando la base declarada con el concepto.

    La base del IVA trasladado debe ser el importe del concepto menos su
    descuento, más el IEPS trasladado del mismo concepto. Excepción: gasolinas
    y diésel con claves 15101505, 15101514 o 15101515, unidad LTR y cuota del
    art. 2o.-A de la LIEPS vigente a la fecha de la factura, donde la cuota va
    dentro del precio y la base es la general menos litros por cuota. Una línea
    de IVA Exento no se contrasta contra base. Si la base no corresponde se
    marca FISCAL_IVA_DESGLOSE; con una sola línea de IVA el esperado se calcula
    sobre la base correcta para no apagar FISCAL_IVA ni FISCAL_TOTAL.
    """
    lineas = [
        linea for linea in _lineas_traslado(concepto, "IVA")
        if str(getattr(linea, "tipo_factor", "") or "").strip().lower() != "exento"
    ]
    if not lineas:
        return Decimal("0.00"), []
    base_concepto = q(concepto.importe)
    ieps_trasladado = _ieps_trasladado_declarado(concepto)
    base_general = q(base_concepto + ieps_trasladado)
    cuota_2a, _, aplica_2a = _cuota_2a(concepto, fecha)
    base_2a = None
    if aplica_2a and cuota_2a is not None:
        base_2a = q(base_concepto + ieps_trasladado - concepto.cantidad * cuota_2a)
    suma_bases = sumar(
        *(q(getattr(linea, "base", None) or Decimal("0")) for linea in lineas)
    )
    if aplica_2a and cuota_2a is None:
        fecha_txt = fecha.isoformat() if hasattr(fecha, "isoformat") else str(fecha or "")
        alerta = Hallazgo(
            "FISCAL_IVA_DESGLOSE",
            "ALERTA",
            f"No hay cuota vigente del artículo 2o.-A de la LIEPS para la fecha de la factura en '{concepto.descripcion[:60]}'; no se pudo validar la base del IVA.",
            "cuota 2-A publicada en el DOF para la fecha",
            f"sin cuota para {fecha_txt}",
            "fiscalista",
            "revisar la cuota del DOF o agregarla a la tabla de referencia",
        )
        diff = base_general - suma_bases
        if abs(diff) <= TOLERANCIA:
            total = sumar(*(_esperado_linea(concepto, linea) for linea in lineas))
            return q(total), [alerta]
        cuota_ref = _cuota_2a_cercana(concepto, fecha)
        plausible = False
        if diff > TOLERANCIA and cuota_ref is not None and concepto.cantidad > 0:
            tope = cuota_ref * MARGEN_CUOTA_2A_SIN_VIGENCIA * concepto.cantidad
            plausible = diff <= tope + TOLERANCIA
        if plausible:
            total = sumar(*(_esperado_linea(concepto, linea) for linea in lineas))
            return q(total), [alerta]
        # Cuota implícita fuera del margen, base declarada mayor que la general
        # o sin referencia: se calcula el IVA sobre la base general para que
        # FISCAL_IVA y FISCAL_TOTAL bloqueen como antes de la excepción 2-A.
        if len(lineas) == 1:
            total = _esperado_con_base(base_general, concepto, lineas[0])
        else:
            total = sumar(*(_esperado_linea(concepto, linea) for linea in lineas))
        return q(total), [alerta]
    if abs(suma_bases - base_general) <= TOLERANCIA or (
        base_2a is not None and abs(suma_bases - base_2a) <= TOLERANCIA
    ):
        total = sumar(*(_esperado_linea(concepto, linea) for linea in lineas))
        return q(total), []
    base_esperada = base_2a if base_2a is not None else base_general
    if aplica_2a:
        detalle_base = (
            "no corresponde al importe del concepto menos su descuento, más el IEPS trasladado, "
            "menos los litros por la cuota 2-A de la LIEPS"
        )
    else:
        detalle_base = "no corresponde al importe del concepto menos su descuento más el IEPS trasladado"
    hallazgos = [
        Hallazgo(
            "FISCAL_IVA_DESGLOSE",
            "BLOQUEO",
            f"La base declarada del IVA trasladado en '{concepto.descripcion[:60]}' {detalle_base}.",
            m(base_esperada),
            m(suma_bases),
            "proveedor",
            "solicitar sustitución con desglose",
        )
    ]
    if len(lineas) == 1:
        total = _esperado_con_base(base_esperada, concepto, lineas[0])
    else:
        total = sumar(*(_esperado_linea(concepto, linea) for linea in lineas))
    return q(total), hallazgos


def calcular(factura: Factura) -> tuple[Totales, list[Hallazgo]]:
    """Recalcula todo desde los conceptos. No confía en el total declarado."""
    if not factura.conceptos and factura.procedencia != "xml":
        return _desde_cabecera(factura)

    hallazgos: list[Hallazgo] = []

    subtotal = Decimal("0")
    descuento = Decimal("0")
    iva = Decimal("0")
    ieps = Decimal("0")

    if not factura.conceptos:
        hallazgos.append(
            Hallazgo(
                "FISCAL_SIN_CONCEPTOS",
                "BLOQUEO",
                "La factura no tiene conceptos, no se puede recalcular.",
                "al menos 1 concepto",
                "0",
                "proveedor",
                "solicitar sustitución",
            )
        )

    for concepto in factura.conceptos:
        subtotal += concepto.cantidad * concepto.valor_unitario
        descuento += concepto.descuento
        if getattr(concepto, "impuestos", None):
            # El XML declara base, factor y tasa/cuota por concepto. El motor
            # contrasta la base del IVA contra el importe del concepto (menos
            # descuento, más IEPS trasladado) y las líneas contra su base por
            # tasa o cuota; una base o importe mal declarado se sigue marcando.
            iva_concepto, hallazgos_iva = _iva_desde_desglose(concepto, factura.fecha)
            iva += iva_concepto
            ieps += _suma_desglose(concepto, "traslado", "IEPS")
            hallazgos.extend(hallazgos_iva)
            hallazgos.extend(_hallazgos_desglose(concepto))
        else:
            iva += concepto.iva
            ieps += concepto.ieps

        if not concepto.iva_exento and concepto.tasa_iva not in TASAS_VALIDAS:
            hallazgos.append(
                Hallazgo(
                    "FISCAL_TASA_INVALIDA",
                    "BLOQUEO",
                    f"Tasa de IVA no válida en '{concepto.descripcion}'.",
                    "16%, 8%, 0% o exento",
                    f"{concepto.tasa_iva}",
                    "proveedor",
                    "solicitar sustitución",
                )
            )

    base = subtotal - descuento
    total = base + iva + ieps - factura.iva_retenido - factura.isr_retenido

    calculado = Totales(
        subtotal=q(subtotal),
        descuento=q(descuento),
        base_gravada=q(base),
        iva_trasladado=q(iva),
        ieps=q(ieps),
        iva_retenido=q(factura.iva_retenido),
        isr_retenido=q(factura.isr_retenido),
        total=q(total),
    )

    comparaciones = [
        ("FISCAL_SUBTOTAL", "Subtotal", calculado.subtotal, q(factura.sub_total)),
        ("FISCAL_DESCUENTO", "Descuento", calculado.descuento, q(factura.descuento)),
        ("FISCAL_IVA", "IVA trasladado", calculado.iva_trasladado, q(factura.iva_trasladado)),
        ("FISCAL_IEPS", "IEPS", calculado.ieps, q(factura.ieps)),
        ("FISCAL_TOTAL", "Total", calculado.total, q(factura.total)),
    ]

    for codigo, etiqueta, esperado, declarado in comparaciones:
        if abs(esperado - declarado) > TOLERANCIA:
            hallazgos.append(
                Hallazgo(
                    codigo,
                    "BLOQUEO",
                    f"{etiqueta} no cuadra con el recálculo de conceptos.",
                    m(esperado),
                    m(declarado),
                    "proveedor",
                    "solicitar sustitución con desglose",
                )
            )

    hallazgos.extend(_retenciones(factura))
    hallazgos.extend(_coherencia(factura))
    return calculado, hallazgos


def _normalizar(texto: str) -> str:
    import unicodedata

    sin_acentos = "".join(
        letra for letra in unicodedata.normalize("NFD", texto or "") if unicodedata.category(letra) != "Mn"
    )
    return sin_acentos.lower()


def _porcentaje(tasa: Decimal) -> str:
    porcentaje = (tasa * Decimal("100")).quantize(Decimal("0.0001")).normalize()
    return format(porcentaje, "f") + "%"


def _es_servicio_profesional(concepto: Concepto) -> bool:
    """Honorarios / servicios profesionales según la clave SAT o la descripción."""
    clave = (concepto.clave_prod_serv or "").strip()
    if clave.startswith(CLAVES_SERVICIO_PROFESIONAL):
        return True
    descripcion = _normalizar(concepto.descripcion)
    return any(palabra in descripcion for palabra in PALABRAS_SERVICIO_PROFESIONAL)


def _honorarios_persona_fisica(factura: Factura) -> tuple[Decimal, list[Concepto], str] | None:
    """Clasifica un CFDI de honorarios de persona física a persona moral.

    Devuelve (tasa de ISR esperada, conceptos sujetos a retención, gravedad de
    la omisión) o None si la factura no es de servicios profesionales. La
    gravedad es BLOQUEO cuando el régimen del emisor confirma la obligación
    (612, 621, 626) y ALERTA cuando solo la clave o descripción del concepto la
    sugieren, para que el fiscalista lo confirme sin falsos positivos.
    """
    rfc_emisor = (factura.rfc_emisor or "").strip().upper()
    rfc_receptor = (factura.rfc_receptor or "").strip().upper()
    if factura.tipo != "I" or len(rfc_emisor) != 13 or len(rfc_receptor) != 12:
        return None
    if not factura.conceptos:
        return None
    profesionales = [c for c in factura.conceptos if _es_servicio_profesional(c)]
    if not profesionales:
        return None
    regimen = (factura.regimen_emisor or "").strip()
    if regimen in REGIMENES_ISR_HONORARIOS:
        return REGIMENES_ISR_HONORARIOS[regimen], profesionales, "BLOQUEO"
    if len(profesionales) == len(factura.conceptos):
        return TASA_ISR_HONORARIOS_OTROS, profesionales, "ALERTA"
    return None


def _retenciones(factura: Factura) -> list[Hallazgo]:
    """Valida las retenciones de ISR e IVA de un CFDI con conceptos.

    No confía en lo declarado: recalcula la tasa de ISR según el régimen, la
    retención de IVA como 2/3 exactos del IVA trasladado de los servicios
    profesionales y revisa el cuadre entre el desglose por concepto y la
    cabecera. Todo con Decimal/Fraction y la tolerancia de un centavo.
    """
    out: list[Hallazgo] = []
    emitidos: set[str] = set()

    def agregar(hallazgo: Hallazgo) -> None:
        if hallazgo.codigo in emitidos:
            return
        emitidos.add(hallazgo.codigo)
        out.append(hallazgo)

    iva_retenido = q(factura.iva_retenido)
    isr_retenido = q(factura.isr_retenido)

    # Cuadre cabecera vs. retenciones desglosadas por concepto.
    if any(c.retenciones for c in factura.conceptos):
        for tipo, etiqueta, cabecera in (("ISR", "ISR", isr_retenido), ("IVA", "IVA", iva_retenido)):
            suma = q(sumar(*(r.importe for c in factura.conceptos for r in c.retencion(tipo))))
            if abs(suma - cabecera) > TOLERANCIA:
                agregar(
                    Hallazgo(
                        "FISCAL_RET_CABECERA",
                        "BLOQUEO",
                        f"La suma de retenciones de {etiqueta} por concepto no coincide con la retención de {etiqueta} de la cabecera.",
                        m(suma),
                        m(cabecera),
                        "proveedor",
                        "solicitar sustitución: el desglose por concepto debe sumar la cabecera",
                    )
                )

    honorarios = _honorarios_persona_fisica(factura)
    if honorarios is None:
        return out
    tasa_isr, sujetos, certeza = honorarios
    base = q(sumar(*(c.importe for c in sujetos)))
    iva_sujeto = q(sumar(*(c.iva for c in sujetos)))
    isr_esperado = q(base * tasa_isr)
    iva_esperado = q_fraccion(Fraction(iva_sujeto) * FACTOR_IVA_RETENIDO_HONORARIOS)
    accion = "solicitar sustitución del CFDI con las retenciones de honorarios"
    texto_tasa_isr = "1.25% (RESICO)" if tasa_isr == Decimal("0.0125") else "10%"

    # --- ISR ---
    if isr_esperado > 0:
        if isr_retenido <= 0:
            agregar(
                Hallazgo(
                    "FISCAL_RET_OMITIDA_ISR",
                    certeza,
                    f"El CFDI de servicios profesionales de persona física a persona moral no trae retención de ISR ({texto_tasa_isr} de {m(base)}).",
                    m(isr_esperado),
                    m(isr_retenido),
                    "proveedor",
                    accion,
                )
            )
        else:
            con_tasa_concepto = False
            for c in sujetos:
                for r in c.retencion("ISR"):
                    if r.tasa > 0:
                        con_tasa_concepto = True
                        if abs(r.tasa - tasa_isr) > TOLERANCIA_TASA_ISR:
                            agregar(
                                Hallazgo(
                                    "FISCAL_RET_ISR_TASA",
                                    "BLOQUEO",
                                    f"La tasa de retención de ISR en '{c.descripcion[:60]}' no corresponde a servicios profesionales.",
                                    _porcentaje(tasa_isr),
                                    _porcentaje(r.tasa),
                                    "proveedor",
                                    accion,
                                )
                            )
            if not con_tasa_concepto and base > 0:
                implicita = isr_retenido / base
                if abs(implicita - tasa_isr) > TOLERANCIA_TASA_ISR:
                    agregar(
                        Hallazgo(
                            "FISCAL_RET_ISR_TASA",
                            "BLOQUEO",
                            f"La tasa implícita de la retención de ISR no corresponde a servicios profesionales ({texto_tasa_isr}).",
                            _porcentaje(tasa_isr),
                            _porcentaje(implicita),
                            "proveedor",
                            accion,
                        )
                    )
            if abs(isr_retenido - isr_esperado) > TOLERANCIA:
                agregar(
                    Hallazgo(
                        "FISCAL_RET_ISR_IMPORTE",
                        "BLOQUEO",
                        f"La retención de ISR no coincide con {texto_tasa_isr} de la base de servicios profesionales.",
                        m(isr_esperado),
                        m(isr_retenido),
                        "proveedor",
                        accion,
                    )
                )
    elif isr_retenido > 0:
        agregar(
            Hallazgo(
                "FISCAL_RET_ISR_IMPORTE",
                "BLOQUEO",
                "Hay retención de ISR sin base de honorarios que la sustente.",
                m(0),
                m(isr_retenido),
                "proveedor",
                "revisar la retención con el proveedor",
            )
        )

    # --- IVA ---
    if iva_esperado > 0:
        if iva_retenido <= 0:
            agregar(
                Hallazgo(
                    "FISCAL_RET_OMITIDA_IVA",
                    certeza,
                    "El CFDI de servicios profesionales de persona física a persona moral no trae la retención de IVA (2/3 del IVA trasladado).",
                    m(iva_esperado),
                    m(iva_retenido),
                    "proveedor",
                    accion,
                )
            )
        else:
            con_tasa_concepto = False
            for c in sujetos:
                if c.iva_exento or c.tasa_iva <= 0:
                    continue
                esperada_concepto = (Decimal(2) / Decimal(3)) * c.tasa_iva
                for r in c.retencion("IVA"):
                    if r.tasa > 0:
                        con_tasa_concepto = True
                        if abs(r.tasa - esperada_concepto) > TOLERANCIA_TASA_IVA:
                            agregar(
                                Hallazgo(
                                    "FISCAL_RET_IVA_TASA",
                                    "BLOQUEO",
                                    f"La tasa de retención de IVA en '{c.descripcion[:60]}' no equivale a 2/3 del IVA trasladado.",
                                    _porcentaje(esperada_concepto),
                                    _porcentaje(r.tasa),
                                    "proveedor",
                                    accion,
                                )
                            )
            if not con_tasa_concepto and base > 0:
                tasa_iva_efectiva = iva_sujeto / base
                implicita = iva_retenido / base
                esperada = (Decimal(2) / Decimal(3)) * tasa_iva_efectiva
                if abs(implicita - esperada) > TOLERANCIA_TASA_IVA:
                    agregar(
                        Hallazgo(
                            "FISCAL_RET_IVA_TASA",
                            "BLOQUEO",
                            "La tasa implícita de la retención de IVA no equivale a 2/3 del IVA trasladado de los servicios profesionales.",
                            _porcentaje(esperada),
                            _porcentaje(implicita),
                            "proveedor",
                            accion,
                        )
                    )
            if abs(iva_retenido - iva_esperado) > TOLERANCIA:
                agregar(
                    Hallazgo(
                        "FISCAL_RET_IVA_IMPORTE",
                        "BLOQUEO",
                        "La retención de IVA no equivale a 2/3 del IVA trasladado de los servicios profesionales.",
                        m(iva_esperado),
                        m(iva_retenido),
                        "proveedor",
                        accion,
                    )
                )
    elif iva_retenido > 0:
        agregar(
            Hallazgo(
                "FISCAL_RET_IVA_IMPORTE",
                "BLOQUEO",
                "Hay retención de IVA sin IVA trasladado en los servicios profesionales que la sustente.",
                m(0),
                m(iva_retenido),
                "proveedor",
                "revisar la retención con el proveedor",
            )
        )
    return out


def _retenciones_cabecera(factura: Factura) -> list[Hallazgo]:
    """Revisa retenciones declaradas en documentos sin conceptos (PDF, Excel, CSV).

    No inventa líneas ni supone régimen: solo comprueba que la retención tenga
    sentido frente a la base y al IVA trasladado. Una incoherencia que no se
    puede confirmar sin el XML queda como ALERTA; lo imposible (retener IVA sin
    IVA, retener ISR mayor que la base) es BLOQUEO.
    """
    out: list[Hallazgo] = []
    iva_retenido = q(factura.iva_retenido)
    isr_retenido = q(factura.isr_retenido)
    if iva_retenido == 0 and isr_retenido == 0:
        return out
    base = q(q(factura.sub_total) - q(factura.descuento))
    iva = q(factura.iva_trasladado)
    if iva_retenido < 0 or isr_retenido < 0:
        out.append(
            Hallazgo(
                "FISCAL_RET_NEGATIVA", "BLOQUEO",
                "El documento declara una retención negativa.",
                "retención mayor o igual a cero",
                m(iva_retenido if iva_retenido < 0 else isr_retenido), "proveedor",
                "corregir la captura o pedir el XML",
            )
        )
    if iva_retenido > 0:
        if iva <= 0:
            out.append(
                Hallazgo(
                    "FISCAL_RET_IVA_IMPORTE", "BLOQUEO",
                    "El documento retiene IVA sin IVA trasladado que retener.",
                    m(0), m(iva_retenido), "proveedor",
                    "revisar la retención o pedir el XML",
                )
            )
        else:
            esperado = q_fraccion(Fraction(iva) * FACTOR_IVA_RETENIDO_HONORARIOS)
            if abs(iva_retenido - esperado) > TOLERANCIA:
                out.append(
                    Hallazgo(
                        "FISCAL_RET_IVA_INCOHERENTE", "ALERTA",
                        "La retención de IVA no equivale a 2/3 del IVA trasladado; sin conceptos no se puede confirmar el tipo de servicio.",
                        m(esperado), m(iva_retenido), "proveedor",
                        "pedir el XML para validar la retención",
                    )
                )
    if isr_retenido > 0 and base > 0:
        if isr_retenido > base:
            out.append(
                Hallazgo(
                    "FISCAL_RET_ISR_IMPORTE", "BLOQUEO",
                    "La retención de ISR excede la base del documento.",
                    m(base), m(isr_retenido), "proveedor",
                    "revisar la retención o pedir el XML",
                )
            )
        else:
            tasa = isr_retenido / base
            if all(abs(tasa - conocida) > TOLERANCIA_TASA_ISR for conocida in TASAS_ISR_CABECERA_PLAUSIBLES):
                out.append(
                    Hallazgo(
                        "FISCAL_RET_ISR_INCOHERENTE", "ALERTA",
                        "La retención de ISR no corresponde a 10% (honorarios) ni a 1.25% (RESICO) de la base; sin conceptos no se puede confirmar.",
                        "10% o 1.25% de la base", _porcentaje(tasa), "proveedor",
                        "pedir el XML para validar la retención",
                    )
                )
    return out


def _desde_cabecera(factura: Factura) -> tuple[Totales, list[Hallazgo]]:
    """Cuadre de cabecera para documentos sin conceptos (PDF, Excel, CSV).

    No inventa líneas. Comprueba que subtotal menos descuento más impuestos dé
    el total, y que el IVA implícito sea una tasa legal. Es menos de lo que se
    hace con un XML, y se dice tal cual: por eso queda una alerta.
    """
    hallazgos: list[Hallazgo] = []
    subtotal = q(factura.sub_total)
    descuento = q(factura.descuento)
    iva = q(factura.iva_trasladado)
    ieps = q(factura.ieps)
    base = subtotal - descuento
    total = base + iva + ieps - q(factura.iva_retenido) - q(factura.isr_retenido)

    calculado = Totales(
        subtotal=subtotal,
        descuento=descuento,
        base_gravada=q(base),
        iva_trasladado=iva,
        ieps=ieps,
        iva_retenido=q(factura.iva_retenido),
        isr_retenido=q(factura.isr_retenido),
        total=q(total),
    )

    if subtotal <= 0:
        hallazgos.append(
            Hallazgo(
                "FISCAL_SIN_SUBTOTAL", "BLOQUEO",
                "El documento no trae subtotal: no hay contra qué verificar el total.",
                "subtotal mayor que 0", m(subtotal), "proveedor",
                "pedir el XML o una copia legible",
            )
        )
    else:
        if abs(q(total) - q(factura.total)) > TOLERANCIA:
            hallazgos.append(
                Hallazgo(
                    "FISCAL_TOTAL", "BLOQUEO",
                    "El total no cuadra con subtotal más impuestos menos retenciones.",
                    m(total), m(factura.total), "proveedor",
                    "solicitar sustitución o corregir la captura",
                )
            )
        if iva != 0 and base > 0:
            tasa = iva / base
            if all(abs(tasa - valida) > Decimal("0.005") for valida in TASAS_VALIDAS):
                hallazgos.append(
                    Hallazgo(
                        "FISCAL_IVA_TASA", "BLOQUEO",
                        "El IVA no corresponde a 16%, 8%, 0% ni exento sobre el subtotal.",
                        "16%, 8% o 0%", f"{tasa:.2%}", "proveedor",
                        "revisar el desglose de impuestos en el XML",
                    )
                )

    hallazgos.append(
        Hallazgo(
            "FISCAL_SIN_DESGLOSE", "ALERTA",
            "Sin conceptos: solo se verificó la cabecera (subtotal, IVA y total).",
            "detalle por concepto", "sin desglose", "proveedor",
            "pedir el XML para auditar conceptos e impuestos",
        )
    )

    hallazgos.extend(_retenciones_cabecera(factura))
    hallazgos.extend(_coherencia(factura))
    return calculado, hallazgos


def _coherencia(factura: Factura) -> list[Hallazgo]:
    """Reglas de negocio que no son aritmética pura."""
    out: list[Hallazgo] = []

    if factura.forma_pago not in FORMAS_PAGO_VALIDAS:
        out.append(
            Hallazgo(
                "FISCAL_FORMA_PAGO",
                "ALERTA",
                "Forma de pago fuera del catálogo del SAT.",
                "clave 01 a 99",
                factura.forma_pago,
                "proveedor",
            )
        )

    if factura.forma_pago == "99" and factura.metodo_pago != "PPD" and factura.procedencia == "xml":
        out.append(
            Hallazgo(
                "FISCAL_FORMA_PAGO_99",
                "BLOQUEO",
                "Forma de pago 'por definir' solo es válida en PPD.",
                "PPD",
                factura.metodo_pago,
                "proveedor",
            )
        )

    if factura.metodo_pago == "PUE" and factura.forma_pago == "99":
        out.append(
            Hallazgo(
                "FISCAL_PUE_SIN_FORMA",
                "ALERTA",
                "PUE con forma de pago por definir: no se puede comprobar el pago.",
                "forma de pago concreta",
                "99",
                "proveedor",
            )
        )

    if factura.moneda != "MXN" and factura.tipo_cambio == d("1"):
        out.append(
            Hallazgo(
                "FISCAL_TIPO_CAMBIO",
                "BLOQUEO",
                "Factura en moneda extranjera con tipo de cambio 1.",
                "tipo de cambio distinto de 1",
                "1",
                "proveedor",
            )
        )

    if factura.tipo == "E" and not factura.uuid_relacionado:
        out.append(
            Hallazgo(
                "FISCAL_NOTA_SIN_ORIGEN",
                "BLOQUEO",
                "Nota de crédito sin CFDI relacionado.",
                "UUID de la factura original",
                "vacío",
                "proveedor",
            )
        )

    return out
