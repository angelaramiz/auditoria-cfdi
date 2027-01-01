"""Cálculo contable puro de M8: clasificación, estado de resultados y exportación.

Este módulo no toca PostgreSQL ni FastAPI: recibe filas ya cargadas y devuelve
estructuras listas para la API. La persistencia y la cola de dudas viven en
``contabilidad.py``; las alertas fiscales en ``alertas.py``.

Reglas de cálculo (aritmética exacta en centavos):

- **Qué entra al mes**: facturas emitidas y recibidas de tipo I o E, vigentes
  (no canceladas), con fecha de emisión dentro del mes, en moneda MXN. Las de
  otra moneda no se convierten: se listan en ``excluidas`` con su motivo.
- **Base contable**: el ``importe`` de cada concepto (sin IVA). Las notas de
  crédito (tipo E) restan (signo -1) en la cuenta donde caiga su concepto. Si
  una factura no trae conceptos, se usa su base declarada (subtotal menos
  descuento) como un renglón de cabecera; si la suma de conceptos no coincide
  con la cabecera, la diferencia entra como renglón de ajuste. Así la suma de
  renglones siempre cuadra contra la cabecera de las facturas.
- **Clasificación**: cada renglón (concepto, cabecera o ajuste) busca reglas
  activas de la empresa para su ámbito (``emitida`` para ingresos,
  ``recibida`` para costos y gastos) cuya cuenta siga activa. Gana la regla de
  mayor ``prioridad``. Si empatan reglas de cuentas distintas, el renglón queda
  pendiente con sus opciones: nunca se adivina. Una respuesta manual del
  fiscalista sobre ese renglón tiene prioridad sobre cualquier regla.
- **Estado de resultados**: ingresos, costos y gastos agrupados por cuenta,
  con detalle hasta factura, concepto, regla o respuesta manual. Lo que sigue
  pendiente se muestra aparte (``pendientes``) y no se reparte a ciegas.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta
from decimal import Decimal

from dinero import q
from tabular import normalizar

CENTAVO = Decimal("0.01")

COLUMNAS_POLIZAS = [
    "cuenta_codigo", "cuenta_nombre", "tipo_cuenta", "fecha", "tipo_cfdi", "ambito",
    "factura_uuid", "contraparte_rfc", "contraparte_nombre", "item_clave",
    "clave_prod_serv", "descripcion", "debe", "haber", "origen_clasificacion",
    "regla", "justificacion", "registrado_por", "registrado_en",
]
COLUMNAS_BALANZA = [
    "cuenta_codigo", "cuenta_nombre", "tipo_cuenta", "debe", "haber",
    "saldo_deudor", "saldo_acreedor",
]


# ---------------------------------------------------------------------------
# Ayudas de importes, periodos y normalización
# ---------------------------------------------------------------------------

def a_centavos(valor) -> int:
    """Convierte un importe a centavos enteros con redondeo half-up."""
    return int((q(Decimal(str(valor))) * 100).to_integral_value())


def fmt_centavos(centavos: int) -> str:
    return format((Decimal(int(centavos)) / Decimal(100)).quantize(CENTAVO), "f")


def intervalo_mes(anio: int, mes: int) -> tuple[date, date]:
    if not (2000 <= anio <= 2100) or not (1 <= mes <= 12):
        raise ValueError("El periodo debe ser un año entre 2000 y 2100 y un mes entre 1 y 12.")
    inicio = date(anio, mes, 1)
    siguiente = date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1)
    return inicio, siguiente - timedelta(days=1)


def normalizar_patron(patron: object) -> str:
    """Normaliza un patrón de regla igual que los textos que va a comparar."""
    return normalizar(str(patron or ""))


def clave_pregunta(item: dict) -> str:
    return f"clasificacion:{item['factura_uuid']}:{item['item_clave']}"


# ---------------------------------------------------------------------------
# Renglones del periodo a partir de facturas y conceptos
# ---------------------------------------------------------------------------

def construir_items(
    rfc_empresa: str,
    facturas: list[dict],
    conceptos_por_factura: dict,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Arma los renglones contables del periodo, las excluidas y la base declarada.

    Devuelve ``(items, excluidas, facturas_meta)``. Cada factura recibida
    (``rfc_receptor`` = empresa) o emitida (``rfc_emisor`` = empresa) en MXN
    aporta sus conceptos como renglones; las notas de crédito (tipo E) llevan
    signo -1. Las facturas en otra moneda se excluyen con motivo.
    """
    items: list[dict] = []
    excluidas: list[dict] = []
    facturas_meta: list[dict] = []

    for factura in facturas:
        moneda = (factura.get("moneda") or "MXN").strip()
        if moneda != "MXN":
            excluidas.append({
                "factura_uuid": factura["uuid_cfdi"],
                "fecha": factura["fecha"].isoformat(),
                "tipo": factura["tipo"],
                "moneda": moneda,
                "motivo": f"moneda extranjera ({moneda}); el estado solo procesa MXN",
            })
            continue

        ambito = "emitida" if factura["rfc_emisor"] == rfc_empresa else "recibida"
        signo = 1 if factura["tipo"] == "I" else -1
        if ambito == "recibida":
            rfc_contraparte = factura["rfc_emisor"]
            nombre_contraparte = factura.get("nombre_emisor") or ""
        else:
            rfc_contraparte = factura["rfc_receptor"]
            nombre_contraparte = ""

        base_declarada = a_centavos(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))
        conceptos = conceptos_por_factura.get(factura["id"], [])

        base_comun = {
            "factura_id": str(factura["id"]),
            "factura_uuid": factura["uuid_cfdi"],
            "tipo_cfdi": factura["tipo"],
            "fecha": factura["fecha"].isoformat(),
            "ambito": ambito,
            "rfc_contraparte": rfc_contraparte,
            "nombre_contraparte": nombre_contraparte,
            "signo": signo,
        }

        if not conceptos:
            items.append({
                **base_comun,
                "concepto_id": None,
                "item_clave": "cabecera",
                "origen_item": "cabecera",
                "clave_prod_serv": None,
                "descripcion": "Cabecera sin conceptos",
                "importe_centavos": signo * base_declarada,
            })
        else:
            suma_conceptos = 0
            for concepto in conceptos:
                base_c = a_centavos(concepto["importe"])
                suma_conceptos += base_c
                items.append({
                    **base_comun,
                    "concepto_id": int(concepto["id"]),
                    "item_clave": str(int(concepto["id"])),
                    "origen_item": "concepto",
                    "clave_prod_serv": concepto.get("clave_prod_serv") or "",
                    "descripcion": concepto.get("descripcion") or "",
                    "importe_centavos": signo * base_c,
                })
            diferencia = base_declarada - suma_conceptos
            if diferencia != 0:
                items.append({
                    **base_comun,
                    "concepto_id": None,
                    "item_clave": "ajuste",
                    "origen_item": "ajuste",
                    "clave_prod_serv": None,
                    "descripcion": "Ajuste entre conceptos y cabecera",
                    "importe_centavos": signo * diferencia,
                })

        facturas_meta.append({
            "factura_uuid": factura["uuid_cfdi"],
            "ambito": ambito,
            "tipo_cfdi": factura["tipo"],
            "base_declarada_centavos": signo * base_declarada,
        })

    return items, excluidas, facturas_meta


