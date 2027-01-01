"""Worker de la cola de trabajos: lee la tabla ``trabajos`` y procesa la ingesta.

Corre en la misma imagen que la API con otro comando:

    python worker.py            # bucle continuo
    python worker.py --una      # procesa un trabajo pendiente y sale
    python worker.py --bucle --intervalo 2

Para reclamar trabajos de todas las empresas usa la conexión de base configurada
en ``DATABASE_URL`` (en Docker Compose es el dueño de las tablas; en producción
ese rol debe poder saltar RLS o ser el dueño con BYPASSRLS).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

import almacen
import correo
from almacen import como_archivo
from bitacora import registrar_evento
from boveda import descifrar_secreto
from cargador import cargar
from configuracion import Setup
import flujo
from ingesta import guardar_lote
from repositorio import Repositorio
import sat
from servicio import NOMBRES, es_contabilidad, servicio_actual
import subir_originales
import verdad
import webhooks

# Segundos que espera un trabajo aplazado porque el almacén de originales falló.
ESPERA_ALMACEN = 60

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"

# Estado del worker en hilo (cuando corre dentro de la API en Render). La API
# lo publica en /salud para que un worker caído no pase inadvertido.
_ESTADO_LOCK = threading.Lock()
_AVISOS_LOCK = threading.Lock()
_AVISOS_HILO: threading.Thread | None = None
_WEBHOOKS_LOCK = threading.Lock()
_WEBHOOKS_HILO: threading.Thread | None = None
_ESTADO: dict[str, Any] = {
    "iniciado_en": None,
    "ultimo_latido": None,
    "ultimo_error": None,
    "trabajos_procesados": 0,
    "intervalo_seg": None,
    "hilo": None,
}


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _actualizar_estado(**cambios: Any) -> None:
    with _ESTADO_LOCK:
        _ESTADO.update(cambios)


def _latir() -> None:
    _actualizar_estado(ultimo_latido=_ahora_iso())


def estado_worker() -> dict:
    """Resumen público del worker en hilo para /salud."""
    with _ESTADO_LOCK:
        copia = dict(_ESTADO)
    hilo = copia.pop("hilo", None)
    return {
        **copia,
        "en_hilo": hilo is not None,
        "vivo": bool(hilo.is_alive()) if hilo is not None else None,
    }


def _hilo_worker(intervalo: float, dsn: str | None) -> None:
    """Corre el bucle del worker dentro del proceso de la API y lo reinicia si falla."""
    almacen.al_usar(_latir)
    while True:
        try:
            bucle(intervalo=intervalo, dsn=dsn)
            return
        except Exception as error:  # noqa: BLE001
            mensaje = f"{type(error).__name__}: {error}"[:500]
            _actualizar_estado(ultimo_error=mensaje)
            print(f"Worker en hilo: error inesperado: {mensaje}", file=sys.stderr, flush=True)
            time.sleep(max(1.0, min(intervalo, 5.0)))


def iniciar_worker_en_hilo(intervalo: float | None = None, dsn: str | None = None) -> threading.Thread:
    """Inicia el worker como hilo demonio de la API, una sola vez por proceso.

    En Render el plan gratuito no permite un servicio de fondo aparte y el hijo
    lanzado antes de reemplazar el proceso por uvicorn podía desaparecer mientras
    la API seguía respondiendo. En el mismo proceso, si la API está viva el
    worker también; /salud publica su latido.
    """
    with _ESTADO_LOCK:
        actual = _ESTADO.get("hilo")
        if isinstance(actual, threading.Thread) and actual.is_alive():
            return actual
    if intervalo is None:
        try:
            intervalo = max(0.2, float(os.environ.get("AUDITORIA_WORKER_INTERVALO", "2")))
        except (TypeError, ValueError):
            intervalo = 2.0
    hilo = threading.Thread(
        target=_hilo_worker,
        args=(intervalo, dsn),
        name=f"worker-{servicio_actual()}",
        daemon=True,
    )
    with _ESTADO_LOCK:
        _ESTADO.update(
            {
                "iniciado_en": _ahora_iso(),
                "ultimo_latido": None,
                "ultimo_error": None,
                "trabajos_procesados": 0,
                "intervalo_seg": intervalo,
                "hilo": hilo,
            }
        )
    hilo.start()
    return hilo


def _dsn(dsn: str | None = None) -> str:
    return dsn or os.environ.get("DATABASE_URL", DSN_POR_OMISION)


def _conectar_cola(dsn: str) -> psycopg.Connection:
    """Conexión para reclamar de la cola. No cambia a rol_app: necesita ver todo."""
    return psycopg.connect(dsn, row_factory=dict_row)


def reclamar_trabajo(dsn: str | None = None, tenant_id: str | None = None) -> dict | None:
    """Toma un trabajo pendiente con FOR UPDATE SKIP LOCKED y lo marca procesando."""
    dsn = _dsn(dsn)
    with _conectar_cola(dsn) as con:
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        fila = con.execute(
            """
            SELECT * FROM trabajos
            WHERE estado = 'pendiente'
              AND (%s::uuid IS NULL OR tenant_id = %s::uuid)
              AND COALESCE((parametros->>'no_antes_de')::timestamptz <= now(), true)
              AND (
                  tipo = 'reproceso_factura'
                  OR NOT EXISTS (
                      SELECT 1 FROM control_automatico_empresa c
                       WHERE c.tenant_id = trabajos.tenant_id AND c.pausado
                  )
              )
            ORDER BY creado_en
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            (tenant_id, tenant_id),
        ).fetchone()
        if not fila:
            return None
        con.execute(
            """
            UPDATE trabajos
               SET estado = 'procesando', progreso = 5, iniciado_en = now(), intentos = intentos + 1
             WHERE id = %s
            """,
            (fila["id"],),
        )
        con.commit()
        return dict(fila)


