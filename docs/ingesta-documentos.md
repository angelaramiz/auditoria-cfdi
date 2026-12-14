# Entrada de documentos: XML, PDF, Excel y CSV

El SAT entrega XML. La vida real entrega lo que haya: un PDF reenviado por
correo, una relación de facturas en Excel que armó el contador, un CSV del
sistema anterior. Esta capa acepta todo eso sin confundirlo con un comprobante
válido.

## Qué entra

| Formato | Se lee | Qué se obtiene |
|---|---|---|
| XML | CFDI 4.0 (y 3.3 en lectura) | Todo: timbre, conceptos, impuestos, complementos |
| PDF | Capa de texto | Cabecera: UUID, RFC, fecha, subtotal, IVA, total |
| PDF con XML adjunto | El XML incrustado | Todo, igual que un XML suelto |
| XLSX | Primera hoja con encabezados reconocibles | Una factura por fila |
| CSV | Separador `,` `;` tabulador o `|` | Una factura por fila |

El formato se decide por el contenido, no por la extensión. Un XML renombrado
a `.txt` se lee como XML y un PDF con extensión `.dat` se lee como PDF. Lo que
no se adivina es un `.xls` binario: se avisa y se pide guardarlo como `.xlsx`.

## La regla que ordena todo

**Un XML timbrado es la única prueba fiscal. Un PDF o un Excel es una copia.**

Por eso cada factura que sale de un documento lleva dos marcas:

- `procedencia`: `xml`, `pdf`, `excel` o `csv`.
- `confianza`: `alta` si se leyó UUID, importes y RFC; `media` si falta algo;
  `baja` si falta lo esencial.

Y por eso el motor no finge lo que no puede ver: con un PDF no hay conceptos,
así que no se recalculan líneas ni se inventan claves de producto.

## Cómo se lee un Excel

La hoja no necesita un formato exacto. Se busca, entre las primeras 30 filas,
la que tenga más encabezados conocidos:

| Campo | Alias que reconoce |
|---|---|
| UUID | `UUID`, `Folio fiscal`, `ID CFDI`, `Timbre` |
| RFC emisor | `RFC emisor`, `RFC proveedor`, `RFC del emisor` |
| Proveedor | `Proveedor`, `Emisor`, `Nombre emisor`, `Razón social` |
| RFC receptor | `RFC receptor`, `RFC cliente` |
| Fecha | `Fecha`, `Fecha de emisión`, `Fecha factura` |
| Subtotal | `Subtotal`, `Sub total`, `Base`, `Importe` |
| IVA | `IVA`, `IVA trasladado`, `IVA 16%` |
| Total | `Total`, `Importe total`, `Monto total`, `Total a pagar` |
| Moneda | `Moneda`, `Divisa` |
| Método y forma de pago | `Método de pago`, `Forma de pago` |
| Estatus | `Estatus`, `Estatus SAT`, `Estado` |
| OC | `Orden de compra`, `OC`, `PO`, `Pedido` |

Detalles que suelen romper una importación y aquí están cubiertos:

- **Importes**: `$1,160.00`, `1,160.00`, `1.160,00`, `(120.00)` y `1160`.
- **Fechas**: `20/11/2026`, `2026-11-20`, `20-11-26` y el número de serie de
  Excel.
- **Filas de totales**: una fila que empieza con `Total`, `Totales`, `Suma` o
  `Gran total` se ignora, para no contarla como factura.
- **Encabezados con acentos o mayúsculas**: se normalizan antes de comparar.

Si falta una columna, no se detiene: se asume el valor más probable y se deja
dicho en un hallazgo `DOC_CAMPOS_SUPUESTOS`. Lo que nunca se asume es el UUID
ni el importe: sin ellos la fila queda bloqueada y con el motivo a la vista.

## Cómo se lee un PDF

1. **¿Trae el XML incrustado?** Muchos PAC lo adjuntan dentro del PDF. Si está,
   se audita el XML y el PDF solo sirve de sobre.
2. **¿Tiene capa de texto?** Se leen los operadores de texto y se buscan
   etiquetas: `UUID`, `RFC` dentro del bloque emisor y del receptor, `Subtotal`,
   `IVA`, `Total`, `Fecha de emisión`, `Método de pago`, `Forma de pago`.
3. **¿Es un escaneo?** Si no hay texto legible, se rechaza con
   `PDF_SIN_TEXTO` y se pide el XML o un OCR. Adivinar dígitos en dinero es
   peor que detenerse.

Límites conocidos, dichos sin adornos:

- No se interpretan fuentes CID sin mapa `ToUnicode`. Cuando el texto sale
  ilegible, se reporta; no se rellena.
- No incluye OCR. Un PDF de foto se rechaza, no se "interpreta".
- El nombre del emisor se toma del bloque `Emisor` o `Proveedor`. Si el layout
  es raro, queda vacío y se marca la lectura como parcial.