# ---------------------------------------------------------------------------
# Reglas y clasificación
# ---------------------------------------------------------------------------

def coincide(regla: dict, item: dict) -> bool:
    """¿La regla aplica al renglón? Compara en el ámbito del renglón."""
    if regla.get("ambito") != item.get("ambito"):
        return False
    patron = regla.get("patron_normalizado")
    if not patron:
        return False
    tipo = regla.get("tipo")
    if tipo == "clave_prod_serv":
        return normalizar(item.get("clave_prod_serv") or "") == patron
    if tipo == "descripcion":
        return patron in normalizar(item.get("descripcion") or "")
    if tipo == "rfc_contraparte":
        return normalizar(item.get("rfc_contraparte") or "") == patron
    return False


def _regla_publica(regla: dict) -> dict:
    return {
        "id": str(regla["id"]),
        "tipo": regla["tipo"],
        "patron": regla["patron"],
        "prioridad": int(regla["prioridad"]),
    }


def clasificar_item(item: dict, reglas: list[dict], cuentas_por_id: dict, override: dict | None = None) -> dict:
    """Clasifica un renglón: manual, por regla, o pendiente con su motivo."""
    if override is not None:
        cuenta = cuentas_por_id.get(str(override["cuenta_id"]))
        if cuenta is not None:
            quien = (
                override.get("registrado_por_nombre")
                or override.get("registrado_por_email")
                or override.get("registrado_por")
            )
            cuando = override.get("registrado_en") or override.get("actualizado_en") or override.get("creado_en")
            if hasattr(cuando, "isoformat"):
                cuando = cuando.isoformat()
            return {
                "estado": "clasificado",
                "origen": "manual",
                "cuenta": cuenta,
                "regla": None,
                "justificacion": (override.get("justificacion") or "").strip(),
                "pregunta_id": str(override["pregunta_id"]) if override.get("pregunta_id") else None,
                "registrado_por": str(quien) if quien else None,
                "registrado_por_id": (
                    str(override.get("registrado_por")) if override.get("registrado_por") else None
                ),
                "registrado_en": str(cuando) if cuando else None,
            }

    coinciden: list[dict] = []
    for regla in reglas:
        if not regla.get("activa", True):
            continue
        cuenta = cuentas_por_id.get(str(regla["cuenta_id"]))
        if cuenta is None or not cuenta.get("activa", True):
            continue
        if coincide(regla, item):
            coinciden.append(regla)

    if not coinciden:
        return {"estado": "pendiente", "motivo": "sin_regla", "opciones": []}

    prioridad_max = max(int(regla["prioridad"]) for regla in coinciden)
    mejores = [regla for regla in coinciden if int(regla["prioridad"]) == prioridad_max]
    cuentas_top = {str(regla["cuenta_id"]): cuentas_por_id[str(regla["cuenta_id"])] for regla in mejores}

    if len(cuentas_top) == 1:
        cuenta = next(iter(cuentas_top.values()))
        representante = sorted(mejores, key=lambda regla: str(regla["id"]))[0]
        return {
            "estado": "clasificado",
            "origen": "regla",
            "cuenta": cuenta,
            "regla": _regla_publica(representante),
            "justificacion": None,
            "pregunta_id": None,
        }

    opciones = []
    for cuenta_id, cuenta in sorted(cuentas_top.items(), key=lambda par: par[1]["codigo"]):
        reglas_cuenta = sorted(
            (_regla_publica(regla) for regla in mejores if str(regla["cuenta_id"]) == cuenta_id),
            key=lambda regla: regla["id"],
        )
        opciones.append({
            "cuenta_id": cuenta_id,
            "codigo": cuenta["codigo"],
            "nombre": cuenta["nombre"],
            "tipo": cuenta["tipo"],
            "reglas": reglas_cuenta,
        })
    return {"estado": "pendiente", "motivo": "regla_ambigua", "opciones": opciones}


