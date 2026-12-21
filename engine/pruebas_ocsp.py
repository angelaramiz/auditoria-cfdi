"""Pruebas de revocación de certificados por OCSP (sin base de datos ni red).

Genera una CA y certificados de prueba, construye respuestas OCSP firmadas
(por la CA o por un respondedor delegado) y verifica que ``ocsp.py`` acepte
solo respuestas auténticas y vigentes. También prueba el hecho
``revocacion_certificado`` de la fuente de verdad y la excepción controlada de
``red_segura`` para http público solo en OCSP.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509 import ocsp as xocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID

sys.stdout.reconfigure(encoding="utf-8")

import ocsp  # noqa: E402
import red_segura  # noqa: E402
import verdad  # noqa: E402

FALLOS: list[str] = []
AHORA = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
URL_OCSP = "http://ocsp.ejemplo.mx/ocsp?token=abc"


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _crear_ca(nombre: str, desde: datetime, hasta: datetime):
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nombre)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(sujeto)
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(desde)
        .not_valid_after(hasta)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(llave, hashes.SHA256())
    )
    return llave, cert


def _crear_hoja(
    ca_llave,
    ca_cert: x509.Certificate,
    nombre: str,
    *,
    prefijo=None,
    ocsp_url: str | None = URL_OCSP,
    responder: bool = False,
    con_eku: bool = True,
):
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nombre)])
    constructor = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(ca_cert.subject)
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(prefijo or (AHORA - timedelta(days=30)))
        .not_valid_after(AHORA + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    if ocsp_url:
        constructor = constructor.add_extension(
            x509.AuthorityInformationAccess(
                [x509.AccessDescription(AuthorityInformationAccessOID.OCSP, x509.UniformResourceIdentifier(ocsp_url))]
            ),
            critical=False,
        )
    if responder and con_eku:
        constructor = constructor.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.OCSP_SIGNING]), critical=False
        )
    return llave, constructor.sign(ca_llave, hashes.SHA256())


def _respuesta(
    hoja: x509.Certificate,
    ca_cert: x509.Certificate,
    ca_llave,
    *,
    estado=xocsp.OCSPCertStatus.GOOD,
    firmante_llave=None,
    firmante_cert: x509.Certificate | None = None,
    this_update: datetime | None = None,
    next_update: datetime | None = None,
    motivo=x509.ReasonFlags.key_compromise,
) -> bytes:
    desde = this_update or (AHORA - timedelta(hours=1))
    hasta = next_update if next_update is not None else (AHORA + timedelta(hours=6))
    constructor = xocsp.OCSPResponseBuilder().add_response(
        cert=hoja,
        issuer=ca_cert,
        algorithm=hashes.SHA1(),
        cert_status=estado,
        this_update=desde,
        next_update=hasta,
        revocation_time=(AHORA - timedelta(days=2)) if estado == xocsp.OCSPCertStatus.REVOKED else None,
        revocation_reason=motivo if estado == xocsp.OCSPCertStatus.REVOKED else None,
    ).responder_id(
        xocsp.OCSPResponderEncoding.HASH,
        firmante_cert if firmante_cert is not None and firmante_cert != ca_cert else ca_cert,
    )
    if firmante_cert is not None:
        constructor = constructor.certificates([firmante_cert])
    firma = constructor.sign(firmante_llave or ca_llave, hashes.SHA256())
    return firma.public_bytes(serialization.Encoding.DER)


def probar_interpretacion() -> None:
    print("Interpretación de respuestas OCSP")
    ca_llave, ca = _crear_ca("AC de Prueba", AHORA - timedelta(days=400), AHORA + timedelta(days=400))
    hoja_llave, hoja = _crear_hoja(ca_llave, ca, "Emisor de Prueba")
    otra_llave, otra = _crear_hoja(ca_llave, ca, "Otro Emisor")
    delegado_llave, delegado = _crear_hoja(ca_llave, ca, "Respondedor OCSP", responder=True)
    sin_eku_llave, sin_eku = _crear_hoja(ca_llave, ca, "Delegado sin EKU", responder=True, con_eku=False)
    ajena_llave, ajena = _crear_ca("CA Ajena", AHORA - timedelta(days=400), AHORA + timedelta(days=400))
    _hoja_ajena_llave, hoja_ajena = _crear_hoja(ajena_llave, ajena, "Hoja de CA Ajena")

    resultado = ocsp.interpretar_respuesta(_respuesta(hoja, ca, ca_llave), hoja, ca, ahora=AHORA, url=URL_OCSP)
    revisar(resultado["estado"] == "vigente" and resultado["firmado_por"] == "emisor", "una respuesta GOOD firmada por la CA da vigente")
    revisar(resultado["url_respondedor"] == "http://ocsp.ejemplo.mx/ocsp", "la evidencia guarda la URL del respondedor sin query")

    resultado = ocsp.interpretar_respuesta(
        _respuesta(hoja, ca, ca_llave, estado=xocsp.OCSPCertStatus.REVOKED), hoja, ca, ahora=AHORA
    )
    revisar(
        resultado["estado"] == "revocado" and resultado["motivo_revocacion"] == "key_compromise" and resultado["revocado_en"],
        "una respuesta REVOKED da revocado con motivo y fecha",
    )
    resultado = ocsp.interpretar_respuesta(
        _respuesta(hoja, ca, ca_llave, estado=xocsp.OCSPCertStatus.UNKNOWN), hoja, ca, ahora=AHORA
    )
    revisar(resultado["estado"] == "desconocido" and resultado.get("motivo"), "una respuesta UNKNOWN da desconocido, sin acusar")

    resultado = ocsp.interpretar_respuesta(
        _respuesta(hoja, ca, ca_llave, firmante_llave=delegado_llave, firmante_cert=delegado), hoja, ca, ahora=AHORA
    )
    revisar(resultado["estado"] == "vigente" and resultado["firmado_por"] == "respondedor_delegado", "acepta un respondedor delegado con EKU OCSPSigning emitido por la CA")
    resultado = ocsp.interpretar_respuesta(
        _respuesta(hoja, ca, ca_llave, firmante_llave=sin_eku_llave, firmante_cert=sin_eku), hoja, ca, ahora=AHORA
    )
    revisar(resultado["estado"] == "no_verificable" and "firma" in resultado["motivo"], "rechaza un respondedor delegado sin EKU OCSPSigning")
    resultado = ocsp.interpretar_respuesta(
        _respuesta(hoja_ajena, ajena, ajena_llave), hoja, ca, ahora=AHORA
    )
    revisar(resultado["estado"] == "no_verificable" and "firma" in resultado["motivo"], "rechaza una respuesta firmada por una llave que no es de la CA")
    resultado = ocsp.interpretar_respuesta(_respuesta(hoja, ca, ca_llave), hoja, ca, ahora=AHORA, url=None)
    revisar(resultado["estado"] == "vigente", "sin URL en la evidencia la respuesta sigue siendo válida")

    revocada_ajena = _respuesta(otra, ca, ca_llave, estado=xocsp.OCSPCertStatus.REVOKED)
    resultado = ocsp.interpretar_respuesta(revocada_ajena, hoja, ca, ahora=AHORA)
    revisar(resultado["estado"] == "no_verificable" and "serie" in resultado["motivo"], "rechaza una respuesta de otro número de serie")

    vencida = _respuesta(hoja, ca, ca_llave, this_update=AHORA - timedelta(hours=3), next_update=AHORA - timedelta(hours=1))
    resultado = ocsp.interpretar_respuesta(vencida, hoja, ca, ahora=AHORA)
    revisar(resultado["estado"] == "no_verificable" and "vencida" in resultado["motivo"], "rechaza una respuesta con nextUpdate vencido")

    no_autorizada = xocsp.OCSPResponseBuilder.build_unsuccessful(xocsp.OCSPResponseStatus.UNAUTHORIZED).public_bytes(serialization.Encoding.DER)
    resultado = ocsp.interpretar_respuesta(no_autorizada, hoja, ca, ahora=AHORA)
    revisar(resultado["estado"] == "no_verificable" and "UNAUTHORIZED" in resultado["motivo"], "una respuesta no exitosa queda no verificable")

    resultado = ocsp.interpretar_respuesta(b"esto no es una respuesta ocsp", hoja, ca, ahora=AHORA)
    revisar(resultado["estado"] == "no_verificable", "una respuesta ilegible queda no verificable")


def probar_consulta() -> None:
    print("Consulta al respondedor y caché")
    ocsp._CACHE.clear()
    ca_llave, ca = _crear_ca("AC de Prueba", AHORA - timedelta(days=400), AHORA + timedelta(days=400))
    hoja_llave, hoja = _crear_hoja(ca_llave, ca, "Emisor de Prueba")
    _sin_llave, sin_aia = _crear_hoja(ca_llave, ca, "Sin AIA", ocsp_url=None)
    respuesta_good = _respuesta(hoja, ca, ca_llave)
    llamadas: list[tuple[str, bytes]] = []

    def transporte_ok(url, peticion_der):
        llamadas.append((url, peticion_der))
        return respuesta_good

    resultado = ocsp.consultar_revocacion(hoja, ca, transporte=transporte_ok, ahora=AHORA)
    revisar(resultado["estado"] == "vigente" and len(llamadas) == 1 and llamadas[0][0] == URL_OCSP, "consulta la URL OCSP del certificado")
    peticion = xocsp.load_der_ocsp_request(llamadas[0][1])
    revisar(int(peticion.serial_number) == int(hoja.serial_number), "la petición OCSP lleva el número de serie del certificado")
    ocsp.consultar_revocacion(hoja, ca, transporte=transporte_ok, ahora=AHORA)
    revisar(len(llamadas) == 1, "la segunda consulta usa la caché y no vuelve a llamar al respondedor")
    ocsp.consultar_revocacion(hoja, ca, transporte=transporte_ok, ahora=AHORA, usar_cache=False)
    revisar(len(llamadas) == 2, "con usar_cache=False se consulta de nuevo")

    resultado = ocsp.consultar_revocacion(sin_aia, ca, transporte=transporte_ok, ahora=AHORA, usar_cache=False)
    revisar(resultado["estado"] == "no_verificable" and "URL OCSP" in resultado["motivo"], "un certificado sin extensión AIA queda no verificable")
    resultado = ocsp.consultar_revocacion(sin_aia, None, transporte=transporte_ok, ahora=AHORA, usar_cache=False)
    revisar(resultado["estado"] == "no_verificable" and "autoridad emisora" in resultado["motivo"], "sin la CA emisora cargada queda no verificable")

    def transporte_caido(_url, _peticion):
        raise ValueError("sin conexión con el respondedor")

    resultado = ocsp.consultar_revocacion(hoja, ca, transporte=transporte_caido, ahora=AHORA, usar_cache=False)
    revisar(resultado["estado"] == "no_verificable" and "sin conexión" in resultado["motivo"], "si el respondedor no responde queda no verificable, sin acusar")


def probar_red_y_verdad() -> None:
    print("Red y hecho de la fuente de verdad")
    original = red_segura.resolver_direcciones

    def resolver(host, puerto, *, permitir_local=None):
        if host == "ocsp.ejemplo.mx":
            return ["93.184.216.34"]
        return original(host, puerto, permitir_local=permitir_local)

    red_segura.resolver_direcciones = resolver
    try:
        datos = red_segura.validar_url_publica("http://ocsp.ejemplo.mx/ocsp", exigir_https=False, permitir_http_publico=True)
        revisar(datos["esquema"] == "http" and datos["ips"] == ["93.184.216.34"], "red_segura permite http público para OCSP solo con la bandera explícita")
        try:
            red_segura.validar_url_publica("http://ocsp.ejemplo.mx/ocsp", exigir_https=False)
            revisar(False, "sin la bandera, http público se sigue rechazando")
        except red_segura.ErrorRed:
            revisar(True, "sin la bandera, http público se sigue rechazando")
        try:
            red_segura.validar_url_publica("http://10.0.0.9/ocsp", exigir_https=False, permitir_http_publico=True)
            revisar(False, "la bandera de OCSP nunca permite IPs privadas")
        except red_segura.ErrorRed:
            revisar(True, "la bandera de OCSP nunca permite IPs privadas")
    finally:
        red_segura.resolver_direcciones = original

    ca_llave, ca = _crear_ca("AC de Prueba", AHORA - timedelta(days=400), AHORA + timedelta(days=400))
    _hoja_llave, hoja = _crear_hoja(ca_llave, ca, "Emisor de Prueba")
    datos_xml = (
        '<?xml version="1.0" encoding="UTF-8"?><cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" '
        f'Certificado="{base64.b64encode(hoja.public_bytes(serialization.Encoding.DER)).decode("ascii")}"/>'
    ).encode("utf-8")
    previo = os.environ.get("AUDITORIA_OCSP")
    previa_consulta = ocsp.consultar_revocacion
    try:
        os.environ.pop("AUDITORIA_OCSP", None)
        revisar(verdad._hecho_revocacion({"uuid_cfdi": "x"}, datos_xml, AHORA) is None, "sin AUDITORIA_OCSP no se agrega el hecho de revocación")
        os.environ["AUDITORIA_OCSP"] = "1"

        ocsp.consultar_revocacion = lambda *a, **k: {"estado": "vigente", "producido_en": "2026-12-21T11:00:00+00:00"}
        hecho = verdad._hecho_revocacion({"uuid_cfdi": "x"}, datos_xml, AHORA)
        revisar(hecho["clave"] == "revocacion_certificado" and hecho["veredicto"] == "confirmado" and hecho["autoridad"] == "ocsp", "OCSP vigente agrega el hecho confirmado con autoridad ocsp")

        ocsp.consultar_revocacion = lambda *a, **k: {"estado": "revocado", "revocado_en": "2026-12-19T00:00:00+00:00", "motivo_revocacion": "key_compromise"}
        hecho = verdad._hecho_revocacion({"uuid_cfdi": "x"}, datos_xml, AHORA)
        revisar(hecho["veredicto"] == "contradicho" and hecho["causante"] == "emisor" and "revocado" in hecho["motivo"], "OCSP revocado contradice el certificado con causante emisor")

        ocsp.consultar_revocacion = lambda *a, **k: {"estado": "no_verificable", "motivo": "El respondedor OCSP respondió UNAUTHORIZED."}
        hecho = verdad._hecho_revocacion({"uuid_cfdi": "x"}, datos_xml, AHORA)
        revisar(hecho["veredicto"] == "no_verificable" and hecho["causante"] == "dato_faltante", "OCSP no disponible queda como dato faltante, no contradicción")

        hecho = verdad._hecho_revocacion({"uuid_cfdi": "x"}, b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"/>', AHORA)
        revisar(hecho["veredicto"] == "no_verificable" and "certificado" in hecho["motivo"].lower(), "sin certificado legible el hecho queda no verificable")
    finally:
        ocsp.consultar_revocacion = previa_consulta
        if previo is None:
            os.environ.pop("AUDITORIA_OCSP", None)
        else:
            os.environ["AUDITORIA_OCSP"] = previo
        ocsp._CACHE.clear()


def main() -> int:
    probar_interpretacion()
    print()
    probar_consulta()
    print()
    probar_red_y_verdad()
    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print("  -", fallo)
        return 1
    print("Todas las pruebas de OCSP pasan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
