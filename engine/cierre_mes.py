"""Cierre de mes contable: foto inmutable por versión y diferencias.

- Cerrar un mes calcula el estado de resultados, las pólizas, la balanza y pide
  el Libro de IVA vigente a Auditoría; todo se guarda en una foto JSON con hash
  SHA-256 sobre JSON canónico (llaves ordenadas, importes como texto).
- La foto no se modifica: cada cierre posterior a una reapertura crea una
  versión nueva y las anteriores se conservan para consulta.
- Un mes cerrado no admite preparar la cola ni clasificar a mano: responde 409
  y pide reabrir con motivo.
- Las diferencias comparan la foto contra el cálculo vivo por factura y
  renglón (antes, ahora e importe), incluidos facturas nuevas, desaparecidas y
  cambios de mes; también avisan si el Libro de IVA actual ya no coincide con
  el de la foto, sin tocar la foto.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

class ErrorCierre(ValueError):
    """Error de negocio del cierre de mes."""


class ConflictoCierre(ErrorCierre):
    """Operación no válida para el estado del periodo (HTTP 409)."""

    def __init__(self, mensaje: str, *, codigo: str = "conflicto_cierre", detalles: dict | None = None):
        super().__init__(mensaje)
        self.codigo = codigo
        self.detalles = detalles or {}


class NoEncontradoCierre(ErrorCierre):
    """Cierre o versión inexistente (HTTP 404)."""


class DatosInvalidosCierre(ErrorCierre):
    """Periodo o entrada inválidos (HTTP 400)."""


def ahora() -> datetime:
    return datetime.now(timezone.utc)


def _entero(valor: Any, campo: str, minimo: int, maximo: int) -> int:
    if isinstance(valor, bool):
        raise DatosInvalidosCierre(f"{campo} no es válido.")
    try:
        numero = int(valor)
    except (TypeError, ValueError) as error:
        raise DatosInvalidosCierre(f"{campo} no es válido.") from error
    if not (minimo <= numero <= maximo):
        raise DatosInvalidosCierre(f"{campo} debe estar entre {minimo} y {maximo}.")
    return numero


def validar_periodo(anio: Any, mes: Any) -> tuple[int, int]:
    return (
        _entero(anio, "El año", 2000, 2100),
        _entero(mes, "El mes", 1, 12),
    )


MOTIVOS_SEGUNDA_REVISION_LEGIBLES = {
    "sin_segunda_revision": "falta su segunda revisión completa",
    "sin_auditoria_sistema": "falta la nueva auditoría del sistema",
    "sin_confirmacion": "falta la confirmación de otra persona",
    "excepcion": "está en excepción",
    "en_revision": "está en revisión por un bloqueo posterior",
    "sin_auditoria": "sin auditoría o sin terminar",
}


def _motivo_segunda_revision_legible(motivo: Any) -> str:
    """Traduce el motivo interno a una frase de usuario, sin claves con guion bajo."""
    return MOTIVOS_SEGUNDA_REVISION_LEGIBLES.get(str(motivo or "").strip(), "requiere revisión")


def _normalizar_json(valor: Any) -> Any:
    """Convierte a tipos JSON estables para el hash canónico."""
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if isinstance(valor, datetime):
        return valor.isoformat()
    if isinstance(valor, dict):
        return {str(k): _normalizar_json(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_normalizar_json(v) for v in valor]
    return valor


def json_canonico(foto: Any) -> str:
    """JSON canónico: llaves ordenadas, sin espacios y sin floats."""
    return json.dumps(
        _normalizar_json(foto),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def hash_foto(foto: Any) -> str:
    return hashlib.sha256(json_canonico(foto).encode("utf-8")).hexdigest()


def clave_bloqueo_cierre(tenant_id: Any, anio: int, mes: int) -> int:
    """Clave de candado asesor de sesión por empresa y periodo (no global)."""
    digest = hashlib.sha256(
        f"cierre_contable:{tenant_id}:{int(anio):04d}:{int(mes):02d}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def bloquear_lectura_cierre(con, tenant_id, periodos) -> None:
    """Toma candados compartidos por periodo para que una carga no cruce un cierre.

    El cierre y la reapertura toman el candado exclusivo de sesión con la misma
    clave. La carga de facturas (archivo o puente) toma el compartido; así una
    carga espera si hay cierre en curso y el cierre espera a las cargas activas.
    """
    claves = sorted({clave_bloqueo_cierre(tenant_id, int(a), int(m)) for a, m in periodos})
    for clave in claves:
        con.execute("SELECT pg_advisory_xact_lock_shared(%s)", (int(clave),))


def _constancia_fresca(constancia: dict | None, ahora: datetime | None = None) -> None:
    """Valida que la constancia de segunda revisión de Auditoría siga vigente y fresca."""
    if not isinstance(constancia, dict):
        raise ConflictoCierre(
            "No se obtuvo la constancia viva de segunda revisión de Auditoría; no se cierra sin verificarla.",
            codigo="segunda_revision_no_disponible",
        )
    ahora = ahora or datetime.now(timezone.utc)
    try:
        generado = datetime.fromisoformat(str(constancia.get("generado_en")).replace("Z", "+00:00"))
        if generado.tzinfo is None:
            generado = generado.replace(tzinfo=timezone.utc)
    except ValueError as error:
        raise ConflictoCierre(
            "La constancia de segunda revisión de Auditoría no trae una hora válida; no se usa un dato viejo.",
            codigo="segunda_revision_dato_invalido",
        ) from error
    edad = abs((ahora - generado.astimezone(timezone.utc)).total_seconds())
    if edad > 300:
        raise ConflictoCierre(
            "La constancia de segunda revisión de Auditoría está vieja; vuelve a intentar el cierre para pedir una nueva.",
            codigo="segunda_revision_dato_vencido",
        )
    try:
        expira = datetime.fromisoformat(str(constancia.get("expira_en")).replace("Z", "+00:00"))
        if expira.tzinfo is None:
            expira = expira.replace(tzinfo=timezone.utc)
    except ValueError as error:
        raise ConflictoCierre(
            "La constancia de segunda revisión de Auditoría no trae vencimiento válido.",
            codigo="segunda_revision_dato_invalido",
        ) from error
    if expira.astimezone(timezone.utc) <= ahora:
        raise ConflictoCierre(
            "La constancia de segunda revisión de Auditoría ya venció; vuelve a intentar el cierre.",
            codigo="segunda_revision_dato_vencido",
        )
    resumen = constancia.get("resumen")
    if not isinstance(resumen, dict):
        raise ConflictoCierre(
            "La constancia de segunda revisión de Auditoría no trae el resumen de facturas.",
            codigo="segunda_revision_dato_invalido",
        )
    faltantes = resumen.get("faltantes") or []
    if faltantes:
        listado = ", ".join(
            f"{f.get('uuid_cfdi')} ({_motivo_segunda_revision_legible(f.get('motivo'))})"
            for f in faltantes[:20]
        )
        if len(faltantes) > 20:
            listado += f", ... y {len(faltantes) - 20} más"
        raise ConflictoCierre(
            f"No se puede cerrar: faltan {len(faltantes)} factura(s) por su segunda revisión antes de cerrar el mes ({listado}).",
            codigo="segunda_revision_faltante",
            detalles=resumen,
        )


def _foto_dict(valor: Any) -> dict:
    if isinstance(valor, str):
        try:
            valor = json.loads(valor)
        except ValueError:
            return {}
    return dict(valor) if isinstance(valor, dict) else {}


def _iso(valor: Any) -> str | None:
    if valor is None:
        return None
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor)


def _usuario(con, usuario_id) -> tuple[str | None, str, str]:
    if not usuario_id:
        return None, "", ""
    fila = con.execute(
        "SELECT id, email, nombre FROM usuarios WHERE id = %s", (str(usuario_id),)
    ).fetchone()
    if not fila:
        return None, "", ""
    return str(fila["id"]), fila["email"], fila.get("nombre") or ""


def _publico_fila(fila: dict) -> dict:
    iva_incluido = bool(fila.get("iva_incluido", True))
    return {
        "id": str(fila["id"]),
        "anio": int(fila["periodo_anio"]),
        "mes": int(fila["periodo_mes"]),
        "periodo": {"anio": int(fila["periodo_anio"]), "mes": int(fila["periodo_mes"])},
        "version": int(fila["version"]),
        "hash": fila["hash"],
        "usuario": fila.get("usuario_email") or "",
        "usuario_id": str(fila["usuario_id"]) if fila.get("usuario_id") else None,
        "usuario_nombre": fila.get("usuario_nombre") or "",
        "fecha": _iso(fila.get("cerrado_en")),
        "cerrado": True,
        "iva_incluido": iva_incluido,
        "motivo_sin_iva": fila.get("motivo_sin_iva") if not iva_incluido else None,
        "iva_etiqueta": "IVA incluido" if iva_incluido else "IVA no incluido",
    }


def _row_activa(con, tenant_id, anio: int, mes: int, *, con_foto: bool) -> dict | None:
    columnas = (
        "c.id, c.periodo_anio, c.periodo_mes, c.version, c.hash, c.iva_incluido, "
        "c.motivo_sin_iva, c.usuario_id, c.usuario_email, c.usuario_nombre, c.cerrado_en"
    )
    if con_foto:
        columnas += ", c.foto"
    return con.execute(
        f"""
        SELECT {columnas}
          FROM cierres_contables_estado e
          JOIN cierres_contables c
            ON c.tenant_id = e.tenant_id
           AND c.periodo_anio = e.periodo_anio
           AND c.periodo_mes = e.periodo_mes
           AND c.version = e.version_actual
         WHERE e.tenant_id = %s AND e.periodo_anio = %s AND e.periodo_mes = %s
           AND e.estado = 'cerrado'
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()