def _marcar(dsn: str, tenant_id: str, trabajo_id: str, estado: str, *, progreso: int, resultado: dict | None, error: str | None) -> None:
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        con.execute(
            """
            UPDATE trabajos
               SET estado = %s, progreso = %s, resultado = %s::jsonb, error = %s, terminado_en = now()
             WHERE id = %s
            """,
            (
                estado,
                progreso,
                json.dumps(resultado, ensure_ascii=False, default=str) if resultado is not None else None,
                error,
                trabajo_id,
            ),
        )


def _aplazar(dsn: str, tenant_id: str, trabajo_id: str, mensaje: str) -> dict:
    """Regresa a la cola un trabajo sano cuando lo que falló fue el almacén de originales.

    No cuenta como intento: una caída larga no debe agotar los que sirven para
    detectar trabajos que tumban al worker.
    """
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        con.execute(
            """
            UPDATE trabajos
               SET estado = 'pendiente', progreso = 0, error = %s, iniciado_en = NULL, terminado_en = NULL,
                   intentos = GREATEST(intentos - 1, 0),
                   parametros = parametros || jsonb_build_object('no_antes_de', now() + make_interval(secs => %s))
             WHERE id = %s
            """,
            (mensaje, ESPERA_ALMACEN, trabajo_id),
        )
    return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "pendiente", "resultado": None, "error": mensaje}


def _mapeo_de_trabajo(con, parametros: dict) -> dict | None:
    """Resuelve y descifra la plantilla de mapeo pedida por el trabajo."""
    nombre = parametros.get("mapeo")
    if not nombre:
        return None
    if not isinstance(nombre, str):
        raise ValueError("El nombre de la plantilla de mapeo es inválido.")
    fila = con.execute(
        "SELECT config_cifrada, activo FROM canales_config WHERE tipo = 'excel_mapeo' AND nombre = %s",
        (nombre,),
    ).fetchone()
    if not fila or not fila["activo"]:
        raise ValueError(f"La plantilla de mapeo {nombre!r} no existe o está inactiva.")
    try:
        return json.loads(descifrar_secreto(fila["config_cifrada"]))
    except Exception as error:  # noqa: BLE001
        raise ValueError(f"No se pudo descifrar la plantilla de mapeo {nombre!r}.") from error


def _procesar_correo(trabajo: dict, dsn: str) -> dict:
    """Revisa un buzón configurado y deja los adjuntos como trabajos de importación."""
    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    parametros = trabajo.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    config_id = parametros.get("config_id")
    resultado: dict[str, Any] | None = None
    try:
        if not config_id:
            raise ValueError("El trabajo de correo no indica el buzón.")
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            fila = con.execute(
                "SELECT id, nombre, tipo, activo, config_cifrada FROM canales_config WHERE id = %s AND tipo = 'imap'",
                (str(config_id),),
            ).fetchone()
            if not fila or not fila["activo"]:
                raise ValueError("El buzón de correo no existe o está inactivo.")
            config = json.loads(descifrar_secreto(fila["config_cifrada"]))
            resumen = correo.revisar_buzon(con, tenant_id, str(fila["id"]), config, bitacora=registrar_evento)
            resultado = {"nombre": fila["nombre"], **resumen}
            con.execute(
                """
                UPDATE canales_config
                   SET ultimo_sondeo_en = now(), ultimo_error = NULL, ultimos_mensajes = %s
                 WHERE id = %s
                """,
                (resumen["mensajes"], str(fila["id"])),
            )
        _marcar(dsn, tenant_id, trabajo_id, "terminado", progreso=100, resultado=resultado, error=None)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "terminado", "resultado": resultado, "error": None}
    except Exception as error:  # noqa: BLE001
        reintentable = isinstance(error, correo.ErrorCorreoReintentable)
        mensaje = (str(error) if reintentable else f"{type(error).__name__}: {error}")[:1000]
        if config_id:
            try:
                with psycopg.connect(dsn, row_factory=dict_row) as con:
                    con.execute("SET ROLE rol_app")
                    con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                    con.execute(
                        "UPDATE canales_config SET ultimo_sondeo_en = now(), ultimo_error = %s WHERE id = %s",
                        (mensaje[:500], str(config_id)),
                    )
            except Exception:  # noqa: BLE001
                pass
        if reintentable:
            return _aplazar(dsn, tenant_id, trabajo_id, mensaje)
        _marcar(dsn, tenant_id, trabajo_id, "fallido", progreso=0, resultado=None, error=mensaje)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "fallido", "resultado": None, "error": mensaje}


