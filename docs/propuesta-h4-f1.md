# H4-F1 — Propuesta de pantallas tipo hoja de cálculo (versión 2 corregida)

**Fecha:** 26-dic-2026. **Corrección de la versión 1** auditada en `255afa4` (dictamen NO APTA `c-my4ee7po-c787`): atiende los bloqueantes **A-1** (la explicación del resultado parte de lo que decide el estado, no de los hechos de Fuente de verdad) y **M-1** (reglas explícitas de cada total, sin cifras que mezclen lo no comparable) y precisa las observaciones 1 a 11. El documento no cambia el producto; describe columnas, filtros, totales, colores, navegación y comportamiento de **Monitoreo**, **Resultados** y **Detalle del auditor** antes de programar las fases siguientes.

La base visual es la hoja que ya usa la app (`HojaCalculo.tsx`: cuadrícula con letras de columna, números de fila, búsqueda, selección con teclado y copia TSV). H4 la convierte en la forma principal de leer las tres pantallas, reutilizando el componente en vez de duplicar tablas.

## 0. Respuesta al dictamen anterior

- **A-1 corregido:** el bloque «Por qué quedó así» se arma con lo que decide el estado efectivo: regreso a revisión o cambio posterior, ajuste manual vigente y bloqueos abiertos de las puertas G1–G6 (todos, con puerta, mensaje, esperado, encontrado, causante y acción). Los hechos de «Fuente de verdad» pasan a un segundo bloque, «Comprobaciones», y nunca se usan solos para explicar Listo/Excepción. Se corrigió el ejemplo del cuadre de IVA: la autoridad es el recálculo.
- **M-1 corregido:** se define la regla de cada total. No hay una cifra MXN única que mezcle ingresos, notas de crédito, canceladas ni lados; se muestran cifras rotuladas por lado (emitidas/recibidas) y categoría (Ingresos I, Notas de crédito E, Otros comprobantes, Canceladas, No encontradas), con otra moneda contada aparte. En Resultados se separa «Del mes completo» de «Subtotales de lo filtrado» y se suman por sección; el resultado se calcula con signos (Ingresos − Costos − Gastos), nunca sumando los tres grupos.
- **Observaciones precisadas:** estatus SAT tomado de la última consulta (no del default local), segunda revisión visible, conservación del expediente técnico actual, conteos de Monitoreo definidos, atraso definido, filtros y API completos con una sola definición, selector y estado del mes, cambios de navegación móvil declarados, columnas importantes por pantalla, teclado/refresco y reglas de exportación.

## 1. Principios comunes

- **Una fila es un hecho o un documento.** Nunca se esconde el total ni el estado; las columnas técnicas (UUID, RFC) pueden acortarse visualmente pero se ven completas al abrir o al copiar la celda.
- **Encabezado fijo y totales fijos.** El encabezado se queda al hacer scroll vertical; la fila de totales se queda abajo; la primera columna de datos y la columna del número de fila se congelan al hacer scroll horizontal (no sólo el número). Si el filtro falla o cambia, no se dejan filas ni totales del filtro anterior como si fueran vigentes: se vacían o se marcan expresamente como no vigentes.
- **Cada total dice qué suma y qué no.** Todo importe lleva rótulo de lado y categoría. Sólo se suman importes en MXN dentro del mismo grupo y categoría; las facturas en otra moneda se cuentan aparte y nunca se convierten ni se suman a MXN. Las canceladas y no encontradas van en su propia categoría, no dentro de Ingresos ni Notas. No se muestra una cifra neta única salvo que Ángel defina qué resta y qué excluye.
- **Cualquier columna se filtra y se ordena.** Cada encabezado tiene botón de orden con flecha y `aria-sort`; cada columna tiene filtro (texto o selector). Los filtros de servidor se usan cuando el resultado exige paginación; nunca se ordena ni se totaliza sólo la página visible. Las columnas calculadas (Estatus SAT, Fuente, Bloqueos, Hallazgos, Aviso, Lado) tienen una sola definición en servidor para pantalla, filtro, orden, totales y exportación.
- **Lo que se ve se puede filtrar.** El filtro de una columna reconoce el mismo texto visible: importes con coma o sin coma (`1,160` y `1160`), fechas y horas en la zona horaria local declarada (por omisión `America/Mexico_City`; el navegador envía su huso), atraso en horas o minutos con el mismo formato visible y textos como «Cambio después del ajuste».
- **Números alineados a la derecha, en MXN con dos decimales y sin perder el signo.** Las fechas van en `dd/mm/aaaa` y las horas locales en `dd/mm/aaaa HH:MM`. Los importes no se convierten si están en otra moneda: se muestra la moneda y su conteo aparte.
- **Teclado y lector de pantalla.** La tabla es una cuadrícula (`role="grid"`), con foco visible, flechas para moverse, Inicio/Fin para ir al extremo, Enter para abrir la fila, Escape para cerrar el detalle y devolver el foco a la celda, y Ctrl/Cmd+C para copiar la celda. La celda activa se anuncia en la barra de estado. Los totales se anuncian con `aria-live="polite"` cuando cambian por un filtro, no en cada refresco automático. En Monitoreo, el refresco cada 8 segundos conserva filtros, posición de scroll, foco y orden.
- **El color nunca va solo.** Cada estado lleva palabra, chip y símbolo; los cinco tonos semánticos son:

