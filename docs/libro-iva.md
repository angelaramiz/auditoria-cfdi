# Libro de IVA (M7, primera rebanada)

Calcula el IVA **causado** y el IVA **acreditable** de una empresa para un mes
del calendario, con aritmética exacta en centavos y evidencia hasta factura,
concepto y pago. El respaldo bancario de los pagos PPD se documenta en
[conciliacion-bancaria.md](conciliacion-bancaria.md).

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/iva/libro?anio=2026&mes=11` | administrador, fiscalista, auditor | Devuelve el libro del mes con filas de evidencia, grupos por tasa, pendientes PPD, excluidas y cuadre |
| `PUT /api/v1/iva/facturas/{uuid}/tratamiento` | administrador, fiscalista | Marca una factura como `acreditable` o `no_acreditable` (con motivo obligatorio en este último caso) |
| `DELETE /api/v1/iva/facturas/{uuid}/tratamiento` | administrador, fiscalista | Regresa la factura al tratamiento por omisión (`acreditable`) |

La app de escritorio incluye una pantalla de este libro con periodos, tasas,
detalle por factura y tratamiento (ver [escritorio-modulos.md](escritorio-modulos.md)).

La empresa sale del RFC del inquilino: se consideran emitidas las facturas
cuyo `rfc_emisor` es la empresa y recibidas las de `rfc_receptor`. El
aislamiento por empresa sigue siendo RLS de PostgreSQL. Cada cambio de
tratamiento queda en la bitácora como `iva_tratamiento_cambiado` o
`iva_tratamiento_restablecido`.

## Reglas

| Concepto | Regla |
|---|---|
| Causado | Facturas emitidas tipo I suman y tipo E (nota de crédito) restan, en el mes de su fecha |
| Acreditable PUE | Facturas recibidas tipo I suman y tipo E restan, en el mes de su fecha; las marcadas no acreditables van aparte |
| Acreditable PPD | Se acredita en el mes del pago del complemento (REP), en proporción al importe pagado |
| Pagos parciales | Se usa un acumulado por factura y reparto por mayor residuo: la suma de pagos nunca deriva centavos y al pagar todo se acredita exactamente el IVA de la factura |
| Pendiente PPD | Las facturas PPD con IVA aún no acreditado aparecen en `pendiente_ppd` con lo pagado y lo que falta; no se acreditan dos veces en meses posteriores |
| Tasa | Se agrupa por 16%, 8%, 0%, exento y no objeto (`ObjetoImp 01`). Cualquier otra tasa se agrupa con su porcentaje y se marca `revisar: true` |
| Sin conceptos | La factura se reporta en el grupo `sin_desglose` con su cabecera y se marca para revisar |
| Diferencia cabecera vs conceptos | Se agrega una fila `ajuste_cabecera` por la diferencia exacta para que el libro cuadre con lo declarado; la factura queda listada en `cuadre.conceptos_no_cuadran` |
| Moneda extranjera | Por ahora se excluye con motivo visible en `excluidas`; no se inventan tipos de cambio |
| Canceladas | `estatus_sat` que empieza con «cancelad» (`cancelada` o `cancelado`) no suma en el libro; se lista en `excluidas` con motivo «factura cancelada ante el SAT» |
| No acreditable | El tratamiento es por factura; en PUE mueve sus filas y en PPD sus pagos proporcionales al bloque `no_acreditable` con el motivo capturado |
| Avisos de PUE en otro mes | Si una factura PUE recibida o emitida tiene un pago o cobro conciliado en banco en un mes distinto al de la factura, se lista en `avisos` del **mes de la factura** (no del mes del pago) con tipo `pue_pago_otro_mes`, fecha del movimiento, `importe_movimiento`, `diferencia` y `coincide_monto`; no se mueven importes ni periodo |
| Avisos de PUE sin respaldo | Una factura PUE del mes sin pago o cobro conciliado en banco al cierre se lista con tipo `pue_sin_pago_conciliado` y la fecha de corte **solo si la empresa tiene movimientos bancarios cargados (de cualquier mes)**. Si la empresa no tiene banco cargado, no se emite; con banco cargado solo en otro mes sí se avisa. No se mueve el libro |

## Forma de la respuesta

```json
{
  "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30", "empresa_rfc": "..."},
  "causado": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "acreditable": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "no_acreditable": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "pendiente_ppd": [],
  "pendiente_ppd_iva": "0.00",
  "pendiente_causar_iva": "0.00",
  "excluidas": [],
  "avisos": [],
  "cuadre": {"cuadra": true, "diferencias": "0.00", "conceptos_no_cuadran": []}
}
```

Cada aviso de `avisos` trae `tipo` (`pue_pago_otro_mes` o
`pue_sin_pago_conciliado`), `factura_uuid`, `direccion` (`pago` o `cobro`),
`bloque` (`acreditable` o `causado`), `fecha_factura`, contraparte, `base`,
`iva`, `total` y `mensaje`. En otro mes trae `fecha_pago` y `fechas_pago` con
la fecha del movimiento bancario conciliado, `importe_movimiento` (suma de los
movimientos conciliados en otro mes), `diferencia` (suma de la diferencia de
esas conciliaciones) y `coincide_monto` (`false` si el movimiento no cubre el
total de la factura o hay diferencia); el `mensaje` indica el importe del
movimiento y la diferencia, y aclara cuando no cubre el total. Sin respaldo
trae `fecha_corte`. El aviso de otro mes se publica solo en el mes de la
factura, donde el libro registra el importe; el mes del pago no repite el aviso
(por eso diciembre puede mostrar `avisos: 0` para una PUE de noviembre pagada
en diciembre). Son avisos: no cambian importes ni el periodo del libro. En la
Fuente de verdad el cruce con el libro de IVA de una PUE con pago conciliado en
otro mes queda `consistente` (no `confirmado`) mientras el fiscalista decide el
periodo; un hecho `consistente` deja el expediente en `parcial` aunque el resto
esté confirmado.

`pendiente_causar_iva` es el IVA causado de PPD emitidas aún pendiente de
causar; hoy vale `"0.00"` porque el libro sigue causando la PPD emitida en el
mes de su factura (no se cambia el cálculo). El evaluador de escenarios lo lee
con ese nombre fijo.

Cada fila trae `factura_uuid`, `factura_id`, `tipo`, `signo`, `fecha_factura`,
`metodo_pago`, `rfc_contraparte`, `grupo`, `tasa`, `concepto_id`,
`clave_prod_serv`, `descripcion`, `base`, `iva`, `origen` (`concepto`,
`sin_desglose`, `ajuste_cabecera` o `pago_ppd`), `revisar`, `motivo`,
`momento` (`factura` o `pago`), `tratamiento` y `pago` (con `uuid_rep`,
`fecha_pago`, `forma_pago`, `num_parcialidad`, `imp_pagado`, `moneda_dr`,
`saldo_insoluto` y `respaldo_bancario` cuando es PPD).

`pago.respaldo_bancario` es `null` si el REP todavía no está conciliado contra
un movimiento del estado de cuenta. Si ya lo está, trae `conciliado: true`,
`origen` (`automatica` o `manual`), `movimiento_id`, `fecha_movimiento`,
`tipo_movimiento`, `importe_movimiento`, `moneda`, `banco`, `cuenta_nombre`,
`cuenta`, `referencia`, `descripcion` y `conciliado_en`. El `cuadre` agrega
`ppd_pagos_con_respaldo_bancario` y `ppd_pagos_sin_respaldo_bancario`, contados
sobre los pagos PPD del periodo. El respaldo no cambia el IVA acreditable: es
evidencia trazable.

## Limitaciones de esta rebanada

- Solo facturas y pagos en MXN. Lo demás se lista en `excluidas`.
- La deducibilidad para ISR se maneja como marca manual por factura
  (`no_acreditable` con motivo); la clasificación contable completa llega con
  M8.
- En PPD con IEPS o retenciones, la base y el IVA se reparten en proporción al
  total pagado; el IEPS y las retenciones no forman parte de este libro.
- La conciliación bancaria está en su propia rebanada
  ([conciliacion-bancaria.md](conciliacion-bancaria.md)): lee estados de cuenta
  en Excel y CSV (no PDF), cruza facturas PUE y REP al centavo y enlaza el
  respaldo de los pagos PPD en `pago.respaldo_bancario`.

Pruebas: `python engine/pruebas_iva.py` y `python engine/pruebas_banco.py`
(unitarias y de integración con PostgreSQL usando los XML y REP de ejemplo). Las
migraciones son `db/migraciones/014_iva_tratamiento.sql` y
`db/migraciones/015_banco.sql`.
