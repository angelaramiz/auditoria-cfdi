# Diseño de IVA en Contabilidad (Entrega 2, solo diseño)

Fecha: 23-dic-2026. Base fiscal: rama `feat/referencia-fiscal-borrador`,
punta `9bd48a6` (no `158c492`). Este documento es el diseño; el inicio de la
implementación (ruta de servicio, copia aislada, huella, frescura y REP
cancelado) se documenta en `docs/iva-contabilidad.md` en la rama
`feat/iva-contabilidad-6a78431`.

## 1. Decisión propuesta

**Contabilidad muestra el Libro de IVA ya calculado por Auditoría. No recalcula
el IVA por su cuenta.** Un solo motor, una sola versión de las entradas y un
solo resultado que se puede auditar.

La pantalla de Contabilidad pide el libro a su propio backend; su backend lo
pide a Auditoría por el puente o sirve la última copia íntegra recibida, con su
fecha y su huella. El cálculo sale siempre de `engine/iva.py` en la punta
fiscal vigente (`9bd48a6`), con el mismo contrato de datos de
`GET /api/v1/iva/libro` y su detalle por factura, concepto y pago.

Motivos:

- El paquete Auditoría → Contabilidad actual (`puente.paquete_auditoria`) lleva
  facturas, conceptos y verificación; **no** lleva complementos de pago, marcas
  de no acreditable ni conciliación bancaria. Si Contabilidad recalculara con
  lo que tiene, el IVA de PPD (sin REP) y el no acreditable (sin marca) podrían
  diferir del Libro de Auditoría.
- La precisión del IVA es la prioridad de Angel: el cruce debe ser al centavo
  por factura, grupo y mes. Dos implementaciones separadas aumentarían el
  riesgo de diferencias de centavos, criterios de canceladas/`no_objeto` o
  avisos PUE que ya están resueltos en `9bd48a6`.
- Auditoría ya conserva la evidencia de cada grupo: XML, conceptos, REP,
  pagos, marcas de tratamiento y conciliación. Contabilidad no debe duplicar
  esos datos para calcular una segunda verdad.

### 1.1 Ruta de servicio de Auditoría para el puente (falta crearla en la Entrega 2)

`GET /api/v1/iva/libro` **no sirve** para el puente: hoy está montada en
`api_iva.py` con `Depends(sesion_actual)` (sesión de usuario) y no acepta token
de enlace. La ruta nueva debe ser una ruta de servicio separada, por ejemplo:

```text
GET /api/v1/puente/iva/libro?anio=2026&mes=11
Authorization: Bearer <token de enlace emitido por Auditoría>
```

Reglas de la ruta:

- Autentica solo con `Authorization: Bearer`; valida el token con
  `puente.resolver_clave(conexion, token)` (hash en `puente_claves`, token
  revocado o inexistente responde 401).
- Exige que el token sea del servicio `auditoria` y del tenant correcto; el
  `tenant_id` sale del token, nunca de un parámetro de la URL.
- Abre la conexión con el tenant del token y llama a
  `iva.libro_iva(con, tenant_id, anio, mes)`. No usa `sesion_actual`, no acepta
  cookies de usuario y no permite escritura (solo GET).
- La respuesta es un sobre de servicio: `servicio`, `version`, `empresa`,
  `periodo`, `libro` (el objeto íntegro de `iva.libro_iva`, sin recortar
  campos) y `procedencia` con `generado_en`, `hash_entradas` y `base_fiscal`.
- No se expone la ruta de usuario `GET /api/v1/iva/libro` a Contabilidad; el
  backend de Contabilidad usa la ruta nueva con el token cifrado que ya guarda
  en `puente_conexiones` (`servicio_remoto = auditoria`) y la misma validación
  HTTPS de `red_segura` que `traer_paquete`.

### 1.2 Endpoint de Contabilidad y flujo

```text
GET /api/v1/contabilidad/iva/libro?anio=2026&mes=11
```

- Pide sesión normal de usuario de Contabilidad (lectura) y usa el tenant de
  la sesión; el rol no puede cambiarlo por parámetro.
- Su backend pide el libro a Auditoría por la ruta de servicio anterior. Si
  responde, guarda la copia aislada de la sección 1.3 y la devuelve con el
  bloque `procedencia` y `estado_datos`.