| Tono | Significado | Ejemplos | Acompañamiento obligatorio |
|---|---|---|---|
| Verde (`ok`) | Resuelto o correcto | Confirmado, Listo, Terminada, Conciliado al centavo | ✓ + texto |
| Petróleo (`info`) | Informativo o en curso | Consistente, En proceso, Borrador, Propuesta | • + texto |
| Ámbar (`alerta`) | Requiere atención | Con alerta, Atrasada, Pendiente de clasificar, En revisión, Sin verificar | ! + texto |
| Rojo (`peligro`) | Bloqueo o contradicción | Contradicho, Error, Excepción, Bloqueo abierto | × + texto |
| Gris (`neutro`) | Fuera de juego o sin datos | Sin auditar, Sin consultar, Descartado, No aplica, Inactivo | – + texto |

- **Contraste y foco visibles.** Ningún texto depende del color; los chips usan fondo claro, borde y texto oscuro con contraste AA. La celda seleccionada tiene contorno petróleo y la fila activa un fondo marfil; el foco de teclado siempre se ve.

## 2. Navegación: barra lateral izquierda

La navegación de escritorio **se queda en la barra lateral izquierda**, con los mismos grupos; no se agrega una barra superior de secciones ni menús escondidos. Se conserva el menú colapsable a iconos y la tarjeta de cuenta al pie. **Cambio declarado en móvil:** la barra lateral se abre como cajón con el botón de menú (antes era una tira horizontal); conserva las mismas secciones y el contenido no se desplaza horizontalmente. Las migas de pan siguen indicando `Producto / Mesa de trabajo / sección`.

| Grupo lateral | Auditoría CFDI | Contabilidad CFDI |
|---|---|---|
| **Paneles** | Monitoreo por etapa · Control manual · Análisis | — |
| **Día a día** | Facturas (Detalle) · Excepciones · Flujo en vivo · Cargar archivo · Fuente de verdad | Cargar archivo |
| **Cierre mensual** | Libro de IVA · Banco | Resultados · Libro de IVA · Banco |
| **SAT** | SAT / PAC | SAT / PAC |
| **Conexiones** | Puente · Correo entrante · Webhooks | Puente |

«Excepciones» y «Fuente de verdad» siguen como secciones aparte en esta versión; se revisará después si sobran.

## 3. Pantalla Monitoreo (Monitoreo por etapa)

Dos hojas dentro de la misma sección, con pestañas "Etapas" y "CFDI". La primera es el tablero de control; la segunda es la lista plana para buscar un CFDI atrasado o con error.

### 3.1 Hoja "Etapas"

| Columna | Contenido | Orden |
|---|---|---|
| Etapa | Nombre de la etapa (Recepción, Lectura, G1 a G6, Dictamen) | Orden del flujo |
| En espera | CFDI cuyo último evento aún no llega a la etapa | Numérico |
| En proceso | CFDI cuyo último evento está en la etapa (salvo Dictamen) | Numérico |
| Terminadas | CFDI que ya pasaron la etapa (o están en Dictamen) | Numérico |
| Con alerta | CFDI con último evento en la etapa en estado alerta/bloqueo/excepción | Numérico |
| Con error | CFDI con último evento en la etapa en estado error | Numérico |
| Promedio | Tiempo promedio de la etapa (`min` o `h`) | Numérico |
| Más atrasada | Horas de la factura más atrasada y su emisor; vacío si no hay pendientes | Numérico por horas |
| Abrir CFDI | Enlace "Ver CFDI" que cambia a la hoja CFDI con el filtro **Pasó por la etapa** de esa etapa | No ordena |

