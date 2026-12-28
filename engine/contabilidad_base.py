"""H7-F1.5 Base contable: configuración por empresa y terceros.

La configuración fija la fecha de arranque (primer día de mes, con motivo) y
la cuenta de tránsito nullable. Los terceros se identifican por RFC
normalizado dentro de una empresa y pueden ser cliente y proveedor a la vez.

No crea pólizas, saldos, IVA ni bancos: eso pertenece a fases posteriores.
"""

from __future__ import annotations

import re
from datetime import date, datetime

import psycopg

from contabilidad import ConflictoContable, ErrorContabilidad, NoEncontrado

_RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
RFC_GENERICOS_SAT = frozenset({"XAXX010101000", "XEXX010101000"})

# Matriz de permisos preparada en H7-F1.5 para las pólizas manuales de H7-F2.
ROLES_CAPTURA_BORRADOR = frozenset({"capturista", "fiscalista", "administrador"})
ROLES_APROBADORES_MANUALES = frozenset({"fiscalista", "administrador"})


def puede_capturar_borrador(rol: str | None) -> bool:
    """Capturista, fiscalista o administrador pueden crear borradores/propuestas."""
    return str(rol or "").strip().lower() in ROLES_CAPTURA_BORRADOR


def puede_aprobar_manual(rol_aprobador: str | None, aprobador_id, capturador_id) -> bool:
    """La aprobación manual exige rol fiscalista/administrador y persona distinta."""
    if str(rol_aprobador or "").strip().lower() not in ROLES_APROBADORES_MANUALES:
        return False
    if aprobador_id is None or capturador_id is None:
        return False
    return str(aprobador_id) != str(capturador_id)


def _texto(valor, maximo: int) -> str:
    return " ".join(str(valor if valor is not None else "").split())[:maximo]


def _normalizar_rfc(valor) -> str:
    rfc = "".join(str(valor or "").split()).upper()
    if not rfc or not _RFC_RE.match(rfc):
        raise ErrorContabilidad("El RFC no tiene un formato válido (12 o 13 caracteres).")
    return rfc


def _normalizar_nombre(valor) -> str:
    nombre = _texto(valor, 201)
    if not nombre or len(nombre) > 200:
        raise ErrorContabilidad("Indica el nombre del tercero (de 1 a 200 caracteres).")
    return nombre


def _normalizar_regimen(valor) -> str | None:
    if valor is None:
        return None
    regimen = _texto(valor, 21)
    if not regimen:
        return None
    if len(regimen) > 20:
        raise ErrorContabilidad("El régimen fiscal debe tener hasta 20 caracteres.")
    return regimen


def _normalizar_tercero(datos: dict, actual: dict | None = None) -> dict:
    base = actual or {}
    rfc = _normalizar_rfc(datos["rfc"] if "rfc" in datos else base.get("rfc_normalizado"))
    nombre = _normalizar_nombre(datos["nombre"] if "nombre" in datos else base.get("nombre"))
    if "regimen_fiscal" in datos:
        regimen = _normalizar_regimen(datos.get("regimen_fiscal"))
    else:
        regimen = base.get("regimen_fiscal")

    def marca(clave: str) -> bool:
        if clave in datos and datos[clave] is not None:
            return bool(datos[clave])
        return bool(base.get(clave, False))

    if "activo" in datos and datos["activo"] is not None:
        activo = bool(datos["activo"])
    else:
        activo = bool(base.get("activo", True))

    return {
        "rfc_normalizado": rfc,
        "nombre": nombre,
        "regimen_fiscal": regimen,
        "es_cliente": marca("es_cliente"),
        "es_proveedor": marca("es_proveedor"),
        "es_otro": marca("es_otro"),
        "es_generico": rfc in RFC_GENERICOS_SAT,
        "activo": activo,
    }


