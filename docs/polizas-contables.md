# Pólizas contables H7-F2 (doble entrada y pagos con REP)

Rama `feat/h7-f2-polizas`, salida de la integración de H1-F2 (`a9981a2`) y
H7-F1.5 (`b36e4ff`). Todo en rama; sin push, PR, merge, deploy ni SQL en
producción. La migración aditiva de esta entrega es `056_polizas_contables.sql`
y `057_puente_pagos_v2.sql` (bloqueos y estado del paquete de pagos v2).

## Endpoints (servicio Contabilidad)

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `POST /api/v1/contabilidad/polizas/catalogo` | administrador, fiscalista | Carga las cuentas base de balance y la subcuenta de tránsito si faltan (idempotente) |
| `POST /api/v1/contabilidad/periodos/{anio}/{mes}/polizas/generar` | administrador, fiscalista | Genera o reutiliza las pólizas del mes: facturas, notas, pagos/cobros REP y liberación de IVA retenido; devuelve creadas, existentes y bloqueos |
| `GET /api/v1/contabilidad/polizas?anio=&mes=&estado=&tipo=` | cualquier sesión de la empresa | Lista pólizas con sus líneas |
| `GET /api/v1/contabilidad/polizas/{id}` | cualquier sesión de la empresa | Detalle de una póliza con líneas |
| `GET /api/v1/contabilidad/polizas/bloqueos?anio=&mes=&estado=abierto` | cualquier sesión de la empresa | Casos bloqueados sin póliza parcial |
| `GET /api/v1/contabilidad/polizas/saldos?anio=&mes=` | cualquier sesión de la empresa | Movimientos y saldos por cuenta de pólizas aprobadas |
| `GET /api/v1/contabilidad/polizas/comparacion-iva?anio=&mes=` | cualquier sesión de la empresa | Compara el IVA causado y acreditable de las pólizas contra el Libro de IVA |
| `POST /api/v1/contabilidad/polizas/manual` | capturista, fiscalista, administrador | Captura una póliza manual en borrador (debe = haber al centavo) |
| `POST /api/v1/contabilidad/polizas/{id}/aprobar` | fiscalista, administrador | Aprueba una propuesta o borrador; nunca la misma persona que capturó |
| `POST /api/v1/contabilidad/polizas/{id}/reversar` | fiscalista, administrador | Crea la póliza espejo en propuesta; la original sigue aprobada |
| `POST /api/v1/contabilidad/polizas/pue-pendiente/confirmar` | fiscalista, administrador | Confirma una PUE pendiente con motivo e importe (capturista recibe 403) |

Los errores de negocio responden 400/404/409; los triggers de integridad se
traducen a 409 y nunca a 500. Cada generación, captura, aprobación, reversa,
confirmación y carga de catálogo queda en la bitácora firmada.

## Catálogo base de pólizas

`POST /polizas/catalogo` crea, si faltan, las cuentas editables de balance
(C1/C2 del plan; códigos agrupadores del SAT):

| Código | Nombre | Tipo | Agrupador |
|---|---|---|---|
| `102.01` | Bancos nacionales | activo | `102.01` |
| `102.01.99` | Bancos en tránsito (hija de `102.01`) | activo | `102.01` |
| `105.01` | Clientes nacionales | activo | `105.01` |
| `113.01` | IVA a favor | activo | `113.01` |
| `118.01` | IVA acreditable pagado | activo | `118.01` |
| `119.01` | IVA pendiente de pago | activo | `119.01` |
| `120.01` | Anticipo a proveedores | activo | `120.01` |
| `201.01` | Proveedores nacionales | pasivo | `201.01` |
| `206.01` | Anticipo de cliente | pasivo | `206.01` |
| `208.01` | IVA trasladado cobrado | pasivo | `208.01` |
| `209.01` | IVA trasladado no cobrado | pasivo | `209.01` |
| `213.01` | IVA por pagar | pasivo | `213.01` |
| `216.10` | Impuestos retenidos de IVA | pasivo | `216.10` |
| `216.04` | Impuestos retenidos de ISR por servicios profesionales | pasivo | `216.04` |

La carga es idempotente por código. Si falta una cuenta requerida, la
generación bloquea con `cuentas_incompletas` y no crea pólizas parciales.
La configuración contable debe fijar `cuenta_transito_id` a una cuenta activa
bajo `102.01` (la base es `102.01.99`). Sin ella, los pagos o cobros con REP
quedan bloqueados con `cuenta_transito_pendiente` (D29).

## Pólizas generadas

### Facturas y notas

- **Venta PUE / nota emitida:** Debe `105.01` Clientes por el total; Haber la
  cuenta de ingreso clasificada por la base; el IVA sale del Libro de IVA del
  mes: `208.01` si está causado/cobrado o `209.01` si queda pendiente de cobro.
  Una nota emitida resta Ventas y el IVA correspondiente (`208.01` o `209.01`)
  contra Clientes (caso 6: una nota de diciembre resta en diciembre).
- **Venta PPD:** Debe Clientes por el total; Haber Ventas por la base; Haber
  `209.01` por todo el IVA no cobrado. Cada cobro con REP reclasifica a
  `208.01` la parte causada que reporta el Libro (`causado.filas`).