- Si Auditoría no responde o el dato está atrasado, devuelve la última copia
  íntegra de **esa misma empresa** marcada como atrasada con fecha, o «No
  disponible» si no hay copia; nunca calcula un IVA propio ni uno a medias.
- El bloque `procedencia` debe incluir siempre: `servicio`, `motor`,
  `base_fiscal`, `generado_en`, `recibido_en`, `hash_entradas`,
  `estado_datos` (`al_dia`, `atrasado`, `sin_datos`, `incompleto` cuando el
  fiscalista decida que un mes incompleto se etiqueta así) y `aviso`.

### 1.3 Copia en Contabilidad con aislamiento por empresa

La copia no puede ser una caché global ni un archivo compartido entre
empresas. Tabla propuesta para la Entrega 2 (no se crea en esta entrega):

```sql
CREATE TABLE contabilidad_iva_libro (
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio     integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes      integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    payload          jsonb NOT NULL,
    hash_entradas    char(64) NOT NULL,
    base_fiscal      text NOT NULL,
    generado_en      timestamptz NOT NULL,
    recibido_en      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, periodo_anio, periodo_mes)
);
ALTER TABLE contabilidad_iva_libro ENABLE ROW LEVEL SECURITY;
ALTER TABLE contabilidad_iva_libro FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON contabilidad_iva_libro
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON contabilidad_iva_libro TO rol_app;
```

Toda lectura y escritura fija `app.tenant_id` y filtra por `tenant_id`; otra
empresa no puede leer, sobrescribir ni borrar la copia. La clave es por empresa
y periodo, igual que la marca de meses incompletos de la Entrega 1. La copia
guarda el libro recibido tal cual y el hash con el que Auditoría lo calculó;
no se reescribe ni se completa localmente.

La tabla valida `periodo_mes` entre 1 y 12 y que `hash_entradas` tenga 64
caracteres hexadecimales. `generado_en` es la hora de Auditoría y `recibido_en`
la de Contabilidad: una respuesta de Auditoría con `generado_en` más vieja que
la copia guardada no pisa la copia nueva. **La copia es solo para mostrar el
Libro; no se usa para declarar ni para cerrar un periodo.** Si Auditoría no
responde y no hay copia, la pantalla dice que no hay dato y nunca muestra
ceros.

## 2. Datos que hoy no viajan en el paquete

El paquete actual `Auditoría -> Contabilidad` contiene:

- `facturas` (cabecera, estatus local, XML hash, totales, IEPS/retenciones de
  cabecera) y `conceptos` (incluidas `clave_unidad` y `objeto_imp` desde la
  migración `038`);
- `verificacion` por factura y campos de empresa/periodo.

No contiene:

| Dato necesario para el IVA | Dónde vive hoy | Consecuencia si Contabilidad recalcula sin él |
|---|---|---|
| Complementos de pago (REP) y documentos relacionados | `complementos_pago`, `doctos_pago` en Auditoría | PPD sin pagos o con pagos incompletos; acreditable/PPD distinto |
| Marca de no acreditable y su motivo | `iva_tratamiento_factura` en Auditoría | Un gasto marcado no acreditable aparecería como acreditable |
| Conciliación bancaria y movimientos | tablas de banco/conciliación en Auditoría | Avisos de PUE pagada en otro mes o sin pago conciliado no llegarían |
| Tratamiento de canceladas, `no_objeto` y avisos PUE | lógica de `engine/iva.py` (`9bd48a6`) | Una copia vieja o propia los trataría distinto |
| Fecha/versión/huella de las entradas | no se sella hoy en el paquete | No se puede demostrar que dos servicios calcularon con lo mismo |

Por eso la opción recomendada (un solo cálculo) evita copiar esas tablas. Si
más adelante se necesita que Contabilidad calcule sin red, la opción B de la
sección 3 deberá ampliar el paquete y versionar las entradas; no se debe
improvisar con el paquete actual.

## 3. Opción B: mismas entradas, si Auditoría exige cálculo local

Si por disponibilidad o por decisión de producto Contabilidad debe calcular,
el paquete de Auditoría tendrá que llevar, como mínimo:

- `complementos_pago` y `doctos_pago` del periodo y los pagos anteriores que
  afectan PPD, con UUID, fechas, montos, monedas, parcialidades y saldos;
- `iva_tratamiento_factura` (tratamiento, motivo y fecha de actualización);
- los datos de conciliación bancaria que producen los avisos de PUE pagada en
  otro mes y PUE sin pago conciliado;
