"""Pruebas de la descarga masiva directa del SAT con e.firma (sin red real).

Nivel 1, sin base de datos:
- carga de la e.firma (.cer/.key con contraseña), validación de pareja, RFC,
  vigencia y paquete JSON para la bóveda;
- transporte HTTP falso que verifica las firmas XMLDSig (RSA-SHA1) de
  autenticación, solicitud, verificación, descarga y consulta de estatus;
- solicitar emitidas y recibidas del mes, verificar en proceso/terminada y
  descargar paquetes en base64;
- consulta de estatus vigente, cancelado y no encontrado;
- rechazos del SAT, estados 4/5/6, error 5004 sin paquetes, fallas de red y
  renovación del token cuando el SAT responde 401.

Nivel 2, con PostgreSQL y la API (sin llamar al SAT):
- la e.firma empaquetada se guarda cifrada en la bóveda y la fábrica en modo
  ``sat`` la carga para la empresa correcta;
- sin e.firma en la bóveda, la API responde 503 con explicación;
- una empresa con e.firma puede crear su solicitud (queda pendiente para el
  worker) y el modo se reporta como ``sat``;
- la descarga automática mensual solo encola empresas con e.firma.

    python pruebas_sat_directo.py
"""

from __future__ import annotations

import base64
import hashlib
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
from decimal import Decimal

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from lxml import etree

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent.parent
FIX = pathlib.Path(__file__).resolve().parent / "fixtures_cfdi"
FALLOS: list[str] = []

RFC_PRUEBA = "SAD850101AB1"
RFC_SIN_FIEL = "SAJ850101CD2"
UUID_PRUEBA = "11111111-1111-1111-1111-111111111111"
PWD = "Clave-SAT-Directo-2026"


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


def _generar_fiel(rfc: str = RFC_PRUEBA, password: str = "clave-fiel",
                  desde: timedelta = timedelta(days=-1), hasta: timedelta = timedelta(days=365)):
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "EMPRESA DE PRUEBA SA DE CV"),
        x509.NameAttribute(NameOID.SERIAL_NUMBER, rfc),
    ])
    ahora = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(sujeto)
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora + desde)
        .not_valid_after(ahora + hasta)
        .sign(llave, hashes.SHA256())
    )
    cer = cert.public_bytes(serialization.Encoding.DER)
    key = llave.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password.encode("utf-8")),
    )
    return cer, key, cert


def _localname(elemento) -> str:
    return etree.QName(elemento).localname


def _c14n(elemento, *, exclusiva: bool) -> bytes:
    return etree.tostring(elemento, method="c14n", exclusive=exclusiva)


def _verificar_firma_autenticacion(cuerpo: bytes, certificado) -> None:
    raiz = etree.fromstring(cuerpo)
    timestamp = next(e for e in raiz.iter() if _localname(e) == "Timestamp")
    digest = next(e for e in raiz.iter() if _localname(e) == "DigestValue")
    signed_info = next(e for e in raiz.iter() if _localname(e) == "SignedInfo")
    firma = next(e for e in raiz.iter() if _localname(e) == "SignatureValue")
    esperado = base64.b64encode(hashlib.sha1(_c14n(timestamp, exclusiva=True)).digest()).decode()
    assert digest.text == esperado, "digest de Timestamp no coincide"
    token = next(e for e in raiz.iter() if _localname(e) == "BinarySecurityToken")
    assert token.text and "BEGIN" not in token.text, "BinarySecurityToken debe ser base64 del .cer"
    certificado.public_key().verify(
        base64.b64decode(firma.text), _c14n(signed_info, exclusiva=True),
        padding.PKCS1v15(), hashes.SHA1(),
    )


def _verificar_firma_operacion(cuerpo: bytes, certificado) -> None:
    raiz = etree.fromstring(cuerpo)
    signed_info = next(e for e in raiz.iter() if _localname(e) == "SignedInfo")
    digest = next(e for e in raiz.iter() if _localname(e) == "DigestValue")
    firma = next(e for e in raiz.iter() if _localname(e) == "SignatureValue")
    # La transformada enveloped-signature quita Signature antes de calcular el digest.
    copia = etree.fromstring(cuerpo)
    for elemento in list(copia.iter()):
        if _localname(elemento) == "Signature":
            elemento.getparent().remove(elemento)
    body = next(e for e in copia.iter() if _localname(e) == "Body")
    operacion = list(body)[0]
    esperado = base64.b64encode(hashlib.sha1(_c14n(operacion, exclusiva=False)).digest()).decode()
    assert digest.text == esperado, "digest de la operación no coincide"
    certificado.public_key().verify(
        base64.b64decode(firma.text), _c14n(signed_info, exclusiva=False),
        padding.PKCS1v15(), hashes.SHA1(),
    )


