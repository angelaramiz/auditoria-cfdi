"""Rendimiento y salida del reporte bancario de Auditoría.

Pruebas locales sin PostgreSQL: usan una conexión falsa para medir el reporte
con 1,000 movimientos ambiguos y 5,000 movimientos, y comparan el JSON del caso
pequeño (importes repetidos, sugerencias, repartos, parecidos, enlaces y
multi-moneda) contra la salida de referencia de da5808e.
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

try:  # banco.py solo usa psycopg para atrapar UniqueViolation; esta prueba no toca base.
    import psycopg  # noqa: F401
    from psycopg.rows import dict_row  # noqa: F401
except ModuleNotFoundError:
    import types

    _psycopg = types.ModuleType("psycopg")
    _psycopg.__path__ = []
    _errores = types.ModuleType("psycopg.errors")
    _filas = types.ModuleType("psycopg.rows")

    class _UniqueViolation(Exception):
        pass

    _errores.UniqueViolation = _UniqueViolation
    _filas.dict_row = lambda fila: fila
    _psycopg.errors = _errores
    _psycopg.rows = _filas
    sys.modules["psycopg"] = _psycopg
    sys.modules["psycopg.errors"] = _errores
    sys.modules["psycopg.rows"] = _filas

try:  # webhooks importa la fachada de bóveda; no se usa en este reporte.
    import boveda  # noqa: F401
except Exception:  # noqa: BLE001 - cryptography del entorno local puede ser anterior
    import types

    _boveda = types.ModuleType("boveda")
    _boveda.cifrar_secreto = lambda texto: texto
    _boveda.descifrar_secreto = lambda texto: texto
    sys.modules["boveda"] = _boveda

import banco  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parent
RFC = "GHA180912Q34"
ESPERADO = RAIZ / "pruebas_banco_rendimiento_esperado.json"
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


class Cursor:
    def __init__(self, fila=None, filas=None):
        self._fila = fila
        self._filas = list(filas or [])

    def fetchone(self):
        return self._fila

    def fetchall(self):
        return list(self._filas)


class FakeDB:
    """Conexión falsa que responde las consultas de reporte_conciliacion."""

    def __init__(
        self,
        *,
        cuentas: list[dict],
        movimientos: list[dict],
        facturas: list[dict],
        reps: list[dict] | None = None,
        doctos: list[dict] | None = None,
        enlaces: list[dict] | None = None,
        doctos_factura: list[dict] | None = None,
        extractos: list[dict] | None = None,
    ):
        self.cuentas = cuentas
        self.movimientos = movimientos
        self.facturas = facturas
        self.reps = reps or []
        self.doctos = doctos or []
        self.enlaces = enlaces or []
        self.doctos_factura = doctos_factura or []
        self.extractos = extractos or []
        self.por_id = {str(f["id"]): f for f in facturas}
        self.reps_por_id = {str(r["id"]): r for r in self.reps}

    def execute(self, sql, params=None):
        c = " ".join(sql.upper().split())
        params = list(params or [])
        if "FROM TENANTS" in c:
            return Cursor(fila={"rfc": RFC, "nombre": "Grupo Halcón"})
        if "FROM CUENTAS_BANCARIAS ORDER BY" in c:
            return Cursor(filas=self.cuentas)
        if "FROM CONCILIACIONES_BANCARIAS" in c and "FROM MOVIMIENTOS_BANCARIOS" not in c:
            if "SELECT TIPO_OBJETIVO, OBJETIVO_ID" in c:
                return Cursor(filas=[
                    {"tipo_objetivo": e["tipo_objetivo"], "objetivo_id": e["objetivo_id"]}
                    for e in self.enlaces
                ])
            if "WHERE MOVIMIENTO_ID = ANY" in c:
                ids = {str(x) for x in params[0]}
                return Cursor(filas=[e for e in self.enlaces if str(e["movimiento_id"]) in ids])
            raise AssertionError(f"Consulta inesperada de conciliaciones: {sql}")
        if "FROM MOVIMIENTOS_BANCARIOS M" in c:
            if "JOIN CUENTAS_BANCARIAS" in c:
                inicio, fin = params[0], params[1]
                ligados = {str(e["movimiento_id"]) for e in self.enlaces}
                filas = []
                cuentas = {str(cu["id"]): cu for cu in self.cuentas}
                for m in self.movimientos:
                    if str(m["id"]) in ligados or not (inicio <= m["fecha"] <= fin):
                        continue
                    cu = cuentas[str(m["cuenta_id"])]
                    fila = dict(m)
                    fila.update(
                        banco=cu["banco"], cuenta_nombre=cu["nombre"], cuenta_numero=cu["cuenta"],
                    )
                    filas.append(fila)
                return Cursor(filas=filas)
            inicio, fin = params[0], params[1]
            return Cursor(filas=[
                m for m in self.movimientos if inicio <= m["fecha"] <= fin
            ])
        if "FROM EXTRACTOS_BANCARIOS" in c:
            return Cursor(filas=self.extractos)
        if "FROM COMPLEMENTOS_PAGO" in c:
            if "WHERE FECHA_PAGO BETWEEN" in c:
                inicio, fin = params[0], params[1]
                return Cursor(filas=[
                    r for r in self.reps
                    if inicio <= r["fecha_pago"] <= fin
                    and (r["rfc_emisor"] == RFC or r["rfc_receptor"] == RFC)
                ])
            if "WHERE ID = ANY" in c:
                ids = {str(x) for x in params[0]}
                return Cursor(filas=[
                    r for r in self.reps if str(r["id"]) in ids
                ])
            if "WHERE RFC_EMISOR" in c:
                return Cursor(filas=[
                    r for r in self.reps
                    if r["rfc_emisor"] == RFC or r["rfc_receptor"] == RFC
                ])
            raise AssertionError(f"Consulta inesperada de complementos: {sql}")
        if "FROM DOCTOS_PAGO" in c:
            if "WHERE COMPLEMENTO_ID = ANY" in c:
                ids = {str(x) for x in params[0]}
                filas = [d for d in self.doctos if str(d["complemento_id"]) in ids]
                return Cursor(filas=sorted(filas, key=lambda d: (str(d["complemento_id"]), d.get("id", 0))))
            raise AssertionError(f"Consulta inesperada de doctos: {sql}")
        if "FROM FACTURAS" in c:
            if "WHERE FECHA BETWEEN" in c:
                inicio, fin = params[0], params[1]
                return Cursor(filas=[
                    f for f in self.facturas
                    if inicio <= f["fecha"] <= fin
                    and f.get("tipo", "I") == "I"
                    and (f.get("estatus_sat") or "") != "cancelada"
                    and f.get("metodo_pago") == "PUE"
                    and (f["rfc_emisor"] == RFC or f["rfc_receptor"] == RFC)
                ])
            if "WHERE ID = ANY" in c:
                ids = {str(x) for x in params[0]}
                return Cursor(filas=[f for f in self.facturas if str(f["id"]) in ids])
            if "WHERE UUID_CFDI = ANY" in c:
                ids = {str(x).upper() for x in params[0]}
                return Cursor(filas=[
                    f for f in self.facturas if str(f["uuid_cfdi"]).upper() in ids
                ])
            if "TIPO = 'I'" in c and "METODO_PAGO = 'PUE'" in c:
                return Cursor(filas=[
                    f for f in self.facturas
                    if f.get("tipo", "I") == "I"
                    and (f.get("estatus_sat") or "") != "cancelada"
                    and f.get("metodo_pago") == "PUE"
                    and (f["rfc_emisor"] == RFC or f["rfc_receptor"] == RFC)
                ])
            if "FROM FACTURAS WHERE UUID_CFDI = ANY" in c:
                ids = {str(x).upper() for x in params[0]}
                return Cursor(filas=[
                    f for f in self.facturas if str(f["uuid_cfdi"]).upper() in ids
                ])
            raise AssertionError(f"Consulta inesperada de facturas: {sql}")
        raise AssertionError(f"Consulta inesperada: {sql}")


def _factura(
    identificador: str, uuid: str, emisor: str, receptor: str, fecha: date,
    importe: str, moneda: str = "MXN", *, nombre_emisor: str = "Proveedor",
    nombre_receptor: str = "Grupo Halcón",
) -> dict:
    return {
        "id": identificador, "uuid_cfdi": uuid, "rfc_emisor": emisor,
        "nombre_emisor": nombre_emisor, "rfc_receptor": receptor,
        "nombre_receptor": nombre_receptor, "fecha": fecha, "moneda": moneda,
        "metodo_pago": "PUE", "total": Decimal(importe), "tipo": "I",
        "estatus_sat": "vigente",
    }


def _movimiento(
    identificador: str, fecha: date, tipo: str, importe: str, moneda: str,
    descripcion: str, referencia: str,
) -> dict:
    return {
        "id": identificador, "cuenta_id": "c1", "fecha": fecha, "fecha_valor": None,
        "tipo": tipo, "importe": Decimal(importe), "moneda": moneda,
        "descripcion": descripcion, "referencia": referencia, "saldo": None,
    }


def fixture_pequena() -> FakeDB:
    cuentas = [{
        "id": "c1", "banco": "Banco Uno", "nombre": "Operativa",
        "cuenta": "9876543210123456", "moneda": "MXN",
    }]
    facturas = [
        _factura("f1", "aaaa0001-1111-4111-8111-000000000001", "PROV010101AB1", RFC, date(2026, 11, 20), "1160.00"),
        _factura("f2", "aaaa0002-1111-4111-8111-000000000002", "PROV010101AB1", RFC, date(2026, 11, 20), "1160.00"),
        _factura("f3", "aaaa0003-1111-4111-8111-000000000003", "PROV020101AB2", RFC, date(2026, 11, 20), "1160.00"),
        _factura("f4", "aaaa0004-1111-4111-8111-000000000004", "PROV020101AB2", RFC, date(2026, 11, 20), "1160.00"),
        _factura("f5", "ABCDEF12-1111-4111-8111-000000000005", "PROV030101AB3", RFC, date(2026, 11, 19), "500.00"),
        _factura("f6", "aaaa0006-1111-4111-8111-000000000006", RFC, "CLIE010101AB1", date(2026, 11, 22), "500.00", "USD", nombre_receptor="Cliente Uno"),
        _factura("f7", "aaaa0007-1111-4111-8111-000000000007", "PROV040101AB4", RFC, date(2026, 11, 21), "300.00"),
        _factura("f8", "aaaa0008-1111-4111-8111-000000000008", "PROV050101AB5", RFC, date(2026, 11, 21), "999.00"),
    ]
    movimientos = [
        _movimiento("m1", date(2026, 11, 20), "cargo", "1160.00", "MXN", "PAGO PROVEEDOR UNO", "REF-M1"),
        _movimiento("m2", date(2026, 11, 21), "cargo", "2320.00", "MXN", "PAGO TRES FACTURAS", "SPLIT"),
        _movimiento("m3", date(2026, 11, 22), "cargo", "999.00", "MXN", "PAGO ABCDEF12 PROVEEDOR", "REF-M3"),
        _movimiento("m4", date(2026, 11, 23), "abono", "500.00", "USD", "ABONO USD", "USD-1"),
        _movimiento("m5", date(2026, 11, 24), "cargo", "300.00", "MXN", "PAGO CON ENLACE", "REF-M5"),
        _movimiento("m6", date(2026, 11, 25), "cargo", "99.00", "MXN", "COMISION FOLIO 0001234567890", "FOLIO 0001234567890"),
        _movimiento("m7", date(2026, 11, 25), "cargo", "700.00", "MXN", "PAGO REP PENDIENTE", "REF-M7"),
    ]
    reps = [{
        "id": "r1", "uuid_rep": "bbbb0001-1111-4111-8111-000000000001",
        "rfc_emisor": "PROV060101AB6", "rfc_receptor": RFC,
        "fecha_pago": date(2026, 11, 25), "forma_pago": "03", "moneda": "MXN",
        "monto_total": Decimal("700.00"),
    }]
    enlaces = [{
        "id": "e1", "movimiento_id": "m5", "tipo_objetivo": "factura", "objetivo_id": "f7",
        "origen": "manual", "importe_objetivo": Decimal("300.00"),
        "diferencia": Decimal("0.00"),
        "conciliado_en": datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc),
    }]
    extractos = [{
        "id": "x1", "cuenta_id": "c1", "archivo": "estado_nov.csv",
        "sha256": "a" * 64, "moneda": "MXN",
        "periodo_desde": date(2026, 11, 1), "periodo_hasta": date(2026, 11, 30),
        "saldo_inicial": Decimal("1000.00"), "saldo_final": Decimal("900.00"),
        "total_abonos": Decimal("0.00"), "total_cargos": Decimal("100.00"),
        "filas_leidas": 2, "movimientos_nuevos": 1, "movimientos_duplicados": 0,
        "filas_ignoradas": [], "cuadre_saldo": {"verificable": True, "cuadra": True},
        "importado_en": datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc),
        "banco": "Banco Uno", "cuenta": "9876543210123456", "cuenta_nombre": "Operativa",
    }]
    return FakeDB(
        cuentas=cuentas, movimientos=movimientos, facturas=facturas, reps=reps,
        enlaces=enlaces, extractos=extractos,
    )


def prueba_igualdad_da5808e() -> None:
    print("JSON del reporte idéntico a da5808e en el caso pequeño con importes repetidos")
    base = fixture_pequena()
    resultado = banco.reporte_conciliacion(base, "tenant-1", 2026, 11)
    actual = json.dumps(resultado, ensure_ascii=False)
    if not ESPERADO.exists():
        revisar(False, f"falta la salida de referencia {ESPERADO.name}")
        return
    esperado = ESPERADO.read_text(encoding="utf-8").strip()
    revisar(actual == esperado, "mismo orden, sugerencias, repartos, parecidos y enlaces que da5808e")
    sugerencias_total = sum(len(x.get("sugerencias", [])) for x in resultado.get("sin_conciliar", []))
    repartos_total = sum(len(x.get("repartos_sugeridos", [])) for x in resultado.get("sin_conciliar", []))
    parecidos_total = sum(len(x.get("movimientos_parecidos", [])) for x in resultado.get("facturas_pue_sin_respaldo", []))
    revisar(sugerencias_total >= 3 and repartos_total >= 1 and parecidos_total >= 1,
            "la referencia cubre sugerencias, repartos y movimientos parecidos")


def _medir(etiqueta: str, db: FakeDB, movimientos_esperados: int, facturas_esperadas: int) -> None:
    inicio = time.perf_counter()
    resultado = banco.reporte_conciliacion(db, "tenant-1", 2026, 11)
    duracion = time.perf_counter() - inicio
    print(f"  medido  {etiqueta}: {duracion:.2f} s")
    revisar(resultado["resumen"]["movimientos"] == movimientos_esperados
            and len(resultado["sin_conciliar"]) == movimientos_esperados
            and len(resultado["facturas_pue_sin_respaldo"]) == facturas_esperadas,
            f"{etiqueta}: reporte completo con los movimientos y facturas esperados")
    revisar(duracion < 3.0, f"{etiqueta}: menos de 3 s (medido {duracion:.2f} s)")


def prueba_rendimiento() -> None:
    print("Rendimiento del reporte de conciliación")
    cuentas = [{
        "id": "c1", "banco": "Banco Uno", "nombre": "Operativa",
        "cuenta": "9876543210123456", "moneda": "MXN",
    }]

    # 1,000 movimientos ambiguos: todos con el mismo importe y fecha que 1,000 facturas.
    movimientos = [
        _movimiento(
            f"m{i:05d}", date(2026, 11, 20), "cargo", "1160.00", "MXN",
            f"PAGO PROVEEDOR {i}", f"REF-{i}",
        )
        for i in range(1000)
    ]
    facturas = [
        _factura(
            f"f{i:05d}", f"{i:08d}-1111-4111-8111-{i:012d}",
            f"PROV{i:06d}AB", RFC, date(2026, 11, 20), "1160.00",
        )
        for i in range(1000)
    ]
    db = FakeDB(cuentas=cuentas, movimientos=movimientos, facturas=facturas)
    _medir("1,000 movimientos ambiguos", db, 1000, 1000)

    # 5,000 movimientos sin sugerencias: importes distintos y terceros distintos.
    movimientos = [
        _movimiento(
            f"m{i:05d}", date(2026, 11, 20), "cargo", "1160.00", "MXN",
            f"PAGO PROVEEDOR {i}", f"REF-{i}",
        )
        for i in range(5000)
    ]
    facturas = [
        _factura(
            f"f{i:05d}", f"{i:08d}-2222-4222-8222-{i:012d}",
            f"PROV{i:06d}AC", RFC, date(2026, 11, 20), f"{2000 + i}.00",
        )
        for i in range(5000)
    ]
    db = FakeDB(cuentas=cuentas, movimientos=movimientos, facturas=facturas)
    _medir("5,000 movimientos sin sugerencias", db, 5000, 5000)

    # 5,000 movimientos con un mismo tercero e importes distintos: cada uno
    # revisa el grupo de reparto (12 candidatos, 4,083 combinaciones posibles).
    movimientos = [
        _movimiento(
            f"m{i:05d}", date(2026, 11, 20), "cargo", f"{2000 + i}.00", "MXN",
            f"PAGO PROVEEDOR {i}", f"REF-{i}",
        )
        for i in range(5000)
    ]
    facturas = [
        _factura(
            f"f{i:05d}", f"{i:08d}-3333-4333-8333-{i:012d}",
            "PROV010101AB1", RFC, date(2026, 11, 20), f"{100 + i}.00",
        )
        for i in range(5000)
    ]
    db = FakeDB(cuentas=cuentas, movimientos=movimientos, facturas=facturas)
    _medir("5,000 movimientos de un mismo tercero con importes distintos", db, 5000, 5000)


def main() -> int:
    prueba_igualdad_da5808e()
    prueba_rendimiento()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s):")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Reporte bancario: salida idéntica y rendimiento verificados")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