- **Conteos:** cada CFDI cuenta en una sola posición por etapa: en espera, en proceso o terminada (según el índice de su última etapa), y los conteos de una etapa no se suman con los de otra porque el mismo CFDI pasa por varias. El resumen del servidor no devuelve «en espera»: **pendientes = CFDI sin dictamen** (`resumen.en_proceso`), **terminadas = CFDI en Dictamen** (`resumen.terminadas`). Si un CFDI cumple varios estados de etapa, «con error» prevalece sobre «con alerta» en la etiqueta de la fila; ambos conteos del servidor se muestran como vienen.
- **Filtros:** búsqueda por etapa; sólo etapas con pendientes; sólo con error; filtros por columna; limpiar filtros.
- **Totales fijos:** CFDI monitoreadas, pendientes (sin dictamen), terminadas, con alerta, con error, trabajos en cola y trabajos procesando, tomados del `resumen` del servidor. El pie es fijo; no se suman columnas de etapas distintas.
- **Colores:** alertas activas en ámbar con su texto; error en rojo; sin datos recientes en gris/ámbar con los avisos "Sin datos recientes" y "Worker sin latido"; nunca se pinta "todo bien" sin datos frescos. Las tarjetas de etapa se conservan como resumen y también abren la hoja CFDI con el filtro Pasó por la etapa.
- **Atraso:** se calcula con la última marca de tiempo contra el umbral configurado (`umbral_etapa_minutos`). Un CFDI terminado en Dictamen deja el atraso vacío (no crece para siempre); «Atrasada» sólo aplica a CFDI no terminados que superan el umbral.

### 3.2 Hoja "CFDI en etapa"

| Columna | Contenido | Orden |
|---|---|---|
| Fecha | Fecha de emisión del CFDI | Fecha |
| Emisor | Nombre del emisor | Texto |
| RFC emisor | RFC del emisor | Texto |
| UUID | UUID del CFDI (acortado; completo al copiar o abrir) | Texto |
| Total | Importe total del CFDI (sin convertir moneda) | Numérico |
| Moneda | MXN, USD u otra | Texto |
| Estatus SAT | Vigente, Cancelada, No encontrada o Sin consultar, con fecha de consulta si existe | Texto/estado |
| Etapa actual | Etapa en la que está hoy el CFDI | Orden del flujo |
| Estado en etapa | Estado de la etapa consultada: En espera / En proceso / Terminada / Con alerta / Error; al ver una etapa pasada, el estado que tuvo en esa etapa | Texto/estado |
| Último evento | Fecha y hora local del último evento (de la etapa consultada si se filtró Pasó por la etapa) | Fecha local |
| Atraso | Horas transcurridas desde el último evento; vacío en terminadas; usa el umbral configurado | Numérico |
| Abrir | Abre el recorrido completo del CFDI | No ordena |

- **Estatus SAT:** se toma de la última consulta en `sat_estatus_cfdi`: `vigente` → Vigente, `cancelado` → Cancelada, `no_encontrado` → No encontrada; sin consulta → Sin consultar. El `facturas.estatus_sat='vigente'` por omisión no se presenta como verificado. Se muestra la fecha de consulta.
- **Filtros:** búsqueda por UUID, emisor o RFC; **Pasó por la etapa** (CFDI cuyo último evento llegó a esa etapa o más adelante; lista los que pasaron por ella con su estado en esa etapa, como antes y coherente con el conteo de la hoja Etapas); **Etapa actual** (filtro distinto, por nombre claro); estado en etapa; mes/año; moneda; estatus SAT; sólo atrasadas; filtro por cualquier columna; limpiar filtros. El filtro de error/alerta usa el mismo estado visible en la columna «Estado en etapa».
- **Totales fijos:** número de CFDI filtrados; conteos con alerta, con error y atrasadas; y bloques rotulados por lado (emitidas/recibidas/sin lado) y categoría (Ingresos I, Notas de crédito E, Otros comprobantes, Canceladas, No encontradas), con importes en MXN dentro de cada bloque y facturas en otra moneda contadas aparte. No hay una cifra MXN única que mezcle notas o canceladas. Las alertas y errores se cuentan por separado.
- **Colores:** los cinco tonos de la tabla común, siempre con su palabra. La fila con error no se pinta entera de rojo; el chip y el borde izquierdo lo indican sin perder legibilidad.
- **Datos:** `GET /api/v1/paneles/monitoreo` para Etapas y recorrido; `GET /api/v1/paneles/monitoreo/cfdi` paginada con filtros de servidor, orden con lista blanca, `paso_por_etapa`/`etapa_paso`, `huso`, y totales por lado/categoría; `/etapas/{etapa}/facturas` se conserva para compatibilidad. La hoja plana y la de Etapas usan la misma definición de conteo y estatus.

