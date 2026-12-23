# Plan de IVA 1 a 6 y anexo del Libro de IVA (PPD emitidas y notas de crédito)

**Estado:** plan v0.4. Los casos de norma clara 1A, 1B, 1C, 2 (PPD recibida) y 4
quedan activos como regresión del comportamiento actual y con nota de criterio
pendiente del fiscalista. Los casos 3, 5 y 6, las PPD emitidas y las notas
NC-PPD1, NC-PPD2 y NC-PPD4 (en lo que depende del saldo) siguen sin activar.
**Rama:** `feat/referencia-fiscal-borrador` (aparte de seguridad y recorrido).
**Alcance de esta versión:** el manifiesto sube a **v0.4** con 47 casos (los 43
originales más S-044 a S-047: 1A, 1B, 1C y 4). Se retira `iva_tasa_cero` de
`no_cubiertos` porque 1A ya cubre tasa 0 %; quedan 11 huecos declarados. El
caso 2 y los casos del libro se evalúan aparte con
`engine/iva_libro_eval.py` y `engine/referencia/iva_libro_escenarios_v0.json`,
sin mezclarlo con el calificador por factura. No se cambia
`engine/motor_fiscal.py` ni `engine/iva.py`. Los datos son sintéticos y
propios; no se usan CFDI reales ni de clientes.

Los 43 casos originales solo comprueban aritmética al 16 % y algunos controles
aislados de exento, retención de honorarios y moneda extranjera. Los casos de
este plan atacan los huecos de IVA de mayor retrabajo señalados en la revisión
v0.3. Los casos 1, 4, 5 y 6 son de referencia pura; los casos 2 y 3 son del
libro de IVA y tienen evaluador propio.

