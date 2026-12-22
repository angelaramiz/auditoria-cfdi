"""Pruebas del parser de CFDI y de la carga de lotes.

Cada caso es un archivo real que llega por correo o por la descarga del SAT.
Corre con: python pruebas_cfdi.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")

from cargador import cargar
from dominio import Contexto, d
from esquemas import estado as estado_esquemas
from gates import auditar
from motor_fiscal import calcular
from parser_cfdi import parsear

AQUI = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(AQUI, "fixtures_cfdi")
DATOS = os.path.join(AQUI, "fixtures_datos.json")
TENANT = "GHA180912Q34"

fallos: list[str] = []


def revisar(condicion: bool, mensaje: str) -> None:
    if condicion:
        print(f"  ok    {mensaje}")
    else:
        print(f"  FALLA {mensaje}")
        fallos.append(mensaje)


def leer(nombre: str) -> bytes:
    with open(os.path.join(FIXTURES, nombre), "rb") as archivo:
        return archivo.read()


def codigos(resultado) -> list[str]:
    return [h.codigo for h in resultado.hallazgos]


def test_factura_valida() -> None:
    print("CFDI válido de contado")
    r = parsear(leer("01_pue_correcta.xml"), "01.xml")

    revisar(r.estado == "ACEPTADO", "sin hallazgos de importación")
    revisar(r.factura.uuid == "11111111-1111-1111-1111-111111111111", "toma el UUID del timbre, no del comprobante")
    revisar(r.factura.total == d("1160.00"), "total 1160")
    revisar(r.factura.iva_trasladado == d("160.00"), "IVA trasladado 160")
    revisar(len(r.factura.conceptos) == 1, "un concepto")
    revisar(r.factura.conceptos[0].cantidad == d("8"), "cantidad 8")
    revisar(r.factura.conceptos[0].tasa_iva == d("0.16"), "tasa 16% leída del XML")
    revisar(r.factura.forma_pago == "03", "forma de pago 03")
    revisar(
        r.factura.uso_cfdi == "G03" and r.factura.exportacion == "01"
        and r.factura.regimen_emisor == "601" and r.factura.regimen_receptor == "601"
        and r.factura.nombre_receptor == "GRUPO HALCON SA DE CV",
        "lee uso de CFDI, exportación, regímenes y nombre del receptor",
    )
    revisar(
        r.factura.conceptos[0].clave_unidad == "E48" and r.factura.conceptos[0].objeto_imp == "02",
        "lee clave de unidad y objeto de impuesto del concepto",
    )
    revisar(r.meta.timbrado and r.meta.fecha_timbrado.startswith("2026-11-20"), "fecha de timbrado registrada")
    revisar(r.factura.hash_xml == r.sha256, "guarda la huella del XML")

    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "el motor recalcula y no encuentra diferencias")
    revisar(totales.total == r.factura.total, "el total calculado iguala al declarado")


def test_esquema_oficial() -> None:
    print("Validación contra el XSD del SAT")
    disponibles = estado_esquemas()
    if not all(valor == "ok" for valor in disponibles.values()):
        revisar(False, "faltan esquemas: corre python esquemas.py")
        return

    r = parsear(leer("01_pue_correcta.xml"), "01.xml")
    revisar(r.esquema is not None and r.esquema.nucleo_valido is True, "el CFDI correcto cumple el esquema")
    revisar("TimbreFiscalDigital" in r.esquema.complementos, "el timbre se valida por separado")

    r2 = parsear(leer("02_iva_tasa_invalida.xml"), "02.xml")
    revisar(
        r2.esquema is not None and r2.esquema.nucleo_valido is True,
        "el XSD no detecta una tasa de IVA de 15%: eso es regla de negocio",
    )

    r13 = parsear(leer("13_sin_conceptos.xml"), "13.xml")
    revisar(r13.esquema.valido is False, "el XSD sí detecta que falta el nodo Conceptos")
    revisar("XML_XSD" in codigos(r13), "el error de esquema se reporta como bloqueo")


def test_tasa_invalida() -> None:
    print("Tasa de IVA fuera de catálogo")
    r = parsear(leer("02_iva_tasa_invalida.xml"), "02.xml")
    revisar(r.estado == "ACEPTADO", "el archivo está bien formado y se importa")

    _, hallazgos = calcular(r.factura)
    revisar(any(h.codigo == "FISCAL_TASA_INVALIDA" for h in hallazgos), "el motor marca la tasa de 15%")


def test_exento() -> None:
    print("Concepto exento")
    r = parsear(leer("03_exento.xml"), "03.xml")
    concepto = r.factura.conceptos[0]
    revisar(concepto.iva_exento is True, "marca el concepto como exento")
    revisar(concepto.tasa_iva == Decimal("0"), "tasa cero")
    _, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "exento no genera IVA ni diferencias")


def test_retenciones() -> None:
    print("Retenciones de honorarios")
    r = parsear(leer("04_retenciones_honorarios.xml"), "04.xml")
    revisar(r.factura.iva_retenido == d("1066.67"), "lee la retención de IVA")
    revisar(r.factura.isr_retenido == d("1000.00"), "lee la retención de ISR")
    revisar(r.factura.total == d("9533.33"), "total con retenciones")
    revisar(r.factura.regimen_emisor == "612" and r.factura.regimen_receptor == "601", "lee los regímenes del emisor y del receptor")
    revisar(r.factura.conceptos[0].retenciones == [], "sin retenciones por concepto la lista queda vacía")

    totales, hallazgos = calcular(r.factura)
    revisar(not hallazgos, "el recálculo cuadra con retenciones y valida 10% de ISR y 2/3 de IVA")
    revisar(totales.total == d("9533.33"), "el motor llega al mismo total")


def test_retenciones_honorarios_fixtures() -> None:
    print("Retenciones de honorarios: recálculo y validación (ISR e IVA)")
    from dominio import Contexto

    carpeta = os.path.join(AQUI, "fixtures_retenciones")

    def leer_ret(nombre: str):
        with open(os.path.join(carpeta, nombre), "rb") as archivo:
            return parsear(archivo.read(), nombre)

    def g3(resultado):
        auditoria = auditar(resultado.factura, Contexto())
        gate = next(g for g in auditoria.gates if g.codigo == "G3")
        return auditoria, gate

    r = leer_ret("01_honorarios_612_correcto.xml")
    revisar(r.estado == "ACEPTADO", "el XML de honorarios 612 válido se acepta en la importación")
    auditoria, gate = g3(r)
    revisar(gate.estado == "PASA" and not gate.hallazgos, "honorarios 612 con 10% de ISR y 2/3 de IVA pasan G3 sin hallazgos")

    r = leer_ret("02_isr_cinco_porciento.xml")
    auditoria, gate = g3(r)
    por_codigo = {h.codigo: h for h in gate.hallazgos}
    revisar(gate.estado == "FALLA" and auditoria.estado == "EXCEPCION", "ISR retenido al 5% hace fallar G3")
    revisar(
        "FISCAL_RET_ISR_TASA" in por_codigo and por_codigo["FISCAL_RET_ISR_TASA"].esperado == "10%"
        and por_codigo["FISCAL_RET_ISR_TASA"].encontrado == "5%",
        "la tasa de ISR incorrecta se reporta con evidencia 10% vs 5%",
    )
    revisar(
        "FISCAL_RET_ISR_IMPORTE" in por_codigo and por_codigo["FISCAL_RET_ISR_IMPORTE"].esperado == "$1,000.00"
        and por_codigo["FISCAL_RET_ISR_IMPORTE"].encontrado == "$500.00",
        "el importe de ISR incorrecto se reporta con evidencia $1,000.00 vs $500.00",
    )

    r = leer_ret("03_iva_ocho_porciento.xml")
    auditoria, gate = g3(r)
    por_codigo = {h.codigo: h for h in gate.hallazgos}
    revisar(gate.estado == "FALLA" and auditoria.estado == "EXCEPCION", "IVA retenido al 8% de la base hace fallar G3")
    revisar(
        "FISCAL_RET_IVA_TASA" in por_codigo and por_codigo["FISCAL_RET_IVA_TASA"].esperado == "10.6667%"
        and por_codigo["FISCAL_RET_IVA_TASA"].encontrado == "8%",
        "la tasa de IVA incorrecta se reporta con evidencia 10.6667% vs 8%",
    )
    revisar(
        "FISCAL_RET_IVA_IMPORTE" in por_codigo and por_codigo["FISCAL_RET_IVA_IMPORTE"].esperado == "$1,066.67"
        and por_codigo["FISCAL_RET_IVA_IMPORTE"].encontrado == "$800.00",
        "el importe de IVA incorrecto se reporta con evidencia $1,066.67 vs $800.00",
    )
    revisar("FISCAL_RET_ISR_TASA" not in por_codigo and "FISCAL_RET_ISR_IMPORTE" not in por_codigo, "el ISR correcto no se marca")

    r = leer_ret("04_retenciones_omitidas.xml")
    auditoria, gate = g3(r)
    por_codigo = {h.codigo: h for h in gate.hallazgos}
    revisar(gate.estado == "FALLA" and auditoria.estado == "EXCEPCION", "honorarios sin retenciones no pasan como LISTO")
    revisar(
        "FISCAL_RET_OMITIDA_ISR" in por_codigo and "FISCAL_RET_OMITIDA_IVA" in por_codigo,
        "se detectan la retención de ISR y la de IVA omitidas",
    )
    revisar(
        por_codigo["FISCAL_RET_OMITIDA_ISR"].gravedad == "BLOQUEO"
        and por_codigo["FISCAL_RET_OMITIDA_ISR"].causante == "proveedor"
        and "sustitución" in por_codigo["FISCAL_RET_OMITIDA_ISR"].accion,
        "la omisión es bloqueo del proveedor y pide sustituir el CFDI",
    )

    r = leer_ret("05_frontera_iva_8_correcto.xml")
    _, gate = g3(r)
    revisar(gate.estado == "PASA" and not gate.hallazgos, "honorarios en frontera (IVA 8%): retención de IVA de 2/3 = 533.33 correcta")

    r = leer_ret("06_resico_626_correcto.xml")
    _, gate = g3(r)
    revisar(gate.estado == "PASA" and not gate.hallazgos, "RESICO 626 con retención de ISR de 1.25% pasa sin falsos positivos")

    r = leer_ret("07_retenciones_por_concepto_correctas.xml")
    revisar(
        len(r.factura.conceptos[0].retenciones) == 2
        and r.factura.conceptos[0].isr_retenido == d("1000.00")
        and r.factura.conceptos[0].iva_retenido == d("1066.67")
        and r.factura.conceptos[0].retencion("ISR")[0].tasa == d("0.10"),
        "lee las retenciones por concepto con su tasa e importe",
    )
    _, gate = g3(r)
    revisar(gate.estado == "PASA" and not gate.hallazgos, "las retenciones por concepto que suman la cabecera pasan G3")

    r = leer_ret("08_concepto_no_cuadra_cabecera.xml")
    _, gate = g3(r)
    por_codigo = {h.codigo: h for h in gate.hallazgos}
    revisar(gate.estado == "FALLA", "el desglose por concepto que no suma la cabecera hace fallar G3")
    revisar(
        "FISCAL_RET_CABECERA" in por_codigo and por_codigo["FISCAL_RET_CABECERA"].esperado == "$1,000.00"
        and por_codigo["FISCAL_RET_CABECERA"].encontrado == "$900.00",
        "el descuadre entre concepto y cabecera se reporta con evidencia $1,000.00 vs $900.00",
    )

    r = leer_ret("09_pm_sin_retencion.xml")
    _, gate = g3(r)
    revisar(gate.estado == "PASA" and not gate.hallazgos, "persona moral a persona moral sin retenciones pasa sin falsos positivos")

    r = leer_ret("10_honorarios_sin_regimen_profesional.xml")
    _, gate = g3(r)
    por_codigo = {h.codigo: h for h in gate.hallazgos}
    revisar(
        "FISCAL_RET_OMITIDA_ISR" in por_codigo and por_codigo["FISCAL_RET_OMITIDA_ISR"].gravedad == "ALERTA",
        "fuera de los regímenes profesionales la omisión se avisa como ALERTA",
    )
    revisar(
        "FISCAL_RET_OMITIDA_IVA" in por_codigo and por_codigo["FISCAL_RET_OMITIDA_IVA"].gravedad == "ALERTA",
        "la omisión de IVA fuera de regímenes profesionales también es ALERTA",
    )


def test_tipo_cambio() -> None:
    print("Moneda extranjera sin tipo de cambio")
    r = parsear(leer("05_usd_sin_tipo_cambio.xml"), "05.xml")
    revisar("XML_TIPO_CAMBIO" in codigos(r), "bloquea en la importación")
    revisar(r.estado == "BLOQUEADO", "el archivo queda bloqueado")


def test_nota_credito() -> None:
    print("Nota de crédito sin documento de origen")
    r = parsear(leer("06_nota_credito_sin_relacion.xml"), "06.xml")
    revisar(r.factura.tipo == "E", "lee el tipo egreso")
    revisar(r.factura.uuid_relacionado is None, "no inventa un UUID relacionado")

    revision = auditar(r.factura, Contexto())
    revisar(
        any(h.codigo == "FISCAL_NOTA_SIN_ORIGEN" for h in revision.hallazgos),
        "el motor pide el CFDI relacionado",
    )
    revisar(
        not any(h.codigo == "CONC_SIN_OC" for h in revision.hallazgos),
        "una nota de crédito no exige orden de compra",
    )


def test_sin_timbre() -> None:
    print("CFDI sin timbre")
    r = parsear(leer("07_sin_timbre.xml"), "07.xml")
    revisar("XML_SIN_TIMBRE" in codigos(r), "detecta que no está timbrado")
    revisar(r.factura.uuid == "", "no inventa UUID")
    revisar(r.estado == "BLOQUEADO", "queda bloqueado para contabilizar")


def test_complemento_de_pago() -> None:
    print("Complemento de pago")
    r = parsear(leer("08_rep_pago.xml"), "08.xml")
    revisar(r.factura is None, "un CFDI de pago no se trata como factura de gasto")
    revisar(len(r.complementos) == 1, "lee un complemento")

    rep = r.complementos[0]
    revisar(rep.uuid == "88888888-8888-8888-8888-888888888888", "UUID del complemento")
    revisar(rep.monto_total_pagos == d("10000.00"), "toma el monto de Totales")
    revisar(len(rep.doctos) == 1, "un documento relacionado")
    revisar(rep.doctos[0].uuid.startswith("99999999"), "apunta a la factura PPD")
    revisar(rep.doctos[0].saldo_insoluto == d("13200.00"), "saldo insoluto declarado")

    factura = parsear(leer("09_ppd_factura.xml"), "09.xml").factura
    revisar(factura.metodo_pago == "PPD", "la factura padre es PPD")
    revisar(factura.forma_pago == "99", "sin FormaPago, PPD equivale a por definir")


def test_rep_multipago_moneda_mixta() -> None:
    print("REP con dos pagos en monedas distintas")
    texto = leer("08_rep_pago.xml").decode("utf-8")
    inicio = texto.index("<pago20:Pago ")
    fin = texto.index("</pago20:Pago>") + len("</pago20:Pago>")
    primero = texto[inicio:fin]
    segundo = primero.replace('MonedaP="MXN"', 'MonedaP="USD"').replace('TipoCambioP="1"', 'TipoCambioP="18.50"')
    mixto = (texto[:fin] + "\n      " + segundo + texto[fin:]).encode("utf-8")
    r = parsear(mixto, "rep_mixto.xml")
    codigos = [h.codigo for h in r.hallazgos]
    revisar("XML_REP_MULTIPAGO_MIXTO" in codigos, "varios pagos con distinta moneda o tipo de cambio bloquean")
    revisar(r.estado == "BLOQUEADO", "el REP con pagos mixtos queda bloqueado, no se consolida a ciegas")


def test_rep_saldo_mal() -> None:
    print("Lote con complemento mal calculado")
    ctx = cargar(FIXTURES, tenant_rfc=TENANT).contexto()
    factura = ctx.facturas_por_uuid["cccccccc-cccc-cccc-cccc-cccccccccccc"]
    revision = auditar(factura, ctx)

    revisar(revision.estado == "EXCEPCION", "la factura no pasa")
    revisar(
        any(h.codigo == "REP_SALDO_INSOLUTO" for h in revision.hallazgos),
        "detecta el saldo insoluto mal calculado en el XML",
    )


def test_receptor_ajeno() -> None:
    print("Factura a nombre de otra empresa")
    con_tenant = parsear(leer("10_otro_receptor.xml"), "10.xml", tenant_rfc=TENANT)
    revisar("XML_RECEPTOR_AJENO" in codigos(con_tenant), "bloquea si el receptor no es la empresa")

    sin_tenant = parsear(leer("10_otro_receptor.xml"), "10.xml")
    revisar("XML_RECEPTOR_AJENO" not in codigos(sin_tenant), "sin RFC de la empresa no lo puede saber")


def test_archivo_peligroso() -> None:
    print("XML con entidad externa")
    r = parsear(leer("11_entidad_externa.xml"), "11.xml")
    revisar(r.estado == "RECHAZADO", "rechaza el archivo")
    revisar("XML_ENTIDAD_PROHIBIDA" in codigos(r), "reporta la entidad externa")
    revisar(r.factura is None, "no interpreta el contenido de la entidad")


def test_archivo_roto() -> None:
    print("XML mal formado")
    r = parsear(leer("12_mal_formado.xml"), "12.xml")
    revisar(r.estado == "RECHAZADO", "rechaza el archivo sin lanzar excepción")
    revisar("XML_MAL_FORMADO" in codigos(r), "explica por qué")

    r_vacio = parsear(b"", "vacio.xml")
    revisar(r_vacio.estado == "RECHAZADO", "un archivo vacío también se reporta")

    r_peso = parsear(b"<a>" + b"x" * (21 * 1024 * 1024) + b"</a>", "grande.xml")
    revisar("XML_DEMASIADO_GRANDE" in codigos(r_peso), "corta los archivos de más de 20 MB")


def test_sin_conceptos() -> None:
    print("Factura sin conceptos")
    r = parsear(leer("13_sin_conceptos.xml"), "13.xml")
    revisar(r.estado == "BLOQUEADO", "queda bloqueada")

    totales, hallazgos = calcular(r.factura)
    revisar(any(h.codigo == "FISCAL_SIN_CONCEPTOS" for h in hallazgos), "el motor no puede recalcular")


def test_catalogo_desactualizado() -> None:
    print("Clave de producto fuera del catálogo local")
    r = parsear(leer("16_clave_fuera_catalogo.xml"), "16.xml")
    revisar(r.estado == "OBSERVADO", "se avisa, no se bloquea")
    revisar("XML_XSD_CATALOGO" in codigos(r), "identifica que el problema es de catálogo")
    revisar("XML_XSD" not in codigos(r), "no lo trata como XML inválido")
    revisar(len(r.hallazgos[0].mensaje) < 400, "el mensaje no arrastra el catálogo completo")


def test_lote_completo() -> None:
    print("Lote completo")
    lote = cargar(FIXTURES, tenant_rfc=TENANT)
    resumen = lote.resumen

    revisar(resumen["archivos"] == 16, f"lee los 16 archivos (leyó {resumen['archivos']})")
    revisar(resumen["rechazados"] == 2, "dos archivos ilegibles")
    revisar(resumen["bloqueados"] == 4, f"cuatro bloqueados (fueron {resumen['bloqueados']})")
    revisar(resumen["observados"] == 1, "una factura con clave fuera de catálogo queda observada")

    ctx = lote.contexto()
    revisar(
        len(ctx.facturas_por_uuid) == 11,
        f"once facturas con UUID al contexto; la sin timbre no tiene identidad (fueron {len(ctx.facturas_por_uuid)})",
    )
    revisar(len(ctx.complementos) == 2, "dos complementos de pago al contexto")


def test_duplicados() -> None:
    print("Duplicados y sustituciones")
    with tempfile.TemporaryDirectory() as carpeta:
        original = leer("01_pue_correcta.xml")
        with open(os.path.join(carpeta, "a.xml"), "wb") as archivo:
            archivo.write(original)
        with open(os.path.join(carpeta, "b.xml"), "wb") as archivo:
            archivo.write(original)

        lote = cargar(carpeta)
        revisar(lote.resumen["archivos"] == 2, "lee los dos archivos")
        revisar(lote.resumen["descartados"] == 1, "descarta la copia exacta")
        revisar(len(lote.contexto().facturas_por_uuid) == 1, "toma una sola vez la factura")

    with tempfile.TemporaryDirectory() as carpeta:
        original = leer("01_pue_correcta.xml").decode("utf-8")
        cambiada = (
            original.replace('Total="1160.00"', 'Total="999.00"')
            .replace('FechaTimbrado="2026-11-20T10:16:00"', 'FechaTimbrado="2026-11-27T10:16:00"')
        )
        with open(os.path.join(carpeta, "vieja.xml"), "w", encoding="utf-8") as archivo:
            archivo.write(original)
        with open(os.path.join(carpeta, "nueva.xml"), "w", encoding="utf-8") as archivo:
            archivo.write(cambiada)

        lote = cargar(carpeta)
        vigente = [r for r in lote.resultados if not r.descartado]
        revisar(len(vigente) == 1, "queda una sola versión vigente")
        revisar(vigente[0].factura.total == d("999.00"), "conserva el timbre más reciente")
        revisar(
            any("XML_DUPLICADO_DISTINTO" in codigos(r) for r in lote.resultados),
            "avisa que el mismo UUID llega con otro contenido",
        )


def test_zip() -> None:
    print("Lote en ZIP")
    with tempfile.TemporaryDirectory() as carpeta:
        destino = os.path.join(carpeta, "lote.zip")
        with zipfile.ZipFile(destino, "w") as paquete:
            for nombre in ("01_pue_correcta.xml", "02_iva_tasa_invalida.xml"):
                paquete.writestr(nombre, leer(nombre))
            paquete.writestr("../fuera.xml", leer("01_pue_correcta.xml"))
            paquete.writestr("notas.txt", "no es un cfdi")

        lote = cargar(destino)
        revisar(lote.resumen["archivos"] == 2, "lee solo los XML del paquete")
        revisar(len(lote.omitidos) == 2, "reporta lo que ignoró")
        revisar(
            any("fuera del paquete" in motivo for motivo in lote.omitidos),
            "rechaza la ruta que intenta salir del ZIP",
        )


def test_auditoria_completa() -> None:
    print("Auditoría del lote con OC y pagos")
    import json

    from cfdi import _aplicar_datos

    with open(DATOS, encoding="utf-8") as archivo:
        datos = json.load(archivo)

    lote = cargar(FIXTURES, tenant_rfc=TENANT)
    ctx = _aplicar_datos(lote.contexto(), datos)

    listas = {
        uuid: auditar(factura, ctx).estado
        for uuid, factura in ctx.facturas_por_uuid.items()
        if uuid[0] in "123469ac"
    }
    revisar(listas.get("11111111-1111-1111-1111-111111111111") == "LISTO", "la factura correcta pasa")
    revisar(listas.get("44444444-4444-4444-4444-444444444444") == "LISTO", "honorarios con retenciones pasa")
    revisar(listas.get("99999999-9999-9999-9999-999999999999") == "LISTO", "PPD con complemento correcto pasa")
    revisar(listas.get("cccccccc-cccc-cccc-cccc-cccccccccccc") == "EXCEPCION", "PPD con saldo mal, excepción")


if __name__ == "__main__":
    print("Pruebas del parser de CFDI\n")
    test_factura_valida()
    test_esquema_oficial()
    test_tasa_invalida()
    test_exento()
    test_retenciones()
    test_retenciones_honorarios_fixtures()
    test_tipo_cambio()
    test_nota_credito()
    test_sin_timbre()
    test_complemento_de_pago()
    test_rep_multipago_moneda_mixta()
    test_rep_saldo_mal()
    test_receptor_ajeno()
    test_archivo_peligroso()
    test_archivo_roto()
    test_sin_conceptos()
    test_catalogo_desactualizado()
    test_lote_completo()
    test_duplicados()
    test_zip()
    test_auditoria_completa()

    print()
    if fallos:
        print(f"{len(fallos)} prueba(s) fallaron")
        raise SystemExit(1)
    print("Todas las pruebas del parser pasaron")
