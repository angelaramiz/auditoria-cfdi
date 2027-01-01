# Canales e integraciones

La app de escritorio no debe ser la única puerta. La empresa recibe facturas
por correo, por su sistema, en Excel, en una carpeta compartida o por WhatsApp.
Todos esos caminos entran por un **contrato único de ingesta** y pasan por el
mismo cargador, el mismo motor y la misma bitácora.

```
Correo  ─────┐
API / webhook ─┤
Excel / CSV ──┼──▶ Contrato único de ingesta ──▶ Cargador ──▶ Motor de auditoría
Carpeta / SFTP ┤     (archivo + origen + empresa)   dedup y    y trazabilidad
Drive / SharePoint ┘                                procedencia
WhatsApp ─────┘
```

## Reglas de la casa

- **Ningún canal se salta la auditoría.** Cada archivo que llega se registra con
  su origen, empresa, fecha de recepción y huella SHA-256, y sigue el mismo
  camino que si se hubiera subido desde el escritorio.
- **El remitente propone, el XML decide.** Que un correo diga que viene de tal
  proveedor no lo convierte en verdadero; se comprueba RFC, XML y totales.
- **Credenciales solo en el servidor y en la bóveda.** La app de escritorio
  configura el canal, pero nunca guarda la contraseña del correo ni el token
  del sistema externo.
- **Idempotencia por huella.** El mismo archivo que llega dos veces por dos
  canales distintos se procesa una vez y se marca el duplicado.
- **Los trabajos van a la cola.** Correos, descargas de adjuntos y llamadas a
  sistemas externos corren en el worker, con reintentos y registro de errores.

## Canales de entrada

| Canal | Qué entra | Cómo se conecta | Primera versión |
|---|---|---|---|
| Carga desde el escritorio | XML, ZIP, PDF, Excel, CSV | Arrastrar o elegir carpeta; ya existe | Sí |
| Correo | Adjuntos XML, PDF, ZIP, Excel; cuerpo con datos cuando no hay adjunto | Buzón dedicado por empresa o reglas de reenvío; OAuth2 para Gmail y Microsoft 365, IMAP con contraseña de aplicación como respaldo | Sí |
| API y webhooks | XML o PDF en JSON/base64 o multipart; lotes | Clave de API por empresa u OAuth de cliente; webhook firmado con HMAC; clave de idempotencia | Sí |
| Excel y CSV | Facturas, órdenes de compra, pagos, estados de cuenta | Carga manual o carpeta vigilada; mapeo de columnas guardado por empresa y formato | Sí |
| Carpeta compartida o SFTP | Lotes de XML/PDF del ERP o del proveedor | El servidor vigila la carpeta en red; o un agente local mínimo sube lo nuevo | Fase 2 |
| Drive, OneDrive, SharePoint | Archivos en una carpeta en la nube | OAuth con permisos mínimos, lectura de la carpeta elegida | Fase 2 |
| WhatsApp Business | Fotos o PDF de facturas | API oficial con webhook | Fase 3 |
| Conector SAT | CFDI emitidos y recibidos, estatus y complementos | Descarga masiva con e.firma o CIEC de la empresa | Módulo aparte: primera rebanada con PAC simulado, ver [modulo-sat.md](modulo-sat.md); falta el adaptador real del SAT |

Detalles de correo:

- Un buzón por empresa (por ejemplo `facturas@empresa.com`) o una regla que
  reenvíe ahí lo que hoy llega a cada empleado.
- Se leen solo los adjuntos y las cabeceras necesarias; no se guarda el buzón
  completo.
- Remitentes desconocidos entran en cuarentena visible, no se procesan solos.
- Los archivos con macros o ejecutables se rechazan; los Excel se leen como
  datos, nunca se ejecutan.

## Salidas e integraciones

| Salida | Uso |
|---|---|
| API de consulta | El sistema contable o el ERP pregunta estado, hallazgos y detalle de cada factura |
| Webhooks de salida | Avisar al ERP cuando una factura queda lista, bloqueada o cambia de estado (`factura.auditada`, implementado en `0.29.0`) |
| Excel, CSV y PDF | Reportes descargables con detalle; formatos de layout para el despacho |
| Correo | Notificaciones internas y, con aprobación previa, avisos a proveedores |
| Exportación contable | Pólizas y balanza al sistema que use el contador, antes de sustituirlo |

## En la app de escritorio

- Pantalla **Canales** con una tarjeta por canal: estado de la conexión, última
  recepción, errores recientes y botón de probar conexión.
- Bandeja de **archivos recibidos** con su origen y resultado; los rechazados
  explican el motivo.
