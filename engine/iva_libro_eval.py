"""Evaluador de escenarios del Libro de IVA (borrador interno, sin tocar el cálculo).

Lee ``referencia/iva_libro_escenarios_v0.json``, carga cada escenario activo en
una base local de prueba dentro de una transacción que se revierte y llama a
``iva.libro_iva`` mes a mes. Compara al centavo el causado, acreditable, bases,
pendiente por acreditar y pendiente por causar esperados, y comprueba dos
invariantes por mes:

- los pendientes nunca son negativos;
- lo acreditado o causado acumulado más el pendiente del mes es igual al IVA
  neto de las facturas del escenario con fecha hasta el fin de ese mes (sin
  contar dos veces una nota de crédito).

Es un evaluador aparte del calificador por factura (``referencia_eval.py``):
no cambia el cálculo del libro ni el manifiesto por factura. Solo se evalúan
los escenarios con ``activo: true``; los pendientes del fiscalista o de un
cambio de cálculo se listan como no activados y no cuentan como acierto ni
como fallo.

Uso:
    python iva_libro_eval.py --escenarios referencia/iva_libro_escenarios_v0.json
    python iva_libro_eval.py --escenarios ... --json-salida reporte.json
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
ESCENARIOS = RAIZ / "referencia" / "iva_libro_escenarios_v0.json"
DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"

CAMPOS = {
    "causado_iva": lambda libro: libro["causado"]["total_iva"],
    "causado_base": lambda libro: libro["causado"]["total_base"],
    "acreditable_iva": lambda libro: libro["acreditable"]["total_iva"],
    "base_acreditable": lambda libro: libro["acreditable"]["total_base"],
    "pendiente_iva": lambda libro: libro["pendiente_ppd_iva"],
    "pendiente_causar_iva": lambda libro: libro["pendiente_causar_iva"],
}
MES_RE = re.compile(r"^(\d{4})-(\d{2})$")


def _leer_json(ruta: str | Path) -> dict:
    try:
        with open(ruta, encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except json.JSONDecodeError as error:
        raise ValueError(f"{ruta}: JSON mal formado ({error.msg}, línea {error.lineno}).") from None
    except OSError as error:
        raise ValueError(f"{ruta}: no se pudo leer ({error.strerror or error}).") from None
    if not isinstance(datos, dict):
        raise ValueError(f"{ruta}: el archivo debe contener un objeto JSON.")
    return datos


def _mes_valido(texto: str) -> tuple[int, int] | None:
    if not isinstance(texto, str):
        return None
    encontrado = MES_RE.match(texto)
    if not encontrado:
        return None
    anio, mes = int(encontrado.group(1)), int(encontrado.group(2))
    if not (2000 <= anio <= 2100 and 1 <= mes <= 12):
        return None
    return anio, mes


def _fin_mes(anio: int, mes: int) -> date:
    return date(anio, mes, calendar.monthrange(anio, mes)[1])


def _decimal(valor, etiqueta: str, errores: list[str]) -> Decimal | None:
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        errores.append(f"{etiqueta}: importe inválido {valor!r}")
        return None


def _validar_escenario(escenario: dict, errores: list[str]) -> None:
    eid = str(escenario.get("id") or "?")
    if not isinstance(escenario.get("activo"), bool):
        errores.append(f"{eid}: activo debe ser true o false")
    empresa = escenario.get("empresa")
    if not isinstance(empresa, dict) or not str(empresa.get("rfc") or "").strip():
        errores.append(f"{eid}: falta empresa.rfc")
    facturas = escenario.get("facturas")
    if not isinstance(facturas, list) or not facturas:
        errores.append(f"{eid}: debe tener al menos una factura")
        facturas = []
    uuids: set[str] = set()
    meses_eventos: list[tuple[int, int]] = []
    for indice, factura in enumerate(facturas):
        marca = f"{eid}.facturas[{indice}]"
        if not isinstance(factura, dict):
            errores.append(f"{marca}: debe ser un objeto")
            continue
        uuid_cfdi = str(factura.get("uuid_cfdi") or "").strip()
        if not uuid_cfdi:
            errores.append(f"{marca}: falta uuid_cfdi")
        elif uuid_cfdi in uuids:
            errores.append(f"{marca}: uuid_cfdi duplicado {uuid_cfdi}")
        uuids.add(uuid_cfdi)
        if factura.get("rol") not in ("recibida", "emitida"):
            errores.append(f"{marca}: rol debe ser recibida o emitida")
        if factura.get("tipo") not in ("I", "E"):
            errores.append(f"{marca}: tipo debe ser I o E")
        try:
            fecha = date.fromisoformat(str(factura.get("fecha") or ""))
        except ValueError:
            errores.append(f"{marca}: fecha inválida")
            fecha = None
        if fecha:
            meses_eventos.append((fecha.year, fecha.month))
        for campo in ("subtotal", "descuento", "iva_trasladado", "total"):
            if _decimal(factura.get(campo), f"{marca}.{campo}", errores) is None:
                pass
        conceptos = factura.get("conceptos")
        if not isinstance(conceptos, list):
            errores.append(f"{marca}: conceptos debe ser lista")
        else:
            for j, concepto in enumerate(conceptos):
                cm = f"{marca}.conceptos[{j}]"
                if not isinstance(concepto, dict):
                    errores.append(f"{cm}: debe ser un objeto")
                    continue
                for campo in ("cantidad", "valor_unitario", "descuento", "tasa_iva", "importe"):
                    _decimal(concepto.get(campo), f"{cm}.{campo}", errores)
                if not str(concepto.get("clave_prod_serv") or "").strip():
                    errores.append(f"{cm}: falta clave_prod_serv")
                if not str(concepto.get("descripcion") or "").strip():
                    errores.append(f"{cm}: falta descripcion")
                if not isinstance(concepto.get("iva_exento"), bool):
                    errores.append(f"{cm}: iva_exento debe ser booleano")
    pagos = escenario.get("pagos", [])
    if not isinstance(pagos, list):
        errores.append(f"{eid}: pagos debe ser lista")
        pagos = []
    reps: set[str] = set()
    for indice, pago in enumerate(pagos):
        marca = f"{eid}.pagos[{indice}]"
        if not isinstance(pago, dict):
            errores.append(f"{marca}: debe ser un objeto")
            continue
        uuid_rep = str(pago.get("uuid_rep") or "").strip()
        if not uuid_rep:
            errores.append(f"{marca}: falta uuid_rep")
        elif uuid_rep in reps:
            errores.append(f"{marca}: uuid_rep duplicado {uuid_rep}")
        reps.add(uuid_rep)
        if not str(pago.get("rfc_emisor") or "").strip() or not str(pago.get("rfc_receptor") or "").strip():
            errores.append(f"{marca}: faltan RFC de emisor o receptor")
        try:
            fecha_pago = date.fromisoformat(str(pago.get("fecha_pago") or ""))
        except ValueError:
            errores.append(f"{marca}: fecha_pago inválida")
            fecha_pago = None
        if fecha_pago:
            meses_eventos.append((fecha_pago.year, fecha_pago.month))
        _decimal(pago.get("monto_total"), f"{marca}.monto_total", errores)
        doctos = pago.get("doctos")
        if not isinstance(doctos, list) or not doctos:
            errores.append(f"{marca}: doctos debe ser una lista no vacía")
            continue
        for j, docto in enumerate(doctos):
            dm = f"{marca}.doctos[{j}]"
            if not isinstance(docto, dict):
                errores.append(f"{dm}: debe ser un objeto")
                continue
            if str(docto.get("uuid_factura") or "") not in uuids:
                errores.append(f"{dm}: uuid_factura {docto.get('uuid_factura')!r} no está en las facturas del escenario")
            for campo in ("equivalencia", "imp_pagado", "saldo_anterior", "saldo_insoluto"):
                _decimal(docto.get(campo), f"{dm}.{campo}", errores)
            if not isinstance(docto.get("num_parcialidad"), int) or docto.get("num_parcialidad") < 1:
                errores.append(f"{dm}: num_parcialidad debe ser entero positivo")
    esperado = escenario.get("esperado_por_mes")
    if not isinstance(esperado, dict) or not esperado:
        errores.append(f"{eid}: esperado_por_mes debe ser un objeto no vacío")
        esperado = {}
    meses_esperados = []
    for clave, valores in esperado.items():
        periodo = _mes_valido(clave)
        if not periodo:
            errores.append(f"{eid}: mes inválido en esperado_por_mes: {clave!r}")
            continue
        meses_esperados.append(periodo)
        if not isinstance(valores, dict):
            errores.append(f"{eid}.{clave}: el esperado del mes debe ser un objeto")
            continue
        faltan = sorted(set(CAMPOS) - set(valores))
        sobran = sorted(set(valores) - set(CAMPOS))
        if faltan:
            errores.append(f"{eid}.{clave}: faltan campos esperados: {', '.join(faltan)}")
        if sobran:
            errores.append(f"{eid}.{clave}: campos esperados desconocidos: {', '.join(sobran)}")
        for campo, valor in valores.items():
            if campo not in CAMPOS:
                continue
            _decimal(valor, f"{eid}.{clave}.{campo}", errores)
    if meses_esperados and meses_eventos:
        if min(meses_eventos) < min(meses_esperados):
            errores.append(f"{eid}: hay eventos antes del primer mes esperado")
        if max(meses_eventos) > max(meses_esperados):
            errores.append(f"{eid}: hay eventos después del último mes esperado")


def validar_documento(doc: dict) -> list[str]:
    errores: list[str] = []
    if not isinstance(doc, dict):
        return ["el documento de escenarios debe ser un objeto JSON"]
    escenarios = doc.get("escenarios")
    if not isinstance(escenarios, list) or not escenarios:
        return ["escenarios: se requiere una lista no vacía"]
    ids: set[str] = set()
    for indice, escenario in enumerate(escenarios):
        if not isinstance(escenario, dict):
            errores.append(f"escenarios[{indice}]: debe ser un objeto")
            continue
        eid = str(escenario.get("id") or "").strip()
        if not eid:
            errores.append(f"escenarios[{indice}]: falta id")
            continue
        if eid in ids:
            errores.append(f"id de escenario duplicado: {eid}")
        ids.add(eid)
        _validar_escenario(escenario, errores)
    return errores


def _iva_factura(factura: dict) -> Decimal:
    return Decimal(str(factura["iva_trasladado"])) * (-1 if factura["tipo"] == "E" else 1)


def _iva_neto_hasta(escenario: dict, lado: str, fin: date) -> Decimal:
    empresa_rfc = str(escenario["empresa"]["rfc"])
    total = Decimal("0")
    for factura in escenario["facturas"]:
        if str(factura.get("estatus_sat") or "vigente") == "cancelada":
            continue
        if str(factura.get("moneda") or "MXN") != "MXN":
            continue
        es_recibida = str(factura.get("rfc_receptor") or "") == empresa_rfc or factura.get("rol") == "recibida"
        if lado == "recibido" and not es_recibida:
            continue
        if lado == "emitido" and es_recibida:
            continue
        fecha = date.fromisoformat(str(factura["fecha"]))
        if fecha <= fin:
            total += _iva_factura(factura)
    return total


def evaluar_escenario(escenario: dict, lector) -> dict:
    """Evalúa un escenario con ``lector(anio, mes) -> libro`` (sin base real)."""
    eid = escenario["id"]
    meses = sorted(escenario["esperado_por_mes"])
    fallas: list[str] = []
    detalle_meses: dict[str, dict] = {}
    invariantes: list[str] = []
    acum_acreditable = Decimal("0")
    acum_causado = Decimal("0")
    for clave in meses:
        anio, mes = _mes_valido(clave) or (0, 0)
        try:
            libro = lector(anio, mes)
            actual = {campo: str(funcion(libro)) for campo, funcion in CAMPOS.items()}
        except Exception as error:  # el fallo del lector es falla del escenario, no traza
            fallas.append(f"{clave}: no se pudo leer el libro ({type(error).__name__}: {error})")
            continue
        esperado = escenario["esperado_por_mes"][clave]
        comparaciones: list[str] = []
        for campo in CAMPOS:
            if campo not in esperado:
                comparaciones.append(f"{clave}.{campo}: falta en el esperado del mes")
                continue
            valor_esperado = esperado[campo]
            try:
                observado = Decimal(actual[campo])
                esperado_dec = Decimal(str(valor_esperado))
            except (InvalidOperation, KeyError, ValueError):
                comparaciones.append(f"{clave}.{campo}: valor inválido (actual {actual.get(campo)!r}, esperado {valor_esperado!r})")
                continue
            if observado != esperado_dec:
                comparaciones.append(f"{clave}.{campo}: {actual[campo]}, se esperaba {valor_esperado}")
        fallas.extend(comparaciones)
        detalle_meses[clave] = {"actual": actual, "esperado": esperado, "fallas": comparaciones}

        try:
            pendiente = Decimal(actual["pendiente_iva"])
            pendiente_pue = Decimal(libro.get("pendiente_pue_iva", "0.00") or "0.00")
            pendiente_causar = Decimal(actual["pendiente_causar_iva"])
            acreditable = Decimal(actual["acreditable_iva"])
            causado = Decimal(actual["causado_iva"])
        except (InvalidOperation, KeyError, ValueError) as error:
            invariantes.append(f"{clave}: no se pudieron leer importes para invariantes ({error})")
            continue
        if pendiente < 0:
            invariantes.append(f"{clave}: pendiente_iva negativo ({actual['pendiente_iva']})")
        if pendiente_pue < 0:
            invariantes.append(f"{clave}: pendiente_pue_iva negativo ({libro.get('pendiente_pue_iva')})")
        if pendiente_causar < 0:
            invariantes.append(f"{clave}: pendiente_causar_iva negativo ({actual['pendiente_causar_iva']})")
        acum_acreditable += acreditable
        acum_causado += causado
        fin = _fin_mes(anio, mes)
        neto_recibido = _iva_neto_hasta(escenario, "recibido", fin)
        neto_emitido = _iva_neto_hasta(escenario, "emitido", fin)
        if acum_acreditable + pendiente + pendiente_pue != neto_recibido:
            invariantes.append(
                f"{clave}: acreditable acumulado {acum_acreditable} + pendiente {pendiente} "
                f"+ pendiente PUE {pendiente_pue} != IVA neto recibido {neto_recibido}"
            )
        if acum_causado + pendiente_causar != neto_emitido:
            invariantes.append(
                f"{clave}: causado acumulado {acum_causado} + pendiente de causar {pendiente_causar} != IVA neto emitido {neto_emitido}"
            )
    return {
        "id": eid,
        "caso_plan": escenario.get("caso_plan"),
        "descripcion": escenario.get("descripcion"),
        "nota_criterio": escenario.get("nota_criterio"),
        "ok": not fallas and not invariantes,
        "fallas": fallas,
        "invariantes_fallidas": invariantes,
        "meses": detalle_meses,
    }


def _construir_reporte(doc: dict, resultados: list[dict], errores: list[str]) -> dict:
    escenarios = doc.get("escenarios") if isinstance(doc, dict) and isinstance(doc.get("escenarios"), list) else []
    no_activados = [
        {
            "id": e.get("id"),
            "caso_plan": e.get("caso_plan"),
            "estado_criterio": e.get("estado_criterio"),
            "nota_criterio": e.get("nota_criterio"),
        }
        for e in escenarios
        if isinstance(e, dict) and e.get("activo") is False
    ]
    activos = sum(1 for e in escenarios if isinstance(e, dict) and e.get("activo") is True)
    ok_count = sum(1 for r in resultados if r["ok"])
    ok_global = bool(not errores and activos > 0 and len(resultados) == activos and ok_count == activos)
    return {
        "version": doc.get("version") if isinstance(doc, dict) else None,
        "advertencia": doc.get("advertencia") if isinstance(doc, dict) else None,
        "resumen": {
            "escenarios_activos": activos,
            "evaluados": len(resultados),
            "ok": ok_count,
            "invariantes_fallidas": sum(len(r["invariantes_fallidas"]) for r in resultados),
            "no_activados": len(no_activados),
            "errores": len(errores),
            "cumple": ok_global,
        },
        "errores": errores,
        "activos": resultados,
        "no_activados": no_activados,
    }


def evaluar_escenarios(doc: dict, lector_por_escenario) -> dict:
    """Evalúa el documento con un lector por escenario: ``f(escenario, anio, mes)``."""
    errores = validar_documento(doc)
    resultados: list[dict] = []
    if not errores:
        for escenario in doc["escenarios"]:
            if not escenario.get("activo"):
                continue
            resultados.append(
                evaluar_escenario(escenario, lambda anio, mes, e=escenario: lector_por_escenario(e, anio, mes))
            )
    return _construir_reporte(doc if isinstance(doc, dict) else {}, resultados, errores)


def formatear_reporte(reporte: dict) -> str:
    r = reporte["resumen"]
    lineas = [
        "EVALUADOR DE ESCENARIOS DEL LIBRO DE IVA (borrador interno, sin tocar el cálculo)",
        "AVISO: los escenarios son sintéticos y no miden exactitud fiscal; comparan el libro actual al centavo.",
        f"Versión de escenarios: {reporte.get('version')}",
        f"Escenarios activos: {r['escenarios_activos']} · evaluados: {r['evaluados']} · OK: {r['ok']}",
        f"Invariantes fallidas: {r['invariantes_fallidas']} · no activados (pendientes): {r['no_activados']}",
        f"Errores de entrada: {r['errores']}",
        f"¿Cumple?: {'SÍ' if r['cumple'] else 'NO'}",
    ]
    if reporte.get("errores"):
        lineas.append("")
        lineas.append("Errores:")
        for error in reporte["errores"]:
            lineas.append(f"  - {error}")
    if reporte.get("activos"):
        lineas.append("")
        lineas.append("Escenarios activos:")
        for esc in reporte["activos"]:
            lineas.append(f"  {esc['id']:<20} {'OK' if esc['ok'] else 'FALLA'} · {esc.get('caso_plan') or ''}")
            for falla in esc["fallas"]:
                lineas.append(f"      falla: {falla}")
            for falla in esc["invariantes_fallidas"]:
                lineas.append(f"      invariante: {falla}")
    if reporte.get("no_activados"):
        lineas.append("")
        lineas.append("No activados (pendientes del fiscalista o de cambio de cálculo):")
        for item in reporte["no_activados"]:
            lineas.append(f"  {item['id']:<20} {item.get('estado_criterio') or ''} · {item.get('caso_plan') or ''}")
    return "\n".join(lineas)


def _insertar_escenario(con, escenario: dict) -> str:
    tenant_id = str(uuid.uuid4())
    empresa = escenario["empresa"]
    contraparte = escenario.get("contraparte") or {}
    rfc_empresa = str(empresa["rfc"])
    nombre_empresa = str(empresa.get("nombre") or "Empresa sintetica")
    rfc_contraparte = str(contraparte.get("rfc") or "PRO260101AA1")
    nombre_contraparte = str(contraparte.get("nombre") or "Contraparte sintetica")
    con.execute("SET ROLE rol_app")
    con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
    con.execute(
        "INSERT INTO tenants (id, nombre, rfc) VALUES (%s, %s, %s)",
        (tenant_id, nombre_empresa, rfc_empresa),
    )
    ids_factura: dict[str, str] = {}
    for factura in escenario["facturas"]:
        factura_id = str(uuid.uuid4())
        ids_factura[str(factura["uuid_cfdi"])] = factura_id
        emitida = factura.get("rol") == "emitida"
        rfc_emisor = rfc_empresa if emitida else rfc_contraparte
        nombre_emisor = nombre_empresa if emitida else nombre_contraparte
        rfc_receptor = rfc_contraparte if emitida else rfc_empresa
        nombre_receptor = nombre_contraparte if emitida else nombre_empresa
        con.execute(
            """
            INSERT INTO facturas (
                id, tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor,
                rfc_receptor, nombre_receptor, fecha, moneda, tipo_cambio,
                metodo_pago, forma_pago, subtotal, descuento, total,
                iva_trasladado, iva_retenido, isr_retenido, ieps,
                estatus_sat, uuid_relacionado
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s
            )
            """,
            (
                factura_id, tenant_id, str(factura["uuid_cfdi"]), factura["tipo"],
                rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
                str(factura["fecha"]), factura.get("moneda") or "MXN", str(factura.get("tipo_cambio") or "1"),
                factura["metodo_pago"], factura["forma_pago"], str(factura["subtotal"]),
                str(factura.get("descuento") or "0.00"), str(factura["total"]),
                str(factura["iva_trasladado"]), str(factura.get("iva_retenido") or "0.00"),
                str(factura.get("isr_retenido") or "0.00"), str(factura.get("ieps") or "0.00"),
                factura.get("estatus_sat") or "vigente", factura.get("uuid_relacionado"),
            ),
        )
        for concepto in factura["conceptos"]:
            con.execute(
                """
                INSERT INTO conceptos (
                    tenant_id, factura_id, clave_prod_serv, clave_unidad, objeto_imp,
                    descripcion, cantidad, valor_unitario, descuento, tasa_iva,
                    iva_exento, tasa_ieps, importe
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id, factura_id, concepto["clave_prod_serv"],
                    concepto.get("clave_unidad") or "E48",
                    str(concepto.get("objeto_imp") or "02").strip()[:2],
                    concepto["descripcion"],
                    str(concepto["cantidad"]), str(concepto["valor_unitario"]),
                    str(concepto.get("descuento") or "0.00"), str(concepto["tasa_iva"]),
                    bool(concepto["iva_exento"]), str(concepto.get("tasa_ieps") or "0.00"),
                    str(concepto["importe"]),
                ),
            )
    for pago in escenario.get("pagos", []):
        complemento_id = str(uuid.uuid4())
        con.execute(
            """
            INSERT INTO complementos_pago (
                id, tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago,
                forma_pago, moneda, tipo_cambio, monto_total
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                complemento_id, tenant_id, str(pago["uuid_rep"]), pago["rfc_emisor"],
                pago["rfc_receptor"], str(pago["fecha_pago"]), pago.get("forma_pago") or "03",
                pago.get("moneda") or "MXN", str(pago.get("tipo_cambio") or "1"), str(pago["monto_total"]),
            ),
        )
        for docto in pago["doctos"]:
            con.execute(
                """
                INSERT INTO doctos_pago (
                    tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia,
                    num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id, complemento_id, str(docto["uuid_factura"]),
                    docto.get("moneda_dr") or "MXN", str(docto.get("equivalencia") or "1"),
                    int(docto["num_parcialidad"]), str(docto["imp_pagado"]),
                    str(docto["saldo_anterior"]), str(docto["saldo_insoluto"]),
                ),
            )
    return tenant_id


