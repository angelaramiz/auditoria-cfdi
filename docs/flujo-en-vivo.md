# Flujo en vivo, responsables y avisos por correo

Panel de la app de escritorio de **Auditoría CFDI** (versión `0.5.6`, backend
`0.25.0`) que muestra cada factura recorriendo sus etapas reales y a qué área
responsable se avisa por correo cuando encuentra hallazgos. Auditoría opera el
sistema y firma los avisos; los destinatarios son las siete áreas de la
empresa.

```mermaid
flowchart LR
  W[Worker de Auditoría] -->|eventos reales por factura| E[(flujo_eventos)]
  W -->|al guardar la auditoría| A[(flujo_avisos)]
  E -->|GET /api/v1/flujo cada segundo| D[Escritorio · Flujo en vivo]
  A -->|despachador con reintentos| S[Correo saliente<br/>SMTP o API HTTPS]
  A -->|estado de entrega| D
  D -->|editar directorio o configurar correo| R[(flujo_responsables y flujo_correo_config)]
```

## Qué muestra el escritorio

La sección **Flujo en vivo** del menú *Día a día* se agregó en
`escritorio/src/FlujoVista.tsx`, `FlujoMapa.tsx` y `flujo.css`.

- **Resumen:** facturas en proceso, listas, con excepción y avisos enviados.
- **Recorrido en vivo:** mapa SVG con nueve nodos (`Recepción`, `Lectura CFDI`,
  `G1 Integridad`, `G2 Vigencia`, `G3 Cuadre aritmético`, `G4 Conciliación y
  complementos`, `G5 Categorización`, `G6 Pre-flight` y `Dictamen`). Cada nodo
  muestra cuántas facturas lo cruzaron y el estado real de la última pasada.
  Las fichas de facturas nuevas avanzan por los nodos con una animación breve y
  conservan su identidad visual al cambiar de etapa; si el sistema pide reducir
  movimiento, la animación se desactiva. La cola de eventos drena por lotes
  cuando llega mucho tráfico para no retrasar el mapa ni descartar fichas. El
  mapa tiene desplazamiento horizontal en ventanas angostas.
- **Responsables:** siete tarjetas (Proveedor, Fiscalista, Tesorería, Compras,
  RH, Dirección y Logística / Almacén) con su correo, estado activo, conteos de
  avisos enviados, por enviar y con error, y acciones para editar la dirección,
  activar o desactivar el área, filtrar sus avisos, aprobar los avisos retenidos
  del proveedor y reintentar los fallidos u omitidos. Solo administrador y
  fiscalista pueden editar o aprobar; los demás roles consultan en solo lectura.
- **Correo saliente:** barra de estado y modal para elegir el proveedor de
  envío: **SMTP** (host, puerto, SSL/TLS, STARTTLS o sin cifrado para un relay
  local, usuario y contraseña) o **API HTTPS** de **Resend** o **Brevo** (solo
  clave API; el envío sale por HTTPS al puerto 443 y funciona en el plan
  gratuito de Render, que bloquea los puertos SMTP). El modal también define
  **Avisos por correo (paquete)**, entre 1 y 100 (25 por omisión): el
  despachador agrupa hasta esa cantidad de avisos de un mismo responsable en un
  solo correo con una tabla. La contraseña o clave API se guarda cifrada y
  nunca se devuelve por la API ni aparece en la bitácora. Si cambia el servidor,
  puerto, seguridad o usuario SMTP (o el proveedor HTTPS), el modal avisa que
  hay que volver a escribir la credencial porque el backend no la reutiliza en
  otro destino; también advierte si el puerto no es el habitual del modo de
  seguridad elegido. El botón **Enviar prueba** manda un correo solo a la
  cuenta de quien tiene la sesión (no acepta otro destinatario) y está limitado
  a 5 envíos por hora y usuario.
- **Facturas recientes y avisos:** lista de facturas con su último estado y
  detalle al hacer clic, y bandeja de avisos con el área destinataria, los
  códigos de hallazgo que lo originan, el asunto firmado por Auditoría y el
  motivo si quedó omitido, fallido o pendiente.

