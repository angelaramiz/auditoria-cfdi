"""Setup: la configuración que se fija antes de operar.

La regla es simple: moneda base, fuente de tipos de cambio, tipos de gasto y
tolerancias viven en un ``Setup`` inmutable que se valida al arrancar. Nada de
eso se decide a media factura ni lo elige un modelo. Si falta un dato, el
motor bloquea con un hallazgo explícito en lugar de inventar un valor por
omisión.

``Setup`` también se puede cargar desde un JSON (``cargar_setup``) para que
cada empresa tenga su archivo de configuración versionado.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from dinero import CERO, TipoCambioInvalido, d, q

FUENTES_TIPO_CAMBIO = ("documento", "setup")
MONEDAS_PROHIBIDAS = {"XXX"}


class ConfiguracionInvalida(ValueError):
    """El Setup está mal formado; se detecta al arrancar, no a media operación."""


class TipoGastoNoConfigurado(ConfiguracionInvalida):
    """El tipo de gasto no existe en el Setup."""


class MonedaNoConfigurada(ConfiguracionInvalida):
    """Falta el tipo de cambio de una moneda en el Setup."""


def _moneda(valor) -> str:
    moneda = str(valor or "").strip().upper()
    if len(moneda) != 3 or not moneda.isalpha() or moneda in MONEDAS_PROHIBIDAS:
        raise ConfiguracionInvalida(f"Moneda inválida en Setup: {valor!r}")
    return moneda


@dataclass(frozen=True)
class Tolerancia:
    """Tolerancia permitida contra la OC.

    - ``puntos_base``: 100 = 1.00 %, 200 = 2.00 %. Entero, sin porcentajes
      escritos como decimales aproximados.
    - ``centavos_fijos``: margen absoluto adicional en la moneda de comparación.

    El margen se redondea a centavos con ROUND_HALF_UP y se compara con la
    diferencia de centavos exactos: el límite es determinista al centavo.
    """

    puntos_base: int = 0
    centavos_fijos: Decimal = CERO

    def __post_init__(self) -> None:
        if (
            isinstance(self.puntos_base, bool)
            or not isinstance(self.puntos_base, int)
            or self.puntos_base < 0
        ):
            raise ConfiguracionInvalida("puntos_base debe ser un entero mayor o igual que 0.")
        fijos = q(self.centavos_fijos)
        if fijos < 0:
            raise ConfiguracionInvalida("centavos_fijos no puede ser negativo.")
        object.__setattr__(self, "centavos_fijos", fijos)

    def permitido(self, referencia: Decimal) -> Decimal:
        variable = q(abs(d(referencia)) * Decimal(self.puntos_base) / Decimal(10000))
        return q(variable + self.centavos_fijos)


TOLERANCIAS_POR_DEFECTO: Mapping[str, Tolerancia] = MappingProxyType(
    {
        "servicios": Tolerancia(0),
        "materiales": Tolerancia(200),   # 2.00 %
        "flete": Tolerancia(300),        # 3.00 %
    }
)


@dataclass(frozen=True)
class Setup:
    """Configuración inmutable de la operación.

    Campos
    ------
    moneda_base:
        Moneda en la que se consolidan las comparaciones entre documentos de
        distinta moneda. Por omisión MXN.
    fuente_tipos_cambio:
        ``"documento"`` usa el tipo de cambio que declara cada CFDI/OC/pago
        (validado: MXN siempre 1, divisa mayor que 0). ``"setup"`` usa
        exclusivamente la tabla ``tipos_cambio`` y marca como bloqueo cualquier
        documento que declare otra tasa.
    tipos_cambio:
        Tabla ``moneda -> pesos mexicanos por una unidad`` (misma convención
        que el ``TipoCambio`` del CFDI). Obligatoria para la moneda base si no
        es MXN, y para toda divisa que se convierta cuando la fuente es
        ``"setup"``.
    tolerancias:
        Política por tipo de gasto. Un tipo de gasto que no esté aquí bloquea
        la conciliación: no se supone tolerancia cero en silencio.
    """

    moneda_base: str = "MXN"
    fuente_tipos_cambio: str = "documento"
    tipos_cambio: Mapping[str, Decimal] = field(default_factory=lambda: MappingProxyType({}))
    tolerancias: Mapping[str, Tolerancia] = field(
        default_factory=lambda: TOLERANCIAS_POR_DEFECTO
    )

    def __post_init__(self) -> None:
        base = _moneda(self.moneda_base)
        fuente = str(self.fuente_tipos_cambio or "").strip().lower()
        if fuente not in FUENTES_TIPO_CAMBIO:
            raise ConfiguracionInvalida(
                f"fuente_tipos_cambio debe ser una de {', '.join(FUENTES_TIPO_CAMBIO)}; "
                f"llegó {self.fuente_tipos_cambio!r}."
            )

        tasas: dict[str, Decimal] = {}
        for clave, valor in dict(self.tipos_cambio or {}).items():
            moneda = _moneda(clave)
            try:
                tasa = d(valor)
            except (TypeError, ValueError) as exc:
                raise ConfiguracionInvalida(
                    f"Tipo de cambio inválido para {moneda}: {valor!r}"
                ) from exc
            if tasa <= 0:
                raise ConfiguracionInvalida(
                    f"El tipo de cambio de {moneda} debe ser mayor que 0, no {tasa}."
                )
            if moneda == "MXN" and tasa != 1:
                raise ConfiguracionInvalida("MXN siempre lleva tipo de cambio 1.")
            tasas[moneda] = tasa

        if base != "MXN" and base not in tasas:
            raise ConfiguracionInvalida(
                f"Si la moneda base es {base}, Setup necesita su tipo de cambio "
                f"contra MXN (pesos por 1 {base})."
            )

        tolerancias: dict[str, Tolerancia] = {}
        for tipo, tolerancia in dict(self.tolerancias or {}).items():
            nombre = str(tipo or "").strip().lower()
            if not nombre:
                raise ConfiguracionInvalida("Un tipo de gasto en Setup llegó vacío.")
            if not isinstance(tolerancia, Tolerancia):
                raise ConfiguracionInvalida(
                    f"La tolerancia de '{nombre}' debe ser una Tolerancia, no {type(tolerancia).__name__}."
                )
            tolerancias[nombre] = tolerancia

        object.__setattr__(self, "moneda_base", base)
        object.__setattr__(self, "fuente_tipos_cambio", fuente)
        object.__setattr__(self, "tipos_cambio", MappingProxyType(tasas))
        object.__setattr__(self, "tolerancias", MappingProxyType(tolerancias))

    # --- consultas de política ---------------------------------------------
    def tolerancia_para(self, tipo_gasto: str) -> Tolerancia:
        clave = str(tipo_gasto or "").strip().lower()
        if clave not in self.tolerancias:
            configurados = ", ".join(sorted(self.tolerancias)) or "(ninguno)"
            raise TipoGastoNoConfigurado(
                f"El tipo de gasto '{tipo_gasto}' no está configurado en Setup. "
                f"Tipos configurados: {configurados}."
            )
        return self.tolerancias[clave]

    def validar_tasa_documento(self, moneda: str, tipo_cambio) -> None:
        """Valida la convención del CFDI: MXN=1, divisa > 0."""
        moneda = _moneda(moneda)
        tc = d(tipo_cambio)
        if moneda == "MXN":
            if tc != 1:
                raise TipoCambioInvalido(f"La moneda MXN debe llevar tipo de cambio 1, no {tc}.")
        elif tc <= 0:
            raise TipoCambioInvalido(
                f"La moneda {moneda} necesita un tipo de cambio mayor que 0, no {tc}."
            )

    def tasa_configurada_mxn(self, moneda: str) -> Fraction:
        """Pesos por una unidad de la moneda, tomados de la tabla del Setup."""
        moneda = _moneda(moneda)
        if moneda == "MXN":
            return Fraction(1)
        if moneda not in self.tipos_cambio:
            raise MonedaNoConfigurada(
                f"No hay tipo de cambio configurado en Setup para {moneda}."
            )
        return Fraction(self.tipos_cambio[moneda])

    def tasa_mxn_para(self, moneda: str, tipo_cambio_documento=1) -> Fraction:
        """Pesos por una unidad de la moneda, según la fuente configurada."""
        moneda = _moneda(moneda)
        if self.fuente_tipos_cambio == "setup":
            return self.tasa_configurada_mxn(moneda)
        self.validar_tasa_documento(moneda, tipo_cambio_documento)
        if moneda == "MXN":
            return Fraction(1)
        return Fraction(d(tipo_cambio_documento))

    def fraccion_en_base(self, importe, moneda: str, tipo_cambio_documento=1) -> Fraction:
        """Equivalente exacto en la moneda base, sin redondear."""
        moneda = _moneda(moneda)
        self.validar_tasa_documento(moneda, tipo_cambio_documento)
        valor = Fraction(d(importe))
        if moneda == self.moneda_base:
            return valor
        en_mxn = valor * self.tasa_mxn_para(moneda, tipo_cambio_documento)
        return en_mxn / self.tasa_configurada_mxn(self.moneda_base)

    def tasa_configurada_si_difiere(self, moneda: str, tipo_cambio_documento) -> Decimal | None:
        """En fuente ``setup``, devuelve la tasa configurada si el documento difiere.

        No aplica a MXN ni cuando la fuente es ``documento``. Si la moneda no
        está en la tabla, devuelve None: el bloqueo por moneda faltante salta al
        intentar convertir.
        """
        moneda = _moneda(moneda)
        if self.fuente_tipos_cambio != "setup" or moneda == "MXN":
            return None
        configurada = self.tipos_cambio.get(moneda)
        if configurada is None:
            return None
        return configurada if d(tipo_cambio_documento) != configurada else None

    # --- carga desde configuración -----------------------------------------
    @classmethod
    def desde_dict(cls, datos: Mapping | None) -> "Setup":
        if datos is None:
            return cls()
        if not isinstance(datos, Mapping):
            raise ConfiguracionInvalida("Setup debe ser un objeto con campos de configuración.")
        permitidas = {"moneda_base", "fuente_tipos_cambio", "tipos_cambio", "tolerancias"}
        desconocidas = set(datos) - permitidas
        if desconocidas:
            raise ConfiguracionInvalida(
                "Campos desconocidos en Setup: " + ", ".join(sorted(str(c) for c in desconocidas))
            )

        kwargs: dict = {}
        if "moneda_base" in datos:
            kwargs["moneda_base"] = datos["moneda_base"]
        if "fuente_tipos_cambio" in datos:
            kwargs["fuente_tipos_cambio"] = datos["fuente_tipos_cambio"]
        if "tipos_cambio" in datos:
            tabla = datos["tipos_cambio"]
            if not isinstance(tabla, Mapping):
                raise ConfiguracionInvalida("tipos_cambio debe ser un objeto moneda -> tasa.")
            kwargs["tipos_cambio"] = dict(tabla)
        if "tolerancias" in datos:
            tolerancias = datos["tolerancias"]
            if not isinstance(tolerancias, Mapping):
                raise ConfiguracionInvalida("tolerancias debe ser un objeto tipo_gasto -> tolerancia.")
            convertidas: dict[str, Tolerancia] = {}
            for tipo, valor in tolerancias.items():
                if isinstance(valor, Tolerancia):
                    convertidas[tipo] = valor
                elif isinstance(valor, Mapping):
                    desconocidas = set(valor) - {"puntos_base", "centavos_fijos"}
                    if desconocidas:
                        raise ConfiguracionInvalida(
                            f"Campos desconocidos en la tolerancia de '{tipo}': "
                            + ", ".join(sorted(str(c) for c in desconocidas))
                        )
                    convertidas[tipo] = Tolerancia(
                        puntos_base=valor.get("puntos_base", 0),
                        centavos_fijos=valor.get("centavos_fijos", CERO),
                    )
                else:
                    raise ConfiguracionInvalida(
                        f"La tolerancia de '{tipo}' debe ser un objeto con puntos_base y centavos_fijos."
                    )
            kwargs["tolerancias"] = convertidas
        return cls(**kwargs)


def cargar_setup(ruta: str | Path) -> Setup:
    """Lee el Setup de un archivo JSON y lo valida al arrancar."""
    datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    return Setup.desde_dict(datos)
