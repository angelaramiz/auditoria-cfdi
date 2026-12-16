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

from boveda import boveda

TIPOS_BOVEDA = ("fiel", "ciec", "pac_llaves")
ACCION_GUARDAR = {"fiel": "fiel:reemplazar", "ciec": "ciec:cambiar", "pac_llaves": "pac:llaves"}
ACCION_BORRAR = {"fiel": "fiel:baja", "ciec": "ciec:cambiar", "pac_llaves": "pac:llaves"}
MAXIMO_BYTES = 512 * 1024


class SecretoEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    contenido_base64: str = Field(min_length=1)
    metadata: dict = Field(default_factory=dict)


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
