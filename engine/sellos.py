"""Verificación criptográfica de los sellos de un CFDI 4.0 o 3.3.

La fuente de verdad no puede dar por bueno un XML solo porque sus números
cuadran: cualquiera puede fabricar uno. Este módulo comprueba que el
comprobante fue sellado con la llave privada del certificado de sello digital
del emisor y que el TimbreFiscalDigital fue sellado por el certificado de
timbrado del SAT/PAC, usando las cadenas originales oficiales (XSLT del SAT).

Qué se verifica:

- **Certificado del emisor**: que sea X.509, que su número de certificado
  coincida con ``NoCertificado``, que el RFC del titular coincida con el del
  emisor y que estuviera vigente a la fecha de emisión.
- **Sello del emisor**: firma RSA (PKCS#1 v1.5, SHA-256) sobre la cadena
  original del CFDI 4.0 o 3.3, generada con la hoja XSLT oficial del SAT que
  corresponde a su versión.
- **Sello del SAT/PAC**: firma RSA (PKCS#1 v1.5, SHA-256) sobre la cadena
  original del TimbreFiscalDigital 1.1, con el certificado de timbrado cuyo
  número coincide con ``NoCertificadoSAT``. También que ``SelloCFD`` sea el
  mismo sello del comprobante.
- **Cadena de confianza**: que el certificado del emisor haya sido emitido por
  una autoridad certificadora del SAT de los certificados raíz de producción.

Límites honestos (se reportan como ``no_verificable``, nunca como acusación):

- solo CFDI 4.0 y 3.3 (otras versiones se siguen validando por estructura y
  datos);
- si el XML usa un complemento que las hojas locales del SAT de su versión no
  reconocen, no se genera la cadena para no acusar en falso;
- si el certificado de timbrado del PAC no está en la carpeta de certificados
  públicos, el sello del timbre queda pendiente de verificar;
- no se consulta revocación de certificados (OCSP) ni se valida el estado de
  vigencia actual, solo la vigencia a la fecha de emisión/timbrado.
"""

from __future__ import annotations

import base64
import hashlib
import os
import pathlib
import re
from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

RAIZ = pathlib.Path(__file__).resolve().parent
DIR_XSLT = RAIZ / "xslt"
DIR_CERTIFICADOS = RAIZ / "certificados_sat"
XSLT_CFDI = "cadenaoriginal_4_0.xslt"
XSLT_CFDI33 = "cadenaoriginal_3_3.xslt"
XSLT_TFD = "cadenaoriginal_TFD_1_1.xslt"
XSLT_POR_VERSION = {"4.0": XSLT_CFDI, "3.3": XSLT_CFDI33}

NS_CFDI4 = "http://www.sat.gob.mx/cfd/4"
NS_CFDI33 = "http://www.sat.gob.mx/cfd/3"
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"

RFC_RE = re.compile(r"[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}")
OID_RFC_SAT = "2.5.4.45"  # x500UniqueIdentifier: el SAT guarda aquí "RFC / CURP"

VERSIONES_SOPORTADAS = ("4.0", "3.3")


def _b64_resumen(valor: str | None, largo: int = 28) -> str:
    limpio = str(valor or "").strip()
    if not limpio:
        return "sin valor"
    return limpio if len(limpio) <= largo else limpio[:largo] + "…"


def _sha256(datos: bytes | str) -> str:
    if isinstance(datos, str):
        datos = datos.encode("utf-8")
    return hashlib.sha256(datos).hexdigest()


def _fecha_iso(texto: str | None) -> date | None:
    crudo = str(texto or "").strip()
    if len(crudo) < 10:
        return None
    try:
        return date.fromisoformat(crudo[:10])
    except ValueError:
        return None


@lru_cache(maxsize=8)
def _transformador(nombre: str):
    ruta = DIR_XSLT / nombre
    if not ruta.exists():
        raise FileNotFoundError(f"No existe la hoja XSLT oficial {ruta.name}.")
    return etree.XSLT(etree.parse(str(ruta)))


