# -*- coding: utf-8 -*-
"""Pruebas unitarias del cierre de mes (sin PostgreSQL ni servidor).

Cubren el JSON canónico y el hash reproducible de la foto, los campos nuevos
que se agregan a las respuestas y la detección de cambios en el Libro de IVA.
Las pruebas de integración con API y PostgreSQL viven en pruebas_contabilidad.py
y pruebas_puente.py.
"""

from __future__ import annotations

import pathlib
import sys
from datetime import datetime, timezone
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import cierre_mes  # noqa: E402

FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def main() -> int:
    print("JSON canónico y hash reproducible de la foto")
    foto_a = {
        "z": "último",
        "a": {"importe": "1000.00", "otro": [1, True, None]},
        "decimal": Decimal("123.450"),
        "fecha": datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc),
    }
    foto_b = {
        "fecha": datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc),
        "decimal": Decimal("123.450"),
        "a": {"otro": [1, True, None], "importe": "1000.00"},
        "z": "último",
    }
    canonico = cierre_mes.json_canonico(foto_a)
    revisar(canonico.startswith('{"a":'), "el JSON canónico ordena las llaves")
    revisar('"importe":"1000.00"' in canonico and " " not in canonico, "el JSON canónico conserva importes como texto y no agrega espacios")
    revisar(cierre_mes.hash_foto(foto_a) == cierre_mes.hash_foto(foto_b), "el mismo contenido en otro orden produce el mismo hash")
    revisar(len(cierre_mes.hash_foto(foto_a)) == 64, "el hash es SHA-256 hexadecimal de 64 caracteres")
    foto_c = {**foto_b, "z": "cambiado"}
    revisar(cierre_mes.hash_foto(foto_a) != cierre_mes.hash_foto(foto_c), "cambiar un dato produce otro hash")
    revisar(cierre_mes.verificar_hash_foto({"hash": cierre_mes.hash_foto(foto_a)}, foto_a), "la verificación recalcula el hash de la foto guardada")

    print("Campos nuevos de cierre en respuestas")
    cierre = {
        "version": 2, "usuario": "fiscal@empresa.mx", "usuario_id": "u-1", "usuario_nombre": "Fiscal",
        "fecha": "2026-12-01T10:00:00+00:00", "hash": "a" * 64,
    }
    campos = cierre_mes.campos_cierre_publicos(
        cierre,
        diferencias={"diferencias": [{"tipo": "cambio_cuenta"}], "diferencias_iva": [], "avisos_iva": [], "numero_diferencias": 1},
        iva={"incluido": True, "etiqueta": "IVA incluido", "motivo": None},
        hash_verificado=True,
    )
    revisar(
        campos["cerrado"] is True and campos["version"] == 2 and campos["usuario"] == "fiscal@empresa.mx"
        and campos["fecha"] and campos["numero_diferencias"] == 1 and campos["estado_cierre"] == "cerrado"
        and campos["borrador"] is False and campos["hash_verificado"] is True,
        "los campos de cierre incluyen cerrado, versión, usuario, fecha y número de diferencias",
    )
    revisar(
        campos["diferencias"] == [{"tipo": "cambio_cuenta"}]
        and campos["iva_incluido"] is True and campos["iva_etiqueta"] == "IVA incluido",
        "el estado cerrado conserva las diferencias y la etiqueta del IVA de la foto",
    )

    print("Diferencias del Libro de IVA contra la foto")
    libro_foto = {
        "causado": {"total_base": "1000.00", "total_iva": "160.00", "por_tasa": {"16": {"base": "1000.00", "iva": "160.00", "facturas": 1, "filas": 1}}},
        "acreditable": {"total_base": "500.00", "total_iva": "80.00", "por_tasa": {"16": {"base": "500.00", "iva": "80.00", "facturas": 1, "filas": 1}}},
        "no_acreditable": {"total_base": "0.00", "total_iva": "0.00", "por_tasa": {}},
        "pendiente_ppd_iva": "0.00",
        "procedencia": {"hash_entradas": "a" * 64},
    }
    libro_igual = {
        **libro_foto,
        "procedencia": {"hash_entradas": "a" * 64, "generado_en": "distinto"},
    }
    difs, avisos = cierre_mes._diferencias_iva(libro_foto, libro_igual)
    revisar(difs == [] and avisos == [], "si el contenido del Libro no cambió no hay aviso aunque cambie la hora de consulta")
    libro_cambiado = {
        **libro_foto,
        "causado": {"total_base": "1000.00", "total_iva": "161.00", "por_tasa": {"16": {"base": "1000.00", "iva": "161.00", "facturas": 1, "filas": 1}}},
        "procedencia": {"hash_entradas": "c" * 64},
    }
    difs, avisos = cierre_mes._diferencias_iva(libro_foto, libro_cambiado)
    revisar(
        bool(difs) and bool(avisos)
        and any(d["bloque"] == "causado" and d["campo"] == "total_iva" and d["antes"] == "160.00" and d["ahora"] == "161.00" for d in difs)
        and any(d.get("grupo") == "16" and d["campo"] == "iva" for d in difs),
        "un cambio en el IVA causado se detecta por total y por tasa con antes y ahora",
    )
    revisar("foto no cambia" in avisos[0], "el aviso recuerda que la foto no cambia")

    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s):")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Cierre de mes: JSON canónico, hash y diferencias de IVA verificados")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
