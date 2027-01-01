"""Módulo SAT/PAC (M6, primera rebanada): solicitudes, paquetes y estatus.

Orquesta la descarga masiva de CFDI emitidos y recibidos de una empresa por
mes, con una máquina de estados persistida en ``sat_solicitudes`` y trabajos
en la cola común (``trabajos``, tipo ``sat_descarga``). Cada XML que entrega
el PAC se registra con el contrato único de ingesta (origen ``sat``), con
deduplicación por SHA-256, y sigue el mismo camino que la carga del escritorio
o del correo. Los complementos de pago (REP) se guardan en sus tablas al
ingerirlos.

El estado de cada solicitud avanza en pasos que el worker ejecuta:

    pendiente -> solicitar_descarga -> pendiente/en_proceso
    en_proceso -> consultar_solicitud -> en_proceso (espera)
                                      -> terminada (descarga paquetes)
                                      -> rechazada / vencida
    error     -> tras agotar reintentos o recibir un error permanente

Los errores transitorios se reintentan con espera exponencial y quedan
visibles en ``reintentos_error``, ``ultimo_error`` y en la bitácora.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

import contrato_ingesta
import pac
from bitacora import registrar_evento

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
ZONA_SAT_POR_OMISION = "America/Mexico_City"
PROGRAMACION_POR_OMISION = {"activa": False, "dia_mes": 1, "hora": "08:00"}

TIPOS_DESCARGA = ("emitidas", "recibidas")
ESTADOS_SOLICITUD = ("pendiente", "en_proceso", "terminada", "rechazada", "vencida", "error", "cancelada")
ESTADOS_ACTIVOS = ("pendiente", "en_proceso")
ESTADOS_TERMINALES = ("terminada", "rechazada", "vencida", "error", "cancelada")
ESTADOS_REINTENTABLES = ("error", "rechazada", "vencida")
ESTADOS_CFDI = ("vigente", "cancelado", "no_encontrado")
#El PAC habla de "cancelado"; los filtros de IVA, contabilidad y banco usan
# la forma femenina del campo estatus_sat de facturas.
MAPA_ESTATUS_FACTURA = {
    "vigente": "vigente",
    "cancelado": "cancelada",
    "no_encontrado": "no_encontrada",
}
MAX_ESPERA_SEGUNDOS = 3600


class PaqueteInvalido(ValueError):
    """El ZIP descargado no se puede leer o excede los límites de seguridad."""


# --- utilidades -------------------------------------------------------------
def _iso(valor: Any) -> str | None:
    return valor.isoformat() if valor is not None else None


def _entero_env(nombre: str, por_omision: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.environ.get(nombre, str(por_omision)))
    except (TypeError, ValueError):
        valor = por_omision
    return max(minimo, min(valor, maximo))


def espera_base_segundos() -> int:
    return _entero_env("AUDITORIA_SAT_REVISION_SEGUNDOS", 30, 1, MAX_ESPERA_SEGUNDOS)


def max_reintentos() -> int:
    return _entero_env("AUDITORIA_SAT_MAX_REINTENTOS", 5, 1, 50)


def max_paquete_bytes() -> int:
    return _entero_env("AUDITORIA_SAT_MAX_PAQUETE_MB", 200, 1, 2048) * 1024 * 1024


def max_archivos_paquete() -> int:
    return _entero_env("AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE", 5000, 1, 100000)


def espera_segundos(paso: int, base: int | None = None) -> int:
    """Espera exponencial acotada: base, 2*base, 4*base... hasta una hora."""
    if base is None:
        base = espera_base_segundos()
    exponente = min(max(int(paso) - 1, 0), 6)
    return min(max(1, int(base)) * (2 ** exponente), MAX_ESPERA_SEGUNDOS)


def validar_solicitud(tipo: Any, anio: Any, mes: Any) -> tuple[str, int, int]:
    """Normaliza y valida los datos de una solicitud; ValueError con motivo."""
    tipo_n = str(tipo or "").strip().lower()
    if tipo_n not in TIPOS_DESCARGA:
        raise ValueError("Tipo de descarga inválido; usa emitidas o recibidas.")
    try:
        anio_n = int(anio)
        mes_n = int(mes)
    except (TypeError, ValueError) as error:
        raise ValueError("El año y el mes deben ser números enteros.") from error
    if not 2000 <= anio_n <= 2100:
        raise ValueError("El año debe estar entre 2000 y 2100.")
    if not 1 <= mes_n <= 12:
        raise ValueError("El mes debe estar entre 1 y 12.")
    return tipo_n, anio_n, mes_n


def _zona_horaria() -> tuple[Any, str]:
    nombre = os.environ.get("AUDITORIA_SAT_ZONA", ZONA_SAT_POR_OMISION).strip() or ZONA_SAT_POR_OMISION
    try:
        return ZoneInfo(nombre), nombre
    except Exception:  # noqa: BLE001
        return timezone.utc, "UTC"


def validar_programacion(activa: Any, dia_mes: Any, hora: Any) -> tuple[bool, int, str]:
    """Valida la programación mensual; ValueError con motivo en español."""
    if not isinstance(activa, bool):
        raise ValueError("activa debe ser verdadero o falso.")
    if isinstance(dia_mes, bool):
        raise ValueError("El día del mes debe estar entre 1 y 28.")
    try:
        dia = int(dia_mes)
    except (TypeError, ValueError) as error:
        raise ValueError("El día del mes debe estar entre 1 y 28.") from error
    if not 1 <= dia <= 28:
        raise ValueError("El día del mes debe estar entre 1 y 28.")
    texto = str(hora or "").strip()
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", texto):
        raise ValueError("La hora debe tener formato HH:MM de 24 horas.")
    return activa, dia, texto


def proxima_ejecucion(dia_mes: int, hora: str, ahora: datetime | None = None) -> datetime:
    """Próxima fecha local en que toca la descarga mensual programada."""
    tz, _ = _zona_horaria()
    momento = ahora or datetime.now(timezone.utc)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    local = momento.astimezone(tz)
    hora_h, hora_m = [int(parte) for parte in str(hora).split(":")]
    candidato = datetime(local.year, local.month, int(dia_mes), hora_h, hora_m, tzinfo=tz)
    if candidato <= local:
        if local.month == 12:
            candidato = datetime(local.year + 1, 1, int(dia_mes), hora_h, hora_m, tzinfo=tz)
        else:
            candidato = datetime(local.year, local.month + 1, int(dia_mes), hora_h, hora_m, tzinfo=tz)
    return candidato


def programacion_publica(fila: dict | None, ahora: datetime | None = None) -> dict:
    """Vista pública de la programación mensual, guardada o por omisión."""
    _, zona_nombre = _zona_horaria()
    if fila:
        datos = {
            "activa": bool(fila["activa"]),
            "dia_mes": int(fila["dia_mes"]),
            "hora": fila["hora"],
        }
    else:
        datos = dict(PROGRAMACION_POR_OMISION)
    proxima = None
    if datos["activa"]:
        proxima = proxima_ejecucion(datos["dia_mes"], datos["hora"], ahora).isoformat()
    return {
        **datos,
        "zona_horaria": zona_nombre,
        "origen": "guardado" if fila else "defecto",
        "actualizado_en": _iso(fila.get("actualizado_en")) if fila else None,
        "proxima_ejecucion": proxima,
    }


def _periodo_anterior(local: datetime) -> tuple[int, int]:
    if local.month == 1:
        return local.year - 1, 12
    return local.year, local.month - 1


def encolar_programadas(dsn: str | None = None, ahora: datetime | None = None) -> int:
    """Encola las descargas mensuales programadas que ya tocaron.

    Descarga el mes anterior completo (emitidas y recibidas) para cada empresa
    con programación activa y PAC configurado. No repite el periodo si ya hay
    cualquier solicitud de ese tipo y mes, y la indexación única de solicitudes
    programadas protege ante dos workers concurrentes. Devuelve cuántas
    solicitudes nuevas creó.
    """
    modo = pac.modo_pac()
    if modo not in ("simulado", "sat"):
        return 0
    momento = ahora or datetime.now(timezone.utc)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    tz, _ = _zona_horaria()
    local = momento.astimezone(tz)
    anio_obj, mes_obj = _periodo_anterior(local)
    creadas = 0
    with psycopg.connect(_dsn(dsn), row_factory=dict_row) as con:
        filas = con.execute(
            "SELECT tenant_id, dia_mes, hora FROM sat_programacion WHERE activa ORDER BY tenant_id"
        ).fetchall()
        for fila in filas:
            if modo == "sat":
                # La bóveda tiene FORCE RLS: se consulta con rol_app y el tenant
                # fijado, nunca con la conexión de dueño sin app.tenant_id.
                with _con(dsn, fila["tenant_id"]) as con_tenant:
                    tiene_fiel = con_tenant.execute(
                        "SELECT 1 FROM secretos_boveda WHERE tenant_id = %s AND tipo = 'fiel' LIMIT 1",
                        (str(fila["tenant_id"]),),
                    ).fetchone()
                if not tiene_fiel:
                    continue
            hora_h, hora_m = [int(parte) for parte in str(fila["hora"]).split(":")]
            toca = datetime(local.year, local.month, int(fila["dia_mes"]), hora_h, hora_m, tzinfo=tz)
            if local < toca:
                continue
            for tipo in TIPOS_DESCARGA:
                existe = con.execute(
                    """
                    SELECT 1 FROM sat_solicitudes
                     WHERE tenant_id = %s AND tipo = %s AND anio = %s AND mes = %s
                     LIMIT 1
                    """,
                    (str(fila["tenant_id"]), tipo, anio_obj, mes_obj),
                ).fetchone()
                if existe:
                    continue
                nueva = con.execute(
                    """
                    INSERT INTO sat_solicitudes
                        (tenant_id, tipo, anio, mes, estado, origen, proxima_revision_en, creado_por)
                    VALUES (%s, %s, %s, %s, 'pendiente', 'programada', %s, NULL)
                    ON CONFLICT DO NOTHING
                    RETURNING *
                    """,
                    (str(fila["tenant_id"]), tipo, anio_obj, mes_obj, momento),
                ).fetchone()
                if not nueva:
                    continue
                trabajo_id = encolar_solicitud(con, fila["tenant_id"], nueva["id"], None)
                registrar_evento(
                    con, fila["tenant_id"], None, "sat_descarga_programada",
                    {
                        "solicitud_id": str(nueva["id"]),
                        "tipo": tipo,
                        "anio": anio_obj,
                        "mes": mes_obj,
                        "dia_mes": int(fila["dia_mes"]),
                        "hora": fila["hora"],
                        "trabajo_id": trabajo_id,
                    },
                )
                creadas += 1
    return creadas


def leer_paquete_zip(datos: bytes) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Lee un paquete ZIP y devuelve sus XML y los archivos ignorados.

    Solo se aceptan entradas ``.xml``; se ignora el resto (se listan sus
    nombres). Se limita el número de archivos y el tamaño descomprimido para
    evitar paquetes maliciosos. Lanza ``PaqueteInvalido`` si no cumple.
    """
    if not isinstance(datos, (bytes, bytearray)) or not datos:
        raise PaqueteInvalido("El paquete está vacío o no es binario.")
    max_archivos = max_archivos_paquete()
    max_bytes = max_paquete_bytes()
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(datos)))
    except zipfile.BadZipFile as error:
        raise PaqueteInvalido("El paquete no es un ZIP válido.") from error
    archivos: list[tuple[str, bytes]] = []
    ignorados: list[str] = []
    total = 0
    with zf:
        infos = zf.infolist()
        entradas = [info for info in infos if not info.is_dir()]
        if len(entradas) > max_archivos:
            raise PaqueteInvalido(f"El paquete excede el máximo de {max_archivos} archivos permitido.")
        declarado = sum(max(0, int(info.file_size or 0)) for info in entradas)
        if declarado > max_bytes:
            raise PaqueteInvalido("El paquete excede el tamaño máximo descomprimido permitido.")
        for info in entradas:
            partes = [p for p in info.filename.replace("\\", "/").split("/") if p]
            nombre = pathlib.PurePosixPath(info.filename.replace("\\", "/")).name
            if not nombre or not nombre.lower().endswith(".xml") or nombre.startswith("._") or "__MACOSX" in partes:
                ignorados.append(nombre or info.filename)
                continue
            try:
                contenido = zf.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError) as error:
                raise PaqueteInvalido(f"No se pudo leer el XML {nombre!r} del paquete.") from error
            total += len(contenido)
            if total > max_bytes:
                raise PaqueteInvalido("El paquete excede el tamaño máximo descomprimido permitido.")
            archivos.append((nombre, contenido))
    archivos.sort(key=lambda par: par[0])
    return archivos, ignorados