## 4. Pantalla Resultados (Contabilidad CFDI)

Dos hojas: "Estado de resultados" y "Detalle por factura y concepto". La exportación actual de pólizas y balanza sigue disponible; la hoja no la reemplaza. Arriba se conserva el **selector de mes y año**; junto a él se muestra si el mes es **Borrador**, **Cerrado en la versión N** o **Estado completo/Incompleta, no contabilizar**, y los avisos de cierre. Las facturas excluidas del periodo se listan en una franja/aviso separado con su motivo (`excluidas` del estado de resultados) y no se mezclan con los importes clasificados. Las cuentas de balance del catálogo H7 no aparecen en estas hojas.

### 4.1 Hoja "Estado de resultados"

| Columna | Contenido | Orden |
|---|---|---|
| Sección | Ingresos, Costos o Gastos | Orden de sección |
| Código | Código de la cuenta | Texto |
| Cuenta o concepto | Nombre de la cuenta | Texto |
| Importe | Importe de la cuenta en el periodo | Numérico |
| Conceptos | Número de conceptos incluidos | Numérico |
| Facturas | Número de facturas distintas de la cuenta | Numérico |
| Atributos | Deducible, contexto y presupuesto mensual cuando aplique | Texto |

- **Filtros:** sección; texto de cuenta o código; deducible; contexto; presupuesto; atributos; filtros por columna; limpiar filtros. Se puede filtrar y ordenar por cualquier columna.
- **Totales fijos (dos bloques con nombres distintos):**
  1. **Del mes completo (no cambia con filtros):** Total ingresos, Total costos, Total gastos, Utilidad bruta, Resultado (con sus signos), pendientes de clasificar y aviso de cuadre contra facturas. Sale del encabezado actual del estado de resultados y cuadra al centavo.
  2. **Subtotales de lo filtrado:** subtotal de Ingresos visibles, subtotal de Costos visibles, subtotal de Gastos visibles y **Resultado de lo filtrado (ingresos − costos − gastos)**. Si sólo se filtró Gastos, el resultado de lo filtrado se rotula como parcial y nunca se presenta como utilidad del mes. Las facturas se cuentan **únicas** (UUID distinto), no se suma el número de facturas por cuenta porque una factura puede tener conceptos en dos cuentas; se muestra además el conteo único del mes.
- **Colores:** el resultado negativo de una fila de utilidad/resultado lleva signo menos, rojo y la palabra «pérdida»; la palabra «pérdida» se reserva para filas de utilidad/resultado, no para cualquier importe negativo de una nota de crédito. Las cuentas y notas conservan su signo; pendientes en ámbar con su conteo. El color no sustituye el signo ni la palabra.

### 4.2 Hoja "Detalle por factura y concepto"

| Columna | Contenido | Orden |
|---|---|---|
| Sección | Ingresos, Costos, Gastos o Pendiente | Orden de sección |
| Cuenta | Código y nombre de la cuenta | Texto |
| Fecha | Fecha del CFDI | Fecha |
| Tipo CFDI | I (ingreso), E (egreso/nota), etc. | Texto |
| Ámbito | Emitida o recibida | Texto |
| Factura (UUID) | UUID del CFDI | Texto |
| Contraparte | Nombre y RFC de la contraparte | Texto |
| Descripción | Descripción del concepto | Texto |
| Clave SAT | Clave prod/serv | Texto |
| Renglón | Renglón del concepto | Texto |
| Importe | Importe con signo (notas en negativo) | Numérico |
| Origen | Regla, Manual o Pendiente | Texto |
| Regla o justificación | Patrón de la regla o justificación manual / motivo pendiente | Texto |

Se conservan «Sección» y «Ámbito», que ya existen en la pantalla actual.

- **Filtros:** por cualquier columna (sección, cuenta, fecha, tipo, ámbito, UUID, contraparte, descripción, clave SAT, renglón, importe, origen, regla/justificación); texto libre; chips activos y "Quitar filtros".
- **Totales fijos:** subtotales separados por sección (Ingresos, Costos, Gastos) y **Resultado de lo filtrado (ingresos − costos − gastos)**, más el total del mes completo con nombre distinto; número de renglones clasificados, facturas únicas visibles y conteo Manual/Regla. Los pendientes se muestran en franja aparte y **no** entran a la suma de clasificados. Nunca se muestra como total la suma de ingresos + costos + gastos.
- **Colores:** la nota de crédito (tipo E o importe negativo) lleva signo menos y chip "Nota" con texto; la clasificación manual lleva chip "Manual" en petróleo y la automática "Regla" en neutro; pendientes en ámbar; nunca sólo color. La palabra «pérdida» no se usa en el detalle de notas.
- **Exportación:** se puede copiar en TSV y descargar en Excel (H4-F4) con los filtros aplicados y los mismos subtotales por sección; los importes salen como celdas numéricas.

