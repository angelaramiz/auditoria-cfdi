# -*- coding: utf-8 -*-
"""Pruebas unitarias de la conciliación bancaria de solo lectura en Contabilidad.

No requieren PostgreSQL, FastAPI, Node ni red: cubren la sanitización de cuentas
y CLABE, el sobre de Auditoría, la validación de empresa/periodo/respuesta, la
comparación «En Contabilidad» por factura enlazada y la orquestación sin
transacción abierta mientras se espera a Auditoría.
"""

from __future__ import annotations

import contextlib
import copy
import json
import pathlib
import sys
import time
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import banco_puente  # noqa: E402

FALLOS: list[str] = []
RFC = "GHA180912Q34"
EMPRESA = "Grupo Halcón"
CUENTA_COMPLETA = "9876543210123456"
CUENTA_USD = "0011223344556677"
CLABE = "032180000118359719"
TOKEN = "token-de-prueba-muy-secreto-1234567890"

UUID_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
UUID_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
UUID_C = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UUID_D = "dddddddd-dddd-dddd-dddd-dddddddddddd"
UUID_E = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
UUID_REP = "88888888-8888-8888-8888-888888888888"


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def reporte_base(*, anio: int = 2026, mes: int = 11, rfc: str = RFC) -> dict:
    desde = f"{anio:04d}-{mes:02d}-01"
    hasta = f"{anio:04d}-{mes:02d}-30" if mes != 2 else f"{anio:04d}-02-28"
    return {
        "periodo": {
            "anio": anio, "mes": mes, "desde": desde, "hasta": hasta,
            "empresa_rfc": rfc, "empresa_nombre": EMPRESA,
        },
        "cuentas": [
            {"id": "c1", "banco": "Banco Uno", "nombre": "Operativa", "cuenta": CUENTA_COMPLETA, "moneda": "MXN"},
            {"id": "c2", "banco": "Banco Dos", "nombre": "Dólares", "cuenta": CUENTA_USD, "moneda": "USD"},
        ],
        "resumen": {
            "movimientos": 1, "conciliados": 1, "sin_conciliar": 0,
            "por_moneda": {
                "MXN": {
                    "abonos": {"count": 0, "importe": "0.00"},
                    "cargos": {"count": 1, "importe": "100.00"},
                    "conciliados": 1, "sin_conciliar": 0,
                    "conciliados_importe": "100.00", "sin_conciliar_importe": "0.00",
                    "diferencia_absoluta": "0.00", "conciliado_al_centavo": True,
                },
            },
        },
        "conciliados": [],
        "sin_conciliar": [],
        "rep_sin_respaldo": [],
        "facturas_pue_sin_respaldo": [],
        "nota_facturas_pue": "Las facturas PUE sin respaldo son una señal para revisar.",
        "estados": [],
        "estados_con_diferencia_saldo": [],
    }


def sobre_valido(reporte: dict | None = None, *, anio: int = 2026, mes: int = 11,
                 rfc: str = RFC, generado_en: str = "2026-12-23T18:00:00+00:00") -> dict:
    rep = reporte if reporte is not None else reporte_base(anio=anio, mes=mes, rfc=rfc)
    desde = f"{anio:04d}-{mes:02d}-01"
    hasta = f"{anio:04d}-{mes:02d}-30" if mes != 2 else f"{anio:04d}-02-28"
    return {
        "servicio": "auditoria",
        "version": 1,
        "empresa": {"rfc": rfc, "nombre": EMPRESA},
        "periodo": {"anio": anio, "mes": mes, "desde": desde, "hasta": hasta},
        "generado_en": generado_en,
        "reporte": rep,
    }