def encolar_correos(dsn: str | None = None, ahora: datetime | None = None) -> int:
    """Encola la revisión de los buzones activos cuyo intervalo ya venció."""
    dsn = _dsn(dsn)
    momento = ahora or datetime.now(timezone.utc)
    encolados = 0
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        filas = con.execute(
            """
            SELECT id, tenant_id, nombre, config_cifrada, ultimo_sondeo_en
              FROM canales_config
             WHERE tipo = 'imap' AND activo
             ORDER BY id
               FOR UPDATE SKIP LOCKED
            """
        ).fetchall()
        for fila in filas:
            try:
                config = json.loads(descifrar_secreto(fila["config_cifrada"]))
                intervalo = int(config.get("intervalo_segundos") or 300)
            except Exception:  # noqa: BLE001
                intervalo = 300
            ultimo = fila["ultimo_sondeo_en"]
            if ultimo is not None and (momento - ultimo).total_seconds() < intervalo:
                continue
            pendiente = con.execute(
                """
                SELECT 1 FROM trabajos
                 WHERE tenant_id = %s AND tipo = 'correo'
                   AND estado IN ('pendiente', 'procesando')
                   AND parametros->>'config_id' = %s
                 LIMIT 1
                """,
                (str(fila["tenant_id"]), str(fila["id"])),
            ).fetchone()
            if pendiente:
                continue
            con.execute(
                """
                INSERT INTO trabajos (tenant_id, tipo, origen, estado, parametros)
                VALUES (%s, 'correo', 'correo', 'pendiente', %s::jsonb)
                """,
                (str(fila["tenant_id"]), json.dumps({"config_id": str(fila["id"])}, ensure_ascii=False)),
            )
            encolados += 1
    return encolados


def _procesar_sat(trabajo: dict, dsn: str) -> dict:
    """Avanza un paso de una solicitud de descarga SAT/PAC."""
    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    parametros = trabajo.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    solicitud_id = parametros.get("solicitud_id")
    try:
        if not solicitud_id:
            raise ValueError("El trabajo SAT no indica la solicitud.")
        paso = sat.avanzar_solicitud(dsn, tenant_id, str(solicitud_id))
        estado = paso["job_estado"]
        _marcar(
            dsn, tenant_id, trabajo_id, estado,
            progreso=100 if estado == "terminado" else 0,
            resultado=paso.get("resultado"),
            error=paso.get("error"),
        )
        return {
            "id": trabajo_id,
            "tenant_id": tenant_id,
            "estado": estado,
            "resultado": paso.get("resultado"),
            "error": paso.get("error"),
        }
    except Exception as error:  # noqa: BLE001
        mensaje = f"{type(error).__name__}: {error}"[:1000]
        _marcar(dsn, tenant_id, trabajo_id, "fallido", progreso=0, resultado=None, error=mensaje)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "fallido", "resultado": None, "error": mensaje}


def encolar_sat(dsn: str | None = None, ahora: datetime | None = None) -> int:
    """Encola las solicitudes SAT activas cuya próxima revisión ya venció."""
    dsn = _dsn(dsn)
    momento = ahora or datetime.now(timezone.utc)
    encolados = 0
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        filas = con.execute(
            """
            SELECT id, tenant_id, creado_por
              FROM sat_solicitudes
             WHERE estado IN ('pendiente', 'en_proceso')
               AND (proxima_revision_en IS NULL OR proxima_revision_en <= %s)
             ORDER BY proxima_revision_en NULLS FIRST, creado_en
               FOR UPDATE SKIP LOCKED
            """,
            (momento,),
        ).fetchall()
        for fila in filas:
            pendiente = con.execute(
                """
                SELECT 1 FROM trabajos
                 WHERE tenant_id = %s AND tipo = 'sat_descarga'
                   AND estado IN ('pendiente', 'procesando')
                   AND parametros->>'solicitud_id' = %s
                 LIMIT 1
                """,
                (str(fila["tenant_id"]), str(fila["id"])),
            ).fetchone()
            if pendiente:
                continue
            con.execute(
                """
                INSERT INTO trabajos (tenant_id, usuario_id, tipo, origen, estado, parametros)
                VALUES (%s, %s, 'sat_descarga', 'sat', 'pendiente', %s::jsonb)
                """,
                (
                    str(fila["tenant_id"]),
                    str(fila["creado_por"]) if fila.get("creado_por") else None,
                    json.dumps({"solicitud_id": str(fila["id"])}, ensure_ascii=False),
                ),
            )
            encolados += 1
    return encolados


