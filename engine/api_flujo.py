"""API del flujo en vivo de facturas, responsables y correo saliente.

Solo se monta en Auditoría CFDI. El escritorio consulta ``GET /api/v1/flujo``
cada segundo para mover las fichas por los nodos, ver los avisos generados y
el estado de entrega a cada responsable. Quien puede editar el directorio o la
configuración del correo saliente (SMTP o API HTTPS de Resend o Brevo) son
administrador y fiscalista.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import flujo

# Límite en memoria por usuario para el correo de prueba (5 envíos por hora
# por omisión). Evita usar /correo/probar como relay.
_PRUEBAS_CORREO: dict[str, deque[float]] = {}
_PRUEBAS_CORREO_LOCK = threading.Lock()
_PRUEBAS_CORREO_VENTANA = 3600.0


def _permitir_prueba_correo(clave: str) -> tuple[bool, int]:
    try:
        maximo = int(os.environ.get("AUDITORIA_CORREO_PRUEBAS_MAX", "5"))
    except (TypeError, ValueError):
        maximo = 5
    maximo = max(1, min(maximo, 100))
    ahora = time.monotonic()
    with _PRUEBAS_CORREO_LOCK:
        cola = _PRUEBAS_CORREO.setdefault(clave, deque())
        while cola and ahora - cola[0] >= _PRUEBAS_CORREO_VENTANA:
            cola.popleft()
        if len(cola) >= maximo:
            espera = max(1, int(_PRUEBAS_CORREO_VENTANA - (ahora - cola[0])) + 1)
            return False, espera
        cola.append(ahora)
        return True, 0


class ResponsableCambio(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    activo: bool = True


class CorreoEntrada(BaseModel):
    proveedor: str = Field(default="smtp", pattern="^(smtp|resend|brevo)$")
    host: str | None = Field(default=None, max_length=255)
    puerto: int | None = Field(default=None, ge=1, le=65535)
    usuario: str | None = Field(default=None, max_length=254)
    password: str | None = Field(default=None, max_length=500)
    remitente_nombre: str = Field(default="Auditoría CFDI", max_length=120)
    remitente_email: str = Field(min_length=3, max_length=254)
    seguridad: str = Field(default="ssl", pattern="^(ssl|starttls|ninguna)$")
    activo: bool = True
    avisos_por_paquete: int | None = Field(default=None, ge=1, le=100)


class PruebaEntrada(BaseModel):
    destinatario: str | None = Field(default=None, max_length=254)


def _iso(valor):
    return valor.isoformat() if hasattr(valor, "isoformat") else valor


def _entero(valor, defecto: int = 0) -> int:
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return defecto


def _contadores_etapa() -> dict:
    return {"total": 0, "ok": 0, "alerta": 0, "bloqueo": 0, "excepcion": 0, "omitido": 0, "error": 0}


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/flujo", tags=["flujo"])

    def _exigir_config(sesion: dict) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Tu rol es de solo lectura para esta operación.")

    def _validar_email_o_400(valor: str) -> str:
        try:
            return flujo.validar_email(valor)
        except flujo.ErrorFlujo as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.get("")
    def estado_flujo(
        sesion: dict = Depends(sesion_actual),
        limite_eventos: int = 160,
        limite_facturas: int = 30,
        limite_avisos: int = 80,
    ) -> dict:
        tenant_id = str(sesion["tenant_id"])
        limite_eventos = max(1, min(limite_eventos, 400))
        limite_facturas = max(1, min(limite_facturas, 100))
        limite_avisos = max(1, min(limite_avisos, 200))
        with conexion(tenant_id) as con:
            recientes = con.execute(
                """
                SELECT uuid_cfdi, max(id) AS ultimo_id
                  FROM flujo_eventos
                 WHERE tenant_id = %s AND uuid_cfdi IS NOT NULL
                 GROUP BY uuid_cfdi
                 ORDER BY ultimo_id DESC
                 LIMIT 200
                """,
                (tenant_id,),
            ).fetchall()
            uuids_recientes = [fila["uuid_cfdi"] for fila in recientes]
            etapas = {etapa: _contadores_etapa() for etapa in flujo.ETAPAS}
            if uuids_recientes:
                por_etapa = con.execute(
                    """
                    SELECT DISTINCT ON (uuid_cfdi, etapa) uuid_cfdi, etapa, estado
                      FROM flujo_eventos
                     WHERE tenant_id = %s AND uuid_cfdi = ANY(%s)
                     ORDER BY uuid_cfdi, etapa, id DESC
                    """,
                    (tenant_id, uuids_recientes),
                ).fetchall()
                for fila in por_etapa:
                    contador = etapas.get(fila["etapa"])
                    if contador is None:
                        continue
                    contador["total"] += 1
                    estado = fila["estado"]
                    if estado in contador:
                        contador[estado] += 1
            ultimos = []
            if uuids_recientes:
                ultimos = con.execute(
                    """
                    WITH ultimos AS (
                        SELECT DISTINCT ON (e.uuid_cfdi)
                               e.id, e.uuid_cfdi, e.etapa, e.estado, e.etiqueta, e.detalle,
                               e.trabajo_id, e.datos, e.creado_en
                          FROM flujo_eventos e
                         WHERE e.tenant_id = %s AND e.uuid_cfdi = ANY(%s)
                         ORDER BY e.uuid_cfdi, e.id DESC
                    )
                    SELECT u.*, f.nombre_emisor, f.rfc_emisor, f.total, f.moneda, f.fecha
                      FROM ultimos u
                      LEFT JOIN facturas f ON f.uuid_cfdi = u.uuid_cfdi
                     ORDER BY u.id DESC
                    """,
                    (tenant_id, uuids_recientes),
                ).fetchall()

            eventos = con.execute(
                """
                SELECT id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, trabajo_id, creado_en
                  FROM flujo_eventos
                 WHERE tenant_id = %s
                 ORDER BY id DESC
                 LIMIT %s
                """,
                (tenant_id, limite_eventos),
            ).fetchall()

            avisos_filas = con.execute(
                """
                SELECT a.id, a.uuid_cfdi, a.rol, a.destinatario, a.remitente, a.asunto, a.cuerpo, a.estado,
                       a.intentos, a.ultimo_error, a.creado_en, a.actualizado_en, a.enviado_en,
                       a.hallazgos, f.nombre_emisor, f.total, f.moneda
                  FROM flujo_avisos a
                  LEFT JOIN facturas f ON f.uuid_cfdi = a.uuid_cfdi
                 WHERE a.tenant_id = %s
                 ORDER BY a.id DESC
                 LIMIT %s
                """,
                (tenant_id, limite_avisos),
            ).fetchall()

            conteo_avisos = {
                fila["estado"]: int(fila["n"])
                for fila in con.execute(
                    "SELECT estado, count(*) AS n FROM flujo_avisos WHERE tenant_id = %s GROUP BY estado",
                    (tenant_id,),
                ).fetchall()
            }
            por_rol = con.execute(
                """
                SELECT rol, estado, count(*) AS n
                  FROM flujo_avisos
                 WHERE tenant_id = %s
                 GROUP BY rol, estado
                """,
                (tenant_id,),
            ).fetchall()
            ultimo_aviso = {
                fila["rol"]: fila["ultimo"]
                for fila in con.execute(
                    "SELECT rol, max(creado_en) AS ultimo FROM flujo_avisos WHERE tenant_id = %s GROUP BY rol",
                    (tenant_id,),
                ).fetchall()
            }
            directorio = flujo.directorio_efectivo(con, tenant_id)
            correo = flujo.config_correo_publica(con, tenant_id)

            trabajos = con.execute(
                """
                SELECT id, estado, progreso, parametros->>'nombre_original' AS nombre,
                       creado_en, iniciado_en
                  FROM trabajos
                 WHERE estado IN ('pendiente', 'procesando')
                 ORDER BY creado_en
                 LIMIT 20
                """
            ).fetchall()

        facturas = []
        for fila in ultimos:
            datos = fila.get("datos") or {}
            total = fila.get("total")
            facturas.append(
                {
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "nombre_emisor": fila.get("nombre_emisor") or datos.get("nombre_emisor") or "",
                    "rfc_emisor": fila.get("rfc_emisor") or datos.get("rfc_emisor") or "",
                    "total": str(total) if total is not None else str(datos.get("total") or ""),
                    "moneda": fila.get("moneda") or datos.get("moneda") or "MXN",
                    "fecha": _iso(fila.get("fecha")) or datos.get("fecha") or "",
                    "etapa": fila["etapa"],
                    "estado": fila["estado"],
                    "detalle": fila["detalle"],
                    "etiqueta": fila["etiqueta"],
                    "trabajo_id": str(fila["trabajo_id"]) if fila.get("trabajo_id") else None,
                    "actualizado_en": _iso(fila["creado_en"]),
                }
            )
        facturas = facturas[:limite_facturas]

        listas = sum(1 for f in ultimos if f["etapa"] == "dictamen" and f["estado"] in ("ok", "alerta"))
        excepciones = sum(1 for f in ultimos if f["etapa"] == "dictamen" and f["estado"] == "excepcion")
        errores = sum(1 for f in ultimos if f["etapa"] == "dictamen" and f["estado"] == "error")
        omitidas = sum(
            1 for f in ultimos
            if f["etapa"] == "lectura" and f["estado"] in ("omitido", "error")
        )
        en_proceso = sum(
            1 for f in ultimos
            if f["etapa"] != "dictamen" and not (f["etapa"] == "lectura" and f["estado"] in ("omitido", "error"))
        )

        avisos = []
        for fila in avisos_filas:
            total = fila.get("total")
            avisos.append(
                {
                    "id": fila["id"],
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "rol": fila["rol"],
                    "destinatario": fila["destinatario"],
                    "remitente": fila["remitente"],
                    "asunto": fila["asunto"],
                    "cuerpo": fila["cuerpo"],
                    "estado": fila["estado"],
                    "intentos": fila["intentos"],
                    "ultimo_error": fila["ultimo_error"],
                    "hallazgos": fila.get("hallazgos") or [],
                    "nombre_emisor": fila.get("nombre_emisor") or "",
                    "total": str(total) if total is not None else "",
                    "moneda": fila.get("moneda") or "MXN",
                    "creado_en": _iso(fila["creado_en"]),
                    "actualizado_en": _iso(fila["actualizado_en"]),
                    "enviado_en": _iso(fila["enviado_en"]),
                }
            )

        responsables = []
        for entrada in directorio:
            rol = entrada["rol"]
            contadores = {"enviados": 0, "pendientes": 0, "por_aprobar": 0, "fallidos": 0, "omitidos": 0, "total": 0}
            for fila in por_rol:
                if fila["rol"] != rol:
                    continue
                n = int(fila["n"])
                estado = fila["estado"]
                contadores["total"] += n
                if estado == "enviado":
                    contadores["enviados"] += n
                elif estado in ("pendiente", "enviando"):
                    contadores["pendientes"] += n
                elif estado == "por_aprobar":
                    contadores["por_aprobar"] += n
                elif estado == "fallido":
                    contadores["fallidos"] += n
                elif estado == "omitido":
                    contadores["omitidos"] += n
            responsables.append(
                {
                    **entrada,
                    "conteos": contadores,
                    "ultimo_aviso_en": _iso(ultimo_aviso.get(rol)),
                }
            )

        return {
            "servidor_ahora": datetime.now(timezone.utc).isoformat(),
            "ultimo_evento_id": eventos[0]["id"] if eventos else 0,
            "etapas": etapas,
            "facturas": facturas,
            "eventos": [
                {
                    "id": fila["id"],
                    "uuid_cfdi": fila["uuid_cfdi"],
                    "etapa": fila["etapa"],
                    "estado": fila["estado"],
                    "etiqueta": fila["etiqueta"],
                    "detalle": fila["detalle"],
                    "datos": fila.get("datos") or {},
                    "trabajo_id": str(fila["trabajo_id"]) if fila.get("trabajo_id") else None,
                    "creado_en": _iso(fila["creado_en"]),
                }
                for fila in eventos
            ],
            "resumen": {
                "recientes": len(ultimos),
                "en_proceso": en_proceso,
                "listas": listas,
                "excepciones": excepciones,
                "errores": errores,
                "omitidas": omitidas,
                "avisos_enviados": conteo_avisos.get("enviado", 0),
                "avisos_pendientes": conteo_avisos.get("pendiente", 0) + conteo_avisos.get("enviando", 0),
                "avisos_por_aprobar": conteo_avisos.get("por_aprobar", 0),
                "avisos_fallidos": conteo_avisos.get("fallido", 0),
                "avisos_omitidos": conteo_avisos.get("omitido", 0),
            },
            "avisos": avisos,
            "responsables": responsables,
            "correo": correo,
            "trabajos_activos": [
                {
                    "id": str(t["id"]),
                    "estado": t["estado"],
                    "progreso": t["progreso"],
                    "nombre": t.get("nombre") or "Archivo",
                    "creado_en": _iso(t["creado_en"]),
                    "iniciado_en": _iso(t["iniciado_en"]),
                }
                for t in trabajos
            ],
        }

    @router.patch("/responsables/{rol}")
    def actualizar_responsable(rol: str, entrada: ResponsableCambio, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_config(sesion)
        if rol not in flujo.ROLES_VALIDOS:
            raise HTTPException(status_code=404, detail="El área responsable no existe.")
        email = _validar_email_o_400(entrada.email)
        tenant_id = str(sesion["tenant_id"])
        base = flujo.DIRECTORIO_BASE[rol]
        with conexion(tenant_id) as con:
            con.execute(
                """
                INSERT INTO flujo_responsables (tenant_id, rol, nombre, email, activo, actualizado_por, actualizado_en)
                VALUES (%s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id, rol) DO UPDATE SET
                    nombre = EXCLUDED.nombre,
                    email = EXCLUDED.email,
                    activo = EXCLUDED.activo,
                    actualizado_por = EXCLUDED.actualizado_por,
                    actualizado_en = now()
                """,
                (tenant_id, rol, base["nombre"], email, bool(entrada.activo), sesion["usuario_id"]),
            )
            # Los avisos que aún no salen deben ir al correo actual del área.
            if entrada.activo:
                con.execute(
                    """
                    UPDATE flujo_avisos
                       SET destinatario = %s, proximo_intento_en = now(), actualizado_en = now()
                     WHERE tenant_id = %s AND rol = %s AND estado IN ('pendiente', 'por_aprobar')
                    """,
                    (email, tenant_id, rol),
                )
            bitacora(
                con,
                tenant_id,
                sesion["usuario_id"],
                "flujo_responsable_actualizado",
                {"rol": rol, "email": email, "activo": bool(entrada.activo)},
            )
        return {
            "ok": True,
            "rol": rol,
            "nombre": base["nombre"],
            "email": email,
            "activo": bool(entrada.activo),
            "es_ejemplo": flujo.es_email_de_ejemplo(email),
        }

    @router.post("/responsables/{rol}/reintentar")
    def reintentar_avisos(rol: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_config(sesion)
        if rol not in flujo.ROLES_VALIDOS:
            raise HTTPException(status_code=404, detail="El área responsable no existe.")
        tenant_id = str(sesion["tenant_id"])
        with conexion(tenant_id) as con:
            destino = next((d for d in flujo.directorio_efectivo(con, tenant_id) if d["rol"] == rol), None)
            if not destino or not destino["activo"]:
                raise HTTPException(status_code=409, detail="Activa primero el área responsable en el directorio.")
            config = flujo.leer_config_correo(con, tenant_id)
            sandbox_local = bool(
                config
                and (config.get("proveedor") or "smtp") == "smtp"
                and flujo.es_host_local(config.get("host"))
            )
            if not destino["email"] or (flujo.es_email_de_ejemplo(destino["email"]) and not sandbox_local):
                raise HTTPException(
                    status_code=409,
                    detail="El correo del responsable sigue siendo de ejemplo. Corrige la dirección antes de reintentar.",
                )
            filas = con.execute(
                """
                UPDATE flujo_avisos a
                   SET estado = 'pendiente', destinatario = %s, intentos = 0,
                       ultimo_error = NULL, reclamado_en = NULL, enviado_en = NULL,
                       proximo_intento_en = now(), actualizado_en = now()
                 WHERE a.tenant_id = %s AND a.rol = %s AND a.estado IN ('fallido', 'omitido')
                   AND NOT EXISTS (
                       SELECT 1 FROM flujo_avisos b
                        WHERE b.tenant_id = a.tenant_id
                          AND b.uuid_cfdi = a.uuid_cfdi
                          AND b.rol = a.rol
                          AND b.id <> a.id
                          AND b.estado <> 'fallido'
                   )
                RETURNING a.id
                """,
                (destino["email"], tenant_id, rol),
            ).fetchall()
            if filas:
                bitacora(
                    con,
                    tenant_id,
                    sesion["usuario_id"],
                    "flujo_avisos_reintentados",
                    {"rol": rol, "cantidad": len(filas), "destinatario": destino["email"]},
                )
        return {"ok": True, "rol": rol, "reintentados": len(filas)}

    @router.post("/responsables/{rol}/aprobar")
    def aprobar_avisos(rol: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Autoriza el envío de los avisos retenidos al proveedor."""
        _exigir_config(sesion)
        if rol not in flujo.ROLES_VALIDOS:
            raise HTTPException(status_code=404, detail="El área responsable no existe.")
        if rol != "proveedor":
            raise HTTPException(status_code=400, detail="Solo los avisos al proveedor requieren aprobación previa.")
        tenant_id = str(sesion["tenant_id"])
        with conexion(tenant_id) as con:
            destino = next((d for d in flujo.directorio_efectivo(con, tenant_id) if d["rol"] == rol), None)
            if not destino or not destino["activo"]:
                raise HTTPException(status_code=409, detail="Activa primero el área proveedor en el directorio.")
            filas = con.execute(
                """
                UPDATE flujo_avisos
                   SET estado = 'pendiente', destinatario = %s, proximo_intento_en = now(),
                       ultimo_error = NULL, actualizado_en = now()
                 WHERE tenant_id = %s AND rol = 'proveedor' AND estado = 'por_aprobar'
                RETURNING id
                """,
                (destino["email"], tenant_id),
            ).fetchall()
            if filas:
                bitacora(
                    con,
                    tenant_id,
                    sesion["usuario_id"],
                    "flujo_avisos_aprobados",
                    {"rol": rol, "cantidad": len(filas), "destinatario": destino["email"]},
                )
        return {"ok": True, "rol": rol, "aprobados": len(filas)}

    @router.put("/correo")
    def guardar_correo(entrada: CorreoEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_config(sesion)
        tenant_id = str(sesion["tenant_id"])
        with conexion(tenant_id) as con:
            try:
                correo = flujo.guardar_config_correo(
                    con,
                    tenant_id,
                    proveedor=entrada.proveedor,
                    host=entrada.host,
                    puerto=entrada.puerto,
                    usuario=entrada.usuario,
                    password=entrada.password,
                    remitente_nombre=entrada.remitente_nombre,
                    remitente_email=entrada.remitente_email,
                    seguridad=entrada.seguridad,
                    activo=entrada.activo,
                    usuario_id=sesion["usuario_id"],
                    avisos_por_paquete=entrada.avisos_por_paquete,
                )
            except flujo.ErrorFlujo as error:
                raise HTTPException(status_code=error.status, detail=error.mensaje) from error
            bitacora(
                con,
                tenant_id,
                sesion["usuario_id"],
                "flujo_correo_configurado",
                {
                    "proveedor": correo["proveedor"],
                    "host": correo["host"],
                    "puerto": correo["puerto"],
                    "usuario": correo.get("usuario") or None,
                    "remitente_email": correo["remitente_email"],
                    "seguridad": correo["seguridad"],
                    "activo": bool(correo["activo"]),
                    "avisos_por_paquete": correo["avisos_por_paquete"],
                    "password_actualizada": bool(entrada.password),
                },
            )
        return {"ok": True, "correo": correo}

    @router.post("/correo/probar")
    def probar_correo(entrada: PruebaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_config(sesion)
        tenant_id = str(sesion["tenant_id"])
        propio = _validar_email_o_400(sesion["email"])
        destinatario = _validar_email_o_400(entrada.destinatario or propio)
        if destinatario != propio:
            raise HTTPException(
                status_code=400,
                detail="El correo de prueba solo puede enviarse a tu propia cuenta. Para avisos a otras direcciones usa el directorio de responsables.",
            )
        with conexion(tenant_id) as con:
            config = flujo.config_correo_para_envio(con, tenant_id)
            if not config or not config.get("activo"):
                raise HTTPException(status_code=409, detail="Primero guarda y activa el correo saliente.")
            proveedor_config = (config.get("proveedor") or "smtp")
            sandbox_local = proveedor_config == "smtp" and flujo.es_host_local(config.get("host"))
            if flujo.es_email_de_ejemplo(destinatario) and not sandbox_local:
                raise HTTPException(
                    status_code=400,
                    detail="La dirección de prueba es de ejemplo y no puede recibir correo real. Escribe un correo verdadero.",
                )
            correo_publico = flujo.config_correo_publica(con, tenant_id)
        permitido, espera = _permitir_prueba_correo(f"{tenant_id}:{sesion['usuario_id']}")
        if not permitido:
            raise HTTPException(
                status_code=429,
                detail="Ya enviaste varios correos de prueba en la última hora. Espera antes de volver a intentarlo.",
                headers={"Retry-After": str(espera)},
            )
        asunto = f"[Auditoría CFDI] Correo de prueba · {sesion.get('empresa_nombre') or sesion['empresa_rfc']}"
        proveedor_publico = (correo_publico.get("proveedor") or "smtp")
        if proveedor_publico in flujo.PROVEEDORES_HTTPS:
            detalle_envio = f"Proveedor: {flujo.PROVEEDORES_HTTPS[proveedor_publico]['nombre']} (API HTTPS)\n"
        else:
            detalle_envio = f"Servidor: {correo_publico.get('host')}:{correo_publico.get('puerto')}\n"
        cuerpo = (
            "Hola:\n\n"
            "Este es un correo de prueba enviado por el sistema de auditoría de facturas.\n"
            "Si lo recibiste, la configuración del correo saliente funciona y los avisos a los "
            "responsables podrán enviarse.\n\n"
            f"Remitente configurado: {correo_publico.get('remitente_email')}\n"
            f"{detalle_envio}"
            "Auditoría\n"
        )
        try:
            message_id = flujo.enviar_correo(config, destinatario, asunto, cuerpo)
        except flujo.ErrorFlujo as error:
            raise HTTPException(status_code=400, detail=error.mensaje) from error
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=flujo.mensaje_error_correo(error)) from error
        with conexion(tenant_id) as con:
            bitacora(
                con,
                tenant_id,
                sesion["usuario_id"],
                "flujo_correo_prueba",
                {"destinatario": destinatario, "ok": True, "message_id": message_id},
            )
        return {"ok": True, "destinatario": destinatario, "message_id": message_id}

    return router
