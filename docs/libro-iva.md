# Libro de IVA (M7) con criterios H1-F2

Calcula el IVA **causado** y el **acreditable** de una empresa para un mes del
calendario, con aritmética exacta en centavos y evidencia hasta factura,
concepto y pago. El respaldo bancario de los pagos PPD se documenta en
[conciliacion-bancaria.md](conciliacion-bancaria.md).

**Estado:** reglas H1-F2 aprobadas por Ángel el 27-dic-2026 (paquete de 33
criterios, precisión de D3/C2/C3/A3, combustibles ampliados y tope de efectivo
por total de factura). Todo vive en rama; sin merge, PR, deploy ni SQL en
producción. La migración aditiva es `042_rep_estatus.sql`.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/iva/libro?anio=2026&mes=11` | administrador, fiscalista, auditor | Devuelve el libro del mes con filas de evidencia, grupos por tasa, pendientes PPD, PUE y de causar, excluidas y avisos |
| `PUT /api/v1/iva/facturas/{uuid}/tratamiento` | administrador, fiscalista | Marca una factura como `acreditable` o `no_acreditable` (con motivo obligatorio en este último caso) |
| `DELETE /api/v1/iva/facturas/{uuid}/tratamiento` | administrador, fiscalista | Regresa la factura al tratamiento por omisión (`acreditable`) |
| `POST /api/v1/iva/notas/{uuid}/vincular` | administrador, fiscalista | Vincula manualmente una nota de crédito recibida (tipo E) a una PPD recibida del mismo proveedor (A6) |
| `DELETE /api/v1/iva/notas/{uuid}/vincular` | administrador, fiscalista | Quita el vínculo manual de la nota |
| `POST /api/v1/iva/reps/{uuid_rep}/estatus` | administrador, fiscalista | Registra la consulta de estatus de un REP (`vigente`, `cancelado` o `no_encontrado`) con historial para REP-1 a REP-5 |

Cada cambio de tratamiento, vínculo o estatus queda en la bitácora
(`iva_tratamiento_cambiado`, `iva_tratamiento_restablecido`,
`iva_nota_vinculada`, `iva_nota_desvinculada`,
`iva_rep_estatus_registrado`) sin secretos.

La app de escritorio incluye una pantalla de este libro con periodos, tasas,
detalle por factura, avisos y tratamiento (ver
[escritorio-modulos.md](escritorio-modulos.md)). La empresa sale del RFC del
inquilino: se consideran emitidas las facturas cuyo `rfc_emisor` es la empresa
y recibidas las de `rfc_receptor`. El aislamiento por empresa sigue siendo RLS
de PostgreSQL.

## Reglas H1-F2

| Concepto | Regla |
|---|---|
| Causado al cobro | El IVA de las ventas se causa cuando se cobra efectivamente (LIVA art. 1-B): PPD emitidas por sus REP y PUE emitidas por su cobro conciliado en banco; las ventas PUE cobradas en efectivo (forma 01) causan el IVA completo en el mes de la factura (H-6). Si la factura y el cobro caen en meses distintos, entra en el mes del cobro y no en el de la factura. Las notas emitidas relacionadas reducen primero el saldo por cobrar; una nota nunca deja causado negativo si la venta aún no se cobra. Las notas sin relación con una factura emitida restan en su mes como antes. `pendiente_causar_iva` es el IVA neto de ventas aún no cobrado y `pendiente_causar` su detalle. |
| Venta PPD | El cobro sale de los documentos del REP (mismo RFC emisor/receptor). Pagos parciales: se causa en proporción a lo cobrado con acumulado y reparto por mayor residuo; el último pago absorbe el redondeo (773.33 + 773.33 + 773.34 dan 106.67, 106.66 y 106.67). Pagos que exceden el total no se causan y avisan `ppd_pago_excede_total`. |
| Venta PUE | **Formas bancarias (distintas de 01):** se causa en el mes del cobro conciliado, total, parcial o excedido. Parcial (A1): causa la proporción (1,000 de 1,160 → 137.93 y base 862.07), el resto queda pendiente. Excedido (A2): causa el total una vez y el exceso queda como partida sin aplicar con aviso `pue_cobro_excede_total` (incluye base e IVA sugeridos del exceso, sin sumarlos). Si no hay cobro conciliado: con extracto que cubra el mes, forma de pago bancaria y mes terminado **no se causa** y queda pendiente con aviso `pue_sin_pago_conciliado` («revisar si debió ser PPD»); si no hay extracto que cubra el mes (precisión de Ángel), el mes está en curso o la forma de pago no pasa por banco, **se causa en el mes de la factura con aviso** `pue_sin_cobro_confirmado`. **Venta PUE en efectivo (forma 01, H-6):** causa el IVA completo en el mes de la factura conforme a LIVA art. 1-B, sin esperar ni prorratear por el depósito bancario. El depósito conciliado es solo evidencia y aviso: si es parcial, posterior o no coincide con el total, se emite `pue_sin_cobro_confirmado` sin cambiar el mes ni el monto del IVA causado; si coincide completo en el mismo mes no hay aviso. Con notas relacionadas la nota ajusta donde corresponde (efectivo 1,160 + nota 580 mismo mes → 80.00; nota en diciembre → nov 160.00 / dic −80.00; depósito parcial 580 más nota 580 el mismo mes → 80.00; transferencia con cobro parcial de 580 sigue en 80.00 causados y 80.00 pendientes). Cobro anterior a la factura (A12, formas bancarias): se causa en el mes del cobro con aviso `cobro_anterior_a_factura`. La ausencia de cobro se decide por cobros reales, no por eventos (H-1): si solo hay notas relacionadas y ningún cobro conciliado, la venta PUE se causa con aviso `pue_sin_cobro_confirmado` y la nota ajusta donde corresponde (efectivo 1,160 + nota 580 mismo mes → 80.00; nov 160 / dic −80; transferencia sin extracto + nota 116 → 144.00 con aviso). |
| Acreditable PUE | El IVA de una PUE recibida se acredita cuando se paga y se puede comprobar: en el mes del pago conciliado en banco y en proporción a lo pagado (A9). Si el pago es de otro mes (caso 3), no se acredita en el mes de la factura: queda en `pendiente_pue` con aviso `pue_pago_otro_mes` y se acredita en el mes del pago. Si no hay pago conciliado queda pendiente con aviso `pue_sin_pago_conciliado` (motivo `sin_estado_de_cuenta` si el mes de la factura no tiene un estado de cuenta que cubra el mes, `sin_pago_conciliado` si el extracto cubre pero no hay pago). «Banco cargado» para un mes es que la unión de los estados de cuenta de todas las cuentas de la empresa cubra realmente ese mes: debe empezar y terminar a no más de 5 días de las orillas del mes y no tener huecos mayores a 5 días (H-2, opción A). En noviembre cubre si empieza a más tardar el 6 y termina a partir del 25; un hueco de 5 días sin cubrir pasa y uno de 6 no: 3 al 27, 6 al 25, 1-15 más 16-30 y 1-10 más 16-30 cubren; 1 al 15, 16 al 30, 7 al 30, 1 al 24, 1-10 más 17-30 y 25-oct a 1-nov no cubren. En febrero (28 días) 1 al 23 cubre y 1 al 22 no; el mismo criterio de orillas y huecos se aplica a la duración real de cada mes. Las PUE con IVA cero (exentas, 0 %, no objeto, objeto 03/04) se listan en el mes de la factura porque no hay IVA que comprobar. |
| Acreditable PPD | Se acredita en el mes del pago del REP, en proporción al importe pagado del total original de la factura, con acumulado por factura y reparto por mayor residuo. Las notas relacionadas reducen primero el saldo por pagar. Si el pago es en efectivo (forma 01) y el **total de la factura** excede $2,000.00, no es acreditable (ver Efectivo). Las formas distintas de 01 no aplican la regla de efectivo (H-3). |
| Notas de crédito recibidas | Una nota relacionada con una PPD o PUE recibida se aplica al saldo insoluto antes del pago: si llega antes del pago (aunque sea en otro mes, caso 5) reduce el pendiente y no genera fila negativa; si llega el mismo día que el pago, la nota va primero (A10); si llega después de pagado (caso 6) o excede el saldo (caso 7), la parte absorbida reduce el pendiente y el excedente resta en el mes de la nota con fila negativa (por ejemplo, −160.00 y base −1,000.00). Se compara la proporción de IVA con una sola tolerancia de redondeo por concepto (N5): `2*abs(iva_nota*base_fact - iva_fact*base_nota) <= max(2*base_fact, n_nota*base_fact + n_fact*base_nota)`; si el emisor es distinto o la proporción difiere más de la tolerancia, la nota no se aplica al saldo, sale como fila negativa general y se avisa `nota_ppd_no_aplicada` (`emisor_distinto` o `proporcion_iva_distinta`, por ejemplo A7: acreditable −42.96 y pendiente 42.96). Límite conocido de la tolerancia: notas de otra tasa de pocos centavos pueden entrar sin aviso (hasta 0.06 con 1 renglón y 3.12 con 100 renglones; alrededor de medio centavo de IVA por renglón de la nota, con mínimo un centavo, y se acumula). |
| Nota sin relación (A6) | Sin `uuid_relacionado` no se aplica en automático al saldo (queda como fila negativa y no cambia el pendiente). El usuario puede vincularla manualmente a una PPD del mismo proveedor con `POST /api/v1/iva/notas/{uuid}/vincular`; desde entonces se trata como relacionada y `notas_ppd_aplicadas` la marca con `vinculo_manual: true`. |
| Pendiente PPD | Las facturas PPD con IVA aún no acreditado aparecen en `pendiente_ppd` con lo pagado y lo que falta; no se acreditan dos veces en meses posteriores. Si hay notas aplicadas se descuentan del pendiente y se reportan en `notas_ppd_aplicadas`. Un pendiente negativo no se convierte en cero: se muestra para revisión. |
| Pendiente PUE | Las PUE recibidas con IVA no acreditado todavía (sin pago, pago parcial o pago en otro mes) aparecen en `pendiente_pue` con base, IVA total e IVA pendiente; no se mandan a `no_acreditable` salvo regla de efectivo/combustible o marca manual. `pendiente_pue_iva` totaliza ese IVA. |
| Efectivo (LISR art. 27 fr. III) | En PUE recibida con forma de pago 01: si el total de la factura es mayor a $2,000.00, el IVA completo va a `no_acreditable` con motivo «Pago en efectivo mayor a $2,000.00 (total de la factura)» y no queda pendiente; si es hasta $2,000.00, se acredita con aviso `pago_efectivo`. En PPD/REP el tope se mide por el **total de la factura**, no por la parcialidad: una factura de $11,600.00 pagada en dos parcialidades de $5,800.00 en efectivo no es acreditable; una de $1,160.00 pagada en efectivo sí acredita con aviso. La regla automática aplica solo a la forma 01 (H-3). Formas distintas de 01 (05 monedero, 06, 08, 17, 30, 99, etc.) no aplican el tope de efectivo ni el bloqueo de combustible: en PUE recibida solo acreditan si hay pago conciliado en banco y, si no lo hay, quedan pendientes en `pendiente_pue`; en PPD/REP se tratan como pago comprobado. Ampliar la regla a otras formas requiere criterio de Ángel. |
| Combustibles | Se reconocen por `ClaveProdServ` de los conceptos: familia **15101500 a 15101515** más **15111510** (gas LP), **15111501** (propano), **15111512** (gas natural), **15111511** (GNL), **15101801** (biodiésel) y **78181701** (abastecimiento de combustible a vehículos). **83101601** (gas natural de red) queda fuera. Un combustible pagado en efectivo (forma 01) nunca es acreditable, aunque no pase de $2,000.00; pagado por banco o con forma distinta de 01 y pago conciliado sigue la regla general (H-3). La lista está en constantes fáciles de ampliar en `engine/iva.py`. |
| Tasa 8% fronteriza (caso 12) | No se recalcula la tasa ni se pone 0 % en automático: se acredita el IVA del CFDI (80.00 por cada 1,000.00). Si no se comprueba región fronteriza se emite aviso `tasa_8_sin_comprobar`; si se comprueba (lugar de expedición capturado de un municipio fronterizo, vigencia 2026 y concepto no excluido), no hay aviso. En ventas de la empresa siempre queda aviso porque el sistema no guarda el aviso de estímulo presentado. `facturas.lugar_expedicion` se guarda desde el XML (5 caracteres). |
| REP (REP-1 a REP-5) | `complementos_pago.estatus_sat` puede ser `NULL` (sin consultar), `vigente`, `cancelado` o `no_encontrado`; cada consulta se guarda en `sat_estatus_rep`. Sin consultar: se acredita/causa con aviso `rep_estatus_sin_consultar`. Cancelado (REP-1): el pago no cuenta, se quita el IVA del mes del pago, vuelve el pendiente y se lista en `reps_excluidos` con aviso `rep_cancelado`. No encontrado (REP-4): la primera consulta se acredita con aviso `rep_no_encontrado_primera`; solo si se repite en una segunda consulta en otra fecha deja de acreditar con `rep_no_encontrado_reiterado`. Sustitución (REP-5): un REP sustituto cancelado no cuenta; si el original sigue vigente cuenta el original. Si el original se cancela y el sustituto queda vigente, cuenta el sustituto. Las «otras fechas» de REP-4 se comparan por día calendario en hora de México (`ZONA_MEXICO`, America/Mexico_City), aunque la sesión de base esté en UTC (H-4): 17:00 y 19:00 del mismo día de México son una sola fecha; dos días distintos de México son dos. REP-2: si el mes ya se declaró, la diferencia se corrige con complementaria de ese mes y no se resta en el mes en curso. |
| Pagos parciales | Acumulado por factura y reparto por mayor residuo: la suma de pagos nunca deriva centavos y al pagar todo se acredita exactamente el IVA de la factura. Con notas aplicadas, la capacidad de pago acumulada se limita al total menos las notas. |
| Tasa y ObjetoImp | Se agrupa por 16%, 8%, 0%, exento, no objeto (`ObjetoImp 01`), objeto 03 (`objeto_imp_03`) y objeto 04 (`objeto_imp_04`). Cualquier otra tasa se agrupa con su porcentaje y se marca `revisar: true`. Los conceptos 01, 03 y 04 no trasladan IVA al libro. |
| Sin conceptos | La factura se reporta en el grupo `sin_desglose` con su cabecera y se marca para revisar. |
| Diferencia cabecera vs conceptos | Se agrega una fila `ajuste_cabecera` por la diferencia exacta para que el libro cuadre con lo declarado. Si la base coincide y la diferencia de IVA es hasta 0.01 (en valor absoluto), se acepta con `revisar: false`; con 0.02 o más, o cualquier diferencia de base, la factura queda en `conceptos_no_cuadran` y el ajuste con `revisar: true`. |
| Moneda extranjera y canceladas | Se excluyen con motivo visible en `excluidas`; no se inventan tipos de cambio. `estatus_sat` que empieza con «cancelad» no suma. |
| No acreditable manual | El tratamiento es por factura: PUE mueve sus filas al bloque `no_acreditable` en el mes de la factura; PPD mueve sus pagos proporcionales al bloque con el motivo capturado. Los motivos automáticos de efectivo/combustible se muestran en el mismo bloque. |
| Meses cerrados y declaraciones | El libro se calcula con los criterios vigentes para meses abiertos. Un mes ya cerrado conserva la foto y su declaración: no se recalcula en silencio. En Contabilidad, la comparación de la foto contra el libro vivo (`diferencias_iva`) muestra la diferencia por bloque, tasa y campo; si el cambio afecta un mes declarado se corrige con declaración complementaria de ese mes (CFF art. 32), y los efectos que la ley ubica en un mes posterior (pago, nota) se muestran en ese mes. Reabrir un mes cerrado requiere rol autorizado y motivo, como ya está definido en el cierre contable. |
| Reclasificados | `reclasificados.causado` documenta las ventas PPD o PUE que salen (`direccion: "sale"` con `periodo_causado`) o entran (`direccion: "entra"` con `periodo_origen`) al causado del mes por cobro en otro mes. |
| Cuadre (H-5) | Lo esperado se calcula por separado por bloque (causado, PUE, PPD) con las cabeceras y los contadores del motor; por factura, causado o acreditado acumulado + no acreditable + pendiente + notas = IVA de cabecera (`facturas_no_cuadran`). `cuadra` es true solo si las tres diferencias son 0.00 y `facturas_no_cuadran` está vacío; si una fila del Libro difiere en 0.01, `cuadra: false` y la diferencia queda en `diferencia_causado`, `diferencia_pue` o `diferencia_ppd`. |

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
  "pendiente_causar": [],
  "pendiente_causar_iva": "0.00",
  "notas_ppd_aplicadas": [],
  "reclasificados": {"causado": []},
  "excluidas": [],
  "reps_excluidos": [],
  "avisos": [],
  "cuadre": {"cuadra": true, "causado_declarado": "...", "causado_libro": "...", "diferencia_causado": "0.00", "pue_declarado": "...", "pue_libro": "...", "diferencia_pue": "0.00", "ppd_pagos_iva": "...", "ppd_libro": "...", "diferencia_ppd": "0.00", "conceptos_no_cuadran": [], "facturas_no_cuadran": []}
}
```