def _registrar_latido(dsn: str) -> None:
    """Publica el latido del worker para el panel de monitoreo (no crítico)."""
    try:
        import paneles

        paneles.registrar_latido(_dsn(dsn))
    except Exception as error:  # noqa: BLE001
        print(f"Worker: no se pudo registrar el latido del panel: {error}", file=sys.stderr, flush=True)


def _procesar_reproceso(trabajo: dict, dsn: str) -> dict:
    """Reprocesa una factura desde una etapa sin tocar XML ni ajustes manuales."""
    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    try:
        import paneles_control

        resultado = paneles_control.ejecutar_reproceso_trabajo(dsn, trabajo)
        _marcar(dsn, tenant_id, trabajo_id, "terminado", progreso=100, resultado=resultado, error=None)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "terminado", "resultado": resultado, "error": None}
    except almacen.ErrorAlmacen as error:
        return _aplazar(dsn, tenant_id, trabajo_id, str(error)[:1000])
    except Exception as error:  # noqa: BLE001
        mensaje = f"{type(error).__name__}: {error}"[:1000]
        _marcar(dsn, tenant_id, trabajo_id, "fallido", progreso=0, resultado=None, error=mensaje)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "fallido", "resultado": None, "error": mensaje}


def _entero_entorno(nombre: str, por_omision: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.environ.get(nombre, str(por_omision)))
    except (TypeError, ValueError):
        valor = por_omision
    return max(minimo, min(valor, maximo))


def recuperar_trabajos_atascados(
    dsn: str | None = None,
    ahora: datetime | None = None,
    timeout_segundos: int | None = None,
    max_intentos: int | None = None,
) -> dict:
    """Recupera trabajos que quedaron en ``procesando`` tras morir el worker.

    Un trabajo atorado más de ``timeout_segundos`` (variable
    ``AUDITORIA_TRABAJO_TIMEOUT_SEGUNDOS``, 900 por omisión) vuelve a
    ``pendiente`` para que otro worker lo reclame. Si ya alcanzó
    ``max_intentos`` (``AUDITORIA_TRABAJO_MAX_INTENTOS``, 3 por omisión), pasa
    a ``fallido`` con el motivo visible en vez de reintentarse sin fin.
    """
    dsn = _dsn(dsn)
    momento = ahora or datetime.now(timezone.utc)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    if timeout_segundos is None:
        timeout = _entero_entorno("AUDITORIA_TRABAJO_TIMEOUT_SEGUNDOS", 900, 1, 86400)
    else:
        timeout = max(1, int(timeout_segundos))
    if max_intentos is None:
        maximo = _entero_entorno("AUDITORIA_TRABAJO_MAX_INTENTOS", 3, 1, 50)
    else:
        maximo = max(1, int(max_intentos))
    corte = momento - timedelta(seconds=timeout)
    recuperados = 0
    fallidos = 0
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        filas = con.execute(
            """
            SELECT id, tenant_id, tipo, intentos
              FROM trabajos
             WHERE estado = 'procesando'
               AND iniciado_en IS NOT NULL
               AND iniciado_en <= %s
             ORDER BY iniciado_en
               FOR UPDATE SKIP LOCKED
            """,
            (corte,),
        ).fetchall()
        for fila in filas:
            if int(fila["intentos"] or 0) >= maximo:
                con.execute(
                    """
                    UPDATE trabajos
                       SET estado = 'fallido', progreso = 0, error = %s, terminado_en = %s
                     WHERE id = %s
                    """,
                    (f"Trabajo abandonado: superó {maximo} intento(s) sin terminar.", momento, fila["id"]),
                )
                registrar_evento(
                    con, fila["tenant_id"], None, "trabajo_abandonado",
                    {"trabajo_id": str(fila["id"]), "tipo": fila["tipo"], "intentos": int(fila["intentos"] or 0)},
                )
                fallidos += 1
            else:
                con.execute(
                    """
                    UPDATE trabajos
                       SET estado = 'pendiente', progreso = 0, iniciado_en = NULL,
                           terminado_en = NULL, error = %s
                     WHERE id = %s
                    """,
                    ("Recuperado tras interrupción del worker.", fila["id"]),
                )
                registrar_evento(
                    con, fila["tenant_id"], None, "trabajo_recuperado",
                    {"trabajo_id": str(fila["id"]), "tipo": fila["tipo"], "intentos": int(fila["intentos"] or 0)},
                )
                recuperados += 1
    return {"recuperados": recuperados, "fallidos": fallidos}


