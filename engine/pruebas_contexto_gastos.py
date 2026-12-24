# -*- coding: utf-8 -*-
"""Pruebas unitarias del contexto por factura y de posibles duplicados.

No requieren PostgreSQL, FastAPI ni Node: cubren la validación y el resumen del
contexto de vehículo por factura, la alerta de combustible sin contexto, el
detector determinista de posibles duplicados, la alerta no bloqueante y la
pregunta para revisar el posible duplicado.
"""

from __future__ import annotations

import pathlib
import sys
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import contexto_gastos  # noqa: E402

FALLOS: list[str] = []

UUID_F1 = "a1000000-0000-4000-8000-000000000001"
UUID_F2 = "a1000000-0000-4000-8000-000000000002"
UUID_F3 = "a1000000-0000-4000-8000-000000000003"
UUID_D1 = "d1000000-0000-4000-8000-000000000001"
UUID_D2 = "d1000000-0000-4000-8000-000000000002"


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def estado_combustible() -> dict:
    def fila(uuid: str, dia: str, importe: str, descripcion: str) -> dict:
        return {
            "factura_uuid": uuid, "fecha": dia, "descripcion": descripcion,
            "importe": importe, "rfc_contraparte": "GAS990101AB1",
            "nombre_contraparte": "GASOLINERA DEL NORTE SA DE CV",
            "cuenta_codigo": "608-001", "cuenta_nombre": "Gasolina y combustible",
        }

    return {
        "costos": {"cuentas": []},
        "gastos": {"cuentas": [{
            "codigo": "608-001", "nombre": "Gasolina y combustible", "contexto": "vehiculo",
            "filas": [
                fila(UUID_F1, "2026-11-05", "1500.00", "Gasolina Magna 45 litros"),
                fila(UUID_F2, "2026-11-06", "900.00", "Gasolina Premium 30 litros"),
                fila(UUID_F3, "2026-11-07", "600.00", "Gasolina Magna 20 litros"),
            ],
        }]},
    }


def contextos_completos() -> dict:
    return {
        UUID_F1: {"unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto"},
        UUID_F2: {"unidad": "Unidad 07", "placas": "XYZ-789-A", "uso": "Ventas"},
        UUID_F3: {"unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto"},
    }


def factura_duplicado(uuid: str, **extra) -> dict:
    base = {
        "id": f"id-{uuid}",
        "uuid_cfdi": uuid,
        "tipo": "I",
        "fecha": date(2026, 11, 20),
        "rfc_emisor": "DUP990101AB1",
        "nombre_emisor": "Papelería Duplicada SA",
        "moneda": "MXN",
        "total": Decimal("11600.00"),
        "iva_trasladado": Decimal("1600.00"),
    }
    base.update(extra)
    return base


def probar_contexto_factura() -> None:
    print("Contexto de vehículo por factura")
    limpio = contexto_gastos.normalizar_contexto_factura({
        "unidad": "  Unidad   04 ", "placas": "abc-123-d", "uso": " Reparto  de mercancías ",
        "kilometraje": "12345.67", "responsable": " Juan Pérez ", "nota": " Ruta norte ",
    })
    revisar(limpio["unidad"] == "Unidad 04" and limpio["placas"] == "ABC-123-D" and limpio["uso"] == "Reparto de mercancías",
            "normaliza espacios y guarda las placas en mayúsculas")
    revisar(limpio["responsable"] == "Juan Pérez" and limpio["nota"] == "Ruta norte", "limpia responsable y nota opcionales")
    revisar(limpio["kilometraje"] == Decimal("12345.7") and limpio["tipo_contexto"] == "vehiculo" and limpio["item_clave"] == "",
            "kilometraje se redondea a un decimal y el tipo por omisión es vehiculo")

    revisar(contexto_gastos.normalizar_contexto_factura({
        "unidad": "U-1", "placas": "ABC", "uso": "Traslado", "kilometraje": "",
    })["kilometraje"] is None, "kilometraje vacío queda nulo")

    for datos, mensaje in [
        ({"unidad": "", "placas": "ABC", "uso": "Traslado"}, "exige unidad"),
        ({"unidad": "U-1", "placas": "", "uso": "Traslado"}, "exige placas"),
        ({"unidad": "U-1", "placas": "ABC", "uso": ""}, "exige uso"),
        ({"unidad": "U-1", "placas": "ABC", "uso": "Traslado", "kilometraje": "-1"}, "rechaza kilometraje negativo"),
        ({"unidad": "U-1", "placas": "ABC", "uso": "Traslado", "kilometraje": "abc"}, "rechaza kilometraje no numérico"),
        ({"unidad": "U-1", "placas": "ABC", "uso": "Traslado", "tipo_contexto": "inventado"}, "rechaza tipo de contexto inventado"),
    ]:
        try:
            contexto_gastos.normalizar_contexto_factura(datos)
            revisar(False, mensaje)
        except ValueError:
            revisar(True, mensaje)

    revisar(contexto_gastos.contexto_completo(contextos_completos()[UUID_F1]) is True, "un contexto con unidad, placas y uso está completo")
    revisar(contexto_gastos.contexto_completo({"unidad": "U-4", "placas": "", "uso": "Reparto"}) is False, "un contexto sin placas está incompleto")
    revisar(contexto_gastos.columnas_faltantes({"unidad": "U-4", "placas": "", "uso": "Reparto"}) == ["placas"], "lista las columnas faltantes del contexto")

    filas = contexto_gastos.facturas_vehiculo(estado_combustible())
    revisar(len(filas) == 3 and [f["factura_uuid"] for f in filas] == [UUID_F1, UUID_F2, UUID_F3],
            "agrupa una fila por factura de vehículo ordenada por fecha")
    revisar(filas[0]["importe"] == "1500.00" and filas[0]["conceptos"] == 1 and filas[0]["cuentas"][0]["codigo"] == "608-001",
            "la fila de factura resume importe, conceptos y cuenta de vehículo")


