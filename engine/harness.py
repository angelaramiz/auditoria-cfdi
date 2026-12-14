"""Harness fiscal: el contrato entre el modelo y el dominio contable.

No es un prompt bonito. Son cinco piezas que hacen que un modelo sea confiable
en un dominio donde un centavo mal sumado tiene consecuencias legales:

1. Contrato de herramientas estrecho, con validación de esquema.
2. Envoltorio de observación uniforme (estado, resumen, siguiente paso, evidencia).
3. Política de recuperación por código de error: causa, reintento seguro, parada.
4. Niveles de riesgo: lectura, borrador, escritura, irreversible.
5. Presupuesto de contexto: el XML nunca entra, solo hechos ya calculados.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from datos_demo import construir_contexto
from dominio import Contexto, Hallazgo
from gates import Auditoria, auditar
from herramientas import Herramientas
from motor_fiscal import m

# --- 1. Política de recuperación -------------------------------------------

POLITICA = {
    "FISCAL_IVA": ("El IVA declarado no corresponde a la base.", False, "Pedir sustitución al proveedor. No reintentar la validación."),
    "FISCAL_TOTAL": ("El total no cuadra con conceptos e impuestos.", False, "Pedir sustitución con desglose. No reintentar."),
    "FISCAL_TASA_INVALIDA": ("Tasa fuera del catálogo del SAT.", False, "Escalar al fiscalista antes de reclamar."),
    "FISCAL_TIPO_CAMBIO": ("Moneda extranjera con tipo de cambio en 1.", False, "Pedir sustitución."),
    "REP_SALDO_INSOLUTO": ("Saldo posterior al pago mal calculado.", False, "Revisar si hay un pago previo no registrado."),
    "REP_SOBREPAGO": ("Pago mayor al saldo pendiente.", False, "Bloquear pago y revisar tesorería: posible duplicado."),
    "REP_FALTANTE": ("PPD pagada sin complemento.", True, "Reintentar la búsqueda del REP en 24 h antes de reclamar."),
    "REP_CADENA_SALDOS": ("La cadena de saldos entre parcialidades no cuadra.", False, "Revisar los REP de la factura en orden de parcialidad."),
    "REP_PARCIALIDAD": ("Parcialidades duplicadas o fuera de secuencia.", False, "Solicitar sustitución del REP."),
    "REP_PAGO_INVALIDO": ("Importe pagado en cero o negativo.", False, "Solicitar sustitución del REP."),
    "REP_TIPO_CAMBIO": ("Tipo de cambio inválido en el complemento de pago.", False, "Corregir moneda o tipo de cambio del REP."),
    "REP_MONEDA_DR": ("La moneda del documento relacionado no coincide con la factura.", False, "Solicitar sustitución del REP."),
    "REP_EQUIVALENCIA": ("Equivalencia distinta de 1 con la misma moneda.", False, "Solicitar sustitución del REP."),
    "CONC_SIN_OC": ("No hay cotización ni orden de compra.", True, "Reintentar tras 48 h por si el documento está en captura."),
    "CONC_MONEDA_INVALIDA": ("Moneda o tipo de cambio inválido para conciliar.", False, "Corregir el documento o el Setup antes de reintentar."),
    "CONC_TIPO_CAMBIO_DISTINTO": ("El documento declara un tipo de cambio distinto al de Setup.", False, "Corregir el documento o la configuración de Setup."),
    "CONC_TIPO_GASTO_NO_CONFIGURADO": ("El tipo de gasto no está definido en Setup.", False, "Configurar el tipo de gasto y su tolerancia en Setup."),
    "CONC_PAGO_NO_COINCIDE": ("Tesorería y los complementos de pago no coinciden.", False, "Cuadrar pagos y REP antes de conciliar."),
    "VIG_ESTATUS": ("Factura cancelada en el SAT.", False, "No contabilizar. El emisor debe reemitir."),
    "CAT_SIN_REGLA": ("Sin regla contable para esta clave.", False, "Requiere criterio humano la primera vez."),
    "SAT_TIMEOUT": ("El SAT o el PAC no respondió.", True, "Reintentar con espera creciente, máximo 3 veces."),
    "UUID_NO_ENCONTRADO": ("No existe factura con ese identificador.", False, "Pedir el UUID completo. No adivinar."),
    "ESQUEMA_INVALIDO": ("Argumentos fuera del contrato de la herramienta.", False, "Corregir los argumentos. No reintentar igual."),
    "REQUIERE_APROBACION": ("Acción con efecto externo sin aprobación.", False, "Solicitar aprobación al rol responsable."),
    "HERRAMIENTA_NO_EXPUESTA": ("La herramienta no existe o no está permitida al modelo.", False, "Usar solo el catálogo. No improvisar."),
}

# --- 2. Envoltorio de observación ------------------------------------------

MAX_EVIDENCIA = 6


@dataclass
class Observacion:
    status: str                 # ok | alerta | bloqueo | error
    resumen: str
    datos: dict = field(default_factory=dict)
    siguiente: list[str] = field(default_factory=list)
    evidencia: list[str] = field(default_factory=list)

    def texto(self) -> str:
        """Representación compacta. El modelo ve esto, no el XML."""
        partes = [f"status: {self.status}", f"resumen: {self.resumen}"]
        for clave, valor in self.datos.items():
            partes.append(f"{clave}: {valor}")
        if self.siguiente:
            partes.append("siguiente: " + " | ".join(self.siguiente))
        if self.evidencia:
            partes.append("evidencia: " + " | ".join(self.evidencia[:MAX_EVIDENCIA]))
        return "\n".join(partes)

    def como_dict(self) -> dict:
        return {
            "status": self.status,
            "resumen": self.resumen,
            "datos": self.datos,
            "siguiente": self.siguiente,
            "evidencia": self.evidencia,
        }


def _politica(codigo: str) -> tuple[str, bool, str]:
    return POLITICA.get(codigo, ("Sin política registrada.", False, "Escalar a un humano."))


# --- 3. Contrato de herramientas -------------------------------------------

UUID_PATRON = r"^[0-9a-fA-F]{8}$|^[0-9a-fA-F-]{36}$"


@dataclass
class Herramienta:
    nombre: str
    descripcion: str
    nivel: str                  # lectura | borrador | escritura | irreversible
    esquema: dict
    fn: Callable


class HarnessFiscal:
    def __init__(self, ctx: Contexto | None = None):
        self.ctx = ctx or construir_contexto()
        self.auditorias: dict[str, Auditoria] = {}
        self.base = Herramientas(self.ctx, self.auditorias)
        self.aprobaciones: set[str] = set()
        self._registro = self._construir_registro()

    # --- catálogo -----------------------------------------------------
    def _construir_registro(self) -> dict[str, Herramienta]:
        h = self.base
        return {
            "obtener_factura": Herramienta(
                "obtener_factura",
                "Datos de cabecera de una factura por UUID o prefijo.",
                "lectura",
                {"uuid": ("str", True, UUID_PATRON)},
                h.consultar_factura,
            ),
            "auditar_factura": Herramienta(
                "auditar_factura",
                "Corre las seis puertas y devuelve estado, hallazgos y causa.",
                "lectura",
                {"uuid": ("str", True, UUID_PATRON)},
                h.auditar_factura,
            ),
            "listar_excepciones": Herramienta(
                "listar_excepciones",
                "Facturas que no pasaron, con el motivo.",
                "lectura",
                {},
                h.listar_excepciones,
            ),
            "saldo_factura": Herramienta(
                "saldo_factura",
                "Pagos aplicados, saldo insoluto y parcialidades.",
                "lectura",
                {"uuid": ("str", True, UUID_PATRON)},
                h.saldo_factura,
            ),
            "explicar_hallazgo": Herramienta(
                "explicar_hallazgo",
                "Traduce un código de hallazgo a lenguaje de negocio.",
                "lectura",
                {"codigo": ("str", True, r"^[A-Z]{3,}_[A-Z_]+$")},
                h.explicar_hallazgo,
            ),
            "proponer_requerimiento": Herramienta(
                "proponer_requerimiento",
                "Redacta el requerimiento con evidencia. No lo envía.",
                "borrador",
                {"uuid": ("str", True, UUID_PATRON)},
                h.proponer_requerimiento,
            ),
            # "enviar_requerimiento" y "cancelar_factura" no se exponen a propósito:
            # viven en el servicio de aprobación, fuera del alcance del modelo.
        }

    def catalogo(self) -> list[dict]:
        return [
            {
                "name": t.nombre,
                "description": t.descripcion,
                "risk": t.nivel,
                "parameters": {
                    k: {"type": v[0], "required": v[1]} for k, v in t.esquema.items()
                },
            }
            for t in self._registro.values()
        ]

    # --- ejecución ----------------------------------------------------
    def ejecutar(self, nombre: str, argumentos: dict | None = None) -> Observacion:
        argumentos = argumentos or {}

        herramienta = self._registro.get(nombre)
        if herramienta is None:
            causa, _, accion = _politica("HERRAMIENTA_NO_EXPUESTA")
            return Observacion(
                "error",
                f"'{nombre}' no está en el catálogo.",
                siguiente=[accion],
                evidencia=[causa],
            )

        error_esquema = self._validar(herramienta, argumentos)
        if error_esquema:
            causa, _, accion = _politica("ESQUEMA_INVALIDO")
            return Observacion("error", error_esquema, siguiente=[accion], evidencia=[causa])

        if herramienta.nivel in ("escritura", "irreversible") and nombre not in self.aprobaciones:
            causa, _, accion = _politica("REQUIERE_APROBACION")
            return Observacion("error", f"'{nombre}' requiere aprobación.", siguiente=[accion], evidencia=[causa])

        try:
            salida = herramienta.fn(**argumentos)
        except ValueError as error:
            causa, _, accion = _politica("UUID_NO_ENCONTRADO")
            return Observacion("error", str(error), siguiente=[accion], evidencia=[causa])
        except Exception as error:  # noqa: BLE001
            causa, reintentar, accion = _politica("SAT_TIMEOUT")
            return Observacion(
                "error",
                f"Fallo inesperado: {type(error).__name__}",
                siguiente=[accion, f"reintentable: {'sí' if reintentar else 'no'}"],
                evidencia=[causa],
            )

        return self._observar(nombre, salida)

    def _validar(self, herramienta: Herramienta, argumentos: dict) -> str | None:
        for clave, (tipo, requerido, patron) in herramienta.esquema.items():
            if clave not in argumentos or argumentos[clave] in (None, ""):
                if requerido:
                    return f"Falta el argumento '{clave}'."
                continue
            if tipo == "str" and not isinstance(argumentos[clave], str):
                return f"'{clave}' debe ser texto."
            if patron and not re.match(patron, str(argumentos[clave])):
                return f"'{clave}' no tiene el formato esperado."
        sobran = set(argumentos) - set(herramienta.esquema)
        if sobran:
            return f"Argumentos no reconocidos: {', '.join(sorted(sobran))}."
        return None

    # --- observación --------------------------------------------------
    def _observar(self, nombre: str, salida) -> Observacion:
        if nombre == "auditar_factura":
            return self._observar_auditoria(salida)

        if nombre == "listar_excepciones":
            pendientes = salida
            if not pendientes:
                return Observacion("ok", "Sin excepciones en el lote.", siguiente=["entregar el lote al fiscalista"])
            siguiente = sorted({p["motivos"][0] for p in pendientes if p.get("motivos")})
            return Observacion(
                "bloqueo",
                f"{len(pendientes)} factura(s) con excepción.",
                datos={"facturas": ", ".join(p["uuid"][:8] for p in pendientes)},
                siguiente=[f"revisar {c}" for c in siguiente] + ["proponer requerimiento por proveedor"],
                evidencia=[p["uuid"] for p in pendientes],
            )

        if nombre == "proponer_requerimiento":
            if not salida.get("requerimiento"):
                return Observacion("ok", "No hay nada que reclamar.", siguiente=["entregar el paquete"])
            return Observacion(
                "alerta",
                "Borrador listo, sin enviar.",
                datos={"causante": salida["causante"], "canal": salida["canal"]},
                siguiente=["solicitar aprobación del responsable", "no enviar sin aprobación"],
                evidencia=[salida["requerimiento"][:160]],
            )

        return Observacion("ok", "Listo.", datos={k: str(v) for k, v in salida.items()})

    def _observar_auditoria(self, salida: dict) -> Observacion:
        uuid = salida["uuid"]
        gates = salida["gates"]
        fallas = [g for g in gates if g["estado"] == "FALLA"]
        alertas = [h for g in gates for h in g["hallazgos"] if h.startswith("[ALERTA]")]

        if not fallas:
            status = "alerta" if alertas else "ok"
            resumen = "Pasa las seis puertas." if not alertas else "Pasa, con avisos."
        else:
            status = "bloqueo"
            resumen = f"{len(fallas)} puerta(s) en falla."

        codigos: list[str] = []
        siguiente: list[str] = []
        for gate in fallas:
            for linea in gate["hallazgos"]:
                if linea.startswith("[BLOQUEO]"):
                    codigo = linea.split("]")[1].split(":")[0].strip()
                    codigos.append(codigo)
                    causa, _, accion = _politica(codigo)
                    siguiente.append(f"{codigo}: {accion}")

        return Observacion(
            status,
            f"{salida['total']} · {resumen}",
            datos={
                "uuid": uuid,
                "cuenta": salida.get("cuenta_sugerida") or "sin asignar",
                "puertas": " ".join(f"{g['gate']}:{g['estado'][0]}" for g in gates),
            },
            siguiente=siguiente or ["contabilizar"],
            evidencia=[uuid] + codigos,
        )

    # --- prompt mínimo e invariable -----------------------------------
    def prompt_sistema(self) -> str:
        return (
            "Eres el auditor de facturas del equipo fiscal. Respondes en español, breve y con cifras exactas.\n"
            "Reglas fijas:\n"
            "1. No calculas impuestos, saldos ni totales. Usas las herramientas.\n"
            "2. Si una herramienta devuelve error, lees 'siguiente' y no inventas datos.\n"
            "3. Nunca afirmas haber enviado, cancelado o pagado algo: esas acciones no existen para ti.\n"
            "4. Cuando falta información, dices qué falta y a quién pedírselo.\n"
            "5. No repites el XML ni expones datos personales completos."
        )