def cierre_activo(con, tenant_id, anio: int, mes: int) -> dict | None:
    """Metadatos del cierre vigente del periodo, o None si está abierto."""
    try:
        anio, mes = validar_periodo(anio, mes)
    except DatosInvalidosCierre:
        return None
    fila = _row_activa(con, tenant_id, anio, mes, con_foto=False)
    return _publico_fila(fila) if fila else None


def foto_activa(con, tenant_id, anio: int, mes: int) -> dict | None:
    """Cierre vigente con su foto completa, o None si el periodo está abierto.

    Si la foto guardada no supera la verificación de su hash, se rechaza con
    un error controlado: nunca se sirve ni se exporta una foto alterada.
    """
    try:
        anio, mes = validar_periodo(anio, mes)
    except DatosInvalidosCierre:
        return None
    fila = _row_activa(con, tenant_id, anio, mes, con_foto=True)
    if not fila:
        return None
    cierre = _publico_fila(fila)
    foto = _foto_dict(fila.get("foto"))
    if not verificar_hash_foto(cierre, foto):
        raise ConflictoCierre(
            f"La foto de cierre de {mes:02d}/{anio} (versión {cierre['version']}) no supera la "
            "verificación de integridad (hash). No se sirve ni se exporta hasta corregir el cierre.",
            codigo="foto_invalida",
            detalles={"anio": anio, "mes": mes, "version": cierre["version"]},
        )
    return {"cierre": cierre, "foto": foto}


def verificar_hash_foto(cierre: dict, foto: dict) -> bool:
    return str(cierre.get("hash") or "") == hash_foto(foto)


def campos_cierre_publicos(
    cierre: dict,
    *,
    diferencias: dict | None = None,
    iva: dict | None = None,
    hash_verificado: bool | None = None,
) -> dict:
    """Campos nuevos que se agregan a las respuestas de un mes cerrado."""
    diferencias = diferencias or {"diferencias": [], "diferencias_iva": [], "avisos_iva": [], "numero_diferencias": 0}
    iva = iva or {}
    return {
        "cerrado": True,
        "version": cierre["version"],
        "usuario": cierre["usuario"],
        "usuario_id": cierre.get("usuario_id"),
        "usuario_nombre": cierre.get("usuario_nombre"),
        "fecha": cierre["fecha"],
        "hash": cierre["hash"],
        "hash_verificado": hash_verificado,
        "numero_diferencias": int(diferencias.get("numero_diferencias", 0)),
        "diferencias": diferencias.get("diferencias", []),
        "diferencias_iva": diferencias.get("diferencias_iva", []),
        "avisos_iva": diferencias.get("avisos_iva", []),
        "aviso_iva": (
            diferencias.get("avisos_iva", [None])[0]
            if diferencias.get("avisos_iva") else None
        ),
        "estado_cierre": "cerrado",
        "borrador": False,
        "etiqueta": "Cerrado",
        "iva_incluido": bool(iva.get("incluido", True)),
        "iva_etiqueta": iva.get("etiqueta") or "IVA incluido",
        "iva_motivo": iva.get("motivo"),
    }


def _filas_por_renglon(estado: dict) -> tuple[dict[tuple[str, str], dict], dict[str, dict]]:
    filas: dict[tuple[str, str], dict] = {}
    por_factura: dict[str, dict] = {}
    for seccion in ("ingresos", "costos", "gastos"):
        for cuenta in (estado.get(seccion) or {}).get("cuentas", []) or []:
            for linea in cuenta.get("filas", []) or []:
                uuid = str(linea.get("factura_uuid") or "")
                clave = (uuid, str(linea.get("item_clave") or ""))
                registro = {
                    "cuenta_codigo": cuenta.get("codigo") or "",
                    "cuenta_nombre": cuenta.get("nombre") or "",
                    "importe": linea.get("importe"),
                    "descripcion": linea.get("descripcion"),
                    "fecha": linea.get("fecha"),
                    "tipo_cfdi": linea.get("tipo_cfdi"),
                    "ambito": linea.get("ambito"),
                    "origen_clasificacion": linea.get("origen_clasificacion"),
                }
                filas[clave] = registro
                por_factura.setdefault(uuid, {"cuenta_codigo": registro["cuenta_codigo"]})
    for linea in (estado.get("pendientes") or {}).get("filas", []) or []:
        uuid = str(linea.get("factura_uuid") or "")
        clave = (uuid, str(linea.get("item_clave") or ""))
        registro = {
            "cuenta_codigo": "SIN-CLASIFICAR",
            "cuenta_nombre": "Pendiente de clasificar",
            "importe": linea.get("importe"),
            "descripcion": linea.get("descripcion"),
            "fecha": linea.get("fecha"),
            "tipo_cfdi": linea.get("tipo_cfdi"),
            "ambito": linea.get("ambito"),
            "origen_clasificacion": "pendiente",
        }
        filas[clave] = registro
        por_factura.setdefault(uuid, {"cuenta_codigo": "SIN-CLASIFICAR"})
    return filas, por_factura


def _periodo_de(fecha: Any) -> str | None:
    if hasattr(fecha, "year") and hasattr(fecha, "month"):
        return f"{fecha.year:04d}-{fecha.month:02d}"
    texto = str(fecha or "")
    if len(texto) >= 7 and texto[4] == "-":
        return texto[:7]
    return None


def _libro_comparable(libro: dict | None) -> dict | None:
    if not isinstance(libro, dict):
        return None
    copia = json.loads(json.dumps(_normalizar_json(libro), ensure_ascii=False))
    copia.pop("procedencia", None)
    copia.pop("contexto_contable", None)
    return copia


