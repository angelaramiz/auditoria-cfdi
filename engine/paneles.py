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


def evaluar_cambio_despues_ajuste(automatico: dict | None, ajustes: list[dict]) -> dict:
    """Compara los bloqueos automáticos actuales con los que había al ajustar a LISTO.

    Un LISTO manual no debe tapar bloqueos nuevos o distintos aparecidos después.
    Los bloqueos ya existentes al ajustar no se cuentan como nuevos.
    """
    vacio = {
        "cambio_despues_ajuste": False,
        "bloqueos_nuevos_despues_ajuste": 0,
        "bloqueos_nuevos_detalle": [],
        "aviso_cambio_ajuste": None,
    }
    vigente = next(
        (
            a for a in ajustes
            if a.get("tipo") == "resultado" and a.get("estado", "vigente") == "vigente"
        ),
        None,
    )
    if not automatico or not vigente or vigente.get("valor_nuevo") != "LISTO":
        return vacio
    snapshot = vigente.get("resultado_automatico") or {}
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except json.JSONDecodeError:
            snapshot = {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    actuales = [h for h in (automatico.get("hallazgos") or []) if h.get("gravedad") == "BLOQUEO"]
    if "bloqueos_detalle" in snapshot:
        referencias = {clave_hallazgo(h) for h in (snapshot.get("bloqueos_detalle") or [])}
        nuevos = [h for h in actuales if clave_hallazgo(h) not in referencias]
    else:
        # Ajustes anteriores sin detalle: solo podemos comparar auditoría y conteo.
        misma_auditoria = str(snapshot.get("auditoria_id") or "") == str(automatico.get("auditoria_id") or "")
        anteriores = int(snapshot.get("bloqueos") or 0)
        nuevos = [] if misma_auditoria else (actuales if len(actuales) > anteriores else [])
    if not nuevos:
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
    return {
        "cambio_despues_ajuste": True,
        "bloqueos_nuevos_despues_ajuste": len(nuevos),
        "bloqueos_nuevos_detalle": detalle,
        "aviso_cambio_ajuste": (
            f"Cambio después del ajuste: aparecieron {len(nuevos)} bloqueo(s) nuevo(s) o distinto(s)"
            + (f" ({codigos})" if codigos else "")
            + " desde que se puso LISTO manual. Revísalos; el ajuste manual no los borra."
        ),
    }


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


def estado_periodo(con, tenant_id: str, fecha: date | None) -> dict:
    """Estado verificable del cierre para la fecha de una factura.

    Devuelve estado abierto, cerrado o no_verificable. ``no_verificable`` se
    usa cuando esta base no tiene la tabla de cierres (Contabilidad vive en
    otro servicio): la pantalla debe avisarlo en vez de aparentar abierto.
    """
    if fecha is None:
        return {
            "estado": "no_verificable",
            "verificable": False,
            "anio": None,
            "mes": None,
            "mensaje": "La factura no tiene fecha; no se puede verificar aquí si el periodo está cerrado. Confirma en Contabilidad.",
        }
    anio, mes = int(fecha.year), int(fecha.month)
    existe = con.execute("SELECT to_regclass('public.cierres_contables_estado') AS tabla").fetchone()
    if not existe or not existe["tabla"]:
        return {
            "estado": "no_verificable",
            "verificable": False,
            "anio": anio,
            "mes": mes,
            "mensaje": "No se puede verificar aquí si el periodo está cerrado (Contabilidad usa otra base). Confirma el cierre en Contabilidad antes de ajustar o reprocesar.",
        }
    fila = con.execute(
        """
        SELECT estado, version_actual
          FROM cierres_contables_estado
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    if fila and fila["estado"] == "cerrado":
        return {
            "estado": "cerrado",
            "verificable": True,
            "anio": anio,
            "mes": mes,
            "version": int(fila["version_actual"] or 0),
            "mensaje": f"Periodo {mes:02d}/{anio} cerrado; reábrelo antes de ajustar o reprocesar.",
        }
    if fila:
        return {"estado": "abierto", "verificable": True, "anio": anio, "mes": mes, "mensaje": None}
    # Sin fila en esta base no se puede distinguir un periodo nunca cerrado de
    # una instalación con Contabilidad en otra base lógica: se avisa, no se
    # presenta como abierto.
    return {
        "estado": "no_verificable",
        "verificable": False,
        "anio": anio,
        "mes": mes,
        "mensaje": "No hay cierre registrado en esta base para el periodo; si Contabilidad vive en otra base, no se puede verificar aquí. Confirma en Contabilidad antes de ajustar o reprocesar.",
    }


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


def exigir_periodo_abierto(con, tenant_id: str, fecha: date | None) -> None:
    cierre = periodo_cerrado(con, tenant_id, fecha)
    if cierre:
        raise ErrorPanel(
            f"El periodo {cierre['mes']:02d}/{cierre['anio']} está cerrado (versión {cierre['version']}). "
            "Reábrelo por el procedimiento de cierre antes de hacer un ajuste o reproceso.",
            409,
            "periodo_cerrado",
        )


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


def resultado_efectivo(automatico: dict | None, ajustes: list[dict]) -> dict:
    """Mezcla el resultado automático con los ajustes vigentes por campo.

    El resultado automático nunca se borra ni se modifica: cada campo declara
    su fuente (automático o manual) para que la pantalla muestre cuál manda.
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
    cambio = evaluar_cambio_despues_ajuste(automatico, ajustes)
    return {
        "estado": estado if estado is not None else "SIN_AUDITORIA",
        "cuenta": cuenta,
        "fuente_estado": fuente_estado,
        "fuente_cuenta": fuente_cuenta,
        "vigente": "manual" if (ajuste_estado or ajuste_cuenta) else ("automatico" if automatico else "sin_auditoria"),
        "ajuste_resultado_id": str(ajuste_estado["id"]) if ajuste_estado else None,
        "ajuste_clasificacion_id": str(ajuste_cuenta["id"]) if ajuste_cuenta else None,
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
