# Conciliación bancaria (M7, segunda rebanada)

Lee estados de cuenta bancarios en Excel (`.xlsx`), CSV o PDF con capa de
texto, guarda sus movimientos y los cruza contra las facturas PUE y los
complementos de pago (REP) de la empresa. Todo con aritmética exacta en
centavos y aislamiento por empresa con RLS de PostgreSQL.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/banco/cuentas` | cualquier sesión de la empresa | Lista las cuentas bancarias |
| `POST /api/v1/banco/cuentas` | administrador, fiscalista | Da de alta una cuenta (banco, nombre, número, CLABE opcional, moneda) |
| `PUT /api/v1/banco/cuentas/{cuenta_id}/mapeo` | administrador, fiscalista | Guarda, cambia o borra (`mapeo: null`) el mapeo de columnas de la cuenta |
| `POST /api/v1/banco/estados/analizar` | administrador, fiscalista | Vista previa de un estado de cuenta; no guarda nada |
| `POST /api/v1/banco/estados` | administrador, fiscalista | Importa el estado, guarda movimientos y corre la conciliación automática |
| `GET /api/v1/banco/estados` | cualquier sesión de la empresa | Lista los extractos importados, con su cuadre de saldo |
| `GET /api/v1/banco/movimientos` | cualquier sesión de la empresa | Lista movimientos con filtros `cuenta_id`, `desde`, `hasta`, `estado`, `texto`, `limite`, `offset` |
| `GET /api/v1/banco/documentos` | cualquier sesión de la empresa | Catálogo para la conciliación manual: facturas y REP con todos sus detalles y claves del SAT, filtros `texto`, `tipo`, `direccion`, `moneda`, `disponible`, `limite`, `offset` |
| `GET /api/v1/banco/conciliacion` | cualquier sesión de la empresa | Reporte del mes: conciliados, sin conciliar, sugerencias y documentos sin respaldo |
| `POST /api/v1/banco/conciliacion/automatica` | administrador, fiscalista | Vuelve a correr la coincidencia exacta sobre lo que sigue sin conciliar |
| `POST /api/v1/banco/movimientos/{movimiento_id}/conciliar` | administrador, fiscalista | Enlaza a mano un movimiento con una factura PUE o un REP |
| `POST /api/v1/banco/movimientos/{movimiento_id}/repartir` | administrador, fiscalista | Reparte un movimiento entre dos o más documentos (factura PUE o REP) si la suma cuadra al centavo |
| `DELETE /api/v1/banco/movimientos/{movimiento_id}/conciliar` | administrador, fiscalista | Quita el enlace o todos los enlaces del reparto |

La app de escritorio incluye una pantalla de banco con cuentas, importación de
estados Excel/CSV, reporte del mes, conciliación automática, sugerencias,
reparto 1:N guiado o manual, una hoja de cálculo con el detalle de la
conciliación (una fila por enlace movimiento-documento y una por movimiento sin
conciliar, con diferencia, coincidencia, ventana de fecha y sugerencias) y la
**mesa de conciliación manual**: buscador del estado de cuenta y catálogo de
facturas/REP lado a lado, con claves del SAT, plantilla de comparación y copia
en TSV (ver [escritorio-modulos.md](escritorio-modulos.md)).

`POST /api/v1/banco/estados` y `/estados/analizar` reciben `multipart/form-data`
con `archivo`, `cuenta_id` y, si se quiere sobrescribir el mapeo guardado,
`mapeo` como texto JSON. El nombre del archivo es libre; la moneda de los
movimientos es la de la cuenta.

## Lectura del estado de cuenta

- **Formatos soportados:** `.xlsx`, CSV (coma, punto y coma, tabulador o barra
  vertical; UTF-8 o Windows-1252) y PDF con capa de texto. Se detecta por
  contenido, no por extensión.
- **PDF bancario:** se leen los fragmentos de texto con su posición aproximada
  del flujo PDF, se reconoce la fila de encabezados con los mismos alias
  (fecha, descripción, referencia, cargo, abono, monto, tipo, saldo) y cada
  fragmento se asigna a la columna más cercana. El resultado es una hoja más
  que pasa por el mismo cuadre de saldos, deduplicación y normalización que
  Excel/CSV. Un PDF escaneado (sin capa de texto), con fuentes CID no
  interpretables o con la tabla como texto corrido sin columnas separadas se
  rechaza con explicación; no hay OCR ni se parte el texto a ciegas. Después
  del PDF se puede seguir guardando un mapeo de columnas por cuenta.
- **`.xls` antiguo:** se rechaza con un mensaje que pide guardarlo como `.xlsx`
  o CSV.
- **Detección de columnas:** se buscan los encabezados en las primeras filas de
  cada hoja. Se necesita `fecha` y, además, `cargo` + `abono`, o bien `monto` +
  `tipo`. `descripcion`, `referencia`, `saldo` y `fecha_valor` son opcionales.
  Algunos alias reconocidos:

| Campo | Encabezados de ejemplo |
|---|---|
| `fecha` | Fecha, Fecha de operación, Fecha del movimiento, Date |
| `descripcion` | Descripción, Concepto, Detalle, Descripción del movimiento |
| `referencia` | Referencia, Clave de rastreo, Autorización, Folio, No. de referencia |
| `cargo` | Cargo, Retiro, Débito, Importe cargo |
| `abono` | Abono, Depósito, Crédito, Importe abono |
| `monto` | Monto, Importe, Monto de la operación, Amount |
| `tipo` | Tipo, Tipo de movimiento, Naturaleza, Cargo/Abono, D/C |
| `saldo` | Saldo, Saldo al corte, Saldo después del movimiento |

- **Mapeo guardado por cuenta:** si el banco usa encabezados raros o viene por
  columnas que no se reconocen, se guarda una vez el mapeo en la cuenta y se
  aplica en cada carga:

```json
{
  "hoja": "Movimientos",
  "fila_cabecera": 4,
  "formato_fecha": "dmy",
  "columnas": {
    "fecha": "Día",
    "descripcion": "Mov",
    "monto": "Cuánto",
    "tipo": "Naturaleza",
    "saldo": "Saldo $"
  }
}
```

  `hoja` y `fila_cabecera` son opcionales; `formato_fecha` es `dmy` por omisión
  (día/mes/año) y admite `mdy` (mes/día/año). Un mapeo que no incluya `fecha` o
  que no traiga cargo+abono o monto se rechaza con el motivo.

- **Fechas:** ISO (`2026-11-25`), `dd/mm/aaaa`, `dd/mm/aa`, mes en letra
  (`25/NOV/2026`), número de serie de Excel y `mm/dd/aaaa` con `mdy`.
- **Importes:** `$1,234.56`, `1.234,56`, `(120.00)`, `1,234.56-`. En columnas
  cargo/abono el signo se ignora (el tipo lo da la columna); en una sola
  columna de monto el tipo lo da la columna `tipo` (`D`/`C`, cargo/abono,
  retiro/depósito, débito/crédito), o el signo si el mapeo no incluye `tipo`.
  Un `tipo` con valor desconocido no se adivina: la fila se ignora con motivo.
- **Saldo anterior y final:** una fila sin cargo ni abono cuya descripción dice
  "saldo anterior", "saldo inicial", "saldo de apertura" o similar se toma como
  saldo inicial de la cuenta; "saldo final", "saldo al corte" o similar como
  saldo final declarado. No se guardan como movimientos.
- **Filas ignoradas:** una fila con importe pero fecha no reconocida, con
  importe ilegible, o con cargo y abono al mismo tiempo, se descarta y se
  reporta con su número de fila, motivo y texto (hasta 50). El total de filas
  ignoradas queda en `filas_ignoradas_total`.

### Cuadre de saldo

Si todos los movimientos traen saldo legible, se verifica la cadena
`saldo anterior + abono - cargo = saldo` fila por fila, al centavo:

- `cuadre_saldo.verificable: true` y `cuadra: true` cuando no hay diferencias.
- Cada diferencia lista `fila`, `fecha`, `saldo_esperado`, `saldo_encontrado`
  y `diferencia`. El saldo encontrado se usa como punto de partida de la fila
  siguiente para no reportar en cascada.
- `saldo_inicial_origen` dice si el saldo inicial salió del `archivo` o fue
  `calculado` (primer saldo menos el primer movimiento). Si no se puede
  verificar (faltan saldos, el archivo no trae columna de saldo o se ignoró
  alguna fila con importe o fecha dudosa), queda `verificable: false`,
  `cuadra: null` y el `motivo`.
- El estado de cuenta con saldo que no cuadra **se guarda igual**, con el
  `cuadre_saldo` en el extracto y la alerta visible en el reporte del mes
  (`estados_con_diferencia_saldo`).

### Deduplicación e importación

- El mismo archivo (mismo `sha256`) en la misma cuenta no se vuelve a guardar:
  la respuesta trae `duplicado: true`, el extracto existente y ningún
  movimiento nuevo.
- Cada movimiento lleva una huella `sha256` de fecha, tipo, importe,
  descripción, referencia, saldo y un contador de ocurrencia para filas
  idénticas. Si dos extractos se traslapan, solo entra el movimiento que no
  estaba; los repetidos se cuentan en `movimientos_duplicados`.
- `filas_leidas`, `filas_omitidas` (renglones sin importe que no son saldo),
  `movimientos_nuevos`, `movimientos_duplicados`, `total_abonos`,
  `total_cargos`, `saldo_inicial` y `saldo_final` quedan en el extracto.
- La importación guarda el extracto y los movimientos y, en la misma
  transacción, corre la conciliación automática.

## Reglas de conciliación

### Dirección

| Movimiento | Se cruza con | Documento de la empresa |
|---|---|---|
| `abono` (entra dinero) | Facturas emitidas PUE y REP cobrados | `rfc_emisor` de la factura o del REP = RFC de la empresa |
| `cargo` (sale dinero) | Facturas recibidas PUE y REP pagados | `rfc_receptor` de la factura o del REP = RFC de la empresa |

En un REP el emisor es quien cobra (emitió la factura) y el receptor quien paga.
Las notas de crédito (`tipo E`), las facturas canceladas y las de moneda
distinta a la de la cuenta no son objetivo. Las facturas PPD nunca se enlazan
directo al banco: se enlazan a través de su REP, para que dos parcialidades no
se confundan con un pago único.

### Coincidencia automática

Un movimiento sin conciliar se enlaza solo cuando existe **exactamente un**
objetivo sin conciliar que cumple todo:

- misma dirección y misma moneda (nunca se convierten pesos a dólares ni al
  revés);
- mismo importe al centavo: `total` de la factura PUE o `monto_total` del REP;
- fecha del documento dentro de la ventana, contada desde la fecha del
  movimiento:

| Objetivo | Puede ser hasta… antes | …y hasta después |
|---|---|---|
| Factura PUE | 15 días | 3 días |
| REP | 10 días | 2 días |

- Si hay **dos o más** candidatos, el movimiento queda sin conciliar y el
  reporte lo muestra con sus sugerencias (`sugerencias`) para que decida el
  fiscalista. Si no hay ninguno, queda sin conciliar.
- La conciliación automática se corre al importar el estado y cuando se pide
  con `POST /api/v1/banco/conciliacion/automatica`; correrla otra vez no
  duplica enlaces.
- No hay reparto automático: si la suma de varios documentos del mismo
  tercero coincide exacta con el movimiento, el reporte lo propone en
  `repartos_sugeridos` y espera confirmación humana.

### Conciliación manual y desconciliación

`POST /api/v1/banco/movimientos/{id}/conciliar` con
`{"tipo_objetivo": "factura" | "rep", "objetivo_uuid": "<uuid_cfdi o uuid_rep>"}`:

- Verifica que el movimiento y el documento existan en la empresa, que la
  dirección corresponda, que la moneda sea la misma, que el documento no esté
  cancelado y que ninguno esté ya enlazado. Una factura PPD se rechaza con
  `409` y se remite a su REP.
- Registra `importe_objetivo`, `importe_movimiento` y
  `diferencia = importe_objetivo - importe_movimiento`. Por ejemplo, enlazar un
  cargo de `9,533.34` a una factura de `9,533.33` deja `diferencia: "-0.01"` y
  el reporte lo marca: `conciliado_al_centavo: false`.
- Cada documento tiene a lo sumo un movimiento que lo respalda; un movimiento
  tiene un solo enlace o un reparto manual de varios documentos.
- `DELETE …/conciliar` quita el enlace único o todos los enlaces del reparto y
  devuelve el movimiento a `sin_conciliar`; los documentos vuelven a aparecer
  como sin respaldo.
- `tipo_objetivo: "factura"` acepta el UUID del CFDI (`uuid_cfdi`);
  `tipo_objetivo: "rep"` acepta el UUID del complemento (`uuid_rep`).

#### Catálogo y plantilla para la conciliación manual

`GET /api/v1/banco/documentos` es el catálogo que alimenta la mesa de
conciliación manual del escritorio. Devuelve `total`, `limite`, `offset` y
`documentos`; cada documento trae:

- `tipo_objetivo` (`factura` o `rep`), `objetivo_uuid`, `direccion` (`cobro` o
  `pago`), `fecha`, `moneda`, `tipo_cambio`, `importe`, `contraparte_rfc`,
  `contraparte_nombre` (incluye el nombre del receptor guardado al importar el
  XML para las facturas emitidas), `tipo_comprobante` y su descripción,
  `estatus_sat`, `elegible` y `motivo_no_elegible`.
- Claves del SAT con su descripción oficial (catálogos en
  `engine/catalogos_sat.py`): `metodo_pago` (`PUE`/`PPD`), `forma_pago`
  (`c_FormaPago`), `uso_cfdi` (`c_UsoCFDI`), `exportacion`, `regimen_emisor` y
  `regimen_receptor` (`c_RegimenFiscal`), cada una con su campo `*_desc`.
  Ejemplo: `forma_pago: "03"`, `forma_pago_desc: "Transferencia electrónica de
  fondos"`. En el REP solo aplica `forma_pago` (el complemento no trae uso de
  CFDI ni regímenes).
