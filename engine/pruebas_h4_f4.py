"""Pruebas H4-F4 (Auditoría): Excel real, permisos, bitácora, límite y copia.

    python engine/pruebas_h4_f4.py

Datos sintéticos sobre PostgreSQL local desechable. Servicio Auditoría.
"""

from __future__ import annotations

import csv
import io
import json
import os
import pathlib
import re
import subprocess
import sys
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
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


DSN = _dsn()
if not DSN:
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de H4-F4.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import exportacion  # noqa: E402
import worker  # noqa: E402
import xlsx_export  # noqa: E402
from api import aplicacion  # noqa: E402
from xlsx_lector_prueba import leer_xlsx_crudo  # noqa: E402

RFC = "H4F4261226F41"
PWD = "Clave-H4F4-2026"
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_06 = "66666666-6666-6666-6666-666666666666"
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
FIXTURES = (
    "01_pue_correcta.xml",
    "02_iva_tasa_invalida.xml",
    "03_exento.xml",
    "04_retenciones_honorarios.xml",
    "05_usd_sin_tipo_cambio.xml",
    "06_nota_credito_sin_relacion.xml",
    "09_ppd_factura.xml",
    "14_ppd_factura_2.xml",
)
cliente = TestClient(aplicacion)


def cab(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(email: str) -> str:
    r = cliente.post("/api/v1/sesiones", json={"empresa": RFC, "email": email, "password": PWD})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def subir(token: str, nombre: str) -> None:
    texto = (FIX / nombre).read_text(encoding="utf-8").replace("GHA180912Q34", RFC)
    r = cliente.post(
        "/api/v1/archivos",
        headers=cab(token),
        files={"archivo": (nombre, texto.encode("utf-8"), "application/xml")},
    )
    assert r.status_code == 202, r.text


def aplicar_migraciones() -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True,
        text=True,
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)


def textos_de_fila(celdas: dict[int, dict]) -> dict[int, object]:
    return {col: c["valor"] for col, c in celdas.items()}


def totales_del_libro(libro: dict, fila_inicio: int) -> dict[str, object]:
    salida: dict[str, object] = {}
    for numero, celdas in libro["filas"].items():
        if numero < fila_inicio:
            continue
        primera = celdas.get(1)
        segunda = celdas.get(2)
        if primera and isinstance(primera["valor"], str) and segunda:
            salida[primera["valor"]] = segunda["valor"]
    return salida


