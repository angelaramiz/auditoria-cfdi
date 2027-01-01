"""Pruebas de los 7 criterios de IVA contestados por el fiscalista.

Cubre los casos 4, 9, 10, 11, 13, 14 y 15 de `c-my23rcqu-1b73` con datos
sintéticos en PostgreSQL local. También prueba los límites pedidos: 0.01 y
0.02, nota sin relación, en otro mes, después del pago y mayor que el saldo,
cobro parcial, sin banco, forma de pago no bancaria y aislamiento entre dos
empresas. No cambia datos de producción.

    python engine/pruebas_iva_criterios.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import uuid
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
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


def probar_unidad() -> None:
    import iva

    print("Unidad: grupos de IVA y tolerancia")
    revisar(
        iva._grupo({"iva_exento": False, "tasa_iva": Decimal("0.0000"), "objeto_imp": "02"}) == ("0%", False),
        "tasa 0 % no exenta va al grupo 0%",
    )
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "02"}) == ("exento", False),
        "exenta con ObjetoImp 02 va al grupo exento",
    )
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "01"}) == ("no_objeto", False),
        "ObjetoImp 01 va al grupo no_objeto",
    )
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "03"}) == ("objeto_imp_03", False),
        "ObjetoImp 03 tiene su propio grupo objeto_imp_03",
    )
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "04"}) == ("objeto_imp_04", False),
        "ObjetoImp 04 tiene su propio grupo objeto_imp_04",
    )
    for grupo in ("objeto_imp_03", "objeto_imp_04"):
        revisar(grupo in iva.GRUPOS_BASE, f"{grupo} está en GRUPOS_BASE")
    revisar(
        iva_huella_base_actualizada(),
        "BASE_FISCAL cambió respecto a 9bd48a6 por el cambio de reglas",
    )


def iva_huella_base_actualizada() -> bool:
    import iva_huella

    return iva_huella.BASE_FISCAL != "9bd48a6"


def probar_unidad_notas_ppd() -> None:
    import iva
    from dinero import CERO, q

    print("Unidad: tolerancia de notas PPD (N5)")
    aplicadas = 0
    for variante in range(40):
        bases = [
            Decimal("100.00") + Decimal("0.01") * i + Decimal("0.03") * variante
            for i in range(41)
        ]
        tasas = [Decimal("0.16") if i < 21 else CERO for i in range(41)]
        base_ppd = q(sum(bases, CERO))
        iva_ppd = q(sum((q(b * t) for b, t in zip(bases, tasas)), CERO))
        total_ppd = q(base_ppd + iva_ppd)
        bases_nota = [q(b * Decimal("0.10")) for b in bases]
        base_nota = q(sum(bases_nota, CERO))
        iva_nota = q(sum((q(b * t) for b, t in zip(bases_nota, tasas)), CERO))
        total_nota = q(base_nota + iva_nota)
        factura = {
            "uuid_cfdi": f"n5-ppd-{variante}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": total_ppd,
            "subtotal": base_ppd,
            "descuento": CERO,
            "iva_trasladado": iva_ppd,
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 10),
        }
        nota = {
            "uuid_cfdi": f"n5-nota-{variante}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": total_nota,
            "subtotal": base_nota,
            "descuento": CERO,
            "iva_trasladado": iva_nota,
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 15),
        }
        pagos = [{
            "fecha_pago": date(2026, 11, 25),
            "uuid_rep": f"n5-rep-{variante}",
            "docto_id": f"n5-docto-{variante}",
            "imp_pagado": q(total_ppd - total_nota),
        }]
        if iva._tolerancia_nota(factura, nota, 41, 41):
            aplicadas += 1
    revisar(
        aplicadas == 40,
        "N5: PPD de 41 conceptos 16/0 con bonificación 10% por renglón aplica 40 de 40 sin aviso",
    )

    def nota_limite(monto: str):
        factura = {
            "uuid_cfdi": f"n5-limite-ppd-{monto}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": Decimal("116.00"),
            "subtotal": Decimal("100.00"),
            "descuento": CERO,
            "iva_trasladado": Decimal("16.00"),
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 10),
        }
        nota = {
            "uuid_cfdi": f"n5-limite-nota-{monto}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": Decimal(monto),
            "subtotal": Decimal(monto),
            "descuento": CERO,
            "iva_trasladado": CERO,
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 15),
        }
        pagos = [{
            "fecha_pago": date(2026, 11, 25),
            "uuid_rep": f"n5-limite-rep-{monto}",
            "docto_id": f"n5-limite-docto-{monto}",
            "imp_pagado": q(Decimal("116.00") - Decimal(monto)),
        }]
        return iva._tolerancia_nota(factura, nota, 1, 1)

    revisar(
        nota_limite("0.06"),
        "N5 límite: nota de 0.06 al 0% contra PPD de 16% con un concepto entra sin aviso",
    )
    revisar(
        not nota_limite("0.07"),
        "N5 límite: nota de 0.07 al 0% contra PPD de 16% con un concepto se rechaza con aviso",
    )

    def nota_limite_100(total: str):
        factura = {
            "uuid_cfdi": f"n5-limite-100-ppd-{total}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": Decimal("116.00"),
            "subtotal": Decimal("100.00"),
            "descuento": CERO,
            "iva_trasladado": Decimal("16.00"),
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 10),
        }
        nota = {
            "uuid_cfdi": f"n5-limite-100-nota-{total}",
            "estatus_sat": "vigente",
            "moneda": "MXN",
            "total": Decimal(total),
            "subtotal": Decimal(total),
            "descuento": CERO,
            "iva_trasladado": CERO,
            "rfc_emisor": "N5A240101AA1",
            "fecha": date(2026, 11, 15),
        }
        pagos = [{
            "fecha_pago": date(2026, 11, 25),
            "uuid_rep": f"n5-limite-100-rep-{total}",
            "docto_id": f"n5-limite-100-docto-{total}",
            "imp_pagado": q(Decimal("116.00") - Decimal(total)),
        }]
        return iva._tolerancia_nota(factura, nota, 1, 100)

    revisar(
        nota_limite_100("3.12"),
        "O7: nota de 0% de 100 renglones por 3.12 contra PPD de 16% entra sin aviso",
    )
    revisar(
        not nota_limite_100("3.13"),
        "O7: nota de 0% de 100 renglones por 3.13 contra PPD de 16% se rechaza con aviso",
    )
    libro_iva_doc = (RAIZ / "docs" / "libro-iva.md").read_text(encoding="utf-8")
    revisar(
        "alrededor de medio centavo de IVA por renglón de la nota, con mínimo un centavo, y se acumula"
        in libro_iva_doc
        and "el efecto máximo de un centavo es por nota" not in libro_iva_doc,
        "O7: docs/libro-iva.md describe el límite por renglón acumulable y no el viejo límite por nota",
    )


# --- Helpers de datos sintéticos -------------------------------------------


def _nuevo_id() -> str:
    return str(uuid.uuid4())


def _crear_empresa(con, rfc: str, nombre: str = "Empresa sintética") -> str:
    tenant_id = _nuevo_id()
    con.execute("INSERT INTO tenants (id, nombre, rfc) VALUES (%s, %s, %s)", (tenant_id, nombre, rfc))
    return tenant_id


def _insertar_conceptos(con, tenant_id: str, factura_id: str, conceptos: list[dict]) -> None:
    for c in conceptos:
        con.execute(
            """
            INSERT INTO conceptos (
                tenant_id, factura_id, clave_prod_serv, clave_unidad, objeto_imp,
                descripcion, cantidad, valor_unitario, descuento, tasa_iva,
                iva_exento, tasa_ieps, importe
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tenant_id, factura_id,
                c.get("clave_prod_serv", "81111500"),
                c.get("clave_unidad", "E48"),
                c.get("objeto_imp", "02"),
                c.get("descripcion", "Concepto sintético"),
                str(c.get("cantidad", "1")),
                str(c.get("valor_unitario", c["importe"])),
                str(c.get("descuento", "0.00")),
                str(c.get("tasa_iva", "0.1600")),
                bool(c.get("iva_exento", False)),
                str(c.get("tasa_ieps", "0.0000")),
                str(c["importe"]),
            ),
        )


