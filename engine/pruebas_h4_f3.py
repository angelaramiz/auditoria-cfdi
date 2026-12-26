"""Pruebas de H4-F3: explicación determinista «Por qué quedó así».

    python engine/pruebas_h4_f3.py

Cubre los cinco ejemplos de aceptación A-1 con datos sintéticos en memoria,
el caso sin información, la zona horaria y la respuesta de
GET /api/v1/facturas/{uuid} con explicacion_estado.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de H4-F3.")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402
from explicacion_estado import construir_explicacion  # noqa: E402

RFC_X = "H4F3261226AB1"
PWD = "Clave-H4F3-2026"
UUID_01 = "11111111-1111-1111-1111-111111111111"
MEXICO = ZoneInfo("America/Mexico_City")
cliente = TestClient(aplicacion)


def sin_auditoria_extra(estado: str = "EXCEPCION") -> dict:
    return {
        "estado_auditoria": estado,
        "estado_automatico": estado,
        "estatus_sat_visible": "vigente",
        "sat_consultado_en": "2026-12-20T02:00:00+00:00",
        "regreso_revision": None,
        "ajuste_manual": None,
    }


def gate(codigo: str, hallazgos: list[dict]) -> dict:
    return {"codigo": codigo, "nombre": codigo, "estado": "FALLA" if hallazgos else "PASA", "hallazgos": hallazgos}


def hallazgo(gate_codigo: str, codigo: str, mensaje: str, *, gravedad: str = "BLOQUEO", estado: str = "abierto") -> dict:
    return {
        "gate": gate_codigo,
        "codigo": codigo,
        "gravedad": gravedad,
        "mensaje": mensaje,
        "esperado": "valor esperado",
        "encontrado": "valor encontrado",
        "causante": "proveedor",
        "accion": "corregir el CFDI",
        "estado": estado,
    }


def pruebas_unitarias() -> None:
    print("A-1: los cinco ejemplos de aceptación")

    # 1) Sin orden de compra y sin contradicciones de Fuente de verdad.
    factura = sin_auditoria_extra()
    auditoria = {"gates": [gate("G4", [hallazgo("G4", "OC_FALTANTE", "Falta la orden de compra de la factura.")])]}
    exp = construir_explicacion(factura, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["bloqueo"]
        and exp["items"][0]["codigo"] == "OC_FALTANTE"
        and "Falta la orden de compra" in exp["texto"],
        "1) Excepción sin orden de compra y sin contradicciones: la frase nombra la orden de compra",
    )

    # 2) IVA mal recalculado y sin orden de compra: ambas causas, todos los bloqueos abiertos.
    auditoria = {
        "gates": [
            gate("G3", [hallazgo("G3", "IVA_MAL_RECALCULADO", "El IVA recalculado no coincide con el CFDI.")]),
            gate("G4", [hallazgo("G4", "OC_FALTANTE", "Falta la orden de compra de la factura.")]),
            gate("G5", [hallazgo("G5", "CERRADO", "Bloqueo ya resuelto.", estado="resuelto")]),
        ]
    }
    exp = construir_explicacion(factura, auditoria, MEXICO)
    tipos = [i["tipo"] for i in exp["items"]]
    codigos = [i.get("codigo") for i in exp["items"] if i["tipo"] == "bloqueo"]
    revisar(
        tipos == ["bloqueo", "bloqueo"]
        and codigos == ["IVA_MAL_RECALCULADO", "OC_FALTANTE"]
        and "IVA recalculado" in exp["texto"]
        and "orden de compra" in exp["texto"]
        and "CERRADO" not in exp["texto"],
        "2) Excepción con IVA mal recalculado y sin orden de compra: nombra las dos causas abiertas y omite las resueltas",
    )

    # 3) Lista por ajuste manual: quién, cuándo, motivo, anterior → nuevo y conservación del automático.
    factura_manual = {
        "estado_auditoria": "LISTO",
        "estado_automatico": "EXCEPCION",
        "estatus_sat_visible": "vigente",
        "regreso_revision": None,
        "ajuste_manual": {
            "valor_anterior": "EXCEPCION",
            "valor_nuevo": "LISTO",
            "motivo": "El proveedor entregó el XML corregido y se validó el cuadre",
            "creado_en": "2026-12-21T18:30:00+00:00",
            "creado_por": {"nombre": "Ana Fiscalista", "email": "ana@ejemplo.mx"},
        },
    }
    auditoria = {"gates": [gate("G3", [hallazgo("G3", "IVA", "IVA observado", estado="resuelto")])]}
    exp = construir_explicacion(factura_manual, auditoria, MEXICO)
    item = exp["items"][0]
    revisar(
        [i["tipo"] for i in exp["items"]] == ["ajuste_manual"]
        and item["titulo"] == "Ajuste manual vigente"
        and "Ana Fiscalista" in item["texto"]
        and "21/12/2026 12:30" in item["texto"]
        and "El proveedor entregó el XML corregido" in item["texto"]
        and "Excepción" in item["texto"] and "Listo" in item["texto"]
        and "resultado automático" in item["texto"].lower()
        and "XML original" in item["texto"],
        "3) Lista por ajuste manual: dice quién, cuándo, motivo, cambio y que el automático y el XML se conservan",
    )

    # 4) Lista con contradicción en Fuente de verdad: no es causa del estado.
    factura_lista = sin_auditoria_extra("LISTO")
    auditoria = {"gates": [gate("G1", []), gate("G2", [])]}
    exp = construir_explicacion(factura_lista, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["listo_automatico"]
        and "Lista" in exp["texto"]
        and "contradic" not in exp["texto"].lower()
        and "Fuente de verdad" not in exp["texto"],
        "4) Lista con contradicción en Fuente de verdad: se explica como Lista automática y no presenta la contradicción como causa",
    )

    # 5) Lista automática que el SAT reporta cancelada después, sin ajuste manual ni nueva auditoría.
    factura_sat = {
        "estado_auditoria": "EXCEPCION",
        "estado_automatico": "LISTO",
        "estatus_sat_visible": "cancelada",
        "sat_estado": "cancelado",
        "sat_consultado_en": "2026-12-23T03:15:00+00:00",
        "ajuste_manual": None,
        "regreso_revision": {
            "origen": "automatico",
            "desde": "2026-12-23T03:15:00+00:00",
            "estado_anterior": "LISTO",
            "bloqueos_detalle": [{
                "gate": "G2",
                "codigo": "VIG_ESTATUS",
                "mensaje": "El SAT reporta cancelada la factura",
                "esperado": "vigente",
                "encontrado": "cancelado",
            }],
        },
    }
    auditoria = {"gates": [gate("G2", [hallazgo("G2", "VIG_ESTATUS", "El SAT reporta cancelada la factura")])]}
    exp = construir_explicacion(factura_sat, auditoria, MEXICO)
    revisar(
        [i["tipo"] for i in exp["items"]] == ["sat_no_vigente"]
        and exp["items"][0]["titulo"] == "El SAT ya no la reporta vigente"
        and "El SAT ya no la reporta vigente" in exp["texto"]
        and "22/12/2026 21:15" in exp["texto"]
        and "Cancelada" in exp["texto"]
        and "ajuste manual" not in exp["texto"].lower()
        and "por eso su estado efectivo es Excepción" in exp["texto"],
        "5) Lista automática que el SAT reporta cancelada después: dice «El SAT ya no la reporta vigente» con fecha local y no lo atribuye a puertas ni ajuste",
    )

    # Zona horaria: la misma consulta se presenta en la zona recibida.
    exp_utc = construir_explicacion(factura_sat, auditoria, ZoneInfo("UTC"))
    revisar(
        "23/12/2026 03:15" in exp_utc["texto"],
        "la fecha de consulta SAT se presenta en la zona horaria solicitada",
    )

    print("Casos límite sin inventar causas")
    exp_vacia = construir_explicacion(sin_auditoria_extra(), None, MEXICO)
    revisar(
        [i["tipo"] for i in exp_vacia["items"]] == ["sin_informacion"]
        and "No se inventa una causa" in exp_vacia["texto"],
        "Excepción sin bloqueos, regreso ni ajuste: dice que falta información y no inventa una causa",
    )
    exp_sin = construir_explicacion(sin_auditoria_extra("SIN_AUDITORIA"), None, MEXICO)
    revisar(
        [i["tipo"] for i in exp_sin["items"]] == ["sin_auditoria"]
        and "Todavía no hay una auditoría" in exp_sin["texto"],
        "Sin auditoría: lo dice expresamente",
    )
    exp_alerta = construir_explicacion(
        sin_auditoria_extra(),
        {"gates": [gate("G4", [hallazgo("G4", "SIN_PAGO", "Sin pago", gravedad="ALERTA")])]},
        MEXICO,
    )
    revisar(
        [i["tipo"] for i in exp_alerta["items"]] == ["sin_informacion"],
        "una ALERTA no se presenta como bloqueo que decide la Excepción",
    )


def pruebas_api() -> None:
    print("API: detalle de factura incluye explicacion_estado")
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC_X,))
    empresa = str(api_cli.crear_empresa("H4-F3 Explicación", RFC_X))
    api_cli.crear_usuario(RFC_X, "admin.h4f3@prueba.mx", "Admin H4F3", "administrador", PWD)
    try:
        sesion = cliente.post("/api/v1/sesiones", json={"empresa": RFC_X, "email": "admin.h4f3@prueba.mx", "password": PWD})
        revisar(sesion.status_code == 201, "se crea la sesión sintética de H4-F3")
        token = sesion.json()["token"]
        cabecera = {"Authorization": f"Bearer {token}"}
        archivo = FIX / "01_pue_correcta.xml"
        subida = cliente.post(
            "/api/v1/archivos",
            headers=cabecera,
            files={"archivo": ("01_pue_correcta.xml", archivo.read_bytes(), "application/xml")},
        )
        revisar(subida.status_code == 202, "se sube el XML sintético de ejemplo")
        procesado = worker.procesar_siguiente(tenant_id=empresa)
        revisar(bool(procesado and procesado.get("estado") == "terminado"), "el worker procesa la factura sintética")

        detalle = cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera)
        revisar(detalle.status_code == 200, "GET /api/v1/facturas/{uuid} responde 200")
        explicacion = detalle.json().get("explicacion_estado") or {}
        items = explicacion.get("items") or []
        revisar(
            explicacion.get("estado") == "EXCEPCION"
            and isinstance(items, list) and len(items) > 0
            and any(item.get("tipo") == "bloqueo" for item in items)
            and bool(explicacion.get("texto")),
            "el detalle devuelve explicacion_estado con los bloqueos abiertos de la factura de ejemplo",
        )
        revisar(
            all(
                {"tipo", "titulo", "texto"} <= set(item)
                for item in items
            ),
            "cada motivo de la explicación trae tipo, título y texto",
        )
        revisar(
            cliente.get(f"/api/v1/facturas/{UUID_01}", headers=cabecera, params={"huso": "No/Existe"}).status_code == 422,
            "el detalle rechaza un huso horario inválido",
        )
        revisar(
            cliente.get(f"/api/v1/facturas/{UUID_01}").status_code == 401,
            "sin sesión el detalle exige autenticación",
        )
    finally:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (RFC_X,))


def pruebas_api_casos_reales() -> None:
    """F-1: los cinco casos por la API, desde la carga o la consulta real."""
    print("F-1: cinco casos reales por API (carga, consulta SAT y reimportación)")
    rfc = "H4F3261226AC1"
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))
    empresa = str(api_cli.crear_empresa("H4-F3 Casos Reales", rfc))
    api_cli.crear_usuario(rfc, "admin.h4f3c@prueba.mx", "Admin H4F3C", "administrador", PWD)
    api_cli.crear_usuario(rfc, "fiscal.h4f3c@prueba.mx", "Fiscal H4F3C", "fiscalista", PWD)
    pac_anterior = (os.environ.get("AUDITORIA_PAC_MODO"), os.environ.get("AUDITORIA_PAC_SIMULADO_DIR"))
    temporal = tempfile.TemporaryDirectory(prefix="h4f3-pac-")
    pacdir = pathlib.Path(temporal.name)
    (pacdir / "estatus.json").write_text("{}", encoding="utf-8")
    os.environ["AUDITORIA_PAC_MODO"] = "simulado"
    os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pacdir)

    def cabecera_token(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def subir(token: str, uuid_cfdi: str, nombre: str = "01_pue_correcta.xml", folio: str = "9001") -> None:
        texto = (FIX / nombre).read_text(encoding="utf-8")
        original = {
            "01_pue_correcta.xml": UUID_01,
            "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
        }[nombre]
        texto = texto.replace(original, uuid_cfdi)
        texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
        respuesta = cliente.post(
            "/api/v1/archivos",
            headers=cabecera_token(token),
            files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
        )
        revisar(respuesta.status_code == 202, f"se sube el XML sintético {nombre} ({respuesta.status_code})")

    def procesar() -> None:
        salida = worker.procesar_siguiente(tenant_id=empresa)
        revisar(bool(salida and salida.get("estado") == "terminado"), "el worker procesa el XML sintético")

    def agregar_oc(uuid_cfdi: str, monto: str = "1160.00") -> None:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
                (empresa, uuid_cfdi),
            )
            con.execute(
                "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
                "VALUES (%s, %s, 'OC-F1', 'NDI150203K21', %s, true)",
                (empresa, uuid_cfdi, monto),
            )

    def detalle(uuid_cfdi: str, token: str) -> dict:
        respuesta = cliente.get(f"/api/v1/facturas/{uuid_cfdi}", headers=cabecera_token(token))
        revisar(respuesta.status_code == 200, f"GET detalle de {uuid_cfdi[:8]} responde 200")
        return respuesta.json()

    try:
        sesion_admin = cliente.post(
            "/api/v1/sesiones", json={"empresa": rfc, "email": "admin.h4f3c@prueba.mx", "password": PWD}
        )
        sesion_fiscal = cliente.post(
            "/api/v1/sesiones", json={"empresa": rfc, "email": "fiscal.h4f3c@prueba.mx", "password": PWD}
        )
        token_admin = sesion_admin.json()["token"]
        token_fiscal = sesion_fiscal.json()["token"]

        # Caso e: Lista automática con SAT sin consultar; G2 queda Sin verificar.
        uuid_e = "a0000001-0000-4000-8000-000000000001"
        agregar_oc(uuid_e)
        subir(token_admin, uuid_e)
        procesar()
        datos_e = detalle(uuid_e, token_admin)
        gates_e = {g["codigo"]: g["estado"] for g in (datos_e.get("auditoria") or {}).get("gates", [])}
        texto_e = datos_e["explicacion_estado"]["texto"]
        revisar(
            datos_e["factura"]["estado_auditoria"] == "LISTO"
            and gates_e.get("G2") == "SIN_VERIFICAR"
            and "Falta verificar" in texto_e
            and "G2 Vigencia (Sin verificar)" in texto_e
            and "Las puertas automáticas G1–G6 pasaron" not in texto_e,
            "e) Lista automática sin consulta SAT nombra G2 Vigencia (Sin verificar) y no afirma que todas las puertas pasaron",
        )

        # Casos a y b: primero no encontrada, luego consulta posterior vigente.
        uuid_sat = "a0000002-0000-4000-8000-000000000001"
        agregar_oc(uuid_sat)
        subir(token_admin, uuid_sat)
        procesar()
        (pacdir / "estatus.json").write_text(json.dumps({uuid_sat: "no_encontrado"}), encoding="utf-8")
        consulta_1 = cliente.post(f"/api/v1/sat/estatus/{uuid_sat}", headers=cabecera_token(token_fiscal))
        revisar(consulta_1.status_code == 200, "la primera consulta SAT simulada responde 200")
        datos_1 = detalle(uuid_sat, token_admin)
        revisar(
            datos_1["factura"]["estado_auditoria"] == "EXCEPCION"
            and "El SAT ya no la reporta vigente" in datos_1["explicacion_estado"]["texto"]
            and "No encontrada" in datos_1["explicacion_estado"]["texto"],
            "a) tras la consulta SAT no encontrada la explicación dice que el SAT ya no la reporta vigente",
        )
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE flujo_regresos_revision SET desde = now() - interval '2 days' "
                "WHERE tenant_id = %s AND lower(factura_uuid) = lower(%s)",
                (empresa, uuid_sat),
            )
        time.sleep(1.1)
        (pacdir / "estatus.json").write_text(json.dumps({uuid_sat: "vigente"}), encoding="utf-8")
        consulta_2 = cliente.post(f"/api/v1/sat/estatus/{uuid_sat}", headers=cabecera_token(token_fiscal))
        revisar(consulta_2.status_code == 200, "la consulta SAT posterior vigente responde 200")
        datos_2 = detalle(uuid_sat, token_admin)
        texto_2 = datos_2["explicacion_estado"]["texto"]
        from datetime import datetime
        fecha_2 = datetime.fromisoformat(consulta_2.json()["consultado_en"]).astimezone(MEXICO).strftime("%d/%m/%Y %H:%M")
        fecha_regreso_vieja = (datetime.now(MEXICO).replace(microsecond=0))
        revisar(
            datos_2["factura"]["estado_auditoria"] == "EXCEPCION"
            and "El SAT ya no la reporta vigente" not in texto_2
            and f"La última consulta al SAT, del {fecha_2}, la reporta Vigente" in texto_2
            and "falta revisarla" in texto_2
            and fecha_regreso_vieja.strftime("%d/%m/%Y") not in texto_2.split("Regresó a revisión el ")[1][:10]
            if "Regresó a revisión el " in texto_2 else False,
            "a/b) si la última consulta la da vigente, dice que regresó por el estatus de entonces, cita la fecha real de la última consulta y no la del regreso",
        )

        # Caso c: copia local cancelada sin ninguna consulta al SAT.
        uuid_c = "a0000003-0000-4000-8000-000000000001"
        agregar_oc(uuid_c)
        subir(token_admin, uuid_c)
        procesar()
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
                (empresa, uuid_c),
            )
        datos_c = detalle(uuid_c, token_admin)
        texto_c = datos_c["explicacion_estado"]["texto"]
        revisar(
            datos_c["factura"]["estado_auditoria"] == "EXCEPCION"
            and datos_c["factura"]["estatus_sat_visible"] == "sin_consultar"
            and datos_c["factura"]["sat_consultado_en"] is None
            and "copia local" in texto_c
            and "cancelada" in texto_c
            and "no hay ninguna consulta al SAT registrada" in texto_c
            and "Falta consultar al SAT" in texto_c
            and "su última consulta" not in texto_c,
            "c) copia local cancelada sin consulta SAT: dice que la copia local la marca cancelada y que falta consultar al SAT, sin inventar fecha",
        )

        # Caso d: Lista por ajuste y luego nueva versión del XML, sin bloqueo nuevo.
        uuid_d = "a0000004-0000-4000-8000-000000000001"
        subir(token_admin, uuid_d, "02_iva_tasa_invalida.xml", "9101")
        procesar()
        ajuste = cliente.post(
            f"/api/v1/paneles/control/facturas/{uuid_d}/ajustes",
            headers=cabecera_token(token_fiscal),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisión sintética para caso de versión"},
        )
        revisar(ajuste.status_code == 201, "se marca LISTO manual por API antes de cambiar la versión del XML")
        subir(token_admin, uuid_d, "02_iva_tasa_invalida.xml", "9102")
        procesar()
        datos_d = detalle(uuid_d, token_admin)
        texto_d = datos_d["explicacion_estado"]["texto"]
        aviso_d = str((datos_d["factura"].get("regreso_revision") or {}).get("aviso") or "")
        revisar(
            datos_d["factura"]["estado_auditoria"] == "EXCEPCION"
            and bool(datos_d["factura"].get("regreso_revision"))
            and "cambió de versión del XML" in texto_d
            and "por un bloqueo posterior" not in texto_d
            and "por 0 bloqueo" not in texto_d
            and "cambió de versión del XML" in aviso_d
            and "0 bloqueo" not in aviso_d,
            "d) nueva versión del XML tras ajuste LISTO: la explicación y el aviso hablan del cambio de versión, no de «bloqueo posterior» ni «0 bloqueo(s)»",
        )
    finally:
        if pac_anterior[0] is None:
            os.environ.pop("AUDITORIA_PAC_MODO", None)
        else:
            os.environ["AUDITORIA_PAC_MODO"] = pac_anterior[0]
        if pac_anterior[1] is None:
            os.environ.pop("AUDITORIA_PAC_SIMULADO_DIR", None)
        else:
            os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = pac_anterior[1]
        temporal.cleanup()
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def pruebas_api_r2_cancelacion_sobre_regreso() -> None:
    """R-2: si la última consulta real dice cancelada/no encontrada, decirlo siempre."""
    print("R-2: cancelación SAT sobre regresos previos (antes y después de reprocesar)")
    from datetime import datetime as _dt

    rfc = "H4F3261226R21"
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))
    empresa = str(api_cli.crear_empresa("H4-F3 R2", rfc))
    api_cli.crear_usuario(rfc, "fiscal.r2@prueba.mx", "Fiscal R2", "fiscalista", PWD)
    pac_anterior = (os.environ.get("AUDITORIA_PAC_MODO"), os.environ.get("AUDITORIA_PAC_SIMULADO_DIR"))
    temporal = tempfile.TemporaryDirectory(prefix="h4f3-r2-pac-")
    pacdir = pathlib.Path(temporal.name)
    (pacdir / "estatus.json").write_text("{}", encoding="utf-8")
    os.environ["AUDITORIA_PAC_MODO"] = "simulado"
    os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pacdir)

    def cab(t: str) -> dict:
        return {"Authorization": f"Bearer {t}"}

    def subir(token: str, uuid_cfdi: str, nombre: str = "01_pue_correcta.xml", folio: str = "9001") -> None:
        texto = (FIX / nombre).read_text(encoding="utf-8")
        original = {
            "01_pue_correcta.xml": UUID_01,
            "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
        }[nombre]
        texto = texto.replace(original, uuid_cfdi).replace("GHA180912Q34", rfc)
        texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
        r = cliente.post(
            "/api/v1/archivos", headers=cab(token),
            files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
        )
        revisar(r.status_code == 202, f"se sube XML sintético para R-2 ({r.status_code})")

    def procesar() -> None:
        salida = worker.procesar_siguiente(tenant_id=empresa)
        revisar(bool(salida and salida.get("estado") == "terminado"), "el worker procesa el XML de R-2")

    def con_oc(uuid_cfdi: str, monto: str = "1160.00") -> None:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
                (empresa, uuid_cfdi),
            )
            con.execute(
                "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
                "VALUES (%s, %s, 'OC-R2', 'NDI150203K21', %s, true)",
                (empresa, uuid_cfdi, monto),
            )

    def sin_oc(uuid_cfdi: str) -> None:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
                (empresa, uuid_cfdi),
            )

    def reprocesar(uuid_cfdi: str, motivo: str) -> None:
        r = cliente.post(
            f"/api/v1/paneles/control/facturas/{uuid_cfdi}/reprocesar",
            headers=cab(tok_fiscal), json={"desde_etapa": "recepcion", "motivo": motivo},
        )
        revisar(r.status_code == 202, f"reprocesar responde 202 ({r.status_code})")
        procesar()

    def consultar_sat(uuid_cfdi: str, estado: str) -> dict:
        (pacdir / "estatus.json").write_text(json.dumps({uuid_cfdi: estado}), encoding="utf-8")
        r = cliente.post(f"/api/v1/sat/estatus/{uuid_cfdi}", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, f"la consulta SAT simulada responde 200 ({r.status_code})")
        return r.json()

    def detalle(uuid_cfdi: str) -> dict:
        r = cliente.get(f"/api/v1/facturas/{uuid_cfdi}", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "GET detalle R-2 responde 200")
        return r.json()

    def fecha_local(iso: str) -> str:
        return _dt.fromisoformat(iso).astimezone(MEXICO).strftime("%d/%m/%Y %H:%M")

    def comprobar_sat(datos: dict, iso_consulta: str, etiqueta: str) -> None:
        texto = datos["explicacion_estado"]["texto"]
        fecha = fecha_local(iso_consulta)
        revisar(
            "El SAT ya no la reporta vigente" in texto
            and "Cancelada" in texto
            and fecha in texto,
            f"{etiqueta}: la explicación dice que el SAT ya no la reporta vigente con la fecha real {fecha}",
        )

    try:
        sesion_f = cliente.post(
            "/api/v1/sesiones", json={"empresa": rfc, "email": "fiscal.r2@prueba.mx", "password": PWD}
        )
        revisar(sesion_f.status_code == 201, "se crea la sesión de R-2")
        tok_fiscal = sesion_f.json()["token"]

        # Secuencia 1: Lista automática -> pierde OC -> regresa -> restaura OC -> vuelve a Lista -> SAT cancela.
        uuid_1 = "b0000001-0000-4000-8000-000000000001"
        con_oc(uuid_1)
        subir(tok_fiscal, uuid_1)
        procesar()
        sin_oc(uuid_1)
        reprocesar(uuid_1, "quitar la orden de compra")
        restaurar = detalle(uuid_1)
        revisar(
            restaurar["factura"]["estado_auditoria"] == "EXCEPCION"
            and any(i.get("tipo") == "regreso" for i in restaurar["explicacion_estado"]["items"]),
            "secuencia 1: la falta de OC la regresa a revisión",
        )
        con_oc(uuid_1)
        reprocesar(uuid_1, "restaurar la orden de compra")
        ajuste = cliente.post(
            f"/api/v1/paneles/control/facturas/{uuid_1}/ajustes",
            headers=cab(tok_fiscal),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada con la orden restaurada"},
        )
        revisar(ajuste.status_code == 201, "secuencia 1: vuelve a Lista tras revisar con la OC restaurada")
        consulta_1 = consultar_sat(uuid_1, "cancelado")
        comprobar_sat(detalle(uuid_1), consulta_1["consultado_en"], "secuencia 1 antes de reprocesar")
        reprocesar(uuid_1, "reprocesar tras cancelación SAT")
        comprobar_sat(detalle(uuid_1), consulta_1["consultado_en"], "secuencia 1 después de reprocesar")

        # Secuencia 2: regreso por OC aún abierta y después SAT cancela.
        uuid_2 = "b0000002-0000-4000-8000-000000000001"
        con_oc(uuid_2)
        subir(tok_fiscal, uuid_2)
        procesar()
        sin_oc(uuid_2)
        reprocesar(uuid_2, "quitar la orden de compra")
        consulta_2 = consultar_sat(uuid_2, "cancelado")
        comprobar_sat(detalle(uuid_2), consulta_2["consultado_en"], "secuencia 2 OC abierta + SAT, antes de reprocesar")
        reprocesar(uuid_2, "reprocesar OC abierta y SAT cancelada")
        comprobar_sat(detalle(uuid_2), consulta_2["consultado_en"], "secuencia 2 OC abierta + SAT, después de reprocesar")

        # Secuencia 3: regreso por cambio de versión del XML y después SAT cancela.
        uuid_3 = "b0000003-0000-4000-8000-000000000001"
        subir(tok_fiscal, uuid_3, "02_iva_tasa_invalida.xml", "9101")
        procesar()
        ajuste_3 = cliente.post(
            f"/api/v1/paneles/control/facturas/{uuid_3}/ajustes",
            headers=cab(tok_fiscal),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisión sintética antes de nueva versión"},
        )
        revisar(ajuste_3.status_code == 201, "secuencia 3: se marca Listo antes de la nueva versión")
        subir(tok_fiscal, uuid_3, "02_iva_tasa_invalida.xml", "9102")
        procesar()
        detalle_3 = detalle(uuid_3)
        revisar(
            "cambió de versión del XML" in detalle_3["explicacion_estado"]["texto"],
            "secuencia 3: la nueva versión del XML la regresa a revisión",
        )
        consulta_3 = consultar_sat(uuid_3, "cancelado")
        comprobar_sat(detalle(uuid_3), consulta_3["consultado_en"], "secuencia 3 versión + SAT, antes de reprocesar")
        reprocesar(uuid_3, "reprocesar versión y SAT cancelada")
        comprobar_sat(detalle(uuid_3), consulta_3["consultado_en"], "secuencia 3 versión + SAT, después de reprocesar")
    finally:
        if pac_anterior[0] is None:
            os.environ.pop("AUDITORIA_PAC_MODO", None)
        else:
            os.environ["AUDITORIA_PAC_MODO"] = pac_anterior[0]
        if pac_anterior[1] is None:
            os.environ.pop("AUDITORIA_PAC_SIMULADO_DIR", None)
        else:
            os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = pac_anterior[1]
        temporal.cleanup()
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def pruebas_api_r3_regreso_resuelto() -> None:
    """R-3: si el regreso guardó bloqueos ya resueltos, nombrarlos en pasado."""
    print("R-3: motivo del regreso ya resuelto se nombra en pasado")
    from datetime import datetime as _dt

    rfc = "H4F3261226R31"
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))
    empresa = str(api_cli.crear_empresa("H4-F3 R3", rfc))
    api_cli.crear_usuario(rfc, "fiscal.r3@prueba.mx", "Fiscal R3", "fiscalista", PWD)
    pac_anterior = (os.environ.get("AUDITORIA_PAC_MODO"), os.environ.get("AUDITORIA_PAC_SIMULADO_DIR"))
    temporal = tempfile.TemporaryDirectory(prefix="h4f3-r3-pac-")
    pacdir = pathlib.Path(temporal.name)
    (pacdir / "estatus.json").write_text("{}", encoding="utf-8")
    os.environ["AUDITORIA_PAC_MODO"] = "simulado"
    os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(pacdir)

    def cab(t: str) -> dict:
        return {"Authorization": f"Bearer {t}"}

    def subir(uuid_cfdi: str) -> None:
        texto = (FIX / "01_pue_correcta.xml").read_text(encoding="utf-8")
        texto = texto.replace(UUID_01, uuid_cfdi).replace("GHA180912Q34", rfc)
        texto = texto.replace('Folio="1001"', 'Folio="9001"')
        r = cliente.post(
            "/api/v1/archivos", headers=cab(tok_fiscal),
            files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
        )
        revisar(r.status_code == 202, f"se sube XML sintético R-3 ({r.status_code})")

    def procesar() -> None:
        salida = worker.procesar_siguiente(tenant_id=empresa)
        revisar(bool(salida and salida.get("estado") == "terminado"), "el worker procesa el XML de R-3")

    def con_oc(uuid_cfdi: str) -> None:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
                (empresa, uuid_cfdi),
            )
            con.execute(
                "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
                "VALUES (%s, %s, 'OC-R3', 'NDI150203K21', 1160.00, true)",
                (empresa, uuid_cfdi),
            )

    def sin_oc(uuid_cfdi: str) -> None:
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute(
                "DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)",
                (empresa, uuid_cfdi),
            )

    def reprocesar(uuid_cfdi: str, motivo: str) -> None:
        r = cliente.post(
            f"/api/v1/paneles/control/facturas/{uuid_cfdi}/reprocesar",
            headers=cab(tok_fiscal), json={"desde_etapa": "recepcion", "motivo": motivo},
        )
        revisar(r.status_code == 202, f"reprocesar R-3 responde 202 ({r.status_code})")
        procesar()

    def detalle(uuid_cfdi: str) -> dict:
        r = cliente.get(f"/api/v1/facturas/{uuid_cfdi}", headers=cab(tok_fiscal))
        revisar(r.status_code == 200, "GET detalle R-3 responde 200")
        return r.json()

    try:
        sesion_f = cliente.post(
            "/api/v1/sesiones", json={"empresa": rfc, "email": "fiscal.r3@prueba.mx", "password": PWD}
        )
        revisar(sesion_f.status_code == 201, "se crea la sesión de R-3")
        tok_fiscal = sesion_f.json()["token"]

        # Caso 1: Lista automática -> pierde OC -> regresa; repone OC y reprocesa (sin ajuste manual).
        uuid_1 = "c0000001-0000-4000-8000-000000000001"
        con_oc(uuid_1)
        subir(uuid_1)
        procesar()
        inicial = detalle(uuid_1)
        revisar(inicial["factura"]["estado_auditoria"] == "LISTO", "R-3 caso 1 parte de Lista automática")
        sin_oc(uuid_1)
        reprocesar(uuid_1, "quitar orden de compra")
        con_oc(uuid_1)
        reprocesar(uuid_1, "repone la orden de compra")
        datos_1 = detalle(uuid_1)
        texto_1 = datos_1["explicacion_estado"]["texto"]
        revisar(
            datos_1["factura"]["estado_auditoria"] == "EXCEPCION"
            and "CONC_SIN_OC" in texto_1
            and "ya no está abierto" in texto_1
            and "Falta el detalle" not in texto_1
            and "Regresó a revisión" in texto_1,
            "R-3 caso 1: al reponer la OC y reprocesar, nombra CONC_SIN_OC en pasado y no dice «Falta el detalle»",
        )
        revisar(
            bool(datos_1["factura"].get("regreso_revision"))
            and any(h.get("codigo") == "CONC_SIN_OC" for h in (datos_1["factura"]["regreso_revision"].get("bloqueos_detalle") or []))
            and not (datos_1["factura"].get("ajuste_manual")),
            "R-3 caso 1: es Lista automática sin ajuste manual y el regreso conserva CONC_SIN_OC",
        )

        # Caso 2: pierde OC y se marca resuelto el bloqueo (sin reponer la OC).
        uuid_2 = "c0000002-0000-4000-8000-000000000001"
        con_oc(uuid_2)
        subir(uuid_2)
        procesar()
        sin_oc(uuid_2)
        reprocesar(uuid_2, "quitar orden de compra para caso resuelto")
        excepciones = cliente.get(
            "/api/v1/excepciones", headers=cab(tok_fiscal), params={"estado": "abierto", "limite": 500}
        )
        revisar(excepciones.status_code == 200, "se listan las excepciones abiertas de R-3")
        hallazgo = next(
            (
                h for h in excepciones.json().get("excepciones", [])
                if (h.get("factura") or {}).get("uuid_cfdi") == uuid_2 and h.get("codigo") == "CONC_SIN_OC"
            ),
            None,
        )
        revisar(hallazgo is not None, "existe el hallazgo abierto CONC_SIN_OC de R-3 caso 2")
        if hallazgo is not None:
            r_res = cliente.patch(
                f"/api/v1/excepciones/{hallazgo['id']}",
                headers=cab(tok_fiscal),
                json={"estado": "resuelto", "nota": "Orden de compra repuesta en el sistema"},
            )
            revisar(r_res.status_code == 200 and r_res.json().get("estado") == "resuelto", "se marca resuelto CONC_SIN_OC por API")
        datos_2 = detalle(uuid_2)
        texto_2 = datos_2["explicacion_estado"]["texto"]
        revisar(
            datos_2["factura"]["estado_auditoria"] == "EXCEPCION"
            and "CONC_SIN_OC" in texto_2
            and "ya no está abierto" in texto_2
            and "Falta el detalle" not in texto_2,
            "R-3 caso 2: con el bloqueo marcado resuelto, nombra CONC_SIN_OC en pasado y no dice «Falta el detalle»",
        )

        # Caso 3: tras el caso 1, una consulta SAT cancelada manda; no se atribuye el estado a la OC.
        (pacdir / "estatus.json").write_text(json.dumps({uuid_1: "cancelado"}), encoding="utf-8")
        consulta = cliente.post(f"/api/v1/sat/estatus/{uuid_1}", headers=cab(tok_fiscal))
        revisar(consulta.status_code == 200, "la consulta SAT simulada de R-3 responde 200")
        fecha_sat = _dt.fromisoformat(consulta.json()["consultado_en"]).astimezone(MEXICO).strftime("%d/%m/%Y %H:%M")
        datos_3 = detalle(uuid_1)
        texto_3 = datos_3["explicacion_estado"]["texto"]
        revisar(
            "El SAT ya no la reporta vigente" in texto_3
            and fecha_sat in texto_3
            and "ahora está en Excepción por" not in texto_3,
            "R-3 caso 3: tras reponer la OC, si el SAT la cancela sale la frase del SAT con su fecha y no atribuye el estado a la OC",
        )
    finally:
        if pac_anterior[0] is None:
            os.environ.pop("AUDITORIA_PAC_MODO", None)
        else:
            os.environ["AUDITORIA_PAC_MODO"] = pac_anterior[0]
        if pac_anterior[1] is None:
            os.environ.pop("AUDITORIA_PAC_SIMULADO_DIR", None)
        else:
            os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = pac_anterior[1]
        temporal.cleanup()
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def main() -> int:
    pruebas_unitarias()
    pruebas_api()
    pruebas_api_casos_reales()
    pruebas_api_r2_cancelacion_sobre_regreso()
    pruebas_api_r3_regreso_resuelto()
    if FALLOS:
        print(f"\nH4-F3: {len(FALLOS)} comprobación(es) fallaron.")
        return 1
    print("\nH4-F3: todas las comprobaciones pasaron.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
