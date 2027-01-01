# Paneles de monitoreo, análisis y control manual (Auditoría)

Rama `feat/paneles-control-d0a44a4` desde `d0a44a4ec54a863ee059ddc12d704e8e3b77304d`, separada de
`fix/criterios-iva-70a04d6`. Sin PR, merge, deploy, SQL en producción ni datos de producción.
Migraciones aditivas `046_paneles_control.sql` y `047_paneles_procedencia_latido.sql` (ambas con reversa en comentarios).

## Paso 1. Inventario: qué cubre ya cada punto y qué faltaba

| Punto | Lo que ya existía | Lo que faltaba | Dónde quedó |
|---|---|---|---|
| A. Monitoreo por etapa | «Flujo en vivo» con las 9 etapas reales (`flujo.ETAPAS`), conteo por estado en `GET /api/v1/flujo`, mapa `FlujoMapa.tsx`, ficha y avisos en `FlujoVista.tsx`, eventos en `flujo_eventos` (`engine/flujo.py`, `engine/api_flujo.py`) | En espera, en proceso, terminadas, alerta y error por etapa; tiempo promedio; la más atrasada; aviso por etapa atorada y por worker sin latido; lista de CFDI por etapa y recorrido completo con hora, resultado y motivo; no mostrar «todo bien» sin datos recientes | `engine/paneles_monitoreo.py`, `engine/api_paneles.py`, `engine/paneles.py`, `escritorio/src/MonitoreoVista.tsx`, latido en `engine/worker.py` |
| B. Análisis | Bandeja y detalle de facturas con filtros (`api_negocio.py`), excepciones y hallazgos, resumen del flujo; Contabilidad tiene su estado de resultados y su cierre | Por empresa y periodo: volumen, aprobados, alertas, bloqueos, causas frecuentes, proveedores con más incidencias y resolución automática/manual; cada cifra abre exactamente los CFDI que la forman | `engine/paneles_analisis.py`, `engine/api_paneles.py`, `escritorio/src/AnalisisVista.tsx` |
| C. Control manual | Reintento de trabajos fallidos (`POST /api/v1/trabajos/{id}/reintentar`), cambio de estado de hallazgos/excepciones, clasificación manual y parámetros de Contabilidad, descartes de Fuente de verdad, cierre y reapertura de mes en Contabilidad | Pausa/reanudación del proceso automático por empresa; parámetros seguros con anterior/nuevo; ajuste manual de resultado o clasificación con motivo, conservando automático y manual con vigente visible; deshacer; reproceso de un CFDI desde una etapa; bitácora de todo; bloqueo en mes cerrado | `engine/paneles_control.py`, `engine/api_paneles.py`, `db/migraciones/046_paneles_control.sql`, `escritorio/src/ControlManualVista.tsx` |

## Decisiones de implementación

- **Permisos en servidor:** cualquier rol autenticado (administrador, fiscalista, auditor, capturista) consulta
  monitoreo y análisis dentro de su empresa. Solo **administrador y fiscalista** pausan, cambian parámetros,
  ajustan, deshacen o reprocesan. La RLS y el `tenant_id` de la sesión aíslan cada empresa; otra empresa recibe
  404 o listas vacías.
- **Decisión de Angel (24-dic-2026):** se mantiene esa regla: administrador y fiscalista ajustan, deshacen,
  pausan y reprocesan; auditor y capturista solo consultan.
- **Pausa (decisión de Angel, 24-dic-2026):** el worker deja de reclamar trabajos automáticos y también las
  cargas manuales nuevas (importaciones) mientras la empresa esté pausada; el usuario ve el motivo en el aviso
  de la carga y en el panel. Los reprocesos manuales encolados desde el panel sí se ejecutan; la pausa no
  modifica trabajos ya en curso. Al reanudar, lo encolado se procesa una sola vez.
- **Ajuste manual (decisión de Angel, 24-dic-2026):** vive en `flujo_ajustes_manuales`; no toca el XML ni borra
  `auditorias`/`hallazgos`. Se guarda el resultado automático en el ajuste y la pantalla muestra ambos con su
  fuente (`automatico`/`manual`). Un **LISTO puesto a mano cuenta como listo en la bandeja**: el conteo, los
  filtros (`estado=LISTO`) y los paneles usan el resultado vigente y coinciden; la bandeja distingue que es
  manual con quién, cuándo y motivo, conserva el resultado automático y, al deshacer, el CFDI vuelve a su
  estado anterior y los conteos se corrigen. En mes cerrado sigue bloqueado. Un ajuste de clasificación también
  se refleja en la cuenta de la bandeja. Un ajuste nuevo del mismo tipo reemplaza al anterior (queda como
  `reemplazado`); deshacer lo anula y vuelve a quedar vigente el automático. Todo queda en `bitacora` con quién,
  cuándo, valor anterior, valor nuevo y motivo.
