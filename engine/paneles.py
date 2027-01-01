"""Utilidades compartidas de los paneles de monitoreo, análisis y control manual.

Los criterios fiscales no son parámetros de estos paneles: aquí solo viven
umbrales de monitoreo y la pausa administrativa del proceso automático.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg

from configuracion import Setup  # noqa: F401  (import usado por pruebas y consumidores)
import flujo


ETAPAS = flujo.ETAPAS
NOMBRES_ETAPA = {
    "recepcion": "Recepción del archivo",
    "lectura": "Lectura del CFDI",
    "g1": "G1 · Integridad",
    "g2": "G2 · Vigencia",
    "g3": "G3 · Cuadre aritmético",
    "g4": "G4 · Conciliación y complementos",
    "g5": "G5 · Categorización",
    "g6": "G6 · Pre-flight",
    "dictamen": "Dictamen de la factura",
}
ROLES_LECTURA = ("administrador", "fiscalista", "auditor", "capturista")
ROLES_CONTROL = ("administrador", "fiscalista")
UMBRALES_PERMITIDOS = {
    "umbral_etapa_minutos": (5, 1440),
    "umbral_worker_segundos": (15, 3600),
}
PARAMETROS_DEFECTO = {"umbral_etapa_minutos": 30, "umbral_worker_segundos": 120}

# Expresión SQL compartida para el estado efectivo de una factura. Usa los
# alias f (facturas), a (última auditoría), aj (ajuste de resultado vigente) y
# r (regreso a revisión vigente). La misma definición se usa en bandeja y
# agente para que no divergan (N4).
ESTADO_EFECTIVO_SQL = """(
    CASE
        WHEN r.id IS NOT NULL THEN 'EXCEPCION'
        WHEN aj.valor_nuevo = 'LISTO'
             AND aj.resultado_automatico ? 'version_factura'
             AND COALESCE(aj.resultado_automatico->>'version_factura', '') <> COALESCE(f.xml_hash, '')
            THEN 'EXCEPCION'
        WHEN aj.valor_nuevo = 'LISTO' AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente'
             AND NOT COALESCE((aj.resultado_automatico->'bloqueos_detalle') @> '[{"codigo":"VIG_ESTATUS"}]'::jsonb, false)
            THEN 'EXCEPCION'
        WHEN aj.valor_nuevo IS NULL AND a.estado = 'LISTO'
             AND lower(COALESCE(f.estatus_sat, 'vigente')) <> 'vigente'
            THEN 'EXCEPCION'
        ELSE COALESCE(aj.valor_nuevo, a.estado, 'SIN_AUDITORIA')
    END
)"""


class ErrorPanel(ValueError):
    """Error de negocio de los paneles, con estado HTTP sugerido."""

    def __init__(self, mensaje: str, status: int = 400, codigo: str = "error_panel"):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status
        self.codigo = codigo


def ahora() -> datetime:
    return datetime.now(timezone.utc)


def validar_uuid(valor: Any, que: str) -> str:
    """Valida y normaliza un UUID (acepta también la forma urn:uuid:...)."""
    if not isinstance(valor, str) or "\x00" in valor or len(valor) > 64:
        raise ErrorPanel(f"El identificador de {que} no es válido.", 422, "identificador_invalido")
    try:
        return str(UUID(valor.strip()))
    except (ValueError, AttributeError, TypeError) as error:
        raise ErrorPanel(f"El identificador de {que} no es válido.", 422, "identificador_invalido") from error


def rechazar_nulo(valor: Any, que: str) -> Any:
    """PostgreSQL no admite NUL en texto: se rechaza con 422 antes de tocar la base."""
    if isinstance(valor, str) and "\x00" in valor:
        raise ErrorPanel(f"{que} no puede contener caracteres nulos.", 422, "texto_invalido")
    return valor


_RE_NUMERO = re.compile(r"(?<![0-9.])(-?[0-9]+(?:\.[0-9]+)?)(?![0-9.])")


def normalizar_texto_hallazgo(valor: Any) -> str:
    if valor is None:
        return ""
    limpio = " ".join(str(valor).split())
    def _numero(coincidencia):
        try:
            return format(Decimal(coincidencia.group(1)).normalize(), "f")
        except Exception:  # noqa: BLE001 - si no es decimal, se deja tal cual
            return coincidencia.group(1)
    return _RE_NUMERO.sub(_numero, limpio)


def clave_hallazgo(h: dict) -> tuple[str, str, str, str, str]:
    return (
        str(h.get("gate") or "").strip(),
        str(h.get("codigo") or "").strip(),
        normalizar_texto_hallazgo(h.get("mensaje")),
        normalizar_texto_hallazgo(h.get("esperado")),
        normalizar_texto_hallazgo(h.get("encontrado")),
    )


def _estatus_vigente(valor: Any) -> bool:
    return str(valor or "vigente").strip().lower() == "vigente"


def bloqueo_vigencia_sintetico(estatus_sat: Any) -> dict | None:
    """Bloqueo VIG_ESTATUS cuando el estatus local ya no es vigente.

    Sirve para detectar una cancelación sobrevenida aunque todavía no se haya
    reprocesado la factura. No sustituye a la auditoría guardada.
    """
    if _estatus_vigente(estatus_sat):
        return None
    estatus = str(estatus_sat or "cancelada").strip()
    return {
        "gate": "G2",
        "codigo": "VIG_ESTATUS",
        "gravedad": "BLOQUEO",
        "mensaje": f"La factura está {estatus} en el SAT.",
        "esperado": "vigente",
        "encontrado": estatus,
        "causante": "proveedor",
    }


def hallazgos_con_vigencia(automatico: dict | None, estatus_sat: Any = None) -> list[dict]:
    """Hallazgos automáticos más el bloqueo de vigencia actual si aplica."""
    hallazgos = [dict(h) for h in ((automatico or {}).get("hallazgos") or [])]
    sintetico = bloqueo_vigencia_sintetico(estatus_sat)
    if sintetico is None:
        return hallazgos
    ya_esta = any(
        str(h.get("codigo") or "").strip() == "VIG_ESTATUS" and h.get("gravedad") == "BLOQUEO"
        for h in hallazgos
    )
    if not ya_esta:
        hallazgos.append(sintetico)
    return hallazgos


def evaluar_cambio_despues_ajuste(
    automatico: dict | None,
    ajustes: list[dict],
    *,
    estatus_sat: Any = None,
    version_factura: Any = None,
) -> dict:
    """Compara los bloqueos actuales con los que había al ajustar a LISTO.

    Un LISTO manual no debe tapar bloqueos nuevos o distintos aparecidos después.
    Los bloqueos ya existentes al ajustar no se cuentan como nuevos; se compara
    por cantidad para no perder bloqueos idénticos repetidos (B19).
    """
    vacio = {
        "cambio_despues_ajuste": False,
        "bloqueos_nuevos_despues_ajuste": 0,
        "bloqueos_nuevos_detalle": [],
        "aviso_cambio_ajuste": None,
        "cambio_version_factura": False,
    }
    vigente = next(
        (
            a for a in ajustes
            if a.get("tipo") == "resultado" and a.get("estado", "vigente") == "vigente"
        ),
        None,
    )
    if not vigente or vigente.get("valor_nuevo") != "LISTO":
        return vacio
    snapshot = vigente.get("resultado_automatico") or {}
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except json.JSONDecodeError:
            snapshot = {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    actuales = [
        h for h in hallazgos_con_vigencia(automatico or {"hallazgos": []}, estatus_sat)
        if h.get("gravedad") == "BLOQUEO"
    ]
    if "bloqueos_detalle" in snapshot:
        from collections import Counter

        disponibles = Counter(clave_hallazgo(h) for h in (snapshot.get("bloqueos_detalle") or []))
        nuevos: list[dict] = []
        for h in actuales:
            clave = clave_hallazgo(h)
            if disponibles[clave] > 0:
                disponibles[clave] -= 1
            else:
                nuevos.append(h)
    else:
        # Regla conservadora (B18): un ajuste viejo sin detalle no permite
        # demostrar que los bloqueos actuales ya estuvieran revisados. Cualquier
        # bloqueo vigente, aunque sea el mismo conteo, obliga a revisar de nuevo.
        nuevos = actuales
    version_cambio = (
        version_factura is not None
        and "version_factura" in snapshot
        and str(snapshot.get("version_factura") or "") != str(version_factura or "")
    )
    if not nuevos and not version_cambio:
        return vacio
    detalle = [
        {
            "gate": h.get("gate"),
            "codigo": h.get("codigo"),
            "mensaje": h.get("mensaje"),
            "esperado": h.get("esperado"),
            "encontrado": h.get("encontrado"),
        }
        for h in nuevos
    ]
    codigos = ", ".join(sorted({str(h.get("codigo") or "") for h in nuevos if h.get("codigo")}))
    if version_cambio and not nuevos:
        aviso = (
            "La factura cambió de versión después del ajuste manual. "
            "La aceptación valía para la versión anterior; la factura regresa a revisión (EXCEPCION)."
        )
    else:
        aviso = (
            f"Cambio después del ajuste: aparecieron {len(nuevos)} bloqueo(s) nuevo(s) o distinto(s)"
            + (f" ({codigos})" if codigos else "")
            + (" y cambió la versión de la factura" if version_cambio else "")
            + " desde que se puso LISTO manual. La factura regresa a revisión (EXCEPCION)."
        )
    return {
        "cambio_despues_ajuste": True,
        "bloqueos_nuevos_despues_ajuste": len(nuevos),
        "bloqueos_nuevos_detalle": detalle,
        "aviso_cambio_ajuste": aviso,
        "cambio_version_factura": version_cambio,
    }




def regreso_vigente(con, tenant_id: str, factura_id: Any) -> dict | None:
    fila = con.execute(
        "SELECT * FROM flujo_regresos_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' "
        "ORDER BY desde DESC, id DESC LIMIT 1",
        (str(tenant_id), str(factura_id)),
    ).fetchone()
    return dict(fila) if fila else None


def regresos_factura(con, tenant_id: str, factura_id: Any) -> list[dict]:
    filas = con.execute(
        "SELECT * FROM flujo_regresos_revision "
        "WHERE tenant_id = %s AND factura_id = %s "
        "ORDER BY desde DESC, id DESC LIMIT 50",
        (str(tenant_id), str(factura_id)),
    ).fetchall()
    return [dict(f) for f in filas]




def _val(row, clave: str, indice: int = 0):
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(clave)
    return row[indice]


def registrar_regreso_tras_auditoria(
    cursor,
    tenant_id: str,
    factura: dict,
    nueva_auditoria_id: Any,
    bloqueos_actuales: list[dict],
    previa_estado: str | None,
    *,
    origen_forzado: str | None = None,
    invalidar_segunda: bool = True,
) -> str | None:
    """Registra el regreso a revisión cuando un LISTO recibe un bloqueo posterior.

    Se llama después de guardar una auditoría nueva (reproceso o reimportación)
    o de actualizar el estatus SAT. No duplica regresos vigentes. En el LISTO
    manual solo cuentan los bloqueos que no estaban en la foto del ajuste.
    Devuelve el id del regreso creado o None.
    """
    factura_id = factura["id"]
    tenant = str(tenant_id)
    existente = cursor.execute(
        "SELECT id FROM flujo_regresos_revision "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' LIMIT 1",
        (tenant, str(factura_id)),
    ).fetchone()
    if existente is not None:
        return None
    ajuste = cursor.execute(
        "SELECT id, valor_nuevo, resultado_automatico FROM flujo_ajustes_manuales "
        "WHERE tenant_id = %s AND factura_id = %s AND tipo = 'resultado' AND estado = 'vigente' "
        "ORDER BY creado_en DESC, id DESC LIMIT 1",
        (tenant, str(factura_id)),
    ).fetchone()
    actuales = []
    for h in bloqueos_actuales or []:
        if h.get("gravedad") not in (None, "BLOQUEO"):
            continue
        actuales.append({
            "gate": h.get("gate"),
            "codigo": h.get("codigo"),
            "gravedad": "BLOQUEO",
            "mensaje": h.get("mensaje"),
            "esperado": h.get("esperado"),
            "encontrado": h.get("encontrado"),
        })
    creado: str | None = None
    if ajuste is not None:
        ajuste_id = _val(ajuste, "id", 0)
        valor_nuevo = _val(ajuste, "valor_nuevo", 1)
        if valor_nuevo == "LISTO":
            cambio = evaluar_cambio_despues_ajuste(
                {"auditoria_id": str(nueva_auditoria_id), "hallazgos": actuales},
                [{
                    "id": ajuste_id,
                    "tipo": "resultado",
                    "estado": "vigente",
                    "valor_nuevo": "LISTO",
                    "resultado_automatico": _val(ajuste, "resultado_automatico", 2),
                }],
                version_factura=factura.get("xml_hash"),
            )
            if cambio.get("cambio_despues_ajuste"):
                fila = cursor.execute(
                    """
                    INSERT INTO flujo_regresos_revision (
                        tenant_id, factura_id, factura_uuid, origen, ajuste_id, auditoria_id,
                        estado_anterior, bloqueos_detalle, desde, estado
                    ) VALUES (%s, %s, %s, 'manual', %s, %s, 'LISTO', %s::jsonb, now(), 'vigente')
                    RETURNING id
                    """,
                    (
                        tenant,
                        str(factura_id),
                        str(factura["uuid_cfdi"]),
                        str(ajuste_id),
                        str(nueva_auditoria_id) if nueva_auditoria_id else None,
                        json.dumps(cambio.get("bloqueos_nuevos_detalle") or [], ensure_ascii=False),
                    ),
                ).fetchone()
                creado = str(_val(fila, "id", 0))
    elif previa_estado == "LISTO" and actuales:
        fila = cursor.execute(
            """
            INSERT INTO flujo_regresos_revision (
                tenant_id, factura_id, factura_uuid, origen, auditoria_id,
                estado_anterior, bloqueos_detalle, desde, estado
            ) VALUES (%s, %s, %s, 'automatico', %s, 'LISTO', %s::jsonb, now(), 'vigente')
            RETURNING id
            """,
            (
                tenant,
                str(factura_id),
                str(factura["uuid_cfdi"]),
                str(nueva_auditoria_id) if nueva_auditoria_id else None,
                json.dumps([
                    {
                        "gate": h.get("gate"),
                        "codigo": h.get("codigo"),
                        "mensaje": h.get("mensaje"),
                        "esperado": h.get("esperado"),
                        "encontrado": h.get("encontrado"),
                    }
                    for h in actuales
                ], ensure_ascii=False),
            ),
        ).fetchone()
        creado = str(_val(fila, "id", 0))
    if creado and invalidar_segunda:
        try:
            from segunda_revision import invalidar_segunda_revision

            invalidar_segunda_revision(
                cursor,
                tenant,
                factura_id,
                "La factura regresó a revisión por un bloqueo posterior al LISTO",
            )
        except Exception:  # noqa: BLE001 - la regla de regreso no debe romperse por la tabla auxiliar
            pass
    return creado


def iso(valor: Any) -> str | None:
    if valor is None:
        return None
    return valor.isoformat() if hasattr(valor, "isoformat") else str(valor)


def texto(valor: Any) -> str | None:
    return None if valor is None else str(valor)


def _como_fecha_hora(valor: Any) -> datetime | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)
    try:
        fecha = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    return fecha if fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)


def parametros_panel(con, tenant_id: str, *, crear: bool = False) -> dict:
    fila = con.execute(
        "SELECT umbral_etapa_minutos, umbral_worker_segundos, actualizado_en "
        "FROM parametros_panel WHERE tenant_id = %s",
        (str(tenant_id),),
    ).fetchone()
    if fila:
        return {
            "umbral_etapa_minutos": int(fila["umbral_etapa_minutos"]),
            "umbral_worker_segundos": int(fila["umbral_worker_segundos"]),
            "actualizado_en": iso(fila["actualizado_en"]),
        }
    if crear:
        con.execute(
            "INSERT INTO parametros_panel (tenant_id, actualizado_en) VALUES (%s, now()) "
            "ON CONFLICT (tenant_id) DO NOTHING",
            (str(tenant_id),),
        )
    return {**PARAMETROS_DEFECTO, "actualizado_en": None}


def periodo_valido(anio: Any = None, mes: Any = None) -> tuple[int, int] | None:
    """Devuelve (anio, mes) o None si no se filtró; rechaza filtros a medias."""
    if anio is None and mes is None:
        return None
    if anio is None or mes is None:
        raise ErrorPanel("Indica año y mes juntos para filtrar por periodo.", 400, "periodo_incompleto")
    if isinstance(anio, bool) or isinstance(mes, bool):
        raise ErrorPanel("El periodo no es válido.", 400, "periodo_invalido")
    try:
        anio_int, mes_int = int(anio), int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorPanel("El periodo no es válido.", 400, "periodo_invalido") from error
    if not (2000 <= anio_int <= 2100 and 1 <= mes_int <= 12):
        raise ErrorPanel("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.", 400, "periodo_invalido")
    return anio_int, mes_int


def limites_periodo(anio: int, mes: int) -> tuple[date, date]:
    inicio = date(anio, mes, 1)
    fin_exclusivo = date(anio + 1, 1, 1) if mes == 12 else date(anio, mes + 1, 1)
    return inicio, fin_exclusivo


def estado_periodo(con, tenant_id: str, fecha: date | None, *, timeout: float | None = None) -> dict:
    """Estado verificable del cierre para la fecha de una factura.

    En bases separadas consulta a Contabilidad por el puente. Si hay conexión
    configurada y no responde, devuelve no_verificable bloqueante: no se
    permite ajustar ni reprocesar a ciegas (ver puente_cierre).
    """
    import puente_cierre

    if timeout is None:
        return puente_cierre.estado_periodo(con, tenant_id, fecha)
    return puente_cierre.estado_periodo(con, tenant_id, fecha, timeout=timeout)


def periodo_cerrado(con, tenant_id: str, fecha: date | None) -> dict | None:
    """Devuelve el cierre si está cerrado en esta base; None si no o si no se puede verificar."""
    estado = estado_periodo(con, tenant_id, fecha)
    if estado.get("estado") != "cerrado":
        return None
    return {
        "anio": estado["anio"],
        "mes": estado["mes"],
        "version": estado["version"],
    }


def exigir_periodo_abierto(con, tenant_id: str, fecha: date | None, *, timeout: float | None = None) -> None:
    if fecha is not None:
        import puente_cierre

        # Primero el candado compartido: si hay una constancia en curso espera a
        # que termine; después vuelve a comprobar estado y constancia bajo el lock.
        puente_cierre.bloquear_cambio_periodo(con, tenant_id, fecha.year, fecha.month)
    estado = estado_periodo(con, tenant_id, fecha, timeout=timeout)
    if estado.get("estado") == "cerrado":
        cierre = {
            "anio": estado["anio"],
            "mes": estado["mes"],
            "version": estado.get("version"),
        }
        raise ErrorPanel(
            f"El periodo {cierre['mes']:02d}/{cierre['anio']} está cerrado (versión {cierre['version']}). "
            "Reábrelo por el procedimiento de cierre antes de hacer un ajuste o reproceso.",
            409,
            "periodo_cerrado",
        )
    if estado.get("estado") == "no_verificable" and estado.get("bloquea"):
        raise ErrorPanel(
            estado.get("mensaje")
            or "No se pudo verificar si el periodo está cerrado en Contabilidad; no se permite ajustar ni reprocesar hasta confirmarlo.",
            409,
            "cierre_no_verificable",
        )
    try:
        import puente_cierre

        puente_cierre.exigir_sin_constancia(con, tenant_id, fecha)
    except ErrorPanel:
        raise


def usuario_publico(con, usuario_id: Any) -> dict:
    if not usuario_id:
        return {"id": None, "email": None, "nombre": None}
    fila = con.execute(
        "SELECT id, email, nombre FROM usuarios WHERE id = %s", (str(usuario_id),)
    ).fetchone()
    if not fila:
        return {"id": str(usuario_id), "email": None, "nombre": None}
    return {"id": str(fila["id"]), "email": fila["email"], "nombre": fila["nombre"]}


def latido_worker(con, servicio: str = "auditoria") -> dict:
    fila = con.execute(
        "SELECT servicio, latido, actualizado_en FROM flujo_worker_latido WHERE servicio = %s",
        (servicio,),
    ).fetchone()
    if fila:
        return {
            "servicio": fila["servicio"],
            "latido": _como_fecha_hora(fila["latido"]),
            "origen": "tabla",
        }
    try:
        from worker import estado_worker

        estado = estado_worker()
        latido = _como_fecha_hora(estado.get("ultimo_latido"))
        if latido:
            return {"servicio": servicio, "latido": latido, "origen": "hilo"}
    except Exception:  # noqa: BLE001
        pass
    return {"servicio": servicio, "latido": None, "origen": None}


def registrar_latido(dsn: str, servicio: str | None = None, cuando: datetime | None = None) -> None:
    """Guarda el latido del worker; se llama desde el bucle y las pruebas."""
    from servicio import servicio_actual

    nombre = servicio or servicio_actual()
    momento = cuando or ahora()
    with psycopg.connect(dsn) as con:
        con.execute(
            """
            INSERT INTO flujo_worker_latido (servicio, latido, actualizado_en)
            VALUES (%s, %s, now())
            ON CONFLICT (servicio) DO UPDATE SET
                latido = EXCLUDED.latido,
                actualizado_en = now()
            """,
            (nombre, momento),
        )


def auditoria_automatica(con, tenant_id: str, factura_id: Any) -> dict | None:
    fila = con.execute(
        """
        WITH ultima AS (
            SELECT a.id, a.estado, a.cuenta, a.ejecutada_en
              FROM auditorias a
             WHERE a.tenant_id = %s AND a.factura_id = %s
             ORDER BY a.ejecutada_en DESC, a.id DESC
             LIMIT 1
        ),
        conteos AS (
            SELECT h.auditoria_id,
                   count(*) FILTER (WHERE h.gravedad = 'BLOQUEO') AS bloqueos,
                   count(*) FILTER (WHERE h.gravedad = 'ALERTA') AS alertas,
                   count(*) AS total_hallazgos
              FROM hallazgos h
              JOIN ultima u ON u.id = h.auditoria_id
             WHERE h.tenant_id = %s
             GROUP BY h.auditoria_id
        )
        SELECT u.id AS auditoria_id, u.estado, u.cuenta, u.ejecutada_en,
               COALESCE(c.bloqueos, 0) AS bloqueos,
               COALESCE(c.alertas, 0) AS alertas,
               COALESCE(c.total_hallazgos, 0) AS total_hallazgos
          FROM ultima u LEFT JOIN conteos c ON c.auditoria_id = u.id
        """,
        (str(tenant_id), str(factura_id), str(tenant_id)),
    ).fetchone()
    if not fila:
        return None
    hallazgos = con.execute(
        """
        SELECT id, gate, codigo, gravedad, mensaje, esperado, encontrado, causante, accion,
               estado, nota, actualizado_en
          FROM hallazgos
         WHERE tenant_id = %s AND auditoria_id = %s
         ORDER BY id
        """,
        (str(tenant_id), str(fila["auditoria_id"])),
    ).fetchall()
    return {
        "auditoria_id": str(fila["auditoria_id"]),
        "estado": fila["estado"],
        "cuenta": fila["cuenta"],
        "ejecutada_en": iso(fila["ejecutada_en"]),
        "bloqueos": int(fila["bloqueos"] or 0),
        "alertas": int(fila["alertas"] or 0),
        "total_hallazgos": int(fila["total_hallazgos"] or 0),
        "hallazgos": [
            {
                "id": h["id"],
                "gate": h["gate"],
                "codigo": h["codigo"],
                "gravedad": h["gravedad"],
                "mensaje": h["mensaje"],
                "esperado": h["esperado"],
                "encontrado": h["encontrado"],
                "causante": h["causante"],
                "accion": h["accion"],
                "estado": h["estado"],
                "nota": h["nota"],
                "actualizado_en": iso(h["actualizado_en"]),
            }
            for h in hallazgos
        ],
    }


def _valor_automatico(automatico: dict | None, campo: str) -> str | None:
    if not automatico:
        return None
    if campo == "estado":
        return automatico.get("estado")
    if campo == "cuenta":
        return automatico.get("cuenta")
    return None


def regreso_publico(regreso: dict | None) -> dict | None:
    if not regreso:
        return None
    detalle = regreso.get("bloqueos_detalle") or []
    if isinstance(detalle, str):
        try:
            detalle = json.loads(detalle)
        except json.JSONDecodeError:
            detalle = []
    if not isinstance(detalle, list):
        detalle = []
    codigos = ", ".join(sorted({str(h.get("codigo") or "") for h in detalle if isinstance(h, dict) and h.get("codigo")}))
    desde = iso(regreso.get("desde"))
    origen = regreso.get("origen") or "automatico"
    if detalle:
        aviso = (
            f"Regresó a revisión (EXCEPCION) el {desde or 'momento'} por "
            f"{len(detalle)} bloqueo(s)"
            + (f": {codigos}" if codigos else "")
            + ". Un rol autorizado puede volver a marcarla LISTO con motivo."
        )
    elif origen == "manual":
        aviso = (
            f"La factura cambió de versión del XML después del ajuste manual y regresó a revisión "
            f"(EXCEPCION) el {desde or 'momento'}. La aceptación valía para la versión anterior; "
            "un rol autorizado puede revisarla y volver a marcarla LISTO con motivo."
        )
    else:
        aviso = (
            f"Regresó a revisión (EXCEPCION) el {desde or 'momento'}. "
            "Un rol autorizado puede volver a marcarla LISTO con motivo."
        )
    return {
        "id": str(regreso["id"]) if regreso.get("id") else None,
        "origen": origen,
        "desde": desde,
        "estado_anterior": regreso.get("estado_anterior") or "LISTO",
        "bloqueos_detalle": detalle,
        "auditoria_id": str(regreso["auditoria_id"]) if regreso.get("auditoria_id") else None,
        "ajuste_id": str(regreso["ajuste_id"]) if regreso.get("ajuste_id") else None,
        "aviso": aviso,
    }


def resultado_efectivo(
    automatico: dict | None,
    ajustes: list[dict],
    *,
    estatus_sat: Any = None,
    regreso: dict | None = None,
    sat_desde: Any = None,
    version_factura: Any = None,
) -> dict:
    """Mezcla el resultado automático con los ajustes vigentes por campo.

    El resultado automático nunca se borra ni se modifica: cada campo declara
    su fuente (automático o manual) para que la pantalla muestre cuál manda.
    Todo LISTO que después tenga un bloqueo regresa a EXCEPCION hasta que un
    rol autorizado lo revise y lo vuelva a marcar LISTO con motivo.
    """
    vigentes = {a["tipo"]: a for a in ajustes if a.get("estado") == "vigente"}
    estado = _valor_automatico(automatico, "estado")
    cuenta = _valor_automatico(automatico, "cuenta")
    fuente_estado = "automatico" if automatico else "sin_auditoria"
    fuente_cuenta = "automatico" if automatico else "sin_auditoria"
    ajuste_estado = vigentes.get("resultado")
    ajuste_cuenta = vigentes.get("clasificacion")
    if ajuste_estado:
        estado = ajuste_estado["valor_nuevo"]
        fuente_estado = "manual"
    if ajuste_cuenta:
        cuenta = ajuste_cuenta["valor_nuevo"]
        fuente_cuenta = "manual"
    cambio = evaluar_cambio_despues_ajuste(
        automatico, ajustes, estatus_sat=estatus_sat, version_factura=version_factura
    )
    regreso_activo = regreso if regreso and regreso.get("estado", "vigente") == "vigente" else None
    regreso_obj = regreso_publico(regreso_activo) if regreso_activo else None
    if regreso_activo:
        estado = "EXCEPCION"
        fuente_estado = "revision"
    elif cambio.get("cambio_despues_ajuste") and ajuste_estado and ajuste_estado.get("valor_nuevo") == "LISTO":
        # LISTO manual con bloqueo nuevo detectado al vuelo (p. ej. estatus SAT
        # cambiado directamente en la base antes de materializar el regreso).
        estado = "EXCEPCION"
        fuente_estado = "revision"
        regreso_obj = regreso_publico({
            "origen": "manual",
            "desde": sat_desde or (automatico or {}).get("ejecutada_en") or ahora().isoformat(),
            "estado_anterior": "LISTO",
            "bloqueos_detalle": cambio.get("bloqueos_nuevos_detalle") or [],
            "auditoria_id": (automatico or {}).get("auditoria_id"),
            "ajuste_id": ajuste_estado.get("id"),
        })
    elif (
        not ajuste_estado
        and estado == "LISTO"
        and not _estatus_vigente(estatus_sat)
    ):
        sintetico = bloqueo_vigencia_sintetico(estatus_sat)
        estado = "EXCEPCION"
        fuente_estado = "revision"
        regreso_obj = regreso_publico({
            "origen": "automatico",
            "desde": sat_desde or (automatico or {}).get("ejecutada_en") or ahora().isoformat(),
            "estado_anterior": "LISTO",
            "bloqueos_detalle": [sintetico] if sintetico else [],
            "auditoria_id": (automatico or {}).get("auditoria_id"),
        })
    return {
        "estado": estado if estado is not None else "SIN_AUDITORIA",
        "cuenta": cuenta,
        "fuente_estado": fuente_estado,
        "fuente_cuenta": fuente_cuenta,
        "vigente": "manual" if (ajuste_estado or ajuste_cuenta) else ("automatico" if automatico else "sin_auditoria"),
        "ajuste_resultado_id": str(ajuste_estado["id"]) if ajuste_estado else None,
        "ajuste_clasificacion_id": str(ajuste_cuenta["id"]) if ajuste_cuenta else None,
        "regreso_revision": regreso_obj,
        **cambio,
    }


def ajustes_vigentes(con, tenant_id: str, factura_id: Any) -> list[dict]:
    filas = con.execute(
        "SELECT * FROM flujo_ajustes_manuales "
        "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente' ORDER BY creado_en DESC",
        (str(tenant_id), str(factura_id)),
    ).fetchall()
    return [dict(f) for f in filas]


def ajuste_publico(fila: dict, usuario: dict | None = None) -> dict:
    return {
        "id": str(fila["id"]),
        "factura_uuid": fila["factura_uuid"],
        "tipo": fila["tipo"],
        "campo": fila["campo"],
        "valor_anterior": fila["valor_anterior"],
        "valor_nuevo": fila["valor_nuevo"],
        "motivo": fila["motivo"],
        "estado": fila["estado"],
        "reemplaza_id": str(fila["reemplaza_id"]) if fila.get("reemplaza_id") else None,
        "resultado_automatico": fila.get("resultado_automatico") or {},
        "creado_por": usuario or {"id": str(fila["creado_por"]) if fila.get("creado_por") else None, "email": None, "nombre": None},
        "creado_en": iso(fila.get("creado_en")),
        "anulado_por": str(fila["anulado_por"]) if fila.get("anulado_por") else None,
        "anulado_en": iso(fila.get("anulado_en")),
        "motivo_anulacion": fila.get("motivo_anulacion"),
    }