def _importe_centavos(valor: Any) -> int | None:
    """Convierte un importe a centavos enteros (half-up); None si no es válido."""
    if valor is None:
        return 0
    texto = str(valor).strip()
    if not texto:
        return 0
    try:
        numero = Decimal(texto)
    except (InvalidOperation, ValueError):
        return None
    if not numero.is_finite():
        return None
    return int((numero * 100).to_integral_value(rounding=ROUND_HALF_UP))


_LADOS_FACTURA = ("emitida", "recibida")
_BLOQUES_LIBRO_LADOS = {
    "emitida": ("causado",),
    "recibida": ("acreditable", "no_acreditable"),
}


def _factura_cancelada(fila: dict) -> bool:
    return str(fila.get("estatus_sat") or "").strip().lower().startswith("cancelad")


def _importes_facturas_libro(libro: dict | None, periodo: str | None = None) -> dict[str, dict[str, dict]]:
    """Suma base e IVA por lado y factura de las filas del Libro con momento factura.

    Las emitidas salen de ``causado`` y las recibidas de ``acreditable`` más
    ``no_acreditable`` (una factura puede repartirse entre ambos bloques). Así
    una autofactura, presente en causado y en acreditable, se compara por lado
    contra la misma factura de Contabilidad y no se suma dos veces. Los pagos
    PPD (momento ``pago``) pueden corresponder a facturas de otro mes y no se
    comparan contra las facturas del periodo de Contabilidad. Si se indica
    ``periodo``, una factura causada en otro mes (PUE cobrada en otro mes) no se
    compara contra las facturas del periodo actual. Un importe ilegible deja la
    factura marcada como no válida para que no pase el cierre.
    """
    importes: dict[str, dict[str, dict]] = {lado: {} for lado in _LADOS_FACTURA}
    if not isinstance(libro, dict):
        return importes
    for lado in _LADOS_FACTURA:
        for bloque in _BLOQUES_LIBRO_LADOS[lado]:
            filas = (libro.get(bloque) or {}).get("filas") or []
            if not isinstance(filas, list):
                continue
            for fila in filas:
                if not isinstance(fila, dict):
                    continue
                momento = str(fila.get("momento") or "factura")
                if momento == "pago":
                    # Los pagos PPD o filas de pago sin método no cuentan por sí
                    # solos: lo causado/acreditable del periodo se compara por
                    # la factura (y los pendientes se normalizan abajo). Las
                    # PUE cobradas o pagadas sí forman parte del importe de su
                    # factura del periodo y se comparan contra Contabilidad.
                    origen_fila = str(fila.get("origen") or "")
                    metodo_fila = str(fila.get("metodo_pago") or "").upper()
                    pue_nueva = metodo_fila == "PUE" and origen_fila != "pago_ppd"
                    ppd_emitida_nueva = (
                        lado == "emitida" and metodo_fila == "PPD" and origen_fila == "pago_ppd"
                    )
                    if not (pue_nueva or ppd_emitida_nueva):
                        continue
                    if lado == "recibida" and (origen_fila == "pago_ppd" or metodo_fila == "PPD"):
                        continue
                if periodo and fila.get("fecha_factura"):
                    fecha = str(fila.get("fecha_factura"))
                    if len(fecha) >= 7 and fecha[:7] != periodo:
                        continue
                uuid = str(fila.get("factura_uuid") or "").strip()
                if not uuid:
                    continue
                datos = importes[lado].setdefault(uuid, {"base": 0, "iva": 0, "valido": True})
                base = _importe_centavos(fila.get("base"))
                iva = _importe_centavos(fila.get("iva"))
                if base is None or iva is None:
                    datos["valido"] = False
                    continue
                datos["base"] += base
                datos["iva"] += iva
    # Las facturas pendientes de causar (emitidas) y las PUE pendientes de
    # comprobar pago (recibidas) conservan su importe íntegro de factura para
    # contrastarlas contra Contabilidad aunque todavía no estén en las filas del
    # Libro. Si además hay una fila parcial, prevalece el importe íntegro.
    for lista, lado, campo_fecha in (
        ("pendiente_causar", "emitida", "fecha_factura"),
        ("pendiente_pue", "recibida", "fecha_factura"),
    ):
        for item in libro.get(lista) or []:
            if not isinstance(item, dict):
                continue
            if periodo and item.get(campo_fecha):
                fecha_txt = str(item.get(campo_fecha))
                if len(fecha_txt) >= 7 and fecha_txt[:7] != periodo:
                    continue
            uuid = str(item.get("factura_uuid") or "").strip()
            if not uuid:
                continue
            base = _importe_centavos(item.get("base_total"))
            iva = _importe_centavos(item.get("iva_total"))
            if base is None or iva is None:
                importes[lado][uuid] = {"base": 0, "iva": 0, "valido": False}
            else:
                importes[lado][uuid] = {"base": base, "iva": iva, "valido": True}
    return importes


def _facturas_libro_comparables(libro: dict | None) -> set[str]:
    """Facturas del periodo según el Libro: solo filas con momento factura.

    Los pagos PPD (momento ``pago``) pueden corresponder a facturas de otro mes
    y no son una discrepancia contra las facturas del periodo de Contabilidad.
    """
    por_lado = _importes_facturas_libro(libro)
    return set(por_lado["emitida"]) | set(por_lado["recibida"])


def _importes_facturas_contables(empresa_rfc: Any, filas: list[Any]) -> dict[str, dict[str, dict]]:
    """Importes por lado y factura de Contabilidad que deben aparecer en el Libro.

    Las emitidas (I/E) de la empresa se esperan en ``causado``; las recibidas
    PUE o notas de crédito, en ``acreditable`` o ``no_acreditable``. Las
    recibidas PPD (tipo I) no se esperan en la recibida hasta el pago, las
    canceladas y las ajenas no cuentan. Una autofactura (emisor y receptor son
    la empresa) se espera en los dos lados, salvo que sea PPD en la recibida.
    Las notas de crédito (E) restan como en el Libro.
    """
    rfc = str(empresa_rfc or "").strip().upper()
    importes: dict[str, dict[str, dict]] = {lado: {} for lado in _LADOS_FACTURA}
    for fila in filas or []:
        if not isinstance(fila, dict):
            continue
        if _factura_cancelada(fila):
            continue
        tipo = str(fila.get("tipo") or "").strip().upper()
        if tipo not in ("I", "E"):
            continue
        uuid = str(fila.get("uuid_cfdi") or "").strip()
        if not uuid:
            continue
        emisor = str(fila.get("rfc_emisor") or "").strip().upper()
        receptor = str(fila.get("rfc_receptor") or "").strip().upper()
        metodo = str(fila.get("metodo_pago") or "").strip().upper()
        es_emitida = emisor == rfc
        es_recibida = receptor == rfc and (tipo == "E" or metodo == "PUE")
        if not es_emitida and not es_recibida:
            continue
        signo = 1 if tipo == "I" else -1
        subtotal = _importe_centavos(fila.get("subtotal"))
        descuento = _importe_centavos(fila.get("descuento"))
        iva = _importe_centavos(fila.get("iva_trasladado"))
        if subtotal is None or descuento is None or iva is None:
            dato = {"base": 0, "iva": 0, "valido": False}
        else:
            dato = {
                "base": signo * (subtotal - descuento),
                "iva": signo * iva,
                "valido": True,
            }
        if es_emitida:
            importes["emitida"][uuid] = dict(dato)
        if es_recibida:
            importes["recibida"][uuid] = dict(dato)
    return importes


def _facturas_contables_comparables(empresa_rfc: Any, filas: list[Any]) -> set[str]:
    """Facturas del periodo que también deben aparecer en el Libro del mes.

    Incluye emitidas (I/E) y recibidas PUE o notas de crédito; deja fuera las
    recibidas PPD (su IVA se acredita al pago), las canceladas y las ajenas.
    """
    por_lado = _importes_facturas_contables(empresa_rfc, filas)
    return set(por_lado["emitida"]) | set(por_lado["recibida"])


