#!/usr/bin/env python3
"""Respaldo y restauración por conexión directa (bases que no viven en Docker).

    RESPALDO_DSN=...    python scripts/respaldo_directo.py crear --salida respaldos/auditoria.pqc
                        python scripts/respaldo_directo.py revisar --entrada respaldos/auditoria.pqc
    RESTAURACION_DSN=... python scripts/respaldo_directo.py restaurar --entrada respaldos/auditoria.pqc

Las conexiones y la llave (`AUDITORIA_BOVEDA_LLAVE`) solo se leen del entorno:
no se aceptan como argumento ni se imprimen.

* ``crear`` solo lee. El volcado y las huellas salen de la misma foto de la
  base, así que coinciden aunque alguien esté trabajando.
* ``restaurar`` exige una base vacía: nunca borra ni reemplaza nada. Carga todo
  o nada, repone permisos y compara con el origen cada tabla, secuencia,
  política, función y permiso. Si algo difiere termina con código 1.

Los archivos originales van en el mismo respaldo, con la huella SHA-256 de cada
uno en el manifiesto: ``crear --archivos CARPETA`` los toma del disco y
``crear --bucket`` del bucket configurado en ``AUDITORIA_S3_*`` (sin pedirlo, si
``AUDITORIA_ALMACEN=s3``). ``restaurar`` los deja en ``--archivos-destino`` o en
otro bucket privado con ``--bucket-destino``, sin pisar nada, y vuelve a
leerlos para comparar huellas.

Si un original que cita la base falta o cambió, ``crear`` guarda el respaldo
pero termina con código 1 y dice cuáles; ``--sin-originales`` respalda solo la
base a propósito. Si ``restaurar`` carga la base pero no los originales, termina
con código 1, dice qué quedó hecho y cómo repetir.

El cliente de PostgreSQL debe ser de la misma versión que el servidor o mayor.
Si el equipo no lo tiene, ``--imagen postgres:17`` usa el de un contenedor.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "engine"))
sys.path.insert(0, str(RAIZ / "scripts"))

FORMATO = "auditoria-cfdi-respaldo-v2"
MAXIMO_PAQUETE = 2**31 - 1024  # tope del cifrado (AES-GCM) en una sola pieza
VARIABLES_PG = {
    "host": "PGHOST", "hostaddr": "PGHOSTADDR", "port": "PGPORT", "user": "PGUSER",
    "password": "PGPASSWORD", "dbname": "PGDATABASE", "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT", "channel_binding": "PGCHANNELBINDING",
}


class ErrorRespaldo(RuntimeError):
    """Motivo claro para no seguir."""


# ---------------------------------------------------------------------------
# Conexión, cliente y cifrado
# ---------------------------------------------------------------------------

def _datos_conexion(variable: str) -> dict[str, str]:
    dsn = os.environ.get(variable, "").strip()
    if not dsn:
        raise ErrorRespaldo(f"Falta {variable} en el entorno.")
    try:
        datos = {k: str(v) for k, v in conninfo_to_dict(dsn).items() if v is not None}
    except psycopg.Error:
        # El detalle del error puede repetir la conexión completa.
        raise ErrorRespaldo(f"{variable} no tiene un formato de conexión válido.") from None
    if not datos.get("host") or not datos.get("dbname"):
        raise ErrorRespaldo(f"{variable} debe indicar servidor y base.")
    ajenas = sorted(set(datos) - set(VARIABLES_PG))
    if ajenas:
        raise ErrorRespaldo(f"{variable} trae opciones que este programa no usa: {', '.join(ajenas)}.")
    if datos.get("port") == "6543":
        raise ErrorRespaldo(
            f"{variable} usa el puerto 6543 (pooler por transacción), que no sirve para respaldar. "
            "Usa la conexión directa o el pooler por sesión, puerto 5432."
        )
    if datos["host"] not in ("127.0.0.1", "::1", "localhost") and not datos["host"].startswith("/"):
        if datos.setdefault("sslmode", "require") in ("disable", "allow", "prefer"):
            raise ErrorRespaldo(f"{variable} permite conectar sin cifrado a un servidor remoto.")
    return datos


def _conectar(datos: dict[str, str]) -> psycopg.Connection:
    con = psycopg.connect(**datos, connect_timeout=20, autocommit=True)
    # Las huellas comparan texto: el formato no puede depender del servidor.
    for ajuste, valor in (
        ("TimeZone", "UTC"), ("DateStyle", "ISO, YMD"), ("IntervalStyle", "postgres"),
        ("extra_float_digits", "3"), ("bytea_output", "hex"),
        ("search_path", "pg_catalog"), ("row_security", "off"),
    ):
        con.execute("SELECT pg_catalog.set_config(%s, %s, false)", (ajuste, valor))
    return con


class Cliente:
    """pg_dump y pg_restore del equipo o de un contenedor; la clave va por entorno."""

    def __init__(self, datos: dict[str, str], imagen: str | None, servidor: int):
        self.entorno = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        self.entorno.update({VARIABLES_PG[k]: v for k, v in datos.items()})
        self.variables = [VARIABLES_PG[k] for k in datos]
        self.imagen = imagen
        self.motor = (shutil.which("docker") or shutil.which("podman")) if imagen else None
        if imagen and not self.motor:
            raise ErrorRespaldo("--imagen necesita Docker o Podman instalado.")
        if imagen and "sslrootcert" in datos:
            raise ErrorRespaldo("--imagen no admite sslrootcert; usa el cliente instalado en el equipo.")
        if imagen and not sys.platform.startswith("linux") and datos["host"] in ("127.0.0.1", "::1", "localhost"):
            self.entorno["PGHOST"] = "host.docker.internal"
        version = self.correr("pg_dump", ["--version"]).decode()
        mayor = int(re.search(r"PostgreSQL\) (\d+)", version).group(1))
        if mayor < servidor:
            raise ErrorRespaldo(
                f"pg_dump es versión {mayor} y el servidor es {servidor}. "
                f"Instala el cliente {servidor} o usa --imagen postgres:{servidor}."
            )

    def correr(self, programa: str, args: list[str], entrada: bytes | None = None, carpeta: Path | None = None) -> bytes:
        if self.imagen:
            orden = [self.motor, "run", "--rm", "-i", "--network", "host", "--entrypoint", programa]
            for variable in self.variables:
                orden += ["-e", variable]
            if carpeta:
                orden += ["-v", f"{carpeta}:/trabajo:ro"]
            orden.append(self.imagen)
        else:
            orden = [programa]
        try:
            hecho = subprocess.run([*orden, *args], input=entrada, capture_output=True, env=self.entorno, check=False)
        except FileNotFoundError:
            raise ErrorRespaldo(f"No está instalado {programa}; instálalo o usa --imagen postgres:17.") from None
        if hecho.returncode != 0:
            raise ErrorRespaldo(f"{programa} falló: " + hecho.stderr.decode("utf-8", "replace").strip()[-1500:])
        return hecho.stdout


def _boveda():
    # Sin la variable, la bóveda usa una llave de desarrollo que está en el
    # repositorio: un respaldo así lo abriría cualquiera.
    if not os.environ.get("AUDITORIA_BOVEDA_LLAVE", "").strip():
        raise ErrorRespaldo("Falta AUDITORIA_BOVEDA_LLAVE en el entorno; sin ella el respaldo no quedaría protegido.")
    from cripto import Boveda

    return Boveda()


# ---------------------------------------------------------------------------
# Huella de la base
# ---------------------------------------------------------------------------

_NO_EXTENSION = (
    "NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = '{clase}'::regclass "
    "AND d.objid = {oid} AND d.deptype = 'e')"
)
_REL = "n.nspname = 'public' AND " + _NO_EXTENSION.format(clase="pg_class", oid="c.oid")
_FUN = "n.nspname = 'public' AND " + _NO_EXTENSION.format(clase="pg_proc", oid="p.oid")
_DE_C = "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"

# El segundo argumento `true` quita los paréntesis que sobran: PostgreSQL los
# reescribe distinto al recargar una regla que significa lo mismo.
ESTRUCTURA = {
    "columnas": f"""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid, true), a.attidentity, a.attgenerated
          {_DE_C} JOIN pg_attribute a ON a.attrelid = c.oid
          LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
         WHERE {_REL} AND c.relkind IN ('r','p','v','m') AND a.attnum > 0 AND NOT a.attisdropped""",
    # PostgreSQL 18 además lista los NOT NULL, que ya se comparan en columnas.
    "restricciones": f"""
        SELECT c.relname, r.conname, pg_get_constraintdef(r.oid, true), r.convalidated
          {_DE_C} JOIN pg_constraint r ON r.conrelid = c.oid
         WHERE {_REL} AND r.contype <> 'n'""",
    "indices": f"""
        SELECT c.relname, pg_get_indexdef(i.indexrelid, 0, true), i.indisvalid
          {_DE_C} JOIN pg_index i ON i.indrelid = c.oid WHERE {_REL}""",
    "disparadores": f"""
        SELECT c.relname, pg_get_triggerdef(t.oid, true), t.tgenabled
          {_DE_C} JOIN pg_trigger t ON t.tgrelid = c.oid WHERE {_REL} AND NOT t.tgisinternal""",
    "vistas": f"""
        SELECT c.relname, c.relkind, pg_get_viewdef(c.oid, true), c.reloptions
          {_DE_C} WHERE {_REL} AND c.relkind IN ('v','m')""",
    "aislamiento": f"""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
          {_DE_C} WHERE {_REL} AND c.relkind IN ('r','p')""",
    "politicas": f"""
        SELECT c.relname, p.polname, p.polcmd, p.polpermissive,
               ARRAY(SELECT CASE WHEN x = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x)::text END
                       FROM unnest(p.polroles) x ORDER BY 1),
               pg_get_expr(p.polqual, p.polrelid, true), pg_get_expr(p.polwithcheck, p.polrelid, true)
          {_DE_C} JOIN pg_policy p ON p.polrelid = c.oid WHERE {_REL}""",
    "funciones": f"""
        SELECT p.oid::regprocedure::text, pg_get_functiondef(p.oid)
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE {_FUN} AND p.prokind IN ('f','p')""",
    "tipos": """
        SELECT t.typname, t.typtype, format_type(t.typbasetype, t.typtypmod),
               ARRAY(SELECT e.enumlabel::text FROM pg_enum e WHERE e.enumtypid = t.oid ORDER BY e.enumsortorder),
               ARRAY(SELECT pg_get_constraintdef(r.oid, true) FROM pg_constraint r WHERE r.contypid = t.oid ORDER BY 1)
          FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname = 'public' AND t.typtype IN ('e','d')""",
}

# (clase, objeto, columna, rol, permiso, puede_otorgar); lo del dueño no se compara.
PERMISOS = f"""
    SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, c.oid::regclass::text, '',
           CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee)::text END,
           x.privilege_type, x.is_grantable
      {_DE_C}, aclexplode(COALESCE(c.relacl, acldefault(CASE c.relkind WHEN 'S' THEN 's' ELSE 'r' END::"char", c.relowner))) x
     WHERE {_REL} AND c.relkind IN ('r','p','v','m','S') AND x.grantee <> c.relowner
    UNION ALL
    SELECT 'TABLE', c.oid::regclass::text, a.attname,
           CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee)::text END,
           x.privilege_type, x.is_grantable
      {_DE_C} JOIN pg_attribute a ON a.attrelid = c.oid AND a.attacl IS NOT NULL, aclexplode(a.attacl) x
     WHERE {_REL} AND x.grantee <> c.relowner
    UNION ALL
    SELECT 'ROUTINE', p.oid::regprocedure::text, '',
           CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee)::text END,
           x.privilege_type, x.is_grantable
      FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace,
           aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) x
     WHERE {_FUN} AND p.prokind IN ('f','p') AND x.grantee <> p.proowner