`pendiente_causar_iva` es el IVA causado de ventas PPD y PUE aún pendiente de
causar (el del `pendiente_causar` detallado). El evaluador de escenarios lo lee
con ese nombre fijo.

Cada fila trae `factura_uuid`, `factura_id`, `tipo`, `signo`, `fecha_factura`,
`metodo_pago`, `rfc_contraparte`, `grupo`, `tasa`, `concepto_id`,
`clave_prod_serv`, `descripcion`, `base`, `iva`, `origen` (`concepto`,
`sin_desglose`, `ajuste_cabecera`, `pago_ppd`, `pago_pue` o `nota_credito`),
`revisar`, `motivo`, `momento` (`factura` o `pago`), `tratamiento` y `pago`
(con `uuid_rep`, `fecha_pago`, `forma_pago`, `num_parcialidad`, `imp_pagado`,
`moneda_dr`, `saldo_insoluto` y `respaldo_bancario` cuando es PPD o PUE
conciliado).

`pago.respaldo_bancario` es `null` si el REP todavía no está conciliado contra
un movimiento del estado de cuenta. Si ya lo está, trae `conciliado: true`,
`origen` (`automatica` o `manual`), `movimiento_id`, `fecha_movimiento`,
`tipo_movimiento`, `importe_movimiento`, `moneda`, `banco`, `cuenta_nombre`,
`cuenta`, `referencia`, `descripcion` y `conciliado_en`. El `cuadre` agrega
`ppd_pagos_con_respaldo_bancario` y `ppd_pagos_sin_respaldo_bancario`, contados
sobre los pagos PPD del periodo.