def prueba_sanitizacion() -> None:
    print("Sanitización de cuenta y CLABE en todo el reporte")
    reporte = reporte_base()
    reporte["cuentas"][0]["clabe"] = CLABE
    reporte["cuentas"][0]["cuenta_nombre"] = f"Cuenta {CUENTA_COMPLETA}"
    movimiento = {
        "id": "m1", "cuenta_id": "c1", "banco": "Banco Uno",
        "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
        "fecha": "2026-11-20", "tipo": "cargo", "importe": "100.00", "moneda": "MXN",
        "descripcion": (
            f"PAGO A CUENTA {CUENTA_COMPLETA} CLABE {CLABE} "
            "FOLIO 0001234567890 FACT 12345678901234"
        ),
        "referencia": "REF-1", "saldo": "900.00",
    }
    enlace = {
        "id": "e1", "tipo_objetivo": "factura", "origen": "manual",
        "importe_objetivo": "100.00", "diferencia": "0.00",
        "objetivo": {"tipo": "factura", "uuid": UUID_A, "importe": "100.00", "moneda": "MXN"},
    }
    reporte["conciliados"] = [{
        "movimiento": copy.deepcopy(movimiento),
        "conciliacion": copy.deepcopy(enlace),
        "conciliaciones": [copy.deepcopy(enlace)],
        "reparto": False,
    }]
    reporte["sin_conciliar"] = [{
        "movimiento": copy.deepcopy(movimiento),
        "sugerencias": [],
        "repartos_sugeridos": [],
    }]
    for clave in ("rep_sin_respaldo", "facturas_pue_sin_respaldo"):
        reporte[clave] = [{
            "tipo_objetivo": "factura", "uuid": UUID_B, "direccion": "pago",
            "fecha": "2026-11-20", "importe": "200.00", "moneda": "MXN",
            "contraparte_rfc": "P1", "contraparte_nombre": "Proveedor",
            "movimientos_parecidos": [{
                "movimiento_id": "m9", "fecha": "2026-11-20", "tipo": "cargo",
                "importe": "200.00", "moneda": "MXN", "banco": "Banco Dos",
                "cuenta": CUENTA_USD, "cuenta_nombre": f"Cuenta {CUENTA_USD}",
                "descripcion": f"Pago {CUENTA_USD} / {CLABE}",
            }],
        }]
    reporte["estados"] = [{
        "id": "x1", "cuenta_id": "c1", "archivo": f"estado_{CUENTA_COMPLETA}.csv",
        "moneda": "MXN", "periodo_desde": "2026-11-01", "periodo_hasta": "2026-11-30",
        "saldo_inicial": "1000.00", "saldo_final": "900.00",
        "total_abonos": "0.00", "total_cargos": "100.00",
        "cuadre_saldo": {"cuadra": True},
        "filas_ignoradas": [{"fila": 2, "motivo": f"cuenta {CUENTA_COMPLETA} CLABE {CLABE}"}],
        "banco": "Banco Uno", "cuenta": CUENTA_COMPLETA, "cuenta_nombre": f"Operativa {CUENTA_COMPLETA}",
    }]
    reporte["estados_con_diferencia_saldo"] = ["x1"]

    original = copy.deepcopy(reporte)
    saneado = banco_puente.sanitizar_reporte(reporte, [CUENTA_COMPLETA, CUENTA_USD, CLABE])
    texto = json.dumps(saneado, ensure_ascii=False)
    revisar(reporte == original, "sanitizar no modifica el reporte recibido")
    revisar(CUENTA_COMPLETA not in texto and CUENTA_USD not in texto and CLABE not in texto,
            "ninguna cuenta completa ni CLABE aparece en el JSON saneado")
    revisar('"clabe"' not in texto.lower(), "el campo clabe no sale en la respuesta")
    revisar(saneado["cuentas"][0]["cuenta"].endswith("3456")
            and saneado["cuentas"][0]["cuenta"].startswith("****")
            and CUENTA_COMPLETA not in saneado["cuentas"][0]["cuenta"],
            "la cuenta de la lista conserva solo los últimos 4 dígitos")
    revisar(saneado["cuentas"][1]["cuenta"] == "****6677",
            "una cuenta de otra moneda también queda enmascarada")
    c1 = saneado["conciliados"][0]
    revisar(c1["movimiento"]["cuenta"] == "****3456"
            and c1["conciliacion"]["objetivo"]["uuid"] == UUID_A
            and c1["conciliaciones"][0]["importe_objetivo"] == "100.00",
            "el movimiento conciliado conserva importes y objetivo con la cuenta enmascarada")
    revisar(saneado["sin_conciliar"][0]["movimiento"]["cuenta"] == "****3456",
            "el movimiento sin conciliar también queda enmascarado")
    parecido = saneado["facturas_pue_sin_respaldo"][0]["movimientos_parecidos"][0]
    revisar(parecido["cuenta"] == "****6677" and "cuenta_nombre" in parecido,
            "los movimientos parecidos de documentos sin respaldo conservan la cuenta enmascarada")
    revisar(saneado["estados"][0]["cuenta"] == "****3456"
            and saneado["conciliados"][0]["movimiento"]["cuenta_nombre"] == "Operativa",
            "el estado de cuenta se enmascara y el alias sin número no se altera")
    revisar(saneado["periodo"]["empresa_rfc"] == RFC
            and saneado["resumen"]["movimientos"] == 1
            and saneado["estados_con_diferencia_saldo"] == ["x1"],
            "los demás campos del reporte se conservan íntegros")
    descripcion = saneado["conciliados"][0]["movimiento"]["descripcion"]
    revisar("FOLIO ****7890 FACT ****1234" in descripcion
            and "0001234567890" not in descripcion and "12345678901234" not in descripcion
            and CUENTA_COMPLETA not in descripcion and CLABE not in descripcion,
            "el enmascarado tapa folios y números largos en texto libre y conserva solo los últimos 4")

    print("Sobre de servicio de Auditoría")
    momento = datetime(2026, 12, 23, 18, 30, tzinfo=timezone.utc)
    sobre = banco_puente.armar_sobre_auditoria(
        {"rfc": RFC, "nombre": EMPRESA}, reporte, [CUENTA_COMPLETA, CUENTA_USD, CLABE], generado_en=momento
    )
    texto_sobre = json.dumps(sobre, ensure_ascii=False)
    revisar(sobre["servicio"] == "auditoria" and sobre["version"] == 1
            and sobre["empresa"] == {"rfc": RFC, "nombre": EMPRESA}
            and sobre["periodo"]["anio"] == 2026 and sobre["periodo"]["mes"] == 11
            and sobre["generado_en"] == momento.isoformat(),
            "el sobre incluye empresa, periodo y hora de generación")
    revisar(CUENTA_COMPLETA not in texto_sobre and CUENTA_USD not in texto_sobre and CLABE not in texto_sobre,
            "el sobre completo nunca contiene cuenta completa ni CLABE")
    revisar(sobre["reporte"]["cuentas"][0]["cuenta"] == "****3456",
            "el reporte dentro del sobre sale enmascarado")