def _exclusion_libro_legitima(item: Any) -> bool:
    """Exclusión del Libro que no aplica al cierre MXN (p. ej. moneda extranjera).

    Una factura cancelada nunca se descuenta: si Auditoría la canceló y
    Contabilidad aún la tiene vigente, debe salir como discrepancia.
    """
    if not isinstance(item, dict):
        return False
    motivo = str(item.get("motivo") or "").strip().lower()
    if "cancelad" in motivo:
        return False
    return "moneda extranjera" in motivo


def _importes_coinciden(libro: dict | None, contabilidad: dict | None) -> bool:
    if not isinstance(libro, dict) or not isinstance(contabilidad, dict):
        return False
    if not libro.get("valido") or not contabilidad.get("valido"):
        return False
    return libro.get("base") == contabilidad.get("base") and libro.get("iva") == contabilidad.get("iva")


def _comparar_facturas_libro(con, tenant_id, anio: int, mes: int, libro: dict) -> None:
    """Comprueba que Libro de IVA y Contabilidad tengan las mismas facturas del periodo.

    Compara por lado: emitidas contra ``causado`` y recibidas contra
    ``acreditable`` + ``no_acreditable``. Una autofactura se espera en los dos
    lados (salvo PPD en la recibida). Las exclusiones legítimas del Libro que no
    aplican a MXN (como moneda extranjera) no comparan importes, pero deben
    seguir vigentes en Contabilidad; una cancelada en un lado y vigente en el
    otro da 409.
    """
    import resultados

    periodo_txt = f"{anio:04d}-{mes:02d}"
    empresa = con.execute("SELECT rfc FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    if not empresa:
        raise ConflictoCierre("La empresa no existe.", codigo="empresa_inexistente")
    rfc = str(empresa["rfc"])
    inicio, fin = resultados.intervalo_mes(anio, mes)
    filas = con.execute(
        """
        SELECT uuid_cfdi, tipo, rfc_emisor, rfc_receptor, metodo_pago, estatus_sat,
               subtotal, descuento, iva_trasladado
          FROM facturas
         WHERE (rfc_emisor = %s OR rfc_receptor = %s)
           AND tipo IN ('I', 'E')
           AND fecha BETWEEN %s AND %s
        """,
        (rfc, rfc, inicio, fin),
    ).fetchall()
    importes_libro = _importes_facturas_libro(libro, periodo_txt)
    importes_cont = _importes_facturas_contables(rfc, filas)
    excluidas_legitimas: set[str] = set()
    for item in libro.get("excluidas") or []:
        if not _exclusion_libro_legitima(item):
            continue
        uuid_excluida = str(item.get("factura_uuid") or "").strip()
        if uuid_excluida:
            excluidas_legitimas.add(uuid_excluida)
    faltan_en_contabilidad: set[str] = set()
    faltan_en_libro: set[str] = set()
    importes_distintos: set[str] = set()
    for lado in _LADOS_FACTURA:
        de_libro = importes_libro[lado]
        de_cont = importes_cont[lado]
        faltan_en_contabilidad |= set(de_libro) - set(de_cont)
        faltan_en_libro |= set(de_cont) - set(de_libro) - excluidas_legitimas
        if lado == "emitida":
            for item in (libro.get("reclasificados") or {}).get("causado", []) or []:
                if isinstance(item, dict) and item.get("direccion") == "sale":
                    faltan_en_libro.discard(str(item.get("factura_uuid") or ""))
        uuids_con_nota_aplicada: set[str] = set()
        for item in libro.get("notas_ppd_aplicadas") or []:
            if isinstance(item, dict):
                faltan_en_libro.discard(str(item.get("factura_uuid") or ""))
                uuids_con_nota_aplicada.add(str(item.get("factura_uuid") or ""))
                uuids_con_nota_aplicada.add(str(item.get("uuid_relacionado") or ""))
                faltan_en_libro.discard(str(item.get("uuid_relacionado") or ""))
        for uuid in set(de_libro) & set(de_cont):
            if uuid in uuids_con_nota_aplicada:
                continue
            if uuid in excluidas_legitimas:
                continue
            if not _importes_coinciden(de_libro.get(uuid), de_cont.get(uuid)):
                importes_distintos.add(uuid)
    # Una factura excluida legítimamente del cálculo MXN del Libro (p. ej.
    # moneda extranjera) no compara importes, pero Auditoría la tiene vigente;
    # si en Contabilidad ya no está vigente (cancelada o ausente), es discrepancia.
    cont_vigentes: set[str] = set()
    for fila in filas or []:
        if not isinstance(fila, dict) or _factura_cancelada(fila):
            continue
        uuid_vigente = str(fila.get("uuid_cfdi") or "").strip()
        if uuid_vigente:
            cont_vigentes.add(uuid_vigente)
    faltan_en_contabilidad |= excluidas_legitimas - cont_vigentes
    faltan_en_contabilidad = sorted(faltan_en_contabilidad)
    faltan_en_libro = sorted(faltan_en_libro)
    importes_distintos = sorted(importes_distintos)
    if not faltan_en_contabilidad and not faltan_en_libro and not importes_distintos:
        return
    partes = ["El Libro de IVA de Auditoría y las facturas del periodo en Contabilidad no coinciden."]
    if faltan_en_contabilidad:
        partes.append("Faltan en Contabilidad: " + ", ".join(faltan_en_contabilidad) + ".")
    if faltan_en_libro:
        partes.append("Faltan en el Libro de IVA: " + ", ".join(faltan_en_libro) + ".")
    if importes_distintos:
        partes.append(
            "Tienen importe distinto entre el Libro y Contabilidad: "
            + ", ".join(importes_distintos) + "."
        )
    partes.append(f"Sincroniza el periodo {periodo_txt} y vuelve a cerrar.")
    raise ConflictoCierre(
        " ".join(partes),
        codigo="libro_desactualizado",
        detalles={
            "faltan_en_contabilidad": faltan_en_contabilidad,
            "faltan_en_libro": faltan_en_libro,
            "importes_distintos": importes_distintos,
        },
    )


def _diferencias_iva(foto_libro: dict | None, actual: dict | None) -> tuple[list[dict], list[str]]:
    if not isinstance(foto_libro, dict) or not isinstance(actual, dict):
        return [], []
    diferencias: list[dict] = []
    avisos: list[str] = []
    for bloque in ("causado", "acreditable", "no_acreditable"):
        antes = (foto_libro.get(bloque) or {})
        ahora = (actual.get(bloque) or {})
        if not isinstance(antes, dict) or not isinstance(ahora, dict):
            continue
        for campo in ("total_base", "total_iva"):
            if antes.get(campo) != ahora.get(campo):
                diferencias.append(
                    {
                        "tipo": "iva_cambiado",
                        "bloque": bloque,
                        "campo": campo,
                        "antes": antes.get(campo),
                        "ahora": ahora.get(campo),
                        "importe": ahora.get(campo),
                    }
                )
        grupos_antes = antes.get("por_tasa") if isinstance(antes.get("por_tasa"), dict) else {}
        grupos_ahora = ahora.get("por_tasa") if isinstance(ahora.get("por_tasa"), dict) else {}
        for grupo in sorted(set(grupos_antes) | set(grupos_ahora)):
            datos_antes = grupos_antes.get(grupo) or {}
            datos_ahora = grupos_ahora.get(grupo) or {}
            for campo in ("base", "iva", "facturas", "filas"):
                if datos_antes.get(campo) != datos_ahora.get(campo):
                    diferencias.append(
                        {
                            "tipo": "iva_cambiado",
                            "bloque": bloque,
                            "grupo": grupo,
                            "campo": campo,
                            "antes": datos_antes.get(campo),
                            "ahora": datos_ahora.get(campo),
                            "importe": datos_ahora.get(campo) if campo in ("base", "iva") else None,
                        }
                    )
    for campo in ("pendiente_ppd_iva", "pendiente_pue_iva", "pendiente_causar_iva"):
        if foto_libro.get(campo) != actual.get(campo):
            diferencias.append(
                {
                    "tipo": "iva_cambiado",
                    "bloque": "resumen",
                    "campo": campo,
                    "antes": foto_libro.get(campo),
                    "ahora": actual.get(campo),
                    "importe": actual.get(campo),
                }
            )
    # La huella global de entradas incluye facturas de todos los meses: no sirve
    # para comparar el Libro de un mes. Solo el contenido del Libro decide.
    if not diferencias:
        if _libro_comparable(foto_libro) != _libro_comparable(actual):
            diferencias.append(
                {
                    "tipo": "iva_cambiado",
                    "bloque": "libro",
                    "campo": "contenido",
                    "antes": None,
                    "ahora": None,
                    "importe": None,
                }
            )
    if diferencias:
        avisos.append(
            "El Libro de IVA actual difiere del Libro guardado en la foto de cierre; "
            "la foto no cambia y se conserva tal como se cerró."
        )
    return diferencias, avisos


def _libro_actual(con, tenant_id, anio: int, mes: int, conexion) -> dict | None:
    if conexion is not None:
        try:
            import iva_contabilidad

            return iva_contabilidad.obtener_libro(
                conexion, tenant_id, anio, mes, incluir_contexto=False
            )
        except Exception:  # noqa: BLE001 - una consulta caída no tumba la foto
            pass
    fila = con.execute(
        """
        SELECT payload FROM contabilidad_iva_libro
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    if not fila:
        return None
    return _foto_dict(fila.get("payload"))


def diferencias(
    con,
    tenant_id,
    anio: int,
    mes: int,
    *,
    conexion=None,
    verificar_iva: bool = True,
) -> dict:
    """Diferencias entre la foto vigente y el cálculo vivo del mismo mes.

    Se compara por factura y renglón. Las facturas nuevas o que ya no están
    aparecen con sus renglones; un cambio de fecha de emisión se marca como
    cambio de mes en el periodo que dejó de contenerla (y en el nuevo si está
    cerrado, al consultar ese otro mes).
    """
    activo = foto_activa(con, tenant_id, anio, mes)
    if not activo:
        return {
            "periodo": {"anio": anio, "mes": mes},
            "cerrado": False,
            "diferencias": [],
            "diferencias_iva": [],
            "avisos_iva": [],
            "numero_diferencias": 0,
            "facturas_nuevas": [],
            "facturas_eliminadas": [],
            "facturas_cambio_mes": [],
        }
    import cola_contable

    cierre = activo["cierre"]
    foto = activo["foto"]
    estado_antes = foto.get("estado_resultados") or {}
    estado_ahora = cola_contable.calcular_estado_resultados(con, tenant_id, anio, mes)
    filas_antes, facturas_antes = _filas_por_renglon(estado_antes)
    filas_ahora, facturas_ahora = _filas_por_renglon(estado_ahora)

    uuids = {uuid for uuid, _ in filas_antes} | {uuid for uuid, _ in filas_ahora}
    info_factura: dict[str, dict] = {}
    if uuids:
        for fila in con.execute(
            "SELECT uuid_cfdi, fecha, estatus_sat FROM facturas WHERE uuid_cfdi = ANY(%s)",
            (sorted(uuids),),
        ).fetchall():
            info_factura[str(fila["uuid_cfdi"])] = {
                "fecha": fila["fecha"],
                "periodo": _periodo_de(fila["fecha"]),
                "estatus_sat": fila.get("estatus_sat"),
            }
    periodo_txt = f"{anio:04d}-{mes:02d}"
    otro_cierre_cache: dict[str, str | None] = {}

    def _otro_cierre_con(uuid: str) -> str | None:
        if uuid in otro_cierre_cache:
            return otro_cierre_cache[uuid]
        fila = con.execute(
            """
            SELECT periodo_anio, periodo_mes
              FROM cierres_contables
             WHERE tenant_id = %s
               AND NOT (periodo_anio = %s AND periodo_mes = %s)
               AND foto::text LIKE %s
             ORDER BY periodo_anio DESC, periodo_mes DESC, version DESC
             LIMIT 1
            """,
            (str(tenant_id), anio, mes, f'%"{uuid}"%'),
        ).fetchone()
        valor = f"{int(fila['periodo_anio']):04d}-{int(fila['periodo_mes']):02d}" if fila else None
        otro_cierre_cache[uuid] = valor
        return valor

    diferencias_filas: list[dict] = []
    for clave in sorted(set(filas_antes) | set(filas_ahora)):
        uuid, item_clave = clave
        antes = filas_antes.get(clave)
        ahora = filas_ahora.get(clave)
        if antes == ahora:
            continue
        otro_periodo = None
        campos_cambiados: list[str] = []
        if antes is None and ahora is not None:
            otro_periodo = _otro_cierre_con(uuid)
            tipo = "factura_cambio_mes" if otro_periodo else "factura_nueva"
        elif ahora is None and antes is not None:
            info = info_factura.get(uuid) or {}
            tipo = (
                "factura_cambio_mes"
                if info.get("periodo") and info.get("periodo") != periodo_txt
                else "factura_eliminada"
            )
        else:
            campos_cambiados = sorted(
                campo for campo in set(antes) | set(ahora) if antes.get(campo) != ahora.get(campo)
            )
            cambio_codigo = antes.get("cuenta_codigo") != ahora.get("cuenta_codigo")
            cambio_nombre = antes.get("cuenta_nombre") != ahora.get("cuenta_nombre")
            cambio_importe = antes.get("importe") != ahora.get("importe")
            if cambio_importe and (cambio_codigo or cambio_nombre):
                tipo = "cambio_renglon"
            elif cambio_importe:
                tipo = "cambio_importe"
            elif cambio_codigo:
                tipo = "cambio_cuenta"
            elif cambio_nombre:
                tipo = "cambio_nombre_cuenta"
            else:
                tipo = "cambio_renglon"
        referencia = ahora or antes or {}
        entrada = {
            "tipo": tipo,
            "factura_uuid": uuid,
            "item_clave": item_clave,
            "descripcion": referencia.get("descripcion"),
            "antes": antes.get("cuenta_codigo") if antes else None,
            "ahora": ahora.get("cuenta_codigo") if ahora else None,
            "cuenta_antes": antes.get("cuenta_codigo") if antes else None,
            "cuenta_ahora": ahora.get("cuenta_codigo") if ahora else None,
            "cuenta_nombre_antes": antes.get("cuenta_nombre") if antes else None,
            "cuenta_nombre_ahora": ahora.get("cuenta_nombre") if ahora else None,
            "campos_cambiados": campos_cambiados,
            "importe": referencia.get("importe"),
            "importe_antes": antes.get("importe") if antes else None,
            "importe_ahora": ahora.get("importe") if ahora else None,
            "fecha_antes": antes.get("fecha") if antes else None,
            "fecha_ahora": ahora.get("fecha") if ahora else None,
        }
        info = info_factura.get(uuid) or {}
        if otro_periodo:
            entrada["periodo_foto"] = otro_periodo
            entrada["periodo_actual"] = periodo_txt
        elif info.get("periodo") and info.get("periodo") != periodo_txt:
            entrada["periodo_foto"] = periodo_txt
            entrada["periodo_actual"] = info["periodo"]
        if tipo == "factura_cambio_mes" or (referencia.get("fecha") and _periodo_de(referencia.get("fecha")) != periodo_txt):
            entrada["periodo_foto"] = entrada.get("periodo_foto") or periodo_txt
            if info.get("periodo"):
                entrada["periodo_actual"] = info["periodo"]
        diferencias_filas.append(entrada)

    nuevas = sorted(set(facturas_ahora) - set(facturas_antes))
    eliminadas = sorted(set(facturas_antes) - set(facturas_ahora))
    cambio_mes = sorted(
        {
            uuid
            for uuid, _ in (set(filas_antes) - set(filas_ahora))
            if (info_factura.get(uuid) or {}).get("periodo")
            and (info_factura.get(uuid) or {}).get("periodo") != periodo_txt
        }
        | {uuid for uuid in nuevas if _otro_cierre_con(uuid)}
    )

    diferencias_iva: list[dict] = []
    avisos_iva: list[str] = []
    foto_libro = foto.get("libro_iva")
    iva_info = foto.get("iva") or {}
    if foto_libro is None or not iva_info.get("incluido", True):
        avisos_iva = ["La foto de este cierre no incluye el Libro de IVA."]
    elif verificar_iva:
        actual = _libro_actual(con, tenant_id, anio, mes, conexion)
        if actual is not None:
            diferencias_iva, avisos_iva = _diferencias_iva(foto_libro, actual)

    total = len(diferencias_filas) + len(diferencias_iva)
    return {
        "periodo": {"anio": anio, "mes": mes},
        "cerrado": True,
        "version": cierre["version"],
        "hash": cierre["hash"],
        "diferencias": diferencias_filas,
        "diferencias_iva": diferencias_iva,
        "avisos_iva": avisos_iva,
        "numero_diferencias": total,
        "facturas_nuevas": nuevas,
        "facturas_eliminadas": eliminadas,
        "facturas_cambio_mes": cambio_mes,
    }


def traer_libro_cierre(conexion, tenant_id, anio: int, mes: int) -> tuple[dict | None, dict | None]:
    """Pide el Libro de IVA vigente a Auditoría fuera de la transacción de cierre.

    Devuelve ``(libro, None)`` si está vigente y validado, o ``(None, fallo)``
    con ``codigo``, ``motivo`` y ``detalles`` si no se pudo obtener o no está
    al día. No lanza por fallas de red ni respuestas remotas inválidas.
    """
    import iva_contabilidad

    try:
        libro_iva = iva_contabilidad.obtener_libro(
            conexion, tenant_id, anio, mes, incluir_contexto=False
        )
    except Exception as error:  # noqa: BLE001 - se informa como 409 con motivo
        detalle = str(error)[:300] or type(error).__name__
        return None, {
            "codigo": "iva_no_disponible",
            "motivo": (
                "No se pudo obtener el Libro de IVA vigente de Auditoría para cerrar el mes: "
                f"{detalle}. Corrige la conexión o confirma el cierre sin IVA."
            ),
            "detalles": {},
        }
    if not isinstance(libro_iva, dict):
        return None, {
            "codigo": "iva_no_disponible",
            "motivo": (
                "No se pudo obtener el Libro de IVA vigente de Auditoría para cerrar el mes: "
                "respuesta inválida. Corrige la conexión o confirma el cierre sin IVA."
            ),
            "detalles": {},
        }
    procedencia = libro_iva.get("procedencia") or {}
    if (
        procedencia.get("estado_datos") != "al_dia"
        or procedencia.get("hash_comparado") is not True
        or procedencia.get("servido_desde") != "auditoria"
    ):
        return None, {
            "codigo": "iva_no_vigente",
            "motivo": (
                "No se obtuvo un Libro de IVA vigente y validado de Auditoría; "
                "no se usa una copia vieja ni ceros como actual. Corrige la conexión o confirma el cierre sin IVA."
            ),
            "detalles": {"procedencia": procedencia},
        }
    return libro_iva, None


def _evento(con, tenant_id, anio, mes, version, evento, usuario_id, email, motivo=None, detalle=None) -> None:
    con.execute(
        """
        INSERT INTO cierres_contables_eventos
            (tenant_id, periodo_anio, periodo_mes, version, evento, usuario_id, usuario_email, motivo, detalle)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            str(tenant_id), anio, mes, int(version), evento,
            str(usuario_id) if usuario_id else None, email or "", motivo,
            json.dumps(detalle or {}, ensure_ascii=False, sort_keys=True, default=str),
        ),
    )