- Asistente para **mapear columnas de Excel** con vista previa de las primeras
  filas y validación antes de confirmar.
- Para correo y Drive: autorizar desde la app en una ventana del navegador del
  sistema y volver al escritorio; el token queda en el servidor.

## Orden de implementación

1. **Contrato único de ingesta** y bitácora de origen (base para todo lo demás).
2. **API de entrada y salida** con claves por empresa y webhook firmado.
3. **Correo** con OAuth2 y un buzón de pruebas, más cuarentena de desconocidos.
4. **Excel y CSV** con plantillas de mapeo guardadas.
5. **Carpetas vigiladas y Drive** para empresas que ya tienen flujo en carpeta
   compartida.
6. **Webhooks de salida y notificaciones** por correo.

## Estado real

### Primera rebanada de M4 (implementada)

- **Claves de canal por empresa** (`POST/GET/DELETE /api/v1/canales/claves`):
  se muestran una sola vez; en la base solo queda su SHA-256. Solo el
  administrador las crea, lista y revoca.
- **Ingesta por API** (`POST /api/v1/canales/ingesta`): cabecera
  `X-Auditoria-Clave: ac_<prefijo>.<secreto>` y cuerpo JSON con
  `nombre_archivo` y `contenido_base64`. Entra al mismo contrato de siempre:
  almacén por empresa, trabajo en cola, worker y motor de auditoría.
- **Webhook firmado** (`POST /api/v1/canales/webhook`): además exige
  `X-Auditoria-Firma: sha256=<HMAC-SHA256 del cuerpo exacto con el secreto de la clave>`.
- **Deduplicación entre canales**: si el mismo SHA-256 ya está en un trabajo
  activo/terminado o en `importacion_archivos`, responde `200` con
  `duplicado: true` y no crea otro trabajo. Si el XML ya entró por el
  escritorio, el canal también lo detecta. Si el original guardado falta o
  cambió, ese mismo archivo lo repone sin importar dos veces y la respuesta
  lleva además `original_repuesto: true`. Si no se pudo reponer, el duplicado se
  acepta igual y lleva `original_repuesto: false`.
- **Almacén sin respuesta**: un archivo nuevo responde `503`, no queda nada a
  medias y se puede reenviar. Uno más grande que el máximo va a cuarentena
  como carga inválida, con el límite en el motivo.
- **Cuarentena** (`GET /api/v1/canales/cuarentena`): firma inválida, carga
  inválida o clave desconocida no entran a la cola; quedan registrados el
  motivo, prefijo, tamaño y hash. La empresa ve lo suyo; lo de claves
  desconocidas queda solo para el operador de la base.
- **Configuración cifrada de canales** (`GET/PUT/DELETE /api/v1/canales/configuracion`):
  guarda la configuración de correo (IMAP/OAuth), webhooks o mapeo de Excel en
  un sobre híbrido post-cuántico; la API nunca devuelve los secretos al listar.
- La bitácora registra `clave_canal_creada`, `clave_canal_revocada`,
  `archivo_canal`, `archivo_canal_duplicado`, `archivo_original_repuesto`,
  `archivo_original_no_repuesto`, `cuarentena_canal` y `canal_config_guardada`.

### Segunda rebanada de M4: plantillas de mapeo para Excel y CSV (implementada)

- **Plantilla por empresa** (`PUT /api/v1/canales/configuracion` con
  `tipo: "excel_mapeo"`): guarda en `canales_config` (cifrada en sobre híbrido)
  la hoja opcional, la fila de cabecera opcional y un mapa de campo canónico
  (`uuid`, `rfc_emisor`, `subtotal`, `iva`, `total`, etc.) al título exacto que
  trae el archivo. Se valida antes de guardar; un campo desconocido o dos
  campos a la misma columna dan 400.
- **Vista previa** (`POST /api/v1/canales/mapeo/probar`): recibe el archivo en
  base64 y una plantilla opcional; devuelve hoja, fila de cabecera, columnas
  detectadas por letra, primeras filas y total. No guarda nada.
- **Lectura de plantilla** (`GET /api/v1/canales/mapeo/{nombre}`): devuelve la
  plantilla descifrada a administradores y fiscalistas para editarla. La lista
  general de configuraciones sigue sin mostrar contenido.
- **Aplicación al cargar**: `POST /api/v1/archivos` acepta el campo de
  formulario `mapeo`; `/api/v1/canales/ingesta` y `/webhook` aceptan
  `"mapeo": "<nombre>"` en el cuerpo JSON. El trabajo guarda el nombre de la
  plantilla; el worker la descifra y se la pasa al cargador. Si el archivo no
  trae las columnas o la hoja de la plantilla, se rechaza con el código
  `DOC_MAPEO_NO_COINCIDE` y el motivo a la vista, sin inventar facturas. Si se
  aplica bien, cada factura lleva el hallazgo informativo `DOC_MAPEO_APLICADO`.
