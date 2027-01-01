"""Pruebas del canal de correo (M4, segunda rebanada: IMAP/OAuth2).

Nivel 1, sin base ni red reales:
- validación de la configuración del buzón;
- extracción de adjuntos MIME y lista de remitentes permitidos;
- rechazo de ejecutables y archivos con macros;
- renovación OAuth2 (Gmail y Microsoft 365) con transporte simulado;
- secuencia IMAP real de ``BuzonIMAP`` con un servidor simulado (login,
  XOAUTH2, búsqueda de no leídos, lectura y marcar como leído).

Nivel 2, con PostgreSQL y un buzón simulado inyectado:
- el worker procesa un trabajo de correo, encola los adjuntos válidos por el
  contrato único, deduplica entre mensajes, pone en cuarentena remitente
  desconocido, adjunto peligroso, adjunto no soportado y correo sin adjuntos;
- el mismo XML que entró por correo ya no se duplica si llega por la API;
- la plantilla de mapeo configurada en el buzón se aplica al Excel adjunto;
- el sondeo periódico encola revisiones vencidas y no duplica pendientes;
- un error de configuración deja el trabajo fallido y visible en el estado
  del buzón.

    python pruebas_correo.py
"""

from __future__ import annotations

import base64
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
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


AQUI = pathlib.Path(__file__).resolve().parent
FIX = AQUI / "fixtures_cfdi"
UUID1 = "11111111-1111-1111-1111-111111111111"
UUID2 = "22222222-2222-2222-2222-222222222222"
UUID_EXCEL = "44444444-4444-4444-4444-444444444444"
EMISOR = "NDI150203K21"
EMISOR_NOMBRE = "NUBE DIGITAL SA DE CV"
ENCABEZADOS = [
    "UUID Factura", "RFC del Proveedor", "Nombre del Proveedor", "Fecha Emitida",
    "Monto Base", "IVA Causado", "Gran Importe",
]
MAPEO = {
    "fila_cabecera": 1,
    "columnas": {
        "uuid": "UUID Factura",
        "rfc_emisor": "RFC del Proveedor",
        "nombre_emisor": "Nombre del Proveedor",
        "fecha": "Fecha Emitida",
        "subtotal": "Monto Base",
        "iva": "IVA Causado",
        "total": "Gran Importe",
    },
}


def mensaje_mime(remitente: str, asunto: str, adjuntos: list[tuple[str, bytes, str, str]], cuerpo: str = "Adjunto factura.") -> bytes:
    msg = EmailMessage()
    msg["From"] = remitente
    msg["To"] = "facturas@empresa.mx"
    msg["Subject"] = asunto
    msg.set_content(cuerpo)
    for nombre, datos, principal, secundario in adjuntos:
        msg.add_attachment(datos, maintype=principal, subtype=secundario, filename=nombre)
    return msg.as_bytes()