def _respuesta_soap(cuerpo: str, encabezado: str = "") -> bytes:
    return (
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:u="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        f"<s:Header>{encabezado}</s:Header><s:Body>{cuerpo}</s:Body></s:Envelope>"
    ).encode("utf-8")


def _respuesta_auth(token: str, expira: datetime) -> bytes:
    encabezado = (
        '<o:Security xmlns:o="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        "<u:Timestamp><u:Created>2027-01-01T00:00:00.000Z</u:Created>"
        f"<u:Expires>{expira.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}</u:Expires></u:Timestamp></o:Security>"
    )
    cuerpo = (
        '<AutenticaResponse xmlns="http://DescargaMasivaTerceros.gob.mx">'
        f"<AutenticaResult>{token}</AutenticaResult></AutenticaResponse>"
    )
    return _respuesta_soap(cuerpo, encabezado)


class SatFalso:
    """Transporte HTTP falso que valida firmas y simula respuestas del SAT."""

    def __init__(self, certificado):
        self.certificado = certificado
        self.llamadas: list[dict] = []
        self.auth = 0
        self.verificaciones = 0
        self.estados_verifica = [2, 3]
        self.paquetes = {"PKG-1": b"paquete-uno", "PKG-2": b"paquete-dos"}
        self.resultado_solicitud: dict | None = None
        self.resultado_verifica: dict | None = None
        self.resultado_descarga: dict | None = None
        self.consulta = {
            "CodigoEstatus": "S - Comprobante obtenido satisfactoriamente.",
            "EsCancelable": "Cancelable con aceptación",
            "Estado": "Vigente",
            "EstatusCancelacion": "",
        }
        self.forzar: dict[str, object] = {}
        self.token_rechazado_una_vez = False

    def __call__(self, url, contenido, cabeceras, timeout, verificar_tls):
        self.llamadas.append({"url": url, "cuerpo": contenido, "cabeceras": dict(cabeceras)})
        from sat_directo import RespuestaHttp
        if url in self.forzar:
            forzado = self.forzar[url]
            if callable(forzado):
                return forzado(contenido, cabeceras)
            return forzado
        if url.endswith("/Autenticacion.svc"):
            _verificar_firma_autenticacion(contenido, self.certificado)
            self.auth += 1
            expira = datetime.now(timezone.utc) + timedelta(minutes=5)
            return RespuestaHttp(200, _respuesta_auth(f"TOKEN-{self.auth}", expira))
        if not url.endswith("/ConsultaCFDIService.svc"):
            if self.token_rechazado_una_vez:
                self.token_rechazado_una_vez = False
                return RespuestaHttp(401, b"token rechazado")
            if cabeceras.get("Authorization") != f'WRAP access_token="TOKEN-{self.auth}"':
                return RespuestaHttp(401, b"token invalido")
        if url.endswith("/SolicitaDescargaService.svc"):
            _verificar_firma_operacion(contenido, self.certificado)
            raiz = etree.fromstring(contenido)
            operacion = next(e for e in raiz.iter() if _localname(e) in ("SolicitaDescargaEmitidos", "SolicitaDescargaRecibidos"))
            nombre = _localname(operacion)
            atributos = {"IdSolicitud": "SOL-1", "RfcSolicitante": RFC_PRUEBA, "CodEstatus": "5000", "Mensaje": "Solicitud Aceptada"}
            if self.resultado_solicitud is not None:
                atributos = self.resultado_solicitud
            attrs = " ".join(f'{k}="{v}"' for k, v in atributos.items() if v is not None)
            cuerpo = (
                f'<{nombre}Response xmlns="http://DescargaMasivaTerceros.sat.gob.mx">'
                f"<{nombre}Result {attrs}/></{nombre}Response>"
            )
            return RespuestaHttp(200, _respuesta_soap(cuerpo))
        if url.endswith("/VerificaSolicitudDescargaService.svc"):
            _verificar_firma_operacion(contenido, self.certificado)
            self.verificaciones += 1
            estado = self.estados_verifica.pop(0) if len(self.estados_verifica) > 1 else self.estados_verifica[0]
            atributos = {
                "CodEstatus": "5000", "Mensaje": "Solicitud en proceso", "EstadoSolicitud": str(estado),
                "CodigoEstadoSolicitud": "5001", "NumeroCFDIs": "0",
            }
            paquetes: list[str] = []
            if estado == 3:
                atributos.update({"Mensaje": "Solicitud terminada", "CodigoEstadoSolicitud": "5000", "NumeroCFDIs": "2"})
                paquetes = list(self.paquetes.keys())
            if estado == 4:
                atributos.update({"Mensaje": "Error al procesar", "CodigoEstadoSolicitud": "5000"})
            if estado == 5:
                atributos.update({"Mensaje": "Solicitud rechazada", "CodigoEstadoSolicitud": "5002"})
            if estado == 6:
                atributos.update({"Mensaje": "Solicitud vencida", "CodigoEstadoSolicitud": "5000"})
            ids = ""
            if self.resultado_verifica is not None:
                atributos = {**atributos, **self.resultado_verifica}
                paquetes = list(atributos.pop("_paquetes", paquetes))
            attrs = " ".join(f'{k}="{v}"' for k, v in atributos.items() if v is not None)
            for pid in paquetes:
                ids += f"<IdsPaquetes>{pid}</IdsPaquetes>"
            cuerpo = (
                '<VerificaSolicitudDescargaResponse xmlns="http://DescargaMasivaTerceros.sat.gob.mx">'
                f'<VerificaSolicitudDescargaResult {attrs}>{ids}</VerificaSolicitudDescargaResult>'
                "</VerificaSolicitudDescargaResponse>"
            )
            return RespuestaHttp(200, _respuesta_soap(cuerpo))
        if url.endswith("/DescargaMasivaService.svc"):
            _verificar_firma_operacion(contenido, self.certificado)
            raiz = etree.fromstring(contenido)
            peticion = next(e for e in raiz.iter() if _localname(e) == "peticionDescarga")
            pid = peticion.get("IdPaquete", "")
            codigo, mensaje = "5000", "Paquete descargado"
            if self.resultado_descarga is not None:
                codigo = self.resultado_descarga.get("CodEstatus", codigo)
                mensaje = self.resultado_descarga.get("Mensaje", mensaje)
            datos = self.paquetes.get(pid, b"")
            encabezado = (
                '<h:respuesta xmlns:h="http://DescargaMasivaTerceros.sat.gob.mx" '
                f'CodEstatus="{codigo}" Mensaje="{mensaje}"/>'
            )
            cuerpo = (
                '<RespuestaDescargaMasivaTercerosSalida xmlns="http://DescargaMasivaTerceros.sat.gob.mx">'
                f"<Paquete>{base64.b64encode(datos).decode('ascii')}</Paquete>"
                "</RespuestaDescargaMasivaTercerosSalida>"
            )
            return RespuestaHttp(200, _respuesta_soap(cuerpo, encabezado))
        if url.endswith("/ConsultaCFDIService.svc"):
            c = self.consulta
            cuerpo = (
                '<ConsultaResponse xmlns="http://tempuri.org/"><ConsultaResult '
                'xmlns:a="http://schemas.datacontract.org/2004/07/Sat.Cfdi.Negocio.ConsultaCfdi.Servicio" '
                'xmlns:i="http://www.w3.org/2001/XMLSchema-instance">'
                f"<a:CodigoEstatus>{c['CodigoEstatus']}</a:CodigoEstatus>"
                f"<a:EsCancelable>{c['EsCancelable']}</a:EsCancelable>"
                f"<a:Estado>{c['Estado']}</a:Estado>"
                f"<a:EstatusCancelacion>{c['EstatusCancelacion']}</a:EstatusCancelacion>"
                "</ConsultaResult></ConsultaResponse>"
            )
            return RespuestaHttp(200, _respuesta_soap(cuerpo))
        raise AssertionError(f"URL inesperada en el SAT falso: {url}")


