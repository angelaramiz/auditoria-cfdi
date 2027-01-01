"""Siembra y limpia la empresa de prueba para las pruebas E2E del escritorio.

Uso (lo llama la suite de Playwright; tambien se puede correr a mano):

    python escritorio/e2e/preparar.py preparar --rfc ZZA261218AB1 --fixture ruta.xml
    python escritorio/e2e/preparar.py alterar  --rfc ZZA261218AB1 --uuid <uuid>
    python escritorio/e2e/preparar.py restaurar --rfc ZZA261218AB1 --uuid <uuid>
    python escritorio/e2e/preparar.py limpiar  --rfc ZZA261218AB1

Trabaja sobre la misma base que la API (DATABASE_URL o POSTGRES_PASSWORD de
.env) y sobre la base de identidad compartida. Crea la empresa aislada con un
RFC unico por corrida y, para cada usuario E2E, una cuenta base con su MFA,
instala el servicio (rol Dev simulado), vincula la cuenta a la empresa con su
rol, siembra una e.firma de prueba y activa la operacion. Asi el escritorio
entra con el login nuevo de cuenta base (correo, contraseña y codigo TOTP).
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
from urllib.parse import urlsplit, urlunsplit

RAIZ_REPO = pathlib.Path(__file__).resolve().parents[2]
MOTOR = RAIZ_REPO / "engine"
FIXTURE_BASE = MOTOR / "fixtures_cfdi" / "01_pue_correcta.xml"
RFC_FIXTURE = "GHA180912Q34"
PASSWORD = "Prueba-E2E-2026!"
USUARIOS = (
    ("administrador", "admin@e2e.mx", "Admin E2E", "administrador"),
    ("capturista", "capturista@e2e.mx", "Capturista E2E", "capturista"),
    # Sin MFA a propósito: la E2E activa el segundo factor desde el login.
    ("sinmfa", "sinmfa@e2e.mx", "Sin MFA E2E", "capturista"),
)
TECNICO_E2E = {"email": "e2e@local", "id": None}


def _dsn() -> str:
    dsn = os.environ.get("DATABASE_URL")
    if dsn:
        return dsn
    env = RAIZ_REPO / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith("POSTGRES_PASSWORD="):
                clave = linea.split("=", 1)[1].strip().strip('"').strip("'")
                return f"postgresql://auditoria:{clave}@127.0.0.1:5433/auditoria"
    raise SystemExit("Falta DATABASE_URL o POSTGRES_PASSWORD en .env para las pruebas E2E.")


def _valor_env(nombre: str) -> str:
    directo = (os.environ.get(nombre) or "").strip()
    if directo:
        return directo
    env = RAIZ_REPO / ".env"
    if env.exists():
        for linea in env.read_text(encoding="utf-8").splitlines():
            if linea.startswith(nombre + "="):
                return linea.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _identidad_url() -> str:
    """URL de la base compartida de identidad, igual que la usa cada API."""
    explicita = _valor_env("AUDITORIA_IDENTIDAD_URL")
    if explicita:
        return explicita
    partes = urlsplit(_dsn())
    netloc = partes.netloc
    # En el compose local la identidad compartida vive en el PostgreSQL de
    # Auditoria (publicado en 5433), no en la instancia de Contabilidad (5434).
    if partes.hostname in ("127.0.0.1", "localhost") and partes.port == 5434:
        netloc = netloc.replace(":5434", ":5433")
    return urlunsplit((partes.scheme, netloc, "/identidad", partes.query, ""))


def _servicio() -> str:
    valor = (os.environ.get("AUDITORIA_SERVICIO") or "").strip().lower()
    if valor in ("auditoria", "contabilidad"):
        return valor
    return "contabilidad" if ":5434/" in _dsn() else "auditoria"


def _conectar():
    import psycopg

    return psycopg.connect(_dsn(), row_factory=psycopg.rows.dict_row)


def _borrar_empresa(rfc: str) -> None:
    with _conectar() as con:
        con.execute("DELETE FROM tenants WHERE rfc = %s", (rfc,))


def _borrar_cuentas(extras: list[tuple[str, str, str, str]] | None = None) -> None:
    sys.path.insert(0, str(MOTOR))
    os.environ["DATABASE_URL"] = _dsn()
    os.environ["AUDITORIA_SERVICIO"] = _servicio()
    os.environ["AUDITORIA_IDENTIDAD_URL"] = _identidad_url()
    import identidad

    with identidad.conexion() as ic:
        for _, email, _, _ in list(USUARIOS) + list(extras or []):
            ic.execute("DELETE FROM cuentas WHERE email = %s", (email,))


def _tenant_id(con, rfc: str) -> str:
    fila = con.execute("SELECT id FROM tenants WHERE rfc = %s", (rfc,)).fetchone()
    if not fila:
        raise SystemExit(f"No existe la empresa de prueba {rfc}. Corriste 'preparar' primero?")
    return str(fila["id"])


def _sembrar_fiel(tenant_id: str) -> None:
    """Deja una e.firma de prueba en la boveda para que el checklist quede completo."""
    import psycopg

    with psycopg.connect(_dsn(), row_factory=psycopg.rows.dict_row) as con:
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        con.execute(
            """
            INSERT INTO secretos_boveda (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata)
            VALUES (%s, 'fiel', 'e.firma prueba E2E', %s, 10, 'cifrado-de-prueba-e2e', '{}'::jsonb)
            ON CONFLICT (tenant_id, tipo) DO NOTHING
            """,
            (tenant_id, "0" * 64),
        )


def preparar(args: argparse.Namespace) -> dict:
    sys.path.insert(0, str(MOTOR))
    srv = _servicio()
    os.environ["DATABASE_URL"] = _dsn()
    os.environ["AUDITORIA_SERVICIO"] = srv
    import api_cli
    import identidad
    import seguridad

    rfc = args.rfc.strip().upper()
    extras = {
        "fiscalista": ("fiscalista", "fiscalista@e2e.mx", "Fiscalista E2E", "fiscalista"),
        "auditor": ("auditor", "auditor@e2e.mx", "Auditor E2E", "auditor"),
        "administrador2": ("administrador2", "admin2@e2e.mx", "Admin Dos E2E", "administrador"),
    }
    roles_extra = [r.strip().lower() for r in (getattr(args, "roles_extra", "") or "").split(",") if r.strip()]
    usuarios = list(USUARIOS) + [extras[rol] for rol in roles_extra]
    _borrar_empresa(rfc)
    _borrar_cuentas(usuarios)
    nombre = args.nombre or f"Prueba E2E {rfc}"
    tenant_id = api_cli.crear_empresa(nombre, rfc)

    correos: dict[str, str] = {}
    mfa: dict[str, str] = {}
    for rol, email, nombre_usuario, rol_local in usuarios:
        with identidad.conexion() as ic:
            cuenta = identidad.crear_cuenta(ic, email, nombre_usuario, PASSWORD)
            cid = str(cuenta["id"])
            if rol != "sinmfa":
                inicio_mfa = identidad.iniciar_mfa(ic, cid)
                identidad.activar_mfa(ic, cid, seguridad.codigo_totp(inicio_mfa["secreto"]))
                mfa[rol] = inicio_mfa["secreto"]
            if rol == "capturista":
                # Móvil de confianza simulado para la E2E del login con passkey:
                # el escritorio muestra el QR real; la aprobación WebAuthn se
                # prueba en las pruebas de backend con un autenticador falso.
                disp = ic.execute(
                    "INSERT INTO cuentas_dispositivos (cuenta_id, nombre, plataforma, estado, confiable, vinculado_en) "
                    "VALUES (%s, 'Teléfono E2E', 'Android', 'vinculado', true, now()) RETURNING id",
                    (cid,),
                ).fetchone()
                ic.execute(
                    "INSERT INTO cuentas_credenciales "
                    "(cuenta_id, dispositivo_id, servicio, nombre, credential_id, public_key, sign_count) "
                    "VALUES (%s, %s, %s, 'Passkey móvil E2E', %s, %s, 0)",
                    (cid, str(disp["id"]), srv, f"e2e-movil-{cid}", "cHVibGljYS1lMmU="),
                )
            identidad.instalar_servicio(ic, cid, srv, TECNICO_E2E, None)
        with _conectar() as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            fila = con.execute(
                """
                INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash, cuenta_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (tenant_id, email, nombre_usuario, rol_local, cuenta["password_hash"], cid),
            ).fetchone()
            usuario_local_id = str(fila["id"])
        with identidad.conexion() as ic:
            identidad.crear_membresia(ic, cid, srv, tenant_id, usuario_local_id, rol_local, TECNICO_E2E["email"])
            identidad.activar_servicio(ic, cid, srv, TECNICO_E2E)
        correos[rol] = email

    # La e.firma es de la empresa (no por usuario): se siembra una sola vez.
    _sembrar_fiel(tenant_id)

    xml = FIXTURE_BASE.read_text(encoding="utf-8").replace(RFC_FIXTURE, rfc)
    uuid = re.search(r'UUID="([0-9a-f-]{36})"', xml)
    fecha = re.search(r'Fecha="(\d{4})-(\d{2})-(\d{2})', xml)
    if not uuid or not fecha:
        raise SystemExit("El CFDI de ejemplo no tiene UUID o Fecha legibles.")
    destino = pathlib.Path(args.fixture).resolve()
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(xml, encoding="utf-8", newline="\n")

    return {
        "rfc": rfc,
        "empresa": nombre,
        "password": PASSWORD,
        "usuarios": correos,
        "mfa": mfa,
        "fixture": {
            "ruta": str(destino),
            "nombre": destino.name,
            "uuid": uuid.group(1),
            "anio": int(fecha.group(1)),
            "mes": int(fecha.group(2)),
            "dia": int(fecha.group(3)),
        },
    }