- Importes de la factura: `subtotal`, `descuento`, `iva_trasladado`,
  `iva_retenido`, `isr_retenido`, `ieps`; conceptos con `clave_prod_serv`,
  `clave_unidad`, `objeto_imp` + `objeto_imp_desc`, `descripcion`, `cantidad`,
  `valor_unitario`, `descuento`, `tasa_iva`, `iva_exento`, `tasa_ieps` e
  `importe`. En el REP: `doctos` con `uuid_factura`, `num_parcialidad`,
  `imp_pagado`, `saldo_anterior`, `saldo_insoluto`, `moneda_dr` y
  `equivalencia`.
- `conciliado` y `conciliacion` (movimiento con el que ya está enlazado, si
  existe).

Se listan también las facturas PPD y canceladas con `elegible: false` y el
motivo (por ejemplo, «La factura es PPD: se concilia a través de su complemento
de pago (REP).»), para que la búsqueda explique por qué no se pueden enlazar
directo. `disponible=true` filtra a solo elegibles sin enlace; `tipo`,
`direccion` y `moneda` filtran por tipo, sentido y moneda; `texto` busca en
UUID, RFC, nombres, forma/método de pago, importe, descripción o clave de los
conceptos y UUID de los documentos relacionados del REP. El orden es por fecha
descendente y el máximo es de 500 documentos por página.

