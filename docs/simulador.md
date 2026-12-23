# Simulador de auditoría

Un auditor que nunca se equivoca no existe; uno que no se puede medir tampoco
sirve. El simulador arma 47 facturas de prueba (43 originales y 4 de IVA) con la respuesta correcta
escrita a mano y también puede generar tableros variantes con una semilla:
otras facturas, montos, tipos de cambio y cantidad de casos.

```bash
cd engine
python simulador.py
python simulador.py --semilla 7
python simulador.py --semilla 7 --json simulacion.json
python simulador.py --expedientes salida/
python pruebas_simulador.py
```

## Semillas: otras facturas, casos y cantidad

Sin `--semilla` (o con semilla 0) corre el tablero base curado de 47 casos. Con
cualquier otra semilla se arma una variante reproducible desde recetas con
verdad explícita (`simulador_semillas.py`):

| Semilla | Casos | Controles | Alertas | Rechazos | Avisos |
|---|---|---|---|---|---|
| Base (0) | 47 | 10 | 4 | 33 | 43 |
| 7 | 51 | 10 | 5 | 36 | 46 |
| 19 | 48 | 8 | 4 | 36 | 46 |
| 42 | 50 | 8 | 5 | 37 | 50 |

- **Qué cambia.** UUID, RFC, descripciones, fechas, montos, tipos de cambio,
  títulos de casos y entre 4 y 12 casos extra de familias ya conocidas (IDs
  nuevos, p. ej. `D22`, `M09`). La cantidad total queda entre 47 y 55.
- **Qué no cambia.** Cada familia conserva su verdad escrita en la receta:
  estado y códigos esperados son literales. Los importes de la variante se
  calculan con aritmética decimal simple en la receta, fuera del motor fiscal.
  La misma semilla produce exactamente el mismo tablero; otra semilla cambia
  facturas, montos y cantidad.
- **Cobertura.** Toda semilla incluye una variante de cada familia y de cada
  código crítico, y se le exigen expectativas exactas y avisos bien dirigidos.
- **Revisión de responsables.** La revisión humana/agentes (Proveedor 27/27,
  Tesorería 9/9, Fiscalista 4/4, Sistema validado) corresponde al tablero base.
  Las semillas nuevas muestran "Pendiente de revisión" y no presumen PROCEDE.

## Qué mide

| Grupo | Casos | Qué se espera |
|---|---|---|
| Controles | 7 | Factura LISTA y con cero hallazgos |
| Integridad | 5 | UUID, RFC, fecha futura, total en cero |
| Vigencia | 1 | Cancelada ante el SAT |
| Cuadre fiscal | 6 | IVA, tasa, total, conceptos, moneda, descuento |
| Conciliación | 5 | OC ausente, sin aprobar, diferencia, sobrepago, PUE sin pago |
| Complementos | 4 | Saldo insoluto, REP sobre PUE, monto total, REP en divisa |
| Contable | 1 | Sin regla de categorización |
| Tolerancias | 5 | Límite exacto al centavo, tolerancia fija y servicios sin margen |
| Pagos | 4 | PUE parcial, tesorería contra REP, cadena de parcialidades |
| Moneda | 2 | Factura en USD contra OC en pesos y sobrepago de un centavo |
| Setup | 3 | Tipo de gasto ausente, tipo de cambio fijado y moneda sin tasa |

La verdad esperada se escribió a mano caso por caso. No se calcula con el
mismo código que se prueba: si se calculara así, todo pasaría siempre y el
tablero no valdría nada.

## Conciliación exacta y Setup

Los casos de tolerancia, moneda, pagos y Setup llevan dos cosas que los
anteriores no tenían:

- **Un `Setup` por caso.** Moneda base, fuente de tipos de cambio, tabla de
  tasas y tolerancias se pasan igual que en producción. El simulador no elige
  política a media operación.
- **Evidencia numérica escrita a mano.** Además de los códigos de hallazgo se
  declara la cifra exacta que debe sustentarlos: diferencia, tolerancia,
  monto pagado y monto del REP. El JSON de salida incluye la evidencia que
  produjo el motor.

