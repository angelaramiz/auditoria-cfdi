# Despliegue: tres modos con la misma imagen

La imagen del `Containerfile` sirve para los tres modos. El punto de entrada
(`engine/arranque.py`) espera a PostgreSQL, aplica migraciones pendientes (con
candado para que solo una réplica migre) y levanta la API (`api`), el worker
(`worker`) o ambos procesos con `api` + `AUDITORIA_WORKER_EN_HILO=1`.

| Modo | Base de datos | Archivos | Worker | TLS |
|---|---|---|---|---|
| Empresa (Docker Compose) | Contenedor `db` | Volumen `archivos` | Servicio `worker` | Caddy interno opcional (`--profile tls`) |
| Render | PostgreSQL gestionado | Disco persistente `/datos/archivos` | Hilo dentro de la API | Borde de Render |
| VPS | Contenedor `db` o gestionada | Volumen `archivos` | Servicio `worker` | Caddy con Let's Encrypt |

## Antes de desplegar

1. Copia `.env.example` a `.env` y completa:
   - `POSTGRES_PASSWORD` larga.
   - `AUDITORIA_BOVEDA_LLAVE` (32 bytes en base64 o frase larga). En
     producción (`AUDITORIA_ENTORNO=produccion`) es obligatoria; sin ella no
     arranca la API y se pierde la posibilidad de descifrar secretos TOTP.
   - `AUDITORIA_ORIGENES` (CORS: `app://auditoria,app://contabilidad` para los
     escritorios; ya no se acepta `null`) y `AUDITORIA_WEBAUTHN_*` con tu
     dominio.
2. `.env` no se versiona. En Render los secretos se capturan como variables
   `sync: false`.
3. Alta de la primera empresa y usuario administrador:
   `python engine/api_cli.py empresa ...`, `usuario ...`, `mfa ...`.

## 1. Modo empresa (servidor propio, red interna o VPN)

```bash
cp .env.example .env      # editar secretos
docker compose up -d --build
docker compose ps         # db, api (8080) y worker deben estar arriba
python scripts/humo.py --url http://127.0.0.1:8080
```

- `db` publica 5433; `api` publica 8080; `worker` comparte la imagen, el
  volumen `/datos/archivos` y la red interna.
- Contenedores sin privilegios, `cap_drop: ALL`, `read_only: true` y
  `no-new-privileges`.
- La app de escritorio se conecta a `http://<ip-o-nombre>:8080` por la red
  interna o VPN.

### TLS interno opcional

```bash
AUDITORIA_DOMINIO=auditoria.empresa.local docker compose --profile tls up -d --build
```

Caddy usa `tls internal` y publica 443/80. Exporta su CA raíz y confíala en
los equipos que usarán la app (`docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt`).
Luego prueba con `python scripts/humo.py --url https://auditoria.empresa.local --inseguro`.

## 2. Render

El blueprint es `render.yaml`: un servicio web Docker con la imagen del repo y
PostgreSQL gestionado. Con `AUDITORIA_WORKER_EN_HILO=1`, el worker corre como
hilo demonio dentro de la API, arranca en el lifespan de FastAPI, se reinicia
si el bucle sale por un error inesperado y publica su latido en `/salud`; así
comparten archivos y no hace falta separar servicios (Render no comparte discos
entre servicios). La misma imagen atiende los dos productos con
`AUDITORIA_SERVICIO=auditoria|contabilidad`.

### Variables de base en el Blueprint de Render (24 dic 2026)

Producción ya usa Supabase, no `auditoria-db`, pero `render.yaml` seguía
tomando `DATABASE_URL` de `fromDatabase: auditoria-db` y no declaraba
`AUDITORIA_IDENTIDAD_URL`. El cambio de configuración deja así las cosas:

- `auditoria-cfdi` (único servicio activo del Blueprint): `DATABASE_URL` y
  `AUDITORIA_IDENTIDAD_URL` se declaran con `sync: false` y sin valor. Se
  capturan a mano en el panel de Render con el session pooler IPv4 de
  Supabase; el repo no guarda cadenas de conexión ni contraseñas.
- `contabilidad-cfdi` es un servicio web Docker **independiente**, creado a
  mano y no gestionado por el `render.yaml` activo (el bloque del final está
  comentado). Sus `DATABASE_URL` y `AUDITORIA_IDENTIDAD_URL` se revisan y
  fijan a mano en su propio panel. El bloque comentado queda alineado a
  `sync: false` por si algún día se incorpora al Blueprint.
- `auditoria-db` se deja declarada en `render.yaml` como respaldo temporal
  hasta el 17-ene-2027, aunque ya no la use `DATABASE_URL`. No se quita todavía.

Comportamiento de Render que respalda el cambio (documentación oficial):