def probar_unidad() -> None:
    import fiel as F
    import pac
    import sat_directo as sd
    from sat_directo import ProveedorSatDirecto, RespuestaHttp

    print("Carga y validación de la e.firma")
    cer, key, cert = _generar_fiel()
    credencial = F.cargar_fiel(cer, key, "clave-fiel")
    revisar(credencial.rfc == RFC_PRUEBA and credencial.titular == "EMPRESA DE PRUEBA SA DE CV", "lee RFC y titular del certificado")
    revisar(credencial.certificado_base64() == base64.b64encode(cer).decode(), "el certificado va en base64 al sobre")
    revisar(credencial.numero_serie == str(cert.serial_number), "el número de serie es el decimal del certificado")
    empaquetada = F.Fiel.desde_paquete(credencial.a_paquete())
    revisar(empaquetada.rfc == RFC_PRUEBA and empaquetada.certificado_base64() == credencial.certificado_base64(), "el paquete JSON de la bóveda se vuelve a cargar igual")
    try:
        F.cargar_fiel(cer, key, "otra-clave")
        revisar(False, "una contraseña incorrecta se rechaza")
    except F.ErrorFiel as error:
        revisar("contraseña" in str(error), "una contraseña incorrecta se rechaza con explicación")
    cer2, key2, _ = _generar_fiel()
    try:
        F.cargar_fiel(cer2, key, "clave-fiel")
        revisar(False, "una llave de otro certificado se rechaza")
    except F.ErrorFiel as error:
        revisar("no corresponde" in str(error), "una llave de otro certificado se rechaza")
    cer_vencido, key_vencido, _ = _generar_fiel(desde=timedelta(days=-400), hasta=timedelta(days=-1))
    try:
        F.cargar_fiel(cer_vencido, key_vencido, "clave-fiel")
        revisar(False, "una e.firma vencida se rechaza")
    except F.ErrorFiel as error:
        revisar("vencida" in str(error), "una e.firma vencida se rechaza con explicación")
    try:
        F.cargar_fiel(cer, key, "clave-fiel", rfc="NDI150203K21")
        revisar(False, "un RFC que no es del certificado se rechaza")
    except F.ErrorFiel as error:
        revisar("pertenece" in str(error), "un RFC que no es del certificado se rechaza")
    try:
        F.Fiel.desde_paquete(b"no es json")
        revisar(False, "un paquete de bóveda corrupto se rechaza")
    except F.ErrorFiel as error:
        revisar("JSON" in str(error), "un paquete de bóveda corrupto se rechaza")

    print("Solicitudes firmadas y descarga contra el SAT falso")
    falso = SatFalso(cert)
    proveedor = ProveedorSatDirecto(credencial, transporte=falso)
    respuesta = proveedor.solicitar_descarga(RFC_PRUEBA, "emitidas", 2027, 1)
    revisar(respuesta == {"id_solicitud": "SOL-1", "estado": "pendiente", "codigo": "5000", "mensaje": "Solicitud Aceptada"}, "solicita emitidas y devuelve el IdSolicitud pendiente")
    llamada = falso.llamadas[-1]
    revisar(llamada["cabeceras"]["SOAPAction"] == f"{sd.ACCION_SOLICITA}Emitidos" and llamada["cabeceras"]["Authorization"] == 'WRAP access_token="TOKEN-1"', "la solicitud lleva SOAPAction de emitidos y token WRAP")
    revisar(b'FechaInicial="2027-01-01T00:00:00"' in llamada["cuerpo"] and b'FechaFinal="2027-01-31T23:59:59"' in llamada["cuerpo"] and b'RfcEmisor="SAD850101AB1"' in llamada["cuerpo"], "el rango de fechas cubre el mes completo y el RFC emisor")
    revisar(falso.auth == 1 and falso.verificaciones == 0, "la autenticación se hace una vez y se reutiliza el token")

    respuesta = proveedor.solicitar_descarga(RFC_PRUEBA, "recibidas", 2027, 2)
    llamada = falso.llamadas[-1]
    revisar(respuesta["estado"] == "pendiente" and b'RfcReceptor="SAD850101AB1"' in llamada["cuerpo"] and b'FechaFinal="2027-02-28T23:59:59"' in llamada["cuerpo"], "solicita recibidas de febrero de 2027 con el RFC receptor")
    revisar(falso.auth == 1 and llamada["cabeceras"]["SOAPAction"] == f"{sd.ACCION_SOLICITA}Recibidos", "reutiliza el token y usa la operación de recibidas")
    try:
        proveedor.solicitar_descarga("NDI150203K21", "emitidas", 2027, 1)
        revisar(False, "una e.firma de otro RFC no puede pedir la descarga")
    except pac.ErrorPacPermanente as error:
        revisar("e.firma" in str(error) and "NDI150203K21" in str(error), "una e.firma de otro RFC no puede pedir la descarga")

    print("Verificación de la solicitud y descarga de paquetes")
    proceso = proveedor.consultar_solicitud("SOL-1")
    revisar(proceso["estado"] == "en_proceso" and proceso["paquetes"] == [] and proceso["codigo"] == "5001", "la verificación en proceso conserva el código del SAT")
    revisar(b'IdSolicitud="SOL-1"' in falso.llamadas[-1]["cuerpo"] and falso.llamadas[-1]["cabeceras"]["SOAPAction"] == sd.ACCION_VERIFICA, "la verificación firma IdSolicitud y RFC solicitante")
    terminada = proveedor.consultar_solicitud("SOL-1")
    revisar(terminada["estado"] == "terminada" and [p["id"] for p in terminada["paquetes"]] == ["PKG-1", "PKG-2"], "la solicitud terminada devuelve los paquetes del SAT")
    zip_bytes = b"PK\x03\x04contenido-de-prueba"
    falso.paquetes["PKG-1"] = zip_bytes
    datos = proveedor.descargar_paquete("SOL-1", "PKG-1")
    revisar(datos == zip_bytes, "descarga el paquete y decodifica el base64 del SAT")
    llamada = falso.llamadas[-1]
    revisar(b'IdPaquete="PKG-1"' in llamada["cuerpo"] and b'RfcSolicitante="SAD850101AB1"' in llamada["cuerpo"] and llamada["cabeceras"]["SOAPAction"] == sd.ACCION_DESCARGA, "la descarga firma IdPaquete y RFC solicitante")

    print("Estados de verificación: rechazada, vencida, error y sin información")
    falso.estados_verifica = [5]
    falso.verificaciones = 0
    rechazada = proveedor.consultar_solicitud("SOL-1")
    revisar(rechazada["estado"] == "rechazada" and rechazada["codigo"] == "5002", "EstadoSolicitud 5 se traduce a rechazada con su código")
    falso.estados_verifica = [6]
    vencida = proveedor.consultar_solicitud("SOL-1")
    revisar(vencida["estado"] == "vencida", "EstadoSolicitud 6 se traduce a vencida")
    falso.estados_verifica = [4]
    try:
        proveedor.consultar_solicitud("SOL-1")
        revisar(False, "EstadoSolicitud 4 se reporta como error permanente")
    except pac.ErrorPacPermanente as error:
        revisar("error" in str(error).lower(), "EstadoSolicitud 4 se reporta como error permanente con el mensaje del SAT")
    falso.estados_verifica = [2]
    falso.resultado_verifica = {
        "EstadoSolicitud": "3", "CodigoEstadoSolicitud": "5004", "Mensaje": "No se encontró información",
        "CodEstatus": "5000", "NumeroCFDIs": "0", "_paquetes": [],
    }
    sin_info = proveedor.consultar_solicitud("SOL-1")
    revisar(sin_info["estado"] == "terminada" and sin_info["paquetes"] == [] and sin_info["codigo"] == "5004", "código 5004 termina sin paquetes y conserva el motivo")
    falso.resultado_verifica = None

    print("Rechazos, fallas y renovación de token")
    falso.resultado_solicitud = {"IdSolicitud": "", "RfcSolicitante": RFC_PRUEBA, "CodEstatus": "5005", "Mensaje": "Solicitud duplicada"}
    rechazo = proveedor.solicitar_descarga(RFC_PRUEBA, "emitidas", 2027, 1)
    revisar(rechazo["estado"] == "rechazada" and rechazo["codigo"] == "5005" and "duplicada" in rechazo["mensaje"], "un CodEstatus 5005 del SAT se devuelve como rechazo visible")
    falso.resultado_solicitud = None
    falso.forzar[sd.URL_SOLICITA] = RespuestaHttp(500, b"error interno")
    try:
        proveedor.solicitar_descarga(RFC_PRUEBA, "emitidas", 2027, 1)
        revisar(False, "un HTTP 500 se considera reintentable")
    except pac.ErrorPacReintentable:
        revisar(True, "un HTTP 500 se considera reintentable")
    falso.forzar[sd.URL_SOLICITA] = RespuestaHttp(400, b"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body><s:Fault><faultstring>XML Mal Formado</faultstring></s:Fault></s:Body></s:Envelope>")
    try:
        proveedor.solicitar_descarga(RFC_PRUEBA, "emitidas", 2027, 1)
        revisar(False, "un SOAP Fault se considera error permanente")
    except pac.ErrorPacPermanente as error:
        revisar("XML Mal Formado" in str(error), "un SOAP Fault se considera error permanente con su mensaje")
    del falso.forzar[sd.URL_SOLICITA]
    falso.forzar[sd.URL_VERIFICA] = lambda contenido, cabeceras: (_ for _ in ()).throw(TimeoutError("sin respuesta"))
    try:
        proveedor.consultar_solicitud("SOL-1")
        revisar(False, "un timeout de red se considera reintentable")
    except pac.ErrorPacReintentable as error:
        revisar("No se pudo conectar" in str(error), "un timeout de red se considera reintentable")
    del falso.forzar[sd.URL_VERIFICA]
    falso.estados_verifica = [2]
    falso.token_rechazado_una_vez = True
    auth_antes = falso.auth
    tras_401 = proveedor.consultar_solicitud("SOL-1")
    revisar(tras_401["estado"] == "en_proceso" and falso.auth == auth_antes + 1, "si el SAT responde 401 se renueva el token y se reintenta una vez")
    revisar(falso.llamadas[-1]["cabeceras"]["Authorization"] == f'WRAP access_token="TOKEN-{falso.auth}"', "el reintento usa el token nuevo")
    falso.resultado_descarga = {"CodEstatus": "5001", "Mensaje": "El paquete no existe"}
    try:
        proveedor.descargar_paquete("SOL-1", "PKG-1")
        revisar(False, "un paquete rechazado por el SAT es error permanente")
    except pac.ErrorPacPermanente as error:
        revisar("5001" in str(error) and "no existe" in str(error), "un paquete rechazado por el SAT es error permanente")
    falso.resultado_descarga = None

    print("Consulta de estatus de un CFDI")
    vigente = proveedor.consultar_estatus(UUID_PRUEBA, RFC_PRUEBA, "NDI150203K21", Decimal("1160.00"))
    revisar(vigente["estado"] == "vigente" and vigente["uuid_cfdi"] == UUID_PRUEBA, "consulta de estatus vigente")
    cuerpo_consulta = falso.llamadas[-1]["cuerpo"]
    revisar(f"?re={RFC_PRUEBA}&rr=NDI150203K21&tt=1160.00&id={UUID_PRUEBA}".encode() in cuerpo_consulta, "la expresión impresa lleva emisor, receptor, total a dos decimales y UUID")
    revisar("Authorization" not in falso.llamadas[-1]["cabeceras"], "la consulta pública de estatus no manda token")
    falso.consulta = {"CodigoEstatus": "S - Comprobante obtenido satisfactoriamente.", "EsCancelable": "Cancelable sin aceptación", "Estado": "Cancelado", "EstatusCancelacion": "Cancelado sin aceptación"}
    cancelado = proveedor.consultar_estatus(UUID_PRUEBA, RFC_PRUEBA, "NDI150203K21", Decimal("1160.00"))
    revisar(cancelado["estado"] == "cancelado" and "Cancelado" in cancelado["mensaje"], "consulta de estatus cancelado")
    falso.consulta = {"CodigoEstatus": "N - 601: La expresión impresa proporcionada no es válida.", "EsCancelable": "", "Estado": "No Encontrado", "EstatusCancelacion": "No Encontrado"}
    no_encontrado = proveedor.consultar_estatus(UUID_PRUEBA, RFC_PRUEBA, "NDI150203K21", Decimal("1160.00"))
    revisar(no_encontrado["estado"] == "no_encontrado" and no_encontrado["codigo"].startswith("N - 601"), "consulta de estatus no encontrado conserva el código del SAT")
    falso.consulta = {"CodigoEstatus": "S - raro", "EsCancelable": "", "Estado": "Raro", "EstatusCancelacion": ""}
    try:
        proveedor.consultar_estatus(UUID_PRUEBA, RFC_PRUEBA, "NDI150203K21", Decimal("1160.00"))
        revisar(False, "un estatus desconocido se rechaza")
    except pac.ErrorPacReintentable:
        revisar(True, "un estatus desconocido se rechaza")

    print("Fábrica en modo sat")
    claves = ("AUDITORIA_PAC_MODO", "AUDITORIA_PAC_SIMULADO_DIR")
    previos = {clave: os.environ.get(clave) for clave in claves}
    try:
        os.environ["AUDITORIA_PAC_MODO"] = "sat"
        revisar(pac.modo_pac() == "sat", "el modo sat se reconoce")
        try:
            pac.proveedor_pac()
            revisar(False, "modo sat sin empresa se rechaza")
        except pac.PacNoConfigurado as error:
            revisar("empresa" in str(error).lower(), "modo sat sin empresa explica que falta la empresa")
    finally:
        for clave, valor in previos.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