| Caso | Qué fija la expectativa |
|---|---|
| T01 | Material con 2%: diferencia de $20.00 contra límite de $20.00 es alerta, no bloqueo |
| T02 | Un centavo más ($20.01 contra $20.00) ya bloquea |
| T03 | Servicios sin tolerancia: $0.01 de diferencia bloquea |
| T04 | Tolerancia fija de 50 centavos: diferencia de $0.50 es alerta |
| T05 | Diferencia de $0.51 contra límite de $0.50 bloquea |
| M01 | Factura USD 116.00 a 18.50 pagada con $2,146.00 MXN concilia limpio |
| M02 | La misma factura contra OC en pesos por $2,146.00 concilia limpia |
| M03 | OC en pesos por $2,200.00: diferencia exacta de -$54.00 contra $2,146.00 |
| M04 | Pago en pesos por $2,146.01 sobre factura USD 116.00: un centavo de más bloquea |
| P03 | Dos parcialidades: cada REP pasa solo, pero el saldo de la segunda no empata con la primera |
| P05 | Factura PPD en USD pagada en pesos: el REP convierte a USD 116.00 exactos |
| P06 | REP en USD con MontoTotalPagos un centavo abajo del equivalente en pesos bloquea |

## Cómo se califica

Un caso pasa cuando se cumplen las cuatro cosas:

1. El estado es el esperado: `LISTO` o `EXCEPCION`.
2. Los hallazgos son exactamente los esperados. Ni uno de menos (falso
   negativo) ni uno de más (falso positivo).
3. Cada hallazgo produjo un aviso, dirigido a su causante y con texto.
4. Si el caso declara evidencia numérica, cada cifra coincide al carácter.

Un control que salga con un bloqueo inventado reprueba. Un defecto que el
auditor deje pasar reprueba. Un hallazgo de más también reprueba, aunque el
estado sea el correcto. Una cifra desviada un centavo reprueba aunque los
códigos sean los correctos.

## Los responsables

Cada hallazgo se convierte en un aviso para quien puede resolverlo:

| Causante | Responsable | Ejemplo de aviso |
|---|---|---|
| `proveedor` | Proveedor, emisor de la factura | IVA no cuadra: pedir sustitución |
| `interno` | Compras y tesorería | Pago que excede la factura: revisar duplicado |
| `fiscalista` | Fiscalista | Diferencia dentro de tolerancia: revisar antes de contabilizar |
| `sistema` | Administrador del Setup | Tipo de gasto sin tolerancia configurada |

En el simulador los responsables son bandejas de salida. Cada aviso lleva el
caso, el UUID, el código del hallazgo, la gravedad, el dato esperado, el
encontrado y la acción. La verificación cuenta pares (código, actor) como
multiconjunto: dos hallazgos con el mismo código y causante exigen dos avisos,
no uno.

Para conectarlo a agentes reales de OpenBot, `--expedientes salida/` escribe
un expediente Markdown por responsable (`expediente_proveedor.md`,
`expediente_interno.md`, `expediente_fiscalista.md`, `expediente_sistema.md`).
Cada uno trae solo los hechos de sus facturas (importes, conceptos, OC, pagos,
REP, Setup) y los avisos que recibió, sin la respuesta esperada del tablero.
El responsable debe responder PROCEDE, NO PROCEDE o DUDA con la cuenta o la
regla que lo sustenta.

## Lo que el simulador ya encontró

- **Primera corrida:** una factura sin conceptos hacía que el auditor
  reclamara además "sin regla contable" y "sin cuenta asignada". Eran dos
  avisos de ruido encima del bloqueo real. Se corrigió en la puerta: sin
  conceptos no se clasifica.
- **Al sumar conciliación exacta:** la verificación de avisos marcaba como
  duplicados dos hallazgos legítimos con el mismo código y causante. Ahora
  cuenta cuántos debe recibir y cuántos recibió; si falta o sobra uno, lo dice.

## Cómo agregar un caso

1. Arma la factura con `_factura` y su contexto con `_contexto`.
2. Si el caso depende de política, pásale `tipo_gasto` y `setup`.
3. Escribe en `esperados` la lista exacta de códigos que debe producir.
4. Si es conciliación, agrega en `evidencia_esperada` las cifras exactas que
   deben sustentarlo.
5. Corre `python simulador.py`. Si sale "sobró", "no detectó" o una evidencia
   distinta, decide si el error es de la expectativa o del auditor. Las dos
   respuestas son útiles.

## Pruebas del propio simulador

