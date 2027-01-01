"""Conciliación bancaria de solo lectura compartida por el puente.

Auditoría sigue siendo el único dueño del cálculo de ``banco.py``. Expone el
reporte del mes por la ruta de servicio del puente con la cuenta enmascarada
(solo últimos 4) y sin CLABE. Contabilidad solo consulta esa ruta y compara las
facturas enlazadas contra sus propias facturas, sin guardar copia del banco ni
escribir en su base.

Reglas de confidencialidad:
- toda cuenta bancaria sale como ``****`` + últimos 4;
- nunca se envía el campo ``clabe`` ni su valor;
- los errores no incluyen el token de enlace.
"""

from __future__ import annotations

import copy
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

SERVICIO_REMOTO = "auditoria"
TIMEOUT_SEGUNDOS = 6.0
TEXTO_SE_CONCILIA = "Se concilia en Auditoría"
AVISO_MES_CERRADO = (
    "El mes está cerrado en Contabilidad: la conciliación bancaria es información actual "
    "de Auditoría y no forma parte de la foto ni del hash del cierre."
)
CLAVES_CUENTA = ("cuenta", "cuenta_numero", "numero_cuenta")
CLAVES_FECHA = {
    "fecha", "fecha_valor", "fecha_pago", "periodo_desde", "periodo_hasta",
    "generado_en", "consultado_en", "conciliado_en", "importado_en",
}
CLAVES_IMPORTE = {
    "importe", "importe_objetivo", "importe_movimiento", "importe_total",
    "diferencia", "diferencia_absoluta", "saldo", "saldo_inicial", "saldo_final",
    "saldo_anterior", "saldo_insoluto", "total", "subtotal", "monto_total",
    "total_abonos", "total_cargos", "conciliados_importe", "sin_conciliar_importe",
    "importe_objetivo_total", "imp_pagado",
}
ETIQUETAS_NUMERO = {
    "CTA", "CLABE", "CUENTA", "CLAVE", "RASTREO", "TRAB", "TARJ", "TARJETA",
    "AMEX", "VISA", "MASTERCARD", "MC", "BANAMEX", "BANORTE", "SANTANDER",
    "REF", "REFERENCIA", "FOLIO", "FACT", "FACTURA", "AUT", "AUTORIZACION",
    "OPERACION", "TRANSFER", "TRANSF", "TRANSFERENCIA", "DEPOSITO", "CHEQUE",
    "PAGO", "COBRO", "ORDEN", "PEDIDO", "POLIZA", "CONTRATO", "NUM", "ID",
}
_RE_UUID = re.compile(
    r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9A-Za-z])"
)
_RE_FECHA_ISO = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}")
_RE_ALFANUMERICO = re.compile(r"(?<![0-9A-Za-z])[0-9A-Za-z]{6,30}(?![0-9A-Za-z])")
_RE_SECUENCIA_DIGITOS = re.compile(r"\d(?:[ \t-]*\d){9,}")


class ErrorBancoContabilidad(ValueError):
    """La conciliación bancaria no está disponible o llegó inválida."""


def _validar_periodo(anio: Any, mes: Any) -> tuple[int, int]:
    if isinstance(anio, bool) or isinstance(mes, bool):
        raise ErrorBancoContabilidad("El periodo solicitado no es válido.")
    try:
        anio_ok, mes_ok = int(anio), int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorBancoContabilidad("El periodo solicitado no es válido.") from error
    if not (2000 <= anio_ok <= 2100 and 1 <= mes_ok <= 12):
        raise ErrorBancoContabilidad("El periodo solicitado no es válido.")
    return anio_ok, mes_ok


def _fechas_periodo(anio: int, mes: int) -> tuple[date, date]:
    desde = date(anio, mes, 1)
    hasta = date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1)
    return desde, date.fromordinal(hasta.toordinal() - 1)


def ultimos4(valor: Any) -> str:
    """Deja visible solo los últimos 4 caracteres de la cuenta, con prefijo ****."""
    texto = " ".join(str(valor or "").split())
    if not texto:
        return ""
    if texto.startswith("****"):
        return texto
    return "****" + texto[-4:]


def _marcador(indice: int) -> str:
    letras = ""
    numero = indice
    while True:
        letras = chr(ord("a") + (numero % 26)) + letras
        numero //= 26
        if numero == 0:
            break
    return f"\x1e{letras}\x1f"