`GET /api/v1/banco/movimientos?texto=…` busca en la descripción, referencia,
banco, cuenta, importe y fecha del movimiento. La app usa ambos endpoints como
dos buscadores lado a lado: el del estado de cuenta (paso 1) y el de facturas y
REP (paso 2, filtrado por defecto al mismo sentido y moneda del movimiento
elegido). La plantilla compara dirección, moneda, importe al centavo, fecha
contra la ventana automática y pista de UUID/RFC en la referencia; el enlace se
confirma con el mismo `POST …/conciliar` (que sigue validando todo en el
servidor) y se puede copiar la ficha en TSV para Excel o Google Sheets.

### Reparto 1:N de un movimiento

Un solo movimiento bancario puede pagar o cobrar varias facturas PUE (o
complementos REP). El reparto es siempre manual y solo se guarda si la suma de
los importes de los documentos es **exactamente** el importe del movimiento:

`POST /api/v1/banco/movimientos/{id}/repartir`

```json
{
  "objetivos": [
    {"tipo_objetivo": "factura", "objetivo_uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"},
    {"tipo_objetivo": "factura", "objetivo_uuid": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"}
  ]
}
```

- Exige al menos dos documentos distintos (máximo 50). Valida cada documento
  igual que la conciliación manual: dirección, moneda, que no sea PPD ni
  cancelado, que exista en la empresa y que no esté ya respaldado.