| # | Caso | Tipo | Dato sintético | Resultado propuesto | Fundamento / decisión |
|---|---|---|---|---|---|
| 1 | Tasa 0 % contra exento (1A, 1B, 1C) | Referencia | **1A:** base 1000.00, tasa 0 % (no exenta), IVA 0.00, total 1000.00. **1B:** base 1000.00 exenta, IVA 0.00, total 1000.00. **1C:** base 1000.00 exenta, IVA declarado 160.00, total fijo 1160.00. | 1A y 1B: `LISTO`. 1C: `EXCEPCION`, `FISCAL_IVA` BLOQUEO y `FISCAL_TOTAL` BLOQUEO (con total fijo 1000.00 solo `FISCAL_IVA`). | LIVA art. 2-A y art. 15; Anexo 20 `c_ObjetoImp`. El simulador y el motor no modelan `ObjetoImp`; 1C se evalúa con base exenta y traslado indebido. **Criterio pendiente:** código y gravedad definitivos de 1C y cómo distinguir en el reporte 0 %, exento y no objeto. 1A/1B/1C ya están activos en el manifiesto v0.4 (S-044 a S-046). |
| 2 | Flujo de efectivo PPD **recibida** por periodo | Libro de IVA (evaluador de escenarios) | PPD recibida (acreditable) 20 000.00 + IVA 3 200.00 = 23 200.00 del 10-nov-2026. Pago de 10 000.00 el 25-nov-2026 y pago de 13 200.00 el 15-dic-2026. Variante de tres pagos: 7 733.33 el 20-nov-2026, 7 733.33 el 10-dic-2026 y 7 733.34 el 10-ene-2027. | Nov-2026: acreditable **1 379.31**, base **8 620.69**, pendiente **1 820.69**. Dic-2026: acreditable **1 820.69**, base **11 379.31**, pendiente **0.00**. Tres pagos: **1 066.67**, **1 066.66** y **1 066.67** (bases 6 666.66, 6 666.67 y 6 666.67); pendiente 2 133.33, 1 066.67 y 0.00. | LIVA art. 5 fr. III: el IVA acreditable de una PPD **recibida** se acredita en el mes del pago, en proporción a lo pagado; el libro ya lo hace y no hay que decidir si «sigue el cobro» para recibidas. La suma de parcialidades da el IVA total sin centavos sueltos. Ya activo como `LIBRO-2A` y `LIBRO-2B` en el evaluador del libro. |
| 3 | PUE de noviembre pagada en diciembre | Libro de IVA (inactivo hasta el fiscalista) | PUE recibida 1 000.00 + IVA 160.00 = 1 160.00 del 10-nov-2026, pagada el 05-dic-2026. Variante: PUE sin pago alguno. | Hoy el libro acredita 160.00 en noviembre por la fecha de la factura (`engine/iva.py`); diciembre queda en 0.00. El resultado esperado (noviembre contra diciembre) lo decide el fiscalista. | LIVA art. 1-B y art. 5 fr. III. Si el libro debe seguir el pago efectivo, requiere cambio de cálculo en otra entrega. Escenario `LIBRO-3` inactivo. |
| 4 | Tasa 8 % de región fronteriza | Referencia (solo aritmética) | Base 1000.00 × 0.08 = **80.00**, total 1080.00; fecha del CFDI **2026-11-15**. | `LISTO` como regresión aritmética. | LIVA art. 1 y Decreto de estímulo de la región fronteriza. El motor solo valida que 8 % sea una tasa permitida; no revisa región ni fecha. **Criterio pendiente:** requisitos y vigencia del decreto a la fecha del CFDI. Ya activo en el manifiesto v0.4 (S-047). |
| 5 | Redondeo por concepto contra total | Referencia (inactivo hasta el fiscalista) | Tres conceptos de 33.33, 33.33 y 33.34: IVA por concepto 5.33 + 5.33 + 5.33 = **15.99**; sobre el total 100.00 × 16 % = **16.00** (IVA de cabecera 16.00 en la variante de total). Tres de 10.03: **4.80** contra **4.81** (cabecera 4.81 en la segunda variante). | Hoy las cuatro variantes (15.99, 16.00, 4.80 y 4.81) salen `LISTO`; no hay caso que fije esa regla. El esperado queda al fiscalista. | LIVA art. 1; Guía de llenado de CFDI 4.0, preguntas 37 y 39 (`fuentes/guia40.txt:3682`, `:3745-3754`): el impuesto por concepto se calcula hasta seis decimales y «redondear al final del cálculo y no antes»; en el resumen de Impuestos el redondeo se hace sobre la suma agrupada por impuesto, tipo de factor y tasa. También el Importe del resumen debe ser igual al redondeo de la suma de los importes de los conceptos (`:1747`). Si cada concepto ya viene redondeado a 2 decimales la suma es 15.99; si se conservan más decimales, 16.00 en cabecera puede ser válido. **Decisión pendiente:** diferencia aceptable y variante válida. |
| 6 | Borde de tolerancia de 0.01 | Referencia o `no_cubierto` propuesto (inactivo) | IVA declarado 160.01 contra IVA calculado 160.00 (y 159.99 contra 160.00). | El motor no bloquea una diferencia de exactamente 0.01 (`engine/motor_fiscal.py:17` y `:127`, comparación `> TOLERANCIA`): 160.01, 159.99 salen LISTO; 160.02 y 159.98 salen EXCEPCION. No se toca el motor. | LIVA art. 1; tolerancia operativa del auditor. La decisión del fiscalista es si 0.01 es aceptable, bloqueo o alerta. |

## Orden de ejecución y estado

1. **Activado en esta entrega (norma clara, regresión actual y nota de criterio pendiente):**
   1A, 1B, 1C y 4 en el manifiesto v0.4; 2 (PPD recibida, dos y tres pagos) y
   NC-PPD3 en el evaluador de escenarios del libro. NC-PPD3 es norma clara
   (LIVA art. 7: la nota posterior al pago total se resta en el mes en que se
   recibe) y el libro ya da el resultado correcto.
