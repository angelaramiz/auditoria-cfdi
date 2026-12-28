"""Pruebas de la ingesta a PostgreSQL: parser, base y aislamiento juntos.

    docker compose up -d db
    python engine/pruebas_ingesta.py

Necesita DATABASE_URL. Deja la base limpia de datos de prueba al terminar.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

sys.stdout.reconfigure(encoding="utf-8")

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    print('Falta psycopg. Instala con: pip install "psycopg[binary]"')
    raise SystemExit(2)

import cola_contable
from cargador import cargar
from ingesta import guardar_lote
from repositorio import Repositorio

AQUI = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(AQUI, "fixtures_cfdi")
RFC_EMPRESA = "GHA180912Q34"
FALLOS: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    print(("  ok    " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        FALLOS.append(mensaje)


def _importe_2(valor) -> Decimal:
    return Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def xml_factura(
    conceptos: list[dict],
    *,
    uuid: str = "15151515-1515-1515-1515-151515151515",
    fecha: str = "2027-01-15T10:00:00",
    receptor_rfc: str = RFC_EMPRESA,
    receptor_nombre: str = "GRUPO HALCON SA DE CV",
    folio: str = "9001",
) -> bytes:
    """CFDI de prueba válido con los conceptos indicados (todos al 16 %)."""
    subtotal = Decimal("0")
    iva_total = Decimal("0")
    lineas: list[str] = []
    traslados: list[str] = []
    for indice, c in enumerate(conceptos, start=1):
        descripcion = c["descripcion"]
        importe = _importe_2(c["importe"])
        valor = _importe_2(c.get("valor_unitario", importe))
        cantidad = c.get("cantidad", "1")
        tasa = Decimal(str(c.get("tasa_iva", "0.16")))
        exento = bool(c.get("iva_exento", False))
        iva = Decimal("0") if exento else _importe_2(importe * tasa)
        subtotal += importe
        iva_total += iva
        if exento:
            impuesto_concepto = '<cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado Base="%s" Impuesto="002" TipoFactor="Exento"/></cfdi:Traslados></cfdi:Impuestos>' % importe
            # El traslado exento también va en el resumen del comprobante.
            traslados.append('<cfdi:Traslado Base="%s" Impuesto="002" TipoFactor="Exento"/>' % importe)
        else:
            impuesto_concepto = (
                '<cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado Base="%s" Impuesto="002" '
                'TipoFactor="Tasa" TasaOCuota="%s" Importe="%s"/></cfdi:Traslados></cfdi:Impuestos>'
                % (importe, format(tasa, ".6f"), iva)
            )
            traslados.append(
                '<cfdi:Traslado Base="%s" Impuesto="002" TipoFactor="Tasa" TasaOCuota="%s" Importe="%s"/>'
                % (importe, format(tasa, ".6f"), iva)
            )
        lineas.append(
            '    <cfdi:Concepto ClaveProdServ="%s" Cantidad="%s" ClaveUnidad="%s" Descripcion="%s" '
            'ValorUnitario="%s" Importe="%s" ObjetoImp="02">%s</cfdi:Concepto>'
            % (
                c.get("clave_prod_serv", "81111500"),
                cantidad,
                c.get("clave_unidad", "E48"),
                descripcion,
                valor,
                importe,
                impuesto_concepto,
            )
        )
    total = subtotal + iva_total
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="A" Folio="{folio}" Fecha="{fecha}" FormaPago="03" NoCertificado="30001000000400002434" Certificado="MIIF0jCCA7qgAwIBAgIUMDAwMDEwMDAwMDA0MDAwMDIzNDQwDQYJKoZIhvcNAQELBQAwggGyMTgwNgYDVQQDDC9BLkMuIGRlbCBTZXJ2aWNpbyBkZSBBZG1pbmlzdHJhY2nDs24gVHJpYnV0YXJpYTE=" SubTotal="{subtotal}" Moneda="MXN" Total="{total}" TipoDeComprobante="I" Exportacion="01" MetodoPago="PUE" LugarExpedicion="64000" Sello="ZmlybWEgZGUgcHJ1ZWJhIG5vIHZhbGlkYQ==">
  <cfdi:Emisor Rfc="NDI150203K21" Nombre="NUBE DIGITAL SA DE CV" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{receptor_rfc}" Nombre="{receptor_nombre}" DomicilioFiscalReceptor="64000" RegimenFiscalReceptor="601" UsoCFDI="G03"/>
  <cfdi:Conceptos>
{chr(10).join(lineas)}
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="{iva_total}">
    <cfdi:Traslados>
      {chr(10).join(traslados)}
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="1.1" UUID="{uuid}" FechaTimbrado="{fecha[:19]}" RfcProvCertif="SPR190613I52" SelloCFD="c2VsbG8gZGUgcHJ1ZWJh" NoCertificadoSAT="30001000000400002495" SelloSAT="c2VsbG8gc2F0IGRlIHBydWViYQ=="/>
  </cfdi:Complemento>
</cfdi:Comprobante>
'''
    return xml.encode("utf-8")


def cargar_xml(
    repo: Repositorio,
    empresa: UUID,
    contenido: bytes,
    *,
    nombre: str = "reimportacion.xml",
    tenant_rfc: str = RFC_EMPRESA,
    antes_de_guardar=None,
):
    tmp = tempfile.mkdtemp(prefix="auditoria_reimportacion_")
    try:
        with open(os.path.join(tmp, nombre), "wb") as archivo:
            archivo.write(contenido)
        lote = cargar(tmp, tenant_rfc=tenant_rfc)
        if antes_de_guardar is not None:
            antes_de_guardar(lote)
        return guardar_lote(repo, empresa, lote)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def conceptos_de(repo: Repositorio, empresa: UUID, uuid_cfdi: str) -> list[dict]:
    with repo.sesion(empresa) as conexion:
        with conexion.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT c.id, c.clave_prod_serv, c.clave_unidad, c.objeto_imp, c.descripcion,
                       c.cantidad, c.valor_unitario, c.descuento, c.tasa_iva, c.iva_exento,
                       c.tasa_ieps, c.importe
                  FROM conceptos c
                  JOIN facturas f ON f.id = c.factura_id
                 WHERE f.uuid_cfdi = %s
                 ORDER BY c.id
                """,
                (uuid_cfdi,),
            )
            return [dict(fila) for fila in cursor.fetchall()]


