"""Reconciliación de conceptos al reimportar un CFDI.

La identidad de un concepto para la clasificación manual es su ``id`` en la
base (``clasificaciones_manuales.item_clave`` y
``preguntas_contables.item_clave`` guardan ese id como texto). Por eso no se
puede borrar todo y volver a insertar: una recarga del mismo XML debe conservar
los ids y las respuestas manuales.

La regla es una sola para la ingesta local (``ingesta.py``) y para el puente
(``puente.py``):

- Se empareja por **contenido completo** del concepto (clave, unidad, objeto de
  impuesto, descripción, cantidad, valor unitario, descuento, importe y los
  impuestos resumidos que ya guardaba la tabla: tasa de IVA, exento y tasa de
  IEPS), no por posición. El desglose declarado nuevo (``concepto_impuestos``)
  no cambia la identidad del concepto, para que las bases anteriores a la 043
  conserven sus ids al recargar el XML; sus renglones se sincronizan aparte.
  Para comparar la descripción se ignoran espacios al inicio, al final y
  repetidos; el texto guardado no se cambia. Los renglones idénticos se
  emparejan en su orden estable para que dos conceptos iguales con
  clasificaciones distintas conserven la suya.
- Solo los conceptos idénticos conservan su id. Los que cambiaron (o no se
  pueden distinguir) se insertan como conceptos nuevos y los anteriores se
  eliminan; nunca se reutiliza el id de un concepto anterior para asignarle en
  silencio la clasificación de otro.
- Al eliminar un concepto existente se elimina su clasificación manual y se
  cierra su pregunta de clasificación (abierta o respondida) con motivo
  explícito. Los conceptos nuevos vuelven a la cola de dudas al preparar el
  periodo, como cualquier renglón sin clasificación manual.
- No se tocan clasificaciones que ya estaban sueltas antes de esta operación
  (para eso está la consulta de lectura
  ``db/consultas/respuestas_manuales_sueltas.sql``).

La función no abre transacciones: la usa el llamador dentro de la suya para
que un error a media carga no deje nada a medias.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

CAMPOS_TEXTO = ("clave_prod_serv", "clave_unidad", "objeto_imp", "descripcion")
CAMPOS_DECIMAL = ("cantidad", "valor_unitario", "descuento", "tasa_iva", "tasa_ieps", "importe")
CAMPOS_BOOLEANOS = ("iva_exento",)
CAMPOS_CONTENIDO = CAMPOS_TEXTO + CAMPOS_DECIMAL + CAMPOS_BOOLEANOS


def _leer(valor: Any, campo: str, por_omision: Any = None) -> Any:
    if isinstance(valor, Mapping):
        return valor.get(campo, por_omision)
    return getattr(valor, campo, por_omision)


def _decimal(valor: Any, campo: str) -> Decimal:
    try:
        return Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"El concepto trae un valor inválido en {campo}.") from error


def _clave_decimal(valor: Decimal) -> str:
    if valor == 0:
        return "0"
    return format(valor.normalize(), "f")


def _descripcion_comparable(valor: Any) -> str:
    """Normaliza solo para comparar: sin extremos ni espacios repetidos."""
    return " ".join(str(valor or "").split())


def _decimal_opcional(valor: Any, campo: str) -> Decimal | None:
    if valor is None:
        return None
    if isinstance(valor, str) and not valor.strip():
        return None
    return _decimal(valor, campo)


def normalizar_impuesto(valor: Any) -> dict[str, Any]:
    """Normaliza un traslado o retención declarado por concepto."""
    if isinstance(valor, Mapping):
        leer = valor.get
    else:
        def leer(campo, por_omision=None):
            return getattr(valor, campo, por_omision)
    tipo = str(leer("tipo", "") or "").strip().lower()
    if tipo == "retención":
        tipo = "retencion"
    if tipo not in ("traslado", "retencion"):
        raise ValueError("El impuesto del concepto debe ser traslado o retención.")
    impuesto = str(leer("impuesto", "") or "").strip()
    if not impuesto:
        raise ValueError("El impuesto del concepto no indica impuesto.")
    factor_crudo = str(leer("tipo_factor", "") or "").strip()
    factor = factor_crudo[:1].upper() + factor_crudo[1:].lower() if factor_crudo else ""
    if factor not in ("Tasa", "Cuota", "Exento"):
        raise ValueError("El impuesto del concepto no indica un tipo de factor válido.")
    base = _decimal(leer("base"), "base")
    if factor == "Exento":
        tasa = importe = None
    else:
        tasa = _decimal_opcional(leer("tasa_o_cuota"), "tasa_o_cuota")
        importe = _decimal_opcional(leer("importe"), "importe")
    return {
        "tipo": tipo,
        "impuesto": impuesto,
        "base": base,
        "tipo_factor": factor,
        "tasa_o_cuota": tasa,
        "importe": importe,
    }


def normalizar_concepto(valor: Any) -> dict[str, Any]:
    """Normaliza un concepto de dominio o de paquete al contenido comparable."""
    clave = str(_leer(valor, "clave_prod_serv", "") or "").strip()[:50]
    descripcion = str(_leer(valor, "descripcion", "") or "")
    if not clave:
        raise ValueError("El concepto no indica clave_prod_serv.")
    if not _descripcion_comparable(descripcion):
        raise ValueError("El concepto no indica descripción.")
    cantidad = _decimal(_leer(valor, "cantidad"), "cantidad")
    valor_unitario = _decimal(_leer(valor, "valor_unitario"), "valor_unitario")
    descuento = _decimal(_leer(valor, "descuento", "0") or "0", "descuento")
    tasa_iva = _decimal(_leer(valor, "tasa_iva", "0") or "0", "tasa_iva")
    tasa_ieps = _decimal(_leer(valor, "tasa_ieps", "0") or "0", "tasa_ieps")
    importe = _decimal(_leer(valor, "importe"), "importe")
    impuestos_crudos = _leer(valor, "impuestos", None)
    if impuestos_crudos is None:
        impuestos = None
    elif isinstance(impuestos_crudos, (list, tuple)):
        impuestos = [normalizar_impuesto(item) for item in impuestos_crudos]
    else:
        raise ValueError("Los impuestos del concepto deben venir en una lista.")
    return {
        "clave_prod_serv": clave,
        "clave_unidad": str(_leer(valor, "clave_unidad", "") or "")[:20],
        "objeto_imp": str(_leer(valor, "objeto_imp", "") or "")[:2],
        "descripcion": descripcion,
        "cantidad": cantidad,
        "valor_unitario": valor_unitario,
        "descuento": descuento,
        "tasa_iva": tasa_iva,
        "iva_exento": bool(_leer(valor, "iva_exento", False)),
        "tasa_ieps": tasa_ieps,
        "importe": importe,
        "impuestos": impuestos,
    }


def huella_concepto(concepto: dict[str, Any]) -> tuple[Any, ...]:
    """Contenido que decide si un concepto sigue siendo el mismo.

    La descripción se compara sin espacios sobrantes; el texto original se
    conserva en el concepto normalizado para guardarlo tal como llegó.
    """
    return (
        concepto["clave_prod_serv"],
        concepto["clave_unidad"],
        concepto["objeto_imp"],
        _descripcion_comparable(concepto["descripcion"]),
        _clave_decimal(concepto["cantidad"]),
        _clave_decimal(concepto["valor_unitario"]),
        _clave_decimal(concepto["descuento"]),
        _clave_decimal(concepto["tasa_iva"]),
        bool(concepto["iva_exento"]),
        _clave_decimal(concepto["tasa_ieps"]),
        _clave_decimal(concepto["importe"]),
    )


def planificar_reconciliacion(existentes: list[dict[str, Any]], nuevos: list[Any]) -> dict[str, Any]:
    """Decide qué ids se conservan, cuáles se eliminan y cuáles se insertan.

    ``existentes`` son filas ya normalizadas con ``id``. ``nuevos`` pueden ser
    objetos de dominio o diccionarios del paquete. Es una función pura para
    poder probar la regla sin base de datos.
    """
    nuevos_norm = [normalizar_concepto(concepto) for concepto in nuevos]
    por_huella: dict[tuple[Any, ...], deque[dict[str, Any]]] = defaultdict(deque)
    for fila in existentes:
        normalizado = normalizar_concepto(fila)
        normalizado["id"] = int(fila["id"])
        por_huella[huella_concepto(normalizado)].append(normalizado)

    pares: list[dict[str, Any]] = []
    insertar: list[dict[str, Any]] = []
    for indice, concepto in enumerate(nuevos_norm):
        cola = por_huella.get(huella_concepto(concepto))
        if cola:
            existente = cola.popleft()
            pares.append({"id": existente["id"], "indice": indice, "concepto": concepto})
        else:
            insertar.append({"indice": indice, "concepto": concepto})
    eliminar = sorted(fila["id"] for cola in por_huella.values() for fila in cola)
    return {
        "pares": pares,
        "insertar": insertar,
        "eliminar": eliminar,
        "total": len(nuevos_norm),
    }


def _campo(fila: Any, nombre: str, indice: int) -> Any:
    if isinstance(fila, Mapping):
        return fila.get(nombre)
    return fila[indice]


def _leer_existentes(ejecutor, tenant_id, factura_id) -> list[dict[str, Any]]:
    filas = ejecutor.execute(
        """
        SELECT id, clave_prod_serv, COALESCE(clave_unidad, '') AS clave_unidad,
               COALESCE(objeto_imp, '') AS objeto_imp, descripcion, cantidad,
               valor_unitario, descuento, tasa_iva, iva_exento, tasa_ieps, importe
          FROM conceptos
         WHERE tenant_id = %s AND factura_id = %s
         ORDER BY id
           FOR UPDATE
        """,
        (str(tenant_id), str(factura_id)),
    ).fetchall()
    salida: list[dict[str, Any]] = []
    for fila in filas:
        salida.append(
            {
                "id": int(_campo(fila, "id", 0)),
                "clave_prod_serv": _campo(fila, "clave_prod_serv", 1),
                "clave_unidad": _campo(fila, "clave_unidad", 2),
                "objeto_imp": _campo(fila, "objeto_imp", 3),
                "descripcion": _campo(fila, "descripcion", 4),
                "cantidad": _campo(fila, "cantidad", 5),
                "valor_unitario": _campo(fila, "valor_unitario", 6),
                "descuento": _campo(fila, "descuento", 7),
                "tasa_iva": _campo(fila, "tasa_iva", 8),
                "iva_exento": _campo(fila, "iva_exento", 9),
                "tasa_ieps": _campo(fila, "tasa_ieps", 10),
                "importe": _campo(fila, "importe", 11),
            }
        )
    return salida


def _clave_impuesto_guardado(tipo, impuesto, base, tipo_factor, tasa_o_cuota, importe) -> tuple[Any, ...]:
    def opcional(valor):
        return None if valor is None else _clave_decimal(_decimal(valor, "impuesto"))

    return (
        str(tipo or ""),
        str(impuesto or ""),
        _clave_decimal(_decimal(base, "base")),
        str(tipo_factor or ""),
        opcional(tasa_o_cuota),
        opcional(importe),
    )


def _clave_impuesto_normalizado(impuesto: dict[str, Any]) -> tuple[Any, ...]:
    return _clave_impuesto_guardado(
        impuesto["tipo"],
        impuesto["impuesto"],
        impuesto["base"],
        impuesto["tipo_factor"],
        impuesto["tasa_o_cuota"],
        impuesto["importe"],
    )


def es_impuesto_almacenable(impuesto: dict[str, Any]) -> bool:
    """Indica si una línea normalizada cumple el CHECK para concepto_impuestos.

    Exento siempre se guarda (tasa e importe nulos). Tasa y Cuota exigen ambos
    datos; si vienen incompletos, la línea no se guarda pero la factura y el
    concepto sí. El motor marca la línea incompleta con FISCAL_*_DESGLOSE.
    """
    factor = str(impuesto.get("tipo_factor") or "")
    if factor == "Exento":
        return True
    return impuesto.get("tasa_o_cuota") is not None and impuesto.get("importe") is not None


def _sincronizar_impuestos(ejecutor, tenant_id, factura_id, concepto_id, impuestos: list[dict[str, Any]] | None) -> int:
    """Sincroniza el desglose de un concepto conservando ids de filas idénticas.

    ``impuestos`` en None significa paquete viejo sin desglose: no se inventa
    ni se borra nada. Una lista (aunque sea vacía) es un desglose declarado y
    reemplaza exactamente lo que tenía el concepto; las líneas Tasa/Cuota
    incompatibles con el CHECK de la 043 se omiten para no abortar el lote ni
    rechazar el paquete completo (el motor las reporta como hallazgo).
    """
    if impuestos is None:
        return 0
    impuestos = [impuesto for impuesto in impuestos if es_impuesto_almacenable(impuesto)]
    filas = ejecutor.execute(
        """
        SELECT id, orden, tipo, impuesto, base, tipo_factor, tasa_o_cuota, importe
          FROM concepto_impuestos
         WHERE tenant_id = %s AND concepto_id = %s
         ORDER BY id
        """,
        (str(tenant_id), str(concepto_id)),
    ).fetchall()
    por_clave: dict[tuple[Any, ...], deque[dict[str, Any]]] = defaultdict(deque)
    for fila in filas:
        clave = _clave_impuesto_guardado(
            _campo(fila, "tipo", 2),
            _campo(fila, "impuesto", 3),
            _campo(fila, "base", 4),
            _campo(fila, "tipo_factor", 5),
            _campo(fila, "tasa_o_cuota", 6),
            _campo(fila, "importe", 7),
        )
        registro = {
            "id": int(_campo(fila, "id", 0)),
            "orden": int(_campo(fila, "orden", 1)),
        }
        por_clave[clave].append(registro)

    conservar: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    insertar: list[tuple[dict[str, Any], int]] = []
    for orden, impuesto in enumerate(impuestos):
        clave = _clave_impuesto_normalizado(impuesto)
        if por_clave.get(clave):
            conservar.append((por_clave[clave].popleft(), impuesto, orden))
        else:
            insertar.append((impuesto, orden))
    eliminar = sorted(registro["id"] for cola in por_clave.values() for registro in cola)
    if eliminar:
        ejecutor.execute(
            "DELETE FROM concepto_impuestos WHERE tenant_id = %s AND id = ANY(%s::bigint[])",
            (str(tenant_id), eliminar),
        )
    for registro, _, orden in conservar:
        if registro["orden"] != orden:
            ejecutor.execute(
                "UPDATE concepto_impuestos SET orden = %s WHERE tenant_id = %s AND id = %s",
                (orden, str(tenant_id), registro["id"]),
            )
    for impuesto, orden in insertar:
        ejecutor.execute(
            """
            INSERT INTO concepto_impuestos (
                tenant_id, factura_id, concepto_id, orden, tipo, impuesto,
                base, tipo_factor, tasa_o_cuota, importe
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(tenant_id),
                str(factura_id),
                int(concepto_id),
                orden,
                impuesto["tipo"],
                impuesto["impuesto"],
                impuesto["base"],
                impuesto["tipo_factor"],
                impuesto["tasa_o_cuota"],
                impuesto["importe"],
            ),
        )
    return len(impuestos)


