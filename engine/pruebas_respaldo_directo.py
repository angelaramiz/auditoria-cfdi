"""Pruebas del respaldo por conexión directa (scripts/respaldo_directo.py).

Crea sus propias bases junto a la de DATABASE_URL, con datos inventados, y las
borra al terminar. Necesita un cliente de PostgreSQL de la versión del servidor;
si el equipo no lo tiene usa el de un contenedor (Docker o Podman).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))
sys.path.insert(0, str(RAIZ / "engine"))
import almacen_s3  # noqa: E402
import pruebas_almacen_s3 as s3  # noqa: E402
import respaldo_directo as rd  # noqa: E402

FALLAS: list[str] = []
TOTAL = 0
A, B = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def revisar(condicion: bool, mensaje: str) -> None:
    global TOTAL
    TOTAL += 1
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLAS.append(mensaje)


def ejecutar(*args, origen: str | None = None, destino: str | None = None, llave: str | None = "llave-inventada-de-prueba") -> tuple[int, str]:
    for variable, valor in (("RESPALDO_DSN", origen), ("RESTAURACION_DSN", destino), ("AUDITORIA_BOVEDA_LLAVE", llave)):
        os.environ.pop(variable, None)
        if valor:
            os.environ[variable] = valor
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(salida):
        try:
            codigo = rd.main([str(a) for a in args])
        except SystemExit as error:  # argparse
            codigo = int(error.code or 0)
    return codigo, salida.getvalue()


def sembrar(dsn: str, carpeta: Path) -> None:
    """Dos empresas y cuatro originales: íntegro, alterado, ausente y sin huella."""
    with psycopg.connect(dsn) as con:
        for tenant, nombre, rfc in ((A, "Empresa Ñandú", "AAA010101AAA"), (B, "Empresa Dos", "BBB010101BBB")):
            con.execute("INSERT INTO tenants (id, nombre, rfc) VALUES (%s, %s, %s)", (tenant, nombre, rfc))
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            con.execute(
                "INSERT INTO bitacora (tenant_id, evento, detalle) SELECT %s, 'prueba', jsonb_build_object('n', n) "
                "FROM generate_series(1, 20) n", (tenant,))
            con.execute(
                "INSERT INTO facturas (tenant_id, uuid_cfdi, rfc_emisor, nombre_emisor, rfc_receptor, fecha, metodo_pago, "
                "forma_pago, subtotal, total) VALUES (%s, gen_random_uuid()::text, 'AAA010101AAA', 'Año \"1\"', "
                "'BBB010101BBB', '2026-11-30', 'PUE', '03', 100.10, 116.116)", (tenant,))
        for nombre, contenido, huella in (
            ("integro.xml", b"<a/>", hashlib.sha256(b"<a/>").hexdigest()), ("alterado.xml", b"<b/>", "0" * 64),
            ("ausente.xml", None, "1" * 64), ("sin_huella.xml", b"<c/>", None),
        ):
            ruta = f"{B}/{nombre}"
            con.execute("INSERT INTO trabajos (tenant_id, estado, sha256, parametros) VALUES (%s, 'terminado', %s, %s::jsonb)",
                        (B, huella, json.dumps({"ruta_relativa": ruta})))
            if contenido is not None:
                (carpeta / ruta).parent.mkdir(parents=True, exist_ok=True)
                (carpeta / ruta).write_bytes(contenido)


def main() -> int:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("Falta DATABASE_URL para las pruebas de respaldo directo.")
        return 2
    marca = secrets.token_hex(4)
    clave = conninfo_to_dict(dsn).get("password") or os.environ.get("PGPASSWORD") or ""
    if clave:
        dsn = make_conninfo(dsn, password=clave)
    admin = psycopg.connect(dsn, autocommit=True)
    servidor = admin.info.server_version // 10000
    bases: list[str] = []
    ajeno = f"rol_prueba_{marca}"

    def base(nombre: str) -> str:
        completo = f"respaldo_{nombre}_{marca}"
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(completo)))
        bases.append(completo)
        return make_conninfo(dsn, dbname=completo)

    instalado = shutil.which("pg_dump")
    version = subprocess.run([instalado, "--version"], capture_output=True, text=True).stdout if instalado else ""
    encontrada = re.search(r"PostgreSQL\) (\d+)", version)
    cliente = [] if encontrada and int(encontrada.group(1)) >= servidor else ["--imagen", f"postgres:{servidor}"]

    temporal = tempfile.TemporaryDirectory(prefix="pruebas-respaldo-")
    t = Path(temporal.name)
    ordenes: list[list[str]] = []
    correr_real = subprocess.run
    try:
        origen = base("origen")
        hecho = subprocess.run([sys.executable, str(RAIZ / "db" / "aplicar.py")], env={**os.environ, "DATABASE_URL": origen}, capture_output=True, text=True)
        if hecho.returncode:
            print(hecho.stderr[-800:])
            return 2
        sembrar(origen, t / "originales")

        def espia(orden, *args, **kwargs):
            ordenes.append([str(x) for x in orden])
            resultado = correr_real(orden, *args, **kwargs)
            if "-Fc" in orden and not espia.escrito:
                # Alguien trabaja justo después del volcado: no debe colarse.
                espia.escrito = True
                with psycopg.connect(origen) as con:
                    con.execute("INSERT INTO bitacora (tenant_id, evento) VALUES (%s, 'tardia')", (A,))
            return resultado

        espia.escrito = False
        rd.subprocess.run = espia

        print("\n[1] Respaldo")
        pqc = t / "respaldo.pqc"
        codigo, salida = ejecutar("crear", "--salida", pqc, "--archivos", t / "originales", *cliente, origen=origen)
        todo = salida
        revisar(codigo == 1 and pqc.is_file() and "INCOMPLETO" in salida, "O-57: con originales perdidos o cambiados guarda el respaldo y termina en 1")
        revisar(f"falta: {B}/ausente.xml" in salida and f"cambió: {B}/alterado.xml" in salida and "sin_huella.xml" not in salida.split("INCOMPLETO")[-1],
                "O-57: dice cuáles son")
        if not pqc.is_file():
            print(salida)
            return 1
        revisar("cita 4 archivo(s) original(es): 2 íntegro(s), 1 sin archivo y 1 con contenido distinto" in salida, "avisa qué originales faltan o cambiaron")
        revisar(os.name == "nt" or pqc.stat().st_mode & 0o077 == 0, "solo el dueño puede leer el archivo")
        revisar(b"AAA010101AAA" not in pqc.read_bytes(), "el archivo no deja datos a la vista")
        huella_archivo = hashlib.sha256(pqc.read_bytes()).hexdigest()
        codigo, salida = ejecutar("crear", "--salida", pqc, *cliente, origen=origen)
        revisar(codigo == 2 and hashlib.sha256(pqc.read_bytes()).hexdigest() == huella_archivo, "no sobrescribe un respaldo")
        revisar(ejecutar("crear", "--salida", t / "x.pqc", *cliente, origen=origen, llave=None)[0] == 2 and not (t / "x.pqc").exists(), "sin llave propia no respalda")

        print("\n[2] Restauración en base vacía")
        destino = base("destino")
        # Imita una base gestionada que da permisos automáticos a otro rol.
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(ajeno)))
        with psycopg.connect(destino) as con:
            for clase in ("TABLES", "SEQUENCES", "FUNCTIONS"):
                con.execute(sql.SQL(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON {clase} TO {{}}").format(sql.Identifier(ajeno)))
        codigo, salida = ejecutar("restaurar", "--entrada", pqc, "--archivos-destino", t / "extraidos", *cliente, destino=destino)
        todo += salida
        revisar(codigo == 0 and "iguales al origen" in salida, "restaura y comprueba que todo es igual")
        if codigo:
            print(salida)
        with psycopg.connect(destino) as con:
            revisar(con.execute("SELECT count(*) FROM bitacora WHERE evento = 'tardia'").fetchone()[0] == 0, "lo escrito durante el respaldo no descuadra la comparación")
            fuga = con.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' AND has_table_privilege(%s, oid, 'SELECT')", (ajeno,)).fetchone()[0]
            revisar(fuga == 0, "quita los permisos automáticos que el origen no tenía")
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (A,))
            vistos = con.execute("SELECT array_agg(DISTINCT tenant_id::text), count(*) FROM bitacora").fetchone()
            revisar(vistos == ([A], 20), "la app solo ve los datos de su empresa")
            con.execute("INSERT INTO bitacora (tenant_id, evento) VALUES (%s, 'nueva')", (A,))
            revisar(True, "la app puede escribir: la numeración continúa")
            con.rollback()
        revisar((t / "extraidos" / "archivos" / B / "integro.xml").read_bytes() == b"<a/>", "extrae los originales")
        revisar("2 íntegro(s), 1 sin archivo y 1 con contenido distinto" in salida, "repite el aviso de originales al restaurar")

        print("\n[3] La comparación detecta cambios")
        with rd._conectar(conninfo_to_dict(destino)) as con:
            buena = rd.huella(con)
            for nombre, cambio, parte in (
                ("un importe", "UPDATE facturas SET total = total + 0.01 WHERE tenant_id = %s" % f"'{A}'", "tablas: facturas"),
                ("una fila borrada", "DELETE FROM trabajos WHERE id = (SELECT min(id::text)::uuid FROM trabajos)", "tablas: trabajos"),
                ("aislamiento apagado", "ALTER TABLE facturas NO FORCE ROW LEVEL SECURITY", "estructura: aislamiento"),
                ("un permiso perdido", "REVOKE SELECT ON facturas FROM rol_app", "permisos: falta"),
                ("un permiso de más", "GRANT SELECT ON facturas TO PUBLIC", "permisos: sobra"),
                ("un permiso por columna", "GRANT UPDATE (total) ON facturas TO PUBLIC", "permisos: sobra"),
                ("entrada al esquema", "REVOKE USAGE ON SCHEMA public FROM rol_app", "permisos_esquema: falta"),
                ("una regla quitada", "ALTER TABLE tenants DROP CONSTRAINT tenants_rfc_key", "estructura: restricciones"),
                ("la numeración", "SELECT setval('bitacora_id_seq', 1)", "secuencias: bitacora_id_seq"),
            ):
                con.execute("BEGIN")
                con.execute("SET LOCAL search_path = public")
                con.execute(cambio)
                con.execute("SET LOCAL search_path = pg_catalog")
                hallado = rd.diferencias(buena, rd.huella(con))
                con.execute("ROLLBACK")
                # setval no se deshace con ROLLBACK: se repone.
                if "setval" in cambio:
                    valor, usado = buena["secuencias"]["bitacora_id_seq"]
                    con.execute("SELECT setval('public.bitacora_id_seq', %s, %s)", (valor, usado))
                revisar(any(h.startswith(parte) for h in hallado), nombre)
            revisar(rd.diferencias(buena, rd.huella(con)) == [], "sin cambios no marca nada")

        print("\n[4] No daña nada")
        with rd._conectar(conninfo_to_dict(origen)) as con:
            antes = rd.huella(con)
        codigo, salida = ejecutar("restaurar", "--entrada", pqc, *cliente, destino=origen)
        with rd._conectar(conninfo_to_dict(origen)) as con:
            revisar(codigo == 2 and "no está vacía" in salida and rd.diferencias(antes, rd.huella(con)) == [], "no restaura encima del origen ni de una base con datos")
        vacia = base("vacia")
        bytes_pqc = pqc.read_text(encoding="utf-8")
        medio = len(bytes_pqc) // 2
        for nombre, contenido in (("cortado", bytes_pqc[:medio]), ("alterado", bytes_pqc[:medio] + ("A" if bytes_pqc[medio] != "A" else "B") + bytes_pqc[medio + 1:]), ("vacío", "")):
            (t / "malo.pqc").write_text(contenido, encoding="utf-8")
            codigo, salida = ejecutar("restaurar", "--entrada", t / "malo.pqc", *cliente, destino=vacia)
            revisar(codigo == 2 and "dañado" in salida, f"rechaza un respaldo {nombre}")
        revisar(ejecutar("revisar", "--entrada", pqc, llave="otra-llave")[0] == 2, "otra llave no lo abre")
        codigo, salida = ejecutar("revisar", "--entrada", pqc)
        revisar(codigo == 1 and "INCOMPLETO" in salida and "está completo" not in salida, "O-57: revisar lo abre sin conectarse y no dice que está completo")
        # Un objeto fuera de public hace fallar la carga a la mitad.
        with psycopg.connect(origen) as con:
            con.execute("CREATE SCHEMA ajeno")
            con.execute("CREATE FUNCTION ajeno.f() RETURNS int LANGUAGE sql AS 'SELECT 1'")
            con.execute("CREATE TABLE zz_ultima (n int DEFAULT ajeno.f())")
        codigo, salida = ejecutar("crear", "--salida", t / "roto.pqc", "--sin-originales", *cliente, origen=origen)
        revisar(codigo == 0 and "no incluye" in salida, "respalda solo la base si se pide con --sin-originales, y lo advierte")
        codigo, salida = ejecutar("revisar", "--entrada", t / "roto.pqc")
        revisar(codigo == 0 and "no incluye" in salida and "está completo" not in salida, "y revisar también lo advierte")
        codigo, salida = ejecutar("restaurar", "--entrada", t / "roto.pqc", *cliente, destino=vacia)
        todo += salida
        with psycopg.connect(vacia) as con:
            quedaron = con.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone()[0]
        revisar(codigo == 2 and "falló" in salida and quedaron == 0, "si la carga falla a la mitad no deja nada")

        print("\n[4b] Los originales no se pudieron restaurar (O-56)")
        (t / "ocupado").write_text("no es una carpeta")
        parcial = base("parcial")
        codigo, salida = ejecutar("restaurar", "--entrada", pqc, "--archivos-destino", t / "ocupado" / "x", *cliente, destino=parcial)
        todo += salida
        with psycopg.connect(parcial) as con:
            filas = con.execute("SELECT count(*) FROM tenants").fetchone()[0]
        _revisar_parcial(codigo, salida, "carpeta")
        revisar(filas == 2 and "Traceback" not in salida, "la base sí quedó cargada, como dice el mensaje")
        codigo, salida = ejecutar("restaurar", "--entrada", pqc, "--archivos-destino", t / "segundo", *cliente, destino=parcial)
        revisar(codigo == 2 and "base nueva" in salida, "repetir encima no se permite: pide una base nueva")
        comparar, rd._igualar_permisos = rd._igualar_permisos, _falla_base
        sin_comprobar = base("sincomprobar")
        codigo, salida = ejecutar("restaurar", "--entrada", pqc, "--archivos-destino", t / "tercero", *cliente, destino=sin_comprobar)
        rd._igualar_permisos = comparar
        revisar(codigo == 1 and "ESTADO PARCIAL" in salida and "sin comprobar" in salida and not (t / "tercero").exists(),
                "si se corta después de cargar la base, no dice que no se hizo nada")

        probar_bucket(t, base, origen, cliente)

        print("\n[6] Conexiones y secretos")
        revisar(ejecutar("crear", "--salida", t / "x.pqc", origen="postgresql://u:p@db.ejemplo.invalid:6543/b")[0] == 2, "rechaza el pooler por transacción")
        codigo, salida = ejecutar("crear", "--salida", t / "x.pqc", origen="postgresql://u:ClaveVisible@db.ejemplo.invalid/b?sslmode=disable")
        revisar(codigo == 2 and "sin cifrado" in salida and "ClaveVisible" not in salida, "rechaza conexión remota sin cifrar")
        revisar(_sslmode_remoto() == "require", "exige cifrado si la conexión remota no lo dice")
        codigo, salida = ejecutar("crear", "--salida", t / "x.pqc", origen="host=x password=ClaveVisible basura")
        revisar(codigo == 2 and "ClaveVisible" not in salida, "una conexión mal escrita no muestra la clave")
        revisar(len(ordenes) > 4 and (not clave or not any(clave in p for o in ordenes for p in o)), "la clave nunca va en la línea de comandos")
        revisar(not clave or clave not in todo, "la clave nunca se imprime")
        revisar(not [p for p in t.iterdir() if p.name.startswith(".respaldo-")], "no deja archivos a medias")
    finally:
        rd.subprocess.run = correr_real
        # Sin FORCE: PostgreSQL ya espera al mantenimiento automático, y un usuario
        # común no puede terminarlo a la fuerza.
        for nombre in bases:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(nombre)))
        admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(ajeno)))
        admin.close()
        temporal.cleanup()

    print(f"\n{TOTAL - len(FALLAS)}/{TOTAL} comprobaciones correctas")
    return 1 if FALLAS else 0


def _falla_base(*_args) -> None:
    raise psycopg.OperationalError("conexión cortada")


def _revisar_parcial(codigo: int, salida: str, caso: str) -> None:
    """O-56: el mensaje dice qué quedó hecho, qué no y qué hacer."""
    revisar(codigo == 1 and "ESTADO PARCIAL" in salida and "Base de datos: restaurada" in salida and "Originales: NO " in salida,
            f"{caso}: termina en 1 y separa la base restaurada de los originales que no")
    revisar("Qué hacer" in salida and "base nueva" in salida and "Restauración comprobada" not in salida,
            f"{caso}: da los pasos para repetir y no la da por buena")


def _ver(pqc: Path) -> tuple[dict, dict[str, bytes]]:
    """Abre el paquete por su cuenta: manifiesto y contenido de cada original."""
    import tarfile

    paquete = zipfile.ZipFile(io.BytesIO(rd._boveda().descifrar(pqc.read_text(encoding="utf-8").strip())))
    with tarfile.open(fileobj=io.BytesIO(paquete.read("archivos.tar"))) as tar:
        archivos = {m.name.removeprefix("archivos/"): tar.extractfile(m).read() for m in tar if m.isfile()}
    return json.loads(paquete.read("manifiesto.json")), archivos


def _alterar(pqc: Path, destino: Path, cambio, en_manifiesto=lambda m: None) -> None:
    """Rehace el paquete con la llave correcta pero con los originales cambiados."""
    import tarfile

    paquete = zipfile.ZipFile(io.BytesIO(rd._boveda().descifrar(pqc.read_text(encoding="utf-8").strip())))
    manifiesto, archivos = _ver(pqc)
    cambio(archivos)
    en_manifiesto(manifiesto)
    memoria, interior = io.BytesIO(), io.BytesIO()
    with tarfile.open(fileobj=interior, mode="w") as tar:
        for nombre, datos in archivos.items():
            miembro = tarfile.TarInfo(f"archivos/{nombre}")
            miembro.size = len(datos)
            tar.addfile(miembro, io.BytesIO(datos))
    with zipfile.ZipFile(memoria, "w") as nuevo:
        nuevo.writestr("manifiesto.json", json.dumps(manifiesto))
        nuevo.writestr("base_datos.dump", paquete.read("base_datos.dump"))
        nuevo.writestr("archivos.tar", interior.getvalue())
    destino.write_text(rd._boveda().cifrar(memoria.getvalue()), encoding="utf-8")


def probar_bucket(t: Path, base, origen: str, cliente: list[str]) -> None:
    """Base y originales juntos: del bucket al respaldo y del respaldo a otro bucket."""
    print("\n[5] Originales en un bucket")
    with psycopg.connect(origen) as con:  # lo que dejó la sección anterior no se puede restaurar
        con.execute("DROP TABLE zz_ultima")
    Servidor = s3.Servidor
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    almacen_s3.PAUSAS_REINTENTO = (0.01, 0.01)
    simulado = {"ENDPOINT": f"http://127.0.0.1:{servidor.server_port}/storage/v1/s3", "REGION": "local",
                "BUCKET": "originales", "ACCESS_KEY_ID": s3.LLAVE, "SECRET_ACCESS_KEY": s3.SECRETO}
    originales = {f"{B}/{n}": c for n, c in (("integro.xml", b"<a/>"), ("alterado.xml", b"<b/>"), ("sin_huella.xml", b"<c/>"))}
    salidas: list[str] = []

    def correr(*args, **kwargs):
        codigo, salida = ejecutar(*args, *(cliente if args[0] != "revisar" else []), **kwargs)
        salidas.append(salida)
        return codigo, salida

    def sin_tablas(dsn: str) -> bool:
        with psycopg.connect(dsn) as con:
            return con.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone()[0] == 0

    def ida_y_vuelta(titulo: str, cfg: dict, destino: str) -> Path:
        s3.configurar_listo(cfg)
        for clave, datos in originales.items():
            almacen_s3.DepositoS3().escribir(clave, datos)
        Servidor.vistas = []
        pqc = t / f"{titulo}.pqc"
        codigo, salida = correr("crear", "--salida", pqc, "--bucket", origen=origen)
        revisar(codigo == 1 and pqc.is_file() and f"falta: {B}/ausente.xml" in salida, f"{titulo}: crea el respaldo con los originales del bucket y avisa que falta uno")
        if not pqc.is_file():
            print(salida)
            return pqc
        revisar(all(v[0] == "GET" for v in Servidor.vistas), f"{titulo}: respaldar no escribe en el bucket")
        manifiesto, archivos = _ver(pqc)
        revisar(archivos == originales and manifiesto.get("objetos") == {
            c: {"bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()} for c, d in originales.items()
        }, f"{titulo}: el manifiesto trae la huella de cada objeto")
        revisar("2 íntegro(s), 1 sin archivo y 1 con contenido distinto" in salida, f"{titulo}: avisa cuáles ya faltaban o habían cambiado")
        os.environ["AUDITORIA_S3_BUCKET"] = destino
        nueva = base(f"b{len(salidas)}")
        codigo, salida = correr("restaurar", "--entrada", pqc, "--bucket-destino", destino=nueva)
        revisar(codigo == 0 and "3 original(es) comprobado(s)" in salida, f"{titulo}: restaura base y originales en otro bucket")
        if codigo:
            print(salida)
        with psycopg.connect(nueva) as con:
            citados = con.execute("SELECT parametros->>'ruta_relativa', trim(sha256) FROM trabajos").fetchall()
        bien = [r for r, sha in citados if r in originales and sha
                and hashlib.sha256(almacen_s3.DepositoS3().leer(r)).hexdigest() == sha]
        revisar({c: almacen_s3.DepositoS3().leer(c) for c in originales} == originales and bien == [f"{B}/integro.xml"],
                f"{titulo}: cada objeto restaurado es idéntico y la base restaurada lo reconoce por su huella")
        return pqc

    try:
        pqc = ida_y_vuelta("simulado", simulado, "restaurados")
        prefijo = "/storage/v1/s3/"
        nueva = base("bucket")
        codigo, salida = correr("restaurar", "--entrada", pqc, "--archivos-destino", t / "del-bucket", destino=nueva)
        revisar(codigo == 0 and "3 original(es) comprobado(s)" in salida
                and {c: (t / "del-bucket" / "archivos" / c).read_bytes() for c in originales} == originales,
                "también se pueden restaurar en una carpeta, con sus huellas comprobadas")

        vacia = base("intacta")
        for texto, preparar, motivo in (
            ("público", lambda: setattr(Servidor, "publico", True), "PÚBLICO"),
            ("que no responde", lambda: setattr(Servidor, "siempre", "corte"), "no responde"),
            ("con otro contenido en la misma clave", lambda: Servidor.objetos.update({f"{prefijo}nuevo/{B}/integro.xml": b"ajeno"}), "otro contenido"),
        ):
            s3.configurar(**{**simulado, "BUCKET": "nuevo"})
            s3.limpiar()
            for clave in [k for k in Servidor.objetos if k.startswith(f"{prefijo}nuevo/")]:
                del Servidor.objetos[clave]
            preparar()
            codigo, salida = correr("restaurar", "--entrada", pqc, "--bucket-destino", destino=vacia)
            revisar(codigo == 2 and motivo in salida and sin_tablas(vacia), f"un bucket {texto} detiene la restauración antes de tocar la base")
        revisar(Servidor.objetos[f"{prefijo}nuevo/{B}/integro.xml"] == b"ajeno", "restaurar nunca pisa un objeto")

        for clave in [k for k in Servidor.objetos if k.startswith(f"{prefijo}nuevo/")]:
            del Servidor.objetos[clave]
        s3.limpiar()
        subir = rd._subir

        def subir_y_danar(*args) -> None:
            subir(*args)
            Servidor.objetos[f"{prefijo}nuevo/{B}/integro.xml"] = b"roto"
            del Servidor.objetos[f"{prefijo}nuevo/{B}/sin_huella.xml"]

        rd._subir = subir_y_danar
        codigo, salida = correr("restaurar", "--entrada", pqc, "--bucket-destino", destino=vacia)
        rd._subir = subir
        revisar(codigo == 1 and f"original: {B}/integro.xml" in salida and f"original: {B}/sin_huella.xml" in salida
                and f"original: {B}/alterado.xml" not in salida,
                "si un original se daña o se pierde después de subirlo, termina en 1 y dice cuál")
        _revisar_parcial(codigo, salida, "original dañado")

        def subir_y_cortar(*args) -> None:
            subir(*args)
            s3.limpiar(siempre="corte")

        for clave in [k for k in Servidor.objetos if k.startswith(f"{prefijo}nuevo/")]:
            del Servidor.objetos[clave]
        rd._subir = subir_y_cortar
        codigo, salida = correr("restaurar", "--entrada", pqc, "--bucket-destino", destino=base("cortada"))
        rd._subir = subir
        s3.limpiar()
        _revisar_parcial(codigo, salida, "bucket caído al comprobar")
        revisar("no responde" in salida, "bucket caído al comprobar: dice la causa")
        pequena = base("sincarga")
        correr_cliente = rd.Cliente.correr

        def falla_carga(self, programa, *args, **kwargs):
            if "-d" in args[0]:
                raise rd.ErrorRespaldo("pg_restore falló: corte inventado")
            return correr_cliente(self, programa, *args, **kwargs)

        rd.Cliente.correr = falla_carga
        codigo, salida = correr("restaurar", "--entrada", pqc, "--bucket-destino", destino=pequena)
        rd.Cliente.correr = correr_cliente
        revisar(codigo == 2 and "corte inventado" in salida and "originales ya están en el bucket" in salida and "sigue vacía" in salida
                and sin_tablas(pequena), "si falla la base después de subir los originales, lo dice y se puede repetir")

        s3.configurar(**simulado)
        for texto, falla in (("caído", "corte"), ("con la llave vencida", (403, "InvalidAccessKeyId"))):
            s3.limpiar(siempre=falla)
            codigo, salida = correr("crear", "--salida", t / "x.pqc", "--bucket", origen=origen)
            revisar(codigo == 2 and not (t / "x.pqc").exists() and "Traceback" not in salida, f"con el bucket {texto} no deja un respaldo incompleto")
        s3.limpiar()
        codigo, salida = correr("crear", "--salida", t / "auto.pqc", origen=origen)
        revisar(codigo == 1 and len(_ver(t / "auto.pqc")[1]) == 3, "con AUDITORIA_ALMACEN=s3 incluye el bucket sin pedirlo")
        os.environ.pop("AUDITORIA_ALMACEN")
        codigo, salida = correr("crear", "--salida", t / "sin.pqc", origen=origen)
        revisar(codigo == 1 and "no incluye" in salida and "--sin-originales" in salida, "O-57: si se olvidan los originales, termina en 1 y dice cómo incluirlos")
        os.environ["AUDITORIA_BOVEDA_LLAVE"] = "llave-inventada-de-prueba"
        clave = f"{B}/integro.xml"
        for texto, cambio in (("cambiado", lambda a: a.update({clave: b"<z/>"})), ("quitado", lambda a: a.pop(clave)),
                              ("agregado", lambda a: a.update({f"{B}/extra.xml": b"<x/>"}))):
            _alterar(pqc, t / "cambiado.pqc", cambio)
            codigo, salida = correr("revisar", "--entrada", t / "cambiado.pqc")
            revisar(codigo == 2 and "no coinciden" in salida, f"rechaza un respaldo con un original {texto}")
            os.environ["AUDITORIA_BOVEDA_LLAVE"] = "llave-inventada-de-prueba"

        _alterar(pqc, t / "anterior.pqc", lambda a: None, lambda m: m.pop("objetos"))
        codigo, _ = correr("revisar", "--entrada", t / "anterior.pqc")
        revisar(codigo == 1 and "INCOMPLETO" in _, "un respaldo anterior, sin huella por original, todavía abre")
        maximo, rd.MAXIMO_PAQUETE = rd.MAXIMO_PAQUETE, 1000
        codigo, salida = correr("crear", "--salida", t / "enorme.pqc", origen=origen)
        rd.MAXIMO_PAQUETE = maximo
        revisar(codigo == 2 and "2 GB" in salida and not (t / "enorme.pqc").exists(), "si no cabe en un respaldo lo dice y no lo crea")

        reales = {n: os.environ.get(f"AUDITORIA_PRUEBA_S3_{n}", "") for n in s3.VARIABLES[:5]}
        otro = os.environ.get("AUDITORIA_PRUEBA_S3_BUCKET_DESTINO")
        if otro and all(reales.values()):
            ida_y_vuelta("servidor real", reales, otro)
            salidas = [x.replace(reales["SECRET_ACCESS_KEY"], s3.SECRETO).replace(reales["ACCESS_KEY_ID"], s3.LLAVE) for x in salidas]

        with psycopg.connect(origen) as con:
            con.execute("DELETE FROM trabajos WHERE parametros->>'ruta_relativa' ~ '(alterado|ausente)'")
        s3.configurar_listo(simulado)
        os.environ["AUDITORIA_ALMACEN"] = "s3"
        codigo, salida = correr("crear", "--salida", t / "completo.pqc", "--bucket", origen=origen)
        revisar(codigo == 0 and "INCOMPLETO" not in salida and "AVISO" not in salida, "con todos los originales íntegros termina en 0 sin avisos")
        codigo, salida = correr("revisar", "--entrada", t / "completo.pqc")
        revisar(codigo == 0 and "está completo" in salida, "y revisar dice que está completo")

        todo = "".join(salidas)
        revisar(s3.SECRETO not in todo and s3.LLAVE not in todo, "las llaves del bucket nunca se imprimen")
    finally:
        for variable in [v for v in os.environ if v.startswith(("AUDITORIA_S3_", "AUDITORIA_ALMACEN"))]:
            os.environ.pop(variable)
        servidor.shutdown()


def _sslmode_remoto() -> str | None:
    os.environ["RESPALDO_DSN"] = "postgresql://u:p@db.ejemplo.invalid/b"
    return rd._datos_conexion("RESPALDO_DSN").get("sslmode")


if __name__ == "__main__":
    raise SystemExit(main())
