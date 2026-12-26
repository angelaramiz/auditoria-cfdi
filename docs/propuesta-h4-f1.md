# H4-F1 — Propuesta de pantallas tipo hoja de cálculo

**Fecha:** 26-dic-2026. **Alcance:** H4-F1, diseño previo a programar H4-F2, H4-F3 y H4-F4. Este documento no cambia el producto; recoge qué columnas, filtros, totales y colores tendrán **Monitoreo**, **Resultados** y **Detalle del auditor**, y cómo se conserva la navegación en la barra lateral izquierda. Se somete a revisión de Ángel antes de programar las fases siguientes.

La base visual es la hoja que ya usa la app (`HojaCalculo.tsx`: cuadrícula con letras de columna, números de fila, búsqueda, selección con teclado y copia TSV). H4 la convierte en la forma principal de leer las tres pantallas, reutilizando el componente en vez de duplicar tablas.

## 1. Principios comunes

- **Una fila es un hecho o un documento.** Nunca se esconde el total ni el estado; las columnas técnicas (UUID, RFC) pueden acortarse visualmente pero se ven completas al abrir o al copiar la celda.
- **Encabezado fijo y totales fijos.** El encabezado se queda al hacer scroll vertical; la fila de totales se queda abajo; las columnas de identificación (fecha o cuenta) se congelan al hacer scroll horizontal.
- **Cualquier columna se filtra y se ordena.** Cada encabezado tendrá un botón de filtro/orden con indicador visible; arriba habrá una barra de búsqueda y chips de filtros activos con "Quitar todos". Los filtros de servidor se usan cuando el volumen pase de una página; nunca se ordena sólo la página visible si hay más resultados.
- **Números alineados a la derecha, en MXN con dos decimales y sin perder el signo.** Las fechas van en `dd/mm/aaaa`. Los importes no se convierten si están en otra moneda: se muestra la moneda y su conteo aparte.
- **El color nunca va solo.** Cada estado lleva palabra, chip y símbolo; los cinco tonos semánticos son:

| Tono | Significado | Ejemplos | Acompañamiento obligatorio |
|---|---|---|---|
| Verde (`ok`) | Resuelto o correcto | Confirmado, Listo, Terminada, Conciliado al centavo | ✓ + texto |
| Petróleo (`info`) | Informativo o en curso | Consistente, En proceso, Borrador, Propuesta | • + texto |
| Ámbar (`alerta`) | Requiere atención | Con alerta, Atrasada, Pendiente de clasificar, En revisión, Sin verificar | ! + texto |
| Rojo (`peligro`) | Bloqueo o contradicción | Contradicho, Error, Excepción, Bloqueo abierto | × + texto |
| Gris (`neutro`) | Fuera de juego o sin datos | Sin auditar, Descartado, No aplica, Inactivo | – + texto |

- **Contraste y foco visibles.** Ningún texto depende del color; los chips usan fondo claro, borde y texto oscuro con contraste AA. La celda seleccionada tiene contorno petróleo y la fila activa un fondo marfil; el foco de teclado siempre se ve.
- **Teclado y lector de pantalla.** La tabla es una cuadrícula (`role="grid"`), con flechas para moverse, Inicio/Fin para ir al extremo, Enter para abrir la fila, Escape para cerrar el detalle, Ctrl/Cmd+C para copiar la celda. El resumen de totales se anuncia con `aria-live="polite"`.

## 2. Navegación: barra lateral izquierda

La navegación **se queda en la barra lateral izquierda**, como hoy; no se agrega una barra superior de secciones ni menús escondidos. Se conserva el menú colapsable a iconos y la tarjeta de cuenta al pie.

| Grupo lateral | Auditoría CFDI | Contabilidad CFDI |
|---|---|---|
| **Paneles** | Monitoreo por etapa · Control manual · Análisis | — |
| **Día a día** | Facturas (Detalle) · Excepciones · Flujo en vivo · Cargar archivo · Fuente de verdad | Cargar archivo |
| **Cierre mensual** | Libro de IVA · Banco | Resultados · Libro de IVA · Banco |
| **SAT** | SAT / PAC | SAT / PAC |
| **Conexiones** | Puente · Correo entrante · Webhooks | Puente |

Cada sección mantiene su icono, descripción emergente y contador cuando aplique. En móvil la barra lateral se abre como cajón con el botón de menú, conservando las mismas secciones; el contenido no se desplaza horizontalmente. Las migas de pan siguen indicando `Producto / Mesa de trabajo / sección`.

## 3. Pantalla Monitoreo (Monitoreo por etapa)

Dos hojas dentro de la misma sección, con pestañas "Etapas" y "CFDI". La primera es el tablero de control; la segunda es la lista plana para buscar un CFDI atrasado o con error.