def main() -> int:
    aplicar_migraciones()
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))
    empresa = str(api_cli.crear_empresa("H4-F4 Exportación", RFC))
    for email, nombre, rol in (
        ("admin.h4f4@prueba.mx", "Admin H4F4", "administrador"),
        ("fiscal.h4f4@prueba.mx", "Fiscal H4F4", "fiscalista"),
        ("auditor.h4f4@prueba.mx", "Auditor H4F4", "auditor"),
        ("captura.h4f4@prueba.mx", "Captura H4F4", "capturista"),
    ):
        api_cli.crear_usuario(RFC, email, nombre, rol, PWD)
    tok_admin = login("admin.h4f4@prueba.mx")
    tok_fiscal = login("fiscal.h4f4@prueba.mx")
    tok_auditor = login("auditor.h4f4@prueba.mx")
    tok_captura = login("captura.h4f4@prueba.mx")

    try:
        print("Datos sintéticos: carga, proceso y celdas de terceros")
        for nombre in FIXTURES:
            subir(tok_admin, nombre)
        for _ in FIXTURES:
            salida = worker.procesar_siguiente(tenant_id=empresa)
            revisar(bool(salida and salida.get("estado") == "terminado"), "el worker procesa una factura sintética")
        # Textos que empiezan con =, +, -, @ y un importe negativo real.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET nombre_emisor = %s, nombre_receptor = %s, subtotal = -172.41, "
                "iva_trasladado = -27.59, total = -200.00 WHERE tenant_id = %s AND uuid_cfdi = %s",
                ("=SUM(1,2)", "+CLIENTE @PRUEBA", empresa, UUID_06),
            )
            con.execute(
                "UPDATE facturas SET nombre_emisor = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                ("-PROVEEDOR MENOS", empresa, UUID_09),
            )
            con.execute(
                "UPDATE facturas SET nombre_emisor = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                ("@PROVEEDOR ARROBA", empresa, UUID_14),
            )

        print("Límite de 50,000 filas y seguridad de celdas")
        revisar(exportacion.MAX_FILAS_EXPORTACION == 50_000, "el límite configurado es de 50,000 filas")
        casi = xlsx_export.construir_xlsx(
            "Prueba",
            [
                {"clave": "texto", "etiqueta": "Texto", "tipo": "texto"},
                {"clave": "importe", "etiqueta": "Importe", "tipo": "numero"},
                {"clave": "fecha", "etiqueta": "Fecha", "tipo": "fecha"},
            ],
            [["=1+1", Decimal("-12.50"), date(2026, 11, 5)],
             ["+suma", Decimal("12.50"), date(2026, 11, 6)],
             ["-resta", Decimal("0"), date(2026, 11, 7)],
             ["@arroba", Decimal("-0.01"), date(2026, 11, 8)]],
            totales=[["Total", Decimal("-12.51")]],
        )
        libro_casi = leer_xlsx_crudo(casi)
        celdas_casi = libro_casi["filas"]
        revisar(
            libro_casi["congelada"] and libro_casi["auto_filtro"] == "A1:C5",
            "el .xlsx es real, congela la primera fila y filtra sólo el encabezado y datos",
        )
        revisar(
            all(celdas_casi[f][1]["tipo"] in ("s", "inlineStr") for f in range(2, 6))
            and all(celdas_casi[f][2]["tipo"] == "n" for f in range(2, 6))
            and all(not c["formula"] for fila in celdas_casi.values() for c in fila.values()),
            "los textos con = + - @ se guardan como texto y ningún negativo se convierte en fórmula",
        )
        revisar(
            celdas_casi[2][2]["valor"] == Decimal("-12.50")
            and celdas_casi[5][2]["valor"] == Decimal("-0.01")
            and "0.00" in celdas_casi[2][2]["formato"]
            and celdas_casi[2][3]["formato"] in ("165", "dd/mm/yyyy")
            and celdas_casi[2][3]["valor"] == Decimal("46331")
            and celdas_casi[5][3]["valor"] == Decimal("46334"),
            "importes negativos son celdas numéricas con formato de dos decimales y la fecha es fecha real",
        )
        revisar(
            celdas_casi[7][2]["formato"] == "#,##0.00"
            and celdas_casi[7][2]["valor"] == Decimal("-12.51"),
            "los totales llevan formato numérico y valor exacto al centavo",
        )

        print("Facturas: filtros, orden, totales, roles y bitácora")
        filtros = {
            "anio": 2026,
            "mes": 11,
            "lado": "recibidas",
            "moneda": "MXN",
            "orden": "total",
            "direccion": "asc",
            "limite": 500,
        }
        listado = cliente.get("/api/v1/facturas", headers=cab(tok_admin), params=filtros)
        revisar(listado.status_code == 200, "la bandeja responde 200 para el filtro de prueba")
        datos_lista = listado.json()
        total_esperado = datos_lista["total"]
        facturas = datos_lista["facturas"]
        revisar(total_esperado >= 5 and len(facturas) == total_esperado, "el filtro sintético trae varias facturas")
        r_sin_sesion = cliente.get("/api/v1/facturas/exportacion", params=filtros)
        revisar(r_sin_sesion.status_code == 401, "sin sesión la exportación de Facturas responde 401")
        r_capt = cliente.get("/api/v1/facturas/exportacion", headers=cab(tok_captura), params=filtros)
        revisar(r_capt.status_code == 403 and "administrador, fiscalista o auditor" in r_capt.text, "el capturista no puede exportar Facturas (403 claro)")
        for token, nombre in ((tok_admin, "administrador"), (tok_fiscal, "fiscalista"), (tok_auditor, "auditor")):
            r = cliente.get("/api/v1/facturas/exportacion", headers=cab(token), params=filtros)
            revisar(r.status_code == 200, f"{nombre} puede exportar Facturas")
        r_export = cliente.get("/api/v1/facturas/exportacion", headers=cab(tok_admin), params=filtros)
        r_cors = cliente.get(
            "/api/v1/facturas/exportacion",
            headers={**cab(tok_admin), "Origin": "app://auditoria"},
            params=filtros,
        )
        expuestos = r_cors.headers.get("access-control-expose-headers", "").lower()
        revisar(
            "content-disposition" in expuestos and "x-exportacion-filas" in expuestos,
            "CORS expone Content-Disposition y X-Exportacion-Filas para que la app conserve el nombre y el tamaño",
        )
        disposicion = r_export.headers.get("content-disposition", "")
        revisar(
            "facturas_2026-11.xlsx" in disposicion
            and r_export.headers.get("content-type", "").startswith(exportacion.MEDIA_TYPE_XLSX)
            and r_export.headers.get("x-exportacion-filas") == str(total_esperado)
            and r_export.content.startswith(b"PK"),
            "la descarga es un .xlsx real con hoja y periodo en el nombre y sin RFC, nombre ni UUID",
        )
        nombre_archivo = disposicion.split("filename=")[-1].strip('"')
        revisar(
            not re.search(r"\d{4}-\d{2}-\d{2}|[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}|NUBE|HALCON", nombre_archivo)
            and "2026-11" in nombre_archivo,
            "el nombre del archivo no contiene RFC, nombres ni UUID",
        )
        libro = leer_xlsx_crudo(r_export.content)
        filas = libro["filas"]
        revisar(
            libro["hoja"] == "Facturas"
            and [c["valor"] for c in filas[1].values()][:6] == ["Fecha", "Tipo", "Emisor / Proveedor", "Cliente", "RFC emisor", "Lado"],
            "el encabezado del Excel tiene columnas legibles",
        )
        datos_xlsx = [filas[i] for i in range(2, 2 + total_esperado)]
        uuids_xlsx = [fila[7]["valor"] for fila in datos_xlsx]
        revisar(uuids_xlsx == [f["uuid_cfdi"] for f in facturas], "las filas exportadas conservan exactamente el filtro y el orden de la pantalla")
        revisar(
            all(fila[7]["tipo"] in ("s", "inlineStr") for fila in datos_xlsx)
            and all(fila[8]["tipo"] == "n" and fila[9]["tipo"] == "n" and fila[10]["tipo"] == "n" for fila in datos_xlsx)
            and all(not c["formula"] for fila in datos_xlsx for c in fila.values()),
            "UUID es texto; subtotal, IVA y total son celdas numéricas sin fórmulas",
        )
        negativa = next((fila for fila in datos_xlsx if fila[7]["valor"] == UUID_06), None)
        revisar(
            negativa is not None
            and negativa[3]["valor"] == "=SUM(1,2)"
            and negativa[4]["valor"].startswith("+CLIENTE @PRUEBA")
            and negativa[10]["valor"] == Decimal("-200.00")
            and negativa[10]["tipo"] == "n"
            and negativa[3]["tipo"] in ("s", "inlineStr")
            and negativa[4]["tipo"] in ("s", "inlineStr"),
            "el texto con +/@ queda como texto y el total negativo queda como número -200.00",
        )
        revisar(
            any(fila[3]["valor"].startswith("=SUM(1,2)") for fila in datos_xlsx)
            and any(fila[3]["valor"].startswith("-PROVEEDOR") for fila in datos_xlsx)
            and any(fila[3]["valor"].startswith("@PROVEEDOR") for fila in datos_xlsx)
            and all(fila[3]["tipo"] in ("s", "inlineStr") for fila in datos_xlsx),
            "los textos que empiezan con =, - y @ se guardan como cadenas, nunca como fórmula",
        )
        # Nombres y RFC visibles en celdas (emisor y cliente).
        revisar(
            all(str(f["rfc_emisor"]) in str(fila[5]["valor"]) for f, fila in zip(facturas, datos_xlsx))
            and all(str(f["nombre_emisor"]) in str(fila[3]["valor"]) for f, fila in zip(facturas, datos_xlsx))
            and all(
                (not f["nombre_receptor"] or str(f["nombre_receptor"]) in str(fila[4]["valor"]))
                and (not f["rfc_receptor"] or str(f["rfc_receptor"]) in str(fila[4]["valor"]))
                for f, fila in zip(facturas, datos_xlsx)
            ),
            "nombres y RFC de emisor y cliente están visibles en las celdas",
        )
        fila_inicio_totales = 2 + total_esperado + 1
        totales_xlsx = totales_del_libro(libro, fila_inicio_totales)
        revisar(
            totales_xlsx.get("Facturas filtradas") == Decimal(total_esperado)
            and totales_xlsx.get("Estado · Listas") == Decimal(datos_lista["totales"]["por_estado"]["LISTO"]),
            "los totales rotulados de conteo coinciden con la pantalla",
        )
        # Verificación al centavo de cada bloque de grupo/categoría por su importe y conteo en la etiqueta.
        ok_totales = True
        for grupo, datos_grupo in datos_lista["totales"]["grupos"].items():
            for categoria, datos_cat in datos_grupo["categorias"].items():
                if not datos_cat["facturas"]:
                    continue
                etiqueta = next(
                    (k for k in totales_xlsx if f"({datos_cat['facturas']} factura(s)" in k and f"MXN {datos_cat['facturas_mxn']}" in k and k.endswith(f"otra moneda {datos_cat['facturas_otra_moneda']})")),
                    None,
                )
                if etiqueta is None or Decimal(str(totales_xlsx[etiqueta])) != Decimal(str(datos_cat["importe_mxn"])):
                    ok_totales = False
                    print("    no coincidió", grupo, categoria, datos_cat, totales_xlsx.get(etiqueta or ""))
        revisar(ok_totales, "cada total MXN por lado y categoría coincide al centavo con la pantalla")
        # Filtro con datos sensibles: la bitácora no debe guardar RFC, nombres ni UUID.
        filtros_sensibles = {
            "anio": 2026, "mes": 11, "texto": "NUBE",
            "col_emisor": "NUBE DIGITAL", "col_rfc_emisor": "NDI150203K21",
            "col_uuid": UUID_01, "orden": "fecha", "direccion": "desc",
        }
        r_sens = cliente.get("/api/v1/facturas/exportacion", headers=cab(tok_admin), params=filtros_sensibles)
        revisar(r_sens.status_code == 200, "la exportación con filtros de texto/RFC/UUID funciona")
        r_bit = cliente.get("/api/v1/bitacora", headers=cab(tok_admin), params={"limite": 200})
        eventos = r_bit.json()["eventos"]
        ultimo = next(e for e in eventos if e["evento"] == "exportacion_excel" and e["detalle"]["hoja"] == "facturas")
        detalle_log = json.dumps(ultimo, ensure_ascii=False)
        revisar(
            ultimo["usuario"] == "admin.h4f4@prueba.mx"
            and ultimo["detalle"]["periodo"] == "2026-11"
            and ultimo["detalle"]["filtros"]["texto"] == "<omitido>"
            and ultimo["detalle"]["filtros"]["col_emisor"] == "<omitido>"
            and ultimo["detalle"]["filtros"]["col_uuid"] == "<omitido>"
            and "filas" in ultimo["detalle"],
            "la bitácora registra usuario, hoja, periodo, filtros sin datos sensibles y número de filas",
        )
        revisar(
            "NUBE DIGITAL" not in detalle_log and "NDI150203K21" not in detalle_log
            and UUID_01 not in detalle_log and "HALCON" not in detalle_log,
            "la bitácora de exportación no contiene RFC, nombres ni UUID",
        )
        # Límite: al reducir el límite en memoria para la prueba, no se genera archivo.
        limite_original = exportacion.MAX_FILAS_EXPORTACION
        try:
            exportacion.MAX_FILAS_EXPORTACION = 2
            r_lim = cliente.get("/api/v1/facturas/exportacion", headers=cab(tok_admin), params=filtros)
            revisar(
                r_lim.status_code == 409 and "límite" in r_lim.text and "no se generó un archivo truncado" in r_lim.text
                and "spreadsheetml" not in r_lim.headers.get("content-type", ""),
                "superar el límite responde 409 con aviso y sin archivo truncado",
            )
        finally:
            exportacion.MAX_FILAS_EXPORTACION = limite_original

        print("Copiar hoja: permisos por rol y registro")
        r_copia_capt = cliente.post(
            "/api/v1/exportaciones/copia-hoja",
            headers=cab(tok_captura),
            json={"hoja": "facturas", "periodo": "2026-11", "filas": 5, "columnas": 21},
        )
        revisar(r_copia_capt.status_code == 403, "el capturista no puede registrar ni copiar hojas (403)")
        r_copia = cliente.post(
            "/api/v1/exportaciones/copia-hoja",
            headers=cab(tok_auditor),
            json={"hoja": "facturas", "periodo": "2026-11", "filas": 5, "columnas": 21},
        )
        revisar(r_copia.status_code == 201 and r_copia.json().get("ok") is True, "auditor registra la copia de hoja antes de copiar")
        r_bit2 = cliente.get("/api/v1/bitacora", headers=cab(tok_admin), params={"limite": 50})
        copia = next(e for e in r_bit2.json()["eventos"] if e["evento"] == "hoja_copiada")
        revisar(
            copia["usuario"] == "auditor.h4f4@prueba.mx"
            and copia["detalle"] == {"hoja": "facturas", "periodo": "2026-11", "filas": 5, "columnas": 21},
            "la copia queda en bitácora con usuario, hoja, periodo y filas",
        )
        revisar(
            cliente.post("/api/v1/exportaciones/copia-hoja", headers=cab(tok_admin), json={"hoja": "x/y", "periodo": "2026-11", "filas": 1, "columnas": 2}).status_code == 422,
            "una hoja con caracteres inválidos se rechaza",
        )

        print("F4-2: fórmulas neutralizadas en CSV de pólizas y balanza")
        import resultados
        inicios_peligrosos = (
            '=HYPERLINK("http://ejemplo.invalid","Ver")',
            "+SUMA(1,1)",
            "-RESTA",
            "@ARROBA",
            "\tTABULADOR",
            "\rRETORNO",
        )
        for valor in inicios_peligrosos:
            fila_poliza = {columna: "" for columna in resultados.COLUMNAS_POLIZAS}
            fila_poliza.update({
                "cuenta_codigo": "601-001",
                "cuenta_nombre": valor,
                "contraparte_nombre": valor,
                "descripcion": valor,
                "debe": "-150.00",
                "haber": "10.00",
            })
            csv_poliza = resultados.filas_a_csv([fila_poliza], resultados.COLUMNAS_POLIZAS)
            leida_poliza = list(csv.DictReader(io.StringIO(csv_poliza.lstrip("\ufeff"), newline="")))[0]
            revisar(
                leida_poliza["contraparte_nombre"] == "'" + valor
                and leida_poliza["cuenta_nombre"] == "'" + valor
                and leida_poliza["descripcion"] == "'" + valor
                and leida_poliza["debe"] == "-150.00",
                f"CSV de pólizas neutraliza texto peligroso {valor[:6]!r} y conserva importe negativo numérico",
            )
            fila_balanza = {
                "cuenta_codigo": "601-001",
                "cuenta_nombre": valor,
                "tipo_cuenta": "gasto",
                "debe": "-150.00",
                "haber": "10.00",
                "saldo_deudor": "0.00",
                "saldo_acreedor": "160.00",
            }
            csv_balanza = resultados.filas_a_csv([fila_balanza], resultados.COLUMNAS_BALANZA)
            leida_balanza = list(csv.DictReader(io.StringIO(csv_balanza.lstrip("\ufeff"), newline="")))[0]
            revisar(
                leida_balanza["cuenta_nombre"] == "'" + valor
                and leida_balanza["debe"] == "-150.00"
                and leida_balanza["haber"] == "10.00",
                f"CSV de balanza neutraliza cuenta peligrosa {valor[:6]!r} y conserva importe negativo numérico",
            )

        print("Monitoreo: CFDI en etapa y Etapas con filtros y orden")
        params_cfdi = {"anio": 2026, "mes": 11, "orden": "total", "direccion": "asc", "limite": 500}
        r_lista_cfdi = cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cab(tok_admin), params=params_cfdi)
        revisar(r_lista_cfdi.status_code == 200, "la lista plana de Monitoreo responde 200")
        datos_cfdi = r_lista_cfdi.json()
        r_cfdi_capt = cliente.get("/api/v1/paneles/monitoreo/cfdi/exportacion", headers=cab(tok_captura), params=params_cfdi)
        revisar(r_cfdi_capt.status_code == 403, "el capturista no puede exportar Monitoreo CFDI")
        r_cfdi = cliente.get("/api/v1/paneles/monitoreo/cfdi/exportacion", headers=cab(tok_fiscal), params=params_cfdi)
        revisar(
            r_cfdi.status_code == 200 and "monitoreo_cfdi_2026-11.xlsx" in r_cfdi.headers.get("content-disposition", "")
            and r_cfdi.headers.get("x-exportacion-filas") == str(datos_cfdi["total"]),
            "Monitoreo CFDI descarga un .xlsx real con hoja y periodo",
        )
        libro_cfdi = leer_xlsx_crudo(r_cfdi.content)
        filas_cfdi = libro_cfdi["filas"]
        total_cfdi = datos_cfdi["total"]
        datos_cfdi_xlsx = [filas_cfdi[i] for i in range(2, 2 + total_cfdi)]
        revisar(
            [f[5]["valor"] for f in datos_cfdi_xlsx] == [f["uuid_cfdi"] for f in datos_cfdi["cfdi"]]
            and all(f[6]["tipo"] == "n" for f in datos_cfdi_xlsx)
            and all(f[1]["tipo"] in ("n",) for f in datos_cfdi_xlsx),
            "Monitoreo exporta las filas filtradas en el mismo orden con Total numérico y fecha como fecha",
        )
        totales_cfdi_xlsx = totales_del_libro(libro_cfdi, 2 + total_cfdi + 1)
        revisar(
            totales_cfdi_xlsx.get("CFDI filtrados") == Decimal(total_cfdi)
            and totales_cfdi_xlsx.get("Con alerta") == Decimal(datos_cfdi["totales"]["con_alerta"])
            and totales_cfdi_xlsx.get("Con error") == Decimal(datos_cfdi["totales"]["con_error"])
            and totales_cfdi_xlsx.get("Atrasadas") == Decimal(datos_cfdi["totales"]["atrasadas"]),
            "los totales de Monitoreo coinciden con la pantalla",
        )
        r_cfdi_sens = cliente.get(
            "/api/v1/paneles/monitoreo/cfdi/exportacion",
            headers=cab(tok_admin),
            params={**params_cfdi, "texto": "NUBE", "col_emisor": "NUBE DIGITAL", "col_uuid": UUID_01},
        )
        revisar(r_cfdi_sens.status_code == 200, "Monitoreo exporta también con filtros sensibles")
        bit_cfdi = cliente.get("/api/v1/bitacora", headers=cab(tok_admin), params={"limite": 50}).json()["eventos"]
        ev_cfdi = next(e for e in bit_cfdi if e["evento"] == "exportacion_excel" and e["detalle"]["hoja"] == "monitoreo_cfdi")
        ev_cfdi_txt = json.dumps(ev_cfdi, ensure_ascii=False)
        revisar(
            ev_cfdi["detalle"]["periodo"] == "2026-11"
            and ev_cfdi["detalle"]["filtros"]["texto"] == "<omitido>"
            and ev_cfdi["detalle"]["filtros"]["col_emisor"] == "<omitido>"
            and "NUBE DIGITAL" not in ev_cfdi_txt and "NDI150203K21" not in ev_cfdi_txt and UUID_01 not in ev_cfdi_txt,
            "la bitácora de Monitoreo no guarda RFC, nombres ni UUID",
        )
        params_etapas = {"q": "", "orden_clave": "nombre", "orden_direccion": "desc"}
        r_etapas_capt = cliente.get("/api/v1/paneles/monitoreo/etapas/exportacion", headers=cab(tok_captura))
        revisar(r_etapas_capt.status_code == 403, "el capturista no puede exportar Etapas")
        r_etapas = cliente.get("/api/v1/paneles/monitoreo/etapas/exportacion", headers=cab(tok_admin), params=params_etapas)
        revisar(
            r_etapas.status_code == 200 and "monitoreo_etapas_todos.xlsx" in r_etapas.headers.get("content-disposition", ""),
            "Etapas descarga un .xlsx real con hoja y periodo todos",
        )
        libro_etapas = leer_xlsx_crudo(r_etapas.content)
        filas_etapas = libro_etapas["filas"]
        revisar(
            int(r_etapas.headers.get("x-exportacion-filas", "0")) >= 9
            and libro_etapas["hoja"] == "Etapas del flujo",
            "Etapas exporta las nueve etapas del flujo",
        )

        print("CSV de pólizas sigue el mismo criterio en Contabilidad (API compartida de copia)")
        r_bit3 = cliente.get("/api/v1/bitacora", headers=cab(tok_admin), params={"limite": 100}).json()["eventos"]
        revisar(
            not any(e["evento"] == "hoja_copiada" for e in r_bit3 if e["usuario"] == "captura.h4f4@prueba.mx"),
            "ninguna copia de capturista quedó registrada",
        )
    finally:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC,))
    if FALLOS:
        print(f"\nH4-F4 Auditoría: {len(FALLOS)} comprobación(es) fallaron.")
        for fallo in FALLOS:
            print("  -", fallo)
        return 1
    print("\nH4-F4 Auditoría: todas las comprobaciones pasaron.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
