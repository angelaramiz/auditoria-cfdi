"""Libro de IVA en Contabilidad: un solo cálculo en Auditoría y copia aislada.

- La consulta viva usa la ruta de servicio `GET /api/v1/puente/iva/libro` de
  Auditoría con el token cifrado de la empresa (nunca una sesión de usuario).
- Si Auditoría responde, se guarda la copia íntegra en
  `contabilidad_iva_libro` (RLS por empresa) y se devuelve el libro tal cual,
  con procedencia y `hash_comparado: true`.
- Si Auditoría no responde, se devuelve la última copia de esa empresa marcada
  `atrasado` y `hash_comparado: false`; nunca se marca al día sin comparar la
  huella en esa consulta. Si no hay copia, se informa error (HTTP 503 en la
  API); no se inventa un IVA ni se calcula localmente.
- Las decisiones del contador/fiscalista quedan como pendientes visibles en
  `contexto_contable.decisiones_pendientes` y no cambian las cifras del Libro.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import cola_contable
import puente
from boveda import descifrar_secreto

LOGGER = logging.getLogger(__name__)
SERVICIO_REMOTO = "auditoria"
HEXADECIMALES = set("0123456789abcdef")
DECIMAL_2 = re.compile(r"^-?\d+\.\d{2}$")
FECHA_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _hash_valido(valor: Any) -> bool:
    if not isinstance(valor, str):
        return False
    return len(valor) == 64 and all(c in HEXADECIMALES for c in valor)


def _decimal_2(valor: Any) -> bool:
    return isinstance(valor, str) and bool(DECIMAL_2.match(valor))


def _entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _validar_bloque(nombre: str, bloque: Any) -> None:
    if not isinstance(bloque, dict):
        raise ErrorIvaContabilidad(f"Auditoría devolvió el bloque {nombre} inválido.")
    if not _decimal_2(bloque.get("total_base")) or not _decimal_2(bloque.get("total_iva")):
        raise ErrorIvaContabilidad(f"Auditoría devolvió totales inválidos en {nombre}.")
    por_tasa = bloque.get("por_tasa")
    if not isinstance(por_tasa, dict):
        raise ErrorIvaContabilidad(f"Auditoría devolvió por_tasa inválido en {nombre}.")
    for grupo, datos in por_tasa.items():
        if not isinstance(grupo, str) or not isinstance(datos, dict):
            raise ErrorIvaContabilidad(f"Auditoría devolvió un grupo inválido en {nombre}.")
        if not _decimal_2(datos.get("base")) or not _decimal_2(datos.get("iva")):
            raise ErrorIvaContabilidad(f"Auditoría devolvió importes inválidos en el grupo {grupo} de {nombre}.")
        if not _entero(datos.get("facturas")) or not _entero(datos.get("filas")):
            raise ErrorIvaContabilidad(f"Auditoría devolvió conteos inválidos en el grupo {grupo} de {nombre}.")
    filas = bloque.get("filas")
    if not isinstance(filas, list):
        raise ErrorIvaContabilidad(f"Auditoría devolvió filas inválidas en {nombre}.")
    for fila in filas:
        if not isinstance(fila, dict):
            raise ErrorIvaContabilidad(f"Auditoría devolvió una fila inválida en {nombre}.")
        if not isinstance(fila.get("factura_uuid"), str) or not fila.get("factura_uuid"):
            raise ErrorIvaContabilidad(f"Auditoría devolvió una fila sin factura en {nombre}.")
        if not _decimal_2(fila.get("base")) or not _decimal_2(fila.get("iva")):
            raise ErrorIvaContabilidad(f"Auditoría devolvió importes inválidos en una fila de {nombre}.")


def _validar_periodo(anio: Any, mes: Any) -> tuple[int, int]:
    try:
        anio_int, mes_int = int(anio), int(mes)
    except (TypeError, ValueError) as error:
        raise ErrorIvaContabilidad("El periodo debe indicar año y mes.") from error
    if not (2000 <= anio_int <= 2100) or not (1 <= mes_int <= 12):
        raise ErrorIvaContabilidad("El periodo debe tener un año entre 2000 y 2100 y un mes entre 1 y 12.")
    return anio_int, mes_int

DECISIONES_PENDIENTES: tuple[dict[str, str], ...] = (
    {
        "clave": "retenciones",
        "titulo": "Retenciones de IVA e ISR",
        "detalle": "El Libro actual no descuenta retenciones; el contador o fiscalista debe definir si se muestran aparte o afectan el acreditable.",
    },
    {
        "clave": "notas_credito",
        "titulo": "Mes de las notas de crédito",
        "detalle": "La nota recibida antes del pago de una PPD en el mismo mes ya reduce su saldo y deja de restarse dos veces; si es de otro emisor o su proporción de IVA difiere más de la tolerancia de redondeo por concepto (medio centavo por cada concepto de la PPD prorrateado por la base de la nota, más medio centavo por cada concepto de la nota, mínimo un centavo), no se aplica la regla y se avisa. Falta confirmar el mes de las demás notas y el reparto con tasas mezcladas.",
    },
    {
        "clave": "ppd_fecha_pago",
        "titulo": "PPD por fecha de pago",
        "detalle": "Hoy el IVA de PPD se acredita en el mes de la fecha de pago del REP; falta confirmar el criterio con el fiscalista.",
    },
    {
        "clave": "moneda_extranjera",
        "titulo": "Moneda extranjera",
        "detalle": "Hoy las facturas o pagos distintos de MXN se excluyen con motivo; falta definir si se convierten y con qué tipo de cambio.",
    },
    {
        "clave": "mes_incompleto",
        "titulo": "Mes incompleto: aviso o bloqueo",
        "detalle": "Hoy se informa el estado del mes sin cambiar las cifras; falta decidir si se muestra con aviso o se bloquean las cifras.",
    },
    {
        "clave": "antiguedad_libro",
        "titulo": "Antigüedad máxima y bloqueo por atraso",
        "detalle": "La copia se marca atrasada si Auditoría no responde; falta definir la antigüedad máxima y si un mes cerrado se bloquea.",
    },
)


class ErrorIvaContabilidad(ValueError):
    """Error de disponibilidad o validación del Libro de IVA en Contabilidad."""


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _fecha_hora(valor: Any) -> datetime:
    if isinstance(valor, datetime):
        fecha = valor
    else:
        texto = str(valor or "").strip()
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        try:
            fecha = datetime.fromisoformat(texto)
        except ValueError as error:
            raise ErrorIvaContabilidad("Auditoría devolvió una fecha inválida en la procedencia del Libro.") from error
    if fecha.tzinfo is None:
        return fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc)


def _configuracion_remota(con, tenant_id) -> tuple[str, str]:
    fila = con.execute(
        "SELECT url, token_cifrado, activo FROM puente_conexiones WHERE servicio_remoto = %s",
        (SERVICIO_REMOTO,),
    ).fetchone()
    if not fila or not fila["activo"]:
        raise ErrorIvaContabilidad(
            "No hay una conexión activa con Auditoría para consultar el Libro de IVA."
        )
    try:
        token = descifrar_secreto(fila["token_cifrado"])
    except Exception as error:  # noqa: BLE001
        raise ErrorIvaContabilidad(
            "No se pudo leer el token de enlace con Auditoría; vuelve a configurar la conexión."
        ) from error
    return str(fila["url"]), token


def _contexto_contable(conexion, tenant_id, anio: int, mes: int) -> dict[str, Any]:
    """Estado de clasificación local y decisiones pendientes, sin tocar cifras."""
    contexto: dict[str, Any] = {
        "disponible": False,
        "mes_completo": None,
        "pendientes": None,
        "preguntas_abiertas": None,
        "etiqueta": "Estado de clasificación de Contabilidad no disponible.",
        "decisiones_pendientes": list(DECISIONES_PENDIENTES),
    }
    try:
        with conexion(tenant_id) as con:
            estado = cola_contable.calcular_estado_resultados(con, tenant_id, anio, mes)
        clasificacion = estado.get("estado_clasificacion") or {}
        pendientes = int(clasificacion.get("pendientes") or 0)
        preguntas = int(clasificacion.get("preguntas_abiertas") or 0)
        completo = bool(clasificacion.get("completo")) and pendientes == 0
        contexto.update(
            {
                "disponible": True,
                "mes_completo": completo,
                "pendientes": pendientes,
                "preguntas_abiertas": preguntas,
                "etiqueta": (
                    "Mes completo en Contabilidad."
                    if completo
                    else f"Mes incompleto en Contabilidad: {pendientes} renglón(es) pendiente(s). Las cifras del Libro se muestran sin cambios."
                ),
            }
        )
    except Exception as error:  # noqa: BLE001 - el estado local no debe tumbar el Libro
        LOGGER.warning("No se pudo leer el estado contable del periodo: %s", type(error).__name__)
    return contexto


def _guardar_copia(conexion, tenant_id, anio: int, mes: int, libro: dict, procedencia: dict, generado_en: datetime) -> dict[str, Any]:
    """Guarda la copia solo si no existe una respuesta más nueva de Auditoría.

    ``generado_en`` es la hora de Auditoría; ``recibido_en`` es la hora de
    Contabilidad. Si ya hay una copia con ``generado_en`` posterior, la
    respuesta vieja no la pisa y se devuelve la copia más nueva para servirla.
    """
    anio, mes = _validar_periodo(anio, mes)
    hash_entradas = str(procedencia.get("hash_entradas") or "")
    if not _hash_valido(hash_entradas):
        raise ErrorIvaContabilidad("La huella de entradas del Libro debe tener 64 caracteres hexadecimales.")
    recibido_en = _ahora()
    with conexion(tenant_id) as con:
        # INSERT ... ON CONFLICT RETURNING evita la carrera cuando aún no hay
        # fila: si otra petición insertó una versión más nueva, el WHERE no
        # actualiza y no devuelve fila; entonces se relee la copia nueva.
        fila = con.execute(
            """
            INSERT INTO contabilidad_iva_libro (
                tenant_id, periodo_anio, periodo_mes, payload, hash_entradas,
                base_fiscal, generado_en, recibido_en
            ) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, periodo_anio, periodo_mes) DO UPDATE SET
                payload = EXCLUDED.payload,
                hash_entradas = EXCLUDED.hash_entradas,
                base_fiscal = EXCLUDED.base_fiscal,
                generado_en = EXCLUDED.generado_en,
                recibido_en = EXCLUDED.recibido_en
            WHERE contabilidad_iva_libro.generado_en <= EXCLUDED.generado_en
            RETURNING generado_en, recibido_en
            """,
            (
                str(tenant_id),
                anio,
                mes,
                json.dumps(libro, ensure_ascii=False, default=str),
                hash_entradas,
                procedencia["base_fiscal"],
                generado_en,
                recibido_en,
            ),
        ).fetchone()
        if fila is None:
            existente = con.execute(
                """
                SELECT payload, hash_entradas, base_fiscal, generado_en, recibido_en
                  FROM contabilidad_iva_libro
                 WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
                """,
                (str(tenant_id), anio, mes),
            ).fetchone()
            if existente is None:
                raise ErrorIvaContabilidad("No se pudo guardar ni leer la copia del Libro de IVA.")
            return {
                "guardada": False,
                "motivo": "respuesta_mas_vieja",
                "payload": dict(existente["payload"] or {}),
                "hash_entradas": existente["hash_entradas"],
                "base_fiscal": existente["base_fiscal"],
                "generado_en": _fecha_hora(existente["generado_en"]),
                "recibido_en": _fecha_hora(existente["recibido_en"]),
            }
    return {
        "guardada": True,
        "generado_en": _fecha_hora(fila["generado_en"]),
        "recibido_en": _fecha_hora(fila["recibido_en"]),
        "hash_entradas": hash_entradas,
        "base_fiscal": procedencia["base_fiscal"],
    }


def _procedencia_servida(
    procedencia: dict,
    *,
    generado_en: datetime,
    recibido_en: datetime,
    consultado_en: datetime,
    estado_datos: str,
    servido_desde: str,
    hash_comparado: bool,
    aviso: str | None,
) -> dict[str, Any]:
    return {
        "servicio": procedencia.get("servicio") or "auditoria",
        "motor": procedencia.get("motor") or "engine/iva.py",
        "base_fiscal": procedencia["base_fiscal"],
        "generado_en": generado_en.isoformat(),
        "recibido_en": recibido_en.isoformat(),
        "consultado_en": consultado_en.isoformat(),
        "hash_entradas": procedencia["hash_entradas"],
        "estado_datos": estado_datos,
        "servido_desde": servido_desde,
        "hash_comparado": hash_comparado,
        "aviso": aviso,
    }


def _validar_remoto(respuesta: Any, anio: int, mes: int, empresa_rfc: str) -> tuple[dict, dict, datetime]:
    if not isinstance(respuesta, dict):
        raise ErrorIvaContabilidad("Auditoría no devolvió un objeto de Libro de IVA válido.")
    libro = respuesta.get("libro")
    if not isinstance(libro, dict):
        raise ErrorIvaContabilidad("Auditoría no devolvió el objeto del Libro de IVA.")
    periodo = libro.get("periodo")
    if not isinstance(periodo, dict):
        raise ErrorIvaContabilidad("Auditoría devolvió un periodo inválido en el Libro de IVA.")
    if not _entero(periodo.get("anio")) or not _entero(periodo.get("mes")):
        raise ErrorIvaContabilidad("Auditoría devolvió un periodo inválido en el Libro de IVA.")
    if periodo.get("anio") != anio or periodo.get("mes") != mes:
        raise ErrorIvaContabilidad("Auditoría devolvió el Libro de IVA de otro periodo.")
    desde_texto, hasta_texto = periodo.get("desde"), periodo.get("hasta")
    if (
        not isinstance(desde_texto, str)
        or not isinstance(hasta_texto, str)
        or not FECHA_ISO.match(desde_texto)
        or not FECHA_ISO.match(hasta_texto)
    ):
        raise ErrorIvaContabilidad("Auditoría devolvió fechas de periodo inválidas en el Libro de IVA.")
    try:
        desde = date.fromisoformat(desde_texto)
        hasta = date.fromisoformat(hasta_texto)
    except ValueError as error:
        raise ErrorIvaContabilidad("Auditoría devolvió fechas de periodo inválidas en el Libro de IVA.") from error
    esperado_desde = date(anio, mes, 1)
    esperado_hasta = date(anio + (1 if mes == 12 else 0), 1 if mes == 12 else mes + 1, 1) - timedelta(days=1)
    if desde != esperado_desde or hasta != esperado_hasta:
        raise ErrorIvaContabilidad("Auditoría devolvió el Libro de IVA de otro periodo.")
    rfc_periodo = periodo.get("empresa_rfc")
    if not isinstance(rfc_periodo, str) or not rfc_periodo.strip():
        raise ErrorIvaContabilidad("Auditoría devolvió el RFC de empresa inválido en el Libro de IVA.")
    if rfc_periodo.strip().upper() != str(empresa_rfc).strip().upper():
        raise ErrorIvaContabilidad("Auditoría devolvió el Libro de IVA de otra empresa.")
    empresa = respuesta.get("empresa")
    if not isinstance(empresa, dict) or not isinstance(empresa.get("rfc"), str):
        raise ErrorIvaContabilidad("Auditoría no devolvió la empresa del Libro de IVA.")
    if empresa["rfc"].strip().upper() != str(empresa_rfc).strip().upper():
        raise ErrorIvaContabilidad("Auditoría devolvió el Libro de IVA de otra empresa.")
    for nombre in ("causado", "acreditable", "no_acreditable"):
        _validar_bloque(nombre, libro.get(nombre))
    for nombre in ("pendiente_ppd", "excluidas", "avisos"):
        valor = libro.get(nombre)
        if not isinstance(valor, list) or any(not isinstance(item, dict) for item in valor):
            raise ErrorIvaContabilidad(f"Auditoría devolvió {nombre} inválido en el Libro de IVA.")
    for pendiente in libro.get("pendiente_ppd", []):
        if not isinstance(pendiente.get("factura_uuid"), str) or not _decimal_2(pendiente.get("iva_pendiente")):
            raise ErrorIvaContabilidad("Auditoría devolvió un pendiente PPD inválido en el Libro de IVA.")
    if not _decimal_2(libro.get("pendiente_ppd_iva")):
        raise ErrorIvaContabilidad("Auditoría devolvió el total pendiente PPD inválido en el Libro de IVA.")
    pendiente_pue = libro.get("pendiente_pue", [])
    if not isinstance(pendiente_pue, list) or any(not isinstance(item, dict) for item in pendiente_pue):
        raise ErrorIvaContabilidad("Auditoría devolvió pendiente_pue inválido en el Libro de IVA.")
    for pendiente in pendiente_pue:
        if not isinstance(pendiente.get("factura_uuid"), str) or not _decimal_2(pendiente.get("iva_pendiente")):
            raise ErrorIvaContabilidad("Auditoría devolvió un pendiente PUE inválido en el Libro de IVA.")
    if "pendiente_pue_iva" in libro and not _decimal_2(libro.get("pendiente_pue_iva")):
        raise ErrorIvaContabilidad("Auditoría devolvió pendiente_pue_iva inválido en el Libro de IVA.")
    if "notas_ppd_aplicadas" in libro:
        notas = libro.get("notas_ppd_aplicadas")
        if not isinstance(notas, list) or any(not isinstance(item, dict) for item in notas):
            raise ErrorIvaContabilidad("Auditoría devolvió notas_ppd_aplicadas inválido en el Libro de IVA.")
        for nota in notas:
            if not isinstance(nota.get("factura_uuid"), str) or not isinstance(nota.get("uuid_relacionado"), str):
                raise ErrorIvaContabilidad("Auditoría devolvió una nota PPD aplicada inválida en el Libro de IVA.")
            if not _decimal_2(nota.get("iva")) or not _decimal_2(nota.get("base")):
                raise ErrorIvaContabilidad("Auditoría devolvió importes inválidos en una nota PPD aplicada.")
    if "reclasificados" in libro:
        reclasificados = libro.get("reclasificados")
        if not isinstance(reclasificados, dict):
            raise ErrorIvaContabilidad("Auditoría devolvió reclasificados inválido en el Libro de IVA.")
        for nombre in ("causado",):
            lista = reclasificados.get(nombre, [])
            if not isinstance(lista, list) or any(not isinstance(item, dict) for item in lista):
                raise ErrorIvaContabilidad(f"Auditoría devolvió reclasificados.{nombre} inválido en el Libro de IVA.")
            for item in lista:
                if not isinstance(item.get("factura_uuid"), str):
                    raise ErrorIvaContabilidad(f"Auditoría devolvió una factura inválida en reclasificados.{nombre}.")
    if "pendiente_causar_iva" in libro and not _decimal_2(libro.get("pendiente_causar_iva")):
        raise ErrorIvaContabilidad("Auditoría devolvió pendiente_causar_iva inválido en el Libro de IVA.")
    if not isinstance(libro.get("cuadre"), dict):
        raise ErrorIvaContabilidad("Auditoría devolvió el cuadre inválido en el Libro de IVA.")
    procedencia = respuesta.get("procedencia") or libro.get("procedencia")
    if not isinstance(procedencia, dict):
        raise ErrorIvaContabilidad("Auditoría no devolvió la procedencia del Libro de IVA.")
    hash_entradas = procedencia.get("hash_entradas")
    if not _hash_valido(hash_entradas):
        raise ErrorIvaContabilidad("Auditoría devolvió una huella de entradas inválida.")
    base_fiscal = procedencia.get("base_fiscal")
    if not isinstance(base_fiscal, str) or not base_fiscal.strip():
        raise ErrorIvaContabilidad("Auditoría no indicó la base fiscal del Libro de IVA.")
    generado_en = _fecha_hora(procedencia.get("generado_en"))
    return libro, {**procedencia, "hash_entradas": hash_entradas, "base_fiscal": base_fiscal.strip()}, generado_en


def obtener_libro(conexion, tenant_id, anio: int, mes: int, *, incluir_contexto: bool = True) -> dict[str, Any]:
    """Devuelve el Libro de IVA de Auditoría para la empresa y periodo."""
    anio, mes = _validar_periodo(anio, mes)
    with conexion(tenant_id) as con:
        empresa = con.execute(
            "SELECT rfc, nombre FROM tenants WHERE id = %s", (str(tenant_id),)
        ).fetchone()
        if not empresa:
            raise ErrorIvaContabilidad("La empresa no existe.")
        url = token = None
        error_remoto = ""
        try:
            url, token = _configuracion_remota(con, tenant_id)
        except ErrorIvaContabilidad as error:
            error_remoto = str(error).strip().rstrip(".")

    if url and token:
        try:
            respuesta = puente.traer_libro_iva(url, token, anio, mes)
            libro, procedencia, generado_en = _validar_remoto(
                respuesta, anio, mes, str(empresa["rfc"])
            )
            guardado = _guardar_copia(
                conexion, tenant_id, anio, mes, libro, procedencia, generado_en
            )
            consultado_en = _ahora()
            if not guardado["guardada"]:
                # Llegó una respuesta con generado_en más viejo que la copia:
                # no se pisa la copia nueva y se sirve esa copia, no al día.
                payload_nuevo = dict(guardado.get("payload") or {})
                procedencia_nueva = dict(payload_nuevo.get("procedencia") or {})
                procedencia_nueva["base_fiscal"] = guardado["base_fiscal"]
                procedencia_nueva["hash_entradas"] = guardado["hash_entradas"]
                payload_nuevo["procedencia"] = _procedencia_servida(
                    procedencia_nueva,
                    generado_en=guardado["generado_en"],
                    recibido_en=guardado["recibido_en"],
                    consultado_en=consultado_en,
                    estado_datos="atrasado",
                    servido_desde="copia_local",
                    hash_comparado=False,
                    aviso=(
                        "Auditoría devolvió una versión anterior a la copia guardada; "
                        "se conserva la copia más reciente y no se marca al día."
                    ),
                )
                if incluir_contexto:
                    payload_nuevo["contexto_contable"] = _contexto_contable(conexion, tenant_id, anio, mes)
                return payload_nuevo
            resultado = dict(libro)
            resultado["procedencia"] = _procedencia_servida(
                procedencia,
                generado_en=guardado["generado_en"],
                recibido_en=guardado["recibido_en"],
                consultado_en=consultado_en,
                estado_datos="al_dia",
                servido_desde="auditoria",
                hash_comparado=True,
                aviso=None,
            )
            if incluir_contexto:
                resultado["contexto_contable"] = _contexto_contable(conexion, tenant_id, anio, mes)
            return resultado
        except Exception as error:  # noqa: BLE001 - nunca 500 por una respuesta remota inválida
            error_remoto = str(error).strip().rstrip(".") or type(error).__name__
            LOGGER.info("No se pudo traer el Libro de IVA de Auditoría: %s", error_remoto)

    # Sin respuesta viva: copia aislada de esta empresa, siempre atrasada.
    with conexion(tenant_id) as con:
        fila = con.execute(
            """
            SELECT payload, hash_entradas, base_fiscal, generado_en, recibido_en
              FROM contabilidad_iva_libro
             WHERE tenant_id = %s AND periodo_anio = %s AND periodo_mes = %s
            """,
            (str(tenant_id), anio, mes),
        ).fetchone()
    if fila is None:
        raise ErrorIvaContabilidad(
            f"No se pudo consultar el Libro de IVA de Auditoría ({error_remoto or 'sin conexión'}) "
            f"y no hay copia local del periodo {mes:02d}/{anio}."
        )
    payload = dict(fila["payload"] or {})
    procedencia_guardada = dict(payload.get("procedencia") or {})
    procedencia_guardada["base_fiscal"] = fila["base_fiscal"]
    procedencia_guardada["hash_entradas"] = fila["hash_entradas"]
    consultado_en = _ahora()
    aviso = "No se pudo consultar Auditoría en esta consulta"
    if error_remoto:
        aviso += f": {error_remoto}"
    aviso += (
        f". Se muestra la copia guardada del {fila['generado_en'].isoformat()}; "
        "no está al día."
    )
    payload["procedencia"] = _procedencia_servida(
        procedencia_guardada,
        generado_en=fila["generado_en"],
        recibido_en=fila["recibido_en"],
        consultado_en=consultado_en,
        estado_datos="atrasado",
        servido_desde="copia_local",
        hash_comparado=False,
        aviso=aviso,
    )
    if incluir_contexto:
        payload["contexto_contable"] = _contexto_contable(conexion, tenant_id, anio, mes)
    return payload