2. **Diseño de evaluación del libro (V6):** ver la sección siguiente. Es un
   paso propio de `scripts/verificar.py` (`libro_iva_escenarios`, también con
   `--solo libro_iva_escenarios` o `--solo libro_iva`) y no toca el cálculo.
3. **Sin activar hasta que responda el fiscalista:** casos 3, 5 y 6,
   NC-PPD1, NC-PPD2 y NC-PPD4 en lo que depende del saldo, y las PPD emitidas
   (cuyo causado al cobro exige cambiar el libro). Sus escenarios están en el
   archivo con `activo: false` y se listan como no activados.
4. **Huecos no cubiertos:** pasan de 12 a 11 porque `iva_tasa_cero` queda
   cubierto con 1A; los otros 11 no se modifican. Cualquier cambio de
   esperados o de temas exige actualizar `HUELLA_ESPERADOS` a propósito.

## Evaluación de los casos del libro (V6)

- **Archivo de escenarios:** `engine/referencia/iva_libro_escenarios_v0.json`.
  Cada escenario trae empresa, contraparte, facturas con conceptos, pagos/REP
  (complementos y doctos) y `esperado_por_mes` con los **seis campos
  obligatorios** en cada mes: `causado_iva`, `causado_base`, `acreditable_iva`,
  `base_acreditable`, `pendiente_iva` y `pendiente_causar_iva`; si falta uno, el
  evaluador falla cerrado (E1). El libro debe traer `pendiente_causar_iva`
  (hoy `"0.00"` porque el causado de PPD emitidas se causa al emitir; no se
  cambia el cálculo); si falta, el escenario falla y no se sustituye por cero
  (E2). Los escenarios con `activo: true` son `LIBRO-2A`, `LIBRO-2B` y
  `LIBRO-NC-PPD3`; los demás quedan documentados con `activo: false`. `LIBRO-3`
  anota E3: no carga pagos/REP ni conciliaciones bancarias; el 05-dic-2026 es
  solo la fecha de referencia del criterio propuesto.
- **Evaluador aparte:** `engine/iva_libro_eval.py` abre una transacción por
  escenario en la base local de prueba (`DATABASE_URL`), inserta los datos como
  `rol_app` con el tenant del escenario, llama a `iva.libro_iva` por cada mes y
  revierte la transacción al terminar (no deja datos). Compara al centavo los
  campos esperados y comprueba por mes dos invariantes: los pendientes nunca
  son negativos; el acreditable o causado acumulado más el pendiente es igual
  al IVA neto de las facturas del escenario con fecha hasta el fin de ese mes
  (tipo I suma, tipo E resta), lo que también detecta una nota contada dos
  veces. No se mezcla con el calificador por factura ni cambia el cálculo.
- **Uso:**
  `python engine/iva_libro_eval.py --escenarios engine/referencia/iva_libro_escenarios_v0.json`
  (opcional `--json-salida reporte.json`). En `verificar.py` es el paso
  `libro_iva_escenarios`.

## Fuera de este plan inmediato

Los casos 7 a 15 de la revisión v0.3 (retenciones no profesionales, mes de
acreditamiento de la retención, descuento en concepto, nota de crédito,
anticipos, USD en el libro, proporción, IEPS en la base, canceladas,
sustituidas, duplicados, efectivo, importación y DIOT) quedan para las
siguientes entregas; varios exigen cambio de motor o una regla previa del
fiscalista.

---

# Anexo (recorrido, respuesta a c-my0cozwh-c5b9): Libro de IVA, PPD emitidas y nota de crédito sobre PPD

Estos dos temas son del **Libro de IVA** (`engine/iva.py`). Siguen sin cambiar
el cálculo en esta entrega; los escenarios activos solo hacen regresión de lo
que ya da el libro (2 y NC-PPD3) y los demás quedan inactivos hasta el
fiscalista o hasta un cambio de cálculo en otra entrega.

## A. IVA causado de facturas PPD emitidas