- estatus SAT normalizado (`cancelada`/`cancelado`/`no_encontrada`),
  cancelaciones y la versión de reglas fiscales aplicadas;
- `generado_en` y `hash_entradas` con la definición de la sección 4.1.

Contabilidad guardaría esos datos en tablas propias (migración aditiva con
número siguiente libre; nunca `039`, que está ocupada por la bandeja), con RLS
forzado por empresa, y calcularía con la misma librería `iva.py` de la base
`9bd48a6`, no con una copia. Antes de mostrar cifras, compararía su resultado
contra el Libro de Auditoría para el mismo periodo; cualquier diferencia de un
centavo en un UUID, grupo o mes sería una alerta bloqueante, no un ajuste
silencioso. La decisión entre opción A (mostrar el libro de Auditoría) y B
(mismas entradas) se documenta como recomendación A salvo que Angel pida
operación offline.

## 4. Procedencia, `hash_entradas` y frescura

### 4.1 Definición de `hash_entradas`

`hash_entradas` es el SHA-256 (hex minúscula, 64 caracteres) de la
serialización canónica en JSON UTF-8 de **las entradas guardadas que usa
`iva.libro_iva` para ese tenant y periodo**, sin incluir `generado_en`, tokens,
sesiones ni el propio hash. La calcula Auditoría al construir el libro y la
devuelve en `procedencia`; Contabilidad la guarda y la muestra, no la recalcula.

Contenido mínimo del objeto canónico:

```json
{
  "esquema_hash": 1,
  "base_fiscal": "9bd48a6",
  "empresa_rfc": "GHA180912Q34",
  "periodo": {"anio": 2026, "mes": 11},
  "facturas": [
    {"uuid_cfdi": "…", "tipo": "I", "rfc_emisor": "…", "rfc_receptor": "…",
     "fecha": "2026-11-20", "moneda": "MXN", "tipo_cambio": "1.000000",
     "metodo_pago": "PUE", "forma_pago": "03", "subtotal": "1000.00",
     "descuento": "0.00", "total": "1160.00", "iva_trasladado": "160.00",
     "iva_retenido": "0.00", "isr_retenido": "0.00", "ieps": "0.00",
     "estatus_sat": "vigente", "xml_hash": "…",
     "conceptos": [
       {"posicion": 1, "clave_prod_serv": "…", "clave_unidad": "E48",
        "objeto_imp": "02", "descripcion": "…", "cantidad": "8.0000",
        "valor_unitario": "125.0000", "descuento": "0.00",
        "tasa_iva": "0.1600", "iva_exento": false, "tasa_ieps": "0.0000",
        "importe": "1000.00"}
     ]}
  ],
  "complementos_pago": [
    {"uuid_rep": "…", "rfc_emisor": "…", "rfc_receptor": "…",
     "fecha_pago": "2026-11-25", "forma_pago": "03", "moneda": "MXN",
     "tipo_cambio": "1.000000", "monto_total": "10000.00",
     "doctos": [
       {"uuid_factura": "…", "moneda_dr": "MXN", "equivalencia": "1.000000",
        "num_parcialidad": 1, "imp_pagado": "10000.00",
        "saldo_anterior": "23200.00", "saldo_insoluto": "13200.00"}
     ]}
  ],
  "tratamientos_iva": [{"factura_uuid": "…", "tratamiento": "no_acreditable", "motivo": "…"}],
  "banco": {
    "hay_movimientos": true,
    "extractos": [{"id": "…", "cuenta_id": "…", "sha256": "…",
                    "periodo_desde": "2026-11-01", "periodo_hasta": "2026-11-30"}],
    "movimientos": [{"id": "…", "cuenta_id": "…", "extracto_id": "…",
                      "fecha": "2026-11-20", "tipo": "cargo", "importe": "1160.00",
                      "moneda": "MXN", "referencia": "…"}],
    "conciliaciones": [{"id": "…", "movimiento_id": "…",
                         "movimiento_fecha": "2026-11-20",
                         "movimiento_importe": "1160.00", "movimiento_tipo": "cargo",
                         "tipo_objetivo": "factura", "objetivo_id": "…",
                         "origen": "manual", "diferencia": "0.00",
                         "conciliado_en": "…"}]
  }
}
```

Reglas de canonicalización y alcance:

