"""Canales de entrada M4: claves por empresa e ingesta firmada (API/webhook).

El cuerpo se firma con HMAC-SHA256 sobre los bytes exactos del request usando
la parte secreta de la clave. La clave se muestra una sola vez; en la base solo
queda su SHA-256. Un envío con firma inválida o clave desconocida no entra a la
cola: queda en cuarentena con su motivo.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from collections import deque
from uuid import UUID, uuid4  # noqa: F401  (compatibilidad con pruebas que parchean)

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

import almacen
import correo
from boveda import boveda, descifrar_secreto
from cargador import clasificar
from contrato_ingesta import recibir_archivo
from tabular import ErrorMapeo, detectar_tabla, leer_csv, leer_xlsx, normalizar_mapeo

_PRUEBAS_IMAP: dict[str, deque[float]] = {}
_PRUEBAS_IMAP_LOCK = threading.Lock()
_PRUEBAS_IMAP_VENTANA = 3600.0


def _permitir_prueba_imap(clave: str) -> tuple[bool, int]:
    try:
        maximo = int(os.environ.get("AUDITORIA_IMAP_PRUEBAS_MAX", "5"))
    except (TypeError, ValueError):
        maximo = 5
    maximo = max(1, min(maximo, 50))
    ahora = time.monotonic()
    with _PRUEBAS_IMAP_LOCK:
        cola = _PRUEBAS_IMAP.setdefault(clave, deque())
        while cola and ahora - cola[0] >= _PRUEBAS_IMAP_VENTANA:
            cola.popleft()
        if len(cola) >= maximo:
            espera = max(1, int(_PRUEBAS_IMAP_VENTANA - (ahora - cola[0])) + 1)
            return False, espera
        cola.append(ahora)
        return True, 0


class ClaveEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)


class ConfigEntrada(BaseModel):
    id: UUID | None = None
    tipo: str = Field(pattern="^(imap|excel_mapeo|webhook)$")
    nombre: str = Field(min_length=1, max_length=80)
    config: dict
    conservar_password: bool = False
    activo: bool | None = None


class VistaPreviaEntrada(BaseModel):
    nombre_archivo: str = Field(min_length=1, max_length=200)
    contenido_base64: str = Field(min_length=1)
    mapeo: dict | None = None


def _huella(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _firma_hex(secreto: str, cuerpo: bytes) -> str:
    return hmac.new(secreto.encode("utf-8"), cuerpo, hashlib.sha256).hexdigest()


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/canales")

    def _admin(sesion: dict) -> None:
        if sesion["rol"] != "administrador":
            raise HTTPException(status_code=403, detail="Solo un administrador administra los canales.")

    @router.post("/claves", status_code=201)
    def crear_clave(entrada: ClaveEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] != "administrador":
            raise HTTPException(status_code=403, detail="Solo un administrador puede crear claves de canal.")
        prefijo = "ac_" + secrets.token_hex(4)
        clave = f"{prefijo}.{secrets.token_urlsafe(32)}"
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO claves_canal (tenant_id, nombre, prefijo, clave_hash, creada_por)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, nombre, prefijo, creado_en
                """,
                (str(sesion["tenant_id"]), entrada.nombre.strip(), prefijo, _huella(clave), sesion["usuario_id"]),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "clave_canal_creada",
                {"clave_id": str(fila["id"]), "nombre": fila["nombre"], "prefijo": prefijo},
            )
        return {
            "id": str(fila["id"]),
            "nombre": fila["nombre"],
            "prefijo": fila["prefijo"],
            "clave": clave,
            "creado_en": fila["creado_en"].isoformat(),
            "aviso": "Esta clave se muestra una sola vez; guárdala en el gestor de secretos.",
        }

    @router.get("/claves")
    def listar_claves(sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] != "administrador":
            raise HTTPException(status_code=403, detail="Solo un administrador puede ver las claves de canal.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                "SELECT id, nombre, prefijo, activa, creado_en, ultimo_uso_en FROM claves_canal ORDER BY creado_en DESC"
            ).fetchall()
        return {
            "claves": [
                {
                    "id": str(f["id"]),
                    "nombre": f["nombre"],
                    "prefijo": f["prefijo"],
                    "activa": f["activa"],
                    "creado_en": f["creado_en"].isoformat(),
                    "ultimo_uso_en": f["ultimo_uso_en"].isoformat() if f["ultimo_uso_en"] else None,
                }
                for f in filas
            ]
        }

    @router.delete("/claves/{clave_id}")
    def revocar_clave(clave_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] != "administrador":
            raise HTTPException(status_code=403, detail="Solo un administrador puede revocar claves de canal.")
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                "UPDATE claves_canal SET activa = false WHERE id = %s RETURNING id, prefijo, nombre",
                (clave_id,),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Clave de canal no encontrada.")
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "clave_canal_revocada",
                {"clave_id": str(fila["id"]), "prefijo": fila["prefijo"]},
            )
        return {"ok": True, "id": str(fila["id"]), "activa": False}

    @router.get("/cuarentena")
    def listar_cuarentena(sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "auditor"):
            raise HTTPException(status_code=403, detail="Solo administradores y auditores ven la cuarentena.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute("SELECT * FROM listar_cuarentena(%s)", (str(sesion["tenant_id"]),)).fetchall()
        return {
            "cuarentena": [
                {
                    "id": str(f["id"]),
                    "prefijo": f["prefijo"],
                    "motivo": f["motivo"],
                    "nombre_archivo": f["nombre_archivo"],
                    "sha256": f["sha256"],
                    "bytes": f["bytes"],
                    "origen": f["origen"],
                    "recibido_en": f["recibido_en"].isoformat(),
                }
                for f in filas
            ]
        }

    # --- configuración cifrada de canales (IMAP, mapeo de Excel, webhook) ---
    def _config_publica_imap(cifrada: str | None) -> dict:
        """Campos no secretos del buzón para mostrarlos y editarlos en el escritorio."""
        try:
            datos = json.loads(descifrar_secreto(cifrada)) if cifrada else {}
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(datos, dict):
            return {}
        publica: dict = {}
        # El usuario del buzón no sale en la lista (igual que la contraseña):
        # el escritorio lo pide de nuevo al editar.
        for campo in (
            "host", "puerto", "seguridad", "autenticacion", "carpeta",
            "remitentes_permitidos", "mapeo", "intervalo_segundos", "max_mensajes",
        ):
            if campo in datos:
                publica[campo] = datos[campo]
        if isinstance(datos.get("password"), str) and datos.get("password"):
            publica["password_configurada"] = True
        oauth = datos.get("oauth2")
        if isinstance(oauth, dict):
            if oauth.get("proveedor"):
                publica["oauth2_proveedor"] = oauth.get("proveedor")
            if oauth.get("refresh_token") or oauth.get("access_token"):
                publica["oauth_configurado"] = True
        return publica

    def _meta_config(f: dict) -> dict:
        return {
            "id": str(f["id"]),
            "tipo": f["tipo"],
            "nombre": f["nombre"],
            "activo": f["activo"],
            "ultimo_sondeo_en": f["ultimo_sondeo_en"].isoformat() if f.get("ultimo_sondeo_en") else None,
            "ultimo_error": f.get("ultimo_error"),
            "ultimos_mensajes": f.get("ultimos_mensajes") or 0,
            "creado_en": f["creado_en"].isoformat(),
            "actualizado_en": f["actualizado_en"].isoformat(),
            "config": _config_publica_imap(f.get("config_cifrada")) if f["tipo"] == "imap" else None,
        }

    @router.get("/configuracion")
    def listar_configuracion(sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven la configuración de canales.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                """
                SELECT id, tipo, nombre, activo, creado_en, actualizado_en,
                       ultimo_sondeo_en, ultimo_error, ultimos_mensajes, config_cifrada
                  FROM canales_config ORDER BY tipo, nombre
                """
            ).fetchall()
        return {"configuraciones": [_meta_config(f) for f in filas]}

    @router.put("/configuracion")
    def guardar_configuracion(entrada: ConfigEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista editan la configuración de canales.")
        config_a_guardar: dict = entrada.config
        if entrada.tipo == "excel_mapeo":
            try:
                config_a_guardar = normalizar_mapeo(entrada.config)
            except ErrorMapeo as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        elif entrada.tipo == "imap":
            config_bruta = dict(entrada.config) if isinstance(entrada.config, dict) else entrada.config
            if (
                entrada.conservar_password
                and isinstance(config_bruta, dict)
                and not config_bruta.get("password")
                and (config_bruta.get("autenticacion") or "password") == "password"
            ):
                # Conservar la contraseña guardada solo si el destino (host,
                # puerto, usuario y seguridad) no cambia; así no se reenvía a
                # otro servidor.
                with conexion(sesion["tenant_id"]) as con:
                    if entrada.id is not None:
                        previa = con.execute(
                            "SELECT config_cifrada FROM canales_config WHERE id = %s AND tipo = 'imap'",
                            (str(entrada.id),),
                        ).fetchone()
                    else:
                        previa = con.execute(
                            "SELECT config_cifrada FROM canales_config WHERE tenant_id = %s AND tipo = 'imap' AND nombre = %s",
                            (str(sesion["tenant_id"]), entrada.nombre.strip()),
                        ).fetchone()
                if not previa:
                    raise HTTPException(status_code=400, detail="No hay una contraseña guardada para este buzón; escríbela.")
                try:
                    anterior = json.loads(descifrar_secreto(previa["config_cifrada"]))
                except Exception as error:  # noqa: BLE001
                    raise HTTPException(status_code=400, detail="La contraseña guardada no se pudo leer; escríbela de nuevo.") from error
                seg_ant = anterior.get("seguridad") or "ssl"
                seg_nueva = (config_bruta.get("seguridad") or "ssl")
                puerto_def_ant = 993 if seg_ant == "ssl" else (1143 if seg_ant == "ninguna" else 143)
                puerto_def_nue = 993 if seg_nueva == "ssl" else (1143 if seg_nueva == "ninguna" else 143)
                mismo_destino = (
                    anterior.get("autenticacion") == "password"
                    and bool(anterior.get("password"))
                    and str(anterior.get("host") or "").strip().lower() == str(config_bruta.get("host") or "").strip().lower()
                    and int(anterior.get("puerto") or puerto_def_ant) == int(config_bruta.get("puerto") or puerto_def_nue)
                    and str(anterior.get("usuario") or "").strip() == str(config_bruta.get("usuario") or "").strip()
                    and seg_ant == seg_nueva
                )
                if not mismo_destino:
                    raise HTTPException(
                        status_code=400,
                        detail="Si cambias servidor, puerto, usuario o seguridad del buzón, vuelve a escribir la contraseña.",
                    )
                config_bruta["password"] = anterior["password"]
            try:
                config_a_guardar = correo.validar_config_imap(config_bruta)
            except correo.ErrorCorreo as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        try:
            cifrada = boveda().cifrar_texto(json.dumps(config_a_guardar, ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=400, detail="La configuración no se pudo cifrar ni serializar.") from error
        nombre = entrada.nombre.strip()
        with conexion(sesion["tenant_id"]) as con:
            if entrada.id is not None:
                actual = con.execute(
                    "SELECT id, tipo, nombre, activo FROM canales_config WHERE id = %s FOR UPDATE",
                    (str(entrada.id),),
                ).fetchone()
                if not actual:
                    raise HTTPException(status_code=404, detail="Configuración de canal no encontrada.")
                if actual["tipo"] != entrada.tipo:
                    raise HTTPException(status_code=400, detail="El tipo de configuración no coincide con el que se edita.")
                choque = con.execute(
                    "SELECT id FROM canales_config WHERE tenant_id = %s AND tipo = %s AND nombre = %s AND id <> %s",
                    (str(sesion["tenant_id"]), entrada.tipo, nombre, str(entrada.id)),
                ).fetchone()
                if choque:
                    raise HTTPException(status_code=409, detail="Ya existe una configuración con ese nombre.")
                nuevo_activo = actual["activo"] if entrada.activo is None else entrada.activo
                fila = con.execute(
                    """
                    UPDATE canales_config
                       SET nombre = %s, config_cifrada = %s, activo = %s, actualizado_en = now()
                     WHERE id = %s
                    RETURNING id, tipo, nombre, activo, creado_en, actualizado_en,
                              ultimo_sondeo_en, ultimo_error, ultimos_mensajes
                    """,
                    (nombre, cifrada, nuevo_activo, str(entrada.id)),
                ).fetchone()
                detalle_bitacora = {
                    "config_id": str(fila["id"]), "tipo": entrada.tipo, "nombre": fila["nombre"],
                    "nombre_anterior": actual["nombre"], "edicion": True,
                }
            else:
                fila = con.execute(
                    """
                    INSERT INTO canales_config (tenant_id, tipo, nombre, config_cifrada, activo)
                    VALUES (%s, %s, %s, %s, COALESCE(%s, true))
                    ON CONFLICT (tenant_id, tipo, nombre) DO UPDATE
                       SET config_cifrada = EXCLUDED.config_cifrada,
                           activo = COALESCE(%s, canales_config.activo),
                           actualizado_en = now()
                    RETURNING id, tipo, nombre, activo, creado_en, actualizado_en,
                              ultimo_sondeo_en, ultimo_error, ultimos_mensajes
                    """,
                    (str(sesion["tenant_id"]), entrada.tipo, nombre, cifrada, entrada.activo, entrada.activo),
                ).fetchone()
                detalle_bitacora = {
                    "config_id": str(fila["id"]), "tipo": entrada.tipo, "nombre": fila["nombre"],
                }
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "canal_config_guardada",
                detalle_bitacora,
            )
        fila_publica = dict(fila)
        fila_publica["config_cifrada"] = cifrada
        return {"configuracion": _meta_config(fila_publica)}

    @router.delete("/configuracion/{config_id}")
    def borrar_configuracion(config_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista editan la configuración de canales.")
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                "DELETE FROM canales_config WHERE id = %s RETURNING id, tipo, nombre", (config_id,)
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Configuración de canal no encontrada.")
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "canal_config_borrada",
                {"config_id": str(fila["id"]), "tipo": fila["tipo"], "nombre": fila["nombre"]},
            )
        return {"ok": True, "id": str(fila["id"])}

    def _letra_columna(indice: int) -> str:
        letras = ""
        while indice > 0:
            indice, resto = divmod(indice - 1, 26)
            letras = chr(65 + resto) + letras
        return letras

    @router.post("/mapeo/probar")
    def probar_mapeo(entrada: VistaPreviaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        """Vista previa de un Excel/CSV con o sin plantilla de mapeo, sin guardar nada."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista prueban plantillas de mapeo.")
        try:
            datos = base64.b64decode(entrada.contenido_base64, validate=True)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="El contenido base64 no es válido.") from error
        if not datos:
            raise HTTPException(status_code=400, detail="El archivo está vacío.")
        if len(datos) > almacen.maximo_bytes():
            raise HTTPException(status_code=413, detail=almacen.texto_maximo())
        if entrada.mapeo is not None:
            try:
                normalizar_mapeo(entrada.mapeo)
            except ErrorMapeo as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        clase = clasificar(entrada.nombre_archivo, datos)
        if clase not in ("excel", "csv"):
            raise HTTPException(status_code=400, detail="La vista previa solo aplica a Excel (.xlsx) y CSV.")
        try:
            hojas = leer_xlsx(datos) if clase == "excel" else [leer_csv(datos)]
        except (ValueError, KeyError) as error:
            raise HTTPException(status_code=400, detail=f"No se pudo abrir la hoja de cálculo: {error}") from error
        try:
            tabla = detectar_tabla(hojas, mapeo=entrada.mapeo)
        except ErrorMapeo as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if tabla is None:
            raise HTTPException(
                status_code=400,
                detail="No se reconoció una fila de encabezados. Prueba con una plantilla de mapeo.",
            )
        return {
            "hoja": tabla.hoja,
            "hojas": [hoja.nombre for hoja in hojas],
            "fila_cabecera": tabla.fila_cabecera,
            "columnas": {campo: _letra_columna(col) for campo, col in sorted(tabla.columnas.items())},
            "campos": sorted(tabla.columnas),
            "total_filas": len(tabla.filas),
            "numeros": tabla.numeros[:5],
            "vista_previa": tabla.filas[:5],
            "ignoradas": tabla.ignoradas[:10],
        }

    @router.get("/mapeo/{nombre}")
    def ver_mapeo(nombre: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Devuelve la plantilla de columnas (no es secreto) para editarla en el escritorio."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven las plantillas de mapeo.")
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                SELECT id, tipo, nombre, activo, creado_en, actualizado_en,
                       ultimo_sondeo_en, ultimo_error, ultimos_mensajes, config_cifrada
                  FROM canales_config
                 WHERE tipo = 'excel_mapeo' AND nombre = %s
                """,
                (nombre.strip(),),
            ).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Plantilla de mapeo no encontrada.")
        try:
            mapeo = json.loads(descifrar_secreto(fila["config_cifrada"]))
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="La plantilla de mapeo no se pudo descifrar.") from error
        return {"configuracion": {**_meta_config(fila), "mapeo": mapeo}}

    def _trabajo_correo_publico(fila: dict) -> dict:
        parametros = fila.get("parametros") or {}
        if isinstance(parametros, str):
            parametros = json.loads(parametros)
        return {
            "id": str(fila["id"]),
            "tipo": fila["tipo"],
            "origen": fila.get("origen") or "escritorio",
            "estado": fila["estado"],
            "progreso": fila["progreso"],
            "parametros": parametros,
            "resultado": fila.get("resultado"),
            "error": fila.get("error"),
            "intentos": fila["intentos"],
            "usuario_id": str(fila["usuario_id"]) if fila.get("usuario_id") else None,
            "creado_en": fila["creado_en"].isoformat() if fila.get("creado_en") else None,
            "iniciado_en": fila["iniciado_en"].isoformat() if fila.get("iniciado_en") else None,
            "terminado_en": fila["terminado_en"].isoformat() if fila.get("terminado_en") else None,
        }

    @router.post("/correo/{config_id}/probar")
    def probar_buzon(config_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        """Prueba conexión, TLS y autenticación de un buzón sin leer mensajes."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista prueban buzones de correo.")
        with conexion(sesion["tenant_id"]) as con:
            buzon = con.execute(
                "SELECT id, nombre, config_cifrada FROM canales_config WHERE id = %s AND tipo = 'imap' AND activo",
                (config_id,),
            ).fetchone()
        if not buzon:
            raise HTTPException(status_code=404, detail="Buzón de correo no encontrado o inactivo.")
        try:
            config = json.loads(descifrar_secreto(buzon["config_cifrada"]))
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="La configuración del buzón no se pudo descifrar.") from error
        permitido, espera = _permitir_prueba_imap(f"{sesion['tenant_id']}:{config_id}")
        if not permitido:
            raise HTTPException(
                status_code=429,
                detail="Ya probaste este buzón varias veces en la última hora. Espera antes de volver a intentarlo.",
                headers={"Retry-After": str(espera)},
            )
        try:
            datos = correo.validar_config_imap(config)
            with correo.abrir_buzon_imap(datos) as cliente_imap:
                uids = cliente_imap.buscar_no_leidos()
        except correo.ErrorCorreo as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        except Exception as error:  # noqa: BLE001
            raise HTTPException(
                status_code=502,
                detail="No se pudo probar el buzón. Revisa el servidor, el puerto, la seguridad y las credenciales.",
            ) from error
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "correo_buzon_prueba",
                {"config_id": str(buzon["id"]), "nombre": buzon["nombre"], "ok": True},
            )
        return {
            "ok": True,
            "config_id": str(buzon["id"]),
            "nombre": buzon["nombre"],
            "mensajes_no_leidos": len(uids[: int(datos.get("max_mensajes") or correo.MAX_MENSAJES)]),
        }

    @router.post("/correo/{config_id}/revisar", status_code=202)
    def revisar_correo(config_id: str, respuesta: Response, sesion: dict = Depends(sesion_actual)) -> dict:
        """Encola una revisión del buzón; si ya hay una pendiente, devuelve esa."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista revisan buzones de correo.")
        with conexion(sesion["tenant_id"]) as con:
            buzon = con.execute(
                "SELECT id, nombre FROM canales_config WHERE id = %s AND tipo = 'imap' AND activo",
                (config_id,),
            ).fetchone()
            if not buzon:
                raise HTTPException(status_code=404, detail="Buzón de correo no encontrado o inactivo.")
            existente = con.execute(
                """
                SELECT * FROM trabajos
                 WHERE tipo = 'correo' AND estado IN ('pendiente', 'procesando')
                   AND parametros->>'config_id' = %s
                 ORDER BY creado_en DESC LIMIT 1
                """,
                (str(config_id),),
            ).fetchone()
            if existente:
                respuesta.status_code = 200
                return {"duplicado": True, "trabajo": _trabajo_correo_publico(existente)}
            fila = con.execute(
                """
                INSERT INTO trabajos (tenant_id, usuario_id, tipo, origen, estado, parametros)
                VALUES (%s, %s, 'correo', 'correo', 'pendiente', %s::jsonb)
                RETURNING *
                """,
                (
                    str(sesion["tenant_id"]),
                    sesion["usuario_id"],
                    json.dumps({"config_id": str(config_id)}, ensure_ascii=False),
                ),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "correo_revision_encolada",
                {"config_id": str(config_id), "nombre": buzon["nombre"], "trabajo_id": str(fila["id"])},
            )
        return {"duplicado": False, "trabajo": _trabajo_correo_publico(fila)}

    @router.get("/correo/{config_id}/mensajes")
    def listar_mensajes_correo(config_id: str, limite: int = 50, sesion: dict = Depends(sesion_actual)) -> dict:
        """Correos que el worker ya revisó en el buzón, con su remitente, adjuntos y resultado."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven los correos del buzón.")
        limite = max(1, min(int(limite), 200))

        def _lista(valor) -> list:
            if isinstance(valor, list):
                return valor
            if isinstance(valor, str):
                try:
                    datos = json.loads(valor)
                except ValueError:
                    return []
                return datos if isinstance(datos, list) else []
            return []

        with conexion(sesion["tenant_id"]) as con:
            inicio_log = time.perf_counter()
            buzon = con.execute(
                "SELECT id, nombre FROM canales_config WHERE id = %s AND tipo = 'imap'",
                (config_id,),
            ).fetchone()
            if not buzon:
                raise HTTPException(status_code=404, detail="Buzón de correo no encontrado.")
            filas = con.execute(
                """
                SELECT id, uid, message_id, remitente, asunto, fecha_correo, tamano, estado, motivo,
                       detalle, adjuntos, encolados, duplicados, rechazados, facturas, rechazos, revisado_en
                  FROM correo_mensajes
                 WHERE config_id = %s
                 ORDER BY revisado_en DESC, id DESC
                 LIMIT %s
                """,
                (str(buzon["id"]), limite),
            ).fetchall()
            total = con.execute(
                "SELECT count(*) AS n FROM correo_mensajes WHERE config_id = %s",
                (str(buzon["id"]),),
            ).fetchone()["n"]
        print(
            f"GET /api/v1/canales/correo/{config_id}/mensajes filas={len(filas)} total={total} "
            f"limite={limite} duracion_ms={(time.perf_counter() - inicio_log) * 1000:.1f}",
            file=sys.stderr, flush=True,
        )
        return {
            "buzon": {"id": str(buzon["id"]), "nombre": buzon["nombre"]},
            "total": int(total or 0),
            "mensajes": [
                {
                    "id": str(f["id"]),
                    "uid": f["uid"],
                    "message_id": f["message_id"],
                    "remitente": f["remitente"],
                    "asunto": f["asunto"],
                    "fecha_correo": f["fecha_correo"].isoformat() if f.get("fecha_correo") else None,
                    "tamano": f["tamano"],
                    "estado": f["estado"],
                    "motivo": f["motivo"],
                    "detalle": f["detalle"],
                    "adjuntos": _lista(f["adjuntos"]),
                    "encolados": f["encolados"] or 0,
                    "duplicados": f["duplicados"] or 0,
                    "rechazados": f["rechazados"] or 0,
                    "facturas": _lista(f["facturas"]),
                    "rechazos": _lista(f["rechazos"]),
                    "revisado_en": f["revisado_en"].isoformat() if f.get("revisado_en") else None,
                }
                for f in filas
            ],
        }

    async def _ingerir(
        request: Request,
        respuesta: Response,
        x_auditoria_clave: str | None,
        x_auditoria_firma: str | None,
        requerir_firma: bool,
    ) -> dict:
        crudo = await request.body()
        if len(crudo) > (almacen.maximo_bytes() * 4 // 3) + 65536:
            raise HTTPException(status_code=413, detail="El cuerpo supera el tamaño máximo permitido.")
        cuerpo = None
        try:
            cuerpo = json.loads(crudo.decode("utf-8")) if crudo else None
        except Exception:  # noqa: BLE001
            cuerpo = None
        nombre_meta = "archivo"
        origen = "api"
        if isinstance(cuerpo, dict):
            nombre_meta = str(cuerpo.get("nombre_archivo") or cuerpo.get("nombre") or "archivo")[:200] or "archivo"
            origen = str(cuerpo.get("origen") or "api")[:40] or "api"
        sha_crudo = hashlib.sha256(crudo).hexdigest()

        clave_txt = (x_auditoria_clave or "").strip()
        prefijo = clave_txt.split(".", 1)[0][:80] if "." in clave_txt else (clave_txt[:80] or None)
        tenant_id = None
        clave_id = None

        if not clave_txt or "." not in clave_txt:
            with conexion() as con:
                con.execute(
                    "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
                    (None, prefijo, "clave_ausente_o_mal_formada", nombre_meta, sha_crudo, len(crudo), origen),
                )
            raise HTTPException(status_code=401, detail="Clave de canal ausente o mal formada.")

        huella = _huella(clave_txt)
        with conexion() as con:
            resuelta = con.execute("SELECT resolver_clave_canal(%s, %s) AS tenant_id", (prefijo, huella)).fetchone()
        tenant_id = resuelta["tenant_id"] if resuelta else None
        if not tenant_id:
            with conexion() as con:
                con.execute(
                    "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
                    (None, prefijo, "clave_desconocida_o_revocada", nombre_meta, sha_crudo, len(crudo), origen),
                )
            raise HTTPException(status_code=401, detail="Clave de canal desconocida o revocada.")

        secreto = clave_txt.split(".", 1)[1]
        firma_recibida = (x_auditoria_firma or "").strip().lower()
        if firma_recibida.startswith("sha256="):
            firma_recibida = firma_recibida[7:]
        firma_esperada = _firma_hex(secreto, crudo)

        resultado: dict | None = None
        error: tuple[int, str] | None = None

        with conexion(tenant_id) as con:
            clave = con.execute(
                "SELECT id, nombre, prefijo, activa FROM claves_canal WHERE prefijo = %s AND clave_hash = %s AND activa",
                (prefijo, huella),
            ).fetchone()
            if not clave:
                con.execute(
                    "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
                    (None, prefijo, "clave_desconocida_o_revocada", nombre_meta, sha_crudo, len(crudo), origen),
                )
                error = (401, "Clave de canal desconocida o revocada.")
            elif requerir_firma and not hmac.compare_digest(firma_recibida, firma_esperada):
                con.execute(
                    "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
                    (tenant_id, clave["prefijo"], "firma_invalida", nombre_meta, sha_crudo, len(crudo), origen),
                )
                bitacora(
                    con, tenant_id, None, "cuarentena_canal",
                    {"prefijo": clave["prefijo"], "motivo": "firma_invalida", "nombre": nombre_meta},
                )
                error = (401, "Firma del canal inválida; el envío quedó en cuarentena.")
            else:
                clave_id = str(clave["id"])
                datos = None
                try:
                    if not isinstance(cuerpo, dict):
                        raise ValueError("El cuerpo debe ser JSON.")
                    contenido_b64 = cuerpo.get("contenido_base64")
                    if not isinstance(contenido_b64, str) or not contenido_b64:
                        raise ValueError("Falta contenido_base64.")
                    datos = base64.b64decode(contenido_b64, validate=True)
                    if not datos:
                        raise ValueError("El archivo está vacío.")
                    if len(datos) > almacen.maximo_bytes():
                        raise ValueError(almacen.texto_maximo())
                except Exception as exc:  # noqa: BLE001
                    con.execute(
                        "SELECT registrar_cuarentena(%s, %s, %s, %s, %s, %s, %s)",
                        (tenant_id, clave["prefijo"], "carga_invalida", nombre_meta, sha_crudo, len(crudo), origen),
                    )
                    bitacora(
                        con, tenant_id, None, "cuarentena_canal",
                        {"prefijo": clave["prefijo"], "motivo": "carga_invalida", "detalle": str(exc)[:200]},
                    )
                    datos = None
                    error = (400, f"Carga inválida por el canal: {exc}")

                mapeo_nombre: str | None = None
                if datos is not None:
                    bruto_mapeo = cuerpo.get("mapeo") if isinstance(cuerpo, dict) else None
                    if bruto_mapeo not in (None, ""):
                        if not isinstance(bruto_mapeo, str) or not bruto_mapeo.strip() or len(bruto_mapeo.strip()) > 80:
                            error = (400, "El nombre de la plantilla de mapeo es inválido.")
                        else:
                            mapeo_nombre = bruto_mapeo.strip()
                            plantilla = con.execute(
                                """
                                SELECT 1 FROM canales_config
                                 WHERE tipo = 'excel_mapeo' AND nombre = %s AND activo
                                """,
                                (mapeo_nombre,),
                            ).fetchone()
                            if not plantilla:
                                error = (404, f"Plantilla de mapeo no encontrada: {mapeo_nombre}.")
                                mapeo_nombre = None

                if datos is not None and error is None:
                    try:
                        contexto = {"clave_id": clave_id, "prefijo": clave["prefijo"]}
                        if mapeo_nombre:
                            contexto["mapeo"] = mapeo_nombre
                        resultado = await run_in_threadpool(
                            recibir_archivo,
                            con,
                            tenant_id,
                            nombre_meta,
                            datos,
                            origen=origen,
                            usar_ia=bool(cuerpo.get("usar_ia", False)),
                            extra_parametros={"clave_id": clave_id, "mapeo": mapeo_nombre},
                            contexto=contexto,
                            bitacora=bitacora,
                        )
                        con.execute("UPDATE claves_canal SET ultimo_uso_en = now() WHERE id = %s", (clave["id"],))
                    except ValueError as exc:
                        error = (400, str(exc))
                    except OSError as exc:
                        # Al salir con excepción no queda nada a medias en la base.
                        raise HTTPException(
                            status_code=503,
                            detail="No se pudo guardar el archivo original; no se importó nada. Inténtalo de nuevo.",
                        ) from exc

        if error is not None:
            raise HTTPException(status_code=error[0], detail=error[1])
        if resultado and resultado.get("duplicado"):
            respuesta.status_code = 200
        return resultado or {}

    @router.post("/ingesta", status_code=202)
    async def ingesta_api(
        request: Request,
        respuesta: Response,
        x_auditoria_clave: str | None = Header(default=None, alias="X-Auditoria-Clave"),
    ) -> dict:
        return await _ingerir(request, respuesta, x_auditoria_clave, None, False)

    @router.post("/webhook", status_code=202)
    async def ingesta_webhook(
        request: Request,
        respuesta: Response,
        x_auditoria_clave: str | None = Header(default=None, alias="X-Auditoria-Clave"),
        x_auditoria_firma: str | None = Header(default=None, alias="X-Auditoria-Firma"),
    ) -> dict:
        return await _ingerir(request, respuesta, x_auditoria_clave, x_auditoria_firma, True)

    return router