- Cada fila del Excel/CSV sigue siendo una factura sin timbre (procedencia
  `excel` o `csv`, con sus avisos de siempre) y pasa por las seis puertas.
- También se corrigió que un `.xlsx` suelto se tratara como ZIP por error: cuando
  llega como archivo individual se lee como libro completo, no se desempaca.

### Tercera rebanada de M4: correo IMAP y OAuth2 (implementada)

- **Configuración del buzón** (`PUT /api/v1/canales/configuracion` con
  `tipo: "imap"`): guarda cifrado el host, puerto, usuario, carpeta, remitentes
  permitidos (correo exacto o dominio, obligatorio al menos uno), plantilla de
  mapeo opcional, intervalo de sondeo y credenciales. `seguridad` puede ser
  `ssl` (puerto 993), `starttls` (puerto 143) o `ninguna` (solo loopback con
  `AUDITORIA_PERMITIR_RED_LOCAL=1`, puerto 1024..65535). El host se resuelve y
  solo se conectan IPs públicas: se bloquean privadas, loopback, link-local,
  metadatos de nube, IPv6 local y respuestas DNS mixtas; el error de conexión
  se devuelve saneado. `conservar_password: true` reutiliza la contraseña
  guardada solo si no cambian host, puerto, usuario ni seguridad; si cambian,
  la API exige escribirla de nuevo. Autenticación:
  - `password`: contraseña de aplicación del buzón.
  - `oauth2`: `proveedor` `gmail` o `microsoft365`, con `access_token` o
    `refresh_token` + `client_id` (+ `client_secret`). El worker renueva el
    token contra el endpoint oficial del proveedor cuando hay refresh token.
  - La API nunca devuelve la contraseña ni los tokens; el listado solo muestra
    metadatos y el estado del último sondeo (`ultimo_sondeo_en`,
    `ultimo_error`, `ultimos_mensajes`).
- **Revisión del buzón** (`POST /api/v1/canales/correo/{config_id}/revisar`):
  administrador o fiscalista encolan un trabajo `tipo: "correo"`. Si ya hay
  una revisión pendiente para ese buzón, responde 200 con la existente.
- **Prueba del buzón** (`POST /api/v1/canales/correo/{config_id}/probar`):
  conecta, aplica TLS y autentica sin leer ni marcar mensajes; devuelve
  `mensajes_no_leidos` y limita los intentos por buzón. El error devuelto es
  genérico y no expone el detalle crudo del socket.
- **Worker de correo** (`engine/correo.py`): se conecta por IMAP con TLS,
  consulta `RFC822.SIZE` antes de descargar y manda a cuarentena
  `mensaje_grande` si excede `AUDITORIA_CORREO_MAX_BYTES` (25 MB por omisión),
  busca solo los mensajes `UNSEEN`, lee cabecera y adjuntos, y por cada
  mensaje:
  - remitente no permitido: cuarentena `remitente_desconocido`, no entra a la
    cola y el mensaje se marca leído para no repetirlo;
  - `Authentication-Results` con SPF, DKIM o DMARC fallido/softfail:
    cuarentena `remitente_no_autenticado` (si el buzón no agrega esa cabecera,
    no se puede evaluar y se permite);
  - más de `AUDITORIA_CORREO_MAX_ADJUNTOS` (20 por omisión) archivos entre
    adjuntos y facturas halladas en el cuerpo: cuarentena
    `demasiados_adjuntos` para el mensaje completo;
  - sin adjuntos: busca facturas en el cuerpo del correo (ver abajo). Si no
    encuentra ninguna legible: cuarentena `correo_sin_adjuntos`;
  - adjunto con extensión peligrosa, ejecutable o macros (`vbaProject.bin`):
    cuarentena `adjunto_peligroso`;
  - adjunto de extensión no soportada o demasiado grande: cuarentena
    `adjunto_no_soportado` o `adjunto_grande`;
  - adjunto válido (XML, PDF, ZIP, XLSX, CSV, TSV): pasa por el mismo
    contrato único que la API (`engine/contrato_ingesta.py`), con origen
    `correo`, deduplicación por SHA-256, trabajo en cola y auditoría en el
    motor. Si el buzón tiene plantilla de mapeo, el Excel/CSV la usa.
  - **Commit por mensaje antes de marcar leído:** al confirmar cada mensaje se
    hace `commit` y solo después `\Seen`. Si un mensaje posterior falla, los
    anteriores quedan confirmados y marcados; el que falló sigue `UNSEEN` y el
    reintento no duplica gracias al SHA-256. Lo mismo pasa si el almacén de
    originales no responde o el disco está lleno: ese mensaje se deshace completo
    y se lee en la siguiente revisión. Tras el commit se reafirma
    `app.tenant_id` a nivel de sesión para que la cuarentena y la bitácora
    sigan pasando `FORCE RLS`.
