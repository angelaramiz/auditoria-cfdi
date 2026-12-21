"""Revocación de certificados por OCSP (opcional, verificación de la fuente de verdad).

Consulta al respondedor OCSP que el propio certificado indica en su extensión
AIA y verifica criptográficamente la respuesta (firmada por la autoridad
emisora o por un respondedor delegado con EKU id-kp-OCSPSigning). Usa
``red_segura`` con IP fijada y sin redirecciones; para OCSP se permite http a
IPs públicas porque la petición no lleva secretos y la respuesta va firmada.

Límites honestos: si el certificado no trae URL OCSP, el emisor no está entre
las raíces/AC cargadas, el respondedor no responde o la firma no es válida, el
resultado es ``no_verificable``, nunca una acusación.
"""

from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime, timezone
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID

import red_segura
import sellos

_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_CACHE_VENTANA = 300.0


def _entero_env(nombre: str, por_omision: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.environ.get(nombre, str(por_omision)))
    except (TypeError, ValueError):
        valor = por_omision
    return max(minimo, min(maximo, valor))


def _iso(valor: datetime | None) -> str | None:
    return valor.isoformat() if valor is not None else None


def _url_sin_query(url: str) -> str:
    return url.split("?", 1)[0]


def _urls_ocsp(cert: x509.Certificate) -> list[str]:
    try:
        aia = cert.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    except x509.ExtensionNotFound:
        return []
    urls: list[str] = []
    for acceso in aia:
        if acceso.access_method != AuthorityInformationAccessOID.OCSP:
            continue
        ubicacion = acceso.access_location
        if isinstance(ubicacion, x509.UniformResourceIdentifier):
            valor = str(ubicacion.value or "").strip()
            if valor and valor not in urls:
                urls.append(valor)
    return urls


def buscar_emisor(cert: x509.Certificate) -> x509.Certificate | None:
    """Busca entre las raíces/AC del SAT cargadas la que emitió el certificado."""
    for _nombre, candidato in sellos.certificados_raiz():
        try:
            cert.verify_directly_issued_by(candidato)
            return candidato
        except Exception:  # noqa: BLE001 - firma o nombre no coinciden
            continue
    return None


def _firma_valida(cert: x509.Certificate, respuesta: ocsp.OCSPResponse) -> bool:
    try:
        clave = cert.public_key()
        algoritmo = respuesta.signature_hash_algorithm
        if algoritmo is None:
            return False
        datos = respuesta.tbs_response_bytes
        firma = respuesta.signature
        if isinstance(clave, rsa.RSAPublicKey):
            clave.verify(firma, datos, padding.PKCS1v15(), algoritmo)
            return True
        if isinstance(clave, ec.EllipticCurvePublicKey):
            clave.verify(firma, datos, ec.ECDSA(algoritmo))
            return True
        return False
    except (InvalidSignature, ValueError, TypeError):
        return False
    except Exception:  # noqa: BLE001
        return False


def _respondedor_delegado_valido(candidato: x509.Certificate, emisor: x509.Certificate, ahora: datetime) -> bool:
    try:
        candidato.verify_directly_issued_by(emisor)
    except Exception:  # noqa: BLE001
        return False
    try:
        eku = candidato.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return False
    if ExtendedKeyUsageOID.OCSP_SIGNING not in eku:
        return False
    return candidato.not_valid_before_utc <= ahora <= candidato.not_valid_after_utc