## Tablas y migración

La migración `db/migraciones/027_flujo_avisos.sql` crea cuatro tablas con
aislamiento por empresa mediante RLS:

| Tabla | Uso |
|---|---|
| `flujo_eventos` | Una fila por factura y etapa real del procesamiento; alimenta el mapa y los contadores. |
| `flujo_responsables` | Directorio por empresa de las siete áreas; si falta una fila se usan los correos iniciales de ejemplo. |
| `flujo_avisos` | Bandeja de salida de avisos agrupados por factura auditada y rol responsable, con estado, intentos, error y fecha de envío. |
| `flujo_correo_config` | Configuración del correo saliente por empresa: proveedor (`smtp`, `resend` o `brevo`), remitente y credencial cifrada. |

`flujo_avisos` deja `ENABLE ROW LEVEL SECURITY` sin `FORCE`, igual que la cola
de trabajos: el despachador del worker necesita reclamar avisos de todas las
empresas con la conexión de su dueño. `rol_app`, con el que atiende la API cada
petición, sigue aislado por `app.tenant_id`. Las demás tablas nuevas conservan
`FORCE`.

La migración `db/migraciones/029_flujo_correo_https.sql` agrega la columna
`proveedor` (`smtp` por omisión, `resend` o `brevo`) a `flujo_correo_config`.
Las filas existentes siguen siendo SMTP; para los proveedores HTTPS, `host` y
`puerto` guardan el endpoint fijo del proveedor (`api.resend.com:443` o
`api.brevo.com:443`) y la clave API viaja cifrada en `password_cifrado`.
La migración `db/migraciones/031_flujo_avisos_por_paquete.sql` agrega `avisos_por_paquete`
(entero entre 1 y 100, 25 por omisión) a `flujo_correo_config`.
La migración `032_flujo_aprobacion_idempotencia.sql` amplía los estados de
`flujo_avisos` con `por_aprobar` y agrega `mensaje_id` y `proveedor_id` para la
idempotencia del envío. La migración `033_retencion_proveedor_existente.sql`
pasa a `por_aprobar` los avisos al proveedor que ya estaban `pendiente` o
`enviando` antes del despliegue, para que tampoco salgan sin aprobación.

La migración `db/migraciones/028_flujo_avisos_dedupe.sql` agrega el índice único
parcial `flujo_avisos_factura_rol_vigente_idx` sobre `(tenant_id, uuid_cfdi,
rol)` para todos los estados distintos de `fallido`. Así reimportar la misma
factura o reintentar un trabajo no vuelve a enviar avisos a las áreas que ya
tienen uno vigente; si un aviso anterior quedó `fallido`, una nueva auditoría sí
puede generar uno nuevo.

## Etapas reales y avisos

`engine/ingesta.py` recibe un `ObservadorFlujo` (`engine/flujo.py`) al guardar
el lote. Por cada resultado registra `recepcion`, `lectura`, las seis puertas
`g1` a `g6` con su estado real (`ok`, `alerta`, `bloqueo`, `omitido` o `error`)
y el `dictamen` final. Los eventos se acumulan durante el lote y el observador
los publica en su propia conexión hasta que la transacción principal quedó
confirmada: el panel nunca muestra una factura en dictamen antes de que existan
sus filas, ni conserva etapas de un lote que falló al confirmarse. Si el envío
de eventos falla, el observador cierra la conexión rota, conserva los pendientes
para reintentar con una conexión nueva y reporta el error en stderr sin tumbar
la importación. Si el lote falla, el worker descarta los eventos pendientes y
registra el dictamen de error correspondiente.

