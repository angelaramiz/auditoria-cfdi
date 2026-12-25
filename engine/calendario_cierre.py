"""Calendario de cierre y ventana de la segunda revisión (decisión de Angel).

La fecha prevista de cierre se guarda por empresa y mes. La segunda revisión
empieza un número configurable de días hábiles antes (5 por omisión); los días
hábiles se cuentan de lunes a viernes en la zona horaria de México. Todo cambio
de fecha o de días queda en el historial con quién, cuándo, valor anterior,
valor nuevo y motivo.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

ZONA_MEXICO = ZoneInfo("America/Mexico_City")
DIAS_HABILES_DEFECTO = 5
DIAS_HABILES_MIN = 1
DIAS_HABILES_MAX = 30


class ErrorCalendario(ValueError):
    """Error de negocio del calendario de cierre."""

    def __init__(self, mensaje: str, status: int = 400, codigo: str = "calendario_invalido"):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status
        self.codigo = codigo


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def hoy_mexico(ahora: datetime | None = None) -> date:
    momento = ahora or ahora_utc()
    if isinstance(momento, date) and not isinstance(momento, datetime):
        return momento
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(ZONA_MEXICO).date()


def ultimo_dia(anio: int, mes: int) -> date:
    if mes == 12:
        return date(anio, 12, 31)
    return date(anio, mes + 1, 1) - timedelta(days=1)


def es_habil(dia: date) -> bool:
    return dia.weekday() < 5


def restar_dias_habiles(fecha: date, dias: int) -> date:
    """Devuelve la fecha resultante de restar ``dias`` días hábiles.

    No cuenta sábados ni domingos. El día de cierre no se cuenta: si el cierre
    es lunes y se restan 5, el inicio es el lunes de la semana anterior.
    """
    restantes = int(dias)
    actual = fecha
    while restantes > 0:
        actual -= timedelta(days=1)
        if es_habil(actual):
            restantes -= 1
    return actual


def _validar_periodo(anio: Any, mes: Any) -> tuple[int, int]:
    if isinstance(anio, bool) or isinstance(mes, bool):
        raise ErrorCalendario("El periodo no es válido.", 400, "periodo_invalido")
    try:
        a, m = int(anio), int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorCalendario("El periodo no es válido.", 400, "periodo_invalido") from error
    if not (2000 <= a <= 2100 and 1 <= m <= 12):
        raise ErrorCalendario("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.", 400, "periodo_invalido")
    return a, m


def parametros(con, tenant_id: str) -> dict[str, Any]:
    fila = con.execute(
        "SELECT dias_habiles_segunda_revision, actualizado_por, actualizado_en "
        "FROM flujo_cierre_parametros WHERE tenant_id = %s",
        (str(tenant_id),),
    ).fetchone()
    if not fila:
        return {
            "dias_habiles": DIAS_HABILES_DEFECTO,
            "origen": "por_omision",
            "actualizado_por": None,
            "actualizado_en": None,
        }
    return {
        "dias_habiles": int(fila["dias_habiles_segunda_revision"]),
        "origen": "configurado",
        "actualizado_por": str(fila["actualizado_por"]) if fila.get("actualizado_por") else None,
        "actualizado_en": fila["actualizado_en"].isoformat() if fila.get("actualizado_en") else None,
    }


def fecha_prevista_configurada(con, tenant_id: str, anio: int, mes: int) -> dict[str, Any] | None:
    fila = con.execute(
        "SELECT fecha_prevista, motivo, actualizado_por, actualizado_en "
        "FROM flujo_cierre_fechas WHERE tenant_id = %s AND anio = %s AND mes = %s",
        (str(tenant_id), int(anio), int(mes)),
    ).fetchone()
    if not fila:
        return None
    return {
        "fecha_prevista": fila["fecha_prevista"],
        "motivo": fila.get("motivo"),
        "actualizado_por": str(fila["actualizado_por"]) if fila.get("actualizado_por") else None,
        "actualizado_en": fila["actualizado_en"].isoformat() if fila.get("actualizado_en") else None,
    }


def calendario(con, tenant_id: str, anio: Any, mes: Any, *, hoy: date | None = None) -> dict[str, Any]:
    a, m = _validar_periodo(anio, mes)
    params = parametros(con, tenant_id)
    configurada = fecha_prevista_configurada(con, tenant_id, a, m)
    fecha = configurada["fecha_prevista"] if configurada else ultimo_dia(a, m)
    inicio = restar_dias_habiles(fecha, params["dias_habiles"])
    dia_hoy = hoy or hoy_mexico()
    return {
        "periodo": {"anio": a, "mes": m},
        "fecha_prevista": fecha.isoformat(),
        "origen_fecha": "configurada" if configurada else "por_omision",
        "actualizado_por": configurada.get("actualizado_por") if configurada else None,
        "actualizado_en": configurada.get("actualizado_en") if configurada else None,
        "motivo": configurada.get("motivo") if configurada else None,
        "dias_habiles": params["dias_habiles"],
        "dias_habiles_origen": params["origen"],
        "inicio_segunda_revision": inicio.isoformat(),
        "hoy": dia_hoy.isoformat(),
        "zona_horaria": "America/Mexico_City",
        "dias_restantes": (fecha - dia_hoy).days,
        "segunda_revision_iniciada": dia_hoy >= inicio,
        "cierre_vencido": dia_hoy > fecha,
    }


def historial(con, tenant_id: str, anio: int | None = None, mes: int | None = None, limite: int = 50) -> list[dict[str, Any]]:
    condiciones = ["tenant_id = %s"]
    valores: list[Any] = [str(tenant_id)]
    if anio is not None:
        condiciones.append("(anio = %s OR anio IS NULL)")
        valores.append(int(anio))
    if mes is not None:
        condiciones.append("(mes = %s OR mes IS NULL)")
        valores.append(int(mes))
    filas = con.execute(
        "SELECT id, anio, mes, campo, valor_anterior, valor_nuevo, motivo, usuario_id, usuario_email, creado_en "
        "FROM flujo_cierre_calendario_historial WHERE " + " AND ".join(condiciones) +
        " ORDER BY creado_en DESC, id DESC LIMIT %s",
        (*valores, int(limite)),
    ).fetchall()
    return [
        {
            "id": str(f["id"]),
            "anio": f["anio"],
            "mes": f["mes"],
            "campo": f["campo"],
            "valor_anterior": f["valor_anterior"],
            "valor_nuevo": f["valor_nuevo"],
            "motivo": f["motivo"],
            "usuario_id": str(f["usuario_id"]) if f.get("usuario_id") else None,
            "usuario_email": f.get("usuario_email"),
            "creado_en": f["creado_en"].isoformat() if f.get("creado_en") else None,
        }
        for f in filas
    ]


def actualizar(
    con,
    tenant_id: str,
    usuario_id: Any,
    anio: Any,
    mes: Any,
    *,
    fecha_prevista: Any = None,
    dias_habiles: Any = None,
    motivo: str = "",
) -> dict[str, Any]:
    a, m = _validar_periodo(anio, mes)
    limpio = str(motivo or "").strip()
    if len(limpio) < 5:
        raise ErrorCalendario("Escribe un motivo de al menos 5 caracteres para cambiar el calendario de cierre.", 400, "motivo_requerido")
    if fecha_prevista is None and dias_habiles is None:
        raise ErrorCalendario("Indica la fecha prevista, los días hábiles o ambos.", 400, "sin_cambio_calendario")

    usuario = con.execute(
        "SELECT id, email, nombre FROM usuarios WHERE id = %s", (str(usuario_id),)
    ).fetchone() if usuario_id else None
    email = usuario["email"] if usuario else None
    actual = calendario(con, tenant_id, a, m)

    if dias_habiles is not None:
        if isinstance(dias_habiles, bool):
            raise ErrorCalendario("Los días hábiles deben ser un número entero.", 400, "dias_habiles_invalidos")
        try:
            dias = int(dias_habiles)
        except (TypeError, ValueError) as error:
            raise ErrorCalendario("Los días hábiles deben ser un número entero.", 400, "dias_habiles_invalidos") from error
        if not (DIAS_HABILES_MIN <= dias <= DIAS_HABILES_MAX):
            raise ErrorCalendario(
                f"Los días hábiles deben estar entre {DIAS_HABILES_MIN} y {DIAS_HABILES_MAX}.",
                400,
                "dias_habiles_invalidos",
            )
        if dias != int(actual["dias_habiles"]):
            con.execute(
                """
                INSERT INTO flujo_cierre_parametros
                    (tenant_id, dias_habiles_segunda_revision, actualizado_por, actualizado_en)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (tenant_id) DO UPDATE SET
                    dias_habiles_segunda_revision = EXCLUDED.dias_habiles_segunda_revision,
                    actualizado_por = EXCLUDED.actualizado_por,
                    actualizado_en = now()
                """,
                (str(tenant_id), dias, str(usuario_id) if usuario_id else None),
            )
            con.execute(
                """
                INSERT INTO flujo_cierre_calendario_historial
                    (tenant_id, anio, mes, campo, valor_anterior, valor_nuevo, motivo,
                     usuario_id, usuario_email)
                VALUES (%s, NULL, NULL, 'dias_habiles', %s, %s, %s, %s, %s)
                """,
                (str(tenant_id), str(actual["dias_habiles"]), str(dias), limpio,
                 str(usuario_id) if usuario_id else None, email),
            )

    if fecha_prevista is not None:
        if isinstance(fecha_prevista, datetime):
            fecha_nueva = fecha_prevista.date()
        elif isinstance(fecha_prevista, date):
            fecha_nueva = fecha_prevista
        else:
            texto = str(fecha_prevista).strip()
            try:
                fecha_nueva = date.fromisoformat(texto)
            except ValueError as error:
                raise ErrorCalendario("La fecha prevista debe tener formato AAAA-MM-DD.", 400, "fecha_invalida") from error
        if not (date(2000, 1, 1) <= fecha_nueva <= date(2100, 12, 31)):
            raise ErrorCalendario("La fecha prevista está fuera de rango.", 400, "fecha_invalida")
        if fecha_nueva.isoformat() != actual["fecha_prevista"] or actual["origen_fecha"] == "por_omision":
            con.execute(
                """
                INSERT INTO flujo_cierre_fechas
                    (tenant_id, anio, mes, fecha_prevista, motivo, actualizado_por, actualizado_en)
                VALUES (%s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET
                    fecha_prevista = EXCLUDED.fecha_prevista,
                    motivo = EXCLUDED.motivo,
                    actualizado_por = EXCLUDED.actualizado_por,
                    actualizado_en = now()
                """,
                (str(tenant_id), a, m, fecha_nueva, limpio,
                 str(usuario_id) if usuario_id else None),
            )
            if fecha_nueva.isoformat() != actual["fecha_prevista"]:
                con.execute(
                    """
                    INSERT INTO flujo_cierre_calendario_historial
                        (tenant_id, anio, mes, campo, valor_anterior, valor_nuevo, motivo,
                         usuario_id, usuario_email)
                    VALUES (%s, %s, %s, 'fecha_prevista', %s, %s, %s, %s, %s)
                    """,
                    (str(tenant_id), a, m, actual["fecha_prevista"], fecha_nueva.isoformat(),
                     limpio, str(usuario_id) if usuario_id else None, email),
                )

    resultado = calendario(con, tenant_id, a, m)
    resultado["historial"] = historial(con, tenant_id, a, m)
    return resultado


def exigir_ventana_iniciada(con, tenant_id: str, anio: int, mes: int, *, hoy: date | None = None) -> dict[str, Any]:
    cal = calendario(con, tenant_id, anio, mes, hoy=hoy)
    if not cal["segunda_revision_iniciada"]:
        raise ErrorCalendario(
            f"La segunda revisión de {int(mes):02d}/{int(anio)} empieza el {cal['inicio_segunda_revision']} "
            f"({cal['dias_habiles']} días hábiles antes del cierre previsto {cal['fecha_prevista']}).",
            409,
            "segunda_revision_no_iniciada",
        )
    return cal
