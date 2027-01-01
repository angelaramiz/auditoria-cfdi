"""Puente firmado entre los servicios independientes de Auditoría y Contabilidad.

Cada servicio vive con su propia base de datos y sigue operando solo. Cuando
una empresa tiene los dos, un enlace por token permite compartir:

- **Auditoría -> Contabilidad**: facturas del periodo con sus conceptos y el
  veredicto de la fuente de verdad. Contabilidad las guarda en su propia base
  para clasificarlas sin tener que volver a descargarlas del SAT.
- **Contabilidad -> Auditoría**: la base contable por factura que resultó de
  las pólizas del mes. Auditoría la usa en el hecho ``contabilidad`` de la
  fuente de verdad para contrastarla contra el XML.

El servicio que comparte datos emite una clave (solo se guarda su hash); el
que los consume la guarda cifrada con la bóveda. La conexión se hace por HTTPS
y se puede revocar en cualquier momento.
"""

from __future__ import annotations

import json
import secrets
import urllib.parse
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

import red_segura
from boveda import cifrar_secreto, descifrar_secreto
from conceptos import sincronizar_conceptos
from seguridad import huella_token
from servicio import NOMBRES, SERVICIO_PAR, SERVICIOS, nombre_servicio, servicio_actual
import segunda_revision


class ErrorPuente(ValueError):
    """Error de configuración o de comunicación del puente."""


# --- utilidades -------------------------------------------------------------

def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num_txt(valor: Any, decimales: int = 2) -> str:
    cuantia = Decimal(1).scaleb(-decimales)
    if valor is None:
        return format(Decimal(0).quantize(cuantia), "f")
    return format(Decimal(str(valor)).quantize(cuantia), "f")


def _num_opcional_txt(valor: Any, decimales: int = 6) -> str | None:
    if valor is None:
        return None
    return _num_txt(valor, decimales)


def _fecha(valor: Any) -> date:
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    return date.fromisoformat(str(valor)[:10])


def _fecha_hora(valor: Any) -> datetime | None:
    if not valor:
        return None
    if isinstance(valor, datetime):
        return valor
    return datetime.fromisoformat(str(valor))


def _validar_periodo(anio: Any, mes: Any) -> tuple[int, int]:
    try:
        anio_int, mes_int = int(anio), int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorPuente("El periodo debe indicar año y mes.") from error
    if not (2000 <= anio_int <= 2100) or not (1 <= mes_int <= 12):
        raise ErrorPuente("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.")
    return anio_int, mes_int


def _empresa(con, tenant_id) -> dict:
    fila = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not fila:
        raise ErrorPuente("La empresa no existe.")
    return {"rfc": fila["rfc"], "nombre": fila["nombre"]}


def _misma_empresa(paquete: dict, empresa: dict) -> None:
    rfc_paquete = str(((paquete or {}).get("empresa") or {}).get("rfc") or "").strip().upper()
    if rfc_paquete != str(empresa["rfc"]).strip().upper():
        raise ErrorPuente(
            f"El paquete es de la empresa {rfc_paquete or 'desconocida'} y esta empresa es {empresa['rfc']}."
        )


# --- claves de entrada (lo que este servicio comparte) ----------------------

def crear_clave(con, tenant_id, usuario_id, servicio: str, etiqueta: str = "") -> dict:
    if servicio not in SERVICIOS:
        raise ErrorPuente("Servicio inválido para la clave de enlace.")
    token = secrets.token_urlsafe(32)
    etiqueta = (etiqueta or "").strip()[:80] or "Enlace"
    fila = con.execute(
        """
        INSERT INTO puente_claves (tenant_id, servicio, etiqueta, token_hash, creado_por)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id, servicio, etiqueta, activo, creado_en
        """,
        (str(tenant_id), servicio, etiqueta, huella_token(token), str(usuario_id) if usuario_id else None),
    ).fetchone()
    return {
        "id": str(fila["id"]),
        "servicio": fila["servicio"],
        "etiqueta": fila["etiqueta"],
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat() if fila["creado_en"] else None,
        "token": token,  # se muestra una sola vez; en la base solo queda el hash
    }


def listar_claves(con) -> list[dict]:
    filas = con.execute(
        "SELECT id, servicio, etiqueta, activo, creado_en, usado_en FROM puente_claves ORDER BY creado_en DESC"
    ).fetchall()
    return [
        {
            "id": str(f["id"]),
            "servicio": f["servicio"],
            "etiqueta": f["etiqueta"],
            "activo": f["activo"],
            "creado_en": f["creado_en"].isoformat() if f["creado_en"] else None,
            "usado_en": f["usado_en"].isoformat() if f["usado_en"] else None,
        }
        for f in filas
    ]


def revocar_clave(con, clave_id) -> dict:
    fila = con.execute(
        "UPDATE puente_claves SET activo = false WHERE id = %s RETURNING id", (str(clave_id),)
    ).fetchone()
    if not fila:
        raise ErrorPuente("Clave de enlace no encontrada.")
    return {"id": str(fila["id"]), "revocada": True}


# --- conexiones de salida (a dónde le pide datos este servicio) -------------

def guardar_conexion(con, tenant_id, usuario_id, servicio_remoto: str, url: str, token: str) -> dict:
    actual = servicio_actual()
    if servicio_remoto not in SERVICIOS or servicio_remoto == actual:
        raise ErrorPuente(
            f"El servicio de {nombre_servicio(actual)} solo se puede conectar con {nombre_servicio(SERVICIO_PAR[actual])}."
        )
    url = (url or "").strip().rstrip("/")
    try:
        red_segura.validar_url_publica(url, exigir_https=True)
    except red_segura.ErrorRed as error:
        raise ErrorPuente(str(error)) from error
    if len(url) > 300:
        raise ErrorPuente("La URL del servicio remoto es demasiado larga.")
    token = (token or "").strip()
    if len(token) < 20:
        raise ErrorPuente("El token de enlace no es válido.")
    fila = con.execute(
        """
        INSERT INTO puente_conexiones (tenant_id, servicio_remoto, url, token_cifrado, activo, creado_por)
        VALUES (%s, %s, %s, %s, true, %s)
        ON CONFLICT (tenant_id, servicio_remoto) DO UPDATE SET
            url = EXCLUDED.url,
            token_cifrado = EXCLUDED.token_cifrado,
            activo = true,
            actualizado_en = now()
        RETURNING id, servicio_remoto, url, activo, actualizado_en
        """,
        (
            str(tenant_id),
            servicio_remoto,
            url,
            cifrar_secreto(token),
            str(usuario_id) if usuario_id else None,
        ),
    ).fetchone()
    return {
        "id": str(fila["id"]),
        "servicio_remoto": fila["servicio_remoto"],
        "url": fila["url"],
        "activo": fila["activo"],
        "actualizado_en": fila["actualizado_en"].isoformat() if fila["actualizado_en"] else None,
    }


def listar_conexiones(con) -> list[dict]:
    filas = con.execute(
        """
        SELECT id, servicio_remoto, url, activo, sincronizado_en, ultimo_resultado, actualizado_en
          FROM puente_conexiones
         ORDER BY creado_en
        """
    ).fetchall()
    salida = []
    for f in filas:
        ultimo = f["ultimo_resultado"]
        if isinstance(ultimo, str):
            try:
                ultimo = json.loads(ultimo)
            except ValueError:
                ultimo = None
        salida.append(
            {
                "id": str(f["id"]),
                "servicio_remoto": f["servicio_remoto"],
                "url": f["url"],
                "activo": f["activo"],
                "sincronizado_en": f["sincronizado_en"].isoformat() if f["sincronizado_en"] else None,
                "ultimo_resultado": ultimo,
                "actualizado_en": f["actualizado_en"].isoformat() if f["actualizado_en"] else None,
            }
        )
    return salida