def _lista_json(valor: Any) -> list:
    if isinstance(valor, list):
        return list(valor)
    if isinstance(valor, str) and valor.strip():
        try:
            datos = json.loads(valor)
        except ValueError:
            return []
        return list(datos) if isinstance(datos, list) else []
    return []


def _resumen_inicial(valor: Any) -> dict:
    base = {
        "paquetes": 0,
        "paquetes_totales": 0,
        "archivos": 0,
        "encolados": 0,
        "duplicados": 0,
        "ignorados": 0,
        "ignorados_detalle": [],
    }
    if isinstance(valor, str) and valor.strip():
        try:
            valor = json.loads(valor)
        except ValueError:
            valor = None
    if isinstance(valor, dict):
        for clave in ("paquetes", "paquetes_totales", "archivos", "encolados", "duplicados", "ignorados"):
            if isinstance(valor.get(clave), int):
                base[clave] = valor[clave]
        if isinstance(valor.get("ignorados_detalle"), list):
            base["ignorados_detalle"] = [str(x) for x in valor["ignorados_detalle"] if x is not None][:50]
    return base


def _texto_corto(valor: Any, maximo: int) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    return texto[:maximo]


def solicitud_publica(fila: dict) -> dict:
    """Vista pública de una solicitud para la API (sin datos internos de red)."""
    return {
        "id": str(fila["id"]),
        "tipo": fila["tipo"],
        "anio": fila["anio"],
        "mes": fila["mes"],
        "estado": fila["estado"],
        "origen": fila.get("origen") or "manual",
        "id_solicitud_pac": fila.get("id_solicitud_pac"),
        "codigo": fila.get("codigo"),
        "mensaje": fila.get("mensaje"),
        "intentos": int(fila.get("intentos") or 0),
        "reintentos_error": int(fila.get("reintentos_error") or 0),
        "ultimo_error": fila.get("ultimo_error"),
        "paquetes_procesados": _lista_json(fila.get("paquetes_procesados")),
        "resumen": fila.get("resumen"),
        "proxima_revision_en": _iso(fila.get("proxima_revision_en")),
        "creado_por": str(fila["creado_por"]) if fila.get("creado_por") else None,
        "creado_en": _iso(fila.get("creado_en")),
        "actualizado_en": _iso(fila.get("actualizado_en")),
        "terminado_en": _iso(fila.get("terminado_en")),
    }