def _tercero_publico(fila: dict) -> dict:
    return {
        "id": str(fila["id"]),
        "rfc": fila["rfc_normalizado"],
        "nombre": fila["nombre"],
        "regimen_fiscal": fila.get("regimen_fiscal"),
        "es_cliente": bool(fila.get("es_cliente")),
        "es_proveedor": bool(fila.get("es_proveedor")),
        "es_otro": bool(fila.get("es_otro")),
        "es_generico": bool(fila.get("es_generico")),
        "activo": bool(fila.get("activo")),
        "creado_en": fila["creado_en"].isoformat(),
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def crear_tercero(con, tenant_id, datos: dict) -> dict:
    normalizado = _normalizar_tercero(datos)
    try:
        fila = con.execute(
            """
            INSERT INTO contabilidad_terceros
                (tenant_id, rfc_normalizado, nombre, regimen_fiscal, es_cliente,
                 es_proveedor, es_otro, es_generico, activo)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                str(tenant_id), normalizado["rfc_normalizado"], normalizado["nombre"],
                normalizado["regimen_fiscal"], normalizado["es_cliente"], normalizado["es_proveedor"],
                normalizado["es_otro"], normalizado["es_generico"], normalizado["activo"],
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable("Ya existe un tercero con ese RFC en la empresa.") from error
    except psycopg.errors.CheckViolation as error:
        raise ErrorContabilidad("El tercero no cumple las reglas de RFC o nombre.") from error
    return _tercero_publico(fila)


def listar_terceros(con, solo_activos: bool = False, pagina: int = 1, limite: int = 100) -> dict:
    if isinstance(pagina, bool) or isinstance(limite, bool) or int(pagina) < 1 or not (1 <= int(limite) <= 500):
        raise ErrorContabilidad("La página debe ser 1 o mayor y el límite estar entre 1 y 500.")
    pagina = int(pagina)
    limite = int(limite)
    donde = " WHERE activo" if solo_activos else ""
    total = int(con.execute(f"SELECT count(*) AS n FROM contabilidad_terceros{donde}").fetchone()["n"])
    paginas = (total + limite - 1) // limite if total else 0
    if paginas and pagina > paginas:
        pagina = paginas
    desde = (pagina - 1) * limite
    filas = con.execute(
        f"SELECT * FROM contabilidad_terceros{donde} ORDER BY nombre, rfc_normalizado LIMIT %s OFFSET %s",
        (limite, desde),
    ).fetchall()
    return {
        "terceros": [_tercero_publico(fila) for fila in filas],
        "total": total,
        "pagina": pagina,
        "limite": limite,
        "paginas": paginas,
        "paginacion": {
            "pagina": pagina,
            "limite": limite,
            "total": total,
            "paginas": paginas,
            "desde": desde + 1 if filas else 0,
            "hasta": desde + len(filas),
        },
    }


def obtener_tercero(con, tercero_id) -> dict:
    try:
        fila = con.execute(
            "SELECT * FROM contabilidad_terceros WHERE id = %s", (str(tercero_id),)
        ).fetchone()
    except psycopg.errors.DataError as error:
        raise NoEncontrado("Tercero no encontrado.") from error
    if not fila:
        raise NoEncontrado("Tercero no encontrado.")
    return _tercero_publico(fila)


def actualizar_tercero(con, tercero_id, cambios: dict) -> dict:
    actual = con.execute(
        "SELECT * FROM contabilidad_terceros WHERE id = %s", (str(tercero_id),)
    ).fetchone() if _uuid_valido(tercero_id) else None
    if not actual:
        raise NoEncontrado("Tercero no encontrado.")
    normalizado = _normalizar_tercero(cambios, actual)
    try:
        fila = con.execute(
            """
            UPDATE contabilidad_terceros
               SET rfc_normalizado = %s, nombre = %s, regimen_fiscal = %s,
                   es_cliente = %s, es_proveedor = %s, es_otro = %s,
                   es_generico = %s, activo = %s, actualizado_en = now()
             WHERE id = %s
            RETURNING *
            """,
            (
                normalizado["rfc_normalizado"], normalizado["nombre"], normalizado["regimen_fiscal"],
                normalizado["es_cliente"], normalizado["es_proveedor"], normalizado["es_otro"],
                normalizado["es_generico"], normalizado["activo"], str(actual["id"]),
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable("Ya existe otro tercero con ese RFC en la empresa.") from error
    except psycopg.errors.CheckViolation as error:
        raise ErrorContabilidad("El tercero no cumple las reglas de RFC o nombre.") from error
    return _tercero_publico(fila)


def _uuid_valido(valor) -> bool:
    import uuid

    try:
        uuid.UUID(str(valor))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Configuración contable por empresa
# ---------------------------------------------------------------------------

def _configuracion_publica(fila: dict) -> dict:
    return {
        "tenant_id": str(fila["tenant_id"]),
        "fecha_arranque": fila["fecha_arranque"].isoformat(),
        "motivo": fila["fecha_arranque_motivo"],
        "cuenta_transito_id": str(fila["cuenta_transito_id"]) if fila.get("cuenta_transito_id") else None,
        "fijada_por": str(fila["fijada_por"]) if fila.get("fijada_por") else None,
        "fijada_en": fila["fijada_en"].isoformat(),
        "actualizado_por": str(fila["actualizado_por"]) if fila.get("actualizado_por") else None,
        "actualizado_en": fila["actualizado_en"].isoformat(),
    }


def _fecha_arranque(valor) -> date:
    if isinstance(valor, datetime):
        fecha = valor.date()
    elif isinstance(valor, date):
        fecha = valor
    elif isinstance(valor, str) and valor.strip():
        try:
            fecha = date.fromisoformat(valor.strip())
        except ValueError as error:
            raise ErrorContabilidad("La fecha de arranque debe tener el formato AAAA-MM-DD.") from error
    else:
        raise ErrorContabilidad("Indica la fecha de arranque (primer día de un mes).")
    if fecha.day != 1:
        raise ErrorContabilidad("La fecha de arranque debe ser el primer día de un mes.")
    if fecha.year < 2000 or fecha.year > 2100:
        raise ErrorContabilidad("La fecha de arranque debe estar entre los años 2000 y 2100.")
    return fecha


def _motivo(valor) -> str:
    motivo = " ".join(str(valor if valor is not None else "").split())
    if not motivo:
        raise ErrorContabilidad("Indica el motivo del cambio de configuración contable.")
    if len(motivo) > 500:
        raise ErrorContabilidad("El motivo de la configuración contable debe tener hasta 500 caracteres.")
    return motivo


def _cuenta_transito(con, tenant_id, valor) -> str | None:
    if valor is None or str(valor).strip() == "":
        return None
    cuenta_id = str(valor).strip()
    try:
        fila = con.execute(
            "SELECT * FROM cuentas_contables WHERE id = %s AND tenant_id = %s",
            (cuenta_id, str(tenant_id)),
        ).fetchone()
    except psycopg.errors.DataError as error:
        raise ErrorContabilidad("La cuenta de tránsito no existe en la empresa.") from error
    if not fila:
        raise ErrorContabilidad("La cuenta de tránsito no existe en la empresa.")
    if not fila["activa"]:
        raise ErrorContabilidad("La cuenta de tránsito debe estar activa.")
    if fila.get("es_agrupacion"):
        raise ErrorContabilidad("La cuenta de tránsito no puede ser de agrupación.")
    return str(fila["id"])


def obtener_configuracion(con, tenant_id) -> dict | None:
    fila = con.execute(
        "SELECT * FROM configuracion_contable WHERE tenant_id = %s", (str(tenant_id),)
    ).fetchone()
    return _configuracion_publica(fila) if fila else None


def hay_apertura_o_poliza(con, tenant_id) -> bool:
    fila = con.execute(
        "SELECT contabilidad_hay_apertura_o_poliza(%s) AS hay", (str(tenant_id),)
    ).fetchone()
    return bool(fila and fila["hay"])


def guardar_configuracion(con, tenant_id, usuario_id, datos: dict) -> dict:
    fecha = _fecha_arranque(datos.get("fecha_arranque"))
    motivo = _motivo(datos.get("motivo"))
    actual = con.execute(
        "SELECT * FROM configuracion_contable WHERE tenant_id = %s FOR UPDATE",
        (str(tenant_id),),
    ).fetchone()
    if "cuenta_transito_id" in datos:
        transito = _cuenta_transito(con, tenant_id, datos.get("cuenta_transito_id"))
    else:
        transito = str(actual["cuenta_transito_id"]) if actual and actual.get("cuenta_transito_id") else None

    try:
        if not actual:
            fila = con.execute(
                """
                INSERT INTO configuracion_contable
                    (tenant_id, fecha_arranque, fecha_arranque_motivo, cuenta_transito_id,
                     fijada_por, fijada_en, actualizado_por, actualizado_en)
                VALUES (%s, %s, %s, %s, %s, now(), %s, now())
                RETURNING *
                """,
                (str(tenant_id), fecha, motivo, transito, str(usuario_id) if usuario_id else None,
                 str(usuario_id) if usuario_id else None),
            ).fetchone()
        else:
            if fecha != actual["fecha_arranque"] and hay_apertura_o_poliza(con, tenant_id):
                raise ConflictoContable(
                    "La fecha de arranque ya no se puede cambiar: existe una apertura o póliza."
                )
            fila = con.execute(
                """
                UPDATE configuracion_contable
                   SET fecha_arranque = %s, fecha_arranque_motivo = %s,
                       cuenta_transito_id = %s, actualizado_por = %s, actualizado_en = now()
                 WHERE tenant_id = %s
                RETURNING *
                """,
                (fecha, motivo, transito, str(usuario_id) if usuario_id else None, str(tenant_id)),
            ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise ConflictoContable("La configuración contable ya existe; vuelve a intentar.") from error
    except psycopg.errors.CheckViolation as error:
        raise ErrorContabilidad(
            getattr(error.diag, "message_primary", None) or "La configuración contable no cumple las reglas."
        ) from error
    except psycopg.errors.ForeignKeyViolation as error:
        raise ErrorContabilidad("La cuenta de tránsito no existe en la empresa.") from error
    return _configuracion_publica(fila)
