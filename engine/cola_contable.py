"""Cola de dudas, clasificación y estado de resultados del mes (M8).

- ``preparar_periodo`` sincroniza la cola con las facturas, reglas y respuestas
  actuales: crea preguntas de clasificación para los renglones que las reglas no
  resuelven sin adivinar, crea o refresca la pregunta de contexto de vehículo
  cuando hay gastos en cuentas con contexto ``vehiculo``, cierra las que ya
  resolvió una regla o una clasificación manual y reabre las que volvieron a
  quedar pendientes.
- ``responder_pregunta`` responde una pregunta abierta: cuenta y justificación
  (con regla recordada opcional) para clasificación; unidad, placas, uso y
  responsable para el contexto de vehículo.
- ``clasificar_manual`` y ``eliminar_clasificacion_manual`` permiten corregir
  la clasificación de cualquier renglón (concepto, cabecera o ajuste) y su
  justificación escrita, que es la evidencia ante el auditor.
- ``estado_resultados`` arma el estado del mes con el detalle hasta factura,
  concepto y regla, el cuadre contra las facturas y el estado de la cola.
"""

from __future__ import annotations

import json
from decimal import Decimal

import psycopg

from contabilidad import (
    ConflictoContable,
    ErrorContabilidad,
    NoEncontrado,
    _SQL_REGLA,
    _buscar_por_id,
    _limpiar,
    _recortar,
    crear_regla,
    obtener_cuenta,
)
import contexto_gastos
from resultados import (
    a_centavos,
    armar_estado,
    clasificar_item,
    clave_pregunta,
    construir_items,
    fmt_centavos,
    intervalo_mes,
)

# ---------------------------------------------------------------------------
# Carga del periodo, estado de resultados y cola de preguntas
# ---------------------------------------------------------------------------

def _cargar_periodo(con, tenant_id, anio: int, mes: int) -> dict:
    try:
        inicio, fin = intervalo_mes(anio, mes)
    except ValueError as error:
        raise ErrorContabilidad(str(error)) from error
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ErrorContabilidad("La empresa no existe.")
    facturas = con.execute(
        """
        SELECT id, uuid_cfdi, tipo, fecha, fecha_hora, rfc_emisor, nombre_emisor, rfc_receptor,
               moneda, subtotal, descuento, total, metodo_pago, estatus_sat
          FROM facturas
         WHERE (rfc_emisor = %s OR rfc_receptor = %s)
           AND tipo IN ('I', 'E') AND estatus_sat <> 'cancelada'
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi, id
        """,
        (empresa["rfc"], empresa["rfc"], inicio, fin),
    ).fetchall()
    ids = [fila["id"] for fila in facturas]
    conceptos_por_factura: dict = {}
    overrides: dict = {}
    if ids:
        for concepto in con.execute(
            """
            SELECT id, factura_id, clave_prod_serv, descripcion, importe
              FROM conceptos WHERE factura_id = ANY(%s) ORDER BY factura_id, id
            """,
            (ids,),
        ).fetchall():
            conceptos_por_factura.setdefault(concepto["factura_id"], []).append(concepto)
        for fila in con.execute(
            """
            SELECT cm.*, u.email AS registrado_por_email, u.nombre AS registrado_por_nombre
              FROM clasificaciones_manuales cm
              LEFT JOIN usuarios u ON u.id = cm.registrado_por
             WHERE cm.factura_id = ANY(%s)
             ORDER BY cm.factura_id, cm.item_clave
            """,
            (ids,),
        ).fetchall():
            overrides[(str(fila["factura_id"]), fila["item_clave"])] = fila
    cuentas = con.execute("SELECT * FROM cuentas_contables ORDER BY codigo").fetchall()
    reglas = con.execute(_SQL_REGLA + " ORDER BY r.prioridad DESC, r.tipo, r.patron, r.id").fetchall()
    preguntas = con.execute(
        "SELECT * FROM preguntas_contables WHERE periodo_anio = %s AND periodo_mes = %s ORDER BY creada_en, id",
        (anio, mes),
    ).fetchall()
    items, excluidas, meta = construir_items(empresa["rfc"], facturas, conceptos_por_factura)
    return {
        "inicio": inicio, "fin": fin, "empresa": empresa, "cuentas": cuentas, "reglas": reglas,
        "overrides": overrides, "preguntas": preguntas, "items": items, "excluidas": excluidas, "meta": meta,
    }


def _contexto_vehiculo(preguntas: list[dict], anio: int, mes: int) -> dict | None:
    clave = f"contexto:vehiculo:{anio}:{mes}"
    for pregunta in preguntas:
        if pregunta["clave"] == clave and pregunta["estado"] == "respondida" and pregunta.get("respuesta"):
            return {
                "pregunta_id": str(pregunta["id"]),
                "estado": pregunta["estado"],
                "respuesta": pregunta["respuesta"],
                "respondida_en": pregunta["respondida_en"].isoformat() if pregunta.get("respondida_en") else None,
            }
    return None


def _exigir_periodo_abierto(con, tenant_id, anio: int, mes: int) -> None:
    """Un mes cerrado no admite cambios de cola ni clasificaciones: pide reabrir."""
    import cierre_mes

    cierre = cierre_mes.cierre_activo(con, tenant_id, anio, mes)
    if cierre:
        raise ConflictoContable(
            f"El periodo {mes:02d}/{anio} está cerrado (versión {cierre['version']}). "
            "Reabre el mes con motivo para modificar la clasificación o la cola."
        )