def encolar_solicitud(con, tenant_id: Any, solicitud_id: Any, usuario_id: Any = None) -> str:
    """Encola un paso de la solicitud si no hay ya un trabajo activo para ella."""
    existente = con.execute(
        """
        SELECT id FROM trabajos
         WHERE tenant_id = %s AND tipo = 'sat_descarga'
           AND estado IN ('pendiente', 'procesando')
           AND parametros->>'solicitud_id' = %s
         ORDER BY creado_en DESC LIMIT 1
        """,
        (str(tenant_id), str(solicitud_id)),
    ).fetchone()
    if existente:
        return str(existente["id"])
    fila = con.execute(
        """
        INSERT INTO trabajos (tenant_id, usuario_id, tipo, origen, estado, parametros)
        VALUES (%s, %s, 'sat_descarga', 'sat', 'pendiente', %s::jsonb)
        RETURNING id
        """,
        (
            str(tenant_id),
            str(usuario_id) if usuario_id else None,
            json.dumps({"solicitud_id": str(solicitud_id)}, ensure_ascii=False),
        ),
    ).fetchone()
    return str(fila["id"])


# --- acceso a datos ---------------------------------------------------------
def _dsn(dsn: str | None = None) -> str:
    return dsn or os.environ.get("DATABASE_URL", DSN_POR_OMISION)


