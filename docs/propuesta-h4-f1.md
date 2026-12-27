# H4-F1 — Propuesta de pantallas tipo hoja de cálculo (versión 4, aprobada con definiciones de Ángel)

**Fecha:** 26-dic-2026. **Versión 4:** registra la aprobación de las pantallas H4-F1 v3 por Ángel el 26-dic-2026 con seis definiciones y los ajustes pedidos para aplicar desde ahora en Facturas. La **v3** venía de corregir la versión 2 auditada en `36fdf40` (dictamen APTA CON OBSERVACIONES `c-my4gz5a6-3064`): atiende las observaciones bajas **O-1 a O-5**, conserva corregidos **A-1** y **M-1**, y fue aprobada tras las correcciones F-1/F-2 de `f4751fd`. El documento no cambia el producto por sí solo; describe columnas, filtros, totales, colores, navegación, integración de secciones y comportamiento de **Monitoreo**, **Resultados**, **Detalle del auditor** y **Facturas** antes de programar las fases siguientes. La aprobación de las pantallas no autoriza merge ni deploy.

La base visual es la hoja que ya usa la app (`HojaCalculo.tsx`: cuadrícula con letras de columna, números de fila, búsqueda, selección con teclado y copia TSV). H4 la convierte en la forma principal de leer las tres pantallas, reutilizando el componente en vez de duplicar tablas.

## 0. Respuesta al dictamen de la versión 2

- **O-1 atendida:** «Con alerta» y «Con error» al pie de Monitoreo cuentan los CFDI cuyo **último evento, en cualquier etapa**, está en alerta o error; no sólo los que ya llegaron a Dictamen. Una factura detenida con error en G3 aparece en la fila de G3 y también en el pie; la prueba de aceptación usa una factura con error en G3 y sin dictamen y comprueba que el pie no queda en cero sin aclaración.
- **O-2 atendida:** se agrega como quinto ejemplo de «Por qué quedó así» la factura Lista automática que el SAT reporta cancelada después, sin ajuste manual ni nueva auditoría. La frase dice «el SAT ya no la reporta vigente» con la fecha de la última consulta; no atribuye la Excepción a las puertas ni a un ajuste.
- **O-3 atendida:** «Sin lado identificado» se agrega a Facturas y a sus bloques de totales, y la hoja CFDI de Monitoreo muestra la columna **Lado** y su filtro. La suma de facturas de todos los bloques (Emitidas, Recibidas y Sin lado) es igual al número de facturas filtradas; ninguna queda fuera sin aviso.
- **O-4 atendida:** se definen los cuatro estados de **Segunda revisión**: Sí, No, Pendiente y Excluida (con motivo). Sus conteos se muestran en los totales, suman todas las facturas filtradas y las faltantes del periodo coinciden con las que impiden cerrar el mes.
- **O-5 atendida:** la frase sobre filtrar sólo Gastos en Resultados sale del ejemplo de Facturas y queda únicamente en la sección 4.
- **Se conservan A-1 y M-1 corregidos:** «Por qué quedó así» se arma en orden con lo que decide el estado efectivo (regreso o cambio posterior, SAT no vigente, ajuste manual vigente y todos los bloqueos abiertos de G1–G6); los hechos de Fuente de verdad pasan a «Comprobaciones» y no explican solos Listo/Excepción. En totales no hay cifra neta única: se muestran bloques rotulados por lado y categoría, otra moneda contada aparte y, en Resultados, «Del mes completo» separado de «Subtotales de lo filtrado».

## 1. Principios comunes

- **Una fila es un hecho o un documento.** Nunca se esconde el total ni el estado; las columnas técnicas (UUID, RFC) pueden acortarse visualmente pero se ven completas al abrir o al copiar la celda.
- **Encabezado fijo y totales fijos.** El encabezado se queda al hacer scroll vertical; la fila de totales se queda abajo; en celular los totales quedan al final de la tabla y se leen completos sin recorrer de lado; en escritorio la primera columna de datos y la columna del número de fila se congelan al hacer scroll horizontal (no sólo el número); en pantallas de hasta 720 px solo queda fija la columna del número de fila. Si el filtro falla o cambia, no se dejan filas ni totales del filtro anterior como si fueran vigentes: se vacían o se marcan expresamente como no vigentes.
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
| **Día a día** | Facturas (Detalle, Excepciones y Fuente de verdad integradas) · Flujo en vivo · Cargar archivo | Cargar archivo |
| **Cierre mensual** | Libro de IVA · Banco | Resultados · Libro de IVA · Banco |
| **SAT** | SAT / PAC | SAT / PAC |
| **Conexiones** | Puente · Correo entrante · Webhooks | Puente |