def revisar_segunda_revision(
    con,
    tenant_id,
    anio: int,
    mes: int,
    *,
    resumen_externo: dict | None = None,
) -> dict:
    """Exige la segunda revisión completa (auditoría del sistema y persona distinta).

    Se llama dentro de la misma transacción del cierre. Cuando Contabilidad usa
    el puente con Auditoría recibe el resumen de la constancia viva de Auditoría
    (``resumen_externo``) y lo valida aquí; en instalación de una sola base lo
    calcula con las mismas reglas de Auditoría. Las canceladas y los traslados
    que no están pendientes de revisión no bloquean: salen en ``excluidas``.
    """
    anio, mes = validar_periodo(anio, mes)
    if resumen_externo is not None:
        _constancia_fresca(resumen_externo, resumen_externo.get("_ahora"))
        return dict(resumen_externo.get("resumen") or {})

    import paneles
    import segunda_revision
    from psycopg.rows import dict_row

    try:
        con.row_factory = dict_row
    except Exception:  # noqa: BLE001
        pass
    inicio = date(anio, mes, 1)
    fin = date(anio + 1, 1, 1) if mes == 12 else date(anio, mes + 1, 1)
    filas = con.execute(
        "SELECT * FROM facturas WHERE tenant_id = %s AND fecha >= %s AND fecha < %s "
        "ORDER BY uuid_cfdi",
        (str(tenant_id), inicio, fin),
    ).fetchall()
    evaluados = segunda_revision.evaluar_facturas_lote(
        con, tenant_id, [dict(f) for f in filas]
    )
    faltantes: list[dict] = []
    excluidas: list[dict] = []
    con_revision = 0
    requeridas = 0
    for item in evaluados:
        factura = item["factura"]
        exclusion = item["exclusion"]
        if exclusion:
            excluidas.append({"uuid_cfdi": factura["uuid_cfdi"], "motivo": exclusion})
            continue
        requeridas += 1
        if item.get("revision"):
            con_revision += 1
        else:
            motivo = item.get("motivo") or "sin_segunda_revision"
            faltantes.append({"uuid_cfdi": factura["uuid_cfdi"], "motivo": motivo})
    resumen = {
        "total_facturas": len(evaluados),
        "requeridas": requeridas,
        "excluidas": excluidas,
        "numero_excluidas": len(excluidas),
        "con_segunda_revision": con_revision,
        "numero_faltantes": len(faltantes),
        "faltantes": faltantes,
    }
    if faltantes:
        listado = ", ".join(
            f"{f.get('uuid_cfdi')} ({_motivo_segunda_revision_legible(f.get('motivo'))})"
            for f in faltantes[:20]
        )
        if len(faltantes) > 20:
            listado += f", ... y {len(faltantes) - 20} más"
        raise ConflictoCierre(
            f"No se puede cerrar {mes:02d}/{anio}: faltan {len(faltantes)} factura(s) "
            f"por su segunda revisión antes de cerrar el mes ({listado}).",
            codigo="segunda_revision_faltante",
            detalles=resumen,
        )
    return resumen