@contextmanager
def _con(dsn: str | None, tenant_id: Any) -> Iterator[psycopg.Connection]:
    with psycopg.connect(_dsn(dsn), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield con


def _leer_solicitud(dsn: str | None, tenant_id: Any, solicitud_id: str) -> dict | None:
    with _con(dsn, tenant_id) as con:
        fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s", (solicitud_id,)).fetchone()
        if not fila:
            return None
        empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
        datos = dict(fila)
        datos["_rfc"] = empresa["rfc"] if empresa else ""
        return datos


def _noop_terminal(actual: dict | None, solicitud_id: str) -> dict:
    if not actual:
        return {"job_estado": "terminado", "resultado": {"solicitud_id": solicitud_id, "estado": "no_encontrada"}, "error": None}
    return {
        "job_estado": "terminado",
        "resultado": {"solicitud_id": solicitud_id, "estado": actual["estado"], "sin_cambios": True},
        "error": None,
    }


def _resultado_actual_sin_cambios(dsn: str | None, tenant_id: Any, solicitud_id: str) -> dict:
    with _con(dsn, tenant_id) as con:
        actual = con.execute("SELECT id, estado FROM sat_solicitudes WHERE id = %s", (solicitud_id,)).fetchone()
    return _noop_terminal(dict(actual) if actual else None, solicitud_id)


def _bitacora_actualizada(con, tenant_id: Any, actual: dict, hito: str, **datos: Any) -> None:
    detalle = {"solicitud_id": str(actual["id"]), "hito": hito}
    detalle.update(datos)
    registrar_evento(con, tenant_id, actual.get("creado_por"), "sat_descarga_actualizada", detalle)


# --- máquina de estados -----------------------------------------------------
def avanzar_solicitud(
    dsn: str | None,
    tenant_id: Any,
    solicitud_id: str,
    proveedor: pac.ProveedorPac | None = None,
    ahora: datetime | None = None,
) -> dict:
    """Ejecuta un paso de la solicitud y devuelve el resultado para el trabajo.

    La respuesta tiene ``job_estado`` (``terminado`` o ``fallido``),
    ``resultado`` y ``error``. Los errores transitorios programan el siguiente
    intento y dejan el trabajo como fallido para que quede visible; el barrido
    del worker encola el siguiente paso cuando toca.
    """
    momento = ahora or datetime.now(timezone.utc)
    fila = _leer_solicitud(dsn, tenant_id, solicitud_id)
    if fila is None:
        return {"job_estado": "terminado", "resultado": {"solicitud_id": solicitud_id, "estado": "no_encontrada"}, "error": None}
    if fila["estado"] in ESTADOS_TERMINALES:
        return {
            "job_estado": "terminado",
            "resultado": {"solicitud_id": solicitud_id, "estado": fila["estado"], "sin_cambios": True},
            "error": None,
        }
    if proveedor is None:
        try:
            proveedor = pac.proveedor_pac(tenant_id=tenant_id, dsn=dsn)
        except pac.ErrorPacPermanente as error:
            return _marcar_error_terminal(dsn, tenant_id, solicitud_id, str(error), momento)
    try:
        if not fila.get("id_solicitud_pac"):
            respuesta = proveedor.solicitar_descarga(fila["_rfc"], fila["tipo"], fila["anio"], fila["mes"])
            return _aplicar_solicitud(dsn, tenant_id, fila, respuesta, momento)
        respuesta = proveedor.consultar_solicitud(str(fila["id_solicitud_pac"]))
        return _aplicar_consulta(dsn, tenant_id, fila, respuesta, proveedor, momento)
    except pac.ErrorPacReintentable as error:
        return _programar_reintento(dsn, tenant_id, solicitud_id, str(error), momento)
    except pac.ErrorPacPermanente as error:
        return _marcar_error_terminal(dsn, tenant_id, solicitud_id, str(error), momento)


def _aplicar_solicitud(dsn: str | None, tenant_id: Any, fila: dict, respuesta: Any, ahora: datetime) -> dict:
    if not isinstance(respuesta, dict):
        raise pac.ErrorPacPermanente("Respuesta inválida del PAC al solicitar la descarga.")
    estado = str(respuesta.get("estado") or "").strip().lower()
    codigo = _texto_corto(respuesta.get("codigo"), 80)
    mensaje = _texto_corto(respuesta.get("mensaje"), 500)
    id_pac = _texto_corto(respuesta.get("id_solicitud"), 120)
    solicitud_id = str(fila["id"])
    with _con(dsn, tenant_id) as con:
        actual = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
        if not actual or actual["estado"] in ESTADOS_TERMINALES:
            return _noop_terminal(dict(actual) if actual else None, solicitud_id)
        if estado in ("rechazada", "vencida"):
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = %s, codigo = %s, mensaje = %s, intentos = intentos + 1,
                       reintentos_error = 0, ultimo_error = NULL, proxima_revision_en = NULL,
                       terminado_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (estado, codigo, mensaje, ahora, solicitud_id),
            )
            _bitacora_actualizada(con, tenant_id, dict(actual), estado, codigo=codigo, mensaje=mensaje)
            return {
                "job_estado": "terminado",
                "resultado": {"solicitud_id": solicitud_id, "estado": estado, "codigo": codigo, "mensaje": mensaje},
                "error": None,
            }
        if estado not in ("pendiente", "en_proceso") or not id_pac:
            raise pac.ErrorPacPermanente(
                f"Respuesta inesperada del PAC al solicitar la descarga: {estado or 'sin estado'}."
            )
        proxima = ahora + timedelta(seconds=espera_segundos(1))
        con.execute(
            """
            UPDATE sat_solicitudes
               SET estado = %s, id_solicitud_pac = %s, codigo = %s, mensaje = %s,
                   intentos = intentos + 1, reintentos_error = 0, ultimo_error = NULL,
                   proxima_revision_en = %s, actualizado_en = now()
             WHERE id = %s
            """,
            (estado, id_pac, codigo, mensaje, proxima, solicitud_id),
        )
        _bitacora_actualizada(
            con, tenant_id, dict(actual), "solicitud_creada",
            id_solicitud_pac=id_pac, estado=estado, codigo=codigo,
        )
        return {
            "job_estado": "terminado",
            "resultado": {
                "solicitud_id": solicitud_id,
                "estado": estado,
                "id_solicitud_pac": id_pac,
                "proxima_revision_en": proxima.isoformat(),
            },
            "error": None,
        }


