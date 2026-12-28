"""H7-F2: pólizas contables de doble entrada y pagos con REP.

Implementa la primera rebanada completa de H7-F2 sobre H7-F1.5 y el Libro de
IVA H1-F2:

- cfDI de factura (emitida/recibida) y notas de crédito con IVA tomado del
  Libro de IVA del mes; cuentas de resultados tomadas de la clasificación
  existente (reglas o clasificación manual);
- pagos y cobros con REP: pago a proveedor con abono a Banco en tránsito
  (subcuenta de 102.01, D29) y cobro a cliente con cargo a la misma cuenta;
- retenciones de IVA/ISR del CFDI; la parte retenida de IVA se acredita en el
  mes siguiente al pago (C3/LIVA art. 5 fr. IV, corrección E7/E25);
- aprobación automática por sistema sólo con doble LISTO vigente, cuentas
  completas y cuadre al centavo (D3); sin doble LISTO queda propuesta;
- pólizas manuales: captura un usuario y aprueba otro fiscalista o
  administrador (D4); capturista nunca aprueba;
- reversa como póliza espejo; la original sigue aprobada y el hecho se libera
  para una nueva generación;
- bloqueos explícitos para D8, D9, D10, D11, D16 y D27 (sin póliza parcial).

Centavos enteros en todo el módulo; nunca se redondea dentro de sumas.
"""

from __future__ import annotations

import calendar
import uuid as uuidlib
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

import psycopg
from psycopg.rows import dict_row

import cola_contable
import contabilidad
import contabilidad_base
import iva
import paneles_control
import segunda_revision
from contabilidad import ConflictoContable, ErrorContabilidad, NoEncontrado
from resultados import a_centavos, fmt_centavos

# Catálogo base de balance para pólizas (C1/C2 del plan). Los códigos son
# editables por empresa; esta carga inicial es idempotente por código.
CATALOGO_POLIZAS = (
    {"codigo": "102.01", "nombre": "Bancos nacionales", "tipo": "activo",
     "codigo_agrupador_sat": "102.01"},
    {"codigo": "102.01.99", "nombre": "Bancos en tránsito", "tipo": "activo",
     "padre": "102.01", "codigo_agrupador_sat": "102.01"},
    {"codigo": "105.01", "nombre": "Clientes nacionales", "tipo": "activo",
     "codigo_agrupador_sat": "105.01"},
    {"codigo": "113.01", "nombre": "IVA a favor", "tipo": "activo",
     "codigo_agrupador_sat": "113.01"},
    {"codigo": "118.01", "nombre": "IVA acreditable pagado", "tipo": "activo",
     "codigo_agrupador_sat": "118.01"},
    {"codigo": "119.01", "nombre": "IVA pendiente de pago", "tipo": "activo",
     "codigo_agrupador_sat": "119.01"},
    {"codigo": "120.01", "nombre": "Anticipo a proveedores", "tipo": "activo",
     "codigo_agrupador_sat": "120.01"},
    {"codigo": "201.01", "nombre": "Proveedores nacionales", "tipo": "pasivo",
     "codigo_agrupador_sat": "201.01"},
    {"codigo": "206.01", "nombre": "Anticipo de cliente", "tipo": "pasivo",
     "codigo_agrupador_sat": "206.01"},
    {"codigo": "208.01", "nombre": "IVA trasladado cobrado", "tipo": "pasivo",
     "codigo_agrupador_sat": "208.01"},
    {"codigo": "209.01", "nombre": "IVA trasladado no cobrado", "tipo": "pasivo",
     "codigo_agrupador_sat": "209.01"},
    {"codigo": "213.01", "nombre": "IVA por pagar", "tipo": "pasivo",
     "codigo_agrupador_sat": "213.01"},
    {"codigo": "216.10", "nombre": "Impuestos retenidos de IVA", "tipo": "pasivo",
     "codigo_agrupador_sat": "216.10"},
    {"codigo": "216.04", "nombre": "Impuestos retenidos de ISR por servicios profesionales",
     "tipo": "pasivo", "codigo_agrupador_sat": "216.04"},
)

CLIENTES = "105.01"
TRANSITO = "102.01.99"
IVA_ACREDITABLE = "118.01"
IVA_PENDIENTE = "119.01"
PROVEEDORES = "201.01"
IVA_COBRADO = "208.01"
IVA_NO_COBRADO = "209.01"
RET_IVA = "216.10"
RET_ISR = "216.04"

CODIGOS_REQUERIDOS = (
    CLIENTES, TRANSITO, IVA_ACREDITABLE, IVA_PENDIENTE, PROVEEDORES,
    IVA_COBRADO, IVA_NO_COBRADO, RET_IVA, RET_ISR,
)

ROLES_MANUAL = frozenset({"capturista", "fiscalista", "administrador"})
ROLES_APROBADOR = frozenset({"fiscalista", "administrador"})


def _cnt(valor) -> int:
    if valor is None:
        return 0
    if isinstance(valor, bool):
        raise ErrorContabilidad("Importe inválido.")
    return int(a_centavos(valor if isinstance(valor, Decimal) else Decimal(str(valor))))


def _fmt(cnt: int) -> str:
    return fmt_centavos(int(cnt))


def _periodo_valido(anio: int, mes: int) -> None:
    if not (2000 <= int(anio) <= 2100) or not (1 <= int(mes) <= 12):
        raise ErrorContabilidad("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.")


def _mes_siguiente(anio: int, mes: int) -> tuple[int, int]:
    return (anio + 1, 1) if mes == 12 else (anio, mes + 1)


def _fecha_inicio(anio: int, mes: int) -> date:
    return date(int(anio), int(mes), 1)


def _fecha_fin(anio: int, mes: int) -> date:
    return date(int(anio), int(mes), calendar.monthrange(int(anio), int(mes))[1])


def _exigir_periodo_abierto(con, tenant_id, anio: int, mes: int) -> None:
    fila = con.execute(
        "SELECT estado FROM cierres_contables_estado WHERE periodo_anio = %s AND periodo_mes = %s",
        (int(anio), int(mes)),
    ).fetchone()
    if fila and fila["estado"] == "cerrado":
        raise ConflictoContable(f"El periodo {int(mes):02d}/{int(anio)} está cerrado; no admite pólizas.")


# ---------------------------------------------------------------------------
# Catálogo de cuentas de pólizas
# ---------------------------------------------------------------------------

def crear_catalogo_polizas(con, tenant_id) -> dict:
    """Crea las cuentas base de balance que falten (idempotente por código)."""
    existentes = {
        fila["codigo"]: fila for fila in con.execute("SELECT * FROM cuentas_contables").fetchall()
    }
    creadas: list[dict] = []
    for item in CATALOGO_POLIZAS:
        if item["codigo"] in existentes:
            continue
        padre_id = None
        if item.get("padre"):
            padre = existentes.get(item["padre"])
            if not padre:
                continue
            padre_id = str(padre["id"])
        fila = con.execute(
            """
            INSERT INTO cuentas_contables
                (tenant_id, codigo, nombre, tipo, deducible, naturaleza, padre_id,
                 codigo_agrupador_sat, es_agrupacion, activa)
            VALUES (%s, %s, %s, %s, true, %s, %s, %s, false, true)
            RETURNING *
            """,
            (
                str(tenant_id), item["codigo"], item["nombre"], item["tipo"],
                "acreedora" if item["tipo"] in ("pasivo", "capital", "ingreso") else "deudora",
                padre_id, item.get("codigo_agrupador_sat"),
            ),
        ).fetchone()
        existentes[item["codigo"]] = fila
        creadas.append(contabilidad._cuenta_publica(fila))
    return {
        "creadas": creadas,
        "existentes": len(CATALOGO_POLIZAS) - len(creadas),
        "cuentas": [
            contabilidad._cuenta_publica(existentes[c])
            for c in sorted(existentes) if c in {x["codigo"] for x in CATALOGO_POLIZAS}
        ],
        "faltantes": _cuentas_faltantes(existentes),
    }


def _mapa_cuentas(con) -> dict[str, dict]:
    filas = con.execute("SELECT * FROM cuentas_contables").fetchall()
    return {fila["codigo"]: dict(fila) for fila in filas}


def _cuentas_faltantes(mapa: dict[str, dict]) -> list[str]:
    faltan = []
    for codigo in CODIGOS_REQUERIDOS:
        fila = mapa.get(codigo)
        if not fila or not fila.get("activa") or fila.get("es_agrupacion"):
            faltan.append(codigo)
    return faltan


def _cuenta(mapa: dict[str, dict], codigo: str) -> dict:
    fila = mapa.get(codigo)
    if not fila or not fila.get("activa") or fila.get("es_agrupacion"):
        raise ErrorContabilidad(f"Falta la cuenta {codigo} activa y no agrupadora para generar pólizas.")
    return fila


# ---------------------------------------------------------------------------
# Bloqueos y utilidades
# ---------------------------------------------------------------------------

def _guardar_bloqueo(
    con, tenant_id, anio: int, mes: int, origen_tipo: str, origen_clave: str,
    codigo: str, motivo: str, factura_uuid: str | None = None, detalle: dict | None = None,
) -> dict:
    fila = con.execute(
        """
        INSERT INTO polizas_bloqueos
            (tenant_id, periodo_anio, periodo_mes, origen_tipo, origen_clave,
             factura_uuid, codigo, motivo, detalle, estado)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'abierto')
        ON CONFLICT (tenant_id, periodo_anio, periodo_mes, origen_tipo, origen_clave, codigo)
        DO UPDATE SET motivo = EXCLUDED.motivo, detalle = EXCLUDED.detalle,
                      factura_uuid = COALESCE(EXCLUDED.factura_uuid, polizas_bloqueos.factura_uuid),
                      estado = 'abierto', actualizado_en = now()
        RETURNING *
        """,
        (
            str(tenant_id), int(anio), int(mes), origen_tipo, origen_clave,
            factura_uuid, codigo, motivo,
            __import__("json").dumps(detalle or {}, ensure_ascii=False, default=str),
        ),
    ).fetchone()
    return _bloqueo_publico(dict(fila))


def _bloqueo_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "periodo": {"anio": int(fila["periodo_anio"]), "mes": int(fila["periodo_mes"])},
        "origen_tipo": fila["origen_tipo"],
        "origen_clave": fila["origen_clave"],
        "factura_uuid": fila.get("factura_uuid"),
        "codigo": fila["codigo"],
        "motivo": fila["motivo"],
        "detalle": fila.get("detalle") or {},
        "estado": fila["estado"],
    }


def listar_bloqueos(con, anio: int, mes: int, estado: str = "abierto") -> list[dict]:
    _periodo_valido(anio, mes)
    if estado not in ("abierto", "resuelto", "todos"):
        raise ErrorContabilidad("El estado del bloqueo debe ser abierto, resuelto o todos.")
    sql = "SELECT * FROM polizas_bloqueos WHERE periodo_anio = %s AND periodo_mes = %s"
    params: list = [int(anio), int(mes)]
    if estado != "todos":
        sql += " AND estado = %s"
        params.append(estado)
    return [_bloqueo_publico(dict(f)) for f in con.execute(sql + " ORDER BY creado_en, id", tuple(params)).fetchall()]


