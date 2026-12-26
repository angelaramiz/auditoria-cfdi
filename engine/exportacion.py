"""Reglas compartidas de exportación y copia de hojas (H4-F4).

Todo archivo .xlsx sale del mismo cálculo del servidor que la pantalla, con
roles explícitos, límite de filas, bitácora sin datos personales y celdas de
texto seguras (nunca fórmulas).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import cmp_to_key
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from fastapi.responses import Response

import xlsx_export

ROLES_EXPORTACION = ("administrador", "fiscalista", "auditor")
MAX_FILAS_EXPORTACION = 50_000
MEDIA_TYPE_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_RE_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_RE_RFC = re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b", re.IGNORECASE)

# Filtros cuyo valor puede registrarse en bitácora sin exponer nombres, RFC ni
# UUID. Cualquier otra clave o valor libre se marca como omitido.
_CLAVES_FILTRO_PUBLICAS = {
    "anio", "mes", "estado", "tipo", "moneda", "fuente", "verdad", "lado",
    "segunda_revision", "con_bloqueos", "con_hallazgos", "orden", "direccion",
    "etapa", "etapa_paso", "solo_atrasadas", "hoja", "seccion", "origen",
    "periodo", "huso", "col_fecha", "col_tipo", "col_lado", "col_subtotal",
    "col_iva", "col_total", "col_moneda", "col_metodo_pago", "col_estatus_sat",
    "col_bloqueos", "col_hallazgos", "col_segunda_revision", "col_aviso",
    "col_etapa", "col_estado", "col_ultimo_evento", "col_atraso",
    "col_seccion", "col_grupo", "col_tipo_cfdi", "col_ambito", "col_origen",
    "col_codigo", "col_importe", "col_conceptos", "col_facturas",
    "col_clave_prod_serv", "col_item_clave", "orden_clave", "orden_direccion",
    "columnas",
}
_CLAVES_FILTRO_SIEMPRE_OMITIDAS = {
    "texto", "busqueda", "q", "buscar", "col_emisor", "col_cliente",
    "col_rfc_emisor", "col_rfc_receptor", "col_uuid", "col_contraparte",
    "col_nombre_contraparte", "col_rfc_contraparte", "col_nombre_emisor",
    "col_descripcion", "col_evidencia", "col_regla", "col_justificacion",
    "col_detalle", "col_nombre", "col_cuenta", "col_cuenta_codigo",
    "col_cuenta_nombre", "col_atributos", "col_factura_uuid",
}


def exigir_exportacion(sesion: dict) -> None:
    """Solo administrador, fiscalista y auditor pueden exportar o copiar hojas."""
    if sesion.get("rol") not in ROLES_EXPORTACION:
        raise HTTPException(
            status_code=403,
            detail="Solo administrador, fiscalista o auditor pueden exportar o copiar hojas.",
        )


def periodo_exportacion(anio: int | None, mes: int | None) -> str:
    if anio is not None and mes is not None:
        return f"{int(anio):04d}-{int(mes):02d}"
    if anio is not None:
        return f"{int(anio):04d}"
    if mes is not None:
        return f"mes-{int(mes):02d}"
    return "todos"


def _slug_texto(texto: Any) -> str:
    normal = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    limpio = re.sub(r"[^A-Za-z0-9._-]+", "_", normal).strip("_.")
    return limpio.lower()


def nombre_archivo_xlsx(hoja: str, periodo: str) -> str:
    hoja_slug = _slug_texto(hoja)[:48] or "exportacion"
    periodo_slug = _slug_texto(str(periodo).replace("/", "-"))[:24] or "todos"
    return f"{hoja_slug}_{periodo_slug}.xlsx"


def sanear_filtros(filtros: dict[str, Any] | None) -> dict[str, Any]:
    """Devuelve una copia de los filtros aplicados sin RFC, nombres ni UUID."""
    salida: dict[str, Any] = {}
    for clave, valor in (filtros or {}).items():
        if valor is None or valor == "" or valor == [] or valor == {}:
            continue
        clave_txt = str(clave)
        if isinstance(valor, dict):
            anidado = sanear_filtros(valor)
            if anidado:
                salida[clave_txt] = anidado
            continue
        if isinstance(valor, (list, tuple)):
            if all(isinstance(v, (bool, int)) for v in valor):
                salida[clave_txt] = list(valor)
            else:
                salida[clave_txt] = ["<omitido>" for _ in valor]
            continue
        if isinstance(valor, bool):
            salida[clave_txt] = valor
            continue
        if isinstance(valor, int) and clave_txt not in ("col_uuid",):
            salida[clave_txt] = valor
            continue
        if isinstance(valor, Decimal):
            salida[clave_txt] = str(valor)
            continue
        texto = str(valor).strip()
        if not texto:
            continue
        if clave_txt in _CLAVES_FILTRO_SIEMPRE_OMITIDAS or clave_txt not in _CLAVES_FILTRO_PUBLICAS:
            salida[clave_txt] = "<omitido>"
            continue
        if _RE_UUID.search(texto) or _RE_RFC.search(texto) or len(texto) > 120:
            salida[clave_txt] = "<omitido>"
            continue
        salida[clave_txt] = texto
    return salida


def verificar_limite(filas: int) -> None:
    if filas > MAX_FILAS_EXPORTACION:
        raise HTTPException(
            status_code=409,
            detail=(
                f"La exportación tiene {filas} filas y el límite es de {MAX_FILAS_EXPORTACION:,} filas. "
                "Acota los filtros para descargar un archivo completo; no se generó un archivo truncado."
            ),
        )


def respuesta_xlsx(
    *,
    hoja: str,
    periodo: str,
    nombre_hoja: str,
    columnas: list[xlsx_export.ColumnaXlsx | dict[str, Any]],
    filas: Iterable[Iterable[Any]],
    totales: Iterable[Iterable[Any]] | None = None,
    max_filas: int = MAX_FILAS_EXPORTACION,
) -> Response:
    filas_lista = list(filas)
    if len(filas_lista) > max_filas:
        raise HTTPException(
            status_code=409,
            detail=(
                f"La exportación tiene {len(filas_lista)} filas y el límite es de {max_filas:,} filas. "
                "Acota los filtros para descargar un archivo completo; no se generó un archivo truncado."
            ),
        )
    contenido = xlsx_export.construir_xlsx(
        nombre_hoja, columnas, filas_lista, totales=totales
    )
    archivo = nombre_archivo_xlsx(hoja, periodo)
    return Response(
        content=contenido,
        media_type=MEDIA_TYPE_XLSX,
        headers={
            "Content-Disposition": f'attachment; filename="{archivo}"',
            "Cache-Control": "no-store",
            "X-Exportacion-Hoja": _slug_texto(hoja),
            "X-Exportacion-Periodo": _slug_texto(periodo),
            "X-Exportacion-Filas": str(len(filas_lista)),
        },
    )


def importe_decimal(valor: Any) -> Decimal | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, Decimal):
        return valor
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        return None


def fecha_de_iso(valor: Any) -> date | None:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        return None


def fecha_hora_local(valor: Any, zona: ZoneInfo | str | None = None) -> datetime | None:
    if not valor:
        return None
    if isinstance(valor, str):
        try:
            fecha = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif isinstance(valor, datetime):
        fecha = valor
    else:
        return None
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    if isinstance(zona, str):
        try:
            zona = ZoneInfo(zona)
        except (ZoneInfoNotFoundError, ValueError):
            zona = None
    if zona is not None:
        fecha = fecha.astimezone(zona)
    return fecha.replace(tzinfo=None, microsecond=0)


def zona_horaria(nombre: str | None) -> ZoneInfo:
    nombre = (nombre or "America/Mexico_City").strip()
    try:
        return ZoneInfo(nombre)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise HTTPException(status_code=422, detail=f"El huso horario no es válido: {nombre}.") from error


def normalizar_texto_hoja(texto: Any) -> str:
    cadena = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in cadena if not unicodedata.combining(c)).lower()


def numero_de_texto(valor: Any) -> Decimal | None:
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, (int, Decimal)):
        return Decimal(str(valor))
    if isinstance(valor, float):
        return Decimal(str(valor))
    limpio = re.sub(r"[\s,$]", "", str(valor).replace("−", "-"))
    if not limpio:
        return None
    try:
        return Decimal(limpio)
    except (InvalidOperation, ValueError):
        return None


def _valor_columna(columna: dict[str, Any], fila: dict[str, Any]) -> str:
    funcion = columna.get("valor")
    if callable(funcion):
        return str(funcion(fila) or "")
    valor = fila.get(columna["clave"])
    if valor is None:
        return ""
    return valor if isinstance(valor, str) else str(valor)


def _valor_filtro_columna(columna: dict[str, Any], fila: dict[str, Any]) -> str:
    funcion = columna.get("filtrar")
    if callable(funcion):
        return str(funcion(fila) or "")
    return _valor_columna(columna, fila)


def filtrar_y_ordenar_hoja(
    filas: list[dict[str, Any]],
    columnas: list[dict[str, Any]],
    *,
    busqueda: str = "",
    filtros: dict[str, str] | None = None,
    orden: str | None = None,
    direccion: str = "asc",
) -> list[dict[str, Any]]:
    """Replica el filtro, búsqueda y orden locales de HojaCalculo para exportar."""
    resultado = list(filas)
    consulta = normalizar_texto_hoja((busqueda or "").strip())
    if consulta:
        resultado = [
            fila
            for fila in resultado
            if any(consulta in normalizar_texto_hoja(_valor_columna(col, fila)) for col in columnas)
        ]
    activos = [
        (clave, normalizar_texto_hoja(str(valor).strip()))
        for clave, valor in (filtros or {}).items()
        if str(valor or "").strip()
    ]
    if activos:
        por_clave = {col["clave"]: col for col in columnas}
        filtrados: list[dict[str, Any]] = []
        for fila in resultado:
            coincide = True
            for clave, buscado in activos:
                columna = por_clave.get(clave)
                if not columna or columna.get("filtrable") is False:
                    continue
                if buscado not in normalizar_texto_hoja(_valor_filtro_columna(columna, fila)):
                    coincide = False
                    break
            if coincide:
                filtrados.append(fila)
        resultado = filtrados
    clave_orden = (orden or "").strip()
    if clave_orden:
        columna = next((col for col in columnas if col["clave"] == clave_orden), None)
        if columna and columna.get("ordenable") is not False:
            tipo = columna.get("tipo", "texto")
            funcion_orden = columna.get("ordenar")

            def valor_orden(fila: dict[str, Any]) -> Any:
                bruto = funcion_orden(fila) if callable(funcion_orden) else _valor_columna(columna, fila)
                if tipo == "numero":
                    return numero_de_texto(bruto)
                if bruto is None:
                    return None
                return str(bruto)

            valores = [valor_orden(fila) for fila in resultado]

            def comparar(i: int, j: int) -> int:
                a, b = valores[i], valores[j]
                vacio_a = a is None or a == ""
                vacio_b = b is None or b == ""
                if vacio_a or vacio_b:
                    base = 0 if (vacio_a and vacio_b) else (1 if vacio_a else -1)
                elif isinstance(a, Decimal) and isinstance(b, Decimal):
                    base = (a > b) - (a < b)
                else:
                    ta = normalizar_texto_hoja(a)
                    tb = normalizar_texto_hoja(b)
                    base = 0 if ta == tb else (-1 if ta < tb else 1)
                return -base if (direccion or "asc").lower() == "desc" else base

            indices = sorted(range(len(resultado)), key=cmp_to_key(comparar))
            resultado = [resultado[i] for i in indices]
    return resultado
