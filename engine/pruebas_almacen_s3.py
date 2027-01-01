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
    anonimo = None  # (estado, código) sólo para quien llega sin llaves
    demora = 0.0
    candado = threading.Lock()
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
        time.sleep(Servidor.demora)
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
        if not firmada and Servidor.anonimo:
            self._responder(Servidor.anonimo[0], f"<Error><Code>{Servidor.anonimo[1]}</Code></Error>".encode())
        elif not firmada and not Servidor.publico:
            self._responder(403, b"<Error><Code>AccessDenied</Code></Error>")
        elif self.command == "PUT":
            if hashlib.sha256(datos).hexdigest() != self.headers["x-amz-content-sha256"]:
                self._responder(400, b"<Error><Code>XAmzContentSHA256Mismatch</Code></Error>")
                return
            with Servidor.candado:
                existe = self.headers.get("if-none-match") == "*" and self.path in Servidor.objetos
                if not existe:
                    Servidor.objetos[self.path] = datos + (b"!" if falla == "altera" else b"")
            self._responder(412, b"<Error><Code>PreconditionFailed</Code></Error>") if existe else self._responder(200)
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
    almacen_s3._verificados.clear()


def limpiar(siempre=None, fallas=()) -> None:
    Servidor.siempre, Servidor.fallas, Servidor.publico, Servidor.vistas = siempre, list(fallas), False, []
    Servidor.anonimo, Servidor.demora = None, 0.0
    almacen_s3._caido_hasta = 0.0


def configurar_listo(valores: dict) -> None:
    """Configura el almacén y pasa la comprobación, como al arrancar el servicio."""
    configurar(**valores)
    limpiar()
    almacen_s3.DepositoS3().comprobar()
    limpiar()


def esperar(condicion, segundos: float = 15.0) -> bool:
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.05)
    return bool(condicion())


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
        ("llave partida en dos líneas", {"ACCESS_KEY_ID": LLAVE + "\nx"}),
        ("secreto con espacios", {"SECRET_ACCESS_KEY": SECRETO + " x"}),
    ):
        configurar(**{**base, **cambio})
        error = lanza(almacen.ErrorAlmacen, almacen.comprobar_configuracion)
        revisar(error is not None and SECRETO not in str(error) and LLAVE not in str(error), f"se rechaza {texto}")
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
                            capture_output=True, text=True, timeout=90)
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
    configurar_listo(reales)
    probar_contrato("Servidor real")
    configurar_listo(reales)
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
    os.environ.pop("AUDITORIA_S3_MAX_MB")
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
    almacen_s3.PAUSAS_REINTENTO = (0.01, 0.01)
    configurar_listo(base)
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
    configurar_listo(base)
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
            probar_vigilante(nueva)
            probar_carrera(raiz, empresa)
            os.environ["AUDITORIA_ALMACEN"] = "local"
            revisar(subir_originales.iniciar_en_hilo() is None and subir_originales.listo(),
                    "con el disco como almacén no hace nada y el worker no espera")
        finally:
            os.environ["AUDITORIA_ARCHIVOS"] = anterior or ""
            if anterior is None:
                os.environ.pop("AUDITORIA_ARCHIVOS")