def calcular_estado_resultados(con, tenant_id, anio: int, mes: int) -> dict:
    """Estado de resultados recalculado con los datos vivos del periodo."""
    datos = _cargar_periodo(con, tenant_id, anio, mes)
    preguntas_abiertas = {
        pregunta["clave"]: str(pregunta["id"])
        for pregunta in datos["preguntas"]
        if pregunta["tipo"] == "clasificacion" and pregunta["estado"] == "abierta"
    }
    estado = armar_estado(
        datos["items"], datos["cuentas"], datos["reglas"], datos["overrides"],
        datos["meta"], datos["excluidas"], preguntas_abiertas,
    )
    abiertas_clasificacion = len(preguntas_abiertas)
    abiertas_contexto = sum(
        1 for pregunta in datos["preguntas"]
        if pregunta["tipo"] == "contexto" and pregunta["estado"] == "abierta"
    )
    abiertas_total = abiertas_clasificacion + abiertas_contexto
    pendientes = estado["conteos"]["pendientes"]
    estado["periodo"] = {
        "anio": anio, "mes": mes, "desde": datos["inicio"].isoformat(), "hasta": datos["fin"].isoformat(),
        "empresa_rfc": datos["empresa"]["rfc"], "empresa_nombre": datos["empresa"]["nombre"],
    }
    estado["catalogo"] = {
        "cuentas": len(datos["cuentas"]),
        "activas": sum(1 for cuenta in datos["cuentas"] if cuenta["activa"]),
    }
    estado["contexto_vehiculo"] = _contexto_vehiculo(datos["preguntas"], anio, mes)
    estado["estado_clasificacion"] = {
        "completo": pendientes == 0,
        "cola_en_cero": pendientes == 0 and abiertas_total == 0,
        "pendientes": pendientes,
        "por_regla": estado["conteos"]["por_regla"],
        "manuales": estado["conteos"]["manuales"],
        "preguntas_abiertas": abiertas_total,
        "preguntas_abiertas_clasificacion": abiertas_clasificacion,
        "preguntas_abiertas_contexto": abiertas_contexto,
    }
    return estado


def estado_resultados(con, tenant_id, anio: int, mes: int, conexion=None) -> dict:
    """Estado del mes: foto si está cerrado; borrador recalculado si está abierto.

    La forma de respuesta es la de siempre más los campos de cierre. Un mes
    abierto se recalcula como antes y se identifica como borrador.
    """
    import cierre_mes

    activo = cierre_mes.foto_activa(con, tenant_id, anio, mes)
    if activo:
        cierre = activo["cierre"]
        foto = activo["foto"]
        estado = dict(foto.get("estado_resultados") or {})
        diferencias = cierre_mes.diferencias(
            con, tenant_id, anio, mes, conexion=conexion, verificar_iva=True
        )
        estado.update(
            cierre_mes.campos_cierre_publicos(
                cierre,
                diferencias=diferencias,
                iva=foto.get("iva") or {},
                hash_verificado=cierre_mes.verificar_hash_foto(cierre, foto),
            )
        )
        estado["libro_iva_incluido"] = bool(foto.get("iva", {}).get("incluido"))
        return estado
    estado = calcular_estado_resultados(con, tenant_id, anio, mes)
    estado.update(
        {
            "cerrado": False,
            "version": None,
            "usuario": None,
            "usuario_id": None,
            "usuario_nombre": None,
            "fecha": None,
            "hash": None,
            "numero_diferencias": 0,
            "diferencias": [],
            "avisos_iva": [],
            "estado_cierre": "borrador",
            "borrador": True,
            "etiqueta": "Borrador",
            "libro_iva_incluido": False,
        }
    )
    return estado


