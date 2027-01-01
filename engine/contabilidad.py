"""Contabilidad M8 (catálogo, reglas, parámetros y vigilancia de proveedores).

Este módulo guarda y valida el catálogo de cuentas por empresa, las reglas de
clasificación (clave de producto, texto de descripción o RFC de la contraparte,
con prioridad), los parámetros de las alertas (horario, factor atípico e
historial) y la lista interna de proveedores en vigilancia.

La cola de dudas, las respuestas manuales, el estado de resultados y la
exportación viven en ``cola_contable.py``; el cálculo puro en ``resultados.py``
y las alertas fiscales en ``alertas.py``.
"""


from __future__ import annotations

import re
from datetime import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import psycopg

from resultados import a_centavos, fmt_centavos, normalizar_patron

CENTAVO = Decimal("0.01")

CATALOGO_INICIAL = (
    {"codigo": "401-001", "nombre": "Ventas y servicios", "tipo": "ingreso"},
    {"codigo": "402-001", "nombre": "Otros ingresos por servicios", "tipo": "ingreso"},
    {"codigo": "501-001", "nombre": "Costo de ventas y servicios", "tipo": "costo"},
    {"codigo": "601-001", "nombre": "Desarrollo de software", "tipo": "gasto"},
    {"codigo": "602-001", "nombre": "Equipo de cómputo", "tipo": "gasto"},
    {"codigo": "603-001", "nombre": "Consumibles de cómputo", "tipo": "gasto"},
    {"codigo": "604-001", "nombre": "Servicios profesionales", "tipo": "gasto"},
    {"codigo": "605-001", "nombre": "Mensajería y paquetería", "tipo": "gasto"},
    {"codigo": "606-001", "nombre": "Viajes y viáticos", "tipo": "gasto"},
    {"codigo": "607-001", "nombre": "Alimentación", "tipo": "gasto"},
    {"codigo": "608-001", "nombre": "Gasolina y combustible", "tipo": "gasto", "contexto": "vehiculo"},
    {"codigo": "609-001", "nombre": "Gastos no deducibles", "tipo": "gasto", "deducible": False},
)

PARAMETROS_DEFECTO = {
    "hora_inicio": "08:00",
    "hora_fin": "18:00",
    "dias_laborales": [1, 2, 3, 4, 5],
    "factor_atipico": "3.00",
    "meses_historial": 6,
    "minimo_facturas_historial": 3,
}

_CODIGO_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,19}$")
_RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
_HORA_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")

_SQL_REGLA = """
    SELECT r.*, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
           c.tipo AS cuenta_tipo, c.activa AS cuenta_activa
      FROM reglas_contables r
      JOIN cuentas_contables c ON c.id = r.cuenta_id
"""


class ErrorContabilidad(Exception):
    """Error de validación o de negocio de contabilidad."""


class AlmacenSinRespuesta(ErrorContabilidad):
    """El almacén de archivos originales no responde; se puede reintentar."""


class NoEncontrado(ErrorContabilidad):
    """El recurso no existe en la empresa de la sesión."""


class ConflictoContable(ErrorContabilidad):
    """El estado actual impide la operación (duplicado, pregunta ya cerrada...)."""


# ---------------------------------------------------------------------------
# Ayudas generales
# ---------------------------------------------------------------------------

def _limpiar(texto, maximo: int | None = None) -> str:
    limpio = " ".join(str(texto if texto is not None else "").split())
    return limpio[:maximo] if maximo else limpio


def _recortar(texto: str, maximo: int) -> str:
    return texto if len(texto) <= maximo else texto[: maximo - 1].rstrip() + "…"


def _buscar_por_id(con, tabla: str, fila_id, mensaje: str) -> dict:
    try:
        fila = con.execute(f"SELECT * FROM {tabla} WHERE id = %s", (str(fila_id),)).fetchone()
    except psycopg.errors.DataError as error:
        raise NoEncontrado(mensaje) from error
    if not fila:
        raise NoEncontrado(mensaje)
    return fila


# ---------------------------------------------------------------------------
# Catálogo de cuentas
# ---------------------------------------------------------------------------