## 5. Detalle del auditor (Facturas y expediente)

La sección **Facturas** es la tabla principal del auditor. Al hacer clic en una fila (o pulsar Enter) se abre el expediente con la explicación en palabras de contador, sin salir de la sección.

### 5.1 Hoja "Facturas" (tabla principal, H4-F2)

| Columna | Contenido | Orden |
|---|---|---|
| Fecha | Fecha de emisión | Fecha |
| Tipo | Tipo de comprobante (I, E, P, N, T) | Texto |
| Emisor / Proveedor | Nombre del emisor | Texto |
| RFC emisor | RFC del emisor | Texto |
| UUID | UUID del CFDI (acortado; completo al copiar o abrir) | Texto |
| Lado | Emitida o Recibida por la empresa (según RFC emisor/receptor contra el RFC de la empresa) | Texto |
| Total | Total del CFDI (sin convertir moneda) | Numérico |
| Moneda | MXN, USD u otra | Texto |
| Estatus SAT | Vigente, Cancelada, No encontrada o Sin consultar, con fecha de consulta si existe | Texto/estado |
| Estado | Estado efectivo: Listo, Excepción, Sin auditoría | Texto/estado |
| Fuente | Automático, Manual, Revisión o Sin auditoría | Texto |
| Bloqueos | Número de bloqueos abiertos | Numérico |
| Hallazgos | Número de hallazgos | Numérico |
| Segunda revisión | Sí / No / Pendiente, con su motivo cuando falte | Texto/estado |
| Aviso | "Regresó a revisión" o "Cambio después del ajuste" cuando aplique | Texto |

- **Estatus SAT:** se toma de la última consulta en `sat_estatus_cfdi`: Vigente, Cancelada o No encontrada; sin consulta es **Sin consultar**. Nunca se usa el valor por omisión `vigente` de la tabla como si hubiera sido consultado. Cada texto distinto sirve como filtro y coincide con el expediente.
- **Filtros:** chips Todas, Listas, Con excepción, Sin auditar; búsqueda por emisor, RFC, UUID o receptor; mes/año; tipo; moneda; lado (emitidas/recibidas); estatus SAT; fuente; segunda revisión (sí/no/pendiente); sólo con bloqueos; sólo con hallazgos; y filtro por cualquier columna (incluidos Total, RFC, Hallazgos y Aviso). Se puede ordenar por cualquier columna con lista blanca en servidor. «Sin consultar» no se mezcla con Vigente. Las facturas excluidas de la segunda revisión se muestran con su motivo en un aviso aparte.
- **Totales fijos:** número de facturas y conteo por estado (Listas, Excepción, Sin auditar), bloqueos abiertos, hallazgos y **bloques rotulados por lado y categoría**:
  - Emitidas por la empresa: Ingresos (I), Notas de crédito (E), Otros comprobantes, Canceladas, No encontradas.
  - Recibidas por la empresa: las mismas categorías.
  - Cada categoría muestra su importe sumado **sólo en MXN**, número de facturas MXN y facturas en otra moneda (contadas aparte, sin convertirlas ni sumarlas).
  - **Regla de canceladas/no encontradas:** las canceladas (última consulta SAT `cancelado`) y no encontradas (`no_encontrado`) van en su propia categoría y no se suman como Ingresos ni Notas. Los importes se suman sobre el filtro completo, no sobre la página visible. No hay una cifra neta única; si se quiere un neto, Ángel decide qué resta y qué excluye (pregunta 2 de la sección 8).
  - Ejemplo de aceptación: 1,000 de ingreso, 200 de nota de crédito, 500 de cancelada y 100 USD dan tres cifras rotuladas (Ingresos 1,000 MXN; Notas 200 MXN; Canceladas 500 MXN) y la USD contada aparte; ninguna cifra dice 1,700. Si el filtro abarca sólo Gastos en Resultados, el total del mes no cambia y el resultado filtrado se rotula como parcial.
