"""Libro de IVA del mes: causado al cobro, acreditable por pago y REP.

Reglas H1-F2 (aprobadas por Ángel el 27-dic-2026, con correcciones del dictamen
H1-F2 de dev_auditor), con aritmética exacta en centavos:

- **IVA causado**: PPD emitidas por los documentos de su REP y PUE emitidas por
  cobro conciliado en banco; si factura y cobro son de meses distintos se causa
  en el mes del cobro. Una PUE sin cobro conciliado se decide por ausencia de
  cobros reales (no de eventos: las notas también son eventos, H-1): con
  extracto del mes que cubra realmente el mes, forma bancaria y mes terminado
  queda pendiente; si no, se causa en el mes de la factura con aviso.
- **IVA acreditable PUE**: se acredita en el mes del pago conciliado y en
  proporción a lo pagado; sin pago queda en ``pendiente_pue``. La cobertura del
  mes se mide con la unión de extractos de todas las cuentas: debe empezar y
  terminar a no más de 5 días de las orillas del mes y no dejar huecos de más
  de 5 días (H-2); un extracto de otro mes que solo toca un día no cubre el mes.
- **Venta PUE en efectivo**: causa el IVA completo en el mes de la factura,
  conforme a LIVA art. 1-B; el depósito conciliado es solo evidencia y, si es
  parcial, posterior o no coincide, deja aviso sin cambiar mes ni monto (H-6).
- **IVA acreditable PPD**: se acredita en el mes del pago del REP, en
  proporción al importe pagado, con acumulado por factura; las notas
  relacionadas reducen primero el saldo. El estatus del REP (sin consultar,
  vigente, cancelado, no encontrado) se evalúa con sat_estatus_rep; las fechas
  de consulta se comparan en hora de México (ZONA_MEXICO, H-4).
- **Efectivo (LISR art. 27 fr. III)**: la regla de efectivo y el bloqueo de
  combustible aplican solo a la forma 01; las demás formas no bancarias siguen
  la regla general y, en PUE recibida, solo acreditan con pago conciliado (H-3).
- **Moneda extranjera**: el libro solo procesa MXN; lo demás se lista en
  ``excluidas`` con su motivo.
- **Evidencia y cuadre**: cada fila trae factura, concepto (cuando aplica) y pago
  REP (cuando es PPD). El cuadre (H-5) calcula lo esperado por separado (por
  bloque y por factura: causado/acreditado acumulado + no acreditable +
  pendiente + notas = IVA de cabecera) y compara contra las filas del libro.
- **Respaldo bancario**: si un REP se concilió contra un movimiento del estado
  de cuenta (ver ``banco.py``), la fila lo muestra en ``pago.respaldo_bancario``
  y el cuadre cuenta los pagos del periodo con y sin respaldo.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

import iva_huella
from calendario_cierre import ZONA_MEXICO
from dinero import CERO, q

CENTAVO_ENTERO = Decimal("0.01")
TOLERANCIA_IVA = Decimal("0.01")
GRUPOS_BASE = (
    "16%", "8%", "0%", "exento", "no_objeto",
    "objeto_imp_03", "objeto_imp_04",
    "sin_desglose", "ajuste_cabecera",
)
# Formas de pago del SAT que pueden tener respaldo en un estado de cuenta
# bancario: cheque, transferencia, tarjetas e intermediario de pagos. Efectivo,
# monedero, vales, dación en pago, compensación, etc. no se pueden comprobar
# contra el banco y por eso no se presume su pago (caso 14).
FORMAS_PAGO_BANCO = {"02", "03", "04", "28", "29", "31"}


def _estatus_cancelado(estatus: object) -> bool:
    """Acepta las formas ``cancelada`` y ``cancelado`` (y variantes con espacio)."""
    return str(estatus or "").strip().lower().startswith("cancelad")


def _cargos(valor: Decimal) -> int:
    """Convierte un importe a centavos enteros con redondeo half-up."""
    return int((q(valor) * 100).to_integral_value())


def _monto(centavos: int) -> Decimal:
    return (Decimal(centavos) / Decimal(100)).quantize(CENTAVO_ENTERO)


def _fmt(centavos: int) -> str:
    return format(_monto(centavos), "f")


def _repartir(total_centavos: int, pesos: dict[str, int]) -> dict[str, int]:
    """Reparte ``total_centavos`` entre grupos proporcional a sus pesos (centavos).

    Usa el método del mayor residuo con Fraction para no perder centavos. Si el
    total es negativo, se reparte su valor absoluto y se devuelve con signo.
    """
    peso_total = sum(pesos.values())
    if peso_total <= 0 or total_centavos == 0:
        return {grupo: 0 for grupo in pesos}
    signo = -1 if total_centavos < 0 else 1
    objetivo = abs(total_centavos)
    partes: dict[str, int] = {}
    residuos: list[tuple[Fraction, str]] = []
    for grupo, peso in pesos.items():
        exacto = Fraction(objetivo * peso, peso_total)
        base = exacto.numerator // exacto.denominator
        partes[grupo] = base
        residuos.append((exacto - base, grupo))
    restante = objetivo - sum(partes.values())
    residuos.sort(key=lambda par: (-par[0], list(pesos).index(par[1])))
    for indice in range(restante):
        grupo = residuos[indice % len(residuos)][1]
        partes[grupo] += 1
    return {grupo: signo * valor for grupo, valor in partes.items()}


def _intervalo_mes(anio: int, mes: int) -> tuple[date, date]:
    if not (2000 <= anio <= 2100) or not (1 <= mes <= 12):
        raise ValueError("El periodo debe ser un año entre 2000 y 2100 y un mes entre 1 y 12.")
    inicio = date(anio, mes, 1)
    siguiente = date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1)
    return inicio, siguiente - timedelta(days=1)


def _grupo(concepto: dict) -> tuple[str, bool]:
    objeto = str(concepto.get("objeto_imp") or "").strip()
    if objeto == "01":
        return "no_objeto", False
    if objeto == "03":
        return "objeto_imp_03", False
    if objeto == "04":
        return "objeto_imp_04", False
    if concepto["iva_exento"]:
        return "exento", False
    tasa = Decimal(concepto["tasa_iva"])
    if tasa == Decimal("0.16"):
        return "16%", False
    if tasa == Decimal("0.08"):
        return "8%", False
    if tasa == Decimal("0"):
        return "0%", False
    etiqueta = format((tasa * 100).normalize(), "f")
    return f"{etiqueta}%", True


def _sin_iva_desglosado(objeto_imp: object) -> bool:
    """ObjetoImp 01, 03 y 04 no trasladan IVA al libro."""
    return str(objeto_imp or "").strip() in ("01", "03", "04")


def _esquema_factura(factura: dict, conceptos: list[dict]) -> dict:
    """Desglose positivo por concepto (más ajuste de cabecera si hace falta)."""
    base_decl = q(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))
    iva_decl = q(Decimal(factura["iva_trasladado"]))
    if not conceptos:
        fila = {
            "grupo": "sin_desglose", "tasa": None, "concepto_id": None,
            "clave_prod_serv": None, "descripcion": "Cabecera sin conceptos",
            "base": base_decl, "iva": iva_decl, "revisar": True,
            "motivo": "La factura no tiene conceptos; se usa la cabecera.",
            "origen": "sin_desglose",
        }
        return {
            "base_decl": base_decl, "iva_decl": iva_decl, "filas": [fila],
            "ajuste": None, "sin_desglose": True, "no_cuadra": True,
            "motivo_no_cuadre": "sin conceptos: se usó la cabecera",
        }

    filas: list[dict] = []
    suma_base = CERO
    suma_iva = CERO
    for concepto in conceptos:
        base = q(Decimal(concepto["importe"]))
        tasa = Decimal(concepto["tasa_iva"])
        sin_iva = _sin_iva_desglosado(concepto.get("objeto_imp"))
        iva = CERO if (concepto["iva_exento"] or sin_iva) else q(base * tasa)
        grupo, tasa_rara = _grupo(concepto)
        filas.append({
            "grupo": grupo,
            "tasa": format(tasa, "f"),
            "concepto_id": int(concepto["id"]),
            "clave_prod_serv": concepto["clave_prod_serv"],
            "descripcion": concepto["descripcion"],
            "base": base,
            "iva": iva,
            "revisar": tasa_rara,
            "motivo": "Tasa de IVA fuera de 0%, 8% y 16%." if tasa_rara else None,
            "origen": "concepto",
        })
        suma_base += base
        suma_iva += iva

    diferencia_base = q(base_decl - suma_base)
    diferencia_iva = q(iva_decl - suma_iva)
    ajuste = None
    no_cuadra = diferencia_base != CERO or abs(diferencia_iva) > TOLERANCIA_IVA
    motivo_no_cuadre = None
    if diferencia_base == CERO and CERO < abs(diferencia_iva) <= TOLERANCIA_IVA:
        ajuste = {
            "grupo": "ajuste_cabecera", "tasa": None, "concepto_id": None,
            "clave_prod_serv": None, "descripcion": "Ajuste de IVA por tolerancia de 0.01",
            "base": diferencia_base, "iva": diferencia_iva, "revisar": False,
            "motivo": "Diferencia de IVA de hasta 0.01 entre conceptos y cabecera; se usa el IVA declarado.",
            "origen": "ajuste_cabecera",
        }
    elif no_cuadra:
        ajuste = {
            "grupo": "ajuste_cabecera", "tasa": None, "concepto_id": None,
            "clave_prod_serv": None, "descripcion": "Ajuste entre conceptos y cabecera",
            "base": diferencia_base, "iva": diferencia_iva, "revisar": True,
            "motivo": "La suma de conceptos no coincide con la cabecera de la factura.",
            "origen": "ajuste_cabecera",
        }
        motivo_no_cuadre = (
            f"diferencia de base {format(diferencia_base, 'f')} e IVA {format(diferencia_iva, 'f')} "
            "entre conceptos y cabecera"
        )
    return {
        "base_decl": base_decl, "iva_decl": iva_decl, "filas": filas,
        "ajuste": ajuste, "sin_desglose": False, "no_cuadra": no_cuadra,
        "motivo_no_cuadre": motivo_no_cuadre,
    }


def _fila_final(
    factura: dict,
    fila: dict,
    *,
    signo: int,
    contraparte_rfc: str,
    contraparte_nombre: str | None,
    momento: str,
    tratamiento: str | None = None,
    motivo_tratamiento: str = "",
    pago: dict | None = None,
    origen: str | None = None,
) -> dict:
    revisar = bool(fila["revisar"])
    motivo = fila.get("motivo")
    if motivo_tratamiento:
        motivo = f"{motivo} {motivo_tratamiento}".strip() if motivo else motivo_tratamiento
    return {
        "factura_id": str(factura["id"]),
        "factura_uuid": factura["uuid_cfdi"],
        "tipo": factura["tipo"],
        "signo": signo,
        "fecha_factura": factura["fecha"].isoformat(),
        "metodo_pago": factura["metodo_pago"],
        "rfc_contraparte": contraparte_rfc,
        "nombre_contraparte": contraparte_nombre,
        "grupo": fila["grupo"],
        "tasa": fila.get("tasa"),
        "concepto_id": fila.get("concepto_id"),
        "clave_prod_serv": fila.get("clave_prod_serv"),
        "descripcion": fila.get("descripcion"),
        "base": _fmt(signo * _cargos(fila["base"])),
        "iva": _fmt(signo * _cargos(fila["iva"])),
        "origen": origen or fila["origen"],
        "revisar": revisar,
        "motivo": motivo or None,
        "momento": momento,
        "tratamiento": tratamiento,
        "pago": pago,
    }


def _resumen(rows: list[dict]) -> dict:
    grupos: dict[str, dict] = {}
    total_base = 0
    total_iva = 0
    for fila in rows:
        grupo = fila["grupo"]
        datos = grupos.setdefault(grupo, {"base": 0, "iva": 0, "facturas": set(), "filas": 0})
        datos["base"] += _cargos(Decimal(fila["base"]))
        datos["iva"] += _cargos(Decimal(fila["iva"]))
        datos["facturas"].add(fila["factura_uuid"])
        datos["filas"] += 1
        total_base += _cargos(Decimal(fila["base"]))
        total_iva += _cargos(Decimal(fila["iva"]))
    orden = [g for g in GRUPOS_BASE if g in grupos] + sorted(g for g in grupos if g not in GRUPOS_BASE)
    return {
        "total_base": _fmt(total_base),
        "total_iva": _fmt(total_iva),
        "por_tasa": {
            grupo: {
                "base": _fmt(grupos[grupo]["base"]),
                "iva": _fmt(grupos[grupo]["iva"]),
                "facturas": len(grupos[grupo]["facturas"]),
                "filas": grupos[grupo]["filas"],
            }
            for grupo in orden
        },
        "filas": rows,
    }


def _conceptos_por_factura(con, ids: list) -> dict:
    if not ids:
        return {}
    filas = con.execute(
        """
        SELECT id, factura_id, clave_prod_serv, clave_unidad, objeto_imp, descripcion,
               cantidad, valor_unitario, descuento, tasa_iva, iva_exento, tasa_ieps, importe
          FROM conceptos WHERE factura_id = ANY(%s) ORDER BY factura_id, id
        """,
        (list(ids),),
    ).fetchall()
    salida: dict = {}
    for fila in filas:
        salida.setdefault(fila["factura_id"], []).append(fila)
    return salida


_SQL_FACTURA = """
    SELECT id, uuid_cfdi, tipo, fecha, metodo_pago, forma_pago, rfc_emisor, nombre_emisor,
           rfc_receptor, moneda, subtotal, descuento, iva_trasladado, total, estatus_sat,
           uuid_relacionado, lugar_expedicion
      FROM facturas