def _periodos_de_lote(lote) -> set[tuple[int, int]]:
    """Meses que tocan las facturas válidas de un lote importado."""
    periodos: set[tuple[int, int]] = set()
    for resultado in getattr(lote, "resultados", []) or []:
        factura = getattr(resultado, "factura", None)
        fecha = getattr(factura, "fecha", None) if factura is not None else None
        if hasattr(fecha, "year") and hasattr(fecha, "month"):
            periodos.add((int(fecha.year), int(fecha.month)))
    return periodos


def _preparar_contabilidad(dsn: str, tenant_id: str, periodos: set[tuple[int, int]]) -> list[dict]:
    """Sincroniza la cola de dudas contables de los meses recién importados.

    La usa el worker de Contabilidad después de guardar un lote (carga del
    escritorio, correo o descarga SAT con e.firma): las facturas quedan
    clasificadas por regla o esperando respuesta en la cola de dudas, sin que
    nadie tenga que preparar el periodo a mano.
    """
    import cola_contable

    preparados: list[dict] = []
    for anio, mes in sorted(periodos):
        try:
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                prep = cola_contable.preparar_periodo(con, tenant_id, anio, mes)
            preparados.append(
                {
                    "anio": anio,
                    "mes": mes,
                    "pendientes": prep.get("pendientes"),
                    "preguntas_abiertas": len(prep.get("preguntas_abiertas") or []),
                    "cola_en_cero": prep.get("cola_en_cero"),
                }
            )
        except Exception as error:  # noqa: BLE001
            preparados.append({"anio": anio, "mes": mes, "error": f"{type(error).__name__}: {error}"[:300]})
    return preparados