- **Sondeo automático**: el bucle del worker encola la revisión de cada buzón
  activo cuando pasó su `intervalo_segundos` (por omisión 300); el barrido se
  controla con `AUDITORIA_CORREO_BARRIDO` (segundos, por omisión 30).
- La bitácora registra `correo_revision_encolada`, `archivo_canal`,
  `archivo_canal_duplicado` y `cuarentena_canal`, con remitente y UID del
  mensaje en el detalle.

### Pantalla de correo entrante (U1, escritorio `0.5.7`)

La sección **Correo entrante** del escritorio de Auditoría (menú Conexiones,
solo para administrador y fiscalista) lista los buzones IMAP de la empresa y
permite:

- **Crear y editar** el buzón: nombre, servidor, puerto, seguridad
  (SSL/TLS 993, STARTTLS 143 o sin cifrado solo local), usuario, contraseña de
  aplicación u OAuth2 (Gmail o Microsoft 365), carpeta, máximo de mensajes por
  revisión, intervalo de sondeo, remitentes o dominios permitidos y plantilla
  de mapeo opcional.
- **Ver el estado**: activo, último sondeo, mensajes procesados, último error,
  remitentes permitidos y frecuencia de revisión.
- **Probar conexión** (`POST /api/v1/canales/correo/{id}/probar`: TLS y
  autenticación sin leer mensajes) y **Revisar ahora**
  (`POST /api/v1/canales/correo/{id}/revisar`: encola la revisión en el
  worker), además de **Eliminar** con confirmación.

La contraseña, los tokens OAuth2 y el usuario del buzón no se devuelven en la
lista; al editar hay que volver a escribir el usuario y, si cambia el destino,
la contraseña. `GET /api/v1/canales/configuracion` expone solo los campos no
secretos del buzón (`host`, `puerto`, `seguridad`, `autenticacion`, `carpeta`,
`remitentes_permitidos`, `mapeo`, `intervalo_segundos`, `max_mensajes`,
`password_configurada`, `oauth2_proveedor`, `oauth_configurado`).

La prueba E2E `administrador: correo entrante IMAP se crea, se edita
conservando la contraseña y se elimina` (en `escritorio/e2e/escritorio.spec.ts`)
recorre ese flujo con Electron y la API reales: inicia sesión con TOTP, crea el
buzón desde el modal, comprueba que la contraseña y el usuario no se muestran
en la tarjeta, edita conservando la contraseña, elimina con confirmación y
verifica que el capturista no ve la sección.

### Bandeja de correos revisados (backend `0.35.0`, escritorio `0.6.6`)

La pantalla **Correo entrante** muestra debajo de los buzones el panel
**Correos recibidos**: cada correo que el worker ya revisó, con remitente,
asunto, fecha del correo, tamaño y resultado. Al desplegarlo se ven los
adjuntos (o archivos tomados del cuerpo) con lo que pasó con cada uno
(encolado para auditoría con su UUID si es un XML con timbre, duplicado o
rechazado y por qué) y, si el correo entero quedó en cuarentena, el motivo.

- **Qué se guarda**: la tabla `correo_mensajes` (migración
  `037_correo_mensajes.sql`, con RLS por empresa y `FORCE ROW LEVEL SECURITY`)
  guarda por mensaje: buzón, carpeta, UID, `Message-ID`, remitente, asunto,
  fecha de la cabecera `Date`, tamaño, `estado` (`procesado` o `cuarentena`),
  motivo y detalle, nombres de los adjuntos, contadores (`encolados`,
  `duplicados`, `rechazados`), facturas encoladas o duplicadas y rechazos. No
  guarda el cuerpo del correo ni las credenciales del buzón.
- **Cuándo se escribe**: dentro de `correo.revisar_buzon`, en la misma
  transacción que la cuarentena o la encolada del mensaje y antes de marcarlo
  como leído. Si el mensaje falla antes de confirmarse no aparece en la
  bandeja; si se vuelve a leer el mismo UID se actualiza su registro. Los
  mensajes rechazados por tamaño (`RFC822.SIZE`) también se registran, sin
  descargar el cuerpo.
