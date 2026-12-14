# Conciliación exacta

La conciliación de tres vías (compromiso, factura y pago) se decide con fórmulas en código. Ningún modelo de lenguaje calcula, estima ni elige tolerancias, monedas o tipos de cambio durante la operación. La IA, si está encendida, solo puede leer el resultado y explicarlo.

## Reglas del dinero

| Regla | Cómo se implementa |
|---|---|
| Sin coma flotante | Todo importe es `Decimal` o entero de centavos; `dinero.d()` rechaza `float` y booleanos |
| Un solo redondeo | `ROUND_HALF_UP` a 2 decimales, una vez y al final (`dinero.q`) |
| Sumas exactas | Se suman centavos enteros (`int`); no hay deriva acumulada |
| Conversión de moneda | `Fraction` racional exacto; se redondea solo al reportar (`q_fraccion`) |
| Tipo de cambio | Pesos mexicanos por una unidad de la moneda, igual que el `TipoCambio` del CFDI |
| MXN | Siempre tipo de cambio `1`; cualquier otro valor es dato inválido |

`Concepto.importe`, `iva` e `ieps` también usan `ROUND_HALF_UP`. Antes mezclaban half-even (el modo por omisión de `Decimal`) con half-up en el motor fiscal; en un empate de medio centavo podían dar resultados distintos.

## Fórmulas

### Compromiso contra factura

Sea `F` el total de la factura y `O` el monto de la cotización u orden de compra.

- Misma moneda: `D = F - O`
- Moneda distinta: ambos importes se consolidan en `Setup.moneda_base` y `D = F_base - O_base`
- Tolerancia: `L = half_up(O_comparable × puntos_base / 10000) + centavos_fijos`
- Si `|D| > L`: bloqueo `CONC_DIFERENCIA_OC`
- Si `0 < |D| <= L`: alerta `CONC_TOLERANCIA`
- Si `D = 0`: sin hallazgo

La comparación se hace en centavos exactos. Ejemplos:

| OC | Tipo de gasto | Tolerancia `L` | Diferencia `D` | Resultado |
|---|---|---|---|---|
| $1,000.00 | materiales (200 pb = 2%) | $20.00 | $20.00 | Alerta `CONC_TOLERANCIA` |
| $1,000.00 | materiales (200 pb = 2%) | $20.00 | $20.01 | Bloqueo `CONC_DIFERENCIA_OC` |
| $333.33 | materiales (200 pb = 2%) | $6.67 (6.6666 redondeado) | $6.67 | Alerta dentro de tolerancia |
| $333.33 | materiales (200 pb = 2%) | $6.67 | $6.68 | Bloqueo `CONC_DIFERENCIA_OC` |
| $100.00 | servicios (0 pb + $0.50 fijos) | $0.50 | $0.50 | Alerta dentro de tolerancia |
| $100.00 | servicios (0 pb + $0.50 fijos) | $0.50 | $0.51 | Bloqueo `CONC_DIFERENCIA_OC` |

Las tolerancias por omisión viven en `Setup`: `servicios` 0, `materiales` 200 puntos base (2%), `flete` 300 puntos base (3%). Un tipo de gasto que no esté configurado bloquea con `CONC_TIPO_GASTO_NO_CONFIGURADO`; no se supone tolerancia cero en silencio.

### Pagos internos

`P = Σ convertir(pago.monto → moneda de la factura)` con fracciones exactas.

- Misma moneda del pago y la factura: manda el importe nominal. Un pago en dólares de una factura en dólares no se vuelve sobrepago porque el tipo de cambio histórico sea distinto.
- Moneda distinta: se cruza por la moneda base del `Setup`.
- Sobrepago si `P > total_factura` → bloqueo `CONC_SOBREPAGO`.
- PUE sin pagos registrados → alerta `CONC_PUE_SIN_PAGO`.
- PUE con `0 < P < total` → alerta `CONC_PUE_PAGO_PARCIAL`.
- PPD con pagos internos y doctos de REP en la misma moneda: debe cumplirse `P = Σ ImpPagado(REP)`; si no, bloqueo `CONC_PAGO_NO_COINCIDE`.

### Complemento de pago (REP)

Fórmulas del Complemento de Pago 2.0 del SAT:

