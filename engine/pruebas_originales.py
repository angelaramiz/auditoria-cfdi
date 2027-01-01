"""Pruebas H5-F3: un archivo original que falta se dice, no se omite.

Usa una base desechable (DATABASE_URL) y datos inventados. Cubre el almacén, los
tres lectores (Fuente de verdad, reproceso y pólizas), el worker y la reposición.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import uuid
import zipfile
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

FALLOS: list[str] = []
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
RFC = "ORI240516AB1"
UUID_F = "11111111-1111-1111-1111-111111111111"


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


def probar_almacen(raiz: pathlib.Path) -> None:
    import almacen

    print("Almacén")
    datos = b"<original/>"
    sha = hashlib.sha256(datos).hexdigest()
    meta = almacen.guardar("emp-a", "t1", "uno.xml", datos)
    ruta = meta["ruta_relativa"]
    revisar(almacen.leer(ruta, sha) == datos, "se lee lo que se guardó y coincide su huella")
    with almacen.como_archivo(ruta, sha) as archivo:
        revisar(archivo.read_bytes() == datos, "se puede abrir como archivo")
    revisar(not list(raiz.rglob(".parcial-*")), "guardar no deja archivos parciales")
    revisar(almacen.reponer("emp-a", ruta, sha, datos) is False, "un original íntegro no se vuelve a escribir")
    (raiz / ruta).write_bytes(b"otro")
    revisar(lanza(almacen.ArchivoAlterado, almacen.leer, ruta, sha) is not None, "un original cambiado se distingue")
    revisar(lanza(almacen.ArchivoAlterado, almacen.como_archivo(ruta, sha).__enter__) is not None,
            "un original cambiado tampoco se abre como archivo")
    revisar(almacen.reponer("emp-a", ruta, sha, datos) is True and almacen.leer(ruta, sha) == datos,
            "un original cambiado se repone con los mismos bytes")
    (raiz / ruta).unlink()
    revisar(lanza(almacen.ArchivoAusente, almacen.leer, ruta) is not None, "un original perdido se distingue")
    revisar(lanza(almacen.ArchivoAlterado, almacen.reponer, "emp-a", ruta, sha, b"falso") is not None
            and not (raiz / ruta).exists(), "otra huella no repone el original")
    revisar(lanza(ValueError, almacen.reponer, "emp-b", ruta, sha, datos) is not None
            and not (raiz / ruta).exists(), "una empresa no repone archivos de otra")
    revisar(lanza(ValueError, almacen.leer, "../../etc/passwd") is not None, "no se lee fuera del almacén")
    revisar(lanza(almacen.ArchivoAusente, almacen.leer, "") is not None, "un trabajo sin ruta se reporta como ausente")
    os.environ["AUDITORIA_ALMACEN"] = "memoria"
    try:
        revisar(lanza(almacen.ErrorAlmacen, almacen.guardar, "emp-a", "t2", "dos.xml", datos) is not None
                and not (raiz / "emp-a" / "t2").exists(),
                "un almacén no disponible se rechaza y no cae al disco en silencio")
        memoria: dict[str, bytes] = {}

        class DepositoMemoria:
            def escribir(self, clave, contenido):
                memoria[clave] = contenido

            def leer(self, clave):
                if clave not in memoria:
                    raise almacen.ArchivoAusente(clave)
                return memoria[clave]

        almacen._DEPOSITOS["memoria"] = DepositoMemoria
        ruta2 = almacen.guardar("emp-a", "t2", "dos.xml", datos)["ruta_relativa"]
        with almacen.como_archivo(ruta2, sha) as archivo:
            revisar(archivo.name == "dos.xml" and archivo.read_bytes() == datos,
                    "otro depósito funciona sin cambiar a quien lo usa")
        memoria.clear()
        revisar(almacen.reponer("emp-a", ruta2, sha, datos) and almacen.leer(ruta2, sha) == datos,
                "otro depósito también repone")
    finally:
        almacen._DEPOSITOS.pop("memoria", None)
        os.environ.pop("AUDITORIA_ALMACEN", None)


def _zip(archivos: dict[str, bytes]) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as paquete:
        for nombre, datos in archivos.items():
            paquete.writestr(nombre, datos)
    return salida.getvalue()


def _xlsx(folio: str, extra: str = "") -> bytes:
    from muestras import crear_xlsx

    with tempfile.TemporaryDirectory() as carpeta:
        filas = [["Folio fiscal", "Total"], [folio, "1160.00"], [extra, ""]]
        return pathlib.Path(crear_xlsx(pathlib.Path(carpeta) / "libro.xlsx", filas)).read_bytes()


def probar_procedencia_alterada(con, tenant: str, raiz: pathlib.Path, trabajo) -> None:
    """H5F3-1: un original cambiado no decide de dónde vino la factura."""
    import paneles_control

    print("Reproceso con originales cambiados")

    def registrar(nombre: str, datos: bytes, folio: str) -> tuple[str, pathlib.Path]:
        tid, ruta = trabajo(con, nombre, datos)
        lote = con.execute(
            "INSERT INTO importaciones (tenant_id, origen, archivos) VALUES (%s, 'prueba', 1) RETURNING id", (tenant,)
        ).fetchone()["id"]
        con.execute(
            "INSERT INTO importacion_archivos (tenant_id, importacion_id, nombre, sha256, estado, uuid_cfdi) "
            "VALUES (%s, %s, %s, %s, 'ACEPTADO', %s)",
            (tenant, lote, nombre, hashlib.sha256(datos).hexdigest(), folio),
        )
        con.execute("UPDATE trabajos SET resultado = jsonb_build_object('importacion_id', %s::text) WHERE id = %s",
                    (str(lote), tid))
        con.commit()
        return tid, raiz / ruta

    def procedencia(folio: str, xml_hash: str | None = None):
        fila = {"id": str(uuid.uuid4()), "xml_hash": xml_hash, "uuid_cfdi": folio, "procedencia": None,
                "desglose_impuestos": False}
        try:
            return paneles_control._procedencia_para_reproceso(con, tenant, fila)
        except paneles_control.ErrorPanel as error:
            return error

    def rechaza(resultado, nombre: str) -> bool:
        return (isinstance(resultado, paneles_control.ErrorPanel) and resultado.status == 409
                and f"«{nombre}»" in str(resultado) and "ya no es el mismo" in str(resultado))

    for clase, hacer in (
        ("excel", _xlsx),
        ("csv", lambda folio, extra="": f"Folio fiscal,Total\n{folio},1160.00\n{extra}".encode()),
        ("pdf", lambda folio, extra="": f"%PDF-1.4\n{folio}\n{extra}".encode()),
    ):
        nombre = f"libro.{'xlsx' if clase == 'excel' else clase}"
        folio = str(uuid.uuid4())
        datos = hacer(folio)
        _, disco = registrar(nombre, datos, folio)
        revisar(procedencia(folio) == clase, f"{clase}: con el original íntegro se sabe el origen")
        disco.write_bytes(hacer(folio, "cambio"))
        revisar(rechaza(procedencia(folio), nombre),
                f"{clase}: un original cambiado que conserva el folio se rechaza y se nombra")
        fila = {"xml_hash": None, "uuid_cfdi": folio}
        revisar(paneles_control._recuperar_procedencia_guardada(con, tenant, fila) is None,
                f"{clase}: tampoco se usa si quien llama no pide el detalle")
        _, copia = registrar(f"copia-{nombre}", hacer(folio, "otra copia"), folio)
        revisar(procedencia(folio) == clase, f"{clase}: una copia íntegra gana a la cambiada")
        copia.unlink()
        disco.write_bytes(datos)
        revisar(procedencia(folio) == clase, f"{clase}: al restaurar los bytes se vuelve a saber el origen")

    folio = str(uuid.uuid4())
    cfdi = (FIX / "01_pue_correcta.xml").read_bytes().replace(UUID_F.encode(), folio.encode())
    _, disco = registrar("factura.xml", cfdi, folio)
    registrar("resumen.csv", f"Folio fiscal,Total\n{folio},1160.00\n".encode(), folio)
    disco.write_bytes(b"ya no es un xml")
    revisar(rechaza(procedencia(folio), "factura.xml"),
            "un XML cambiado no deja que un CSV íntegro del mismo folio decida el origen")
    folio = str(uuid.uuid4())
    _, disco = registrar("lote.zip", _zip({"a.csv": f"Folio fiscal\n{folio}\n".encode()}), folio)
    registrar("resumen2.csv", f"Folio fiscal,Total\n{folio},1160.00\n".encode(), folio)
    disco.write_bytes(_zip({"a.csv": f"Folio fiscal\n{folio}\ncambio\n".encode()}))
    revisar(rechaza(procedencia(folio), "lote.zip"), "de un ZIP cambiado no se supone qué traía")

    folio = str(uuid.uuid4())
    cfdi = (FIX / "01_pue_correcta.xml").read_bytes().replace(UUID_F.encode(), folio.encode())
    sha = hashlib.sha256(cfdi).hexdigest()
    hoja = f"Folio fiscal,Total\n{folio},1160.00\n".encode()
    _, disco = registrar("entrega.zip", _zip({"factura.xml": cfdi}), folio)
    disco.write_bytes(_zip({"factura.xml": cfdi, "hoja.csv": hoja}))
    revisar(procedencia(folio, sha) == "xml", "un ZIP reempacado con el XML exacto de la factura sí comprueba su origen")
    disco.write_bytes(_zip({"factura.xml": cfdi + b"\n", "hoja.csv": hoja}))
    revisar(rechaza(procedencia(folio, sha), "entrega.zip"), "si el XML de adentro también cambió, se rechaza")
    disco.write_bytes(b"PK\x03\x04 roto")
    revisar(rechaza(procedencia(folio, sha), "entrega.zip"), "si el ZIP cambiado ni siquiera abre, se rechaza sin tronar")


def probar_rep_alterado(con, tenant: str, raiz: pathlib.Path, trabajo) -> None:
    """H5F3-2: las fechas de pago no salen de un complemento cambiado."""
    import polizas_contables

    print("Complemento de pago con el original cambiado")
    base = (FIX / "08_rep_pago.xml").read_bytes()

    def caso(nombre: str, envolver, alterar) -> None:
        uuid_rep = str(uuid.uuid4())
        rep = base.replace(b"88888888-8888-8888-8888-888888888888", uuid_rep.encode())
        datos = envolver(rep)
        _, ruta = trabajo(con, nombre, datos, uuid_cfdi=uuid_rep)
        disco = raiz / ruta

        def fechas():
            comp = {"id": str(uuid.uuid4()), "uuid_rep": uuid_rep, "fechas_pago": None}
            faltantes: list[dict] = []
            salida = polizas_contables._fechas_pago_complemento(con, tenant, comp, faltantes)
            propios = [f for f in faltantes if f["archivo"] == nombre]
            return salida, propios, faltantes

        bien = [date(2026, 11, 25)]
        salida, propios, _ = fechas()
        revisar(salida == bien and not propios, f"{nombre}: con el original íntegro se leen las fechas")
        for texto, cambiado in alterar(rep):
            disco.write_bytes(cambiado)
            salida, propios, faltantes = fechas()
            revisar(salida is None and [f.get("estado") for f in propios] == ["alterado"],
                    f"{nombre}: {texto}, no se usan sus fechas")
            motivo, detalle = polizas_contables._motivo_fechas_sin_comprobar(con, tenant, uuid_rep, faltantes)
            revisar(f"«{nombre}» ya no es el mismo que se recibió" in motivo and detalle.get("original") == "alterado",
                    f"{nombre}: {texto}, el motivo dice que cambió")
        _, ruta_copia = trabajo(con, f"copia-{nombre}", envolver(rep + b"\n"), uuid_cfdi=uuid_rep)
        revisar(fechas()[0] == bien, f"{nombre}: una copia íntegra sí da las fechas")
        (raiz / ruta_copia).unlink()
        disco.write_bytes(datos)
        revisar(fechas()[0] == bien, f"{nombre}: al restaurar los bytes vuelven las fechas correctas")

    def otra_fecha(rep: bytes) -> bytes:
        return rep.replace(b'FechaPago="2026-11-25', b'FechaPago="2026-11-03')

    caso("pago.xml", lambda rep: rep, lambda rep: (
        ("cambiado con las mismas fechas", rep + b" "),
        ("cambiado con otra fecha", otra_fecha(rep)),
        ("cambiado sin el folio", b"<otro/>"),
    ))
    caso("pagos.zip", lambda rep: _zip({"rep.xml": rep}), lambda rep: (
        ("ZIP cambiado con otra fecha", _zip({"rep.xml": otra_fecha(rep)})),
        ("ZIP dañado", _zip({"rep.xml": rep})[:-40]),
    ))

    uuid_rep = str(uuid.uuid4())
    trabajo(con, "danado.zip", b"PK\x03\x04 no es un paquete", uuid_cfdi=uuid_rep)
    faltantes: list[dict] = []
    comp = {"id": str(uuid.uuid4()), "uuid_rep": uuid_rep, "fechas_pago": None}
    revisar(polizas_contables._fechas_pago_complemento(con, tenant, comp, faltantes) is None
            and [f.get("estado") for f in faltantes if f["archivo"] == "danado.zip"] == ["ilegible"],
            "un ZIP que llegó dañado se registra como ilegible")
    motivo, _ = polizas_contables._motivo_fechas_sin_comprobar(con, tenant, uuid_rep, faltantes)
    revisar("«danado.zip» no se pudo leer" in motivo, "y el motivo dice que no se pudo leer")


def probar_con_base(raiz: pathlib.Path) -> None:
    import psycopg
    from psycopg.rows import dict_row

    import almacen
    import contrato_ingesta
    import paneles_control
    import polizas_contables
    import verdad
    import worker

    dsn = os.environ["DATABASE_URL"]
    xml = (FIX / "01_pue_correcta.xml").read_bytes()
    sha = hashlib.sha256(xml).hexdigest()

    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))
        tenant = str(con.execute(
            "INSERT INTO tenants (rfc, nombre) VALUES (%s, 'Empresa de prueba') RETURNING id", (RFC,)
        ).fetchone()[0])

    def conectar():
        con = psycopg.connect(dsn, row_factory=dict_row)
        con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
        return con

    def trabajo(con, nombre: str, datos: bytes, estado="terminado", **extra) -> tuple[str, str]:
        tid = str(uuid.uuid4())
        meta = almacen.guardar(tenant, tid, nombre, datos)
        con.execute(
            "INSERT INTO trabajos (id, tenant_id, tipo, estado, parametros, sha256) "
            "VALUES (%s, %s, 'importacion', %s, %s::jsonb, %s)",
            (tid, tenant, estado, json.dumps({
                "ruta_relativa": meta["ruta_relativa"], "nombre_original": nombre, "sha256": meta["sha256"], **extra,
            }), meta["sha256"]),
        )
        con.commit()
        return tid, meta["ruta_relativa"]

    factura = {"id": str(uuid.uuid4()), "xml_hash": sha, "uuid_cfdi": UUID_F}
    eventos: list[str] = []

    def bitacora(_con, _tenant, _usuario, evento, _detalle):
        eventos.append(evento)

    try:
        with conectar() as con:
            print("Fuente de verdad")
            datos, falta = verdad.localizar_xml(con, tenant, factura)
            revisar(datos is None and falta is None, "sin registro del archivo no se afirma que existió")
            revisar("ya no está" not in verdad._motivo_sin_xml(falta), "y el motivo no dice que se perdió")
            _, ruta1 = trabajo(con, "uno.xml", xml)
            (raiz / ruta1).unlink()
            datos, falta = verdad.localizar_xml(con, tenant, factura)
            motivo = verdad._motivo_sin_xml(falta)
            revisar(datos is None and falta and falta["falta"] == "ausente", "un original perdido se reporta como ausente")
            revisar("«uno.xml»" in motivo and "ya no está en el almacén" in motivo, "el motivo nombra el archivo perdido")

            print("Reproceso")
            fila = {**factura, "procedencia": None, "desglose_impuestos": False}
            error = lanza(paneles_control.ErrorPanel, paneles_control._procedencia_para_reproceso, con, tenant, fila)
            revisar(error is not None and "«uno.xml»" in str(error) and "ya no está en el almacén" in str(error),
                    "el reproceso dice qué original se perdió")
            (raiz / ruta1).write_bytes(xml + b" ")
            error = lanza(paneles_control.ErrorPanel, paneles_control._procedencia_para_reproceso, con, tenant, fila)
            revisar(error is not None and "ya no es el mismo" in str(error), "el reproceso distingue un original cambiado")
            (raiz / ruta1).unlink()
            otra = {**fila, "xml_hash": "0" * 64, "uuid_cfdi": str(uuid.uuid4())}
            error = lanza(paneles_control.ErrorPanel, paneles_control._procedencia_para_reproceso, con, tenant, otra)
            revisar(error is not None and "no se encontró su archivo original" in str(error),
                    "sin registro del original se conserva el aviso de siempre")

            print("Fechas de pago del complemento")
            uuid_rep = str(uuid.uuid4())
            comp = {"id": str(uuid.uuid4()), "uuid_rep": uuid_rep, "fechas_pago": None}
            faltantes: list[dict] = []
            revisar(polizas_contables._fechas_pago_complemento(con, tenant, comp, faltantes) is None and len(faltantes) == 1,
                    "los originales que no se pudieron revisar se cuentan")
            texto, _ = polizas_contables._motivo_fechas_sin_comprobar(con, tenant, uuid_rep, faltantes)
            revisar("1 archivos originales" in texto and "«" not in texto, "no se atribuye al complemento un archivo ajeno")
            _, ruta_rep = trabajo(con, "rep.xml", b"<rep/>", uuid_cfdi=uuid_rep)
            (raiz / ruta_rep).unlink()
            faltantes = []
            polizas_contables._fechas_pago_complemento(con, tenant, comp, faltantes)
            texto, detalle = polizas_contables._motivo_fechas_sin_comprobar(con, tenant, uuid_rep, faltantes)
            revisar("«rep.xml»" in texto and detalle.get("original") == "no_disponible",
                    "el bloqueo nombra el original perdido del complemento")
            texto, detalle = polizas_contables._motivo_fechas_sin_comprobar(con, tenant, uuid_rep, [])
            revisar(texto == "No se pudieron comprobar las fechas de pago; vuelve a cargar el XML." and not detalle,
                    "sin originales perdidos el bloqueo no cambia")

            probar_procedencia_alterada(con, tenant, raiz, trabajo)
            probar_rep_alterado(con, tenant, raiz, trabajo)

            print("Volver a subir")
            antes = con.execute("SELECT count(*) AS n FROM trabajos").fetchone()["n"]
            r = contrato_ingesta.recibir_archivo(con, tenant, "uno.xml", xml, origen="api", bitacora=bitacora)
            con.commit()
            despues = con.execute("SELECT count(*) AS n FROM trabajos").fetchone()["n"]
            revisar(r["duplicado"] and r.get("original_repuesto") is True and antes == despues,
                    "por canal, el mismo archivo repone el original sin importar dos veces")
            revisar("archivo_original_repuesto" in eventos, "la reposición queda en la bitácora")
            revisar(verdad.localizar_xml(con, tenant, factura)[0] == xml, "la Fuente de verdad vuelve a leer el original")
            revisar(paneles_control._procedencia_para_reproceso(con, tenant, {**fila}) == "xml",
                    "el reproceso vuelve a saber que vino de XML")
            con.rollback()
            con.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            eventos.clear()
            r = contrato_ingesta.recibir_archivo(con, tenant, "uno.xml", xml, origen="api", bitacora=bitacora)
            revisar("original_repuesto" not in r and eventos == ["archivo_canal_duplicado"],
                    "con el original íntegro el duplicado se comporta como siempre")
            con.commit()
            (raiz / ruta1).unlink()
            eventos.clear()
            escribir = almacen.DepositoLocal.escribir

            def disco_lleno(self, clave, datos):
                raise OSError(28, "No space left on device")

            almacen.DepositoLocal.escribir = disco_lleno
            try:
                r = contrato_ingesta.recibir_archivo(con, tenant, "uno.xml", xml, origen="api", bitacora=bitacora)
            finally:
                almacen.DepositoLocal.escribir = escribir
            con.commit()
            revisar(r["duplicado"] and r.get("original_repuesto") is False
                    and eventos == ["archivo_original_no_repuesto", "archivo_canal_duplicado"],
                    "si no se puede reponer, el duplicado se acepta y el fallo se dice")
            trabajo(con, "uno-otra-vez.xml", xml)
            datos, origen = verdad.localizar_xml(con, tenant, factura)
            revisar(datos == xml and origen["archivo"] == "uno-otra-vez.xml",
                    "subido de nuevo desde la pantalla, se usa el que sí está")
            (raiz / ruta1).write_bytes(xml + b" ")
            datos, origen = verdad.localizar_xml(con, tenant, factura)
            revisar(datos == xml, "un original íntegro gana a uno cambiado")

            print("Worker")
            for nombre, cambio, esperado in (
                ("perdido.xml", None, "ya no está en el almacén"),
                ("cambiado.xml", b"<otro/>", "no es el que se recibió"),
            ):
                tid, ruta = trabajo(con, nombre, xml, estado="procesando")
                (raiz / ruta).unlink()
                if cambio:
                    (raiz / ruta).write_bytes(cambio)
                fila_t = dict(con.execute("SELECT * FROM trabajos WHERE id = %s", (tid,)).fetchone())
                con.commit()
                salida = worker.procesar_trabajo(fila_t, dsn)
                revisar(salida["estado"] == "fallido" and nombre in salida["error"] and esperado in salida["error"],
                        f"un trabajo con el archivo {nombre.split('.')[0]} falla y dice cuál es")
            revisar(con.execute("SELECT count(*) AS n FROM facturas").fetchone()["n"] == 0,
                    "un archivo cambiado no crea facturas")
    finally:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))


def probar_subida() -> None:
    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    from api import aplicacion

    dsn = os.environ["DATABASE_URL"]
    clave = "Clave-Originales-2027"

    def borrar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))

    print("Subida desde la pantalla")
    borrar()
    try:
        empresa = api_cli.crear_empresa("Empresa de prueba", RFC)
        api_cli.crear_usuario(RFC, "admin@originales.mx", "Admin", "administrador", clave)
        cliente = TestClient(aplicacion, raise_server_exceptions=False)
        token = cliente.post(
            "/api/v1/sesiones", json={"empresa": RFC, "email": "admin@originales.mx", "password": clave}
        ).json()["token"]

        def subir():
            return cliente.post(
                "/api/v1/archivos", headers={"Authorization": f"Bearer {token}"},
                files={"archivo": ("uno.xml", (FIX / "01_pue_correcta.xml").read_bytes(), "application/xml")},
            )

        def trabajos() -> int:
            with psycopg.connect(dsn) as con:
                return con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s", (str(empresa),)).fetchone()[0]

        os.environ["AUDITORIA_ALMACEN"] = "no-existe"
        try:
            r = subir()
        finally:
            os.environ.pop("AUDITORIA_ALMACEN", None)
        revisar(r.status_code == 503 and "no se importó nada" in r.text and trabajos() == 0,
                "si el original no se puede guardar, se avisa y no queda un trabajo sin archivo")
        revisar(subir().status_code == 202 and trabajos() == 1, "al volver el almacén, la subida funciona")
    finally:
        borrar()


def main() -> int:
    if not os.environ.get("DATABASE_URL"):
        print("Falta DATABASE_URL con una base desechable.")
        return 1
    with tempfile.TemporaryDirectory(prefix="auditoria_originales_") as carpeta:
        raiz = pathlib.Path(carpeta) / "archivos"
        os.environ["AUDITORIA_ARCHIVOS"] = str(raiz)
        probar_almacen(raiz)
        probar_con_base(raiz)
        probar_subida()
    print()
    print("Todas las pruebas de originales pasan" if not FALLOS else f"{len(FALLOS)} fallas: {FALLOS}")
    return 1 if FALLOS else 0


if __name__ == "__main__":
    raise SystemExit(main())