def preparar_segunda_revision(args: argparse.Namespace) -> dict:
    """Completa la segunda revisión E2E con el flujo real del dominio.

    Si la factura está en excepción, el administrador la marca LISTO con motivo
    (primer LISTO de una persona), el sistema la reaudita y una fiscalista
    distinta confirma con su propio motivo. No modifica el servidor ni relaja
    ninguna regla: solo siembra los datos que la regla exige.
    """
    sys.path.insert(0, str(MOTOR))
    os.environ["DATABASE_URL"] = _dsn()
    os.environ["AUDITORIA_SERVICIO"] = _servicio()
    import psycopg
    from psycopg.rows import dict_row

    import bitacora
    import paneles
    import paneles_control

    rfc = args.rfc.strip().upper()
    uuid_cfdi = args.uuid.strip()
    with psycopg.connect(_dsn(), row_factory=dict_row) as con:
        tenant = con.execute("SELECT id FROM tenants WHERE rfc = %s", (rfc,)).fetchone()
        if not tenant:
            raise SystemExit(f"No existe la empresa de prueba {rfc}. Corriste 'preparar' primero?")
        tenant_id = str(tenant["id"])
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        admin = con.execute(
            "SELECT id, email, nombre, password_hash FROM usuarios "
            "WHERE tenant_id = %s AND rol = 'administrador' ORDER BY creado_en LIMIT 1",
            (tenant_id,),
        ).fetchone()
        if not admin:
            raise SystemExit(f"La empresa {rfc} no tiene administrador para preparar la segunda revisión.")
        fiscalista = con.execute(
            "SELECT id, email, nombre FROM usuarios "
            "WHERE tenant_id = %s AND rol = 'fiscalista' ORDER BY creado_en LIMIT 1",
            (tenant_id,),
        ).fetchone()
        if not fiscalista:
            fiscalista = con.execute(
                "INSERT INTO usuarios (tenant_id, email, nombre, rol, password_hash) "
                "VALUES (%s, %s, %s, 'fiscalista', %s) RETURNING id, email, nombre",
                (tenant_id, "fiscalista@e2e.mx", "Fiscalista E2E", admin["password_hash"]),
            ).fetchone()
        factura = con.execute(
            "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, uuid_cfdi),
        ).fetchone()
        if not factura:
            raise SystemExit(f"No existe la factura {uuid_cfdi} de {rfc} para la segunda revisión.")
        factura = dict(factura)
        registrar = bitacora.registrar_evento
        automatico = paneles.auditoria_automatica(con, tenant_id, factura["id"])
        ajustes = paneles.ajustes_vigentes(con, tenant_id, factura["id"])
        regreso = paneles.regreso_vigente(con, tenant_id, factura["id"])
        efectivo = paneles.resultado_efectivo(
            automatico,
            ajustes,
            estatus_sat=factura.get("estatus_sat"),
            regreso=regreso,
            version_factura=factura.get("xml_hash"),
        )
        if efectivo.get("estado") != "LISTO":
            paneles_control.crear_ajuste(
                con,
                registrar,
                tenant_id,
                admin["id"],
                factura["uuid_cfdi"],
                tipo="resultado",
                valor="LISTO",
                motivo="Acepto el bloqueo de la factura para los datos de prueba E2E.",
            )
        sistema = paneles_control.asegurar_auditoria_sistema(
            con,
            registrar,
            tenant_id,
            admin["id"],
            "administrador",
            factura["uuid_cfdi"],
            motivo="Reauditoría del sistema para los datos de prueba E2E.",
        )
        confirmada = paneles_control.otorgar_segunda_revision(
            con,
            registrar,
            tenant_id,
            fiscalista["id"],
            "fiscalista",
            factura["uuid_cfdi"],
            motivo="Segunda revisión E2E confirmada por la fiscalista.",
        )
        con.commit()
        audit_sistema = (confirmada.get("auditoria_sistema") or sistema.get("auditoria_sistema") or {})
        segunda = confirmada.get("segunda_revision") or {}
        return {
            "ok": True,
            "rfc": rfc,
            "uuid": factura["uuid_cfdi"],
            "primer_listo_por": admin["email"],
            "auditoria_sistema_id": str(audit_sistema.get("id") or ""),
            "segunda_revision_id": str(segunda.get("id") or ""),
            "confirmada_por": (segunda.get("otorgado_por") or {}).get("email"),
            "segunda_revision_completa": True,
        }