def eliminar_conexion(con, servicio_remoto: str) -> dict:
    fila = con.execute(
        "DELETE FROM puente_conexiones WHERE servicio_remoto = %s RETURNING id", (servicio_remoto,)
    ).fetchone()
    if not fila:
        raise ErrorPuente("No hay una conexión guardada con ese servicio.")
    return {"id": str(fila["id"]), "eliminada": True}


# --- autenticación del servicio remoto --------------------------------------

def resolver_clave(conexion, token: str) -> tuple[str, str]:
    """Devuelve (tenant_id, clave_id) para un token de enlace válido de este servicio."""
    token = (token or "").strip()
    if not token:
        raise ErrorPuente("Falta el token de enlace.")
    with conexion() as con:
        fila = con.execute("SELECT * FROM puente_resolver_clave(%s)", (huella_token(token),)).fetchone()
    if not fila or not fila["activo"]:
        raise ErrorPuente("Token de enlace inválido o revocado.")
    if fila["servicio"] != servicio_actual():
        raise ErrorPuente("El token de enlace no corresponde a este servicio.")
    return str(fila["tenant_id"]), str(fila["clave_id"])


# --- paquete de Auditoría -> Contabilidad -----------------------------------

def paquete_auditoria(con, tenant_id, anio: int, mes: int) -> dict:
    """Facturas del mes con conceptos y veredicto de verdad, listas para Contabilidad."""
    from resultados import intervalo_mes

    anio, mes = _validar_periodo(anio, mes)
    inicio, fin = intervalo_mes(anio, mes)
    empresa = _empresa(con, tenant_id)
    filas = con.execute(
        """
        SELECT id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
               fecha, fecha_hora, moneda, tipo_cambio, metodo_pago, forma_pago, uso_cfdi,
               exportacion, regimen_emisor, regimen_receptor, subtotal, descuento, total,
               iva_trasladado, iva_retenido, isr_retenido, ieps, estatus_sat,
               uuid_relacionado, xml_hash, desglose_impuestos
          FROM facturas
         WHERE fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi
        """,
        (inicio, fin),
    ).fetchall()
    ids = [f["id"] for f in filas]
    segundas_por_factura: dict[Any, dict] = {}
    if ids:
        filas_segunda = con.execute(
            "SELECT * FROM flujo_segunda_revision "
            "WHERE tenant_id = %s AND factura_id = ANY(%s) AND estado = 'vigente' "
            "ORDER BY otorgado_en DESC, id DESC",
            (str(tenant_id), ids),
        ).fetchall()
        facturas_por_id = {f["id"]: dict(f) for f in filas}
        for fila_segunda in filas_segunda:
            factura = facturas_por_id.get(fila_segunda["factura_id"])
            if not factura:
                continue
            if not segunda_revision.vigente_valida(con, str(tenant_id), factura):
                continue
            segundas_por_factura.setdefault(fila_segunda["factura_id"], dict(fila_segunda))
    facturas_con_desglose = {f["id"] for f in filas if f["desglose_impuestos"]}
    conceptos_por: dict[Any, list[dict]] = {}
    if ids:
        filas_conceptos = con.execute(
            """
            SELECT id, factura_id, clave_prod_serv, clave_unidad, objeto_imp, descripcion, cantidad,
                   valor_unitario, descuento, tasa_iva, iva_exento, tasa_ieps, importe
              FROM conceptos
             WHERE factura_id = ANY(%s)
             ORDER BY factura_id, id
            """,
            (ids,),
        ).fetchall()
        concepto_ids = [c["id"] for c in filas_conceptos]
        impuestos_por: dict[Any, list[dict]] = {}
        if concepto_ids:
            for imp in con.execute(
                """
                SELECT concepto_id, tipo, impuesto, base, tipo_factor, tasa_o_cuota, importe
                  FROM concepto_impuestos
                 WHERE tenant_id = %s AND concepto_id = ANY(%s)
                 ORDER BY concepto_id, orden, id
                """,
                (str(tenant_id), concepto_ids),
            ).fetchall():
                impuestos_por.setdefault(imp["concepto_id"], []).append(
                    {
                        "tipo": imp["tipo"],
                        "impuesto": imp["impuesto"],
                        "base": _num_txt(imp["base"], 6),
                        "tipo_factor": imp["tipo_factor"],
                        "tasa_o_cuota": _num_opcional_txt(imp["tasa_o_cuota"]),
                        "importe": _num_opcional_txt(imp["importe"]),
                    }
                )
        for c in filas_conceptos:
            concepto = {
                "clave_prod_serv": c["clave_prod_serv"],
                "clave_unidad": c.get("clave_unidad") or "",
                "objeto_imp": c.get("objeto_imp") or "",
                "descripcion": c["descripcion"],
                "cantidad": _num_txt(c["cantidad"], 4),
                "valor_unitario": _num_txt(c["valor_unitario"], 4),
                "descuento": _num_txt(c["descuento"], 2),
                "tasa_iva": _num_txt(c["tasa_iva"], 4),
                "iva_exento": bool(c["iva_exento"]),
                "tasa_ieps": _num_txt(c["tasa_ieps"], 4),
                "importe": _num_txt(c["importe"], 2),
            }
            if c["factura_id"] in facturas_con_desglose:
                concepto["impuestos"] = impuestos_por.get(c["id"], [])
            conceptos_por.setdefault(c["factura_id"], []).append(concepto)

    verificacion: dict[str, dict] = {}
    try:
        import verdad
        resumen = verdad.resumen_periodo(con, tenant_id, anio, mes)
        for exp in resumen.get("expedientes", []):
            verificacion[str(exp["factura_uuid"])] = {
                "veredicto": exp.get("veredicto"),
                "contradictorios": int(exp.get("contradictorios") or 0),
                "no_verificables": int(exp.get("no_verificables") or 0),
                "total_hechos": int(exp.get("total_hechos") or 0),
            }
    except Exception:  # noqa: BLE001 - la verdad es un extra informativo del paquete
        verificacion = {}

    facturas = []
    for f in filas:
        uuid = str(f["uuid_cfdi"])
        facturas.append(
            {
                "uuid_cfdi": uuid,
                "tipo": (f["tipo"] or "I").strip(),
                "rfc_emisor": f["rfc_emisor"],
                "nombre_emisor": f["nombre_emisor"],
                "rfc_receptor": f["rfc_receptor"],
                "nombre_receptor": f.get("nombre_receptor") or "",
                "fecha": f["fecha"].isoformat(),
                "fecha_hora": f["fecha_hora"].isoformat() if f["fecha_hora"] else None,
                "moneda": (f["moneda"] or "MXN").strip(),
                "tipo_cambio": _num_txt(f["tipo_cambio"], 6),
                "metodo_pago": (f["metodo_pago"] or "PUE").strip(),
                "forma_pago": (f["forma_pago"] or "99").strip(),
                "uso_cfdi": f.get("uso_cfdi") or "",
                "exportacion": f.get("exportacion") or "",
                "regimen_emisor": f.get("regimen_emisor") or "",
                "regimen_receptor": f.get("regimen_receptor") or "",
                "subtotal": _num_txt(f["subtotal"], 2),
                "descuento": _num_txt(f["descuento"], 2),
                "total": _num_txt(f["total"], 2),
                "iva_trasladado": _num_txt(f["iva_trasladado"], 2),
                "iva_retenido": _num_txt(f["iva_retenido"], 2),
                "isr_retenido": _num_txt(f["isr_retenido"], 2),
                "ieps": _num_txt(f["ieps"], 2),
                "estatus_sat": f["estatus_sat"],
                "uuid_relacionado": f["uuid_relacionado"],
                "xml_hash": f["xml_hash"],
                "desglose_impuestos": bool(f["desglose_impuestos"]),
                "conceptos": conceptos_por.get(f["id"], []),
                "verificacion": verificacion.get(uuid),
                "segunda_revision": segunda_revision.segunda_revision_publica(
                    segundas_por_factura.get(f["id"])
                ),
            }
        )
    return {
        "servicio": "auditoria",
        "version": 1,
        "empresa": empresa,
        "periodo": {"anio": anio, "mes": mes, "desde": inicio.isoformat(), "hasta": fin.isoformat()},
        "generado_en": _ahora(),
        "desglose_impuestos": True,
        "facturas": facturas,
        "verificacion": verificacion,
    }