**Hoy:** el bloque de causado toma todas las facturas emitidas tipo I y E por
el mes de su fecha (`engine/iva.py:373-403`), aunque el método de pago sea
`PPD` y todavía no haya cobro.

**Regla legal (no es un «criterio propuesto»):** conforme al LIVA art. 1-B, el
IVA de una PPD emitida se causa cuando la contraprestación se cobra
efectivamente, en proporción a lo cobrado, y queda pendiente de causar hasta el
cobro. Hoy el libro lo causa al emitir: esa es una desviación, no una opción.
Al fiscalista solo le tocan las excepciones a la regla y el reparto por mayor
residuo en el causado. Debe verse como pendiente de causar hasta el cobro.

| Caso | Datos sintéticos | Resultado propuesto (al cobro) | Hoy |
|---|---|---|---|
| PPD-E1 | Factura emitida PPD el 10-nov-2026, base 2 000.00 + IVA 320.00 = 2 320.00; sin pago en noviembre. | Noviembre: causado 0.00 y pendiente de causar 320.00; sin fila en causado. | Causado 320.00 en noviembre. |
| PPD-E2 | La misma factura con REP de pago total 2 320.00 el 25-nov-2026. | Noviembre: causado 320.00, pendiente 0.00. | Causado 320.00. |
| PPD-E3 | Pago parcial 1 160.00 el 25-nov-2026 y segundo pago 1 160.00 el 10-dic-2026. | Noviembre: causado 160.00, pendiente 160.00. Diciembre: causado 160.00, pendiente 0.00. | Noviembre: 320.00 causado; diciembre sin efecto por el REP. |
| PPD-E4 | Factura emitida en noviembre; pago total 2 320.00 el 10-dic-2026. | Noviembre: causado 0.00 y pendiente 320.00. Diciembre: causado 320.00 y pendiente 0.00. | Causado 320.00 en noviembre. |
| PPD-E5 | Misma PPD de 2 320.00 con tres cobros con centavos: 773.33 el 20-nov-2026, 773.33 el 10-dic-2026 y 773.34 el 10-ene-2027. | Noviembre: causado 106.67, pendiente 213.33. Diciembre: causado 106.66, pendiente 106.67. Enero: causado 106.67, pendiente 0.00. | Causado 320.00 en noviembre; el REP no tiene efecto en el causado. |

Los escenarios `LIBRO-PPD-E1` a `LIBRO-PPD-E5` están en el archivo de
escenarios con `activo: false`.

**Archivos afectados cuando se implemente:** `engine/iva.py` (bloque de causado
373-403 y nuevo bloque de PPD emitidas leyendo
`complementos_pago`/`doctos_pago` con `rfc_emisor` de la empresa),
`docs/libro-iva.md`, `engine/pruebas_iva.py` y fixtures XML/REP sintéticos;
`escritorio/src/IvaVista.tsx` solo si se decide mostrar el pendiente de causar.
No requiere migración: las tablas ya guardan los REP emitidos. **Decisión del
fiscalista:** excepciones y si aplica el mismo reparto por mayor residuo que el
acreditable PPD.

## B. Nota de crédito sobre una factura PPD

**Hoy:** una nota de crédito recibida (tipo E) se resta completa en el mes de
su propia fecha (`engine/iva.py:405-443`) y el pago PPD se reparte sobre el
total original de la factura (`:445-575`). Ejemplo: PPD 5 800.00 (base
5 000.00 + IVA 800.00), nota de crédito 1 160.00 (base 1 000.00 + IVA
160.00) y pago 4 640.00 dan hoy acreditable 480.00 y pendiente 160.00. La
factura neta es base 4 000.00 + IVA 640.00 = 4 640.00.

