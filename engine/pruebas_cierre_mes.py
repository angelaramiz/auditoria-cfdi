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

    print("D1: autofacturas y notas de crédito propias comparadas por lado")

    libro_emitida = libro_con(
        causado=[fila_libro("uuid-emitida", base="100.00", iva="16.00")],
    )
    filas_emitida = [
        factura_cont("uuid-emitida", emisor="R", receptor="C", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_emitida, libro_emitida) is None,
        "D1: una factura emitida normal (solo causado) sigue cerrando sin bloqueo",
    )

    libro_auto_pue = libro_con(
        causado=[fila_libro("uuid-auto-pue", base="100.00", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-pue", base="100.00", iva="16.00")],
    )
    filas_auto_pue = [
        factura_cont("uuid-auto-pue", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_auto_pue, libro_auto_pue) is None,
        "D1: una autofactura PUE (empresa emisora y receptora) cierra sin falso bloqueo",
    )

    libro_auto_ppd = libro_con(
        causado=[fila_libro("uuid-auto-ppd", base="100.00", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-ppd", base="100.00", iva="16.00", momento="pago")],
    )
    filas_auto_ppd = [
        factura_cont("uuid-auto-ppd", emisor="R", receptor="R", metodo="PPD", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_auto_ppd, libro_auto_ppd) is None,
        "D1: una autofactura PPD cierra sin falso bloqueo; la recibida no se espera hasta el pago",
    )

    libro_nc_propia = libro_con(
        causado=[fila_libro("uuid-nc-propia", base="-100.00", iva="-16.00")],
        acreditable=[fila_libro("uuid-nc-propia", base="-100.00", iva="-16.00")],
    )
    filas_nc_propia = [
        factura_cont("uuid-nc-propia", tipo="E", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_nc_propia, libro_nc_propia) is None,
        "D1: una nota de crédito propia (tipo E emitida y recibida) cierra sin falso bloqueo",
    )

    libro_auto_split = libro_con(
        causado=[fila_libro("uuid-auto-split", base="100.00", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-split", base="60.00", iva="9.60")],
        no_acreditable=[fila_libro("uuid-auto-split", base="40.00", iva="6.40")],
    )
    filas_auto_split = [
        factura_cont("uuid-auto-split", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_auto_split, libro_auto_split) is None,
        "D1: la recibida suma acreditable y no_acreditable contra la fila de Contabilidad",
    )

    libro_auto_emitida = libro_con(
        causado=[fila_libro("uuid-auto-emitida", base="100.01", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-emitida", base="100.00", iva="16.00")],
    )
    filas_auto_emitida = [
        factura_cont("uuid-auto-emitida", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    error_auto_emitida = conflicto_b2(filas_auto_emitida, libro_auto_emitida)
    revisar(
        error_auto_emitida is not None
        and error_auto_emitida.codigo == "libro_desactualizado"
        and "uuid-auto-emitida" in error_auto_emitida.detalles.get("importes_distintos", [])
        and "uuid-auto-emitida" in str(error_auto_emitida),
        "D1: autofactura con diferencia de 0.01 en el lado emitida da 409 con su UUID",
    )

    libro_auto_recibida = libro_con(
        causado=[fila_libro("uuid-auto-recibida", base="100.00", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-recibida", base="100.00", iva="15.99")],
    )
    filas_auto_recibida = [
        factura_cont("uuid-auto-recibida", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    error_auto_recibida = conflicto_b2(filas_auto_recibida, libro_auto_recibida)
    revisar(
        error_auto_recibida is not None
        and error_auto_recibida.codigo == "libro_desactualizado"
        and "uuid-auto-recibida" in error_auto_recibida.detalles.get("importes_distintos", [])
        and "uuid-auto-recibida" in str(error_auto_recibida),
        "D1: autofactura con diferencia de 0.01 en el lado recibida da 409 con su UUID",
    )

    libro_sin_causado = libro_con(
        acreditable=[fila_libro("uuid-sin-causado", base="100.00", iva="16.00")],
    )
    filas_sin_causado = [
        factura_cont("uuid-sin-causado", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    error_sin_causado = conflicto_b2(filas_sin_causado, libro_sin_causado)
    revisar(
        error_sin_causado is not None
        and error_sin_causado.codigo == "libro_desactualizado"
        and "uuid-sin-causado" in error_sin_causado.detalles.get("faltan_en_libro", [])
        and "uuid-sin-causado" in str(error_sin_causado),
        "D1: una autofactura ausente en causado da 409 con su UUID en faltan_en_libro",
    )

    libro_sin_acreditable = libro_con(
        causado=[fila_libro("uuid-sin-acreditable", base="100.00", iva="16.00")],
    )
    filas_sin_acreditable = [
        factura_cont("uuid-sin-acreditable", emisor="R", receptor="R", subtotal="100.00", iva="16.00"),
    ]
    error_sin_acreditable = conflicto_b2(filas_sin_acreditable, libro_sin_acreditable)
    revisar(
        error_sin_acreditable is not None
        and error_sin_acreditable.codigo == "libro_desactualizado"
        and "uuid-sin-acreditable" in error_sin_acreditable.detalles.get("faltan_en_libro", [])
        and "uuid-sin-acreditable" in str(error_sin_acreditable),
        "D1: una autofactura ausente en acreditable da 409 con su UUID en faltan_en_libro",
    )

    libro_auto_vigente = libro_con(
        causado=[fila_libro("uuid-auto-cancel", base="100.00", iva="16.00")],
        acreditable=[fila_libro("uuid-auto-cancel", base="100.00", iva="16.00")],
    )
    filas_auto_cancelada = [
        factura_cont(
            "uuid-auto-cancel", emisor="R", receptor="R",
            subtotal="100.00", iva="16.00", estatus="cancelada",
        ),
    ]
    error_auto_cancelada = conflicto_b2(filas_auto_cancelada, libro_auto_vigente)
    revisar(
        error_auto_cancelada is not None
        and error_auto_cancelada.codigo == "libro_desactualizado"
        and "uuid-auto-cancel" in error_auto_cancelada.detalles.get("faltan_en_contabilidad", [])
        and "uuid-auto-cancel" in str(error_auto_cancelada),
        "D1: autofactura vigente en el Libro y cancelada en Contabilidad da 409 con su UUID",
    )

    print("D2: moneda extranjera vigente en un lado y cancelada en el otro")

    libro_usd_cancel_cont = libro_con(
        acreditable=[fila_libro("uuid-otra", base="100.00", iva="16.00")],
        excluidas=[{
            "factura_uuid": "uuid-usd-cancel-cont",
            "fecha": "2026-11-06",
            "tipo": "I",
            "moneda": "USD",
            "motivo": "moneda extranjera (USD); el libro solo procesa MXN",
        }],
    )
    filas_usd_cancel_cont = [
        factura_cont("uuid-otra", subtotal="100.00", iva="16.00"),
        factura_cont("uuid-usd-cancel-cont", estatus="cancelada", subtotal="100.00", iva="16.00"),
    ]
    error_d2_usd_cancel_cont = conflicto_b2(filas_usd_cancel_cont, libro_usd_cancel_cont)
    revisar(
        error_d2_usd_cancel_cont is not None
        and error_d2_usd_cancel_cont.codigo == "libro_desactualizado"
        and "uuid-usd-cancel-cont" in error_d2_usd_cancel_cont.detalles.get("faltan_en_contabilidad", [])
        and "uuid-usd-cancel-cont" in str(error_d2_usd_cancel_cont),
        "D2: USD vigente en Auditoría y cancelada en Contabilidad da 409 con su UUID en faltan_en_contabilidad",
    )

    libro_usd_vigente = libro_con(
        acreditable=[fila_libro("uuid-otra", base="100.00", iva="16.00")],
        excluidas=[{
            "factura_uuid": "uuid-usd-vigente",
            "fecha": "2026-11-06",
            "tipo": "I",
            "moneda": "USD",
            "motivo": "moneda extranjera (USD); el libro solo procesa MXN",
        }],
    )
    filas_usd_vigente = [
        factura_cont("uuid-otra", subtotal="100.00", iva="16.00"),
        factura_cont("uuid-usd-vigente", subtotal="100.00", iva="16.00"),
    ]
    revisar(
        conflicto_b2(filas_usd_vigente, libro_usd_vigente) is None,
        "D2: USD vigente en ambos lados sigue sin marcar discrepancia",
    )

    libro_usd_ppd = libro_con(
        acreditable=[fila_libro("uuid-otra", base="100.00", iva="16.00")],
        excluidas=[{
            "factura_uuid": "uuid-usd-ppd",
            "fecha": "2026-11-06",
            "tipo": "I",
            "moneda": "USD",
            "motivo": "moneda extranjera (USD); el libro solo procesa MXN",
        }],
    )
    filas_usd_ppd = [
        factura_cont("uuid-otra", subtotal="100.00", iva="16.00"),
        factura_cont(
            "uuid-usd-ppd", emisor="P", receptor="R", metodo="PPD",
            subtotal="100.00", iva="16.00",
        ),
    ]
    revisar(
        conflicto_b2(filas_usd_ppd, libro_usd_ppd) is None,
        "D2: USD recibida PPD vigente en Contabilidad y excluida en el Libro no marca discrepancia",
    )

    libro_usd_cancel_aud = libro_con(
        acreditable=[fila_libro("uuid-otra", base="100.00", iva="16.00")],
        excluidas=[{
            "factura_uuid": "uuid-usd-cancel-aud",
            "fecha": "2026-11-06",
            "tipo": "I",
            "moneda": "USD",
            "motivo": "factura cancelada ante el SAT",
        }],
    )
    filas_usd_cancel_aud = [
        factura_cont("uuid-otra", subtotal="100.00", iva="16.00"),
        factura_cont("uuid-usd-cancel-aud", subtotal="100.00", iva="16.00"),
    ]
    error_d2_usd_cancel_aud = conflicto_b2(filas_usd_cancel_aud, libro_usd_cancel_aud)
    revisar(
        error_d2_usd_cancel_aud is not None
        and error_d2_usd_cancel_aud.codigo == "libro_desactualizado"
        and "uuid-usd-cancel-aud" in error_d2_usd_cancel_aud.detalles.get("faltan_en_libro", [])
        and "uuid-usd-cancel-aud" in str(error_d2_usd_cancel_aud),
        "D2: USD cancelada en Auditoría y vigente en Contabilidad da 409 con su UUID en faltan_en_libro",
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
