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
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))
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
        codigo = rd.main([str(a) for a in args])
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
        revisar(codigo == 0 and pqc.is_file(), "crea el respaldo")
        if codigo:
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
        revisar(ejecutar("revisar", "--entrada", pqc)[0] == 0, "la llave correcta lo abre sin conectarse")
        # Un objeto fuera de public hace fallar la carga a la mitad.
        with psycopg.connect(origen) as con:
            con.execute("CREATE SCHEMA ajeno")
            con.execute("CREATE FUNCTION ajeno.f() RETURNS int LANGUAGE sql AS 'SELECT 1'")
            con.execute("CREATE TABLE zz_ultima (n int DEFAULT ajeno.f())")
        revisar(ejecutar("crear", "--salida", t / "roto.pqc", *cliente, origen=origen)[0] == 0, "respalda una base con dependencia externa")
        codigo, salida = ejecutar("restaurar", "--entrada", t / "roto.pqc", *cliente, destino=vacia)
        todo += salida
        with psycopg.connect(vacia) as con:
            quedaron = con.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone()[0]
        revisar(codigo == 2 and "falló" in salida and quedaron == 0, "si la carga falla a la mitad no deja nada")

        print("\n[5] Conexiones y secretos")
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


def _sslmode_remoto() -> str | None:
    os.environ["RESPALDO_DSN"] = "postgresql://u:p@db.ejemplo.invalid/b"
    return rd._datos_conexion("RESPALDO_DSN").get("sslmode")


if __name__ == "__main__":
    raise SystemExit(main())
