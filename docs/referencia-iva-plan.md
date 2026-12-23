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
