"""Pruebas de la conciliación bancaria (M7): lectura, saldos, cruce, reparto y PDF.

Nivel 1, sin base de datos:
- fechas de banco, importes con formato mexicano y mapeo de columnas;
- lectura de CSV (cargo/abono y monto/tipo), de un .xlsx mínimo y de un PDF
  con capa de texto y tabla de columnas;
- cuadre de saldos: cadena correcta y cadena rota con la fila señalada;
- deduplicación por huella, rechazo de .xls, PDF sin capa de texto, PDF con
  texto corrido sin columnas y errores de mapeo.

Nivel 2, con PostgreSQL, la API y los XML/REP de ejemplo:
- alta de cuentas, mapeo guardado y aislamiento entre empresas;
- vista previa sin guardar, importación con conciliación automática exacta,
  reimportación del mismo archivo y traslape de dos extractos;
- coincidencia única por importe y fecha; coincidencia ambigua que NO se
  concilia sola; diferencia de un centavo que no concilia;
- conciliación manual (factura PUE y REP), diferencia registrada, desconciliación,
  rechazo de PPD directa, dirección o moneda incorrectas y roles;
- reparto 1:N manual de un movimiento entre varios documentos con suma exacta,
  sugerencias de reparto, rechazos y desconciliación de todos los enlaces;
- importación de un estado de cuenta en PDF con capa de texto;
- reporte del mes por moneda, sugerencias, facturas PUE y REP sin respaldo,
  estado de cuenta con saldo que no cuadra;
- libro de IVA con y sin respaldo bancario del pago PPD.

    python pruebas_banco.py
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from uuid import uuid4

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


# --- archivos de ejemplo -----------------------------------------------------

CSV_NOV = (
    "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
    ",SALDO ANTERIOR,,,,\"$50,000.00\"\n"
    "20/11/2026,PAGO PROVEEDOR NDI,SPEI 001,\"$1,160.00\",,\"$48,840.00\"\n"
    "20/11/2026,PAGO NDI FACTURA 02,SPEI 002,\"$1,150.00\",,\"$47,690.00\"\n"
    "21/11/2026,PAGO LAC,SPEI 003,\"$1,000.00\",,\"$46,690.00\"\n"
    "23/11/2026,PAGO RALA,SPEI 004,\"$9,533.34\",,\"$37,156.66\"\n"
    "25/11/2026,PAGO PARCIALIDAD NDI,88888888,\"$10,000.00\",,\"$27,156.66\"\n"
    "26/11/2026,PAGO PARCIALIDAD 2 NDI,dddddddd,\"$5,000.00\",,\"$22,156.66\"\n"
    "26/11/2026,COMISION BANCARIA,COM-01,\"$300.00\",,\"$21,856.66\"\n"
    "28/11/2026,COBRO CLIENTE,TRF-900,,\"$12,000.00\",\"$33,856.66\"\n"
    "30/11/2026,PAGO NDI,SPEI 010,\"$1,160.00\",,\"$32,696.66\"\n"
    "30/11/2026,RETIRO CAJERO,ATM-1,\"$450.00\",,\"$32,246.66\"\n"
).encode("utf-8")

FILAS_NOV = [
    ["FECHA", "DESCRIPCION", "REFERENCIA", "CARGO", "ABONO", "SALDO"],
    ["", "SALDO ANTERIOR", "", "", "", "50000.00"],
    ["20/11/2026", "PAGO PROVEEDOR NDI", "SPEI 001", "1160.00", "", "48840.00"],
    ["20/11/2026", "PAGO NDI FACTURA 02", "SPEI 002", "1150.00", "", "47690.00"],
    ["21/11/2026", "PAGO LAC", "SPEI 003", "1000.00", "", "46690.00"],
    ["23/11/2026", "PAGO RALA", "SPEI 004", "9533.34", "", "37156.66"],
    ["25/11/2026", "PAGO PARCIALIDAD NDI", "88888888", "10000.00", "", "27156.66"],
    ["26/11/2026", "PAGO PARCIALIDAD 2 NDI", "dddddddd", "5000.00", "", "22156.66"],
    ["26/11/2026", "COMISION BANCARIA", "COM-01", "300.00", "", "21856.66"],
    ["28/11/2026", "COBRO CLIENTE", "TRF-900", "", "12000.00", "33856.66"],
    ["30/11/2026", "PAGO NDI", "SPEI 010", "1160.00", "", "32696.66"],
    ["30/11/2026", "RETIRO CAJERO", "ATM-1", "450.00", "", "32246.66"],
]

CSV_USD = (
    "Día;Mov;Cuánto;Naturaleza;Saldo $\n"
    "23/11/2026;PAGO PROVEEDOR EXT;1160.00;D;3840.00\n"
    "24/11/2026;COMISION;10.00;D;3830.00\n"
    "25/11/2026;DEPOSITO SOCIO;500.00;C;4330.00\n"
).encode("utf-8")

MAPEO_USD = {
    "formato_fecha": "dmy",
    "columnas": {
        "fecha": "Día", "descripcion": "Mov", "monto": "Cuánto",
        "tipo": "Naturaleza", "saldo": "Saldo $",
    },
}

CSV_DIC = (
    "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
    ",SALDO ANTERIOR,,,,\"$32,246.66\"\n"
    "01/12/2026,COMISION POR MANEJO,COM-12,\"$200.00\",,\"$32,000.00\"\n"
    "02/12/2026,DEVOLUCION,DEV-1,,\"$100.00\",\"$32,100.00\"\n"
).encode("utf-8")

CSV_DIC_B = (
    "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
    "02/12/2026,DEVOLUCION,DEV-1,,\"$100.00\",\"$32,100.00\"\n"
    "03/12/2026,AJUSTE BANCARIO,AJ-1,\"$50.00\",,\"$32,050.00\"\n"
).encode("utf-8")

CSV_DIC_C = (
    "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
    "04/12/2026,PAGO NDI FACTURAS 13 Y 16,SPEI 777,\"$2,320.00\",,\"$29,730.00\"\n"
).encode("utf-8")

UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_04 = "44444444-4444-4444-4444-444444444444"
UUID_05 = "55555555-5555-5555-5555-555555555555"
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_13 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UUID_16 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
UUID_REP_09 = "88888888-8888-8888-8888-888888888888"
UUID_REP_14 = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def _xlsx(filas: list[list[str]], hoja: str = "Movimientos") -> bytes:
    """Libro .xlsx mínimo (una hoja) para probar el lector de Excel."""

    def letra(indice: int) -> str:
        letras = ""
        while indice > 0:
            indice, resto = divmod(indice - 1, 26)
            letras = chr(65 + resto) + letras
        return letras

    def escapar(texto: str) -> str:
        return texto.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    filas_xml = []
    for numero, fila in enumerate(filas, start=1):
        celdas = []
        for indice, valor in enumerate(fila, start=1):
            if valor == "" or valor is None:
                continue
            ref = f"{letra(indice)}{numero}"
            texto = str(valor)
            if re.fullmatch(r"-?\d+(\.\d+)?", texto):
                celdas.append(f'<c r="{ref}"><v>{texto}</v></c>')
            else:
                celdas.append(f'<c r="{ref}" t="inlineStr"><is><t>{escapar(texto)}</t></is></c>')
        filas_xml.append(f'<row r="{numero}">{"".join(celdas)}</row>')
    contenido_hoja = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + "".join(filas_xml) + "</sheetData></worksheet>"
    )
    libro = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escapar(hoja)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    relaciones = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    tipos = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    raices = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as paquete:
        paquete.writestr("[Content_Types].xml", tipos)
        paquete.writestr("_rels/.rels", raices)
        paquete.writestr("xl/workbook.xml", libro)
        paquete.writestr("xl/_rels/workbook.xml.rels", relaciones)
        paquete.writestr("xl/worksheets/sheet1.xml", contenido_hoja)
    return salida.getvalue()


def _pdf_bancario(celdas: list[tuple[float, float, str]]) -> bytes:
    """PDF mínimo con una capa de texto de celdas posicionadas (x, y, texto)."""

    def escapar_pdf(texto: str) -> str:
        return texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    operaciones = [
        f"BT /F1 9 Tf {x} {y} Td ({escapar_pdf(texto)}) Tj ET"
        for x, y, texto in celdas
    ]
    contenido = ("\n".join(operaciones) + "\n").encode("cp1252", "replace")
    return (
        b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(contenido)).encode("ascii") + b" >>\nstream\n"
        + contenido + b"endstream\nendobj\n%%EOF\n"
    )


COLUMNAS_PDF_BANCO = {
    "fecha": (40.0, "FECHA"),
    "descripcion": (100.0, "DESCRIPCION"),
    "referencia": (250.0, "REFERENCIA"),
    "cargo": (360.0, "CARGO"),
    "abono": (440.0, "ABONO"),
    "saldo": (520.0, "SALDO"),
}


def _pdf_estado_bancario(saldo_anterior: str, filas: list[dict[str, str]]) -> bytes:
    celdas: list[tuple[float, float, str]] = []
    y = 760.0
    for campo, (x, titulo) in COLUMNAS_PDF_BANCO.items():
        celdas.append((x, y, titulo))
    y -= 16
    celdas.append((COLUMNAS_PDF_BANCO["descripcion"][0], y, "SALDO ANTERIOR"))
    celdas.append((COLUMNAS_PDF_BANCO["saldo"][0], y, saldo_anterior))
    for fila in filas:
        y -= 16
        for campo, valor in fila.items():
            celdas.append((COLUMNAS_PDF_BANCO[campo][0], y, valor))
    return _pdf_bancario(celdas)


ESTADO_PDF_NOV = _pdf_estado_bancario("50,000.00", [
    {"fecha": "20/11/2026", "descripcion": "PAGO PROVEEDOR NDI", "referencia": "SPEI 001", "cargo": "1,160.00", "saldo": "48,840.00"},
    {"fecha": "28/11/2026", "descripcion": "COBRO CLIENTE", "referencia": "TRF-900", "abono": "12,000.00", "saldo": "60,840.00"},
    {"fecha": "30/11/2026", "descripcion": "PAGO PROVEEDOR NDI", "referencia": "SPEI 010", "cargo": "1,160.00", "saldo": "59,680.00"},
])

ESTADO_PDF_ENE = _pdf_estado_bancario("10,000.00", [
    {"fecha": "05/01/2027", "descripcion": "PAGO PROVEEDOR NDI", "referencia": "SPEI 100", "cargo": "1,160.00", "saldo": "8,840.00"},
    {"fecha": "10/01/2027", "descripcion": "COBRO CLIENTE", "referencia": "TRF-100", "abono": "12,000.00", "saldo": "20,840.00"},
    {"fecha": "20/01/2027", "descripcion": "PAGO PROVEEDOR NDI", "referencia": "SPEI 101", "cargo": "1,160.00", "saldo": "19,680.00"},
])


# --- nivel 1: sin base de datos ---------------------------------------------

def probar_unidad() -> None:
    import banco

    print("Fechas, importes y centavos")
    revisar(banco._fecha_banco("2026-11-25") == date(2026, 11, 25), "fecha ISO")
    revisar(banco._fecha_banco("25/11/2026") == date(2026, 11, 25), "fecha dd/mm/aaaa")
    revisar(banco._fecha_banco("25/11/26") == date(2026, 11, 25), "fecha dd/mm/aa")
    revisar(banco._fecha_banco("25-nov-2026") == date(2026, 11, 25), "fecha con mes en letra")
    revisar(banco._fecha_banco("11/25/2026", "mdy") == date(2026, 11, 25), "fecha mm/dd/aaaa con formato mdy")
    revisar(banco._fecha_banco("46321") == date(2026, 10, 26), "número de serie de Excel")
    revisar(banco._fecha_banco("31/02/2026") is None and banco._fecha_banco("") is None, "fecha inválida o vacía devuelve None")
    revisar(banco._numero_banco("$1,234.56") == Decimal("1234.56"), "importe con signo de pesos y comas")
    revisar(banco._numero_banco("1.234,56") == Decimal("1234.56"), "importe con formato europeo")
    revisar(banco._numero_banco("(120.00)") == Decimal("-120.00"), "importe negativo entre paréntesis")
    revisar(banco._numero_banco("1,234.56-") == Decimal("-1234.56"), "importe con menos al final")
    revisar(banco._numero_banco("abc") is None, "texto que no es importe devuelve None")
    revisar(banco._fmt(banco._centavos(Decimal("1379.31"))) == "1379.31" and banco._fmt(-1) == "-0.01", "centavos exactos con signo")

    print("Mapeo de columnas")
    normalizado = banco.normalizar_mapeo_banco(MAPEO_USD)
    revisar(normalizado["columnas"]["monto"] == "Cuánto" and normalizado["formato_fecha"] == "dmy", "normaliza un mapeo válido")
    for malo, fragmento in (
        ({"columnas": {"descripcion": "Mov"}}, "fecha"),
        ({"columnas": {"fecha": "Fecha", "raro": "X"}}, "desconocido"),
        ({"columnas": {"fecha": "Fecha", "monto": "A", "descripcion": "a"}}, "misma columna"),
        ({"columnas": {"fecha": "Fecha", "cargo": "Cargo"}}, "abono"),
        ({"columnas": []}, "columnas"),
        ("no es objeto", "objeto"),
    ):
        try:
            banco.normalizar_mapeo_banco(malo)
            revisar(False, f"rechaza mapeo inválido ({fragmento})")
        except banco.ErrorBanco as error:
            revisar(fragmento in str(error).lower(), f"rechaza mapeo inválido: {fragmento}")

    print("Lectura de CSV por alias")
    leido = banco.leer_estado_bancario("nov.csv", CSV_NOV)
    revisar(leido["formato"] == "csv" and leido["disposicion"] == "cargo_abono", "detecta CSV con columnas de cargo y abono")
    revisar(len(leido["movimientos"]) == 10 and leido["filas_leidas"] == 11 and leido["filas_omitidas"] == 0, "lee 10 movimientos y consume el saldo anterior")
    revisar([m["tipo"] for m in leido["movimientos"]].count("cargo") == 9 and [m["tipo"] for m in leido["movimientos"]].count("abono") == 1, "clasifica 9 cargos y 1 abono")
    revisar(leido["saldo_inicial"] == Decimal("50000.00") and leido["saldo_final"] == Decimal("32246.66"), "toma saldo inicial del archivo y saldo final del último movimiento")
    revisar(leido["total_cargos"] == Decimal("29753.34") and leido["total_abonos"] == Decimal("12000.00"), "suma cargos y abonos al centavo")
    cuadre = leido["cuadre_saldo"]
    revisar(cuadre["verificable"] is True and cuadre["cuadra"] is True and cuadre["saldo_inicial_origen"] == "archivo", "la cadena de saldos cuadra")
    revisar(cuadre["saldo_final_esperado"] == "32246.66" and cuadre["diferencias"] == [], "saldo final esperado coincide y sin diferencias")
    primero = leido["movimientos"][0]
    revisar(primero["fecha"] == date(2026, 11, 20) and primero["tipo"] == "cargo" and primero["importe"] == Decimal("1160.00") and primero["referencia"] == "SPEI 001", "primer movimiento con fecha, tipo, importe y referencia")
    revisar(len(leido["movimientos"][0]["huella"]) == 64 and leido["movimientos"][0]["huella"] != leido["movimientos"][1]["huella"], "cada movimiento tiene huella propia")

    print("Lectura de CSV con monto y tipo")
    usd = banco.leer_estado_bancario("usd.csv", CSV_USD, MAPEO_USD)
    revisar(usd["disposicion"] == "monto_tipo" and len(usd["movimientos"]) == 3, "usa el mapeo guardado y lee tres movimientos")
    revisar([m["tipo"] for m in usd["movimientos"]] == ["cargo", "cargo", "abono"], "interpreta D como cargo y C como abono")
    revisar(usd["saldo_inicial"] == Decimal("5000.00") and usd["saldo_final"] == Decimal("4330.00"), "calcula saldo inicial cuando el archivo no lo trae")
    revisar(usd["cuadre_saldo"]["cuadra"] is True and usd["cuadre_saldo"]["saldo_inicial_origen"] == "calculado", "cadena de saldos verificada con saldo inicial calculado")
    revisar(usd["movimientos"][0]["descripcion"] == "PAGO PROVEEDOR EXT" and usd["movimientos"][2]["importe"] == Decimal("500.00"), "descripción e importe salen de las columnas mapeadas")
    try:
        banco.leer_estado_bancario("usd.csv", CSV_USD)
        revisar(False, "sin mapeo no reconoce los encabezados raros")
    except banco.ErrorBanco as error:
        revisar("encabezados" in str(error), "sin mapeo avisa que no reconoció encabezados")
    try:
        banco.leer_estado_bancario("usd.csv", CSV_USD, {"columnas": {"fecha": "Fecha", "cargo": "Cargo", "abono": "Abono"}})
        revisar(False, "un mapeo que no coincide se rechaza")
    except banco.ErrorBanco as error:
        revisar("no coincide" in str(error), "un mapeo que no coincide se rechaza con motivo")
    con_tipo_invalido = "Fecha;Tipo;Monto;Saldo\n20/11/2026;SPEI;100.00;900.00\n".encode("utf-8")
    try:
        banco.leer_estado_bancario("raro.csv", con_tipo_invalido)
        revisar(False, "un tipo de movimiento desconocido no se adivina")
    except banco.ErrorBanco as error:
        revisar("tipo de movimiento no reconocido" in str(error), "un tipo de movimiento desconocido se ignora con motivo")
    monto_firmado = "Fecha,Concepto,Monto,Saldo\n20/11/2026,COMPRA,-250.00,750.00\n21/11/2026,VENTA,100.00,850.00\n".encode("utf-8")
    firmado = banco.leer_estado_bancario(
        "firmas.csv", monto_firmado,
        {"columnas": {"fecha": "Fecha", "descripcion": "Concepto", "monto": "Monto", "saldo": "Saldo"}},
    )
    revisar([m["tipo"] for m in firmado["movimientos"]] == ["cargo", "abono"], "con mapeo de monto sin tipo, el signo decide cargo o abono")
    try:
        banco.leer_estado_bancario("firmas.csv", monto_firmado)
        revisar(False, "sin mapeo ni columna tipo no se adivina el signo")
    except banco.ErrorBanco as error:
        revisar("encabezados" in str(error), "sin mapeo ni columna tipo no se adivina el signo")

    print("Cuadre de saldos roto y celdas inválidas")
    roto = banco.leer_estado_bancario("dic.csv", CSV_DIC)
    cuadre_roto = roto["cuadre_saldo"]
    revisar(cuadre_roto["cuadra"] is False and len(cuadre_roto["diferencias"]) == 1, "detecta un saldo que no cuadra")
    diferencia = cuadre_roto["diferencias"][0] if cuadre_roto["diferencias"] else {}
    revisar(diferencia.get("fila") == 3 and diferencia.get("fecha") == "2026-12-01", "señala la fila y fecha de la diferencia")
    revisar(diferencia.get("saldo_esperado") == "32046.66" and diferencia.get("saldo_encontrado") == "32000.00" and diferencia.get("diferencia") == "-46.66", "muestra saldo esperado, encontrado y diferencia")
    revisar(cuadre_roto["saldo_final_esperado"] == "32146.66" and cuadre_roto["saldo_final"] == "32100.00", "el saldo final esperado también difiere del archivo")
    mixto = (
        "Fecha,Descripción,Cargo,Abono,Saldo\n"
        "20/11/2026,AMBOS,\"$10.00\",\"$20.00\",\"$90.00\"\n"
        "sin fecha,PAGO,\"$5.00\",,\"$85.00\"\n"
        "21/11/2026,BIEN,\"$10.00\",,\"$80.00\"\n"
    ).encode("utf-8")
    leido_mixto = banco.leer_estado_bancario("mixto.csv", mixto)
    revisar(len(leido_mixto["movimientos"]) == 1 and leido_mixto["filas_ignoradas_total"] == 2, "ignora con motivo las filas con cargo y abono o sin fecha")
    motivos = [f["motivo"] for f in leido_mixto["filas_ignoradas"]]
    revisar(any("cargo y abono" in m for m in motivos) and any("fecha no reconocida" in m for m in motivos), "los motivos de las filas ignoradas son claros")
    revisar(leido_mixto["cuadre_saldo"]["verificable"] is False, "una cadena rota por una fila omitida no se da por verificada")

    print("Excel (.xlsx), PDF y deduplicación")
    filas_xlsx = [["ESTADO DE CUENTA BBVA"], ["Cuenta: 0123456789", "", "Moneda: MXN"], []] + [
        ["FECHA", "DESCRIPCION", "REFERENCIA", "CARGO", "ABONO", "SALDO"] if i == 0 else fila
        for i, fila in enumerate(FILAS_NOV)
    ]
    leido_xlsx = banco.leer_estado_bancario("nov.xlsx", _xlsx(filas_xlsx))
    revisar(leido_xlsx["formato"] == "xlsx" and leido_xlsx["hoja"] == "Movimientos" and leido_xlsx["fila_cabecera"] == 4, "lee Excel con títulos arriba y encabezado en la fila 4")
    revisar(len(leido_xlsx["movimientos"]) == 10 and leido_xlsx["cuadre_saldo"]["cuadra"] is True, "el Excel produce los mismos 10 movimientos y cuadra")
    revisar(leido_xlsx["saldo_inicial"] == Decimal("50000.00") and leido_xlsx["saldo_final"] == Decimal("32246.66"), "saldos del Excel coinciden con el CSV")
    try:
        banco.leer_estado_bancario("estado.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
        revisar(False, "rechaza PDF con mensaje claro")
    except banco.ErrorBanco as error:
        revisar("PDF" in str(error) and "Excel" in str(error), "rechaza PDF con mensaje claro")
    try:
        banco.leer_estado_bancario("viejo.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 20)
        revisar(False, "rechaza .xls antiguo")
    except banco.ErrorBanco as error:
        revisar(".xls" in str(error), "rechaza .xls antiguo y pide guardarlo como .xlsx")
    try:
        banco.leer_estado_bancario("vacio.csv", b"")
        revisar(False, "rechaza archivo vacío")
    except banco.ErrorBanco as error:
        revisar("vacío" in str(error), "rechaza archivo vacío")
    try:
        banco.leer_estado_bancario("notas.csv", b"hola,mundo\n1,2\n")
        revisar(False, "sin movimientos ni encabezados se rechaza")
    except banco.ErrorBanco as error:
        revisar("No se encontraron movimientos" in str(error) or "encabezados" in str(error), "sin movimientos ni encabezados se rechaza con motivo")

    repetido = (
        "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
        "20/11/2026,COMISION,COM-1,\"$50.00\",,\n"
        "20/11/2026,COMISION,COM-1,\"$50.00\",,\n"
    ).encode("utf-8")
    dos = banco.leer_estado_bancario("repetido.csv", repetido)
    revisar(len(dos["movimientos"]) == 2 and dos["movimientos"][0]["huella"] != dos["movimientos"][1]["huella"], "dos movimientos idénticos sin saldo reciben huellas distintas")
    otra_vez = banco.leer_estado_bancario("repetido.csv", repetido)
    revisar([m["huella"] for m in otra_vez["movimientos"]] == [m["huella"] for m in dos["movimientos"]], "releer el mismo archivo da las mismas huellas")
    vista = banco.vista_previa(leido, limite=3)
    revisar(len(vista["movimientos"]) == 3 and vista["total_movimientos"] == 10 and vista["saldo_final"] == "32246.66", "la vista previa limita movimientos y conserva totales")

    print("Estados de cuenta bancarios en PDF con capa de texto")
    leido_pdf = banco.leer_estado_bancario("ESTADO_NOV.pdf", ESTADO_PDF_NOV)
    revisar(leido_pdf["formato"] == "pdf" and len(leido_pdf["movimientos"]) == 3, "lee 3 movimientos de un PDF bancario con capa de texto")
    revisar(leido_pdf["cuadre_saldo"]["verificable"] is True and leido_pdf["cuadre_saldo"]["cuadra"] is True and leido_pdf["saldo_inicial"] == Decimal("50000.00") and leido_pdf["saldo_final"] == Decimal("59680.00"), "el PDF cuadra la cadena de saldos al centavo")
    revisar([m["tipo"] for m in leido_pdf["movimientos"]] == ["cargo", "abono", "cargo"] and leido_pdf["total_cargos"] == Decimal("2320.00") and leido_pdf["total_abonos"] == Decimal("12000.00"), "el PDF separa cargos y abonos por columna")
    revisar(leido_pdf["movimientos"][0]["descripcion"] == "PAGO PROVEEDOR NDI" and leido_pdf["movimientos"][0]["referencia"] == "SPEI 001", "el PDF conserva descripción y referencia")
    vista_pdf = banco.vista_previa(leido_pdf, limite=2)
    revisar(vista_pdf["formato"] == "pdf" and vista_pdf["total_movimientos"] == 3 and len(vista_pdf["movimientos"]) == 2, "la vista previa del PDF informa formato pdf y total")
    escaneo = b"%PDF-1.4\n1 0 obj\n<< /Length 3 >>\nstream\nq Q\nendstream\nendobj\n%%EOF\n"
    try:
        banco.leer_estado_bancario("escaneo.pdf", escaneo)
        revisar(False, "un PDF escaneado se rechaza")
    except banco.ErrorBanco as error:
        revisar("PDF" in str(error) and "capa de texto" in str(error), "un PDF sin capa de texto se rechaza con explicación")
    try:
        corrido = _pdf_bancario([
            (40.0, 760.0, "FECHA DESCRIPCION CARGO ABONO SALDO"),
            (40.0, 744.0, "20/11/2026 PAGO 1160.00 12000.00 48840.00"),
        ])
        banco.leer_estado_bancario("corrido.pdf", corrido)
        revisar(False, "un PDF de texto corrido se rechaza")
    except banco.ErrorBanco as error:
        revisar("No se reconoció una tabla" in str(error), "un PDF con texto corrido sin columnas se rechaza y no inventa movimientos")
    roto = _pdf_estado_bancario("50,000.00", [
        {"fecha": "20/11/2026", "descripcion": "PAGO PROVEEDOR NDI", "cargo": "1,160.00", "saldo": "48,000.00"},
    ])
    leido_roto = banco.leer_estado_bancario("roto.pdf", roto)
    revisar(leido_roto["cuadre_saldo"]["verificable"] is True and leido_roto["cuadre_saldo"]["cuadra"] is False and leido_roto["cuadre_saldo"]["diferencias"][0]["diferencia"] == "-840.00", "un PDF con saldo que no cuadra se marca con la diferencia")


# --- nivel 2: con base de datos ---------------------------------------------

def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de banco con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_banco_"))
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import worker
    from api import aplicacion

    RFC_REC = "GHA180912Q34"
    RFC_EMI = "NDI150203K21"
    RFC_B = "BAN240516AB1"
    PWD = "Clave-Banco-2026"
    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (RFC_REC, RFC_EMI, RFC_B))

    def login(empresa: str, email: str) -> str:
        respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
        if respuesta.status_code not in (200, 201):
            raise RuntimeError(f"Login falló para {email}: {respuesta.status_code} {respuesta.text}")
        return respuesta.json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def subir_factura(token: str, nombre: str) -> None:
        datos = (FIX / nombre).read_bytes()
        respuesta = cliente.post(
            "/api/v1/archivos", files={"archivo": (nombre, datos, "application/xml")}, headers=cab(token)
        )
        if respuesta.status_code != 202:
            raise RuntimeError(f"No se pudo subir {nombre}: {respuesta.status_code} {respuesta.text}")

    def analizar(token: str, nombre: str, contenido: bytes, cuenta_id=None, mapeo=None, tipo="text/csv"):
        datos = {}
        if cuenta_id:
            datos["cuenta_id"] = cuenta_id
        if mapeo is not None:
            datos["mapeo"] = json.dumps(mapeo)
        return cliente.post(
            "/api/v1/banco/estados/analizar",
            files={"archivo": (nombre, contenido, tipo)}, data=datos, headers=cab(token),
        )

    def importar(token: str, nombre: str, contenido: bytes, cuenta_id: str, mapeo=None, tipo="text/csv"):
        datos = {"cuenta_id": cuenta_id}
        if mapeo is not None:
            datos["mapeo"] = json.dumps(mapeo)
        return cliente.post(
            "/api/v1/banco/estados",
            files={"archivo": (nombre, contenido, tipo)}, data=datos, headers=cab(token),
        )

    def movimientos(token: str, **params) -> dict:
        respuesta = cliente.get("/api/v1/banco/movimientos", params={"limite": 500, **params}, headers=cab(token))
        if respuesta.status_code != 200:
            raise RuntimeError(f"Movimientos falló: {respuesta.status_code} {respuesta.text}")
        return respuesta.json()

    def reporte(token: str, mes: int, anio: int = 2026, cuenta_id=None) -> dict:
        params = {"anio": anio, "mes": mes}
        if cuenta_id:
            params["cuenta_id"] = cuenta_id
        respuesta = cliente.get("/api/v1/banco/conciliacion", params=params, headers=cab(token))
        if respuesta.status_code != 200:
            raise RuntimeError(f"Reporte falló: {respuesta.status_code} {respuesta.text}")
        return respuesta.json()

    def libro_iva(token: str, mes: int = 11) -> dict:
        respuesta = cliente.get("/api/v1/iva/libro", params={"anio": 2026, "mes": mes}, headers=cab(token))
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
    rec_id = api_cli.crear_empresa("Receptora GHA", RFC_REC)
    emi_id = api_cli.crear_empresa("Emisora NDI", RFC_EMI)
    api_cli.crear_empresa("Banco Ajeno", RFC_B)
    api_cli.crear_usuario(RFC_REC, "admin@rec.mx", "Admin Receptora", "administrador", PWD)
    api_cli.crear_usuario(RFC_REC, "fiscal@rec.mx", "Fiscal Receptora", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_REC, "auditor@rec.mx", "Auditor Receptora", "auditor", PWD)
    api_cli.crear_usuario(RFC_REC, "captura@rec.mx", "Captura Receptora", "capturista", PWD)
    api_cli.crear_usuario(RFC_EMI, "admin@emi.mx", "Admin Emisora", "administrador", PWD)
    api_cli.crear_usuario(RFC_B, "admin@b.mx", "Admin Ajeno", "administrador", PWD)
    tok_admin = login(RFC_REC, "admin@rec.mx")
    tok_fiscal = login(RFC_REC, "fiscal@rec.mx")
    tok_auditor = login(RFC_REC, "auditor@rec.mx")
    tok_captura = login(RFC_REC, "captura@rec.mx")
    tok_emi = login(RFC_EMI, "admin@emi.mx")
    tok_b = login(RFC_B, "admin@b.mx")

    try:
        for nombre in (
            "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "06_nota_credito_sin_relacion.xml",
            "07_sin_timbre.xml", "09_ppd_factura.xml", "10_otro_receptor.xml",
            "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "16_clave_fuera_catalogo.xml",
        ):
            subir_factura(tok_emi, nombre)
        for nombre in (
            "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml",
            "04_retenciones_honorarios.xml", "05_usd_sin_tipo_cambio.xml",
            "06_nota_credito_sin_relacion.xml", "08_rep_pago.xml", "09_ppd_factura.xml",
            "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "15_rep_saldo_mal.xml",
            "16_clave_fuera_catalogo.xml",
        ):
            subir_factura(tok_admin, nombre)
        procesados_emi = worker.procesar_todos(tenant_id=emi_id, limite=100)
        procesados_rec = worker.procesar_todos(tenant_id=rec_id, limite=100)
        revisar(len(procesados_emi) == 9 and all(p["estado"] == "terminado" for p in procesados_emi), "el worker procesa los XML de la emisora")
        revisar(len(procesados_rec) == 12 and all(p["estado"] == "terminado" for p in procesados_rec), "el worker procesa los XML y REP de la receptora")

        print("Cuentas bancarias y permisos")
        revisar(cliente.get("/api/v1/banco/cuentas").status_code == 401, "sin sesión, listar cuentas responde 401")
        r = cliente.post("/api/v1/banco/cuentas", json={"banco": "BBVA", "cuenta": "0123456789"}, headers=cab(tok_captura))
        revisar(r.status_code == 403, "un capturista no crea cuentas bancarias")
        r = cliente.post(
            "/api/v1/banco/cuentas",
            json={"banco": "BBVA", "nombre": "Operativa", "cuenta": "0123456789", "clabe": "123", "moneda": "MXN"},
            headers=cab(tok_fiscal),
        )
        revisar(r.status_code == 400, "una CLABE que no tiene 18 dígitos se rechaza")
        r = cliente.post(
            "/api/v1/banco/cuentas",
            json={"banco": "BBVA", "nombre": "Operativa", "cuenta": "0123456789", "clabe": "012180001234567890", "moneda": "MXN"},
            headers=cab(tok_fiscal),
        )
        revisar(r.status_code == 201 and r.json()["cuenta"]["moneda"] == "MXN" and r.json()["cuenta"]["mapeo"] is None, "el fiscalista crea la cuenta operativa en MXN")
        cuenta_mxn = r.json()["cuenta"]["id"]
        r = cliente.post(
            "/api/v1/banco/cuentas",
            json={"banco": "BBVA", "nombre": "Operativa 2", "cuenta": "0123456789", "moneda": "MXN"},
            headers=cab(tok_admin),
        )
        revisar(r.status_code == 409, "no se duplica la misma cuenta en el mismo banco")
        r = cliente.post(
            "/api/v1/banco/cuentas",
            json={"banco": "BBVA", "nombre": "Dólares", "cuenta": "9876543210", "moneda": "USD"},
            headers=cab(tok_admin),
        )
        revisar(r.status_code == 201 and r.json()["cuenta"]["moneda"] == "USD", "el administrador crea la cuenta en dólares")
        cuenta_usd = r.json()["cuenta"]["id"]
        r = cliente.put(f"/api/v1/banco/cuentas/{cuenta_usd}/mapeo", json={"mapeo": {"columnas": {"descripcion": "Mov"}}}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400, "un mapeo sin columna de fecha se rechaza")
        r = cliente.put(f"/api/v1/banco/cuentas/{cuenta_usd}/mapeo", json={"mapeo": MAPEO_USD}, headers=cab(tok_captura))
        revisar(r.status_code == 403, "un capturista no guarda mapeos")
        r = cliente.put(f"/api/v1/banco/cuentas/{cuenta_usd}/mapeo", json={"mapeo": MAPEO_USD}, headers=cab(tok_fiscal))
        revisar(r.status_code == 200 and r.json()["cuenta"]["mapeo"]["columnas"]["monto"] == "Cuánto", "el mapeo de columnas queda guardado en la cuenta en dólares")
        r = cliente.get("/api/v1/banco/cuentas", headers=cab(tok_auditor))
        revisar(r.status_code == 200 and len(r.json()["cuentas"]) == 2, "el auditor ve las dos cuentas de su empresa")
        r = cliente.get("/api/v1/banco/cuentas", headers=cab(tok_b))
        revisar(r.status_code == 200 and r.json()["cuentas"] == [], "otra empresa no ve cuentas ajenas")
        r = cliente.put(f"/api/v1/banco/cuentas/{cuenta_usd}/mapeo", json={"mapeo": MAPEO_USD}, headers=cab(tok_b))
        revisar(r.status_code == 404, "otra empresa no puede cambiar el mapeo de una cuenta ajena")

        print("Vista previa del estado de cuenta (sin guardar)")
        r = analizar(tok_fiscal, "ESTADO_NOV.csv", CSV_NOV, cuenta_id=cuenta_mxn)
        revisar(r.status_code == 200, "el fiscalista analiza el CSV de noviembre")
        vp = r.json().get("vista_previa", {})
        revisar(vp.get("total_movimientos") == 10 and len(vp.get("movimientos", [])) == 10, "la vista previa muestra 10 movimientos")
        revisar(vp.get("filas_leidas") == 11 and vp.get("filas_omitidas") == 0, "lee 11 filas y consume el saldo anterior")
        revisar(vp.get("periodo_desde") == "2026-11-20" and vp.get("periodo_hasta") == "2026-11-30", "periodo del 20 al 30 de noviembre")
        revisar(vp.get("saldo_inicial") == "50000.00" and vp.get("saldo_final") == "32246.66", "saldo inicial 50,000.00 y final 32,246.66")
        revisar(vp.get("total_cargos") == "29753.34" and vp.get("total_abonos") == "12000.00", "totales de cargos y abonos al centavo")
        cuadre_vp = vp.get("cuadre_saldo", {})
        revisar(cuadre_vp.get("verificable") is True and cuadre_vp.get("cuadra") is True and cuadre_vp.get("saldo_inicial_origen") == "archivo", "la cadena de saldos del CSV cuadra")
        revisar(cuadre_vp.get("saldo_final") == "32246.66" and cuadre_vp.get("saldo_final_esperado") == "32246.66", "saldo final igual al esperado")
        columnas = vp.get("columnas", {})
        revisar({"fecha", "descripcion", "referencia", "cargo", "abono", "saldo"} <= set(columnas), "se reconocen las columnas por alias")
        primero_vp = vp.get("movimientos", [{}])[0]
        revisar(primero_vp.get("fecha") == "2026-11-20" and primero_vp.get("tipo") == "cargo" and primero_vp.get("importe") == "1160.00", "primer movimiento leído con fecha, tipo e importe")

        filas_xlsx = [["ESTADO DE CUENTA BBVA"], ["Cuenta: 0123456789", "", "Moneda: MXN"], []] + [
            ["FECHA", "DESCRIPCION", "REFERENCIA", "CARGO", "ABONO", "SALDO"] if i == 0 else fila
            for i, fila in enumerate(FILAS_NOV)
        ]
        r = analizar(tok_admin, "ESTADO_NOV.xlsx", _xlsx(filas_xlsx), cuenta_id=cuenta_mxn, tipo="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        vp_xlsx = r.json().get("vista_previa", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and vp_xlsx.get("formato") == "xlsx" and vp_xlsx.get("fila_cabecera") == 4, "analiza el Excel con títulos arriba y encabezado en la fila 4")
        revisar(vp_xlsx.get("total_movimientos") == 10 and vp_xlsx.get("saldo_final") == "32246.66" and vp_xlsx.get("cuadre_saldo", {}).get("cuadra") is True, "el Excel da los mismos 10 movimientos y cuadra")

        r = analizar(tok_fiscal, "ESTADO_NOV.pdf", b"%PDF-1.4\ncontenido de prueba\n", cuenta_id=cuenta_mxn, tipo="application/pdf")
        revisar(r.status_code == 400 and "PDF" in r.json().get("detail", ""), "un estado de cuenta en PDF se rechaza con explicación")
        r = analizar(tok_captura, "ESTADO_NOV.csv", CSV_NOV, cuenta_id=cuenta_mxn)
        revisar(r.status_code == 403, "un capturista no analiza estados de cuenta")
        r = analizar(tok_b, "ESTADO_NOV.csv", CSV_NOV, cuenta_id=cuenta_mxn)
        revisar(r.status_code == 404, "otra empresa no analiza contra una cuenta ajena")
        revisar(movimientos(tok_admin)["total"] == 0, "la vista previa no guarda movimientos")

        print("Importación de noviembre en MXN y conciliación automática")
        r = importar(tok_fiscal, "ESTADO_NOV.csv", CSV_NOV, cuenta_mxn)
        revisar(r.status_code == 201, "el fiscalista importa el estado de noviembre")
        imp = r.json()
        ext_nov = imp.get("extracto", {})
        revisar(imp.get("duplicado") is False and ext_nov.get("movimientos_nuevos") == 10 and ext_nov.get("movimientos_duplicados") == 0, "se guardan 10 movimientos nuevos y ningún duplicado")
        revisar(ext_nov.get("moneda") == "MXN" and ext_nov.get("saldo_final") == "32246.66" and ext_nov.get("cuadre_saldo", {}).get("cuadra") is True, "el extracto queda en MXN, con saldo final y cuadre correcto")
        auto = imp.get("auto_conciliacion", {})
        revisar(auto.get("conciliados") == 5 and auto.get("ambiguos") == 1, "la conciliación automática enlaza 5 movimientos y deja 1 ambiguo")
        objetivos_auto = {d["objetivo_uuid"] for d in auto.get("detalle", [])}
        revisar(objetivos_auto == {UUID_01, UUID_02, UUID_03, UUID_REP_09, UUID_REP_14}, "los 5 enlaces son las facturas 01, 02, 03 y los dos REP")
        revisar(all(d["objetivo_uuid"] not in (UUID_13, UUID_16) for d in auto.get("detalle", [])), "el pago de 1,160.00 del día 30 no se asigna a ciegas entre dos facturas")

        r = importar(tok_fiscal, "ESTADO_NOV.csv", CSV_NOV, cuenta_mxn)
        imp2 = r.json()
        revisar(r.status_code == 201 and imp2.get("duplicado") is True and imp2.get("extracto", {}).get("id") == ext_nov.get("id"), "reimportar el mismo archivo devuelve el extracto existente como duplicado")
        revisar(imp2.get("auto_conciliacion", {}).get("conciliados") == 0 and imp2.get("auto_conciliacion", {}).get("ambiguos") == 1, "la reimportación no duplica enlaces ni movimientos")
        revisar(movimientos(tok_admin, cuenta_id=cuenta_mxn)["total"] == 10, "siguen existiendo exactamente 10 movimientos en la cuenta")

        r = importar(tok_admin, "ARCHIVO_RARO.csv", CSV_USD, cuenta_mxn)
        revisar(r.status_code == 400 and "encabezados" in r.json().get("detail", ""), "subir un formato desconocido a una cuenta sin mapeo se rechaza con motivo")
        r = importar(tok_captura, "ESTADO_NOV.csv", CSV_NOV, cuenta_mxn)
        revisar(r.status_code == 403, "un capturista no importa estados de cuenta")
        r = importar(tok_b, "ESTADO_NOV.csv", CSV_NOV, cuenta_mxn)
        revisar(r.status_code == 404, "otra empresa no importa en una cuenta ajena")

        print("Movimientos conciliados y sin conciliar")
        conciliados_mxn = movimientos(tok_admin, cuenta_id=cuenta_mxn, estado="conciliado")
        revisar(conciliados_mxn["total"] == 5 and all(m["conciliacion"] for m in conciliados_mxn["movimientos"]), "la cuenta MXN tiene 5 movimientos conciliados")
        revisar(all(m["conciliacion"]["origen"] == "automatica" and m["conciliacion"]["diferencia"] == "0.00" for m in conciliados_mxn["movimientos"]), "los 5 enlaces automáticos son al centavo")
        pago_10k = next((m for m in conciliados_mxn["movimientos"] if m["importe"] == "10000.00"), None)
        revisar(pago_10k is not None and pago_10k["conciliacion"]["tipo_objetivo"] == "rep" and pago_10k["conciliacion"]["objetivo"]["uuid"] == UUID_REP_09, "el cargo de 10,000.00 abre al REP 88888888")
        revisar(pago_10k is not None and pago_10k["conciliacion"]["objetivo"]["direccion"] == "pago" and pago_10k["conciliacion"]["objetivo"]["contraparte_rfc"] == RFC_EMI and pago_10k["conciliacion"]["objetivo"]["contraparte_nombre"] == "NUBE DIGITAL SA DE CV", "el REP muestra dirección de pago, RFC y nombre del proveedor")
        revisar(pago_10k is not None and pago_10k["conciliacion"]["objetivo"]["facturas"][0]["factura_uuid"] == UUID_09 and pago_10k["conciliacion"]["objetivo"]["facturas"][0]["imp_pagado"] == "10000.00", "el REP abre a la factura 09 y su importe pagado")
        pago_1160 = next((m for m in conciliados_mxn["movimientos"] if m["fecha"] == "2026-11-20" and m["importe"] == "1160.00"), None)
        revisar(pago_1160 is not None and pago_1160["conciliacion"]["tipo_objetivo"] == "factura" and pago_1160["conciliacion"]["objetivo"]["uuid"] == UUID_01, "el cargo de 1,160.00 del día 20 abre a la factura 01")
        revisar(pago_1160 is not None and pago_1160["conciliacion"]["objetivo"]["direccion"] == "pago" and pago_1160["conciliacion"]["objetivo"]["moneda"] == "MXN", "la factura 01 queda como recibida en MXN")
        pendientes_mxn = movimientos(tok_admin, cuenta_id=cuenta_mxn, estado="sin_conciliar")
        revisar(pendientes_mxn["total"] == 5 and all(m["conciliacion"] is None for m in pendientes_mxn["movimientos"]), "quedan 5 movimientos sin conciliar")
        importes_pendientes = sorted(m["importe"] for m in pendientes_mxn["movimientos"])
        revisar(importes_pendientes == ["1160.00", "12000.00", "300.00", "450.00", "9533.34"], "pendientes: 1,160.00 ambiguo, 12,000.00, 300.00, 450.00 y 9,533.34")
        revisar(cliente.get("/api/v1/banco/movimientos", params={"estado": "otro"}, headers=cab(tok_admin)).status_code == 400, "un estado de filtro inválido se rechaza")
        revisar(cliente.get("/api/v1/banco/movimientos").status_code == 401, "sin sesión, listar movimientos responde 401")
        revisar(movimientos(tok_b)["total"] == 0, "otra empresa no ve movimientos ajenos")
        revisar(cliente.get("/api/v1/banco/conciliacion", params={"anio": 2026, "mes": 11}, headers=cab(tok_b)).json()["resumen"]["movimientos"] == 0, "otra empresa no ve movimientos en su reporte")

        print("Importación en dólares con mapeo guardado")
        r = importar(tok_admin, "ESTADO_USD.csv", CSV_USD, cuenta_usd)
        imp_usd = r.json() if r.status_code == 201 else {}
        ext_usd = imp_usd.get("extracto", {})
        revisar(r.status_code == 201 and ext_usd.get("movimientos_nuevos") == 3 and ext_usd.get("moneda") == "USD", "importa 3 movimientos en la cuenta en dólares")
        revisar(ext_usd.get("cuadre_saldo", {}).get("cuadra") is True and ext_usd.get("cuadre_saldo", {}).get("saldo_inicial_origen") == "calculado" and ext_usd.get("saldo_inicial") == "5000.00", "el extracto en dólares cuadra con saldo inicial calculado de 5,000.00")
        auto_usd = imp_usd.get("auto_conciliacion", {})
        revisar(auto_usd.get("conciliados") == 1 and auto_usd.get("ambiguos") == 1 and auto_usd.get("detalle", [{}])[0].get("objetivo_uuid") == UUID_05, "el cargo de 1,160.00 USD concilia con la factura 05; el ambiguo MXN sigue pendiente")
        movs_usd = movimientos(tok_admin, cuenta_id=cuenta_usd)
        revisar(movs_usd["total"] == 3 and movs_usd["movimientos"][0]["moneda"] == "USD", "la cuenta en dólares muestra sus 3 movimientos en USD")

        print("Reporte de noviembre (todas las cuentas)")
        rep = reporte(tok_auditor, 11)
        res = rep["resumen"]
        revisar(res["movimientos"] == 13 and res["conciliados"] == 6 and res["sin_conciliar"] == 7, "resumen: 13 movimientos, 6 conciliados y 7 sin conciliar")
        mxn = res["por_moneda"].get("MXN", {})
        usd = res["por_moneda"].get("USD", {})
        revisar(mxn.get("cargos") == {"count": 9, "importe": "29753.34"} and mxn.get("abonos") == {"count": 1, "importe": "12000.00"}, "MXN: 9 cargos por 29,753.34 y 1 abono por 12,000.00")
        revisar(mxn.get("conciliados") == 5 and mxn.get("sin_conciliar") == 5 and mxn.get("conciliados_importe") == "18310.00" and mxn.get("sin_conciliar_importe") == "23443.34", "MXN: conciliados 18,310.00 y sin conciliar 23,443.34")
        revisar(mxn.get("diferencia_absoluta") == "0.00" and mxn.get("conciliado_al_centavo") is True, "MXN: conciliado al centavo")
        revisar(usd.get("cargos") == {"count": 2, "importe": "1170.00"} and usd.get("abonos") == {"count": 1, "importe": "500.00"}, "USD: 2 cargos por 1,170.00 y 1 abono por 500.00")
        revisar(usd.get("conciliados") == 1 and usd.get("sin_conciliar") == 2 and usd.get("conciliados_importe") == "1160.00" and usd.get("sin_conciliar_importe") == "510.00", "USD: conciliados 1,160.00 y sin conciliar 510.00")
        revisar(len(rep["conciliados"]) == 6 and all(c["conciliacion"]["objetivo"] is not None for c in rep["conciliados"]), "cada conciliado del reporte abre a su factura o REP")
        revisar(all(c["conciliacion"]["diferencia"] == "0.00" for c in rep["conciliados"]), "todos los conciliados están al centavo")

        ambiguo = next((s for s in rep["sin_conciliar"] if s["movimiento"]["fecha"] == "2026-11-30" and s["movimiento"]["importe"] == "1160.00"), None)
        revisar(ambiguo is not None and len(ambiguo["sugerencias"]) == 2, "el pago ambiguo de 1,160.00 trae dos sugerencias")
        sugerencias = {s["objetivo_uuid"]: s for s in (ambiguo or {}).get("sugerencias", [])}
        revisar(set(sugerencias) == {UUID_13, UUID_16}, "las sugerencias son las facturas 13 y 16")
        revisar(all(s["coincide_importe"] is True and "importe_y_fecha" in s["motivos"] and s["tipo_objetivo"] == "factura" for s in sugerencias.values()), "las dos sugerencias coinciden en importe y fecha y son facturas PUE")
        casi = next((s for s in rep["sin_conciliar"] if s["movimiento"]["importe"] == "9533.34"), None)
        revisar(casi is not None and casi["sugerencias"] == [], "un cargo con un centavo de diferencia no genera sugerencia automática")
        abono = next((s for s in rep["sin_conciliar"] if s["movimiento"]["importe"] == "12000.00"), None)
        revisar(abono is not None and abono["movimiento"]["tipo"] == "abono" and abono["sugerencias"] == [], "un abono no se sugiere contra facturas recibidas")
        comision = next((s for s in rep["sin_conciliar"] if s["movimiento"]["importe"] == "300.00"), None)
        revisar(comision is not None and comision["sugerencias"] == [], "una comisión bancaria no tiene sugerencias")

        revisar(rep["rep_sin_respaldo"] == [], "los dos REP del mes tienen respaldo bancario, así que no hay REP sin respaldo")
        sin_respaldo = {f["uuid"]: f for f in rep["facturas_pue_sin_respaldo"]}
        revisar(set(sin_respaldo) == {UUID_04, UUID_13, UUID_16}, "quedan 3 facturas PUE sin respaldo: 04, 13 y 16")
        revisar(sin_respaldo.get(UUID_04, {}).get("importe") == "9533.33" and sin_respaldo.get(UUID_04, {}).get("movimientos_parecidos") == [], "la factura 04 no tiene movimiento parecido porque el cargo difiere en un centavo")
        revisar(len(sin_respaldo.get(UUID_13, {}).get("movimientos_parecidos", [])) == 1 and len(sin_respaldo.get(UUID_16, {}).get("movimientos_parecidos", [])) == 1, "las facturas 13 y 16 señalan el cargo ambiguo de 1,160.00 como posible pago")
        revisar(sin_respaldo.get(UUID_16, {}).get("direccion") == "pago" and sin_respaldo.get(UUID_16, {}).get("metodo_pago") == "PUE", "las facturas sin respaldo indican dirección y método PUE")
        revisar(len(rep["estados"]) == 2 and rep["estados_con_diferencia_saldo"] == [], "el reporte lista los dos extractos del mes y ninguno tiene diferencia de saldo")
        revisar("no un error" in rep["nota_facturas_pue"], "el reporte aclara que una factura PUE sin movimiento es una señal para revisar")

        rep_usd = reporte(tok_admin, 11, cuenta_id=cuenta_usd)
        revisar(len(rep_usd["cuentas"]) == 1 and rep_usd["cuentas"][0]["moneda"] == "USD" and set(rep_usd["resumen"]["por_moneda"]) == {"USD"}, "el reporte filtrado por cuenta en dólares solo trae esa cuenta y su moneda")
        revisar(rep_usd["resumen"]["movimientos"] == 3 and rep_usd["resumen"]["conciliados"] == 1, "el reporte por cuenta en dólares cuenta 3 movimientos y 1 conciliado")
        rep_oct = reporte(tok_admin, 10)
        revisar(rep_oct["resumen"]["movimientos"] == 0 and rep_oct["resumen"]["conciliados"] == 0 and rep_oct["rep_sin_respaldo"] == [] and rep_oct["facturas_pue_sin_respaldo"] == [] and rep_oct["estados"] == [], "octubre está vacío y sin pendientes")
        revisar(cliente.get("/api/v1/banco/conciliacion", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión, el reporte responde 401")
        revisar(cliente.get("/api/v1/banco/conciliacion", params={"anio": 2026, "mes": 13}, headers=cab(tok_admin)).status_code in (400, 422), "un mes inválido se rechaza")

        print("Documentos para la conciliación manual (claves SAT y buscador)")
        revisar(cliente.get("/api/v1/banco/documentos").status_code == 401, "sin sesión, el catálogo de documentos responde 401")
        revisar(cliente.get("/api/v1/banco/documentos", params={"tipo": "otro"}, headers=cab(tok_admin)).status_code == 400, "un tipo de documento inválido se rechaza")
        revisar(cliente.get("/api/v1/banco/documentos", params={"direccion": "otro"}, headers=cab(tok_admin)).status_code == 400, "una dirección inválida se rechaza")
        docs_rec = cliente.get("/api/v1/banco/documentos", params={"limite": 500}, headers=cab(tok_admin)).json()
        revisar(docs_rec["total"] == 11 and len(docs_rec["documentos"]) == 11, "la receptora ve 9 facturas de ingreso y 2 REP en el catálogo")
        doc01 = next((d for d in docs_rec["documentos"] if d["objetivo_uuid"] == UUID_01 and d["tipo_objetivo"] == "factura"), None)
        revisar(
            doc01 is not None and doc01["direccion"] == "pago" and doc01["metodo_pago"] == "PUE"
            and doc01["metodo_pago_desc"] == "Pago en una sola exhibición" and doc01["forma_pago"] == "03"
            and doc01["forma_pago_desc"] == "Transferencia electrónica de fondos",
            "la factura 01 trae método PUE y forma 03 con su descripción del SAT",
        )
        revisar(
            doc01 is not None and doc01.get("uso_cfdi") == "G03" and doc01.get("uso_cfdi_desc") == "Gastos en general"
            and doc01.get("regimen_emisor") == "601" and doc01.get("regimen_receptor") == "601"
            and doc01.get("regimen_emisor_desc") == "General de Ley Personas Morales"
            and doc01.get("exportacion") == "01" and doc01.get("exportacion_desc") == "No aplica",
            "la factura 01 trae uso de CFDI, regímenes y exportación con su descripción",
        )
        revisar(
            doc01 is not None and doc01.get("contraparte_rfc") == RFC_EMI
            and doc01.get("contraparte_nombre") == "NUBE DIGITAL SA DE CV"
            and doc01.get("conciliado") is True and (doc01.get("conciliacion") or {}).get("movimiento_id")
            and doc01.get("conciliacion", {}).get("importe") == "1160.00",
            "la factura 01 trae contraparte, aparece conciliada y muestra su movimiento",
        )
        c01 = (doc01 or {}).get("conceptos", [{}])[0]
        revisar(
            c01.get("clave_prod_serv") == "81111500" and c01.get("clave_unidad") == "E48"
            and c01.get("objeto_imp") == "02" and c01.get("objeto_imp_desc") == "Sí objeto de impuesto"
            and "Licencia" in c01.get("descripcion", "") and c01.get("cantidad") == "8" and c01.get("importe") == "1000.00",
            "el concepto trae clave SAT, unidad, objeto de impuesto, cantidad e importe",
        )
        doc_ppd = next((d for d in docs_rec["documentos"] if d["objetivo_uuid"] == UUID_09 and d["tipo_objetivo"] == "factura"), None)
        revisar(
            doc_ppd is not None and doc_ppd["elegible"] is False and "PPD" in doc_ppd["motivo_no_elegible"]
            and doc_ppd["metodo_pago"] == "PPD" and doc_ppd["forma_pago"] == "99"
            and doc_ppd["forma_pago_desc"] == "Por definir",
            "una factura PPD se muestra con su motivo para no conciliarse directo",
        )
        doc_rep = next((d for d in docs_rec["documentos"] if d["objetivo_uuid"] == UUID_REP_09 and d["tipo_objetivo"] == "rep"), None)
        revisar(
            doc_rep is not None and doc_rep["direccion"] == "pago" and doc_rep["tipo_comprobante"] == "P"
            and doc_rep["tipo_comprobante_desc"] == "Pago" and doc_rep["contraparte_nombre"] == "NUBE DIGITAL SA DE CV"
            and doc_rep["conciliado"] is True and doc_rep.get("forma_pago") == "03"
            and doc_rep["forma_pago_desc"] == "Transferencia electrónica de fondos",
            "el REP trae comprobante Pago, contraparte, forma de pago y enlace",
        )
        revisar(
            len(doc_rep["doctos"]) == 1 and doc_rep["doctos"][0]["uuid_factura"] == UUID_09
            and doc_rep["doctos"][0]["num_parcialidad"] == 1 and doc_rep["doctos"][0]["imp_pagado"] == "10000.00"
            and doc_rep["doctos"][0]["saldo_insoluto"] == "13200.00",
            "el REP abre su documento relacionado con parcialidad, importe pagado y saldo insoluto",
        )
        disponibles = cliente.get("/api/v1/banco/documentos", params={"disponible": "true", "tipo": "factura"}, headers=cab(tok_admin)).json()
        revisar(
            {d["objetivo_uuid"] for d in disponibles["documentos"]} == {UUID_04, UUID_13, UUID_16}
            and all(d["elegible"] is True and d["conciliado"] is False for d in disponibles["documentos"]),
            "disponible=true excluye conciliadas, PPD y canceladas: quedan 04, 13 y 16",
        )
        cobrables = cliente.get("/api/v1/banco/documentos", params={"direccion": "cobro", "disponible": "true"}, headers=cab(tok_emi)).json()
        cobro01 = next((d for d in cobrables["documentos"] if d["objetivo_uuid"] == UUID_01), None)
        revisar(
            cobrables["total"] > 0 and all(d["direccion"] == "cobro" and d["elegible"] and not d["conciliado"] for d in cobrables["documentos"])
            and cobro01 is not None and cobro01["contraparte_rfc"] == RFC_REC and cobro01["contraparte_nombre"] == "GRUPO HALCON SA DE CV",
            "la emisora ve sus facturas de cobro con el nombre del receptor y solo las disponibles",
        )
        busq_concepto = cliente.get("/api/v1/banco/documentos", params={"texto": "licencia anual"}, headers=cab(tok_admin)).json()
        revisar(
            any(d["objetivo_uuid"] == UUID_01 for d in busq_concepto["documentos"])
            and all(d["tipo_objetivo"] == "factura" for d in busq_concepto["documentos"]),
            "el buscador de documentos encuentra por la descripción del concepto",
        )
        busq_uuid = cliente.get("/api/v1/banco/documentos", params={"texto": "eeeeeeee"}, headers=cab(tok_admin)).json()
        revisar([d["objetivo_uuid"] for d in busq_uuid["documentos"]] == [UUID_16], "el buscador de documentos encuentra por el UUID")
        docs_b = cliente.get("/api/v1/banco/documentos", headers=cab(tok_b)).json()
        revisar(docs_b["total"] == 0 and docs_b["documentos"] == [], "otra empresa no ve documentos ajenos")
        mov_ndi = cliente.get("/api/v1/banco/movimientos", params={"texto": "NDI"}, headers=cab(tok_admin)).json()
        revisar(
            mov_ndi["total"] == 5 and {"1150.00", "1160.00"} <= {m["importe"] for m in mov_ndi["movimientos"]}
            and all("NDI" in m["descripcion"] for m in mov_ndi["movimientos"]),
            "el buscador del estado de cuenta filtra movimientos por descripción",
        )
        mov_ref = cliente.get("/api/v1/banco/movimientos", params={"texto": "ATM-1"}, headers=cab(tok_admin)).json()
        revisar(mov_ref["total"] == 1 and mov_ref["movimientos"][0]["descripcion"] == "RETIRO CAJERO", "el buscador del estado de cuenta encuentra por referencia")
        mov_importe = cliente.get("/api/v1/banco/movimientos", params={"texto": "9533.34"}, headers=cab(tok_admin)).json()
        revisar(mov_importe["total"] == 1 and mov_importe["movimientos"][0]["importe"] == "9533.34", "el buscador del estado de cuenta encuentra por importe")

        print("Conciliación manual y desconciliación")
        movs = movimientos(tok_admin)["movimientos"]
        por_clave = {(m["fecha"], m["tipo"], m["importe"]): m for m in movs}
        mov_9533 = por_clave[("2026-11-23", "cargo", "9533.34")]
        mov_1160_30 = por_clave[("2026-11-30", "cargo", "1160.00")]
        mov_300 = por_clave[("2026-11-26", "cargo", "300.00")]
        mov_12000 = por_clave[("2026-11-28", "abono", "12000.00")]
        mov_5000 = por_clave[("2026-11-26", "cargo", "5000.00")]
        mov_usd_10 = por_clave[("2026-11-24", "cargo", "10.00")]
        mov_1160_20 = por_clave[("2026-11-20", "cargo", "1160.00")]
        mov_450 = por_clave[("2026-11-30", "cargo", "450.00")]

        url_conciliar = f"/api/v1/banco/movimientos/{mov_1160_30['id']}/conciliar"
        revisar(cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_captura)).status_code == 403, "un capturista no concilia manualmente")
        revisar(cliente.post(f"/api/v1/banco/movimientos/{uuid4()}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_fiscal)).status_code == 404, "un movimiento inexistente responde 404")
        revisar(cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_b)).status_code == 404, "otra empresa no concilia movimientos ajenos")
        revisar(cliente.post(url_conciliar, json={"tipo_objetivo": "raro", "objetivo_uuid": UUID_13}, headers=cab(tok_fiscal)).status_code in (400, 422), "un tipo de objetivo inventado se rechaza")
        revisar(cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": "corto"}, headers=cab(tok_fiscal)).status_code in (400, 422), "un UUID demasiado corto se rechaza")
        r = cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_09}, headers=cab(tok_fiscal))
        revisar(r.status_code == 409 and "PPD" in r.json().get("detail", ""), "una factura PPD no se concilia directo contra el banco: pide su REP")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_300['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_09}, headers=cab(tok_fiscal))
        revisar(r.status_code == 409 and "PPD" in r.json().get("detail", ""), "ni siquiera desde otro cargo se enlaza una PPD sin su REP")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_300['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": str(uuid4())}, headers=cab(tok_fiscal))
        revisar(r.status_code == 404, "una factura que no existe responde 404")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_12000['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_16}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "recibida" in r.json().get("detail", ""), "un abono no se puede enlazar a una factura recibida")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_usd_10['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_16}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "moneda" in r.json().get("detail", "").lower(), "no se enlazan documentos de distinta moneda")

        r = cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_fiscal))
        manual = r.json().get("conciliacion", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and manual.get("origen") == "manual" and manual.get("diferencia") == "0.00", "el fiscalista concilia a mano el pago ambiguo con la factura 13, al centavo")
        revisar(manual.get("importe_objetivo") == "1160.00" and manual.get("importe_movimiento") == "1160.00" and manual.get("objetivo") == {"tipo": "factura", "uuid": UUID_13}, "la conciliación manual devuelve importes y objetivo")
        revisar(cliente.post(url_conciliar, json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_16}, headers=cab(tok_fiscal)).status_code == 409, "un movimiento ya conciliado no se reasigna sin desconciliar")
        revisar(cliente.post(f"/api/v1/banco/movimientos/{mov_450['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_fiscal)).status_code == 409, "una factura ya respaldada por un movimiento no se enlaza a otro")

        r = cliente.post(f"/api/v1/banco/movimientos/{mov_9533['id']}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_04}, headers=cab(tok_admin))
        manual_dif = r.json().get("conciliacion", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and manual_dif.get("diferencia") == "-0.01" and manual_dif.get("importe_objetivo") == "9533.33" and manual_dif.get("importe_movimiento") == "9533.34", "conciliar a mano un cargo con un centavo de menos registra diferencia -0.01")

        rep2 = reporte(tok_admin, 11)
        mxn2 = rep2["resumen"]["por_moneda"]["MXN"]
        revisar(rep2["resumen"]["conciliados"] == 8 and rep2["resumen"]["sin_conciliar"] == 5, "tras dos enlaces manuales: 8 conciliados y 5 sin conciliar")
        revisar(mxn2["conciliados"] == 7 and mxn2["sin_conciliar"] == 3 and mxn2["conciliados_importe"] == "29003.34" and mxn2["sin_conciliar_importe"] == "12750.00", "MXN: conciliados 29,003.34 y sin conciliar 12,750.00")
        revisar(mxn2["diferencia_absoluta"] == "0.01" and mxn2["conciliado_al_centavo"] is False, "la diferencia de un centavo se refleja en el reporte")
        revisar(rep2["resumen"]["por_moneda"]["USD"]["conciliado_al_centavo"] is True and rep2["resumen"]["por_moneda"]["USD"]["diferencia_absoluta"] == "0.00", "la cuenta en dólares sigue conciliada al centavo")
        revisar({f["uuid"] for f in rep2["facturas_pue_sin_respaldo"]} == {UUID_16}, "al conciliar 04 y 13, solo la factura 16 queda sin respaldo")
        entrada_dif = next((c for c in rep2["conciliados"] if c["movimiento"]["id"] == mov_9533["id"]), None)
        revisar(entrada_dif is not None and entrada_dif["conciliacion"]["diferencia"] == "-0.01" and entrada_dif["conciliacion"]["origen"] == "manual", "el conciliado con diferencia muestra -0.01 y origen manual")

        revisar(cliente.delete(url_conciliar.replace(mov_1160_30["id"], mov_9533["id"]), headers=cab(tok_captura)).status_code == 403, "un capturista no desconciliación")
        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_9533['id']}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200 and r.json().get("ok") is True and r.json()["conciliacion_eliminada"]["tipo_objetivo"] == "factura", "el fiscalista desconciliación el cargo con diferencia")
        revisar(cliente.delete(f"/api/v1/banco/movimientos/{mov_9533['id']}/conciliar", headers=cab(tok_fiscal)).status_code == 404, "desconciliar un movimiento sin enlace responde 404")
        rep3 = reporte(tok_admin, 11)
        mxn3 = rep3["resumen"]["por_moneda"]["MXN"]
        revisar(rep3["resumen"]["conciliados"] == 7 and rep3["resumen"]["sin_conciliar"] == 6, "al desconciliar quedan 7 conciliados y 6 sin conciliar")
        revisar(mxn3["diferencia_absoluta"] == "0.00" and mxn3["conciliado_al_centavo"] is True, "al quitar el enlace con diferencia, el reporte vuelve a estar al centavo")
        revisar({f["uuid"] for f in rep3["facturas_pue_sin_respaldo"]} == {UUID_04, UUID_16}, "la factura 04 vuelve a quedar sin respaldo")

        print("Respaldo bancario en el libro de IVA")
        libro = libro_iva(tok_admin)
        filas_acc = libro["acreditable"]["filas"]
        pago_09 = next((f for f in filas_acc if f["factura_uuid"] == UUID_09 and f["origen"] == "pago_ppd"), None)
        pago_14 = next((f for f in filas_acc if f["factura_uuid"] == UUID_14 and f["origen"] == "pago_ppd"), None)
        respaldo_09 = (pago_09 or {}).get("pago", {}).get("respaldo_bancario")
        respaldo_14 = (pago_14 or {}).get("pago", {}).get("respaldo_bancario")
        revisar(
            libro["pendiente_ppd_iva"] == "1931.03"
            and Decimal(libro["acreditable"]["total_iva"]) + Decimal(libro["pendiente_pue_iva"]) == Decimal("4138.97")
            and {p["factura_uuid"] for p in libro.get("pendiente_pue", [])} == {UUID_04, UUID_16},
            "las PUE sin respaldo (04 y 16) pasan a pendiente_pue; el neto acreditable y el pendiente PPD no cambian",
        )
        revisar(isinstance(respaldo_09, dict) and respaldo_09.get("conciliado") is True and respaldo_09.get("importe_movimiento") == "10000.00" and respaldo_09.get("banco") == "BBVA" and respaldo_09.get("origen") == "automatica", "el pago PPD de 10,000.00 abre a su movimiento bancario conciliado")
        revisar(isinstance(respaldo_14, dict) and respaldo_14.get("importe_movimiento") == "5000.00" and respaldo_14.get("cuenta") == "0123456789", "el pago PPD de 5,000.00 abre a su movimiento en la cuenta operativa")
        revisar(libro["cuadre"]["ppd_pagos_con_respaldo_bancario"] == 2 and libro["cuadre"]["ppd_pagos_sin_respaldo_bancario"] == 0, "el cuadre del libro reporta 2 pagos PPD con respaldo bancario")

        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_5000['id']}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "se quita temporalmente el enlace del REP de 5,000.00")
        libro_sin = libro_iva(tok_admin)
        pago_09_sin = next((f for f in libro_sin["acreditable"]["filas"] if f["factura_uuid"] == UUID_09 and f["origen"] == "pago_ppd"), None)
        pago_14_sin = next((f for f in libro_sin["acreditable"]["filas"] if f["factura_uuid"] == UUID_14 and f["origen"] == "pago_ppd"), None)
        revisar(pago_14_sin is not None and pago_14_sin["pago"]["respaldo_bancario"] is None and pago_09_sin["pago"]["respaldo_bancario"] is not None, "sin enlace, el pago de 5,000.00 queda sin respaldo bancario y el de 10,000.00 lo conserva")
        revisar(libro_sin["cuadre"]["ppd_pagos_con_respaldo_bancario"] == 1 and libro_sin["cuadre"]["ppd_pagos_sin_respaldo_bancario"] == 1, "el cuadre reporta 1 pago PPD con respaldo y 1 sin respaldo")
        rep_sin = reporte(tok_admin, 11)
        sin_rep = rep_sin["rep_sin_respaldo"]
        revisar(len(sin_rep) == 1 and sin_rep[0]["uuid"] == UUID_REP_14 and sin_rep[0]["importe"] == "5000.00" and sin_rep[0]["direccion"] == "pago", "el reporte bancario denuncia el REP de 5,000.00 sin respaldo")
        revisar(len(sin_rep) == 1 and len(sin_rep[0]["movimientos_parecidos"]) == 1 and sin_rep[0]["movimientos_parecidos"][0]["movimiento_id"] == mov_5000["id"], "el REP sin respaldo señala el cargo de 5,000.00 como movimiento parecido")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_5000['id']}/conciliar", json={"tipo_objetivo": "rep", "objetivo_uuid": UUID_REP_14}, headers=cab(tok_fiscal))
        revisar(r.status_code == 200 and r.json()["conciliacion"]["objetivo"]["tipo"] == "rep" and r.json()["conciliacion"]["diferencia"] == "0.00", "el fiscalista enlaza manualmente el cargo con su REP")
        libro_respaldo = libro_iva(tok_admin)
        pago_14_ok = next((f for f in libro_respaldo["acreditable"]["filas"] if f["factura_uuid"] == UUID_14 and f["origen"] == "pago_ppd"), None)
        revisar(pago_14_ok is not None and isinstance(pago_14_ok["pago"]["respaldo_bancario"], dict) and pago_14_ok["pago"]["respaldo_bancario"]["origen"] == "manual", "el respaldo manual del REP aparece en el libro de IVA")
        revisar(libro_respaldo["cuadre"]["ppd_pagos_con_respaldo_bancario"] == 2 and libro_respaldo["cuadre"]["ppd_pagos_sin_respaldo_bancario"] == 0, "el libro vuelve a tener los 2 pagos PPD respaldados")
        libro_emi = libro_iva(tok_emi)
        filas_emi_acc = libro_emi["acreditable"]["filas"]
        revisar(libro_emi["acreditable"]["total_iva"] == "0.00" and all(f["pago"] is None for f in filas_emi_acc), "la emisora no ve el respaldo bancario de la receptora")

        print("Reconciliación automática a solicitud y bitácora")
        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_1160_20['id']}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "se quita el enlace automático de la factura 01")
        r = cliente.post("/api/v1/banco/conciliacion/automatica", headers=cab(tok_captura))
        revisar(r.status_code == 403, "un capturista no corre la conciliación automática")
        r = cliente.post("/api/v1/banco/conciliacion/automatica", headers=cab(tok_fiscal))
        auto2 = r.json() if r.status_code == 200 else {}
        revisar(r.status_code == 200 and auto2.get("conciliados") == 1 and auto2.get("ambiguos") == 0, "la conciliación automática a solicitud vuelve a enlazar la factura 01")
        revisar(auto2.get("detalle", [{}])[0].get("objetivo_uuid") == UUID_01, "el detalle indica que enlazó la factura 01")
        r = cliente.post("/api/v1/banco/conciliacion/automatica", headers=cab(tok_fiscal))
        revisar(r.json().get("conciliados") == 0, "correrla otra vez no duplica enlaces")

        eventos = cliente.get("/api/v1/bitacora", params={"limite": 600}, headers=cab(tok_admin)).json()["eventos"]
        nombres = {e["evento"] for e in eventos}
        requeridos = {
            "banco_cuenta_creada", "banco_mapeo_guardado", "banco_estado_importado",
            "banco_conciliacion_automatica", "banco_conciliacion_manual", "banco_conciliacion_eliminada",
        }
        revisar(requeridos <= nombres, "la bitácora registra cuentas, mapeos, importaciones y conciliaciones")

        print("Estado de diciembre con saldo roto y extracto traslapado")
        r = importar(tok_fiscal, "ESTADO_DIC.csv", CSV_DIC, cuenta_mxn)
        imp_dic = r.json() if r.status_code == 201 else {}
        ext_dic = imp_dic.get("extracto", {})
        revisar(r.status_code == 201 and ext_dic.get("movimientos_nuevos") == 2, "importa el estado de diciembre con 2 movimientos nuevos")
        cuadre_dic = ext_dic.get("cuadre_saldo", {})
        revisar(cuadre_dic.get("verificable") is True and cuadre_dic.get("cuadra") is False and len(cuadre_dic.get("diferencias", [])) == 1, "el extracto de diciembre se guarda marcado con el saldo que no cuadra")
        dif_dic = (cuadre_dic.get("diferencias") or [{}])[0]
        revisar(dif_dic.get("fila") == 3 and dif_dic.get("fecha") == "2026-12-01" and dif_dic.get("saldo_esperado") == "32046.66" and dif_dic.get("saldo_encontrado") == "32000.00" and dif_dic.get("diferencia") == "-46.66", "la diferencia de saldo señala fila, fecha, esperado, encontrado y -46.66")
        revisar(ext_dic.get("saldo_inicial") == "32246.66" and ext_dic.get("saldo_final") == "32100.00", "saldo inicial 32,246.66 y saldo final 32,100.00 en el extracto")
        revisar(imp_dic.get("auto_conciliacion", {}).get("conciliados") == 0, "diciembre no tiene coincidencias automáticas")

        rep_dic = reporte(tok_admin, 12)
        revisar(rep_dic["resumen"]["movimientos"] == 2 and rep_dic["resumen"]["conciliados"] == 0 and rep_dic["resumen"]["sin_conciliar"] == 2, "diciembre: 2 movimientos, ninguno conciliado")
        revisar(rep_dic["estados_con_diferencia_saldo"] == [ext_dic.get("id")], "el reporte de diciembre marca el extracto con saldo que no cuadra")
        revisar(len(rep_dic["estados"]) == 1 and rep_dic["rep_sin_respaldo"] == [] and rep_dic["facturas_pue_sin_respaldo"] == [], "diciembre lista su extracto y no tiene documentos pendientes")

        r = importar(tok_fiscal, "ESTADO_DIC_B.csv", CSV_DIC_B, cuenta_mxn)
        imp_dic_b = r.json() if r.status_code == 201 else {}
        ext_dic_b = imp_dic_b.get("extracto", {})
        revisar(r.status_code == 201 and ext_dic_b.get("movimientos_nuevos") == 1 and ext_dic_b.get("movimientos_duplicados") == 1, "un extracto que se traslapa con el anterior guarda solo el movimiento nuevo")
        revisar(ext_dic_b.get("cuadre_saldo", {}).get("cuadra") is True and ext_dic_b.get("cuadre_saldo", {}).get("saldo_inicial_origen") == "calculado" and ext_dic_b.get("saldo_final") == "32050.00", "el extracto traslapado cuadra por sí mismo con saldo final 32,050.00")
        rep_dic2 = reporte(tok_admin, 12)
        revisar(rep_dic2["resumen"]["movimientos"] == 3 and len(rep_dic2["estados"]) == 2 and rep_dic2["estados_con_diferencia_saldo"] == [ext_dic.get("id")], "el reporte de diciembre suma el nuevo movimiento y conserva la alerta de saldo")
        dic_rango = movimientos(tok_admin, cuenta_id=cuenta_mxn, desde="2026-12-02", hasta="2026-12-03")
        revisar(dic_rango["total"] == 2, "el filtro por fechas devuelve los movimientos del 2 y 3 de diciembre")
        revisar(movimientos(tok_admin, cuenta_id=cuenta_mxn)["total"] == 13, "la cuenta MXN tiene 13 movimientos en total (10 de noviembre y 3 de diciembre)")
        lista_extractos = cliente.get("/api/v1/banco/estados", params={"cuenta_id": cuenta_mxn}, headers=cab(tok_auditor))
        revisar(lista_extractos.status_code == 200 and len(lista_extractos.json()["extractos"]) == 3, "la cuenta MXN lista sus tres extractos")

        print("Reparto 1:N de un movimiento entre varios documentos")
        # Se libera la factura 13 para que el cargo de 2,320.00 pueda repartirse entre las facturas 13 y 16 (NDI).
        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_1160_30['id']}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "se libera la factura 13 para probar el reparto")
        r = importar(tok_fiscal, "ESTADO_DIC_C.csv", CSV_DIC_C, cuenta_mxn)
        imp_dic_c = r.json() if r.status_code == 201 else {}
        ext_dic_c = imp_dic_c.get("extracto", {})
        revisar(r.status_code == 201 and ext_dic_c.get("movimientos_nuevos") == 1 and ext_dic_c.get("cuadre_saldo", {}).get("cuadra") is True, "importa un cargo de 2,320.00 que no coincide con un solo documento")
        revisar(imp_dic_c.get("auto_conciliacion", {}).get("conciliados") == 0, "el cargo de 2,320.00 no se concilia automáticamente porque ningún documento vale eso")
        rep_c = reporte(tok_admin, 12)
        mov_2320 = next((m for m in rep_c["sin_conciliar"] if m["movimiento"]["importe"] == "2320.00"), None)
        revisar(mov_2320 is not None and mov_2320["sugerencias"] == [], "el cargo de 2,320.00 queda sin conciliar y sin sugerencia uno a uno")
        repartos = (mov_2320 or {}).get("repartos_sugeridos", [])
        revisar(len(repartos) == 1 and repartos[0]["importe_total"] == "2320.00" and {o["objetivo_uuid"] for o in repartos[0]["objetivos"]} == {UUID_13, UUID_16}, "el reporte sugiere el reparto exacto entre las facturas 13 y 16")
        revisar(repartos and repartos[0]["objetivos"][0]["contraparte_rfc"] == RFC_EMI and repartos[0]["contraparte_rfc"] == RFC_EMI, "el reparto sugerido es del mismo proveedor")
        sin_respaldo_prev = {f["uuid"] for f in reporte(tok_admin, 11)["facturas_pue_sin_respaldo"]}
        revisar({UUID_13, UUID_16, UUID_04} <= sin_respaldo_prev, "antes del reparto, en noviembre las facturas 13, 16 y 04 están sin respaldo")

        mov_2320_id = (mov_2320 or {}).get("movimiento", {}).get("id", "")
        url_repartir = f"/api/v1/banco/movimientos/{mov_2320_id}/repartir"
        cuerpo_13_16 = {"objetivos": [
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_16},
        ]}
        revisar(cliente.post(url_repartir, json=cuerpo_13_16, headers=cab(tok_captura)).status_code == 403, "un capturista no reparte movimientos")
        revisar(cliente.post(url_repartir, json=cuerpo_13_16, headers=cab(tok_b)).status_code == 404, "otra empresa no reparte movimientos ajenos")
        r = cliente.post(url_repartir, json={"objetivos": [{"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}]}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "dos documentos" in r.json().get("detail", ""), "un reparto con un solo documento se rechaza")
        r = cliente.post(url_repartir, json={"objetivos": [
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
        ]}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "repetido" in r.json().get("detail", ""), "un documento repetido en el reparto se rechaza")
        r = cliente.post(url_repartir, json={"objetivos": [
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_04},
        ]}, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "diferencia" in r.json().get("detail", "") and "2320.00" in r.json().get("detail", ""), "si la suma de los documentos no es el movimiento, se rechaza con la diferencia")
        r = cliente.post(url_repartir, json={"objetivos": [
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_09},
        ]}, headers=cab(tok_fiscal))
        revisar(r.status_code == 409 and "PPD" in r.json().get("detail", ""), "un reparto que incluye una factura PPD se rechaza: pide su REP")
        r = cliente.post(url_repartir, json={"objetivos": [
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_13},
            {"tipo_objetivo": "factura", "objetivo_uuid": str(uuid4())},
        ]}, headers=cab(tok_fiscal))
        revisar(r.status_code == 404, "un documento inexistente en el reparto responde 404")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_12000['id']}/repartir", json=cuerpo_13_16, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "recibida" in r.json().get("detail", ""), "un abono no se reparte entre facturas recibidas")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_usd_10['id']}/repartir", json=cuerpo_13_16, headers=cab(tok_fiscal))
        revisar(r.status_code == 400 and "moneda" in r.json().get("detail", "").lower(), "un reparto con documentos de otra moneda se rechaza")
        mov_sin = next(m for m in movimientos(tok_admin, cuenta_id=cuenta_mxn)["movimientos"] if m["id"] == mov_2320_id)
        revisar(mov_sin["conciliacion"] is None and mov_sin["conciliaciones"] == [], "los intentos rechazados no dejan enlaces parciales")

        r = cliente.post(url_repartir, json=cuerpo_13_16, headers=cab(tok_fiscal))
        reparto = r.json().get("reparto", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and reparto.get("importe_movimiento") == "2320.00" and reparto.get("importe_objetivo_total") == "2320.00" and reparto.get("diferencia") == "0.00", "el reparto exacto de 2,320.00 entre las facturas 13 y 16 se guarda")
        enlaces_rep = reparto.get("enlaces", [])
        revisar(len(enlaces_rep) == 2 and {e["objetivo_uuid"] for e in enlaces_rep} == {UUID_13, UUID_16} and all(e["origen"] == "manual" and e["diferencia"] == "0.00" and e["importe_objetivo"] == "1160.00" for e in enlaces_rep), "el reparto devuelve dos enlaces manuales de 1,160.00 al centavo")
        revisar(cliente.post(url_repartir, json=cuerpo_13_16, headers=cab(tok_fiscal)).status_code == 409, "un movimiento ya repartido no se vuelve a repartir sin desconciliar")
        r = cliente.post(f"/api/v1/banco/movimientos/{mov_2320_id}/conciliar", json={"tipo_objetivo": "factura", "objetivo_uuid": UUID_13}, headers=cab(tok_fiscal))
        revisar(r.status_code == 409, "un movimiento repartido no se reasigna como enlace único")
        mov_rep = next(m for m in movimientos(tok_admin, cuenta_id=cuenta_mxn)["movimientos"] if m["id"] == mov_2320_id)
        revisar(mov_rep["conciliacion"] is None and len(mov_rep["conciliaciones"]) == 2 and {e["objetivo"]["uuid"] for e in mov_rep["conciliaciones"]} == {UUID_13, UUID_16}, "el listado muestra el reparto con sus dos objetivos")
        rep_c2 = reporte(tok_admin, 12)
        revisar(rep_c2["resumen"]["conciliados"] == 1 and rep_c2["resumen"]["sin_conciliar"] == 3, "diciembre queda con 1 movimiento conciliado (reparto) y 3 sin conciliar")
        mxn_c = rep_c2["resumen"]["por_moneda"]["MXN"]
        revisar(mxn_c["conciliados_importe"] == "2320.00" and mxn_c["diferencia_absoluta"] == "0.00" and mxn_c["conciliado_al_centavo"] is True, "MXN cuenta el movimiento repartido una vez por 2,320.00 y queda al centavo")
        conc_2320 = next((c for c in rep_c2["conciliados"] if c["movimiento"]["id"] == mov_2320_id), None)
        revisar(conc_2320 is not None and conc_2320["reparto"] is True and conc_2320["conciliacion"] is None and len(conc_2320["conciliaciones"]) == 2, "el conciliado del reporte marca reparto y trae sus dos enlaces")
        revisar({f["uuid"] for f in reporte(tok_admin, 11)["facturas_pue_sin_respaldo"]} == {UUID_04}, "tras el reparto, en noviembre solo la factura 04 queda sin respaldo bancario")
        r = cliente.post("/api/v1/banco/conciliacion/automatica", headers=cab(tok_fiscal))
        revisar(r.status_code == 200 and r.json().get("conciliados") == 0, "la conciliación automática no toca el movimiento repartido")

        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_2320_id}/conciliar", headers=cab(tok_fiscal))
        eliminado = r.json().get("conciliacion_eliminada", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and eliminado.get("total_enlaces") == 2 and len(eliminado.get("enlaces_eliminados", [])) == 2, "desconciliar un movimiento repartido quita sus dos enlaces")
        rep_c3 = reporte(tok_admin, 12)
        revisar(rep_c3["resumen"]["conciliados"] == 0 and rep_c3["resumen"]["sin_conciliar"] == 4, "al desconciliar el reparto, diciembre vuelve a 0 conciliados y 4 sin conciliar")
        revisar({UUID_13, UUID_16, UUID_04} <= {f["uuid"] for f in reporte(tok_admin, 11)["facturas_pue_sin_respaldo"]}, "al quitar el reparto, las facturas 13 y 16 vuelven a quedar sin respaldo")
        mov_libre = next(m for m in movimientos(tok_admin, cuenta_id=cuenta_mxn)["movimientos"] if m["id"] == mov_2320_id)
        revisar(mov_libre["conciliacion"] is None and mov_libre["conciliaciones"] == [], "el movimiento vuelve a quedar sin enlaces")
        eventos = cliente.get("/api/v1/bitacora", params={"limite": 800}, headers=cab(tok_admin)).json()["eventos"]
        revisar("banco_reparto_manual" in {e["evento"] for e in eventos}, "la bitácora registra el reparto manual")

        print("Importación de estado de cuenta bancario en PDF")
        r = cliente.post(
            "/api/v1/banco/cuentas",
            json={"banco": "BBVA", "nombre": "PDF", "cuenta": "5555666677", "moneda": "MXN"},
            headers=cab(tok_admin),
        )
        revisar(r.status_code == 201, "el administrador crea una cuenta para el estado en PDF")
        cuenta_pdf = r.json()["cuenta"]["id"]
        r = analizar(tok_fiscal, "ESTADO_ENE.pdf", ESTADO_PDF_ENE, cuenta_id=cuenta_pdf, tipo="application/pdf")
        vp_pdf = r.json().get("vista_previa", {}) if r.status_code == 200 else {}
        revisar(r.status_code == 200 and vp_pdf.get("formato") == "pdf" and vp_pdf.get("total_movimientos") == 3 and vp_pdf.get("cuadre_saldo", {}).get("cuadra") is True, "la vista previa del PDF muestra 3 movimientos y el cuadre de saldos")
        r = analizar(tok_captura, "ESTADO_ENE.pdf", ESTADO_PDF_ENE, cuenta_id=cuenta_pdf, tipo="application/pdf")
        revisar(r.status_code == 403, "un capturista no analiza el PDF")
        r = importar(tok_b, "ESTADO_ENE.pdf", ESTADO_PDF_ENE, cuenta_pdf, tipo="application/pdf")
        revisar(r.status_code == 404, "otra empresa no importa el PDF en una cuenta ajena")
        r = importar(tok_fiscal, "ESTADO_ENE.pdf", ESTADO_PDF_ENE, cuenta_pdf, tipo="application/pdf")
        imp_pdf = r.json() if r.status_code == 201 else {}
        revisar(r.status_code == 201 and imp_pdf.get("extracto", {}).get("movimientos_nuevos") == 3 and imp_pdf.get("duplicado") is False, "el estado de cuenta en PDF se importa con 3 movimientos nuevos")
        revisar(imp_pdf.get("extracto", {}).get("cuadre_saldo", {}).get("cuadra") is True and imp_pdf.get("extracto", {}).get("saldo_inicial") == "10000.00" and imp_pdf.get("extracto", {}).get("saldo_final") == "19680.00", "el extracto PDF guarda saldos y cuadre")
        revisar(imp_pdf.get("auto_conciliacion", {}).get("conciliados") == 0, "enero 2027 no tiene coincidencias automáticas con las facturas de noviembre")
        rep_ene = reporte(tok_admin, 1, 2027, cuenta_pdf)
        revisar(rep_ene["resumen"]["movimientos"] == 3 and rep_ene["resumen"]["conciliados"] == 0 and rep_ene["resumen"]["sin_conciliar"] == 3 and len(rep_ene["estados"]) == 1, "el reporte de enero 2027 lista los 3 movimientos del PDF")
        mxn_ene = rep_ene["resumen"]["por_moneda"]["MXN"]
        revisar(mxn_ene["cargos"] == {"count": 2, "importe": "2320.00"} and mxn_ene["abonos"] == {"count": 1, "importe": "12000.00"}, "el reporte suma cargos y abonos del PDF al centavo")
        r = importar(tok_fiscal, "ESTADO_ENE.pdf", ESTADO_PDF_ENE, cuenta_pdf, tipo="application/pdf")
        revisar(r.status_code == 201 and r.json().get("duplicado") is True, "reimportar el mismo PDF devuelve el extracto como duplicado")
        movs_pdf = movimientos(tok_admin, cuenta_id=cuenta_pdf)
        revisar(movs_pdf["total"] == 3 and {m["tipo"] for m in movs_pdf["movimientos"]} == {"cargo", "abono"}, "los movimientos del PDF quedan normalizados en la cuenta")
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
    print("Todas las pruebas de conciliación bancaria pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
