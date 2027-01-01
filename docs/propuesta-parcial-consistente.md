# Propuesta: alcance de «consistente» en el veredicto del expediente (P5)

**Estado:** propuesta corta para revisión de `grokbot`; **no se cambia código en
esta entrega**. La regla actual de `engine/verdad.py:243-248` es:

- `contradicho` → `con_contradicciones`;
- `confirmado` con algún `no_verificable` o `consistente` → `parcial`;
- en otro caso, con `confirmado` → `verificado`.

Por tanto, hoy **cualquier** hecho `consistente` deja el expediente en `parcial`
aunque todos los demás hechos estén confirmados y no haya ningún
`no_verificable`. El caso que motivó el cambio (PUE con pago/cobro conciliado
en otro mes) funciona así, pero la regla también alcanza a casos legítimos que
no tienen nada que ver con un periodo en discusión.

## Casos legítimos que hoy pasarían de `verificado` a `parcial`

Un expediente solo se vería afectado si todos sus demás hechos están
`confirmado` (o `descartado`) y no hay ningún `no_verificable`; si ya tiene
faltantes como estatus SAT, respaldo bancario o sellos, ya es `parcial` por
ellos. Con esa salvedad, los hechos que pueden quedar en `consistente` son:

| # | Hecho | Dónde | Cuándo es legítimo | Efecto actual |
|---|---|---|---|---|
| 1 | `pagos_rep` | `verdad.py:676-712` | PPD con pago parcial documentado con REP; el saldo pendiente se muestra y no es contradicción. | Expediente `verificado` → `parcial` aunque el REP sea válido y todo lo demás esté confirmado. |
| 2 | `iva_libro` | `verdad.py:1218-1225` | Factura que no traslada IVA (exenta o tasa 0 %): el libro no registra IVA para ella y no es contradicción. | Una factura exenta o 0 % totalmente verificada pasaría a `parcial`. |
| 3 | `iva_libro` | `verdad.py:1226-1237` | PPD sin pagos registrados en REP, con el IVA pendiente de acreditarse en `pendiente_ppd`. | PPD válida sin pago todavía pasaría a `parcial` aunque lo demás esté confirmado. |
| 4 | `iva_libro` | `verdad.py:1238-1245` | PPD marcada como `no_acreditable` sin pagos: el libro no registra IVA acreditable para ella. | Gasto no acreditable válido pasaría a `parcial`. |
| 5 | `iva_libro` | `verdad.py:1278-1297` | PPD con pagos parciales (acreditables o no acreditables): el libro registra una parte del IVA y el resto queda pendiente o como pago parcial. | PPD con pago parcial válido pasaría a `parcial`. |
| 6 | `iva_libro` | `verdad.py:975-1000` (`_con_aviso_pue`) | PUE con pago o cobro conciliado en otro mes: el aviso del libro deja el periodo en discusión. | Es el caso intencional de P5: `verificado` → `parcial`. |

Los casos 1, 2, 3, 4 y 5 no son una advertencia de periodo ni una
contradicción: son la forma normal de registrar una PPD sin pago, un pago
parcial, un gasto no acreditable o una factura sin IVA. El caso 6 sí es una
señal de periodo abierto.

## Opciones

- **A. Mantener la regla estricta actual:** todo `consistente` ⇒ `parcial`.
  Es conservador y simple; cualquier expediente con un hecho legítimo de la
  tabla nunca se muestra como `verificado`, aunque todos los demás estén
  confirmados.
- **B. Restringir P5 a los hechos de periodo en discusión:** que solo
  `iva_libro` con aviso `pue_pago_otro_mes` (caso 6) fuerce `parcial`, y que
  los casos legítimos 1 a 5 no impidan `verificado` cuando todo lo demás está
  confirmado y sin faltantes. Requiere distinguir el motivo del `consistente`
  (por ejemplo, un campo `consistente_por: "periodo" | "parcialidad" |
  "naturaleza"` o una lista de claves que sí degradan).
- **C. Distinguir por clave:** que solo `iva_libro` y `pagos_rep` con monto
  incompleto degraden, pero no `no_acreditable` ni exentas/0 %. Es intermedia,
  pero deja fuera PUE de otro mes si no se marca.

## Recomendación

Mantener **por ahora** la regla estricta (opción A) mientras el fiscalista
revisa los 9 escenarios inactivos y el tratamiento de PPD emitidas/PUE; una
vez que el fiscalista confirme que el periodo abierto solo debe marcar el caso
6, pasar a la opción B con un motivo explícito por hecho. No se implementa en
esta entrega y no cambia ningún veredicto actual hasta que se decida.