def _parece_clave_rastreo(token: str) -> bool:
    """Clave SPEI alfanumérica (hasta 30); no confunde etiquetas como CTA o CLABE."""
    if not (6 <= len(token) <= 30):
        return False
    if not (any(c.isalpha() for c in token) and any(c.isdigit() for c in token)):
        return False
    prefijo = re.match(r"[A-Za-z]+", token)
    if prefijo and prefijo.group(0).upper() in ETIQUETAS_NUMERO:
        return False
    return True


def _limpiar_texto(texto: str, reemplazos: list[tuple[str, str]]) -> str:
    resultado = texto
    for original, mascara in reemplazos:
        if original and original in resultado:
            resultado = resultado.replace(original, mascara)
    salvados: list[str] = []

    def guardar(coincidencia: re.Match[str]) -> str:
        salvados.append(coincidencia.group(0))
        return _marcador(len(salvados) - 1)

    resultado = _RE_UUID.sub(guardar, resultado)
    resultado = _RE_FECHA_ISO.sub(guardar, resultado)
    resultado = _RE_ALFANUMERICO.sub(
        lambda coincidencia: (
            guardar(coincidencia)
            if _parece_clave_rastreo(coincidencia.group(0))
            else coincidencia.group(0)
        ),
        resultado,
    )

    def enmascarar(coincidencia: re.Match[str]) -> str:
        digitos = re.sub(r"\D", "", coincidencia.group(0))
        return "****" + digitos[-4:]

    resultado = _RE_SECUENCIA_DIGITOS.sub(enmascarar, resultado)
    for indice, valor in enumerate(salvados):
        resultado = resultado.replace(_marcador(indice), valor)
    return resultado


def _es_clave_rastreo(minuscula: str) -> bool:
    compacta = minuscula.replace("_", "")
    return compacta in (
        "claverastreo", "claverastreospei", "rastreo", "referenciaspei",
    )


def _es_clave_importe(minuscula: str) -> bool:
    return (
        minuscula in CLAVES_IMPORTE
        or minuscula.startswith("importe_")
        or minuscula.endswith("_importe")
    )


def _reemplazos(cuentas_sensibles: Any) -> list[tuple[str, str]]:
    pares: dict[str, str] = {}
    for valor in cuentas_sensibles or []:
        original = str(valor or "").strip()
        if not original:
            continue
        digitos = re.sub(r"\D", "", original)
        if len(digitos) >= 18 and len(digitos) == len(original.replace(" ", "")):
            pares[original] = "****"
        else:
            pares[original] = ultimos4(original)
    return sorted(pares.items(), key=lambda par: len(par[0]), reverse=True)


def sanitizar_reporte(reporte: Any, cuentas_sensibles: Any = ()) -> Any:
    """Copia el reporte enmascarando cuentas, eliminando CLABE y limpiando textos."""
    reemplazos = _reemplazos(cuentas_sensibles)

    def limpiar(valor: Any) -> Any:
        if isinstance(valor, dict):
            salida: dict[str, Any] = {}
            for clave, dato in valor.items():
                nombre = str(clave)
                minuscula = nombre.lower()
                if "clabe" in minuscula:
                    continue
                if minuscula in CLAVES_CUENTA and isinstance(dato, (str, int)):
                    salida[clave] = ultimos4(dato)
                elif isinstance(dato, str):
                    if (
                        _es_clave_rastreo(minuscula)
                        or minuscula in CLAVES_FECHA
                        or minuscula.startswith("fecha_")
                        or _es_clave_importe(minuscula)
                    ):
                        salida[clave] = dato
                    else:
                        salida[clave] = _limpiar_texto(dato, reemplazos)
                else:
                    salida[clave] = limpiar(dato)
            return salida
        if isinstance(valor, list):
            return [limpiar(item) for item in valor]
        if isinstance(valor, tuple):
            return [limpiar(item) for item in valor]
        if isinstance(valor, str):
            return _limpiar_texto(valor, reemplazos)
        return valor

    return limpiar(reporte)


def armar_sobre_auditoria(
    empresa: dict,
    reporte: dict,
    cuentas_sensibles: Any = (),
    *,
    generado_en: datetime | None = None,
) -> dict:
    """Sobre de servicio que Auditoría devuelve a Contabilidad por el puente."""
    momento = generado_en or datetime.now(timezone.utc)
    if isinstance(momento, datetime) and momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    periodo = reporte.get("periodo") if isinstance(reporte, dict) else {}
    if not isinstance(periodo, dict):
        periodo = {}
    return {
        "servicio": "auditoria",
        "version": 1,
        "empresa": {
            "rfc": str((empresa or {}).get("rfc") or "").strip(),
            "nombre": str((empresa or {}).get("nombre") or "").strip(),
        },
        "periodo": {
            "anio": periodo.get("anio"),
            "mes": periodo.get("mes"),
            "desde": periodo.get("desde"),
            "hasta": periodo.get("hasta"),
        },
        "generado_en": momento.isoformat(),
        "reporte": sanitizar_reporte(reporte, cuentas_sensibles),
    }