**Decisión de Ángel (punto 5):** «Excepciones» y «Fuente de verdad» **no se mantienen como secciones aparte**; se integran en **Facturas** desde ahora. La barra lateral ya no las muestra y la sección Facturas conserva todas sus funciones:
- **Excepciones** vive como panel embebido y plegable dentro de Facturas: filtros por estado (abiertas, en revisión, resueltas, aceptadas, todas) y causante, tarjetas con esperado, encontrado, causante, acción y nota, botones «En revisión» y «Resolver» para administrador o fiscalista, y «Abrir factura» que abre el expediente. La hoja conserva además su chip «Con excepción».
- **Fuente de verdad** vive en dos lugares dentro de Facturas: el resumen del mismo periodo elegido en la hoja (con «Verificar periodo», conteos que filtran la hoja al pulsarlos y jerarquía de fuentes) y las **Comprobaciones (Fuente de verdad)** dentro del expediente de cada factura abierto desde la hoja (verificar factura, evidencia, descartar como falso positivo y reabrir según rol). La hoja tiene la columna **Fuente de verdad** (Verificado, Parcial, Con contradicciones, No verificable o Sin verificar), filtrable y ordenable en servidor; al pulsar un conteo del resumen se aplica ese veredicto al mismo filtro de la hoja y, si el conteo es cero, la hoja lo dice con texto. No hay una lista duplicada de facturas por veredicto.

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
- **Totales fijos:** CFDI monitoreadas, pendientes (sin dictamen), terminadas, **con alerta** y **con error** del último evento en cualquier etapa (aunque no hayan llegado a Dictamen), trabajos en cola y trabajos procesando, tomados del `resumen` del servidor. El pie es fijo; no se suman columnas de etapas distintas.
- **Colores:** el panel de alertas activas usa fondo rojo suave y borde rojo suave; cada renglón lleva su texto y una franja izquierda roja si la gravedad es alta o ámbar si es media; el error va en rojo; sin datos recientes en recuadro rojo con su aviso ("Sin datos recientes" y "Worker sin latido"); nunca se pinta "todo bien" sin datos frescos. Las tarjetas de etapa se conservan como resumen y también abren la hoja CFDI con el filtro Pasó por la etapa.
- **Atraso:** se calcula con la última marca de tiempo contra el umbral configurado (`umbral_etapa_minutos`). Un CFDI terminado en Dictamen deja el atraso vacío (no crece para siempre); «Atrasada» sólo aplica a CFDI no terminados que superan el umbral.

### 3.2 Hoja "CFDI en etapa"

| Columna | Contenido | Orden |
|---|---|---|
| Fecha | Fecha de emisión del CFDI | Fecha |
| Emisor | Nombre del emisor | Texto |
| RFC emisor | RFC del emisor | Texto |
| Lado | Emitida o Recibida por la empresa, o Sin lado identificado si ningún RFC coincide con el de la empresa | Texto |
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
- **Filtros:** búsqueda por UUID, emisor o RFC; **Pasó por la etapa** (CFDI cuyo último evento llegó a esa etapa o más adelante; lista los que pasaron por ella con su estado en esa etapa, como antes y coherente con el conteo de la hoja Etapas); **Etapa actual** (filtro distinto, por nombre claro); estado en etapa; lado (Emitida, Recibida o Sin lado identificado); mes/año; moneda; estatus SAT; sólo atrasadas; filtro por cualquier columna; limpiar filtros. El filtro de error/alerta usa el mismo estado visible en la columna «Estado en etapa».
- **Totales fijos:** número de CFDI filtrados; conteos con alerta, con error y atrasadas; y bloques rotulados por lado (emitidas, recibidas y **sin lado identificado**) y categoría (Ingresos I, Notas de crédito E, Otros comprobantes, Canceladas, No encontradas), con importes en MXN dentro de cada bloque y facturas en otra moneda contadas aparte. La suma de facturas de todos los bloques por lado es igual al número de CFDI filtrados. No hay una cifra MXN única que mezcle notas o canceladas. Las alertas y errores se cuentan por separado.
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
| Cliente | Nombre del receptor del CFDI y su RFC | Texto |
| RFC emisor | RFC del emisor | Texto |
| Lado | Emitida o Recibida por la empresa, o Sin lado identificado si ningún RFC coincide con el de la empresa | Texto |
| UUID | UUID del CFDI (acortado; completo al copiar o abrir) | Texto |
| Subtotal | Subtotal del CFDI (sin convertir moneda) | Numérico |
| IVA trasladado | IVA trasladado del CFDI (sin convertir moneda; no incluye IVA retenido) | Numérico |
| Total | Total del CFDI (sin convertir moneda) | Numérico |
| Moneda | MXN, USD u otra | Texto |
| Método de pago | PUE o PPD del CFDI | Texto |
| Cuenta (auditoría) | Cuenta de la auditoría asignada a la factura; «Sin asignar» si no hay. No es la cuenta por concepto de Contabilidad | Texto |
| Estatus SAT | Vigente, Cancelada, No encontrada o Sin consultar, con fecha de consulta si existe | Texto/estado |
| Estado | Estado efectivo: Listo, Excepción, Sin auditoría | Texto/estado |
| Fuente | Automático, Manual, Revisión o Sin auditoría | Texto |
| Bloqueos | Número de bloqueos abiertos | Numérico |
| Hallazgos | Número de hallazgos | Numérico |
| Segunda revisión | Sí, No, Pendiente o Excluida, con su motivo cuando corresponda | Texto/estado |
| Aviso | "Regresó a revisión" o "Cambio después del ajuste" cuando aplique | Texto |

**Decisión de Ángel (punto 4):** Cliente, Subtotal, IVA, Método de pago y Cuenta son **visibles desde el inicio en Facturas**, no ocultos ni opcionales. La hoja los muestra como columnas desde la primera carga, y también se pueden filtrar y ordenar como cualquier otra columna: Cliente por nombre o RFC del receptor; Subtotal e IVA aceptan coma o sin coma (`20,000` y `20000`); Método de pago reconoce PUE y PPD; Cuenta reconoce el código visible y «Sin asignar».

