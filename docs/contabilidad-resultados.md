# Contabilidad, resultados y alertas (M8)

Clasifica las facturas del mes en el catálogo de cuentas de la empresa, arma el
estado de resultados con detalle hasta factura y concepto, resuelve las dudas
en una cola para el fiscalista, exporta pólizas y balanza, y levanta alertas
fiscales con evidencia. Todo con aritmética exacta en centavos y aislamiento por
empresa con RLS de PostgreSQL.

La regla de siempre: las reglas clasifican; cuando no alcanzan o se contradicen,
el renglón queda pendiente con su pregunta. El sistema nunca adivina una cuenta.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/contabilidad/cuentas` | cualquier sesión de la empresa | Lista el catálogo de cuentas |
| `POST /api/v1/contabilidad/cuentas` | administrador, fiscalista | Crea una cuenta (código, nombre, tipo, deducible, contexto, presupuesto mensual) |
| `PUT /api/v1/contabilidad/cuentas/{cuenta_id}` | administrador, fiscalista | Edita una cuenta; también la desactiva con `activa: false` |
| `POST /api/v1/contabilidad/cuentas/iniciales` | administrador, fiscalista | Carga las cuentas sugeridas que falten (idempotente por código) |
| `GET /api/v1/contabilidad/reglas` | cualquier sesión de la empresa | Lista reglas; acepta `ambito` y `cuenta_id` |
| `POST /api/v1/contabilidad/reglas` | administrador, fiscalista | Crea una regla de clasificación |
| `PUT /api/v1/contabilidad/reglas/{regla_id}` | administrador, fiscalista | Edita una regla (patrón, cuenta, prioridad, activa, nota) |
| `DELETE /api/v1/contabilidad/reglas/{regla_id}` | administrador, fiscalista | Borra una regla |
| `GET /api/v1/contabilidad/parametros` | cualquier sesión de la empresa | Parámetros de alertas vigentes (guardados o por defecto) |
| `PUT /api/v1/contabilidad/parametros` | administrador, fiscalista | Guarda cambios parciales de los parámetros de alertas |
| `GET /api/v1/contabilidad/vigilancia` | cualquier sesión de la empresa | Lista proveedores en la lista interna de vigilancia |
| `POST /api/v1/contabilidad/vigilancia` | administrador, fiscalista | Agrega un RFC con motivo y fuente |
| `DELETE /api/v1/contabilidad/vigilancia/{rfc}` | administrador, fiscalista | Quita un RFC de la lista |
| `POST /api/v1/contabilidad/periodos/{anio}/{mes}/preparar` | administrador, fiscalista | Sincroniza la cola de dudas del mes con facturas, reglas y respuestas actuales |
| `GET /api/v1/contabilidad/contextos-gastos?anio=…&mes=…` | cualquier sesión de la empresa | Lista las facturas con gasto de vehículo y su contexto por factura (unidad, placas, uso, kilometraje, responsable) |
| `PUT /api/v1/contabilidad/contextos-gastos/{factura_uuid}` | administrador, fiscalista | Guarda o actualiza el contexto de vehículo de una factura concreta |
| `GET /api/v1/contabilidad/preguntas` | cualquier sesión de la empresa | Lista preguntas; filtros `estado` (`abierta` por omisión, `respondida`, `cerrada`, `todas`), `tipo` (`clasificacion`, `contexto`, `duplicado`), `anio`, `mes` |
| `POST /api/v1/contabilidad/preguntas/{pregunta_id}/responder` | administrador, fiscalista | Responde una pregunta abierta de clasificación, de contexto o de posible duplicado |
| `PUT /api/v1/contabilidad/clasificaciones` | administrador, fiscalista | Fija a mano la cuenta y justificación de un renglón de una factura, con regla recordada opcional |
| `DELETE /api/v1/contabilidad/clasificaciones?factura_uuid=…&item_clave=…` | administrador, fiscalista | Borra la clasificación manual de un renglón |
| `GET /api/v1/contabilidad/estado-resultados?anio=…&mes=…` | cualquier sesión de la empresa | Estado de resultados del mes con detalle, pendientes, cuadre y contexto |
| `GET /api/v1/contabilidad/exportacion?anio=…&mes=…&tipo=polizas\|balanza&formato=csv\|json\|xlsx` | administrador, fiscalista o auditor para CSV/XLSX; cualquier sesión para JSON | Descarga pólizas o balanza de cuentas de resultados; CSV y Excel quedan en bitácora. El capturista conserva la lectura JSON de pólizas para la pantalla de solo lectura. |
| `GET /api/v1/contabilidad/alertas?anio=…&mes=…` | cualquier sesión de la empresa | Alertas fiscales del mes con evidencia y resumen |
| `GET /api/v1/contabilidad/banco/conciliacion?anio=…&mes=…` | cualquier sesión de la empresa | Consulta de solo lectura de la conciliación bancaria calculada en Auditoría, con estados «En Contabilidad» por factura enlazada. No copia datos bancarios ni escribe en la base; responde `503` con `disponible: false` y motivo si Auditoría no está disponible. |
| `POST /api/v1/contabilidad/banco/conciliacion/exportacion` | administrador, fiscalista o auditor | Registra en bitácora (`exportacion_csv`, hoja `banco_conciliacion`) cada descarga del CSV de Banco antes de que la app genere el archivo; el capturista recibe 403. No guarda RFC, nombres, UUID, cuenta ni búsqueda libre. |

Los errores de negocio responden `400` con el motivo en español; un recurso
inexistente o de otra empresa responde `404`; un duplicado o una pregunta ya
cerrada responde `409`; un rol sin permiso de escritura responde `403`.

## Catálogo de cuentas

Cada cuenta tiene `codigo` (se guarda en mayúsculas, de 1 a 20 caracteres:
letras, números, punto, guion o guion bajo), `nombre`, `tipo`
(`ingreso`, `costo` o `gasto`), `deducible` (solo aplica a costos y gastos),
`contexto` (`vehiculo` o `null`, solo en costos y gastos), `presupuesto_mensual`
(solo costos y gastos; `null` si no hay), `activa` y fechas de creación y
actualización.

- **Cuentas sugeridas** (`POST /api/v1/contabilidad/cuentas/iniciales`): crea las
  que falten por código, sin tocar las existentes. El catálogo base es:

| Código | Nombre | Tipo | Nota |
|---|---|---|---|
| `401-001` | Ventas y servicios | ingreso | |
| `402-001` | Otros ingresos por servicios | ingreso | |
| `501-001` | Costo de ventas y servicios | costo | |
| `601-001` | Desarrollo de software | gasto | |
| `602-001` | Equipo de cómputo | gasto | |
| `603-001` | Consumibles de cómputo | gasto | |
| `604-001` | Servicios profesionales | gasto | |
| `605-001` | Mensajería y paquetería | gasto | |
| `606-001` | Viajes y viáticos | gasto | |
| `607-001` | Alimentación | gasto | |
| `608-001` | Gasolina y combustible | gasto | `contexto: "vehiculo"` |
| `609-001` | Gastos no deducibles | gasto | `deducible: false` |

- Una cuenta de ingreso no puede marcarse como no deducible ni llevar contexto o
  presupuesto. Un presupuesto negativo se rechaza.
- Cambiar el `tipo` de una cuenta que ya tiene reglas o clasificaciones manuales
  responde `409`: hay que crear otra cuenta para el nuevo tipo.
- No hay borrado de cuentas: se desactivan con `PUT` (`{"activa": false}`). Una
  cuenta inactiva no se puede usar en reglas nuevas ni en respuestas, y sus
  reglas dejan de aplicarse (los renglones vuelven a la cola como pendientes).

## Reglas contables

Una regla asigna una cuenta a los renglones de un ámbito:

| Campo | Valores | Cómo compara |
|---|---|---|
| `ambito` | `emitida` (ingresos) o `recibida` (costos y gastos) | Solo aplica a facturas de ese ámbito |
| `tipo` | `clave_prod_serv`, `descripcion` o `rfc_contraparte` | Clave exacta normalizada; texto contenido en la descripción normalizada (sin acentos, minúsculas); RFC exacto normalizado |
| `patron` | texto de 1 a 120 caracteres | Se guarda visible y normalizado; el duplicado se detecta por el normalizado |
| `cuenta_id` | cuenta activa de la empresa | `emitida` exige cuenta de ingreso; `recibida` exige costo o gasto |
| `prioridad` | entero de 0 a 1000 (por omisión 100) | Gana la prioridad más alta entre las reglas que coinciden |
| `activa` | booleano | Una regla inactiva no participa |
| `nota` | texto opcional | Explicación para el despacho |

- **Duplicados:** no puede haber dos reglas con el mismo `ambito`, `tipo` y
  `patron_normalizado`; el intento responde `409` y sugiere editar o desactivar
  la existente, o distinguirlas con prioridad.
- **Empate = duda:** si en la prioridad máxima coinciden reglas de cuentas
  distintas, el renglón queda pendiente con motivo `regla_ambigua` y la lista de
  opciones (cuenta y reglas que la originan). Si todas las reglas empatadas
  apuntan a la misma cuenta, el renglón se clasifica.
- **Contraparte:** en una factura recibida el RFC de la contraparte es el
  emisor (proveedor); en una emitida es el receptor (cliente).
- Subir la prioridad de una regla y volver a preparar el periodo cierra solas las
  preguntas ambiguas que esa regla ya resuelve (`cierre_motivo: "regla"`).

## Renglones del mes y estado de resultados

Qué entra al mes (`GET /api/v1/contabilidad/estado-resultados?anio=…&mes=…`):

- Facturas emitidas y recibidas de tipo `I` o `E`, vigentes (`estatus_sat` no
  cancelada) y con fecha de emisión dentro del mes, en moneda `MXN`. Las de otra
  moneda no se convierten: se listan en `excluidas` con su motivo.
- Cada **concepto** aporta un renglón con su `importe` como base contable (sin
  IVA). Las notas de crédito (tipo `E`) llevan `signo: -1`: restan en la cuenta
  donde caiga su concepto.
- Una factura **sin conceptos** aporta un renglón de cabecera (`item_clave:
  "cabecera"`, `origen_item: "cabecera"`, descripción «Cabecera sin conceptos»)
  por su base declarada (`subtotal - descuento`).
- Si la suma de conceptos **no coincide** con la cabecera, la diferencia entra
  como renglón `item_clave: "ajuste"`, `origen_item: "ajuste"`, para que la suma
  de renglones siempre cuadre contra la factura.
- Cada renglón se identifica por `factura_uuid` + `item_clave` (el id del
  concepto, `cabecera` o `ajuste`). La clasificación manual se guarda sobre esa
  pareja.

### Clasificación de cada renglón

1. Si existe una **clasificación manual** para el renglón, esa manda siempre,
   con su justificación y la pregunta que la originó.
2. Si no, se evalúan las reglas activas del ámbito cuya cuenta siga activa. Gana
   la prioridad máxima. Si hay empate entre cuentas distintas, el renglón queda
   pendiente (`regla_ambigua`) con sus opciones.
3. Sin reglas que coincidan, queda pendiente (`sin_regla`).

### Forma de la respuesta

```json
{
  "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30",
              "empresa_rfc": "GHA180912Q34", "empresa_nombre": "Receptora GHA"},
  "estado": "completo",
  "completo": true,
  "catalogo": {"cuentas": 14, "activas": 13},
  "ingresos": {"cuentas": [], "total": "0.00"},
  "costos": {"cuentas": ["…"], "total": "1000.00"},
  "gastos": {"cuentas": ["…"], "total": "38960.00"},
  "utilidad_bruta": "-1000.00",
  "utilidad_operativa": "-39960.00",
  "resultado": "-39960.00",
  "pendientes": {"importe": "0.00", "emitidas_importe": "0.00", "recibidas_importe": "0.00", "filas": []},
  "cuadre": {
    "base_total": "39960.00", "base_clasificada": "39960.00", "base_sin_clasificar": "0.00",
    "base_facturas": "39960.00", "diferencia_vs_facturas": "0.00", "cuadra": true,
    "facturas_incluidas": 10, "facturas_excluidas": 1
  },
  "excluidas": [{"factura_uuid": "…", "fecha": "2026-11-23", "tipo": "I", "moneda": "USD",
                 "motivo": "moneda extranjera (USD); el estado solo procesa MXN"}],
  "conteos": {"items": 10, "clasificados": 10, "por_regla": 8, "manuales": 2, "pendientes": 0},
  "contexto_vehiculo": {"pregunta_id": "…", "estado": "respondida",
                        "respuesta": {"unidad": "Unidad 04", "placas": "ABC-123-D", "uso": "Reparto de mercancías",
                                      "responsable": "Juan Pérez", "nota": ""},
                        "respondida_en": "…"},
  "estado_clasificacion": {
    "completo": true, "cola_en_cero": true, "pendientes": 0, "por_regla": 8, "manuales": 2,
    "preguntas_abiertas": 0, "preguntas_abiertas_clasificacion": 0, "preguntas_abiertas_contexto": 0
  }
}
```

- **Cuentas del estado:** cada elemento de `ingresos.cuentas`, `costos.cuentas` y
  `gastos.cuentas` trae `cuenta_id`, `codigo`, `nombre`, `tipo`, `deducible`,
  `contexto`, `presupuesto_mensual`, `importe`, `conceptos`, `facturas` y
  `filas` (el detalle). Solo aparecen las cuentas con movimiento en el mes,
  ordenadas por código.
- **Detalle (`filas`):** cada fila trae `factura_uuid`, `tipo_cfdi`, `fecha`,
  `ambito`, `rfc_contraparte`, `nombre_contraparte`, `concepto_id`,
  `item_clave`, `origen_item` (`concepto`, `cabecera` o `ajuste`),
  `clave_prod_serv`, `descripcion`, `signo`, `importe` (con signo),
  `origen_clasificacion` (`regla` o `manual`), `regla` (`id`, `tipo`, `patron`,
  `prioridad`; `null` si es manual), `justificacion` y `pregunta_id`. Así
  cualquier línea del estado se explica al CEO o al auditor hasta la factura, el
  concepto, la regla o la respuesta firmada.
- **Pendientes (`pendientes.filas`):** los renglones sin cuenta todavía, con su
  `importe` con signo, `motivo` (`sin_regla` o `regla_ambigua`), `opciones`,
  `clave_pregunta` y `pregunta_id` si ya existe una pregunta abierta. Sus
  importes no se reparten a ciegas: se muestran aparte, separados en emitidas y
  recibidas.
- **Resultado:** `utilidad_bruta = ingresos - costos`; `utilidad_operativa =
  utilidad_bruta - gastos`; `resultado` es igual a la utilidad operativa. Las
  cifras incluyen solo lo clasificado: mientras `completo` sea `false`, el
  estado es un borrador y hay importes pendientes fuera del resultado.
- **Cuadre:** `base_clasificada + base_sin_clasificar = base_total`;
  `base_facturas` es la suma de bases declaradas (`subtotal - descuento`, con
  signo para notas de crédito); `cuadra` exige ambas igualdades al centavo.
- **Estado de la cola:** `completo` (sin renglones pendientes) y `cola_en_cero`
  (sin pendientes y sin preguntas abiertas de ningún tipo).

## Cola de dudas para el fiscalista

`POST /api/v1/contabilidad/periodos/{anio}/{mes}/preparar` sincroniza la cola con
lo que hay en la base en ese momento y devuelve el resumen del cambio, las
preguntas abiertas y si la cola quedó en cero:

```json
{
  "periodo": {"anio": 2026, "mes": 11, "desde": "2026-11-01", "hasta": "2026-11-30",
              "empresa_rfc": "GHA180912Q34", "empresa_nombre": "Receptora GHA"},
  "resumen": {"creadas": 6, "actualizadas": 0, "reabiertas": 0, "cerradas": 0},
  "pendientes": 5,
  "preguntas_abiertas": ["…"],
  "cola_en_cero": false
}
```

- **Preguntas de clasificación:** una por cada renglón pendiente, con clave
  `clasificacion:<factura_uuid>:<item_clave>`. Guardan la foto del renglón
  (factura, ámbito, contraparte, clave, descripción, importe, signo), el motivo,
  las opciones si hay reglas en conflicto y un texto legible. Al preparar de
  nuevo se refrescan las abiertas; las cerradas cuyo renglón volvió a quedar
  pendiente se reabren (`reabiertas`).
- **Cierre automático:** una pregunta abierta cuyo renglón ya no está pendiente
  se cierra con `cierre_motivo`: `regla` (una regla lo resuelve), `manual` (hay
  clasificación manual) o `no_aplica` (la factura ya no forma parte del estado).
  Una pregunta respondida se conserva como historial.
- **Pregunta de contexto de vehículo:** si el mes tiene renglones clasificados en
  cuentas con `contexto: "vehiculo"`, se crea (o refresca) una pregunta de tipo
  `contexto` con clave `contexto:vehiculo:<anio>:<mes>`, motivo `vehiculo`,
  importe total de esos renglones y el texto que pide unidad, placas y uso. Si
  ya no hay gastos de ese tipo y la pregunta sigue abierta, se cierra con
  `no_aplica`. Preparar el periodo no duplica preguntas: es idempotente. Esta
  pregunta mensual queda como resumen; el contexto operativo se captura por
  factura con `GET/PUT /api/v1/contabilidad/contextos-gastos` y la alerta de
  combustible exige el contexto completo de cada factura.
- **Pregunta de posible duplicado:** cuando hay dos o más facturas recibidas del
  mismo RFC, fecha, moneda, total e IVA con UUID distinto, se crea (o refresca)
  una pregunta de tipo `duplicado` con clave `duplicado:<hash>`, motivo
  `posible_duplicado`, opciones `gasto_distinto` y `duplicado` y la lista de
  UUID en el texto. Se responde con `{"decision": "gasto_distinto"|"duplicado",
  "motivo": "…"}`; `gasto_distinto` exige motivo. Es **no bloqueante**: no
  cuenta como pendiente de clasificación ni como pregunta de contexto, no
  impide cerrar el mes y **nunca excluye una factura automáticamente**. Si se
  responde `gasto_distinto` con motivo, la alerta se apaga; si se confirma
  `duplicado`, la alerta sube a `ALERTA` con evidencia para revisión manual.

Cada pregunta en `GET /api/v1/contabilidad/preguntas` trae `id`, `clave`, `tipo`
(`clasificacion`, `contexto` o `duplicado`), `estado` (`abierta`, `respondida`, `cerrada`),
`cierre_motivo`, `periodo_anio`, `periodo_mes`, `factura_uuid`, `item_clave`,
`ambito`, `rfc_contraparte`, `nombre_contraparte`, `clave_prod_serv`,
`descripcion`, `importe`, `signo`, `motivo`, `opciones`, `pregunta`, `respuesta`,
`respondida_en`, `creada_en` y `actualizado_en`.

### Responder una pregunta de clasificación

`POST /api/v1/contabilidad/preguntas/{id}/responder` con:

```json
{
  "cuenta_id": "…",
  "justificacion": "Refacciones para mantenimiento de equipo",
  "recordar": true,
  "regla": {"tipo": "clave_prod_serv", "patron": "99999999", "prioridad": 100}
}
```

- La cuenta debe estar activa y ser compatible con el ámbito (ingreso para
  emitidas; costo o gasto para recibidas).
- Responder guarda la clasificación manual del renglón (cuenta + justificación),
  marca la pregunta como `respondida` con la respuesta y devuelve
  `{"pregunta", "regla", "clasificacion"}`.
- **Regla recordada (`recordar: true`):** crea una regla en el mismo paso. Si no
  se envía `regla`, se deriva del renglón: `clave_prod_serv` con su clave si el
  concepto tiene una; si no, `descripcion` con su descripción completa; para una
  cabecera sin conceptos o un ajuste hay que indicar la regla explícita (si no,
  responde `400` y sugiere no recordar). Si la regla choca con una existente
  (mismo ámbito, tipo y patrón) responde `409` y **no se guarda nada** de esa
  respuesta: la pregunta sigue abierta y el renglón pendiente.
- Una vez respondida, volver a responder la misma pregunta da `409`.
- La regla recordada usa prioridad 100 salvo que se indique otra. Si al
  recordarla queda en empate con otra regla de cuenta distinta, los renglones
  afectados aparecerán como ambiguos en la siguiente preparación.

### Responder la pregunta de contexto de vehículo

```json
{
  "unidad": "Unidad 04",
  "placas": "ABC-123-D",
  "uso": "Reparto de mercancías",
  "responsable": "Juan Pérez",
  "nota": ""
}
```

`unidad`, `placas` y `uso` son obligatorios; las placas se guardan en mayúsculas
y `responsable` y `nota` son opcionales. La respuesta queda en la pregunta y en
`contexto_vehiculo` del estado del mes como resumen.

### Contexto de vehículo por factura

`GET /api/v1/contabilidad/contextos-gastos?anio=…&mes=…` devuelve `periodo` y
`contextos`: una fila por factura con gasto en cuentas `contexto: "vehiculo"`,
con `factura_uuid`, fecha, contraparte, cuenta(s), `importe`, `conceptos`,
`descripcion`, `contexto` (o `null`) y `completo` (unidad, placas y uso no
vacíos). `PUT /api/v1/contabilidad/contextos-gastos/{factura_uuid}` recibe
`unidad`, `placas`, `uso`, `kilometraje` opcional, `responsable` y `nota`
opcionales; valida el periodo abierto, que la factura tenga gasto de vehículo
en el mes y el rol administrador/fiscalista. Guarda por factura en
`contextos_gastos` (con RLS por empresa), actualiza en sitio si ya existía y
deja `contabilidad_contexto_factura_guardado` en la bitácora. Cada `PUT`
reemplaza el contexto completo de la factura: si se omite `kilometraje`, el
campo queda `null` y se borra un kilometraje previo.

La pregunta mensual de contexto se conserva como resumen, pero la alerta
`combustible_sin_contexto` solo se apaga cuando **todas** las facturas de
vehículo del mes tienen su contexto completo. Así tres facturas de gasolina
pueden quedar en dos unidades distintas (por ejemplo 2,100.00 en Unidad 04 y
900.00 en Unidad 07) sin atribuir todo el mes a un solo vehículo.

### Responder un posible duplicado

```json
{
  "decision": "gasto_distinto",
  "motivo": "Compras de dos sucursales distintas"
}
```

`decision` debe ser `gasto_distinto` o `duplicado`; `gasto_distinto` exige
`motivo`. La respuesta queda como evidencia en la pregunta y en la bitácora.
El sistema no elimina ni excluye facturas automáticamente: la alerta
`posible_duplicado` sigue mostrando ambos UUID y, al confirmar duplicado, queda
como `ALERTA` para revisión manual. Esta pregunta no cuenta en
`preguntas_abiertas` ni en `cola_en_cero` del estado de resultados.

### Clasificación manual directa y borrado

`PUT /api/v1/contabilidad/clasificaciones` con `factura_uuid`, `item_clave`,
`cuenta_id`, `justificacion` opcional, `recordar` y `regla` opcionales:

- Sirve para clasificar o corregir cualquier renglón sin esperar a que exista
  una pregunta abierta (por ejemplo, para mover un gasto a una cuenta no
  deducible y luego escribir su justificación).
- El renglón debe existir en la factura y la factura debe formar parte del
  estado (no cancelada y en MXN). La cuenta se valida igual que en una
  respuesta.
- Si hay una pregunta abierta de ese renglón, se marca respondida con origen
  `clasificacion_manual`. Si ya estaba respondida, se conserva su historial y se
  actualiza la clasificación manual.
- `DELETE /api/v1/contabilidad/clasificaciones?factura_uuid=…&item_clave=…`
  borra la clasificación manual; si la pregunta estaba respondida, vuelve a
  `abierta` y la siguiente preparación decide si la resuelve una regla o si
  sigue pendiente.

## Parámetros de alertas

`GET` y `PUT /api/v1/contabilidad/parametros` (el `PUT` acepta cambios
parciales). Sin fila guardada rigen los valores por defecto:

```json
{
  "hora_inicio": "08:00",
  "hora_fin": "18:00",
  "dias_laborales": [1, 2, 3, 4, 5],
  "factor_atipico": "3.00",
  "meses_historial": 6,
  "minimo_facturas_historial": 3,
  "origen": "defecto",
  "actualizado_en": null
}
```

- `dias_laborales` usa numeración ISO: 1 lunes a 7 domingo; se guarda ordenada y
  sin repetir. `hora_inicio` y `hora_fin` son `HH:MM` de 24 horas y la de inicio
  debe ser menor que la de fin. El rango es inclusivo en ambos extremos: una
  factura a las 18:00 con fin 18:00 está dentro del horario.
- `factor_atipico` va de 1 a 100 con dos decimales; `meses_historial` de 1 a 24;
  `minimo_facturas_historial` de 1 a 100.
- Tras guardar, `origen` es `guardado` y `actualizado_en` trae la fecha. Un
  `null` explícito se rechaza.

## Alertas fiscales

`GET /api/v1/contabilidad/alertas?anio=…&mes=…` devuelve `periodo`,
`parametros`, `resumen` (`total`, `por_tipo`, `por_gravedad`), `alertas`,
`contexto_vehiculo`, `facturas_sin_hora`, `estado_clasificacion` y una `nota`
que recuerda que son señales para revisar, no dictámenes. Cada alerta trae `id`,
`tipo`, `gravedad` (`ALERTA` o `REVISAR`), `titulo`, `mensaje`, `importe`,
`factura_uuid` (cuando aplica), `concepto_id`, `item_clave`, `evidencia` y
`sugerencia`. Se ordenan por gravedad, tipo, factura e id.

| Tipo | Gravedad | Cuándo se levanta | Evidencia principal |
|---|---|---|---|
| `no_deducible_sin_justificar` | `ALERTA` | Renglón clasificado en una cuenta con `deducible: false` cuya clasificación manual no tiene justificación escrita | Cuenta, factura, concepto e importe |
| `presupuesto_excedido` | `ALERTA` | El gasto neto del mes en una cuenta de costo o gasto supera su `presupuesto_mensual` (mayor que cero). Una alerta por cuenta; `importe` es el exceso | `importe_real`, `presupuesto_mensual`, `exceso`, conceptos |
| `proveedor_en_vigilancia` | `ALERTA` | Factura recibida (tipo I o E, vigente) de un RFC en la lista interna de vigilancia de la empresa. Una alerta por factura | RFC, nombre, motivo, fuente, fecha, tipo, total |
| `proveedor_rfc_generico` | `ALERTA` | Factura recibida cuyo emisor es `XAXX010101000` o `XEXX010101000` | RFC genérico, nombre, fecha, total |
| `combustible_sin_contexto` | `REVISAR` | Hay gastos en cuentas con contexto `vehiculo` y alguna factura no tiene contexto completo por factura (unidad, placas y uso). Una alerta agrupada; se apaga al completar todas las facturas | Conceptos pendientes, facturas, cuentas, filas y faltantes por factura |
| `posible_duplicado` | `REVISAR` / `ALERTA` | Dos o más facturas recibidas del mismo RFC, fecha, moneda, total e IVA con UUID distinto. `REVISAR` mientras no se responde; `ALERTA` si el fiscalista confirma duplicado. Es no bloqueante y no excluye ninguna factura | `facturas` con UUID, RFC, fecha, moneda, total e IVA; `clave`, `pregunta_id`, `decision` y `motivo` si existe |
| `fuera_de_horario` | `REVISAR` | Factura recibida (tipo I o E) cuya hora de emisión local del CFDI cae en un día no laboral o fuera de `[hora_inicio, hora_fin]`. Una alerta por factura | `fecha_hora`, día de la semana, hora, horario y días configurados, RFC y nombre del emisor |
| `consumo_atipico` | `REVISAR` | Factura recibida tipo I, vigente, cuyo total supera estrictamente `factor_atipico` por el promedio de las facturas previas del mismo emisor y misma moneda en los `meses_historial` anteriores al mes (desde el primer día del mes menos N meses hasta el día anterior al mes). Exige al menos `minimo_facturas_historial` facturas previas con suma positiva. La comparación es exacta: `total × n > factor × suma_histórica` | `promedio_historico`, `facturas_historial`, `suma_historica`, `factor_atipico`, `meses_historial`, RFC y nombre del emisor |

- **Horario:** la hora es la del atributo `Fecha` del CFDI (hora local del
  comprobante, sin conversión de zona). Las facturas sin hora (registros
  anteriores a esta rebanada) no generan alerta de horario y se cuentan en
  `facturas_sin_hora`. Al consultar parámetros por separado, `origen` indica si
  son los de defecto o los guardados.
- **No deducible:** basta escribir la justificación en la clasificación manual
  del renglón (vía `PUT /clasificaciones` o al responder) para que la alerta se
  apague; la justificación queda visible en el estado y en las pólizas.
- **Vigilancia:** la lista la alimenta la empresa (motivo y fuente); no se
  incluyen listas externas ni se descargan del SAT. Un RFC genérico se detecta
  automáticamente aunque no esté en la lista.
- **Consumo atípico:** es una comparación contra el historial propio de la
  empresa en la misma moneda; no mezcla pesos con dólares ni notas de crédito.
  Subir el factor o ampliar el historial cambia la sensibilidad de la alerta sin
  tocar las facturas.

## Exportación contable

`GET /api/v1/contabilidad/exportacion?anio=…&mes=…&tipo=polizas|balanza&formato=csv|json`

### Pólizas de resultados (`tipo=polizas`)

Una fila por renglón clasificado. Mientras haya dudas pendientes las pólizas
están **incompletas, no contabilizar**: el estado lo expone en
`polizas.etiqueta` y la exportación (pólizas y balanza) responde 409 con el
importe y número de pendientes; primero hay que responder la cola. Si ya no hay
pendientes, la exportación incluye una fila por renglón clasificado (sin
`SIN-CLASIFICAR`) y el estado expone `polizas.etiqueta` como
«clasificación completa (póliza de resultados, un solo lado)», con
`polizas.contabilizable: false` y `polizas.alcance:
"resultados_un_solo_lado"`: la clasificación está completa, pero la póliza de
resultados de un solo lado no es una póliza contable de doble entrada. Columnas:

`cuenta_codigo, cuenta_nombre, tipo_cuenta, fecha, tipo_cfdi, ambito,
factura_uuid, contraparte_rfc, contraparte_nombre, item_clave, clave_prod_serv,
descripcion, debe, haber, origen_clasificacion, regla, justificacion`

- Los importes de `debe` y `haber` son positivos; la naturaleza se decide por el
  tipo de cuenta y el signo del renglón: en resultados, costos y gastos nacen al
  debe y los ingresos al haber; las notas de crédito y los ajustes negativos
  invierten la naturaleza. Los pendientes usan el ámbito (emitida = ingreso,
  recibida = costo o gasto) para decidir su lado.
- En el borrador con pendientes, `generar_polizas` y la balanza listan los
  renglones sin clasificar con `SIN-CLASIFICAR` para mostrar qué falta; esa
  salida es intermedia y no se exporta ni se contabiliza (la API responde 409).
- Las pólizas terminadas son de resultados, de un solo lado por renglón: no
  incluyen asientos de IVA acreditable o pendiente de pago, retenciones ni
  proveedor, ni cuentas de balance. Por eso su debe y haber no tienen por qué
  ser iguales; la diferencia neta es el resultado del mes. Una póliza de doble
  entrada con esas cuentas requiere definir el catálogo y el criterio contable
  en otra entrega.
- `origen_clasificacion` es `regla`, `manual` o `sin_clasificar`. La columna
  `regla` resume la regla como `tipo:patron (prioridad N)`; la columna
  `justificacion` lleva la nota escrita del fiscalista. Así cada renglón de la
  póliza se puede auditar.

### Balanza de cuentas de resultados (`tipo=balanza`)

Una fila por cuenta con movimiento en el mes (más `SIN-CLASIFICAR` si hay
pendientes), en el orden del estado (ingresos, costos, gastos) y por código.
Columnas: `cuenta_codigo, cuenta_nombre, tipo_cuenta, debe, haber, saldo_deudor,
saldo_acreedor`. El saldo se calcula como `debe - haber`: positivo es deudor y
negativo acreedor.

Es una balanza de cuentas de resultados (ingresos, costos y gastos), no una
balanza de comprobación completa con cuentas de balance (bancos, clientes,
proveedores, impuestos por pagar). Los totales de debe y haber de estas pólizas
no tienen por qué ser iguales porque el registro es de un solo lado por
renglón; su diferencia neta es el resultado del mes.

### Formatos

- `formato=csv` (por omisión): descarga `text/csv; charset=utf-8` con BOM para
  Excel, comillas mínimas, saltos `\n` y nombre
  `polizas_AAAA_MM.csv` o `balanza_AAAA_MM.csv`. Con pendientes o sin cuadre
  contra facturas responde 409 y no descarga. Solo administrador, fiscalista y
  auditor pueden descargarlo; cada descarga queda en bitácora y los textos que
  empiezan con `=`, `+`, `-`, `@`, tabulador o retorno se neutralizan con
  apóstrofo, sin tocar los importes negativos.
- `formato=xlsx`: libro real con hojas «Pólizas» y «Balanza», importes
  numéricos, totales al centavo y textos de terceros como cadenas; el capturista
  recibe 403 y cada descarga se registra.
- `formato=json`: `{"tipo", "periodo", "completo", "polizas", "cola_en_cero", "cuadre",
  "columnas", "filas", "totales", "pendientes": {"importe", "filas"}}`. En
  pólizas, `totales` trae `filas`, `debe` y `haber`; en balanza, `cuentas`,
  `debe`, `haber`, `saldo_deudor` y `saldo_acreedor`.

## Bitácora

Las acciones de escritura quedan en la bitácora firmada:
`contabilidad_cuenta_creada`, `contabilidad_cuenta_editada`,
`contabilidad_catalogo_inicial`, `contabilidad_regla_creada`,
`contabilidad_regla_editada`, `contabilidad_regla_eliminada`,
`contabilidad_parametros_guardados`, `contabilidad_vigilancia_agregada`,
`contabilidad_vigilancia_eliminada`, `contabilidad_periodo_preparado`,
`contabilidad_pregunta_respondida`, `contabilidad_contexto_factura_guardado`,
`contabilidad_clasificacion_manual` y `contabilidad_clasificacion_eliminada`.

## Ejemplo de uso

```bash
# 1. Cargar el catálogo sugerido y crear una cuenta con presupuesto
curl -X POST http://127.0.0.1:8080/api/v1/contabilidad/cuentas/iniciales -H "Authorization: Bearer $TOKEN"
curl -X POST http://127.0.0.1:8080/api/v1/contabilidad/cuentas \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"codigo":"610-001","nombre":"Refacciones y consumibles","tipo":"gasto","presupuesto_mensual":"800.00"}'

