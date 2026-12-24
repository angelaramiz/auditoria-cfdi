"""Pruebas de la fuente de verdad y evidencia por factura.

Nivel 1 (sin base): huella de contradicción, conteo de veredictos, jerarquía de
autoridades y formato de importes.

Nivel 2 (PostgreSQL + XML de ejemplo + PAC simulado):
- el worker crea el expediente de cada factura importada;
- una factura PUE correcta confirma 21 hechos contra el XML original, el XSD,
  el recálculo, el libro de IVA y la contabilidad, y deja como no verificables
  el estatus SAT, el respaldo bancario y los 4 hechos criptográficos del XML de
  ejemplo sin certificado legible (sin fuente no hay acusación);
- una factura PPD con REP completo confirma el pago; con pago parcial queda
  consistente y con saldo visible;
- sin consulta al SAT el estatus es no verificable; al consultarlo se confirma,
  y un estatus local distinto al del SAT es contradicción; una consulta
  caducada vuelve a no verificable;
- una copia local que difiere del XML original es contradicción con causante
  del sistema; se descarta como falso positivo con motivo y rol autorizado,
  queda en bitácora, se reabre si cambia la evidencia o por petición;
- la importación bancaria confirma el respaldo al centavo; una conciliación
  manual con diferencia es contradicción real y al desconciliar vuelve a no
  verificable;
- la orden de compra aprobada y al centavo confirma; no aprobada o con otro
  monto contradice; en moneda extranjera no se compara;
- el resumen del periodo suma veredictos, lista contradicciones y falsos
  positivos, cuenta datos faltantes y aisla otra empresa;
- si falta el XML original el hecho queda no verificable y no quedan hechos
  viejos en la base.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FALLOS: list[str] = []
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"

UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_04 = "44444444-4444-4444-4444-444444444444"
UUID_05 = "55555555-5555-5555-5555-555555555555"
UUID_06 = "66666666-6666-6666-6666-666666666666"
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_13 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UUID_16 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
UUID_REP_09 = "88888888-8888-8888-8888-888888888888"
UUID_PPD_C = "12121212-1212-1212-1212-121212121212"
UUID_REP_C = "13131313-1313-1313-1313-131313131313"
UUID_AJENA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

CSV_VERDAD = (
    "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
    ",SALDO ANTERIOR,,,,\"$50,000.00\"\n"
    "20/11/2026,PAGO PROVEEDOR NDI,SPEI 001,\"$1,160.00\",,\"$48,840.00\"\n"
    "23/11/2026,PAGO RALA,SPEI 003,\"$9,500.00\",,\"$39,340.00\"\n"
    "25/11/2026,PAGO PARCIALIDAD NDI,SPEI 002,\"$10,000.00\",,\"$29,340.00\"\n"
).encode("utf-8")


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


def xml_ppd_completa() -> tuple[bytes, bytes]:
    """Factura PPD de 13,920.00 MXN y su REP por el total, armados sobre fixtures."""
    factura = (FIX / "09_ppd_factura.xml").read_text(encoding="utf-8")
    factura = (
        factura
        .replace("99999999-9999-9999-9999-999999999999", UUID_PPD_C)
        .replace('Folio="102"', 'Folio="202"')
        .replace('SubTotal="20000.00"', 'SubTotal="12000.00"')
        .replace('Total="23200.00"', 'Total="13920.00"')
        .replace('ValorUnitario="20000.00" Importe="20000.00"', 'ValorUnitario="12000.00" Importe="12000.00"')
        .replace(
            'Base="20000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="3200.00"',
            'Base="12000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="1920.00"',
        )
        .replace('TotalImpuestosTrasladados="3200.00"', 'TotalImpuestosTrasladados="1920.00"')
    )
    rep = (FIX / "08_rep_pago.xml").read_text(encoding="utf-8")
    rep = (
        rep
        .replace("99999999-9999-9999-9999-999999999999", UUID_PPD_C)
        .replace("88888888-8888-8888-8888-888888888888", UUID_REP_C)
        .replace('Folio="500"', 'Folio="700"')
        .replace('MontoTotalPagos="10000.00"', 'MontoTotalPagos="13920.00"')
        .replace('Monto="10000.00"', 'Monto="13920.00"')
        .replace('ImpSaldoAnt="23200.00"', 'ImpSaldoAnt="13920.00"')
        .replace('ImpPagado="10000.00"', 'ImpPagado="13920.00"')
        .replace('ImpSaldoInsoluto="13200.00"', 'ImpSaldoInsoluto="0.00"')
    )
    return factura.encode("utf-8"), rep.encode("utf-8")


def probar_unidad() -> None:
    import verdad

    print("Jerarquía de fuentes y huella de contradicción")
    orden = sorted(verdad.AUTORIDADES.items(), key=lambda par: -par[1]["rango"])
    claves = [clave for clave, _ in orden]
    revisar(
        claves[0] == "sat_estatus" and claves[1] == "criptografia" and claves[2] == "xml_original" and claves[-1] == "copia_local",
        "el SAT manda, la verificación criptográfica respalda al XML y la copia local es la última",
    )
    revisar(verdad.AUTORIDADES["recalculo"]["rango"] > verdad.AUTORIDADES["iva_libro"]["rango"] > verdad.AUTORIDADES["contabilidad"]["rango"] > verdad.AUTORIDADES["copia_local"]["rango"], "el recálculo, el libro de IVA y la contabilidad pesan más que la copia local")
    revisar(verdad.AUTORIDADES["recalculo"]["rango"] > verdad.AUTORIDADES["rep"]["rango"] > verdad.AUTORIDADES["copia_local"]["rango"], "el recálculo y los REP pesan más que la copia local")
    revisar(set(verdad.CAUSANTES) == {"sistema", "emisor", "interno", "dato_faltante"}, "causantes: sistema, emisor, interno y dato faltante")

    h1 = verdad.huella_contradiccion("total", "1160.01", "1160.00", "xml_original", "sistema")
    h2 = verdad.huella_contradiccion("total", "1160.01", "1160.00", "xml_original", "sistema")
    h3 = verdad.huella_contradiccion("total", "1160.02", "1160.00", "xml_original", "sistema")
    h4 = verdad.huella_contradiccion("total", "1160.01", "1160.00", "banco", "sistema")
    revisar(len(h1) == 64 and h1 == h2, "la huella de contradicción es estable y de 64 caracteres")
    revisar(h1 != h3 and h1 != h4, "cambia si cambia el valor o la autoridad")
    h5 = verdad.huella_contradiccion("total", "1,160.01", "1,160.00", "xml_original", "sistema")
    revisar(h1 != h5, "la huella distingue la representación exacta del valor")

    print("Veredicto del expediente y formato")
    confirmado = {"clave": "a", "veredicto": "confirmado"}
    no_ver = {"clave": "b", "veredicto": "no_verificable"}
    contra = {"clave": "c", "veredicto": "contradicho"}
    descartado = {"clave": "d", "veredicto": "descartado"}
    consistente = {"clave": "e", "veredicto": "consistente"}
    revisar(verdad.resumir_hechos([confirmado, confirmado])["veredicto"] == "verificado", "todo confirmado es verificado")
    revisar(verdad.resumir_hechos([confirmado, no_ver])["veredicto"] == "parcial", "confirmado con dato faltante es parcial")
    revisar(verdad.resumir_hechos([confirmado, contra])["veredicto"] == "con_contradicciones", "una contradicción manda aunque haya confirmados")
    revisar(verdad.resumir_hechos([contra, descartado])["veredicto"] == "con_contradicciones", "un descartado no tapa otra contradicción abierta")
    revisar(verdad.resumir_hechos([confirmado, descartado])["veredicto"] == "verificado", "confirmado más descartado es verificado")
    revisar(verdad.resumir_hechos([no_ver, no_ver])["veredicto"] == "no_verificable", "solo datos faltantes es no verificable")
    r = verdad.resumir_hechos([confirmado, consistente, no_ver, contra, descartado])
    revisar((r["total_hechos"], r["confirmados"], r["consistentes"], r["contradictorios"], r["no_verificables"], r["descartados"]) == (5, 1, 1, 1, 1, 1), "el resumen cuenta cada veredicto por separado")
    revisar(verdad.resumir_hechos([confirmado, consistente])["veredicto"] == "parcial", "un hecho consistente deja el expediente en parcial aunque haya confirmados")
    revisar(
        verdad.resumir_hechos([confirmado] * 5 + [consistente])["veredicto"] == "parcial",
        "cinco confirmados y un iva_libro consistente dejan el expediente en parcial, no verificado",
    )
    revisar(verdad.resumir_hechos([consistente, no_ver])["veredicto"] == "parcial", "solo consistente con faltante es parcial")
    revisar(verdad._fmt_dinero(Decimal("1160")) == "1160.00" and verdad._fmt_tasa(Decimal("1")) == "1.000000", "normaliza dinero a 2 decimales y tipo de cambio a 6")
    revisar(verdad._centavos("0.005") == 1 and verdad._centavos(Decimal("13919.99")) == 1391999, "centavos con redondeo half-up")
    try:
        verdad._intervalo_mes(2026, 13)
        revisar(False, "rechaza mes 13")
    except verdad.ErrorVerdad:
        revisar(True, "rechaza mes 13")
    revisar(verdad._intervalo_mes(2028, 2) == (datetime(2028, 2, 1).date(), datetime(2028, 2, 29).date()), "febrero bisiesto termina el día 29")
    base_hecho = {
        "clave": "iva_libro", "etiqueta": "Libro de IVA del mes", "valor_afirmado": "a", "valor_verdad": "b",
        "veredicto": "confirmado", "autoridad": "iva_libro", "causante": None, "motivo": "coincide",
        "evidencia": [], "huella_contradiccion": None,
    }
    libro_con_aviso = {
        "avisos": [{
            "tipo": "pue_pago_otro_mes", "factura_uuid": "u-1", "fecha_pago": "2026-12-02",
            "mensaje": "PUE pagada en otro mes: 2026-12-02.",
        }]
    }
    resultado = verdad._con_aviso_pue(dict(base_hecho), libro_con_aviso, "u-1")
    revisar(
        resultado["veredicto"] == "consistente" and "2026-12-02" in resultado["motivo"]
        and resultado["evidencia"],
        "una PUE pagada en otro mes deja el cruce del libro consistente, no confirmado",
    )
    revisar(
        verdad._con_aviso_pue(dict(base_hecho), {"avisos": []}, "u-1")["veredicto"] == "confirmado",
        "sin aviso de otro mes el cruce del libro se confirma",
    )


def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de verdad con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_verdad_"))
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")
    pac_dir = tmp / "pac"
    pac_dir.mkdir(parents=True, exist_ok=True)
    modos_previos = (os.environ.get("AUDITORIA_PAC_MODO"), os.environ.get("AUDITORIA_PAC_SIMULADO_DIR"))
    os.environ["AUDITORIA_PAC_MODO"] = "simulado"
    os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pac_dir)

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import worker
    import verdad
    from api import aplicacion

    RFC_REC = "GHA180912Q34"
    RFC_EMI = "NDI150203K21"
    RFC_B = "VER240516AB1"
    PWD = "Clave-Verdad-2026"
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

    def get_json(ruta: str, token: str | None = None, params: dict | None = None):
        return cliente.get(ruta, params=params, headers=cab(token) if token else None)

    def post_json(ruta: str, token: str | None = None, cuerpo: dict | None = None):
        return cliente.post(ruta, json=cuerpo, headers=cab(token) if token else None)

    def subir(token: str, nombre: str, datos: bytes | None = None) -> None:
        contenido = datos if datos is not None else (FIX / nombre).read_bytes()
        respuesta = cliente.post(
            "/api/v1/archivos", files={"archivo": (nombre, contenido, "application/xml")}, headers=cab(token)
        )
        if respuesta.status_code != 202:
            raise RuntimeError(f"No se pudo subir {nombre}: {respuesta.status_code} {respuesta.text}")

    def sql(consulta: str, parametros: tuple = ()):
        with psycopg.connect(dsn, autocommit=True) as con:
            cursor = con.execute(consulta, parametros)
            return cursor.fetchall() if cursor.description else []

    def expediente(uuid_cfdi: str, token: str) -> dict:
        r = get_json(f"/api/v1/verdad/facturas/{uuid_cfdi}", token)
        if r.status_code != 200:
            raise RuntimeError(f"Expediente {uuid_cfdi} falló: {r.status_code} {r.text}")
        return r.json()

    def hechos(exp: dict) -> dict[str, dict]:
        return {h["clave"]: h for h in exp["hechos"]}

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
    api_cli.crear_empresa("Verdad Ajena", RFC_B)
    api_cli.crear_usuario(RFC_REC, "admin@rec.mx", "Admin Receptora", "administrador", PWD)
    api_cli.crear_usuario(RFC_REC, "fiscal@rec.mx", "Fiscal Receptora", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_REC, "auditor@rec.mx", "Auditor Receptora", "auditor", PWD)
    api_cli.crear_usuario(RFC_REC, "captura@rec.mx", "Captura Receptora", "capturista", PWD)
    api_cli.crear_usuario(RFC_EMI, "admin@emi.mx", "Admin Emisora", "administrador", PWD)
    api_cli.crear_usuario(RFC_B, "admin@b.mx", "Admin Ajena", "administrador", PWD)
    tok_admin = login(RFC_REC, "admin@rec.mx")
    tok_fiscal = login(RFC_REC, "fiscal@rec.mx")
    tok_auditor = login(RFC_REC, "auditor@rec.mx")
    tok_captura = login(RFC_REC, "captura@rec.mx")
    tok_emi = login(RFC_EMI, "admin@emi.mx")
    tok_b = login(RFC_B, "admin@b.mx")

    try:
        print("Importación de facturas y verificación automática del worker")
        for nombre in (
            "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml",
            "04_retenciones_honorarios.xml", "05_usd_sin_tipo_cambio.xml", "06_nota_credito_sin_relacion.xml",
            "08_rep_pago.xml", "09_ppd_factura.xml", "13_sin_conceptos.xml", "14_ppd_factura_2.xml",
            "15_rep_saldo_mal.xml", "16_clave_fuera_catalogo.xml",
        ):
            subir(tok_admin, nombre)
        factura_c, rep_c = xml_ppd_completa()
        subir(tok_admin, "ppd_completa.xml", factura_c)
        subir(tok_admin, "rep_completo.xml", rep_c)
        subir(tok_emi, "01_pue_correcta.xml")
        procesados = worker.procesar_todos(tenant_id=rec_id, limite=100)
        revisar(len(procesados) == 14 and all(p["estado"] == "terminado" for p in procesados), "el worker procesa 14 archivos de la receptora")
        revisar(all(not (p.get("resultado") or {}).get("verdad_error") for p in procesados), "ningún trabajo registró error al verificar la verdad")
        con_expedientes = [p for p in procesados if (p.get("resultado") or {}).get("verdad_expedientes")]
        revisar(len(con_expedientes) == 11 and all(p["resultado"]["verdad_expedientes"] == 1 for p in con_expedientes), "11 facturas importadas estrenan su expediente de verdad")
        with psycopg.connect(dsn) as con:
            total_exp = con.execute("SELECT count(*) FROM verdad_expedientes WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
            total_fact = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (rec_id,)).fetchone()[0]
        revisar(total_exp == 11 and total_fact == 11, "hay un expediente por cada factura de la empresa (11 y 11)")

        print("Expediente de una factura PUE correcta")
        exp01 = expediente(UUID_01, tok_auditor)
        h01 = hechos(exp01)
        revisar(exp01["veredicto"] == "parcial" and exp01["total_hechos"] == 27, "factura 01: veredicto parcial con 27 hechos")
        revisar((exp01["confirmados"], exp01["consistentes"], exp01["contradictorios"], exp01["no_verificables"], exp01["descartados"]) == (19, 2, 0, 6, 0), "factura 01: 19 confirmados, 2 consistentes (contabilidad incompleta y PUE sin banco por comprobar), 0 contradichos y 6 no verificables")
        revisar(all(h01[c]["veredicto"] == "no_verificable" and h01[c]["autoridad"] == "criptografia" and h01[c]["causante"] == "dato_faltante" for c in ("certificado_emisor", "sello_emisor", "sello_sat", "cadena_confianza")), "los 4 hechos criptográficos quedan no verificables con los XML de ejemplo (sin certificado legible), no se acusa en falso")
        revisar(h01["iva_libro"]["veredicto"] == "consistente" and h01["iva_libro"]["autoridad"] == "iva_libro" and h01["iva_libro"]["valor_afirmado"] == "Libro de IVA (acreditable/no acreditable): base 1000.00 e IVA 160.00" and "no se pudo comprobar" in h01["iva_libro"]["motivo"], "sin banco cargado el libro de IVA queda consistente: conserva base 1000.00 e IVA 160.00 pero avisa que no se puede comprobar el pago")
        revisar(h01["contabilidad"]["veredicto"] == "consistente" and h01["contabilidad"]["autoridad"] == "contabilidad" and "1000.00" in h01["contabilidad"]["valor_afirmado"] and "SIN-CLASIFICAR" in h01["contabilidad"]["motivo"] and "no se confirma" in h01["contabilidad"]["motivo"], "las pólizas del mes con base 1000.00 quedan consistentes, no confirmadas, mientras haya SIN-CLASIFICAR")
        revisar(h01["huella_xml"]["veredicto"] == "confirmado" and h01["huella_xml"]["autoridad"] == "xml_original", "la huella del XML original confirma el archivo guardado")
        revisar(h01["total"]["veredicto"] == "confirmado" and h01["total"]["valor_afirmado"] == "1160.00" and h01["total"]["valor_verdad"] == "1160.00" and "XML original" in h01["total"]["autoridad_nombre"], "el total local coincide con el XML original al centavo")
        revisar(h01["rfc_emisor"]["valor_verdad"] == "NDI150203K21" and h01["rfc_receptor"]["valor_verdad"] == "GHA180912Q34", "los RFC emisor y receptor salen del XML original")
        revisar(h01["uuid_cfdi"]["valor_verdad"] == UUID_01 and h01["fecha"]["valor_verdad"] == "2026-11-20" and h01["metodo_pago"]["valor_verdad"] == "PUE", "UUID, fecha y método de pago coinciden con el XML original")
        revisar(h01["validez_xml"]["veredicto"] == "confirmado" and h01["esquema_xsd"]["veredicto"] == "confirmado", "el XML pasa las reglas del parser y el esquema oficial del SAT")
        revisar(h01["cuadre_aritmetico"]["veredicto"] == "confirmado" and h01["cuadre_aritmetico"]["autoridad"] == "recalculo", "el recálculo desde conceptos confirma subtotal, IVA y total")
        revisar(h01["estatus_sat"]["veredicto"] == "no_verificable" and h01["estatus_sat"]["causante"] == "dato_faltante" and "SAT" in h01["estatus_sat"]["motivo"], "sin consulta al SAT el estatus es no verificable, no se da por vigente")
        revisar(h01["respaldo_bancario"]["veredicto"] == "no_verificable" and "no se afirma que esté impaga" in h01["respaldo_bancario"]["motivo"], "sin banco conciliado el respaldo es no verificable, no se acusa impago")
        revisar("pagos_rep" not in h01 and "orden_compra" not in h01, "una factura PUE sin OC no inventa hechos de REP ni de orden de compra")
        revisar(exp01.get("calculado_en") and len(exp01["hechos"]) == 27, "el expediente queda persistido con fecha de cálculo")
        filas_hechos = sql("SELECT count(*) FROM verdad_hechos WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)", (rec_id, rec_id, UUID_01))[0][0]
        revisar(filas_hechos == 27, "los 27 hechos quedan guardados en la base")

        print("Factura PPD: REP completo y pago parcial")
        exp_c = expediente(UUID_PPD_C, tok_admin)
        hc = hechos(exp_c)
        revisar(hc["pagos_rep"]["veredicto"] == "confirmado" and hc["pagos_rep"]["autoridad"] == "rep" and hc["pagos_rep"]["valor_verdad"] == "Pagado con REP 13920.00 MXN", "PPD con REP por el total: pago confirmado por el REP")
        revisar(hc["respaldo_bancario"]["veredicto"] == "no_verificable" and "faltan 1 por conciliar" in hc["respaldo_bancario"]["motivo"], "REP sin movimiento bancario: respaldo no verificable con motivo")
        revisar(exp_c["veredicto"] == "parcial" and hc["contabilidad"]["veredicto"] == "consistente", "PPD con REP completo queda parcial y su contabilidad local consistente por los datos faltantes")
        exp09 = expediente(UUID_09, tok_auditor)
        h09 = hechos(exp09)
        revisar(h09["pagos_rep"]["veredicto"] == "consistente" and h09["pagos_rep"]["autoridad"] == "rep", "PPD con pago parcial: hecho consistente, no contradicción")
        revisar("Pago parcial" in h09["pagos_rep"]["motivo"] and "13200.00" in h09["pagos_rep"]["motivo"], "el pago parcial muestra el saldo pendiente de 13,200.00")
        revisar(len(h09["pagos_rep"]["evidencia"]) == 1 and "88888888" in h09["pagos_rep"]["evidencia"][0]["referencia"], "la evidencia del pago abre al REP y su parcialidad")
        exp14 = expediente(UUID_14, tok_admin)
        h14 = hechos(exp14)
        revisar(h14["pagos_rep"]["veredicto"] == "consistente" and "800.00" in h14["pagos_rep"]["motivo"], "el segundo PPD parcial muestra saldo pendiente de 800.00")
        revisar(hc["iva_libro"]["veredicto"] == "confirmado" and hc["iva_libro"]["valor_verdad"] == "IVA del XML: 1920.00 (MXN)", "el libro de IVA confirma que el REP completo llevó al mes el IVA de 1920.00 de la factura PPD")
        revisar(h09["iva_libro"]["veredicto"] == "consistente" and "Pagos PPD parciales" in h09["iva_libro"]["motivo"], "con pago parcial, el libro de IVA registra IVA conforme al pago y queda consistente, no contradicho")
        revisar(h14["iva_libro"]["veredicto"] == "consistente" and "pendiente de acreditarse" in h14["iva_libro"]["motivo"] and "800.00" in h14["iva_libro"]["motivo"], "sin pagos, el libro mantiene el IVA de 800.00 pendiente de acreditarse al pago")
        exp05 = expediente(UUID_05, tok_auditor)
        h05 = hechos(exp05)
        revisar(h05["iva_libro"]["veredicto"] == "no_verificable" and "moneda extranjera" in h05["iva_libro"]["motivo"], "una factura en USD queda fuera del libro de IVA: no verificable, no contradicción")
        revisar(h05["contabilidad"]["veredicto"] == "no_verificable" and "moneda extranjera" in h05["contabilidad"]["motivo"], "una factura en USD queda fuera de la contabilidad: no verificable, no contradicción")
        h06 = hechos(expediente(UUID_06, tok_auditor))
        revisar(h06["iva_libro"]["veredicto"] == "confirmado" and "-160.00" in h06["iva_libro"]["valor_verdad"], "la nota de crédito recibida se cruza con signo negativo contra el libro de IVA")
        h13 = hechos(expediente(UUID_13, tok_auditor))
        revisar(h13["iva_libro"]["veredicto"] == "consistente" and h13["contabilidad"]["veredicto"] == "consistente" and "SIN-CLASIFICAR" in h13["contabilidad"]["motivo"], "una factura sin conceptos se cruza con la cabecera en IVA (consistente sin banco) y contabilidad; la cabecera pendiente deja contabilidad consistente")

        print("Contabilidad local sin pendientes (mes no sincronizado)")
        cuenta_local = sql(
            "INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo) VALUES (%s, '699-001', 'Gasto prueba local completa', 'gasto') RETURNING id",
            (rec_id,),
        )[0][0]
        sql(
            """
            INSERT INTO clasificaciones_manuales (tenant_id, factura_id, item_clave, cuenta_id, justificacion)
            SELECT tenant_id, factura_id, id::text, %s, 'Clasificación temporal de prueba local'
              FROM conceptos
             WHERE factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)
            """,
            (cuenta_local, rec_id, UUID_01),
        )
        h01_local_completa = hechos(expediente(UUID_01, tok_auditor))["contabilidad"]
        revisar(h01_local_completa["veredicto"] == "confirmado" and "misma base" in h01_local_completa["motivo"], "sin puente, si la contabilidad local del mes no tiene pendientes, la base igual vuelve a confirmarse")
        sql(
            "DELETE FROM clasificaciones_manuales WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)",
            (rec_id, rec_id, UUID_01),
        )

        print("Estatus ante el SAT: consulta, contradicción y caducidad")
        r = get_json("/api/v1/verdad/fuentes", tok_captura)
        datos_fuentes = r.json() if r.status_code == 200 else {}
        revisar(r.status_code == 200 and datos_fuentes["autoridades"][0]["clave"] == "sat_estatus" and datos_fuentes["autoridades"][-1]["clave"] == "copia_local", "la jerarquía de fuentes se consulta y ordena de mayor a menor autoridad")
        (pac_dir / "estatus.json").write_text(
            json.dumps({UUID_01: "vigente", UUID_03: {"estado": "cancelado", "codigo": "SAT-CANCELADO", "mensaje": "Cancelado por el emisor"}}),
            encoding="utf-8",
        )
        r = post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_fiscal)
        revisar(r.status_code == 200 and r.json()["estado"] == "vigente", "el fiscalista consulta el estatus de la factura 01 ante el PAC simulado")
        exp01 = expediente(UUID_01, tok_auditor)
        est01 = hechos(exp01)["estatus_sat"]
        revisar(est01["veredicto"] == "confirmado" and est01["autoridad"] == "sat_estatus" and est01["valor_verdad"] == "vigente", "la consulta al SAT confirma el estatus vigente de la factura 01")
        revisar(hechos(exp01)["respaldo_bancario"]["veredicto"] == "no_verificable" and exp01["veredicto"] == "parcial", "tras consultar el SAT sigue parcial por el respaldo bancario pendiente")
        r = post_json(f"/api/v1/sat/estatus/{UUID_03}", tok_fiscal)
        revisar(r.status_code == 200 and r.json()["estatus_factura"] == "cancelada", "el SAT informa la factura 03 como cancelada")
        exp03 = expediente(UUID_03, tok_auditor)
        revisar(hechos(exp03)["estatus_sat"]["veredicto"] == "confirmado" and hechos(exp03)["estatus_sat"]["valor_verdad"] == "cancelada", "la factura 03 queda confirmada como cancelada ante el SAT")
        sql("UPDATE facturas SET estatus_sat = 'vigente' WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_03))
        exp03 = expediente(UUID_03, tok_auditor)
        est03 = hechos(exp03)["estatus_sat"]
        revisar(est03["veredicto"] == "contradicho" and est03["autoridad"] == "sat_estatus" and est03["causante"] == "sistema" and est03["valor_afirmado"] == "vigente" and est03["valor_verdad"] == "cancelada", "si la copia local dice vigente y el SAT cancelada, es contradicción con causante del sistema")
        revisar(exp03["veredicto"] == "con_contradicciones" and hechos(exp03)["estatus_sat"]["huella_contradiccion"], "la contradicción de estatus marca el expediente y deja huella")
        sql("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_03))
        revisar(hechos(expediente(UUID_03, tok_auditor))["estatus_sat"]["veredicto"] == "confirmado", "al corregir la copia local el estatus vuelve a confirmarse")
        sql("UPDATE sat_estatus_cfdi SET consultado_en = now() - interval '45 days' WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        exp01 = expediente(UUID_01, tok_auditor)
        est01 = hechos(exp01)["estatus_sat"]
        revisar(est01["veredicto"] == "no_verificable" and "más de 30" in est01["motivo"] and exp01["veredicto"] == "parcial", "una consulta al SAT de hace 45 días ya no verifica el estatus")
        sql("UPDATE sat_estatus_cfdi SET consultado_en = now() WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        revisar(hechos(expediente(UUID_01, tok_auditor))["estatus_sat"]["veredicto"] == "confirmado", "al actualizar la consulta el estatus vuelve a confirmarse")

        print("Cruce con libro de IVA y contabilidad")
        sql("UPDATE facturas SET iva_trasladado = 160.01 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        exp_t = expediente(UUID_01, tok_auditor)
        h_t = hechos(exp_t)
        revisar(h_t["iva_libro"]["veredicto"] == "contradicho" and h_t["iva_libro"]["causante"] == "sistema" and "de IVA 0.01" in h_t["iva_libro"]["motivo"], f"si la copia local cambia el IVA, el libro de IVA del mes contradice al XML con causante del sistema [{h_t['iva_libro']['veredicto']}: {h_t['iva_libro']['motivo'][:200]}]")
        revisar(h_t["contabilidad"]["veredicto"] == "consistente", "la contabilidad sigue consistente porque cruza la base, no el IVA, y el borrador tiene pendientes")
        revisar(h_t["iva_trasladado"]["veredicto"] == "contradicho" and exp_t["veredicto"] == "con_contradicciones", "el campo IVA trasladado también contradice al XML y marca el expediente")
        sql("UPDATE facturas SET iva_trasladado = 160.00 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        revisar(hechos(expediente(UUID_01, tok_auditor))["iva_libro"]["veredicto"] == "consistente", "al corregir la copia local el cruce con el libro de IVA vuelve a quedar consistente (sin banco no se confirma el pago)")
        sql("UPDATE facturas SET subtotal = 1000.01 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        h_s = hechos(expediente(UUID_01, tok_auditor))
        revisar(h_s["contabilidad"]["veredicto"] == "contradicho" and h_s["contabilidad"]["causante"] == "sistema" and "diferencia 0.01" in h_s["contabilidad"]["motivo"], f"si la copia local cambia la base, las pólizas contradicen al XML con causante del sistema [{h_s['contabilidad']['veredicto']}: {h_s['contabilidad']['motivo'][:200]}]")
        revisar(h_s["iva_libro"]["veredicto"] == "contradicho" and "Diferencia de base 0.01" in h_s["iva_libro"]["motivo"], f"el libro de IVA también detecta la base alterada en la copia local [{h_s['iva_libro']['veredicto']}: {h_s['iva_libro']['motivo'][:200]}]")
        sql("UPDATE facturas SET subtotal = 1000.00 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        revisar(hechos(expediente(UUID_01, tok_auditor))["contabilidad"]["veredicto"] == "consistente", "al corregir la base el cruce contable vuelve a consistente, sin confirmar el borrador incompleto")
        sql("INSERT INTO iva_tratamiento_factura (tenant_id, factura_id, tratamiento, motivo) SELECT tenant_id, id, 'no_acreditable', 'Gasto sin requisitos fiscales' FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s ON CONFLICT (tenant_id, factura_id) DO UPDATE SET tratamiento = EXCLUDED.tratamiento, motivo = EXCLUDED.motivo", (rec_id, UUID_14))
        h14_na = hechos(expediente(UUID_14, tok_auditor))
        revisar(h14_na["iva_libro"]["veredicto"] == "consistente" and "no acreditables" in h14_na["iva_libro"]["motivo"] and "689.66" in h14_na["iva_libro"]["valor_afirmado"], f"una factura PPD marcada como no acreditable registra su pago parcial como no acreditable y no contradice al libro [{h14_na['iva_libro']['veredicto']}: {h14_na['iva_libro']['motivo'][:250]}]")
        sql("DELETE FROM iva_tratamiento_factura WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)", (rec_id, rec_id, UUID_14))

        print("Contradicción real, descarte como falso positivo y reapertura")
        sql("UPDATE facturas SET total = 1160.01 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        exp01 = expediente(UUID_01, tok_auditor)
        h01 = hechos(exp01)
        revisar(exp01["veredicto"] == "con_contradicciones" and exp01["contradictorios"] == 1, "una copia local con un centavo de más produce contradicción real")
        revisar(h01["total"]["veredicto"] == "contradicho" and h01["total"]["valor_afirmado"] == "1160.01" and h01["total"]["valor_verdad"] == "1160.00" and h01["total"]["causante"] == "sistema", "el hecho contradicho muestra valor local, valor del XML y causante del sistema")
        revisar(h01["cuadre_aritmetico"]["veredicto"] == "confirmado" and h01["huella_xml"]["veredicto"] == "confirmado", "el XML original y su recálculo siguen confirmados: el fallo es de la copia local, no del emisor")
        revisar(len(h01["total"]["huella_contradiccion"]) == 64, "la contradicción queda con huella de 64 caracteres")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descartar", tok_fiscal, {"motivo": "corto"})
        revisar(r.status_code in (400, 422), "un motivo de descarte demasiado corto se rechaza")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descartar", tok_captura, {"motivo": "Ajuste contable autorizado; pendiente corregir la copia local."})
        revisar(r.status_code == 403, "un capturista no puede descartar contradicciones como falso positivo")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descartar", tok_b, {"motivo": "Ajuste contable autorizado; pendiente corregir la copia local."})
        revisar(r.status_code == 404, "otra empresa no descarta hechos de una factura ajena")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/esquema_xsd/descartar", tok_fiscal, {"motivo": "Intento de descartar un hecho que no es contradicción."})
        revisar(r.status_code == 400 and "Solo se puede descartar" in r.json().get("detail", ""), "no se puede descartar un hecho confirmado o no verificable")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/no_existe/descartar", tok_fiscal, {"motivo": "Intento de descartar un hecho que no existe en el expediente."})
        revisar(r.status_code == 404, "descartar un hecho inexistente responde 404")
        motivo = "Ajuste contable autorizado; pendiente corregir la copia local."
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descartar", tok_fiscal, {"motivo": motivo})
        cuerpo = r.json() if r.status_code == 200 else {}
        exp01 = cuerpo.get("expediente", {})
        h01 = hechos(exp01) if exp01 else {}
        revisar(r.status_code == 200 and h01.get("total", {}).get("veredicto") == "descartado", "el fiscalista descarta la contradicción con motivo y queda como descartada")
        revisar(h01.get("total", {}).get("descarte", {}).get("motivo") == motivo and h01["total"]["descarte"]["descartado_por"], "el hecho descartado conserva motivo y autor del descarte")
        revisar(exp01["descartados"] == 1 and exp01["contradictorios"] == 0 and exp01["veredicto"] != "con_contradicciones", "el expediente deja de estar en contradicción y cuenta el falso positivo")
        resumen = get_json("/api/v1/verdad/resumen", tok_auditor, {"anio": 2026, "mes": 11}).json()
        fp = {(f["factura_uuid"], f["clave"]): f for f in resumen.get("falsos_positivos", [])}
        revisar((UUID_01, "total") in fp and fp[(UUID_01, "total")]["motivo_descarte"] == motivo, "el resumen del mes lista el falso positivo con su motivo")
        revisar(all(no_es_01_total(c) for c in resumen.get("contradicciones", [])), "el hecho descartado ya no aparece como contradicción abierta en el resumen")
        sql("UPDATE facturas SET total = 1160.02 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        exp01 = expediente(UUID_01, tok_auditor)
        h01 = hechos(exp01)
        revisar(exp01["veredicto"] == "con_contradicciones" and h01["total"]["veredicto"] == "contradicho" and exp01["descartados"] == 0, "si cambia la evidencia el descarte vence y la contradicción se reabre sola")
        revisar(h01["total"]["valor_afirmado"] == "1160.02" and "descarte" not in h01["total"], "el nuevo hecho contradicho muestra el valor nuevo sin descarte aplicado")
        activo = sql("SELECT activo FROM verdad_descartes WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s) AND clave = 'total'", (rec_id, rec_id, UUID_01))[0][0]
        revisar(activo is False, "el descarte viejo queda inactivo en la base")
        r = post_json(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descartar", tok_admin, {"motivo": "Segundo descarte tras cambiar la evidencia de la copia local."})
        revisar(r.status_code == 200 and r.json()["hecho"]["veredicto"] == "descartado", "el administrador puede descartar la nueva contradicción")
        r = cliente.delete(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descarte", headers=cab(tok_captura))
        revisar(r.status_code == 403, "un capturista no puede reabrir un hecho descartado")
        r = cliente.delete(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descarte", headers=cab(tok_fiscal))
        revisar(r.status_code == 200 and r.json()["hecho"]["veredicto"] == "contradicho", "el fiscalista reabre la contradicción quitando el descarte")
        r = cliente.delete(f"/api/v1/verdad/facturas/{UUID_01}/hechos/total/descarte", headers=cab(tok_fiscal))
        revisar(r.status_code == 404, "sin descarte activo, reabrir responde 404")
        sql("UPDATE facturas SET total = 1160.00 WHERE tenant_id = %s AND uuid_cfdi = %s", (rec_id, UUID_01))
        exp01 = expediente(UUID_01, tok_auditor)
        revisar(hechos(exp01)["total"]["veredicto"] == "confirmado" and exp01["contradictorios"] == 0 and exp01["descartados"] == 0, "al corregir la copia local el total vuelve a confirmarse contra el XML")

        print("Respaldo bancario y conciliación")
        r = post_json("/api/v1/banco/cuentas", tok_fiscal, {"banco": "BBVA", "nombre": "Operativa", "cuenta": "0123456789", "moneda": "MXN"})
        cuenta_id = r.json()["cuenta"]["id"] if r.status_code == 201 else None
        revisar(r.status_code == 201, "se crea la cuenta bancaria de prueba")
        r = cliente.post(
            "/api/v1/banco/estados",
            files={"archivo": ("VERDAD_NOV.csv", CSV_VERDAD, "text/csv")},
            data={"cuenta_id": cuenta_id}, headers=cab(tok_fiscal),
        )
        imp = r.json() if r.status_code == 201 else {}
        auto = imp.get("auto_conciliacion", {})
        revisar(r.status_code == 201 and auto.get("conciliados") == 2, "la importación bancaria concilia automáticamente 2 movimientos (factura 01 y REP 8888)")
        objetivos = {d["objetivo_uuid"] for d in auto.get("detalle", [])}
        revisar(objetivos == {UUID_01, UUID_REP_09}, "los enlaces automáticos son la factura 01 y el REP 8888")
        exp01 = expediente(UUID_01, tok_auditor)
        h01 = hechos(exp01)
        revisar(h01["respaldo_bancario"]["veredicto"] == "confirmado" and h01["respaldo_bancario"]["autoridad"] == "banco" and h01["respaldo_bancario"]["valor_verdad"] == "Respaldado en banco: 1160.00 MXN", "el movimiento bancario respalda la factura 01 al centavo")
        revisar(exp01["veredicto"] == "parcial" and exp01["no_verificables"] == 4 and exp01["contradictorios"] == 0, "con XML, SAT, banco, IVA y contabilidad consistente, la factura 01 sigue parcial por los 4 hechos criptográficos no verificables y el borrador contable pendiente")
        exp09 = expediente(UUID_09, tok_auditor)
        h09 = hechos(exp09)
        revisar(h09["respaldo_bancario"]["veredicto"] == "confirmado" and h09["respaldo_bancario"]["valor_verdad"] == "REP con respaldo bancario: 1/1", "el pago PPD de la factura 09 queda respaldado por el banco a través de su REP")
        revisar(h09["pagos_rep"]["veredicto"] == "consistente" and exp09["veredicto"] == "parcial", "el pago parcial sigue siendo consistente y el expediente parcial por el estatus SAT")
        movs = get_json("/api/v1/banco/movimientos", tok_admin, {"cuenta_id": cuenta_id, "estado": "sin_conciliar", "limite": 50}).json()["movimientos"]
        mov_9500 = next((m for m in movs if m["importe"] == "9500.00"), None)
        revisar(mov_9500 is not None, "el cargo de 9,500.00 queda sin conciliar")
        r = post_json(f"/api/v1/banco/movimientos/{mov_9500['id']}/conciliar", tok_fiscal, {"tipo_objetivo": "factura", "objetivo_uuid": UUID_04})
        revisar(r.status_code == 200 and r.json()["conciliacion"]["diferencia"] == "33.33", "conciliación manual con diferencia de 33.33 contra la factura 04")
        exp04 = expediente(UUID_04, tok_auditor)
        h04 = hechos(exp04)
        revisar(h04["respaldo_bancario"]["veredicto"] == "contradicho" and h04["respaldo_bancario"]["causante"] == "interno", "un respaldo bancario que no cubre el total es contradicción real con causante interno")
        revisar(h04["respaldo_bancario"]["valor_verdad"] == "Respaldado en banco: 9500.00 MXN" and "diferencia 33.33" in h04["respaldo_bancario"]["motivo"], "la contradicción bancaria muestra lo respaldado y la diferencia")
        revisar(exp04["veredicto"] == "con_contradicciones", "la factura 04 queda con contradicciones por el respaldo bancario parcial")
        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_9500['id']}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "el fiscalista desconcilia el movimiento de 9,500.00")
        exp04 = expediente(UUID_04, tok_auditor)
        revisar(hechos(exp04)["respaldo_bancario"]["veredicto"] == "no_verificable" and exp04["contradictorios"] == 0, "al desconciliar, el respaldo vuelve a no verificable y desaparece la contradicción")

        print("Orden de compra")
        sql("INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) VALUES (%s, %s, 'OC-1', 'NDI150203K21', 1000.00, true)", (rec_id, UUID_03))
        h03 = hechos(expediente(UUID_03, tok_auditor))
        revisar(h03["orden_compra"]["veredicto"] == "confirmado" and h03["orden_compra"]["valor_verdad"] == "1000.00 MXN", "una orden de compra aprobada por el mismo total confirma el hecho")
        sql("UPDATE cotizaciones SET monto = 999.99 WHERE tenant_id = %s AND uuid_factura = %s AND folio = 'OC-1'", (rec_id, UUID_03))
        exp03 = expediente(UUID_03, tok_auditor)
        oc = hechos(exp03)["orden_compra"]
        revisar(oc["veredicto"] == "contradicho" and oc["causante"] == "interno" and "diferencia 0.01 MXN" in oc["motivo"], "una OC aprobada con un centavo menos contradice con diferencia visible")
        sql("UPDATE cotizaciones SET monto = 1000.00, aprobada = false WHERE tenant_id = %s AND uuid_factura = %s AND folio = 'OC-1'", (rec_id, UUID_03))
        oc = hechos(expediente(UUID_03, tok_auditor))["orden_compra"]
        revisar(oc["veredicto"] == "contradicho" and "no está aprobada" in oc["motivo"], "una OC sin aprobar contradice el hecho")
        sql("UPDATE cotizaciones SET aprobada = true WHERE tenant_id = %s AND uuid_factura = %s AND folio = 'OC-1'", (rec_id, UUID_03))
        sql("INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) VALUES (%s, %s, 'OC-USD', 'NDI150203K21', 1160.00, true)", (rec_id, UUID_05))
        oc_usd = hechos(expediente(UUID_05, tok_auditor))["orden_compra"]
        revisar(oc_usd["veredicto"] == "no_verificable" and "no guarda moneda" in oc_usd["motivo"], "una factura en moneda extranjera no se compara contra una OC sin moneda")
        revisar(hechos(expediente(UUID_03, tok_auditor))["orden_compra"]["veredicto"] == "confirmado", "al aprobar y corregir la OC el hecho vuelve a confirmarse")

        print("Resumen del periodo y aislamiento")
        r = post_json("/api/v1/verdad/periodo/verificar", tok_captura, {"anio": 2026, "mes": 11})
        revisar(r.status_code == 403, "un capturista no puede verificar el periodo completo")
        r = post_json("/api/v1/verdad/periodo/verificar", tok_auditor, {"anio": 2026, "mes": 11})
        res = r.json() if r.status_code == 200 else {}
        revisar(r.status_code == 200 and res.get("facturas") == 11 and sum(res.get("veredictos", {}).values()) == 11, "el periodo verifica las 11 facturas de noviembre y reparte todos los veredictos")
        revisar(res.get("veredictos") == {"verificado": 0, "parcial": 7, "con_contradicciones": 4, "no_verificable": 0, "sin_verificar": 0}, "veredictos del periodo: 0 verificadas (los sellos de los XML de ejemplo no son verificables), 7 parciales y 4 con contradicciones")
        revisar(res.get("sin_verificar") == [], "no quedan facturas sin verificar en noviembre")
        pares = {(c["factura_uuid"], c["clave"]) for c in res.get("contradicciones", [])}
        esperadas = {
            (UUID_02, "cuadre_aritmetico"), (UUID_05, "cuadre_aritmetico"), (UUID_05, "validez_xml"),
            (UUID_06, "cuadre_aritmetico"), (UUID_13, "cuadre_aritmetico"), (UUID_13, "esquema_xsd"),
        }
        revisar(pares == esperadas, "contradicciones del periodo: tasa inválida (02), tipo de cambio (05), nota sin origen (06) y sin conceptos (13) con XSD inválido")
        revisar(all(c["motivo"] and c["autoridad"] in ("recalculo", "xml_original") for c in res.get("contradicciones", [])), "cada contradicción trae motivo y autoridad del recálculo o del XML original")
        revisar((UUID_16, "esquema_xsd") not in pares, "una clave fuera del catálogo local no se marca como contradicción del SAT")
        revisar(res.get("falsos_positivos") == [], "tras corregir y reabrir no quedan falsos positivos activos en el periodo")
        faltan = res.get("faltantes_por_clave", {})
        revisar(faltan.get("estatus_sat") == 9 and faltan.get("esquema_xsd") == 1 and faltan.get("respaldo_bancario") == 8, "datos faltantes: 9 estatus SAT sin consultar, 1 XSD no verificable y 8 respaldos bancarios pendientes")
        revisar(all(faltan.get(clave) == 11 for clave in ("certificado_emisor", "sello_emisor", "sello_sat", "cadena_confianza")), "los 4 hechos criptográficos quedan no verificables en las 11 facturas de ejemplo")
        revisar(faltan.get("iva_libro") == 2 and faltan.get("contabilidad") == 2, "libro de IVA y contabilidad quedan no verificables solo en 2 facturas: la cancelada (03) y la de moneda extranjera (05)")
        revisar(res.get("hechos", {}).get("contradictorios") == 6 and len(res.get("contradicciones", [])) == 6, "el periodo tiene 6 hechos contradichos en 4 facturas y coinciden con la lista")
        r = get_json("/api/v1/verdad/resumen", tok_admin, {"anio": 2026, "mes": 12})
        res_dic = r.json() if r.status_code == 200 else {}
        revisar(r.status_code == 200 and res_dic.get("facturas") == 0 and res_dic.get("contradicciones") == [] and res_dic.get("veredictos", {}).get("sin_verificar") == 0, "diciembre no tiene facturas ni contradicciones")
        r = get_json("/api/v1/verdad/resumen", tok_b, {"anio": 2026, "mes": 11})
        revisar(r.status_code == 200 and r.json().get("facturas") == 0 and r.json().get("hechos", {}).get("total") == 0, "otra empresa no ve facturas ni hechos en su resumen")
        r = get_json(f"/api/v1/verdad/facturas/{UUID_01}", tok_b)
        revisar(r.status_code == 404, "otra empresa no ve el expediente de una factura ajena")
        revisar(get_json(f"/api/v1/verdad/facturas/{UUID_01}").status_code == 401, "sin sesión el expediente responde 401")
        revisar(get_json("/api/v1/verdad/facturas/no-es-uuid", tok_admin).status_code == 400, "un UUID mal formado responde 400")
        revisar(get_json(f"/api/v1/verdad/facturas/{UUID_AJENA}", tok_admin).status_code == 404, "una factura inexistente responde 404")
        revisar(get_json("/api/v1/verdad/resumen", tok_admin, {"anio": 2026, "mes": 13}).status_code in (400, 422), "un mes inválido se rechaza en el resumen")
        with psycopg.connect(dsn) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(emi_id),))
            ajenos = con.execute("SELECT count(*) FROM verdad_expedientes").fetchone()[0]
            ajenos_h = con.execute("SELECT count(*) FROM verdad_hechos").fetchone()[0]
        revisar(ajenos == 0 and ajenos_h == 0, "RLS: la emisora no ve expedientes ni hechos de la receptora")

        print("PUE pagada en otro mes: aviso y libro no confirmado")
        mov_01 = sql(
            """
            SELECT c.movimiento_id
              FROM conciliaciones_bancarias c
              JOIN facturas f ON f.id = c.objetivo_id
             WHERE c.tipo_objetivo = 'factura' AND f.tenant_id = %s AND f.uuid_cfdi = %s
            """,
            (rec_id, UUID_01),
        )[0][0]
        r = cliente.delete(f"/api/v1/banco/movimientos/{mov_01}/conciliar", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "se desconcilió el pago de la factura 01 para moverlo de mes")
        sql("UPDATE movimientos_bancarios SET fecha = '2026-12-02' WHERE tenant_id = %s AND id = %s", (rec_id, mov_01))
        r = post_json(
            f"/api/v1/banco/movimientos/{mov_01}/conciliar", tok_fiscal,
            {"tipo_objetivo": "factura", "objetivo_uuid": UUID_01},
        )
        revisar(r.status_code == 200, "el pago de la factura 01 se concilia en diciembre")
        r = get_json("/api/v1/iva/libro", tok_auditor, {"anio": 2026, "mes": 11})
        libro_nov = r.json() if r.status_code == 200 else {}
        aviso = next((a for a in libro_nov.get("avisos", []) if a.get("factura_uuid") == UUID_01), None)
        revisar(
            aviso is not None and aviso["tipo"] == "pue_pago_otro_mes" and aviso["fecha_pago"] == "2026-12-02",
            "el libro de noviembre avisa la PUE pagada en diciembre con la fecha del movimiento",
        )
        exp01 = expediente(UUID_01, tok_auditor)
        h01 = hechos(exp01)
        revisar(
            h01["iva_libro"]["veredicto"] == "consistente" and "periodo" in h01["iva_libro"]["motivo"]
            and any("2026-12-02" in str(e.get("referencia", "")) for e in h01["iva_libro"]["evidencia"]),
            "la Fuente de verdad no confirma el libro del mes si el pago conciliado es de otro mes",
        )
        revisar(h01["respaldo_bancario"]["veredicto"] == "confirmado" and h01["respaldo_bancario"]["valor_verdad"] == "Respaldado en banco: 1160.00 MXN", "el respaldo bancario de la factura 01 sigue confirmado con la fecha de diciembre")

        print("XML original ausente y limpieza de hechos viejos")
        ruta = sql(
            """
            SELECT t.parametros->>'ruta_relativa'
              FROM trabajos t JOIN facturas f ON f.xml_hash = t.sha256
             WHERE f.tenant_id = %s AND f.uuid_cfdi = %s AND t.tipo = 'importacion'
             LIMIT 1
            """,
            (rec_id, UUID_04),
        )[0][0]
        archivo = pathlib.Path(os.environ["AUDITORIA_ARCHIVOS"]) / ruta
        respaldo = archivo.with_name(archivo.name + ".bak")
        archivo.rename(respaldo)
        try:
            exp04 = expediente(UUID_04, tok_auditor)
            h04 = hechos(exp04)
            revisar(h04["huella_xml"]["veredicto"] == "no_verificable" and "No se encontró el archivo XML original" in h04["huella_xml"]["motivo"], "sin XML original en el almacén la huella queda no verificable con motivo")
            revisar("total" not in h04 and "cuadre_aritmetico" not in h04, "sin XML original no se inventan hechos de campos ni de recálculo")
            revisar(exp04["veredicto"] == "no_verificable" and exp04["confirmados"] == 0, "sin XML, SAT ni banco la factura 04 queda no verificable")
            claves_db = {f[0] for f in sql("SELECT clave FROM verdad_hechos WHERE tenant_id = %s AND factura_id = (SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s)", (rec_id, rec_id, UUID_04))}
            revisar("total" not in claves_db and claves_db == {"huella_xml", "estatus_sat", "respaldo_bancario"}, "los hechos viejos se borran de la base al cambiar la evidencia")
        finally:
            respaldo.rename(archivo)
        exp04 = expediente(UUID_04, tok_auditor)
        revisar(hechos(exp04)["huella_xml"]["veredicto"] == "confirmado" and hechos(exp04)["total"]["veredicto"] == "confirmado", "al volver el XML original la verificación se recupera")

        print("Bitácora de descartes y reaperturas")
        r = get_json("/api/v1/bitacora", tok_auditor, {"limite": 500})
        eventos = r.json().get("eventos", []) if r.status_code == 200 else []
        descartes = [e for e in eventos if e["evento"] == "verdad_hecho_descartado"]
        reaperturas = [e for e in eventos if e["evento"] == "verdad_hecho_reabierto"]
        revisar(len(descartes) >= 2 and any(e["detalle"].get("clave") == "total" and e["detalle"].get("motivo") for e in descartes), "la bitácora registra los descartes con clave y motivo")
        revisar(len(reaperturas) >= 1 and all(e["detalle"].get("clave") == "total" for e in reaperturas), "la bitácora registra la reapertura del hecho")
        cadena = get_json("/api/v1/bitacora/verificar", tok_auditor)
        revisar(cadena.status_code == 200 and cadena.json().get("valida") is True, "la cadena firmada de la bitácora sigue siendo válida con los eventos nuevos")
    finally:
        os.environ["AUDITORIA_PAC_MODO"] = modos_previos[0] or "simulado"
        os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = modos_previos[1] or str(pac_dir)
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def no_es_01_total(contradiccion: dict) -> bool:
    return not (contradiccion.get("factura_uuid") == UUID_01 and contradiccion.get("clave") == "total")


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
    print("Todas las pruebas de la fuente de verdad pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