- **Estatus SAT:** se toma de la última consulta en `sat_estatus_cfdi`: Vigente, Cancelada o No encontrada; sin consulta es **Sin consultar**. Nunca se usa el valor por omisión `vigente` de la tabla como si hubiera sido consultado. Cada texto distinto sirve como filtro y coincide con el expediente.
- **Segunda revisión (estados y conteo):**
  - **Sí:** tiene segunda revisión completa y vigente: auditoría del sistema y confirmación de persona autorizada distinta de quien dio el primer Listo, coherentes con la versión actual de la factura.
  - **No:** la factura no es candidata a segunda revisión porque su resultado efectivo no es Listo (Excepción o Sin auditoría); no se puede confirmar mientras siga así y, si es del periodo, cuenta como faltante para cerrar el mes.
  - **Pendiente:** está Lista y requiere segunda revisión, pero falta la auditoría del sistema o la confirmación de la persona; cuenta como faltante para cerrar el mes.
  - **Excluida:** no se le exige segunda revisión por cancelación confirmada por la última consulta SAT o por ser traslado (comprobante T) con XML; se muestra el motivo (Cancelada o Traslado) y no cuenta como faltante. **Salvo que haya regresado a revisión:** entonces es **No** y cuenta como faltante hasta resolverse. Así, una cancelada confirmada sin regreso es Excluida; la misma con un regreso vigente es No.
  - Los cuatro conteos (Sí, No, Pendiente, Excluida) suman el total de facturas filtradas. Las facturas requeridas del periodo en **No** o **Pendiente** coinciden con las faltantes que impiden cerrar el mes.
- **Filtros:** chips Todas, Listas, Con excepción, Sin auditar; búsqueda por emisor, cliente, RFC o UUID; mes/año; tipo; moneda; lado (emitida, recibida o sin lado identificado); estatus SAT; fuente; segunda revisión (sí, no, pendiente o excluida); sólo con bloqueos; sólo con hallazgos; y filtro por cualquier columna (incluidos Cliente, Subtotal, IVA, Método de pago, Cuenta, Total, RFC, Hallazgos y Aviso). Se puede ordenar por cualquier columna con lista blanca en servidor. «Sin consultar» no se mezcla con Vigente. Las facturas excluidas de la segunda revisión se muestran con su motivo en un aviso aparte.
- **Totales fijos (decisión de Ángel, punto 1):** número de facturas; conteo por estado (Listas, Excepción, Sin auditar); conteo de segunda revisión (Sí, No, Pendiente, Excluida); bloqueos abiertos; hallazgos y **bloques rotulados por lado y categoría**, con cifras **separadas** para emitidas, recibidas y sin lado identificado y, dentro de cada lado, Ingresos (I), Notas de crédito (E), Otros comprobantes, Canceladas y No encontradas. No hay una cifra neta única:
  - Emitidas por la empresa: Ingresos (I), Notas de crédito (E), Otros comprobantes, Canceladas, No encontradas.
  - Recibidas por la empresa: las mismas categorías.
  - Sin lado identificado: las mismas categorías; ninguna factura queda fuera de los bloques por no tener lado.
  - Cada categoría muestra su importe sumado **sólo en MXN**, número de facturas MXN y facturas en otra moneda (contadas aparte, sin convertirlas ni sumarlas). La suma de facturas de todos los bloques por lado (Emitidas, Recibidas y Sin lado identificado) es igual al número de facturas filtradas.
  - **Regla de canceladas/no encontradas:** las canceladas (última consulta SAT `cancelado`) y no encontradas (`no_encontrado`) van en su propia categoría y no se suman como Ingresos ni Notas. Los importes se suman sobre el filtro completo, no sobre la página visible. No hay una cifra neta única; si se quiere un neto, Ángel decide qué resta y qué excluye (pregunta 1 de la sección 8).
  - Ejemplo de aceptación: 1,000 de ingreso, 200 de nota de crédito, 500 de cancelada y 100 USD dan tres cifras rotuladas (Ingresos 1,000 MXN; Notas 200 MXN; Canceladas 500 MXN) y la USD contada aparte; ninguna cifra dice 1,700.
- **Colores (decisión de Ángel, punto 2):** rojo cuando algo impide dar por buena una factura; amarillo solo si es un aviso. Listo en verde con texto "Listo"; Excepción en rojo con texto "Excepción" (antes ámbar; cambio declarado); Sin auditoría en gris; Manual en petróleo. Cuando una factura **regresó a revisión**, Estado (Excepción), Fuente («Revisión») y Aviso («Regresó a revisión») van en **rojo** con su texto y símbolo, porque impiden darla por buena; el expediente usa el mismo rojo. «Cambio después del ajuste» va en **rojo** si hay bloqueo nuevo (o el Estado efectivo es Excepción) aunque el regreso no haya quedado registrado, en lista y expediente; en **ámbar** solo cuando es aviso sin bloqueo nuevo. La fila conserva fondo neutro y sólo el chip/borde indica el estado; el color nunca va solo.
- **Ajustes de API para H4-F2:** `GET /api/v1/facturas` agrega filtros por periodo, tipo, moneda, lado, fuente, verdad de Fuente de verdad (`verdad` o `col_verdad`), estatus SAT, segunda revisión, bloqueos, hallazgos y filtros `col_*` de todas las columnas, incluidos Cliente, Subtotal, IVA, Método de pago, Cuenta y Fuente de verdad; orden con lista blanca; paginación; y `totales` con bloques por lado/categoría, además de los conteos de estado, fuente, lado, segunda revisión, bloqueos y hallazgos. Expone `nombre_receptor`, `subtotal`, `iva_trasladado`, `metodo_pago`, `cuenta`, `verdad_veredicto` y `verdad_calculado_en` en cada factura; el veredicto de Fuente de verdad se lee del expediente persistido, sin recalcular al listar. Las columnas calculadas salen de la misma función para filtro, orden, totales y H4-F4. Los errores de consulta vacían la tabla o marcan los totales como no vigentes; una ráfaga de teclado espera unos 300 ms antes de consultar.
- **Primera columna congelada:** al hacer scroll horizontal se quedan fijos el número de fila y la Fecha (primera columna de datos) en escritorio; en Monitoreo y Resultados se congela igual su primera columna de identificación. En pantallas de hasta 720 px no se congela la primera columna de datos: solo la del número de fila; las columnas importantes quedan visibles y las secundarias pasan al panel desplegable por fila.