- `sync: false` solo pide valor al crear el Blueprint por primera vez; al
  actualizar un Blueprint existente Render **ignora** las variables con
  `sync: false` y hay que capturarlas a mano en el panel
  ([Blueprint YAML Reference, "Prompting for secret values"](https://render.com/docs/blueprint-spec.md#prompting-for-secret-values)).
  Render además **conserva** las variables existentes aunque se omitan del
  archivo ([Blueprint YAML Reference, "Setting environment variables"](https://render.com/docs/blueprint-spec.md#setting-environment-variables)).
  Por tanto, pasar `DATABASE_URL` de `fromDatabase` a `sync: false` no borra
  el valor actual: deja de gestionarlo el Blueprint y hay que comprobar en el
  panel que cada servicio tenga el de Supabase antes de sincronizar.
- Quitar una definición de `render.yaml` **no borra** el recurso; los recursos
  existentes permanecen salvo excepciones como réplicas de lectura
  ([Blueprints, "Deleting resources"](https://render.com/docs/infrastructure-as-code.md#deleting-resources)).
- El Blueprint sincroniza solo al hacer push a su rama ligada y redespliega
  los servicios afectados salvo que se desactive *Auto Sync* en la página de
  ajustes del Blueprint
  ([Blueprints, "Disabling automatic sync"](https://render.com/docs/infrastructure-as-code.md#disabling-automatic-sync)).
- `autoDeploy: false` en el servicio equivale al campo actual
  `autoDeployTrigger: off`: un commit nuevo no publica por sí solo
  ([Blueprint YAML Reference, `autoDeployTrigger`](https://render.com/docs/blueprint-spec.md#autodeploytrigger)).

**Fusionar no publica (1 ene 2027).** `render.yaml` lleva `autoDeploy: false` en
el servicio activo y en el bloque comentado de Contabilidad. El archivo solo no
alcanza; **antes de fusionarlo** hay que dejar así el panel de Render:

1. Blueprint: *Auto Sync: No*. Con la sincronización activa, el propio cambio de
   `render.yaml` puede volver a desplegar.
2. `auditoria-cfdi`: *Auto-Deploy: Off*. Mientras no se sincronice el Blueprint
   manda lo que diga el panel, no el archivo.
3. `contabilidad-cfdi`: *Auto-Deploy: Off*. El Blueprint no lo gestiona.
4. En los dos servicios, `DATABASE_URL` y `AUDITORIA_IDENTIDAD_URL` tienen el
   valor de Supabase.

Desde entonces cada publicación se pide con *Manual Deploy* en cada servicio, y
la app aplica sus migraciones al arrancar. `engine/pruebas_render.py` avisa si
el archivo vuelve a publicar solo o a tomar la conexión de `auditoria-db`.

**Instancias desplegadas (actualizado el 22 dic 2026, plan gratuito):**

| Servicio | URL | `/salud` verificado | Base lógica |
|---|---|---|---|
| Auditoría | https://auditoria-cfdi.onrender.com | `200 {"estado":"ok","version":"0.38.0","servicio":"auditoria"}` | base lógica `auditoria` + `identidad` en el proyecto Supabase `auditoria-cfdi` (`us-west-2`, session pooler IPv4) |
| Contabilidad | https://contabilidad-cfdi.onrender.com | `200 {"estado":"ok","version":"0.38.0","servicio":"contabilidad"}` | base lógica `contabilidad` + `identidad` (bases separadas en el mismo proyecto Supabase; `identidad` es compartida) |

- **21 dic 2026, migración de base a Supabase (escritorio 0.6.2):** PostgreSQL de producción pasó de `auditoria-db` (Render) a un proyecto de Supabase en `us-west-2` (plan Free) con tres bases lógicas dentro del mismo servidor (`auditoria`, `contabilidad` e `identidad`). Los datos se copiaron con `pg_dump`/`psql` y se verificaron tabla por tabla y secuencia por secuencia: Auditoría 1,365 filas, Contabilidad 36 e Identidad 67. Ambos servicios de Render usan `DATABASE_URL` y `AUDITORIA_IDENTIDAD_URL` con el session pooler IPv4 de Supabase. La instancia `auditoria-db` de Render queda como respaldo temporal hasta su expiración (17 ene 2027). El escritorio `0.6.2` reemplaza el bloque de empresa, usuario, servidor, OTA y salida del pie de la barra lateral por una tarjeta compacta **Cuenta y sesión** que abre una ventana con esos datos; E2E de Auditoría (4) y Contabilidad (2) en verde; publicado por OTA como `escritorio-v0.6.2`.
- **21 dic 2026, escritorio 0.6.3 (backend 0.31.0):** la pantalla **Banco** muestra el resultado de la comparación de cada movimiento conciliado (movimiento bancario contra factura PUE o REP, importe, moneda, dirección, fecha contra la ventana automática, diferencia y origen, con veredicto **Coincide al centavo** o **Diferencia X**) y las sugerencias explican importe, fecha y motivo; la pantalla **Contabilidad** agrega la pestaña **Pólizas del mes** para ver la póliza de resultados con Debe/Haber, cuenta, contraparte, concepto, origen, regla o justificación, filtros y totales sin descargar el CSV. Sin cambios de backend ni migraciones. E2E de Auditoría 4/4 (con paso nuevo de banco) y Contabilidad 2/2 (con paso nuevo de pólizas) en verde; publicado por OTA como `escritorio-v0.6.3`.
- **22 dic 2026, versión 0.38.0 (escritorio sigue 0.6.9, sin OTA):** la PWA de aprobaciones entra solo con la passkey del dispositivo sin escribir correo ni contraseña y mantiene la sesión iniciada. `POST /api/v1/cuenta/sesiones/passkey/desafio` acepta cuerpo vacío o sin `email` y emite un desafío descubrible (`descubrible: true`, sin `allowCredentials`); `POST /api/v1/cuenta/sesiones/passkey` sin `email` identifica la cuenta por la credencial registrada, valida el `userHandle` si viene y consume el desafío una sola vez; las passkeys nuevas se registran con `residentKey: "required"` y `userVerification: "required"` (las anteriores siguen entrando con correo y passkey). La migración de identidad `004_sesion_persistente_passkey.sql` agrega `cuentas_sesiones.persistente` y permite `cuenta_id` nulo en `cuentas_desafios`; `POST /api/v1/cuenta/sesiones` y `/sesiones/passkey` aceptan `recordar: true` para una sesión que se renueva con cada uso (30 días de inactividad por omisión, `AUDITORIA_SESION_PERSISTENTE_DIAS`). La PWA muestra primero **Entrar con passkey**, debajo el formulario con la casilla **Mantener la sesión iniciada en este dispositivo** marcada por omisión, reintenta el canje de la sesión de empresa si vence y sube el service worker a `aprobaciones-v6`. Pruebas: `pruebas_identidad_base.py` (sesión persistente deslizante, desafío descubrible, un solo uso, `userHandle`), `pruebas_recordar_escritorio.py` y `pruebas_soporte_agente.py`; E2E de la PWA 1/1 (recarga con sesión persistente y entrada solo con passkey con autenticador virtual), Auditoría 7/7 y Contabilidad 2/2; `scripts/verificar.py` 39/40 (solo la falla de entorno conocida de `pruebas_correo.py` por el buzón activo del sandbox local). Desplegado en Render (`/salud` en 0.38.0 con worker vivo en ambos servicios; migración 004 aplicada en la base `identidad` de Supabase y desafío descubrible verificado en producción). Sin OTA: el escritorio no cambió.
- **22 dic 2026, versión 0.37.0 (escritorio 0.6.9):** conciliación bancaria manual asistida. `GET /api/v1/banco/documentos` devuelve facturas PUE/PPD/canceladas (con `elegible` y motivo) y REP con todos sus detalles, contraparte, conceptos, parcialidades y claves del SAT con descripción (`engine/catalogos_sat.py`): método PUE/PPD, forma de pago, uso de CFDI, exportación, regímenes fiscales, tipo de comprobante y objeto de impuesto; filtros `texto`, `tipo`, `direccion`, `moneda` y `disponible`. `GET /api/v1/banco/movimientos?texto=` busca en descripción, referencia, banco, cuenta, importe y fecha. Migración `038_banco_sat_detalle.sql`: guarda nombre del receptor, uso de CFDI, exportación y regímenes en `facturas`, y clave de unidad y objeto de impuesto en `conceptos` (también viaja por el puente a Contabilidad); las facturas previas muestran — en esas claves hasta reimportar su XML. El escritorio 0.6.9 agrega la **Mesa de conciliación manual** dentro de Banco: buscador del estado de cuenta junto a facturas/REP (con claves del SAT y filtro de mismo sentido y moneda), plantilla con todos los detalles, comprobaciones de dirección/moneda/importe/fecha/referencia, **Conciliar movimiento con este documento** y **Copiar plantilla** en TSV. E2E Auditoría 7/7 (con búsqueda, plantilla, claves SAT, diferencia y conciliación manual completa), Contabilidad 2/2 y PWA 1/1; `scripts/verificar.py` 39/40 (solo la falla de entorno conocida de `pruebas_correo.py` por el buzón activo del sandbox local). Desplegado en Render (`/salud` en 0.37.0 con worker vivo en ambos servicios) y publicado por OTA como `escritorio-v0.6.9` (el endpoint ofrece 0.6.8 → 0.6.9 y 0.6.9 al día en ambos productos).
- **22 dic 2026, escritorio 0.6.8 (backend 0.36.0, sin cambios de backend):** la app de escritorio muestra el estado de resultados, el detalle por factura y concepto, la conciliación bancaria detallada y las pólizas del mes como hojas de cálculo tipo Excel (`escritorio/src/HojaCalculo.tsx` y `hoja.css`): letras de columna, números de fila, encabezado y pie fijos, búsqueda en la hoja, selección de celda con flechas y referencia («Celda G1»), **Copiar hoja** en TSV para Excel/Google Sheets y Ctrl+C para la celda. Contabilidad: hoja **Estado de resultados por cuenta** (secciones, totales, utilidad bruta y utilidad operativa/resultado), nueva hoja **Detalle por factura y concepto** (con los pendientes de clasificar al final) y **Pólizas del mes** en la misma hoja; Auditoría: hoja **Detalle de conciliación** en Banco (una fila por enlace movimiento-documento, incluidos repartos 1:N, y una por movimiento sin conciliar con sugerencias, importes, diferencia, coincidencia y ventana de fecha). E2E Contabilidad 2/2, Auditoría 7/7 y PWA 1/1; `scripts/verificar.py` 39/40 (solo falla de entorno conocida de `pruebas_correo.py`). Publicado por OTA como `escritorio-v0.6.8`; Render sigue en 0.36.0 sin redeploy.
- **22 dic 2026, versión 0.36.0 (escritorio 0.6.7):** la PWA de aprobaciones recibe en tiempo real las solicitudes de acceso al escritorio (login con passkey del móvil, `autorizar-movil` de una sesión de alta y sesión recordada con método móvil), sin escanear el QR. Nuevo canal SSE por cuenta y servicio (`POST /api/v1/cuenta/eventos/pase`, `GET /api/v1/cuenta/eventos/pendientes`, `GET /api/v1/cuenta/eventos?pase=...`) respaldado por `engine/avisos_pwa.py` (pendientes, pase de 10 min y latido de 15 s en memoria del proceso API); la PWA muestra la tarjeta **Te piden entrar con tu passkey**, aprueba con la passkey del dispositivo de confianza, avisa con notificación del sistema si se permiten y consulta pendientes al abrir, al volver a la pestaña y cada 20 s; service worker `aprobaciones-v5`. El enlace `?escritorio=` del QR sigue como respaldo. Escritorio 0.6.7: la espera de la passkey móvil indica que la PWA abierta recibe la solicitud al instante. Pruebas: `pruebas_recordar_escritorio.py` (sección 5c-avisos: pendientes, aislamiento, pase, SSE en vivo, expiración y retiro al aprobar), E2E nueva `escritorio/e2e/pwa-aprobaciones.spec.ts` con Chromium headless y autenticador virtual WebAuthn (1/1), Auditoría 7/7, Contabilidad 2/2 y OTA 2/2; `scripts/verificar.py` 39/40 (solo la falla de entorno conocida de `pruebas_correo.py` por el buzón activo del sandbox local). Desplegado en Render (`/salud` en 0.36.0 con worker vivo) y publicado por OTA como `escritorio-v0.6.7`.
- **22 dic 2026, versión 0.35.0 (escritorio 0.6.6):** la pantalla **Correo entrante** muestra la bandeja **Correos recibidos** con cada correo que ya revisó el worker IMAP: remitente, asunto, fecha, tamaño, adjuntos y resultado (facturas encoladas con su UUID, duplicados, rechazos con su motivo o cuarentena del mensaje). Nueva tabla `correo_mensajes` (migración `037_correo_mensajes.sql`, RLS por empresa y `FORCE ROW LEVEL SECURITY`) que no guarda el cuerpo ni las credenciales del buzón, y `GET /api/v1/canales/correo/{id}/mensajes` (solo administrador y fiscalista; 404 para otra empresa). El escritorio agrega el panel, un selector de buzón si hay varios y el botón **Actualizar bandeja**; `preparar.py mensaje` siembra correos para la E2E. Verificado con `scripts/verificar.py` (39/40; solo falla la prueba de entorno conocida de `pruebas_correo.py` por el buzón activo del sandbox local que comparte la base), E2E de Auditoría 7/7, Contabilidad 2/2 y OTA 2/2. Desplegado en Render (`/salud` en 0.35.0 con worker vivo) y publicado por OTA como `escritorio-v0.6.6`.
- **21 dic 2026, versión 0.34.0 (escritorio 0.6.5, sin cambios de escritorio):** el motor fiscal audita las retenciones de honorarios en la Puerta G3 y deja de confiar en lo declarado. `Factura` recibe `regimen_emisor` y `regimen_receptor`; `Concepto.retenciones` guarda las retenciones por concepto (Impuesto 001 ISR, 002 IVA, 003 IEPS con Base, TasaOCuota e Importe). Para persona física (RFC 13) a persona moral (RFC 12) en comprobantes de ingreso con servicios profesionales (régimen 612, 621 o 626; u otros regímenes solo si todos los conceptos son profesionales y como ALERTA): ISR esperado 10% en 612/621 y 1.25% en RESICO 626, IVA retenido 2/3 exactos del IVA trasladado con `Fraction` y `q_fraccion` (16% → $1,066.67 sobre $10,000; frontera 8% → $533.33), omisión de retenciones (BLOQUEO en 612/621/626, ALERTA en el resto), cuadre de retenciones por concepto contra cabecera y validación de coherencia en PDF/Excel/CSV sin conceptos. Hallazgos nuevos: `FISCAL_RET_ISR_TASA`, `FISCAL_RET_ISR_IMPORTE`, `FISCAL_RET_IVA_TASA`, `FISCAL_RET_IVA_IMPORTE`, `FISCAL_RET_OMITIDA_ISR`, `FISCAL_RET_OMITIDA_IVA`, `FISCAL_RET_CABECERA` y, en documentos sin conceptos, `FISCAL_RET_IVA_INCOHERENTE`, `FISCAL_RET_ISR_INCOHERENTE` y `FISCAL_RET_NEGATIVA`. Sin falsos positivos en PM a PM, emisor 612 que vende mercancía, facturas mixtas ni RESICO con 1.25%. Pruebas nuevas en `engine/pruebas.py` y `engine/pruebas_cfdi.py` (10 fixtures en `engine/fixtures_retenciones/`); las 16 fixtures existentes y los 43 casos del simulador siguen en verde. E2E del escritorio contra el backend 0.34.0: Auditoría 7/7 (incluye una prueba nueva que carga por la interfaz un CFDI de honorarios con ISR retenido al 5% y verifica que la bandeja lo marca como excepción y que el detalle muestra G3 en FALLA con `FISCAL_RET_ISR_TASA` y `FISCAL_RET_ISR_IMPORTE` con su evidencia), Contabilidad 2/2 y OTA 2/2. Documentado en `docs/retenciones-honorarios.md`. Desplegado en Render (`/salud` en 0.34.0 con worker vivo).
- **21 dic 2026, versión 0.33.0 (escritorio 0.6.5):** el login del escritorio agrega **Entrar con la passkey de mi móvil** para pedirla directo desde el correo, sin contraseña ni código: nuevo `POST /api/v1/cuenta/escritorio/solicitud-movil` (público) que solo crea la solicitud si la cuenta está activa y tiene una passkey de un móvil de confianza en ese servicio, responde igual exista o no el correo (sin revelar cuentas ni el nombre) y limita a 10 solicitudes por cuenta y servicio cada 10 minutos. La app reintenta sola hasta tres veces la solicitud si la red falla antes de llegar al servidor y, al consultar el resultado, un corte momentáneo ya no cancela la solicitud: muestra «Se perdió la conexión. Reintentando…» y sigue consultando. Si la cuenta ya activó MFA mientras estaba en la pantalla de alta, lo indica para volver al inicio de sesión y entrar con contraseña y código. El login se compactó para caber en la ventana por omisión sin barra de desplazamiento. Pruebas de backend de sesión recordada ampliadas (solicitud pública, aprobación con passkey falsa, límite 429), E2E Auditoría 6/6 (con cortes de red simulados en la solicitud y en la consulta), Contabilidad 2/2 y OTA 2/2 en verde. Desplegado en Render (`/salud` en 0.33.0 con worker vivo) y publicado por OTA como `escritorio-v0.6.5`.
- **21 dic 2026, escritorio 0.6.4 (backend 0.32.0):** el modal **Actualización OTA** se dibuja sobre toda la ventana mediante un portal, de modo que en la pantalla de inicio de sesión ya no queda atrapado ni recortado por la tarjeta de login (que recorta su contenido por la animación de entrada); su ancho y alto se adaptan al espacio disponible. Además, el login ya no se queda en el mensaje de «Activa MFA o registra una passkey»: cuando la cuenta base no tiene segundo factor activo ofrece **Autorizar con la passkey de mi móvil** (QR y enlace a `/aprobaciones/?escritorio=...`, con sesión recordada para las próximas aperturas) o **Activar MFA con app autenticadora** (QR, clave y código de 6 dígitos, entrando en el mismo paso). La prueba E2E OTA verifica que el fondo cubre toda la ventana, que el modal y el botón **Instalar y reiniciar** caben sin recorte y que no hay desbordamiento horizontal; E2E OTA 2/2, Auditoría 5/5 (con el caso de cuenta sin MFA) y Contabilidad 2/2 en verde. Publicado por OTA como `escritorio-v0.6.4`.
- **21 dic 2026, versión 0.32.0 (escritorio 0.6.4):** el login del escritorio ya no se queda atrapado cuando la cuenta base no tiene un segundo factor activo. La respuesta de `POST /api/v1/cuenta/sesiones` incluye `requiere_configurar_segundo_factor` (y `registro`/`vinculación` lo devuelven de forma coherente); con esa señal, la pantalla de login muestra **Autorizar con la passkey de mi móvil** (nuevo `POST /api/v1/cuenta/escritorio/autorizar-movil`, disponible también para la sesión de alta: crea la sesión recordada del equipo y devuelve el enlace `/aprobaciones/?escritorio=...`, su QR y el token recordado; la aprobación con la passkey del dispositivo de confianza entrega la sesión completa y el escritorio guarda la sesión recordada para pedirla en próximas aperturas) y **Activar MFA con app autenticadora** (QR, clave manual, código de 6 dígitos y entrada en el mismo paso). Si la cuenta no tiene móvil de confianza con passkey en ese servicio, explica el motivo y queda la opción de MFA. La prueba E2E de Auditoría suma el caso de una cuenta sin MFA que activa el segundo factor desde el login (5/5); pruebas de backend de identidad y sesión recordada ampliadas; E2E de Contabilidad 2/2 y OTA 2/2 en verde. Verificado con `scripts/verificar.py`: 35 de 36 pruebas de backend y los 4 chequeos de escritorio en verde. `pruebas_correo.py` no pasó en este equipo porque su barrido periódico de buzones cuenta también el buzón activo del sandbox local que comparte la base (falla de entorno, sin relación con estos cambios). Las pruebas de identidad, sesión recordada, OTA y las E2E de Auditoría (5/5), Contabilidad (2/2) y OTA (2/2) pasaron. Desplegado en Render (`/salud` en `0.32.0` con worker vivo) y publicado por OTA como `escritorio-v0.6.4`.
- **21 dic 2026, versión 0.31.0 (escritorio 0.6.1):** eventos `factura.conciliada` y `complemento_pago.registrado` para webhooks (migración `036_webhooks_eventos_negocio.sql`; ganchos en `banco.py` para conciliación automática/manual/reparto y en `ingesta.py` al guardar REP; suscripción por webhook y dedupe por movimiento/REP) y revocación OCSP opcional del certificado del emisor (`engine/ocsp.py`, `red_segura` con `permitir_http_publico` solo para OCSP, hecho `revocacion_certificado` en `verdad.py` con `AUDITORIA_OCSP=1`). Escritorio `0.6.1` con las dos casillas nuevas en **Webhooks**. Pruebas nuevas `engine/pruebas_ocsp.py`, ampliación de `engine/pruebas_webhooks.py`, `engine/pruebas_red_segura.py` y E2E de Auditoría. Verificado con `scripts/verificar.py` (40 pasos). Desplegado en Render y publicado por OTA como `escritorio-v0.6.1`.
- **21 dic 2026, versión 0.30.0 (escritorio 0.6.0):** segundo evento de webhooks, `factura.estatus_cambio`, con suscripción por webhook. La migración `035_webhooks_eventos.sql` agrega `webhooks_salida.eventos` (lista no vacía, solo `factura.auditada` y `factura.estatus_cambio`; los webhooks existentes conservan solo `factura.auditada`). `api_webhooks.py` acepta y edita `eventos`; `api_sat.py` llama a `webhooks.encolar_estatus` dentro de un savepoint cuando `POST /api/v1/sat/estatus/{uuid}` cambia el estatus de la factura; `webhooks.py` filtra por evento suscrito, arma el payload del cambio (`estatus_anterior`, `estatus_nuevo`, `estado_sat`, `codigo`, `mensaje`, `consulta_id`) y no repite el aviso si el último estatus notificado ya era el nuevo. La pantalla **Webhooks** (escritorio `0.6.0`) agrega las casillas de eventos al crear/editar, muestra los eventos suscritos en la tarjeta y el cambio `anterior → nuevo` en las entregas. Pruebas nuevas en `engine/pruebas_webhooks.py` (unidad y flujo real con el PAC simulado) y E2E de Auditoría (4 pruebas). Verificado con `scripts/verificar.py` (39 pasos). Desplegado en Render y publicado por OTA como `escritorio-v0.6.0`.
- **21 dic 2026, escritorio 0.5.9 (backend 0.29.0):** sección **Webhooks** en el escritorio de Auditoría (menú Conexiones, administrador y fiscalista): lista los webhooks con estado, último envío, último código HTTP, último error y conteo de entregas; alta y edición con panel del secreto `whsec_…` mostrado una sola vez y botón para copiarlo; la edición de la URL rota el secreto y avisa que las entregas pendientes se omitieron; **Probar** envía `webhook.prueba` y reporta el código HTTP; **Ver entregas** muestra fecha, evento/UUID, estado, intentos, código HTTP y error con botón **Reintentar** en fallidas u omitidas; **Activar/Desactivar** y **Eliminar** con confirmación. El capturista no ve la sección. E2E de Auditoría en verde (4 pruebas, incluida la de webhooks). Backend sin cambios (`0.29.0`), escritorio `0.5.9`. Publicado por OTA como `escritorio-v0.5.9`.
- **21 dic 2026, versión 0.29.0:** webhooks de salida. `db/migraciones/034_webhooks_salida.sql` crea `webhooks_salida` y `webhook_entregas` (RLS por empresa; `ENABLE` sin `FORCE` para que el despachador recorra todas las empresas). `engine/webhooks.py` encola `factura.auditada` al guardar la auditoría (dedupe por resultado previo), firma HMAC-SHA256 sobre `<timestamp>.<cuerpo>` y despacha por HTTPS validado con `red_segura`, sin redirecciones; 3xx/4xx (salvo 408/425/429) son fallos permanentes, los transitorios respetan `Retry-After` o espera exponencial desde 60 s con tope `AUDITORIA_WEBHOOK_MAX_INTENTOS` (8 por omisión), recupera entregas en `enviando` tras 10 minutos y omite las de webhooks inactivos. `engine/api_webhooks.py` expone `/api/v1/webhooks` (alta con secreto mostrado una sola vez, edición con rotación al cambiar URL, borrado, prueba con límite de frecuencia, listado de entregas y reintento manual). `engine/ingesta.py` y `engine/worker.py` se integran (contador `webhooks_encolados`, hilo `worker-webhooks`). Pruebas nuevas `engine/pruebas_webhooks.py`. Backend `0.29.0`; escritorio sin cambios (`0.5.8`). Verificado con `scripts/verificar.py` (39 pasos: 35 pruebas de backend + 4 de escritorio). Desplegado en Render y `/salud` en `0.29.0` con worker vivo.
- **21 dic 2026, versión 0.28.0:** verificación criptográfica de sellos para CFDI 3.3. Se agregó la hoja oficial del SAT `cadenaoriginal_3_3.xslt` (descargada de `sat.gob.mx`, SHA-256 `2cfd68ff167c88c9a0ce449c32b6fe1110e18c846d03812ca302d9defe672745`) con sus cinco hojas incluidas que faltaban (`ecc11`, `consumodecombustibles`, `terceros11`, `Pagos10`, `CartaPorte`); todas quedaron registradas en `engine/xslt/procedencia.json` con URL, SHA-256 y tamaño, y los `href` remotos se reescribieron a archivos locales. `sellos.py` elige la hoja según `Comprobante@Version` (4.0 → `cadenaoriginal_4_0.xslt`; 3.3 → `cadenaoriginal_3_3.xslt`), valida complementos con los namespaces declarados en la hoja de esa versión y cita "Cadena original oficial del CFDI 4.0" o "3.3" en la evidencia. Un CFDI 3.3 ahora confirma certificado, sello del emisor, sello del timbre y cadena de confianza; versiones distintas de 4.0/3.3 (p. ej. 3.2) y complementos no reconocidos por la hoja de su versión siguen en `no_verificable`, nunca `contradicho`. `estado_certificados` agrega `xslt_cfdi_33_disponible`. Pruebas nuevas en `engine/pruebas_sellos.py`: cadena oficial 3.3 (300 caracteres) con el borrador de prueba, CFDI 3.3 firmado con certificados RSA generados (4 hechos confirmados), alteración del total después de sellar (sello del emisor contradicho, timbre válido), complemento no reconocido y versión 3.2. Backend `0.28.0`, escritorio sigue `0.5.8`. Verificado con `scripts/verificar.py` (38 pasos). Sin migraciones. Desplegado en Render y `/salud` en `0.28.0` con worker vivo.
- **21 dic 2026, versión 0.27.0:** el correo entrante interpreta facturas en el cuerpo del mensaje. `facturas_en_cuerpo` en `engine/correo.py` extrae XML CFDI incrustado en `text/plain` o `text/html` (incluido el XML escapado dentro de `<pre>`, conservando el prólogo `<?xml …?>` y el fragmento tal cual) y tablas de factura en tablas HTML, texto CSV/TSV/`;`/`|` o bloques `Campo: valor`. La detección usa los alias de `tabular.py` o la plantilla de mapeo del buzón (sin exigir hoja ni fila fija); solo pasan filas con UUID válido o RFC de emisor válido con total o subtotal numérico, y se descartan prosa, tablas de maquetación y totales. Las filas se emiten como `cuerpo_correo.csv` con encabezados canónicos y los XML como `cuerpo_correo_1.xml`, etc.; todos los candidatos pasan por las mismas verificaciones que los adjuntos (remitente, SPF/DKIM/DMARC, tamaño, peligro, extensión, `recibir_archivo` con `origen="correo"`). El tope `AUDITORIA_CORREO_MAX_ADJUNTOS` cuenta adjuntos y candidatos del cuerpo juntos y el resumen de revisión agrega el contador `cuerpo`; sin facturas legibles el mensaje sigue en cuarentena `correo_sin_adjuntos`. La plantilla de mapeo del buzón ahora se descifra y normaliza al inicio de la revisión para poder leer tablas del cuerpo con encabezados personalizados. Escritorio `0.5.8` (texto de la sección **Correo entrante** actualizado); backend `0.27.0`. Verificado con `scripts/verificar.py` (38 pasos) y E2E de Auditoría, Contabilidad y OTA en verde. Sin migraciones. Desplegado en Render y publicado por OTA como `escritorio-v0.5.8`.
- **21 dic 2026, versión 0.26.0:** cierre de M4, M6, N8 y U1 de la reauditoría. El escritorio Electron carga la app desde el esquema propio `app://<producto>` (origen `app://auditoria` o `app://contabilidad`) en lugar de `file://`, con un manejador de protocolo que sirve solo archivos dentro de `dist-<producto>` y rechaza rutas que intenten salir; CORS por omisión acepta `app://auditoria`, `app://contabilidad`, `http://localhost:5173` y `http://127.0.0.1:5173`, y ya no acepta el origen opaco `null`. En Render ambos servicios tienen `AUDITORIA_ORIGENES=app://auditoria,app://contabilidad` (al cambiar esa variable hay que reiniciar el despliegue). `_url_base_recordar` en `identidad.py` valida que `base_url` sea la URL pública configurada del servicio (o loopback con `http`/`https` en desarrollo, nunca en producción), sin credenciales, ruta, query ni fragmento. En Electron, `setWindowOpenHandler`, `auth:abrir-navegador` y `auth:abrir-passkey` pasan por la lista blanca `electron/urls.cjs` (solo orígenes de los servicios propios o loopback en desarrollo; `https` obligatorio fuera de loopback). El escritorio de Auditoría `0.5.7` agrega la sección **Correo entrante** (U1) con listado de buzones IMAP, alta/edición (contraseña de aplicación u OAuth2, conservar contraseña, aviso de puerto), prueba de conexión, revisión inmediata y eliminación con confirmación; `GET /api/v1/canales/configuracion` devuelve los campos no secretos del buzón (`host`, `puerto`, `seguridad`, `autenticacion`, `carpeta`, `remitentes_permitidos`, `mapeo`, `intervalo_segundos`, `max_mensajes`, `password_configurada`, `oauth2_proveedor`, `oauth_configurado`) sin usuario ni contraseña. Pruebas nuevas: CORS en `pruebas_api.py`, rechazo de `base_url` ajena y de producción en `pruebas_recordar_escritorio.py`, campos públicos del buzón en `pruebas_canales.py` y `escritorio/scripts/pruebas_seguridad.cjs` (agregado a `scripts/verificar.py`, 38 pasos en total). Sin migraciones nuevas. Además se actualizaron las E2E: `escritorio/e2e/preparar.py` activa MFA TOTP en cada cuenta base de prueba y las specs capturan el código de 6 dígitos; la prueba de Auditoría recorre **Correo entrante** (alta, edición conservando contraseña y eliminación) y el paso de tamaño mínimo de ventana usa 1040x680, que respeta el `minHeight` de la ventana. E2E en verde: Auditoría (3), Contabilidad (2) y OTA (2). Desplegado en Render y publicado por OTA como `escritorio-v0.5.7`. Sigue pendiente N4 (firma de código OTA, requiere certificado) y M9 (plan pagado de Render con disco persistente).
- **21 dic 2026, versión 0.25.0:** Bloque 2 y endurecimiento del subsistema de correo. MFA TOTP obligatorio para todo técnico de soporte (y para sus sesiones), TOTP exigido en el login heredado cuando el usuario tiene MFA activo, y sesión de alta restringida en cuentas base: solo con contraseña únicamente se puede configurar MFA o passkey; al activar MFA o registrar una passkey la misma sesión se promueve. Validador anti-SSRF compartido (`engine/red_segura.py`): bloquea IPs privadas, loopback, link-local, metadatos, CGNAT e IPv6 locales, rechaza DNS mixto y sigue solo HTTPS en el puente sin redirecciones; SMTP, IMAP y el puente validan la IP real antes de autenticar o enviar. En correo entrante: `commit` por mensaje antes de marcar `\Seen` (con `app.tenant_id` de sesión para RLS), `RFC822.SIZE` antes de descargar, tope de adjuntos (`AUDITORIA_CORREO_MAX_ADJUNTOS`, 20 por omisión), rechazo de SPF/DKIM/DMARC fallidos en `Authentication-Results`, STARTTLS en 143, IMAP local sin TLS solo en sandbox explícito, `conservar_password` en el `PUT` y endpoint `POST /api/v1/canales/correo/{id}/probar`. En correo saliente: avisos al proveedor retenidos en `por_aprobar` hasta aprobación explícita con `POST /api/v1/flujo/responsables/proveedor/aprobar` (botón **Aprobar** en el escritorio), `/correo/probar` solo a la cuenta de la sesión y limitado a 5/hora, fallos permanentes a `fallido` sin reintentar, `Retry-After` respetado, `Message-ID` determinista persistido (`mensaje_id`) y `proveedor_id` guardado, `Idempotency-Key` en Resend, `headers.Message-ID` en Brevo, `Reply-To` a la cuenta remitente, rechazo de saltos de línea en `remitente_nombre`, respaldo global de entorno solo con `AUDITORIA_CORREO_PERMITIR_GLOBAL=1` y errores de conexión saneados. Migraciones nuevas: `032_flujo_aprobacion_idempotencia.sql` (estado `por_aprobar`, `mensaje_id`, `proveedor_id`), `033_retencion_proveedor_existente.sql` (retiene los avisos al proveedor que ya estaban pendientes) y `003_sesion_segundo_factor.sql` en identidad. Escritorio `0.5.6`: botón **Aprobar** para el proveedor, conteo de por aprobar, avisos correctos al conservar contraseña SMTP y aviso de puerto no habitual según la seguridad. Verificado con `scripts/verificar.py` (37 pasos: 34 pruebas de backend + 3 de escritorio) y pruebas nuevas `pruebas_red_segura.py`, `pruebas_correo.py`, `pruebas_flujo.py` y de identidad/soporte; pendiente U1 (pantalla IMAP en el escritorio). Desplegado en Render y publicado por OTA como `escritorio-v0.5.6`.
- **21 dic 2026, versión 0.24.0:** avisos por correo en paquetes por responsable. El despachador agrupa los avisos pendientes por empresa y responsable y los parte en paquetes de `avisos_por_paquete` avisos (25 por omisión, configurable entre 1 y 100 desde el modal de correo; `AUDITORIA_FLUJO_AVISOS_POR_CORREO` como respaldo de entorno). Cada paquete sale en un solo correo con una tabla en texto plano y HTML (factura, emisor, fecha, total y hallazgos) y el detalle por factura debajo. La migración `031_flujo_avisos_por_paquete.sql` agrega la columna a `flujo_correo_config`; el escritorio `0.5.5` agrega el campo **Avisos por correo (paquete)** y el worker reclama hasta 200 avisos por despacho. Verificado en local con `scripts/verificar.py` (33 pruebas de backend y 3 chequeos de escritorio, todo en verde) y con `pruebas_flujo.py` cubriendo tablas, paquetes de tamaño 1 y envío HTTPS con `htmlContent`. Desplegado con **Manual Deploy → Deploy latest commit** en ambos servicios de Render: `/salud` responde HTTP 200 `ok` en `0.24.0` con el worker vivo. La release `escritorio-v0.5.5` quedó publicada con sus 5 archivos, el canal `canal-ota` actualizado y el endpoint OTA ofrece `0.5.5` desde `0.5.4`.
- **21 dic 2026, versión 0.23.4:** reimportar un XML ya no pisa un `estatus_sat` consultado al SAT (cancelada o no encontrada): la ingesta, el guardado directo y el puente conservan el estatus existente cuando solo llega el `vigente` por omisión (A2). La migración `030_forzar_rls_boveda_bitacora.sql` restaura `FORCE ROW LEVEL SECURITY` en `secretos_boveda` y `bitacora`; `sat.encolar_programadas` ahora lee la e.firma con `rol_app` y `app.tenant_id` fijado por empresa (N1). `/salud` responde HTTP 503 con `estado: degradado` si el hilo del worker no está vivo o no late dentro de `AUDITORIA_WORKER_LATIDO_MARGEN` (60 s por omisión) (M8). Las pruebas de versión leen `VERSION` de `engine/api.py`, se agregó `scripts/verificar.py` para correr la suite completa en local antes de publicar (N5) y se sustituyó el RFC real de la bitácora por el RFC ficticio de pruebas `AAA010101AAA` (M7). Desplegado en Render con `/salud` 200 `ok` en `0.23.4` con el worker vivo; las migraciones `030` se aplicaron al arrancar.
- **20 dic 2026, versión 0.23.3:** correo saliente por API HTTPS (Resend y Brevo) además de SMTP, para que los avisos salgan desde Render plan gratuito, que bloquea los puertos SMTP 25, 465 y 587. La migración `029_flujo_correo_https.sql` agrega `proveedor` a `flujo_correo_config`; la clave API se guarda cifrada con el sobre híbrido, nunca se devuelve por la API ni queda en la bitácora y no se reutiliza al cambiar de proveedor. Resend usa `Authorization: Bearer` y Brevo `api-key`; ambos por HTTPS al puerto 443. El escritorio `0.5.4` agrega el selector de proveedor en el modal de correo y muestra el proveedor activo en la barra de estado. Verificado en local con `pruebas_flujo.py` (transporte HTTPS falso en memoria), regresión de worker/API/M2 y pruebas OTA; `/salud` de ambos servicios responde `0.23.3`.
- **20 dic 2026, versión 0.23.2:** actualización OTA del escritorio (`0.5.2`). El backend publica `GET /api/v1/escritorio/actualizacion`, que lee con caché el manifiesto `ota-escritorio.json` de GitHub Releases, valida HTTPS, tamaño y SHA-256 y compara versiones por producto (`auditoria`/`contabilidad`). Los escritorios muestran el botón **Actualización OTA** en el login y la barra lateral, detectan la release al arrancar, al enfocar y cada 60 s, descargan con progreso, verifican el SHA-256 y aplican la actualización silenciosa con relanzamiento (o reemplazan el portable). El workflow `.github/workflows/ota-escritorio.yml` se retiró porque Actions estaba bloqueado por facturación; la release `escritorio-v0.5.2` se publicó manualmente y ahora la publicación se hace desde el equipo con `escritorio/scripts/publicar_ota_escritorio.ps1` y `gh` sobre el repositorio público, sin GitHub Actions ni funciones pagadas. Verificado con `pruebas_ota.py`, la regresión de flujo/worker/API/M2 y seis E2E en Electron real. En producción, el escritorio `0.5.1` no tiene OTA: hay que instalar una vez la `0.5.2`; a partir de ahí las siguientes versiones se ofrecen solas.
- **20 dic 2026, versión 0.23.1:** correcciones de la revisión del panel de flujo. Al guardar el correo, la contraseña SMTP guardada solo se conserva si no cambian servidor, puerto, seguridad ni usuario; si cambia el destino hay que escribirla de nuevo, así no se reenvía a otro servidor. El envío sin cifrado se rechaza fuera de un SMTP local (`127.0.0.1`/`localhost`). El worker despacha los avisos en un hilo aparte para que un SMTP lento no frene la cola de importación; los fallos al preparar el envío también cuentan intentos, aplican espera exponencial y terminan en `fallido`. Los eventos del flujo se publican hasta confirmar la transacción principal, el observador cierra y reconecta si falla, y la migración `028_flujo_avisos_dedupe.sql` crea un índice único parcial para no duplicar avisos vigentes por factura y rol. En el escritorio `0.5.1`, las fichas conservan su identidad al cambiar de nodo para que la transición se anime y la cola drena por lotes sin descartar eventos. Verificado en local con pruebas de flujo, ingesta, worker/API/M2, E2E en Electron real y empaquetado `0.5.1`; `/salud` de ambos servicios responde `0.23.1`.
- **20 dic 2026, versión 0.23.0:** panel **Flujo en vivo** en el escritorio de Auditoría (`0.5.0`), avisos por correo a los siete responsables y despacho SMTP desde el worker. La migración `027_flujo_avisos.sql` crea `flujo_eventos`, `flujo_responsables`, `flujo_avisos` y `flujo_correo_config`; `flujo_avisos` queda con `ENABLE ROW LEVEL SECURITY` sin `FORCE` para que el despachador recorra todas las empresas con la conexión de su dueño, mientras `rol_app` sigue aislado por empresa. Las direcciones `.example.mx` se bloquean en cualquier SMTP real y solo se permiten en un sandbox local (`127.0.0.1`/`localhost`). Verificado en local con `pruebas_flujo.py`, pruebas de regresión de worker/API/ingesta, E2E en Electron real y envío/confirmación por SMTP+IMAP contra el buzón sandbox; instaladores y portables `0.5.0` en `escritorio/release/auditoria/` y `escritorio/release/contabilidad/`. En Render, `/salud` de ambos servicios responde `0.23.0` con el worker en hilo y latido.
- **20 dic 2026, versión 0.22.6 (commit `a58d0e1`):** la migración `026_worker_sin_force_rls.sql` quita `FORCE ROW LEVEL SECURITY` (no `ENABLE`) de las tablas que el worker recorre con la conexión de su dueño (`trabajos`, `canales_config`, `sat_solicitudes`, `sat_programacion`, `secretos_boveda` y `bitacora`). En PostgreSQL gestionado el usuario `auditoria` no es superusuario ni tiene `BYPASSRLS`, pero es dueño de las tablas, así que sin `app.tenant_id` sus consultas devolvían cero filas y los trabajos quedaban pendientes. `rol_app` sigue sujeto a RLS. Verificado en producción: `/salud` `0.22.6` y 3 trabajos visibles para el worker.
- **20 dic 2026, versión 0.22.5 (commit `a22cd66`):** el worker dejó de ser un proceso hijo lanzado antes de `uvicorn` (podía desaparecer mientras la API seguía viva) y pasó a ser un hilo demonio dentro del lifespan de FastAPI, con reinicio si el bucle sale por un error inesperado y latido publicado en `/salud`. Se agregó `pruebas_worker_hilo.py`, que arranca `uvicorn` como en Render. `/salud` de Auditoría y Contabilidad respondió `0.22.5` con `en_hilo: true` y `vivo: true`.
- **19 dic 2026, versión 0.22.2 (commit `33e6e44`):** la migración
  `025_tenant_publico_rls.sql` quita `FORCE ROW LEVEL SECURITY` de `tenants`
  para que las funciones `SECURITY DEFINER` `tenant_publico` y `tenant_por_rfc`
  lean como dueño de la tabla en PostgreSQL gestionado sin superusuario;
  `rol_app` sigue sujeto a RLS. Corrige que una empresa recién creada se viera
  como «(empresa eliminada)» y que su RFC bloqueara un segundo alta. Verificado
  en producción: ambas bases aplicaron la migración, las dos funciones responden
  con `rol_app` y una empresa de RFC ficticio de pruebas (`AAA010101AAA`) aparece vinculada a su cuenta.
- **19 dic 2026, versión 0.22.1 (commit `05d95dd`):** ajuste de interfaz de
  `/soporte/`: la columna izquierda de cuentas ya no se expande ni se encima al
  panel principal cuando hay correos largos; las tarjetas respetan el ancho de
  su columna, los correos largos se parten y en pantallas angostas todo se
  apila en una sola columna. Los recursos CSS y JS llevan `?v=0.22.1` para
  evitar caché vieja. Verificado en navegador real de 1692 a 390 px de ancho y
  desplegado con **Manual Deploy → Deploy latest commit** en ambos servicios.
- **19 dic 2026, versión 0.22.0 (commit `6506208`):** sesión recordada del
  escritorio protegida solo con passkey. La casilla **Recordar sesión en este
  equipo** guarda cifrado el token del equipo recordado, que no abre sesión por
  sí solo; al reabrir se entra con la passkey de esta PC (ventana `/recordar/`
  del origen del servicio) o pidiendo la passkey al móvil de confianza con QR y
  enlace `/aprobaciones/?escritorio=<código>`. La migración
  `002_recordar_escritorio.sql` se aplicó sola en la base `identidad`; `/salud`
  responde `0.22.0` en los dos servicios, `/recordar/` sirve la ventana de
  passkey, la PWA incluye la aprobación del acceso con service worker
  `aprobaciones-v4` y la API de equipos recordados responde. Verificado en
  local con pruebas de backend, compilación y Electron real (registro de
  passkey de PC, bloqueo al reabrir, QR del móvil, vista de la PWA y desbloqueo
  con passkey de PC) y desplegado con **Manual Deploy → Deploy latest commit**
  en ambos servicios. Escritorios `0.4.0` con instalador y portable en
  `escritorio/release/`.
- **19 dic 2026, versión 0.21.0 (commit `9558f7c`):** la PWA de aprobaciones
  muestra **Seguridad de tu cuenta** y **Dispositivo de confianza** aunque la
  cuenta todavía no tenga una empresa activa: permite activar MFA con QR,
  registrar passkeys y generar el enlace del teléfono desde la propia PWA,
  abre la confirmación para **Vincular con biometría o passkey** y ofrece el
  enlace del otro servicio si ya hay dos instalados. `/salud` responde
  `0.21.0` en los dos servicios; `/aprobaciones/app.js`, `estilos.css` y el
  service worker `aprobaciones-v3` sirven el frontend nuevo. Verificado en
  local con navegador real sobre una cuenta sin empresa y desplegado con
  **Manual Deploy → Deploy latest commit** en ambos servicios.
- **19 dic 2026, versión 0.20.0 (commit `289fd5b`):** QR para escanear al
  activar MFA en `/cuenta/` y en la vista Seguridad de `/aprobaciones/`. El
  backend genera el QR como SVG autocontenido (`segno` en `requirements.txt`),
  sin servicios externos, y conserva la clave manual y el enlace `otpauth://`.
  `/salud` responde `0.20.0` en los dos servicios; `/cuenta/app.js`,
  `/cuenta/estilos.css`, `/aprobaciones/app.js` y el service worker
  `aprobaciones-v2` sirven el frontend nuevo; una cuenta de verificación inició
  sesión y obtuvo `qr_svg` válido desde `/api/v1/cuenta/mfa/iniciar` en
  Auditoría y en Contabilidad. Despliegue manual (**Manual Deploy → Deploy
  latest commit**) en los dos servicios.
- **19 dic 2026, versión 0.19.0 (commit `dd899b3`):** ambos servicios se
  actualizaron con la identidad base compartida (`/cuenta/`), el alta guiada en
  `/soporte/` (cuenta base → acceso y teléfono → servicios con rol Dev →
  empresa y e.firma → operación) y la PWA con vinculación del teléfono
  (`?vincular=`) y login sin RFC. `/salud` responde `0.19.0` en los dos;
  `/cuenta/`, `/soporte/`, `/aprobaciones/`, manifest y service worker
  responden `200`. La migración `024_identidad_base.sql` se aplicó en ambos
  servicios y la base `identidad` se creó sola en la misma instancia: una
  cuenta registrada en Auditoría inició sesión en Contabilidad y consultó su
  perfil (identidad compartida verificada). El despliegue fue manual
  (**Manual Deploy → Deploy latest commit**) en los dos servicios.
- **19 dic 2026, versión 0.18.0 (commit `5b2b172`):** ambos servicios se
  actualizaron con el panel de Soporte técnico (`/soporte/`), la CLI de agentes
  con aprobación humana y la PWA de aprobaciones (`/aprobaciones/`). Los logs de
  los dos servicios muestran `aplicada 023_soporte_agente.sql` y las páginas
  estáticas responden `200` (manifest con `application/manifest+json`).
  El push a GitHub no disparó el despliegue automático: hubo que entrar a cada
  servicio y usar **Manual Deploy → Deploy latest commit**.
- **Pendiente en producción:** crear la cuenta de técnico de soporte en la
  consola Shell de cualquiera de los dos servicios (la identidad es compartida:
  `api_cli.py tecnico --rol soporte|dev|admin`; ver `docs/soporte-cli-pwa.md`).
  Todavía no hay empresas ni usuarios de empresa en producción; solo existen las
  cuentas base de verificación `verificacion.identidad.20261219@example.invalid`
  y `verificacion.qr.20261219@example.invalid`, sin empresa ni servicios,
  creadas al comprobar la identidad compartida y el QR de MFA.

- `auditoria-cfdi` es **Blueprint managed** (commit `f98bd27`): la sincronización
  del blueprint actualizó el servicio y aplicó la migración `022_puente.sql`.
- `contabilidad-cfdi` se creó como **servicio web Docker independiente** (mismo
  repo, `./Containerfile`, `AUDITORIA_SERVICIO=contabilidad`, plan free) y se
  verificó en logs: 22 migraciones aplicadas y «Worker de Contabilidad CFDI
  escuchando trabajos...».
- **Límite del plan gratuito de Render:** el workspace solo permite **una base
  PostgreSQL free activa**; el blueprint no puede crear `contabilidad-db` como
  instancia aparte («cannot have more than one active free tier database»). Por
  eso la base `contabilidad` se creó como **base lógica separada dentro de la
  misma instancia gestionada** (el usuario `auditoria` tiene `CREATEDB`), con
  sus propias tablas, RLS y usuarios. Es independiente a nivel de datos y
  servicio, pero comparte servidor de base. Para separar también el servidor:
  sube `auditoria-db` a plan pagado o usa otro proveedor y agrega la base y el
  servicio de Contabilidad como en el bloque comentado de `render.yaml`.
- **Aviso de vencimiento:** Render muestra que la base free expira el
  17 de enero de 2027 si no se pasa a plan pagado; hay que decidir antes.
- El repositorio es `https://github.com/angelaramiz/auditoria-cfdi` (público:
  tras cada push hay que desplegar a mano si no se sincroniza el blueprint).

1. En Render: **New → Blueprint** y elige el repositorio conectado por GitHub o
   usa **Public Git Repository** con la URL pública (el repo público no tiene
   auto-deploy: tras cada push hay que pulsar **Manual Deploy → Deploy latest
   commit**).
2. Captura `AUDITORIA_BOVEDA_LLAVE`, `AUDITORIA_ORIGENES`,
   `AUDITORIA_WEBAUTHN_RP_ID` y `AUDITORIA_WEBAUTHN_ORIGENES` (marcados
   `sync: false`). Ajusta planes al catálogo vigente.
3. Cuando el servicio esté verde:
   `python scripts/humo.py --url https://<tu-servicio>.onrender.com`.
4. Crea empresa y usuarios con la consola del servicio
   (`python /app/engine/api_cli.py ...`).

**Límites del plan gratuito:** el servicio se suspende por inactividad y la
siguiente petición puede tardar 50 segundos o más en despertar; no incluye disco
persistente, así que los archivos cargados en `/datos/archivos` se pierden al
redesplegar (la base PostgreSQL sí persiste). Para producción cambia en
`render.yaml` la base a `basic-256mb` (o más), el servicio a `starter` y agrega
el bloque `disk` con punto de montaje `/datos/archivos`, o mueve archivos a S3
compatible y separa el worker.

**Notas de base gestionada:** Render usa PostgreSQL 18 con un usuario sin
superusuario; la migración `021_rol_app_membresia.sql` otorga `rol_app` al
usuario que migra para que `SET ROLE rol_app` funcione y RLS siga aplicando.
La imagen descarga los XSD oficiales del SAT durante la construcción
(`RUN python /app/engine/esquemas.py`), pues no viven en el repositorio. El TLS
del borde lo pone Render; el TLS híbrido post-cuántico depende de que su
balanceador negocie X25519MLKEM768.

### Originales en un bucket privado (Supabase Storage)

El disco de Render es efímero en el plan gratuito. Con `AUDITORIA_ALMACEN=s3`
los originales se guardan en un bucket **privado** por protocolo S3. Sin estas
variables todo sigue en el disco.

| Variable | Valor |
|---|---|
| `AUDITORIA_ALMACEN` | `s3` |
| `AUDITORIA_S3_ENDPOINT` | `https://<ref>.storage.supabase.co/storage/v1/s3` |
| `AUDITORIA_S3_REGION` | Región del proyecto |
| `AUDITORIA_S3_BUCKET` | Nombre del bucket, creado como privado |
| `AUDITORIA_S3_ACCESS_KEY_ID` | Secreto (`sync: false`) |
| `AUDITORIA_S3_SECRET_ACCESS_KEY` | Secreto (`sync: false`) |
| `AUDITORIA_S3_MAX_MB` | Opcional; 50 por omisión (tope del plan gratuito) |

- Van en los dos servicios. Cada archivo queda en `<empresa>/<trabajo>/<nombre>`.
  Auditoría y Contabilidad pueden compartir bucket: los identificadores no se
  repiten.
- Las llaves S3 de Supabase abren **todos** los buckets del proyecto y no pasan
  por RLS. Solo viven en el servidor, como variables secretas: nunca en la app
  de escritorio, en los registros ni en las respuestas. Lo vigila
  `engine/pruebas_almacen_s3.py` (`probar_llaves_fuera` y `probar_procesos`).
- Pendiente futuro: direcciones firmadas de corta duración. Hoy no se generan,
  ni públicas ni firmadas, porque ninguna pantalla descarga originales.
- Si falta una variable, el servicio no arranca y dice cuál.
- **No se guarda ningún original hasta confirmar que el bucket es privado.** Cada
  proceso (API y worker) lo comprueba al arrancar y cada 10 minutos: guarda y lee
  un archivo de prueba y confirma que sin llaves no se puede leer. Si falla,
  deja de guardar y reintenta cada 20 segundos. A mano:
  `python engine/almacen_s3.py comprobar`.
- Mientras tanto la API responde `503` a los archivos nuevos y la cola espera;
  `/salud` lo explica en `worker.ultimo_error`. Una importación interrumpida por
  una caída del bucket vuelve sola a la cola un minuto después.
- Cada archivo se lee de vuelta y se compara su huella antes de darlo por
  guardado, y otra vez cada que se lee.
- Los originales que sigan en el disco se suben solos al arrancar, antes de
  atender la cola y sin borrar ni reemplazar nada: si la clave ya existe, el
  servicio rechaza la escritura (`If-None-Match: *`). `python engine/subir_originales.py` dice qué falta y `--aplicar` lo sube.
- Antes de activar: Supabase no documenta `If-None-Match` en su compatibilidad S3
  y las versiones viejas de Storage lo ignoran. Se probó con la 1.112.57. En el
  proyecto real hay que confirmar que escribir dos veces la misma clave con ese
  encabezado responde `412` la segunda vez.
- El respaldo de los originales va junto con el de la base: ver
  [Bases publicadas](#bases-publicadas-respaldo-por-conexión-directa).
  `scripts/respaldo.py` (Docker Compose) solo copia la carpeta del disco.
- Para regresar al disco se quita `AUDITORIA_ALMACEN`. Lo guardado en el bucket
  mientras tanto se mostrará como ausente hasta volver a activarlo.

## 3. VPS

```bash
# Ubuntu 24.04, Docker Engine + compose plugin, DNS apuntando al VPS
git clone <tu-repo> /opt/auditoria-cfdi && cd /opt/auditoria-cfdi
cp .env.example .env       # secretos + AUDITORIA_DOMINIO=auditoria.tudominio.mx
# En proxy/Caddyfile cambia "tls internal" por "tls correo@tudominio.mx" (Let's Encrypt)
docker compose --profile tls up -d --build
python scripts/humo.py --url https://auditoria.tudominio.mx
```

- Cortafuegos: solo 22 (idealmente por llave), 80 y 443.
- Caddy renueva certificados y aplica HSTS y cabeceras de seguridad.
- Actualización: `git pull && docker compose --profile tls up -d --build`; las
  migraciones pendientes se aplican al arrancar.
- Registro y monitoreo: `docker compose logs -f api worker` y el healthcheck de
  `/salud`.
- TLS híbrido: con OpenSSL 3.5 o superior puedes comprobar
  `openssl s_client -connect auditoria.tudominio.mx:443 -groups X25519MLKEM768`.
  Si el stack del proxy no lo ofrece, la sesión usa TLS 1.3 clásico; los
  secretos en reposo siguen protegidos por la bóveda híbrida.

## Respaldos y restauración probada

```powershell
# Respaldo (base + archivos) cifrado con la bóveda híbrida post-cuántica
.\.venv\Scripts\python.exe scripts\respaldo.py

# Prueba de restauración en una base temporal; no toca la base real
.\.venv\Scripts\python.exe scripts\restaurar.py --entrada respaldos\auditoria-AAAAMMDD-HHMMSS.pqc

# Solo verificar que el sobre se descifra y lista su contenido
.\.venv\Scripts\python.exe scripts\restaurar.py --entrada respaldos\auditoria-AAAAMMDD-HHMMSS.pqc --solo-verificar
```

- `scripts/respaldo.py` ejecuta `pg_dump -Fc` dentro del contenedor `db`, añade
  el tar de `/datos/archivos`, arma un ZIP con manifiesto y lo cifra con la
  bóveda híbrida (X25519 + ML-KEM-768 + AES-256-GCM).
- `scripts/restaurar.py` descifra, restaura en una base temporal, imprime
  conteos de facturas, usuarios, auditorías y hallazgos, y borra la base
  temporal. Con `--archivos-destino` extrae también los archivos.
- `deploy/respaldo.sh` y `deploy/restaurar-prueba.sh` son la variante shell
  para cron/systemd (AES-256-CBC con PBKDF2 y frase `RESPALDO_CLAVE` separada).
- Estos programas solo sirven para las bases de Docker Compose. Las bases
  publicadas usan `scripts/respaldo_directo.py` (sección siguiente).
- Frecuencia recomendada: diaria a las 02:00 (cron o Task Scheduler), retención
  30 días, copia fuera del servidor y prueba de restauración mensual.

### Bases publicadas: respaldo por conexión directa

`scripts/respaldo_directo.py` respalda y restaura cualquiera de las tres bases
(`auditoria`, `contabilidad`, `identidad`), una por archivo. Requiere el cliente
de PostgreSQL de la versión del servidor o mayor; con Docker o Podman basta
agregar `--imagen postgres:17`.

Las conexiones y la llave se ponen **solo en el entorno** de la terminal:

| Variable | Para qué |
|---|---|
| `RESPALDO_DSN` | Base que se respalda. Conexión directa o pooler por sesión (puerto 5432); el 6543 se rechaza |
| `RESTAURACION_DSN` | Base **nueva y vacía** donde se restaura |
| `AUDITORIA_BOVEDA_LLAVE` | La misma llave del servidor. Guárdala aparte del respaldo: sin ella no se abre, y los secretos guardados en la base tampoco |

```bash
python scripts/respaldo_directo.py crear --salida respaldos/auditoria-AAAAMMDD.pqc --imagen postgres:17
python scripts/respaldo_directo.py revisar --entrada respaldos/auditoria-AAAAMMDD.pqc
python scripts/respaldo_directo.py restaurar --entrada respaldos/auditoria-AAAAMMDD.pqc --imagen postgres:17 --crear-roles
```

1. **Crear** solo lee. El volcado y las huellas salen de la misma foto de la
   base. Muestra tablas, filas, última migración y cuántos archivos originales
   cita la base. Los incluye con `--bucket` (o solo, si `AUDITORIA_ALMACEN=s3`)
   o con `--archivos CARPETA`, y anota en el manifiesto la huella SHA-256 de cada
   uno. Si el bucket no responde, no hay respaldo. Si un original falta o
   cambió, o si no le dijiste de dónde copiarlos, guarda lo que sí pudo copiar,
   dice `INCOMPLETO` con la lista y termina en `1`. Para respaldar solo la base
   a propósito usa `--sin-originales`.
2. **Revisar** comprueba que abre, que está completo y que cada original tiene
   la huella de su manifiesto, sin conectarse. Un respaldo `INCOMPLETO` termina
   en `1`.
3. **Restaurar** se niega si la base de destino tiene algo: nunca borra ni
   reemplaza. Carga todo o nada, repone permisos, quita los que el destino haya
   agregado por su cuenta y compara con el origen tablas, filas, numeración,
   reglas, aislamiento entre empresas, funciones y permisos.
   Los originales van a una carpeta vacía (`--archivos-destino`) o a otro bucket
   privado (`--bucket-destino`), y se vuelven a leer para comparar su huella. En
   el bucket nunca se reemplaza un objeto.

#### Base y originales en un bucket

Las variables `AUDITORIA_S3_*` (las de la sección de Render) se ponen también
solo en el entorno de la terminal. Al respaldar apuntan al bucket de origen; al
restaurar, al de **destino**:

```bash
# AUDITORIA_S3_BUCKET = bucket en uso (solo se lee)
python scripts/respaldo_directo.py crear --salida respaldos/auditoria-AAAAMMDD.pqc --bucket --imagen postgres:17
# AUDITORIA_S3_BUCKET = bucket nuevo, vacío y privado
python scripts/respaldo_directo.py restaurar --entrada respaldos/auditoria-AAAAMMDD.pqc --bucket-destino --imagen postgres:17 --crear-roles
```

Primero se suben los originales y después se carga la base: si el bucket es
público, no responde o ya tiene otro contenido en una clave, termina en `2` con
la base todavía vacía y se puede repetir.

Si los originales fallan **después** de cargar la base (por ejemplo, no se
pudieron escribir o no coinciden al releerlos), dice `ESTADO PARCIAL`, qué quedó
y qué no (base sí, originales no), los pasos para terminar, y sale en `1`.

Códigos de salida:

| Código | `crear` y `revisar` | `restaurar` |
|---|---|---|
| `0` | Completo | Igual al origen |
| `1` | El archivo existe, pero está `INCOMPLETO` | Cargó, pero **no es igual o quedó parcial: no la uses** |
| `2` | No se hizo | No se hizo; la base sigue vacía |

Una tarea programada debe avisar con cualquier código distinto de `0`. El
respaldo solo cuenta como bueno cuando una restauración terminó en `0`.

Para volver a operar tras una pérdida: crea la base vacía, restaura, confirma
el código `0`, pon la conexión nueva en el servicio con la misma
`AUDITORIA_BOVEDA_LLAVE` y revisa `/salud`. Haz lo mismo con las tres bases, con
respaldos de la misma hora: cada archivo es una foto independiente.

Límites: el respaldo se arma en memoria, con un máximo de 2 GB entre la base y
los originales; si se pasa, no se crea. Del bucket copia los archivos que cita la
base, no los demás. Un original que ya faltaba o había cambiado en el origen
deja el respaldo `INCOMPLETO`: se guarda, pero termina en `1`. Solo cubre el esquema `public`. Pruebas: `engine/pruebas_respaldo_directo.py`.

## Qué se verificó en esta máquina

| Prueba | Resultado |
|---|---|
| `docker compose build` de la imagen única | Pasa |
| `docker compose up -d` con `db`, `api` y `worker` | Los tres servicios arriba; API healthy |
| `scripts/humo.py` contra la API en contenedor | `/salud`, `/docs` y 401 sin sesión correctos |
| Carga real por HTTP al contenedor + worker en contenedor | XML procesado, factura visible con 6 puertas y 2 hallazgos |
| `scripts/respaldo.py` y `scripts/restaurar.py` | Sobre híbrido descifrado y restaurado en base temporal (1 factura, 1 usuario, 1 auditoría, 2 hallazgos) |
| Render real | Desplegado en https://auditoria-cfdi.onrender.com (blueprint, plan gratuito, commit `d56d2da`): deploy en verde, worker iniciado dentro del contenedor y `scripts/humo.py` con `/salud` 200 (`0.16.0`), `/docs` 200 y `/api/v1/facturas` 401. La migración `021_rol_app_membresia.sql` se probó antes en PostgreSQL 17 con un usuario no superusuario `CREATEROLE` |
| VPS real | Pendiente: la guía está lista, falta un servidor para desplegarlo |
