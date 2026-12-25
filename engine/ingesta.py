"""Guarda un lote parseado en PostgreSQL, con rastro de qué entró y qué no.

Una cosa es leer el XML y otra guardarlo. Aquí se decide qué se convierte en
fila: las facturas de ingreso y egreso, sus conceptos, y los complementos de
pago con sus documentos. Un duplicado descartado no se escribe, para que no
pise el total vigente.

Requiere psycopg 3 y la base levantada.
"""

from __future__ import annotations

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
from dominio import Factura
from gates import auditar
from paneles import hallazgos_con_vigencia, registrar_regreso_tras_auditoria
from repositorio import Repositorio


def _insertar_factura(cursor, tenant_id, factura: Factura) -> UUID:
    cursor.execute(
        """
        INSERT INTO facturas (
            tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
            nombre_receptor, fecha, fecha_hora, moneda, tipo_cambio, metodo_pago,
            forma_pago, subtotal, descuento, total, iva_trasladado, iva_retenido,
            isr_retenido, ieps, estatus_sat, uuid_relacionado, xml_hash,
            uso_cfdi, exportacion, regimen_emisor, regimen_receptor,
            desglose_impuestos, procedencia
        ) VALUES (
            %(tenant_id)s, %(uuid_cfdi)s, %(tipo)s, %(rfc_emisor)s, %(nombre_emisor)s,
            %(rfc_receptor)s, %(nombre_receptor)s, %(fecha)s, %(fecha_hora)s, %(moneda)s,
            %(tipo_cambio)s, %(metodo_pago)s, %(forma_pago)s, %(subtotal)s, %(descuento)s,
            %(total)s, %(iva_trasladado)s, %(iva_retenido)s, %(isr_retenido)s, %(ieps)s,
            %(estatus_sat)s, %(uuid_relacionado)s, %(xml_hash)s, %(uso_cfdi)s,
            %(exportacion)s, %(regimen_emisor)s, %(regimen_receptor)s,
            %(desglose_impuestos)s, %(procedencia)s
        )
        ON CONFLICT (tenant_id, uuid_cfdi) DO UPDATE SET
            total           = EXCLUDED.total,
            subtotal        = EXCLUDED.subtotal,
            descuento       = EXCLUDED.descuento,
            iva_trasladado  = EXCLUDED.iva_trasladado,
            iva_retenido    = EXCLUDED.iva_retenido,
            isr_retenido    = EXCLUDED.isr_retenido,
            ieps            = EXCLUDED.ieps,
            -- Reimportar el XML no debe borrar un estatus ya consultado al SAT
            -- (cancelada, no encontrada): el XML no trae estatus y el parser
            -- propone "vigente" por omisión.
            estatus_sat     = CASE
                WHEN EXCLUDED.estatus_sat = 'vigente' AND facturas.estatus_sat <> 'vigente'
                THEN facturas.estatus_sat
                ELSE EXCLUDED.estatus_sat
            END,
            xml_hash        = EXCLUDED.xml_hash,
            fecha_hora      = COALESCE(EXCLUDED.fecha_hora, facturas.fecha_hora),
            -- Un documento sin XML (PDF/Excel) no borra las claves ya guardadas.
            nombre_receptor = COALESCE(NULLIF(EXCLUDED.nombre_receptor, ''), facturas.nombre_receptor),
            uso_cfdi        = COALESCE(NULLIF(EXCLUDED.uso_cfdi, ''), facturas.uso_cfdi),
            exportacion     = COALESCE(NULLIF(EXCLUDED.exportacion, ''), facturas.exportacion),
            regimen_emisor  = COALESCE(NULLIF(EXCLUDED.regimen_emisor, ''), facturas.regimen_emisor),
            regimen_receptor = COALESCE(NULLIF(EXCLUDED.regimen_receptor, ''), facturas.regimen_receptor),
            desglose_impuestos = EXCLUDED.desglose_impuestos,
            procedencia = EXCLUDED.procedencia
        RETURNING id
        """,
        {
            "tenant_id": str(tenant_id),
            "uuid_cfdi": factura.uuid,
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
            "desglose_impuestos": bool(factura.conceptos) and factura.procedencia == "xml",
            "procedencia": factura.procedencia or "xml",
        },
    )
    return cursor.fetchone()[0]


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
        cursor.execute(
            """
            INSERT INTO complementos_pago (
                tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago,
                forma_pago, moneda, tipo_cambio, monto_total
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, uuid_rep) DO UPDATE SET
                monto_total = EXCLUDED.monto_total,
                fecha_pago  = EXCLUDED.fecha_pago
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
    contexto = lote.contexto()
    setup = setup or Setup()
    facturas = 0
    conceptos = 0
    complementos = 0
    auditorias = 0
    hallazgos = 0
    avisos = 0
    webhooks_encolados = 0

    with repo.sesion(tenant_id) as conexion:
        with conexion.cursor() as cursor:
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
                        resultado.estado,
                        resultado.factura.uuid if resultado.factura and resultado.factura.uuid else resultado.meta.uuid or None,
                        [h.codigo for h in resultado.hallazgos],
                        resultado.descartado
                        or (resultado.bloqueos[0].mensaje if resultado.bloqueos else None),
                    ),
                )
                if observador is not None:
                    datos_lectura = _datos_evento_factura(resultado, factura)
                    if resultado.descartado:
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
                        if resultado.factura is not None and resultado.factura.uuid:
                            factura_id = _insertar_factura(cursor, tenant_id, resultado.factura)
                            conceptos += _guardar_conceptos(cursor, tenant_id, factura_id, resultado.factura)
                            facturas += 1
                            previa = cursor.execute(
                                "SELECT id, estado FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                                "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                                (str(tenant_id), str(factura_id)),
                            ).fetchone()
                            previa_estado = previa[1] if previa else None
                            revision = auditar(resultado.factura, contexto, setup=setup)
                            guardados, auditoria_id = _guardar_auditoria(cursor, tenant_id, factura_id, revision)
                            hallazgos += guardados
                            auditorias += 1
                            fila_factura = cursor.execute(
                                "SELECT id, uuid_cfdi, estatus_sat FROM facturas WHERE id = %s",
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
                                {"id": fila_factura[0], "uuid_cfdi": fila_factura[1]},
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
    }