def mensaje_html(remitente: str, asunto: str, html_texto: str, texto_plano: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = remitente
    msg["To"] = "facturas@empresa.mx"
    msg["Subject"] = asunto
    if texto_plano is not None:
        msg.set_content(texto_plano)
        msg.add_alternative(html_texto, subtype="html")
    else:
        msg.set_content(html_texto, subtype="html")
    return msg.as_bytes()


# --- nivel 1: sin base ---------------------------------------------------
def probar_unidad() -> None:
    import correo

    resolver_real = correo.red_segura.resolver_direcciones

    def resolver_prueba(host, puerto, *, permitir_local=None):
        if host in ("imap.ejemplo.mx", "imap.gmail.com"):
            return ["93.184.216.34"]
        return resolver_real(host, puerto, permitir_local=permitir_local)

    correo.red_segura.resolver_direcciones = resolver_prueba
    print("Configuración del buzón")
    base = {
        "host": "imap.ejemplo.mx",
        "usuario": "facturas@empresa.mx",
        "password": "Clave-App-IMAP",
        "carpeta": "Facturas",
        "remitentes_permitidos": ["Proveedor.MX", "jefe@empresa.mx", "@aliado.mx"],
    }
    normal = correo.validar_config_imap(base)
    revisar(normal["puerto"] == 993 and normal["autenticacion"] == "password", "normaliza puerto y autenticación")
    revisar(normal["carpeta"] == "Facturas" and normal["intervalo_segundos"] == 300 and normal["max_mensajes"] == 50, "aplica valores por omisión sanos")
    revisar(normal["remitentes_permitidos"] == ["proveedor.mx", "jefe@empresa.mx", "@aliado.mx"], "normaliza los remitentes permitidos")
    revisar(normal["mapeo"] is None, "un buzón sin plantilla de mapeo queda con mapeo nulo")
    oauth = correo.validar_config_imap({
        "host": "imap.gmail.com", "usuario": "facturas@empresa.mx", "autenticacion": "oauth2",
        "oauth2": {"proveedor": "gmail", "access_token": "tok", "refresh_token": "ref", "client_id": "cid", "client_secret": "sec"},
        "remitentes_permitidos": ["proveedor.mx"],
    })
    revisar(oauth["oauth2"]["proveedor"] == "gmail" and oauth["oauth2"]["client_id"] == "cid", "acepta y normaliza OAuth2")
    invalidos = [
        ({**base, "host": "imap malo\r\nX"}, "host con saltos de línea"),
        ({**base, "puerto": 70000}, "puerto fuera de rango"),
        ({**base, "puerto": 465}, "SSL en un puerto que no es 993"),
        ({**base, "seguridad": "starttls", "puerto": 993}, "STARTTLS en un puerto que no es 143"),
        ({**base, "seguridad": "ninguna"}, "sin cifrado en un buzón remoto"),
        ({**base, "host": "10.0.0.10"}, "IP privada literal como servidor IMAP"),
        ({**base, "host": "169.254.169.254"}, "IP de metadatos como servidor IMAP"),
        ({**base, "usuario": ""}, "usuario vacío"),
        ({**base, "password": ""}, "contraseña vacía en modo password"),
        ({**base, "autenticacion": "oauth2", "oauth2": {"proveedor": "gmail"}}, "OAuth2 sin tokens"),
        ({**base, "remitentes_permitidos": []}, "lista de remitentes vacía"),
        ({**base, "remitentes_permitidos": "proveedor.mx"}, "remitentes que no son lista"),
        ({**base, "carpeta": 'Facturas"\r\n'}, "carpeta con caracteres raros"),
        ({**base, "intervalo_segundos": 5}, "intervalo demasiado corto"),
    ]
    for config, motivo in invalidos:
        try:
            correo.validar_config_imap(config)
            revisar(False, f"rechaza {motivo}")
        except correo.ErrorCorreo:
            revisar(True, f"rechaza {motivo}")

    print("Remitentes permitidos")
    permitidos = ["proveedor.mx", "jefe@empresa.mx", "@aliado.mx"]
    revisar(correo.remitente_permitido("Facturas <facturas@proveedor.mx>", permitidos), "acepta un correo de un dominio permitido")
    revisar(correo.remitente_permitido("sub@sub.proveedor.mx", permitidos), "acepta un subdominio del dominio permitido")
    revisar(correo.remitente_permitido("JEFE@EMPRESA.MX", permitidos), "acepta el correo exacto sin importar mayúsculas")
    revisar(correo.remitente_permitido("otro@empresa.mx", permitidos) is False, "no acepta otro buzón del mismo dominio si solo se permitió uno exacto")
    revisar(correo.remitente_permitido("alguien@aliado.mx", permitidos), "acepta dominio con prefijo @")
    revisar(correo.remitente_permitido("spam@proveedor.mx.malo.com", permitidos) is False, "no confunde sufijos parecidos con el dominio permitido")
    revisar(correo.remitente_permitido("sin-arroba", permitidos) is False, "rechaza remitente sin arroba")
    revisar(correo.remitente_permitido("facturas@proveedor.mx", []) is False, "con lista vacía todo queda fuera")

    print("Lectura MIME de adjuntos")
    xml1 = (FIX / "01_pue_correcta.xml").read_bytes()
    crudo = mensaje_mime(
        "Facturas Proveedor <facturas@proveedor.mx>", "Facturas de noviembre",
        [
            ("01_pue_correcta.xml", xml1, "application", "xml"),
            ("control.csv", "UUID,Total\n".encode("utf-8"), "text", "csv"),
        ],
        cuerpo="Hola, van las facturas del mes.",
    )
    remitente, asunto, adjuntos = correo.extraer_adjuntos(crudo)
    revisar(remitente == "facturas@proveedor.mx" and asunto == "Facturas de noviembre", "lee remitente y asunto del mensaje")
    revisar([n for n, _ in adjuntos] == ["01_pue_correcta.xml", "control.csv"], "extrae solo los adjuntos, no el cuerpo")
    revisar(adjuntos[0][1] == xml1, "el adjunto conserva los bytes exactos")
    sin_adjuntos = mensaje_mime("jefe@empresa.mx", "Sin archivos", [])
    revisar(correo.extraer_adjuntos(sin_adjuntos)[2] == [], "un correo sin adjuntos devuelve lista vacía")
    _rem, _asunto, cortados, excedido = correo._extraer_adjuntos(crudo, max_adjuntos=1)
    revisar(len(cortados) == 1 and excedido is True, "corta los adjuntos al máximo por correo y avisa que se excedió")

    print("Facturas en el cuerpo del correo")
    import html as _html
    import tabular as _tabular

    xml_texto = xml1.decode("utf-8")
    cuerpo_xml = correo.facturas_en_cuerpo(mensaje_mime("facturas@proveedor.mx", "XML en el cuerpo", [], cuerpo=xml_texto))
    revisar(
        len(cuerpo_xml) == 1 and cuerpo_xml[0][0] == "cuerpo_correo_1.xml"
        and cuerpo_xml[0][1].strip() == xml1.strip() and b"<?xml" in cuerpo_xml[0][1],
        "reconoce un XML de CFDI incrustado en el texto del correo sin adjuntos y conserva su prólogo",
    )
    html_escapado = mensaje_html(
        "facturas@proveedor.mx", "XML escapado",
        f"<html><body><p>Su factura:</p><pre>{_html.escape(xml_texto)}</pre></body></html>",
    )
    cuerpo_escapado = correo.facturas_en_cuerpo(html_escapado)
    revisar(
        len(cuerpo_escapado) == 1 and cuerpo_escapado[0][1].strip() == xml1.strip() and b"<?xml" in cuerpo_escapado[0][1],
        "reconoce el XML escapado dentro de un cuerpo HTML",
    )
    revisar(
        len(correo.facturas_en_cuerpo(mensaje_mime("facturas@proveedor.mx", "Doble", [], cuerpo=xml_texto + "\n" + xml_texto))) == 1,
        "no duplica el mismo XML si aparece dos veces en el cuerpo",
    )
    uuid_html = "77777777-7777-7777-7777-777777777777"
    tabla_html = (
        "<html><body><p>Estimado cliente:</p><table>"
        "<tr><th>Folio Fiscal</th><th>RFC emisor</th><th>Fecha de emisión</th><th>Subtotal</th><th>IVA</th><th>Total</th></tr>"
        f"<tr><td>{uuid_html}</td><td>{EMISOR}</td><td>2026-11-20</td><td>$1,000.00</td><td>160.00</td><td>1,160.00</td></tr>"
        "<tr><td>Totales</td><td></td><td></td><td></td><td></td><td>1,160.00</td></tr>"
        "</table><p>Gracias por su preferencia.</p></body></html>"
    )
    cuerpo_tabla = correo.facturas_en_cuerpo(mensaje_html("facturas@proveedor.mx", "Tabla", tabla_html))
    csv_tabla = cuerpo_tabla[0][1].decode("utf-8") if cuerpo_tabla else ""
    revisar(len(cuerpo_tabla) == 1 and cuerpo_tabla[0][0] == "cuerpo_correo.csv", "reconoce una tabla HTML de factura en el cuerpo")
    revisar(
        uuid_html in csv_tabla and "rfc_emisor" in csv_tabla and "total" in csv_tabla
        and "Totales" not in csv_tabla and "<table" not in csv_tabla,
        "la tabla HTML se convierte en CSV limpio con encabezados canónicos y sin filas de totales",
    )
    texto_csv = (
        "Hola, te comparto el control del mes:\n\n"
        "Folio Fiscal;RFC emisor;Fecha de emisión;Subtotal;IVA;Total\n"
        f"{uuid_html};{EMISOR};2026-11-20;1000.00;160.00;1160.00\n\n"
        "Cualquier duda me avisas, saludos.\n"
    )
    cuerpo_csv = correo.facturas_en_cuerpo(mensaje_mime("facturas@proveedor.mx", "CSV", [], cuerpo=texto_csv))
    csv_texto = cuerpo_csv[0][1].decode("utf-8") if cuerpo_csv else ""
    revisar(
        len(cuerpo_csv) == 1 and uuid_html in csv_texto and "Cualquier duda" not in csv_texto and "Hola" not in csv_texto,
        "lee un CSV/TSV en el texto y descarta la prosa que lo rodea",
    )
    bloque = (
        "Datos de la factura:\n"
        f"Folio Fiscal: {uuid_html}\n"
        f"RFC Emisor: {EMISOR}\n"
        "Total: 1160.00\n"
        "Subtotal: 1000.00\n"
    )
    cuerpo_bloque = correo.facturas_en_cuerpo(mensaje_mime("facturas@proveedor.mx", "Bloque", [], cuerpo=bloque))
    csv_bloque = cuerpo_bloque[0][1].decode("utf-8") if cuerpo_bloque else ""
    revisar(len(cuerpo_bloque) == 1 and uuid_html in csv_bloque and "1160.00" in csv_bloque, "lee bloques 'Campo: valor' con los datos de la factura")
    revisar(
        correo.facturas_en_cuerpo(mensaje_mime("facturas@proveedor.mx", "Saludo", [], cuerpo="Hola, van las facturas del mes. Cualquier duda me avisas.")) == [],
        "un cuerpo sin XML ni tabla de factura no inventa candidatos",
    )
    revisar(correo.facturas_en_cuerpo(sin_adjuntos) == [], "el correo de solo saludo sigue sin candidatos de cuerpo")
    layout = (
        "<html><body><table><tr><td>Inicio</td><td>Productos</td><td>Contacto</td></tr>"
        "<tr><td>Bienvenido</td><td>Ofertas</td><td>Ayuda</td></tr></table></body></html>"
    )
    revisar(correo.facturas_en_cuerpo(mensaje_html("facturas@proveedor.mx", "Boletín", layout)) == [], "una tabla de maquetación sin datos de factura se ignora")
    mapeo_norm = _tabular.normalizar_mapeo(MAPEO)
    tabla_mapeada = (
        "<table><tr><th>UUID Factura</th><th>RFC del Proveedor</th><th>Nombre del Proveedor</th>"
        "<th>Fecha Emitida</th><th>Monto Base</th><th>IVA Causado</th><th>Gran Importe</th></tr>"
        f"<tr><td>{uuid_html}</td><td>{EMISOR}</td><td>{EMISOR_NOMBRE}</td><td>20/11/2026</td><td>1000.00</td><td>160.00</td><td>1160.00</td></tr></table>"
    )
    cuerpo_mapeado = correo.facturas_en_cuerpo(
        mensaje_html("facturas@proveedor.mx", "Mapeada", tabla_mapeada), mapeo=mapeo_norm
    )
    csv_mapeado = cuerpo_mapeado[0][1].decode("utf-8") if cuerpo_mapeado else ""
    revisar(
        len(cuerpo_mapeado) == 1 and uuid_html in csv_mapeado and "rfc_emisor" in csv_mapeado,
        "la tabla del cuerpo usa la plantilla de mapeo del buzón cuando los encabezados son personalizados",
    )
    otro_xml = xml_texto.replace(UUID1, "88888888-8888-8888-8888-888888888888")
    doble = mensaje_mime("facturas@proveedor.mx", "Dos XML", [], cuerpo=xml_texto + "\n\n" + otro_xml)
    limitados, excedido_cuerpo = correo._candidatos_cuerpo(doble, maximo=1)
    revisar(len(correo.facturas_en_cuerpo(doble)) == 2 and len(limitados) == 1 and excedido_cuerpo is True, "varios XML en el cuerpo respetan el tope y avisan que se excedió")
    con_auth = mensaje_mime("facturas@proveedor.mx", "Auth test", []).replace(
        b"Subject: Auth test",
        b"Authentication-Results: mx.google.com; spf=fail smtp.mailfrom=proveedor.mx; dkim=fail\nSubject: Auth test",
        1,
    )
    revisar(correo.autenticacion_fallida(con_auth) is not None and "spf=fail" in (correo.autenticacion_fallida(con_auth) or ""), "detecta SPF/DKIM fallidos en Authentication-Results")
    con_auth_ok = mensaje_mime("facturas@proveedor.mx", "Auth test", []).replace(
        b"Subject: Auth test",
        b"Authentication-Results: mx.google.com; spf=pass smtp.mailfrom=proveedor.mx; dkim=pass\nSubject: Auth test",
        1,
    )
    revisar(correo.autenticacion_fallida(con_auth_ok) is None, "no bloquea un correo con SPF y DKIM aprobados")

    print("Adjuntos peligrosos")
    zip_macro = io.BytesIO()
    with zipfile.ZipFile(zip_macro, "w") as paquete:
        paquete.writestr("xl/vbaProject.bin", b"macro")
    revisar(correo.motivo_peligro("factura.exe", b"hola") is not None, "rechaza extensión .exe")
    revisar(correo.motivo_peligro("formato.xlsm", b"PK") is not None, "rechaza libro con macros habilitadas")
    revisar(correo.motivo_peligro("factura.xml", b"MZ\x90\x00ejecutable") is not None, "rechaza un archivo que en realidad es ejecutable")
    revisar(correo.motivo_peligro("factura.zip", zip_macro.getvalue()) is not None, "rechaza un ZIP con vbaProject.bin")
    revisar(correo.motivo_peligro("factura.zip", xml1) is None, "un XML con extensión .zip no es peligroso por sí mismo")
    revisar(correo.motivo_peligro("01_pue_correcta.xml", xml1) is None, "un XML normal pasa")
    revisar(correo.motivo_peligro("control.csv", b"uuid,total\n") is None, "un CSV normal pasa")
    revisar(correo.motivo_peligro("factura.pdf", b"%PDF-1.4\n") is None, "un PDF normal pasa")
    revisar(correo.motivo_peligro("nota.xml", b"#!/bin/sh\nrm -rf /") is not None, "rechaza script disfrazado de XML")

    print("OAuth2: renovación de token")
    llamadas: list[tuple[str, dict]] = []

    def transporte_ok(url, campos, cabeceras=None):
        llamadas.append((url, dict(campos)))
        return 200, {"access_token": "tok-nuevo", "expires_in": 3600}

    config_gmail = {
        "oauth2": {"proveedor": "gmail", "refresh_token": "ref-1", "client_id": "cid", "client_secret": "sec"},
    }
    token = correo.obtener_token_oauth(config_gmail, transporte_ok)
    revisar(token == "tok-nuevo" and llamadas[0][0] == "https://oauth2.googleapis.com/token", "Gmail renueva contra su endpoint")
    revisar(llamadas[0][1]["grant_type"] == "refresh_token" and llamadas[0][1]["refresh_token"] == "ref-1" and llamadas[0][1]["client_id"] == "cid", "manda refresh_token, client_id y grant_type")
    revisar("scope" not in llamadas[0][1], "Gmail no manda scope inventado")
    config_ms = {
        "oauth2": {"proveedor": "microsoft365", "refresh_token": "ref-2", "client_id": "cid2"},
    }
    token_ms = correo.obtener_token_oauth(config_ms, transporte_ok)
    revisar(token_ms == "tok-nuevo" and "login.microsoftonline.com" in llamadas[1][0], "Microsoft 365 renueva contra su endpoint")
    revisar("outlook.office365.com/IMAP.AccessAsUser.All" in llamadas[1][1].get("scope", ""), "Microsoft 365 pide el permiso IMAP")
    solo_token = {"oauth2": {"proveedor": "gmail", "access_token": "tok-directo"}}
    revisar(correo.obtener_token_oauth(solo_token, lambda *a: (_ for _ in ()).throw(AssertionError("no debía llamar"))) == "tok-directo", "sin refresh_token usa el access_token existente")

    def transporte_error(url, campos, cabeceras=None):
        return 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}

    try:
        correo.obtener_token_oauth(config_gmail, transporte_error)
        revisar(False, "propaga error del proveedor OAuth2")
    except correo.ErrorCorreo as error:
        revisar("invalid_grant" in str(error), "propaga error del proveedor OAuth2")

    print("Secuencia IMAP real con servidor simulado")
    llamadas_imap: list[tuple] = []
    raw_ejemplo = crudo

    class FakeIMAP:
        def __init__(self, host, puerto, timeout=None, ssl_context=None):
            llamadas_imap.append(("conectar", host, puerto))

        def login(self, usuario, password):
            llamadas_imap.append(("login", usuario, password))
            return "OK", [b"ok"]

        def starttls(self, ssl_context=None):
            llamadas_imap.append(("starttls", ssl_context is not None))

        def authenticate(self, mecanismo, authobject):
            respuesta = authobject(b"")
            llamadas_imap.append(("authenticate", mecanismo, respuesta))
            return "OK", [b"ok"]

        def select(self, carpeta, readonly=False):
            llamadas_imap.append(("select", carpeta, readonly))
            return "OK", [b"1"]

        def uid(self, comando, *args):
            llamadas_imap.append(("uid", comando, *args))
            if comando == "search":
                return "OK", [b"7 9"]
            if comando == "fetch":
                if len(args) >= 2 and str(args[1]).startswith("(RFC822.SIZE"):
                    return "OK", [f"1 (UID {args[0]} RFC822.SIZE {len(raw_ejemplo)})".encode()]
                return "OK", [(f"1 (UID {args[0]} BODY[] {{len(raw_ejemplo)}}".encode(), raw_ejemplo), b")"]
            if comando == "store":
                return "OK", [b"7 (FLAGS (\\Seen))"]
            return "NO", [b"desconocido"]

        def logout(self):
            llamadas_imap.append(("logout",))

    original = correo.imaplib.IMAP4_SSL
    correo.imaplib.IMAP4_SSL = FakeIMAP
    try:
        config_imap = correo.validar_config_imap(base)
        with correo.BuzonIMAP(config_imap) as buzon:
            uids = buzon.buscar_no_leidos()
            tamano = buzon.tamano("7")
            leido = buzon.leer("7")
            buzon.marcar_leido("7")
        revisar(uids == ["7", "9"], "busca los UID no leídos")
        revisar(tamano == len(raw_ejemplo), "consulta RFC822.SIZE antes de descargar el mensaje")
        revisar(("uid", "fetch", "7", "(RFC822.SIZE)") in llamadas_imap, "la consulta de tamaño no usa BODY.PEEK")
        revisar(leido == raw_ejemplo, "lee el mensaje completo")
        revisar(("conectar", "imap.ejemplo.mx", 993) in llamadas_imap, "conecta por IMAP sobre TLS al puerto configurado")
        revisar(("login", "facturas@empresa.mx", "Clave-App-IMAP") in llamadas_imap, "inicia sesión con usuario y contraseña de aplicación")
        revisar(("select", "Facturas", False) in llamadas_imap, "abre la carpeta configurada en modo lectura/escritura")
        revisar(("uid", "search", None, "UNSEEN") in llamadas_imap, "busca solo los no leídos")
        revisar(("uid", "fetch", "7", "(BODY.PEEK[])") in llamadas_imap, "lee con BODY.PEEK para no marcar antes de tiempo")
        revisar(("uid", "store", "7", "+FLAGS", "(\\Seen)") in llamadas_imap, "marca el mensaje como leído al terminar")
        revisar(llamadas_imap[-1] == ("logout",), "cierra la sesión IMAP al salir")

        llamadas_imap.clear()
        config_oauth = correo.validar_config_imap({
            "host": "imap.gmail.com", "usuario": "facturas@empresa.mx", "autenticacion": "oauth2",
            "oauth2": {"proveedor": "gmail", "access_token": "tok-directo"},
            "remitentes_permitidos": ["proveedor.mx"],
        })
        with correo.BuzonIMAP(config_oauth) as buzon:
            buzon.buscar_no_leidos()
        auth = [c for c in llamadas_imap if c[0] == "authenticate"]
        revisar(bool(auth) and auth[0][1] == "XOAUTH2", "OAuth2 usa SASL XOAUTH2")
        revisar(auth[0][2] == b"user=facturas@empresa.mx\x01auth=Bearer tok-directo\x01\x01", "arma el saludo XOAUTH2 que espera el proveedor")
        revisar(not any(c[0] == "login" for c in llamadas_imap), "con OAuth2 no manda contraseña")

        llamadas_imap.clear()
        original_plano = correo.imaplib.IMAP4
        correo.imaplib.IMAP4 = FakeIMAP
        try:
            config_st = correo.validar_config_imap({
                "host": "imap.ejemplo.mx", "usuario": "facturas@empresa.mx", "password": "Clave-App-IMAP",
                "seguridad": "starttls", "remitentes_permitidos": ["proveedor.mx"],
            })
            with correo.BuzonIMAP(config_st) as buzon:
                buzon.buscar_no_leidos()
        finally:
            correo.imaplib.IMAP4 = original_plano
        revisar(
            config_st["puerto"] == 143
            and ("conectar", "imap.ejemplo.mx", 143) in llamadas_imap
            and ("starttls", True) in llamadas_imap,
            "STARTTLS usa el puerto 143 y negocia TLS antes de autenticar",
        )
        entorno_previo = os.environ.get("AUDITORIA_PERMITIR_RED_LOCAL")
        try:
            os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = "1"
            local_ok = correo.validar_config_imap({
                "host": "127.0.0.1", "puerto": 1143, "seguridad": "ninguna",
                "usuario": "facturas@empresa.mx", "password": "Clave", "remitentes_permitidos": ["proveedor.mx"],
            })
            revisar(local_ok["seguridad"] == "ninguna" and local_ok["puerto"] == 1143, "acepta IMAP local sin TLS solo con sandbox explícito")
        finally:
            if entorno_previo is None:
                os.environ.pop("AUDITORIA_PERMITIR_RED_LOCAL", None)
            else:
                os.environ["AUDITORIA_PERMITIR_RED_LOCAL"] = entorno_previo
    finally:
        correo.imaplib.IMAP4_SSL = original
        correo.red_segura.resolver_direcciones = resolver_real


