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
import secrets
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

import almacen
from boveda import boveda, descifrar_secreto
from cargador import clasificar
from tabular import ErrorMapeo, detectar_tabla, leer_csv, leer_xlsx, normalizar_mapeo


class ClaveEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)


class ConfigEntrada(BaseModel):
    tipo: str = Field(pattern="^(imap|excel_mapeo|webhook)$")
    nombre: str = Field(min_length=1, max_length=80)
    config: dict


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
    def _meta_config(f: dict) -> dict:
        return {
            "id": str(f["id"]),
            "tipo": f["tipo"],
            "nombre": f["nombre"],
            "activo": f["activo"],
            "creado_en": f["creado_en"].isoformat(),
            "actualizado_en": f["actualizado_en"].isoformat(),
        }

    @router.get("/configuracion")
    def listar_configuracion(sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven la configuración de canales.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                "SELECT id, tipo, nombre, activo, creado_en, actualizado_en FROM canales_config ORDER BY tipo, nombre"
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
        try:
            cifrada = boveda().cifrar_texto(json.dumps(config_a_guardar, ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=400, detail="La configuración no se pudo cifrar ni serializar.") from error
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO canales_config (tenant_id, tipo, nombre, config_cifrada)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, tipo, nombre) DO UPDATE
                   SET config_cifrada = EXCLUDED.config_cifrada, activo = true, actualizado_en = now()
                RETURNING id, tipo, nombre, activo, creado_en, actualizado_en
                """,
                (str(sesion["tenant_id"]), entrada.tipo, entrada.nombre.strip(), cifrada),
            ).fetchone()
            bitacora(
                con, sesion["tenant_id"], sesion["usuario_id"], "canal_config_guardada",
                {"config_id": str(fila["id"]), "tipo": entrada.tipo, "nombre": fila["nombre"]},
            )
        return {"configuracion": _meta_config(fila)}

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
            raise HTTPException(status_code=413, detail="El archivo supera el tamaño máximo permitido.")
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
                SELECT id, tipo, nombre, activo, creado_en, actualizado_en, config_cifrada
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
                        raise ValueError("El archivo supera el tamaño máximo.")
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
                    sha = hashlib.sha256(datos).hexdigest()
                    existente = con.execute(
                        """
                        SELECT id, estado FROM trabajos
                        WHERE sha256 = %s AND estado IN ('pendiente', 'procesando', 'terminado')
                        ORDER BY creado_en DESC LIMIT 1
                        """,
                        (sha,),
                    ).fetchone()
                    if existente:
                        con.execute("UPDATE claves_canal SET ultimo_uso_en = now() WHERE id = %s", (clave["id"],))
                        bitacora(
                            con, tenant_id, None, "archivo_canal_duplicado",
                            {"clave_id": clave_id, "sha256": sha, "trabajo_id": str(existente["id"]), "origen": origen},
                        )
                        resultado = {
                            "duplicado": True,
                            "via": "trabajo",
                            "trabajo_id": str(existente["id"]),
                            "estado": existente["estado"],
                            "sha256": sha,
                        }
                    else:
                        previa = con.execute(
                            """
                            SELECT importacion_id, nombre, estado, creado_en
                            FROM importacion_archivos WHERE sha256 = %s
                            ORDER BY creado_en DESC LIMIT 1
                            """,
                            (sha,),
                        ).fetchone()
                        if previa:
                            con.execute("UPDATE claves_canal SET ultimo_uso_en = now() WHERE id = %s", (clave["id"],))
                            bitacora(
                                con, tenant_id, None, "archivo_canal_duplicado",
                                {"clave_id": clave_id, "sha256": sha, "importacion_id": str(previa["importacion_id"]), "origen": origen},
                            )
                            resultado = {
                                "duplicado": True,
                                "via": "importacion",
                                "importacion_id": str(previa["importacion_id"]),
                                "archivo": previa["nombre"],
                                "estado": previa["estado"],
                                "sha256": sha,
                            }
                        else:
                            trabajo_id = uuid4()
                            try:
                                meta = almacen.guardar(str(tenant_id), str(trabajo_id), nombre_meta, datos)
                            except ValueError as exc:
                                error = (400, str(exc))
                            if error is None:
                                parametros = {
                                    "ruta_relativa": meta["ruta_relativa"],
                                    "nombre_original": meta["nombre_original"],
                                    "sha256": sha,
                                    "tamano": meta["tamano"],
                                    "usar_ia": bool(cuerpo.get("usar_ia", False)),
                                    "canal": origen,
                                    "clave_id": clave_id,
                                }
                                if mapeo_nombre:
                                    parametros["mapeo"] = mapeo_nombre
                                fila = con.execute(
                                    """
                                    INSERT INTO trabajos
                                        (id, tenant_id, usuario_id, tipo, estado, parametros, sha256, origen)
                                    VALUES (%s, %s, NULL, 'importacion', 'pendiente', %s::jsonb, %s, %s)
                                    RETURNING *
                                    """,
                                    (str(trabajo_id), str(tenant_id), json.dumps(parametros, ensure_ascii=False), sha, origen),
                                ).fetchone()
                                con.execute("UPDATE claves_canal SET ultimo_uso_en = now() WHERE id = %s", (clave["id"],))
                                bitacora(
                                    con, tenant_id, None, "archivo_canal",
                                    {
                                        "clave_id": clave_id,
                                        "prefijo": clave["prefijo"],
                                        "trabajo_id": str(trabajo_id),
                                        "nombre": meta["nombre_original"],
                                        "sha256": sha,
                                        "bytes": meta["tamano"],
                                        "origen": origen,
                                        **({"mapeo": mapeo_nombre} if mapeo_nombre else {}),
                                    },
                                )
                                resultado = {
                                    "duplicado": False,
                                    "trabajo": {
                                        "id": str(fila["id"]),
                                        "tipo": fila["tipo"],
                                        "estado": fila["estado"],
                                        "origen": origen,
                                        "parametros": {
                                            "nombre_original": meta["nombre_original"],
                                            "sha256": sha,
                                            "bytes": meta["tamano"],
                                            **({"mapeo": mapeo_nombre} if mapeo_nombre else {}),
                                        },
                                    },
                                }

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