# ---------------------------------------------------------------------------
# Estado de resultados
# ---------------------------------------------------------------------------

def _fila_base(item: dict) -> dict:
    return {
        "factura_uuid": item["factura_uuid"],
        "tipo_cfdi": item["tipo_cfdi"],
        "fecha": item["fecha"],
        "ambito": item["ambito"],
        "rfc_contraparte": item["rfc_contraparte"],
        "nombre_contraparte": item["nombre_contraparte"],
        "concepto_id": item["concepto_id"],
        "item_clave": item["item_clave"],
        "origen_item": item["origen_item"],
        "clave_prod_serv": item["clave_prod_serv"],
        "descripcion": item["descripcion"],
        "signo": item["signo"],
        "importe": fmt_centavos(item["importe_centavos"]),
    }


def _fila_clasificada(item: dict, resultado: dict) -> dict:
    return {
        **_fila_base(item),
        "origen_clasificacion": resultado["origen"],
        "regla": resultado["regla"],
        "justificacion": resultado.get("justificacion") or None,
        "pregunta_id": resultado.get("pregunta_id"),
        "registrado_por": resultado.get("registrado_por"),
        "registrado_por_id": resultado.get("registrado_por_id"),
        "registrado_en": resultado.get("registrado_en"),
    }


def armar_estado(
    items: list[dict],
    cuentas: list[dict],
    reglas: list[dict],
    overrides: dict,
    facturas_meta: list[dict],
    excluidas: list[dict],
    preguntas_por_clave: dict | None = None,
) -> dict:
    """Calcula el estado de resultados del periodo a partir de datos ya cargados."""
    cuentas_por_id = {str(cuenta["id"]): cuenta for cuenta in cuentas}
    preguntas_por_clave = preguntas_por_clave or {}
    filas_por_cuenta: dict[str, list[dict]] = {}
    sumas_por_cuenta: dict[str, int] = {}
    facturas_por_cuenta: dict[str, set[str]] = {}
    pendientes: list[dict] = []

    conteos = {"items": 0, "clasificados": 0, "por_regla": 0, "manuales": 0, "pendientes": 0}
    base_total = 0
    base_clasificada = 0
    pendientes_total = 0
    pendientes_emitidas = 0
    pendientes_recibidas = 0

    for item in items:
        conteos["items"] += 1
        importe = int(item["importe_centavos"])
        base_total += importe
        resultado = clasificar_item(item, reglas, cuentas_por_id, overrides.get((str(item["factura_id"]), item["item_clave"])))
        if resultado["estado"] == "clasificado":
            conteos["clasificados"] += 1
            if resultado["origen"] == "manual":
                conteos["manuales"] += 1
            else:
                conteos["por_regla"] += 1
            base_clasificada += importe
            cuenta_id = str(resultado["cuenta"]["id"])
            filas_por_cuenta.setdefault(cuenta_id, []).append(_fila_clasificada(item, resultado))
            sumas_por_cuenta[cuenta_id] = sumas_por_cuenta.get(cuenta_id, 0) + importe
            facturas_por_cuenta.setdefault(cuenta_id, set()).add(item["factura_uuid"])
        else:
            conteos["pendientes"] += 1
            pendientes_total += importe
            if item["ambito"] == "emitida":
                pendientes_emitidas += importe
            else:
                pendientes_recibidas += importe
            clave = clave_pregunta(item)
            pendientes.append({
                **_fila_base(item),
                "motivo": resultado["motivo"],
                "opciones": resultado["opciones"],
                "clave_pregunta": clave,
                "pregunta_id": preguntas_por_clave.get(clave),
            })

    secciones: dict[str, list[dict]] = {"ingresos": [], "costos": [], "gastos": []}
    por_tipo = {"ingreso": "ingresos", "costo": "costos", "gasto": "gastos"}
    for cuenta_id, filas in filas_por_cuenta.items():
        cuenta = cuentas_por_id[cuenta_id]
        secciones[por_tipo[cuenta["tipo"]]].append({
            "cuenta_id": cuenta_id,
            "codigo": cuenta["codigo"],
            "nombre": cuenta["nombre"],
            "tipo": cuenta["tipo"],
            "deducible": bool(cuenta.get("deducible", True)),
            "contexto": cuenta.get("contexto"),
            "presupuesto_mensual": (
                fmt_centavos(a_centavos(cuenta["presupuesto_mensual"]))
                if cuenta.get("presupuesto_mensual") is not None else None
            ),
            "importe": fmt_centavos(sumas_por_cuenta[cuenta_id]),
            "conceptos": len(filas),
            "facturas": len(facturas_por_cuenta[cuenta_id]),
            "filas": filas,
        })
    for nombre in secciones:
        secciones[nombre].sort(key=lambda cuenta: cuenta["codigo"])

    totales = {
        nombre: sum(a_centavos(cuenta["importe"]) for cuenta in secciones[nombre])
        for nombre in secciones
    }
    ingresos_c = totales["ingresos"]
    costos_c = totales["costos"]
    gastos_c = totales["gastos"]
    utilidad_bruta_c = ingresos_c - costos_c
    utilidad_operativa_c = utilidad_bruta_c - gastos_c

    base_facturas = sum(int(meta["base_declarada_centavos"]) for meta in facturas_meta)
    cuadre = {
        "base_total": fmt_centavos(base_total),
        "base_clasificada": fmt_centavos(base_clasificada),
        "base_sin_clasificar": fmt_centavos(pendientes_total),
        "base_facturas": fmt_centavos(base_facturas),
        "diferencia_vs_facturas": fmt_centavos(base_total - base_facturas),
        "cuadra": base_clasificada + pendientes_total == base_total and base_total == base_facturas,
        "facturas_incluidas": len(facturas_meta),
        "facturas_excluidas": len(excluidas),
    }

    return {
        "estado": "completo" if conteos["pendientes"] == 0 else "borrador",
        "completo": conteos["pendientes"] == 0,
        "polizas": {
            "completa": conteos["pendientes"] == 0,
            "etiqueta": (
                "clasificación completa (póliza de resultados, un solo lado)"
                if conteos["pendientes"] == 0 else "incompleta, no contabilizar"
            ),
            "exportable": conteos["pendientes"] == 0 and cuadre["cuadra"],
            "contabilizable": False,
            "alcance": "resultados_un_solo_lado",
        },
        "ingresos": {"cuentas": secciones["ingresos"], "total": fmt_centavos(ingresos_c)},
        "costos": {"cuentas": secciones["costos"], "total": fmt_centavos(costos_c)},
        "gastos": {"cuentas": secciones["gastos"], "total": fmt_centavos(gastos_c)},
        "utilidad_bruta": fmt_centavos(utilidad_bruta_c),
        "utilidad_operativa": fmt_centavos(utilidad_operativa_c),
        "resultado": fmt_centavos(utilidad_operativa_c),
        "pendientes": {
            "importe": fmt_centavos(pendientes_total),
            "emitidas_importe": fmt_centavos(pendientes_emitidas),
            "recibidas_importe": fmt_centavos(pendientes_recibidas),
            "filas": pendientes,
        },
        "cuadre": cuadre,
        "excluidas": excluidas,
        "conteos": conteos,
    }