def cambiar_iva(args: argparse.Namespace, valor: str) -> dict:
    rfc = args.rfc.strip().upper()
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        cursor = con.execute(
            "UPDATE facturas SET iva_trasladado = %s WHERE tenant_id = %s AND uuid_cfdi = %s",
            (valor, tenant_id, args.uuid),
        )
        if cursor.rowcount != 1:
            raise SystemExit(f"No se actualizo la factura {args.uuid} de {rfc} (filas: {cursor.rowcount}).")
    return {"ok": True, "rfc": rfc, "uuid": args.uuid, "iva_trasladado": valor}


def borrar_cuenta(args: argparse.Namespace) -> dict:
    """Borra una cuenta base de la base de identidad (limpieza de E2E de la PWA)."""
    import psycopg

    correo = (args.email or "").strip().lower()
    with psycopg.connect(_identidad_url()) as con:
        con.execute("DELETE FROM cuentas WHERE email = %s", (correo,))
    return {"ok": True, "email": correo}


def sembrar_facturas_hoja(args: argparse.Namespace) -> dict:
    """Siembra facturas sintéticas clonadas para las hojas H4-F2 (solo E2E).

    No sustituye el flujo real: parte de la factura ya cargada y le agrega
    filas con fechas, tipos, monedas, importes y estados variados para probar
    filtros, orden, totales y colores de la bandeja y de Monitoreo.
    """
    import uuid as uuidlib
    from datetime import date, timedelta

    rfc = args.rfc.strip().upper()
    base_uuid = args.base_uuid.strip()
    cantidad = max(1, min(int(args.cantidad), 60))
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        base = con.execute(
            "SELECT * FROM facturas WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)",
            (tenant_id, base_uuid),
        ).fetchone()
        if not base:
            raise SystemExit(f"No existe la factura base {base_uuid} para {rfc}.")
        # Las filas sintéticas de la prueba no deben ser reauditadas por el
        # ciclo de segunda revisión del worker mientras corre la E2E.
        con.execute(
            """
            INSERT INTO control_automatico_empresa (tenant_id, pausado, motivo)
            VALUES (%s, true, 'Prueba E2E H4-F2: filas sintéticas sin ciclo de segunda revisión')
            ON CONFLICT (tenant_id) DO UPDATE
               SET pausado = true, motivo = EXCLUDED.motivo, actualizado_en = now()
            """,
            (tenant_id,),
        )
        hoy = date.today()
        periodo_futuro = date(hoy.year + 1, 1, 1)
        filas: list[dict] = []
        for i in range(cantidad):
            uuid_cfdi = str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"h4f2-{tenant_id}-{i}"))
            fecha = periodo_futuro + timedelta(days=(i % 27))
            emisor = f"EMISOR HOJA {i + 1:02d} SA DE CV"
            rfc_emisor = f"HOF010101AB{i % 10}"
            tipo = "E" if i % 7 == 0 else "I"
            moneda = "USD" if i % 5 == 0 else "MXN"
            total = f"{(i + 1) * 100}.00" if moneda == "MXN" else f"{(i + 1) * 10}.00"
            estado = "LISTO" if i % 3 == 0 else ("EXCEPCION" if i % 3 == 1 else "SIN_AUDITORIA")
            factura = con.execute(
                """
                INSERT INTO facturas (
                    tenant_id, uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor,
                    nombre_receptor, fecha, moneda, tipo_cambio, metodo_pago, forma_pago,
                    subtotal, descuento, total, iva_trasladado, iva_retenido, isr_retenido, ieps,
                    estatus_sat, xml_hash, creado_en, fecha_hora, uso_cfdi, exportacion,
                    regimen_emisor, regimen_receptor, desglose_impuestos, procedencia
                )
                SELECT tenant_id, %s, %s, %s, %s, rfc_receptor, nombre_receptor, %s, %s, 1,
                       metodo_pago, forma_pago, %s, 0, %s, 0, 0, 0, 0, 'vigente', md5(%s),
                       now(), NULL, uso_cfdi, exportacion, regimen_emisor, regimen_receptor,
                       false, procedencia
                  FROM facturas
                 WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s)
                RETURNING id
                """,
                (uuid_cfdi, tipo, rfc_emisor, emisor, fecha, moneda, total, total, f"h4f2-{tenant_id}-{i}", tenant_id, base_uuid),
            ).fetchone()
            if not factura:
                raise SystemExit("No se pudo clonar la factura base.")
            factura_id = str(factura["id"])
            if estado != "SIN_AUDITORIA":
                con.execute(
                    """
                    INSERT INTO auditorias (tenant_id, factura_id, estado, cuenta, total, ejecutada_en)
                    VALUES (%s, %s, %s, '610.01 Servicios', %s, now())
                    """,
                    (tenant_id, factura_id, estado, total),
                )
            if i % 6 == 0:
                con.execute(
                    """
                    INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, creado_en)
                    VALUES (%s, %s, 'g2', 'alerta', 'Con alerta', 'Revisión pendiente', '{}'::jsonb, now() - interval '45 minutes')
                    """,
                    (tenant_id, uuid_cfdi),
                )
            else:
                estado_etapa = "error" if i % 4 == 0 else "ok"
                etiqueta = "Error" if estado_etapa == "error" else "Terminada"
                detalle = "Revisión fallida" if estado_etapa == "error" else "CFDI procesado"
                con.execute(
                    """
                    INSERT INTO flujo_eventos (tenant_id, uuid_cfdi, etapa, estado, etiqueta, detalle, datos, creado_en)
                    VALUES (%s, %s, 'dictamen', %s, %s, %s, '{}'::jsonb, now())
                    """,
                    (tenant_id, uuid_cfdi, estado_etapa, etiqueta, detalle),
                )
            filas.append({
                "uuid": uuid_cfdi,
                "fecha": fecha.isoformat(),
                "tipo": tipo,
                "emisor": emisor,
                "rfc_emisor": rfc_emisor,
                "moneda": moneda,
                "total": total,
                "estado": estado,
            })
    return {
        "ok": True,
        "rfc": rfc,
        "base_uuid": base_uuid,
        "cantidad": cantidad,
        "filas": filas,
    }