def probar_alerta_combustible() -> None:
    print("Alerta de combustible sin contexto por factura")
    estado = estado_combustible()
    vacia = contexto_gastos.alerta_combustible_sin_contexto(estado, None, {})
    revisar(len(vacia) == 1 and vacia[0]["importe"] == "3000.00" and vacia[0]["evidencia"]["conceptos"] == 3,
            "sin contextos por factura alerta los 3 conceptos por 3,000.00")
    revisar(vacia[0]["evidencia"]["facturas"] == 3 and len(vacia[0]["evidencia"]["pendientes"]) == 3,
            "la evidencia separa los conceptos y las facturas pendientes")
    revisar(sorted(vacia[0]["evidencia"]["pendientes"][0]["faltantes"]) == ["placas", "unidad", "uso"],
            "la factura pendiente indica unidad, placas y uso como faltantes")

    mensual = {"estado": "respondida", "respuesta": {"unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto"}}
    con_mensual = contexto_gastos.alerta_combustible_sin_contexto(estado, mensual, {})
    revisar(len(con_mensual) == 1 and con_mensual[0]["importe"] == "3000.00",
            "la respuesta mensual es resumen y no apaga la alerta si faltan contextos por factura")
    legado = contexto_gastos.alerta_combustible_sin_contexto(estado, mensual, None)
    revisar(legado == [], "sin mapa por factura se conserva el comportamiento anterior de la respuesta mensual")

    parcial = {UUID_F1: contextos_completos()[UUID_F1]}
    alerta_parcial = contexto_gastos.alerta_combustible_sin_contexto(estado, mensual, parcial)
    revisar(len(alerta_parcial) == 1 and alerta_parcial[0]["importe"] == "1500.00"
            and alerta_parcial[0]["evidencia"]["facturas"] == 2
            and sorted(p["factura_uuid"] for p in alerta_parcial[0]["evidencia"]["pendientes"]) == [UUID_F2, UUID_F3],
            "con F1 completa solo quedan pendientes F2 y F3 por 1,500.00")

    incompleto = {**contextos_completos(), UUID_F2: {"unidad": "Unidad 07", "placas": "", "uso": "Ventas"}}
    alerta_incompleto = contexto_gastos.alerta_combustible_sin_contexto(estado, None, incompleto)
    revisar(len(alerta_incompleto) == 1 and alerta_incompleto[0]["importe"] == "900.00"
            and alerta_incompleto[0]["evidencia"]["pendientes"][0]["faltantes"] == ["placas"],
            "un contexto incompleto mantiene pendiente solo esa factura")

    revisar(contexto_gastos.alerta_combustible_sin_contexto(estado, None, contextos_completos()) == [],
            "con las 3 facturas completas (2,100.00 en Unidad 04 y 900.00 en Unidad 07) la alerta se apaga")