- **Colores:** Listo en verde con texto "Listo"; Excepción en rojo con texto "Excepción" (antes ámbar; cambio declarado); Sin auditoría en gris; Manual en petróleo; Revisión y «Cambio después del ajuste» en ámbar con mayúscula y texto, sin depender del color. La fila conserva fondo neutro y sólo el chip/borde indica el estado.
- **Ajustes de API para H4-F2:** `GET /api/v1/facturas` agrega filtros por periodo, tipo, moneda, lado, fuente, estatus SAT, segunda revisión, bloqueos, hallazgos y filtros `col_*` de todas las columnas; orden con lista blanca; paginación; y `totales` con bloques por lado/categoría, además de los conteos de estado, fuente, bloqueos y hallazgos. Las columnas calculadas salen de la misma función para filtro, orden, totales y H4-F4. Los errores de consulta vacían la tabla o marcan los totales como no vigentes; una ráfaga de teclado espera unos 300 ms antes de consultar.
- **Primera columna congelada:** al hacer scroll horizontal se quedan fijos el número de fila y la Fecha (primera columna de datos); en Monitoreo y Resultados se congela igual su primera columna de identificación.

### 5.2 Hoja "Expediente" (por qué quedó así, H4-F3)

Al abrir una factura se muestra primero el bloque **«Por qué quedó así»**, en palabras sencillas y con plantillas deterministas (sin IA que invente cifras), armado **en este orden con lo que decide el estado efectivo**:

1. **Regreso a revisión o cambio posterior al ajuste:** si existe, se nombra el aviso, la fecha, los bloqueos que lo motivaron y quién puede reabrir; explica por qué el estado efectivo es Excepción.
2. **Ajuste manual vigente:** quién lo hizo, cuándo y con qué motivo, valor anterior → valor nuevo; recuerda que el resultado automático y el XML original se conservan.
3. **Bloqueos abiertos de las puertas G1–G6:** se listan **todos** los que deciden la Excepción, cada uno con puerta, código, mensaje, esperado, encontrado, causante y acción. No se elige sólo el primero.
4. Si el estado es **Listo** sin ajuste manual, se dice que las puertas automáticas pasaron y que el resultado es automático. Si es **Sin auditoría**, se dice que no hay auditoría todavía. Si falta información para explicar una causa, se dice qué falta; no se inventa.

Ejemplos de aceptación:
- Factura sin orden de compra y sin hechos contradichos: la frase dice que falta la orden de compra (aunque «Comprobaciones» no tenga contradicciones).
- Factura con IVA mal recalculado y sin orden de compra: la frase nombra las dos causas porque ambas son bloqueos abiertos.
- Factura Lista por ajuste manual: dice quién la ajustó, cuándo y por qué.
- Factura Lista con un hecho contradicho en Fuente de verdad: dice que está Lista y, en «Comprobaciones», advierte la contradicción como comprobación pendiente; no la presenta como causa del estado.

Debajo, el segundo bloque **«Comprobaciones (Fuente de verdad)»** muestra la hoja de hechos contrastados (no decide por sí solo Listo/Excepción):

| Columna | Contenido | Orden |
|---|---|---|
| Hecho | Etiqueta del hecho contrastado (sello, IVA, total, SAT, pago, banco, contabilidad, etc.) | Texto |
| Estado | Confirmado, Consistente, Contradicho, No verificable o Descartado | Estado |
| Afirma el sistema | Valor que afirma el sistema, en palabras sencillas | Texto |
| Dice la fuente | Valor de la fuente de mayor autoridad | Texto |
| Explicación | Por qué coinciden o difieren, en palabras de contador | Texto |
| Fuente | Autoridad que decide | Texto |
| Causante | Quién debe corregir, si hay contradicción | Texto |
| Acción | Ver evidencia, descartar como falso positivo o reabrir, según rol y estado | No ordena |

- **Filtros:** chips Todos, Contradichos, No verificables, Confirmados, Consistentes, Descartados; búsqueda por hecho o texto; filtros por columna; limpiar filtros.
- **Totales fijos:** número de hechos y conteo por veredicto; contradicciones con su conteo en rojo y símbolo; descartados con su motivo visible al abrir.
- **Colores:** cada veredicto usa su tono con texto y símbolo (verde confirmado, petróleo consistente, rojo contradicho, ámbar no verificable, gris descartado). El descarte muestra motivo, autor y fecha; la evidencia se abre en un panel contiguo.
- **El porqué en palabras de contador (A-1):** el primer bloque usa `regreso_revision`, `ajuste_manual`, `bloqueos_abiertos` (hallazgos de puertas) y el estado efectivo; el segundo usa `motivo`, `valor_afirmado`, `valor_verdad`, `autoridad_nombre` y `causante` de Fuente de verdad. En el cuadre de IVA la autoridad es el **recálculo**, no el XML original.
- **Se conserva el expediente técnico actual:** puertas con botones "En revisión" y "Resolver", ajuste manual, conceptos, impuestos, retenciones y trazabilidad siguen debajo del resumen; no se quita nada.
- **Teclado y móvil:** Tab entra a la cuadrícula con la primera celda activa; flechas recorren; Enter abre el expediente; Escape cierra y devuelve el foco a la celda; Inicio/Fin van a los extremos; Ctrl/Cmd+C copia la celda. En pantallas de hasta 720 px, la hoja de Facturas conserva **Fecha, Emisor, Total, Estado, Bloqueos y Aviso** (los bloqueos y el aviso no se esconden); las demás columnas pasan a un panel desplegable por fila y la tabla tiene scroll horizontal interno sin desbordar la página. En Monitoreo se conservan Fecha, Emisor, Total, Etapa actual, Estado en etapa y Atraso; en Resultados, Sección, Cuenta, Importe y Origen. La hoja del Expediente conserva Hecho, Estado y Explicación; fuente, causante y acción se despliegan por fila. Objetivos táctiles de al menos 44 px.