def ajustar_factura_e2e(args: argparse.Namespace) -> dict:
    """Ajusta emisor/total de una factura E2E para probar fórmulas y negativos."""
    rfc = args.rfc.strip().upper()
    cambios: list[str] = []
    valores: list[object] = []
    if args.emisor is not None:
        cambios.append("nombre_emisor = %s")
        valores.append(args.emisor)
    if args.total is not None:
        cambios.append("total = %s")
        valores.append(args.total)
    if not cambios:
        raise SystemExit("Indica --emisor o --total.")
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        con.execute("SET ROLE rol_app")
        con.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        fila = con.execute(
            f"UPDATE facturas SET {', '.join(cambios)} WHERE tenant_id = %s AND lower(uuid_cfdi) = lower(%s) RETURNING id",
            (*valores, tenant_id, args.uuid.strip()),
        ).fetchone()
        if not fila:
            raise SystemExit(f"No existe la factura {args.uuid} para {rfc}.")
    return {"ok": True, "rfc": rfc, "uuid": args.uuid, "emisor": args.emisor, "total": args.total}


def limpiar(args: argparse.Namespace) -> dict:
    rfc = args.rfc.strip().upper()
    _borrar_empresa(rfc)
    _borrar_cuentas()
    return {"ok": True, "rfc": rfc}