def procesar_trabajo(trabajo: dict, dsn: str | None = None) -> dict:
    """Procesa un trabajo ya reclamado. Nunca lanza: marca ``fallido`` y devuelve el detalle."""
    dsn = _dsn(dsn)
    if trabajo.get("tipo") == "correo":
        return _procesar_correo(trabajo, dsn)
    if trabajo.get("tipo") == "sat_descarga":
        return _procesar_sat(trabajo, dsn)
    if trabajo.get("tipo") == "reproceso_factura":
        return _procesar_reproceso(trabajo, dsn)
    tenant_id = str(trabajo["tenant_id"])
    trabajo_id = str(trabajo["id"])
    parametros = trabajo.get("parametros") or {}
    if isinstance(parametros, str):
        parametros = json.loads(parametros)
    observador = flujo.ObservadorFlujo(dsn, tenant_id, trabajo_id)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
            mapeo = _mapeo_de_trabajo(con, parametros)
        if not empresa:
            raise ValueError("La empresa del trabajo ya no existe.")
        with como_archivo(parametros.get("ruta_relativa", ""), parametros.get("sha256")) as ruta:
            lote = cargar(
                str(ruta),
                tenant_rfc=empresa["rfc"],
                usar_ia=bool(parametros.get("usar_ia", False)),
                mapeo=mapeo,
            )
            lote.origen = parametros.get("nombre_original") or ruta.name
        repo = Repositorio(dsn)
        resumen = guardar_lote(
            repo,
            tenant_id,
            lote,
            setup=Setup(),
            observador=observador,
            empresa_nombre=empresa.get("nombre") or empresa["rfc"],
        )
        resultado: dict[str, Any] = {
            "importacion_id": resumen["importacion_id"],
            "archivos": resumen["archivos"],
            "aceptados": resumen["aceptados"],
            "observados": resumen["observados"],
            "bloqueados": resumen["bloqueados"],
            "rechazados": resumen["rechazados"],
            "descartados": resumen["descartados"],
            "facturas_guardadas": resumen["facturas_guardadas"],
            "auditorias_guardadas": resumen["auditorias_guardadas"],
            "hallazgos_guardados": resumen["hallazgos_guardados"],
            "avisos_creados": resumen.get("avisos_creados", 0),
            "webhooks_encolados": resumen.get("webhooks_encolados", 0),
            "omitidos": lote.omitidos[:100],
            "tardias": resumen.get("tardias") or [],
            "sha256": parametros.get("sha256"),
        }
        if parametros.get("mapeo"):
            resultado["mapeo"] = parametros.get("mapeo")
        if es_contabilidad():
            # Contabilidad: tras importar, la cola de dudas de cada mes queda
            # lista para el fiscalista. Un fallo aquí no tumba la importación.
            try:
                preparados = _preparar_contabilidad(dsn, tenant_id, _periodos_de_lote(lote))
                if preparados:
                    resultado["contabilidad"] = preparados
            except Exception as error:  # noqa: BLE001
                resultado["contabilidad_error"] = f"{type(error).__name__}: {error}"[:300]
        else:
            # Un complemento posterior puede introducir un bloqueo en una factura
            # que ya estaba LISTO: se reaudita para que regrese a revisión.
            try:
                import paneles_control

                afectadas = sorted({
                    str(docto.uuid)
                    for resultado in lote.resultados
                    for complemento in (resultado.complementos or [])
                    for docto in (complemento.doctos or [])
                    if getattr(docto, "uuid", None)
                })
                if afectadas:
                    reauditadas = paneles_control.reauditar_facturas_afectadas(
                        dsn, tenant_id, afectadas, trabajo.get("usuario_id")
                    )
                    if reauditadas:
                        resultado["facturas_reauditadas_complemento"] = reauditadas
            except Exception as error:  # noqa: BLE001
                resultado["reauditoria_complemento_error"] = f"{type(error).__name__}: {error}"[:300]
            # Fuente de verdad: cada factura importada estrena su expediente con el
            # XML original, el recálculo, el estatus SAT y los pagos disponibles. Un
            # fallo aquí no debe tumbar la importación ya guardada.
            try:
                verificadas = verdad.verificar_importacion(dsn, tenant_id, resumen.get("importacion_id"))
                if verificadas:
                    resultado["verdad_expedientes"] = verificadas
            except Exception as error:  # noqa: BLE001
                resultado["verdad_error"] = f"{type(error).__name__}: {error}"[:300]
        observador.cerrar()
        _marcar(dsn, tenant_id, trabajo_id, "terminado", progreso=100, resultado=resultado, error=None)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "terminado", "resultado": resultado, "error": None}
    except almacen.ErrorAlmacen as error:
        # El original no se pudo leer, pero tampoco está perdido.
        observador.abortar()
        return _aplazar(dsn, tenant_id, trabajo_id, str(error)[:1000])
    except Exception as error:  # noqa: BLE001
        mensaje = f"{type(error).__name__}: {error}"[:1000]
        observador.abortar()
        observador.fallar(mensaje)
        _marcar(dsn, tenant_id, trabajo_id, "fallido", progreso=0, resultado=None, error=mensaje)
        return {"id": trabajo_id, "tenant_id": tenant_id, "estado": "fallido", "resultado": None, "error": mensaje}
    finally:
        observador.cerrar()


def procesar_siguiente(dsn: str | None = None, tenant_id: str | None = None) -> dict | None:
    """Reclama y procesa un trabajo pendiente. Devuelve None si la cola está vacía."""
    trabajo = reclamar_trabajo(dsn=dsn, tenant_id=tenant_id)
    if trabajo is None:
        return None
    return procesar_trabajo(trabajo, dsn=dsn)


def procesar_todos(dsn: str | None = None, tenant_id: str | None = None, limite: int = 100) -> list[dict]:
    resultados: list[dict] = []
    for _ in range(max(1, limite)):
        resultado = procesar_siguiente(dsn=dsn, tenant_id=tenant_id)
        if resultado is None:
            break
        resultados.append(resultado)
    return resultados


def _despachar_avisos_en_hilo(dsn: str | None = None, limite: int = 200) -> bool:
    """Despacha avisos en un hilo aparte para que un SMTP lento no frene la cola.

    Cada despacho reclama hasta 200 avisos y los agrupa por empresa y
    responsable en paquetes de `avisos_por_paquete` (25 por omisión), un correo
    con tabla por paquete.
    """
    global _AVISOS_HILO
    if es_contabilidad():
        return False
    with _AVISOS_LOCK:
        if _AVISOS_HILO is not None and _AVISOS_HILO.is_alive():
            return False

        def correr() -> None:
            try:
                enviados = flujo.despachar_avisos(dsn=dsn, limite=limite)
                if enviados["enviados"] or enviados["fallidos"] or enviados["omitidos"]:
                    print(
                        f"flujo: {enviados['enviados']} aviso(s) enviado(s) en "
                        f"{enviados.get('correos', 0)} paquete(s), {enviados['omitidos']} omitido(s), "
                        f"{enviados['fallidos']} fallido(s)",
                        flush=True,
                    )
            except Exception as error:  # noqa: BLE001
                print(f"Worker: no se pudieron despachar avisos: {error}", file=sys.stderr, flush=True)

        hilo = threading.Thread(target=correr, name="worker-avisos", daemon=True)
        _AVISOS_HILO = hilo
        hilo.start()
    return True