def probar_duplicados() -> None:
    print("Detector determinista de posibles duplicados")
    f1 = factura_duplicado(UUID_D1)
    f2 = factura_duplicado(UUID_D2)
    grupos = contexto_gastos.grupos_duplicados([f1, f2])
    revisar(len(grupos) == 1 and grupos[0]["total"] == "11600.00" and grupos[0]["iva_trasladado"] == "1600.00",
            "dos facturas con mismo RFC, fecha, total, IVA y moneda forman un grupo")
    revisar(grupos[0]["clave"].startswith("duplicado:") and len(grupos[0]["clave"]) == len("duplicado:") + 32,
            "el grupo tiene una clave estable con hash")
    revisar(sorted(f["factura_uuid"] for f in grupos[0]["facturas"]) == [UUID_D1, UUID_D2],
            "el grupo conserva los dos UUID distintos")

    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D1)]) == [],
            "el mismo UUID repetido no cuenta como duplicado")
    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D2, fecha=date(2026, 11, 21))]) == [],
            "distinta fecha no es duplicado")
    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D2, total=Decimal("11500.00"))]) == [],
            "distinto total no es duplicado")
    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D2, iva_trasladado=Decimal("0.00"))]) == [],
            "distinto IVA no es duplicado")
    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D2, rfc_emisor="OTRO990101AB1")]) == [],
            "distinto RFC no es duplicado")
    revisar(contexto_gastos.grupos_duplicados([f1, factura_duplicado(UUID_D2, tipo="E")]) == [],
            "solo facturas de ingreso recibidas participan en el detector")

    print("Alerta y pregunta de posible duplicado sin bloquear")
    alertas = contexto_gastos.alertas_posible_duplicado([f1, f2])
    revisar(len(alertas) == 1 and alertas[0]["tipo"] == "posible_duplicado" and alertas[0]["gravedad"] == "REVISAR",
            "un grupo sin revisar levanta una alerta REVISAR")
    revisar(alertas[0]["importe"] == "11600.00" and alertas[0]["factura_uuid"] is None
            and sorted(x["factura_uuid"] for x in alertas[0]["evidencia"]["facturas"]) == [UUID_D1, UUID_D2],
            "la alerta muestra el importe y los dos UUID en evidencia, sin elegir una factura sola")
    revisar("no excluye" in alertas[0]["sugerencia"].lower() or "no elimina" in alertas[0]["sugerencia"].lower(),
            "la sugerencia aclara que no se excluye automáticamente ninguna factura")

    clave = grupos[0]["clave"]
    justificada = contexto_gastos.alertas_posible_duplicado([f1, f2], {
        clave: {"id": "q-dup", "estado": "respondida", "respuesta": {"decision": "gasto_distinto", "motivo": "Compras de dos sucursales"}},
    })
    revisar(justificada == [], "responder «es un gasto distinto» con motivo apaga la alerta")

    confirmada = contexto_gastos.alertas_posible_duplicado([f1, f2], {
        clave: {"id": "q-dup", "estado": "respondida", "respuesta": {"decision": "duplicado", "motivo": "Misma compra capturada dos veces"}},
    })
    revisar(len(confirmada) == 1 and confirmada[0]["gravedad"] == "ALERTA"
            and confirmada[0]["estado_revision"] == "duplicado_confirmado"
            and confirmada[0]["evidencia"]["decision"] == "duplicado",
            "confirmar el duplicado sube la gravedad y deja evidencia de la decisión")

    abierta = contexto_gastos.alertas_posible_duplicado([f1, f2], {
        clave: {"id": "q-dup", "estado": "abierta", "respuesta": None},
    })
    revisar(len(abierta) == 1 and abierta[0]["gravedad"] == "REVISAR" and abierta[0]["evidencia"]["pregunta_id"] == "q-dup",
            "una pregunta abierta enlaza la alerta con su pregunta")

    snap = contexto_gastos.snapshot_pregunta_duplicado(grupos[0])
    revisar(snap["tipo"] == "duplicado" and snap["motivo"] == "posible_duplicado"
            and snap["clave"] == clave and snap["importe"] == Decimal("11600.00"),
            "la pregunta de duplicado guarda tipo, motivo, clave e importe")
    revisar(UUID_D1 in snap["pregunta"] and UUID_D2 in snap["pregunta"],
            "la pregunta muestra los dos UUID para poder revisarlos")
    revisar([o["valor"] for o in snap["opciones"]] == ["gasto_distinto", "duplicado"]
            and snap["opciones"][0]["requiere_motivo"] is True,
            "la pregunta ofrece gasto distinto con motivo o duplicado")


def main() -> int:
    probar_contexto_factura()
    print()
    probar_alerta_combustible()
    print()
    probar_duplicados()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Contexto por factura y posibles duplicados: pruebas unitarias OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