## 6. Comportamiento de hoja de cálculo (H4-F2, H4-F3 y H4-F4)

1. **Encabezado fijo** al bajar y **fila de totales fija** al pie; primera columna de datos (y número de fila) congelada en horizontal si hay scroll.
2. **Filtro y orden por cualquier columna** desde el encabezado; indicador de orden (↑/↓) y `aria-sort`; filtro activo visible; botón "Quitar filtros".
3. **Búsqueda global** y chips de filtros; contador "mostrando X de Y" siempre visible; filtros de servidor con una sola definición para pantalla, totales y exportación; espera ~300 ms al teclear en filtros de texto.
4. **Selección con teclado y lector de pantalla:** foco inicial en la primera celda al entrar con Tab, flechas, Inicio/Fin, Enter, Escape y Ctrl/Cmd+C; celda activa anunciada en barra de estado; foco visible; Escape al cerrar el detalle devuelve el foco a la celda. En Monitoreo, el refresco de 8 s no pierde filtro, orden, scroll ni foco y no repite el anuncio de totales si no cambiaron.
5. **Clic/Enter en fila** abre el detalle o el expediente explicado; nunca obliga a copiar datos a otra pantalla.
6. **Móvil:** columnas importantes primero y siempre visibles; secundarias desplegables por fila; objetivos táctiles de al menos 44 px; sin desbordamiento horizontal de la página; la barra lateral es cajón con botón de menú.
7. **Errores y frescura:** si una consulta falla se vacían filas/totales o se marcan como no vigentes; no se presentan cifras del filtro anterior bajo el filtro nuevo. Al cambiar de filtro se evita mostrar resultados viejos como si fueran nuevos.
8. **Exportar a Excel (H4-F4):** descarga un archivo `.xlsx` real (no un CSV renombrado) con las filas que cumplen los filtros aplicados y en el orden actual; encabezados legibles, primera fila fija, importes como números con dos decimales y moneda, fechas como fecha y totales rotulados como valores que coinciden al centavo con la pantalla. El nombre del archivo incluye la hoja y el periodo; no incluye RFC, nombres ni UUID (para no dejarlos en rutas o registros). La exportación usa el mismo cálculo del servidor que la pantalla para que no haya diferencias por paginación. **Permisos:** pueden descargar administrador, fiscalista y auditor (sólo lectura); cada descarga registra en bitácora usuario, hoja, periodo, filtros aplicados (sin RFC/nombres) y número de filas. **Límite:** hasta 50,000 filas por descarga; si el filtro supera el límite se avisa y no se genera un archivo truncado. **Seguridad de celdas:** los textos de terceros que empiecen con `=`, `+`, `-` o `@` se escriben como texto en la celda (nunca como fórmula); los importes numéricos negativos se guardan como número, no como texto.

## 7. Orden de trabajo y pruebas

