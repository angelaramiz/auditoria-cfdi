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

from cargador import Lote
from configuracion import Setup
from dominio import Factura
from gates import auditar
from repositorio import Repositorio


def _insertar_factura(cursor, tenant_id, factura: Factura) -> UUID:
    cursor.execute(
        """
        INSERT INTO facturas (
            tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
            fecha, fecha_hora, moneda, tipo_cambio, metodo_pago, forma_pago, subtotal,
            descuento, total, iva_trasladado, iva_retenido, isr_retenido, ieps,
            estatus_sat, uuid_relacionado, xml_hash
        ) VALUES (
            %(tenant_id)s, %(uuid_cfdi)s, %(tipo)s, %(rfc_emisor)s, %(nombre_emisor)s,
            %(rfc_receptor)s, %(fecha)s, %(fecha_hora)s, %(moneda)s, %(tipo_cambio)s, %(metodo_pago)s,
            %(forma_pago)s, %(subtotal)s, %(descuento)s, %(total)s, %(iva_trasladado)s,
            %(iva_retenido)s, %(isr_retenido)s, %(ieps)s, %(estatus_sat)s,
            %(uuid_relacionado)s, %(xml_hash)s
        )
        ON CONFLICT (tenant_id, uuid_cfdi) DO UPDATE SET
            total           = EXCLUDED.total,
            subtotal        = EXCLUDED.subtotal,
            descuento       = EXCLUDED.descuento,
            iva_trasladado  = EXCLUDED.iva_trasladado,
            iva_retenido    = EXCLUDED.iva_retenido,
            isr_retenido    = EXCLUDED.isr_retenido,
            ieps            = EXCLUDED.ieps,
            estatus_sat     = EXCLUDED.estatus_sat,
            xml_hash        = EXCLUDED.xml_hash,
            fecha_hora      = COALESCE(EXCLUDED.fecha_hora, facturas.fecha_hora)
        RETURNING id
        """,
        {
            "tenant_id": str(tenant_id),
            "uuid_cfdi": factura.uuid,
            "tipo": factura.tipo or "I",
            "rfc_emisor": factura.rfc_emisor,
            "nombre_emisor": factura.nombre_emisor,
            "rfc_receptor": factura.rfc_receptor,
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
        },
    )
    return cursor.fetchone()[0]


def _guardar_conceptos(cursor, tenant_id, factura_id, factura: Factura) -> int:
    """Reescribe los conceptos. Un CFDI sustituido puede cambiar sus líneas."""
    cursor.execute("DELETE FROM conceptos WHERE factura_id = %s", (str(factura_id),))
    for concepto in factura.conceptos:
        cursor.execute(
            """
            INSERT INTO conceptos (
                tenant_id, factura_id, clave_prod_serv, descripcion, cantidad,
                valor_unitario, descuento, tasa_iva, iva_exento, tasa_ieps, importe
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(tenant_id),
                str(factura_id),
                concepto.clave_prod_serv,
                concepto.descripcion,
                concepto.cantidad,
                concepto.valor_unitario,
                concepto.descuento,
                concepto.tasa_iva,
                concepto.iva_exento,
                concepto.tasa_ieps,
                concepto.importe,
            ),
        )
    return len(factura.conceptos)


def _guardar_complementos(cursor, tenant_id, resultado) -> int:
    guardados = 0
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
        guardados += 1
    return guardados


def _guardar_auditoria(cursor, tenant_id, factura_id, revision) -> int:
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
    return guardados


def guardar_lote(repo: Repositorio, tenant_id: str | UUID, lote: Lote, setup: Setup | None = None) -> dict[str, object]:
    """Escribe el lote y devuelve un resumen de lo que quedó en la base.

    Además de facturas y conceptos guarda la auditoría de la cadena de seis
    puertas y sus hallazgos, para que la API pueda mostrar la bandeja y el
    detalle trazable sin recalcular nada.
    """
    resumen = lote.resumen
    contexto = lote.contexto()
    setup = setup or Setup()
    facturas = 0
    conceptos = 0
    complementos = 0
    auditorias = 0
    hallazgos = 0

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

                if resultado.descartado:
                    continue

                try:
                    with conexion.transaction():
                        if resultado.factura is not None and resultado.factura.uuid:
                            factura_id = _insertar_factura(cursor, tenant_id, resultado.factura)
                            conceptos += _guardar_conceptos(cursor, tenant_id, factura_id, resultado.factura)
                            facturas += 1
                            revision = auditar(resultado.factura, contexto, setup=setup)
                            hallazgos += _guardar_auditoria(cursor, tenant_id, factura_id, revision)
                            auditorias += 1
                        complementos += _guardar_complementos(cursor, tenant_id, resultado)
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

    return {
        "importacion_id": str(importacion_id),
        **resumen,
        "facturas_guardadas": facturas,
        "conceptos_guardados": conceptos,
        "complementos_guardados": complementos,
        "auditorias_guardadas": auditorias,
        "hallazgos_guardados": hallazgos,
    }
