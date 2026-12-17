"""Descarga masiva directa del SAT con la e.firma del contribuyente.

Implementa el contrato ``ProveedorPac`` de ``pac.py`` hablando con los
servicios web del SAT (Descarga Masiva v1.5):

- Autenticación WS-Security con la e.firma (``Autenticacion.svc``) para obtener
  un token temporal de ~5 minutos.
- ``SolicitaDescargaEmitidos`` y ``SolicitaDescargaRecibidos`` por rango de
  fechas (el mes completo), pidiendo CFDI vigentes de todos los tipos de
  comprobante.
- ``VerificaSolicitudDescarga`` para seguir la solicitud hasta que termina.
- ``DescargaMasiva`` para bajar cada paquete ZIP en base64.
- ``ConsultaCFDIService`` (servicio público de consulta de estatus) para
  vigente, cancelado o no encontrado.

Los sobres SOAP van firmados con XMLDSig (RSA-SHA1) usando la llave privada de
la e.firma, tal como exige el SAT. Las URLs, el timeout y el transporte HTTP
son inyectables para pruebas; en producción se usa ``httpx`` con TLS
verificado. Este módulo no hace OCR ni interpreta XML: los paquetes los procesa
``sat.py`` y la ingesta única.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from lxml import etree

from pac import (
    ErrorPac, ErrorPacPermanente, ErrorPacReintentable, ProveedorPac,
    validar_periodo, validar_rfc, validar_tipo,
)

from fiel import Fiel

NS_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
NS_DES = "http://DescargaMasivaTerceros.sat.gob.mx"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
NS_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
NS_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
NS_CONSULTA = "http://tempuri.org/"

URL_AUTH = "https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/Autenticacion/Autenticacion.svc"
URL_SOLICITA = "https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/SolicitaDescargaService.svc"
URL_VERIFICA = "https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/VerificaSolicitudDescargaService.svc"
URL_DESCARGA = "https://cfdidescargamasiva.clouda.sat.gob.mx/DescargaMasivaService.svc"
URL_CONSULTA = "https://consultaqr.facturaelectronica.sat.gob.mx/ConsultaCFDIService.svc"

ACCION_AUTH = "http://DescargaMasivaTerceros.gob.mx/IAutenticacion/Autentica"
ACCION_SOLICITA = "http://DescargaMasivaTerceros.sat.gob.mx/ISolicitaDescargaService/SolicitaDescarga"
ACCION_VERIFICA = "http://DescargaMasivaTerceros.sat.gob.mx/IVerificaSolicitudDescargaService/VerificaSolicitudDescarga"
ACCION_DESCARGA = "http://DescargaMasivaTerceros.sat.gob.mx/IDescargaMasivaTercerosService/Descargar"
ACCION_CONSULTA = "http://tempuri.org/IConsultaCFDIService/Consulta"

FORMATO_FECHA = "%Y-%m-%dT%H:%M:%S"
FORMATO_UTC = "%Y-%m-%dT%H:%M:%S.%fZ"
VALUE_TYPE_X509 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-x509-token-profile-1.0#X509v3"
ENCODING_BASE64 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
C14N_EXCLUSIVA = "http://www.w3.org/2001/10/xml-exc-c14n#"
C14N_INCLUSIVA = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA1 = "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
SHA1 = "http://www.w3.org/2000/09/xmldsig#sha1"
ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"

CODIGOS_RECHAZO = {
    "5002": "Se agotaron las solicitudes de por vida para este periodo.",
    "5003": "La solicitud supera el tope máximo de CFDI permitido.",
    "5004": "No se encontró información en el periodo solicitado.",
    "5005": "Ya existe una solicitud vigente con los mismos parámetros.",
    "5012": "No se permite descargar XML de comprobantes cancelados con esta operación.",
}


class _TokenRechazado(Exception):
    """El SAT rechazó el token; se renueva una vez."""


@dataclass
class RespuestaHttp:
    codigo: int
    cuerpo: bytes


def transporte_httpx(
    url: str,
    contenido: bytes,
    cabeceras: dict[str, str],
    timeout: float,
    verificar_tls: bool,
) -> RespuestaHttp:
    """Transporte HTTP real con httpx; los errores de red son reintentables."""
    import httpx

    try:
        respuesta = httpx.post(
            url, content=contenido, headers=cabeceras, timeout=timeout, verify=verificar_tls
        )
    except httpx.TimeoutException as error:
        raise ErrorPacReintentable("El SAT no respondió a tiempo; se reintentará.") from error
    except httpx.HTTPError as error:
        raise ErrorPacReintentable(f"No se pudo conectar con el SAT: {error}") from error
    return RespuestaHttp(respuesta.status_code, respuesta.content)


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _c14n(elemento: etree._Element, *, exclusiva: bool) -> bytes:
    return etree.tostring(elemento, method="c14n", exclusive=exclusiva)


def _digest_b64(datos: bytes) -> str:
    return base64.b64encode(hashlib.sha1(datos).digest()).decode("ascii")


def _formato_fecha(valor: datetime) -> str:
    return valor.strftime(FORMATO_UTC)


def _localname(elemento: etree._Element) -> str:
    return etree.QName(elemento).localname


def _buscar(raiz: etree._Element, nombre: str) -> etree._Element | None:
    for elemento in raiz.iter():
        if isinstance(elemento.tag, str) and _localname(elemento) == nombre:
            return elemento
    return None


def _texto(elemento: etree._Element | None) -> str:
    return (elemento.text or "").strip() if elemento is not None else ""


def _firma_autenticacion(fiel: Fiel, creado: datetime, expira: datetime) -> bytes:
    """Sobre WS-Security con Timestamp, BinarySecurityToken y firma RSA-SHA1."""
    env = etree.Element(f"{{{NS_SOAP}}}Envelope", nsmap={"s": NS_SOAP, "o": NS_WSSE, "u": NS_WSU})
    header = etree.SubElement(env, f"{{{NS_SOAP}}}Header")
    security = etree.SubElement(header, f"{{{NS_WSSE}}}Security")
    security.set(f"{{{NS_SOAP}}}mustUnderstand", "1")
    timestamp = etree.SubElement(security, f"{{{NS_WSU}}}Timestamp")
    timestamp.set(f"{{{NS_WSU}}}Id", "_0")
    etree.SubElement(timestamp, f"{{{NS_WSU}}}Created").text = _formato_fecha(creado)
    etree.SubElement(timestamp, f"{{{NS_WSU}}}Expires").text = _formato_fecha(expira)
    token_binario = etree.SubElement(security, f"{{{NS_WSSE}}}BinarySecurityToken")
    token_binario.set(f"{{{NS_WSU}}}Id", "BinarySecurityToken")
    token_binario.set("ValueType", VALUE_TYPE_X509)
    token_binario.set("EncodingType", ENCODING_BASE64)
    token_binario.text = fiel.certificado_base64()

    firma = etree.SubElement(security, f"{{{NS_DS}}}Signature", nsmap={None: NS_DS})
    signed_info = etree.SubElement(firma, f"{{{NS_DS}}}SignedInfo")
    canon = etree.SubElement(signed_info, f"{{{NS_DS}}}CanonicalizationMethod")
    canon.set("Algorithm", C14N_EXCLUSIVA)
    metodo = etree.SubElement(signed_info, f"{{{NS_DS}}}SignatureMethod")
    metodo.set("Algorithm", RSA_SHA1)
    referencia = etree.SubElement(signed_info, f"{{{NS_DS}}}Reference")
    referencia.set("URI", "#_0")
    transformadas = etree.SubElement(referencia, f"{{{NS_DS}}}Transforms")
    transformada = etree.SubElement(transformadas, f"{{{NS_DS}}}Transform")
    transformada.set("Algorithm", C14N_EXCLUSIVA)
    digest_metodo = etree.SubElement(referencia, f"{{{NS_DS}}}DigestMethod")
    digest_metodo.set("Algorithm", SHA1)
    digest_valor = etree.SubElement(referencia, f"{{{NS_DS}}}DigestValue")
    firma_valor = etree.SubElement(firma, f"{{{NS_DS}}}SignatureValue")
    key_info = etree.SubElement(firma, f"{{{NS_DS}}}KeyInfo")
    token_ref = etree.SubElement(key_info, f"{{{NS_WSSE}}}SecurityTokenReference")
    referencia_token = etree.SubElement(token_ref, f"{{{NS_WSSE}}}Reference")
    referencia_token.set("ValueType", VALUE_TYPE_X509)
    referencia_token.set("URI", "#BinarySecurityToken")

    body = etree.SubElement(env, f"{{{NS_SOAP}}}Body")
    etree.SubElement(body, "{http://DescargaMasivaTerceros.gob.mx}Autentica")

    digest_valor.text = _digest_b64(_c14n(timestamp, exclusiva=True))
    firma_valor.text = fiel.firmar_sha1(_c14n(signed_info, exclusiva=True))
    return etree.tostring(env, encoding="UTF-8", xml_declaration=False)


def _firma_operacion(fiel: Fiel, digest_b64: str) -> etree._Element:
    firma = etree.Element(f"{{{NS_DS}}}Signature", nsmap={None: NS_DS})
    signed_info = etree.SubElement(firma, f"{{{NS_DS}}}SignedInfo")
    canon = etree.SubElement(signed_info, f"{{{NS_DS}}}CanonicalizationMethod")
    canon.set("Algorithm", C14N_INCLUSIVA)
    metodo = etree.SubElement(signed_info, f"{{{NS_DS}}}SignatureMethod")
    metodo.set("Algorithm", RSA_SHA1)
    referencia = etree.SubElement(signed_info, f"{{{NS_DS}}}Reference")
    referencia.set("URI", "")
    transformadas = etree.SubElement(referencia, f"{{{NS_DS}}}Transforms")
    transformada = etree.SubElement(transformadas, f"{{{NS_DS}}}Transform")
    transformada.set("Algorithm", ENVELOPED)
    digest_metodo = etree.SubElement(referencia, f"{{{NS_DS}}}DigestMethod")
    digest_metodo.set("Algorithm", SHA1)
    digest_valor = etree.SubElement(referencia, f"{{{NS_DS}}}DigestValue")
    digest_valor.text = digest_b64
    etree.SubElement(firma, f"{{{NS_DS}}}SignatureValue")
    key_info = etree.SubElement(firma, f"{{{NS_DS}}}KeyInfo")
    x509_data = etree.SubElement(key_info, f"{{{NS_DS}}}X509Data")
    emisor_serie = etree.SubElement(x509_data, f"{{{NS_DS}}}X509IssuerSerial")
    etree.SubElement(emisor_serie, f"{{{NS_DS}}}X509IssuerName").text = fiel.emisor
    etree.SubElement(emisor_serie, f"{{{NS_DS}}}X509SerialNumber").text = fiel.numero_serie
    etree.SubElement(x509_data, f"{{{NS_DS}}}X509Certificate").text = fiel.certificado_base64()
    return firma


def _envelope_firmado(fiel: Fiel, operacion: str, hijo: str, atributos: dict[str, str]) -> bytes:
    """Sobre SOAP con la operación firmada y el Signature dentro del nodo hijo."""
    env = etree.Element(f"{{{NS_SOAP}}}Envelope", nsmap={"des": NS_DES, "s": NS_SOAP})
    etree.SubElement(env, f"{{{NS_SOAP}}}Header")
    body = etree.SubElement(env, f"{{{NS_SOAP}}}Body")
    nodo_operacion = etree.SubElement(body, f"{{{NS_DES}}}{operacion}")
    nodo_hijo = etree.SubElement(nodo_operacion, f"{{{NS_DES}}}{hijo}")
    for nombre in sorted(atributos):
        nodo_hijo.set(nombre, str(atributos[nombre]))
    # El digest se calcula sobre la operación sin el Signature (transformada enveloped-signature).
    digest = _digest_b64(_c14n(nodo_operacion, exclusiva=False))
    firma = _firma_operacion(fiel, digest)
    nodo_hijo.append(firma)
    # La firma de SignedInfo se calcula ya en el árbol final para que la C14N coincida.
    nodo_signed_info = firma.find(f"{{{NS_DS}}}SignedInfo")
    nodo_valor = firma.find(f"{{{NS_DS}}}SignatureValue")
    nodo_valor.text = fiel.firmar_sha1(_c14n(nodo_signed_info, exclusiva=False))
    return etree.tostring(env, encoding="UTF-8", xml_declaration=False)


def _fault_o_texto(cuerpo: bytes) -> str:
    try:
        raiz = etree.fromstring(cuerpo, parser=etree.XMLParser(resolve_entities=False, no_network=True))
        fault = _buscar(raiz, "Fault")
        if fault is not None:
            return _texto(_buscar(fault, "faultstring")) or "SOAP Fault"
        texto = _texto(_buscar(raiz, "Mensaje"))
        if texto:
            return texto
    except Exception:  # noqa: BLE001 - cuerpo no XML
        pass
    return cuerpo.decode("utf-8", "replace")[:200]


def _fecha_iso(texto: str) -> datetime | None:
    if not texto:
        return None
    try:
        valor = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(timezone.utc)


class ProveedorSatDirecto(ProveedorPac):
    """Proveedor de descarga masiva que habla directo con el SAT usando la e.firma."""

    modo = "sat"

    def __init__(
        self,
        fiel: Fiel,
        *,
        transporte=None,
        timeout: float = 30.0,
        verificar_tls: bool = True,
        urls: dict[str, str] | None = None,
        reloj=None,
    ) -> None:
        self.fiel = fiel
        self.transporte = transporte or transporte_httpx
        self.timeout = float(timeout)
        self.verificar_tls = bool(verificar_tls)
        self.urls = {
            "auth": URL_AUTH, "solicita": URL_SOLICITA, "verifica": URL_VERIFICA,
            "descarga": URL_DESCARGA, "consulta": URL_CONSULTA,
            **(urls or {}),
        }
        self._reloj = reloj or _ahora_utc
        self._token: str | None = None
        self._token_expira: datetime | None = None

    # --- transporte ---------------------------------------------------------
    def _enviar(
        self, url: str, accion: str, cuerpo: bytes, token: str | None = None
    ) -> etree._Element:
        cabeceras = {
            "Content-Type": 'text/xml; charset="utf-8"',
            "Accept": "text/xml",
            "Cache-Control": "no-cache",
            "SOAPAction": accion,
        }
        if token:
            cabeceras["Authorization"] = f'WRAP access_token="{token}"'
        try:
            respuesta = self.transporte(url, cuerpo, cabeceras, self.timeout, self.verificar_tls)
        except ErrorPac:
            raise
        except Exception as error:  # noqa: BLE001 - transporte inyectado
            raise ErrorPacReintentable(f"No se pudo conectar con el SAT: {error}") from error
        codigo = int(getattr(respuesta, "codigo", 0) or 0)
        contenido = bytes(getattr(respuesta, "cuerpo", b"") or b"")
        if token and codigo in (401, 403):
            raise _TokenRechazado()
        if codigo == 429 or 500 <= codigo <= 599:
            raise ErrorPacReintentable(f"El SAT respondió HTTP {codigo}; se reintentará.")
        if codigo != 200:
            detalle = _fault_o_texto(contenido)
            raise ErrorPacPermanente(f"El SAT rechazó la petición (HTTP {codigo}): {detalle}")
        try:
            raiz = etree.fromstring(
                contenido,
                parser=etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True),
            )
        except Exception as error:  # noqa: BLE001
            raise ErrorPacReintentable("El SAT devolvió una respuesta que no es XML válido.") from error
        fault = _buscar(raiz, "Fault")
        if fault is not None:
            texto = _texto(_buscar(fault, "faultstring")) or "SOAP Fault"
            raise ErrorPacPermanente(f"El SAT respondió un error: {texto[:500]}")
        return raiz

    def _obtener_token(self) -> str:
        ahora = self._reloj()
        if self._token and self._token_expira and ahora + timedelta(seconds=30) < self._token_expira:
            return self._token
        cuerpo = _firma_autenticacion(self.fiel, ahora, ahora + timedelta(seconds=300))
        raiz = self._enviar(self.urls["auth"], ACCION_AUTH, cuerpo)
        resultado = _buscar(raiz, "AutenticaResult")
        token = _texto(resultado)
        if not token:
            raise ErrorPacReintentable("El SAT no devolvió un token de autenticación.")
        expira = _fecha_iso(_texto(_buscar(raiz, "Expires"))) or (ahora + timedelta(seconds=240))
        self._token = token
        self._token_expira = expira
        return token

    def _con_token(self, url: str, accion: str, construir_cuerpo) -> etree._Element:
        for intento in range(2):
            token = self._obtener_token()
            try:
                return self._enviar(url, accion, construir_cuerpo(), token=token)
            except _TokenRechazado as error:
                self._token = None
                self._token_expira = None
                if intento == 1:
                    raise ErrorPacReintentable(
                        "El SAT rechazó el token de autenticación de la e.firma."
                    ) from error
        raise ErrorPacReintentable("No se pudo autenticar con el SAT.")  # pragma: no cover

    # --- contrato ProveedorPac ---------------------------------------------
    def solicitar_descarga(self, rfc: str, tipo: str, anio: int, mes: int) -> dict:
        rfc = validar_rfc(rfc)
        if rfc != self.fiel.rfc:
            raise ErrorPacPermanente(
                f"La e.firma de la bóveda pertenece a {self.fiel.rfc}; no se puede solicitar la descarga de {rfc}."
            )
        tipo = validar_tipo(tipo)
        anio, mes = validar_periodo(anio, mes)
        inicio = datetime(anio, mes, 1, 0, 0, 0)
        siguiente = datetime(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1)
        fin = siguiente - timedelta(seconds=1)
        atributos = {
            "EstadoComprobante": "Vigente",
            "FechaFinal": fin.strftime(FORMATO_FECHA),
            "FechaInicial": inicio.strftime(FORMATO_FECHA),
            "RfcSolicitante": rfc,
            "TipoSolicitud": "CFDI",
        }
        if tipo == "emitidas":
            operacion = "SolicitaDescargaEmitidos"
            atributos["RfcEmisor"] = rfc
        else:
            operacion = "SolicitaDescargaRecibidos"
            atributos["RfcReceptor"] = rfc
        accion = f"{ACCION_SOLICITA}{'Emitidos' if tipo == 'emitidas' else 'Recibidos'}"
        cuerpo = _envelope_firmado(self.fiel, operacion, "solicitud", atributos)
        raiz = self._con_token(self.urls["solicita"], accion, lambda: cuerpo)
        resultado = _buscar(raiz, f"{operacion}Result")
        if resultado is None:
            raise ErrorPacReintentable("El SAT devolvió una respuesta sin resultado de solicitud.")
        codigo = (resultado.get("CodEstatus") or "").strip()
        mensaje = (resultado.get("Mensaje") or "").strip()
        if codigo == "5000":
            id_solicitud = (resultado.get("IdSolicitud") or "").strip()
            if not id_solicitud:
                raise ErrorPacReintentable("El SAT aceptó la solicitud pero no devolvió IdSolicitud.")
            return {
                "id_solicitud": id_solicitud, "estado": "pendiente", "codigo": codigo,
                "mensaje": mensaje or "Solicitud aceptada.",
            }
        if codigo == "404":
            raise ErrorPacReintentable(f"El SAT reportó un error no controlado (404): {mensaje}")
        return {
            "id_solicitud": "", "estado": "rechazada", "codigo": codigo or "sin_codigo",
            "mensaje": mensaje or CODIGOS_RECHAZO.get(codigo) or "El SAT rechazó la solicitud.",
        }

    def consultar_solicitud(self, id_solicitud: str) -> dict:
        id_solicitud = str(id_solicitud or "").strip()
        if not id_solicitud:
            raise ErrorPacPermanente("Falta el IdSolicitud del SAT que se quiere consultar.")
        atributos = {"IdSolicitud": id_solicitud, "RfcSolicitante": self.fiel.rfc}
        cuerpo = _envelope_firmado(self.fiel, "VerificaSolicitudDescarga", "solicitud", atributos)
        raiz = self._con_token(self.urls["verifica"], ACCION_VERIFICA, lambda: cuerpo)
        resultado = _buscar(raiz, "VerificaSolicitudDescargaResult")
        if resultado is None:
            raise ErrorPacReintentable("El SAT devolvió una respuesta sin resultado de verificación.")
        cod_estatus = (resultado.get("CodEstatus") or "").strip()
        mensaje = (resultado.get("Mensaje") or "").strip()
        if cod_estatus and cod_estatus != "5000":
            if cod_estatus == "404":
                raise ErrorPacReintentable(f"El SAT reportó un error no controlado al verificar: {mensaje}")
            raise ErrorPacReintentable(
                f"El SAT respondió al verificar con código {cod_estatus}: {mensaje or 'sin detalle'}"
            )
        try:
            estado_num = int((resultado.get("EstadoSolicitud") or "").strip())
        except ValueError as error:
            raise ErrorPacReintentable("El SAT devolvió un EstadoSolicitud inválido.") from error
        codigo_estado = (resultado.get("CodigoEstadoSolicitud") or "").strip()
        mensaje_estado = mensaje or CODIGOS_RECHAZO.get(codigo_estado, "")
        paquetes: list[str] = []
        for elemento in resultado.iter():
            if isinstance(elemento.tag, str) and _localname(elemento) == "IdsPaquetes":
                valor = (elemento.text or "").strip()
                if valor and valor not in paquetes:
                    paquetes.append(valor)
        base = {"id_solicitud": id_solicitud, "codigo": codigo_estado or cod_estatus}
        if estado_num in (1, 2):
            return {**base, "estado": "en_proceso", "mensaje": mensaje_estado, "paquetes": []}
        if estado_num == 3:
            if codigo_estado == "5004":
                return {
                    **base, "estado": "terminada", "paquetes": [],
                    "mensaje": mensaje_estado or CODIGOS_RECHAZO["5004"],
                }
            return {
                **base, "estado": "terminada", "paquetes": [{"id": pid} for pid in paquetes],
                "mensaje": mensaje_estado or "Solicitud terminada.",
            }
        if estado_num == 4:
            raise ErrorPacPermanente(
                f"El SAT reportó un error al procesar la solicitud {id_solicitud}: "
                f"{mensaje_estado or 'sin detalle'}."
            )
        if estado_num == 5:
            return {
                **base, "estado": "rechazada", "paquetes": [],
                "mensaje": mensaje_estado or "La solicitud fue rechazada por el SAT.",
            }
        if estado_num == 6:
            return {
                **base, "estado": "vencida", "paquetes": [],
                "mensaje": mensaje_estado or "La solicitud venció sin descargar los paquetes.",
            }
        raise ErrorPacReintentable(f"El SAT devolvió un estado de solicitud desconocido: {estado_num}.")

    def descargar_paquete(self, id_solicitud: str, paquete_id: str) -> bytes:
        paquete_id = str(paquete_id or "").strip()
        if not paquete_id:
            raise ErrorPacPermanente("Falta el identificador del paquete del SAT.")
        atributos = {"IdPaquete": paquete_id, "RfcSolicitante": self.fiel.rfc}
        cuerpo = _envelope_firmado(
            self.fiel, "PeticionDescargaMasivaTercerosEntrada", "peticionDescarga", atributos
        )
        raiz = self._con_token(self.urls["descarga"], ACCION_DESCARGA, lambda: cuerpo)
        encabezado = _buscar(raiz, "respuesta")
        if encabezado is not None:
            codigo = (encabezado.get("CodEstatus") or "").strip()
            mensaje = (encabezado.get("Mensaje") or "").strip()
            if codigo and codigo != "5000":
                raise ErrorPacPermanente(
                    f"El SAT rechazó la descarga del paquete {paquete_id} "
                    f"({codigo}): {mensaje or 'sin detalle'}"
                )
        paquete = _buscar(raiz, "Paquete")
        texto = re_sub_espacios(_texto(paquete))
        if not texto:
            raise ErrorPacReintentable(f"El SAT devolvió vacío el paquete {paquete_id}.")
        try:
            datos = base64.b64decode(texto, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ErrorPacReintentable(f"El paquete {paquete_id} del SAT no es base64 válido.") from error
        if not datos:
            raise ErrorPacReintentable(f"El paquete {paquete_id} del SAT llegó vacío.")
        return datos

    def consultar_estatus(
        self, uuid_cfdi: str, rfc_emisor: str, rfc_receptor: str, total: Decimal
    ) -> dict:
        uuid_cfdi = str(uuid_cfdi or "").strip().lower()
        try:
            import uuid as _uuid
            uuid_cfdi = str(_uuid.UUID(uuid_cfdi))
        except (ValueError, AttributeError, TypeError) as error:
            raise ErrorPacPermanente("UUID de CFDI inválido para consultar estatus.") from error
        re_ = validar_rfc(rfc_emisor)
        rr_ = validar_rfc(rfc_receptor)
        try:
            total_txt = format(Decimal(str(total)).quantize(Decimal("0.01")), "f")
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ErrorPacPermanente("El total del CFDI no es un importe válido.") from error
        expresion = f"?re={re_}&rr={rr_}&tt={total_txt}&id={uuid_cfdi}"
        cuerpo = (
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            'xmlns:tem="http://tempuri.org/"><soapenv:Header/><soapenv:Body>'
            "<tem:Consulta><tem:expresionImpresa><![CDATA["
            f"{expresion}"
            "]]></tem:expresionImpresa></tem:Consulta></soapenv:Body></soapenv:Envelope>"
        ).encode("utf-8")
        raiz = self._enviar(self.urls["consulta"], ACCION_CONSULTA, cuerpo)
        resultado = _buscar(raiz, "ConsultaResult")
        if resultado is None:
            raise ErrorPacReintentable("El SAT devolvió una respuesta sin resultado de consulta.")
        campos = {
            _localname(hijo): (hijo.text or "").strip()
            for hijo in resultado
            if isinstance(hijo.tag, str)
        }
        codigo = campos.get("CodigoEstatus") or ""
        estado_txt = (campos.get("Estado") or "").strip()
        normal = estado_txt.lower()
        cancelacion = campos.get("EstatusCancelacion") or ""
        if normal == "vigente":
            estado = "vigente"
            mensaje = cancelacion or "El CFDI está vigente."
        elif normal == "cancelado":
            estado = "cancelado"
            mensaje = cancelacion or "El CFDI está cancelado."
        elif "no encontrado" in normal or codigo.upper().startswith("N"):
            estado = "no_encontrado"
            mensaje = estado_txt or "No se localizó el CFDI en el SAT."
        else:
            raise ErrorPacReintentable(
                f"El SAT devolvió un estatus de CFDI no reconocido: {estado_txt or codigo or 'vacío'}."
            )
        return {
            "uuid_cfdi": uuid_cfdi, "estado": estado,
            "codigo": codigo or estado_txt, "mensaje": mensaje[:500],
        }


def re_sub_espacios(texto: str) -> str:
    return "".join(texto.split())