- **API**: `GET /api/v1/canales/correo/{id}/mensajes?limite=50` (máximo 200;
  solo administrador y fiscalista; 404 si el buzón no es de la empresa). Devuelve
  `buzon`, `total` y `mensajes` ordenados del más reciente al más antiguo.
- **Escritorio**: botón **Actualizar bandeja** (y **Actualizar estado**
  recarga buzones y bandeja). Con **Revisar ahora** la bandeja se refresca sola
  a los pocos segundos. Si hay varios buzones, un selector elige cuál ver.
- **Pruebas**: `engine/pruebas_correo.py` valida los cinco mensajes del caso
  con base (procesado con encolados, rechazos y UUID; cuarentena por remitente
  desconocido y sin adjuntos; duplicado con fecha y `Message-ID`), permisos,
  aislamiento entre empresas, límite y total, que el cuerpo no se devuelve, y
  los casos de rollback, tamaño y demasiados adjuntos. La E2E
  `administrador: correo entrante IMAP se crea, se edita conservando la
  contraseña y se elimina` siembra dos mensajes con `preparar.py mensaje` y
  comprueba la bandeja en la interfaz.

### Facturas en el cuerpo del correo (implementada en `0.27.0`)

`engine/correo.py` (`facturas_en_cuerpo`) reconoce facturas cuando el correo no
trae adjuntos (o además de ellos) y las entrega al mismo contrato de ingesta
con nombres `cuerpo_correo_1.xml`, `cuerpo_correo_2.xml`, … y
`cuerpo_correo.csv`:

- **XML CFDI incrustado** en `text/plain` o en `text/html` (también escapado
  como `&lt;cfdi:Comprobante …&gt;` dentro de un `<pre>`). Se conserva el
  prólogo `<?xml …?>` si venía justo antes y el fragmento se entrega byte a
  byte como apareció en el cuerpo.
- **Tablas de factura** en una tabla HTML, en texto CSV/TSV/`;`/`|` o en
  bloques seguidos de `Campo: valor` (`Folio Fiscal: …`, `RFC Emisor: …`,
  `Total: …`). Se aceptan las columnas reconocidas por alias (UUID o Folio
  Fiscal, RFC emisor, fecha, subtotal, IVA, total, …) o las que indique la
  plantilla de mapeo del buzón (se busca la fila de encabezados sin exigir hoja
  ni fila fija). Solo pasan filas con forma de factura: UUID válido, o RFC de
  emisor válido junto con total o subtotal numérico. Las tablas de maquetación,
  la prosa y las filas de totales se descartan.
- Las filas aceptadas se convierten en un CSV limpio con encabezados canónicos
  (`uuid,rfc_emisor,fecha,subtotal,iva,total,…`) y se encolan con `mapeo: null`
  (el worker lo reconoce por alias, sin arrastrar la plantilla del Excel). El
  resumen de la revisión agrega el contador `cuerpo`.
- Límites y reglas: el tope `AUDITORIA_CORREO_MAX_ADJUNTOS` cuenta adjuntos y
  candidatos del cuerpo juntos; el mensaje se somete primero a las mismas
  verificaciones de tamaño (`RFC822.SIZE`), remitente permitido y
  `Authentication-Results` (SPF/DKIM/DMARC); cada candidato pasa por
  `motivo_peligro`, extensión permitida, tamaño máximo y `recibir_archivo`
  (SHA-256, deduplicación, cola y bitácora). Un cuerpo sin facturas legibles
  sigue yendo a cuarentena `correo_sin_adjuntos`.

Pruebas en `engine/pruebas_correo.py`: unidad de `facturas_en_cuerpo` con XML
en texto, XML escapado en HTML, XML duplicado, tabla HTML con fila de totales,
CSV entre prosa, bloques `Campo: valor`, tabla de maquetación, plantilla de
mapeo y tope de varios XML; integración con base y worker para XML y tabla HTML
en el cuerpo (se auditan en la bandeja), remitente con SPF/DKIM fallido que va a
cuarentena aunque el cuerpo traiga XML, tabla con encabezados personalizados
usando la plantilla del buzón y tope compartido de archivos.

### Webhooks de salida (implementados en `0.29.0`; eventos por webhook en `0.30.0` y eventos de negocio en `0.31.0`)

Auditoría avisa al ERP de la empresa cuando una factura queda auditada, con un
POST HTTPS firmado. La configuración es por empresa y se administra por API
(solo administrador o fiscalista).

**Configuración** (`/api/v1/webhooks`, solo servicio de Auditoría):

