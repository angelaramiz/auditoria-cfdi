# Retenciones de honorarios (ISR e IVA)

Validación y recálculo determinista de las retenciones de un CFDI, dentro de la
Puerta **G3 (Cuadre aritmético)**. No usa IA ni estimaciones: todo es aritmética
exacta con `Decimal` y `Fraction` y la tolerancia de un centavo
(`TOLERANCIA = Decimal("0.01")`), igual que el resto de `motor_fiscal.py`.

## Qué se lee del XML

- `cfdi:Emisor/@RegimenFiscal` y `cfdi:Receptor/@RegimenFiscalReceptor` pasan a
  `Factura.regimen_emisor` y `Factura.regimen_receptor`.
- Retenciones de cabecera (`cfdi:Comprobante/cfdi:Impuestos/cfdi:Retenciones`):
  se suman por impuesto a `Factura.iva_retenido` (002) y `Factura.isr_retenido`
  (001), como antes.
- Retenciones por concepto (`cfdi:Concepto/cfdi:Impuestos/cfdi:Retenciones/
  cfdi:Retencion`): se guardan en `Concepto.retenciones` como `Impuesto` con
  `tipo` (`ISR`, `IVA` o `IEPS`), `Base`, `TasaOCuota` e `Importe`. Los XML que
  solo traen retenciones en la cabecera dejan esa lista vacía.
- Documentos sin XML (PDF, Excel, CSV): `regimen_emisor` y `regimen_receptor`
  solo se llenan si el documento los imprime; nunca se inventan.

## Reglas deterministas

Una factura es de **honorarios / servicios profesionales de persona física a
persona moral** cuando se cumple todo:

1. Emisor con RFC de **13 caracteres** (persona física) y receptor con RFC de
   **12 caracteres** (persona moral).
2. `TipoDeComprobante = I` (ingreso).
3. Al menos un concepto es de servicios profesionales: su clave empieza con
   `8011` (servicios profesionales del catálogo del SAT) o su descripción
   contiene honorarios, servicios profesionales, consultoría, asesoría,
   auditoría, servicios contables, legales o médicos.
4. El régimen del emisor está en la tabla (612, 621 o 626) o, si no lo está,
   **todos** los conceptos son de servicios profesionales.

| Régimen del emisor (persona física) | Retención de ISR esperada | Gravedad si falta o no cuadra |
|---|---|---|
| `612` Actividades empresariales y profesionales | 10% de la base de los conceptos profesionales | `BLOQUEO` |
| `621` Incorporación a actividades productivas | 10% | `BLOQUEO` |
| `626` RESICO personas físicas | 1.25% | `BLOQUEO` |
| Otro régimen (p. ej. `608`) con todos los conceptos profesionales | 10% | `ALERTA` (lo confirma el fiscalista) |

- **Base de ISR:** suma de `importe` (cantidad × valor unitario − descuento del
  concepto) de los conceptos sujetos. En una factura mixta solo cuentan los
  conceptos profesionales.
- **ISR esperado:** `q(base × tasa)`, redondeo half-up a centavos.
- **Retención de IVA:** 2/3 exactos (`Fraction(2, 3)`) del IVA trasladado de los
  conceptos sujetos, redondeado con `q_fraccion` (half-up). Con IVA 16% equivale
  a 10.6667% de la base ($1,066.67 sobre $10,000.00); con IVA 8% de frontera,
  5.3333% ($533.33 sobre $10,000.00).
- **Tasas:** la tasa declarada por concepto (`TasaOCuota`) o, si el XML solo trae
  la cabecera, la tasa implícita (`importe retenido / base`) se compara con la
  esperada: tolerancia de 0.05 puntos porcentuales en ISR y 0.01 en IVA (el SAT
  publica `0.106667` frente a 2/3 exacto de 0.16).
- **Cuadre concepto vs. cabecera:** si el XML desglosa retenciones por concepto,
  la suma por impuesto debe igualar la retención de la cabecera dentro de $0.01.
- **No aplica** (sin falsos positivos): persona moral a persona moral, emisor
  612 que solo vende mercancía, RESICO con su 1.25%, y facturas mixtas donde la
  retención se calcula solo sobre los servicios profesionales.

## Hallazgos nuevos

| Código | Gravedad | Cuándo |
|---|---|---|
| `FISCAL_RET_ISR_TASA` | BLOQUEO | La tasa de ISR declarada o implícita no es la de la tabla (p. ej. 5% o 10% en RESICO) |
| `FISCAL_RET_ISR_IMPORTE` | BLOQUEO | El ISR retenido no coincide con la tasa esperada sobre la base de honorarios, o se retuvo sin base |
| `FISCAL_RET_IVA_TASA` | BLOQUEO | La tasa de IVA retenido no equivale a 2/3 del IVA trasladado (p. ej. 8% de la base o el 16% completo) |
| `FISCAL_RET_IVA_IMPORTE` | BLOQUEO | El IVA retenido no equivale a 2/3 del IVA trasladado, o se retuvo IVA sin IVA que retener |
| `FISCAL_RET_OMITIDA_ISR` | BLOQUEO / ALERTA | Honorarios PF a PM sin retención de ISR. BLOQUEO en 612, 621 y 626; ALERTA si solo la clave o descripción lo sugieren |
| `FISCAL_RET_OMITIDA_IVA` | BLOQUEO / ALERTA | Honorarios PF a PM sin la retención de IVA, con la misma regla de gravedad |
| `FISCAL_RET_CABECERA` | BLOQUEO | La suma de retenciones por concepto difiere de la cabecera en más de $0.01 |

