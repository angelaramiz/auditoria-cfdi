# Referencia fiscal: reglas, códigos y conjunto de prueba

**Estado:** borrador interno de trabajo (paso 1 del plan de resultado fiscal confiable).
**Base:** `master` `158c492` (backend `0.38.0`, escritorio `0.6.9`).
**Fecha:** 23-dic-2026.
**Advertencia:** este documento y el conjunto de `engine/referencia/` son un
borrador interno. No están validados por un fiscalista, no usan CFDI reales ni
de clientes y **no certifican** la exactitud del resultado fiscal. El tablero
de 47 casos del simulador (43 originales más 4 de IVA del plan v0.4) sigue siendo una prueba de regresión interna.

**Qué significa 47/47 con 0 FP y 0 FN:** es una línea base de regresión, **no
una medida de exactitud fiscal**. Los 47 casos salen del mismo simulador y las
respuestas esperadas las escribió este proyecto; sirven para detectar que un
cambio rompa lo ya acordado, no para afirmar que el motor acierta contra la
realidad. La exactitud solo se podrá medir con CFDI reales autorizados y un
fiscalista que valide los esperados.

**Alcance:** el manifiesto v0.4 es solo para el tablero base ampliado (semilla 0, 47
casos: 43 originales y 4 de IVA). Las semillas 7, 19 y 42 no se evalúan con él: cambian importes
absolutos de evidencia y cantidad de casos, y el calificador solo avisa cuando
recibe una semilla distinta de 0.

## 1. Cómo se produce un resultado

1. **Ingesta y lectura del XML** (`engine/parser_cfdi.py`, `engine/cargador.py`):
   valida forma, catálogo, timbre y duplicados del lote. Un hallazgo `BLOQUEO`
   deja el comprobante rechazado o sin factura auditables; los `INFO` solo
   avisan (por ejemplo, nómina o complementos no auditados).
2. **Cadena de seis puertas** (`engine/gates.py:93-132`):
   - `G1` Integridad (`gates.py:47-65`).
   - `G2` Vigencia (`gates.py:68-81`).
   - `G3` Cuadre aritmético y retenciones (`motor_fiscal.py`).
   - `G4` Conciliación y complementos de pago (`conciliacion.py`, `complementos.py`).
   - `G5` Categorización contable (`categorizacion.py`).
   - `G6` Pre-flight (`gates.py:84-90`).
3. **Estado:** `LISTO` si ninguna puerta tiene un `BLOQUEO`; `EXCEPCION` si
   alguna puerta falla. Una `ALERTA` o un `INFO` no bloquean, pero forman parte
   de los hallazgos esperados y de las métricas.
4. **Fuente de verdad** (`engine/verdad.py`): verifica sellos, XSD, estatus,
   REP, OC, IVA y contabilidad; permite descartar un falso positivo con motivo.
   No cambia el estado de la auditoría, pero queda como evidencia.

## 2. Inventario de códigos por etapa y puerta

Convención: `B` = `BLOQUEO`, `A` = `ALERTA`, `I` = `INFO`. El causante es el
responsable por defecto del aviso. La línea es la de `158c492`.

### 2.1 Ingesta: lectura del XML (`parser_cfdi.py`)

