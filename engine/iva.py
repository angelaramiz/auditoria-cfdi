"""Libro de IVA del mes (M7, primera rebanada): causado y acreditable.

Reglas que implementa este módulo, con aritmética exacta en centavos:

- **IVA causado**: facturas emitidas por la empresa (tipo I suma, tipo E de
  nota de crédito resta) en el mes de su fecha de emisión. Se desglosa por tasa
  de cada concepto (16%, 8%, 0%, exento u otra tasa que se marca para revisar).
- **IVA acreditable PUE**: facturas recibidas (tipo I suma, tipo E resta) en el
  mes de su fecha. Si la empresa las marcó como no acreditables, van al bloque
  ``no_acreditable`` con su motivo.
- **IVA acreditable PPD**: se acredita cuando se paga, en el mes del pago del
  complemento (REP), en proporción al importe pagado. Se usa un acumulado por
  factura para que la suma de pagos parciales nunca derive centavos: al pagar
  el total, el IVA acreditado es exactamente el IVA de la factura. Lo pagado
  antes del mes se arrastra; lo que falta por acreditar queda en
  ``pendiente_ppd``.
- **Moneda extranjera**: por ahora el libro solo procesa facturas y pagos en
  MXN; lo demás se lista en ``excluidas`` con su motivo, sin inventar cambios.
- **Evidencia**: cada fila trae factura, concepto (cuando aplica) y pago REP
  (cuando es PPD). El cuadre compara el libro contra los importes declarados en
  las facturas y contra los pagos del periodo.
- **Respaldo bancario**: si un REP ya se concilió contra un movimiento del
  estado de cuenta (ver ``banco.py``), la fila de pago PPD lo muestra en
  ``pago.respaldo_bancario`` y el cuadre cuenta cuántos pagos del periodo
  tienen respaldo y cuántos no. No cambia el IVA acreditable: es evidencia.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import iva_huella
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


def _grupos_iva_factura(conceptos: list[dict]) -> frozenset[str]:
    """Etiquetas de grupo de IVA presentes en los conceptos de una factura."""
    return frozenset(_grupo(concepto)[0] for concepto in conceptos)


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
           uuid_relacionado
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


def _avisos_pue(
    candidatas: list[dict],
    movimientos_por_factura: dict[str, list[dict]],
    fin: date,
    *,
    hay_movimientos_bancarios: bool = True,
) -> list[dict]:
    """Avisos de PUE pagadas o cobradas en otro mes y de PUE sin pago conciliado al cierre.

    No mueve importes del libro: solo señala el hecho con la fecha, el importe del
    movimiento y la diferencia frente al total de la factura para que el
    fiscalista decida el periodo. El aviso de «sin pago conciliado» solo se emite
    si la empresa tiene movimientos bancarios cargados (de cualquier mes): sin
    banco no se presume que una PUE siga impaga. El aviso se publica en el mes de la factura, donde el
    libro registra el importe; el mes del pago no repite el aviso.
    """
    avisos: list[dict] = []
    for candidata in candidatas:
        factura = candidata["factura"]
        direccion = candidata["direccion"]
        bloque = candidata["bloque"]
        uuid = factura["uuid_cfdi"]
        fecha_factura = factura["fecha"]
        movimientos = movimientos_por_factura.get(str(factura["id"]), [])
        comun = {
            "factura_uuid": uuid,
            "direccion": direccion,
            "bloque": bloque,
            "fecha_factura": fecha_factura.isoformat(),
            "rfc_contraparte": candidata["rfc_contraparte"],
            "nombre_contraparte": candidata.get("nombre_contraparte"),
            "base": _fmt(_cargos(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))),
            "iva": _fmt(_cargos(Decimal(factura["iva_trasladado"]))),
            "total": _fmt(_cargos(Decimal(factura["total"]))),
        }
        if not movimientos:
            if not hay_movimientos_bancarios:
                continue
            if candidata.get("en_pendiente_pue"):
                mensaje = (
                    f"Factura PUE {'emitida' if direccion == 'cobro' else 'recibida'} del {fecha_factura.isoformat()} "
                    f"por {comun['total']}: sin {'cobro' if direccion == 'cobro' else 'pago'} conciliado en banco "
                    f"al cierre del {fin.isoformat()}. El IVA de {comun['iva']} no se acredita en este mes y queda "
                    "pendiente de comprobar pago."
                )
            else:
                mensaje = (
                    f"Factura PUE {'emitida' if direccion == 'cobro' else 'recibida'} del {fecha_factura.isoformat()} "
                    f"por {comun['total']}: sin {'cobro' if direccion == 'cobro' else 'pago'} conciliado en banco "
                    f"al cierre del {fin.isoformat()}. El libro la registra en el mes de la factura."
                )
            aviso = {
                **comun,
                "tipo": "pue_sin_pago_conciliado",
                "fecha_corte": fin.isoformat(),
                "mensaje": mensaje,
            }
            if candidata.get("en_pendiente_pue"):
                aviso["en_pendiente_pue"] = True
            avisos.append(aviso)
            continue
        otro_mes = [
            m for m in movimientos
            if (m["fecha"].year, m["fecha"].month) != (fecha_factura.year, fecha_factura.month)
        ]
        if not otro_mes:
            continue
        fechas = sorted({m["fecha"].isoformat() for m in otro_mes})
        en_reparto = any(int(m.get("enlaces_movimiento") or 1) > 1 for m in otro_mes)
        reparto_cuadra = all(
            int(m.get("enlaces_movimiento") or 1) <= 1
            or q(Decimal(str(m.get("importe_asignado_movimiento", m.get("importe") or "0"))))
            == q(Decimal(str(m.get("importe") or "0")))
            for m in otro_mes
        )

        def _importe_para_factura(movimiento: dict) -> Decimal:
            if int(movimiento.get("enlaces_movimiento") or 1) > 1 and movimiento.get("importe_objetivo") is not None:
                return Decimal(str(movimiento["importe_objetivo"]))
            return Decimal(str(movimiento.get("importe") or "0"))

        importe_movimiento = sum((_importe_para_factura(m) for m in otro_mes), Decimal("0"))
        diferencia = sum((Decimal(str(m.get("diferencia") or "0")) for m in otro_mes), Decimal("0"))
        total_factura = Decimal(factura["total"])
        importe_txt = _fmt(_cargos(importe_movimiento))
        diferencia_txt = _fmt(_cargos(diferencia))
        coincide_monto = (
            reparto_cuadra
            and abs(importe_movimiento) == abs(total_factura)
            and diferencia == 0
        )
        nota_monto = ""
        if not coincide_monto:
            if en_reparto and not reparto_cuadra:
                nota_monto = " (el reparto del movimiento no coincide con su importe)"
            elif abs(importe_movimiento) > abs(total_factura) or diferencia < 0:
                nota_monto = " (el movimiento excede el total de la factura)"
            elif abs(importe_movimiento) < abs(total_factura) or diferencia > 0:
                nota_monto = " (el movimiento no cubre el total de la factura)"
            else:
                nota_monto = " (el movimiento tiene una diferencia distinta de cero)"
        avisos.append({
            **comun,
            "tipo": "pue_pago_otro_mes",
            "fecha_pago": fechas[0],
            "fechas_pago": fechas,
            "importe_movimiento": importe_txt,
            "diferencia": diferencia_txt,
            "coincide_monto": coincide_monto,
            "mensaje": (
                f"Factura PUE {'emitida' if direccion == 'cobro' else 'recibida'} del {fecha_factura.isoformat()} "
                f"por {comun['total']}: {'cobro' if direccion == 'cobro' else 'pago'} conciliado en banco del "
                f"{', '.join(fechas)} (otro mes) por {importe_txt}, diferencia {diferencia_txt}"
                f"{nota_monto}. "
                "El libro la registra en el mes de la factura y no mueve importes; "
                "el cambio de periodo queda pendiente del criterio del fiscalista."
            ),
        })
    return avisos


def _aviso_pue_no_verificable(candidata: dict, fin: date, motivo: str) -> dict:
    """PUE recibida cuyo pago no se puede comprobar contra banco (sin banco o forma no bancaria)."""
    factura = candidata["factura"]
    detalle = (
        "la empresa no tiene movimientos bancarios cargados"
        if motivo == "sin_movimientos_bancarios"
        else f"la forma de pago {factura['forma_pago']} no se comprueba contra banco"
    )
    return {
        "tipo": "pue_pago_no_verificable",
        "factura_uuid": factura["uuid_cfdi"],
        "direccion": candidata["direccion"],
        "bloque": candidata["bloque"],
        "fecha_factura": factura["fecha"].isoformat(),
        "rfc_contraparte": candidata["rfc_contraparte"],
        "nombre_contraparte": candidata.get("nombre_contraparte"),
        "base": _fmt(_cargos(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))),
        "iva": _fmt(_cargos(Decimal(factura["iva_trasladado"]))),
        "total": _fmt(_cargos(Decimal(factura["total"]))),
        "fecha_corte": fin.isoformat(),
        "motivo_no_verificacion": motivo,
        "mensaje": (
            f"Factura PUE recibida del {factura['fecha'].isoformat()} por "
            f"{_fmt(_cargos(Decimal(factura['total'])))}: no se puede comprobar el pago porque {detalle}. "
            "Se conserva el cálculo actual y el criterio queda pendiente."
        ),
    }


def _notas_ppd_aplicables(
    factura: dict, pagos: list[dict], notas: list[dict],
    num_conceptos_ppd: int = 0,
    num_conceptos_notas: dict[str, int] | None = None,
    grupos_ppd: frozenset[str] | None = None,
    grupos_notas: dict[str, frozenset[str]] | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    """Notas de crédito recibidas que reducen el saldo de una PPD antes del pago.

    Solo aplica si la nota está relacionada (la consulta ya filtra
    ``uuid_relacionado``), no está cancelada, está en MXN, tiene un pago
    posterior en el mismo mes, su total no excede el saldo insoluto a su fecha,
    es del mismo RFC emisor que la PPD y su proporción de IVA coincide con la
    de la PPD. La proporción se compara con tolerancia de medio centavo de IVA
    por cada concepto de la PPD y de la nota (mínimo un centavo), solo para
    absorber el redondeo cuando la PPD y la nota tienen una sola tasa de IVA y
    es la misma; en los demás casos (tasas distintas, mezcladas o sin
    conceptos) se usa la tolerancia fija de un centavo, para no rechazar notas
    proporcionales de facturas con bonificaciones o devoluciones. Las notas que
    cumplen lo anterior salvo emisor o proporción se rechazan con un aviso
    visible; el resto conserva la regla general. El reparto de tasas mezcladas
    queda para el fiscalista.
    """
    if _estatus_cancelado(factura.get("estatus_sat")) or (factura.get("moneda") or "") != "MXN":
        return {}, []
    conteo_notas = num_conceptos_notas or {}
    total = q(Decimal(factura["total"]))
    base_ppd = q(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))
    iva_ppd = q(Decimal(factura["iva_trasladado"]))
    rfc_ppd = str(factura.get("rfc_emisor") or "").strip().upper()
    pagos_ordenados = sorted(
        pagos,
        key=lambda p: (p["fecha_pago"], str(p.get("uuid_rep") or ""), str(p.get("docto_id") or "")),
    )
    elegibles: dict[str, dict] = {}
    rechazos: list[dict] = []
    consumido = CERO
    for nota in sorted(notas, key=lambda n: (n["fecha"], str(n["uuid_cfdi"]))):
        if _estatus_cancelado(nota.get("estatus_sat")) or (nota.get("moneda") or "") != "MXN":
            continue
        mes_nota = (nota["fecha"].year, nota["fecha"].month)
        hay_pago_posterior = any(
            (p["fecha_pago"].year, p["fecha_pago"].month) == mes_nota and p["fecha_pago"] > nota["fecha"]
            for p in pagos_ordenados
        )
        if not hay_pago_posterior:
            continue
        pagado_antes = sum(
            (Decimal(p["imp_pagado"]) for p in pagos_ordenados if p["fecha_pago"] < nota["fecha"]),
            CERO,
        )
        saldo = total - pagado_antes - consumido
        total_nota = q(Decimal(nota["total"]))
        if total_nota <= CERO or total_nota > saldo:
            continue
        base_nota = q(Decimal(nota["subtotal"]) - Decimal(nota["descuento"]))
        iva_nota = q(Decimal(nota["iva_trasladado"]))
        rfc_nota = str(nota.get("rfc_emisor") or "").strip().upper()
        motivo = None
        if rfc_nota != rfc_ppd:
            motivo = "emisor_distinto"
            mensaje = (
                f"Nota de crédito {nota['uuid_cfdi']} del {nota['fecha'].isoformat()} no se aplica al saldo de la PPD "
                f"{factura['uuid_cfdi']}: el emisor {rfc_nota or '(sin RFC)'} no coincide con el de la PPD "
                f"{rfc_ppd or '(sin RFC)'}. Se conserva el cálculo general de la nota y del pago."
            )
        else:
            base_ppd_c = _cargos(base_ppd)
            iva_ppd_c = _cargos(iva_ppd)
            base_nota_c = _cargos(base_nota)
            iva_nota_c = _cargos(iva_nota)
            if base_ppd_c > 0 and base_nota_c > 0:
                grupos_de_ppd = grupos_ppd or frozenset()
                grupos_de_nota = (grupos_notas or {}).get(str(nota["uuid_cfdi"])) or frozenset()
                if (
                    grupos_de_ppd and grupos_de_nota
                    and len(grupos_de_ppd) == 1 and grupos_de_nota == grupos_de_ppd
                ):
                    # La tolerancia de medio centavo por concepto solo absorbe
                    # redondeo dentro de una misma tasa única.
                    conceptos_ppd = max(1, int(num_conceptos_ppd or 0))
                    conceptos_nota = max(1, int(conteo_notas.get(str(nota["uuid_cfdi"]), 0) or 0))
                    tolerancia_doble = max(2, conceptos_ppd + conceptos_nota)
                    proporcion_igual = (
                        2 * abs(iva_nota_c * base_ppd_c - iva_ppd_c * base_nota_c)
                        <= base_ppd_c * tolerancia_doble
                    )
                else:
                    # Tasas distintas, mezcladas o sin conceptos: tolerancia
                    # fija de un centavo, como antes de O6.
                    proporcion_igual = (
                        abs(iva_nota_c * base_ppd_c - iva_ppd_c * base_nota_c)
                        <= base_ppd_c
                    )
            else:
                proporcion_igual = iva_ppd_c == 0 and iva_nota_c == 0
            if not proporcion_igual:
                motivo = "proporcion_iva_distinta"
                mensaje = (
                    f"Nota de crédito {nota['uuid_cfdi']} del {nota['fecha'].isoformat()} no se aplica al saldo de la PPD "
                    f"{factura['uuid_cfdi']}: la proporción de IVA de la nota ({format(iva_nota, 'f')} sobre "
                    f"{format(base_nota, 'f')}) difiere de la de la PPD ({format(iva_ppd, 'f')} sobre "
                    f"{format(base_ppd, 'f')}). Se conserva el cálculo general y el reparto queda para el fiscalista."
                )
        if motivo:
            rechazos.append({
                "tipo": "nota_ppd_no_aplicada",
                "factura_uuid": str(nota["uuid_cfdi"]),
                "uuid_relacionado": str(factura["uuid_cfdi"]),
                "fecha": nota["fecha"].isoformat(),
                "base": format(base_nota, "f"),
                "iva": format(iva_nota, "f"),
                "total": format(total_nota, "f"),
                "motivo_no_aplicacion": motivo,
                "mensaje": mensaje,
            })
            continue
        elegibles[str(nota["uuid_cfdi"])] = {
            "factura": nota,
            "total": total_nota,
            "base": base_nota,
            "iva": iva_nota,
        }
        consumido += total_nota
    return elegibles, rechazos


def libro_iva(con, tenant_id, anio: int, mes: int) -> dict:
    """Arma el libro de IVA del mes para la empresa dada."""
    inicio, fin = _intervalo_mes(anio, mes)
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ValueError("La empresa no existe.")
    rfc = empresa["rfc"]
    tenant_txt = str(tenant_id)
    hay_movimientos_bancarios = con.execute(
        "SELECT 1 FROM movimientos_bancarios WHERE tenant_id = %s LIMIT 1",
        (tenant_txt,),
    ).fetchone() is not None

    tratamientos: dict[str, tuple[str, str]] = {}
    for fila in con.execute(
        """
        SELECT f.uuid_cfdi, t.tratamiento, t.motivo
          FROM iva_tratamiento_factura t
          JOIN facturas f ON f.id = t.factura_id
         WHERE t.tenant_id = %s
        """,
        (str(tenant_id),),
    ).fetchall():
        if fila["tratamiento"] == "no_acreditable":
            tratamientos[fila["uuid_cfdi"]] = (fila["tratamiento"], fila["motivo"] or "")

    respaldo_bancario = _respaldo_bancario_por_rep(con)
    excluidas: dict[str, dict] = {}
    conceptos_no_cuadran: list[dict] = []

    def excluir(factura: dict, motivo: str) -> None:
        excluidas.setdefault(
            factura["uuid_cfdi"],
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

    # --- causado (facturas emitidas) --------------------------------------
    emitidas_mes = con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_emisor = %s AND tipo IN ('I', 'E')
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, inicio, fin),
    ).fetchall()

    # Cobros PUE conciliados en banco por el total asignado a cada factura
    # (diferencia 0) y con el reparto completo del movimiento. Solo esos
    # mueven el causado de una venta PUE al mes del cobro (caso 13).
    cobros_pue_emitidas: dict[str, date] = {}
    for mov in con.execute(
        """
        SELECT f.id AS factura_id, f.total, c.diferencia,
               c.importe_objetivo AS importe_objetivo,
               m.fecha AS fecha_mov, m.importe AS importe_mov,
               COALESCE(asignado.total_asignado, 0) AS importe_asignado_movimiento
          FROM conciliaciones_bancarias c
          JOIN movimientos_bancarios m ON m.id = c.movimiento_id
          JOIN facturas f ON f.id = c.objetivo_id
          LEFT JOIN (
              SELECT movimiento_id, SUM(importe_objetivo) AS total_asignado
                FROM conciliaciones_bancarias
               WHERE tenant_id = %s
               GROUP BY movimiento_id
          ) asignado ON asignado.movimiento_id = c.movimiento_id
         WHERE c.tenant_id = %s AND c.tipo_objetivo = 'factura'
           AND f.tenant_id = %s AND f.rfc_emisor = %s
           AND f.tipo = 'I' AND f.metodo_pago = 'PUE' AND f.moneda = 'MXN'
         ORDER BY m.fecha, f.uuid_cfdi
        """,
        (tenant_txt, tenant_txt, tenant_txt, rfc),
    ).fetchall():
        if (
            q(Decimal(mov["diferencia"])) == CERO
            and q(Decimal(mov["importe_objetivo"])) == q(Decimal(mov["total"]))
            and q(Decimal(mov["importe_asignado_movimiento"])) == q(Decimal(mov["importe_mov"]))
        ):
            cobros_pue_emitidas[str(mov["factura_id"])] = mov["fecha_mov"]

    reclasificados_causado: list[dict] = []
    emitidas_a_procesar: list[dict] = []
    ids_movidas_entrada: set[str] = set()
    for factura in emitidas_mes:
        cobro = cobros_pue_emitidas.get(str(factura["id"]))
        if (
            factura["tipo"] == "I"
            and factura["metodo_pago"] == "PUE"
            and factura["moneda"] == "MXN"
            and not _estatus_cancelado(factura["estatus_sat"])
            and cobro is not None
            and (cobro.year, cobro.month) != (anio, mes)
        ):
            reclasificados_causado.append({
                "factura_uuid": factura["uuid_cfdi"],
                "fecha_factura": factura["fecha"].isoformat(),
                "fecha_cobro": cobro.isoformat(),
                "periodo_causado": f"{cobro.year:04d}-{cobro.month:02d}",
                "direccion": "sale",
                "motivo": "PUE emitida cobrada en banco por el total en otro mes; se causa en el mes del cobro.",
            })
            continue
        emitidas_a_procesar.append(factura)

    # PUE de meses anteriores (o de otro mes) cuyo cobro conciliado cae en el
    # mes consultado: entran al causado de este mes y no del de su factura.
    for factura in con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_emisor = %s AND tipo = 'I' AND metodo_pago = 'PUE' AND moneda = 'MXN'
           AND lower(estatus_sat) NOT LIKE 'cancelad%%'
           AND NOT (fecha BETWEEN %s AND %s)
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, inicio, fin),
    ).fetchall():
        cobro = cobros_pue_emitidas.get(str(factura["id"]))
        if cobro is None or (cobro.year, cobro.month) != (anio, mes):
            continue
        ids_movidas_entrada.add(str(factura["id"]))
        reclasificados_causado.append({
            "factura_uuid": factura["uuid_cfdi"],
            "fecha_factura": factura["fecha"].isoformat(),
            "fecha_cobro": cobro.isoformat(),
            "periodo_origen": f"{factura['fecha'].year:04d}-{factura['fecha'].month:02d}",
            "direccion": "entra",
            "motivo": "PUE emitida cobrada en banco por el total en este mes; se causa aquí.",
        })
        emitidas_a_procesar.append(factura)

    conceptos_emitidas = _conceptos_por_factura(con, [f["id"] for f in emitidas_a_procesar])
    causado_rows: list[dict] = []
    causado_esperado_iva = 0
    facturas_causado = 0
    pue_candidatas: list[dict] = []
    for factura in emitidas_a_procesar:
        if _estatus_cancelado(factura["estatus_sat"]):
            excluir(factura, "factura cancelada ante el SAT")
            continue
        if factura["moneda"] != "MXN":
            excluir(factura, f"moneda extranjera ({factura['moneda']}); el libro solo procesa MXN")
            continue
        if (
            factura["tipo"] == "I"
            and factura["metodo_pago"] == "PUE"
            and str(factura["id"]) not in ids_movidas_entrada
        ):
            pue_candidatas.append({
                "factura": factura, "direccion": "cobro", "bloque": "causado",
                "rfc_contraparte": factura["rfc_receptor"], "nombre_contraparte": None,
            })
        esquema = _esquema_factura(factura, conceptos_emitidas.get(factura["id"], []))
        anotar_no_cuadre(factura, esquema)
        signo = 1 if factura["tipo"] == "I" else -1
        for fila in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
            causado_rows.append(
                _fila_final(
                    factura, fila, signo=signo,
                    contraparte_rfc=factura["rfc_receptor"], contraparte_nombre=None,
                    momento="factura",
                )
            )
        causado_esperado_iva += signo * _cargos(esquema["iva_decl"])
        facturas_causado += 1

    # --- PPD: pagos y notas de crédito relacionadas -----------------------
    ppd_facturas = con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_receptor = %s AND tipo = 'I' AND metodo_pago = 'PPD'
           AND fecha <= %s
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, fin),
    ).fetchall()
    conceptos_ppd = _conceptos_por_factura(con, [f["id"] for f in ppd_facturas])
    pagos_por_factura: dict[str, list[dict]] = {}
    notas_ppd_por_factura: dict[str, list[dict]] = {}
    if ppd_facturas:
        uuid_ppd = [f["uuid_cfdi"] for f in ppd_facturas]
        uuid_ppd_lower = [str(uuid).strip().lower() for uuid in uuid_ppd]
        for docto in con.execute(
            """
            SELECT d.id AS docto_id, d.uuid_factura, d.moneda_dr, d.equivalencia, d.num_parcialidad,
                   d.imp_pagado, d.saldo_anterior, d.saldo_insoluto,
                   c.uuid_rep, c.fecha_pago, c.forma_pago, c.monto_total
              FROM doctos_pago d
              JOIN complementos_pago c ON c.id = d.complemento_id
             WHERE d.uuid_factura = ANY(%s) AND c.fecha_pago <= %s
             ORDER BY c.fecha_pago, c.uuid_rep, d.num_parcialidad, d.id
            """,
            (uuid_ppd, fin),
        ).fetchall():
            pagos_por_factura.setdefault(docto["uuid_factura"], []).append(docto)
        for nota in con.execute(
            _SQL_FACTURA
            + """
             WHERE rfc_receptor = %s AND tipo = 'E'
               AND lower(uuid_relacionado) = ANY(%s) AND fecha <= %s
             ORDER BY fecha, uuid_cfdi
            """,
            (rfc, uuid_ppd_lower, fin),
        ).fetchall():
            notas_ppd_por_factura.setdefault(str(nota["uuid_relacionado"]).strip().lower(), []).append(nota)

    conceptos_nota_conteo: dict[str, int] = {}
    grupos_nota_iva: dict[str, frozenset[str]] = {}
    if notas_ppd_por_factura:
        notas_relacionadas = [
            nota for lista in notas_ppd_por_factura.values() for nota in lista
        ]
        conceptos_notas_ppd = _conceptos_por_factura(
            con, [nota["id"] for nota in notas_relacionadas],
        )
        conceptos_nota_conteo = {
            str(nota["uuid_cfdi"]): len(conceptos_notas_ppd.get(nota["id"], []))
            for nota in notas_relacionadas
        }
        grupos_nota_iva = {
            str(nota["uuid_cfdi"]): _grupos_iva_factura(conceptos_notas_ppd.get(nota["id"], []))
            for nota in notas_relacionadas
        }
    grupos_ppd_iva = {
        str(factura["id"]): _grupos_iva_factura(conceptos_ppd.get(factura["id"], []))
        for factura in ppd_facturas
    }

    notas_ppd_elegibles: dict[str, dict] = {}
    notas_aplicadas_por_factura: dict[str, list[dict]] = {}
    notas_ppd_aplicadas: list[dict] = []
    avisos_ppd: list[dict] = []
    for factura_ppd in ppd_facturas:
        elegibles, rechazos = _notas_ppd_aplicables(
            factura_ppd,
            pagos_por_factura.get(factura_ppd["uuid_cfdi"], []),
            notas_ppd_por_factura.get(str(factura_ppd["uuid_cfdi"]).strip().lower(), []),
            len(conceptos_ppd.get(factura_ppd["id"], [])),
            conceptos_nota_conteo,
            grupos_ppd_iva.get(str(factura_ppd["id"]), frozenset()),
            grupos_nota_iva,
        )
        for aviso in rechazos:
            fecha_aviso = date.fromisoformat(aviso["fecha"])
            if (fecha_aviso.year, fecha_aviso.month) == (anio, mes):
                avisos_ppd.append(aviso)
        for nota_uuid, datos in elegibles.items():
            notas_ppd_elegibles[nota_uuid] = datos
            notas_aplicadas_por_factura.setdefault(str(factura_ppd["uuid_cfdi"]), []).append(datos)
            nota = datos["factura"]
            notas_ppd_aplicadas.append({
                "factura_uuid": nota["uuid_cfdi"],
                "uuid_relacionado": factura_ppd["uuid_cfdi"],
                "fecha": nota["fecha"].isoformat(),
                "base": format(datos["base"], "f"),
                "iva": format(datos["iva"], "f"),
                "total": format(datos["total"], "f"),
                "motivo": "Nota de crédito recibida antes del pago de la PPD en el mismo mes; reduce el saldo pendiente.",
            })
    notas_ppd_aplicadas.sort(key=lambda n: (n["fecha"], n["factura_uuid"]))

    # --- recibidas del mes (PUE y notas de crédito) -----------------------
    recibidas_mes = con.execute(
        _SQL_FACTURA
        + """
         WHERE rfc_receptor = %s AND tipo IN ('I', 'E')
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi
        """,
        (rfc, inicio, fin),
    ).fetchall()
    conceptos_recibidas = _conceptos_por_factura(con, [f["id"] for f in recibidas_mes])
    recibidas_pue_ids = [
        f["id"] for f in recibidas_mes if f["tipo"] == "I" and f["metodo_pago"] == "PUE"
    ]
    conciliaciones_recibidas: dict[str, list[dict]] = {}
    if recibidas_pue_ids:
        for mov in con.execute(
            """
            SELECT c.objetivo_id, c.diferencia, m.fecha, m.importe
              FROM conciliaciones_bancarias c
              JOIN movimientos_bancarios m ON m.id = c.movimiento_id
             WHERE c.tipo_objetivo = 'factura' AND c.objetivo_id = ANY(%s)
            """,
            (recibidas_pue_ids,),
        ).fetchall():
            conciliaciones_recibidas.setdefault(str(mov["objetivo_id"]), []).append(dict(mov))

    acreditable_rows: list[dict] = []
    no_acreditable_rows: list[dict] = []
    pue_esperado_iva = 0
    libro_pue_iva = 0
    facturas_pue = 0
    pendiente_pue: list[dict] = []
    avisos_pue_extra: list[dict] = []
    for factura in recibidas_mes:
        if _estatus_cancelado(factura["estatus_sat"]):
            excluir(factura, "factura cancelada ante el SAT")
            continue
        if factura["moneda"] != "MXN":
            excluir(factura, f"moneda extranjera ({factura['moneda']}); el libro solo procesa MXN")
            continue
        es_nota = factura["tipo"] == "E"
        if not es_nota and factura["metodo_pago"] != "PUE":
            continue  # los PPD se acreditan cuando se pagan
        if es_nota and str(factura["uuid_cfdi"]) in notas_ppd_elegibles:
            continue  # ya reduce el saldo y el pendiente de la PPD relacionada
        tratamiento, motivo = tratamientos.get(factura["uuid_cfdi"], ("acreditable", ""))
        if not es_nota and factura["metodo_pago"] == "PUE":
            candidata = {
                "factura": factura, "direccion": "pago", "bloque": "acreditable",
                "rfc_contraparte": factura["rfc_emisor"], "nombre_contraparte": factura["nombre_emisor"],
            }
            conciliaciones = conciliaciones_recibidas.get(str(factura["id"]), [])
            sin_pago = not conciliaciones
            forma = str(factura["forma_pago"] or "").strip()
            if sin_pago:
                if (
                    tratamiento != "no_acreditable"
                    and hay_movimientos_bancarios
                    and forma in FORMAS_PAGO_BANCO
                ):
                    iva_c = _cargos(Decimal(factura["iva_trasladado"]))
                    base_c = _cargos(
                        Decimal(factura["subtotal"]) - Decimal(factura["descuento"])
                    )
                    pendiente_pue.append({
                        "factura_uuid": factura["uuid_cfdi"],
                        "rfc_emisor": factura["rfc_emisor"],
                        "nombre_emisor": factura["nombre_emisor"],
                        "fecha_factura": factura["fecha"].isoformat(),
                        "total": format(q(Decimal(factura["total"])), "f"),
                        "base_total": _fmt(base_c),
                        "iva_total": _fmt(iva_c),
                        "iva_pendiente": _fmt(iva_c),
                        "tratamiento": tratamiento,
                        "motivo": "PUE recibida sin pago conciliado en banco; IVA pendiente de comprobar pago.",
                    })
                    candidata["en_pendiente_pue"] = True
                    pue_candidatas.append(candidata)
                    continue
                if not hay_movimientos_bancarios or forma not in FORMAS_PAGO_BANCO:
                    motivo_nv = (
                        "sin_movimientos_bancarios"
                        if not hay_movimientos_bancarios
                        else "forma_pago_no_bancaria"
                    )
                    avisos_pue_extra.append(_aviso_pue_no_verificable(candidata, fin, motivo_nv))
                else:
                    pue_candidatas.append(candidata)
            else:
                pue_candidatas.append(candidata)
        esquema = _esquema_factura(factura, conceptos_recibidas.get(factura["id"], []))
        anotar_no_cuadre(factura, esquema)
        signo = -1 if es_nota else 1
        destino = no_acreditable_rows if tratamiento == "no_acreditable" else acreditable_rows
        for fila in esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else []):
            nueva = _fila_final(
                factura, fila, signo=signo,
                contraparte_rfc=factura["rfc_emisor"], contraparte_nombre=factura["nombre_emisor"],
                momento="factura", tratamiento=tratamiento, motivo_tratamiento=motivo,
            )
            destino.append(nueva)
            libro_pue_iva += _cargos(Decimal(nueva["iva"]))
        pue_esperado_iva += signo * _cargos(esquema["iva_decl"])
        facturas_pue += 1

    # --- PPD: IVA acreditable en el mes del pago --------------------------
    ppd_esperado_iva = 0
    libro_ppd_iva = 0
    pagos_ppd_periodo = 0
    pagos_ppd_con_respaldo = 0
    avisos_rep: list[dict] = []
    reps_ppd_vistos: set[str] = set()
    pendiente_ppd: list[dict] = []
    for factura in ppd_facturas:
        uuid = factura["uuid_cfdi"]
        if _estatus_cancelado(factura["estatus_sat"]):
            if inicio <= factura["fecha"] <= fin:
                excluir(factura, "factura cancelada ante el SAT")
            continue
        pagos = pagos_por_factura.get(uuid, [])
        for pago in pagos:
            uuid_rep = str(pago["uuid_rep"])
            if uuid_rep in reps_ppd_vistos:
                continue
            reps_ppd_vistos.add(uuid_rep)
            avisos_rep.append({
                "tipo": "rep_estatus_sin_consultar",
                "factura_uuid": uuid,
                "uuid_rep": uuid_rep,
                "fecha_pago": pago["fecha_pago"].isoformat(),
                "mensaje": "Estatus del REP sin consultar en el SAT",
            })
        if factura["moneda"] != "MXN":
            excluir(factura, f"moneda extranjera ({factura['moneda']}); el libro solo procesa MXN")
            continue
        if any(p["moneda_dr"] != "MXN" for p in pagos):
            excluir(factura, "pago en moneda extranjera; el libro solo procesa pagos MXN")
            continue
        esquema = _esquema_factura(factura, conceptos_ppd.get(factura["id"], []))
        anotar_no_cuadre(factura, esquema)
        total = q(Decimal(factura["total"]))
        base_decl = esquema["base_decl"]
        iva_decl = esquema["iva_decl"]
        tratamiento, motivo = tratamientos.get(uuid, ("acreditable", ""))
        destino = no_acreditable_rows if tratamiento == "no_acreditable" else acreditable_rows

        filas_grupo = esquema["filas"] + ([esquema["ajuste"]] if esquema["ajuste"] else [])
        base_pesos: dict[str, int] = {}
        iva_pesos: dict[str, int] = {}
        grupo_info: dict[str, dict] = {}
        for fila in filas_grupo:
            grupo = fila["grupo"]
            base_pesos[grupo] = base_pesos.get(grupo, 0) + _cargos(fila["base"])
            iva_pesos[grupo] = iva_pesos.get(grupo, 0) + _cargos(fila["iva"])
            info = grupo_info.setdefault(grupo, {"tasa": fila.get("tasa"), "revisar": False, "motivo": None})
            if fila["revisar"]:
                info["revisar"] = True
                info["motivo"] = info["motivo"] or fila.get("motivo")

        if iva_pesos and sum(iva_pesos.values()) != _cargos(iva_decl):
            # El ajuste de cabecera ya cuadra los pesos; esto es una red de seguridad.
            iva_pesos = {g: 0 for g in iva_pesos}
            iva_pesos["ajuste_cabecera"] = _cargos(iva_decl)
            base_pesos = {g: 0 for g in base_pesos}
            base_pesos["ajuste_cabecera"] = _cargos(base_decl)
            grupo_info["ajuste_cabecera"] = {"tasa": None, "revisar": True, "motivo": "Ajuste de cabecera."}

        notas_aplicadas = notas_aplicadas_por_factura.get(uuid, [])
        notas_total = sum((q(Decimal(d["total"])) for d in notas_aplicadas), CERO)
        notas_iva = sum((_cargos(Decimal(d["iva"])) for d in notas_aplicadas), 0)
        capacidad_pagos = total - notas_total
        if capacidad_pagos < CERO:
            capacidad_pagos = CERO

        pagado_antes = sum((Decimal(p["imp_pagado"]) for p in pagos if p["fecha_pago"] < inicio), CERO)
        pagado_antes_efectivo = min(pagado_antes, capacidad_pagos)
        base_prev, iva_prev = _asignacion_acumulada(
            pagado_antes_efectivo, total, base_decl, iva_decl, base_pesos, iva_pesos
        )
        acumulado_pagado = pagado_antes
        hay_pago_mes = False
        for pago in pagos:
            if pago["fecha_pago"] < inicio:
                continue
            hay_pago_mes = True
            acumulado_pagado += Decimal(pago["imp_pagado"])
            pagado_efectivo = min(acumulado_pagado, capacidad_pagos)
            base_actual, iva_actual = _asignacion_acumulada(
                pagado_efectivo, total, base_decl, iva_decl, base_pesos, iva_pesos
            )
            evidencia = _pago_publico(pago, respaldo_bancario.get(pago["uuid_rep"]))
            for grupo in base_pesos:
                delta_base = base_actual.get(grupo, 0) - base_prev.get(grupo, 0)
                delta_iva = iva_actual.get(grupo, 0) - iva_prev.get(grupo, 0)
                if delta_base == 0 and delta_iva == 0:
                    continue
                info = grupo_info.get(grupo, {"tasa": None, "revisar": False, "motivo": None})
                fila = {
                    "grupo": grupo, "tasa": info["tasa"], "concepto_id": None,
                    "clave_prod_serv": None,
                    "descripcion": f"Pago PPD proporcional al grupo {grupo}",
                    "base": _monto(delta_base), "iva": _monto(delta_iva),
                    "revisar": info["revisar"], "motivo": info["motivo"],
                    "origen": "pago_ppd",
                }
                destino.append(
                    _fila_final(
                        factura, fila, signo=1,
                        contraparte_rfc=factura["rfc_emisor"], contraparte_nombre=factura["nombre_emisor"],
                        momento="pago", tratamiento=tratamiento, motivo_tratamiento=motivo,
                        pago=evidencia, origen="pago_ppd",
                    )
                )
                libro_ppd_iva += delta_iva
            ppd_esperado_iva += sum(iva_actual.values()) - sum(iva_prev.values())
            base_prev, iva_prev = base_actual, iva_actual
            pagos_ppd_periodo += 1
            if respaldo_bancario.get(pago["uuid_rep"]) is not None:
                pagos_ppd_con_respaldo += 1

        if hay_pago_mes and acumulado_pagado + notas_total > total:
            exceso = q(acumulado_pagado + notas_total - total)
            avisos_ppd.append({
                "tipo": "ppd_pago_excede_total",
                "factura_uuid": uuid,
                "fecha_factura": factura["fecha"].isoformat(),
                "rfc_contraparte": factura["rfc_emisor"],
                "nombre_contraparte": factura["nombre_emisor"],
                "total": format(total, "f"),
                "pagado_acumulado": format(acumulado_pagado, "f"),
                "notas_aplicadas": format(notas_total, "f"),
                "exceso": format(exceso, "f"),
                "mensaje": (
                    f"Factura PPD del {factura['fecha'].isoformat()} por {format(total, 'f')}: pagos acumulados "
                    f"{format(acumulado_pagado, 'f')} más notas aplicadas {format(notas_total, 'f')} superan el total "
                    f"por {format(exceso, 'f')}; el exceso no se acredita y el IVA se limita al saldo después de notas."
                ),
            })

        if tratamiento != "no_acreditable":
            acum_iva = sum(iva_prev.values())
            acum_base = sum(base_prev.values())
            iva_pendiente = _cargos(iva_decl) - acum_iva - notas_iva
            if iva_pendiente != 0:
                pendiente = {
                    "factura_uuid": uuid,
                    "rfc_emisor": factura["rfc_emisor"],
                    "nombre_emisor": factura["nombre_emisor"],
                    "fecha_factura": factura["fecha"].isoformat(),
                    "total": format(total, "f"),
                    "pagado_acumulado": format(q(min(acumulado_pagado, total)), "f"),
                    "base_total": format(base_decl, "f"),
                    "iva_total": format(iva_decl, "f"),
                    "base_acreditable_acumulada": _monto(acum_base),
                    "iva_acreditable_acumulado": _monto(acum_iva),
                    "iva_pendiente": _monto(iva_pendiente),
                    "tratamiento": tratamiento,
                }
                if notas_iva:
                    pendiente["iva_notas_credito"] = _monto(notas_iva)
                pendiente_ppd.append(pendiente)

    movimientos_pue: dict[str, list[dict]] = {}
    if pue_candidatas:
        ids_pue = [f["factura"]["id"] for f in pue_candidatas]
        for movimiento in con.execute(
            """
            SELECT c.objetivo_id, c.conciliado_en, c.origen, c.diferencia,
                   c.importe_objetivo,
                   m.id AS movimiento_id, m.fecha, m.tipo, m.importe, m.moneda,
                   m.referencia, m.descripcion,
                   COALESCE(total.enlaces_movimiento, 1) AS enlaces_movimiento,
                   COALESCE(total.importe_asignado_movimiento, c.importe_objetivo)
                       AS importe_asignado_movimiento
              FROM conciliaciones_bancarias c
              JOIN movimientos_bancarios m ON m.id = c.movimiento_id
              LEFT JOIN (
                  SELECT movimiento_id, COUNT(*) AS enlaces_movimiento,
                         SUM(importe_objetivo) AS importe_asignado_movimiento
                    FROM conciliaciones_bancarias
                   WHERE tenant_id = %s
                   GROUP BY movimiento_id
              ) total ON total.movimiento_id = c.movimiento_id
             WHERE c.tenant_id = %s AND c.tipo_objetivo = 'factura'
               AND c.objetivo_id = ANY(%s)
             ORDER BY c.objetivo_id, m.fecha, m.id
            """,
            (tenant_txt, tenant_txt, ids_pue),
        ).fetchall():
            movimientos_pue.setdefault(str(movimiento["objetivo_id"]), []).append(dict(movimiento))
    avisos_pue = _avisos_pue(
        pue_candidatas, movimientos_pue, fin, hay_movimientos_bancarios=hay_movimientos_bancarios
    )

    causado = _resumen(causado_rows)
    acreditable = _resumen(acreditable_rows)
    no_acreditable = _resumen(no_acreditable_rows)

    causado_libro = _cargos(Decimal(causado["total_iva"]))
    acreditable_libro = _cargos(Decimal(acreditable["total_iva"]))
    no_acreditable_libro = _cargos(Decimal(no_acreditable["total_iva"]))
    diferencia_causado = causado_libro - causado_esperado_iva
    diferencia_pue = libro_pue_iva - pue_esperado_iva
    diferencia_ppd = libro_ppd_iva - ppd_esperado_iva
    cuadre = {
        "cuadra": diferencia_causado == 0 and diferencia_pue == 0 and diferencia_ppd == 0,
        "causado_declarado": _fmt(causado_esperado_iva),
        "causado_libro": _fmt(causado_libro),
        "diferencia_causado": _fmt(diferencia_causado),
        "pue_declarado": _fmt(pue_esperado_iva),
        "pue_libro": _fmt(libro_pue_iva),
        "diferencia_pue": _fmt(diferencia_pue),
        "ppd_pagos_iva": _fmt(ppd_esperado_iva),
        "ppd_libro": _fmt(libro_ppd_iva),
        "diferencia_ppd": _fmt(diferencia_ppd),
        "facturas_causado": facturas_causado,
        "facturas_recibidas_pue": facturas_pue,
        "facturas_pendientes_pue": len(pendiente_pue),
        "pagos_ppd_periodo": pagos_ppd_periodo,
        "ppd_pagos_con_respaldo_bancario": pagos_ppd_con_respaldo,
        "ppd_pagos_sin_respaldo_bancario": pagos_ppd_periodo - pagos_ppd_con_respaldo,
        "conceptos_no_cuadran": conceptos_no_cuadran,
    }
    pendiente_total = sum((_cargos(Decimal(p["iva_pendiente"])) for p in pendiente_ppd), 0)
    pendiente_pue_total = sum((_cargos(Decimal(p["iva_pendiente"])) for p in pendiente_pue), 0)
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
        "notas_ppd_aplicadas": notas_ppd_aplicadas,
        "reclasificados": {"causado": reclasificados_causado},
        "pendiente_causar_iva": "0.00",
        "excluidas": list(excluidas.values()),
        "avisos": avisos_pue_extra + avisos_pue + avisos_ppd + avisos_rep,
        "cuadre": cuadre,
        "procedencia": {
            "servicio": "auditoria",
            "motor": "engine/iva.py",
            "base_fiscal": iva_huella.BASE_FISCAL,
            "generado_en": datetime.now(timezone.utc).isoformat(),
            "hash_entradas": hash_entradas,
        },
    }