def prueba_enmascarado_textos_libres() -> None:
    print("Enmascarado de números largos en descripciones, referencias y textos libres")
    reporte = reporte_base()
    casos = [
        ("transf_10_ref", "TRANSF A TERCERO CTA 0123456789", "0123456789",
         "TRANSF A TERCERO CTA ****6789", "****6789"),
        ("transf_11", "TRANSF A TERCERO CTA 01234567890", "REF 01234567890",
         "TRANSF A TERCERO CTA ****7890", "REF ****7890"),
        ("tarjeta", "PAGO TARJETA 4152313412341234", "4152313412341234",
         "PAGO TARJETA ****1234", "****1234"),
        ("amex", "PAGO TARJETA AMEX 378282246310005", "378282246310005",
         "PAGO TARJETA AMEX ****0005", "****0005"),
        ("clabe_grupos", "SPEI TERCERO CLABE 032 180 00098765432 1", "032 180 00098765432 1",
         "SPEI TERCERO CLABE ****4321", "****4321"),
        ("pegados_etiqueta", "CTA0123456789 CLABE032180000118359718 TRAB01234567890 "
         f"CLABE_CONOCIDA {CLABE}",
         "CTA0123456789", "CTA****6789 CLABE****9718 TRAB****7890 CLABE_CONOCIDA ****",
         "CTA****6789"),
        ("fact", "FACT 12345678901234", "FACT 12345678901234", "FACT ****1234", "FACT ****1234"),
        ("folio", "FOLIO 0001234567890", "0001234567890", "FOLIO ****7890", "****7890"),
        ("seguro", "DEPOSITO REF 123456789 FECHA 2026-11-20 IMPORTE 1160.00",
         "REF 123456789", "DEPOSITO REF 123456789 FECHA 2026-11-20 IMPORTE 1160.00", "REF 123456789"),
        ("uuid_y_rastreo",
         "UUID 12345678-1234-4123-8123-123456789012 RASTREO MBAN0101260000000012345678 "
         "CLAVE 2026010140014TRAPP",
         "2026010140014TRAPP",
         "UUID 12345678-1234-4123-8123-123456789012 RASTREO MBAN0101260000000012345678 "
         "CLAVE 2026010140014TRAPP", "2026010140014TRAPP"),
    ]
    movimientos = []
    for indice, (_clave, descripcion, referencia, _desc_esperada, _ref_esperada) in enumerate(casos):
        movimientos.append({
            "id": f"m{indice}", "cuenta_id": "c1", "banco": "Banco Uno",
            "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
            "fecha": "2026-11-20", "tipo": "cargo", "importe": "100.00", "moneda": "MXN",
            "descripcion": descripcion, "referencia": referencia, "saldo": "900.00",
        })
    movimientos.append({
        "id": "m_seguro", "cuenta_id": "c1", "banco": "Banco Uno",
        "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
        "fecha": "2026-11-20", "fecha_valor": "2026-11-20", "tipo": "cargo",
        "importe": "123456789012.34", "moneda": "MXN",
        "descripcion": "MOVIMIENTO CON FECHA 2026-11-20 Y UUID 12345678-1234-4123-8123-123456789012",
        "referencia": "UUID 12345678-1234-4123-8123-123456789012",
        "clave_rastreo": "99887766554433221100", "saldo": "900.00",
    })
    reporte["sin_conciliar"] = [
        {"movimiento": mov, "sugerencias": [], "repartos_sugeridos": []} for mov in movimientos
    ]
    saneado = banco_puente.sanitizar_reporte(reporte, [CUENTA_COMPLETA, CLABE])
    filas = [item["movimiento"] for item in saneado["sin_conciliar"]]
    for indice, (clave, _descripcion, _referencia, desc_esperada, ref_esperada) in enumerate(casos):
        fila = filas[indice]
        revisar(fila["descripcion"] == desc_esperada and fila["referencia"] == ref_esperada,
                f"enmascarado de texto libre ({clave}) deja solo los últimos 4")
    fila_segura = filas[len(casos)]
    revisar(fila_segura["fecha"] == "2026-11-20"
            and fila_segura["fecha_valor"] == "2026-11-20"
            and fila_segura["importe"] == "123456789012.34"
            and fila_segura["clave_rastreo"] == "99887766554433221100"
            and fila_segura["referencia"] == "UUID 12345678-1234-4123-8123-123456789012",
            "fechas ISO, importes y clave de rastreo en su campo propio no se alteran")
    texto = json.dumps(saneado, ensure_ascii=False)
    prohibidos = (
        "0123456789", "01234567890", "4152313412341234", "378282246310005",
        "00098765432", "032 180 00098765432 1", "032180000118359719",
        "12345678901234", "0001234567890",
    )
    revisar(all(numero not in texto for numero in prohibidos),
            "ningún número sensible de 10+ dígitos completo queda en el JSON saneado")
    revisar("CTA ****6789" in texto and "TARJETA ****1234" in texto
            and "AMEX ****0005" in texto and "CLABE ****4321" in texto
            and "FACT ****1234" in texto and "FOLIO ****7890" in texto,
            "los números largos de terceros quedan con prefijo **** y últimos 4")
    revisar("DEPOSITO REF 123456789" in texto and "FECHA 2026-11-20" in texto
            and "12345678-1234-4123-8123-123456789012" in texto
            and "MBAN0101260000000012345678" in texto and "2026010140014TRAPP" in texto,
            "folios de 9 dígitos, fechas, UUID y claves de rastreo siguen visibles")
    validado = banco_puente.validar_respuesta_remota(sobre_valido(reporte), 2026, 11, RFC)
    texto_validado = json.dumps(validado, ensure_ascii=False)
    revisar(all(numero not in texto_validado for numero in prohibidos)
            and "CTA ****6789" in texto_validado and "DEPOSITO REF 123456789" in texto_validado,
            "la validación remota de Contabilidad también aplica el enmascarado corregido")


