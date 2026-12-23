# Diseño de IVA en Contabilidad (Entrega 2, solo diseño)

Fecha: 23-dic-2026. Base fiscal: rama `feat/referencia-fiscal-borrador`,
punta `9bd48a6` (no `158c492`). Este documento no programa la Entrega 2; fija
la decisión de arquitectura para revisión antes de abrir esa rama.

## 1. Decisión propuesta

**Contabilidad muestra el Libro de IVA ya calculado por Auditoría. No recalcula
el IVA por su cuenta.** Un solo motor, una sola versión de las entradas y un
solo resultado que se puede auditar.

La pantalla de Contabilidad pide el libro a su propio backend; su backend lo
pide a Auditoría por el puente (token de enlace, HTTPS ya validado por
`red_segura`, permiso de servicio) o sirve la última copia íntegra recibida,
con su fecha y su huella. El cálculo sale siempre de `engine/iva.py` en la
punta fiscal vigente (`9bd48a6`), con el contrato de `GET /api/v1/iva/libro`
y su detalle por factura, concepto y pago.

Motivos:

- El paquete Auditoría → Contabilidad de hoy (`puente.paquete_auditoria`)
  lleva facturas, conceptos y verificación; **no** lleva complementos de pago,
  marcas de no acreditable ni conciliación bancaria. Si Contabilidad
  recalculara con lo que tiene, el IVA de PPD (sin REP) y el no acreditable
  (sin marca) podrían diferir del Libro de Auditoría.
- La precisión del IVA es la prioridad de Angel: el cruce debe ser al centavo
  por factura, grupo y mes. Dos implementaciones separadas aumentarían el
  riesgo de diferencias de centavos, criterios de canceladas/`no_objeto` o
  avisos PUE que ya están resueltos en `9bd48a6`.
- Auditoría ya conserva la evidencia de cada grupo: XML, conceptos, REP,
  pagos, marcas de tratamiento y conciliación. Contabilidad no debe duplicar
  esos datos para calcular una segunda verdad.

### 1.1 Flujo

1. Contabilidad solicita el libro del periodo (empresa, año, mes).
2. Su backend llama a Auditoría por el puente con el token de la empresa; no
   usa el token de otro tenant ni una clave compartida global.
3. Auditoría calcula con `engine/iva.py` (`9bd48a6`) y devuelve el libro con
   metadatos de versión, fecha de cálculo y huella de entradas.
4. Contabilidad guarda una copia íntegra de presentación (opcional, para
   consulta offline) y la muestra sin modificar importes, grupos ni motivos.
5. Si la respuesta no llega o está incompleta, la pantalla dice «No
   disponible» con la fecha del último dato conocido; **no** calcula ni
   estima un IVA propio.

El endpoint de Contabilidad será de solo lectura (por ejemplo
`GET /api/v1/contabilidad/iva/libro?anio=&mes=`), con los mismos filtros y
contrato de salida que el libro de Auditoría más un bloque de procedencia:

```json
{
  "procedencia": {
    "servicio": "auditoria",
    "motor": "engine/iva.py",
    "base_fiscal": "9bd48a6",
    "generado_en": "2026-12-23T18:00:00-06:00",
    "recibido_en": "2026-12-23T18:00:02-06:00",
    "hash_entradas": "sha256:…",
    "estado_datos": "al_dia",
    "aviso": null
  },
  "periodo": {"anio": 2026, "mes": 11},
  "causado": {},
  "acreditable": {},
  "no_acreditable": {},
  "pendiente_ppd": {},
  "excluidas": [],
  "avisos": []
}
```

El detalle debe permitir abrir cada factura (UUID), cada concepto y cada pago,
sin perder los campos del libro de `9bd48a6` (`no_objeto`, canceladas con
`cancelada`/`cancelado`, avisos PUE, `pendiente_causar_iva`).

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

- `complementos_pago` y `doctos_pago` del periodo, con sus UUID, fechas,
  montos, monedas, parcialidades y saldos;
- `iva_tratamiento_factura` (tratamiento y motivo) y la fecha de la marca;
- los datos de conciliación bancaria que producen los avisos de PUE pagada en
  otro mes y PUE sin pago conciliado;
- estatus SAT normalizado (`cancelada`/`cancelado`/`no_encontrada`) y la
  versión de reglas fiscales aplicadas;
- `generado_en` y `hash_entradas` calculado sobre el contenido canónico del
  paquete (facturas, conceptos, REP, marcas y conciliación).

