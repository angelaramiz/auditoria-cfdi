"""Variantes del simulador a partir de una semilla.

La corrida base de 43 casos sigue escrita a mano en ``simulador.py`` y
``simulador_conciliacion.py``. Este módulo agrega tableros reproducibles con
otra semilla: cambian UUID, RFC, descripciones, fechas, montos, tipos de cambio
y la cantidad de casos (se suman copias de familias ya conocidas).

La verdad esperada de cada familia sigue escrita en la receta: estado y códigos
de hallazgo son literales, no se deducen del auditor. Los importes de la
variante se calculan con aritmética decimal simple en esta receta (fuera del
motor fiscal) para saber qué cifra debe reportar la evidencia. Una semilla
distinta de cero siempre se puede volver a reproducir con el mismo resultado.

Uso: ``construir_casos_semilla(7)`` o ``python simulador.py --semilla 7``.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from random import Random
from typing import Callable

from configuracion import Setup, Tolerancia
from dinero import d, q
from dominio import Concepto, Factura, Pago
from simulador_base import (
    Caso,
    _concepto,
    _contexto,
    _factura,
    _rep,
)

# --- catálogos de la variante ------------------------------------------------
EMISORES = [
    ("NDI150203K21", "NUBE DIGITAL SA DE CV"),
    ("ABT120815H8K", "ABASTO TECNICO SA DE CV"),
    ("CTI190422M31", "CONSULTORIA TI SA DE CV"),
    ("SER170610R52", "SERVICIOS INTEGRALES SA DE CV"),
    ("TEC160930D14", "TECNOLOGIA APLICADA SA DE CV"),
]
RECEPTORES = [
    "GHA180912Q34",
    "COM160530B29",
    "IND140208L47",
    "LOG210615T83",
    "GRU200114F62",
]
DESC_SERVICIO = [
    "Licencia anual de software",
    "Soporte técnico remoto",
    "Desarrollo de módulo contable",
    "Mantenimiento de plataforma web",
    "Capacitación en herramientas digitales",
    "Respaldo y monitoreo de servidores",
]
DESC_CONSULTORIA = [
    "Consultoría de procesos",
    "Asesoría contable mensual",
    "Auditoría de procesos administrativos",
    "Consultoría en mejora continua",
    "Asesoría en control interno",
]
DESC_EXENTA = [
    "Enseñanza técnica especializada",
    "Servicios educativos autorizados",
    "Capacitación comunitaria exenta",
]
DESC_SIN_REGLA = [
    "Servicio de jardinería",
    "Limpieza de oficinas",
    "Mantenimiento de cafetera",
    "Suministro de papelería",
    "Reparación de mobiliario",
]
TASAS_INVALIDAS = ["0.10", "0.12", "0.15", "0.20"]
TIPOS_CAMBIO = ["17.50", "18.00", "18.20", "18.50", "19.00", "19.20", "20.00"]

TOLERANCIA_MATERIALES = Tolerancia(200)
TOLERANCIA_SERVICIOS = Tolerancia(0)
TOLERANCIA_CENTAVOS = Tolerancia(0, d("0.50"))
TOLERANCIAS_BASE = {
    "servicios": TOLERANCIA_SERVICIOS,
    "materiales": TOLERANCIA_MATERIALES,
    "flete": Tolerancia(300),
}


def _s(valor) -> str:
    return format(q(d(valor)), "f")


def _setup_documento(tc: str) -> Setup:
    return Setup(
        moneda_base="MXN",
        fuente_tipos_cambio="documento",
        tipos_cambio={"USD": d(tc)},
        tolerancias={"servicios": TOLERANCIA_SERVICIOS, "materiales": TOLERANCIA_MATERIALES},
    )


def _setup_fijo(tc: str) -> Setup:
    return Setup(
        moneda_base="MXN",
        fuente_tipos_cambio="setup",
        tipos_cambio={"USD": d(tc)},
        tolerancias={"servicios": TOLERANCIA_SERVICIOS},
    )


def _setup_sin_usd() -> Setup:
    return Setup(
        moneda_base="MXN",
        fuente_tipos_cambio="setup",
        tipos_cambio={},
        tolerancias={"servicios": TOLERANCIA_SERVICIOS},
    )


def _setup_centavos() -> Setup:
    return Setup(
        tolerancias={"servicios": TOLERANCIA_CENTAVOS, "materiales": TOLERANCIA_MATERIALES}
    )


def _setup_solo_servicios() -> Setup:
    return Setup(tolerancias={"servicios": TOLERANCIA_SERVICIOS})


def _oc_apenas_excede(total: Decimal, tasa: Decimal = Decimal("0.02")) -> tuple[Decimal, Decimal, Decimal]:
    """Busca una OC para que la factura la exceda por poco más de la tolerancia.

    Devuelve (oc, diferencia, tolerancia). Es aritmética de la receta, no del
    motor: el auditor recibe el caso ya armado y se compara contra estas cifras.
    """
    base = q(total / (Decimal("1") + tasa))
    for paso in range(0, 60):
        oc = base - d(paso) / Decimal("100")
        if oc <= 0:
            continue
        tolerancia = q(oc * tasa)
        diferencia = q(total - oc)
        if Decimal("0") < diferencia - tolerancia <= Decimal("0.05"):
            return oc, diferencia, tolerancia
    raise ValueError(f"No se encontró OC con exceso cercano para total {total}")


class Generador:
    def __init__(self, semilla: int):
        self.semilla = int(semilla)
        self.rng = Random(self.semilla)
        self._uuids: set[str] = set()

    # --- piezas comunes -----------------------------------------------------
    def uuid(self) -> str:
        while True:
            numero = self.rng.randrange(10**11, 10**12)
            valor = f"00000000-0000-4000-8000-{numero:012d}"
            if valor not in self._uuids:
                self._uuids.add(valor)
                return valor

    def entero(self, minimo: int, maximo: int) -> Decimal:
        return Decimal(self.rng.randrange(minimo, maximo + 1))

    def usd(self) -> Decimal:
        """Monto en dólares múltiplo de 25: su IVA y su paso a pesos dan centavos exactos."""
        return Decimal(25 * self.rng.randrange(2, 17))

    def fecha_valida(self) -> date:
        return date(2026, 10, 1) + timedelta(days=self.rng.randrange(0, 50))

    def factura(self, concepto: Concepto, **cambios) -> Factura:
        emisor = self.rng.choice(EMISORES)
        cambios.setdefault("rfc_emisor", emisor[0])
        cambios.setdefault("nombre_emisor", emisor[1])
        cambios.setdefault("rfc_receptor", self.rng.choice(RECEPTORES))
        cambios.setdefault("fecha", self.fecha_valida())
        return _factura(self.uuid(), concepto, **cambios)

    def desc(self, pool: list[str]) -> str:
        return self.rng.choice(pool)

    def concepto(
        self,
        valor,
        *,
        pool: list[str] | None = None,
        clave: str = "81111500",
        descripcion: str | None = None,
        **cambios,
    ) -> Concepto:
        texto = descripcion or self.desc(pool or DESC_SERVICIO)
        return _concepto(clave=clave, descripcion=texto, valor=_s(valor), **cambios)

    # --- controles ----------------------------------------------------------
    def control_servicio(self, cid: str) -> Caso:
        v = self.entero(600, 4800)
        texto = self.desc(DESC_SERVICIO)
        f = self.factura(self.concepto(v, descripcion=texto))
        return Caso(cid, f"Servicio con OC y pago: {texto}", "control", f, _contexto(f), "LISTO", ())

    def control_honorarios(self, cid: str) -> Caso:
        v = self.entero(6, 30) * Decimal(500)
        iva = q(v * Decimal("0.16"))
        ret_iva = q(iva * Decimal(2) / Decimal(3))
        ret_isr = q(v * Decimal("0.10"))
        total = q(v + iva - ret_iva - ret_isr)
        texto = self.desc(DESC_CONSULTORIA)
        f = self.factura(
            self.concepto(v, clave="80111600", descripcion=texto),
            iva_retenido=ret_iva,
            isr_retenido=ret_isr,
            total=total,
        )
        return Caso(cid, f"Honorarios con retenciones: {texto}", "control", f, _contexto(f), "LISTO", ())

    def control_exento(self, cid: str) -> Caso:
        v = self.entero(500, 3500)
        texto = self.desc(DESC_EXENTA)
        f = self.factura(self.concepto(v, descripcion=texto, tasa="0", exento=True))
        return Caso(cid, f"Servicio exento de IVA: {texto}", "control", f, _contexto(f), "LISTO", ())

    def control_nota(self, cid: str) -> Caso:
        v = self.entero(300, 2500)
        relacionado = self.uuid()
        f = self.factura(
            self.concepto(v),
            tipo="E",
            uuid_relacionado=relacionado,
        )
        return Caso(cid, "Nota de crédito con origen", "control", f, _contexto(f, oc=None, pago=None), "LISTO", ())

    # --- integridad, vigencia y fiscal -------------------------------------
    def defecto_uuid(self, cid: str) -> Caso:
        v = self.entero(500, 3000)
        f = self.factura(self.concepto(v))
        f.uuid = f"AB-{self.rng.randrange(10, 99)}"
        return Caso(cid, "UUID con forma inválida", "integridad", f, _contexto(f), "EXCEPCION", ("INT_UUID",))

    def defecto_rfc_emisor(self, cid: str) -> Caso:
        v = self.entero(500, 3000)
        malo = self.rng.choice(["NDI15", "ABC1234", "NUBE01"])
        f = self.factura(self.concepto(v), rfc_emisor=malo)
        return Caso(cid, "RFC del emisor incompleto", "integridad", f, _contexto(f), "EXCEPCION", ("INT_RFC_EMISOR",))

    def defecto_fecha_futura(self, cid: str) -> Caso:
        v = self.entero(500, 3000)
        futura = date(2099, self.rng.randrange(1, 13), self.rng.randrange(1, 28))
        f = self.factura(self.concepto(v), fecha=futura)
        return Caso(cid, "Factura con fecha futura", "integridad", f, _contexto(f), "EXCEPCION", ("INT_FECHA_FUTURA",))

    def defecto_total_cero(self, cid: str) -> Caso:
        f = self.factura(self.concepto(0))
        return Caso(cid, "Factura en cero", "integridad", f, _contexto(f), "EXCEPCION", ("INT_TOTAL_CERO",))

    def defecto_rfc_receptor(self, cid: str) -> Caso:
        v = self.entero(500, 3000)
        malo = self.rng.choice(["GHA180", "RECEP01", "GRUPO"])
        f = self.factura(self.concepto(v), rfc_receptor=malo)
        return Caso(cid, "RFC del receptor incompleto", "integridad", f, _contexto(f), "EXCEPCION", ("INT_RFC_RECEPTOR",))

    def defecto_cancelada(self, cid: str) -> Caso:
        v = self.entero(500, 3500)
        f = self.factura(self.concepto(v), estatus_sat="cancelado")
        return Caso(cid, "Factura cancelada en el SAT", "vigencia", f, _contexto(f), "EXCEPCION", ("VIG_ESTATUS",))

    def defecto_iva(self, cid: str) -> Caso:
        v = self.entero(600, 4200)
        iva = q(v * Decimal("0.16"))
        manifiesto = q(iva - self.entero(10, 35))
        total = q(v + manifiesto)
        f = self.factura(
            self.concepto(v),
            iva_trasladado=manifiesto,
            total=total,
        )
        return Caso(
            cid,
            f"IVA de {_s(manifiesto)} donde van {_s(iva)}",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_IVA", "FISCAL_TOTAL"),
        )

    def defecto_tasa(self, cid: str) -> Caso:
        v = self.entero(600, 4000)
        tasa = self.rng.choice(TASAS_INVALIDAS)
        f = self.factura(self.concepto(v, tasa=tasa))
        return Caso(
            cid,
            f"Tasa de IVA de {int(Decimal(tasa) * 100)}%",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_TASA_INVALIDA",),
        )

    def defecto_total_alto(self, cid: str) -> Caso:
        v = self.entero(600, 4200)
        f = self.factura(self.concepto(v))
        extra = d(self.entero(10, 90))
        f.total = q(f.total + extra)
        return Caso(
            cid,
            f"Total sumado {_s(extra)} de más",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_TOTAL",),
        )

    def defecto_sin_conceptos(self, cid: str) -> Caso:
        v = self.entero(600, 4000)
        base = self.concepto(v)
        f = self.factura(base, conceptos=[])
        return Caso(
            cid,
            "Factura sin conceptos",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_SIN_CONCEPTOS", "FISCAL_SUBTOTAL", "FISCAL_IVA", "FISCAL_TOTAL"),
        )

    def defecto_usd_tc_uno(self, cid: str) -> Caso:
        v = self.usd()
        f = self.factura(self.concepto(v), moneda="USD", tipo_cambio=d("1"))
        return Caso(
            cid,
            "Dólares con tipo de cambio 1",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_TIPO_CAMBIO",),
        )

    def defecto_descuento(self, cid: str) -> Caso:
        v = self.entero(800, 4000)
        descuento = d(self.entero(20, 250))
        f = self.factura(self.concepto(v), descuento=descuento)
        return Caso(
            cid,
            "Descuento que no está en el concepto",
            "fiscal",
            f,
            _contexto(f),
            "EXCEPCION",
            ("FISCAL_DESCUENTO",),
        )

    # --- conciliación y complementos ---------------------------------------
    def defecto_sin_oc(self, cid: str) -> Caso:
        v = self.entero(600, 4500)
        f = self.factura(self.concepto(v))
        return Caso(
            cid,
            "Factura sin orden de compra",
            "conciliacion",
            f,
            _contexto(f, oc=None),
            "EXCEPCION",
            ("CONC_SIN_OC",),
        )

    def defecto_oc_no_aprobada(self, cid: str) -> Caso:
        v = self.entero(600, 4500)
        f = self.factura(self.concepto(v))
        return Caso(
            cid,
            "Orden de compra sin aprobar",
            "conciliacion",
            f,
            _contexto(f, aprobada=False),
            "EXCEPCION",
            ("CONC_OC_NO_APROBADA",),
        )

    def defecto_diferencia_oc(self, cid: str) -> Caso:
        v = self.entero(600, 4500)
        f = self.factura(self.concepto(v))
        delta = d(self.entero(20, 220))
        return Caso(
            cid,
            f"Factura {_s(delta)} arriba de la OC",
            "conciliacion",
            f,
            _contexto(f, oc=_s(f.total - delta)),
            "EXCEPCION",
            ("CONC_DIFERENCIA_OC",),
        )

    def defecto_sobrepago(self, cid: str) -> Caso:
        v = self.entero(600, 4500)
        f = self.factura(self.concepto(v))
        exceso = d(self.entero(10, 400))
        return Caso(
            cid,
            "Pago que excede la factura",
            "conciliacion",
            f,
            _contexto(f, pago=_s(f.total + exceso)),
            "EXCEPCION",
            ("CONC_SOBREPAGO",),
        )

    def defecto_pue_sin_pago(self, cid: str) -> Caso:
        v = self.entero(600, 4500)
        f = self.factura(self.concepto(v))
        return Caso(
            cid,
            "PUE sin pago registrado",
            "conciliacion",
            f,
            _contexto(f, pago=None),
            "LISTO",
            ("CONC_PUE_SIN_PAGO",),
        )

    def _factura_ppd(self, **cambios) -> tuple[Factura, Decimal]:
        v = self.entero(12, 30) * Decimal(500)
        texto = self.desc(DESC_CONSULTORIA)
        f = self.factura(
            self.concepto(v, clave="80111600", descripcion=texto),
            metodo_pago="PPD",
            forma_pago="99",
            **cambios,
        )
        return f, f.total

    def defecto_rep_saldo(self, cid: str) -> Caso:
        f, total = self._factura_ppd()
        pago = q(total * d(self.rng.choice(["0.35", "0.40", "0.45", "0.50", "0.55"])))
        pago = q(pago / Decimal(100)) * Decimal(100)
        error = d(self.entero(2, 12) * 100)
        if error >= pago / Decimal(2):
            error = q(pago / Decimal(4))
        insoluto = q(total - pago - error)
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(pago),
            saldo_anterior=_s(total),
            saldo_insoluto=_s(insoluto),
            monto_total=_s(pago),
        )
        return Caso(
            cid,
            "REP con saldo insoluto mal calculado",
            "complementos",
            f,
            _contexto(f, pago=_s(pago), rep=rep),
            "EXCEPCION",
            ("REP_SALDO_INSOLUTO",),
        )

    def defecto_rep_pue(self, cid: str) -> Caso:
        v = self.entero(600, 4200)
        f = self.factura(self.concepto(v))
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(f.total),
            saldo_anterior=_s(f.total),
            saldo_insoluto="0.00",
            monto_total=_s(f.total),
        )
        return Caso(
            cid,
            "Complemento de pago sobre una PUE",
            "complementos",
            f,
            _contexto(f, rep=rep),
            "EXCEPCION",
            ("REP_PADRE_PUE",),
        )

    def defecto_rep_monto_total(self, cid: str) -> Caso:
        f, total = self._factura_ppd()
        pago = q(total * d(self.rng.choice(["0.30", "0.35", "0.40", "0.45", "0.50"])))
        pago = q(pago / Decimal(100)) * Decimal(100)
        error = d(self.entero(1, 9) * 100)
        if error >= pago / Decimal(2):
            error = q(pago / Decimal(4))
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(pago),
            saldo_anterior=_s(total),
            saldo_insoluto=_s(total - pago),
            monto_total=_s(pago - error),
        )
        return Caso(
            cid,
            "REP que declara otro monto total",
            "complementos",
            f,
            _contexto(f, pago=_s(pago), rep=rep),
            "EXCEPCION",
            ("REP_MONTO_TOTAL",),
        )

    def defecto_sin_regla(self, cid: str) -> Caso:
        v = self.entero(500, 4000)
        texto = self.desc(DESC_SIN_REGLA)
        f = self.factura(self.concepto(v, clave="99999999", descripcion=texto))
        return Caso(
            cid,
            f"Gasto sin regla contable: {texto}",
            "contable",
            f,
            _contexto(f),
            "EXCEPCION",
            ("CAT_SIN_REGLA", "PRE_CUENTA"),
        )

    # --- tolerancias (Setup por escenario) ---------------------------------
    def tolerancia_alerta(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        total = f.total
        oc = q(total - q(total * Decimal("0.01")))
        tolerancia = q(oc * Decimal("0.02"))
        diferencia = q(total - oc)
        if diferencia > tolerancia:
            raise ValueError(f"{cid}: la diferencia {diferencia} excede la tolerancia {tolerancia}")
        return Caso(
            cid,
            "Material: diferencia dentro del límite de 2%",
            "tolerancia",
            f,
            _contexto(f, oc=_s(oc)),
            "LISTO",
            ("CONC_TOLERANCIA",),
            tipo_gasto="materiales",
            setup=Setup(tolerancias={"servicios": TOLERANCIA_SERVICIOS, "materiales": TOLERANCIA_MATERIALES}),
            evidencia_esperada={
                "oc.moneda": "MXN",
                "oc.monto_oc": _s(oc),
                "oc.monto_factura": _s(total),
                "oc.diferencia": _s(diferencia),
                "oc.tolerancia": _s(tolerancia),
                "oc.excede": "False",
            },
        )

    def tolerancia_exceso(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        oc, diferencia, tolerancia = _oc_apenas_excede(f.total)
        return Caso(
            cid,
            "Material: un centavo arriba o poco más del límite bloquea",
            "tolerancia",
            f,
            _contexto(f, oc=_s(oc)),
            "EXCEPCION",
            ("CONC_DIFERENCIA_OC",),
            tipo_gasto="materiales",
            setup=Setup(tolerancias={"servicios": TOLERANCIA_SERVICIOS, "materiales": TOLERANCIA_MATERIALES}),
            evidencia_esperada={
                "oc.moneda": "MXN",
                "oc.monto_oc": _s(oc),
                "oc.monto_factura": _s(f.total),
                "oc.diferencia": _s(diferencia),
                "oc.tolerancia": _s(tolerancia),
                "oc.excede": "True",
            },
        )

    def tolerancia_servicios_cero(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        oc = f.total - d("0.01")
        return Caso(
            cid,
            "Servicios: un centavo de diferencia ya bloquea",
            "tolerancia",
            f,
            _contexto(f, oc=_s(oc)),
            "EXCEPCION",
            ("CONC_DIFERENCIA_OC",),
            tipo_gasto="servicios",
            setup=Setup(tolerancias=TOLERANCIAS_BASE),
            evidencia_esperada={
                "oc.diferencia": "0.01",
                "oc.tolerancia": "0.00",
                "oc.excede": "True",
            },
        )

    def tolerancia_fija_alerta(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        oc = f.total - d("0.50")
        return Caso(
            cid,
            "Tolerancia fija: 50 centavos de diferencia son alerta",
            "tolerancia",
            f,
            _contexto(f, oc=_s(oc)),
            "LISTO",
            ("CONC_TOLERANCIA",),
            tipo_gasto="servicios",
            setup=_setup_centavos(),
            evidencia_esperada={
                "oc.diferencia": "0.50",
                "oc.tolerancia": "0.50",
                "oc.excede": "False",
            },
        )

    def tolerancia_fija_bloqueo(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        oc = f.total - d("0.51")
        return Caso(
            cid,
            "Tolerancia fija: 51 centavos de diferencia bloquean",
            "tolerancia",
            f,
            _contexto(f, oc=_s(oc)),
            "EXCEPCION",
            ("CONC_DIFERENCIA_OC",),
            tipo_gasto="servicios",
            setup=_setup_centavos(),
            evidencia_esperada={
                "oc.diferencia": "0.51",
                "oc.tolerancia": "0.50",
                "oc.excede": "True",
            },
        )

    def tolerancia_tipo_ausente(self, cid: str) -> Caso:
        v = self.entero(500, 4500)
        f = self.factura(self.concepto(v))
        return Caso(
            cid,
            "Tipo de gasto ausente en Setup",
            "setup",
            f,
            _contexto(f),
            "EXCEPCION",
            ("CONC_TIPO_GASTO_NO_CONFIGURADO",),
            tipo_gasto="viaticos",
            setup=_setup_solo_servicios(),
        )

    # --- moneda y tipo de cambio -------------------------------------------
    def _factura_usd(self, v: Decimal, tc: str) -> Factura:
        return self.factura(self.concepto(v), moneda="USD", tipo_cambio=d(tc))

    def moneda_control_mismo_tc(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self._factura_usd(v, tc)
        total = f.total
        pagado = q(total * d(tc))
        return Caso(
            cid,
            "Control: factura USD pagada en pesos al cambio exacto",
            "control",
            f,
            _contexto(
                f,
                oc=_s(total),
                oc_moneda="USD",
                oc_tipo_cambio=tc,
                pago=_s(pagado),
                pago_moneda="MXN",
                pago_tipo_cambio="1",
            ),
            "LISTO",
            (),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "oc.moneda": "USD",
                "oc.diferencia": "0.00",
                "oc.tolerancia": "0.00",
                "pagos.moneda_factura": "USD",
                "pagos.total_factura": _s(total),
                "pagos.pagado_interno": _s(total),
                "pagos.sobrepago": "False",
            },
        )

    def moneda_control_oc_pesos(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self._factura_usd(v, tc)
        total = f.total
        oc = q(total * d(tc))
        return Caso(
            cid,
            "Control: factura USD contra OC en pesos equivalente",
            "control",
            f,
            _contexto(
                f,
                oc=_s(oc),
                oc_moneda="MXN",
                pago=_s(total),
                pago_moneda="USD",
                pago_tipo_cambio=tc,
            ),
            "LISTO",
            (),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "oc.moneda": "MXN",
                "oc.monto_oc": _s(oc),
                "oc.monto_factura": _s(oc),
                "oc.diferencia": "0.00",
                "oc.tolerancia": "0.00",
                "pagos.pagado_interno": _s(total),
            },
        )

    def moneda_oc_pesos_de_mas(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self._factura_usd(v, tc)
        total = f.total
        equivalente = q(total * d(tc))
        exceso = d(self.entero(10, 300))
        oc = q(equivalente + exceso)
        return Caso(
            cid,
            f"Factura USD contra OC en pesos con {_s(exceso)} de más",
            "moneda",
            f,
            _contexto(
                f,
                oc=_s(oc),
                oc_moneda="MXN",
                pago=_s(total),
                pago_moneda="USD",
                pago_tipo_cambio=tc,
            ),
            "EXCEPCION",
            ("CONC_DIFERENCIA_OC",),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "oc.moneda": "MXN",
                "oc.monto_oc": _s(oc),
                "oc.monto_factura": _s(equivalente),
                "oc.diferencia": _s(equivalente - oc),
                "oc.tolerancia": "0.00",
                "oc.excede": "True",
            },
        )

    def moneda_sobrepago_centavo(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self._factura_usd(v, tc)
        total = f.total
        pagado = q(q(total * d(tc)) + d("0.01"))
        return Caso(
            cid,
            "Un centavo de más en pago en pesos sobre factura USD",
            "moneda",
            f,
            _contexto(
                f,
                oc=_s(total),
                oc_moneda="USD",
                oc_tipo_cambio=tc,
                pago=_s(pagado),
                pago_moneda="MXN",
                pago_tipo_cambio="1",
            ),
            "EXCEPCION",
            ("CONC_SOBREPAGO",),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "pagos.moneda_factura": "USD",
                "pagos.total_factura": _s(total),
                "pagos.sobrepago": "True",
            },
        )

    def setup_fuente_fija(self, cid: str) -> Caso:
        v = self.usd()
        tc_setup = self.desc(TIPOS_CAMBIO)
        otros = [x for x in TIPOS_CAMBIO if x != tc_setup]
        tc_doc = self.desc(otros)
        f = self._factura_usd(v, tc_doc)
        total = f.total
        equivalente = q(total * d(tc_setup))
        return Caso(
            cid,
            f"TC {tc_doc} en factura contra Setup {tc_setup}",
            "setup",
            f,
            _contexto(
                f,
                oc=_s(equivalente),
                oc_moneda="MXN",
                pago=_s(equivalente),
                pago_moneda="MXN",
                pago_tipo_cambio="1",
            ),
            "EXCEPCION",
            ("CONC_TIPO_CAMBIO_DISTINTO",),
            setup=_setup_fijo(tc_setup),
            evidencia_esperada={
                "oc.diferencia": "0.00",
                "oc.tolerancia": "0.00",
                "pagos.pagado_interno": _s(total),
            },
        )

    def setup_sin_usd(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self._factura_usd(v, tc)
        total = f.total
        equivalente = q(total * d(tc))
        return Caso(
            cid,
            "Dólares sin tipo de cambio configurado en Setup",
            "setup",
            f,
            _contexto(
                f,
                oc=_s(equivalente),
                oc_moneda="MXN",
                pago=_s(total),
                pago_moneda="USD",
                pago_tipo_cambio=tc,
            ),
            "EXCEPCION",
            ("CONC_MONEDA_INVALIDA",),
            setup=_setup_sin_usd(),
            evidencia_esperada={
                "pagos.moneda_factura": "USD",
                "pagos.pagado_interno": _s(total),
            },
        )

    # --- pagos, REP y parcialidades ----------------------------------------
    def pago_pue_parcial(self, cid: str) -> Caso:
        v = self.entero(800, 4500)
        f = self.factura(self.concepto(v))
        total = f.total
        falta = d(self.entero(50, min(500, int(total / Decimal(2)))))
        pago = q(total - falta)
        return Caso(
            cid,
            f"PUE con pago parcial: faltan {_s(falta)}",
            "pagos",
            f,
            _contexto(f, pago=_s(pago)),
            "LISTO",
            ("CONC_PUE_PAGO_PARCIAL",),
            evidencia_esperada={
                "pagos.total_factura": _s(total),
                "pagos.pagado_interno": _s(pago),
                "pagos.sobrepago": "False",
            },
        )

    def pago_ppd_no_coincide(self, cid: str) -> Caso:
        f, total = self._factura_ppd()
        rep_pagado = q(total * d(self.rng.choice(["0.35", "0.40", "0.45", "0.50"])))
        rep_pagado = q(rep_pagado / Decimal(100)) * Decimal(100)
        diferencia = d(self.entero(2, 12) * 100)
        if rep_pagado + diferencia >= total:
            diferencia = q(diferencia / Decimal(2))
        pago_interno = q(rep_pagado + diferencia)
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(rep_pagado),
            saldo_anterior=_s(total),
            saldo_insoluto=_s(total - rep_pagado),
            monto_total=_s(rep_pagado),
        )
        return Caso(
            cid,
            f"Tesorería {_s(pago_interno)} vs REP {_s(rep_pagado)}",
            "pagos",
            f,
            _contexto(f, pago=_s(pago_interno), rep=rep),
            "EXCEPCION",
            ("CONC_PAGO_NO_COINCIDE",),
            evidencia_esperada={
                "pagos.pagado_interno": _s(pago_interno),
                "pagos.pagado_rep": _s(rep_pagado),
                "pagos.coincide_rep": "False",
                "pagos.total_factura": _s(total),
                "pagos.sobrepago": "False",
            },
        )

    def pago_ppd_cadena(self, cid: str) -> Caso:
        f, total = self._factura_ppd()
        primero = q(total * d(self.rng.choice(["0.35", "0.40", "0.45"])))
        primero = q(primero / Decimal(100)) * Decimal(100)
        hueco = d(self.entero(1, 8) * 100)
        if hueco >= primero / Decimal(3):
            hueco = q(primero / Decimal(5))
        segundo = q(total - primero - hueco)
        # El segundo REP declara un saldo anterior que ya no empata con el
        # saldo insoluto del primero, aunque su aritmética interna sea correcta.
        rep2_saldo_anterior = q(segundo)
        rep1 = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(primero),
            saldo_anterior=_s(total),
            saldo_insoluto=_s(total - primero),
            monto_total=_s(primero),
            parcialidad=1,
        )
        rep2 = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(segundo),
            saldo_anterior=_s(rep2_saldo_anterior),
            saldo_insoluto="0.00",
            monto_total=_s(segundo),
            parcialidad=2,
        )
        ctx = _contexto(f, pago=_s(primero))
        ctx.pagos.append(
            Pago(f.uuid, q(segundo), date(2026, 11, 26), "TRF-002")
        )
        ctx.complementos.extend([rep1, rep2])
        pagado = q(primero + segundo)
        return Caso(
            cid,
            "PPD con dos parcialidades: el saldo de la segunda no empata",
            "pagos",
            f,
            ctx,
            "EXCEPCION",
            ("REP_CADENA_SALDOS",),
            evidencia_esperada={
                "pagos.pagado_interno": _s(pagado),
                "pagos.pagado_rep": _s(pagado),
                "pagos.coincide_rep": "True",
            },
        )

    def pago_ppd_parcialidad_salta(self, cid: str) -> Caso:
        f, total = self._factura_ppd()
        pago = q(total * d(self.rng.choice(["0.40", "0.45", "0.50", "0.55"])))
        pago = q(pago / Decimal(100)) * Decimal(100)
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(pago),
            saldo_anterior=_s(total),
            saldo_insoluto=_s(total - pago),
            monto_total=_s(pago),
            parcialidad=2,
        )
        return Caso(
            cid,
            "PPD: complemento con parcialidad 2 sin la 1",
            "pagos",
            f,
            _contexto(f, pago=_s(pago), rep=rep),
            "EXCEPCION",
            ("REP_PARCIALIDAD",),
            evidencia_esperada={
                "pagos.pagado_interno": _s(pago),
                "pagos.pagado_rep": _s(pago),
                "pagos.coincide_rep": "True",
            },
        )

    def pago_control_usd_rep(self, cid: str) -> Caso:
        tc = "18.50"
        v = self.desc([Decimal(100), Decimal(150), Decimal(200), Decimal(250), Decimal(300)])
        f = self.factura(
            self.concepto(v),
            moneda="USD",
            tipo_cambio=d(tc),
            metodo_pago="PPD",
            forma_pago="99",
        )
        total = f.total
        oc = q(total)
        pagado = q(total * d(tc))
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(total),
            saldo_anterior=_s(total),
            saldo_insoluto="0.00",
            monto_total=_s(pagado),
            moneda="MXN",
            moneda_dr="USD",
            tipo_cambio="1",
            equivalencia="0.0540540541",
        )
        return Caso(
            cid,
            "Control: factura PPD en USD pagada en pesos con REP",
            "control",
            f,
            _contexto(
                f,
                oc=_s(oc),
                oc_moneda="USD",
                oc_tipo_cambio=tc,
                pago=_s(pagado),
                pago_moneda="MXN",
                pago_tipo_cambio="1",
                rep=rep,
            ),
            "LISTO",
            (),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "oc.diferencia": "0.00",
                "pagos.moneda_factura": "USD",
                "pagos.pagado_interno": _s(total),
                "pagos.pagado_rep": _s(total),
                "pagos.coincide_rep": "True",
            },
        )

    def pago_rep_usd_centavo(self, cid: str) -> Caso:
        v = self.usd()
        tc = self.desc(TIPOS_CAMBIO)
        f = self.factura(
            self.concepto(v),
            moneda="USD",
            tipo_cambio=d(tc),
            metodo_pago="PPD",
            forma_pago="99",
        )
        total = f.total
        monto_pesos = q(q(total * d(tc)) - d("0.01"))
        rep = _rep(
            self.uuid(),
            f,
            imp_pagado=_s(total),
            saldo_anterior=_s(total),
            saldo_insoluto="0.00",
            monto_total=_s(monto_pesos),
            moneda="USD",
            moneda_dr="USD",
            tipo_cambio=tc,
            equivalencia="1",
        )
        return Caso(
            cid,
            "REP en USD: un centavo abajo del total en pesos bloquea",
            "complementos",
            f,
            _contexto(
                f,
                oc=_s(total),
                oc_moneda="USD",
                oc_tipo_cambio=tc,
                pago=_s(total),
                pago_moneda="USD",
                pago_tipo_cambio=tc,
                rep=rep,
            ),
            "EXCEPCION",
            ("REP_MONTO_TOTAL",),
            setup=_setup_documento(tc),
            evidencia_esperada={
                "pagos.pagado_interno": _s(total),
                "pagos.pagado_rep": _s(total),
                "pagos.coincide_rep": "True",
            },
        )


# Orden de las familias. El primer caso de cada familia conserva su ID base
# (C01, D05, M04...), que es el que enlaza las notas de ajustes pendientes.
FAMILIAS: list[tuple[str, str, Callable[[Generador, str], Caso]]] = [
    ("C01", "C", Generador.control_servicio),
    ("C02", "C", Generador.control_honorarios),
    ("C03", "C", Generador.control_exento),
    ("C04", "C", Generador.control_nota),
    ("D01", "D", Generador.defecto_uuid),
    ("D02", "D", Generador.defecto_rfc_emisor),
    ("D03", "D", Generador.defecto_fecha_futura),
    ("D04", "D", Generador.defecto_total_cero),
    ("D05", "D", Generador.defecto_rfc_receptor),
    ("D06", "D", Generador.defecto_cancelada),
    ("D07", "D", Generador.defecto_iva),
    ("D08", "D", Generador.defecto_tasa),
    ("D09", "D", Generador.defecto_total_alto),
    ("D10", "D", Generador.defecto_sin_conceptos),
    ("D11", "D", Generador.defecto_usd_tc_uno),
    ("D12", "D", Generador.defecto_descuento),
    ("D13", "D", Generador.defecto_sin_oc),
    ("D14", "D", Generador.defecto_oc_no_aprobada),
    ("D15", "D", Generador.defecto_diferencia_oc),
    ("D16", "D", Generador.defecto_sobrepago),
    ("D17", "D", Generador.defecto_pue_sin_pago),
    ("D18", "D", Generador.defecto_rep_saldo),
    ("D19", "D", Generador.defecto_rep_pue),
    ("D20", "D", Generador.defecto_rep_monto_total),
    ("D21", "D", Generador.defecto_sin_regla),
    ("T01", "T", Generador.tolerancia_alerta),
    ("T02", "T", Generador.tolerancia_exceso),
    ("T03", "T", Generador.tolerancia_servicios_cero),
    ("T04", "T", Generador.tolerancia_fija_alerta),
    ("T05", "T", Generador.tolerancia_fija_bloqueo),
    ("T06", "T", Generador.tolerancia_tipo_ausente),
    ("M01", "M", Generador.moneda_control_mismo_tc),
    ("M02", "M", Generador.moneda_control_oc_pesos),
    ("M03", "M", Generador.moneda_oc_pesos_de_mas),
    ("M04", "M", Generador.moneda_sobrepago_centavo),
    ("M05", "M", Generador.setup_fuente_fija),
    ("M06", "M", Generador.setup_sin_usd),
    ("P01", "P", Generador.pago_pue_parcial),
    ("P02", "P", Generador.pago_ppd_no_coincide),
    ("P03", "P", Generador.pago_ppd_cadena),
    ("P04", "P", Generador.pago_ppd_parcialidad_salta),
    ("P05", "P", Generador.pago_control_usd_rep),
    ("P06", "P", Generador.pago_rep_usd_centavo),
]

PREFIJOS = ["C", "D", "T", "M", "P"]
CUENTA_INICIAL = {"C": 5, "D": 22, "T": 7, "M": 7, "P": 7}


def construir_casos_semilla(semilla: int) -> list[Caso]:
    """Arma un tablero reproducible con otra semilla.

    Incluye una variante de cada familia para no perder cobertura de códigos y
    suma entre 4 y 12 casos extra de familias al azar, con IDs nuevos. La
    cantidad total cambia de una semilla a otra.
    """
    gen = Generador(semilla)
    casos = [receta(gen, cid) for cid, _prefijo, receta in FAMILIAS]

    extra = gen.rng.randint(4, 12)
    cuentas = dict(CUENTA_INICIAL)
    for _ in range(extra):
        _cid, prefijo, receta = gen.rng.choice(FAMILIAS)
        nuevo_id = f"{prefijo}{cuentas[prefijo]:02d}"
        cuentas[prefijo] += 1
        casos.append(receta(gen, nuevo_id))

    # El orden de la corrida también cambia con la semilla.
    gen.rng.shuffle(casos)
    ids = [c.id for c in casos]
    if len(ids) != len(set(ids)):
        raise ValueError("La semilla generó IDs de caso repetidos")
    return casos