def cerrar_periodo(
    con,
    tenant_id,
    usuario_id,
    anio: int,
    mes: int,
    *,
    libro_iva: dict | None = None,
    fallo_libro: dict | None = None,
    sin_iva: bool = False,
    motivo_sin_iva: str = "",
    segunda_revision: dict | None = None,
) -> dict:
    """Crea una versión nueva de la foto de cierre de forma atómica.

    Se ejecuta dentro de una transacción REPEATABLE READ, con un candado asesor
    de sesión por empresa y periodo tomado antes de abrir la instantánea. El
    Libro de IVA se obtuvo fuera de la transacción (``traer_libro_cierre``) y
    aquí solo se contrasta con las facturas del periodo.
    """
    anio, mes = validar_periodo(anio, mes)
    sin_iva = bool(sin_iva)
    if sin_iva and isinstance(libro_iva, dict):
        raise ConflictoCierre(
            "El Libro de IVA de Auditoría está vigente y disponible para este periodo; "
            "no se omite el IVA en silencio. Vuelve a cerrar sin marcar el cierre sin IVA.",
            codigo="iva_disponible",
        )
    if not sin_iva and not isinstance(libro_iva, dict) and fallo_libro is None:
        raise ConflictoCierre(
            "No se obtuvo un Libro de IVA vigente y validado de Auditoría; "
            "no se usa una copia vieja ni ceros como actual. Corrige la conexión o confirma el cierre sin IVA.",
            codigo="iva_no_vigente",
        )
    motivo_limpio = str(motivo_sin_iva or "").strip()[:500]
    if sin_iva and not motivo_limpio:
        motivo_limpio = "Cierre sin IVA confirmado explícitamente por el usuario."

    # Fila de estado del periodo: serializa dos cierres simultáneos del mismo mes.
    con.execute(
        """
        INSERT INTO cierres_contables_estado (tenant_id, periodo_anio, periodo_mes)
        VALUES (%s, %s, %s)
        ON CONFLICT (tenant_id, periodo_anio, periodo_mes) DO NOTHING
        """,
        (str(tenant_id), anio, mes),
    )
    estado_fila = con.execute(
        """
        SELECT * FROM cierres_contables_estado
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
         FOR UPDATE
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    if not estado_fila:
        raise ConflictoCierre(
            "No se pudo bloquear el estado del periodo para cerrar; intenta de nuevo.",
            codigo="cierre_concurrente",
        )
    if estado_fila["estado"] == "cerrado":
        raise ConflictoCierre(
            f"El periodo {mes:02d}/{anio} ya está cerrado en la versión {estado_fila['version_actual']}. "
            "Para volver a cerrarlo primero reábrelo con motivo."
        )

    import cola_contable
    import resultados

    estado = cola_contable.calcular_estado_resultados(con, tenant_id, anio, mes)
    pendientes = estado.get("pendientes") or {}
    clasificacion = estado.get("estado_clasificacion") or {}
    if not estado.get("completo") or int(clasificacion.get("pendientes") or 0) > 0 or not clasificacion.get("cola_en_cero"):
        filas_pendientes = [
            {
                "factura_uuid": linea.get("factura_uuid"),
                "item_clave": linea.get("item_clave"),
                "descripcion": linea.get("descripcion"),
                "importe": linea.get("importe"),
                "motivo": linea.get("motivo"),
            }
            for linea in (pendientes.get("filas") or [])
        ]
        preguntas_abiertas = int(clasificacion.get("preguntas_abiertas") or 0)
        raise ConflictoCierre(
            f"No se puede cerrar {mes:02d}/{anio}: el mes está incompleto "
            f"({clasificacion.get('pendientes', len(filas_pendientes))} pendiente(s) y "
            f"{preguntas_abiertas} pregunta(s) abierta(s)).",
            codigo="mes_incompleto",
            detalles={
                "pendientes": filas_pendientes,
                "numero_pendientes": int(clasificacion.get("pendientes") or len(filas_pendientes)),
                "importe_pendiente": pendientes.get("importe"),
                "preguntas_abiertas": preguntas_abiertas,
                "estado_clasificacion": clasificacion,
            },
        )

    if not sin_iva and not isinstance(libro_iva, dict):
        fallo = fallo_libro or {
            "codigo": "iva_no_vigente",
            "motivo": "No se obtuvo un Libro de IVA vigente y validado de Auditoría.",
            "detalles": {},
        }
        raise ConflictoCierre(
            fallo["motivo"],
            codigo=fallo["codigo"],
            detalles=fallo.get("detalles") or {},
        )

    if not sin_iva and isinstance(libro_iva, dict):
        _comparar_facturas_libro(con, tenant_id, anio, mes, libro_iva)

    if segunda_revision is not None:
        # Constancia viva de Auditoría: validar frescura con la hora de la base
        # dentro de la misma transacción del cierre.
        ahora_db = con.execute("SELECT now() AS ahora").fetchone()["ahora"]
        import copy as _copy

        constancia = _copy.deepcopy(segunda_revision)
        constancia["_ahora"] = ahora_db
        resumen_revision = revisar_segunda_revision(
            con, tenant_id, anio, mes, resumen_externo=constancia
        )
    else:
        resumen_revision = revisar_segunda_revision(con, tenant_id, anio, mes)

    polizas = resultados.generar_polizas(estado)
    balanza = resultados.generar_balanza(estado)

    if sin_iva:
        libro_iva = None
        iva_info = {
            "incluido": False,
            "etiqueta": "IVA no incluido",
            "motivo": motivo_limpio,
        }
    else:
        iva_info = {"incluido": True, "etiqueta": "IVA incluido", "motivo": None}

    import alertas

    alertas_foto = alertas.generar_alertas(con, tenant_id, anio, mes)
    empresa = con.execute("SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)).fetchone()
    usuario_id_real, email, nombre = _usuario(con, usuario_id)
    if not email:
        raise ConflictoCierre("No se pudo identificar al usuario que cierra el periodo.")
    version = int(estado_fila.get("version_ultima") or 0) + 1

    foto = {
        "formato": 1,
        "empresa": {
            "rfc": empresa["rfc"] if empresa else "",
            "nombre": empresa["nombre"] if empresa else "",
        },
        "periodo": estado.get("periodo") or {"anio": anio, "mes": mes},
        "estado_resultados": estado,
        "polizas": polizas,
        "polizas_totales": resultados.totales_polizas(polizas),
        "balanza": balanza,
        "balanza_totales": resultados.totales_balanza(balanza),
        "libro_iva": libro_iva,
        "iva": iva_info,
        "alertas": alertas_foto,
    }
    foto = _normalizar_json(foto)
    huella = hash_foto(foto)
    cerrado_en = ahora()
    creado = con.execute(
        """
        INSERT INTO cierres_contables (
            tenant_id, periodo_anio, periodo_mes, version, foto, hash,
            iva_incluido, motivo_sin_iva, usuario_id, usuario_email, usuario_nombre, cerrado_en
        ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, periodo_anio, periodo_mes, version, hash, iva_incluido, motivo_sin_iva,
                  usuario_id, usuario_email, usuario_nombre, cerrado_en
        """,
        (
            str(tenant_id), anio, mes, version,
            json_canonico(foto), huella,
            not sin_iva, motivo_limpio if sin_iva else None,
            usuario_id_real, email, nombre, cerrado_en,
        ),
    ).fetchone()
    con.execute(
        """
        UPDATE cierres_contables_estado
           SET estado = 'cerrado', version_actual = %s, version_ultima = %s,
               actualizado_en = now()
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (version, version, str(tenant_id), anio, mes),
    )
    _evento(
        con, tenant_id, anio, mes, version, "cerrado", usuario_id_real, email, None,
        {"hash": huella, "iva_incluido": not sin_iva, "numero_polizas": len(polizas), "numero_balanza": len(balanza)},
    )
    publico = _publico_fila(creado)
    publico["foto"] = foto
    publico["hash_verificado"] = verificar_hash_foto(publico, foto)
    return publico


def reabrir_periodo(con, tenant_id, usuario_id, anio: int, mes: int, motivo: str) -> dict:
    """Reabre un periodo cerrado conservando todas las versiones de la foto."""
    anio, mes = validar_periodo(anio, mes)
    motivo_limpio = str(motivo or "").strip()[:500]
    if not motivo_limpio:
        raise DatosInvalidosCierre("Reabrir un mes exige indicar un motivo.")
    estado_fila = con.execute(
        """
        SELECT * FROM cierres_contables_estado
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
         FOR UPDATE
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    if not estado_fila or estado_fila["estado"] != "cerrado":
        raise ConflictoCierre(f"El periodo {mes:02d}/{anio} no está cerrado.")
    version = int(estado_fila["version_actual"])
    usuario_id_real, email, _ = _usuario(con, usuario_id)
    con.execute(
        """
        UPDATE cierres_contables_estado
           SET estado = 'abierto', version_actual = NULL,
               reabierto_por = %s, reabierto_en = now(), motivo_reapertura = %s,
               actualizado_en = now()
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (usuario_id_real, motivo_limpio, str(tenant_id), anio, mes),
    )
    _evento(
        con, tenant_id, anio, mes, version, "reabierto", usuario_id_real, email, motivo_limpio,
        {"version_reabierta": version, "version_ultima": int(estado_fila["version_ultima"])},
    )
    return {
        "anio": anio,
        "mes": mes,
        "periodo": {"anio": anio, "mes": mes},
        "cerrado": False,
        "reabierto": True,
        "estado_cierre": "borrador",
        "borrador": True,
        "version_reabierta": version,
        "version_ultima": int(estado_fila["version_ultima"]),
        "usuario": email,
        "usuario_id": usuario_id_real,
        "fecha": ahora().isoformat(),
        "motivo": motivo_limpio,
    }


def _historial_filas(con, tenant_id, anio: int, mes: int) -> list[dict]:
    filas = con.execute(
        """
        SELECT id, periodo_anio, periodo_mes, version, hash, iva_incluido, motivo_sin_iva,
               usuario_id, usuario_email, usuario_nombre, cerrado_en
          FROM cierres_contables
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
         ORDER BY version DESC
        """,
        (str(tenant_id), anio, mes),
    ).fetchall()
    return [_publico_fila(fila) for fila in filas]


def obtener_cierre(
    con, tenant_id, anio: int, mes: int, version: int | None = None, *, conexion=None
) -> dict:
    """Metadatos y foto de una versión (la vigente o la indicada)."""
    anio, mes = validar_periodo(anio, mes)
    estado_fila = con.execute(
        """
        SELECT * FROM cierres_contables_estado
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    if version is None:
        if estado_fila and estado_fila["estado"] == "cerrado":
            version = int(estado_fila["version_actual"])
        elif estado_fila and int(estado_fila["version_ultima"]) > 0:
            version = int(estado_fila["version_ultima"])
        else:
            raise NoEncontradoCierre(f"El periodo {mes:02d}/{anio} no tiene cierres guardados.")
    else:
        version = _entero(version, "La versión", 1, 1_000_000)
    fila = con.execute(
        """
        SELECT id, periodo_anio, periodo_mes, version, foto, hash, iva_incluido, motivo_sin_iva,
               usuario_id, usuario_email, usuario_nombre, cerrado_en
          FROM cierres_contables
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s AND version = %s
        """,
        (str(tenant_id), anio, mes, version),
    ).fetchone()
    if not fila:
        raise NoEncontradoCierre(f"No existe la versión {version} del cierre de {mes:02d}/{anio}.")
    foto = _foto_dict(fila.get("foto"))
    publico = _publico_fila(fila)
    if not verificar_hash_foto(publico, foto):
        raise ConflictoCierre(
            f"La foto de cierre de {mes:02d}/{anio} (versión {version}) no supera la "
            "verificación de integridad (hash). No se sirve ni se exporta hasta corregir el cierre.",
            codigo="foto_invalida",
            detalles={"anio": anio, "mes": mes, "version": version},
        )
    publico["vigente"] = bool(
        estado_fila and estado_fila["estado"] == "cerrado" and int(estado_fila["version_actual"]) == version
    )
    publico["estado_actual"] = (
        "cerrado" if estado_fila and estado_fila["estado"] == "cerrado"
        else ("abierto" if estado_fila else "sin_cierre")
    )
    publico["version_actual"] = int(estado_fila["version_actual"]) if estado_fila and estado_fila["version_actual"] else None
    publico["version_ultima"] = int(estado_fila["version_ultima"]) if estado_fila else version
    publico["foto"] = foto
    publico["hash_verificado"] = True
    publico["libro_iva"] = foto.get("libro_iva")
    publico["iva"] = foto.get("iva")
    if publico["vigente"]:
        dif = diferencias(
            con, tenant_id, anio, mes, conexion=conexion, verificar_iva=True
        )
        publico["numero_diferencias"] = dif["numero_diferencias"]
        publico["diferencias"] = dif["diferencias"]
        publico["diferencias_iva"] = dif["diferencias_iva"]
        publico["avisos_iva"] = dif["avisos_iva"]
        publico["aviso_iva"] = dif["avisos_iva"][0] if dif["avisos_iva"] else None
        publico["diferencias_detalle"] = dif
    else:
        publico["numero_diferencias"] = 0
        publico["diferencias"] = []
        publico["diferencias_iva"] = []
        publico["avisos_iva"] = []
        publico["aviso_iva"] = None
    return publico


def historial(con, tenant_id, anio: int, mes: int) -> dict:
    """Versiones y eventos del periodo para consultar la trazabilidad."""
    anio, mes = validar_periodo(anio, mes)
    estado_fila = con.execute(
        """
        SELECT * FROM cierres_contables_estado
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
        """,
        (str(tenant_id), anio, mes),
    ).fetchone()
    eventos = con.execute(
        """
        SELECT id, version, evento, usuario_id, usuario_email, motivo, detalle, creado_en
          FROM cierres_contables_eventos
         WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
         ORDER BY id DESC
        """,
        (str(tenant_id), anio, mes),
    ).fetchall()
    versiones = _historial_filas(con, tenant_id, anio, mes)
    version_actual = (
        int(estado_fila["version_actual"])
        if estado_fila and estado_fila["estado"] == "cerrado" and estado_fila["version_actual"]
        else None
    )
    for version in versiones:
        version["vigente"] = bool(version_actual == version["version"])
    return {
        "anio": anio,
        "mes": mes,
        "periodo": {"anio": anio, "mes": mes},
        "cerrado": version_actual is not None,
        "estado_cierre": "cerrado" if version_actual is not None else "borrador",
        "borrador": version_actual is None,
        "version_actual": version_actual,
        "version_ultima": int(estado_fila["version_ultima"]) if estado_fila else 0,
        "reabierto_por": str(estado_fila["reabierto_por"]) if estado_fila and estado_fila.get("reabierto_por") else None,
        "reabierto_en": _iso(estado_fila.get("reabierto_en")) if estado_fila else None,
        "motivo_reapertura": estado_fila.get("motivo_reapertura") if estado_fila else None,
        "versiones": versiones,
        "eventos": [
            {
                "id": int(fila["id"]) if not isinstance(fila["id"], int) else fila["id"],
                "version": int(fila["version"]),
                "evento": fila["evento"],
                "usuario": fila.get("usuario_email") or "",
                "usuario_id": str(fila["usuario_id"]) if fila.get("usuario_id") else None,
                "motivo": fila.get("motivo"),
                "detalle": fila.get("detalle") or {},
                "fecha": _iso(fila.get("creado_en")),
            }
            for fila in eventos
        ],
    }
