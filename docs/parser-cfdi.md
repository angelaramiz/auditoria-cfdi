# Parser de CFDI 4.0

Cómo se convierte un XML del SAT en datos auditables, y por qué se tomó cada decisión.

## Qué hace

```
XML (SAT, PAC, correo)  →  parser_cfdi.py  →  Factura + ComplementoPago
                              ↓
                         esquemas.py  (XSD oficial)
                              ↓
                         cargador.py  (lote, duplicados, ZIP)
                              ↓
                         ingesta.py   (PostgreSQL)
                              ↓
                         gates.py     (seis puertas)
```

El parser no decide si una factura se paga. Solo responde: qué dice el archivo, si está bien formado, y si el SAT lo aceptaría.

## Cinco decisiones que cuestan caro si se equivocan

**1. El UUID se lee del timbre, no del comprobante.**

El `cfdi:Comprobante` no lleva UUID. Vive en `tfd:TimbreFiscalDigital`, dentro de `cfdi:Complemento`. Un CFDI sin timbre no tiene UUID y no es deducible, aunque el XML se vea perfecto. Por eso un archivo sin timbre entra como `BLOQUEADO`, no como "factura pendiente".

**2. El XSD no valida reglas de negocio.**

El esquema oficial acepta `TasaOCuota="0.15"` porque el tipo es un decimal. Que la tasa exista en el catálogo del SAT es otra cosa. El reparto queda así:

| Capa | Detecta | Ejemplo |
|---|---|---|
| XSD | Estructura, nodos obligatorios, tipos | Falta `Conceptos` |
| Parser | Lo que impide interpretar | Sin timbre, sin RFC, moneda sin tipo de cambio |
| Motor | Aritmética y catálogo fiscal | IVA de 15%, total que no cuadra |
| Agente | Explica y redacta | "pide sustitución citando el UUID" |

Mezclarlas produce dos errores clásicos: bloquear facturas buenas por un catálogo desactualizado, y aprobar facturas malas porque "el XSD pasó".

**3. Los complementos se validan aparte.**

El XSD declara `cfdi:Complemento` con `xs:any` estricto. Si se valida el comprobante con el complemento dentro y no tenemos el esquema de ese complemento descargado, cualquier CFDI con un complemento desconocido sale inválido. La solución: se apartan los complementos, se valida el núcleo contra `cfdv40.xsd` y cada complemento conocido contra su propio esquema. Lo desconocido se reporta como "no auditado", no como error.

**4. Un CFDI tipo P no es un gasto.**

El complemento de pago es un comprobante propio, con su timbre y su UUID. No se guarda como factura: se guarda como complemento con sus documentos relacionados. El bug más fácil de escribir aquí es descartarlo por "no tener factura", y con eso la validación de REP deja de funcionar en silencio. Ya pasó una vez en este repositorio y hay una prueba que lo cubre.

**5. Lo que no se puede leer no se adivina.**

Si falta `Cantidad`, el concepto queda en cero y se reporta `XML_FALTA_ATRIBUTO`. Si el XML trae una DTD, se rechaza. Si el archivo pesa 40 MB, se rechaza. Nunca se rellena un hueco con un valor plausible: un importe inventado por el parser es indistinguible de uno del proveedor cuando llega al fiscalista.

## Validación contra el XSD oficial

Los esquemas no se versionan en el repositorio. Se descargan una vez y se fijan por SHA-256:

```bash
python engine/esquemas.py
```

```
ok        cfdv40.xsd
ok        catCFDI.xsd
ok        tdCFDI.xsd
ok        TimbreFiscalDigitalv11.xsd
ok        Pagos20.xsd
ok        Pagos10.xsd
ok        catPagos.xsd
```

| Detalle | Decisión |
|---|---|
| Descarga | HTTPS primero, HTTP como respaldo (el SAT todavía sirve parte por HTTP) |
| Integridad | Huella SHA-256 fijada en el código |
| Si el SAT cambia un esquema | La descarga falla y avisa. No se acepta en silencio |
| Sin lxml | La validación de esquema queda "no disponible" y se reporta |
| Sin red | Se usa la copia local; nunca se valida a medias |

`catCFDI.xsd` pesa 6 MB y cambia con las actualizaciones de catálogo. Si el SAT publica una versión nueva, hay que revisar el cambio y actualizar la huella: es una decisión consciente, no automática.

**La excepción que evita bloquear facturas buenas:** si el único problema es una clave que el catálogo local no conoce, se emite `XML_XSD_CATALOGO` como **alerta**, no como bloqueo. El SAT publica claves nuevas cada mes; bloquear por eso convertiría una actualización de catálogo en una factura parada. Lo que sí bloquea es un error de estructura: un nodo que falta, un orden inválido, un tipo mal formado.