- `ImpSaldoAnt`, `ImpPagado` e `ImpSaldoInsoluto` están en `MonedaDR` (la moneda de la factura).
- `ImpSaldoInsoluto = ImpSaldoAnt - ImpPagado`, exacto al centavo. Cualquier diferencia bloquea con `REP_SALDO_INSOLUTO`; ya no se tolera un centavo.
- `EquivalenciaDR` son unidades de `MonedaDR` por 1 unidad de `MonedaP`. Por eso el importe en moneda de pago es `ImpPagado / EquivalenciaDR` (se divide, no se multiplica). Ejemplo: factura en USD pagada en EUR; `EquivalenciaDR = 1.1147 USD/EUR`; `ImpPagado = 111.47 USD` equivale a `100 EUR`.
- `MontoTotalPagos` (nodo `Totales`) está en pesos: `Σ [(ImpPagado / EquivalenciaDR) × TipoCambioP]`, con `TipoCambioP = 1` cuando `MonedaP` es MXN.
- La división se hace con `Fraction`. Cada partida aporta su intervalo exacto de centavos `[piso, techo]`; el total declarado debe caer dentro de la suma de intervalos. Si no, bloqueo `REP_MONTO_TOTAL`.
- Misma moneda de pago y documento: `EquivalenciaDR` debe ser exactamente 1 (bloqueo `REP_EQUIVALENCIA` si no).
- `MonedaDR` debe coincidir con la moneda de la factura (bloqueo `REP_MONEDA_DR`).
- `MonedaP` MXN con `TipoCambioP` distinto de 1, o divisa con tipo de cambio ≤ 0: bloqueo `REP_TIPO_CAMBIO`.
- `ImpPagado <= 0`: bloqueo `REP_PAGO_INVALIDO`.

### Cadena de parcialidades

Para una factura PPD con varios REP, en la moneda de la factura y al centavo:

1. Las parcialidades son consecutivas: `k+1, k+2, ...`, donde `k = ctx.pagos_previos[uuid]`. Duplicadas o con hueco: bloqueo `REP_PARCIALIDAD`.
2. Si `k = 0`, `ImpSaldoAnt` de la primera parcialidad es igual al total de la factura.
3. `ImpSaldoAnt` de cada parcialidad siguiente es igual a `ImpSaldoInsoluto` de la anterior. Si no: bloqueo `REP_CADENA_SALDOS`.

Con (2), (3) y la aritmética de cada partida, el saldo final es determinista: `total - Σ ImpPagado`. Antes cada REP se validaba aislado y un eslabón roto entre dos REP pasaba desapercibido.

## Setup: se configura antes de operar

`configuracion.Setup` es inmutable y se valida al construirse. Contiene:

| Campo | Para qué |
|---|---|
| `moneda_base` | Moneda en la que se consolidan comparaciones entre monedas distintas (por omisión MXN) |
| `fuente_tipos_cambio` | `"documento"`: usa el `TipoCambio` declarado en cada CFDI/OC/pago. `"setup"`: usa solo la tabla del Setup y bloquea cualquier documento que declare otra tasa (`CONC_TIPO_CAMBIO_DISTINTO`) |
| `tipos_cambio` | Tabla `moneda -> pesos por una unidad`. Obligatoria para la moneda base si no es MXN, y para toda divisa que se convierta con fuente `"setup"` |
| `tolerancias` | Política por tipo de gasto: `puntos_base` (entero) y `centavos_fijos` |

Ejemplo de `setup.json`:

```json
{
  "moneda_base": "MXN",
  "fuente_tipos_cambio": "setup",
  "tipos_cambio": {
    "USD": "18.50",
    "EUR": "20.00"
  },
  "tolerancias": {
    "servicios": { "puntos_base": 0, "centavos_fijos": "0.00" },
    "materiales": { "puntos_base": 200 },
    "flete": { "puntos_base": 300 }
  }
}
```

Uso:

```bash
cd engine
python cfdi.py lote/ --auditar --setup setup.json
```

```python
from configuracion import Setup, Tolerancia, cargar_setup
from gates import auditar

setup = cargar_setup("setup.json")
auditoria = auditar(factura, contexto, tipo_gasto="materiales", setup=setup)
```