En la misma transacción que guarda la auditoría se crea un aviso por cada área
responsable con hallazgos, agrupando todos los de esa área en un solo correo.
La clave única `(tenant_id, auditoria_id, rol)` y el índice parcial de la
migración `028` evitan duplicados si se reintenta el guardado o se reimporta la
misma factura. El asunto empieza con `[Auditoría CFDI]` y el cuerpo saluda al
área, enumera los hallazgos con gravedad, esperado, encontrado y acción
sugerida, e incluye UUID, emisor, fecha, total y cuenta contable. Los avisos al
área **proveedor** nacen en estado `por_aprobar`: no salen hasta que un
administrador o fiscalista pulsa **Aprobar** en su tarjeta, que llama a
`POST /api/v1/flujo/responsables/proveedor/aprobar` y los pasa a `pendiente`.
Las demás áreas se encolan directas en `pendiente`.

### Reglas de enrutamiento

| Área | Hallazgos que atiende |
|---|---|
| Proveedor | Errores o aclaraciones del CFDI atribuidos al emisor; complementos de pago faltantes del proveedor; moneda/tipo de cambio del emisor. |
| Compras | `CONC_SIN_OC`, `CONC_DIFERENCIA_OC`, diferencias de moneda o tipo de cambio contra cotización u orden de compra, y causante interno sin regla más específica. |
| Dirección | `CONC_OC_NO_APROBADA` y prefijos `DIR_`, `APROBACION_`, `AUTORIZACION_`. |
| Tesorería | `CONC_SOBREPAGO`, `CONC_PUE_SIN_PAGO`, `CONC_PUE_PAGO_PARCIAL`, `CONC_PAGO_NO_COINCIDE` y diferencias de moneda o tipo de cambio relacionadas con pagos. |
| Fiscalista | Clasificación, tolerancia, configuración y datos del receptor: `PRE_CUENTA`, `CONC_TOLERANCIA`, `CONC_TIPO_GASTO_NO_CONFIGURADO`, `CAT_SIN_REGLA`, `PRE_RECEPTOR`, `INT_RFC_RECEPTOR`; causantes fiscalista o sistema. |
| RH | Prefijos `NOM_`, `NOMINA_`, `RH_`. |
| Logística / Almacén | Prefijos `ALM_`, `LOG_`, `CARTA_`, `CP_`. |

## Envío por SMTP o API HTTPS, reintentos y sandbox local

El worker de Auditoría lanza `flujo.despachar_avisos` en un hilo demonio
aparte cada dos segundos, sin solaparse con un despacho anterior. Así un envío
lento o caído no detiene la cola de importación ni el latido del worker. El
despachador:

1. Recupera avisos que quedaron en `enviando` por más de diez minutos: cuenta
   ese intento, los devuelve a `pendiente` con espera o los marca `fallido` si
   ya llegaron al máximo. Reclama hasta 200 avisos `pendiente` (nunca
   `por_aprobar`) cuyo `proximo_intento_en` ya venció, con
   `FOR UPDATE SKIP LOCKED`, y los agrupa por empresa y responsable.
2. Si el responsable está inactivo, su dirección no es válida o es de ejemplo
   (fuera del sandbox local), marca **todo el grupo** como `omitido` con el
   motivo. El botón **Reintentar** de la tarjeta devuelve esos avisos a la cola.
3. Si falta configuración del correo saliente (SMTP o API HTTPS) o está
   inactiva, deja el grupo `pendiente` y lo reintenta más tarde; al guardar y
   activar el correo se adelanta el siguiente intento.
4. Parte cada grupo en paquetes de hasta `avisos_por_paquete` avisos (25 por
   omisión; se configura entre 1 y 100 desde el modal o con
   `AUDITORIA_FLUJO_AVISOS_POR_CORREO` cuando la configuración viene del
   entorno). Cada paquete sale en **un solo correo** dirigido al responsable,
   con una tabla (texto plano y HTML) que tiene una fila por factura con UUID,
   emisor, fecha, total y hallazgos; debajo va el detalle de cada hallazgo. Si
   hay 60 avisos para el mismo responsable y el paquete es de 25, salen tres
   correos (25, 25 y 10), no 60. Antes de enviar, cada paquete recibe un
   `Message-ID` determinista a partir de empresa, rol e ids de avisos, que se
   persiste en `flujo_avisos.mensaje_id`; un rescate tras una caída reutiliza
   ese mismo identificador.
