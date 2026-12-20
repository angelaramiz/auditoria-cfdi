# Flujo en vivo, responsables y avisos por correo

Panel de la app de escritorio de **Auditoría CFDI** (versión `0.5.0`, backend
`0.23.0`) que muestra cada factura recorriendo sus etapas reales y a qué área
responsable se avisa por correo cuando encuentra hallazgos. Auditoría opera el
sistema y firma los avisos; los destinatarios son las siete áreas de la
empresa.

```mermaid
flowchart LR
  W[Worker de Auditoría] -->|eventos reales por factura| E[(flujo_eventos)]
  W -->|al guardar la auditoría| A[(flujo_avisos)]
  E -->|GET /api/v1/flujo cada segundo| D[Escritorio · Flujo en vivo]
  A -->|despachador SMTP con reintentos| S[Correo saliente]
  A -->|estado de entrega| D
  D -->|editar directorio o configurar SMTP| R[(flujo_responsables y flujo_correo_config)]
```

## Qué muestra el escritorio

La sección **Flujo en vivo** del menú *Día a día* se agregó en
`escritorio/src/FlujoVista.tsx`, `FlujoMapa.tsx` y `flujo.css`.

- **Resumen:** facturas en proceso, listas, con excepción y avisos enviados.
- **Recorrido en vivo:** mapa SVG con nueve nodos (`Recepción`, `Lectura CFDI`,
  `G1 Integridad`, `G2 Vigencia`, `G3 Cuadre aritmético`, `G4 Conciliación y
  complementos`, `G5 Categorización`, `G6 Pre-flight` y `Dictamen`). Cada nodo
  muestra cuántas facturas lo cruzaron y el estado real de la última pasada.
  Las fichas de facturas nuevas avanzan por los nodos con una animación breve;
  si el sistema pide reducir movimiento, se desactiva. El mapa tiene
  desplazamiento horizontal en ventanas angostas.
- **Responsables:** siete tarjetas (Proveedor, Fiscalista, Tesorería, Compras,
  RH, Dirección y Logística / Almacén) con su correo, estado activo, conteos de
  avisos enviados, por enviar y con error, y acciones para editar la dirección,
  activar o desactivar el área, filtrar sus avisos y reintentar los fallidos u
  omitidos. Solo administrador y fiscalista pueden editar; los demás roles
  consultan en solo lectura.
- **Correo saliente:** barra de estado y modal para guardar el servidor SMTP
  (host, puerto, SSL/TLS, STARTTLS o sin cifrado para un relay local), usuario,
  contraseña, remitente y si está activo. La contraseña se guarda cifrada y
  nunca se devuelve por la API ni aparece en la bitácora. El botón **Enviar
  prueba** manda un correo a la cuenta de quien tiene la sesión.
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
| `flujo_correo_config` | Configuración SMTP de la empresa con contraseña cifrada y remitente. |

`flujo_avisos` deja `ENABLE ROW LEVEL SECURITY` sin `FORCE`, igual que la cola
de trabajos: el despachador del worker necesita reclamar avisos de todas las
empresas con la conexión de su dueño. `rol_app`, con el que atiende la API cada
petición, sigue aislado por `app.tenant_id`. Las demás tablas nuevas conservan
`FORCE`.

## Etapas reales y avisos

`engine/ingesta.py` recibe un `ObservadorFlujo` (`engine/flujo.py`) al guardar
el lote. Por cada resultado registra `recepcion`, `lectura`, las seis puertas
`g1` a `g6` con su estado real (`ok`, `alerta`, `bloqueo`, `omitido` o `error`)
y el `dictamen` final. El observador usa su propia conexión y confirma los
eventos de cada factura al terminar esa factura, para que el escritorio los vea
en vivo y no todos juntos al cerrar la transacción del lote. Un fallo al
registrar el flujo se reporta en stderr y nunca tumba la importación.

En la misma transacción que guarda la auditoría se crea un aviso por cada área
responsable con hallazgos, agrupando todos los de esa área en un solo correo.
La clave única `(tenant_id, auditoria_id, rol)` evita duplicados si se reintenta
el guardado. El asunto empieza con `[Auditoría CFDI]` y el cuerpo saluda al
área, enumera los hallazgos con gravedad, esperado, encontrado y acción
sugerida, e incluye UUID, emisor, fecha, total y cuenta contable.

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

## Envío SMTP, reintentos y sandbox local

El hilo del worker llama a `flujo.despachar_avisos` en cada ciclo cuando el
servicio es Auditoría. El despachador:

1. Recupera avisos que quedaron en `enviando` por más de diez minutos y reclama
   hasta 20 pendientes cuyo `proximo_intento_en` ya venció, con
   `FOR UPDATE SKIP LOCKED`.
2. Si el responsable está inactivo, marca el aviso como `omitido` con el motivo.
3. Si falta configuración SMTP o está inactiva, deja el aviso `pendiente` y lo
   reintenta más tarde; al guardar y activar el correo se adelanta el siguiente
   intento.
4. Envía el correo fuera de la transacción para no retener la fila mientras
   responde el servidor. Cada fallo incrementa `intentos` y programa una espera
   exponencial (60 s, 120 s, y así hasta una hora) con un máximo configurable
   (`AUDITORIA_FLUJO_MAX_INTENTOS`, por omisión 5) antes de pasar a `fallido`.