"""


def _pago_publico(docto: dict, respaldo_bancario: dict | None = None) -> dict:
    return {
        "uuid_rep": docto["uuid_rep"],
        "fecha_pago": docto["fecha_pago"].isoformat(),
        "forma_pago": docto["forma_pago"],
        "num_parcialidad": int(docto["num_parcialidad"]),
        "imp_pagado": format(q(Decimal(docto["imp_pagado"])), "f"),
        "moneda_dr": docto["moneda_dr"],
        "saldo_insoluto": format(q(Decimal(docto["saldo_insoluto"])), "f"),
        "respaldo_bancario": respaldo_bancario,
    }


def _respaldo_bancario_por_rep(con) -> dict[str, dict]:
    """Movimientos bancarios conciliados contra cada REP, para colgarlos del pago."""
    respaldo: dict[str, dict] = {}
    for fila in con.execute(
        """
        SELECT cp.uuid_rep, cb.id AS conciliacion_id, cb.origen, cb.conciliado_en,
               m.id AS movimiento_id, m.fecha, m.tipo, m.importe, m.moneda, m.referencia,
               m.descripcion, cu.banco, cu.nombre AS cuenta_nombre, cu.cuenta
          FROM conciliaciones_bancarias cb
          JOIN movimientos_bancarios m ON m.id = cb.movimiento_id
          JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id
          JOIN complementos_pago cp ON cp.id = cb.objetivo_id
         WHERE cb.tipo_objetivo = 'rep'
        """
    ).fetchall():
        respaldo[fila["uuid_rep"]] = {
            "conciliado": True,
            "conciliacion_id": str(fila["conciliacion_id"]),
            "origen": fila["origen"],
            "movimiento_id": str(fila["movimiento_id"]),
            "fecha_movimiento": fila["fecha"].isoformat(),
            "tipo_movimiento": fila["tipo"],
            "importe_movimiento": _fmt(_cargos(Decimal(fila["importe"]))),
            "moneda": fila["moneda"],
            "referencia": fila["referencia"],
            "descripcion": (fila["descripcion"] or "")[:200],
            "banco": fila["banco"],
            "cuenta_nombre": fila["cuenta_nombre"],
            "cuenta": fila["cuenta"],
            "conciliado_en": fila["conciliado_en"].isoformat(),
        }
    return respaldo


def _asignacion_acumulada(
    pagado: Decimal,
    total: Decimal,
    base_decl: Decimal,
    iva_decl: Decimal,
    base_pesos: dict[str, int],
    iva_pesos: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    """Reparte lo pagado acumulado entre grupos, con el método del mayor residuo."""
    if pagado <= CERO or total <= CERO:
        return {g: 0 for g in base_pesos}, {g: 0 for g in iva_pesos}
    aplicado = min(pagado, total)
    base_objetivo = _cargos((aplicado * base_decl) / total)
    iva_objetivo = _cargos((aplicado * iva_decl) / total)
    return (
        _repartir(base_objetivo, base_pesos),
        _repartir(iva_objetivo, iva_pesos),
    )


# ---------------------------------------------------------------------------
# Reglas H1-F2 aprobadas por Ángel el 27-dic-2026 (motor de IVA y REP)
# ---------------------------------------------------------------------------

# Combustibles para LISR art. 27 fr. III: la familia 15101500 a 15101515 más
# las claves aprobadas. Se deja 83101601 fuera a propósito (gas natural de red).
COMBUSTIBLES_RANGO = (15101500, 15101515)
COMBUSTIBLES_CLAVES = frozenset({
    "15111510",  # gas LP
    "15111501",  # propano
    "15111512",  # gas natural
    "15111511",  # GNL
    "15101801",  # biodiésel
    "78181701",  # servicios de abastecimiento de combustible a vehículos
})
COMBUSTIBLES_FUERA = frozenset({"83101601"})
LIMITE_EFECTIVO = Decimal("2000.00")

# Rangos de códigos postales de municipios de la región fronteriza norte y sur
# (Decretos de estímulos fiscales; se usan solo como control con aviso y no
# recalculan la tasa del CFDI). Lista ampliable.
FRONTERA_RANGOS_CP = (
    (21000, 22999),  # Baja California (Tijuana, Mexicali, Tecate, Ensenada y resto del estado incluidos en el decreto)
    (26000, 26999),  # Coahuila (Piedras Negras, Ciudad Acuña, etc.)
    (31500, 33999),  # Chihuahua (Juárez, Ojinaga, etc.)
    (33000, 33999),  # Chihuahua (franja fronteriza)
    (84000, 84999),  # Sonora (Nogales, Agua Prieta, San Luis Río Colorado, etc.)
    (87000, 88999),  # Tamaulipas (Nuevo Laredo, Reynosa, Matamoros, etc.)
    (29000, 30999),  # Chiapas (Tapachula, Suchiate, etc.)
    (86000, 86999),  # Tabasco (Tenosique, Balancán, etc.)
    (77000, 77999),  # Quintana Roo (zona fronteriza sur)
)


def _es_combustible(conceptos: list[dict]) -> bool:
    for concepto in conceptos or []:
        clave = str(concepto.get("clave_prod_serv") or "").strip()
        if not clave or clave in COMBUSTIBLES_FUERA:
            continue
        if clave in COMBUSTIBLES_CLAVES:
            return True
        if clave.isdigit() and COMBUSTIBLES_RANGO[0] <= int(clave) <= COMBUSTIBLES_RANGO[1]:
            return True
    return False


def _tiene_tasa_8(conceptos: list[dict]) -> bool:
    for concepto in conceptos or []:
        objeto = str(concepto.get("objeto_imp") or "").strip()
        if concepto.get("iva_exento") or objeto in ("01", "03", "04"):
            continue
        try:
            if Decimal(str(concepto.get("tasa_iva") or "0")) == Decimal("0.08"):
                return True
        except Exception:
            continue
    return False


def _cp_fronterizo(cp: str) -> bool:
    limpio = "".join(ch for ch in str(cp or "") if ch.isdigit())
    if len(limpio) != 5:
        return False
    numero = int(limpio)
    return any(desde <= numero <= hasta for desde, hasta in FRONTERA_RANGOS_CP)


def _frontera_verificada(factura: dict, conceptos: list[dict], lado: str) -> tuple[bool, str | None]:
    if lado == "emitida":
        return False, "la empresa emisora no tiene registrado en el sistema el aviso de estímulo presentado"
    cp = str(factura.get("lugar_expedicion") or "").strip()
    if not cp:
        return False, "la factura no trae el lugar de expedición del emisor"
    if not _cp_fronterizo(cp):
        return False, f"el lugar de expedición {cp} no está en la lista de región fronteriza"
    if factura["fecha"].year != 2026:
        return False, "no se pudo comprobar la vigencia del decreto para la fecha del CFDI"
    for concepto in conceptos or []:
        texto = str(concepto.get("descripcion") or "").lower()
        clave = str(concepto.get("clave_prod_serv") or "")
        if any(palabra in texto for palabra in ("inmueble", "arrendamiento de inmueble", "intangible", "servicio digital")) or clave.startswith("43"):
            return False, "el concepto puede estar excluido del estímulo (inmuebles, intangibles o servicios digitales)"
    return True, None


def _info_rep(rep: dict, consultas_rep: dict[str, list[dict]]) -> dict:
    """Clasifica el estatus del REP según REP-3, REP-4 y REP-5."""
    estado = str(rep.get("estatus_sat") or "").strip().lower()
    if not estado:
        return {"clase": "sin_consultar", "vigente": True, "aviso": "rep_estatus_sin_consultar"}
    if estado.startswith("cancelad"):
        return {"clase": "cancelado", "vigente": False, "aviso": "rep_cancelado"}
    if estado.startswith("no_encontrado"):
        dias = set()
        for consulta in consultas_rep.get(str(rep.get("complemento_id")), []):
            if str(consulta.get("estado") or "").lower().startswith("no_encontrado"):
                fecha = consulta.get("consultado_en")
                try:
                    if isinstance(fecha, datetime):
                        momento = fecha if fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)
                        dias.add(momento.astimezone(ZONA_MEXICO).date())
                    elif hasattr(fecha, "date"):
                        dias.add(fecha.date())
                    else:
                        dias.add(fecha)
                except Exception:
                    continue
        if len(dias) >= 2:
            return {"clase": "no_encontrado_reiterado", "vigente": False, "aviso": "rep_no_encontrado_reiterado"}
        return {"clase": "no_encontrado_primera", "vigente": True, "aviso": "rep_no_encontrado_primera"}
    return {"clase": "vigente", "vigente": True, "aviso": None}


def _pesos_esquema(esquema: dict) -> tuple[dict[str, int], dict[str, int], dict[str, dict], list[dict]]:
    filas_grupo = esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else [])
    base_pesos: dict[str, int] = {}
    iva_pesos: dict[str, int] = {}
    grupo_info: dict[str, dict] = {}
    for fila in filas_grupo:
        grupo = fila["grupo"]
        base_pesos[grupo] = base_pesos.get(grupo, 0) + _cargos(fila["base"])
        iva_pesos[grupo] = iva_pesos.get(grupo, 0) + _cargos(fila["iva"])
        info = grupo_info.setdefault(grupo, {"tasa": fila.get("tasa"), "revisar": False, "motivo": None, "origen": fila.get("origen")})
        if fila["revisar"]:
            info["revisar"] = True
            info["motivo"] = info["motivo"] or fila.get("motivo")
    return base_pesos, iva_pesos, grupo_info, filas_grupo


def _normalizar_pesos(
    base_pesos: dict[str, int], iva_pesos: dict[str, int], grupo_info: dict[str, dict],
    base_decl: Decimal, iva_decl: Decimal,
) -> tuple[dict[str, int], dict[str, int], dict[str, dict]]:
    if iva_pesos and sum(iva_pesos.values()) != _cargos(iva_decl):
        base_pesos = {g: 0 for g in base_pesos}
        iva_pesos = {g: 0 for g in iva_pesos}
        base_pesos["ajuste_cabecera"] = _cargos(base_decl)
        iva_pesos["ajuste_cabecera"] = _cargos(iva_decl)
        grupo_info = dict(grupo_info)
        grupo_info["ajuste_cabecera"] = {"tasa": None, "revisar": True, "motivo": "Ajuste de cabecera."}
    return base_pesos, iva_pesos, grupo_info


def _filas_delta(
    factura: dict, *,
    prev_b: dict[str, int], prev_i: dict[str, int],
    cur_b: dict[str, int], cur_i: dict[str, int],
    grupo_info: dict[str, dict], contraparte_rfc: str, contraparte_nombre: str | None,
    momento: str, origen: str, descripcion: str,
    tratamiento: str | None = None, motivo_tratamiento: str = "",
    pago: dict | None = None, conservar_origen_grupo: bool = False,
) -> list[dict]:
    filas: list[dict] = []
    for grupo in cur_b:
        delta_base = cur_b.get(grupo, 0) - prev_b.get(grupo, 0)
        delta_iva = cur_i.get(grupo, 0) - prev_i.get(grupo, 0)
        if delta_base == 0 and delta_iva == 0:
            continue
        info = grupo_info.get(grupo, {"tasa": None, "revisar": False, "motivo": None})
        origen_fila = info.get("origen") if conservar_origen_grupo and info.get("origen") else origen
        fila = {
            "grupo": grupo, "tasa": info["tasa"], "concepto_id": None,
            "clave_prod_serv": None, "descripcion": descripcion,
            "base": _monto(delta_base), "iva": _monto(delta_iva),
            "revisar": info["revisar"], "motivo": info["motivo"], "origen": origen_fila,
        }
        filas.append(_fila_final(
            factura, fila, signo=1,
            contraparte_rfc=contraparte_rfc, contraparte_nombre=contraparte_nombre,
            momento=momento, tratamiento=tratamiento, motivo_tratamiento=motivo_tratamiento,
            pago=pago, origen=origen_fila,
        ))
    return filas


def _filas_nota(exceso_c: int, total_nota_c: int, nota: dict, esquema_nota: dict) -> list[dict]:
    """Filas negativas de una nota por la parte que excede el saldo (o completa)."""
    base_pesos, iva_pesos, grupo_info, filas_grupo = _pesos_esquema(esquema_nota)
    if exceso_c == total_nota_c:
        return [
            _fila_final(
                nota, fila, signo=-1,
                contraparte_rfc=nota["rfc_receptor"] if nota.get("rfc_emisor") else nota["rfc_emisor"],
                contraparte_nombre=None, momento="factura", origen="nota_credito",
            )
            for fila in filas_grupo
        ]
    proporcion = Decimal(exceso_c) / Decimal(total_nota_c)
    base_objetivo = _cargos(esquema_nota["base_decl"] * proporcion)
    iva_objetivo = _cargos(esquema_nota["iva_decl"] * proporcion)
    base_dist = _repartir(base_objetivo, base_pesos)
    iva_dist = _repartir(iva_objetivo, iva_pesos)
    contraparte = nota["rfc_receptor"] if nota.get("rfc_emisor") else nota["rfc_emisor"]
    filas: list[dict] = []
    for grupo in base_pesos:
        if base_dist.get(grupo, 0) == 0 and iva_dist.get(grupo, 0) == 0:
            continue
        info = grupo_info.get(grupo, {"tasa": None, "revisar": False, "motivo": None})
        fila = {
            "grupo": grupo, "tasa": info["tasa"], "concepto_id": None,
            "clave_prod_serv": None,
            "descripcion": "Nota de crédito: excedente sobre el saldo pendiente",
            "base": _monto(base_dist.get(grupo, 0)), "iva": _monto(iva_dist.get(grupo, 0)),
            "revisar": info["revisar"], "motivo": info["motivo"], "origen": "nota_credito",
        }
        filas.append(_fila_final(
            nota, fila, signo=-1, contraparte_rfc=contraparte, contraparte_nombre=None,
            momento="factura", origen="nota_credito",
        ))
    return filas


def _procesar_timeline(
    factura: dict,
    esquema: dict,
    eventos: list[dict],
    *,
    lado: str,
    anio: int,
    mes: int,
    contraparte_rfc: str,
    contraparte_nombre: str | None,
    tratamiento: str = "acreditable",
    motivo_tratamiento: str = "",
) -> dict:
    """Aplica notas y pagos en orden cronológico (nota antes que pago el mismo día).

    Devuelve ``filas`` como tuplas (destino, fila_final) solo del mes consultado;
    ``destino`` es ``cred``, ``nocred`` o ``nota_exceso``. También devuelve el
    estado acumulado al corte y las notas que redujeron saldo.
    """
    total = q(Decimal(factura["total"]))
    base_decl = esquema["base_decl"]
    iva_decl = esquema["iva_decl"]
    total_c = _cargos(total)
    base_decl_c = _cargos(base_decl)
    iva_decl_c = _cargos(iva_decl)
    base_pesos, iva_pesos, grupo_info, _ = _pesos_esquema(esquema)
    base_pesos, iva_pesos, grupo_info = _normalizar_pesos(base_pesos, iva_pesos, grupo_info, base_decl, iva_decl)

    notas_absorbidas_c = 0
    notas_base_c = 0
    notas_iva_c = 0
    cred_aplicado_c = 0
    nocred_aplicado_c = 0
    prev_cred_b = {g: 0 for g in base_pesos}
    prev_cred_i = {g: 0 for g in iva_pesos}
    prev_nocred_b = {g: 0 for g in base_pesos}
    prev_nocred_i = {g: 0 for g in iva_pesos}
    filas: list[tuple[str, dict]] = []
    notas_aplicadas: list[dict] = []
    avisos: list[dict] = []
    # Esperado del mes por origen, para el cuadre independiente de las filas (H-5).
    iva_mes_credito_ppd_c = 0
    iva_mes_nocredito_ppd_c = 0
    iva_mes_credito_pue_c = 0
    iva_mes_nocredito_pue_c = 0
    iva_mes_notas_exceso_c = 0

    ordenados = sorted(eventos, key=lambda e: (e["fecha"], 0 if e["tipo"] == "nota" else 1, e.get("secuencia", 0)))
    for evento in ordenados:
        if evento["fecha"] > date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1) - timedelta(days=1):
            continue
        es_mes = (evento["fecha"].year, evento["fecha"].month) == (anio, mes)
        if evento["tipo"] == "nota":
            nota = evento["nota"]
            nota_total_c = evento["total_c"]
            disponible = max(total_c - notas_absorbidas_c - cred_aplicado_c - nocred_aplicado_c, 0)
            absorbido = min(nota_total_c, disponible)
            exceso = nota_total_c - absorbido
            if absorbido > 0:
                proporcion = Decimal(absorbido) / Decimal(nota_total_c) if nota_total_c else CERO
                if absorbido == nota_total_c:
                    iva_abs = evento["iva_c"]
                    base_abs = evento["base_c"]
                else:
                    iva_abs = int((Decimal(evento["iva_c"]) * proporcion).to_integral_value(rounding=ROUND_HALF_UP))
                    base_abs = int((Decimal(evento["base_c"]) * proporcion).to_integral_value(rounding=ROUND_HALF_UP))
                notas_absorbidas_c += absorbido
                notas_iva_c += iva_abs
                notas_base_c += base_abs
                item = {
                    "factura_uuid": nota["uuid_cfdi"],
                    "uuid_relacionado": factura["uuid_cfdi"],
                    "fecha": nota["fecha"].isoformat(),
                    "base": format(evento["base"], "f"),
                    "iva": format(evento["iva"], "f"),
                    "total": _fmt(nota_total_c),
                    "absorbido": _fmt(absorbido),
                    "exceso": _fmt(exceso),
                    "base_absorbido": _fmt(base_abs),
                    "iva_absorbido": _fmt(iva_abs),
                    "motivo": (
                        "Nota de crédito recibida antes del pago de la PPD en el mismo mes; reduce el saldo pendiente."
                        if lado == "recibida" else
                        "Nota de crédito emitida sobre venta a crédito; reduce el saldo pendiente de cobro."
                    ),
                }
                if evento.get("vinculo_manual"):
                    item["vinculo_manual"] = True
                notas_aplicadas.append(item)
            if exceso > 0 and es_mes:
                if exceso == nota_total_c:
                    iva_exceso = _cargos(evento["esquema_nota"]["iva_decl"])
                else:
                    proporcion_exceso = Decimal(exceso) / Decimal(nota_total_c)
                    iva_exceso = _cargos(evento["esquema_nota"]["iva_decl"] * proporcion_exceso)
                iva_mes_notas_exceso_c -= iva_exceso
                for fila in _filas_nota(exceso, nota_total_c, nota, evento["esquema_nota"]):
                    # La nota de crédito ajusta la contraparte correcta según el lado.
                    contraparte = factura["rfc_receptor"] if lado == "emitida" else factura["rfc_emisor"]
                    fila["rfc_contraparte"] = contraparte
                    fila["nombre_contraparte"] = None if lado == "emitida" else nota.get("nombre_emisor")
                    filas.append(("nota_exceso", fila))
            continue

        monto_c = int(evento.get("monto_c") or 0)
        if monto_c <= 0:
            continue
        disponible = max(total_c - notas_absorbidas_c - cred_aplicado_c - nocred_aplicado_c, 0)
        aplicado = min(monto_c, disponible)
        exceso_pago = monto_c - aplicado
        creditable = bool(evento.get("creditable", True))
        if aplicado > 0:
            previo_cred = cred_aplicado_c
            previo_nocred = nocred_aplicado_c
            if creditable:
                cred_aplicado_c += aplicado
                cur_b, cur_i = _asignacion_acumulada(
                    _monto(cred_aplicado_c), total, base_decl, iva_decl, base_pesos, iva_pesos,
                )
                prev_b, prev_i = prev_cred_b, prev_cred_i
                prev_cred_b, prev_cred_i = cur_b, cur_i
                destino = "cred"
                trat, mot = tratamiento, motivo_tratamiento
            else:
                nocred_aplicado_c += aplicado
                cur_b, cur_i = _asignacion_acumulada(
                    _monto(nocred_aplicado_c), total, base_decl, iva_decl, base_pesos, iva_pesos,
                )
                prev_b, prev_i = prev_nocred_b, prev_nocred_i
                prev_nocred_b, prev_nocred_i = cur_b, cur_i
                destino = "nocred"
                trat, mot = "no_acreditable", evento.get("motivo_nocred") or motivo_tratamiento
            if es_mes:
                delta_iva_evento = sum(cur_i.values()) - sum(prev_i.values())
                if evento.get("origen") == "pago_ppd":
                    if creditable:
                        iva_mes_credito_ppd_c += delta_iva_evento
                    else:
                        iva_mes_nocredito_ppd_c += delta_iva_evento
                else:
                    if creditable:
                        iva_mes_credito_pue_c += delta_iva_evento
                    else:
                        iva_mes_nocredito_pue_c += delta_iva_evento
                pago_completo_pue = (
                    creditable and evento.get("origen") == "pago_pue"
                    and cred_aplicado_c == total_c and previo_cred == 0
                    and previo_nocred == 0 and notas_absorbidas_c == 0
                )
                if pago_completo_pue:
                    for fila_orig in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
                        filas.append((destino, _fila_final(
                            factura, fila_orig, signo=1,
                            contraparte_rfc=contraparte_rfc, contraparte_nombre=contraparte_nombre,
                            momento="pago", tratamiento=tratamiento,
                            motivo_tratamiento=motivo_tratamiento,
                            pago=evento.get("pago_publico"), origen=fila_orig["origen"],
                        )))
                else:
                    filas_pago = _filas_delta(
                        factura, prev_b=prev_b, prev_i=prev_i, cur_b=cur_b, cur_i=cur_i,
                        grupo_info=grupo_info, contraparte_rfc=contraparte_rfc,
                        contraparte_nombre=contraparte_nombre, momento="pago",
                        origen=evento.get("origen", "pago_ppd"),
                        descripcion=evento.get("descripcion") or "Pago proporcional",
                        tratamiento=trat if not creditable else tratamiento,
                        motivo_tratamiento=mot if not creditable else motivo_tratamiento,
                        pago=evento.get("pago_publico"),
                        conservar_origen_grupo=(evento.get("origen") == "pago_pue"),
                    )
                    for fila in filas_pago:
                        if not creditable:
                            fila["tratamiento"] = "no_acreditable"
                            fila["motivo"] = mot
                        filas.append((destino, fila))
        if exceso_pago > 0 and es_mes and not evento.get("sintetico"):
            tipo = evento.get("tipo_exceso") or ("ppd_pago_excede_total" if lado == "recibida" else "pue_cobro_excede_total")
            aviso = {
                "tipo": tipo,
                "factura_uuid": factura["uuid_cfdi"],
                "fecha_factura": factura["fecha"].isoformat(),
                "rfc_contraparte": contraparte_rfc,
                "nombre_contraparte": contraparte_nombre,
                "total": _fmt(total_c),
                "exceso": _fmt(exceso_pago),
                "fecha_pago": evento["fecha"].isoformat(),
            }
            if tipo == "pue_cobro_excede_total":
                base_sug = _cargos(Decimal(exceso_pago) * base_decl / Decimal(total_c)) if total_c else 0
                iva_sug = exceso_pago - base_sug
                aviso.update({
                    "mensaje": (
                        f"Factura PUE del {factura['fecha'].isoformat()} por {_fmt(total_c)}: el cobro de "
                        f"{_fmt(monto_c)} excede el total por {_fmt(exceso_pago)}; el exceso no se causa en "
                        f"automático (posible anticipo: base sugerida {_fmt(base_sug)} e IVA sugerido {_fmt(iva_sug)})."
                    ),
                    "base_sugerida": _fmt(base_sug),
                    "iva_sugerido": _fmt(iva_sug),
                })
            else:
                aviso["pagado_acumulado"] = _fmt(cred_aplicado_c + nocred_aplicado_c + exceso_pago)
                aviso["mensaje"] = (
                    f"Factura PPD del {factura['fecha'].isoformat()} por {_fmt(total_c)}: el pago excede el "
                    f"saldo pendiente por {_fmt(exceso_pago)}; el exceso no se acredita."
                )
            avisos.append(aviso)

    cred_iva_c = sum(prev_cred_i.values())
    cred_base_c = sum(prev_cred_b.values())
    nocred_iva_c = sum(prev_nocred_i.values())
    nocred_base_c = sum(prev_nocred_b.values())
    pendiente_iva_c = iva_decl_c - cred_iva_c - nocred_iva_c - notas_iva_c
    pendiente_base_c = base_decl_c - cred_base_c - nocred_base_c - notas_base_c
    return {
        "filas": filas,
        "notas_aplicadas": notas_aplicadas,
        "avisos": avisos,
        "cred_aplicado_c": cred_aplicado_c,
        "nocred_aplicado_c": nocred_aplicado_c,
        "cred_base_c": cred_base_c,
        "cred_iva_c": cred_iva_c,
        "nocred_base_c": nocred_base_c,
        "nocred_iva_c": nocred_iva_c,
        "notas_absorbidas_c": notas_absorbidas_c,
        "notas_base_c": notas_base_c,
        "notas_iva_c": notas_iva_c,
        "pendiente_base_c": pendiente_base_c,
        "pendiente_iva_c": pendiente_iva_c,
        "iva_mes_credito_ppd_c": iva_mes_credito_ppd_c,
        "iva_mes_nocredito_ppd_c": iva_mes_nocredito_ppd_c,
        "iva_mes_credito_pue_c": iva_mes_credito_pue_c,
        "iva_mes_nocredito_pue_c": iva_mes_nocredito_pue_c,
        "iva_mes_notas_exceso_c": iva_mes_notas_exceso_c,
    }


def _tolerancia_nota(
    factura: dict, nota: dict,
    num_conceptos_factura: int, num_conceptos_nota: int,
) -> bool:
    base_f = q(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))
    iva_f = q(Decimal(factura["iva_trasladado"]))
    base_n = q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"]))
    iva_n = q(Decimal(nota["iva_trasladado"]))
    base_f_c, iva_f_c = _cargos(base_f), _cargos(iva_f)
    base_n_c, iva_n_c = _cargos(base_n), _cargos(iva_n)
    if base_f_c > 0 and base_n_c > 0:
        conceptos_f = max(1, int(num_conceptos_factura or 0))
        conceptos_n = max(1, int(num_conceptos_nota or 0))
        tolerancia_doble = max(2 * base_f_c, conceptos_n * base_f_c + conceptos_f * base_n_c)
        return 2 * abs(iva_n_c * base_f_c - iva_f_c * base_n_c) <= tolerancia_doble
    return iva_f_c == 0 and iva_n_c == 0


def _pago_publico_pue(movimiento: dict, importe_c: int) -> dict:
    return {
        "uuid_rep": None,
        "fecha_pago": movimiento["fecha"].isoformat(),
        "forma_pago": None,
        "num_parcialidad": 1,
        "imp_pagado": _fmt(importe_c),
        "moneda_dr": movimiento.get("moneda") or "MXN",
        "saldo_insoluto": "0.00",
        "respaldo_bancario": {
            "conciliado": True,
            "conciliacion_id": str(movimiento.get("conciliacion_id") or ""),
            "origen": movimiento.get("origen"),
            "movimiento_id": str(movimiento.get("movimiento_id") or ""),
            "fecha_movimiento": movimiento["fecha"].isoformat(),
            "tipo_movimiento": movimiento.get("tipo"),
            "importe_movimiento": _fmt(_cargos(Decimal(movimiento.get("importe") or "0"))),
            "moneda": movimiento.get("moneda"),
            "referencia": movimiento.get("referencia"),
            "descripcion": (movimiento.get("descripcion") or "")[:200],
            "banco": movimiento.get("banco"),
            "cuenta_nombre": movimiento.get("cuenta_nombre"),
            "cuenta": movimiento.get("cuenta"),
        },
    }


def libro_iva(con, tenant_id, anio: int, mes: int, *, hoy: date | None = None) -> dict:
    """Arma el libro de IVA del mes para la empresa dada (reglas H1-F2).

    ``hoy`` permite fijar la fecha de corte para pruebas y libros reproducibles;
    por omisión se usa la fecha local del servidor.
    """
    inicio, fin = _intervalo_mes(anio, mes)
    hoy = hoy or date.today()
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ValueError("La empresa no existe.")
    rfc = empresa["rfc"]
    tenant_txt = str(tenant_id)

    extractos_cache: dict[tuple[int, int], bool] = {}

    def hay_estado_cuenta(anio_m: int, mes_m: int) -> bool:
        """Cobertura real del mes por la unión de extractos (H-2, opción A).

        La unión de los periodos de todas las cuentas, recortados al mes, cubre
        el mes solo si empieza a no más de 5 días de la orilla inicial, termina
        a no más de 5 días de la orilla final y no deja huecos de más de 5 días
        sin cubrir. Un hueco de 5 días pasa; uno de 6 no.
        """
        clave = (anio_m, mes_m)
        if clave not in extractos_cache:
            ini_m, fin_m = _intervalo_mes(anio_m, mes_m)
            periodos = con.execute(
                "SELECT periodo_desde, periodo_hasta FROM extractos_bancarios WHERE tenant_id = %s",
                (tenant_txt,),
            ).fetchall()
            intervalos: list[tuple[date, date]] = []
            for fila in periodos:
                desde, hasta = fila["periodo_desde"], fila["periodo_hasta"]
                if desde > hasta:
                    desde, hasta = hasta, desde
                if hasta < ini_m or desde > fin_m:
                    continue
                intervalos.append((max(desde, ini_m), min(hasta, fin_m)))
            intervalos.sort()
            fusionados: list[list[date]] = []
            for desde, hasta in intervalos:
                if not fusionados or desde > fusionados[-1][1] + timedelta(days=1):
                    fusionados.append([desde, hasta])
                elif hasta > fusionados[-1][1]:
                    fusionados[-1][1] = hasta
            cubre = bool(fusionados)
            if cubre:
                if (fusionados[0][0] - ini_m).days > 5:
                    cubre = False
                if (fin_m - fusionados[-1][1]).days > 5:
                    cubre = False
                for (_desde_prev, hasta_prev), (desde_sig, _hasta_sig) in zip(fusionados, fusionados[1:]):
                    if (desde_sig - hasta_prev).days - 1 > 5:
                        cubre = False
                        break
            extractos_cache[clave] = cubre
        return extractos_cache[clave]

    tratamientos: dict[str, tuple[str, str]] = {}
    for fila in con.execute(
        """
        SELECT f.uuid_cfdi, t.tratamiento, t.motivo
          FROM iva_tratamiento_factura t
          JOIN facturas f ON f.id = t.factura_id
         WHERE t.tenant_id = %s
        """,
        (tenant_txt,),
    ).fetchall():
        if fila["tratamiento"] == "no_acreditable":
            tratamientos[str(fila["uuid_cfdi"]).lower()] = (fila["tratamiento"], fila["motivo"] or "")

    vinculos_nota: dict[str, str] = {}
    for fila in con.execute(
        """
        SELECT n.uuid_cfdi AS nota_uuid, f.uuid_cfdi AS factura_uuid
          FROM iva_nota_vinculos v
          JOIN facturas n ON n.id = v.nota_id
          JOIN facturas f ON f.id = v.factura_id
         WHERE v.tenant_id = %s
        """,
        (tenant_txt,),
    ).fetchall():
        vinculos_nota[str(fila["nota_uuid"]).lower()] = str(fila["factura_uuid"]).lower()

    respaldo_bancario = _respaldo_bancario_por_rep(con)
    excluidas: dict[str, dict] = {}
    conceptos_no_cuadran: list[dict] = []

    def excluir(factura: dict, motivo: str) -> None:
        excluidas.setdefault(
            str(factura["uuid_cfdi"]),
            {
                "factura_uuid": factura["uuid_cfdi"],
                "fecha": factura["fecha"].isoformat(),
                "tipo": factura["tipo"],
                "moneda": factura["moneda"],
                "importe": format(q(Decimal(factura["total"])), "f"),
                "motivo": motivo,
            },
        )

    def anotar_no_cuadre(factura: dict, esquema: dict) -> None:
        if esquema["no_cuadra"]:
            conceptos_no_cuadran.append(
                {"factura_uuid": factura["uuid_cfdi"], "motivo": esquema["motivo_no_cuadre"]}
            )

    # --- exclusiones visibles del mes (canceladas o moneda extranjera) -----
    for lado, campo in (("emitida", "rfc_emisor"), ("recibida", "rfc_receptor")):
        for factura in con.execute(
            _SQL_FACTURA
            + f"""
             WHERE {campo} = %s AND fecha BETWEEN %s AND %s
               AND (lower(estatus_sat) LIKE 'cancelad%%' OR moneda <> 'MXN')
             ORDER BY fecha, uuid_cfdi
            """,
            (rfc, inicio, fin),
        ).fetchall():
            if _estatus_cancelado(factura["estatus_sat"]):
                excluir(factura, "factura cancelada ante el SAT")
            else:
                excluir(factura, f"moneda extranjera ({factura['moneda']}); el libro solo procesa MXN")

    # --- lecturas base -----------------------------------------------------
    emitidas_brutas = [dict(f) for f in con.execute(
        _SQL_FACTURA + " WHERE rfc_emisor = %s AND tipo = 'I' AND moneda = 'MXN' ORDER BY fecha, uuid_cfdi",
        (rfc,),
    ).fetchall()]
    emitidas_brutas = [f for f in emitidas_brutas if not _estatus_cancelado(f["estatus_sat"])]
    notas_emitidas = [dict(f) for f in con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_emisor = %s AND tipo = 'E' AND moneda = 'MXN' AND fecha <= %s
           AND lower(estatus_sat) NOT LIKE 'cancelad%%'
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, fin),
    ).fetchall()]
    recibidas_brutas = [dict(f) for f in con.execute(
        _SQL_FACTURA + " WHERE rfc_receptor = %s AND tipo = 'I' AND moneda = 'MXN' ORDER BY fecha, uuid_cfdi",
        (rfc,),
    ).fetchall()]
    recibidas_brutas = [f for f in recibidas_brutas if not _estatus_cancelado(f["estatus_sat"])]
    notas_recibidas = [dict(f) for f in con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_receptor = %s AND tipo = 'E' AND moneda = 'MXN' AND fecha <= %s
           AND lower(estatus_sat) NOT LIKE 'cancelad%%'
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, fin),
    ).fetchall()]

    ids_todas = [f["id"] for f in emitidas_brutas + notas_emitidas + recibidas_brutas + notas_recibidas]
    conceptos_todas = _conceptos_por_factura(con, ids_todas)

    # REP/doctos hasta el corte (para PPD emitidas y recibidas)
    doctos_por_uuid: dict[str, list[dict]] = {}
    if emitidas_brutas or recibidas_brutas:
        for docto in con.execute(
            """
            SELECT d.id AS docto_id, d.uuid_factura, d.moneda_dr, d.equivalencia, d.num_parcialidad,
                   d.imp_pagado, d.saldo_anterior, d.saldo_insoluto,
                   c.id AS complemento_id, c.uuid_rep, c.rfc_emisor, c.rfc_receptor,
                   c.fecha_pago, c.forma_pago, c.moneda AS moneda_rep, c.monto_total,
                   c.estatus_sat, c.estatus_consultado_en, c.estatus_motivo_cancelacion
              FROM doctos_pago d
              JOIN complementos_pago c ON c.id = d.complemento_id
             WHERE d.tenant_id = %s
             ORDER BY c.fecha_pago, c.uuid_rep, d.num_parcialidad, d.id
            """,
            (tenant_txt,),
        ).fetchall():
            doctos_por_uuid.setdefault(str(docto["uuid_factura"]).lower(), []).append(dict(docto))
    consultas_rep: dict[str, list[dict]] = {}
    for consulta in con.execute(
        "SELECT complemento_id, estado, consultado_en FROM sat_estatus_rep WHERE tenant_id = %s ORDER BY consultado_en",
        (tenant_txt,),
    ).fetchall():
        consultas_rep.setdefault(str(consulta["complemento_id"]), []).append(dict(consulta))

    # Conciliaciones bancarias de facturas (PUE) de la empresa
    conciliaciones_por_factura: dict[str, list[dict]] = {}
    for mov in con.execute(
        """
        SELECT c.id AS conciliacion_id, c.objetivo_id, c.origen, c.importe_objetivo, c.diferencia,
               m.id AS movimiento_id, m.fecha, m.tipo, m.importe, m.moneda, m.referencia, m.descripcion,
               cu.banco, cu.nombre AS cuenta_nombre, cu.cuenta
          FROM conciliaciones_bancarias c
          JOIN movimientos_bancarios m ON m.id = c.movimiento_id
          JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id
         WHERE c.tenant_id = %s AND c.tipo_objetivo = 'factura'
         ORDER BY m.fecha, m.id
        """,
        (tenant_txt,),
    ).fetchall():
        conciliaciones_por_factura.setdefault(str(mov["objetivo_id"]), []).append(dict(mov))

    causado_rows: list[dict] = []
    acreditable_rows: list[dict] = []
    no_acreditable_rows: list[dict] = []
    pendiente_ppd: list[dict] = []
    pendiente_pue: list[dict] = []
    pendiente_causar: list[dict] = []
    notas_ppd_aplicadas: list[dict] = []
    reclasificados_causado: list[dict] = []
    avisos: list[dict] = []
    reps_excluidos: list[dict] = []
    avisos_rep_sin_consultar: set[str] = set()
    pagos_ppd_periodo = 0
    pagos_ppd_con_respaldo = 0
    causado_esperado_iva = 0
    pue_esperado_iva = 0
    ppd_esperado_iva = 0
    facturas_no_cuadran: list[dict] = []

    def aviso_8_por_ciento(factura: dict, conceptos: list[dict], lado: str) -> None:
        concepto_fecha = factura["fecha"]
        if (concepto_fecha.year, concepto_fecha.month) != (anio, mes):
            return
        if not _tiene_tasa_8(conceptos):
            return
        verificado, motivo = _frontera_verificada(factura, conceptos, lado)
        if verificado:
            return
        avisos.append({
            "tipo": "tasa_8_sin_comprobar",
            "factura_uuid": factura["uuid_cfdi"],
            "direccion": "cobro" if lado == "emitida" else "pago",
            "fecha_factura": factura["fecha"].isoformat(),
            "rfc_contraparte": factura["rfc_receptor"] if lado == "emitida" else factura["rfc_emisor"],
            "mensaje": (
                f"Factura del {factura['fecha'].isoformat()} con IVA 8%: {motivo}. "
                "No se recalcula la tasa; se acredita el IVA del CFDI (80.00 por cada 1,000.00) con aviso para revisión del fiscalista."
            ),
        })

    def rep_aviso(docto: dict, info: dict) -> None:
        uuid_rep = str(docto["uuid_rep"])
        if info["clase"] == "sin_consultar":
            if uuid_rep in avisos_rep_sin_consultar:
                return
            avisos_rep_sin_consultar.add(uuid_rep)
            avisos.append({
                "tipo": "rep_estatus_sin_consultar",
                "factura_uuid": str(docto["uuid_factura"]),
                "uuid_rep": uuid_rep,
                "fecha_pago": docto["fecha_pago"].isoformat(),
                "mensaje": "Estatus del REP sin consultar en el SAT",
            })
        elif info["clase"] in ("no_encontrado_primera", "no_encontrado_reiterado", "cancelado"):
            avisos.append({
                "tipo": info["aviso"],
                "factura_uuid": str(docto["uuid_factura"]),
                "uuid_rep": uuid_rep,
                "fecha_pago": docto["fecha_pago"].isoformat(),
                "importe": _fmt(_cargos(Decimal(docto["imp_pagado"]))),
                "mensaje": (
                    "REP cancelado ante el SAT; su pago no se considera para el IVA."
                    if info["clase"] == "cancelado" else
                    ("REP no encontrado en el SAT en una primera consulta; se acredita con alerta hasta la segunda consulta."
                     if info["clase"] == "no_encontrado_primera" else
                     "REP no encontrado en dos consultas del SAT en fechas distintas; su pago no se considera para el IVA.")
                ),
            })
        if not info["vigente"]:
            reps_excluidos.append({
                "uuid_rep": uuid_rep,
                "factura_uuid": str(docto["uuid_factura"]),
                "fecha_pago": docto["fecha_pago"].isoformat(),
                "importe": _fmt(_cargos(Decimal(docto["imp_pagado"]))),
                "motivo": "REP cancelado ante el SAT" if info["clase"] == "cancelado" else "REP no encontrado en dos consultas del SAT",
            })

    # ------------------------------------------------------------------
    # EMITIDAS: causado al cobro (PPD por REP; PUE por banco o con aviso)
    # ------------------------------------------------------------------
    notas_emitidas_por_factura: dict[str, list[dict]] = {}
    notas_emitidas_generales: list[dict] = []
    emitidas_por_uuid = {str(f["uuid_cfdi"]).lower(): f for f in emitidas_brutas}
    for nota in notas_emitidas:
        relacionado = str(nota.get("uuid_relacionado") or "").strip().lower()
        factura_rel = emitidas_por_uuid.get(relacionado) if relacionado else None
        if factura_rel is None:
            notas_emitidas_generales.append(nota)
            continue
        if str(nota["rfc_receptor"]).strip().upper() != str(factura_rel["rfc_receptor"]).strip().upper():
            notas_emitidas_generales.append(nota)
            continue
        conceptos_nota = conceptos_todas.get(nota["id"], [])
        conceptos_fact = conceptos_todas.get(factura_rel["id"], [])
        if not _tolerancia_nota(factura_rel, nota, len(conceptos_fact), len(conceptos_nota)):
            notas_emitidas_generales.append(nota)
            continue
        if _cargos(Decimal(factura_rel["iva_trasladado"])) == 0:
            notas_emitidas_generales.append(nota)
            continue
        notas_emitidas_por_factura.setdefault(relacionado, []).append(nota)

    for factura in emitidas_brutas:
        uuid = str(factura["uuid_cfdi"])
        uuid_l = uuid.lower()
        conceptos = conceptos_todas.get(factura["id"], [])
        esquema = _esquema_factura(factura, conceptos)
        total = q(Decimal(factura["total"]))
        base_decl = esquema["base_decl"]
        iva_decl = esquema["iva_decl"]
        iva_decl_c = _cargos(iva_decl)
        total_c = _cargos(total)
        es_ppd = factura["metodo_pago"] == "PPD"
        es_pue = factura["metodo_pago"] == "PUE"
        if not es_ppd and not es_pue:
            continue
        if factura["tipo"] != "I":
            continue
        # Eventos: notas relacionadas
        eventos: list[dict] = []
        for idx, nota in enumerate(notas_emitidas_por_factura.get(uuid_l, [])):
            conceptos_nota = conceptos_todas.get(nota["id"], [])
            esquema_nota = _esquema_factura(nota, conceptos_nota)
            eventos.append({
                "tipo": "nota", "fecha": nota["fecha"], "secuencia": idx, "nota": nota,
                "esquema_nota": esquema_nota,
                "total_c": _cargos(Decimal(nota["total"])),
                "base": q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])),
                "iva": q(Decimal(nota["iva_trasladado"])),
                "base_c": _cargos(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])),
                "iva_c": _cargos(Decimal(nota["iva_trasladado"])),
            })
        # Eventos: cobros reales
        cobros_reales: list[tuple[date, str]] = []
        pago_efectivo_pue = False
        if es_ppd and iva_decl_c > 0 or es_ppd:
            for docto in doctos_por_uuid.get(uuid_l, []):
                if str(docto["rfc_emisor"]).strip().upper() != str(factura["rfc_emisor"]).strip().upper():
                    continue
                if str(docto["rfc_receptor"]).strip().upper() != str(factura["rfc_receptor"]).strip().upper():
                    continue
                info = _info_rep(docto, consultas_rep)
                if docto["fecha_pago"] <= fin and (docto["fecha_pago"].year, docto["fecha_pago"].month) == (anio, mes):
                    rep_aviso(docto, info)
                if not info["vigente"]:
                    continue
                monto_c = _cargos(Decimal(docto["imp_pagado"]))
                if monto_c <= 0:
                    continue
                eventos.append({
                    "tipo": "pago", "fecha": docto["fecha_pago"], "secuencia": len(eventos),
                    "monto_c": monto_c, "creditable": True,
                    "origen": "pago_ppd", "descripcion": "Cobro PPD proporcional",
                    "pago_publico": _pago_publico(docto, respaldo_bancario.get(str(docto["uuid_rep"]))),
                })
                cobros_reales.append((docto["fecha_pago"], "ppd"))
        elif es_pue:
            forma_pue = str(factura["forma_pago"] or "").strip()
            if iva_decl_c > 0 and forma_pue == "01":
                # H-6: venta PUE en efectivo. Causa el IVA completo en el mes de
                # la factura; los depósitos conciliados son evidencia y aviso,
                # nunca cobros parciales o posteriores que muevan el IVA.
                mes_fact = (factura["fecha"].year, factura["fecha"].month)
                depositos: list[tuple[dict, int]] = []
                for mov in conciliaciones_por_factura.get(str(factura["id"]), []):
                    if mov["tipo"] != "abono":
                        continue
                    importe_c = _cargos(Decimal(mov["importe_objetivo"]) - Decimal(mov["diferencia"]))
                    if importe_c > 0:
                        depositos.append((mov, importe_c))
                mismo_mes = [par for par in depositos if (par[0]["fecha"].year, par[0]["fecha"].month) == mes_fact]
                posteriores = [par for par in depositos if (par[0]["fecha"].year, par[0]["fecha"].month) > mes_fact]
                anteriores = [par for par in depositos if (par[0]["fecha"].year, par[0]["fecha"].month) < mes_fact]
                importe_mismo = sum(imp for _, imp in mismo_mes)
                importe_total = sum(imp for _, imp in depositos)
                exacto = bool(mismo_mes) and not posteriores and not anteriores and importe_mismo == total_c
                evento_publico = None
                if exacto and len(mismo_mes) == 1:
                    evento_publico = _pago_publico_pue(mismo_mes[0][0], total_c)
                eventos.append({
                    "tipo": "pago", "fecha": factura["fecha"], "secuencia": len(eventos),
                    "monto_c": total_c, "creditable": True, "origen": "pago_pue",
                    "sintetico": True,
                    "descripcion": "Causado PUE en efectivo en el mes de la venta",
                    "pago_publico": evento_publico,
                })
                pago_efectivo_pue = True
                if mes_fact == (anio, mes) and not exacto:
                    if not depositos:
                        situacion = "no hay depósito conciliado en banco"
                    elif posteriores and not mismo_mes:
                        if importe_total == total_c and not anteriores:
                            situacion = "el depósito conciliado es posterior a la venta"
                        else:
                            situacion = (
                                f"el depósito conciliado es posterior a la venta y no coincide con el total "
                                f"({_fmt(importe_total)} de {_fmt(total_c)})"
                            )
                    elif mismo_mes and importe_mismo < total_c and not anteriores and importe_total == importe_mismo:
                        situacion = (
                            f"el depósito conciliado es parcial ({_fmt(importe_mismo)} de {_fmt(total_c)})"
                        )
                    else:
                        situacion = (
                            f"el depósito conciliado no coincide con el total "
                            f"({_fmt(importe_total)} de {_fmt(total_c)})"
                        )
                    avisos.append({
                        "tipo": "pue_sin_cobro_confirmado",
                        "factura_uuid": uuid,
                        "direccion": "cobro",
                        "bloque": "causado",
                        "fecha_factura": factura["fecha"].isoformat(),
                        "rfc_contraparte": factura["rfc_receptor"],
                        "base": format(base_decl, "f"),
                        "iva": format(iva_decl, "f"),
                        "total": format(total, "f"),
                        "fecha_corte": fin.isoformat(),
                        "depositos_conciliados": [
                            {"fecha": mov["fecha"].isoformat(), "importe": _fmt(imp)}
                            for mov, imp in depositos
                        ],
                        "mensaje": (
                            f"Factura PUE emitida en efectivo del {factura['fecha'].isoformat()} por "
                            f"{_fmt(total_c)}: {situacion}. El IVA de {format(iva_decl, 'f')} se causa completo "
                            "en el mes de la venta; el depósito bancario es solo evidencia y no cambia el mes "
                            "ni el monto del IVA causado."
                        ),
                    })
            else:
                for mov in conciliaciones_por_factura.get(str(factura["id"]), []):
                    if mov["tipo"] != "abono":
                        continue
                    importe_c = _cargos(Decimal(mov["importe_objetivo"]) - Decimal(mov["diferencia"]))
                    if importe_c <= 0:
                        continue
                    eventos.append({
                        "tipo": "pago", "fecha": mov["fecha"], "secuencia": len(eventos),
                        "monto_c": importe_c, "creditable": True,
                        "origen": "pago_pue", "descripcion": "Cobro PUE conciliado en banco",
                        "pago_publico": _pago_publico_pue(mov, importe_c),
                    })
                    cobros_reales.append((mov["fecha"], "pue"))
        # PUE con IVA: si no hay cobro real (aunque haya notas), decidir si se causa con aviso o queda pendiente.
        # H-1: la ausencia de cobros se mide por cobros reales, no por eventos (las notas también son eventos).
        if es_pue and iva_decl_c > 0 and not cobros_reales and not pago_efectivo_pue:
            mes_fact = (factura["fecha"].year, factura["fecha"].month)
            forma = str(factura["forma_pago"] or "").strip()
            mes_en_curso = mes_fact >= (hoy.year, hoy.month)
            causa_con_aviso = False
            motivo_aviso = ""
            if mes_en_curso:
                causa_con_aviso = True
                motivo_aviso = "el mes de la factura aún no termina"
            elif forma not in FORMAS_PAGO_BANCO:
                causa_con_aviso = True
                motivo_aviso = f"la forma de pago {forma or '(vacía)'} no pasa por banco"
            elif not hay_estado_cuenta(mes_fact[0], mes_fact[1]):
                causa_con_aviso = True
                motivo_aviso = (
                    f"falta estado de cuenta de {mes_fact[0]:04d}-{mes_fact[1]:02d} "
                    "o no cubre el mes (orillas y huecos de máximo 5 días)"
                )
            if causa_con_aviso:
                eventos.append({
                    "tipo": "pago", "fecha": factura["fecha"], "secuencia": len(eventos),
                    "monto_c": total_c, "creditable": True, "origen": "pago_pue",
                    "sintetico": True,
                    "descripcion": "Causado PUE con aviso (sin cobro conciliado)",
                    "pago_publico": None,
                })
                if mes_fact == (anio, mes):
                    avisos.append({
                        "tipo": "pue_sin_cobro_confirmado",
                        "factura_uuid": uuid,
                        "direccion": "cobro",
                        "bloque": "causado",
                        "fecha_factura": factura["fecha"].isoformat(),
                        "rfc_contraparte": factura["rfc_receptor"],
                        "base": format(base_decl, "f"),
                        "iva": format(iva_decl, "f"),
                        "total": format(total, "f"),
                        "fecha_corte": fin.isoformat(),
                        "mensaje": (
                            f"Factura PUE emitida del {factura['fecha'].isoformat()} por {format(total, 'f')} "
                            f"sin cobro conciliado: {motivo_aviso}. Se causa en el mes de la factura con aviso "
                            "para no subdeclarar mientras falta evidencia; revisar si debió ser PPD."
                        ),
                    })
            else:
                # Queda pendiente de causar hasta que se concilie el cobro
                if mes_fact == (anio, mes):
                    avisos.append({
                        "tipo": "pue_sin_pago_conciliado",
                        "factura_uuid": uuid,
                        "direccion": "cobro",
                        "bloque": "causado",
                        "fecha_factura": factura["fecha"].isoformat(),
                        "rfc_contraparte": factura["rfc_receptor"],
                        "base": format(base_decl, "f"),
                        "iva": format(iva_decl, "f"),
                        "total": format(total, "f"),
                        "fecha_corte": fin.isoformat(),
                        "pendiente_causar": True,
                        "mensaje": (
                            f"Factura PUE emitida del {factura['fecha'].isoformat()} por {format(total, 'f')}: "
                            f"sin cobro conciliado en banco al cierre del {fin.isoformat()}. El IVA de "
                            f"{format(iva_decl, 'f')} queda pendiente de causar en el mes del cobro; "
                            "revisar si debió ser PPD."
                        ),
                    })
        # PUE con IVA cero o PPD con IVA cero: se causa en el mes de la factura
        if iva_decl_c == 0:
            if (factura["fecha"].year, factura["fecha"].month) == (anio, mes):
                signo = 1
                for fila in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
                    causado_rows.append(_fila_final(
                        factura, fila, signo=signo, contraparte_rfc=factura["rfc_receptor"],
                        contraparte_nombre=None, momento="factura",
                    ))
                anotar_no_cuadre(factura, esquema)
            continue
        if factura["fecha"] > fin and not any(e["fecha"] <= fin for e in eventos):
            continue
        resultado = _procesar_timeline(
            factura, esquema, eventos, lado="emitida", anio=anio, mes=mes,
            contraparte_rfc=factura["rfc_receptor"], contraparte_nombre=None,
        )
        causado_esperado_iva += (
            resultado["iva_mes_credito_ppd_c"] + resultado["iva_mes_nocredito_ppd_c"]
            + resultado["iva_mes_credito_pue_c"] + resultado["iva_mes_nocredito_pue_c"]
            + resultado["iva_mes_notas_exceso_c"]
        )
        iva_cabecera_c = _cargos(Decimal(factura["iva_trasladado"]))
        invariante_c = resultado["cred_iva_c"] + resultado["notas_iva_c"] + resultado["pendiente_iva_c"]
        if invariante_c != iva_cabecera_c:
            facturas_no_cuadran.append({
                "factura_uuid": uuid, "bloque": "causado",
                "declarado": _fmt(iva_cabecera_c), "libro": _fmt(invariante_c),
                "diferencia": _fmt(invariante_c - iva_cabecera_c),
            })
        anotar_no_cuadre(factura, esquema)
        for destino, fila in resultado["filas"]:
            causado_rows.append(fila)
        for nota_item in resultado["notas_aplicadas"]:
            notas_ppd_aplicadas.append(nota_item)
        for aviso in resultado["avisos"]:
            avisos.append(aviso)
        iva_pendiente_c = resultado["pendiente_iva_c"]
        # Reclasificados por cobro en mes distinto al de la factura
        mes_fact = (factura["fecha"].year, factura["fecha"].month)
        meses_cobro = sorted({(fecha.year, fecha.month) for fecha, _ in cobros_reales if (fecha.year, fecha.month) != mes_fact})
        if mes_fact == (anio, mes) and meses_cobro:
            reclasificados_causado.append({
                "factura_uuid": uuid,
                "fecha_factura": factura["fecha"].isoformat(),
                "fecha_cobro": min(f for f, _ in cobros_reales if (f.year, f.month) != mes_fact).isoformat(),
                "periodo_causado": f"{meses_cobro[0][0]:04d}-{meses_cobro[0][1]:02d}",
                "direccion": "sale",
                "motivo": "Venta a crédito (PPD/PUE) cobrada en otro mes; se causa en el mes del cobro.",
            })
        elif mes_fact != (anio, mes):
            cobros_mes = [f for f, _ in cobros_reales if (f.year, f.month) == (anio, mes)]
            if cobros_mes:
                reclasificados_causado.append({
                    "factura_uuid": uuid,
                    "fecha_factura": factura["fecha"].isoformat(),
                    "fecha_cobro": min(cobros_mes).isoformat(),
                    "periodo_origen": f"{mes_fact[0]:04d}-{mes_fact[1]:02d}",
                    "direccion": "entra",
                    "motivo": "Venta a crédito (PPD/PUE) cobrada en este mes; se causa aquí.",
                })
        # Aviso de cobro anterior a la factura (A12)
        for fecha_cobro, _ in cobros_reales:
            if (fecha_cobro.year, fecha_cobro.month) == (anio, mes) and fecha_cobro < factura["fecha"]:
                avisos.append({
                    "tipo": "cobro_anterior_a_factura",
                    "factura_uuid": uuid,
                    "fecha_factura": factura["fecha"].isoformat(),
                    "fecha_pago": fecha_cobro.isoformat(),
                    "mensaje": (
                        f"Cobro del {fecha_cobro.isoformat()} anterior a la factura del {factura['fecha'].isoformat()}: "
                        "se causa en el mes del cobro (anticipo); si ese mes ya se declaró, valorar complementaria."
                    ),
                })
        if iva_pendiente_c != 0 or resultado["pendiente_base_c"] != 0:
            pendiente_causar.append({
                "factura_uuid": uuid,
                "rfc_contraparte": factura["rfc_receptor"],
                "nombre_contraparte": None,
                "fecha_factura": factura["fecha"].isoformat(),
                "metodo_pago": factura["metodo_pago"],
                "total": format(total, "f"),
                "base_total": format(base_decl, "f"),
                "iva_total": format(iva_decl, "f"),
                "pagado_acumulado": _fmt(resultado["cred_aplicado_c"] + resultado["nocred_aplicado_c"]),
                "base_causada_acumulada": _fmt(resultado["cred_base_c"]),
                "iva_causado_acumulado": _fmt(resultado["cred_iva_c"]),
                "base_pendiente": _fmt(resultado["pendiente_base_c"]),
                "iva_pendiente": _fmt(iva_pendiente_c),
                "notas_aplicadas": _fmt(resultado["notas_absorbidas_c"]),
            })
        aviso_8_por_ciento(factura, conceptos, "emitida")

    # Notas emitidas generales (sin relación o con relación inválida): restan en su mes
    for nota in notas_emitidas_generales:
        if (nota["fecha"].year, nota["fecha"].month) != (anio, mes):
            continue
        causado_esperado_iva -= _cargos(Decimal(nota["iva_trasladado"]))
        conceptos_nota = conceptos_todas.get(nota["id"], [])
        esquema_nota = _esquema_factura(nota, conceptos_nota)
        anotar_no_cuadre(nota, esquema_nota)
        for fila in esquema_nota["filas"] + ([esquema_nota["ajuste"]] if esquema_nota["ajuste"] else []):
            causado_rows.append(_fila_final(
                nota, fila, signo=-1, contraparte_rfc=nota["rfc_receptor"],
                contraparte_nombre=None, momento="factura", origen="nota_credito",
            ))

    # ------------------------------------------------------------------
    # RECIBIDAS: PUE y PPD; notas, pagos/REP, efectivo, combustibles y tasa 8%
    # ------------------------------------------------------------------
    recibidas_por_uuid = {str(f["uuid_cfdi"]).lower(): f for f in recibidas_brutas}
    notas_recibidas_por_factura: dict[str, list[dict]] = {}
    notas_recibidas_generales: list[dict] = []
    avisos_notas_rechazadas: list[dict] = []
    for nota in notas_recibidas:
        uuid_nota_l = str(nota["uuid_cfdi"]).lower()
        relacionado = str(nota.get("uuid_relacionado") or "").strip().lower()
        if not relacionado and uuid_nota_l in vinculos_nota:
            relacionado = vinculos_nota[uuid_nota_l]
        factura_rel = recibidas_por_uuid.get(relacionado) if relacionado else None
        if factura_rel is None:
            notas_recibidas_generales.append(nota)
            continue
        if factura_rel["metodo_pago"] not in ("PPD", "PUE"):
            notas_recibidas_generales.append(nota)
            continue
        conceptos_nota = conceptos_todas.get(nota["id"], [])
        conceptos_fact = conceptos_todas.get(factura_rel["id"], [])
        if str(nota["rfc_emisor"]).strip().upper() != str(factura_rel["rfc_emisor"]).strip().upper():
            notas_recibidas_generales.append(nota)
            if (nota["fecha"].year, nota["fecha"].month) == (anio, mes):
                avisos_notas_rechazadas.append({
                    "tipo": "nota_ppd_no_aplicada",
                    "factura_uuid": nota["uuid_cfdi"],
                    "uuid_relacionado": factura_rel["uuid_cfdi"],
                    "fecha": nota["fecha"].isoformat(),
                    "base": format(q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])), "f"),
                    "iva": format(q(Decimal(nota["iva_trasladado"])), "f"),
                    "total": format(q(Decimal(nota["total"])), "f"),
                    "motivo_no_aplicacion": "emisor_distinto",
                    "mensaje": (
                        f"Nota de crédito {nota['uuid_cfdi']} del {nota['fecha'].isoformat()} no se aplica al saldo de la PPD "
                        f"{factura_rel['uuid_cfdi']}: el emisor no coincide con el de la factura. Se conserva el cálculo general."
                    ),
                })
            continue
        if not _tolerancia_nota(factura_rel, nota, len(conceptos_fact), len(conceptos_nota)):
            notas_recibidas_generales.append(nota)
            if (nota["fecha"].year, nota["fecha"].month) == (anio, mes):
                avisos_notas_rechazadas.append({
                    "tipo": "nota_ppd_no_aplicada",
                    "factura_uuid": nota["uuid_cfdi"],
                    "uuid_relacionado": factura_rel["uuid_cfdi"],
                    "fecha": nota["fecha"].isoformat(),
                    "base": format(q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])), "f"),
                    "iva": format(q(Decimal(nota["iva_trasladado"])), "f"),
                    "total": format(q(Decimal(nota["total"])), "f"),
                    "motivo_no_aplicacion": "proporcion_iva_distinta",
                    "mensaje": (
                        f"Nota de crédito {nota['uuid_cfdi']} del {nota['fecha'].isoformat()} no se aplica al saldo de la PPD "
                        f"{factura_rel['uuid_cfdi']}: la proporción de IVA difiere de la de la factura. Se conserva el cálculo general."
                    ),
                })
            continue
        if _cargos(Decimal(factura_rel["iva_trasladado"])) == 0:
            notas_recibidas_generales.append(nota)
            continue
        item = {"nota": nota, "vinculo_manual": (str(nota.get("uuid_relacionado") or "").strip().lower() != relacionado)}
        notas_recibidas_por_factura.setdefault(relacionado, []).append(item)

    for factura in recibidas_brutas:
        uuid = str(factura["uuid_cfdi"])
        uuid_l = uuid.lower()
        es_ppd = factura["metodo_pago"] == "PPD"
        es_pue = factura["metodo_pago"] == "PUE"
        if not es_ppd and not es_pue:
            continue
        conceptos = conceptos_todas.get(factura["id"], [])
        esquema = _esquema_factura(factura, conceptos)
        total = q(Decimal(factura["total"]))
        base_decl = esquema["base_decl"]
        iva_decl = esquema["iva_decl"]
        total_c = _cargos(total)
        iva_decl_c = _cargos(iva_decl)
        es_comb = _es_combustible(conceptos)
        tratamiento, motivo = tratamientos.get(uuid_l, ("acreditable", ""))
        forma = str(factura["forma_pago"] or "").strip()
        eventos: list[dict] = []
        if es_pue and not hay_estado_cuenta(factura["fecha"].year, factura["fecha"].month) and not (
            (factura["fecha"].year, factura["fecha"].month) == (anio, mes)
        ):
            # la ausencia de estado de cuenta del mes se evalúa en el mes de la factura
            pass
        for idx, item in enumerate(notas_recibidas_por_factura.get(uuid_l, [])):
            nota = item["nota"]
            conceptos_nota = conceptos_todas.get(nota["id"], [])
            esquema_nota = _esquema_factura(nota, conceptos_nota)
            eventos.append({
                "tipo": "nota", "fecha": nota["fecha"], "secuencia": idx, "nota": nota,
                "esquema_nota": esquema_nota,
                "vinculo_manual": item["vinculo_manual"],
                "total_c": _cargos(Decimal(nota["total"])),
                "base": q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])),
                "iva": q(Decimal(nota["iva_trasladado"])),
                "base_c": _cargos(Decimal(nota["subtotal"]) - Decimal(nota["descuento"])),
                "iva_c": _cargos(Decimal(nota["iva_trasladado"])),
            })
        if es_ppd:
            if iva_decl_c == 0:
                # PPD en tasa 0/exenta: se incluye en el mes de la factura; no hay IVA que acreditar
                if (factura["fecha"].year, factura["fecha"].month) == (anio, mes):
                    destino = no_acreditable_rows if tratamiento == "no_acreditable" else acreditable_rows
                    anotar_no_cuadre(factura, esquema)
                    for fila in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
                        destino.append(_fila_final(
                            factura, fila, signo=1, contraparte_rfc=factura["rfc_emisor"],
                            contraparte_nombre=factura["nombre_emisor"], momento="factura",
                            tratamiento=tratamiento, motivo_tratamiento=motivo,
                        ))
                continue
            doctos_factura = doctos_por_uuid.get(uuid_l, [])
            if any(d["moneda_dr"] != "MXN" or (d.get("moneda_rep") or "MXN") != "MXN" for d in doctos_factura):
                excluir(factura, "pago en moneda extranjera; el libro solo procesa pagos MXN")
                continue
            for docto in doctos_factura:
                if str(docto["rfc_receptor"]).strip().upper() != rfc.strip().upper():
                    continue
                if str(docto["rfc_emisor"]).strip().upper() != str(factura["rfc_emisor"]).strip().upper():
                    continue
                info = _info_rep(docto, consultas_rep)
                es_mes_pago = (docto["fecha_pago"].year, docto["fecha_pago"].month) == (anio, mes)
                if es_mes_pago:
                    rep_aviso(docto, info)
                if not info["vigente"]:
                    continue
                monto_c = _cargos(Decimal(docto["imp_pagado"]))
                if monto_c <= 0:
                    continue
                creditable = True
                motivo_nocred = ""
                if tratamiento == "no_acreditable":
                    creditable = False
                    motivo_nocred = motivo or "Tratamiento no acreditable"
                elif str(docto["forma_pago"] or "").strip() == "01":
                    if total > LIMITE_EFECTIVO:
                        creditable = False
                        motivo_nocred = "Pago en efectivo mayor a $2,000.00 (total de la factura)"
                    elif es_comb:
                        creditable = False
                        motivo_nocred = "Combustible pagado en efectivo"
                    else:
                        if es_mes_pago:
                            avisos.append({
                                "tipo": "pago_efectivo", "factura_uuid": uuid,
                                "fecha_factura": factura["fecha"].isoformat(),
                                "fecha_pago": docto["fecha_pago"].isoformat(),
                                "importe": _fmt(monto_c),
                                "mensaje": (
                                    f"Pago en efectivo de {_fmt(monto_c)} (REP {docto['uuid_rep']}) sobre una factura de "
                                    f"{_fmt(total_c)} que no excede $2,000.00; se acredita con aviso."
                                ),
                            })
                if es_mes_pago:
                    pagos_ppd_periodo += 1
                    if respaldo_bancario.get(str(docto["uuid_rep"])) is not None:
                        pagos_ppd_con_respaldo += 1
                if not creditable and tratamiento != "no_acreditable" and es_mes_pago:
                    avisos.append({
                        "tipo": "pago_no_acreditable",
                        "factura_uuid": uuid,
                        "fecha_factura": factura["fecha"].isoformat(),
                        "fecha_pago": docto["fecha_pago"].isoformat(),
                        "importe": _fmt(monto_c),
                        "motivo": motivo_nocred,
                        "mensaje": (
                            f"Pago de {_fmt(monto_c)} del REP {docto['uuid_rep']} no acreditable: {motivo_nocred}. "
                            f"Total de la factura: {_fmt(total_c)}."
                        ),
                    })
                eventos.append({
                    "tipo": "pago", "fecha": docto["fecha_pago"], "secuencia": len(eventos),
                    "monto_c": monto_c, "creditable": creditable, "motivo_nocred": motivo_nocred,
                    "origen": "pago_ppd", "descripcion": "Pago PPD proporcional",
                    "pago_publico": _pago_publico(docto, respaldo_bancario.get(str(docto["uuid_rep"]))),
                })
        else:  # PUE recibida
            mes_fact = (factura["fecha"].year, factura["fecha"].month)
            conciliaciones = [
                mov for mov in conciliaciones_por_factura.get(str(factura["id"]), [])
                if mov["tipo"] == "cargo" and (mov.get("moneda") or "MXN") == "MXN"
            ]
            if iva_decl_c == 0 and not conciliaciones:
                # Sin IVA: no hay pago que comprobar; se incluye en el mes de la factura
                if mes_fact == (anio, mes):
                    destino = no_acreditable_rows if tratamiento == "no_acreditable" else acreditable_rows
                    anotar_no_cuadre(factura, esquema)
                    for fila in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
                        destino.append(_fila_final(
                            factura, fila, signo=1, contraparte_rfc=factura["rfc_emisor"],
                            contraparte_nombre=factura["nombre_emisor"], momento="factura",
                            tratamiento=tratamiento, motivo_tratamiento=motivo,
                        ))
                continue
            if tratamiento == "no_acreditable":
                eventos.append({
                    "tipo": "pago", "fecha": factura["fecha"], "secuencia": len(eventos),
                    "monto_c": total_c, "creditable": False,
                    "motivo_nocred": motivo or "Tratamiento no acreditable",
                    "origen": "pago_pue", "descripcion": "Tratamiento no acreditable",
                    "pago_publico": None,
                })
            elif forma == "01":
                # H-3: la regla de efectivo (LISR art. 27 fr. III) aplica solo a forma 01.
                if total > LIMITE_EFECTIVO:
                    creditable = False
                    motivo_nocred = "Pago en efectivo mayor a $2,000.00 (total de la factura)"
                elif es_comb:
                    creditable = False
                    motivo_nocred = "Combustible pagado en efectivo"
                else:
                    creditable = True
                    motivo_nocred = ""
                    if mes_fact == (anio, mes):
                        avisos.append({
                            "tipo": "pago_efectivo",
                            "factura_uuid": uuid,
                            "fecha_factura": factura["fecha"].isoformat(),
                            "importe": format(total, "f"),
                            "mensaje": (
                                f"PUE recibida del {factura['fecha'].isoformat()} pagada en efectivo por "
                                f"{format(total, 'f')}, que no excede $2,000.00; se acredita con aviso."
                            ),
                        })
                eventos.append({
                    "tipo": "pago", "fecha": factura["fecha"], "secuencia": len(eventos),
                    "monto_c": total_c, "creditable": creditable, "motivo_nocred": motivo_nocred,
                    "origen": "pago_pue",
                    "descripcion": "Pago PUE en efectivo no acreditable" if not creditable else "Pago PUE en efectivo",
                    "pago_publico": None,
                })
                if not creditable and mes_fact == (anio, mes):
                    avisos.append({
                        "tipo": "pago_no_acreditable",
                        "factura_uuid": uuid,
                        "fecha_factura": factura["fecha"].isoformat(),
                        "importe": format(total, "f"),
                        "motivo": motivo_nocred,
                        "mensaje": (
                            f"PUE recibida del {factura['fecha'].isoformat()} por {format(total, 'f')}: IVA no acreditable. "
                            f"Motivo: {motivo_nocred}."
                        ),
                    })
            else:
                # H-3: cualquier otra forma (banco o no bancaria distinta de 01) solo se trata
                # como pago comprobado si hay pago conciliado en banco; si no, queda pendiente.
                for mov in conciliaciones:
                    importe_c = _cargos(Decimal(mov["importe_objetivo"]) - Decimal(mov["diferencia"]))
                    if importe_c <= 0:
                        continue
                    eventos.append({
                        "tipo": "pago", "fecha": mov["fecha"], "secuencia": len(eventos),
                        "monto_c": importe_c, "creditable": True,
                        "origen": "pago_pue", "descripcion": "Pago PUE conciliado en banco",
                        "tipo_exceso": "pue_pago_excede_total",
                        "pago_publico": _pago_publico_pue(mov, importe_c),
                    })
                if not eventos:
                    # Sin pago conciliado al corte: queda pendiente de comprobar pago
                    if mes_fact == (anio, mes):
                        motivo_pend = "sin_estado_de_cuenta" if not hay_estado_cuenta(mes_fact[0], mes_fact[1]) else "sin_pago_conciliado"
                        if motivo_pend == "sin_estado_de_cuenta":
                            detalle = (
                                f"falta estado de cuenta de {mes_fact[0]:04d}-{mes_fact[1]:02d} "
                                "o no cubre el mes (orillas y huecos de máximo 5 días)"
                            )
                        else:
                            detalle = f"sin pago conciliado en banco al cierre del {fin.isoformat()}"
                        avisos.append({
                            "tipo": "pue_sin_pago_conciliado",
                            "factura_uuid": uuid,
                            "direccion": "pago",
                            "bloque": "acreditable",
                            "fecha_factura": factura["fecha"].isoformat(),
                            "rfc_contraparte": factura["rfc_emisor"],
                            "nombre_contraparte": factura["nombre_emisor"],
                            "base": format(base_decl, "f"),
                            "iva": format(iva_decl, "f"),
                            "total": format(total, "f"),
                            "fecha_corte": fin.isoformat(),
                            "en_pendiente_pue": True,
                            "motivo_sin_pago": motivo_pend,
                            "mensaje": (
                                f"Factura PUE recibida del {factura['fecha'].isoformat()} por {format(total, 'f')}: "
                                f"{detalle}. El IVA de {format(iva_decl, 'f')} no se acredita en este mes y queda "
                                "pendiente de comprobar pago."
                            ),
                        })
                else:
                    # Aviso de pago en otro mes (se publica en el mes de la factura)
                    if mes_fact == (anio, mes) and any((ev["fecha"].year, ev["fecha"].month) != mes_fact for ev in eventos if ev["tipo"] == "pago"):
                        otros = [ev for ev in eventos if ev["tipo"] == "pago" and (ev["fecha"].year, ev["fecha"].month) != mes_fact]
                        fechas = sorted({ev["fecha"].isoformat() for ev in otros})
                        importe_mov = sum(int(ev.get("monto_c") or 0) for ev in otros)
                        dif = total_c - importe_mov
                        coincide = importe_mov == total_c
                        avisos.append({
                            "tipo": "pue_pago_otro_mes",
                            "factura_uuid": uuid,
                            "direccion": "pago",
                            "bloque": "acreditable",
                            "fecha_factura": factura["fecha"].isoformat(),
                            "rfc_contraparte": factura["rfc_emisor"],
                            "nombre_contraparte": factura["nombre_emisor"],
                            "base": format(base_decl, "f"),
                            "iva": format(iva_decl, "f"),
                            "total": format(total, "f"),
                            "fecha_pago": fechas[0] if fechas else None,
                            "fechas_pago": fechas,
                            "importe_movimiento": _fmt(importe_mov),
                            "diferencia": _fmt(dif),
                            "coincide_monto": coincide,
                            "mensaje": (
                                f"Factura PUE recibida del {factura['fecha'].isoformat()} por {format(total, 'f')}: "
                                f"pago conciliado en otro mes ({', '.join(fechas)}) por {_fmt(importe_mov)}, diferencia {_fmt(dif)}"
                                f"{'' if coincide else (' (el movimiento no cubre el total)' if importe_mov < total_c else ' (el movimiento excede el total)')}. "
                                "Se acredita en el mes del pago."
                            ),
                        })
        if factura["fecha"] > fin and not any(e["fecha"] <= fin for e in eventos):
            continue
        resultado = _procesar_timeline(
            factura, esquema, eventos, lado="recibida", anio=anio, mes=mes,
            contraparte_rfc=factura["rfc_emisor"], contraparte_nombre=factura["nombre_emisor"],
            tratamiento=tratamiento, motivo_tratamiento=motivo,
        )
        ppd_esperado_iva += resultado["iva_mes_credito_ppd_c"] + resultado["iva_mes_nocredito_ppd_c"]
        pue_esperado_iva += (
            resultado["iva_mes_credito_pue_c"] + resultado["iva_mes_nocredito_pue_c"]
            + resultado["iva_mes_notas_exceso_c"]
        )
        iva_cabecera_c = _cargos(Decimal(factura["iva_trasladado"]))
        invariante_c = (
            resultado["cred_iva_c"] + resultado["nocred_iva_c"]
            + resultado["notas_iva_c"] + resultado["pendiente_iva_c"]
        )
        if invariante_c != iva_cabecera_c:
            facturas_no_cuadran.append({
                "factura_uuid": uuid, "bloque": "acreditable" if tratamiento != "no_acreditable" else "no_acreditable",
                "declarado": _fmt(iva_cabecera_c), "libro": _fmt(invariante_c),
                "diferencia": _fmt(invariante_c - iva_cabecera_c),
            })
        anotar_no_cuadre(factura, esquema)
        for destino, fila in resultado["filas"]:
            if destino == "nocred":
                no_acreditable_rows.append(fila)
            elif destino == "nota_exceso":
                if tratamiento == "no_acreditable":
                    no_acreditable_rows.append(fila)
                else:
                    acreditable_rows.append(fila)
            else:
                acreditable_rows.append(fila)
        for nota_item in resultado["notas_aplicadas"]:
            notas_ppd_aplicadas.append(nota_item)
        for aviso in resultado["avisos"]:
            avisos.append(aviso)
        iva_pendiente_c = resultado["pendiente_iva_c"]
        if es_pue and not es_ppd and iva_pendiente_c > 0 and any(e["tipo"] == "pago" for e in eventos):
            eventos_pago = [e for e in eventos if e["tipo"] == "pago"]
            pagado_c = sum(int(e.get("monto_c") or 0) for e in eventos_pago)
            if pagado_c < total_c and (
                (factura["fecha"].year, factura["fecha"].month) == (anio, mes)
                or any((e["fecha"].year, e["fecha"].month) == (anio, mes) for e in eventos_pago)
            ):
                avisos.append({
                    "tipo": "pue_pago_parcial",
                    "factura_uuid": uuid,
                    "direccion": "pago",
                    "bloque": "acreditable",
                    "fecha_factura": factura["fecha"].isoformat(),
                    "rfc_contraparte": factura["rfc_emisor"],
                    "nombre_contraparte": factura["nombre_emisor"],
                    "total": _fmt(total_c),
                    "importe_pagado": _fmt(pagado_c),
                    "iva_pendiente": _fmt(iva_pendiente_c),
                    "mensaje": (
                        f"PUE recibida del {factura['fecha'].isoformat()} por {_fmt(total_c)}: pago parcial de "
                        f"{_fmt(pagado_c)}; el IVA se acredita en proporción a lo pagado y quedan "
                        f"{_fmt(iva_pendiente_c)} pendientes."
                    ),
                })
        if es_ppd:
            if iva_pendiente_c != 0 and tratamiento != "no_acreditable":
                pendiente = {
                    "factura_uuid": uuid,
                    "rfc_emisor": factura["rfc_emisor"],
                    "nombre_emisor": factura["nombre_emisor"],
                    "fecha_factura": factura["fecha"].isoformat(),
                    "total": format(total, "f"),
                    "pagado_acumulado": _fmt(resultado["cred_aplicado_c"] + resultado["nocred_aplicado_c"]),
                    "base_total": format(base_decl, "f"),
                    "iva_total": format(iva_decl, "f"),
                    "base_acreditable_acumulada": _fmt(resultado["cred_base_c"]),
                    "iva_acreditable_acumulado": _fmt(resultado["cred_iva_c"]),
                    "iva_pendiente": _fmt(iva_pendiente_c),
                    "tratamiento": tratamiento,
                }
                if resultado["notas_iva_c"]:
                    pendiente["iva_notas_credito"] = _fmt(resultado["notas_iva_c"])
                pendiente_ppd.append(pendiente)
        else:
            if iva_pendiente_c > 0 or resultado["pendiente_base_c"] > 0:
                pendiente_pue.append({
                    "factura_uuid": uuid,
                    "rfc_emisor": factura["rfc_emisor"],
                    "nombre_emisor": factura["nombre_emisor"],
                    "fecha_factura": factura["fecha"].isoformat(),
                    "total": format(total, "f"),
                    "base_total": format(base_decl, "f"),
                    "iva_total": format(iva_decl, "f"),
                    "iva_pendiente": _fmt(max(iva_pendiente_c, 0)),
                    "tratamiento": tratamiento,
                    "motivo": "PUE recibida con pago total o parcial aún no acreditado; pendiente de comprobar pago.",
                })
        aviso_8_por_ciento(factura, conceptos, "recibida")
        if es_comb and forma in ("01",) and (factura["fecha"].year, factura["fecha"].month) == (anio, mes):
            # El aviso de no acreditable ya se agrega al procesar el pago; aquí nada extra.
            pass

    # Notas recibidas generales (sin relación o rechazadas): restan en su mes
    for nota in notas_recibidas_generales:
        if (nota["fecha"].year, nota["fecha"].month) != (anio, mes):
            continue
        pue_esperado_iva -= _cargos(Decimal(nota["iva_trasladado"]))
        conceptos_nota = conceptos_todas.get(nota["id"], [])
        esquema_nota = _esquema_factura(nota, conceptos_nota)
        anotar_no_cuadre(nota, esquema_nota)
        tratamiento_nota, motivo_nota = tratamientos.get(str(nota["uuid_cfdi"]).lower(), ("acreditable", ""))
        destino = no_acreditable_rows if tratamiento_nota == "no_acreditable" else acreditable_rows
        for fila in esquema_nota["filas"] + ([esquema_nota["ajuste"]] if esquema_nota["ajuste"] else []):
            nueva = _fila_final(
                nota, fila, signo=-1, contraparte_rfc=nota["rfc_emisor"],
                contraparte_nombre=nota["nombre_emisor"], momento="factura",
                tratamiento=tratamiento_nota, motivo_tratamiento=motivo_nota if tratamiento_nota == "no_acreditable" else "",
            )
            destino.append(nueva)
    avisos.extend(avisos_notas_rechazadas)

    # --- totales y cuadre ---------------------------------------------------
    causado = _resumen(causado_rows)
    acreditable = _resumen(acreditable_rows)
    no_acreditable = _resumen(no_acreditable_rows)

    causado_libro = _cargos(Decimal(causado["total_iva"]))
    acreditable_libro = _cargos(Decimal(acreditable["total_iva"]))
    pue_libro_iva = 0
    ppd_libro_iva = 0
    for fila in acreditable_rows + no_acreditable_rows:
        if fila.get("origen") == "pago_ppd":
            ppd_libro_iva += _cargos(Decimal(fila["iva"]))
        else:
            pue_libro_iva += _cargos(Decimal(fila["iva"]))
    pendiente_total = sum((_cargos(Decimal(p["iva_pendiente"])) for p in pendiente_ppd), 0)
    pendiente_pue_total = sum((_cargos(Decimal(p["iva_pendiente"])) for p in pendiente_pue), 0)
    pendiente_causar_total = sum((_cargos(Decimal(p["iva_pendiente"])) for p in pendiente_causar), 0)
    facturas_causado = len({r["factura_uuid"] for r in causado_rows if r["signo"] == 1})
    facturas_recibidas_pue = len({
        r["factura_uuid"] for r in acreditable_rows + no_acreditable_rows
        if r["tipo"] == "I" and r["metodo_pago"] == "PUE"
    })
    diferencia_causado = causado_libro - causado_esperado_iva
    diferencia_pue = pue_libro_iva - pue_esperado_iva
    diferencia_ppd = ppd_libro_iva - ppd_esperado_iva
    cuadre = {
        "cuadra": (
            diferencia_causado == 0 and diferencia_pue == 0 and diferencia_ppd == 0
            and not facturas_no_cuadran
        ),
        "causado_declarado": _fmt(causado_esperado_iva),
        "causado_libro": _fmt(causado_libro),
        "diferencia_causado": _fmt(diferencia_causado),
        "pue_declarado": _fmt(pue_esperado_iva),
        "pue_libro": _fmt(pue_libro_iva),
        "diferencia_pue": _fmt(diferencia_pue),
        "ppd_pagos_iva": _fmt(ppd_esperado_iva),
        "ppd_libro": _fmt(ppd_libro_iva),
        "diferencia_ppd": _fmt(diferencia_ppd),
        "facturas_causado": facturas_causado,
        "facturas_recibidas_pue": facturas_recibidas_pue,
        "facturas_pendientes_pue": len(pendiente_pue),
        "pagos_ppd_periodo": pagos_ppd_periodo,
        "ppd_pagos_con_respaldo_bancario": pagos_ppd_con_respaldo,
        "ppd_pagos_sin_respaldo_bancario": pagos_ppd_periodo - pagos_ppd_con_respaldo,
        "conceptos_no_cuadran": conceptos_no_cuadran,
        "facturas_no_cuadran": facturas_no_cuadran,
    }
    notas_ppd_aplicadas.sort(key=lambda n: (n["fecha"], n["factura_uuid"]))
    reclasificados_causado.sort(key=lambda r: (r["fecha_factura"], r["factura_uuid"]))
    hash_entradas = iva_huella.hash_entradas(con, tenant_id, anio, mes)
    return {
        "periodo": {
            "anio": anio, "mes": mes,
            "desde": inicio.isoformat(), "hasta": fin.isoformat(),
            "empresa_rfc": rfc, "empresa_nombre": empresa["nombre"],
        },
        "causado": causado,
        "acreditable": acreditable,
        "no_acreditable": no_acreditable,
        "pendiente_ppd": pendiente_ppd,
        "pendiente_ppd_iva": _fmt(pendiente_total),
        "pendiente_pue": pendiente_pue,
        "pendiente_pue_iva": _fmt(pendiente_pue_total),
        "pendiente_causar": pendiente_causar,
        "pendiente_causar_iva": _fmt(pendiente_causar_total),
        "notas_ppd_aplicadas": notas_ppd_aplicadas,
        "reclasificados": {"causado": reclasificados_causado},
        "excluidas": list(excluidas.values()),
        "reps_excluidos": reps_excluidos,
        "avisos": avisos,
        "cuadre": cuadre,
        "procedencia": {
            "servicio": "auditoria",
            "motor": "engine/iva.py",
            "base_fiscal": iva_huella.BASE_FISCAL,
            "generado_en": datetime.now(timezone.utc).isoformat(),
            "hash_entradas": hash_entradas,
        },
    }
