"""Conciliación bancaria (M7, segunda rebanada): cuentas, extractos y cruce.

La lectura de los estados de cuenta (Excel/CSV, mapeo de columnas y cuadre de
saldos) vive en ``estado_bancario.py``. Este módulo guarda cuentas, extractos y
movimientos, y los cruza contra facturas y complementos de pago (REP) con
aritmética exacta en centavos.

Reglas
------

- **Dirección**: en un REP el emisor es quien cobra (emitió la factura) y el
  receptor quien paga. Un ``abono`` (dinero que entra) se cruza con facturas
  emitidas PUE y con REP cobrados por la empresa (donde la empresa es emisora
  del REP); un ``cargo`` (dinero que sale) con facturas recibidas PUE y con
  REP pagados por la empresa (donde la empresa es receptora del REP).
- **Coincidencia automática**: solo se concilia cuando hay **un único**
  candidato sin conciliar con la misma dirección, moneda e importe al centavo,
  dentro de una ventana de fechas (15 días antes a 3 después para facturas PUE;
  10 antes a 2 después para REP). Con dos o más candidatos se deja como
  sugerencia para que decida el fiscalista. Si no hay ninguno, el movimiento
  queda sin conciliar.
- **Parcialidades**: las facturas PPD no se enlazan directo al banco; se
  enlazan a través de su REP. Cada movimiento respalda a lo sumo un objetivo y
  cada objetivo a lo sumo un movimiento.
- **Conciliación manual**: el administrador o fiscalista puede enlazar un
  movimiento con una factura PUE o un REP de su empresa en la dirección y
  moneda correctas, y también desconciliar. Una diferencia de importe se guarda
  en ``diferencia`` y se ve en el reporte.
- **Importes por moneda**: el reporte nunca suma pesos con dólares.
"""

from __future__ import annotations

import hashlib
import json
import sys
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations

import psycopg
from tabular import normalizar

import catalogos_sat
import webhooks

from estado_bancario import (  # noqa: F401 - se reexportan para api_banco y pruebas
    ALIAS_BANCO, DIAS_PARA_PARECIDOS, VENTANA_FACTURA_PUE, VENTANA_REP,
    ConflictoBanco, ErrorBanco, NoEncontrado, _centavos, _fecha_banco,
    _fmt, _intervalo_mes, _numero_banco, _texto_plano, leer_estado_bancario,
    normalizar_mapeo_banco, vista_previa,
)


# ---------------------------------------------------------------------------
# Cuentas, extractos y movimientos (base de datos)
# ---------------------------------------------------------------------------

def _cuenta_publica(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "banco": fila["banco"],
        "nombre": fila["nombre"],
        "cuenta": fila["cuenta"],
        "clabe": fila["clabe"],
        "moneda": (fila["moneda"] or "").strip(),
        "mapeo": fila.get("mapeo"),
        "activa": fila["activa"],
        "creado_en": fila["creado_en"].isoformat(),
    }