def prueba_validacion() -> None:
    print("Validación de la respuesta remota en Contabilidad")
    ok = banco_puente.validar_respuesta_remota(sobre_valido(), 2026, 11, RFC.lower())
    revisar(ok["empresa"]["rfc"] == RFC and ok["periodo"]["mes"] == 11
            and ok["generado_en"] == "2026-12-23T18:00:00+00:00"
            and ok["reporte"]["periodo"]["empresa_rfc"] == RFC,
            "una respuesta de la misma empresa y periodo se acepta")
    revisar(ok["reporte"]["cuentas"][0]["cuenta"] == "****3456",
            "la validación de Contabilidad también enmascara cualquier cuenta recibida")

    otro = sobre_valido()
    otro["empresa"]["rfc"] = "OTR010101AB1"
    try:
        banco_puente.validar_respuesta_remota(otro, 2026, 11, RFC)
        revisar(False, "un RFC de otra empresa debe rechazarse")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("otra empresa" in str(error).lower(), "un RFC de otra empresa se rechaza con motivo")

    reporte_rfc = reporte_base()
    reporte_rfc["periodo"]["empresa_rfc"] = "OTR010101AB1"
    try:
        banco_puente.validar_respuesta_remota(sobre_valido(reporte_rfc), 2026, 11, RFC)
        revisar(False, "el RFC del reporte distinto debe rechazarse")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("otra empresa" in str(error).lower(), "el RFC distinto dentro del reporte se rechaza")

    for nombre, cambio in (
        ("periodo del sobre", lambda s: s["periodo"].__setitem__("mes", 12)),
        ("periodo del reporte", lambda s: s["reporte"]["periodo"].__setitem__("mes", 12)),
        ("fechas del sobre", lambda s: s["periodo"].__setitem__("hasta", "2026-11-29")),
        ("fechas del reporte", lambda s: s["reporte"]["periodo"].__setitem__("desde", "2026-11-02")),
    ):
        malo = sobre_valido()
        cambio(malo)
        try:
            banco_puente.validar_respuesta_remota(malo, 2026, 11, RFC)
            revisar(False, f"periodo distinto ({nombre}) debe rechazarse")
        except banco_puente.ErrorBancoContabilidad as error:
            revisar("periodo" in str(error).lower(), f"periodo distinto ({nombre}) se rechaza con motivo")

    for nombre, mutar in (
        ("sin servicio", lambda s: s.pop("servicio")),
        ("servicio incorrecto", lambda s: s.__setitem__("servicio", "contabilidad")),
        ("sin reporte", lambda s: s.pop("reporte")),
        ("reporte no objeto", lambda s: s.__setitem__("reporte", [])),
        ("sin resumen", lambda s: s["reporte"].pop("resumen")),
        ("resumen sin por_moneda", lambda s: s["reporte"]["resumen"].pop("por_moneda")),
        ("movimientos negativos", lambda s: s["reporte"]["resumen"].__setitem__("movimientos", -1)),
        ("sin conciliados", lambda s: s["reporte"].pop("conciliados")),
        ("sin estados", lambda s: s["reporte"].pop("estados")),
        ("generado_en inválido", lambda s: s.__setitem__("generado_en", "ayer")),
        ("sin empresa", lambda s: s.pop("empresa")),
        ("sin periodo", lambda s: s.pop("periodo")),
    ):
        malo = sobre_valido()
        mutar(malo)
        try:
            banco_puente.validar_respuesta_remota(malo, 2026, 11, RFC)
            revisar(False, f"respuesta inválida ({nombre}) debe rechazarse")
        except banco_puente.ErrorBancoContabilidad as error:
            motivo = str(error)
            revisar(bool(motivo.strip())
                    and (nombre != "sin empresa" or "inválida" in motivo.lower()),
                    f"respuesta inválida ({nombre}) se rechaza con motivo")

    for nombre, respuesta in (("None", None), ("lista", []), ("texto", "no json")):
        try:
            banco_puente.validar_respuesta_remota(respuesta, 2026, 11, RFC)
            revisar(False, f"respuesta {nombre} debe rechazarse")
        except banco_puente.ErrorBancoContabilidad as error:
            revisar("inválida" in str(error).lower() or "objeto" in str(error).lower(),
                    f"respuesta {nombre} se rechaza como inválida")