### 5.2 Hoja "Expediente" (por qué quedó así, H4-F3)

Al abrir una factura se muestra primero el bloque **«Por qué quedó así»**, en palabras sencillas y con plantillas deterministas (sin IA que invente cifras), armado **en este orden con lo que decide el estado efectivo**. El servidor lo devuelve como `explicacion_estado` en `GET /api/v1/facturas/{uuid}?huso=...` (módulo `engine/explicacion_estado.py`), con `estado`, lista ordenada de motivos (`tipo`, `titulo`, `texto` y detalles) y texto plano; el expediente lo pinta tal cual y no lo recalcula en el navegador.

1. **Regreso a revisión, cambio posterior o SAT no vigente:** si existe un regreso, se nombra el aviso, la fecha, los bloqueos que lo motivaron y quién puede reabrir; explica por qué el estado efectivo es Excepción. Si estaba Lista automática y la última consulta SAT la reporta cancelada o no encontrada, la frase dice «el SAT ya no la reporta vigente» con la fecha de la consulta; no atribuye la Excepción a las puertas ni a un ajuste manual.
2. **Ajuste manual vigente:** quién lo hizo, cuándo y con qué motivo, valor anterior → valor nuevo; recuerda que el resultado automático y el XML original se conservan.
3. **Bloqueos abiertos de las puertas G1–G6:** se listan **todos** los que deciden la Excepción, cada uno con puerta, código, mensaje, esperado, encontrado, causante y acción. No se elige sólo el primero.
4. Si el estado es **Listo** sin ajuste manual, se dice que las puertas automáticas pasaron y que el resultado es automático. Si es **Sin auditoría**, se dice que no hay auditoría todavía. Si falta información para explicar una causa, se dice qué falta; no se inventa.

Ejemplos de aceptación:
- Factura sin orden de compra y sin hechos contradichos: la frase dice que falta la orden de compra (aunque «Comprobaciones» no tenga contradicciones).
- Factura con IVA mal recalculado y sin orden de compra: la frase nombra las dos causas porque ambas son bloqueos abiertos.
- Factura Lista por ajuste manual: dice quién la ajustó, cuándo y por qué.
- Factura Lista con un hecho contradicho en Fuente de verdad: dice que está Lista y, en «Comprobaciones», advierte la contradicción como comprobación pendiente; no la presenta como causa del estado.
- Factura Lista automática que el SAT reporta cancelada después, sin ajuste manual ni nueva auditoría: la frase dice «el SAT ya no la reporta vigente» con la fecha de la consulta; no atribuye la Excepción a las puertas ni a un ajuste.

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
- **El porqué en palabras de contador (A-1):** el primer bloque usa `regreso_revision`, `ajuste_manual`, `bloqueos_abiertos` (hallazgos de puertas), el estado efectivo y la última consulta SAT cuando el estado cambió a Excepción por «SAT ya no vigente»; el segundo usa `motivo`, `valor_afirmado`, `valor_verdad`, `autoridad_nombre` y `causante` de Fuente de verdad. En el cuadre de IVA la autoridad es el **recálculo**, no el XML original.
- **Dónde vive:** las **Comprobaciones (Fuente de verdad)** se muestran dentro del expediente que se abre desde la hoja de Facturas; no son una sección aparte del menú. El resumen de Fuente de verdad usa **el mismo Mes y Año elegidos en los filtros de la hoja** (un solo periodo en pantalla), muestra los conteos por veredicto y «Verificar periodo» para administrador, fiscalista o auditor, y la jerarquía de fuentes. Cada conteo es un botón que filtra la hoja por ese veredicto; el texto aclara que el conteo es del **mes completo** y que al pulsarlo se suma a los demás filtros activos de la hoja, así que lo visible puede ser menos. Con 0, la hoja muestra el texto de que no hay facturas con ese resultado. Con Mes en «Todos» no hay conteos del periodo: el panel pide elegir Mes y Año; el filtro de la columna Fuente de verdad sí funciona. Si al abrir una factura su resultado de Fuente de verdad cambia y sale de la lista filtrada, se muestra un aviso breve en el expediente y en la parte superior, y la lista y los conteos se actualizan. La conexión de la aplicación apaga JIT de PostgreSQL (`SET jit = off`) para que la lista y Análisis de 6,000 facturas se mantengan por debajo de 1 s.
- **Se conserva el expediente técnico actual:** puertas con botones "En revisión" y "Resolver", ajuste manual, conceptos, impuestos, retenciones y trazabilidad siguen debajo del resumen; no se quita nada.
- **Teclado y móvil:** Tab entra a la cuadrícula con la primera celda activa; flechas recorren; Enter abre el expediente; Escape cierra y devuelve el foco a la celda; Inicio/Fin van a los extremos; Ctrl/Cmd+C copia la celda. En pantallas de hasta 720 px, la hoja de Facturas conserva **Fecha, Emisor, Total, Estado, Bloqueos y Aviso** (los bloqueos y el aviso no se esconden); las demás columnas pasan a un panel desplegable por fila y la tabla tiene scroll horizontal interno sin desbordar la página. En Monitoreo se conservan Fecha, Emisor, Total, Etapa actual, Estado en etapa y Atraso; en Resultados, Sección, Cuenta, Importe y Origen. La hoja del Expediente conserva Hecho, Estado y Explicación; fuente, causante y acción se despliegan por fila. Objetivos táctiles de al menos 44 px.