def _despachar_webhooks_en_hilo(dsn: str | None = None, limite: int = 50) -> bool:
    """Envía webhooks de salida en un hilo aparte para no frenar la cola."""
    global _WEBHOOKS_HILO
    if es_contabilidad():
        return False
    with _WEBHOOKS_LOCK:
        if _WEBHOOKS_HILO is not None and _WEBHOOKS_HILO.is_alive():
            return False

        def correr() -> None:
            try:
                enviados = webhooks.despachar_webhooks(dsn=dsn, limite=limite)
                if enviados["revisadas"]:
                    print(
                        f"webhooks: {enviados['enviados']} entregado(s), {enviados['reintentados']} para reintento, "
                        f"{enviados['fallidos']} fallido(s), {enviados['omitidos']} omitido(s)",
                        flush=True,
                    )
            except Exception as error:  # noqa: BLE001
                print(f"Worker: no se pudieron despachar webhooks: {error}", file=sys.stderr, flush=True)

        hilo = threading.Thread(target=correr, name="worker-webhooks", daemon=True)
        _WEBHOOKS_HILO = hilo
        hilo.start()
    return True


def ejecutar_pasadas_panel_si_pendientes(dsn: str | None = None, latido=None) -> None:
    """Corre la reauditoría de facturas LISTO históricas por bloques."""
    if es_contabilidad():
        return
    try:
        import paneles_control

        resumen = paneles_control.ejecutar_pasada_posterior_migracion(
            dsn or _dsn(None), latido=latido
        )
        if not resumen.get("omitida") and (
            resumen.get("revisadas") or resumen.get("regresos") or resumen.get("interrumpida")
        ):
            print(
                f"paneles: pasada histórica revisó {resumen.get('revisadas', 0)} factura(s), "
                f"registró {resumen.get('regresos', 0)} regreso(s)"
                + (f"; quedan {resumen.get('restantes', 0)} para la siguiente vuelta" if resumen.get("interrumpida") else ""),
                flush=True,
            )
    except Exception as error:  # noqa: BLE001
        print(f"Worker: no se pudo ejecutar la pasada de paneles: {error}", file=sys.stderr, flush=True)


def ejecutar_ciclo_segunda_revision_si_aplica(
    dsn: str | None = None, limite: int | None = None, latido=None
) -> None:
    """Inicia o pone al corriente la auditoría del sistema de la segunda revisión."""
    if es_contabilidad():
        return
    try:
        import paneles_control

        if limite is None:
            try:
                limite = int(os.environ.get("AUDITORIA_CICLO_SEGUNDA_REVISION_LIMITE", "100"))
            except ValueError:
                limite = 100
        resumen = paneles_control.ejecutar_ciclo_segunda_revision(
            dsn or _dsn(None), limite=limite, latido=latido
        )
        if resumen.get("auditadas"):
            print(
                f"paneles: segunda revisión auditó {resumen['auditadas']} factura(s) con el sistema"
                + (f"; quedan {resumen['restantes']} para la siguiente vuelta" if resumen.get("restantes") else ""),
                flush=True,
            )
    except Exception as error:  # noqa: BLE001
        print(f"Worker: no se pudo ejecutar el ciclo de segunda revisión: {error}", file=sys.stderr, flush=True)


