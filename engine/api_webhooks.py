"""API de webhooks de salida (M4, solo Auditoría).

Permite a administrador o fiscalista registrar URLs del ERP de la empresa,
probar la entrega, ver las últimas entregas y reintentar una fallida. El
secreto de firma se muestra una sola vez al crear el webhook o al rotarlo.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import webhooks


class WebhookEntrada(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    descripcion: str = Field(default="", max_length=120)
    eventos: list[str] | None = Field(default=None, max_length=4)


class WebhookCambio(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=500)
    descripcion: str | None = Field(default=None, max_length=120)
    activo: bool | None = None
    eventos: list[str] | None = Field(default=None, max_length=4)


def _http(error: webhooks.ErrorWebhooks) -> HTTPException:
    return HTTPException(status_code=error.status, detail=error.mensaje)


def crear_router(conexion, bitacora, sesion_actual) -> APIRouter:
    router = APIRouter(prefix="/api/v1/webhooks")

    def _permitido(sesion: dict) -> None:
        if sesion["rol"] not in ("administrador", "fiscalista"):
            raise HTTPException(status_code=403, detail="Solo administrador o fiscalista administran los webhooks.")

    @router.get("")
    def listar(sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        with conexion(sesion["tenant_id"]) as con:
            return {"webhooks": webhooks.listar_webhooks(con, str(sesion["tenant_id"]))}

    @router.post("", status_code=201)
    def crear(entrada: WebhookEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = webhooks.crear_webhook(
                    con,
                    str(sesion["tenant_id"]),
                    url=entrada.url,
                    descripcion=entrada.descripcion,
                    usuario_id=str(sesion["usuario_id"]),
                    eventos=entrada.eventos,
                )
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "webhook_creado",
                    {"webhook_id": resultado["webhook"]["id"], "url": webhooks.url_para_bitacora(resultado["webhook"]["url"])},
                )
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error
        return {
            **resultado,
            "aviso": "El secreto de firma se muestra una sola vez; guárdalo para verificar las entregas.",
        }

    @router.patch("/{webhook_id}")
    def actualizar(webhook_id: str, entrada: WebhookCambio, sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        cambios = entrada.model_dump(exclude_unset=True)
        if not cambios:
            raise HTTPException(status_code=400, detail="No hay cambios que aplicar.")
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = webhooks.actualizar_webhook(con, str(sesion["tenant_id"]), webhook_id, cambios)
                evento = "webhook_secreto_rotado" if resultado.get("secreto") else "webhook_actualizado"
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    evento,
                    {
                        "webhook_id": webhook_id,
                        "activo": resultado["webhook"]["activo"],
                        "eventos": resultado["webhook"].get("eventos"),
                        "url": webhooks.url_para_bitacora(resultado["webhook"]["url"]),
                    },
                )
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error
        respuesta = {"webhook": resultado["webhook"]}
        if resultado.get("secreto"):
            respuesta["secreto"] = resultado["secreto"]
            respuesta["aviso"] = "La URL cambió: se generó un secreto nuevo que se muestra una sola vez."
        return respuesta

    @router.delete("/{webhook_id}")
    def eliminar(webhook_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = webhooks.eliminar_webhook(con, str(sesion["tenant_id"]), webhook_id)
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "webhook_eliminado",
                    {"webhook_id": webhook_id, "url": resultado.get("url")},
                )
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error
        return {"ok": True, "id": resultado["id"]}

    @router.post("/{webhook_id}/probar")
    def probar(webhook_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        clave = f"{sesion['tenant_id']}:{webhook_id}"
        permitido, espera = webhooks.permitir_prueba(clave)
        if not permitido:
            raise HTTPException(
                status_code=429,
                detail="Ya probaste este webhook varias veces en la última hora. Espera antes de volver a intentarlo.",
                headers={"Retry-After": str(espera)},
            )
        try:
            with conexion(sesion["tenant_id"]) as con:
                resultado = webhooks.enviar_prueba(con, str(sesion["tenant_id"]), webhook_id)
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "webhook_prueba",
                    {"webhook_id": webhook_id, "ok": bool(resultado.get("ok")), "codigo_http": resultado.get("codigo_http")},
                )
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error
        return resultado

    @router.get("/{webhook_id}/entregas")
    def entregas(
        webhook_id: str,
        limite: int = Query(default=50, ge=1, le=200),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _permitido(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                return {"entregas": webhooks.listar_entregas(con, str(sesion["tenant_id"]), webhook_id, limite)}
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error

    @router.post("/entregas/{entrega_id}/reintentar")
    def reintentar(entrega_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _permitido(sesion)
        try:
            with conexion(sesion["tenant_id"]) as con:
                entrega = webhooks.reintentar_entrega(con, str(sesion["tenant_id"]), entrega_id)
                bitacora(
                    con,
                    sesion["tenant_id"],
                    sesion["usuario_id"],
                    "webhook_entrega_reintentada",
                    {"entrega_id": entrega_id, "webhook_id": entrega["webhook_id"], "evento": entrega["evento"]},
                )
        except webhooks.ErrorWebhooks as error:
            raise _http(error) from error
        return {"entrega": entrega}

    return router