5. Envía el correo fuera de la transacción para no retener las filas mientras
   responde el servidor o el proveedor. El mensaje lleva `Reply-To` a la cuenta
   remitente. Al entregarse, marca `enviado` a todos los avisos del paquete con
   el asunto y el cuerpo del correo realmente enviado y guarda en
   `proveedor_id` el identificador devuelto por el proveedor. Un fallo
   **permanente** (autenticación SMTP 535, 5xx, rechazo del destinatario,
   certificado inválido, o HTTPS 400/401/403/404/422) pasa directo a `fallido`
   sin reintentar. Un fallo **transitorio** (SMTP 4xx, timeouts, HTTPS 408/429/
   5xx) incrementa `intentos` y programa espera exponencial (60 s, 120 s, y así
   hasta una hora) con un máximo configurable (`AUDITORIA_FLUJO_MAX_INTENTOS`,
   por omisión 5); si el proveedor manda `Retry-After`, se respeta como espera
   mínima (hasta 24 horas). Un fallo al preparar el envío (por ejemplo, una
   contraseña o clave API que no se puede descifrar) también cuenta intentos.
   El resumen del despacho cuenta avisos en `enviados`, `omitidos`, `fallidos`
   y `reintentos`, y correos físicos en `correos`.
6. Guarda el identificador del mensaje en la bitácora al enviar una prueba y
   registra en `flujo_avisos` remitente, destinatario, asunto, cuerpo, fecha de
   envío, `mensaje_id`, `proveedor_id` y último error.

La contraseña SMTP guardada solo se conserva cuando el administrador o
fiscalista deja el campo vacío y no cambia el servidor, el puerto, la seguridad
ni el usuario. Si cambia el destino, la API rechaza el guardado y pide escribir
la contraseña de nuevo, para no descifrar la anterior y enviarla a otro host.
La opción `ninguna` (sin cifrado) solo se acepta con un host SMTP local. En los
proveedores HTTPS la clave API se conserva solo si no cambia el proveedor; al
pasar de Resend a Brevo, o de uno de ellos a SMTP, la API exige escribir la
credencial nueva y no reutiliza la anterior.
Antes de conectar, SMTP valida que el host resuelva solo a IPs públicas (o
loopback en sandbox local explícito) con el validador compartido
`engine/red_segura.py`, que también usan IMAP y el puente; se bloquean redes
privadas, loopback, link-local, CGNAT, metadatos de nube y IPv6 locales, y se
comprueba la IP real del socket. El puente exige HTTPS y no sigue
redirecciones.

### API HTTPS (Resend y Brevo)

Render bloquea las salidas SMTP (puertos 25, 465 y 587) en su plan gratuito;
HTTPS al puerto 443 sí sale. Por eso el correo saliente admite tres
proveedores:

- **smtp:** el comportamiento clásico con `smtplib` (útil en local o en un
  servidor que permita SMTP).
- **resend:** `POST https://api.resend.com/emails` con `Authorization: Bearer`
  y cuerpo `from`, `to`, `subject`, `text`, `reply_to`, `html` (tabla del
  paquete) y `Idempotency-Key` con el `Message-ID` del paquete.
- **brevo:** `POST https://api.brevo.com/v3/smtp/email` con el encabezado
  `api-key` y cuerpo `sender`, `to`, `subject`, `textContent`, `replyTo`,
  `htmlContent` (tabla del paquete) y `headers.Message-ID`.

El correo remitente debe estar verificado en el proveedor: con un dominio
propio se puede usar cualquier dirección de ese dominio; en Resend sin dominio
verificado solo se envía desde `onboarding@resend.dev` a la cuenta dueña, y en
Brevo hay que verificar el remitente. Un rechazo de credenciales (400/401/403/
404/422) es permanente y pasa directo a `fallido`; el límite de envíos (429) y
los 5xx son transitorios, respetan `Retry-After` si viene en la respuesta y
siguen la espera exponencial. Los errores de conexión se muestran saneados,
sin el detalle crudo del socket ni credenciales.

### Direcciones de ejemplo y sandbox