`pruebas_simulador.py` comprueba que el tablero pasa, que los avisos llegan
bien y, sobre todo, que el tablero **puede reprobar**: un auditor ciego, uno
que inventa hallazgos, uno que ignora el Setup y uno cuya cifra esperada se
mueve un centavo salen con veredicto `FALLA`.

## Panel web en vivo

`panel_simulador.py` corre el simulador y genera `docs/panel-simulador.html`,
un panel autocontenido para ver el recorrido factura por factura.

```bash
cd engine
python panel_simulador.py
python pruebas_panel.py
```

- **Diagrama de flujo horizontal de cajas y nodos.** Todo corre de izquierda a
  derecha: el inicio (el simulador), las 6 puertas del motor (`gates.py`) en fila
  y, al final, dos diamantes que separan las salidas: pasa limpia, bandeja de
  alertas o bandeja de rechazados. Debajo de las puertas está el reparto de
  avisos y, en una fila, las cuatro áreas de los responsables (Proveedor,
  Tesorería, Fiscalista o Sistema). El veredicto cierra a lo ancho.
- **Dos recorridos claros.** La ficha de la factura (su ID) recorre las 6
  puertas y al final baja al diamante que le toca y a su bandeja: pasa limpia,
  bandeja de alertas o bandeja de rechazados. Si una puerta falla, lo que sale
  de ella es un aviso distinto, una insignia redonda con "!" del color de su
  responsable. El aviso sigue el ramal dibujado: baja al reparto, cruza el
  reparto hasta la columna de su bandeja y cae al área del responsable. La
  factura sigue su recorrido aunque el aviso ya haya caído.
- **Cajas de salida que crecen.** Si una semilla trae más limpias, alertas o
  rechazos, la bandeja final agrega filas y crece para que las fichas y el pie
  no se traslapen.
- **Semillas en el panel.** `docs/panel-simulador.html` publica cuatro
  corridas: Base (47), semilla 7 (51), semilla 19 (48) y semilla 42 (50). La
  barra superior cambia de semilla y reemplaza el panel completo (encabezado,
  diagrama, colores, expedientes y feed) sin recargar; el bucle de animación
  anterior se detiene. Para publicar una sola semilla:
  `python panel_simulador.py --semilla 7 --salida semilla7.html`.
- **Recorrido en vivo.** Cada ficha es una factura con su ID; cambia de color
  cuando ya trae una alerta (ámbar) o un bloqueo (rojo). Los contadores de cada
  puerta, los diamantes, las salidas, las bandejas, el feed y el detalle se
  actualizan con el tiempo del recorrido. Se puede pausar, avanzar paso a paso,
  cambiar velocidad o ver todo de golpe.
- **Detalle al tocar.** Se puede tocar una puerta, una bandeja, una salida, una
  ficha del feed o un caso para ver qué revisa esa puerta, qué avisos recibió un
  responsable, o el recorrido completo de una factura con sus 6 puertas.
- **Datos reales.** Los conteos y textos salen de `simulador.correr()`. Si
  cambia un caso o una semilla, se vuelve a ejecutar el generador. No usa red ni
  servicios externos.
- **Revisión de responsables.** En el tablero base las bandejas muestran las
  respuestas reales: Proveedor 27/27, Tesorería 9/9, Fiscalista 4/4 y Sistema
  validado, además de los dos ajustes por decidir (texto de M04 y destino de
  D05), que también se marcan con anillo ámbar en las fichas de la bandeja de
  rechazados. Las semillas generadas muestran "Pendiente de revisión".
- **Accesibilidad.** Respeta `prefers-reduced-motion` mostrando el resultado
  final; las puertas, bandejas, salidas y fichas se pueden activar con teclado.
  En pantallas angostas el diagrama se desliza de lado a lado y arranca por el
  inicio del flujo.
- **Ancho completo.** El panel ocupa toda la pantalla de izquierda a derecha,
  sin encajonarse en 1500 px. El diagrama horizontal va a lo ancho y el
  seguimiento (detalle y clasificación en vivo) queda debajo en dos columnas, así
  el flujo aprovecha el espacio sin desbordar de lado. El lienzo conserva un
  ancho mínimo de 1340 px para que el texto siga siendo legible: en pantallas más
  angostas el diagrama se desliza de lado a lado.

El panel es una reproducción paso a paso de la corrida, no una conexión en vivo
al motor en producción. Para conectarlo a una ejecución real haría falta un
servidor que transmita cada caso al navegador; hoy el HTML se regenera con cada
corrida del simulador.