_UPSERT_FACTURA = """
INSERT INTO facturas (
    tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, nombre_receptor,
    fecha, fecha_hora, moneda, tipo_cambio, metodo_pago, forma_pago, uso_cfdi,
    exportacion, regimen_emisor, regimen_receptor, subtotal, descuento, total,
    iva_trasladado, iva_retenido, isr_retenido, ieps, estatus_sat, uuid_relacionado, xml_hash,
    desglose_impuestos
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
)
ON CONFLICT (tenant_id, uuid_cfdi) DO UPDATE SET
    tipo = EXCLUDED.tipo,
    rfc_emisor = EXCLUDED.rfc_emisor,
    nombre_emisor = EXCLUDED.nombre_emisor,
    rfc_receptor = EXCLUDED.rfc_receptor,
    nombre_receptor = COALESCE(NULLIF(EXCLUDED.nombre_receptor, ''), facturas.nombre_receptor),
    fecha = EXCLUDED.fecha,
    fecha_hora = COALESCE(EXCLUDED.fecha_hora, facturas.fecha_hora),
    moneda = EXCLUDED.moneda,
    tipo_cambio = EXCLUDED.tipo_cambio,
    metodo_pago = EXCLUDED.metodo_pago,
    forma_pago = EXCLUDED.forma_pago,
    uso_cfdi = COALESCE(NULLIF(EXCLUDED.uso_cfdi, ''), facturas.uso_cfdi),
    exportacion = COALESCE(NULLIF(EXCLUDED.exportacion, ''), facturas.exportacion),
    regimen_emisor = COALESCE(NULLIF(EXCLUDED.regimen_emisor, ''), facturas.regimen_emisor),
    regimen_receptor = COALESCE(NULLIF(EXCLUDED.regimen_receptor, ''), facturas.regimen_receptor),
    subtotal = EXCLUDED.subtotal,
    descuento = EXCLUDED.descuento,
    total = EXCLUDED.total,
    iva_trasladado = EXCLUDED.iva_trasladado,
    iva_retenido = EXCLUDED.iva_retenido,
    isr_retenido = EXCLUDED.isr_retenido,
    ieps = EXCLUDED.ieps,
    estatus_sat = CASE
        WHEN EXCLUDED.estatus_sat = 'vigente' AND facturas.estatus_sat <> 'vigente'
        THEN facturas.estatus_sat
        ELSE EXCLUDED.estatus_sat
    END,
    uuid_relacionado = EXCLUDED.uuid_relacionado,
    xml_hash = COALESCE(EXCLUDED.xml_hash, facturas.xml_hash),
    desglose_impuestos = (facturas.desglose_impuestos OR EXCLUDED.desglose_impuestos)
RETURNING id, (xmax = 0) AS creada
"""

def _sincronizar_segunda_revision_puente(con, tenant_id: str, factura_id: Any, uuid: str, seg: Any) -> None:
    """Refleja en Contabilidad la segunda revisión vigente que reporta Auditoría."""
    existente = con.execute(
        "SELECT * FROM flujo_segunda_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' "
        "ORDER BY otorgado_en DESC, id DESC LIMIT 1 FOR UPDATE",
        (tenant_id, str(factura_id)),
    ).fetchone()
    activa = isinstance(seg, dict) and seg.get("estado", "vigente") == "vigente" and bool(seg.get("huella_resultado"))
    if not activa:
        if existente:
            con.execute(
                "UPDATE flujo_segunda_revision SET estado = 'anulada', anulado_en = now(), "
                "motivo_anulacion = 'Auditoría reportó que la segunda revisión ya no está vigente' "
                "WHERE id = %s",
                (existente["id"],),
            )
        return
    actor = seg.get("otorgado_por") if isinstance(seg.get("otorgado_por"), dict) else {}
    if existente and existente.get("huella_resultado") == seg.get("huella_resultado")             and existente.get("otorgado_por_email") == actor.get("email")             and existente.get("motivo") == seg.get("motivo")             and existente.get("huella_factura") == seg.get("huella_factura"):
        return
    if existente:
        con.execute(
            "UPDATE flujo_segunda_revision SET estado = 'anulada', anulado_en = now(), "
            "motivo_anulacion = 'Reemplazada por una segunda revisión más reciente de Auditoría' "
            "WHERE id = %s",
            (existente["id"],),
        )
    # El espejo de Contabilidad no tiene la fila de auditoría del sistema de
    # Auditoría (vive en otra base); guarda su referencia informativa y los
    # datos de la confirmación. La constancia de cierre se pide en vivo.
    con.execute(
        "INSERT INTO flujo_segunda_revision "
        "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, otorgado_por_email, "
        " otorgado_por_nombre, otorgado_en, motivo, huella_resultado, huella_factura, "
        " auditoria_sistema_id, sistema_version_reglas, sistema_ejecutada_en, sistema_resultado, estado) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()), %s, %s, %s, NULL, %s, %s, %s, 'vigente')",
        (
            tenant_id,
            str(factura_id),
            uuid,
            seg.get("origen") or "usuario",
            actor.get("id"),
            actor.get("email"),
            actor.get("nombre"),
            seg.get("otorgado_en"),
            seg.get("motivo"),
            seg.get("huella_resultado"),
            seg.get("huella_factura"),
            seg.get("sistema_version_reglas"),
            seg.get("sistema_ejecutada_en"),
            seg.get("sistema_resultado"),
        ),
    )