- **Compra PPD/PUE:** Debe la cuenta de gasto/costo clasificada por la base;
  Debe `119.01` IVA pendiente de pago por el IVA del Libro; si el CFDI trae
  retenciones, Haber `216.10` IVA retenido y `216.04` ISR retenido; Haber
  `201.01` Proveedores por el total neto del CFDI.
- **Nota recibida:** Debe Proveedores por el total; Haber la cuenta de
  gasto/costo por la base; Haber `118.01` si el IVA ya estaba acreditado o
  `119.01` si sigue pendiente.
- La clasificación de resultados se toma de las reglas y clasificaciones
  manuales existentes (`cola_contable.calcular_estado_resultados`). Si un
  renglón está pendiente o la base clasificada no coincide al centavo, se
  bloquea con `cuentas_incompletas`/`base_no_cuadra_con_clasificacion`.

### Pagos y cobros con REP

- **Pago a proveedor PPD (E4/E5/E21/E22/E25):** por cada docto del REP:
  Debe `201.01` Proveedores por el importe pagado; Haber `102.01.99` Banco en
  tránsito por el mismo importe; Debe `118.01` IVA acreditable y Haber
  `119.01` por la parte de IVA que el Libro acredita en ese pago. No toca
  `102.01` Bancos ni genera traspaso: eso corresponde a H7-F5.
- **Cobro a cliente PPD (E27.1):** Debe `102.01.99` Banco en tránsito; Haber
  `105.01` Clientes; y por el IVA causado en el cobro, Debe `209.01` y Haber
  `208.01`. Deja Clientes en 0 y tránsito +11,600 sin tocar Banco.
- Las líneas se toman del Libro de IVA del mes del pago/cobro
  (`acreditable.filas` y `causado.filas` con `pago.uuid_rep` y parcialidad) y
  la huella del libro (`hash_entradas`, `base_fiscal`, `generado_en`) queda en
  la cabecera de la póliza.
- **Duplicados y exceso:** dos REP con la misma factura y parcialidad, o con
  el mismo importe y saldos, bloquean `pago_duplicado`; la suma neta de pagos
  o cobros activos que excede el total bloquea `pago_excede_total`. Un REP
  cancelado se bloquea (`rep_cancelado`) y no genera póliza.

### IVA retenido: corrección C3 (E7/E25)

El IVA retenido de honorarios se toma del CFDI. La parte no retenida se
acredita en el mes del pago; la retenida se acredita en el **mes siguiente** al
pago (LIVA art. 5 fr. IV; corrección aprobada por Ángel el 27-dic-2026).

Ejemplo con pago en noviembre y entero en la declaración de noviembre pagada
el 17 de diciembre:

- Noviembre, pago por el neto `9,533.33` (base 10,000 + IVA 1,600 − IVA
  retenido 1,066.67 − ISR retenido 1,000): Debe Proveedores 9,533.33; Debe
  `118.01` IVA acreditable **533.33**; Haber `119.01` IVA pendiente 533.33;
  Haber `102.01.99` Banco en tránsito 9,533.33. El IVA retenido de **1,066.67**
  permanece pendiente y se marca para liberarse en diciembre.
- Diciembre: Debe `118.01` IVA acreditable **1,066.67** y Haber `119.01` IVA
  pendiente 1,066.67. Se genera con `tipo: "retencion"`, una sola vez por pago
  aprobado, y se aprueba por sistema si la factura conserva el doble LISTO.
- En la comparación con el Libro, noviembre suma el diferido de 1,066.67 y
  diciembre lo resta al liberarlo, de modo que no hay doble acreditamiento.

El ejemplo E7 del plan (PUE de honorarios pagada por banco el mismo mes) usa
la misma separación: 533.33 en el pago y 1,066.67 en el mes siguiente; la
póliza bancaria de E7 se completa en H7-F5. El ejemplo E25 (PPD pagada por REP)
es el que se reproduce y prueba en esta entrega.

### Bloqueos que no se aprueban solos (D8–D11, D16, D27)

Ningún caso bloqueado crea póliza parcial; queda en `polizas_bloqueos` con su
código y motivo para la bandeja y el cierre:

| Código | Decisión | Cuándo |
|---|---|---|
| `cancelacion_pendiente_criterio_d8` | D8 | Factura cancelada, con sustitución, pagos previos o reembolso |
| `descuento_global_pendiente_criterio_d9` / `descuento_no_conciliable_pendiente_criterio_d9` | D9 | Descuento global o importe de concepto que no cuadra con cantidad × valor − descuento |
| `ieps_pendiente_criterio_d10` | D10 | IEPS o impuesto local mayor a cero |
| `total_cero_o_factura_propia_pendiente_criterio_d11` | D11 | Total cero o emisor = receptor |
| `redondeo_pendiente_criterio_d16` | D16 | Diferencia de un centavo entre líneas, base, IVA y total; el sistema no inventa cuenta de redondeo |
| `rep_multipago_otro_mes_pendiente_criterio` | D27 | Si existe una tabla de pagos por pago con más de una fecha en el mismo complemento; no se consolida ni se asigna todo a un mes |