| Método y ruta | Qué hace |
|---|---|
| `GET /api/v1/webhooks` | Lista los webhooks de la empresa con su estado, último envío, último código HTTP, último error y conteo de entregas (pendientes, enviadas, fallidas). Nunca devuelve el secreto. |
| `POST /api/v1/webhooks` `{url, descripcion?, eventos?}` | Registra un webhook (máximo 10 por empresa). La URL debe ser `https://` pública; `http://` en loopback solo con `AUDITORIA_PERMITIR_RED_LOCAL=1`. `eventos` es una lista no vacía con `factura.auditada`, `factura.estatus_cambio`, `factura.conciliada` y/o `complemento_pago.registrado`; si se omite, el webhook nuevo se suscribe a los cuatro. Devuelve `secreto` (`whsec_…`) una sola vez. |
| `PATCH /api/v1/webhooks/{id}` `{url?, descripcion?, activo?, eventos?}` | Edita el webhook, incluida su lista de eventos (al menos uno). Si cambia la URL se genera y devuelve un secreto nuevo (una sola vez) y las entregas pendientes pasan a `omitido`. |
| `DELETE /api/v1/webhooks/{id}` | Borra el webhook y sus entregas en cascada. |
| `POST /api/v1/webhooks/{id}/probar` | Envía un `webhook.prueba` firmado y devuelve `{ok, codigo_http, error}`. Limitado a `AUDITORIA_WEBHOOK_PRUEBAS_MAX` (10) por hora y webhook. |
| `GET /api/v1/webhooks/{id}/entregas?limite=50` | Últimas entregas con estado, intentos, próximo intento, código HTTP, error y payload. |
| `POST /api/v1/webhooks/entregas/{entrega_id}/reintentar` | Devuelve a `pendiente` una entrega `fallido` u `omitido` (intentos a cero). Una entrega ya enviada responde 409. |

El secreto se cifra con el sobre híbrido de la bóveda (`secreto_cifrado`); la
bitácora registra `webhook_creado`, `webhook_actualizado`,
`webhook_secreto_rotado`, `webhook_eliminado`, `webhook_prueba` y
`webhook_entrega_reintentada` sin guardar el secreto ni la query de la URL.

**Evento `factura.auditada`**: se encola al guardar la auditoría de una factura
de ingreso o egreso (por escritorio, API, correo o SAT). Si la misma factura se
reimporta con el mismo resultado (`LISTO` / `EXCEPCION`) no se repite el aviso;
si el resultado cambia, se encola uno nuevo. El payload JSON es:

```json
{
  "entrega_id": "uuid",
  "evento": "factura.auditada",
  "ocurrido_en": "2026-12-21T08:00:00+00:00",
  "empresa": {"rfc": "GHA180912Q34", "nombre": "Mi Empresa"},
  "datos": {
    "uuid_cfdi": "11111111-1111-1111-1111-111111111111",
    "estado_auditoria": "LISTO",
    "cuenta": "6120",
    "tipo": "I", "rfc_emisor": "NDI150203K21", "nombre_emisor": "NUBE DIGITAL SA DE CV",
    "fecha": "2026-11-20", "total": "1160.00", "moneda": "MXN", "metodo_pago": "PUE",
    "bloqueos": 0, "alertas": 0,
    "hallazgos": [{"gate": "g3", "codigo": "…", "gravedad": "ALERTA", "mensaje": "…", "causante": "emisor", "accion": "…"}]
  }
}
```

**Evento `factura.estatus_cambio`**: se encola cuando `POST
/api/v1/sat/estatus/{uuid}` cambia `facturas.estatus_sat` de la factura
(`vigente`, `cancelada` o `no_encontrada`) y solo para los webhooks suscritos a
ese evento. Consultar de nuevo el mismo estatus no repite el aviso; un cambio
posterior (por ejemplo de `cancelada` de vuelta a `vigente`) sí lo vuelve a
encolar. El payload es:

```json
{
  "entrega_id": "uuid",
  "evento": "factura.estatus_cambio",
  "ocurrido_en": "2026-12-21T09:00:00+00:00",
  "empresa": {"rfc": "GHA180912Q34", "nombre": "Mi Empresa"},
  "datos": {
    "uuid_cfdi": "11111111-1111-1111-1111-111111111111",
    "estatus_anterior": "vigente",
    "estatus_nuevo": "cancelada",
    "estado_sat": "cancelado",
    "codigo": "SAT-CANCELADO",
    "mensaje": "El CFDI está cancelado.",
    "consulta_id": "uuid-de-la-consulta",
    "rfc_emisor": "NDI150203K21", "rfc_receptor": "GHA180912Q34",
    "fecha": "2026-11-20", "total": "1160.000000"
  }
}
```