def sembrar_mensaje(args: argparse.Namespace) -> dict:
    """Inserta un correo ya revisado en la bandeja del buzon indicado (solo E2E)."""
    from datetime import datetime

    rfc = args.rfc.strip().upper()
    fecha = datetime.fromisoformat(args.fecha) if args.fecha else None
    adjuntos = [a.strip() for a in (args.adjuntos or "").split(",") if a.strip()]
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        buzon = con.execute(
            "SELECT id FROM canales_config WHERE tenant_id = %s AND tipo = 'imap' AND nombre = %s",
            (tenant_id, args.buzon),
        ).fetchone()
        if not buzon:
            raise SystemExit(f"No existe el buzon {args.buzon!r} para {rfc}.")
        fila = con.execute(
            """
            INSERT INTO correo_mensajes
                (tenant_id, config_id, carpeta, uid, message_id, remitente, asunto, fecha_correo, tamano,
                 estado, motivo, detalle, adjuntos, encolados, duplicados, rechazados, facturas, rechazos)
            VALUES (%s, %s, 'INBOX', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)
            RETURNING id
            """,
            (
                tenant_id,
                str(buzon["id"]),
                args.uid,
                args.message_id or None,
                args.remitente or None,
                args.asunto or None,
                fecha,
                args.tamano,
                args.estado,
                args.motivo or None,
                args.detalle or None,
                json.dumps(adjuntos, ensure_ascii=False),
                args.encolados,
                args.duplicados,
                args.rechazados,
                args.facturas,
                args.rechazos,
            ),
        ).fetchone()
    return {"ok": True, "id": str(fila["id"]), "rfc": rfc, "uid": args.uid}