def _entero_no_negativo(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0


def _importe_texto(valor: Any) -> bool:
    if not isinstance(valor, str) or not valor.strip():
        return False
    try:
        numero = Decimal(valor)
    except (InvalidOperation, ValueError):
        return False
    return numero.is_finite()


def _fecha_iso(valor: Any) -> date | None:
    if not isinstance(valor, str) or len(valor) != 10:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


def _fecha_hora_texto(valor: Any) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorBancoContabilidad("Auditoría devolvió una fecha de generación inválida en la conciliación bancaria.")
    texto = valor.strip()
    if texto.endswith("Z"):
        texto = texto[:-1] + "+00:00"
    try:
        fecha = datetime.fromisoformat(texto)
    except ValueError as error:
        raise ErrorBancoContabilidad("Auditoría devolvió una fecha de generación inválida en la conciliación bancaria.") from error
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc).isoformat()


def _validar_periodo_respuesta(
    periodo: Any,
    anio: int,
    mes: int,
    esperado_desde: date,
    esperado_hasta: date,
    *,
    contexto: str,
) -> None:
    if not isinstance(periodo, dict):
        raise ErrorBancoContabilidad(f"Auditoría devolvió un periodo inválido en {contexto} de la conciliación bancaria.")
    anio_resp, mes_resp = periodo.get("anio"), periodo.get("mes")
    if not isinstance(anio_resp, int) or isinstance(anio_resp, bool) or not isinstance(mes_resp, int) or isinstance(mes_resp, bool):
        raise ErrorBancoContabilidad(f"Auditoría devolvió un periodo inválido en {contexto} de la conciliación bancaria.")
    desde = _fecha_iso(periodo.get("desde"))
    hasta = _fecha_iso(periodo.get("hasta"))
    if desde is None or hasta is None:
        raise ErrorBancoContabilidad(f"Auditoría devolvió fechas inválidas en {contexto} de la conciliación bancaria.")
    if (anio_resp, mes_resp, desde, hasta) != (anio, mes, esperado_desde, esperado_hasta):
        raise ErrorBancoContabilidad("Auditoría devolvió la conciliación bancaria de otro periodo.")


def _validar_resumen(resumen: Any) -> None:
    if not isinstance(resumen, dict):
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: falta el resumen.")
    for campo in ("movimientos", "conciliados", "sin_conciliar"):
        if not _entero_no_negativo(resumen.get(campo)):
            raise ErrorBancoContabilidad(f"Auditoría devolvió una conciliación bancaria inválida: resumen.{campo}.")
    por_moneda = resumen.get("por_moneda")
    if not isinstance(por_moneda, dict):
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: resumen.por_moneda.")
    for moneda, datos in por_moneda.items():
        if not isinstance(moneda, str) or not isinstance(datos, dict):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: moneda del resumen.")
        for movimiento in ("abonos", "cargos"):
            bloque = datos.get(movimiento)
            if (
                not isinstance(bloque, dict)
                or not _entero_no_negativo(bloque.get("count"))
                or not _importe_texto(bloque.get("importe"))
            ):
                raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: movimiento del resumen.")
        for campo in ("conciliados", "sin_conciliar"):
            if not _entero_no_negativo(datos.get(campo)):
                raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: conteo por moneda.")
        for campo in ("conciliados_importe", "sin_conciliar_importe", "diferencia_absoluta"):
            if not _importe_texto(datos.get(campo)):
                raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: importe por moneda.")
        if not isinstance(datos.get("conciliado_al_centavo"), bool):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: conciliado_al_centavo.")