- Las etiquetas de IVA pueden confundirse con la tasa impresa (`16.00`). El
  cuadre de cabecera lo detecta.

## Qué pasa cuando el mismo UUID llega en varios formatos

Orden de autoridad: **XML > PDF > Excel > CSV**.

- Se conserva el de mayor autoridad y los demás quedan como `DESCARTADO`, con
  su nombre y su origen, para que se vea qué llegó.
- Si un documento repite un UUID que ya vino en XML, se audita el XML y se
  anota `DOC_CONFIRMADO_POR_XML`.
- Si los totales no coinciden entre el XML y su copia, o entre dos copias, sale
  `DOC_TOTAL_DISTINTO_XML` o `DOC_TOTAL_DISTINTO` como **bloqueo**. Ese es el
  error de captura que más caro sale y el que nadie revisa a ojo.

```mermaid
flowchart LR
    A["Llega un lote"] --> B{"¿Qué es?"}
    B -->|XML| C["Timbre, conceptos<br/>auditoría completa"]
    B -->|PDF| D{"¿Trae XML?"}
    D -->|Sí| C
    D -->|No| E["Texto: cabecera"]
    B -->|XLSX / CSV| F["Filas y encabezados"]
    E --> G["Cuadre de cabecera"]
    F --> G
    G --> H{"¿Cuadra?"}
    H -->|Sí| I["Observado: falta el XML"]
    H -->|No| J["Bloqueo con esperado<br/>y encontrado"]
    C --> K[("Contexto<br/>una vez por UUID")]
    I --> K
```

## Qué se puede verificar sin conceptos

Con un documento no hay desglose por línea, pero sí cabecera. Se comprueba:

1. `total = subtotal - descuento + IVA + IEPS - IVA retenido - ISR retenido`.
2. Que la tasa implícita de IVA sea 16%, 8%, 0% o exento.
3. Que la fecha no sea futura y que el RFC receptor sea el de la empresa.

Siempre queda una alerta `FISCAL_SIN_DESGLOSE`: se verificó la cabecera, no el
detalle. Es la diferencia entre "esta factura cuadra en su encabezado" y "esta
factura está bien". La segunda frase solo la permite el XML.

Si el documento no imprime el IVA pero sí el total, se deriva de la diferencia
y se marca `DOC_IVA_DERIVADO`. Es un dato que estaba implícito en dos números
impresos, no un valor inventado, y la tasa implícita se valida igual.

## Uso

```bash
cd engine

# un lote mixto de ejemplo: Excel, PDF, CSV y un XML
python cfdi.py ../ejemplos --tenant GHA180912Q34 --auditar --datos ../ejemplos/datos.json

# solo un Excel
python cfdi.py ../ejemplos/control_facturas.xlsx --tenant GHA180912Q34

# un PDF suelto
python cfdi.py ../ejemplos/factura_impresa.pdf --tenant GHA180912Q34 --auditar

# generar los ejemplos otra vez
python muestras.py ../ejemplos
```

Salida de ejemplo:

```
ARCHIVO                       FUENTE ESTADO      TIPO  UUID      EMISOR                    TOTAL
control_facturas.xlsx [Factu… XLSX   DESCARTADO  I     11111111  NUBE DIGITAL SA DE CV  $1,160.00
control_facturas.xlsx [Factu… XLSX   DESCARTADO  I     22222222  NUBE DIGITAL SA DE CV  $1,160.00
factura_1111.xml              XML    ACEPTADO    I     11111111  NUBE DIGITAL SA DE CV  $1,160.00
factura_impresa.pdf           PDF    OBSERVADO   I     22222222  NUBE DIGITAL SA DE CV  $1,150.00
facturas_sin_uuid.csv [csv f… CSV    BLOQUEADO   I     -         Proveedor Beta SA      $2,900.00
```

En ese lote hay tres cosas que el fiscalista debe ver, y las tres salen solas:

- El Excel dice $1,160.00 y su XML $1,160.00, pero el PDF del mismo UUID dice
  $1,150.00: **hay una copia mal capturada**.
- El PDF trae IVA de $150.00 sobre $1,000.00, o sea 15%: **tasa inválida**.
- El CSV no trae UUID: **no se puede amarrar a un CFDI** y no se contabiliza.

## Lo que todavía no hace

- OCR de PDF escaneado. Se detecta y se rechaza con motivo.
- `.xls` binario. Se pide `.xlsx`.
- Conceptos desde PDF o Excel. Solo cabecera.
- Verificar el timbre contra el SAT. La vigencia se consulta aparte.
- Leer varias hojas del mismo libro. Se elige la que tenga mejor cabecera.

Cada uno de esos huecos está a la vista a propósito: un documento sin XML llega
hasta donde llega, y el sistema lo dice en vez de aparentar que auditó.
