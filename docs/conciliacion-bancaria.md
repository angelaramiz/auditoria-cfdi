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
| `GET /api/v1/banco/movimientos` | cualquier sesión de la empresa | Lista movimientos con filtros `cuenta_id`, `desde`, `hasta`, `estado`, `limite`, `offset` |
| `GET /api/v1/banco/conciliacion` | cualquier sesión de la empresa | Reporte del mes: conciliados, sin conciliar, sugerencias y documentos sin respaldo |
| `POST /api/v1/banco/conciliacion/automatica` | administrador, fiscalista | Vuelve a correr la coincidencia exacta sobre lo que sigue sin conciliar |
| `POST /api/v1/banco/movimientos/{movimiento_id}/conciliar` | administrador, fiscalista | Enlaza a mano un movimiento con una factura PUE o un REP |
| `POST /api/v1/banco/movimientos/{movimiento_id}/repartir` | administrador, fiscalista | Reparte un movimiento entre dos o más documentos (factura PUE o REP) si la suma cuadra al centavo |
| `DELETE /api/v1/banco/movimientos/{movimiento_id}/conciliar` | administrador, fiscalista | Quita el enlace o todos los enlaces del reparto |

La app de escritorio incluye una pantalla de banco con cuentas, importación de
estados Excel/CSV, reporte del mes, conciliación automática, sugerencias,
reparto 1:N guiado o manual y una hoja de cálculo con el detalle de la
conciliación (una fila por enlace movimiento-documento y una por movimiento sin
conciliar, con diferencia, coincidencia, ventana de fecha y sugerencias; ver
[escritorio-modulos.md](escritorio-modulos.md)).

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

## Pruebas y migración

- Migraciones: `db/migraciones/015_banco.sql` (tablas `cuentas_bancarias`,
  `extractos_bancarios`, `movimientos_bancarios`, `conciliaciones_bancarias`,
  todas con RLS forzado por empresa) y `db/migraciones/019_banco_reparto.sql`
  (permite varios enlaces por movimiento con unicidad por movimiento y
  objetivo, para el reparto 1:N).
- Código: `engine/estado_bancario.py` (lectura y cuadre de saldos, sin base),
  `engine/pdf_bancario.py` (tabla bancaria en PDF con capa de texto),
  `engine/banco.py` (persistencia, coincidencia, reparto y reporte),
  `engine/api_banco.py` (endpoints) y el respaldo bancario en `engine/iva.py`.
- Pruebas: `python engine/pruebas_banco.py` (unitarias y de integración con
  PostgreSQL, API y los XML/REP de ejemplo, incluidos lectura de PDF bancario
  con cuadre, rechazo de PDF sin texto o sin columnas, reparto 1:N con suma
  exacta, rechazos y desconciliación de todos los enlaces).