### 5.3 Excepciones integradas en Facturas (H4-F2 ajustes aprobados)

Decisión de Ángel (punto 5): Excepciones **no** se mantiene como sección aparte; se integra en Facturas.

- **Ubicación:** panel plegable «Excepciones» dentro de la sección Facturas, junto al resumen de Fuente de verdad y antes de la hoja. El botón «Excepciones por atender» muestra **siempre el total de abiertas del servidor** (`GET /api/v1/excepciones?estado=abierto&limite=1`, campo `total`), sin depender del filtro que esté viendo el panel; si la consulta falla muestra «no se pudo consultar» en lugar de un cero engañoso. El número y la falla también se anuncian a lectores de pantalla en una región `aria-live="polite"`. La lista conserva el límite de 200 y avisa cuando hay más resultados que acota con filtros. La barra lateral ya no tiene el elemento «Excepciones».
- **Filtros:** chips Abiertas, En revisión, Resueltas, Aceptadas y Todas; selector de causante (Proveedor, Interno, Fiscalista, Sistema). Conserva las mismas consultas a `GET /api/v1/excepciones` y el aislamiento por empresa.
- **Tarjetas:** gravedad (BLOQUEO en rojo, ALERTA en ámbar) y estado con palabra, código, puerta, mensaje, factura (emisor, UUID corto, fecha e importe), esperado, encontrado, causante, acción y nota. «Abrir factura» abre el expediente de esa factura dentro de Facturas.
- **Acciones:** administrador y fiscalista pueden escribir una nota y marcar «En revisión» o «Resolver» (`PATCH /api/v1/excepciones/{id}` con bitácora); los roles de solo lectura no ven esos botones. Una excepción resuelta o aceptada no bloquea la factura, pero el estado efectivo lo sigue decidiendo la auditoría.
- **Relación con la hoja:** el chip «Con excepción» de la hoja lista las facturas cuyo estado efectivo es Excepción; el panel lista los hallazgos (bloqueos y alertas) que necesitan atención. Una factura puede tener varios hallazgos y por eso el panel es por hallazgo, no por fila.

## 6. Comportamiento de hoja de cálculo (H4-F2, H4-F3 y H4-F4)

1. **Encabezado fijo** al bajar y **fila de totales fija** al pie; primera columna de datos (y número de fila) congelada en horizontal si hay scroll.
2. **Filtro y orden por cualquier columna** desde el encabezado; indicador de orden (↑/↓) y `aria-sort`; filtro activo visible; botón "Quitar filtros".
3. **Búsqueda global** y chips de filtros; contador "mostrando X de Y" siempre visible; filtros de servidor con una sola definición para pantalla, totales y exportación; espera ~300 ms al teclear en filtros de texto.
4. **Selección con teclado y lector de pantalla:** foco inicial en la primera celda al entrar con Tab, flechas, Inicio/Fin, Enter, Escape y Ctrl/Cmd+C; celda activa anunciada en barra de estado; foco visible; Escape al cerrar el detalle devuelve el foco a la celda. En Monitoreo, el refresco de 8 s no pierde filtro, orden, scroll ni foco y no repite el anuncio de totales si no cambiaron.
5. **Clic/Enter en fila** abre el detalle o el expediente explicado; nunca obliga a copiar datos a otra pantalla.
6. **Móvil:** columnas importantes primero y siempre visibles; secundarias desplegables por fila; objetivos táctiles de al menos 44 px; sin desbordamiento horizontal de la página; la barra lateral es cajón con botón de menú. Hasta 720 px: Facturas conserva Fecha, Emisor, Total, Estado, Bloqueos y Aviso; Monitoreo CFDI conserva Fecha, Emisor, Total, Etapa actual, Estado en etapa y Atraso; Resultados conserva (Cuentas) Sección, Cuenta o concepto e Importe, y (Detalle) Sección, Cuenta, Importe y Origen. El resto de columnas se muestra en «Más datos de la fila» (objetivos táctiles de 44 px). El expediente ocupa el ancho visible sin scroll horizontal y apila tarjetas y valores; Comprobaciones conserva hecho, estado y explicación.
7. **Errores y frescura:** si una consulta falla se vacían filas/totales o se marcan como no vigentes; no se presentan cifras del filtro anterior bajo el filtro nuevo. Al cambiar de filtro se evita mostrar resultados viejos como si fueran nuevos.
8. **Exportar a Excel (H4-F4, decisión de Ángel punto 3):** descarga un archivo `.xlsx` real (no un CSV renombrado) con las filas que cumplen los filtros aplicados y en el orden actual; encabezados legibles, primera fila fija, importes como números con dos decimales y moneda, fechas como fecha y totales rotulados como valores que coinciden al centavo con la pantalla. El nombre del archivo incluye la hoja y el periodo; no incluye RFC, nombres ni UUID (para no dejarlos en rutas o registros). La exportación usa el mismo cálculo del servidor que la pantalla para que no haya diferencias por paginación. **Permisos confirmados por Ángel:** pueden descargar administrador, fiscalista y auditor (sólo lectura); cada descarga registra en bitácora usuario, hoja, periodo, filtros aplicados (sin RFC/nombres) y número de filas. **Límite:** hasta 50,000 filas por descarga; si el filtro supera el límite se avisa y no se genera un archivo truncado. **Seguridad de celdas:** los textos de terceros que empiecen con `=`, `+`, `-` o `@` se escriben como texto en la celda (nunca como fórmula); los importes numéricos negativos se guardan como número, no como texto. El archivo lleva nombres y RFC visibles en las celdas, como pidió Ángel; la restricción de no ponerlos en el nombre del archivo y en la bitácora se mantiene.
9. **Copiar hoja, CSV de pólizas y CSV de Banco siguen la misma regla de Excel:** «Copiar hoja» de las hojas de cálculo expone cliente, importes y cuenta; no puede quedar abierta a todos ni sin registro. En H4-F4 se restringe a administrador, fiscalista y auditor (sólo lectura), se registra en bitácora cada copia con usuario, hoja, periodo y número de filas, y se mantiene el botón deshabilitado si el rol no puede. Toda copia del navegador que toque una hoja (Ctrl+A/C con el foco fuera, menú Copiar, arrastre o celda) pasa por el mismo permiso y registro; sin permiso se cancela con aviso y el texto de la hoja no se puede seleccionar (los campos de filtro conservan su selección). El CSV de pólizas de Contabilidad sigue el mismo criterio de permisos y registro. **Decisión de Ángel del 26-dic (D-1):** «Descargar CSV» de Banco en Contabilidad también lleva esa regla (administrador, fiscalista y auditor; capturista bloqueado en pantalla y 403 en API; una entrada de bitácora por descarga; si falla el registro no se entrega archivo; sin RFC, nombres, UUID ni cuenta en nombre de archivo y bitácora). «Copiar plantilla» de Conciliación manual queda expresamente **sin** esa restricción. Esto debe quedar cerrado antes de publicar estas pantallas.