def _insertar_factura(
    con,
    tenant_id: str,
    *,
    rol: str,
    rfc_empresa: str,
    rfc_contraparte: str,
    fecha: date,
    subtotal: str,
    iva: str,
    total: str,
    tipo: str = "I",
    metodo: str = "PUE",
    forma: str = "03",
    descuento: str = "0.00",
    uuid_relacionado: str | None = None,
    conceptos: list[dict] | None = None,
    moneda: str = "MXN",
    descripcion: str = "Factura sintética",
) -> tuple[str, str]:
    factura_id = _nuevo_id()
    uuid_cfdi = _nuevo_id()
    if rol == "emitida":
        emisor, receptor = rfc_empresa, rfc_contraparte
        nombre_emisor, nombre_receptor = "Empresa", "Contraparte"
    else:
        emisor, receptor = rfc_contraparte, rfc_empresa
        nombre_emisor, nombre_receptor = "Contraparte", "Empresa"
    con.execute(
        """
        INSERT INTO facturas (
            id, tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor,
            rfc_receptor, nombre_receptor, fecha, moneda, tipo_cambio,
            metodo_pago, forma_pago, subtotal, descuento, total,
            iva_trasladado, estatus_sat, uuid_relacionado
        ) VALUES (
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, 1,
            %s, %s, %s, %s, %s,
            %s, 'vigente', %s
        )
        """,
        (
            factura_id, tenant_id, uuid_cfdi, tipo, emisor, nombre_emisor,
            receptor, nombre_receptor, fecha, moneda,
            metodo, forma, subtotal, descuento, total, iva, uuid_relacionado,
        ),
    )
    if conceptos is not None:
        _insertar_conceptos(con, tenant_id, factura_id, conceptos)
    else:
        _insertar_conceptos(
            con, tenant_id, factura_id,
            [{
                "descripcion": descripcion,
                "importe": subtotal,
                "tasa_iva": "0.1600",
                "iva_exento": tipo == "E" and Decimal(iva) == 0,
            }],
        )
    return factura_id, uuid_cfdi


def _insertar_pago(
    con,
    tenant_id: str,
    *,
    uuid_factura: str,
    fecha_pago: date,
    imp_pagado: str,
    rfc_emisor: str,
    rfc_receptor: str,
    monto_total: str,
    num_parcialidad: int = 1,
    saldo_anterior: str | None = None,
    saldo_insoluto: str = "0.00",
) -> str:
    complemento_id = _nuevo_id()
    uuid_rep = _nuevo_id()
    con.execute(
        """
        INSERT INTO complementos_pago (
            id, tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago,
            forma_pago, moneda, tipo_cambio, monto_total
        ) VALUES (%s, %s, %s, %s, %s, %s, '03', 'MXN', 1, %s)
        """,
        (complemento_id, tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago, monto_total),
    )
    con.execute(
        """
        INSERT INTO doctos_pago (
            tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia,
            num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto
        ) VALUES (%s, %s, %s, 'MXN', 1, %s, %s, %s, %s)
        """,
        (
            tenant_id, complemento_id, uuid_factura, num_parcialidad,
            imp_pagado, saldo_anterior or imp_pagado, saldo_insoluto,
        ),
    )
    return uuid_rep


def _insertar_movimiento(
    con,
    tenant_id: str,
    *,
    fecha: date,
    importe: str,
    tipo: str,
    factura_id: str | None = None,
    importe_objetivo: str | None = None,
    diferencia: str = "0.00",
    extracto_desde: date | None = None,
    extracto_hasta: date | None = None,
) -> str:
    cuenta_id = _nuevo_id()
    extracto_id = _nuevo_id()
    movimiento_id = _nuevo_id()
    con.execute(
        "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', %s)",
        (cuenta_id, tenant_id, _nuevo_id().replace("-", "")[:12]),
    )
    con.execute(
        "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
        "VALUES (%s, %s, %s, 'prueba.csv', %s, %s, %s)",
        (extracto_id, tenant_id, cuenta_id, uuid.uuid4().hex + uuid.uuid4().hex,
         extracto_desde or fecha, extracto_hasta or fecha),
    )
    con.execute(
        "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, descripcion, referencia, huella) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'MXN', 'MOVIMIENTO PRUEBA', 'REF', %s)",
        (movimiento_id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe,
         uuid.uuid4().hex + uuid.uuid4().hex),
    )
    if factura_id is not None:
        con.execute(
            "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia) "
            "VALUES (%s, %s, 'factura', %s, 'manual', %s, %s)",
            (tenant_id, movimiento_id, factura_id, importe_objetivo or importe, diferencia),
        )
    return movimiento_id


def _libro(con, tenant_id: str, anio: int, mes: int) -> dict:
    import iva

    return iva.libro_iva(con, tenant_id, anio, mes)


