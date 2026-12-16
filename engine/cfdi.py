"""Consola del parser: revisa un lote de CFDI como lo haría el fiscalista.

    python cfdi.py fixtures_cfdi
    python cfdi.py descarga_sat.zip --tenant GHA180912Q34
    python cfdi.py lote/ --auditar
    python cfdi.py lote/ --auditar --setup setup.json
    python cfdi.py lote/ --json
    python cfdi.py lote/ --ia --auditar

Sin `--auditar` solo se lee y se valida el XML. Con `--auditar` se corre la
cadena de seis puertas sobre lo que sí se pudo leer.

`--ia` permite leer con un modelo de visión las facturas que ningún parser
puede leer: PDF escaneado y fotos. Está apagado por omisión porque manda el
documento a un proveedor externo; el XML y el PDF con texto nunca salen.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date

from cargador import cargar
from configuracion import Setup, cargar_setup
from dominio import Cotizacion, Pago, d
from esquemas import estado as estado_esquemas
from gates import auditar
from motor_fiscal import m


def _recortar(texto: str, ancho: int) -> str:
    texto = " ".join((texto or "").split())
    return texto if len(texto) <= ancho else texto[: ancho - 1] + "…"


def _datos(ruta: str) -> dict:
    with open(ruta, encoding="utf-8") as archivo:
        return json.load(archivo)


def _aplicar_datos(ctx, datos: dict):
    """Suma al contexto lo que no viene en el XML: OC y pagos."""
    for fila in datos.get("cotizaciones", []):
        ctx.cotizaciones[fila["uuid"]] = Cotizacion(
            folio=fila.get("folio", ""),
            rfc_proveedor=fila.get("rfc_proveedor", ""),
            monto=d(fila["monto"]),
            aprobada=bool(fila.get("aprobada", True)),
            moneda=fila.get("moneda", "MXN"),
            tipo_cambio=d(fila.get("tipo_cambio", "1")),
        )
    for fila in datos.get("pagos", []):
        ctx.pagos.append(
            Pago(
                uuid_factura=fila["uuid"],
                monto=d(fila["monto"]),
                fecha=date.fromisoformat(fila["fecha"]),
                referencia=fila.get("referencia", ""),
                moneda=fila.get("moneda", "MXN"),
                tipo_cambio=d(fila.get("tipo_cambio", "1")),
            )
        )
    return ctx


FUENTES = {"xml": "XML", "pdf": "PDF", "excel": "XLSX", "csv": "CSV"}


def _tabla(lote, con_auditoria: bool, contexto, setup: Setup | None = None) -> dict[str, object]:
    auditorias = {}
    print(f"{'ARCHIVO':<30}{'FUENTE':<7}{'ESTADO':<12}{'TIPO':<6}{'UUID':<10}{'EMISOR':<24}{'TOTAL':>13}")
    print("-" * 102)

    omitidas = 0
    for resultado in lote.resultados:
        factura = resultado.factura
        if factura is not None:
            uuid = factura.uuid
            emisor = factura.nombre_emisor
            total = m(factura.total)
        else:
            uuid = resultado.meta.uuid
            emisor = resultado.meta.nombre_emisor or "(sin emisor legible)"
            pagado = sum(
                (docto.imp_pagado for comp in resultado.complementos for docto in comp.doctos),
                d("0"),
            )
            total = m(pagado) if pagado else "-"

        estado = "DESCARTADO" if resultado.descartado else resultado.estado
        tipo = resultado.meta.tipo or "-"
        fuente = FUENTES.get(resultado.meta.origen, resultado.meta.origen or "-")
        print(
            f"{_recortar(resultado.nombre, 29):<30}{fuente:<7}{estado:<12}{tipo:<6}"
            f"{(uuid[:8] if uuid else '-'):<10}{_recortar(emisor, 23):<24}{total:>13}"
        )

        if con_auditoria and factura and factura.uuid and not resultado.descartado:
            if resultado.estado in ("ACEPTADO", "OBSERVADO"):
                auditorias[factura.uuid] = auditar(factura, contexto, setup=setup)
            else:
                omitidas += 1

    if con_auditoria and omitidas:
        print(f"\n  {omitidas} factura(s) no llegan a auditoría: el XML se bloquea antes.")

    return auditorias


def _hallazgos(lote) -> None:
    con_problema = [r for r in lote.resultados if r.hallazgos]
    if not con_problema:
        return

    print("\nHALLAZGOS DE IMPORTACIÓN")
    for resultado in con_problema:
        print(f"\n  {resultado.nombre}")
        for hallazgo in resultado.hallazgos:
            print(f"    [{hallazgo.gravedad}] {hallazgo.codigo}: {hallazgo.mensaje}")
            if hallazgo.gravedad == "BLOQUEO":
                print(f"       esperado: {hallazgo.esperado} | encontrado: {hallazgo.encontrado}")
                print(f"       causante: {hallazgo.causante} | acción: {hallazgo.accion or '-'}")


def _auditoria(lote, auditorias: dict) -> None:
    if not auditorias:
        return
    print("\nAUDITORÍA FISCAL (seis puertas)")
    for uuid, revision in auditorias.items():
        marca = "OK " if revision.estado == "LISTO" else "EXC"
        gates = " ".join(f"{g.codigo}:{g.estado[0]}" for g in revision.gates)
        print(f"  {marca} {uuid[:8]}  {m(revision.total):>12}  {revision.cuenta or '-':<30} {gates}")
        if revision.estado != "LISTO":
            for hallazgo in revision.bloqueos:
                print(f"       [{hallazgo.gravedad}] {hallazgo.codigo}: {hallazgo.mensaje}")

    listos = sum(1 for a in auditorias.values() if a.estado == "LISTO")
    print(f"\n  {listos} de {len(auditorias)} facturas pasan todas las puertas")


def _resumen(lote, auditorias: dict) -> None:
    resumen = lote.resumen
    print("\nRESUMEN")
    for nombre, valor in resumen.items():
        print(f"  {nombre:<12}{valor:>5}")

    codigos = Counter(
        h.codigo
        for resultado in lote.resultados
        for h in resultado.hallazgos
        if h.gravedad == "BLOQUEO"
    )
    if codigos:
        print("\n  bloqueos por código")
        for codigo, veces in codigos.most_common():
            print(f"    {codigo:<28}{veces:>4}")

    if lote.omitidos:
        print("\n  archivos omitidos")
        for motivo in lote.omitidos[:10]:
            print(f"    {motivo}")
        if len(lote.omitidos) > 10:
            print(f"    ... y {len(lote.omitidos) - 10} más")

    esquemas = estado_esquemas()
    ok = sum(1 for valor in esquemas.values() if valor in ("ok", "caché"))
    print(f"\n  esquemas del SAT: {ok}/{len(esquemas)} verificados")
    for nombre, valor in esquemas.items():
        if valor != "ok":
            print(f"    {valor}: {nombre}")


def _json(lote, auditorias: dict) -> None:
    salida = {
        "origen": lote.origen,
        "resumen": lote.resumen,
        "archivos": [
            {
                "nombre": r.nombre,
                "sha256": r.sha256,
                "estado": r.estado,
                "descartado": r.descartado,
                "uuid": r.factura.uuid if r.factura else None,
                "total": str(r.factura.total) if r.factura else None,
                "meta": {
                    "version": r.meta.version,
                    "tipo": r.meta.tipo,
                    "timbrado": r.meta.timbrado,
                    "complementos": r.meta.complementos,
                    "origen": r.meta.origen,
                    "confianza": r.meta.confianza,
                },
                "xsd": None
                if r.esquema is None
                else {
                    "disponible": r.esquema.disponible,
                    "nucleo": r.esquema.nucleo_valido,
                    "errores": r.esquema.errores,
                    "complementos": r.esquema.complementos,
                },
                "hallazgos": [
                    {
                        "codigo": h.codigo,
                        "gravedad": h.gravedad,
                        "mensaje": h.mensaje,
                        "esperado": h.esperado,
                        "encontrado": h.encontrado,
                        "causante": h.causante,
                        "accion": h.accion,
                    }
                    for h in r.hallazgos
                ],
            }
            for r in lote.resultados
        ],
        "auditorias": {
            uuid: {
                "estado": a.estado,
                "cuenta": a.cuenta,
                "total": str(a.total),
                "gates": {g.codigo: g.estado for g in a.gates},
            }
            for uuid, a in auditorias.items()
        },
    }
    print(json.dumps(salida, ensure_ascii=False, indent=2))


CON_VALOR = ("--tenant", "--datos", "--guardar", "--setup")


def _argumentos(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """Separa rutas de banderas. Sin esto, `--tenant RFC` se toma como ruta."""
    libres: list[str] = []
    valores: dict[str, str] = {}
    indice = 0
    while indice < len(argv):
        actual = argv[indice]
        if actual in CON_VALOR:
            if indice + 1 < len(argv):
                valores[actual] = argv[indice + 1]
            indice += 2
            continue
        if actual.startswith("-"):
            indice += 1
            continue
        libres.append(actual)
        indice += 1
    return libres, valores


def main(argv: list[str]) -> int:
    libres, opciones = _argumentos(argv)
    ruta = libres[0] if libres else "."

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    tenant = opciones.get("--tenant")
    datos: dict = {}
    if "--datos" in opciones:
        datos = _datos(opciones["--datos"])

    try:
        setup = cargar_setup(opciones["--setup"]) if "--setup" in opciones else Setup()
    except (OSError, ValueError) as exc:
        print(f"SETUP INVALIDO: {exc}")
        return 2

    if "--ia" in argv:
        from lector import destino_por_omision, es_destino_local

        destino = destino_por_omision()
        if es_destino_local(destino):
            print(
                f"IA LOCAL  los escaneos y fotos se leen en {destino}; no salen de este equipo.",
                file=sys.stderr,
            )
        else:
            print(
                f"AVISO IA EXTERNA  los escaneos y fotos se envían a {destino}.",
                file=sys.stderr,
            )
            print(
                "  Para confidencialidad estricta, configure OPENCODE_BASE_URL a un modelo local.",
                file=sys.stderr,
            )

    lote = cargar(
        ruta,
        tenant_rfc=tenant,
        estatus_por_uuid=datos.get("estatus"),
        validar_esquema="--sin-xsd" not in argv,
        usar_ia="--ia" in argv,
    )
    contexto = _aplicar_datos(lote.contexto(), datos)

    auditorias = {}
    if "--json" in argv:
        auditorias = {
            r.factura.uuid: auditar(r.factura, contexto, setup=setup)
            for r in lote.resultados
            if r.factura and r.factura.uuid and not r.descartado
            and r.estado in ("ACEPTADO", "OBSERVADO")
        }
        _json(lote, auditorias)
        return 0 if lote.contar("RECHAZADO") == 0 and lote.contar("BLOQUEADO") == 0 else 1

    print(f"LOTE  {lote.origen}")
    print()
    auditorias = _tabla(lote, "--auditar" in argv, contexto, setup)
    _hallazgos(lote)
    if auditorias:
        _auditoria(lote, auditorias)
    _resumen(lote, auditorias)

    if "--guardar" in opciones:
        # Importación diferida: la base solo hace falta si se va a guardar.
        from ingesta import guardar_lote
        from repositorio import Repositorio

        guardado = guardar_lote(Repositorio(), opciones["--guardar"], lote)
        print(
            f"\nGUARDADO  importación {str(guardado['importacion_id'])[:8]}  "
            f"{guardado['facturas_guardadas']} facturas  "
            f"{guardado['conceptos_guardados']} conceptos  "
            f"{guardado['complementos_guardados']} complementos"
        )

    if not lote.resultados:
        print("\nNo se encontró ningún documento para revisar (XML, PDF, Excel o CSV).")
        return 2

    return 0 if lote.contar("RECHAZADO") == 0 and lote.contar("BLOQUEADO") == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