- Se incluyen todas las facturas de la empresa (con sus conceptos), todos los
  REP/doctos, los tratamientos de IVA vigentes y **todos** los datos bancarios
  de la empresa: si hay movimientos, extractos, movimientos y conciliaciones.
  Los avisos PUE dependen de si existe cualquier movimiento bancario y de la
  fecha, importe y diferencia del movimiento conciliado; por eso la huella
  incluye `banco.hay_movimientos`, cada extracto (incluido su `sha256`), cada
  movimiento y cada conciliación con fecha, importe y diferencia del
  movimiento. Así cargar o borrar un extracto, o cambiar un movimiento
  conciliado, cambia la huella. Se excluyen tokens, contraseñas, datos
  personales sin relación con el cálculo y campos de auditoría de UI.
- **REP cancelado queda fuera de la Entrega 2.** No se incluye la migración
  042 ni se cambian las cifras del Libro por el estatus del REP. En tanto no
  exista el criterio del fiscalista y la propuesta completa (estatus sin
  DEFAULT para filas no consultadas, valores permitidos, historial
  `sat_estatus_rep`, `total_comprobante` y `cfdi_relacionados`), el Libro
  muestra la advertencia visible «Estatus del REP sin consultar en el SAT» por
  cada REP y no revierte el IVA acreditable. La propuesta queda aparte en
  `docs/propuesta-rep-cancelado.md`.
- Orden estable: facturas por `uuid_cfdi`; conceptos por `posicion`; REP por
  `uuid_rep`; doctos por `num_parcialidad` y UUID; tratamientos por
  `factura_uuid`; extractos, movimientos y conciliaciones por `id`. Importes
  como cadena decimal con la escala guardada (sin notación científica); fechas
  ISO `YYYY-MM-DD`; horas UTC ISO 8601.
- Serialización: `json.dumps(objeto, ensure_ascii=False, sort_keys=True,
  separators=(",", ":"))` codificado en UTF-8; SHA-256 de esos bytes.
- Cambia si cambia cualquier entrada anterior, la versión `base_fiscal`, el
  estatus de una factura/REP/tratamiento, un movimiento o una conciliación. Un
  `hash_entradas` distinto para el mismo tenant y periodo significa que la
  copia de Contabilidad está atrasada.

### 4.2 Desactualización por evento y por tiempo

Además de la fecha (`generado_en`), el libro se invalida cuando ocurre alguno
de estos eventos en Auditoría:

1. alta, recarga o cambio de XML de una factura del periodo o relacionada con
   un PPD/pago (cambia `xml_hash` o conceptos);
2. consulta de estatus SAT que cambie `estatus_sat` a cancelada/no encontrada,
   o lo revierta;
3. carga o corrección de un REP o de sus documentos, incluido un pago con
   `fecha_pago` en otro mes (el estatus/cancelación de un REP queda fuera hasta
   que exista la propuesta completa separada);
4. carga o borrado de un extracto bancario, o cambio de cualquier movimiento
   bancario (fecha, importe, tipo, cuenta o borrado);
5. conciliación o desconciliación bancaria de una factura PUE o de un REP,
   incluido el cambio de movimiento, fecha, importe o diferencia conciliada;
6. cambio de `iva_tratamiento_factura` (acreditable/no acreditable y motivo);
7. cambio de versión del motor/reglas fiscales (`base_fiscal`).

**La copia nunca se marca `al_dia` sin comparar la huella con Auditoría en esa
consulta.** Contabilidad no puede saber por sí sola que la huella cambió: si
no hay una consulta viva a Auditoría en el momento de servir el libro, la
copia se devuelve como `atrasado` con `hash_comparado: false` y la fecha del
último dato. Solo cuando Auditoría responde en esa consulta se compara su
`hash_entradas` con el guardado en la copia: si coincide se actualiza
`recibido_en`, si difiere se guarda el libro nuevo, y en ambos casos la
respuesta puede marcarse `al_dia` con `hash_comparado: true`. Si Auditoría no
responde, se conserva la copia anterior marcada `atrasado` y con la fecha del
último dato; **no** se presenta como al día. La edad máxima aceptable
(`max_age`) y si un mes cerrado debe bloquear una copia atrasada son
decisiones del contador/fiscalista (sección 6); el valor por omisión propuesto
es intentar actualizar en cada consulta y mostrar aviso si falla o el hash no
coincide.

### 4.3 Si Auditoría no responde o los datos están atrasados