def _cuenta_publica(fila: dict) -> dict:
    presupuesto = fila.get("presupuesto_mensual")
    padre = fila.get("padre_id")
    return {
        "id": str(fila["id"]),
        "codigo": fila["codigo"],
        "nombre": fila["nombre"],
        "tipo": fila["tipo"],
        "naturaleza": fila.get("naturaleza"),
        "deducible": bool(fila["deducible"]),
        "contexto": fila.get("contexto"),
        "presupuesto_mensual": fmt_centavos(a_centavos(presupuesto)) if presupuesto is not None else None,
        "padre_id": str(padre) if padre else None,
        "nivel": int(fila.get("nivel") or 1),
        "codigo_agrupador_sat": fila.get("codigo_agrupador_sat"),
        "es_agrupacion": bool(fila.get("es_agrupacion", False)),
        "activa": bool(fila["activa"]),
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


TIPOS_CUENTA = ("ingreso", "costo", "gasto", "activo", "pasivo", "capital")
NATURALEZAS_CUENTA = ("deudora", "acreedora")


def _naturaleza_por_tipo(tipo: str) -> str:
    return "acreedora" if tipo in ("ingreso", "pasivo", "capital") else "deudora"


def _normalizar_cuenta(datos: dict, con=None, cuenta_actual: dict | None = None) -> dict:
    codigo = str(datos.get("codigo") or "").strip().upper()
    if not _CODIGO_RE.match(codigo):
        raise ErrorContabilidad(
            "El código de cuenta debe tener de 1 a 20 caracteres (letras, números, punto, guion o guion bajo) "
            "y empezar con letra o número."
        )
    nombre = _limpiar(datos.get("nombre"), 120)
    if len(nombre) < 2:
        raise ErrorContabilidad("Indica el nombre de la cuenta (de 2 a 120 caracteres).")
    tipo = str(datos.get("tipo") or "").strip().lower()
    if tipo not in TIPOS_CUENTA:
        raise ErrorContabilidad(
            "El tipo de cuenta debe ser ingreso, costo, gasto, activo, pasivo o capital."
        )

    naturaleza = str(datos.get("naturaleza") or "").strip().lower()
    if not naturaleza:
        naturaleza = _naturaleza_por_tipo(tipo)
    if naturaleza not in NATURALEZAS_CUENTA:
        raise ErrorContabilidad("La naturaleza de la cuenta debe ser deudora o acreedora.")

    deducible = bool(datos.get("deducible", True))
    if tipo == "ingreso" and not deducible:
        raise ErrorContabilidad("Las cuentas de ingreso no llevan marca de deducible; solo aplica a costos y gastos.")
    if tipo not in ("costo", "gasto"):
        if not deducible:
            raise ErrorContabilidad("La marca deducible solo aplica a cuentas de costo o gasto.")
        deducible = True

    contexto = datos.get("contexto")
    if contexto is not None:
        contexto = str(contexto).strip().lower() or None
    if contexto is not None and contexto != "vehiculo":
        raise ErrorContabilidad("El contexto de la cuenta solo puede ser 'vehiculo' (o quedar vacío).")
    if contexto is not None and tipo not in ("costo", "gasto"):
        raise ErrorContabilidad("El contexto de vehículo solo aplica a cuentas de costo o gasto.")

    presupuesto = datos.get("presupuesto_mensual")
    presupuesto_dec: Decimal | None = None
    if presupuesto is not None and not (isinstance(presupuesto, str) and not presupuesto.strip()):
        if isinstance(presupuesto, bool):
            raise ErrorContabilidad("El presupuesto mensual debe ser un importe válido.")
        try:
            presupuesto_dec = Decimal(str(presupuesto).strip())
        except (InvalidOperation, ValueError) as error:
            raise ErrorContabilidad("El presupuesto mensual debe ser un importe válido.") from error
        if not presupuesto_dec.is_finite() or presupuesto_dec < 0:
            raise ErrorContabilidad("El presupuesto mensual no puede ser negativo.")
        if presupuesto_dec > Decimal("9999999999999999.99"):
            raise ErrorContabilidad("El presupuesto mensual es demasiado grande.")
        presupuesto_dec = presupuesto_dec.quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if tipo not in ("costo", "gasto"):
        if presupuesto_dec is not None and presupuesto_dec > 0:
            raise ErrorContabilidad("El presupuesto mensual solo aplica a cuentas de costo o gasto.")
        presupuesto_dec = None

    padre_id = datos.get("padre_id")
    padre_id = str(padre_id).strip() if padre_id not in (None, "") else None
    nivel = 1
    if padre_id:
        if cuenta_actual is not None and padre_id == str(cuenta_actual["id"]):
            raise ErrorContabilidad("Una cuenta no puede ser su propia cuenta padre.")
        if con is None:
            raise ErrorContabilidad("La cuenta padre debe existir en la empresa.")
        try:
            padre = con.execute(
                "SELECT * FROM cuentas_contables WHERE id = %s AND tenant_id = %s",
                (padre_id, str(datos.get("tenant_id") or "")),
            ).fetchone() if datos.get("tenant_id") else con.execute(
                "SELECT * FROM cuentas_contables WHERE id = %s", (padre_id,)
            ).fetchone()
        except psycopg.errors.DataError as error:
            raise ErrorContabilidad("La cuenta padre no existe en la empresa.") from error
        if not padre:
            raise ErrorContabilidad("La cuenta padre no existe en la empresa.")
        if cuenta_actual is not None and str(padre["id"]) == str(cuenta_actual["id"]):
            raise ErrorContabilidad("Una cuenta no puede ser su propia cuenta padre.")
        nivel = int(padre.get("nivel") or 1) + 1
        if nivel > 32:
            raise ErrorContabilidad("La jerarquía de cuentas supera el nivel máximo (32).")

    codigo_agrupador = datos.get("codigo_agrupador_sat")
    codigo_agrupador = str(codigo_agrupador).strip() if codigo_agrupador is not None else None
    if codigo_agrupador == "":
        codigo_agrupador = None
    if codigo_agrupador is not None:
        if len(codigo_agrupador) > 20 or any(ch.isspace() for ch in codigo_agrupador):
            raise ErrorContabilidad("El código agrupador del SAT debe tener de 1 a 20 caracteres sin espacios.")

    return {
        "codigo": codigo,
        "nombre": nombre,
        "tipo": tipo,
        "naturaleza": naturaleza,
        "deducible": deducible,
        "contexto": contexto,
        "presupuesto_mensual": presupuesto_dec,
        "padre_id": padre_id,
        "nivel": nivel,
        "codigo_agrupador_sat": codigo_agrupador,
        "es_agrupacion": bool(datos.get("es_agrupacion", False)),
        "activa": bool(datos.get("activa", True)),
    }


def crear_cuenta(con, tenant_id, datos: dict) -> dict:
    # El candado por empresa se toma antes de leer o bloquear filas: el
    # trigger de jerarquía también lo usa y así no hay abrazo mortal entre
    # una edición y el alta simultánea de una subcuenta.
    con.execute("SELECT pg_advisory_xact_lock(742028, hashtext(%s::text))", (str(tenant_id),))
    normalizado = _normalizar_cuenta({**datos, "tenant_id": str(tenant_id)}, con=con)
    try:
        fila = con.execute(
            """
            INSERT INTO cuentas_contables
                (tenant_id, codigo, nombre, tipo, naturaleza, deducible, contexto,
                 presupuesto_mensual, padre_id, nivel, codigo_agrupador_sat,
                 es_agrupacion, activa)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                str(tenant_id), normalizado["codigo"], normalizado["nombre"], normalizado["tipo"],
                normalizado["naturaleza"], normalizado["deducible"], normalizado["contexto"],
                normalizado["presupuesto_mensual"], normalizado["padre_id"], normalizado["nivel"],
                normalizado["codigo_agrupador_sat"], normalizado["es_agrupacion"], normalizado["activa"],
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable(f"Ya existe una cuenta con el código {normalizado['codigo']}.") from error
    except psycopg.errors.CheckViolation as error:
        raise ErrorContabilidad(getattr(error.diag, "message_primary", None) or "La cuenta no cumple las reglas del catálogo.") from error
    except psycopg.errors.ForeignKeyViolation as error:
        raise ErrorContabilidad("La cuenta padre no existe en la empresa.") from error
    return _cuenta_publica(fila)


def listar_cuentas(con) -> list[dict]:
    return [_cuenta_publica(fila) for fila in con.execute("SELECT * FROM cuentas_contables ORDER BY codigo").fetchall()]


def obtener_cuenta(con, cuenta_id) -> dict:
    return _buscar_por_id(con, "cuentas_contables", cuenta_id, "Cuenta contable no encontrada.")


def actualizar_cuenta(con, cuenta_id, cambios: dict) -> dict:
    actual = obtener_cuenta(con, cuenta_id)
    con.execute("SELECT pg_advisory_xact_lock(742028, hashtext(%s::text))", (str(actual["tenant_id"]),))
    actual = obtener_cuenta(con, cuenta_id)
    cambios = dict(cambios)
    # Un null explícito en una marca booleana no debe desactivar ni borrar
    # marcas en silencio; se trata como campo no enviado.
    for clave in ("es_agrupacion", "activa", "deducible"):
        if clave in cambios and cambios[clave] is None:
            cambios.pop(clave)
    fusion = {
        "codigo": actual["codigo"], "nombre": actual["nombre"], "tipo": actual["tipo"],
        "naturaleza": actual.get("naturaleza"), "deducible": actual["deducible"],
        "contexto": actual["contexto"], "presupuesto_mensual": actual["presupuesto_mensual"],
        "padre_id": actual.get("padre_id"), "codigo_agrupador_sat": actual.get("codigo_agrupador_sat"),
        "es_agrupacion": bool(actual.get("es_agrupacion", False)), "activa": actual["activa"],
    }
    fusion.update({clave: valor for clave, valor in cambios.items() if clave in fusion})
    if "tipo" in cambios and "naturaleza" not in cambios and cambios.get("tipo") != actual["tipo"]:
        fusion["naturaleza"] = _naturaleza_por_tipo(str(cambios.get("tipo") or "").strip().lower())
    normalizado = _normalizar_cuenta(
        {**fusion, "tenant_id": str(actual["tenant_id"])}, con=con, cuenta_actual=actual
    )
    cambio_estructural = (
        normalizado["tipo"] != actual["tipo"]
        or normalizado["naturaleza"] != actual.get("naturaleza")
        or normalizado["padre_id"] != (str(actual["padre_id"]) if actual.get("padre_id") else None)
        or normalizado["es_agrupacion"] != bool(actual.get("es_agrupacion", False))
    )
    es_transito = con.execute(
        "SELECT 1 FROM configuracion_contable WHERE tenant_id = %s AND cuenta_transito_id = %s LIMIT 1",
        (str(actual["tenant_id"]), str(actual["id"])),
    ).fetchone()
    if es_transito and (
        normalizado["tipo"] != actual["tipo"]
        or normalizado["naturaleza"] != actual.get("naturaleza")
        or normalizado["es_agrupacion"] != bool(actual.get("es_agrupacion", False))
        or (bool(actual["activa"]) and not normalizado["activa"])
    ):
        raise ConflictoContable(
            "La cuenta es la cuenta de tránsito configurada; no se puede desactivar, agrupar ni cambiar de tipo o "
            "naturaleza. Cambia primero la configuración contable o usa otra cuenta."
        )
    if cambio_estructural:
        usada = con.execute(
            """
            SELECT 1 FROM reglas_contables WHERE cuenta_id = %s
            UNION ALL
            SELECT 1 FROM clasificaciones_manuales WHERE cuenta_id = %s
            LIMIT 1
            """,
            (str(actual["id"]), str(actual["id"])),
        ).fetchone()
        if usada:
            raise ConflictoContable(
                "La cuenta ya tiene reglas o clasificaciones manuales; no se puede cambiar su tipo, "
                "naturaleza, padre ni marca de agrupación. Crea otra cuenta para el nuevo uso y desactiva esta."
            )
        if normalizado["padre_id"] != (str(actual["padre_id"]) if actual.get("padre_id") else None):
            hijos = con.execute(
                "SELECT 1 FROM cuentas_contables WHERE tenant_id = %s AND padre_id = %s LIMIT 1",
                (str(actual["tenant_id"]), str(actual["id"])),
            ).fetchone()
            if hijos:
                raise ConflictoContable("La cuenta tiene subcuentas; no se puede cambiar de padre.")
    try:
        fila = con.execute(
            """
            UPDATE cuentas_contables
               SET codigo = %s, nombre = %s, tipo = %s, naturaleza = %s, deducible = %s,
                   contexto = %s, presupuesto_mensual = %s, padre_id = %s, nivel = %s,
                   codigo_agrupador_sat = %s, es_agrupacion = %s, activa = %s,
                   actualizado_en = now()
             WHERE id = %s
            RETURNING *
            """,
            (
                normalizado["codigo"], normalizado["nombre"], normalizado["tipo"],
                normalizado["naturaleza"], normalizado["deducible"], normalizado["contexto"],
                normalizado["presupuesto_mensual"], normalizado["padre_id"], normalizado["nivel"],
                normalizado["codigo_agrupador_sat"], normalizado["es_agrupacion"], normalizado["activa"],
                str(actual["id"]),
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable(f"Ya existe otra cuenta con el código {normalizado['codigo']}.") from error
    except psycopg.errors.CheckViolation as error:
        mensaje = getattr(error.diag, "message_primary", None) or "La cuenta no cumple las reglas del catálogo."
        if any(fragmento in mensaje.lower() for fragmento in ("ciclo", "subcuenta", "cambiar de padre", "cuenta de tránsito")):
            raise ConflictoContable(mensaje) from error
        raise ErrorContabilidad(mensaje) from error
    except psycopg.errors.ForeignKeyViolation as error:
        raise ErrorContabilidad("La cuenta padre no existe en la empresa.") from error
    return _cuenta_publica(fila)


def crear_catalogo_inicial(con, tenant_id) -> dict:
    """Carga las cuentas sugeridas que falten; es idempotente por código."""
    existentes = {fila["codigo"] for fila in con.execute("SELECT codigo FROM cuentas_contables").fetchall()}
    creadas: list[dict] = []
    for sugerida in CATALOGO_INICIAL:
        if sugerida["codigo"] in existentes:
            continue
        fila = con.execute(
            """
            INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo, deducible, contexto)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                str(tenant_id), sugerida["codigo"], sugerida["nombre"], sugerida["tipo"],
                sugerida.get("deducible", True), sugerida.get("contexto"),
            ),
        ).fetchone()
        creadas.append(_cuenta_publica(fila))
    return {
        "creadas": creadas,
        "existentes": len(CATALOGO_INICIAL) - len(creadas),
        "cuentas": listar_cuentas(con),
    }


