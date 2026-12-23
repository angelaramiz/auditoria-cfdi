"""Pruebas del libro de IVA M7: causado, acreditable PUE/PPD, tratamiento y REP.

Nivel 1: helpers de centavos, reparto proporcional y grupos de tasa.

Nivel 2, con PostgreSQL y los XML de ejemplo:
- empresa emisora (NDI): IVA causado del mes por tasa, nota de crédito restando,
  factura sin conceptos y tasa inválida marcadas para revisar;
- empresa receptora (GHA): IVA acreditable PUE y PPD con dos pagos parciales
  (REP), saldo pendiente por acreditar, factura en dólares excluida con motivo,
  cuadre contra cabeceras y pagos al centavo;
- marcar como no acreditable una factura PUE y una PPD, con motivo obligatorio,
  y restablecerlas; aislamiento entre empresas y roles.

    python pruebas_iva.py
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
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


FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
FIX_NO_OBJETO = pathlib.Path(__file__).resolve().parent / "fixtures_no_objeto"
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_06 = "66666666-6666-6666-6666-666666666666"
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_13 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UUID_16 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
UUID_05 = "55555555-5555-5555-5555-555555555555"


def probar_unidad() -> None:
    import iva
    import iva_huella

    print("Aritmética de centavos y reparto")
    revisar(iva._cargos(Decimal("1379.310344827")) == 137931, "convierte 1379.3103 a 137931 centavos")
    revisar(
        iva_huella.BASE_FISCAL == "9bd48a6"
        and iva_huella.serializar({"b": Decimal("1.20"), "a": date(2026, 11, 20)})
        == '{"a":"2026-11-20","b":"1.20"}',
        "la serialización canónica de la huella ordena claves y conserva decimales y fechas",
    )
    revisar(iva._fmt(137931) == "1379.31" and iva._fmt(-16000) == "-160.00", "formatea centavos con signo")
    partes = iva._repartir(100, {"a": 1, "b": 1, "c": 1})
    revisar(partes == {"a": 34, "b": 33, "c": 33} and sum(partes.values()) == 100, "reparte centavos por mayor residuo sin perder ninguno")
    negativo = iva._repartir(-100, {"a": 1, "b": 1, "c": 1})
    revisar(negativo == {"a": -34, "b": -33, "c": -33}, "el reparto negativo conserva el signo")
    revisar(iva._repartir(500, {"a": 0, "b": 0}) == {"a": 0, "b": 0}, "sin pesos no inventa reparto")

    print("Pago parcial PPD sin deriva de centavos")
    base_pesos = {"16%": 2_000_000}
    iva_pesos = {"16%": 320_000}
    base1, iva1 = iva._asignacion_acumulada(Decimal("10000.00"), Decimal("23200.00"), Decimal("20000.00"), Decimal("3200.00"), base_pesos, iva_pesos)
    revisar(base1 == {"16%": 862069} and iva1 == {"16%": 137931}, "pago de 10,000 de una factura de 23,200: base 8,620.69 e IVA 1,379.31")
    revisar(sum(base1.values()) + sum(iva1.values()) == 1_000_000, "base más IVA del pago suman exactamente lo pagado")
    acumulado_base = 0
    acumulado_iva = 0
    previa_base, previa_iva = {"16%": 0}, {"16%": 0}
    total_pagado = Decimal("0")
    for pago in (Decimal("7733.33"), Decimal("7733.33"), Decimal("7733.34")):
        total_pagado += pago
        base_actual, iva_actual = iva._asignacion_acumulada(total_pagado, Decimal("23200.00"), Decimal("20000.00"), Decimal("3200.00"), base_pesos, iva_pesos)
        acumulado_base += base_actual["16%"] - previa_base["16%"]
        acumulado_iva += iva_actual["16%"] - previa_iva["16%"]
        previa_base, previa_iva = base_actual, iva_actual
    revisar(acumulado_base == 2_000_000 and acumulado_iva == 320_000, "tres pagos parciales acreditan exactamente la base y el IVA totales")

    print("Grupos por tasa y periodo")
    revisar(iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.1600")}) == ("exento", False), "exento va a su propio grupo")
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "01"}) == ("no_objeto", False),
        "ObjetoImp 01 va al grupo no_objeto y no se mezcla con exento",
    )
    revisar(
        iva._grupo({"iva_exento": True, "tasa_iva": Decimal("0.0000"), "objeto_imp": "02"}) == ("exento", False),
        "exento con ObjetoImp 02 sigue en exento",
    )
    revisar(iva._grupo({"iva_exento": False, "tasa_iva": Decimal("0.1600")}) == ("16%", False), "16% se agrupa como 16%")
    revisar(iva._grupo({"iva_exento": False, "tasa_iva": Decimal("0.0800")}) == ("8%", False), "8% se agrupa como 8%")
    revisar(iva._grupo({"iva_exento": False, "tasa_iva": Decimal("0.0000")}) == ("0%", False), "0% se agrupa como 0%")
    grupo, rara = iva._grupo({"iva_exento": False, "tasa_iva": Decimal("0.1500")})
    revisar(grupo == "15%" and rara is True, "una tasa rara se marca para revisar")
    revisar(iva._intervalo_mes(2026, 11) == (date(2026, 11, 1), date(2026, 11, 30)), "noviembre de 2026 termina el día 30")
    revisar(iva._intervalo_mes(2026, 12) == (date(2026, 12, 1), date(2026, 12, 31)), "diciembre termina el día 31")
    revisar(iva._intervalo_mes(2028, 2)[1] == date(2028, 2, 29), "febrero bisiesto termina el día 29")
    try:
        iva._intervalo_mes(2026, 13)
        revisar(False, "rechaza mes 13")
    except ValueError:
        revisar(True, "rechaza mes 13")

    print("Avisos de PUE en otro mes y sin pago conciliado")
    factura_pue = {
        "id": "f-pue", "uuid_cfdi": "u-pue", "fecha": date(2026, 11, 10),
        "subtotal": Decimal("1000.00"), "descuento": Decimal("0.00"),
        "iva_trasladado": Decimal("160.00"), "total": Decimal("1160.00"),
    }
    candidata = {
        "factura": factura_pue, "direccion": "pago", "bloque": "acreditable",
        "rfc_contraparte": "NDI150203K21", "nombre_contraparte": "NDI",
    }
    avisos_otro = iva._avisos_pue(
        [candidata],
        {"f-pue": [{"fecha": date(2026, 12, 15), "importe": Decimal("1160.00"), "diferencia": Decimal("0.00")}]},
        date(2026, 11, 30),
    )
    revisar(
        len(avisos_otro) == 1
        and avisos_otro[0]["tipo"] == "pue_pago_otro_mes"
        and avisos_otro[0]["fecha_pago"] == "2026-12-15"
        and avisos_otro[0]["total"] == "1160.00"
        and avisos_otro[0]["iva"] == "160.00"
        and avisos_otro[0]["importe_movimiento"] == "1160.00"
        and avisos_otro[0]["diferencia"] == "0.00"
        and avisos_otro[0]["coincide_monto"] is True,
        "PUE con pago conciliado en otro mes avisa con fecha, importe del movimiento y diferencia",
    )
    avisos_parcial = iva._avisos_pue(
        [candidata],
        {"f-pue": [{"fecha": date(2026, 12, 15), "importe": Decimal("1000.00"), "diferencia": Decimal("160.00")}]},
        date(2026, 11, 30),
    )
    revisar(
        len(avisos_parcial) == 1
        and avisos_parcial[0]["importe_movimiento"] == "1000.00"
        and avisos_parcial[0]["diferencia"] == "160.00"
        and avisos_parcial[0]["coincide_monto"] is False
        and "no cubre el total" in avisos_parcial[0]["mensaje"],
        "un movimiento parcial avisa el importe del movimiento y la diferencia, sin presentarlo como completo",
    )
    avisos_sin_banco = iva._avisos_pue([candidata], {}, date(2026, 11, 30), hay_movimientos_bancarios=False)
    revisar(
        avisos_sin_banco == [],
        "sin movimientos bancarios cargados en la empresa no se emite aviso de PUE sin pago conciliado",
    )
    avisos_sin = iva._avisos_pue([candidata], {}, date(2026, 11, 30), hay_movimientos_bancarios=True)
    revisar(
        len(avisos_sin) == 1
        and avisos_sin[0]["tipo"] == "pue_sin_pago_conciliado"
        and avisos_sin[0]["fecha_corte"] == "2026-11-30",
        "PUE sin pago conciliado al cierre avisa con la fecha de corte cuando la empresa tiene banco cargado (aunque sea de otro mes)",
    )
    avisos_excede = iva._avisos_pue(
        [candidata],
        {"f-pue": [{"fecha": date(2026, 12, 15), "importe": Decimal("1200.00"), "diferencia": Decimal("-40.00")}]},
        date(2026, 11, 30),
    )
    revisar(
        len(avisos_excede) == 1
        and avisos_excede[0]["importe_movimiento"] == "1200.00"
        and avisos_excede[0]["diferencia"] == "-40.00"
        and avisos_excede[0]["coincide_monto"] is False
        and "excede el total" in avisos_excede[0]["mensaje"]
        and "no cubre" not in avisos_excede[0]["mensaje"],
        "un pago mayor al total avisa que el movimiento excede la factura, no que no la cubre",
    )
    avisos_mismo = iva._avisos_pue(
        [candidata], {"f-pue": [{"fecha": date(2026, 11, 13), "importe": Decimal("1160.00"), "diferencia": Decimal("0.00")}]}, date(2026, 11, 30)
    )
    revisar(avisos_mismo == [], "PUE con pago conciliado en el mismo mes no genera aviso")


def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de IVA con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_iva_"))
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import worker
    from api import aplicacion

    RFC_EMI = "NDI150203K21"
    RFC_REC = "GHA180912Q34"
    RFC_B = "IVA240516AB1"
    PWD = "Clave-IVA-2026"
    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (RFC_EMI, RFC_REC, RFC_B))

    def login(empresa: str, email: str) -> str:
        return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD}).json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def subir(token: str, nombre: str) -> None:
        ruta = FIX / nombre
        if not ruta.exists():
            ruta = FIX_NO_OBJETO / nombre
        datos = ruta.read_bytes()
        respuesta = cliente.post(
            "/api/v1/archivos",
            files={"archivo": (nombre, datos, "application/xml")},
            headers=cab(token),
        )
        if respuesta.status_code != 202:
            raise RuntimeError(f"No se pudo subir {nombre}: {respuesta.status_code} {respuesta.text}")

    def libro(token: str, mes: int = 11, anio: int = 2026) -> dict:
        respuesta = cliente.get("/api/v1/iva/libro", params={"anio": anio, "mes": mes}, headers=cab(token))
        if respuesta.status_code != 200:
            raise RuntimeError(f"Libro IVA falló: {respuesta.status_code} {respuesta.text}")
        return respuesta.json()

    print("Preparación con base")
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    emi_id = api_cli.crear_empresa("Emisora NDI", RFC_EMI)
    rec_id = api_cli.crear_empresa("Receptora GHA", RFC_REC)
    api_cli.crear_empresa("Ajena IVA", RFC_B)
    api_cli.crear_usuario(RFC_EMI, "admin@emi.mx", "Admin Emisora", "administrador", PWD)
    api_cli.crear_usuario(RFC_REC, "admin@rec.mx", "Admin Receptora", "administrador", PWD)
    api_cli.crear_usuario(RFC_REC, "fiscal@rec.mx", "Fiscal Receptora", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_REC, "auditor@rec.mx", "Auditor Receptora", "auditor", PWD)
    api_cli.crear_usuario(RFC_REC, "captura@rec.mx", "Captura Receptora", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin@biva.mx", "Admin Ajena", "administrador", PWD)
    tok_emi = login(RFC_EMI, "admin@emi.mx")
    tok_admin = login(RFC_REC, "admin@rec.mx")
    tok_fiscal = login(RFC_REC, "fiscal@rec.mx")
    tok_auditor = login(RFC_REC, "auditor@rec.mx")
    tok_captura = login(RFC_REC, "captura@rec.mx")
    tok_b = login(RFC_B, "admin@biva.mx")

    try:
        print("Carga de facturas y complementos de ejemplo")
        for nombre in (
            "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "06_nota_credito_sin_relacion.xml",
            "07_sin_timbre.xml", "09_ppd_factura.xml", "10_otro_receptor.xml",
            "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "16_clave_fuera_catalogo.xml",
        ):
            subir(tok_emi, nombre)
        for nombre in (
            "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml",
            "04_retenciones_honorarios.xml", "05_usd_sin_tipo_cambio.xml",
            "06_nota_credito_sin_relacion.xml", "08_rep_pago.xml", "09_ppd_factura.xml",
            "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "15_rep_saldo_mal.xml",
            "16_clave_fuera_catalogo.xml",
        ):
            subir(tok_admin, nombre)
        procesados_emi = worker.procesar_todos(tenant_id=emi_id, limite=100)
        procesados_rec = worker.procesar_todos(tenant_id=rec_id, limite=100)
        revisar(len(procesados_emi) == 9 and all(p["estado"] == "terminado" for p in procesados_emi), "el worker procesa los XML de la emisora")
        revisar(len(procesados_rec) == 12 and all(p["estado"] == "terminado" for p in procesados_rec), "el worker procesa los XML y REP de la receptora")
        with psycopg.connect(dsn) as con:
            total_emi = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (emi_id,)).fetchone()[0]
            total_rec = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
            reps = con.execute("SELECT count(*) FROM complementos_pago WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
        revisar(total_emi == 8 and total_rec == 10, "la factura sin timbre no se guarda como factura (8 y 10 filas)")
        revisar(reps == 2, "los dos complementos de pago quedan guardados para la receptora")

        print("IVA causado de la emisora (noviembre 2026)")
        libro_emi = libro(tok_emi)
        causado = libro_emi["causado"]
        revisar(causado["total_base"] == "29160.00" and causado["total_iva"] == "4630.00", "causado total: base 29,160.00 e IVA 4,630.00")
        grupos = causado["por_tasa"]
        revisar(grupos.get("16%", {}).get("base") == "27000.00" and grupos.get("16%", {}).get("iva") == "4320.00" and grupos["16%"]["facturas"] == 6, "grupo 16%: base 27,000.00, IVA 4,320.00, seis facturas")
        revisar(grupos.get("15%", {}).get("base") == "1000.00" and grupos.get("15%", {}).get("iva") == "150.00", "grupo 15% marcado para revisión con su importe")
        revisar(grupos.get("sin_desglose", {}).get("base") == "1160.00" and grupos.get("sin_desglose", {}).get("iva") == "160.00", "factura sin conceptos se reporta como sin_desglose")
        filas_emi = causado["filas"]
        nota = next((f for f in filas_emi if f["factura_uuid"] == UUID_06), None)
        revisar(nota is not None and nota["signo"] == -1 and nota["base"] == "-1000.00" and nota["iva"] == "-160.00", "la nota de crédito emitida resta base e IVA")
        fila_01 = next((f for f in filas_emi if f["factura_uuid"].startswith("11111111")), None)
        revisar(fila_01 is not None and fila_01["concepto_id"] is not None and fila_01["origen"] == "concepto" and fila_01["base"] == "1000.00" and fila_01["iva"] == "160.00", "cada fila del causado abre a su factura y concepto")
        fila_13 = next((f for f in filas_emi if f["factura_uuid"] == UUID_13), None)
        revisar(fila_13 is not None and fila_13["origen"] == "sin_desglose" and fila_13["revisar"] is True and fila_13["concepto_id"] is None, "la factura sin conceptos queda marcada para revisar")
        fila_02 = next((f for f in filas_emi if f["factura_uuid"].startswith("22222222")), None)
        revisar(fila_02 is not None and fila_02["grupo"] == "15%" and fila_02["revisar"] is True and "Tasa" in (fila_02["motivo"] or ""), "la tasa inválida queda marcada con motivo")
        revisar(libro_emi["cuadre"]["cuadra"] is True and libro_emi["cuadre"]["diferencia_causado"] == "0.00", "el causado cuadra al centavo contra las cabeceras")
        revisar(libro_emi["cuadre"]["causado_declarado"] == "4630.00" and libro_emi["cuadre"]["causado_libro"] == "4630.00", "cuadre muestra declarado y libro del causado")
        revisar(any(c["factura_uuid"] == UUID_13 for c in libro_emi["cuadre"]["conceptos_no_cuadran"]), "el cuadre denuncia la factura sin conceptos")
        revisar(libro_emi["acreditable"]["total_iva"] == "0.00" and libro_emi["pendiente_ppd"] == [], "la emisora no tiene IVA acreditable ni PPD pendiente")
        revisar(libro_emi["excluidas"] == [], "la emisora no tiene facturas excluidas por moneda")

        print("IVA acreditable de la receptora (noviembre 2026)")
        libro_rec = libro(tok_admin)
        acreditable = libro_rec["acreditable"]
        revisar(acreditable["total_base"] == "27091.03" and acreditable["total_iva"] == "4138.97", "acreditable total: base 27,091.03 e IVA 4,138.97")
        grupos_acc = acreditable["por_tasa"]
        revisar(grupos_acc.get("16%", {}).get("base") == "23931.03" and grupos_acc.get("16%", {}).get("iva") == "3828.97", "grupo 16%: base 23,931.03, IVA 3,828.97")
        revisar(grupos_acc.get("15%", {}).get("iva") == "150.00" and grupos_acc.get("15%", {}).get("base") == "1000.00", "grupo 15% de la factura con tasa inválida")
        revisar(grupos_acc.get("exento", {}).get("base") == "1000.00" and grupos_acc.get("exento", {}).get("iva") == "0.00", "grupo exento con IVA en cero")
        revisar(grupos_acc.get("sin_desglose", {}).get("base") == "1160.00" and grupos_acc.get("sin_desglose", {}).get("iva") == "160.00", "grupo sin desglose de la factura sin conceptos")
        filas_acc = acreditable["filas"]
        pago_09 = next((f for f in filas_acc if f["factura_uuid"] == UUID_09 and f["origen"] == "pago_ppd"), None)
        revisar(pago_09 is not None and pago_09["momento"] == "pago" and pago_09["metodo_pago"] == "PPD", "el pago PPD de la factura 09 aparece como fila de pago")
        revisar(pago_09 is not None and pago_09["base"] == "8620.69" and pago_09["iva"] == "1379.31" and pago_09["grupo"] == "16%", "pago de 10,000 de la factura 09: base 8,620.69 e IVA 1,379.31")
        revisar(pago_09 is not None and pago_09["pago"]["uuid_rep"].startswith("88888888") and pago_09["pago"]["fecha_pago"] == "2026-11-25" and pago_09["pago"]["imp_pagado"] == "10000.00" and pago_09["pago"]["num_parcialidad"] == 1, "la fila PPD abre al REP, fecha, importe y parcialidad")
        pago_14 = next((f for f in filas_acc if f["factura_uuid"] == UUID_14 and f["origen"] == "pago_ppd"), None)
        revisar(pago_14 is not None and pago_14["base"] == "4310.34" and pago_14["iva"] == "689.66" and pago_14["pago"]["uuid_rep"].startswith("dddddddd"), "pago de 5,000 de la factura 14: base 4,310.34 e IVA 689.66")
        fila_01_acc = next((f for f in filas_acc if f["factura_uuid"].startswith("11111111")), None)
        revisar(fila_01_acc is not None and fila_01_acc["momento"] == "factura" and fila_01_acc["pago"] is None and fila_01_acc["concepto_id"] is not None, "la factura PUE abre a su concepto sin pago")
        nota_acc = next((f for f in filas_acc if f["factura_uuid"] == UUID_06), None)
        revisar(nota_acc is not None and nota_acc["signo"] == -1 and nota_acc["iva"] == "-160.00" and nota_acc["base"] == "-1000.00", "la nota de crédito recibida resta del IVA acreditable")
        pendientes = {p["factura_uuid"]: p for p in libro_rec["pendiente_ppd"]}
        revisar(set(pendientes) == {UUID_09, UUID_14} and libro_rec["pendiente_ppd_iva"] == "1931.03", "quedan dos PPD con IVA pendiente por 1,931.03")
        revisar(pendientes[UUID_09]["iva_total"] == "3200.00" and pendientes[UUID_09]["pagado_acumulado"] == "10000.00" and pendientes[UUID_09]["iva_acreditable_acumulado"] == "1379.31" and pendientes[UUID_09]["iva_pendiente"] == "1820.69", "pendiente de la factura 09: 1,820.69")
        revisar(pendientes[UUID_14]["iva_total"] == "800.00" and pendientes[UUID_14]["pagado_acumulado"] == "5000.00" and pendientes[UUID_14]["iva_acreditable_acumulado"] == "689.66" and pendientes[UUID_14]["iva_pendiente"] == "110.34", "pendiente de la factura 14: 110.34")
        revisar(libro_rec["no_acreditable"]["total_iva"] == "0.00" and libro_rec["no_acreditable"]["filas"] == [], "sin tratamiento especial no hay IVA no acreditable")
        revisar(len(libro_rec["excluidas"]) == 1 and libro_rec["excluidas"][0]["factura_uuid"] == UUID_05 and "moneda extranjera" in libro_rec["excluidas"][0]["motivo"], "la factura en dólares queda excluida con motivo visible")
        excluida_usd = libro_rec["excluidas"][0]
        revisar(
            excluida_usd.get("fecha") == "2026-11-23"
            and excluida_usd.get("moneda") == "USD"
            and excluida_usd.get("importe") == "1160.00",
            "la factura excluida trae fecha, moneda e importe para mostrar el motivo y avisar que el total está incompleto",
        )
        cuadre = libro_rec["cuadre"]
        revisar(cuadre["cuadra"] is True, "el libro de la receptora cuadra")
        revisar(cuadre["pue_declarado"] == "2070.00" and cuadre["pue_libro"] == "2070.00" and cuadre["diferencia_pue"] == "0.00", "PUE: libro y cabeceras cuadran en 2,070.00")
        revisar(cuadre["ppd_pagos_iva"] == "2068.97" and cuadre["ppd_libro"] == "2068.97" and cuadre["diferencia_ppd"] == "0.00", "PPD: IVA de pagos del periodo cuadra en 2,068.97")
        revisar(cuadre["facturas_causado"] == 0 and cuadre["facturas_recibidas_pue"] == 7 and cuadre["pagos_ppd_periodo"] == 2, "conteos del cuadre: 0 causadas, 7 PUE y 2 pagos PPD")
        revisar(any(c["factura_uuid"] == UUID_13 for c in cuadre["conceptos_no_cuadran"]), "el cuadre marca la factura sin conceptos de la receptora")

        print("Meses vecinos y aislamiento")
        libro_dic = libro(tok_admin, mes=12)
        revisar(libro_dic["acreditable"]["total_iva"] == "0.00" and libro_dic["causado"]["total_iva"] == "0.00", "diciembre no tiene movimientos nuevos")
        revisar(libro_dic["pendiente_ppd_iva"] == "1931.03" and len(libro_dic["pendiente_ppd"]) == 2, "el pendiente PPD sigue visible en diciembre sin acreditarse dos veces")
        libro_oct = libro(tok_admin, mes=10)
        revisar(libro_oct["acreditable"]["total_iva"] == "0.00" and libro_oct["pendiente_ppd"] == [] and libro_oct["excluidas"] == [], "octubre está vacío y sin pendientes")
        revisar(libro(tok_auditor)["acreditable"]["total_iva"] == "4138.97", "el auditor puede leer el libro de su empresa")
        libro_b = libro(tok_b)
        revisar(libro_b["causado"]["total_iva"] == "0.00" and libro_b["acreditable"]["total_iva"] == "0.00" and libro_b["causado"]["filas"] == [], "otra empresa no ve movimientos ajenos")
        revisar(cliente.get("/api/v1/iva/libro", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión el libro responde 401")
        revisar(cliente.get("/api/v1/iva/libro", params={"anio": 2026, "mes": 13}, headers=cab(tok_admin)).status_code in (400, 422), "un mes inválido se rechaza")

        print("Tratamiento no acreditable de una factura PUE")
        r_sin_motivo = cliente.put(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", json={"tratamiento": "no_acreditable", "motivo": "  "}, headers=cab(tok_fiscal))
        revisar(r_sin_motivo.status_code == 400, "marcar no acreditable sin motivo da 400")
        revisar(cliente.put(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", json={"tratamiento": "no_acreditable", "motivo": "Gasto sin relación"}, headers=cab(tok_captura)).status_code == 403, "un capturista no cambia el tratamiento")
        revisar(cliente.put(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", json={"tratamiento": "no_acreditable", "motivo": "Gasto sin relación"}, headers=cab(tok_b)).status_code == 404, "otra empresa no marca facturas ajenas")
        revisar(cliente.put(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", json={"tratamiento": "raro", "motivo": "x"}, headers=cab(tok_fiscal)).status_code in (400, 422), "un tratamiento inventado se rechaza")
        r_trat = cliente.put(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", json={"tratamiento": "no_acreditable", "motivo": "Gasto sin relación con la actividad"}, headers=cab(tok_fiscal))
        revisar(r_trat.status_code == 200 and r_trat.json()["tratamiento"] == "no_acreditable", "el fiscalista marca la factura como no acreditable")
        libro_trat = libro(tok_admin)
        revisar(libro_trat["acreditable"]["total_iva"] == "3978.97" and libro_trat["acreditable"]["total_base"] == "26091.03", "el IVA de la factura 16 sale del acreditable (3,978.97 y 26,091.03)")
        revisar(libro_trat["no_acreditable"]["total_iva"] == "160.00" and libro_trat["no_acreditable"]["total_base"] == "1000.00", "el IVA no acreditable se muestra aparte por 160.00")
        fila_na = libro_trat["no_acreditable"]["filas"][0] if libro_trat["no_acreditable"]["filas"] else {}
        revisar(fila_na.get("factura_uuid") == UUID_16 and fila_na.get("iva") == "160.00" and "Gasto sin relación" in (fila_na.get("motivo") or ""), "la fila no acreditable explica el motivo y la factura")
        revisar(libro_trat["cuadre"]["cuadra"] is True and libro_trat["cuadre"]["diferencia_pue"] == "0.00", "el cuadre sigue en cero con el tratamiento especial")
        revisar(cliente.delete(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", headers=cab(tok_captura)).status_code == 403, "un capturista no restablece el tratamiento")
        revisar(cliente.delete(f"/api/v1/iva/facturas/{UUID_16}/tratamiento", headers=cab(tok_fiscal)).status_code == 200, "el fiscalista restablece el tratamiento")
        libro_reset = libro(tok_admin)
        revisar(libro_reset["acreditable"]["total_iva"] == "4138.97" and libro_reset["no_acreditable"]["total_iva"] == "0.00", "al restablecer, el IVA vuelve al acreditable")

        print("Tratamiento no acreditable de una factura PPD")
        r_ppd = cliente.put(f"/api/v1/iva/facturas/{UUID_09}/tratamiento", json={"tratamiento": "no_acreditable", "motivo": "Operación no deducible"}, headers=cab(tok_admin))
        revisar(r_ppd.status_code == 200, "el administrador marca la factura PPD 09 como no acreditable")
        libro_ppd = libro(tok_admin)
        revisar(libro_ppd["acreditable"]["total_iva"] == "2759.66" and libro_ppd["acreditable"]["total_base"] == "18470.34", "el pago PPD de la factura 09 sale del acreditable (2,759.66)")
        revisar(libro_ppd["no_acreditable"]["total_iva"] == "1379.31" and libro_ppd["no_acreditable"]["total_base"] == "8620.69", "el pago PPD no acreditable conserva su importe proporcional")
        fila_ppd_na = next((f for f in libro_ppd["no_acreditable"]["filas"] if f["origen"] == "pago_ppd"), None)
        revisar(fila_ppd_na is not None and fila_ppd_na["factura_uuid"] == UUID_09 and fila_ppd_na["pago"]["uuid_rep"].startswith("88888888") and "Operación no deducible" in (fila_ppd_na["motivo"] or ""), "la fila PPD no acreditable conserva pago, REP y motivo")
        revisar(len(libro_ppd["pendiente_ppd"]) == 1 and libro_ppd["pendiente_ppd"][0]["factura_uuid"] == UUID_14 and libro_ppd["pendiente_ppd_iva"] == "110.34", "una factura no acreditable ya no figura en el pendiente por acreditar")
        revisar(libro_ppd["cuadre"]["cuadra"] is True and libro_ppd["cuadre"]["diferencia_ppd"] == "0.00", "el cuadre PPD sigue en cero tras el cambio de tratamiento")
        revisar(cliente.delete(f"/api/v1/iva/facturas/{UUID_09}/tratamiento", headers=cab(tok_fiscal)).status_code == 200, "se restablece el tratamiento de la factura PPD")
        libro_final = libro(tok_admin)
        revisar(libro_final["acreditable"]["total_iva"] == "4138.97" and libro_final["pendiente_ppd_iva"] == "1931.03", "el libro vuelve a sus totales originales")

        print("Avisos de PUE en otro mes y sin pago conciliado")
        libro_sin_banco = libro(tok_admin)
        revisar(
            not any(a["tipo"] == "pue_sin_pago_conciliado" for a in libro_sin_banco["avisos"]),
            "una empresa sin banco cargado no recibe avisos de PUE sin pago conciliado",
        )
        libro_emi_sin_banco = libro(tok_emi)
        revisar(
            not any(a["tipo"] == "pue_sin_pago_conciliado" for a in libro_emi_sin_banco["avisos"]),
            "la emisora sin banco cargado tampoco recibe avisos de PUE sin cobro conciliado",
        )
        import uuid as uuid_mod

        def banco_movimiento(
            tenant: str, fecha: str, importe: str, factura_id: str | None = None, *,
            importe_objetivo: str | None = None, diferencia: str = "0.00",
        ) -> str:
            cuenta_id = str(uuid_mod.uuid4())
            extracto_id = str(uuid_mod.uuid4())
            movimiento_id = str(uuid_mod.uuid4())
            with psycopg.connect(dsn, autocommit=True) as con:
                con.execute(
                    "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', %s)",
                    (cuenta_id, tenant, cuenta_id.replace("-", "")[:12]),
                )
                con.execute(
                    "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
                    "VALUES (%s, %s, %s, 'prueba.csv', %s, %s, %s)",
                    (extracto_id, tenant, cuenta_id, uuid_mod.uuid4().hex + uuid_mod.uuid4().hex, fecha, fecha),
                )
                con.execute(
                    "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, descripcion, referencia, huella) "
                    "VALUES (%s, %s, %s, %s, %s, 'cargo', %s, 'MXN', 'PAGO PRUEBA', 'REF-PUE', %s)",
                    (movimiento_id, tenant, cuenta_id, extracto_id, fecha, importe,
                     uuid_mod.uuid4().hex + uuid_mod.uuid4().hex),
                )
                if factura_id:
                    con.execute(
                        "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia) "
                        "VALUES (%s, %s, 'factura', %s, 'manual', %s, %s)",
                        (tenant, movimiento_id, factura_id, importe_objetivo or importe, diferencia),
                    )
            return movimiento_id

        def crear_pue(tenant: str, uuid_cfdi: str, fecha: str, subtotal: str, iva: str, total: str) -> str:
            factura_id = str(uuid_mod.uuid4())
            with psycopg.connect(dsn, autocommit=True) as con:
                con.execute(
                    """
                    INSERT INTO facturas (
                        id, tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor,
                        rfc_receptor, fecha, moneda, tipo_cambio, metodo_pago, forma_pago,
                        subtotal, descuento, total, iva_trasladado, estatus_sat
                    ) VALUES (%s, %s, %s, 'I', 'NDI150203K21', 'NUBE DIGITAL SA DE CV',
                              'GHA180912Q34', %s, 'MXN', 1, 'PUE', '03',
                              %s, 0, %s, %s, 'vigente')
                    """,
                    (factura_id, tenant, uuid_cfdi, fecha, subtotal, total, iva),
                )
            return factura_id

        with psycopg.connect(dsn, autocommit=True) as con:
            fact_rec = con.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01)
            ).fetchone()[0]
            fact_emi = con.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                (emi_id, "11111111-1111-1111-1111-111111111111"),
            ).fetchone()[0]

        # El banco solo tiene movimientos de diciembre (otro mes que la PUE de
        # noviembre): la empresa ya tiene banco cargado, así que procede el
        # aviso de «sin pago» en noviembre.
        banco_movimiento(rec_id, "2026-12-01", "100.00")
        banco_movimiento(emi_id, "2026-12-01", "100.00")
        libro_avisos = libro(tok_admin)
        avisos_rec = {a["factura_uuid"]: a for a in libro_avisos["avisos"] if a["tipo"] == "pue_sin_pago_conciliado"}
        revisar(
            UUID_01 in avisos_rec and avisos_rec[UUID_01]["fecha_corte"] == "2026-11-30"
            and avisos_rec[UUID_01]["total"] == "1160.00",
            "con banco cargado solo en otro mes, una PUE recibida sin pago conciliado avisa con fecha de corte",
        )
        libro_emi_avisos = libro(tok_emi)
        avisos_emi = [a for a in libro_emi_avisos["avisos"] if a["tipo"] == "pue_sin_pago_conciliado"]
        revisar(
            any(a["factura_uuid"].startswith("11111111") and a["direccion"] == "cobro" for a in avisos_emi),
            "con banco cargado solo en otro mes, una PUE emitida sin cobro conciliado avisa",
        )

        banco_movimiento(rec_id, "2026-12-15", "1160.00", fact_rec, importe_objetivo="1160.00", diferencia="0.00")
        banco_movimiento(emi_id, "2026-12-16", "1160.00", fact_emi, importe_objetivo="1160.00", diferencia="0.00")
        libro_mov = libro(tok_admin)
        aviso_mov = next((a for a in libro_mov["avisos"] if a["factura_uuid"] == UUID_01), None)
        revisar(
            aviso_mov is not None and aviso_mov["tipo"] == "pue_pago_otro_mes"
            and aviso_mov["fecha_pago"] == "2026-12-15"
            and aviso_mov["importe_movimiento"] == "1160.00"
            and aviso_mov["diferencia"] == "0.00" and aviso_mov["coincide_monto"] is True
            and libro_mov["acreditable"]["total_iva"] == "4138.97",
            "PUE recibida pagada en diciembre avisa con fecha, importe y diferencia, sin mover el IVA de noviembre",
        )
        libro_emi_mov = libro(tok_emi)
        aviso_emi = next(
            (a for a in libro_emi_mov["avisos"] if a["factura_uuid"].startswith("11111111")), None
        )
        revisar(
            aviso_emi is not None and aviso_emi["tipo"] == "pue_pago_otro_mes"
            and aviso_emi["fecha_pago"] == "2026-12-16"
            and aviso_emi["importe_movimiento"] == "1160.00"
            and aviso_emi["diferencia"] == "0.00" and aviso_emi["coincide_monto"] is True
            and libro_emi_mov["causado"]["total_iva"] == "4630.00",
            "PUE emitida cobrada en diciembre avisa con fecha, importe y diferencia, sin mover el causado de noviembre",
        )

        # Pago parcial: factura de 2 320.00 (IVA 320.00) con movimiento de
        # 1 160.00 en diciembre. Se avisa con el importe del movimiento y la
        # diferencia, no como si estuviera pagada completa.
        uuid_parcial = "77777777-7777-4777-8777-777777777777"
        fact_parcial = crear_pue(rec_id, uuid_parcial, "2026-11-18", "2000.00", "320.00", "2320.00")
        banco_movimiento(rec_id, "2026-12-15", "1160.00", fact_parcial, importe_objetivo="2320.00", diferencia="1160.00")
        libro_parcial = libro(tok_admin)
        aviso_parcial = next((a for a in libro_parcial["avisos"] if a["factura_uuid"] == uuid_parcial), None)
        revisar(
            aviso_parcial is not None and aviso_parcial["tipo"] == "pue_pago_otro_mes"
            and aviso_parcial["total"] == "2320.00"
            and aviso_parcial["importe_movimiento"] == "1160.00"
            and aviso_parcial["diferencia"] == "1160.00"
            and aviso_parcial["coincide_monto"] is False
            and "no cubre el total" in aviso_parcial["mensaje"],
            "una factura de 2 320.00 con movimiento de 1 160.00 en otro mes avisa el importe y la diferencia, no como pagada completa",
        )

        # Movimiento de 1.00 contra una factura de 1 160.00 (UUID_16).
        with psycopg.connect(dsn, autocommit=True) as con:
            fact_16 = con.execute(
                "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_16)
            ).fetchone()[0]
        banco_movimiento(rec_id, "2026-12-15", "1.00", fact_16, importe_objetivo="1160.00", diferencia="1159.00")
        libro_uno = libro(tok_admin)
        aviso_uno = next((a for a in libro_uno["avisos"] if a["factura_uuid"] == UUID_16), None)
        revisar(
            aviso_uno is not None and aviso_uno["tipo"] == "pue_pago_otro_mes"
            and aviso_uno["importe_movimiento"] == "1.00"
            and aviso_uno["diferencia"] == "1159.00"
            and aviso_uno["coincide_monto"] is False,
            "un movimiento de 1.00 contra una factura de 1 160.00 avisa el importe real y la diferencia",
        )

        # Pago mayor al total: factura de 1 160.00 con movimiento de 1 200.00.
        uuid_sobrepago = "88888888-8888-4888-8888-888888888889"
        fact_sobrepago = crear_pue(rec_id, uuid_sobrepago, "2026-11-21", "1000.00", "160.00", "1160.00")
        banco_movimiento(rec_id, "2026-12-15", "1200.00", fact_sobrepago, importe_objetivo="1160.00", diferencia="-40.00")
        libro_sobrepago = libro(tok_admin)
        aviso_sobrepago = next((a for a in libro_sobrepago["avisos"] if a["factura_uuid"] == uuid_sobrepago), None)
        revisar(
            aviso_sobrepago is not None and aviso_sobrepago["tipo"] == "pue_pago_otro_mes"
            and aviso_sobrepago["importe_movimiento"] == "1200.00"
            and aviso_sobrepago["diferencia"] == "-40.00"
            and aviso_sobrepago["coincide_monto"] is False
            and "excede el total" in aviso_sobrepago["mensaje"]
            and "no cubre" not in aviso_sobrepago["mensaje"],
            "un movimiento de 1 200.00 contra una factura de 1 160.00 avisa que excede el total, no que no lo cubre",
        )

        # Pago en mes anterior: PUE de diciembre de 1 276.00 pagada el 05-nov.
        uuid_anterior = "88888888-8888-4888-8888-888888888888"
        fact_anterior = crear_pue(rec_id, uuid_anterior, "2026-12-10", "1100.00", "176.00", "1276.00")
        banco_movimiento(rec_id, "2026-11-05", "1276.00", fact_anterior, importe_objetivo="1276.00", diferencia="0.00")
        libro_dic_aviso = libro(tok_admin, mes=12)
        aviso_anterior = next((a for a in libro_dic_aviso["avisos"] if a["factura_uuid"] == uuid_anterior), None)
        revisar(
            aviso_anterior is not None and aviso_anterior["tipo"] == "pue_pago_otro_mes"
            and aviso_anterior["fecha_pago"] == "2026-11-05"
            and aviso_anterior["importe_movimiento"] == "1276.00"
            and aviso_anterior["diferencia"] == "0.00"
            and aviso_anterior["coincide_monto"] is True,
            "una PUE de diciembre pagada en noviembre avisa en el mes de la factura con la fecha del pago anterior",
        )
        for tabla in ("conciliaciones_bancarias", "movimientos_bancarios", "extractos_bancarios", "cuentas_bancarias"):
            with psycopg.connect(dsn, autocommit=True) as con:
                con.execute(f"DELETE FROM {tabla} WHERE tenant_id IN (%s, %s)", (rec_id, emi_id))
        # Limpia las facturas sintéticas de los casos de avisos para no
        # contaminar las secciones siguientes (no objeto, canceladas).
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "DELETE FROM facturas WHERE tenant_id = %s AND uuid_cfdi IN (%s, %s, %s)",
                (rec_id, uuid_parcial, uuid_sobrepago, uuid_anterior),
            )

        print("Bitácora de tratamientos")
        eventos = cliente.get("/api/v1/bitacora", params={"limite": 400}, headers=cab(tok_admin)).json()["eventos"]
        nombres = [e["evento"] for e in eventos]
        revisar("iva_tratamiento_cambiado" in nombres and "iva_tratamiento_restablecido" in nombres, "la bitácora registra los cambios de tratamiento de IVA")

        print("No objeto separado de exento")
        subir(tok_admin, "17_no_objeto.xml")
        procesados_no_objeto = worker.procesar_todos(tenant_id=rec_id, limite=10)
        revisar(
            len(procesados_no_objeto) == 1 and procesados_no_objeto[0]["estado"] == "terminado",
            "el XML no objeto se procesa",
        )
        libro_no_objeto = libro(tok_admin)
        grupos_no_objeto = libro_no_objeto["acreditable"]["por_tasa"]
        revisar(
            grupos_no_objeto.get("no_objeto", {}).get("base") == "1000.00"
            and grupos_no_objeto.get("no_objeto", {}).get("iva") == "0.00",
            "la factura con ObjetoImp 01 aparece en el grupo no_objeto con IVA cero",
        )
        revisar(
            grupos_no_objeto.get("exento", {}).get("base") == "1000.00"
            and grupos_no_objeto.get("exento", {}).get("iva") == "0.00",
            "el grupo exento conserva solo la factura exenta",
        )
        revisar(
            libro_no_objeto["acreditable"]["total_iva"] == "4138.97"
            and libro_no_objeto["acreditable"]["total_base"] == "28091.03",
            "no objeto no altera el IVA acreditable y suma su base en su propio grupo",
        )

        print("Canceladas excluidas con motivo")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s",
                (rec_id, UUID_01),
            )
        libro_cancel = libro(tok_admin)
        excluida_pue = next((e for e in libro_cancel["excluidas"] if e["factura_uuid"] == UUID_01), None)
        revisar(
            excluida_pue is not None and "cancelada" in excluida_pue["motivo"]
            and excluida_pue["importe"] == "1160.00",
            "una factura PUE recibida cancelada se lista como excluida con motivo",
        )
        revisar(
            libro_cancel["acreditable"]["total_iva"] == "3978.97"
            and libro_cancel["acreditable"]["total_base"] == "27091.03"
            and all(f["factura_uuid"] != UUID_01 for f in libro_cancel["acreditable"]["filas"]),
            "la factura cancelada sale del IVA acreditable y del detalle",
        )

        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s",
                (rec_id, UUID_09),
            )
        libro_cancel_ppd = libro(tok_admin)
        excluida_ppd = next((e for e in libro_cancel_ppd["excluidas"] if e["factura_uuid"] == UUID_09), None)
        revisar(
            excluida_ppd is not None and "cancelada" in excluida_ppd["motivo"],
            "una factura PPD cancelada se lista como excluida con motivo",
        )
        revisar(
            libro_cancel_ppd["acreditable"]["total_iva"] == "2599.66"
            and libro_cancel_ppd["acreditable"]["total_base"] == "18470.34"
            and all(p["factura_uuid"] != UUID_09 for p in libro_cancel_ppd["pendiente_ppd"])
            and libro_cancel_ppd["pendiente_ppd_iva"] == "110.34",
            "la PPD cancelada sale del acreditable y del pendiente",
        )

        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s",
                (emi_id, UUID_01),
            )
        libro_emi_cancel = libro(tok_emi)
        excluida_emi = next((e for e in libro_emi_cancel["excluidas"] if e["factura_uuid"] == UUID_01), None)
        revisar(
            excluida_emi is not None and "cancelada" in excluida_emi["motivo"]
            and libro_emi_cancel["causado"]["total_base"] == "28160.00"
            and libro_emi_cancel["causado"]["total_iva"] == "4470.00"
            and all(f["factura_uuid"] != UUID_01 for f in libro_emi_cancel["causado"]["filas"]),
            "una factura emitida cancelada se excluye con motivo y sale del causado",
        )

        print("Estatus cancelado y cancelada se normalizan en el libro")
        for forma in ("cancelado", "cancelada"):
            with psycopg.connect(dsn, autocommit=True) as con:
                con.execute(
                    "UPDATE facturas SET estatus_sat = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (forma, rec_id, UUID_16),
                )
            libro_forma = libro(tok_admin)
            excluida_forma = next((e for e in libro_forma["excluidas"] if e["factura_uuid"] == UUID_16), None)
            revisar(
                excluida_forma is not None and "cancelada" in excluida_forma["motivo"]
                and all(f["factura_uuid"] != UUID_16 for f in libro_forma["acreditable"]["filas"]),
                f"estatus_sat '{forma}' se trata como cancelada y sale del acreditable",
            )
            with psycopg.connect(dsn, autocommit=True) as con:
                con.execute(
                    "UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (rec_id, UUID_16),
                )

        print("REP cancelado no acredita y vuelve al pendiente")
        with psycopg.connect(dsn, autocommit=True) as con:
            rep_14 = con.execute(
                """
                SELECT c.uuid_rep
                  FROM complementos_pago c
                  JOIN doctos_pago d ON d.complemento_id = c.id
                 WHERE c.tenant_id = %s AND d.uuid_factura = %s
                 ORDER BY d.num_parcialidad
                 LIMIT 1
                """,
                (rec_id, UUID_14),
            ).fetchone()[0]
        libro_rep_base = libro(tok_admin)
        hash_rep_base = libro_rep_base["procedencia"]["hash_entradas"]
        acreditable_base = Decimal(libro_rep_base["acreditable"]["total_iva"])
        pendiente_base = Decimal(libro_rep_base["pendiente_ppd_iva"])
        iva_pago_14 = next(
            f["iva"] for f in libro_rep_base["acreditable"]["filas"]
            if f["factura_uuid"] == UUID_14 and f["origen"] == "pago_ppd"
        )
        iva_pago_14_dec = Decimal(iva_pago_14)
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                """
                UPDATE complementos_pago
                   SET estatus_sat = 'cancelado', estatus_consultado_en = now(),
                       estatus_motivo_cancelacion = 'Cancelado por prueba'
                 WHERE tenant_id = %s AND uuid_rep = %s
                """,
                (rec_id, rep_14),
            )
        libro_rep_cancelado = libro(tok_admin)
        excluido_rep = next(
            (p for p in libro_rep_cancelado.get("pagos_excluidos", []) if p["uuid_rep"] == rep_14),
            None,
        )
        pendiente_14 = next((p for p in libro_rep_cancelado["pendiente_ppd"] if p["factura_uuid"] == UUID_14), None)
        revisar(
            Decimal(libro_rep_cancelado["acreditable"]["total_iva"]) == acreditable_base - iva_pago_14_dec
            and all(f["factura_uuid"] != UUID_14 for f in libro_rep_cancelado["acreditable"]["filas"]),
            "un REP cancelado saca su pago del IVA acreditable del periodo",
        )
        revisar(
            excluido_rep is not None and excluido_rep["factura_uuid"] == UUID_14
            and excluido_rep["imp_pagado"] == "5000.00" and "cancelado" in excluido_rep["motivo"].lower()
            and excluido_rep["estatus_sat"] == "cancelado",
            "el pago del REP cancelado se lista con factura, importe y motivo",
        )
        revisar(
            pendiente_14 is not None and pendiente_14["iva_pendiente"] == "800.00"
            and Decimal(libro_rep_cancelado["pendiente_ppd_iva"]) == pendiente_base + iva_pago_14_dec
            and libro_rep_cancelado["procedencia"]["hash_entradas"] != hash_rep_base,
            "al cancelar el REP, la PPD vuelve a quedar pendiente por la parte no pagada y cambia la huella",
        )
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                """
                UPDATE complementos_pago
                   SET estatus_sat = 'vigente', estatus_consultado_en = NULL,
                       estatus_motivo_cancelacion = NULL
                 WHERE tenant_id = %s AND uuid_rep = %s
                """,
                (rec_id, rep_14),
            )
        libro_rep_restaurado = libro(tok_admin)
        revisar(
            libro_rep_restaurado["acreditable"]["total_iva"] == libro_rep_base["acreditable"]["total_iva"]
            and libro_rep_restaurado["pendiente_ppd_iva"] == libro_rep_base["pendiente_ppd_iva"]
            and not any(p["uuid_rep"] == rep_14 for p in libro_rep_restaurado.get("pagos_excluidos", []))
            and libro_rep_restaurado["procedencia"]["hash_entradas"] == hash_rep_base,
            "al restaurar el REP vuelven el IVA acreditable, el pendiente y la huella original",
        )

        print("Huella de entradas: mismo periodo, extractos, movimientos y conciliaciones")
        hash_inicial = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(
            len(hash_inicial) == 64 and libro(tok_admin)["procedencia"]["hash_entradas"] == hash_inicial,
            "la huella es SHA-256 estable para las mismas entradas",
        )
        mov_hash = banco_movimiento(rec_id, "2026-12-20", "10.00")
        hash_con_extracto = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(hash_con_extracto != hash_inicial, "cargar un extracto bancario cambia hash_entradas del periodo")
        with psycopg.connect(dsn, autocommit=True) as con:
            extracto_hash = con.execute(
                "SELECT extracto_id FROM movimientos_bancarios WHERE tenant_id = %s AND id = %s",
                (rec_id, mov_hash),
            ).fetchone()[0]
            con.execute(
                "UPDATE extractos_bancarios SET archivo = 'cambiado.csv' WHERE tenant_id = %s AND id = %s",
                (rec_id, extracto_hash),
            )
        hash_extracto_editado = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(hash_extracto_editado != hash_con_extracto, "cambiar un extracto bancario cambia hash_entradas")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "DELETE FROM extractos_bancarios WHERE tenant_id = %s AND id = %s",
                (rec_id, extracto_hash),
            )
        hash_sin_extracto = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(hash_sin_extracto != hash_extracto_editado and hash_sin_extracto == hash_inicial, "borrar el extracto cambia hash_entradas y vuelve a la huella sin banco")

        uuid_huella_pue = "77777777-7777-4777-8777-777777777791"
        fact_huella = crear_pue(rec_id, uuid_huella_pue, "2026-11-22", "1000.00", "160.00", "1160.00")
        mov_conciliado = banco_movimiento(
            rec_id, "2026-11-22", "1160.00", fact_huella, importe_objetivo="1160.00", diferencia="0.00"
        )
        hash_antes_conciliacion = libro(tok_admin)["procedencia"]["hash_entradas"]
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE conciliaciones_bancarias SET diferencia = 5.00 WHERE tenant_id = %s AND movimiento_id = %s",
                (rec_id, mov_conciliado),
            )
        hash_con_diferencia = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(hash_con_diferencia != hash_antes_conciliacion, "cambiar la diferencia del movimiento conciliado cambia hash_entradas")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE movimientos_bancarios SET fecha = '2026-11-23', importe = 1155.00 WHERE tenant_id = %s AND id = %s",
                (rec_id, mov_conciliado),
            )
        hash_con_movimiento = libro(tok_admin)["procedencia"]["hash_entradas"]
        revisar(hash_con_movimiento != hash_con_diferencia, "cambiar fecha e importe del movimiento conciliado cambia hash_entradas")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM cuentas_bancarias WHERE tenant_id = %s", (rec_id,))
            con.execute("DELETE FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, uuid_huella_pue))
    finally:
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    probar_unidad()
    print()
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas del libro de IVA pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
