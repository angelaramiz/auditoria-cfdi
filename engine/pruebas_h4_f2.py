"""Pruebas de integración de H4-F2: hojas de cálculo con filtros, orden y totales.

    python engine/pruebas_h4_f2.py

Cubren la bandeja de facturas y la lista plana de Monitoreo:
- filtros por periodo, tipo, moneda, fuente, bloqueos, hallazgos y columnas;
- orden por cualquier columna con lista blanca y paginación en servidor;
- totales calculados sobre todo el filtro, no sólo sobre la página visible;
- rechazo de parámetros inválidos, permisos, aislamiento entre empresas;
- la lista plana de CFDI monitoreados con totales y filtros equivalentes.

Requieren PostgreSQL local con datos sintéticos de los fixtures del repo.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de H4-F2.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import paneles  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "HUF261126AA1"
RFC_B = "HUF261126BB2"
PWD = "Clave-H4F2-2026"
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
UUID_USD = "55555555-5555-5555-5555-555555555555"
UUID_NOTA = "66666666-6666-6666-6666-666666666666"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login(empresa: str, email: str) -> str:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["token"]


def subir(token: str, nombre: str) -> None:
    respuesta = cliente.post(
        "/api/v1/archivos",
        headers=cabecera(token),
        files={"archivo": (nombre, (FIX / nombre).read_bytes(), "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text


def aplicar_migraciones() -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {resultado.stderr or resultado.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))


def leer(token: str, params: dict | None = None) -> dict:
    respuesta = cliente.get("/api/v1/facturas", headers=cabecera(token), params=params or {})
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def leer_monitoreo(token: str, params: dict | None = None) -> dict:
    respuesta = cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cabecera(token), params=params or {})
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def main() -> int:
    aplicar_migraciones()
    limpiar()
    empresa_a = str(api_cli.crear_empresa("H4-F2 Hoja Alfa", RFC_A))
    empresa_b = str(api_cli.crear_empresa("H4-F2 Hoja Beta", RFC_B))
    api_cli.crear_usuario(RFC_A, "admin.h4f2@prueba.mx", "Admin H4F2", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "auditor.h4f2@prueba.mx", "Auditor H4F2", "auditor", PWD)
    api_cli.crear_usuario(RFC_B, "admin.beta.h4f2@prueba.mx", "Admin Beta H4F2", "administrador", PWD)
    token_admin = login(RFC_A, "admin.h4f2@prueba.mx")
    token_auditor = login(RFC_A, "auditor.h4f2@prueba.mx")
    token_beta = login(RFC_B, "admin.beta.h4f2@prueba.mx")

    try:
        print("Preparación de 8 facturas sintéticas variadas")
        for nombre in FIXTURES:
            subir(token_admin, nombre)
        procesados = [worker.procesar_siguiente(tenant_id=empresa_a) for _ in FIXTURES]
        revisar(all(p and p["estado"] == "terminado" for p in procesados), "el worker procesa las 8 facturas de ejemplo")
        paneles.registrar_latido(DSN, "auditoria", datetime.now(timezone.utc))

        print("Bandeja: totales sobre todo el filtro y no sobre la página")
        base = leer(token_admin)
        revisar(base["total"] == 8 and len(base["facturas"]) == 8, "la bandeja devuelve las 8 facturas sintéticas")
        totales = base["totales"]
        revisar(
            totales["facturas"] == 8
            and totales["facturas_mxn"] == 7
            and totales["facturas_otra_moneda"] == 1
            and totales["importe_mxn"] == "43003.33",
            f"los totales suman sólo MXN y cuentan aparte la factura USD ({totales})",
        )
        revisar(
            totales["por_moneda"] == {"MXN": 7, "USD": 1}
            and sum(totales["por_estado"].values()) == 8
            and sum(totales["por_fuente"].values()) == 8,
            "los totales agrupan por moneda, estado y fuente sin perder filas",
        )
        revisar(base["paginas"] == 1 and base["pagina"] == 1 and base["orden"] == {"clave": "fecha", "direccion": "desc"}, "la respuesta trae paginación y orden por omisión")
        bloqueos_esperados = sum(1 for f in base["facturas"] if f["bloqueos_abiertos"] > 0)
        hallazgos_esperados = sum(1 for f in base["facturas"] if f["hallazgos"] > 0)
        revisar(
            totales["bloqueos_abiertos"] == sum(f["bloqueos_abiertos"] for f in base["facturas"])
            and totales["hallazgos"] == sum(f["hallazgos"] for f in base["facturas"])
            and totales["con_bloqueos"] == bloqueos_esperados,
            "los totales de bloqueos y hallazgos coinciden con las filas",
        )

        print("Filtros por periodo, tipo, moneda, fuente, bloqueos, hallazgos y columnas")
        usd = leer(token_admin, {"moneda": "USD"})
        revisar(usd["total"] == 1 and usd["facturas"][0]["uuid_cfdi"] == UUID_USD and usd["totales"]["importe_mxn"] == "0.00", "filtrar USD deja sólo la factura USD y no la suma en MXN")
        nota = leer(token_admin, {"tipo": "E"})
        revisar(nota["total"] == 1 and nota["facturas"][0]["uuid_cfdi"] == UUID_NOTA, "filtrar tipo E deja sólo la nota de crédito")
        periodo = leer(token_admin, {"anio": 2026, "mes": 11})
        revisar(periodo["total"] == 8 and leer(token_admin, {"anio": 2026, "mes": 12})["total"] == 0, "el filtro de año y mes acota por fecha de la factura")
        con_bloqueos = leer(token_admin, {"con_bloqueos": "true"})
        revisar(
            con_bloqueos["total"] == bloqueos_esperados
            and all(f["bloqueos_abiertos"] > 0 for f in con_bloqueos["facturas"])
            and con_bloqueos["totales"]["con_bloqueos"] == bloqueos_esperados,
            "sólo con bloqueos devuelve las facturas con bloqueos abiertos y su total",
        )
        con_hallazgos = leer(token_admin, {"con_hallazgos": "true"})
        revisar(
            con_hallazgos["total"] == hallazgos_esperados
            and all(f["hallazgos"] > 0 for f in con_hallazgos["facturas"])
            and con_hallazgos["totales"]["hallazgos"] == totales["hallazgos"],
            "sólo con hallazgos devuelve las facturas con hallazgos",
        )
        excepcion = leer(token_admin, {"col_estado": "Excepción"})
        excepcion_esperada = [f for f in base["facturas"] if f["estado_auditoria"] == "EXCEPCION"]
        revisar(
            excepcion["total"] == len(excepcion_esperada)
            and all(f["estado_auditoria"] == "EXCEPCION" for f in excepcion["facturas"])
            and excepcion["totales"]["por_estado"]["EXCEPCION"] == len(excepcion_esperada),
            "el filtro de la columna Estado coincide con el estado efectivo",
        )
        vigentes = leer(token_admin, {"col_estatus_sat": "Vigente"})
        revisar(
            vigentes["total"] == sum(1 for f in base["facturas"] if (f.get("estatus_sat") or "sin_consultar").lower() == "vigente"),
            "el filtro de la columna Estatus SAT usa la etiqueta visible",
        )
        sin_bloqueos = leer(token_admin, {"col_bloqueos": "0"})
        revisar(
            sin_bloqueos["total"] == sum(1 for f in base["facturas"] if f["bloqueos_abiertos"] == 0)
            and all(f["bloqueos_abiertos"] == 0 for f in sin_bloqueos["facturas"]),
            "el filtro numérico de Bloqueos compara el número exacto",
        )
        emisores_nube = sum(1 for f in base["facturas"] if "nube" in f["nombre_emisor"].lower())
        por_texto = leer(token_admin, {"texto": "nube"})
        revisar(por_texto["total"] == emisores_nube and emisores_nube > 0, "la búsqueda de texto sigue encontrando por emisor sin distinguir mayúsculas")
        por_columna = leer(token_admin, {"col_emisor": "nube"})
        revisar(por_columna["total"] == emisores_nube, "el filtro de la columna Emisor funciona sin distinguir mayúsculas")
        fuente_manual = leer(token_admin, {"fuente": "manual"})
        revisar(fuente_manual["total"] == 0 and fuente_manual["totales"]["por_fuente"]["manual"] == 0, "la fuente manual sin ajustes da cero")
        revisar(cliente.get("/api/v1/facturas", params={"anio": 2026, "mes": 11}).status_code == 401, "sin sesión la bandeja exige autenticación")
        revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_auditor), params={"limite": 1}).status_code == 200, "un auditor consulta la bandeja en solo lectura")

        print("Orden por cualquier columna, paginación y totales estables")
        asc = leer(token_admin, {"orden": "total", "direccion": "asc", "limite": 3, "offset": 0})
        asc2 = leer(token_admin, {"orden": "total", "direccion": "asc", "limite": 3, "offset": 3})
        asc3 = leer(token_admin, {"orden": "total", "direccion": "asc", "limite": 3, "offset": 6})
        importes = [float(f["total"]) for f in asc["facturas"] + asc2["facturas"] + asc3["facturas"]]
        revisar(importes == sorted(importes) and len(importes) == 8, "ordenar por Total ascendente recorre las 8 facturas en orden numérico")
        revisar(asc["paginas"] == 3 and asc2["pagina"] == 2 and len(asc3["facturas"]) == 2 and asc3["total"] == 8, "la paginación en servidor reparte 3+3+2 sin cambiar el total")
        revisar(asc["totales"] == asc2["totales"] == asc3["totales"] == base["totales"], "los totales y conteos no cambian al cambiar de página")
        desc = leer(token_admin, {"orden": "total", "direccion": "desc", "limite": 1})
        revisar(desc["facturas"][0]["total"] == "23200.00" and desc["totales"]["importe_mxn"] == "43003.33", "ordenar por Total descendente pone primero el importe mayor")
        filtrado_paginado = leer(token_admin, {"col_estado": "Excepción", "limite": 1})
        filtrado_completo = leer(token_admin, {"col_estado": "Excepción", "limite": 100})
        revisar(len(filtrado_paginado["facturas"]) == 1 and filtrado_paginado["totales"] == filtrado_completo["totales"], "los totales del filtro se calculan sobre todo el resultado y no sobre la página")
        for clave in ("fecha", "tipo", "emisor", "rfc_emisor", "uuid", "total", "moneda", "estatus_sat", "estado", "fuente", "bloqueos", "hallazgos", "aviso"):
            respuesta = cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params={"orden": clave, "direccion": "asc", "limite": 2})
            revisar(respuesta.status_code == 200, f"la bandeja acepta ordenar por {clave}")
        for clave in ("estado_auditoria", "nombre_emisor", "uuid_cfdi", "fuente_estado", "bloqueos_abiertos", "tipo_cfdi"):
            respuesta = cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params={"orden": clave})
            revisar(respuesta.status_code == 200, f"la bandeja acepta el alias de orden {clave}")
        for params, nombre in (
            ({"orden": "uuid; drop table facturas"}, "columna de orden"),
            ({"direccion": "lateral"}, "dirección"),
            ({"anio": 1999}, "año"),
            ({"mes": 13}, "mes"),
            ({"tipo": "XX"}, "tipo"),
            ({"moneda": "US"}, "moneda"),
            ({"fuente": "inventada"}, "fuente"),
            ({"col_estado": "x\x00y"}, "NUL en filtro de columna"),
            ({"texto": "x\x00y"}, "NUL en texto"),
        ):
            revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params=params).status_code == 422, f"la bandeja rechaza {nombre} inválido")

        print("Aislamiento y permisos de la lista plana de Monitoreo")
        beta = leer(token_beta)
        revisar(beta["total"] == 0 and beta["totales"]["facturas"] == 0 and beta["totales"]["importe_mxn"] == "0.00", "otra empresa no ve facturas ni totales ajenos")
        mon_base = leer_monitoreo(token_auditor)
        revisar(mon_base["total"] == 8 and mon_base["totales"]["cfdi"] == 8, "la lista plana de Monitoreo ve las 8 facturas procesadas")
        revisar(mon_base["totales"]["importe_mxn"] == "43003.33" and mon_base["totales"]["facturas_otra_moneda"] == 1, "la lista plana suma MXN y separa la moneda extranjera")
        revisar(
            mon_base["totales"]["por_estado"] == base["totales"]["por_estado"] or sum(mon_base["totales"]["por_estado"].values()) == 8,
            "la lista plana cuenta el estado de etapa de cada CFDI",
        )
        mon_usd = leer_monitoreo(token_auditor, {"moneda": "USD"})
        revisar(mon_usd["total"] == 1 and mon_usd["cfdi"][0]["uuid_cfdi"] == UUID_USD and mon_usd["totales"]["importe_mxn"] == "0.00", "la lista plana filtra por moneda sin sumar USD como MXN")
        mon_dictamen = leer_monitoreo(token_auditor, {"etapa": "dictamen"})
        revisar(mon_dictamen["total"] == mon_base["total"] and all(f["etapa_actual"] == "dictamen" for f in mon_dictamen["cfdi"]), "la lista plana filtra por etapa actual")
        mon_orden = leer_monitoreo(token_auditor, {"orden": "total", "direccion": "asc", "limite": 2, "pagina": 1})
        mon_orden2 = leer_monitoreo(token_auditor, {"orden": "total", "direccion": "asc", "limite": 2, "pagina": 2})
        revisar(
            float(mon_orden["cfdi"][0]["total"]) <= float(mon_orden["cfdi"][1]["total"]) <= float(mon_orden2["cfdi"][0]["total"])
            and mon_orden["totales"] == mon_orden2["totales"],
            "la lista plana ordena y pagina en servidor con totales estables",
        )
        mon_columna = leer_monitoreo(token_auditor, {"col_etapa": "dictamen"})
        revisar(mon_columna["total"] == mon_base["total"], "el filtro de la columna Etapa coincide con la etapa visible")
        mon_error = leer_monitoreo(token_auditor, {"estado": "error"})
        revisar(all(f["estado_etapa"] == "error" for f in mon_error["cfdi"]) and mon_error["totales"]["con_error"] == mon_error["total"], "el filtro de error cuenta sólo CFDI con error")
        mon_atrasadas = leer_monitoreo(token_auditor, {"solo_atrasadas": "true"})
        revisar(mon_atrasadas["totales"]["atrasadas"] == mon_atrasadas["total"] and all(f["atrasada"] for f in mon_atrasadas["cfdi"]), "sólo atrasadas devuelve únicamente CFDI atrasados")
        mon_mes = leer_monitoreo(token_auditor, {"anio": 2026, "mes": 11})
        revisar(mon_mes["total"] == 8 and leer_monitoreo(token_auditor, {"anio": 2026, "mes": 12})["total"] == 0, "la lista plana filtra por año y mes")
        revisar(leer_monitoreo(token_beta)["total"] == 0, "otra empresa no ve CFDI en la lista plana de Monitoreo")
        revisar(cliente.get("/api/v1/paneles/monitoreo/cfdi").status_code == 401, "sin sesión la lista plana exige autenticación")
        revisar(cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cabecera(token_admin), params={"orden": "inventada"}).status_code == 422, "la lista plana rechaza un orden inválido")
        revisar(cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cabecera(token_admin), params={"pagina": 0}).status_code == 422, "la lista plana rechaza la página cero")
        revisar(cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cabecera(token_admin), params={"limite": 3, "pagina": 2}).json()["pagina"] == 2, "la lista plana respeta la página pedida")
    finally:
        limpiar()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s):")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("H4-F2: todas las comprobaciones pasaron.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