**Supuesto condicionado (A1):** los resultados propuestos de NC-PPD1, NC-PPD2
y NC-PPD4 suponen que el fiscalista confirma que la nota reduce el saldo
insoluto desde su fecha. Si no lo confirma, el resultado es el de «Hoy» o el
que el fiscalista determine. NC-PPD3 es norma clara (`LIVA art. 7, segundo
párrafo`: el receptor disminuye el impuesto restituido en el mes en que recibe
el descuento o devolución) y el libro ya lo hace bien.

| Caso | Datos sintéticos | Resultado propuesto (condicionado al supuesto) | Hoy |
|---|---|---|---|
| NC-PPD1 | PPD 5 800.00 del 10-nov-2026; nota 1 160.00 relacionada del 15-nov-2026; pago 4 640.00 el 25-nov-2026. Todo en noviembre. | **Condicionado** a que la nota reduzca el saldo: noviembre acreditable 640.00, pendiente 0.00 (neto base 4 000.00 e IVA 640.00). | Noviembre: acreditable 480.00 y pendiente 160.00. |
| NC-PPD2 | PPD 5 800.00 del 10-nov-2026; **nota 1 160.00 del 05-dic-2026** (antes del pago); **pago 4 640.00 el 10-dic-2026**. | **Condicionado** al mismo supuesto: noviembre 0.00 y pendiente 640.00; diciembre acreditable 640.00, pendiente 0.00. (La fecha de la nota y su orden respecto del pago quedan fijados: nota 05-dic, pago 10-dic.) | Noviembre: 0.00 y pendiente 800.00. Diciembre: acreditable 480.00 y pendiente 160.00. |
| NC-PPD3 | PPD 5 800.00 de noviembre pagada completa el 25-nov-2026 (5 800.00 → acreditable 800.00); nota 1 160.00 el 05-dic-2026. | Norma clara: noviembre acreditable 800.00; diciembre −160.00; neto 640.00 y pendiente 0.00. | Igual en importes; el pendiente cierra en 0.00. **Activo** como `LIBRO-NC-PPD3`. |
| NC-PPD4 | PPD 5 800.00 de noviembre; nota 1 160.00 el 15-nov-2026; pago parcial 2 320.00 el 25-nov-2026. | **Condicionado** al mismo supuesto: sobre el neto de 4 640.00, 2 320.00 es 50 %: noviembre acreditable 320.00 y pendiente 320.00. | Noviembre: acreditable 160.00 y pendiente 480.00. |

### Variantes faltantes (A3), con lo que da hoy el libro

