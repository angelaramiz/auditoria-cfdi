"""Bóveda de secretos sensibles (M5): FIEL, CIEC y llaves del PAC.

El contenido nunca se devuelve por la API ni se registra en bitácora: solo se
guarda cifrado en sobre híbrido post-cuántico. Guardar o borrar exige un token
de autorización temporal (X-Autorizacion) de la acción sensible correspondiente.
"""

from __future__ import annotations

import base64
import hashlib
import json

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

import fiel as modulo_fiel
from boveda import boveda

TIPOS_BOVEDA = ("fiel", "ciec", "pac_llaves")
ACCION_GUARDAR = {"fiel": "fiel:reemplazar", "ciec": "ciec:cambiar", "pac_llaves": "pac:llaves"}
ACCION_BORRAR = {"fiel": "fiel:baja", "ciec": "ciec:cambiar", "pac_llaves": "pac:llaves"}
MAXIMO_BYTES = 512 * 1024
MAXIMO_FIEL_BYTES = 512 * 1024


class SecretoEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    contenido_base64: str = Field(min_length=1)
    metadata: dict = Field(default_factory=dict)


class FielEntrada(BaseModel):
    """e.firma desde el escritorio. La contraseña no se registra ni se devuelve."""

    cer_base64: str = Field(min_length=1)
    key_base64: str = Field(min_length=1)
    password: str = Field(default="")


def huella_archivos_fiel(cer: bytes, key: bytes) -> str:
    """SHA-256 de la pareja .cer + separador + .key (sin la contraseña).

    Es la huella que se ata a la autorización temporal y la que se guarda en
    metadatos y bitácora; nunca incluye la contraseña ni el paquete cifrado.
    """
    return hashlib.sha256(cer + b"\x00" + key).hexdigest()


def _decodificar_archivo(valor: str, nombre: str) -> bytes:
    try:
        datos = base64.b64decode(valor, validate=True)
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"El archivo {nombre} no viene en base64 válido.") from error
    if not datos:
        raise HTTPException(status_code=400, detail=f"El archivo {nombre} está vacío.")
    if len(datos) > MAXIMO_FIEL_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"El archivo {nombre} supera el tamaño máximo de 512 KB.",
        )
    return datos


def _mensaje_fiel(error: modulo_fiel.ErrorFiel) -> str:
    texto = str(error)
    bajo = texto.lower()
    if "no corresponde al certificado" in bajo:
        return "El archivo .key no corresponde al certificado .cer."
    if "contraseña" in bajo:
        return "La contraseña de la llave privada .key es incorrecta."
    if "vencida" in bajo:
        return texto
    if "todavía no es válida" in bajo:
        return texto
    if "x.509" in bajo:
        return "El archivo .cer no es un certificado X.509 válido."
    if "faltan" in bajo:
        return "Falta el certificado .cer o la llave privada .key."
    return texto or "No se pudo validar la e.firma."