| Código | Grav. | Causante | Qué detecta | Línea |
|---|---|---|---|---|
| `XML_FALTA_ATRIBUTO` | B | variable | Falta un atributo obligatorio o un nodo requerido | 159, 408 |
| `XML_VACIO` | B | proveedor | XML vacío | 344 |
| `XML_MAL_FORMADO` | B | proveedor | XML que no se puede leer | 354 |
| `XML_RAIZ` | B | proveedor | Raíz o namespace incorrecto | 362, 371 |
| `XML_VERSION` | B | proveedor | Versión distinta de 4.0/3.3 | 385 |
| `XML_TIPO` | B | proveedor | Tipo de comprobante no soportado | 413 |
| `XML_METODO_PAGO` | B | proveedor | Método de pago inválido o ausente | 423 |
| `XML_FORMA_PAGO` | A | proveedor | Forma de pago inválida o ausente | 436 |
| `XML_TIPO_CAMBIO` | B | proveedor | Tipo de cambio inválido en moneda extranjera | 444 |
| `XML_RFC_INVALIDO` | B | proveedor | RFC con forma inválida | 467 |
| `XML_RFC_GENERICO` | B | proveedor | RFC genérico del receptor | 478 |
| `XML_RECEPTOR_AJENO` | B | proveedor | Receptor distinto al de la empresa | 489 |
| `XML_RETENCION_IMPUESTO` | A | proveedor | Impuesto de retención no reconocido | 534 |
| `XML_IVA_CUOTA` | A | proveedor | Cuota de IVA mal capturada en el concepto | 572 |
| `XML_IEPS_BASE` | A | proveedor | Base de IEPS inválida | 585 |
| `XML_IEPS_CUOTA` | A | proveedor | Cuota de IEPS inválida | 594 |
| `XML_OBJETO_IMP` | B | proveedor | Objeto de impuesto inválido | 604 |
| `XML_OBJETO_IMP_SIN_DESGLOSE` | A | proveedor | Objeto de impuesto sin el desglose que exige el SAT | 614 |
| `XML_CONCEPTO_IMPORTE` | B | proveedor | Importe del concepto no coincide con cantidad × valor unitario | 627 |
| `XML_UUID_INVALIDO` | B / A | proveedor | UUID del timbre inválido (B) o documento relacionado del REP (A) | 682, 258 |
| `XML_SIN_TIMBRE` | B | proveedor | CFDI sin Timbre Fiscal Digital | 691 |
| `XML_REP_SIN_PAGO` | B | proveedor | Complemento de pago sin nodo de pago | 202 |
| `XML_REP_MULTIPAGO_MIXTO` | B | proveedor | Varios pagos con monedas mixtas | 226 |
| `XML_REP_MULTIPAGO` | I | proveedor | Varios pagos consolidados | 277 |
| `XML_DEMASIADO_GRANDE` | B | proveedor | Archivo sobre el límite de tamaño | 318 |
| `XML_ENTIDAD_PROHIBIDA` | B | proveedor | XML con entidades prohibidas | 331 |
| `XML_COMPLEMENTO_NO_AUDITADO` | I | sistema | Complemento distinto de pagos/timbre (p. ej. Carta Porte) | 713 |
| `XML_NOMINA` | I | interno | Recibo de nómina: no se arma factura | 724 |
| `XML_XSD` | B | proveedor | El XML no valida contra el XSD oficial | 796 |
| `XML_XSD_CATALOGO` | A | sistema | Catálogo del XSD con error o faltante | 784 |
| `XML_XSD_NO_DISPONIBLE` | I | sistema | No hay XSD local para validar | 807 |

### 2.2 Ingesta: duplicados del lote (`cargador.py`)

| Código | Grav. | Causante | Qué detecta | Línea |
|---|---|---|---|---|
| `DOC_TOTAL_DISTINTO_XML` | B | interno | Dos copias del mismo UUID difieren en total | 253 |
| `DOC_CONFIRMADO_POR_XML` | I | sistema | Documento que confirma un XML ya presente | 264 |
| `XML_DUPLICADO` | A | sistema | XML idéntico a otro del mismo lote | 305 |
| `XML_DUPLICADO_DISTINTO` | B | proveedor | Mismo UUID con contenido distinto | 307 |
| `XML_SUSTITUCION` | A | proveedor | Sustitución del mismo UUID en el lote | 309 |
| `DOC_DUPLICADO_XML` | I | sistema | Documento que repite un CFDI ya cargado como XML | 334 |
| `DOC_TOTAL_DISTINTO` | B | interno | Copias del mismo UUID en otros formatos con total distinto | 350 |
| `DOC_DUPLICADO` | I | interno | Copia del mismo comprobante en otro formato | 350 |

### 2.3 G1 Integridad (`gates.py:47-65`)

| Código | Grav. | Causante | Qué detecta |
|---|---|---|---|
| `INT_UUID` | B | proveedor | UUID ausente o con longitud inválida |
| `INT_RFC_EMISOR` | B | proveedor | RFC del emisor con longitud inválida |
| `INT_RFC_RECEPTOR` | B | interno | RFC del receptor con longitud inválida |
| `INT_FECHA_FUTURA` | B | proveedor | Fecha de la factura posterior a hoy |
| `INT_TOTAL_CERO` | B | proveedor | Total menor o igual a cero |

### 2.4 G2 Vigencia (`gates.py:68-81`)