Los correos iniciales del directorio usan el dominio reservado
`frigorificobajio.example.mx`. El despachador **nunca** los manda por un
transporte real (SMTP o API HTTPS): los marca `omitido` con un motivo visible y
el botón **Reintentar** exige corregir la dirección antes de volver a
encolarlos. El remitente tampoco puede ser de ejemplo en un envío real.

La única excepción es un **sandbox local** con SMTP: si el host configurado es de
loopback (`127.0.0.1`, `::1` o `localhost`), el panel permite usar remitente y
destinatarios de ejemplo porque el correo no sale de la máquina. El snapshot
expone `correo.sandbox_local: true`, la interfaz marca las tarjetas con
**Sandbox** y habilita **Reintentar**. En cuanto el host deja de ser local, el
bloqueo vuelve automáticamente. Esto permite probar el ciclo completo con un
servidor de correo de pruebas sin riesgo de enviar a direcciones reservadas.

Configuración por variables de entorno para el worker (opcional, también se
puede capturar por empresa desde la app):

| Variable | Uso |
|---|---|
| `AUDITORIA_CORREO_PROVEEDOR` | `smtp` (por omisión), `resend` o `brevo`. |
| `AUDITORIA_RESEND_API_KEY`, `AUDITORIA_BREVO_API_KEY` | Clave API del proveedor HTTPS elegido. |
| `AUDITORIA_CORREO_REMITENTE`, `AUDITORIA_CORREO_REMITENTE_NOMBRE` | Cuenta y nombre visible de Auditoría para cualquier proveedor. |
| `AUDITORIA_CORREO_TIMEOUT` | Tiempo máximo de conexión del proveedor HTTPS en segundos (20 por omisión). |
| `AUDITORIA_SMTP_HOST`, `AUDITORIA_SMTP_PUERTO`, `AUDITORIA_SMTP_SEGURIDAD` | Servidor, puerto (`465` por omisión) y modo (`ssl`, `starttls`, `ninguna`) cuando el proveedor es `smtp`. |
| `AUDITORIA_SMTP_USUARIO`, `AUDITORIA_SMTP_PASSWORD` | Credenciales de autenticación SMTP. |
| `AUDITORIA_SMTP_REMITENTE`, `AUDITORIA_SMTP_REMITENTE_NOMBRE` | Cuenta y nombre visibles para SMTP. |
| `AUDITORIA_SMTP_TIMEOUT` | Tiempo máximo de conexión SMTP en segundos (20 por omisión). |
| `AUDITORIA_FLUJO_MAX_INTENTOS` | Número máximo de intentos antes de marcar un aviso como fallido (5 por omisión). |
| `AUDITORIA_CORREO_PERMITIR_GLOBAL` | Respaldo explícito con la cuenta global del entorno para empresas sin configuración propia; por omisión vacío/apagado (cada empresa debe tener su cuenta). |
| `AUDITORIA_CORREO_PRUEBAS_MAX` | Envíos de correo de prueba por usuario y hora (5 por omisión). |
| `AUDITORIA_PERMITIR_RED_LOCAL` | Sandbox local explícito (`1`): permite loopback en IMAP sin TLS, SMTP local y el puente en `http://127.0.0.1`; nunca permite IPs privadas que no sean loopback. |

La configuración guardada en `flujo_correo_config` tiene prioridad sobre las
variables de entorno. Las variables de entorno solo se usan como respaldo si la
empresa no tiene fila propia **y** `AUDITORIA_CORREO_PERMITIR_GLOBAL=1`; en
instalaciones multiempresa se recomienda dejarlo apagado y configurar cada
empresa desde el panel.

## Endpoints

Solo se montan en el servicio Auditoría:

