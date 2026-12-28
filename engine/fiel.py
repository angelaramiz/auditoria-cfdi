"""e.firma (FIEL) del contribuyente: carga, validación, firma y paquete para la bóveda.

La descarga masiva directa del SAT se autentica con la e.firma del RFC: el
certificado (.cer), la llave privada cifrada (.key) y su contraseña. Este módulo:

- carga y valida ambos archivos, verifica que la llave corresponda al
  certificado, extrae el RFC del titular y revisa la vigencia;
- firma con RSA-SHA1 (PKCS#1 v1.5), que es lo que exige el servicio del SAT;
- empaqueta los tres datos en un JSON en bytes para guardarlo cifrado en la
  bóveda (``secretos_boveda`` tipo ``fiel``) y lo vuelve a leer desde ahí.

La contraseña de la llave nunca sale del paquete cifrado ni se registra.
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
OID_RFC_SAT = "2.5.4.45"  # x500UniqueIdentifier: el SAT guarda aquí "RFC / CURP" o "RFC empresa / RFC representante"
DSN_POR_OMISION = "postgresql://auditoria:auditoria@127.0.0.1:5433/auditoria"
VERSION_PAQUETE = 1


class ErrorFiel(ValueError):
    """La e.firma no se pudo cargar, validar o empaquetar."""


class FielNoConfigurada(ErrorFiel):
    """La empresa no tiene una e.firma guardada en la bóveda."""


@dataclass(frozen=True)
class Fiel:
    """e.firma cargada y lista para firmar solicitudes del SAT."""

    rfc: str
    certificado: x509.Certificate = field(repr=False)
    cer_der: bytes = field(repr=False)
    llave: rsa.RSAPrivateKey = field(repr=False)
    _key_cifrada: bytes = field(repr=False, default=b"")
    _password: str = field(repr=False, default="")

    @property
    def titular(self) -> str:
        nombres = self.certificado.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(nombres[0].value) if nombres else ""

    @property
    def emisor(self) -> str:
        return self.certificado.issuer.rfc4514_string()

    @property
    def numero_serie(self) -> str:
        return str(self.certificado.serial_number)

    @property
    def numero_certificado(self) -> str:
        # El SAT identifica el certificado por su número de serie en decimal.
        return str(self.certificado.serial_number)

    @property
    def vigente_desde(self) -> datetime:
        return self.certificado.not_valid_before_utc

    @property
    def vigente_hasta(self) -> datetime:
        return self.certificado.not_valid_after_utc

    def certificado_base64(self) -> str:
        return base64.b64encode(self.cer_der).decode("ascii")

    def firmar_sha1(self, datos: bytes) -> str:
        firma = self.llave.sign(datos, padding.PKCS1v15(), hashes.SHA1())
        return base64.b64encode(firma).decode("ascii")

    def firmar_sha256(self, datos: bytes) -> str:
        firma = self.llave.sign(datos, padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(firma).decode("ascii")

    def a_paquete(self) -> bytes:
        """Serializa la e.firma a bytes JSON para guardarla cifrada en la bóveda."""
        return json.dumps(
            {
                "version": VERSION_PAQUETE,
                "rfc": self.rfc,
                "cer_base64": base64.b64encode(self.cer_der).decode("ascii"),
                "key_base64": base64.b64encode(self._key_cifrada).decode("ascii"),
                "password": self._password,
            },
            ensure_ascii=False,
        ).encode("utf-8")

    @classmethod
    def desde_paquete(cls, datos: bytes | str) -> "Fiel":
        """Lee el paquete JSON que guarda la bóveda y devuelve la e.firma validada."""
        if isinstance(datos, str):
            datos = datos.encode("utf-8")
        try:
            sobre = json.loads(datos.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ErrorFiel("El paquete de e.firma de la bóveda no es JSON válido.") from error
        if not isinstance(sobre, dict):
            raise ErrorFiel("El paquete de e.firma de la bóveda no tiene el formato esperado.")
        try:
            cer = base64.b64decode(str(sobre["cer_base64"]), validate=True)
            key = base64.b64decode(str(sobre["key_base64"]), validate=True)
            password = str(sobre["password"])
        except (KeyError, ValueError, TypeError) as error:
            raise ErrorFiel(
                "El paquete de e.firma debe incluir cer_base64, key_base64 y password."
            ) from error
        return cargar_fiel(cer, key, password, rfc=sobre.get("rfc"))


def _rfc_en_certificado(certificado: x509.Certificate) -> str | None:
    """Devuelve el RFC del titular como lo emite el SAT, o None si no lo trae.

    El SAT guarda en 2.5.4.45 (x500UniqueIdentifier) ``RFC / CURP`` o, en
    persona moral, ``RFC empresa / RFC representante``: se toma sólo lo anterior
    a ``/``. El campo 2.5.4.5 (serialNumber) se usa únicamente si su valor
    completo es un RFC (certificados legados); en el formato actual ahí va la
    CURP. Nunca se sustituye por un RFC indicado por el llamador.
    """
    try:
        atributos = list(certificado.subject)
    except Exception:  # noqa: BLE001 - certificados con codificaciones raras
        return None
    valores_sat = [
        str(getattr(a, "value", "") or "")
        for a in atributos
        if a.oid.dotted_string == OID_RFC_SAT
    ]
    for valor in valores_sat:
        antes = valor.split("/", 1)[0].strip().upper()
        if RFC_RE.fullmatch(antes):
            return antes
    for atributo in atributos:
        if atributo.oid == NameOID.SERIAL_NUMBER:
            valor = str(getattr(atributo, "value", "") or "").strip().upper()
            if RFC_RE.fullmatch(valor):
                return valor
    return None


def cargar_fiel(cer: bytes, key: bytes, password: str, rfc: str | None = None) -> Fiel:
    """Carga el .cer y el .key (DER o PEM), con su contraseña, y valida la pareja."""
    if not cer or not key:
        raise ErrorFiel("Faltan el certificado .cer o la llave privada .key de la e.firma.")
    if len(cer) > 512 * 1024 or len(key) > 512 * 1024:
        raise ErrorFiel("El certificado o la llave superan el tamaño máximo de la bóveda.")
    try:
        try:
            certificado = x509.load_der_x509_certificate(cer)
        except ValueError:
            certificado = x509.load_pem_x509_certificate(cer)
    except Exception as error:  # noqa: BLE001 - errores variados de cryptography
        raise ErrorFiel("El certificado .cer no es un certificado X.509 válido.") from error
    secreto = (password or "").encode("utf-8")
    try:
        try:
            llave = serialization.load_der_private_key(key, password=secreto)
        except ValueError:
            llave = serialization.load_pem_private_key(key, password=secreto)
    except Exception as error:  # noqa: BLE001
        raise ErrorFiel(
            "No se pudo abrir la llave privada .key; revisa que la contraseña sea correcta."
        ) from error
    if not isinstance(llave, rsa.RSAPrivateKey):
        raise ErrorFiel("La llave privada de la e.firma debe ser RSA.")
    publica_cert = certificado.public_key()
    if not isinstance(publica_cert, rsa.RSAPublicKey) or (
        publica_cert.public_numbers() != llave.public_key().public_numbers()
    ):
        raise ErrorFiel("La llave privada .key no corresponde al certificado .cer.")

    rfc_cert = _rfc_en_certificado(certificado)
    rfc_dado = str(rfc or "").strip().upper() or None
    if rfc_dado is not None and not RFC_RE.fullmatch(rfc_dado):
        raise ErrorFiel("El RFC indicado para la e.firma no tiene un formato válido.")
    if rfc_cert is None:
        raise ErrorFiel("El certificado no trae un RFC válido del titular en el formato del SAT.")
    if rfc_dado is not None and rfc_cert != rfc_dado:
        raise ErrorFiel(f"El certificado pertenece a {rfc_cert}, no a {rfc_dado}.")
    rfc_final = rfc_cert

    ahora = datetime.now(timezone.utc)
    if ahora > certificado.not_valid_after_utc:
        raise ErrorFiel(
            "La e.firma está vencida (vigente hasta "
            f"{certificado.not_valid_after_utc.date().isoformat()})."
        )
    if ahora < certificado.not_valid_before_utc:
        raise ErrorFiel(
            "La e.firma todavía no es válida (vigente desde "
            f"{certificado.not_valid_before_utc.date().isoformat()})."
        )
    return Fiel(
        rfc=rfc_final,
        certificado=certificado,
        cer_der=cer,
        llave=llave,
        _key_cifrada=key,
        _password=password or "",
    )


def cargar_fiel_boveda(tenant_id, dsn: str | None = None) -> Fiel:
    """Lee, descifra y valida la e.firma que la empresa tiene en la bóveda."""
    import psycopg
    from psycopg.rows import dict_row

    from boveda import boveda

    url = dsn or os.environ.get("DATABASE_URL") or DSN_POR_OMISION
    try:
        with psycopg.connect(url, row_factory=dict_row) as con:
            con.execute("SET ROLE rol_app")
            con.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
            fila = con.execute(
                "SELECT contenido_cifrado, metadata FROM secretos_boveda WHERE tipo = 'fiel'"
            ).fetchone()
    except psycopg.Error as error:
        raise ErrorFiel(f"No se pudo consultar la bóveda de la empresa: {error}") from error
    if not fila:
        raise FielNoConfigurada(
            "No hay e.firma guardada en la bóveda de esta empresa. Un administrador o fiscalista "
            "debe cargarla desde el escritorio con autorización de dos personas en /api/v1/boveda/fiel."
        )
    try:
        datos = boveda().descifrar(fila["contenido_cifrado"])
    except Exception as error:  # noqa: BLE001 - sobre corrupto o llave incorrecta
        raise ErrorFiel("No se pudo descifrar la e.firma guardada en la bóveda.") from error
    fiel = Fiel.desde_paquete(datos)
    rfc_empresa = str(empresa["rfc"]).strip().upper() if empresa else ""
    if rfc_empresa and fiel.rfc != rfc_empresa:
        raise ErrorFiel(
            f"La e.firma guardada pertenece a {fiel.rfc} y la empresa es {rfc_empresa}."
        )
    return fiel
