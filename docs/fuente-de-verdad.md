# Fuente de verdad y evidencia

Capa que responde **qué afirmamos de cada factura, con qué fuente se contrasta,
quién manda cuando dos fuentes no coinciden y si una diferencia es un hallazgo
real o un falso positivo**. Está implementada en `engine/verdad.py`, expuesta en
`/api/v1/verdad` y persiste por empresa con RLS en las tablas `verdad_*`
(migración `020_verdad.sql`).

**Una precisión honesta:** el sistema no crea verdad por sí mismo. La verdad se
ancla fuera de él: el XML original timbrado guardado con su huella SHA-256, el
recálculo aritmético determinista, el esquema oficial del SAT, la consulta de
estatus ante el SAT, los complementos de pago timbrados, el estado de cuenta
bancario y la orden de compra. Este módulo fija qué fuente manda sobre cada
hecho, muestra la evidencia de ambas partes y se niega a acusar cuando falta la
fuente.

## Jerarquía de fuentes

Mayor rango manda cuando dos fuentes discrepan sobre el mismo hecho. La copia
local es solo una afirmación derivada, nunca una autoridad.

| Orden | Autoridad (`autoridad`) | Rango | Qué decide |
|---|---|---|---|
| 1 | `sat_estatus` | 100 | Si el CFDI está vigente, cancelado o no encontrado ante el SAT |
| 2 | `xml_original` | 90 | Contenido del comprobante: UUID, RFC, fecha, moneda, método y forma de pago, subtotal, descuento, impuestos y total; validez del XML y del XSD |
| 3 | `recalculo` | 80 | Cuadre aritmético desde los conceptos: subtotal, IVA, IEPS, retenciones y total |
| 4 | `rep` | 70 | Pagos documentados en complementos de pago (parcialidades y saldo) |
| 4 | `banco` | 70 | Movimientos bancarios conciliados que respaldan la factura PUE o el REP de una PPD |
| 5 | `orden_compra` | 60 | Total y aprobación de la orden de compra registrada |
| 6 | `copia_local` | 10 | Lo que la base de datos afirma; se contrasta, no decide |

`GET /api/v1/verdad/fuentes` devuelve esta jerarquía y los causantes vigentes.

## Hechos y veredictos

Cada factura tiene un **expediente** con un hecho por cada dato verificable. Un
hecho guarda `valor_afirmado` (lo local), `valor_verdad` (lo que dice la fuente),
`autoridad`, `causante`, `motivo`, `evidencia` y, si hay contradicción, una
huella SHA-256 de esa contradicción concreta.

| Veredicto del hecho | Significado |
|---|---|
| `confirmado` | La fuente de mayor autoridad disponible coincide con lo afirmado |
| `consistente` | Hay evidencia suficiente y no contradice, aunque no cierra el 100 % (p. ej. un pago parcial documentado con REP) |
| `contradicho` | Dos fuentes reales no coinciden: es un hallazgo real, con causante |
| `no_verificable` | Falta la fuente o está caducada: es un dato faltante, no una acusación |
| `descartado` | Una persona revisó la contradicción y la descartó como falso positivo con motivo |

Causantes de una contradicción: `sistema` (la copia local o un dato derivado
falla), `emisor` (el comprobante o REP de origen no cuadra), `interno` (un
registro o acto de la propia empresa: OC sin aprobar, conciliación bancaria que
no cubre el total) y `dato_faltante` (falta fuente; se usa en
`no_verificable`).

### Hechos que se construyen por factura

