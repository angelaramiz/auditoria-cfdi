"""Endpoints de negocio de M2: facturas, excepciones, carga y trabajos.

Se registran desde ``api.py`` con ``crear_router`` para compartir la conexión
con RLS, la bitácora y la dependencia de sesión sin importar ``api`` desde aquí
(evita el ciclo).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import cmp_to_key
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

import almacen
import exportacion
import verdad
from explicacion_estado import construir_explicacion
from facturas_totales import (
    CATEGORIAS as CATEGORIAS_LADO,
    ETIQUETAS_CATEGORIA,
    ETIQUETAS_ESTATUS_SAT as ETIQUETAS_ESTATUS_SAT_COMPARTIDAS,
    ETIQUETAS_GRUPO,
    ETIQUETAS_LADO,
    GRUPOS as GRUPOS_LADO,
    acumular_totales,
    estatus_sat_visible as estatus_sat_visible_fn,
    lado_factura,
)
from segunda_revision import evaluar_facturas_lote
from paneles import (
    ESTADO_EFECTIVO_SQL,
    ErrorPanel,
    bloqueo_vigencia_sintetico,
    evaluar_cambio_despues_ajuste,
    hallazgos_con_vigencia,
    rechazar_nulo,
    validar_uuid,
)

NOMBRES_GATE = {
    "G1": "Integridad",
    "G2": "Vigencia",
    "G3": "Cuadre aritmético",
    "G4": "Conciliación y complementos",
    "G5": "Categorización",
    "G6": "Pre-flight",
}
ESTADOS_HALLAZGO = ("abierto", "en_revision", "resuelto", "aceptado")
NOMBRES_IMPUESTO = {"001": "ISR", "002": "IVA", "003": "IEPS", "004": "IEH"}


def _texto(v: Any) -> str | None:
    return None if v is None else str(v)


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


_RE_TIPO_CFDI = re.compile(r"^[A-Za-z]$")
_RE_MONEDA = re.compile(r"^[A-Za-z]{3}$")
_FUENTES_FACTURA = ("manual", "automatico", "revision", "sin_auditoria")
_ETIQUETAS_ESTADO_FACTURA = {
    "LISTO": "Listo",
    "EXCEPCION": "Excepción",
    "SIN_AUDITORIA": "Sin auditoría",
}
_ETIQUETAS_FUENTE_FACTURA = {
    "manual": "Manual",
    "automatico": "Automático",
    "revision": "Revisión",
    "sin_auditoria": "Sin auditoría",
}
_VEREDICTOS_VERDAD = ("verificado", "parcial", "con_contradicciones", "no_verificable", "sin_verificar")
_ETIQUETAS_VERDAD = {
    "verificado": "Verificado",
    "parcial": "Parcial",
    "con_contradicciones": "Con contradicciones",
    "no_verificable": "No verificable",
    "sin_verificar": "Sin verificar",
}
_ORDEN_VERDAD = {clave: indice for indice, clave in enumerate(_VEREDICTOS_VERDAD)}
_ETIQUETAS_ESTATUS_SAT = ETIQUETAS_ESTATUS_SAT_COMPARTIDAS

_COLUMNAS_FILTRO_FACTURA = (
    "fecha",
    "tipo",
    "emisor",
    "cliente",
    "rfc_emisor",
    "lado",
    "uuid",
    "subtotal",
    "iva",
    "total",
    "moneda",
    "metodo_pago",
    "cuenta",
    "estatus_sat",
    "estado",
    "fuente",
    "verdad",
    "bloqueos",
    "hallazgos",
    "segunda_revision",
    "aviso",
)
_ALIAS_ORDEN_FACTURA = {
    "nombre_emisor": "emisor",
    "nombre_receptor": "cliente",
    "rfc_receptor": "cliente",
    "uuid_cfdi": "uuid",
    "iva_trasladado": "iva",
    "estado_auditoria": "estado",
    "fuente_estado": "fuente",
    "verdad_veredicto": "verdad",
    "bloqueos_abiertos": "bloqueos",
    "tipo_cfdi": "tipo",
    "lado_etiqueta": "lado",
    "segunda_revision_etiqueta": "segunda_revision",
}
_ETIQUETAS_SEGUNDA_REVISION = {
    "si": "Sí",
    "no": "No",
    "pendiente": "Pendiente",
    "excluida": "Excluida",
}
_ORDEN_SEGUNDA_REVISION = {clave: indice for indice, clave in enumerate(("si", "no", "pendiente", "excluida"))}
_FILTRO_SEGUNDA_POR_ETIQUETA = {
    "si": "si",
    "no": "no",
    "pendiente": "pendiente",
    "excluida": "excluida",
}
_MOTIVOS_SEGUNDA_REVISION = {
    "sin_segunda_revision": "Falta su segunda revisión completa",
    "sin_auditoria_sistema": "Falta la nueva auditoría del sistema",
    "sin_confirmacion": "Falta la confirmación de otra persona",
    "excepcion": "Está en excepción",
    "en_revision": "Está en revisión por un bloqueo posterior",
    "sin_auditoria": "Sin auditoría o sin terminar",
}
_MOTIVOS_EXCLUSION_SEGUNDA = {
    "cancelada": "Cancelada",
    "traslado": "Traslado",
}


def _clasificar_segunda_revision(item: dict | None) -> dict[str, Any]:
    """Traduce la evaluación de segunda revisión a lo visible en la bandeja.

    Sí: auditoría del sistema y confirmación vigentes. No: el resultado no es
    Listo (Excepción o Sin auditoría). Pendiente: está Listo pero falta uno de
    los dos pasos. Excluida: no se exige por cancelación SAT confirmada o
    traslado T con XML. Los cuatro estados suman todas las facturas filtradas.
    """
    if not item:
        return {
            "segunda_revision_estado": "no",
            "segunda_revision_etiqueta": _ETIQUETAS_SEGUNDA_REVISION["no"],
            "segunda_revision_motivo": "Sin revisión calculada",
        }
    exclusion = item.get("exclusion")
    if exclusion:
        motivo = _MOTIVOS_EXCLUSION_SEGUNDA.get(str(exclusion).strip().lower(), str(exclusion))
        return {
            "segunda_revision_estado": "excluida",
            "segunda_revision_etiqueta": _ETIQUETAS_SEGUNDA_REVISION["excluida"],
            "segunda_revision_motivo": motivo,
        }
    if item.get("revision"):
        return {
            "segunda_revision_estado": "si",
            "segunda_revision_etiqueta": _ETIQUETAS_SEGUNDA_REVISION["si"],
            "segunda_revision_motivo": None,
        }
    estado = str((item.get("efectivo") or {}).get("estado") or "SIN_AUDITORIA")
    codigo = "pendiente" if estado == "LISTO" else "no"
    motivo_codigo = str(item.get("motivo") or ("sin_segunda_revision" if codigo == "pendiente" else "sin_auditoria"))
    motivo = _MOTIVOS_SEGUNDA_REVISION.get(motivo_codigo, "Requiere revisión")
    return {
        "segunda_revision_estado": codigo,
        "segunda_revision_etiqueta": _ETIQUETAS_SEGUNDA_REVISION[codigo],
        "segunda_revision_motivo": motivo,
    }


def _anotar_factura(factura: dict, item: dict | None, empresa_rfc: Any) -> None:
    lado = lado_factura(empresa_rfc, factura.get("rfc_emisor"), factura.get("rfc_receptor"))
    factura["lado"] = lado
    factura["lado_etiqueta"] = ETIQUETAS_LADO.get(lado, lado)
    factura.update(_clasificar_segunda_revision(item))


def _normalizar_filtro_lado(valor: str | None) -> str | None:
    if not valor or not valor.strip():
        return None
    normalizado = _normalizar_filtro(valor).replace(" ", "_")
    mapa = {
        "emitida": "emitidas",
        "emitidas": "emitidas",
        "recibida": "recibidas",
        "recibidas": "recibidas",
        "sin_lado": "sin_lado",
        "sin_lado_identificado": "sin_lado",
    }
    if normalizado not in mapa:
        raise HTTPException(status_code=422, detail="El lado debe ser emitida, recibida o sin lado identificado.")
    return mapa[normalizado]


def _normalizar_filtro_segunda(valor: str | None) -> str | None:
    if not valor or not valor.strip():
        return None
    normalizado = _normalizar_filtro(valor)
    mapa = {"si": "si", "no": "no", "pendiente": "pendiente", "excluida": "excluida"}
    if normalizado not in mapa:
        raise HTTPException(status_code=422, detail="La segunda revisión debe ser sí, no, pendiente o excluida.")
    return mapa[normalizado]


def _normalizar_filtro_verdad(valor: str | None, *, estricto: bool = True) -> str | None:
    if not valor or not str(valor).strip():
        return None
    normalizado = _normalizar_filtro(valor).replace(" ", "_")
    mapa = {
        "verificado": "verificado",
        "verificada": "verificado",
        "verificadas": "verificado",
        "parcial": "parcial",
        "parciales": "parcial",
        "con_contradicciones": "con_contradicciones",
        "con_contradiccion": "con_contradicciones",
        "con_contradicciones_abiertas": "con_contradicciones",
        "contradicciones": "con_contradicciones",
        "contradicho": "con_contradicciones",
        "no_verificable": "no_verificable",
        "no_verificables": "no_verificable",
        "sin_verificar": "sin_verificar",
        "sin_verificacion": "sin_verificar",
    }
    if normalizado not in mapa:
        if estricto:
            raise HTTPException(
                status_code=422,
                detail="La Fuente de verdad debe ser verificado, parcial, con_contradicciones, no_verificable o sin_verificar.",
            )
        return None
    return mapa[normalizado]


def _normalizar_filtro(valor: Any) -> str:
    texto = unicodedata.normalize("NFD", str(valor or ""))
    return "".join(c for c in texto if not unicodedata.combining(c)).casefold().strip()


def _fecha_ddmmaaaa(valor: Any) -> str:
    if not valor:
        return ""
    try:
        return date.fromisoformat(str(valor)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(valor)


def _fecha_hora_local(valor: Any, zona: ZoneInfo | None) -> str:
    """Fecha dd/mm/aaaa de un timestamp en la zona local del navegador.

    Las consultas SAT se guardan en UTC; sin convertir, una consulta del 20/12
    a las 20:00 de México aparecía como 21/12. El huso que envía el navegador
    define filtro y presentación, con America/Mexico_City por omisión.
    """
    if not valor:
        return ""
    texto = str(valor).strip()
    if "T" in texto or " " in texto:
        try:
            fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
            if fecha.tzinfo is None:
                fecha = fecha.replace(tzinfo=timezone.utc)
            if zona is not None:
                fecha = fecha.astimezone(zona)
            return fecha.strftime("%d/%m/%Y")
        except ValueError:
            pass
    return _fecha_ddmmaaaa(valor)


def _importe_decimal(valor: Any) -> Decimal:
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _importe_texto(valor: Decimal) -> str:
    return f"{valor.quantize(Decimal('0.01')):.2f}"


def _aviso_factura(fila: dict) -> str:
    if fila.get("regreso_revision"):
        return "Regresó a revisión"
    if fila.get("cambio_despues_ajuste"):
        return "Cambio después del ajuste"
    return "Sin aviso"


def _presentacion_factura(fila: dict, zona: ZoneInfo | None = None) -> dict[str, str]:
    estado = fila.get("estado_auditoria") or "SIN_AUDITORIA"
    fuente = fila.get("fuente_estado") or "sin_auditoria"
    estatus_code = fila.get("estatus_sat_visible") or estatus_sat_visible_fn(
        fila.get("sat_consultado_en"), fila.get("sat_estado")
    )
    estatus_label = _ETIQUETAS_ESTATUS_SAT.get(estatus_code, estatus_code)
    verdad_codigo = str(fila.get("verdad_veredicto") or "sin_verificar")
    verdad_etiqueta = _ETIQUETAS_VERDAD.get(verdad_codigo, verdad_codigo)
    consulta = _fecha_hora_local(fila.get("sat_consultado_en"), zona)
    segunda_codigo = str(fila.get("segunda_revision_estado") or "no")
    segunda_etiqueta = _ETIQUETAS_SEGUNDA_REVISION.get(segunda_codigo, segunda_codigo)
    segunda_motivo = fila.get("segunda_revision_motivo")
    cliente_nombre = str(fila.get("nombre_receptor") or "").strip()
    if not cliente_nombre:
        cliente_nombre = str(fila.get("rfc_receptor") or "")
    cliente_rfc = str(fila.get("rfc_receptor") or "")
    return {
        "fecha": f"{_fecha_ddmmaaaa(fila.get('fecha'))} {fila.get('fecha') or ''}".strip(),
        "tipo": str(fila.get("tipo") or ""),
        "emisor": str(fila.get("nombre_emisor") or ""),
        "cliente": f"{cliente_nombre} {cliente_rfc}".strip(),
        "rfc_emisor": str(fila.get("rfc_emisor") or ""),
        "lado": str(fila.get("lado_etiqueta") or ""),
        "uuid": str(fila.get("uuid_cfdi") or ""),
        "subtotal": str(fila.get("subtotal") or "0.00"),
        "iva": str(fila.get("iva_trasladado") or "0.00"),
        "total": str(fila.get("total") or "0.00"),
        "moneda": str(fila.get("moneda") or ""),
        "metodo_pago": str(fila.get("metodo_pago") or "").strip(),
        "cuenta": str(fila.get("cuenta") or "Sin asignar"),
        "estatus_sat": f"{estatus_label} {consulta}".strip(),
        "estado": _ETIQUETAS_ESTADO_FACTURA.get(estado, estado),
        "fuente": _ETIQUETAS_FUENTE_FACTURA.get(fuente, fuente),
        "verdad": verdad_etiqueta,
        "bloqueos": str(int(fila.get("bloqueos_abiertos") or 0)),
        "hallazgos": str(int(fila.get("hallazgos") or 0)),
        "segunda_revision": f"{segunda_etiqueta} · {segunda_motivo}" if segunda_motivo else segunda_etiqueta,
        "aviso": _aviso_factura(fila),
    }


def _clave_orden_factura(fila: dict, presentacion: dict[str, str], clave: str) -> Any:
    if clave == "fecha":
        return str(fila.get("fecha") or "")
    if clave == "tipo":
        return presentacion["tipo"].upper()
    if clave == "emisor":
        return _normalizar_filtro(presentacion["emisor"])
    if clave == "cliente":
        nombre_cliente = str(fila.get("nombre_receptor") or "").strip() or str(fila.get("rfc_receptor") or "")
        return _normalizar_filtro(nombre_cliente)
    if clave == "rfc_emisor":
        return presentacion["rfc_emisor"].upper()
    if clave == "lado":
        return GRUPOS_LADO.index(fila.get("lado")) if fila.get("lado") in GRUPOS_LADO else None
    if clave == "uuid":
        return presentacion["uuid"].lower()
    if clave == "subtotal":
        return _importe_decimal(fila.get("subtotal"))
    if clave == "iva":
        return _importe_decimal(fila.get("iva_trasladado"))
    if clave == "total":
        return _importe_decimal(fila.get("total"))
    if clave == "moneda":
        return presentacion["moneda"].upper()
    if clave == "metodo_pago":
        return presentacion["metodo_pago"].upper()
    if clave == "cuenta":
        return _normalizar_filtro(presentacion["cuenta"])
    if clave == "estatus_sat":
        return _normalizar_filtro(presentacion["estatus_sat"])
    if clave == "estado":
        return presentacion["estado"].casefold()
    if clave == "fuente":
        return presentacion["fuente"].casefold()
    if clave == "verdad":
        return _ORDEN_VERDAD.get(str(fila.get("verdad_veredicto") or "sin_verificar"))
    if clave == "bloqueos":
        return int(fila.get("bloqueos_abiertos") or 0)
    if clave == "hallazgos":
        return int(fila.get("hallazgos") or 0)
    if clave == "segunda_revision":
        return _ORDEN_SEGUNDA_REVISION.get(str(fila.get("segunda_revision_estado") or "no"))
    if clave == "aviso":
        return _normalizar_filtro(presentacion["aviso"])
    return ""


def _ordenar_facturas(filas: list[dict], presentacion: list[dict[str, str]], clave: str, direccion: str) -> None:
    """Ordena en sitio; los vacíos van siempre al final y los empates conservan el orden base."""
    valores = [_clave_orden_factura(fila, pres, clave) for fila, pres in zip(filas, presentacion)]

    def comparar(i: int, j: int) -> int:
        a, b = valores[i], valores[j]
        vacio_a = a is None or a == ""
        vacio_b = b is None or b == ""
        if vacio_a or vacio_b:
            if vacio_a and vacio_b:
                return 0
            return 1 if vacio_a else -1
        try:
            resultado = (a > b) - (a < b)
        except TypeError:
            a_txt, b_txt = str(a), str(b)
            resultado = (a_txt > b_txt) - (a_txt < b_txt)
        return -resultado if direccion == "desc" else resultado

    ordenados = sorted(range(len(filas)), key=cmp_to_key(comparar))
    filas[:] = [filas[i] for i in ordenados]
    presentacion[:] = [presentacion[i] for i in ordenados]


class CopiaHojaEntrada(BaseModel):
    hoja: str = Field(min_length=1, max_length=80)
    periodo: str = Field(min_length=1, max_length=24)
    filas: int = Field(ge=0, le=500000)
    columnas: int = Field(ge=0, le=500)


class ExcepcionEntrada(BaseModel):
    estado: str = Field(pattern="^(abierto|en_revision|resuelto|aceptado)$")
    nota: str | None = Field(default=None, max_length=1000)


def crear_router(conexion, bitacora, sesion_actual) -> tuple[APIRouter, APIRouter]:
    """Devuelve (router general, router de hallazgos y excepciones).

    El segundo solo lo monta Auditoría; Contabilidad publica únicamente
    trabajos, archivos, facturas y su detalle.
    """
    router = APIRouter()
    router_excepciones = APIRouter()

    def _exigir_escritura(sesion: dict, roles: tuple[str, ...] = ("administrador", "fiscalista", "capturista")) -> None:
        if sesion["rol"] not in roles:
            raise HTTPException(status_code=403, detail="Tu rol es de solo lectura para esta operación.")

    @router.post("/api/v1/exportaciones/copia-hoja", status_code=201)
    def registrar_copia_hoja(entrada: CopiaHojaEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        exportacion.exigir_exportacion(sesion)
        hoja = entrada.hoja.strip()
        periodo = entrada.periodo.strip()
        if not re.fullmatch(r"[A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ _.-]+", hoja):
            raise HTTPException(status_code=422, detail="El nombre de la hoja copiada no es válido.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", periodo):
            raise HTTPException(status_code=422, detail="El periodo de la hoja copiada no es válido.")
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "hoja_copiada",
                {
                    "hoja": hoja,
                    "periodo": periodo,
                    "filas": int(entrada.filas),
                    "columnas": int(entrada.columnas),
                },
            )
        return {"ok": True, "hoja": hoja, "periodo": periodo, "filas": int(entrada.filas)}

    def _parametros_publicos(parametros: Any) -> dict:
        if isinstance(parametros, str):
            parametros = json.loads(parametros or "{}")
        datos = dict(parametros or {})
        datos.pop("ruta_relativa", None)
        return datos

    def _trabajo_publico(fila: dict) -> dict:
        return {
            "id": str(fila["id"]),
            "tipo": fila["tipo"],
            "origen": fila.get("origen") or "escritorio",
            "estado": fila["estado"],
            "progreso": fila["progreso"],
            "parametros": _parametros_publicos(fila.get("parametros")),
            "resultado": fila.get("resultado"),
            "error": fila.get("error"),
            "intentos": fila["intentos"],
            "usuario_id": str(fila["usuario_id"]) if fila.get("usuario_id") else None,
            "creado_en": _iso(fila.get("creado_en")),
            "iniciado_en": _iso(fila.get("iniciado_en")),
            "terminado_en": _iso(fila.get("terminado_en")),
        }

    # --- trabajos y carga ------------------------------------------------
    @router.get("/api/v1/trabajos")
    def listar_trabajos(
        sesion: dict = Depends(sesion_actual),
        estado: str | None = None,
        limite: int = 50,
    ) -> dict:
        limite = max(1, min(limite, 200))
        with conexion(sesion["tenant_id"]) as con:
            if estado:
                filas = con.execute(
                    "SELECT * FROM trabajos WHERE estado = %s ORDER BY creado_en DESC LIMIT %s",
                    (estado, limite),
                ).fetchall()
            else:
                filas = con.execute(
                    "SELECT * FROM trabajos ORDER BY creado_en DESC LIMIT %s", (limite,)
                ).fetchall()
        return {"trabajos": [_trabajo_publico(f) for f in filas]}

    @router.get("/api/v1/trabajos/{trabajo_id}")
    def detalle_trabajo(trabajo_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute("SELECT * FROM trabajos WHERE id = %s", (trabajo_id,)).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Trabajo no encontrado.")
        return {"trabajo": _trabajo_publico(fila)}

    @router.post("/api/v1/archivos", status_code=202)
    async def subir_archivo(
        archivo: UploadFile = File(...),
        usar_ia: bool = Form(False),
        mapeo: str | None = Form(None),
        sesion: dict = Depends(sesion_actual),
    ) -> dict:
        _exigir_escritura(sesion)
        nombre = archivo.filename or "archivo"
        limite = almacen.maximo_bytes()
        datos = await archivo.read(limite + 1)
        if not datos:
            raise HTTPException(status_code=400, detail="El archivo está vacío.")
        if len(datos) > limite:
            raise HTTPException(status_code=413, detail=almacen.texto_maximo())
        plantilla = (mapeo or "").strip() or None
        if plantilla:
            if len(plantilla) > 80:
                raise HTTPException(status_code=400, detail="El nombre de la plantilla de mapeo es inválido.")
            with conexion(sesion["tenant_id"]) as con:
                existe = con.execute(
                    "SELECT 1 FROM canales_config WHERE tipo = 'excel_mapeo' AND nombre = %s AND activo",
                    (plantilla,),
                ).fetchone()
            if not existe:
                raise HTTPException(status_code=404, detail=f"Plantilla de mapeo no encontrada: {plantilla}.")
        trabajo_id = uuid4()
        try:
            # El almacén puede estar en la red: guardar no detiene a los demás.
            meta = await run_in_threadpool(
                almacen.guardar, str(sesion["tenant_id"]), str(trabajo_id), nombre, datos
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except OSError as error:
            raise HTTPException(
                status_code=503,
                detail="No se pudo guardar el archivo original; no se importó nada. Inténtalo de nuevo.",
            ) from error
        parametros = {
            "ruta_relativa": meta["ruta_relativa"],
            "nombre_original": meta["nombre_original"],
            "sha256": meta["sha256"],
            "tamano": meta["tamano"],
            "usar_ia": bool(usar_ia),
        }
        if plantilla:
            parametros["mapeo"] = plantilla
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                INSERT INTO trabajos (id, tenant_id, usuario_id, tipo, estado, parametros, sha256)
                VALUES (%s, %s, %s, 'importacion', 'pendiente', %s::jsonb, %s)
                RETURNING *
                """,
                (
                    str(trabajo_id),
                    str(sesion["tenant_id"]),
                    sesion["usuario_id"],
                    json.dumps(parametros, ensure_ascii=False),
                    meta["sha256"],
                ),
            ).fetchone()
            pausa = con.execute(
                "SELECT pausado, motivo FROM control_automatico_empresa WHERE tenant_id = %s",
                (str(sesion["tenant_id"]),),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "archivo_cargado",
                {
                    "trabajo_id": str(trabajo_id),
                    "nombre": meta["nombre_original"],
                    "sha256": meta["sha256"],
                    "bytes": meta["tamano"],
                    **({"mapeo": plantilla} if plantilla else {}),
                },
            )
        aviso_pausa = None
        if pausa and pausa["pausado"]:
            aviso_pausa = (
                "La empresa está pausada: el archivo quedó en cola y no se procesará hasta reanudar. "
                f"Motivo: {pausa['motivo'] or 'sin motivo'}"
            )
        return {
            "trabajo": _trabajo_publico(fila),
            "empresa_pausada": bool(pausa and pausa["pausado"]),
            "aviso_pausa": aviso_pausa,
        }

    @router.post("/api/v1/trabajos/{trabajo_id}/reintentar", status_code=202)
    def reintentar_trabajo(trabajo_id: str, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_escritura(sesion)
        with conexion(sesion["tenant_id"]) as con:
            fila = con.execute(
                """
                UPDATE trabajos
                   SET estado = 'pendiente', progreso = 0, error = NULL, resultado = NULL,
                       iniciado_en = NULL, terminado_en = NULL
                 WHERE id = %s AND estado = 'fallido'
                RETURNING *
                """,
                (trabajo_id,),
            ).fetchone()
            if not fila:
                raise HTTPException(status_code=409, detail="Solo se pueden reintentar trabajos fallidos.")
            bitacora(con, sesion["tenant_id"], sesion["usuario_id"], "trabajo_reintentado", {"trabajo_id": trabajo_id})
        return {"trabajo": _trabajo_publico(fila)}

    # --- facturas --------------------------------------------------------
    # La bandeja muestra el resultado vigente: un ajuste manual de resultado o
    # de clasificación (flujo_ajustes_manuales, vigente) manda sobre el
    # automático sin borrarlo. Así el conteo, los filtros y los paneles
    # coinciden, y deshacer devuelve el estado anterior.
    _FROM_FACTURA = """
        FROM facturas f
        LEFT JOIN LATERAL (
            SELECT id, estado, cuenta, ejecutada_en
            FROM auditorias au
            WHERE au.factura_id = f.id
            ORDER BY au.ejecutada_en DESC, au.id DESC
            LIMIT 1
        ) a ON TRUE
        LEFT JOIN LATERAL (
            SELECT id, valor_anterior, valor_nuevo, motivo, creado_en, creado_por, resultado_automatico
            FROM flujo_ajustes_manuales am
            WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
              AND am.tipo = 'resultado' AND am.estado = 'vigente'
            ORDER BY am.creado_en DESC, am.id DESC
            LIMIT 1
        ) aj ON TRUE
        LEFT JOIN LATERAL (
            SELECT valor_nuevo, motivo, creado_en, creado_por
            FROM flujo_ajustes_manuales am
            WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
              AND am.tipo = 'clasificacion' AND am.estado = 'vigente'
            ORDER BY am.creado_en DESC, am.id DESC
            LIMIT 1
        ) ac ON TRUE
        LEFT JOIN LATERAL (
            SELECT id, origen, ajuste_id, auditoria_id, estado_anterior, bloqueos_detalle, desde
            FROM flujo_regresos_revision rr
            WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
            ORDER BY rr.desde DESC, rr.id DESC
            LIMIT 1
        ) r ON TRUE
        LEFT JOIN LATERAL (
            SELECT estado, consultado_en
            FROM sat_estatus_cfdi sc
            WHERE sc.tenant_id = f.tenant_id AND sc.factura_id = f.id
              AND sc.consultado_en IS NOT NULL
            ORDER BY sc.consultado_en DESC, sc.id DESC
            LIMIT 1
        ) sc ON TRUE
        LEFT JOIN verdad_expedientes ve
               ON ve.tenant_id = f.tenant_id AND ve.factura_id = f.id
        LEFT JOIN usuarios u ON u.id = aj.creado_por
    """
    _ESTADO_EFECTIVO_SQL = ESTADO_EFECTIVO_SQL
    _SQL_FACTURA = """
        SELECT f.*,
               a.id AS auditoria_id, a.estado AS estado_automatico, a.cuenta AS cuenta_automatica,
               a.ejecutada_en,
               """ + _ESTADO_EFECTIVO_SQL + """ AS estado_auditoria,
               COALESCE(ac.valor_nuevo, a.cuenta) AS cuenta,
               aj.id AS ajuste_resultado_id,
               aj.valor_anterior AS ajuste_resultado_anterior,
               aj.valor_nuevo AS ajuste_resultado_valor,
               aj.motivo AS ajuste_resultado_motivo,
               aj.creado_en AS ajuste_resultado_creado_en,
               aj.creado_por AS ajuste_resultado_creado_por,
               u.email AS ajuste_resultado_email,
               u.nombre AS ajuste_resultado_nombre,
               ac.valor_nuevo AS ajuste_clasificacion_valor,
               aj.resultado_automatico AS ajuste_resultado_automatico,
               r.id AS regreso_id, r.origen AS regreso_origen, r.ajuste_id AS regreso_ajuste_id,
               r.auditoria_id AS regreso_auditoria_id, r.estado_anterior AS regreso_estado_anterior,
               r.bloqueos_detalle AS regreso_bloqueos_detalle, r.desde AS regreso_desde,
               sc.estado AS sat_estado, sc.consultado_en AS sat_consultado_en,
               ve.veredicto AS verdad_veredicto, ve.calculado_en AS verdad_calculado_en,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id) AS total_hallazgos,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id AND h.gravedad = 'BLOQUEO') AS bloqueos,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id AND h.gravedad = 'ALERTA') AS alertas,
               (SELECT count(*) FROM hallazgos h WHERE h.auditoria_id = a.id
                  AND h.gravedad = 'BLOQUEO' AND h.estado IN ('abierto', 'en_revision')) AS bloqueos_abiertos_automaticos,
               (SELECT COALESCE(json_agg(json_build_object(
                           'gate', h.gate, 'codigo', h.codigo, 'gravedad', h.gravedad,
                           'mensaje', h.mensaje, 'esperado', h.esperado, 'encontrado', h.encontrado
                        ) ORDER BY h.id), '[]'::json)
                  FROM hallazgos h
                 WHERE h.auditoria_id = a.id AND h.gravedad = 'BLOQUEO') AS bloqueos_detalle
        """ + _FROM_FACTURA

    def _cambio_ajuste_fila(f: dict) -> dict:
        automatico = {
            "auditoria_id": str(f["auditoria_id"]) if f.get("auditoria_id") else None,
            "hallazgos": f.get("bloqueos_detalle") or [],
        }
        ajustes = []
        if f.get("ajuste_resultado_id"):
            ajustes = [{
                "tipo": "resultado",
                "estado": "vigente",
                "valor_nuevo": f.get("ajuste_resultado_valor"),
                "resultado_automatico": f.get("ajuste_resultado_automatico"),
            }]
        return evaluar_cambio_despues_ajuste(
            automatico, ajustes, estatus_sat=f.get("estatus_sat"), version_factura=f.get("xml_hash")
        )

    def _regreso_fila(f: dict, estado_efectivo: str, cambio: dict | None = None) -> dict | None:
        if f.get("regreso_id"):
            detalle = f.get("regreso_bloqueos_detalle") or []
            if isinstance(detalle, str):
                try:
                    detalle = json.loads(detalle)
                except json.JSONDecodeError:
                    detalle = []
            codigos = ", ".join(sorted({str(h.get("codigo") or "") for h in detalle if isinstance(h, dict) and h.get("codigo")}))
            desde = _iso(f.get("regreso_desde"))
            origen = f.get("regreso_origen") or "automatico"
            cambio = cambio if cambio is not None else _cambio_ajuste_fila(f)
            if detalle:
                aviso = (
                    f"Regresó a revisión (EXCEPCION) el {desde or 'momento'} por {len(detalle)} bloqueo(s)"
                    + (f": {codigos}" if codigos else "")
                    + ". Un rol autorizado puede volver a marcarla LISTO con motivo."
                )
            elif cambio.get("cambio_version_factura") or origen == "manual":
                aviso = (
                    f"La factura cambió de versión del XML después del ajuste manual y regresó a revisión "
                    f"(EXCEPCION) el {desde or 'momento'}. La aceptación valía para la versión anterior; "
                    "un rol autorizado puede revisarla y volver a marcarla LISTO con motivo."
                )
            else:
                aviso = (
                    f"Regresó a revisión (EXCEPCION) el {desde or 'momento'}. "
                    "Un rol autorizado puede volver a marcarla LISTO con motivo."
                )
            return {
                "id": str(f["regreso_id"]),
                "origen": origen,
                "desde": desde,
                "estado_anterior": f.get("regreso_estado_anterior") or "LISTO",
                "bloqueos_detalle": detalle,
                "auditoria_id": str(f["regreso_auditoria_id"]) if f.get("regreso_auditoria_id") else None,
                "ajuste_id": str(f["regreso_ajuste_id"]) if f.get("regreso_ajuste_id") else None,
                "aviso": aviso,
            }
        if estado_efectivo != "EXCEPCION":
            return None
        # Regreso detectado al vuelo cuando el estatus SAT cambió directamente
        # en la base antes de materializar el registro de regreso.
        base = f.get("ajuste_resultado_valor") if f.get("ajuste_resultado_id") else (f.get("estado_automatico") or "SIN_AUDITORIA")
        if base != "LISTO":
            return None
        sintetico = bloqueo_vigencia_sintetico(f.get("estatus_sat"))
        if not sintetico:
            return None
        origen = "manual" if f.get("ajuste_resultado_id") else "automatico"
        detalle = [{
            "gate": sintetico["gate"],
            "codigo": sintetico["codigo"],
            "mensaje": sintetico["mensaje"],
            "esperado": sintetico["esperado"],
            "encontrado": sintetico["encontrado"],
        }]
        desde = _iso(f.get("sat_consultado_en") or f.get("ejecutada_en"))
        return {
            "id": None,
            "origen": origen,
            "desde": desde,
            "estado_anterior": "LISTO",
            "bloqueos_detalle": detalle,
            "auditoria_id": str(f["auditoria_id"]) if f.get("auditoria_id") else None,
            "ajuste_id": str(f["ajuste_resultado_id"]) if f.get("ajuste_resultado_id") else None,
            "aviso": (
                f"Regresó a revisión (EXCEPCION) el {desde or 'momento'} por 1 bloqueo: VIG_ESTATUS. "
                "Un rol autorizado puede volver a marcarla LISTO con motivo."
            ),
        }

    def _factura_lista(f: dict) -> dict:
        ajuste_manual = None
        if f.get("ajuste_resultado_id"):
            ajuste_manual = {
                "id": str(f["ajuste_resultado_id"]),
                "valor_anterior": f.get("ajuste_resultado_anterior"),
                "valor_nuevo": f.get("ajuste_resultado_valor"),
                "motivo": f.get("ajuste_resultado_motivo"),
                "creado_en": _iso(f.get("ajuste_resultado_creado_en")),
                "creado_por": {
                    "id": str(f["ajuste_resultado_creado_por"]) if f.get("ajuste_resultado_creado_por") else None,
                    "email": f.get("ajuste_resultado_email"),
                    "nombre": f.get("ajuste_resultado_nombre"),
                },
            }
        estado_manual = f.get("ajuste_resultado_valor")
        estado_auto = f.get("estado_automatico") or "SIN_AUDITORIA"
        estado_efectivo = f.get("estado_auditoria") or "SIN_AUDITORIA"
        cambio = _cambio_ajuste_fila(f)
        regreso = _regreso_fila(f, estado_efectivo, cambio)
        fuente_estado = (
            "revision"
            if regreso
            else ("manual" if estado_manual else ("automatico" if f.get("estado_automatico") else "sin_auditoria"))
        )
        if estado_efectivo == "LISTO":
            bloqueos_abiertos = 0 if estado_manual == "LISTO" else int(f["bloqueos_abiertos_automaticos"] or 0)
        elif regreso:
            bloqueos_abiertos = max(
                int(cambio["bloqueos_nuevos_despues_ajuste"] or 0),
                int(f["bloqueos_abiertos_automaticos"] or 0),
                len(regreso.get("bloqueos_detalle") or []),
            )
        else:
            bloqueos_abiertos = int(f["bloqueos_abiertos_automaticos"] or 0)
        return {
            "id": str(f["id"]),
            "uuid_cfdi": f["uuid_cfdi"],
            "tipo": f["tipo"],
            "rfc_emisor": f["rfc_emisor"],
            "nombre_emisor": f["nombre_emisor"],
            "rfc_receptor": f["rfc_receptor"],
            "nombre_receptor": f.get("nombre_receptor") or "",
            "fecha": f["fecha"].isoformat(),
            "moneda": f["moneda"],
            "tipo_cambio": _texto(f["tipo_cambio"]),
            "metodo_pago": str(f["metodo_pago"] or "").strip(),
            "forma_pago": f["forma_pago"],
            "subtotal": _texto(f["subtotal"]),
            "descuento": _texto(f["descuento"]),
            "total": _texto(f["total"]),
            "iva_trasladado": _texto(f["iva_trasladado"]),
            "iva_retenido": _texto(f["iva_retenido"]),
            "isr_retenido": _texto(f["isr_retenido"]),
            "ieps": _texto(f["ieps"]),
            "estatus_sat": f["estatus_sat"],
            "sat_consultado_en": _iso(f.get("sat_consultado_en")),
            "sat_estado": f.get("sat_estado"),
            "estatus_sat_visible": estatus_sat_visible_fn(f.get("sat_consultado_en"), f.get("sat_estado")),
            "estado_auditoria": estado_efectivo,
            "estado_automatico": estado_auto,
            "cuenta_automatica": f.get("cuenta_automatica"),
            "fuente_estado": fuente_estado,
            "verdad_veredicto": f.get("verdad_veredicto") or "sin_verificar",
            "verdad_calculado_en": _iso(f.get("verdad_calculado_en")),
            "ajuste_manual": ajuste_manual,
            "cuenta": f["cuenta"],
            "ejecutada_en": _iso(f["ejecutada_en"]),
            "hallazgos": f["total_hallazgos"],
            "bloqueos": f["bloqueos"],
            "alertas": f["alertas"],
            "bloqueos_abiertos": bloqueos_abiertos,
            "bloqueos_abiertos_automaticos": int(f["bloqueos_abiertos_automaticos"] or 0),
            **cambio,
            "regreso_revision": regreso,
            "en_revision_por_bloqueo": bool(regreso),
            "regresada_en": regreso.get("desde") if regreso else None,
            "ajuste_clasificacion": f.get("ajuste_clasificacion_valor"),
            "desglose_impuestos": bool(f.get("desglose_impuestos")),
        }

    def _facturas_filtradas(
        sesion: dict,
        *,
        estado: str | None = None,
        texto: str | None = None,
        anio: int | None = None,
        mes: int | None = None,
        tipo: str | None = None,
        moneda: str | None = None,
        fuente: str | None = None,
        verdad: str | None = None,
        lado: str | None = None,
        segunda_revision: str | None = None,
        huso: str | None = None,
        con_bloqueos: bool = False,
        con_hallazgos: bool = False,
        orden: str = "fecha",
        direccion: str = "desc",
        columnas_filtro: dict[str, str | None] | None = None,
    ) -> dict:
        """Mismo cálculo de filtros, orden y totales para pantalla y exportación."""
        def validar_texto(valor: str | None, nombre: str, max_largo: int = 200) -> str | None:
            if valor is None:
                return None
            try:
                rechazar_nulo(valor, nombre)
            except ErrorPanel as error:
                raise HTTPException(status_code=error.status, detail=error.mensaje) from error
            limpio = valor.strip()
            if len(limpio) > max_largo:
                raise HTTPException(status_code=422, detail=f"{nombre} es demasiado largo.")
            return limpio

        estado = validar_texto(estado, "El estado", 40)
        texto = validar_texto(texto, "El texto", 200)
        if anio is not None and not (2000 <= anio <= 2100):
            raise HTTPException(status_code=422, detail="El año debe estar entre 2000 y 2100.")
        if mes is not None and not (1 <= mes <= 12):
            raise HTTPException(status_code=422, detail="El mes debe estar entre 1 y 12.")
        tipo = validar_texto(tipo, "El tipo de comprobante", 8)
        if tipo:
            if not _RE_TIPO_CFDI.fullmatch(tipo):
                raise HTTPException(status_code=422, detail="El tipo de comprobante debe ser una letra (I, E, P, N o T).")
            tipo = tipo.upper()
        moneda = validar_texto(moneda, "La moneda", 8)
        if moneda:
            if not _RE_MONEDA.fullmatch(moneda):
                raise HTTPException(status_code=422, detail="La moneda debe tener tres letras, por ejemplo MXN o USD.")
            moneda = moneda.upper()
        fuente = validar_texto(fuente, "La fuente", 24)
        if fuente:
            fuente = fuente.lower()
            if fuente not in _FUENTES_FACTURA:
                raise HTTPException(status_code=422, detail="La fuente debe ser manual, automatico, revision o sin_auditoria.")
        verdad = _normalizar_filtro_verdad(
            validar_texto(verdad, "La Fuente de verdad", 40)
        )
        lado = _normalizar_filtro_lado(validar_texto(lado, "El lado", 32))
        segunda_revision = _normalizar_filtro_segunda(
            validar_texto(segunda_revision, "La segunda revisión", 24)
        )
        nombre_huso = validar_texto(huso, "El huso horario", 64) or "America/Mexico_City"
        try:
            zona = ZoneInfo(nombre_huso)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise HTTPException(status_code=422, detail=f"El huso horario no es válido: {nombre_huso}.") from error
        orden = (validar_texto(orden, "La columna de orden", 40) or "fecha").lower()
        orden = _ALIAS_ORDEN_FACTURA.get(orden, orden)
        if orden not in _COLUMNAS_FILTRO_FACTURA:
            raise HTTPException(status_code=422, detail="La columna de orden no es válida.")
        direccion = (validar_texto(direccion, "La dirección", 8) or "desc").lower()
        if direccion not in ("asc", "desc"):
            raise HTTPException(status_code=422, detail="La dirección debe ser asc o desc.")

        condiciones: list[str] = []
        valores: list[Any] = []
        if estado:
            condiciones.append(_ESTADO_EFECTIVO_SQL + " = %s")
            valores.append(estado.upper())
        if texto:
            patron = f"%{texto}%"
            condiciones.append(
                "(f.uuid_cfdi ILIKE %s OR f.nombre_emisor ILIKE %s OR f.rfc_emisor ILIKE %s"
                " OR f.rfc_receptor ILIKE %s OR f.nombre_receptor ILIKE %s)"
            )
            valores.extend([patron, patron, patron, patron, patron])
        if anio is not None:
            condiciones.append("EXTRACT(YEAR FROM f.fecha) = %s")
            valores.append(anio)
        if mes is not None:
            condiciones.append("EXTRACT(MONTH FROM f.fecha) = %s")
            valores.append(mes)
        if tipo:
            condiciones.append("upper(f.tipo) = %s")
            valores.append(tipo)
        if moneda:
            condiciones.append("upper(f.moneda) = %s")
            valores.append(moneda)

        filtros_columna: dict[str, str] = {}
        for clave in _COLUMNAS_FILTRO_FACTURA:
            valor = validar_texto((columnas_filtro or {}).get(clave), f"El filtro de la columna {clave}")
            if valor:
                filtros_columna[clave] = valor

        parametros_sql: list[Any] = list(valores)
        # El mismo pipeline de _SQL_FACTURA y evaluar_facturas_lote que la bandeja.
        donde = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        sql = _SQL_FACTURA + donde + " ORDER BY f.fecha DESC, f.creado_en DESC, f.id DESC"
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(sql, parametros_sql).fetchall()
            evaluados = evaluar_facturas_lote(
                con, sesion["tenant_id"], [dict(fila) for fila in filas]
            )
        evaluados_por_id = {str(item["factura"]["id"]): item for item in evaluados}

        # Se filtra, ordena y pagina en servidor sobre el mismo cálculo de
        # estado efectivo que usa la bandeja. Los filtros derivados (fuente,
        # bloqueos abiertos, estatus SAT, lado, segunda revisión y columnas
        # visibles) se aplican sobre la presentación, después de _factura_lista.
        facturas: list[dict] = []
        presentaciones: list[dict[str, str]] = []
        for fila in filas:
            factura = _factura_lista(dict(fila))
            _anotar_factura(
                factura, evaluados_por_id.get(str(fila["id"])), sesion.get("empresa_rfc")
            )
            facturas.append(factura)
            presentaciones.append(_presentacion_factura(factura, zona))
        if fuente:
            conservar = [i for i, fila in enumerate(facturas) if fila.get("fuente_estado") == fuente]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if verdad:
            conservar = [
                i for i, fila in enumerate(facturas)
                if (fila.get("verdad_veredicto") or "sin_verificar") == verdad
            ]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if lado:
            conservar = [i for i, fila in enumerate(facturas) if fila.get("lado") == lado]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if segunda_revision:
            conservar = [
                i for i, fila in enumerate(facturas)
                if fila.get("segunda_revision_estado") == segunda_revision
            ]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if con_bloqueos:
            conservar = [i for i, fila in enumerate(facturas) if int(fila.get("bloqueos_abiertos") or 0) > 0]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if con_hallazgos:
            conservar = [i for i, fila in enumerate(facturas) if int(fila.get("hallazgos") or 0) > 0]
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]
        if filtros_columna:
            conservar = []
            for i, presentacion in enumerate(presentaciones):
                coincide = True
                for clave, filtro in filtros_columna.items():
                    valor = presentacion.get(clave, "")
                    if clave == "verdad":
                        verdad_filtro = _normalizar_filtro_verdad(filtro, estricto=False)
                        if verdad_filtro is not None:
                            coincide = (
                                str(facturas[i].get("verdad_veredicto") or "sin_verificar") == verdad_filtro
                            )
                            if not coincide:
                                break
                            continue
                    if clave == "segunda_revision":
                        estado_filtro = _FILTRO_SEGUNDA_POR_ETIQUETA.get(_normalizar_filtro(filtro))
                        if estado_filtro is not None:
                            coincide = (
                                str(facturas[i].get("segunda_revision_estado") or "no") == estado_filtro
                            )
                            if not coincide:
                                break
                            continue
                    if clave in ("bloqueos", "hallazgos") and filtro.isdigit():
                        coincide = str(int(valor or 0)) == str(int(filtro))
                    elif clave in ("subtotal", "iva", "total"):
                        sin_formato = _normalizar_filtro(filtro).replace(",", "").replace("$", "").replace(" ", "")
                        coincide = sin_formato in _normalizar_filtro(valor).replace(",", "").replace(" ", "")
                    else:
                        coincide = _normalizar_filtro(filtro) in _normalizar_filtro(valor)
                    if not coincide:
                        break
                if coincide:
                    conservar.append(i)
            facturas = [facturas[i] for i in conservar]
            presentaciones = [presentaciones[i] for i in conservar]

        _ordenar_facturas(facturas, presentaciones, orden, direccion)

        por_estado = {"LISTO": 0, "EXCEPCION": 0, "SIN_AUDITORIA": 0}
        por_fuente = {clave: 0 for clave in _FUENTES_FACTURA}
        por_lado = {clave: 0 for clave in GRUPOS_LADO}
        por_segunda_revision = {clave: 0 for clave in _ETIQUETAS_SEGUNDA_REVISION}
        bloqueos_totales = 0
        hallazgos_totales = 0
        con_bloqueos_total = 0
        for fila in facturas:
            estado_fila = fila.get("estado_auditoria") or "SIN_AUDITORIA"
            por_estado[estado_fila] = por_estado.get(estado_fila, 0) + 1
            fuente_fila = fila.get("fuente_estado") or "sin_auditoria"
            por_fuente[fuente_fila] = por_fuente.get(fuente_fila, 0) + 1
            lado_fila = fila.get("lado") or "sin_lado"
            por_lado[lado_fila] = por_lado.get(lado_fila, 0) + 1
            segunda_fila = fila.get("segunda_revision_estado") or "no"
            por_segunda_revision[segunda_fila] = por_segunda_revision.get(segunda_fila, 0) + 1
            bloqueos_fila = int(fila.get("bloqueos_abiertos") or 0)
            bloqueos_totales += bloqueos_fila
            if bloqueos_fila > 0:
                con_bloqueos_total += 1
            hallazgos_totales += int(fila.get("hallazgos") or 0)

        totales = acumular_totales(facturas, sesion.get("empresa_rfc"))
        totales.update({
            "por_estado": por_estado,
            "por_fuente": por_fuente,
            "por_lado": por_lado,
            "por_segunda_revision": por_segunda_revision,
            "con_bloqueos": con_bloqueos_total,
            "bloqueos_abiertos": bloqueos_totales,
            "hallazgos": hallazgos_totales,
        })
        return {
            "facturas": facturas,
            "presentaciones": presentaciones,
            "totales": totales,
            "orden": orden,
            "direccion": direccion,
            "zona": zona,
            "nombre_huso": nombre_huso,
            "filtros_columna": filtros_columna,
        }

    def _columnas_filtro_factura(
        col_fecha=None, col_tipo=None, col_emisor=None, col_cliente=None,
        col_rfc_emisor=None, col_lado=None, col_uuid=None, col_subtotal=None,
        col_iva=None, col_total=None, col_moneda=None, col_metodo_pago=None,
        col_cuenta=None, col_estatus_sat=None, col_estado=None, col_fuente=None,
        col_verdad=None, col_bloqueos=None, col_hallazgos=None,
        col_segunda_revision=None, col_aviso=None,
    ) -> dict[str, str | None]:
        return {
            "fecha": col_fecha, "tipo": col_tipo, "emisor": col_emisor,
            "cliente": col_cliente, "rfc_emisor": col_rfc_emisor, "lado": col_lado,
            "uuid": col_uuid, "subtotal": col_subtotal, "iva": col_iva,
            "total": col_total, "moneda": col_moneda, "metodo_pago": col_metodo_pago,
            "cuenta": col_cuenta, "estatus_sat": col_estatus_sat, "estado": col_estado,
            "fuente": col_fuente, "verdad": col_verdad, "bloqueos": col_bloqueos,
            "hallazgos": col_hallazgos, "segunda_revision": col_segunda_revision,
            "aviso": col_aviso,
        }

    @router.get("/api/v1/facturas")
    def listar_facturas(
        sesion: dict = Depends(sesion_actual),
        estado: str | None = None,
        texto: str | None = None,
        limite: int = 100,
        offset: int = 0,
        anio: int | None = None,
        mes: int | None = None,
        tipo: str | None = None,
        moneda: str | None = None,
        fuente: str | None = None,
        verdad: str | None = None,
        lado: str | None = None,
        segunda_revision: str | None = None,
        huso: str | None = None,
        con_bloqueos: bool = False,
        con_hallazgos: bool = False,
        orden: str = "fecha",
        direccion: str = "desc",
        col_fecha: str | None = None,
        col_tipo: str | None = None,
        col_emisor: str | None = None,
        col_cliente: str | None = None,
        col_rfc_emisor: str | None = None,
        col_lado: str | None = None,
        col_uuid: str | None = None,
        col_subtotal: str | None = None,
        col_iva: str | None = None,
        col_total: str | None = None,
        col_moneda: str | None = None,
        col_metodo_pago: str | None = None,
        col_cuenta: str | None = None,
        col_estatus_sat: str | None = None,
        col_estado: str | None = None,
        col_fuente: str | None = None,
        col_verdad: str | None = None,
        col_bloqueos: str | None = None,
        col_hallazgos: str | None = None,
        col_segunda_revision: str | None = None,
        col_aviso: str | None = None,
    ) -> dict:
        limite = max(1, min(limite, 500))
        offset = max(0, offset)
        inicio_log = time.perf_counter()
        datos = _facturas_filtradas(
            sesion,
            estado=estado, texto=texto, anio=anio, mes=mes, tipo=tipo,
            moneda=moneda, fuente=fuente, verdad=verdad, lado=lado,
            segunda_revision=segunda_revision, huso=huso,
            con_bloqueos=con_bloqueos, con_hallazgos=con_hallazgos,
            orden=orden, direccion=direccion,
            columnas_filtro=_columnas_filtro_factura(
                col_fecha, col_tipo, col_emisor, col_cliente, col_rfc_emisor,
                col_lado, col_uuid, col_subtotal, col_iva, col_total, col_moneda,
                col_metodo_pago, col_cuenta, col_estatus_sat, col_estado, col_fuente,
                col_verdad, col_bloqueos, col_hallazgos, col_segunda_revision, col_aviso,
            ),
        )
        facturas = datos["facturas"]
        total = len(facturas)
        paginas = max(1, (total + limite - 1) // limite)
        pagina = offset // limite + 1
        visibles = facturas[offset : offset + limite]
        print(
            f"GET /api/v1/facturas estado={estado or 'TODAS'} filas={len(visibles)} total={total} "
            f"limite={limite} offset={offset} orden={datos['orden']}/{datos['direccion']} "
            f"duracion_ms={(time.perf_counter() - inicio_log) * 1000:.1f}",
            file=sys.stderr,
            flush=True,
        )
        return {
            "facturas": visibles,
            "total": total,
            "limite": limite,
            "offset": offset,
            "paginas": paginas,
            "pagina": pagina,
            "totales": datos["totales"],
            "orden": {"clave": datos["orden"], "direccion": datos["direccion"]},
        }

    @router.get("/api/v1/facturas/exportacion")
    def exportar_facturas(
        sesion: dict = Depends(sesion_actual),
        estado: str | None = None,
        texto: str | None = None,
        anio: int | None = None,
        mes: int | None = None,
        tipo: str | None = None,
        moneda: str | None = None,
        fuente: str | None = None,
        verdad: str | None = None,
        lado: str | None = None,
        segunda_revision: str | None = None,
        huso: str | None = None,
        con_bloqueos: bool = False,
        con_hallazgos: bool = False,
        orden: str = "fecha",
        direccion: str = "desc",
        col_fecha: str | None = None,
        col_tipo: str | None = None,
        col_emisor: str | None = None,
        col_cliente: str | None = None,
        col_rfc_emisor: str | None = None,
        col_lado: str | None = None,
        col_uuid: str | None = None,
        col_subtotal: str | None = None,
        col_iva: str | None = None,
        col_total: str | None = None,
        col_moneda: str | None = None,
        col_metodo_pago: str | None = None,
        col_cuenta: str | None = None,
        col_estatus_sat: str | None = None,
        col_estado: str | None = None,
        col_fuente: str | None = None,
        col_verdad: str | None = None,
        col_bloqueos: str | None = None,
        col_hallazgos: str | None = None,
        col_segunda_revision: str | None = None,
        col_aviso: str | None = None,
    ):
        exportacion.exigir_exportacion(sesion)
        columnas_filtro = _columnas_filtro_factura(
            col_fecha, col_tipo, col_emisor, col_cliente, col_rfc_emisor,
            col_lado, col_uuid, col_subtotal, col_iva, col_total, col_moneda,
            col_metodo_pago, col_cuenta, col_estatus_sat, col_estado, col_fuente,
            col_verdad, col_bloqueos, col_hallazgos, col_segunda_revision, col_aviso,
        )
        datos = _facturas_filtradas(
            sesion,
            estado=estado, texto=texto, anio=anio, mes=mes, tipo=tipo,
            moneda=moneda, fuente=fuente, verdad=verdad, lado=lado,
            segunda_revision=segunda_revision, huso=huso,
            con_bloqueos=con_bloqueos, con_hallazgos=con_hallazgos,
            orden=orden, direccion=direccion, columnas_filtro=columnas_filtro,
        )
        facturas = datos["facturas"]
        zona = datos["zona"]
        exportacion.verificar_limite(len(facturas))

        def fecha_hora_texto(valor: Any) -> str:
            fecha = exportacion.fecha_hora_local(valor, zona)
            return fecha.strftime("%d/%m/%Y %H:%M") if fecha else ""

        def numero(valor: Any) -> Decimal | None:
            numero_decimal = exportacion.importe_decimal(valor)
            return numero_decimal.quantize(Decimal("0.01")) if numero_decimal is not None else None

        columnas = [
            {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha", "ancho": 12},
            {"clave": "tipo", "etiqueta": "Tipo", "tipo": "texto", "ancho": 7},
            {"clave": "emisor", "etiqueta": "Emisor / Proveedor", "tipo": "texto", "ancho": 32},
            {"clave": "cliente", "etiqueta": "Cliente", "tipo": "texto", "ancho": 32},
            {"clave": "rfc_emisor", "etiqueta": "RFC emisor", "tipo": "texto", "ancho": 16},
            {"clave": "lado", "etiqueta": "Lado", "tipo": "texto", "ancho": 12},
            {"clave": "uuid", "etiqueta": "UUID", "tipo": "texto", "ancho": 38},
            {"clave": "subtotal", "etiqueta": "Subtotal", "tipo": "numero", "ancho": 14},
            {"clave": "iva", "etiqueta": "IVA trasladado", "tipo": "numero", "ancho": 16},
            {"clave": "total", "etiqueta": "Total", "tipo": "numero", "ancho": 15},
            {"clave": "moneda", "etiqueta": "Moneda", "tipo": "texto", "ancho": 9},
            {"clave": "metodo_pago", "etiqueta": "Método de pago", "tipo": "texto", "ancho": 15},
            {"clave": "cuenta", "etiqueta": "Cuenta (auditoría)", "tipo": "texto", "ancho": 22},
            {"clave": "estatus_sat", "etiqueta": "Estatus SAT", "tipo": "texto", "ancho": 34},
            {"clave": "estado", "etiqueta": "Estado", "tipo": "texto", "ancho": 14},
            {"clave": "fuente", "etiqueta": "Fuente", "tipo": "texto", "ancho": 14},
            {"clave": "verdad", "etiqueta": "Fuente de verdad", "tipo": "texto", "ancho": 22},
            {"clave": "bloqueos", "etiqueta": "Bloqueos", "tipo": "entero", "ancho": 10},
            {"clave": "hallazgos", "etiqueta": "Hallazgos", "tipo": "entero", "ancho": 10},
            {"clave": "segunda_revision", "etiqueta": "Segunda revisión", "tipo": "texto", "ancho": 28},
            {"clave": "aviso", "etiqueta": "Aviso", "tipo": "texto", "ancho": 24},
        ]

        filas: list[list[Any]] = []
        for f in facturas:
            estado_fila = str(f.get("estado_auditoria") or "SIN_AUDITORIA")
            fuente_fila = str(f.get("fuente_estado") or "sin_auditoria")
            verdad_fila = str(f.get("verdad_veredicto") or "sin_verificar")
            estatus_code = str(
                f.get("estatus_sat_visible")
                or estatus_sat_visible_fn(f.get("sat_consultado_en"), f.get("sat_estado"))
            )
            estatus_label = ETIQUETAS_ESTATUS_SAT_COMPARTIDAS.get(estatus_code, estatus_code)
            consulta = fecha_hora_texto(f.get("sat_consultado_en"))
            estatus_texto = f"{estatus_label} · Consulta {consulta}" if consulta else f"{estatus_label} · Sin consulta al SAT"
            nombre_cliente = str(f.get("nombre_receptor") or "").strip()
            rfc_cliente = str(f.get("rfc_receptor") or "").strip()
            cliente_texto = " · ".join(parte for parte in (nombre_cliente, rfc_cliente) if parte)
            segunda_base = str(
                f.get("segunda_revision_etiqueta")
                or _ETIQUETAS_SEGUNDA_REVISION.get(str(f.get("segunda_revision_estado") or "no"), "No")
            )
            motivo_segunda = f.get("segunda_revision_motivo")
            segunda_texto = f"{segunda_base} · {motivo_segunda}" if motivo_segunda else segunda_base
            filas.append([
                exportacion.fecha_de_iso(f.get("fecha")),
                str(f.get("tipo") or ""),
                str(f.get("nombre_emisor") or ""),
                cliente_texto,
                str(f.get("rfc_emisor") or ""),
                str(f.get("lado_etiqueta") or ETIQUETAS_LADO.get(str(f.get("lado") or ""), "")),
                str(f.get("uuid_cfdi") or ""),
                numero(f.get("subtotal")) or Decimal("0.00"),
                numero(f.get("iva_trasladado")) or Decimal("0.00"),
                numero(f.get("total")) or Decimal("0.00"),
                str(f.get("moneda") or ""),
                str(f.get("metodo_pago") or "").strip() or "—",
                str(f.get("cuenta") or "Sin asignar"),
                estatus_texto,
                _ETIQUETAS_ESTADO_FACTURA.get(estado_fila, estado_fila),
                _ETIQUETAS_FUENTE_FACTURA.get(fuente_fila, fuente_fila),
                _ETIQUETAS_VERDAD.get(verdad_fila, verdad_fila),
                int(f.get("bloqueos_abiertos") or 0),
                int(f.get("hallazgos") or 0),
                segunda_texto,
                _aviso_factura(f),
            ])

        totales = datos["totales"]
        filas_totales: list[list[Any]] = [
            ["Facturas filtradas", int(totales["facturas"])],
            ["Estado · Listas", int(totales["por_estado"].get("LISTO", 0))],
            ["Estado · Excepción", int(totales["por_estado"].get("EXCEPCION", 0))],
            ["Estado · Sin auditoría", int(totales["por_estado"].get("SIN_AUDITORIA", 0))],
            ["Bloqueos abiertos", int(totales["bloqueos_abiertos"])],
            ["Hallazgos", int(totales["hallazgos"])],
        ]
        for clave, etiqueta in (("si", "Sí"), ("no", "No"), ("pendiente", "Pendiente"), ("excluida", "Excluida")):
            filas_totales.append([
                f"Segunda revisión · {etiqueta}",
                int(totales["por_segunda_revision"].get(clave, 0)),
            ])
        for grupo in GRUPOS_LADO:
            datos_grupo = totales["grupos"].get(grupo) or {}
            for categoria in CATEGORIAS_LADO:
                datos_categoria = (datos_grupo.get("categorias") or {}).get(categoria) or {}
                cantidad = int(datos_categoria.get("facturas") or 0)
                if cantidad <= 0:
                    continue
                etiqueta = (
                    f"MXN · {ETIQUETAS_GRUPO.get(grupo, grupo)} · {ETIQUETAS_CATEGORIA.get(categoria, categoria)}"
                    f" ({cantidad} factura(s); MXN {datos_categoria.get('facturas_mxn', 0)}"
                    f", otra moneda {datos_categoria.get('facturas_otra_moneda', 0)})"
                )
                filas_totales.append([
                    etiqueta,
                    numero(datos_categoria.get("importe_mxn")) or Decimal("0.00"),
                ])
        if int(totales.get("facturas_otra_moneda") or 0) > 0:
            filas_totales.append([
                "Facturas en otra moneda (no suman en MXN)",
                int(totales.get("facturas_otra_moneda") or 0),
            ])
        for clave, etiqueta in ETIQUETAS_ESTATUS_SAT_COMPARTIDAS.items():
            filas_totales.append([
                f"Estatus SAT · {etiqueta}",
                int((totales.get("por_estatus_sat") or {}).get(clave, 0)),
            ])
        for moneda, cantidad in (totales.get("por_moneda") or {}).items():
            filas_totales.append([f"Moneda · {moneda}", int(cantidad)])

        periodo = exportacion.periodo_exportacion(anio, mes)
        respuesta = exportacion.respuesta_xlsx(
            hoja="facturas",
            periodo=periodo,
            nombre_hoja="Facturas",
            columnas=columnas,
            filas=filas,
            totales=filas_totales,
        )
        filtros_registro: dict[str, Any] = {
            "estado": estado, "texto": texto, "anio": anio, "mes": mes,
            "tipo": tipo, "moneda": moneda, "fuente": fuente, "verdad": verdad,
            "lado": lado, "segunda_revision": segunda_revision,
            "con_bloqueos": bool(con_bloqueos), "con_hallazgos": bool(con_hallazgos),
            "orden": datos["orden"], "direccion": datos["direccion"],
            "huso": datos["nombre_huso"],
        }
        for clave, valor in columnas_filtro.items():
            if valor and str(valor).strip():
                filtros_registro[f"col_{clave}"] = valor
        with conexion(sesion["tenant_id"]) as con:
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "exportacion_excel",
                {
                    "hoja": "facturas",
                    "periodo": periodo,
                    "filtros": exportacion.sanear_filtros(filtros_registro),
                    "filas": len(facturas),
                    "formato": "xlsx",
                },
            )
        return respuesta

    @router.get("/api/v1/facturas/{uuid_cfdi}")
    def detalle_factura(uuid_cfdi: str, huso: str | None = None, sesion: dict = Depends(sesion_actual)) -> dict:
        try:
            uuid_buscado = validar_uuid(uuid_cfdi, "la factura")
        except ErrorPanel as error:
            raise HTTPException(status_code=error.status, detail=error.mensaje) from error
        nombre_huso = (huso or "America/Mexico_City").strip()
        try:
            zona_detalle = ZoneInfo(nombre_huso)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise HTTPException(status_code=422, detail=f"El huso horario no es válido: {nombre_huso}.") from error
        with conexion(sesion["tenant_id"]) as con:
            f = con.execute(
                _SQL_FACTURA + " WHERE f.tenant_id = %s AND lower(f.uuid_cfdi) = %s LIMIT 1",
                (sesion["tenant_id"], uuid_buscado.lower()),
            ).fetchone()
            if not f:
                raise HTTPException(status_code=404, detail="Factura no encontrada.")
            evaluado_detalle = evaluar_facturas_lote(con, sesion["tenant_id"], [dict(f)])[0]
            conceptos = con.execute(
                """
                SELECT id, clave_prod_serv, clave_unidad, objeto_imp, descripcion,
                       cantidad, valor_unitario, descuento, tasa_iva, iva_exento,
                       tasa_ieps, importe
                FROM conceptos WHERE factura_id = %s ORDER BY id
                """,
                (f["id"],),
            ).fetchall()
            filas_impuestos = con.execute(
                """
                SELECT id, concepto_id, orden, tipo, impuesto, base, tipo_factor,
                       tasa_o_cuota, importe
                  FROM concepto_impuestos
                 WHERE tenant_id = %s AND factura_id = %s
                 ORDER BY concepto_id, orden, id
                """,
                (sesion["tenant_id"], f["id"]),
            ).fetchall()
            impuestos_por_concepto: dict[Any, list[dict]] = {}
            for imp in filas_impuestos:
                impuestos_por_concepto.setdefault(imp["concepto_id"], []).append(
                    {
                        "id": str(imp["id"]),
                        "tipo": imp["tipo"],
                        "impuesto": imp["impuesto"],
                        "impuesto_nombre": NOMBRES_IMPUESTO.get(str(imp["impuesto"]).strip(), imp["impuesto"]),
                        "base": _texto(imp["base"]),
                        "tipo_factor": imp["tipo_factor"],
                        "tasa_o_cuota": _texto(imp["tasa_o_cuota"]),
                        "importe": _texto(imp["importe"]),
                    }
                )
            retenciones_concepto = {"isr_retenido": Decimal("0"), "iva_retenido": Decimal("0")}
            for imp in filas_impuestos:
                if str(imp["tipo"]).strip().lower() != "retencion" or imp["importe"] is None:
                    continue
                nombre = NOMBRES_IMPUESTO.get(str(imp["impuesto"]).strip(), str(imp["impuesto"]).strip())
                if nombre == "ISR":
                    retenciones_concepto["isr_retenido"] += Decimal(str(imp["importe"]))
                elif nombre == "IVA":
                    retenciones_concepto["iva_retenido"] += Decimal(str(imp["importe"]))
            retenciones_cabecera = {
                "isr_retenido": Decimal(str(f["isr_retenido"] or 0)),
                "iva_retenido": Decimal(str(f["iva_retenido"] or 0)),
            }
            retenciones_diferencia = {
                clave: retenciones_cabecera[clave] - retenciones_concepto[clave]
                for clave in ("isr_retenido", "iva_retenido")
            }
            retenciones_resumen = {
                "cabecera": {k: _texto(v) for k, v in retenciones_cabecera.items()},
                "concepto": {k: _texto(v) for k, v in retenciones_concepto.items()},
                "diferencia": {k: _texto(v) for k, v in retenciones_diferencia.items()},
                "coincide": all(abs(retenciones_diferencia[k]) <= Decimal("0.01") for k in retenciones_diferencia),
            }
            auditoria = None
            if f["auditoria_id"]:
                hallazgos = con.execute(
                    """
                    SELECT id, gate, codigo, gravedad, mensaje, esperado, encontrado, causante, accion,
                           estado, nota, actualizado_en
                    FROM hallazgos WHERE auditoria_id = %s ORDER BY id
                    """,
                    (f["auditoria_id"],),
                ).fetchall()
                por_gate: dict[str, list[dict]] = {}
                for h in hallazgos:
                    por_gate.setdefault(h["gate"], []).append(
                        {
                            "id": h["id"],
                            "gravedad": h["gravedad"],
                            "codigo": h["codigo"],
                            "mensaje": h["mensaje"],
                            "esperado": h["esperado"],
                            "encontrado": h["encontrado"],
                            "causante": h["causante"],
                            "accion": h["accion"],
                            "estado": h["estado"],
                            "nota": h["nota"],
                            "actualizado_en": _iso(h["actualizado_en"]),
                        }
                    )
                consulta_sat = con.execute(
                    """
                    SELECT estado, consultado_en,
                           GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (now() - consultado_en)) / 86400))::int AS edad_dias
                      FROM sat_estatus_cfdi
                     WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) AND consultado_en IS NOT NULL
                     ORDER BY consultado_en DESC, id DESC
                     LIMIT 1
                    """,
                    (sesion["tenant_id"], f["uuid_cfdi"]),
                ).fetchone()
                limite_estatus = verdad.dias_vigencia_estatus()
                consulta_reciente = bool(
                    consulta_sat and int(consulta_sat["edad_dias"] or 0) <= limite_estatus
                )
                estado_consulta = str(consulta_sat["estado"] or "").strip().lower() if consulta_sat else ""
                estado_local = str(f["estatus_sat"] or "").strip().lower()
                gates = []
                for codigo, nombre in sorted(NOMBRES_GATE.items()):
                    hallazgos_gate = por_gate.get(codigo, [])
                    if any(x["gravedad"] == "BLOQUEO" for x in hallazgos_gate):
                        estado_gate = "FALLA"
                    elif codigo == "G2":
                        # Una cancelación o no encontrado conocido falla aunque la
                        # consulta esté vencida o no haya consulta; la caducidad
                        # solo convierte en Sin verificar un estatus vigente.
                        if estado_local != "vigente" or (consulta_sat and estado_consulta != "vigente"):
                            estado_gate = "FALLA"
                        elif not consulta_sat or not consulta_reciente:
                            estado_gate = "SIN_VERIFICAR"
                        else:
                            estado_gate = "PASA"
                    else:
                        estado_gate = "PASA"
                    gates.append({
                        "codigo": codigo,
                        "nombre": nombre,
                        "estado": estado_gate,
                        "hallazgos": hallazgos_gate,
                    })
                auditoria = {
                    "id": str(f["auditoria_id"]),
                    "estado": f["estado_automatico"],
                    "cuenta": f["cuenta_automatica"],
                    "ejecutada_en": _iso(f["ejecutada_en"]),
                    "verificado_sat_en": _iso(consulta_sat["consultado_en"]) if consulta_sat else None,
                    "gates": gates,
                }
            importaciones = con.execute(
                """
                SELECT i.id AS importacion_id, i.origen, i.creado_en, ia.nombre, ia.estado, ia.motivo
                FROM importacion_archivos ia
                JOIN importaciones i ON i.id = ia.importacion_id
                WHERE ia.tenant_id = %s AND lower(ia.uuid_cfdi) = lower(%s)
                ORDER BY ia.creado_en DESC, ia.id DESC
                LIMIT 10
                """,
                (sesion["tenant_id"], f["uuid_cfdi"]),
            ).fetchall()
        factura_publica = _factura_lista(f)
        _anotar_factura(factura_publica, evaluado_detalle, sesion.get("empresa_rfc"))
        explicacion_estado = construir_explicacion(factura_publica, auditoria, zona_detalle)
        return {
            "factura": factura_publica,
            "explicacion_estado": explicacion_estado,
            "conceptos": [
                {
                    "id": str(c["id"]),
                    "clave_prod_serv": c["clave_prod_serv"],
                    "clave_unidad": c.get("clave_unidad") or "",
                    "objeto_imp": c.get("objeto_imp") or "",
                    "descripcion": c["descripcion"],
                    "cantidad": _texto(c["cantidad"]),
                    "valor_unitario": _texto(c["valor_unitario"]),
                    "descuento": _texto(c["descuento"]),
                    "tasa_iva": _texto(c["tasa_iva"]),
                    "iva_exento": c["iva_exento"],
                    "tasa_ieps": _texto(c["tasa_ieps"]),
                    "importe": _texto(c["importe"]),
                    "impuestos": impuestos_por_concepto.get(c["id"], []),
                }
                for c in conceptos
            ],
            "desglose_impuestos": bool(f["desglose_impuestos"]),
            "retenciones": retenciones_resumen,
            "resultado_efectivo": {
                "estado": factura_publica["estado_auditoria"],
                "cuenta": f["cuenta"],
                "fuente_estado": factura_publica["fuente_estado"],
                "fuente_cuenta": "manual" if f.get("ajuste_clasificacion_valor") else ("automatico" if f.get("cuenta_automatica") else "sin_auditoria"),
                "ajuste_manual": factura_publica.get("ajuste_manual"),
                "regreso_revision": factura_publica.get("regreso_revision"),
                **_cambio_ajuste_fila(f),
            },
            "auditoria": auditoria,
            "trazabilidad": [
                {
                    "importacion_id": str(i["importacion_id"]),
                    "origen": i["origen"],
                    "creado_en": _iso(i["creado_en"]),
                    "nombre": i["nombre"],
                    "estado": i["estado"],
                    "motivo": i["motivo"],
                }
                for i in importaciones
            ],
        }

    # --- hallazgos y excepciones ----------------------------------------
    _SQL_HALLAZGO = """
        SELECT h.id, h.gate, h.codigo, h.gravedad, h.mensaje, h.esperado, h.encontrado,
               h.causante, h.accion, h.estado, h.nota, h.actualizado_en,
               a.id AS auditoria_id, a.estado AS estado_automatico,
               aj.valor_nuevo AS resultado_manual,
               r.id AS regreso_id,
               """ + _ESTADO_EFECTIVO_SQL + """ AS estado_efectivo,
               f.id AS factura_id, f.uuid_cfdi, f.rfc_emisor,
               f.nombre_emisor, f.fecha, f.total, f.moneda
        FROM hallazgos h
        JOIN auditorias a ON a.id = h.auditoria_id
        JOIN facturas f ON f.id = a.factura_id
        LEFT JOIN LATERAL (
            SELECT am.valor_nuevo, am.resultado_automatico
              FROM flujo_ajustes_manuales am
             WHERE am.tenant_id = f.tenant_id AND am.factura_id = f.id
               AND am.tipo = 'resultado' AND am.estado = 'vigente'
             ORDER BY am.creado_en DESC, am.id DESC
             LIMIT 1
        ) aj ON TRUE
        LEFT JOIN LATERAL (
            SELECT rr.id
              FROM flujo_regresos_revision rr
             WHERE rr.tenant_id = f.tenant_id AND rr.factura_id = f.id AND rr.estado = 'vigente'
             ORDER BY rr.desde DESC, rr.id DESC
             LIMIT 1
        ) r ON TRUE
        WHERE a.id = (
            SELECT au.id FROM auditorias au
            WHERE au.factura_id = f.id
            ORDER BY au.ejecutada_en DESC, au.id DESC
            LIMIT 1
        )
    """

    def _hallazgo_publico(h: dict) -> dict:
        return {
            "id": h["id"],
            "gate": h["gate"],
            "codigo": h["codigo"],
            "gravedad": h["gravedad"],
            "mensaje": h["mensaje"],
            "esperado": h["esperado"],
            "encontrado": h["encontrado"],
            "causante": h["causante"],
            "accion": h["accion"],
            "estado": h["estado"],
            "nota": h["nota"],
            "actualizado_en": _iso(h["actualizado_en"]),
            "auditoria_id": str(h["auditoria_id"]),
            "factura_estado_efectivo": h.get("estado_efectivo") or h.get("resultado_manual") or h.get("estado_automatico") or "SIN_AUDITORIA",
            "factura_estado_automatico": h.get("estado_automatico") or "SIN_AUDITORIA",
            "factura_fuente_estado": "revision" if h.get("regreso_id") else ("manual" if h.get("resultado_manual") else ("automatico" if h.get("estado_automatico") else "sin_auditoria")),
            "factura_listo_manual": h.get("resultado_manual") == "LISTO",
            "factura_en_revision_por_bloqueo": bool(h.get("regreso_id")),
            "factura": {
                "uuid_cfdi": h["uuid_cfdi"],
                "rfc_emisor": h["rfc_emisor"],
                "nombre_emisor": h["nombre_emisor"],
                "fecha": h["fecha"].isoformat(),
                "total": _texto(h["total"]),
                "moneda": h["moneda"],
            },
        }

    @router_excepciones.get("/api/v1/hallazgos")
    def listar_hallazgos(
        sesion: dict = Depends(sesion_actual),
        gravedad: str | None = None,
        estado: str | None = None,
        causante: str | None = None,
        limite: int = 200,
    ) -> dict:
        limite = max(1, min(limite, 1000))
        condiciones: list[str] = []
        valores: list[Any] = []
        if gravedad:
            condiciones.append("h.gravedad = %s")
            valores.append(gravedad.strip().upper())
        if estado and estado != "todos":
            condiciones.append("h.estado = %s")
            valores.append(estado.strip())
        if causante:
            condiciones.append("h.causante = %s")
            valores.append(causante.strip())
        donde = (" AND " + " AND ".join(condiciones)) if condiciones else ""
        sql = _SQL_HALLAZGO + donde + " ORDER BY f.fecha DESC, h.id DESC LIMIT %s"
        with conexion(sesion["tenant_id"]) as con:
            filas = con.execute(sql, (*valores, limite)).fetchall()
        return {"hallazgos": [_hallazgo_publico(h) for h in filas]}

    @router_excepciones.get("/api/v1/excepciones")
    def listar_excepciones(
        sesion: dict = Depends(sesion_actual),
        estado: str = "abierto",
        gravedad: str | None = None,
        causante: str | None = None,
        limite: int = 200,
    ) -> dict:
        limite = max(1, min(limite, 1000))
        condiciones = ["h.gravedad IN ('BLOQUEO', 'ALERTA')"]
        valores: list[Any] = []
        if estado and estado != "todos":
            condiciones.append("h.estado = %s")
            valores.append(estado.strip())
        if gravedad:
            condiciones.append("h.gravedad = %s")
            valores.append(gravedad.strip().upper())
        if causante:
            condiciones.append("h.causante = %s")
            valores.append(causante.strip())
        base = _SQL_HALLAZGO + " AND " + " AND ".join(condiciones)
        with conexion(sesion["tenant_id"]) as con:
            total = con.execute(f"SELECT count(*) AS total FROM ({base}) AS coincidencias", valores).fetchone()["total"]
            filas = con.execute(base + " ORDER BY h.gravedad, f.fecha DESC, h.id DESC LIMIT %s", (*valores, limite)).fetchall()
        return {"excepciones": [_hallazgo_publico(h) for h in filas], "total": int(total or 0)}

    @router_excepciones.patch("/api/v1/excepciones/{hallazgo_id}")
    def actualizar_excepcion(hallazgo_id: int, entrada: ExcepcionEntrada, sesion: dict = Depends(sesion_actual)) -> dict:
        _exigir_escritura(sesion, ("administrador", "fiscalista"))
        with conexion(sesion["tenant_id"]) as con:
            actual = con.execute(
                "SELECT id, estado, nota FROM hallazgos WHERE id = %s FOR UPDATE", (hallazgo_id,)
            ).fetchone()
            if not actual:
                raise HTTPException(status_code=404, detail="Excepción no encontrada.")
            fila = con.execute(
                """
                UPDATE hallazgos
                   SET estado = %s, nota = %s, actualizado_en = now(), actualizado_por = %s
                 WHERE id = %s
                RETURNING id, gate, codigo, gravedad, mensaje, esperado, encontrado, causante, accion,
                          estado, nota, actualizado_en
                """,
                (entrada.estado, (entrada.nota or "").strip() or actual["nota"], sesion["usuario_id"], hallazgo_id),
            ).fetchone()
            bitacora(
                con,
                sesion["tenant_id"],
                sesion["usuario_id"],
                "excepcion_actualizada",
                {
                    "hallazgo_id": hallazgo_id,
                    "estado_anterior": actual["estado"],
                    "estado_nuevo": entrada.estado,
                    "nota": entrada.nota,
                },
            )
        return {
            "id": fila["id"],
            "gate": fila["gate"],
            "codigo": fila["codigo"],
            "gravedad": fila["gravedad"],
            "mensaje": fila["mensaje"],
            "esperado": fila["esperado"],
            "encontrado": fila["encontrado"],
            "causante": fila["causante"],
            "accion": fila["accion"],
            "estado": fila["estado"],
            "nota": fila["nota"],
            "actualizado_en": _iso(fila["actualizado_en"]),
        }

    # --- opciones de archivo para la app ---------------------------------
    @router.get("/api/v1/archivos/limites")
    def limites_archivo(sesion: dict = Depends(sesion_actual)) -> dict:
        return {"maximo_bytes": almacen.maximo_bytes(), "formatos": ["XML", "ZIP", "PDF", "XLSX", "CSV"]}

    return router, router_excepciones
