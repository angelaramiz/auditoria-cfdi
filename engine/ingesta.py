"""Guarda un lote parseado en PostgreSQL, con rastro de qué entró y qué no.

Una cosa es leer el XML y otra guardarlo. Aquí se decide qué se convierte en
fila: las facturas de ingreso y egreso, sus conceptos, y los complementos de
pago con sus documentos. Un duplicado descartado no se escribe, para que no
pise el total vigente.

Requiere psycopg 3 y la base levantada.
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from uuid import UUID

try:
    import psycopg
except ImportError as error:  # pragma: no cover
    raise SystemExit('Falta el conector. Instala con: pip install "psycopg[binary]"') from error

import flujo
import webhooks
from cargador import Lote
from conceptos import sincronizar_conceptos
from configuracion import Setup
from dominio import Factura, Hallazgo
from gates import auditar
from paneles import ErrorPanel, hallazgos_con_vigencia, registrar_regreso_tras_auditoria
import segunda_revision
from repositorio import Repositorio


def _insertar_factura(cursor, tenant_id, factura: Factura) -> UUID | None:
    existente = cursor.execute(
        "SELECT uuid_cfdi FROM facturas "
        "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
        (str(tenant_id), factura.uuid),
    ).fetchone()
    uuid_guardado = factura.uuid
    if existente:
        uuid_guardado = existente["uuid_cfdi"] if isinstance(existente, dict) else existente[0]
    cursor.execute(
        """
        INSERT INTO facturas (
            tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
            nombre_receptor, fecha, fecha_hora, moneda, tipo_cambio, metodo_pago,
            forma_pago, subtotal, descuento, total, iva_trasladado, iva_retenido,
            isr_retenido, ieps, estatus_sat, uuid_relacionado, xml_hash,
            uso_cfdi, exportacion, regimen_emisor, regimen_receptor, lugar_expedicion,
            desglose_impuestos, procedencia
        ) VALUES (
            %(tenant_id)s, %(uuid_cfdi)s, %(tipo)s, %(rfc_emisor)s, %(nombre_emisor)s,
            %(rfc_receptor)s, %(nombre_receptor)s, %(fecha)s, %(fecha_hora)s, %(moneda)s,
            %(tipo_cambio)s, %(metodo_pago)s, %(forma_pago)s, %(subtotal)s, %(descuento)s,
            %(total)s, %(iva_trasladado)s, %(iva_retenido)s, %(isr_retenido)s, %(ieps)s,
            %(estatus_sat)s, %(uuid_relacionado)s, %(xml_hash)s, %(uso_cfdi)s,
            %(exportacion)s, %(regimen_emisor)s, %(regimen_receptor)s, %(lugar_expedicion)s,
            %(desglose_impuestos)s, %(procedencia)s
        )
        ON CONFLICT (tenant_id, uuid_cfdi) DO UPDATE SET
            -- Un XML es la única fuente fiscal autoritativa: al llegar sobre
            -- una hoja/PDF/CSV reemplaza todos los datos fiscales, incluidos
            -- tipo, fecha, RFC, moneda, método y forma de pago. Un documento
            -- no XML nunca pisa una fila que ya tiene XML (el WHERE de abajo
            -- lo impide y, si ocurriera una carrera, se conserva el XML).
            tipo            = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.tipo ELSE facturas.tipo END,
            rfc_emisor      = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.rfc_emisor ELSE facturas.rfc_emisor END,
            nombre_emisor   = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.nombre_emisor ELSE facturas.nombre_emisor END,
            rfc_receptor    = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.rfc_receptor ELSE facturas.rfc_receptor END,
            nombre_receptor = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.nombre_receptor ELSE COALESCE(NULLIF(EXCLUDED.nombre_receptor, ''), facturas.nombre_receptor) END,
            fecha           = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.fecha ELSE facturas.fecha END,
            fecha_hora      = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.fecha_hora ELSE COALESCE(EXCLUDED.fecha_hora, facturas.fecha_hora) END,
            moneda          = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.moneda ELSE facturas.moneda END,
            tipo_cambio     = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.tipo_cambio ELSE facturas.tipo_cambio END,
            metodo_pago     = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.metodo_pago ELSE facturas.metodo_pago END,
            forma_pago      = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.forma_pago ELSE facturas.forma_pago END,
            subtotal        = EXCLUDED.subtotal,
            descuento       = EXCLUDED.descuento,
            total           = EXCLUDED.total,
            iva_trasladado  = EXCLUDED.iva_trasladado,
            iva_retenido    = EXCLUDED.iva_retenido,
            isr_retenido    = EXCLUDED.isr_retenido,
            ieps            = EXCLUDED.ieps,
            -- Un XML no debe borrar el estatus confirmado por el SAT
            -- (cancelada, no encontrada): si hay una consulta guardada en
            -- sat_estatus_cfdi, esa manda. Sólo se descarta el estatus que
            -- vino de una hoja sin consulta SAT; al reimportar un XML ya
            -- existente también se conserva un estatus no vigente.
            estatus_sat     = CASE
                WHEN EXCLUDED.procedencia = 'xml' THEN COALESCE(
                    (
                        SELECT CASE lower(se.estado)
                            WHEN 'cancelado' THEN 'cancelada'
                            WHEN 'cancelada' THEN 'cancelada'
                            WHEN 'no_encontrado' THEN 'no_encontrada'
                            WHEN 'no_encontrada' THEN 'no_encontrada'
                            ELSE se.estado
                        END
                          FROM sat_estatus_cfdi se
                         WHERE se.tenant_id = facturas.tenant_id
                           AND se.factura_id = facturas.id
                         ORDER BY se.consultado_en DESC, se.id DESC
                         LIMIT 1
                    ),
                    CASE
                        WHEN lower(COALESCE(facturas.procedencia, '')) = 'xml'
                             AND EXCLUDED.estatus_sat = 'vigente'
                             AND facturas.estatus_sat <> 'vigente'
                        THEN facturas.estatus_sat
                        ELSE EXCLUDED.estatus_sat
                    END
                )
                ELSE CASE
                    WHEN EXCLUDED.estatus_sat = 'vigente' AND facturas.estatus_sat <> 'vigente'
                    THEN facturas.estatus_sat
                    ELSE EXCLUDED.estatus_sat
                END
            END,
            xml_hash        = EXCLUDED.xml_hash,
            -- Un documento sin XML (PDF/Excel) no borra las claves ya guardadas.
            uso_cfdi        = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.uso_cfdi ELSE COALESCE(NULLIF(EXCLUDED.uso_cfdi, ''), facturas.uso_cfdi) END,
            exportacion     = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.exportacion ELSE COALESCE(NULLIF(EXCLUDED.exportacion, ''), facturas.exportacion) END,
            regimen_emisor  = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.regimen_emisor ELSE COALESCE(NULLIF(EXCLUDED.regimen_emisor, ''), facturas.regimen_emisor) END,
            regimen_receptor = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.regimen_receptor ELSE COALESCE(NULLIF(EXCLUDED.regimen_receptor, ''), facturas.regimen_receptor) END,
            lugar_expedicion = CASE WHEN EXCLUDED.procedencia = 'xml' THEN EXCLUDED.lugar_expedicion ELSE COALESCE(NULLIF(EXCLUDED.lugar_expedicion, ''), facturas.lugar_expedicion) END,
            desglose_impuestos = EXCLUDED.desglose_impuestos,
            procedencia = EXCLUDED.procedencia
        WHERE EXCLUDED.procedencia = 'xml'
           OR lower(COALESCE(facturas.procedencia, '')) <> 'xml'
        RETURNING id
        """,
        {
            "tenant_id": str(tenant_id),
            "uuid_cfdi": uuid_guardado,
            "tipo": factura.tipo or "I",
            "rfc_emisor": factura.rfc_emisor,
            "nombre_emisor": factura.nombre_emisor,
            "rfc_receptor": factura.rfc_receptor,
            "nombre_receptor": factura.nombre_receptor,
            "fecha": factura.fecha,
            "fecha_hora": factura.fecha_hora,
            "moneda": factura.moneda or "MXN",
            "tipo_cambio": factura.tipo_cambio,
            "metodo_pago": factura.metodo_pago or "PUE",
            "forma_pago": factura.forma_pago or "99",
            "subtotal": factura.sub_total,
            "descuento": factura.descuento,
            "total": factura.total,
            "iva_trasladado": factura.iva_trasladado,
            "iva_retenido": factura.iva_retenido,
            "isr_retenido": factura.isr_retenido,
            "ieps": factura.ieps,
            "estatus_sat": factura.estatus_sat,
            "uuid_relacionado": factura.uuid_relacionado,
            "xml_hash": factura.hash_xml or None,
            "uso_cfdi": factura.uso_cfdi or "",
            "exportacion": factura.exportacion or "",
            "regimen_emisor": factura.regimen_emisor or "",
            "regimen_receptor": factura.regimen_receptor or "",
            "lugar_expedicion": (factura.lugar_expedicion or "")[:5],
            "desglose_impuestos": bool(factura.conceptos) and factura.procedencia == "xml",
            "procedencia": factura.procedencia or "xml",
        },
    )
    fila = cursor.fetchone()
    if fila:
        return fila[0]
    existente = cursor.execute(
        "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
        (str(tenant_id), uuid_guardado),
    ).fetchone()
    return existente[0] if existente else None


def _guardar_conceptos(cursor, tenant_id, factura_id, factura: Factura) -> int:
    """Sincroniza los conceptos conservando ids de los que no cambiaron.

    Un CFDI sustituido puede cambiar sus líneas. La reconciliación vive en
    ``conceptos.py`` y es la misma que usa el puente: los conceptos idénticos
    conservan su id (y su clasificación manual); los cambiados se reemplazan
    por filas nuevas y vuelven a la cola de dudas.
    """
    resultado = sincronizar_conceptos(cursor, tenant_id, factura_id, factura.conceptos)
    return int(resultado["total"])


def _guardar_complementos(cursor, tenant_id, resultado, empresa_nombre: str | None = None) -> tuple[int, int]:
    guardados = 0
    webhooks_creados = 0
    for rep in resultado.complementos:
        if not rep.uuid:
            continue
        fechas = [d.isoformat() for d in (getattr(rep, "fechas_pago", None) or ([rep.fecha_pago] if rep.fecha_pago else []))]
        cursor.execute(
            """
            INSERT INTO complementos_pago (
                tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago,
                forma_pago, moneda, tipo_cambio, monto_total, fechas_pago
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (tenant_id, uuid_rep) DO UPDATE SET
                monto_total = EXCLUDED.monto_total,
                fecha_pago  = EXCLUDED.fecha_pago,
                fechas_pago = EXCLUDED.fechas_pago
            RETURNING id
            """,
            (
                str(tenant_id),
                rep.uuid,
                rep.rfc_emisor,
                rep.rfc_receptor,
                rep.fecha_pago,
                rep.forma_pago,
                rep.moneda,
                rep.tipo_cambio,
                rep.monto_total_pagos,
                __import__("json").dumps(fechas),
            ),
        )
        complemento_id = cursor.fetchone()[0]
        cursor.execute("DELETE FROM doctos_pago WHERE complemento_id = %s", (str(complemento_id),))
        for docto in rep.doctos:
            cursor.execute(
                """
                INSERT INTO doctos_pago (
                    tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia,
                    num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(tenant_id),
                    str(complemento_id),
                    docto.uuid,
                    docto.moneda_dr,
                    docto.equivalencia_dr,
                    docto.num_parcialidad,
                    docto.imp_pagado,
                    docto.saldo_anterior,
                    docto.saldo_insoluto,
                ),
            )
        webhooks_creados += webhooks.encolar_complemento(cursor, str(tenant_id), rep, empresa_nombre)
        guardados += 1
    return guardados, webhooks_creados


