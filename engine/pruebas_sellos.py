"""Pruebas de la verificación criptográfica de sellos (sin base de datos).

- Hojas XSLT oficiales y certificados públicos cargados.
- Un CFDI 4.0 real de ejemplo público: la cadena original oficial se reproduce
  y el sello del emisor, su certificado y la cadena de confianza contra las
  autoridades del SAT confirman; el sello del timbre queda pendiente porque el
  certificado de ese PAC no está cargado (no se acusa en falso).
- Un CFDI 4.0 firmado en la prueba con certificados RSA generados: certificado,
  sello del emisor, sello del SAT/PAC y cadena original confirman.
- Alteraciones: cambiar el total invalida el sello del emisor; cambiar el UUID
  del timbre invalida el sello del SAT; un SelloCFD distinto se detecta; un
  certificado vencido, un número de certificado o RFC equivocados contradicen.
- Un timbre de un PAC sin certificado cargado queda no verificable; un
  complemento desconocido no se acusa; los XML de ejemplo con sellos falsos
  quedan no verificables.
- Un CFDI 3.3 firmado en la prueba usa la hoja oficial 3.3: su sello y su
  timbre confirman, alterar el total lo contradice y una versi�n sin cadena
  local (3.2) queda no verificable.
"""

from __future__ import annotations

import base64
import os
import pathlib
import shutil
import sys
import tempfile
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

sys.stdout.reconfigure(encoding="utf-8")
RAIZ = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ))

import sellos  # noqa: E402

FALLOS: list[str] = []
REAL = RAIZ / "fixtures_sellos" / "real_cfdi40_cfdiutils.xml"
NS_CFDI = "http://www.sat.gob.mx/cfd/4"
NS_CFDI33 = "http://www.sat.gob.mx/cfd/3"
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"

PLANTILLA = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" Version="4.0" Serie="A" Folio="2001" Fecha="2025-06-15T10:00:00" FormaPago="03" NoCertificado="{no_cert_cfdi}" Certificado="{certificado}" SubTotal="1000.00" Moneda="MXN" Total="1160.00" TipoDeComprobante="I" Exportacion="01" MetodoPago="PUE" LugarExpedicion="64000" Sello="{sello}">
  <cfdi:Emisor Rfc="{rfc_emisor}" Nombre="NUBE DIGITAL SA DE CV" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="GHA180912Q34" Nombre="GRUPO HALCON SA DE CV" DomicilioFiscalReceptor="64000" RegimenFiscalReceptor="601" UsoCFDI="G03"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="81111500" Cantidad="8" ClaveUnidad="E48" Descripcion="Licencia anual de software de nomina" ValorUnitario="125.00" Importe="1000.00" ObjetoImp="02">
      <cfdi:Impuestos>
        <cfdi:Traslados>
          <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
        </cfdi:Traslados>
      </cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="160.00">
    <cfdi:Traslados>
      <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>{complemento}</cfdi:Complemento>
</cfdi:Comprobante>
"""

PLANTILLA_33 = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/3" xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" Version="3.3" Serie="A" Folio="1001" Fecha="{fecha}" FormaPago="03" NoCertificado="{no_cert_cfdi}" Certificado="{certificado}" SubTotal="1000.00" Moneda="MXN" Total="{total}" TipoDeComprobante="I" MetodoPago="PUE" LugarExpedicion="64000" Sello="{sello}">
  <cfdi:Emisor Rfc="{rfc_emisor}" Nombre="NUBE DIGITAL SA DE CV" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="GHA180912Q34" Nombre="GRUPO HALCON SA DE CV" UsoCFDI="G03"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="81111500" Cantidad="8" ClaveUnidad="E48" Descripcion="Licencia anual de software de nomina" ValorUnitario="125.00" Importe="1000.00">
      <cfdi:Impuestos>
        <cfdi:Traslados>
          <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
        </cfdi:Traslados>
      </cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="160.00">
    <cfdi:Traslados>
      <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>{complemento}</cfdi:Complemento>
</cfdi:Comprobante>
"""


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _crear_par(rfc: str, nombre: str, no_certificado: str, desde: datetime, hasta: datetime):
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name(
        [
            x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, nombre),
            x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{rfc} / CURP000101HDFRRN09"),
            x509.NameAttribute(x509.oid.NameOID.ORGANIZATION_NAME, nombre),
        ]
    )
    certificado = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(sujeto)
        .public_key(llave.public_key())
        .serial_number(int.from_bytes(no_certificado.encode("ascii"), "big"))
        .not_valid_before(desde)
        .not_valid_after(hasta)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(llave, hashes.SHA256())
    )
    return llave, certificado