### 3.1 Hoja "Etapas"

| Columna | Contenido | Orden |
|---|---|---|
| Etapa | Nombre de la etapa (Recepción, Lectura, G1 a G6, Dictamen) | Alfabético por orden del flujo |
| En espera | Conteo de CFDI en espera | Numérico |
| En proceso | Conteo en proceso | Numérico |
| Terminadas | Conteo terminado | Numérico |
| Con alerta | Conteo con alerta | Numérico |
| Con error | Conteo con error | Numérico |
| Promedio | Tiempo promedio de la etapa (`mm:ss` o `X min`) | Numérico |
| Más atrasada | Horas de la factura más atrasada y su emisor | Numérico por horas |
| Abrir CFDI | Enlace "Ver N CFDI" que cambia a la hoja CFDI filtrada por esa etapa | No ordena |

- **Filtros:** búsqueda por emisor, RFC o UUID; chips de etapa; sólo etapas con pendientes; sólo con error; limpiar filtros.
- **Totales fijos:** CFDI monitoreadas, pendientes (en espera + en proceso), terminadas, con alerta, con error, trabajos en cola y trabajos procesando. Es el mismo resumen que ya devuelve el servidor.
- **Colores:** alertas activas en ámbar con su texto; error en rojo; sin datos recientes en gris/ámbar con el aviso "Sin datos recientes" y "Worker sin latido"; nunca se pinta "todo bien" sin datos frescos. Las tarjetas de etapa se conservan como resumen, pero la hoja es la lectura principal.

### 3.2 Hoja "CFDI en etapa"

| Columna | Contenido | Orden |
|---|---|---|
| Fecha | Fecha de emisión del CFDI | Fecha |
| Emisor | Nombre del emisor | Texto |
| RFC emisor | RFC del emisor | Texto |
| UUID | UUID del CFDI (acortado; completo al copiar o abrir) | Texto |
| Total | Importe total con moneda | Numérico |
| Moneda | MXN, USD u otra | Texto |
| Etapa actual | Etapa en la que está | Orden del flujo |
| Estado en etapa | En espera / En proceso / Terminada / Alerta / Error | Texto/estado |
| Último evento | Fecha y hora local del último evento | Fecha |
| Atraso | Horas transcurridas desde el último evento | Numérico |
| Abrir | Abre el recorrido completo del CFDI | No ordena |

- **Filtros:** búsqueda por UUID, emisor o RFC; etapa; estado (en espera, en proceso, terminada, alerta, error); mes/año; moneda; sólo atrasadas; limpiar filtros.
- **Totales fijos:** número de CFDI, conteo por estado y suma de Total sólo en MXN, con el número de CFDI en otra moneda aparte y el texto "No suman en MXN". Las alertas y errores se cuentan por separado.
- **Colores:** los cinco tonos de la tabla común, siempre con su palabra. La fila con error no se pinta entera de rojo; el chip y el borde izquierdo lo indican sin perder legibilidad.
- **Datos:** se alimenta de `/api/v1/paneles/monitoreo`, `/api/v1/paneles/monitoreo/etapas/{etapa}/facturas` y el recorrido de factura. Para la hoja plana con todos los CFDI del periodo se agregará una consulta paginada en H4-F2 con los mismos filtros y totales.

## 4. Pantalla Resultados (Contabilidad CFDI)

Dos hojas: "Estado de resultados" y "Detalle por factura y concepto". La exportación actual de pólizas y balanza sigue disponible; la hoja no la reemplaza.

### 4.1 Hoja "Estado de resultados"

| Columna | Contenido | Orden |
|---|---|---|
| Sección | Ingresos, Costos o Gastos | Orden de sección |
| Código | Código de la cuenta | Texto |
| Cuenta | Nombre de la cuenta | Texto |
| Tipo | ingreso, costo o gasto | Texto |
| Deducible | Sí / No | Texto |
| Contexto | Vehículo o vacío | Texto |
| Presupuesto mensual | Importe o "Sin presupuesto" | Numérico |
| Importe | Importe neto de la cuenta en el periodo | Numérico |
| Conceptos | Número de conceptos incluidos | Numérico |
| Facturas | Número de facturas distintas | Numérico |
| Abrir detalle | Lleva a la hoja Detalle filtrada por esa cuenta | No ordena |