**Evento `factura.conciliada`**: se encola cuando un movimiento bancario se
enlaza a una factura PUE o a un REP (conciliación automática, manual o reparto;
en el REP se avisa por cada factura de sus documentos). Solo va a los webhooks
suscritos y no repite el aviso si ese mismo movimiento ya se notificó para la
factura. Payload:

```json
{
  "entrega_id": "uuid",
  "evento": "factura.conciliada",
  "ocurrido_en": "2026-12-21T10:00:00+00:00",
  "empresa": {"rfc": "GHA180912Q34", "nombre": "Mi Empresa"},
  "datos": {
    "uuid_cfdi": "33333333-3333-3333-3333-333333333333",
    "movimiento_id": "uuid-del-movimiento",
    "cuenta_id": "uuid-de-la-cuenta",
    "fecha": "2026-11-20", "tipo": "cargo", "importe": "1000.00", "moneda": "MXN",
    "descripcion": "PAGO PROVEEDOR EXENTO", "referencia": "SPEI 001",
    "tipo_objetivo": "factura", "objetivo_uuid": "33333333-3333-3333-3333-333333333333",
    "origen": "automatica"
  }
}
```

**Evento `complemento_pago.registrado`**: se encola al guardar un complemento de
pago (REP) por cualquier canal (escritorio, API, correo o SAT). Se avisa una vez
por UUID de REP; si se reimporta con el mismo monto y fecha de pago no se
repite. Payload:

```json
{
  "entrega_id": "uuid",
  "evento": "complemento_pago.registrado",
  "ocurrido_en": "2026-12-21T10:05:00+00:00",
  "empresa": {"rfc": "GHA180912Q34", "nombre": "Mi Empresa"},
  "datos": {
    "uuid_rep": "88888888-8888-8888-8888-888888888888",
    "rfc_emisor": "NDI150203K21", "rfc_receptor": "GHA180912Q34",
    "fecha_pago": "2026-11-25", "forma_pago": "03", "moneda": "MXN", "tipo_cambio": "1",
    "monto_total_pagos": "5000.00",
    "doctos": [{"uuid_factura": "uuid-factura", "imp_pagado": "5000.00", "num_parcialidad": 1, "moneda_dr": "MXN", "saldo_insoluto": "5000.00"}]
  }
}
```

Cada webhook elige sus eventos (`webhooks_salida.eventos`, lista no vacía de los
cuatro eventos válidos). Los webhooks que ya existían antes de la migración
`035` conservan solo `factura.auditada`; los nuevos nacen con los cuatro eventos
salvo que se indique la lista. El evento `webhook.prueba` de `/probar` se envía
siempre y no queda en la tabla de entregas.

**Firma y cabeceras**: cada POST lleva `Content-Type: application/json;
charset=utf-8`, `User-Agent: Auditoria-CFDI-Webhooks/1.0`,
`X-Auditoria-Evento`, `X-Auditoria-Entrega`, `X-Auditoria-Timestamp` (segundos
Unix) y `X-Auditoria-Firma: sha256=<hex>`, donde el HMAC-SHA256 se calcula con
el secreto del webhook sobre la cadena `"<timestamp>.<cuerpo crudo>"`. El
receptor debe verificar la firma en tiempo constante y rechazar timestamps
viejos (por ejemplo más de 5 minutos). El cuerpo firmado es el JSON crudo que
llega en la petición (claves ordenadas, sin espacios).

**Entrega y reintentos**: el worker despacha en un hilo aparte
(`despachar_webhooks` en `engine/webhooks.py`) con conexión fijada a la IP
validada por `red_segura`, sin redirecciones, HTTP(S) solo a redes públicas y
timeout de 10 s. Estados de una entrega: `pendiente`, `enviando`, `enviado`,
`fallido`, `omitido`. Respuesta 2xx pasa a `enviado`. Un 4xx (salvo 408, 425 y
429) o una redirección 3xx es fallo permanente y pasa a `fallido` sin
reintentar. Un 5xx, 408, 425, 429, error de red o de TLS es transitorio:
respeta `Retry-After` (hasta 24 h) o espera `AUDITORIA_WEBHOOK_REINTENTO_SEG`
(60 s por omisión) duplicando por intento hasta un máximo de 6 h, con tope
`AUDITORIA_WEBHOOK_MAX_INTENTOS` (8 por omisión). Una entrega que quede en
`enviando` más de 10 minutos (caída del worker) se recupera sola. Si el webhook
se desactiva o borra antes del envío, la entrega pasa a `omitido`.