| Código | Grav. | Causante | Qué detecta |
|---|---|---|---|
| `VIG_ESTATUS` | B | proveedor | Estatus SAT distinto de «vigente» |

### 2.5 G3 Cuadre aritmético y retenciones (`motor_fiscal.py`)

| Código | Grav. | Causante | Qué detecta | Línea |
|---|---|---|---|---|
| `FISCAL_SIN_CONCEPTOS` | B | proveedor | Factura sin conceptos | 74 |
| `FISCAL_TASA_INVALIDA` | B | proveedor | Tasa de IVA fuera de 16/8/0/exento | 93 |
| `FISCAL_SUBTOTAL` | B | proveedor | Subtotal no cuadra con conceptos | 119 |
| `FISCAL_DESCUENTO` | B | proveedor | Descuento no cuadra | 120 |
| `FISCAL_IVA` | B | proveedor | IVA trasladado no cuadra | 121 |
| `FISCAL_IEPS` | B | proveedor | IEPS no cuadra | 122 |
| `FISCAL_TOTAL` | B | proveedor | Total no cuadra | 499 |
| `FISCAL_RET_CABECERA` | B | proveedor | Retención de cabecera distinta a la suma por concepto | 220 |
| `FISCAL_RET_OMITIDA_ISR` | B/A | proveedor | Servicios profesionales PF a PM sin retención de ISR (B si el régimen es de honorarios; A en otros) | 246 |
| `FISCAL_RET_ISR_TASA` | B | proveedor | Tasa de ISR retenido distinta a la que toca | 278 |
| `FISCAL_RET_ISR_IMPORTE` | B | proveedor | Importe de ISR retenido distinto al recalculado | 302 |
| `FISCAL_RET_OMITIDA_IVA` | B/A | proveedor | Falta la retención de IVA (2/3) en servicios profesionales | 317 |
| `FISCAL_RET_IVA_TASA` | B | proveedor | Tasa de IVA retenido distinta a 2/3 | 354 |
| `FISCAL_RET_IVA_IMPORTE` | B | proveedor | Importe de IVA retenido distinto al recalculado | 378 |
| `FISCAL_RET_NEGATIVA` | B | proveedor | Retención negativa | 408 |
| `FISCAL_RET_IVA_INCOHERENTE` | A | proveedor | Retención de IVA sin IVA trasladado suficiente | 430 |
| `FISCAL_RET_ISR_INCOHERENTE` | A | proveedor | Retención de ISR sin base congruente | 451 |
| `FISCAL_SIN_SUBTOTAL` | B | proveedor | Sin subtotal declarado | 489 |
| `FISCAL_IVA_TASA` | B | proveedor | IVA de cabecera no corresponde a la tasa del concepto | 510 |
| `FISCAL_SIN_DESGLOSE` | A | proveedor | IEPS o impuesto sin desglose en el concepto | 519 |
| `FISCAL_FORMA_PAGO` | A | proveedor | Forma de pago ausente o inválida en la factura | 538 |
| `FISCAL_FORMA_PAGO_99` | B | proveedor | Forma de pago «99 por definir» en factura | 550 |
| `FISCAL_PUE_SIN_FORMA` | A | proveedor | PUE sin forma de pago | 562 |
| `FISCAL_TIPO_CAMBIO` | B | proveedor | Tipo de cambio 1 o ausente en moneda extranjera | 574 |
| `FISCAL_NOTA_SIN_ORIGEN` | B | proveedor | Egreso o nota de crédito sin UUID relacionado | 586 |

### 2.6 G4 Conciliación (`conciliacion.py`)

| Código | Grav. | Causante | Qué detecta | Línea |
|---|---|---|---|---|
| `CONC_TIPO_CAMBIO_DISTINTO` | B | variable | Tipo de cambio del documento distinto al configurado en Setup | 129 |
| `CONC_MONEDA_INVALIDA` | B | interno | Moneda no soportada o sin tipo de cambio | 162, 324 |
| `CONC_DIFERENCIA_OC` | B | proveedor | Factura fuera de la orden de compra y de la tolerancia | 195 |
| `CONC_TOLERANCIA` | A | fiscalista | Diferencia dentro de la tolerancia | 209 |
| `CONC_TIPO_GASTO_NO_CONFIGURADO` | B | sistema | Tipo de gasto sin tolerancia en Setup | 258 |
| `CONC_SIN_OC` | B | interno | Factura sin orden de compra | 274 |
| `CONC_OC_NO_APROBADA` | B | interno | Orden de compra no aprobada | 286 |
| `CONC_SOBREPAGO` | B | interno | Pago mayor al total de la factura | 339 |
| `CONC_PUE_SIN_PAGO` | A | interno | PUE sin pago registrado | 353 |
| `CONC_PUE_PAGO_PARCIAL` | A | interno | PUE con pago parcial | 366 |
| `CONC_PAGO_NO_COINCIDE` | B | interno | Pago interno contra REP no coincide | 406 |