def prueba_estado_en_contabilidad() -> None:
    print("Estado «En Contabilidad» por factura enlazada")
    reporte = reporte_base()

    def enlace_factura(identificador: str, uuid: str, importe: str, moneda: str = "MXN") -> dict:
        return {
            "id": identificador, "tipo_objetivo": "factura", "origen": "manual",
            "importe_objetivo": importe, "diferencia": "0.00",
            "objetivo": {
                "tipo": "factura", "uuid": uuid, "importe": importe, "moneda": moneda,
                "fecha": "2026-11-20", "contraparte_rfc": "P1", "contraparte_nombre": "Proveedor",
            },
        }

    def conciliado(mov_id: str, enlaces: list[dict], *, reparto: bool = False) -> dict:
        return {
            "movimiento": {
                "id": mov_id, "cuenta_id": "c1", "banco": "Banco Uno",
                "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
                "fecha": "2026-11-20", "tipo": "cargo", "importe": "336.00",
                "moneda": "MXN", "descripcion": "PAGO", "referencia": "REF",
            },
            "conciliacion": enlaces[0] if len(enlaces) == 1 else None,
            "conciliaciones": enlaces,
            "reparto": reparto,
        }

    reparto = conciliado("m1", [
        enlace_factura("e1", UUID_A, "116.00"),
        enlace_factura("e2", UUID_B, "100.00"),
        enlace_factura("e3", UUID_C, "120.00"),
    ], reparto=True)
    distinto = conciliado("m2", [enlace_factura("e4", UUID_D, "50.00")])
    moneda = conciliado("m3", [enlace_factura("e5", UUID_E, "50.00", "MXN")])
    rep = conciliado("m4", [{
        "id": "e6", "tipo_objetivo": "rep", "origen": "manual",
        "importe_objetivo": "80.00", "diferencia": "0.00",
        "objetivo": {
            "tipo": "rep", "uuid": UUID_REP, "importe": "80.00", "moneda": "MXN",
            "facturas": [{"factura_uuid": UUID_A, "num_parcialidad": 1, "imp_pagado": "80.00"}],
        },
    }])
    reporte["conciliados"] = [reparto, distinto, moneda, rep]
    reporte["sin_conciliar"] = [{
        "movimiento": {
            "id": "m5", "cuenta_id": "c1", "banco": "Banco Uno",
            "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
            "fecha": "2026-11-21", "tipo": "abono", "importe": "1000.00",
            "moneda": "USD", "descripcion": "ABONO USD", "referencia": "USD-1",
        },
        "sugerencias": [], "repartos_sugeridos": [],
    }]
    filas = [
        {"uuid_cfdi": UUID_A, "estatus_sat": "vigente", "total": "116.00", "moneda": "MXN"},
        {"uuid_cfdi": UUID_C.lower(), "estatus_sat": "vigente", "total": "120.00", "moneda": "MXN"},
        {"uuid_cfdi": UUID_D, "estatus_sat": "vigente", "total": "50.01", "moneda": "MXN"},
        {"uuid_cfdi": UUID_E, "estatus_sat": "vigente", "total": "50.00", "moneda": "USD"},
    ]
    original = copy.deepcopy(reporte)
    enriquecido = banco_puente.aplicar_estado_contable(reporte, filas)
    revisar(reporte == original, "aplicar estado contable no muta el reporte original")
    enlaces = {e["id"]: e for item in enriquecido["conciliados"] for e in item["conciliaciones"]}
    revisar(enlaces["e1"]["en_contabilidad"]["estado"] == "coincide"
            and enlaces["e1"]["en_contabilidad"]["etiqueta"] == "Está",
            "factura enlazada presente con mismo total y moneda: Está")
    revisar(enlaces["e2"]["en_contabilidad"]["estado"] == "no_existe"
            and enlaces["e2"]["en_contabilidad"]["etiqueta"] == "No está",
            "factura enlazada ausente en Contabilidad: No está")
    revisar(enlaces["e3"]["en_contabilidad"]["estado"] == "coincide",
            "la búsqueda de UUID en Contabilidad ignora mayúsculas/minúsculas")
    revisar(enlaces["e4"]["en_contabilidad"]["estado"] == "importe_distinto"
            and enlaces["e4"]["en_contabilidad"]["etiqueta"] == "Importe distinto"
            and "50.01" in enlaces["e4"]["en_contabilidad"]["detalle"]
            and "50.00" in enlaces["e4"]["en_contabilidad"]["detalle"],
            "diferencia de 0.01 en el total: Importe distinto con ambos importes")
    revisar(enlaces["e5"]["en_contabilidad"]["estado"] == "importe_distinto"
            and "USD" in enlaces["e5"]["en_contabilidad"]["detalle"],
            "moneda distinta en Contabilidad: Importe distinto")
    revisar(enlaces["e6"]["en_contabilidad"] is None,
            "un enlace a REP no se marca como factura enlazada")
    revisar(enriquecido["sin_conciliar"][0]["movimiento"]["moneda"] == "USD"
            and len(enriquecido["conciliados"]) == 4,
            "los movimientos sin conciliar y repartos se conservan")
    revisar(enriquecido["conciliados"][0]["conciliacion"] is None
            and enriquecido["conciliados"][0]["reparto"] is True,
            "un reparto de tres facturas conserva sus tres enlaces y su marca de reparto")

    # Cancelada y vigente con mismo importe: cancelada manda.
    cancelada = copy.deepcopy(reporte)
    cancelada["conciliados"] = [conciliado("m6", [enlace_factura("e7", UUID_C, "120.00")])]
    res_cancelada = banco_puente.aplicar_estado_contable(cancelada, [
        {"uuid_cfdi": UUID_C, "estatus_sat": "Cancelado", "total": "120.00", "moneda": "MXN"},
    ])
    revisar(res_cancelada["conciliados"][0]["conciliaciones"][0]["en_contabilidad"]["estado"] == "cancelada"
            and res_cancelada["conciliados"][0]["conciliaciones"][0]["en_contabilidad"]["etiqueta"] == "Cancelada",
            "factura cancelada en Contabilidad (aunque el estatus venga capitalizado): Cancelada")