def sembrar_revision_correo(args: argparse.Namespace) -> dict:
    """Inserta una revision de buzon ya terminada para la lista de trabajos (solo E2E)."""
    rfc = args.rfc.strip().upper()
    with _conectar() as con:
        tenant_id = _tenant_id(con, rfc)
        buzon = con.execute(
            "SELECT id, nombre FROM canales_config WHERE tenant_id = %s AND tipo = 'imap' AND nombre = %s",
            (tenant_id, args.buzon),
        ).fetchone()
        if not buzon:
            raise SystemExit(f"No existe el buzon {args.buzon!r} para {rfc}.")
        resultado = {
            "nombre": buzon["nombre"],
            "correo_config_id": str(buzon["id"]),
            "mensajes": args.mensajes,
            "adjuntos": args.adjuntos,
            "cuerpo": args.cuerpo,
            "encolados": args.encolados,
            "duplicados": args.duplicados,
            "cuarentena": args.cuarentena,
        }
        fila = con.execute(
            """
            INSERT INTO trabajos (tenant_id, tipo, origen, estado, progreso, parametros, resultado, terminado_en)
            VALUES (%s, 'correo', 'correo', 'terminado', 100, %s::jsonb, %s::jsonb, now())
            RETURNING id
            """,
            (
                tenant_id,
                json.dumps({"config_id": str(buzon["id"])}),
                json.dumps(resultado, ensure_ascii=False),
            ),
        ).fetchone()
    return {"ok": True, "id": str(fila["id"]), "rfc": rfc, "buzon": buzon["nombre"]}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Datos de prueba para las E2E del escritorio.")
    ordenes = parser.add_subparsers(dest="orden", required=True)

    p_prep = ordenes.add_parser("preparar")
    p_prep.add_argument("--rfc", required=True)
    p_prep.add_argument("--nombre")
    p_prep.add_argument("--fixture", required=True)
    p_prep.add_argument("--roles-extra", default="", help="Roles adicionales separados por coma: fiscalista,auditor")

    for nombre in ("alterar", "restaurar"):
        p_iva = ordenes.add_parser(nombre)
        p_iva.add_argument("--rfc", required=True)
        p_iva.add_argument("--uuid", required=True)

    p_seg = ordenes.add_parser("segunda-revision")
    p_seg.add_argument("--rfc", required=True)
    p_seg.add_argument("--uuid", required=True)

    p_hoja = ordenes.add_parser("sembrar-hoja")
    p_hoja.add_argument("--rfc", required=True)
    p_hoja.add_argument("--base-uuid", required=True)
    p_hoja.add_argument("--cantidad", type=int, default=18)

    p_ajuste = ordenes.add_parser("ajustar-factura")
    p_ajuste.add_argument("--rfc", required=True)
    p_ajuste.add_argument("--uuid", required=True)
    p_ajuste.add_argument("--emisor", default=None)
    p_ajuste.add_argument("--total", default=None)

    p_limpiar = ordenes.add_parser("limpiar")
    p_limpiar.add_argument("--rfc", required=True)

    p_borrar_cuenta = ordenes.add_parser("borrar-cuenta")
    p_borrar_cuenta.add_argument("--email", required=True)

    p_mensaje = ordenes.add_parser("mensaje")
    p_mensaje.add_argument("--rfc", required=True)
    p_mensaje.add_argument("--buzon", required=True)
    p_mensaje.add_argument("--uid", required=True)
    p_mensaje.add_argument("--estado", choices=("procesado", "cuarentena"), required=True)
    p_mensaje.add_argument("--remitente", default="")
    p_mensaje.add_argument("--asunto", default="")
    p_mensaje.add_argument("--motivo", default="")
    p_mensaje.add_argument("--detalle", default="")
    p_mensaje.add_argument("--adjuntos", default="")
    p_mensaje.add_argument("--facturas", default="[]")
    p_mensaje.add_argument("--rechazos", default="[]")
    p_mensaje.add_argument("--encolados", type=int, default=0)
    p_mensaje.add_argument("--duplicados", type=int, default=0)
    p_mensaje.add_argument("--rechazados", type=int, default=0)
    p_mensaje.add_argument("--tamano", type=int, default=2048)
    p_mensaje.add_argument("--fecha", default="")
    p_mensaje.add_argument("--message-id", dest="message_id", default="")

    p_rev = ordenes.add_parser("revision-correo")
    p_rev.add_argument("--rfc", required=True)
    p_rev.add_argument("--buzon", required=True)
    p_rev.add_argument("--mensajes", type=int, default=2)
    p_rev.add_argument("--adjuntos", type=int, default=0)
    p_rev.add_argument("--cuerpo", type=int, default=0)
    p_rev.add_argument("--encolados", type=int, default=0)
    p_rev.add_argument("--duplicados", type=int, default=0)
    p_rev.add_argument("--cuarentena", type=int, default=0)

    args = parser.parse_args(argv)
    try:
        if args.orden == "preparar":
            datos = preparar(args)
        elif args.orden == "segunda-revision":
            datos = preparar_segunda_revision(args)
        elif args.orden == "sembrar-hoja":
            datos = sembrar_facturas_hoja(args)
        elif args.orden == "ajustar-factura":
            datos = ajustar_factura_e2e(args)
        elif args.orden == "alterar":
            datos = cambiar_iva(args, "160.01")
        elif args.orden == "restaurar":
            datos = cambiar_iva(args, "160.00")
        elif args.orden == "mensaje":
            datos = sembrar_mensaje(args)
        elif args.orden == "revision-correo":
            datos = sembrar_revision_correo(args)
        elif args.orden == "borrar-cuenta":
            datos = borrar_cuenta(args)
        else:
            datos = limpiar(args)
    except Exception as error:  # noqa: BLE001
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(json.dumps(datos, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
