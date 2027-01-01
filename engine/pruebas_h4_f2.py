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
from facturas_totales import acumular_totales  # noqa: E402

RFC_A = "GHA180912Q34"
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
UUID_01 = "11111111-1111-1111-1111-111111111111"
UUID_02 = "22222222-2222-2222-2222-222222222222"
UUID_03 = "33333333-3333-3333-3333-333333333333"
UUID_04 = "44444444-4444-4444-4444-444444444444"
UUID_USD = "55555555-5555-5555-5555-555555555555"
UUID_NOTA = "66666666-6666-6666-6666-666666666666"
UUID_06 = UUID_NOTA
UUID_09 = "99999999-9999-9999-9999-999999999999"
UUID_14 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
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

        # Preparación sintética: una emitida (03), tres estatus SAT consultados
        # (01 vigente, 02 cancelada, 06 no encontrada) y el resto sin consultar.
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            con.execute(
                "UPDATE facturas SET rfc_emisor = %s, rfc_receptor = 'LAC850101AB1' WHERE tenant_id = %s AND uuid_cfdi = %s",
                (RFC_A, empresa_a, UUID_03),
            )
            for uuid_cfdi, estado_sat, local in (
                (UUID_01, "vigente", "vigente"),
                (UUID_02, "cancelado", "cancelada"),
                (UUID_06, "no_encontrado", "no_encontrada"),
            ):
                con.execute(
                    "UPDATE facturas SET estatus_sat = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (local, empresa_a, uuid_cfdi),
                )
                con.execute(
                    """
                    INSERT INTO sat_estatus_cfdi
                        (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total,
                         estado, estado_anterior, codigo, mensaje, consultado_por, consultado_en)
                    SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total,
                           %s, estatus_sat, 'PRUEBA', 'Consulta sintética', NULL, now() - interval '1 day'
                      FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s
                    """,
                    (estado_sat, empresa_a, uuid_cfdi),
                )
            con.commit()

        print("Bandeja: estatus SAT y totales por lado/categoría sobre todo el filtro")
        base = leer(token_admin)
        revisar(base["total"] == 8 and len(base["facturas"]) == 8, "la bandeja devuelve las 8 facturas sintéticas")
        totales = base["totales"]
        revisar(
            totales["facturas"] == 8
            and totales["facturas_mxn"] == 7
            and totales["facturas_otra_moneda"] == 1
            and "importe_mxn" not in totales,
            f"los totales no muestran una cifra MXN única que mezcle grupos ({totales})",
        )
        por_uuid = {fila["uuid_cfdi"]: fila for fila in base["facturas"]}
        revisar(
            all(
                "nombre_receptor" in fila
                and "subtotal" in fila
                and "iva_trasladado" in fila
                and "metodo_pago" in fila
                and "cuenta" in fila
                for fila in base["facturas"]
            )
            and por_uuid[UUID_01]["nombre_receptor"] == "GRUPO HALCON SA DE CV"
            and por_uuid[UUID_01]["subtotal"] == "1000.00"
            and por_uuid[UUID_01]["iva_trasladado"] == "160.00"
            and por_uuid[UUID_01]["metodo_pago"] == "PUE"
            and por_uuid[UUID_01]["rfc_receptor"] == RFC_A,
            "la bandeja expone cliente, subtotal, IVA, método de pago y cuenta aunque la hoja los muestre desde el inicio",
        )
        revisar(
            por_uuid[UUID_01]["estatus_sat_visible"] == "vigente"
            and por_uuid[UUID_02]["estatus_sat_visible"] == "cancelada"
            and por_uuid[UUID_06]["estatus_sat_visible"] == "no_encontrada"
            and all(por_uuid[u]["estatus_sat_visible"] == "sin_consultar" for u in (UUID_03, UUID_04, UUID_USD, UUID_09, UUID_14)),
            "el estatus visible sale de la última consulta SAT: vigente, cancelada, no encontrada o sin consultar",
        )
        revisar(
            por_uuid[UUID_01]["sat_consultado_en"]
            and por_uuid[UUID_02]["sat_consultado_en"]
            and por_uuid[UUID_06]["sat_consultado_en"]
            and por_uuid[UUID_04]["sat_consultado_en"] is None,
            "la lista trae la fecha de consulta cuando existe y queda vacía si nunca se consultó",
        )
        revisar(
            totales["por_estatus_sat"] == {"sin_consultar": 5, "vigente": 1, "cancelada": 1, "no_encontrada": 1}
            and totales["por_moneda"] == {"MXN": 7, "USD": 1}
            and sum(totales["por_estado"].values()) == 8
            and sum(totales["por_fuente"].values()) == 8,
            "los totales agrupan por estatus SAT, moneda, estado y fuente sin perder filas",
        )
        revisar(
            totales["grupos"]["recibidas"]["facturas"] == 7
            and totales["grupos"]["emitidas"]["facturas"] == 1
            and totales["grupos"]["sin_lado"]["facturas"] == 0,
            "los totales separan emitidas y recibidas (1 emitida y 7 recibidas) sin mezclar lados",
        )
        canceladas_mxn = sum(
            float(f["total"]) for f in base["facturas"]
            if f["estatus_sat_visible"] == "cancelada" and f["moneda"] == "MXN"
        )
        no_encontradas_mxn = sum(
            float(f["total"]) for f in base["facturas"]
            if f["estatus_sat_visible"] == "no_encontrada" and f["moneda"] == "MXN"
        )
        revisar(
            float(totales["grupos"]["recibidas"]["categorias"]["canceladas"]["importe_mxn"]) == round(canceladas_mxn, 2)
            and float(totales["grupos"]["recibidas"]["categorias"]["no_encontradas"]["importe_mxn"]) == round(no_encontradas_mxn, 2)
            and totales["grupos"]["emitidas"]["categorias"]["ingresos"]["facturas"] == 1,
            "canceladas y no encontradas van en su propia categoría; no se suman como ingresos",
        )
        revisar(
            all(f.get("lado") in ("emitidas", "recibidas", "sin_lado") and f.get("lado_etiqueta") for f in base["facturas"])
            and totales["por_lado"] == {"emitidas": 1, "recibidas": 7, "sin_lado": 0}
            and sum(grupo["facturas"] for grupo in totales["grupos"].values()) == totales["facturas"] == 8,
            "la bandeja trae Lado visible y la suma de grupos por lado iguala las facturas filtradas",
        )
        veredictos_verdad = {"verificado": "Verificado", "parcial": "Parcial", "con_contradicciones": "Con contradicciones", "no_verificable": "No verificable", "sin_verificar": "Sin verificar"}
        resumen_verdad = cliente.get(
            "/api/v1/verdad/resumen", headers=cabecera(token_admin), params={"anio": 2026, "mes": 11}
        ).json()
        revisar(
            all(f.get("verdad_veredicto") in veredictos_verdad for f in base["facturas"])
            and sum(resumen_verdad["veredictos"].values()) == 8,
            "cada factura expone su veredicto de Fuente de verdad persistido y el resumen suma las 8 del mes",
        )
        for codigo, etiqueta in veredictos_verdad.items():
            por_param = leer(token_admin, {"verdad": codigo, "anio": 2026, "mes": 11, "limite": 100})
            por_col = leer(token_admin, {"col_verdad": etiqueta, "anio": 2026, "mes": 11, "limite": 100})
            revisar(
                por_param["total"] == resumen_verdad["veredictos"].get(codigo, 0)
                and por_col["total"] == por_param["total"]
                and all(f["verdad_veredicto"] == codigo for f in por_param["facturas"])
                and all(f["verdad_veredicto"] == codigo for f in por_col["facturas"]),
                f"M-2: Fuente de verdad «{etiqueta}» filtra por parámetro y por columna exactamente el conteo del resumen ({por_param['total']})",
            )
        abiertas_totales = cliente.get(
            "/api/v1/excepciones", headers=cabecera(token_admin), params={"estado": "abierto", "limite": 1000}
        ).json()
        abiertas_una = cliente.get(
            "/api/v1/excepciones", headers=cabecera(token_admin), params={"estado": "abierto", "limite": 1}
        ).json()
        revisar(
            isinstance(abiertas_una.get("total"), int)
            and abiertas_una["total"] == len(abiertas_totales["excepciones"]) == abiertas_totales.get("total")
            and len(abiertas_una["excepciones"]) == (1 if abiertas_una["total"] > 0 else 0),
            "B-1: /api/v1/excepciones devuelve el total de abiertas aunque la lista se limite a una",
        )
        segunda = totales["por_segunda_revision"]
        revisar(
            set(segunda) == {"si", "no", "pendiente", "excluida"}
            and sum(segunda.values()) == totales["facturas"] == 8
            and all(
                f.get("segunda_revision_estado") in segunda
                and f.get("segunda_revision_etiqueta")
                for f in base["facturas"]
            ),
            "Segunda revisión trae estado y etiqueta en cada factura y sus cuatro conteos suman lo filtrado",
        )
        from api_negocio import _clasificar_segunda_revision  # noqa: E402

        revisar(
            _clasificar_segunda_revision({"revision": {"id": "r"}})["segunda_revision_estado"] == "si"
            and _clasificar_segunda_revision({"efectivo": {"estado": "LISTO"}, "motivo": "sin_confirmacion"})["segunda_revision_estado"] == "pendiente"
            and _clasificar_segunda_revision({"efectivo": {"estado": "EXCEPCION"}, "motivo": "excepcion"})["segunda_revision_estado"] == "no"
            and _clasificar_segunda_revision({"exclusion": "cancelada"})["segunda_revision_estado"] == "excluida",
            "la clasificación distingue Sí, No, Pendiente y Excluida con su motivo",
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

        print("Totales rotulados de aceptación (factura 1,000 + nota 200 + cancelada 500 + USD 100)")
        ejemplo = acumular_totales(
            [
                {"rfc_emisor": "X", "rfc_receptor": RFC_A, "tipo": "I", "estatus_sat_visible": "vigente", "moneda": "MXN", "total": "1000.00"},
                {"rfc_emisor": "X", "rfc_receptor": RFC_A, "tipo": "E", "estatus_sat_visible": "sin_consultar", "moneda": "MXN", "total": "200.00"},
                {"rfc_emisor": "X", "rfc_receptor": RFC_A, "tipo": "I", "estatus_sat_visible": "cancelada", "moneda": "MXN", "total": "500.00"},
                {"rfc_emisor": "X", "rfc_receptor": RFC_A, "tipo": "I", "estatus_sat_visible": "sin_consultar", "moneda": "USD", "total": "100.00"},
            ],
            RFC_A,
        )
        categorias_ejemplo = ejemplo["grupos"]["recibidas"]["categorias"]
        revisar(
            categorias_ejemplo["ingresos"]["importe_mxn"] == "1000.00"
            and categorias_ejemplo["notas_credito"]["importe_mxn"] == "200.00"
            and categorias_ejemplo["canceladas"]["importe_mxn"] == "500.00"
            and categorias_ejemplo["ingresos"]["facturas_otra_moneda"] == 1
            and "1700" not in str(ejemplo).replace(",", ""),
            "cuatro facturas de prueba dan tres cifras rotuladas (1,000 / 200 / 500) y la USD aparte; ninguna dice 1,700",
        )
        revisar(
            acumular_totales(
                [
                    {"rfc_emisor": RFC_A, "rfc_receptor": "OTRO", "tipo": "I", "estatus_sat_visible": "vigente", "moneda": "MXN", "total": "700.00"},
                    {"rfc_emisor": "OTRO", "rfc_receptor": RFC_A, "tipo": "I", "estatus_sat_visible": "vigente", "moneda": "MXN", "total": "300.00"},
                ],
                RFC_A,
            )["grupos"]["emitidas"]["categorias"]["ingresos"]["importe_mxn"] == "700.00"
            and acumular_totales(
                [
                    {"rfc_emisor": RFC_A, "rfc_receptor": "OTRO", "tipo": "I", "estatus_sat_visible": "vigente", "moneda": "MXN", "total": "700.00"},
                    {"rfc_emisor": "OTRO", "rfc_receptor": RFC_A, "tipo": "I", "estatus_sat_visible": "vigente", "moneda": "MXN", "total": "300.00"},
                ],
                RFC_A,
            )["grupos"]["recibidas"]["categorias"]["ingresos"]["importe_mxn"] == "300.00",
            "emitidas y recibidas se acumulan por separado",
        )

        print("Filtros por periodo, tipo, moneda, fuente, bloqueos, hallazgos y columnas")
        usd = leer(token_admin, {"moneda": "USD"})
        revisar(
            usd["total"] == 1 and usd["facturas"][0]["uuid_cfdi"] == UUID_USD
            and usd["totales"]["facturas_mxn"] == 0 and usd["totales"]["facturas_otra_moneda"] == 1
            and usd["totales"]["grupos"]["recibidas"]["categorias"]["ingresos"]["importe_mxn"] == "0.00",
            "filtrar USD deja sólo la factura USD y no la suma en MXN",
        )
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
        lado_emitidas = leer(token_admin, {"lado": "emitidas", "limite": 100})
        revisar(
            lado_emitidas["total"] == 1
            and lado_emitidas["facturas"][0]["uuid_cfdi"] == UUID_03
            and lado_emitidas["totales"]["por_lado"] == {"emitidas": 1, "recibidas": 0, "sin_lado": 0},
            "el filtro de Lado emitidas devuelve la factura emitida y sus totales se recalculan",
        )
        for codigo, etiqueta in (("si", "Sí"), ("no", "No"), ("pendiente", "Pendiente"), ("excluida", "Excluida")):
            por_param = leer(token_admin, {"segunda_revision": codigo, "limite": 100})
            por_columna = leer(token_admin, {"col_segunda_revision": etiqueta, "limite": 100})
            revisar(
                por_param["total"] == totales["por_segunda_revision"][codigo]
                and por_columna["total"] == por_param["total"]
                and all(f["segunda_revision_estado"] == codigo for f in por_param["facturas"])
                and all(f["segunda_revision_estado"] == codigo for f in por_columna["facturas"]),
                f"Segunda revisión «{etiqueta}» filtra por parámetro y por columna con el mismo conteo",
            )
        excepcion = leer(token_admin, {"col_estado": "Excepción"})
        excepcion_esperada = [f for f in base["facturas"] if f["estado_auditoria"] == "EXCEPCION"]
        revisar(
            excepcion["total"] == len(excepcion_esperada)
            and all(f["estado_auditoria"] == "EXCEPCION" for f in excepcion["facturas"])
            and excepcion["totales"]["por_estado"]["EXCEPCION"] == len(excepcion_esperada),
            "el filtro de la columna Estado coincide con el estado efectivo",
        )
        for etiqueta, uuid_esperado in (("Vigente", UUID_01), ("Cancelada", UUID_02), ("No encontrada", UUID_06)):
            filtrada = leer(token_admin, {"col_estatus_sat": etiqueta})
            revisar(
                filtrada["total"] == 1 and filtrada["facturas"][0]["uuid_cfdi"] == uuid_esperado,
                f"el filtro Estatus SAT «{etiqueta}» devuelve exactamente la factura consultada",
            )
        sin_consultar = leer(token_admin, {"col_estatus_sat": "Sin consultar"})
        revisar(
            sin_consultar["total"] == 5
            and all(f["estatus_sat_visible"] == "sin_consultar" for f in sin_consultar["facturas"]),
            "el filtro «Sin consultar» devuelve las 5 nunca consultadas y no las marca vigentes",
        )
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            con.execute(
                "INSERT INTO sat_estatus_cfdi (tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado, estado_anterior, codigo, mensaje, consultado_por, consultado_en) "
                "SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, 'vigente', estatus_sat, 'PRUEBA', 'Consulta sintética', NULL, now() - interval '1 hour' "
                "FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_a, UUID_01),
            )
            con.commit()
        esperados_expediente = (
            (UUID_01, "vigente", "Vigente", "confirmado"),
            (UUID_02, "cancelada", "Cancelada", "confirmado"),
            (UUID_06, "no_encontrada", "No encontrada", "confirmado"),
            (UUID_04, "sin_consultar", "Sin consultar", "no_verificable"),
        )
        for uuid_factura, visible_api, etiqueta_api, veredicto_exp in esperados_expediente:
            fila = next(f for f in leer(token_admin, {"limite": 100})["facturas"] if f["uuid_cfdi"] == uuid_factura)
            expediente = cliente.get(f"/api/v1/verdad/facturas/{uuid_factura}", headers=cabecera(token_admin))
            hecho = next(
                (h for h in (expediente.json().get("hechos") or []) if h.get("clave") == "estatus_sat"),
                {},
            ) if expediente.status_code == 200 else {}
            coincide_valor = (
                hecho.get("valor_verdad") == visible_api
                if veredicto_exp == "confirmado"
                else hecho.get("veredicto") == "no_verificable" and "Sin consulta" in str(hecho.get("valor_verdad"))
            )
            revisar(
                fila["estatus_sat_visible"] == visible_api and hecho.get("veredicto") == veredicto_exp and coincide_valor,
                f"estatus SAT de la lista «{etiqueta_api}» coincide con el expediente ({uuid_factura[:8]})",
            )
        comas = leer(token_admin, {"col_total": "1,160"})
        sin_comas = leer(token_admin, {"col_total": "1160"})
        revisar(
            comas["total"] == sin_comas["total"] and comas["total"] > 0
            and [f["uuid_cfdi"] for f in comas["facturas"]] == [f["uuid_cfdi"] for f in sin_comas["facturas"]],
            "el filtro de Total reconoce tanto 1,160 con coma como 1160 sin coma",
        )
        sin_bloqueos = leer(token_admin, {"col_bloqueos": "0"})
        revisar(
            sin_bloqueos["total"] == sum(1 for f in base["facturas"] if f["bloqueos_abiertos"] == 0)
            and all(f["bloqueos_abiertos"] == 0 for f in sin_bloqueos["facturas"]),
            "el filtro numérico de Bloqueos compara el número exacto",
        )
        por_cliente = leer(token_admin, {"col_cliente": "GRUPO HALCON"})
        revisar(
            por_cliente["total"] == 8
            and all(f["nombre_receptor"] == "GRUPO HALCON SA DE CV" for f in por_cliente["facturas"]),
            "el filtro de la columna Cliente usa el nombre del receptor y coincide con lo visible",
        )
        subtotal_con_coma = leer(token_admin, {"col_subtotal": "20,000"})
        subtotal_sin_coma = leer(token_admin, {"col_subtotal": "20000"})
        revisar(
            subtotal_con_coma["total"] == 1
            and subtotal_con_coma["facturas"][0]["uuid_cfdi"] == UUID_09
            and subtotal_con_coma["total"] == subtotal_sin_coma["total"]
            and [f["uuid_cfdi"] for f in subtotal_con_coma["facturas"]] == [f["uuid_cfdi"] for f in subtotal_sin_coma["facturas"]],
            "el filtro de Subtotal reconoce 20,000 con coma y 20000 sin coma",
        )
        iva_esperados = [f for f in base["facturas"] if str(f["iva_trasladado"]) == "160.00"]
        por_iva = leer(token_admin, {"col_iva": "160.00", "limite": 100})
        revisar(
            por_iva["total"] == len(iva_esperados)
            and sorted(f["uuid_cfdi"] for f in por_iva["facturas"]) == sorted(f["uuid_cfdi"] for f in iva_esperados),
            "el filtro de IVA coincide con el IVA trasladado visible de cada factura",
        )
        por_metodo = leer(token_admin, {"col_metodo_pago": "ppd"})
        revisar(
            por_metodo["total"] == 2
            and sorted(f["uuid_cfdi"] for f in por_metodo["facturas"]) == sorted([UUID_09, UUID_14]),
            "el filtro de Método de pago devuelve sólo las facturas PPD",
        )
        cuenta_esperada = [f for f in base["facturas"] if (f["cuenta"] or "Sin asignar") == "Sin asignar"]
        por_cuenta = leer(token_admin, {"col_cuenta": "sin asignar", "limite": 100})
        revisar(
            por_cuenta["total"] == len(cuenta_esperada)
            and sorted(f["uuid_cfdi"] for f in por_cuenta["facturas"]) == sorted(f["uuid_cfdi"] for f in cuenta_esperada),
            "el filtro de Cuenta coincide con la cuenta visible o «Sin asignar»",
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
        revisar(desc["facturas"][0]["total"] == "23200.00" and desc["totales"]["facturas"] == 8 and desc["totales"]["por_moneda"] == {"MXN": 7, "USD": 1}, "ordenar por Total descendente pone primero el importe mayor")
        filtrado_paginado = leer(token_admin, {"col_estado": "Excepción", "limite": 1})
        filtrado_completo = leer(token_admin, {"col_estado": "Excepción", "limite": 100})
        revisar(len(filtrado_paginado["facturas"]) == 1 and filtrado_paginado["totales"] == filtrado_completo["totales"], "los totales del filtro se calculan sobre todo el resultado y no sobre la página")
        for clave in ("fecha", "tipo", "emisor", "cliente", "rfc_emisor", "lado", "uuid", "subtotal", "iva", "total", "moneda", "metodo_pago", "cuenta", "estatus_sat", "estado", "fuente", "verdad", "bloqueos", "hallazgos", "segunda_revision", "aviso"):
            respuesta = cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params={"orden": clave, "direccion": "asc", "limite": 2})
            revisar(respuesta.status_code == 200, f"la bandeja acepta ordenar por {clave}")
        for clave in ("estado_auditoria", "nombre_emisor", "nombre_receptor", "rfc_receptor", "uuid_cfdi", "iva_trasladado", "fuente_estado", "verdad_veredicto", "bloqueos_abiertos", "tipo_cfdi"):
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
            ({"lado": "lateral"}, "lado"),
            ({"segunda_revision": "quizas"}, "segunda revisión"),
            ({"verdad": "inventada"}, "Fuente de verdad"),
            ({"huso": "No/Existe"}, "huso horario"),
            ({"col_estado": "x\x00y"}, "NUL en filtro de columna"),
            ({"texto": "x\x00y"}, "NUL en texto"),
        ):
            revisar(cliente.get("/api/v1/facturas", headers=cabecera(token_admin), params=params).status_code == 422, f"la bandeja rechaza {nombre} inválido")

        print("Aislamiento y permisos de la lista plana de Monitoreo")
        beta = leer(token_beta)
        revisar(
            beta["total"] == 0 and beta["totales"]["facturas"] == 0
            and beta["totales"]["grupos"]["recibidas"]["facturas"] == 0
            and beta["totales"]["facturas_mxn"] == 0,
            "otra empresa no ve facturas ni totales ajenos",
        )
        mon_base = leer_monitoreo(token_auditor)
        revisar(mon_base["total"] == 8 and mon_base["totales"]["cfdi"] == 8, "la lista plana de Monitoreo ve las 8 facturas procesadas")
        revisar(
            mon_base["totales"]["grupos"] == base["totales"]["grupos"]
            and mon_base["totales"]["por_estatus_sat"] == base["totales"]["por_estatus_sat"]
            and "importe_mxn" not in mon_base["totales"],
            "la lista plana usa los mismos grupos, categorías y estatus SAT que la bandeja",
        )
        revisar(
            mon_base["totales"]["facturas_otra_moneda"] == 1
            and mon_base["totales"]["por_moneda"] == {"MXN": 7, "USD": 1},
            "la lista plana cuenta aparte la moneda extranjera",
        )
        mon_emitidas = leer_monitoreo(token_auditor, {"col_lado": "Emitida", "limite": 500})
        revisar(
            all(f.get("lado") in ("emitidas", "recibidas", "sin_lado") and f.get("lado_etiqueta") for f in mon_base["cfdi"])
            and sum(mon_base["totales"]["grupos"][g]["facturas"] for g in ("emitidas", "recibidas", "sin_lado")) == mon_base["total"]
            and mon_emitidas["total"] == 1
            and mon_emitidas["cfdi"][0]["uuid_cfdi"] == UUID_03
            and mon_emitidas["cfdi"][0]["lado_etiqueta"] == "Emitida",
            "la hoja CFDI de Monitoreo muestra y filtra Lado y sus bloques suman todas las facturas filtradas",
        )
        mon_usd = leer_monitoreo(token_auditor, {"moneda": "USD"})
        revisar(
            mon_usd["total"] == 1 and mon_usd["cfdi"][0]["uuid_cfdi"] == UUID_USD
            and mon_usd["totales"]["grupos"]["recibidas"]["categorias"]["ingresos"]["importe_mxn"] == "0.00"
            and mon_usd["totales"]["facturas_mxn"] == 0,
            "la lista plana filtra por moneda sin sumar USD como MXN",
        )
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
        mon_cancelada = leer_monitoreo(token_auditor, {"col_estatus_sat": "Cancelada"})
        revisar(
            mon_cancelada["total"] == 1 and mon_cancelada["cfdi"][0]["uuid_cfdi"] == UUID_02
            and mon_cancelada["cfdi"][0]["estatus_sat_visible"] == "cancelada",
            "la lista plana muestra y filtra la cancelada con el mismo estatus SAT que la bandeja",
        )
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
        revisar(cliente.get("/api/v1/paneles/monitoreo/cfdi", headers=cabecera(token_admin), params={"huso": "No/Existe"}).status_code == 422, "la lista plana rechaza un huso horario inválido")

        print("Monitoreo: etapa_paso coincide con los nueve conteos y sus alertas/errores")
        metricas = cliente.get("/api/v1/paneles/monitoreo", headers=cabecera(token_auditor)).json()
        for metrica in metricas["etapas"]:
            paso = leer_monitoreo(token_auditor, {"etapa_paso": metrica["etapa"], "limite": 500})
            esperado = metrica["terminadas"] + metrica["en_proceso"]
            revisar(
                paso["total"] == esperado
                and paso["totales"]["con_alerta"] == metrica["con_alerta"]
                and paso["totales"]["con_error"] == metrica["con_error"]
                and all(f["etapa_paso"] == metrica["etapa"] for f in paso["cfdi"]),
                f"etapa_paso {metrica['etapa']}: {esperado} CFDI, {metrica['con_alerta']} alerta(s), {metrica['con_error']} error(es)",
            )

        print("Filtros por valores visibles: fecha local, atraso y total con coma")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            con.execute(
                "INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, creado_en) "
                "VALUES (%s, %s, 'dictamen', 'ok', 'Terminada', 'Prueba de fecha local México', '{}'::jsonb, %s)",
                (empresa_a, UUID_14, datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)),
            )
            con.execute(
                "INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, creado_en) "
                "VALUES (%s, %s, 'g2', 'alerta', 'Con alerta', 'Prueba de atraso 3 h', '{}'::jsonb, now() - interval '3 hours')",
                (empresa_a, UUID_09),
            )
            con.commit()
        fecha_local = leer_monitoreo(
            token_auditor,
            {"col_ultimo_evento": "20/12/2026", "huso": "America/Mexico_City", "limite": 500},
        )
        revisar(
            fecha_local["total"] >= 1 and any(f["uuid_cfdi"] == UUID_14 for f in fecha_local["cfdi"]),
            "un evento del 20/12 20:00 en México se encuentra filtrando 20/12/2026 con su huso",
        )
        revisar(
            leer_monitoreo(
                token_auditor,
                {"col_ultimo_evento": "21/12/2026", "huso": "America/Mexico_City", "limite": 500},
            )["total"] == 0,
            "ese mismo evento no aparece como 21/12/2026 al filtrar en hora local de México",
        )
        atraso = leer_monitoreo(token_auditor, {"col_atraso": "3", "limite": 500})
        revisar(
            any(f["uuid_cfdi"] == UUID_09 for f in atraso["cfdi"])
            and any(f["atrasada"] for f in atraso["cfdi"] if f["uuid_cfdi"] == UUID_09),
            "el filtro de Atraso «3» encuentra un CFDI atrasado 3 h",
        )
        con_coma = leer_monitoreo(token_auditor, {"col_total": "1,160", "limite": 500})
        sin_coma = leer_monitoreo(token_auditor, {"col_total": "1160", "limite": 500})
        revisar(
            con_coma["total"] == sin_coma["total"] and con_coma["total"] >= 1,
            "el filtro de Total en Monitoreo reconoce 1,160 igual que 1160",
        )

        print("Observaciones H4-F1 v2: error en G3, sin lado, segunda revisión y fecha local SAT")
        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            con.execute(
                "INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, creado_en) "
                "VALUES (%s, %s, 'g3', 'error', 'Error', 'Prueba de error en G3 sin dictamen', '{}'::jsonb, now() + interval '1 minute')",
                (empresa_a, UUID_04),
            )
            con.commit()
        metricas = cliente.get("/api/v1/paneles/monitoreo", headers=cabecera(token_auditor)).json()
        revisar(
            metricas["resumen"]["con_error"] >= 1
            and any(e["etapa"] == "g3" and e["con_error"] >= 1 for e in metricas["etapas"])
            and next(e for e in metricas["etapas"] if e["etapa"] == "g3")["en_proceso"] >= 1,
            "una factura con error en G3 y sin dictamen cuenta en el pie de Monitoreo y no lo deja en cero",
        )

        with psycopg.connect(DSN) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            con.execute(
                "UPDATE facturas SET rfc_emisor = 'OTRO010101AB1', rfc_receptor = 'OTRO010101AB2' "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_a, UUID_04),
            )
            con.execute(
                "INSERT INTO sat_estatus_cfdi "
                "(tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado, estado_anterior, codigo, mensaje, consultado_por, consultado_en) "
                "SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, 'vigente', estatus_sat, 'PRUEBA', 'Consulta local 20/12 20:00 México', NULL, "
                "TIMESTAMPTZ '2026-12-21 02:00:00+00' FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                (empresa_a, UUID_04),
            )
            con.commit()
        sin_lado = leer(token_admin, {"lado": "sin_lado", "limite": 100})
        revisar(
            sin_lado["total"] == 1 and sin_lado["facturas"][0]["uuid_cfdi"] == UUID_04
            and sin_lado["facturas"][0]["lado_etiqueta"] == "Sin lado"
            and sin_lado["totales"]["grupos"]["sin_lado"]["facturas"] == 1
            and sum(g["facturas"] for g in sin_lado["totales"]["grupos"].values()) == sin_lado["total"]
            and leer(token_admin, {"col_lado": "Sin lado", "limite": 100})["total"] == 1,
            "una factura sin lado se muestra en Sin lado, se filtra y entra en la suma de bloques",
        )
        consulta_local = leer(
            token_admin,
            {"col_estatus_sat": "20/12/2026", "huso": "America/Mexico_City", "limite": 100},
        )
        consulta_utc = leer(
            token_admin,
            {"col_estatus_sat": "21/12/2026", "huso": "America/Mexico_City", "limite": 100},
        )
        mon_consulta_local = leer_monitoreo(
            token_auditor,
            {"col_estatus_sat": "20/12/2026", "huso": "America/Mexico_City", "limite": 500},
        )
        revisar(
            consulta_local["total"] == 1
            and consulta_local["facturas"][0]["uuid_cfdi"] == UUID_04
            and consulta_utc["total"] == 0
            and mon_consulta_local["total"] == 1
            and mon_consulta_local["cfdi"][0]["uuid_cfdi"] == UUID_04,
            "la consulta SAT del 20/12 20:00 en México se filtra como 20/12/2026 en Facturas y Monitoreo, no como 21/12",
        )

        print("P-1: filtro de columna Segunda revisión exacto con cuatro estados y sus motivos")
        import json as _json
        from psycopg.rows import dict_row as _dict_row
        import segunda_revision

        with psycopg.connect(DSN, row_factory=_dict_row) as con:
            ids_control = {
                uuid_cfdi: str(con.execute(
                    "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
                    (empresa_a, uuid_cfdi),
                ).fetchone()["id"])
                for uuid_cfdi in (UUID_04, UUID_09, UUID_USD, UUID_14)
            }
            for fid in ids_control.values():
                for tabla in (
                    "flujo_segunda_revision", "flujo_segunda_revision_auditoria",
                    "flujo_regresos_revision", "flujo_ajustes_manuales",
                ):
                    con.execute(f"DELETE FROM {tabla} WHERE tenant_id = %s AND factura_id = %s", (empresa_a, fid))
                con.execute(
                    "DELETE FROM hallazgos WHERE tenant_id = %s AND auditoria_id IN "
                    "(SELECT id FROM auditorias WHERE tenant_id = %s AND factura_id = %s)",
                    (empresa_a, empresa_a, fid),
                )
                con.execute(
                    "DELETE FROM auditorias WHERE tenant_id = %s AND factura_id = %s", (empresa_a, fid)
                )
            for uuid_cfdi in (UUID_04, UUID_09, UUID_14):
                fid = ids_control[uuid_cfdi]
                total = con.execute(
                    "SELECT total FROM facturas WHERE tenant_id = %s AND id = %s", (empresa_a, fid)
                ).fetchone()["total"]
                con.execute(
                    "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total, ejecutada_en) "
                    "VALUES (%s, %s, 'LISTO', '401-001 Ventas', %s, now())",
                    (empresa_a, fid, total),
                )
            # UUID_USD queda SIN_AUDITORIA (No · «Sin auditoría o sin terminar»).
            con.execute(
                "INSERT INTO flujo_regresos_revision "
                "(tenant_id, factura_id, factura_uuid, origen, estado_anterior, bloqueos_detalle, estado) "
                "VALUES (%s, %s, %s, 'automatico', 'LISTO', %s::jsonb, 'vigente')",
                (
                    empresa_a, ids_control[UUID_14], UUID_14,
                    _json.dumps([{"gate": "G6", "codigo": "REGRESO_PRUEBA", "mensaje": "Regreso sintético P-1"}]),
                ),
            )
            con.commit()

        # Con 0 revisadas: hay Pendiente/No con motivos que contienen «si» y Excluida;
        # «Sí» debe devolver exactamente 0, no coincidencias por texto.
        sin_revisadas = leer(token_admin, {"limite": 100})
        por_uuid = {f["uuid_cfdi"]: f for f in sin_revisadas["facturas"]}
        revisar(
            por_uuid[UUID_09]["segunda_revision_estado"] == "pendiente"
            and por_uuid[UUID_09]["segunda_revision_motivo"] == "Falta la nueva auditoría del sistema"
            and por_uuid[UUID_USD]["segunda_revision_estado"] == "no"
            and por_uuid[UUID_USD]["segunda_revision_motivo"] == "Sin auditoría o sin terminar"
            and por_uuid[UUID_14]["segunda_revision_estado"] == "no"
            and por_uuid[UUID_14]["segunda_revision_motivo"] == "Está en revisión por un bloqueo posterior"
            and any(f["segunda_revision_estado"] == "excluida" for f in sin_revisadas["facturas"]),
            "los datos de prueba incluyen los motivos con «si» y una Excluida además de Pendiente y No",
        )
        for codigo, etiqueta in (("si", "Sí"), ("no", "No"), ("pendiente", "Pendiente"), ("excluida", "Excluida")):
            por_param = leer(token_admin, {"segunda_revision": codigo, "limite": 100})
            por_columna = leer(token_admin, {"col_segunda_revision": etiqueta, "limite": 100})
            revisar(
                por_columna["total"] == sin_revisadas["totales"]["por_segunda_revision"][codigo]
                and por_param["total"] == por_columna["total"]
                and sorted(f["uuid_cfdi"] for f in por_columna["facturas"])
                == sorted(f["uuid_cfdi"] for f in por_param["facturas"])
                and all(f["segunda_revision_estado"] == codigo for f in por_columna["facturas"]),
                f"con 0 revisadas, el filtro de columna «{etiqueta}» devuelve exactamente lo mismo que el parámetro",
            )
        revisar(
            sin_revisadas["totales"]["por_segunda_revision"]["si"] == 0
            and leer(token_admin, {"col_segunda_revision": "Sí", "limite": 100})["total"] == 0
            and leer(token_admin, {"segunda_revision": "si", "limite": 100})["total"] == 0,
            "con 0 facturas revisadas, «Sí» devuelve 0 por parámetro y por columna",
        )

        # Ahora una revisión real: auditoría del sistema y confirmación de otra persona.
        with psycopg.connect(DSN, row_factory=_dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (empresa_a,))
            factura = dict(con.execute(
                "SELECT * FROM facturas WHERE tenant_id = %s AND id = %s",
                (empresa_a, ids_control[UUID_04]),
            ).fetchone())
            auto = paneles.auditoria_automatica(con, empresa_a, factura["id"])
            ajustes = paneles.ajustes_vigentes(con, empresa_a, factura["id"])
            huella = segunda_revision.huella_efectiva(
                con, empresa_a, factura, automatico=auto, ajustes=ajustes
            )
            huella_fact = segunda_revision.huella_factura(factura)
            usuario = con.execute(
                "SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s AND email = %s",
                (empresa_a, "admin.h4f2@prueba.mx"),
            ).fetchone()
            sistema_id = con.execute(
                "INSERT INTO flujo_segunda_revision_auditoria "
                "(tenant_id, factura_id, factura_uuid, auditoria_id, version_reglas, resultado, resultado_efectivo, "
                " hallazgos, bloqueos, huella_resultado, huella_factura, estado) "
                "VALUES (%s, %s, %s, %s, %s, 'LISTO', 'LISTO', '[]'::jsonb, '[]'::jsonb, %s, %s, 'vigente') RETURNING id",
                (
                    empresa_a, factura["id"], UUID_04, str(auto["auditoria_id"]),
                    segunda_revision.VERSION_REGLAS, huella, huella_fact,
                ),
            ).fetchone()["id"]
            con.execute(
                "INSERT INTO flujo_segunda_revision "
                "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, otorgado_por_email, otorgado_por_nombre, "
                " motivo, huella_resultado, huella_factura, auditoria_sistema_id, sistema_version_reglas, "
                " sistema_ejecutada_en, sistema_resultado, estado) "
                "VALUES (%s, %s, %s, 'usuario', %s, %s, %s, 'P-1 revisión sintética', %s, %s, %s, %s, now(), 'LISTO', 'vigente')",
                (
                    empresa_a, factura["id"], UUID_04, str(usuario["id"]), usuario["email"], usuario["nombre"],
                    huella, huella_fact, str(sistema_id), segunda_revision.VERSION_REGLAS,
                ),
            )
            con.commit()
        con_revisada = leer(token_admin, {"limite": 100})
        por_uuid = {f["uuid_cfdi"]: f for f in con_revisada["facturas"]}
        revisar(
            por_uuid[UUID_04]["segunda_revision_estado"] == "si"
            and con_revisada["totales"]["por_segunda_revision"] == {
                "si": 1,
                "no": con_revisada["totales"]["por_segunda_revision"]["no"],
                "pendiente": con_revisada["totales"]["por_segunda_revision"]["pendiente"],
                "excluida": con_revisada["totales"]["por_segunda_revision"]["excluida"],
            }
            and con_revisada["totales"]["por_segunda_revision"]["no"] >= 2
            and con_revisada["totales"]["por_segunda_revision"]["pendiente"] >= 1
            and con_revisada["totales"]["por_segunda_revision"]["excluida"] >= 1,
            "con una revisión real, los cuatro estados están presentes (Sí, No, Pendiente y Excluida)",
        )
        for codigo, etiqueta in (("si", "Sí"), ("no", "No"), ("pendiente", "Pendiente"), ("excluida", "Excluida")):
            por_param = leer(token_admin, {"segunda_revision": codigo, "limite": 100})
            por_columna = leer(token_admin, {"col_segunda_revision": etiqueta, "limite": 100})
            revisar(
                por_columna["total"] == con_revisada["totales"]["por_segunda_revision"][codigo]
                and por_param["total"] == por_columna["total"]
                and sorted(f["uuid_cfdi"] for f in por_columna["facturas"])
                == sorted(f["uuid_cfdi"] for f in por_param["facturas"])
                and all(f["segunda_revision_estado"] == codigo for f in por_columna["facturas"]),
                f"con los cuatro estados, el filtro de columna «{etiqueta}» coincide con su parámetro",
            )
        revisar(
            leer(token_admin, {"col_segunda_revision": "Sí", "limite": 100})["total"] == 1
            and leer(token_admin, {"col_segunda_revision": "Sí", "limite": 100})["facturas"][0]["uuid_cfdi"] == UUID_04,
            "el filtro de columna «Sí» devuelve sólo la factura realmente revisada",
        )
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
