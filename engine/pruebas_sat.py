"""Pruebas de M6: conector SAT/PAC con proveedor simulado, cola y estatus.

Nivel 1 (sin base): contrato del PAC, PAC simulado (solicitar, consultar,
paquetes ZIP, estatus, rechazos y fallas transitorias), validaciones de
periodo, espera exponencial y lectura segura de paquetes ZIP.

Nivel 2 (PostgreSQL, API y worker): dos empresas (receptora GHA y emisora NDI)
más una ajena. Descarga de un mes completo por empresa con paquetes múltiples,
ingesta por el contrato único (facturas y complementos de pago), XML rotos o
sin timbre rechazados con motivo visible, deduplicación al volver a descargar,
periodo sin CFDI, reintentos con espera exponencial, agotamiento de reintentos
y reintento manual, rechazo del PAC, cancelación, consulta de estatus con
historial y actualización de la factura, permisos por rol, aislamiento por
empresa, bitácora y cadena firmada.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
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
GHA = "GHA180912Q34"
NDI = "NDI150203K21"
AJENA = "CON240516AB1"
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_10 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
UUID_REP_1 = "88888888-8888-8888-8888-888888888888"
UUID_REP_2 = "dddddddd-dddd-dddd-dddd-dddddddddddd"

FIXTURES_NDI_EMITIDAS = (
    "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "06_nota_credito_sin_relacion.xml",
    "07_sin_timbre.xml", "09_ppd_factura.xml", "12_mal_formado.xml",
    "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "16_clave_fuera_catalogo.xml",
)
FIXTURES_GHA_RECIBIDAS = (
    "01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "03_exento.xml",
    "04_retenciones_honorarios.xml", "05_usd_sin_tipo_cambio.xml",
    "06_nota_credito_sin_relacion.xml", "08_rep_pago.xml", "09_ppd_factura.xml",
    "13_sin_conceptos.xml", "14_ppd_factura_2.xml", "15_rep_saldo_mal.xml",
    "16_clave_fuera_catalogo.xml",
)


def _zip_bytes(entradas: list[tuple[str, bytes]]) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in entradas:
            zf.writestr(nombre, datos)
    return salida.getvalue()


def xml_fresco(uuid_nuevo: str, fecha: str = "2027-01-15T10:15:30") -> bytes:
    """Copia la factura de ejemplo con otro UUID y fecha para que sea un CFDI nuevo."""
    texto = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
    texto = texto.replace(UUID_01, uuid_nuevo)
    texto = texto.replace("2026-11-20T10:15:30", fecha).replace("2026-11-20T10:16:00", fecha)
    return texto.encode("utf-8")


# --- nivel 1 ----------------------------------------------------------------
def probar_unidad() -> None:
    import pac
    import sat

    print("Validación de solicitudes y espera exponencial")
    revisar(sat.validar_solicitud(" EMITIDAS ", "2026", "11") == ("emitidas", 2026, 11), "normaliza tipo, año y mes")
    for args, motivo in [
        (("otro", 2026, 11), "tipo inválido"),
        (("emitidas", 1999, 11), "año fuera de rango"),
        (("emitidas", 2026, 13), "mes 13"),
        (("recibidas", "dosmil", 11), "año no numérico"),
    ]:
        try:
            sat.validar_solicitud(*args)
            revisar(False, f"rechaza {motivo}")
        except ValueError:
            revisar(True, f"rechaza {motivo}")
    revisar(sat.espera_segundos(1, base=10) == 10, "espera paso 1 = base")
    revisar(sat.espera_segundos(2, base=10) == 20, "espera paso 2 = 2x base")
    revisar(sat.espera_segundos(4, base=10) == 80, "espera paso 4 = 8x base")
    revisar(sat.espera_segundos(12, base=10) == 640, "espera exponencial se acota en 2^6")
    revisar(sat.espera_segundos(3, base=1000) == 3600, "espera nunca supera una hora")
    previo = os.environ.get("AUDITORIA_SAT_REVISION_SEGUNDOS")
    os.environ["AUDITORIA_SAT_REVISION_SEGUNDOS"] = "45"
    try:
        revisar(sat.espera_base_segundos() == 45 and sat.espera_segundos(2) == 90, "lee la base de la variable de entorno")
    finally:
        if previo is None:
            os.environ.pop("AUDITORIA_SAT_REVISION_SEGUNDOS", None)
        else:
            os.environ["AUDITORIA_SAT_REVISION_SEGUNDOS"] = previo
    revisar(sat.MAPA_ESTATUS_FACTURA == {"vigente": "vigente", "cancelado": "cancelada", "no_encontrado": "no_encontrada"}, "mapea el estatus del PAC a estatus_sat de facturas")

    print("Programación mensual: validación y próxima ejecución")
    revisar(sat.validar_programacion(True, 2, "09:30") == (True, 2, "09:30"), "valida una programación correcta")
    for args, motivo in [
        ((True, 0, "08:00"), "día 0"),
        ((True, 29, "08:00"), "día 29"),
        ((True, 1, "8:00"), "hora sin dos dígitos"),
        ((True, 1, "24:00"), "hora 24:00"),
        (("si", 1, "08:00"), "activa que no es booleano"),
    ]:
        try:
            sat.validar_programacion(*args)
            revisar(False, f"rechaza programación con {motivo}")
        except ValueError:
            revisar(True, f"rechaza programación con {motivo}")
    antes = datetime(2027, 2, 1, 13, 0, tzinfo=timezone.utc)  # 07:00 en CDMX
    despues = datetime(2027, 2, 1, 14, 0, tzinfo=timezone.utc)  # 08:00 en CDMX
    revisar(sat.proxima_ejecucion(1, "08:00", antes).astimezone(timezone.utc) == despues, "antes de la hora toca el mismo día en horario de México")
    marzo = datetime(2027, 3, 1, 14, 0, tzinfo=timezone.utc)
    revisar(sat.proxima_ejecucion(1, "08:00", despues).astimezone(timezone.utc) == marzo, "justo en la hora pasa al mes siguiente")
    enero = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)
    revisar(sat.proxima_ejecucion(1, "08:00", datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)).astimezone(timezone.utc) == enero, "en diciembre brinca al enero siguiente")
    por_omision = sat.programacion_publica(None, ahora=antes)
    revisar(por_omision["activa"] is False and por_omision["dia_mes"] == 1 and por_omision["hora"] == "08:00" and por_omision["origen"] == "defecto" and por_omision["proxima_ejecucion"] is None and por_omision["zona_horaria"] == "America/Mexico_City", "sin fila la programación es por defecto e inactiva")
    guardada = sat.programacion_publica({"activa": True, "dia_mes": 1, "hora": "08:00", "actualizado_en": antes}, ahora=antes)
    revisar(guardada["origen"] == "guardado" and datetime.fromisoformat(guardada["proxima_ejecucion"]).astimezone(timezone.utc) == despues, "una programación guardada activa calcula su próxima ejecución")

    print("Lectura segura de paquetes ZIP")
    xml_a = b"<cfdi:a/>"
    xml_b = b"<cfdi:b/>"
    datos = _zip_bytes([
        ("carpeta/b.xml", xml_b),
        ("a.xml", xml_a),
        ("notas.txt", b"hola"),
        ("__MACOSX/._a.xml", b"basura"),
        ("otra/._a.xml", b"basura"),
    ])
    archivos, ignorados = sat.leer_paquete_zip(datos)
    revisar([n for n, _ in archivos] == ["a.xml", "b.xml"] and [d for _, d in archivos] == [xml_a, xml_b], "extrae solo los XML con sus bytes exactos, ordenados por nombre")
    revisar("notas.txt" in ignorados and "._a.xml" in ignorados and "._a.xml" in ignorados, "ignora archivos que no son XML y metadatos de macOS")
    revisar(len(archivos) == 2, "un XML en subcarpeta se entrega por su nombre base")
    for malo, motivo in [((b""), "paquete vacío"), ((b"esto no es zip"), "archivo que no es ZIP")]:
        try:
            sat.leer_paquete_zip(malo)
            revisar(False, f"rechaza {motivo}")
        except sat.PaqueteInvalido:
            revisar(True, f"rechaza {motivo}")
    previo_archivos = os.environ.get("AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE")
    os.environ["AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE"] = "2"
    try:
        try:
            sat.leer_paquete_zip(_zip_bytes([("a.xml", b"<a/>"), ("b.xml", b"<b/>"), ("c.xml", b"<c/>")]))
            revisar(False, "rechaza paquete con más archivos que el máximo")
        except sat.PaqueteInvalido as error:
            revisar("máximo de 2 archivos" in str(error), "rechaza paquete con más archivos que el máximo")
    finally:
        if previo_archivos is None:
            os.environ.pop("AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE", None)
        else:
            os.environ["AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE"] = previo_archivos
    previo_mb = os.environ.get("AUDITORIA_SAT_MAX_PAQUETE_MB")
    os.environ["AUDITORIA_SAT_MAX_PAQUETE_MB"] = "1"
    try:
        grande = _zip_bytes([("grande.xml", b"x" * (1024 * 1024 + 10))])
        try:
            sat.leer_paquete_zip(grande)
            revisar(False, "rechaza paquete que excede el tamaño descomprimido")
        except sat.PaqueteInvalido as error:
            revisar("tamaño máximo descomprimido" in str(error), "rechaza paquete que excede el tamaño descomprimido")
    finally:
        if previo_mb is None:
            os.environ.pop("AUDITORIA_SAT_MAX_PAQUETE_MB", None)
        else:
            os.environ["AUDITORIA_SAT_MAX_PAQUETE_MB"] = previo_mb
    revisar(sat.leer_paquete_zip(_zip_bytes([])) == ([], []), "un ZIP sin archivos devuelve listas vacías")

    print("Fábrica del PAC y configuración")
    claves = ("AUDITORIA_PAC_MODO", "AUDITORIA_PAC_SIMULADO_DIR")
    previos = {clave: os.environ.get(clave) for clave in claves}
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_pac_unit_"))
    try:
        for clave in claves:
            os.environ.pop(clave, None)
        revisar(pac.modo_pac() == "no_configurado", "sin variable el modo es no_configurado")
        try:
            pac.proveedor_pac()
            revisar(False, "sin modo el proveedor falla")
        except pac.PacNoConfigurado:
            revisar(True, "sin modo el proveedor falla con PacNoConfigurado")
        os.environ["AUDITORIA_PAC_MODO"] = "simulado"
        try:
            pac.proveedor_pac()
            revisar(False, "modo simulado sin directorio falla")
        except pac.PacNoConfigurado:
            revisar(True, "modo simulado sin directorio falla")
        os.environ["AUDITORIA_PAC_MODO"] = "sat"
        os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(tmp)
        revisar(pac.modo_pac() == "sat", "el modo sat se reconoce para la descarga directa del SAT")
        try:
            pac.proveedor_pac()
            revisar(False, "modo sat sin empresa falla")
        except pac.PacNoConfigurado as error:
            revisar("empresa" in str(error).lower(), "modo sat sin empresa explica que falta indicar la empresa")
        os.environ["AUDITORIA_PAC_MODO"] = "otro"
        revisar(pac.modo_pac() == "no_soportado", "un modo desconocido se reporta como no_soportado")
        try:
            pac.proveedor_pac()
            revisar(False, "modo no soportado falla")
        except pac.PacNoConfigurado as error:
            revisar("no existe" in str(error).lower(), "modo no soportado explica que el modo no existe")
        os.environ["AUDITORIA_PAC_MODO"] = "simulado"
        sim = pac.proveedor_pac()
        revisar(isinstance(sim, pac.PacSimulado) and sim.modo == "simulado", "modo simulado construye PacSimulado")

        print("PAC simulado: solicitar, consultar, paquetes, rechazo, vencida y fallas")
        base = tmp / "fuente"
        carpeta = base / NDI / "emitidas" / "2026-11"
        carpeta.mkdir(parents=True)
        (carpeta / "a.xml").write_bytes(xml_a)
        (carpeta / "b.xml").write_bytes(xml_b)
        (carpeta / "c.xml").write_bytes(b"<cfdi:c/>")
        (carpeta / "leeme.txt").write_text("no es xml", encoding="utf-8")
        control = base / "_simulado_control.json"
        estatus = base / "estatus.json"
        sim = pac.PacSimulado(base)

        for args, motivo in [
            (("mal", "emitidas", 2026, 11), "RFC inválido"),
            ((NDI, "otro", 2026, 11), "tipo inválido"),
            ((NDI, "emitidas", 2026, 13), "mes inválido"),
        ]:
            try:
                sim.solicitar_descarga(*args)
                revisar(False, f"PAC simulado rechaza {motivo}")
            except pac.ErrorPacPermanente:
                revisar(True, f"PAC simulado rechaza {motivo}")

        control.write_text(json.dumps({"consultas_en_proceso": 1, "tamano_paquete": 2}), encoding="utf-8")
        solicitud = sim.solicitar_descarga(NDI, "emitidas", 2026, 11)
        id_sim = solicitud["id_solicitud"]
        revisar(solicitud["estado"] == "pendiente" and id_sim.startswith("SIM-E2611-"), "solicitar devuelve id y estado pendiente")
        consulta1 = sim.consultar_solicitud(id_sim)
        revisar(consulta1["estado"] == "en_proceso" and consulta1["paquetes"] == [], "primera consulta responde en_proceso")
        consulta2 = sim.consultar_solicitud(id_sim)
        revisar(consulta2["estado"] == "terminada" and len(consulta2["paquetes"]) == 2 and [p["cfdis"] for p in consulta2["paquetes"]] == [2, 1], "segunda consulta termina con 2 paquetes de 2 y 1 CFDI")
        revisar(sim.consultar_solicitud(id_sim)["paquetes"] == consulta2["paquetes"], "consultar de nuevo conserva los mismos paquetes")
        zip1 = sim.descargar_paquete(id_sim, consulta2["paquetes"][0]["id"])
        with zipfile.ZipFile(io.BytesIO(zip1)) as zf:
            nombres = zf.namelist()
            contenido = {n: zf.read(n) for n in nombres}
        revisar(nombres == ["a.xml", "b.xml"] and contenido["a.xml"] == xml_a and contenido["b.xml"] == xml_b and "leeme.txt" not in nombres, "el paquete es un ZIP con los XML exactos del lote")
        zip2 = sim.descargar_paquete(id_sim, consulta2["paquetes"][1]["id"])
        with zipfile.ZipFile(io.BytesIO(zip2)) as zf:
            revisar(zf.namelist() == ["c.xml"], "el segundo paquete trae el XML restante")
        for args, motivo in [((id_sim, "PKG-MALO"), "paquete desconocido"), (("SIM-NO-EXISTE", "x"), "solicitud desconocida")]:
            try:
                sim.descargar_paquete(*args)
                revisar(False, f"PAC simulado rechaza {motivo}")
            except pac.ErrorPacPermanente:
                revisar(True, f"PAC simulado rechaza {motivo}")

        vacia = sim.solicitar_descarga(NDI, "emitidas", 2026, 10)
        sim.consultar_solicitud(vacia["id_solicitud"])
        fin_vacia = sim.consultar_solicitud(vacia["id_solicitud"])
        revisar(fin_vacia["estado"] == "terminada" and fin_vacia["paquetes"] == [] and "sin CFDI" in fin_vacia["mensaje"], "un periodo sin archivos termina con cero paquetes")

        control.write_text(json.dumps({"rechazar_solicitud": True, "rechazo_codigo": "SAT-403", "rechazo_mensaje": "Periodo fuera de rango"}), encoding="utf-8")
        rechazada = sim.solicitar_descarga(NDI, "emitidas", 2026, 11)
        revisar(rechazada["estado"] == "rechazada" and rechazada["id_solicitud"] is None and rechazada["codigo"] == "SAT-403" and rechazada["mensaje"] == "Periodo fuera de rango", "el control de rechazo devuelve estado rechazada con código y mensaje")

        control.write_text(json.dumps({"vencida": True}), encoding="utf-8")
        vencida = sim.solicitar_descarga(NDI, "emitidas", 2026, 11)
        revisar(sim.consultar_solicitud(vencida["id_solicitud"])["estado"] == "vencida", "el control de vencida responde vencida")

        control.write_text(json.dumps({"consultas_en_proceso": 1, "tamano_paquete": 2, "fallar_consultar": 2}), encoding="utf-8")
        fallas = 0
        for _ in range(2):
            try:
                sim.consultar_solicitud(id_sim)
            except pac.ErrorPacReintentable:
                fallas += 1
        revisar(fallas == 2 and sim.consultar_solicitud(id_sim)["estado"] == "terminada", "dos fallas transitorias de consulta se agotan y la tercera responde bien")

        control.write_text(json.dumps({"tamano_paquete": 2, "fallar_paquetes": 1}), encoding="utf-8")
        try:
            sim.descargar_paquete(id_sim, consulta2["paquetes"][0]["id"])
            revisar(False, "falla transitoria de paquete se levanta")
        except pac.ErrorPacReintentable:
            revisar(True, "falla transitoria de paquete se levanta")
        revisar(len(sim.descargar_paquete(id_sim, consulta2["paquetes"][0]["id"])) > 0, "tras consumir la falla el paquete se descarga")

        control.write_text(json.dumps({"fallar_solicitar": 1}), encoding="utf-8")
        try:
            sim.solicitar_descarga(NDI, "emitidas", 2026, 11)
            revisar(False, "falla transitoria al solicitar se levanta")
        except pac.ErrorPacReintentable:
            revisar(True, "falla transitoria al solicitar se levanta")
        revisar(sim.solicitar_descarga(NDI, "emitidas", 2026, 11)["estado"] == "pendiente", "tras consumir la falla la solicitud se acepta")

        print("PAC simulado: consulta de estatus")
        control.write_text("{}", encoding="utf-8")
        uuid_a = "11111111-1111-1111-1111-111111111111"
        uuid_b = "22222222-2222-2222-2222-222222222222"
        uuid_c = "33333333-3333-3333-3333-333333333333"
        vigente = sim.consultar_estatus(uuid_a, NDI, GHA, Decimal("1160.00"))
        revisar(vigente["estado"] == "vigente" and vigente["codigo"] == "SAT-VIGENTE", "sin archivo de estatus el CFDI está vigente")
        estatus.write_text(json.dumps({
            uuid_a: "cancelado",
            uuid_b: {"estado": "no_encontrado", "codigo": "SAT-404", "mensaje": "No localizado en el SAT"},
        }), encoding="utf-8")
        cancelado = sim.consultar_estatus(uuid_a.upper(), NDI, GHA, Decimal("1160.00"))
        revisar(cancelado["estado"] == "cancelado" and cancelado["codigo"] == "SAT-CANCELADO" and cancelado["uuid_cfdi"] == uuid_a, "el estatus cancelado se lee y el UUID se normaliza")
        no_encontrado = sim.consultar_estatus(uuid_b, NDI, GHA, Decimal("1160.00"))
        revisar(no_encontrado["estado"] == "no_encontrado" and no_encontrado["codigo"] == "SAT-404" and no_encontrado["mensaje"] == "No localizado en el SAT", "el estatus no_encontrado conserva código y mensaje")
        revisar(sim.consultar_estatus(uuid_c, NDI, GHA, Decimal("1.00"))["estado"] == "vigente", "un UUID sin entrada en estatus.json queda vigente")
        try:
            sim.consultar_estatus("no-es-uuid", NDI, GHA, Decimal("1.00"))
            revisar(False, "rechaza UUID inválido en estatus")
        except pac.ErrorPacPermanente:
            revisar(True, "rechaza UUID inválido en estatus")
        estatus.write_text(json.dumps({uuid_a: "raro"}), encoding="utf-8")
        try:
            sim.consultar_estatus(uuid_a, NDI, GHA, Decimal("1.00"))
            revisar(False, "rechaza estado de estatus inválido")
        except pac.ErrorPacPermanente:
            revisar(True, "rechaza estado de estatus inválido")
        estatus.write_text("{}", encoding="utf-8")
        control.write_text(json.dumps({"fallar_estatus": 1}), encoding="utf-8")
        try:
            sim.consultar_estatus(uuid_a, NDI, GHA, Decimal("1160.00"))
            revisar(False, "falla transitoria de estatus se levanta")
        except pac.ErrorPacReintentable:
            revisar(True, "falla transitoria de estatus se levanta")
        revisar(sim.consultar_estatus(uuid_a, NDI, GHA, Decimal("1160.00"))["estado"] == "vigente", "tras consumir la falla el estatus responde")
        control.write_text("{no es json", encoding="utf-8")
        try:
            sim.consultar_solicitud(id_sim)
            revisar(False, "control simulado corrupto se rechaza")
        except pac.ErrorPacPermanente:
            revisar(True, "control simulado corrupto se rechaza")
        revisar((base / "_simulado_estado.json").exists(), "el PAC simulado persiste su estado en el directorio")
    finally:
        for clave, valor in previos.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor
        shutil.rmtree(tmp, ignore_errors=True)


# --- nivel 2 ----------------------------------------------------------------
def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas SAT con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_sat_"))
    pac_dir = tmp / "pac"
    pac_dir.mkdir()
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")
    os.environ["AUDITORIA_PAC_MODO"] = "simulado"
    os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pac_dir)
    os.environ["AUDITORIA_SAT_REVISION_SEGUNDOS"] = "60"
    os.environ.pop("AUDITORIA_SAT_MAX_REINTENTOS", None)

    import psycopg
    from fastapi.testclient import TestClient

    import almacen
    import api_cli
    import sat
    import worker
    from api import aplicacion

    PWD = "Clave-SAT-2026"
    cliente = TestClient(aplicacion)
    estado_path = pac_dir / "estatus.json"
    control_path = pac_dir / "_simulado_control.json"

    def escribir_control(datos: dict) -> None:
        control_path.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")

    def copiar_fixtures(rfc: str, tipo: str, periodo: str, nombres: tuple[str, ...]) -> None:
        destino = pac_dir / rfc / tipo / periodo
        destino.mkdir(parents=True, exist_ok=True)
        for nombre in nombres:
            shutil.copyfile(FIX / nombre, destino / nombre)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s, %s)", (GHA, NDI, AJENA))

    def login(empresa: str, email: str) -> str:
        return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD}).json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def json_ok(respuesta, esperado: int = 200):
        if respuesta.status_code != esperado:
            raise RuntimeError(f"Se esperaba {esperado} y llegó {respuesta.status_code}: {respuesta.text[:800]}")
        return respuesta.json()

    def get_json(ruta: str, token: str, params: dict | None = None):
        return cliente.get(ruta, params=params, headers=cab(token))

    def post_json(ruta: str, token: str, cuerpo: dict | None = None):
        if cuerpo is None:
            return cliente.post(ruta, headers=cab(token))
        return cliente.post(ruta, json=cuerpo, headers=cab(token))

    def put_json(ruta: str, token: str, cuerpo: dict):
        return cliente.put(ruta, json=cuerpo, headers=cab(token))

    def subir_xml(token: str, nombre: str, datos: bytes) -> dict:
        respuesta = cliente.post(
            "/api/v1/archivos", files={"archivo": (nombre, datos, "application/xml")}, headers=cab(token)
        )
        return json_ok(respuesta, 202)["trabajo"]

    def marcar_atorado(trabajo_id: str, intentos: int = 1, hace: timedelta = timedelta(hours=2)) -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                """
                UPDATE trabajos
                   SET estado = 'procesando', intentos = %s, iniciado_en = %s, progreso = 10
                 WHERE id = %s
                """,
                (intentos, datetime.now(timezone.utc) - hace, trabajo_id),
            )

    def fut(delta: timedelta = timedelta(hours=3)) -> datetime:
        return datetime.now(timezone.utc) + delta

    def crear_descarga(token: str, tipo: str, anio: int, mes: int, esperado: int = 201) -> dict:
        return json_ok(post_json("/api/v1/sat/descargas", token, {"tipo": tipo, "anio": anio, "mes": mes}), esperado)

    def detalle(token: str, solicitud_id: str, esperado: int = 200) -> dict:
        return json_ok(get_json(f"/api/v1/sat/descargas/{solicitud_id}", token), esperado)["solicitud"]

    def avanzar_hasta(tenant_id: str, token: str, solicitud_id: str, pasos: int = 20) -> dict:
        actual: dict = {}
        for _ in range(pasos):
            worker.procesar_todos(tenant_id=tenant_id, limite=300)
            actual = detalle(token, solicitud_id)
            if actual["estado"] in ("terminada", "rechazada", "vencida", "error", "cancelada"):
                return actual
            worker.encolar_sat(dsn=dsn, ahora=fut())
        return actual

    def trabajos(token: str, estado: str = "fallido") -> list[dict]:
        return json_ok(get_json("/api/v1/trabajos", token, {"estado": estado, "limite": 200}))["trabajos"]

    def bitacora_eventos(token: str) -> list[str]:
        return [e["evento"] for e in json_ok(get_json("/api/v1/bitacora", token, {"limite": 500}))["eventos"]]

    copiar_fixtures(NDI, "emitidas", "2026-11", FIXTURES_NDI_EMITIDAS)
    copiar_fixtures(GHA, "recibidas", "2026-11", FIXTURES_GHA_RECIBIDAS)
    carpeta_auto = pac_dir / GHA / "recibidas" / "2027-01"
    carpeta_auto.mkdir(parents=True, exist_ok=True)
    (carpeta_auto / "01_auto.xml").write_bytes(xml_fresco("f1000000-0000-4000-8000-000000000001"))
    escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4})

    print("Preparación de empresas, usuarios y migración")
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    gha_id = api_cli.crear_empresa("Receptora GHA", GHA)
    ndi_id = api_cli.crear_empresa("Emisora NDI", NDI)
    ajena_id = api_cli.crear_empresa("Ajena SAT", AJENA)
    api_cli.crear_usuario(GHA, "admin@gha.mx", "Admin GHA", "administrador", PWD)
    api_cli.crear_usuario(GHA, "fiscal@gha.mx", "Fiscal GHA", "fiscalista", PWD)
    api_cli.crear_usuario(GHA, "auditor@gha.mx", "Auditor GHA", "auditor", PWD)
    api_cli.crear_usuario(GHA, "captura@gha.mx", "Captura GHA", "capturista", PWD)
    api_cli.crear_usuario(NDI, "admin@ndi.mx", "Admin NDI", "administrador", PWD)
    api_cli.crear_usuario(AJENA, "admin@ajena.mx", "Admin Ajena", "administrador", PWD)
    tok_admin = login(GHA, "admin@gha.mx")
    tok_fiscal = login(GHA, "fiscal@gha.mx")
    tok_auditor = login(GHA, "auditor@gha.mx")
    tok_captura = login(GHA, "captura@gha.mx")
    tok_ndi = login(NDI, "admin@ndi.mx")
    tok_ajena = login(AJENA, "admin@ajena.mx")

    def contar(sql: str, params: tuple = ()) -> int:
        with psycopg.connect(dsn) as con:
            return int(con.execute(sql, params).fetchone()[0])

    def filas(sql: str, params: tuple = ()) -> list[tuple]:
        with psycopg.connect(dsn) as con:
            return con.execute(sql, params).fetchall()

    try:
        print("Permisos, validaciones y PAC no configurado")
        sin_sesion = cliente.get("/api/v1/sat/descargas")
        revisar(sin_sesion.status_code == 401, "sin sesión la lista de descargas responde 401")
        revisar(post_json("/api/v1/sat/descargas", tok_auditor, {"tipo": "recibidas", "anio": 2026, "mes": 11}).status_code == 403, "auditor no puede solicitar descargas (403)")
        revisar(post_json("/api/v1/sat/descargas", tok_captura, {"tipo": "recibidas", "anio": 2026, "mes": 11}).status_code == 403, "capturista no puede solicitar descargas (403)")
        for cuerpo, motivo in [
            ({"tipo": "otro", "anio": 2026, "mes": 11}, "tipo inválido"),
            ({"tipo": "recibidas", "anio": 1999, "mes": 11}, "año fuera de rango"),
            ({"tipo": "recibidas", "anio": 2026, "mes": 13}, "mes inválido"),
        ]:
            respuesta = post_json("/api/v1/sat/descargas", tok_admin, cuerpo)
            revisar(respuesta.status_code == 400, f"POST descargas rechaza {motivo} con 400")
        for params, motivo in [
            ({"estado": "volando"}, "estado inválido"),
            ({"tipo": "otro"}, "tipo inválido"),
            ({"anio": 1999}, "año inválido"),
            ({"mes": 0}, "mes inválido"),
        ]:
            respuesta = get_json("/api/v1/sat/descargas", tok_admin, params)
            revisar(respuesta.status_code == 400, f"GET descargas rechaza {motivo} con 400")
        modos_previos = (os.environ.get("AUDITORIA_PAC_MODO"), os.environ.get("AUDITORIA_PAC_SIMULADO_DIR"))
        os.environ.pop("AUDITORIA_PAC_MODO", None)
        os.environ.pop("AUDITORIA_PAC_SIMULADO_DIR", None)
        respuesta = post_json("/api/v1/sat/descargas", tok_admin, {"tipo": "recibidas", "anio": 2026, "mes": 11})
        revisar(respuesta.status_code == 503 and "no está configurado" in respuesta.json()["detail"] and "AUDITORIA_PAC_MODO=sat" in respuesta.json()["detail"], "sin descarga configurada, solicitar descarga responde 503 con motivo claro")
        lista_sin_pac = json_ok(get_json("/api/v1/sat/descargas", tok_admin))
        revisar(lista_sin_pac["total"] == 0 and lista_sin_pac["pac_modo"] == "no_configurado", "sin PAC no se creó ninguna solicitud y la lista reporta no_configurado")
        revisar(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin).status_code == 503, "sin PAC configurado la consulta de estatus responde 503")
        os.environ["AUDITORIA_PAC_MODO"] = "otro"
        os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pac_dir)
        revisar(json_ok(get_json("/api/v1/sat/descargas", tok_admin))["pac_modo"] == "no_soportado", "un modo de PAC desconocido se reporta como no_soportado")
        revisar(post_json("/api/v1/sat/descargas", tok_admin, {"tipo": "recibidas", "anio": 2026, "mes": 11}).status_code == 503, "modo de PAC no soportado responde 503")
        os.environ["AUDITORIA_PAC_MODO"] = modos_previos[0] or "simulado"
        os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = modos_previos[1] or str(pac_dir)
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4})

        print("Descarga de recibidas de GHA (noviembre 2026) con complementos de pago")
        creada = crear_descarga(tok_admin, "recibidas", 2026, 11)
        sol_gha = creada["solicitud"]["id"]
        revisar(creada["solicitud"]["estado"] == "pendiente" and creada["solicitud"]["tipo"] == "recibidas" and creada["solicitud"]["id_solicitud_pac"] is None, "crear la descarga devuelve una solicitud pendiente")
        trabajo_inicial = json_ok(get_json(f"/api/v1/trabajos/{creada['trabajo_id']}", tok_admin))["trabajo"]
        revisar(trabajo_inicial["tipo"] == "sat_descarga" and trabajo_inicial["origen"] == "sat" and trabajo_inicial["estado"] == "pendiente", "encola un trabajo sat_descarga pendiente con origen sat")
        revisar(post_json("/api/v1/sat/descargas", tok_fiscal, {"tipo": "recibidas", "anio": 2026, "mes": 11}).status_code == 409, "no permite dos descargas activas del mismo tipo y periodo (409)")
        revisar(detalle(tok_auditor, sol_gha)["estado"] == "pendiente", "auditor puede leer el detalle de la solicitud")
        lista_captura = json_ok(get_json("/api/v1/sat/descargas", tok_captura))
        revisar(lista_captura["total"] == 1 and lista_captura["solicitudes"][0]["id"] == sol_gha and lista_captura["pac_modo"] == "simulado", "capturista lista las descargas de su empresa y ve el modo del PAC")
        revisar(json_ok(get_json("/api/v1/sat/descargas", tok_ajena))["total"] == 0, "otra empresa no ve la solicitud de GHA")
        revisar(get_json(f"/api/v1/sat/descargas/{sol_gha}", tok_ajena).status_code == 404, "otra empresa recibe 404 en el detalle de GHA")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_gha}/cancelar", tok_ajena).status_code == 404, "otra empresa no puede cancelar la solicitud de GHA")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_gha}/reintentar", tok_ajena).status_code == 404, "otra empresa no puede reintentar la solicitud de GHA")

        final_gha = avanzar_hasta(gha_id, tok_admin, sol_gha)
        resumen_gha = final_gha["resumen"]
        revisar(final_gha["estado"] == "terminada" and final_gha["codigo"] == "SAT-TERMINADA" and final_gha["terminado_en"] is not None and final_gha["proxima_revision_en"] is None, "la descarga de GHA termina en terminada y sin próxima revisión")
        revisar(str(final_gha["id_solicitud_pac"]).startswith("SIM-R2611-") and len(final_gha["paquetes_procesados"]) == 3, "guarda el id del PAC y los 3 paquetes procesados")
        revisar(resumen_gha == {"paquetes": 3, "paquetes_totales": 3, "archivos": 12, "encolados": 12, "duplicados": 0, "ignorados": 0, "ignorados_detalle": []}, "el resumen de GHA cuadra: 12 XML en 3 paquetes, todos encolados")
        revisar(final_gha["reintentos_error"] == 0 and final_gha["ultimo_error"] is None and final_gha["intentos"] == 5, "GHA completa sin errores en 5 pasos")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (gha_id,)) == 10, "GHA tiene 10 facturas guardadas (I/E) de los 12 XML")
        revisar(contar("SELECT count(*) FROM complementos_pago WHERE tenant_id = %s", (gha_id,)) == 2, "los 2 complementos de pago (REP) quedan guardados")
        reps = filas("SELECT uuid_rep, monto_total FROM complementos_pago WHERE tenant_id = %s ORDER BY uuid_rep", (gha_id,))
        revisar(len(reps) == 2 and {str(f[0]) for f in reps} == {UUID_REP_1, UUID_REP_2}, "los REP guardados son los dos del lote")
        revisar(contar("SELECT count(*) FROM doctos_pago WHERE tenant_id = %s", (gha_id,)) >= 2, "los documentos pagados del REP quedan en doctos_pago")
        revisar(contar("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'sat_descarga' AND estado = 'terminado'", (gha_id,)) == 3, "quedan 3 trabajos sat_descarga terminados para GHA")
        revisar(contar("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND estado = 'terminado'", (gha_id,)) == 12, "el contrato único encoló y terminó 12 trabajos de importación")
        revisar(contar("SELECT count(*) FROM importacion_archivos WHERE tenant_id = %s", (gha_id,)) == 12, "quedan 12 archivos registrados en importacion_archivos")
        origenes = filas("SELECT DISTINCT origen FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (gha_id,))
        revisar([str(f[0]) for f in origenes] == ["sat"], "los trabajos de importación de la descarga llevan origen sat")
        revisar([str(f[0]) for f in filas("SELECT estatus_sat FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, UUID_01))] == ["vigente"], "las facturas descargadas nacen vigentes")
        revisar(contar("SELECT count(*) FROM bitacora WHERE tenant_id = %s AND evento = 'archivo_canal'", (gha_id,)) == 12, "la bitácora registra los 12 archivos del canal sat")

        print("Descarga de emitidas de NDI (noviembre 2026): XML rotos y sin timbre")
        sol_ndi = crear_descarga(tok_ndi, "emitidas", 2026, 11)["solicitud"]["id"]
        final_ndi = avanzar_hasta(ndi_id, tok_ndi, sol_ndi)
        revisar(final_ndi["estado"] == "terminada" and str(final_ndi["id_solicitud_pac"]).startswith("SIM-E2611-"), "NDI descarga emitidas y termina")
        revisar(final_ndi["resumen"]["paquetes"] == 3 and final_ndi["resumen"]["paquetes_totales"] == 3 and final_ndi["resumen"]["archivos"] == 9 and final_ndi["resumen"]["encolados"] == 9 and final_ndi["resumen"]["duplicados"] == 0, "NDI encola los 9 XML de sus 3 paquetes emitidos")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (ndi_id,)) == 7, "NDI guarda 7 facturas válidas de 9 XML")
        archivos_ndi = {str(f[0]): (str(f[1]), f[2]) for f in filas("SELECT nombre, estado, motivo FROM importacion_archivos WHERE tenant_id = %s", (ndi_id,))}
        revisar(len(archivos_ndi) == 9 and "12_mal_formado.xml" in archivos_ndi and "07_sin_timbre.xml" in archivos_ndi, "los XML rechazados quedan registrados por nombre")
        revisar(all(archivos_ndi[n][1] for n in ("12_mal_formado.xml", "07_sin_timbre.xml")), "los XML ilegibles o sin timbre explican el motivo del rechazo")
        revisar(archivos_ndi["12_mal_formado.xml"][0] == "RECHAZADO" and archivos_ndi["07_sin_timbre.xml"][0] in ("RECHAZADO", "BLOQUEADO"), "los XML problemas quedan como rechazados o bloqueados")
        revisar(contar("SELECT count(*) FROM complementos_pago WHERE tenant_id = %s", (ndi_id,)) == 0, "NDI no mezcla complementos de GHA")
        lista_ndi = json_ok(get_json("/api/v1/sat/descargas", tok_ndi, {"tipo": "emitidas", "anio": 2026, "mes": 11, "estado": "terminada"}))
        revisar(lista_ndi["total"] == 1 and lista_ndi["solicitudes"][0]["id"] == sol_ndi, "NDI filtra su descarga terminada por tipo, año, mes y estado")
        lista_gha_filtrada = json_ok(get_json("/api/v1/sat/descargas", tok_admin, {"tipo": "recibidas", "anio": 2026, "mes": 11, "estado": "terminada"}))
        revisar(lista_gha_filtrada["total"] == 1 and lista_gha_filtrada["solicitudes"][0]["id"] == sol_gha, "GHA filtra su descarga de recibidas terminada")

        print("Volver a descargar el mismo periodo de NDI deduplica por UUID")
        # Se cambian los bytes de los XML con timbre (comentario nuevo, mismo UUID):
        # la huella SHA ya no coincide, pero el UUID del CFDI sí debe evitar duplicados.
        carpeta_ndi = pac_dir / NDI / "emitidas" / "2026-11"
        for nombre in FIXTURES_NDI_EMITIDAS:
            ruta_xml = carpeta_ndi / nombre
            original = ruta_xml.read_bytes()
            if b"TimbreFiscalDigital" in original:
                ruta_xml.write_bytes(original + b"\n<!-- segundo paquete del SAT -->\n")
        sol_ndi2 = crear_descarga(tok_ndi, "emitidas", 2026, 11)["solicitud"]["id"]
        final_ndi2 = avanzar_hasta(ndi_id, tok_ndi, sol_ndi2)
        resumen_ndi2 = final_ndi2["resumen"]
        revisar(final_ndi2["estado"] == "terminada" and final_ndi2["id_solicitud_pac"] != final_ndi["id_solicitud_pac"], "una descarga terminada permite pedir de nuevo el periodo con nueva solicitud al PAC")
        revisar(resumen_ndi2["archivos"] == 9 and resumen_ndi2["duplicados"] == 9 and resumen_ndi2["encolados"] == 0, "la segunda descarga reconoce los 9 XML como duplicados (7 por UUID con bytes distintos) y no encola nada")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (ndi_id,)) == 7, "la segunda descarga no duplica facturas en NDI")
        revisar(contar("SELECT count(*) FROM (SELECT uuid_cfdi FROM facturas WHERE tenant_id = %s GROUP BY uuid_cfdi HAVING count(*) > 1) repetidos", (ndi_id,)) == 0, "ningún UUID de factura queda repetido en NDI")
        revisar(contar("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (ndi_id,)) == 9, "la segunda descarga no crea trabajos de importación nuevos")
        revisar("archivo_canal_duplicado" in bitacora_eventos(tok_ndi), "la bitácora de NDI registra los archivos duplicados del canal sat")
        revisar(contar("SELECT count(*) FROM bitacora WHERE tenant_id = %s AND evento = 'archivo_canal_duplicado' AND detalle->>'motivo' = 'uuid_cfdi'", (ndi_id,)) == 7, "la bitácora registra 7 duplicados por UUID aunque la huella SHA cambió")
        revisar(contar("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'sat_descarga' AND estado = 'terminado'", (ndi_id,)) == 6, "NDI acumula 6 trabajos sat_descarga terminados (2 descargas de 3 pasos)")

        print("Periodo sin CFDI: termina con resumen en ceros")
        sol_vacia = crear_descarga(tok_admin, "emitidas", 2026, 11)["solicitud"]["id"]
        final_vacia = avanzar_hasta(gha_id, tok_admin, sol_vacia)
        revisar(final_vacia["estado"] == "terminada" and final_vacia["resumen"] == {"paquetes": 0, "paquetes_totales": 0, "archivos": 0, "encolados": 0, "duplicados": 0, "ignorados": 0, "ignorados_detalle": []}, "un periodo sin XML termina con resumen en ceros")
        revisar(final_vacia["mensaje"] == "La solicitud terminó sin CFDI en el periodo." and final_vacia["codigo"] == "SAT-TERMINADA", "el mensaje explica que no hubo CFDI en el periodo")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (gha_id,)) == 10, "el periodo vacío de GHA no altera sus 10 facturas")

        print("Reintentos con espera exponencial ante fallas transitorias")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4, "fallar_consultar": 2})
        sol_retry = crear_descarga(tok_fiscal, "emitidas", 2026, 10)["solicitud"]["id"]
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "terminado", "el primer paso solicita la descarga y termina bien")
        s = detalle(tok_admin, sol_retry)
        revisar(s["estado"] == "pendiente" and s["id_solicitud_pac"].startswith("SIM-E2610-") and s["intentos"] == 1 and s["proxima_revision_en"] is not None, "la solicitud queda pendiente con id del PAC y próxima revisión")
        revisar(worker.encolar_sat(dsn=dsn, ahora=datetime.now(timezone.utc)) == 0, "el barrido no encola antes de la hora de revisión")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 1, "el barrido encola cuando vence la espera")
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        s = detalle(tok_admin, sol_retry)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "fallido" and "Falla temporal simulada del PAC al consultar la solicitud" in (pasos[0]["error"] or ""), "la primera falla transitoria deja el trabajo fallido con el motivo")
        revisar(s["estado"] == "pendiente" and s["reintentos_error"] == 1 and s["intentos"] == 2 and "Falla temporal" in (s["ultimo_error"] or "") and s["proxima_revision_en"] is not None, "la solicitud sigue activa con 1 reintento y su próximo horario")
        fallidos = trabajos(tok_admin)
        revisar(len(fallidos) == 1 and fallidos[0]["tipo"] == "sat_descarga" and fallidos[0]["estado"] == "fallido", "el trabajo fallido queda visible en la lista de trabajos")
        revisar(worker.encolar_sat(dsn=dsn, ahora=datetime.now(timezone.utc)) == 0, "no se encola otro paso mientras no vence el reintento")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 1, "vence el reintento y se encola otro paso")
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        s = detalle(tok_admin, sol_retry)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "fallido" and s["reintentos_error"] == 2 and s["intentos"] == 3 and len(trabajos(tok_admin)) == 2, "la segunda falla suma otro reintento y otro trabajo fallido visible")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 1, "se encola el tercer intento de consulta")
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        s = detalle(tok_admin, sol_retry)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "terminado" and s["estado"] == "en_proceso" and s["reintentos_error"] == 0 and s["ultimo_error"] is None, "al responder bien se limpian los reintentos y la solicitud pasa a en_proceso")
        revisar(s["intentos"] == 4 and len(trabajos(tok_admin)) == 2, "el estado conserva los 2 trabajos fallidos como historial y avanza a 4 pasos")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 1, "se encola la siguiente consulta de la solicitud")
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        final_retry = detalle(tok_admin, sol_retry)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "terminado" and final_retry["estado"] == "terminada" and final_retry["resumen"]["archivos"] == 0, "la consulta siguiente termina la solicitud vacía sin más pasos")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 0 and len(trabajos(tok_admin)) == 2, "una solicitud terminada ya no se encola y conserva sus fallos")

        print("Agotar reintentos, estado error y reintento manual")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4, "fallar_consultar": 5})
        os.environ["AUDITORIA_SAT_MAX_REINTENTOS"] = "2"
        try:
            sol_err = crear_descarga(tok_admin, "emitidas", 2026, 9)["solicitud"]["id"]
            final_err = avanzar_hasta(gha_id, tok_admin, sol_err)
        finally:
            os.environ.pop("AUDITORIA_SAT_MAX_REINTENTOS", None)
        revisar(final_err["estado"] == "error" and final_err["reintentos_error"] == 3 and "Falla temporal" in (final_err["ultimo_error"] or "") and final_err["terminado_en"] is not None and final_err["proxima_revision_en"] is None, "tras superar el máximo de 2 reintentos la solicitud queda en error terminal")
        revisar(final_err["resumen"] is None and final_err["paquetes_procesados"] == [], "una solicitud con error no tiene resumen ni paquetes procesados")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 0, "una solicitud en error ya no se encola")
        revisar(len(trabajos(tok_admin)) == 5, "el agotamiento deja 3 trabajos fallidos más (5 en total para GHA)")
        reintento = json_ok(post_json(f"/api/v1/sat/descargas/{sol_err}/reintentar", tok_admin))
        s = reintento["solicitud"]
        revisar(s["estado"] == "pendiente" and s["id_solicitud_pac"] is None and s["intentos"] == 0 and s["reintentos_error"] == 0 and s["ultimo_error"] is None and s["paquetes_procesados"] == [] and s["resumen"] is None and s["terminado_en"] is None, "reintentar limpia el estado y deja la solicitud pendiente de nuevo")
        revisar(bool(reintento["trabajo_id"]) and json_ok(get_json(f"/api/v1/trabajos/{reintento['trabajo_id']}", tok_admin))["trabajo"]["estado"] == "pendiente", "reintentar encola un trabajo nuevo pendiente")
        final_reintento = avanzar_hasta(gha_id, tok_admin, sol_err)
        revisar(final_reintento["estado"] == "terminada" and final_reintento["resumen"]["archivos"] == 0 and final_reintento["reintentos_error"] == 0, "la solicitud reintentada termina bien cuando el PAC responde")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_err}/reintentar", tok_admin).status_code == 409, "reintentar una solicitud terminada responde 409")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_err}/reintentar", tok_auditor).status_code == 403, "auditor no puede reintentar (403)")

        print("Rechazo del PAC y reintento posterior")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4, "rechazar_solicitud": True, "rechazo_codigo": "SAT-403", "rechazo_mensaje": "Periodo fuera de rango"})
        creada_rech = crear_descarga(tok_fiscal, "recibidas", 2026, 9)
        sol_rech = creada_rech["solicitud"]["id"]
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        s = detalle(tok_admin, sol_rech)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "terminado" and (pasos[0]["resultado"] or {}).get("estado") == "rechazada", "el rechazo del PAC cierra el paso como respuesta definitiva")
        revisar(s["estado"] == "rechazada" and s["codigo"] == "SAT-403" and s["mensaje"] == "Periodo fuera de rango" and s["id_solicitud_pac"] is None and s["terminado_en"] is not None, "la solicitud rechazada guarda código, mensaje y fecha de término")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 0, "una solicitud rechazada no se vuelve a encolar sola")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4})
        reintento_rech = json_ok(post_json(f"/api/v1/sat/descargas/{sol_rech}/reintentar", tok_fiscal))
        revisar(reintento_rech["solicitud"]["estado"] == "pendiente" and reintento_rech["solicitud"]["codigo"] is None and reintento_rech["solicitud"]["mensaje"] is None, "reintentar una rechazada limpia código y mensaje")
        final_rech = avanzar_hasta(gha_id, tok_admin, sol_rech)
        revisar(final_rech["estado"] == "terminada" and final_rech["resumen"]["archivos"] == 0, "sin rechazo la solicitud reintentada termina vacía")

        print("Cancelación y solicitud activa")
        sol_cancel = crear_descarga(tok_admin, "recibidas", 2026, 8)["solicitud"]["id"]
        revisar(post_json("/api/v1/sat/descargas", tok_admin, {"tipo": "recibidas", "anio": 2026, "mes": 8}).status_code == 409, "una solicitud activa bloquea otra del mismo periodo")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_cancel}/reintentar", tok_admin).status_code == 409, "reintentar una solicitud activa responde 409")
        cancelada = json_ok(post_json(f"/api/v1/sat/descargas/{sol_cancel}/cancelar", tok_fiscal))["solicitud"]
        revisar(cancelada["estado"] == "cancelada" and cancelada["terminado_en"] is not None and cancelada["proxima_revision_en"] is None and cancelada["mensaje"] == "Cancelada por el usuario.", "cancelar marca la solicitud como cancelada con fecha de término")
        revisar(worker.encolar_sat(dsn=dsn, ahora=fut()) == 0, "una solicitud cancelada no se encola")
        pasos = worker.procesar_todos(tenant_id=gha_id, limite=300)
        revisar(len(pasos) == 1 and pasos[0]["estado"] == "terminado" and (pasos[0]["resultado"] or {}).get("sin_cambios") is True and (pasos[0]["resultado"] or {}).get("estado") == "cancelada", "el trabajo ya encolado no hace nada al encontrar la solicitud cancelada")
        s = detalle(tok_admin, sol_cancel)
        revisar(s["estado"] == "cancelada" and s["resumen"] is None and s["id_solicitud_pac"] is None, "la cancelación no toca el PAC ni deja resumen")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_cancel}/cancelar", tok_admin).status_code == 409, "cancelar una solicitud ya cancelada responde 409")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_cancel}/reintentar", tok_admin).status_code == 409, "reintentar una solicitud cancelada responde 409")
        revisar(post_json(f"/api/v1/sat/descargas/{sol_cancel}/cancelar", tok_auditor).status_code == 403, "auditor no puede cancelar (403)")
        revisar(post_json("/api/v1/sat/descargas/00000000-0000-0000-0000-000000000000/cancelar", tok_admin).status_code == 404, "cancelar una solicitud inexistente responde 404")
        revisar(post_json("/api/v1/sat/descargas/no-es-uuid/cancelar", tok_admin).status_code == 404, "un id de solicitud inválido responde 404")
        revisar(get_json("/api/v1/sat/descargas/00000000-0000-0000-0000-000000000000", tok_admin).status_code == 404, "el detalle de una solicitud inexistente responde 404")

        print("Consulta de estatus de CFDI, historial y actualización de la factura")
        inicial = json_ok(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_auditor))
        revisar(inicial["estatus_sat"] == "vigente" and inicial["consultas"] == [] and inicial["uuid_cfdi"] == UUID_01, "antes de consultar, la factura está vigente y sin historial de estatus")
        estado_path.write_text(json.dumps({
            UUID_01: "cancelado",
            UUID_02: {"estado": "no_encontrado", "codigo": "SAT-404", "mensaje": "No localizado en el SAT"},
        }), encoding="utf-8")
        revisar(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_auditor).status_code == 403, "auditor no puede consultar estatus con el PAC (403)")
        revisar(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_captura).status_code == 403, "capturista no puede consultar estatus con el PAC (403)")
        revisar(post_json("/api/v1/sat/estatus/no-es-uuid", tok_admin).status_code == 400, "un UUID de CFDI inválido responde 400")
        revisar(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_ajena).status_code == 404, "otra empresa no puede consultar estatus de una factura de GHA")
        revisar(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_ajena).status_code == 404, "otra empresa no ve el historial de estatus de GHA")
        revisar(post_json(f"/api/v1/sat/estatus/{UUID_10}", tok_admin).status_code == 404, "consultar estatus de un CFDI que no está en la empresa responde 404")
        cancelado = json_ok(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_fiscal))
        revisar(cancelado["estado"] == "cancelado" and cancelado["estado_anterior"] == "vigente" and cancelado["estatus_factura"] == "cancelada" and cancelado["codigo"] == "SAT-CANCELADO" and cancelado["mensaje"] == "El CFDI está cancelado." and cancelado["consultado_en"], "la consulta devuelve cancelado y lo traduce a estatus_sat cancelada")
        revisar(filas("SELECT estatus_sat FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, UUID_01))[0][0] == "cancelada", "la factura local queda marcada cancelada en la base")
        hist = json_ok(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_captura))
        revisar(hist["estatus_sat"] == "cancelada" and len(hist["consultas"]) == 1 and hist["consultas"][0]["estado"] == "cancelado" and hist["consultas"][0]["estado_anterior"] == "vigente" and hist["consultas"][0]["consultado_por"] is not None and hist["consultas"][0]["consultado_en"], "el historial guarda la consulta con su autor y fecha")
        no_encontrado = json_ok(post_json(f"/api/v1/sat/estatus/{UUID_02}", tok_admin))
        revisar(no_encontrado["estado"] == "no_encontrado" and no_encontrado["estado_anterior"] == "vigente" and no_encontrado["estatus_factura"] == "no_encontrada" and no_encontrado["codigo"] == "SAT-404" and no_encontrado["mensaje"] == "No localizado en el SAT", "no_encontrado guarda su código y mensaje y actualiza la factura")
        revisar(filas("SELECT estatus_sat FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, UUID_02))[0][0] == "no_encontrada", "la factura no encontrada queda marcada no_encontrada")
        estado_path.write_text(json.dumps({UUID_01: "vigente"}), encoding="utf-8")
        vigente = json_ok(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin))
        revisar(vigente["estado"] == "vigente" and vigente["estado_anterior"] == "cancelada" and vigente["estatus_factura"] == "vigente", "si el CFDI vuelve a vigente, la factura recupera vigente y conserva el estado anterior")
        hist = json_ok(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_auditor))
        revisar(hist["estatus_sat"] == "vigente" and [c["estado"] for c in hist["consultas"]] == ["vigente", "cancelado"], "el historial lista las consultas de la más reciente a la más vieja")
        revisar(len(hist["consultas"]) == 2 and hist["consultas"][0]["estado_anterior"] == "cancelada", "el historial conserva dos consultas encadenadas")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4, "fallar_estatus": 1})
        fallo_estatus = post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin)
        revisar(fallo_estatus.status_code == 503 and "No se pudo consultar el estatus con el PAC" in fallo_estatus.json()["detail"], "una falla transitoria del PAC al consultar estatus responde 503 con motivo")
        sin_cambio = json_ok(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin))
        revisar(len(sin_cambio["consultas"]) == 2 and sin_cambio["estatus_sat"] == "vigente", "la falla de estatus no agrega historial ni cambia la factura")
        otra = json_ok(post_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin))
        revisar(otra["estado"] == "vigente" and len(json_ok(get_json(f"/api/v1/sat/estatus/{UUID_01}", tok_admin))["consultas"]) == 3, "la consulta siguiente al fallo sí agrega historial")
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4})

        print("Recuperación de trabajos atorados en procesando")
        uuid_recup = "f2000000-0000-4000-8000-000000000002"
        trabajo_recup = subir_xml(tok_admin, "recuperable.xml", xml_fresco(uuid_recup, "2026-12-05T09:00:00"))
        marcar_atorado(trabajo_recup["id"], intentos=1)
        revisar(json_ok(get_json(f"/api/v1/trabajos/{trabajo_recup['id']}", tok_admin))["trabajo"]["estado"] == "procesando", "el trabajo simulado queda en procesando antes de recuperarlo")
        recuperacion = worker.recuperar_trabajos_atascados(dsn=dsn)
        revisar(recuperacion["recuperados"] == 1 and recuperacion["fallidos"] == 0, "el barrido recupera 1 trabajo atorado y no falla ninguno")
        job_rec = json_ok(get_json(f"/api/v1/trabajos/{trabajo_recup['id']}", tok_admin))["trabajo"]
        revisar(job_rec["estado"] == "pendiente" and job_rec["error"] == "Recuperado tras interrupción del worker." and job_rec["iniciado_en"] is None, "el trabajo recuperado vuelve a pendiente con nota visible y sin inicio")
        pasos_rec = worker.procesar_todos(tenant_id=gha_id, limite=20)
        revisar(len(pasos_rec) == 1 and pasos_rec[0]["id"] == trabajo_recup["id"] and pasos_rec[0]["estado"] == "terminado", "el worker retoma el trabajo recuperado y lo termina")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, uuid_recup)) == 1, "la factura del trabajo recuperado queda guardada")
        uuid_aband = "f2000000-0000-4000-8000-000000000003"
        trabajo_aband = subir_xml(tok_admin, "abandonado.xml", xml_fresco(uuid_aband, "2026-12-06T09:00:00"))
        marcar_atorado(trabajo_aband["id"], intentos=3)
        recuperacion2 = worker.recuperar_trabajos_atascados(dsn=dsn)
        revisar(recuperacion2["recuperados"] == 0 and recuperacion2["fallidos"] == 1, "un trabajo atorado que agotó los 3 intentos pasa a fallido")
        job_aband = json_ok(get_json(f"/api/v1/trabajos/{trabajo_aband['id']}", tok_admin))["trabajo"]
        revisar(job_aband["estado"] == "fallido" and "Trabajo abandonado" in (job_aband["error"] or ""), "el trabajo abandonado explica el motivo en su error")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, uuid_aband)) == 0, "un trabajo abandonado no guarda su factura")
        uuid_reciente = "f2000000-0000-4000-8000-000000000004"
        trabajo_reciente = subir_xml(tok_admin, "reciente.xml", xml_fresco(uuid_reciente, "2026-12-07T09:00:00"))
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute(
                "UPDATE trabajos SET estado = 'procesando', intentos = 1, iniciado_en = %s WHERE id = %s",
                (datetime.now(timezone.utc), trabajo_reciente["id"]),
            )
        recuperacion3 = worker.recuperar_trabajos_atascados(dsn=dsn)
        revisar(recuperacion3["recuperados"] == 0 and recuperacion3["fallidos"] == 0 and json_ok(get_json(f"/api/v1/trabajos/{trabajo_reciente['id']}", tok_admin))["trabajo"]["estado"] == "procesando", "un trabajo en procesando recién iniciado no se toca")
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("UPDATE trabajos SET estado = 'pendiente', iniciado_en = NULL, intentos = 0 WHERE id = %s", (trabajo_reciente["id"],))
        pasos_reciente = worker.procesar_todos(tenant_id=gha_id, limite=5)
        revisar(any(p["id"] == trabajo_reciente["id"] and p["estado"] == "terminado" for p in pasos_reciente), "el trabajo reciente se procesa normalmente al volver a la cola")
        sol_atorado = crear_descarga(tok_admin, "emitidas", 2026, 6)["solicitud"]["id"]
        pendientes_gha = json_ok(get_json("/api/v1/trabajos", tok_admin, {"estado": "pendiente", "limite": 200}))["trabajos"]
        trabajos_sat_atorado = [
            t for t in pendientes_gha
            if t["tipo"] == "sat_descarga" and t["parametros"].get("solicitud_id") == sol_atorado
        ]
        revisar(len(trabajos_sat_atorado) == 1, "la solicitud SAT deja un trabajo sat_descarga pendiente")
        marcar_atorado(trabajos_sat_atorado[0]["id"], intentos=1)
        recuperacion_sat = worker.recuperar_trabajos_atascados(dsn=dsn)
        revisar(recuperacion_sat["recuperados"] == 1 and recuperacion_sat["fallidos"] == 0, "el trabajo sat_descarga atorado también se recupera")
        final_atorado = avanzar_hasta(gha_id, tok_admin, sol_atorado)
        revisar(final_atorado["estado"] == "terminada" and final_atorado["resumen"]["archivos"] == 0, "la solicitud SAT atorada termina bien tras recuperar su trabajo")
        revisar({"trabajo_recuperado", "trabajo_abandonado"}.issubset(set(bitacora_eventos(tok_admin))), "la bitácora registra los trabajos recuperados y abandonados")

        print("Descarga automática mensual (programación)")
        prog_omision = json_ok(get_json("/api/v1/sat/programacion", tok_auditor))
        p = prog_omision["programacion"]
        revisar(p["activa"] is False and p["dia_mes"] == 1 and p["hora"] == "08:00" and p["origen"] == "defecto" and p["proxima_ejecucion"] is None and prog_omision["pac_modo"] == "simulado", "sin programación guardada se muestra la de defecto inactiva")
        revisar(put_json("/api/v1/sat/programacion", tok_auditor, {"activa": True, "dia_mes": 1, "hora": "08:00"}).status_code == 403, "auditor no puede cambiar la programación mensual (403)")
        revisar(put_json("/api/v1/sat/programacion", tok_captura, {"activa": True, "dia_mes": 1, "hora": "08:00"}).status_code == 403, "capturista no puede cambiar la programación mensual (403)")
        for cuerpo, motivo in [
            ({"activa": True, "dia_mes": 0, "hora": "08:00"}, "día 0"),
            ({"activa": True, "dia_mes": 29, "hora": "08:00"}, "día 29"),
            ({"activa": True, "dia_mes": 1, "hora": "8:00"}, "hora sin dos dígitos"),
            ({"activa": True, "dia_mes": 1, "hora": "24:00"}, "hora 24:00"),
        ]:
            respuesta = put_json("/api/v1/sat/programacion", tok_admin, cuerpo)
            revisar(respuesta.status_code == 400, f"programación rechaza {motivo} con 400")
        guardada = json_ok(put_json("/api/v1/sat/programacion", tok_fiscal, {"activa": True, "dia_mes": 2, "hora": "09:30"}))
        pg = guardada["programacion"]
        revisar(pg["activa"] is True and pg["dia_mes"] == 2 and pg["hora"] == "09:30" and pg["origen"] == "guardado" and pg["zona_horaria"] == "America/Mexico_City" and pg["actualizado_en"] is not None and str(pg["proxima_ejecucion"]).endswith("-06:00"), "fiscalista guarda la programación activa con día, hora local y próxima ejecución")
        leida = json_ok(get_json("/api/v1/sat/programacion", tok_captura))["programacion"]
        revisar(leida["activa"] is True and leida["dia_mes"] == 2 and leida["hora"] == "09:30", "cualquier sesión lee la programación guardada")
        revisar(json_ok(get_json("/api/v1/sat/programacion", tok_ajena))["programacion"]["origen"] == "defecto", "otra empresa conserva su programación por defecto")
        json_ok(put_json("/api/v1/sat/programacion", tok_admin, {"activa": True, "dia_mes": 1, "hora": "08:00"}))
        antes_hora = datetime(2027, 2, 1, 13, 0, tzinfo=timezone.utc)  # 07:00 en CDMX
        revisar(sat.encolar_programadas(dsn=dsn, ahora=antes_hora) == 0, "antes de la hora programada no se crea ninguna descarga")
        a_tiempo = datetime(2027, 2, 1, 14, 0, tzinfo=timezone.utc)  # 08:00 en CDMX
        revisar(sat.encolar_programadas(dsn=dsn, ahora=a_tiempo) == 2, "al llegar el día y la hora se programan emitidas y recibidas del mes anterior")
        auto = json_ok(get_json("/api/v1/sat/descargas", tok_admin, {"anio": 2027, "mes": 1, "limite": 50}))["solicitudes"]
        revisar(len(auto) == 2 and {s["tipo"] for s in auto} == {"emitidas", "recibidas"} and all(s["origen"] == "programada" and s["estado"] == "pendiente" for s in auto), "las dos solicitudes automáticas son de enero 2027, origen programada y están pendientes")
        sol_auto_rec = next(s["id"] for s in auto if s["tipo"] == "recibidas")
        sol_auto_emi = next(s["id"] for s in auto if s["tipo"] == "emitidas")
        revisar(sat.encolar_programadas(dsn=dsn, ahora=datetime(2027, 2, 10, 15, 0, tzinfo=timezone.utc)) == 0, "el barrido no repite las descargas programadas del mismo periodo")
        revisar(post_json("/api/v1/sat/descargas", tok_admin, {"tipo": "recibidas", "anio": 2027, "mes": 1}).status_code == 409, "una descarga programada activa bloquea una manual del mismo tipo y periodo")
        antes_auto = contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (gha_id,))
        final_auto_rec = avanzar_hasta(gha_id, tok_admin, sol_auto_rec)
        final_auto_emi = avanzar_hasta(gha_id, tok_admin, sol_auto_emi)
        revisar(final_auto_rec["estado"] == "terminada" and final_auto_rec["origen"] == "programada" and final_auto_rec["resumen"]["archivos"] == 1 and final_auto_rec["resumen"]["encolados"] == 1 and final_auto_rec["resumen"]["duplicados"] == 0, "la descarga programada de recibidas baja e ingiere el XML nuevo de enero")
        revisar(final_auto_emi["estado"] == "terminada" and final_auto_emi["resumen"]["archivos"] == 0, "la descarga programada de emitidas termina vacía si no hay XML")
        revisar(contar("SELECT count(*) FROM facturas WHERE tenant_id = %s", (gha_id,)) == antes_auto + 1 and contar("SELECT count(*) FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (gha_id, "f1000000-0000-4000-8000-000000000001")) == 1, "la descarga automática suma una factura nueva a GHA")
        revisar(contar("SELECT count(*) FROM bitacora WHERE tenant_id = %s AND evento = 'sat_descarga_programada'", (gha_id,)) == 2, "la bitácora registra las dos descargas programadas")
        revisar(sat.encolar_programadas(dsn=dsn, ahora=datetime(2027, 2, 15, 15, 0, tzinfo=timezone.utc)) == 0, "una vez descargado el periodo no se vuelve a encolar")
        pausa = json_ok(put_json("/api/v1/sat/programacion", tok_admin, {"activa": False, "dia_mes": 1, "hora": "08:00"}))["programacion"]
        revisar(pausa["activa"] is False and pausa["proxima_ejecucion"] is None and pausa["origen"] == "guardado", "poner la programación inactiva borra la próxima ejecución")
        revisar(sat.encolar_programadas(dsn=dsn, ahora=datetime(2027, 3, 1, 15, 0, tzinfo=timezone.utc)) == 0, "con la programación pausada no se encola nada para el mes siguiente")

        print("El almacén de originales se cae a la mitad de un paquete")
        carpeta_caida = pac_dir / GHA / "recibidas" / "2026-10"
        carpeta_caida.mkdir(parents=True, exist_ok=True)
        for n in (1, 2, 3):
            (carpeta_caida / f"0{n}_caida.xml").write_bytes(xml_fresco(f"fa000000-0000-4000-8000-00000000000{n}", "2026-10-15T10:15:30"))
        escribir_control({"consultas_en_proceso": 1, "tamano_paquete": 4})

        def importaciones_gha() -> int:
            return contar("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (gha_id,))

        antes_caida = importaciones_gha()
        guardar_real = almacen.guardar
        guardados: list[str] = []

        def guardar_que_se_cae(tenant_id, trabajo_id, nombre, datos):
            if len(guardados) >= 1:
                raise almacen.ErrorAlmacen("sin conexión con el almacén")
            guardados.append(nombre)
            return guardar_real(tenant_id, trabajo_id, nombre, datos)

        sol_caida = crear_descarga(tok_admin, "recibidas", 2026, 10)["solicitud"]["id"]
        almacen.guardar = guardar_que_se_cae
        try:
            for _ in range(10):
                worker.procesar_todos(tenant_id=gha_id, limite=300)
                a_medias = detalle(tok_admin, sol_caida)
                if a_medias["ultimo_error"] or a_medias["terminado_en"]:
                    break
                worker.encolar_sat(dsn=dsn, ahora=fut())
        finally:
            almacen.guardar = guardar_real
        revisar(len(guardados) == 1 and a_medias["terminado_en"] is None and "se reintentará" in str(a_medias["ultimo_error"]), "el paquete queda pendiente de reintento, con el motivo")
        revisar(importaciones_gha() == antes_caida and not a_medias["paquetes_procesados"], "no queda importado medio paquete ni se marca como procesado")
        final_caida = avanzar_hasta(gha_id, tok_admin, sol_caida)
        revisar(
            final_caida["estado"] == "terminada" and final_caida["resumen"]["archivos"] == 3
            and final_caida["resumen"]["encolados"] == 3 and final_caida["resumen"]["duplicados"] == 0,
            "al volver el almacén, el reintento importa los 3 archivos una sola vez",
        )
        revisar(importaciones_gha() == antes_caida + 3, "el reintento crea exactamente 3 trabajos de importación")

        print("Aislamiento, bitácora y cadena firmada")
        creada_ajena = crear_descarga(tok_ajena, "recibidas", 2026, 11)
        sol_ajena = creada_ajena["solicitud"]["id"]
        revisar(detalle(tok_ajena, sol_ajena)["id"] == sol_ajena and get_json(f"/api/v1/sat/descargas/{sol_ajena}", tok_admin).status_code == 404, "cada empresa solo ve sus propias descargas")
        revisar(json_ok(get_json("/api/v1/sat/descargas", tok_ajena))["total"] == 1, "la empresa ajena solo lista su propia solicitud")
        revisar(json_ok(post_json(f"/api/v1/sat/descargas/{sol_ajena}/cancelar", tok_ajena))["solicitud"]["estado"] == "cancelada", "la empresa ajena puede cancelar su propia solicitud")
        eventos_gha = bitacora_eventos(tok_admin)
        esperados_gha = {
            "sat_descarga_solicitada", "sat_descarga_actualizada", "sat_descarga_reintentada",
            "sat_descarga_cancelada", "sat_estatus_consultado", "archivo_canal",
            "sat_descarga_programada", "sat_programacion_guardada", "trabajo_recuperado",
            "trabajo_abandonado",
        }
        revisar(esperados_gha.issubset(set(eventos_gha)), "la bitácora de GHA registra los eventos de descarga, estatus y archivos")
        eventos_ndi_detalle = json_ok(get_json("/api/v1/bitacora", tok_ndi, {"limite": 500}))["eventos"]
        solicitudes_ndi = {
            str((e.get("detalle") or {}).get("solicitud_id"))
            for e in eventos_ndi_detalle
            if isinstance(e.get("detalle"), dict) and (e.get("detalle") or {}).get("solicitud_id")
        }
        revisar(sol_ndi in solicitudes_ndi and sol_ndi2 in solicitudes_ndi and sol_gha not in solicitudes_ndi and sol_vacia not in solicitudes_ndi, "la bitácora de NDI solo referencia sus propias solicitudes y no mezcla las de GHA")
        revisar("sat_descarga_actualizada" in bitacora_eventos(tok_ndi) and "archivo_canal" in bitacora_eventos(tok_ndi), "la bitácora de NDI registra sus propias descargas y archivos")
        verificacion = json_ok(get_json("/api/v1/bitacora/verificar", tok_admin))
        revisar(verificacion["valida"] is True and verificacion["verificadas"] > 0 and verificacion["errores"] == [], "la cadena firmada de la bitácora de GHA verifica completa")
        verificacion_ndi = json_ok(get_json("/api/v1/bitacora/verificar", tok_ndi))
        revisar(verificacion_ndi["valida"] is True and verificacion_ndi["verificadas"] > 0, "la cadena firmada de la bitácora de NDI verifica completa")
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
    print("Todas las pruebas del módulo SAT/PAC pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