La pantalla nunca inventa ni completa un IVA a medias:

- **Sin respuesta / error / timeout / token rechazado:** «Libro de IVA no
  disponible» con motivo legible, última fecha de datos si existe copia
  íntegra anterior y botón de reintento. No mostrar cifras parciales, ceros
  engañosos ni cálculo local.
- **Copia anterior disponible:** etiquetada «Datos al `generado_en` /
  recibidos `recibido_en`», con aviso visible si está `atrasado` o supera la
  antigüedad acordada. La etiqueta de estado nunca es verde mientras el dato
  esté atrasado.
- **Respuesta con `pendientes` o un mes incompleto:** se muestra el aviso y la
  lista de excluidas/avisos; si el fiscalista decide bloquear, no se muestran
  importes definitivos (sección 6). No se borran facturas para «cuadrar».
- **Sin datos sincronizados nunca:** «Sin libro de IVA del periodo» y acceso
  al estado del puente; no un total en cero.
- **Datos de otro periodo o de otra empresa:** la respuesta debe corresponder
  exactamente al tenant de la sesión/token y al año/mes pedido; si no, se
  rechaza como error de origen.

El backend incluye siempre `generado_en`, `recibido_en`, `base_fiscal`,
`hash_entradas` y `estado_datos`; la UI los muestra en el encabezado del Libro
de IVA, no solo en un tooltip.

## 5. Precisión al centavo y campos del libro

El libro que se muestre en Contabilidad debe conservar exactamente el contrato
de `9bd48a6` y su separación:

- **Causado** (emitidas): grupos `16%`, `8%`, `0%`, `exento`, `no_objeto`,
  `sin_desglose` y `ajuste_cabecera`; otras tasas se muestran como grupo
  propio marcado para revisar. Cada grupo trae `base`, `iva`, `facturas` y
  `filas` (`por_tasa`), además de `total_base`, `total_iva` y `filas`.
- **Acreditable** (recibidas PUE y PPD pagadas): los mismos grupos; lo no
  acreditable va separado con su motivo.
- **No acreditable:** monto y motivo por factura; no se mezcla con
  acreditable.
- **Pendiente PPD:** el pendiente real está en la lista `pendiente_ppd` (cada
  partida con `iva_pendiente`, base/IVA acumulados, pagado y tratamiento) y su
  total en `pendiente_ppd_iva`. En `9bd48a6` el campo
  `pendiente_causar_iva` vale siempre `"0.00"` (marcador legado): **no** es el
  pendiente PPD y no se usa como tal en la UI ni en el cruce.
- **Excluidas:** canceladas y moneda extranjera (hoy solo MXN) con motivo e
  importe; no desaparecen del resumen.
- **IEPS dentro de la base de IVA:** el libro de Auditoría conserva 160.00 en
  el grupo 16 % y 12.80 en `ajuste_cabecera` marcado revisar; no se recalcula
  en Contabilidad.
- **Avisos PUE y del REP:** viajan en `avisos` (PUE pagada/cobrada en otro
  mes, sin pago conciliado, y «Estatus del REP sin consultar en el SAT» por
  cada REP). No cambian importes por sí solos y se muestran tal cual; en esta
  entrega el estatus del REP no revierte IVA ni modifica la PPD.

Criterios de aceptación de la Entrega 2 cuando se programe:

1. Con los mismos XML, REP, marcas y conciliación, el libro de Contabilidad
   coincide con `GET /api/v1/iva/libro` de Auditoría **al centavo** por UUID,
   grupo y mes; la suma de grupos coincide con causado/acreditable/no
   acreditable y el pendiente con `pendiente_ppd_iva`, no con
   `pendiente_causar_iva`.
2. 16, 8, 0, exento, no objeto y no acreditable se muestran separados; una
   factura no acreditable no suma en acreditable; una PPD sin pago queda en
   `pendiente_ppd`.
3. La factura con IEPS muestra 160.00 en 16 % y 12.80 en ajuste a revisar,
   igual que el libro de Auditoría.
4. La ruta de servicio del puente no usa sesión de usuario: responde 401 sin
   token o con token revocado/ajeno, 200 con token de Auditoría del tenant, y
   no se puede pedir otro tenant por parámetro.
5. Contabilidad guarda y lee la copia solo para el tenant de la sesión (RLS
   forzado y política); dos empresas con el mismo periodo no se ven ni se
   pisan la copia.