`notas_ppd_aplicadas` lista las notas de crédito recibidas que redujeron el
saldo de una PPD o PUE relacionada (`factura_uuid`, `uuid_relacionado`,
`fecha`, `base`, `iva`, `total`, `absorbido`, `exceso`, `motivo` y
`vinculo_manual` cuando se vinculó a mano). Las notas rechazadas por emisor o
proporción no entran ahí y se conservan como fila negativa general más su
aviso. `pendiente_ppd` incluye `iva_notas_credito` cuando hay notas aplicadas.

### Avisos

Los avisos traen `tipo`, `factura_uuid`, `mensaje` y los campos de contexto
según el caso:

- `pue_sin_pago_conciliado`: `direccion` (`pago` o `cobro`), `bloque`,
  `fecha_factura`, `fecha_corte`, contraparte, `base`, `iva`, `total`; en PUE
  recibida `en_pendiente_pue: true` y `motivo_sin_pago` (`sin_estado_de_cuenta`
  o `sin_pago_conciliado`); en venta `pendiente_causar: true`.
- `pue_sin_cobro_confirmado` (venta PUE causada con aviso): motivo en el
  mensaje (sin extracto del mes, mes en curso o forma no bancaria).
- `pue_pago_otro_mes` (PUE recibida pagada en otro mes): `fecha_pago`,
  `fechas_pago`, `importe_movimiento`, `diferencia`, `coincide_monto`.