def crear_router(conexion, bitacora, sesion_actual, consumir_token) -> APIRouter:
    router = APIRouter(prefix="/api/v1/boveda")

    def _meta(f: dict) -> dict:
        return {
            "id": str(f["id"]),
            "tipo": f["tipo"],
            "nombre": f["nombre"],
            "huella_sha256": f["huella_sha256"],
            "tamano": f["tamano"],
            "metadata": f["metadata"] or {},
            "creado_en": f["creado_en"].isoformat(),
            "actualizado_en": f["actualizado_en"].isoformat(),
        }

    @router.get("/secretos")
    def listar_secretos(sesion: dict = Depends(sesion_actual)) -> dict:
        if sesion["rol"] not in ("administrador", "auditor"):
            raise HTTPException(status_code=403, detail="Solo administradores y auditores ven la bóveda.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                "SELECT id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en "
                "FROM secretos_boveda ORDER BY tipo"
            ).fetchall()
        return {"secretos": [_meta(f) for f in filas]}

    @router.put("/secretos/{tipo}")
    def guardar_secreto(
        tipo: str,
        entrada: SecretoEntrada,
        x_autorizacion: str | None = Header(default=None, alias="X-Autorizacion"),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista pueden guardar secretos de la bóveda.")
        if tipo not in TIPOS_BOVEDA:
            raise HTTPException(status_code=400, detail="Tipo de secreto inválido. Usa fiel, ciec o pac_llaves.")
        if tipo == "fiel":
            raise HTTPException(
                status_code=400,
                detail="La e.firma se carga desde el escritorio con PUT /api/v1/boveda/fiel y validación del certificado.",
            )
        if not isinstance(entrada.metadata, dict):
            raise HTTPException(status_code=400, detail="La metadata debe ser un objeto JSON.")
        try:
            datos = base64.b64decode(entrada.contenido_base64, validate=True)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="contenido_base64 no es base64 válido.") from error
        if not datos:
            raise HTTPException(status_code=400, detail="El secreto está vacío.")
        if len(datos) > MAXIMO_BYTES:
            raise HTTPException(status_code=413, detail="El secreto supera el tamaño máximo de la bóveda.")
        try:
            cifrado = boveda().cifrar(datos)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="No se pudo cifrar el secreto en la bóveda.") from error
        huella = hashlib.sha256(datos).hexdigest()
        accion = ACCION_GUARDAR[tipo]
        with conexion(sesion["tenant_id"]) as con:
            autorizacion_id = consumir_token(con, sesion, x_autorizacion, accion, f"boveda:{tipo}")
            fila = con.execute(
                """
                INSERT INTO secretos_boveda
                    (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata, creado_por)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (tenant_id, tipo) DO UPDATE SET
                    nombre = EXCLUDED.nombre,
                    huella_sha256 = EXCLUDED.huella_sha256,
                    tamano = EXCLUDED.tamano,
                    contenido_cifrado = EXCLUDED.contenido_cifrado,
                    metadata = EXCLUDED.metadata,
                    actualizado_en = now()
                RETURNING id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en
                """,
                (
                    str(sesion["tenant_id"]),
                    tipo,
                    entrada.nombre.strip(),
                    huella,
                    len(datos),
                    cifrado,
                    json.dumps(entrada.metadata, ensure_ascii=False),
                    sesion["usuario_id"],
                ),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "secreto_boveda_guardado",
                {
                    "tipo": tipo,
                    "nombre": fila["nombre"],
                    "huella_sha256": huella,
                    "tamano": len(datos),
                    "autorizacion_id": str(autorizacion_id),
                },
            )
        return {"secreto": _meta(fila)}

    def _meta_fiel(f: dict | None) -> dict | None:
        if not f:
            return None
        meta = f.get("metadata") or {}
        return {
            "nombre": f["nombre"],
            "huella_sha256": f["huella_sha256"],
            "tamano": f["tamano"],
            "rfc": meta.get("rfc"),
            "titular": meta.get("titular"),
            "numero_certificado": meta.get("numero_certificado"),
            "vigente_desde": meta.get("vigente_desde"),
            "vigente_hasta": meta.get("vigente_hasta"),
            "cargado_desde": meta.get("cargado_desde", "escritorio"),
            "actualizado_en": f["actualizado_en"].isoformat() if f.get("actualizado_en") else None,
            "creado_en": f["creado_en"].isoformat() if f.get("creado_en") else None,
        }

    @router.get("/fiel")
    def obtener_fiel(sesion: dict = Depends(sesion_actual)) -> dict:
        """Metadatos de la e.firma de la empresa; nunca devuelve contenido."""
        if sesion["rol"] not in ("administrador", "fiscalista", "auditor"):
            raise HTTPException(status_code=403, detail="Solo administrador, fiscalista o auditor consultan la e.firma.")
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                "SELECT tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en "
                "FROM secretos_boveda WHERE tipo = 'fiel'"
            ).fetchone()
        return {
            "fiel": _meta_fiel(fila),
            "puede_cargar": sesion["rol"] in ("administrador", "fiscalista"),
        }

    @router.put("/fiel")
    def guardar_fiel(
        entrada: FielEntrada,
        x_autorizacion: str | None = Header(default=None, alias="X-Autorizacion"),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        """Valida y guarda la e.firma desde el escritorio con autorización de otro administrador.

        El orden es deliberado: se valida el token atado a la huella de los
        archivos, se valida el certificado/llave/contraseña/vigencia/RFC antes
        de cifrar y guardar, y todo ocurre en una transacción. Si algo falla o
        la autorización no sirve, la e.firma anterior queda intacta. El
        contenido cifrado nunca se devuelve ni se registra en bitácora.
        """
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista pueden cargar la e.firma.")
        cer = _decodificar_archivo(entrada.cer_base64, ".cer")
        key = _decodificar_archivo(entrada.key_base64, ".key")
        if len(entrada.password) > 512:
            raise HTTPException(status_code=400, detail="La contraseña de la llave .key es demasiado larga.")
        huella = huella_archivos_fiel(cer, key)
        with conexion(sesion["tenant_id"]) as con:
            empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(sesion["tenant_id"]),)).fetchone()
            if not empresa:
                raise HTTPException(status_code=404, detail="La empresa de la sesión no existe.")
            rfc_empresa = str(empresa["rfc"]).strip().upper()
            autorizacion_id = consumir_token(
                con, sesion, x_autorizacion, "fiel:reemplazar", "boveda:fiel", huella
            )
            try:
                credencial = modulo_fiel.cargar_fiel(cer, key, entrada.password)
            except modulo_fiel.ErrorFiel as error:
                raise HTTPException(status_code=400, detail=_mensaje_fiel(error)) from error
            if credencial.rfc != rfc_empresa:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"La e.firma es de otra empresa: el certificado pertenece a {credencial.rfc} "
                        f"y la empresa de la sesión es {rfc_empresa}."
                    ),
                )
            paquete = credencial.a_paquete()
            try:
                cifrado = boveda().cifrar(paquete)
            except Exception as error:  # noqa: BLE001
                raise HTTPException(status_code=500, detail="No se pudo cifrar la e.firma en la bóveda.") from error
            metadata = {
                "rfc": credencial.rfc,
                "titular": credencial.titular,
                "numero_certificado": credencial.numero_serie,
                "vigente_desde": credencial.vigente_desde.isoformat(),
                "vigente_hasta": credencial.vigente_hasta.isoformat(),
                "cargado_desde": "escritorio",
                "huella_archivos_sha256": huella,
                "autorizacion_id": str(autorizacion_id),
            }
            fila = con.execute(
                """
                INSERT INTO secretos_boveda
                    (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata, creado_por)
                VALUES (%s, 'fiel', %s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (tenant_id, tipo) DO UPDATE SET
                    nombre = EXCLUDED.nombre,
                    huella_sha256 = EXCLUDED.huella_sha256,
                    tamano = EXCLUDED.tamano,
                    contenido_cifrado = EXCLUDED.contenido_cifrado,
                    metadata = EXCLUDED.metadata,
                    creado_por = EXCLUDED.creado_por,
                    actualizado_en = now()
                RETURNING id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en
                """,
                (
                    str(sesion["tenant_id"]),
                    f"e.firma {credencial.rfc}",
                    huella,
                    len(paquete),
                    cifrado,
                    json.dumps(metadata, ensure_ascii=False),
                    sesion["usuario_id"],
                ),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "secreto_boveda_guardado",
                {
                    "tipo": "fiel",
                    "nombre": fila["nombre"],
                    "huella_sha256": huella,
                    "tamano": len(paquete),
                    "rfc": credencial.rfc,
                    "titular": credencial.titular,
                    "vigente_hasta": credencial.vigente_hasta.isoformat(),
                    "empresa_rfc": rfc_empresa,
                    "origen": "escritorio",
                    "autorizacion_id": str(autorizacion_id),
                },
            )
        return {"fiel": _meta_fiel(dict(fila)), "secreto": _meta(fila)}

    @router.get("/fiel/solicitudes")
    def listar_solicitudes_fiel(sesion: dict = Depends(sesion_actual)) -> dict:
        """Solicitudes de cambio de e.firma recientes para la bandeja de aprobación."""
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista ven las solicitudes de e.firma.")
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(
                """
                SELECT a.*, u.email AS solicitante_email, u.nombre AS solicitante_nombre,
                       ap.email AS aprobador_email, ap.nombre AS aprobador_nombre
                  FROM autorizaciones a
                  LEFT JOIN usuarios u ON u.id = a.usuario_id
                  LEFT JOIN usuarios ap ON ap.id = a.aprobada_por
                 WHERE a.accion = 'fiel:reemplazar' AND a.recurso = 'boveda:fiel'
                   AND a.creada_en > now() - interval '24 hours'
                 ORDER BY a.creada_en DESC
                 LIMIT 50
                """
            ).fetchall()
        solicitudes = []
        for a in filas:
            propia = str(a["usuario_id"]) == str(sesion["usuario_id"])
            solicitudes.append({
                "id": str(a["id"]),
                "estado": a["estado"],
                "huella": a.get("huella"),
                "proposito": a.get("proposito"),
                "solicitante": {
                    "id": str(a["usuario_id"]) if a.get("usuario_id") else None,
                    "email": a.get("solicitante_email"),
                    "nombre": a.get("solicitante_nombre"),
                },
                "aprobador": (
                    {
                        "id": str(a["aprobada_por"]) if a.get("aprobada_por") else None,
                        "email": a.get("aprobador_email"),
                        "nombre": a.get("aprobador_nombre"),
                    }
                    if a.get("aprobada_por") else None
                ),
                "creada_en": a["creada_en"].isoformat() if a.get("creada_en") else None,
                "expira_en": a["expira_en"].isoformat() if a.get("expira_en") else None,
                "aprobada_en": a["aprobada_en"].isoformat() if a.get("aprobada_en") else None,
                "es_propia": propia,
                "puede_aprobar": (
                    a["estado"] == "espera_aprobacion"
                    and sesion["rol"] == "administrador"
                    and not propia
                ),
            })
        return {"solicitudes": solicitudes}

    @router.delete("/secretos/{tipo}")
    def borrar_secreto(
        tipo: str,
        x_autorizacion: str | None = Header(default=None, alias="X-Autorizacion"),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista pueden borrar secretos de la bóveda.")
        if tipo not in TIPOS_BOVEDA:
            raise HTTPException(status_code=400, detail="Tipo de secreto inválido. Usa fiel, ciec o pac_llaves.")
        accion = ACCION_BORRAR[tipo]
        with conexion(sesion["tenant_id"]) as con:
            existe = con.execute("SELECT 1 FROM secretos_boveda WHERE tipo = %s", (tipo,)).fetchone()
            if not existe:
                raise HTTPException(status_code=404, detail="No hay secreto guardado de ese tipo.")
            autorizacion_id = consumir_token(con, sesion, x_autorizacion, accion, f"boveda:{tipo}")
            con.execute("DELETE FROM secretos_boveda WHERE tipo = %s", (tipo,))
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "secreto_boveda_borrado",
                {"tipo": tipo, "autorizacion_id": str(autorizacion_id)},
            )
        return {"ok": True, "tipo": tipo}

    return router