| Hecho (`clave`) | Fuente que decide | Cuándo se confirma | Cuándo es contradicción | Cuándo es dato faltante |
|---|---|---|---|---|
| `huella_xml` | XML original | SHA-256 del archivo guardado igual a `facturas.xml_hash` | La huella no coincide (`sistema`) | No se encontró el XML original en el almacén |
| `uuid_cfdi`, `rfc_emisor`, `rfc_receptor`, `fecha`, `moneda`, `tipo_cambio`, `metodo_pago`, `forma_pago`, `subtotal`, `descuento`, `total`, `iva_trasladado`, `iva_retenido`, `isr_retenido`, `ieps` | XML original | El campo de la base coincide con el re-leído del XML, normalizado (dinero a 2 decimales, tipo de cambio a 6) | El campo difiere (`sistema`) | Solo aparecen si el XML se pudo leer; sin archivo no se inventan |
| `validez_xml` | XML original | El parser no reporta bloqueos (estructura, timbre, RFC, conceptos, objeto de impuesto) | Hay al menos un bloqueo del parser | — |
| `esquema_xsd` | XML original | El XML cumple los XSD oficiales del SAT (CFDI 4.0, timbre, pagos) | El SAT/XSD lo marca inválido (`emisor`) | Los esquemas no están disponibles o la clave no está en el catálogo local: **no se marca inválido por catálogo desactualizado** |
| `cuadre_aritmetico` | Recálculo | El recálculo desde conceptos coincide con subtotal, impuestos y total declarados | Tasa de IVA inválida, total o IVA que no cuadran, tipo de cambio 1 en moneda extranjera, nota de crédito sin origen, sin conceptos (`emisor`) | — |
| `estatus_sat` | SAT | La última consulta al SAT es reciente (≤ `AUDITORIA_VERDAD_DIAS_ESTATUS`, 30 días por omisión) y coincide con `facturas.estatus_sat` | La copia local dice un estatus y el SAT informa otro (`sistema`) | Nunca se ha consultado o la última consulta está caducada |
| `pagos_rep` | REP | Solo facturas PPD o con doctos: la suma de `ImpPagado` de sus REP es exactamente el total | Los REP suman más que el total (`emisor`) | Sin REP registrados (puede estar pendiente), o hay pagos en moneda distinta y no se suman sin conversión |
| `respaldo_bancario` | Banco | PUE: lo respaldado por conciliaciones de factura es igual al total al centavo. PPD: todos los REP que abonan a la factura tienen movimiento conciliado con diferencia cero | PUE: lo respaldado cubre menos o más que el total (`interno`). PPD: algún REP tiene movimiento conciliado con diferencia (`interno`) | PUE sin conciliación bancaria (no se afirma impago). PPD sin REP o con REP sin conciliar |
| `orden_compra` | Orden de compra | Solo si hay fila en `cotizaciones`: existe una OC aprobada con el mismo total al centavo | Ninguna OC aprobada coincide o la OC no está aprobada (`interno`) | La factura es en moneda extranjera (la OC no guarda moneda) |

Para `pagos_rep`, un pago parcial con REP queda `consistente` con el saldo
pendiente visible; no es una contradicción.

### Veredicto del expediente

| Veredicto | Regla |
|---|---|
| `con_contradicciones` | Hay al menos un hecho `contradicho` (no descartado) |
| `verificado` | Ningún `contradicho` y ningún `no_verificable`, con al menos un `confirmado` |
| `parcial` | Sin contradicciones abiertas, con algo confirmado o consistente y datos faltantes |
| `no_verificable` | No hay nada confirmado ni consistente |

## Cómo se evita el falso positivo

- **Sin fuente no hay acusación.** Si no hay consulta al SAT, la factura no se
  da por vigente ni por cancelada: el hecho es `no_verificable`. Si no hay
  movimiento bancario conciliado, no se acusa impago: es `no_verificable`.
- **Tolerancia cero al ruido de centavos.** Los importes se comparan en
  centavos exactos; un centavo de diferencia sí es una contradicción real y se
  muestra con su valor y su diferencia.
- **Catálogo local desactualizado no es XML inválido.** Si el XSD local no
  reconoce una clave, el hecho queda `no_verificable`, no `contradicho`.
- **Estatus caducado no verifica.** Una consulta al SAT con más de 30 días
  vuelve a dejar el hecho como `no_verificable` hasta actualizarla.
- **Cada contradicción dice de quién es la culpa.** Un fallo de la copia local
  (`sistema`) no se presenta como error del emisor; el XML original y su
  recálculo siguen confirmados.
- **Descarte humano, con motivo y atado a la evidencia.** Solo administrador o
  fiscalista pueden descartar una contradicción como falso positivo, con motivo
  de 10 a 500 caracteres y queda en la bitácora firmada. El descarte guarda la
  huella de la contradicción exacta: si cambia el valor local, la fuente o la
  autoridad, el descarte vence, el hecho vuelve a `contradicho` y el descarte
  viejo queda inactivo. Se puede reabrir a mano en cualquier momento.
- **No se descarta lo que no es contradicción.** Un hecho confirmado, no
  verificable o consistente no se puede marcar como falso positivo.

## API