- `pue_pago_parcial`: `total`, `importe_pagado`, `iva_pendiente`.
- `pue_cobro_excede_total` y `ppd_pago_excede_total`: `exceso` y datos de la
  factura; en PUE incluye `base_sugerida` e `iva_sugerido`.
- `pago_efectivo`, `pago_no_acreditable`: pago en efectivo (forma 01), con
  motivo cuando no es acreditable por tope o combustible.
- `nota_ppd_no_aplicada`: `uuid_relacionado`, `fecha`, `base`, `iva`, `total`,
  `motivo_no_aplicacion` (`emisor_distinto` o `proporcion_iva_distinta`); se
  publica en el mes de la nota.
- `tasa_8_sin_comprobar`: aviso de control del caso 12.
- `rep_estatus_sin_consultar`, `rep_cancelado`, `rep_no_encontrado_primera`,
  `rep_no_encontrado_reiterado`: con `uuid_rep`, `fecha_pago` e importe cuando
  aplica.
- `cobro_anterior_a_factura`: aviso informativo de A12.

`excluidas` lista facturas canceladas o en moneda extranjera con motivo e
importe; `reps_excluidos` lista los REP que no cuentan para el IVA y por qué.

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
- La lista de códigos postales fronterizos y la verificación de conceptos
  excluidos del estímulo del 8 % es un control con aviso; el detalle fino de
  municipios, aviso de estímulo presentado y conceptos excluidos queda para
  revisión manual del fiscalista.
- La consulta masiva de estatus de REP al SAT no se automatiza aquí: el
  endpoint `POST /api/v1/iva/reps/{uuid_rep}/estatus` registra la consulta y el
  historial; la carga automática de esa consulta queda para el módulo SAT.

Pruebas: `engine/pruebas_iva.py` (integración y API),
`engine/pruebas_iva_criterios.py` (criterios H1-F1 con expectativas nuevas
donde el criterio cambió), `engine/pruebas_iva_h1_f2.py` (casos H1-F2 y REP) y
`engine/pruebas_iva_libro_eval.py` (escenarios del libro).