6. Si Auditoría no responde, el mes está incompleto o el hash/fecha está
   atrasado, la UI muestra la fecha del último dato y el aviso acordado; no
   presenta un IVA calculado a medias. Una copia nunca se marca `al_dia` si no
   se comparó la huella con Auditoría en esa misma consulta
   (`hash_comparado: true`).
7. Cargar o borrar un extracto bancario, o cambiar la fecha, importe o
   diferencia de un movimiento conciliado, cambia `hash_entradas` del periodo
   afectado.
8. Pruebas de contrato con un libro real de `9bd48a6` (incluye canceladas,
   `no_objeto`, avisos PUE, `pendiente_ppd` y la advertencia «Estatus del REP
   sin consultar en el SAT» sin cambiar cifras) y prueba de caída/timeout del
   puente.

## 6. Decisiones que debe tomar el contador o fiscalista

Estos criterios no están definidos en el código de `9bd48a6`; no se deben
inventar al programar la Entrega 2. Hasta que haya respuesta, el diseño deja
la pregunta abierta y muestra el comportamiento actual solo como referencia.

| Tema | Comportamiento actual en `9bd48a6` | Decisión pendiente | Propuesta para revisar |
|---|---|---|---|
| Retenciones | El libro usa base/IVA trasladado; no descuenta IVA retenido ni separa ISR retenido | ¿El IVA retenido se muestra aparte, se resta del causado/acreditable o solo informa? ¿Qué hacer con ISR retenido? | Mostrar un bloque separado de retenciones por factura/concepto y no mezclarlo con IVA trasladado hasta que el fiscalista indique si afecta el acreditable |
| Notas de crédito | Tipo `E` resta en el mes de su propia fecha de emisión | ¿Se aplican en el mes de la nota o en el mes de la factura original? ¿Cómo se tratan las notas sin documento de origen? | Mantener el mes de la nota con aviso de origen; confirmar con el fiscalista si debe moverse a la fecha de la factura relacionada |
| PPD por fecha de pago | Se acredita en el mes de `fecha_pago` del REP, con acumulado de pagos anteriores; lo no pagado queda en `pendiente_ppd` | ¿Se confirma pago como fecha de acreditamiento? ¿Pagos anteriores al periodo y parcialidades? | Confirmar mes del pago; mostrar `pendiente_ppd_iva` separado y no usar `pendiente_causar_iva` |
| Moneda extranjera | Facturas o pagos distintos de MXN se excluyen con motivo; no se convierte | ¿Se excluye, se convierte al tipo de cambio del CFDI o al del banco/DOF? ¿Qué pasa con pagos en otra moneda? | Excluir con motivo hasta que el fiscalista defina tipo de cambio y fuente; no inventar conversión |
| Mes incompleto | El libro calcula con las facturas/REP disponibles; en la Entrega 1 el hecho contable queda `consistente` | ¿Un mes incompleto se muestra con aviso o se bloquean las cifras? ¿Se permite exportar? | Mostrar aviso visible y marca de no definitivo, bloquear contabilización/exportación; confirmar |
| Libro atrasado | No hay sello de frescura por evento en `9bd48a6` | ¿Qué eventos invalidan la copia, cuál es la antigüedad máxima y si un mes cerrado bloquea la copia atrasada? | Invalidar por los eventos de 4.2 (incluidos extractos y movimientos), intentar actualizar en cada consulta y mostrar aviso si falla; fijar `max_age` y bloqueo con el fiscalista |
| REP cancelado | Sin estatus SAT guardado; el Libro muestra «Estatus del REP sin consultar en el SAT» y no revierte IVA | Criterio del fiscalista sobre cancelación, estatus permitido, historial `sat_estatus_rep`, `total_comprobante` y `cfdi_relacionados` | No programar la 042 en la Entrega 2; mantener la propuesta aparte hasta que decida el fiscalista |

## 7. Lo que queda fuera de esta página

Este documento no implementa la Entrega 2, no agrega la ruta de puente, no
crea la tabla de copia ni cambia el cálculo de `engine/iva.py`. La Entrega 1
(reimportación de conceptos y meses incompletos) va en la rama
`fix/contabilidad-reimportacion-158c492`; la Entrega 2 se abrirá cuando
`grokbot` y Angel confirmen que 1A y 1B quedaron congeladas y el contador o
fiscalista responda las decisiones de la sección 6.