def importar_paquete_auditoria(con, tenant_id, paquete: dict) -> dict:
    """Guarda en la base de Contabilidad las facturas que comparte Auditoría."""
    if not isinstance(paquete, dict) or paquete.get("servicio") != "auditoria":
        raise ErrorPuente("El paquete no viene del servicio de Auditoría.")
    empresa = _empresa(con, tenant_id)
    _misma_empresa(paquete, empresa)
    facturas = paquete.get("facturas")
    if not isinstance(facturas, list):
        raise ErrorPuente("El paquete de Auditoría no trae la lista de facturas.")
    nuevas = actualizadas = conceptos_guardados = 0
    periodos: set[tuple[int, int]] = set()
    for f in facturas:
        if not isinstance(f, dict) or not str(f.get("uuid_cfdi") or "").strip():
            raise ErrorPuente("El paquete de Auditoría trae una factura sin UUID.")
        conceptos_factura = f.get("conceptos")
        if "desglose_impuestos" in f:
            con_desglose = f.get("desglose_impuestos") is True
        elif "desglose_impuestos" in paquete:
            con_desglose = paquete.get("desglose_impuestos") is True
        else:
            con_desglose = (
                isinstance(conceptos_factura, list)
                and len(conceptos_factura) > 0
                and all(isinstance(c, dict) and "impuestos" in c for c in conceptos_factura)
            )
        if con_desglose:
            con_desglose = isinstance(conceptos_factura, list) and all(
                isinstance(c, dict) and "impuestos" in c for c in conceptos_factura
            )
        try:
            fecha = _fecha(f["fecha"])
            uuid = str(f["uuid_cfdi"]).strip()
            fila = con.execute(
                _UPSERT_FACTURA,
                (
                    str(tenant_id),
                    uuid,
                    str(f.get("tipo") or "I").strip() or "I",
                    str(f["rfc_emisor"]).strip().upper(),
                    str(f["nombre_emisor"]),
                    str(f["rfc_receptor"]).strip().upper(),
                    str(f.get("nombre_receptor") or ""),
                    fecha,
                    _fecha_hora(f.get("fecha_hora")),
                    (str(f.get("moneda") or "MXN").strip() or "MXN"),
                    Decimal(str(f.get("tipo_cambio") or "1")),
                    (str(f.get("metodo_pago") or "PUE").strip() or "PUE"),
                    (str(f.get("forma_pago") or "99").strip() or "99"),
                    str(f.get("uso_cfdi") or "")[:4],
                    str(f.get("exportacion") or "")[:2],
                    str(f.get("regimen_emisor") or "")[:3],
                    str(f.get("regimen_receptor") or "")[:3],
                    Decimal(str(f.get("subtotal") or "0")),
                    Decimal(str(f.get("descuento") or "0")),
                    Decimal(str(f.get("total") or "0")),
                    Decimal(str(f.get("iva_trasladado") or "0")),
                    Decimal(str(f.get("iva_retenido") or "0")),
                    Decimal(str(f.get("isr_retenido") or "0")),
                    Decimal(str(f.get("ieps") or "0")),
                    str(f.get("estatus_sat") or "vigente"),
                    f.get("uuid_relacionado"),
                    f.get("xml_hash"),
                    con_desglose,
                ),
            ).fetchone()
        except (KeyError, ValueError, TypeError, ArithmeticError) as error:
            raise ErrorPuente("El paquete de Auditoría trae una factura incompleta o inválida.") from error
        if fila["creada"]:
            nuevas += 1
        else:
            actualizadas += 1
        factura_id = fila["id"]
        if "segunda_revision" in f:
            _sincronizar_segunda_revision_puente(
                con, str(tenant_id), factura_id, uuid, f.get("segunda_revision")
            )
        nuevos = f.get("conceptos") or []
        if not isinstance(nuevos, list):
            raise ErrorPuente("El paquete de Auditoría trae conceptos inválidos.")
        if not con_desglose:
            nuevos = [
                {k: v for k, v in c.items() if k != "impuestos"} if isinstance(c, dict) else c
                for c in nuevos
            ]
        try:
            # Misma reconciliación que la ingesta local: ids estables por
            # contenido, sin reutilizar el id de un concepto cambiado.
            resultado = sincronizar_conceptos(con, tenant_id, factura_id, nuevos)
        except (KeyError, ValueError, TypeError, ArithmeticError) as error:
            raise ErrorPuente("El paquete de Auditoría trae un concepto incompleto o inválido.") from error
        conceptos_guardados += int(resultado["total"])
        if not con_desglose:
            if int(resultado.get("insertados", 0)) or int(resultado.get("eliminados", 0)):
                # Un paquete viejo que reemplazó total o parcialmente los
                # conceptos deja renglones huérfanos de los conceptos que sí
                # se conservaron. No se declara un desglose parcial como
                # completo: se borran los renglones restantes y la marca queda
                # en false. Un paquete nuevo posterior la restaura.
                con.execute(
                    "DELETE FROM concepto_impuestos WHERE tenant_id = %s AND factura_id = %s",
                    (str(tenant_id), str(factura_id)),
                )
                con.execute(
                    "UPDATE facturas SET desglose_impuestos = false WHERE tenant_id = %s AND id = %s",
                    (str(tenant_id), str(factura_id)),
                )
            else:
                # Si no cambió ningún concepto, la marca refleja si quedan
                # renglones guardados (factura nueva de paquete viejo: false).
                con.execute(
                    """
                    UPDATE facturas f
                       SET desglose_impuestos = EXISTS (
                           SELECT 1
                             FROM concepto_impuestos ci
                            WHERE ci.tenant_id = f.tenant_id AND ci.factura_id = f.id
                       )
                     WHERE f.tenant_id = %s AND f.id = %s
                    """,
                    (str(tenant_id), str(factura_id)),
                )
        periodos.add((fecha.year, fecha.month))
    return {
        "facturas_nuevas": nuevas,
        "facturas_actualizadas": actualizadas,
        "conceptos": conceptos_guardados,
        "periodos": [{"anio": a, "mes": m} for a, m in sorted(periodos)],
        "verificacion": paquete.get("verificacion") or {},
    }


# --- paquete de Contabilidad -> Auditoría -----------------------------------

def _aporte_contable_centavos(fila: dict) -> int:
    """Aporte a la base de resultados con signo, igual que en la fuente de verdad."""
    from resultados import a_centavos

    debe = a_centavos(fila.get("debe"))
    haber = a_centavos(fila.get("haber"))
    es_ingreso = fila.get("tipo_cuenta") == "ingreso" or (
        fila.get("tipo_cuenta") == "sin_clasificar" and fila.get("ambito") == "emitida"
    )
    return (haber - debe) if es_ingreso else (debe - haber)