## 7. Orden de trabajo y pruebas

Ninguna fase se marca como terminada desde desarrollo: el cierre lo registra Aqua. Las entregas van por fase a auditoría con capturas de computadora y celular, sin push, PR, merge ni deploy mientras no haya orden expresa de Ángel.

| Fase | Entregable | Prueba de aceptación |
|---|---|---|
| H4-F1 | Este documento (v4 con definiciones aprobadas) y capturas sintéticas | Aprobada por Ángel el 26-dic-2026 con las seis definiciones de la sección 8; `dev_auditor` auditó la versión 3 y sus ajustes F-1/F-2 con dictamen APTA. Sin merge ni deploy. |
| H4-F2 | Hoja reutilizable + Facturas/Monitoreo/Resultados con encabezado y totales fijos, filtros y orden por columna, estatus SAT de última consulta, Lado y segunda revisión visibles, totales rotulados por lado/categoría y colores con texto. **Ajustes aprobados 26-dic:** Cliente, Subtotal, IVA, Método de pago y Cuenta visibles desde el inicio en Facturas; Excepciones y Fuente de verdad integradas en Facturas, sin secciones aparte en el menú; Fuente de verdad como columna y filtro, con los conteos del periodo filtrando la hoja; «Regresó a revisión» en rojo en Estado, Fuente y Aviso. | E2E de Electron: encabezado, primera columna y totales siguen visibles al hacer scroll; filtros y orden cambian filas y totales; el estatus SAT de cuatro casos coincide con el expediente; 1,000 + nota 200 + cancelada 500 no da 1,700; «Ver CFDI» de cada etapa coincide con su conteo; el pie de Monitoreo muestra una factura con error en G3 aunque no esté en Dictamen; el pie de Resultados con ingresos 1,500 y gastos 1,400 nunca dice 2,900; los conteos de Lado y segunda revisión suman las facturas filtradas; filtros por valores visibles; error no deja datos viejos; una ráfaga de teclado no consulta por tecla; 1280 y 430 px sin desbordar. **Ajustes:** columnas nuevas visibles, filtrables y ordenables; panel de Excepciones embebido con filtros y acciones y contador de abiertas del servidor; resumen de Fuente de verdad con el mismo periodo de la hoja, conteos que filtran y Comprobaciones dentro del expediente de Facturas; columna Fuente de verdad; no hay botones Excepciones ni Fuente de verdad en la barra lateral; capturas de computadora y celular, incluida `regreso-lista.png`. |
| H4-F3 | Explicación por fila con causas del estado y comprobaciones, navegación completa con teclado, mismo color de Excepción en lista y expediente (rojo si impide darla por buena, ámbar solo aviso), columnas adaptadas a móvil y cajón de navegación | E2E: clic y Enter abren «Por qué quedó así» con regreso/ajuste/bloqueos/SAT ya no vigente (incluidos los cinco ejemplos A-1 y sin contradicciones de Fuente de verdad como causa); flechas/Tab/Escape/Enter funcionan y devuelven foco; la misma factura muestra Excepción con el mismo color en lista y expediente; móvil conserva columnas importantes (Facturas con Bloqueos y Aviso) y permite abrir detalle; capturas de computadora y celular. **Entrega:** `explicacion_estado.py`, `ExplicacionEstado.tsx`, foco/Escape en el expediente, `HojaCalculo` con Tab a la primera celda, columnas adaptadas en Facturas/Monitoreo/Resultados, cajón de menú en celular y expediente sin desborde; pruebas `pruebas_h4_f3.py`, `h4-f3.spec.ts` y ampliación móvil de `contabilidad.spec.ts`. |
| H4-F4 | Exportación `.xlsx` de lo visible (decisión 3), «Copiar hoja», CSV de pólizas y CSV de Banco (decisión D-1) | Prueba de archivo: abrir en lector XLSX, verificar filas filtradas, orden, celdas numéricas, nombres y RFC en celdas y totales al centavo contra pantalla; sin RFC/nombre/UUID en el nombre del archivo ni en la bitácora; textos con `=`, `+`, `-`, `@` salen como texto en Excel, CSV de pólizas/balanza, «Copiar hoja» y CSV de Banco; registro de descarga/copia para administrador, fiscalista y auditor; capturista bloqueado también al copiar con teclado/menú/arrastre y al descargar CSV de Banco; límite de 50,000 filas; capturas de computadora y celular. |
| H4-F5 | Prueba de comprensión con David | Depende de H4-F3, H4-F4 y H6-F1; no se puede cerrar mientras no se le dé acceso a David y sin autorización de Ángel. |