def sincronizar_conceptos(ejecutor, tenant_id, factura_id, conceptos: list[Any]) -> dict[str, Any]:
    """Conserva ids de conceptos idénticos y reemplaza los cambiados.

    ``ejecutor`` puede ser un cursor (``psycopg.Cursor``) o una conexión con
    ``execute``. Debe estar dentro de una transacción. Devuelve el plan aplicado
    y el total de conceptos que quedan en la factura.
    """
    nuevos = [normalizar_concepto(concepto) for concepto in conceptos]
    existentes = _leer_existentes(ejecutor, tenant_id, factura_id)
    plan = planificar_reconciliacion(existentes, nuevos)
    ids_eliminar = plan["eliminar"]
    if ids_eliminar:
        ids_texto = [str(identificador) for identificador in ids_eliminar]
        ejecutor.execute(
            """
            DELETE FROM clasificaciones_manuales
             WHERE tenant_id = %s AND factura_id = %s
               AND item_clave = ANY(%s::text[])
            """,
            (str(tenant_id), str(factura_id), ids_texto),
        )
        ejecutor.execute(
            """
            UPDATE preguntas_contables
               SET estado = 'cerrada', cierre_motivo = %s, actualizado_en = now()
             WHERE tenant_id = %s AND factura_id = %s
               AND tipo = 'clasificacion'
               AND item_clave = ANY(%s::text[])
               AND estado IN ('abierta', 'respondida')
            """,
            ("concepto_cambiado" if plan["insertar"] else "concepto_eliminado",
             str(tenant_id), str(factura_id), ids_texto),
        )
        ejecutor.execute(
            "DELETE FROM conceptos WHERE tenant_id = %s AND factura_id = %s AND id::text = ANY(%s::text[])",
            (str(tenant_id), str(factura_id), ids_texto),
        )
    impuestos_sincronizados = 0
    for par in plan["pares"]:
        impuestos_sincronizados += _sincronizar_impuestos(
            ejecutor, tenant_id, factura_id, par["id"], par["concepto"]["impuestos"]
        )
    for item in plan["insertar"]:
        c = item["concepto"]
        fila_concepto = ejecutor.execute(
            """
            INSERT INTO conceptos (
                tenant_id, factura_id, clave_prod_serv, clave_unidad, objeto_imp,
                descripcion, cantidad, valor_unitario, descuento, tasa_iva,
                iva_exento, tasa_ieps, importe
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                str(tenant_id),
                str(factura_id),
                c["clave_prod_serv"],
                c["clave_unidad"],
                c["objeto_imp"],
                c["descripcion"],
                c["cantidad"],
                c["valor_unitario"],
                c["descuento"],
                c["tasa_iva"],
                c["iva_exento"],
                c["tasa_ieps"],
                c["importe"],
            ),
        ).fetchone()
        if fila_concepto is None:
            raise ValueError("No se obtuvo el id del concepto insertado.")
        # La ingesta usa cursor de tuplas y el puente una conexión dict_row.
        concepto_id = int(_campo(fila_concepto, "id", 0))
        impuestos_sincronizados += _sincronizar_impuestos(
            ejecutor, tenant_id, factura_id, concepto_id, c["impuestos"]
        )
    return {
        "total": plan["total"],
        "conservados": len(plan["pares"]),
        "insertados": len(plan["insertar"]),
        "eliminados": len(ids_eliminar),
        "impuestos": impuestos_sincronizados,
    }