def impuestos_de(repo: Repositorio, empresa: UUID, uuid_cfdi: str) -> list[dict]:
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                SELECT ci.id, ci.concepto_id, ci.orden, ci.tipo, ci.impuesto, ci.base,
                       ci.tipo_factor, ci.tasa_o_cuota, ci.importe
                  FROM concepto_impuestos ci
                  JOIN facturas f ON f.id = ci.factura_id
                 WHERE f.uuid_cfdi = %s
                 ORDER BY ci.concepto_id, ci.orden, ci.id
                """,
                (uuid_cfdi,),
            )
            nombres = ("id", "concepto_id", "orden", "tipo", "impuesto", "base",
                       "tipo_factor", "tasa_o_cuota", "importe")
            return [dict(zip(nombres, fila)) for fila in cursor.fetchall()]


def cuentas_de_prueba(repo: Repositorio, empresa: UUID) -> dict[str, UUID]:
    cuentas: dict[str, UUID] = {}
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            for indice, codigo in enumerate(("601-001", "602-001", "603-001", "604-001", "605-001"), start=1):
                cursor.execute(
                    """
                    INSERT INTO cuentas_contables (tenant_id, codigo, nombre, tipo, deducible, activa)
                    VALUES (%s, %s, %s, 'gasto', true, true)
                    ON CONFLICT (tenant_id, codigo) DO UPDATE SET nombre = EXCLUDED.nombre
                    RETURNING id
                    """,
                    (str(empresa), codigo, f"Gasto de prueba {indice}"),
                )
                cuentas[codigo] = cursor.fetchone()[0]
    return cuentas


def clasificar_manual(repo: Repositorio, empresa: UUID, uuid_cfdi: str, concepto_id: int, cuenta_id: UUID, justificacion: str = "Prueba de conservación") -> None:
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute("SELECT id FROM facturas WHERE uuid_cfdi = %s", (uuid_cfdi,))
            factura_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO clasificaciones_manuales
                    (tenant_id, factura_id, item_clave, cuenta_id, justificacion)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, factura_id, item_clave) DO UPDATE
                   SET cuenta_id = EXCLUDED.cuenta_id, justificacion = EXCLUDED.justificacion,
                       actualizado_en = now()
                """,
                (str(empresa), factura_id, str(concepto_id), str(cuenta_id), justificacion),
            )