| Variante | Datos sintéticos | Hoy (libro) | Propuesto / nota |
|---|---|---|---|
| Nota emitida sobre PPD emitida | PPD emitida 2 320.00 (base 2 000.00 + IVA 320.00) del 10-nov-2026 sin cobro; nota emitida 580.00 (base 500.00 + IVA 80.00) del 15-nov-2026. | Noviembre: causado 240.00 (320.00 − 80.00). | Al causar al cobro, la nota debe reducir lo pendiente de causar, no restar de un causado que aún no existe: noviembre causado 0.00 y pendiente de causar 240.00. Segundo ejemplo: PPD 5 800.00 + nota emitida 1 160.00 + cobro parcial 2 320.00 da hoy causado 640.00 en noviembre. |
| Nota en noviembre y pago en diciembre | PPD 5 800.00 del 10-nov-2026; nota 1 160.00 del 15-nov-2026; pago 4 640.00 el 10-dic-2026. | Noviembre: acreditable −160.00, pendiente 800.00. Diciembre: acreditable 640.00, pendiente 160.00. | Condicionado al supuesto de saldo: noviembre 0.00 y pendiente 640.00; diciembre 640.00 y pendiente 0.00. |
| Nota sin pago | PPD 5 800.00 del 10-nov-2026; nota 1 160.00 del 15-nov-2026; sin pago en noviembre, diciembre ni enero. | Noviembre, diciembre y enero: acreditable −160.00 y pendiente 800.00. | Condicionado al supuesto de saldo: noviembre 0.00 y pendiente 640.00; el pendiente ya no queda en 800.00. |
| Nota después del pago total, mayor que el saldo | PPD 5 800.00 del 10-nov-2026; pago 4 640.00 el 25-nov-2026; nota 2 320.00 (IVA 320.00) el 05-dic-2026. | Noviembre: acreditable 640.00, pendiente 160.00. Diciembre: acreditable −320.00, pendiente 160.00. | Criterio del fiscalista (posible devolución del proveedor): IVA neto 480.00; hoy el acumulado 320.00 + pendiente 160.00 suma 480.00 pero el pendiente de 160.00 no corresponde. |
| Pago parcial, nota después y resto después | PPD 5 800.00; pago parcial 2 320.00 el 25-nov-2026; nota 1 160.00 el 05-dic-2026; resto 2 320.00 el 20-dic-2026. | Noviembre: acreditable 320.00, pendiente 480.00. Diciembre: acreditable 160.00 (−160.00 + 320.00), pendiente 160.00. | El acumulado 480.00 + pendiente 160.00 suma 640.00, pero el pendiente no refleja la nota. Condicionado al supuesto de saldo. |
| Tres cobros con centavos | PPD emitida 2 320.00; cobros 773.33 el 20-nov-2026, 773.33 el 10-dic-2026 y 773.34 el 10-ene-2027. | Causado 320.00 en noviembre; sin efecto del REP. | Propuesto por cobro: 106.67, 106.66 y 106.67 (suma 320.00); mismo reparto por mayor residuo. |
| Nota marcada PUE sobre PPD | PPD 5 800.00; nota 1 160.00 marcada como PUE relacionada a la PPD; pago 4 640.00. | Igual que NC-PPD1: 480.00 y pendiente 160.00. | El método de pago de la nota no cambia el resultado; si reduce el saldo, aplica el mismo supuesto condicionado. |

**Invariantes obligatorios (implementados en el evaluador del libro):** en cada
mes, lo acreditado o causado acumulado más el pendiente respectivo es igual al
IVA neto facturado (facturas tipo I menos notas tipo E con fecha hasta el fin
de ese mes); los pendientes nunca son negativos; y la nota no se cuenta dos
veces (ni restando en su mes y además bajando la base del pago). Hoy la suma
cuadra en los ejemplos (480 + 160 = 640), pero el reparto entre mes y
pendiente no cuadra en varios casos y hay meses con acreditable negativo.

**Archivos afectados cuando se implemente:** `engine/iva.py` (tratamiento de
notas de crédito en recibidas 405-443 y reparto/pendiente PPD 445-575; usar
`facturas.uuid_relacionado` para ligar la nota con la PPD), `docs/libro-iva.md`,
`engine/pruebas_iva.py` y fixtures XML sintéticos. No requiere migración:
`facturas.uuid_relacionado` ya existe. **Decisión del fiscalista:** mes en que
surte efecto la nota y si reduce la base del pago desde la fecha de la nota o
desde la factura original; el mes exacto de cada caso se ajusta a su criterio.

### Regresión existente, cuadre y limitaciones (A4)

- **Expectativa que cambiará en `pruebas_iva.py`:** hoy `pruebas_iva.py:213`
  espera causado de noviembre de **4 630.00** para la emisora; incluye las PPD
  emitidas 09 y 14 sin cobro (IVA 3 200.00 + 800.00 = 4 000.00). Al causar al
  cobro, ese valor baja a **630.00**; también cambia `pruebas_iva.py:230` y
  `:263` («la emisora no tiene … PPD pendiente»), que pasarán a tener pendiente
  de causar.
- **Cuadre del causado:** `cuadre.causado_declarado` compara hoy las cabeceras
  de facturas emitidas del mes contra el libro; con causado al cobro dejará de
  cuadrar por diseño para PPD emitidas y hay que redefinirlo (por ejemplo,
  separar PUE causado y PPD causado por cobro, con su pendiente).