def _marca_paquete_contabilidad(paquete: dict, facturas: list) -> dict:
    """Interpreta la marca de mes completo de un paquete de Contabilidad.

    Un paquete de la versión anterior (sin ``completo``/``incompleto``) no se
    asume completo: queda como incompleto para que Auditoría no confirme el
    hecho contable hasta recibir una marca explícita del mes completo. Es una
    función pura para poder probar la compatibilidad sin base de datos.

    Un paquete contradictorio (marcas completo/incompleto que se contradicen,
    ``completo`` con pendientes mayores que cero, o pendientes negativos,
    booleanos o inválidos) tampoco se guarda como completo.
    """
    resumen = paquete.get("resumen") if isinstance(paquete.get("resumen"), dict) else {}
    sin_clasificar = 0
    for factura in facturas:
        if isinstance(factura, dict):
            try:
                sin_clasificar += max(0, int(factura.get("sin_clasificar") or 0))
            except (TypeError, ValueError):
                continue

    def _entero(valor):
        """Devuelve (conteo no negativo o None, ¿es inválido?)."""
        if valor is None:
            return None, False
        if isinstance(valor, bool):
            # Un booleano no es un conteo de pendientes; no se toma como 0.
            return None, True
        try:
            numero = int(valor)
        except (TypeError, ValueError):
            return None, True
        if numero < 0:
            return None, True
        return numero, False

    pendiente_arriba, invalido_arriba = _entero(paquete.get("pendientes"))
    pendiente_resumen, invalido_resumen = _entero(resumen.get("pendientes"))
    pendientes_declarados = [v for v in (pendiente_arriba, pendiente_resumen) if v is not None]
    hay_pendiente_invalido = invalido_arriba or invalido_resumen
    completo_declarado = paquete.get("completo")
    incompleto_declarado = paquete.get("incompleto")
    marca_presente = isinstance(completo_declarado, bool) or isinstance(incompleto_declarado, bool)

    if not marca_presente:
        pendientes = max([0, sin_clasificar, *pendientes_declarados])
        motivo = (
            "El paquete de Contabilidad no trae marca explícita de mes completo "
            "(versión anterior del puente); no se asume completo."
        )
        if hay_pendiente_invalido:
            motivo += " El conteo de pendientes es negativo o inválido; tampoco se asume completo."
        return {
            "completo": False,
            "incompleto": True,
            "pendientes": pendientes,
            "sin_clasificar": sin_clasificar,
            "marca_presente": False,
            "motivo": motivo,
        }

    contradictorio_marcas = False
    if isinstance(completo_declarado, bool) and isinstance(incompleto_declarado, bool):
        # Si las dos marcas se contradicen, prevalece el estado conservador.
        completo_base = completo_declarado and not incompleto_declarado
        contradictorio_marcas = completo_declarado == incompleto_declarado
    elif isinstance(completo_declarado, bool):
        completo_base = completo_declarado
    else:
        completo_base = not bool(incompleto_declarado)

    pendientes = max([0, sin_clasificar, *pendientes_declarados])
    completo_con_pendientes = bool(completo_base and (pendientes > 0 or sin_clasificar > 0))
    contradictorio = contradictorio_marcas or hay_pendiente_invalido or completo_con_pendientes
    completo = bool(completo_base) and not contradictorio and sin_clasificar == 0 and pendientes == 0

    partes = []
    if contradictorio_marcas:
        partes.append("el paquete se contradice entre completo e incompleto")
    if hay_pendiente_invalido:
        partes.append("el paquete trae un conteo de pendientes negativo o inválido")
    if completo_con_pendientes:
        partes.append("el paquete dice completo pero reporta pendientes")
    if not completo_base:
        partes.append("Contabilidad marcó el paquete como incompleto")
    if pendientes:
        partes.append(f"quedan {pendientes} renglón(es) pendientes de clasificar")
    if sin_clasificar:
        partes.append(f"{sin_clasificar} línea(s) SIN-CLASIFICAR")
    if contradictorio:
        partes.append("no se guarda como completo")
    motivo = "; ".join(partes) + "." if partes else "El mes está completo y sin pendientes."
    return {
        "completo": completo,
        "incompleto": not completo,
        "pendientes": pendientes,
        "sin_clasificar": sin_clasificar,
        "marca_presente": True,
        "motivo": motivo,
    }


def paquete_contabilidad(con, tenant_id, anio: int, mes: int) -> dict:
    """Base contable por factura del mes, más el resumen de alertas y pendientes.

    Si el mes está cerrado, las cifras salen de la foto vigente (pólizas,
    resumen de alertas y pendientes) y se agregan los metadatos del cierre.
    """
    import alertas
    import cierre_mes
    import cola_contable
    from resultados import generar_polizas

    anio, mes = _validar_periodo(anio, mes)
    empresa = _empresa(con, tenant_id)
    activo = cierre_mes.foto_activa(con, tenant_id, anio, mes)
    metadatos_cierre: dict = {
        "cerrado": False,
        "version": None,
        "usuario": None,
        "fecha": None,
        "hash": None,
        "numero_diferencias": 0,
        "estado_cierre": "borrador",
        "borrador": True,
        "iva": None,
        "libro_iva": None,
    }
    if activo:
        cierre = activo["cierre"]
        foto = activo["foto"]
        estado = foto.get("estado_resultados") or {}
        polizas = foto.get("polizas") or []
        alerta_res = foto.get("alertas") or {}
        diferencias = cierre_mes.diferencias(
            con, tenant_id, anio, mes, verificar_iva=False
        )
        metadatos_cierre = {
            **cierre_mes.campos_cierre_publicos(
                cierre,
                diferencias=diferencias,
                iva=foto.get("iva") or {},
                hash_verificado=cierre_mes.verificar_hash_foto(cierre, foto),
            ),
            "iva": foto.get("iva") or {},
            "libro_iva": foto.get("libro_iva"),
        }
    else:
        estado = cola_contable.calcular_estado_resultados(con, tenant_id, anio, mes)
        polizas = generar_polizas(estado)
        alerta_res = alertas.generar_alertas(con, tenant_id, anio, mes)
    por_factura: dict[str, dict] = {}
    for poliza in polizas:
        uuid = str(poliza.get("factura_uuid") or "").strip()
        if not uuid:
            continue
        registro = por_factura.setdefault(
            uuid,
            {"factura_uuid": uuid, "base_centavos": 0, "lineas": 0, "cuentas": set(), "sin_clasificar": 0},
        )
        registro["base_centavos"] += _aporte_contable_centavos(poliza)
        registro["lineas"] += 1
        codigo = str(poliza.get("cuenta_codigo") or "")
        if codigo:
            registro["cuentas"].add(codigo)
        if codigo == "SIN-CLASIFICAR":
            registro["sin_clasificar"] += 1
    facturas = [
        {
            "factura_uuid": r["factura_uuid"],
            "base_centavos": int(r["base_centavos"]),
            "lineas": int(r["lineas"]),
            "cuentas": sorted(r["cuentas"]),
            "sin_clasificar": int(r["sin_clasificar"]),
        }
        for r in sorted(por_factura.values(), key=lambda x: x["factura_uuid"])
    ]
    periodo = estado.get("periodo") or {}
    estado_clasificacion = estado.get("estado_clasificacion") or {}
    pendientes = int(estado_clasificacion.get("pendientes") or 0)
    sin_clasificar_total = sum(f["sin_clasificar"] for f in facturas)
    incompleto = bool(pendientes > 0 or sin_clasificar_total > 0)
    resumen = {
        "facturas": len(facturas),
        "base_total_centavos": sum(f["base_centavos"] for f in facturas),
        "base_clasificada": estado.get("cuadre", {}).get("base_clasificada"),
        "base_sin_clasificar": estado.get("cuadre", {}).get("base_sin_clasificar"),
        "cuadra": bool(estado.get("cuadre", {}).get("cuadra")),
        "estado": estado.get("estado"),
        "completo": bool(estado_clasificacion.get("completo")) and not incompleto,
        "incompleto": incompleto,
        "pendientes": pendientes,
        "sin_clasificar": sin_clasificar_total,
        "preguntas_abiertas": int(estado_clasificacion.get("preguntas_abiertas") or 0),
        "alertas": int(alerta_res.get("resumen", {}).get("total") or 0),
        "alertas_por_gravedad": alerta_res.get("resumen", {}).get("por_gravedad", {}),
    }
    return {
        "servicio": "contabilidad",
        "version": 1,
        "empresa": empresa,
        "periodo": {
            "anio": anio,
            "mes": mes,
            "desde": periodo.get("desde"),
            "hasta": periodo.get("hasta"),
        },
        "generado_en": _ahora(),
        # Opción A: el mes siempre viaja (200) aunque esté incompleto, con marca
        # explícita para que Auditoría no confirme la base con pendientes.
        "completo": not incompleto,
        "incompleto": incompleto,
        "exportable": not incompleto,
        "pendientes": pendientes,
        "motivo_incompleto": (
            f"Mes incompleto: {pendientes} renglón(es) pendientes y {sin_clasificar_total} línea(s) SIN-CLASIFICAR."
            if incompleto else ""
        ),
        "facturas": facturas,
        "resumen": resumen,
        **metadatos_cierre,
    }


