"""Huella canónica de las entradas del Libro de IVA.

La huella permite que Contabilidad detecte si el libro que tiene guardado sigue
correspondiendo a las entradas actuales de Auditoría. Es determinista: misma
empresa, periodo y datos guardados producen el mismo SHA-256; cualquier cambio
en facturas, conceptos, REP/doctos (incluido su estatus), tratamientos de IVA o
datos bancarios (existencia de movimientos, extractos, movimientos y
conciliaciones) produce otra huella.

No incluye tokens, contraseñas, sesiones, `generado_en` ni el propio hash.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

BASE_FISCAL = "h1f2-20261227"
ESQUEMA_HASH = 1


def _jsonable(valor: Any) -> Any:
    if valor is None or isinstance(valor, (str, int, float, bool)):
        return valor
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if isinstance(valor, datetime):
        if valor.tzinfo is not None:
            valor = valor.astimezone(timezone.utc)
        return valor.isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    if isinstance(valor, UUID):
        return str(valor)
    if isinstance(valor, dict):
        return {str(clave): _jsonable(dato) for clave, dato in valor.items()}
    if isinstance(valor, (list, tuple, set)):
        return [_jsonable(dato) for dato in valor]
    return str(valor)


def _filas(con, consulta: str, parametros: tuple) -> list[dict[str, Any]]:
    return [dict(fila) for fila in con.execute(consulta, parametros).fetchall()]


def construir_entradas(con, tenant_id, anio: int, mes: int) -> dict[str, Any]:
    """Lee de la base las entradas que afectan al Libro de IVA de la empresa."""
    if not (2000 <= int(anio) <= 2100) or not (1 <= int(mes) <= 12):
        raise ValueError("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.")
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ValueError("La empresa no existe.")
    tenant = str(tenant_id)

    facturas = _filas(
        con,
        """
        SELECT uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
               fecha, fecha_hora, moneda, tipo_cambio, metodo_pago, forma_pago, uso_cfdi,
               exportacion, regimen_emisor, regimen_receptor, lugar_expedicion,
               subtotal, descuento, total, iva_trasladado, iva_retenido, isr_retenido,
               ieps, estatus_sat, uuid_relacionado, xml_hash
          FROM facturas
         WHERE tenant_id = %s
         ORDER BY uuid_cfdi
        """,
        (tenant,),
    )
    conceptos = _filas(
        con,
        """
        SELECT f.uuid_cfdi AS factura_uuid,
               ROW_NUMBER() OVER (PARTITION BY c.factura_id ORDER BY c.id) AS posicion,
               c.clave_prod_serv, c.clave_unidad, c.objeto_imp, c.descripcion,
               c.cantidad, c.valor_unitario, c.descuento, c.tasa_iva, c.iva_exento,
               c.tasa_ieps, c.importe
          FROM conceptos c
          JOIN facturas f ON f.id = c.factura_id
         WHERE c.tenant_id = %s
         ORDER BY f.uuid_cfdi, posicion
        """,
        (tenant,),
    )
    complementos = _filas(
        con,
        """
        SELECT uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, forma_pago, moneda,
               tipo_cambio, monto_total, estatus_sat, estatus_consultado_en,
               estatus_motivo_cancelacion
          FROM complementos_pago
         WHERE tenant_id = %s
         ORDER BY uuid_rep
        """,
        (tenant,),
    )
    doctos = _filas(
        con,
        """
        SELECT c.uuid_rep, d.uuid_factura, d.moneda_dr, d.equivalencia,
               d.num_parcialidad, d.imp_pagado, d.saldo_anterior, d.saldo_insoluto
          FROM doctos_pago d
          JOIN complementos_pago c ON c.id = d.complemento_id
         WHERE d.tenant_id = %s
         ORDER BY c.uuid_rep, d.num_parcialidad, d.uuid_factura, d.id
        """,
        (tenant,),
    )
    doctos_por_rep: dict[str, list[dict[str, Any]]] = {}
    for docto in doctos:
        uuid_rep = str(docto.pop("uuid_rep"))
        doctos_por_rep.setdefault(uuid_rep, []).append(docto)
    for complemento in complementos:
        complemento["doctos"] = doctos_por_rep.get(str(complemento["uuid_rep"]), [])

    tratamientos = _filas(
        con,
        """
        SELECT f.uuid_cfdi AS factura_uuid, t.tratamiento, t.motivo, t.actualizado_en
          FROM iva_tratamiento_factura t
          JOIN facturas f ON f.id = t.factura_id
         WHERE t.tenant_id = %s
         ORDER BY f.uuid_cfdi
        """,
        (tenant,),
    )
    hay_movimientos = con.execute(
        "SELECT 1 FROM movimientos_bancarios WHERE tenant_id = %s LIMIT 1", (tenant,)
    ).fetchone() is not None
    extractos = _filas(
        con,
        """
        SELECT id, cuenta_id, archivo, sha256, moneda, periodo_desde, periodo_hasta,
               saldo_inicial, saldo_final, total_abonos, total_cargos, filas_leidas,
               movimientos_nuevos, movimientos_duplicados, filas_ignoradas,
               cuadre_saldo, importado_en
          FROM extractos_bancarios
         WHERE tenant_id = %s
         ORDER BY id
        """,
        (tenant,),
    )
    movimientos = _filas(
        con,
        """
        SELECT id, cuenta_id, extracto_id, fecha, fecha_valor, tipo, importe, moneda,
               descripcion, referencia, saldo, huella, creado_en
          FROM movimientos_bancarios
         WHERE tenant_id = %s
         ORDER BY id
        """,
        (tenant,),
    )
    conciliaciones = _filas(
        con,
        """
        SELECT c.id, c.movimiento_id, c.tipo_objetivo, c.objetivo_id, c.origen,
               c.importe_objetivo, c.diferencia, c.conciliado_en,
               m.fecha AS movimiento_fecha, m.importe AS movimiento_importe,
               m.tipo AS movimiento_tipo, m.moneda AS movimiento_moneda
          FROM conciliaciones_bancarias c
          LEFT JOIN movimientos_bancarios m ON m.id = c.movimiento_id
         WHERE c.tenant_id = %s
         ORDER BY c.id
        """,
        (tenant,),
    )
    consultas_rep = _filas(
        con,
        """
        SELECT r.uuid_rep, r.estado, r.codigo, r.mensaje, r.consultado_en
          FROM sat_estatus_rep r
         WHERE r.tenant_id = %s
         ORDER BY r.consultado_en, r.id
        """,
        (tenant,),
    )
    vinculos_nota = _filas(
        con,
        """
        SELECT n.uuid_cfdi AS nota_uuid, f.uuid_cfdi AS factura_uuid, v.creado_en
          FROM iva_nota_vinculos v
          JOIN facturas n ON n.id = v.nota_id
          JOIN facturas f ON f.id = v.factura_id
         WHERE v.tenant_id = %s
         ORDER BY v.creado_en, v.id
        """,
        (tenant,),
    )
    return {
        "esquema_hash": ESQUEMA_HASH,
        "base_fiscal": BASE_FISCAL,
        "empresa_rfc": str(empresa["rfc"]),
        "periodo": {"anio": int(anio), "mes": int(mes)},
        "facturas": facturas,
        "conceptos": conceptos,
        "complementos_pago": complementos,
        "tratamientos_iva": tratamientos,
        "consultas_rep": consultas_rep,
        "vinculos_nota": vinculos_nota,
        "banco": {
            "hay_movimientos": hay_movimientos,
            "extractos": extractos,
            "movimientos": movimientos,
            "conciliaciones": conciliaciones,
        },
    }


def serializar(entradas: dict[str, Any]) -> str:
    return json.dumps(
        _jsonable(entradas), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def hash_entradas(con, tenant_id, anio: int, mes: int) -> str:
    """SHA-256 de las entradas canónicas del Libro para empresa y periodo."""
    entradas = construir_entradas(con, tenant_id, anio, mes)
    return hashlib.sha256(serializar(entradas).encode("utf-8")).hexdigest()