Todas las rutas exigen sesión y respetan la empresa de la sesión (RLS). Sin
sesión responden `401`.

| Método y ruta | Rol | Uso |
|---|---|---|
| `GET /api/v1/verdad/fuentes` | cualquier rol | Jerarquía de autoridades, causantes y veredictos, y días de vigencia del estatus |
| `GET /api/v1/verdad/facturas/{uuid_cfdi}` | cualquier rol | Recalcula desde las fuentes y devuelve el expediente persistido de la factura |
| `POST /api/v1/verdad/facturas/{uuid_cfdi}/verificar` | cualquier rol | Igual que GET, explícito para forzar la verificación |
| `POST /api/v1/verdad/facturas/{uuid_cfdi}/hechos/{clave}/descartar` | administrador, fiscalista | Cuerpo `{"motivo": "..."}`: marca la contradicción como falso positivo revisado |
| `DELETE /api/v1/verdad/facturas/{uuid_cfdi}/hechos/{clave}/descarte` | administrador, fiscalista | Reabre la contradicción quitando el descarte activo |
| `POST /api/v1/verdad/periodo/verificar` | administrador, fiscalista, auditor | Cuerpo `{"anio": 2026, "mes": 11}`: verifica todas las facturas del mes y devuelve el resumen |
| `GET /api/v1/verdad/resumen?anio=2026&mes=11` | cualquier rol | Resumen del mes con los expedientes persistidos |

Respuesta de `GET /verdad/facturas/{uuid}`:

```json
{
  "factura_id": "…", "factura_uuid": "11111111-1111-1111-1111-111111111111",
  "veredicto": "parcial", "total_hechos": 21,
  "confirmados": 19, "consistentes": 0, "contradictorios": 0,
  "no_verificables": 2, "descartados": 0, "calculado_en": "2026-12-17T…",
  "hechos": [
    {
      "clave": "total", "etiqueta": "Total", "valor_afirmado": "1160.00",
      "valor_verdad": "1160.00", "veredicto": "confirmado",
      "autoridad": "xml_original", "autoridad_nombre": "XML original timbrado",
      "causante": null, "motivo": "La copia local coincide con el XML original.",
      "evidencia": [ { "fuente": "copia_local", "valor": "1160.00", "referencia": "facturas.total" },
                     { "fuente": "xml_original", "valor": "1160.00", "referencia": "01_pue_correcta.xml" } ],
      "huella_contradiccion": null
    }
  ]
}
```

Un hecho `descartado` agrega `descarte: {"motivo", "descartado_por",
"descartado_en"}`. Cada hecho `contradicho` trae `huella_contradiccion`.

Errores: `400` UUID o clave mal formados, motivo inválido, intento de descartar
un hecho que no es contradicción; `403` rol sin permiso; `404` factura, hecho o
descarte inexistente o de otra empresa; `422` cuerpo inválido.

El resumen del periodo devuelve `facturas`, `veredictos` (incluye
`sin_verificar`), `hechos` (totales), `contradicciones`, `falsos_positivos`,
`faltantes_por_clave` y `sin_verificar`.

## Integración automática

- **Worker:** al terminar una importación verifica las facturas creadas por ese
  trabajo (`verdad.verificar_importacion`). Si el trabajo importó un XML de
  factura, su expediente existe sin pedir nada. Un error al verificar no tumba
  la importación: se anota en `resultado["verdad_error"]` del trabajo.
- **Consulta de estatus SAT:** `POST /api/v1/sat/estatus/{uuid}` refresca el
  expediente de la factura en la misma transacción; el hecho `estatus_sat` pasa
  de `no_verificable` a `confirmado` (o a `contradicho` si la copia local no
  coincide).
- **Conciliación bancaria:** importar un estado, conciliar automático o manual,
  repartir y desconciliar refresca las facturas o REP afectados; el hecho
  `respaldo_bancario` refleja el cambio de inmediato.
- **A demanda:** `GET /facturas/{uuid}` siempre recalcula; para un mes completo
  se usa `POST /periodo/verificar`, y `GET /resumen` lee lo persistido.

## Base de datos

Migración `020_verdad.sql`. Las tres tablas tienen RLS habilitado y forzado con
política `tenant_id = tenant_actual()` y permisos para `rol_app`.