def bucle(intervalo: float = 2.0, dsn: str | None = None) -> None:
    print(f"Worker de {NOMBRES[servicio_actual()]} escuchando trabajos...", flush=True)
    try:
        barrido = max(2.0, float(os.environ.get("AUDITORIA_CORREO_BARRIDO", "30")))
    except ValueError:
        barrido = 30.0
    try:
        ciclo_intervalo = max(2.0, float(os.environ.get("AUDITORIA_CICLO_SEGUNDA_REVISION_SEGUNDOS", "15")))
    except ValueError:
        ciclo_intervalo = 15.0
    ultimo_barrido = 0.0
    ultimo_ciclo = 0.0
    ultimo_latido_db = 0.0
    subir_originales.iniciar_en_hilo()

    def latir_en_lote() -> None:
        nonlocal ultimo_latido_db
        _latir()
        ahora = time.monotonic()
        if ahora - ultimo_latido_db >= 2.0:
            _registrar_latido(dsn or _dsn(None))
            ultimo_latido_db = ahora

    while True:
        _latir()
        _registrar_latido(dsn or _dsn(None))
        ultimo_latido_db = time.monotonic()
        try:
            if time.monotonic() - ultimo_barrido >= barrido:
                ultimo_barrido = time.monotonic()
                if not es_contabilidad():
                    try:
                        encolados = encolar_correos(dsn=dsn)
                        if encolados:
                            print(f"correo: {encolados} buzón(es) encolado(s) para revisión", flush=True)
                    except Exception as error:  # noqa: BLE001
                        print(f"Worker: no se pudieron encolar correos: {error}", file=sys.stderr, flush=True)
                try:
                    recuperacion = recuperar_trabajos_atascados(dsn=dsn)
                    if recuperacion["recuperados"] or recuperacion["fallidos"]:
                        print(
                            f"worker: {recuperacion['recuperados']} trabajo(s) recuperado(s), "
                            f"{recuperacion['fallidos']} fallido(s) por abandono",
                            flush=True,
                        )
                except Exception as error:  # noqa: BLE001
                    print(f"Worker: no se pudieron recuperar trabajos atorados: {error}", file=sys.stderr, flush=True)
                try:
                    programadas = sat.encolar_programadas(dsn=dsn)
                    if programadas:
                        print(f"sat: {programadas} descarga(s) mensual(es) programada(s)", flush=True)
                except Exception as error:  # noqa: BLE001
                    print(f"Worker: no se pudieron encolar descargas programadas: {error}", file=sys.stderr, flush=True)
                try:
                    encolados_sat = encolar_sat(dsn=dsn)
                    if encolados_sat:
                        print(f"sat: {encolados_sat} solicitud(es) de descarga encolada(s)", flush=True)
                except Exception as error:  # noqa: BLE001
                    print(f"Worker: no se pudieron encolar solicitudes SAT: {error}", file=sys.stderr, flush=True)
                ejecutar_pasadas_panel_si_pendientes(dsn, latido=latir_en_lote)
            # Un original que sólo está en el disco parecería perdido: la cola
            # espera a que termine la primera subida al almacén externo.
            preparado = subir_originales.listo()
            resultado = procesar_siguiente(dsn=dsn) if preparado else None
            # El ciclo de segunda revisión alterna con la cola: después de un
            # trabajo (o cuando la cola está vacía) avanza un lote limitado,
            # sin acaparar el hilo del worker.
            if time.monotonic() - ultimo_ciclo >= ciclo_intervalo:
                ultimo_ciclo = time.monotonic()
                ejecutar_ciclo_segunda_revision_si_aplica(dsn, latido=latir_en_lote)
            if resultado is None:
                _actualizar_estado(
                    ultimo_error=None if preparado else "La cola espera a que el almacén de originales esté listo."
                )
                time.sleep(intervalo)
            else:
                with _ESTADO_LOCK:
                    _ESTADO["trabajos_procesados"] = int(_ESTADO.get("trabajos_procesados") or 0) + 1
                _actualizar_estado(ultimo_error=None)
                print(
                    f"trabajo {resultado['id']} -> {resultado['estado']}"
                    + (f" ({resultado['error']})" if resultado.get("error") else ""),
                    flush=True,
                )
            try:
                _despachar_avisos_en_hilo(dsn=dsn, limite=200)
            except Exception as error:  # noqa: BLE001
                print(f"Worker: no se pudieron despachar avisos: {error}", file=sys.stderr, flush=True)
            try:
                _despachar_webhooks_en_hilo(dsn=dsn, limite=50)
            except Exception as error:  # noqa: BLE001
                print(f"Worker: no se pudieron despachar webhooks: {error}", file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            print("Worker detenido.", flush=True)
            return
        except Exception as error:  # noqa: BLE001
            mensaje = f"{type(error).__name__}: {error}"[:500]
            _actualizar_estado(ultimo_error=mensaje)
            print(f"Worker: error inesperado: {mensaje}", file=sys.stderr, flush=True)
            time.sleep(intervalo)


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Worker de la cola de trabajos de CFDI (Auditoría o Contabilidad).")
    analizador.add_argument("--una", action="store_true", help="Procesa un trabajo pendiente y termina")
    analizador.add_argument("--bucle", action="store_true", help="Corre en bucle (por omisión)")
    analizador.add_argument("--intervalo", type=float, default=float(os.environ.get("AUDITORIA_WORKER_INTERVALO", "2")))
    analizador.add_argument("--tenant", default=None, help="Limita a una empresa (UUID) para diagnóstico")
    opciones = analizador.parse_args(argv)
    if opciones.una:
        try:
            subir_originales.preparar()
        except (OSError, ValueError) as error:
            print(f"Almacén de originales: {error}", file=sys.stderr)
            return 1
        resultado = procesar_siguiente(tenant_id=opciones.tenant)
        if resultado is None:
            print("No hay trabajos pendientes.")
            return 0
        print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
        return 0 if resultado["estado"] == "terminado" else 1
    bucle(max(0.2, opciones.intervalo))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
