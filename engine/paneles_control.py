"""Control manual: pausa del proceso, parámetros seguros, ajustes y reproceso."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row

from configuracion import Setup
from dominio import (
    ComplementoPago,
    Concepto,
    Contexto,
    Cotizacion,
    DoctoRelacionado,
    Factura,
    Impuesto,
    ImpuestoConcepto,
    Pago,
)
from flujo import ETAPAS, ObservadorFlujo
from gates import auditar
from paneles import (
    ErrorPanel,
    UMBRALES_PERMITIDOS,
    ajuste_publico,
    ajustes_vigentes,
    auditoria_automatica,
    estado_periodo,
    exigir_periodo_abierto,
    iso,
    parametros_panel,
    periodo_cerrado,
    resultado_efectivo,
    texto,
    usuario_publico,
)

NOMBRES_IMP = {"001": "ISR", "002": "IVA", "003": "IEPS", "004": "IEH"}
ESTADOS_RESULTADO = ("LISTO", "EXCEPCION")


def _bitacora(registrar, con, tenant_id, usuario_id, evento, detalle):
    registrar(con, tenant_id, usuario_id, evento, detalle)


def _trabajo_publico(fila: dict) -> dict:
    parametros = fila.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    return {
        "id": str(fila["id"]),
        "tipo": fila["tipo"],
        "origen": fila.get("origen") or "panel",
        "estado": fila["estado"],
        "progreso": fila.get("progreso"),
        "parametros": parametros,
        "resultado": fila.get("resultado"),
        "error": fila.get("error"),
        "creado_en": iso(fila.get("creado_en")),
        "iniciado_en": iso(fila.get("iniciado_en")),
        "terminado_en": iso(fila.get("terminado_en")),
    }


def estado_control(con, tenant_id: str, rol: str) -> dict:
    pausa = con.execute(
        "SELECT pausado, motivo, actualizado_por, actualizado_en FROM control_automatico_empresa "
        "WHERE tenant_id = %s",
        (str(tenant_id),),
    ).fetchone()
    params = parametros_panel(con, tenant_id)
    reprocesos = con.execute(
        """
        SELECT * FROM trabajos
         WHERE tenant_id = %s AND tipo = 'reproceso_factura'
         ORDER BY creado_en DESC LIMIT 20
        """,
        (str(tenant_id),),
    ).fetchall()
    return {
        "pausado": bool(pausa and pausa["pausado"]),
        "motivo": pausa["motivo"] if pausa else None,
        "actualizado_por": usuario_publico(con, pausa["actualizado_por"]) if pausa else None,
        "actualizado_en": iso(pausa["actualizado_en"]) if pausa else None,
        "parametros": params,
        "puede_controlar": rol in ("administrador", "fiscalista"),
        "reprocesos": [_trabajo_publico(dict(f)) for f in reprocesos],
    }


def cambiar_pausa(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    *,
    pausado: bool,
    motivo: str,
) -> dict:
    limpio = (motivo or "").strip()
    if len(limpio) < 3:
        raise ErrorPanel("Escribe un motivo de al menos 3 caracteres para pausar o reanudar.", 400, "motivo_requerido")
    actual = con.execute(
        "SELECT pausado FROM control_automatico_empresa WHERE tenant_id = %s FOR UPDATE",
        (str(tenant_id),),
    ).fetchone()
    anterior = bool(actual["pausado"]) if actual else False
    con.execute(
        """
        INSERT INTO control_automatico_empresa (tenant_id, pausado, motivo, actualizado_por, actualizado_en)
        VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (tenant_id) DO UPDATE SET
            pausado = EXCLUDED.pausado,
            motivo = EXCLUDED.motivo,
            actualizado_por = EXCLUDED.actualizado_por,
            actualizado_en = now()
        """,
        (str(tenant_id), bool(pausado), limpio, str(usuario_id) if usuario_id else None),
    )
    evento = "panel_automatico_pausado" if pausado else "panel_automatico_reanudado"
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        evento,
        {"pausado_anterior": anterior, "pausado_nuevo": bool(pausado), "motivo": limpio},
    )
    return {"ok": True, "pausado": bool(pausado), "motivo": limpio, "anterior": anterior}


def actualizar_parametros(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    cambios: dict,
) -> dict:
    actual = parametros_panel(con, tenant_id, crear=True)
    cambios = {k: v for k, v in cambios.items() if v is not None}
    if not cambios:
        raise ErrorPanel("No indicaste ningún parámetro que cambiar.", 400, "sin_cambios")
    desconocidos = set(cambios) - set(UMBRALES_PERMITIDOS)
    if desconocidos:
        raise ErrorPanel(
            "Solo se pueden ajustar los umbrales de monitoreo; los criterios fiscales no son parámetros del panel.",
            400,
            "parametro_no_permitido",
        )
    nuevos = {k: actual[k] for k in UMBRALES_PERMITIDOS}
    detalle_anterior: dict[str, Any] = {}
    detalle_nuevo: dict[str, Any] = {}
    for clave, valor in cambios.items():
        if isinstance(valor, bool):
            raise ErrorPanel(f"{clave} debe ser un número entero.", 400, "parametro_invalido")
        try:
            numero = int(valor)
        except (TypeError, ValueError) as error:
            raise ErrorPanel(f"{clave} debe ser un número entero.", 400, "parametro_invalido") from error
        minimo, maximo = UMBRALES_PERMITIDOS[clave]
        if not (minimo <= numero <= maximo):
            raise ErrorPanel(f"{clave} debe estar entre {minimo} y {maximo}.", 400, "parametro_invalido")
        if numero != actual[clave]:
            detalle_anterior[clave] = actual[clave]
            detalle_nuevo[clave] = numero
        nuevos[clave] = numero
    if not detalle_nuevo:
        raise ErrorPanel("Los valores nuevos son iguales a los actuales.", 400, "sin_cambios")
    con.execute(
        """
        INSERT INTO parametros_panel (
            tenant_id, umbral_etapa_minutos, umbral_worker_segundos, actualizado_por, actualizado_en
        ) VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (tenant_id) DO UPDATE SET
            umbral_etapa_minutos = EXCLUDED.umbral_etapa_minutos,
            umbral_worker_segundos = EXCLUDED.umbral_worker_segundos,
            actualizado_por = EXCLUDED.actualizado_por,
            actualizado_en = now()
        """,
        (
            str(tenant_id),
            nuevos["umbral_etapa_minutos"],
            nuevos["umbral_worker_segundos"],
            str(usuario_id) if usuario_id else None,
        ),
    )
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_parametros_actualizados",
        {"anterior": detalle_anterior, "nuevo": detalle_nuevo},
    )
    return {"ok": True, "parametros": parametros_panel(con, tenant_id), "cambios": detalle_nuevo}


def _validar_uuid(valor: Any, que: str) -> str:
    if not isinstance(valor, str) or "\x00" in valor or len(valor) > 64:
        raise ErrorPanel(f"El identificador de {que} no es válido.", 422, "identificador_invalido")
    try:
        UUID(valor)
    except (ValueError, AttributeError, TypeError) as error:
        raise ErrorPanel(f"El identificador de {que} no es válido.", 422, "identificador_invalido") from error
    return valor


def _factura_por_uuid(con, tenant_id: str, uuid_cfdi: str, *, bloquear: bool = False) -> dict:
    limpio = _validar_uuid(uuid_cfdi, "la factura")
    fila = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s"
        + (" FOR UPDATE" if bloquear else ""),
        (str(tenant_id), limpio),
    ).fetchone()
    if not fila:
        raise ErrorPanel("Factura no encontrada en esta empresa.", 404, "factura_no_encontrada")
    return dict(fila)


def encolar_reproceso(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    uuid_cfdi: str,
    *,
    desde_etapa: str,
    motivo: str,
) -> dict:
    if desde_etapa not in ETAPAS:
        raise ErrorPanel(f"Etapa desconocida: {desde_etapa}.", 400, "etapa_desconocida")
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para reprocesar.", 400, "motivo_requerido")
    uuid_cfdi = _validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    existente = con.execute(
        """
        SELECT id, estado FROM trabajos
         WHERE tenant_id = %s AND tipo = 'reproceso_factura'
           AND estado IN ('pendiente', 'procesando')
           AND parametros->>'uuid_cfdi' = %s
         LIMIT 1
        """,
        (str(tenant_id), uuid_cfdi),
    ).fetchone()
    if existente:
        raise ErrorPanel(
            "Ya hay un reproceso en cola para esta factura; espera a que termine.",
            409,
            "reproceso_en_cola",
        )
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    parametros = {
        "uuid_cfdi": uuid_cfdi,
        "desde_etapa": desde_etapa,
        "motivo": limpio,
        "ajuste_manual_preservado": bool(vigentes),
    }
    trabajo = con.execute(
        """
        INSERT INTO trabajos (tenant_id, usuario_id, tipo, origen, estado, parametros)
        VALUES (%s, %s, 'reproceso_factura', 'panel', 'pendiente', %s::jsonb)
        RETURNING *
        """,
        (
            str(tenant_id),
            str(usuario_id) if usuario_id else None,
            json.dumps(parametros, ensure_ascii=False),
        ),
    ).fetchone()
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_factura_reproceso_encolado",
        {
            "trabajo_id": str(trabajo["id"]),
            "uuid_cfdi": uuid_cfdi,
            "desde_etapa": desde_etapa,
            "motivo": limpio,
            "ajuste_manual_preservado": bool(vigentes),
        },
    )
    return {"ok": True, "trabajo": _trabajo_publico(dict(trabajo)), "manual_preservado": bool(vigentes)}


def _snapshot_automatico(automatico: dict | None) -> dict:
    if not automatico:
        return {"estado": "SIN_AUDITORIA", "cuenta": None, "auditoria_id": None}
    return {
        "auditoria_id": automatico["auditoria_id"],
        "estado": automatico["estado"],
        "cuenta": automatico["cuenta"],
        "ejecutada_en": automatico["ejecutada_en"],
        "bloqueos": automatico["bloqueos"],
        "alertas": automatico["alertas"],
    }


def detalle_control_factura(con, tenant_id: str, uuid_cfdi: str) -> dict:
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi)
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    filas = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY creado_en DESC, id DESC",
        (str(tenant_id), factura["id"]),
    ).fetchall()
    ajustes = [dict(f) for f in filas]
    efectivo = resultado_efectivo(automatico, ajustes)
    cierre = periodo_cerrado(con, tenant_id, factura.get("fecha"))
    cierre_estado = estado_periodo(con, tenant_id, factura.get("fecha"))
    return {
        "factura": {
            "id": str(factura["id"]),
            "uuid_cfdi": factura["uuid_cfdi"],
            "rfc_emisor": factura["rfc_emisor"],
            "nombre_emisor": factura["nombre_emisor"],
            "fecha": iso(factura["fecha"]),
            "total": texto(factura["total"]),
            "moneda": factura["moneda"],
            "metodo_pago": factura["metodo_pago"],
            "estatus_sat": factura["estatus_sat"],
        },
        "resultado_automatico": automatico,
        "ajustes": [
            ajuste_publico(a, usuario_publico(con, a.get("creado_por")))
            for a in ajustes
        ],
        "resultado_efectivo": efectivo,
        "periodo_cerrado": cierre,
        "periodo_cierre": cierre_estado,
        "puede_controlar": True,
    }


def crear_ajuste(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    uuid_cfdi: str,
    *,
    tipo: str,
    valor: str,
    motivo: str,
) -> dict:
    if tipo not in ("resultado", "clasificacion"):
        raise ErrorPanel("El tipo de ajuste debe ser resultado o clasificacion.", 400, "tipo_invalido")
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para el ajuste manual.", 400, "motivo_requerido")
    nuevo = (valor or "").strip()
    if not nuevo:
        raise ErrorPanel("Indica el valor nuevo del ajuste.", 400, "valor_requerido")
    if tipo == "resultado":
        campo = "estado"
        nuevo = nuevo.upper()
        if nuevo not in ESTADOS_RESULTADO:
            raise ErrorPanel("El resultado manual solo puede ser LISTO o EXCEPCION.", 400, "valor_invalido")
    else:
        campo = "cuenta"
        if len(nuevo) > 120:
            raise ErrorPanel("La clasificación manual no puede exceder 120 caracteres.", 400, "valor_invalido")
    uuid_cfdi = _validar_uuid(uuid_cfdi, "la factura")
    factura = _factura_por_uuid(con, tenant_id, uuid_cfdi, bloquear=True)
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(automatico, vigentes)
    anterior = efectivo[campo]
    if (anterior or "") == nuevo:
        raise ErrorPanel("El valor nuevo es igual al que ya está vigente.", 409, "sin_cambio")
    previo = next((a for a in vigentes if a["tipo"] == tipo), None)
    nuevo_id = uuid4()
    con.execute(
        "UPDATE flujo_ajustes_manuales SET estado = 'reemplazado' "
        "WHERE tenant_id = %s AND factura_id = %s AND tipo = %s AND estado = 'vigente'",
        (str(tenant_id), str(factura["id"]), tipo),
    )
    fila = con.execute(
        """
        INSERT INTO flujo_ajustes_manuales (
            id, tenant_id, factura_id, factura_uuid, tipo, campo, valor_anterior, valor_nuevo,
            resultado_automatico, motivo, estado, reemplaza_id, creado_por, creado_en
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, 'vigente', %s, %s, now())
        RETURNING *
        """,
        (
            str(nuevo_id),
            str(tenant_id),
            str(factura["id"]),
            uuid_cfdi,
            tipo,
            campo,
            anterior,
            nuevo,
            json.dumps(_snapshot_automatico(automatico), ensure_ascii=False),
            limpio,
            str(previo["id"]) if previo else None,
            str(usuario_id) if usuario_id else None,
        ),
    ).fetchone()
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_ajuste_manual_creado",
        {
            "ajuste_id": str(nuevo_id),
            "uuid_cfdi": uuid_cfdi,
            "tipo": tipo,
            "campo": campo,
            "valor_anterior": anterior,
            "valor_nuevo": nuevo,
            "motivo": limpio,
            "resultado_automatico": _snapshot_automatico(automatico),
        },
    )
    despues = ajustes_vigentes(con, tenant_id, factura["id"])
    return {
        "ok": True,
        "ajuste": ajuste_publico(dict(fila), usuario_publico(con, usuario_id)),
        "resultado_automatico": automatico,
        "resultado_efectivo": resultado_efectivo(automatico, despues),
    }


def deshacer_ajuste(
    con,
    registrar,
    tenant_id: str,
    usuario_id: Any,
    ajuste_id: str,
    *,
    motivo: str,
) -> dict:
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorPanel("Escribe un motivo de al menos 5 caracteres para deshacer el ajuste.", 400, "motivo_requerido")
    ajuste_id = _validar_uuid(ajuste_id, "el ajuste")
    fila = con.execute(
        "SELECT * FROM flujo_ajustes_manuales WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (ajuste_id, str(tenant_id)),
    ).fetchone()
    if not fila:
        raise ErrorPanel("Ajuste manual no encontrado en esta empresa.", 404, "ajuste_no_encontrado")
    if fila["estado"] != "vigente":
        raise ErrorPanel("Solo se puede deshacer un ajuste vigente.", 409, "ajuste_no_vigente")
    factura = _factura_por_uuid(con, tenant_id, fila["factura_uuid"])
    exigir_periodo_abierto(con, tenant_id, factura.get("fecha"))
    actualizado = con.execute(
        """
        UPDATE flujo_ajustes_manuales
           SET estado = 'anulado', anulado_por = %s, anulado_en = now(), motivo_anulacion = %s
         WHERE id = %s
        RETURNING *
        """,
        (str(usuario_id) if usuario_id else None, limpio, ajuste_id),
    ).fetchone()
    automatico = auditoria_automatica(con, tenant_id, factura["id"])
    vigentes = ajustes_vigentes(con, tenant_id, factura["id"])
    efectivo = resultado_efectivo(automatico, vigentes)
    valor_automatico = automatico.get(fila["campo"]) if automatico else None
    _bitacora(
        registrar,
        con,
        tenant_id,
        usuario_id,
        "panel_ajuste_manual_deshecho",
        {
            "ajuste_id": str(fila["id"]),
            "uuid_cfdi": fila["factura_uuid"],
            "tipo": fila["tipo"],
            "campo": fila["campo"],
            "valor_anterior": fila["valor_nuevo"],
            "valor_nuevo": valor_automatico,
            "motivo": limpio,
        },
    )
    return {
        "ok": True,
        "ajuste": ajuste_publico(dict(actualizado), usuario_publico(con, usuario_id)),
        "resultado_automatico": automatico,
        "resultado_efectivo": efectivo,
    }


def listar_ajustes(con, tenant_id: str, uuid_cfdi: str | None = None) -> dict:
    condiciones = ["a.tenant_id = %s"]
    valores: list[Any] = [str(tenant_id)]
    if uuid_cfdi:
        condiciones.append("a.factura_uuid = %s")
        valores.append(uuid_cfdi)
    filas = con.execute(
        "SELECT a.*, u.email, u.nombre FROM flujo_ajustes_manuales a "
        "LEFT JOIN usuarios u ON u.id = a.creado_por WHERE " + " AND ".join(condiciones) +
        " ORDER BY a.creado_en DESC, a.id DESC LIMIT 200",
        valores,
    ).fetchall()
    return {
        "ajustes": [
            ajuste_publico(
                dict(f),
                {"id": str(f["creado_por"]) if f.get("creado_por") else None, "email": f.get("email"), "nombre": f.get("nombre")},
            )
            for f in filas
        ]
    }


# ---------------------------------------------------------------------------
# Reproceso de una factura desde una etapa (lo ejecuta el worker)
# ---------------------------------------------------------------------------

def _impuesto_dominio(fila: dict) -> ImpuestoConcepto:
    factor = str(fila["tipo_factor"])
    tasa = Decimal(str(fila["tasa_o_cuota"])) if fila.get("tasa_o_cuota") is not None else None
    importe = Decimal(str(fila["importe"])) if fila.get("importe") is not None else None
    return ImpuestoConcepto(
        tipo=str(fila["tipo"]),
        impuesto=str(fila["impuesto"]),
        base=Decimal(str(fila["base"])),
        tipo_factor=factor,
        tasa_o_cuota=tasa,
        importe=importe,
    )


def _factura_dominio(con, fila: dict) -> Factura:
    conceptos_fila = con.execute(
        "SELECT * FROM conceptos WHERE tenant_id = %s AND factura_id = %s ORDER BY id",
        (str(fila["tenant_id"]), str(fila["id"])),
    ).fetchall()
    impuestos_fila = con.execute(
        "SELECT * FROM concepto_impuestos WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY concepto_id, orden, id",
        (str(fila["tenant_id"]), str(fila["id"])),
    ).fetchall()
    por_concepto: dict[Any, list[dict]] = {}
    for imp in impuestos_fila:
        por_concepto.setdefault(imp["concepto_id"], []).append(dict(imp))
    conceptos: list[Concepto] = []
    for c in conceptos_fila:
        impuestos = [_impuesto_dominio(i) for i in por_concepto.get(c["id"], [])]
        retenciones = [
            Impuesto(
                tipo=NOMBRES_IMP.get(str(i["impuesto"]).strip(), str(i["impuesto"]).strip()),
                naturaleza="retencion",
                tasa=Decimal(str(i["tasa_o_cuota"] or 0)),
                base=Decimal(str(i["base"])),
                importe=Decimal(str(i["importe"] or 0)),
            )
            for i in por_concepto.get(c["id"], [])
            if str(i["tipo"]).strip().lower() == "retencion"
        ]
        conceptos.append(
            Concepto(
                clave_prod_serv=c["clave_prod_serv"],
                descripcion=c["descripcion"],
                cantidad=Decimal(str(c["cantidad"])),
                valor_unitario=Decimal(str(c["valor_unitario"])),
                descuento=Decimal(str(c["descuento"] or 0)),
                tasa_iva=Decimal(str(c["tasa_iva"] or 0)),
                iva_exento=bool(c["iva_exento"]),
                tasa_ieps=Decimal(str(c["tasa_ieps"] or 0)),
                retenciones=retenciones,
                impuestos=impuestos,
                clave_unidad=str(c.get("clave_unidad") or ""),
                objeto_imp=str(c.get("objeto_imp") or ""),
            )
        )
    return Factura(
        uuid=fila["uuid_cfdi"],
        rfc_emisor=fila["rfc_emisor"],
        nombre_emisor=fila["nombre_emisor"],
        rfc_receptor=fila["rfc_receptor"],
        fecha=fila["fecha"],
        sub_total=Decimal(str(fila["subtotal"])),
        descuento=Decimal(str(fila["descuento"] or 0)),
        total=Decimal(str(fila["total"])),
        iva_trasladado=Decimal(str(fila["iva_trasladado"] or 0)),
        iva_retenido=Decimal(str(fila["iva_retenido"] or 0)),
        isr_retenido=Decimal(str(fila["isr_retenido"] or 0)),
        ieps=Decimal(str(fila["ieps"] or 0)),
        moneda=str(fila["moneda"] or "MXN"),
        tipo_cambio=Decimal(str(fila["tipo_cambio"] or 1)),
        metodo_pago=str(fila["metodo_pago"] or "PUE"),
        forma_pago=str(fila["forma_pago"] or "99"),
        tipo=str(fila["tipo"] or "I"),
        regimen_emisor=str(fila.get("regimen_emisor") or ""),
        regimen_receptor=str(fila.get("regimen_receptor") or ""),
        estatus_sat=str(fila.get("estatus_sat") or "vigente"),
        uuid_relacionado=fila.get("uuid_relacionado"),
        fecha_hora=fila.get("fecha_hora"),
        conceptos=conceptos,
        hash_xml=str(fila.get("xml_hash") or ""),
        procedencia=str(fila.get("procedencia") or ("xml" if fila.get("desglose_impuestos") else "excel")),
        nombre_receptor=str(fila.get("nombre_receptor") or ""),
        uso_cfdi=str(fila.get("uso_cfdi") or ""),
        exportacion=str(fila.get("exportacion") or ""),
    )


def _contexto_dominio(con, tenant_id: str) -> Contexto:
    ctx = Contexto()
    facturas_fila = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s ORDER BY fecha, uuid_cfdi",
        (str(tenant_id),),
    ).fetchall()
    for fila in facturas_fila:
        factura = _factura_dominio(con, dict(fila))
        ctx.facturas_por_uuid[factura.uuid] = factura
    complementos = con.execute(
        "SELECT * FROM complementos_pago WHERE tenant_id = %s ORDER BY fecha_pago, uuid_rep",
        (str(tenant_id),),
    ).fetchall()
    for comp in complementos:
        doctos = con.execute(
            "SELECT * FROM doctos_pago WHERE tenant_id = %s AND complemento_id = %s ORDER BY id",
            (str(tenant_id), str(comp["id"])),
        ).fetchall()
        ctx.complementos.append(
            ComplementoPago(
                uuid=comp["uuid_rep"],
                rfc_emisor=comp["rfc_emisor"],
                rfc_receptor=comp["rfc_receptor"],
                fecha_pago=comp["fecha_pago"],
                forma_pago=str(comp["forma_pago"]),
                moneda=str(comp["moneda"]),
                tipo_cambio=Decimal(str(comp["tipo_cambio"] or 1)),
                monto_total_pagos=Decimal(str(comp["monto_total"] or 0)),
                doctos=[
                    DoctoRelacionado(
                        uuid=d["uuid_factura"],
                        moneda_dr=str(d["moneda_dr"]),
                        equivalencia_dr=Decimal(str(d["equivalencia"] or 1)),
                        num_parcialidad=int(d["num_parcialidad"]),
                        imp_pagado=Decimal(str(d["imp_pagado"] or 0)),
                        saldo_anterior=Decimal(str(d["saldo_anterior"] or 0)),
                        saldo_insoluto=Decimal(str(d["saldo_insoluto"] or 0)),
                    )
                    for d in doctos
                ],
            )
        )
    for c in con.execute("SELECT * FROM cotizaciones WHERE tenant_id = %s", (str(tenant_id),)).fetchall():
        ctx.cotizaciones[c["uuid_factura"]] = Cotizacion(
            folio=c["folio"],
            rfc_proveedor=c["rfc_proveedor"],
            monto=Decimal(str(c["monto"])),
            aprobada=bool(c["aprobada"]),
        )
    for p in con.execute("SELECT * FROM pagos WHERE tenant_id = %s", (str(tenant_id),)).fetchall():
        ctx.pagos.append(
            Pago(
                uuid_factura=p["uuid_factura"],
                monto=Decimal(str(p["monto"])),
                fecha=p["fecha"],
                referencia=p.get("referencia") or "",
            )
        )
    return ctx


def _guardar_revision(con, tenant_id: str, factura_id: Any, revision, previa: dict | None = None) -> tuple[int, str, int]:
    fila = con.execute(
        "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (str(tenant_id), str(factura_id), revision.estado, revision.cuenta, revision.total),
    ).fetchone()
    auditoria_id = str(fila["id"])
    guardados = 0
    for gate in revision.gates:
        for h in gate.hallazgos:
            con.execute(
                """
                INSERT INTO hallazgos (
                    tenant_id, auditoria_id, gate, codigo, gravedad, mensaje,
                    esperado, encontrado, causante, accion
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(tenant_id), auditoria_id, gate.codigo, h.codigo, h.gravedad, h.mensaje,
                    h.esperado, h.encontrado, h.causante, h.accion,
                ),
            )
            guardados += 1
    arrastrados = 0
    if previa:
        for (gate, codigo), decision in previa.items():
            actualizados = con.execute(
                """
                UPDATE hallazgos
                   SET estado = %s, nota = %s
                 WHERE tenant_id = %s AND auditoria_id = %s
                   AND btrim(gate) = %s AND codigo = %s
                """,
                (decision["estado"], decision["nota"], str(tenant_id), auditoria_id, gate, codigo),
            ).rowcount
            arrastrados += int(actualizados or 0)
    return guardados, auditoria_id, arrastrados