# --- nivel 2: con PostgreSQL ---------------------------------------------
def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas de correo con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_correo_"))
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")

    import psycopg
    from psycopg.rows import dict_row
    from fastapi.testclient import TestClient

    import api_cli
    import correo
    import worker
    from api import aplicacion
    from muestras import crear_xlsx

    RFC_A = "MCA240516AB1"
    RFC_B = "MCB240516CD2"
    PWD = "Clave-Correo-2026"
    NOMBRE_BUZON = "Buzón compras"
    NOMBRE_MAPEO = "Control correo"
    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_A, RFC_B))

    def login(empresa: str, email: str) -> str:
        return cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD}).json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    class BuzonFalso:
        def __init__(self, mensajes: dict[str, bytes]):
            self.mensajes = {uid: [crudo, False] for uid, crudo in mensajes.items()}
            self.leidos: list[str] = []
            self.abierto = False
            self.cerrado = False

        def __enter__(self):
            self.abierto = True
            return self

        def __exit__(self, *_exc):
            self.cerrado = True
            return False

        def buscar_no_leidos(self) -> list[str]:
            return [uid for uid, (_, leido) in self.mensajes.items() if not leido]

        def leer(self, uid: str) -> bytes:
            return self.mensajes[uid][0]

        def marcar_leido(self, uid: str) -> None:
            self.mensajes[uid][1] = True
            self.leidos.append(uid)

    print("Preparación con base")
    resultado = subprocess.run(
        [sys.executable, str(RAIZ / "db" / "aplicar.py")],
        env={**os.environ, "DATABASE_URL": dsn},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr or resultado.stdout)
    limpiar()
    tenant_a = api_cli.crear_empresa("Correo Alfa", RFC_A)
    api_cli.crear_empresa("Correo Beta", RFC_B)
    api_cli.crear_usuario(RFC_A, "admin@correo.mx", "Admin Correo", "administrador", PWD)
    api_cli.crear_usuario(RFC_A, "fiscal@correo.mx", "Fiscal Correo", "fiscalista", PWD)
    api_cli.crear_usuario(RFC_A, "captura@correo.mx", "Captura Correo", "capturista", PWD)
    api_cli.crear_usuario(RFC_B, "admin@bcorreo.mx", "Admin Beta", "administrador", PWD)
    tok_admin = login(RFC_A, "admin@correo.mx")
    tok_fiscal = login(RFC_A, "fiscal@correo.mx")
    tok_captura = login(RFC_A, "captura@correo.mx")
    tok_b = login(RFC_B, "admin@bcorreo.mx")

    carpeta = tmp / "docs"
    carpeta.mkdir(parents=True, exist_ok=True)
    xml1 = (FIX / "01_pue_correcta.xml").read_bytes()
    xml2 = (FIX / "02_iva_tasa_invalida.xml").read_bytes()
    xml3 = (FIX / "03_exento.xml").read_bytes()
    xlsx = crear_xlsx(
        carpeta / "control.xlsx",
        [ENCABEZADOS, [UUID_EXCEL, EMISOR, EMISOR_NOMBRE, "20/11/2026", "1000.00", "160.00", "1160.00"]],
    ).read_bytes()

    mensajes = {
        "101": mensaje_mime(
            "Facturas Proveedor <facturas@proveedor.mx>", "Facturas noviembre",
            [
                ("01_pue_correcta.xml", xml1, "application", "xml"),
                ("02_iva_tasa_invalida.xml", xml2, "application", "xml"),
                ("macro.xlsm", b"PK\x03\x04macro", "application", "vnd.ms-excel.sheet.macroEnabled.12"),
                ("logo.png", b"\x89PNG\r\n\x1a\n", "image", "png"),
            ],
        ),
        "102": mensaje_mime(
            "Desconocido <spam@ajeno.mx>", "XML de regalo",
            [("03_exento.xml", xml3, "application", "xml")],
        ),
        "103": mensaje_mime(
            "Jefa Compras <jefe@empresa.mx>", "Control de facturas",
            [("control.xlsx", xlsx, "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")],
        ),
        "104": mensaje_mime("facturas@proveedor.mx", "Solo saludo", []),
        "105": b"Date: Tue, 22 Dec 2026 10:00:00 +0000\r\nMessage-ID: <reenvio-105@proveedor.mx>\r\n"
        + mensaje_mime(
            "facturas@proveedor.mx", "Reenvío de la primera",
            [("01_pue_correcta.xml", xml1, "application", "xml")],
        ),
    }
    creados: list[BuzonFalso] = []
    buzon_principal = BuzonFalso(mensajes)

    def fabrica_falsa(config):
        creados.append(buzon_principal)
        return buzon_principal

    original_fabrica = correo.abrir_buzon_imap
    correo.abrir_buzon_imap = fabrica_falsa
    try:
        print("Plantilla de mapeo y configuración cifrada del buzón")
        r_mapeo = cliente.put(
            "/api/v1/canales/configuracion",
            json={"tipo": "excel_mapeo", "nombre": NOMBRE_MAPEO, "config": MAPEO},
            headers=cab(tok_admin),
        )
        revisar(r_mapeo.status_code == 200, "el administrador guarda la plantilla de Excel")
        config_imap = {
            "host": "imap.ejemplo.mx", "puerto": 993, "usuario": "facturas@empresa.mx",
            "autenticacion": "password", "password": "Secreto-IMAP-2026", "carpeta": "Facturas",
            "remitentes_permitidos": ["proveedor.mx", "jefe@empresa.mx"],
            "mapeo": NOMBRE_MAPEO, "intervalo_segundos": 300, "max_mensajes": 50,
        }
        revisar(cliente.put("/api/v1/canales/configuracion", json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": {**config_imap, "remitentes_permitidos": []}}, headers=cab(tok_admin)).status_code == 400, "un buzón sin remitentes permitidos se rechaza")
        revisar(cliente.put("/api/v1/canales/configuracion", json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": config_imap}, headers=cab(tok_captura)).status_code == 403, "un capturista no configura buzones")
        r_cfg = cliente.put("/api/v1/canales/configuracion", json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": config_imap}, headers=cab(tok_admin))
        revisar(r_cfg.status_code == 200 and r_cfg.json()["configuracion"]["tipo"] == "imap", "el administrador guarda el buzón")
        cfg_id = r_cfg.json()["configuracion"]["id"]
        with psycopg.connect(dsn) as con:
            cifrada = con.execute("SELECT config_cifrada FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0]
        revisar(cifrada.startswith("pqc1:") and "Secreto-IMAP-2026" not in cifrada, "la contraseña del buzón queda cifrada en sobre híbrido")
        lista_cfg = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_fiscal))
        revisar(lista_cfg.status_code == 200 and "Secreto-IMAP-2026" not in lista_cfg.text and "facturas@empresa.mx" not in lista_cfg.text, "listar configuraciones no filtra credenciales ni usuario")
        r_oauth = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "tipo": "imap", "nombre": "Buzón OAuth",
                "config": {
                    "host": "imap.gmail.com", "usuario": "facturas@gmail.com", "autenticacion": "oauth2",
                    "oauth2": {"proveedor": "gmail", "access_token": "tok-temporal"},
                    "remitentes_permitidos": ["proveedor.mx"],
                },
            },
            headers=cab(tok_admin),
        )
        revisar(r_oauth.status_code == 200, "también se guarda un buzón OAuth2 (Gmail/Microsoft 365)")
        cliente.delete(f"/api/v1/canales/configuracion/{r_oauth.json()['configuracion']['id']}", headers=cab(tok_admin))

        print("Encolar revisión del buzón")
        revisar(cliente.post(f"/api/v1/canales/correo/{cfg_id}/revisar", headers=cab(tok_captura)).status_code == 403, "un capturista no dispara la revisión")
        revisar(cliente.post("/api/v1/canales/correo/00000000-0000-0000-0000-000000000000/revisar", headers=cab(tok_admin)).status_code == 404, "un buzón inexistente da 404")
        r_rev = cliente.post(f"/api/v1/canales/correo/{cfg_id}/revisar", headers=cab(tok_fiscal))
        revisar(r_rev.status_code == 202 and r_rev.json()["trabajo"]["tipo"] == "correo" and r_rev.json()["duplicado"] is False, "el fiscalista encola la revisión del buzón")
        r_rev2 = cliente.post(f"/api/v1/canales/correo/{cfg_id}/revisar", headers=cab(tok_admin))
        revisar(r_rev2.status_code == 200 and r_rev2.json()["duplicado"] is True and r_rev2.json()["trabajo"]["id"] == r_rev.json()["trabajo"]["id"], "si ya hay una revisión pendiente no se encola otra")

        print("El worker revisa el buzón")
        res = worker.procesar_siguiente(tenant_id=str(tenant_a))
        revisar(res is not None and res["estado"] == "terminado", "el worker procesa el trabajo de correo")
        datos = res["resultado"]
        revisar(datos.get("nombre") == NOMBRE_BUZON and datos.get("mensajes") == 3, "la revisión de correo devuelve el nombre del buzón y los mensajes revisados")
        revisar(datos.get("encolados") == 3 and datos.get("duplicados") == 1, "encola tres adjuntos nuevos y detecta un duplicado entre mensajes")
        revisar(datos.get("cuarentena") == 4, "cuarentena: macro, adjunto no soportado, remitente desconocido y correo sin adjuntos")
        revisar(datos.get("adjuntos") == 6 and datos.get("mensajes") == 3, "cuenta los adjuntos y mensajes procesados")
        revisar(len(creados) == 1 and creados[0].cerrado and sorted(creados[0].leidos) == ["101", "102", "103", "104", "105"], "marca los mensajes procesados como leídos y cierra el buzón")
        with psycopg.connect(dsn) as con:
            pendientes = con.execute(
                "SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND estado = 'pendiente'",
                (tenant_a,),
            ).fetchone()[0]
            correo_job = con.execute(
                "SELECT origen, parametros FROM trabajos WHERE id = %s", (res["id"],),
            ).fetchone()
        revisar(pendientes == 3, "quedan tres trabajos de importación encolados por el correo")
        revisar(correo_job[0] == "correo" and correo_job[1].get("config_id") == cfg_id, "el trabajo de correo recuerda su buzón")

        print("Bandeja de correos revisados")
        r_msgs = cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_admin))
        revisar(r_msgs.status_code == 200, "el administrador lista los correos revisados del buzón")
        mensajes = r_msgs.json()["mensajes"]
        revisar(len(mensajes) == 5 and r_msgs.json()["total"] == 5, "quedan registrados los cinco mensajes revisados")
        por_asunto = {m["asunto"]: m for m in mensajes}
        m1 = por_asunto.get("Facturas noviembre") or {}
        revisar(
            m1.get("estado") == "procesado" and m1.get("remitente") == "facturas@proveedor.mx"
            and m1.get("encolados") == 2 and m1.get("duplicados") == 0 and m1.get("rechazados") == 2,
            "el mensaje procesado guarda remitente, dos adjuntos encolados y dos rechazados",
        )
        revisar(
            sorted(m1.get("adjuntos") or []) == sorted(["01_pue_correcta.xml", "02_iva_tasa_invalida.xml", "macro.xlsm", "logo.png"]),
            "la bandeja muestra los nombres de los adjuntos del mensaje",
        )
        revisar(
            {r["motivo"] for r in (m1.get("rechazos") or [])} == {"adjunto_peligroso", "adjunto_no_soportado"},
            "el detalle del mensaje explica por qué se rechazó cada adjunto",
        )
        revisar(any((f.get("uuid") or "") == UUID1.lower() for f in (m1.get("facturas") or [])), "la bandeja recuerda el UUID de la factura encolada")
        m2 = por_asunto.get("XML de regalo") or {}
        revisar(
            m2.get("estado") == "cuarentena" and m2.get("motivo") == "remitente_desconocido" and m2.get("remitente") == "spam@ajeno.mx",
            "el mensaje de remitente desconocido queda en la bandeja como cuarentena con su motivo",
        )
        m4 = por_asunto.get("Solo saludo") or {}
        revisar(m4.get("estado") == "cuarentena" and m4.get("motivo") == "correo_sin_adjuntos", "el correo sin adjuntos queda en la bandeja con su motivo")
        m5 = por_asunto.get("Reenvío de la primera") or {}
        revisar(
            m5.get("estado") == "procesado" and m5.get("duplicados") == 1 and m5.get("encolados") == 0,
            "el mensaje con un XML repetido queda como duplicado",
        )
        revisar(
            # El mismo instante, sea cual sea la zona horaria de la sesión de PostgreSQL.
            datetime.fromisoformat(m5.get("fecha_correo") or "1970-01-01T00:00:00+00:00") == datetime(2026, 12, 22, 10, tzinfo=timezone.utc)
            and m5.get("message_id") == "<reenvio-105@proveedor.mx>",
            "el mensaje guarda la fecha del correo y su Message-ID",
        )
        revisar(cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_fiscal)).status_code == 200, "el fiscalista también ve la bandeja")
        revisar(cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_captura)).status_code == 403, "un capturista no ve la bandeja del buzón")
        revisar(cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_b)).status_code == 404, "otra empresa no ve la bandeja de un buzón ajeno")
        revisar(cliente.get("/api/v1/canales/correo/00000000-0000-0000-0000-000000000000/mensajes", headers=cab(tok_admin)).status_code == 404, "un buzón inexistente da 404 al pedir sus correos")
        revisar("Secreto-IMAP-2026" not in r_msgs.text and "Adjunto factura" not in r_msgs.text, "la bandeja no devuelve el cuerpo ni las credenciales del buzón")
        r_pagina = cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", params={"limite": 2}, headers=cab(tok_admin))
        revisar(r_pagina.status_code == 200 and len(r_pagina.json()["mensajes"]) == 2 and r_pagina.json()["total"] == 5, "la bandeja respeta el límite de mensajes y conserva el total")

        print("Auditoría de los adjuntos del correo")
        procesados = worker.procesar_todos(tenant_id=str(tenant_a))
        revisar(len(procesados) == 3 and all(p["estado"] == "terminado" for p in procesados), "el worker procesa los tres adjuntos encolados")
        bandeja = cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()
        revisar(bandeja["total"] == 3, "quedan tres facturas auditadas (dos XML y una del Excel mapeado)")
        uuids = {f["uuid_cfdi"] for f in bandeja["facturas"]}
        revisar(uuids == {UUID1, UUID2, UUID_EXCEL}, "no entra el XML del remitente desconocido ni se duplica el reenviado")
        with psycopg.connect(dsn) as con:
            jobs_correo = con.execute(
                "SELECT parametros, origen FROM trabajos WHERE tenant_id = %s AND origen = 'correo' AND tipo = 'importacion' ORDER BY creado_en",
                (str(tenant_a),),
            ).fetchall()
        revisar(len(jobs_correo) == 3 and any(j[0].get("mapeo") == NOMBRE_MAPEO for j in jobs_correo), "el adjunto Excel conserva la plantilla de mapeo del buzón")
        revisar(all(j[0].get("remitente") in ("facturas@proveedor.mx", "jefe@empresa.mx") for j in jobs_correo), "cada trabajo recuerda el remitente que lo originó")

        print("Cuarentena visible y aislamiento")
        r_cuarentena = cliente.get("/api/v1/canales/cuarentena", headers=cab(tok_admin))
        cuarentena = r_cuarentena.json()["cuarentena"]
        motivos = {c["motivo"] for c in cuarentena}
        revisar(r_cuarentena.status_code == 200 and {"adjunto_peligroso", "adjunto_no_soportado", "remitente_desconocido", "correo_sin_adjuntos"} <= motivos, "la administradora ve los cuatro motivos de cuarentena")
        revisar(all(c["origen"] == "correo" and c["prefijo"] == "correo" for c in cuarentena), "las entradas de cuarentena recuerdan que vinieron del correo")
        revisar(any("spam@ajeno.mx" in (c["nombre_archivo"] or "") and "XML de regalo" in (c["nombre_archivo"] or "") for c in cuarentena), "la cuarentena muestra remitente y asunto del desconocido")
        revisar(cliente.get("/api/v1/canales/cuarentena", headers=cab(tok_b)).json()["cuarentena"] == [], "otra empresa no ve la cuarentena ajena")

        print("Estado del buzón y bitácora")
        configs = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_admin)).json()["configuraciones"]
        buzon_meta = next(c for c in configs if c["id"] == cfg_id)
        revisar(buzon_meta["ultimo_sondeo_en"] is not None and buzon_meta["ultimo_error"] is None, "el estado del buzón guarda la última revisión sin error")
        revisar(buzon_meta["ultimos_mensajes"] == 3, "el estado del buzón guarda cuántos mensajes se procesaron")
        eventos = cliente.get("/api/v1/bitacora", params={"limite": 400}, headers=cab(tok_admin)).json()["eventos"]
        nombres = [e["evento"] for e in eventos]
        revisar("correo_revision_encolada" in nombres and "cuarentena_canal" in nombres and "archivo_canal" in nombres, "la bitácora registra la revisión, los adjuntos y la cuarentena")
        revisar(any(e["evento"] == "archivo_canal" and (e.get("detalle") or {}).get("origen") == "correo" and (e.get("detalle") or {}).get("remitente") == "facturas@proveedor.mx" for e in eventos), "la bitácora guarda el remitente de los archivos que entraron por correo")

        print("El mismo XML por correo y por la API de canales")
        clave = cliente.post("/api/v1/canales/claves", json={"nombre": "ERP correo"}, headers=cab(tok_admin)).json()["clave"]
        cuerpo = json.dumps({"nombre_archivo": "01_pue_correcta.xml", "contenido_base64": base64.b64encode(xml1).decode("ascii")}).encode("utf-8")
        r_canal = cliente.post("/api/v1/canales/ingesta", content=cuerpo, headers={"Content-Type": "application/json", "X-Auditoria-Clave": clave})
        revisar(r_canal.status_code == 200 and r_canal.json().get("duplicado") is True, "la API reconoce que el XML ya entró por correo")
        revisar(worker.procesar_siguiente(tenant_id=str(tenant_a)) is None, "no queda trabajo nuevo por el reenvío")

        print("Sondeo periódico de buzones")
        revisar(worker.encolar_correos(dsn) == 0, "recién revisado el buzón, el barrido no lo vuelve a encolar")
        futuro = datetime.now(timezone.utc) + timedelta(seconds=301)
        revisar(worker.encolar_correos(dsn, ahora=futuro) == 1, "pasado el intervalo, el barrido encola la revisión del buzón")
        revisar(worker.encolar_correos(dsn, ahora=futuro) == 0, "el barrido no duplica una revisión pendiente")
        res_auto = worker.procesar_siguiente(tenant_id=str(tenant_a))
        revisar(res_auto is not None and res_auto["estado"] == "terminado" and res_auto["resultado"].get("mensajes") == 0, "la revisión automática de un buzón sin mensajes nuevos termina bien")

        print("Error de configuración visible en el estado del buzón")
        with psycopg.connect(dsn) as con:
            antes = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s", (str(tenant_a),)).fetchone()[0]
        config_mala = {**config_imap, "mapeo": "Plantilla fantasma"}
        revisar(cliente.put("/api/v1/canales/configuracion", json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": config_mala}, headers=cab(tok_admin)).status_code == 200, "se actualiza el buzón con una plantilla de mapeo inexistente")
        r_rev3 = cliente.post(f"/api/v1/canales/correo/{cfg_id}/revisar", headers=cab(tok_admin))
        revisar(r_rev3.status_code == 202, "la revisión con configuración inválida se encola")
        res_malo = worker.procesar_siguiente(tenant_id=str(tenant_a))
        revisar(res_malo is not None and res_malo["estado"] == "fallido" and "Plantilla fantasma" in (res_malo.get("error") or ""), "el trabajo falla con un mensaje que nombra la plantilla")
        configs = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_admin)).json()["configuraciones"]
        buzon_meta = next(c for c in configs if c["id"] == cfg_id)
        revisar("Plantilla fantasma" in (buzon_meta.get("ultimo_error") or ""), "el estado del buzón muestra el último error")
        with psycopg.connect(dsn) as con:
            despues = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s", (str(tenant_a),)).fetchone()[0]
        revisar(despues == antes, "el error de configuración no toca la cuarentena ni marca mensajes")

        print("Endurecimiento del buzón: contraseña, prueba, tamaño, adjuntos, autenticación y rollback")
        config_conservar = {**config_imap, "mapeo": None}
        config_conservar.pop("password", None)
        r_cp = cliente.put(
            "/api/v1/canales/configuracion",
            json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": config_conservar, "conservar_password": True},
            headers=cab(tok_admin),
        )
        revisar(r_cp.status_code == 200, "el PUT puede conservar la contraseña guardada si el destino no cambia")
        with psycopg.connect(dsn) as con:
            cifrada_cp = con.execute("SELECT config_cifrada FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0]
        from boveda import descifrar_secreto as _descifrar
        revisar(json.loads(_descifrar(cifrada_cp)).get("password") == "Secreto-IMAP-2026", "la contraseña conservada sigue siendo la misma y cifrada")
        r_cp_mal = cliente.put(
            "/api/v1/canales/configuracion",
            json={"tipo": "imap", "nombre": NOMBRE_BUZON, "config": {**config_conservar, "host": "imap.otro.mx"}, "conservar_password": True},
            headers=cab(tok_admin),
        )
        revisar(r_cp_mal.status_code == 400 and "contraseña" in r_cp_mal.text.lower(), "no se reutiliza la contraseña del buzón si cambia el servidor")
        r_prueba = cliente.post(f"/api/v1/canales/correo/{cfg_id}/probar", headers=cab(tok_admin))
        revisar(r_prueba.status_code == 200 and r_prueba.json().get("ok") is True and "mensajes_no_leidos" in r_prueba.json(), "el endpoint de prueba del buzón conecta, autentica e informa no leídos sin leerlos")
        revisar(cliente.post(f"/api/v1/canales/correo/{cfg_id}/probar", headers=cab(tok_captura)).status_code == 403, "un capturista no puede probar el buzón")

        print("Renombrar el buzón conserva id, credenciales e historial")
        NOMBRE_RENOMBRADO = "Buzón compras renombrado"
        with psycopg.connect(dsn) as con:
            historial_antes = con.execute(
                "SELECT count(*) FROM correo_mensajes WHERE config_id = %s", (cfg_id,)
            ).fetchone()[0]
            buzones_antes = con.execute(
                "SELECT count(*) FROM canales_config WHERE tenant_id = %s AND tipo = 'imap'",
                (str(tenant_a),),
            ).fetchone()[0]
        r_ren = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "id": cfg_id,
                "tipo": "imap",
                "nombre": NOMBRE_RENOMBRADO,
                "config": config_conservar,
                "conservar_password": True,
            },
            headers=cab(tok_admin),
        )
        revisar(
            r_ren.status_code == 200
            and r_ren.json()["configuracion"]["id"] == cfg_id
            and r_ren.json()["configuracion"]["nombre"] == NOMBRE_RENOMBRADO,
            "renombrar por id conserva el mismo buzón y cambia el nombre",
        )
        configs_ren = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_admin)).json()["configuraciones"]
        revisar(
            not any(c["nombre"] == NOMBRE_BUZON for c in configs_ren if c["tipo"] == "imap")
            and sum(1 for c in configs_ren if c["tipo"] == "imap") == buzones_antes,
            "renombrar no crea otro buzón ni deja el anterior",
        )
        with psycopg.connect(dsn) as con:
            fila_ren = con.execute(
                "SELECT nombre, config_cifrada FROM canales_config WHERE id = %s", (cfg_id,)
            ).fetchone()
            historial_despues = con.execute(
                "SELECT count(*) FROM correo_mensajes WHERE config_id = %s", (cfg_id,)
            ).fetchone()[0]
        revisar(
            fila_ren is not None and fila_ren[0] == NOMBRE_RENOMBRADO
            and json.loads(_descifrar(fila_ren[1])).get("password") == "Secreto-IMAP-2026",
            "el buzón renombrado conserva la contraseña cifrada",
        )
        revisar(
            historial_antes == 5 and historial_despues == historial_antes,
            "el buzón renombrado conserva el historial de correo_mensajes",
        )
        r_otro = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "tipo": "imap",
                "nombre": "Buzón ocupado",
                "config": {**config_imap, "usuario": "otro@empresa.mx", "mapeo": None},
            },
            headers=cab(tok_admin),
        )
        revisar(r_otro.status_code == 200, "se crea un segundo buzón para probar el nombre ocupado")
        r_choque = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "id": cfg_id,
                "tipo": "imap",
                "nombre": "Buzón ocupado",
                "config": config_conservar,
                "conservar_password": True,
            },
            headers=cab(tok_admin),
        )
        revisar(r_choque.status_code == 409 and "nombre" in r_choque.text.lower(), "renombrar a un nombre existente responde 409")
        configs_final = cliente.get("/api/v1/canales/configuracion", headers=cab(tok_admin)).json()["configuraciones"]
        ren_final = next(c for c in configs_final if c["id"] == cfg_id)
        revisar(ren_final["nombre"] == NOMBRE_RENOMBRADO, "el 409 no cambia el nombre del buzón original")
        cliente.delete(f"/api/v1/canales/configuracion/{r_otro.json()['configuracion']['id']}", headers=cab(tok_admin))

        print("Editar un buzón inactivo no lo reactiva")
        with psycopg.connect(dsn) as con:
            con.execute("UPDATE canales_config SET activo = false WHERE id = %s", (cfg_id,))
        r_inactivo = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "id": cfg_id,
                "tipo": "imap",
                "nombre": NOMBRE_RENOMBRADO,
                "config": {**config_conservar, "remitentes_permitidos": ["proveedor.mx"]},
                "conservar_password": True,
            },
            headers=cab(tok_admin),
        )
        revisar(
            r_inactivo.status_code == 200 and r_inactivo.json()["configuracion"]["activo"] is False,
            "editar un buzón inactivo lo deja inactivo",
        )
        with psycopg.connect(dsn) as con:
            activo_db = con.execute("SELECT activo FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0]
        revisar(activo_db is False, "la base conserva activo=false tras editar")
        r_activar = cliente.put(
            "/api/v1/canales/configuracion",
            json={
                "id": cfg_id,
                "tipo": "imap",
                "nombre": NOMBRE_RENOMBRADO,
                "config": {**config_conservar, "remitentes_permitidos": ["proveedor.mx"]},
                "conservar_password": True,
                "activo": True,
            },
            headers=cab(tok_admin),
        )
        revisar(
            r_activar.status_code == 200 and r_activar.json()["configuracion"]["activo"] is True,
            "activar el buzón requiere activo=true explícito y funciona",
        )

        config_directa = {**config_imap, "mapeo": None}

        def revisar_directo(buzon_obj):
            with psycopg.connect(dsn, row_factory=dict_row) as con:
                con.execute("SET ROLE rol_app")
                con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                return correo.revisar_buzon(con, tenant_a, cfg_id, config_directa, abrir_buzon=lambda _c: buzon_obj)

        print("I1: commit por mensaje antes de marcar leído")
        class BuzonRollback(BuzonFalso):
            def leer(self, uid: str) -> bytes:
                if uid == "202":
                    raise correo.ErrorCorreo("fallo de red simulado en el segundo mensaje")
                return super().leer(uid)

        buzon_rollback = BuzonRollback({"201": mensaje_mime("facturas@proveedor.mx", "Factura exenta", [("03_exento.xml", xml3, "application", "xml")]), "202": mensaje_mime("facturas@proveedor.mx", "No se alcanza a leer", [("01_pue_correcta.xml", xml1, "application", "xml")])})
        with psycopg.connect(dsn) as con:
            jobs_antes_rb = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND origen = 'correo'", (str(tenant_a),)).fetchone()[0]
        fallo_rb = False
        try:
            revisar_directo(buzon_rollback)
        except correo.ErrorCorreo:
            fallo_rb = True
        with psycopg.connect(dsn) as con:
            jobs_despues_rb = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND origen = 'correo'", (str(tenant_a),)).fetchone()[0]
        revisar(fallo_rb, "el fallo del segundo mensaje se propaga")
        revisar(jobs_despues_rb == jobs_antes_rb + 1 and buzon_rollback.leidos == ["201"], "el primer mensaje quedó confirmado y marcado leído aunque el segundo fallara")
        revisar(buzon_rollback.mensajes["202"][1] is False, "el mensaje que falló sigue sin leer para el reintento")
        r_rb = cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_admin)).json()["mensajes"]
        revisar(
            any(m["asunto"] == "Factura exenta" and m["estado"] == "procesado" for m in r_rb)
            and not any(m["asunto"] == "No se alcanza a leer" for m in r_rb),
            "la bandeja muestra el mensaje confirmado y no el que falló antes de confirmarse",
        )

        print("I2: tamaño antes de descargar")
        class BuzonGrande(BuzonFalso):
            def __init__(self, mensajes):
                super().__init__(mensajes)
                self.leido_llamado = []

            def tamano(self, uid: str):
                return correo._max_bytes_mensaje() + 1

            def leer(self, uid: str) -> bytes:
                self.leido_llamado.append(uid)
                return super().leer(uid)

        buzon_grande = BuzonGrande({"301": mensaje_mime("facturas@proveedor.mx", "Adjunto enorme", [("03_exento.xml", xml3, "application", "xml")])})
        with psycopg.connect(dsn) as con:
            cq_antes = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'mensaje_grande'", (str(tenant_a),)).fetchone()[0]
        res_grande = revisar_directo(buzon_grande)
        with psycopg.connect(dsn) as con:
            cq_despues = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'mensaje_grande'", (str(tenant_a),)).fetchone()[0]
        revisar(buzon_grande.leido_llamado == [] and res_grande["cuarentena"] == 1, "si RFC822.SIZE excede el tope se manda a cuarentena sin descargar el cuerpo")
        revisar(cq_despues == cq_antes + 1 and buzon_grande.leidos == ["301"], "el mensaje grande queda en cuarentena visible y marcado leído")
        r_grande = cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_admin)).json()["mensajes"]
        m_grande = next((m for m in r_grande if m["uid"] == "301"), None)
        revisar(
            m_grande is not None and m_grande["estado"] == "cuarentena" and m_grande["motivo"] == "mensaje_grande",
            "el mensaje que excede el tamaño también queda en la bandeja como cuarentena",
        )

        print("I3: tope de adjuntos por correo")
        os.environ["AUDITORIA_CORREO_MAX_ADJUNTOS"] = "1"
        try:
            buzon_adjuntos = BuzonFalso({"401": mensaje_mime("facturas@proveedor.mx", "Dos XML", [("03_exento.xml", xml3, "application", "xml"), ("02_iva_tasa_invalida.xml", xml2, "application", "xml")])})
            with psycopg.connect(dsn) as con:
                jobs_a = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (str(tenant_a),)).fetchone()[0]
                cq_a = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'demasiados_adjuntos'", (str(tenant_a),)).fetchone()[0]
            res_adj = revisar_directo(buzon_adjuntos)
            with psycopg.connect(dsn) as con:
                jobs_b = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (str(tenant_a),)).fetchone()[0]
                cq_b = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'demasiados_adjuntos'", (str(tenant_a),)).fetchone()[0]
            revisar(res_adj["cuarentena"] == 1 and cq_b == cq_a + 1 and jobs_b == jobs_a and buzon_adjuntos.leidos == ["401"], "un correo con más adjuntos que el tope se rechaza completo y queda en cuarentena")
            r_adj = cliente.get(f"/api/v1/canales/correo/{cfg_id}/mensajes", headers=cab(tok_admin)).json()["mensajes"]
            m_adj = next((m for m in r_adj if m["uid"] == "401"), None)
            revisar(
                m_adj is not None and m_adj["estado"] == "cuarentena" and m_adj["motivo"] == "demasiados_adjuntos",
                "el correo con demasiados adjuntos queda en la bandeja con su motivo",
            )
            buzon_cuerpo_doble = BuzonFalso({"403": mensaje_mime("facturas@proveedor.mx", "Dos XML en el cuerpo", [], cuerpo=xml1.decode("utf-8") + "\n\n" + xml2.decode("utf-8"))})
            with psycopg.connect(dsn) as con:
                jobs_c = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (str(tenant_a),)).fetchone()[0]
                cq_c = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'demasiados_adjuntos'", (str(tenant_a),)).fetchone()[0]
            res_cd = revisar_directo(buzon_cuerpo_doble)
            with psycopg.connect(dsn) as con:
                jobs_d = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion'", (str(tenant_a),)).fetchone()[0]
                cq_d = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'demasiados_adjuntos'", (str(tenant_a),)).fetchone()[0]
            revisar(res_cd["cuarentena"] == 1 and cq_d == cq_c + 1 and jobs_d == jobs_c and buzon_cuerpo_doble.leidos == ["403"], "el tope de archivos también aplica a varios XML en el cuerpo")
        finally:
            os.environ.pop("AUDITORIA_CORREO_MAX_ADJUNTOS", None)

        print("I5: remitente con SPF/DKIM fallido")
        crudo_spoof = mensaje_mime("facturas@proveedor.mx", "Auth", [("03_exento.xml", xml3, "application", "xml")]).replace(
            b"Subject: Auth",
            b"Authentication-Results: mx.google.com; spf=fail smtp.mailfrom=proveedor.mx; dkim=fail\nSubject: Auth",
            1,
        )
        buzon_spoof = BuzonFalso({"402": crudo_spoof})
        with psycopg.connect(dsn) as con:
            cq_sa = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'remitente_no_autenticado'", (str(tenant_a),)).fetchone()[0]
        res_spoof = revisar_directo(buzon_spoof)
        with psycopg.connect(dsn) as con:
            cq_sb = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'remitente_no_autenticado'", (str(tenant_a),)).fetchone()[0]
        revisar(res_spoof["cuarentena"] == 1 and cq_sb == cq_sa + 1 and buzon_spoof.leidos == ["402"], "un From permitido con SPF/DKIM fallido no entra a la cola: va a cuarentena")

        print("Facturas en el cuerpo del correo")
        previos = worker.procesar_todos(tenant_id=str(tenant_a))
        revisar(all(p["estado"] == "terminado" for p in previos), "se vacía la cola previa antes de probar el cuerpo del correo")
        uuid_cuerpo_xml = "55555555-5555-5555-5555-555555555555"
        xml_cuerpo = xml1.replace(UUID1.encode(), uuid_cuerpo_xml.encode())
        uuid_cuerpo_tabla = "66666666-6666-6666-6666-666666666666"
        tabla_cuerpo = (
            "<html><body><p>Estimado cliente, su factura del mes:</p><table>"
            "<tr><th>Folio Fiscal</th><th>RFC emisor</th><th>Nombre emisor</th><th>Fecha de emisión</th><th>Subtotal</th><th>IVA</th><th>Total</th></tr>"
            f"<tr><td>{uuid_cuerpo_tabla}</td><td>{EMISOR}</td><td>{EMISOR_NOMBRE}</td><td>2026-11-20</td><td>1000.00</td><td>160.00</td><td>1160.00</td></tr>"
            "</table><p>Gracias.</p></body></html>"
        )
        spoof_cuerpo = mensaje_mime("facturas@proveedor.mx", "XML en cuerpo sin autenticar", [], cuerpo=xml_cuerpo.decode("utf-8")).replace(
            b"Subject: XML en cuerpo sin autenticar",
            b"Authentication-Results: mx.google.com; spf=fail smtp.mailfrom=proveedor.mx\nSubject: XML en cuerpo sin autenticar",
            1,
        )
        buzon_cuerpo = BuzonFalso({
            "501": mensaje_mime("facturas@proveedor.mx", "XML en el cuerpo", [], cuerpo=xml_cuerpo.decode("utf-8")),
            "502": mensaje_html("facturas@proveedor.mx", "Tabla en el cuerpo", tabla_cuerpo),
            "503": spoof_cuerpo,
        })
        with psycopg.connect(dsn) as con:
            jobs_cb_antes = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND origen = 'correo'", (str(tenant_a),)).fetchone()[0]
            cq_cb_antes = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'remitente_no_autenticado'", (str(tenant_a),)).fetchone()[0]
            ids_trabajos_antes = {str(fila[0]) for fila in con.execute("SELECT id FROM trabajos WHERE tenant_id = %s", (str(tenant_a),)).fetchall()}
            # T1: simula un reloj atrasado; los trabajos nuevos deben encontrarse por id, no por creado_en.
            con.execute("UPDATE trabajos SET creado_en = creado_en + interval '1 hour' WHERE tenant_id = %s", (str(tenant_a),))
        res_cuerpo = revisar_directo(buzon_cuerpo)
        with psycopg.connect(dsn) as con:
            jobs_cb_despues = con.execute("SELECT count(*) FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND origen = 'correo'", (str(tenant_a),)).fetchone()[0]
            cq_cb_despues = con.execute("SELECT count(*) FROM cuarentena_canal WHERE tenant_id = %s AND motivo = 'remitente_no_autenticado'", (str(tenant_a),)).fetchone()[0]
            params_cuerpo = [
                fila[1]
                for fila in con.execute("SELECT id, parametros FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' AND origen = 'correo'", (str(tenant_a),)).fetchall()
                if str(fila[0]) not in ids_trabajos_antes
            ]
        revisar(
            res_cuerpo["mensajes"] == 2 and res_cuerpo["cuerpo"] == 2 and res_cuerpo["encolados"] == 2
            and res_cuerpo["adjuntos"] == 0 and res_cuerpo["cuarentena"] == 1,
            "el XML y la tabla HTML en el cuerpo se interpretan y encolan; el remitente no autenticado va a cuarentena",
        )
        revisar(
            jobs_cb_despues == jobs_cb_antes + 2 and cq_cb_despues == cq_cb_antes + 1 and sorted(buzon_cuerpo.leidos) == ["501", "502", "503"],
            "los dos correos con factura en el cuerpo generan trabajo y el no autenticado se marca leído sin entrar",
        )
        revisar(
            sorted((p.get("nombre_original") or "") for p in params_cuerpo) == ["cuerpo_correo.csv", "cuerpo_correo_1.xml"]
            and all(p.get("mapeo") is None for p in params_cuerpo),
            "los trabajos del cuerpo recuerdan su nombre y no arrastran la plantilla del buzón",
        )
        procesos_cuerpo = worker.procesar_todos(tenant_id=str(tenant_a))
        revisar(len(procesos_cuerpo) == 2 and all(p["estado"] == "terminado" for p in procesos_cuerpo), "el worker procesa las dos facturas del cuerpo")
        bandeja = cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()
        uuids_cuerpo = {f["uuid_cfdi"] for f in bandeja["facturas"]}
        revisar(
            {uuid_cuerpo_xml, uuid_cuerpo_tabla} <= uuids_cuerpo and bandeja["total"] == 6,
            "la factura del XML en el cuerpo y la de la tabla quedan auditadas en la bandeja",
        )
        uuid_cuerpo_mapeado = "77777777-7777-7777-7777-777777777777"
        tabla_mapeada_cuerpo = (
            "<table><tr><th>UUID Factura</th><th>RFC del Proveedor</th><th>Nombre del Proveedor</th>"
            "<th>Fecha Emitida</th><th>Monto Base</th><th>IVA Causado</th><th>Gran Importe</th></tr>"
            f"<tr><td>{uuid_cuerpo_mapeado}</td><td>{EMISOR}</td><td>{EMISOR_NOMBRE}</td><td>20/11/2026</td><td>1000.00</td><td>160.00</td><td>1160.00</td></tr></table>"
        )
        config_con_mapeo = {**config_directa, "mapeo": NOMBRE_MAPEO}
        with psycopg.connect(dsn, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            res_mapeado = correo.revisar_buzon(
                con, tenant_a, cfg_id, config_con_mapeo,
                abrir_buzon=lambda _c: BuzonFalso({"504": mensaje_html("facturas@proveedor.mx", "Tabla con plantilla", tabla_mapeada_cuerpo)}),
            )
        revisar(
            res_mapeado["cuerpo"] == 1 and res_mapeado["encolados"] == 1 and res_mapeado["cuarentena"] == 0,
            "una tabla del cuerpo con encabezados personalizados se interpreta con la plantilla de mapeo del buzón",
        )
        procesos_mapeado = worker.procesar_todos(tenant_id=str(tenant_a))
        revisar(len(procesos_mapeado) == 1 and procesos_mapeado[0]["estado"] == "terminado", "el worker procesa la factura de la tabla mapeada")
        bandeja = cliente.get("/api/v1/facturas", headers=cab(tok_admin)).json()
        revisar(uuid_cuerpo_mapeado in {f["uuid_cfdi"] for f in bandeja["facturas"]} and bandeja["total"] == 7, "la tabla mapeada del cuerpo queda auditada como una factura más")

        print("El almacén de originales falla a mitad de la revisión")
        import almacen

        def factura(n: int) -> bytes:
            return xml1.replace(UUID1.encode(), f"88888888-8888-8888-8888-88888888888{n}".encode())

        buzon_caido = BuzonFalso({
            "601": mensaje_mime("facturas@proveedor.mx", "Antes del corte", [("uno.xml", factura(1), "application", "xml")]),
            "602": mensaje_mime("facturas@proveedor.mx", "Durante el corte", [("dos.xml", factura(2), "application", "xml"), ("tres.xml", factura(3), "application", "xml")]),
            "603": mensaje_mime("facturas@proveedor.mx", "Después del corte", [("cuatro.xml", factura(4), "application", "xml")]),
        })
        correo.abrir_buzon_imap = lambda _c: buzon_caido
        guardar_real = almacen.guardar

        def guardar_con_corte(tenant, trabajo, nombre, datos):
            if nombre == "tres.xml":
                raise almacen.ErrorAlmacen("El almacén de originales no responde (respuesta 503); inténtalo en unos segundos.")
            return guardar_real(tenant, trabajo, nombre, datos)

        def importaciones() -> list[str]:
            with psycopg.connect(dsn) as con:
                return sorted(f[0] for f in con.execute(
                    "SELECT parametros->>'nombre_original' FROM trabajos WHERE tenant_id = %s AND tipo = 'importacion' "
                    "AND parametros->>'mensaje_uid' IN ('601', '602', '603')", (str(tenant_a),)).fetchall())

        def trabajo_correo() -> tuple:
            with psycopg.connect(dsn) as con:
                return con.execute("SELECT estado, error, intentos FROM trabajos WHERE id = %s", (rev_caido,)).fetchone()

        r_activo = cliente.put("/api/v1/canales/configuracion", json={"id": cfg_id, "tipo": "imap", "nombre": NOMBRE_RENOMBRADO, "config": {**config_imap, "mapeo": None}, "activo": True}, headers=cab(tok_admin))
        rev_caido = cliente.post(f"/api/v1/canales/correo/{cfg_id}/revisar", headers=cab(tok_admin)).json()["trabajo"]["id"]
        almacen.guardar = guardar_con_corte
        try:
            res_caido = worker.procesar_trabajo(worker.reclamar_trabajo(tenant_id=str(tenant_a)))
        finally:
            almacen.guardar = guardar_real
        estado_caido, error_caido, intentos_caido = trabajo_correo()
        revisar(r_activo.status_code == 200 and importaciones() == ["uno.xml"] and buzon_caido.leidos == ["601"],
                "con el almacén caído se conserva lo confirmado y el mensaje interrumpido no deja trabajos ni se marca leído")
        revisar(res_caido["estado"] == "pendiente" and estado_caido == "pendiente" and intentos_caido == 0,
                f"la revisión queda aplazada, no fallida ({estado_caido})")
        with psycopg.connect(dsn) as con:
            aviso_buzon = con.execute("SELECT ultimo_error FROM canales_config WHERE id = %s", (cfg_id,)).fetchone()[0] or ""
        revisar("almacén de originales no responde" in (error_caido or "") and "siguen sin leer" in aviso_buzon,
                "el motivo nombra al almacén y avisa que los mensajes siguen sin leer")
        with psycopg.connect(dsn) as con:
            espera_caido = con.execute("SELECT (parametros->>'no_antes_de')::timestamptz > now() FROM trabajos WHERE id = %s", (rev_caido,)).fetchone()[0]
            con.execute("UPDATE trabajos SET estado = 'terminado' WHERE tenant_id = %s AND tipo = 'importacion' AND estado = 'pendiente'", (str(tenant_a),))
        revisar(bool(espera_caido) and worker.reclamar_trabajo(tenant_id=str(tenant_a)) is None, "no se vuelve a intentar de inmediato")
        with psycopg.connect(dsn) as con:
            con.execute("UPDATE trabajos SET parametros = parametros || jsonb_build_object('no_antes_de', now() - interval '1 second') WHERE id = %s", (rev_caido,))
        trabajo_vuelta = worker.reclamar_trabajo(tenant_id=str(tenant_a))
        res_vuelta = worker.procesar_trabajo(trabajo_vuelta) if trabajo_vuelta else {}
        revisar(res_vuelta.get("estado") == "terminado" and importaciones() == ["cuatro.xml", "dos.xml", "tres.xml", "uno.xml"]
                and sorted(buzon_caido.leidos) == ["601", "602", "603"], "al volver el almacén la misma revisión importa todo una sola vez")

        buzon_disco = BuzonFalso({"604": mensaje_mime("facturas@proveedor.mx", "Disco lleno", [("cinco.xml", factura(5), "application", "xml")])})

        def disco_lleno(*_a):
            raise OSError(28, "No space left on device", "/ruta/interna")

        almacen.guardar = disco_lleno
        error_disco = ""
        try:
            revisar_directo(buzon_disco)
        except correo.ErrorCorreo as error:
            error_disco = str(error)
        finally:
            almacen.guardar = guardar_real
        revisar("siguen sin leer" in error_disco and "/ruta/interna" not in error_disco and not buzon_disco.leidos,
                "con el disco lleno también se reintenta y el motivo no muestra rutas del servidor")
    finally:
        correo.abrir_buzon_imap = original_fabrica
        limpiar()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    probar_unidad()
    print()
    probar_con_base()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        return 1
    print("Todas las pruebas de correo pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
