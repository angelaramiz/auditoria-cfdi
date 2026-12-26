# Libro de IVA (M7, primera rebanada)

Calcula el IVA **causado** y el IVA **acreditable** de una empresa para un mes
del calendario, con aritmética exacta en centavos y evidencia hasta factura,
concepto y pago. El respaldo bancario de los pagos PPD se documenta en
[conciliacion-bancaria.md](conciliacion-bancaria.md).

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/iva/libro?anio=2026&mes=11` | administrador, fiscalista, auditor | Devuelve el libro del mes con filas de evidencia, grupos por tasa, pendientes PPD y PUE, excluidas y cuadre |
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
| Causado | Facturas emitidas tipo I suman y tipo E (nota de crédito) restan, en el mes de su fecha. Excepción 24-dic-2026: la venta PUE con cobro conciliado en banco cuyo `importe_objetivo` es el total de la factura, con diferencia 0 y con el reparto completo del movimiento (la suma asignada por movimiento coincide con su importe), se causa en el mes del cobro; si la factura y el cobro caen en meses distintos, entra en el mes del cobro y sale del mes de la factura. Un abono puede estar repartido entre varias facturas PUE y cada una se mueve por su asignación. Cada factura cuenta una sola vez. Cobro parcial, excedido o sin cobro conciliado conserva el cálculo anterior con su aviso |
| Acreditable PUE | Facturas recibidas tipo I suman y tipo E restan, en el mes de su fecha; las marcadas no acreditables van aparte. Excepción 24-dic-2026: una PUE recibida sin pago conciliado en banco, con la empresa con banco cargado y forma de pago bancaria (02, 03, 04, 28, 29 o 31), no se acredita en el mes; su IVA queda en `pendiente_pue` con aviso `pue_sin_pago_conciliado`. Si no hay banco cargado o la forma de pago no pasa por banco (por ejemplo efectivo), se conserva el cálculo actual con aviso `pue_pago_no_verificable`. Si el pago está conciliado en otro mes, caso 3 pendiente de criterio, se conserva el cálculo actual con aviso `pue_pago_otro_mes` |
| Acreditable PPD | Se acredita en el mes del pago del complemento (REP), en proporción al importe pagado del total original de la factura |
| Nota de crédito sobre PPD | Si una nota recibida está relacionada con una PPD (`uuid_relacionado`), nota y pago caen en el mismo mes, la nota es anterior al pago, no excede el saldo, es del mismo RFC emisor que la PPD y su proporción de IVA coincide con la de la PPD, la nota reduce el saldo pendiente: no se resta otra vez como fila negativa y el pago conserva su proporción sobre el total original. La proporción se compara con una sola tolerancia de redondeo por concepto para todos los casos (tasa única, tasas mezcladas o sin conceptos): se admite medio centavo de IVA por cada concepto de la PPD prorrateado por la base de la nota, más medio centavo por cada concepto de la nota, con mínimo un centavo de IVA (en enteros: `2*abs(iva_nota*base_ppd - iva_ppd*base_nota) <= max(2*base_ppd, n_nota*base_ppd + n_ppd*base_nota)`); no se exige igualdad exacta de proporciones. Así entran las notas proporcionales de facturas con bonificaciones o devoluciones, incluso con tasas mezcladas y redondeo por renglón. Si el emisor es distinto o la proporción de IVA difiere más de esa tolerancia, la regla no se aplica: la nota sigue como fila negativa general y se emite `nota_ppd_no_aplicada` con `motivo_no_aplicacion` (`emisor_distinto` o `proporcion_iva_distinta`); el reparto de tasas mezcladas queda para el fiscalista. Límite conocido: una nota de otra tasa de pocos centavos (0.06 al 0 % contra 16 % con 1 renglón; 3.12 con 100 renglones) puede entrar sin aviso; el efecto es de alrededor de medio centavo de IVA por renglón de la nota, con mínimo un centavo, y se acumula con varias notas (20 notas de 0.06 al 0 % pueden dejar 0.17 sin aviso). Los pagos acumulados más las notas aplicadas nunca acreditan más que el total de la PPD: el exceso no se acredita y se emite `ppd_pago_excede_total`. El pendiente negativo no se oculta |
| Pagos parciales | Se usa un acumulado por factura y reparto por mayor residuo: la suma de pagos nunca deriva centavos y al pagar todo se acredita exactamente el IVA de la factura. Con notas aplicadas, la capacidad de pago acumulada se limita al total menos las notas |
| Pendiente PPD | Las facturas PPD con IVA aún no acreditado aparecen en `pendiente_ppd` con lo pagado y lo que falta; no se acreditan dos veces en meses posteriores. Si hay notas aplicadas se descuentan del pendiente y se reportan en `notas_ppd_aplicadas`. Un pendiente negativo no se convierte en cero: se muestra para revisión |
| Pendiente PUE | Las PUE recibidas sin pago conciliado que no se acreditaron aparecen en `pendiente_pue` con su base, IVA total e IVA pendiente; no se mandan a `no_acreditable`. `pendiente_pue_iva` totaliza ese IVA |
| Tasa y ObjetoImp | Se agrupa por 16%, 8%, 0%, exento, no objeto (`ObjetoImp 01`), objeto 03 (`objeto_imp_03`) y objeto 04 (`objeto_imp_04`). Cualquier otra tasa se agrupa con su porcentaje y se marca `revisar: true`. Los conceptos 01, 03 y 04 no trasladan IVA al libro |
| Sin conceptos | La factura se reporta en el grupo `sin_desglose` con su cabecera y se marca para revisar |
| Diferencia cabecera vs conceptos | Se agrega una fila `ajuste_cabecera` por la diferencia exacta para que el libro cuadre con lo declarado. Si la base coincide y la diferencia de IVA es hasta 0.01 (en valor absoluto), se acepta: el ajuste queda visible con `revisar: false` y la factura no va a `cuadre.conceptos_no_cuadran`. Con 0.02 o más, o cualquier diferencia de base, la factura queda en `conceptos_no_cuadran` y el ajuste con `revisar: true` |
| Moneda extranjera | Por ahora se excluye con motivo visible en `excluidas`; no se inventan tipos de cambio |
| Canceladas | `estatus_sat` que empieza con «cancelad» (`cancelada` o `cancelado`) no suma en el libro; se lista en `excluidas` con motivo «factura cancelada ante el SAT» |
| No acreditable | El tratamiento es por factura; en PUE mueve sus filas y en PPD sus pagos proporcionales al bloque `no_acreditable` con el motivo capturado |
| Avisos de PUE en otro mes | Si una PUE tiene pago o cobro conciliado en banco en un mes distinto al de la factura: en la venta PUE con cobro total y diferencia 0 se mueve el causado al mes del cobro; en los demás casos (PUE recibida, o cobro emitido parcial o excedido) se conserva el cálculo anterior y se lista `pue_pago_otro_mes` en el mes de la factura con `fecha_pago`, `fechas_pago`, `importe_movimiento`, `diferencia` y `coincide_monto` |
| Avisos de PUE sin respaldo | Una PUE del mes sin pago o cobro conciliado en banco al cierre se lista con `pue_sin_pago_conciliado` y `fecha_corte` solo si la empresa tiene movimientos bancarios cargados (de cualquier mes). En la PUE recibida que va a `pendiente_pue` el aviso trae `en_pendiente_pue: true`; en los demás casos la factura sigue el cálculo anterior. Si la empresa no tiene banco cargado, o la PUE recibida es en efectivo u otra forma no bancaria, se emite `pue_pago_no_verificable` y se conserva el cálculo actual |
| Reclasificados | `reclasificados.causado` lista las ventas PUE que salen (`direccion: "sale"`, con `periodo_causado`) o entran (`direccion: "entra"`, con `periodo_origen`) al causado del mes por cobro conciliado en otro mes |

## Forma de la respuesta

```json
{
  "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30", "empresa_rfc": "..."},
  "causado": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "acreditable": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "no_acreditable": {"total_base": "...", "total_iva": "...", "por_tasa": {}, "filas": []},
  "pendiente_ppd": [],
  "pendiente_ppd_iva": "0.00",
  "pendiente_pue": [],
  "pendiente_pue_iva": "0.00",
  "notas_ppd_aplicadas": [],
  "reclasificados": {"causado": []},
  "pendiente_causar_iva": "0.00",
  "excluidas": [],
  "avisos": [],
  "cuadre": {"cuadra": true, "diferencias": "0.00", "conceptos_no_cuadran": []}
}
```

Cada aviso de `avisos` trae `tipo` (`pue_pago_otro_mes`,
`pue_sin_pago_conciliado`, `pue_pago_no_verificable`,
`nota_ppd_no_aplicada`, `ppd_pago_excede_total` o
`rep_estatus_sin_consultar`), `factura_uuid` y `mensaje`; los de PUE agregan
`direccion` (`pago` o `cobro`), `bloque` (`acreditable` o `causado`),
`fecha_factura`, contraparte, `base`, `iva` y `total`.
En otro mes trae `fecha_pago` y `fechas_pago` con la fecha del movimiento
bancario conciliado, `importe_movimiento` (suma de los importes asignados a la
factura; en un reparto 1:N es su `importe_objetivo`), `diferencia` (suma de la
diferencia de esas conciliaciones) y `coincide_monto` (`false` si el importe
asignado no cubre el total de la factura o hay diferencia); el `mensaje` indica
el importe y la diferencia, y aclara cuando no cubre o excede el total. Sin
respaldo trae `fecha_corte`; si la PUE recibida quedó en `pendiente_pue`, trae
`en_pendiente_pue: true`. Sin banco o con forma de pago no bancaria,
`pue_pago_no_verificable` trae `motivo_no_verificacion`. El aviso de otro mes de
los casos que no se mueven se publica solo en el mes de la factura. En la venta
PUE que sí se mueve al mes del cobro no queda el aviso de otro mes: la factura
aparece en el causado del mes del cobro. `nota_ppd_no_aplicada` trae
`factura_uuid` (la nota), `uuid_relacionado`, `fecha`, `base`, `iva`, `total`,
`motivo_no_aplicacion` y `mensaje`; se publica en el mes de la nota.
`ppd_pago_excede_total` trae `fecha_factura`, `rfc_contraparte`,
`nombre_contraparte`, `total`, `pagado_acumulado`, `notas_aplicadas` y
`exceso`; se publica en el mes en que hay pagos y el acumulado supera el total.

En la Fuente de verdad, el cruce `iva_libro` de una PUE con aviso
`pue_pago_otro_mes` o `pue_pago_no_verificable` queda `consistente`, no
`confirmado`. Una venta PUE cobrada en otro mes se busca en el libro del mes del
cobro. Una PUE recibida en `pendiente_pue` queda `consistente` con su IVA
pendiente de comprobar pago. Una nota aplicada al saldo de una PPD relacionada
queda `consistente` y no se acusa como factura faltante.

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
evidencia.

`notas_ppd_aplicadas` lista las notas de crédito recibidas que redujeron el
saldo de una PPD relacionada (`factura_uuid`, `uuid_relacionado`, `fecha`,
`base`, `iva`, `total`, `motivo`). Las notas con IVA ya redondeado sí entran
cuando su proporción coincide con la de la PPD: la proporción se compara con
una sola tolerancia de redondeo por concepto, válida para tasa única, tasas
mezcladas o sin conceptos. Se admite medio centavo de IVA por cada concepto de
la PPD prorrateado por la base de la nota, más medio centavo por cada concepto
de la nota, con mínimo un centavo de IVA (por ejemplo, una PPD de 1234.57 más
197.53 con nota de 100.00 más 16.00, o una PPD de 40 conceptos al 16 %
redondeados uno a uno con nota de parte de ellos; en ese caso puede quedar un
centavo de pendiente). La misma regla cubre notas proporcionales de facturas
con bonificaciones o devoluciones, incluso con tasas mezcladas y redondeo por
renglón (por ejemplo, una PPD de 41 conceptos 16 % y 0 % con bonificación
pareja del 10 % por renglón aplica su nota y deja un residuo acotado por la
tolerancia). Límite conocido: una nota de otra tasa de pocos centavos (hasta
0.06 al 0 % contra 16 % con 1 renglón y 3.12 con 100 renglones) puede entrar
sin aviso; el efecto es de alrededor de medio centavo de IVA por renglón de
la nota, con mínimo un centavo, y se acumula con varias notas (20 notas de
0.06 al 0 % pueden dejar 0.17 sin aviso). Las notas rechazadas por emisor o
por proporción de IVA distinta más allá de esa tolerancia no entran ahí y se
conservan como fila negativa general más su aviso; el reparto de tasas
mezcladas sigue pendiente del fiscalista.
`pendiente_ppd` incluye `iva_notas_credito` cuando hay notas aplicadas.
`reclasificados.causado` documenta las ventas PUE que salen o entran al causado
del mes, incluidas las que forman parte de un abono repartido entre varias.

### Mensajes de criterios pendientes

Se conserva el aviso y el cálculo anterior para los casos aún no decididos:
PUE recibida pagada en otro mes (caso 3), venta PUE con cobro parcial, excedido
o sin cobro conciliado, PUE recibida en efectivo o sin banco cargado, y las
notas fuera del límite del caso 4 (sin relación, en otro mes, después del pago
o mayores que el saldo). Las notas de otro emisor o con proporción de IVA
distinta más allá de la tolerancia no aplican la regla del caso 4 y salen con
`nota_ppd_no_aplicada`; el
exceso de pagos más notas sale con `ppd_pago_excede_total`. El mensaje de
`pue_pago_otro_mes` sigue diciendo que el cambio de periodo queda pendiente del
criterio del fiscalista. En los casos ya decididos el mensaje se ajustó para no
presentarlos como pendientes.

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
- Los casos 1, 2, 3, 5, 6, 7, 8 y 12 del cuestionario del fiscalista siguen sin
  programar; no se cambió su comportamiento.

Pruebas: `python engine/pruebas_iva.py` y `python engine/pruebas_iva_criterios.py`
(unitarias y de integración con PostgreSQL usando XML y REP de ejemplo). Las
migraciones son `db/migraciones/014_iva_tratamiento.sql` y
`db/migraciones/015_banco.sql`; no hubo migración nueva en esta entrega.