def _tercero_para(con, tenant_id, rfc: str | None, nombre: str | None, es_cliente: bool, es_proveedor: bool):
    rfc_limpio = "".join(str(rfc or "").split()).upper()
    if not rfc_limpio:
        return None
    fila = con.execute(
        "SELECT * FROM contabilidad_terceros WHERE rfc_normalizado = %s", (rfc_limpio,)
    ).fetchone()
    try:
        if not fila:
            creado = contabilidad_base.crear_tercero(
                con, tenant_id,
                {
                    "rfc": rfc_limpio, "nombre": (nombre or rfc_limpio)[:200],
                    "es_cliente": es_cliente, "es_proveedor": es_proveedor,
                },
            )
            return creado["id"]
        cambios = {}
        if es_cliente and not fila.get("es_cliente"):
            cambios["es_cliente"] = True
        if es_proveedor and not fila.get("es_proveedor"):
            cambios["es_proveedor"] = True
        if cambios:
            actualizado = contabilidad_base.actualizar_tercero(con, fila["id"], cambios)
            return actualizado["id"]
        return str(fila["id"])
    except (ErrorContabilidad, psycopg.errors.CheckViolation, psycopg.errors.ForeignKeyViolation):
        return None


def _doble_listo(con, tenant_id, factura: dict) -> tuple[bool, dict]:
    """Doble LISTO vigente: primer LISTO efectivo + segunda revisión válida."""
    auto = paneles_control.auditoria_automatica(con, str(tenant_id), factura["id"])
    ajustes = paneles_control.ajustes_vigentes(con, str(tenant_id), factura["id"])
    regreso = paneles_control.regreso_vigente(con, str(tenant_id), factura["id"])
    efectivo = paneles_control.resultado_efectivo(
        auto, ajustes, estatus_sat=factura.get("estatus_sat"),
        regreso=regreso, version_factura=factura.get("xml_hash"),
    )
    segunda = segunda_revision.vigente_valida(
        con, str(tenant_id), factura, automatico=auto, ajustes=ajustes, regreso=regreso,
    )
    snapshot = {
        "primero": efectivo.get("estado"),
        "segundo": "LISTO" if segunda else None,
        "fuente_primero": efectivo.get("fuente_estado"),
        "regreso_revision": bool(efectivo.get("regreso_revision")),
        "segunda_revision_id": str(segunda["id"]) if segunda else None,
        "huella_factura": segunda_revision.huella_factura(factura),
    }
    return (efectivo.get("estado") == "LISTO" and segunda is not None), snapshot


def _libro(con, tenant_id, anio: int, mes: int, cache: dict) -> dict:
    clave = (int(anio), int(mes))
    if clave not in cache:
        cache[clave] = iva.libro_iva(con, tenant_id, int(anio), int(mes))
    return cache[clave]


def _resolver_bloqueos(con, tenant_id, anio: int, mes: int, origen_tipo: str, origen_clave: str) -> None:
    con.execute(
        """
        UPDATE polizas_bloqueos
           SET estado = 'resuelto', actualizado_en = now()
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
           AND origen_tipo = %s AND origen_clave = %s AND estado = 'abierto'
        """,
        (str(tenant_id), int(anio), int(mes), origen_tipo, origen_clave),
    )


def _libro_campos(libro: dict) -> dict:
    proc = libro.get("procedencia") or {}
    return {
        "libro_hash_entradas": proc.get("hash_entradas"),
        "libro_base_fiscal": proc.get("base_fiscal"),
        "libro_generado_en": proc.get("generado_en"),
        "libro_origen": "iva.libro_iva",
    }


def _libro_factura(libro: dict, uuid_factura: str) -> dict:
    """IVA de una factura tomado del Libro del mes (devengado y pendiente)."""
    uuid_l = uuid_factura.lower()
    causado_c = sum(
        _cnt(f.get("iva")) for f in libro["causado"]["filas"]
        if str(f.get("factura_uuid", "")).lower() == uuid_l and f.get("signo", 1) > 0
    )
    pend_c = sum(
        _cnt(p.get("iva_pendiente")) for p in libro.get("pendiente_causar", [])
        if str(p.get("factura_uuid", "")).lower() == uuid_l
    )
    acred_c = sum(
        _cnt(f.get("iva")) for f in libro["acreditable"]["filas"]
        if str(f.get("factura_uuid", "")).lower() == uuid_l and f.get("signo", 1) > 0
    )
    noacred_c = sum(
        _cnt(f.get("iva")) for f in libro["no_acreditable"]["filas"]
        if str(f.get("factura_uuid", "")).lower() == uuid_l and f.get("signo", 1) > 0
    )
    pend_pue_c = sum(
        _cnt(p.get("iva_pendiente")) for p in libro.get("pendiente_pue", [])
        if str(p.get("factura_uuid", "")).lower() == uuid_l
    )
    pend_ppd_c = sum(
        _cnt(p.get("iva_pendiente")) for p in libro.get("pendiente_ppd", [])
        if str(p.get("factura_uuid", "")).lower() == uuid_l
    )
    return {
        "causado_c": causado_c, "pendiente_causar_c": pend_c,
        "acreditable_c": acred_c, "no_acreditable_c": noacred_c,
        "pendiente_pue_c": pend_pue_c, "pendiente_ppd_c": pend_ppd_c,
    }


def _libro_nota(libro: dict, uuid_nota: str) -> dict:
    uuid_l = uuid_nota.lower()
    causado = [f for f in libro["causado"]["filas"] if str(f.get("factura_uuid", "")).lower() == uuid_l]
    acred = [f for f in libro["acreditable"]["filas"] if str(f.get("factura_uuid", "")).lower() == uuid_l]
    noacred = [f for f in libro["no_acreditable"]["filas"] if str(f.get("factura_uuid", "")).lower() == uuid_l]
    return {
        "causado_iva_c": sum(_cnt(f.get("iva")) for f in causado),
        "acreditable_iva_c": sum(_cnt(f.get("iva")) for f in acred),
        "no_acreditable_iva_c": sum(_cnt(f.get("iva")) for f in noacred),
        "en_libro_causado": bool(causado),
        "en_libro_acreditable": bool(acred),
    }


def _libro_pago(libro: dict, uuid_factura: str, uuid_rep: str, num_parcialidad: int, direccion: str) -> dict:
    uuid_l = uuid_factura.lower()
    rep_l = str(uuid_rep).lower()
    acreditado = 0
    no_acreditado = 0
    causado = 0
    for fila in libro["acreditable"]["filas"]:
        if str(fila.get("factura_uuid", "")).lower() != uuid_l:
            continue
        pago = fila.get("pago") or {}
        if str(pago.get("uuid_rep", "")).lower() != rep_l:
            continue
        if pago.get("num_parcialidad") is not None and int(pago["num_parcialidad"]) != int(num_parcialidad):
            continue
        acreditado += _cnt(fila.get("iva"))
    for fila in libro["no_acreditable"]["filas"]:
        if str(fila.get("factura_uuid", "")).lower() != uuid_l:
            continue
        pago = fila.get("pago") or {}
        if str(pago.get("uuid_rep", "")).lower() != rep_l:
            continue
        if pago.get("num_parcialidad") is not None and int(pago["num_parcialidad"]) != int(num_parcialidad):
            continue
        no_acreditado += _cnt(fila.get("iva"))
    if direccion == "cobro":
        for fila in libro["causado"]["filas"]:
            if str(fila.get("factura_uuid", "")).lower() != uuid_l:
                continue
            pago = fila.get("pago") or {}
            if str(pago.get("uuid_rep", "")).lower() != rep_l:
                continue
            if pago.get("num_parcialidad") is not None and int(pago["num_parcialidad"]) != int(num_parcialidad):
                continue
            causado += _cnt(fila.get("iva"))
    return {"acreditado_c": acreditado, "no_acreditado_c": no_acreditado, "causado_c": causado}


def _clasificacion_mes(con, tenant_id, anio: int, mes: int, cache: dict) -> dict:
    clave = (int(anio), int(mes))
    if clave not in cache:
        estado = cola_contable.calcular_estado_resultados(con, tenant_id, int(anio), int(mes))
        por_factura: dict[str, list[dict]] = {}
        cuentas_por_id = {}
        for seccion in ("ingresos", "costos", "gastos"):
            for cuenta in estado[seccion]["cuentas"]:
                cuentas_por_id[cuenta["cuenta_id"]] = cuenta
                for fila in cuenta["filas"]:
                    por_factura.setdefault(str(fila["factura_uuid"]).lower(), []).append({
                        "cuenta_id": cuenta["cuenta_id"],
                        "cuenta_codigo": cuenta["codigo"],
                        "descripcion": fila.get("descripcion") or "",
                        "importe": fila.get("importe"),
                        "item_clave": fila.get("item_clave"),
                        "signo": fila.get("signo", 1),
                    })
        pendientes: dict[str, list[dict]] = {}
        for fila in estado.get("pendientes", {}).get("filas", []):
            pendientes.setdefault(str(fila["factura_uuid"]).lower(), []).append(fila)
        cache[clave] = {"filas": por_factura, "pendientes": pendientes, "cuentas": cuentas_por_id}
    return cache[clave]


def _guardar_hecho(con, tenant_id, hecho_tipo: str, hecho_clave: str) -> dict:
    fila = con.execute(
        """
        INSERT INTO hechos_contables (tenant_id, hecho_tipo, hecho_clave, secuencia_actual)
        VALUES (%s, %s, %s, 1)
        ON CONFLICT (tenant_id, hecho_tipo, hecho_clave)
        DO UPDATE SET actualizado_en = now()
        RETURNING *
        """,
        (str(tenant_id), hecho_tipo, hecho_clave),
    ).fetchone()
    return dict(fila)


def _linea(cuenta_id: str, *, debe: int = 0, haber: int = 0, descripcion: str = "",
           tercero_id: str | None = None, origen_tipo: str = "sistema",
           origen_clave: str | None = None, tasa_iva=None, bloque_iva: str | None = None,
           documento_ref: str | None = None, metadata: dict | None = None) -> dict:
    return {
        "cuenta_id": str(cuenta_id), "tercero_id": tercero_id,
        "debe_centavos": int(debe), "haber_centavos": int(haber),
        "descripcion": descripcion or "", "origen_tipo": origen_tipo,
        "origen_clave": origen_clave, "tasa_iva": tasa_iva, "bloque_iva": bloque_iva,
        "documento_ref": documento_ref, "metadata": metadata or {},
    }


def _balance_lineas(lineas: list[dict]) -> tuple[int, int]:
    return sum(x["debe_centavos"] for x in lineas), sum(x["haber_centavos"] for x in lineas)


