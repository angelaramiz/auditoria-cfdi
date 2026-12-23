# Plan propuesto de casos de IVA 1 a 6 (solo referencia, sin tocar el motor)

**Estado:** propuesta para revisión de `grokbot` y decisión del fiscalista.
**Rama:** `feat/referencia-fiscal-borrador` (aparte de seguridad y recorrido).
**Alcance:** este documento no agrega casos al manifiesto v0.3, no cambia
`CASOS_BASE`, `TEMAS_NO_CUBIERTOS`, la huella ni `engine/motor_fiscal.py` ni
`engine/iva.py`. Los datos son sintéticos y propios; no se usan CFDI reales
ni de clientes.

Los 43 casos actuales solo comprueban aritmética al 16 % y algunos controles
aislados de exento, retención de honorarios y moneda extranjera. Los seis
casos de este plan atacan los huecos de IVA de mayor retrabajo señalados en la
revisión v0.3. Los casos 1, 4, 5 y 6 son de referencia pura; los casos 2 y 3
pueden exigir ajuste del libro de IVA según lo que decida el fiscalista.

| # | Caso | Tipo | Dato sintético | Resultado propuesto | Fundamento / decisión |
|---|---|---|---|---|---|
| 1 | Tasa 0 % contra exento | Referencia | A: base 1000.00, tasa 0 %, `ObjetoImp` 02, IVA 0.00, total 1000.00. B: base 1000.00 exenta, IVA 0.00, total 1000.00. C: exenta con IVA 160.00 declarado. | A y B: `LISTO`. C: debe marcar el IVA indebido en operación exenta. | LIVA art. 2-A y art. 15; Anexo 20 `c_ObjetoImp`. El código exacto de C y el tratamiento de A/B los confirma el fiscalista. |
| 2 | Flujo de efectivo PPD por periodo | Referencia sobre el libro; posible motor según fiscalista | PPD 20 000.00 + IVA 3 200.00 = 23 200.00, emitida en nov-2026. Pago 1 de 10 000.00 el 25-nov-2026. Pago 2 de 13 200.00 en dic-2026. Variante de tres pagos iguales. | Nov-2026: IVA acreditable 3 200 × 10 000 / 23 200 = 1 379.310345 → **1 379.31**; base 8 620.69. Dic-2026: **1 820.69**. Suma 3 200.00. Tres pagos iguales: 1 066.67, 1 066.66 y 1 066.67. | LIVA art. 1-B y art. 5 fr. III; guía del complemento de pagos. Decidir si el libro de IVA debe seguir el cobro por periodo (`engine/iva.py`). |
| 3 | PUE de noviembre pagado en diciembre | Referencia; motor si el libro debe seguir el pago | PUE de nov-2026 con IVA 160.00, pagado el 05-dic-2026. | Hoy el libro lo acredita en noviembre por la fecha de la factura (`engine/iva.py:376-378`, `:408-410`). El resultado esperado (noviembre contra diciembre) lo decide el fiscalista. | LIVA art. 1-B y art. 5 fr. III. Si el libro debe seguir el pago efectivo, requiere cambio de motor en otra entrega. |
| 4 | Tasa 8 % de región fronteriza | Referencia | Base 1000.00 × 0.08 = **80.00**, total 1080.00. | `LISTO` si el caso cumple los requisitos del estímulo y la vigencia a la fecha del CFDI. | Estímulo fiscal de región fronteriza por decreto (no es tasa de la LIVA); el texto del decreto y la vigencia los confirma el fiscalista. |
| 5 | Redondeo por concepto contra total | Referencia; motor solo si se decide otra regla | Tres conceptos de 33.33, 33.33 y 33.34: IVA por concepto 5.33 + 5.33 + 5.33 = **15.99**; sobre el total 100.00 × 16 % = **16.00**. Tres de 10.03: 4.80 contra 4.81. | Debe quedar `LISTO` o marcar según la diferencia que acepte el fiscalista. Hoy no hay caso que fije esa regla. | LIVA art. 1; método de cálculo del IVA por concepto contra total. Definir con el fiscalista la diferencia aceptable. |
| 6 | Borde de tolerancia de 0.01 | Referencia o `no_cubierto` propuesto | IVA declarado 160.01 contra IVA calculado 160.00. | El motor no bloquea una diferencia de exactamente 0.01 (`engine/motor_fiscal.py:17` y `:127`, comparación `> TOLERANCIA`). No se toca el motor: se agrega como caso de referencia o se declara en `no_cubiertos` según la decisión del fiscalista. | LIVA art. 1; tolerancia operativa del auditor. La decisión del fiscalista es si 0.01 es aceptable, bloqueo o alerta. |