**Migraciones**: `db/migraciones/034_webhooks_salida.sql` crea `webhooks_salida`
y `webhook_entregas` con RLS por empresa (`ENABLE` sin `FORCE` en las tablas que
recorre el despachador, igual que `flujo_avisos`).
`db/migraciones/035_webhooks_eventos.sql` agrega `webhooks_salida.eventos`
(`text[] NOT NULL DEFAULT ARRAY['factura.auditada']`) con una restricción que
exige al menos un evento y solo permite eventos válidos;
`db/migraciones/036_webhooks_eventos_negocio.sql` amplía la lista a
`factura.auditada`, `factura.estatus_cambio`, `factura.conciliada` y
`complemento_pago.registrado`.

**Pantalla Webhooks (escritorio `0.5.9`; eventos por webhook desde `0.6.0`,
cuatro eventos desde `0.6.1`)**: sección **Webhooks** en el menú Conexiones del
escritorio de Auditoría, solo para administrador y fiscalista:

- Lista los webhooks de la empresa con descripción, URL, estado
  Activo/Inactivo, eventos suscritos, último envío, último código HTTP, último
  error y conteo de entregas (enviadas, pendientes, fallidas).
- **Nuevo webhook** pide URL, descripción y los eventos a los que se suscribe
  (casillas **Factura auditada (factura.auditada)**, **Cambio de estatus en el
  SAT (factura.estatus_cambio)**, **Factura conciliada (factura.conciliada)** y
  **Complemento de pago recibido (complemento_pago.registrado)**, todas marcadas
  por omisión; se exige al menos una). Al guardar muestra el secreto `whsec_…` en un panel destacado una sola
  vez, con botón **Copiar secreto** y **Ya lo guardé**. El secreto no aparece en
  la tarjeta del webhook.
- **Editar** permite cambiar descripción, URL, eventos y estado; si la URL
  cambia, el panel muestra el secreto nuevo y avisa que las entregas pendientes
  se omitieron.
- **Probar** envía un `webhook.prueba` y reporta el código HTTP del destino o el
  motivo del fallo.
- **Ver entregas** abre una tabla con fecha, evento y UUID de la factura (con su
  resultado de auditoría o `estatus anterior → nuevo`), estado, intentos, código
  HTTP y error; las entregas en `fallido` u `omitido` tienen botón
  **Reintentar**.
- **Activar/Desactivar** y **Eliminar** con confirmación en línea.

La prueba E2E `administrador: webhooks de salida se crean, muestran el secreto
una vez y se eliminan` (en `escritorio/e2e/escritorio.spec.ts`) recorre alta
(con la casilla de estatus desmarcada para verificar la suscripción), secreto
visible una sola vez, edición de descripción y eventos (incluido el rechazo sin
ningún evento), activar/desactivar, consulta de entregas vacías, eliminación con
confirmación y que el capturista no ve la sección.

**Pruebas**: `engine/pruebas_webhooks.py` cubre la firma HMAC-SHA256, la
validación anti-SSRF de URLs, la validación y edición de eventos por webhook, el
alta/edición/borrado por API con secreto cifrado y mostrado una sola vez, la
entrega firmada al auditar una factura con un servidor HTTP local, la
deduplicación, los fallos transitorios con `Retry-After`, el fallo permanente
400, el máximo de intentos, el webhook inactivo, la prueba manual, el reintento
manual, la recuperación de una entrega atascada, el evento
`factura.estatus_cambio` con el PAC simulado (encolado solo en webhooks
suscritos, payload, firma, sin repetir el mismo estatus y sí avisar un cambio
posterior), `factura.conciliada` (conciliación automática real de un movimiento
bancario, payload y firma), `complemento_pago.registrado` (REP procesado por el
worker, payload con doctos, firma y sin duplicar al reimportar) y el
aislamiento entre dos empresas.

### Pendiente de M4

- La cuarentena general de canales (`GET /api/v1/canales/cuarentena`: firmas
  inválidas, claves desconocidas, etc.) sigue sin pantalla propia; los correos
  en cuarentena ya se ven en la bandeja de **Correo entrante**.
- Falta una prueba de entrega real del correo saliente por Resend o Brevo con
  clave y remitente verificados, además de la prueba de IMAP contra buzones
  reales de Gmail, Microsoft 365 y un IMAP con contraseña de aplicación; aquí
  se validó la secuencia IMAP con un servidor simulado y la renovación OAuth2
  con transporte simulado.
- Más eventos además de los cuatro actuales (por ejemplo estatus de
  conciliación, cancelaciones o pagos individuales).
- Carpetas compartidas, Drive y WhatsApp.

Pruebas: `engine/pruebas_canales.py`, `engine/pruebas_mapeo.py`,
`engine/pruebas_correo.py` y `engine/pruebas_webhooks.py`.
