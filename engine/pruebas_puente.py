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
        revisar(estado == 200 and hecho_local.get("veredicto") == "confirmado" and "SIN-CLASIFICAR" in hecho_local.get("motivo", ""), "sin puente, Auditoría usa su borrador local de contabilidad (SIN-CLASIFICAR)")

        estado, sync = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        revisar(estado == 200 and (sync or {}).get("resultado", {}).get("facturas_nuevas") == 2, "Contabilidad sincroniza y recibe 2 facturas nuevas de Auditoría")
        res_sync = (sync or {}).get("resultado", {})
        revisar(res_sync.get("facturas_actualizadas") == 0 and res_sync.get("conceptos", 0) >= 2, "la primera sincronización importa también los conceptos")
        with psycopg.connect(cont_dsn) as con:
            total_cont = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
            ids_antes = [fila[0] for fila in con.execute("SELECT id FROM conceptos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            factura_01 = con.execute("SELECT estatus_sat, rfc_emisor, total FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (cont_tenant, UUID_01)).fetchone()
        revisar(total_cont == 3 and factura_01 is not None and factura_01[0] == "vigente", "Contabilidad tiene sus 3 facturas: la propia (03) y las 2 de Auditoría (01 y 06)")
        revisar(len(res_sync.get("contabilidad") or []) >= 1 and (res_sync.get("contabilidad") or [{}])[0].get("pendientes", 0) >= 1, "al importar, Contabilidad prepara la cola de dudas: la factura 01 sin regla queda pendiente")
        with psycopg.connect(cont_dsn) as con:
            preguntas = con.execute("SELECT count(*) FROM preguntas_contables WHERE tenant_id = %s AND estado = 'abierta'", (cont_tenant,)).fetchone()[0]
        revisar(preguntas >= 1, "la pregunta de clasificación de la factura 01 queda en la cola")

        estado, sync2 = _http("POST", url_cont + "/api/v1/puente/sincronizar", token=tok_cont_admin, cuerpo={"anio": 2026, "mes": 11})
        res2 = (sync2 or {}).get("resultado", {})
        revisar(estado == 200 and res2.get("facturas_nuevas") == 0 and res2.get("facturas_actualizadas") == 2, "una segunda sincronización es idempotente: 0 nuevas, 2 actualizadas")
        with psycopg.connect(cont_dsn) as con:
            ids_despues = [fila[0] for fila in con.execute("SELECT id FROM conceptos WHERE tenant_id = %s ORDER BY id", (cont_tenant,)).fetchall()]
            total_cont2 = con.execute("SELECT count(*) FROM facturas WHERE tenant_id = %s", (cont_tenant,)).fetchone()[0]
        revisar(ids_antes == ids_despues and total_cont2 == 3, "la sincronización repetida conserva los ids de conceptos (no rompe preguntas ni clasificaciones) y no duplica facturas")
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
        with psycopg.connect(aud_dsn) as con:
            filas_puente = con.execute("SELECT factura_uuid, base_centavos FROM puente_contabilidad WHERE tenant_id = %s ORDER BY factura_uuid", (aud_tenant,)).fetchall()
        base_por_uuid = {str(f[0]): int(f[1]) for f in filas_puente}
        revisar(base_por_uuid.get(UUID_01) == 100000 and base_por_uuid.get(UUID_06) == -100000, "la base con signo de la nota de crédito (06) llega negativa y la de la factura 01 positiva, al centavo")

        estado, exp01 = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho = next((h for h in (exp01 or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho.get("veredicto") == "confirmado" and "servicio de Contabilidad" in hecho.get("motivo", ""), "la verdad de Auditoría confirma la base con la contabilidad recibida del puente")
        revisar(any(e.get("origen") == "puente_contabilidad" for e in hecho.get("evidencia", [])), "la evidencia del hecho contabilidad dice que viene del puente")
        estado, exp06 = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_06}", token=tok_aud_admin)
        hecho06 = next((h for h in (exp06 or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho06.get("veredicto") == "confirmado", "la nota de crédito también confirma su base negativa contra la contabilidad")

        _sql(aud_dsn, "UPDATE puente_contabilidad SET base_centavos = base_centavos + 100 WHERE tenant_id = %s AND factura_uuid = %s", (aud_tenant, UUID_01))
        estado, exp01_mal = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_mal = next((h for h in (exp01_mal or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_mal.get("veredicto") == "contradicho" and hecho_mal.get("causante") == "sistema" and "diferencia 1.00" in hecho_mal.get("motivo", ""), "si la contabilidad registra un peso distinto, la verdad lo marca contradicción del sistema con la diferencia")
        revisar((exp01_mal or {}).get("veredicto") == "con_contradicciones", "el expediente completo queda con contradicciones")

        # Corregir en Contabilidad (re-sincronizar) restaura la base y la verdad.
        estado, sync_cont2 = _http("POST", url_aud + "/api/v1/puente/sincronizar", token=tok_aud_admin, cuerpo={"anio": 2026, "mes": 11})
        estado, exp01_ok = _http("GET", url_aud + f"/api/v1/verdad/facturas/{UUID_01}", token=tok_aud_admin)
        hecho_ok = next((h for h in (exp01_ok or {}).get("hechos", []) if h["clave"] == "contabilidad"), {})
        revisar(hecho_ok.get("veredicto") == "confirmado" and (exp01_ok or {}).get("veredicto") != "con_contradicciones", "al resincronizar la contabilidad corregida, la contradicción desaparece sola")

        estado, estado_puente = _http("GET", url_aud + "/api/v1/puente/estado", token=tok_aud_admin)
        conexiones = (estado_puente or {}).get("conexiones", [])
        revisar(estado == 200 and len(conexiones) == 1 and conexiones[0].get("servicio_remoto") == "contabilidad" and conexiones[0].get("sincronizado_en") is not None and conexiones[0].get("ultimo_resultado"), "el estado del puente conserva la fecha y el resultado de la última sincronización")
        revisar(all("token" not in c for c in conexiones), "la conexión nunca devuelve el token guardado")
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
            _limpiar(cont_dsn)
        shutil.rmtree(tmp, ignore_errors=True)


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