5. Guarda el `Message-ID` en la bitácora al enviar una prueba y registra en
   `flujo_avisos` remitente, destinatario, fecha de envío y último error.

### Direcciones de ejemplo y sandbox

Los correos iniciales del directorio usan el dominio reservado
`frigorificobajio.example.mx`. El despachador **nunca** los manda a un servidor
SMTP real: los marca `omitido` con un motivo visible y el botón **Reintentar**
exige corregir la dirección antes de volver a encolarlos. El remitente tampoco
puede ser de ejemplo en un servidor real.

La única excepción es un **sandbox local**: si el host SMTP configurado es de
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
| `AUDITORIA_SMTP_HOST`, `AUDITORIA_SMTP_PUERTO`, `AUDITORIA_SMTP_SEGURIDAD` | Servidor, puerto (`465` por omisión) y modo (`ssl`, `starttls`, `ninguna`). |
| `AUDITORIA_SMTP_USUARIO`, `AUDITORIA_SMTP_PASSWORD` | Credenciales de autenticación. |
| `AUDITORIA_SMTP_REMITENTE`, `AUDITORIA_SMTP_REMITENTE_NOMBRE` | Cuenta y nombre visible de Auditoría. |
| `AUDITORIA_SMTP_TIMEOUT` | Tiempo máximo de conexión SMTP en segundos (20 por omisión). |
| `AUDITORIA_FLUJO_MAX_INTENTOS` | Número máximo de intentos antes de marcar un aviso como fallido (5 por omisión). |

La configuración guardada en `flujo_correo_config` tiene prioridad sobre las
variables de entorno de la empresa.

## Endpoints

Solo se montan en el servicio Auditoría:

| Método y ruta | Rol | Descripción |
|---|---|---|
| `GET /api/v1/flujo` | Cualquiera con sesión | Snapshot con eventos, facturas recientes, contadores, avisos, responsables, configuración pública de correo y trabajos activos. Acepta `limite_eventos`, `limite_facturas` y `limite_avisos`. |
| `PATCH /api/v1/flujo/responsables/{rol}` | Administrador o fiscalista | Actualiza correo y si el área está activa. Los avisos pendientes pasan al correo nuevo. |
| `POST /api/v1/flujo/responsables/{rol}/reintentar` | Administrador o fiscalista | Devuelve a la cola los avisos fallidos u omitidos del área. |
| `PUT /api/v1/flujo/correo` | Administrador o fiscalista | Guarda la configuración SMTP; si la contraseña va vacía conserva la anterior. |
| `POST /api/v1/flujo/correo/probar` | Administrador o fiscalista | Envía un correo de prueba a la cuenta indicada o a la del usuario. |

## Pruebas y verificación

- `python engine/pruebas_flujo.py`: integración contra PostgreSQL local; cubre
  directorio, permisos, aislamiento entre empresas, nueve etapas reales,
  enrutamiento, creación de avisos, bloqueo de direcciones de ejemplo en SMTP
  real, modo sandbox local, reintento, envío con un SMTP falso en memoria,
  contraseña cifrada, bitácora y correo de prueba.
- `python engine/pruebas_worker_hilo.py`, `pruebas_api.py` y `pruebas_m2.py`:
  regresión del worker en hilo, API e ingesta.
- `npm run e2e:auditoria` en `escritorio/`: Electron real con Playwright;
  incluye abrir **Flujo en vivo**, verificar los nueve nodos, la factura en
  dictamen, los siete responsables, un aviso firmado, el modal de correo, la
  edición de un responsable, abrir el detalle de la factura y el modo de solo
  lectura del capturista.
- Verificación local con el buzón sandbox del sistema auditor: se configuró
  SMTP `127.0.0.1:2525` sin TLS desde el panel/API, se envió el correo de prueba
  y los avisos pendientes, y se confirmó por IMAP en `127.0.0.1:1143` que los
  mensajes llegaron al `INBOX` con los asuntos `[Auditoría CFDI]`. Las
  credenciales del sandbox no se guardan en el repositorio.
- Capturas reales en Electron a 1440, 1120 y 880 px sin desbordes de página ni
  de tarjetas; el mapa usa su propio desplazamiento horizontal cuando no cabe.

## Pendientes y alcance

- Para avisos externos reales hay que configurar un SMTP y un remitente
  verdaderos y reemplazar las direcciones `.example.mx` del directorio de cada
  empresa. Hasta entonces los avisos a esas direcciones quedan `omitido` en
  cualquier servidor que no sea el sandbox local.
- Los avisos son texto agrupado por factura y rol responsable; no adjuntan XML
  ni PDF.
- El informe de auditoría recibido para `master @ 42d1ce19` señala A1 (cola del
  worker bloqueada por RLS en PostgreSQL gestionado): ya quedó corregido en
  `0.22.5` y `0.22.6` con el worker en hilo y la migración
  `026_worker_sin_force_rls.sql`. Los demás hallazgos de ese informe (A2 a A4,
  autenticación, higiene, EFOS/Nómina, motor de correo entrante/saliente
  unificado) son trabajo separado y no se modificaron en esta entrega.