# ---------------------------------------------------------------------------
# Exportación: pólizas de resultados y balanza de cuentas de resultados
# ---------------------------------------------------------------------------

def _poliza_fila(codigo: str, nombre: str, tipo_cuenta: str, linea: dict, origen: str) -> dict:
    # El importe del renglón ya viene con signo (las notas de crédito restan).
    importe_c = a_centavos(linea["importe"])
    # En resultados, costos y gastos nacen al debe y los ingresos al haber.
    es_ingreso = tipo_cuenta == "ingreso" or (tipo_cuenta == "sin_clasificar" and linea["ambito"] == "emitida")
    va_al_debe = not es_ingreso
    if importe_c < 0:  # nota de crédito o ajuste negativo: invierte la naturaleza
        va_al_debe = not va_al_debe
    monto = fmt_centavos(abs(importe_c))
    regla = linea.get("regla")
    return {
        "cuenta_codigo": codigo,
        "cuenta_nombre": nombre,
        "tipo_cuenta": tipo_cuenta,
        "fecha": linea["fecha"],
        "tipo_cfdi": linea.get("tipo_cfdi") or "",
        "ambito": linea["ambito"],
        "factura_uuid": linea["factura_uuid"],
        "contraparte_rfc": linea["rfc_contraparte"],
        "contraparte_nombre": linea.get("nombre_contraparte") or "",
        "item_clave": linea["item_clave"],
        "clave_prod_serv": linea.get("clave_prod_serv") or "",
        "descripcion": linea.get("descripcion") or "",
        "debe": monto if va_al_debe else "0.00",
        "haber": "0.00" if va_al_debe else monto,
        "origen_clasificacion": origen,
        "regla": f"{regla['tipo']}:{regla['patron']} (prioridad {regla['prioridad']})" if regla else "",
        "justificacion": linea.get("justificacion") or "",
        "registrado_por": linea.get("registrado_por") or "",
        "registrado_en": linea.get("registrado_en") or "",
    }