def prueba_orquestacion() -> None:
    print("Orquestación de Contabilidad: sin transacción abierta mientras espera")

    class CursorFalso:
        def __init__(self, fila=None, filas=None):
            self._fila = fila
            self._filas = filas or []

        def fetchone(self):
            return self._fila

        def fetchall(self):
            return list(self._filas)

    class Estado:
        def __init__(self, *, config, filas, cierre):
            self.config = config
            self.filas = filas
            self.cierre = cierre
            self.abiertas = 0
            self.consultas: list[str] = []
            self.conexiones = 0

        @contextlib.contextmanager
        def conexion(self, _tenant_id):
            self.abiertas += 1
            self.conexiones += 1
            try:
                yield ConexionFalsa(self)
            finally:
                self.abiertas -= 1

    class ConexionFalsa:
        def __init__(self, estado: Estado):
            self.estado = estado

        def execute(self, sql, params=None):
            self.estado.consultas.append(sql)
            compacto = " ".join(sql.upper().split())
            if "FROM TENANTS" in compacto:
                return CursorFalso(fila={"rfc": RFC, "nombre": EMPRESA})
            if "FROM PUENTE_CONEXIONES" in compacto:
                return CursorFalso(fila=self.estado.config)
            if "FROM FACTURAS" in compacto:
                return CursorFalso(filas=self.estado.filas)
            if "FROM CIERRES_CONTABLES_ESTADO" in compacto:
                return CursorFalso(fila=self.estado.cierre)
            raise AssertionError(f"Consulta inesperada: {sql}")

    reporte = reporte_base()
    enlace = {
        "id": "e1", "tipo_objetivo": "factura", "origen": "manual",
        "importe_objetivo": "116.00", "diferencia": "0.00",
        "objetivo": {"tipo": "factura", "uuid": UUID_A, "importe": "116.00", "moneda": "MXN"},
    }
    reporte["conciliados"] = [{
        "movimiento": {
            "id": "m1", "cuenta_id": "c1", "banco": "Banco Uno",
            "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
            "fecha": "2026-11-20", "tipo": "cargo", "importe": "116.00",
            "moneda": "MXN", "descripcion": f"PAGO {CUENTA_COMPLETA}", "referencia": "REF",
        },
        "conciliacion": enlace, "conciliaciones": [enlace], "reparto": False,
    }]
    respuesta = sobre_valido(banco_puente.sanitizar_reporte(reporte, [CUENTA_COMPLETA, CLABE]))
    estado = Estado(
        config={"url": "https://auditoria.ejemplo.mx", "token_cifrado": "sobre", "activo": True},
        filas=[{"uuid_cfdi": UUID_A, "estatus_sat": "vigente", "total": "116.00", "moneda": "MXN"}],
        cierre={"version_actual": 2},
    )
    llamadas = {}

    def traer(url, token, anio, mes, timeout=30.0):
        llamadas.update(url=url, token=token, anio=anio, mes=mes, timeout=timeout,
                        abiertas_durante=estado.abiertas)
        return copy.deepcopy(respuesta)

    resultado = banco_puente.obtener_conciliacion(
        estado.conexion, "tenant-1", 2026, 11,
        traer=traer, descifrar=lambda sobre: TOKEN,
        ahora=lambda: datetime(2026, 12, 23, 19, 0, tzinfo=timezone.utc),
    )
    revisar(llamadas == {
        "url": "https://auditoria.ejemplo.mx", "token": TOKEN, "anio": 2026, "mes": 11,
        "timeout": banco_puente.TIMEOUT_SEGUNDOS, "abiertas_durante": 0,
    }, "espera a Auditoría con tiempo límite corto y sin conexión abierta")
    revisar(banco_puente.TIMEOUT_SEGUNDOS <= 10.0, "el tiempo límite es corto (<= 10 s)")
    revisar(estado.conexiones == 2 and estado.abiertas == 0,
            "abre una lectura antes de esperar y otra después, ambas cerradas")
    revisar(all(" ".join(sql.upper().split()).startswith("SELECT") for sql in estado.consultas),
            "Contabilidad solo ejecuta SELECT: no escribe en ninguna tabla")
    revisar(resultado["disponible"] is True and resultado["servicio"] == "contabilidad"
            and resultado["se_concilia_en"] == "Auditoría"
            and resultado["texto_fijo"] == "Se concilia en Auditoría",
            "la respuesta disponible identifica el servicio y el texto fijo de Auditoría")
    revisar(resultado["mes_cerrado"] is True and "no forma parte de la foto" in resultado["aviso_cierre"]
            and resultado["generado_en"] == "2026-12-23T18:00:00+00:00"
            and resultado["consultado_en"] == "2026-12-23T19:00:00+00:00",
            "el mes cerrado se avisa y conserva la hora de generación de Auditoría")
    revisar(resultado["reporte"]["conciliados"][0]["conciliaciones"][0]["en_contabilidad"]["estado"] == "coincide"
            and resultado["reporte"]["conciliados"][0]["conciliaciones"][0]["en_contabilidad"]["etiqueta"] == "Está",
            "la respuesta enriquece cada factura enlazada con su estado en Contabilidad")
    texto = json.dumps(resultado, ensure_ascii=False)
    revisar(CUENTA_COMPLETA not in texto and CLABE not in texto and TOKEN not in texto,
            "la respuesta final no contiene cuenta completa, CLABE ni token")

    # Mes abierto: sin aviso de cierre.
    estado_abierto = Estado(config=estado.config, filas=estado.filas, cierre=None)
    abierto = banco_puente.obtener_conciliacion(
        estado_abierto.conexion, "tenant-1", 2026, 11,
        traer=lambda *a, **k: copy.deepcopy(respuesta), descifrar=lambda sobre: TOKEN,
        ahora=lambda: datetime(2026, 12, 23, 19, 0, tzinfo=timezone.utc),
    )
    revisar(abierto["mes_cerrado"] is False and abierto["aviso_cierre"] is None,
            "un mes abierto no muestra aviso de cierre")

    # Ruta real por defecto: no se inyecta descifrar; se usa boveda.descifrar_secreto.
    # Se simula la fachada de bóveda para no depender de cryptography en esta prueba local.
    import types

    vistos: dict = {}
    falso_boveda = types.ModuleType("boveda")
    falso_boveda.descifrar_secreto = lambda sobre: (vistos.__setitem__("sobre", sobre), TOKEN)[1]
    boveda_anterior = sys.modules.get("boveda")
    sys.modules["boveda"] = falso_boveda
    try:
        est_defecto = Estado(config=estado.config, filas=[], cierre=None)
        por_defecto = banco_puente.obtener_conciliacion(
            est_defecto.conexion, "tenant-1", 2026, 11,
            traer=lambda *a, **k: copy.deepcopy(respuesta),
            ahora=lambda: datetime(2026, 12, 23, 19, 0, tzinfo=timezone.utc),
        )
        revisar(vistos.get("sobre") == "sobre" and por_defecto["disponible"] is True
                and TOKEN not in json.dumps(por_defecto, ensure_ascii=False),
                "la ruta por defecto descifra con boveda.descifrar_secreto sin inyectar descifrar")
    except Exception as error:  # noqa: BLE001 - el rojo debe verse como fallo de prueba
        revisar(False, f"la ruta por defecto usa boveda.descifrar_secreto (falló: {type(error).__name__})")
    finally:
        if boveda_anterior is None:
            sys.modules.pop("boveda", None)
        else:
            sys.modules["boveda"] = boveda_anterior

    def falla_sin_traer(*_a, **_k):
        raise AssertionError("no debe llamar a Auditoría si falta conexión")

    # 1) Sin conexión configurada / inactiva.
    for config in (None, {"url": "https://x", "token_cifrado": "s", "activo": False}):
        est = Estado(config=config, filas=[], cierre=None)
        try:
            banco_puente.obtener_conciliacion(
                est.conexion, "tenant-1", 2026, 11, traer=falla_sin_traer, descifrar=lambda s: TOKEN
            )
            revisar(False, "sin conexión activa debe ser no disponible")
        except banco_puente.ErrorBancoContabilidad as error:
            revisar("conexión activa" in str(error) and est.conexiones == 1 and est.abiertas == 0,
                    "sin conexión activa: no disponible con motivo y sin conectar a Auditoría")

    # 2) Token que no se puede descifrar.
    est = Estado(config={"url": "https://x", "token_cifrado": "roto", "activo": True}, filas=[], cierre=None)
    try:
        banco_puente.obtener_conciliacion(
            est.conexion, "tenant-1", 2026, 11,
            traer=falla_sin_traer, descifrar=lambda s: (_ for _ in ()).throw(ValueError("llave")),
        )
        revisar(False, "token ilegible debe ser no disponible")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("token" in str(error).lower() and "configurar" in str(error).lower(),
                "token ilegible: no disponible con motivo")

    # 3) Auditoría caída / error de red.
    est = Estado(config=estado.config, filas=[], cierre=None)
    try:
        banco_puente.obtener_conciliacion(
            est.conexion, "tenant-1", 2026, 11,
            traer=lambda *a, **k: (_ for _ in ()).throw(RuntimeError(f"sin respuesta (token {TOKEN})")),
            descifrar=lambda s: TOKEN,
        )
        revisar(False, "Auditoría caída debe ser no disponible")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("no se pudo consultar" in str(error).lower() and TOKEN not in str(error),
                "Auditoría caída: no disponible con motivo y sin filtrar el token")

    # 4) Token rechazado por Auditoría (401/403 empaquetado por ErrorPuente).
    est = Estado(config=estado.config, filas=[], cierre=None)
    try:
        banco_puente.obtener_conciliacion(
            est.conexion, "tenant-1", 2026, 11,
            traer=lambda *a, **k: (_ for _ in ()).throw(
                ValueError("Auditoría rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.")
            ),
            descifrar=lambda s: TOKEN,
        )
        revisar(False, "token rechazado debe ser no disponible")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("rechazó el token" in str(error) and TOKEN not in str(error),
                "token rechazado: no disponible con motivo sin incluir el token")

    # 5) Versión anterior sin la ruta (404) y respuesta inválida.
    est = Estado(config=estado.config, filas=[], cierre=None)
    try:
        banco_puente.obtener_conciliacion(
            est.conexion, "tenant-1", 2026, 11,
            traer=lambda *a, **k: (_ for _ in ()).throw(
                ValueError("La versión de Auditoría configurada no tiene la ruta de conciliación bancaria.")
            ),
            descifrar=lambda s: TOKEN,
        )
        revisar(False, "versión anterior sin ruta debe ser no disponible")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar("ruta" in str(error).lower() and "no tiene" in str(error).lower(),
                "versión anterior sin la ruta: no disponible con motivo")

    est = Estado(config=estado.config, filas=[], cierre=None)
    try:
        banco_puente.obtener_conciliacion(
            est.conexion, "tenant-1", 2026, 11,
            traer=lambda *a, **k: {"servicio": "auditoria", "reporte": {}},
            descifrar=lambda s: TOKEN,
        )
        revisar(False, "respuesta inválida debe ser no disponible")
    except banco_puente.ErrorBancoContabilidad as error:
        revisar(est.conexiones == 1 and est.abiertas == 0 and bool(str(error).strip()),
                "respuesta inválida: no disponible con motivo sin abrir la segunda conexión")

    # RFC o periodo distintos en la respuesta: se rechazan antes de tocar facturas.
    for nombre, cambio in (
        ("RFC", lambda s: s["empresa"].__setitem__("rfc", "OTR010101AB1")),
        ("periodo", lambda s: s["periodo"].__setitem__("mes", 12)),
    ):
        malo = sobre_valido(reporte)
        cambio(malo)
        est = Estado(config=estado.config, filas=estado.filas, cierre=None)
        try:
            banco_puente.obtener_conciliacion(
                est.conexion, "tenant-1", 2026, 11,
                traer=lambda *a, _malo=malo, **k: copy.deepcopy(_malo), descifrar=lambda s: TOKEN,
            )
            revisar(False, f"{nombre} distinto en la respuesta debe rechazarse")
        except banco_puente.ErrorBancoContabilidad as error:
            revisar(est.conexiones == 1 and est.abiertas == 0
                    and ("empresa" in str(error).lower() if nombre == "RFC" else "periodo" in str(error).lower()),
                    f"{nombre} distinto en la respuesta se rechaza sin abrir la segunda conexión")