- **Notas con varias facturas relacionadas:** `uuid_relacionado` guarda un solo
  UUID (`parser_cfdi.py:501-507`); si una nota relaciona varias facturas hace
  falta otra fuente para repartirla.
- **REP emitidos:** confirmar con una prueba que la ingesta guarda los
  complementos emitidos por la empresa (`rfc_emisor` = empresa) y que el nuevo
  bloque los lee por ese RFC.
- **Pruebas mínimas al implementar:** PPD-E1 a PPD-E5; tres cobros con
  centavos; nota emitida sobre PPD emitida; NC-PPD1 a NC-PPD4; nota sin pago;
  nota y pago en meses distintos; nota mayor que el saldo; invariantes de suma
  y no negatividad; y regresión de lo que hoy sale bien: PPD recibida sin nota
  (1 379.31 / 1 820.69), PUE, nota sobre PUE, canceladas y moneda extranjera.

## C. PUE pagada o cobrada en otro mes y PUE sin pago conciliado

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
| (b) | Recibida PUE del 11-nov-2026; sin pago conciliado y con movimientos bancarios cargados en noviembre. | Noviembre: 160.00 si se presume pagada; si no, pendiente. | Noviembre: 160.00. | `pue_sin_pago_conciliado` al cierre con la fecha de corte, solo si el mes tiene movimientos bancarios cargados; no mueve importes. Sin banco cargado no se emite. |
| (c) | Recibida PUE del 12-nov-2026; pago conciliado el 13-nov-2026 (control). | Noviembre: 160.00. | Noviembre: 160.00. | Sin aviso: el pago conciliado es del mismo mes. |
| (d) | Recibida PUE del 12-oct-2026; pago conciliado el 16-nov-2026. | Octubre: 0.00; noviembre: 160.00. | Octubre: 160.00. | `pue_pago_otro_mes`, fecha de pago 16-nov-2026; no mueve importes. |
| (e) | Emitida PUE del 13-nov-2026; cobro conciliado el 16-dic-2026. | Noviembre: 0.00; diciembre: causado 160.00. | Noviembre: 160.00. | `pue_pago_otro_mes`, dirección cobro, fecha 16-dic-2026; no mueve importes. |

**Implementado en esta entrega (sin mover importes):**
- `GET /api/v1/iva/libro` devuelve `avisos` con `pue_pago_otro_mes` (fecha,
  `importe_movimiento`, `diferencia` y `coincide_monto`) y
  `pue_sin_pago_conciliado` (fecha de corte del mes, solo si la empresa tiene
  movimientos bancarios cargados, aunque sean de otro mes), para PUE recibidas
  y emitidas en MXN. El mensaje de otro mes distingue si el movimiento no cubre
  el total o si lo excede. El
  aviso de otro mes se publica en el mes de la factura, no en el del pago. La
  pantalla del libro los muestra.
- En Fuente de verdad, el hecho `iva_libro` de una PUE con pago o cobro
  conciliado en otro mes queda `consistente` en lugar de `confirmado`, con el
  aviso y la fecha visibles; no se acusa contradicción. Un hecho `consistente`
  deja el expediente en `parcial` aunque el resto de hechos estén confirmados.
- El cambio de periodo, la bitácora de un movimiento de mes y la marca manual
  con fecha de pago quedan como propuesta hasta la decisión del fiscalista.
  Requerirían tocar `engine/iva.py` (causado y acreditable PUE), una migración
  para bitácora/fecha de pago si se registra manualmente, `api_iva.py`,
  `docs/libro-iva.md` y pruebas de integración.

**Archivos afectados por los avisos:** `engine/iva.py`, `engine/verdad.py`,
`engine/pruebas_iva.py`, `engine/pruebas_verdad.py`,
`escritorio/src/IvaVista.tsx`, `docs/libro-iva.md` y este plan. No requiere
migración: las conciliaciones de factura PUE ya guardan movimiento y fecha.
