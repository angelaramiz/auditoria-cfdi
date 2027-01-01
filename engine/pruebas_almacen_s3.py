"""Pruebas del almacén de originales en un bucket privado (protocolo S3).

Siempre corre contra un servidor simulado, para provocar cortes y respuestas
raras. Si están ``AUDITORIA_PRUEBA_S3_ENDPOINT``, ``_REGION``, ``_BUCKET``,
``_ACCESS_KEY_ID`` y ``_SECRET_ACCESS_KEY`` repite lo esencial contra un servidor
real desechable (Supabase Storage o MinIO). Con ``DATABASE_URL`` prueba también
la carga, los canales y las pólizas. Sólo datos inventados.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOTOR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(MOTOR))

import almacen  # noqa: E402
import almacen_s3  # noqa: E402
import subir_originales  # noqa: E402

FALLOS: list[str] = []
SECRETO = "secreto-que-no-debe-verse"
LLAVE = "llave-que-no-debe-verse"
VARIABLES = ("ENDPOINT", "REGION", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "MAX_MB")


def revisar(condicion: bool, texto: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + texto)
    if not condicion:
        FALLOS.append(texto)


def lanza(tipo, funcion, *args, **kwargs):
    try:
        funcion(*args, **kwargs)
    except tipo as error:
        return error
    except Exception as error:  # noqa: BLE001
        print(f"        lanzó {type(error).__name__}: {error}")
    return None


class Servidor(BaseHTTPRequestHandler):
    """Lo mínimo de S3, con fallas a pedido."""

    protocol_version = "HTTP/1.1"
    objetos: dict[str, bytes] = {}
    fallas: list = []  # (estado, código), "corte" o "altera", una por petición
    siempre = None
    publico = False
    vistas: list[tuple] = []

    def log_message(self, *_):
        pass

    def _responder(self, estado: int, cuerpo: bytes = b"") -> None:
        self.send_response(estado)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _atender(self) -> None:
        datos = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        firmada = "authorization" in self.headers
        Servidor.vistas.append((self.command, self.path, firmada, self.client_address))
        falla = Servidor.siempre or (Servidor.fallas.pop(0) if Servidor.fallas else None)
        if falla == "corte":
            self.close_connection = True
            self.connection.close()
            return
        if isinstance(falla, tuple):
            self._responder(falla[0], f"<Error><Code>{falla[1]}</Code></Error>".encode() if falla[1] else b"")
            return
        if not firmada and not Servidor.publico:
            self._responder(403, b"<Error><Code>AccessDenied</Code></Error>")
        elif self.command == "PUT":
            if hashlib.sha256(datos).hexdigest() != self.headers["x-amz-content-sha256"]:
                self._responder(400, b"<Error><Code>XAmzContentSHA256Mismatch</Code></Error>")
                return
            Servidor.objetos[self.path] = datos + (b"!" if falla == "altera" else b"")
            self._responder(200)
        elif self.path in Servidor.objetos:
            self._responder(200, Servidor.objetos[self.path])
        else:
            self._responder(404, b"<Error><Code>NoSuchKey</Code></Error>")

    do_GET = do_PUT = _atender


def configurar(**valores: str) -> None:
    os.environ["AUDITORIA_ALMACEN"] = "s3"
    for nombre in VARIABLES:
        os.environ.pop(f"AUDITORIA_S3_{nombre}", None)
    for nombre, valor in valores.items():
        os.environ[f"AUDITORIA_S3_{nombre}"] = valor
    almacen_s3._caido_hasta = 0.0
    almacen_s3._publicos.clear()


def limpiar(siempre=None, fallas=()) -> None:
    Servidor.siempre, Servidor.fallas, Servidor.publico, Servidor.vistas = siempre, list(fallas), False, []
    almacen_s3._caido_hasta = 0.0


def probar_configuracion(base: dict) -> None:
    print("Configuración")
    configurar()
    error = lanza(almacen.ErrorAlmacen, almacen.comprobar_configuracion)
    revisar(error is not None and "AUDITORIA_S3_BUCKET" in str(error), "sin variables dice cuáles faltan")
    for texto, cambio in (
        ("http sin cifrar hacia fuera", {"ENDPOINT": "http://ejemplo.invalid/storage/v1/s3"}),
        ("usuario dentro de la dirección", {"ENDPOINT": "https://a:b@ejemplo.invalid/s3"}),
        ("puerto inválido", {"ENDPOINT": "https://ejemplo.invalid:abc/s3"}),
        ("bucket con ruta", {"BUCKET": "originales/../otro"}),
    ):
        configurar(**{**base, **cambio})
        revisar(lanza(almacen.ErrorAlmacen, almacen.comprobar_configuracion) is not None, f"se rechaza {texto}")
    configurar(**base)
    revisar(SECRETO not in repr(almacen_s3.configuracion()) and LLAVE not in repr(almacen_s3.configuracion()),
            "la configuración no muestra sus llaves")
    revisar(almacen.maximo_bytes() == 50 * 1024 * 1024 and almacen.texto_maximo().endswith("50 MB."),
            "el tope baja a 50 MB con el almacén externo")
    os.environ["AUDITORIA_S3_MAX_MB"] = "1"
    revisar(lanza(ValueError, almacen.guardar, "e", "t", "g.xml", b"x" * (1024 * 1024 + 1)) is not None,
            "un archivo mayor al tope se rechaza con ValueError")
    entorno = {**os.environ, "DATABASE_URL": "postgresql://nadie@127.0.0.1:1/nada"}
    entorno.pop("AUDITORIA_S3_BUCKET")
    salida = subprocess.run([sys.executable, str(MOTOR / "arranque.py"), "api"], env=entorno,
                            capture_output=True, text=True, timeout=30)
    revisar(salida.returncode != 0 and "AUDITORIA_S3_BUCKET" in salida.stderr and SECRETO not in salida.stderr,
            "mal configurado, el servicio no arranca y no muestra llaves")


def probar_contrato(titulo: str) -> None:
    """Lo que debe cumplir cualquier servidor, simulado o real."""
    print(titulo)
    empresa, trabajo = str(uuid.uuid4()), str(uuid.uuid4())
    datos = b"<original inventado='\xc3\xb1'/>"
    sha = hashlib.sha256(datos).hexdigest()
    meta = almacen.guardar(empresa, trabajo, "Factura de ñandú (1)+~.xml", datos)
    ruta = meta["ruta_relativa"]
    revisar(ruta.startswith(f"{empresa}/{trabajo}/"), "la ruta empieza por la empresa")
    revisar(almacen.leer(ruta, sha) == datos, "se lee lo que se guardó, con su huella")
    with almacen.como_archivo(ruta, sha) as archivo:
        revisar(archivo.read_bytes() == datos and archivo.suffix == ".xml", "se abre como archivo temporal")
    revisar(not archivo.exists(), "el archivo temporal no se queda en el disco")
    revisar(almacen.reponer(empresa, ruta, sha, datos) is False, "un original íntegro no se reescribe")
    revisar(lanza(ValueError, almacen.reponer, str(uuid.uuid4()), ruta, sha, datos) is not None,
            "una empresa no repone archivos de otra")
    almacen._deposito().escribir(ruta, b"otro")
    revisar(lanza(almacen.ArchivoAlterado, almacen.leer, ruta, sha) is not None, "un original cambiado se distingue")
    revisar(almacen.reponer(empresa, ruta, sha, datos) is True and almacen.leer(ruta, sha) == datos,
            "un original cambiado se repone")
    perdido = f"{empresa}/{uuid.uuid4()}/perdido.xml"
    revisar(lanza(almacen.ArchivoAusente, almacen.leer, perdido) is not None, "un original perdido se distingue")
    revisar(almacen.reponer(empresa, perdido, sha, datos) is True and almacen.leer(perdido, sha) == datos,
            "un original perdido se repone")
    for mala in ("../fuera.xml", "a/../../b", "/etc/passwd", "a//b", ".."):
        if lanza(ValueError, almacen.leer, mala) is None:
            revisar(False, f"no se lee fuera del almacén: {mala}")
            break
    else:
        revisar(True, "no se lee fuera del almacén")
    vacio = almacen.guardar(empresa, str(uuid.uuid4()), "vacio.xml", b"")
    revisar(almacen.leer(vacio["ruta_relativa"], vacio["sha256"]) == b"", "un archivo vacío no rompe la firma")
    revisar(lanza(Exception, almacen_s3.DepositoS3().comprobar) is None, "la comprobación pasa con el bucket privado")
    bucket = os.environ["AUDITORIA_S3_BUCKET"]
    os.environ["AUDITORIA_S3_SECRET_ACCESS_KEY"] += "x"
    try:
        if titulo.startswith("Servidor real"):
            error = lanza(almacen.ErrorAlmacen, almacen.leer, ruta)
            revisar(error is not None and "respuesta 403" in str(error), "con otra llave no se puede leer")
            os.environ["AUDITORIA_S3_SECRET_ACCESS_KEY"] = os.environ["AUDITORIA_S3_SECRET_ACCESS_KEY"][:-1]
            os.environ["AUDITORIA_S3_BUCKET"] = "no-existe"
            error = lanza(almacen.ErrorAlmacen, almacen.leer, ruta)
            revisar(error is not None, "un bucket que no existe no se confunde con un original perdido")
    finally:
        os.environ["AUDITORIA_S3_BUCKET"] = bucket


def probar_real(reales: dict) -> None:
    configurar(**reales)
    probar_contrato("Servidor real")
    configurar(**reales)
    grande = os.urandom(1024) * (50 * 1024)
    inicio = time.monotonic()
    meta = almacen.guardar(str(uuid.uuid4()), str(uuid.uuid4()), "tope.zip", grande)
    revisar(almacen.leer(meta["ruta_relativa"], meta["sha256"]) == grande,
            f"50 MB exactos se guardan y se leen ({time.monotonic() - inicio:.1f} s)")
    revisar(lanza(ValueError, almacen.guardar, "e", "t", "x.zip", grande + b"1") is not None,
            "50 MB y un byte se rechazan antes de enviarlos")
    os.environ["AUDITORIA_S3_MAX_MB"] = "60"
    error = lanza(ValueError, almacen.guardar, str(uuid.uuid4()), str(uuid.uuid4()), "x.zip", grande + b"1")
    revisar(error is not None and "máximo" in str(error), "si el servicio lo rechaza por tamaño, el aviso es claro")
    configurar(**reales)
    inicio = time.monotonic()
    for _ in range(100):
        almacen.guardar(str(uuid.uuid4()), str(uuid.uuid4()), "a.xml", b"<a/>" * 1000)
    print(f"        100 XML guardados y verificados en {time.monotonic() - inicio:.1f} s")
    abierto = os.environ.get("AUDITORIA_PRUEBA_S3_BUCKET_PUBLICO")
    if abierto:
        os.environ["AUDITORIA_S3_BUCKET"] = abierto
        error = lanza(almacen.ErrorAlmacen, almacen_s3.DepositoS3().comprobar)
        revisar(error is not None and "PÚBLICO" in str(error), "un bucket público se detecta")


def probar_fallas(base: dict) -> None:
    print("Cortes y respuestas raras")
    configurar(**base)
    almacen_s3.PAUSAS_REINTENTO = (0.01, 0.01)
    limpiar(fallas=["corte", (503, "SlowDown")])
    meta = almacen.guardar("e", "t1", "a.xml", b"uno")
    revisar(almacen.leer(meta["ruta_relativa"], meta["sha256"]) == b"uno", "un corte y un 503 se reintentan solos")
    limpiar()
    for i in range(5):
        almacen.guardar("e", f"k{i}", "a.xml", b"uno")
    revisar(len({v[3] for v in Servidor.vistas}) == 1 and len(Servidor.vistas) == 10,
            "un lote usa una sola conexión y verifica cada guardado")
    limpiar(fallas=["altera"])
    error = lanza(almacen.ErrorAlmacen, almacen.guardar, "e", "t2", "a.xml", b"uno")
    revisar(error is not None and "no quedó igual" in str(error), "si lo guardado no coincide, no cuenta como guardado")
    for falla, texto in (((403, "AccessDenied"), "sin permiso"), ((404, "NoSuchBucket"), "sin bucket"), ((404, ""), "404 sin código")):
        limpiar(siempre=falla)
        error = lanza(almacen.ErrorAlmacen, almacen.leer, "e/t1/a.xml")
        revisar(error is not None and not isinstance(error, FileNotFoundError) and len(Servidor.vistas) == 1,
                f"{texto}: es falla del almacén, no un original perdido")
    limpiar(siempre=(413, "EntityTooLarge"))
    revisar(lanza(ValueError, almacen.guardar, "e", "t3", "a.xml", b"uno") is not None, "413 se informa como archivo grande")
    limpiar(siempre="corte")
    error = lanza(almacen.ErrorAlmacen, almacen.leer, "e/t1/a.xml")
    intentos = len(Servidor.vistas)
    revisar(error is not None and intentos == 3, "si no responde, se rinde al tercer intento")
    revisar(SECRETO not in str(error) and LLAVE not in str(error), "el error no muestra llaves")
    limpio = almacen_s3._caido_hasta
    for _ in range(50):
        lanza(almacen.ErrorAlmacen, almacen.leer, "e/t1/a.xml")
    revisar(len(Servidor.vistas) == intentos and limpio > 0, "caído, no insiste por cada archivo")
    limpiar()
    revisar(almacen.leer("e/t1/a.xml") == b"uno", "al volver, se lee de nuevo")
    Servidor.publico = True
    error = lanza(almacen.ErrorAlmacen, almacen_s3.DepositoS3().comprobar)
    revisar(error is not None and "PÚBLICO" in str(error), "un bucket público se rechaza en la comprobación")
    vistas = len(Servidor.objetos)
    error = lanza(almacen.ErrorAlmacen, almacen.guardar, "emp-p", "t", "a.xml", b"<a/>")
    revisar(error is not None and "PÚBLICO" in str(error) and len(Servidor.objetos) == vistas,
            "mientras el bucket sea público no se guarda ningún original")
    Servidor.publico = False
    almacen_s3.DepositoS3().comprobar()
    revisar(lanza(Exception, almacen.guardar, "emp-p", "t", "a.xml", b"<a/>") is None,
            "al volverlo privado y comprobarlo, se guarda otra vez")
    limpiar()
    avisos: list[int] = []
    almacen.al_usar(lambda: avisos.append(1))
    almacen.guardar("e", "t4", "a.xml", b"uno")
    otro = threading.Thread(target=almacen.guardar, args=("e", "t5", "a.xml", b"uno"))
    otro.start()
    otro.join()
    almacen.al_usar(None)
    revisar(len(avisos) == 1, "el worker da señales de vida al guardar; otro hilo no las da por él")


def probar_subida(base: dict) -> None:
    print("Subir originales del disco")
    configurar(**base)
    limpiar()
    Servidor.objetos.clear()
    with tempfile.TemporaryDirectory() as carpeta:
        raiz = pathlib.Path(carpeta)
        anterior = os.environ.get("AUDITORIA_ARCHIVOS")
        os.environ["AUDITORIA_ARCHIVOS"] = carpeta
        try:
            empresa = str(uuid.uuid4())
            claves = [f"{empresa}/{uuid.uuid4()}/f{i}.xml" for i in range(3)]
            for i, clave in enumerate(claves):
                (raiz / clave).parent.mkdir(parents=True)
                (raiz / clave).write_bytes(f"original {i}".encode())
            (raiz / claves[0]).with_name(".parcial-x").write_bytes(b"a medias")
            (raiz / empresa / "otra" ).mkdir()
            (raiz / empresa / "otra" / "suelto.txt").write_bytes(b"ajeno")
            (raiz / claves[0]).with_name("enlace.xml").symlink_to("/etc/hostname")
            almacen_s3.DepositoS3().escribir(claves[2], b"distinto")
            antes = sorted(p.relative_to(raiz) for p in raiz.rglob("*"))
            resumen = subir_originales.subir()
            revisar(resumen["por_subir"] == 2 and len(Servidor.objetos) == 1, "sin --aplicar sólo informa")
            resumen = subir_originales.subir(aplicar=True)
            revisar(resumen["subidos"] == 2 and resumen["distintos"] == [claves[2]] and not resumen["fallidos"],
                    "sube lo que falta y reporta el que es distinto")
            revisar(almacen.leer(claves[0]) == b"original 0" and almacen.leer(claves[2]) == b"distinto",
                    "no pisa lo que ya estaba")
            revisar(len(Servidor.objetos) == 3, "no sube parciales, enlaces ni archivos ajenos")
            resumen = subir_originales.subir(aplicar=True)
            revisar(resumen["subidos"] == 0 and resumen["ya_estaban"] == 2, "repetirlo no cambia nada")
            revisar(antes == sorted(p.relative_to(raiz) for p in raiz.rglob("*")), "el disco queda igual")
            nueva = f"{empresa}/{uuid.uuid4()}/nuevo.xml"
            (raiz / nueva).parent.mkdir()
            (raiz / nueva).write_bytes(b"nuevo")
            Servidor.publico = True
            with contextlib.redirect_stderr(io.StringIO()) as aviso:
                subir_originales.iniciar_en_hilo().join(20)
            revisar("PÚBLICO" in aviso.getvalue() and not any(nueva in k for k in Servidor.objetos),
                    "al arrancar, con el bucket público avisa y no sube nada")
            limpiar()
            with contextlib.redirect_stdout(io.StringIO()):
                subir_originales.iniciar_en_hilo().join(20)
            revisar(almacen.leer(nueva) == b"nuevo", "al arrancar sube lo pendiente")
            os.environ["AUDITORIA_ALMACEN"] = "local"
            revisar(subir_originales.iniciar_en_hilo() is None, "con el disco como almacén no hace nada")
        finally:
            os.environ["AUDITORIA_ARCHIVOS"] = anterior or ""
            if anterior is None:
                os.environ.pop("AUDITORIA_ARCHIVOS")


def probar_con_base(base: dict) -> None:
    import psycopg
    from psycopg.rows import dict_row

    import contrato_ingesta
    import polizas_contables

    print("Con base de datos")
    configurar(**base)
    limpiar()
    dsn = os.environ["DATABASE_URL"]
    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = 'ALS3240516A1'")
        empresa = str(con.execute(
            "INSERT INTO tenants (rfc, nombre) VALUES ('ALS3240516A1', 'Empresa de prueba') RETURNING id"
        ).fetchone()[0])
    datos = b"<inventado/>"
    eventos: list[str] = []

    def conectar():
        con = psycopg.connect(dsn, row_factory=dict_row)
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
        return con

    def recibir(con, contenido=datos):
        return contrato_ingesta.recibir_archivo(
            con, empresa, "a.xml", contenido, origen="api", bitacora=lambda c, t, u, evento, d: eventos.append(evento))

    try:
        with conectar() as con:
            trabajo = recibir(con)["trabajo"]["id"]
            ruta = con.execute("SELECT parametros->>'ruta_relativa' AS r FROM trabajos WHERE id = %s", (trabajo,)).fetchone()["r"]
        objeto = next(k for k in Servidor.objetos if k.endswith(ruta))
        del Servidor.objetos[objeto]
        with conectar() as con:
            dup = recibir(con)
        revisar(dup["duplicado"] and dup.get("original_repuesto") is True and Servidor.objetos[objeto] == datos,
                "el duplicado de un original perdido lo repone en el bucket")
        with conectar() as con:
            con.execute("UPDATE trabajos SET estado = 'fallido' WHERE id = %s", (trabajo,))
            imp = con.execute(
                "INSERT INTO importaciones (tenant_id, origen) VALUES (%s, 'prueba') RETURNING id", (empresa,)
            ).fetchone()["id"]
            con.execute(
                "INSERT INTO importacion_archivos (tenant_id, importacion_id, nombre, sha256, estado) "
                "VALUES (%s, %s, 'a.xml', %s, 'importado')",
                (empresa, imp, hashlib.sha256(datos).hexdigest()))
        del Servidor.objetos[objeto]
        with conectar() as con:
            dup = recibir(con)
        revisar(dup.get("via") == "importacion" and dup.get("original_repuesto") is True and objeto in Servidor.objetos,
                "también lo repone si ya se importó y su trabajo quedó fallido")
        limpiar(siempre="corte")
        with conectar() as con:
            revisar(lanza(almacen.ErrorAlmacen, recibir, con, b"<otro/>") is not None, "con el almacén caído no se encola")
            con.rollback()
        with conectar() as con:
            n = con.execute("SELECT count(*) AS n FROM trabajos").fetchone()["n"]
            revisar(n == 1, "y no queda un trabajo sin su original")
            comp = {"id": str(uuid.uuid4()), "uuid_rep": str(uuid.uuid4()), "fechas_pago": None}
            almacen_s3._caido_hasta = 0.0
            error = lanza(polizas_contables.ErrorContabilidad, polizas_contables._fechas_pago_complemento, con, empresa, comp, [])
            revisar(error is not None and "no responde" in str(error), "las pólizas no culpan al archivo si el almacén no responde")

        limpiar()
        probar_api(empresa, dsn)
    finally:
        limpiar()
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE id = %s", (empresa,))


def probar_api(empresa: str, dsn: str) -> None:
    """Subida manual y canal con el almacén lento o caído."""
    from contextlib import contextmanager

    import httpx
    import psycopg
    from fastapi import FastAPI
    from psycopg.rows import dict_row

    import api_negocio

    @contextmanager
    def conexion(_tenant):
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
            yield con

    async def sesion() -> dict:
        return {"tenant_id": empresa, "usuario_id": None, "rol": "administrador"}

    app = FastAPI()
    for enrutador in api_negocio.crear_router(conexion, lambda *a: None, sesion):
        app.include_router(enrutador)

    @app.get("/libre")
    async def libre() -> dict:
        return {}

    async def correr():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://prueba") as cliente:
            bien = await cliente.post("/api/v1/archivos", files={"archivo": ("b.xml", b"<b/>")})
            original = almacen.guardar
            almacen.guardar = lambda *a: (time.sleep(1.0), original(*a))[1]
            try:
                tarea = asyncio.create_task(cliente.post("/api/v1/archivos", files={"archivo": ("c.xml", b"<c/>")}))
                await asyncio.sleep(0.2)
                inicio = time.monotonic()
                await cliente.get("/libre")
                espera = time.monotonic() - inicio
                await tarea
            finally:
                almacen.guardar = original
            os.environ["AUDITORIA_S3_MAX_MB"] = "1"
            grande = await cliente.post("/api/v1/archivos", files={"archivo": ("d.zip", b"x" * (1024 * 1024 + 1))})
            os.environ.pop("AUDITORIA_S3_MAX_MB")
            limpiar(siempre="corte")
            caido = await cliente.post("/api/v1/archivos", files={"archivo": ("e.xml", b"<e/>")})
            return bien, espera, grande, caido

    bien, espera, grande, caido = asyncio.run(correr())
    revisar(bien.status_code == 202, f"la subida manual guarda en el bucket ({bien.status_code})")
    revisar(espera < 0.5, "guardar despacio no detiene a los demás usuarios")
    revisar(grande.status_code == 413 and "1 MB" in grande.json()["detail"], "el rechazo por tamaño dice el máximo")
    revisar(caido.status_code == 503 and "no se importó nada" in caido.json()["detail"], "con el almacén caído responde 503 y lo explica")


def main() -> int:
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    base = {
        "ENDPOINT": f"http://127.0.0.1:{servidor.server_port}/storage/v1/s3", "REGION": "local",
        "BUCKET": "originales", "ACCESS_KEY_ID": LLAVE, "SECRET_ACCESS_KEY": SECRETO,
    }
    guardado = {k: v for k, v in os.environ.items() if k.startswith(("AUDITORIA_S3_", "AUDITORIA_ALMACEN"))}
    try:
        probar_configuracion(base)
        configurar(**base)
        limpiar()
        probar_contrato("Servidor simulado")
        probar_fallas(base)
        probar_subida(base)
        if os.environ.get("DATABASE_URL"):
            probar_con_base(base)
        else:
            print("Sin DATABASE_URL: se omite la parte con base.")
        reales = {n: os.environ.get(f"AUDITORIA_PRUEBA_S3_{n}", "") for n in VARIABLES[:5]}
        if all(reales.values()):
            probar_real(reales)
        else:
            print("Sin AUDITORIA_PRUEBA_S3_*: se omite el servidor real.")
    finally:
        for k in [k for k in os.environ if k.startswith(("AUDITORIA_S3_", "AUDITORIA_ALMACEN"))]:
            os.environ.pop(k)
        os.environ.update(guardado)
        servidor.shutdown()
    print(json.dumps({"fallos": FALLOS}, ensure_ascii=False) if FALLOS else "\nAlmacén S3 verificado")
    return 1 if FALLOS else 0


if __name__ == "__main__":
    raise SystemExit(main())