- **Reproceso:** se encola en `trabajos` con tipo `reproceso_factura`; el worker reconstruye la factura y su
  contexto desde la base, corre la cadena de puertas y guarda una auditoría nueva (nunca modifica la anterior
  ni el XML). Registra eventos de flujo solo desde la etapa elegida hasta dictamen y no pisa ajustes manuales.
- **Mes cerrado:** antes de ajustar, deshacer o reprocesar se consulta `cierres_contables_estado` por la fecha
  de la factura y se responde 409 con el aviso de reabrir. En instalaciones donde Contabilidad vive en otra base
  lógica, esa tabla puede no tener filas en la base de Auditoría; la foto cerrada de Contabilidad sigue siendo
  inmutable y su edición se bloquea en su propio servicio. Queda anotado como límite de despliegue.
- **Parámetros seguros:** solo `umbral_etapa_minutos` (5 a 1440) y `umbral_worker_segundos` (15 a 3600). No
  existe ningún interruptor para P1, P2 ni otros criterios fiscales pendientes.
- **Monitoreo:** usa los eventos de `flujo_eventos` y un latido global por servicio en
  `flujo_worker_latido`. Sin latido reciente o sin eventos recientes, `datos_recientes` es falso y se muestra
  alerta; nunca se pinta «todo bien» sin datos frescos. Las duraciones son la diferencia entre eventos
  consecutivos de la misma factura.
- **Análisis:** las categorías son excluyentes (aprobados, alertas, bloqueos, sin auditoría) y siguen el
  resultado vigente; un ajuste manual de resultado mueve la factura entre categorías. Causas y proveedores
  cuentan CFDI distintos y sus enlaces usan el mismo cálculo que las cifras. Resolución: `solo` (aprobado sin
  ajuste), `a_mano` (tiene ajuste vigente), `pendientes` (resto).

## Endpoints (solo servicio Auditoría)