def cadena_original_cfdi(datos: bytes, version: str | None = None) -> str:
    """Cadena original del CFDI 4.0 o 3.3 según la secuencia oficial del SAT.

    La versión se toma de ``Comprobante@Version`` salvo que el llamador la
    indique (útil al firmar un borrador que todavía no la trae o al probar).
    """
    try:
        arbol = etree.fromstring(datos, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except (etree.XMLSyntaxError, ValueError) as error:
        raise ValueError(f"El XML no se pudo leer para generar la cadena original: {error}") from error
    version = str(version or arbol.get("Version") or "").strip()
    hoja = XSLT_POR_VERSION.get(version)
    if not hoja:
        raise ValueError(f"No hay cadena original local para CFDI versión {version or 'desconocida'}.")
    try:
        salida = str(_transformador(hoja)(arbol))
    except Exception as error:  # noqa: BLE001 - errores variados de libxslt
        raise ValueError(f"La hoja oficial del SAT falló al transformar el CFDI: {error}") from error
    cadena = salida.strip()
    if not (cadena.startswith("||") and cadena.endswith("||")):
        raise ValueError("La transformación no produjo una cadena original válida.")
    return cadena


def cadena_original_tfd(timbre) -> str:
    """Cadena original del TimbreFiscalDigital 1.1 (el timbre como raíz)."""
    if timbre is None:
        raise ValueError("El comprobante no tiene TimbreFiscalDigital.")
    arbol = etree.fromstring(etree.tostring(timbre), parser=etree.XMLParser(resolve_entities=False, no_network=True))
    try:
        salida = str(_transformador(XSLT_TFD)(arbol))
    except Exception as error:  # noqa: BLE001
        raise ValueError(f"La hoja oficial del SAT falló al transformar el timbre: {error}") from error
    cadena = salida.strip()
    if not (cadena.startswith("||") and cadena.endswith("||")):
        raise ValueError("La transformación no produjo una cadena de timbre válida.")
    return cadena


def numero_certificado(cert: x509.Certificate) -> str:
    """Número de certificado como lo usa el SAT: el serial en hexadecimal leído como ASCII."""
    hexa = format(cert.serial_number, "x")
    if len(hexa) % 2:
        hexa = "0" + hexa
    try:
        texto = bytes.fromhex(hexa).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return ""
    return texto if texto.isdigit() and 1 <= len(texto) <= 20 else ""


def cargar_certificado_base64(texto: str | None) -> x509.Certificate | None:
    """Convierte el atributo Certificado (base64 DER) en un certificado X.509."""
    crudo = str(texto or "").strip()
    if not crudo:
        return None
    try:
        datos = base64.b64decode(crudo, validate=True)
        return x509.load_der_x509_certificate(datos)
    except Exception:  # noqa: BLE001 - base64 o DER inválidos
        return None


def _leer_certificado(ruta: pathlib.Path) -> x509.Certificate | None:
    try:
        datos = ruta.read_bytes()
        try:
            return x509.load_pem_x509_certificate(datos)
        except ValueError:
            return x509.load_der_x509_certificate(datos)
    except Exception:  # noqa: BLE001 - archivo ilegible o que no es certificado
        return None


def _archivos_certificados(directorio: pathlib.Path) -> list[pathlib.Path]:
    if not directorio.is_dir():
        return []
    return sorted(
        ruta for ruta in directorio.iterdir()
        if ruta.is_file() and ruta.suffix.lower() in (".crt", ".cer", ".pem")
    )


def certificados_timbrado() -> dict[str, list[x509.Certificate]]:
    """Certificados públicos de timbrado (SAT/PAC) indexados por número de certificado.

    Busca en ``engine/certificados_sat/timbrado`` y en los directorios que indique
    ``AUDITORIA_CERTIFICADOS_SAT`` (separados por ``;`` o el separador del sistema).
    """
    tienda: dict[str, list[x509.Certificate]] = {}
    directorios = [DIR_CERTIFICADOS / "timbrado"]
    extra = os.environ.get("AUDITORIA_CERTIFICADOS_SAT", "").strip()
    if extra:
        directorios.extend(pathlib.Path(parte.strip()) for parte in re.split(r"[;%s]" % os.pathsep, extra) if parte.strip())
    for directorio in directorios:
        for ruta in _archivos_certificados(directorio):
            cert = _leer_certificado(ruta)
            if cert is None:
                continue
            numero = numero_certificado(cert)
            if numero:
                tienda.setdefault(numero, []).append(cert)
    return tienda


def certificados_raiz() -> list[tuple[str, x509.Certificate]]:
    """Autoridades certificadoras del SAT para validar la cadena de confianza."""
    tienda: list[tuple[str, x509.Certificate]] = []
    directorios = [DIR_CERTIFICADOS / "raices_prod"]
    extra = os.environ.get("AUDITORIA_CERTIFICADOS_SAT_RAICES", "").strip()
    if extra:
        directorios.extend(pathlib.Path(parte.strip()) for parte in re.split(r"[;%s]" % os.pathsep, extra) if parte.strip())
    for directorio in directorios:
        for ruta in _archivos_certificados(directorio):
            cert = _leer_certificado(ruta)
            if cert is not None:
                tienda.append((ruta.name, cert))
    return tienda


@lru_cache(maxsize=4)
def _namespaces_conocidos(version: str = "4.0") -> frozenset[str]:
    ruta = DIR_XSLT / XSLT_POR_VERSION.get(version, XSLT_CFDI)
    try:
        texto = ruta.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return frozenset()
    return frozenset(re.findall(r'xmlns:[A-Za-z0-9_.-]+="([^"]+)"', texto))


def _complementos_desconocidos(raiz, version: str = "4.0") -> list[str]:
    conocidos = _namespaces_conocidos(version)
    desconocidos: list[str] = []
    for complemento in raiz.findall(f"{{{etree.QName(raiz).namespace}}}Complemento"):
        for hijo in complemento:
            ns = etree.QName(hijo).namespace
            if not ns or ns == NS_TFD or ns in conocidos:
                continue
            if ns not in desconocidos:
                desconocidos.append(ns)
    return desconocidos


def _rfc_en_certificado(cert: x509.Certificate) -> str | None:
    try:
        atributos = list(cert.subject)
    except Exception:  # noqa: BLE001 - certificados con codificaciones raras
        return None
    preferidos = [a for a in atributos if a.oid.dotted_string == OID_RFC_SAT]
    otros = [a for a in atributos if a.oid.dotted_string in ("2.5.4.5",)]
    for atributo in preferidos + otros:
        valor = str(getattr(atributo, "value", "") or "")
        for parte in valor.split("/"):
            candidato = parte.strip().upper()
            if RFC_RE.fullmatch(candidato):
                return candidato
    return None


def _firmar_verifica(cert: x509.Certificate, firma_b64: str, cadena: str) -> tuple[bool, str]:
    if not isinstance(cert.public_key(), rsa.RSAPublicKey):
        return False, "El certificado no tiene una llave pública RSA."
    try:
        firma = base64.b64decode(firma_b64, validate=True)
    except (ValueError, TypeError):
        return False, "El sello no es base64 válido."
    if len(firma) < 128:
        return False, "El sello es demasiado corto para ser una firma RSA."
    try:
        cert.public_key().verify(firma, cadena.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        return True, "RSA-PKCS#1 v1.5 / SHA-256"
    except InvalidSignature:
        return False, "La firma no coincide con la cadena original ni con el certificado indicado."
    except Exception as error:  # noqa: BLE001 - algoritmo o llave no soportados
        return False, f"No se pudo comprobar la firma: {type(error).__name__}: {error}"


def _certificado_vigente(cert: x509.Certificate, dia: date | None) -> tuple[bool, str]:
    if dia is None:
        return False, "El comprobante no tiene una fecha legible para comparar la vigencia."
    try:
        desde = cert.not_valid_before_utc.date()
        hasta = cert.not_valid_after_utc.date()
    except Exception:  # noqa: BLE001
        return False, "No se pudo leer la vigencia del certificado."
    return desde <= dia <= hasta, f"vigente del {desde.isoformat()} al {hasta.isoformat()}; comprobante del {dia.isoformat()}"


def _datos_certificado(cert: x509.Certificate) -> dict[str, Any]:
    try:
        titular = cert.subject.rfc4514_string()
    except Exception:  # noqa: BLE001 - algunos certificados SAT traen texto no UTF-8
        titular = "(titular ilegible)"
    try:
        emisor = cert.issuer.rfc4514_string()
    except Exception:  # noqa: BLE001
        emisor = "(emisor ilegible)"
    return {
        "no_certificado": numero_certificado(cert),
        "titular": titular[:300],
        "emisor": emisor[:300],
        "rfc": _rfc_en_certificado(cert),
        "vigente_desde": cert.not_valid_before_utc.date().isoformat(),
        "vigente_hasta": cert.not_valid_after_utc.date().isoformat(),
        "huella_sha256": hashlib.sha256(cert.public_bytes(encoding=serialization.Encoding.DER)).hexdigest(),
    }


def _firma_por(cert: x509.Certificate, emisor: x509.Certificate) -> str:
    """Devuelve 'ok', 'firma_invalida' o 'no_soportado' al comprobar quién emitió cert."""
    try:
        cert.verify_directly_issued_by(emisor)
        return "ok"
    except InvalidSignature:
        return "firma_invalida"
    except Exception as error:  # noqa: BLE001 - algoritmo no soportado, nombres distintos, etc.
        if type(error).__name__ in ("ValueError", "TypeError"):
            return "firma_invalida"
        return "no_soportado"


def _cadena_confianza(cert: x509.Certificate, raices: list[tuple[str, x509.Certificate]], saltos: int = 4) -> dict[str, Any]:
    """Busca el camino de cert hasta una autoridad certificadora del SAT cargada."""
    actual = cert
    ruta: list[str] = []
    for _ in range(saltos):
        try:
            emisor_dn = actual.issuer
        except Exception:  # noqa: BLE001
            return {"estado": "no_verificable", "ruta": ruta, "motivo": "No se pudo leer el emisor del certificado."}
        candidatos = [(nombre, c) for nombre, c in raices if c.subject == emisor_dn]
        if not candidatos:
            if ruta:
                return {
                    "estado": "no_verificable", "ruta": ruta,
                    "motivo": "La cadena del certificado no llega a una autoridad raíz del SAT de las cargadas.",
                }
            return {
                "estado": "no_verificable", "ruta": ruta,
                "motivo": "La autoridad emisora del certificado no está entre los certificados raíz del SAT cargados.",
            }
        elegido = None
        for nombre, candidato in candidatos:
            if _firma_por(actual, candidato) == "ok":
                elegido = (nombre, candidato)
                break
        if elegido is None:
            return {
                "estado": "contradicho", "ruta": ruta, "autoridad": candidatos[0][0],
                "motivo": "La firma de la autoridad emisora sobre el certificado no es válida.",
            }
        nombre, candidato = elegido
        ruta.append(nombre)
        try:
            if candidato.subject == candidato.issuer:
                return {"estado": "confirmado", "ruta": ruta, "raiz": nombre}
        except Exception:  # noqa: BLE001
            return {"estado": "confirmado", "ruta": ruta, "raiz": nombre}
        actual = candidato
    return {"estado": "no_verificable", "ruta": ruta, "motivo": "La cadena de certificados excede la profundidad permitida."}


def _hecho(
    clave: str,
    etiqueta: str,
    afirmado: str | None,
    verdad: str | None,
    veredicto: str,
    motivo: str,
    evidencia: list[dict[str, Any]],
    causante: str | None = None,
) -> dict[str, Any]:
    if veredicto == "no_verificable":
        causante_final = "dato_faltante"
    elif veredicto == "contradicho":
        causante_final = causante or "emisor"
    else:
        causante_final = None
    return {
        "clave": clave,
        "etiqueta": etiqueta,
        "valor_afirmado": afirmado,
        "valor_verdad": verdad,
        "veredicto": veredicto,
        "causante": causante_final,
        "motivo": motivo,
        "evidencia": evidencia,
    }


def verificar_sellos(datos: bytes) -> list[dict[str, Any]]:
    """Devuelve los hechos criptográficos del XML (sin tocar la base de datos).

    Cada hecho trae ``clave``, ``etiqueta``, ``valor_afirmado``, ``valor_verdad``,
    ``veredicto``, ``causante``, ``motivo`` y ``evidencia``. Los veredictos son
    ``confirmado``, ``contradicho`` o ``no_verificable``.
    """
    hechos: list[dict[str, Any]] = []
    try:
        raiz = etree.fromstring(datos, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except Exception:  # noqa: BLE001 - un XML ilegible ya lo reporta el parser
        return hechos

    ns = etree.QName(raiz).namespace
    if ns not in (NS_CFDI4, NS_CFDI33):
        return hechos
    version = str(raiz.get("Version") or "").strip()
    emisor = raiz.find(f"{{{ns}}}Emisor")
    rfc_emisor = str(emisor.get("Rfc") or "").strip().upper() if emisor is not None else ""
    cert_atributo = str(raiz.get("Certificado") or "").strip()
    no_cert_cfdi = str(raiz.get("NoCertificado") or "").strip()
    sello_emisor = str(raiz.get("Sello") or "").strip()
    fecha_factura = _fecha_iso(raiz.get("Fecha"))

    cert_emisor = cargar_certificado_base64(cert_atributo)
    datos_cert = _datos_certificado(cert_emisor) if cert_emisor is not None else None

    # --- 1) Certificado del emisor -----------------------------------------
    if not cert_atributo:
        hechos.append(
            _hecho(
                "certificado_emisor", "Certificado de sello digital del emisor",
                "Certificado presente", "Sin certificado", "no_verificable",
                "El comprobante no trae el atributo Certificado; no se puede verificar la identidad del emisor.",
                [{"fuente": "xml_original", "valor": "sin Certificado", "referencia": "Comprobante@Certificado"}],
            )
        )
    elif cert_emisor is None or datos_cert is None:
        hechos.append(
            _hecho(
                "certificado_emisor", "Certificado de sello digital del emisor",
                f"Certificado {_b64_resumen(cert_atributo)}", "Certificado X.509 ilegible", "no_verificable",
                "El atributo Certificado no se pudo leer como un certificado X.509 válido (XML de ejemplo o certificado incompleto); no se puede verificar el sello.",
                [{"fuente": "xml_original", "valor": _b64_resumen(cert_atributo, 40), "referencia": "Comprobante@Certificado"}],
            )
        )
    else:
        numero_cert = datos_cert["no_certificado"]
        problemas: list[str] = []
        if not numero_cert:
            hechos.append(
                _hecho(
                    "certificado_emisor", "Certificado de sello digital del emisor",
                    f"NoCertificado {no_cert_cfdi or 'sin valor'}", "Número de certificado no derivable", "no_verificable",
                    "El certificado no usa el formato de número de certificado del SAT; no se puede comparar con NoCertificado.",
                    [{"fuente": "criptografia", "valor": datos_cert, "referencia": "Certificado del emisor"}],
                )
            )
        else:
            if no_cert_cfdi and numero_cert != no_cert_cfdi:
                problemas.append(f"El número de certificado del comprobante ({no_cert_cfdi}) no coincide con el del certificado ({numero_cert}).")
            if rfc_emisor and datos_cert["rfc"] and datos_cert["rfc"] != rfc_emisor:
                problemas.append(
                    f"El RFC del certificado ({datos_cert['rfc']}) no corresponde al RFC del emisor del comprobante ({rfc_emisor})."
                )
            vigente, detalle_vigencia = _certificado_vigente(cert_emisor, fecha_factura)
            if not vigente:
                problemas.append(f"El certificado del emisor no estaba vigente a la fecha de emisión: {detalle_vigencia}.")
            evidencia = [
                {"fuente": "criptografia", "valor": datos_cert, "referencia": "Certificado del emisor (Comprobante@Certificado)"},
                {"fuente": "xml_original", "valor": f"NoCertificado {no_cert_cfdi or 'sin valor'}", "referencia": "Comprobante@NoCertificado"},
            ]
            afirmado = f"NoCertificado {no_cert_cfdi or 'sin valor'}"
            verdad = f"NoCertificado {numero_cert}" + (f", RFC {datos_cert['rfc']}" if datos_cert["rfc"] else "") + f", {detalle_vigencia}"
            if problemas:
                hechos.append(
                    _hecho(
                        "certificado_emisor", "Certificado de sello digital del emisor",
                        afirmado, verdad, "contradicho", " ".join(problemas), evidencia, causante="emisor",
                    )
                )
            else:
                hechos.append(
                    _hecho(
                        "certificado_emisor", "Certificado de sello digital del emisor",
                        afirmado, verdad, "confirmado",
                        "El certificado del emisor corresponde al número de certificado, al RFC y a la fecha de emisión del comprobante.",
                        evidencia,
                    )
                )

    # --- 2) Sello del emisor ------------------------------------------------
    evidencia_sello = {
        "algoritmo": "RSA-PKCS#1 v1.5 / SHA-256",
        "sello": _b64_resumen(sello_emisor, 40),
        "certificado_huella_sha256": datos_cert["huella_sha256"] if datos_cert else None,
    }
    if not sello_emisor:
        hechos.append(
            _hecho(
                "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                "Sello presente", "Sin sello", "no_verificable",
                "El comprobante no trae sello digital del emisor; no hay firma que verificar.",
                [{"fuente": "xml_original", "valor": "sin Sello", "referencia": "Comprobante@Sello"}],
            )
        )
    elif cert_emisor is None:
        hechos.append(
            _hecho(
                "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                f"Sello {_b64_resumen(sello_emisor)}", "Sin certificado legible", "no_verificable",
                "Sin el certificado del emisor no se puede verificar el sello del comprobante.",
                [{"fuente": "xml_original", "valor": _b64_resumen(sello_emisor), "referencia": "Comprobante@Sello"}],
            )
        )
    elif version not in VERSIONES_SOPORTADAS:
        hechos.append(
            _hecho(
                "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                f"Sello {_b64_resumen(sello_emisor)}", "Versión sin cadena local", "no_verificable",
                f"La cadena original local cubre CFDI {', '.join(VERSIONES_SOPORTADAS)}; este comprobante es versión {version or 'desconocida'}.",
                [{"fuente": "xml_original", "valor": f"CFDI {version}", "referencia": "Comprobante@Version"}],
            )
        )
    else:
        desconocidos = _complementos_desconocidos(raiz, version)
        if desconocidos:
            hechos.append(
                _hecho(
                    "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                    f"Sello {_b64_resumen(sello_emisor)}", "Complemento no reconocido", "no_verificable",
                    "El XML incluye complementos que la cadena original local no reconoce ("
                    + ", ".join(desconocidos[:3])
                    + "); no se verifica el sello para no acusar en falso.",
                    [{"fuente": "xml_original", "valor": desconocidos, "referencia": "cfdi:Complemento"}],
                )
            )
        else:
            try:
                cadena = cadena_original_cfdi(datos, version)
            except ValueError as error:
                hechos.append(
                    _hecho(
                        "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                        f"Sello {_b64_resumen(sello_emisor)}", "Cadena original no generada", "no_verificable",
                        str(error)[:500],
                        [{"fuente": "xml_original", "valor": _b64_resumen(sello_emisor), "referencia": "Comprobante@Sello"}],
                    )
                )
            else:
                ok, detalle = _firmar_verifica(cert_emisor, sello_emisor, cadena)
                evidencia_cadena = {
                    **evidencia_sello,
                    "cadena_original_longitud": len(cadena),
                    "cadena_original_sha256": _sha256(cadena),
                    "cadena_original_inicio": cadena[:120],
                }
                if ok:
                    hechos.append(
                        _hecho(
                            "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                            f"Sello {_b64_resumen(sello_emisor)}",
                            f"Firma válida sobre la cadena original ({len(cadena)} caracteres, SHA-256 {_sha256(cadena)[:16]}…)",
                            "confirmado",
                            "El sello del emisor corresponde a la cadena original del comprobante con el certificado del emisor.",
                            [{"fuente": "criptografia", "valor": evidencia_cadena, "referencia": f"Cadena original oficial del CFDI {version}"}],
                        )
                    )
                else:
                    hechos.append(
                        _hecho(
                            "sello_emisor", "Sello digital del emisor (RSA-SHA256)",
                            f"Sello {_b64_resumen(sello_emisor)}", "Firma inválida", "contradicho",
                            f"El sello del emisor no corresponde a la cadena original del comprobante con su certificado: {detalle} El XML pudo ser alterado después de sellarse.",
                            [{"fuente": "criptografia", "valor": evidencia_cadena, "referencia": f"Cadena original oficial del CFDI {version}"}],
                            causante="emisor",
                        )
                    )

    # --- 3) Sello del SAT / PAC del timbre ---------------------------------
    timbre = raiz.find(f".//{{{NS_TFD}}}TimbreFiscalDigital")
    if timbre is None:
        hechos.append(
            _hecho(
                "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                "Timbre presente", "Sin TimbreFiscalDigital", "no_verificable",
                "El comprobante no trae TimbreFiscalDigital; no hay sello del SAT que verificar.",
                [{"fuente": "xml_original", "valor": "sin timbre", "referencia": "cfdi:Complemento"}],
            )
        )
    else:
        sello_sat = str(timbre.get("SelloSAT") or "").strip()
        sello_cfd = str(timbre.get("SelloCFD") or "").strip()
        no_cert_sat = str(timbre.get("NoCertificadoSAT") or "").strip()
        fecha_timbrado = _fecha_iso(timbre.get("FechaTimbrado"))
        version_tfd = str(timbre.get("Version") or "").strip()
        uuid_tfd = str(timbre.get("UUID") or "").strip()
        evidencia_tfd = {
            "algoritmo": "RSA-PKCS#1 v1.5 / SHA-256",
            "sello_sat": _b64_resumen(sello_sat, 40),
            "no_certificado_sat": no_cert_sat or "sin valor",
            "fecha_timbrado": str(timbre.get("FechaTimbrado") or ""),
            "uuid": uuid_tfd,
            "rfc_prov_certif": str(timbre.get("RfcProvCertif") or ""),
        }
        if cert_emisor is None:
            # Sin un certificado del emisor legible el XML no es un comprobante
            # verificable (p. ej. un XML de ejemplo). No se acusa al timbre para
            # no inventar contradicciones donde solo faltan fuentes.
            hechos.append(
                _hecho(
                    "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                    f"SelloSAT {_b64_resumen(sello_sat)}", "Sin certificado del emisor legible", "no_verificable",
                    "El comprobante no tiene un certificado del emisor legible (XML de ejemplo o certificado incompleto); no se verifica que el timbre corresponda a este comprobante.",
                    [{"fuente": "xml_original", "valor": evidencia_tfd, "referencia": "TimbreFiscalDigital"}],
                )
            )
        elif sello_emisor and sello_cfd and sello_cfd != sello_emisor:
            hechos.append(
                _hecho(
                    "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                    f"SelloSAT {_b64_resumen(sello_sat)}", "SelloCFD distinto del sello del comprobante", "contradicho",
                    "El SelloCFD del timbre no coincide con el Sello del comprobante; el timbre no corresponde a este XML.",
                    [{"fuente": "criptografia", "valor": {**evidencia_tfd, "sello_cfd": _b64_resumen(sello_cfd, 40)}, "referencia": "TimbreFiscalDigital@SelloCFD"}],
                    causante="emisor",
                )
            )
        elif not sello_sat:
            hechos.append(
                _hecho(
                    "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                    "SelloSAT presente", "Sin SelloSAT", "no_verificable",
                    "El timbre no trae sello del SAT/PAC; no hay firma que verificar.",
                    [{"fuente": "xml_original", "valor": evidencia_tfd, "referencia": "TimbreFiscalDigital"}],
                )
            )
        elif version_tfd != "1.1":
            hechos.append(
                _hecho(
                    "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                    f"SelloSAT {_b64_resumen(sello_sat)}", "Versión de timbre no soportada", "no_verificable",
                    f"La cadena local del timbre es para la versión 1.1; el timbre es versión {version_tfd or 'desconocida'}.",
                    [{"fuente": "xml_original", "valor": evidencia_tfd, "referencia": "TimbreFiscalDigital@Version"}],
                )
            )
        else:
            try:
                cadena_tfd = cadena_original_tfd(timbre)
            except ValueError as error:
                hechos.append(
                    _hecho(
                        "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                        f"SelloSAT {_b64_resumen(sello_sat)}", "Cadena del timbre no generada", "no_verificable",
                        str(error)[:500],
                        [{"fuente": "xml_original", "valor": evidencia_tfd, "referencia": "TimbreFiscalDigital"}],
                    )
                )
            else:
                candidatos = certificados_timbrado().get(no_cert_sat, [])
                evidencia_cadena_tfd = {
                    **evidencia_tfd,
                    "cadena_tfd_longitud": len(cadena_tfd),
                    "cadena_tfd_sha256": _sha256(cadena_tfd),
                    "cadena_tfd_inicio": cadena_tfd[:120],
                }
                if not candidatos:
                    hechos.append(
                        _hecho(
                            "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                            f"SelloSAT {_b64_resumen(sello_sat)}", f"Certificado de timbrado {no_cert_sat or 'sin número'} no cargado",
                            "no_verificable",
                            f"No está cargado el certificado público de timbrado con número {no_cert_sat or 'sin valor'}; agrégalo a la carpeta de certificados SAT/PAC para verificar el sello del timbre. No es una contradicción.",
                            [{"fuente": "criptografia", "valor": evidencia_cadena_tfd, "referencia": "Cadena original oficial del TimbreFiscalDigital 1.1"}],
                        )
                    )
                else:
                    firmas = [_firmar_verifica(c, sello_sat, cadena_tfd) for c in candidatos]
                    ok = any(resultado for resultado, _ in firmas)
                    detalle = next((detalle for resultado, detalle in firmas if resultado), firmas[0][1])
                    cert_ok = next((c for c, (resultado, _) in zip(candidatos, firmas) if resultado), candidatos[0])
                    vigente_sat, detalle_vigencia_sat = _certificado_vigente(cert_ok, fecha_timbrado)
                    datos_sat = _datos_certificado(cert_ok)
                    if ok and vigente_sat:
                        hechos.append(
                            _hecho(
                                "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                                f"SelloSAT {_b64_resumen(sello_sat)}",
                                f"Firma válida del timbre con el certificado {no_cert_sat} (SHA-256 {_sha256(cadena_tfd)[:16]}…)",
                                "confirmado",
                                "El sello del timbre corresponde a la cadena original del TimbreFiscalDigital y al certificado de timbrado cargado.",
                                [{"fuente": "criptografia", "valor": {**evidencia_cadena_tfd, "certificado_timbrado": datos_sat}, "referencia": "Cadena original oficial del TimbreFiscalDigital 1.1"}],
                            )
                        )
                    elif ok and not vigente_sat:
                        hechos.append(
                            _hecho(
                                "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                                f"SelloSAT {_b64_resumen(sello_sat)}", f"Certificado de timbrado {no_cert_sat} fuera de vigencia", "contradicho",
                                f"La firma del timbre es matemáticamente válida, pero el certificado de timbrado {no_cert_sat} no estaba vigente a la fecha de timbrado: {detalle_vigencia_sat}.",
                                [{"fuente": "criptografia", "valor": {**evidencia_cadena_tfd, "certificado_timbrado": datos_sat}, "referencia": "TimbreFiscalDigital@FechaTimbrado"}],
                                causante="emisor",
                            )
                        )
                    else:
                        hechos.append(
                            _hecho(
                                "sello_sat", "Sello del SAT/PAC del timbre (RSA-SHA256)",
                                f"SelloSAT {_b64_resumen(sello_sat)}", "Firma del timbre inválida", "contradicho",
                                f"El sello del timbre no corresponde a la cadena original del TimbreFiscalDigital con el certificado de timbrado {no_cert_sat}: {detalle}",
                                [{"fuente": "criptografia", "valor": {**evidencia_cadena_tfd, "certificado_timbrado": datos_sat}, "referencia": "Cadena original oficial del TimbreFiscalDigital 1.1"}],
                                causante="emisor",
                            )
                        )

    # --- 4) Cadena de confianza del certificado del emisor ------------------
    if cert_emisor is None or datos_cert is None:
        hechos.append(
            _hecho(
                "cadena_confianza", "Cadena de confianza del certificado del emisor",
                "Certificado del emisor", "Sin certificado legible", "no_verificable",
                "Sin un certificado del emisor legible no hay cadena de confianza que validar contra las autoridades del SAT.",
                [{"fuente": "xml_original", "valor": _b64_resumen(cert_atributo, 40), "referencia": "Comprobante@Certificado"}],
            )
        )
    else:
        raices = certificados_raiz()
        if not raices:
            hechos.append(
                _hecho(
                    "cadena_confianza", "Cadena de confianza del certificado del emisor",
                    f"Titular {datos_cert['titular'][:80]}", "Sin certificados raíz del SAT cargados", "no_verificable",
                    "No hay certificados raíz del SAT cargados para validar quién emitió el certificado del emisor.",
                    [{"fuente": "criptografia", "valor": datos_cert, "referencia": "Certificado del emisor"}],
                )
            )
        else:
            cadena = _cadena_confianza(cert_emisor, raices)
            afirmado = f"Emisor del certificado: {datos_cert['emisor'][:160]}"
            if cadena["estado"] == "confirmado":
                hechos.append(
                    _hecho(
                        "cadena_confianza", "Cadena de confianza del certificado del emisor",
                        afirmado, "Cadena válida hasta " + " → ".join(cadena["ruta"]), "confirmado",
                        "El certificado del emisor fue emitido por una autoridad certificadora del SAT de los certificados raíz de producción.",
                        [{"fuente": "criptografia", "valor": {"ruta": cadena["ruta"], "certificado": datos_cert}, "referencia": "Cert_Prod del SAT"}],
                    )
                )
            elif cadena["estado"] == "contradicho":
                hechos.append(
                    _hecho(
                        "cadena_confianza", "Cadena de confianza del certificado del emisor",
                        afirmado, "Firma de la autoridad emisora inválida", "contradicho",
                        "El certificado del emisor declara una autoridad emisora del SAT, pero su firma no es válida.",
                        [{"fuente": "criptografia", "valor": {"ruta": cadena["ruta"], "autoridad": cadena.get("autoridad"), "certificado": datos_cert}, "referencia": "Cert_Prod del SAT"}],
                        causante="emisor",
                    )
                )
            else:
                hechos.append(
                    _hecho(
                        "cadena_confianza", "Cadena de confianza del certificado del emisor",
                        afirmado, "Cadena no confirmada con las raíces cargadas", "no_verificable",
                        cadena["motivo"] + " No es una contradicción por sí sola.",
                        [{"fuente": "criptografia", "valor": {"ruta": cadena["ruta"], "certificado": datos_cert}, "referencia": "Cert_Prod del SAT"}],
                    )
                )
    return hechos


def estado_certificados() -> dict[str, Any]:
    """Pequeño resumen de los certificados públicos cargados (para diagnóstico)."""
    timbrado = certificados_timbrado()
    raices = certificados_raiz()
    return {
        "xslt_cfdi_disponible": (DIR_XSLT / XSLT_CFDI).exists(),
        "xslt_cfdi_33_disponible": (DIR_XSLT / XSLT_CFDI33).exists(),
        "xslt_tfd_disponible": (DIR_XSLT / XSLT_TFD).exists(),
        "certificados_timbrado": {
            numero: [_datos_certificado(c) for c in certs] for numero, certs in timbrado.items()
        },
        "raices_sat": len(raices),
        "directorio_certificados": str(DIR_CERTIFICADOS),
    }