- Si la suma no es igual al movimiento responde `400` con la suma, el importe
  del movimiento y la diferencia; no guarda enlaces parciales.
- Si el movimiento ya está conciliado o el documento ya está respaldado
  responde `409`. Un capturista o auditor recibe `403`; otra empresa `404`.
- Al guardar responde `reparto` con `importe_movimiento`,
  `importe_objetivo_total`, `diferencia: "0.00"`, `origen: "manual"` y
  `enlaces` (un enlace por documento, cada uno con `importe_objetivo` y
  `diferencia: "0.00"`). La bitácora registra `banco_reparto_manual`.
- `DELETE …/conciliar` sobre un movimiento repartido borra todos sus enlaces y
  devuelve `total_enlaces`, `enlaces_eliminados` y los campos del primero.

### Reporte del mes

`GET /api/v1/banco/conciliacion?anio=2026&mes=11[&cuenta_id=…]` devuelve:

- `periodo` y `cuentas` incluidas.
- `resumen`: `movimientos`, `conciliados`, `sin_conciliar` y `por_moneda`, con
  `abonos`, `cargos`, `conciliados`, `sin_conciliar`,
  `conciliados_importe`, `sin_conciliar_importe`, `diferencia_absoluta` y
  `conciliado_al_centavo`. Los importes nunca se suman entre monedas distintas.