- `GET /api/v1/paneles/monitoreo`
- `GET /api/v1/paneles/monitoreo/etapas/{etapa}/facturas`
- `GET /api/v1/paneles/monitoreo/facturas/{uuid_cfdi}`
- `GET /api/v1/paneles/analisis?anio=&mes=`
- `GET /api/v1/paneles/analisis/facturas?anio=&mes=&grupo=&codigo=&gate=&rfc_emisor=&resolucion=`
- `GET /api/v1/paneles/control`
- `PUT /api/v1/paneles/control/automatico` `{ pausado, motivo }`
- `PUT /api/v1/paneles/control/parametros` `{ umbral_etapa_minutos?, umbral_worker_segundos? }`
- `GET /api/v1/paneles/control/ajustes?uuid_cfdi=`
- `GET /api/v1/paneles/control/facturas/{uuid_cfdi}`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/ajustes` `{ tipo, valor, motivo }`
- `POST /api/v1/paneles/control/ajustes/{id}/deshacer` `{ motivo }`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/reprocesar` `{ desde_etapa, motivo }`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/reintentar` (alias; por omisión desde `recepcion`)

## Pruebas y capturas

- `python engine/pruebas_paneles.py`: integración con PostgreSQL local; cubre monitoreo, atraso, worker sin
  latido, permisos, aislamiento, parámetros, pausa, ajuste/deshacer, reproceso desde g3, XML intacto, mes
  cerrado y cifras de análisis contra sus listas.
- Capturas de ejemplo (build del escritorio con API simulada en el navegador, sin datos reales) en
  `docs/capturas-paneles/`: monitoreo, recorrido, control manual y análisis. Script reproducible:
  `node escritorio/scripts/capturas_paneles.mjs`.

## Corrección tras revisión intermedia c-my2ihm5c-f782 (NO APTA)

- **M1:** se añadió `facturas.procedencia` (migración 047) y la ingesta guarda el origen real; el reproceso relee esa procedencia y ya no deduce «excel» de `desglose_impuestos`. Un XML sin conceptos conserva al reprocesar el mismo estado y códigos que al importar (`13_sin_conceptos.xml`: EXCEPCIÓN con FISCAL_SIN_CONCEPTOS, SUBTOTAL, IVA, TOTAL).
- **M2:** las causas frecuentes cruzan los hallazgos con `auditoria_id` (no con el id de la factura); la prueba exige causas no vacías y totales exactos.
- **M3:** la cifra Volumen es el total del periodo y su enlace abre esos mismos CFDI; la prueba valida cifra = total = lista.
- **B1:** el detalle expone `periodo_cierre` con estado `cerrado`, `abierto` o `no_verificable`. Si la tabla no existe o no hay fila del periodo en esta base, la pantalla avisa «no verificable aquí» y pide confirmar en Contabilidad; ya no aparenta abierto.
- **B2 (actualizado por decisión de Angel):** un LISTO manual cuenta como listo en la bandeja y en los paneles; la bandeja lo marca como manual, muestra quién, cuándo y motivo, conserva el resultado automático y al deshacer corrige los conteos. La recomendación inicial de dejarlo solo informativo se descartó por decisión de Angel.
- **B3:** al reprocesar se arrastran estado y nota de hallazgos aceptados/resueltos de la auditoría anterior que vuelvan a aparecer con el mismo gate y código.
- **B4:** el evento `panel_factura_reprocesada` usa el usuario del trabajo.
- **B5:** ajustar y encolar reproceso bloquean la fila de la factura (`FOR UPDATE`); los conflictos simultáneos responden 409 y queda un solo ajuste vigente y un solo trabajo en cola.
- **B6:** identificadores inválidos o con carácter nulo responden 422/404, no 500.
- **B7 (confirmado por decisión de Angel):** la pausa SÍ detiene también las cargas manuales nuevas; se conserva y la pantalla lo aclara, además de mostrar el motivo en el aviso de la carga. Los reprocesos de facturas siguen disponibles. Al reanudar se procesa sin perder ni duplicar.
- **B10:** la duración promedio solo une etapas consecutivas del mismo trabajo (un reproceso parcial no mezcla tiempos viejos) y el silencio sin nada pendiente no genera falsa alerta.
- **B11:** `monto_total` suma solo ingresos vigentes en MXN; se agrega `montos_por_moneda` y el monto por proveedor también es MXN de ingresos vigentes.
- **B12:** un ajuste solo de clasificación no marca como resuelto a mano un CFDI bloqueado.
- **B13:** `rol_app` solo puede leer `flujo_worker_latido`; el latido lo escribe el worker con el dueño de la base.
- **Pendientes bajos no incluidos en esta corrección:** B8 (latido durante un trabajo largo) y B9 (cargar toda la empresa al reprocesar una factura) quedan documentados para una iteración posterior.

## Decisiones de Angel del 24-dic-2026 (tarea c-my2jai2j-93d4)

1. **Pausa por empresa:** sí detiene también las cargas manuales; se conserva el comportamiento actual. Con la
   empresa pausada, una carga manual queda pendiente sin procesarse y el usuario ve el motivo (respuesta
   `empresa_pausada`/`aviso_pausa` y panel de control). Al reanudar se procesa una sola vez, sin pérdida ni
   duplicados. Otra empresa no se afecta.
2. **LISTO puesto a mano:** sí cuenta como listo en la bandeja. `GET /api/v1/facturas`, sus conteos y filtros
   usan el resultado vigente (ajuste manual sobre automático); el detalle y la fila distinguen que es manual,
   con quién, cuándo y motivo. El XML y la auditoría automática se conservan; deshacer devuelve el estado
   anterior y corrige los conteos; el mes cerrado sigue bloqueado. Los paneles de análisis y control usan el
   mismo resultado efectivo.
3. **Roles:** sin cambios: administrador y fiscalista ajustan, deshacen, pausan y reprocesan; auditor y
   capturista solo consultan.

## Correcciones de la revisión de openbot-vm sobre 24c5ca3 (M1, M4 y B6)

- **M1 (históricos sin procedencia):** `facturas.procedencia` es NULL en las filas anteriores a la 047. Al
  reprocesar una de ellas, si `desglose_impuestos` no permite deducir XML, se busca el archivo original en el
  almacén (`trabajos` por `sha256` o por el `importacion_id` de `importacion_archivos`) y se clasifica por su
  contenido real, incluso dentro de un ZIP. El origen recuperado se persiste en `facturas.procedencia`. Si no
  hay archivo guardado y no se puede saber el origen, el reproceso se rechaza con 409
  (`procedencia_desconocida`) sin crear auditoría nueva, y se pide volver a cargar el archivo original.
  Así un XML sin conceptos o un PUE con forma 99 anterior a la 047 conservan sus bloqueos al reprocesar.
- **M4 (arrastre uno a uno):** las decisiones previas (aceptado, en revisión, resuelto o con nota) se
  emparejan una a una con el hallazgo equivalente por gate, código, mensaje, esperado y encontrado, con
  normalización de decimales (`0.150000` y `0.1500` son iguales). Solo se arrastra si hay una única
  correspondencia; estado, nota, autor y fecha se conservan. Si el mensaje o los importes cambian, el nuevo
  hallazgo queda abierto; un hallazgo marcado `resuelto` que reaparece se reabre (`abierto`).
- **B6 restante:** los UUID se normalizan con `str(UUID(...))` (acepta `urn:uuid:...`) y se rechazan con 422
  los caracteres nulos en valor, motivo, rutas de monitoreo y filtro de ajustes; el filtro de ajustes también
  normaliza el UUID.

## M5: el LISTO manual no tapa bloqueos nuevos (revisión de `74fbea2`, tarea c-my2jkp06-95bc)

- Al crear un ajuste manual de resultado se guarda en `resultado_automatico` la auditoría vigente y el
  detalle de sus bloqueos (gate, código, mensaje, esperado, encontrado), no solo los conteos.
- Al consultar la bandeja o el panel de control se compara la auditoría automática actual con la guardada
  en el ajuste LISTO vigente. Si aparecen bloqueos nuevos o distintos (por ejemplo tras reimportar o
  reprocesar con una cancelación sobrevenida), se devuelve `cambio_despues_ajuste=true`,
  `bloqueos_nuevos_despues_ajuste`, `bloqueos_nuevos_detalle` y `aviso_cambio_ajuste`, y esos bloqueos se
  cuentan en `bloqueos_abiertos` aunque el resultado vigente siga siendo LISTO manual. La bandeja y el
  panel de control muestran el aviso «Cambio después del ajuste».
- Sin cambios en los bloqueos respecto al momento del ajuste, el LISTO manual sigue sin aviso y con
  `bloqueos_abiertos=0`. La decisión de Angel sobre si un bloqueo nuevo debe mantener LISTO con aviso o
  volver a EXCEPCION queda pendiente; el aviso y el conteo funcionan en ambos casos.
- `GET /api/v1/excepciones` y `/api/v1/hallazgos` marcan cada hallazgo con `factura_listo_manual`,
  `factura_estado_efectivo`, `factura_estado_automatico` y `factura_fuente_estado`.
- `GET /api/v1/agente/facturas` y `/api/v1/agente/facturas/{uuid}` exponen el estado efectivo en
  `estado_auditoria` y además `estado_automatico` y `fuente_estado`, igual que la bandeja.
- El detalle de la bandeja marca la cuenta manual (`cuenta · manual`) y el panel de control muestra el
  chip manual en la cuenta.


## Regla de Angel (25-dic-2026): todo LISTO con bloqueo posterior regresa a revisión

- Aplica al LISTO automático y al LISTO manual. Si después de estar LISTO aparece un bloqueo
  (cancelación SAT, reproceso, reimportación, complemento o nota posterior, duplicado o cambio de
  criterio), la factura pasa a `EXCEPCION` como estado de revisión hasta que un rol autorizado
  (`administrador` o `fiscalista`) la revise y la vuelva a marcar LISTO con motivo.
- La migración `048_regresos_revision_uuid.sql` crea `flujo_regresos_revision`: guarda el regreso
  vigente por factura, su origen (`automatico` o `manual`), el `ajuste_id` anterior si lo hubo, los
  bloqueos que lo causaron, el estado anterior (`LISTO`) y `desde`. Al volver a marcar LISTO con
  motivo el regreso queda `revisado`; al deshacer el ajuste relacionado queda `anulado`. No se borra
  historial: los ajustes anteriores quedan como `reemplazado` o `anulado` con quién, cuándo y motivo.
- En el LISTO manual solo cuentan los bloqueos nuevos o distintos respecto a la foto del ajuste; los
  que ya existían al ajustar no la regresan y el mismo bloqueo ya revisado no vuelve a regresarla.
  La comparación es por cantidad (B19) para no perder bloqueos idénticos repetidos.
- Bandeja, detalle, control, filtros `estado=LISTO|EXCEPCION` y análisis usan el estado efectivo:
  sale de listos y entra a excepciones. La respuesta incluye `regreso_revision` (origen, desde,
  `estado_anterior`, `bloqueos_detalle`, aviso), `en_revision_por_bloqueo` y `regresada_en`.
- Mes cerrado: el bloqueo sobrevenido se señala en revisión sin tocar la foto ni las cifras del
  cierre; el ajuste manual en mes cerrado sigue requiriendo reabrirlo (regla previa).
- A1: el folio guardado no se modifica. Las búsquedas de factura comparan `lower(uuid_cfdi)` y el
  índice funcional `facturas_tenant_uuid_lower_idx`; control, monitoreo, reproceso, ajustes, filtro
  de ajustes, bandeja, detalle y agente aceptan mayúsculas, minúsculas o `urn:uuid:`.
- M1: al recuperar la procedencia de históricos se elige primero el documento cuyo `sha256` coincide
  exactamente con `xml_hash` entre todos los archivos guardados (incluido ZIP); se ignoran trabajos
  fallidos y archivos `ERROR_BD`/descartados; un Excel suelto se reconoce antes de abrirlo como ZIP;
  en Excel/CSV se comprueba que el folio aparezca en sus filas; ante ambigüedad o contenido
  sustituido se responde 409 `procedencia_desconocida` sin crear auditoría.

- Al ingerir un complemento de pago posterior, el worker reaudita las facturas LISTO referidas por sus documentos para detectar bloqueos nuevos y registrarlos como regreso a revisión; un fallo de esa reauditoría no tumba la importación ya guardada.


## Revisión intermedia N1-N7 y segunda revisión obligatoria (25-dic-2026)

### N1 rendimiento de bandeja y análisis
- La última consulta SAT por factura se busca por `factura_id` con el índice
  `sat_estatus_cfdi_factura_idx (tenant_id, factura_id, consultado_en DESC, id DESC)`.
  La bandeja y el análisis dejan de hacer `lower(uuid_cfdi)` por factura.
- Medición local con rol_app, 6000 facturas y 6000 consultas SAT: bandeja
  alrededor de 0.25 s y análisis alrededor de 0.27 s (límite de aceptación < 1 s).
### N2 complemento con factura sin origen
- `reauditar_facturas_afectadas` aísla cada factura en su propia transacción.
  Si una no tiene procedencia recuperable, no corta el ciclo: registra un
  regreso a revisión con bloqueo `REAUDITORIA_NO_VERIFICABLE` y aviso, y sigue
  con las demás. Ambas quedan en EXCEPCION aunque la primera no se pueda reauditar.
### N3 datos previos y ajustes sin detalle
- La pasada posterior a la migración `reconciliar_listos_historicos` reaudita
  facturas LISTO históricas (incluidas las afectadas por complementos malos ya
  guardados) y registra su regreso. `ejecutar_pasada_posterior_migracion` corre
  una sola vez por worker y deja marca en `flujo_pasadas_panel`.
- Un ajuste viejo sin `bloqueos_detalle` se trata de forma conservadora: si hay
  cualquier bloqueo vigente, la factura regresa a revisión (no se puede demostrar
  que ya existiera al ajustar). Al reprocesar se materializa el regreso.
- El análisis incluye los hallazgos automáticos completos para comparar igual que
  el panel de control.
### N4 y N6 expresión compartida
- Bandeja y agente usan `ESTADO_EFECTIVO_SQL` de `paneles.py`: una cancelación ya
  revisada con LISTO manual no queda EXCEPCION en el agente mientras el resto la
  muestra LISTO. Una factura sin auditoría cancelada y revisada se ve igual en
  bandeja, detalle, control, análisis y agente, y se puede volver a marcar LISTO
  con motivo (antes daba 409 sin cambio).
### N5 folios en mayúsculas
- SAT (consulta e historial), tratamiento de IVA (poner y quitar) y fuente de
  verdad (expediente, verificar, descartar y reabrir) comparan con
  `lower(uuid_cfdi) = lower(%s)` sin cambiar el folio guardado.
### N7 reimportación con OC aprobada
- Al guardar un lote se completa el contexto con cotizaciones, pagos y
  complementos ya guardados de la empresa; reimportar un XML no inventa
  `CONC_SIN_OC` si la OC aprobada ya existe.
### Segunda revisión obligatoria antes de cerrar el mes (regla de Angel)
- Texto de Angel (25-dic-2026, 2:22 AM UTC-6): «que se haga una re revisión antes
  de cerra mes para colaborara, hasta todas las sfacturas no tenga un segundo
  "listo" no se ciera el mes». Antes de cerrar se corrobora cada factura; mientras
  a una le falte el segundo LISTO, el mes no se cierra.
- La migración `049_paneles_revision_cierre.sql` crea `flujo_segunda_revision`:
  segundo LISTO separado del primero, con origen (`usuario` o `sistema`), quién o
  qué lo dio, email/nombre, cuándo, motivo y huella del resultado. No sustituye al
  primer LISTO ni toca XML ni importes. Al invalidarse queda en historial como
  `anulada`.
- Decisión de Angel (25-dic-2026, 2:26 AM, textual «sistema y persona
  distinta»): el segundo LISTO requiere dos pasos, nueva auditoría del sistema
  y después confirmación de una persona con rol que ya pueda ajustar
  (`administrador` o `fiscalista`), distinta de quien dio el primer LISTO. El
  servidor compara identificadores de usuario, no nombres. Si el primer LISTO
  fue automático (sistema), cualquier persona autorizada puede confirmar. Si la
  única persona autorizada dio el primer LISTO, no puede confirmar y el mes no
  cierra hasta que exista otra persona; la pantalla lo explica. El detalle está
  en la sección «Segunda revisión en dos pasos y calendario de cierre».
- Endpoints: `GET /api/v1/paneles/control/segunda-revision?anio=&mes=&solo_faltan=`
  devuelve avance (`con_segunda_revision`, `total`, `faltan`, porcentaje y por
  factura estado, auditoría del sistema, confirmación y motivo de falta);
  `POST /api/v1/paneles/control/facturas/{uuid}/segunda-revision/sistema`
  ejecuta o reutiliza la auditoría del sistema; `POST
  /api/v1/paneles/control/facturas/{uuid}/segunda-revision` confirma con una
  persona distinta. Roles de lectura ven el avance; solo administrador o
  fiscalista ejecutan la auditoría del sistema y confirman.
- Se pierde el segundo LISTO al regresar a revisión por cualquier bloqueo, al
  reprocesar o reimportar con resultado distinto, o al crear/deshacer un ajuste
  manual. Reprocesar sin cambiar el resultado lo conserva. En mes reabierto, toda
  factura que haya cambiado necesita de nuevo su segundo LISTO.
- El cierre en Contabilidad comprueba dentro de la misma transacción que todas
  las facturas del periodo tengan segunda revisión vigente y que no estén en
  revisión. Si falta alguna responde 409 `segunda_revision_faltante` con la lista
  de UUID y motivo (`sin_segunda_revision`, `excepcion`, `en_revision`,
  `sin_auditoria`). Los meses ya cerrados antes del cambio permanecen cerrados y
  no se rellenan segundas revisiones que nadie dio. El puente copia al espejo de
  Contabilidad la segunda revisión vigente que reporta Auditoría y la retira si
  deja de estar vigente.
- Pantalla: Control manual muestra el avance «N de M», filtro de faltantes y
  botón para dar el segundo LISTO; Contabilidad muestra al rechazar el cierre
  cuáles facturas lo impiden y por qué.


## Segunda revisión en dos pasos y calendario de cierre (25-dic-2026)

Esta sección completa y, donde haya diferencia, prevalece sobre el resumen
anterior de la regla del segundo LISTO.

### Calendario de cierre por empresa y mes
- `flujo_cierre_fechas` guarda la fecha prevista de cierre por empresa y mes;
  si no se configuró, se usa el último día del mes.
- `flujo_cierre_parametros` guarda los días hábiles de anticipación por empresa
  (5 por omisión, configurable entre 1 y 30).
- La segunda revisión inicia `dias_habiles` días hábiles antes de la fecha
  prevista. Se cuentan de lunes a viernes en la zona `America/Mexico_City`; por
  ahora no se descuentan feriados oficiales.
- Cada cambio de fecha o de días queda en
  `flujo_cierre_calendario_historial` con quién, cuándo, valor anterior, valor
  nuevo y motivo. Endpoints: `GET /api/v1/paneles/control/calendario-cierre?anio=&mes=`
  y `PUT /api/v1/paneles/control/calendario-cierre/{anio}/{mes}` (solo
  administrador o fiscalista).
- Si el servicio estaba apagado el día de inicio, la primera corrida del worker
  alcanza a todas las facturas LISTO del periodo; la corrida es idempotente y
  no duplica auditorías ni confirmaciones. Mientras la empresa está en pausa,
  el ciclo automático espera.
- Las facturas que llegan, cambian o se corrigen después del inicio pasan por
  los dos pasos conforme quedan LISTO; no esperan al último día.
- Mover la fecha prevista o no alcanzar el tiempo no fuerza el cierre: el mes
  sigue sin cerrar mientras falte una confirmación.

### Dos pasos obligatorios y orden
1. **Auditoría del sistema**: se vuelve a auditar la factura con las reglas
   vigentes y se guarda en `flujo_segunda_revision_auditoria` la fecha, la
   versión de reglas (`VERSION_REGLAS`), el resultado automático y efectivo,
   los hallazgos, la huella del resultado y la huella de la factura. La
   auditoría del sistema por sí sola no marca la segunda revisión como
   completa.
2. **Confirmación de una persona distinta**: se guarda en
   `flujo_segunda_revision` con origen `usuario`, quién, cuándo, motivo,
   huellas y la referencia a la auditoría del sistema. El servidor rechaza a
   quien dio el primer LISTO cuando ese primer LISTO fue un ajuste manual; si
   fue automático, el primero lo dio el sistema y cualquier administrador o
   fiscalista puede confirmar.
- Si la factura cambia después de la auditoría del sistema (por ejemplo cambia
  su XML o su versión), se invalidan la auditoría del sistema y la
  confirmación anteriores: hay que repetir los dos pasos. Un bloqueo nuevo en la
  nueva auditoría regresa la factura a EXCEPCION y no se puede confirmar.
- Si una aceptación manual con motivo de la primera revisión sigue vigente, la
  segunda persona debe escribir su propio motivo (mínimo 5 caracteres); no se
  copia el de la primera. La aceptación vale solo para ese bloqueo concreto y
  esa versión de la factura (`version_factura` guardada en la foto del ajuste).
  Un bloqueo distinto o posterior, o un cambio de versión, la regresa a
  EXCEPCION. Aceptar no corrige datos, no toca XML ni vuelve acreditable un IVA
  que el motor rechaza.
- Reprocesar o reimportar la factura: la auditoría del sistema y la confirmación se invalidan
  en ajustes manuales nuevos o deshechos, al cambiar el resultado de una
  reauditoría/reproceso/reimportación y al regresar a revisión por cualquier
  bloqueo. Reprocesar sin cambiar resultado ni versión conserva ambas.

### Qué facturas necesitan segunda revisión (respuestas de Angel, 2:37 AM)
- **Canceladas y traslados (tipo T)**: no detienen el cierre; salen en la lista
  aparte `excluidas` con motivo `cancelada` o `traslado`. La cancelación solo
  excluye si la última consulta al SAT guardada en `sat_estatus_cfdi` dice
  `cancelado`; una cancelación puesta solo por una hoja de cálculo no excluye y
  necesita revisión. Si una factura se cancela después del segundo LISTO,
  primero regresa a revisión por la regla vigente; deja de bloquear y pasa a
  excluidas cuando alguien la revisa con motivo.
- **Facturas en dólares u otra moneda**: sí necesitan la segunda revisión. Las
  cifras del cierre no cambian: las monedas distintas de MXN siguen como hoy y
  no se suman como pesos.
- **Emitidas a clientes**: sí necesitan la segunda revisión; no se les exige
  orden de compra. Solo se quitó ese requisito; las demás puertas siguen
  igual. En el contexto de auditoría se compara el RFC emisor con el de la
  empresa (`Contexto.rfc_empresa`).
- **Sin orden de compra o con error del proveedor**: pueden aceptarse con
  motivo escrito en la primera revisión (LISTO manual) y luego confirmarse con
  motivo propio de la persona distinta. No se convierte en un atajo general:
  otro bloqueo o un bloqueo posterior vuelve a EXCEPCION.
- **No encontradas en SAT y de total cero**: sí pasan por la segunda revisión;
  no se excluyen. Solo `cancelada` y tipo `T` se excluyen.

### Cierre entre las dos bases
- Al cerrar en Contabilidad, si hay conexión activa con Auditoría, Contabilidad
  pide a Auditoría una constancia viva de segunda revisión
  (`POST /api/v1/puente/segunda-revision/constancia`). La constancia incluye
  resumen (`requeridas`, `excluidas`, `faltantes`), hora de generación y
  vencimiento corto (5 minutos). Si Auditoría no responde, la constancia está
  vencida o llega vieja, Contabilidad se niega a cerrar (`segunda_revision_no_disponible`
  o `segunda_revision_dato_vencido`). No usa la copia espejo como sustituto.
- Mientras la constancia está vigente, Auditoría rechaza ajustes, deshacer,
  reproceso y nuevas cargas que afecten ese periodo (`cierre_en_curso`), para
  que no cambie una factura entre la verificación y la foto. Al cerrar, la
  constancia se marca usada; si el cierre falla, se libera.
- El cierre sin IVA también pide la constancia de segunda revisión: no hay
  atajo por `sin_iva`.
- Al cerrar o reabrir, Contabilidad avisa a Auditoría
  (`POST /api/v1/puente/cierre/aviso`). Además, si Auditoría tiene conexión
  activa con Contabilidad, consulta el cierre en vivo
  (`GET /api/v1/puente/cierre/estado`). Si la consulta falla con conexión
  configurada, Auditoría bloquea ajustes y reprocesos (`cierre_no_verificable`);
  no supone abierto. Con el mes cerrado en Contabilidad, LISTO, deshacer y
  reproceso en Auditoría responden 409; tras reabrir vuelven a funcionar.
- La carga de facturas en Contabilidad toma un candado compartido por periodo
  (`bloquear_lectura_cierre`) que se contrapone al candado exclusivo de cierre y
  reapertura; así una importación o sincronización no cruza la foto a medias,
  también en cierres sin IVA. Las cargas en Auditoría toman el candado
  compartido de su periodo (`bloquear_cambio_periodo`) y se rechazan si hay
  constancia vigente o cierre local; la constancia toma el exclusivo con la
  misma clave, de modo que no se cuela un cambio entre la comprobación y el
  guardado.
- El puente sigue copiando la confirmación vigente al espejo de Contabilidad
  para consulta, pero la comprobación de cierre usa la constancia viva.

### Correcciones del dictamen c-my2sm0l6-4680 (25-dic-2026)
- **A1, concurrencia con el cierre**: ajustes, deshacer, auditoría del sistema,
  confirmación, reproceso y cargas en Auditoría toman el candado compartido
  asesor por empresa y mes; la constancia toma el exclusivo, vuelve a revisar
  bajo el candado y lo sostiene hasta el commit. En lotes largos la carga
  vuelve a comprobar la constancia y el cierre local al guardar cada archivo.
- **A2, hojas contra XML y cancelación con evidencia**: un PDF, Excel, CSV o
  lectura OCR no modifica una factura que ya tiene XML (o procedencia
  desconocida); queda como archivo descartado en la importación. La exclusión
  por cancelada exige la consulta SAT guardada en `sat_estatus_cfdi`.
- **M1, pasada histórica reintentable**: `flujo_pasadas_panel` guarda el avance
  por factura, las fallidas y el conteo de errores; si hubo fallas no se marca
  completada y la siguiente vuelta reintenta solo esas facturas.
- **M2, volumen y paginación**: la lista y la constancia evalúan las facturas
  del mes con una consulta por tabla (`evaluar_facturas_lote`). La lista
  `GET /api/v1/paneles/control/segunda-revision` acepta `pagina` (desde 1) y
  `limite` (1..500, omisión 100) y devuelve `paginas`, `paginacion` y el
  resumen completo del periodo; la pantalla de control tiene Anterior/Siguiente.
  Si el puente agota su tiempo, el mensaje pide reintentar y, si la constancia
  ya quedó reservada, se reutiliza.
- **M3, ciclo automático**: el ciclo reaudita las segundas revisiones legadas
  sin auditoría del sistema y las facturas que cambiaron después de la
  auditoría (comprueba huellas reales), sin depender solo de que exista una
  fila vigente.
- **M4, ciclo eficiente**: filtra en la consulta las facturas que no están en
  LISTO o que ya tienen auditoría válida, limita las auditorías reales por
  vuelta (omisión 100, `AUDITORIA_CICLO_SEGUNDA_REVISION_LIMITE`) y el worker
  alterna el ciclo con la cola cada `AUDITORIA_CICLO_SEGUNDA_REVISION_SEGUNDOS`
  (omisión 15 s).

### Correcciones del dictamen c-my2whl16-4dcf (25-dic-2026)
- **N1, cierres transitorios:** solo `periodo_cerrado` omite una factura para
  siempre. `cierre_no_verificable` y `cierre_en_curso` crean un regreso
  provisional `REAUDITORIA_PENDIENTE_CIERRE` que deja la factura en EXCEPCION y
  bloquea el cierre; el reintento automático del ciclo (o de la pasada histórica)
  lo sustituye por el resultado real cuando el periodo se puede verificar. La
  pasada histórica no marca como procesadas las pendientes y las recupera en la
  siguiente vuelta.
- **N2, hoja antes del XML:** una hoja T no se excluye como traslado hasta que
  existe XML (`procedencia = xml`). Al llegar un XML sobre una fila que no viene
  de XML se reemplazan todos los datos fiscales (tipo, fecha, RFC, nombres,
  moneda, tipo de cambio, método/forma de pago, importes, hash, régimen y
  procedencia), bajo candado de los periodos anterior y nuevo y con
  serialización por empresa para que una hoja y un XML simultáneos dejen
  siempre el XML. La búsqueda de la fila es por UUID sin distinguir mayúsculas,
  para no duplicar el mismo CFDI.
- **M4b, trabajo pesado sin acaparar el worker:** el contexto de dominio se
  arma una vez por empresa y vuelta; ciclo y pasada cortan por tiempo (~10 s),
  con `AUDITORIA_CICLO_PRESUPUESTO_SEGUNDOS` y
  `AUDITORIA_PASADA_PRESUPUESTO_SEGUNDOS`; el worker late entre facturas y la
  pasada guarda avance por bloques para que un reinicio no repita lo hecho.
- **N3, ZIP mixto:** si un lote trae meses abiertos y cerrados, se guardan las
  facturas de meses abiertos y las del mes cerrado quedan en la lista visible
  `tardias` del trabajo y como archivo `TARDIA` en `importacion_archivos`, con
  aviso y sin tocar el mes cerrado. Una constancia de cierre vigente sigue
  rechazando la carga completa (A1).
- Pruebas nuevas: `engine/pruebas_paneles_correccion.py` (N1, N2, M4b y N3).

### Correcciones del dictamen c-my2y9mc9-bef5 (25-dic-2026)
- **F1, mes cerrado sin perder las dos revisiones:** si el aviso local vigente
  dice `cerrado` y Contabilidad no contesta, `estado_periodo` devuelve
  `cerrado` (origen `aviso_contabilidad`) y la factura del mes cerrado se omite
  sin crear provisional. El regreso provisional por `cierre_no_verificable` o
  `cierre_en_curso` ya no anula la segunda revisión: al confirmar
  `periodo_cerrado`, el reintento del ciclo o la pasada retira el provisional y
  la factura vuelve a `LISTO` con su segunda revisión vigente. Si el cierre está
  en curso (`cierre_en_curso`), se libera la constancia vigente del periodo para
  que el cierre no pueda responder 200 con una factura en `EXCEPCION`; al
  volver a pedir la constancia se recalcula y responde 409 mientras el aviso
  siga vigente.
- **F2, XML sobre hoja con estatus SAT confirmado:** al reemplazar por XML una
  fila que no venía de XML, `ingesta` toma el último estatus guardado en
  `sat_estatus_cfdi` (`cancelado` → `cancelada`, `no_encontrado` →
  `no_encontrada`); una hoja sin consulta SAT sigue tomando el estatus del XML.
- **F3, reintento acotado:** `reintentar_reaudiciones_pendientes` recibe el
  presupuesto restante del ciclo y, tras el primer `cierre_no_verificable`, deja
  los demás pendientes para la siguiente vuelta; el ciclo termina sin esperar
  una vez por factura. Al volver Contabilidad, las siguientes vueltas resuelven
  los pendientes.
- **Observaciones:** la pasada ya no suma en `revisadas` las facturas omitidas
  por `periodo_cerrado`; se retiró `_llamar_reauditar_aislada` y las llamadas
  usan directamente `_reauditar_factura_aislada`.
- Pruebas nuevas: `engine/pruebas_paneles_regresiones.py` (F1, F2, F3 y
  observaciones).
