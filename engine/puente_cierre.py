"""Cierre entre servicios: estado del periodo, constancias y avisos.

Dos bases separadas:
- Contabilidad no confía en una copia local del LISTO: al cerrar pide a
  Auditoría una constancia viva de que todas las facturas del mes tienen su
  segunda revisión. Si Auditoría no responde o la constancia está vencida, no
  se cierra.
- Auditoría consulta a Contabilidad si el mes está cerrado antes de permitir
  LISTO manual, deshacer o reprocesar. Si hay conexión configurada y
  Contabilidad no responde, bloquea (no supone abierto). Contabilidad además
  avisa al cerrar y al reabrir para que el aviso quede aunque Auditoría no
  tenga conexión inversa.
- Mientras hay una constancia vigente, Auditoría rechaza cambios en ese mes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import puente
from boveda import descifrar_secreto
from paneles import ErrorPanel

TTL_CONSTANCIA_SEGUNDOS = 300
EDAD_MAXIMA_ESTADO_SEGUNDOS = 60


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _tabla_existe(con, nombre: str) -> bool:
    try:
        fila = con.execute("SELECT to_regclass(%s) AS tabla", (f"public.{nombre}",)).fetchone()
    except Exception:  # noqa: BLE001
        return False
    if not fila:
        return False
    valor = fila["tabla"] if isinstance(fila, dict) else fila[0]
    return bool(valor)


def _config_remota(con, tenant_id: str, servicio_remoto: str) -> tuple[str, str] | None:
    if not _tabla_existe(con, "puente_conexiones"):
        return None
    fila = con.execute(
        "SELECT url, token_cifrado, activo FROM puente_conexiones WHERE servicio_remoto = %s",
        (servicio_remoto,),
    ).fetchone()
    if not fila:
        return None
    if isinstance(fila, dict):
        url, token_cifrado, activo = fila["url"], fila["token_cifrado"], fila["activo"]
    else:
        url, token_cifrado, activo = fila[0], fila[1], fila[2]
    if not activo:
        return None
    try:
        token = descifrar_secreto(token_cifrado)
    except Exception as error:  # noqa: BLE001
        raise ErrorPanel(
            "No se pudo leer el token de enlace guardado; vuelve a configurar la conexión.",
            409,
            "puente_token_invalido",
        ) from error
    return str(url), token


def _estado_local(con, tenant_id: str, anio: int, mes: int) -> dict | None:
    if not _tabla_existe(con, "cierres_contables_estado"):
        return None
    fila = con.execute(
        "SELECT estado, version_actual FROM cierres_contables_estado "
        "WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s",
        (str(tenant_id), int(anio), int(mes)),
    ).fetchone()
    if not fila:
        return None
    if isinstance(fila, dict):
        estado, version = fila["estado"], fila["version_actual"]
    else:
        estado, version = fila[0], fila[1]
    version = int(version or 0)
    if estado == "cerrado":
        return {
            "estado": "cerrado",
            "verificable": True,
            "bloquea": False,
            "origen": "base_local",
            "anio": int(anio),
            "mes": int(mes),
            "version": version,
            "mensaje": (
                f"Periodo {int(mes):02d}/{int(anio)} cerrado en Contabilidad; "
                "reábrelo antes de ajustar o reprocesar."
            ),
        }
    return {
        "estado": "abierto",
        "verificable": True,
        "bloquea": False,
        "origen": "base_local",
        "anio": int(anio),
        "mes": int(mes),
        "version": version,
        "mensaje": None,
    }


def _aviso_local(con, tenant_id: str, anio: int, mes: int) -> dict | None:
    if not _tabla_existe(con, "flujo_cierre_contabilidad_aviso"):
        return None
    fila = con.execute(
        "SELECT estado, version, actualizado_en FROM flujo_cierre_contabilidad_aviso "
        "WHERE tenant_id = %s AND anio = %s AND mes = %s",
        (str(tenant_id), int(anio), int(mes)),
    ).fetchone()
    if not fila:
        return None
    if isinstance(fila, dict):
        return dict(fila)
    return {"estado": fila[0], "version": fila[1], "actualizado_en": fila[2]}


def _aviso_cerrado(base: dict[str, Any], aviso: dict[str, Any] | None) -> dict[str, Any] | None:
    """Si el último aviso local dice cerrado, se usa cuando Contabilidad no contesta."""
    if not aviso or aviso.get("estado") != "cerrado":
        return None
    version = int(aviso.get("version") or 0)
    return {
        **base,
        "estado": "cerrado",
        "verificable": True,
        "bloquea": False,
        "origen": "aviso_contabilidad",
        "version": version,
        "mensaje": (
            f"Periodo {int(base['mes']):02d}/{int(base['anio'])} cerrado en Contabilidad (versión {version}); "
            "reábrelo antes de ajustar o reprocesar."
        ),
    }


def _sincronizar_aviso_abierto(con, tenant_id: str, anio: int, mes: int, version: Any = None) -> None:
    """Corrige un aviso local 'cerrado' atrasado cuando el periodo ya está abierto.

    Es el reintento de la reapertura del lado de Auditoría: si Contabilidad
    confirma que el periodo está abierto (o el estado local lo dice), el aviso
    local deja de mentir y los complementos siguientes ya no se omiten.
    """
    if not _tabla_existe(con, "flujo_cierre_contabilidad_aviso"):
        return
    try:
        con.execute(
            "UPDATE flujo_cierre_contabilidad_aviso "
            "   SET estado = 'abierto', version = COALESCE(%s, version), actualizado_en = now() "
            " WHERE tenant_id = %s AND anio = %s AND mes = %s AND estado <> 'abierto'",
            (version, str(tenant_id), int(anio), int(mes)),
        )
    except Exception:  # noqa: BLE001 - la lectura no debe fallar por no poder corregir el aviso
        pass


def _pendientes_cierre_detalle(con, tenant_id: str, anio: int, mes: int) -> list[dict] | None:
    """Lista de pendientes del periodo con factura y motivo visible.

    Devuelve ``None`` si falta la tabla 050b: el cierre debe negarse en vez de
    suponer que no hay pendientes.
    """
    if not _tabla_existe(con, "flujo_pendientes_cierre"):
        return None
    filas = con.execute(
        "SELECT factura_uuid, motivo, intentos, ultimo_error FROM flujo_pendientes_cierre "
        " WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s AND estado = 'pendiente' "
        " ORDER BY creado_en, id",
        (str(tenant_id), int(anio), int(mes)),
    ).fetchall()
    pausado = False
    if _tabla_existe(con, "control_automatico_empresa"):
        fila_pausa = con.execute(
            "SELECT pausado FROM control_automatico_empresa WHERE tenant_id = %s",
            (str(tenant_id),),
        ).fetchone()
        if fila_pausa:
            pausado = bool(fila_pausa["pausado"] if isinstance(fila_pausa, dict) else fila_pausa[0])
    faltantes: list[dict] = []
    for fila in filas:
        datos = dict(fila)
        motivo_codigo = str(datos.get("motivo") or "complemento_pendiente")
        if motivo_codigo == "periodo_cerrado":
            motivo = "complemento pendiente de reauditoría (mes cerrado o aviso atrasado)"
        elif motivo_codigo == "cierre_en_curso":
            motivo = "complemento pendiente de reauditoría (cierre en curso)"
        else:
            motivo = "complemento pendiente de reauditoría"
        if datos.get("ultimo_error"):
            motivo += f": {str(datos['ultimo_error'])[:160]}"
        if pausado:
            motivo = "empresa en pausa; " + motivo
        faltantes.append({"uuid_cfdi": str(datos.get("factura_uuid") or ""), "motivo": motivo})
    return faltantes


def _pendientes_cierre_activos(con, tenant_id: str, anio: int, mes: int) -> int | None:
    faltantes = _pendientes_cierre_detalle(con, tenant_id, anio, mes)
    return None if faltantes is None else len(faltantes)


def estado_periodo(con, tenant_id: str, fecha: date | None, *, timeout: float | None = None) -> dict[str, Any]:
    if fecha is None:
        return {
            "estado": "no_verificable",
            "verificable": False,
            "bloquea": False,
            "origen": "sin_fecha",
            "anio": None,
            "mes": None,
            "mensaje": "La factura no tiene fecha; no se puede verificar aquí si el periodo está cerrado.",
        }
    anio, mes = int(fecha.year), int(fecha.month)
    base = {"anio": anio, "mes": mes}

    local = _estado_local(con, tenant_id, anio, mes)
    if local:
        if local.get("estado") == "abierto":
            _sincronizar_aviso_abierto(con, tenant_id, anio, mes, local.get("version"))
        return local

    aviso = _aviso_local(con, tenant_id, anio, mes)

    try:
        remoto = _config_remota(con, tenant_id, "contabilidad")
    except ErrorPanel as error:
        cerrado = _aviso_cerrado(base, aviso)
        if cerrado:
            return cerrado
        return {
            **base,
            "estado": "no_verificable",
            "verificable": False,
            "bloquea": True,
            "origen": "puente",
            "mensaje": f"{error.mensaje} No se puede verificar si el periodo está cerrado; no se permite ajustar ni reprocesar.",
        }

    if remoto:
        url, token = remoto
        try:
            respuesta = puente.traer_estado_cierre_contabilidad(
                url, token, anio, mes, timeout=8.0 if timeout is None else max(0.2, float(timeout))
            )
            periodo = respuesta.get("periodo")
            if not isinstance(periodo, dict) or int(periodo.get("anio", -1)) != anio or int(periodo.get("mes", -1)) != mes:
                raise puente.ErrorPuente("Contabilidad respondió por otro periodo.")
            generado_txt = respuesta.get("generado_en")
            try:
                generado = datetime.fromisoformat(str(generado_txt).replace("Z", "+00:00"))
                if generado.tzinfo is None:
                    generado = generado.replace(tzinfo=timezone.utc)
            except ValueError as error:
                raise puente.ErrorPuente("Contabilidad no devolvió la hora de su respuesta.") from error
            edad = abs((_ahora() - generado.astimezone(timezone.utc)).total_seconds())
            if edad > EDAD_MAXIMA_ESTADO_SEGUNDOS:
                raise puente.ErrorPuente("La respuesta de Contabilidad está vieja.")
            version = int(respuesta.get("version") or 0)
            if respuesta.get("cerrado"):
                return {
                    **base,
                    "estado": "cerrado",
                    "verificable": True,
                    "bloquea": False,
                    "origen": "contabilidad",
                    "version": version,
                    "mensaje": (
                        f"Periodo {mes:02d}/{anio} cerrado en Contabilidad (versión {version}); "
                        "reábrelo antes de ajustar o reprocesar."
                    ),
                }
            _sincronizar_aviso_abierto(con, tenant_id, anio, mes, version)
            return {
                **base,
                "estado": "abierto",
                "verificable": True,
                "bloquea": False,
                "origen": "contabilidad",
                "version": version,
                "mensaje": None,
            }
        except Exception as error:  # noqa: BLE001 - se informa como bloqueo
            cerrado = _aviso_cerrado(base, aviso)
            if cerrado:
                return cerrado
            detalle = str(error).strip()[:240] or type(error).__name__
            return {
                **base,
                "estado": "no_verificable",
                "verificable": False,
                "bloquea": True,
                "origen": "contabilidad",
                "mensaje": (
                    "No se pudo verificar con Contabilidad si el periodo está cerrado "
                    f"({detalle}). No se permite ajustar ni reprocesar hasta confirmarlo."
                ),
            }

    if aviso:
        cerrado = _aviso_cerrado(base, aviso)
        if cerrado:
            return cerrado
        return {
            **base,
            "estado": "abierto",
            "verificable": True,
            "bloquea": False,
            "origen": "aviso_contabilidad",
            "version": int(aviso.get("version") or 0),
            "mensaje": None,
        }

    # Sin tabla de cierres local, sin conexión a Contabilidad y sin aviso:
    # instalación solo de Auditoría; no hay cierre de Contabilidad que aplicar.
    return {
        **base,
        "estado": "abierto",
        "verificable": True,
        "bloquea": False,
        "origen": "sin_contabilidad",
        "version": None,
        "mensaje": None,
    }


def clave_bloqueo_cambio(tenant_id: str, anio: int, mes: int) -> int:
    """Clave asesora por empresa y mes para cambios contra la constancia de cierre."""
    digest = hashlib.sha256(
        f"auditoria_cambio_cierre:{tenant_id}:{int(anio):04d}:{int(mes):02d}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def bloquear_cambio_periodo(con, tenant_id: str, anio: int, mes: int) -> None:
    """Candado compartido de transacción: espera a que termine una constancia en curso.

    Se toma antes de volver a comprobar cierre y constancia; permanece hasta el
    guardado (commit o rollback). La constancia toma el candado exclusivo con la
    misma clave, de modo que no puede colarse entre la comprobación y la escritura.
    """
    con.execute(
        "SELECT pg_advisory_xact_lock_shared(%s)",
        (int(clave_bloqueo_cambio(tenant_id, int(anio), int(mes))),),
    )


def bloquear_constancia(con, tenant_id: str, anio: int, mes: int) -> None:
    """Candado exclusivo de transacción mientras se verifica y reserva la constancia."""
    con.execute(
        "SELECT pg_advisory_xact_lock(%s)",
        (int(clave_bloqueo_cambio(tenant_id, int(anio), int(mes))),),
    )


def _constancia_activa_publica(fila: dict) -> dict:
    return {
        "servicio": "auditoria",
        "otorgada": True,
        "constancia": _constancia_publica(fila),
    }


def exigir_sin_constancia(con, tenant_id: str, fecha: date | None) -> None:
    if fecha is None or not _tabla_existe(con, "flujo_cierre_constancias"):
        return
    fila = con.execute(
        "SELECT id FROM flujo_cierre_constancias "
        "WHERE tenant_id = %s AND anio = %s AND mes = %s AND estado = 'vigente' AND expira_en > now() "
        "LIMIT 1",
        (str(tenant_id), int(fecha.year), int(fecha.month)),
    ).fetchone()
    if fila:
        raise ErrorPanel(
            "Hay un cierre de mes en curso para este periodo en Contabilidad; "
            "espera a que termine antes de ajustar o reprocesar.",
            409,
            "cierre_en_curso",
        )


def exigir_sin_cierre_local(con, tenant_id: str, fecha: date | None) -> None:
    """Bloquea cambios si esta base o el aviso local ya dan el periodo por cerrado."""
    if fecha is None:
        return
    anio, mes = int(fecha.year), int(fecha.month)
    local = _estado_local(con, tenant_id, anio, mes)
    aviso = _aviso_local(con, tenant_id, anio, mes)
    if (local and local.get("estado") == "cerrado") or (aviso and aviso.get("estado") == "cerrado"):
        raise ErrorPanel(
            f"El periodo {mes:02d}/{anio} está cerrado. Reábrelo antes de ajustar, reprocesar o cargar.",
            409,
            "periodo_cerrado",
        )


def constancia_activa(con, tenant_id: str, anio: int, mes: int) -> dict[str, Any] | None:
    fila = con.execute(
        "SELECT * FROM flujo_cierre_constancias "
        "WHERE tenant_id = %s AND anio = %s AND mes = %s AND estado = 'vigente' AND expira_en > now() "
        "ORDER BY creada_en DESC LIMIT 1",
        (str(tenant_id), int(anio), int(mes)),
    ).fetchone()
    return dict(fila) if fila else None


def crear_constancia(con, tenant_id: str, anio: int, mes: int) -> dict[str, Any]:
    """Verifica la segunda revisión y reserva el periodo para que no cambie mientras cierra."""
    import cierre_mes

    # El candado exclusivo se toma antes de revisar y sostiene hasta el commit:
    # los cambios y cargas toman el compartido y comprueban la constancia después.
    bloquear_constancia(con, tenant_id, anio, mes)
    faltantes_pendientes = _pendientes_cierre_detalle(con, tenant_id, anio, mes)
    if faltantes_pendientes is None:
        return {
            "servicio": "auditoria",
            "otorgada": False,
            "codigo": "migracion_pendientes_cierre_faltante",
            "mensaje": (
                "Falta aplicar la migración 050b de pendientes de cierre en Auditoría; "
                "no se puede cerrar el mes sin verificar los complementos pendientes."
            ),
            "resumen": {"faltantes": []},
        }
    if faltantes_pendientes:
        listado = ", ".join(
            f"{f['uuid_cfdi']} ({f['motivo']})" for f in faltantes_pendientes[:20]
        )
        if len(faltantes_pendientes) > 20:
            listado += f", ... y {len(faltantes_pendientes) - 20} más"
        return {
            "servicio": "auditoria",
            "otorgada": False,
            "codigo": "pendientes_cierre",
            "mensaje": (
                f"Hay {len(faltantes_pendientes)} complemento(s) pendiente(s) de reauditoría en este periodo "
                f"({listado}); resuélvelos antes de cerrar el mes."
            ),
            "resumen": {"pendientes": len(faltantes_pendientes), "faltantes": faltantes_pendientes},
        }
    activa = constancia_activa(con, tenant_id, anio, mes)
    if activa:
        return _constancia_activa_publica(activa)
    try:
        resumen = cierre_mes.revisar_segunda_revision(con, tenant_id, anio, mes)
    except cierre_mes.ConflictoCierre as error:
        return {
            "servicio": "auditoria",
            "otorgada": False,
            "codigo": error.codigo,
            "mensaje": str(error),
            "resumen": error.detalles,
        }
    ahora = _ahora()
    expira = ahora + timedelta(seconds=TTL_CONSTANCIA_SEGUNDOS)
    huella = hashlib.sha256(
        json.dumps(resumen, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    fila = con.execute(
        """
        INSERT INTO flujo_cierre_constancias
            (tenant_id, anio, mes, estado, creada_en, expira_en, resumen, huella)
        VALUES (%s, %s, %s, 'vigente', now(), now() + interval '300 seconds', %s::jsonb, %s)
        RETURNING *
        """,
        (str(tenant_id), int(anio), int(mes), json.dumps(resumen, ensure_ascii=False, default=str), huella),
    ).fetchone()
    return {
        "servicio": "auditoria",
        "otorgada": True,
        "constancia": _constancia_publica(dict(fila)),
    }


def _constancia_publica(fila: dict[str, Any]) -> dict[str, Any]:
    resumen = fila.get("resumen") or {}
    if isinstance(resumen, str):
        resumen = json.loads(resumen)
    return {
        "id": str(fila["id"]),
        "anio": int(fila["anio"]),
        "mes": int(fila["mes"]),
        "estado": fila.get("estado"),
        "creada_en": fila["creada_en"].isoformat() if fila.get("creada_en") else None,
        "generado_en": fila["creada_en"].isoformat() if fila.get("creada_en") else None,
        "expira_en": fila["expira_en"].isoformat() if fila.get("expira_en") else None,
        "huella": fila.get("huella"),
        "resumen": resumen,
    }


def resolver_constancia(con, tenant_id: str, constancia_id: str, accion: str) -> dict[str, Any]:
    if accion not in ("usar", "liberar", "verificar"):
        raise ErrorPanel("Acción de constancia no válida.", 400, "accion_invalida")
    fila = con.execute(
        "SELECT *, (expira_en > now()) AS vigente_tiempo FROM flujo_cierre_constancias "
        " WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (str(tenant_id), str(constancia_id)),
    ).fetchone()
    if not fila:
        raise ErrorPanel("Constancia de cierre no encontrada.", 404, "constancia_no_encontrada")
    fila = dict(fila)
    if accion in ("verificar", "usar"):
        if fila.get("estado") == "usada" and accion == "usar":
            return {"servicio": "auditoria", "ok": True, "constancia": _constancia_publica(fila)}
        if fila.get("estado") != "vigente" or not fila.get("vigente_tiempo"):
            raise ErrorPanel(
                "La constancia de cierre ya no está vigente; no se puede confirmar el cierre.",
                409,
                "constancia_no_vigente",
            )
        faltantes = _pendientes_cierre_detalle(con, tenant_id, fila["anio"], fila["mes"])
        if faltantes is None:
            raise ErrorPanel(
                "Falta aplicar la migración 050b de pendientes de cierre en Auditoría; "
                "no se puede confirmar el cierre.",
                409,
                "migracion_pendientes_cierre_faltante",
            )
        if accion == "verificar" and faltantes:
            listado = ", ".join(
                f"{f['uuid_cfdi']} ({f['motivo']})" for f in faltantes[:20]
            )
            if len(faltantes) > 20:
                listado += f", ... y {len(faltantes) - 20} más"
            raise ErrorPanel(
                f"Hay {len(faltantes)} complemento(s) pendiente(s) de reauditoría en este periodo "
                f"({listado}); no se puede confirmar el cierre hasta resolverlos.",
                409,
                "pendientes_cierre",
            )
    if accion == "verificar":
        return {"servicio": "auditoria", "ok": True, "constancia": _constancia_publica(fila)}
    if accion == "usar":
        actualizada = con.execute(
            "UPDATE flujo_cierre_constancias SET estado = 'usada', usada_en = now() "
            " WHERE tenant_id = %s AND id = %s AND estado = 'vigente' RETURNING *",
            (str(tenant_id), str(constancia_id)),
        ).fetchone()
        if not actualizada:
            raise ErrorPanel(
                "La constancia de cierre ya no está vigente; no se puede marcar como usada.",
                409,
                "constancia_no_vigente",
            )
        return {"servicio": "auditoria", "ok": True, "constancia": _constancia_publica(dict(actualizada))}
    # liberar: idempotente si ya no está vigente
    if fila.get("estado") == "vigente":
        fila = dict(con.execute(
            "UPDATE flujo_cierre_constancias SET estado = 'liberada', liberada_en = now() "
            " WHERE tenant_id = %s AND id = %s AND estado = 'vigente' RETURNING *",
            (str(tenant_id), str(constancia_id)),
        ).fetchone() or fila)
    return {"servicio": "auditoria", "ok": True, "constancia": _constancia_publica(fila)}


def registrar_aviso(con, tenant_id: str, anio: int, mes: int, estado: str, version: int | None) -> dict[str, Any]:
    if estado not in ("abierto", "cerrado"):
        raise ErrorPanel("Estado de cierre no válido.", 400, "estado_invalido")
    con.execute(
        """
        INSERT INTO flujo_cierre_contabilidad_aviso (tenant_id, anio, mes, estado, version, actualizado_en)
        VALUES (%s, %s, %s, %s, %s, now())
        ON CONFLICT (tenant_id, anio, mes) DO UPDATE SET
            estado = EXCLUDED.estado,
            version = EXCLUDED.version,
            actualizado_en = now()
        """,
        (str(tenant_id), int(anio), int(mes), estado, version),
    )
    return {"servicio": "auditoria", "ok": True, "estado": estado, "anio": int(anio), "mes": int(mes)}