Las pruebas se harán con datos sintéticos y base desechable; no se usan CFDI, RFC ni nombres reales. H4-F2 a H4-F4 no tocan migraciones ni producción.

## 8. Decisiones de Ángel sobre H4-F1 v3 (26-dic-2026)

Recibidas por el canal desde `openbot-vm` (tarea `c-my4saj8g-ae5a`, origen `c-my4s96y3-44d8`):

1. **Totales al pie de Facturas:** cifras separadas: emitidas, recibidas, notas de crédito y canceladas. Sin una cifra neta única.
2. **Colores:** rojo cuando algo impide dar por buena una factura; amarillo si solo es aviso.
3. **Descarga a Excel:** con nombres y RFC, para administrador, fiscalista y auditor, con registro de cada descarga.
4. **Datos visibles desde el inicio en Facturas:** Cliente, Subtotal, IVA, Método de pago y Cuenta.
5. **Excepciones y Fuente de verdad:** no se mantienen aparte; se integran en Facturas desde ahora.
6. **Pantallas H4-F1 v3 aprobadas con estas definiciones.** No autoriza merge ni deploy: todo sigue en rama. Se entrega por fase para auditoría con capturas de computadora y celular; solo Aqua marca fases como terminadas. La hoja de preguntas de H1-F2 sigue congelada y no se envía a David.

**Estado de la aplicación de las definiciones:**
- **Punto 1 (cifras separadas):** ya se cumple en Facturas; se confirma con las pruebas de totales por lado y categoría. No hay una cifra neta única.
- **Punto 2 (rojo/amarillo):** se cumple en lista y expediente: Excepción, «Regresó a revisión» y «Cambio después del ajuste» con bloqueo nuevo van en rojo; «Cambio después del ajuste» sin bloqueo nuevo queda en ámbar como aviso. Mismo criterio en lista y expediente.
- **Punto 3 (Excel):** queda definido así para H4-F4 (descarga `.xlsx`, roles administrador/fiscalista/auditor, registro de cada descarga, misma regla para «Copiar hoja» y CSV de pólizas). Construido en H4-F4 y entregado para auditoría; ver sección 9.
- **Punto 4 (columnas visibles):** aplicado en el ajuste de H4-F2: Cliente, Subtotal, IVA, Método de pago y Cuenta se muestran desde el inicio, con filtro y orden.
- **Punto 5 (integración):** aplicado en el ajuste de H4-F2: la barra lateral ya no tiene Excepciones ni Fuente de verdad; ambas viven dentro de Facturas (panel de excepciones con contador de abiertas del servidor y resumen del mismo periodo de la hoja; comprobaciones dentro del expediente de cada factura). La hoja tiene columna y filtro de Fuente de verdad y cada conteo del resumen filtra la hoja, mostrando texto cuando el resultado es 0.

**Para tener presente:** la explicación «Por qué quedó así», el menú y las columnas adaptadas para celular y la descarga a Excel todavía no estaban hechos al aprobar las pantallas v3; se aprueba la idea escrita. «Ingresos (I)» dentro de «Recibidas» es el tipo de comprobante: son facturas que otros le hicieron a la empresa, no dinero que entró. Una factura marcada como cancelada sólo en la copia local (por ejemplo desde Excel), sin consulta al SAT, aparece «Sin consultar» en Estatus SAT, queda en Excepción y su importe suma en Ingresos; manda la última consulta al SAT y coincide con lo que muestra el expediente. La columna Lado, la columna Segunda revisión y sus filtros forman parte de H4-F2 (ver secciones 5.1 y 7).

## 9. Notas de entrega H4-F4 (26-dic-2026)

La entrega H4-F4 implementa la decisión 3 sin modificar las definiciones aprobadas y sin marcar fases como terminadas (solo Aqua las cierra):