"""

# Permisos que recibirá lo que se cree después con el mismo usuario.
PERMISOS_FUTUROS = """
    SELECT CASE d.defaclobjtype WHEN 'r' THEN 'TABLES' WHEN 'S' THEN 'SEQUENCES'
                                WHEN 'f' THEN 'FUNCTIONS' ELSE 'TYPES' END,
           CASE WHEN x.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee)::text END,
           x.privilege_type, x.is_grantable
      FROM pg_default_acl d JOIN pg_namespace n ON n.oid = d.defaclnamespace, aclexplode(d.defaclacl) x
     WHERE n.nspname = 'public' AND d.defaclrole = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND x.grantee <> d.defaclrole
"""

# El permiso de entrar al esquema: sin él rol_app no ve ninguna tabla.
PERMISOS_ESQUEMA = """
    SELECT pg_get_userbyid(x.grantee)::text, x.privilege_type
      FROM pg_namespace n, aclexplode(n.nspacl) x
     WHERE n.nspname = 'public' AND x.grantee <> 0 AND x.grantee <> n.nspowner
       AND pg_get_userbyid(x.grantee) <> current_user
"""


def _filas(con, consulta: str) -> list[list]:
    filas = [[v if isinstance(v, (bool, list, type(None))) else str(v) for v in f] for f in con.execute(consulta)]
    return sorted(filas, key=lambda f: json.dumps(f, ensure_ascii=False))


def _secuencias(con) -> dict[str, list]:
    nombres = con.execute(f"SELECT c.relname {_DE_C} WHERE {_REL} AND c.relkind = 'S' ORDER BY 1").fetchall()
    return {
        nombre: list(con.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier("public", nombre))).fetchone())
        for (nombre,) in nombres
    }


def huella(con) -> dict:
    """Todo lo que debe ser igual en el origen y en la base restaurada."""
    estructura = {
        nombre: hashlib.sha256(json.dumps(_filas(con, consulta), ensure_ascii=False).encode()).hexdigest()
        for nombre, consulta in ESTRUCTURA.items()
    }
    tablas = {}
    for (nombre,) in con.execute(f"SELECT c.relname {_DE_C} WHERE {_REL} AND c.relkind = 'r' ORDER BY 1").fetchall():
        # Suma de huellas por fila: no depende del orden y cuenta los repetidos.
        filas, suma = con.execute(
            sql.SQL(
                "SELECT count(*), COALESCE(sum(('x' || substr(h, 1, 16))::bit(64)::bigint::numeric), 0)::text || ':' || "
                "COALESCE(sum(('x' || substr(h, 17, 16))::bit(64)::bigint::numeric), 0)::text "
                "FROM (SELECT md5(t::text) AS h FROM {} t) filas"
            ).format(sql.Identifier("public", nombre))
        ).fetchone()
        tablas[nombre] = [filas, suma]
    return {
        "estructura": estructura,
        "tablas": tablas,
        "secuencias": _secuencias(con),
        "permisos": _filas(con, PERMISOS),
        "permisos_futuros": _filas(con, PERMISOS_FUTUROS),
        "permisos_esquema": _filas(con, PERMISOS_ESQUEMA),
    }


def diferencias(origen: dict, destino: dict) -> list[str]:
    salida = []
    for nombre, valor in origen["secuencias"].items():
        # La numeración avanza aunque la foto esté fija: aquí puede ir adelante,
        # nunca atrás, porque repetiría números ya usados.
        if nombre not in destino["secuencias"] or destino["secuencias"][nombre] < valor:
            salida.append(f"secuencias: {nombre}")
    for parte in ("estructura", "tablas"):
        for nombre in sorted(set(origen[parte]) | set(destino[parte])):
            a, b = origen[parte].get(nombre), destino[parte].get(nombre)
            if a != b:
                detalle = f" ({a[0] if a else 'sin tabla'} filas en el origen, {b[0] if b else 'sin tabla'} aquí)" if parte == "tablas" else ""
                salida.append(f"{parte}: {nombre}{detalle}")
    for parte in ("permisos", "permisos_futuros", "permisos_esquema"):
        a, b = ({json.dumps(f) for f in h[parte]} for h in (origen, destino))
        salida += [f"{parte}: falta {f}" for f in sorted(a - b)] + [f"{parte}: sobra {f}" for f in sorted(b - a)]
    return salida


def _roles_de(h: dict, politicas: list[str]) -> list[str]:
    roles = {f[3] for f in h["permisos"]} | {f[1] for f in h["permisos_futuros"]} | {f[0] for f in h["permisos_esquema"]}
    return sorted((roles | set(politicas)) - {"PUBLIC"})


# ---------------------------------------------------------------------------
# Archivos originales
# ---------------------------------------------------------------------------

def _citados(con) -> list[tuple[str, str]] | None:
    """Originales que cita la base, con la huella registrada al recibirlos."""
    if con.execute("SELECT to_regclass('public.trabajos')").fetchone()[0] is None:
        return None
    return con.execute(
        "SELECT DISTINCT parametros->>'ruta_relativa', trim(lower(COALESCE(sha256::text, parametros->>'sha256', ''))) "
        "FROM public.trabajos WHERE parametros->>'ruta_relativa' IS NOT NULL ORDER BY 1"
    ).fetchall()


def _contar(citados: list[tuple[str, str]] | None, objetos: dict[str, dict]) -> dict | None:
    """Cuántos de los originales citados están íntegros entre los disponibles."""
    if citados is None:
        return None
    cuenta = {"citados": len(citados), "integros": 0, "faltantes": 0, "distintos": 0}
    for ruta, esperado in citados:
        objeto = objetos.get(ruta)
        if objeto is None:
            cuenta["faltantes"] += 1
        elif esperado and objeto["sha256"] != esperado:
            cuenta["distintos"] += 1
        else:
            cuenta["integros"] += 1
    return cuenta


def _incompletos(citados: list[tuple[str, str]] | None, objetos: dict[str, dict]) -> list[str]:
    """Los originales citados que no están o no son los que se recibieron."""
    lista = []
    for ruta, esperado in citados or []:
        objeto = objetos.get(ruta)
        if objeto is None:
            lista.append(f"falta: {ruta}")
        elif esperado and objeto["sha256"] != esperado:
            lista.append(f"cambió: {ruta}")
    return lista


def _ficha(datos: bytes) -> dict:
    return {"sha256": hashlib.sha256(datos).hexdigest(), "bytes": len(datos)}


def _recorrer(archivos: bytes | None):
    """(ruta, contenido) de cada original que trae el respaldo."""
    if archivos is None:
        return
    with tarfile.open(fileobj=io.BytesIO(archivos)) as tar:
        for miembro in tar:
            if miembro.isfile() and miembro.name.startswith("archivos/"):
                yield miembro.name.removeprefix("archivos/"), tar.extractfile(miembro).read()


def _fichas(archivos: bytes | None) -> dict[str, dict]:
    return {ruta: _ficha(datos) for ruta, datos in _recorrer(archivos)}


def _empacar_carpeta(carpeta: Path) -> bytes:
    memoria = io.BytesIO()
    with tarfile.open(fileobj=memoria, mode="w") as tar:
        tar.add(carpeta, arcname="archivos")
    return memoria.getvalue()


def _empacar_bucket(deposito, citados: list[tuple[str, str]]) -> bytes:
    """Lee del bucket lo que cita la base. Solo «no existe» cuenta como faltante:
    si el servicio no responde, no hay respaldo."""
    from almacen import ArchivoAusente

    memoria = io.BytesIO()
    with tarfile.open(fileobj=memoria, mode="w") as tar:
        for ruta in sorted({ruta for ruta, _ in citados}):
            try:
                datos = deposito.leer(ruta)
            except (ArchivoAusente, ValueError):  # ValueError: ruta fuera del almacén
                continue
            miembro = tarfile.TarInfo(f"archivos/{ruta}")
            miembro.size, miembro.mtime = len(datos), int(time.time())
            tar.addfile(miembro, io.BytesIO(datos))
    return memoria.getvalue()


def _subir(deposito, archivos: bytes) -> None:
    """Deja los originales en el bucket de destino sin reemplazar ninguno."""
    deposito.comprobar()
    for ruta, datos in _recorrer(archivos):
        try:
            nuevo = deposito.crear(ruta, datos)
        except ValueError as error:
            raise ErrorRespaldo(f"No se pudo subir {ruta}: {error}") from None
        if not nuevo and deposito.leer(ruta) != datos:
            raise ErrorRespaldo(f"El bucket de destino ya tiene otro contenido en {ruta}. No se reemplaza: usa un bucket vacío.")


def _releer(leer, rutas) -> dict[str, dict]:
    """Vuelve a leer del destino cada original; el que falte no aparece."""
    fichas = {}
    for ruta in rutas:
        try:
            fichas[ruta] = _ficha(leer(ruta))
        except FileNotFoundError:
            continue
    return fichas


def _listar(lineas: list[str], maximo: int = 40) -> None:
    for linea in lineas[:maximo]:
        print("  - " + linea, file=sys.stderr)
    if len(lineas) > maximo:
        print(f"  - y {len(lineas) - maximo} más", file=sys.stderr)


def _aviso_parcial(base: str, originales: str, en_bucket: bool) -> None:
    """La base ya quedó cargada y no se puede repetir encima: di qué hay y qué sigue."""
    otro = (
        "Usa el mismo bucket si sus originales están bien; si alguno cambió, usa otro bucket vacío y privado."
        if en_bucket else "Usa otra carpeta vacía en --archivos-destino."
    )
    print(
        "ESTADO PARCIAL: la restauración no terminó. No la uses.\n"
        f"  Base de datos: {base}\n"
        f"  Originales: {originales}\n"
        "Qué hacer:\n"
        "  1. Corrige la causa.\n"
        "  2. Crea otra base nueva y vacía: la de este intento ya tiene datos y no se restaura encima.\n"
        f"  3. {otro}\n"
        "  4. Repite «restaurar» y usa solo la restauración que termine con código 0.",
        file=sys.stderr,
    )


def _aviso_originales(cuenta: dict | None) -> None:
    if cuenta and cuenta["citados"] != cuenta["integros"]:
        print(
            f"AVISO: la base cita {cuenta['citados']} archivo(s) original(es): {cuenta['integros']} íntegro(s), "
            f"{cuenta['faltantes']} sin archivo y {cuenta['distintos']} con contenido distinto.",
            file=sys.stderr,
        )


# ---------------------------------------------------------------------------
# Órdenes
# ---------------------------------------------------------------------------

def _leer(entrada: str) -> tuple[dict, bytes, bytes | None]:
    ruta = Path(entrada)
    if not ruta.is_file():
        raise ErrorRespaldo(f"No existe {ruta}")
    boveda = _boveda()
    try:
        paquete = zipfile.ZipFile(io.BytesIO(boveda.descifrar(ruta.read_text(encoding="utf-8").strip())))
        manifiesto = json.loads(paquete.read("manifiesto.json"))
        volcado = paquete.read("base_datos.dump")
        archivos = paquete.read("archivos.tar") if "archivos.tar" in paquete.namelist() else None
    except Exception:  # noqa: BLE001 - llave equivocada, archivo cortado o alterado
        raise ErrorRespaldo("No se pudo abrir el respaldo: la llave no corresponde o el archivo está dañado.") from None
    if manifiesto.get("formato") != FORMATO:
        raise ErrorRespaldo("El respaldo es de otro formato; usa scripts/restaurar.py.")
    if hashlib.sha256(volcado).hexdigest() != manifiesto["volcado_sha256"]:
        raise ErrorRespaldo("El volcado no coincide con su manifiesto.")
    # Los respaldos anteriores no traen la huella de cada original.
    if "objetos" in manifiesto and _fichas(archivos) != manifiesto["objetos"]:
        raise ErrorRespaldo("Los archivos originales no coinciden con su manifiesto.")
    return manifiesto, volcado, archivos


def _resumen(manifiesto: dict) -> dict:
    h = manifiesto["huella"]
    return {
        "creado_en": manifiesto["creado_en"],
        "servidor": manifiesto["servidor"],
        "tablas": len(h["tablas"]),
        "filas": sum(t[0] for t in h["tablas"].values()),
        "permisos": len(h["permisos"]),
        "roles": manifiesto["roles"],
        "migraciones": manifiesto["migraciones"],
        "originales": manifiesto["originales"],
    }


def crear(opciones) -> int:
    datos = _datos_conexion("RESPALDO_DSN")
    boveda = _boveda()
    salida = Path(opciones.salida)
    if salida.exists():
        raise ErrorRespaldo(f"Ya existe {salida}; no se sobrescribe un respaldo.")
    carpeta = Path(opciones.archivos) if opciones.archivos else None
    if carpeta and not carpeta.is_dir():
        raise ErrorRespaldo(f"No existe la carpeta {carpeta}")
    import almacen

    externo = opciones.bucket or (not carpeta and not opciones.sin_originales and almacen.es_externo())
    deposito = almacen.deposito_externo() if externo else None
    with _conectar(datos) as con:
        servidor = con.info.server_version // 10000
        cliente = Cliente(datos, opciones.imagen, servidor)
        con.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        foto = con.execute("SELECT pg_export_snapshot()").fetchone()[0]
        print("Leyendo la base (solo lectura)...", flush=True)
        secuencias = _secuencias(con)  # antes del volcado: es el mínimo que debe traer
        volcado = cliente.correr(
            "pg_dump", ["-Fc", "--schema=public", f"--snapshot={foto}", "--lock-wait-timeout=30000", "--no-password"]
        )
        h = {**huella(con), "secuencias": secuencias}
        if not h["tablas"]:
            raise ErrorRespaldo("La base no tiene tablas; no se crea un respaldo vacío.")
        politicas = [f[0] for f in con.execute(
            f"SELECT DISTINCT pg_get_userbyid(x)::text {_DE_C} JOIN pg_policy p ON p.polrelid = c.oid, "
            f"unnest(p.polroles) x WHERE {_REL} AND x <> 0")]
        migraciones = None
        if "migraciones_aplicadas" in h["tablas"]:
            migraciones = con.execute("SELECT max(nombre) FROM public.migraciones_aplicadas").fetchone()[0]
        citados = _citados(con)
        manifiesto = {
            "formato": FORMATO,
            "creado_en": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "servidor": servidor,
            "volcado_sha256": hashlib.sha256(volcado).hexdigest(),
            "roles": _roles_de(h, politicas),
            "migraciones": migraciones,
            "huella": h,
        }
        con.execute("ROLLBACK")

    archivos = None
    if deposito:
        print("Leyendo los originales del bucket (solo lectura)...", flush=True)
        archivos = _empacar_bucket(deposito, citados or [])
    elif carpeta:
        archivos = _empacar_carpeta(carpeta)
    manifiesto["objetos"] = _fichas(archivos)
    manifiesto["originales"] = _contar(citados, manifiesto["objetos"])
    if opciones.sin_originales:
        manifiesto["sin_originales"] = True

    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w", compression=zipfile.ZIP_DEFLATED) as paquete:
        paquete.writestr("manifiesto.json", json.dumps(manifiesto, ensure_ascii=False))
        paquete.writestr("base_datos.dump", volcado)
        if archivos is not None:
            paquete.writestr("archivos.tar", archivos)
    if memoria.getbuffer().nbytes > MAXIMO_PAQUETE:
        raise ErrorRespaldo("La base y sus originales pasan de 2 GB, el máximo de un respaldo. No se creó.")

    salida.parent.mkdir(parents=True, exist_ok=True)
    # Se escribe aparte y se relee antes de darlo por bueno: un corte no deja
    # un respaldo a medias con el nombre definitivo.
    descriptor, temporal = tempfile.mkstemp(dir=salida.parent, prefix=".respaldo-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
            archivo.write(boveda.cifrar(memoria.getvalue()))
            archivo.flush()
            os.fsync(archivo.fileno())
        _leer(temporal)
        os.replace(temporal, salida)
    finally:
        Path(temporal).unlink(missing_ok=True)
    print(json.dumps({"archivo": str(salida), "sha256": hashlib.sha256(salida.read_bytes()).hexdigest(), **_resumen(manifiesto)}, ensure_ascii=False, indent=2))
    if _avisar_sin_originales(manifiesto):
        return 0
    faltan = _incompletos(citados, manifiesto["objetos"])
    if not faltan:
        return 0
    _aviso_originales(manifiesto["originales"])
    print("ERROR: el respaldo se guardó, pero está INCOMPLETO. Estos originales que cita la base no van íntegros:", file=sys.stderr)
    _listar(faltan)
    if archivos is None:
        print("Este respaldo no incluye los archivos originales: usa --archivos o --bucket, o --sin-originales si "
              "solo quieres la base.", file=sys.stderr)
    return 1


def _avisar_sin_originales(manifiesto: dict) -> bool:
    """El respaldo se pidió solo de la base: es válido, pero se dice."""
    if not manifiesto.get("sin_originales"):
        return False
    citados = (manifiesto["originales"] or {}).get("citados", 0)
    print(f"AVISO: respaldo solo de la base; no incluye los {citados} archivo(s) original(es) que cita.", file=sys.stderr)
    return True


def revisar(opciones) -> int:
    manifiesto, _, _ = _leer(opciones.entrada)
    print(json.dumps(_resumen(manifiesto), ensure_ascii=False, indent=2))
    cuenta = manifiesto["originales"]
    if _avisar_sin_originales(manifiesto):
        print("El respaldo abre con esta llave. Falta probarlo con «restaurar».")
        return 0
    if cuenta and cuenta["citados"] != cuenta["integros"]:
        _aviso_originales(cuenta)
        print("ERROR: el respaldo abre con esta llave, pero está INCOMPLETO: le faltan originales o cambiaron.", file=sys.stderr)
        return 1
    print("El respaldo abre con esta llave y está completo. Falta probarlo con «restaurar».")
    return 0


def _rol_sql(rol: str):
    return sql.SQL("PUBLIC") if rol == "PUBLIC" else sql.Identifier(rol)


def _igualar_permisos(con, origen: dict) -> None:
    """Repone los permisos futuros y quita los que el destino agregó por su cuenta.

    Una base gestionada puede dar permisos automáticos a otros roles sobre cada
    tabla nueva; si el origen no los tenía, aquí tampoco deben quedar.
    """
    actual = _filas(con, PERMISOS_FUTUROS)
    for lista, otra, accion, hacia in (
        (origen["permisos_futuros"], actual, "GRANT", "TO"), (actual, origen["permisos_futuros"], "REVOKE", "FROM"),
    ):
        for clase, rol, permiso, otorga in lista:
            if [clase, rol, permiso, otorga] in otra:
                continue
            con.execute(sql.SQL(" ").join([
                sql.SQL(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public {accion} {permiso} ON {clase} {hacia}"), _rol_sql(rol),
                sql.SQL("WITH GRANT OPTION" if otorga and accion == "GRANT" else ""),
            ]))
    for clase, objeto, columna, rol, permiso, otorga in _filas(con, PERMISOS):
        if [clase, objeto, columna, rol, permiso, otorga] not in origen["permisos"] and not columna:
            # `objeto` viene de regclass/regprocedure: PostgreSQL ya lo entrega citado.
            con.execute(sql.SQL(" ").join([sql.SQL(f"REVOKE {permiso} ON {clase} {objeto} FROM"), _rol_sql(rol)]))


def restaurar(opciones) -> int:
    datos = _datos_conexion("RESTAURACION_DSN")
    manifiesto, volcado, archivos = _leer(opciones.entrada)
    destino_archivos = Path(opciones.archivos_destino) if opciones.archivos_destino else None
    if destino_archivos and destino_archivos.exists() and any(destino_archivos.iterdir()):
        raise ErrorRespaldo(f"La carpeta {destino_archivos} no está vacía.")
    if (destino_archivos or opciones.bucket_destino) and archivos is None:
        raise ErrorRespaldo("Este respaldo no incluye archivos originales.")
    deposito = None
    if opciones.bucket_destino:
        from almacen import deposito_externo

        deposito = deposito_externo()
    with _conectar(datos) as con:
        ocupada = con.execute(
            "SELECT (SELECT count(*) FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace)"
            " + (SELECT count(*) FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace)"
            " + (SELECT count(*) FROM pg_type t WHERE t.typnamespace = 'public'::regnamespace)"
        ).fetchone()[0]
        if ocupada:
            raise ErrorRespaldo("La base de destino no está vacía. No se tocó nada: crea una base nueva y repite.")
        servidor = con.info.server_version // 10000
        if servidor < manifiesto["servidor"]:
            raise ErrorRespaldo(f"El destino es PostgreSQL {servidor} y el respaldo viene de {manifiesto['servidor']}.")
        cliente = Cliente(datos, opciones.imagen, servidor)
        existentes = {f[0] for f in con.execute("SELECT rolname::text FROM pg_roles")}
        faltan = [r for r in manifiesto["roles"] if r not in existentes]
        if faltan and not opciones.crear_roles:
            raise ErrorRespaldo(f"Faltan roles en el destino: {', '.join(faltan)}. Créalos o agrega --crear-roles.")
        for rol in faltan:
            con.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOCREATEDB NOCREATEROLE").format(sql.Identifier(rol)))
        if "rol_app" in manifiesto["roles"]:
            elevado = con.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = 'rol_app'").fetchone()[0]
            if elevado:
                raise ErrorRespaldo("rol_app puede saltarse el aislamiento entre empresas en el destino; corrígelo antes.")

        if deposito:
            # Antes que la base: si el bucket falla, la base sigue vacía y basta repetir.
            print("Subiendo los originales al bucket de destino...", flush=True)
            _subir(deposito, archivos)

        print("Cargando en la base vacía (todo o nada)...", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix="restauracion-") as temporal:
                lista = Path(temporal) / "contenido.lst"
                # El esquema public ya existe, y los permisos futuros van a nombre
                # del dueño anterior: esos se reponen abajo para el usuario actual.
                lista.write_text("\n".join(
                    linea for linea in cliente.correr("pg_restore", ["-l"], volcado).decode("utf-8").splitlines()
                    if not re.match(r"\d+; \d+ \d+ (SCHEMA - public |COMMENT - SCHEMA public |DEFAULT ACL )", linea)
                ) + "\n", encoding="utf-8")
                ruta_lista = "/trabajo/contenido.lst" if opciones.imagen else str(lista)
                cliente.correr(
                    "pg_restore",
                    ["-d", datos["dbname"], "--no-owner", "--single-transaction", "--exit-on-error", "--no-password", "-L", ruta_lista],
                    volcado, Path(temporal),
                )
        except ErrorRespaldo as error:
            if not deposito:
                raise
            raise ErrorRespaldo(
                f"{error}\nLos originales ya están en el bucket de destino y la base sigue vacía. Corrige la causa y "
                "repite con la misma base y el mismo bucket."
            ) from None
        try:
            origen = manifiesto["huella"]
            with con.transaction():
                _igualar_permisos(con, origen)
            if "rol_app" in manifiesto["roles"]:
                if not con.execute("SELECT pg_has_role(current_user, 'rol_app', 'SET')").fetchone()[0]:
                    con.execute("GRANT rol_app TO CURRENT_USER")
            print("Comparando con el origen...", flush=True)
            distintas = diferencias(origen, huella(con))
            citados = _citados(con)
        except (psycopg.Error, ErrorRespaldo) as error:
            print(f"ERROR: {str(error).strip()[:500]}", file=sys.stderr)
            pendientes = "subidos, sin comprobar." if deposito else "NO restaurados." if archivos else "este respaldo no los incluye."
            _aviso_parcial("cargada, sin comprobar que sea igual al origen.", pendientes, bool(deposito))
            return 1

    esperados, leidos, fallo = _fichas(archivos), {}, None
    try:
        if destino_archivos:
            from restaurar import _extraer_tar

            _extraer_tar(archivos, destino_archivos)
            leidos = _releer(lambda ruta: (destino_archivos / "archivos" / ruta).read_bytes(), esperados)
        elif deposito:
            leidos = _releer(deposito.leer, esperados)
        elif esperados:
            print("AVISO: el respaldo trae originales y no se restauraron; usa --archivos-destino o --bucket-destino.", file=sys.stderr)
    except (OSError, ValueError, tarfile.TarError) as error:  # incluye el almacén, que nunca cita sus llaves
        fallo = str(error)
    if distintas:
        print("ERROR: lo restaurado no es igual al origen. No la uses:", file=sys.stderr)
        _listar(distintas)
    danados = []
    if fallo is None and (destino_archivos or deposito):
        danados = [f"original: {ruta}" for ruta in esperados if leidos.get(ruta) != esperados[ruta]]
    if fallo is not None or danados:
        if fallo is not None:
            motivo = f"NO comprobados ({fallo})." if deposito else f"NO restaurados ({fallo})."
        else:
            print("ERROR: estos originales no quedaron iguales a los del respaldo:", file=sys.stderr)
            _listar(danados)
            motivo = f"NO quedaron iguales {len(danados)} de {len(esperados)} (lista de arriba)."
        _aviso_parcial(
            "restaurada, pero NO es igual al origen (lista de arriba)." if distintas else "restaurada y comprobada igual al origen.",
            motivo, bool(deposito),
        )
    if distintas or danados or fallo is not None:
        return 1
    cuenta = _contar(citados, leidos)
    _aviso_originales(cuenta)
    print(json.dumps({**_resumen(manifiesto), "originales": cuenta}, ensure_ascii=False, indent=2))
    print("Restauración comprobada: datos, estructura, aislamiento y permisos iguales al origen.")
    if leidos:
        print(f"{len(leidos)} original(es) comprobado(s) por su huella SHA-256.")
    return 0


def main(argv: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description="Respaldo y restauración por conexión directa.")
    ordenes = analizador.add_subparsers(dest="orden", required=True)
    o = ordenes.add_parser("crear", help="Respalda la base de RESPALDO_DSN (solo lectura)")
    o.add_argument("--salida", required=True, help="Archivo .pqc nuevo")
    de = o.add_mutually_exclusive_group()
    de.add_argument("--archivos", help="Carpeta de originales (AUDITORIA_ARCHIVOS) para incluirla")
    de.add_argument("--bucket", action="store_true", help="Incluye los originales del bucket configurado en AUDITORIA_S3_*")
    de.add_argument("--sin-originales", action="store_true", help="Respalda solo la base, a propósito, aunque cite originales")
    o.add_argument("--imagen", help="Imagen con el cliente, por ejemplo postgres:17")
    o = ordenes.add_parser("revisar", help="Abre el respaldo sin conectarse a ninguna base")
    o.add_argument("--entrada", required=True)
    o = ordenes.add_parser("restaurar", help="Carga el respaldo en la base vacía de RESTAURACION_DSN y la compara")
    o.add_argument("--entrada", required=True)
    a = o.add_mutually_exclusive_group()
    a.add_argument("--archivos-destino", help="Carpeta vacía donde extraer los originales")
    a.add_argument("--bucket-destino", action="store_true", help="Sube los originales al bucket privado configurado en AUDITORIA_S3_*")
    o.add_argument("--crear-roles", action="store_true", help="Crea, sin acceso, los roles que falten")
    o.add_argument("--imagen", help="Imagen con el cliente, por ejemplo postgres:17")
    opciones = analizador.parse_args(argv)
    try:
        return {"crear": crear, "revisar": revisar, "restaurar": restaurar}[opciones.orden](opciones)
    except ErrorRespaldo as error:
        print(f"ERROR: {error}", file=sys.stderr)
    except psycopg.Error as error:
        print(f"ERROR de base de datos ({type(error).__name__}): {str(error).strip()[:500]}", file=sys.stderr)
    except OSError as error:  # incluye el almacén de originales, que nunca cita sus llaves
        print(f"ERROR: {error}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