def _publica_poliza(con, fila: dict, incluir_lineas: bool = True) -> dict:
    lineas = []
    if incluir_lineas:
        for l in con.execute(
            """
            SELECT l.*, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
                   c.tipo AS cuenta_tipo
              FROM polizas_lineas l
              JOIN cuentas_contables c ON c.tenant_id = l.tenant_id AND c.id = l.cuenta_id
             WHERE l.tenant_id = %s AND l.poliza_id = %s
             ORDER BY l.orden, l.id
            """,
            (str(fila["tenant_id"]), str(fila["id"])),
        ).fetchall():
            l = dict(l)
            lineas.append({
                "id": int(l["id"]), "orden": int(l["orden"]),
                "cuenta_id": str(l["cuenta_id"]), "cuenta_codigo": l["cuenta_codigo"],
                "cuenta_nombre": l["cuenta_nombre"], "cuenta_tipo": l["cuenta_tipo"],
                "tercero_id": str(l["tercero_id"]) if l.get("tercero_id") else None,
                "debe_centavos": int(l["debe_centavos"]), "haber_centavos": int(l["haber_centavos"]),
                "debe": _fmt(l["debe_centavos"]), "haber": _fmt(l["haber_centavos"]),
                "descripcion": l["descripcion"], "origen_tipo": l["origen_tipo"],
                "origen_clave": l.get("origen_clave"),
                "tasa_iva": str(l["tasa_iva"]) if l.get("tasa_iva") is not None else None,
                "bloque_iva": l.get("bloque_iva"), "documento_ref": l.get("documento_ref"),
                "metadata": l.get("metadata") or {},
            })
    return {
        "id": str(fila["id"]),
        "hecho_id": str(fila["hecho_id"]),
        "secuencia": int(fila["secuencia"]),
        "tipo": fila["tipo"], "estado": fila["estado"],
        "fecha": fila["fecha"].isoformat() if hasattr(fila["fecha"], "isoformat") else str(fila["fecha"]),
        "concepto": fila["concepto"], "moneda": fila["moneda"],
        "total_debe_centavos": int(fila["total_debe_centavos"]),
        "total_haber_centavos": int(fila["total_haber_centavos"]),
        "total_debe": _fmt(fila["total_debe_centavos"]),
        "total_haber": _fmt(fila["total_haber_centavos"]),
        "cuadra": bool(fila["cuadra"]), "origen": fila["origen"],
        "aprobado_por_tipo": fila.get("aprobado_por_tipo"),
        "aprobado_por": str(fila["aprobado_por"]) if fila.get("aprobado_por") else None,
        "aprobada_en": fila["aprobada_en"].isoformat() if fila.get("aprobada_en") else None,
        "creado_por": str(fila["creado_por"]) if fila.get("creado_por") else None,
        "creado_en": fila["creado_en"].isoformat() if fila.get("creado_en") else None,
        "reversa_de_id": str(fila["reversa_de_id"]) if fila.get("reversa_de_id") else None,
        "motivo": fila.get("motivo"), "motivo_anulacion": fila.get("motivo_anulacion"),
        "factura_id": str(fila["factura_id"]) if fila.get("factura_id") else None,
        "factura_uuid": fila.get("factura_uuid"), "xml_hash": fila.get("xml_hash"),
        "doble_listo_snapshot": fila.get("doble_listo_snapshot"),
        "libro_hash_entradas": fila.get("libro_hash_entradas"),
        "libro_base_fiscal": fila.get("libro_base_fiscal"),
        "libro_generado_en": fila["libro_generado_en"].isoformat() if fila.get("libro_generado_en") else None,
        "libro_origen": fila.get("libro_origen"),
        "documento_ref": fila.get("documento_ref"), "rep_uuid": fila.get("rep_uuid"),
        "docto_id": fila.get("docto_id"), "num_parcialidad": fila.get("num_parcialidad"),
        "metadata": fila.get("metadata") or {},
        "lineas": lineas,
    }