def probar_vigilante(nueva: str) -> None:
    """El hilo de arranque insiste hasta que el bucket sea privado y responda."""
    subir_originales.REINTENTO = subir_originales.REVISION = 0.1
    subir_originales._subido.clear()
    configurar(**{n: os.environ[f"AUDITORIA_S3_{n}"] for n in VARIABLES[:5]})
    limpiar()
    Servidor.publico = True
    with contextlib.redirect_stderr(io.StringIO()) as aviso, contextlib.redirect_stdout(io.StringIO()):
        hilo = subir_originales.iniciar_en_hilo()
        revisar(subir_originales.iniciar_en_hilo() is hilo, "llamarlo dos veces no crea otro hilo")
        revisar(esperar(lambda: "PÚBLICO" in aviso.getvalue()) and not any(nueva in k for k in Servidor.objetos)
                and not subir_originales.listo(), "al arrancar, con el bucket público avisa y no sube nada")
        time.sleep(0.5)
        revisar(aviso.getvalue().count("PÚBLICO") == 1, "el mismo aviso no se repite en cada intento")
        Servidor.publico, Servidor.siempre = False, "corte"
        time.sleep(0.5)
        revisar(hilo.is_alive() and not subir_originales.listo(), "si el almacén no responde, sigue intentando")
        limpiar()
        almacen_s3.PAUSA_CAIDO = 0.1
        revisar(esperar(subir_originales.listo) and almacen.leer(nueva) == b"nuevo",
                "cuando responde y es privado, sube lo pendiente sin reiniciar")
        Servidor.publico = True
        revisar(esperar(lambda: lanza(almacen.ErrorAlmacen, almacen.guardar, "emp-v", "t", "a.xml", b"<a/>") is not None),
                "si el bucket se vuelve público, la revisión periódica bloquea los guardados")
        limpiar()
        revisar(esperar(lambda: almacen_s3.DepositoS3().verificado()), "y los permite al volver a ser privado")
        os.environ["AUDITORIA_ALMACEN"] = "local"
        hilo.join(5)
        os.environ["AUDITORIA_ALMACEN"] = "s3"
    revisar(not hilo.is_alive(), "el hilo termina si el almacén deja de ser externo")
    almacen_s3.PAUSA_CAIDO = 15.0


def probar_carrera(raiz: pathlib.Path, empresa: str) -> None:
    """Dos procesos suben a la vez contenidos distintos con la misma clave."""
    limpiar()
    almacen_s3.DepositoS3().comprobar()
    Servidor.objetos.clear()
    trabajo = str(uuid.uuid4())
    clave = f"{empresa}/{trabajo}/carrera.xml"
    carpetas, resumenes, original = {}, {}, almacen.carpeta_local
    for nombre in ("uno", "dos"):
        carpetas[nombre] = raiz / nombre
        (carpetas[nombre] / clave).parent.mkdir(parents=True)
        (carpetas[nombre] / clave).write_bytes(nombre.encode())
    almacen.carpeta_local = lambda: carpetas[threading.current_thread().name]
    barrera = threading.Barrier(2)
    leer = almacen_s3.DepositoS3.leer

    def leer_juntos(self, pedida):
        try:
            return leer(self, pedida)
        except almacen.ArchivoAusente:
            with contextlib.suppress(threading.BrokenBarrierError):
                barrera.wait(5)  # los dos ya vieron que no existía
            raise

    almacen_s3.DepositoS3.leer = leer_juntos
    try:
        hilos = [threading.Thread(target=lambda n=n: resumenes.update({n: subir_originales.subir(aplicar=True)}), name=n)
                 for n in carpetas]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(20)
    finally:
        almacen.carpeta_local, almacen_s3.DepositoS3.leer = original, leer
    gana = [n for n, x in resumenes.items() if x["subidos"] == 1]
    pierde = [n for n, x in resumenes.items() if x["distintos"] == [clave]]
    revisar(len(gana) == 1 and len(pierde) == 1 and almacen.leer(clave) == gana[0].encode(),
            "dos subidas a la vez con la misma clave: una escribe y la otra lo reporta como distinto")