def _guardar_auditoria(cursor, tenant_id, factura_id, revision) -> tuple[int, UUID]:
    """Guarda la foto de la última auditoría de la factura con sus hallazgos."""
    auditoria_id = cursor.execute(
        """
        INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id
        """,
        (str(tenant_id), str(factura_id), revision.estado, revision.cuenta, revision.total),
    ).fetchone()[0]
    guardados = 0
    for gate in revision.gates:
        for h in gate.hallazgos:
            cursor.execute(
                """
                INSERT INTO hallazgos (
                    tenant_id, auditoria_id, gate, codigo, gravedad, mensaje,
                    esperado, encontrado, causante, accion
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(tenant_id),
                    str(auditoria_id),
                    gate.codigo,
                    h.codigo,
                    h.gravedad,
                    h.mensaje,
                    h.esperado,
                    h.encontrado,
                    h.causante,
                    h.accion,
                ),
            )
            guardados += 1
    return guardados, auditoria_id


def _datos_evento_factura(resultado, factura) -> dict:
    """Datos mínimos para que el tablero pinte la ficha desde la recepción."""
    datos: dict = {"archivo": resultado.nombre}
    if factura is not None:
        datos.update(
            {
                "uuid_cfdi": factura.uuid,
                "tipo": factura.tipo or "I",
                "nombre_emisor": factura.nombre_emisor,
                "rfc_emisor": factura.rfc_emisor,
                "total": str(factura.total) if factura.total is not None else "",
                "moneda": factura.moneda or "MXN",
                "fecha": str(factura.fecha) if factura.fecha is not None else "",
            }
        )
    return datos


def _eventos_de_revision(observador, uuid_cfdi: str, revision, resultado) -> None:
    """Registra cada puerta y el dictamen con el resultado real de la auditoría."""
    datos_base = _datos_evento_factura(resultado, resultado.factura)
    for gate in revision.gates:
        if gate.estado != "PASA":
            estado = "bloqueo"
        elif gate.hallazgos:
            estado = "alerta"
        else:
            estado = "ok"
        detalle = gate.hallazgos[0].mensaje if gate.hallazgos else "Sin observaciones"
        observador.evento(
            gate.codigo.lower(),
            estado,
            uuid_cfdi=uuid_cfdi,
            etiqueta=gate.nombre,
            detalle=detalle,
            datos={
                **datos_base,
                "gate": gate.codigo,
                "hallazgos": [
                    {"codigo": h.codigo, "gravedad": h.gravedad, "mensaje": h.mensaje}
                    for h in gate.hallazgos
                ],
            },
        )
    bloqueos = sum(1 for h in revision.hallazgos if h.gravedad == "BLOQUEO")
    alertas = sum(1 for h in revision.hallazgos if h.gravedad == "ALERTA")
    if revision.estado != "LISTO":
        estado_dictamen = "excepcion"
    elif alertas:
        estado_dictamen = "alerta"
    else:
        estado_dictamen = "ok"
    observador.evento(
        "dictamen",
        estado_dictamen,
        uuid_cfdi=uuid_cfdi,
        etiqueta="Dictamen",
        detalle=f"{revision.estado} · {bloqueos} bloqueo(s), {alertas} alerta(s)",
        datos={
            **datos_base,
            "dictamen": revision.estado,
            "cuenta": revision.cuenta,
            "bloqueos": bloqueos,
            "alertas": alertas,
        },
    )


def _completar_contexto_guardado(cursor, tenant_id, contexto):
    """Suma al contexto del lote lo ya guardado en la empresa (N7).

    Una reimportación de XML no debe olvidar la OC aprobada, los pagos o los
    complementos que ya viven en la base y que la cadena de puertas necesita
    para conciliar igual que un reproceso.
    """
    from decimal import Decimal

    from dominio import ComplementoPago, Cotizacion, DoctoRelacionado, Pago

    tenant = str(tenant_id)
    empresa = cursor.execute("SELECT rfc FROM tenants WHERE id = %s", (tenant,)).fetchone()
    if empresa and getattr(contexto, "rfc_empresa", None) in (None, ""):
        contexto.rfc_empresa = empresa[0]
    for fila in cursor.execute(
        "SELECT uuid_factura, folio, rfc_proveedor, monto, aprobada FROM cotizaciones "
        "WHERE tenant_id = %s ORDER BY id",
        (tenant,),
    ).fetchall():
        contexto.cotizaciones.setdefault(
            fila[0],
            Cotizacion(
                folio=fila[1],
                rfc_proveedor=fila[2],
                monto=Decimal(str(fila[3])),
                aprobada=bool(fila[4]),
            ),
        )
    for fila in cursor.execute(
        "SELECT uuid_factura, monto, fecha, referencia FROM pagos "
        "WHERE tenant_id = %s ORDER BY id",
        (tenant,),
    ).fetchall():
        contexto.pagos.append(
            Pago(
                uuid_factura=fila[0],
                monto=Decimal(str(fila[1])),
                fecha=fila[2],
                referencia=fila[3] or "",
            )
        )
    existentes = {str(c.uuid).lower() for c in contexto.complementos if getattr(c, "uuid", None)}
    for comp in cursor.execute(
        "SELECT id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda, "
        "tipo_cambio, monto_total, fechas_pago FROM complementos_pago WHERE tenant_id = %s "
        "ORDER BY fecha_pago, uuid_rep",
        (tenant,),
    ).fetchall():
        if str(comp[1]).lower() in existentes:
            continue
        doctos = cursor.execute(
            "SELECT uuid_factura, moneda_dr, equivalencia, num_parcialidad, imp_pagado, "
            "saldo_anterior, saldo_insoluto FROM doctos_pago "
            "WHERE tenant_id = %s AND complemento_id = %s ORDER BY id",
            (tenant, str(comp[0])),
        ).fetchall()
        contexto.complementos.append(
            ComplementoPago(
                uuid=comp[1],
                rfc_emisor=comp[2],
                rfc_receptor=comp[3],
                fecha_pago=comp[4],
                forma_pago=str(comp[5]),
                moneda=str(comp[6]),
                tipo_cambio=Decimal(str(comp[7] or 1)),
                monto_total_pagos=Decimal(str(comp[8] or 0)),
                fechas_pago=(
                    [date.fromisoformat(str(f)) for f in comp[9]]
                    if isinstance(comp[9], list) and comp[9] else [comp[4]]
                ),
                doctos=[
                    DoctoRelacionado(
                        uuid=d[0],
                        moneda_dr=str(d[1]),
                        equivalencia_dr=Decimal(str(d[2] or 1)),
                        num_parcialidad=int(d[3]),
                        imp_pagado=Decimal(str(d[4] or 0)),
                        saldo_anterior=Decimal(str(d[5] or 0)),
                        saldo_insoluto=Decimal(str(d[6] or 0)),
                    )
                    for d in doctos
                ],
            )
        )
    return contexto


def _periodos_lote(lote: Lote) -> list[tuple[int, int]]:
    periodos: set[tuple[int, int]] = set()
    for resultado in lote.resultados:
        factura = getattr(resultado, "factura", None)
        fecha = getattr(factura, "fecha", None) if factura is not None else None
        if fecha is not None:
            periodos.add((int(fecha.year), int(fecha.month)))
    return sorted(periodos)


def _bloquear_periodos_cambio(conexion, tenant_id: str, periodos: list[tuple[int, int]]) -> None:
    """Candados compartidos por periodo, sostenidos hasta el commit del lote."""
    import puente_cierre

    for anio, mes in sorted(periodos):
        puente_cierre.bloquear_cambio_periodo(conexion, tenant_id, anio, mes)


def _clave_importacion_tenant(tenant_id: str) -> int:
    digest = hashlib.sha256(f"auditoria_importacion_tenant:{tenant_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _preparar_escritura_lote(
    conexion, tenant_id, lote: Lote
) -> tuple[dict[tuple[int, int], dict[str, str]], dict[str, tuple[int, int]]]:
    """Candados de escritura y periodos bloqueados del lote.

    En Auditoría se serializan las importaciones de una misma empresa con un
    candado de transacción para que una hoja y un XML simultáneos no se pisen,
    y se toman los candados compartidos de todos los periodos afectados: los
    nuevos del lote y los anteriores de las filas que serán reemplazadas. Un
    periodo cerrado o con constancia no tumba los demás archivos: se devuelve
    como bloqueado para marcarlo como tardío sin tocar ese mes.
    """
    import servicio

    periodos_nuevos = _periodos_lote(lote)
    if servicio.es_contabilidad():
        if periodos_nuevos:
            import cierre_mes

            cierre_mes.bloquear_lectura_cierre(conexion, tenant_id, periodos_nuevos)
        return {}, {}
    if not periodos_nuevos and not any(getattr(r, "factura", None) for r in lote.resultados):
        return {}, {}
    import puente_cierre

    conexion.execute("SELECT pg_advisory_xact_lock(%s)", (_clave_importacion_tenant(str(tenant_id)),))
    uuids = sorted({
        str(r.factura.uuid).lower()
        for r in lote.resultados
        if getattr(r, "factura", None) is not None and getattr(r.factura, "uuid", None)
    })
    viejos: dict[str, tuple[int, int]] = {}
    periodos_anteriores: set[tuple[int, int]] = set()
    if uuids:
        filas = conexion.execute(
            "SELECT lower(uuid_cfdi) AS uuid, fecha FROM facturas "
            "WHERE tenant_id = %s AND lower(uuid_cfdi) = ANY(%s::text[])",
            (str(tenant_id), uuids),
        ).fetchall()
        for fila in filas:
            uuid_fila = fila["uuid"] if isinstance(fila, dict) else fila[0]
            fecha_fila = fila["fecha"] if isinstance(fila, dict) else fila[1]
            if fecha_fila is not None:
                periodo = (int(fecha_fila.year), int(fecha_fila.month))
                viejos[str(uuid_fila).lower()] = periodo
                periodos_anteriores.add(periodo)
    periodos = sorted(set(periodos_nuevos) | periodos_anteriores)
    _bloquear_periodos_cambio(conexion, tenant_id, periodos)
    bloqueados: dict[tuple[int, int], dict[str, str]] = {}
    for anio, mes in periodos:
        local = puente_cierre._estado_local(conexion, tenant_id, anio, mes)
        aviso = puente_cierre._aviso_local(conexion, tenant_id, anio, mes)
        if (local and local.get("estado") == "cerrado") or (aviso and aviso.get("estado") == "cerrado"):
            bloqueados[(anio, mes)] = {
                "codigo": "periodo_cerrado",
                "motivo": (
                    f"Periodo {mes:02d}/{anio} cerrado en Contabilidad; la factura queda tardía "
                    "y no se guarda en el mes cerrado."
                ),
            }
            continue
        if puente_cierre._tabla_existe(conexion, "flujo_cierre_constancias"):
            activa = conexion.execute(
                "SELECT 1 FROM flujo_cierre_constancias "
                "WHERE tenant_id = %s AND anio = %s AND mes = %s "
                "  AND estado = 'vigente' AND expira_en > now() LIMIT 1",
                (str(tenant_id), int(anio), int(mes)),
            ).fetchone()
            if activa:
                # A1 sigue vigente: mientras hay una constancia de cierre en
                # curso no entra ninguna carga en ese periodo; se rechaza el
                # lote completo en vez de dejarlo pasar como tardío.
                raise ErrorPanel(
                    "Hay un cierre de mes en curso para este periodo en Contabilidad; "
                    "espera a que termine antes de ajustar o reprocesar.",
                    409,
                    "cierre_en_curso",
                )
    return bloqueados, viejos


def _marcar_tardias(
    lote: Lote,
    bloqueados: dict[tuple[int, int], dict[str, str]],
    viejos: dict[str, tuple[int, int]],
) -> list[dict[str, str]]:
    """Marca facturas de periodos bloqueados como tardías sin escribir en ellos."""
    if not bloqueados:
        return []
    tardias: list[dict[str, str]] = []
    for resultado in lote.resultados:
        factura = getattr(resultado, "factura", None)
        if factura is None or not getattr(factura, "uuid", None) or not getattr(factura, "fecha", None):
            continue
        if resultado.descartado:
            continue
        periodos = [(int(factura.fecha.year), int(factura.fecha.month))]
        anterior = viejos.get(str(factura.uuid).lower())
        if anterior is not None and anterior not in periodos:
            periodos.append(anterior)
        motivo_info = None
        periodo_info = periodos[0]
        for periodo in periodos:
            if periodo in bloqueados:
                motivo_info = bloqueados[periodo]
                periodo_info = periodo
                break
        if motivo_info is None:
            continue
        motivo = motivo_info["motivo"]
        codigo = motivo_info.get("codigo") or "periodo_cerrado"
        resultado.tardia = motivo
        resultado.descartado = f"tardía: {motivo}"
        resultado.hallazgos.append(
            Hallazgo(
                "PERIODO_CERRADO_TARDIA" if codigo == "periodo_cerrado" else "CIERRE_EN_CURSO_TARDIA",
                "INFO",
                motivo,
                "periodo abierto",
                f"{periodo_info[1]:02d}/{periodo_info[0]}",
                "sistema",
                "no se guarda en el mes; espera su reapertura o carga en un periodo abierto",
            )
        )
        tardias.append({
            "nombre": resultado.nombre,
            "uuid_cfdi": factura.uuid,
            "fecha": factura.fecha.isoformat(),
            "codigo": codigo,
            "motivo": motivo,
        })
    return tardias


def _descartar_documentos_sobre_xml_guardado(cursor, tenant_id: str, lote: Lote) -> int:
    """Un documento sin XML no pisa una factura que ya tiene XML guardado.

    La copia queda como rastro descartado en la importación. Solo un XML puede
    actualizar los datos fiscales de una factura con XML (o de procedencia
    desconocida, que se trata conservadoramente como XML).
    """
    descartados = 0
    for resultado in lote.resultados:
        factura = resultado.factura
        if not factura or not factura.uuid or resultado.descartado:
            continue
        if resultado.meta.origen == "xml" or getattr(factura, "procedencia", None) == "xml":
            continue
        fila = cursor.execute(
            "SELECT id, procedencia, total, xml_hash FROM facturas "
            "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) LIMIT 1",
            (str(tenant_id), factura.uuid),
        ).fetchone()
        if not fila:
            continue
        procedencia_col = fila["procedencia"] if isinstance(fila, dict) else fila[1]
        total_col = fila["total"] if isinstance(fila, dict) else fila[2]
        if str(procedencia_col or "").strip().lower() not in ("", "xml"):
            continue
        resultado.descartado = "mismo CFDI que el XML timbrado ya guardado"
        resultado.hallazgos.append(
            Hallazgo(
                "DOC_DUPLICADO_XML", "INFO",
                "El documento no es XML y ya existe el CFDI con XML timbrado; se conserva el XML sin modificar sus datos.",
                "XML timbrado", f"{resultado.nombre} ({resultado.meta.origen})",
                "sistema", "",
            )
        )
        try:
            diferencia = abs(factura.total - Decimal(str(total_col)))
        except Exception:  # noqa: BLE001 - solo es un aviso adicional
            diferencia = Decimal("0")
        if diferencia > Decimal("0.01"):
            resultado.hallazgos.append(
                Hallazgo(
                    "DOC_TOTAL_DISTINTO_XML", "BLOQUEO",
                    "El documento y su XML guardado no coinciden en el total.",
                    f"${total_col}", f"${factura.total}",
                    "interno",
                    "corregir la captura o reimportar el XML del SAT",
                )
            )
        descartados += 1
    return descartados


def guardar_lote(
    repo: Repositorio,
    tenant_id: str | UUID,
    lote: Lote,
    setup: Setup | None = None,
    *,
    observador=None,
    empresa_nombre: str | None = None,
) -> dict[str, object]:
    """Escribe el lote y devuelve un resumen de lo que quedó en la base.

    Además de facturas y conceptos guarda la auditoría de la cadena de seis
    puertas y sus hallazgos, para que la API pueda mostrar la bandeja y el
    detalle trazable sin recalcular nada. Si se pasa un ``observador`` de
    flujo, registra cada etapa de las facturas para el tablero en vivo y crea
    los avisos a los responsables que correspondan.
    """
    resumen = lote.resumen
    contexto = None
    setup = setup or Setup()
    facturas = 0
    conceptos = 0
    complementos = 0
    auditorias = 0
    hallazgos = 0
    avisos = 0
    webhooks_encolados = 0

    with repo.sesion(tenant_id) as conexion:
        bloqueados, viejos = _preparar_escritura_lote(conexion, tenant_id, lote)
        tardias = _marcar_tardias(lote, bloqueados, viejos)
        with conexion.cursor() as cursor:
            _descartar_documentos_sobre_xml_guardado(cursor, tenant_id, lote)
            resumen = lote.resumen
            contexto = _completar_contexto_guardado(cursor, tenant_id, lote.contexto())
            cursor.execute(
                """
                INSERT INTO importaciones (
                    tenant_id, origen, archivos, aceptados, observados, bloqueados, rechazados
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    str(tenant_id),
                    lote.origen,
                    resumen["archivos"],
                    resumen["aceptados"],
                    resumen["observados"],
                    resumen["bloqueados"],
                    resumen["rechazados"],
                ),
            )
            importacion_id = cursor.fetchone()[0]

            for resultado in lote.resultados:
                factura = resultado.factura
                uuid_cfdi = factura.uuid if factura is not None and factura.uuid else None
                if observador is not None:
                    observador.evento(
                        "recepcion",
                        "ok",
                        uuid_cfdi=uuid_cfdi,
                        etiqueta=resultado.nombre,
                        detalle="Archivo recibido",
                        datos=_datos_evento_factura(resultado, factura),
                    )
                cursor.execute(
                    """
                    INSERT INTO importacion_archivos (
                        tenant_id, importacion_id, nombre, sha256, estado,
                        uuid_cfdi, codigos, motivo
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(tenant_id),
                        str(importacion_id),
                        resultado.nombre,
                        resultado.sha256,
                        "TARDIA" if getattr(resultado, "tardia", "") else resultado.estado,
                        resultado.factura.uuid if resultado.factura and resultado.factura.uuid else resultado.meta.uuid or None,
                        [h.codigo for h in resultado.hallazgos],
                        getattr(resultado, "tardia", "")
                        or resultado.descartado
                        or (resultado.bloqueos[0].mensaje if resultado.bloqueos else None),
                    ),
                )
                if observador is not None:
                    datos_lectura = _datos_evento_factura(resultado, factura)
                    if getattr(resultado, "tardia", ""):
                        estado_lectura, detalle_lectura = "omitido", f"Tardía: {resultado.tardia}"
                    elif resultado.descartado:
                        estado_lectura, detalle_lectura = "omitido", f"Descartado: {resultado.descartado}"
                    elif factura is not None and uuid_cfdi:
                        estado_lectura = "ok"
                        detalle_lectura = (
                            f"{factura.tipo or 'I'} · {factura.nombre_emisor or factura.rfc_emisor} · "
                            f"{factura.total} {factura.moneda or 'MXN'}"
                        )
                    elif resultado.complementos:
                        estado_lectura, detalle_lectura = "ok", "Complemento de pago reconocido"
                    elif resultado.bloqueos:
                        estado_lectura, detalle_lectura = "bloqueo", resultado.bloqueos[0].mensaje
                    else:
                        estado_lectura, detalle_lectura = "error", "Archivo rechazado por el lector"
                    observador.evento(
                        "lectura",
                        estado_lectura,
                        uuid_cfdi=uuid_cfdi,
                        etiqueta=resultado.nombre,
                        detalle=str(detalle_lectura)[:500],
                        datos=datos_lectura,
                    )

                if resultado.descartado:
                    continue

                try:
                    with conexion.transaction():
                        import servicio

                        if (
                            resultado.factura is not None
                            and resultado.factura.fecha is not None
                            and not servicio.es_contabilidad()
                        ):
                            import puente_cierre

                            # Comprobación al guardar cada archivo: una carga larga
                            # no puede escribir después de que aparezca una constancia
                            # o el periodo quede cerrado.
                            puente_cierre.exigir_sin_constancia(cursor, tenant_id, resultado.factura.fecha)
                            puente_cierre.exigir_sin_cierre_local(cursor, tenant_id, resultado.factura.fecha)
                        if resultado.factura is not None and resultado.factura.uuid:
                            previa_version = cursor.execute(
                                "SELECT id, uuid_cfdi, xml_hash, procedencia FROM facturas "
                                "WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) FOR UPDATE",
                                (str(tenant_id), resultado.factura.uuid),
                            ).fetchone()
                            xml_anterior = previa_version[2] if previa_version else None
                            factura_id = _insertar_factura(cursor, tenant_id, resultado.factura)
                            conceptos += _guardar_conceptos(cursor, tenant_id, factura_id, resultado.factura)
                            facturas += 1
                            xml_nuevo = cursor.execute(
                                "SELECT xml_hash FROM facturas WHERE id = %s", (str(factura_id),)
                            ).fetchone()[0]
                            if previa_version is not None and xml_anterior != xml_nuevo:
                                segunda_revision.invalidar_auditoria_sistema(
                                    cursor, str(tenant_id), str(factura_id),
                                    "La reimportación cambió la versión XML de la factura",
                                )
                                segunda_revision.invalidar_segunda_revision(
                                    cursor, str(tenant_id), str(factura_id),
                                    "La reimportación cambió la versión XML de la factura",
                                )
                            previa = cursor.execute(
                                "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                                "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                                (str(tenant_id), str(factura_id)),
                            ).fetchone()
                            previa_estado = previa[1] if previa else None
                            firma_antes = (
                                segunda_revision.firma_auditoria_guardada(cursor, str(tenant_id), previa[0])
                                if previa else segunda_revision.firma_sin_auditoria()
                            )
                            revision = auditar(resultado.factura, contexto, setup=setup)
                            guardados, auditoria_id = _guardar_auditoria(cursor, tenant_id, factura_id, revision)
                            segunda_revision.invalidar_si_cambio_resultado(
                                cursor, str(tenant_id), str(factura_id), firma_antes,
                                segunda_revision.firma_revision(revision),
                                "La reimportación cambió el resultado de la factura",
                            )
                            hallazgos += guardados
                            auditorias += 1
                            fila_factura = cursor.execute(
                                "SELECT id, uuid_cfdi, estatus_sat, xml_hash FROM facturas WHERE id = %s",
                                (str(factura_id),),
                            ).fetchone()
                            bloqueos_actuales = [
                                {
                                    "gate": gate.codigo,
                                    "codigo": h.codigo,
                                    "gravedad": h.gravedad,
                                    "mensaje": h.mensaje,
                                    "esperado": h.esperado,
                                    "encontrado": h.encontrado,
                                }
                                for gate in revision.gates
                                for h in gate.hallazgos
                                if h.gravedad == "BLOQUEO"
                            ]
                            bloqueos_actuales = hallazgos_con_vigencia(
                                {"hallazgos": bloqueos_actuales}, fila_factura[2]
                            )
                            registrar_regreso_tras_auditoria(
                                cursor,
                                tenant_id,
                                {
                                    "id": fila_factura[0],
                                    "uuid_cfdi": fila_factura[1],
                                    "estatus_sat": fila_factura[2],
                                    "xml_hash": fila_factura[3],
                                },
                                auditoria_id,
                                bloqueos_actuales,
                                previa_estado,
                            )
                            avisos += flujo.crear_avisos(
                                cursor,
                                str(tenant_id),
                                str(auditoria_id),
                                resultado.factura,
                                revision,
                                empresa_nombre,
                            )
                            webhooks_encolados += webhooks.encolar_factura(
                                cursor,
                                str(tenant_id),
                                str(auditoria_id),
                                resultado.factura,
                                revision,
                                empresa_nombre,
                            )
                            if observador is not None:
                                _eventos_de_revision(observador, uuid_cfdi, revision, resultado)
                        guardados_comp, webhooks_comp = _guardar_complementos(cursor, tenant_id, resultado, empresa_nombre)
                        complementos += guardados_comp
                        webhooks_encolados += webhooks_comp
                except psycopg.Error as error:
                    # Un archivo que la base rechaza no tumba el lote completo.
                    cursor.execute(
                        """
                        UPDATE importacion_archivos
                           SET estado = 'ERROR_BD', motivo = %s
                         WHERE tenant_id = %s AND importacion_id = %s AND nombre = %s
                        """,
                        (str(error)[:500], str(tenant_id), str(importacion_id), resultado.nombre),
                    )
                    if observador is not None:
                        observador.evento(
                            "dictamen",
                            "error",
                            uuid_cfdi=uuid_cfdi,
                            etiqueta="Error al guardar",
                            detalle=str(error)[:500],
                            datos={**_datos_evento_factura(resultado, factura), "dictamen": "ERROR"},
                        )

    # Los eventos se publican hasta que la transacción principal quedó
    # confirmada: así el panel nunca muestra una factura en dictamen antes de
    # que existan sus filas, ni conserva etapas de un lote que falló al final.
    if observador is not None:
        observador.volcar()

    return {
        "importacion_id": str(importacion_id),
        **resumen,
        "facturas_guardadas": facturas,
        "conceptos_guardados": conceptos,
        "complementos_guardados": complementos,
        "auditorias_guardadas": auditorias,
        "hallazgos_guardados": hallazgos,
        "avisos_creados": avisos,
        "webhooks_encolados": webhooks_encolados,
        "tardias": tardias,
    }