## Orden de ejecución cuando se apruebe

1. **Aprobar los esperados con el fiscalista**, sobre todo los códigos de
   hallazgo del caso 1C, el periodo de acreditamiento de los casos 2 y 3, la
   diferencia aceptable del caso 5 y el borde del caso 6.
2. **Agregar los datos sintéticos** al simulador base para los casos de
   referencia pura (1, 4 y 5) y, si aplica, para 2 y 3 sin cambiar el motor.
   Como el tablero base está fijo en 43 casos, la ampliación será un cambio
   deliberado de `CASOS_BASE`, `HUELLA_ESPERADOS` y del manifiesto, con
   revisión explícita y nueva versión del manifiesto.
3. **Actualizar el calificador y las pruebas** en la misma rama, con una
   prueba por caso nuevo y la huella recalculada a propósito.
4. **Dejar constancia de lo que siga sin cubrir** (por ejemplo, caso 3 si el
   fiscalista pide cambio de motor, o caso 6 si se declara hueco). Los 12
   huecos actuales no se modifican en esta entrega.

## Fuera de este plan inmediato

Los casos 7 a 15 de la revisión v0.3 (retenciones no profesionales, mes de
acreditamiento de la retención, descuento en concepto, nota de crédito,
anticipos, USD en el libro, proporción, IEPS en la base, canceladas,
sustituidas, duplicados, efectivo, importación y DIOT) quedan para las
siguientes entregas; varios exigen cambio de motor o una regla previa del
fiscalista.

## Anexo (recorrido, respuesta a c-my0cozwh-c5b9): Libro de IVA, PPD emitidas y nota de crédito sobre PPD

Estos dos temas son del **Libro de IVA** (`engine/iva.py`) y no se cambian en
esta entrega: primero se confirman con el fiscalista el criterio y el mes. Se
suman aquí como anexo al plan de IVA de `c-my0co5xo-315a`; los casos son
sintéticos y propios, con importes al centavo. Los dos pueden requerir cambio
de motor en una entrega posterior.

### A. IVA causado de facturas PPD emitidas

**Hoy:** el bloque de causado toma todas las facturas emitidas tipo I y E por
el mes de su fecha (`engine/iva.py:373-403`), aunque el método de pago sea
`PPD` y todavía no haya cobro. LIVA art. 1-B causa el IVA al cobro efectivo.

**Criterio propuesto:** una venta PPD no causa IVA al emitirse; lo causa en el
mes del cobro (REP emitido) y en proporción a lo pagado, igual que el
acreditable PPD de compras. Debe verse como pendiente de causar hasta el cobro.

| Caso | Datos sintéticos | Resultado propuesto | Hoy |
|---|---|---|---|
| PPD-E1 | Factura emitida PPD el 10-nov-2026, base 2 000.00 + IVA 320.00 = 2 320.00; sin pago en noviembre. | Noviembre: causado 0.00 y pendiente de causar 320.00; sin fila en causado. | Causado 320.00 en noviembre. |
| PPD-E2 | La misma factura con REP de pago total 2 320.00 el 25-nov-2026. | Noviembre: causado 320.00, pendiente 0.00. | Causado 320.00. |
| PPD-E3 | Pago parcial 1 160.00 el 25-nov-2026 y segundo pago 1 160.00 el 10-dic-2026. | Noviembre: causado 160.00, pendiente 160.00. Diciembre: causado 160.00, pendiente 0.00. | Noviembre: 320.00 causado; diciembre sin efecto por el REP. |
| PPD-E4 | Factura emitida en noviembre; pago total 2 320.00 el 10-dic-2026. | Noviembre: causado 0.00 y pendiente 320.00. Diciembre: causado 320.00 y pendiente 0.00. | Causado 320.00 en noviembre. |