def probar_privacidad(base: dict) -> None:
    print("Nada se guarda sin comprobar que el bucket es privado")
    guardar = lambda: lanza(almacen.ErrorAlmacen, almacen.guardar, "emp-x", str(uuid.uuid4()), "a.xml", b"<a/>")  # noqa: E731
    comprobar = lambda: lanza(almacen.ErrorAlmacen, almacen_s3.DepositoS3().comprobar)  # noqa: E731
    configurar(**base)
    limpiar()
    Servidor.objetos.clear()
    revisar(guardar() is not None and not Servidor.objetos and not Servidor.vistas,
            "antes de la primera comprobación se rechaza sin enviar nada")
    Servidor.publico = True
    error = comprobar()
    revisar(error is not None and "PÚBLICO" in str(error) and not Servidor.objetos,
            "con el bucket público no se escribe ni el archivo de prueba")
    revisar("PÚBLICO" in str(guardar()) and not Servidor.objetos, "y no se guarda ningún original")
    for texto, preparar in (
        ("el almacén no responde", lambda: limpiar(siempre="corte")),
        ("la revisión pública falla por dentro", lambda: setattr(Servidor, "anonimo", (503, "SlowDown"))),
        ("la revisión pública recibe un límite de uso", lambda: setattr(Servidor, "anonimo", (429, "TooManyRequests"))),
    ):
        configurar(**base)
        limpiar()
        Servidor.objetos.clear()
        preparar()
        revisar(comprobar() is not None, f"si {texto}, la comprobación no pasa")
        limpiar()
        revisar(guardar() is not None and not any("emp-x" in k for k in Servidor.objetos), "  y después tampoco se guarda")
    limpiar()
    revisar(comprobar() is None and guardar() is None, "sólo tras una comprobación correcta se guarda")
    Servidor.objetos.clear()
    Servidor.publico = True
    revisar(comprobar() is not None and guardar() is not None and not Servidor.objetos,
            "si después se vuelve público y se revisa, se bloquea otra vez")
    limpiar()
    comprobar()
    Servidor.siempre = "corte"
    comprobar()
    limpiar()
    revisar(guardar() is not None, "si una revisión posterior no se puede hacer, se bloquea")
    comprobar()
    limpiar(fallas=["corte"])
    revisar(comprobar() is None, "un corte suelto al revisar se reintenta y no bloquea")