### 2.7 G4 Complementos de pago (`complementos.py`)

| Código | Grav. | Causante | Qué detecta | Línea |
|---|---|---|---|---|
| `REP_SIN_DOCTOS` | B | proveedor | REP sin documentos relacionados | 49 |
| `REP_TIPO_CAMBIO` | B | proveedor | Tipo de cambio inválido en el REP | 69 |
| `REP_PADRE_INEXISTENTE` | B | proveedor | Factura pagada que no existe en el contexto | 91 |
| `REP_PADRE_NO_INGRESO` | B | proveedor | Documento pagado que no es ingreso | 105 |
| `REP_PADRE_PUE` | B | proveedor | REP sobre una factura PUE | 117 |
| `REP_PADRE_CANCELADO` | B | proveedor | REP sobre factura cancelada | 130 |
| `REP_RFC_DISTINTO` | B | proveedor | RFC del REP distinto al de la factura | 142 |
| `REP_MONEDA_DR` | B | proveedor | Moneda del documento relacionado inválida | 156 |
| `REP_EQUIVALENCIA` | B | proveedor | Equivalencia del documento relacionado inválida | 172 |
| `REP_EQUIVALENCIA_CERO` | B | proveedor | Equivalencia en cero | 188 |
| `REP_PAGO_INVALIDO` | B | proveedor | Pago con monto o fecha inválidos | 215 |
| `REP_SOBREPAGO` | B | proveedor | REP con sobrepago | 228 |
| `REP_SALDO_INSOLUTO` | B | proveedor | Saldo insoluto mal calculado | 242 |
| `REP_MONTO_TOTAL` | B | proveedor | Monto total del REP no coincide con la suma de pagos | 260 |
| `REP_PARCIALIDAD` | B | proveedor | Parcialidad fuera de secuencia | 315 |
| `REP_CADENA_SALDOS` | B | proveedor | Cadena de saldos de parcialidades no empata | 333, 350 |
| `REP_FALTANTE` | B | proveedor | Falta el REP de una factura PPD | 372 |

### 2.8 G5 Categorización (`categorizacion.py`) y G6 Pre-flight (`gates.py:84-90`)

| Código | Grav. | Causante | Qué detecta |
|---|---|---|---|
| `CAT_SIN_REGLA` | A | fiscalista | Sin regla contable para clave o descripción |
| `PRE_RECEPTOR` | B | interno | Falta RFC del receptor |
| `PRE_CUENTA` | B | fiscalista | Sin cuenta contable asignada y con conceptos |

## 3. Huecos conocidos del motor

Estos huecos ya estaban documentados en la revisión de solo lectura de
`158c492`. En el conjunto de referencia se reportan como **«no cubierto»** y no
se cuentan como acierto mientras no haya una regla validada.