- **Filtros:** sección; texto de cuenta o código; deducible (todos, sí, no); contexto (todos, vehículo, ninguno); limpiar filtros. Se puede filtrar y ordenar por cualquiera de las columnas de la tabla.
- **Totales fijos:** Total ingresos, Total costos, Utilidad bruta, Total gastos, Utilidad operativa y Resultado, más el total de pendientes de clasificar y el aviso de cuadre contra facturas (`cuadra` / diferencia). Deben cuadrar al centavo con el encabezado actual del estado de resultados.
- **Colores:** importes negativos en rojo con signo menos y texto "pérdida" cuando aplique; utilidad positiva en verde con signo; pendientes en ámbar con su conteo; cuentas sin movimiento no se listan. El color no sustituye el signo ni la palabra.
- **Nota de alcance:** las cuentas de balance del catálogo H7 no aparecen en esta hoja de resultados; la hoja muestra sólo ingresos, costos y gastos.

### 4.2 Hoja "Detalle por factura y concepto"

| Columna | Contenido | Orden |
|---|---|---|
| Fecha | Fecha del CFDI | Fecha |
| Tipo CFDI | I (ingreso) o E (egreso/nota) | Texto |
| UUID | UUID del CFDI | Texto |
| Contraparte | RFC y nombre de la contraparte | Texto |
| Cuenta | Código y nombre de la cuenta | Texto |
| Clave prod/serv | Clave del concepto | Texto |
| Descripción | Descripción del concepto | Texto |
| Importe | Importe con signo (notas en negativo) | Numérico |
| Origen | Regla o Manual | Texto |
| Regla / justificación | Patrón de la regla o justificación manual | Texto |
| Pregunta | Pregunta de origen si la hubo | Texto |

- **Filtros:** cuenta, sección, origen (regla/manual), tipo CFDI, texto libre; chips activos y "Quitar todos".
- **Totales fijos:** número de filas, suma de Importe (debe igualar la base clasificada del estado), conteo por origen y pendientes fuera de la hoja. Los pendientes se muestran en una franja aparte para no confundirlos con importes clasificados.
- **Colores:** la fila de nota de crédito (tipo E o importe negativo) lleva signo menos y chip "Nota"; la clasificación manual lleva chip "Manual" en petróleo y la automática "Regla" en gris/neutro; nunca sólo color.
- **Exportación:** la hoja se puede copiar en TSV y descargar en Excel (H4-F4) con los filtros aplicados; los importes salen como celdas numéricas.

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
| Total | Total del CFDI con su moneda | Numérico |
| Moneda | MXN, USD u otra | Texto |
| Estatus SAT | Vigente, cancelado, sin consultar | Texto |
| Estado | Estado efectivo: Listo, Excepción, Sin auditoría | Texto/estado |
| Fuente | Automático, Manual o Revisión | Texto |
| Bloqueos | Número de bloqueos abiertos | Numérico |
| Hallazgos | Número de hallazgos | Numérico |
| Aviso | "Regresó a revisión" o "Cambio después del ajuste" cuando aplique | Texto |

- **Filtros:** chips Todas, Listas, Con excepción, Sin auditar; búsqueda por emisor, RFC o UUID; mes/año; tipo; moneda; fuente; sólo con bloqueos; sólo con hallazgos; limpiar filtros. Se puede filtrar y ordenar por cualquier columna.
- **Totales fijos:** facturas mostradas y total del filtro; suma de Total en MXN (las de otra moneda se cuentan aparte, sin convertirlas); número de listas, con excepción y sin auditar; suma de bloqueos y hallazgos. Si hay filtro de texto o estado, los totales corresponden al filtro completo, no sólo a la página visible.
- **Colores:** Listo en verde con texto "Listo"; Excepción en rojo con texto "Excepción"; Sin auditoría en gris; "manual" en petróleo; "revisión" y "cambio tras ajuste" en ámbar con su texto y explicación emergente. La fila conserva fondo neutro y sólo el chip/borde indica el estado.
- **Ajustes de API necesarios para H4-F2:** `GET /api/v1/facturas` agrega orden/dirección con lista blanca de columnas, filtros de periodo/moneda/tipo/fuente/con bloqueos y un objeto `totales` calculado en servidor; mantiene `limite`, `offset` y `total`. El mismo criterio alimenta la exportación H4-F4.

### 5.2 Hoja "Expediente" (por qué quedó así, H4-F3)

Al abrir una factura se muestra un resumen en una frase, generado con plantillas deterministas a partir de los datos del expediente (sin IA improvisando cifras), por ejemplo: "Quedó en Excepción porque el IVA recalculado 160.00 no coincide con el declarado 150.00; la fuente de mayor autoridad es el XML original." Debajo, la hoja de hechos:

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