def generar_polizas(estado: dict) -> list[dict]:
    """Una línea por renglón clasificado, con cuenta, factura, concepto y evidencia."""
    filas: list[dict] = []
    for seccion in ("ingresos", "costos", "gastos"):
        for cuenta in estado[seccion]["cuentas"]:
            for linea in cuenta["filas"]:
                origen = "manual" if linea["origen_clasificacion"] == "manual" else "regla"
                filas.append(_poliza_fila(cuenta["codigo"], cuenta["nombre"], cuenta["tipo"], linea, origen))
    for linea in estado["pendientes"]["filas"]:
        filas.append(_poliza_fila("SIN-CLASIFICAR", "Pendiente de clasificar", "sin_clasificar", linea, "sin_clasificar"))
    return filas


def totales_polizas(filas: list[dict]) -> dict:
    debe = sum(a_centavos(fila["debe"]) for fila in filas)
    haber = sum(a_centavos(fila["haber"]) for fila in filas)
    return {"filas": len(filas), "debe": fmt_centavos(debe), "haber": fmt_centavos(haber)}


def generar_balanza(estado: dict) -> list[dict]:
    """Balanza de cuentas de resultados: debe, haber y saldo por cuenta."""
    grupos: dict[tuple[str, str, str], dict[str, int]] = {}
    orden: list[tuple[str, str, str]] = []
    for fila in generar_polizas(estado):
        clave = (fila["cuenta_codigo"], fila["cuenta_nombre"], fila["tipo_cuenta"])
        if clave not in grupos:
            grupos[clave] = {"debe": 0, "haber": 0}
            orden.append(clave)
        grupos[clave]["debe"] += a_centavos(fila["debe"])
        grupos[clave]["haber"] += a_centavos(fila["haber"])
    balanza: list[dict] = []
    for codigo, nombre, tipo in orden:
        debe_c = grupos[(codigo, nombre, tipo)]["debe"]
        haber_c = grupos[(codigo, nombre, tipo)]["haber"]
        diferencia = debe_c - haber_c
        balanza.append({
            "cuenta_codigo": codigo,
            "cuenta_nombre": nombre,
            "tipo_cuenta": tipo,
            "debe": fmt_centavos(debe_c),
            "haber": fmt_centavos(haber_c),
            "saldo_deudor": fmt_centavos(diferencia) if diferencia > 0 else "0.00",
            "saldo_acreedor": fmt_centavos(-diferencia) if diferencia < 0 else "0.00",
        })
    return balanza