| Hueco | Evidencia | Efecto en el resultado |
|---|---|---|
| Nómina solo produce aviso `XML_NOMINA` y no arma factura | `parser_cfdi.py:723-736`; `docs/hoja-de-ruta.md:202` | Fuera de la auditoría de facturas; no bloquear ni contar como acierto |
| Traslado se trata como factura | `parser_cfdi.py:735-737`; `gates.py:62-63` | Un traslado con total 0 da `INT_TOTAL_CERO` (B) y `FISCAL_FORMA_PAGO` (A): falso positivo probable |
| Cancelados sin consulta al SAT | `dominio.py:96`; `001_esquema.sql:33`; `gates.py:68-81` | `estatus_sat` vale «vigente» por omisión; una cancelada puede pasar G2 |
| Duplicados solo dentro del lote | `cargador.py:272-311` | No hay deduplicación global entre lotes |
| EFOS / 69-B sin regla ni consulta | `docs/contabilidad-resultados.md:357-358, 482-483` | No cubierto |
| Retenciones de arrendamiento, autotransporte, comisionistas y RESICO distinto | `docs/retenciones-honorarios.md:123-125` | Solo se recalculan honorarios profesionales 612/621/626 |
| Moneda extranjera fuera de libro de IVA y resultados | `docs/libro-iva.md:37, 75`; `docs/contabilidad-resultados.md:471` | No se audita su efecto en IVA ni en estados financieros |
| Deducción de ISR es marca manual | `docs/libro-iva.md:76-77` | No hay regla automática de no deducibles |
| Estatus SAT real y descarga con e.firma sin validar | `docs/fuente-de-verdad.md:327-328`; `docs/dos-servicios.md:619-622` | G2 confía en el dato local mientras no haya consulta real |
| Complementos distintos de pago (Carta Porte y otros) | `parser_cfdi.py:711-721` | Solo aviso `XML_COMPLEMENTO_NO_AUDITADO` |
| Notas de crédito con efecto en otro mes | `docs/contabilidad-resultados.md:473` | No se maneja el efecto contable |

## 4. Borrador interno del conjunto sintético v1

### 4.1 Estructura

- `engine/referencia/manifiesto_v0.json`: manifiesto de casos, versión
  `0.4-borrador-interno`, con los **47 casos del simulador** declarados y
  evaluados uno a uno. Cada caso tiene `id`, `origen` (`sintetico`),
  `categoria`, `descripcion`, `resultado_id` (para empatar con la salida del
  simulador), `fundamento` (ley, artículo o guía para que lo valide el
  fiscalista), `esperado.estado`, `esperado.hallazgos` (lista de `{codigo,
  gravedad, causante}`) y `esperado.evidencia` opcional (cifras exactas al
  centavo). Los casos que requieren mirada especial llevan `nota_fiscalista`,
  `limites` o `naturaleza`.
- `no_cubiertos`: 11 huecos que no se evalúan ni cuentan como acierto; el
  calificador exige la lista fija de 11 temas aprobados, cada uno con motivo,
  y falla si un tema falta, sobra, se repite o se sustituye.
- La evidencia de cada esperado contiene todas las claves de la definición
  escrita a mano del simulador; cuando agrega claves adicionales que el
  simulador también declara, están anotadas como tales y no contradicen la
  definición. Las pruebas comparan estado, códigos y evidencia contra esa
  definición.
- `revision_fiscalista`: lista de puntos que el fiscalista debe validar
  (casos S-002, S-004, S-005, S-012 y S-016, y todos los esperados con
  nombre/rol, fecha y criterio).
- `engine/referencia_eval.py`: calificador de falsos positivos (FP) y falsos
  negativos (FN) por caso, por regla y por puerta. Lee el manifiesto y una
  salida JSON del simulador (`python simulador.py --json salida.json`), o el
  mismo formato con casos y hallazgos. No usa base de datos ni red.
- `engine/pruebas_referencia_eval.py`: pruebas del calificador; una prueba por
  mutación: manifiesto vacío, caso faltante o duplicado, resultado_id
  duplicado, cobertura no_cubierto en un caso, hallazgo duplicado (esperado u
  observado), resultado duplicado, resultado extra, gravedad o causante
  ausente, metadatos distintos, evidencia desviada, FP de alerta, FN fiscal,
  no_cubiertos ausente o incompleto y JSON mal formado o con estructura
  inválida.

### 4.2 Qué mide el calificador

- Por caso: estado esperado contra observado; códigos esperados contra
  hallados; gravedad y causante; evidencia numérica cuando el manifiesto la
  declara.
- Por regla (código): verdaderos positivos, FP y FN. Con los 47 casos del tablero
  quedan cubiertas también las reglas antes sin caso, como `INT_RFC_EMISOR`,
  `INT_FECHA_FUTURA`, `INT_RFC_RECEPTOR`, `FISCAL_SIN_CONCEPTOS`,
  `FISCAL_TIPO_CAMBIO`, `CONC_SIN_OC`, `CONC_OC_NO_APROBADA`, `CONC_SOBREPAGO`,
  `REP_PADRE_PUE`, `CONC_TOLERANCIA`, `CONC_TIPO_GASTO_NO_CONFIGURADO`,
  `CONC_MONEDA_INVALIDA`, `CONC_PUE_PAGO_PARCIAL`, `CONC_PAGO_NO_COINCIDE` y
  `REP_PARCIALIDAD`.