# ---------------------------------------------------------------------------
# Reglas contables
# ---------------------------------------------------------------------------

def _regla_publica(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "ambito": fila["ambito"],
        "tipo": fila["tipo"],
        "patron": fila["patron"],
        "prioridad": int(fila["prioridad"]),
        "cuenta_id": str(fila["cuenta_id"]),
        "cuenta_codigo": fila.get("cuenta_codigo"),
        "cuenta_nombre": fila.get("cuenta_nombre"),
        "cuenta_tipo": fila.get("cuenta_tipo"),
        "cuenta_activa": bool(fila["cuenta_activa"]) if fila.get("cuenta_activa") is not None else None,
        "activa": bool(fila["activa"]),
        "nota": fila.get("nota") or "",
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def _normalizar_regla(con, datos: dict, regla_id=None) -> dict:
    ambito = str(datos.get("ambito") or "").strip().lower()
    if ambito not in ("emitida", "recibida"):
        raise ErrorContabilidad("El ámbito de la regla debe ser emitida (ingresos) o recibida (costos y gastos).")
    tipo = str(datos.get("tipo") or "").strip().lower()
    if tipo not in ("clave_prod_serv", "descripcion", "rfc_contraparte"):
        raise ErrorContabilidad("El tipo de regla debe ser clave_prod_serv, descripcion o rfc_contraparte.")
    patron_visible = _limpiar(datos.get("patron"), 120)
    if not patron_visible:
        raise ErrorContabilidad("Indica el patrón de la regla (clave de producto, texto de descripción o RFC).")
    patron_normalizado = normalizar_patron(patron_visible)
    if not patron_normalizado:
        raise ErrorContabilidad("El patrón no tiene letras ni números que se puedan comparar.")
    if tipo == "rfc_contraparte":
        patron_visible = patron_visible.upper()

    prioridad = datos.get("prioridad", 100)
    if isinstance(prioridad, bool):
        raise ErrorContabilidad("La prioridad debe ser un número entero entre 0 y 1000.")
    try:
        prioridad_int = int(prioridad)
    except (TypeError, ValueError) as error:
        raise ErrorContabilidad("La prioridad debe ser un número entero entre 0 y 1000.") from error
    if isinstance(prioridad, (float, Decimal, str)) and Decimal(str(prioridad)) != Decimal(prioridad_int):
        raise ErrorContabilidad("La prioridad debe ser un número entero entre 0 y 1000.")
    if not (0 <= prioridad_int <= 1000):
        raise ErrorContabilidad("La prioridad debe estar entre 0 y 1000.")

    cuenta_id = str(datos.get("cuenta_id") or "").strip()
    if not cuenta_id:
        raise ErrorContabilidad("Indica la cuenta contable de la regla.")
    try:
        cuenta = con.execute("SELECT * FROM cuentas_contables WHERE id = %s", (cuenta_id,)).fetchone()
    except psycopg.errors.DataError:
        cuenta = None
    if not cuenta:
        raise NoEncontrado("Cuenta contable no encontrada.")
    if not cuenta["activa"]:
        raise ErrorContabilidad(f"La cuenta {cuenta['codigo']} está inactiva; elige una cuenta activa.")
    if cuenta.get("es_agrupacion"):
        raise ErrorContabilidad(f"La cuenta {cuenta['codigo']} es de agrupación y no recibe asientos ni clasificaciones.")
    if ambito == "emitida" and cuenta["tipo"] != "ingreso":
        raise ErrorContabilidad("Una regla de facturas emitidas (ingresos) debe apuntar a una cuenta de tipo ingreso.")
    if ambito == "recibida" and cuenta["tipo"] not in ("costo", "gasto"):
        raise ErrorContabilidad("Una regla de facturas recibidas debe apuntar a una cuenta de tipo costo o gasto.")

    consulta = (
        "SELECT r.id, c.codigo FROM reglas_contables r JOIN cuentas_contables c ON c.id = r.cuenta_id "
        "WHERE r.ambito = %s AND r.tipo = %s AND r.patron_normalizado = %s"
    )
    parametros: list = [ambito, tipo, patron_normalizado]
    if regla_id is not None:
        consulta += " AND r.id <> %s"
        parametros.append(str(regla_id))
    duplicada = con.execute(consulta + " LIMIT 1", tuple(parametros)).fetchone()
    if duplicada:
        raise ConflictoContable(
            f"Ya existe una regla con ese tipo y patrón en el ámbito {ambito} (cuenta {duplicada['codigo']}). "
            "Edita o desactiva esa regla en lugar de duplicarla; para distinguir reglas usa prioridades distintas."
        )

    return {
        "ambito": ambito,
        "tipo": tipo,
        "patron": patron_visible,
        "patron_normalizado": patron_normalizado,
        "cuenta_id": str(cuenta["id"]),
        "prioridad": prioridad_int,
        "activa": bool(datos.get("activa", True)),
        "nota": _limpiar(datos.get("nota"), 300),
    }


def crear_regla(con, tenant_id, usuario_id, datos: dict) -> dict:
    normalizada = _normalizar_regla(con, datos)
    try:
        fila = con.execute(
            """
            INSERT INTO reglas_contables
                (tenant_id, ambito, tipo, patron, patron_normalizado, cuenta_id, prioridad, activa, nota, creada_por)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                str(tenant_id), normalizada["ambito"], normalizada["tipo"], normalizada["patron"],
                normalizada["patron_normalizado"], normalizada["cuenta_id"], normalizada["prioridad"],
                normalizada["activa"], normalizada["nota"], str(usuario_id) if usuario_id else None,
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable("Ya existe una regla con ese tipo y patrón para la empresa.") from error
    except psycopg.errors.CheckViolation as error:
        raise ConflictoContable(getattr(error.diag, "message_primary", None) or "La regla no cumple las reglas contables.") from error
    return _regla_publica(_regla_por_id(con, fila["id"]))


def _regla_por_id(con, regla_id) -> dict:
    try:
        fila = con.execute(_SQL_REGLA + " WHERE r.id = %s", (str(regla_id),)).fetchone()
    except psycopg.errors.DataError as error:
        raise NoEncontrado("Regla contable no encontrada.") from error
    if not fila:
        raise NoEncontrado("Regla contable no encontrada.")
    return fila


def listar_reglas(con, ambito: str | None = None, cuenta_id: str | None = None) -> list[dict]:
    condiciones: list[str] = []
    parametros: list = []
    if ambito:
        condiciones.append("r.ambito = %s")
        parametros.append(ambito)
    if cuenta_id:
        condiciones.append("r.cuenta_id = %s")
        parametros.append(str(cuenta_id))
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    filas = con.execute(
        _SQL_REGLA + where + " ORDER BY r.ambito, r.prioridad DESC, r.tipo, r.patron, r.creado_en, r.id",
        tuple(parametros),
    ).fetchall()
    return [_regla_publica(fila) for fila in filas]


def actualizar_regla(con, regla_id, cambios: dict) -> dict:
    actual = _regla_por_id(con, regla_id)
    cambios = dict(cambios)
    if "activa" in cambios and cambios["activa"] is None:
        cambios.pop("activa")
    fusion = {
        "ambito": actual["ambito"], "tipo": actual["tipo"], "patron": actual["patron"],
        "cuenta_id": str(actual["cuenta_id"]), "prioridad": int(actual["prioridad"]),
        "activa": bool(actual["activa"]), "nota": actual.get("nota") or "",
    }
    fusion.update({clave: valor for clave, valor in cambios.items() if clave in fusion})
    normalizada = _normalizar_regla(con, fusion, regla_id=str(actual["id"]))
    try:
        con.execute(
            """
            UPDATE reglas_contables
               SET ambito = %s, tipo = %s, patron = %s, patron_normalizado = %s, cuenta_id = %s,
                   prioridad = %s, activa = %s, nota = %s, actualizado_en = now()
             WHERE id = %s
            """,
            (
                normalizada["ambito"], normalizada["tipo"], normalizada["patron"],
                normalizada["patron_normalizado"], normalizada["cuenta_id"], normalizada["prioridad"],
                normalizada["activa"], normalizada["nota"], str(actual["id"]),
            ),
        )
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable("Ya existe otra regla con ese tipo y patrón para la empresa.") from error
    except psycopg.errors.CheckViolation as error:
        raise ConflictoContable(getattr(error.diag, "message_primary", None) or "La regla no cumple las reglas contables.") from error
    return _regla_publica(_regla_por_id(con, actual["id"]))


def eliminar_regla(con, regla_id) -> dict:
    actual = _regla_por_id(con, regla_id)
    con.execute("DELETE FROM reglas_contables WHERE id = %s", (str(actual["id"]),))
    return _regla_publica(actual)


# ---------------------------------------------------------------------------
# Parámetros de alertas
# ---------------------------------------------------------------------------

def _hora_a_texto(valor: time) -> str:
    return valor.strftime("%H:%M")


def _parametros_publicos(fila: dict | None) -> dict:
    if fila is None:
        return {**PARAMETROS_DEFECTO, "dias_laborales": list(PARAMETROS_DEFECTO["dias_laborales"]), "origen": "defecto", "actualizado_en": None}
    return {
        "hora_inicio": _hora_a_texto(fila["hora_inicio"]),
        "hora_fin": _hora_a_texto(fila["hora_fin"]),
        "dias_laborales": sorted(int(dia) for dia in fila["dias_laborales"]),
        "factor_atipico": format(Decimal(fila["factor_atipico"]), "f"),
        "meses_historial": int(fila["meses_historial"]),
        "minimo_facturas_historial": int(fila["minimo_facturas_historial"]),
        "origen": "guardado",
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def obtener_parametros(con, tenant_id) -> dict:
    fila = con.execute("SELECT * FROM parametros_contables WHERE tenant_id = %s", (str(tenant_id),)).fetchone()
    return _parametros_publicos(fila)


def _validar_hora(valor, campo: str) -> time:
    if isinstance(valor, time):
        return valor.replace(second=0, microsecond=0)
    texto = str(valor or "").strip()
    coincidencia = _HORA_RE.match(texto)
    if not coincidencia:
        raise ErrorContabilidad(f"{campo} debe tener formato HH:MM de 24 horas (por ejemplo 08:00).")
    return time(int(coincidencia.group(1)), int(coincidencia.group(2)))


def _entero_en_rango(valor, campo: str, minimo: int, maximo: int) -> int:
    if isinstance(valor, bool) or (isinstance(valor, float) and not valor.is_integer()):
        raise ErrorContabilidad(f"{campo} debe ser un número entero entre {minimo} y {maximo}.")
    if isinstance(valor, Decimal) and valor != valor.to_integral_value():
        raise ErrorContabilidad(f"{campo} debe ser un número entero entre {minimo} y {maximo}.")
    try:
        numero = int(valor)
    except (TypeError, ValueError) as error:
        raise ErrorContabilidad(f"{campo} debe ser un número entero entre {minimo} y {maximo}.") from error
    if str(valor).strip() not in (str(numero), f"{numero}.0"):
        raise ErrorContabilidad(f"{campo} debe ser un número entero entre {minimo} y {maximo}.")
    if not (minimo <= numero <= maximo):
        raise ErrorContabilidad(f"{campo} debe estar entre {minimo} y {maximo}.")
    return numero


def guardar_parametros(con, tenant_id, usuario_id, cambios: dict) -> dict:
    actual = obtener_parametros(con, tenant_id)
    fusion = {clave: actual[clave] for clave in PARAMETROS_DEFECTO}
    fusion.update({clave: valor for clave, valor in cambios.items() if clave in PARAMETROS_DEFECTO})

    hora_inicio = _validar_hora(fusion["hora_inicio"], "La hora de inicio")
    hora_fin = _validar_hora(fusion["hora_fin"], "La hora de fin")
    if hora_inicio >= hora_fin:
        raise ErrorContabilidad("La hora de inicio debe ser menor que la hora de fin.")

    dias = fusion["dias_laborales"]
    if not isinstance(dias, (list, tuple)) or not dias:
        raise ErrorContabilidad("Los días laborales deben ser una lista no vacía con días de 1 (lunes) a 7 (domingo).")
    dias_limpios: list[int] = []
    for dia in dias:
        dias_limpios.append(_entero_en_rango(dia, "Cada día laboral", 1, 7))
    dias_limpios = sorted(set(dias_limpios))

    factor = fusion["factor_atipico"]
    if isinstance(factor, bool):
        raise ErrorContabilidad("El factor atípico debe ser un número entre 1 y 100.")
    try:
        factor_dec = Decimal(str(factor).strip())
    except (InvalidOperation, ValueError) as error:
        raise ErrorContabilidad("El factor atípico debe ser un número entre 1 y 100.") from error
    if not factor_dec.is_finite() or factor_dec < 1 or factor_dec > 100:
        raise ErrorContabilidad("El factor atípico debe ser un número entre 1 y 100.")
    factor_dec = factor_dec.quantize(CENTAVO, rounding=ROUND_HALF_UP)

    meses = _entero_en_rango(fusion["meses_historial"], "Los meses de historial", 1, 24)
    minimo = _entero_en_rango(fusion["minimo_facturas_historial"], "El mínimo de facturas de historial", 1, 100)

    fila = con.execute(
        """
        INSERT INTO parametros_contables
            (tenant_id, hora_inicio, hora_fin, dias_laborales, factor_atipico, meses_historial,
             minimo_facturas_historial, actualizado_por)
        VALUES (%s, %s, %s, %s::smallint[], %s, %s, %s, %s)
        ON CONFLICT (tenant_id) DO UPDATE
           SET hora_inicio = EXCLUDED.hora_inicio, hora_fin = EXCLUDED.hora_fin,
               dias_laborales = EXCLUDED.dias_laborales, factor_atipico = EXCLUDED.factor_atipico,
               meses_historial = EXCLUDED.meses_historial,
               minimo_facturas_historial = EXCLUDED.minimo_facturas_historial,
               actualizado_por = EXCLUDED.actualizado_por, actualizado_en = now()
        RETURNING *
        """,
        (
            str(tenant_id), hora_inicio, hora_fin, dias_limpios, factor_dec, meses, minimo,
            str(usuario_id) if usuario_id else None,
        ),
    ).fetchone()
    return _parametros_publicos(fila)


# ---------------------------------------------------------------------------
# Proveedores en lista de vigilancia
# ---------------------------------------------------------------------------

def _vigilancia_publica(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "rfc": fila["rfc"],
        "motivo": fila["motivo"],
        "fuente": fila.get("fuente") or "",
        "agregado_en": fila["agregado_en"].isoformat(),
    }


def listar_vigilancia(con) -> list[dict]:
    return [_vigilancia_publica(fila) for fila in con.execute("SELECT * FROM proveedores_vigilancia ORDER BY rfc").fetchall()]


def agregar_vigilancia(con, tenant_id, usuario_id, datos: dict) -> dict:
    rfc = _limpiar(datos.get("rfc"), 13).upper()
    if not _RFC_RE.match(rfc):
        raise ErrorContabilidad("El RFC no tiene una estructura válida (12 o 13 caracteres, por ejemplo PAP990101AB1).")
    motivo = _limpiar(datos.get("motivo"), 300)
    if len(motivo) < 3:
        raise ErrorContabilidad("Indica el motivo por el que el proveedor está en la lista de vigilancia (mínimo 3 caracteres).")
    fuente = _limpiar(datos.get("fuente"), 200)
    try:
        fila = con.execute(
            """
            INSERT INTO proveedores_vigilancia (tenant_id, rfc, motivo, fuente, agregado_por)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING *
            """,
            (str(tenant_id), rfc, motivo, fuente, str(usuario_id) if usuario_id else None),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable(f"El RFC {rfc} ya está en la lista de vigilancia.") from error
    return _vigilancia_publica(fila)


def quitar_vigilancia(con, rfc) -> dict:
    normalizado = _limpiar(rfc, 13).upper()
    fila = con.execute("DELETE FROM proveedores_vigilancia WHERE rfc = %s RETURNING *", (normalizado,)).fetchone()
    if not fila:
        raise NoEncontrado("El RFC no está en la lista de vigilancia.")
    return _vigilancia_publica(fila)