def _limpiar(con, rfc: str) -> None:
    con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de criterios de IVA.")
        FALLOS.append("sin base de datos")
        return
    import psycopg
    from psycopg.rows import dict_row

    # Asegura que las migraciones locales estén aplicadas, como el resto de pruebas.
    import subprocess

    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)

    rfc_prov = "PRO240101AA1"
    rfc_cli = "CLI240101AA1"

    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.autocommit = True

        # ---------------------------------------------------------------- Caso 4
        print("Caso 4: nota de crédito recibida antes de pagar una PPD en el mismo mes")
        rfc = "C4A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            ppd_id, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99",
                conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(
                con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                monto_total="4640.00", saldo_anterior="4640.00",
            )
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "640.00" and libro["acreditable"]["total_base"] == "4000.00",
                    "Caso 4: noviembre acredita IVA neto 640.00 y base 4,000.00")
            revisar(libro["pendiente_ppd_iva"] == "0.00" and libro["pendiente_ppd"] == [],
                    "Caso 4: el pendiente PPD queda en 0.00")
            revisar(not any(f["tipo"] == "E" for f in libro["acreditable"]["filas"]),
                    "Caso 4: la nota aplicada al saldo no se resta otra vez como fila negativa")
            revisar(libro["cuadre"]["cuadra"] is True, "Caso 4: el cuadre sigue en cero")
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1 and libro["notas_ppd_aplicadas"][0]["uuid_relacionado"] == ppd_uuid,
                    "Caso 4: la nota aplicada queda visible en notas_ppd_aplicadas")
        finally:
            _limpiar(con, rfc)

        # Límite: nota sin relación -> comportamiento actual sin cambios.
        rfc = "C4B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=None,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4640.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "480.00" and libro["pendiente_ppd_iva"] == "160.00",
                    "límite nota sin relación: se conserva el cálculo actual (480.00 y pendiente 160.00)")
            revisar(libro.get("notas_ppd_aplicadas", []) == [], "límite nota sin relación: no se aplica al saldo")
        finally:
            _limpiar(con, rfc)

        # Límite: nota en otro mes que el pago.
        rfc = "C4C240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 12, 10),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="6400.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_ppd_iva"] == "640.00",
                    "Caso 5: noviembre no acredita y deja pendiente 640.00 tras la nota")
            revisar(dic["acreditable"]["total_iva"] == "640.00" and dic["pendiente_ppd_iva"] == "0.00",
                    "Caso 5: diciembre acredita 640.00 al pagar y deja pendiente 0.00")
            revisar(len(nov.get("notas_ppd_aplicadas", [])) == 1
                    and nov["notas_ppd_aplicadas"][0]["uuid_relacionado"] == ppd_uuid,
                    "Caso 5: la nota reduce el saldo pendiente desde su mes")
        finally:
            _limpiar(con, rfc)

        # Límite: nota después del pago.
        rfc = "C4D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 26), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4640.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "640.00" and libro["pendiente_ppd_iva"] == "0.00",
                    "nota después del pago parcial: queda IVA 640.00 y pendiente 0.00 porque reduce el saldo")
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1, "nota después del pago parcial: se aplica al saldo insoluto")
        finally:
            _limpiar(con, rfc)

        # Límite: nota mayor que el saldo.
        rfc = "C4E240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="6000.00", iva="960.00",
                total="6960.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "6000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="5800.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="5800.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "-160.00",
                    "límite nota mayor que el saldo: se conserva el cálculo actual (-160.00)")
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["exceso"] == "1160.00",
                    "nota mayor que el saldo: absorbe el saldo y el excedente queda visible")
        finally:
            _limpiar(con, rfc)

        # ------------------------------------------------ Regresiones H1-H3 (dictamen)
        print("Regresiones H1-H3 del dictamen: notas PPD, emisor y tasas mezcladas")

        # H1a: nota 1160 + pago 5800 sobre PPD 5800; el acumulado no pasa de 640.
        rfc = "H1A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="5800.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="5800.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "640.00"
                    and nov["acreditable"]["total_base"] == "4000.00"
                    and nov["pendiente_ppd_iva"] == "0.00",
                    "H1a: nota 1160 + pago 5800 limita noviembre a IVA 640.00, base 4,000.00 y pendiente 0.00")
            revisar(dic["acreditable"]["total_iva"] == "0.00",
                    "H1a: diciembre no vuelve a acreditar el exceso del pago")
            revisar(any(a.get("tipo") == "ppd_pago_excede_total"
                        and a.get("factura_uuid") == ppd_uuid for a in nov["avisos"]),
                    "H1a: queda un aviso visible de que pagos más notas exceden el total")
            revisar(not any(a.get("tipo") == "nota_ppd_no_aplicada" and a.get("factura_uuid") == nota_uuid
                            for a in nov["avisos"]),
                    "H1a: la nota válida sí se aplica al saldo")
        finally:
            _limpiar(con, rfc)

        # H1b: pagos 4640 en noviembre + 1160 en diciembre, nota 1160; acumulado 640.
        rfc = "H1B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4640.00", num_parcialidad=1)
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 12, 10),
                           imp_pagado="1160.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="1160.00", num_parcialidad=2, saldo_insoluto="0.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            revisar(nov["acreditable"]["total_iva"] == "640.00" and nov["pendiente_ppd_iva"] == "0.00",
                    "H1b: noviembre acredita 640.00 y no deja pendiente")
            revisar(dic["acreditable"]["total_iva"] == "0.00"
                    and any(a.get("tipo") == "ppd_pago_excede_total"
                            and a.get("factura_uuid") == ppd_uuid for a in dic["avisos"]),
                    "H1b: el pago de diciembre no acredita otra vez y avisa el exceso acumulado")
        finally:
            _limpiar(con, rfc)

        # H2: nota de otro RFC emisor no se aplica (480/160) y avisa.
        rfc = "H2A240101AA1"
        rfc_otro = "OTR240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_otro,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4640.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "480.00"
                    and libro["acreditable"]["total_base"] == "3000.00"
                    and libro["pendiente_ppd_iva"] == "160.00",
                    "H2: nota de otro emisor no se aplica; queda IVA 480.00 y pendiente 160.00")
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "H2: la nota de otro emisor no entra a notas_ppd_aplicadas")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("uuid_relacionado") == ppd_uuid
                        and a.get("motivo_no_aplicacion") == "emisor_distinto"
                        for a in libro["avisos"]),
                    "H2: aviso visible de que la nota no se aplica por ser de otro emisor")
        finally:
            _limpiar(con, rfc)

        # O1: UUID relacionado en mayúsculas enlaza con la PPD en minúsculas.
        rfc = "H2B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="5000.00", iva="800.00", total="5800.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "5000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid.upper(),
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4640.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4640.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "640.00"
                    and libro["pendiente_ppd_iva"] == "0.00"
                    and len(libro.get("notas_ppd_aplicadas", [])) == 1,
                    "O1: el UUID relacionado en mayúsculas enlaza con la PPD y acredita 640.00")
        finally:
            _limpiar(con, rfc)

        # H3a: tasas 16% + 0%, nota anula 16%, pago 1000 restantes.
        rfc = "H3A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="2000.00", iva="160.00", total="2160.00",
                metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.1600"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="1000.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="1000.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "H3a: la nota con proporción de IVA distinta no se aplica al saldo")
            revisar(libro["acreditable"]["total_iva"] == "-85.93"
                    and libro["acreditable"]["total_base"] == "-74.07"
                    and libro["pendiente_ppd_iva"] == "85.93",
                    "H3a: el libro muestra IVA neto -85.93 y pendiente 85.93 sin ocultar el negativo")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "H3a: aviso visible por proporción de IVA distinta entre nota y PPD")
        finally:
            _limpiar(con, rfc)

        # H3b: tasas 16% + 0%, nota anula 0%, pago 1160.
        rfc = "H3B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="2000.00", iva="160.00", total="2160.00",
                metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.1600"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="0.00",
                total="1000.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="1160.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="1160.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "H3b: la nota con proporción de IVA distinta no se aplica al saldo")
            revisar(libro["acreditable"]["total_iva"] == "85.93"
                    and libro["acreditable"]["total_base"] == "74.07"
                    and libro["pendiente_ppd_iva"] == "74.07",
                    "H3b: la nota queda visible como fila negativa y el pendiente 74.07 sigue visible")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "H3b: aviso visible por proporción de IVA distinta entre nota y PPD")
        finally:
            _limpiar(con, rfc)

        # N1 (dictamen c-my25p4sm-965a): misma tasa con IVA ya redondeado.
        rfc = "N1A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="1234.57", iva="197.53", total="1432.10",
                metodo="PPD", forma="99", conceptos=[{"importe": "1234.57", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="100.00", iva="16.00",
                total="116.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "100.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="1316.10", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="1316.10")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "181.53"
                    and libro["acreditable"]["total_base"] == "1134.57"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N1a: nota de la misma tasa con IVA redondeado se aplica; IVA 181.53 y pendiente 0.00")
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                                for a in libro["avisos"]),
                    "N1a: la nota entra a notas_ppd_aplicadas sin aviso falso")
        finally:
            _limpiar(con, rfc)

        rfc = "N1B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="862.07", iva="137.93", total="1000.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "862.07", "tasa_iva": "0.1600"}],
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="86.21", iva="13.79",
                total="100.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "86.21", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="900.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="900.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro["acreditable"]["total_iva"] == "124.14"
                    and libro["acreditable"]["total_base"] == "775.86"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N1b: nota de la misma tasa con IVA redondeado se aplica; IVA 124.14 y pendiente 0.00")
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                                for a in libro["avisos"]),
                    "N1b: la nota entra a notas_ppd_aplicadas sin aviso falso")
        finally:
            _limpiar(con, rfc)

        # N1c: 60 PPD al 16% con montos no redondos; todas las notas son de la misma tasa.
        rfc = "N1C240101AA1"
        _limpiar(con, rfc)
        try:
            from decimal import ROUND_HALF_UP

            t = _crear_empresa(con, rfc)
            esperado_iva_c = 0
            for i in range(60):
                base_c = 81731 + i * 1013 + (i % 7) * 3
                iva_c = (base_c * 16 + 50) // 100
                total_c = base_c + iva_c
                nota_base_c = base_c // 4 + 3
                nota_iva_c = (nota_base_c * 16 + 50) // 100
                nota_total_c = nota_base_c + nota_iva_c
                pago_c = total_c - nota_total_c
                fmt = lambda centavos: f"{centavos // 100}.{centavos % 100:02d}"
                _, ppd_uuid = _insertar_factura(
                    con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                    fecha=date(2026, 11, 2), subtotal=fmt(base_c), iva=fmt(iva_c),
                    total=fmt(total_c), metodo="PPD", forma="99",
                    conceptos=[{"importe": fmt(base_c), "tasa_iva": "0.1600"}],
                )
                _insertar_factura(
                    con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                    fecha=date(2026, 11, 10), tipo="E", subtotal=fmt(nota_base_c),
                    iva=fmt(nota_iva_c), total=fmt(nota_total_c), metodo="PUE", forma="30",
                    uuid_relacionado=ppd_uuid,
                    conceptos=[{"importe": fmt(nota_base_c), "tasa_iva": "0.1600"}],
                )
                _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 20),
                               imp_pagado=fmt(pago_c), rfc_emisor=rfc_prov, rfc_receptor=rfc,
                               monto_total=fmt(pago_c))
                esperado_iva_c += int(
                    (Decimal(pago_c) * Decimal(iva_c) / Decimal(total_c)).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 60
                    and not any(a.get("tipo") == "nota_ppd_no_aplicada" for a in libro["avisos"]),
                    "N1c: 60 PPD con montos no redondos aplican sus 60 notas de la misma tasa sin aviso falso")
            revisar(libro["acreditable"]["total_iva"] == fmt(esperado_iva_c),
                    f"N1c: el IVA acreditable de los 60 PPD es {fmt(esperado_iva_c)} (sin rechazar notas de la misma tasa)")
        finally:
            _limpiar(con, rfc)

        # N1d: tasas mezcladas (PPD 8% y nota 16%) siguen rechazadas con aviso.
        rfc = "N1D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="1000.00", iva="80.00", total="1080.00",
                metodo="PPD", forma="99", conceptos=[{"importe": "1000.00", "tasa_iva": "0.0800"}],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="500.00", iva="80.00",
                total="580.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "500.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="500.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="500.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "N1d: PPD al 8% con nota al 16% no se aplica al saldo")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "N1d: tasas mezcladas siguen rechazadas con aviso proporcion_iva_distinta")
            revisar(libro["acreditable"]["total_iva"] == "-42.96"
                    and libro["pendiente_ppd_iva"] == "42.96",
                    "N1d: la nota queda como fila negativa y el pendiente 42.96 sigue visible")
        finally:
            _limpiar(con, rfc)

        # N3a (dictamen c-my26s2dv-a41e): PPD de 40 conceptos al 16% con IVA
        # redondeado uno por uno y nota por una parte de ellos.
        rfc = "N3A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="4001.25", iva="640.05", total="4641.30",
                metodo="PPD", forma="99",
                conceptos=(
                    [{"importe": "100.03", "tasa_iva": "0.1600"} for _ in range(35)]
                    + [{"importe": "100.04", "tasa_iva": "0.1600"} for _ in range(5)]
                ),
            )
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.30", iva="160.00",
                total="1160.30", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "100.03", "tasa_iva": "0.1600"} for _ in range(10)],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="3481.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="3481.00")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "1000.30"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "160.00",
                    "N3a: PPD de 40 conceptos al 16% con nota de parte se aplica al saldo")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N3a: la nota de la misma tasa no recibe aviso falso")
            revisar(libro["acreditable"]["total_iva"] == "480.04"
                    and libro["acreditable"]["total_base"] == "3000.96"
                    and libro["pendiente_ppd_iva"] in ("0.00", "0.01"),
                    "N3a: acredita IVA 480.04, base 3000.96 y pendiente 0.01 (salvo un centavo)")
        finally:
            _limpiar(con, rfc)

        # N3b: 40 conceptos al 8% contra nota al 16% sigue rechazada con aviso.
        rfc = "N3B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="4001.20", iva="320.00", total="4321.20",
                metodo="PPD", forma="99",
                conceptos=[{"importe": "100.03", "tasa_iva": "0.0800"} for _ in range(40)],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.30", iva="160.00",
                total="1160.30", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "100.03", "tasa_iva": "0.1600"} for _ in range(10)],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="3160.90", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="3160.90")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "N3b: PPD de 40 conceptos al 8% con nota al 16% no se aplica al saldo")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "N3b: 8% contra 16% con 40 conceptos sigue rechazada con aviso")
        finally:
            _limpiar(con, rfc)

        # O6 (dictamen c-my27gbv4-af03): la tolerancia por número de conceptos
        # no debe dejar entrar sin aviso una nota pequeña de otra tasa.
        rfc = "O6A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="50000.00", iva="8000.00", total="58000.00",
                metodo="PPD", forma="99",
                conceptos=[{"importe": "100.00", "tasa_iva": "0.1600"} for _ in range(500)],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="15.00", iva="0.00",
                total="15.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "15.00", "tasa_iva": "0.0000", "iva_exento": False}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="57985.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="57985.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "O6a: PPD de 500 conceptos al 16% no aplica nota de 15.00 al 0%")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "O6a: aviso visible por proporción de IVA distinta")
            revisar(libro["acreditable"]["total_iva"] == "7997.93"
                    and libro["pendiente_ppd_iva"] == "2.07",
                    "O6a: IVA 7997.93 y pendiente 2.07 (mismo importe con aviso)")
        finally:
            _limpiar(con, rfc)

        rfc = "O6B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="4000.00", iva="640.00", total="4640.00",
                metodo="PPD", forma="99",
                conceptos=[{"importe": "100.00", "tasa_iva": "0.1600"} for _ in range(40)],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1.00", iva="0.00",
                total="1.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1.00", "tasa_iva": "0.0000", "iva_exento": False}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4639.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4639.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "O6b: PPD de 40 conceptos al 16% no aplica nota de 1.00 al 0%")
            revisar(any(a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("factura_uuid") == nota_uuid
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta"
                        for a in libro["avisos"]),
                    "O6b: aviso visible por proporción de IVA distinta")
            revisar(libro["pendiente_ppd_iva"] == "0.14",
                    "O6b: pendiente 0.14 se conserva")
        finally:
            _limpiar(con, rfc)

        rfc = "O6C240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="4000.00", iva="640.00", total="4640.00",
                metodo="PPD", forma="99",
                conceptos=[{"importe": "100.00", "tasa_iva": "0.1600"} for _ in range(40)],
            )
            for indice in range(20):
                _insertar_factura(
                    con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                    fecha=date(2026, 11, 15), tipo="E", subtotal="1.00", iva="0.00",
                    total="1.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                    descripcion=f"Nota 0% {indice + 1}",
                    conceptos=[{"importe": "1.00", "tasa_iva": "0.0000", "iva_exento": False}],
                )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4620.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4620.00")
            libro = _libro(con, t, 2026, 11)
            revisar(libro.get("notas_ppd_aplicadas", []) == [],
                    "O6c: las 20 notas de 1.00 al 0% no se aplican al saldo")
            revisar(sum(1 for a in libro["avisos"]
                        if a.get("tipo") == "nota_ppd_no_aplicada"
                        and a.get("motivo_no_aplicacion") == "proporcion_iva_distinta") == 20,
                    "O6c: las 20 notas dejan aviso visible")
        finally:
            _limpiar(con, rfc)

        # N4 (dictamen c-my281tgw-4217): las notas proporcionales de facturas
        # con renglones sin importe neto o tasas mezcladas siguen aplicando,
        # con tolerancia fija de un centavo; la tolerancia por concepto queda
        # solo para una misma tasa única.
        rfc = "N4A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="10200.00", descuento="200.00",
                iva="1600.00", total="11600.00", metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "10000.00", "tasa_iva": "0.1600"},
                    {"importe": "0.00", "valor_unitario": "200.00", "descuento": "200.00",
                     "tasa_iva": "0.0000", "iva_exento": True, "objeto_imp": "01"},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1000.00", iva="160.00",
                total="1160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="10440.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="10440.00")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "1000.00"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "160.00",
                    "N4a: PPD con muestra de importe neto cero aplica la nota proporcional")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N4a: sin aviso falso de proporción distinta")
            revisar(libro["acreditable"]["total_iva"] == "1440.00"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N4a: IVA 1440.00 y pendiente 0.00")
        finally:
            _limpiar(con, rfc)

        rfc = "N4B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="20000.00", iva="1600.00", total="21600.00",
                metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "10000.00", "tasa_iva": "0.1600"},
                    {"importe": "10000.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="2000.00", iva="160.00",
                total="2160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.1600"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="19440.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="19440.00")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "2000.00"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "160.00",
                    "N4b: bonificación 10% en 16% y 0% aplica la nota proporcional")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N4b: sin aviso falso de proporción distinta")
            revisar(libro["acreditable"]["total_iva"] == "1440.00"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N4b: IVA 1440.00 y pendiente 0.00")
        finally:
            _limpiar(con, rfc)

        rfc = "N4C240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="20000.00", iva="1600.00", total="21600.00",
                metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "10000.00", "tasa_iva": "0.1600"},
                    {"importe": "10000.00", "tasa_iva": "0.0000", "iva_exento": True},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="2000.00", iva="160.00",
                total="2160.00", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.1600"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": True},
                ],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="19440.00", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="19440.00")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "2000.00"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "160.00",
                    "N4c: bonificación 10% en 16% y exento aplica la nota proporcional")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N4c: sin aviso falso de proporción distinta")
            revisar(libro["acreditable"]["total_iva"] == "1440.00"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N4c: IVA 1440.00 y pendiente 0.00")
        finally:
            _limpiar(con, rfc)

        rfc = "N4D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="2000.00", iva="160.00", total="2160.00",
                metodo="PPD", forma="99",
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.1600"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="1980.00", iva="158.40",
                total="2138.40", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=[
                    {"importe": "990.00", "tasa_iva": "0.1600"},
                    {"importe": "990.00", "tasa_iva": "0.0000", "iva_exento": False},
                ],
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="21.60", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="21.60")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "1980.00"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "158.40",
                    "N4d: devolución 99% en 16% y 0% aplica la nota proporcional")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N4d: sin aviso falso de proporción distinta")
            revisar(libro["acreditable"]["total_iva"] == "1.60"
                    and libro["pendiente_ppd_iva"] == "0.00",
                    "N4d: IVA 1.60 y pendiente 0.00")
        finally:
            _limpiar(con, rfc)

        # N5 (dictamen c-my28nhr0-3d77): una sola tolerancia de redondeo para
        # notas proporcionales de PPD con tasas mezcladas.
        rfc = "N5A240101AA1"
        _limpiar(con, rfc)
        try:
            from dinero import q

            t = _crear_empresa(con, rfc)
            bases_ppd = [Decimal("100.00") + Decimal("0.01") * i for i in range(41)]
            tasas_ppd = [Decimal("0.16") if i < 21 else Decimal("0") for i in range(41)]
            conceptos_ppd = [
                {"importe": format(b, "f"), "tasa_iva": format(tasa, "f"),
                 "iva_exento": False}
                for b, tasa in zip(bases_ppd, tasas_ppd)
            ]
            bases_nota = [q(b * Decimal("0.10")) for b in bases_ppd]
            conceptos_nota = [
                {"importe": format(b, "f"), "tasa_iva": format(tasa, "f"),
                 "iva_exento": False}
                for b, tasa in zip(bases_nota, tasas_ppd)
            ]
            _, ppd_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="4108.20", iva="336.33", total="4444.53",
                metodo="PPD", forma="99", conceptos=conceptos_ppd,
            )
            _, nota_uuid = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 15), tipo="E", subtotal="410.84", iva="33.60",
                total="444.44", metodo="PUE", forma="30", uuid_relacionado=ppd_uuid,
                conceptos=conceptos_nota,
            )
            _insertar_pago(con, t, uuid_factura=ppd_uuid, fecha_pago=date(2026, 11, 25),
                           imp_pagado="4000.09", rfc_emisor=rfc_prov, rfc_receptor=rfc,
                           monto_total="4000.09")
            libro = _libro(con, t, 2026, 11)
            revisar(len(libro.get("notas_ppd_aplicadas", [])) == 1
                    and libro["notas_ppd_aplicadas"][0]["base"] == "410.84"
                    and libro["notas_ppd_aplicadas"][0]["iva"] == "33.60",
                    "N5a: PPD de 41 conceptos 16/0 con bonificación 10% por renglón aplica la nota")
            revisar(not any(a.get("tipo") in ("nota_ppd_no_aplicada", "ppd_pago_excede_total")
                            for a in libro["avisos"]),
                    "N5a: sin aviso falso por redondeo de tasas mezcladas")
            revisar(libro["acreditable"]["total_iva"] == "302.70"
                    and libro["pendiente_ppd_iva"] == "0.03",
                    "N5a: IVA 302.70 y pendiente 0.03 (residuo de redondeo)")
        finally:
            _limpiar(con, rfc)

        # ------------------------------------------------------------ Casos 9 y 10
        print("Casos 9 y 10: tolerancia de IVA de 1 centavo")
        rfc = "C9A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, _ = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 12), subtotal="100.00", iva="16.00", total="116.00",
                conceptos=[
                    {"importe": "33.33", "tasa_iva": "0.1600"},
                    {"importe": "33.33", "tasa_iva": "0.1600"},
                    {"importe": "33.34", "tasa_iva": "0.1600"},
                ],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 11, 12), importe="116.00", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="116.00", diferencia="0.00")
            libro = _libro(con, t, 2026, 11)
            ajustes = [f for f in libro["acreditable"]["filas"] if f["origen"] == "ajuste_cabecera"]
            revisar(libro["cuadre"]["cuadra"] is True and libro["cuadre"]["conceptos_no_cuadran"] == [],
                    "Caso 9: 15.99 contra 16.00 se acepta y no queda para revisar")
            revisar(libro["acreditable"]["total_iva"] == "16.00" and libro["acreditable"]["total_base"] == "100.00",
                    "Caso 9: el libro cuadra con el IVA declarado 16.00")
            revisar(len(ajustes) == 1 and ajustes[0]["iva"] == "0.01" and ajustes[0]["revisar"] is False,
                    "Caso 9: el ajuste de 0.01 queda visible y sin marca de revisar")
        finally:
            _limpiar(con, rfc)

        rfc = "C10A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, _ = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 12), subtotal="1000.00", iva="160.01", total="1160.01",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 11, 12), importe="1160.01", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="1160.01", diferencia="0.00")
            libro = _libro(con, t, 2026, 11)
            ajustes = [f for f in libro["acreditable"]["filas"] if f["origen"] == "ajuste_cabecera"]
            revisar(libro["cuadre"]["cuadra"] is True and libro["cuadre"]["conceptos_no_cuadran"] == [],
                    "Caso 10: 160.00 contra 160.01 se acepta y no queda para revisar")
            revisar(libro["acreditable"]["total_iva"] == "160.01" and len(ajustes) == 1
                    and ajustes[0]["iva"] == "0.01" and ajustes[0]["revisar"] is False,
                    "Caso 10: usa el IVA declarado 160.01 con ajuste visible de 0.01 sin revisar")
        finally:
            _limpiar(con, rfc)

        for rfc, iva_decl, total, nombre in (
            ("C9B240101AA1", "160.02", "1160.02", "0.02"),
            ("C9C240101AA1", "159.99", "1159.99", "-0.01"),
        ):
            _limpiar(con, rfc)
            try:
                t = _crear_empresa(con, rfc)
                factura_id, _ = _insertar_factura(
                    con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                    fecha=date(2026, 11, 12), subtotal="1000.00", iva=iva_decl, total=total,
                    conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
                )
                _insertar_movimiento(con, t, fecha=date(2026, 11, 12), importe=total, tipo="cargo",
                                     factura_id=factura_id, importe_objetivo=total, diferencia="0.00")
                libro = _libro(con, t, 2026, 11)
                ajustes = [f for f in libro["acreditable"]["filas"] if f["origen"] == "ajuste_cabecera"]
                if iva_decl == "160.02":
                    revisar(bool(libro["cuadre"]["conceptos_no_cuadran"]) and len(ajustes) == 1
                            and ajustes[0]["revisar"] is True,
                            f"límite {nombre}: 0.02 de diferencia sí se marca para revisar")
                else:
                    revisar(libro["cuadre"]["conceptos_no_cuadran"] == [] and len(ajustes) == 1
                            and ajustes[0]["iva"] == "-0.01" and ajustes[0]["revisar"] is False,
                            f"límite {nombre}: diferencia negativa de 0.01 se acepta")
            finally:
                _limpiar(con, rfc)

        rfc = "C9D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, _ = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 12), subtotal="1000.01", iva="160.00", total="1160.01",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 11, 12), importe="1160.01", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="1160.01", diferencia="0.00")
            libro = _libro(con, t, 2026, 11)
            revisar(bool(libro["cuadre"]["conceptos_no_cuadran"]),
                    "límite base 0.01: la tolerancia es solo de IVA y la base sigue marcando")
        finally:
            _limpiar(con, rfc)

        # -------------------------------------------------------------- Caso 11
        print("Caso 11: tasa 0 %, exento y no objeto separados")
        rfc = "C11A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 12), subtotal="3000.00", iva="0.00", total="3000.00",
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": False, "objeto_imp": "02"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": True, "objeto_imp": "02"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": True, "objeto_imp": "01"},
                ],
            )
            libro = _libro(con, t, 2026, 11)
            grupos = libro["acreditable"]["por_tasa"]
            revisar(
                all(g in grupos and grupos[g]["base"] == "1000.00" and grupos[g]["iva"] == "0.00"
                    for g in ("0%", "exento", "no_objeto")),
                "Caso 11: 0 %, exento y no objeto quedan en tres grupos separados con base 1,000.00",
            )
            revisar(libro["acreditable"]["total_base"] == "3000.00" and libro["acreditable"]["total_iva"] == "0.00",
                    "Caso 11: el total conserva base 3,000.00 e IVA 0.00")
        finally:
            _limpiar(con, rfc)

        # -------------------------------------------------------------- Caso 13
        print("Caso 13: venta PUE cobrada en otro mes")
        rfc = "C13A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            fact_a, uuid_a = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 11, 13), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            fact_b, uuid_b = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 11, 20), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            fact_c, uuid_c = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 10, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 12, 16), importe="1160.00", tipo="abono",
                                 factura_id=fact_a, importe_objetivo="1160.00", diferencia="0.00")
            _insertar_movimiento(con, t, fecha=date(2026, 11, 25), importe="1160.00", tipo="abono",
                                 factura_id=fact_b, importe_objetivo="1160.00", diferencia="0.00")
            _insertar_movimiento(con, t, fecha=date(2026, 11, 5), importe="1160.00", tipo="abono",
                                 factura_id=fact_c, importe_objetivo="1160.00", diferencia="0.00")

            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            octu = _libro(con, t, 2026, 10)
            uuids_nov = {f["factura_uuid"] for f in nov["causado"]["filas"]}
            uuids_dic = {f["factura_uuid"] for f in dic["causado"]["filas"]}
            uuids_oct = {f["factura_uuid"] for f in octu["causado"]["filas"]}
            revisar(nov["causado"]["total_iva"] == "320.00" and nov["causado"]["total_base"] == "2000.00",
                    "Caso 13: noviembre causa solo B (mismo mes) y C (octubre cobrada en noviembre): IVA 320.00, base 2,000.00")
            revisar(uuid_a not in uuids_nov and uuid_b in uuids_nov and uuid_c in uuids_nov,
                    "Caso 13: la factura A cobrada en diciembre sale de noviembre; B y C entran en noviembre")
            revisar(nov["cuadre"]["cuadra"] is True and nov["cuadre"]["causado_declarado"] == "320.00"
                    and nov["cuadre"]["causado_libro"] == "320.00" and nov["cuadre"]["facturas_causado"] == 2,
                    "Caso 13: el cuadre de noviembre se ajusta a las facturas que entran y salen")
            reclas = {r["factura_uuid"]: r for r in nov.get("reclasificados", {}).get("causado", [])}
            revisar(uuid_a in reclas and reclas[uuid_a].get("periodo_causado") == "2026-12",
                    "Caso 13: la salida de A queda visible con periodo_causado 2026-12")
            revisar(dic["causado"]["total_iva"] == "160.00" and dic["causado"]["total_base"] == "1000.00"
                    and uuids_dic == {uuid_a},
                    "Caso 13: diciembre causa A una sola vez por IVA 160.00 y base 1,000.00")
            revisar(octu["causado"]["total_iva"] == "0.00" and uuid_c not in uuids_oct,
                    "Caso 13: octubre no causa C porque se cobró en noviembre")
            todos = [f["factura_uuid"] for mes in (octu, nov, dic) for f in mes["causado"]["filas"]]
            revisar(sorted(todos) == sorted([uuid_a, uuid_b, uuid_c]),
                    "Caso 13: cada factura cuenta exactamente una vez entre octubre, noviembre y diciembre")
        finally:
            _limpiar(con, rfc)

        # H4 (dictamen): un abono repartido entre varias ventas PUE mueve cada una.
        print("Regresión H4 del dictamen: un abono paga varias ventas PUE")
        rfc = "H4A240101AA1"
        _limpiar(con, rfc)
        try:
            import banco

            t = _crear_empresa(con, rfc)
            _, uuid_a = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 11, 13), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _, uuid_b = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 11, 20), subtotal="2000.00", iva="320.00", total="2320.00",
                conceptos=[{"importe": "2000.00", "tasa_iva": "0.1600"}],
            )
            mov_id = _insertar_movimiento(
                con, t, fecha=date(2026, 12, 16), importe="3480.00", tipo="abono",
            )
            reparto = banco.repartir_manual(
                con, t, None, mov_id,
                [
                    {"tipo_objetivo": "factura", "objetivo_uuid": uuid_a},
                    {"tipo_objetivo": "factura", "objetivo_uuid": uuid_b},
                ],
            )
            revisar(len(reparto.get("enlaces", [])) == 2,
                    "H4: el abono de 3,480.00 se repartió entre las dos facturas")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            uuids_nov = {f["factura_uuid"] for f in nov["causado"]["filas"]}
            uuids_dic = {f["factura_uuid"] for f in dic["causado"]["filas"]}
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["causado"]["total_base"] == "0.00"
                    and uuid_a not in uuids_nov and uuid_b not in uuids_nov,
                    "H4: noviembre no causa las dos ventas cobradas en diciembre")
            revisar(dic["causado"]["total_iva"] == "480.00"
                    and dic["causado"]["total_base"] == "3000.00"
                    and uuids_dic == {uuid_a, uuid_b},
                    "H4: diciembre causa las dos ventas una sola vez: IVA 480.00 y base 3,000.00")
            revisar(not any(a.get("tipo") == "pue_pago_otro_mes"
                            and a.get("factura_uuid") in {uuid_a, uuid_b}
                            for a in nov["avisos"]),
                    "H4: el reparto no se reporta como movimiento que excede el total")

            banco.desconciliar(con, mov_id)
            nov_sin = _libro(con, t, 2026, 11)
            dic_sin = _libro(con, t, 2026, 12)
            revisar(nov_sin["causado"]["total_iva"] == "480.00"
                    and nov_sin["causado"]["total_base"] == "3000.00"
                    and dic_sin["causado"]["total_iva"] == "0.00",
                    "H4: al desconciliar el reparto, noviembre vuelve a 480.00 y diciembre a 0.00")
        finally:
            _limpiar(con, rfc)

        # Límites de caso 13: cobro parcial, excedido y sin cobro conservan el cálculo actual.
        for rfc, etiqueta, importe, diferencia in (
            ("C13B240101AA1", "parcial", "1000.00", "160.00"),
            ("C13C240101AA1", "excedido", "1200.00", "-40.00"),
        ):
            _limpiar(con, rfc)
            try:
                t = _crear_empresa(con, rfc)
                factura_id, uuid_f = _insertar_factura(
                    con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                    fecha=date(2026, 11, 21), subtotal="1000.00", iva="160.00", total="1160.00",
                    conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
                )
                _insertar_movimiento(con, t, fecha=date(2026, 12, 15), importe=importe, tipo="abono",
                                     factura_id=factura_id, importe_objetivo="1160.00", diferencia=diferencia)
                nov = _libro(con, t, 2026, 11)
                dic = _libro(con, t, 2026, 12)
                if etiqueta == "parcial":
                    revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00",
                            "Caso 13 cobro parcial: noviembre no causa y quedan 160.00 pendientes")
                    revisar(dic["causado"]["total_iva"] == "137.93"
                            and dic["causado"]["total_base"] == "862.07"
                            and dic["pendiente_causar_iva"] == "22.07",
                            "A1: diciembre causa 137.93 (base 862.07) y quedan 22.07 pendientes")
                else:
                    revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00",
                            "Caso 13 cobro excedido: noviembre no causa y quedan 160.00 pendientes")
                    revisar(dic["causado"]["total_iva"] == "160.00"
                            and dic["causado"]["total_base"] == "1000.00"
                            and dic["pendiente_causar_iva"] == "0.00",
                            "A2: diciembre causa 160.00 (base 1,000.00) una sola vez")
                    aviso = next((a for a in dic["avisos"] if a.get("tipo") == "pue_cobro_excede_total"
                                  and a.get("factura_uuid") == uuid_f), None)
                    revisar(aviso is not None and aviso.get("exceso") == "40.00"
                            and aviso.get("base_sugerida") == "34.48"
                            and aviso.get("iva_sugerido") == "5.52",
                            "A2: el exceso de 40.00 queda como partida sin aplicar con aviso (base 34.48, IVA 5.52)")
            finally:
                _limpiar(con, rfc)

        rfc = "C13D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            # H-2: el estado de cuenta debe cubrir realmente noviembre (no basta tocar un día).
            _insertar_movimiento(
                con, t, fecha=date(2026, 11, 2), importe="100.00", tipo="abono",
                extracto_desde=date(2026, 11, 1), extracto_hasta=date(2026, 11, 30),
            )
            _, uuid_f = _insertar_factura(
                con, t, rol="emitida", rfc_empresa=rfc, rfc_contraparte=rfc_cli,
                fecha=date(2026, 11, 22), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            nov = _libro(con, t, 2026, 11)
            aviso = next((a for a in nov["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(nov["causado"]["total_iva"] == "0.00" and nov["pendiente_causar_iva"] == "160.00"
                    and aviso is not None and aviso["tipo"] == "pue_sin_pago_conciliado"
                    and aviso.get("pendiente_causar") is True,
                    "A3: sin cobro conciliado con banco del mes, noviembre no causa y queda pendiente con aviso")
        finally:
            _limpiar(con, rfc)

        # Caso 3 no programado: PUE recibida pagada en otro mes mantiene su comportamiento actual.
        rfc = "C13E240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 10), subtotal="1000.00", iva="160.00", total="1160.00",
                conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 12, 15), importe="1160.00", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="1160.00", diferencia="0.00")
            nov = _libro(con, t, 2026, 11)
            dic = _libro(con, t, 2026, 12)
            aviso = next((a for a in nov["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(nov["acreditable"]["total_iva"] == "0.00" and nov["pendiente_pue_iva"] == "160.00"
                    and aviso is not None and aviso["tipo"] == "pue_pago_otro_mes",
                    "Caso 3: PUE recibida pagada en diciembre no acredita en noviembre y queda pendiente 160.00")
            revisar(dic["acreditable"]["total_iva"] == "160.00" and dic["pendiente_pue_iva"] == "0.00",
                    "Caso 3: diciembre acredita 160.00 al mes del pago")
        finally:
            _limpiar(con, rfc)

        # -------------------------------------------------------------- Caso 14
        print("Caso 14: compra PUE sin pago comprobado")
        rfc = "C14A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _insertar_movimiento(con, t, fecha=date(2026, 12, 1), importe="100.00", tipo="cargo")
            _, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                forma="03", conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            libro = _libro(con, t, 2026, 11)
            aviso = next((a for a in libro["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(libro["acreditable"]["total_iva"] == "0.00" and libro["acreditable"]["total_base"] == "0.00",
                    "Caso 14: noviembre no acredita el IVA 160.00 de la PUE sin pago conciliado")
            revisar(libro["pendiente_pue_iva"] == "160.00" and len(libro.get("pendiente_pue", [])) == 1
                    and libro["pendiente_pue"][0]["factura_uuid"] == uuid_f
                    and libro["pendiente_pue"][0]["iva_pendiente"] == "160.00",
                    "Caso 14: los 160.00 quedan visibles como pendientes de comprobar pago")
            revisar(libro["no_acreditable"]["total_iva"] == "0.00",
                    "Caso 14: no se manda a no_acreditable")
            revisar(aviso is not None and aviso["tipo"] == "pue_sin_pago_conciliado"
                    and aviso.get("en_pendiente_pue") is True,
                    "Caso 14: queda el aviso de PUE sin pago conciliado marcando pendiente")
            revisar(libro["cuadre"]["cuadra"] is True, "Caso 14: el cuadre sigue en cero")
        finally:
            _limpiar(con, rfc)

        # Límite: empresa sin banco cargado -> no decide, conserva cálculo actual y avisa.
        rfc = "C14B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                forma="03", conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            libro = _libro(con, t, 2026, 11)
            aviso = next((a for a in libro["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(libro["acreditable"]["total_iva"] == "0.00" and libro["pendiente_pue_iva"] == "160.00",
                    "A5/A8: sin estado de cuenta del mes no acredita y queda pendiente 160.00")
            revisar(aviso is not None and aviso["tipo"] == "pue_sin_pago_conciliado"
                    and aviso.get("motivo_sin_pago") == "sin_estado_de_cuenta"
                    and aviso.get("en_pendiente_pue") is True,
                    "A5/A8: avisa que falta estado de cuenta del mes y marca pendiente")
        finally:
            _limpiar(con, rfc)

        # Límite: forma de pago no bancaria (efectivo) con banco cargado.
        rfc = "C14C240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _insertar_movimiento(con, t, fecha=date(2026, 12, 1), importe="100.00", tipo="cargo")
            _, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                forma="01", conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            libro = _libro(con, t, 2026, 11)
            aviso = next((a for a in libro["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(libro["acreditable"]["total_iva"] == "160.00" and libro["pendiente_pue_iva"] == "0.00",
                    "A4: PUE recibida en efectivo por 1,160.00 (<= 2,000.00) sí acredita 160.00")
            revisar(aviso is not None and aviso["tipo"] == "pago_efectivo",
                    "A4: avisa que el pago fue en efectivo")
        finally:
            _limpiar(con, rfc)

        # Límite: pago conciliado en otro mes -> caso 3, cálculo actual con aviso.
        rfc = "C14D240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                forma="03", conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 12, 15), importe="1160.00", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="1160.00", diferencia="0.00")
            libro = _libro(con, t, 2026, 11)
            aviso = next((a for a in libro["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(libro["acreditable"]["total_iva"] == "0.00" and libro["pendiente_pue_iva"] == "160.00"
                    and aviso is not None and aviso["tipo"] == "pue_pago_otro_mes",
                    "Caso 3: pago conciliado en otro mes deja pendiente 160.00 en noviembre con aviso")
        finally:
            _limpiar(con, rfc)

        # Límite: pago conciliado en el mismo mes -> acredita normal, sin pendiente ni aviso.
        rfc = "C14E240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            factura_id, uuid_f = _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 11), subtotal="1000.00", iva="160.00", total="1160.00",
                forma="03", conceptos=[{"importe": "1000.00", "tasa_iva": "0.1600"}],
            )
            _insertar_movimiento(con, t, fecha=date(2026, 11, 11), importe="1160.00", tipo="cargo",
                                 factura_id=factura_id, importe_objetivo="1160.00", diferencia="0.00")
            libro = _libro(con, t, 2026, 11)
            aviso = next((a for a in libro["avisos"] if a.get("factura_uuid") == uuid_f), None)
            revisar(libro["acreditable"]["total_iva"] == "160.00" and libro["pendiente_pue_iva"] == "0.00"
                    and aviso is None,
                    "límite pago mismo mes: acredita 160.00, sin pendiente ni aviso")
        finally:
            _limpiar(con, rfc)

        # -------------------------------------------------------------- Caso 15
        print("Caso 15: ObjetoImp 03 y 04 en grupos propios")
        rfc = "C15A240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            _insertar_factura(
                con, t, rol="recibida", rfc_empresa=rfc, rfc_contraparte=rfc_prov,
                fecha=date(2026, 11, 12), subtotal="2000.00", iva="0.00", total="2000.00",
                conceptos=[
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": True, "objeto_imp": "03"},
                    {"importe": "1000.00", "tasa_iva": "0.0000", "iva_exento": True, "objeto_imp": "04"},
                ],
            )
            libro = _libro(con, t, 2026, 11)
            grupos = libro["acreditable"]["por_tasa"]
            revisar(
                grupos.get("objeto_imp_03", {}).get("base") == "1000.00"
                and grupos.get("objeto_imp_03", {}).get("iva") == "0.00"
                and grupos.get("objeto_imp_04", {}).get("base") == "1000.00"
                and grupos.get("objeto_imp_04", {}).get("iva") == "0.00",
                "Caso 15: 03 y 04 quedan cada uno en su grupo con base 1,000.00 e IVA 0.00",
            )
            revisar("exento" not in grupos and "no_objeto" not in grupos,
                    "Caso 15: 03 y 04 no se mezclan con exento ni no_objeto")
            revisar(libro["acreditable"]["total_base"] == "2000.00" and libro["acreditable"]["total_iva"] == "0.00",
                    "Caso 15: el total suma base 2,000.00 e IVA 0.00")
            from parser_cfdi import parsear

            r = parsear((RAIZ / "engine" / "fixtures_objeto_imp" / "18_objeto_imp_03_04.xml").read_bytes(), "18.xml")
            revisar([c.objeto_imp for c in r.factura.conceptos] == ["03", "04"],
                    "Caso 15: el parser conserva ObjetoImp 03 y 04 en cada concepto")
        finally:
            _limpiar(con, rfc)

        # Aislamiento: otra empresa no ve pendientes ni notas de las anteriores.
        rfc = "C15B240101AA1"
        _limpiar(con, rfc)
        try:
            t = _crear_empresa(con, rfc)
            libro = _libro(con, t, 2026, 11)
            revisar(
                libro["causado"]["total_iva"] == "0.00" and libro["acreditable"]["total_iva"] == "0.00"
                and libro["pendiente_pue_iva"] == "0.00" and libro["pendiente_ppd_iva"] == "0.00"
                and libro.get("notas_ppd_aplicadas", []) == [],
                "aislamiento: otra empresa no ve movimientos, pendientes PUE ni notas PPD ajenas",
            )
        finally:
            _limpiar(con, rfc)


def main() -> int:
    probar_unidad()
    print()
    probar_unidad_notas_ppd()
    print()
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de criterios de IVA pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