| Fase | Entregable | Prueba de aceptación |
|---|---|---|
| H4-F1 | Este documento corregido | `dev_auditor` revisa A-1/M-1 y observaciones; Ángel ve la propuesta (con capturas sintéticas enviadas aparte) y aprueba antes de cerrar H4-F1 |
| H4-F2 | Hoja reutilizable + Facturas/Monitoreo/Resultados con encabezado y totales fijos, filtros y orden por columna, estatus SAT de última consulta, totales rotulados por lado/categoría y colores con texto | E2E de Electron: encabezado, primera columna y totales siguen visibles al hacer scroll; filtros y orden cambian filas y totales; el estatus SAT de cuatro casos coincide con el expediente; 1,000 + nota 200 + cancelada 500 no da 1,700; «Ver CFDI» de cada etapa coincide con su conteo; el pie de Resultados con ingresos 1,500 y gastos 1,400 nunca dice 2,900; filtros por valores visibles; error no deja datos viejos; una ráfaga de teclado no consulta por tecla; 1280 y 430 px sin desbordar |
| H4-F3 | Explicación por fila con causas del estado y comprobaciones, navegación completa con teclado y columnas adaptadas a móvil | E2E: clic y Enter abren «Por qué quedó así» con regreso/ajuste/bloqueos (incluidos los cuatro ejemplos A-1 y sin contradicciones de Fuente de verdad como causa); flechas/Tab/Escape/Enter funcionan y devuelven foco; móvil conserva columnas importantes (Facturas con Bloqueos y Aviso) y permite abrir detalle |
| H4-F4 | Exportación `.xlsx` de lo visible | Prueba de archivo: abrir en lector XLSX, verificar filas filtradas, orden, celdas numéricas y totales al centavo contra pantalla; sin RFC/nombre/UUID en el nombre del archivo; textos con `=`, `+`, `-`, `@` salen como texto; registro de descarga y límite de filas |
| H4-F5 | Prueba de comprensión con David | Depende de H4-F3, H4-F4 y H6-F1; no se puede cerrar mientras no se le dé acceso a David |

Las pruebas se harán con datos sintéticos y base desechable; no se usan CFDI, RFC ni nombres reales. H4-F2 a H4-F4 no tocan migraciones ni producción.

## 8. Decisiones que se piden a Ángel

1. **¿Se aprueba esta propuesta corregida** de columnas, filtros, totales, colores y navegación, después de ver las capturas sintéticas?
2. **Al pie de Facturas, ¿qué dinero se quiere ver sumado?** Recomendación: lo emitido y lo recibido por separado; dentro de cada lado, Ingresos (I), Notas de crédito (E), Canceladas y No encontradas en bloques distintos; otra moneda aparte. ¿Se quiere además un neto? Si sí, hay que decidir qué resta y qué excluye (p. ej. si las notas restan y si las canceladas se excluyen). Si no se pide neto, no se muestra una cifra neta única.
3. **Si se filtra, ¿se ve el total del mes, el de lo filtrado o ambos?** Recomendación: ambos con nombres distintos («Del mes completo (no cambia con filtros)» y «Subtotales de lo filtrado»); en Resultados el resultado filtrado se rotula como parcial si faltan secciones.
4. **¿Se agrega la columna, filtro y conteo de Segunda revisión en Facturas?** Recomendación: sí, porque el mes no cierra sin ella; las excluidas se muestran con su motivo en un aviso aparte.
5. **¿Se muestran más columnas disponibles** (cliente/receptor, subtotal, IVA, método de pago, cuenta) y se dejan disponibles para activar, mostrando pocas al inicio?
6. **¿«Excepción» en rojo o en amarillo, como hoy?** Recomendación: rojo si algo bloquea; amarillo si sólo es un aviso. En esta propuesta Excepción va en rojo.
7. **¿El menú se queda a la izquierda con los mismos grupos y en celular se abre con botón como cajón?** Recomendación: sí; se declara el cambio de tira horizontal a cajón en móvil.
8. **¿«Excepciones» y «Fuente de verdad» siguen como secciones aparte?** Recomendación: sí por ahora; revisar después si sobran; el expediente de Facturas conserva sus puertas, botones, ajustes, conceptos, impuestos, retenciones y trazabilidad.
9. **¿Quién puede descargar a Excel?** Recomendación: administrador, fiscalista y auditor, con registro en bitácora de cada descarga (sin RFC/nombres) y límite de 50,000 filas.
10. **¿En celular se ven pocas columnas y el resto al tocar la fila?** Recomendación: sí, con **Bloqueos y Aviso siempre visibles en Facturas**; en Monitoreo y Resultados se conservan las columnas principales indicadas en 5.2.
11. **¿El estatus SAT debe mostrar la fecha de consulta y distinguir «No encontrada» de «Cancelada» y de «Sin consultar»?** Recomendación: sí, con la última consulta de `sat_estatus_cfdi` y etiqueta visible que sirve de filtro.
12. **¿Se acepta el formato de importes en MXN con dos decimales y fechas `dd/mm/aaaa` y horas locales `dd/mm/aaaa HH:MM`?** Recomendación: sí; el huso del navegador se envía a la consulta para que filtro y pantalla coincidan.

La pregunta 2 es sólo sobre lo que muestra la pantalla; no cambia IVA, impuestos ni criterios del fiscalista.