- `conciliados`: cada movimiento con sus enlaces (`conciliaciones`, lista con
  `origen` automática o manual, `diferencia`, `importe_objetivo` y el objetivo
  completo: factura con UUID, dirección, contraparte, fecha, importe, método y
  estado; o REP con UUID, contraparte, fecha, forma de pago, facturas con su
  parcialidad e importe pagado). En un enlace único `conciliacion` repite ese
  objeto; en un reparto `conciliacion` es `null`, `reparto` es `true` y
  `conciliaciones` trae todos los documentos. El movimiento cuenta una sola vez
  en el resumen y en `conciliados_importe`.
- `sin_conciliar`: cada movimiento con sus `sugerencias`: objetivos sin
  conciliar de la misma dirección y moneda que coinciden en importe y fecha
  (`motivos: ["importe_y_fecha"]`) o cuya referencia o UUID aparece en la
  descripción o referencia del movimiento (`motivos: ["referencia"]`, con
  `coincide_importe` para saber si además el importe es igual). Un cargo con
  un centavo de diferencia no genera sugerencia por importe. También trae
  `repartos_sugeridos`: conjuntos de 2 o más documentos del mismo tercero,
  dirección, moneda y ventana de fechas cuya suma es exactamente el importe
  del movimiento. Para acotar la búsqueda se toman hasta 12 candidatos por
  tercero (los de fecha más cercana al movimiento) y se devuelven hasta 3
  conjuntos por movimiento; nunca se guardan solos.
- `rep_sin_respaldo`: REP cuya fecha de pago cae en el mes y que no tienen
  ningún movimiento conciliado; incluye `contraparte_rfc`, `direccion` y
  `movimientos_parecidos` (movimientos sin conciliar del mismo tipo, moneda e
  importe dentro de ±15 días del mes, hasta 5).
- `facturas_pue_sin_respaldo`: facturas PUE del mes sin movimiento conciliado,
  con `movimientos_parecidos`. Es una señal para revisar, no un error: la
  factura pudo pagarse en efectivo, con tarjeta, desde otra cuenta o banco que
  no se cargó. El reporte lo aclara en `nota_facturas_pue`.
- `estados`: extractos que tocan el mes con su `cuadre_saldo`, y
  `estados_con_diferencia_saldo`: IDs de los que traen `cuadra: false`.

## Enlace con el libro de IVA

El libro de IVA (`GET /api/v1/iva/libro`) sigue calculando igual el IVA
acreditable. Si un REP del periodo ya está conciliado contra un movimiento
bancario, cada fila de pago PPD trae `pago.respaldo_bancario`:

```json
{
  "conciliado": true,
  "origen": "automatica",
  "movimiento_id": "…",
  "fecha_movimiento": "2026-11-25",
  "tipo_movimiento": "cargo",
  "importe_movimiento": "10000.00",
  "moneda": "MXN",
  "banco": "BBVA",
  "cuenta_nombre": "Operativa",
  "cuenta": "0123456789",
  "referencia": "88888888",
  "descripcion": "PAGO PARCIALIDAD NDI",
  "conciliado_en": "…"
}
```

Sin enlace, `respaldo_bancario` es `null`. El `cuadre` agrega
`ppd_pagos_con_respaldo_bancario` y `ppd_pagos_sin_respaldo_bancario`. El
respaldo bancario no modifica el IVA acreditable: es evidencia para el
fiscalista y para el auditor. Un REP del mes sin enlace aparece a la vez en
`rep_sin_respaldo` del reporte bancario.

## Ejemplo de uso