def _validar_reporte(
    reporte: Any,
    anio: int,
    mes: int,
    empresa_rfc: str,
    esperado_desde: date,
    esperado_hasta: date,
) -> None:
    if not isinstance(reporte, dict):
        raise ErrorBancoContabilidad("Auditoría no devolvió un reporte de conciliación bancaria válido.")
    _validar_periodo_respuesta(
        reporte.get("periodo"), anio, mes, esperado_desde, esperado_hasta, contexto="el reporte"
    )
    periodo = reporte["periodo"]
    rfc_reporte = periodo.get("empresa_rfc")
    if not isinstance(rfc_reporte, str) or not rfc_reporte.strip():
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: falta el RFC de empresa.")
    if rfc_reporte.strip().upper() != str(empresa_rfc).strip().upper():
        raise ErrorBancoContabilidad("Auditoría devolvió la conciliación bancaria de otra empresa.")
    cuentas = reporte.get("cuentas")
    if not isinstance(cuentas, list) or any(not isinstance(c, dict) for c in cuentas):
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: cuentas.")
    _validar_resumen(reporte.get("resumen"))
    for campo in (
        "conciliados",
        "sin_conciliar",
        "rep_sin_respaldo",
        "facturas_pue_sin_respaldo",
        "estados",
    ):
        lista = reporte.get(campo)
        if not isinstance(lista, list) or any(not isinstance(item, dict) for item in lista):
            raise ErrorBancoContabilidad(f"Auditoría devolvió una conciliación bancaria inválida: {campo}.")
    diferencias = reporte.get("estados_con_diferencia_saldo")
    if not isinstance(diferencias, list) or any(not isinstance(item, str) for item in diferencias):
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: estados_con_diferencia_saldo.")
    if "nota_facturas_pue" in reporte and reporte["nota_facturas_pue"] is not None and not isinstance(reporte["nota_facturas_pue"], str):
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: nota de facturas PUE.")
    for item in reporte["conciliados"]:
        if not isinstance(item.get("movimiento"), dict):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: conciliado sin movimiento.")
        if "conciliacion" in item and item["conciliacion"] is not None and not isinstance(item["conciliacion"], dict):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: conciliación.")
        if "conciliaciones" in item and (
            not isinstance(item["conciliaciones"], list)
            or any(not isinstance(e, dict) for e in item["conciliaciones"])
        ):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: conciliaciones.")
    for item in reporte["sin_conciliar"]:
        if not isinstance(item.get("movimiento"), dict):
            raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: sin conciliar sin movimiento.")


def validar_respuesta_remota(respuesta: Any, anio: int, mes: int, empresa_rfc: str) -> dict:
    """Valida el sobre de Auditoría y devuelve su contenido ya saneado."""
    anio, mes = _validar_periodo(anio, mes)
    if not isinstance(respuesta, dict):
        raise ErrorBancoContabilidad("Auditoría no devolvió un objeto de conciliación bancaria válido.")
    if respuesta.get("servicio") != "auditoria":
        raise ErrorBancoContabilidad("Auditoría contestó con un producto distinto a la conciliación bancaria esperada.")
    empresa = respuesta.get("empresa")
    if not isinstance(empresa, dict) or not isinstance(empresa.get("rfc"), str) or not empresa["rfc"].strip():
        raise ErrorBancoContabilidad("Auditoría devolvió una conciliación bancaria inválida: falta la empresa.")
    if empresa["rfc"].strip().upper() != str(empresa_rfc).strip().upper():
        raise ErrorBancoContabilidad("Auditoría devolvió la conciliación bancaria de otra empresa.")
    esperado_desde, esperado_hasta = _fechas_periodo(anio, mes)
    _validar_periodo_respuesta(
        respuesta.get("periodo"), anio, mes, esperado_desde, esperado_hasta, contexto="el sobre"
    )
    generado_en = _fecha_hora_texto(respuesta.get("generado_en"))
    reporte = respuesta.get("reporte")
    _validar_reporte(reporte, anio, mes, empresa["rfc"], esperado_desde, esperado_hasta)
    return {
        "empresa": {
            "rfc": empresa["rfc"].strip(),
            "nombre": str(empresa.get("nombre") or "").strip(),
        },
        "periodo": {
            "anio": anio,
            "mes": mes,
            "desde": esperado_desde.isoformat(),
            "hasta": esperado_hasta.isoformat(),
        },
        "generado_en": generado_en,
        "reporte": sanitizar_reporte(reporte),
    }