def _aplicar_consulta(
    dsn: str | None,
    tenant_id: Any,
    fila: dict,
    respuesta: Any,
    proveedor: pac.ProveedorPac,
    ahora: datetime,
) -> dict:
    if not isinstance(respuesta, dict):
        raise pac.ErrorPacPermanente("Respuesta inválida del PAC al consultar la solicitud.")
    estado = str(respuesta.get("estado") or "").strip().lower()
    codigo = _texto_corto(respuesta.get("codigo"), 80)
    mensaje = _texto_corto(respuesta.get("mensaje"), 500)
    solicitud_id = str(fila["id"])
    id_pac = str(fila["id_solicitud_pac"])
    if estado in ("pendiente", "en_proceso"):
        with _con(dsn, tenant_id) as con:
            actual = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
            if not actual or actual["estado"] in ESTADOS_TERMINALES:
                return _noop_terminal(dict(actual) if actual else None, solicitud_id)
            intentos = int(actual["intentos"] or 0) + 1
            proxima = ahora + timedelta(seconds=espera_segundos(intentos))
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = %s, codigo = %s, mensaje = %s, intentos = %s,
                       reintentos_error = 0, ultimo_error = NULL,
                       proxima_revision_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (estado, codigo, mensaje, intentos, proxima, solicitud_id),
            )
            if estado != actual["estado"]:
                _bitacora_actualizada(
                    con, tenant_id, dict(actual), estado,
                    id_solicitud_pac=id_pac, codigo=codigo,
                )
            return {
                "job_estado": "terminado",
                "resultado": {
                    "solicitud_id": solicitud_id,
                    "estado": estado,
                    "id_solicitud_pac": id_pac,
                    "proxima_revision_en": proxima.isoformat(),
                },
                "error": None,
            }
    if estado in ("rechazada", "vencida"):
        with _con(dsn, tenant_id) as con:
            actual = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
            if not actual or actual["estado"] in ESTADOS_TERMINALES:
                return _noop_terminal(dict(actual) if actual else None, solicitud_id)
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = %s, codigo = %s, mensaje = %s, intentos = intentos + 1,
                       reintentos_error = 0, ultimo_error = NULL, proxima_revision_en = NULL,
                       terminado_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (estado, codigo, mensaje, ahora, solicitud_id),
            )
            _bitacora_actualizada(
                con, tenant_id, dict(actual), estado,
                id_solicitud_pac=id_pac, codigo=codigo, mensaje=mensaje,
            )
            return {
                "job_estado": "terminado",
                "resultado": {"solicitud_id": solicitud_id, "estado": estado, "codigo": codigo, "mensaje": mensaje},
                "error": None,
            }
    if estado == "terminada":
        return _descargar_paquetes(dsn, tenant_id, fila, respuesta, proveedor, ahora)
    raise pac.ErrorPacPermanente(f"Estado de solicitud desconocido devuelto por el PAC: {estado or 'sin estado'}.")