```bash
# 1. Alta de la cuenta (administrador o fiscalista)
curl -X POST http://127.0.0.1:8080/api/v1/banco/cuentas \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"banco":"BBVA","nombre":"Operativa","cuenta":"0123456789","moneda":"MXN"}'

# 2. Vista previa: movimientos detectados, columnas y cuadre de saldo
curl -X POST http://127.0.0.1:8080/api/v1/banco/estados/analizar \
  -H "Authorization: Bearer $TOKEN" -F "archivo=@ESTADO_NOV.csv" -F "cuenta_id=$CUENTA_ID"

# 3. Importar: guarda y concilia lo exacto; lo dudoso queda como sugerencia
curl -X POST http://127.0.0.1:8080/api/v1/banco/estados \
  -H "Authorization: Bearer $TOKEN" -F "archivo=@ESTADO_NOV.csv" -F "cuenta_id=$CUENTA_ID"

# 4. Reporte del mes
curl "http://127.0.0.1:8080/api/v1/banco/conciliacion?anio=2026&mes=11" -H "Authorization: Bearer $TOKEN"
```

## Bitácora

Las acciones de escritura quedan en la bitácora firmada:
`banco_cuenta_creada`, `banco_mapeo_guardado`, `banco_estado_importado`,
`banco_conciliacion_automatica`, `banco_conciliacion_manual`,
`banco_reparto_manual` y `banco_conciliacion_eliminada`.

## Limitaciones de esta rebanada

- Los estados de cuenta en PDF solo se leen si tienen capa de texto y una
  tabla con encabezados y columnas reconocibles; un PDF escaneado, con fuentes
  no interpretables o con la tabla como texto corrido se rechaza con
  explicación. No hay OCR.
- El reparto 1:N es manual y solo con suma exacta al centavo. No se reparten
  movimientos con diferencia (aunque sea de un centavo), no se sugiere un
  reparto que mezcle terceros distintos y la búsqueda de sugerencias se acota a
  12 candidatos por tercero. El reparto de un movimiento que pague varias
  facturas más un REP también funciona si la suma cuadra.
- No se concilian facturas PPD contra el cargo del banco sin su REP, ni
  facturas en moneda distinta a la de la cuenta. Tampoco se convierten monedas.
- El mapeo de columnas se guarda por cuenta; no hay plantillas por banco
  compartidas entre cuentas.
- La coincidencia automática no usa el texto de la referencia para enlazar,
  solo para sugerir; la referencia sirve como pista en el reporte.
- La interfaz de escritorio incluye pantalla de banco con cuentas, importación
  Excel/CSV/PDF con texto, mapeo de columnas por cuenta, reporte, conciliación
  automática, sugerencias, conciliación manual y reparto 1:N (sugerido o
  escrito a mano); los movimientos conciliados muestran la comparación lado a
  lado con su veredicto de importe, moneda, dirección, fecha, diferencia y
  origen. El cruce bancario no genera pólizas: eso vive en la app Contabilidad
  CFDI. El PDF escaneado sin capa de texto sigue sin soportarse.
- Un extracto importado no se borra ni se recalcula su cuadre desde la API.
- Las claves del SAT de la factura (uso de CFDI, exportación, regímenes y
  nombre del receptor) y de cada concepto (clave de unidad y objeto de impuesto)
  se guardan desde la migración `038_banco_sat_detalle.sql`; las facturas
  importadas antes de esa migración las muestran vacías («—») hasta reimportar
  su XML. Los REP no traen uso de CFDI ni regímenes.
- El catálogo de la mesa manual pagina de 100 en 100 en la interfaz (máximo 500
  por solicitud del API); la búsqueda y los filtros se resuelven en el servidor.

## Pruebas y migración

- Migraciones: `db/migraciones/015_banco.sql` (tablas `cuentas_bancarias`,
  `extractos_bancarios`, `movimientos_bancarios`, `conciliaciones_bancarias`,
  todas con RLS forzado por empresa), `db/migraciones/019_banco_reparto.sql`
  (permite varios enlaces por movimiento con unicidad por movimiento y
  objetivo, para el reparto 1:N) y `db/migraciones/038_banco_sat_detalle.sql`
  (nombre del receptor, uso de CFDI, exportación, regímenes y claves de unidad
  y objeto de impuesto de los conceptos para la conciliación manual).
- Código: `engine/estado_bancario.py` (lectura y cuadre de saldos, sin base),
  `engine/pdf_bancario.py` (tabla bancaria en PDF con capa de texto),
  `engine/banco.py` (persistencia, coincidencia, reparto, reporte y catálogo
  para la mesa manual), `engine/catalogos_sat.py` (claves y descripciones del
  SAT), `engine/api_banco.py` (endpoints) y el respaldo bancario en
  `engine/iva.py`.