| Método y ruta | Rol | Descripción |
|---|---|---|
| `GET /api/v1/flujo` | Cualquiera con sesión | Snapshot con eventos, facturas recientes, contadores, avisos, responsables, configuración pública de correo y trabajos activos. Acepta `limite_eventos`, `limite_facturas` y `limite_avisos`. |
| `PATCH /api/v1/flujo/responsables/{rol}` | Administrador o fiscalista | Actualiza correo y si el área está activa. Los avisos pendientes o por aprobar pasan al correo nuevo. |
| `POST /api/v1/flujo/responsables/{rol}/reintentar` | Administrador o fiscalista | Devuelve a la cola los avisos fallidos u omitidos del área. |
| `POST /api/v1/flujo/responsables/proveedor/aprobar` | Administrador o fiscalista | Autoriza los avisos retenidos del proveedor y los pasa a `pendiente`; para otras áreas responde 400. |
| `PUT /api/v1/flujo/correo` | Administrador o fiscalista | Guarda la configuración SMTP o API HTTPS (`proveedor`, remitente y credencial); si la contraseña o clave API va vacía conserva la anterior del mismo destino o proveedor. Rechaza saltos de línea en el nombre del remitente. |
| `POST /api/v1/flujo/correo/probar` | Administrador o fiscalista | Envía un correo de prueba solo a la cuenta de quien tiene la sesión (cualquier otro destinatario da 400), con límite de frecuencia por usuario (429 y `Retry-After`). |

## Pruebas y verificación

- `python engine/pruebas_flujo.py`: integración contra PostgreSQL local; cubre
  directorio, permisos, aislamiento entre empresas, nueve etapas reales,
  enrutamiento, creación de avisos (proveedor retenido en `por_aprobar` y
  aprobación explícita), reimportación sin avisos duplicados, bloqueo de
  direcciones de ejemplo en SMTP real, rechazo de envío sin cifrado a un
  servidor remoto, no reutilizar la contraseña en otro destino, modo sandbox
  local, reintento, fallo de preparación con máximo de intentos, envío con un
  SMTP falso en memoria, contraseña cifrada, bitácora, `Reply-To`, correo de
  prueba solo a la propia cuenta y límite de frecuencia. También cubre el
  correo por API HTTPS con transporte falso en memoria: guardado de Resend y
  Brevo sin host ni puerto, clave API cifrada que nunca sale por la API ni la
  bitácora, bloqueo de remitentes y destinatarios de ejemplo, despacho de
  avisos y correo de prueba por Brevo y Resend, rechazo de credenciales (401),
  límite de envíos (429), clasificación de fallos permanentes/transitorios,
  `Retry-After`, idempotencia por `Message-ID`/`Idempotency-Key`, rescate tras
  caída, cambio de proveedor sin reutilizar la clave y respaldo global solo con
  `AUDITORIA_CORREO_PERMITIR_GLOBAL=1`.
- `python engine/pruebas_correo.py`: configuración y secuencia IMAP (SSL,
  STARTTLS y sandbox local), `RFC822.SIZE` antes de descargar, tope de adjuntos,
  SPF/DKIM/DMARC fallidos en `Authentication-Results`, commit por mensaje antes
  de `\Seen` con fallo simulado en el segundo mensaje, cuarentena visible,
  conservación de contraseña en el `PUT`, endpoint de prueba del buzón y
  facturas en el cuerpo del correo (XML incrustado o escapado en HTML, tabla
  HTML, CSV/TSV entre prosa, bloques `Campo: valor`, plantilla de mapeo y tope
  compartido con los adjuntos).
- `python engine/pruebas_red_segura.py`: validador anti-SSRF compartido (IPv4,
  IPv6, IPv4 mapeada, rangos privados/link-local/metadatos/CGNAT, DNS mixto,
  loopback solo en sandbox explícito, URL sin credenciales y sin seguir
  redirecciones).
- `npm run test:seguridad` en `escritorio/`: pruebas unitarias de la lista
  blanca de enlaces externos (N8), el rechazo de esquemas y orígenes ajenos,
  y la resolución de archivos del origen `app://` sin salir del build.
- `python engine/pruebas_worker_hilo.py`, `pruebas_api.py` y `pruebas_m2.py`:
  regresión del worker en hilo, API (incluido CORS con `app://` y sin `null`)
  e ingesta.
