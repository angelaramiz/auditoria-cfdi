"""Simulador de facturas con defectos conocidos para probar al auditor.

Un auditor que nunca se equivoca no existe; uno que no se puede medir tampoco
sirve. Este módulo arma un tablero de casos:

- Facturas correctas (controles) que deben salir LISTAS y sin un solo hallazgo.
  Si el auditor inventa un bloqueo ahí, es falso positivo.
- Facturas con un defecto deliberado, cada una con la lista exacta de
  hallazgos que el auditor debe producir. Si falta uno, es un falso negativo.

La verdad esperada está escrita a mano, caso por caso, no calculada por el
auditor. Si se calculara con el mismo código que se prueba, todo pasaría
siempre y el tablero no valdría nada.

Cada hallazgo se convierte en un aviso al responsable que puede resolverlo
(proveedor, compras y tesorería, fiscalista) y se comprueba que llegue una
sola vez, a la persona correcta y con el texto completo.

Corre con: python simulador.py [--json salida.json]
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from actores import Aviso, Bandeja, avisos_de, verificar_avisos
from dominio import (
    ComplementoPago,
    Concepto,
    Contexto,
    Cotizacion,
    DoctoRelacionado,
    Factura,
    Pago,
    d,
)
from gates import Auditoria, auditar

RFC_EMISOR = "NDI150203K21"
EMISOR = "NUBE DIGITAL SA DE CV"
RFC_RECEPTOR = "GHA180912Q34"
RECEPTOR = "GRUPO HALCON SA DE CV"
FECHA = date(2026, 11, 20)


# --- armado de casos -------------------------------------------------------
def _uuid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _concepto(
    clave: str = "81111500",
    descripcion: str = "Licencia anual de software",
    valor: str = "1000",
    tasa: str = "0.16",
    exento: bool = False,
) -> Concepto:
    return Concepto(
        clave_prod_serv=clave,
        descripcion=descripcion,
        cantidad=d("1"),
        valor_unitario=d(valor),
        tasa_iva=d(tasa),
        iva_exento=exento,
    )


def _factura(uuid: str, concepto: Concepto, **cambios) -> Factura:
    base = Factura(
        uuid=uuid,
        rfc_emisor=RFC_EMISOR,
        nombre_emisor=EMISOR,
        rfc_receptor=RFC_RECEPTOR,
        fecha=FECHA,
        sub_total=concepto.importe,
        descuento=d("0"),
        total=concepto.importe + concepto.iva + concepto.ieps,
        iva_trasladado=concepto.iva,
        conceptos=[concepto],
    )
    for clave, valor in cambios.items():
        setattr(base, clave, valor)
    return base


def _contexto(
    factura: Factura,
    *,
    oc: str | None = "igual",
    aprobada: bool = True,
    pago: str | None = "igual",
    rep: ComplementoPago | None = None,
) -> Contexto:
    """Contexto mínimo: la factura, su orden de compra y su pago.

    `oc=None` deja la factura sin orden de compra; `pago=None` la deja sin pago.
    Un número en texto, como "1100.00", sustituye el monto para simular una
    diferencia o un sobrepago.
    """
    ctx = Contexto(facturas_por_uuid={factura.uuid: factura})
    if oc is not None:
        monto = factura.total if oc == "igual" else d(oc)
        ctx.cotizaciones[factura.uuid] = Cotizacion("OC-001", RFC_EMISOR, monto, aprobada)
    if pago is not None:
        monto = factura.total if pago == "igual" else d(pago)
        ctx.pagos.append(Pago(factura.uuid, monto, date(2026, 11, 25), "TRF-001"))
    if rep is not None:
        ctx.complementos.append(rep)
    return ctx


@dataclass
class Caso:
    id: str
    titulo: str
    sector: str
    factura: Factura
    contexto: Contexto
    esperado_estado: str
    esperados: tuple[str, ...]
    nota: str = ""


def _rep(uuid_rep: str, factura: Factura, *, imp_pagado: str, saldo_anterior: str,
         saldo_insoluto: str, monto_total: str, parcialidad: int = 1) -> ComplementoPago:
    return ComplementoPago(
        uuid=uuid_rep,
        rfc_emisor=factura.rfc_emisor,
        rfc_receptor=factura.rfc_receptor,
        fecha_pago=date(2026, 11, 25),
        forma_pago="03",
        moneda="MXN",
        tipo_cambio=d("1"),
        monto_total_pagos=d(monto_total),
        doctos=[
            DoctoRelacionado(
                uuid=factura.uuid,
                moneda_dr="MXN",
                equivalencia_dr=d("1"),
                num_parcialidad=parcialidad,
                imp_pagado=d(imp_pagado),
                saldo_anterior=d(saldo_anterior),
                saldo_insoluto=d(saldo_insoluto),
            )
        ],
    )


# --- los casos -------------------------------------------------------------
def construir_casos() -> list[Caso]:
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

    @property
    def es_control(self) -> bool:
        return self.caso.sector == "control"


def evaluar(caso: Caso, auditoria: Auditoria) -> Resultado:
    """Compara lo que hizo el auditor contra la verdad escrita a mano."""
    hallados = [h.codigo for h in auditoria.hallazgos]
    faltantes = [c for c in caso.esperados if c not in hallados]
    extra = [c for c in hallados if c not in caso.esperados]
    avisos = avisos_de(auditoria, caso.id)
    problemas = verificar_avisos(auditoria, avisos)

    motivos: list[str] = []
    if auditoria.estado != caso.esperado_estado:
        motivos.append(f"estado {auditoria.estado}, se esperaba {caso.esperado_estado}")
    if faltantes:
        motivos.append("no detectó: " + ", ".join(faltantes))
    if extra:
        motivos.append("sobró: " + ", ".join(extra))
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
    )


def correr() -> list[Resultado]:
    resultados: list[Resultado] = []
    for caso in construir_casos():
        resultados.append(evaluar(caso, auditar(caso.factura, caso.contexto)))
    return resultados


def resumen(resultados: list[Resultado]) -> dict[str, int]:
    controles = [r for r in resultados if r.es_control]
    defectos = [r for r in resultados if not r.es_control]
    bandeja = Bandeja()
    for r in resultados:
        for aviso in r.avisos:
            bandeja.entregar(aviso)
    return {
        "casos": len(resultados),
        "controles": len(controles),
        "controles_limpios": sum(1 for r in controles if r.veredicto == "PASA"),
        "defectos": len(defectos),
        "defectos_detectados": sum(1 for r in defectos if r.veredicto == "PASA"),
        "veredictos_correctos": sum(1 for r in resultados if r.veredicto == "PASA"),
        "avisos": bandeja.total(),
        "por_actor": {actor: len(a) for actor, a in sorted(bandeja.por_actor.items())},
    }


def exportar(resultados: list[Resultado], ruta: str | Path) -> Path:
    datos = {
        "resumen": resumen(resultados),
        "casos": [
            {
                "id": r.caso.id,
                "titulo": r.caso.titulo,
                "sector": r.caso.sector,
                "esperado_estado": r.caso.esperado_estado,
                "estado": r.auditoria.estado,
                "esperados": list(r.caso.esperados),
                "hallados": r.hallados,
                "faltantes": r.faltantes,
                "extra": r.extra,
                "veredicto": r.veredicto,
                "motivos": r.motivos,
                "avisos": [asdict(a) for a in r.avisos],
            }
            for r in resultados
        ],
    }
    destino = Path(ruta)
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
        f"  defectos detectados              {datos['defectos_detectados']}/{datos['defectos']}",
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

    resultados = correr()
    print(informe(resultados))

    if "--json" in argv:
        indice = argv.index("--json")
        if indice + 1 < len(argv):
            destino = exportar(resultados, argv[indice + 1])
            print(f"\nDetalle escrito en {destino}")

    return 0 if all(r.veredicto == "PASA" for r in resultados) else 1


if __name__ == "__main__":
    raise SystemExit(main())