def crear_cuenta(con, tenant_id, datos: dict) -> dict:
    banco = _texto_plano(datos.get("banco"))
    if len(banco) < 2 or len(banco) > 80:
        raise ErrorBanco("Indica el nombre del banco (entre 2 y 80 caracteres).")
    nombre = _texto_plano(datos.get("nombre"))[:120]
    cuenta = " ".join(str(datos.get("cuenta") or "").split())
    if not (4 <= len(cuenta) <= 34):
        raise ErrorBanco("El número o identificador de cuenta debe tener entre 4 y 34 caracteres.")
    clabe = " ".join(str(datos.get("clabe") or "").split())
    if clabe and (len(clabe) != 18 or not clabe.isdigit()):
        raise ErrorBanco("La CLABE debe tener 18 dígitos (o déjala vacía).")
    moneda = str(datos.get("moneda") or "MXN").strip().upper()
    if len(moneda) != 3 or not moneda.isalpha():
        raise ErrorBanco("La moneda debe ser un código de tres letras, por ejemplo MXN o USD.")
    mapeo = datos.get("mapeo")
    mapeo_normalizado = normalizar_mapeo_banco(mapeo) if mapeo is not None else None
    try:
        fila = con.execute(
            """
            INSERT INTO cuentas_bancarias (tenant_id, banco, nombre, cuenta, clabe, moneda, mapeo)
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
            RETURNING *
            """,
            (
                str(tenant_id), banco, nombre, cuenta, clabe, moneda,
                json.dumps(mapeo_normalizado, ensure_ascii=False) if mapeo_normalizado is not None else None,
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoBanco("Ya existe una cuenta con ese banco y número.") from error
    return _cuenta_publica(fila)


def listar_cuentas(con) -> list[dict]:
    return [_cuenta_publica(f) for f in con.execute("SELECT * FROM cuentas_bancarias ORDER BY banco, nombre, cuenta").fetchall()]


def obtener_cuenta(con, cuenta_id) -> dict:
    fila = con.execute("SELECT * FROM cuentas_bancarias WHERE id = %s", (str(cuenta_id),)).fetchone()
    if not fila:
        raise NoEncontrado("Cuenta bancaria no encontrada.")
    return fila


def guardar_mapeo(con, cuenta_id, mapeo: object | None) -> dict:
    obtener_cuenta(con, cuenta_id)
    normalizado = normalizar_mapeo_banco(mapeo) if mapeo is not None else None
    fila = con.execute(
        "UPDATE cuentas_bancarias SET mapeo = %s::jsonb, actualizado_en = now() WHERE id = %s RETURNING *",
        (json.dumps(normalizado, ensure_ascii=False) if normalizado is not None else None, str(cuenta_id)),
    ).fetchone()
    return _cuenta_publica(fila)


def _decimal_o_none(valor) -> str | None:
    return _fmt(_centavos(valor)) if valor is not None else None


def _extracto_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "cuenta_id": str(fila["cuenta_id"]),
        "archivo": fila["archivo"],
        "sha256": fila["sha256"],
        "moneda": (fila["moneda"] or "").strip(),
        "periodo_desde": fila["periodo_desde"].isoformat(),
        "periodo_hasta": fila["periodo_hasta"].isoformat(),
        "saldo_inicial": _decimal_o_none(fila["saldo_inicial"]),
        "saldo_final": _decimal_o_none(fila["saldo_final"]),
        "total_abonos": _fmt(_centavos(fila["total_abonos"])),
        "total_cargos": _fmt(_centavos(fila["total_cargos"])),
        "filas_leidas": fila["filas_leidas"],
        "movimientos_nuevos": fila["movimientos_nuevos"],
        "movimientos_duplicados": fila["movimientos_duplicados"],
        "filas_ignoradas": fila["filas_ignoradas"] or [],
        "cuadre_saldo": fila["cuadre_saldo"],
        "importado_en": fila["importado_en"].isoformat(),
    }


def listar_extractos(con, cuenta_id=None) -> list[dict]:
    filtro = "WHERE e.cuenta_id = %s" if cuenta_id else ""
    parametros = (str(cuenta_id),) if cuenta_id else ()
    filas = con.execute(
        f"""
        SELECT e.*, c.banco, c.cuenta, c.nombre AS cuenta_nombre
          FROM extractos_bancarios e JOIN cuentas_bancarias c ON c.id = e.cuenta_id
          {filtro}
         ORDER BY e.periodo_desde DESC, e.importado_en DESC
        """,
        parametros,
    ).fetchall()
    return [
        {**_extracto_publico(f), "banco": f["banco"], "cuenta": f["cuenta"], "cuenta_nombre": f["cuenta_nombre"]}
        for f in filas
    ]


def importar_estado(con, tenant_id, usuario_id, nombre_original: str, datos: bytes, cuenta_id, mapeo_override=None) -> dict:
    """Guarda un estado de cuenta y corre la conciliación automática exacta.

    Si el mismo archivo (mismo sha256) ya se importó en la cuenta, no lo vuelve
    a guardar: devuelve el extracto existente con ``duplicado: True``.
    """
    cuenta = obtener_cuenta(con, cuenta_id)
    mapeo = mapeo_override if mapeo_override is not None else cuenta.get("mapeo")
    if isinstance(mapeo, str):
        mapeo = json.loads(mapeo)
    resultado = leer_estado_bancario(nombre_original, datos, mapeo)
    sha = hashlib.sha256(datos).hexdigest()
    existente = con.execute(
        "SELECT * FROM extractos_bancarios WHERE cuenta_id = %s AND sha256 = %s",
        (cuenta["id"], sha),
    ).fetchone()
    if existente:
        auto = conciliar_automatico(con, tenant_id)
        return {
            "extracto": _extracto_publico(existente),
            "cuenta": _cuenta_publica(cuenta),
            "duplicado": True,
            "auto_conciliacion": auto,
        }
    extracto = con.execute(
        """
        INSERT INTO extractos_bancarios (
            tenant_id, cuenta_id, archivo, sha256, moneda, periodo_desde, periodo_hasta,
            saldo_inicial, saldo_final, total_abonos, total_cargos, filas_leidas,
            filas_ignoradas, cuadre_saldo, importado_por
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
        RETURNING id
        """,
        (
            str(tenant_id), str(cuenta["id"]), (nombre_original or "estado")[:300], sha,
            (cuenta["moneda"] or "MXN").strip(), resultado["periodo_desde"], resultado["periodo_hasta"],
            resultado["saldo_inicial"], resultado["saldo_final"], resultado["total_abonos"],
            resultado["total_cargos"], resultado["filas_leidas"],
            json.dumps(resultado["filas_ignoradas"], ensure_ascii=False),
            json.dumps(resultado["cuadre_saldo"], ensure_ascii=False),
            usuario_id,
        ),
    ).fetchone()
    nuevos = 0
    for mov in resultado["movimientos"]:
        insertado = con.execute(
            """
            INSERT INTO movimientos_bancarios (
                tenant_id, cuenta_id, extracto_id, fecha, fecha_valor, tipo, importe,
                moneda, descripcion, referencia, saldo, huella
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, cuenta_id, huella) DO NOTHING
            RETURNING id
            """,
            (
                str(tenant_id), str(cuenta["id"]), str(extracto["id"]), mov["fecha"], mov["fecha_valor"],
                mov["tipo"], mov["importe"], (cuenta["moneda"] or "MXN").strip(), mov["descripcion"],
                mov["referencia"], mov["saldo"], mov["huella"],
            ),
        ).fetchone()
        if insertado:
            nuevos += 1
    duplicados = len(resultado["movimientos"]) - nuevos
    fila = con.execute(
        """
        UPDATE extractos_bancarios
           SET movimientos_nuevos = %s, movimientos_duplicados = %s
         WHERE id = %s
        RETURNING *
        """,
        (nuevos, duplicados, str(extracto["id"])),
    ).fetchone()
    auto = conciliar_automatico(con, tenant_id)
    return {
        "extracto": _extracto_publico(fila),
        "cuenta": _cuenta_publica(cuenta),
        "duplicado": False,
        "auto_conciliacion": auto,
    }


# ---------------------------------------------------------------------------
# Objetivos de conciliación (facturas PUE y REP) y coincidencia automática
# ---------------------------------------------------------------------------

def _vinculados(con) -> set[tuple[str, str]]:
    return {
        (f["tipo_objetivo"], str(f["objetivo_id"]))
        for f in con.execute("SELECT tipo_objetivo, objetivo_id FROM conciliaciones_bancarias").fetchall()
    }


def _objetivos_candidatos(con, rfc: str) -> list[dict]:
    """Facturas PUE y REP de la empresa que podrían respaldarse con un movimiento."""
    objetivos: list[dict] = []
    for f in con.execute(
        """
        SELECT id, uuid_cfdi, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
               fecha, moneda, metodo_pago, total
          FROM facturas
         WHERE tipo = 'I' AND estatus_sat <> 'cancelada' AND metodo_pago = 'PUE'
           AND (rfc_emisor = %s OR rfc_receptor = %s)
        """,
        (rfc, rfc),
    ).fetchall():
        if _centavos(f["total"]) <= 0:
            continue
        if f["rfc_emisor"] == rfc:
            direccion, contraparte, nombre = "cobro", f["rfc_receptor"], f.get("nombre_receptor") or None
        else:
            direccion, contraparte, nombre = "pago", f["rfc_emisor"], f["nombre_emisor"]
        objetivos.append({
            "id": str(f["id"]), "tipo": "factura", "uuid": f["uuid_cfdi"], "direccion": direccion,
            "moneda": (f["moneda"] or "").strip(), "importe_c": _centavos(f["total"]), "fecha": f["fecha"],
            "contraparte_rfc": contraparte, "contraparte_nombre": nombre,
            "referencias": [f["uuid_cfdi"]], "metodo_pago": "PUE",
        })

    reps = con.execute(
        """
        SELECT id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, moneda, monto_total
          FROM complementos_pago
         WHERE rfc_emisor = %s OR rfc_receptor = %s
        """,
        (rfc, rfc),
    ).fetchall()
    if not reps:
        return objetivos
    doctos_por_rep: dict = {}
    for d in con.execute(
        "SELECT complemento_id, uuid_factura FROM doctos_pago WHERE complemento_id = ANY(%s) ORDER BY id",
        ([r["id"] for r in reps],),
    ).fetchall():
        doctos_por_rep.setdefault(d["complemento_id"], []).append(d["uuid_factura"])
    uuids = [u for lista in doctos_por_rep.values() for u in lista]
    nombres_emisor: dict[str, str] = {}
    nombres_receptor: dict[str, str] = {}
    if uuids:
        for f in con.execute(
            "SELECT uuid_cfdi, nombre_emisor, nombre_receptor FROM facturas WHERE uuid_cfdi = ANY(%s)", (uuids,)
        ).fetchall():
            nombres_emisor.setdefault(f["uuid_cfdi"], f["nombre_emisor"])
            nombres_receptor.setdefault(f["uuid_cfdi"], f.get("nombre_receptor") or "")
    for cp in reps:
        # En un REP el emisor es quien cobra (emitió la factura) y el receptor quien paga.
        facturas_rep = doctos_por_rep.get(cp["id"], [])
        if cp["rfc_emisor"] == rfc:
            direccion, contraparte = "cobro", cp["rfc_receptor"]
            nombre = next((nombres_receptor[u] for u in facturas_rep if nombres_receptor.get(u)), None)
        else:
            direccion, contraparte = "pago", cp["rfc_emisor"]
            nombre = next((nombres_emisor[u] for u in facturas_rep if nombres_emisor.get(u)), None)
        objetivos.append({
            "id": str(cp["id"]), "tipo": "rep", "uuid": cp["uuid_rep"], "direccion": direccion,
            "moneda": (cp["moneda"] or "").strip(), "importe_c": _centavos(cp["monto_total"]),
            "fecha": cp["fecha_pago"], "contraparte_rfc": contraparte, "contraparte_nombre": nombre,
            "referencias": [cp["uuid_rep"], *facturas_rep], "metodo_pago": None,
        })
    return objetivos


def _en_ventana(objetivo: dict, fecha_mov: date) -> bool:
    antes, despues = VENTANA_FACTURA_PUE if objetivo["tipo"] == "factura" else VENTANA_REP
    return fecha_mov - timedelta(days=antes) <= objetivo["fecha"] <= fecha_mov + timedelta(days=despues)


def _encolar_conciliacion(con, tenant_id, mov, tipo_objetivo: str, objetivo_uuid: str, origen: str) -> None:
    """Avisa a los webhooks suscritos; un fallo aquí no tumba la conciliación."""
    try:
        with con.transaction():
            with con.cursor() as cursor:
                webhooks.encolar_conciliacion(
                    cursor,
                    str(tenant_id),
                    tipo_objetivo=tipo_objetivo,
                    objetivo_uuid=str(objetivo_uuid),
                    movimiento=dict(mov) if not isinstance(mov, dict) else mov,
                    origen=origen,
                )
    except Exception as error:  # noqa: BLE001
        print(f"webhooks: no se pudo encolar la conciliación bancaria: {error}", file=sys.stderr, flush=True)


def conciliar_automatico(con, tenant_id) -> dict:
    """Enlaza movimientos sin conciliar cuando hay un único candidato exacto.

    No adivina: con dos o más candidatos el movimiento queda pendiente y se
    reporta como ambiguo para que lo resuelva una persona.
    """
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise NoEncontrado("La empresa no existe.")
    rfc = empresa["rfc"]
    objetivos = _objetivos_candidatos(con, rfc)
    vinculados = _vinculados(con)
    pendientes = con.execute(
        """
        SELECT m.* FROM movimientos_bancarios m
        LEFT JOIN conciliaciones_bancarias c ON c.movimiento_id = m.id
        WHERE c.id IS NULL
        ORDER BY m.fecha, m.creado_en, m.id
        """
    ).fetchall()
    detalle: list[dict] = []
    conciliados = 0
    ambiguos = 0
    for mov in pendientes:
        direccion = "cobro" if mov["tipo"] == "abono" else "pago"
        importe = _centavos(mov["importe"])
        moneda = (mov["moneda"] or "").strip()
        candidatos = [
            o for o in objetivos
            if (o["tipo"], o["id"]) not in vinculados
            and o["direccion"] == direccion and o["moneda"] == moneda
            and o["importe_c"] == importe and _en_ventana(o, mov["fecha"])
        ]
        if len(candidatos) == 1:
            objetivo = candidatos[0]
            con.execute(
                """
                INSERT INTO conciliaciones_bancarias (
                    tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia
                ) VALUES (%s, %s, %s, %s, 'automatica', %s, 0)
                """,
                (str(tenant_id), str(mov["id"]), objetivo["tipo"], objetivo["id"], _fmt(objetivo["importe_c"])),
            )
            vinculados.add((objetivo["tipo"], objetivo["id"]))
            _encolar_conciliacion(con, tenant_id, mov, objetivo["tipo"], objetivo["uuid"], "automatica")
            conciliados += 1
            if len(detalle) < 100:
                detalle.append({
                    "movimiento_id": str(mov["id"]), "fecha": mov["fecha"].isoformat(), "tipo": mov["tipo"],
                    "importe": _fmt(importe), "moneda": moneda, "tipo_objetivo": objetivo["tipo"],
                    "objetivo_uuid": objetivo["uuid"], "contraparte_rfc": objetivo["contraparte_rfc"],
                })
        elif len(candidatos) > 1:
            ambiguos += 1
    return {"conciliados": conciliados, "ambiguos": ambiguos, "detalle": detalle}


def _movimiento_publico(mov: dict, cuenta: dict) -> dict:
    return {
        "id": str(mov["id"]),
        "cuenta_id": str(mov["cuenta_id"]),
        "banco": cuenta["banco"],
        "cuenta": cuenta["cuenta"],
        "cuenta_nombre": cuenta["nombre"],
        "fecha": mov["fecha"].isoformat(),
        "fecha_valor": mov["fecha_valor"].isoformat() if mov.get("fecha_valor") else None,
        "tipo": mov["tipo"],
        "importe": _fmt(_centavos(mov["importe"])),
        "moneda": (mov["moneda"] or "").strip(),
        "descripcion": mov["descripcion"],
        "referencia": mov["referencia"],
        "saldo": _fmt(_centavos(mov["saldo"])) if mov.get("saldo") is not None else None,
    }


def _cargar_objetivos(con, rfc: str, enlaces: list[dict]) -> dict:
    """Resuelve los objetivos (factura o REP) de una lista de conciliaciones."""
    if not enlaces:
        return {}
    fact_ids = list({e["objetivo_id"] for e in enlaces if e["tipo_objetivo"] == "factura"})
    rep_ids = list({e["objetivo_id"] for e in enlaces if e["tipo_objetivo"] == "rep"})
    facturas: dict[str, dict] = {}
    if fact_ids:
        for f in con.execute(
            """
            SELECT id, uuid_cfdi, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
                   fecha, moneda, metodo_pago, total, estatus_sat
              FROM facturas WHERE id = ANY(%s)
            """,
            (fact_ids,),
        ).fetchall():
            cobro = f["rfc_emisor"] == rfc
            facturas[str(f["id"])] = {
                "tipo": "factura", "uuid": f["uuid_cfdi"],
                "direccion": "cobro" if cobro else "pago",
                "contraparte_rfc": f["rfc_receptor"] if cobro else f["rfc_emisor"],
                "contraparte_nombre": (f.get("nombre_receptor") or None) if cobro else f["nombre_emisor"],
                "fecha": f["fecha"].isoformat(), "moneda": (f["moneda"] or "").strip(),
                "importe": _fmt(_centavos(f["total"])), "metodo_pago": f["metodo_pago"],
                "estado": f["estatus_sat"],
            }
    reps: dict[str, dict] = {}
    if rep_ids:
        doctos: dict = {}
        for d in con.execute(
            """
            SELECT complemento_id, uuid_factura, num_parcialidad, imp_pagado
              FROM doctos_pago WHERE complemento_id = ANY(%s)
             ORDER BY complemento_id, num_parcialidad, id
            """,
            (rep_ids,),
        ).fetchall():
            doctos.setdefault(d["complemento_id"], []).append({
                "factura_uuid": d["uuid_factura"], "num_parcialidad": d["num_parcialidad"],
                "imp_pagado": _fmt(_centavos(d["imp_pagado"])),
            })
        uuids = [d["factura_uuid"] for lista in doctos.values() for d in lista]
        nombres_emisor: dict[str, str] = {}
        nombres_receptor: dict[str, str] = {}
        if uuids:
            for f in con.execute(
                "SELECT uuid_cfdi, nombre_emisor, nombre_receptor FROM facturas WHERE uuid_cfdi = ANY(%s)", (uuids,)
            ).fetchall():
                nombres_emisor.setdefault(f["uuid_cfdi"], f["nombre_emisor"])
                nombres_receptor.setdefault(f["uuid_cfdi"], f.get("nombre_receptor") or "")
        for cp in con.execute(
            """
            SELECT id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda, monto_total
              FROM complementos_pago WHERE id = ANY(%s)
            """,
            (rep_ids,),
        ).fetchall():
            cobro = cp["rfc_emisor"] == rfc
            lista = doctos.get(cp["id"], [])
            if cobro:
                nombre = next((nombres_receptor[d["factura_uuid"]] for d in lista if nombres_receptor.get(d["factura_uuid"])), None)
            else:
                nombre = next((nombres_emisor[d["factura_uuid"]] for d in lista if nombres_emisor.get(d["factura_uuid"])), None)
            reps[str(cp["id"])] = {
                "tipo": "rep", "uuid": cp["uuid_rep"], "direccion": "cobro" if cobro else "pago",
                "contraparte_rfc": cp["rfc_receptor"] if cobro else cp["rfc_emisor"],
                "contraparte_nombre": nombre, "fecha": cp["fecha_pago"].isoformat(),
                "moneda": (cp["moneda"] or "").strip(), "importe": _fmt(_centavos(cp["monto_total"])),
                "forma_pago": cp["forma_pago"], "facturas": lista,
            }
    salida: dict[str, dict] = {}
    for e in enlaces:
        origen = facturas if e["tipo_objetivo"] == "factura" else reps
        objetivo = origen.get(str(e["objetivo_id"]))
        if objetivo is not None:
            salida[str(e["id"])] = objetivo
    return salida


def _enlaces_por_movimiento(con, rfc: str, movimiento_ids: list[str]) -> dict[str, list[dict]]:
    """Devuelve, por movimiento, sus enlaces (uno o varios si es un reparto)."""
    if not movimiento_ids:
        return {}
    filas = con.execute(
        """
        SELECT * FROM conciliaciones_bancarias
         WHERE movimiento_id = ANY(%s)
         ORDER BY conciliado_en, id
        """,
        (movimiento_ids,),
    ).fetchall()
    enlaces = [
        {"id": f["id"], "tipo_objetivo": f["tipo_objetivo"], "objetivo_id": f["objetivo_id"]}
        for f in filas
    ]
    objetivos = _cargar_objetivos(con, rfc, enlaces)
    salida: dict[str, list[dict]] = {}
    for f in filas:
        salida.setdefault(str(f["movimiento_id"]), []).append({
            "id": str(f["id"]), "tipo_objetivo": f["tipo_objetivo"], "origen": f["origen"],
            "importe_objetivo": _fmt(_centavos(f["importe_objetivo"])),
            "diferencia": _fmt(_centavos(f["diferencia"])),
            "conciliado_en": f["conciliado_en"].isoformat(),
            "objetivo": objetivos.get(str(f["id"])),
        })
    return salida


def listar_movimientos(
    con, tenant_id, cuenta_id=None, desde: date | None = None, hasta: date | None = None,
    estado: str | None = None, texto: str | None = None, limite: int = 200, offset: int = 0,
) -> dict:
    limite = max(1, min(int(limite), 1000))
    offset = max(0, int(offset))
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    rfc = empresa["rfc"] if empresa else ""
    condiciones: list[str] = []
    valores: list = []
    if cuenta_id:
        condiciones.append("m.cuenta_id = %s")
        valores.append(str(cuenta_id))
    if desde:
        condiciones.append("m.fecha >= %s")
        valores.append(desde)
    if hasta:
        condiciones.append("m.fecha <= %s")
        valores.append(hasta)
    if estado == "conciliado":
        condiciones.append("EXISTS (SELECT 1 FROM conciliaciones_bancarias c WHERE c.movimiento_id = m.id)")
    elif estado == "sin_conciliar":
        condiciones.append("NOT EXISTS (SELECT 1 FROM conciliaciones_bancarias c WHERE c.movimiento_id = m.id)")
    termino = " ".join(str(texto or "").split())
    if termino:
        patron = f"%{termino}%"
        condiciones.append(
            "(m.descripcion ILIKE %s OR m.referencia ILIKE %s OR cu.banco ILIKE %s "
            "OR cu.nombre ILIKE %s OR cu.cuenta ILIKE %s OR CAST(m.importe AS text) ILIKE %s "
            "OR CAST(m.fecha AS text) ILIKE %s)"
        )
        valores.extend([patron] * 7)
    where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""
    total = con.execute(
        f"SELECT count(*) AS n FROM movimientos_bancarios m LEFT JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id {where}",
        valores,
    ).fetchone()["n"]
    filas = con.execute(
        f"""
        SELECT m.*
          FROM movimientos_bancarios m
          LEFT JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id
          {where}
         ORDER BY m.fecha DESC, m.creado_en DESC, m.id DESC
         LIMIT %s OFFSET %s
        """,
        [*valores, limite, offset],
    ).fetchall()
    cuentas = {c["id"]: c for c in listar_cuentas(con)}
    enlaces_por_mov = _enlaces_por_movimiento(con, rfc, [str(f["id"]) for f in filas])
    salida: list[dict] = []
    for f in filas:
        mov = _movimiento_publico(f, cuentas[str(f["cuenta_id"])])
        enlaces = enlaces_por_mov.get(str(f["id"]), [])
        mov["conciliacion"] = enlaces[0] if len(enlaces) == 1 else None
        mov["conciliaciones"] = enlaces
        salida.append(mov)
    return {"total": total, "limite": limite, "offset": offset, "movimientos": salida}


def _tasa_texto(valor) -> str:
    """Número decimal sin ceros de relleno, para tasas y cantidades."""
    if valor is None:
        return ""
    return format(Decimal(valor).normalize(), "f")


def _documento_factura(f: dict, rfc: str) -> dict:
    """Documento candidato para la mesa de conciliación manual (factura PUE/PPD)."""
    cobro = f["rfc_emisor"] == rfc
    estatus = (f["estatus_sat"] or "").strip()
    metodo, metodo_desc = catalogos_sat.par(catalogos_sat.METODO_PAGO, f["metodo_pago"])
    forma, forma_desc = catalogos_sat.par(catalogos_sat.FORMA_PAGO, f["forma_pago"])
    uso, uso_desc = catalogos_sat.par(catalogos_sat.USO_CFDI, f.get("uso_cfdi"))
    exportacion, exportacion_desc = catalogos_sat.par(catalogos_sat.EXPORTACION, f.get("exportacion"))
    regimen_emisor, regimen_emisor_desc = catalogos_sat.par(catalogos_sat.REGIMEN_FISCAL, f.get("regimen_emisor"))
    regimen_receptor, regimen_receptor_desc = catalogos_sat.par(catalogos_sat.REGIMEN_FISCAL, f.get("regimen_receptor"))
    elegible = True
    motivo = ""
    if estatus.lower().startswith("cancelad"):
        elegible = False
        motivo = "La factura está cancelada y no se puede conciliar."
    elif metodo == "PPD":
        elegible = False
        motivo = "La factura es PPD: se concilia a través de su complemento de pago (REP)."
    elif _centavos(f["total"]) <= 0:
        elegible = False
        motivo = "La factura no tiene un importe positivo conciliable."
    contraparte_nombre = (f.get("nombre_receptor") or "").strip() if cobro else (f["nombre_emisor"] or "").strip()
    return {
        "tipo_objetivo": "factura",
        "_id": str(f["id"]),
        "objetivo_uuid": f["uuid_cfdi"],
        "direccion": "cobro" if cobro else "pago",
        "fecha": f["fecha"].isoformat(),
        "moneda": (f["moneda"] or "").strip(),
        "tipo_cambio": _tasa_texto(f.get("tipo_cambio")),
        "importe": _fmt(_centavos(f["total"])),
        "contraparte_rfc": f["rfc_receptor"] if cobro else f["rfc_emisor"],
        "contraparte_nombre": contraparte_nombre or None,
        "metodo_pago": metodo,
        "metodo_pago_desc": metodo_desc,
        "forma_pago": forma,
        "forma_pago_desc": forma_desc,
        "uso_cfdi": uso,
        "uso_cfdi_desc": uso_desc,
        "exportacion": exportacion,
        "exportacion_desc": exportacion_desc,
        "regimen_emisor": regimen_emisor,
        "regimen_emisor_desc": regimen_emisor_desc,
        "regimen_receptor": regimen_receptor,
        "regimen_receptor_desc": regimen_receptor_desc,
        "tipo_comprobante": "I",
        "tipo_comprobante_desc": catalogos_sat.descripcion(catalogos_sat.TIPO_COMPROBANTE, "I"),
        "estatus_sat": estatus,
        "subtotal": _fmt(_centavos(f.get("subtotal") or 0)),
        "descuento": _fmt(_centavos(f.get("descuento") or 0)),
        "iva_trasladado": _fmt(_centavos(f.get("iva_trasladado") or 0)),
        "iva_retenido": _fmt(_centavos(f.get("iva_retenido") or 0)),
        "isr_retenido": _fmt(_centavos(f.get("isr_retenido") or 0)),
        "ieps": _fmt(_centavos(f.get("ieps") or 0)),
        "elegible": elegible,
        "motivo_no_elegible": motivo,
        "descripcion": "",
        "conceptos": [],
        "doctos": [],
    }


def _documento_rep(cp: dict, rfc: str) -> dict:
    """Documento candidato para la mesa de conciliación manual (complemento REP)."""
    cobro = cp["rfc_emisor"] == rfc
    forma, forma_desc = catalogos_sat.par(catalogos_sat.FORMA_PAGO, cp["forma_pago"])
    return {
        "tipo_objetivo": "rep",
        "_id": str(cp["id"]),
        "objetivo_uuid": cp["uuid_rep"],
        "direccion": "cobro" if cobro else "pago",
        "fecha": cp["fecha_pago"].isoformat(),
        "moneda": (cp["moneda"] or "").strip(),
        "tipo_cambio": _tasa_texto(cp.get("tipo_cambio")),
        "importe": _fmt(_centavos(cp["monto_total"])),
        "contraparte_rfc": cp["rfc_receptor"] if cobro else cp["rfc_emisor"],
        "contraparte_nombre": None,
        "metodo_pago": "",
        "metodo_pago_desc": "",
        "forma_pago": forma,
        "forma_pago_desc": forma_desc,
        "uso_cfdi": "",
        "uso_cfdi_desc": "",
        "exportacion": "",
        "exportacion_desc": "",
        "regimen_emisor": "",
        "regimen_emisor_desc": "",
        "regimen_receptor": "",
        "regimen_receptor_desc": "",
        "tipo_comprobante": "P",
        "tipo_comprobante_desc": catalogos_sat.descripcion(catalogos_sat.TIPO_COMPROBANTE, "P"),
        "estatus_sat": "vigente",
        "subtotal": None,
        "descuento": None,
        "iva_trasladado": None,
        "iva_retenido": None,
        "isr_retenido": None,
        "ieps": None,
        "elegible": True,
        "motivo_no_elegible": "",
        "descripcion": "Complemento de pago (REP)",
        "conceptos": [],
        "doctos": [],
    }


def listar_documentos_conciliacion(
    con, tenant_id, texto=None, tipo=None, direccion=None, moneda=None,
    disponible=None, limite: int = 100, offset: int = 0,
) -> dict:
    """Facturas y complementos de pago con todos sus detalles y claves del SAT.

    Es el catálogo para la conciliación manual: incluye facturas PUE, PPD y
    canceladas (marcadas como no elegibles con su motivo) y complementos REP,
    con conceptos, parcialidades, claves del SAT y el enlace bancario si ya
    están conciliados. Los filtros y la búsqueda se aplican en el servidor.
    """
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise NoEncontrado("La empresa no existe.")
    rfc = empresa["rfc"]
    termino = " ".join(str(texto or "").split())
    tipo = (tipo or "").strip().lower() or None
    direccion = (direccion or "").strip().lower() or None
    moneda = (moneda or "").strip().upper() or None
    if tipo not in (None, "factura", "rep"):
        raise ErrorBanco("tipo debe ser 'factura' o 'rep'.")
    if direccion not in (None, "cobro", "pago"):
        raise ErrorBanco("direccion debe ser 'cobro' o 'pago'.")
    limite = max(1, min(int(limite), 500))
    offset = max(0, int(offset))

    docs: list[dict] = []
    if tipo in (None, "factura"):
        condiciones = ["f.tipo = 'I'", "(f.rfc_emisor = %s OR f.rfc_receptor = %s)"]
        parametros: list = [rfc, rfc]
        if direccion == "cobro":
            condiciones.append("f.rfc_emisor = %s")
            parametros.append(rfc)
        elif direccion == "pago":
            condiciones.append("f.rfc_receptor = %s")
            parametros.append(rfc)
        if moneda:
            condiciones.append("upper(trim(f.moneda)) = %s")
            parametros.append(moneda)
        if disponible:
            condiciones.append("f.metodo_pago = 'PUE'")
            condiciones.append("f.estatus_sat NOT LIKE 'cancelad%%'")
            condiciones.append("f.total > 0")
            condiciones.append(
                "NOT EXISTS (SELECT 1 FROM conciliaciones_bancarias c "
                "WHERE c.tipo_objetivo = 'factura' AND c.objetivo_id = f.id)"
            )
        if termino:
            patron = f"%{termino}%"
            condiciones.append(
                "(f.uuid_cfdi ILIKE %s OR f.rfc_emisor ILIKE %s OR f.nombre_emisor ILIKE %s "
                "OR f.rfc_receptor ILIKE %s OR f.nombre_receptor ILIKE %s OR f.forma_pago ILIKE %s "
                "OR f.metodo_pago ILIKE %s OR CAST(f.total AS text) ILIKE %s "
                "OR EXISTS (SELECT 1 FROM conceptos c WHERE c.factura_id = f.id AND "
                "(c.descripcion ILIKE %s OR c.clave_prod_serv ILIKE %s OR c.clave_unidad ILIKE %s)) "
                "OR EXISTS (SELECT 1 FROM complementos_pago cp JOIN doctos_pago d ON d.complemento_id = cp.id "
                "WHERE d.uuid_factura = f.uuid_cfdi AND (cp.uuid_rep ILIKE %s OR d.uuid_factura ILIKE %s)))"
            )
            parametros.extend([patron] * 13)
        filas = con.execute(
            f"""
            SELECT f.* FROM facturas f
             WHERE {' AND '.join(condiciones)}
             ORDER BY f.fecha DESC, f.creado_en DESC, f.id DESC
            """,
            parametros,
        ).fetchall()
        docs.extend(_documento_factura(f, rfc) for f in filas)

    if tipo in (None, "rep"):
        condiciones = ["(cp.rfc_emisor = %s OR cp.rfc_receptor = %s)"]
        parametros = [rfc, rfc]
        if direccion == "cobro":
            condiciones.append("cp.rfc_emisor = %s")
            parametros.append(rfc)
        elif direccion == "pago":
            condiciones.append("cp.rfc_receptor = %s")
            parametros.append(rfc)
        if moneda:
            condiciones.append("upper(trim(cp.moneda)) = %s")
            parametros.append(moneda)
        if disponible:
            condiciones.append(
                "NOT EXISTS (SELECT 1 FROM conciliaciones_bancarias c "
                "WHERE c.tipo_objetivo = 'rep' AND c.objetivo_id = cp.id)"
            )
        if termino:
            patron = f"%{termino}%"
            condiciones.append(
                "(cp.uuid_rep ILIKE %s OR cp.rfc_emisor ILIKE %s OR cp.rfc_receptor ILIKE %s "
                "OR cp.forma_pago ILIKE %s OR CAST(cp.monto_total AS text) ILIKE %s "
                "OR EXISTS (SELECT 1 FROM doctos_pago d LEFT JOIN facturas f ON f.uuid_cfdi = d.uuid_factura "
                "WHERE d.complemento_id = cp.id AND (d.uuid_factura ILIKE %s OR f.nombre_emisor ILIKE %s "
                "OR f.nombre_receptor ILIKE %s)))"
            )
            parametros.extend([patron] * 8)
        filas = con.execute(
            f"""
            SELECT cp.* FROM complementos_pago cp
             WHERE {' AND '.join(condiciones)}
             ORDER BY cp.fecha_pago DESC, cp.uuid_rep DESC
            """,
            parametros,
        ).fetchall()
        docs.extend(_documento_rep(cp, rfc) for cp in filas)

    docs.sort(key=lambda d: d["fecha"], reverse=True)
    total = len(docs)
    pagina = docs[offset: offset + limite]

    fact_ids = [d["_id"] for d in pagina if d["tipo_objetivo"] == "factura"]
    rep_ids = [d["_id"] for d in pagina if d["tipo_objetivo"] == "rep"]
    conceptos_por: dict[str, list[dict]] = {}
    if fact_ids:
        for c in con.execute(
            """
            SELECT factura_id, clave_prod_serv, clave_unidad, objeto_imp, descripcion, cantidad,
                   valor_unitario, descuento, tasa_iva, iva_exento, tasa_ieps, importe
              FROM conceptos WHERE factura_id = ANY(%s::uuid[])
             ORDER BY factura_id, id
            """,
            (fact_ids,),
        ).fetchall():
            objeto_imp = (c.get("objeto_imp") or "").strip()
            conceptos_por.setdefault(str(c["factura_id"]), []).append({
                "clave_prod_serv": c["clave_prod_serv"],
                "clave_unidad": (c.get("clave_unidad") or "").strip(),
                "objeto_imp": objeto_imp,
                "objeto_imp_desc": catalogos_sat.descripcion(catalogos_sat.OBJETO_IMP, objeto_imp),
                "descripcion": c["descripcion"],
                "cantidad": _tasa_texto(c["cantidad"]),
                "valor_unitario": _tasa_texto(c["valor_unitario"]),
                "descuento": _fmt(_centavos(c["descuento"] or 0)),
                "tasa_iva": _tasa_texto(c["tasa_iva"]),
                "iva_exento": bool(c["iva_exento"]),
                "tasa_ieps": _tasa_texto(c["tasa_ieps"]),
                "importe": _fmt(_centavos(c["importe"])),
            })

    doctos_por: dict[str, list[dict]] = {}
    if rep_ids:
        filas_doctos = con.execute(
            """
            SELECT complemento_id, uuid_factura, num_parcialidad, imp_pagado, saldo_anterior,
                   saldo_insoluto, moneda_dr, equivalencia
              FROM doctos_pago WHERE complemento_id = ANY(%s::uuid[])
             ORDER BY complemento_id, num_parcialidad, id
            """,
            (rep_ids,),
        ).fetchall()
        uuids_dr = list({d["uuid_factura"] for d in filas_doctos})
        nombres_dr: dict[str, dict] = {}
        if uuids_dr:
            for f in con.execute(
                "SELECT uuid_cfdi, nombre_emisor, nombre_receptor FROM facturas WHERE uuid_cfdi = ANY(%s)",
                (uuids_dr,),
            ).fetchall():
                nombres_dr.setdefault(f["uuid_cfdi"], {
                    "emisor": f["nombre_emisor"] or "",
                    "receptor": f.get("nombre_receptor") or "",
                })
        for d in filas_doctos:
            doctos_por.setdefault(str(d["complemento_id"]), []).append({
                "uuid_factura": d["uuid_factura"],
                "num_parcialidad": d["num_parcialidad"],
                "imp_pagado": _fmt(_centavos(d["imp_pagado"])),
                "saldo_anterior": _fmt(_centavos(d["saldo_anterior"])),
                "saldo_insoluto": _fmt(_centavos(d["saldo_insoluto"])),
                "moneda_dr": (d["moneda_dr"] or "").strip(),
                "equivalencia": _tasa_texto(d["equivalencia"]),
            })

    enlaces: dict[tuple[str, str], dict] = {}
    if fact_ids or rep_ids:
        for e in con.execute(
            """
            SELECT c.tipo_objetivo, c.objetivo_id, c.origen, c.importe_objetivo, c.diferencia,
                   c.conciliado_en, m.id AS movimiento_id, m.fecha AS mov_fecha,
                   m.tipo AS mov_tipo, m.importe AS mov_importe, m.moneda AS mov_moneda,
                   m.descripcion AS mov_descripcion, m.referencia AS mov_referencia,
                   cu.banco, cu.nombre AS cuenta_nombre, cu.cuenta
              FROM conciliaciones_bancarias c
              JOIN movimientos_bancarios m ON m.id = c.movimiento_id
              JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id
             WHERE (c.tipo_objetivo = 'factura' AND c.objetivo_id = ANY(%s::uuid[]))
                OR (c.tipo_objetivo = 'rep' AND c.objetivo_id = ANY(%s::uuid[]))
             ORDER BY c.conciliado_en, c.id
            """,
            (fact_ids, rep_ids),
        ).fetchall():
            enlaces[(e["tipo_objetivo"], str(e["objetivo_id"]))] = {
                "movimiento_id": str(e["movimiento_id"]),
                "fecha": e["mov_fecha"].isoformat(),
                "tipo": e["mov_tipo"],
                "importe": _fmt(_centavos(e["mov_importe"])),
                "moneda": (e["mov_moneda"] or "").strip(),
                "banco": e["banco"],
                "cuenta_nombre": e["cuenta_nombre"],
                "cuenta": e["cuenta"],
                "descripcion": e["mov_descripcion"],
                "referencia": e["mov_referencia"],
                "origen": e["origen"],
                "diferencia": _fmt(_centavos(e["diferencia"])),
                "conciliado_en": e["conciliado_en"].isoformat(),
            }

    for d in pagina:
        interno = d.pop("_id")
        if d["tipo_objetivo"] == "factura":
            conceptos = conceptos_por.get(interno, [])
            d["conceptos"] = conceptos
            if conceptos:
                d["descripcion"] = conceptos[0]["descripcion"]
        else:
            doctos = doctos_por.get(interno, [])
            d["doctos"] = doctos
            if doctos:
                d["descripcion"] = f"Pago de {len(doctos)} factura(s)"
            if not d.get("contraparte_nombre"):
                nombre = ""
                for doc in doctos:
                    nombres = nombres_dr.get(doc["uuid_factura"], {})
                    nombre = (nombres.get("receptor") if d["direccion"] == "cobro" else nombres.get("emisor")) or ""
                    if nombre:
                        break
                d["contraparte_nombre"] = nombre or None
        enlace = enlaces.get((d["tipo_objetivo"], interno))
        d["conciliado"] = enlace is not None
        d["conciliacion"] = enlace

    return {"total": total, "limite": limite, "offset": offset, "documentos": pagina}


def _resolver_objetivo(con, rfc: str, mov: dict, tipo_objetivo: str, objetivo_uuid: str) -> dict:
    """Valida que una factura PUE o un REP de la empresa pueda respaldarse con el movimiento."""
    uuid = str(objetivo_uuid or "").strip()
    direccion = "cobro" if mov["tipo"] == "abono" else "pago"
    moneda_mov = (mov["moneda"] or "").strip()
    if tipo_objetivo == "factura":
        objetivo = con.execute(
            """
            SELECT id, uuid_cfdi, tipo, rfc_emisor, rfc_receptor, fecha, moneda, metodo_pago, total, estatus_sat
              FROM facturas WHERE uuid_cfdi = %s
            """,
            (uuid,),
        ).fetchone()
        if not objetivo:
            raise NoEncontrado("Factura no encontrada.")
        if objetivo["tipo"] != "I":
            raise ErrorBanco("Solo las facturas de ingreso se concilian contra pagos o cobros.")
        if objetivo["estatus_sat"] == "cancelada":
            raise ConflictoBanco("La factura está cancelada y no se puede conciliar.")
        if objetivo["metodo_pago"] == "PPD":
            raise ConflictoBanco("La factura es PPD: conciliala a través de su complemento de pago (REP).")
        if objetivo["rfc_emisor"] == rfc:
            direccion_objetivo, etiqueta = "cobro", "emitida"
        elif objetivo["rfc_receptor"] == rfc:
            direccion_objetivo, etiqueta = "pago", "recibida"
        else:
            raise ErrorBanco("La factura no pertenece a la empresa.")
        if direccion_objetivo != direccion:
            raise ErrorBanco(
                f"El movimiento es un {mov['tipo']} y la factura es {etiqueta}; no corresponden."
            )
        moneda_objetivo = (objetivo["moneda"] or "").strip()
        importe_objetivo = _centavos(objetivo["total"])
        objetivo_id = objetivo["id"]
        etiqueta_objetivo = {"tipo": "factura", "uuid": objetivo["uuid_cfdi"]}
        fecha_objetivo = objetivo["fecha"]
    else:
        objetivo = con.execute(
            "SELECT id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, moneda, monto_total FROM complementos_pago WHERE uuid_rep = %s",
            (uuid,),
        ).fetchone()
        if not objetivo:
            raise NoEncontrado("Complemento de pago no encontrado.")
        if objetivo["rfc_emisor"] == rfc:
            direccion_objetivo = "cobro"
        elif objetivo["rfc_receptor"] == rfc:
            direccion_objetivo = "pago"
        else:
            raise ErrorBanco("El complemento de pago no pertenece a la empresa.")
        if direccion_objetivo != direccion:
            raise ErrorBanco(
                f"El movimiento es un {mov['tipo']} y el complemento de pago es de {direccion_objetivo}; no corresponden."
            )
        moneda_objetivo = (objetivo["moneda"] or "").strip()
        importe_objetivo = _centavos(objetivo["monto_total"])
        objetivo_id = objetivo["id"]
        etiqueta_objetivo = {"tipo": "rep", "uuid": objetivo["uuid_rep"]}
        fecha_objetivo = objetivo["fecha_pago"]
    if moneda_objetivo != moneda_mov:
        raise ErrorBanco(
            f"El documento está en {moneda_objetivo} y el movimiento en {moneda_mov}; no se comparan importes de distinta moneda."
        )
    if con.execute(
        "SELECT 1 FROM conciliaciones_bancarias WHERE tipo_objetivo = %s AND objetivo_id = %s",
        (tipo_objetivo, objetivo_id),
    ).fetchone():
        raise ConflictoBanco("Ese documento ya está respaldado por otro movimiento bancario.")
    return {
        "tipo_objetivo": tipo_objetivo,
        "objetivo_id": objetivo_id,
        "objetivo_uuid": uuid,
        "importe_c": importe_objetivo,
        "moneda": moneda_mov,
        "etiqueta": etiqueta_objetivo,
        "fecha": fecha_objetivo,
    }


def conciliar_manual(con, tenant_id, usuario_id, movimiento_id, tipo_objetivo: str, objetivo_uuid: str) -> dict:
    """Enlaza a mano un movimiento con una factura PUE o un REP de la empresa."""
    if tipo_objetivo not in ("factura", "rep"):
        raise ErrorBanco("tipo_objetivo debe ser 'factura' o 'rep'.")
    uuid = str(objetivo_uuid or "").strip()
    if not uuid:
        raise ErrorBanco("Indica el UUID de la factura o del complemento de pago.")
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise NoEncontrado("La empresa no existe.")
    rfc = empresa["rfc"]
    mov = con.execute("SELECT * FROM movimientos_bancarios WHERE id = %s", (str(movimiento_id),)).fetchone()
    if not mov:
        raise NoEncontrado("Movimiento bancario no encontrado.")
    if con.execute(
        "SELECT 1 FROM conciliaciones_bancarias WHERE movimiento_id = %s", (str(mov["id"]),)
    ).fetchone():
        raise ConflictoBanco("El movimiento ya está conciliado; desconcílialo antes de reasignarlo.")
    resuelto = _resolver_objetivo(con, rfc, mov, tipo_objetivo, uuid)
    importe_objetivo = resuelto["importe_c"]
    importe_mov = _centavos(mov["importe"])
    diferencia = importe_objetivo - importe_mov
    fila = con.execute(
        """
        INSERT INTO conciliaciones_bancarias (
            tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo,
            diferencia, conciliado_por
        ) VALUES (%s, %s, %s, %s, 'manual', %s, %s, %s)
        RETURNING id, conciliado_en
        """,
        (
            str(tenant_id), str(mov["id"]), tipo_objetivo, resuelto["objetivo_id"],
            _fmt(importe_objetivo), _fmt(diferencia), usuario_id,
        ),
    ).fetchone()
    _encolar_conciliacion(con, tenant_id, mov, tipo_objetivo, uuid, "manual")
    return {
        "id": str(fila["id"]),
        "movimiento_id": str(mov["id"]),
        "tipo_objetivo": tipo_objetivo,
        "objetivo_uuid": uuid,
        "objetivo": resuelto["etiqueta"],
        "origen": "manual",
        "importe_objetivo": _fmt(importe_objetivo),
        "importe_movimiento": _fmt(importe_mov),
        "moneda": resuelto["moneda"],
        "diferencia": _fmt(diferencia),
        "fecha_objetivo": resuelto["fecha"].isoformat(),
        "conciliado_en": fila["conciliado_en"].isoformat(),
    }


def repartir_manual(con, tenant_id, usuario_id, movimiento_id, objetivos: list[dict]) -> dict:
    """Reparte un movimiento entre varios documentos cuando la suma cuadra al centavo."""
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise NoEncontrado("La empresa no existe.")
    rfc = empresa["rfc"]
    mov = con.execute("SELECT * FROM movimientos_bancarios WHERE id = %s", (str(movimiento_id),)).fetchone()
    if not mov:
        raise NoEncontrado("Movimiento bancario no encontrado.")
    if con.execute(
        "SELECT 1 FROM conciliaciones_bancarias WHERE movimiento_id = %s", (str(mov["id"]),)
    ).fetchone():
        raise ConflictoBanco("El movimiento ya está conciliado; desconcílialo antes de repartirlo.")
    if not isinstance(objetivos, list) or len(objetivos) < 2:
        raise ErrorBanco("Indica al menos dos documentos distintos para repartir el movimiento.")
    if len(objetivos) > 50:
        raise ErrorBanco("El reparto admite como máximo 50 documentos.")
    resueltos: list[dict] = []
    vistos: set[tuple[str, str]] = set()
    for item in objetivos:
        tipo = str((item or {}).get("tipo_objetivo") or "")
        uuid = str((item or {}).get("objetivo_uuid") or "").strip()
        if tipo not in ("factura", "rep"):
            raise ErrorBanco("tipo_objetivo debe ser 'factura' o 'rep'.")
        if not uuid:
            raise ErrorBanco("Indica el UUID de cada factura o complemento de pago.")
        clave = (tipo, uuid.lower())
        if clave in vistos:
            raise ErrorBanco(f"El documento {uuid} aparece repetido en el reparto.")
        vistos.add(clave)
        resueltos.append(_resolver_objetivo(con, rfc, mov, tipo, uuid))
    importe_mov = _centavos(mov["importe"])
    suma = sum(o["importe_c"] for o in resueltos)
    if suma != importe_mov:
        raise ErrorBanco(
            f"La suma de los documentos es {_fmt(suma)} y el movimiento es {_fmt(importe_mov)}; "
            f"diferencia {_fmt(suma - importe_mov)}. El reparto solo se guarda cuando cuadra al centavo."
        )
    enlaces: list[dict] = []
    for o in resueltos:
        fila = con.execute(
            """
            INSERT INTO conciliaciones_bancarias (
                tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo,
                diferencia, conciliado_por
            ) VALUES (%s, %s, %s, %s, 'manual', %s, 0, %s)
            RETURNING id, conciliado_en
            """,
            (
                str(tenant_id), str(mov["id"]), o["tipo_objetivo"], o["objetivo_id"],
                _fmt(o["importe_c"]), usuario_id,
            ),
        ).fetchone()
        enlaces.append({
            "id": str(fila["id"]),
            "tipo_objetivo": o["tipo_objetivo"],
            "objetivo_uuid": o["objetivo_uuid"],
            "objetivo": o["etiqueta"],
            "origen": "manual",
            "importe_objetivo": _fmt(o["importe_c"]),
            "diferencia": "0.00",
            "fecha_objetivo": o["fecha"].isoformat(),
            "conciliado_en": fila["conciliado_en"].isoformat(),
        })
        _encolar_conciliacion(con, tenant_id, mov, o["tipo_objetivo"], o["objetivo_uuid"], "manual")
    return {
        "movimiento_id": str(mov["id"]),
        "importe_movimiento": _fmt(importe_mov),
        "importe_objetivo_total": _fmt(suma),
        "moneda": (mov["moneda"] or "").strip(),
        "diferencia": "0.00",
        "origen": "manual",
        "enlaces": enlaces,
    }


def desconciliar(con, movimiento_id) -> dict:
    filas = con.execute(
        """
        DELETE FROM conciliaciones_bancarias WHERE movimiento_id = %s
        RETURNING id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia
        """,
        (str(movimiento_id),),
    ).fetchall()
    if not filas:
        raise NoEncontrado("El movimiento no tiene una conciliación que quitar.")
    primera = filas[0]
    return {
        "id": str(primera["id"]),
        "movimiento_id": str(primera["movimiento_id"]),
        "tipo_objetivo": primera["tipo_objetivo"],
        "objetivo_id": str(primera["objetivo_id"]),
        "origen": primera["origen"],
        "importe_objetivo": _fmt(_centavos(primera["importe_objetivo"])),
        "diferencia": _fmt(_centavos(primera["diferencia"])),
        "total_enlaces": len(filas),
        "enlaces_eliminados": [
            {
                "id": str(f["id"]), "tipo_objetivo": f["tipo_objetivo"], "objetivo_id": str(f["objetivo_id"]),
                "origen": f["origen"], "importe_objetivo": _fmt(_centavos(f["importe_objetivo"])),
                "diferencia": _fmt(_centavos(f["diferencia"])),
            }
            for f in filas
        ],
    }


# ---------------------------------------------------------------------------
# Reporte de conciliación del periodo
# ---------------------------------------------------------------------------

def _texto_pista(mov: dict) -> str:
    return normalizar(f"{mov.get('descripcion', '')} {mov.get('referencia', '')}").upper()


def _needles_referencia(objetivo: dict) -> tuple[str, ...]:
    needles: list[str] = []
    for ref in objetivo.get("referencias", []):
        limpio = str(ref or "").strip().upper()
        if not limpio:
            continue
        needles.append(limpio)
        con_espacios = limpio.replace("-", " ")
        if con_espacios != limpio:
            needles.append(con_espacios)
        prefijo = limpio[:8]
        if len(prefijo) == 8:
            needles.append(prefijo)
    return tuple(dict.fromkeys(needles))


def _pista_por_referencia(
    mov: dict,
    objetivo: dict,
    *,
    texto: str | None = None,
    needles: tuple[str, ...] | None = None,
) -> bool:
    if texto is None:
        texto = _texto_pista(mov)
    if not texto:
        return False
    if needles is None:
        needles = _needles_referencia(objetivo)
    return any(needle in texto for needle in needles)


class _GrupoReparto:
    """Candidatos de un mismo tercero con acceso acotado por fecha e importe."""

    def __init__(self, rfc: str, items: list[tuple[int, dict]]):
        self.rfc = rfc
        self.items = items
        self._por_fecha = sorted(items, key=lambda par: (par[1]["fecha"], par[0]))
        self._fechas = [par[1]["fecha"] for par in self._por_fecha]
        self._por_importe = sorted(items, key=lambda par: (par[1]["importe_c"], par[0]))
        self._importes = [par[1]["importe_c"] for par in self._por_importe]
        self._orden_por_mov_fecha: dict[date, list[tuple[int, dict]]] = {}

    @staticmethod
    def _clave_cercania(mov_fecha: date):
        return lambda par: (
            abs((par[1]["fecha"] - mov_fecha).days),
            par[1]["importe_c"],
            par[1]["uuid"],
            par[0],
        )

    def candidatos(
        self, mov_fecha: date, importe: int, vinculados: set[tuple[str, str]]
    ) -> list[dict]:
        desde = mov_fecha - timedelta(
            days=max(VENTANA_FACTURA_PUE[0], VENTANA_REP[0])
        )
        hasta = mov_fecha + timedelta(
            days=max(VENTANA_FACTURA_PUE[1], VENTANA_REP[1])
        )
        ini = bisect_left(self._fechas, desde)
        fin = bisect_right(self._fechas, hasta)
        por_fecha = self._por_fecha[ini:fin]
        imp_ini = bisect_right(self._importes, 0)
        imp_fin = bisect_left(self._importes, importe)
        por_importe = self._por_importe[imp_ini:imp_fin]
        if len(por_fecha) <= 64 or len(por_importe) <= 64:
            base = por_fecha if len(por_fecha) <= len(por_importe) else por_importe
            grupo: list[tuple[int, dict]] = []
            for orden, objetivo in base:
                if (objetivo["tipo"], objetivo["id"]) in vinculados:
                    continue
                if not _en_ventana(objetivo, mov_fecha):
                    continue
                if objetivo["importe_c"] <= 0 or objetivo["importe_c"] >= importe:
                    continue
                grupo.append((orden, objetivo))
            grupo.sort(key=self._clave_cercania(mov_fecha))
            return [objetivo for _orden, objetivo in grupo[:MAX_CANDIDATOS_REPARTO]]
        if not por_fecha or not por_importe:
            return []
        ordenados = self._orden_por_mov_fecha.get(mov_fecha)
        if ordenados is None:
            ordenados = sorted(self.items, key=self._clave_cercania(mov_fecha))
            self._orden_por_mov_fecha[mov_fecha] = ordenados
        limite_dias = max(VENTANA_FACTURA_PUE[0], VENTANA_REP[0])
        grupo = []
        for _orden, objetivo in ordenados:
            if abs((objetivo["fecha"] - mov_fecha).days) > limite_dias:
                break
            if (objetivo["tipo"], objetivo["id"]) in vinculados:
                continue
            if not _en_ventana(objetivo, mov_fecha):
                continue
            if objetivo["importe_c"] <= 0 or objetivo["importe_c"] >= importe:
                continue
            grupo.append(objetivo)
            if len(grupo) >= MAX_CANDIDATOS_REPARTO:
                break
        return grupo


class _IndiceCandidatos:
    """Índices de candidatos para no recorrer todos por cada movimiento.

    Conserva el orden original de ``candidatos`` para que las sugerencias y los
    repartos salgan exactamente iguales que recorriendo la lista completa.
    """

    def __init__(self, candidatos: list[dict]):
        self.candidatos = candidatos
        self.needles = [_needles_referencia(o) for o in candidatos]
        self.por_dir_moneda_importe: dict[tuple[str, str, int], list[tuple[int, dict]]] = {}
        self.ref_prefijo: dict[str, list[tuple[str, int]]] = {}
        self.ref_cortas: list[tuple[str, int]] = []
        grupos_por_rfc: dict[tuple[str, str], dict[str, list[tuple[int, dict]]]] = {}
        for orden, objetivo in enumerate(candidatos):
            clave_mov = (objetivo["direccion"], objetivo["moneda"], objetivo["importe_c"])
            self.por_dir_moneda_importe.setdefault(clave_mov, []).append((orden, objetivo))
            for needle in self.needles[orden]:
                if len(needle) >= 4:
                    self.ref_prefijo.setdefault(needle[:4], []).append((needle, orden))
                else:
                    self.ref_cortas.append((needle, orden))
            clave_dir = (objetivo["direccion"], objetivo["moneda"])
            grupos_por_rfc.setdefault(clave_dir, {}).setdefault(
                objetivo["contraparte_rfc"] or "", []
            ).append((orden, objetivo))
        # Un tercero con un solo candidato nunca puede formar un reparto de 2 o más.
        self.grupos_reparto: dict[tuple[str, str], list[_GrupoReparto]] = {
            clave: [
                _GrupoReparto(rfc, grupo)
                for rfc, grupo in sorted(por_rfc.items())
                if len(grupo) >= 2
            ]
            for clave, por_rfc in grupos_por_rfc.items()
        }

    def ordenes_por_referencia(self, texto: str) -> set[int]:
        if not texto:
            return set()
        ordenes: set[int] = set()
        for needle, orden in self.ref_cortas:
            if needle in texto:
                ordenes.add(orden)
        if not self.ref_prefijo or len(texto) < 4:
            return ordenes
        vistos: set[str] = set()
        for i in range(len(texto) - 3):
            gramo = texto[i:i + 4]
            if gramo in vistos:
                continue
            vistos.add(gramo)
            for needle, orden in self.ref_prefijo.get(gramo, ()):
                if needle in texto:
                    ordenes.add(orden)
        return ordenes


def _sugerencias_para(
    mov: dict,
    candidatos: list[dict],
    vinculados: set[tuple[str, str]],
    *,
    indice: _IndiceCandidatos | None = None,
    texto: str | None = None,
) -> list[dict]:
    if indice is None:
        indice = _IndiceCandidatos(candidatos)
    direccion = "cobro" if mov["tipo"] == "abono" else "pago"
    importe = _centavos(mov["importe"])
    moneda = (mov["moneda"] or "").strip()
    if texto is None:
        texto = _texto_pista(mov)
    ordenes: set[int] = set()
    restantes = 10
    for orden, objetivo in indice.por_dir_moneda_importe.get((direccion, moneda, importe), ()):
        if (objetivo["tipo"], objetivo["id"]) in vinculados:
            continue
        if _en_ventana(objetivo, mov["fecha"]):
            ordenes.add(orden)
            restantes -= 1
            if restantes == 0:
                break
    ordenes.update(indice.ordenes_por_referencia(texto))
    salida: list[dict] = []
    for orden in sorted(ordenes):
        objetivo = indice.candidatos[orden]
        if (objetivo["tipo"], objetivo["id"]) in vinculados:
            continue
        if objetivo["direccion"] != direccion or objetivo["moneda"] != moneda:
            continue
        motivos: list[str] = []
        if objetivo["importe_c"] == importe and _en_ventana(objetivo, mov["fecha"]):
            motivos.append("importe_y_fecha")
        if _pista_por_referencia(mov, objetivo, texto=texto, needles=indice.needles[orden]):
            motivos.append("referencia")
        if not motivos:
            continue
        salida.append({
            "tipo_objetivo": objetivo["tipo"],
            "objetivo_uuid": objetivo["uuid"],
            "contraparte_rfc": objetivo["contraparte_rfc"],
            "contraparte_nombre": objetivo["contraparte_nombre"],
            "fecha": objetivo["fecha"].isoformat(),
            "importe": _fmt(objetivo["importe_c"]),
            "moneda": objetivo["moneda"],
            "coincide_importe": objetivo["importe_c"] == importe,
            "motivos": motivos,
        })
        if len(salida) >= 10:
            break
    return salida


MAX_CANDIDATOS_REPARTO = 12
MAX_REPARTOS_SUGERIDOS = 3


def _suma_alcanzable(importes: list[int], objetivo: int) -> bool:
    """Comprueba por mitades si algún subconjunto suma el importe al centavo."""
    mitad = len(importes) // 2

    def sumas(parte: list[int]) -> set[int]:
        resultado = {0}
        for valor in parte:
            resultado |= {acumulado + valor for acumulado in tuple(resultado)}
        return resultado

    izquierda = sumas(importes[:mitad])
    derecha = sumas(importes[mitad:])
    if len(izquierda) > len(derecha):
        izquierda, derecha = derecha, izquierda
    return any((objetivo - suma) in derecha for suma in izquierda)


def _repartos_sugeridos_para(
    mov: dict,
    candidatos: list[dict],
    vinculados: set[tuple[str, str]],
    *,
    indice: _IndiceCandidatos | None = None,
) -> list[dict]:
    """Busca conjuntos de 2 o más documentos del mismo tercero que sumen exacto al movimiento.

    Es una sugerencia para que una persona confirme el reparto; no se guarda sola.
    """
    if indice is None:
        indice = _IndiceCandidatos(candidatos)
    direccion = "cobro" if mov["tipo"] == "abono" else "pago"
    importe = _centavos(mov["importe"])
    moneda = (mov["moneda"] or "").strip()
    if importe <= 0:
        return []
    salida: list[dict] = []
    for grupo_base in indice.grupos_reparto.get((direccion, moneda), ()):
        grupo = grupo_base.candidatos(mov["fecha"], importe, vinculados)
        if len(grupo) < 2:
            continue
        if not _suma_alcanzable([o["importe_c"] for o in grupo], importe):
            continue
        rfc = grupo_base.rfc
        propuestas: dict[tuple[tuple[str, str], ...], dict] = {}
        for tamano in range(2, len(grupo) + 1):
            for combo in combinations(grupo, tamano):
                if sum(o["importe_c"] for o in combo) != importe:
                    continue
                clave = tuple(sorted((o["tipo"], o["uuid"]) for o in combo))
                if clave in propuestas:
                    continue
                propuestas[clave] = {
                    "importe_total": _fmt(importe),
                    "moneda": moneda,
                    "contraparte_rfc": rfc,
                    "contraparte_nombre": next(
                        (o["contraparte_nombre"] for o in combo if o.get("contraparte_nombre")), None
                    ),
                    "objetivos": [
                        {
                            "tipo_objetivo": o["tipo"],
                            "objetivo_uuid": o["uuid"],
                            "importe": _fmt(o["importe_c"]),
                            "fecha": o["fecha"].isoformat(),
                            "contraparte_rfc": o["contraparte_rfc"],
                            "contraparte_nombre": o["contraparte_nombre"],
                        }
                        for o in sorted(combo, key=lambda o: (o["fecha"], o["uuid"]))
                    ],
                }
            if len(propuestas) >= MAX_REPARTOS_SUGERIDOS:
                break
        salida.extend(propuestas.values())
        if len(salida) >= 10:
            break
    return salida[:10]


def reporte_conciliacion(con, tenant_id, anio: int, mes: int, cuenta_id=None) -> dict:
    """Reporte del mes: qué está conciliado, qué no y qué documentos no tienen respaldo."""
    inicio, fin = _intervalo_mes(anio, mes)
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise NoEncontrado("La empresa no existe.")
    rfc = empresa["rfc"]
    if cuenta_id:
        cuenta = obtener_cuenta(con, cuenta_id)
        cuentas_filas = [cuenta]
    else:
        cuentas_filas = con.execute("SELECT * FROM cuentas_bancarias ORDER BY banco, nombre, cuenta").fetchall()
    cuentas = {str(c["id"]): c for c in cuentas_filas}

    filtro_cuenta = "AND m.cuenta_id = %s" if cuenta_id else ""
    parametros: list = [inicio, fin] + ([str(cuenta_id)] if cuenta_id else [])
    filas = con.execute(
        f"""
        SELECT m.*
          FROM movimientos_bancarios m
         WHERE m.fecha BETWEEN %s AND %s {filtro_cuenta}
         ORDER BY m.fecha, m.id
        """,
        parametros,
    ).fetchall()
    enlaces_por_mov = _enlaces_por_movimiento(con, rfc, [str(f["id"]) for f in filas])
    candidatos = _objetivos_candidatos(con, rfc)
    vinculados = _vinculados(con)
    indice_candidatos = _IndiceCandidatos(candidatos)
    cache_repartos: dict[tuple[str, str, int, date], list[dict]] = {}

    conciliados: list[dict] = []
    sin_conciliar: list[dict] = []
    # Los importes se acumulan por moneda: nunca se suman pesos con dólares.
    totales: dict[str, dict] = {}
    for f in filas:
        mov = _movimiento_publico(f, cuentas[str(f["cuenta_id"])])
        importe = _centavos(f["importe"])
        moneda = (f["moneda"] or "").strip()
        t = totales.setdefault(moneda, {
            "abonos": [0, 0], "cargos": [0, 0], "conciliados": 0, "sin_conciliar": 0,
            "conciliados_importe": 0, "sin_conciliar_importe": 0, "diferencia_absoluta": 0,
        })
        t["abonos" if f["tipo"] == "abono" else "cargos"][0] += 1
        t["abonos" if f["tipo"] == "abono" else "cargos"][1] += importe
        enlaces = enlaces_por_mov.get(str(f["id"]), [])
        if enlaces:
            t["conciliados"] += 1
            t["conciliados_importe"] += importe
            t["diferencia_absoluta"] += sum(abs(_centavos(e["diferencia"])) for e in enlaces)
            conciliados.append({
                "movimiento": mov,
                "conciliacion": enlaces[0] if len(enlaces) == 1 else None,
                "conciliaciones": enlaces,
                "reparto": len(enlaces) > 1,
            })
        else:
            t["sin_conciliar"] += 1
            t["sin_conciliar_importe"] += importe
            clave_reparto = (
                "cobro" if f["tipo"] == "abono" else "pago",
                moneda, importe, f["fecha"],
            )
            repartos = cache_repartos.get(clave_reparto)
            if repartos is None:
                repartos = _repartos_sugeridos_para(
                    f, candidatos, vinculados, indice=indice_candidatos
                )
                cache_repartos[clave_reparto] = repartos
            sin_conciliar.append({
                "movimiento": mov,
                "sugerencias": _sugerencias_para(
                    f, candidatos, vinculados,
                    indice=indice_candidatos, texto=_texto_pista(f),
                ),
                "repartos_sugeridos": repartos,
            })

    # Movimientos sin conciliar de una ventana más amplia, para señalar posibles pagos de un REP o factura sin respaldo.
    margen = timedelta(days=DIAS_PARA_PARECIDOS)
    sin_conciliar_cercanos = con.execute(
        f"""
        SELECT m.*, cu.banco, cu.nombre AS cuenta_nombre, cu.cuenta AS cuenta_numero
          FROM movimientos_bancarios m
          JOIN cuentas_bancarias cu ON cu.id = m.cuenta_id
         WHERE NOT EXISTS (SELECT 1 FROM conciliaciones_bancarias c WHERE c.movimiento_id = m.id)
           AND m.fecha BETWEEN %s AND %s {filtro_cuenta}
         ORDER BY m.fecha, m.id
        """,
        [inicio - margen, fin + margen] + ([str(cuenta_id)] if cuenta_id else []),
    ).fetchall()

    parecidos_por_clave: dict[tuple[str, str, int], list[dict]] = {}
    for m in sin_conciliar_cercanos:
        clave_parecido = (
            "cobro" if m["tipo"] == "abono" else "pago",
            (m["moneda"] or "").strip(),
            _centavos(m["importe"]),
        )
        bucket = parecidos_por_clave.setdefault(clave_parecido, [])
        if len(bucket) >= 5:
            continue
        bucket.append({
            "movimiento_id": str(m["id"]), "fecha": m["fecha"].isoformat(), "tipo": m["tipo"],
            "importe": _fmt(_centavos(m["importe"])), "moneda": (m["moneda"] or "").strip(),
            "banco": m["banco"], "cuenta": m["cuenta_numero"], "cuenta_nombre": m["cuenta_nombre"],
            "descripcion": m["descripcion"],
        })

    def parecidos(direccion: str, moneda: str, importe_c: int) -> list[dict]:
        return list(parecidos_por_clave.get((direccion, moneda, importe_c), ()))

    rep_sin_respaldo: list[dict] = []
    for cp in con.execute(
        """
        SELECT id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda, monto_total
          FROM complementos_pago
         WHERE fecha_pago BETWEEN %s AND %s AND (rfc_emisor = %s OR rfc_receptor = %s)
         ORDER BY fecha_pago, uuid_rep
        """,
        (inicio, fin, rfc, rfc),
    ).fetchall():
        if ("rep", str(cp["id"])) in vinculados:
            continue
        if cp["rfc_emisor"] == rfc:
            direccion, contraparte = "cobro", cp["rfc_receptor"]
        else:
            direccion, contraparte = "pago", cp["rfc_emisor"]
        importe_c = _centavos(cp["monto_total"])
        moneda = (cp["moneda"] or "").strip()
        rep_sin_respaldo.append({
            "tipo_objetivo": "rep", "uuid": cp["uuid_rep"], "direccion": direccion,
            "fecha": cp["fecha_pago"].isoformat(), "importe": _fmt(importe_c), "moneda": moneda,
            "contraparte_rfc": contraparte, "forma_pago": cp["forma_pago"],
            "movimientos_parecidos": parecidos(direccion, moneda, importe_c),
        })

    facturas_sin_respaldo: list[dict] = []
    for f in con.execute(
        """
        SELECT id, uuid_cfdi, rfc_emisor, nombre_emisor, rfc_receptor, fecha, moneda, total, metodo_pago
          FROM facturas
         WHERE fecha BETWEEN %s AND %s AND tipo = 'I' AND estatus_sat <> 'cancelada'
           AND metodo_pago = 'PUE' AND (rfc_emisor = %s OR rfc_receptor = %s)
         ORDER BY fecha, uuid_cfdi
        """,
        (inicio, fin, rfc, rfc),
    ).fetchall():
        if ("factura", str(f["id"])) in vinculados:
            continue
        importe_c = _centavos(f["total"])
        if importe_c <= 0:
            continue
        if f["rfc_emisor"] == rfc:
            direccion, contraparte, nombre = "cobro", f["rfc_receptor"], None
        else:
            direccion, contraparte, nombre = "pago", f["rfc_emisor"], f["nombre_emisor"]
        moneda = (f["moneda"] or "").strip()
        facturas_sin_respaldo.append({
            "tipo_objetivo": "factura", "uuid": f["uuid_cfdi"], "direccion": direccion,
            "fecha": f["fecha"].isoformat(), "importe": _fmt(importe_c), "moneda": moneda,
            "contraparte_rfc": contraparte, "contraparte_nombre": nombre, "metodo_pago": "PUE",
            "movimientos_parecidos": parecidos(direccion, moneda, importe_c),
        })

    estados: list[dict] = []
    filtro_estado = "AND e.cuenta_id = %s" if cuenta_id else ""
    parametros_estado: list = [fin, inicio] + ([str(cuenta_id)] if cuenta_id else [])
    for e in con.execute(
        f"""
        SELECT e.*, c.banco, c.cuenta, c.nombre AS cuenta_nombre
          FROM extractos_bancarios e JOIN cuentas_bancarias c ON c.id = e.cuenta_id
         WHERE e.periodo_desde <= %s AND e.periodo_hasta >= %s {filtro_estado}
         ORDER BY e.periodo_desde, e.importado_en
        """,
        parametros_estado,
    ).fetchall():
        estados.append({**_extracto_publico(e), "banco": e["banco"], "cuenta": e["cuenta"], "cuenta_nombre": e["cuenta_nombre"]})
    estados_con_diferencia = [
        e["id"] for e in estados
        if isinstance(e.get("cuadre_saldo"), dict) and e["cuadre_saldo"].get("cuadra") is False
    ]

    return {
        "periodo": {
            "anio": anio, "mes": mes, "desde": inicio.isoformat(), "hasta": fin.isoformat(),
            "empresa_rfc": rfc, "empresa_nombre": empresa["nombre"],
        },
        "cuentas": [
            {"id": str(c["id"]), "banco": c["banco"], "nombre": c["nombre"], "cuenta": c["cuenta"], "moneda": (c["moneda"] or "").strip()}
            for c in cuentas_filas
        ],
        "resumen": {
            "movimientos": len(filas),
            "conciliados": len(conciliados),
            "sin_conciliar": len(sin_conciliar),
            "por_moneda": {
                moneda: {
                    "abonos": {"count": t["abonos"][0], "importe": _fmt(t["abonos"][1])},
                    "cargos": {"count": t["cargos"][0], "importe": _fmt(t["cargos"][1])},
                    "conciliados": t["conciliados"],
                    "sin_conciliar": t["sin_conciliar"],
                    "conciliados_importe": _fmt(t["conciliados_importe"]),
                    "sin_conciliar_importe": _fmt(t["sin_conciliar_importe"]),
                    "diferencia_absoluta": _fmt(t["diferencia_absoluta"]),
                    "conciliado_al_centavo": t["diferencia_absoluta"] == 0,
                }
                for moneda, t in sorted(totales.items())
            },
        },
        "conciliados": conciliados,
        "sin_conciliar": sin_conciliar,
        "rep_sin_respaldo": rep_sin_respaldo,
        "facturas_pue_sin_respaldo": facturas_sin_respaldo,
        "nota_facturas_pue": (
            "Las facturas PUE sin movimiento bancario pueden haberse pagado por un medio que no está en los estados "
            "cargados (efectivo, tarjeta, otra cuenta o banco). Es una señal para revisar, no un error."
        ),
        "estados": estados,
        "estados_con_diferencia_saldo": estados_con_diferencia,
    }
