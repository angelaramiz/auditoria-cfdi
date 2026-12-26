"""Pruebas de H4-F3: explicación determinista «Por qué quedó así».

    python engine/pruebas_h4_f3.py

Cubre los cinco ejemplos de aceptación A-1 con datos sintéticos en memoria,
el caso sin información, la zona horaria y la respuesta de
GET /api/v1/facturas/{uuid} con explicacion_estado.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from zoneinfo import ZoneInfo

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _dsn() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                if clave:
                    return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    return None


DSN = _dsn()
if not DSN:
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de H4-F3.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402
from explicacion_estado import construir_explicacion  # noqa: E402

RFC_X = "H4F3261226AB1"
PWD = "Clave-H4F3-2026"
UUID_01 = "11111111-1111-1111-1111-111111111111"
MEXICO = ZoneInfo("America/Mexico_City")
cliente = TestClient(aplicacion)


def sin_auditoria_extra(estado: str = "EXCEPCION") -> dict:
    return {
        "estado_auditoria": estado,
        "estado_automatico": estado,
        "estatus_sat_visible": "vigente",
        "sat_consultado_en": "2026-12-20T02:00:00+00:00",
        "regreso_revision": None,
        "ajuste_manual": None,
    }


def gate(codigo: str, hallazgos: list[dict]) -> dict:
    return {"codigo": codigo, "nombre": codigo, "estado": "FALLA" if hallazgos else "PASA", "hallazgos": hallazgos}


def hallazgo(gate_codigo: str, codigo: str, mensaje: str, *, gravedad: str = "BLOQUEO", estado: str = "abierto") -> dict:
    return {
        "gate": gate_codigo,
        "codigo": codigo,
        "gravedad": gravedad,
        "mensaje": mensaje,
        "esperado": "valor esperado",
        "encontrado": "valor encontrado",
        "causante": "proveedor",
        "accion": "corregir el CFDI",
        "estado": estado,
    }


def pruebas_unitarias() -> None:
    print("A-1: los cinco ejemplos de aceptación")

    # 1) Sin orden de compra y sin contradicciones de Fuente de verdad.
    factura = sin_auditoria_extra()
    auditoria = {"gates": [gate("G4", [hallazgo("G4", "OC_FALTANTE", "Falta la orden de compra de la factura.")])]}
    exp = construir_explicacion(factura, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["bloqueo"]
        and exp["items"][0]["codigo"] == "OC_FALTANTE"
        and "Falta la orden de compra" in exp["texto"],
        "1) Excepción sin orden de compra y sin contradicciones: la frase nombra la orden de compra",
    )

    # 2) IVA mal recalculado y sin orden de compra: ambas causas, todos los bloqueos abiertos.
    auditoria = {
        "gates": [
            gate("G3", [hallazgo("G3", "IVA_MAL_RECALCULADO", "El IVA recalculado no coincide con el CFDI.")]),
            gate("G4", [hallazgo("G4", "OC_FALTANTE", "Falta la orden de compra de la factura.")]),
            gate("G5", [hallazgo("G5", "CERRADO", "Bloqueo ya resuelto.", estado="resuelto")]),
        ]
    }
    exp = construir_explicacion(factura, auditoria, MEXICO)
    tipos = [i["tipo"] for i in exp["items"]]
    codigos = [i.get("codigo") for i in exp["items"] if i["tipo"] == "bloqueo"]
    revisar(
        tipos == ["bloqueo", "bloqueo"]
        and codigos == ["IVA_MAL_RECALCULADO", "OC_FALTANTE"]
        and "IVA recalculado" in exp["texto"]
        and "orden de compra" in exp["texto"]
        and "CERRADO" not in exp["texto"],
        "2) Excepción con IVA mal recalculado y sin orden de compra: nombra las dos causas abiertas y omite las resueltas",
    )

    # 3) Lista por ajuste manual: quién, cuándo, motivo, anterior → nuevo y conservación del automático.
    factura_manual = {
        "estado_auditoria": "LISTO",
        "estado_automatico": "EXCEPCION",
        "estatus_sat_visible": "vigente",
        "regreso_revision": None,
        "ajuste_manual": {
            "valor_anterior": "EXCEPCION",
            "valor_nuevo": "LISTO",
            "motivo": "El proveedor entregó el XML corregido y se validó el cuadre",
            "creado_en": "2026-12-21T18:30:00+00:00",
            "creado_por": {"nombre": "Ana Fiscalista", "email": "ana@ejemplo.mx"},
        },
    }
    auditoria = {"gates": [gate("G3", [hallazgo("G3", "IVA", "IVA observado", estado="resuelto")])]}
    exp = construir_explicacion(factura_manual, auditoria, MEXICO)
    item = exp["items"][0]
    revisar(
        [i["tipo"] for i in exp["items"]] == ["ajuste_manual"]
        and item["titulo"] == "Ajuste manual vigente"
        and "Ana Fiscalista" in item["texto"]
        and "21/12/2026 12:30" in item["texto"]
        and "El proveedor entregó el XML corregido" in item["texto"]
        and "Excepción" in item["texto"] and "Listo" in item["texto"]
        and "resultado automático" in item["texto"].lower()
        and "XML original" in item["texto"],
        "3) Lista por ajuste manual: dice quién, cuándo, motivo, cambio y que el automático y el XML se conservan",
    )

    # 4) Lista con contradicción en Fuente de verdad: no es causa del estado.
    factura_lista = sin_auditoria_extra("LISTO")
    auditoria = {"gates": [gate("G1", []), gate("G2", [])]}
    exp = construir_explicacion(factura_lista, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["listo_automatico"]
        and "Lista" in exp["texto"]
        and "contradic" not in exp["texto"].lower()
        and "Fuente de verdad" not in exp["texto"],
        "4) Lista con contradicción en Fuente de verdad: se explica como Lista automática y no presenta la contradicción como causa",
    )

    # 5) Lista automática que el SAT reporta cancelada después, sin ajuste manual ni nueva auditoría.
    factura_sat = {
        "estado_auditoria": "EXCEPCION",
        "estado_automatico": "LISTO",
        "estatus_sat_visible": "cancelada",
        "sat_estado": "cancelado",
        "sat_consultado_en": "2026-12-23T03:15:00+00:00",
        "ajuste_manual": None,
        "regreso_revision": {
            "origen": "automatico",
            "desde": "2026-12-23T03:15:00+00:00",
            "estado_anterior": "LISTO",
            "bloqueos_detalle": [{
                "gate": "G2",
                "codigo": "VIG_ESTATUS",
                "mensaje": "El SAT reporta cancelada la factura",
                "esperado": "vigente",
                "encontrado": "cancelado",
            }],
        },
    }
    auditoria = {"gates": [gate("G2", [hallazgo("G2", "VIG_ESTATUS", "El SAT reporta cancelada la factura")])]}
    exp = construir_explicacion(factura_sat, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["sat_no_vigente"]
        and exp["items"][0]["titulo"] == "El SAT ya no la reporta vigente"
        and "El SAT ya no la reporta vigente" in exp["texto"]
        and "22/12/2026 21:15" in exp["texto"]
        and "Cancelada" in exp["texto"]
        and "ajuste manual" not in exp["texto"].lower()
        and "por eso su estado efectivo es Excepción" in exp["texto"],
        "5) Lista automática que el SAT reporta cancelada después: dice «El SAT ya no la reporta vigente» con fecha local y no lo atribuye a puertas ni ajuste",
    )

    # Zona horaria: la misma consulta se presenta en la zona recibida.
    exp_utc = construir_explicacion(factura_sat, auditoria, ZoneInfo("UTC"))
    revisar(
        "23/12/2026 03:15" in exp_utc["texto"],
        "la fecha de consulta SAT se presenta en la zona horaria solicitada",
    )

    print("Casos límite sin inventar causas")
    exp_vacia = construir_explicacion(sin_auditoria_extra(), None, MEXICO)
    revisar(
        [i["tipo"] for i in exp_vacia["items"]] == ["sin_informacion"]
        and "No se inventa una causa" in exp_vacia["texto"],
        "Excepción sin bloqueos, regreso ni ajuste: dice que falta información y no inventa una causa",
    )
    exp_sin = construir_explicacion(sin_auditoria_extra("SIN_AUDITORIA"), None, MEXICO)
    revisar(
        [i["tipo"] for i in exp_sin["items"]] == ["sin_auditoria"]
        and "Todavía no hay una auditoría" in exp_sin["texto"],
        "Sin auditoría: lo dice expresamente",
    )
    exp_alerta = construir_explicacion(
        sin_auditoria_extra(),
        {"gates": [gate("G4", [hallazgo("G4", "SIN_PAGO", "Sin pago", gravedad="ALERTA")])]},
        MEXICO,
    )
    revisar(
        [i["tipo"] for i in exp_alerta["items"]] == ["sin_informacion"],
        "una ALERTA no se presenta como bloqueo que decide la Excepción",
    )


def pruebas_api() -> None:
    print("API: detalle de factura incluye explicacion_estado")
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC_X,))
    empresa = str(api_cli.crear_empresa("H4-F3 Explicación", RFC_X))
    api_cli.crear_usuario(RFC_X, "admin.h4f3@prueba.mx", "Admin H4F3", "administrador", PWD)
    try:
        sesion = cliente.post("/api/v1/sesiones", json={"empresa": RFC_X, "email": "admin.h4f3@prueba.mx", "password": PWD})
        revisar(sesion.status_code == 201, "se crea la sesión sintética de H4-F3")
        token = sesion.json()["token"]
        cabecera = {"Authorization": f"Bearer {token}"}
        archivo = FIX / "01_pue_correcta.xml"
        subida = cliente.post(
            "/api/v1/archivos",
            headers=cabecera,
            files={"archivo": ("01_pue_correcta.xml", archivo.read_bytes(), "application/xml")},
        )
        revisar(subida.status_code == 202, "se sube el XML sintético de ejemplo")
        procesado = worker.procesar_siguiente(tenant_id=empresa)
        revisar(bool(procesado and procesado.get("estado") == "terminado"), "el worker procesa la factura sintética")

        detalle = cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera)
        revisar(detalle.status_code == 200, "GET /api/v1/facturas/{uuid} responde 200")
        explicacion = detalle.json().get("explicacion_estado") or {}
        items = explicacion.get("items") or []
        revisar(
            explicacion.get("estado") == "EXCEPCION"
            and isinstance(items, list) and len(items) > 0
            and any(item.get("tipo") == "bloqueo" for item in items)
            and bool(explicacion.get("texto")),
            "el detalle devuelve explicacion_estado con los bloqueos abiertos de la factura de ejemplo",
        )
        revisar(
            all(
                {"tipo", "titulo", "texto"} <= set(item)
                for item in items
            ),
            "cada motivo de la explicación trae tipo, título y texto",
        )
        revisar(
            cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera, params={"huso": "No/Existe"}).status_code == 422,
            "el detalle rechaza un huso horario inválido",
        )
        revisar(
            cliente.get(f"/api/v1/facturas/{UUID_01}").status_code == 401,
            "sin sesión el detalle exige autenticación",
        )
    finally:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC_X,))


def main() -> int:
    pruebas_unitarias()
    pruebas_api()
    if FALLOS:
        print(f"\nH4-F3: {len(FALLOS)} comprobación(es) fallaron.")
        return 1
    print("\nH4-F3: todas las comprobaciones pasaron.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