def totales_balanza(filas: list[dict]) -> dict:
    return {
        "cuentas": len(filas),
        "debe": fmt_centavos(sum(a_centavos(fila["debe"]) for fila in filas)),
        "haber": fmt_centavos(sum(a_centavos(fila["haber"]) for fila in filas)),
        "saldo_deudor": fmt_centavos(sum(a_centavos(fila["saldo_deudor"]) for fila in filas)),
        "saldo_acreedor": fmt_centavos(sum(a_centavos(fila["saldo_acreedor"]) for fila in filas)),
    }


_COLUMNAS_IMPORTE_CSV = frozenset({"debe", "haber", "saldo_deudor", "saldo_acreedor"})
_NUMERO_CSV = re.compile(r"^-?\d+(?:\.\d+)?$")
_INICIO_FORMULA = re.compile(r"^(?:\s*[=+\-@]|[\t\r\n])")


def _valor_csv_seguro(columna: str, valor, numericas: frozenset[str]) -> object:
    """Neutraliza fórmulas en texto; los importes negativos siguen numéricos."""
    if not isinstance(valor, str):
        return valor
    if columna in numericas and _NUMERO_CSV.fullmatch(valor.strip()):
        return valor
    if _INICIO_FORMULA.match(valor):
        return "'" + valor
    return valor


def filas_a_csv(filas: list[dict], columnas: list[str], columnas_numericas: frozenset[str] | None = None) -> str:
    """CSV con BOM (para Excel en español), comillas mínimas y saltos ``\\n``.

    Los textos que empiezan con =, +, -, @, tabulador o retorno se escriben
    como texto anteponiendo un apóstrofo; las columnas de importe conservan
    los números negativos sin prefijo para que Excel los trate como números.
    """
    numericas = _COLUMNAS_IMPORTE_CSV if columnas_numericas is None else frozenset(columnas_numericas)
    buffer = io.StringIO(newline="")
    escritor = csv.DictWriter(buffer, fieldnames=columnas, lineterminator="\n", extrasaction="ignore")
    escritor.writeheader()
    for fila in filas:
        escritor.writerow({
            columna: _valor_csv_seguro(columna, fila.get(columna), numericas)
            for columna in columnas
        })
    return "\ufeff" + buffer.getvalue()