def prueba_tiempo_agotado() -> None:
    print("Mensaje del puente cuando Auditoría tarda demasiado")
    import types

    if "puente" not in sys.modules:
        falso_boveda = types.ModuleType("boveda")
        falso_boveda.cifrar_secreto = lambda texto: texto
        falso_boveda.descifrar_secreto = lambda texto: texto
        boveda_anterior = sys.modules.get("boveda")
        sys.modules["boveda"] = falso_boveda
        try:
            import puente as _puente
        finally:
            if boveda_anterior is None:
                sys.modules.pop("boveda", None)
            else:
                sys.modules["boveda"] = boveda_anterior
    else:
        import puente as _puente
    import red_segura as _red

    original = _puente.red_segura.pedir_http_publica
    try:
        def lenta(*_a, **_k):
            try:
                raise TimeoutError("timed out")
            except TimeoutError as error:
                raise _red.ErrorRed("No se pudo conectar con el servidor remoto.") from error

        _puente.red_segura.pedir_http_publica = lenta
        try:
            _puente.traer_conciliacion_banco(
                "https://auditoria.ejemplo.mx", TOKEN, 2026, 11, timeout=6.0
            )
            revisar(False, "el tiempo agotado debe dar no disponible")
        except _puente.ErrorPuente as error:
            mensaje = str(error).lower()
            revisar("tardó demasiado" in mensaje and "no se pudo conectar" not in mensaje,
                    "tiempo agotado: el motivo dice que Auditoría tardó demasiado, no que no conectó")

        def caida(*_a, **_k):
            try:
                raise ConnectionRefusedError("refused")
            except ConnectionRefusedError as error:
                raise _red.ErrorRed("No se pudo conectar con el servidor remoto.") from error

        _puente.red_segura.pedir_http_publica = caida
        try:
            _puente.traer_conciliacion_banco(
                "https://auditoria.ejemplo.mx", TOKEN, 2026, 11, timeout=6.0
            )
            revisar(False, "una caída de conexión debe dar no disponible")
        except _puente.ErrorPuente as error:
            revisar("no se pudo conectar" in str(error).lower(),
                    "una caída sin tiempo agotado conserva el aviso de conexión")
    finally:
        _puente.red_segura.pedir_http_publica = original


