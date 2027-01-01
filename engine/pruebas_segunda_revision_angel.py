"""Pruebas de la segunda revisión según las decisiones de Angel (25-dic-2026).

Cubre:
- segundo LISTO en dos pasos: auditoría del sistema y persona distinta;
- calendario de cierre (5 días hábiles, configurable, historial, zona México);
- pausa, llegada tardía, cambio de versión y bloqueo nuevo;
- exclusiones (canceladas y traslado), monedas extranjeras, total cero/SAT;
- emisión sin orden de compra; cierre con faltantes y con excluidas.

    python engine/pruebas_segunda_revision_angel.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone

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
    print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para estas pruebas.")
    raise SystemExit(2)

PAC_DIR = pathlib.Path(tempfile.mkdtemp(prefix="angel_pac_"))
os.environ["DATABASE_URL"] = DSN
os.environ.setdefault("AUDITORIA_SERVICIO", "auditoria")
os.environ["AUDITORIA_PAC_MODO"] = "simulado"
os.environ["AUDITORIA_PAC_SIMULADO_DIR"] = str(PAC_DIR)

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api_cli  # noqa: E402
import calendario_cierre  # noqa: E402
import cierre_mes  # noqa: E402
import paneles  # noqa: E402
import paneles_control  # noqa: E402
import segunda_revision  # noqa: E402
import worker  # noqa: E402
from api import aplicacion  # noqa: E402

RFC_A = "ANG260220AA1"
RFC_B = "ANG260220BB2"
RFC_C = "ANG260220CC3"
RFC_TEST = (RFC_A, RFC_B, RFC_C)
PWD = "Clave-Segunda-Angel-2026"
cliente = TestClient(aplicacion)


def cabecera(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def aplicar_migraciones() -> None:
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": DSN},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron aplicar las migraciones: {resultado.stderr or resultado.stdout}")


def limpiar() -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM tenants WHERE rfc = ANY(%s)", (list(RFC_TEST),))
        con.execute("DELETE FROM flujo_pasadas_panel WHERE clave LIKE 'reauditoria_listos_%'")
        con.execute("DELETE FROM flujo_worker_latido WHERE servicio = 'auditoria'")


def login(empresa: str, email: str) -> str:
    respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["token"]


def crear_empresa(rfc: str, nombre: str) -> tuple[str, dict[str, str]]:
    tenant = str(api_cli.crear_empresa(nombre, rfc))
    api_cli.crear_usuario(rfc, f"admin.{rfc.lower()}@prueba.mx", "Admin Angel", "administrador", PWD)
    api_cli.crear_usuario(rfc, f"fiscal.{rfc.lower()}@prueba.mx", "Fiscal Angel", "fiscalista", PWD)
    api_cli.crear_usuario(rfc, f"auditor.{rfc.lower()}@prueba.mx", "Auditor Angel", "auditor", PWD)
    return tenant, {
        "admin": login(rfc, f"admin.{rfc.lower()}@prueba.mx"),
        "fiscal": login(rfc, f"fiscal.{rfc.lower()}@prueba.mx"),
        "auditor": login(rfc, f"auditor.{rfc.lower()}@prueba.mx"),
    }


def subir_xml(token: str, uuid_cfdi: str, nombre_archivo: str = "01_pue_correcta.xml", folio: str = "9001",
              reemplazos: dict[str, str] | None = None) -> str:
    texto = (FIX / nombre_archivo).read_text(encoding="utf-8")
    original = {
        "01_pue_correcta.xml": "11111111-1111-1111-1111-111111111111",
        "02_iva_tasa_invalida.xml": "22222222-2222-2222-2222-222222222222",
        "13_sin_conceptos.xml": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    }[nombre_archivo]
    texto = texto.replace(original, uuid_cfdi)
    texto = texto.replace('Folio="1001"', f'Folio="{folio}"').replace('Folio="1002"', f'Folio="{folio}"')
    for viejo, nuevo in (reemplazos or {}).items():
        texto = texto.replace(viejo, nuevo)
    respuesta = cliente.post(
        "/api/v1/archivos", headers=cabecera(token),
        files={"archivo": (f"{uuid_cfdi}.xml", texto.encode("utf-8"), "application/xml")},
    )
    assert respuesta.status_code == 202, respuesta.text
    return respuesta.json()["trabajo"]["id"]


def procesar_empresa(tenant_id: str, veces: int = 1) -> list[dict]:
    salidas = []
    for _ in range(veces):
        salida = worker.procesar_siguiente(tenant_id=tenant_id)
        if salida is None:
            break
        salidas.append(salida)
    return salidas


def agregar_oc(tenant_id: str, uuid_cfdi: str, monto: str = "1160.00") -> None:
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("DELETE FROM cotizaciones WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)", (tenant_id, uuid_cfdi))
        con.execute(
            "INSERT INTO cotizaciones (tenant_id, uuid_factura, folio, rfc_proveedor, monto, aprobada) "
            "VALUES (%s, %s, 'OC-ANG', %s, %s, true)",
            (tenant_id, uuid_cfdi, "NDI150203K21", monto),
        )


def fila_factura(tenant_id: str, uuid_cfdi: str) -> dict:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        return dict(con.execute("SELECT * FROM facturas WHERE lower(uuid_cfdi) = lower(%s)", (uuid_cfdi,)).fetchone())


def ultima_auditoria(tenant_id: str, uuid_cfdi: str) -> dict | None:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            "SELECT a.* FROM auditorias a JOIN facturas f ON f.id = a.factura_id "
            "WHERE a.tenant_id = %s AND lower(f.uuid_cfdi) = lower(%s) "
            "ORDER BY a.ejecutada_en DESC, a.id DESC LIMIT 1",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        if not fila:
            return None
        hallazgos = con.execute(
            "SELECT codigo, gravedad, mensaje FROM hallazgos WHERE auditoria_id = %s ORDER BY id",
            (fila["id"],),
        ).fetchall()
        return {**dict(fila), "hallazgos": [dict(h) for h in hallazgos]}


def revisar_cierre(tenant_id: str) -> dict | cierre_mes.ConflictoCierre:
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        try:
            return cierre_mes.revisar_segunda_revision(con, tenant_id, 2026, 11)
        except cierre_mes.ConflictoCierre as error:
            return error


def sistema_audit(token: str, uuid_cfdi: str, motivo: str = "") -> dict:
    respuesta = cliente.post(
        f"/api/v1/paneles/control/facturas/{uuid_cfdi}/segunda-revision/sistema",
        headers=cabecera(token), json={"motivo": motivo},
    )
    assert respuesta.status_code in (200, 201), respuesta.text
    return respuesta.json()


def confirmar(token: str, uuid_cfdi: str, motivo: str = "") -> int:
    respuesta = cliente.post(
        f"/api/v1/paneles/control/facturas/{uuid_cfdi}/segunda-revision",
        headers=cabecera(token), json={"motivo": motivo},
    )
    return respuesta.status_code, respuesta


def progreso(token: str, solo_faltan: bool = False) -> dict:
    consulta = "?anio=2026&mes=11" + ("&solo_faltan=true" if solo_faltan else "")
    respuesta = cliente.get(f"/api/v1/paneles/control/segunda-revision{consulta}", headers=cabecera(token))
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def marcar_segunda_valida(tenant_id: str, uuid_cfdi: str, confirmador_email: str) -> None:
    """Para facturas insertadas directo en BD: guarda sistema + confirmación válidos."""
    with psycopg.connect(DSN, row_factory=dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        factura = dict(con.execute("SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
                                   (tenant_id, uuid_cfdi)).fetchone())
        usuario = con.execute("SELECT id, email, nombre FROM usuarios WHERE tenant_id = %s AND email = %s",
                              (tenant_id, confirmador_email)).fetchone()
        auto = paneles.auditoria_automatica(con, tenant_id, factura["id"])
        ajustes = paneles.ajustes_vigentes(con, tenant_id, factura["id"])
        regreso = paneles.regreso_vigente(con, tenant_id, factura["id"])
        huella = segunda_revision.huella_efectiva(con, tenant_id, factura, automatico=auto, ajustes=ajustes, regreso=regreso)
        huella_fact = segunda_revision.huella_factura(factura)
        sistema_id = con.execute(
            "INSERT INTO flujo_segunda_revision_auditoria "
            "(tenant_id, factura_id, factura_uuid, auditoria_id, version_reglas, resultado, resultado_efectivo, "
            " hallazgos, bloqueos, huella_resultado, huella_factura, estado) "
            "VALUES (%s, %s, %s, %s, %s, 'LISTO', 'LISTO', '[]'::jsonb, '[]'::jsonb, %s, %s, 'vigente') RETURNING id",
            (tenant_id, str(factura["id"]), factura["uuid_cfdi"], str(auto["auditoria_id"]),
             segunda_revision.VERSION_REGLAS, huella, huella_fact),
        ).fetchone()["id"]
        con.execute(
            "INSERT INTO flujo_segunda_revision "
            "(tenant_id, factura_id, factura_uuid, origen, otorgado_por, otorgado_por_email, otorgado_por_nombre, "
            " motivo, huella_resultado, huella_factura, auditoria_sistema_id, sistema_version_reglas, "
            " sistema_ejecutada_en, sistema_resultado, estado) "
            "VALUES (%s, %s, %s, 'usuario', %s, %s, %s, 'segunda revisión de prueba', %s, %s, %s, %s, now(), 'LISTO', 'vigente')",
            (tenant_id, str(factura["id"]), factura["uuid_cfdi"], str(usuario["id"]), usuario["email"],
             usuario["nombre"], huella, huella_fact, str(sistema_id), segunda_revision.VERSION_REGLAS),
        )
        con.commit()


def clonar_factura(tenant_id: str, origen_uuid: str, nuevo_uuid: str, cambios: dict[str, str]) -> str:
    with psycopg.connect(DSN, autocommit=True) as con:
        columnas = [
            f[0] for f in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'facturas' "
                "AND column_name NOT IN ('id', 'creado_en') ORDER BY ordinal_position"
            ).fetchall()
        ]
        seleccion = ", ".join("%s" if c in cambios else c for c in columnas)
        valores = [cambios[c] for c in columnas if c in cambios]
        con.execute(
            f"INSERT INTO facturas ({', '.join(columnas)}) "
            f"SELECT {seleccion} FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s",
            (*valores, str(tenant_id), origen_uuid),
        )
        nuevo_id = con.execute(
            "SELECT id FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (str(tenant_id), nuevo_uuid)
        ).fetchone()[0]
        con.execute(
            "INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total, ejecutada_en) "
            "SELECT tenant_id, id, 'LISTO', '610.01', total, now() FROM facturas WHERE id = %s",
            (nuevo_id,),
        )
    return str(nuevo_id)


def main() -> int:
    aplicar_migraciones()
    limpiar()
    tenant_a, tok_a = crear_empresa(RFC_A, "Ángel Segunda Revisión A")
    tenant_b, tok_b = crear_empresa(RFC_B, "Ángel Segunda Revisión B")
    tenant_c, tok_c = crear_empresa(RFC_C, "Ángel Emisora C")

    try:
        print("Calendario de cierre: 5 días hábiles, configurable, historial y zona México")
        revisar(
            calendario_cierre.restar_dias_habiles(date(2026, 11, 30), 5) == date(2026, 11, 23)
            and calendario_cierre.restar_dias_habiles(date(2026, 11, 27), 5) == date(2026, 11, 20),
            "restar 5 días hábiles cruza fin de semana correctamente",
        )
        revisar(
            calendario_cierre.hoy_mexico(datetime(2026, 11, 24, 5, 30, tzinfo=timezone.utc)) == date(2026, 11, 23)
            and calendario_cierre.hoy_mexico(datetime(2026, 11, 24, 6, 0, tzinfo=timezone.utc)) == date(2026, 11, 24),
            "el día se calcula en la zona horaria de México (UTC-6)",
        )
        r_cal = cliente.get("/api/v1/paneles/control/calendario-cierre?anio=2026&mes=11", headers=cabecera(tok_a["fiscal"]))
        cal = r_cal.json()
        revisar(
            r_cal.status_code == 200 and cal["fecha_prevista"] == "2026-11-30"
            and cal["inicio_segunda_revision"] == "2026-11-23" and cal["dias_habiles"] == 5
            and cal["origen_fecha"] == "por_omision",
            "por omisión el cierre es el último día del mes y la segunda revisión inicia 5 días hábiles antes",
        )
        r_camb = cliente.put(
            "/api/v1/paneles/control/calendario-cierre/2026/11", headers=cabecera(tok_a["admin"]),
            json={"fecha_prevista": "2026-11-27", "dias_habiles": 7, "motivo": "mover cierre por capacidad"},
        )
        camb = r_camb.json()
        revisar(
            r_camb.status_code == 200 and camb["fecha_prevista"] == "2026-11-27"
            and camb["dias_habiles"] == 7 and camb["inicio_segunda_revision"] == "2026-11-18"
            and len(camb["historial"]) >= 2
            and all(h["usuario_id"] for h in camb["historial"]),
            "cambiar fecha y días recalcula el inicio y guarda historial con quién, anterior y nuevo",
        )
        cal_b = cliente.get("/api/v1/paneles/control/calendario-cierre?anio=2026&mes=11", headers=cabecera(tok_b["auditor"])).json()
        revisar(cal_b["dias_habiles"] == 5 and cal_b["fecha_prevista"] == "2026-11-30", "los días hábiles son configurables por empresa sin afectar a otra")
        r_no_admin = cliente.put(
            "/api/v1/paneles/control/calendario-cierre/2026/11", headers=cabecera(tok_a["auditor"]),
            json={"fecha_prevista": "2026-11-20", "motivo": "intento sin permiso"},
        )
        revisar(r_no_admin.status_code == 403, "un rol de lectura no cambia el calendario")

        print("Segunda revisión en dos pasos: sistema y persona distinta")
        u = {i: f"a100000{i}-0000-4000-8000-00000000000{i}" for i in range(1, 8)}
        for i in (1, 2, 4, 5, 6):
            agregar_oc(tenant_a, u[i], "1160.00")
            subir_xml(tok_a["admin"], u[i], "01_pue_correcta.xml", f"91{i}")
        subir_xml(tok_a["admin"], u[3], "02_iva_tasa_invalida.xml", "913")
        procesar_empresa(tenant_a, 6)
        rev1 = cliente.get(f"/api/v1/paneles/control/facturas/{u[1]}", headers=cabecera(tok_a["auditor"])).json()
        revisar(rev1["resultado_efectivo"]["estado"] == "LISTO", "las facturas de prueba parten LISTO (u1)")

        prog0 = progreso(tok_a["auditor"])
        f1 = next(f for f in prog0["facturas"] if f["uuid_cfdi"] == u[1])
        revisar(f1["motivo"] == "sin_auditoria_sistema" and not f1["auditoria_sistema"], "sin auditoría del sistema la factura no está lista para confirmar")

        cod_sin, resp_sin = confirmar(tok_a["fiscal"], u[1], "intento antes del sistema")
        revisar(cod_sin == 409 and "sistema" in resp_sin.json().get("detail", "").lower(), "solo persona no basta: confirmar sin auditoría del sistema da 409")

        s1 = sistema_audit(tok_a["fiscal"], u[1], "reauditoría para segunda revisión")
        audit1 = s1.get("auditoria_sistema") or {}
        revisar(
            audit1.get("estado") == "vigente" and audit1.get("version_reglas") == segunda_revision.VERSION_REGLAS
            and audit1.get("ejecutada_en") and isinstance(audit1.get("hallazgos"), list),
            "el sistema guarda por separado fecha, versión de reglas y hallazgos de la nueva auditoría",
        )
        xml_antes = json.dumps({k: fila_factura(tenant_a, u[1])[k] for k in ("subtotal", "total", "iva_trasladado", "xml_hash")}, default=str, sort_keys=True)
        cod1, resp1 = confirmar(tok_a["fiscal"], u[1], "confirmo la segunda revisión")
        seg1 = resp1.json().get("segunda_revision") or {}
        xml_despues = json.dumps({k: fila_factura(tenant_a, u[1])[k] for k in ("subtotal", "total", "iva_trasladado", "xml_hash")}, default=str, sort_keys=True)
        revisar(
            cod1 == 201 and seg1.get("origen") == "usuario"
            and seg1.get("otorgado_por", {}).get("email") == f"fiscal.{RFC_A.lower()}@prueba.mx"
            and seg1.get("auditoria_sistema_id") == audit1.get("id")
            and seg1.get("sistema_version_reglas") == segunda_revision.VERSION_REGLAS,
            "persona distinta autorizada confirma y queda ligada a la auditoría del sistema",
        )
        revisar(xml_antes == xml_despues, "la segunda revisión en dos pasos no toca XML ni importes")

        with psycopg.connect(DSN) as con:
            n_antes = con.execute(
                "SELECT count(*) FROM flujo_segunda_revision_auditoria s JOIN facturas f ON f.id = s.factura_id "
                "WHERE s.tenant_id = %s AND f.uuid_cfdi = %s", (tenant_a, u[1]),
            ).fetchone()[0]
        s1_dup = sistema_audit(tok_a["fiscal"], u[1])
        with psycopg.connect(DSN) as con:
            n_despues = con.execute(
                "SELECT count(*) FROM flujo_segunda_revision_auditoria s JOIN facturas f ON f.id = s.factura_id "
                "WHERE s.tenant_id = %s AND f.uuid_cfdi = %s", (tenant_a, u[1]),
            ).fetchone()[0]
        revisar(s1_dup.get("omitida") is True and n_antes == n_despues == 1, "repetir el ciclo o la solicitud no duplica la auditoría del sistema")

        # u2: solo sistema no cierra.
        sistema_audit(tok_a["fiscal"], u[2])
        prog_u2 = progreso(tok_a["auditor"])
        f2 = next(f for f in prog_u2["facturas"] if f["uuid_cfdi"] == u[2])
        revisar(f2["motivo"] == "sin_confirmacion" and f2["lista_para_confirmar"] is True and f2["auditoria_sistema"], "solo sistema deja la factura pendiente de confirmación")
        resultado_cierre = revisar_cierre(tenant_a)
        revisar(
            isinstance(resultado_cierre, cierre_mes.ConflictoCierre)
            and any(f["uuid_cfdi"] == u[2] and f["motivo"] == "sin_confirmacion" for f in resultado_cierre.detalles.get("faltantes", [])),
            "con solo la auditoría del sistema el cierre no pasa y reporta sin_confirmacion",
        )

        # u3: LISTO manual (primera persona) -> sistema -> la misma persona no puede confirmar.
        r_aj3 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u[3]}/ajustes", headers=cabecera(tok_a["fiscal"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "acepto la tasa inválida en primera revisión"},
        )
        revisar(r_aj3.status_code == 201, "la primera revisión acepta con motivo una factura en EXCEPCIÓN")
        sistema_audit(tok_a["admin"], u[3])
        cod_misma, resp_misma = confirmar(tok_a["fiscal"], u[3], "intento de la misma persona")
        revisar(cod_misma == 403 and "persona distinta" in resp_misma.json().get("detail", "").lower(), "la misma persona que dio el primer LISTO no puede confirmar, aunque llame directo a la API")
        cod_sin_motivo, _ = confirmar(tok_a["admin"], u[3], "")
        cod_motivo_copiado, _ = confirmar(tok_a["admin"], u[3], "acepto la tasa inválida en primera revisión")
        revisar(cod_sin_motivo == 400 and cod_motivo_copiado == 400, "la segunda persona debe escribir su propio motivo cuando hay una aceptación con motivo")
        cod3, resp3 = confirmar(tok_a["admin"], u[3], "segunda persona revisa y acepta la tasa con su propio motivo")
        revisar(cod3 == 201 and (resp3.json().get("segunda_revision") or {}).get("motivo") == "segunda persona revisa y acepta la tasa con su propio motivo", "una persona distinta confirma con su motivo escrito aparte")

        # u4: bloqueo nuevo en la auditoría del sistema -> EXCEPCION y no se confirma.
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE cotizaciones SET monto = 100.00 WHERE tenant_id = %s AND lower(uuid_factura) = lower(%s)", (tenant_a, u[4]))
        s4 = sistema_audit(tok_a["fiscal"], u[4])
        cod4, _ = confirmar(tok_a["fiscal"], u[4], "intento con bloqueo nuevo")
        det4 = cliente.get(f"/api/v1/paneles/control/facturas/{u[4]}", headers=cabecera(tok_a["auditor"])).json()
        revisar(
            (s4.get("auditoria_sistema") or {}).get("estado") == "bloqueada"
            and cod4 == 409 and det4["resultado_efectivo"]["estado"] == "EXCEPCION",
            "un bloqueo nuevo en la auditoría del sistema regresa la factura a EXCEPCIÓN y no se puede confirmar",
        )

        # u5: cambia la versión de la factura tras la auditoría -> se repiten ambas.
        sistema_audit(tok_a["fiscal"], u[5])
        audit_u5_1 = next(f for f in progreso(tok_a["auditor"])["facturas"] if f["uuid_cfdi"] == u[5])["auditoria_sistema"]["id"]
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET xml_hash = repeat('c', 64) WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)", (tenant_a, u[5]))
        cod_cambio, resp_cambio = confirmar(tok_a["fiscal"], u[5], "intento tras cambio de versión")
        revisar(cod_cambio == 409 and "cambió" in resp_cambio.json().get("detail", "").lower(), "si la factura cambia tras la auditoría del sistema, la confirmación anterior no sirve")
        sistema_audit(tok_a["fiscal"], u[5])
        audit_u5_2 = next(f for f in progreso(tok_a["auditor"])["facturas"] if f["uuid_cfdi"] == u[5])["auditoria_sistema"]["id"]
        cod_u5, _ = confirmar(tok_a["fiscal"], u[5], "confirmo la versión nueva")
        revisar(audit_u5_2 != audit_u5_1 and cod_u5 == 201, "tras el cambio se repiten la auditoría del sistema y la confirmación")

        # Pausa y llegada tardía (u6 ya LISTO, se pausa antes del ciclo; u7 llega después).
        r_pausa = cliente.put(
            "/api/v1/paneles/control/automatico", headers=cabecera(tok_a["admin"]),
            json={"pausado": True, "motivo": "pausa para prueba de segunda revisión"},
        )
        revisar(r_pausa.status_code == 200, "se pausa la empresa para probar que la segunda revisión espera")
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_a)
        f6 = next(f for f in progreso(tok_a["auditor"])["facturas"] if f["uuid_cfdi"] == u[6])
        revisar(f6["auditoria_sistema"] is None, "con la empresa en pausa no se inicia la auditoría del sistema")
        cliente.put(
            "/api/v1/paneles/control/automatico", headers=cabecera(tok_a["admin"]),
            json={"pausado": False, "motivo": "reanudar prueba de segunda revisión"},
        )
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_a)
        f6b = next(f for f in progreso(tok_a["auditor"])["facturas"] if f["uuid_cfdi"] == u[6])
        revisar(f6b["auditoria_sistema"] is not None, "al quitar la pausa el ciclo se pone al corriente")
        agregar_oc(tenant_a, u[7], "1160.00")
        subir_xml(tok_a["admin"], u[7], "01_pue_correcta.xml", "917")
        procesar_empresa(tenant_a, 1)
        paneles_control.ejecutar_ciclo_segunda_revision(DSN, tenant_id=tenant_a)
        f7 = next(f for f in progreso(tok_a["auditor"])["facturas"] if f["uuid_cfdi"] == u[7])
        cod7, _ = confirmar(tok_a["fiscal"], u[7], "factura llegada después del inicio")
        revisar(f7["lista_para_confirmar"] is True and cod7 == 201, "una factura que llega después del inicio pasa por las dos revisiones sin esperar al último día")

        print("Exclusiones, moneda extranjera y total cero/SAT")
        u_b1, u_b2, u_b3 = (
            "b2000001-0000-4000-8000-000000000001",
            "b2000002-0000-4000-8000-000000000002",
            "b2000003-0000-4000-8000-000000000003",
        )
        for uu, folio in ((u_b1, "921"), (u_b2, "922")):
            agregar_oc(tenant_b, uu, "1160.00")
            subir_xml(tok_b["admin"], uu, "01_pue_correcta.xml", folio)
        procesar_empresa(tenant_b, 2)
        with psycopg.connect(DSN, autocommit=True) as con:
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (tenant_b, u_b1))
            con.execute(
                "INSERT INTO sat_estatus_cfdi "
                "(tenant_id, factura_id, uuid_cfdi, rfc_emisor, rfc_receptor, total, estado, estado_anterior, codigo, mensaje) "
                "SELECT tenant_id, id, uuid_cfdi, rfc_emisor, rfc_receptor, total, 'cancelado', 'vigente', "
                "'SAT-PRUEBA', 'cancelación confirmada para la prueba' FROM facturas "
                "WHERE tenant_id = %s AND uuid_cfdi = %s",
                (tenant_b, u_b1),
            )
            con.execute("UPDATE facturas SET tipo = 'T' WHERE tenant_id = %s AND uuid_cfdi = %s", (tenant_b, u_b2))
        r_rev_b1 = cliente.post(
            f"/api/v1/paneles/control/facturas/{u_b1}/ajustes", headers=cabecera(tok_b["admin"]),
            json={"tipo": "resultado", "valor": "LISTO", "motivo": "revisada la cancelación para excluirla"},
        )
        revisar(r_rev_b1.status_code == 201, "la cancelación posterior al LISTO se revisa con motivo")
        clonar_factura(tenant_b, u_b2, u_b3, {"uuid_cfdi": u_b3, "moneda": "USD", "tipo": "I", "estatus_sat": "vigente"})
        prog_b = progreso(tok_b["auditor"])
        excl_b = {f["uuid_cfdi"]: f["motivo_exclusion"] for f in prog_b.get("excluidas", [])}
        revisar(
            excl_b.get(u_b1) == "cancelada" and excl_b.get(u_b2) == "traslado"
            and all(f["uuid_cfdi"] != u_b1 and f["uuid_cfdi"] != u_b2 for f in prog_b["facturas"])
            and any(f["uuid_cfdi"] == u_b3 for f in prog_b["facturas"]),
            "canceladas y traslados salen en la lista aparte de excluidas; una factura en USD sí sigue en la segunda revisión",
        )
        resultado_b = revisar_cierre(tenant_b)
        revisar(
            isinstance(resultado_b, cierre_mes.ConflictoCierre)
            and any(f["uuid_cfdi"] == u_b3 for f in resultado_b.detalles.get("faltantes", []))
            and len(resultado_b.detalles.get("excluidas", [])) == 2,
            "una factura en USD sin segundo LISTO no deja cerrar; las excluidas se informan aparte",
        )
        marcar_segunda_valida(tenant_b, u_b3, f"fiscal.{RFC_B.lower()}@prueba.mx")
        resultado_b_ok = revisar_cierre(tenant_b)
        revisar(
            isinstance(resultado_b_ok, dict) and resultado_b_ok["requeridas"] == 1
            and resultado_b_ok["con_segunda_revision"] == 1 and resultado_b_ok["numero_excluidas"] == 2
            and resultado_b_ok["numero_faltantes"] == 0,
            "con la factura en USD corroborada y las excluidas aparte, el cierre pasa",
        )
        revisar(
            segunda_revision.motivo_exclusion({"estatus_sat": "no_encontrada", "tipo": "I", "total": 0}, {}) is None
            and segunda_revision.motivo_exclusion({"estatus_sat": "vigente", "tipo": "I", "total": 0}, {}) is None,
            "no encontrada en SAT y total cero no se excluyen: necesitan su segunda revisión",
        )
        with psycopg.connect(DSN, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_a,))
            con.execute("UPDATE facturas SET estatus_sat = 'cancelada' WHERE tenant_id = %s AND uuid_cfdi = %s", (tenant_a, u[1]))
            factura = dict(con.execute("SELECT * FROM facturas WHERE tenant_id = %s AND uuid_cfdi = %s", (tenant_a, u[1])).fetchone())
            auto = paneles.auditoria_automatica(con, tenant_a, factura["id"])
            ajustes = paneles.ajustes_vigentes(con, tenant_a, factura["id"])
            reg = paneles.regreso_vigente(con, tenant_a, factura["id"])
            ef = paneles.resultado_efectivo(auto, ajustes, estatus_sat=factura["estatus_sat"], regreso=reg, version_factura=factura["xml_hash"])
        revisar(
            ef["estado"] == "EXCEPCION" and segunda_revision.motivo_exclusion(factura, ef) is None,
            "si se cancela después del segundo LISTO, primero regresa a revisión y todavía no se excluye",
        )

        print("Constancia viva y candado compartido contra cargas durante el cierre")
        ahora = datetime.now(timezone.utc)
        from datetime import timedelta
        constancia_vieja = {
            "generado_en": (ahora - timedelta(seconds=301)).isoformat(),
            "expira_en": (ahora + timedelta(seconds=30)).isoformat(),
            "resumen": {"faltantes": []},
        }
        codigo_vieja = None
        try:
            cierre_mes._constancia_fresca(constancia_vieja, ahora)
        except cierre_mes.ConflictoCierre as error:
            codigo_vieja = error.codigo
        constancia_vencida = {
            "generado_en": ahora.isoformat(),
            "expira_en": (ahora - timedelta(seconds=1)).isoformat(),
            "resumen": {"faltantes": []},
        }
        codigo_vencida = None
        try:
            cierre_mes._constancia_fresca(constancia_vencida, ahora)
        except cierre_mes.ConflictoCierre as error:
            codigo_vencida = error.codigo
        revisar(
            codigo_vieja == "segunda_revision_dato_vencido" and codigo_vencida == "segunda_revision_dato_vencido",
            "Contabilidad rechaza una constancia vieja o vencida de la segunda revisión",
        )
        clave = cierre_mes.clave_bloqueo_cierre(tenant_b, 2026, 11)
        codigo_bloqueo = None
        with psycopg.connect(DSN, autocommit=True) as con_cierre:
            con_cierre.execute("SELECT pg_advisory_lock(%s)", (clave,))
            try:
                with psycopg.connect(DSN) as con_carga:
                    con_carga.execute("SET lock_timeout = '200ms'")
                    try:
                        cierre_mes.bloquear_lectura_cierre(con_carga, tenant_b, [(2026, 11)])
                    except psycopg.errors.LockNotAvailable as error:
                        codigo_bloqueo = type(error).__name__
                    finally:
                        con_carga.rollback()
            finally:
                con_cierre.execute("SELECT pg_advisory_unlock(%s)", (clave,))
        revisar(codigo_bloqueo == "LockNotAvailable", "la carga de facturas espera el candado exclusivo del cierre y no cruza la foto a medias")

        print("Emitidas sin orden de compra sí llegan a LISTO y piden segunda revisión")
        u_c = "c3000001-0000-4000-8000-000000000001"
        reemplazos = {"NDI150203K21": RFC_C}
        subir_xml(tok_c["admin"], u_c, "01_pue_correcta.xml", "931", reemplazos=reemplazos)
        procesar_empresa(tenant_c, 1)
        aut_c = ultima_auditoria(tenant_c, u_c)
        prog_c = progreso(tok_c["auditor"])
        f_c = next((f for f in prog_c["facturas"] if f["uuid_cfdi"] == u_c), {})
        revisar(
            aut_c is not None and aut_c["estado"] == "LISTO"
            and not any(h["codigo"] == "CONC_SIN_OC" for h in aut_c["hallazgos"])
            and f_c.get("motivo") == "sin_auditoria_sistema",
            "una factura emitida a cliente no exige orden de compra, llega a LISTO y pide su segunda revisión",
        )

    finally:
        limpiar()

    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron:")
        for fallo in FALLOS:
            print(f" - {fallo}")
        return 1
    print("\nTodas las pruebas de la segunda revisión de Angel pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