Errores de configuración (campo desconocido, moneda inválida, MXN con tasa distinta de 1, moneda base sin tasa contra MXN, tolerancia negativa o con decimales) se rechazan al arrancar con `ConfiguracionInvalida`. Si la fuente es `"setup"` y falta la tasa de una divisa que aparece en los datos, la conciliación bloquea con `CONC_MONEDA_INVALIDA`; no usa una tasa inventada.

## Evidencia numérica

`conciliacion.conciliar_detalle()` devuelve `ResultadoConciliacion` con:

- `oc`: folio, moneda de comparación, monto OC, monto factura, diferencia, tolerancia y si excede.
- `pagos`: moneda de la factura, total, pagado interno, pagado según REP, sobrepago y si tesorería coincide con los REP.
- `hallazgos`: la lista que consume la puerta G4.

`conciliar()` sigue devolviendo solo la lista de hallazgos para los llamadores existentes.

## Códigos nuevos o con severidad cambiada

| Código | Gravedad | Cuándo |
|---|---|---|
| `CONC_PUE_PAGO_PARCIAL` | ALERTA | Factura PUE con pago registrado menor al total |
| `CONC_PAGO_NO_COINCIDE` | BLOQUEO | Tesorería y REP no suman lo mismo |
| `CONC_MONEDA_INVALIDA` | BLOQUEO | Moneda o tipo de cambio inválido, o divisa sin configurar en Setup |
| `CONC_TIPO_CAMBIO_DISTINTO` | BLOQUEO | Fuente `setup`: el documento declara otra tasa |
| `CONC_TIPO_GASTO_NO_CONFIGURADO` | BLOQUEO | El tipo de gasto no está en el Setup |
| `REP_CADENA_SALDOS` | BLOQUEO | Saldo anterior de una parcialidad no cuadra con el insoluto previo o con el total |
| `REP_PAGO_INVALIDO` | BLOQUEO | `ImpPagado <= 0` |
| `REP_TIPO_CAMBIO` | BLOQUEO | Tipo de cambio inválido en el REP |
| `REP_MONEDA_DR` | BLOQUEO (antes ALERTA) | Moneda del documento relacionado distinta a la factura |
| `REP_EQUIVALENCIA` | BLOQUEO (antes ALERTA) | Equivalencia distinta de 1 con misma moneda |

`REP_SALDO_INSOLUTO` ahora exige igualdad exacta al centavo. `REP_MONTO_TOTAL` reporta el intervalo esperado cuando hay conversión de divisa, por ejemplo `entre $1,849.99 y $1,850.00`.

## Pruebas

```bash
cd engine
python pruebas_conciliacion.py
python pruebas.py
python pruebas_cfdi.py
python pruebas_simulador.py
python evals.py
```

`pruebas_conciliacion.py` incluye:

- Límites de tolerancia al centavo (dentro alerta, un centavo más bloquea).
- Conversión USD/MXN/EUR con moneda base MXN, EUR y USD.
- REP en USD, en MXN sobre factura USD y en EUR sobre factura USD.
- Cadena de parcialidades correcta, con eslabón roto, con hueco, duplicada y con pagos previos.
- Tesorería contra REP.
- Setup inmutable, carga desde JSON y rechazo de configuraciones inválidas.
- 2,000 casos aleatorios de tolerancia, 1,000 cadenas aleatorias de parcialidades y 500 facturas USD pagadas en MXN, con la verdad calculada en centavos enteros por la prueba, no por el código bajo prueba.

## Límites conocidos

- Todos los importes se manejan a 2 decimales, como los importes del CFDI. Monedas sin dos decimales (por ejemplo JPY) no están soportadas.
- El modelo consolida un REP con varios nodos `Pago` en un solo complemento. Eso es exacto si todos comparten moneda y tipo de cambio (`MonedaP`, `TipoCambioP`). Si vienen en monedas o tasas distintas, el parser bloquea con `XML_REP_MULTIPAGO_MIXTO`: no se suman importes heterogéneos a ciegas. Queda pendiente modelar cada `Pago` por separado para auditar REP mixtos en detalle.
- `Setup` no descarga tipos de cambio del DOF: la tabla se configura y versiona. La fuente `"documento"` usa el `TipoCambio` timbrado de cada CFDI, que es la práctica fiscal estándar.
- La tolerancia contra OC compara el total de la factura contra el monto de la cotización. La comparación línea por línea (cantidad y precio unitario) requiere que la OC tenga partidas en el dominio; hoy `Cotizacion` solo guarda el monto.
