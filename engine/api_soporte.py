"""API del panel de Soporte técnico.

El equipo de soporte trabaja ahora en el orden correcto del alta:

1. Cuenta base: la persona existe sin empresa (correo, nombre, contraseña).
2. Autenticación y dispositivo de confianza: MFA/passkeys y el teléfono que
   aprueba en las PWAs (se vincula desde la PWA con un enlace de un solo uso).
3. Servicios: un técnico con rol ``dev`` (o ``admin``) instala Auditoría y/o
   Contabilidad para esa cuenta y le entrega el instalador del escritorio.
4. Empresa y datos fiscales: se crea la empresa del servicio, se vincula la
   cuenta con un rol y se sube la e.firma a la bóveda.
5. Operación: cuando la lista de verificación está completa se activa el
   servicio y la cuenta puede entrar al escritorio y a la PWA.

Los técnicos viven en la base de identidad compartida (``tecnicos``); las
empresas, usuarios locales, bóveda y agentes CLI siguen en la base de cada
servicio con RLS.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

try:
    from fastapi import APIRouter, Depends, Header, HTTPException
    from pydantic import BaseModel, Field
except ImportError as error:  # pragma: no cover
    raise SystemExit("Faltan dependencias de la API: pip install fastapi uvicorn") from error

import api_cli
import fiel as modulo_fiel
import identidad
from bitacora import registrar_evento
from boveda import boveda
from seguridad import ROLES, hash_password, huella_token
from servicio import NOMBRES, SERVICIOS, servicio_actual

DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
TIPOS_BOVEDA = ("fiel", "ciec", "pac_llaves")
MAXIMO_BYTES_BOVEDA = 512 * 1024
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")


def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DSN_POR_OMISION)


@contextmanager
def _conexion(tenant_id: str | UUID | None = None) -> Iterator[dict]:
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        if tenant_id:
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield con


def _usuario_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "email": fila["email"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "mfa_activo": fila["mfa_activo"],
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat(),
        "cuenta_id": str(fila["cuenta_id"]) if fila.get("cuenta_id") else None,
    }


def _agente_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "nombre": fila["nombre"],
        "descripcion": fila["descripcion"],
        "permisos": list(fila["permisos"] or []),
        "activo": fila["activo"],
        "creado_en": fila["creado_en"].isoformat(),
        "revocado_en": fila["revocado_en"].isoformat() if fila["revocado_en"] else None,
        "ultimo_uso_en": fila["ultimo_uso_en"].isoformat() if fila["ultimo_uso_en"] else None,
    }


def _secreto_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "tipo": fila["tipo"],
        "nombre": fila["nombre"],
        "huella_sha256": fila["huella_sha256"],
        "tamano": fila["tamano"],
        "metadata": fila["metadata"] or {},
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def _empresa_o_404(rfc: str) -> str:
    limpio = (rfc or "").strip().upper()
    try:
        return api_cli.resolver_empresa(limpio)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.") from error


def _empresa_local(tenant_id: str) -> dict | None:
    with _conexion() as con:
        fila = con.execute("SELECT id, nombre, rfc FROM tenant_publico(%s)", (str(tenant_id),)).fetchone()
    if not fila:
        return None
    return {"id": str(fila["id"]), "nombre": fila["nombre"], "rfc": fila["rfc"]}


def _empresa_local_por_rfc(rfc: str) -> dict | None:
    with _conexion() as con:
        fila = con.execute(
            "SELECT p.id, p.nombre, p.rfc FROM tenant_publico(tenant_por_rfc(%s)) p", (rfc,)
        ).fetchone()
    if not fila:
        return None
    return {"id": str(fila["id"]), "nombre": fila["nombre"], "rfc": fila["rfc"]}


class SesionEntrada(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    codigo: str | None = Field(default=None, max_length=16)


class CuentaEntrada(BaseModel):
    email: str = Field(max_length=320)
    nombre: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=256)


class CuentaCambio(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=200)
    activo: bool | None = None


class EmpresaEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=200)
    rfc: str = Field(min_length=12, max_length=13)
    cuenta_id: str | None = Field(default=None, max_length=64)
    rol: str | None = Field(default=None, max_length=30)


class VincularEmpresaEntrada(BaseModel):
    rfc: str = Field(min_length=12, max_length=13)
    rol: str = Field(default="administrador", max_length=30)


class UsuarioEntrada(BaseModel):
    email: str = Field(max_length=320)
    nombre: str = Field(min_length=1, max_length=200)
    rol: str = Field(max_length=30)
    password: str = Field(min_length=8, max_length=256)


class UsuarioCambio(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=200)
    rol: str | None = Field(default=None, max_length=30)
    activo: bool | None = None


class PasswordEntrada(BaseModel):
    password: str = Field(min_length=8, max_length=256)


class FielEntrada(BaseModel):
    cer_base64: str = Field(min_length=1)
    key_base64: str = Field(min_length=1)
    password: str = Field(min_length=1, max_length=256)


class AgenteEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    descripcion: str | None = Field(default=None, max_length=500)


class ServicioEntrada(BaseModel):
    servicio: str = Field(max_length=30)
    notas: str | None = Field(default=None, max_length=500)


class DispositivoEntrada(BaseModel):
    nombre: str | None = Field(default=None, max_length=80)
    plataforma: str | None = Field(default=None, max_length=120)
    dispositivo_id: str | None = Field(default=None, max_length=64)
    servicios: list[str] | None = None


def crear_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/soporte", tags=["soporte"])

    # --- sesión del técnico -------------------------------------------------
    def tecnico_actual(authorization: str | None = Header(default=None)) -> dict:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Sesión de soporte requerida.")
        token = authorization.split(" ", 1)[1].strip()
        if not token:
            raise HTTPException(status_code=401, detail="Sesión de soporte requerida.")
        with identidad.conexion() as con:
            fila = identidad.tecnico_por_token(con, token)
        if not fila:
            raise HTTPException(status_code=401, detail="Sesión de soporte inválida o expirada.")
        return {
            "tecnico_id": str(fila["id"]),
            "id": str(fila["id"]),
            "email": fila["email"],
            "nombre": fila["nombre"],
            "rol": fila["rol"],
            "mfa_activo": fila["mfa_activo"],
            "sesion_id": str(fila["sesion_id"]),
        }

    def exigir_dev(tecnico: dict) -> None:
        if tecnico.get("rol") not in ("dev", "admin"):
            raise HTTPException(
                status_code=403,
                detail="Solo un técnico con rol Dev puede instalar o quitar servicios para una cuenta.",
            )

    @router.post("/sesiones", status_code=201)
    def iniciar_sesion(entrada: SesionEntrada) -> dict:
        try:
            with identidad.conexion() as con:
                tecnico = identidad.autenticar_tecnico(con, entrada.email, entrada.password, entrada.codigo)
                sesion = identidad.crear_sesion_tecnico(con, str(tecnico["id"]))
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"token": sesion["token"], "expira_en": sesion["expira_en"], "tecnico": identidad.tecnico_publico(tecnico)}

    @router.delete("/sesiones/actual")
    def cerrar_sesion(tecnico: dict = Depends(tecnico_actual)) -> dict:
        with identidad.conexion() as con:
            identidad.cerrar_sesion_tecnico(con, tecnico["sesion_id"])
        return {"ok": True}

    @router.get("/yo")
    def perfil(tecnico: dict = Depends(tecnico_actual)) -> dict:
        return {
            "tecnico": {
                "id": tecnico["tecnico_id"],
                "email": tecnico["email"],
                "nombre": tecnico["nombre"],
                "rol": tecnico["rol"],
                "mfa_activo": tecnico["mfa_activo"],
            },
            "puede_instalar_servicios": tecnico["rol"] in ("dev", "admin"),
        }

    # --- cuentas base -------------------------------------------------------
    def _membresias_locales(cuenta_id: str) -> tuple[list[dict], list[dict]]:
        """Membresías de la cuenta en todos los servicios, con empresa local cuando aplica."""
        srv = servicio_actual()
        with identidad.conexion() as ic:
            membresias = identidad.listar_membresias(ic, cuenta_id)
        for m in membresias:
            if m["servicio"] != srv:
                m["empresa"] = None
                m["tiene_fiel"] = False
                m["usuario_activo"] = False
                continue
            empresa = _empresa_local(m["tenant_id"])
            m["empresa"] = empresa
            if empresa:
                with _conexion(m["tenant_id"]) as con:
                    usuario = con.execute(
                        "SELECT id, activo FROM usuarios WHERE id = %s", (m["usuario_local_id"],)
                    ).fetchone()
                    fiel = con.execute("SELECT 1 FROM secretos_boveda WHERE tipo = 'fiel'").fetchone()
                m["usuario_activo"] = bool(usuario and usuario["activo"])
                m["tiene_fiel"] = bool(fiel)
            else:
                m["usuario_activo"] = False
                m["tiene_fiel"] = False
        return membresias

    def _checklist_servicio(srv: str, cuenta: dict, servicios: list[dict], dispositivos: list[dict], membresias: list[dict]) -> dict:
        auth_ok = bool(cuenta["mfa_activo"]) or cuenta["credenciales"] > 0
        disp_ok = any(
            d.get("servicios", {}).get(srv, {}).get("vinculado") for d in dispositivos if d["estado"] != "revocado"
        )
        inst_ok = any(s["servicio"] == srv for s in servicios)
        emp_ok = any(m["servicio"] == srv and m["activo"] and m["usuario_activo"] for m in membresias)
        fiel_ok = any(m["servicio"] == srv and m["activo"] and m["tiene_fiel"] for m in membresias)
        pasos = {
            "cuenta_base": {"ok": True, "titulo": "Cuenta base", "detalle": f"{cuenta['nombre']} · {cuenta['email']}"},
            "autenticacion": {
                "ok": auth_ok,
                "titulo": "Autenticación configurada",
                "detalle": "MFA activo" if cuenta["mfa_activo"] else ("Passkey registrada; MFA sin activar" if auth_ok else "Falta activar MFA o registrar una passkey"),
            },
            "dispositivo_confiable": {
                "ok": disp_ok,
                "titulo": "Dispositivo de confianza vinculado",
                "detalle": "El teléfono ya puede aprobar en este servicio" if disp_ok else "Genera el enlace y ábrelo en el teléfono del responsable",
            },
            "servicio_instalado": {"ok": inst_ok, "titulo": "Servicio instalado (rol Dev)", "detalle": "Instalado" if inst_ok else "Falta instalarlo"},
            "empresa_vinculada": {
                "ok": emp_ok,
                "titulo": "Empresa vinculada a la cuenta",
                "detalle": "Empresa creada y cuenta con rol" if emp_ok else "Crea la empresa o vincula una existente",
            },
            "datos_fiscales": {
                "ok": fiel_ok,
                "titulo": "Datos fiscales cargados",
                "detalle": "e.firma en la bóveda" if fiel_ok else "Falta subir la e.firma a la bóveda",
            },
        }
        return {"servicio": srv, "pasos": pasos, "listo": all(p["ok"] for p in pasos.values())}

    def _detalle_cuenta(cuenta_id: str) -> dict:
        srv = servicio_actual()
        try:
            with identidad.conexion() as ic:
                resumen = identidad.resumen_cuenta(ic, cuenta_id)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        membresias = _membresias_locales(cuenta_id)
        resumen["membresias"] = membresias
        checklist = _checklist_servicio(srv, resumen["cuenta"], resumen["servicios"], resumen["dispositivos"], membresias)
        for s in resumen["servicios"]:
            s["es_actual"] = s["servicio"] == srv
            if s["es_actual"]:
                s["checklist"] = checklist
                s["panel_url"] = None
            else:
                s["checklist"] = None
                s["panel_url"] = identidad.url_servicio(s["servicio"]) + "/soporte/"
        resumen["servicio_actual"] = srv
        resumen["nombre_servicio"] = NOMBRES.get(srv, srv)
        resumen["checklist"] = checklist
        resumen["operativo"] = any(s["servicio"] == srv and s["estado"] == "operativo" for s in resumen["servicios"])
        return resumen

    @router.get("/cuentas")
    def listar_cuentas(tecnico: dict = Depends(tecnico_actual)) -> dict:
        srv = servicio_actual()
        with identidad.conexion() as ic:
            cuentas = identidad.listar_cuentas(ic)
        for c in cuentas:
            membresias = _membresias_locales(str(c["id"]))
            c["empresas"] = [
                {**m, "empresa": m["empresa"]} for m in membresias if m["servicio"] == srv and m["empresa"]
            ]
        return {"cuentas": cuentas, "servicio_actual": srv}

    @router.post("/cuentas", status_code=201)
    def crear_cuenta(entrada: CuentaEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        try:
            with identidad.conexion() as ic:
                cuenta = identidad.crear_cuenta(
                    ic, entrada.email, entrada.nombre, entrada.password, tecnico_id=tecnico["tecnico_id"]
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo.") from error
        return {"cuenta": identidad.cuenta_publica(cuenta), "detalle": _detalle_cuenta(str(cuenta["id"]))}

    def _cuenta_id_o_404(cuenta_id: str) -> str:
        canonico = identidad._normalizar_uuid(cuenta_id)
        if not canonico:
            raise HTTPException(status_code=404, detail="Cuenta no encontrada.")
        return canonico

    @router.get("/cuentas/{cuenta_id}")
    def ver_cuenta(cuenta_id: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        return _detalle_cuenta(_cuenta_id_o_404(cuenta_id))

    @router.patch("/cuentas/{cuenta_id}")
    def actualizar_cuenta(cuenta_id: str, entrada: CuentaCambio, tecnico: dict = Depends(tecnico_actual)) -> dict:
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.actualizar_cuenta(ic, cuenta_id, nombre=entrada.nombre, activo=entrada.activo)
                if entrada.activo is False:
                    for m in identidad.listar_membresias(ic, cuenta_id):
                        if m["servicio"] == servicio_actual():
                            with _conexion(m["tenant_id"]) as con:
                                con.execute("UPDATE usuarios SET activo = false WHERE id = %s", (m["usuario_local_id"],))
                                con.execute(
                                    "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                                    (m["usuario_local_id"],),
                                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"cuenta": _detalle_cuenta(cuenta_id)["cuenta"]}

    @router.delete("/cuentas/{cuenta_id}")
    def eliminar_cuenta_base(cuenta_id: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        """Elimina una cuenta base y sus accesos sin tocar las empresas ni su e.firma."""
        if tecnico.get("rol") != "admin":
            raise HTTPException(status_code=403, detail="Solo un técnico con rol Admin puede eliminar una cuenta base.")
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                cuenta = identidad.obtener_cuenta(ic, cuenta_id)
                membresias = identidad.listar_membresias(ic, cuenta_id)
            for m in membresias:
                if m["servicio"] != servicio_actual():
                    continue
                with _conexion(m["tenant_id"]) as con:
                    con.execute(
                        "UPDATE usuarios SET activo = false WHERE id = %s AND cuenta_id = %s",
                        (m["usuario_local_id"], cuenta_id),
                    )
                    con.execute(
                        "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                        (m["usuario_local_id"],),
                    )
                    registrar_evento(
                        con, m["tenant_id"], None, "soporte_cuenta_eliminada",
                        {"cuenta_id": cuenta_id, "email": cuenta["email"], "usuario_id": m["usuario_local_id"], "tecnico": tecnico["email"]},
                    )
            with identidad.conexion() as ic:
                eliminada = identidad.eliminar_cuenta(ic, cuenta_id, tecnico=tecnico)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True, "cuenta": eliminada}

    @router.post("/cuentas/{cuenta_id}/password")
    def restablecer_password_cuenta(cuenta_id: str, entrada: PasswordEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.restablecer_password_cuenta(ic, cuenta_id, entrada.password)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True, "cuenta_id": cuenta_id}

    @router.post("/cuentas/{cuenta_id}/segundo-factor/restablecer")
    def restablecer_segundo_factor_cuenta(cuenta_id: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        """Revoca passkeys, dispositivos, TOTP y sesiones tras verificar al titular.

        Deja la cuenta sin factores para que la persona pueda entrar con su
        contraseña y registrar un factor nuevo. Solo para técnicos de Soporte
        autenticados y queda en la bitácora de identidad.
        """
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                return identidad.restablecer_segundo_factor_cuenta(
                    ic, cuenta_id, tecnico_id=tecnico["tecnico_id"]
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error

    @router.post("/cuentas/{cuenta_id}/dispositivos", status_code=201)
    def generar_vinculacion(cuenta_id: str, entrada: DispositivoEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                nombre = entrada.nombre
                plataforma = entrada.plataforma
                if entrada.dispositivo_id:
                    existente = ic.execute(
                        "SELECT nombre, plataforma FROM cuentas_dispositivos WHERE id = %s AND cuenta_id = %s AND revocado_en IS NULL",
                        (entrada.dispositivo_id, cuenta_id),
                    ).fetchone()
                    if not existente:
                        raise identidad.ErrorIdentidad("Dispositivo no encontrado.", 404)
                    nombre = existente["nombre"]
                    plataforma = existente["plataforma"]
                datos = identidad.crear_vinculaciones(
                    ic, cuenta_id,
                    nombre=(nombre or "Teléfono del responsable").strip(),
                    plataforma=plataforma,
                    dispositivo_id=entrada.dispositivo_id,
                    servicios=entrada.servicios,
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {
            **datos,
            "instrucciones": "Abre cada enlace en el teléfono del responsable y activa su biometría o passkey. Los enlaces vencen en 15 minutos y sirven una sola vez.",
        }

    @router.delete("/cuentas/{cuenta_id}/dispositivos/{dispositivo_id}")
    def revocar_dispositivo(cuenta_id: str, dispositivo_id: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.revocar_dispositivo(ic, cuenta_id, dispositivo_id)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"ok": True}

    # --- servicios (rol Dev) y activación de operación ----------------------
    @router.post("/cuentas/{cuenta_id}/servicios", status_code=201)
    def instalar_servicio(cuenta_id: str, entrada: ServicioEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        exigir_dev(tecnico)
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.instalar_servicio(ic, cuenta_id, entrada.servicio, tecnico, entrada.notas)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"detalle": _detalle_cuenta(cuenta_id)}

    @router.delete("/cuentas/{cuenta_id}/servicios/{servicio}")
    def quitar_servicio(cuenta_id: str, servicio: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        exigir_dev(tecnico)
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.quitar_servicio(ic, cuenta_id, servicio)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"detalle": _detalle_cuenta(cuenta_id)}

    @router.post("/cuentas/{cuenta_id}/servicios/{servicio}/activar")
    def activar_servicio(cuenta_id: str, servicio: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        if servicio != servicio_actual():
            raise HTTPException(
                status_code=400,
                detail=f"La operación de {servicio} se activa desde su propio panel: {identidad.url_servicio(servicio)}/soporte/.",
            )
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        detalle = _detalle_cuenta(cuenta_id)
        checklist = detalle["checklist"]
        if not any(s["servicio"] == servicio for s in detalle["servicios"]):
            raise HTTPException(status_code=409, detail="Primero instala el servicio para esta cuenta (rol Dev).")
        if not checklist["listo"]:
            faltan = [p["titulo"] for p in checklist["pasos"].values() if not p["ok"]]
            raise HTTPException(status_code=409, detail="Falta completar el setup: " + ", ".join(faltan) + ".")
        try:
            with identidad.conexion() as ic:
                identidad.activar_servicio(ic, cuenta_id, servicio, tecnico)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"detalle": _detalle_cuenta(cuenta_id)}

    @router.post("/cuentas/{cuenta_id}/servicios/{servicio}/pausar")
    def pausar_servicio(cuenta_id: str, servicio: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        if servicio != servicio_actual():
            raise HTTPException(status_code=400, detail="Solo se pausa el servicio de este panel.")
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                identidad.pausar_servicio(ic, cuenta_id, servicio, tecnico)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"detalle": _detalle_cuenta(cuenta_id)}

    @router.delete("/cuentas/{cuenta_id}/membresias/{servicio}/{rfc}")
    def desvincular_empresa(cuenta_id: str, servicio: str, rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        if servicio not in SERVICIOS:
            raise HTTPException(status_code=400, detail="Servicio inválido.")
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        empresa = _empresa_local_por_rfc(rfc) if servicio == servicio_actual() else None
        try:
            with identidad.conexion() as ic:
                membresias = identidad.listar_membresias(ic, cuenta_id, servicio)
                if empresa is None:
                    raise identidad.ErrorIdentidad("Empresa no encontrada en este servicio.", 404)
                objetivo = next((m for m in membresias if m["tenant_id"] == empresa["id"]), None)
                if not objetivo:
                    raise identidad.ErrorIdentidad("La cuenta no está vinculada a esa empresa.", 404)
                if objetivo["servicio_estado"] == "operativo":
                    identidad.pausar_servicio(ic, cuenta_id, servicio, tecnico)
                identidad.eliminar_membresia(ic, cuenta_id, servicio, empresa["id"])
            with _conexion(empresa["id"]) as con:
                con.execute("UPDATE usuarios SET activo = false WHERE id = %s", (objetivo["usuario_local_id"],))
                con.execute(
                    "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                    (objetivo["usuario_local_id"],),
                )
                registrar_evento(
                    con, empresa["id"], None, "soporte_cuenta_desvinculada",
                    {"cuenta_id": cuenta_id, "usuario_id": objetivo["usuario_local_id"], "tecnico": tecnico["email"]},
                )
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        return {"detalle": _detalle_cuenta(cuenta_id)}

    # --- empresas -----------------------------------------------------------
    @router.get("/empresas")
    def listar_empresas(tecnico: dict = Depends(tecnico_actual)) -> dict:
        srv = servicio_actual()
        with _conexion() as con:
            filas = con.execute("SELECT * FROM soporte_empresas()").fetchall()
        with identidad.conexion() as ic:
            todas = identidad.listar_cuentas(ic)
        empresas = []
        for f in filas:
            empresa = {
                "id": str(f["id"]),
                "nombre": f["nombre"],
                "rfc": f["rfc"],
                "creado_en": f["creado_en"].isoformat(),
                "usuarios": f["usuarios"],
                "agentes": f["agentes"],
                "cuentas": [],
            }
            with identidad.conexion() as ic:
                for c in todas:
                    for m in identidad.listar_membresias(ic, str(c["id"]), srv):
                        if m["tenant_id"] == str(f["id"]):
                            empresa["cuentas"].append(
                                {"id": str(c["id"]), "email": c["email"], "nombre": c["nombre"], "rol": m["rol"], "activo": m["activo"]}
                            )
            empresas.append(empresa)
        return {"empresas": empresas}

    @router.post("/empresas", status_code=201)
    def crear_empresa(entrada: EmpresaEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        nombre = (entrada.nombre or "").strip()
        rfc = (entrada.rfc or "").strip().upper()
        if not RFC_RE.fullmatch(rfc):
            raise HTTPException(status_code=400, detail="El RFC debe tener 12 o 13 caracteres con el formato del SAT.")
        rol = (entrada.rol or "administrador").strip().lower()
        if entrada.cuenta_id:
            if rol not in ROLES:
                raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
            srv = servicio_actual()
            cuenta_id = _cuenta_id_o_404(entrada.cuenta_id)
            try:
                with identidad.conexion() as ic:
                    cuenta = identidad.obtener_cuenta(ic, cuenta_id)
                    servicios = identidad.listar_servicios(ic, cuenta_id)
                    if not any(s["servicio"] == srv for s in servicios):
                        raise identidad.ErrorIdentidad(
                            f"Primero un técnico con rol Dev debe instalar {NOMBRES.get(srv, srv)} para esta cuenta.", 409
                        )
            except identidad.ErrorIdentidad as error:
                raise HTTPException(status_code=error.status, detail=error.mensaje) from error
            if not cuenta["activo"]:
                raise HTTPException(status_code=409, detail="La cuenta base está desactivada.")
        try:
            tenant_id = api_cli.crear_empresa(nombre, rfc)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe una empresa con ese RFC.") from error
        resultado = {"empresa": {"id": tenant_id, "nombre": nombre, "rfc": rfc}}
        if entrada.cuenta_id:
            try:
                with _conexion(tenant_id) as con:
                    fila = con.execute(
                        """
                        INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash, cuenta_id)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id
                        """,
                        (tenant_id, cuenta["email"], cuenta["nombre"], rol, cuenta["password_hash"], str(cuenta["id"])),
                    ).fetchone()
                    registrar_evento(
                        con, tenant_id, None, "soporte_empresa_creada",
                        {"rfc": rfc, "nombre": nombre, "tecnico": tecnico["email"], "cuenta_id": str(cuenta["id"])},
                    )
                with identidad.conexion() as ic:
                    membresia = identidad.crear_membresia(
                        ic, str(cuenta["id"]), srv, tenant_id, str(fila["id"]), rol, tecnico["email"]
                    )
            except identidad.ErrorIdentidad as error:
                raise HTTPException(status_code=error.status, detail=error.mensaje) from error
            resultado["usuario"] = _usuario_publico(fila)
            resultado["membresia"] = {
                "cuenta_id": str(membresia["cuenta_id"]),
                "servicio": membresia["servicio"],
                "tenant_id": str(membresia["tenant_id"]),
                "rol": membresia["rol"],
            }
        else:
            with _conexion(tenant_id) as con:
                registrar_evento(
                    con, tenant_id, None, "soporte_empresa_creada",
                    {"rfc": rfc, "nombre": nombre, "tecnico": tecnico["email"]},
                )
        return resultado

    @router.post("/cuentas/{cuenta_id}/empresas")
    def vincular_empresa_existente(cuenta_id: str, entrada: VincularEmpresaEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        """Vincula a la cuenta una empresa ya creada, sin duplicar RFC ni bóveda."""
        srv = servicio_actual()
        rfc = (entrada.rfc or "").strip().upper()
        rol = (entrada.rol or "administrador").strip().lower()
        if not RFC_RE.fullmatch(rfc):
            raise HTTPException(status_code=400, detail="El RFC debe tener 12 o 13 caracteres con el formato del SAT.")
        if rol not in ROLES:
            raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
        cuenta_id = _cuenta_id_o_404(cuenta_id)
        try:
            with identidad.conexion() as ic:
                cuenta = identidad.obtener_cuenta(ic, cuenta_id)
                servicios = identidad.listar_servicios(ic, cuenta_id)
        except identidad.ErrorIdentidad as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        if not cuenta["activo"]:
            raise HTTPException(status_code=409, detail="La cuenta base está desactivada.")
        if not any(s["servicio"] == srv for s in servicios):
            raise HTTPException(
                status_code=409,
                detail=f"Primero un técnico con rol Dev debe instalar {NOMBRES.get(srv, srv)} para esta cuenta.",
            )
        empresa = _empresa_local_por_rfc(rfc)
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa no encontrada en este servicio.")
        tenant_id = empresa["id"]
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id FROM usuarios "
                "WHERE cuenta_id = %s OR lower(email) = lower(%s) "
                "ORDER BY (cuenta_id = %s) DESC, creado_en LIMIT 1 FOR UPDATE",
                (cuenta_id, cuenta["email"], cuenta_id),
            ).fetchone()
            if fila:
                fila = con.execute(
                    "UPDATE usuarios SET email = %s, nombre = %s, rol = %s, password_hash = %s, cuenta_id = %s, activo = true "
                    "WHERE id = %s RETURNING id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id",
                    (cuenta["email"], cuenta["nombre"], rol, cuenta["password_hash"], cuenta_id, fila["id"]),
                ).fetchone()
            else:
                fila = con.execute(
                    "INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash, cuenta_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "RETURNING id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id",
                    (tenant_id, cuenta["email"], cuenta["nombre"], rol, cuenta["password_hash"], cuenta_id),
                ).fetchone()
            registrar_evento(
                con, tenant_id, None, "soporte_empresa_vinculada",
                {"rfc": rfc, "nombre": empresa["nombre"], "tecnico": tecnico["email"], "cuenta_id": cuenta_id, "rol": rol},
            )
        with identidad.conexion() as ic:
            membresia = identidad.crear_membresia(ic, cuenta_id, srv, tenant_id, str(fila["id"]), rol, tecnico["email"])
        return {
            "empresa": empresa,
            "usuario": _usuario_publico(fila),
            "membresia": {
                "cuenta_id": str(membresia["cuenta_id"]),
                "servicio": membresia["servicio"],
                "tenant_id": str(membresia["tenant_id"]),
                "rol": membresia["rol"],
            },
            "detalle": _detalle_cuenta(cuenta_id),
        }

    # --- usuarios locales de la empresa (compatibilidad y casos avanzados) ---
    @router.get("/empresas/{rfc}/usuarios")
    def listar_usuarios(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id FROM usuarios ORDER BY creado_en, email"
            ).fetchall()
        return {"usuarios": [_usuario_publico(f) for f in filas]}

    @router.post("/empresas/{rfc}/usuarios", status_code=201)
    def crear_usuario(rfc: str, entrada: UsuarioEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        rol = (entrada.rol or "").strip().lower()
        if rol not in ROLES:
            raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
        try:
            creado = api_cli.crear_usuario(rfc.strip().upper(), entrada.email, entrada.nombre, rol, entrada.password)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except psycopg.errors.UniqueViolation as error:
            raise HTTPException(status_code=409, detail="Ya existe un usuario con ese correo en la empresa.") from error
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "SELECT id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id FROM usuarios WHERE id = %s",
                (creado["id"],),
            ).fetchone()
            registrar_evento(
                con, tenant_id, None, "soporte_usuario_creado",
                {"usuario_id": creado["id"], "email": creado["email"], "rol": rol, "tecnico": tecnico["email"]},
            )
        return {"usuario": _usuario_publico(fila)}

    @router.patch("/empresas/{rfc}/usuarios/{usuario_id}")
    def actualizar_usuario(
        rfc: str, usuario_id: UUID, entrada: UsuarioCambio, tecnico: dict = Depends(tecnico_actual)
    ) -> dict:
        tenant_id = _empresa_o_404(rfc)
        cambios: list[str] = []
        valores: list = []
        detalle: dict = {"usuario_id": str(usuario_id), "tecnico": tecnico["email"]}
        if entrada.nombre is not None:
            nombre = entrada.nombre.strip()
            if not nombre:
                raise HTTPException(status_code=400, detail="El nombre no puede quedar vacío.")
            cambios.append("nombre = %s")
            valores.append(nombre)
            detalle["nombre"] = nombre
        rol_nuevo = None
        if entrada.rol is not None:
            rol_nuevo = entrada.rol.strip().lower()
            if rol_nuevo not in ROLES:
                raise HTTPException(status_code=400, detail=f"Rol inválido. Válidos: {', '.join(ROLES)}.")
            cambios.append("rol = %s")
            valores.append(rol_nuevo)
            detalle["rol"] = rol_nuevo
        if entrada.activo is not None:
            cambios.append("activo = %s")
            valores.append(bool(entrada.activo))
            detalle["activo"] = bool(entrada.activo)
        if not cambios:
            raise HTTPException(status_code=400, detail="No hay cambios que aplicar.")
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "UPDATE usuarios SET " + ", ".join(cambios) + " WHERE id = %s "
                "RETURNING id, email, nombre, rol, mfa_activo, activo, creado_en, cuenta_id",
                (*valores, str(usuario_id)),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Usuario no encontrado.")
            if entrada.activo is False:
                con.execute(
                    "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                    (str(usuario_id),),
                )
            registrar_evento(con, tenant_id, None, "soporte_usuario_actualizado", detalle)
        if fila.get("cuenta_id") and (rol_nuevo is not None or entrada.activo is not None):
            with identidad.conexion() as ic:
                if rol_nuevo is not None:
                    ic.execute(
                        "UPDATE cuentas_membresias SET rol = %s WHERE cuenta_id = %s AND servicio = %s AND tenant_id = %s",
                        (rol_nuevo, str(fila["cuenta_id"]), servicio_actual(), tenant_id),
                    )
                if entrada.activo is not None:
                    ic.execute(
                        "UPDATE cuentas_membresias SET activo = %s WHERE cuenta_id = %s AND servicio = %s AND tenant_id = %s",
                        (bool(entrada.activo), str(fila["cuenta_id"]), servicio_actual(), tenant_id),
                    )
        return {"usuario": _usuario_publico(fila)}

    @router.post("/empresas/{rfc}/usuarios/{usuario_id}/password")
    def restablecer_password(
        rfc: str, usuario_id: UUID, entrada: PasswordEntrada, tecnico: dict = Depends(tecnico_actual)
    ) -> dict:
        tenant_id = _empresa_o_404(rfc)
        try:
            nuevo_hash = hash_password(entrada.password)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "SELECT id, email, cuenta_id FROM usuarios WHERE id = %s FOR UPDATE", (str(usuario_id),)
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Usuario no encontrado.")
            if fila.get("cuenta_id"):
                raise HTTPException(
                    status_code=409,
                    detail="La contraseña de esta cuenta se restablece desde la cuenta base (POST /api/v1/soporte/cuentas/{id}/password).",
                )
            con.execute(
                "UPDATE usuarios SET password_hash = %s, intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s",
                (nuevo_hash, str(usuario_id)),
            )
            con.execute(
                "UPDATE sesiones SET revocada_en = now() WHERE usuario_id = %s AND revocada_en IS NULL",
                (str(usuario_id),),
            )
            registrar_evento(
                con, tenant_id, None, "soporte_password_restablecida",
                {"usuario_id": str(usuario_id), "email": fila["email"], "tecnico": tecnico["email"]},
            )
        return {"ok": True, "usuario_id": str(usuario_id)}

    # --- bóveda (e.firma) ---------------------------------------------------
    @router.get("/empresas/{rfc}/boveda")
    def listar_boveda(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, tipo, nombre, huella_sha256, tamano, metadata, creado_en, actualizado_en "
                "FROM secretos_boveda ORDER BY tipo"
            ).fetchall()
        return {"secretos": [_secreto_publico(f) for f in filas]}

    @router.put("/empresas/{rfc}/boveda/fiel")
    def guardar_fiel(rfc: str, entrada: FielEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        rfc_limpio = rfc.strip().upper()
        try:
            cer = base64.b64decode(entrada.cer_base64, validate=True)
            key = base64.b64decode(entrada.key_base64, validate=True)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="El .cer o el .key no vienen en base64 válido.") from error
        if not cer or not key:
            raise HTTPException(status_code=400, detail="Falta el certificado .cer o la llave privada .key.")
        if len(cer) > MAXIMO_BYTES_BOVEDA or len(key) > MAXIMO_BYTES_BOVEDA:
            raise HTTPException(status_code=413, detail="El .cer o el .key superan el tamaño máximo de la bóveda.")
        try:
            credencial = modulo_fiel.cargar_fiel(cer, key, entrada.password, rfc=rfc_limpio)
        except modulo_fiel.ErrorFiel as error:
            raise HTTPException(status_code=400, detail=f"e.firma inválida: {error}") from error
        paquete = credencial.a_paquete()
        try:
            cifrado = boveda().cifrar(paquete)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="No se pudo cifrar la e.firma en la bóveda.") from error
        huella = hashlib.sha256(paquete).hexdigest()
        metadata = {
            "rfc": credencial.rfc,
            "titular": credencial.titular,
            "numero_certificado": credencial.numero_serie,
            "vigente_hasta": credencial.vigente_hasta.isoformat(),
            "cargado_por_soporte": tecnico["email"],
        }
        with _conexion(tenant_id) as con:
            fila = con.execute(
                """
                INSERT INTO secretos_boveda
                    (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata, creado_por)
                VALUES (%s, 'fiel', %s, %s, %s, %s, %s::jsonb, NULL)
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
                    tenant_id,
                    f"e.firma {credencial.rfc}",
                    huella,
                    len(paquete),
                    cifrado,
                    json.dumps(metadata, ensure_ascii=False),
                ),
            ).fetchone()
            registrar_evento(
                con, tenant_id, None, "soporte_boveda_fiel_guardada",
                {"huella_sha256": huella, "tamano": len(paquete), "rfc": credencial.rfc, "tecnico": tecnico["email"]},
            )
        return {"secreto": _secreto_publico(fila)}

    @router.delete("/empresas/{rfc}/boveda/{tipo}")
    def borrar_secreto(rfc: str, tipo: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        if tipo not in TIPOS_BOVEDA:
            raise HTTPException(status_code=400, detail="Tipo de secreto inválido. Usa fiel, ciec o pac_llaves.")
        with _conexion(tenant_id) as con:
            fila = con.execute(
                "DELETE FROM secretos_boveda WHERE tipo = %s RETURNING id, nombre", (tipo,)
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="La bóveda no tiene ese secreto.")
            registrar_evento(
                con, tenant_id, None, "soporte_boveda_secreto_borrado",
                {"tipo": tipo, "nombre": fila["nombre"], "tecnico": tecnico["email"]},
            )
        return {"ok": True}

    # --- claves de agente CLI -----------------------------------------------
    @router.get("/empresas/{rfc}/agentes")
    def listar_agentes(rfc: str, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            filas = con.execute(
                "SELECT id, nombre, descripcion, permisos, activo, creado_en, revocado_en, ultimo_uso_en "
                "FROM agentes_api ORDER BY creado_en DESC, nombre"
            ).fetchall()
        return {"agentes": [_agente_publico(f) for f in filas]}

    @router.post("/empresas/{rfc}/agentes", status_code=201)
    def crear_agente(rfc: str, entrada: AgenteEntrada, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        nombre = entrada.nombre.strip()
        if not nombre:
            raise HTTPException(status_code=400, detail="El nombre del agente es obligatorio.")
        clave = "ag_" + secrets.token_urlsafe(32)
        with _conexion(tenant_id) as con:
            try:
                fila = con.execute(
                    """
                    INSERT INTO agentes_api (tenant_id, nombre, descripcion, token_hash, creado_por_tecnico)
                    VALUES (%s, %s, %s, %s, NULL)
                    RETURNING id, nombre, descripcion, permisos, activo, creado_en, revocado_en, ultimo_uso_en
                    """,
                    (
                        tenant_id,
                        nombre,
                        (entrada.descripcion or "").strip()[:500] or None,
                        huella_token(clave),
                    ),
                ).fetchone()
            except psycopg.errors.UniqueViolation as error:
                raise HTTPException(status_code=409, detail="Ya existe un agente con ese nombre en la empresa.") from error
            registrar_evento(
                con, tenant_id, None, "soporte_agente_creado",
                {"agente_id": str(fila["id"]), "nombre": nombre, "tecnico": tecnico["email"]},
            )
        return {"agente": _agente_publico(fila), "clave": clave}

    @router.delete("/empresas/{rfc}/agentes/{agente_id}")
    def revocar_agente(rfc: str, agente_id: UUID, tecnico: dict = Depends(tecnico_actual)) -> dict:
        tenant_id = _empresa_o_404(rfc)
        with _conexion(tenant_id) as con:
            fila = con.execute(
                """
                UPDATE agentes_api
                   SET activo = false, revocado_en = COALESCE(revocado_en, now())
                 WHERE id = %s
                RETURNING id, nombre
                """,
                (str(agente_id),),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Agente no encontrado.")
            con.execute(
                "UPDATE agentes_solicitudes SET estado = 'revocada' WHERE agente_id = %s AND estado = 'pendiente'",
                (str(agente_id),),
            )
            registrar_evento(
                con, tenant_id, None, "soporte_agente_revocado",
                {"agente_id": str(agente_id), "nombre": fila["nombre"], "tecnico": tecnico["email"]},
            )
        return {"ok": True, "agente_id": str(agente_id)}

    return router