- Por puerta: la misma cuenta agrupada por prefijo (`INT` → G1, `VIG` → G2,
  `FISCAL` → G3, `CONC`/`REP` → G4, `CAT` → G5, `PRE` → G6, `XML`/`DOC` →
  ingesta).
- Globales: FP sobre hallazgos esperados, casos con FP sobre excepciones
  esperadas, FN en bloqueos fiscales y de vigencia, controles limpios con
  bloqueo inventado.
- Los códigos de `no_cubiertos` no suman aciertos ni se evalúan como FN.
- Los 11 huecos de `no_cubiertos` aparecen siempre en el resultado, tanto en
  el reporte JSON (lista `no_cubiertos` con `tema` y `motivo`, más su conteo
  en `resumen`) como en la salida de texto, aunque haya FP, FN o casos sin
  resultado. El reporte también lleva la advertencia de que 47/47 con 0 FP y
  0 FN es base de regresión y no mide exactitud fiscal.
- Los 4 casos nuevos de IVA (S-044 a S-047: 1A, 1B, 1C y 4) llevan
  `requiere_validacion_fiscalista: true` y la nota de criterio pendiente en su
  `fundamento`. El caso 2 (PPD recibida) y los escenarios del libro se evalúan
  aparte con `engine/iva_libro_eval.py` y
  `engine/referencia/iva_libro_escenarios_v0.json`, como paso
  `libro_iva_escenarios` de `scripts/verificar.py`; no cambian el cálculo del
  libro ni el calificador por factura.

### 4.3 Reglas de falla cerrada del calificador

El calificador no da por bueno un resultado incompleto o ambiguo; si algo de
esto ocurre, `resumen.cumple_criterio_interno` queda en `false`, la lista
`errores` lo explica y el programa sale con código distinto de 0:

- manifiesto `{}` o sin casos, o caso sin `id` o `resultado_id`;
- `id` de caso o `resultado_id` repetido en el manifiesto;
- falta alguno de los 47 casos del tablero con su `resultado_id` fijo, sobra un caso
  o cambia el emparejamiento (lista fija `CASOS_BASE` en el calificador);
- `cobertura: "no_cubierto"` dentro de `casos` (los huecos solo van en
  `no_cubiertos`); ningún caso puede excluirse: no hay exclusiones aprobadas y
  un `cobertura: "excluido"` con o sin motivo es error;
- la huella sha256 canónica de los 47 esperados y del texto fiscal
  (`HUELLA_ESPERADOS`, sobre `id`, `resultado_id`, estado, hallazgos con
  gravedad y causante, evidencia y `fundamento` de cada caso, más `tema` y
  `motivo` de los no cubiertos) no coincide con la aprobada; cualquier cambio
  de esperados, fundamento o motivo exige actualizarla a propósito tras
  revisión explícita y del fiscalista cuando esté asignado;
- un hallazgo observado sin `codigo`, o un hallazgo esperado sin `gravedad`
  válida o sin `causante`;
- hallazgo esperado repetido en un mismo caso, o hallazgo observado repetido
  (aunque una copia venga como ALERTA), que además se lista en
  `duplicados_observados` del caso;
- resultado repetido en la salida del motor (se reporta el id duplicado) o
  resultado cuyo id no existe en el manifiesto, listado en
  `resultados_extra`;
- gravedad o causante ausente o distinto en un hallazgo observado;
- evidencia numérica distinta aunque sea un centavo, estado incorrecto o
  cualquier FP, incluso una ALERTA en un control limpio;
- `no_cubiertos` ausente, con cantidad distinta de 11, con un tema no
  aprobado (lista fija `TEMAS_NO_CUBIERTOS`), sin tema o sin motivo;
- JSON mal formado o estructura inválida: error controlado con mensaje, sin
  traza de Python, y salida 1.

El criterio interno es estricto: solo pasa con todos los casos evaluados y
correctos, sin errores ni avisos pendientes que oculten un fallo.

### 4.4 Criterio de aceptación propuesto (a confirmar por el fiscalista)