def probar_llaves_fuera() -> None:
    """Las llaves del bucket sólo se leen en el servidor."""
    print("Las llaves no salen del servidor")
    raiz = MOTOR.parent
    lectores, escritorio = [], []
    for ruta in subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=raiz, capture_output=True,
                               text=True, check=True).stdout.splitlines():
        archivo = raiz / ruta
        if not archivo.is_file() or archivo.suffix not in (".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".json", ".html", ".yaml", ".yml", ".sh", ".ps1"):
            continue
        texto = archivo.read_text(encoding="utf-8", errors="replace")
        if ruta.startswith("escritorio") and any(t in texto for t in ("AUDITORIA_S3", "AUDITORIA_ALMACEN", "SECRET_ACCESS_KEY", "ACCESS_KEY_ID")):
            escritorio.append(ruta)
        if "SECRET_ACCESS_KEY" in texto and not pathlib.PurePath(ruta).name.startswith("pruebas_"):
            lectores.append(ruta)
    revisar(not escritorio, f"la aplicación de escritorio no conoce el bucket ni sus llaves {escritorio or ''}".strip())
    revisar(lectores == ["engine/almacen_s3.py"], f"un solo módulo del servidor lee las llaves ({', '.join(lectores)})")


def probar_con_base(base: dict) -> None:
    import psycopg
    from psycopg.rows import dict_row

    import contrato_ingesta
    import polizas_contables

    print("Con base de datos")
    configurar_listo(base)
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
        probar_aplazado(empresa, dsn)
        probar_lecturas_con_corte(empresa, dsn)
        probar_procesos(empresa, dsn, base)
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
            limpiar()
            almacen_s3._verificados.clear()
            antes = len(Servidor.objetos)
            sin = await cliente.post("/api/v1/archivos", files={"archivo": ("f.xml", b"<f/>")})
            nuevos = len(Servidor.objetos) - antes
            almacen_s3.DepositoS3().comprobar()
            con = await cliente.post("/api/v1/archivos", files={"archivo": ("f.xml", b"<f/>")})
            return bien, espera, grande, caido, sin, nuevos, con

    bien, espera, grande, caido, sin, nuevos, con = asyncio.run(correr())
    revisar(sin.status_code == 503 and nuevos == 0 and con.status_code == 202,
            f"sin comprobar la privacidad la subida da 503 y no crea objetos; después entra ({sin.status_code}, {con.status_code})")
    revisar(bien.status_code == 202, f"la subida manual guarda en el bucket ({bien.status_code})")
    revisar(espera < 0.5, "guardar despacio no detiene a los demás usuarios")
    revisar(grande.status_code == 413 and "1 MB" in grande.json()["detail"], "el rechazo por tamaño dice el máximo")
    revisar(caido.status_code == 503 and "no se importó nada" in caido.json()["detail"], "con el almacén caído responde 503 y lo explica")


FACTURA = MOTOR / "fixtures_cfdi" / "01_pue_correcta.xml"


def _encolar(empresa: str, dsn: str, ruta: str, datos: bytes) -> str:
    import psycopg

    with psycopg.connect(dsn) as con:
        return str(con.execute(
            "INSERT INTO trabajos (tenant_id, tipo, origen, estado, parametros) "
            "VALUES (%s, 'importacion', 'api', 'pendiente', %s::jsonb) RETURNING id",
            (empresa, json.dumps({"ruta_relativa": ruta, "sha256": hashlib.sha256(datos).hexdigest(),
                                  "nombre_original": "factura.xml"})),
        ).fetchone()[0])


def _trabajo(dsn: str, trabajo: str) -> tuple:
    import psycopg

    with psycopg.connect(dsn) as con:
        return con.execute("SELECT estado, error, intentos FROM trabajos WHERE id = %s", (trabajo,)).fetchone()


def probar_aplazado(empresa: str, dsn: str) -> None:
    """Un corte del almacén no da por perdido un trabajo con su original intacto."""
    import psycopg

    import worker

    with psycopg.connect(dsn) as con:
        con.execute("DELETE FROM trabajos WHERE tenant_id = %s", (empresa,))
    limpiar()
    almacen_s3.DepositoS3().comprobar()
    datos = FACTURA.read_bytes()
    meta = almacen.guardar(empresa, str(uuid.uuid4()), "factura.xml", datos)
    trabajo = _encolar(empresa, dsn, meta["ruta_relativa"], datos)
    limpiar(siempre="corte")
    resultado = worker.procesar_siguiente(dsn=dsn, tenant_id=empresa)
    estado, motivo, intentos = _trabajo(dsn, trabajo)
    revisar(resultado["estado"] == "pendiente" and estado == "pendiente" and "no responde" in (motivo or "") and intentos == 0,
            f"con el almacén caído la importación se aplaza, no falla ({estado})")
    revisar(worker.procesar_siguiente(dsn=dsn, tenant_id=empresa) is None, "no se insiste de inmediato")
    limpiar()
    with psycopg.connect(dsn) as con:
        con.execute("UPDATE trabajos SET parametros = parametros || jsonb_build_object('no_antes_de', now() - interval '1 second') WHERE id = %s", (trabajo,))
    resultado = worker.procesar_siguiente(dsn=dsn, tenant_id=empresa)
    revisar(bool(resultado) and resultado["estado"] == "terminado", "al volver el almacén, termina solo")


def probar_lecturas_con_corte(empresa: str, dsn: str) -> None:
    """O-55: sin almacén no se sabe si falta el original; es un 503 que se reintenta, no un 409."""
    import psycopg
    from fastapi.testclient import TestClient
    from psycopg.rows import dict_row

    import api
    import api_contabilidad
    import paneles_control
    import polizas_contables
    import verdad
    import worker

    print("Lecturas con el almacén caído (O-55)")
    folio = str(uuid.uuid4())
    datos = FACTURA.read_bytes()
    sha = hashlib.sha256(datos).hexdigest()
    limpiar()
    almacen_s3.DepositoS3().comprobar()
    rutas = [almacen.guardar(empresa, str(uuid.uuid4()), n, datos)["ruta_relativa"] for n in ("uno.xml", "dos.xml")]

    def consulta(orden: str, *valores):
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
            cursor = con.execute(orden, valores)
            return cursor.fetchall() if cursor.description else None

    def registrar(ruta: str) -> None:
        consulta("INSERT INTO trabajos (tenant_id, tipo, origen, estado, sha256, parametros) "
                 "VALUES (%s, 'importacion', 'api', 'terminado', %s, %s::jsonb)",
                 empresa, sha, json.dumps({"ruta_relativa": ruta, "nombre_original": ruta.rsplit("/", 1)[-1]}))

    consulta("DELETE FROM trabajos WHERE tenant_id = %s", empresa)
    usuario = consulta("INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash) "
                       "VALUES (%s, 'almacen@prueba.mx', 'Prueba', 'administrador', 'x') RETURNING id", empresa)[0]["id"]
    consulta("INSERT INTO facturas (tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, fecha, metodo_pago, forma_pago, "
             "subtotal, total, xml_hash, desglose_impuestos, procedencia) VALUES (%s, %s, 'I', 'AAA010101AAA', 'Proveedor', 'ALS3240516A1', "
             "'2026-11-15', 'PUE', '03', 100, 116, %s, false, NULL)", empresa, folio, sha)
    registrar(rutas[0])

    async def sesion() -> dict:
        return {"tenant_id": empresa, "usuario_id": str(usuario), "rol": "administrador"}

    def expedientes() -> int:
        return consulta("SELECT count(*) AS n FROM verdad_expedientes e JOIN facturas f ON f.id = e.factura_id "
                        "WHERE f.uuid_cfdi = %s", folio)[0]["n"]

    def reprocesos() -> int:
        return consulta("SELECT count(*) AS n FROM trabajos WHERE tipo = 'reproceso_factura'")[0]["n"]

    api.aplicacion.dependency_overrides[api.sesion_actual] = sesion
    cliente = TestClient(api.aplicacion, raise_server_exceptions=False)
    reproceso = (f"/api/v1/paneles/control/facturas/{folio}/reprocesar", {"desde_etapa": "recepcion", "motivo": "Prueba del almacén"})
    casos = (
        ("abrir la Fuente de verdad", lambda: cliente.get(f"/api/v1/verdad/facturas/{folio}")),
        ("verificar la factura", lambda: cliente.post(f"/api/v1/verdad/facturas/{folio}/verificar")),
        ("verificar el mes", lambda: cliente.post("/api/v1/verdad/periodo/verificar", json={"anio": 2026, "mes": 11})),
        ("pedir el reproceso", lambda: cliente.post(reproceso[0], json=reproceso[1])),
    )
    try:
        for falla in ("corte", (503, "SlowDown")):
            limpiar(siempre=falla)
            for texto, pedir in casos:
                r = pedir()
                revisar(r.status_code == 503 and "no se da por perdido" in r.text and s3_sin_llaves(r.text),
                        f"{texto} con el almacén caído responde 503 ({r.status_code})")
        revisar(expedientes() == 0 and reprocesos() == 0, "y no guarda ningún veredicto ni encola nada")

        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
            hechas = verdad.refrescar_objetivo(con, empresa, "estatus", folio)
        motivos = [f["motivo"] for f in consulta(
            "SELECT h.motivo FROM verdad_hechos h JOIN facturas f ON f.id = h.factura_id "
            "WHERE h.clave = 'huella_xml' AND f.uuid_cfdi = %s", folio)]
        revisar(hechas == 1 and len(motivos) == 1 and "no respondió" in motivos[0] and "ya no está" not in motivos[0],
                "guardar un estatus o un pago no falla por el almacén, y el motivo no dice que el archivo se perdió")
        lote = consulta("INSERT INTO importaciones (tenant_id, origen) VALUES (%s, 'prueba') RETURNING id", empresa)[0]["id"]
        consulta("INSERT INTO importacion_archivos (tenant_id, importacion_id, nombre, sha256, estado, uuid_cfdi) "
                 "VALUES (%s, %s, 'uno.xml', %s, 'ACEPTADO', %s)", empresa, lote, sha, folio)
        try:
            hechas = verdad.verificar_importacion(dsn, empresa, lote)
        except almacen.ErrorAlmacen:
            hechas = None
        revisar(hechas == 1, "una importación ya guardada no falla si el almacén se corta al verificarla")

        comp = {"id": str(uuid.uuid4()), "uuid_rep": str(uuid.uuid4()), "fechas_pago": None}
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
            error = lanza(polizas_contables.ErrorContabilidad, polizas_contables._fechas_pago_complemento, con, empresa, comp, [])
        revisar(error is not None and api_contabilidad._cortar(error).status_code == 503, "generar pólizas también responde 503")

        limpiar()
        r = cliente.post(reproceso[0], json=reproceso[1])
        revisar(r.status_code == 202, f"al volver el almacén, el reproceso se acepta ({r.status_code})")
        consulta("UPDATE facturas SET procedencia = NULL WHERE uuid_cfdi = %s", folio)
        limpiar(siempre="corte")
        resultado = worker.procesar_siguiente(dsn=dsn, tenant_id=empresa)
        fila = consulta("SELECT estado, error, intentos FROM trabajos WHERE tipo = 'reproceso_factura'")[0]
        revisar(resultado["estado"] == "pendiente" and fila["estado"] == "pendiente" and "no respondió" in (fila["error"] or "")
                and fila["intentos"] == 0, f"un reproceso en cola se aplaza, no falla ({fila['estado']})")
        limpiar()
        consulta("UPDATE trabajos SET parametros = parametros || jsonb_build_object('no_antes_de', now() - interval '1 second') "
                 "WHERE tipo = 'reproceso_factura'")
        resultado = worker.procesar_siguiente(dsn=dsn, tenant_id=empresa)
        revisar(bool(resultado) and resultado["estado"] == "terminado", "y termina solo cuando vuelve")
        r = cliente.get(f"/api/v1/verdad/facturas/{folio}")
        revisar(r.status_code == 200 and expedientes() == 1, f"la Fuente de verdad vuelve a responder ({r.status_code})")

        registrar(rutas[1])
        leer = almacen.leer

        def solo_dos(ruta, *resto):
            if ruta == rutas[0]:
                raise almacen_s3.AlmacenSinRespuesta("El almacén de originales no responde; inténtalo en unos segundos.")
            return leer(ruta, *resto)

        consulta("UPDATE facturas SET procedencia = NULL WHERE uuid_cfdi = %s", folio)
        almacen.leer = solo_dos
        try:
            r = cliente.get(f"/api/v1/verdad/facturas/{folio}")
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute("SELECT set_config('app.tenant_id', %s, false)", (empresa,))
                fila = con.execute("SELECT * FROM facturas WHERE uuid_cfdi = %s", (folio,)).fetchone()
                origen = paneles_control._procedencia_para_reproceso(con, empresa, fila)
                con.rollback()
        finally:
            almacen.leer = leer
        revisar(r.status_code == 200 and origen == "xml", "si otra copia íntegra sí se puede leer, se usa esa")

        for clave in [k for k in Servidor.objetos if k.endswith(tuple(rutas))]:
            del Servidor.objetos[clave]
        r = cliente.post(reproceso[0], json=reproceso[1])
        revisar(r.status_code == 409 and "ya no está en el almacén" in r.text, f"un original realmente perdido sigue dando 409 ({r.status_code})")
    finally:
        api.aplicacion.dependency_overrides.clear()
        limpiar()


def s3_sin_llaves(texto: str) -> bool:
    return LLAVE not in texto and SECRETO not in texto


def probar_procesos(empresa: str, dsn: str, base: dict) -> None:
    """Servicios completos al arrancar con originales que sólo están en el disco."""
    import socket
    import urllib.error
    import urllib.request

    import psycopg

    print("Al arrancar con originales sólo en el disco")
    datos = FACTURA.read_bytes()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    respuestas: list[str] = []
    salidas: list[str] = []
    casos = (
        ("el worker aparte", [str(MOTOR / "arranque.py"), "worker"]),
        ("worker.py --una", [str(MOTOR / "worker.py"), "--una"]),
        ("la API con worker", ["-m", "uvicorn", "api:aplicacion", "--host", "127.0.0.1", "--port", str(puerto)]),
    )
    for texto, orden in casos:
        with tempfile.TemporaryDirectory() as carpeta:
            with psycopg.connect(dsn) as con:
                con.execute("DELETE FROM trabajos WHERE tenant_id = %s", (empresa,))
            contenido = datos + b"\n" * (len(salidas) + 1)
            ruta = f"{empresa}/{uuid.uuid4()}/factura.xml"
            (pathlib.Path(carpeta) / ruta).parent.mkdir(parents=True)
            (pathlib.Path(carpeta) / ruta).write_bytes(contenido)
            trabajo = _encolar(empresa, dsn, ruta, contenido)
            limpiar()
            Servidor.demora = 0.3
            entorno = {**os.environ, **{f"AUDITORIA_S3_{k}": v for k, v in base.items()}, "AUDITORIA_ALMACEN": "s3",
                       "AUDITORIA_ARCHIVOS": carpeta, "DATABASE_URL": dsn, "AUDITORIA_MIGRAR": "0",
                       "AUDITORIA_WORKER_EN_HILO": "1" if "uvicorn" in orden else "0", "AUDITORIA_WORKER_INTERVALO": "0.2",
                       "AUDITORIA_SERVICIO": "auditoria", "PYTHONPATH": str(MOTOR), "PYTHONUNBUFFERED": "1"}
            proceso = subprocess.Popen([sys.executable, *orden], cwd=MOTOR, env=entorno, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            try:
                esperar(lambda: _trabajo(dsn, trabajo)[0] in ("terminado", "fallido"), 90)
                estado, motivo, _ = _trabajo(dsn, trabajo)
                revisar(estado == "terminado" and any(k.endswith(ruta) for k in Servidor.objetos),
                        f"{texto}: sube los originales antes de procesar la cola ({estado}{f': {motivo}' if motivo else ''})")
                if "uvicorn" in orden:
                    Servidor.demora, Servidor.siempre = 0.0, (403, "SignatureDoesNotMatch")
                    for direccion, cuerpo in (("/salud", None), ("/api/v1/archivos", b"x"), ("/openapi.json", None)):
                        try:
                            with urllib.request.urlopen(f"http://127.0.0.1:{puerto}{direccion}", data=cuerpo, timeout=60) as r:
                                respuestas.append(str(r.headers) + r.read().decode())
                        except urllib.error.HTTPError as error:
                            respuestas.append(str(error.headers) + error.read().decode())
            finally:
                if "--una" not in orden:
                    proceso.terminate()
                try:
                    salidas.append(proceso.communicate(timeout=45)[0])
                except subprocess.TimeoutExpired:
                    proceso.kill()
                    salidas.append(proceso.communicate()[0])
                limpiar()
    limpiar(siempre=(403, "SignatureDoesNotMatch"))
    for orden in (["almacen_s3.py", "comprobar"], ["subir_originales.py", "--aplicar"], ["worker.py", "--una"]):
        entorno = {**os.environ, "DATABASE_URL": dsn}
        corrida = subprocess.run([sys.executable, *orden], cwd=MOTOR, env=entorno, capture_output=True, text=True, timeout=120)
        salidas.append(corrida.stdout + corrida.stderr)
        revisar(corrida.returncode == 1 and "rechazó" in corrida.stderr and "Traceback" not in corrida.stderr,
                f"{' '.join(orden)}: con el almacén mal configurado termina con error claro")
    limpiar()
    todo = "\n".join(salidas + respuestas)
    revisar(len(respuestas) == 3 and all(salidas[:2]) and SECRETO not in todo and LLAVE not in todo
            and "AWS4-HMAC" not in todo, "ni los registros ni las respuestas muestran las llaves o la firma")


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
        probar_llaves_fuera()
        configurar_listo(base)
        probar_contrato("Servidor simulado")
        probar_fallas(base)
        probar_privacidad(base)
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