| Tabla | Contenido |
|---|---|
| `verdad_expedientes` | Un registro por factura: veredicto, conteos por veredicto, resumen y fecha de cálculo |
| `verdad_hechos` | Un registro por hecho de la factura: valores, veredicto, autoridad, causante, motivo, evidencia JSON y huella de contradicción |
| `verdad_descartes` | Descarte activo o histórico por hecho: huella de la contradicción descartada, valores, motivo, autor y fecha |

Los expedientes y hechos son derivados: se reemplazan al recalcular. Si un
hecho deja de aplicar (por ejemplo, falta el XML original), se borra de
`verdad_hechos` para no dejar evidencia vieja.

## Configuración

| Variable | Valor | Uso |
|---|---|---|
| `AUDITORIA_VERDAD_DIAS_ESTATUS` | entero, por omisión `30` | Días máximos de antigüedad de la última consulta al SAT para considerarla vigente; una consulta más vieja deja el estatus como `no_verificable` |

## Limitaciones de esta rebanada

- **Sin verificación criptográfica de sellos.** El módulo confirma la huella
  SHA-256 del XML, sus campos, el XSD y el recálculo; no valida todavía el
  sello del emisor, el sello del SAT, la cadena original ni los certificados.
  El estatus se consulta con el servicio público de estatus del SAT (o el PAC
  simulado en pruebas); el adaptador directo del SAT aún no se valida con un
  RFC y e.firma reales.
- **La verdad es la evidencia disponible.** Si el SAT no ha sido consultado o
  el banco no está conciliado, el hecho es `no_verificable`; no es una
  afirmación de que el estatus sea vigente ni de que la factura esté impaga.
- **Orden de compra solo si está registrada.** Si no hay fila en
  `cotizaciones` no se crea un hecho de OC (la política de OC obligatoria vive
  en las puertas G4). La OC no guarda moneda: las facturas en moneda extranjera
  no se comparan. La comparación es al centavo, consistente con la tolerancia
  cero por omisión de servicios en la conciliación.
- **REP en moneda distinta.** Si los doctos vienen en una moneda distinta a la
  de la factura, el hecho es `no_verificable`; no se suman importes sin
  conversión.
- **Facturas sin XML.** Facturas capturadas solo desde PDF o Excel no tienen
  XML original en el almacén: sus hechos de campos y recálculo no existen y la
  huella queda `no_verificable`.
- **Sin pantalla de escritorio todavía.** La app de escritorio aún no muestra
  el expediente de verdad ni permite descartes; esta rebanada entrega API,
  persistencia, integración con worker/SAT/banco y pruebas. La bitácora firmada
  ya registra los descartes y reaperturas.
- **No contrasta contra libro de IVA ni contabilidad.** El cuadre del libro de
  IVA y la clasificación contable siguen en sus módulos; integrarlos como
  hechos de verdad es el siguiente paso natural.

## Pruebas

`python engine/pruebas_verdad.py` (con PostgreSQL y `DATABASE_URL` o `.env`
con `POSTGRES_PASSWORD`; recordar detener API y worker de Compose para no
compartir la base). Cubre:

- **Unidad:** jerarquía de fuentes, causantes, huella estable de contradicción
  que cambia con valor o autoridad, conteo de veredictos, normalización de
  importes y meses bisiestos.
- **Integración:** el worker crea 11 expedientes al importar 11 facturas;
  factura PUE correcta con 19 hechos confirmados y 2 no verificables; PPD con
  REP completo confirmado y con pago parcial `consistente` con saldo;
  estatus SAT sin consulta `no_verificable`, al consultarlo `confirmado`,
  copia local contra SAT como `contradicho` con causante `sistema`, y consulta
  de 45 días como `no_verificable`; copia local con un centavo de más como
  contradicción real, descarte con motivo y rol autorizado, vencimiento
  automático del descarte al cambiar la evidencia, reapertura manual y
  bitácora firmada válida; respaldo bancario al centavo confirmado, conciliación
  manual con diferencia como contradicción y desconciliación que la resuelve;
  orden de compra aprobada confirma, con otro monto o sin aprobar contradice y
  en moneda extranjera no se compara; resumen del mes (1 verificada, 6
  parciales, 4 con contradicciones y 6 hechos contradichos), datos faltantes
  contados, mes vacío y aislamiento por empresa y RLS; XML ausente deja el
  hecho `no_verificable` y borra los hechos viejos de la base.