def prueba_cinco_mil() -> None:
    print("Rendimiento de procesamiento con 5,000 movimientos")
    reporte = reporte_base()
    conciliados = []
    filas = []
    for i in range(5000):
        uuid = f"{i:08d}-1111-4111-8111-{i:012d}"
        importe = f"{100 + i}.00"
        conciliados.append({
            "movimiento": {
                "id": f"m{i}", "cuenta_id": "c1", "banco": "Banco Uno",
                "cuenta": CUENTA_COMPLETA, "cuenta_nombre": "Operativa",
                "fecha": "2026-11-20", "tipo": "cargo", "importe": importe,
                "moneda": "MXN", "descripcion": f"PAGO {i}", "referencia": f"REF-{i}",
            },
            "conciliacion": None,
            "conciliaciones": [{
                "id": f"e{i}", "tipo_objetivo": "factura", "origen": "manual",
                "importe_objetivo": importe, "diferencia": "0.00",
                "objetivo": {
                    "tipo": "factura", "uuid": uuid, "importe": importe, "moneda": "MXN",
                    "fecha": "2026-11-20",
                },
            }],
            "reparto": False,
        })
        filas.append({"uuid_cfdi": uuid, "estatus_sat": "vigente", "total": importe, "moneda": "MXN"})
    reporte["conciliados"] = conciliados
    reporte["resumen"]["movimientos"] = 5000
    reporte["resumen"]["conciliados"] = 5000
    reporte["resumen"]["por_moneda"]["MXN"]["cargos"] = {"count": 5000, "importe": "13497500.00"}
    reporte["resumen"]["por_moneda"]["MXN"]["conciliados"] = 5000
    reporte["resumen"]["por_moneda"]["MXN"]["conciliados_importe"] = "13497500.00"
    sobre = sobre_valido(reporte)
    inicio = time.perf_counter()
    validado = banco_puente.validar_respuesta_remota(sobre, 2026, 11, RFC)
    enriquecido = banco_puente.aplicar_estado_contable(validado["reporte"], filas)
    total = time.perf_counter() - inicio
    print(f"  medido  5,000 movimientos sintéticos: {total * 1000:.1f} ms solo procesamiento local (sin HTTP ni PostgreSQL)")
    revisar(len(enriquecido["conciliados"]) == 5000
            and enriquecido["conciliados"][4999]["conciliaciones"][0]["en_contabilidad"]["estado"] == "coincide",
            "se procesan los 5,000 movimientos y sus 5,000 facturas enlazadas")
    revisar(total < 5.0, "el procesamiento local de 5,000 movimientos es rápido (< 5 s)")


def main() -> int:
    prueba_sanitizacion()
    prueba_enmascarado_textos_libres()
    prueba_validacion()
    prueba_estado_en_contabilidad()
    prueba_orquestacion()
    prueba_tiempo_agotado()
    prueba_cinco_mil()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s):")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Conciliación bancaria en Contabilidad: sanitización, validación y comparación verificadas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