**Archivos afectados:** `engine/iva.py` (bloque de causado 373-403 y nuevo
bloque de PPD emitidas leyendo `complementos_pago`/`doctos_pago` con
`rfc_emisor` de la empresa), `docs/libro-iva.md`, `engine/pruebas_iva.py` y
fixtures XML/REP sintéticos; `escritorio/src/IvaVista.tsx` solo si se decide
mostrar el pendiente de causar. No requiere migración: las tablas ya guardan
los REP emitidos. **Decisión del fiscalista:** excepciones y si aplica el
mismo reparto por mayor residuo que el acreditable PPD.

### B. Nota de crédito sobre una factura PPD

**Hoy:** una nota de crédito recibida (tipo E) se resta completa en el mes de
su propia fecha (`engine/iva.py:405-443`) y el pago PPD se reparte sobre el
total original de la factura (`:445-575`). Ejemplo: PPD 5 800.00 (base
5 000.00 + IVA 800.00), nota de crédito 1 160.00 (base 1 000.00 + IVA
160.00) y pago 4 640.00 dan hoy acreditable 480.00 y pendiente 160.00. La
factura neta es base 4 000.00 + IVA 640.00 = 4 640.00: con el pago completo,
se esperaría acreditable 640.00 y pendiente 0.00.

| Caso | Datos sintéticos | Resultado propuesto | Hoy |
|---|---|---|---|
| NC-PPD1 | PPD 5 800.00 el 10-nov-2026; nota 1 160.00 relacionada el 15-nov-2026; pago 4 640.00 el 25-nov-2026. Todo en noviembre. | Noviembre: acreditable 640.00, pendiente 0.00 (neto base 4 000.00 e IVA 640.00). | Acreditable 480.00 y pendiente 160.00. |
| NC-PPD2 | PPD de noviembre; pago 4 640.00 el 10-dic-2026; nota 1 160.00 en diciembre. | Si el fiscalista confirma que la nota reduce el saldo desde su fecha: noviembre 0.00; diciembre acreditable 640.00, pendiente 0.00. Si la nota se aplica en otro mes, documentar el mes y el pendiente resultante. | Diciembre acreditable 480.00 y pendiente 160.00. |
| NC-PPD3 | PPD 5 800.00 de noviembre pagada completa el 25-nov-2026 (5 800.00 → acreditable 800.00); nota 1 160.00 el 05-dic-2026. | Noviembre: acreditable 800.00; diciembre: −160.00; neto 640.00 y pendiente 0.00. | Igual en importes; confirmar que el pendiente cierra en 0.00. |
| NC-PPD4 | PPD 5 800.00 de noviembre; nota 1 160.00 el 15-nov-2026; pago parcial 2 320.00 el 25-nov-2026. | Sobre el neto de 4 640.00, 2 320.00 es 50 %: noviembre acreditable 320.00 y pendiente 320.00. | Acreditable 160.00 y pendiente 480.00. |

**Archivos afectados:** `engine/iva.py` (tratamiento de notas de crédito en
recibidas 405-443 y reparto/pendiente PPD 445-575; usar
`facturas.uuid_relacionado` para ligar la nota con la PPD), `docs/libro-iva.md`,
`engine/pruebas_iva.py` y fixtures XML sintéticos. No requiere migración:
`facturas.uuid_relacionado` ya existe. **Decisión del fiscalista:** mes en que
surte efecto la nota y si reduce la base del pago desde la fecha de la nota o
desde la factura original; el mes exacto de cada caso se ajusta a su criterio.

### C. PUE pagada o cobrada en otro mes y PUE sin pago conciliado