- **Filtros:** chips Todos, Contradichos, No verificables, Confirmados, Consistentes, Descartados; búsqueda por hecho o texto; limpiar filtros.
- **Totales fijos:** número de hechos y conteo por cada veredicto; si hay contradicciones, el total en rojo con texto "N contradicción(es) abierta(s)"; si hay descartados, su conteo y motivo visible al abrir.
- **Colores:** cada veredicto usa su tono con texto y símbolo (verde confirmado, petróleo consistente, rojo contradicho, ámbar no verificable, gris descartado). El descarte muestra motivo, autor y fecha; la evidencia se abre en un panel contiguo, no en una ventana que tape la tabla.
- **El porqué en palabras de contador:** se arma con el `motivo`, `valor_afirmado`, `valor_verdad`, `autoridad_nombre` y `causante` que ya devuelve el expediente. No se inventan causas ni cifras; si el expediente está incompleto, se dice qué falta.
- **Teclado y móvil:** flechas recorren la hoja, Enter abre el expediente de la fila, Escape lo cierra y devuelve el foco a la fila. En pantallas de hasta 720 px, la hoja de Facturas conserva Fecha, Emisor, Total y Estado; las demás columnas pasan a un panel desplegable por fila y la tabla tiene scroll horizontal interno sin desbordar la página. La hoja del Expediente conserva Hecho, Estado y Explicación; fuente, causante y acción se despliegan por fila.

## 6. Comportamiento de hoja de cálculo (H4-F2, H4-F3 y H4-F4)

1. **Encabezado fijo** al bajar y **fila de totales fija** al pie; primera columna de identificación congelada en horizontal si hay scroll.
2. **Filtro y orden por cualquier columna** desde el encabezado; indicador de orden (↑/↓) y filtro activo; botón "Quitar filtros".
3. **Búsqueda global** y chips de filtros; contador "mostrando X de Y" siempre visible.
4. **Selección con teclado y lector de pantalla:** flechas, Inicio/Fin, Enter, Escape y Ctrl/Cmd+C; foco visible.
5. **Clic/Enter en fila** abre el detalle o el expediente explicado; nunca obliga a copiar datos a otra pantalla.
6. **Móvil:** columnas importantes primero; secundarias desplegables; objetivos táctiles de al menos 44 px; sin desbordamiento horizontal de la página.
7. **Exportar a Excel (H4-F4):** descarga un archivo `.xlsx` real (no un CSV renombrado) con las filas que cumplen los filtros aplicados y en el orden actual; encabezados legibles, primera fila fija, importes como números con dos decimales y moneda, fechas como fecha y totales como fórmulas o valores que coinciden al centavo con la pantalla. El nombre del archivo incluye la hoja y el periodo; no incluye RFC, nombres ni UUID en el nombre del archivo (para no dejarlos en rutas o registros). La exportación usa el mismo cálculo del servidor que la pantalla para que no haya diferencias por paginación.

## 7. Orden de trabajo y pruebas

| Fase | Entregable | Prueba de aceptación |
|---|---|---|
| H4-F1 | Este documento | Ángel revisa columnas, filtros, totales, colores y navegación; se ajusta antes de programar |
| H4-F2 | Hoja reutilizable + Facturas/Monitoreo/Resultados con encabezado y totales fijos, filtros y orden por columna, colores con texto | E2E de Electron: encabezado y totales siguen visibles al hacer scroll; filtros y orden cambian filas y totales; ninguna información depende sólo del color; 1280 y 430 px sin desbordar la página |
| H4-F3 | Explicación por fila, navegación completa con teclado y columnas adaptadas a móvil | E2E: clic y Enter abren el porqué en palabras sencillas; flechas/Tab/Escape/Enter funcionan; móvil conserva las columnas importantes y permite abrir detalle |
| H4-F4 | Exportación `.xlsx` de lo visible | Prueba de archivo: abrir en lector XLSX, verificar filas filtradas, orden, celdas numéricas y totales al centavo contra pantalla; sin RFC/nombre en el nombre del archivo |
| H4-F5 | Prueba de comprensión con David | Depende de H4-F3, H4-F4 y H6-F1; no se puede cerrar mientras no se le dé acceso a David |

Las pruebas se harán con datos sintéticos y base desechable; no se usan CFDI, RFC ni nombres reales. H4-F2 a H4-F4 no tocan migraciones ni producción.

## 8. Decisiones que se piden a Ángel

1. ¿Se aprueba esta propuesta de columnas, filtros, totales y colores para las tres pantallas?
2. ¿Se mantiene la barra lateral izquierda con los grupos actuales (Paneles, Día a día, Cierre mensual, SAT, Conexiones) y sólo se cambia la lectura de las tablas?
3. ¿Se acepta que la exportación de H4-F4 sea `.xlsx` real y que en móvil las columnas secundarias queden desplegables por fila?