def importar_paquete_contabilidad(con, tenant_id, paquete: dict) -> dict:
    """Guarda en Auditoría la base contable del mes que comparte Contabilidad."""
    if not isinstance(paquete, dict) or paquete.get("servicio") != "contabilidad":
        raise ErrorPuente("El paquete no viene del servicio de Contabilidad.")
    empresa = _empresa(con, tenant_id)
    _misma_empresa(paquete, empresa)
    try:
        periodo = paquete.get("periodo") or {}
        anio, mes = _validar_periodo(periodo.get("anio"), periodo.get("mes"))
    except ErrorPuente:
        raise
    except Exception as error:  # noqa: BLE001
        raise ErrorPuente("El paquete de Contabilidad no indica un periodo válido.") from error
    facturas = paquete.get("facturas")
    if not isinstance(facturas, list):
        raise ErrorPuente("El paquete de Contabilidad no trae la lista de facturas.")
    marca = _marca_paquete_contabilidad(paquete, facturas)
    completa_para_guardar = (
        (True if marca["completo"] else False) if marca["marca_presente"] else None
    )
    con.execute(
        "DELETE FROM puente_contabilidad WHERE periodo_anio = %s AND periodo_mes = %s", (anio, mes)
    )
    # La marca del periodo se guarda aunque el paquete no traiga facturas y
    # siempre se actualiza, incluso a NULL cuando llega un paquete viejo.
    con.execute(
        """
        INSERT INTO puente_contabilidad_periodos (
            tenant_id, periodo_anio, periodo_mes, paquete_completo,
            paquete_pendientes, importado_en
        ) VALUES (%s, %s, %s, %s, %s, now())
        ON CONFLICT (tenant_id, periodo_anio, periodo_mes) DO UPDATE SET
            paquete_completo = EXCLUDED.paquete_completo,
            paquete_pendientes = EXCLUDED.paquete_pendientes,
            importado_en = now()
        """,
        (
            str(tenant_id),
            anio,
            mes,
            completa_para_guardar,
            int(marca["pendientes"]),
        ),
    )
    guardadas = 0
    for f in facturas:
        if not isinstance(f, dict) or not str(f.get("factura_uuid") or "").strip():
            raise ErrorPuente("El paquete de Contabilidad trae una factura sin UUID.")
        try:
            uuid = str(f["factura_uuid"]).strip()
            cuentas = [str(c)[:40] for c in (f.get("cuentas") or [])]
            con.execute(
                """
                INSERT INTO puente_contabilidad (
                    tenant_id, factura_uuid, periodo_anio, periodo_mes, base_centavos,
                    lineas, cuentas, sin_clasificar, origen, importado_en,
                    paquete_completo, paquete_pendientes
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'contabilidad', now(), %s, %s)
                ON CONFLICT (tenant_id, factura_uuid) DO UPDATE SET
                    periodo_anio = EXCLUDED.periodo_anio,
                    periodo_mes = EXCLUDED.periodo_mes,
                    base_centavos = EXCLUDED.base_centavos,
                    lineas = EXCLUDED.lineas,
                    cuentas = EXCLUDED.cuentas,
                    sin_clasificar = EXCLUDED.sin_clasificar,
                    origen = EXCLUDED.origen,
                    importado_en = now(),
                    paquete_completo = EXCLUDED.paquete_completo,
                    paquete_pendientes = EXCLUDED.paquete_pendientes
                """,
                (
                    str(tenant_id),
                    uuid,
                    anio,
                    mes,
                    int(f["base_centavos"]),
                    int(f.get("lineas") or 0),
                    cuentas,
                    int(f.get("sin_clasificar") or 0),
                    # NULL distingue un paquete de la versión anterior (sin
                    # marca) de uno nuevo marcado explícitamente incompleto.
                    completa_para_guardar,
                    int(marca["pendientes"]),
                ),
            )
        except (KeyError, ValueError, TypeError, ArithmeticError) as error:
            raise ErrorPuente("El paquete de Contabilidad trae una factura incompleta o inválida.") from error
        guardadas += 1
    resumen = paquete.get("resumen") if isinstance(paquete.get("resumen"), dict) else {}
    return {
        "periodo": {"anio": anio, "mes": mes},
        "facturas": guardadas,
        "resumen_contable": resumen,
        "completo": bool(marca["completo"]),
        "incompleto": bool(marca["incompleto"]),
        "pendientes": int(marca["pendientes"]),
        "marca_paquete_presente": bool(marca["marca_presente"]),
        "motivo_estado": marca["motivo"],
    }


# --- llamada HTTP al servicio remoto ----------------------------------------