def _eventos_reproceso(observador, uuid_cfdi: str, factura: Factura, revision, desde_etapa: str) -> None:
    indice_desde = ETAPAS.index(desde_etapa)
    datos_base = {
        "uuid_cfdi": uuid_cfdi,
        "tipo": factura.tipo or "I",
        "nombre_emisor": factura.nombre_emisor,
        "rfc_emisor": factura.rfc_emisor,
        "total": str(factura.total),
        "moneda": factura.moneda or "MXN",
        "fecha": str(factura.fecha),
        "reproceso": True,
        "desde_etapa": desde_etapa,
    }
    if indice_desde <= 0:
        observador.evento("recepcion", "ok", uuid_cfdi=uuid_cfdi, etiqueta="Reproceso manual", detalle="Reproceso encolado desde el panel", datos=datos_base)
    if indice_desde <= 1:
        observador.evento(
            "lectura", "ok", uuid_cfdi=uuid_cfdi, etiqueta="Lectura guardada",
            detalle=f"{factura.tipo or 'I'} · {factura.nombre_emisor or factura.rfc_emisor} · {factura.total} {factura.moneda or 'MXN'}",
            datos=datos_base,
        )
    for gate in revision.gates:
        etapa = gate.codigo.lower()
        if etapa not in ETAPAS or ETAPAS.index(etapa) < indice_desde:
            continue
        estado = "bloqueo" if gate.estado != "PASA" else ("alerta" if gate.hallazgos else "ok")
        detalle = gate.hallazgos[0].mensaje if gate.hallazgos else "Sin observaciones"
        observador.evento(
            etapa, estado, uuid_cfdi=uuid_cfdi, etiqueta=gate.nombre, detalle=detalle,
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
    estado_dictamen = "excepcion" if revision.estado != "LISTO" else ("alerta" if alertas else "ok")
    observador.evento(
        "dictamen", estado_dictamen, uuid_cfdi=uuid_cfdi, etiqueta="Dictamen",
        detalle=f"{revision.estado} · {bloqueos} bloqueo(s), {alertas} alerta(s) (reproceso)",
        datos={**datos_base, "dictamen": revision.estado, "cuenta": revision.cuenta, "bloqueos": bloqueos, "alertas": alertas},
    )


def ejecutar_reproceso_trabajo(dsn: str, trabajo: dict) -> dict:
    """Reprocesa una factura sin tocar XML ni ajustes manuales; lo llama el worker."""
    from bitacora import registrar_evento

    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    parametros = trabajo.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    uuid_cfdi = str(parametros.get("uuid_cfdi") or "")
    desde_etapa = str(parametros.get("desde_etapa") or "recepcion")
    motivo = str(parametros.get("motivo") or "")
    usuario_id = trabajo.get("usuario_id") or parametros.get("usuario_id")
    if not uuid_cfdi:
        raise ErrorPanel("El trabajo de reproceso no indica la factura.", 400, "sin_factura")
    if desde_etapa not in ETAPAS:
        raise ErrorPanel(f"Etapa desconocida: {desde_etapa}.", 400, "etapa_desconocida")
    observador = ObservadorFlujo(dsn, tenant_id, trabajo_id)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant_id,))
            con.commit()
            with con.transaction():
                fila = con.execute(
                    "SELECT * FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s FOR UPDATE",
                    (tenant_id, uuid_cfdi),
                ).fetchone()
                if not fila:
                    raise ErrorPanel("Factura no encontrada en esta empresa.", 404, "factura_no_encontrada")
                exigir_periodo_abierto(con, tenant_id, fila.get("fecha"))
                factura = _factura_dominio(con, dict(fila))
                contexto = _contexto_dominio(con, tenant_id)
                revision = auditar(factura, contexto, setup=Setup())
                anterior = con.execute(
                    "SELECT id FROM auditorias WHERE tenant_id = %s AND factura_id = %s "
                    "ORDER BY ejecutada_en DESC, id DESC LIMIT 1",
                    (tenant_id, str(fila["id"])),
                ).fetchone()
                decisiones_previas: dict[tuple[str, str], dict] = {}
                if anterior:
                    filas_decision = con.execute(
                        "SELECT btrim(gate) AS gate, codigo, estado, nota FROM hallazgos "
                        "WHERE tenant_id = %s AND auditoria_id = %s "
                        "AND (estado <> 'abierto' OR (nota IS NOT NULL AND btrim(nota) <> ''))",
                        (tenant_id, str(anterior["id"])),
                    ).fetchall()
                    for d in filas_decision:
                        decisiones_previas[(d["gate"], d["codigo"])] = {"estado": d["estado"], "nota": d["nota"]}
                guardados, auditoria_id, decisiones_arrastradas = _guardar_revision(
                    con, tenant_id, fila["id"], revision, decisiones_previas
                )
                ajustes_antes = con.execute(
                    "SELECT count(*) AS n FROM flujo_ajustes_manuales "
                    "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'",
                    (tenant_id, str(fila["id"])),
                ).fetchone()["n"]
                registrar_evento(
                    con,
                    tenant_id,
                    usuario_id,
                    "panel_factura_reprocesada",
                    {
                        "trabajo_id": trabajo_id,
                        "uuid_cfdi": uuid_cfdi,
                        "desde_etapa": desde_etapa,
                        "motivo": motivo,
                        "auditoria_id": auditoria_id,
                        "estado": revision.estado,
                        "cuenta": revision.cuenta,
                        "hallazgos_guardados": guardados,
                        "decisiones_arrastradas": decisiones_arrastradas,
                        "ajustes_manuales_preservados": int(ajustes_antes or 0),
                    },
                )
            _eventos_reproceso(observador, uuid_cfdi, factura, revision, desde_etapa)
            observador.volcar()
        return {
            "uuid_cfdi": uuid_cfdi,
            "desde_etapa": desde_etapa,
            "motivo": motivo,
            "auditoria_id": auditoria_id,
            "estado": revision.estado,
            "cuenta": revision.cuenta,
            "hallazgos_guardados": guardados,
            "decisiones_arrastradas": decisiones_arrastradas,
            "ajustes_manuales_preservados": int(ajustes_antes or 0),
        }
    except Exception:
        observador.abortar()
        raise
    finally:
        observador.cerrar()