def interpretar_respuesta(
    datos: bytes,
    cert: x509.Certificate,
    emisor: x509.Certificate,
    *,
    ahora: datetime | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Valida firma, vigencia y estado de una respuesta OCSP DER."""
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        respuesta = ocsp.load_der_ocsp_response(datos)
    except Exception as error:  # noqa: BLE001
        return {"estado": "no_verificable", "motivo": f"La respuesta OCSP no se pudo leer: {type(error).__name__}."}
    if respuesta.response_status != ocsp.OCSPResponseStatus.SUCCESSFUL:
        nombre = getattr(respuesta.response_status, "name", str(respuesta.response_status))
        return {"estado": "no_verificable", "motivo": f"El respondedor OCSP respondió {nombre}."}

    firmante: str | None = None
    if _firma_valida(emisor, respuesta):
        firmante = "emisor"
    else:
        for candidato in respuesta.certificates or []:
            if _respondedor_delegado_valido(candidato, emisor, ahora) and _firma_valida(candidato, respuesta):
                firmante = "respondedor_delegado"
                break
    if firmante is None:
        return {
            "estado": "no_verificable",
            "motivo": "La firma de la respuesta OCSP no es válida o no la emitió la autoridad del certificado.",
        }
    if int(respuesta.serial_number) != int(cert.serial_number):
        return {"estado": "no_verificable", "motivo": "La respuesta OCSP corresponde a otro número de serie."}

    siguiente = respuesta.next_update_utc
    if siguiente is not None and ahora > siguiente:
        return {"estado": "no_verificable", "motivo": "La respuesta OCSP está vencida (nextUpdate anterior a la hora actual)."}

    base: dict[str, Any] = {
        "url_respondedor": _url_sin_query(url or ""),
        "firmado_por": firmante,
        "producido_en": _iso(respuesta.produced_at_utc),
        "este_actualizado_en": _iso(respuesta.this_update_utc),
        "siguiente_actualizacion_en": _iso(siguiente),
        "serial": format(cert.serial_number, "x"),
    }
    estado = respuesta.certificate_status
    if estado == ocsp.OCSPCertStatus.GOOD:
        return {"estado": "vigente", **base}
    if estado == ocsp.OCSPCertStatus.REVOKED:
        motivo = respuesta.revocation_reason.name if respuesta.revocation_reason else "no_especificado"
        return {"estado": "revocado", "revocado_en": _iso(respuesta.revocation_time_utc), "motivo_revocacion": motivo, **base}
    return {"estado": "desconocido", "motivo": "El respondedor OCSP no conoce el estado de este certificado.", **base}


def _pedir_respuesta(url: str, peticion_der: bytes) -> bytes:
    _codigo, _cabeceras, datos = red_segura.pedir_http_publica(
        url,
        metodo="POST",
        cabeceras={"Content-Type": "application/ocsp-request", "Accept": "application/ocsp-response"},
        cuerpo=peticion_der,
        timeout=float(_entero_env("AUDITORIA_OCSP_TIMEOUT_SEG", 6, 1, 30)),
        exigir_https=False,
        permitir_http_publico=True,
        maximo_bytes=64 * 1024,
    )
    return datos


def consultar_revocacion(
    cert: x509.Certificate,
    emisor: x509.Certificate | None = None,
    *,
    transporte=None,
    ahora: datetime | None = None,
    usar_cache: bool = True,
) -> dict[str, Any]:
    """Consulta el estado de revocación del certificado en su respondedor OCSP.

    Devuelve ``{"estado": "vigente"|"revocado"|"desconocido"|"no_verificable", ...}``.
    ``transporte(url, peticion_der) -> respuesta_der`` permite inyectar un doble
    en pruebas sin tocar la red.
    """
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(timezone.utc)
    emisor = emisor or buscar_emisor(cert)
    if emisor is None:
        return {
            "estado": "no_verificable",
            "motivo": "No se encontró el certificado de la autoridad emisora entre las raíces/AC del SAT cargadas.",
        }
    urls = _urls_ocsp(cert)
    if not urls:
        return {"estado": "no_verificable", "motivo": "El certificado no indica una URL OCSP (AIA)."}

    clave_cache = (
        int(cert.serial_number),
        hashlib.sha256(emisor.public_bytes(serialization.Encoding.DER)).hexdigest()[:16],
    )
    if usar_cache and clave_cache in _CACHE:
        momento, guardado = _CACHE[clave_cache]
        if time.monotonic() - momento < _CACHE_VENTANA:
            return dict(guardado)

    try:
        peticion = ocsp.OCSPRequestBuilder().add_certificate(cert, emisor, hashes.SHA1()).build()
        peticion_der = peticion.public_bytes(serialization.Encoding.DER)
    except Exception as error:  # noqa: BLE001
        return {"estado": "no_verificable", "motivo": f"No se pudo construir la petición OCSP: {type(error).__name__}."}

    ultimo: dict[str, Any] = {"estado": "no_verificable", "motivo": "Sin respondedor OCSP disponible."}
    for url in urls:
        try:
            datos = transporte(url, peticion_der) if transporte is not None else _pedir_respuesta(url, peticion_der)
        except Exception as error:  # noqa: BLE001
            ultimo = {"estado": "no_verificable", "motivo": str(error)[:300] or "No se pudo conectar con el respondedor OCSP."}
            continue
        resultado = interpretar_respuesta(datos, cert, emisor, ahora=ahora, url=url)
        if resultado.get("estado") in ("vigente", "revocado", "desconocido"):
            _CACHE[clave_cache] = (time.monotonic(), dict(resultado))
            return resultado
        ultimo = resultado
    if usar_cache:
        _CACHE[clave_cache] = (time.monotonic(), dict(ultimo))
    return ultimo