def _b64_cert(cert: x509.Certificate) -> str:
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")


def _firmar(llave, cadena: str) -> str:
    firma = llave.sign(cadena.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(firma).decode("ascii")


def _fabricar(emisor, pac, *, uuid: str = "abababab-1111-4111-8111-abababababab", fecha: str = "2025-06-15T10:00:00",
              fecha_timbrado: str = "2025-06-15T10:05:00", rfc_emisor: str = "NDI150203K21",
              no_cert_cfdi: str | None = None, no_cert_sat: str = "30001000000500007777",
              cert_emisor=None, cert_sat=None, total: str = "1160.00") -> bytes:
    llave_emisor, cert_emisor = emisor
    llave_pac, cert_sat = pac
    no_cert_cfdi = no_cert_cfdi or sellos.numero_certificado(cert_emisor)
    borrador = PLANTILLA.format(
        no_cert_cfdi=no_cert_cfdi, certificado=_b64_cert(cert_emisor), sello="", rfc_emisor=rfc_emisor,
        complemento="",
    ).replace('Fecha="2025-06-15T10:00:00"', f'Fecha="{fecha}"').replace('Total="1160.00"', f'Total="{total}"')
    cadena_cfdi = sellos.cadena_original_cfdi(borrador.encode("utf-8"))
    sello_emisor = _firmar(llave_emisor, cadena_cfdi)
    sin_timbre = PLANTILLA.format(
        no_cert_cfdi=no_cert_cfdi, certificado=_b64_cert(cert_emisor), sello=sello_emisor, rfc_emisor=rfc_emisor,
        complemento="__TFD__",
    ).replace('Fecha="2025-06-15T10:00:00"', f'Fecha="{fecha}"').replace('Total="1160.00"', f'Total="{total}"')
    raiz = etree.fromstring(sin_timbre.encode("utf-8"))
    tfd = etree.SubElement(raiz.find(f"{{{NS_CFDI}}}Complemento"), f"{{{NS_TFD}}}TimbreFiscalDigital")
    for clave, valor in (
        ("Version", "1.1"), ("UUID", uuid), ("FechaTimbrado", fecha_timbrado), ("RfcProvCertif", "SPR190613I52"),
        ("SelloCFD", sello_emisor), ("NoCertificadoSAT", no_cert_sat), ("SelloSAT", ""),
    ):
        tfd.set(clave, valor)
    cadena_tfd = sellos.cadena_original_tfd(tfd)
    tfd.set("SelloSAT", _firmar(llave_pac, cadena_tfd))
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")


def _fabricar_33(emisor, pac, *, uuid: str = "cdcdcdcd-2222-4222-8222-cdcdcdcdcdcd",
                 fecha: str = "2019-06-15T10:00:00", fecha_timbrado: str = "2019-06-15T10:05:00",
                 rfc_emisor: str = "NDI150203K21", total: str = "1160.00") -> bytes:
    llave_emisor, cert_emisor = emisor
    llave_pac, cert_sat = pac
    no_cert_cfdi = sellos.numero_certificado(cert_emisor)
    borrador = PLANTILLA_33.format(
        fecha=fecha, no_cert_cfdi=no_cert_cfdi, certificado=_b64_cert(cert_emisor), sello="",
        rfc_emisor=rfc_emisor, total=total, complemento="",
    )
    cadena_cfdi = sellos.cadena_original_cfdi(borrador.encode("utf-8"))
    sello_emisor = _firmar(llave_emisor, cadena_cfdi)
    sin_timbre = PLANTILLA_33.format(
        fecha=fecha, no_cert_cfdi=no_cert_cfdi, certificado=_b64_cert(cert_emisor), sello=sello_emisor,
        rfc_emisor=rfc_emisor, total=total, complemento="__TFD__",
    )
    raiz = etree.fromstring(sin_timbre.encode("utf-8"))
    tfd = etree.SubElement(raiz.find(f"{{{NS_CFDI33}}}Complemento"), f"{{{NS_TFD}}}TimbreFiscalDigital")
    for clave, valor in (
        ("Version", "1.1"), ("UUID", uuid), ("FechaTimbrado", fecha_timbrado), ("RfcProvCertif", "SPR190613I52"),
        ("SelloCFD", sello_emisor), ("NoCertificadoSAT", "30001000000500007777"), ("SelloSAT", ""),
    ):
        tfd.set(clave, valor)
    cadena_tfd = sellos.cadena_original_tfd(tfd)
    tfd.set("SelloSAT", _firmar(llave_pac, cadena_tfd))
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")


def _hechos(datos: bytes) -> dict[str, dict]:
    return {h["clave"]: h for h in sellos.verificar_sellos(datos)}


def probar_recursos() -> None:
    print("Hojas oficiales y certificados públicos")
    estado = sellos.estado_certificados()
    revisar(
        estado["xslt_cfdi_disponible"] and estado["xslt_cfdi_33_disponible"] and estado["xslt_tfd_disponible"],
        "las hojas XSLT oficiales del CFDI 4.0, del CFDI 3.3 y del timbre están empaquetadas",
    )
    revisar("30001000000400002495" in estado["certificados_timbrado"], "el certificado público de timbrado 30001000000400002495 está cargado")
    revisar(estado["raices_sat"] >= 8, f"hay {estado['raices_sat']} certificados raíz/AC del SAT de producción cargados")
    procedencia = sellos.DIR_XSLT / "procedencia.json"
    revisar(
        procedencia.exists() and "sat.gob.mx" in procedencia.read_text(encoding="utf-8")
        and "cadenaoriginal_3_3.xslt" in procedencia.read_text(encoding="utf-8"),
        "la procedencia de las hojas del SAT queda documentada (4.0, 3.3 y TFD)",
    )
    revisar((sellos.DIR_CERTIFICADOS / "procedencia.json").exists(), "la procedencia de los certificados públicos queda documentada")


def probar_cfdi_real() -> None:
    print("CFDI 4.0 real de ejemplo público")
    datos = REAL.read_bytes()
    cadena = sellos.cadena_original_cfdi(datos)
    revisar(
        cadena.startswith("||4.0|O|52375239|2025-01-24T10:10:41|04|00001000000510877575|")
        and cadena.endswith("||") and len(cadena) == 451,
        "la hoja oficial del SAT reproduce la cadena original del CFDI real (451 caracteres)",
    )
    h = _hechos(datos)
    revisar(h["certificado_emisor"]["veredicto"] == "confirmado" and "ISD950921HE5" in h["certificado_emisor"]["valor_verdad"], "el certificado del emisor real coincide en número, RFC y vigencia")
    revisar(h["sello_emisor"]["veredicto"] == "confirmado" and "Firma válida" in h["sello_emisor"]["valor_verdad"], "el sello del emisor real verifica con RSA-SHA256 sobre la cadena original")
    revisar(h["cadena_confianza"]["veredicto"] == "confirmado" and "AC5_SAT" in h["cadena_confianza"]["valor_verdad"], "el certificado real del emisor encadena hasta AC5_SAT de los certificados raíz de producción")
    revisar(h["sello_sat"]["veredicto"] == "no_verificable" and "00001000000708361114" in h["sello_sat"]["motivo"], "el sello del timbre real queda no verificable porque el certificado de ese PAC no está cargado (no se acusa)")
    revisar(h["sello_sat"]["causante"] == "dato_faltante" and "No es una contradicción" in h["sello_sat"]["motivo"], "sin certificado del PAC el hecho es dato faltante, no contradicción")

    # Timbre real del ejemplo público con el PAC SPR190613I52 (certificado cargado).
    cert_sat = x509.load_pem_x509_certificate((sellos.DIR_CERTIFICADOS / "timbrado" / "30001000000400002495.crt").read_bytes())
    tfd_xml = (
        '<tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="1.1" '
        'UUID="847c1ecc-ca48-431c-9806-45023c3b4c86" FechaTimbrado="2022-02-04T18:57:03" RfcProvCertif="SPR190613I52" '
        'SelloCFD="c0gV6H0pjt3eqsQd8iXLgZdRzOOycGIRSS0679Go0EURbwJ33fzdeqqHPhMxqRBc2oWdlF92d7dAqbSYTYqvnZnacJKGMaJCgvjK2yelwOM1/qRH/ZfV34SrpYP0JLgUMeTRU/gtmiW4qU/eBu2h1XBlPe11+GHmP5NFIG6HKs3xjxLoHopw0e5E9/eBPdeHA7RiyCNjLS4gkf7IkV0wVViKle+rESsFNkYQsVjLlyGrvKO0KPYaWZp8Db0VP+LSLXAiofylHXLBhNGE+TyEJ6BEbyqt5ob8WU+81tSLczOlO87CkmBwe6JZNxLSfajfLqSikypNEomavDz0h6od+g==" '
        'NoCertificadoSAT="30001000000400002495" '
        'SelloSAT="gJOuJ+xZ6SPB8BILuOBWKLBp/ASYHCRf5/DVeT3vt8uiqaP6mywwHjvjEhV9yhPBH0RUSWQCmGMVSMiciUMKMl+PCITu2jWMc9EO1hjJMNIC0hCF4niYww9Bw3VGvuIqtDKo5OAUVo17BXorwRQrZXxeDRir6DzgV7BRv9FPkQXQK1NnO1M+RMuUJ8quMBxgn1pdA2mdL90o5jAvpcchRboaqTi48V5D2jlIKxkVPG0RZX1cARQS592NJHBLEoBt7L9b6SA8Dqq9DdBuRC5doXQO/HF/dVSkPpG6/B15954gNvrjgf9Lpeo330QOXJV/o3Eo0KKaEUFLtInFdPtBwQ==" />'
    )
    nodo = etree.fromstring(tfd_xml.encode("utf-8"))
    cadena_tfd = sellos.cadena_original_tfd(nodo)
    ok, algoritmo = sellos._firmar_verifica(cert_sat, nodo.get("SelloSAT"), cadena_tfd)
    revisar(ok and algoritmo == "RSA-PKCS#1 v1.5 / SHA-256", "el certificado público cargado verifica un SelloSAT real del PAC SPR190613I52")
    revisar(cadena_tfd == "||1.1|847c1ecc-ca48-431c-9806-45023c3b4c86|2022-02-04T18:57:03|SPR190613I52|" + nodo.get("SelloCFD") + "|30001000000400002495||", "la cadena original del timbre sigue el formato oficial ||1.1|UUID|FechaTimbrado|RfcProvCertif|SelloCFD|NoCertificadoSAT||")


def probar_firmados() -> None:
    print("CFDI 4.0 firmado en la prueba (certificados RSA generados)")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_sellos_"))
    previo = os.environ.get("AUDITORIA_CERTIFICADOS_SAT")
    try:
        desde, hasta = datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)
        emisor = _crear_par("NDI150203K21", "NUBE DIGITAL SA DE CV", "30001000000500009999", desde, hasta)
        sat = _crear_par("SPR190613I52", "SAT PRUEBAS", "30001000000500007777", desde, hasta)
        (tmp / "pac_prueba.crt").write_bytes(sat[1].public_bytes(serialization.Encoding.PEM))
        os.environ["AUDITORIA_CERTIFICADOS_SAT"] = str(tmp)

        datos = _fabricar(emisor, sat)
        h = _hechos(datos)
        revisar(h["certificado_emisor"]["veredicto"] == "confirmado", "certificado del emisor: número, RFC y vigencia confirman")
        revisar(h["sello_emisor"]["veredicto"] == "confirmado" and "Firma válida" in h["sello_emisor"]["valor_verdad"], "sello del emisor: firma RSA-SHA256 válida sobre la cadena original del CFDI")
        revisar(h["sello_sat"]["veredicto"] == "confirmado" and "30001000000500007777" in h["sello_sat"]["valor_verdad"], "sello del SAT/PAC: firma válida del timbre con el certificado de timbrado cargado")
        revisar(h["cadena_confianza"]["veredicto"] == "no_verificable" and "no está entre los certificados raíz" in h["cadena_confianza"]["motivo"], "un certificado autofirmado de prueba no encadena a las autoridades del SAT (no verificable, no contradicción)")
        revisar([k for k in h] == ["certificado_emisor", "sello_emisor", "sello_sat", "cadena_confianza"], "se emiten los 4 hechos criptográficos")
        evidencia = h["sello_emisor"]["evidencia"][0]["valor"]
        revisar(len(evidencia["cadena_original_sha256"]) == 64 and evidencia["cadena_original_longitud"] > 50, "la evidencia guarda longitud y huella SHA-256 de la cadena, no solo un sí/no")

        # Alterar el total después de sellar.
        alterado = datos.replace(b'Total="1160.00"', b'Total="1161.00"')
        h = _hechos(alterado)
        revisar(h["sello_emisor"]["veredicto"] == "contradicho" and h["sello_emisor"]["causante"] == "emisor" and "pudo ser alterado" in h["sello_emisor"]["motivo"], "alterar el total después de sellar contradice el sello del emisor con causante emisor")
        revisar(h["certificado_emisor"]["veredicto"] == "confirmado" and h["sello_sat"]["veredicto"] == "confirmado", "el certificado y el sello del timbre siguen válidos: la alteración es del cuerpo del CFDI")
        revisar(h["sello_emisor"]["valor_afirmado"].startswith("Sello "), "el hecho contradicho conserva el sello observado")

        # Alterar el UUID del timbre después de sellarlo.
        alterado = datos.replace(b"abababab-1111-4111-8111-abababababab", b"cdcdcdcd-2222-4222-8222-cdcdcdcdcdcd")
        h = _hechos(alterado)
        revisar(h["sello_sat"]["veredicto"] == "contradicho" and "no corresponde a la cadena original del TimbreFiscalDigital" in h["sello_sat"]["motivo"], "alterar el UUID del timbre contradice el sello del SAT/PAC")
        revisar(h["sello_emisor"]["veredicto"] == "confirmado", "el sello del emisor sigue válido: el timbre no forma parte de su cadena y se verifica por separado")

        # SelloCFD distinto del sello del comprobante.
        raiz = etree.fromstring(datos)
        tfd = raiz.find(f".//{{{NS_TFD}}}TimbreFiscalDigital")
        tfd.set("SelloCFD", "AAAA" + tfd.get("SelloCFD")[4:])
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_sat"]["veredicto"] == "contradicho" and "SelloCFD del timbre no coincide" in h["sello_sat"]["motivo"], "un SelloCFD distinto del Sello del comprobante se detecta como contradicción")

        # Sello del comprobante cambiado.
        raiz = etree.fromstring(datos)
        raiz.set("Sello", "AAAA" + raiz.get("Sello")[4:])
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_emisor"]["veredicto"] == "contradicho" and h["sello_sat"]["veredicto"] == "contradicho" and "SelloCFD del timbre no coincide" in h["sello_sat"]["motivo"], "cambiar el sello del comprobante contradice al emisor y al timbre")

        # Certificado vencido a la fecha de emisión.
        vencido = _crear_par("NDI150203K21", "NUBE DIGITAL SA DE CV", "30001000000500009999", datetime(2020, 1, 1, tzinfo=timezone.utc), datetime(2024, 12, 31, tzinfo=timezone.utc))
        datos_v = _fabricar(vencido, sat)
        h = _hechos(datos_v)
        revisar(h["certificado_emisor"]["veredicto"] == "contradicho" and "no estaba vigente" in h["certificado_emisor"]["motivo"], "un certificado del emisor vencido a la fecha de emisión contradice")

        # NoCertificado equivocado.
        datos_n = _fabricar(emisor, sat, no_cert_cfdi="30001000000500008888")
        h = _hechos(datos_n)
        revisar(h["certificado_emisor"]["veredicto"] == "contradicho" and "no coincide con el del certificado" in h["certificado_emisor"]["motivo"], "un NoCertificado distinto al del certificado contradice")

        # RFC del emisor distinto al del certificado.
        datos_r = _fabricar(emisor, sat, rfc_emisor="GHA180912Q34")
        h = _hechos(datos_r)
        revisar(h["certificado_emisor"]["veredicto"] == "contradicho" and "RFC del certificado" in h["certificado_emisor"]["motivo"], "un RFC de emisor distinto al del certificado contradice")

        # PAC sin certificado cargado.
        datos_p = _fabricar(emisor, sat, no_cert_sat="99999999999999999999")
        h = _hechos(datos_p)
        revisar(h["sello_sat"]["veredicto"] == "no_verificable" and "99999999999999999999" in h["sello_sat"]["motivo"], "un timbre de un PAC sin certificado cargado queda no verificable, no contradicho")

        # Complemento desconocido: no se genera cadena y no se acusa.
        raiz = etree.fromstring(datos)
        complemento = raiz.find(f"{{{NS_CFDI}}}Complemento")
        etree.SubElement(complemento, "{http://ejemplo.mx/complemento-nuevo}Novedad", nsmap={"nuevo": "http://ejemplo.mx/complemento-nuevo"}).set("dato", "x")
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_emisor"]["veredicto"] == "no_verificable" and "no reconoce" in h["sello_emisor"]["motivo"], "un complemento que las hojas locales no reconocen deja el sello no verificable, sin acusar")

        # Sello ausente.
        raiz = etree.fromstring(datos)
        del raiz.attrib["Sello"]
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_emisor"]["veredicto"] == "no_verificable" and "no trae sello" in h["sello_emisor"]["motivo"], "un comprobante sin sello queda no verificable")

        # XML de ejemplo con sellos falsos.
        ejemplo = (RAIZ / "fixtures_cfdi" / "01_pue_correcta.xml").read_bytes()
        h = _hechos(ejemplo)
        revisar(len(h) == 4 and all(v["veredicto"] == "no_verificable" for v in h.values()), "un XML de ejemplo sin certificado legible deja los 4 hechos no verificables, sin contradicciones inventadas")

    finally:
        if previo is None:
            os.environ.pop("AUDITORIA_CERTIFICADOS_SAT", None)
        else:
            os.environ["AUDITORIA_CERTIFICADOS_SAT"] = previo
        shutil.rmtree(tmp, ignore_errors=True)


