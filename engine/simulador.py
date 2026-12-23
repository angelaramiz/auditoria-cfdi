"""Simulador de facturas con defectos conocidos para probar al auditor.

Un auditor que nunca se equivoca no existe; uno que no se puede medir tampoco
sirve. Este módulo arma un tablero de casos:

- Facturas correctas (controles) que deben salir LISTAS y sin un solo hallazgo.
  Si el auditor inventa un bloqueo ahí, es falso positivo.
- Facturas con un defecto deliberado, cada una con la lista exacta de
  hallazgos que el auditor debe producir. Si falta uno, es un falso negativo.

La corrida base tiene 47 casos (43 originales y 4 de IVA del manifiesto
v0.4) y su verdad esperada está escrita a mano, caso por caso, no calculada
por el auditor. Además, ``--semilla N`` pide una
variante reproducible (otras facturas, montos y cantidad de casos) armada con
recetas de verdad explícita en ``simulador_semillas.py``.

Cada hallazgo se convierte en un aviso al responsable que puede resolverlo
(proveedor, compras y tesorería, fiscalista, sistema) y se comprueba que
llegue una sola vez, a la persona correcta y con el texto completo.

Además de los códigos de hallazgo, los casos de conciliación declaran la
evidencia numérica exacta que debe sustentarlos (diferencia, tolerancia,
pagado contra REP). La política de moneda, tipos de cambio y tolerancias se
pasa en un Setup por caso, igual que en producción.

Corre con: python simulador.py [--semilla N] [--json salida.json]
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from actores import Aviso, Bandeja, avisos_de, verificar_avisos
from conciliacion import ResultadoConciliacion, conciliar_detalle
from dominio import d
from gates import Auditoria, auditar
from simulador_base import (
    SETUP_CENTAVOS,
    SETUP_DIVISAS_DOCUMENTO,
    SETUP_DIVISAS_FIJAS,
    SETUP_MATERIALES,
    SETUP_SIN_USD,
    SETUP_SOLO_SERVICIOS,
    Caso,
    _concepto,
    _contexto,
    _factura,
    _rep,
    _uuid,
    resumen_setup,
)
from simulador_conciliacion import construir_casos_conciliacion
from simulador_expedientes import exportar_expedientes
from simulador_semillas import construir_casos_semilla


# --- los casos base ----------------------------------------------------------
def _construir_casos_base() -> list[Caso]:
    """Controles y defectos de integridad, vigencia, fiscal, REP y contable."""
    casos: list[Caso] = []

    # Controles: facturas limpias que deben pasar sin ruido.
    f = _factura(_uuid(1), _concepto())
    casos.append(Caso("C01", "Servicio con OC y pago", "control", f, _contexto(f), "LISTO", ()))

    f = _factura(
        _uuid(2),
        _concepto(clave="80111600", descripcion="Honorarios profesionales"),
        iva_retenido=d("106.67"),
        isr_retenido=d("100.00"),
        total=d("953.33"),
    )
    casos.append(Caso("C02", "Honorarios con retenciones", "control", f, _contexto(f), "LISTO", ()))

    f = _factura(_uuid(3), _concepto(tasa="0", exento=True))
    casos.append(Caso("C03", "Servicio exento de IVA", "control", f, _contexto(f), "LISTO", ()))

    f = _factura(
        _uuid(4),
        _concepto(),
        tipo="E",
        uuid_relacionado="00000000-0000-4000-8000-000000000099",
    )
    casos.append(Caso("C04", "Nota de crédito con origen", "control", f, _contexto(f, oc=None, pago=None), "LISTO", ()))

    # IVA 1A, 1B, 1C y 4 (plan de IVA, manifiesto v0.4): regresión de la
    # aritmética actual. La vigencia del estímulo del 8 % y la distinción fina
    # entre 0 %, exento y no objeto siguen pendientes del fiscalista.
    f = _factura(_uuid(49), _concepto(tasa="0", exento=False))
    casos.append(Caso("C05", "Tasa 0% con IVA 0.00", "control", f, _contexto(f), "LISTO", ()))

    f = _factura(_uuid(50), _concepto(tasa="0", exento=True))
    casos.append(Caso("C06", "Servicio exento con IVA 0.00", "control", f, _contexto(f), "LISTO", ()))

    f = _factura(
        _uuid(51),
        _concepto(tasa="0", exento=True),
        iva_trasladado=d("160"),
        total=d("1160"),
    )
    casos.append(
        Caso(
            "D22", "Operación exenta con IVA trasladado de 160.00", "fiscal",
            f, _contexto(f), "EXCEPCION", ("FISCAL_IVA", "FISCAL_TOTAL"),
        )
    )

    f = _factura(
        _uuid(52),
        _concepto(tasa="0.08"),
        fecha=date(2026, 11, 15),
    )
    casos.append(
        Caso("C07", "Tasa 8% de región fronteriza: aritmética", "control", f, _contexto(f), "LISTO", ())
    )

    # G1 Integridad
    f = _factura("ABC-12", _concepto())
    casos.append(Caso("D01", "UUID con forma inválida", "integridad", f, _contexto(f), "EXCEPCION", ("INT_UUID",)))

    f = _factura(_uuid(2), _concepto(), rfc_emisor="NDI15")
    casos.append(Caso("D02", "RFC del emisor incompleto", "integridad", f, _contexto(f), "EXCEPCION", ("INT_RFC_EMISOR",)))

    f = _factura(_uuid(3), _concepto(), fecha=date(2027, 1, 15))
    casos.append(Caso("D03", "Factura con fecha futura", "integridad", f, _contexto(f), "EXCEPCION", ("INT_FECHA_FUTURA",)))

    f = _factura(_uuid(4), _concepto(valor="0"))
    casos.append(Caso("D04", "Factura en cero", "integridad", f, _contexto(f), "EXCEPCION", ("INT_TOTAL_CERO",)))

    f = _factura(_uuid(5), _concepto(), rfc_receptor="GHA180")
    casos.append(Caso("D05", "RFC del receptor incompleto", "integridad", f, _contexto(f), "EXCEPCION", ("INT_RFC_RECEPTOR",)))

    # G2 Vigencia
    f = _factura(_uuid(6), _concepto(), estatus_sat="cancelado")
    casos.append(Caso("D06", "Factura cancelada en el SAT", "vigencia", f, _contexto(f), "EXCEPCION", ("VIG_ESTATUS",)))

    # G3 Cuadre aritmético
    f = _factura(_uuid(7), _concepto(), iva_trasladado=d("150"), total=d("1150"))
    casos.append(Caso("D07", "IVA de 150 donde van 160", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_IVA", "FISCAL_TOTAL")))

    f = _factura(_uuid(8), _concepto(tasa="0.15"))
    casos.append(Caso("D08", "Tasa de IVA de 15%", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_TASA_INVALIDA",)))

    f = _factura(_uuid(9), _concepto(), total=d("1200"))
    casos.append(Caso("D09", "Total sumado de más", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_TOTAL",)))

    f = _factura(_uuid(10), _concepto(), conceptos=[])
    casos.append(Caso("D10", "Factura sin conceptos", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_SIN_CONCEPTOS", "FISCAL_SUBTOTAL", "FISCAL_IVA", "FISCAL_TOTAL")))

    f = _factura(_uuid(11), _concepto(), moneda="USD", tipo_cambio=d("1"))
    casos.append(Caso("D11", "Dólares con tipo de cambio 1", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_TIPO_CAMBIO",)))

    f = _factura(_uuid(12), _concepto(), descuento=d("100"))
    casos.append(Caso("D12", "Descuento que no está en el concepto", "fiscal", f, _contexto(f), "EXCEPCION", ("FISCAL_DESCUENTO",)))

    # G4 Conciliación y complementos
    f = _factura(_uuid(13), _concepto())
    casos.append(Caso("D13", "Factura sin orden de compra", "conciliacion", f, _contexto(f, oc=None), "EXCEPCION", ("CONC_SIN_OC",)))

    f = _factura(_uuid(14), _concepto())
    casos.append(Caso("D14", "Orden de compra sin aprobar", "conciliacion", f, _contexto(f, aprobada=False), "EXCEPCION", ("CONC_OC_NO_APROBADA",)))

    f = _factura(_uuid(15), _concepto())
    casos.append(Caso("D15", "Factura 60 pesos arriba de la OC", "conciliacion", f, _contexto(f, oc="1100.00"), "EXCEPCION", ("CONC_DIFERENCIA_OC",)))

    f = _factura(_uuid(16), _concepto())
    casos.append(Caso("D16", "Pago que excede la factura", "conciliacion", f, _contexto(f, pago="2000.00"), "EXCEPCION", ("CONC_SOBREPAGO",)))

    f = _factura(_uuid(17), _concepto())
    casos.append(Caso("D17", "PUE sin pago registrado", "conciliacion", f, _contexto(f, pago=None), "LISTO", ("CONC_PUE_SIN_PAGO",)))

    f = _factura(_uuid(18), _concepto(clave="80111600", descripcion="Consultoría de procesos", valor="20000"), metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(901), f, imp_pagado="10000.00", saldo_anterior="23200.00", saldo_insoluto="12200.00", monto_total="10000.00")
    casos.append(Caso("D18", "REP con saldo insoluto mal calculado", "complementos", f, _contexto(f, pago="10000.00", rep=rep), "EXCEPCION", ("REP_SALDO_INSOLUTO",)))

    f = _factura(_uuid(19), _concepto())
    rep = _rep(_uuid(902), f, imp_pagado="1160.00", saldo_anterior="1160.00", saldo_insoluto="0.00", monto_total="1160.00")
    casos.append(Caso("D19", "Complemento de pago sobre una PUE", "complementos", f, _contexto(f, rep=rep), "EXCEPCION", ("REP_PADRE_PUE",)))

    f = _factura(_uuid(20), _concepto(clave="80111600", descripcion="Consultoría de procesos", valor="20000"), metodo_pago="PPD", forma_pago="99")
    rep = _rep(_uuid(903), f, imp_pagado="10000.00", saldo_anterior="23200.00", saldo_insoluto="13200.00", monto_total="9000.00")
    casos.append(Caso("D20", "REP que declara otro monto total", "complementos", f, _contexto(f, pago="10000.00", rep=rep), "EXCEPCION", ("REP_MONTO_TOTAL",)))

    # G5 y G6 Categorización y pre-flight
    f = _factura(_uuid(21), _concepto(clave="99999999", descripcion="Servicio de jardinería"))
    casos.append(Caso("D21", "Gasto sin regla contable", "contable", f, _contexto(f), "EXCEPCION", ("CAT_SIN_REGLA", "PRE_CUENTA")))

    return casos


def construir_casos(semilla: int | None = None) -> list[Caso]:
    """Tablero completo.

    Sin semilla (o con semilla 0) devuelve los 47 casos curados escritos a mano.
    Con otra semilla devuelve una variante reproducible con otras facturas,
    montos, tipos de cambio y cantidad de casos.
    """
    if semilla is None or int(semilla) == 0:
        return _construir_casos_base() + construir_casos_conciliacion()
    return construir_casos_semilla(int(semilla))


# --- ejecución y veredicto -------------------------------------------------
@dataclass
class Resultado:
    caso: Caso
    auditoria: Auditoria
    hallados: list[str]
    faltantes: list[str]
    extra: list[str]
    avisos: list[Aviso]
    problemas_aviso: list[str]
    veredicto: str
    motivos: list[str] = field(default_factory=list)
    evidencia: dict[str, str] = field(default_factory=dict)

    @property
    def es_control(self) -> bool:
        return self.caso.sector == "control"


def _texto_evidencia(valor) -> str:
    if isinstance(valor, Decimal):
        return format(valor, "f")
    return str(valor)


def evidencia_conciliacion(detalle: ResultadoConciliacion) -> dict[str, str]:
    """Números exactos que sustentan la conciliación, en texto comparable."""
    datos: dict[str, str] = {}
    if detalle.oc is not None:
        for campo in ("moneda", "monto_oc", "monto_factura", "diferencia", "tolerancia", "excede"):
            datos[f"oc.{campo}"] = _texto_evidencia(getattr(detalle.oc, campo))
    if detalle.pagos is not None:
        for campo in (
            "moneda_factura", "total_factura", "pagado_interno",
            "pagado_rep", "sobrepago", "coincide_rep",
        ):
            datos[f"pagos.{campo}"] = _texto_evidencia(getattr(detalle.pagos, campo))
    return datos


def evaluar(caso: Caso, auditoria: Auditoria) -> Resultado:
    """Compara lo que hizo el auditor contra la verdad escrita a mano."""
    hallados = [h.codigo for h in auditoria.hallazgos]
    faltantes = [c for c in caso.esperados if c not in hallados]
    extra = [c for c in hallados if c not in caso.esperados]
    avisos = avisos_de(auditoria, caso.id)
    problemas = verificar_avisos(auditoria, avisos)
    detalle = conciliar_detalle(caso.factura, caso.contexto, caso.tipo_gasto, caso.setup)
    evidencia = evidencia_conciliacion(detalle)

    motivos: list[str] = []
    if auditoria.estado != caso.esperado_estado:
        motivos.append(f"estado {auditoria.estado}, se esperaba {caso.esperado_estado}")
    if faltantes:
        motivos.append("no detectó: " + ", ".join(faltantes))
    if extra:
        motivos.append("sobró: " + ", ".join(extra))
    for clave, esperado in caso.evidencia_esperada.items():
        actual = evidencia.get(clave, "(ausente)")
        if actual != esperado:
            motivos.append(f"evidencia {clave}: {actual}, se esperaba {esperado}")
    motivos.extend(problemas)

    return Resultado(
        caso=caso,
        auditoria=auditoria,
        hallados=hallados,
        faltantes=faltantes,
        extra=extra,
        avisos=avisos,
        problemas_aviso=problemas,
        veredicto="PASA" if not motivos else "FALLA",
        motivos=motivos,
        evidencia=evidencia,
    )


def correr(semilla: int | None = None) -> list[Resultado]:
    resultados: list[Resultado] = []
    for caso in construir_casos(semilla):
        auditoria = auditar(caso.factura, caso.contexto, caso.tipo_gasto, caso.setup)
        resultados.append(evaluar(caso, auditoria))
    return resultados


def resumen(resultados: list[Resultado]) -> dict:
    controles = [r for r in resultados if r.es_control]
    defectos = [r for r in resultados if not r.es_control]
    bandeja = Bandeja()
    for r in resultados:
        for aviso in r.avisos:
            bandeja.entregar(aviso)
    por_sector: dict[str, int] = {}
    for r in resultados:
        por_sector[r.caso.sector] = por_sector.get(r.caso.sector, 0) + 1
    return {
        "casos": len(resultados),
        "controles": len(controles),
        "controles_limpios": sum(1 for r in controles if r.veredicto == "PASA"),
        "defectos": len(defectos),
        "defectos_detectados": sum(1 for r in defectos if r.veredicto == "PASA"),
        "veredictos_correctos": sum(1 for r in resultados if r.veredicto == "PASA"),
        "avisos": bandeja.total(),
        "por_actor": {actor: len(a) for actor, a in sorted(bandeja.por_actor.items())},
        "por_sector": dict(sorted(por_sector.items())),
    }


def exportar(resultados: list[Resultado], ruta: str | Path, semilla: int | None = None) -> Path:
    datos = {
        "semilla": semilla,
        "resumen": resumen(resultados),
        "casos": [
            {
                "id": r.caso.id,
                "titulo": r.caso.titulo,
                "sector": r.caso.sector,
                "tipo_gasto": r.caso.tipo_gasto,
                "setup": resumen_setup(r.caso.setup),
                "esperado_estado": r.caso.esperado_estado,
                "estado": r.auditoria.estado,
                "esperados": list(r.caso.esperados),
                "hallados": r.hallados,
                "faltantes": r.faltantes,
                "extra": r.extra,
                "evidencia": r.evidencia,
                "veredicto": r.veredicto,
                "motivos": r.motivos,
                "avisos": [asdict(a) for a in r.avisos],
            }
            for r in resultados
        ],
    }
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    return destino


def informe(resultados: list[Resultado]) -> str:
    lineas = [f"SIMULADOR DE AUDITORÍA  {len(resultados)} casos", ""]
    lineas.append(f"{'CASO':<5} {'SECTOR':<15} {'ESPERADO':<10} {'RESULTADO':<10} VEREDICTO")
    lineas.append("-" * 62)
    for r in resultados:
        lineas.append(
            f"{r.caso.id:<5} {r.caso.sector:<15} {r.caso.esperado_estado:<10} "
            f"{r.auditoria.estado:<10} {r.veredicto}"
        )
        for motivo in r.motivos:
            lineas.append(f"      {motivo}")
    datos = resumen(resultados)
    lineas += [
        "",
        "RESUMEN",
        f"  controles sin falsos positivos   {datos['controles_limpios']}/{datos['controles']}",
        f"  casos con defectos o alertas     {datos['defectos_detectados']}/{datos['defectos']}",
        f"  veredictos correctos             {datos['veredictos_correctos']}/{datos['casos']}",
        f"  avisos a responsables            {datos['avisos']}  "
        + ", ".join(f"{actor}: {n}" for actor, n in datos["por_actor"].items()),
    ]
    return "\n".join(lineas)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    semilla: int | None = None
    if "--semilla" in argv:
        indice = argv.index("--semilla")
        if indice + 1 >= len(argv):
            print("Falta un número después de --semilla")
            return 2
        try:
            semilla = int(argv[indice + 1])
        except ValueError:
            print(f"La semilla debe ser un número entero, no {argv[indice + 1]!r}")
            return 2

    resultados = correr(semilla)
    print(informe(resultados))
    if semilla not in (None, 0):
        print(f"\nSemilla: {semilla} · {len(resultados)} casos generados")

    if "--json" in argv:
        indice = argv.index("--json")
        if indice + 1 < len(argv):
            destino = exportar(resultados, argv[indice + 1], semilla)
            print(f"\nDetalle escrito en {destino}")

    if "--expedientes" in argv:
        indice = argv.index("--expedientes")
        if indice + 1 < len(argv):
            destino = exportar_expedientes(resultados, argv[indice + 1])
            print(f"Expedientes por responsable en {destino}")

    return 0 if all(r.veredicto == "PASA" for r in resultados) else 1


if __name__ == "__main__":
    raise SystemExit(main())