def _normalizar_paquetes(respuesta: dict) -> list[dict]:
    crudos = respuesta.get("paquetes")
    if crudos is None:
        return []
    if not isinstance(crudos, list):
        raise pac.ErrorPacPermanente("El PAC devolvió una lista de paquetes inválida.")
    salida: list[dict] = []
    vistos: set[str] = set()
    for elemento in crudos:
        if isinstance(elemento, str):
            pid = elemento.strip()
        elif isinstance(elemento, dict):
            pid = str(elemento.get("id") or "").strip()
        else:
            raise pac.ErrorPacPermanente("El PAC devolvió un paquete con formato inválido.")
        if not pid:
            raise pac.ErrorPacPermanente("El PAC devolvió un paquete sin identificador.")
        if pid in vistos:
            continue
        vistos.add(pid)
        salida.append({"id": pid})
    return salida


def _descargar_paquetes(
    dsn: str | None,
    tenant_id: Any,
    fila: dict,
    respuesta: dict,
    proveedor: pac.ProveedorPac,
    ahora: datetime,
) -> dict:
    solicitud_id = str(fila["id"])
    id_pac = str(fila["id_solicitud_pac"])
    paquetes = _normalizar_paquetes(respuesta)
    codigo = _texto_corto(respuesta.get("codigo"), 80)
    mensaje = _texto_corto(respuesta.get("mensaje"), 500)
    if not paquetes:
        with _con(dsn, tenant_id) as con:
            actual = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
            if not actual or actual["estado"] in ESTADOS_TERMINALES:
                return _noop_terminal(dict(actual) if actual else None, solicitud_id)
            resumen = _resumen_inicial(actual.get("resumen"))
            resumen["paquetes_totales"] = 0
            resumen["paquetes"] = len(_lista_json(actual.get("paquetes_procesados")))
            mensaje_final = mensaje or "La solicitud terminó sin CFDI en el periodo."
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = 'terminada', codigo = %s, mensaje = %s, intentos = intentos + 1,
                       reintentos_error = 0, ultimo_error = NULL, resumen = %s::jsonb,
                       proxima_revision_en = NULL, terminado_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (codigo, mensaje_final, json.dumps(resumen, ensure_ascii=False), ahora, solicitud_id),
            )
            _bitacora_actualizada(
                con, tenant_id, dict(actual), "terminada",
                id_solicitud_pac=id_pac, resumen=resumen, sin_cfdi=True,
            )
            return {
                "job_estado": "terminado",
                "resultado": {
                    "solicitud_id": solicitud_id, "estado": "terminada",
                    "id_solicitud_pac": id_pac, "resumen": resumen,
                },
                "error": None,
            }

    for paquete in paquetes:
        pid = paquete["id"]
        with _con(dsn, tenant_id) as con:
            previa = con.execute(
                "SELECT estado, paquetes_procesados FROM sat_solicitudes WHERE id = %s", (solicitud_id,)
            ).fetchone()
        if not previa or previa["estado"] in ESTADOS_TERMINALES:
            return _resultado_actual_sin_cambios(dsn, tenant_id, solicitud_id)
        if pid in _lista_json(previa.get("paquetes_procesados")):
            continue
        datos = proveedor.descargar_paquete(id_pac, pid)
        if not isinstance(datos, (bytes, bytearray)) or not datos:
            raise pac.ErrorPacPermanente("El PAC devolvió un paquete vacío o inválido.")
        try:
            archivos, ignorados = leer_paquete_zip(bytes(datos))
        except PaqueteInvalido as error:
            raise pac.ErrorPacReintentable(f"Paquete {pid} inválido: {error}") from error
        with _con(dsn, tenant_id) as con:
            actual = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
            if not actual or actual["estado"] in ESTADOS_TERMINALES:
                return _noop_terminal(dict(actual) if actual else None, solicitud_id)
            procesados = _lista_json(actual.get("paquetes_procesados"))
            resumen = _resumen_inicial(actual.get("resumen"))
            resumen["paquetes_totales"] = len(paquetes)
            if pid in procesados:
                continue
            for nombre, contenido in archivos:
                try:
                    resultado = contrato_ingesta.recibir_archivo(
                        con,
                        tenant_id,
                        nombre,
                        contenido,
                        origen="sat",
                        contexto={"sat_solicitud_id": solicitud_id, "paquete": pid},
                        bitacora=registrar_evento,
                        usuario_id=actual.get("creado_por"),
                    )
                except OSError as error:
                    # El paquete se deshace completo y se vuelve a intentar.
                    raise pac.ErrorPacReintentable(
                        "No se pudieron guardar los archivos originales del paquete; se reintentará."
                    ) from error
                if resultado.get("duplicado"):
                    resumen["duplicados"] += 1
                else:
                    resumen["encolados"] += 1
            resumen["archivos"] += len(archivos)
            resumen["ignorados"] += len(ignorados)
            if ignorados:
                detalle = list(resumen.get("ignorados_detalle") or [])
                for nombre in ignorados:
                    if nombre not in detalle and len(detalle) < 50:
                        detalle.append(nombre)
                resumen["ignorados_detalle"] = detalle
            procesados.append(pid)
            resumen["paquetes"] = len(procesados)
            quedan = [p["id"] for p in paquetes if p["id"] not in procesados]
            if quedan:
                con.execute(
                    """
                    UPDATE sat_solicitudes
                       SET estado = 'en_proceso', id_solicitud_pac = %s, codigo = %s, mensaje = %s,
                           intentos = intentos + 1, reintentos_error = 0, ultimo_error = NULL,
                           paquetes_procesados = %s::jsonb, resumen = %s::jsonb,
                           proxima_revision_en = %s, actualizado_en = now()
                     WHERE id = %s
                    """,
                    (
                        id_pac, codigo, mensaje,
                        json.dumps(procesados, ensure_ascii=False),
                        json.dumps(resumen, ensure_ascii=False),
                        ahora, solicitud_id,
                    ),
                )
                continue
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = 'terminada', id_solicitud_pac = %s, codigo = %s, mensaje = %s,
                       intentos = intentos + 1, reintentos_error = 0, ultimo_error = NULL,
                       paquetes_procesados = %s::jsonb, resumen = %s::jsonb,
                       proxima_revision_en = NULL, terminado_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (
                    id_pac, codigo, mensaje,
                    json.dumps(procesados, ensure_ascii=False),
                    json.dumps(resumen, ensure_ascii=False),
                    ahora, solicitud_id,
                ),
            )
            _bitacora_actualizada(
                con, tenant_id, dict(actual), "terminada",
                id_solicitud_pac=id_pac, resumen=resumen,
            )
            return {
                "job_estado": "terminado",
                "resultado": {
                    "solicitud_id": solicitud_id, "estado": "terminada",
                    "id_solicitud_pac": id_pac, "resumen": resumen,
                },
                "error": None,
            }
    return _resultado_actual_sin_cambios(dsn, tenant_id, solicitud_id)