- `npm run e2e:auditoria` en `escritorio/`: Electron real con Playwright;
  incluye iniciar sesión con cuenta base y TOTP, abrir **Flujo en vivo**,
  verificar los nueve nodos, la factura en dictamen, los siete responsables, un
  aviso firmado, el modal de correo, la edición de un responsable, abrir el
  detalle de la factura, la sección **Correo entrante** (alta de un buzón
  IMAP, edición conservando la contraseña y eliminación) y el modo de solo
  lectura del capturista. El paso del modal verifica el selector de
  proveedor SMTP/Resend/Brevo y el campo de tamaño de paquete del escritorio
  `0.5.7`. `npm run e2e:contabilidad` y `npx playwright test e2e/ota.spec.ts`
  también quedaron en verde contra los backends locales.
- Verificación local con el buzón sandbox del sistema auditor: se configuró
  SMTP `127.0.0.1:2525` sin TLS desde el panel/API, se envió el correo de prueba
  y los avisos pendientes, y se confirmó por IMAP en `127.0.0.1:1143` que los
  mensajes llegaron al `INBOX` con los asuntos `[Auditoría CFDI]`. Las
  credenciales del sandbox no se guardan en el repositorio.
- Capturas reales en Electron a 1440, 1120 y 880 px sin desbordes de página ni
  de tarjetas; el mapa usa su propio desplazamiento horizontal cuando no cabe.

## Pendientes y alcance

- Para avisos externos reales hay que configurar el proveedor (Resend o Brevo
  con clave API y remitente verificado; en producción sobre Render plan
  gratuito solo sirven estos por HTTPS, porque los puertos SMTP están
  bloqueados) y reemplazar las direcciones `.example.mx` del directorio de cada
  empresa. Hasta entonces los avisos a esas direcciones quedan `omitido` en
  cualquier envío real.
- El envío HTTPS ya está probado contra un transporte falso en memoria; falta
  una prueba de entrega con una clave real de Resend o Brevo en producción.
- Los avisos son texto agrupado por factura y rol responsable; no adjuntan XML
  ni PDF.
- La revisión del subsistema de correos y el Bloque 2 (MFA obligatorio en
  soporte, TOTP en el login heredado, sesión de alta restringida en cuentas
  base y validador anti-SSRF para puente, IMAP y SMTP) quedaron atendidos en
  `0.25.0`. En `0.26.0` se cerraron los hallazgos de código que seguían
  abiertos: el escritorio se sirve desde `app://auditoria` o
  `app://contabilidad` y CORS ya no acepta `null` (M6); `base_url` de los
  enlaces de recordado y passkey solo admite el origen público del servicio o
  loopback en desarrollo (M4); `openExternal`, la ventana de passkey y
  `abrir-navegador` usan lista blanca de orígenes propios (N8); y el
  escritorio de Auditoría agrega la sección **Correo entrante** (U1) para
  listar, crear, editar, probar conexión, revisar ahora y eliminar buzones
  IMAP. En `0.27.0` el correo entrante también interpreta facturas en el
  cuerpo cuando no hay adjuntos: XML CFDI incrustado (también escapado en HTML)
  o tablas de datos en HTML, CSV/TSV o bloques `Campo: valor`, con la plantilla
  de mapeo del buzón si los encabezados son personalizados. En `0.29.0` se
  agregaron los webhooks de salida (`factura.auditada`, `factura.estatus_cambio`,
  `factura.conciliada` y `complemento_pago.registrado`, con suscripción por
  webhook, firmados con HMAC-SHA256, reintentos y API `/api/v1/webhooks`; su
  pantalla en el escritorio de Auditoría está desde `0.5.9` y los eventos por
  webhook desde `0.6.0`). La revocación OCSP del certificado del emisor quedó
  disponible como hecho opcional de la fuente de verdad con
  `AUDITORIA_OCSP=1`. Siguen fuera:
  firma de código OTA (N4), decisión de plan pagado de
  Render con disco persistente (M9) y la lista de verificación de SPF/DKIM
  cuando el servidor IMAP no agrega `Authentication-Results`.