def _centavos(valor: Any) -> int | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        numero = Decimal(texto)
    except (InvalidOperation, ValueError):
        return None
    if not numero.is_finite():
        return None
    return int((numero * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _formato_centavos(centavos: int | None, original: Any) -> str | None:
    if centavos is None:
        return None if original is None else str(original)
    return f"{Decimal(centavos) / Decimal(100):.2f}"


def _moneda(valor: Any) -> str:
    return str(valor or "").strip().upper()


def _evaluar_factura_en_contabilidad(objetivo: dict, filas_por_uuid: dict[str, dict]) -> dict:
    uuid = str(objetivo.get("uuid") or "").strip()
    resultado: dict[str, Any] = {"uuid": uuid, "estado": "no_existe", "etiqueta": "No está",
                                 "detalle": "No está en Contabilidad."}
    fila = filas_por_uuid.get(uuid.upper()) if uuid else None
    if fila is None:
        return resultado
    local_centavos = _centavos(fila.get("total"))
    local_moneda = _moneda(fila.get("moneda"))
    resultado.update(
        total_contabilidad=_formato_centavos(local_centavos, fila.get("total")),
        moneda_contabilidad=local_moneda or None,
    )
    if str(fila.get("estatus_sat") or "").strip().lower().startswith("cancelad"):
        resultado.update(
            estado="cancelada",
            etiqueta="Cancelada",
            detalle="Está cancelada en Contabilidad.",
        )
        return resultado
    esperado_centavos = _centavos(objetivo.get("importe"))
    esperada_moneda = _moneda(objetivo.get("moneda"))
    if (
        local_centavos is None
        or esperado_centavos is None
        or local_centavos != esperado_centavos
        or not local_moneda
        or local_moneda != esperada_moneda
    ):
        resultado.update(
            estado="importe_distinto",
            etiqueta="Importe distinto",
            detalle=(
                f"En Contabilidad tiene {resultado['total_contabilidad']} {local_moneda or 'sin moneda'} "
                f"y en Auditoría {objetivo.get('importe')} {esperada_moneda or 'sin moneda'}."
            ),
        )
        return resultado
    resultado.update(
        estado="coincide",
        etiqueta="Está",
        detalle="Está en Contabilidad con el mismo total y moneda.",
    )
    return resultado


def _anotar_enlace(enlace: dict, filas_por_uuid: dict[str, dict]) -> None:
    enlace["en_contabilidad"] = None
    if enlace.get("tipo_objetivo") != "factura":
        return
    objetivo = enlace.get("objetivo")
    if isinstance(objetivo, dict):
        enlace["en_contabilidad"] = _evaluar_factura_en_contabilidad(objetivo, filas_por_uuid)


def aplicar_estado_contable(reporte: dict, filas: list[dict] | None) -> dict:
    """Añade ``en_contabilidad`` a cada factura enlazada sin mutar el reporte."""
    copia = copy.deepcopy(reporte)
    if not isinstance(copia, dict):
        return copia
    filas_por_uuid: dict[str, dict] = {}
    for fila in filas or []:
        if not isinstance(fila, dict):
            continue
        uuid = str(fila.get("uuid_cfdi") or "").strip().upper()
        if uuid:
            filas_por_uuid[uuid] = fila
    for item in copia.get("conciliados") or []:
        if not isinstance(item, dict):
            continue
        enlaces = item.get("conciliaciones")
        procesados: list[dict] = []
        if isinstance(enlaces, list):
            for enlace in enlaces:
                if isinstance(enlace, dict):
                    _anotar_enlace(enlace, filas_por_uuid)
                    procesados.append(enlace)
        conciliacion = item.get("conciliacion")
        if isinstance(conciliacion, dict) and not any(conciliacion is procesado for procesado in procesados):
            _anotar_enlace(conciliacion, filas_por_uuid)
    return copia


def _uuids_enlazadas(reporte: dict) -> set[str]:
    uuids: set[str] = set()
    for item in reporte.get("conciliados") or []:
        if not isinstance(item, dict):
            continue
        enlaces: list[Any] = []
        if isinstance(item.get("conciliaciones"), list):
            enlaces.extend(item["conciliaciones"])
        if isinstance(item.get("conciliacion"), dict):
            enlaces.append(item["conciliacion"])
        for enlace in enlaces:
            if not isinstance(enlace, dict) or enlace.get("tipo_objetivo") != "factura":
                continue
            objetivo = enlace.get("objetivo")
            if isinstance(objetivo, dict):
                uuid = str(objetivo.get("uuid") or "").strip()
                if uuid:
                    uuids.add(uuid.upper())
    return uuids


def _sin_secretos(texto: str, token: str) -> str:
    limpio = str(texto or "").strip()
    if token:
        limpio = limpio.replace(token, "***")
    limpio = _limpiar_texto(limpio, [])
    limpio = " ".join(limpio.split())
    return limpio[:400].rstrip(".")


def respuesta_no_disponible(anio: Any, mes: Any, motivo: str) -> dict:
    """Cuerpo de «no disponible»; nunca incluye reporte, ceros ni listas vacías."""
    mensaje = str(motivo or "No disponible.").strip()
    return {
        "disponible": False,
        "motivo": mensaje,
        "detail": mensaje,
        "periodo": {"anio": anio, "mes": mes},
    }


def obtener_conciliacion(
    conexion,
    tenant_id,
    anio: int,
    mes: int,
    *,
    traer=None,
    descifrar=None,
    ahora=None,
) -> dict:
    """Consulta la conciliación bancaria de Auditoría sin copiarla en Contabilidad.

    Abre una lectura corta para obtener la empresa y la conexión cifrada, la
    cierra y solo entonces llama a Auditoría. Al recibir la respuesta válida
    abre otra lectura corta para comparar las facturas enlazadas y ver si el
    mes está cerrado. Nunca escribe en la base.
    """
    anio, mes = _validar_periodo(anio, mes)
    empresa_datos: dict | None = None
    config: dict | None = None
    with conexion(tenant_id) as con:
        empresa = con.execute(
            "SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)
        ).fetchone()
        if not empresa:
            raise ErrorBancoContabilidad("La empresa no existe.")
        empresa_datos = {
            "rfc": str(empresa["rfc"]),
            "nombre": str(empresa.get("nombre") or ""),
        }
        config = con.execute(
            "SELECT url, token_cifrado, activo FROM puente_conexiones WHERE servicio_remoto = %s",
            (SERVICIO_REMOTO,),
        ).fetchone()
    if not config or not config.get("activo"):
        raise ErrorBancoContabilidad(
            "No hay una conexión activa con Auditoría para consultar la conciliación bancaria."
        )
    if descifrar is None:
        from boveda import descifrar_secreto as _descifrar

        descifrar = _descifrar
    try:
        token = descifrar(config.get("token_cifrado"))
    except Exception as error:  # noqa: BLE001 - no se expone el secreto
        raise ErrorBancoContabilidad(
            "No se pudo leer el token de enlace con Auditoría; vuelve a configurar la conexión."
        ) from error
    if traer is None:
        import puente as _puente

        traer = _puente.traer_conciliacion_banco
    try:
        respuesta = traer(str(config.get("url") or ""), token, anio, mes, timeout=TIMEOUT_SEGUNDOS)
    except Exception as error:  # noqa: BLE001 - se convierte en no disponible con motivo
        motivo = _sin_secretos(str(error), token) or type(error).__name__
        raise ErrorBancoContabilidad(
            f"No se pudo consultar la conciliación bancaria en Auditoría: {motivo}."
        ) from error
    validado = validar_respuesta_remota(respuesta, anio, mes, empresa_datos["rfc"])
    reporte = validado["reporte"]
    uuids = sorted(_uuids_enlazadas(reporte))
    filas_facturas: list[Any] = []
    mes_cerrado = False
    with conexion(tenant_id) as con:
        if uuids:
            filas_facturas = con.execute(
                """
                SELECT uuid_cfdi, estatus_sat, total, moneda
                  FROM facturas
                 WHERE tenant_id = %s AND UPPER(uuid_cfdi) = ANY(%s)
                """,
                (str(tenant_id), uuids),
            ).fetchall()
        cierre = con.execute(
            """
            SELECT version_actual
              FROM cierres_contables_estado
             WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
               AND estado = 'cerrado'
            """,
            (str(tenant_id), anio, mes),
        ).fetchone()
        mes_cerrado = cierre is not None
    reporte_enriquecido = aplicar_estado_contable(reporte, filas_facturas)
    consultado = (ahora or (lambda: datetime.now(timezone.utc)))()
    if isinstance(consultado, datetime):
        consultado_iso = consultado.astimezone(timezone.utc).isoformat()
    else:
        consultado_iso = str(consultado)
    return {
        "disponible": True,
        "servicio": "contabilidad",
        "version": 1,
        "empresa": empresa_datos,
        "periodo": validado["periodo"],
        "generado_en": validado["generado_en"],
        "consultado_en": consultado_iso,
        "se_concilia_en": "Auditoría",
        "texto_fijo": TEXTO_SE_CONCILIA,
        "mes_cerrado": bool(mes_cerrado),
        "aviso_cierre": AVISO_MES_CERRADO if mes_cerrado else None,
        "reporte": reporte_enriquecido,
    }