- `0` falsos negativos en bloqueos fiscales y de vigencia.
- Falsos positivos `< 10%` al inicio y `< 3%` después.
- Ningún caso de control limpio con un bloqueo inventado.
- Estados y cifras exactos; un centavo desviado cuenta como fallo de evidencia.
- Toda versión que cambie un esperado requiere nueva validación del fiscalista.
- Mientras no haya fiscalista ni fuente de CFDI reales definida, el reporte se
  etiqueta **borrador interno** y no se declara «confiable».

### 4.5 Límites y puntos para el fiscalista

- **S-002 (C02, honorarios con retenciones):** el emisor `NDI150203K21` tiene
  RFC de 12 (persona moral). La retención de ISR 10% y de IVA 2/3 corresponde a
  servicios profesionales de persona física pagados por persona moral (LISR
  art. 106; LIVA art. 1-A fr. II a; RLIVA art. 3 fr. I a). El motor solo
  revisa retenciones cuando el emisor tiene 13 caracteres
  (`motor_fiscal.py:179`). El esperado no se cambia por cuenta propia.
- **S-004 (C04, nota de crédito):** el UUID relacionado `…0099` no existe en
  el contexto; el motor solo exige que haya un UUID relacionado
  (`motor_fiscal.py:584-586`). Límite del caso.
- **S-005 (D01, UUID inválido):** G1 solo revisa longitud menor a 8
  (`gates.py:49`); no valida el formato completo del UUID. Límite del caso.
- **S-012 (D17, PUE sin pago):** queda `LISTO` con alerta
  `CONC_PUE_SIN_PAGO`; confirmar si el tratamiento fiscal es correcto.
- **S-016 (M05, tipo de cambio distinto):** `CONC_TIPO_CAMBIO_DISTINTO` es una
  regla interna de Setup. La Guía de llenado del CFDI 4.0 (Anexo 20) admite el
  tipo de cambio FIX dentro de un porcentaje de `c_Moneda`; no presentarlo como
  incumplimiento fiscal.
- **Traslados y nómina:** el motor trata traslados como factura (posible falso
  positivo con total 0) y la nómina solo genera el aviso `INFO XML_NOMINA`; son
  huecos declarados como no cubiertos y el fiscalista debe validar su
  tratamiento.
- **Semillas:** el manifiesto solo evalúa el tablero base (semilla 0). Con
  semillas 7, 19 y 42 los importes absolutos y la cantidad de casos cambian,
  así que el resultado del calificador es solo para el tablero base.
- **Todos los esperados** necesitan, antes de quitar la etiqueta de borrador,
  nombre y rol del fiscalista, fecha y criterio de validación por caso. Cada
  caso ya trae su `fundamento` como propuesta para esa revisión.

### 4.6 Pendientes para cerrar el v1

1. Que Angel defina la fuente de CFDI reales y el fiscalista validador.
2. Ampliar el manifiesto a ~50 casos (meta inicial) con XML sintéticos
   propios, no solo referencias al simulador actual. El plan de los casos de
   IVA 1 a 6 está en [`docs/referencia-iva-plan.md`](referencia-iva-plan.md):
   ya incorpora los casos de norma clara 1A, 1B, 1C y 4 en el manifiesto v0.4
   y los casos del libro en el evaluador de escenarios; los pendientes del
   fiscalista siguen inactivos y no se cambia el cálculo.
3. Validación del fiscalista caso por caso (nombre/rol, fecha y criterio).
4. El calificador ya corre como paso explícito de `scripts/verificar.py`
   (simulador base + `referencia_eval.py`); cuando el conjunto tenga validación
   del fiscalista, ese paso pasa a ser bloqueante de publicación sin la
   etiqueta de borrador.

## 5. Cómo correr el borrador

```bash
cd engine
python simulador.py --json /tmp/simulacion.json
python referencia_eval.py --manifiesto referencia/manifiesto_v0.json \
  --resultados /tmp/simulacion.json
python pruebas_referencia_eval.py
python iva_libro_eval.py --escenarios referencia/iva_libro_escenarios_v0.json
python pruebas_iva_libro_eval.py
```

En la raíz del repo, `python scripts/verificar.py` incluye además el paso
explícito `referencia_fiscal` (simulador base y calificador contra el
manifiesto) y el paso aparte `libro_iva_escenarios` (escenarios del Libro de
IVA). Con `--solo referencia_fiscal` o `--solo libro_iva_escenarios` se
ejecuta solo el paso correspondiente; un filtro que no coincide con ningún
paso o de solo espacios sale con código distinto de cero.