def probar_con_base() -> None:
    dsn = _dsn()
    if not dsn:
        print("Falta DATABASE_URL (o .env con POSTGRES_PASSWORD) para las pruebas del SAT directo con base.")
        FALLOS.append("sin base de datos")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_sat_directo_"))
    claves = ("DATABASE_URL", "AUDITORIA_ARCHIVOS", "AUDITORIA_PAC_MODO", "AUDITORIA_PAC_SIMULADO_DIR")
    previos = {clave: os.environ.get(clave) for clave in claves}
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUDITORIA_ARCHIVOS"] = str(tmp / "archivos")

    import psycopg
    from fastapi.testclient import TestClient

    import api_cli
    import pac
    import sat
    from api import aplicacion
    from boveda import boveda
    from sat_directo import ProveedorSatDirecto, URL_AUTH

    cliente = TestClient(aplicacion)

    def limpiar() -> None:
        with psycopg.connect(dsn, autocommit=True) as con:
            con.execute("DELETE FROM tenants WHERE rfc IN (%s, %s)", (RFC_PRUEBA, RFC_SIN_FIEL))

    def login(empresa: str, email: str) -> str:
        respuesta = cliente.post("/api/v1/sesiones", json={"empresa": empresa, "email": email, "password": PWD})
        if respuesta.status_code not in (200, 201):
            raise RuntimeError(f"Login falló para {email}: {respuesta.status_code} {respuesta.text}")
        return respuesta.json()["token"]

    def cab(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    try:
        resultado = subprocess.run(
            [sys.executable, str(RAIZ / "db" / "aplicar.py")],
            env={**os.environ, "DATABASE_URL": dsn},
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if resultado.returncode != 0:
            raise RuntimeError(resultado.stderr or resultado.stdout)
        limpiar()
        id_con = api_cli.crear_empresa("SAT Directo Prueba", RFC_PRUEBA)
        id_sin = api_cli.crear_empresa("SAT Directo Sin Fiel", RFC_SIN_FIEL)
        api_cli.crear_usuario(RFC_PRUEBA, "admin@satdir.mx", "Admin SAT Directo", "administrador", PWD)
        api_cli.crear_usuario(RFC_SIN_FIEL, "admin@satdir.mx", "Admin Sin Fiel", "administrador", PWD)
        os.environ["AUDITORIA_PAC_MODO"] = "sat"
        os.environ.pop("AUDITORIA_PAC_SIMULADO_DIR", None)

        cer, key, _ = _generar_fiel()
        import fiel as F
        credencial = F.cargar_fiel(cer, key, "clave-fiel")
        paquete = credencial.a_paquete()
        cifrado = boveda().cifrar(paquete)
        huella = hashlib.sha256(paquete).hexdigest()
        with psycopg.connect(dsn, autocommit=False) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(id_con),))
            con.execute(
                """
                INSERT INTO secretos_boveda
                    (tenant_id, tipo, nombre, huella_sha256, tamano, contenido_cifrado, metadata)
                VALUES (%s, 'fiel', 'e.firma de prueba', %s, %s, %s, %s::jsonb)
                """,
                (str(id_con), huella, len(paquete), cifrado, json.dumps({"rfc": RFC_PRUEBA})),
            )
            con.commit()

        print("La fábrica en modo sat carga la e.firma de la bóveda")
        proveedor = pac.proveedor_pac(tenant_id=id_con, dsn=dsn)
        revisar(isinstance(proveedor, ProveedorSatDirecto) and proveedor.modo == "sat", "modo sat construye ProveedorSatDirecto")
        revisar(proveedor.fiel.rfc == RFC_PRUEBA and proveedor.urls["auth"] == URL_AUTH, "la e.firma cargada es la de la empresa y apunta a los servicios del SAT")
        try:
            pac.proveedor_pac(tenant_id=id_sin, dsn=dsn)
            revisar(False, "sin e.firma en la bóveda la fábrica falla")
        except pac.PacNoConfigurado as error:
            revisar("e.firma" in str(error), "sin e.firma en la bóveda la fábrica falla con explicación")

        print("API en modo sat: crear solicitud y reportar el modo")
        tok_con = login(RFC_PRUEBA, "admin@satdir.mx")
        tok_sin = login(RFC_SIN_FIEL, "admin@satdir.mx")
        lista = cliente.get("/api/v1/sat/descargas", headers=cab(tok_con))
        revisar(lista.status_code == 200 and lista.json()["pac_modo"] == "sat", "la lista de descargas reporta el modo sat")
        r = cliente.post("/api/v1/sat/descargas", json={"tipo": "recibidas", "anio": 2026, "mes": 11}, headers=cab(tok_con))
        creada = r.json() if r.status_code == 201 else {}
        revisar(r.status_code == 201 and creada.get("solicitud", {}).get("estado") == "pendiente" and creada.get("trabajo_id"), "con e.firma, la API crea la solicitud pendiente y encola el trabajo")
        r_dup = cliente.post("/api/v1/sat/descargas", json={"tipo": "recibidas", "anio": 2026, "mes": 11}, headers=cab(tok_con))
        revisar(r_dup.status_code == 409, "no permite dos descargas activas del mismo tipo y periodo")
        r_sin = cliente.post("/api/v1/sat/descargas", json={"tipo": "recibidas", "anio": 2026, "mes": 11}, headers=cab(tok_sin))
        revisar(r_sin.status_code == 503 and "e.firma" in r_sin.json().get("detail", ""), "sin e.firma en la bóveda, pedir descarga responde 503 con explicación")
        r_est_sin = cliente.post(f"/api/v1/sat/estatus/{UUID_PRUEBA}", headers=cab(tok_sin))
        revisar(r_est_sin.status_code == 503 and "e.firma" in r_est_sin.json().get("detail", ""), "sin e.firma, consultar estatus responde 503")
        r_est_con = cliente.post(f"/api/v1/sat/estatus/{UUID_PRUEBA}", headers=cab(tok_con))
        revisar(r_est_con.status_code == 404, "con e.firma, consultar una factura inexistente responde 404 sin tocar la red")

        print("Descarga automática mensual en modo sat: solo empresas con e.firma")
        with psycopg.connect(dsn, autocommit=True) as con:
            for tenant in (id_con, id_sin):
                con.execute(
                    """
                    INSERT INTO sat_programacion (tenant_id, activa, dia_mes, hora)
                    VALUES (%s, true, 1, '00:00')
                    ON CONFLICT (tenant_id) DO UPDATE SET activa = true, dia_mes = 1, hora = '00:00'
                    """,
                    (str(tenant),),
                )
        creadas = sat.encolar_programadas(dsn=dsn, ahora=datetime(2027, 2, 1, 12, 0, tzinfo=timezone.utc))
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as con:
            de_con = con.execute(
                "SELECT tipo, anio, mes FROM sat_solicitudes WHERE tenant_id = %s AND origen = 'programada' ORDER BY tipo",
                (str(id_con),),
            ).fetchall()
            de_sin = con.execute(
                "SELECT count(*) AS n FROM sat_solicitudes WHERE tenant_id = %s", (str(id_sin),)
            ).fetchone()["n"]
        revisar(creadas >= 2 and {(f["tipo"], f["anio"], f["mes"]) for f in de_con} == {("emitidas", 2027, 1), ("recibidas", 2027, 1)}, "la programación mensual encola emitidas y recibidas de enero 2027 para la empresa con e.firma")
        revisar(de_sin == 0, "la empresa sin e.firma no recibe solicitudes programadas")
    finally:
        limpiar()
        for clave, valor in previos.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor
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
    print("Todas las pruebas de la descarga directa del SAT pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