def probar_cfdi_33() -> None:
    print("CFDI 3.3 firmado en la prueba (hoja oficial 3.3 y certificados RSA generados)")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="auditoria_sellos_33_"))
    previo = os.environ.get("AUDITORIA_CERTIFICADOS_SAT")
    try:
        desde, hasta = datetime(2018, 1, 1, tzinfo=timezone.utc), datetime(2021, 1, 1, tzinfo=timezone.utc)
        emisor = _crear_par("NDI150203K21", "NUBE DIGITAL SA DE CV", "30001000000500009999", desde, hasta)
        sat = _crear_par("SPR190613I52", "SAT PRUEBAS", "30001000000500007777", desde, hasta)
        (tmp / "pac_prueba.crt").write_bytes(sat[1].public_bytes(serialization.Encoding.PEM))
        os.environ["AUDITORIA_CERTIFICADOS_SAT"] = str(tmp)

        borrador = PLANTILLA_33.format(
            fecha="2019-06-15T10:00:00", no_cert_cfdi=sellos.numero_certificado(emisor[1]),
            certificado=_b64_cert(emisor[1]), sello="", rfc_emisor="NDI150203K21", total="1160.00",
            complemento="",
        )
        cadena = sellos.cadena_original_cfdi(borrador.encode("utf-8"))
        revisar(
            cadena.startswith("||3.3|A|1001|2019-06-15T10:00:00|03|")
            and "|NDI150203K21|NUBE DIGITAL SA DE CV|601|GHA180912Q34|GRUPO HALCON SA DE CV|G03|81111500|8|E48|" in cadena
            and cadena.endswith("|002|Tasa|0.160000|160.00|160.00||") and len(cadena) == 300,
            "la hoja oficial del SAT del CFDI 3.3 genera la cadena original con la secuencia 3.3 (300 caracteres)",
        )
        datos = _fabricar_33(emisor, sat)
        h = _hechos(datos)
        revisar(h["certificado_emisor"]["veredicto"] == "confirmado", "CFDI 3.3: el certificado del emisor confirma número, RFC y vigencia")
        revisar(h["sello_emisor"]["veredicto"] == "confirmado" and "Firma válida" in h["sello_emisor"]["valor_verdad"], "CFDI 3.3: el sello del emisor verifica con RSA-SHA256 sobre su cadena original")
        revisar(any("CFDI 3.3" in (e.get("referencia") or "") for e in h["sello_emisor"]["evidencia"]), "CFDI 3.3: la evidencia cita la cadena original oficial del CFDI 3.3")
        revisar(h["sello_sat"]["veredicto"] == "confirmado" and "30001000000500007777" in h["sello_sat"]["valor_verdad"], "CFDI 3.3: el sello del timbre (TFD 1.1) confirma con el certificado de timbrado cargado")

        alterado = datos.replace(b'Total="1160.00"', b'Total="1161.00"')
        h = _hechos(alterado)
        revisar(h["sello_emisor"]["veredicto"] == "contradicho" and h["sello_emisor"]["causante"] == "emisor", "CFDI 3.3: alterar el total después de sellar contradice el sello del emisor")
        revisar(h["sello_sat"]["veredicto"] == "confirmado", "CFDI 3.3: el sello del timbre sigue válido tras alterar el cuerpo")

        raiz = etree.fromstring(datos)
        complemento = raiz.find(f"{{{NS_CFDI33}}}Complemento")
        etree.SubElement(complemento, "{http://ejemplo.mx/complemento-nuevo}Novedad", nsmap={"nuevo": "http://ejemplo.mx/complemento-nuevo"}).set("dato", "x")
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_emisor"]["veredicto"] == "no_verificable" and "no reconoce" in h["sello_emisor"]["motivo"], "CFDI 3.3: un complemento no reconocido por la hoja 3.3 deja el sello no verificable, sin acusar")

        raiz = etree.fromstring(datos)
        raiz.set("Version", "3.2")
        h = _hechos(etree.tostring(raiz))
        revisar(h["sello_emisor"]["veredicto"] == "no_verificable" and "3.2" in h["sello_emisor"]["motivo"] and "4.0, 3.3" in h["sello_emisor"]["motivo"], "una versión sin cadena local (3.2) deja el sello no verificable y nombra las versiones cubiertas")
    finally:
        if previo is None:
            os.environ.pop("AUDITORIA_CERTIFICADOS_SAT", None)
        else:
            os.environ["AUDITORIA_CERTIFICADOS_SAT"] = previo
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    probar_recursos()
    probar_cfdi_real()
    probar_firmados()
    probar_cfdi_33()
    if FALLOS:
        print(f"\n{len(FALLOS)} prueba(s) fallaron")
        for fallo in FALLOS:
            print(f"  - {fallo}")
        sys.exit(1)
    print("\nTodas las pruebas de sellos pasan")


if __name__ == "__main__":
    main()