## Seguridad del archivo

Un XML es código si el parser lo deja serlo.

| Amenaza | Control |
|---|---|
| Entidades externas (XXE) | Se rechaza cualquier `DOCTYPE` o `ENTITY` antes de parsear |
| Expansión de entidades (billion laughs) | Mismo control: un CFDI no usa DTD |
| ZIP con rutas `../` | Se ignora la entrada y se reporta |
| ZIP bomba | Tope de 20 MB por archivo y 500 MB por lote |
| Lote infinito | Tope de 5000 archivos |
| Archivo gigante | 20 MB por XML, se corta antes de leerlo completo en memoria |

## Duplicados y sustituciones

Un lote real trae el mismo UUID varias veces. La regla:

| Caso | Qué hace |
|---|---|
| Mismo SHA-256 | Cuenta una sola vez, marca `XML_DUPLICADO` |
| Mismo UUID, contenido distinto, timbre más nuevo | Se queda el más reciente y marca `XML_SUSTITUCION` |
| Mismo UUID, total distinto | Marca `XML_DUPLICADO_DISTINTO` como **bloqueo** |

El último caso es el que importa: dos versiones de la misma factura con importes distintos. Elegir una en silencio es cómo se paga dos veces.

## Lo que este parser todavía no hace

Se dice explícitamente para que nadie lo suponga:

- **Nómina (tipo N)**: se detecta y se aparta. El complemento `nomina12` no se audita.
- **Carta Porte y Comercio Exterior**: se reportan como complemento no auditado.
- **CFDI 3.3**: se lee, pero no se valida contra su XSD ni se garantiza el comportamiento.
- **Retenciones por concepto**: se guardan tal como vienen en cada línea
  (`Concepto.impuestos`) y se conserva `Concepto.retenciones` para el motor.
- **IEPS por cuota**: se guarda con su `TipoFactor`, cuota e importe declarados;
  el desglose nuevo se audita contra lo declarado. El resumen histórico del
  Libro de IVA no cambia.
- **Cancelaciones**: el estatus viene de fuera (`estatus_por_uuid`). El XML no lo trae. Eso lo resuelve el conector del SAT.
- **Factura global**: se lee, pero no se reparte entre los comprobantes que la componen.

## Cómo se usa

```bash
# revisar un lote sin tocar la base
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34

# con la cadena de auditoría y los datos que no vienen en el XML
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34 \
    --auditar --datos engine/fixtures_datos.json

# guardar el lote en PostgreSQL
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34 \
    --guardar <uuid-de-la-empresa>

# salida para otro proceso
python engine/cfdi.py engine/fixtures_cfdi --json
```

Códigos de salida: `0` todo limpio, `1` hay bloqueos o rechazos, `2` no se encontró ningún XML.

## Pruebas

```bash
python engine/pruebas_cfdi.py      # parser, XSD, duplicados, ZIP, seguridad
python engine/pruebas_ingesta.py   # parser + PostgreSQL + aislamiento
```

Los 16 archivos de `engine/fixtures_cfdi/` son casos reales, no relleno:

| Archivo | Caso |
|---|---|
| `01_pue_correcta.xml` | Factura limpia de contado |
| `02_iva_tasa_invalida.xml` | IVA de 15%: el XSD lo acepta, el motor no |
| `03_exento.xml` | Concepto exento |
| `04_retenciones_honorarios.xml` | Honorarios con retención de IVA e ISR |
| `05_usd_sin_tipo_cambio.xml` | Dólares sin tipo de cambio |
| `06_nota_credito_sin_relacion.xml` | Nota de crédito sin origen |
| `07_sin_timbre.xml` | XML sin timbre |
| `08_rep_pago.xml` | Complemento de pago correcto |
| `09_ppd_factura.xml` | Factura PPD sin forma de pago |
| `10_otro_receptor.xml` | Facturada a otra empresa del grupo |
| `11_entidad_externa.xml` | Intento de XXE |
| `12_mal_formado.xml` | Archivo truncado |
| `13_sin_conceptos.xml` | Falta el nodo `Conceptos` |
| `14_ppd_factura_2.xml` | Segunda factura PPD |
| `15_rep_saldo_mal.xml` | Complemento con saldo insoluto mal calculado |
| `16_clave_fuera_catalogo.xml` | Clave de producto que el catálogo local no tiene |

## Siguiente paso

Conectar el PAC en modo lectura y correr esto con 50 facturas reales. Los fixtures prueban que el parser hace lo que dice; solo la basura real dice si lo que dice sirve.