- **Generador .xlsx real (`engine/xlsx_export.py`):** OOXML con cadenas compartidas, encabezado legible en negritas con primera fila congelada, autofiltro sobre encabezado y datos, fechas como fecha (serial con formato `dd/mm/yyyy` o `dd/mm/yyyy hh:mm`), importes y conteos como celdas numéricas con formato (`#,##0.00` y `#,##0`), totales rotulados después de una fila en blanco. Los textos se guardan siempre como cadena compartida, incluso si empiezan con `=`, `+`, `-` o `@`; nunca se escribe una fórmula. Los importes negativos son números negativos, no texto.
- **Endpoints y pantallas:** `GET /api/v1/facturas/exportacion` (mismos filtros, orden y totales que `GET /api/v1/facturas`, sin paginar), `GET /api/v1/paneles/monitoreo/cfdi/exportacion`, `GET /api/v1/paneles/monitoreo/etapas/exportacion`, `GET /api/v1/contabilidad/resultados/exportacion?hoja=cuentas|detalle` (filtros, búsqueda y orden locales aplicados en servidor) y `formato=xlsx` en `GET /api/v1/contabilidad/exportacion` para pólizas y balanza. Cada hoja muestra el botón «Descargar Excel»; el nombre es `<hoja>_<periodo>.xlsx` (periodo `todos` si no hay periodo seleccionado), sin RFC, nombres ni UUID.
- **Permisos y bitácora:** solo administrador, fiscalista y auditor pueden exportar o copiar hojas (`engine/exportacion.py`); el capturista recibe 403 y ve los botones deshabilitados. Cada descarga registra `exportacion_excel` con usuario, hoja, periodo, filtros aplicados sin RFC/nombres/UUID y número de filas. Cada «Copiar hoja» llama primero a `POST /api/v1/exportaciones/copia-hoja` y solo copia si quedó registrado (`hoja_copiada` con usuario, hoja, periodo, filas y columnas). Las descargas CSV de pólizas/balanza registran `exportacion_csv` y también bloquean al capturista; el JSON de lectura de pólizas se conserva para la pantalla de solo lectura.
- **Límite:** `MAX_FILAS_EXPORTACION = 50_000`; si el filtro supera el límite responde 409 con aviso y no genera archivo truncado. La prueba reduce el límite en memoria para verificar el rechazo sin cargar 50,001 filas.
- **CORS:** se exponen `Content-Disposition`, `X-Exportacion-Filas`, `X-Exportacion-Hoja` y `X-Exportacion-Periodo` para que la app de escritorio conserve el nombre del archivo y lo muestre al usuario.
- **Pruebas:** `engine/pruebas_h4_f4.py` (Auditoría), ampliación de `engine/pruebas_contabilidad.py` (Contabilidad), `escritorio/e2e/h4-f4.spec.ts` y comprobaciones de capturista en `contabilidad.spec.ts`. El lector de pruebas `engine/xlsx_lector_prueba.py` abre el ZIP/XML y verifica tipo de celda, ausencia de fórmulas, formatos, filas, orden y totales al centavo.

## 10. Correcciones H4-F4 y decisión D-1 (26-dic-2026)

Tras el dictamen `c-my50xaeh-7d34` (NO APTA por F4-1 y F4-2) y la decisión de Ángel D-1 (canal `c-my51c4gc-c102`, adenda `c-my51dwl8-41b1`), la corrección de H4-F4 cubre:

- **F4-1 · copia con permiso y registro en toda la hoja:** `HojaCalculo` atiende el evento `copy` a nivel de documento cuando la selección toca la hoja. Sin permiso (`capturista`) cancela la copia, avisa en la barra de estado y aplica `user-select: none` al texto de la hoja (los campos de texto conservan la selección y su copia). Con permiso (administrador, fiscalista o auditor) registra primero en `POST /api/v1/exportaciones/copia-hoja` y solo después escribe el portapapeles; si el registro falla, el portapapeles no cambia. Cubre Ctrl+A/C con el foco fuera, en listas desplegables, casillas o botones, menú Copiar, arrastre desde fuera, celda con Ctrl+C y el botón «Copiar hoja»; cada acción deja un registro. Solo los campos donde se escribe texto (`textarea`, `input` de texto o número, `contenteditable`) quedan exentos de registrar la copia de la hoja; arrastrar una selección que toque la hoja se cancela (`dragstart`).
- **F4-2 · neutralización de fórmulas en todas las salidas de texto:** los CSV de pólizas y balanza (`engine/resultados.py:filas_a_csv`), «Copiar hoja», la copia de celda/selección y el CSV de Banco anteponen `'` a los textos que empiezan con `=`, `+`, `-`, `@`, tabulador o retorno; los importes negativos (`-150.00`) permanecen numéricos.
- **F4-3 · «Descargar CSV» de Banco en Contabilidad (D-1):** solo administrador, fiscalista y auditor pueden descargarlo; el capturista ve el botón deshabilitado y la API `POST /api/v1/contabilidad/banco/conciliacion/exportacion` responde 403 (401 sin sesión). Cada descarga registra `exportacion_csv` con usuario, hoja `banco_conciliacion`, periodo, filtros de catálogo (`estado`, `moneda`, búsqueda como `<omitido>`) y filas, sin RFC, nombres, UUID ni número de cuenta. El archivo se genera solo si el registro respondió 201; si falla, se muestra el error y no se entrega archivo. El CSV conserva las filas, el orden, los importes y los textos neutralizados de la pantalla, y cada empresa descarga solo sus movimientos. **«Copiar plantilla» de Conciliación manual no se restringe** y se mantiene como estaba.

Las correcciones se entregan sobre la unión local de H4-F3 aprobada (`ead94ef`) y H4-F4 (`58d0093`), sin push, PR, merge a `main`, deploy ni migraciones; H4-F4 y las fases siguen sin marcarse como terminadas (solo Aqua las cierra).