def _pregunta_publica(fila: dict) -> dict:
    importe = fila.get("importe")
    return {
        "id": str(fila["id"]),
        "clave": fila["clave"],
        "tipo": fila["tipo"],
        "estado": fila["estado"],
        "cierre_motivo": fila.get("cierre_motivo"),
        "periodo_anio": int(fila["periodo_anio"]),
        "periodo_mes": int(fila["periodo_mes"]),
        "factura_uuid": fila.get("factura_uuid"),
        "item_clave": fila.get("item_clave"),
        "ambito": fila.get("ambito"),
        "rfc_contraparte": fila.get("rfc_contraparte"),
        "nombre_contraparte": fila.get("nombre_contraparte"),
        "clave_prod_serv": fila.get("clave_prod_serv"),
        "descripcion": fila.get("descripcion"),
        "importe": fmt_centavos(a_centavos(importe)) if importe is not None else None,
        "signo": fila.get("signo"),
        "motivo": fila.get("motivo"),
        "opciones": fila.get("opciones") or [],
        "pregunta": fila["pregunta"],
        "respuesta": fila.get("respuesta"),
        "respondida_en": fila["respondida_en"].isoformat() if fila.get("respondida_en") else None,
        "creada_en": fila["creada_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def obtener_pregunta(con, pregunta_id) -> dict:
    return _buscar_por_id(con, "preguntas_contables", pregunta_id, "Pregunta no encontrada.")


def listar_preguntas(con, *, estado: str | None = "abierta", tipo: str | None = None, anio: int | None = None, mes: int | None = None) -> list[dict]:
    if estado not in (None, "todas", "abierta", "respondida", "cerrada"):
        raise ErrorContabilidad("El estado de la pregunta debe ser abierta, respondida, cerrada o todas.")
    if tipo not in (None, "", "clasificacion", "contexto", "duplicado"):
        raise ErrorContabilidad("El tipo de pregunta debe ser clasificacion, contexto o duplicado.")
    condiciones: list[str] = []
    parametros: list = []
    if estado and estado != "todas":
        condiciones.append("estado = %s")
        parametros.append(estado)
    if tipo:
        condiciones.append("tipo = %s")
        parametros.append(tipo)
    if anio is not None:
        condiciones.append("periodo_anio = %s")
        parametros.append(anio)
    if mes is not None:
        condiciones.append("periodo_mes = %s")
        parametros.append(mes)
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    filas = con.execute(
        f"SELECT * FROM preguntas_contables{where} ORDER BY periodo_anio, periodo_mes, creada_en, id",
        tuple(parametros),
    ).fetchall()
    return [_pregunta_publica(fila) for fila in filas]


def _texto_pregunta_clasificacion(item: dict, motivo: str) -> str:
    descripcion = _recortar(item.get("descripcion") or "Sin descripción", 140)
    contraparte = item.get("nombre_contraparte") or item.get("rfc_contraparte") or "contraparte desconocida"
    rfc = item.get("rfc_contraparte") or ""
    importe = fmt_centavos(item["importe_centavos"])
    if motivo == "regla_ambigua":
        return (
            f"Hay reglas con la misma prioridad que apuntan a cuentas distintas para «{descripcion}» "
            f"de {contraparte} ({rfc}) por ${importe}. Elige la cuenta correcta o ajusta la prioridad de las reglas."
        )
    return (
        f"¿A qué cuenta contable corresponde «{descripcion}» de {contraparte} ({rfc}) por ${importe}? "
        f"Factura {item['factura_uuid']} del {item['fecha']}."
    )


def _snapshot_pregunta(item: dict, resultado: dict) -> dict:
    opciones = resultado.get("opciones") or []
    return {
        "factura_id": str(item["factura_id"]),
        "factura_uuid": item["factura_uuid"],
        "item_clave": item["item_clave"],
        "ambito": item["ambito"],
        "rfc_contraparte": item["rfc_contraparte"],
        "nombre_contraparte": item["nombre_contraparte"],
        "clave_prod_serv": item["clave_prod_serv"] or None,
        "descripcion": item["descripcion"],
        "importe": Decimal(fmt_centavos(item["importe_centavos"])),
        "signo": int(item["signo"]),
        "motivo": resultado["motivo"],
        "opciones": json.dumps(opciones, ensure_ascii=False),
        "pregunta": _texto_pregunta_clasificacion(item, resultado["motivo"]),
    }


def _insertar_pregunta_clasificacion(con, tenant_id, anio: int, mes: int, clave: str, snap: dict) -> None:
    con.execute(
        """
        INSERT INTO preguntas_contables
            (tenant_id, clave, tipo, periodo_anio, periodo_mes, estado, factura_id, factura_uuid,
             item_clave, ambito, rfc_contraparte, nombre_contraparte, clave_prod_serv, descripcion,
             importe, signo, motivo, opciones, pregunta)
        VALUES (%s, %s, 'clasificacion', %s, %s, 'abierta', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        """,
        (
            str(tenant_id), clave, anio, mes, snap["factura_id"], snap["factura_uuid"], snap["item_clave"],
            snap["ambito"], snap["rfc_contraparte"], snap["nombre_contraparte"], snap["clave_prod_serv"],
            snap["descripcion"], snap["importe"], snap["signo"], snap["motivo"], snap["opciones"], snap["pregunta"],
        ),
    )


def _actualizar_pregunta_clasificacion(con, pregunta_id, snap: dict, *, reabrir: bool) -> None:
    if reabrir:
        con.execute(
            """
            UPDATE preguntas_contables
               SET estado = 'abierta', cierre_motivo = NULL, respuesta = NULL, respondida_por = NULL,
                   respondida_en = NULL, factura_id = %s, ambito = %s, rfc_contraparte = %s,
                   nombre_contraparte = %s, clave_prod_serv = %s, descripcion = %s, importe = %s,
                   signo = %s, motivo = %s, opciones = %s::jsonb, pregunta = %s, actualizado_en = now()
             WHERE id = %s
            """,
            (
                snap["factura_id"], snap["ambito"], snap["rfc_contraparte"], snap["nombre_contraparte"],
                snap["clave_prod_serv"], snap["descripcion"], snap["importe"], snap["signo"], snap["motivo"],
                snap["opciones"], snap["pregunta"], str(pregunta_id),
            ),
        )
        return
    con.execute(
        """
        UPDATE preguntas_contables
           SET factura_id = %s, ambito = %s, rfc_contraparte = %s, nombre_contraparte = %s,
               clave_prod_serv = %s, descripcion = %s, importe = %s, signo = %s, motivo = %s,
               opciones = %s::jsonb, pregunta = %s, actualizado_en = now()
         WHERE id = %s
        """,
        (
            snap["factura_id"], snap["ambito"], snap["rfc_contraparte"], snap["nombre_contraparte"],
            snap["clave_prod_serv"], snap["descripcion"], snap["importe"], snap["signo"], snap["motivo"],
            snap["opciones"], snap["pregunta"], str(pregunta_id),
        ),
    )


def _sincronizar_preguntas_duplicado(con, tenant_id, datos: dict, existentes: dict[str, dict], resumen: dict) -> None:
    """Crea o refresca preguntas no bloqueantes de posible duplicado del mes."""
    facturas = con.execute(
        """
        SELECT id, uuid_cfdi, tipo, fecha, rfc_emisor, nombre_emisor, moneda, total, iva_trasladado
          FROM facturas
         WHERE rfc_receptor = %s AND tipo = 'I' AND estatus_sat <> 'cancelada'
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi, id
        """,
        (datos["empresa"]["rfc"], datos["inicio"], datos["fin"]),
    ).fetchall()
    grupos = contexto_gastos.grupos_duplicados(facturas)
    ids_por_uuid = {str(fila["uuid_cfdi"]): str(fila["id"]) for fila in facturas}
    claves_actuales: set[str] = set()
    for grupo in grupos:
        snap = contexto_gastos.snapshot_pregunta_duplicado(grupo)
        clave = snap["clave"]
        claves_actuales.add(clave)
        factura_uuid = snap.get("factura_uuid")
        factura_id = ids_por_uuid.get(str(factura_uuid)) if factura_uuid else None
        opciones_json = json.dumps(snap["opciones"], ensure_ascii=False)
        actual = existentes.get(clave)
        if actual is None:
            con.execute(
                """
                INSERT INTO preguntas_contables
                    (tenant_id, clave, tipo, periodo_anio, periodo_mes, estado, factura_id, factura_uuid,
                     ambito, rfc_contraparte, nombre_contraparte, descripcion, importe, signo, motivo,
                     opciones, pregunta)
                VALUES (%s, %s, 'duplicado', %s, %s, 'abierta', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                """,
                (
                    str(tenant_id), clave, datos["inicio"].year, datos["inicio"].month,
                    factura_id, factura_uuid, snap["ambito"], snap["rfc_contraparte"],
                    snap["nombre_contraparte"], snap["descripcion"], snap["importe"], snap["signo"],
                    snap["motivo"], opciones_json, snap["pregunta"],
                ),
            )
            resumen["creadas"] += 1
        elif actual["estado"] == "abierta":
            con.execute(
                """
                UPDATE preguntas_contables
                   SET factura_id = %s, factura_uuid = %s, ambito = %s, rfc_contraparte = %s,
                       nombre_contraparte = %s, descripcion = %s, importe = %s, signo = %s,
                       motivo = %s, opciones = %s::jsonb, pregunta = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (
                    factura_id, factura_uuid, snap["ambito"], snap["rfc_contraparte"],
                    snap["nombre_contraparte"], snap["descripcion"], snap["importe"], snap["signo"],
                    snap["motivo"], opciones_json, snap["pregunta"], str(actual["id"]),
                ),
            )
            resumen["actualizadas"] += 1
        elif actual["estado"] == "cerrada":
            con.execute(
                """
                UPDATE preguntas_contables
                   SET estado = 'abierta', cierre_motivo = NULL, respuesta = NULL, respondida_por = NULL,
                       respondida_en = NULL, factura_id = %s, factura_uuid = %s, ambito = %s,
                       rfc_contraparte = %s, nombre_contraparte = %s, descripcion = %s, importe = %s,
                       signo = %s, motivo = %s, opciones = %s::jsonb, pregunta = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (
                    factura_id, factura_uuid, snap["ambito"], snap["rfc_contraparte"],
                    snap["nombre_contraparte"], snap["descripcion"], snap["importe"], snap["signo"],
                    snap["motivo"], opciones_json, snap["pregunta"], str(actual["id"]),
                ),
            )
            resumen["reabiertas"] += 1
        # Si ya está respondida se conserva como historial aunque el grupo siga igual.
    for pregunta in datos["preguntas"]:
        if pregunta["tipo"] != "duplicado" or pregunta["estado"] != "abierta":
            continue
        if pregunta["clave"] in claves_actuales:
            continue
        con.execute(
            "UPDATE preguntas_contables SET estado = 'cerrada', cierre_motivo = 'no_aplica', actualizado_en = now() WHERE id = %s",
            (str(pregunta["id"]),),
        )
        resumen["cerradas"] += 1


def preparar_periodo(con, tenant_id, anio: int, mes: int) -> dict:
    """Sincroniza la cola de dudas del mes con las reglas, respuestas y facturas actuales."""
    _exigir_periodo_abierto(con, tenant_id, anio, mes)
    datos = _cargar_periodo(con, tenant_id, anio, mes)
    cuentas_por_id = {str(cuenta["id"]): cuenta for cuenta in datos["cuentas"]}
    existentes = {pregunta["clave"]: pregunta for pregunta in datos["preguntas"]}
    resumen = {"creadas": 0, "actualizadas": 0, "reabiertas": 0, "cerradas": 0}
    resultados_por_clave: dict[str, tuple[dict, dict]] = {}
    pendientes_claves: set[str] = set()

    for item in datos["items"]:
        clave_item = (str(item["factura_id"]), item["item_clave"])
        resultado = clasificar_item(item, datos["reglas"], cuentas_por_id, datos["overrides"].get(clave_item))
        clave = clave_pregunta(item)
        resultados_por_clave[clave] = (item, resultado)
        if resultado["estado"] == "clasificado":
            continue
        pendientes_claves.add(clave)
        snap = _snapshot_pregunta(item, resultado)
        actual = existentes.get(clave)
        if actual is None:
            _insertar_pregunta_clasificacion(con, tenant_id, anio, mes, clave, snap)
            resumen["creadas"] += 1
        elif actual["estado"] == "abierta":
            _actualizar_pregunta_clasificacion(con, actual["id"], snap, reabrir=False)
            resumen["actualizadas"] += 1
        elif actual["estado"] == "cerrada":
            _actualizar_pregunta_clasificacion(con, actual["id"], snap, reabrir=True)
            resumen["reabiertas"] += 1
        elif not datos["overrides"].get(clave_item):
            # Respondida pero sin clasificación manual (se borró): vuelve a la cola.
            _actualizar_pregunta_clasificacion(con, actual["id"], snap, reabrir=True)
            resumen["reabiertas"] += 1

    for pregunta in datos["preguntas"]:
        if pregunta["tipo"] != "clasificacion" or pregunta["estado"] != "abierta":
            continue
        if pregunta["clave"] in pendientes_claves:
            continue
        if pregunta["clave"] in resultados_por_clave:
            _, resultado = resultados_por_clave[pregunta["clave"]]
            motivo = "manual" if resultado.get("origen") == "manual" else "regla"
        else:
            motivo = "no_aplica"
        con.execute(
            "UPDATE preguntas_contables SET estado = 'cerrada', cierre_motivo = %s, actualizado_en = now() WHERE id = %s",
            (motivo, str(pregunta["id"])),
        )
        resumen["cerradas"] += 1

    # --- contexto de vehículo (gastos en cuentas con contexto 'vehiculo') ---
    filas_vehiculo = [
        item for item in datos["items"]
        if resultados_por_clave[clave_pregunta(item)][1]["estado"] == "clasificado"
        and resultados_por_clave[clave_pregunta(item)][1]["cuenta"].get("contexto") == "vehiculo"
    ]
    clave_contexto = f"contexto:vehiculo:{anio}:{mes}"
    actual_contexto = existentes.get(clave_contexto)
    total_contexto = sum(item["importe_centavos"] for item in filas_vehiculo)
    importe_contexto = Decimal(fmt_centavos(total_contexto))
    descripcion_contexto = f"{len(filas_vehiculo)} concepto(s) de combustible o vehículos"
    texto_contexto = (
        f"Se detectaron {len(filas_vehiculo)} concepto(s) de combustible o vehículos por ${fmt_centavos(total_contexto)} "
        f"en {anio}-{mes:02d}. Indica la unidad, las placas y el uso del vehículo para justificar el gasto."
    )
    if filas_vehiculo:
        if actual_contexto is None:
            con.execute(
                """
                INSERT INTO preguntas_contables
                    (tenant_id, clave, tipo, periodo_anio, periodo_mes, estado, motivo, importe, signo, descripcion, pregunta)
                VALUES (%s, %s, 'contexto', %s, %s, 'abierta', 'vehiculo', %s, 1, %s, %s)
                """,
                (str(tenant_id), clave_contexto, anio, mes, importe_contexto, descripcion_contexto, texto_contexto),
            )
            resumen["creadas"] += 1
        elif actual_contexto["estado"] == "abierta":
            con.execute(
                """
                UPDATE preguntas_contables
                   SET motivo = 'vehiculo', importe = %s, signo = 1, descripcion = %s, pregunta = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (importe_contexto, descripcion_contexto, texto_contexto, str(actual_contexto["id"])),
            )
            resumen["actualizadas"] += 1
        elif actual_contexto["estado"] == "cerrada":
            con.execute(
                """
                UPDATE preguntas_contables
                   SET estado = 'abierta', cierre_motivo = NULL, respuesta = NULL, respondida_por = NULL,
                       respondida_en = NULL, motivo = 'vehiculo', importe = %s, signo = 1, descripcion = %s,
                       pregunta = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (importe_contexto, descripcion_contexto, texto_contexto, str(actual_contexto["id"])),
            )
            resumen["reabiertas"] += 1
    elif actual_contexto is not None and actual_contexto["estado"] == "abierta":
        con.execute(
            "UPDATE preguntas_contables SET estado = 'cerrada', cierre_motivo = 'no_aplica', actualizado_en = now() WHERE id = %s",
            (str(actual_contexto["id"]),),
        )
        resumen["cerradas"] += 1

    _sincronizar_preguntas_duplicado(con, tenant_id, datos, existentes, resumen)

    abiertas = [
        _pregunta_publica(fila) for fila in con.execute(
            """
            SELECT * FROM preguntas_contables
             WHERE periodo_anio = %s AND periodo_mes = %s AND estado = 'abierta'
             ORDER BY creada_en, id
            """,
            (anio, mes),
        ).fetchall()
    ]
    return {
        "periodo": {
            "anio": anio, "mes": mes, "desde": datos["inicio"].isoformat(), "hasta": datos["fin"].isoformat(),
            "empresa_rfc": datos["empresa"]["rfc"], "empresa_nombre": datos["empresa"]["nombre"],
        },
        "resumen": resumen,
        "pendientes": len(pendientes_claves),
        "preguntas_abiertas": abiertas,
        "preguntas_abiertas_duplicados": sum(1 for p in abiertas if p["tipo"] == "duplicado"),
        "cola_en_cero": (
            len([p for p in abiertas if p["tipo"] != "duplicado"]) == 0
            and len(pendientes_claves) == 0
        ),
    }


# ---------------------------------------------------------------------------
# Respuestas, clasificación manual y reglas recordadas
# ---------------------------------------------------------------------------

def _cuenta_para_ambito(con, cuenta_id, ambito: str | None) -> dict:
    if not cuenta_id or not str(cuenta_id).strip():
        raise ErrorContabilidad("Indica la cuenta contable.")
    cuenta = obtener_cuenta(con, str(cuenta_id).strip())
    if not cuenta["activa"]:
        raise ErrorContabilidad(f"La cuenta {cuenta['codigo']} está inactiva; elige una cuenta activa.")
    if cuenta.get("es_agrupacion"):
        raise ErrorContabilidad(f"La cuenta {cuenta['codigo']} es de agrupación y no recibe asientos ni clasificaciones.")
    if ambito == "emitida" and cuenta["tipo"] != "ingreso":
        raise ErrorContabilidad("Una factura emitida (ingreso) solo se clasifica en cuentas de tipo ingreso.")
    if ambito == "recibida" and cuenta["tipo"] not in ("costo", "gasto"):
        raise ErrorContabilidad("Una factura recibida (gasto o costo) solo se clasifica en cuentas de tipo costo o gasto.")
    return cuenta


def _datos_regla_recordada(item: dict, cuenta_id, regla_dada, ambito: str | None = None) -> dict:
    datos: dict = {"ambito": ambito or item["ambito"], "cuenta_id": str(cuenta_id), "prioridad": 100, "activa": True}
    if regla_dada is not None:
        if not isinstance(regla_dada, dict):
            raise ErrorContabilidad("La regla recordada debe ser un objeto con tipo y patrón.")
        for clave in ("tipo", "patron", "prioridad", "nota"):
            if clave in regla_dada and regla_dada[clave] is not None:
                datos[clave] = regla_dada[clave]
        return datos
    clave_producto = (item.get("clave_prod_serv") or "").strip()
    descripcion = (item.get("descripcion") or "").strip()
    if clave_producto:
        datos["tipo"] = "clave_prod_serv"
        datos["patron"] = clave_producto
    elif descripcion and item.get("origen_item") != "cabecera" and descripcion != "Cabecera sin conceptos":
        datos["tipo"] = "descripcion"
        datos["patron"] = descripcion
    else:
        raise ErrorContabilidad(
            "Este renglón no tiene clave ni descripción propia para recordar una regla automática; "
            "responde sin recordar o indica la regla (tipo y patrón)."
        )
    return datos


def _upsert_override(con, tenant_id, usuario_id, factura_id, item_clave: str, cuenta_id, justificacion: str, pregunta_id=None) -> dict:
    # Mismo candado por empresa que actualizar_cuenta: clasificar a mano y
    # marcar la cuenta como agrupación no pueden cruzarse y dejar una
    # clasificación sobre una cuenta de agrupación (O-4).
    con.execute("SELECT pg_advisory_xact_lock(742028, hashtext(%s::text))", (str(tenant_id),))
    try:
        return con.execute(
            """
            INSERT INTO clasificaciones_manuales
                (tenant_id, factura_id, item_clave, cuenta_id, justificacion, pregunta_id, registrado_por)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, factura_id, item_clave) DO UPDATE
               SET cuenta_id = EXCLUDED.cuenta_id, justificacion = EXCLUDED.justificacion,
                   pregunta_id = COALESCE(EXCLUDED.pregunta_id, clasificaciones_manuales.pregunta_id),
                   registrado_por = EXCLUDED.registrado_por, actualizado_en = now()
            RETURNING *
            """,
            (
                str(tenant_id), str(factura_id), str(item_clave), str(cuenta_id), justificacion or "",
                str(pregunta_id) if pregunta_id else None, str(usuario_id) if usuario_id else None,
            ),
        ).fetchone()
    except psycopg.errors.CheckViolation as error:
        mensaje = getattr(error.diag, "message_primary", None) or (
            "La cuenta ya no puede recibir clasificaciones (es de agrupación o cambió de tipo)."
        )
        raise ConflictoContable(mensaje) from error


def _override_publico(con, fila: dict) -> dict:
    cuenta = con.execute(
        "SELECT id, codigo, nombre, tipo FROM cuentas_contables WHERE id = %s", (str(fila["cuenta_id"]),)
    ).fetchone()
    quien = None
    if fila.get("registrado_por"):
        usuario_fila = con.execute(
            "SELECT email, nombre FROM usuarios WHERE id = %s", (str(fila["registrado_por"]),)
        ).fetchone()
        if usuario_fila:
            quien = usuario_fila.get("nombre") or usuario_fila.get("email")
    return {
        "factura_id": str(fila["factura_id"]),
        "item_clave": fila["item_clave"],
        "cuenta_id": str(fila["cuenta_id"]),
        "cuenta_codigo": cuenta["codigo"] if cuenta else None,
        "cuenta_nombre": cuenta["nombre"] if cuenta else None,
        "cuenta_tipo": cuenta["tipo"] if cuenta else None,
        "justificacion": fila.get("justificacion") or "",
        "pregunta_id": str(fila["pregunta_id"]) if fila.get("pregunta_id") else None,
        "registrado_por": quien,
        "registrado_por_id": str(fila["registrado_por"]) if fila.get("registrado_por") else None,
        "registrado_en": (fila.get("actualizado_en") or fila.get("creado_en")).isoformat()
        if (fila.get("actualizado_en") or fila.get("creado_en")) else None,
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def _contextos_factura_por_uuid(con, factura_uuids: list[str]) -> dict[str, dict]:
    """Contexto vigente por factura (prefiere el renglón de factura, item_clave '')."""
    if not factura_uuids:
        return {}
    filas = con.execute(
        """
        SELECT *
          FROM contextos_gastos
         WHERE factura_uuid = ANY(%s)
         ORDER BY (item_clave = '') DESC, actualizado_en DESC, id
        """,
        (list(factura_uuids),),
    ).fetchall()
    mapa: dict[str, dict] = {}
    for fila in filas:
        uuid = str(fila["factura_uuid"])
        if uuid not in mapa:
            mapa[uuid] = contexto_gastos.contexto_publico(fila)
    return mapa


def listar_contextos_facturas(con, tenant_id, anio: int, mes: int) -> dict:
    """Lista las facturas con gasto de vehículo y su contexto por factura."""
    estado = calcular_estado_resultados(con, tenant_id, anio, mes)
    filas = contexto_gastos.facturas_vehiculo(estado)
    mapa = _contextos_factura_por_uuid(con, [fila["factura_uuid"] for fila in filas])
    for fila in filas:
        contexto = mapa.get(fila["factura_uuid"])
        fila["contexto"] = contexto
        fila["completo"] = bool(contexto and contexto.get("completo"))
    return {"periodo": estado["periodo"], "contextos": filas}


def guardar_contexto_factura(con, tenant_id, usuario_id, factura_uuid: str, datos: dict) -> dict:
    """Guarda o actualiza el contexto de vehículo de una factura concreta."""
    uuid_factura = str(factura_uuid or "").strip()
    if not uuid_factura:
        raise ErrorContabilidad("Indica el UUID de la factura.")
    factura = con.execute(
        "SELECT id, uuid_cfdi, fecha FROM facturas WHERE uuid_cfdi = %s", (uuid_factura,)
    ).fetchone()
    if not factura:
        raise NoEncontrado("Factura no encontrada.")
    anio, mes = factura["fecha"].year, factura["fecha"].month
    _exigir_periodo_abierto(con, tenant_id, anio, mes)
    try:
        limpio = contexto_gastos.normalizar_contexto_factura(datos)
    except ValueError as error:
        raise ErrorContabilidad(str(error)) from error
    estado = calcular_estado_resultados(con, tenant_id, anio, mes)
    filas_vehiculo = {fila["factura_uuid"] for fila in contexto_gastos.facturas_vehiculo(estado)}
    if uuid_factura not in filas_vehiculo:
        raise ErrorContabilidad("La factura no tiene gastos con contexto de vehículo en el periodo.")
    fila = con.execute(
        """
        INSERT INTO contextos_gastos
            (tenant_id, factura_id, factura_uuid, item_clave, tipo_contexto, unidad, placas, uso,
             kilometraje, responsable, nota, respondido_por, respondido_en)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (tenant_id, factura_id, item_clave) DO UPDATE SET
            factura_uuid = EXCLUDED.factura_uuid,
            tipo_contexto = EXCLUDED.tipo_contexto,
            unidad = EXCLUDED.unidad,
            placas = EXCLUDED.placas,
            uso = EXCLUDED.uso,
            kilometraje = EXCLUDED.kilometraje,
            responsable = EXCLUDED.responsable,
            nota = EXCLUDED.nota,
            respondido_por = EXCLUDED.respondido_por,
            respondido_en = now(),
            actualizado_en = now()
        RETURNING *
        """,
        (
            str(tenant_id), str(factura["id"]), uuid_factura, limpio["item_clave"],
            limpio["tipo_contexto"], limpio["unidad"], limpio["placas"], limpio["uso"],
            limpio["kilometraje"], limpio["responsable"], limpio["nota"],
            str(usuario_id) if usuario_id else None,
        ),
    ).fetchone()
    return {
        "factura_uuid": uuid_factura,
        "contexto": contexto_gastos.contexto_publico(fila),
        "periodo": {"anio": anio, "mes": mes},
    }


def responder_pregunta(con, tenant_id, usuario_id, pregunta_id, datos: dict) -> dict:
    """Responde una pregunta abierta: cuenta + justificación (y regla opcional) o contexto."""
    pregunta = obtener_pregunta(con, pregunta_id)
    _exigir_periodo_abierto(con, tenant_id, int(pregunta["periodo_anio"]), int(pregunta["periodo_mes"]))
    if pregunta["estado"] != "abierta":
        raise ConflictoContable("La pregunta ya fue respondida o está cerrada.")

    if pregunta["tipo"] == "clasificacion":
        if not pregunta.get("factura_id") or not pregunta.get("item_clave"):
            raise ErrorContabilidad("La factura de esta pregunta ya no está disponible; no se puede responder.")
        cuenta = _cuenta_para_ambito(con, datos.get("cuenta_id"), pregunta.get("ambito"))
        justificacion = _limpiar(datos.get("justificacion"), 500)
        recordar = bool(datos.get("recordar", False))
        regla_creada = None
        if recordar:
            item = {
                "ambito": pregunta["ambito"],
                "clave_prod_serv": pregunta.get("clave_prod_serv"),
                "descripcion": pregunta.get("descripcion") or "",
                "rfc_contraparte": pregunta.get("rfc_contraparte") or "",
                "origen_item": "concepto",
            }
            regla_creada = crear_regla(con, tenant_id, usuario_id, _datos_regla_recordada(item, cuenta["id"], datos.get("regla")))
        override = _upsert_override(
            con, tenant_id, usuario_id, pregunta["factura_id"], pregunta["item_clave"], cuenta["id"], justificacion, pregunta["id"]
        )
        respuesta = {
            "cuenta_id": str(cuenta["id"]),
            "cuenta_codigo": cuenta["codigo"],
            "cuenta_nombre": cuenta["nombre"],
            "justificacion": justificacion,
            "recordar": recordar,
            "regla_id": regla_creada["id"] if regla_creada else None,
        }
        fila = con.execute(
            """
            UPDATE preguntas_contables
               SET estado = 'respondida', cierre_motivo = NULL, respuesta = %s::jsonb,
                   respondida_por = %s, respondida_en = now(), actualizado_en = now()
             WHERE id = %s
            RETURNING *
            """,
            (json.dumps(respuesta, ensure_ascii=False), str(usuario_id) if usuario_id else None, str(pregunta["id"])),
        ).fetchone()
        return {"pregunta": _pregunta_publica(fila), "regla": regla_creada, "clasificacion": _override_publico(con, override)}

    if pregunta["tipo"] == "contexto":
        if str(pregunta["clave"]).startswith("contexto:vehiculo:"):
            unidad = _limpiar(datos.get("unidad"), 120)
            placas = _limpiar(datos.get("placas"), 30).upper()
            uso = _limpiar(datos.get("uso"), 200)
            if not unidad or not placas or not uso:
                raise ErrorContabilidad("Indica la unidad, las placas y el uso del vehículo.")
            respuesta = {
                "unidad": unidad,
                "placas": placas,
                "uso": uso,
                "responsable": _limpiar(datos.get("responsable"), 120),
                "nota": _limpiar(datos.get("nota"), 500),
            }
            fila = con.execute(
                """
                UPDATE preguntas_contables
                   SET estado = 'respondida', cierre_motivo = NULL, respuesta = %s::jsonb,
                       respondida_por = %s, respondida_en = now(), actualizado_en = now()
                 WHERE id = %s
                RETURNING *
                """,
                (json.dumps(respuesta, ensure_ascii=False), str(usuario_id) if usuario_id else None, str(pregunta["id"])),
            ).fetchone()
            return {"pregunta": _pregunta_publica(fila), "regla": None}
        raise ErrorContabilidad("Este tipo de pregunta de contexto todavía no se puede responder.")

    if pregunta["tipo"] == "duplicado":
        decision = _limpiar(datos.get("decision"), 30).lower()
        if decision not in ("gasto_distinto", "duplicado"):
            raise ErrorContabilidad("Elige si es un gasto distinto o un duplicado.")
        motivo = _limpiar(datos.get("motivo"), 500)
        if decision == "gasto_distinto" and not motivo:
            raise ErrorContabilidad("Explica por qué es un gasto distinto.")
        respuesta = {
            "decision": decision,
            "motivo": motivo,
            "etiqueta": "Es un gasto distinto" if decision == "gasto_distinto" else "Es duplicado, excluir",
        }
        fila = con.execute(
            """
            UPDATE preguntas_contables
               SET estado = 'respondida', cierre_motivo = NULL, respuesta = %s::jsonb,
                   respondida_por = %s, respondida_en = now(), actualizado_en = now()
             WHERE id = %s
            RETURNING *
            """,
            (json.dumps(respuesta, ensure_ascii=False), str(usuario_id) if usuario_id else None, str(pregunta["id"])),
        ).fetchone()
        return {"pregunta": _pregunta_publica(fila), "regla": None}

    raise ErrorContabilidad("Tipo de pregunta desconocido.")


def clasificar_manual(con, tenant_id, usuario_id, datos: dict) -> dict:
    """Fija a mano la cuenta de un renglón (concepto, cabecera o ajuste) de una factura."""
    factura_uuid = str(datos.get("factura_uuid") or "").strip()
    item_clave = str(datos.get("item_clave") if datos.get("item_clave") is not None else "").strip()
    if not factura_uuid:
        raise ErrorContabilidad("Indica el UUID de la factura.")
    if not item_clave:
        raise ErrorContabilidad("Indica el renglón que quieres clasificar (item_clave del detalle).")
    factura = con.execute(
        "SELECT id, uuid_cfdi, fecha FROM facturas WHERE uuid_cfdi = %s", (factura_uuid,)
    ).fetchone()
    if not factura:
        raise NoEncontrado("Factura no encontrada.")
    anio, mes = factura["fecha"].year, factura["fecha"].month
    _exigir_periodo_abierto(con, tenant_id, anio, mes)
    datos_periodo = _cargar_periodo(con, tenant_id, anio, mes)
    item = next(
        (fila for fila in datos_periodo["items"] if fila["factura_uuid"] == factura["uuid_cfdi"] and fila["item_clave"] == item_clave),
        None,
    )
    if item is None:
        raise ErrorContabilidad(
            "El renglón no existe en la factura o la factura no forma parte del estado (cancelada o en moneda extranjera)."
        )
    cuenta = _cuenta_para_ambito(con, datos.get("cuenta_id"), item["ambito"])
    justificacion = _limpiar(datos.get("justificacion"), 500)
    recordar = bool(datos.get("recordar", False))
    regla_creada = None
    if recordar:
        regla_creada = crear_regla(con, tenant_id, usuario_id, _datos_regla_recordada(item, cuenta["id"], datos.get("regla")))
    clave = clave_pregunta(item)
    existente = con.execute("SELECT * FROM preguntas_contables WHERE clave = %s", (clave,)).fetchone()
    override = _upsert_override(
        con, tenant_id, usuario_id, factura["id"], item_clave, cuenta["id"], justificacion, existente["id"] if existente else None
    )
    if existente is not None and existente["estado"] == "abierta":
        respuesta = {
            "cuenta_id": str(cuenta["id"]),
            "cuenta_codigo": cuenta["codigo"],
            "cuenta_nombre": cuenta["nombre"],
            "justificacion": justificacion,
            "recordar": recordar,
            "regla_id": regla_creada["id"] if regla_creada else None,
            "origen": "clasificacion_manual",
        }
        con.execute(
            """
            UPDATE preguntas_contables
               SET estado = 'respondida', cierre_motivo = NULL, respuesta = %s::jsonb,
                   respondida_por = %s, respondida_en = now(), actualizado_en = now()
             WHERE id = %s
            """,
            (json.dumps(respuesta, ensure_ascii=False), str(usuario_id) if usuario_id else None, str(existente["id"])),
        )
    return {
        "factura_uuid": factura["uuid_cfdi"],
        "item_clave": item_clave,
        "ambito": item["ambito"],
        "ambito_periodo": {"anio": anio, "mes": mes},
        "clasificacion": _override_publico(con, override),
        "regla": regla_creada,
    }


def eliminar_clasificacion_manual(con, tenant_id, factura_uuid: str, item_clave: str) -> dict:
    factura = con.execute(
        "SELECT id, uuid_cfdi, fecha FROM facturas WHERE uuid_cfdi = %s", (str(factura_uuid or "").strip(),)
    ).fetchone()
    if not factura:
        raise NoEncontrado("Factura no encontrada.")
    _exigir_periodo_abierto(con, tenant_id, factura["fecha"].year, factura["fecha"].month)
    fila = con.execute(
        "DELETE FROM clasificaciones_manuales WHERE factura_id = %s AND item_clave = %s RETURNING *",
        (str(factura["id"]), str(item_clave)),
    ).fetchone()
    if not fila:
        raise NoEncontrado("No hay una clasificación manual para ese renglón.")
    clave = f"clasificacion:{factura['uuid_cfdi']}:{item_clave}"
    con.execute(
        """
        UPDATE preguntas_contables
           SET estado = 'abierta', cierre_motivo = NULL, respuesta = NULL, respondida_por = NULL,
               respondida_en = NULL, actualizado_en = now()
         WHERE clave = %s AND estado = 'respondida'
        """,
        (clave,),
    )
    return {
        "ok": True,
        "factura_uuid": factura["uuid_cfdi"],
        "item_clave": str(item_clave),
        "cuenta_anterior_id": str(fila["cuenta_id"]),
    }
