"""Pruebas del producto de dos servicios independientes y su puente.

Corre con PostgreSQL local (el mismo .env del proyecto) y crea la base
``contabilidad`` si no existe:

    python pruebas_puente.py

Nivel 1 (sin HTTP): validaciones del puente y paquetes mal formados.
Nivel 2 (dos servidores uvicorn reales + dos bases):
- cada servicio publica solo su especialidad en /openapi.json y su /salud dice
  cuál es;
- ambos exponen bóveda (e.firma) y SAT (descarga masiva y programación);
- el worker de Contabilidad, al importar un XML, prepara la cola de dudas del
  mes y clasifica por regla sin intervención manual; no crea expedientes de
  verdad;
- Auditoría -> Contabilidad: la clave de enlace, la sincronización y la
  importación idempotente de facturas y conceptos (conservando ids de
  conceptos); una clave revocada se rechaza y se puede reemitir;
- Contabilidad -> Auditoría: la base contable del mes alimenta el hecho
  ``contabilidad`` de la fuente de verdad, una diferencia de un peso se
  detecta como contradicción del sistema y al corregir vuelve a confirmarse;
- permisos: solo administrador configura y sincroniza; el token de enlace es
  obligatorio y no sirve en el servicio equivocado.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
MOTOR = pathlib.Path(__file__).resolve().parent
FIX = MOTOR / "fixtures_cfdi"
FALLOS: list[str] = []

RFC = "GHA180912Q34"
PWD = "Clave-Puente-2026"
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_06 = "66666666-6666-6666-6666-666666666666"


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _password_local() -> str | None:
    env = RAIZ / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                return linea.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _dsn_base() -> tuple[str, str]:
    """(DSN de Auditoría, DSN de Contabilidad) locales o por variables de entorno."""
    pw = _password_local()
    aud = os.environ.get("AUDITORIA_DSN_AUDITORIA") or (
        f"postgresql://auditoria:{pw}@127.0.0.1:5433/auditoria" if pw else ""
    )
    cont = os.environ.get("AUDITORIA_DSN_CONTABILIDAD") or (
        f"postgresql://auditoria:{pw}@127.0.0.1:5433/contabilidad" if pw else ""
    )
    return aud, cont


def _asegurar_base(cont_dsn: str, aud_dsn: str) -> None:
    """Crea la base contabilidad si no existe (PostgreSQL local)."""
    import psycopg

    try:
        with psycopg.connect(cont_dsn, connect_timeout=3):
            return
    except psycopg.OperationalError:
        pass
    nombre = cont_dsn.rsplit("/", 1)[1].split("?", 1)[0]
    admin_dsn = cont_dsn.rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin_dsn, autocommit=True) as con:
        existe = con.execute("SELECT 1 FROM pg_database WHERE datname = %s", (nombre,)).fetchone()
        if not existe:
            con.execute(f'CREATE DATABASE "{nombre}" OWNER auditoria')


def _aplicar(dsn: str) -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar migraciones: {resultado.stderr or resultado.stdout}")


@contextlib.contextmanager
def _entorno(servicio: str, dsn: str, archivos: str):
    previos = {k: os.environ.get(k) for k in ("DATABASE_URL", "AUDITORIA_SERVICIO", "AUDITORIA_ARCHIVOS")}
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_SERVICIO"] = servicio
    os.environ["AUDITORIA_ARCHIVOS"] = archivos
    try:
        yield
    finally:
        for clave, valor in previos.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


def _limpiar(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))


def _sql(dsn: str, consulta: str, parametros: tuple = ()):
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as con:
        cursor = con.execute(consulta, parametros)
        return cursor.fetchall() if cursor.description else []


def _puerto_libre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http(metodo: str, url: str, token: str | None = None, cuerpo: dict | None = None, archivo: tuple | None = None):
    cabeceras = {"Accept": "application/json"}
    datos = None
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    if archivo is not None:
        limite = "----prueba" + os.urandom(8).hex()
        nombre, contenido, tipo = archivo
        datos = (
            f"--{limite}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"{nombre}\"\r\n"
            f"Content-Type: {tipo}\r\n\r\n"
        ).encode("utf-8") + contenido + f"\r\n--{limite}--\r\n".encode("utf-8")
        cabeceras["Content-Type"] = f"multipart/form-data; boundary={limite}"
    elif cuerpo is not None:
        datos = json.dumps(cuerpo).encode("utf-8")
        cabeceras["Content-Type"] = "application/json"
    peticion = urllib.request.Request(url, data=datos, headers=cabeceras, method=metodo)
    try:
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            texto = respuesta.read().decode("utf-8")
            return respuesta.status, (json.loads(texto) if texto else None)
    except urllib.error.HTTPError as error:
        texto = error.read().decode("utf-8", errors="replace")
        try:
            datos_error = json.loads(texto) if texto else None
        except ValueError:
            datos_error = {"detail": texto[:300]}
        return error.code, datos_error


def _esperar(url: str, proceso: subprocess.Popen, nombre: str) -> dict:
    limite = time.time() + 45
    while time.time() < limite:
        if proceso.poll() is not None:
            salida = (proceso.stdout.read() if proceso.stdout else "") + (proceso.stderr.read() if proceso.stderr else "")
            raise RuntimeError(f"El servidor de {nombre} terminó antes de arrancar:\n{salida[-2000:]}")
        try:
            estado, datos = _http("GET", url + "/salud")
            if estado == 200 and isinstance(datos, dict):
                return datos
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)
    raise RuntimeError(f"El servidor de {nombre} no respondió a tiempo.")


def probar_unidad() -> None:
    import puente

    print("Validaciones sin red")
    completo = puente._marca_paquete_contabilidad(
        {"completo": True, "incompleto": False, "pendientes": 0, "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 0}],
    )
    revisar(completo["completo"] is True and completo["incompleto"] is False and completo["marca_presente"], "un paquete con marca explícita completa y sin pendientes se acepta como completo")
    viejo = puente._marca_paquete_contabilidad(
        {"servicio": "contabilidad", "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 0}],
    )
    revisar(viejo["completo"] is False and viejo["incompleto"] is True and viejo["marca_presente"] is False and "marca" in viejo["motivo"], "un paquete de la versión anterior sin marca no se asume completo")
    marcado_incompleto = puente._marca_paquete_contabilidad(
        {"completo": False, "incompleto": True, "pendientes": 2, "resumen": {"pendientes": 2}},
        [{"sin_clasificar": 2}],
    )
    revisar(marcado_incompleto["completo"] is False and marcado_incompleto["incompleto"] is True and marcado_incompleto["pendientes"] == 2, "un paquete marcado incompleto conserva el número de pendientes")
    inconsistente = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": 0, "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 1}],
    )
    revisar(inconsistente["completo"] is False and inconsistente["incompleto"] is True, "aunque diga completo, una línea SIN-CLASIFICAR deja el paquete incompleto")
    contradictorio = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": 2, "resumen": {"pendientes": 2}},
        [{"sin_clasificar": 0}],
    )
    revisar(contradictorio["completo"] is False and contradictorio["incompleto"] is True and contradictorio["pendientes"] == 2 and "dice completo pero reporta pendientes" in contradictorio["motivo"], "completo con pendientes mayores que cero no se guarda como completo")
    negativo = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": -1, "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 0}],
    )
    revisar(negativo["completo"] is False and negativo["incompleto"] is True and "negativo" in negativo["motivo"], "pendientes negativos no se guardan como mes completo")
    resumen_pendiente = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": 0, "resumen": {"pendientes": 2}},
        [{"sin_clasificar": 0}],
    )
    revisar(resumen_pendiente["completo"] is False and resumen_pendiente["pendientes"] == 2, "el conteo de pendientes del resumen también impide marcar completo")
    marcas_rotas = puente._marca_paquete_contabilidad(
        {"completo": True, "incompleto": True, "pendientes": 0},
        [{"sin_clasificar": 0}],
    )
    revisar(marcas_rotas["completo"] is False and marcas_rotas["incompleto"] is True, "un paquete con completo e incompleto a la vez no se guarda como completo")
    booleano = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": True, "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 0}],
    )
    revisar(booleano["completo"] is False and booleano["incompleto"] is True and "inválido" in booleano["motivo"], "pendientes booleano no se toma como conteo válido ni deja el paquete completo")
    booleano_falso = puente._marca_paquete_contabilidad(
        {"completo": True, "pendientes": False, "resumen": {"pendientes": 0}},
        [{"sin_clasificar": 0}],
    )
    revisar(booleano_falso["completo"] is False and booleano_falso["incompleto"] is True, "pendientes false tampoco es un conteo cero válido")
    for anio, mes in ((1999, 1), (2026, 0), (2026, 13), ("x", 1)):
        try:
            puente._validar_periodo(anio, mes)
            revisar(False, f"periodo inválido {anio}-{mes} debe rechazarse")
        except puente.ErrorPuente:
            revisar(True, f"periodo inválido {anio}-{mes} se rechaza")
    try:
        puente.importar_paquete_auditoria(None, "00000000-0000-0000-0000-000000000000", {"servicio": "contabilidad"})
        revisar(False, "un paquete de Contabilidad no se importa como si fuera de Auditoría")
    except puente.ErrorPuente:
        revisar(True, "un paquete de Contabilidad no se importa como si fuera de Auditoría")
    try:
        puente.importar_paquete_contabilidad(None, "00000000-0000-0000-0000-000000000000", {"servicio": "auditoria"})
        revisar(False, "un paquete de Auditoría no se importa como si fuera de Contabilidad")
    except puente.ErrorPuente:
        revisar(True, "un paquete de Auditoría no se importa como si fuera de Contabilidad")
    import copy
    import iva_contabilidad

    def libro_valido_remoto() -> dict:
        bloque = {"total_base": "0.00", "total_iva": "0.00", "por_tasa": {}, "filas": []}
        return {
            "servicio": "auditoria",
            "version": 1,
            "empresa": {"rfc": "GHA180912Q34", "nombre": "Empresa"},
            "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30"},
            "procedencia": {
                "servicio": "auditoria", "motor": "engine/iva.py", "base_fiscal": "9bd48a6",
                "generado_en": "2026-11-30T12:00:00+00:00", "hash_entradas": "a" * 64,
            },
            "libro": {
                "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30", "empresa_rfc": "GHA180912Q34"},
                "causado": copy.deepcopy(bloque),
                "acreditable": copy.deepcopy(bloque),
                "no_acreditable": copy.deepcopy(bloque),
                "pendiente_ppd": [], "pendiente_ppd_iva": "0.00", "pendiente_causar_iva": "0.00",
                "excluidas": [], "avisos": [], "cuadre": {"cuadra": True},
                "procedencia": {
                    "servicio": "auditoria", "motor": "engine/iva.py", "base_fiscal": "9bd48a6",
                    "generado_en": "2026-11-30T12:00:00+00:00", "hash_entradas": "a" * 64,
                },
            },
        }

    base_remoto = libro_valido_remoto()
    libro_ok, _, _ = iva_contabilidad._validar_remoto(base_remoto, 2026, 11, "GHA180912Q34")
    revisar(isinstance(libro_ok, dict) and libro_ok["periodo"]["mes"] == 11, "la respuesta remota válida del Libro pasa la validación de tipos")

    casos_invalidos: list[tuple[str, dict]] = []
    def agregar_caso(nombre: str, cambio) -> None:
        caso = libro_valido_remoto()
        cambio(caso)
        casos_invalidos.append((nombre, caso))

    agregar_caso("periodo como cadena", lambda c: c["libro"].__setitem__("periodo", "2026-11"))
    agregar_caso("falta causado", lambda c: c["libro"].pop("causado"))
    agregar_caso("causado como cadena", lambda c: c["libro"].__setitem__("causado", "bloque"))
    agregar_caso("total_iva null", lambda c: c["libro"]["causado"].__setitem__("total_iva", None))
    agregar_caso("total_iva flotante", lambda c: c["libro"]["causado"].__setitem__("total_iva", 160.0))
    agregar_caso("total_base de un decimal", lambda c: c["libro"]["causado"].__setitem__("total_base", "1.0"))
    agregar_caso("por_tasa lista", lambda c: c["libro"]["acreditable"].__setitem__("por_tasa", []))
    agregar_caso("filas cadena", lambda c: c["libro"]["no_acreditable"].__setitem__("filas", "filas"))
    agregar_caso("fila sin importes", lambda c: c["libro"]["causado"]["filas"].append({"factura_uuid": "u", "base": "1.00"}))
    agregar_caso("pendiente_ppd objeto", lambda c: c["libro"].__setitem__("pendiente_ppd", {}))
    agregar_caso("pendiente_ppd_iva con un decimal", lambda c: c["libro"].__setitem__("pendiente_ppd_iva", "1.0"))
    agregar_caso("pendiente_pue objeto", lambda c: c["libro"].__setitem__("pendiente_pue", {}))
    agregar_caso("pendiente_pue_iva con un decimal", lambda c: c["libro"].__setitem__("pendiente_pue_iva", "1.0"))
    agregar_caso("notas_ppd_aplicadas objeto", lambda c: c["libro"].__setitem__("notas_ppd_aplicadas", {}))
    agregar_caso("reclasificados lista", lambda c: c["libro"].__setitem__("reclasificados", []))
    agregar_caso("excluidas objeto", lambda c: c["libro"].__setitem__("excluidas", {}))
    agregar_caso("avisos objeto", lambda c: c["libro"].__setitem__("avisos", {}))
    agregar_caso("cuadre lista", lambda c: c["libro"].__setitem__("cuadre", []))
    agregar_caso("falta empresa", lambda c: c.pop("empresa"))
    agregar_caso("empresa_rfc del periodo de otra empresa", lambda c: c["libro"]["periodo"].__setitem__("empresa_rfc", "XAXX010101000"))
    agregar_caso("empresa_rfc del periodo vacío", lambda c: c["libro"]["periodo"].__setitem__("empresa_rfc", "   "))
    agregar_caso("fechas de otro mes", lambda c: c["libro"]["periodo"].update({"desde": "2026-10-01", "hasta": "2026-10-31"}))
    agregar_caso("hasta no es fin de mes", lambda c: c["libro"]["periodo"].__setitem__("hasta", "2026-11-29"))
    agregar_caso("fecha inexistente", lambda c: c["libro"]["periodo"].__setitem__("desde", "2026-11-31"))
    agregar_caso("fecha sin formato ISO", lambda c: c["libro"]["periodo"].__setitem__("desde", "01/11/2026"))
    agregar_caso("hash mayúsculas", lambda c: c["procedencia"].__setitem__("hash_entradas", "A" * 64))
    for nombre, caso in casos_invalidos:
        try:
            iva_contabilidad._validar_remoto(caso, 2026, 11, "GHA180912Q34")
            revisar(False, f"respuesta remota inválida rechazada: {nombre}")
        except iva_contabilidad.ErrorIvaContabilidad:
            revisar(True, f"respuesta remota inválida rechazada: {nombre}")
    previo_local = os.environ.get("AUDITORIA_PERMITIR_RED_LOCAL")
    try:
        try:
            puente.traer_paquete("http://127.0.0.1:9", "x" * 32, "auditoria", 2026, 11, timeout=0.5)
            revisar(False, "http:// sin sandbox local debe rechazarse")
        except puente.ErrorPuente as error:
            revisar("https://" in str(error), "sin sandbox local el puente exige https://")
        os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"
        try:
            puente.traer_paquete("https://127.0.0.1:9", "x" * 32, "auditoria", 2026, 11, timeout=0.5)
            revisar(False, "un servidor remoto apagado debe dar error claro")
        except puente.ErrorPuente as error:
            revisar("No se pudo conectar" in str(error), "un servidor remoto apagado da error claro de conexión")
        try:
            puente.traer_paquete("http://169.254.169.254:9", "x" * 32, "auditoria", 2026, 11, timeout=0.5)
            revisar(False, "una IP de metadatos debe rechazarse")
        except puente.ErrorPuente as error:
            revisar("red no permitida" in str(error).lower() or "https://" in str(error), "el puente bloquea la IP de metadatos")
        os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "0"
        try:
            puente.traer_paquete("http://127.0.0.1:9", "x" * 32, "auditoria", 2026, 11, timeout=0.5)
            revisar(False, "con el sandbox apagado debe rechazar http local")
        except puente.ErrorPuente as error:
            revisar("https://" in str(error), "apagar el sandbox vuelve a exigir https://")
    finally:
        if previo_local is None:
            os.environ.pop("AUDITORIA_PERMITIR_RED_LOCAL", None)
        else:
            os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = previo_local


def probar_integracion() -> None:
    import psycopg

    aud_dsn, cont_dsn = _dsn_base()
    if not aud_dsn or not cont_dsn:
        print("Falta POSTGRES_PASSWORD en .env (o AUDITORIA_DSN_AUDITORIA / AUDITORIA_DSN_CONTABILIDAD).")
        FALLOS.append("sin bases de datos")
        return
    _asegurar_base(cont_dsn, aud_dsn)
    _aplicar(aud_dsn)
    _aplicar(cont_dsn)
    _limpiar(aud_dsn)
    _limpiar(cont_dsn)

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_puente_"))
    archivos_aud = tmp / "archivos_auditoria"
    archivos_cont = tmp / "archivos_contabilidad"
    archivos_aud.mkdir(parents=True, exist_ok=True)
    archivos_cont.mkdir(parents=True, exist_ok=True)

    import api_cli
    from api import VERSION as VERSION_API

    print("Preparación de empresas y usuarios en cada base")
    with _entorno("auditoria", aud_dsn, str(archivos_aud)):
        aud_tenant = api_cli.crear_empresa("Grupo Halcón (Auditoría)", RFC)
        api_cli.crear_usuario(RFC, "admin@puente.mx", "Admin Auditoría", "administrador", PWD)
        api_cli.crear_usuario(RFC, "fiscal@puente.mx", "Fiscal Auditoría", "fiscalista", PWD)
    with _entorno("contabilidad", cont_dsn, str(archivos_cont)):
        cont_tenant = api_cli.crear_empresa("Grupo Halcón (Contabilidad)", RFC)
        api_cli.crear_usuario(RFC, "admin@puente.mx", "Admin Contabilidad", "administrador", PWD)
        api_cli.crear_usuario(RFC, "fiscal@puente.mx", "Fiscal Contabilidad", "fiscalista", PWD)

    puerto_aud, puerto_cont = _puerto_libre(), _puerto_libre()
    url_aud, url_cont = f"http://127.0.0.1:{puerto_aud}", f"http://127.0.0.1:{puerto_cont}"
    entorno_base = {
        **os.environ,
        "PYTHONPATH": str(MOTOR),
        "AUDITORIA_MIGRAR": "0",
        "AUDITORIA_WEBAUTHN_RP_ID": "localhost",
        "AUDITORIA_WEBAUTHN_ORIGENES": "http://localhost:5173",
        "AUDITORIA_ORIGENES": "null,http://localhost:5173",
        "AUDITORIA_PERMITIR_RED_LOCAL": "1",
        "PYTHONUTF8": "1",
    }

    def lanzar(servicio: str, puerto: int, dsn: str, archivos: pathlib.Path) -> subprocess.Popen:
        entorno = {
            **entorno_base,
            "AUDITORIA_SERVICIO": servicio,
            "DATABASE_URL": dsn,
            "AUDITORIA_ARCHIVOS": str(archivos),
        }
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "api:aplicacion", "--host", "127.0.0.1", "--port", str(puerto), "--log-level", "warning"],
            cwd=str(MOTOR),
            env=entorno,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    proc_aud = lanzar("auditoria", puerto_aud, aud_dsn, archivos_aud)
    proc_cont = lanzar("contabilidad", puerto_cont, cont_dsn, archivos_cont)
    try:
        salud_aud = _esperar(url_aud, proc_aud, "Auditoría")
        salud_cont = _esperar(url_cont, proc_cont, "Contabilidad")

        def login(url: str, email: str) -> str:
            estado, datos = _http("POST", url + "/api/v1/sesiones", cuerpo={"empresa": RFC, "email": email, "password": PWD})
            if estado not in (200, 201):
                raise RuntimeError(f"Login falló en {url} para {email}: {estado} {datos}")
            return datos["token"]

        tok_aud_admin = login(url_aud, "admin@puente.mx")
        tok_aud_fiscal = login(url_aud, "fiscal@puente.mx")
        tok_cont_admin = login(url_cont, "admin@puente.mx")
        tok_cont_fiscal = login(url_cont, "fiscal@puente.mx")

        print("Salud y superficies separadas por servicio")
        revisar(
            salud_aud.get("servicio") == "auditoria"
            and salud_aud.get("estado") == "ok"
            and salud_aud.get("version") == VERSION_API,
            f"/salud de Auditoría dice servicio auditoria, versión {VERSION_API}",
        )
        revisar(salud_cont.get("servicio") == "contabilidad" and salud_cont.get("nombre") == "Contabilidad CFDI", "/salud de Contabilidad dice servicio contabilidad")

        _, open_aud = _http("GET", url_aud + "/openapi.json")
        _, open_cont = _http("GET", url_cont + "/openapi.json")
        rutas_aud, rutas_cont = set((open_aud or {}).get("paths", {})), set((open_cont or {}).get("paths", {}))
        revisar("/api/v1/verdad/resumen" in rutas_aud and "/api/v1/iva/libro" in rutas_aud and "/api/v1/banco/cuentas" in rutas_aud and "/api/v1/excepciones" in rutas_aud, "Auditoría publica verdad, IVA, banco y excepciones")
        revisar(not any(r.startswith("/api/v1/contabilidad") for r in rutas_aud), "Auditoría no publica las rutas de Contabilidad")
        revisar("/api/v1/contabilidad/estado-resultados" in rutas_cont and "/api/v1/contabilidad/alertas" in rutas_cont and "/api/v1/contabilidad/exportacion" in rutas_cont, "Contabilidad publica resultados, alertas y exportación")
        revisar(not any(r.startswith(("/api/v1/verdad", "/api/v1/iva", "/api/v1/banco", "/api/v1/canales")) for r in rutas_cont), "Contabilidad no publica verdad, IVA, banco ni canales")
        revisar("/api/v1/excepciones" not in rutas_cont and "/api/v1/hallazgos" not in rutas_cont, "Contabilidad no publica excepciones ni hallazgos de auditoría")
        for ruta in ("/api/v1/boveda/secretos/{tipo}", "/api/v1/sat/descargas", "/api/v1/sat/programacion", "/api/v1/sat/estatus/{uuid_cfdi}"):
            revisar(ruta in rutas_aud and ruta in rutas_cont, f"bóveda/SAT (e.firma) presentes en ambos servicios: {ruta}")
        revisar("/api/v1/facturas" in rutas_aud and "/api/v1/facturas" in rutas_cont and "/api/v1/archivos" in rutas_cont, "ambos comparten carga de archivos y bandeja de facturas")
        revisar("/api/v1/puente/sincronizar" in rutas_aud and "/api/v1/puente/sincronizar" in rutas_cont, "ambos exponen el puente")

        estado, _ = _http("GET", url_aud + "/api/v1/contabilidad/cuentas", token=tok_aud_admin)
        revisar(estado == 404, "Auditoría responde 404 en rutas de Contabilidad")
        estado, _ = _http("GET", url_cont + "/api/v1/verdad/resumen?anio=2026&mes=11", token=tok_cont_admin)
        revisar(estado == 404, "Contabilidad responde 404 en rutas de Auditoría")
        estado, _ = _http("GET", url_cont + "/api/v1/excepciones", token=tok_cont_admin)
        revisar(estado == 404, "Contabilidad no expone excepciones")
        for ruta in ("/api/v1/boveda/secretos", "/api/v1/sat/descargas", "/api/v1/sat/programacion"):
            ea, _ = _http("GET", url_aud + ruta, token=tok_aud_admin)
            ec, _ = _http("GET", url_cont + ruta, token=tok_cont_admin)
            revisar(ea == 200 and ec == 200, f"bóveda y SAT responden en ambos servicios: {ruta} ({ea}/{ec})")

        print("Worker de Contabilidad: importa, clasifica por regla y prepara la cola de dudas")
        estado, catalogo = _http("POST", url_cont + "/api/v1/contabilidad/cuentas/iniciales", token=tok_cont_admin)
        revisar(estado in (200, 201), "Contabilidad carga su catálogo inicial de cuentas")
        estado, cuentas = _http("GET", url_cont + "/api/v1/contabilidad/cuentas", token=tok_cont_admin)
        cuenta_607 = next((c for c in (cuentas or {}).get("cuentas", []) if c["codigo"] == "607-001"), None)
        revisar(cuenta_607 is not None, "la cuenta 607-001 (Alimentación) existe en el catálogo")
        estado, regla = _http(
            "POST",
            url_cont + "/api/v1/contabilidad/reglas",
            token=tok_cont_admin,
            cuerpo={"ambito": "recibida", "tipo": "descripcion", "patron": "Leche", "cuenta_id": cuenta_607["id"], "prioridad": 100, "nota": "Prueba de puente"},
        )
        revisar(estado in (200, 201), "Contabilidad crea una regla de clasificación (Leche -> Alimentación)")

        estado, subida = _http(
            "POST", url_cont + "/api/v1/archivos", token=tok_cont_admin,
            archivo=("03_exento.xml", (FIX / "03_exento.xml").read_bytes(), "application/xml"),
        )
        revisar(estado == 202 and (subida.get("trabajo") or {}).get("id"), "Contabilidad acepta un XML por su propia API")
        import worker
        with _entorno("contabilidad", cont_dsn, str(archivos_cont)):
            procesados = worker.procesar_todos(tenant_id=cont_tenant, limite=10)
        revisar(len(procesados) == 1 and procesados[0]["estado"] == "terminado", "el worker de Contabilidad procesa el XML")
        resultado = (procesados[0].get("resultado") or {}) if procesados else {}
        revisar("verdad_expedientes" not in resultado and "verdad_error" not in resultado, "el worker de Contabilidad no crea expedientes de verdad (eso es de Auditoría)")
        prep = resultado.get("contabilidad") or []
        revisar(bool(prep) and prep[0].get("anio") == 2026 and prep[0].get("mes") == 11, "el worker prepara el periodo contable del mes importado")
        revisar(bool(prep) and prep[0].get("pendientes") == 0 and prep[0].get("cola_en_cero") is True, "la regla clasifica la factura y la cola de dudas queda en cero")
        with psycopg.connect(cont_dsn) as con:
            preguntas_abiertas = con.execute("SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s AND estado = 'abierta'", (cont_tenant,)).fetchone()[0]
            expedientes = con.execute("SELECT count(*) FROM verdad_expedientes WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
            auditorias = con.execute("SELECT count(*) FROM auditorias WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
        revisar(preguntas_abiertas == 0, "no quedan preguntas abiertas del mes")
        revisar(expedientes == 0 and auditorias == 1, "la base de Contabilidad tiene la factura importada y ningún expediente de verdad")

        estado, alertas = _http("GET", url_cont + "/api/v1/contabilidad/alertas?anio=2026&mes=11", token=tok_cont_admin)
        revisar(estado == 200 and "resumen" in (alertas or {}) and "alertas" in (alertas or {}), "Contabilidad calcula sus alertas fiscales del mes")
        estado, resultados = _http("GET", url_cont + "/api/v1/contabilidad/estado-resultados?anio=2026&mes=11", token=tok_cont_admin)
        revisar(estado == 200 and (resultados or {}).get("cuadre", {}).get("cuadra") is True and resultados.get("estado") == "completo", "el estado de resultados de Contabilidad cuadra con las facturas")
        revisar(any(c["codigo"] == "607-001" and c["facturas"] == 1 for c in resultados.get("gastos", {}).get("cuentas", [])), "la factura quedó clasificada en Alimentación (607-001)")

        print("Puente Auditoría -> Contabilidad")
        estado, _ = _http("POST", url_aud + "/api/v1/puente/claves", token=tok_aud_fiscal, cuerpo={"etiqueta": "No permitida"})
        revisar(estado == 403, "un fiscalista no puede emitir claves de enlace")
        estado, clave_aud = _http("POST", url_aud + "/api/v1/puente/claves", token=tok_aud_admin, cuerpo={"etiqueta": "Contabilidad"})
        revisar(estado == 201 and len((clave_aud or {}).get("token", "")) >= 32, "Auditoría emite un token de enlace para Contabilidad")
        token_aud = (clave_aud or {}).get("token", "")
        estado, claves = _http("GET", url_aud + "/api/v1/puente/estado", token=tok_aud_admin)
        revisar(estado == 200 and claves.get("servicio") == "auditoria" and claves.get("par") == "contabilidad" and len(claves.get("claves", [])) == 1, "Auditoría muestra su estado del puente y su par")
        revisar(all("token" not in c for c in claves.get("claves", [])), "la lista de claves nunca devuelve el token, solo su etiqueta")

        estado, paquete = _http("GET", url_aud + "/api/v1/puente/datos/auditoria?anio=2026&mes=11", token=token_aud)
        revisar(estado == 200 and paquete.get("servicio") == "auditoria" and paquete.get("facturas") == [], "el enlace directo de Auditoría responde con el paquete del mes")
        estado, _ = _http("GET", url_aud + "/api/v1/puente/datos/auditoria?anio=2026&mes=11")
        revisar(estado == 401, "el paquete de Auditoría exige token de enlace")
        estado, _ = _http("GET", url_aud + "/api/v1/puente/datos/auditoria?anio=2026&mes=11", token="x" * 40)
        revisar(estado == 401, "un token inventado se rechaza")
        estado, _ = _http("GET", url_cont + "/api/v1/puente/datos/contabilidad?anio=2026&mes=11", token=token_aud)
        revisar(estado == 401, "el token de Auditoría no sirve para pedir datos a Contabilidad")

        estado, _ = _http(
            "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_fiscal,
            cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": token_aud},
        )
        revisar(estado == 403, "un fiscalista no puede configurar la conexión del puente")
        estado, _ = _http(
            "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
            cuerpo={"servicio_remoto": "contabilidad", "url": url_aud, "token": token_aud},
        )
        revisar(estado == 400, "un servicio no se puede conectar consigo mismo")
        estado, _ = _http(
            "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
            cuerpo={"servicio_remoto": "auditoria", "url": "ftp://malo", "token": token_aud},
        )
        revisar(estado == 400, "una URL inválida se rechaza")
        estado, conexion = _http(
            "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
            cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": token_aud},
        )
        revisar(estado == 200 and conexion.get("servicio_remoto") == "auditoria", "Contabilidad guarda la URL y el token de Auditoría (token cifrado)")
        with psycopg.connect(cont_dsn) as con:
            cifrado = con.execute("SELECT token_cifrado FROM puente_conexiones WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
        revisar(token_aud not in cifrado, "el token de enlace no se guarda en claro en la base")
        estado, _ = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_fiscal, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 403, "un fiscalista no puede sincronizar")
        estado, _ = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 20})
        revisar(estado == 422, "un mes inválido se rechaza al sincronizar")

        # Auditoría recibe dos facturas: 01 (PUE) y 06 (nota de crédito).
        for nombre in ("01_pue_correcta.xml", "06_nota_credito_sin_relacion.xml"):
            estado, _ = _http("POST", url_aud + "/api/v1/archivos", token=tok_aud_admin, archivo=(nombre, (FIX / nombre).read_bytes(), "application/xml"))
            if estado != 202:
                raise RuntimeError(f"Auditoría no aceptó {nombre}: {estado}")
        with _entorno("auditoria", aud_dsn, str(archivos_aud)):
            procesados_aud = worker.procesar_todos(tenant_id=aud_tenant, limite=10)
        revisar(len(procesados_aud) == 2 and all(p["estado"] == "terminado" for p in procesados_aud), "el worker de Auditoría procesa sus dos facturas")
        revisar(all("verdad_expedientes" in (p.get("resultado") or {}) for p in procesados_aud), "el worker de Auditoría crea los expedientes de verdad")
        estado, exp01 = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_local = next((h for h in (exp01 or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(estado == 200 and hecho_local.get("veredicto") == "consistente" and "SIN-CLASIFICAR" in hecho_local.get("motivo", ""), "sin puente, Auditoría usa su borrador local de contabilidad y lo deja consistente mientras haya SIN-CLASIFICAR")

        estado, sync = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 200 and (sync or {}).get("resultado", {}).get("facturas_nuevas") == 2, "Contabilidad sincroniza y recibe 2 facturas nuevas de Auditoría")
        res_sync = (sync or {}).get("resultado", {})
        revisar(res_sync.get("facturas_actualizadas") == 0 and res_sync.get("conceptos", 0) >= 2, "la primera sincronización importa también los conceptos")
        with psycopg.connect(cont_dsn) as con:
            total_cont = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
            ids_antes = [fila[0] for fila in con.execute("SELECT id FROM conceptos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            impuestos_ids_antes = [fila[0] for fila in con.execute("SELECT id FROM concepto_impuestos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            impuestos_cont = con.execute("SELECT count(*) FROM concepto_impuestos WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
            desglose_cont = con.execute("SELECT bool_and(desglose_impuestos) FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (cont_tenant, UUID_01)).fetchone()[0]
            factura_01 = con.execute("SELECT estatus_sat, rfc_emisor, total FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (cont_tenant, UUID_01)).fetchone()
        revisar(total_cont == 3 and factura_01 is not None and factura_01[0] == "vigente", "Contabilidad tiene sus 3 facturas: la propia (03) y las 2 de Auditoría (01 y 06)")
        revisar(impuestos_cont >= 2 and desglose_cont is True, "el paquete real de Auditoría trae el desglose por concepto y Contabilidad lo guarda")
        estado, detalle_cont = _http("GET", url_cont + f"/api/v1/facturas/{UUID_01}", token=tok_cont_admin)
        revisar(
            estado == 200 and (detalle_cont or {}).get("desglose_impuestos") is True
            and all("impuestos" in c for c in (detalle_cont or {}).get("conceptos", []))
            and {"cabecera", "concepto", "diferencia", "coincide"} <= set(((detalle_cont or {}).get("retenciones") or {}).keys()),
            "el detalle de factura expone el desglose por concepto y la comparación de retenciones",
        )
        revisar(len(res_sync.get("contabilidad") or []) >= 1 and (res_sync.get("contabilidad") or [{}])[0].get("pendientes", 0) >= 1, "al importar, Contabilidad prepara la cola de dudas: la factura 01 sin regla queda pendiente")
        with psycopg.connect(cont_dsn) as con:
            preguntas = con.execute("SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s AND estado = 'abierta'", (cont_tenant,)).fetchone()[0]
        revisar(preguntas >= 1, "la pregunta de clasificación de la factura 01 queda en la cola")

        estado, sync2 = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        res2 = (sync2 or {}).get("resultado", {})
        revisar(estado == 200 and res2.get("facturas_nuevas") == 0 and res2.get("facturas_actualizadas") == 2, "una segunda sincronización es idempotente: 0 nuevas, 2 actualizadas")
        with psycopg.connect(cont_dsn) as con:
            ids_despues = [fila[0] for fila in con.execute("SELECT id FROM conceptos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            impuestos_ids_despues = [fila[0] for fila in con.execute("SELECT id FROM concepto_impuestos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            total_cont2 = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
        revisar(ids_antes == ids_despues and impuestos_ids_antes == impuestos_ids_despues and total_cont2 == 3, "la sincronización repetida conserva los ids de conceptos y del desglose (no rompe preguntas ni clasificaciones) y no duplica facturas")

        print("Puente: reconciliación de conceptos con clasificaciones manuales")
        from decimal import Decimal
        from psycopg.rows import dict_row

        def concepto_paquete(descripcion: str, importe: str = "250.00", **cambios) -> dict:
            base = {
                "clave_prod_serv": "81111500", "clave_unidad": "E48", "objeto_imp": "02",
                "descripcion": descripcion, "cantidad": "1", "valor_unitario": importe,
                "descuento": "0.00", "tasa_iva": "0.16", "iva_exento": False,
                "tasa_ieps": "0", "importe": importe,
            }
            base.update(cambios)
            return base

        def paquete_conceptos(conceptos: list[dict], uuid: str, empresa_rfc: str = RFC, fecha: str = "2027-01-15", con_impuestos: bool = False) -> dict:
            subtotal = sum((Decimal(str(c["importe"])) for c in conceptos), Decimal("0"))
            iva = sum((Decimal("0") if c.get("iva_exento") else Decimal(str(c["importe"])) * Decimal(str(c.get("tasa_iva", "0.16"))) for c in conceptos), Decimal("0"))
            conceptos_paquete = []
            for c in conceptos:
                copia = dict(c)
                if con_impuestos and "impuestos" not in copia:
                    tasa = Decimal(str(copia.get("tasa_iva", "0.16")))
                    importe = Decimal(str(copia["importe"]))
                    copia["impuestos"] = [{
                        "tipo": "traslado", "impuesto": "002",
                        "base": f"{importe:.2f}", "tipo_factor": "Exento" if copia.get("iva_exento") else "Tasa",
                        "tasa_o_cuota": None if copia.get("iva_exento") else f"{tasa:.6f}",
                        "importe": None if copia.get("iva_exento") else f"{importe * tasa:.2f}",
                    }]
                conceptos_paquete.append(copia)
            paquete = {
                "servicio": "auditoria", "version": 1,
                "empresa": {"rfc": empresa_rfc, "nombre": "Prueba puente"},
                "periodo": {"anio": 2027, "mes": 1, "desde": "2027-01-01", "hasta": "2027-01-31"},
                "generado_en": "2027-01-15T10:00:00+00:00",
                "facturas": [{
                    "uuid_cfdi": uuid, "tipo": "I", "rfc_emisor": "NDI150203K21",
                    "nombre_emisor": "NUBE DIGITAL SA DE CV", "rfc_receptor": empresa_rfc,
                    "nombre_receptor": "Receptor de prueba", "fecha": fecha,
                    "fecha_hora": f"{fecha}T10:00:00", "moneda": "MXN", "tipo_cambio": "1",
                    "metodo_pago": "PUE", "forma_pago": "03", "uso_cfdi": "G03", "exportacion": "01",
                    "regimen_emisor": "601", "regimen_receptor": "601",
                    "subtotal": f"{subtotal:.2f}", "descuento": "0.00", "total": f"{subtotal + iva:.2f}",
                    "iva_trasladado": f"{iva:.2f}", "iva_retenido": "0.00", "isr_retenido": "0.00",
                    "ieps": "0.00", "estatus_sat": "vigente", "uuid_relacionado": None,
                    "xml_hash": "a" * 64, "conceptos": conceptos_paquete,
                    **({"desglose_impuestos": True} if con_impuestos else {}),
                }],
                "verificacion": {},
                **({"desglose_impuestos": True} if con_impuestos else {}),
            }
            return paquete

        def abrir_cont(tenant_id, row_factory=dict_row):
            con = psycopg.connect(cont_dsn, row_factory=row_factory)
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            return con

        def conceptos_bridge(con, uuid_cfdi: str) -> list[dict]:
            return [dict(f) for f in con.execute(
                """
                SELECT c.id, c.descripcion, c.importe, c.cantidad, c.valor_unitario
                  FROM conceptos c JOIN facturas f ON f.id = c.factura_id
                 WHERE f.uuid_cfdi = %s ORDER BY c.id
                """,
                (uuid_cfdi,),
            ).fetchall()]

        def impuestos_bridge(con, uuid_cfdi: str) -> list[dict]:
            return [dict(f) for f in con.execute(
                """
                SELECT ci.id, ci.concepto_id, ci.orden, ci.tipo, ci.impuesto, ci.base,
                       ci.tipo_factor, ci.tasa_o_cuota, ci.importe
                  FROM concepto_impuestos ci JOIN facturas f ON f.id = ci.factura_id
                 WHERE f.uuid_cfdi = %s ORDER BY ci.concepto_id, ci.orden, ci.id
                """,
                (uuid_cfdi,),
            ).fetchall()]

        def overrides_bridge(con, uuid_cfdi: str) -> dict[int, str]:
            filas = con.execute(
                """
                SELECT cm.item_clave, cm.cuenta_id::text AS cuenta_id
                  FROM clasificaciones_manuales cm JOIN facturas f ON f.id = cm.factura_id
                 WHERE f.uuid_cfdi = %s AND cm.item_clave ~ '^[0-9]+$'
                 ORDER BY cm.item_clave
                """,
                (uuid_cfdi,),
            ).fetchall()
            return {int(f["item_clave"]): f["cuenta_id"] for f in filas}

        def clasificar_bridge(con, uuid_cfdi: str, concepto_id: int, cuenta_id) -> None:
            con.execute(
                """
                INSERT INTO clasificaciones_manuales (tenant_id, factura_id, item_clave, cuenta_id, justificacion)
                SELECT tenant_id, id, %s, %s, 'Clasificación de prueba del puente'
                  FROM facturas WHERE uuid_cfdi = %s
                ON CONFLICT (tenant_id, factura_id, item_clave) DO UPDATE
                   SET cuenta_id = EXCLUDED.cuenta_id, justificacion = EXCLUDED.justificacion
                """,
                (str(concepto_id), str(cuenta_id), uuid_cfdi),
            )

        uuid_puente = "14141414-1414-1414-1414-141414141414"
        uuid_puente_dup = "15151515-1515-1515-1515-151515151515"
        uuid_puente_otra = "16161616-1616-1616-1616-161616161616"
        with abrir_cont(cont_tenant) as con:
            cuentas_puente = [str(f["id"]) for f in con.execute(
                "SELECT id FROM cuentas_contables ORDER BY codigo LIMIT 5"
            ).fetchall()]
            import puente
            base_puente = [concepto_paquete("Puente A"), concepto_paquete("Puente B"), concepto_paquete("Puente C"), concepto_paquete("Puente D")]
            con.execute("DELETE FROM conceptos WHERE factura_id IN (SELECT id FROM facturas WHERE uuid_cfdi = %s)", (uuid_puente,))
            resultado_puente = puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_puente, uuid_puente))
            revisar(resultado_puente["facturas_nuevas"] == 1 and resultado_puente["conceptos"] == 4, "el puente importa una factura de cuatro conceptos")
            filas_puente = conceptos_bridge(con, uuid_puente)
            ids_puente = {f["descripcion"]: int(f["id"]) for f in filas_puente}
            for indice, descripcion in enumerate(("Puente A", "Puente B", "Puente C", "Puente D")):
                clasificar_bridge(con, uuid_puente, ids_puente[descripcion], cuentas_puente[indice])
            overrides_puente = overrides_bridge(con, uuid_puente)
            estado_puente_antes = __import__("cola_contable").estado_resultados(con, cont_tenant, 2027, 1)
            revisar(len(ids_puente) == 4 and len(overrides_puente) == 4, "el puente permite clasificar manualmente los cuatro conceptos")

            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_puente, uuid_puente))
            revisar({f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_puente)} == ids_puente, "por el puente, el mismo paquete conserva los ids de los cuatro conceptos")
            revisar(overrides_bridge(con, uuid_puente) == overrides_puente, "por el puente, el mismo paquete conserva las clasificaciones manuales")
            revisar(__import__("cola_contable").estado_resultados(con, cont_tenant, 2027, 1)["resultado"] == estado_puente_antes["resultado"], "por el puente, el mismo paquete no cambia el estado de resultados")

            reordenado_puente = [base_puente[3], base_puente[1], base_puente[0], base_puente[2]]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(reordenado_puente, uuid_puente))
            revisar({f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_puente)} == ids_puente and overrides_bridge(con, uuid_puente) == overrides_puente, "por el puente, cambiar el orden conserva ids y clasificaciones por contenido")

            agregado_puente = base_puente + [concepto_paquete("Puente E")]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(agregado_puente, uuid_puente))
            ids_agregado_puente = {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_puente)}
            id_e_puente = ids_agregado_puente.get("Puente E")
            revisar(all(ids_agregado_puente.get(d) == ids_puente[d] for d in ids_puente) and id_e_puente is not None and id_e_puente not in ids_puente.values(), "por el puente, agregar un concepto conserva los ids anteriores y crea uno nuevo")
            revisar(overrides_bridge(con, uuid_puente) == overrides_puente, "por el puente, agregar un concepto no toca las clasificaciones anteriores")
            prep_puente = __import__("cola_contable").preparar_periodo(con, cont_tenant, 2027, 1)
            pregunta_e_puente = con.execute(
                "SELECT estado FROM preguntas_contables WHERE factura_uuid = %s AND item_clave = %s ORDER BY creada_en DESC LIMIT 1",
                (uuid_puente, str(id_e_puente)),
            ).fetchone()
            revisar(prep_puente["pendientes"] == 1 and pregunta_e_puente is not None and pregunta_e_puente["estado"] == "abierta", "por el puente, el concepto agregado queda en la cola de dudas")

            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_puente, uuid_puente))
            ids_sin_e_puente = {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_puente)}
            revisar("Puente E" not in ids_sin_e_puente and all(ids_sin_e_puente.get(d) == ids_puente[d] for d in ids_puente), "por el puente, quitar un concepto conserva los ids restantes")
            revisar(overrides_bridge(con, uuid_puente) == overrides_puente, "por el puente, quitar un concepto no toca las clasificaciones restantes")
            revisar(con.execute("SELECT count(*) AS n FROM clasificaciones_manuales WHERE item_clave = %s", (str(id_e_puente),)).fetchone()["n"] == 0, "por el puente no queda suelta la clasificación del concepto quitado")
            revisar(con.execute("SELECT estado, cierre_motivo FROM preguntas_contables WHERE factura_uuid = %s AND item_clave = %s ORDER BY creada_en DESC LIMIT 1", (uuid_puente, str(id_e_puente))).fetchone()["cierre_motivo"] == "concepto_eliminado", "por el puente la pregunta del concepto quitado se cierra con motivo")

            cambiado_puente = [base_puente[0], concepto_paquete("Puente B", importe="300.00"), base_puente[2], base_puente[3]]
            id_b_puente = ids_puente["Puente B"]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(cambiado_puente, uuid_puente))
            ids_cambiado_puente = {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_puente)}
            id_b_nuevo_puente = ids_cambiado_puente.get("Puente B")
            revisar(id_b_nuevo_puente is not None and id_b_nuevo_puente != id_b_puente and all(ids_cambiado_puente.get(d) == ids_puente[d] for d in ("Puente A", "Puente C", "Puente D")), "por el puente, un importe distinto reemplaza solo el id cambiado")
            overrides_cambiado_puente = overrides_bridge(con, uuid_puente)
            revisar(id_b_puente not in overrides_cambiado_puente and id_b_nuevo_puente not in overrides_cambiado_puente, "por el puente, la clasificación del concepto cambiado no se asigna al nuevo")
            __import__("cola_contable").preparar_periodo(con, cont_tenant, 2027, 1)
            revisar(con.execute("SELECT estado FROM preguntas_contables WHERE factura_uuid = %s AND item_clave = %s ORDER BY creada_en DESC LIMIT 1", (uuid_puente, str(id_b_nuevo_puente))).fetchone()["estado"] == "abierta", "por el puente, el concepto cambiado vuelve a la cola de dudas")
            con.commit()

        print("Puente: espacios en la descripción conservan id, clasificación y pregunta")
        uuid_puente_espacios = "18181818-1818-1818-1818-181818181818"
        with abrir_cont(cont_tenant) as con:
            puente.importar_paquete_auditoria(
                con, cont_tenant,
                paquete_conceptos([concepto_paquete("Parte 16")], uuid_puente_espacios, fecha="2027-10-15"),
            )
            fila_espacios_puente = conceptos_bridge(con, uuid_puente_espacios)
            id_espacios_puente = int(fila_espacios_puente[0]["id"])
            cola_mod = __import__("cola_contable")
            prep_espacios_puente = cola_mod.preparar_periodo(con, cont_tenant, 2027, 10)
            pregunta_espacios_puente = con.execute(
                """
                SELECT id FROM preguntas_contables
                 WHERE factura_uuid = %s AND item_clave = %s AND estado = 'abierta'
                """,
                (uuid_puente_espacios, str(id_espacios_puente)),
            ).fetchone()
            revisar(prep_espacios_puente["pendientes"] == 1 and pregunta_espacios_puente is not None, "por el puente, «Parte 16» entra a la cola de dudas antes de clasificarlo")
            if pregunta_espacios_puente is not None:
                cola_mod.clasificar_manual(
                    con, cont_tenant, None,
                    {
                        "factura_uuid": uuid_puente_espacios,
                        "item_clave": str(id_espacios_puente),
                        "cuenta_id": cuenta_607["id"],
                        "justificacion": "Prueba de espacios en la descripción por el puente",
                    },
                )
            overrides_espacios_puente = overrides_bridge(con, uuid_puente_espacios)
            revisar(
                overrides_espacios_puente.get(id_espacios_puente) == str(cuenta_607["id"]),
                "por el puente, «Parte 16» queda clasificado a mano en la cuenta de gasto",
            )
            con.commit()
        for texto in ("Parte  16", "Parte 16"):
            with abrir_cont(cont_tenant) as con:
                puente.importar_paquete_auditoria(
                    con, cont_tenant,
                    paquete_conceptos([concepto_paquete(texto)], uuid_puente_espacios, fecha="2027-10-15"),
                )
                filas_espacios_puente = conceptos_bridge(con, uuid_puente_espacios)
                overrides_espacios_actual = overrides_bridge(con, uuid_puente_espacios)
                pregunta_espacios_puente = con.execute(
                    """
                    SELECT estado, item_clave FROM preguntas_contables
                     WHERE factura_uuid = %s AND item_clave = %s
                     ORDER BY creada_en DESC LIMIT 1
                    """,
                    (uuid_puente_espacios, str(id_espacios_puente)),
                ).fetchone()
                con.commit()
            revisar(
                len(filas_espacios_puente) == 1 and int(filas_espacios_puente[0]["id"]) == id_espacios_puente,
                f"por el puente, recargar «{texto}» conserva el id del concepto",
            )
            revisar(
                overrides_espacios_actual == overrides_espacios_puente,
                f"por el puente, recargar «{texto}» conserva la clasificación manual",
            )
            revisar(
                pregunta_espacios_puente is not None and pregunta_espacios_puente["estado"] == "respondida"
                and pregunta_espacios_puente["item_clave"] == str(id_espacios_puente),
                f"por el puente, recargar «{texto}» conserva la pregunta respondida",
            )

        with abrir_cont(cont_tenant) as con:
            duplicados_puente = [concepto_paquete("Puente igual"), concepto_paquete("Puente igual"), concepto_paquete("Puente C"), concepto_paquete("Puente D")]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(duplicados_puente, uuid_puente_dup))
            filas_dup_puente = conceptos_bridge(con, uuid_puente_dup)
            ids_dup_puente = [int(f["id"]) for f in filas_dup_puente]
            clasificar_bridge(con, uuid_puente_dup, ids_dup_puente[0], cuentas_puente[0])
            clasificar_bridge(con, uuid_puente_dup, ids_dup_puente[1], cuentas_puente[1])
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(duplicados_puente, uuid_puente_dup))
            overrides_dup_puente = overrides_bridge(con, uuid_puente_dup)
            revisar([int(f["id"]) for f in conceptos_bridge(con, uuid_puente_dup)] == ids_dup_puente and overrides_dup_puente.get(ids_dup_puente[0]) == cuentas_puente[0] and overrides_dup_puente.get(ids_dup_puente[1]) == cuentas_puente[1], "por el puente, dos conceptos idénticos con clasificaciones distintas conservan ids y clasificaciones al recargar")
            con.commit()

        ids_antes_error_puente = []
        overrides_antes_error_puente = {}
        impuestos_antes_error_puente = []
        uuid_desglose_puente = "19191919-1919-1919-1919-191919191919"
        uuid_puente_viejo = "20202020-2020-2020-2020-202020202020"
        with abrir_cont(cont_tenant) as con:
            ids_antes_error_puente = conceptos_bridge(con, uuid_puente)
            overrides_antes_error_puente = overrides_bridge(con, uuid_puente)
            base_desglose = [concepto_paquete("Desglose A"), concepto_paquete("Desglose B"), concepto_paquete("Desglose C"), concepto_paquete("Desglose D")]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_desglose, uuid_desglose_puente, con_impuestos=True))
            impuestos_iniciales_puente = impuestos_bridge(con, uuid_desglose_puente)
            ids_desglose = {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_desglose_puente)}
            revisar(len(impuestos_iniciales_puente) == 4 and all(x["tipo"] == "traslado" and x["impuesto"] == "002" and x["tipo_factor"] == "Tasa" for x in impuestos_iniciales_puente), "por el puente, el paquete nuevo guarda el desglose por concepto")
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_desglose, uuid_desglose_puente, con_impuestos=True))
            revisar(impuestos_bridge(con, uuid_desglose_puente) == impuestos_iniciales_puente and {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_desglose_puente)} == ids_desglose, "por el puente, recargar el mismo paquete conserva ids y renglones de impuestos")
            reordenado_desglose = [base_desglose[3], base_desglose[1], base_desglose[0], base_desglose[2]]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(reordenado_desglose, uuid_desglose_puente, con_impuestos=True))
            revisar(impuestos_bridge(con, uuid_desglose_puente) == impuestos_iniciales_puente, "por el puente, cambiar el orden conserva los renglones de impuestos")
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_desglose, uuid_desglose_puente))
            marca_despues_viejo = con.execute(
                "SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s AND tenant_id = %s",
                (uuid_desglose_puente, cont_tenant),
            ).fetchone()["desglose_impuestos"]
            revisar(
                marca_despues_viejo is True
                and impuestos_bridge(con, uuid_desglose_puente) == impuestos_iniciales_puente
                and {f["descripcion"]: int(f["id"]) for f in conceptos_bridge(con, uuid_desglose_puente)} == ids_desglose,
                "por el puente, un paquete viejo sobre una factura con desglose conserva renglones, ids y la marca true",
            )
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos([concepto_paquete("Viejo A"), concepto_paquete("Viejo B")], uuid_puente_viejo))
            marca_vieja = con.execute("SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s", (uuid_puente_viejo,)).fetchone()["desglose_impuestos"]
            revisar(marca_vieja is False and impuestos_bridge(con, uuid_puente_viejo) == [], "por el puente, un paquete viejo sin desglose se marca sin desglose y no inventa renglones")
            impuestos_antes_error_puente = impuestos_bridge(con, uuid_desglose_puente)
            con.commit()
        estado, detalle_tras_viejo = _http("GET", url_cont + f"/api/v1/facturas/{uuid_desglose_puente}", token=tok_cont_admin)
        revisar(
            estado == 200 and (detalle_tras_viejo or {}).get("desglose_impuestos") is True
            and len((detalle_tras_viejo or {}).get("conceptos") or []) == 4
            and all(c.get("impuestos") for c in ((detalle_tras_viejo or {}).get("conceptos") or [])),
            "tras el paquete viejo el detalle sigue mostrando el desglose por concepto",
        )
        revisar(
            estado == 200
            and {"cabecera", "concepto", "diferencia", "coincide"} <= set(((detalle_tras_viejo or {}).get("retenciones") or {}).keys()),
            "tras el paquete viejo el detalle sigue mostrando la comparación de retenciones",
        )
        con_error = psycopg.connect(cont_dsn, row_factory=dict_row)
        try:
            con_error.execute("SET ROLE rol_app")
            con_error.execute("SELECT set_config('app.tenant_id', %s, true)", (str(cont_tenant),))
            fallo_error_puente = False
            try:
                with con_error.transaction():
                    roto = paquete_conceptos(
                        [concepto_paquete("Puente A\x00"), concepto_paquete("Puente B", importe="300.00"), base_puente[2], base_puente[3]],
                        uuid_puente,
                    )
                    puente.importar_paquete_auditoria(con_error, cont_tenant, roto)
            except Exception:
                fallo_error_puente = True
            revisar(fallo_error_puente, "por el puente, un error a media carga se reporta como error")
        finally:
            con_error.close()
        with abrir_cont(cont_tenant) as con:
            revisar(conceptos_bridge(con, uuid_puente) == ids_antes_error_puente and overrides_bridge(con, uuid_puente) == overrides_antes_error_puente, "por el puente, un error a media carga no pierde conceptos ni clasificaciones")
            revisar(impuestos_bridge(con, uuid_desglose_puente) == impuestos_antes_error_puente, "por el puente, un error a media carga no pierde ni duplica el desglose de impuestos")
            con.commit()

        print("Puente: paquete viejo con conceptos distintos quita la marca sin renglones")
        uuid_quita_desglose = "29292929-2929-2929-2929-292929292929"
        with abrir_cont(cont_tenant) as con:
            base_quita = [concepto_paquete("Quita A"), concepto_paquete("Quita B")]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_quita, uuid_quita_desglose, fecha="2027-03-15", con_impuestos=True))
            revisar(len(impuestos_bridge(con, uuid_quita_desglose)) == 2, "el paquete nuevo de partida guarda dos renglones de impuestos")
            variantes_quita = [
                ("descripción", [concepto_paquete("Quita A cambiada"), concepto_paquete("Quita B")]),
                ("clave", [concepto_paquete("Quita A", clave_prod_serv="81111600"), concepto_paquete("Quita B")]),
            ]
            for indice, (etiqueta, conceptos_viejos) in enumerate(variantes_quita):
                if indice > 0:
                    puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_quita, uuid_quita_desglose, fecha="2027-03-15", con_impuestos=True))
                puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(conceptos_viejos, uuid_quita_desglose, fecha="2027-03-15"))
                marca_quita = con.execute(
                    "SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s AND tenant_id = %s",
                    (uuid_quita_desglose, cont_tenant),
                ).fetchone()["desglose_impuestos"]
                revisar(
                    marca_quita is False and impuestos_bridge(con, uuid_quita_desglose) == [],
                    f"paquete viejo con {etiqueta} distinta deja la marca false y cero renglones",
                )
            regen_quita = puente.paquete_auditoria(con, cont_tenant, 2027, 3)
            factura_regen_quita = next((f for f in regen_quita.get("facturas", []) if f["uuid_cfdi"] == uuid_quita_desglose), {})
            revisar(
                factura_regen_quita.get("desglose_impuestos") is False
                and all("impuestos" not in c for c in factura_regen_quita.get("conceptos", [])),
                "el paquete regenerado no declara desglose ni impuestos por concepto",
            )
            con.commit()
        estado, detalle_quita = _http("GET", url_cont + f"/api/v1/facturas/{uuid_quita_desglose}", token=tok_cont_admin)
        revisar(
            estado == 200 and (detalle_quita or {}).get("desglose_impuestos") is False
            and all(not c.get("impuestos") for c in (detalle_quita or {}).get("conceptos", [])),
            "el detalle queda sin desglose declarado y con impuestos vacíos",
        )
        with abrir_cont(cont_tenant) as con:
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_quita, uuid_quita_desglose, fecha="2027-03-15", con_impuestos=True))
            marca_restaurada = con.execute(
                "SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s AND tenant_id = %s",
                (uuid_quita_desglose, cont_tenant),
            ).fetchone()["desglose_impuestos"]
            revisar(
                marca_restaurada is True and len(impuestos_bridge(con, uuid_quita_desglose)) == 2,
                "un paquete nuevo posterior restaura la marca true y los dos renglones",
            )
            con.commit()

        print("Puente: paquete viejo que cambia solo un concepto borra el desglose parcial")
        uuid_parcial = "31313131-3131-3131-3131-313131313131"
        with abrir_cont(cont_tenant) as con:
            base_parcial = [concepto_paquete("Parcial A"), concepto_paquete("Parcial B")]
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_parcial, uuid_parcial, fecha="2027-05-15", con_impuestos=True))
            revisar(len(impuestos_bridge(con, uuid_parcial)) == 2, "el paquete nuevo de partida guarda un renglón por cada uno de los dos conceptos")
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(
                [concepto_paquete("Parcial A cambiada"), concepto_paquete("Parcial B")],
                uuid_parcial, fecha="2027-05-15",
            ))
            marca_parcial = con.execute(
                "SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s AND tenant_id = %s",
                (uuid_parcial, cont_tenant),
            ).fetchone()["desglose_impuestos"]
            revisar(
                marca_parcial is False and impuestos_bridge(con, uuid_parcial) == [],
                "paquete viejo que cambia uno de dos conceptos deja la marca false y cero renglones",
            )
            regen_parcial = puente.paquete_auditoria(con, cont_tenant, 2027, 5)
            factura_regen_parcial = next((f for f in regen_parcial.get("facturas", []) if f["uuid_cfdi"] == uuid_parcial), {})
            revisar(
                factura_regen_parcial.get("desglose_impuestos") is False
                and all("impuestos" not in c for c in factura_regen_parcial.get("conceptos", [])),
                "el paquete regenerado tras el cambio parcial no declara desglose ni impuestos",
            )
            con.commit()
        estado, detalle_parcial = _http("GET", url_cont + f"/api/v1/facturas/{uuid_parcial}", token=tok_cont_admin)
        revisar(
            estado == 200 and (detalle_parcial or {}).get("desglose_impuestos") is False
            and all(not c.get("impuestos") for c in (detalle_parcial or {}).get("conceptos", [])),
            "el detalle por API tras el cambio parcial queda sin desglose declarado y con impuestos vacíos",
        )
        with abrir_cont(cont_tenant) as con:
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_parcial, uuid_parcial, fecha="2027-05-15", con_impuestos=True))
            marca_parcial_restaurada = con.execute(
                "SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s AND tenant_id = %s",
                (uuid_parcial, cont_tenant),
            ).fetchone()["desglose_impuestos"]
            revisar(
                marca_parcial_restaurada is True and len(impuestos_bridge(con, uuid_parcial)) == 2,
                "un paquete nuevo posterior restaura la marca true y los dos renglones tras el cambio parcial",
            )
            con.commit()

        print("Puente: línea incompleta no rechaza el paquete")
        uuid_incompleto_puente = "30303030-3030-3030-3030-303030303030"
        with abrir_cont(cont_tenant) as con:
            conceptos_incompletos = [concepto_paquete("Incompleto puente", impuestos=[
                {
                    "tipo": "traslado", "impuesto": "002", "base": "250.00",
                    "tipo_factor": "Tasa", "tasa_o_cuota": "0.160000", "importe": "40.00",
                },
                {
                    "tipo": "traslado", "impuesto": "003", "base": "250.00",
                    "tipo_factor": "Tasa", "tasa_o_cuota": "0.080000", "importe": None,
                },
            ])]
            resultado_incompleto = puente.importar_paquete_auditoria(
                con, cont_tenant,
                paquete_conceptos(conceptos_incompletos, uuid_incompleto_puente, fecha="2027-04-15", con_impuestos=True),
            )
            revisar(
                resultado_incompleto["facturas_nuevas"] == 1
                and len(conceptos_bridge(con, uuid_incompleto_puente)) == 1
                and len(impuestos_bridge(con, uuid_incompleto_puente)) == 1,
                "la línea incompleta por el puente no rechaza el paquete y guarda solo la completa",
            )
            con.commit()

        with _entorno("contabilidad", cont_dsn, str(archivos_cont)):
            cont_otra = api_cli.crear_empresa("Otra Puente", "OTR200101AB1")
        with abrir_cont(cont_otra) as con_otra:
            cuenta_otra = con_otra.execute(
                "INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo) VALUES (%s, '601-001', 'Gasto otra', 'gasto') RETURNING id",
                (str(cont_otra),),
            ).fetchone()["id"]
            paquete_otra = paquete_conceptos(base_puente, uuid_puente_otra, empresa_rfc="OTR200101AB1", con_impuestos=True)
            puente.importar_paquete_auditoria(con_otra, cont_otra, paquete_otra)
            filas_otra_puente = conceptos_bridge(con_otra, uuid_puente_otra)
            ids_otra_puente = [int(f["id"]) for f in filas_otra_puente]
            clasificar_bridge(con_otra, uuid_puente_otra, ids_otra_puente[0], cuenta_otra)
            overrides_otra_puente = overrides_bridge(con_otra, uuid_puente_otra)
            impuestos_otra_puente = impuestos_bridge(con_otra, uuid_puente_otra)
            con_otra.commit()
        with abrir_cont(cont_tenant) as con:
            puente.importar_paquete_auditoria(con, cont_tenant, paquete_conceptos(base_puente, uuid_puente))
            revisar(len(impuestos_bridge(con, uuid_desglose_puente)) == 4, "por el puente, el desglose de una empresa sigue completo tras otra importación")
            con.commit()
        with abrir_cont(cont_otra) as con_otra:
            revisar([int(f["id"]) for f in conceptos_bridge(con_otra, uuid_puente_otra)] == ids_otra_puente and overrides_bridge(con_otra, uuid_puente_otra) == overrides_otra_puente, "por el puente, importar en una empresa no cambia conceptos ni clasificaciones de otra")
            revisar(len(impuestos_bridge(con_otra, uuid_puente_otra)) == 4 and len(impuestos_otra_puente) == 4, "por el puente, importar en una empresa no cambia el desglose de impuestos de otra")
            con_otra.commit()
        _sql(cont_dsn, "DELETE FROM tenants WHERE rfc = %s", ("OTR200101AB1",))

        estado, _ = _http("POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/preparar", token=tok_cont_admin)
        revisar(estado == 200, "Contabilidad puede volver a preparar el periodo manualmente")

        print("Clave revocada y reemitida")
        estado, _ = _http("DELETE", url_aud + f"/api/v1/puente/claves/{clave_aud['id']}", token=tok_aud_admin)
        revisar(estado == 200, "Auditoría revoca la clave de enlace")
        estado, error = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 400 and "rechazó" in str((error or {}).get("detail", "")).lower(), "una clave revocada hace que Contabilidad reciba un rechazo claro")
        estado, clave_aud2 = _http("POST", url_aud + "/api/v1/puente/claves", token=tok_aud_admin, cuerpo={"etiqueta": "Contabilidad 2"})
        estado, _ = _http(
            "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
            cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": clave_aud2["token"]},
        )
        estado, sync_ok = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 200 and (sync_ok or {}).get("resultado", {}).get("facturas_actualizadas") == 2, "con la clave nueva la sincronización vuelve a funcionar")

        print("Puente Contabilidad -> Auditoría")
        estado, clave_cont = _http("POST", url_cont + "/api/v1/puente/claves", token=tok_cont_admin, cuerpo={"etiqueta": "Auditoría"})
        revisar(estado == 201, "Contabilidad emite su token de enlace para Auditoría")
        estado, paquete_cont = _http("GET", url_cont + f"/api/v1/puente/datos/contabilidad?anio=2026&mes=11", token=clave_cont["token"])
        revisar(estado == 200 and paquete_cont.get("servicio") == "contabilidad" and len(paquete_cont.get("facturas", [])) == 3, "el paquete de Contabilidad trae la base por factura de las 3 facturas del mes")
        revisar("resumen" in paquete_cont and "alertas" in paquete_cont["resumen"] and "pendientes" in paquete_cont["resumen"], "el paquete de Contabilidad incluye resumen de alertas y pendientes")
        revisar(paquete_cont.get("incompleto") is True and paquete_cont.get("completo") is False and paquete_cont.get("exportable") is False and paquete_cont.get("pendientes", 0) >= 1, "el paquete de un mes con pendientes viaja 200 con marca explícita de incompleto y pendientes")
        estado, _ = _http(
            "PUT", url_aud + "/api/v1/puente/conexiones", token=tok_aud_admin,
            cuerpo={"servicio_remoto": "contabilidad", "url": "http://127.0.0.1:9", "token": clave_cont["token"]},
        )
        revisar(estado == 200, "Auditoría guarda la conexión con Contabilidad")
        estado, error_red = _http("POST", url_aud + "/api/v1/puente/sincronizar", token=tok_aud_admin, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 400 and "No se pudo conectar" in str((error_red or {}).get("detail", "")), "si el servicio de Contabilidad está apagado, Auditoría lo explica sin tronar")
        estado, _ = _http(
            "PUT", url_aud + "/api/v1/puente/conexiones", token=tok_aud_admin,
            cuerpo={"servicio_remoto": "contabilidad", "url": url_cont, "token": clave_cont["token"]},
        )
        estado, sync_cont = _http("POST", url_aud + "/api/v1/puente/sincronizar", token=tok_aud_admin, cuerpo={"anio": 2026, "mes": 11})
        resultado_cont = (sync_cont or {}).get("resultado", {})
        revisar(estado == 200 and resultado_cont.get("facturas") == 3, "Auditoría sincroniza y recibe la base contable de las 3 facturas del mes")
        revisar(resultado_cont.get("incompleto") is True and resultado_cont.get("completo") is False and resultado_cont.get("marca_paquete_presente") is True, "la sincronización de un paquete incompleto conserva la marca y los pendientes")
        with psycopg.connect(aud_dsn) as con:
            filas_puente = con.execute("SELECT factura_uuid, base_centavos, paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE tenant_id = %s ORDER BY factura_uuid", (aud_tenant,)).fetchall()
        base_por_uuid = {str(f[0]): int(f[1]) for f in filas_puente}
        revisar(base_por_uuid.get(UUID_01) == 100000 and base_por_uuid.get(UUID_06) == -100000, "la base con signo de la nota de crédito (06) llega negativa y la de la factura 01 positiva, al centavo")
        revisar(all(f[2] is False for f in filas_puente), "las filas del paquete incompleto quedan marcadas como no completas")

        estado, exp01 = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho = next((h for h in (exp01 or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho.get("veredicto") == "consistente" and "servicio de Contabilidad" in hecho.get("motivo", "") and ("pendientes de clasificar" in hecho.get("motivo", "").lower() or "sin-clasificar" in hecho.get("motivo", "").lower()) and "no se confirma" in hecho.get("motivo", ""), "con base igual pero mes incompleto, el hecho contabilidad queda consistente con motivo claro y no confirmado")
        revisar(any(e.get("origen") == "puente_contabilidad" and e.get("mes_completo") is False for e in hecho.get("evidencia", [])), "la evidencia del hecho contabilidad dice que viene del puente y que el mes está incompleto")
        estado, exp06 = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_06}", token=tok_aud_admin)
        hecho06 = next((h for h in (exp06 or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho06.get("veredicto") == "consistente", "la nota de crédito con base negativa tampoco confirma mientras el mes tiene pendientes")

        _sql(aud_dsn, "UPDATE puente_contabilidad SET base_centavos = base_centavos + 100 WHERE tenant_id = %s AND factura_uuid = %s", (aud_tenant, UUID_01))
        estado, exp01_mal = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_mal = next((h for h in (exp01_mal or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_mal.get("veredicto") == "contradicho" and hecho_mal.get("causante") == "sistema" and "diferencia 1.00" in hecho_mal.get("motivo", ""), "si la contabilidad registra un peso distinto, la verdad lo marca contradicción del sistema con la diferencia")
        revisar((exp01_mal or {}).get("veredicto") == "con_contradicciones", "el expediente completo queda con contradicciones aun con el mes incompleto")

        print("Mes completo: transición de incompleto a confirmado")
        for patron in ("Licencia", "Bonificacion"):
            estado_regla, _ = _http(
                "POST", url_cont + "/api/v1/contabilidad/reglas", token=tok_cont_admin,
                cuerpo={"ambito": "recibida", "tipo": "descripcion", "patron": patron, "cuenta_id": cuenta_607["id"], "prioridad": 100, "nota": "Completa la prueba del puente"},
            )
            revisar(estado_regla in (200, 201), f"Contabilidad crea una regla para completar el mes: {patron}")
        estado, prep_completo = _http("POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/preparar", token=tok_cont_admin)
        revisar(estado == 200 and (prep_completo or {}).get("pendientes") == 0, "Contabilidad completa la clasificación del mes: quedan 0 pendientes")
        estado, paquete_completo = _http("GET", url_cont + "/api/v1/puente/datos/contabilidad?anio=2026&mes=11", token=clave_cont["token"])
        revisar(estado == 200 and paquete_completo.get("completo") is True and paquete_completo.get("incompleto") is False and paquete_completo.get("exportable") is True and paquete_completo.get("pendientes") == 0, "el paquete del mes completo lleva marca explícita completa y 0 pendientes")

        paquete_viejo = {k: v for k, v in paquete_completo.items() if k not in {"completo", "incompleto", "exportable", "pendientes", "motivo_incompleto"}}
        paquete_viejo["resumen"] = {k: v for k, v in (paquete_completo.get("resumen") or {}).items() if k not in {"completo", "incompleto", "sin_clasificar"}}
        with psycopg.connect(aud_dsn, row_factory=dict_row) as con_aud:
            con_aud.execute("SET ROLE rol_app")
            con_aud.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
            resultado_viejo = puente.importar_paquete_contabilidad(con_aud, aud_tenant, paquete_viejo)
            con_aud.commit()
        revisar(resultado_viejo.get("incompleto") is True and resultado_viejo.get("completo") is False and resultado_viejo.get("marca_paquete_presente") is False and "marca" in resultado_viejo.get("motivo_estado", ""), "un paquete de la versión anterior sin marca se importa como incompleto, no se asume completo")
        estado, exp01_viejo = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_viejo = next((h for h in (exp01_viejo or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_viejo.get("veredicto") == "consistente" and "marca" in hecho_viejo.get("motivo", "") and "sin clasificar" not in hecho_viejo.get("motivo", ""), "la verdad no confirma un paquete sin marca aunque no tenga pendientes")
        revisar(any(e.get("paquete_sin_marca") is True for e in hecho_viejo.get("evidencia", [])), "la evidencia identifica el paquete sin marca de versión anterior")

        print("Base distinta con el mes completo y vuelta a confirmar")
        estado, sync_cont2 = _http("POST", url_aud + "/api/v1/puente/sincronizar", token=tok_aud_admin, cuerpo={"anio": 2026, "mes": 11})
        estado, exp01_ok = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_ok = next((h for h in (exp01_ok or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_ok.get("veredicto") == "confirmado" and (exp01_ok or {}).get("veredicto") != "con_contradicciones" and "servicio de Contabilidad" in hecho_ok.get("motivo", ""), "al sincronizar el mes ya completo con la misma base, el hecho contabilidad pasa a confirmado y la contradicción desaparece")
        _sql(aud_dsn, "UPDATE puente_contabilidad SET base_centavos = base_centavos + 100 WHERE tenant_id = %s AND factura_uuid = %s", (aud_tenant, UUID_01))
        estado, exp01_mal_completo = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_mal_completo = next((h for h in (exp01_mal_completo or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_mal_completo.get("veredicto") == "contradicho" and "diferencia 1.00" in hecho_mal_completo.get("motivo", ""), "con el mes completo, una base distinta sigue siendo contradicho")
        estado, sync_cont3 = _http("POST", url_aud + "/api/v1/puente/sincronizar", token=tok_aud_admin, cuerpo={"anio": 2026, "mes": 11})
        estado, exp01_final = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_final = next((h for h in (exp01_final or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_final.get("veredicto") == "confirmado", "al volver a sincronizar el mes completo corregido, el hecho vuelve a confirmado")

        print("Marca 040: mes vacío, contradictorios, cambio de mes, aislamiento y compatibilidad")
        from types import SimpleNamespace
        import verdad

        def abrir_aud(tenant_id, row_factory=dict_row):
            con = psycopg.connect(aud_dsn, row_factory=row_factory)
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            return con

        def paquete_marca(anio: int, mes: int, facturas: list, *, empresa_rfc: str = RFC, completo=None, incompleto=None, pendientes=None, resumen_pendientes: int = 0) -> dict:
            paquete = {
                "servicio": "contabilidad", "version": 1,
                "empresa": {"rfc": empresa_rfc, "nombre": "Prueba de marca"},
                "periodo": {"anio": anio, "mes": mes, "desde": f"{anio}-{mes:02d}-01", "hasta": f"{anio}-{mes:02d}-28"},
                "generado_en": "2027-01-15T10:00:00+00:00",
                "facturas": facturas,
                "resumen": {"pendientes": resumen_pendientes},
            }
            if completo is not None:
                paquete["completo"] = completo
            if incompleto is not None:
                paquete["incompleto"] = incompleto
            if pendientes is not None:
                paquete["pendientes"] = pendientes
            return paquete

        def factura_marca(uuid_cfdi: str, sin_clasificar: int = 0) -> dict:
            return {
                "factura_uuid": uuid_cfdi, "base_centavos": 100000, "lineas": 1,
                "cuentas": ["607-001"], "sin_clasificar": sin_clasificar,
            }

        def hecho_marca(con, uuid_cfdi: str, anio: int, mes: int):
            return verdad._hecho_contabilidad_puente(
                con, uuid_cfdi, "I",
                SimpleNamespace(sub_total=Decimal("1000.00"), descuento=Decimal("0.00")),
                [{"fuente": "xml_original"}], anio, mes,
            )

        with abrir_aud(aud_tenant) as con:
            resultado_vacio = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 7, [], completo=True, pendientes=0, resumen_pendientes=0))
            marca_vacia = con.execute(
                "SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 7"
            ).fetchone()
            filas_vacias = con.execute(
                "SELECT count(*) AS n FROM puente_contabilidad WHERE periodo_anio = 2027 AND periodo_mes = 7"
            ).fetchone()["n"]
            hecho_vacio = hecho_marca(con, "77777777-7777-7777-7777-777777777777", 2027, 7)
            con.commit()
        revisar(resultado_vacio["facturas"] == 0 and filas_vacias == 0 and marca_vacia is not None and marca_vacia["paquete_completo"] is True and marca_vacia["paquete_pendientes"] == 0, "un paquete vacío completo guarda la marca del mes aunque no haya filas de factura")
        revisar(hecho_vacio is not None and hecho_vacio["veredicto"] == "contradicho" and "Sin pólizas" in hecho_vacio["valor_afirmado"], "un mes sincronizado vacío no vuelve al cruce local: una factura del XML sin pólizas es contradicción")

        with abrir_aud(aud_tenant) as con:
            resultado_vacio_viejo = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 7, [], resumen_pendientes=0))
            marca_vacia_vieja = con.execute(
                "SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 7"
            ).fetchone()
            hecho_vacio_viejo = hecho_marca(con, "77777777-7777-7777-7777-777777777777", 2027, 7)
            hecho_no_sincronizado = hecho_marca(con, "77777777-7777-7777-7777-777777777777", 2027, 8)
            con.commit()
        revisar(resultado_vacio_viejo.get("marca_paquete_presente") is False and marca_vacia_vieja is not None and marca_vacia_vieja["paquete_completo"] is None, "un paquete vacío de la versión anterior deja la marca del periodo en NULL")
        revisar(hecho_vacio_viejo is not None and hecho_vacio_viejo["veredicto"] == "contradicho" and hecho_no_sincronizado is None, "sin marca el periodo sigue sincronizado como legado; un mes sin filas ni marca vuelve al cruce local")

        uuid_contradictorio = "77777777-7777-7777-7777-777777777705"
        with abrir_aud(aud_tenant) as con:
            puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 5, [factura_marca(uuid_contradictorio)], completo=True, pendientes=2, resumen_pendientes=2))
            fila_c1 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_contradictorio,)).fetchone()
            marca_c1 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 5").fetchone()
            r_negativo = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 5, [factura_marca(uuid_contradictorio)], completo=True, pendientes=-1, resumen_pendientes=0))
            fila_c2 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_contradictorio,)).fetchone()
            marca_c2 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 5").fetchone()
            r_resumen = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 5, [factura_marca(uuid_contradictorio)], completo=True, pendientes=0, resumen_pendientes=1))
            fila_c3 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_contradictorio,)).fetchone()
            marca_c3 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 5").fetchone()
            r_booleano = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 5, [factura_marca(uuid_contradictorio)], completo=True, pendientes=True, resumen_pendientes=0))
            fila_c4 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_contradictorio,)).fetchone()
            marca_c4 = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 5").fetchone()
            hecho_booleano = hecho_marca(con, uuid_contradictorio, 2027, 5)
            con.commit()
        revisar(fila_c1["paquete_completo"] is False and fila_c1["paquete_pendientes"] == 2 and marca_c1["paquete_completo"] is False and marca_c1["paquete_pendientes"] == 2, "completo con pendientes mayores que cero se guarda como incompleto en fila y periodo")
        revisar(r_negativo["completo"] is False and r_negativo["incompleto"] is True and fila_c2["paquete_completo"] is False and marca_c2["paquete_completo"] is False, "pendientes negativos no se guardan como completo")
        revisar(r_resumen["completo"] is False and r_resumen["incompleto"] is True and fila_c3["paquete_completo"] is False and fila_c3["paquete_pendientes"] == 1 and marca_c3["paquete_pendientes"] == 1, "un resumen con pendientes contradice completo y se guarda como incompleto")
        revisar(r_booleano["completo"] is False and r_booleano["incompleto"] is True and fila_c4["paquete_completo"] is False and marca_c4["paquete_completo"] is False, "un booleano en pendientes no se toma como conteo válido ni deja el paquete completo")
        revisar(hecho_booleano is not None and hecho_booleano["veredicto"] == "consistente" and "no se confirma" in hecho_booleano["motivo"], "un paquete con pendientes booleano deja el hecho contabilidad consistente, no confirmado")

        uuid_viejo_despues = "77777777-7777-7777-7777-777777777704"
        with abrir_aud(aud_tenant) as con:
            puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 4, [factura_marca(uuid_viejo_despues)], completo=True, pendientes=0, resumen_pendientes=0))
            fila_nueva = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_viejo_despues,)).fetchone()
            r_viejo_despues = puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 4, [factura_marca(uuid_viejo_despues)], resumen_pendientes=0))
            fila_vieja = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_viejo_despues,)).fetchone()
            marca_vieja = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 4").fetchone()
            con.commit()
        revisar(fila_nueva["paquete_completo"] is True and r_viejo_despues.get("marca_paquete_presente") is False and fila_vieja["paquete_completo"] is None and marca_vieja["paquete_completo"] is None, "un paquete viejo después de uno nuevo actualiza las dos columnas y la marca del periodo a NULL")

        uuid_mueve = "77777777-7777-7777-7777-777777777703"
        with abrir_aud(aud_tenant) as con:
            puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 3, [factura_marca(uuid_mueve)], completo=True, pendientes=0, resumen_pendientes=0))
            puente.importar_paquete_contabilidad(con, aud_tenant, paquete_marca(2027, 2, [factura_marca(uuid_mueve, sin_clasificar=1)], incompleto=True, pendientes=1, resumen_pendientes=1))
            filas_mueve = con.execute("SELECT periodo_anio, periodo_mes, paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s", (uuid_mueve,)).fetchall()
            marca_mueve = con.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 2").fetchone()
            con.commit()
        revisar(len(filas_mueve) == 1 and filas_mueve[0]["periodo_anio"] == 2027 and filas_mueve[0]["periodo_mes"] == 2 and filas_mueve[0]["paquete_completo"] is False and filas_mueve[0]["paquete_pendientes"] == 1 and marca_mueve["paquete_completo"] is False, "una factura que cambia de mes actualiza periodo, marca y pendientes sin duplicar fila")

        with _entorno("auditoria", aud_dsn, str(archivos_aud)):
            aud_otra = api_cli.crear_empresa("Otra Auditoría", "OTA200101AB1")
        with abrir_aud(aud_otra) as con_otra:
            puente.importar_paquete_contabilidad(con_otra, aud_otra, paquete_marca(2027, 7, [], empresa_rfc="OTA200101AB1", completo=True, pendientes=0, resumen_pendientes=0))
            marca_otra = con_otra.execute("SELECT paquete_completo, paquete_pendientes FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 7").fetchone()
            marca_ajena = con_otra.execute("SELECT paquete_completo FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 3").fetchone()
            con_otra.commit()
        with abrir_aud(aud_tenant) as con:
            marca_propia = con.execute("SELECT paquete_completo FROM puente_contabilidad_periodos WHERE periodo_anio = 2027 AND periodo_mes = 7").fetchone()
            con.commit()
        revisar(marca_otra is not None and marca_otra["paquete_completo"] is True and marca_ajena is None and marca_propia is not None and marca_propia["paquete_completo"] is None, "la marca del periodo está aislada por empresa y cada empresa ve solo la suya")

        uuid_compat = "77777777-7777-7777-7777-777777777709"
        with abrir_aud(aud_tenant) as con:
            con.execute(
                """
                INSERT INTO puente_contabilidad
                    (tenant_id, factura_uuid, periodo_anio, periodo_mes, base_centavos,
                     lineas, cuentas, sin_clasificar, origen)
                VALUES (%s, %s, 2027, 9, 50000, 1, %s, 0, 'contabilidad')
                """,
                (str(aud_tenant), uuid_compat, ["607-001"]),
            )
            fila_compat = con.execute(
                "SELECT base_centavos, paquete_completo, paquete_pendientes FROM puente_contabilidad WHERE factura_uuid = %s",
                (uuid_compat,),
            ).fetchone()
            con.commit()
        revisar(fila_compat is not None and fila_compat["base_centavos"] == 50000 and fila_compat["paquete_completo"] is None and fila_compat["paquete_pendientes"] is None, "un INSERT con las columnas anteriores sigue funcionando después de la 040 y deja la marca en NULL")

        estado, estado_puente = _http("GET", url_aud + "/api/v1/puente/estado", token=tok_aud_admin)
        conexiones = (estado_puente or {}).get("conexiones", [])
        revisar(estado == 200 and len(conexiones) == 1 and conexiones[0].get("servicio_remoto") == "contabilidad" and conexiones[0].get("sincronizado_en") is not None and conexiones[0].get("ultimo_resultado"), "el estado del puente conserva la fecha y el resultado de la última sincronización")
        revisar(all("token" not in c for c in conexiones), "la conexión nunca devuelve el token guardado")

        print("IVA en Contabilidad: ruta de servicio, igual al Libro, frescura y fallback")
        revisar(
            "/api/v1/puente/iva/libro" in rutas_aud
            and "/api/v1/contabilidad/iva/libro" in rutas_cont
            and "/api/v1/iva/libro" not in rutas_cont,
            "Auditoría expone la ruta de servicio del Libro y Contabilidad su endpoint de lectura, sin publicar /api/v1/iva",
        )
        estado, _ = _http("GET", url_aud + "/api/v1/puente/iva/libro?anio=2026&mes=11")
        revisar(estado == 401, "la ruta de servicio del Libro exige token de enlace")
        estado, _ = _http("GET", url_aud + "/api/v1/puente/iva/libro?anio=2026&mes=11", token=token_aud)
        revisar(estado == 401, "un token de enlace revocado no sirve para pedir el Libro")
        estado, _ = _http("GET", url_aud + "/api/v1/puente/iva/libro?anio=2026&mes=11", token=clave_cont["token"])
        revisar(estado == 401, "un token emitido por Contabilidad no sirve en la ruta de servicio de Auditoría")
        estado, _ = _http("GET", url_aud + "/api/v1/iva/libro?anio=2026&mes=11", token=clave_aud2["token"])
        revisar(estado == 401, "el token de enlace no abre la ruta de usuario /api/v1/iva/libro")
        estado, puente_libro = _http("GET", url_aud + "/api/v1/puente/iva/libro?anio=2026&mes=11", token=clave_aud2["token"])
        revisar(
            estado == 200 and (puente_libro or {}).get("servicio") == "auditoria"
            and (puente_libro or {}).get("libro", {}).get("periodo", {}).get("mes") == 11
            and (puente_libro or {}).get("procedencia", {}).get("hash_entradas") == (puente_libro or {}).get("libro", {}).get("procedencia", {}).get("hash_entradas"),
            "la ruta de servicio devuelve el Libro íntegro con su procedencia y huella",
        )

        def libro_auditoria() -> dict:
            estado_l, datos_l = _http("GET", url_aud + "/api/v1/iva/libro?anio=2026&mes=11", token=tok_aud_admin)
            if estado_l != 200:
                raise RuntimeError(f"Libro de Auditoría falló: {estado_l} {datos_l}")
            return datos_l

        def libro_contabilidad() -> tuple[int, dict]:
            return _http("GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_cont_admin)

        def sin_meta(libro: dict) -> dict:
            return {k: v for k, v in libro.items() if k not in ("procedencia", "contexto_contable")}

        libro_aud_base = libro_auditoria()
        estado_cont_base, libro_cont_base = libro_contabilidad()
        revisar(estado_cont_base == 200 and sin_meta(libro_cont_base) == sin_meta(libro_aud_base), "el Libro de Contabilidad coincide con el de Auditoría por grupos, totales y filas")
        revisar(
            libro_cont_base.get("procedencia", {}).get("estado_datos") == "al_dia"
            and libro_cont_base.get("procedencia", {}).get("hash_comparado") is True
            and libro_cont_base.get("procedencia", {}).get("hash_entradas") == libro_aud_base.get("procedencia", {}).get("hash_entradas"),
            "la respuesta viva de Contabilidad compara la huella con Auditoría y queda al día",
        )
        decisiones = {d.get("clave") for d in libro_cont_base.get("contexto_contable", {}).get("decisiones_pendientes", [])}
        revisar(
            {"retenciones", "notas_credito", "ppd_fecha_pago", "moneda_extranjera", "mes_incompleto", "antiguedad_libro"} <= decisiones,
            "el Libro de Contabilidad muestra las decisiones pendientes sin cambiar sus cifras",
        )

        # Auditoría sin responder: copia local atrasada y, si no hay copia, error 503.
        token_contado = clave_aud2["token"]
        try:
            estado_conex, _ = _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": "http://127.0.0.1:9", "token": token_contado},
            )
            revisar(estado_conex == 200, "se apunta temporalmente la conexión de Contabilidad a un Auditoría apagado")
            estado_caido, libro_caido = _http("GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_cont_admin)
            revisar(
                estado_caido == 200 and sin_meta(libro_caido) == sin_meta(libro_cont_base)
                and libro_caido.get("procedencia", {}).get("estado_datos") == "atrasado"
                and libro_caido.get("procedencia", {}).get("hash_comparado") is False
                and libro_caido.get("procedencia", {}).get("servido_desde") == "copia_local"
                and ".." not in (libro_caido.get("procedencia", {}).get("aviso") or ""),
                "sin Auditoría, Contabilidad sirve la copia local marcada atrasada, sin hash comparado y con aviso sin doble punto",
            )
            estado_sin_copia, _ = _http("GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=12", token=tok_cont_admin)
            revisar(estado_sin_copia == 503, "sin Auditoría y sin copia local, el Libro de Contabilidad responde 503 y no inventa cifras")
        finally:
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": token_contado},
            )
        estado_re, libro_re = libro_contabilidad()
        revisar(
            estado_re == 200 and libro_re.get("procedencia", {}).get("estado_datos") == "al_dia"
            and libro_re.get("procedencia", {}).get("hash_comparado") is True,
            "al volver Auditoría, el Libro de Contabilidad se actualiza y vuelve a marcar al día",
        )

        print("IVA en Contabilidad: grupos, no acreditable y PPD con y sin REP")
        import uuid as uuid_mod
        from decimal import Decimal as Dec

        def insertar_factura_auditoria(uuid_cfdi: str, conceptos: list[dict], *, metodo_pago: str = "PUE", fecha: str = "2026-11-25") -> None:
            subtotal = sum((Dec(str(c["importe"])) for c in conceptos), Dec("0"))
            iva_total = sum(
                (
                    Dec("0") if (c.get("iva_exento") or c.get("objeto_imp") == "01")
                    else (Dec(str(c["importe"])) * Dec(str(c["tasa_iva"]))).quantize(Dec("0.01"))
                    for c in conceptos
                ),
                Dec("0"),
            )
            factura_id = str(uuid_mod.uuid4())
            with psycopg.connect(aud_dsn) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
                con.execute(
                    """
                    INSERT INTO facturas (
                        id, tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
                        fecha, moneda, tipo_cambio, metodo_pago, forma_pago, subtotal, descuento,
                        total, iva_trasladado, estatus_sat
                    ) VALUES (%s, %s, %s, 'I', 'NDI150203K21', 'NUBE DIGITAL SA DE CV', %s,
                              %s, 'MXN', 1, %s, '03', %s, 0, %s, %s, 'vigente')
                    """,
                    (
                        factura_id, str(aud_tenant), uuid_cfdi, RFC, fecha, metodo_pago,
                        subtotal, subtotal + iva_total, iva_total,
                    ),
                )
                for concepto in conceptos:
                    con.execute(
                        """
                        INSERT INTO conceptos (
                            tenant_id, factura_id, clave_prod_serv, clave_unidad, objeto_imp,
                            descripcion, cantidad, valor_unitario, descuento, tasa_iva,
                            iva_exento, tasa_ieps, importe
                        ) VALUES (%s, %s, '81111500', 'E48', %s, %s, 1, %s, 0, %s, %s, 0, %s)
                        """,
                        (
                            str(aud_tenant), factura_id, concepto.get("objeto_imp", "02"),
                            concepto["descripcion"], concepto["importe"], concepto["tasa_iva"],
                            bool(concepto.get("iva_exento", False)), concepto["importe"],
                        ),
                    )

        def pagar_pue_auditoria(uuid_cfdi: str, importe: str, fecha: str = "2026-11-25") -> None:
            with psycopg.connect(aud_dsn) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
                factura = con.execute(
                    "SELECT id, fecha, total FROM facturas WHERE uuid_cfdi = %s", (uuid_cfdi,)
                ).fetchone()
                cuenta_id, extracto_id, mov_id = str(uuid_mod.uuid4()), str(uuid_mod.uuid4()), str(uuid_mod.uuid4())
                con.execute(
                    "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', '0001')",
                    (cuenta_id, str(aud_tenant)),
                )
                con.execute(
                    "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
                    "VALUES (%s, %s, %s, 'pago.csv', %s, %s, %s)",
                    (extracto_id, str(aud_tenant), cuenta_id, uuid_mod.uuid4().hex + uuid_mod.uuid4().hex,
                     factura[0] and fecha, fecha),
                )
                con.execute(
                    "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, descripcion, referencia, huella) "
                    "VALUES (%s, %s, %s, %s, %s, 'cargo', %s, 'MXN', 'PAGO PUE', 'REF', %s)",
                    (mov_id, str(aud_tenant), cuenta_id, extracto_id, fecha, importe,
                     uuid_mod.uuid4().hex + uuid_mod.uuid4().hex),
                )
                con.execute(
                    "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia) "
                    "VALUES (%s, %s, 'factura', %s, 'manual', %s, 0)",
                    (str(aud_tenant), mov_id, str(factura[0]), importe),
                )
                con.commit()

        uuid_grupos = "44444444-4444-4444-4444-444444444401"
        uuid_no_acreditable = "44444444-4444-4444-4444-444444444402"
        uuid_ppd = "44444444-4444-4444-4444-444444444403"
        uuid_rep_prueba = "44444444-4444-4444-4444-444444444404"

        insertar_factura_auditoria(
            uuid_grupos,
            [
                {"descripcion": "Grupo 16%", "importe": "1000.00", "tasa_iva": "0.16"},
                {"descripcion": "Grupo 8%", "importe": "1000.00", "tasa_iva": "0.08"},
                {"descripcion": "Grupo 0%", "importe": "1000.00", "tasa_iva": "0"},
                {"descripcion": "Grupo exento", "importe": "1000.00", "tasa_iva": "0", "iva_exento": True},
                {"descripcion": "Grupo no objeto", "importe": "1000.00", "tasa_iva": "0.16", "objeto_imp": "01"},
                {"descripcion": "Grupo objeto 03", "importe": "1000.00", "tasa_iva": "0", "iva_exento": True, "objeto_imp": "03"},
                {"descripcion": "Grupo objeto 04", "importe": "1000.00", "tasa_iva": "0", "iva_exento": True, "objeto_imp": "04"},
            ],
            fecha="2026-11-25",
        )
        pagar_pue_auditoria(uuid_grupos, "7240.00", fecha="2026-11-25")
        insertar_factura_auditoria(
            uuid_no_acreditable,
            [{"descripcion": "Gasto no acreditable", "importe": "1000.00", "tasa_iva": "0.16"}],
            fecha="2026-11-25",
        )
        estado_trat, _ = _http(
            "PUT", url_aud + f"/api/v1/iva/facturas/{uuid_no_acreditable}/tratamiento",
            token=tok_aud_fiscal,
            cuerpo={"tratamiento": "no_acreditable", "motivo": "Gasto de prueba sin requisito fiscal"},
        )
        revisar(estado_trat == 200, "Auditoría marca la factura sintética como no acreditable")
        libro_aud_grupos = libro_auditoria()
        estado_cont_grupos, libro_cont_grupos = libro_contabilidad()
        grupos_acc = libro_cont_grupos.get("acreditable", {}).get("por_tasa", {})
        revisar(
            estado_cont_grupos == 200 and sin_meta(libro_cont_grupos) == sin_meta(libro_aud_grupos)
            and all(g in grupos_acc for g in ("16%", "8%", "0%", "exento", "no_objeto", "objeto_imp_03", "objeto_imp_04"))
            and all(grupos_acc[g]["base"] == "1000.00" and grupos_acc[g]["iva"] == "0.00" for g in ("0%", "exento", "no_objeto", "objeto_imp_03", "objeto_imp_04"))
            and libro_cont_grupos.get("no_acreditable", {}).get("total_iva") == "160.00"
            and any(f.get("factura_uuid") == uuid_no_acreditable for f in libro_cont_grupos.get("no_acreditable", {}).get("filas", [])),
            "Contabilidad muestra igual que Auditoría 16, 8, 0, exento, no objeto, objeto 03, objeto 04 y no acreditable separados",
        )

        insercion_ppd_ok = True
        with psycopg.connect(aud_dsn) as con:
            try:
                insertar_factura_auditoria(
                    uuid_ppd,
                    [{"descripcion": "Servicio PPD", "importe": "1000.00", "tasa_iva": "0.16"}],
                    metodo_pago="PPD", fecha="2026-11-10",
                )
            except Exception:
                insercion_ppd_ok = False
                raise
        revisar(insercion_ppd_ok, "se inserta una factura PPD sintética para probar con y sin REP")
        libro_aud_sin_rep = libro_auditoria()
        estado_sin_rep, libro_cont_sin_rep = libro_contabilidad()
        pendiente_sin_rep = next((p for p in libro_cont_sin_rep.get("pendiente_ppd", []) if p.get("factura_uuid") == uuid_ppd), None)
        revisar(
            estado_sin_rep == 200 and sin_meta(libro_cont_sin_rep) == sin_meta(libro_aud_sin_rep)
            and pendiente_sin_rep is not None and pendiente_sin_rep.get("iva_pendiente") == "160.00"
            and all(f.get("factura_uuid") != uuid_ppd for f in libro_cont_sin_rep.get("acreditable", {}).get("filas", [])),
            "una PPD sin REP queda pendiente por 160.00 y Contabilidad la muestra igual que Auditoría",
        )
        with psycopg.connect(aud_dsn) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
            complemento_id = str(uuid_mod.uuid4())
            con.execute(
                """
                INSERT INTO complementos_pago (
                    id, tenant_id, uuid_rep, rfc_emisor, rfc_receptor, fecha_pago,
                    forma_pago, moneda, tipo_cambio, monto_total
                ) VALUES (%s, %s, %s, 'NDI150203K21', %s, '2026-11-26', '03', 'MXN', 1, 1160.00)
                """,
                (complemento_id, str(aud_tenant), uuid_rep_prueba, RFC),
            )
            con.execute(
                """
                INSERT INTO doctos_pago (
                    tenant_id, complemento_id, uuid_factura, moneda_dr, equivalencia,
                    num_parcialidad, imp_pagado, saldo_anterior, saldo_insoluto
                ) VALUES (%s, %s, %s, 'MXN', 1, 1, 1160.00, 1160.00, 0.00)
                """,
                (str(aud_tenant), complemento_id, uuid_ppd),
            )
        libro_aud_con_rep = libro_auditoria()
        estado_con_rep, libro_cont_con_rep = libro_contabilidad()
        pago_ppd_cont = next(
            (f for f in libro_cont_con_rep.get("acreditable", {}).get("filas", [])
             if f.get("factura_uuid") == uuid_ppd and f.get("origen") == "pago_ppd"),
            None,
        )
        revisar(
            estado_con_rep == 200 and sin_meta(libro_cont_con_rep) == sin_meta(libro_aud_con_rep)
            and pago_ppd_cont is not None and pago_ppd_cont.get("iva") == "160.00"
            and all(p.get("factura_uuid") != uuid_ppd for p in libro_cont_con_rep.get("pendiente_ppd", [])),
            "con el REP vigente, la PPD se acredita por 160.00 en Contabilidad igual que en Auditoría",
        )
        aviso_rep_aud = next(
            (
                a for a in libro_aud_con_rep.get("avisos", [])
                if a.get("tipo") == "rep_estatus_sin_consultar" and a.get("uuid_rep") == uuid_rep_prueba
            ),
            None,
        )
        aviso_rep_cont = next(
            (
                a for a in libro_cont_con_rep.get("avisos", [])
                if a.get("tipo") == "rep_estatus_sin_consultar" and a.get("uuid_rep") == uuid_rep_prueba
            ),
            None,
        )
        revisar(
            aviso_rep_aud is not None and aviso_rep_cont is not None
            and aviso_rep_aud.get("mensaje") == "Estatus del REP sin consultar en el SAT"
            and aviso_rep_cont.get("mensaje") == "Estatus del REP sin consultar en el SAT"
            and all(f.get("factura_uuid") != uuid_ppd for f in libro_cont_con_rep.get("pendiente_ppd", []))
            and pago_ppd_cont is not None and pago_ppd_cont.get("iva") == "160.00",
            "el REP sin estatus SAT muestra la advertencia en Auditoría y Contabilidad sin revertir el IVA de la PPD",
        )

        print("IVA en Contabilidad: copia no se pisa con respuesta vieja y valida periodo/huella")
        with abrir_cont(cont_tenant) as con_copia:
            con_copia.execute(
                "UPDATE contabilidad_iva_libro SET generado_en = now() + interval '1 day' WHERE periodo_anio = 2026 AND periodo_mes = 11"
            )
            con_copia.commit()
        estado_vieja, libro_vieja = libro_contabilidad()
        revisar(
            estado_vieja == 200 and libro_vieja.get("procedencia", {}).get("estado_datos") == "atrasado"
            and libro_vieja.get("procedencia", {}).get("hash_comparado") is False
            and "anterior" in (libro_vieja.get("procedencia", {}).get("aviso") or ""),
            "una respuesta de Auditoría con generado_en más viejo no pisa la copia nueva ni se marca al día",
        )
        with abrir_cont(cont_tenant) as con_copia:
            sigue_futura = con_copia.execute(
                "SELECT generado_en > now() AS futuro FROM contabilidad_iva_libro WHERE periodo_anio = 2026 AND periodo_mes = 11"
            ).fetchone()["futuro"]
            con_copia.execute(
                "UPDATE contabilidad_iva_libro SET generado_en = now() - interval '1 day' WHERE periodo_anio = 2026 AND periodo_mes = 11"
            )
            con_copia.commit()
        revisar(sigue_futura is True, "la copia con generado_en posterior se conserva intacta")
        estado_re2, libro_re2 = libro_contabilidad()
        revisar(
            estado_re2 == 200 and libro_re2.get("procedencia", {}).get("estado_datos") == "al_dia"
            and libro_re2.get("procedencia", {}).get("hash_comparado") is True,
            "al volver una respuesta más nueva, la copia se actualiza y vuelve a estar al día",
        )
        huella_mala_rechazada = False
        with abrir_cont(cont_tenant) as con_copia:
            try:
                con_copia.execute(
                    """
                    INSERT INTO contabilidad_iva_libro
                        (tenant_id, periodo_anio, periodo_mes, payload, hash_entradas, base_fiscal, generado_en, recibido_en)
                    VALUES (%s, 2027, 11, '{}'::jsonb, %s, 'x', now(), now())
                    """,
                    (str(cont_tenant), "g" * 64),
                )
                con_copia.commit()
            except Exception:
                con_copia.rollback()
                huella_mala_rechazada = True
        revisar(huella_mala_rechazada, "la tabla de copia rechaza una huella que no tiene 64 caracteres hexadecimales")
        mes_malo_rechazado = False
        with abrir_cont(cont_tenant) as con_copia:
            try:
                con_copia.execute(
                    """
                    INSERT INTO contabilidad_iva_libro
                        (tenant_id, periodo_anio, periodo_mes, payload, hash_entradas, base_fiscal, generado_en, recibido_en)
                    VALUES (%s, 2027, 13, '{}'::jsonb, %s, 'x', now(), now())
                    """,
                    (str(cont_tenant), "a" * 64),
                )
                con_copia.commit()
            except Exception:
                con_copia.rollback()
                mes_malo_rechazado = True
        revisar(mes_malo_rechazado, "la tabla de copia rechaza un periodo_mes fuera de 1 a 12")

        print("IVA en Contabilidad: aislamiento de la copia entre empresas")
        with _entorno("contabilidad", cont_dsn, str(archivos_cont)):
            cont_ajena = api_cli.crear_empresa("IVA Ajena", "IVA200101AB1")
            api_cli.crear_usuario("IVA200101AB1", "admin@ivaajena.mx", "Admin IVA Ajena", "administrador", PWD)
        estado_login_ajeno, datos_login_ajeno = _http(
            "POST", url_cont + "/api/v1/sesiones",
            cuerpo={"empresa": "IVA200101AB1", "email": "admin@ivaajena.mx", "password": PWD},
        )
        tok_cont_ajena = (datos_login_ajeno or {}).get("token")
        estado_cont_ajena, _ = _http("GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_cont_ajena)
        with abrir_cont(cont_tenant) as con_propia:
            copias_propias = con_propia.execute(
                "SELECT count(*) AS n FROM contabilidad_iva_libro WHERE periodo_anio = 2026 AND periodo_mes = 11"
            ).fetchone()["n"]
            con_propia.commit()
        with abrir_cont(cont_ajena) as con_ajena:
            copias_ajenas = con_ajena.execute("SELECT count(*) AS n FROM contabilidad_iva_libro").fetchone()["n"]
            con_ajena.commit()
        revisar(
            estado_login_ajeno in (200, 201) and estado_cont_ajena == 503,
            "otra empresa de Contabilidad no puede leer el Libro ni la copia de la empresa original",
        )
        revisar(copias_propias >= 1 and copias_ajenas == 0, "la copia del Libro está aislada por empresa en contabilidad_iva_libro (RLS)")

        # El cierre exige que Auditoría y Contabilidad tengan las mismas facturas
        # del periodo: sube la exenta local a Auditoría e importa a Contabilidad
        # las sintéticas que solo estaban en Auditoría, y clasifica las nuevas.
        estado, _ = _http(
            "POST", url_aud + "/api/v1/archivos", token=tok_aud_admin,
            archivo=("03_exento.xml", (FIX / "03_exento.xml").read_bytes(), "application/xml"),
        )
        revisar(estado == 202, "Auditoría acepta la factura exenta para alinear las facturas del cierre")
        with _entorno("auditoria", aud_dsn, str(archivos_aud)):
            procesados_extra = worker.procesar_todos(tenant_id=aud_tenant, limite=10)
        revisar(bool(procesados_extra), "Auditoría procesa la factura exenta del cierre")
        # La segunda revisión obligatoria (sistema + persona distinta) se da en
        # Auditoría y viaja por el puente como confirmación vigente.
        _segundas_revisiones_validas(aud_dsn, str(aud_tenant), 2026, 11)
        estado, _ = _http(
            "POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin,
            cuerpo={"anio": 2026, "mes": 11},
        )
        revisar(estado == 200, "Contabilidad sincroniza las facturas del periodo para alinear el cierre")
        estado, _ = _http("POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/preparar", token=tok_cont_admin)
        estado, resp_cuentas_cierre = _http("GET", url_cont + "/api/v1/contabilidad/cuentas", token=tok_cont_admin)
        cuentas_cierre = {
            c["codigo"]: c["id"]
            for c in (resp_cuentas_cierre or {}).get("cuentas", [])
        }
        estado, resp_preguntas_cierre = _http(
            "GET", url_cont + "/api/v1/contabilidad/preguntas?estado=abierta&anio=2026&mes=11",
            token=tok_cont_admin,
        )
        for pregunta_cierre in (resp_preguntas_cierre or {}).get("preguntas", []):
            if pregunta_cierre.get("tipo") == "contexto":
                estado_r, _ = _http(
                    "POST", url_cont + f"/api/v1/contabilidad/preguntas/{pregunta_cierre['id']}/responder",
                    token=tok_cont_admin,
                    cuerpo={"unidad": "Prueba", "placas": "ABC123", "uso": "Traslado de prueba", "responsable": "Prueba"},
                )
            else:
                cuenta_destino = (
                    cuentas_cierre.get("401-001")
                    if pregunta_cierre.get("ambito") == "emitida"
                    else cuentas_cierre.get("607-001")
                )
                estado_r, _ = _http(
                    "POST", url_cont + f"/api/v1/contabilidad/preguntas/{pregunta_cierre['id']}/responder",
                    token=tok_cont_admin,
                    cuerpo={
                        "cuenta_id": cuenta_destino,
                        "justificacion": "Clasificación de prueba para el cierre",
                        "recordar": False,
                    },
                )
            if estado_r not in (200, 201):
                raise RuntimeError(f"No se pudo clasificar una pregunta antes del cierre: {estado_r}")
        estado, _ = _http("POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/preparar", token=tok_cont_admin)
        estado_previo_cierre, estado_antes_cierre = _http(
            "GET", url_cont + "/api/v1/contabilidad/estado-resultados?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado_previo_cierre == 200 and estado_antes_cierre.get("completo") is True
            and estado_antes_cierre.get("estado_clasificacion", {}).get("cola_en_cero") is True,
            "el mes queda completo y con la cola en cero antes de cerrar",
        )

        print("Cierre de mes con IVA real, foto desde el puente y aviso por cambio del Libro")
        estado, libro_aud_antes = _http("GET", url_aud + "/api/v1/iva/libro?anio=2026&mes=11", token=tok_aud_admin)
        revisar(estado == 200 and isinstance((libro_aud_antes or {}).get("acreditable"), dict), "Auditoría entrega el Libro del mes antes del cierre")
        estado, estado_abierto_cont = _http(
            "GET", url_cont + "/api/v1/contabilidad/estado-resultados?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado == 200 and estado_abierto_cont.get("cerrado") is False
            and estado_abierto_cont.get("borrador") is True
            and estado_abierto_cont.get("estado_cierre") == "borrador",
            "el mes abierto de Contabilidad se identifica como borrador",
        )
        estado, paquete_abierto_cont = _http(
            "GET", url_cont + "/api/v1/puente/datos/contabilidad?anio=2026&mes=11", token=clave_cont["token"]
        )
        revisar(estado == 200 and paquete_abierto_cont.get("cerrado") is False, "el paquete del puente de un mes abierto conserva su forma y dice borrador")
        estado_sin_iva_vigente, cuerpo_sin_iva_vigente = _http(
            "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar", token=tok_cont_fiscal,
            cuerpo={"sin_iva": True, "motivo_sin_iva": "Intento con Libro vigente"},
        )
        estado_tras_intento, versiones_tras_intento = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11/versiones", token=tok_cont_admin
        )
        revisar(
            estado_sin_iva_vigente == 409
            and (cuerpo_sin_iva_vigente or {}).get("codigo") == "iva_disponible"
            and estado_tras_intento == 200 and (versiones_tras_intento or {}).get("versiones") == [],
            "P2: con el Libro de IVA vigente disponible, sin_iva: true responde 409 y no crea una foto sin IVA",
        )
        # B2: el cierre compara también importes por UUID y no perdona canceladas.
        print("B2: importes por factura y canceladas entre Libro y Contabilidad")
        with psycopg.connect(cont_dsn, row_factory=dict_row) as con_b2:
            factura_b2 = con_b2.execute(
                "SELECT iva_trasladado, moneda FROM facturas "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(cont_tenant), UUID_01),
            ).fetchone()
            con_b2.commit()
        revisar(
            factura_b2 is not None and factura_b2.get("moneda") == "MXN",
            "B2: la factura 01 en MXN existe en Contabilidad",
        )
        iva_original = factura_b2["iva_trasladado"]
        with psycopg.connect(cont_dsn) as con_b2:
            con_b2.execute(
                "UPDATE facturas SET iva_trasladado = %s "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (iva_original + Decimal("1.00"), str(cont_tenant), UUID_01),
            )
            con_b2.commit()
        try:
            estado_b2a, cuerpo_b2a = _http(
                "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar",
                token=tok_cont_fiscal, cuerpo={},
            )
        finally:
            with psycopg.connect(cont_dsn) as con_b2:
                con_b2.execute(
                    "UPDATE facturas SET iva_trasladado = %s "
                    "WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (iva_original, str(cont_tenant), UUID_01),
                )
                con_b2.commit()
        estado_vers_b2a, versions_b2a = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11/versiones", token=tok_cont_admin,
        )
        revisar(
            estado_b2a == 409
            and (cuerpo_b2a or {}).get("codigo") == "libro_desactualizado"
            and UUID_01 in (cuerpo_b2a or {}).get("importes_distintos", [])
            and UUID_01 in str((cuerpo_b2a or {}).get("detail", ""))
            and estado_vers_b2a == 200 and (versions_b2a or {}).get("versiones") == [],
            "B2a: el mismo UUID con IVA distinto entre Libro y Contabilidad responde 409 libro_desactualizado con su UUID y no crea foto",
        )
        with psycopg.connect(aud_dsn) as con_b2b:
            con_b2b.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(aud_tenant), UUID_01),
            )
            con_b2b.commit()
        try:
            estado_b2b, cuerpo_b2b = _http(
                "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar",
                token=tok_cont_fiscal, cuerpo={},
            )
        finally:
            with psycopg.connect(aud_dsn) as con_b2b:
                con_b2b.execute(
                    "UPDATE facturas SET estatus_sat = 'vigente' "
                    "WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (str(aud_tenant), UUID_01),
                )
                con_b2b.commit()
        estado_vers_b2b, versions_b2b = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11/versiones", token=tok_cont_admin,
        )
        revisar(
            estado_b2b == 409
            and ((cuerpo_b2b or {}).get("codigo") == "libro_desactualizado"
                 or ((cuerpo_b2b or {}).get("codigo") == "segunda_revision_faltante"
                     and any(f.get("uuid_cfdi") == UUID_01 for f in (cuerpo_b2b or {}).get("faltantes", []))))
            and UUID_01 in str((cuerpo_b2b or {}).get("detail", ""))
            and estado_vers_b2b == 200 and (versions_b2b or {}).get("versiones") == [],
            "B2b: una factura cancelada en Auditoría sin revisar bloquea el cierre con su UUID y no crea foto",
        )
        # Si Auditoría no responde, Contabilidad no cierra con una copia local.
        with psycopg.connect(cont_dsn, autocommit=True) as con_caida:
            url_buena = con_caida.execute(
                "SELECT url FROM puente_conexiones WHERE tenant_id = %s AND servicio_remoto = 'auditoria'",
                (str(cont_tenant),),
            ).fetchone()[0]
            con_caida.execute(
                "UPDATE puente_conexiones SET url = 'http://127.0.0.1:9' "
                "WHERE tenant_id = %s AND servicio_remoto = 'auditoria'",
                (str(cont_tenant),),
            )
        try:
            estado_caida, cuerpo_caida = _http(
                "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar", token=tok_cont_fiscal, cuerpo={}
            )
        finally:
            with psycopg.connect(cont_dsn, autocommit=True) as con_caida:
                con_caida.execute(
                    "UPDATE puente_conexiones SET url = %s "
                    "WHERE tenant_id = %s AND servicio_remoto = 'auditoria'",
                    (url_buena, str(cont_tenant)),
                )
        revisar(
            estado_caida == 409 and (cuerpo_caida or {}).get("codigo") == "segunda_revision_no_disponible",
            "si Auditoría no responde, Contabilidad se niega a cerrar y no usa una copia vieja de la segunda revisión",
        )
        estado, cierre_v1 = _http(
            "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar", token=tok_cont_fiscal, cuerpo={}
        )
        revisar(
            estado == 200 and cierre_v1.get("cerrado") is True and cierre_v1.get("version") == 1
            and cierre_v1.get("iva_incluido") is True and cierre_v1.get("usuario") == "fiscal@puente.mx"
            and len(cierre_v1.get("hash") or "") == 64 and cierre_v1.get("hash_verificado") is True,
            "con Auditoría conectada, cerrar pide el Libro real y guarda versión 1 con hash, usuario y fecha",
        )
        foto_libro_v1 = ((cierre_v1.get("foto") or {}).get("libro_iva") or {})
        revisar(
            cierre_v1.get("foto", {}).get("iva", {}).get("etiqueta") == "IVA incluido"
            and sin_meta(foto_libro_v1) == sin_meta(libro_aud_antes)
            and foto_libro_v1.get("causado") == libro_aud_antes.get("causado")
            and foto_libro_v1.get("acreditable") == libro_aud_antes.get("acreditable")
            and foto_libro_v1.get("no_acreditable") == libro_aud_antes.get("no_acreditable")
            and foto_libro_v1.get("procedencia", {}).get("base_fiscal") == libro_aud_antes.get("procedencia", {}).get("base_fiscal"),
            "el Libro de la foto es igual al de Auditoría por grupos, tasas y facturas, con su procedencia",
        )
        estado, estado_cerrado_cont = _http(
            "GET", url_cont + "/api/v1/contabilidad/estado-resultados?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado == 200 and estado_cerrado_cont.get("cerrado") is True and estado_cerrado_cont.get("version") == 1
            and estado_cerrado_cont.get("usuario") == "fiscal@puente.mx" and estado_cerrado_cont.get("fecha")
            and estado_cerrado_cont.get("resultado") == estado_abierto_cont.get("resultado")
            and estado_cerrado_cont.get("numero_diferencias") == 0
            and estado_cerrado_cont.get("libro_iva_incluido") is True
            and estado_cerrado_cont.get("estado_cierre") == "cerrado",
            "el mes cerrado conserva las cifras de la foto, el estado cerrado y cero diferencias iniciales",
        )
        estado_sync, sync_cerrado = _http(
            "POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin,
            cuerpo={"anio": 2026, "mes": 11},
        )
        prep_sync_cerrado = ((sync_cerrado or {}).get("resultado") or {}).get("contabilidad") or []
        estado_tras_sync, cierre_tras_sync = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11", token=tok_cont_admin
        )
        revisar(
            estado_sync == 200
            and any(p.get("mes") == 11 and p.get("cerrado") is True for p in prep_sync_cerrado)
            and estado_tras_sync == 200 and cierre_tras_sync.get("version") == 1
            and cierre_tras_sync.get("hash") == cierre_v1.get("hash"),
            "A1: sincronizar el puente en un mes cerrado responde 200, omite preparar la cola y no mueve la foto",
        )
        estado_sync2, sync_cerrado2 = _http(
            "POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin,
            cuerpo={"anio": 2026, "mes": 11},
        )
        revisar(
            estado_sync2 == 200 and len(((sync_cerrado2 or {}).get("resultado") or {}).get("contabilidad") or []) >= 1,
            "A1: sincronizar de nuevo el mismo contenido en un mes cerrado responde 200",
        )
        estado, libro_cerrado_cont = _http(
            "GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado == 200 and libro_cerrado_cont.get("cerrado") is True and libro_cerrado_cont.get("version") == 1
            and libro_cerrado_cont.get("causado") == libro_aud_antes.get("causado")
            and libro_cerrado_cont.get("acreditable") == libro_aud_antes.get("acreditable")
            and libro_cerrado_cont.get("no_acreditable") == libro_aud_antes.get("no_acreditable")
            and libro_cerrado_cont.get("procedencia", {}).get("hash_entradas") == libro_aud_antes.get("procedencia", {}).get("hash_entradas"),
            "el Libro de un mes cerrado sale íntegro de la foto y coincide al centavo con Auditoría",
        )
        estado, paquete_cerrado_cont = _http(
            "GET", url_cont + "/api/v1/puente/datos/contabilidad?anio=2026&mes=11", token=clave_cont["token"]
        )
        revisar(
            estado == 200 and paquete_cerrado_cont.get("cerrado") is True
            and paquete_cerrado_cont.get("version") == 1
            and paquete_cerrado_cont.get("usuario") == "fiscal@puente.mx"
            and paquete_cerrado_cont.get("facturas") == paquete_abierto_cont.get("facturas")
            and paquete_cerrado_cont.get("resumen") == paquete_abierto_cont.get("resumen"),
            "el paquete del puente de un mes cerrado sale de la foto con los campos de cierre",
        )
        estado, cambio_iva = _http(
            "PUT", url_aud + f"/api/v1/iva/facturas/{UUID_01}/tratamiento", token=tok_aud_admin,
            cuerpo={"tratamiento": "no_acreditable", "motivo": "Cambio posterior al cierre para probar el aviso"},
        )
        revisar(estado == 200, "Auditoría acepta cambiar el tratamiento de IVA después del cierre")
        estado, libro_aud_cambiado = _http("GET", url_aud + "/api/v1/iva/libro?anio=2026&mes=11", token=tok_aud_admin)
        estado_c, estado_cerrado_aviso = _http(
            "GET", url_cont + "/api/v1/contabilidad/estado-resultados?anio=2026&mes=11", token=tok_cont_admin
        )
        estado_l, libro_cerrado_aviso = _http(
            "GET", url_cont + "/api/v1/contabilidad/iva/libro?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado == 200 and estado_c == 200 and estado_l == 200
            and (
                libro_aud_cambiado.get("acreditable") != libro_aud_antes.get("acreditable")
                or libro_aud_cambiado.get("no_acreditable") != libro_aud_antes.get("no_acreditable")
                or libro_aud_cambiado.get("pendiente_pue_iva") != libro_aud_antes.get("pendiente_pue_iva")
            )
            and estado_cerrado_aviso.get("resultado") == estado_cerrado_cont.get("resultado")
            and estado_cerrado_aviso.get("numero_diferencias", 0) >= 1
            and bool(estado_cerrado_aviso.get("avisos_iva"))
            and libro_cerrado_aviso.get("acreditable") == libro_aud_antes.get("acreditable")
            and bool(libro_cerrado_aviso.get("avisos_iva")),
            "si el Libro cambia después del cierre, la foto no cambia y se avisa en el estado y en el Libro",
        )
        estado, cierre_v1_detalle = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11/versiones/1", token=tok_cont_admin
        )
        revisar(
            estado == 200 and cierre_v1_detalle.get("hash") == cierre_v1.get("hash")
            and cierre_v1_detalle.get("hash_verificado") is True
            and cierre_v1_detalle.get("foto", {}).get("libro_iva", {}).get("acreditable") == libro_aud_antes.get("acreditable")
            and bool(cierre_v1_detalle.get("avisos_iva")),
            "la versión 1 conserva la foto original del Libro y avisa que el Libro actual difiere",
        )
        with psycopg.connect(aud_dsn, autocommit=True) as con_aj:
            ajuste_cerrado = con_aj.execute(
                "SELECT id FROM flujo_ajustes_manuales WHERE tenant_id = %s AND estado = 'vigente' "
                "ORDER BY creado_en LIMIT 1",
                (str(aud_tenant),),
            ).fetchone()
        ajuste_cerrado_id = str(ajuste_cerrado[0]) if ajuste_cerrado else None
        estado_listo_cerr, _ = _http(
            "POST", url_aud + f"/api/v1/paneles/control/facturas/{UUID_01}/ajustes", token=tok_aud_admin,
            cuerpo={"tipo": "resultado", "valor": "EXCEPCION", "motivo": "intento de LISTO en mes cerrado"},
        )
        estado_repro_cerr, _ = _http(
            "POST", url_aud + f"/api/v1/paneles/control/facturas/{UUID_01}/reprocesar", token=tok_aud_admin,
            cuerpo={"desde_etapa": "recepcion", "motivo": "intento de reproceso en mes cerrado"},
        )
        estado_desh_cerr, cuerpo_desh_cerr = _http(
            "POST", url_aud + f"/api/v1/paneles/control/ajustes/{ajuste_cerrado_id}/deshacer", token=tok_aud_admin,
            cuerpo={"motivo": "intento de deshacer en mes cerrado"},
        )
        revisar(
            estado_listo_cerr == 409 and estado_repro_cerr == 409 and estado_desh_cerr == 409
            and ajuste_cerrado_id is not None,
            "con dos bases y el mes cerrado en Contabilidad, LISTO, deshacer y reproceso en Auditoría dan 409",
        )
        estado, reabierto_cont = _http(
            "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/reabrir", token=tok_cont_fiscal,
            cuerpo={"motivo": "Cerrar versión 2 con el IVA actualizado"},
        )
        # Tras reabrir, deshacer y reprocesar vuelven a funcionar; se restaura la
        # segunda revisión válida antes de recerrar.
        estado_desh_abierto, _ = _http(
            "POST", url_aud + f"/api/v1/paneles/control/ajustes/{ajuste_cerrado_id}/deshacer", token=tok_aud_admin,
            cuerpo={"motivo": "deshacer tras reabrir el mes"},
        )
        estado_repro_abierto, _ = _http(
            "POST", url_aud + f"/api/v1/paneles/control/facturas/{UUID_01}/reprocesar", token=tok_aud_admin,
            cuerpo={"desde_etapa": "recepcion", "motivo": "reproceso tras reabrir el mes"},
        )
        with psycopg.connect(aud_dsn, autocommit=True) as con_repro:
            con_repro.execute(
                "DELETE FROM trabajos WHERE tenant_id = %s AND tipo = 'reproceso_factura' AND estado = 'pendiente' "
                "AND parametros->>'uuid_cfdi' = %s",
                (str(aud_tenant), UUID_01),
            )
        _segundas_revisiones_validas(aud_dsn, str(aud_tenant), 2026, 11)
        revisar(
            reabierto_cont.get("reabierto") is True
            and estado_desh_abierto == 200 and estado_repro_abierto == 202,
            "tras reabrir el mes, deshacer y reprocesar en Auditoría vuelven a funcionar",
        )
        estado_c, cierre_v2 = _http(
            "POST", url_cont + "/api/v1/contabilidad/periodos/2026/11/cerrar", token=tok_cont_admin, cuerpo={}
        )
        estado_v1, v1_tras_v2 = _http(
            "GET", url_cont + "/api/v1/contabilidad/cierres/2026/11/versiones/1", token=tok_cont_admin
        )
        revisar(
            estado == 200 and reabierto_cont.get("reabierto") is True and estado_c == 200
            and cierre_v2.get("version") == 2 and cierre_v2.get("hash") != cierre_v1.get("hash")
            and cierre_v2.get("foto", {}).get("libro_iva", {}).get("acreditable") == libro_aud_cambiado.get("acreditable")
            and estado_v1 == 200 and v1_tras_v2.get("hash") == cierre_v1.get("hash")
            and v1_tras_v2.get("foto", {}).get("libro_iva", {}).get("acreditable") == libro_aud_antes.get("acreditable"),
            "reabrir y volver a cerrar crea la versión 2 con el Libro actual y conserva intacta la versión 1",
        )
        with psycopg.connect(aud_dsn) as con_limpieza_iva:
            con_limpieza_iva.execute("SET ROLE rol_app")
            con_limpieza_iva.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
            con_limpieza_iva.execute("DELETE FROM cuentas_bancarias WHERE tenant_id = %s", (str(aud_tenant),))
            con_limpieza_iva.commit()

        print("Banco en Contabilidad: solo lectura, saneo, comparación y no disponible")
        import copy as _copy
        import http.server as _http_server
        import threading as _threading
        import uuid as _uuid_banco
        from decimal import Decimal as _DecB
        import banco as _banco_mod

        r_banco_aud = "/api/v1/puente/banco/conciliacion"
        r_banco_cont = "/api/v1/contabilidad/banco/conciliacion"
        revisar(
            r_banco_aud in rutas_aud and r_banco_aud not in rutas_cont
            and r_banco_cont in rutas_cont and r_banco_cont not in rutas_aud,
            "Auditoría expone la ruta de servicio de banco y Contabilidad su consulta de solo lectura",
        )
        estado, _ = _http("GET", url_aud + r_banco_aud + "?anio=2027&mes=3")
        revisar(estado == 401, "la ruta de servicio de banco exige token de enlace")
        estado, _ = _http("GET", url_aud + r_banco_aud + "?anio=2027&mes=3", token=clave_cont["token"])
        revisar(estado == 401, "un token emitido por Contabilidad no sirve en la ruta de servicio de banco")
        estado, _ = _http("GET", url_aud + r_banco_aud + "?anio=2027&mes=3", token="x" * 40)
        revisar(estado == 401, "un token inválido no entra a la ruta de servicio de banco")
        estado, _ = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3")
        revisar(estado == 401, "la consulta de banco en Contabilidad exige sesión de usuario")

        BANCO_ANIO, BANCO_MES = 2027, 3
        banco_u1 = "77777777-7777-4777-8777-000000000001"
        banco_u2 = "77777777-7777-4777-8777-000000000002"
        banco_u3 = "77777777-7777-4777-8777-000000000003"
        banco_u4 = "77777777-7777-4777-8777-000000000004"

        def _total_pue_banco(importe: str) -> str:
            sub = _DecB(importe)
            return f"{sub + (sub * _DecB('0.16')).quantize(_DecB('0.01')):.2f}"

        insertar_factura_auditoria(
            banco_u1,
            [{"descripcion": "Factura puente banco 1", "importe": "1234.56", "tasa_iva": "0.16"}],
            fecha="2027-03-15",
        )
        insertar_factura_auditoria(
            banco_u2,
            [{"descripcion": "Factura puente banco 2", "importe": "111.11", "tasa_iva": "0.16"}],
            fecha="2027-03-15",
        )
        insertar_factura_auditoria(
            banco_u3,
            [{"descripcion": "Factura puente banco 3", "importe": "222.23", "tasa_iva": "0.16"}],
            fecha="2027-03-15",
        )
        insertar_factura_auditoria(
            banco_u4,
            [{"descripcion": "Factura puente banco 4", "importe": "333.37", "tasa_iva": "0.16"}],
            fecha="2027-03-15",
        )
        banco_total1 = _total_pue_banco("1234.56")
        banco_split = f"{_DecB(_total_pue_banco('111.11')) + _DecB(_total_pue_banco('222.23')) + _DecB(_total_pue_banco('333.37')):.2f}"
        estado_sync_banco, sync_banco = _http(
            "POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin,
            cuerpo={"anio": BANCO_ANIO, "mes": BANCO_MES},
        )
        with psycopg.connect(cont_dsn) as con_sync_banco:
            facturas_banco_cont = {
                fila[0] for fila in con_sync_banco.execute(
                    "SELECT uuid_cfdi FROM facturas WHERE tenant_id = %s AND uuid_cfdi = ANY(%s)",
                    (str(cont_tenant), [banco_u1, banco_u2, banco_u3, banco_u4]),
                ).fetchall()
            }
        revisar(
            estado_sync_banco == 200 and facturas_banco_cont == {banco_u1, banco_u2, banco_u3, banco_u4},
            "las facturas sintéticas del mes de banco se sincronizan a Contabilidad",
        )

        cuenta_mxn_banco = "9876543210123456"
        clabe_mxn_banco = "032180000118359719"
        cuenta_usd_banco = "0011223344556677"
        with psycopg.connect(aud_dsn, row_factory=dict_row) as con_bco:
            con_bco.execute("SET ROLE rol_app")
            con_bco.execute("SELECT set_config('app.tenant_id', %s, true)", (str(aud_tenant),))
            usuario_admin_banco = con_bco.execute(
                "SELECT id FROM usuarios WHERE tenant_id = %s AND email = %s",
                (str(aud_tenant), "admin@puente.mx"),
            ).fetchone()["id"]
            cuenta_bco_mxn = _banco_mod.crear_cuenta(
                con_bco, aud_tenant,
                {"banco": "Banco Puente", "nombre": "Operativa puente", "cuenta": cuenta_mxn_banco,
                 "clabe": clabe_mxn_banco, "moneda": "MXN"},
            )
            cuenta_bco_usd = _banco_mod.crear_cuenta(
                con_bco, aud_tenant,
                {"banco": "Banco Puente USD", "nombre": "Dólares puente", "cuenta": cuenta_usd_banco,
                 "clabe": "", "moneda": "USD"},
            )
            csv_mxn = (
                "Fecha,Descripción,Referencia,Cargo,Abono\n"
                f"2027-03-15,PAGO FACTURA UNO {cuenta_mxn_banco} CLABE {clabe_mxn_banco},REF-F1,{banco_total1},\n"
                f"2027-03-15,PAGO TRES FACTURAS,SPLIT-BANCO,{banco_split},\n"
                "2027-03-16,COMISION BANCARIA,COM-1,999.99,\n"
                "2027-03-16,ABONO SIN IDENTIFICAR,ABO-1,,250.00\n"
                "2027-03-17,TRANSF A TERCERO CTA 0123456789,0123456789,10.00,\n"
                "2027-03-17,TRANSF A TERCERO CTA 01234567890,REF 01234567890,11.00,\n"
                "2027-03-18,PAGO TARJETA 4152313412341234,REF-TARJ,12.00,\n"
                "2027-03-18,PAGO TARJETA AMEX 378282246310005,REF-AMEX,13.00,\n"
                "2027-03-19,SPEI TERCERO CLABE 032 180 00098765432 1,SPEI-CLABE,14.00,\n"
                "2027-03-19,FACT 12345678901234,REF-FACT,15.00,\n"
                "2027-03-20,DEPOSITO REF 123456789 FECHA 2026-11-20 UUID 12345678-1234-4123-8123-123456789012 RASTREO MBAN0101260000000012345678,123456789,16.00,\n"
            ).encode("utf-8")
            _banco_mod.importar_estado(
                con_bco, aud_tenant, usuario_admin_banco, "banco_puente_mxn.csv", csv_mxn,
                cuenta_bco_mxn["id"], None,
            )
            csv_usd = (
                "Fecha,Descripción,Referencia,Cargo,Abono,Saldo\n"
                "2027-03-15,CARGO USD,USD-1,25.00,,100.00\n"
                "2027-03-16,ABONO USD,USD-2,,10.00,120.00\n"
            ).encode("utf-8")
            _banco_mod.importar_estado(
                con_bco, aud_tenant, usuario_admin_banco, "banco_puente_usd.csv", csv_usd,
                cuenta_bco_usd["id"], None,
            )
            reporte_tmp_banco = _banco_mod.reporte_conciliacion(con_bco, aud_tenant, BANCO_ANIO, BANCO_MES)

            def _enlazada_banco(rep: dict, uuid_f: str) -> bool:
                for item in rep.get("conciliados", []):
                    for enlace in item.get("conciliaciones", []):
                        if (enlace.get("objetivo") or {}).get("uuid") == uuid_f:
                            return True
                return False

            def _movimiento_sin_conciliar(rep: dict, referencia: str) -> str | None:
                for item in rep.get("sin_conciliar", []):
                    mov = item.get("movimiento") or {}
                    if mov.get("referencia") == referencia:
                        return mov.get("id")
                return None

            if not _enlazada_banco(reporte_tmp_banco, banco_u1):
                mov_f1 = _movimiento_sin_conciliar(reporte_tmp_banco, "REF-F1")
                if mov_f1:
                    _banco_mod.conciliar_manual(con_bco, aud_tenant, usuario_admin_banco, mov_f1, "factura", banco_u1)
            if not _enlazada_banco(reporte_tmp_banco, banco_u2):
                mov_split = _movimiento_sin_conciliar(reporte_tmp_banco, "SPLIT-BANCO")
                if mov_split:
                    _banco_mod.repartir_manual(
                        con_bco, aud_tenant, usuario_admin_banco, mov_split,
                        [{"tipo_objetivo": "factura", "objetivo_uuid": u} for u in (banco_u2, banco_u3, banco_u4)],
                    )
            con_bco.commit()

        estado_uso, clave_uso = _http(
            "POST", url_aud + "/api/v1/puente/claves", token=tok_aud_admin, cuerpo={"etiqueta": "Uso banco"}
        )
        estado_uso_get, _ = _http("GET", url_aud + r_banco_aud + "?anio=2027&mes=3", token=(clave_uso or {}).get("token"))
        with psycopg.connect(aud_dsn) as con_token_banco:
            usado_en_banco = con_token_banco.execute(
                "SELECT usado_en FROM puente_claves WHERE id = %s", (clave_uso["id"],)
            ).fetchone()[0]
        _http("DELETE", url_aud + f"/api/v1/puente/claves/{clave_uso['id']}", token=tok_aud_admin)
        revisar(
            estado_uso == 201 and estado_uso_get == 200 and usado_en_banco is not None,
            "la ruta de servicio de banco marca usado_en del token de enlace",
        )

        estado_aud_bco, sobre_aud_bco = _http(
            "GET", url_aud + r_banco_aud + "?anio=2027&mes=3", token=clave_aud2["token"]
        )
        reporte_aud_bco = (sobre_aud_bco or {}).get("reporte") or {}
        texto_aud_bco = json.dumps(sobre_aud_bco or {}, ensure_ascii=False)
        cuentas_mascara = {str(c.get("cuenta")) for c in reporte_aud_bco.get("cuentas", [])}
        revisar(
            estado_aud_bco == 200 and (sobre_aud_bco or {}).get("servicio") == "auditoria"
            and (sobre_aud_bco or {}).get("empresa", {}).get("rfc") == RFC
            and (sobre_aud_bco or {}).get("periodo", {}).get("mes") == BANCO_MES
            and bool((sobre_aud_bco or {}).get("generado_en"))
            and cuentas_mascara == {"****3456", "****6677"}
            and cuenta_mxn_banco not in texto_aud_bco
            and cuenta_usd_banco not in texto_aud_bco
            and clabe_mxn_banco not in texto_aud_bco,
            "Auditoría devuelve empresa, periodo, hora, cuentas enmascaradas y sin CLABE ni cuenta completa",
        )
        por_moneda_aud = reporte_aud_bco.get("resumen", {}).get("por_moneda", {})
        cargos_mxn_calc = sum(
            (_DecB(item["movimiento"]["importe"])
             for item in (reporte_aud_bco.get("conciliados", []) + reporte_aud_bco.get("sin_conciliar", []))
             if item["movimiento"]["moneda"] == "MXN" and item["movimiento"]["tipo"] == "cargo"),
            _DecB("0"),
        )
        cargos_usd_calc = sum(
            (_DecB(item["movimiento"]["importe"])
             for item in (reporte_aud_bco.get("conciliados", []) + reporte_aud_bco.get("sin_conciliar", []))
             if item["movimiento"]["moneda"] == "USD" and item["movimiento"]["tipo"] == "cargo"),
            _DecB("0"),
        )
        revisar(
            set(por_moneda_aud) == {"MXN", "USD"}
            and por_moneda_aud["MXN"]["cargos"]["importe"] == f"{cargos_mxn_calc:.2f}"
            and por_moneda_aud["USD"]["cargos"]["importe"] == f"{cargos_usd_calc:.2f}"
            and len(reporte_aud_bco.get("estados_con_diferencia_saldo", [])) == 1
            and any((e.get("cuadre_saldo") or {}).get("cuadra") is False for e in reporte_aud_bco.get("estados", [])),
            "el reporte separa MXN y USD, incluye abonos/cargos sin conciliar y un estado que no cuadra",
        )

        with psycopg.connect(cont_dsn) as con_snap_bco:
            antes_snap_bco = con_snap_bco.execute(
                "SELECT (SELECT count(*) FROM facturas WHERE tenant_id = %s), "
                "(SELECT count(*) FROM contabilidad_iva_libro WHERE tenant_id = %s), "
                "(SELECT count(*) FROM cierres_contables WHERE tenant_id = %s), "
                "(SELECT actualizado_en FROM puente_conexiones WHERE tenant_id = %s AND servicio_remoto = 'auditoria')",
                (str(cont_tenant), str(cont_tenant), str(cont_tenant), str(cont_tenant)),
            ).fetchone()
        estado_cont_bco, datos_cont_bco = _http(
            "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin
        )
        with psycopg.connect(cont_dsn) as con_snap_bco:
            despues_snap_bco = con_snap_bco.execute(
                "SELECT (SELECT count(*) FROM facturas WHERE tenant_id = %s), "
                "(SELECT count(*) FROM contabilidad_iva_libro WHERE tenant_id = %s), "
                "(SELECT count(*) FROM cierres_contables WHERE tenant_id = %s), "
                "(SELECT actualizado_en FROM puente_conexiones WHERE tenant_id = %s AND servicio_remoto = 'auditoria')",
                (str(cont_tenant), str(cont_tenant), str(cont_tenant), str(cont_tenant)),
            ).fetchone()
        reporte_cont_bco = (datos_cont_bco or {}).get("reporte") or {}
        texto_cont_bco = json.dumps(datos_cont_bco or {}, ensure_ascii=False)
        revisar(
            estado_cont_bco == 200 and (datos_cont_bco or {}).get("disponible") is True
            and (datos_cont_bco or {}).get("texto_fijo") == "Se concilia en Auditoría"
            and (datos_cont_bco or {}).get("se_concilia_en") == "Auditoría"
            and (datos_cont_bco or {}).get("empresa", {}).get("rfc") == RFC
            and (datos_cont_bco or {}).get("periodo", {}).get("mes") == BANCO_MES
            and (datos_cont_bco or {}).get("mes_cerrado") is False
            and (datos_cont_bco or {}).get("aviso_cierre") is None,
            "Contabilidad consulta Auditoría por el puente y devuelve disponible el mismo mes en solo lectura",
        )

        def _sin_en_contabilidad(rep: dict) -> dict:
            copia = _copy.deepcopy(rep)
            for item in copia.get("conciliados", []):
                for enlace in item.get("conciliaciones", []):
                    enlace.pop("en_contabilidad", None)
                if isinstance(item.get("conciliacion"), dict):
                    item["conciliacion"].pop("en_contabilidad", None)
            return copia

        revisar(
            _sin_en_contabilidad(reporte_cont_bco) == reporte_aud_bco
            and reporte_cont_bco.get("resumen") == reporte_aud_bco.get("resumen")
            and reporte_cont_bco.get("cuentas") == reporte_aud_bco.get("cuentas")
            and reporte_cont_bco.get("estados") == reporte_aud_bco.get("estados"),
            "mismos movimientos, enlaces e importes al centavo por moneda entre Auditoría y Contabilidad",
        )
        revisar(
            antes_snap_bco == despues_snap_bco
            and cuenta_mxn_banco not in texto_cont_bco and cuenta_usd_banco not in texto_cont_bco
            and clabe_mxn_banco not in texto_cont_bco
            and clave_aud2["token"] not in texto_cont_bco and clave_cont["token"] not in texto_cont_bco,
            "consultar banco en Contabilidad no escribe en ninguna tabla ni filtra cuenta, CLABE o token",
        )
        sensibles_texto_bco = (
            "0123456789", "01234567890", "4152313412341234", "378282246310005",
            "00098765432", "032 180 00098765432 1", "032180000118359719", "12345678901234",
        )
        for texto_bco in (texto_aud_bco, texto_cont_bco):
            revisar(all(numero not in texto_bco for numero in sensibles_texto_bco),
                    "ambos GET del puente enmascaran números largos de terceros en descripción y referencia")
            revisar(all(fragmento in texto_bco for fragmento in (
                        "CTA ****6789", "CTA ****7890", "REF ****7890", "TARJETA ****1234",
                        "AMEX ****0005", "CLABE ****4321", "FACT ****1234",
                        "DEPOSITO REF 123456789", "12345678-1234-4123-8123-123456789012",
                        "MBAN0101260000000012345678", "2026-11-20",
                    )),
                    "ambos GET conservan últimos 4, folios de 9 dígitos, fechas, UUID y claves de rastreo")

        def _enlaces_banco(rep: dict, uuid_f: str) -> list[dict]:
            return [
                enlace
                for item in rep.get("conciliados", [])
                for enlace in item.get("conciliaciones", [])
                if enlace.get("tipo_objetivo") == "factura" and (enlace.get("objetivo") or {}).get("uuid") == uuid_f
            ]

        enlaces_u1 = _enlaces_banco(reporte_cont_bco, banco_u1)
        split_items = [
            item for item in reporte_cont_bco.get("conciliados", [])
            if item.get("reparto") is True and len(item.get("conciliaciones", [])) == 3
        ]
        revisar(
            len(enlaces_u1) == 1
            and enlaces_u1[0].get("en_contabilidad", {}).get("estado") == "coincide"
            and enlaces_u1[0].get("en_contabilidad", {}).get("etiqueta") == "Está"
            and len(split_items) == 1
            and {e.get("en_contabilidad", {}).get("estado") for e in split_items[0]["conciliaciones"]} == {"coincide"},
            "el movimiento repartido entre 3 facturas conserva sus 3 enlaces y todas están en Contabilidad",
        )

        estado_cont_fiscal, resp_cont_fiscal = _http(
            "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_fiscal
        )
        revisar(
            estado_cont_fiscal == 200 and (resp_cont_fiscal or {}).get("disponible") is True,
            "cualquier sesión de la empresa (fiscalista) consulta el banco en Contabilidad",
        )
        estado_cont_ajena_bco, resp_cont_ajena_bco = _http(
            "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_ajena
        )
        revisar(
            estado_cont_ajena_bco == 503
            and (resp_cont_ajena_bco or {}).get("disponible") is False
            and "reporte" not in (resp_cont_ajena_bco or {})
            and cuenta_mxn_banco not in json.dumps(resp_cont_ajena_bco or {}, ensure_ascii=False),
            "otra empresa de Contabilidad no ve el banco de la empresa A (sin conexión propia: no disponible)",
        )

        with psycopg.connect(cont_dsn) as con_orig_banco:
            original_banco_u1 = con_orig_banco.execute(
                "SELECT total, estatus_sat, uuid_cfdi FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                (str(cont_tenant), banco_u1),
            ).fetchone()
        try:
            with psycopg.connect(cont_dsn) as con_mut_banco:
                con_mut_banco.execute(
                    "UPDATE facturas SET total = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (original_banco_u1[0] + _DecB("0.01"), str(cont_tenant), banco_u1),
                )
            estado_c_bco, datos_c_bco = _http(
                "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin
            )
            enlace_c_bco = _enlaces_banco((datos_c_bco or {}).get("reporte") or {}, banco_u1)
            revisar(
                estado_c_bco == 200 and enlace_c_bco
                and enlace_c_bco[0]["en_contabilidad"]["estado"] == "importe_distinto"
                and enlace_c_bco[0]["en_contabilidad"]["etiqueta"] == "Importe distinto"
                and f"{original_banco_u1[0] + _DecB('0.01'):.2f}" in enlace_c_bco[0]["en_contabilidad"]["detalle"]
                and f"{original_banco_u1[0]:.2f}" in enlace_c_bco[0]["en_contabilidad"]["detalle"],
                "factura enlazada con otro importe en Contabilidad (0.01): aviso «Importe distinto» con ambos totales",
            )
        finally:
            with psycopg.connect(cont_dsn) as con_rest_bco:
                con_rest_bco.execute(
                    "UPDATE facturas SET total = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (original_banco_u1[0], str(cont_tenant), banco_u1),
                )
        try:
            with psycopg.connect(cont_dsn) as con_mut_banco:
                con_mut_banco.execute(
                    "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (str(cont_tenant), banco_u1),
                )
            estado_c_bco, datos_c_bco = _http(
                "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin
            )
            enlace_c_bco = _enlaces_banco((datos_c_bco or {}).get("reporte") or {}, banco_u1)
            revisar(
                estado_c_bco == 200 and enlace_c_bco
                and enlace_c_bco[0]["en_contabilidad"]["estado"] == "cancelada"
                and enlace_c_bco[0]["en_contabilidad"]["etiqueta"] == "Cancelada",
                "factura enlazada cancelada en Contabilidad: aviso «Cancelada»",
            )
        finally:
            with psycopg.connect(cont_dsn) as con_rest_bco:
                con_rest_bco.execute(
                    "UPDATE facturas SET estatus_sat = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (original_banco_u1[1], str(cont_tenant), banco_u1),
                )
        uuid_fantasma_banco = str(_uuid_banco.uuid4())
        try:
            with psycopg.connect(cont_dsn) as con_mut_banco:
                con_mut_banco.execute(
                    "UPDATE facturas SET uuid_cfdi = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (uuid_fantasma_banco, str(cont_tenant), banco_u1),
                )
            estado_c_bco, datos_c_bco = _http(
                "GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin
            )
            enlace_c_bco = _enlaces_banco((datos_c_bco or {}).get("reporte") or {}, banco_u1)
            revisar(
                estado_c_bco == 200 and enlace_c_bco
                and enlace_c_bco[0]["en_contabilidad"]["estado"] == "no_existe"
                and enlace_c_bco[0]["en_contabilidad"]["etiqueta"] == "No está",
                "factura enlazada que falta en Contabilidad: aviso «No está»",
            )
        finally:
            with psycopg.connect(cont_dsn) as con_rest_bco:
                con_rest_bco.execute(
                    "UPDATE facturas SET uuid_cfdi = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (banco_u1, str(cont_tenant), uuid_fantasma_banco),
                )

        estado_bco_cerrado, datos_bco_cerrado = _http(
            "GET", url_cont + r_banco_cont + "?anio=2026&mes=11", token=tok_cont_admin
        )
        revisar(
            estado_bco_cerrado == 200 and (datos_bco_cerrado or {}).get("disponible") is True
            and (datos_bco_cerrado or {}).get("mes_cerrado") is True
            and "no forma parte de la foto" in (datos_bco_cerrado or {}).get("aviso_cierre", ""),
            "mes cerrado en Contabilidad: avisa que el banco es información actual y no parte de la foto",
        )
        estado_bco_vacio, datos_bco_vacio = _http(
            "GET", url_cont + r_banco_cont + "?anio=2027&mes=4", token=tok_cont_admin
        )
        revisar(
            estado_bco_vacio == 200 and (datos_bco_vacio or {}).get("disponible") is True
            and ((datos_bco_vacio or {}).get("reporte") or {}).get("estados") == []
            and ((datos_bco_vacio or {}).get("reporte") or {}).get("resumen", {}).get("movimientos") == 0,
            "un mes sin estados cargados devuelve reporte disponible con estados vacíos, no error ni ceros inventados",
        )

        def _restaurar_conexion_banco() -> None:
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": clave_aud2["token"]},
            )

        def _no_disponible_banco(etiqueta: str, cuerpo: dict | None, *, motivo_clave: str) -> None:
            texto = json.dumps(cuerpo or {}, ensure_ascii=False)
            revisar(
                bool(cuerpo) and cuerpo.get("disponible") is False
                and "reporte" not in cuerpo
                and motivo_clave.lower() in str(cuerpo.get("motivo", "")).lower()
                and bool(cuerpo.get("detail"))
                and cuenta_mxn_banco not in texto and clabe_mxn_banco not in texto
                and clave_aud2["token"] not in texto,
                etiqueta,
            )

        # 1. Sin conexión activa.
        try:
            _http("DELETE", url_cont + "/api/v1/puente/conexiones/auditoria", token=tok_cont_admin)
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco no disponible sin conexión activa del puente (503, motivo, sin reporte)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="conexión activa",
            )
        finally:
            _restaurar_conexion_banco()

        # 2. Token revocado.
        try:
            estado_cv, clave_banco_rev = _http(
                "POST", url_aud + "/api/v1/puente/claves", token=tok_aud_admin, cuerpo={"etiqueta": "Banco revocado"}
            )
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": url_aud, "token": clave_banco_rev["token"]},
            )
            _http("DELETE", url_aud + f"/api/v1/puente/claves/{clave_banco_rev['id']}", token=tok_aud_admin)
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco no disponible con token de enlace revocado (503, motivo, sin token)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="token",
            )
        finally:
            _restaurar_conexion_banco()

        # 3. Auditoría caída.
        try:
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": "http://127.0.0.1:9", "token": clave_aud2["token"]},
            )
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco no disponible con Auditoría caída (503, motivo, sin ceros ni lista vacía)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="no se pudo consultar",
            )
        finally:
            _restaurar_conexion_banco()

        # 4. Versión anterior de Auditoría sin la ruta.
        try:
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={"servicio_remoto": "auditoria", "url": url_aud + "/version-anterior", "token": clave_aud2["token"]},
            )
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco no disponible con versión anterior sin ruta (503, motivo, sin inventar reporte)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="ruta",
            )
        finally:
            _restaurar_conexion_banco()

        # 5. Respuesta inválida, RFC distinto y periodo distinto con un Auditoría simulado.
        class _StubBanco(_http_server.BaseHTTPRequestHandler):
            respuesta: dict = {"servicio": "auditoria", "reporte": {}}

            def do_GET(self):  # noqa: N802
                cuerpo = json.dumps(type(self).respuesta).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

            def log_message(self, formato, *args):  # noqa: A003
                return

        servidor_stub = _http_server.ThreadingHTTPServer(("127.0.0.1", 0), _StubBanco)
        puerto_stub = servidor_stub.server_address[1]
        hilo_stub = _threading.Thread(target=servidor_stub.serve_forever, daemon=True)
        hilo_stub.start()
        try:
            _http(
                "PUT", url_cont + "/api/v1/puente/conexiones", token=tok_cont_admin,
                cuerpo={
                    "servicio_remoto": "auditoria",
                    "url": f"http://127.0.0.1:{puerto_stub}",
                    "token": clave_aud2["token"],
                },
            )
            _StubBanco.respuesta = {"servicio": "auditoria", "reporte": {}}
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco no disponible con respuesta inválida de Auditoría (503, motivo, sin reporte)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="inválida",
            )
            _StubBanco.respuesta = {
                "servicio": "auditoria",
                "empresa": {"rfc": "OTR010101AB1", "nombre": "Otra empresa"},
                "periodo": {"anio": 2027, "mes": 3, "desde": "2027-03-01", "hasta": "2027-03-31"},
                "generado_en": "2027-04-01T10:00:00+00:00",
                "reporte": {},
            }
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco rechaza la respuesta con RFC de otra empresa (503, motivo)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="otra empresa",
            )
            _StubBanco.respuesta = {
                "servicio": "auditoria",
                "empresa": {"rfc": RFC, "nombre": "Grupo Halcón (Contabilidad)"},
                "periodo": {"anio": 2027, "mes": 4, "desde": "2027-04-01", "hasta": "2027-04-30"},
                "generado_en": "2027-04-01T10:00:00+00:00",
                "reporte": {},
            }
            estado_nd, cuerpo_nd = _http("GET", url_cont + r_banco_cont + "?anio=2027&mes=3", token=tok_cont_admin)
            _no_disponible_banco(
                "banco rechaza la respuesta de otro periodo (503, motivo)",
                cuerpo_nd if estado_nd == 503 else None, motivo_clave="periodo",
            )
        finally:
            servidor_stub.shutdown()
            servidor_stub.server_close()
            hilo_stub.join(timeout=3)
            _restaurar_conexion_banco()

        _http("DELETE", url_aud + f"/api/v1/iva/facturas/{UUID_01}/tratamiento", token=tok_aud_admin)
    finally:
        for proceso in (proc_aud, proc_cont):
            if proceso.poll() is None:
                proceso.terminate()
                try:
                    proceso.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proceso.kill()
        with contextlib.suppress(Exception):
            _limpiar(aud_dsn)
        with contextlib.suppress(Exception):
            _sql(aud_dsn, "DELETE FROM tenants WHERE rfc = %s", ("OTA200101AB1",))
        with contextlib.suppress(Exception):
            _limpiar(cont_dsn)
        with contextlib.suppress(Exception):
            _sql(cont_dsn, "DELETE FROM tenants WHERE rfc = %s", ("OTR200101AB1",))
        with contextlib.suppress(Exception):
            _sql(cont_dsn, "DELETE FROM tenants WHERE rfc = %s", ("IVA200101AB1",))
        shutil.rmtree(tmp, ignore_errors=True)


def _segundas_revisiones_validas(dsn: str, tenant_id: str, anio: int, mes: int) -> int:
    """Deja el mes de prueba LISTO y con segunda revisión completa en Auditoría.

    Para el escenario de cierre de esta suite se aceptan manualmente con motivo
    las facturas que estaban en EXCEPCION y se confirman con una persona
    distinta; luego se guardan la auditoría del sistema y la confirmación
    vigentes con sus huellas reales.
    """
    import json
    import psycopg
    from psycopg.rows import dict_row
    from datetime import date as _date
    from uuid import uuid4

    import paneles
    import segunda_revision

    inicio = _date(anio, mes, 1)
    fin = _date(anio + 1, 1, 1) if mes == 12 else _date(anio, mes + 1, 1)
    marcadas = 0
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        usuarios = con.execute(
            "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s ORDER BY creado_en",
            (tenant_id,),
        ).fetchall()
        if not usuarios:
            return 0
        primera = usuarios[0]
        segunda = usuarios[1] if len(usuarios) > 1 else usuarios[0]
        facturas = con.execute(
            "SELECT f.* FROM facturas f WHERE f.tenant_id = %s AND f.fecha >= %s AND f.fecha < %s "
            " AND NOT EXISTS (SELECT 1 FROM flujo_segunda_revision sr WHERE sr.tenant_id = f.tenant_id "
            "                   AND sr.factura_id = f.id AND sr.estado = 'vigente') "
            "ORDER BY f.fecha, f.uuid_cfdi",
            (tenant_id, inicio, fin),
        ).fetchall()
        for factura in facturas:
            factura = dict(factura)
            auto = paneles.auditoria_automatica(con, tenant_id, factura["id"])
            ajustes = paneles.ajustes_vigentes(con, tenant_id, factura["id"])
            regreso = paneles.regreso_vigente(con, tenant_id, factura["id"])
            efectivo = paneles.resultado_efectivo(
                auto, ajustes, estatus_sat=factura.get("estatus_sat"), regreso=regreso,
                version_factura=factura.get("xml_hash"),
            )
            if efectivo.get("estado") != "LISTO" or regreso or efectivo.get("fuente_estado") == "revision":
                # Aceptación manual LISTO de la primera revisión para el escenario
                # de cierre: la foto de bloqueos incluye los actuales para que la
                # aceptación corresponda a esta versión.
                bloqueos = [
                    h for h in paneles.hallazgos_con_vigencia(auto, factura.get("estatus_sat"))
                    if h.get("gravedad") == "BLOQUEO"
                ]
                snapshot = {
                    "auditoria_id": (auto or {}).get("auditoria_id"),
                    "estado": (auto or {}).get("estado"),
                    "cuenta": (auto or {}).get("cuenta"),
                    "ejecutada_en": (auto or {}).get("ejecutada_en"),
                    "bloqueos": len(bloqueos),
                    "alertas": (auto or {}).get("alertas") or 0,
                    "bloqueos_detalle": [
                        {"gate": h.get("gate"), "codigo": h.get("codigo"), "mensaje": h.get("mensaje"),
                         "esperado": h.get("esperado"), "encontrado": h.get("encontrado")}
                        for h in bloqueos
                    ],
                    "version_factura": factura.get("xml_hash") or "",
                }
                con.execute(
                    "UPDATE flujo_ajustes_manuales SET estado = 'reemplazado' "
                    "WHERE tenant_id = %s AND factura_id = %s AND tipo = 'resultado' AND estado = 'vigente'",
                    (tenant_id, str(factura["id"])),
                )
                con.execute(
                    "INSERT INTO flujo_ajustes_manuales "
                    "(id, tenant_id, factura_id, factura_uuid, tipo, campo, valor_anterior, valor_nuevo, "
                    " resultado_automatico, motivo, estado, creado_por, creado_en) "
                    "VALUES (%s, %s, %s, %s, 'resultado', 'estado', %s, 'LISTO', %s::jsonb, "
                    "        'ajuste de prueba para cierre', 'vigente', %s, now())",
                    (str(uuid4()), tenant_id, str(factura["id"]), factura["uuid_cfdi"],
                     efectivo.get("estado"), json.dumps(snapshot, ensure_ascii=False),
                     str(primera["id"])),
                )
                con.execute(
                    "UPDATE flujo_regresos_revision SET estado = 'revisado', revisado_por = %s, "
                    "revisado_en = now(), motivo_revision = 'revisión de prueba para cierre' "
                    "WHERE tenant_id = %s AND factura_id = %s AND estado = 'vigente'",
                    (str(primera["id"]), tenant_id, str(factura["id"])),
                )
                ajustes = paneles.ajustes_vigentes(con, tenant_id, factura["id"])
                regreso = paneles.regreso_vigente(con, tenant_id, factura["id"])
                efectivo = paneles.resultado_efectivo(
                    auto, ajustes, estatus_sat=factura.get("estatus_sat"), regreso=regreso,
                    version_factura=factura.get("xml_hash"),
                )
                if efectivo.get("estado") != "LISTO":
                    continue
            primer = segunda_revision.primer_listo(con, tenant_id, factura, auto, ajustes)
            confirmador = segunda if (primer and primer.get("usuario_id") == str(primera["id"])) else primera
            huella = segunda_revision.huella_efectiva(
                con, tenant_id, factura, automatico=auto, ajustes=ajustes, regreso=regreso
            )
            huella_fact = segunda_revision.huella_factura(factura)
            sistema_existente = con.execute(
                "SELECT id FROM flujo_segunda_revision_auditoria WHERE tenant_id = %s "
                "AND factura_id = %s AND estado = 'vigente' LIMIT 1",
                (tenant_id, str(factura["id"])),
            ).fetchone()
            if sistema_existente:
                sistema_id = sistema_existente["id"]
            else:
                sistema_id = con.execute(
                    "INSERT INTO flujo_segunda_revision_auditoria "
                    "(tenant_id, factura_id, factura_uuid, auditoria_id, version_reglas, resultado, "
                    " resultado_efectivo, hallazgos, bloqueos, huella_resultado, huella_factura, estado) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 'LISTO', '[]'::jsonb, '[]'::jsonb, %s, %s, 'vigente') "
                    "RETURNING id",
                    (tenant_id, str(factura["id"]), factura["uuid_cfdi"],
                     str((auto or {}).get("auditoria_id")) if auto else None,
                     segunda_revision.VERSION_REGLAS, (auto or {}).get("estado") or "EXCEPCION",
                     huella, huella_fact),
                ).fetchone()["id"]
            con.execute(
                "INSERT INTO flujo_segunda_revision "
                "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, otorgado_por_email, "
                " otorgado_por_nombre, motivo, huella_resultado, huella_factura, auditoria_sistema_id, "
                " sistema_version_reglas, sistema_ejecutada_en, sistema_resultado, estado) "
                "VALUES (%s, %s, %s, 'usuario', %s, %s, %s, 'segunda revisión de prueba distinta', %s, %s, %s, %s, now(), 'LISTO', 'vigente') "
                "ON CONFLICT DO NOTHING",
                (tenant_id, str(factura["id"]), factura["uuid_cfdi"], str(confirmador["id"]),
                 confirmador["email"], confirmador["nombre"], huella, huella_fact, str(sistema_id),
                 segunda_revision.VERSION_REGLAS),
            )
            marcadas += 1
        con.commit()
    return marcadas


def main() -> int:
    probar_unidad()
    probar_integracion()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s):")
        for fallo in FALLOS:
            print(" -", fallo)
        return 1
    print("Todo en verde.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