Contabilidad guardaría esos datos en tablas propias (migración aditiva con
número siguiente libre; nunca `039`, que está ocupada por la bandeja), y
calcularía con la misma librería `iva.py` de la base `9bd48a6`, no con una
copia. Antes de mostrar cifras, compararía su resultado contra el Libro de
Auditoría para el mismo periodo; cualquier diferencia de un centavo en un
UUID, grupo o mes sería una alerta bloqueante, no un ajuste silencioso. La
decisión entre opción A (mostrar el libro de Auditoría) y B (mismas entradas)
se documenta como recomendación A salvo que Angel pida operación offline.

## 4. Si Auditoría no responde o los datos están atrasados

La pantalla nunca inventa ni completa un IVA a medias. Comportamiento:

- **Sin respuesta / error / timeout / token rechazado:** mostrar «Libro de
  IVA no disponible» con el motivo legible para el usuario, la última fecha
  de datos conocida (si existe una copia íntegra anterior) y un botón de
  reintento. No mostrar cifras parciales, ceros engañosos ni un cálculo local.
- **Copia anterior disponible:** mostrarla etiquetada como «Datos al
  `generado_en` / recibidos `recibido_en`», con un aviso visible si la fecha
  es anterior al corte de frescura que defina Angel (por ejemplo, más de 24 h
  o después de la fecha de cierre del mes). La etiqueta de estado nunca es
  verde mientras el dato esté atrasado.
- **Respuesta con `incompleto`, `pendientes` o error de una factura:** el
  libro de Auditoría ya expresa el estado por factura/grupo; Contabilidad lo
  muestra tal cual, con el aviso y la lista de excluidas/avisos. No borrar
  esas facturas para «cuadrar» el total.
- **Sin datos sincronizados nunca:** «Sin libro de IVA del periodo» y acceso
  directo al estado del puente; no un total en cero.
- **Datos de otro periodo:** la respuesta debe corresponder exactamente a
  empresa, año y mes solicitados; si el puente devuelve otro periodo, se
  rechaza como error de origen.

El backend de Contabilidad debe incluir siempre en la respuesta la fecha de
datos (`generado_en`), la fecha de recepción (`recibido_en`) y la versión del
motor (`base_fiscal`/`hash_entradas`). La UI debe mostrarlas en el encabezado
del Libro de IVA, no solo en un tooltip.

## 5. Precisión al centavo y grupos separados

El libro que se muestre en Contabilidad debe conservar exactamente la
separación del libro de Auditoría (`9bd48a6`):

- **Causado** (emitidas): grupos por tasa 16 %, 8 %, 0 %, exento y no objeto.
- **Acreditable** (recibidas PUE y PPD pagadas): mismos grupos, más
  no acreditable separado con su motivo.
- **No acreditable**: monto y motivo por factura; no se mezcla con
  acreditable.
- **Pendiente PPD** (`pendiente_causar_iva`/pendiente de acreditar) separado
  del acreditable causado; los pagos parciales muestran saldo pendiente.
- **Excluidas** (canceladas, moneda extranjera, etc.) con motivo e importe
  cuando aplique, sin desaparecer del resumen.
- **IEPS dentro de la base de IVA:** el libro de Auditoría conserva 160.00 en
  el grupo 16 % y 12.80 en `ajuste_cabecera` marcado revisar; no se presenta
  como un IVA distinto ni se recalcula en Contabilidad.

Criterios de aceptación de la Entrega 2 cuando se programe:

1. Para los mismos XML, REP, marcas y conciliación, el libro de Contabilidad
   coincide con `GET /api/v1/iva/libro` de Auditoría **al centavo** por UUID,
   grupo y mes; la suma de grupos coincide con causado/acreditable/no
   acreditable/pendiente.
2. 16, 8, 0, exento, no objeto y no acreditable se muestran separados; una
   factura no acreditable no suma en acreditable; una PPD sin pago queda en
   pendiente.
3. La factura con IEPS muestra 160.00 en 16 % y 12.80 en ajuste a revisar,
   igual que el libro de Auditoría.
4. Si falta el puente, la respuesta de Contabilidad no presenta un IVA
   calculado a medias; la UI muestra la fecha del último dato y el aviso.
5. Aislamiento por empresa en ambos servicios (RLS y token por tenant); otra
   empresa no ve el libro ni los UUID.
6. Pruebas de contrato con un libro real de `9bd48a6` (incluye canceladas,
   `no_objeto`, avisos PUE y pendiente PPD) y prueba de caída/timeout del
   puente.

## 6. Lo que queda fuera de esta página

Este documento no implementa la Entrega 2, no agrega endpoints de IVA a
Contabilidad y no cambia el cálculo de `engine/iva.py`. La Entrega 1
(reimportación de conceptos y meses incompletos) va en la rama
`fix/contabilidad-reimportacion-158c492`; la Entrega 2 se abrirá cuando
`grokbot` revise la Entrega 1 y Angel confirme el orden.