# 2. Regla por clave de producto (las reglas se crean con la cuenta de la respuesta anterior)
curl -X POST http://127.0.0.1:8080/api/v1/contabilidad/reglas \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"ambito":"recibida","tipo":"clave_prod_serv","patron":"81111500","cuenta_id":"'"$CUENTA_SOFTWARE"'","prioridad":100}'

# 3. Preparar el mes, revisar la cola y el estado
curl -X POST http://127.0.0.1:8080/api/v1/contabilidad/periodos/2026/11/preparar -H "Authorization: Bearer $TOKEN"
curl "http://127.0.0.1:8080/api/v1/contabilidad/preguntas?estado=abierta&anio=2026&mes=11" -H "Authorization: Bearer $TOKEN"
curl "http://127.0.0.1:8080/api/v1/contabilidad/estado-resultados?anio=2026&mes=11" -H "Authorization: Bearer $TOKEN"

# 4. Responder una duda de clasificación recordando la regla
curl -X POST http://127.0.0.1:8080/api/v1/contabilidad/preguntas/$PREGUNTA_ID/responder \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"cuenta_id":"'"$CUENTA_REFACCIONES"'","justificacion":"Refacciones para mantenimiento","recordar":true}'

# 5. Exportar pólizas y consultar alertas
curl "http://127.0.0.1:8080/api/v1/contabilidad/exportacion?anio=2026&mes=11&tipo=polizas&formato=csv" -H "Authorization: Bearer $TOKEN" -o polizas.csv
curl "http://127.0.0.1:8080/api/v1/contabilidad/alertas?anio=2026&mes=11" -H "Authorization: Bearer $TOKEN"
```

## Limitaciones de esta rebanada

- La app de escritorio incluye pantallas de contabilidad: resultados, cola de
  dudas, alertas, pestaña **Pólizas del mes** con la póliza de resultados
  visible en la app (Debe, Haber, cuenta, contraparte, concepto, regla o
  justificación y totales, con filtros por origen y búsqueda), exportación CSV
  de pólizas y balanza, y pestaña de configuración con catálogo de cuentas,
  reglas, parámetros de alertas y vigilancia. Las cuentas y las reglas se
  crean, editan en sitio, activan o desactivan y (las reglas) eliminan; las
  cuentas no se borran desde la pantalla. No hay edición masiva.
- El estado de resultados es de cuentas de resultados (ingresos, costos y
  gastos). La póliza exportada por esta pantalla es de un solo lado por
  renglón y la balanza es de esas cuentas. Las pólizas de doble entrada de
  H7-F2 viven en `docs/polizas-contables.md` y en sus propios endpoints
  `/api/v1/contabilidad/polizas`; la conciliación bancaria vive en la app
  Auditoría CFDI y el traspaso de Banco en tránsito se completa en H7-F5.
- La exportación es CSV/JSON genérica y documentada; no genera todavía archivos
  propietarios de un despacho o ERP concretos (por ejemplo, pólizas XML de un
  sistema comercial).
- Las facturas en moneda distinta a MXN no se convierten ni entran al estado: se
  listan en `excluidas`. Las canceladas no entran. No se maneja el efecto de
  notas de crédito relacionadas con facturas de otro mes.
- La clasificación es determinista por reglas y respuestas manuales; la IA no
  propone cuentas en esta rebanada.
- El presupuesto es mensual por cuenta y se configura en la cuenta; no hay
  presupuestos por centro de costo, proyecto o periodo variable.
- La alerta de horario depende de la hora local del CFDI (`fecha_hora`). Las
  facturas guardadas antes de la migración `016_contabilidad.sql` no tienen ese
  dato: no se alertan y se cuentan en `facturas_sin_hora`. La carga desde XML
  guarda la hora desde esta rebanada.
- La lista de vigilancia es interna de la empresa; no se consultan listas
  externas ni el estatus del SAT en tiempo real. Las alertas son señales para
  revisar con evidencia, no determinaciones legales.
- El contexto de vehículo se captura por factura en `contextos_gastos` y no se
  comparte entre meses. La pregunta mensual queda como resumen; el contexto
  por factura exige unidad, placas y uso, y opcionalmente kilometraje,
  responsable y nota. No se valida contra el odómetro ni contra otro mes. Un
  `PUT` sin `kilometraje` borra el valor previo porque reemplaza el contexto
  completo de la factura.
- El detector de posibles duplicados es determinista y local (RFC, fecha,
  moneda, total e IVA exactos con UUID distinto); no consulta al SAT ni
  detecta por sí solo pagos duplicados o facturas semejantes con otro importe.
  No excluye facturas automáticamente: la exclusión o corrección es manual.
- La lista de vigilancia no tiene edición en sitio: se quita el RFC y se agrega
  de nuevo si cambia el motivo o la fuente.
- `preparar` y las escrituras no usan bloqueo optimista entre usuarios: la
  última respuesta a una pregunta gana porque la primera la deja respondida y
  las posteriores reciben `409`.

## App de escritorio

La app Electron incluye la pantalla `Contabilidad` con estado de resultados,
cuentas con movimiento, pólizas del mes visibles en la app, preparación del
periodo, contexto de vehículo por factura (con resumen por unidad), revisión de
posible duplicado no bloqueante, cola de preguntas para responder
(clasificación y contexto de vehículo) y alertas con evidencia. El estado de resultados, el detalle por
factura y concepto y las pólizas se muestran como hojas de cálculo
(`escritorio/src/HojaCalculo.tsx`): encabezado y numeración de fila fijos,
búsqueda, selección de celda con flechas, copia de la celda y **Copiar hoja** en
TSV para Excel. Ver [escritorio-modulos.md](escritorio-modulos.md).

## Pruebas y migración

- Migración: `db/migraciones/016_contabilidad.sql` (tablas `cuentas_contables`,
  `reglas_contables`, `preguntas_contables`, `clasificaciones_manuales`,
  `parametros_contables` y `proveedores_vigilancia`, todas con RLS forzado por
  empresa; agrega `fecha_hora` a `facturas`). La `045_contexto_gastos_duplicados.sql`
  agrega `contextos_gastos` con RLS y FK compuesta `(tenant_id, factura_id)`
  contra `facturas (tenant_id, id)` —reutiliza el índice único de la 043 para no
  aceptar facturas de otra empresa— y amplía `preguntas_contables.tipo` para
  aceptar `duplicado`; sigue siendo la única migración nueva de esta entrega.
- Código: `engine/contabilidad.py` (catálogo, reglas, parámetros y vigilancia),
  `engine/cola_contable.py` (periodo, cola de dudas, respuestas, contexto por
  factura, clasificación manual y estado), `engine/contexto_gastos.py` (lógica
  pura de contexto por factura y posibles duplicados), `engine/resultados.py`
  (clasificación y estado puros, pólizas, balanza y CSV), `engine/alertas.py`
  (reglas de alertas), `engine/api_contabilidad.py` (endpoints). La captura de
  la hora de emisión se agrega en `engine/dominio.py`, `engine/parser_cfdi.py` y
  `engine/ingesta.py`.
- Pruebas: `python engine/pruebas_contabilidad.py` (299 comprobaciones
  unitarias y de integración con PostgreSQL, API, worker y los XML/REP de
  ejemplo, más facturas generadas para gasolina y consumo atípico).