def evaluar_con_base(doc: dict, dsn: str) -> dict:
    errores = validar_documento(doc)
    if errores:
        return _construir_reporte(doc if isinstance(doc, dict) else {}, [], errores)
    import psycopg
    from psycopg.rows import dict_row

    import iva

    resultados: list[dict] = []
    for escenario in doc["escenarios"]:
        if not escenario.get("activo"):
            continue
        conexion = psycopg.connect(dsn, row_factory=dict_row)
        try:
            tenant_id = _insertar_escenario(conexion, escenario)
            resultado = evaluar_escenario(
                escenario,
                lambda anio, mes: iva.libro_iva(conexion, tenant_id, anio, mes),
            )
        finally:
            conexion.rollback()
            conexion.close()
        resultados.append(resultado)
    return _construir_reporte(doc, resultados, [])


def _dsn() -> str:
    return os.environ.get("DATABASE_URL") or DSN_POR_OMISION


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(description="Evaluador de escenarios del Libro de IVA (borrador interno)")
    parser.add_argument("--escenarios", default=str(ESCENARIOS), help="Ruta del JSON de escenarios")
    parser.add_argument("--json-salida", help="Opcional: escribe el reporte completo en este JSON")
    args = parser.parse_args(argv)
    try:
        doc = _leer_json(args.escenarios)
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    try:
        reporte = evaluar_con_base(doc, _dsn())
        texto = formatear_reporte(reporte)
    except ModuleNotFoundError as error:
        print(f"ERROR: falta dependencia para evaluar escenarios: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"ERROR: no se pudo evaluar contra la base local: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(texto)
    if args.json_salida:
        try:
            Path(args.json_salida).write_text(
                json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as error:
            print(f"ERROR: no se pudo escribir {args.json_salida}: {error}", file=sys.stderr)
            return 1
        print(f"\nReporte escrito en {args.json_salida}")
    return 0 if reporte["resumen"]["cumple"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