def _programar_reintento(
    dsn: str | None,
    tenant_id: Any,
    solicitud_id: str,
    mensaje: str,
    ahora: datetime | None = None,
) -> dict:
    momento = ahora or datetime.now(timezone.utc)
    mensaje_corto = (mensaje or "Error desconocido del PAC.")[:1000]
    with _con(dsn, tenant_id) as con:
        fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
        if not fila or fila["estado"] in ESTADOS_TERMINALES:
            return _noop_terminal(dict(fila) if fila else None, solicitud_id)
        reintentos = int(fila["reintentos_error"] or 0) + 1
        intentos = int(fila["intentos"] or 0) + 1
        maximo = max_reintentos()
        if reintentos > maximo:
            con.execute(
                """
                UPDATE sat_solicitudes
                   SET estado = 'error', intentos = %s, reintentos_error = %s, ultimo_error = %s,
                       proxima_revision_en = NULL, terminado_en = %s, actualizado_en = now()
                 WHERE id = %s
                """,
                (intentos, reintentos, mensaje_corto, momento, solicitud_id),
            )
            _bitacora_actualizada(
                con, tenant_id, dict(fila), "error",
                reintentos=reintentos, max_reintentos=maximo, error=mensaje_corto[:300],
            )
            return {"job_estado": "fallido", "resultado": None, "error": mensaje_corto}
        proxima = momento + timedelta(seconds=espera_segundos(reintentos))
        con.execute(
            """
            UPDATE sat_solicitudes
               SET intentos = %s, reintentos_error = %s, ultimo_error = %s,
                   proxima_revision_en = %s, actualizado_en = now()
             WHERE id = %s
            """,
            (intentos, reintentos, mensaje_corto, proxima, solicitud_id),
        )
        _bitacora_actualizada(
            con, tenant_id, dict(fila), "reintento",
            reintento=reintentos, max_reintentos=maximo, error=mensaje_corto[:300],
            proxima_revision_en=proxima.isoformat(),
        )
        return {"job_estado": "fallido", "resultado": None, "error": mensaje_corto}


def _marcar_error_terminal(
    dsn: str | None,
    tenant_id: Any,
    solicitud_id: str,
    mensaje: str,
    ahora: datetime | None = None,
) -> dict:
    momento = ahora or datetime.now(timezone.utc)
    mensaje_corto = (mensaje or "Error desconocido del PAC.")[:1000]
    with _con(dsn, tenant_id) as con:
        fila = con.execute("SELECT * FROM sat_solicitudes WHERE id = %s FOR UPDATE", (solicitud_id,)).fetchone()
        if not fila or fila["estado"] in ESTADOS_TERMINALES:
            return _noop_terminal(dict(fila) if fila else None, solicitud_id)
        con.execute(
            """
            UPDATE sat_solicitudes
               SET estado = 'error', intentos = intentos + 1, ultimo_error = %s,
                   proxima_revision_en = NULL, terminado_en = %s, actualizado_en = now()
             WHERE id = %s
            """,
            (mensaje_corto, momento, solicitud_id),
        )
        _bitacora_actualizada(con, tenant_id, dict(fila), "error", error=mensaje_corto[:300])
        return {"job_estado": "fallido", "resultado": None, "error": mensaje_corto}