Las omisiones se atribuyen al proveedor (`causante="proveedor"`) con la acción
«solicitar sustitución del CFDI con las retenciones de honorarios».

## Documentos sin conceptos (PDF, Excel, CSV)

Cuando un documento sin desglose declara `iva_retenido` o `isr_retenido` mayor
que cero, no se inventan conceptos ni régimen: solo se revisa que la retención
tenga sentido frente a la base y al IVA trasladado.

| Situación | Código | Gravedad |
|---|---|---|
| IVA retenido distinto de 2/3 del IVA trasladado | `FISCAL_RET_IVA_INCOHERENTE` | ALERTA |
| ISR retenido fuera de 10% o 1.25% de la base | `FISCAL_RET_ISR_INCOHERENTE` | ALERTA |
| IVA retenido sin IVA trasladado | `FISCAL_RET_IVA_IMPORTE` | BLOQUEO |
| ISR retenido mayor que la base | `FISCAL_RET_ISR_IMPORTE` | BLOQUEO |
| Retención negativa | `FISCAL_RET_NEGATIVA` | BLOQUEO |

Una retención coherente en un PDF (10% de ISR y 2/3 de IVA) no genera ninguna
alerta de retención.

## Ejemplos (base $10,000.00, IVA 16% $1,600.00, ISR 10% $1,000.00, IVA retenido 2/3 $1,066.67)

| Caso | Total declarado | Resultado en G3 |
|---|---|---|
| Honorarios 612 correctos | $9,533.33 | PASA, sin hallazgos |
| ISR retenido al 5% ($500.00) | $10,033.33 | FALLA: `FISCAL_RET_ISR_TASA` (10% vs 5%) y `FISCAL_RET_ISR_IMPORTE` ($1,000.00 vs $500.00) |
| IVA retenido al 8% de la base ($800.00) | $9,800.00 | FALLA: `FISCAL_RET_IVA_TASA` (10.6667% vs 8%) y `FISCAL_RET_IVA_IMPORTE` ($1,066.67 vs $800.00) |
| Retenciones omitidas | $11,600.00 | FALLA: `FISCAL_RET_OMITIDA_ISR` y `FISCAL_RET_OMITIDA_IVA` |
| Frontera con IVA 8% ($800.00) y retención 2/3 ($533.33) | $9,266.67 | PASA, sin hallazgos |
| RESICO 626 con ISR 1.25% ($125.00) | $10,408.33 | PASA, sin hallazgos |
| Persona moral a persona moral sin retenciones | $11,600.00 | PASA, sin hallazgos |
| Retenciones por concepto que suman $1,000.00 y cabecera con $900.00 | $9,633.33 | FALLA: `FISCAL_RET_CABECERA` ($1,000.00 vs $900.00) y `FISCAL_RET_ISR_IMPORTE` |

## Pruebas

- `engine/pruebas.py`: `test_retenciones_honorarios` y
  `test_retenciones_sin_conceptos` (todos los casos anteriores, tasa por
  concepto, factura mixta, RESICO, frontera y documentos sin conceptos).
- `engine/pruebas_cfdi.py`: `test_retenciones` (fixture 04 existente, ahora
  validando activamente 10% y 2/3) y `test_retenciones_honorarios_fixtures` con
  los XML de `engine/fixtures_retenciones/` (10 archivos).
- `engine/simulador.py` conserva sus 43 casos sin cambios y en verde.
- `escritorio/e2e/escritorio.spec.ts`: prueba E2E «retenciones de honorarios: un CFDI con ISR retenido al 5% se bloquea en G3 y muestra la evidencia». Inicia sesión como administrador en la app real, carga por la interfaz un XML de honorarios 612 a nombre de la empresa E2E (ISR retenido al 5%, $500.00 en vez de $1,000.00), espera a que el worker lo audite y comprueba que la bandeja lo marca como excepción y que el detalle muestra la puerta G3 en FALLA con `FISCAL_RET_ISR_TASA` (esperado 10% contra encontrado 5%) y `FISCAL_RET_ISR_IMPORTE` ($1,000.00 contra $500.00). E2E Auditoría 7/7, Contabilidad 2/2 y OTA 2/2 en verde.

## Límites conocidos

- La clasificación de «servicios profesionales» usa régimen, clave del SAT y
  descripción del concepto; no sustituye el análisis jurídico de un caso
  dudoso: por eso los regímenes no profesionales quedan en `ALERTA`.
- No recalcula retenciones de otros supuestos (arrendamiento, autotransporte,
  comisionistas, RESICO con retención distinta a servicios profesionales). Si el
  XML las desglosa por concepto, sí se revisa que sumen la cabecera.
- El motor valida el CFDI contra sí mismo y contra las tasas de la tabla; no
  consulta constancias fiscales ni el estatus del proveedor.