def _obtener_poliza_fila(con, poliza_id, bloquear: bool = False) -> dict:
    try:
        uuidlib.UUID(str(poliza_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise NoEncontrado("Póliza no encontrada.") from error
    sql = "SELECT * FROM polizas WHERE id = %s" + (" FOR UPDATE" if bloquear else "")
    fila = con.execute(sql, (str(poliza_id),)).fetchone()
    if not fila:
        raise NoEncontrado("Póliza no encontrada.")
    return dict(fila)


def obtener_poliza(con, poliza_id) -> dict:
    return _publica_poliza(con, _obtener_poliza_fila(con, poliza_id), incluir_lineas=True)


def listar_polizas(con, anio: int | None = None, mes: int | None = None,
                   estado: str | None = None, tipo: str | None = None) -> list[dict]:
    condiciones, params = [], []
    if anio is not None and mes is not None:
        _periodo_valido(anio, mes)
        condiciones.append("fecha BETWEEN %s AND %s")
        params += [_fecha_inicio(anio, mes), _fecha_fin(anio, mes)]
    if estado:
        if estado not in ("borrador", "propuesta", "aprobada", "anulada"):
            raise ErrorContabilidad("Estado de póliza inválido.")
        condiciones.append("estado = %s")
        params.append(estado)
    if tipo:
        condiciones.append("tipo = %s")
        params.append(tipo)
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    filas = con.execute(
        f"SELECT * FROM polizas{where} ORDER BY fecha, creado_en, id", tuple(params)
    ).fetchall()
    return [_publica_poliza(con, dict(f), incluir_lineas=True) for f in filas]


def _crear_o_reutilizar_poliza(
    con, tenant_id, *, hecho_tipo: str, hecho_clave: str, tipo: str, fecha: date,
    concepto: str, lineas: list[dict], estado_inicial: str = "propuesta",
    auto_aprobar: bool = False, snapshot: dict | None = None,
    factura: dict | None = None, rep_uuid: str | None = None, docto_id: int | None = None,
    num_parcialidad: int | None = None, documento_ref: str | None = None,
    metadata: dict | None = None, creado_por=None, origen: str = "sistema",
    libro: dict | None = None, reversa_de_id: str | None = None, motivo: str | None = None,
) -> dict:
    """Crea la póliza de un hecho o devuelve la activa existente (idempotente)."""
    hecho = _guardar_hecho(con, tenant_id, hecho_tipo, hecho_clave)
    hecho = dict(con.execute(
        "SELECT * FROM hechos_contables WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (str(tenant_id), str(hecho["id"])),
    ).fetchone())
    if hecho.get("poliza_activa_id"):
        activa = con.execute(
            "SELECT id FROM polizas WHERE tenant_id = %s AND id = %s",
            (str(tenant_id), str(hecho["poliza_activa_id"])),
        ).fetchone()
        if activa:
            fila = _obtener_poliza_fila(con, activa["id"])
            return {"poliza": _publica_poliza(con, fila), "creada": False, "existente": True}
        # Puntero huérfano: se limpia para permitir la generación.
        con.execute(
            "UPDATE hechos_contables SET poliza_activa_id = NULL WHERE tenant_id = %s AND id = %s",
            (str(tenant_id), str(hecho["id"])),
        )
        hecho["poliza_activa_id"] = None

    max_seq = con.execute(
        "SELECT COALESCE(MAX(secuencia), 0) AS m FROM polizas WHERE tenant_id = %s AND hecho_id = %s",
        (str(tenant_id), str(hecho["id"])),
    ).fetchone()["m"]
    secuencia = max(int(max_seq) + 1, int(hecho["secuencia_actual"]), 1)
    con.execute(
        "UPDATE hechos_contables SET secuencia_actual = %s, actualizado_en = now() WHERE tenant_id = %s AND id = %s",
        (secuencia, str(tenant_id), str(hecho["id"])),
    )
    campos_libro = _libro_campos(libro) if libro else {
        "libro_hash_entradas": None, "libro_base_fiscal": None,
        "libro_generado_en": None, "libro_origen": None,
    }
    debe, haber = _balance_lineas(lineas)
    fila = con.execute(
        """
        INSERT INTO polizas
            (tenant_id, hecho_id, secuencia, tipo, estado, fecha, concepto, moneda,
             total_debe_centavos, total_haber_centavos, cuadra, origen, creado_por,
             reversa_de_id, motivo, factura_id, factura_uuid, xml_hash,
             doble_listo_snapshot, libro_hash_entradas, libro_base_fiscal,
             libro_generado_en, libro_origen, documento_ref, rep_uuid, docto_id,
             num_parcialidad, metadata)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 'MXN', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s::timestamptz, %s, %s, %s, %s, %s, %s::jsonb)
        RETURNING *
        """,
        (
            str(tenant_id), str(hecho["id"]), secuencia, tipo, estado_inicial, fecha, concepto,
            debe, haber, (debe == haber and debe > 0),
            origen, str(creado_por) if creado_por else None,
            str(reversa_de_id) if reversa_de_id else None, motivo,
            str(factura["id"]) if factura else None,
            factura["uuid_cfdi"] if factura else None,
            factura.get("xml_hash") if factura else None,
            __import__("json").dumps(snapshot or {}, ensure_ascii=False, default=str),
            campos_libro["libro_hash_entradas"], campos_libro["libro_base_fiscal"],
            campos_libro["libro_generado_en"], campos_libro["libro_origen"],
            documento_ref, rep_uuid, docto_id, num_parcialidad,
            __import__("json").dumps(metadata or {}, ensure_ascii=False, default=str),
        ),
    ).fetchone()
    for orden, linea in enumerate(lineas):
        con.execute(
            """
            INSERT INTO polizas_lineas
                (tenant_id, poliza_id, orden, cuenta_id, tercero_id, debe_centavos,
                 haber_centavos, descripcion, origen_tipo, origen_clave, tasa_iva,
                 bloque_iva, documento_ref, metadata)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                str(tenant_id), str(fila["id"]), orden, linea["cuenta_id"], linea.get("tercero_id"),
                int(linea["debe_centavos"]), int(linea["haber_centavos"]),
                linea.get("descripcion") or "", linea.get("origen_tipo") or "sistema",
                linea.get("origen_clave"), linea.get("tasa_iva"), linea.get("bloque_iva"),
                linea.get("documento_ref"), __import__("json").dumps(linea.get("metadata") or {}, ensure_ascii=False, default=str),
            ),
        )
    con.execute(
        "UPDATE polizas SET total_debe_centavos = %s, total_haber_centavos = %s, cuadra = %s WHERE id = %s",
        (debe, haber, (debe == haber and debe > 0), str(fila["id"])),
    )
    if auto_aprobar and estado_inicial != "aprobada":
        # La aprobación por sistema exige doble LISTO en el snapshot; el
        # trigger de base lo vuelve a comprobar.
        con.execute(
            """
            UPDATE polizas
               SET estado = 'aprobada', aprobado_por_tipo = 'sistema',
                   aprobado_por = NULL, aprobada_en = now(), actualizado_en = now()
             WHERE id = %s
            """,
            (str(fila["id"]),),
        )
    fila = _obtener_poliza_fila(con, fila["id"])
    return {"poliza": _publica_poliza(con, fila), "creada": True, "existente": False}


# ---------------------------------------------------------------------------
# Construcción de líneas por tipo de documento
# ---------------------------------------------------------------------------

def _lineas_resultado(clasif: dict, uuid_factura: str, factura: dict, tercero_id: str | None,
                      ambito: str, documento_ref: str) -> tuple[list[dict], int]:
    rows = clasif["filas"].get(uuid_factura.lower(), [])
    lineas: list[dict] = []
    total = 0
    for row in rows:
        importe_c = _cnt(row["importe"])
        total += importe_c
        base_desc = row.get("descripcion") or factura.get("uuid_cfdi") or ""
        if ambito == "emitida":
            if importe_c > 0:
                lineas.append(_linea(row["cuenta_id"], haber=importe_c, descripcion=base_desc,
                                     tercero_id=tercero_id, origen_tipo="clasificacion",
                                     origen_clave=row.get("item_clave"), documento_ref=documento_ref))
            elif importe_c < 0:
                lineas.append(_linea(row["cuenta_id"], debe=-importe_c, descripcion=base_desc,
                                     tercero_id=tercero_id, origen_tipo="clasificacion",
                                     origen_clave=row.get("item_clave"), documento_ref=documento_ref))
        else:
            if importe_c > 0:
                lineas.append(_linea(row["cuenta_id"], debe=importe_c, descripcion=base_desc,
                                     tercero_id=tercero_id, origen_tipo="clasificacion",
                                     origen_clave=row.get("item_clave"), documento_ref=documento_ref))
            elif importe_c < 0:
                lineas.append(_linea(row["cuenta_id"], haber=-importe_c, descripcion=base_desc,
                                     tercero_id=tercero_id, origen_tipo="clasificacion",
                                     origen_clave=row.get("item_clave"), documento_ref=documento_ref))
    return lineas, total


def _bloquear_factura(con, tenant_id, anio, mes, factura, codigo: str, motivo: str, detalle=None):
    return _guardar_bloqueo(
        con, tenant_id, anio, mes, "factura", f"cfdi:{factura['uuid_cfdi']}",
        codigo, motivo, factura_uuid=factura["uuid_cfdi"], detalle=detalle or {},
    )


def _generar_factura(con, tenant_id, empresa_rfc: str, factura: dict, anio: int, mes: int,
                     fecha_arranque: date, cuentas: dict, libro_cache: dict, clasif_cache: dict,
                     conceptos_por_factura: dict) -> dict:
    uuid_f = str(factura["uuid_cfdi"])
    es_emitida = str(factura["rfc_emisor"]).upper() == empresa_rfc
    es_recibida = str(factura["rfc_receptor"]).upper() == empresa_rfc
    if not (es_emitida or es_recibida):
        return {"estado": "ignorada"}
    if factura["fecha"] < fecha_arranque:
        return {"estado": "previa_arranque", "factura_uuid": uuid_f}

    tipo = "factura" if factura["tipo"] == "I" else "nota"
    hecho_tipo = "factura" if tipo == "factura" else "nota"
    hecho_clave = f"cfdi:{uuid_f}"
    # Idempotencia: sólo la póliza activa del hecho evita regenerar. Si una
    # reversa aprobada liberó el hecho, se permite una nueva generación.
    existente = con.execute(
        """
        SELECT h.poliza_activa_id AS poliza_id
          FROM hechos_contables h
         WHERE h.tenant_id = %s AND h.hecho_tipo = %s AND h.hecho_clave = %s
        """,
        (str(tenant_id), hecho_tipo, hecho_clave),
    ).fetchone()
    if existente and existente["poliza_id"]:
        fila = _publica_poliza(con, _obtener_poliza_fila(con, existente["poliza_id"]))
        return {"estado": "existente", "poliza": fila, "poliza_id": fila["id"]}

    # Bloqueos D8–D11 antes de armar cualquier línea (sin póliza parcial).
    estatus = str(factura.get("estatus_sat") or "").strip().lower()
    if estatus.startswith("cancelad"):
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "cancelacion_pendiente_criterio_d8",
            "Factura cancelada: la cancelación, sustitución o reembolso requiere criterio (D8).",
        )
        return {"estado": "bloqueada", "bloqueo": b}
    total_c = _cnt(factura["total"])
    base_c = _cnt(Decimal(factura["subtotal"]) - Decimal(factura["descuento"]))
    if total_c == 0 or str(factura["rfc_emisor"]).upper() == str(factura["rfc_receptor"]).upper():
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "total_cero_o_factura_propia_pendiente_criterio_d11",
            "Factura con total cero o emitida a sí misma: pendiente de criterio (D11).",
        )
        return {"estado": "bloqueada", "bloqueo": b}
    conceptos = conceptos_por_factura.get(factura["id"], [])
    if any(_cnt(c.get("tasa_ieps") or 0) > 0 and _cnt(c.get("importe") or 0) > 0 for c in conceptos) or _cnt(factura.get("ieps")) > 0:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "ieps_pendiente_criterio_d10",
            "Factura con IEPS o impuesto local: falta mapeo contable (D10).",
            {"ieps": str(factura.get("ieps") or "0.00")},
        )
        return {"estado": "bloqueada", "bloqueo": b}

    # D9: descuento por concepto ya reflejado en importe se acepta; un
    # descuento global o no conciliable bloquea.
    desc_factura_c = _cnt(factura.get("descuento"))
    desc_conceptos_c = sum(_cnt(c.get("descuento")) for c in conceptos)
    if desc_factura_c - desc_conceptos_c > 0:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "descuento_global_pendiente_criterio_d9",
            "Descuento global o no conciliable con los conceptos: pendiente de criterio (D9).",
            {"descuento_factura": _fmt(desc_factura_c), "descuento_conceptos": _fmt(desc_conceptos_c)},
        )
        return {"estado": "bloqueada", "bloqueo": b}
    if any(_cnt(c.get("importe")) != _cnt(Decimal(c.get("cantidad") or 0) * Decimal(c.get("valor_unitario") or 0) - Decimal(c.get("descuento") or 0)) for c in conceptos):
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "descuento_no_conciliable_pendiente_criterio_d9",
            "El importe de un concepto no coincide con cantidad × valor unitario − descuento (D9).",
        )
        return {"estado": "bloqueada", "bloqueo": b}

    # Cuentas base de balance requeridas.
    faltan = _cuentas_faltantes(cuentas)
    if faltan:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "cuentas_incompletas",
            "Faltan cuentas base de pólizas activas y no agrupadoras.",
            {"faltan": faltan},
        )
        return {"estado": "bloqueada", "bloqueo": b}

    clasif = _clasificacion_mes(con, tenant_id, factura["fecha"].year, factura["fecha"].month, clasif_cache)
    pendientes = clasif["pendientes"].get(uuid_f.lower(), [])
    if pendientes:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "cuentas_incompletas",
            "La factura tiene renglones sin clasificar en cuentas de resultados.",
            {"pendientes": len(pendientes)},
        )
        return {"estado": "bloqueada", "bloqueo": b}
    ambito = "emitida" if es_emitida else "recibida"
    signo_base = -1 if factura["tipo"] == "E" else 1
    base_objetivo = signo_base * base_c
    contraparte_rfc = factura["rfc_receptor"] if es_emitida else factura["rfc_emisor"]
    contraparte_nombre = (factura.get("nombre_receptor") if es_emitida else factura.get("nombre_emisor")) or contraparte_rfc
    tercero_id = _tercero_para(con, tenant_id, contraparte_rfc, contraparte_nombre, es_emitida, es_recibida)

    lineas_res, total_res = _lineas_resultado(
        clasif, uuid_f, factura, tercero_id, ambito, uuid_f
    )
    if not lineas_res or total_res != base_objetivo:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "base_no_cuadra_con_clasificacion",
            "La base clasificada no coincide al centavo con la base de la factura.",
            {"base_factura": _fmt(base_objetivo), "base_clasificada": _fmt(total_res)},
        )
        return {"estado": "bloqueada", "bloqueo": b}

    libro = _libro(con, tenant_id, factura["fecha"].year, factura["fecha"].month, libro_cache)
    iva_header_c = _cnt(factura.get("iva_trasladado"))
    lineas: list[dict] = []
    metadata: dict = {"ambito": ambito, "base_centavos": abs(base_c)}
    mov = "Cargo" if es_recibida else "Abono"

    if es_emitida and factura["tipo"] == "I":
        iva_lib = _libro_factura(libro, uuid_f)
        causado_c = iva_lib["causado_c"]
        pendiente_c = iva_lib["pendiente_causar_c"]
        total_iva_c = causado_c + pendiente_c
        if total_iva_c == 0 and iva_header_c > 0:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "iva_factura_no_en_libro",
                "El IVA de la factura no aparece en el Libro del mes ni como causado ni como pendiente.",
            )
            return {"estado": "bloqueada", "bloqueo": b}
        if total_iva_c != iva_header_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "El IVA del Libro no coincide al centavo con el IVA de la factura (D16).",
                {"iva_factura": _fmt(iva_header_c), "iva_libro": _fmt(total_iva_c)},
            )
            return {"estado": "bloqueada", "bloqueo": b}
        if factura["metodo_pago"] == "PPD":
            # En PPD el IVA nace como no cobrado aunque el REP sea del mismo
            # mes: el cobro con complemento lo reclasifica a causado/cobrado.
            pendiente_c = total_iva_c
            causado_c = 0
        if base_c + total_iva_c != total_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "Base más IVA no coincide al centavo con el total de la factura (D16).",
                {"total": _fmt(total_c), "base_mas_iva": _fmt(base_c + total_iva_c)},
            )
            return {"estado": "bloqueada", "bloqueo": b}
        lineas.append(_linea(_cuenta(cuentas, CLIENTES)["id"], debe=total_c,
                             descripcion=f"Cliente {contraparte_rfc}", tercero_id=tercero_id,
                             origen_tipo="cfdi", origen_clave=f"cfdi:{uuid_f}",
                             documento_ref=uuid_f, bloque_iva="ninguno"))
        lineas.extend(lineas_res)
        if causado_c:
            lineas.append(_linea(_cuenta(cuentas, IVA_COBRADO)["id"], haber=causado_c,
                                 descripcion="IVA trasladado causado (Libro)",
                                 origen_tipo="libro_iva", origen_clave=f"causado:{uuid_f}",
                                 documento_ref=uuid_f, bloque_iva="causado"))
        if pendiente_c:
            lineas.append(_linea(_cuenta(cuentas, IVA_NO_COBRADO)["id"], haber=pendiente_c,
                                 descripcion="IVA trasladado no cobrado (Libro)",
                                 origen_tipo="libro_iva", origen_clave=f"pendiente:{uuid_f}",
                                 documento_ref=uuid_f, bloque_iva="iva_pendiente"))
        metadata.update({"iva_total_centavos": total_iva_c, "iva_causado_centavos": causado_c,
                         "iva_pendiente_centavos": pendiente_c, "iva_retenido_centavos": 0})
    elif es_recibida and factura["tipo"] == "I":
        iva_lib = _libro_factura(libro, uuid_f)
        acred_c = iva_lib["acreditable_c"] + iva_lib["no_acreditable_c"]
        pend_c = iva_lib["pendiente_pue_c"] + iva_lib["pendiente_ppd_c"]
        total_iva_c = acred_c + pend_c
        if total_iva_c == 0 and iva_header_c > 0:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "iva_factura_no_en_libro",
                "El IVA de la factura recibida no aparece en el Libro del mes.",
            )
            return {"estado": "bloqueada", "bloqueo": b}
        if total_iva_c != iva_header_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "El IVA del Libro no coincide al centavo con el IVA de la factura recibida (D16).",
                {"iva_factura": _fmt(iva_header_c), "iva_libro": _fmt(total_iva_c)},
            )
            return {"estado": "bloqueada", "bloqueo": b}
        iva_ret_c = _cnt(factura.get("iva_retenido"))
        isr_ret_c = _cnt(factura.get("isr_retenido"))
        if base_c + total_iva_c - iva_ret_c - isr_ret_c != total_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "Base más IVA menos retenciones no coincide al centavo con el total de la factura recibida (D16).",
                {"total": _fmt(total_c), "base_mas_iva_menos_retenciones": _fmt(base_c + total_iva_c - iva_ret_c - isr_ret_c)},
            )
            return {"estado": "bloqueada", "bloqueo": b}
        lineas.extend(lineas_res)
        lineas.append(_linea(_cuenta(cuentas, IVA_PENDIENTE)["id"], debe=total_iva_c,
                             descripcion="IVA pendiente de pago (Libro)",
                             origen_tipo="libro_iva", origen_clave=f"pendiente:{uuid_f}",
                             documento_ref=uuid_f, bloque_iva="iva_pendiente"))
        if iva_ret_c:
            lineas.append(_linea(_cuenta(cuentas, RET_IVA)["id"], haber=iva_ret_c,
                                 descripcion="IVA retenido por enterar", origen_tipo="cfdi",
                                 origen_clave=f"ret_iva:{uuid_f}", documento_ref=uuid_f,
                                 bloque_iva="retencion_iva"))
        if isr_ret_c:
            lineas.append(_linea(_cuenta(cuentas, RET_ISR)["id"], haber=isr_ret_c,
                                 descripcion="ISR retenido por enterar", origen_tipo="cfdi",
                                 origen_clave=f"ret_isr:{uuid_f}", documento_ref=uuid_f,
                                 bloque_iva="retencion_isr"))
        # El total del CFDI ya viene neto de retenciones (subtotal + IVA −
        # retenciones); el saldo a favor del proveedor es ese total.
        lineas.append(_linea(_cuenta(cuentas, PROVEEDORES)["id"], haber=total_c,
                             descripcion=f"Proveedor {contraparte_rfc}", tercero_id=tercero_id,
                             origen_tipo="cfdi", origen_clave=f"cfdi:{uuid_f}",
                             documento_ref=uuid_f, bloque_iva="ninguno"))
        metadata.update({"iva_total_centavos": total_iva_c, "iva_pendiente_centavos": total_iva_c,
                         "iva_retenido_centavos": iva_ret_c, "isr_retenido_centavos": isr_ret_c})
    elif es_emitida and factura["tipo"] == "E":
        iva_nota = _libro_nota(libro, uuid_f)
        iva_c = abs(iva_nota["causado_iva_c"]) or iva_header_c
        if base_c + iva_c != total_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "La nota de crédito no cuadra al centavo con su base e IVA (D16).",
            )
            return {"estado": "bloqueada", "bloqueo": b}
        lineas.extend(lineas_res)
        if iva_c:
            # Si la nota aparece en el causado del mes, reduce IVA cobrado; si
            # no, se asume que reduce saldo pendiente de una PPD no cobrada.
            cuenta_iva = IVA_COBRADO if iva_nota["en_libro_causado"] else IVA_NO_COBRADO
            lineas.append(_linea(_cuenta(cuentas, cuenta_iva)["id"], debe=iva_c,
                                 descripcion="IVA de nota de crédito emitida",
                                 origen_tipo="libro_iva", origen_clave=f"nota:{uuid_f}",
                                 documento_ref=uuid_f,
                                 bloque_iva="causado" if cuenta_iva == IVA_COBRADO else "iva_pendiente"))
        lineas.append(_linea(_cuenta(cuentas, CLIENTES)["id"], haber=total_c,
                             descripcion=f"Cliente {contraparte_rfc}", tercero_id=tercero_id,
                             origen_tipo="cfdi", origen_clave=f"nota:{uuid_f}",
                             documento_ref=uuid_f, bloque_iva="ninguno"))
        metadata.update({"iva_total_centavos": iva_c})
    else:
        # Nota de crédito recibida: reduce gasto/costo y IVA pendiente o acreditado.
        iva_nota = _libro_nota(libro, uuid_f)
        iva_c = abs(iva_nota["acreditable_iva_c"]) or abs(iva_nota["no_acreditable_iva_c"]) or iva_header_c
        if base_c + iva_c != total_c:
            b = _bloquear_factura(
                con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
                "La nota de crédito recibida no cuadra al centavo (D16).",
            )
            return {"estado": "bloqueada", "bloqueo": b}
        lineas.append(_linea(_cuenta(cuentas, PROVEEDORES)["id"], debe=total_c,
                             descripcion=f"Proveedor {contraparte_rfc}", tercero_id=tercero_id,
                             origen_tipo="cfdi", origen_clave=f"nota:{uuid_f}",
                             documento_ref=uuid_f, bloque_iva="ninguno"))
        lineas.extend(lineas_res)
        if iva_c:
            cuenta_iva = IVA_ACREDITABLE if iva_nota["en_libro_acreditable"] else IVA_PENDIENTE
            lineas.append(_linea(_cuenta(cuentas, cuenta_iva)["id"], haber=iva_c,
                                 descripcion="IVA de nota de crédito recibida",
                                 origen_tipo="libro_iva", origen_clave=f"nota:{uuid_f}",
                                 documento_ref=uuid_f,
                                 bloque_iva="acreditable" if cuenta_iva == IVA_ACREDITABLE else "iva_pendiente"))
        metadata.update({"iva_total_centavos": iva_c})

    debe, haber = _balance_lineas(lineas)
    if debe != haber or debe <= 0:
        b = _bloquear_factura(
            con, tenant_id, anio, mes, factura, "redondeo_pendiente_criterio_d16",
            "Las líneas de la póliza no cuadran al centavo (D16); no se registra parcial.",
            {"debe": _fmt(debe), "haber": _fmt(haber)},
        )
        return {"estado": "bloqueada", "bloqueo": b}

    doble, snapshot = _doble_listo(con, tenant_id, factura)
    metadata["doble_listo"] = bool(doble)
    metadata["requiere_aprobacion"] = not doble
    estado_inicial = "propuesta"
    concepto = (
        f"{'Nota de crédito' if tipo == 'nota' else 'Factura'} "
        f"{'emitida' if es_emitida else 'recibida'} {uuid_f} "
        f"({factura['fecha'].isoformat()})"
    )
    resultado = _crear_o_reutilizar_poliza(
        con, tenant_id, hecho_tipo=hecho_tipo, hecho_clave=hecho_clave, tipo=tipo,
        fecha=factura["fecha"], concepto=concepto, lineas=lineas,
        estado_inicial=estado_inicial, auto_aprobar=doble, snapshot=snapshot,
        factura=factura, documento_ref=uuid_f, metadata=metadata, origen="sistema", libro=libro,
    )
    _resolver_bloqueos(con, tenant_id, anio, mes, "factura", f"cfdi:{uuid_f}")
    return {"estado": "creada" if resultado["creada"] else "existente", "poliza": resultado["poliza"]}


def _generar_pago(con, tenant_id, empresa_rfc: str, complemento: dict, docto: dict, factura: dict | None,
                  anio: int, mes: int, fecha_arranque: date, cuentas: dict,
                  libro_cache: dict, cuenta_transito: dict | None = None) -> dict:
    uuid_rep = str(complemento["uuid_rep"])
    num_parcialidad = int(docto["num_parcialidad"])
    if factura is None:
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", f"rep:{uuid_rep}:{docto['uuid_factura']}:{num_parcialidad}",
            "factura_no_encontrada", "El documento del REP no corresponde a una factura de la empresa.",
            detalle={"uuid_factura": docto["uuid_factura"]},
        )}
    uuid_f = str(factura["uuid_cfdi"])
    es_emitida = str(factura["rfc_emisor"]).upper() == empresa_rfc
    es_recibida = str(factura["rfc_receptor"]).upper() == empresa_rfc
    if not (es_emitida or es_recibida) or factura["tipo"] != "I" or factura["metodo_pago"] != "PPD":
        return {"estado": "ignorada"}
    direccion = "cobro" if es_emitida else "pago"
    tipo = "cobro" if es_emitida else "pago"
    hecho_tipo = direccion
    hecho_clave = f"rep:{uuid_rep}:{uuid_f}:{num_parcialidad}:{direccion}"

    existente = con.execute(
        """
        SELECT h.poliza_activa_id AS poliza_id
          FROM hechos_contables h
         WHERE h.tenant_id = %s AND h.hecho_tipo = %s AND h.hecho_clave = %s
        """,
        (str(tenant_id), hecho_tipo, hecho_clave),
    ).fetchone()
    if existente and existente["poliza_id"]:
        fila = _publica_poliza(con, _obtener_poliza_fila(con, existente["poliza_id"]))
        return {"estado": "existente", "poliza": fila, "poliza_id": fila["id"]}
    if factura["fecha"] < fecha_arranque:
        # W1: factura previa al arranque; el pago sólo puede ir contra el
        # saldo de apertura aprobado (H7-F3). Sin apertura, bloqueo explícito.
        apertura = con.execute(
            "SELECT COUNT(*) AS n FROM polizas WHERE tipo = 'apertura' AND estado = 'aprobada'"
        ).fetchone()["n"]
        if not apertura:
            return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
                con, tenant_id, anio, mes, "complemento", hecho_clave,
                "sin_apertura_aprobada", "Pago de factura anterior al arranque sin apertura aprobada (W1).",
                factura_uuid=uuid_f,
            )}
    if str(factura.get("estatus_sat") or "").lower().startswith("cancelad"):
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "cancelacion_pendiente_criterio_d8", "Factura cancelada: pago pendiente de criterio (D8).",
            factura_uuid=uuid_f,
        )}
    estatus_rep = str(complemento.get("estatus_sat") or "sin_consultar").strip().lower() or "sin_consultar"
    if estatus_rep.startswith("cancelad"):
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "rep_cancelado", "El REP está cancelado ante el SAT y no genera póliza.",
            factura_uuid=uuid_f, detalle={"uuid_rep": uuid_rep},
        )}
    if _cuentas_faltantes(cuentas):
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "cuentas_incompletas", "Faltan cuentas base de pólizas activas y no agrupadoras.",
            factura_uuid=uuid_f, detalle={"faltan": _cuentas_faltantes(cuentas)},
        )}
    if not cuenta_transito:
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "cuenta_transito_pendiente",
            "Falta configurar la cuenta de Banco en tránsito (subcuenta de 102.01, D29) en la configuración contable.",
            factura_uuid=uuid_f,
        )}

    imp_pagado_c = _cnt(docto["imp_pagado"])
    if imp_pagado_c <= 0:
        return {"estado": "ignorada"}
    libro = _libro(con, tenant_id, complemento["fecha_pago"].year, complemento["fecha_pago"].month, libro_cache)
    iva_pago = _libro_pago(libro, uuid_f, uuid_rep, num_parcialidad, direccion)

    # Duplicados: misma parcialidad con otro REP o mismo importe/saldos con otro REP.
    duplicado = con.execute(
        """
        SELECT id FROM polizas
         WHERE tipo = %s AND factura_uuid = %s AND num_parcialidad = %s
           AND estado IN ('borrador', 'propuesta', 'aprobada')
           AND COALESCE(rep_uuid, '') <> %s
         LIMIT 1
        """,
        (tipo, uuid_f, num_parcialidad, uuid_rep),
    ).fetchone()
    if duplicado:
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "pago_duplicado", "Ya existe una póliza activa para la misma factura y parcialidad (pago duplicado).",
            factura_uuid=uuid_f,
        )}
    duplicado_monto = con.execute(
        """
        SELECT id FROM polizas
         WHERE tipo = %s AND factura_uuid = %s
           AND estado IN ('borrador', 'propuesta', 'aprobada')
           AND COALESCE(rep_uuid, '') <> %s
           AND (metadata->>'imp_pagado_centavos') = %s
           AND (metadata->>'saldo_anterior_centavos') = %s
           AND (metadata->>'saldo_insoluto_centavos') = %s
         LIMIT 1
        """,
        (tipo, uuid_f, uuid_rep, str(imp_pagado_c), str(_cnt(docto["saldo_anterior"])), str(_cnt(docto["saldo_insoluto"]))),
    ).fetchone()
    if duplicado_monto:
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "pago_duplicado", "Ya existe una póliza activa con el mismo importe y saldos (pago duplicado).",
            factura_uuid=uuid_f,
        )}

    # Suma neta de pagos/cobros activos sin reversa aprobada.
    total_c = _cnt(factura["total"])
    # En una factura con retenciones el total del CFDI ya es el neto pagadero.
    limite = total_c
    if factura["fecha"] < fecha_arranque:
        saldo = con.execute(
            "SELECT COALESCE(SUM(saldo_centavos), 0) AS s FROM apertura_saldos "
            "WHERE factura_uuid = %s AND tipo_saldo = %s",
            (uuid_f, "cliente" if es_emitida else "proveedor"),
        ).fetchone()["s"]
        limite = int(saldo)
    pagado_neto = con.execute(
        """
        SELECT COALESCE(SUM((p.metadata->>'imp_pagado_centavos')::bigint), 0) AS s
          FROM polizas p
          JOIN hechos_contables h ON h.tenant_id = p.tenant_id AND h.id = p.hecho_id
         WHERE p.tipo = %s AND p.factura_uuid = %s
           AND p.estado IN ('borrador', 'propuesta', 'aprobada')
        """,
        (tipo, uuid_f),
    ).fetchone()["s"]
    if int(pagado_neto) + imp_pagado_c > limite:
        codigo = "pago_excede_saldo_apertura" if factura["fecha"] < fecha_arranque else "pago_excede_total"
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave, codigo,
            "El pago excede el total de la factura o el saldo de apertura.",
            factura_uuid=uuid_f,
            detalle={"pagado_neto": _fmt(int(pagado_neto)), "nuevo": _fmt(imp_pagado_c), "limite": _fmt(limite)},
        )}

    contraparte_rfc = factura["rfc_receptor"] if es_emitida else factura["rfc_emisor"]
    contraparte_nombre = (factura.get("nombre_receptor") if es_emitida else factura.get("nombre_emisor")) or contraparte_rfc
    tercero_id = _tercero_para(con, tenant_id, contraparte_rfc, contraparte_nombre, es_emitida, es_recibida)
    lineas: list[dict] = []
    metadata: dict = {
        "direccion": direccion, "imp_pagado_centavos": imp_pagado_c,
        "saldo_anterior_centavos": _cnt(docto["saldo_anterior"]),
        "saldo_insoluto_centavos": _cnt(docto["saldo_insoluto"]),
        "num_parcialidad": num_parcialidad, "rep_estatus": estatus_rep,
    }
    if es_recibida:
        iva_pago_c = iva_pago["acreditado_c"]
        if iva_pago_c == 0 and iva_pago["no_acreditado_c"] > 0:
            return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
                con, tenant_id, anio, mes, "complemento", hecho_clave,
                "iva_no_acreditable_pendiente_criterio",
                "El IVA del pago está en no acreditable; falta criterio de gasto (D14).",
                factura_uuid=uuid_f,
            )}
        if iva_pago_c == 0:
            return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
                con, tenant_id, anio, mes, "complemento", hecho_clave,
                "iva_pago_no_en_libro",
                "El pago no tiene IVA acreditable en el Libro de IVA del mes; no se inventa.",
                factura_uuid=uuid_f,
            )}
        iva_factura_c = _cnt(factura["iva_trasladado"])
        iva_retenido_c = _cnt(factura["iva_retenido"])
        iva_ahora_c = iva_pago_c
        iva_diferido_c = 0
        if iva_retenido_c > 0 and iva_factura_c > 0:
            parte = int((Decimal(iva_pago_c) * Decimal(iva_retenido_c) / Decimal(iva_factura_c)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            parte = max(0, min(parte, iva_pago_c))
            iva_ahora_c = iva_pago_c - parte
            iva_diferido_c = parte
        lineas.append(_linea(_cuenta(cuentas, PROVEEDORES)["id"], debe=imp_pagado_c,
                             descripcion=f"Pago a proveedor {contraparte_rfc} REP {uuid_rep}",
                             tercero_id=tercero_id, origen_tipo="rep", origen_clave=hecho_clave,
                             documento_ref=uuid_rep))
        lineas.append(_linea(str(cuenta_transito["id"]), haber=imp_pagado_c,
                             descripcion="Banco en tránsito (REP antes de conciliar)",
                             origen_tipo="rep", origen_clave=hecho_clave, documento_ref=uuid_rep,
                             bloque_iva="ninguno"))
        if iva_ahora_c:
            lineas.append(_linea(_cuenta(cuentas, IVA_ACREDITABLE)["id"], debe=iva_ahora_c,
                                 descripcion="IVA acreditable del pago (Libro)",
                                 origen_tipo="libro_iva", origen_clave=f"pago:{uuid_f}:{num_parcialidad}",
                                 documento_ref=uuid_rep, bloque_iva="acreditable"))
            lineas.append(_linea(_cuenta(cuentas, IVA_PENDIENTE)["id"], haber=iva_ahora_c,
                                 descripcion="IVA pendiente aplicado al pago",
                                 origen_tipo="libro_iva", origen_clave=f"pendiente:{uuid_f}",
                                 documento_ref=uuid_f, bloque_iva="iva_pendiente"))
        metadata.update({
            "iva_pagado_libro_centavos": iva_pago_c, "iva_acreditable_centavos": iva_ahora_c,
            "iva_retenido_diferido_centavos": iva_diferido_c,
        })
        if iva_diferido_c:
            ny, nm = _mes_siguiente(complemento["fecha_pago"].year, complemento["fecha_pago"].month)
            metadata["iva_retenido_liberacion"] = f"{ny:04d}-{nm:02d}"
    else:
        lineas.append(_linea(str(cuenta_transito["id"]), debe=imp_pagado_c,
                             descripcion="Banco en tránsito (cobro con REP)",
                             origen_tipo="rep", origen_clave=hecho_clave, documento_ref=uuid_rep,
                             bloque_iva="ninguno"))
        lineas.append(_linea(_cuenta(cuentas, CLIENTES)["id"], haber=imp_pagado_c,
                             descripcion=f"Cobro a cliente {contraparte_rfc} REP {uuid_rep}",
                             tercero_id=tercero_id, origen_tipo="rep", origen_clave=hecho_clave,
                             documento_ref=uuid_rep))
        iva_cobro_c = iva_pago["causado_c"]
        if iva_cobro_c:
            lineas.append(_linea(_cuenta(cuentas, IVA_NO_COBRADO)["id"], debe=iva_cobro_c,
                                 descripcion="IVA no cobrado que se causa con el cobro",
                                 origen_tipo="libro_iva", origen_clave=f"cobro:{uuid_f}:{num_parcialidad}",
                                 documento_ref=uuid_rep, bloque_iva="iva_pendiente"))
            lineas.append(_linea(_cuenta(cuentas, IVA_COBRADO)["id"], haber=iva_cobro_c,
                                 descripcion="IVA trasladado causado con el cobro",
                                 origen_tipo="libro_iva", origen_clave=f"cobro:{uuid_f}:{num_parcialidad}",
                                 documento_ref=uuid_rep, bloque_iva="causado"))
        metadata.update({"iva_causado_centavos": iva_cobro_c})

    debe, haber = _balance_lineas(lineas)
    if debe != haber or debe <= 0:
        return {"estado": "bloqueada", "bloqueo": _guardar_bloqueo(
            con, tenant_id, anio, mes, "complemento", hecho_clave,
            "redondeo_pendiente_criterio_d16",
            "Las líneas del pago no cuadran al centavo (D16).",
            factura_uuid=uuid_f, detalle={"debe": _fmt(debe), "haber": _fmt(haber)},
        )}
    doble, snapshot = _doble_listo(con, tenant_id, factura)
    rep_vigente = estatus_rep == "vigente"
    auto = bool(doble and rep_vigente)
    metadata["doble_listo"] = bool(doble)
    metadata["rep_vigente"] = rep_vigente
    metadata["requiere_aprobacion"] = not auto
    concepto = (
        f"{'Cobro' if es_emitida else 'Pago'} PPD REP {uuid_rep} factura {uuid_f} "
        f"parcialidad {num_parcialidad}"
    )
    resultado = _crear_o_reutilizar_poliza(
        con, tenant_id, hecho_tipo=hecho_tipo, hecho_clave=hecho_clave, tipo=tipo,
        fecha=complemento["fecha_pago"], concepto=concepto, lineas=lineas,
        estado_inicial="propuesta", auto_aprobar=auto, snapshot=snapshot,
        factura=factura, rep_uuid=uuid_rep, docto_id=int(docto["id"]),
        num_parcialidad=num_parcialidad, documento_ref=uuid_rep, metadata=metadata,
        origen="sistema", libro=libro,
    )
    _resolver_bloqueos(con, tenant_id, anio, mes, "complemento", hecho_clave)
    return {"estado": "creada" if resultado["creada"] else "existente", "poliza": resultado["poliza"]}


def _generar_retenciones_liberadas(con, tenant_id, anio: int, mes: int, cuentas: dict,
                                   libro_cache: dict) -> list[dict]:
    """Reclasifica en el mes siguiente el IVA retenido de pagos del mes anterior."""
    periodo = f"{int(anio):04d}-{int(mes):02d}"
    if _cuentas_faltantes(cuentas):
        return []
    filas = con.execute(
        """
        SELECT * FROM polizas
         WHERE tipo = 'pago' AND estado = 'aprobada'
           AND metadata->>'iva_retenido_liberacion' = %s
           AND COALESCE((metadata->>'iva_retenido_diferido_centavos')::bigint, 0) > 0
         ORDER BY fecha, id
        """,
        (periodo,),
    ).fetchall()
    resultados = []
    for pago in filas:
        factura = None
        if pago.get("factura_id"):
            factura = con.execute("SELECT * FROM facturas WHERE id = %s", (str(pago["factura_id"]),)).fetchone()
        if not factura:
            continue
        factura = dict(factura)
        existente = con.execute(
            """
            SELECT p.id FROM polizas p
              JOIN hechos_contables h ON h.tenant_id = p.tenant_id AND h.id = p.hecho_id
             WHERE p.tenant_id = %s AND h.hecho_tipo = 'retencion' AND h.hecho_clave = %s
               AND p.estado IN ('borrador', 'propuesta', 'aprobada') LIMIT 1
            """,
            (str(tenant_id), f"retencion:{pago['id']}"),
        ).fetchone()
        if existente:
            fila = _publica_poliza(con, _obtener_poliza_fila(con, existente["id"]))
            resultados.append({"estado": "existente", "poliza": fila, "poliza_id": fila["id"]})
            continue
        monto = int((pago["metadata"] or {}).get("iva_retenido_diferido_centavos") or 0)
        if monto <= 0:
            continue
        lineas = [
            _linea(_cuenta(cuentas, IVA_ACREDITABLE)["id"], debe=monto,
                   descripcion="IVA retenido acreditable del mes siguiente (C3)",
                   origen_tipo="retencion", origen_clave=f"retencion:{pago['id']}",
                   documento_ref=pago.get("rep_uuid"), bloque_iva="acreditable"),
            _linea(_cuenta(cuentas, IVA_PENDIENTE)["id"], haber=monto,
                   descripcion="IVA pendiente de retención que se acredita",
                   origen_tipo="retencion", origen_clave=f"retencion:{pago['id']}",
                   documento_ref=pago.get("factura_uuid"), bloque_iva="iva_pendiente"),
        ]
        doble, snapshot = _doble_listo(con, tenant_id, factura)
        resultado = _crear_o_reutilizar_poliza(
            con, tenant_id, hecho_tipo="retencion", hecho_clave=f"retencion:{pago['id']}",
            tipo="retencion", fecha=date(int(anio), int(mes), 1),
            concepto=f"Acreditamiento de IVA retenido del pago {pago['id']} (mes siguiente al pago)",
            lineas=lineas, estado_inicial="propuesta", auto_aprobar=doble, snapshot=snapshot,
            factura=factura, documento_ref=str(pago["id"]),
            metadata={"origen_poliza_id": str(pago["id"]), "iva_diferido_mes_anterior_centavos": monto,
                      "doble_listo": bool(doble)},
            origen="sistema", libro=None,
        )
        resultados.append({"estado": "creada" if resultado["creada"] else "existente", "poliza": resultado["poliza"]})
    return resultados


# ---------------------------------------------------------------------------
# Generación del periodo
# ---------------------------------------------------------------------------

def generar_polizas(con, tenant_id, anio: int, mes: int) -> dict:
    _periodo_valido(anio, mes)
    _exigir_periodo_abierto(con, tenant_id, anio, mes)
    config = con.execute("SELECT * FROM configuracion_contable").fetchone()
    if not config:
        raise ErrorContabilidad("Falta configurar la fecha de arranque contable antes de generar pólizas.")
    fecha_arranque = config["fecha_arranque"]
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ErrorContabilidad("La empresa no existe.")
    empresa_rfc = str(empresa["rfc"]).upper()
    cuentas = _mapa_cuentas(con)
    cuenta_transito = None
    if config.get("cuenta_transito_id"):
        for fila_cuenta in cuentas.values():
            if str(fila_cuenta["id"]) == str(config["cuenta_transito_id"]):
                # Debe ser una cuenta activa, no agrupadora, de naturaleza
                # deudora y bajo 102.01 (C2/D29); si no, se bloquea el REP.
                if (fila_cuenta.get("activa") and not fila_cuenta.get("es_agrupacion")
                        and str(fila_cuenta.get("codigo", "")).startswith("102.01")):
                    cuenta_transito = fila_cuenta
                break
    libro_cache: dict = {}
    clasif_cache: dict = {}
    inicio, fin = _fecha_inicio(anio, mes), _fecha_fin(anio, mes)

    facturas = con.execute(
        """
        SELECT * FROM facturas
         WHERE (upper(rfc_emisor) = %s OR upper(rfc_receptor) = %s)
           AND tipo IN ('I', 'E')
           AND fecha BETWEEN %s AND %s
         ORDER BY fecha, uuid_cfdi, id
        """,
        (empresa_rfc, empresa_rfc, inicio, fin),
    ).fetchall()
    ids_facturas = [f["id"] for f in facturas]
    conceptos_por_factura: dict = {}
    if ids_facturas:
        for c in con.execute(
            "SELECT * FROM conceptos WHERE factura_id = ANY(%s) ORDER BY factura_id, id",
            (ids_facturas,),
        ).fetchall():
            conceptos_por_factura.setdefault(c["factura_id"], []).append(dict(c))

    creadas, existentes, bloqueos = [], [], []
    for factura_row in facturas:
        factura = dict(factura_row)
        resultado = _generar_factura(
            con, tenant_id, empresa_rfc, factura, anio, mes, fecha_arranque, cuentas,
            libro_cache, clasif_cache, conceptos_por_factura,
        )
        if resultado["estado"] in ("creada", "existente"):
            (creadas if resultado["estado"] == "creada" else existentes).append(resultado["poliza"])
        elif resultado["estado"] == "bloqueada":
            bloqueos.append(resultado["bloqueo"])

    # Pagos y cobros con REP del mes, por cada docto. D27: si existiera una
    # tabla de pagos por pago con más de una fecha en el mismo complemento, se
    # bloquea el complemento completo (no hay póliza parcial).
    complementos = con.execute(
        """
        SELECT * FROM complementos_pago
         WHERE fecha_pago BETWEEN %s AND %s
         ORDER BY fecha_pago, uuid_rep, id
        """,
        (inicio, fin),
    ).fetchall()
    for comp_row in complementos:
        comp = dict(comp_row)
        if con.execute("SELECT to_regclass('public.pagos_rep') AS t").fetchone()["t"]:
            fechas = con.execute(
                "SELECT DISTINCT fecha_pago FROM pagos_rep WHERE complemento_id = %s", (str(comp["id"]),)
            ).fetchall()
            if len(fechas) > 1:
                bloqueos.append(_guardar_bloqueo(
                    con, tenant_id, anio, mes, "complemento", f"rep:{comp['uuid_rep']}",
                    "rep_multipago_otro_mes_pendiente_criterio",
                    "El complemento tiene pagos en fechas distintas; D27 sigue pendiente (sin póliza parcial).",
                    detalle={"fechas": [str(f[0]) for f in fechas]},
                ))
                continue
        doctos = con.execute(
            "SELECT * FROM doctos_pago WHERE complemento_id = %s ORDER BY num_parcialidad, id",
            (str(comp["id"]),),
        ).fetchall()
        for docto_row in doctos:
            docto = dict(docto_row)
            factura_row = con.execute(
                "SELECT * FROM facturas WHERE lower(uuid_cfdi) = lower(%s) LIMIT 1",
                (str(docto["uuid_factura"]),),
            ).fetchone()
            factura = dict(factura_row) if factura_row else None
            resultado = _generar_pago(
                con, tenant_id, empresa_rfc, comp, docto, factura, anio, mes,
                fecha_arranque, cuentas, libro_cache, cuenta_transito=cuenta_transito,
            )
            if resultado["estado"] in ("creada", "existente"):
                (creadas if resultado["estado"] == "creada" else existentes).append(resultado["poliza"])
            elif resultado["estado"] == "bloqueada":
                bloqueos.append(resultado["bloqueo"])

    for resultado in _generar_retenciones_liberadas(con, tenant_id, anio, mes, cuentas, libro_cache):
        if resultado["estado"] == "creada":
            creadas.append(resultado["poliza"])
        elif resultado["estado"] == "existente":
            existentes.append(resultado["poliza"])

    return {
        "periodo": {"anio": int(anio), "mes": int(mes)},
        "creadas": len(creadas), "existentes": len(existentes), "bloqueos": bloqueos,
        "polizas_creadas": creadas,
        "polizas_existentes": existentes,
        "aprobadas": suma_estado(creadas, "aprobada"),
        "propuestas": suma_estado(creadas, "propuesta"),
    }


def suma_estado(polizas: list[dict], estado: str) -> int:
    return sum(1 for p in polizas if p["estado"] == estado)


# ---------------------------------------------------------------------------
# Pólizas manuales, aprobación y reversa
# ---------------------------------------------------------------------------

def _lineas_entrada(con, tenant_id, lineas: list[dict]) -> list[dict]:
    if not isinstance(lineas, list) or len(lineas) < 2:
        raise ErrorContabilidad("Una póliza necesita al menos dos líneas.")
    salida: list[dict] = []
    for i, linea in enumerate(lineas):
        cuenta_id = str(linea.get("cuenta_id") or "").strip()
        if not cuenta_id:
            raise ErrorContabilidad(f"La línea {i + 1} requiere cuenta_id.")
        cuenta = con.execute(
            "SELECT * FROM cuentas_contables WHERE id = %s", (cuenta_id,)
        ).fetchone()
        if not cuenta:
            raise ErrorContabilidad(f"La cuenta de la línea {i + 1} no existe en la empresa.")
        if not cuenta["activa"] or cuenta.get("es_agrupacion"):
            raise ErrorContabilidad(f"La cuenta {cuenta['codigo']} no está activa o es de agrupación.")
        try:
            debe = _cnt(linea.get("debe")) if linea.get("debe") not in (None, "") else 0
            haber = _cnt(linea.get("haber")) if linea.get("haber") not in (None, "") else 0
        except Exception as error:  # noqa: BLE001
            raise ErrorContabilidad(f"Importe inválido en la línea {i + 1}.") from error
        if (debe > 0) == (haber > 0) or debe < 0 or haber < 0:
            raise ErrorContabilidad(f"La línea {i + 1} debe tener exactamente un cargo o un abono positivo.")
        tercero_id = linea.get("tercero_id")
        if tercero_id:
            try:
                uuidlib.UUID(str(tercero_id))
            except (ValueError, TypeError, AttributeError) as error:
                raise ErrorContabilidad("El tercero de la línea no tiene un ID válido.") from error
            if not con.execute(
                "SELECT 1 FROM contabilidad_terceros WHERE id = %s", (str(tercero_id),)
            ).fetchone():
                raise ErrorContabilidad("El tercero de la línea no existe en la empresa.")
        salida.append(_linea(
            cuenta_id, debe=debe, haber=haber,
            descripcion=str(linea.get("descripcion") or "")[:300],
            tercero_id=str(tercero_id) if tercero_id else None,
            origen_tipo="manual", origen_clave=linea.get("origen_clave"),
            documento_ref=linea.get("documento_ref"),
            metadata=linea.get("metadata") if isinstance(linea.get("metadata"), dict) else {},
        ))
    debe_t, haber_t = _balance_lineas(salida)
    if debe_t != haber_t or debe_t <= 0:
        raise ErrorContabilidad("La póliza manual no cuadra al centavo: cargos y abonos deben ser iguales.")
    return salida


def crear_poliza_manual(con, tenant_id, usuario_id, datos: dict) -> dict:
    if not usuario_id:
        raise ErrorContabilidad("Se requiere un usuario para capturar la póliza manual.")
    config = con.execute("SELECT fecha_arranque FROM configuracion_contable").fetchone()
    if not config:
        raise ErrorContabilidad("Falta configurar la fecha de arranque contable.")
    try:
        fecha = date.fromisoformat(str(datos.get("fecha") or "").strip())
    except ValueError as error:
        raise ErrorContabilidad("Indica la fecha de la póliza en formato AAAA-MM-DD.") from error
    if fecha < config["fecha_arranque"]:
        raise ConflictoContable("La fecha de la póliza es anterior a la fecha de arranque contable.")
    _exigir_periodo_abierto(con, tenant_id, fecha.year, fecha.month)
    concepto = " ".join(str(datos.get("concepto") or "").split())[:500]
    if len(concepto) < 3:
        raise ErrorContabilidad("Indica el concepto de la póliza (al menos 3 caracteres).")
    motivo = " ".join(str(datos.get("motivo") or "").split())[:500] or None
    lineas = _lineas_entrada(con, tenant_id, datos.get("lineas") or [])
    poliza_id = str(uuidlib.uuid4())
    hecho = _guardar_hecho(con, tenant_id, "manual", f"manual:{poliza_id}")
    hecho = dict(con.execute(
        "SELECT * FROM hechos_contables WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (str(tenant_id), str(hecho["id"])),
    ).fetchone())
    debe, haber = _balance_lineas(lineas)
    fila = con.execute(
        """
        INSERT INTO polizas
            (id, tenant_id, hecho_id, secuencia, tipo, estado, fecha, concepto, moneda,
             total_debe_centavos, total_haber_centavos, cuadra, origen, creado_por,
             motivo, metadata)
        VALUES (%s, %s, %s, 1, 'manual', 'borrador', %s, %s, 'MXN', %s, %s, true,
                'usuario', %s, %s, %s::jsonb)
        RETURNING *
        """,
        (
            poliza_id, str(tenant_id), str(hecho["id"]), fecha, concepto,
            debe, haber, str(usuario_id), motivo,
            __import__("json").dumps({"doble_listo": False, "requiere_aprobacion": True}, ensure_ascii=False),
        ),
    ).fetchone()
    for orden, linea in enumerate(lineas):
        con.execute(
            """
            INSERT INTO polizas_lineas
                (tenant_id, poliza_id, orden, cuenta_id, tercero_id, debe_centavos,
                 haber_centavos, descripcion, origen_tipo, origen_clave, bloque_iva,
                 documento_ref, metadata)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                str(tenant_id), poliza_id, orden, linea["cuenta_id"], linea.get("tercero_id"),
                linea["debe_centavos"], linea["haber_centavos"], linea["descripcion"],
                "manual", linea.get("origen_clave"), linea.get("bloque_iva"),
                linea.get("documento_ref"),
                __import__("json").dumps(linea.get("metadata") or {}, ensure_ascii=False),
            ),
        )
    return _publica_poliza(con, dict(fila), incluir_lineas=True)


def aprobar_poliza(con, tenant_id, usuario_id, rol: str | None, poliza_id, datos: dict | None = None) -> dict:
    if str(rol or "").strip().lower() not in ROLES_APROBADOR:
        raise ErrorContabilidad("Sólo un fiscalista o administrador puede aprobar pólizas.")
    fila = _obtener_poliza_fila(con, poliza_id, bloquear=True)
    if fila["estado"] == "aprobada":
        raise ConflictoContable("La póliza ya está aprobada y es inmutable.")
    if fila["estado"] not in ("borrador", "propuesta"):
        raise ConflictoContable(f"La póliza está en estado {fila['estado']} y no se puede aprobar.")
    if fila.get("creado_por") and str(fila["creado_por"]) == str(usuario_id):
        raise ConflictoContable("Quien capturó la póliza no puede aprobarla; se requiere otra persona.")
    con.execute(
        """
        UPDATE polizas
           SET estado = 'aprobada', aprobado_por_tipo = 'usuario',
               aprobado_por = %s, aprobada_en = now(), actualizado_en = now()
         WHERE id = %s
        """,
        (str(usuario_id), str(fila["id"])),
    )
    return _publica_poliza(con, _obtener_poliza_fila(con, fila["id"]), incluir_lineas=True)


def reversar_poliza(con, tenant_id, usuario_id, poliza_id, datos: dict | None = None) -> dict:
    datos = datos or {}
    original = _obtener_poliza_fila(con, poliza_id, bloquear=True)
    if original["estado"] != "aprobada":
        raise ConflictoContable("Sólo se puede reversar una póliza aprobada.")
    if original["tipo"] == "reversa":
        raise ConflictoContable("No se puede reversar una reversa.")
    existente = con.execute(
        """
        SELECT id FROM polizas
         WHERE reversa_de_id = %s AND estado IN ('borrador', 'propuesta', 'aprobada') LIMIT 1
        """,
        (str(original["id"]),),
    ).fetchone()
    if existente:
        raise ConflictoContable("Ya existe una reversa activa para esta póliza.")
    motivo = " ".join(str(datos.get("motivo") or "").split())[:500]
    if len(motivo) < 5:
        raise ErrorContabilidad("Escribe el motivo de la reversa (al menos 5 caracteres).")
    config = con.execute("SELECT fecha_arranque FROM configuracion_contable").fetchone()
    if not config:
        raise ErrorContabilidad("Falta configurar la fecha de arranque contable.")
    fecha_txt = str(datos.get("fecha") or "").strip()
    if fecha_txt:
        try:
            fecha = date.fromisoformat(fecha_txt)
        except ValueError as error:
            raise ErrorContabilidad("La fecha de la reversa debe tener formato AAAA-MM-DD.") from error
    else:
        fecha = max(date.today(), config["fecha_arranque"])
    if fecha < config["fecha_arranque"]:
        raise ConflictoContable("La reversa no puede tener fecha anterior a la fecha de arranque.")
    _exigir_periodo_abierto(con, tenant_id, fecha.year, fecha.month)
    lineas_orig = con.execute(
        "SELECT * FROM polizas_lineas WHERE poliza_id = %s ORDER BY orden, id", (str(original["id"]),)
    ).fetchall()
    lineas = []
    for l in lineas_orig:
        l = dict(l)
        lineas.append(_linea(
            str(l["cuenta_id"]), debe=int(l["haber_centavos"]), haber=int(l["debe_centavos"]),
            descripcion=f"Reversa: {l.get('descripcion') or ''}",
            tercero_id=str(l["tercero_id"]) if l.get("tercero_id") else None,
            origen_tipo="reversa", origen_clave=str(original["id"]),
            tasa_iva=l.get("tasa_iva"), bloque_iva=l.get("bloque_iva"),
            documento_ref=l.get("documento_ref"),
        ))
    resultado = _crear_o_reutilizar_poliza(
        con, tenant_id, hecho_tipo="reversa", hecho_clave=f"reversa:{original['id']}",
        tipo="reversa", fecha=fecha,
        concepto=f"Reversa de póliza {original['id']}: {original['concepto']}",
        lineas=lineas, estado_inicial="propuesta", auto_aprobar=False,
        snapshot=original.get("doble_listo_snapshot") or {"primero": None, "segundo": None},
        factura=None, documento_ref=str(original["id"]), reversa_de_id=str(original["id"]),
        motivo=motivo, metadata={"reversa_de": str(original["id"]), "motivo": motivo},
        creado_por=usuario_id, origen="usuario", libro=None,
    )
    return resultado["poliza"]


# ---------------------------------------------------------------------------
# Saldos y comparación con el Libro
# ---------------------------------------------------------------------------

def saldos_cuentas(con, tenant_id, anio: int | None = None, mes: int | None = None) -> dict:
    params: list = [str(tenant_id)]
    filtro = ""
    if anio is not None and mes is not None:
        _periodo_valido(anio, mes)
        filtro = " AND p.fecha BETWEEN %s AND %s"
        params += [_fecha_inicio(anio, mes), _fecha_fin(anio, mes)]
    filas = con.execute(
        f"""
        SELECT c.id AS cuenta_id, c.codigo, c.nombre, c.tipo, c.naturaleza,
               COALESCE(SUM(l.debe_centavos), 0)::bigint AS debe_centavos,
               COALESCE(SUM(l.haber_centavos), 0)::bigint AS haber_centavos
          FROM polizas p
          JOIN polizas_lineas l ON l.tenant_id = p.tenant_id AND l.poliza_id = p.id
          JOIN cuentas_contables c ON c.tenant_id = l.tenant_id AND c.id = l.cuenta_id
         WHERE p.tenant_id = %s AND p.estado = 'aprobada'{filtro}
         GROUP BY c.id, c.codigo, c.nombre, c.tipo, c.naturaleza
         ORDER BY c.codigo
        """,
        tuple(params),
    ).fetchall()
    cuentas = []
    for f in filas:
        debe, haber = int(f["debe_centavos"]), int(f["haber_centavos"])
        saldo = debe - haber
        cuentas.append({
            "cuenta_id": str(f["cuenta_id"]), "codigo": f["codigo"], "nombre": f["nombre"],
            "tipo": f["tipo"], "naturaleza": f["naturaleza"],
            "debe_centavos": debe, "haber_centavos": haber,
            "debe": _fmt(debe), "haber": _fmt(haber),
            "saldo_centavos": saldo, "saldo": _fmt(saldo),
            "saldo_deudor": _fmt(max(saldo, 0)), "saldo_acreedor": _fmt(max(-saldo, 0)),
        })
    return {
        "periodo": {"anio": anio, "mes": mes} if anio is not None and mes is not None else None,
        "cuentas": cuentas,
    }


def comparar_libro_iva(con, tenant_id, anio: int, mes: int) -> dict:
    _periodo_valido(anio, mes)
    libro = iva.libro_iva(con, tenant_id, anio, mes)
    filas = con.execute(
        """
        SELECT p.tipo, p.metadata, l.bloque_iva,
               SUM(l.debe_centavos)::bigint AS debe, SUM(l.haber_centavos)::bigint AS haber
          FROM polizas p
          JOIN polizas_lineas l ON l.tenant_id = p.tenant_id AND l.poliza_id = p.id
         WHERE p.tenant_id = %s AND p.estado = 'aprobada'
           AND p.fecha BETWEEN %s AND %s
         GROUP BY p.tipo, p.metadata, l.bloque_iva
        """,
        (str(tenant_id), _fecha_inicio(anio, mes), _fecha_fin(anio, mes)),
    ).fetchall()
    causado_ledger = 0
    acreditable_ledger = 0
    retenido_diferido = 0
    for f in filas:
        debe, haber = int(f["debe"]), int(f["haber"])
        if f["bloque_iva"] == "causado":
            causado_ledger += haber - debe
        if f["bloque_iva"] == "acreditable":
            acreditable_ledger += debe - haber
        if f["tipo"] == "pago":
            meta = f["metadata"] or {}
            # Sólo la parte del pago cuyo IVA retenido se difiere este mes.
            pass
    # Retenido diferido del mes: se toma por póliza de pago (no agregado).
    pagos = con.execute(
        """
        SELECT COALESCE(SUM((metadata->>'iva_retenido_diferido_centavos')::bigint), 0) AS s
          FROM polizas
         WHERE tenant_id = %s AND tipo = 'pago' AND estado = 'aprobada'
           AND fecha BETWEEN %s AND %s
        """,
        (str(tenant_id), _fecha_inicio(anio, mes), _fecha_fin(anio, mes)),
    ).fetchone()["s"]
    retenido_diferido = int(pagos or 0)
    liberado = con.execute(
        """
        SELECT COALESCE(SUM((metadata->>'iva_diferido_mes_anterior_centavos')::bigint), 0) AS s
          FROM polizas
         WHERE tenant_id = %s AND tipo = 'retencion' AND estado = 'aprobada'
           AND fecha BETWEEN %s AND %s
        """,
        (str(tenant_id), _fecha_inicio(anio, mes), _fecha_fin(anio, mes)),
    ).fetchone()["s"]
    retenido_liberado = int(liberado or 0)
    causado_libro = _cnt(libro["causado"]["total_iva"])
    acreditable_libro = _cnt(libro["acreditable"]["total_iva"])
    dif_causado = causado_libro - causado_ledger
    dif_acreditable = acreditable_libro - (acreditable_ledger + retenido_diferido - retenido_liberado)
    return {
        "periodo": {"anio": int(anio), "mes": int(mes)},
        "causado": {"libro_centavos": causado_libro, "polizas_centavos": causado_ledger,
                    "diferencia_centavos": dif_causado, "coincide": dif_causado == 0},
        "acreditable": {
            "libro_centavos": acreditable_libro,
            "polizas_centavos": acreditable_ledger,
            "retenido_diferido_centavos": retenido_diferido,
            "retenido_liberado_centavos": retenido_liberado,
            "diferencia_centavos": dif_acreditable,
            "coincide": dif_acreditable == 0,
            "nota": "El IVA retenido se acredita en el mes siguiente al pago (C3); se suma el diferido del mes y se resta el liberado." if (retenido_diferido or retenido_liberado) else "",
        },
        "coincide": dif_causado == 0 and dif_acreditable == 0,
        "libro_hash_entradas": (libro.get("procedencia") or {}).get("hash_entradas"),
        "libro_base_fiscal": (libro.get("procedencia") or {}).get("base_fiscal"),
    }


def confirmar_pue_pendiente(con, tenant_id, usuario_id, rol: str | None, datos: dict) -> dict:
    if str(rol or "").strip().lower() not in ROLES_APROBADOR:
        raise ErrorContabilidad("Sólo fiscalista o administrador pueden confirmar una PUE pendiente.")
    factura_uuid = str(datos.get("factura_uuid") or "").strip()
    if not factura_uuid:
        raise ErrorContabilidad("Indica la factura PUE pendiente.")
    factura = con.execute(
        "SELECT * FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (factura_uuid,)
    ).fetchone()
    if not factura:
        raise NoEncontrado("Factura no encontrada.")
    if factura["metodo_pago"] != "PUE":
        raise ErrorContabilidad("La factura no es PUE.")
    anio = int(datos.get("anio") or factura["fecha"].year)
    mes = int(datos.get("mes") or factura["fecha"].month)
    _periodo_valido(anio, mes)
    direccion = str(datos.get("direccion") or ("cobro" if con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()["rfc"].upper() == str(factura["rfc_emisor"]).upper() else "pago")).lower()
    if direccion not in ("cobro", "pago"):
        raise ErrorContabilidad("La dirección debe ser cobro o pago.")
    importe = datos.get("importe") or factura["total"]
    importe_c = _cnt(importe)
    if importe_c <= 0:
        raise ErrorContabilidad("El importe confirmado debe ser mayor a cero.")
    motivo = " ".join(str(datos.get("motivo") or "").split())[:500]
    if len(motivo) < 5:
        raise ErrorContabilidad("Escribe el motivo de la confirmación (al menos 5 caracteres).")
    fila = con.execute(
        """
        INSERT INTO confirmaciones_pue_pendiente
            (tenant_id, factura_id, factura_uuid, periodo_anio, periodo_mes, direccion,
             importe_centavos, motivo, confirmado_por, estado)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'vigente')
        ON CONFLICT (tenant_id, factura_id, periodo_anio, periodo_mes, direccion)
        DO UPDATE SET importe_centavos = EXCLUDED.importe_centavos, motivo = EXCLUDED.motivo,
                      confirmado_por = EXCLUDED.confirmado_por, confirmado_en = now(),
                      estado = 'vigente', anulada_por = NULL, anulada_en = NULL
        RETURNING *
        """,
        (
            str(tenant_id), str(factura["id"]), factura["uuid_cfdi"], anio, mes, direccion,
            importe_c, motivo, str(usuario_id),
        ),
    ).fetchone()
    fila = dict(fila)
    return {
        "id": str(fila["id"]), "factura_uuid": fila["factura_uuid"],
        "periodo": {"anio": fila["periodo_anio"], "mes": fila["periodo_mes"]},
        "direccion": fila["direccion"], "importe": _fmt(fila["importe_centavos"]),
        "importe_centavos": int(fila["importe_centavos"]), "motivo": fila["motivo"],
        "confirmado_por": str(fila["confirmado_por"]),
        "confirmado_en": fila["confirmado_en"].isoformat(),
        "estado": fila["estado"],
    }