def overrides_de(repo: Repositorio, empresa: UUID, uuid_cfdi: str) -> dict[int, str]:
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                SELECT cm.item_clave, cu.codigo
                  FROM clasificaciones_manuales cm
                  JOIN cuentas_contables cu ON cu.id = cm.cuenta_id
                  JOIN facturas f ON f.id = cm.factura_id
                 WHERE f.uuid_cfdi = %s AND cm.item_clave ~ '^[0-9]+$'
                 ORDER BY cm.item_clave
                """,
                (uuid_cfdi,),
            )
            return {int(clave): codigo for clave, codigo in cursor.fetchall()}


@contextmanager
def sesion_dict(repo: Repositorio, empresa: UUID):
    """Sesión de la empresa con filas dict, como las usa cola_contable."""
    with psycopg.connect(repo.dsn, row_factory=dict_row) as conexion:
        conexion.execute("SET ROLE rol_app")
        conexion.execute("SELECT set_config('app.tenant_id', %s, true)", (str(empresa),))
        yield conexion


def estado_resultados(repo: Repositorio, empresa: UUID, anio: int = 2027, mes: int = 1) -> dict:
    with sesion_dict(repo, empresa) as conexion:
        return cola_contable.estado_resultados(conexion, empresa, anio, mes)


def preparar(repo: Repositorio, empresa: UUID, anio: int = 2027, mes: int = 1) -> dict:
    with sesion_dict(repo, empresa) as conexion:
        return cola_contable.preparar_periodo(conexion, empresa, anio, mes)


def contar(repo: Repositorio, tenant: UUID | None, tabla: str, donde: str = "") -> int:
    consulta = f"SELECT count(*) FROM {tabla}"
    if donde:
        consulta += f" WHERE {donde}"
    with repo.sesion(tenant) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(consulta)
            return cursor.fetchone()[0]


def main() -> None:
    repo = Repositorio()
    empresa = repo.crear_empresa("Grupo Halcón", RFC_EMPRESA)
    otra = repo.crear_empresa("Farmacias del Norte", "FDM200101AB1")

    lote = cargar(FIXTURES, tenant_rfc=RFC_EMPRESA)

    print("Primera importación")
    primero = guardar_lote(repo, empresa, lote)
    revisar(primero["facturas_guardadas"] == 11, f"guarda 11 facturas (guardó {primero['facturas_guardadas']})")
    revisar(primero["conceptos_guardados"] == 10, f"guarda 10 conceptos (guardó {primero['conceptos_guardados']})")
    revisar(primero["complementos_guardados"] == 2, "guarda 2 complementos de pago")

    revisar(contar(repo, empresa, "facturas") == 11, "la tabla facturas tiene 11 filas")
    revisar(contar(repo, empresa, "conceptos") == 10, "la tabla conceptos tiene 10 filas")
    revisar(contar(repo, empresa, "concepto_impuestos") > 0, "el desglose declarado por concepto queda guardado")
    impuesto_exento = impuestos_de(repo, empresa, "33333333-3333-3333-3333-333333333333")
    revisar(
        len(impuesto_exento) == 1
        and impuesto_exento[0]["tipo"] == "traslado" and impuesto_exento[0]["impuesto"] == "002"
        and impuesto_exento[0]["tipo_factor"] == "Exento"
        and impuesto_exento[0]["tasa_o_cuota"] is None and impuesto_exento[0]["importe"] is None,
        "Exento se guarda con tasa e importe nulos, no con ceros",
    )
    revisar(contar(repo, empresa, "complementos_pago") == 2, "dos complementos en la tabla")
    revisar(contar(repo, empresa, "doctos_pago") == 2, "dos documentos relacionados")
    revisar(contar(repo, empresa, "importaciones") == 1, "un registro de importación")
    revisar(contar(repo, empresa, "importacion_archivos") == 16, "dieciséis archivos con su resultado")
    revisar(contar(repo, empresa, "auditorias") == 11, "una auditoría guardada por factura")
    revisar(contar(repo, empresa, "hallazgos") > 0, "los hallazgos de las seis puertas quedan guardados")

    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                "SELECT total, nombre_emisor, xml_hash FROM facturas WHERE uuid_cfdi = %s",
                ("11111111-1111-1111-1111-111111111111",),
            )
            total, emisor, huella = cursor.fetchone()
    revisar(str(total) == "1160.00", "el total guardado es exacto, sin flotantes")
    revisar(emisor == "NUBE DIGITAL SA DE CV", "guarda el nombre del emisor")
    revisar(bool(huella) and len(huella) == 64, "guarda la huella del XML")

    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                "SELECT estado, codigos FROM importacion_archivos WHERE nombre LIKE '11%'"
            )
            estado, codigos = cursor.fetchone()
    revisar(estado == "RECHAZADO", "el archivo con entidad externa queda como rechazado")
    revisar("XML_ENTIDAD_PROHIBIDA" in codigos, "guarda el código del hallazgo")

    print("\nSegunda importación del mismo lote")
    guardar_lote(repo, empresa, lote)
    revisar(contar(repo, empresa, "facturas") == 11, "no duplica facturas")
    revisar(contar(repo, empresa, "conceptos") == 10, "no duplica conceptos")
    revisar(contar(repo, empresa, "doctos_pago") == 2, "no duplica documentos de pago")
    revisar(contar(repo, empresa, "importaciones") == 2, "deja rastro de las dos importaciones")
    revisar(contar(repo, empresa, "importacion_archivos") == 32, "guarda los 16 archivos de cada lote")
    revisar(contar(repo, empresa, "auditorias") == 22, "la reimportación deja su nueva foto de auditoría")

    print("\nReimportar preserva el estatus consultado al SAT")
    uuid_cancelado = "11111111-1111-1111-1111-111111111111"
    with repo.sesion(empresa) as conexion:
        conexion.execute(
            "UPDATE facturas SET estatus_sat = 'cancelada' WHERE uuid_cfdi = %s",
            (uuid_cancelado,),
        )
    guardar_lote(repo, empresa, lote)
    with repo.sesion(empresa) as conexion:
        estatus_tras = conexion.execute(
            "SELECT estatus_sat FROM facturas WHERE uuid_cfdi = %s", (uuid_cancelado,)
        ).fetchone()[0]
    revisar(estatus_tras == "cancelada", "reimportar el XML de una factura cancelada conserva cancelada")
    revisar(contar(repo, empresa, "facturas") == 11, "la reimportación con estatus preservado no duplica facturas")

    with repo.sesion(empresa) as conexion:
        uuid_repo = conexion.execute(
            "SELECT uuid_cfdi FROM facturas WHERE uuid_cfdi <> %s ORDER BY uuid_cfdi LIMIT 1",
            (uuid_cancelado,),
        ).fetchone()[0]
        conexion.execute(
            "UPDATE facturas SET estatus_sat = 'no_encontrada' WHERE uuid_cfdi = %s",
            (uuid_repo,),
        )
        fila = conexion.execute(
            """
            SELECT uuid_cfdi, tipo, rfc_emisor, nombre_emisor, rfc_receptor, fecha, moneda,
                   tipo_cambio, metodo_pago, forma_pago, subtotal, descuento, total,
                   iva_trasladado, iva_retenido, isr_retenido, ieps, estatus_sat,
                   uuid_relacionado, xml_hash
              FROM facturas WHERE uuid_cfdi = %s
            """,
            (uuid_repo,),
        ).fetchone()
    revisar(fila is not None, "existe una segunda factura de prueba para el guardado directo")
    if fila is not None:
        datos = dict(zip(
            ("uuid_cfdi", "tipo", "rfc_emisor", "nombre_emisor", "rfc_receptor", "fecha", "moneda",
             "tipo_cambio", "metodo_pago", "forma_pago", "subtotal", "descuento", "total",
             "iva_trasladado", "iva_retenido", "isr_retenido", "ieps", "estatus_sat",
             "uuid_relacionado", "xml_hash"),
            fila,
        ))
        datos["estatus_sat"] = "vigente"
        repo.guardar_factura(empresa, datos)
        with repo.sesion(empresa) as conexion:
            estatus_repo = conexion.execute(
                "SELECT estatus_sat FROM facturas WHERE uuid_cfdi = %s", (uuid_repo,)
            ).fetchone()[0]
        revisar(estatus_repo == "no_encontrada", "guardar_factura tampoco pisa un estatus consultado con vigente")

    print("\nAislamiento")
    revisar(contar(repo, otra, "facturas") == 0, "la otra empresa no ve facturas")
    revisar(contar(repo, otra, "importaciones") == 0, "la otra empresa no ve importaciones")
    revisar(contar(repo, None, "facturas") == 0, "sin tenant en la sesión no se ve nada")

    print("\nReconciliación de conceptos al reimportar XML")
    uuid_reimp = "15151515-1515-1515-1515-151515151515"
    uuid_dup = "16161616-1616-1616-1616-161616161616"
    uuid_otra = "17171717-1717-1717-1717-171717171717"
    cuentas = cuentas_de_prueba(repo, empresa)

    def c(descripcion: str, importe: str = "250.00", **cambios) -> dict:
        return {"descripcion": descripcion, "importe": importe, "valor_unitario": importe, **cambios}

    base = [c("Concepto A"), c("Concepto B"), c("Concepto C"), c("Concepto D")]
    cargar_xml(repo, empresa, xml_factura(base, uuid=uuid_reimp))
    iniciales = conceptos_de(repo, empresa, uuid_reimp)
    ids_por_desc = {fila["descripcion"]: fila["id"] for fila in iniciales}
    revisar(len(iniciales) == 4, "se guardan cuatro conceptos de prueba")
    impuestos_iniciales = impuestos_de(repo, empresa, uuid_reimp)
    revisar(
        len(impuestos_iniciales) == 4
        and all(x["tipo"] == "traslado" and x["impuesto"] == "002" and x["tipo_factor"] == "Tasa" for x in impuestos_iniciales),
        "la ingesta guarda un traslado de IVA por cada concepto",
    )
    for descripcion, codigo in zip(("Concepto A", "Concepto B", "Concepto C", "Concepto D"), ("601-001", "602-001", "603-001", "604-001")):
        clasificar_manual(repo, empresa, uuid_reimp, ids_por_desc[descripcion], cuentas[codigo])
    overrides_iniciales = overrides_de(repo, empresa, uuid_reimp)
    estado_antes = estado_resultados(repo, empresa)
    revisar(estado_antes["cuadre"]["base_clasificada"] == "1000.00", "los cuatro conceptos quedan clasificados por 1000.00")

    cargar_xml(repo, empresa, xml_factura(base, uuid=uuid_reimp))
    despues = conceptos_de(repo, empresa, uuid_reimp)
    estado_despues = estado_resultados(repo, empresa)
    revisar([f["id"] for f in despues] == [f["id"] for f in iniciales], "recargar el mismo XML conserva los ids de los cuatro conceptos")
    revisar(impuestos_de(repo, empresa, uuid_reimp) == impuestos_iniciales, "recargar el mismo XML conserva ids y renglones de impuestos sin duplicar")
    revisar(overrides_de(repo, empresa, uuid_reimp) == overrides_iniciales, "recargar el mismo XML conserva las cuatro clasificaciones manuales")
    revisar(estado_despues["resultado"] == estado_antes["resultado"] and estado_despues["cuadre"] == estado_antes["cuadre"], "recargar el mismo XML no cambia los importes del estado de resultados")

    reordenado = [base[3], base[1], base[0], base[2]]
    cargar_xml(repo, empresa, xml_factura(reordenado, uuid=uuid_reimp))
    filas = conceptos_de(repo, empresa, uuid_reimp)
    revisar({f["descripcion"]: f["id"] for f in filas} == ids_por_desc, "cambiar el orden del XML conserva el id de cada concepto por contenido")
    revisar(impuestos_de(repo, empresa, uuid_reimp) == impuestos_iniciales, "cambiar el orden del XML conserva los renglones de impuestos de cada concepto")
    revisar(overrides_de(repo, empresa, uuid_reimp) == overrides_iniciales, "cambiar el orden no mueve las clasificaciones manuales de concepto")

    agregado = base + [c("Concepto E")]
    cargar_xml(repo, empresa, xml_factura(agregado, uuid=uuid_reimp))
    filas = conceptos_de(repo, empresa, uuid_reimp)
    ids_agregado = {f["descripcion"]: f["id"] for f in filas}
    id_e = ids_agregado.get("Concepto E")
    revisar(all(ids_agregado.get(d) == ids_por_desc[d] for d in ("Concepto A", "Concepto B", "Concepto C", "Concepto D")), "agregar un concepto conserva los ids de los cuatro anteriores")
    revisar(id_e is not None and id_e not in set(ids_por_desc.values()), "el concepto agregado recibe un id nuevo")
    revisar(overrides_de(repo, empresa, uuid_reimp) == overrides_iniciales, "agregar un concepto no altera las clasificaciones de los anteriores")
    prep_agregado = preparar(repo, empresa)
    revisar(prep_agregado["pendientes"] == 1 and id_e is not None, "el concepto agregado queda en la cola de dudas")
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) FROM preguntas_contables
                 WHERE periodo_anio = 2027 AND periodo_mes = 1 AND estado = 'abierta'
                   AND item_clave = %s AND factura_uuid = %s
                """,
                (str(id_e), uuid_reimp),
            )
            revisar(cursor.fetchone()[0] == 1, "la pregunta abierta del concepto agregado apunta a su id nuevo")

    cargar_xml(repo, empresa, xml_factura(base, uuid=uuid_reimp))
    filas = conceptos_de(repo, empresa, uuid_reimp)
    ids_sin_e = {f["descripcion"]: f["id"] for f in filas}
    revisar("Concepto E" not in ids_sin_e and all(ids_sin_e.get(d) == ids_por_desc[d] for d in ids_por_desc), "quitar un concepto elimina solo su fila y conserva los ids restantes")
    revisar(overrides_de(repo, empresa, uuid_reimp) == overrides_iniciales, "quitar un concepto no toca las clasificaciones de los conceptos que quedan")
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) FROM preguntas_contables
                 WHERE periodo_anio = 2027 AND periodo_mes = 1 AND item_clave = %s
                   AND estado = 'cerrada' AND cierre_motivo = 'concepto_eliminado'
                """,
                (str(id_e),),
            )
            revisar(cursor.fetchone()[0] == 1, "la pregunta del concepto quitado se cierra con motivo concepto_eliminado")
            cursor.execute(
                """
                SELECT count(*) FROM clasificaciones_manuales
                 WHERE item_clave = %s
                """,
                (str(id_e),),
            )
            revisar(cursor.fetchone()[0] == 0, "no queda una clasificación manual suelta del concepto quitado")

    cambiado_b = [base[0], c("Concepto B", importe="300.00"), base[2], base[3]]
    id_b_viejo = ids_por_desc["Concepto B"]
    cargar_xml(repo, empresa, xml_factura(cambiado_b, uuid=uuid_reimp))
    filas = conceptos_de(repo, empresa, uuid_reimp)
    ids_cambiado = {f["descripcion"]: f["id"] for f in filas}
    id_b_nuevo = ids_cambiado.get("Concepto B")
    revisar(id_b_nuevo is not None and id_b_nuevo != id_b_viejo, "un concepto con importe distinto recibe un id nuevo y no reutiliza el anterior")
    revisar(all(ids_cambiado.get(d) == ids_por_desc[d] for d in ("Concepto A", "Concepto C", "Concepto D")), "los conceptos sin cambio conservan su id junto al cambiado")
    overrides_cambiado = overrides_de(repo, empresa, uuid_reimp)
    revisar(ids_por_desc["Concepto A"] in overrides_cambiado and ids_por_desc["Concepto C"] in overrides_cambiado and ids_por_desc["Concepto D"] in overrides_cambiado, "las clasificaciones de los conceptos sin cambio siguen en su lugar")
    revisar(id_b_viejo not in overrides_cambiado and id_b_nuevo not in overrides_cambiado, "la clasificación del concepto cambiado no se asigna en silencio al nuevo")
    prep_cambiado = preparar(repo, empresa)
    revisar(prep_cambiado["pendientes"] == 1 and id_b_nuevo is not None, "el concepto cambiado vuelve a la cola de dudas")
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) FROM preguntas_contables
                 WHERE periodo_anio = 2027 AND periodo_mes = 1 AND estado = 'abierta'
                   AND item_clave = %s AND factura_uuid = %s
                """,
                (str(id_b_nuevo), uuid_reimp),
            )
            revisar(cursor.fetchone()[0] == 1, "la pregunta abierta del concepto cambiado apunta al id nuevo")

    print("\nDuplicados idénticos con clasificaciones distintas")
    duplicados = [c("Concepto igual"), c("Concepto igual"), c("Concepto C"), c("Concepto D")]
    cargar_xml(repo, empresa, xml_factura(duplicados, uuid=uuid_dup, fecha="2027-02-10T10:00:00", folio="9002"))
    filas_dup = conceptos_de(repo, empresa, uuid_dup)
    ids_dup = [f["id"] for f in filas_dup]
    revisar(len(ids_dup) == 4 and ids_dup[0] != ids_dup[1], "el XML con dos conceptos idénticos guarda dos filas distintas")
    clasificar_manual(repo, empresa, uuid_dup, ids_dup[0], cuentas["601-001"])
    clasificar_manual(repo, empresa, uuid_dup, ids_dup[1], cuentas["602-001"])
    cargar_xml(repo, empresa, xml_factura(duplicados, uuid=uuid_dup, fecha="2027-02-10T10:00:00", folio="9002"))
    filas_dup_despues = conceptos_de(repo, empresa, uuid_dup)
    overrides_dup = overrides_de(repo, empresa, uuid_dup)
    revisar([f["id"] for f in filas_dup_despues] == ids_dup, "recargar el mismo XML conserva los ids de los dos conceptos idénticos")
    revisar(overrides_dup.get(ids_dup[0]) == "601-001" and overrides_dup.get(ids_dup[1]) == "602-001", "cada renglón idéntico conserva su propia clasificación manual")

    print("\nError a media carga")
    ids_antes_error = conceptos_de(repo, empresa, uuid_reimp)
    overrides_antes_error = overrides_de(repo, empresa, uuid_reimp)
    estado_antes_error = estado_resultados(repo, empresa)
    impuestos_antes_error = impuestos_de(repo, empresa, uuid_reimp)

    def romper_primero(lote) -> None:
        lote.resultados[0].factura.conceptos[0].descripcion += "\x00"

    try:
        cargar_xml(repo, empresa, xml_factura(cambiado_b, uuid=uuid_reimp), antes_de_guardar=romper_primero)
        fallo_controlado = True
    except Exception:
        fallo_controlado = False
    revisar(fallo_controlado, "un error de base a media carga no tumba el lote completo")
    revisar(conceptos_de(repo, empresa, uuid_reimp) == ids_antes_error, "tras el error a media carga los conceptos conservan sus ids y contenido")
    revisar(impuestos_de(repo, empresa, uuid_reimp) == impuestos_antes_error, "tras el error a media carga el desglose de impuestos queda igual")
    revisar(overrides_de(repo, empresa, uuid_reimp) == overrides_antes_error, "tras el error a media carga las clasificaciones manuales no se pierden")
    revisar(estado_resultados(repo, empresa)["resultado"] == estado_antes_error["resultado"], "tras el error a media carga el estado de resultados no cambia")
    with repo.sesion(empresa) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                "SELECT estado, motivo FROM importacion_archivos ORDER BY id DESC LIMIT 1"
            )
            estado_archivo, motivo_archivo = cursor.fetchone()
    revisar(estado_archivo == "ERROR_BD" and motivo_archivo, "el archivo con error queda marcado ERROR_BD con motivo")

    print("\nAislamiento entre dos empresas al reimportar")
    cuentas_otra = cuentas_de_prueba(repo, otra)
    cargar_xml(
        repo, otra,
        xml_factura(base, uuid=uuid_otra, receptor_rfc="FDM200101AB1", receptor_nombre="FARMACIAS DEL NORTE SA DE CV", fecha="2027-01-15T10:00:00", folio="9003"),
        tenant_rfc="FDM200101AB1",
    )
    ids_otra = conceptos_de(repo, otra, uuid_otra)
    clasificar_manual(repo, otra, uuid_otra, ids_otra[0]["id"], cuentas_otra["601-001"])
    overrides_otra = overrides_de(repo, otra, uuid_otra)
    impuestos_otra = impuestos_de(repo, otra, uuid_otra)
    cargar_xml(repo, empresa, xml_factura(cambiado_b, uuid=uuid_reimp))
    revisar(conceptos_de(repo, otra, uuid_otra) == ids_otra, "reimportar en una empresa no cambia los ids de conceptos de la otra")
    revisar(impuestos_de(repo, otra, uuid_otra) == impuestos_otra, "reimportar en una empresa no cambia el desglose de impuestos de la otra")
    revisar(overrides_de(repo, otra, uuid_otra) == overrides_otra, "reimportar en una empresa no cambia las clasificaciones manuales de la otra")

    print("\nEspacios en la descripción conservan id, clasificación y pregunta")
    uuid_espacios = "18181818-1818-1818-1818-181818181818"
    fecha_espacios = "2027-04-10T10:00:00"
    cargar_xml(repo, empresa, xml_factura([c("Parte 16")], uuid=uuid_espacios, fecha=fecha_espacios, folio="9004"))
    fila_espacios = conceptos_de(repo, empresa, uuid_espacios)
    revisar(len(fila_espacios) == 1, "el XML de prueba de espacios guarda un concepto")
    id_espacios = fila_espacios[0]["id"]
    prep_espacios = preparar(repo, empresa, 2027, 4)
    revisar(prep_espacios["pendientes"] == 1, "el concepto «Parte 16» queda en la cola de dudas antes de clasificarlo")
    with sesion_dict(repo, empresa) as conexion:
        pregunta_espacios = conexion.execute(
            """
            SELECT id FROM preguntas_contables
             WHERE factura_uuid = %s AND item_clave = %s AND estado = 'abierta'
            """,
            (uuid_espacios, str(id_espacios)),
        ).fetchone()
        revisar(pregunta_espacios is not None, "la pregunta abierta de «Parte 16» existe antes de responderla")
        if pregunta_espacios is not None:
            cola_contable.clasificar_manual(
                conexion, empresa, None,
                {
                    "factura_uuid": uuid_espacios,
                    "item_clave": str(id_espacios),
                    "cuenta_id": cuentas["601-001"],
                    "justificacion": "Prueba de espacios en la descripción",
                },
            )
    with sesion_dict(repo, empresa) as conexion:
        pregunta_espacios = conexion.execute(
            """
            SELECT estado, item_clave FROM preguntas_contables
             WHERE factura_uuid = %s AND item_clave = %s
             ORDER BY creada_en DESC LIMIT 1
            """,
            (uuid_espacios, str(id_espacios)),
        ).fetchone()
    overrides_espacios = overrides_de(repo, empresa, uuid_espacios)
    revisar(
        pregunta_espacios is not None and pregunta_espacios["estado"] == "respondida"
        and overrides_espacios == {id_espacios: "601-001"},
        "«Parte 16» queda clasificado a mano y con la pregunta respondida",
    )
    for texto in ("Parte  16", "Parte 16"):
        cargar_xml(repo, empresa, xml_factura([c(texto)], uuid=uuid_espacios, fecha=fecha_espacios, folio="9004"))
        filas_espacios = conceptos_de(repo, empresa, uuid_espacios)
        with sesion_dict(repo, empresa) as conexion:
            pregunta_espacios = conexion.execute(
                """
                SELECT estado, item_clave FROM preguntas_contables
                 WHERE factura_uuid = %s AND item_clave = %s
                 ORDER BY creada_en DESC LIMIT 1
                """,
                (uuid_espacios, str(id_espacios)),
            ).fetchone()
        revisar(
            len(filas_espacios) == 1 and filas_espacios[0]["id"] == id_espacios,
            f"recargar «{texto}» conserva el id del concepto «Parte 16»",
        )
        revisar(
            overrides_de(repo, empresa, uuid_espacios) == overrides_espacios,
            f"recargar «{texto}» conserva la clasificación manual",
        )
        revisar(
            pregunta_espacios is not None and pregunta_espacios["estado"] == "respondida"
            and pregunta_espacios["item_clave"] == str(id_espacios),
            f"recargar «{texto}» conserva la pregunta respondida",
        )

    print("\nDesglose IEPS por ingesta")
    from pruebas_desglose import cfdi_xml, conceptos_ieps
    conceptos_ieps_xml, cabecera_ieps_xml, _ = conceptos_ieps()
    uuid_ieps = "1a1a1a1a-1a1a-4a1a-8a1a-1a1a1a1a1a1a"
    cargar_xml(
        repo, empresa,
        cfdi_xml(conceptos_ieps_xml, subtotal="1000.00", total="1252.80", traslados_cabecera=cabecera_ieps_xml, uuid=uuid_ieps),
        nombre="desglose-ieps.xml",
    )
    impuestos_ieps = impuestos_de(repo, empresa, uuid_ieps)
    revisar(
        len(impuestos_ieps) == 2
        and impuestos_ieps[0]["impuesto"] == "003" and impuestos_ieps[0]["base"] == Decimal("1000")
        and impuestos_ieps[0]["tasa_o_cuota"] == Decimal("0.08") and impuestos_ieps[0]["importe"] == Decimal("80")
        and impuestos_ieps[1]["impuesto"] == "002" and impuestos_ieps[1]["base"] == Decimal("1080")
        and impuestos_ieps[1]["tasa_o_cuota"] == Decimal("0.16") and impuestos_ieps[1]["importe"] == Decimal("172.80"),
        "la ingesta guarda IEPS e IVA con base, tasa e importe tal como vienen",
    )
    with repo.sesion(empresa) as conexion:
        marca_ieps = conexion.execute("SELECT desglose_impuestos FROM facturas WHERE uuid_cfdi = %s", (uuid_ieps,)).fetchone()[0]
    revisar(marca_ieps is True, "la factura con desglose queda marcada con desglose")
    with sesion_dict(repo, empresa) as conexion:
        import iva
        import uuid as uuid_mod
        from datetime import date as _fecha
        factura_ieps = conexion.execute(
            "SELECT id, fecha, total FROM facturas WHERE uuid_cfdi = %s", (uuid_ieps,)
        ).fetchone()
        cuenta_id, extracto_id, mov_id = str(uuid_mod.uuid4()), str(uuid_mod.uuid4()), str(uuid_mod.uuid4())
        conexion.execute(
            "INSERT INTO cuentas_bancarias (id, tenant_id, banco, nombre, cuenta) VALUES (%s, %s, 'BBVA', 'Prueba', '0001')",
            (cuenta_id, str(empresa)),
        )
        conexion.execute(
            "INSERT INTO extractos_bancarios (id, tenant_id, cuenta_id, archivo, sha256, periodo_desde, periodo_hasta) "
            "VALUES (%s, %s, %s, 'pago.csv', %s, %s, %s)",
            (extracto_id, str(empresa), cuenta_id, uuid_mod.uuid4().hex + uuid_mod.uuid4().hex,
             factura_ieps["fecha"], factura_ieps["fecha"]),
        )
        conexion.execute(
            "INSERT INTO movimientos_bancarios (id, tenant_id, cuenta_id, extracto_id, fecha, tipo, importe, moneda, descripcion, referencia, huella) "
            "VALUES (%s, %s, %s, %s, %s, 'cargo', %s, 'MXN', 'PAGO IEPS', 'REF', %s)",
            (mov_id, str(empresa), cuenta_id, extracto_id, factura_ieps["fecha"], factura_ieps["total"],
             uuid_mod.uuid4().hex + uuid_mod.uuid4().hex),
        )
        conexion.execute(
            "INSERT INTO conciliaciones_bancarias (tenant_id, movimiento_id, tipo_objetivo, objetivo_id, origen, importe_objetivo, diferencia) "
            "VALUES (%s, %s, 'factura', %s, 'manual', %s, 0)",
            (str(empresa), mov_id, str(factura_ieps["id"]), factura_ieps["total"]),
        )
        libro_ieps = iva.libro_iva(conexion, empresa, 2026, 11)
    filas_ieps = [f for f in libro_ieps["acreditable"]["filas"] if f["factura_uuid"] == uuid_ieps]
    revisar(
        sum((Decimal(str(f["base"])) for f in filas_ieps), Decimal("0")) == Decimal("1000.00")
        and sum((Decimal(str(f["iva"])) for f in filas_ieps), Decimal("0")) == Decimal("172.80")
        and any(f["origen"] == "concepto" and Decimal(str(f["iva"])) == Decimal("160.00") for f in filas_ieps)
        and any(f["origen"] == "ajuste_cabecera" and Decimal(str(f["iva"])) == Decimal("12.80") for f in filas_ieps),
        "el Libro de IVA no cambia: sigue en 160.00 al 16% más 12.80 de ajuste a revisar",
    )
    cargar_xml(
        repo, empresa,
        cfdi_xml(conceptos_ieps_xml, subtotal="1000.00", total="1252.80", traslados_cabecera=cabecera_ieps_xml, uuid=uuid_ieps),
        nombre="desglose-ieps.xml",
    )
    revisar(impuestos_de(repo, empresa, uuid_ieps) == impuestos_ieps, "recargar el XML de IEPS conserva ids y renglones de impuestos sin duplicar")

    print("\nLote con línea incompleta no aborta la ingesta")
    tmp_incompleto = tempfile.mkdtemp(prefix="auditoria_lote_incompleto_")
    try:
        uuid_lote_a = "2b2b2b2b-2b2b-4b2b-8b2b-2b2b2b2b2b2a"
        uuid_lote_b = "2b2b2b2b-2b2b-4b2b-8b2b-2b2b2b2b2b2b"
        uuid_lote_c = "2b2b2b2b-2b2b-4b2b-8b2b-2b2b2b2b2b2c"
        xml_lote_a = xml_factura([{"descripcion": "Lote correcto A", "importe": "100.00"}], uuid=uuid_lote_a, fecha="2027-01-16T10:00:00", folio="9101")
        xml_lote_b = xml_factura([{"descripcion": "Lote incompleto B", "importe": "100.00"}], uuid=uuid_lote_b, fecha="2027-01-16T10:00:00", folio="9102")
        xml_lote_b = xml_lote_b.replace(b' TasaOCuota="0.160000" Importe="16.00"', b' TasaOCuota="0.160000"', 1)
        xml_lote_c = xml_factura([{"descripcion": "Lote correcto C", "importe": "200.00"}], uuid=uuid_lote_c, fecha="2027-01-16T10:00:00", folio="9103")
        for nombre, contenido in (("a.xml", xml_lote_a), ("b.xml", xml_lote_b), ("c.xml", xml_lote_c)):
            with open(os.path.join(tmp_incompleto, nombre), "wb") as archivo:
                archivo.write(contenido)
        lote_incompleto = cargar(tmp_incompleto, tenant_rfc=RFC_EMPRESA, validar_esquema=False)
        resumen_incompleto = guardar_lote(repo, empresa, lote_incompleto)
        with repo.sesion(empresa) as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM facturas WHERE uuid_cfdi = ANY(%s)",
                    ([uuid_lote_a, uuid_lote_b, uuid_lote_c],),
                )
                guardadas_lote = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT count(*) FROM hallazgos h
                      JOIN auditorias a ON a.id = h.auditoria_id
                      JOIN facturas f ON f.id = a.factura_id
                     WHERE f.uuid_cfdi = %s AND h.codigo = 'FISCAL_IVA_DESGLOSE'
                    """,
                    (uuid_lote_b,),
                )
                hallazgos_lote_b = cursor.fetchone()[0]
        revisar(
            resumen_incompleto["facturas_guardadas"] >= 3 and guardadas_lote == 3,
            "el lote de 3 XML guarda las 3 facturas: la incompleta queda guardada con hallazgo",
        )
        revisar(hallazgos_lote_b >= 1, "la factura con línea Tasa sin Importe guarda el hallazgo FISCAL_IVA_DESGLOSE")
        revisar(
            impuestos_de(repo, empresa, uuid_lote_a) and not impuestos_de(repo, empresa, uuid_lote_b)
            and impuestos_de(repo, empresa, uuid_lote_c),
            "se omite solo la línea incompleta; las facturas correctas guardan su desglose",
        )
    finally:
        shutil.rmtree(tmp_incompleto, ignore_errors=True)

    print("\nLimpieza")
    repo.borrar_empresa(empresa)
    repo.borrar_empresa(otra)
    revisar(contar(repo, None, "facturas") == 0, "al borrar la empresa se van sus facturas")
    revisar(contar(repo, None, "importacion_archivos") == 0, "y sus archivos de importación")

    print()
    if FALLOS:
        print(f"{len(FALLOS)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Ingesta verificada")


if __name__ == "__main__":
    main()
