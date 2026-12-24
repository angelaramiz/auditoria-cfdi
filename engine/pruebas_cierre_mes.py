# -*- coding: utf-8 -*-
"""Pruebas unitarias del cierre de mes (sin PostgreSQL ni servidor).

Cubren el JSON canónico y el hash reproducible de la foto, los campos nuevos
que se agregan a las respuestas y la detección de cambios en el Libro de IVA.
Las pruebas de integración con API y PostgreSQL viven en pruebas_contabilidad.py
y pruebas_puente.py.
"""

from __future__ import annotations

import json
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
    libro_otra_huella_igual = {**libro_foto, "procedencia": {"hash_entradas": "b" * 64}}
    difs, avisos = cierre_mes._diferencias_iva(libro_foto, libro_otra_huella_igual)
    revisar(
        difs == [] and avisos == [],
        "A4: si el contenido del Libro es igual, una huella de entradas distinta (incluye otros meses) no marca diferencia ni aviso",
    )

    print("A3: facturas comparables del Libro y de Contabilidad")
    libro_mixto = {
        "causado": {
            "filas": [
                {"factura_uuid": "uuid-venta", "momento": "factura"},
                {"factura_uuid": "uuid-ppd-otro-mes", "momento": "pago", "fecha_factura": "2026-10-10"},
            ]
        },
        "acreditable": {
            "filas": [
                {"factura_uuid": "uuid-pue", "momento": "factura"},
                {"factura_uuid": "uuid-ppd-mismo-mes", "momento": "pago", "fecha_factura": "2026-11-10"},
            ]
        },
        "no_acreditable": {"filas": []},
        "pendiente_ppd": [{"factura_uuid": "uuid-ppd-pendiente", "fecha_factura": "2026-11-12"}],
        "excluidas": [{"factura_uuid": "uuid-excluida", "fecha": "2026-11-05"}],
    }
    comparables_libro = cierre_mes._facturas_libro_comparables(libro_mixto)
    revisar(
        comparables_libro == {"uuid-venta", "uuid-pue"},
        "A3: del Libro solo cuentan las facturas del mes (momento factura); los pagos PPD de otros meses o del mismo mes no son discrepancia",
    )
    filas_cont = [
        {"uuid_cfdi": "uuid-venta", "tipo": "I", "rfc_emisor": "E", "rfc_receptor": "R", "metodo_pago": "PUE", "estatus_sat": "vigente"},
        {"uuid_cfdi": "uuid-venta-ppd", "tipo": "I", "rfc_emisor": "R", "rfc_receptor": "C", "metodo_pago": "PPD", "estatus_sat": "vigente"},
        {"uuid_cfdi": "uuid-pue", "tipo": "I", "rfc_emisor": "P", "rfc_receptor": "R", "metodo_pago": "PUE", "estatus_sat": "vigente"},
        {"uuid_cfdi": "uuid-ppd-recibida", "tipo": "I", "rfc_emisor": "P", "rfc_receptor": "R", "metodo_pago": "PPD", "estatus_sat": "vigente"},
        {"uuid_cfdi": "uuid-nota-recibida", "tipo": "E", "rfc_emisor": "P", "rfc_receptor": "R", "metodo_pago": "PPD", "estatus_sat": "vigente"},
        {"uuid_cfdi": "uuid-cancelada", "tipo": "I", "rfc_emisor": "E", "rfc_receptor": "R", "metodo_pago": "PUE", "estatus_sat": "cancelada"},
        {"uuid_cfdi": "uuid-ajena", "tipo": "I", "rfc_emisor": "X", "rfc_receptor": "Y", "metodo_pago": "PUE", "estatus_sat": "vigente"},
    ]
    comparables_cont = cierre_mes._facturas_contables_comparables("R", filas_cont)
    revisar(
        comparables_cont == {"uuid-venta", "uuid-venta-ppd", "uuid-pue", "uuid-nota-recibida"},
        "A3: de Contabilidad cuentan emitidas y recibidas PUE o notas de crédito; no las recibidas PPD ni canceladas ni ajenas",
    )

    print("B2: importes por factura y canceladas entre Libro y Contabilidad")

    class _CursorFacturasFalso:
        def __init__(self, *, fila=None, filas=None):
            self._fila = fila
            self._filas = filas or []

        def fetchone(self):
            return self._fila

        def fetchall(self):
            return self._filas

    class _ConexionFacturasFalsa:
        def __init__(self, filas):
            self._filas = filas

        def execute(self, sql, params=None):
            if "FROM tenants" in sql:
                return _CursorFacturasFalso(fila={"rfc": "R"})
            if "FROM facturas" in sql:
                return _CursorFacturasFalso(filas=self._filas)
            raise AssertionError(f"Consulta inesperada en la prueba: {sql}")

    def factura_cont(uuid, *, tipo="I", emisor="P", receptor="R", metodo="PUE",
                     subtotal="1000.00", descuento="0.00", iva="160.00", estatus="vigente"):
        return {
            "uuid_cfdi": uuid, "tipo": tipo, "rfc_emisor": emisor, "rfc_receptor": receptor,
            "metodo_pago": metodo, "estatus_sat": estatus,
            "subtotal": Decimal(subtotal), "descuento": Decimal(descuento),
            "iva_trasladado": Decimal(iva),
        }

    def fila_libro(uuid, *, base="1000.00", iva="160.00", momento="factura"):
        return {"factura_uuid": uuid, "base": base, "iva": iva, "momento": momento}

    def libro_con(causado=None, acreditable=None, no_acreditable=None, excluidas=None):
        return {
            "causado": {"filas": list(causado or [])},
            "acreditable": {"filas": list(acreditable or [])},
            "no_acreditable": {"filas": list(no_acreditable or [])},
            "excluidas": list(excluidas or []),
        }

    def conflicto_b2(filas, libro):
        try:
            cierre_mes._comparar_facturas_libro(
                _ConexionFacturasFalsa(filas), "tenant-1", 2026, 11, libro
            )
        except cierre_mes.ConflictoCierre as error:
            return error
        return None

    libro_ok = libro_con(
        acreditable=[
            fila_libro("uuid-pue", base="1000.00", iva="160.00"),
            fila_libro("uuid-exenta", base="800.00", iva="0.00"),
            fila_libro("uuid-nota", base="-500.00", iva="-80.00"),
            fila_libro("uuid-ppd-viejo", base="500.00", iva="80.00", momento="pago"),
        ],
        excluidas=[
            {"factura_uuid": "uuid-usd", "motivo": "moneda extranjera (USD); el libro solo procesa MXN"},
        ],
    )
    filas_ok = [
        factura_cont("uuid-pue"),
        factura_cont("uuid-exenta", subtotal="800.00", iva="0.00"),
        factura_cont("uuid-nota", tipo="E", subtotal="500.00", iva="80.00"),
        factura_cont("uuid-usd", subtotal="100.00", iva="16.00"),
        factura_cont("uuid-nomina", tipo="N", subtotal="900.00", iva="0.00"),
        factura_cont("uuid-rep", tipo="P", subtotal="1000.00", iva="160.00"),
        factura_cont("uuid-ppd-mes", metodo="PPD", subtotal="300.00", iva="48.00"),
    ]
    revisar(
        conflicto_b2(filas_ok, libro_ok) is None,
        "B2: USD excluida, nómina (N), REP (P), exenta, nota de crédito y PPD de otro mes pagada en este no marcan discrepancia",
    )

    libro_importe = libro_con(acreditable=[fila_libro("uuid-mal", base="999.00", iva="159.84")])
    filas_importe = [factura_cont("uuid-mal", subtotal="700.00", iva="112.00")]
    error_importe = conflicto_b2(filas_importe, libro_importe)
    revisar(
        error_importe is not None and error_importe.codigo == "libro_desactualizado"
        and "uuid-mal" in error_importe.detalles.get("importes_distintos", [])
        and "uuid-mal" in str(error_importe),
        "B2a: el mismo UUID con subtotal/IVA distinto en Libro y Contabilidad da 409 libro_desactualizado con su UUID",
    )
    libro_iva = libro_con(acreditable=[fila_libro("uuid-iva", base="1000.00", iva="160.00")])
    filas_iva = [factura_cont("uuid-iva", subtotal="1000.00", iva="112.00")]
    error_iva = conflicto_b2(filas_iva, libro_iva)
    revisar(
        error_iva is not None and error_iva.codigo == "libro_desactualizado"
        and "uuid-iva" in error_iva.detalles.get("importes_distintos", []),
        "B2a: el mismo UUID con IVA distinto en Libro y Contabilidad da 409 libro_desactualizado",
    )
    libro_desc = libro_con(acreditable=[fila_libro("uuid-desc", base="700.00", iva="112.00")])
    filas_desc = [factura_cont("uuid-desc", subtotal="1000.00", descuento="300.00", iva="112.00")]
    revisar(
        conflicto_b2(filas_desc, libro_desc) is None,
        "B2a: la base de Contabilidad compara subtotal menos descuento contra la base del Libro",
    )

    libro_cancelada = libro_con(
        acreditable=[fila_libro("uuid-otra")],
        excluidas=[{
            "factura_uuid": "uuid-cancel",
            "fecha": "2026-11-05",
            "tipo": "I",
            "moneda": "MXN",
            "motivo": "factura cancelada ante el SAT",
        }],
    )
    filas_cancelada = [
        factura_cont("uuid-otra"),
        factura_cont("uuid-cancel", subtotal="400.00", iva="64.00"),
    ]
    error_cancelada = conflicto_b2(filas_cancelada, libro_cancelada)
    revisar(
        error_cancelada is not None and error_cancelada.codigo == "libro_desactualizado"
        and "uuid-cancel" in error_cancelada.detalles.get("faltan_en_libro", []),
        "B2b: una factura cancelada en Auditoría pero vigente en Contabilidad da 409 libro_desactualizado con su UUID",
    )
    libro_vigente = libro_con(acreditable=[fila_libro("uuid-cancel-cont")])
    filas_cancelada_cont = [factura_cont("uuid-cancel-cont", estatus="cancelada")]
    error_viceversa = conflicto_b2(filas_cancelada_cont, libro_vigente)
    revisar(
        error_viceversa is not None and error_viceversa.codigo == "libro_desactualizado"
        and "uuid-cancel-cont" in error_viceversa.detalles.get("faltan_en_contabilidad", []),
        "B2b: una factura vigente en el Libro y cancelada en Contabilidad da 409 libro_desactualizado con su UUID",
    )
    libro_ambas_cancel = libro_con(
        acreditable=[fila_libro("uuid-otra")],
        excluidas=[{"factura_uuid": "uuid-cancel", "motivo": "factura cancelada ante el SAT"}],
    )
    filas_ambas_cancel = [
        factura_cont("uuid-otra"),
        factura_cont("uuid-cancel", estatus="cancelada", subtotal="400.00", iva="64.00"),
    ]
    revisar(
        conflicto_b2(filas_ambas_cancel, libro_ambas_cancel) is None,
        "B2b: una factura cancelada en ambos lados no marca discrepancia",
    )

    print("A5 y P2: hash de la foto y cierre sin IVA con Libro vigente")

    class _CursorFalso:
        def __init__(self, fila):
            self._fila = fila

        def fetchone(self):
            return self._fila

    class _ConexionFalsa:
        def __init__(self, fila):
            self._fila = fila

        def execute(self, *_args, **_kwargs):
            return _CursorFalso(self._fila)

    foto_falsa = {"periodo": {"anio": 2026, "mes": 11}, "resultado": "-1000.00"}
    fila_cierre = {
        "id": "00000000-0000-0000-0000-000000000001",
        "periodo_anio": 2026,
        "periodo_mes": 11,
        "version": 1,
        "hash": "0" * 64,
        "iva_incluido": True,
        "motivo_sin_iva": None,
        "usuario_id": None,
        "usuario_email": "fiscal@empresa.mx",
        "usuario_nombre": "Fiscal",
        "cerrado_en": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "foto": json.dumps(foto_falsa),
    }
    rechazada = False
    try:
        cierre_mes.foto_activa(_ConexionFalsa(fila_cierre), "tenant-1", 2026, 11)
    except cierre_mes.ConflictoCierre:
        rechazada = True
    revisar(rechazada, "A5: foto_activa no sirve una foto cuyo hash no verifica")
    fila_cierre_buena = {**fila_cierre, "hash": cierre_mes.hash_foto(foto_falsa)}
    activo = cierre_mes.foto_activa(_ConexionFalsa(fila_cierre_buena), "tenant-1", 2026, 11)
    revisar(activo["foto"] == foto_falsa, "A5: foto_activa sí sirve la foto cuando el hash verifica")

    libro_vigente = {
        "periodo": {"anio": 2026, "mes": 11},
        "procedencia": {"estado_datos": "al_dia", "hash_comparado": True, "servido_desde": "auditoria"},
    }
    codigo_sin_iva = ""
    try:
        cierre_mes.cerrar_periodo(None, "tenant-1", "usuario-1", 2026, 11, libro_iva=libro_vigente, sin_iva=True)
    except cierre_mes.ConflictoCierre as error:
        codigo_sin_iva = error.codigo
    revisar(
        codigo_sin_iva == "iva_disponible",
        "P2: cerrar con sin_iva=True cuando el Libro vigente está disponible se rechaza y no omite el IVA en silencio",
    )
    codigo_sin_libro = ""
    try:
        cierre_mes.cerrar_periodo(None, "tenant-1", "usuario-1", 2026, 11, libro_iva=None, sin_iva=False)
    except cierre_mes.ConflictoCierre as error:
        codigo_sin_libro = error.codigo
    revisar(
        codigo_sin_libro == "iva_no_vigente",
        "P2: cerrar con IVA sin un Libro vigente se rechaza como conflicto",
    )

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
