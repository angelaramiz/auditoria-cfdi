"""Conector de descarga SAT (M6): contrato de proveedor, simulador y SAT directo.

El módulo conserva el nombre histórico ``pac.py``, pero la descarga masiva de
facturas no requiere un PAC de timbrado: el SAT la ofrece directo con la
e.firma del contribuyente. Este contrato lo cumplen dos proveedores:

- ``simulado``: ``PacSimulado`` sobre XML locales, para desarrollo y pruebas.
- ``sat``: ``ProveedorSatDirecto`` (en ``sat_directo.py``) que habla con los
  servicios web del SAT usando la e.firma guardada en la bóveda de la empresa.

Modos (variable ``AUDITORIA_PAC_MODO``):

- sin definir: proveedor no configurado; la API responde 503 al pedir descargas.
- ``simulado``: ``PacSimulado`` sobre ``AUDITORIA_PAC_SIMULADO_DIR``.
- ``sat``: descarga masiva directa del SAT con la e.firma de la bóveda.

El proveedor simulado imita la descarga masiva en tres pasos (solicitar,
consultar y descargar paquetes ZIP) y la consulta de estatus de un CFDI. Su
directorio tiene esta forma::

    <base>/<RFC>/<emitidas|recibidas>/<AAAA-MM>/*.xml
    <base>/estatus.json              # opcional: UUID -> vigente/cancelado/no_encontrado
    <base>/_simulado_control.json    # opcional: latencias, fallas y rechazos
    <base>/_simulado_estado.json     # interno: solicitudes y fallas consumidas

``_simulado_control.json`` acepta:

- ``consultas_en_proceso`` (entero, 1 por omisión): cuántas consultas
  responden ``en_proceso`` antes de ``terminada``.
- ``tamano_paquete`` (entero, 50 por omisión): cuántos XML van en cada ZIP.
- ``rechazar_solicitud`` (bool): la solicitud nace ``rechazada``.
- ``rechazo_codigo`` y ``rechazo_mensaje``: texto del rechazo.
- ``vencida`` (bool): la consulta responde ``vencida``.
- ``fallar_solicitar``, ``fallar_consultar``, ``fallar_paquetes`` y
  ``fallar_estatus`` (enteros): número acumulado de fallas transitorias que se
  consumen por operación antes de responder bien. Subir el número provoca más
  fallas; dejarlo igual o bajarlo ya no dispara las ya consumidas.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import uuid
import zipfile
from abc import ABC, abstractmethod
from decimal import Decimal
from pathlib import Path

TIPOS_DESCARGA = ("emitidas", "recibidas")
ESTADOS_ESTATUS = ("vigente", "cancelado", "no_encontrado")

_ESTADO_INICIAL = {
    "secuencia": 0,
    "solicitudes": {},
    "fallas_consumidas": {},
}


class ErrorPac(Exception):
    """Error del proveedor PAC/SAT."""


class ErrorPacReintentable(ErrorPac):
    """Falla temporal (red, límite de consultas, 5xx): conviene reintentar."""


class ErrorPacPermanente(ErrorPac):
    """Falla que no se arregla reintentando (datos inválidos, credenciales)."""


class PacNoConfigurado(ErrorPacPermanente):
    """No hay un PAC listo para atender la operación."""


def validar_rfc(rfc: str) -> str:
    valor = str(rfc or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{12,13}", valor):
        raise ErrorPacPermanente("RFC inválido para el PAC.")
    return valor


def validar_tipo(tipo: str) -> str:
    valor = str(tipo or "").strip().lower()
    if valor not in TIPOS_DESCARGA:
        raise ErrorPacPermanente("Tipo de descarga inválido; usa emitidas o recibidas.")
    return valor


def validar_periodo(anio, mes) -> tuple[int, int]:
    try:
        anio_n = int(anio)
        mes_n = int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorPacPermanente("El año y el mes deben ser números enteros.") from error
    if not 2000 <= anio_n <= 2100:
        raise ErrorPacPermanente("El año debe estar entre 2000 y 2100.")
    if not 1 <= mes_n <= 12:
        raise ErrorPacPermanente("El mes debe estar entre 1 y 12.")
    return anio_n, mes_n


class ProveedorPac(ABC):
    """Contrato que debe cumplir cualquier PAC o el conector del SAT."""

    modo = "base"

    @abstractmethod
    def solicitar_descarga(self, rfc: str, tipo: str, anio: int, mes: int) -> dict:
        """Pide la descarga de un mes.

        Devuelve ``{"id_solicitud", "estado", "codigo", "mensaje"}``. El estado
        puede ser ``pendiente``/``en_proceso`` (se consultará después) o
        ``rechazada``/``vencida`` (terminal, sin más consultas).
        """

    @abstractmethod
    def consultar_solicitud(self, id_solicitud: str) -> dict:
        """Consulta una solicitud.

        Devuelve ``{"id_solicitud", "estado", "codigo", "mensaje", "paquetes"}``
        donde ``paquetes`` es una lista de ``{"id", "cfdis"}`` cuando el estado
        es ``terminada``.
        """

    @abstractmethod
    def descargar_paquete(self, id_solicitud: str, paquete_id: str) -> bytes:
        """Descarga un paquete como ZIP en memoria."""

    @abstractmethod
    def consultar_estatus(self, uuid_cfdi: str, rfc_emisor: str, rfc_receptor: str, total: Decimal) -> dict:
        """Consulta el estatus de un CFDI: ``vigente``, ``cancelado`` o ``no_encontrado``."""


class PacSimulado(ProveedorPac):
    """PAC de desarrollo que sirve XML locales simulando la descarga masiva."""

    modo = "simulado"

    def __init__(self, base: str | Path):
        self.base = Path(base).resolve()
        if not self.base.is_dir():
            raise ErrorPacPermanente(f"El directorio del PAC simulado no existe: {self.base}")
        self._estado_path = self.base / "_simulado_estado.json"
        self._control_path = self.base / "_simulado_control.json"
        self._estatus_path = self.base / "estatus.json"

    # --- utilidades internas ---------------------------------------------
    def _estado(self) -> dict:
        if not self._estado_path.exists():
            return {"secuencia": 0, "solicitudes": {}, "fallas_consumidas": {}}
        try:
            datos = json.loads(self._estado_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ErrorPacPermanente("El estado del PAC simulado está corrupto.") from error
        if not isinstance(datos, dict):
            raise ErrorPacPermanente("El estado del PAC simulado está corrupto.")
        datos.setdefault("secuencia", 0)
        datos.setdefault("solicitudes", {})
        datos.setdefault("fallas_consumidas", {})
        if not isinstance(datos["solicitudes"], dict) or not isinstance(datos["fallas_consumidas"], dict):
            raise ErrorPacPermanente("El estado del PAC simulado está corrupto.")
        return datos

    def _guardar_estado(self, datos: dict) -> None:
        self._estado_path.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")

    def _control(self) -> dict:
        if not self._control_path.exists():
            return {}
        try:
            datos = json.loads(self._control_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ErrorPacPermanente("El archivo de control del PAC simulado no es JSON válido.") from error
        if not isinstance(datos, dict):
            raise ErrorPacPermanente("El archivo de control del PAC simulado debe ser un objeto JSON.")
        return datos

    def _entero_control(self, control: dict, clave: str, por_omision: int, minimo: int = 0) -> int:
        valor = control.get(clave, por_omision)
        if isinstance(valor, bool):
            valor = int(valor)
        try:
            numero = int(valor)
        except (TypeError, ValueError) as error:
            raise ErrorPacPermanente(f"El valor {clave!r} del PAC simulado debe ser entero.") from error
        if numero < minimo:
            raise ErrorPacPermanente(f"El valor {clave!r} del PAC simulado debe ser al menos {minimo}.")
        return numero

    def _consumir_falla(self, clave: str, accion: str) -> None:
        control = self._control()
        objetivo = self._entero_control(control, f"fallar_{clave}", 0)
        estado = self._estado()
        consumidas = int(estado["fallas_consumidas"].get(clave, 0))
        if consumidas < objetivo:
            estado["fallas_consumidas"][clave] = consumidas + 1
            self._guardar_estado(estado)
            raise ErrorPacReintentable(f"Falla temporal simulada del PAC al {accion}.")

    # --- contrato ---------------------------------------------------------
    def solicitar_descarga(self, rfc: str, tipo: str, anio: int, mes: int) -> dict:
        rfc_n = validar_rfc(rfc)
        tipo_n = validar_tipo(tipo)
        anio_n, mes_n = validar_periodo(anio, mes)
        self._consumir_falla("solicitar", "solicitar la descarga")
        control = self._control()
        if bool(control.get("rechazar_solicitud")):
            return {
                "id_solicitud": None,
                "estado": "rechazada",
                "codigo": str(control.get("rechazo_codigo") or "SAT-403")[:80],
                "mensaje": str(control.get("rechazo_mensaje") or "La solicitud fue rechazada por el PAC simulado.")[:500],
            }
        carpeta = self.base / rfc_n / tipo_n / f"{anio_n:04d}-{mes_n:02d}"
        archivos: list[str] = []
        if carpeta.is_dir():
            for ruta in sorted(carpeta.iterdir()):
                if ruta.is_file() and ruta.suffix.lower() == ".xml":
                    archivos.append(ruta.relative_to(self.base).as_posix())
        estado = self._estado()
        secuencia = int(estado.get("secuencia", 0)) + 1
        estado["secuencia"] = secuencia
        id_solicitud = f"SIM-{tipo_n[0].upper()}{anio_n % 100:02d}{mes_n:02d}-{secuencia:04d}"
        estado["solicitudes"][id_solicitud] = {
            "rfc": rfc_n,
            "tipo": tipo_n,
            "anio": anio_n,
            "mes": mes_n,
            "archivos": archivos,
            "consultas": 0,
            "terminada": False,
            "paquetes": [],
        }
        self._guardar_estado(estado)
        return {
            "id_solicitud": id_solicitud,
            "estado": "pendiente",
            "codigo": "SIM-ACEPTADA",
            "mensaje": "Solicitud aceptada por el PAC simulado.",
        }

    def consultar_solicitud(self, id_solicitud: str) -> dict:
        clave = str(id_solicitud or "").strip()
        if not clave:
            raise ErrorPacPermanente("Identificador de solicitud inválido.")
        estado = self._estado()
        solicitud = estado["solicitudes"].get(clave)
        if not isinstance(solicitud, dict):
            raise ErrorPacPermanente("Solicitud desconocida en el PAC simulado.")
        self._consumir_falla("consultar", "consultar la solicitud")
        control = self._control()
        if bool(control.get("vencida")):
            return {
                "id_solicitud": clave,
                "estado": "vencida",
                "codigo": "SAT-VENCIDA",
                "mensaje": "La solicitud venció sin descargarse.",
                "paquetes": [],
            }
        solicitud["consultas"] = int(solicitud.get("consultas", 0)) + 1
        en_proceso = self._entero_control(control, "consultas_en_proceso", 1)
        if solicitud["consultas"] <= en_proceso:
            self._guardar_estado(estado)
            return {
                "id_solicitud": clave,
                "estado": "en_proceso",
                "codigo": "SAT-5000",
                "mensaje": "La solicitud está en proceso.",
                "paquetes": [],
            }
        if not solicitud.get("terminada"):
            archivos = list(solicitud.get("archivos") or [])
            tamano = self._entero_control(control, "tamano_paquete", 50, minimo=1)
            paquetes: list[dict] = []
            for inicio in range(0, len(archivos), tamano):
                lote = archivos[inicio : inicio + tamano]
                paquetes.append({
                    "id": f"{clave}-P{len(paquetes) + 1:03d}",
                    "cfdis": len(lote),
                    "archivos": lote,
                })
            solicitud["paquetes"] = paquetes
            solicitud["terminada"] = True
        paquetes = list(solicitud.get("paquetes") or [])
        self._guardar_estado(estado)
        total_cfdis = sum(int(p.get("cfdis", 0)) for p in paquetes)
        return {
            "id_solicitud": clave,
            "estado": "terminada",
            "codigo": "SAT-TERMINADA",
            "mensaje": (
                "La solicitud terminó sin CFDI en el periodo."
                if not paquetes
                else f"{total_cfdis} CFDI en {len(paquetes)} paquete(s)."
            ),
            "paquetes": [{"id": p["id"], "cfdis": p["cfdis"]} for p in paquetes],
        }

    def descargar_paquete(self, id_solicitud: str, paquete_id: str) -> bytes:
        estado = self._estado()
        solicitud = estado["solicitudes"].get(str(id_solicitud or "").strip())
        if not isinstance(solicitud, dict):
            raise ErrorPacPermanente("Solicitud desconocida en el PAC simulado.")
        pid = str(paquete_id or "").strip()
        paquete = next((p for p in (solicitud.get("paquetes") or []) if p.get("id") == pid), None)
        if not isinstance(paquete, dict):
            raise ErrorPacPermanente("Paquete desconocido en el PAC simulado.")
        self._consumir_falla("paquetes", "descargar el paquete")
        salida = io.BytesIO()
        usados: set[str] = set()
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zf:
            for indice, relativo in enumerate(paquete.get("archivos") or [], 1):
                ruta = (self.base / relativo).resolve()
                if self.base not in ruta.parents or not ruta.is_file():
                    raise ErrorPacPermanente("Archivo del paquete no encontrado en el PAC simulado.")
                nombre = pathlib.Path(relativo).name
                if nombre in usados:
                    nombre = f"{indice:04d}_{nombre}"
                usados.add(nombre)
                zf.writestr(nombre, ruta.read_bytes())
        return salida.getvalue()

    def consultar_estatus(self, uuid_cfdi: str, rfc_emisor: str, rfc_receptor: str, total: Decimal) -> dict:
        try:
            canonico = str(uuid.UUID(str(uuid_cfdi or "").strip()))
        except ValueError as error:
            raise ErrorPacPermanente("UUID de CFDI inválido para el PAC.") from error
        self._consumir_falla("estatus", "consultar el estatus")
        por_omision = {
            "vigente": ("SAT-VIGENTE", "El CFDI está vigente."),
            "cancelado": ("SAT-CANCELADO", "El CFDI está cancelado."),
            "no_encontrado": ("SAT-NO-ENCONTRADO", "El CFDI no se encontró en el SAT."),
        }
        valor = None
        if self._estatus_path.exists():
            try:
                datos = json.loads(self._estatus_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise ErrorPacPermanente("El archivo estatus.json del PAC simulado no es JSON válido.") from error
            if not isinstance(datos, dict):
                raise ErrorPacPermanente("El archivo estatus.json del PAC simulado debe ser un objeto JSON.")
            mapa = {str(k).strip().lower(): v for k, v in datos.items()}
            valor = mapa.get(canonico.lower())
        codigo = None
        mensaje = None
        if valor is None:
            estado = "vigente"
        elif isinstance(valor, str):
            estado = valor.strip().lower()
        elif isinstance(valor, dict):
            estado = str(valor.get("estado") or "").strip().lower()
            codigo = valor.get("codigo")
            mensaje = valor.get("mensaje")
        else:
            raise ErrorPacPermanente("El archivo estatus.json del PAC simulado tiene un formato inválido.")
        if estado not in ESTADOS_ESTATUS:
            raise ErrorPacPermanente(f"Estado de CFDI inválido en el PAC simulado: {estado!r}.")
        codigo_omision, mensaje_omision = por_omision[estado]
        return {
            "uuid_cfdi": canonico,
            "estado": estado,
            "codigo": str(codigo or codigo_omision)[:80],
            "mensaje": str(mensaje or mensaje_omision)[:500],
        }


def modo_pac() -> str:
    """Modo configurado: ``simulado``, ``sat``, ``no_configurado`` o ``no_soportado``."""
    modo = os.environ.get("AUDITORIA_PAC_MODO", "").strip().lower()
    if not modo:
        return "no_configurado"
    if modo in ("simulado", "sat"):
        return modo
    return "no_soportado"


def proveedor_pac(tenant_id=None, dsn: str | None = None, transporte=None) -> ProveedorPac:
    """Construye el proveedor configurado o explica por qué no hay uno listo.

    En modo ``sat`` se necesita ``tenant_id`` para leer la e.firma de esa
    empresa desde la bóveda. ``transporte`` permite inyectar un doble HTTP en
    pruebas sin tocar la red.
    """
    modo = modo_pac()
    if modo == "simulado":
        base = os.environ.get("AUDITORIA_PAC_SIMULADO_DIR", "").strip()
        if not base:
            raise PacNoConfigurado("El PAC simulado requiere la variable AUDITORIA_PAC_SIMULADO_DIR.")
        ruta = pathlib.Path(base)
        if not ruta.is_dir():
            raise PacNoConfigurado(f"El directorio del PAC simulado no existe: {base}")
        return PacSimulado(ruta)
    if modo == "sat":
        if not tenant_id:
            raise PacNoConfigurado("La descarga directa del SAT necesita indicar la empresa (tenant).")
        import fiel as modulo_fiel
        from sat_directo import ProveedorSatDirecto

        try:
            credencial = modulo_fiel.cargar_fiel_boveda(tenant_id, dsn=dsn)
        except modulo_fiel.FielNoConfigurada as error:
            raise PacNoConfigurado(str(error)) from error
        except modulo_fiel.ErrorFiel as error:
            raise ErrorPacPermanente(str(error)) from error
        try:
            timeout = float(os.environ.get("AUDITORIA_SAT_TIMEOUT", "30"))
        except ValueError:
            timeout = 30.0
        verificar = os.environ.get("AUDITORIA_SAT_VERIFICAR_TLS", "1").strip().lower() not in ("0", "no", "false")
        return ProveedorSatDirecto(
            credencial, transporte=transporte, timeout=max(1.0, timeout), verificar_tls=verificar
        )
    if modo == "no_configurado":
        raise PacNoConfigurado(
            "El servicio de descarga del SAT no está configurado. Define AUDITORIA_PAC_MODO=simulado "
            "para pruebas o AUDITORIA_PAC_MODO=sat con la e.firma cargada en la bóveda."
        )
    raise PacNoConfigurado(
        "El modo configurado en AUDITORIA_PAC_MODO no existe; usa simulado o sat."
    )