- Pruebas: `python engine/pruebas_banco.py` (unitarias y de integración con
  PostgreSQL, API y los XML/REP de ejemplo, incluidos lectura de PDF bancario
  con cuadre, rechazo de PDF sin texto o sin columnas, reparto 1:N con suma
  exacta, rechazos, desconciliación de todos los enlaces, catálogo de
  documentos con claves del SAT, filtros de disponibles/dirección y buscador
  del estado de cuenta por descripción, referencia e importe).

## Conciliación bancaria en Contabilidad (solo lectura, sin migración)

Contabilidad no copia datos bancarios ni tiene tablas de banco propias: la
fuente sigue siendo `banco.reporte_conciliacion` en Auditoría. Esta lectura no
crea pólizas de banco y no influye en IVA, cierre, foto, hash, resultados ni
pólizas contables. No requiere migración. El reporte de Auditoría se optimizó
solo en rendimiento (agrupa candidatos por dirección/moneda/importe, acota los
grupos de reparto por fecha e importe y comprueba por mitades si la suma es
alcanzable antes de enumerar combinaciones), conservando la misma salida JSON,
el mismo orden y las mismas reglas de conciliación.

### Rutas del puente

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/puente/banco/conciliacion?anio=&mes=` | token de enlace de Auditoría (`Authorization: Bearer`) | Devuelve `servicio`, `empresa`, `periodo`, `generado_en` y `reporte` de `banco.reporte_conciliacion`, ya saneado. Solo se monta en Auditoría. |
| `GET /api/v1/contabilidad/banco/conciliacion?anio=&mes=` | cualquier sesión de la empresa en Contabilidad | Consulta la ruta anterior con la conexión cifrada del puente y devuelve el reporte con `disponible: true`, o `503` con `disponible: false` y `motivo`. |
| `POST /api/v1/contabilidad/banco/conciliacion/exportacion` | administrador, fiscalista o auditor en Contabilidad | Registra una descarga del CSV de Banco (`exportacion_csv`, hoja `banco_conciliacion`, periodo, filtros de catálogo, filas y columnas) antes de que la pantalla genere el archivo; el capturista recibe 403. La bitácora no guarda RFC, nombres, UUID, número de cuenta ni búsqueda libre. Si el registro falla, la pantalla no descarga. |

- **Saneo en Auditoría:** todas las cuentas salen como `****` + últimos 4
  dígitos, nunca `clabe` ni su valor; el reemplazo cubre también descripciones,
  referencias, nombres de archivo, `filas_ignoradas`, sugerencias de
  `sin_conciliar` y `movimientos_parecidos` de facturas/REP sin respaldo. El
  texto libre se limpia primero con las cuentas/CLABE conocidas de la empresa
  por reemplazo exacto y después oculta toda secuencia de 10 o más dígitos,
  aunque venga agrupada con espacios o guiones o pegada a una etiqueta
  (`CTA0123456789`, `CLABE...`, `TRAB...`), dejando solo `****` y los últimos
  4. Un número de 10+ dígitos sin letras en texto libre se oculta siempre,
  aunque pudiera ser folio o clave numérica; los folios de 9 o menos dígitos
  siguen visibles. Se conservan sin alterar los UUID con formato
  8-4-4-4-12, las fechas ISO, los campos de importe o fecha, las claves de
  rastreo SPEI alfanuméricas y las que vienen en su campo propio
  (`clave_rastreo`). El token de enlace no se imprime ni viaja en la respuesta.
- **Solo lectura y sin transacción durante la espera:** Contabilidad abre dos
  lecturas cortas (empresa/conexión antes, facturas locales/estado de cierre
  después) y las cierra antes y después de llamar a Auditoría. La llamada usa
  un tiempo límite corto (`TIMEOUT_SEGUNDOS = 6.0`). En Contabilidad solo se
  ejecutan `SELECT`: no guarda copia del banco ni modifica la conexión; en
  Auditoría la única escritura es `usado_en` del token de enlace.
- **Validación de la respuesta:** se exige sobre `servicio: auditoria`,
  empresa con el mismo RFC, periodo del mes solicitado (año, mes, desde y
  hasta), `generado_en` ISO válido y reporte con `periodo`, `cuentas`,
  `resumen` por moneda, `conciliados`, `sin_conciliar`,
  `rep_sin_respaldo`, `facturas_pue_sin_respaldo`, `estados` y
  `estados_con_diferencia_saldo`. Una respuesta de otra empresa u otro periodo,
  o malformada, se rechaza con motivo.
- **No disponible:** si no hay conexión activa, el token es ilegible/revocado o
  rechazado, Auditoría está caída, la versión anterior no tiene la ruta (404),
  la respuesta es inválida o Auditoría tarda más que el tiempo límite,
  Contabilidad responde `503` con `disponible: false`, `motivo`, `detail` y el
  periodo; nunca un reporte con ceros ni listas vacías. Cuando se agota el
  tiempo, el motivo dice que Auditoría tardó demasiado en responder y no que no
  se pudo conectar.
- **Mes sin estados:** si `estados` viene vacío, el reporte sigue disponible
  (`disponible: true`, movimientos 0) y la pantalla lo distingue como «Sin
  estados cargados»; no lo presenta como «Todo conciliado».
- **Comparación «En Contabilidad» por factura enlazada:** para cada enlace
  directo a factura en `conciliados`, Contabilidad busca su UUID en sus propias
  `facturas` y agrega `en_contabilidad`:
  - `coincide` / `Está`: existe vigente con el mismo total y moneda al centavo.
  - `no_existe` / `No está`: no existe en Contabilidad.
  - `cancelada` / `Cancelada`: existe con estatus cancelado.
  - `importe_distinto` / `Importe distinto`: total o moneda distinto (el
    detalle muestra ambos importes); una diferencia de 0.01 ya avisa.
  Es solo un aviso de lectura; no modifica facturas ni la conciliación. Los
  enlaces a REP dejan `en_contabilidad: null` y la pantalla indica «No aplica
  (REP)». La comparación de UUID ignora mayúsculas/minúsculas.
- **Descarga CSV desde la pantalla de Contabilidad (D-1, 26-dic-2026):** por
  decisión de Ángel, «Descargar CSV» sigue la regla de permisos y registro de
  H4-F4: solo administrador, fiscalista y auditor; el capturista ve el botón
  deshabilitado y el registro responde 403. La pantalla arma el archivo con las
  filas y filtros visibles (textos con `=`, `+`, `-`, `@` o tabulador
  neutralizados y los importes numéricos intactos), pero primero llama a
  `POST /api/v1/contabilidad/banco/conciliacion/exportacion`; si esa llamada
  falla no se entrega archivo y se muestra el error. El nombre
  `conciliacion_banco_AAAA_MM.csv` y la bitácora no llevan RFC, nombres, UUID
  ni cuenta. «Copiar plantilla» de Conciliación manual queda expresamente sin
  esa restricción.
- **Mes cerrado:** la respuesta trae `mes_cerrado: true` y `aviso_cierre`
  indicando que el banco es información actual de Auditoría y no forma parte de
  la foto ni del hash del cierre.

### Pruebas

- `engine/pruebas_banco_contabilidad.py` (sin red ni base): sanitización de
  cuenta/CLABE, enmascarado de 10+ dígitos con espacios, guiones o etiquetas
  pegadas, conservación de UUID, fechas ISO, importes, 9 dígitos y claves de
  rastreo, sobre, validación, estados `En Contabilidad`, orquestación sin
  conexión abierta durante la espera, uso real de
  `boveda.descifrar_secreto` sin inyectar `descifrar`, mensaje de tiempo agotado,
  solo `SELECT` y medición local de 5,000 movimientos sintéticos.
- `engine/pruebas_banco_rendimiento.py` (sin PostgreSQL): compara el JSON del
  reporte contra la salida de referencia de `da5808e` en un caso con importes
  repetidos, sugerencias, repartos, parecidos, enlace y multi-moneda, y exige
  menos de 3 s para 1,000 movimientos ambiguos, 5,000 sin sugerencias y 5,000
  de un mismo tercero con importes distintos (el caso que antes recorría todas
  las combinaciones).
- `engine/pruebas_puente.py`: ruta de servicio y endpoint de Contabilidad,
  autenticación, token revocado, saneo en ambos GET (números de terceros y
  conservación de UUID, 9 dígitos, fechas y claves de rastreo), comparación al
  centavo por moneda, reparto de 3 facturas, estados con diferencia de saldo,
  mes cerrado, mes sin estados, sin escrituras en Contabilidad y los cinco
  casos de «no disponible».
- `escritorio/e2e/contabilidad.spec.ts`: pantalla Banco en Contabilidad a 1280
  y 430 px, estados, filtros, CSV sin fórmulas ejecutables, textos libres sin
  números completos (en pantalla y CSV) con últimos 4, UUID, 9 dígitos y claves
  de rastreo visibles, selector de mes exacto y estados no disponibles / sin
  estados.