def traer_paquete(url: str, token: str, servicio_remoto: str, anio: int, mes: int, timeout: float = 30.0) -> dict:
    """Pide al servicio remoto el paquete de datos del periodo."""
    consulta = urllib.parse.urlencode({"anio": int(anio), "mes": int(mes)})
    destino = f"{url.rstrip('/')}/api/v1/puente/datos/{servicio_remoto}?{consulta}"
    try:
        estado, _cabeceras, cuerpo = red_segura.pedir_http_publica(
            destino,
            metodo="GET",
            cabeceras={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout,
            exigir_https=True,
        )
    except red_segura.ErrorRed as error:
        mensaje = str(error)
        if "No se pudo conectar" in mensaje:
            raise ErrorPuente("No se pudo conectar con el servicio remoto. Revisa la URL y que esté encendido.") from error
        raise ErrorPuente(mensaje) from error
    if 300 <= estado < 400:
        raise ErrorPuente("El servicio remoto respondió con una redirección no permitida.")
    if estado == 401 or estado == 403:
        raise ErrorPuente("El servicio remoto rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.")
    if estado >= 400:
        detalle = ""
        try:
            datos_error = json.loads(cuerpo.decode("utf-8", errors="replace"))
            detalle = str(datos_error.get("detail") or "")[:240]
        except Exception:  # noqa: BLE001
            detalle = ""
        raise ErrorPuente(f"El servicio remoto respondió {estado}: {detalle or 'sin detalle'}")
    if estado < 200 or estado >= 300:
        raise ErrorPuente("El servicio remoto no devolvió un paquete válido.")
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ErrorPuente("El servicio remoto no devolvió un paquete válido.") from error
    if not isinstance(datos, dict) or datos.get("servicio") != servicio_remoto:
        raise ErrorPuente("El servicio remoto contestó con un producto distinto al esperado.")
    return datos


def traer_libro_iva(url: str, token: str, anio: int, mes: int, timeout: float = 30.0) -> dict:
    """Pide a Auditoría el Libro de IVA ya calculado de un periodo (solo lectura).

    Usa la ruta de servicio del puente, autenticada con el token de enlace; no
    usa la sesión de usuario de Auditoría. Devuelve el sobre tal cual para que
    Contabilidad guarde el libro íntegro y su procedencia.
    """
    anio, mes = _validar_periodo(anio, mes)
    consulta = urllib.parse.urlencode({"anio": anio, "mes": mes})
    destino = f"{url.rstrip('/')}/api/v1/puente/iva/libro?{consulta}"
    try:
        estado, _cabeceras, cuerpo = red_segura.pedir_http_publica(
            destino,
            metodo="GET",
            cabeceras={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout,
            exigir_https=True,
        )
    except red_segura.ErrorRed as error:
        mensaje = str(error)
        if "No se pudo conectar" in mensaje:
            raise ErrorPuente("No se pudo conectar con el servicio de Auditoría. Revisa la URL y que esté encendido.") from error
        raise ErrorPuente(mensaje) from error
    if 300 <= estado < 400:
        raise ErrorPuente("El servicio de Auditoría respondió con una redirección no permitida.")
    if estado in (401, 403):
        raise ErrorPuente("Auditoría rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.")
    if estado >= 400:
        detalle = ""
        try:
            datos_error = json.loads(cuerpo.decode("utf-8", errors="replace"))
            detalle = str(datos_error.get("detail") or "")[:240]
        except Exception:  # noqa: BLE001
            detalle = ""
        raise ErrorPuente(f"Auditoría respondió {estado}: {detalle or 'sin detalle'}")
    if estado < 200 or estado >= 300:
        raise ErrorPuente("Auditoría no devolvió un Libro de IVA válido.")
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ErrorPuente("Auditoría no devolvió un Libro de IVA válido.") from error
    if (
        not isinstance(datos, dict)
        or datos.get("servicio") != "auditoria"
        or not isinstance(datos.get("libro"), dict)
    ):
        raise ErrorPuente("Auditoría contestó con un producto distinto al Libro de IVA esperado.")
    return datos


def _tiempo_agotado(error: BaseException) -> bool:
    """Detecta timeouts envueltos por red_segura sin confundirlos con una caída."""
    vistos: set[int] = set()
    actual: BaseException | None = error
    while actual is not None and id(actual) not in vistos:
        vistos.add(id(actual))
        if isinstance(actual, TimeoutError) or "timed out" in str(actual).lower() or "tardó demasiado" in str(actual).lower():
            return True
        actual = actual.__cause__ or actual.__context__
    return False


def traer_conciliacion_banco(url: str, token: str, anio: int, mes: int, timeout: float = 8.0) -> dict:
    """Pide a Auditoría el reporte de conciliación bancaria del mes (solo lectura).

    Usa la ruta de servicio del puente y el token de enlace. El reporte viaja
    ya saneado: cuenta enmascarada a últimos 4, sin CLABE. Esta función solo
    transporta y revisa el sobre mínimo; la validación completa de empresa,
    periodo y estructura la hace Contabilidad en ``banco_puente.py``.
    """
    anio, mes = _validar_periodo(anio, mes)
    consulta = urllib.parse.urlencode({"anio": anio, "mes": mes})
    destino = f"{url.rstrip('/')}/api/v1/puente/banco/conciliacion?{consulta}"
    try:
        estado, _cabeceras, cuerpo = red_segura.pedir_http_publica(
            destino,
            metodo="GET",
            cabeceras={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout,
            exigir_https=True,
        )
    except red_segura.ErrorRed as error:
        if _tiempo_agotado(error):
            raise ErrorPuente(
                "El servicio de Auditoría tardó demasiado en responder; la consulta no se completó a tiempo."
            ) from error
        mensaje = str(error)
        if "No se pudo conectar" in mensaje:
            raise ErrorPuente("No se pudo conectar con el servicio de Auditoría. Revisa la URL y que esté encendido.") from error
        raise ErrorPuente(mensaje) from error
    if 300 <= estado < 400:
        raise ErrorPuente("El servicio de Auditoría respondió con una redirección no permitida.")
    if estado == 404:
        raise ErrorPuente(
            "La versión de Auditoría configurada no tiene la ruta de conciliación bancaria; actualiza Auditoría."
        )
    if estado in (401, 403):
        raise ErrorPuente("Auditoría rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.")
    if estado >= 400:
        detalle = ""
        try:
            datos_error = json.loads(cuerpo.decode("utf-8", errors="replace"))
            detalle = str(datos_error.get("detail") or "")[:240]
        except Exception:  # noqa: BLE001
            detalle = ""
        if token:
            detalle = detalle.replace(token, "***")
        raise ErrorPuente(f"Auditoría respondió {estado}: {detalle or 'sin detalle'}")
    if estado < 200 or estado >= 300:
        raise ErrorPuente("Auditoría no devolvió una conciliación bancaria válida.")
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ErrorPuente("Auditoría no devolvió una conciliación bancaria válida.") from error
    if (
        not isinstance(datos, dict)
        or datos.get("servicio") != "auditoria"
        or not isinstance(datos.get("reporte"), dict)
    ):
        raise ErrorPuente("Auditoría contestó con un producto distinto a la conciliación bancaria esperada.")
    return datos


def sincronizar(conexion, tenant_id, usuario_id, anio: int, mes: int) -> dict:
    """Trae el paquete del servicio par y lo aplica en la base local.

    - En Contabilidad: importa las facturas verificadas de Auditoría y prepara
      la cola de clasificación de los periodos afectados.
    - En Auditoría: guarda la base contable del mes y recalcula la verdad del
      periodo para contrastar el hecho ``contabilidad``.
    """
    import logging

    anio, mes = _validar_periodo(anio, mes)
    actual = servicio_actual()
    remoto = SERVICIO_PAR[actual]
    with conexion(tenant_id) as con:
        fila = con.execute(
            "SELECT url, token_cifrado, activo FROM puente_conexiones WHERE servicio_remoto = %s",
            (remoto,),
        ).fetchone()
        if not fila or not fila["activo"]:
            raise ErrorPuente(
                f"No hay una conexión activa con {NOMBRES[remoto]}. Configura la URL y el token de enlace."
            )
        url = fila["url"]
        try:
            token = descifrar_secreto(fila["token_cifrado"])
        except Exception as error:  # noqa: BLE001
            raise ErrorPuente("No se pudo leer el token de enlace guardado; vuelve a configurar la conexión.") from error

    paquete = traer_paquete(url, token, remoto, anio, mes)

    with conexion(tenant_id) as con:
        if actual == "contabilidad":
            import cola_contable
            import cierre_mes
            from datetime import date as _date_cls

            periodos_paquete = sorted({
                (int(str(f["fecha"])[:4]), int(str(f["fecha"])[5:7]))
                for f in (paquete.get("facturas") or [])
                if f.get("fecha") and len(str(f["fecha"])) >= 7
            })
            if periodos_paquete:
                cierre_mes.bloquear_lectura_cierre(con, tenant_id, periodos_paquete)
            resultado = importar_paquete_auditoria(con, tenant_id, paquete)
            preparados = []
            for periodo in resultado["periodos"]:
                try:
                    prep = cola_contable.preparar_periodo(con, tenant_id, periodo["anio"], periodo["mes"])
                except cola_contable.ConflictoContable:
                    import cierre_mes

                    if cierre_mes.cierre_activo(con, tenant_id, periodo["anio"], periodo["mes"]):
                        # Un mes cerrado no prepara la cola ni se modifica; el
                        # paquete ya se importó y las diferencias quedan listadas.
                        preparados.append(
                            {
                                "anio": periodo["anio"],
                                "mes": periodo["mes"],
                                "preguntas_abiertas": None,
                                "pendientes": None,
                                "cola_en_cero": None,
                                "cerrado": True,
                                "preparacion_omitida": True,
                            }
                        )
                        continue
                    raise
                preparados.append(
                    {
                        "anio": periodo["anio"],
                        "mes": periodo["mes"],
                        "preguntas_abiertas": len(prep.get("preguntas_abiertas") or []),
                        "pendientes": prep.get("pendientes"),
                        "cola_en_cero": prep.get("cola_en_cero"),
                    }
                )
            resultado["contabilidad"] = preparados
        else:
            import verdad

            resultado = importar_paquete_contabilidad(con, tenant_id, paquete)
            resumen = verdad.verificar_periodo(con, tenant_id, anio, mes, exigir_almacen=False)
            resultado["verdad"] = {
                "facturas": resumen.get("facturas"),
                "veredictos": resumen.get("veredictos"),
            }
        guardado = {
            "anio": anio,
            "mes": mes,
            "servicio_remoto": remoto,
            "resultado": resultado,
            "sincronizado_en": _ahora(),
        }
        con.execute(
            """
            UPDATE puente_conexiones
               SET sincronizado_en = now(), actualizado_en = now(), ultimo_resultado = %s::jsonb
             WHERE servicio_remoto = %s
            """,
            (json.dumps(guardado, ensure_ascii=False, default=str), remoto),
        )
        from bitacora import registrar_evento

        registrar_evento(
            con,
            tenant_id,
            usuario_id,
            "puente_sincronizado",
            {"servicio_remoto": remoto, "anio": anio, "mes": mes},
        )
    logging.getLogger(__name__).info("Puente sincronizado %s %04d-%02d", remoto, anio, mes)
    return guardado


# --- llamadas de cierre y segunda revisión entre servicios -------------------

def _pedir_json_servicio(
    url: str,
    token: str,
    ruta: str,
    *,
    servicio_esperado: str,
    nombre_remoto: str,
    metodo: str = "GET",
    cuerpo: dict | None = None,
    timeout: float = 12.0,
) -> dict:
    """Llama a una ruta de servicio del par con token de enlace y valida el servicio."""
    destino = f"{url.rstrip('/')}{ruta}"
    datos_envio = None
    cabeceras = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if cuerpo is not None:
        cabeceras["Content-Type"] = "application/json"
        datos_envio = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
    try:
        estado, _cabeceras, respuesta = red_segura.pedir_http_publica(
            destino,
            metodo=metodo,
            cabeceras=cabeceras,
            cuerpo=datos_envio,
            timeout=timeout,
            exigir_https=True,
        )
    except red_segura.ErrorRed as error:
        mensaje = str(error)
        if "no respondió a tiempo" in mensaje:
            raise ErrorPuente(
                f"{nombre_remoto} tardó demasiado en responder. Vuelve a intentar el cierre en unos segundos; "
                "si Auditoría ya reservó la constancia, se reutiliza sin volver a calcularla."
            ) from error
        if "No se pudo conectar" in mensaje:
            raise ErrorPuente(f"No se pudo conectar con {nombre_remoto}. Revisa la URL y que esté encendido.") from error
        raise ErrorPuente(mensaje) from error
    if 300 <= estado < 400:
        raise ErrorPuente(f"{nombre_remoto} respondió con una redirección no permitida.")
    if estado in (401, 403):
        raise ErrorPuente(f"{nombre_remoto} rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.")
    if estado >= 400:
        detalle = ""
        try:
            datos_error = json.loads(respuesta.decode("utf-8", errors="replace"))
            detalle = str(datos_error.get("detail") or datos_error.get("mensaje") or "")[:240]
        except Exception:  # noqa: BLE001
            detalle = ""
        raise ErrorPuente(f"{nombre_remoto} respondió {estado}: {detalle or 'sin detalle'}")
    if estado < 200 or estado >= 300:
        raise ErrorPuente(f"{nombre_remoto} no devolvió una respuesta válida.")
    try:
        datos = json.loads(respuesta.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ErrorPuente(f"{nombre_remoto} no devolvió una respuesta válida.") from error
    if not isinstance(datos, dict) or datos.get("servicio") != servicio_esperado:
        raise ErrorPuente(f"{nombre_remoto} contestó con un producto distinto al esperado.")
    return datos


def traer_estado_cierre_contabilidad(url: str, token: str, anio: int, mes: int, timeout: float = 8.0) -> dict:
    """Pregunta a Contabilidad si el periodo está cerrado (consulta viva)."""
    anio, mes = _validar_periodo(anio, mes)
    consulta = urllib.parse.urlencode({"anio": anio, "mes": mes})
    datos = _pedir_json_servicio(
        url,
        token,
        f"/api/v1/puente/cierre/estado?{consulta}",
        servicio_esperado="contabilidad",
        nombre_remoto="Contabilidad",
        timeout=timeout,
    )
    if not isinstance(datos.get("cerrado"), bool):
        raise ErrorPuente("Contabilidad no devolvió un estado de cierre válido.")
    return datos


def solicitar_constancia_cierre(url: str, token: str, anio: int, mes: int, timeout: float = 25.0) -> dict:
    """Pide a Auditoría la constancia de que todas las facturas tienen segunda revisión."""
    anio, mes = _validar_periodo(anio, mes)
    datos = _pedir_json_servicio(
        url,
        token,
        "/api/v1/puente/segunda-revision/constancia",
        servicio_esperado="auditoria",
        nombre_remoto="Auditoría",
        metodo="POST",
        cuerpo={"anio": anio, "mes": mes},
        timeout=timeout,
    )
    if not isinstance(datos.get("otorgada"), bool):
        raise ErrorPuente("Auditoría no devolvió una constancia de segunda revisión válida.")
    if datos.get("otorgada"):
        if not isinstance(datos.get("constancia"), dict):
            raise ErrorPuente("Auditoría no devolvió la constancia de segunda revisión.")
    return datos


def resolver_constancia_cierre(url: str, token: str, constancia_id: str, accion: str, timeout: float = 10.0) -> dict:
    if accion not in ("usar", "liberar", "verificar"):
        raise ErrorPuente("Acción de constancia no válida.")
    return _pedir_json_servicio(
        url,
        token,
        f"/api/v1/puente/segunda-revision/constancia/{constancia_id}/{accion}",
        servicio_esperado="auditoria",
        nombre_remoto="Auditoría",
        metodo="POST",
        cuerpo={},
        timeout=timeout,
    )


def enviar_aviso_cierre(
    url: str, token: str, anio: int, mes: int, estado: str, version: int | None = None, timeout: float = 8.0
) -> dict:
    anio, mes = _validar_periodo(anio, mes)
    if estado not in ("abierto", "cerrado"):
        raise ErrorPuente("Estado de cierre no válido.")
    return _pedir_json_servicio(
        url,
        token,
        "/api/v1/puente/cierre/aviso",
        servicio_esperado="auditoria",
        nombre_remoto="Auditoría",
        metodo="POST",
        cuerpo={"anio": anio, "mes": mes, "estado": estado, "version": version},
        timeout=timeout,
    )