**Origen:** respuesta de `grokbot` a `c-my0cozwh-c5b9` (tarea `c-my0cwwbd-a40e`).
**Hoy (158c492):** el causado y el acreditable PUE entran por la fecha de
emisión (`engine/iva.py:373-403` y `:405-443`). El respaldo bancario del libro
solo lee conciliaciones de REP (`engine/iva.py:275-306`), no las de facturas
PUE conciliadas contra movimientos (`conciliaciones_bancarias.tipo_objetivo =
'factura'`). La Fuente de verdad sí confirma el respaldo con la fecha del
movimiento, y daba el libro del mes por confirmado aunque el pago conciliado
fuera de otro mes. La marca manual de tratamiento solo cambia a no acreditable
en el mismo mes; no mueve periodo ni registra fecha de pago.

**Criterio propuesto (pendiente del fiscalista):** LIVA art. 1-B y art. 5
fr. III. Los casos (a), (d) y (e) son limitación del cálculo frente al pago
efectivo y además podrían señalar una forma de pago incorrecta en el CFDI;
(b) es aceptable con aviso. El cambio de periodo (mover la factura al mes del
pago conciliado con bitácora) no se implementa hasta tener el criterio del
fiscalista.

| Caso | Datos sintéticos | Resultado propuesto | Hoy | Aviso implementado |
|---|---|---|---|---|
| (a) | Recibida PUE del 10-nov-2026; pago conciliado en banco el 15-dic-2026. | Noviembre: 0.00; diciembre: IVA acreditable 160.00. | Noviembre: 160.00. | `pue_pago_otro_mes`, fecha de pago 15-dic-2026, importe e IVA; no mueve importes. |
| (b) | Recibida PUE del 11-nov-2026; sin pago conciliado. | Noviembre: 160.00 si se presume pagada; si no, pendiente. | Noviembre: 160.00. | `pue_sin_pago_conciliado` al cierre con la fecha de corte; no mueve importes. |
| (c) | Recibida PUE del 12-nov-2026; pago conciliado el 13-nov-2026 (control). | Noviembre: 160.00. | Noviembre: 160.00. | Sin aviso: el pago conciliado es del mismo mes. |
| (d) | Recibida PUE del 12-oct-2026; pago conciliado el 16-nov-2026. | Octubre: 0.00; noviembre: 160.00. | Octubre: 160.00. | `pue_pago_otro_mes`, fecha de pago 16-nov-2026; no mueve importes. |
| (e) | Emitida PUE del 13-nov-2026; cobro conciliado el 16-dic-2026. | Noviembre: 0.00; diciembre: causado 160.00. | Noviembre: 160.00. | `pue_pago_otro_mes`, dirección cobro, fecha 16-dic-2026; no mueve importes. |

**Implementado en esta entrega (sin mover importes):**
- `GET /api/v1/iva/libro` devuelve `avisos` con `pue_pago_otro_mes` (fecha del
  movimiento conciliado) y `pue_sin_pago_conciliado` (fecha de corte del mes),
  para PUE recibidas y emitidas en MXN. La pantalla del libro los muestra.
- En Fuente de verdad, el hecho `iva_libro` de una PUE con pago o cobro
  conciliado en otro mes queda `consistente` en lugar de `confirmado`, con el
  aviso y la fecha visibles; no se acusa contradicción.
- El cambio de periodo, la bitácora de un movimiento de mes y la marca manual
  con fecha de pago quedan como propuesta hasta la decisión del fiscalista.
  Requerirían tocar `engine/iva.py` (causado y acreditable PUE), una migración
  para bitácora/fecha de pago si se registra manualmente, `api_iva.py`,
  `docs/libro-iva.md` y pruebas de integración.

**Archivos afectados por los avisos:** `engine/iva.py`, `engine/verdad.py`,
`engine/pruebas_iva.py`, `engine/pruebas_verdad.py`,
`escritorio/src/IvaVista.tsx`, `docs/libro-iva.md` y este plan. No requiere
migración: las conciliaciones de factura PUE ya guardan movimiento y fecha.