D27 sigue pendiente de David/fiscalista. El esquema actual de
`complementos_pago` tiene una sola fecha por REP; la generación procesa cada
docto del mismo REP (E21/E22) y, si en el futuro `pagos_rep` trae varias fechas
en un complemento, bloquea el complemento completo. El transporte completo del
paquete v2 de pagos queda para H7-F1.6.

## Aprobación y permisos (D3, D4)

- **Automática por sistema:** una póliza de CFDI nace `aprobada` con
  `aprobado_por_tipo = "sistema"` sólo si la factura tiene **doble LISTO
  vigente** (primer LISTO efectivo y segunda revisión válida), la clasificación
  está completa, las cuentas base existen y las líneas cuadran al centavo. La
  aprobación automática de pagos/cobros exige además REP `vigente` y suma neta
  dentro del total. El snapshot del doble LISTO y la huella del Libro quedan
  guardados en la póliza.
- **Sin doble LISTO o REP sin consultar:** la póliza queda `propuesta` y no
  entra a saldos hasta que la apruebe una persona.
- **Manuales:** capturista, fiscalista o administrador capturan un borrador;
  aprueba un fiscalista o administrador **distinto** de quien capturó; un
  capturista nunca aprueba. El servidor y los triggers de base rechazan la
  misma persona y los roles no autorizados.
- **Inmutabilidad:** una póliza aprobada y sus líneas no se editan ni se
  borran; cualquier intento falla con error de integridad. La reversa es una
  póliza nueva (`tipo: "reversa"`, `reversa_de_id`) con cargos y abonos
  invertidos; la original sigue aprobada, se libera el hecho y se permite una
  nueva generación con secuencia siguiente. Una sola reversa activa por
  póliza y prohibido reversar una reversa.

## Integridad en la base (migración 056)

- Tablas nuevas: `hechos_contables`, `polizas`, `polizas_lineas`,
  `apertura_saldos`, `confirmaciones_pue_pendiente`; la 057 agrega
  `polizas_bloqueos`, `puente_pagos_estado` y `eventos_puente`. Todas con RLS
  forzado por empresa y permisos de `rol_app`.
- Triggers: fecha de la póliza nunca anterior a `fecha_arranque`; mes cerrado
  rechazado; al menos dos líneas y cargos = abonos al aprobar; línea con un
  solo cargo o abono positivo; cuentas activas no agrupadoras de la misma
  empresa; una sola póliza activa por hecho; inmutabilidad de aprobadas y de
  sus líneas; una sola reversa activa; aprobación del sistema sólo con doble
  LISTO en el snapshot; aprobación humana sólo por el usuario de la sesión con
  rol fiscalista/administrador y distinto del capturador; cuentas con
  movimientos en pólizas no se desactivan ni cambian de tipo.
- Reversa sin datos y con datos documentada en el encabezado de cada
  migración.

## Comparación con el Libro de IVA

`GET /polizas/comparacion-iva` suma por `bloque_iva` las líneas aprobadas y
compara contra `iva.libro_iva` del mismo mes: causado neto contra
`causado.total_iva` y acreditable neto contra `acreditable.total_iva`,
agregando el IVA retenido diferido del mes y restando el liberado del mes
siguiente. Devuelve `coincide` por bloque y global, y la huella del Libro.
Un pago bloqueado o una propuesta sin aprobar no entran a saldos; la
comparación muestra la diferencia para revisión, no la esconde.

## Límites declarados de esta entrega

- No se implementa la captura guiada de la apertura al 1-ene-2027 (H7-F3). La
  tabla `apertura_saldos` y los triggers que rechazan pólizas anteriores a
  `fecha_arranque` están listos; un pago de factura anterior al arranque sin
  apertura aprobada se bloquea con `sin_apertura_aprobada` y, con apertura, se
  limita al saldo por documento.
- El traspaso de Banco en tránsito a Bancos, los movimientos bancarios y las
  pólizas de PUE pagadas/cobradas por banco son de H7-F5. H7-F2 deja el
  tránsito abierto hasta la conciliación, tal como pide C2/D29.
- El transporte v2 de pagos por pago con varias fechas (H7-F1.6) y la decisión
  D27 no se activan; el bloqueo está preparado.
- Activos fijos (D12), no deducibles (D14), IEPS/local (D10), cancelaciones
  después de aprobar (D8) y ajustes automáticos por cambio de Libro no se
  generan solos; se listan o bloquean para criterio del fiscalista. La
  reversa simple de una póliza aprobada sí está disponible.
- La confirmación de PUE pendiente registra motivo, importe y responsable;
  la lista de pendientes confirmados en la balanza/cierre se integra en H7-F3.
- Pruebas: `engine/pruebas_h7_f2.py` cubre O-4, D3, aprobación manual,
  permisos, facturas, REP de pago y cobro, tránsito, retenciones C3/E7-E25,
  nota de mes posterior, bloqueos D8-D11/D16, reversa y nueva generación,
  PUE pendiente, RLS y bitácora. La verificación completa se ejecuta con
  `scripts/verificar.py --sin-escritorio`.
