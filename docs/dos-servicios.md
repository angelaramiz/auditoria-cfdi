# Dos servicios independientes: Auditoría y Contabilidad

El producto se separó en **dos servicios que se despliegan, operan y venden por
separado**, con el mismo código y la misma imagen. Cada uno tiene su propia base
de PostgreSQL, su propia API, su propio worker y su propio escritorio. Cuando
una empresa contrata los dos, se conectan por un **puente** opcional con tokens
de enlace por empresa.

| | **Auditoría CFDI** | **Contabilidad CFDI** |
|---|---|---|
| **Para quién** | Empresa: auditoría fiscal y contable de sus CFDI | Fiscalista: clasificación, resultados y alertas |
| **Valor `AUDITORIA_SERVICIO`** | `auditoria` (por omisión) | `contabilidad` |
| **Puerto local** | `8080` | `8081` |
| **Base local** | `auditoria` (puerto `5433`) | `contabilidad` (puerto `5434`) |
| **API que publica** | Identidad, facturas, hallazgos y excepciones, canales, bóveda, SAT, libro de IVA, conciliación bancaria, fuente de verdad y puente | Identidad, facturas, carga, bóveda, SAT, contabilidad (catálogo, reglas, cola de dudas, resultados, exportación y alertas) y puente |
| **Lo que NO publica** | Rutas de Contabilidad | Verdad, IVA, banco, canales, hallazgos ni excepciones |
| **Descarga con e.firma** | Sí: bóveda + SAT + programación mensual | Sí: la misma bóveda y el mismo SAT, en su propia base |
| **Conciliación** | Bancaria contra facturas PUE y REP, orden de compra, REP y cruce de verdad contra IVA y contabilidad | Cuadre de resultados y pólizas contra CFDI, cola de clasificación y conciliación del paquete contable que recibe Auditoría |
| **Alertas** | Hallazgos y excepciones de la cadena de seis puertas | Alertas fiscales con evidencia (no deducibles, presupuesto, combustible, horario, consumo atípico, vigilancia y RFC genérico) |
| **Worker** | Al importar crea el expediente de verdad de cada factura | Al importar prepara la cola de dudas y clasifica por regla; no crea expedientes de verdad |
| **Escritorio** | `Auditoría CFDI` (menú de siete secciones + Puente) | `Contabilidad CFDI` (Resultados, Cargar archivo, SAT/PAC y Puente) |

## Cómo se elige el servicio

La imagen es la misma (`Containerfile`). `arranque.py` corre migraciones y
levanta `uvicorn api:aplicacion`; `api.py` lee `AUDITORIA_SERVICIO` y monta solo
los routers del servicio. El worker lee la misma variable para decidir el
post-procesamiento de lo importado.

`/salud` responde el servicio para que el escritorio y los monitoreos lo
distingan:

```json
{"estado":"ok","version":"0.17.0","servicio":"auditoria","nombre":"Auditoría CFDI"}
{"estado":"ok","version":"0.17.0","servicio":"contabilidad","nombre":"Contabilidad CFDI"}
```

## Operación local con Docker Compose

```bash
docker compose up -d --build
# Auditoría:     http://127.0.0.1:8080/salud
# Contabilidad:  http://127.0.0.1:8081/salud
```

Compose levanta dos pares API + worker y dos bases (`auditoria-db` en 5433 y
`contabilidad-db` en 5434), cada uno con su volumen de archivos. Para detener
solo un producto: `docker compose stop api worker` (Auditoría) o
`docker compose stop api-contabilidad worker-contabilidad` (Contabilidad).

### Crear la primera empresa y usuarios

Cada servicio tiene su propia base, así que se aprovisiona por separado
eligiendo `DATABASE_URL`:

```bash
# Auditoría
DATABASE_URL=postgresql://auditoria:<clave>@127.0.0.1:5433/auditoria \
  python api_cli.py empresa --nombre "Mi Empresa" --rfc GHA180912Q34
DATABASE_URL=postgresql://auditoria:<clave>@127.0.0.1:5433/auditoria \
  python api_cli.py usuario --empresa GHA180912Q34 --email ana@empresa.mx --nombre "Ana" --rol administrador

# Contabilidad
DATABASE_URL=postgresql://auditoria:<clave>@127.0.0.1:5434/contabilidad \
  python api_cli.py empresa --nombre "Mi Empresa" --rfc GHA180912Q34
DATABASE_URL=postgresql://auditoria:<clave>@127.0.0.1:5434/contabilidad \
  python api_cli.py usuario --empresa GHA180912Q34 --email ana@empresa.mx --nombre "Ana" --rol administrador
```

## Lo que cada servicio hace solo

### Auditoría

- Carga XML, ZIP, PDF, Excel o CSV por escritorio, correo o canales; descarga
  emitidas y recibidas del SAT con la e.firma de la bóveda (directo o PAC
  simulado en pruebas) y programa la descarga mensual.
- Audita cada CFDI con la cadena de seis puertas, mantiene el libro de IVA y la
  conciliación bancaria contra facturas PUE y REP.
- Construye la fuente de verdad por factura (sellos, XML, recálculo, SAT, REP,
  banco, orden de compra, IVA y contabilidad) y permite descartar falsos
  positivos con motivo.

### Contabilidad

- Descarga sus propios CFDI con la e.firma de su bóveda o los recibe por carga
  de archivos; los guarda en su base con conceptos y complementos.
- Al terminar cada importación, el worker llama a `preparar_periodo` del mes de
  las facturas: la cola de dudas queda lista y las reglas clasifican lo que
  pueden; lo demás espera respuesta del fiscalista.
- Mantiene catálogo de cuentas, reglas, parámetros de alertas, vigilancia,
  preguntas y clasificaciones manuales; calcula estado de resultados con cuadre
  al centavo, exporta pólizas y balanza, y emite alertas fiscales con evidencia.

## El puente entre servicios

El puente es **opcional**: cada servicio funciona completo sin él. Sirve cuando
la misma empresa tiene los dos y quiere compartir datos sin volver a capturar
ni descargar.

```mermaid
sequenceDiagram
    participant A as Auditoría
    participant C as Contabilidad
    Note over A: Admin genera token de enlace (solo se muestra una vez; en la base queda su hash)
    Note over C: Admin guarda URL de Auditoría + token (cifrado con la bóveda)
    C->>A: GET /api/v1/puente/datos/auditoria?anio=2026&mes=11 (Bearer token)
    A-->>C: Paquete: facturas + conceptos + verificación de verdad
    Note over C: Importa facturas (upsert) conservando ids de conceptos y prepara los periodos
    Note over C: Admin genera su token y Auditoría guarda la conexión hacia Contabilidad
    A->>C: GET /api/v1/puente/datos/contabilidad?anio=2026&mes=11
    C-->>A: Paquete: base contable por factura + resumen de alertas y pendientes
    Note over A: Guarda puente_contabilidad y recalcula la verdad del periodo
```

### Datos que viajan

| Sentido | Paquete | Campos |
|---|---|---|
| Auditoría → Contabilidad | Facturas del mes | UUID, tipo, RFC y nombre emisor/receptor, fecha y hora, moneda, tipo de cambio, método y forma de pago, subtotal, descuento, total, impuestos, estatus SAT, UUID relacionado, hash del XML, conceptos y veredicto de verdad por factura |
| Contabilidad → Auditoría | Base contable por factura | UUID, base con signo en centavos, número de líneas, cuentas usadas, líneas sin clasificar, más resumen del mes (base clasificada y pendiente, si cuadra, preguntas abiertas, alertas por gravedad) |

- **Idempotente:** sincronizar dos veces no duplica facturas ni conceptos. Los
  conceptos existentes se actualizan en su sitio para conservar sus ids, de
  modo que las preguntas y clasificaciones manuales de Contabilidad no se
  rompen.
- **La verdad manda sobre el borrador local:** si Auditoría ya recibió la base
  contable del mes, el hecho `contabilidad` de la fuente de verdad usa esos
  números (evidencia con `origen: puente_contabilidad`). Si la contabilidad
  registra una diferencia, el hecho queda contradicho con causante del sistema
  y la diferencia al centavo; al resincronizar corregida, vuelve a confirmarse.
  Si el mes no se ha sincronizado, Auditoría sigue usando su borrador local
  como antes.

### Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /api/v1/puente/estado` | cualquier sesión de la empresa | Servicio propio, par, claves (sin token) y conexiones (sin token), última sincronización |
| `POST /api/v1/puente/claves` | administrador | Emite un token de enlace; el token solo aparece en esta respuesta |
| `DELETE /api/v1/puente/claves/{clave_id}` | administrador | Revoca una clave (el servicio par recibe un rechazo claro) |
| `PUT /api/v1/puente/conexiones` | administrador | Guarda URL y token cifrado del servicio par; solo se acepta el par (Auditoría ↔ Contabilidad) |
| `DELETE /api/v1/puente/conexiones/{servicio_remoto}` | administrador | Quita la conexión |
| `POST /api/v1/puente/sincronizar` | administrador | Jala el paquete del periodo (`anio`, `mes`) y lo aplica en la base local |
| `GET /api/v1/puente/datos/{servicio}?anio&mes` | token de enlace (otro servicio) | Devuelve el paquete del periodo; solo responde el servicio dueño de los datos y rechaza tokens revocados o del servicio equivocado |

### Seguridad del puente

- Los tokens se generan con 256 bits de azar criptográfico; en el servicio que
  los emite solo se guarda su SHA-256 y en el que los usa se guardan cifrados
  con la bóveda (`AUDITORIA_BOVEDA_LLAVE`).
- Las rutas de administración exigen sesión de administrador; las de datos
  exigen el token de enlace y comprueban que el servicio pedido sea el propio.
- El paquete contiene datos fiscales de la empresa: en producción use HTTPS en
  ambos servicios (Render ya da TLS) y revoque cualquier token que se filtre.
- La migración `022_puente.sql` crea `puente_claves`, `puente_conexiones` y
  `puente_contabilidad` con RLS por empresa y la función `SECURITY DEFINER`
  `puente_resolver_clave` para resolver el token antes de fijar el tenant.

## Escritorio: dos productos, un código

El mismo proyecto de `escritorio/` compila dos aplicaciones con
`VITE_PRODUCTO`:

```bash
cd escritorio
npm run build              # dist-auditoria/ y dist-contabilidad/
npm run build:auditoria
npm run build:contabilidad
npm run e2e                # recorre los dos escritorios contra los dos servicios
npm run empaquetar         # release/auditoria y release/contabilidad
```

| Producto | Instalador | Portable | URL por omisión (empaquetado) | Servidor local en desarrollo |
|---|---|---|---|---|
| Auditoría | `release/auditoria/Auditoria-CFDI-Setup-0.6.1.exe` | `Auditoria-CFDI-Portable-0.6.1.exe` | `https://auditoria-cfdi.onrender.com` | `http://127.0.0.1:8000` |
| Contabilidad | `release/contabilidad/Contabilidad-CFDI-Setup-0.6.1.exe` | `Contabilidad-CFDI-Portable-0.6.1.exe` | `https://contabilidad-cfdi.onrender.com` | `http://127.0.0.1:8081` |

- Cada escritorio tiene su propio `name` de paquete, por lo que guarda su
  configuración y sus tarjetas de empresa en carpetas distintas.
- Ambos entran con la **cuenta base** (correo, contraseña y, si aplica, TOTP) y
  eligen la empresa entre sus accesos operativos. Con **Recordar sesión en este
  equipo** guardan cifrado el token del equipo recordado y al reabrir piden
  solo una passkey de esta PC o del móvil de confianza. El servidor sigue oculto
  en **Soporte técnico**.
- La sección **Puente** de cada escritorio permite generar tokens, conectar con
  el servicio par, sincronizar un mes y ver el último resultado. Solo el
  administrador puede escribir; los demás roles la consultan en solo lectura.
- El botón **Actualización OTA** consulta `/api/v1/escritorio/actualizacion` en
  el servidor de cada producto, descarga su instalador o portable desde GitHub
  Releases y verifica el SHA-256 antes de instalar. Al cambiar la versión en
  `escritorio/package.json`, el script local `escritorio/scripts/publicar_ota_escritorio.ps1`
  (con `gh` y `ota.config.json`) publica la release para ambos productos sin
  GitHub Actions ni funciones pagadas; ver [ota-escritorio.md](ota-escritorio.md).
- En desarrollo, para abrir el escritorio contable con `npm run dev` o con
  Electron directo: `AUDITORIA_PRODUCTO=contabilidad`.

## Pruebas

- `python scripts/verificar.py` (desde la raíz con el Python del proyecto) es la
  verificación local previa a publicar: corre `engine/pruebas.py`, todos los
  `engine/pruebas_*.py` (33 archivos) y en `escritorio/` ejecuta `npm run
  typecheck`, `npm run test:ota`, `npm run test:seguridad` y `npm run build`.
  Guarda los registros en una
  carpeta temporal y devuelve código distinto de cero si algo falla. Con
  `--e2e` agrega Playwright (necesita los backends locales) y con `--solo PATRON`
  filtra las pruebas del backend para una iteración rápida.
- `python pruebas_puente.py` (incluido en la suite): monta
  dos servidores uvicorn reales contra dos bases, verifica superficies
  separadas, e.firma/SAT en ambos, cola automática de Contabilidad, idempotencia,
  claves revocadas, permisos y el ciclo completo del puente en ambos sentidos,
  incluido el caso de un peso de diferencia en la contabilidad.
- `escritorio/e2e/escritorio.spec.ts`, `escritorio/e2e/contabilidad.spec.ts` y
  `escritorio/e2e/ota.spec.ts`: recorren cada escritorio real de punta a punta
  (login, menú propio, carga, procesamiento con el worker, Flujo en vivo con sus
  responsables y modal de correo (SMTP o API HTTPS), verdad o clasificación, Puente y tarjeta de empresa
  en modo solo lectura) y prueban la descarga y verificación OTA con un servidor
  simulado. Los datos de prueba crean cada cuenta base con MFA TOTP activo y
  las pruebas capturan el código de 6 dígitos; la prueba de Auditoría recorre
  además **Correo entrante** (alta, edición conservando la contraseña y
  eliminación de un buzón IMAP).
- Las E2E de escritorio necesitan los cuatro contenedores levantados:
  `docker compose up -d api worker api-contabilidad worker-contabilidad`; la de
  OTA no necesita backends.
- `python pruebas_ota.py` valida el canal OTA, el manifiesto y la API sin base
  de datos.

## Estado del despliegue en Render (actualizado el 22 de diciembre de 2026)

| Servicio | URL | Versión / servicio en `/salud` | Base |
|---|---|---|---|
| Auditoría | https://auditoria-cfdi.onrender.com | `0.38.0` · `auditoria` | base lógica `auditoria` + `identidad` en el proyecto Supabase `auditoria-cfdi` (`us-west-2`, session pooler IPv4) |
| Contabilidad | https://contabilidad-cfdi.onrender.com | `0.38.0` · `contabilidad` | base lógica `contabilidad` + `identidad` (bases lógicas separadas en el mismo proyecto Supabase; `identidad` es compartida) |

- **21 dic 2026, migración de base a Supabase (escritorio 0.6.2):** las tres
  bases lógicas de producción (`auditoria`, `contabilidad` e `identidad`) viven
  ahora en un solo proyecto de Supabase en `us-west-2` (plan Free), con el
  session pooler IPv4 para los dos servicios de Render. La copia desde
  `auditoria-db` se verificó por conteos de filas y secuencias (Auditoría 1,365;
  Contabilidad 36; Identidad 67); la instancia de Render queda como respaldo
  temporal hasta el 17 de enero de 2027. El escritorio `0.6.2` concentra
  empresa, usuario, servidor, Actualización OTA y Cerrar sesión en una tarjeta
  **Cuenta y sesión** que abre una ventana al pulsarla; publicado por OTA como
  `escritorio-v0.6.2`.
- **21 dic 2026, escritorio 0.6.3 (backend 0.31.0):** la pantalla **Banco**
  de Auditoría muestra la comparación lado a lado del movimiento bancario
  contra la factura PUE o el REP, con veredicto de importe, moneda, dirección,
  fecha, diferencia y origen, y sugerencias explicadas; la app Contabilidad
  agrega la pestaña **Pólizas del mes** con la póliza de resultados visible
  dentro de la app (Debe, Haber, cuenta, contraparte, concepto, origen, regla
  o justificación, filtros y totales). Sin cambios de backend ni migraciones.
  E2E de Auditoría 4/4 y Contabilidad 2/2 en verde; publicado por OTA como
  `escritorio-v0.6.3`.
- **22 dic 2026, backend 0.38.0 (escritorio sigue 0.6.9, sin OTA):** la PWA de
  aprobaciones entra solo con la passkey del dispositivo sin escribir correo ni
  contraseña y mantiene la sesión iniciada. `POST
  /api/v1/cuenta/sesiones/passkey/desafio` sin `email` (o con cuerpo vacío)
  emite un desafío descubrible (`descubrible: true`, sin `allowCredentials`) y
  `POST /api/v1/cuenta/sesiones/passkey` identifica la cuenta por la credencial
  registrada, valida el `userHandle` si viene y consume el desafío una sola vez;
  las passkeys nuevas se registran con `residentKey` y `userVerification`
  `required` (las anteriores siguen entrando con correo y passkey). La
  migración de identidad `004_sesion_persistente_passkey.sql` agrega
  `cuentas_sesiones.persistente` y permite `cuenta_id` nulo en
  `cuentas_desafios`; `POST /api/v1/cuenta/sesiones` y `/sesiones/passkey`
  aceptan `recordar: true` para una sesión que se renueva con cada uso (30 días
  de inactividad por omisión, `AUDITORIA_SESION_PERSISTENTE_DIAS`). La PWA
  muestra primero **Entrar con passkey**, debajo el formulario con **Mantener la
  sesión iniciada en este dispositivo** marcada por omisión, reintenta el canje
  de la sesión de empresa si vence y sube el service worker a
  `aprobaciones-v6`. Pruebas: `pruebas_identidad_base.py`,
  `pruebas_recordar_escritorio.py` y `pruebas_soporte_agente.py`; E2E PWA 1/1,
  Auditoría 7/7 y Contabilidad 2/2; `scripts/verificar.py` 39/40 (solo la falla
  de entorno conocida de `pruebas_correo.py`). Desplegado en Render (`/salud`
  en 0.38.0 con worker vivo en ambos servicios; migración 004 aplicada en la
  base `identidad` de Supabase y desafío descubrible verificado en
  producción). Sin OTA porque el escritorio no cambió.
- **22 dic 2026, backend 0.37.0 (escritorio 0.6.9):** conciliación bancaria
  manual asistida. `GET /api/v1/banco/documentos` devuelve facturas
  PUE/PPD/canceladas (con `elegible` y su motivo) y REP con todos sus detalles,
  contraparte, conceptos, parcialidades y claves del SAT con descripción
  (`engine/catalogos_sat.py`: método PUE/PPD, forma de pago, uso de CFDI,
  exportación, regímenes, tipo de comprobante y objeto de impuesto), con filtros
  `texto`, `tipo`, `direccion`, `moneda` y `disponible`; `GET
  /api/v1/banco/movimientos?texto=` busca en descripción, referencia, banco,
  cuenta, importe y fecha. La migración `038_banco_sat_detalle.sql` agrega a
  `facturas` el nombre del receptor, uso de CFDI, exportación y regímenes, y a
  `conceptos` la clave de unidad y el objeto de impuesto (también se comparten
  por el puente con Contabilidad); las facturas anteriores muestran — en esas
  claves hasta reimportar su XML. El escritorio 0.6.9 agrega la **Mesa de
  conciliación manual** en Banco con buscador del estado de cuenta junto a las
  facturas/REP, plantilla lado a lado con claves del SAT, comprobaciones de
  dirección/moneda/importe/fecha/referencia, **Conciliar movimiento con este
  documento** y **Copiar plantilla** en TSV. E2E Auditoría 7/7, Contabilidad
  2/2 y PWA 1/1; `scripts/verificar.py` 39/40 (solo la falla de entorno conocida
  de `pruebas_correo.py`). Desplegado en Render (`/salud` en 0.37.0 con worker
  vivo) y publicado por OTA como `escritorio-v0.6.9`.
- **22 dic 2026, escritorio 0.6.8 (backend 0.36.0, sin cambios de backend):**
  estado de resultados, detalle por factura y concepto, conciliación bancaria
  detallada y pólizas del mes como hojas de cálculo (`HojaCalculo.tsx`): letras
  de columna, números de fila, encabezado y pie fijos, búsqueda, selección de
  celda con flechas y referencia, **Copiar hoja** en TSV y Ctrl+C. E2E
  Contabilidad 2/2, Auditoría 7/7 y PWA 1/1; `scripts/verificar.py` 39/40 (solo
  la falla de entorno conocida de `pruebas_correo.py`). Publicado por OTA como
  `escritorio-v0.6.8`; Render sigue en 0.36.0.
- **22 dic 2026, backend 0.36.0 (escritorio 0.6.7):** la PWA de aprobaciones
  recibe en tiempo real las solicitudes de acceso al escritorio (login con
  passkey del móvil, autorizar-movil y sesión recordada móvil) por SSE por
  cuenta y servicio (`POST /api/v1/cuenta/eventos/pase`,
  `GET /api/v1/cuenta/eventos/pendientes`, `GET /api/v1/cuenta/eventos?pase=...`;
  `engine/avisos_pwa.py` en memoria del proceso API), muestra la tarjeta **Te
  piden entrar con tu passkey**, aprueba con la passkey del dispositivo de
  confianza y avisa con notificación del sistema si se permiten (service worker
  `aprobaciones-v5`); el enlace `?escritorio=` del QR sigue como respaldo.
  Escritorio 0.6.7 con el texto de espera actualizado. E2E Auditoría 7/7,
  Contabilidad 2/2, PWA 1/1 y OTA 2/2; `scripts/verificar.py` 39/40 (solo la
  falla de entorno conocida de `pruebas_correo.py`). Desplegado en Render
  (`/salud` en 0.36.0 con worker vivo) y publicado por OTA como
  `escritorio-v0.6.7`.
- **22 dic 2026, backend 0.35.0 (escritorio 0.6.6):** la pantalla
  **Correo entrante** agrega la bandeja **Correos recibidos** con cada correo
  que ya revisó el worker IMAP: remitente, asunto, fecha, tamaño, adjuntos y
  resultado (facturas encoladas con su UUID, duplicados, rechazos con motivo o
  cuarentena del mensaje). La tabla `correo_mensajes` (migración
  `037_correo_mensajes.sql`, RLS por empresa) no guarda el cuerpo ni las
  credenciales, y `GET /api/v1/canales/correo/{id}/mensajes` la expone solo a
  administrador y fiscalista. E2E de Auditoría 7/7, Contabilidad 2/2 y OTA
  2/2; `scripts/verificar.py` 39/40 (solo la falla de entorno conocida de
  `pruebas_correo.py` por el buzón activo del sandbox local). Desplegado en
  Render (`/salud` en 0.35.0) y publicado por OTA como `escritorio-v0.6.6`.
- **21 dic 2026, backend 0.34.0 (escritorio 0.6.5):** el motor fiscal valida y recalcula las retenciones de honorarios de persona física a persona moral en G3: ISR 10% (612 y 621) o 1.25% (RESICO 626), IVA retenido 2/3 exactos del IVA trasladado (16% → 10.6667%; frontera 8% → 5.3333%), omisiones de retenciones obligatorias, retenciones por concepto contra cabecera y coherencia en documentos sin conceptos. Determinista, con Decimal/Fraction y tolerancia de $0.01; sin cambios en escritorio. Detalle en `docs/retenciones-honorarios.md`.
- **21 dic 2026, escritorio 0.6.5 (backend 0.33.0):** el login ofrece **Entrar con la passkey de mi móvil** escribiendo solo el correo (nuevo `POST /api/v1/cuenta/escritorio/solicitud-movil`, público y con límite de 10 solicitudes por cuenta y servicio cada 10 minutos; responde igual si el correo no existe para no revelar cuentas). La app reintenta ante cortes de red y no cancela la solicitud móvil si una consulta falla. Login más compacto, sin barra de desplazamiento en la ventana por omisión. E2E Auditoría 6/6, Contabilidad 2/2 y OTA 2/2; publicado por OTA como `escritorio-v0.6.5`.
- **21 dic 2026, escritorio 0.6.4 (backend 0.32.0):** el modal **Actualización OTA** se dibuja sobre toda la ventana (portal al cuerpo de la página), así que en la pantalla de login ya no queda recortado por la tarjeta de inicio de sesión y sus botones se ven completos. En el login, una cuenta sin segundo factor activo ofrece autorizar con la passkey del móvil de confianza (QR y enlace a la PWA de aprobaciones, guardando la sesión recordada) o activar MFA con app autenticadora (QR y código de 6 dígitos) sin quedarse en el mensaje de error. La API 0.32.0 agrega `requiere_configurar_segundo_factor` a la respuesta de login y `POST /api/v1/cuenta/escritorio/autorizar-movil`. E2E OTA 2/2, Auditoría 5/5 y Contabilidad 2/2 en verde; publicado por OTA como `escritorio-v0.6.4`.
- **21 dic 2026, versión 0.31.0 (escritorio 0.6.1):** dos eventos de negocio
  más para webhooks y revocación OCSP opcional. La migración
  `036_webhooks_eventos_negocio.sql` amplía los eventos válidos a
  `factura.auditada`, `factura.estatus_cambio`, `factura.conciliada` y
  `complemento_pago.registrado`; los webhooks nuevos nacen suscritos a los
  cuatro y los existentes conservan su lista. `webhooks.encolar_conciliacion`
  avisa cuando `banco.py` enlaza un movimiento bancario a una factura PUE o a
  un REP (automática, manual o reparto; una entrega por factura implicada, sin
  duplicar el mismo movimiento) y `webhooks.encolar_complemento` avisa al
  guardar un REP en la ingesta (una vez por UUID de REP; reimportar con el
  mismo monto y fecha no repite). La pantalla **Webhooks** del escritorio
  `0.6.1` agrega las dos casillas, muestra los eventos suscritos y en las
  entregas el movimiento/importe o el pago/monto del REP. `engine/ocsp.py`
  implementa la revocación del certificado del emisor por OCSP: consulta el
  respondedor AIA con `red_segura` (IP fijada, sin redirecciones; http público
  solo para OCSP con `permitir_http_publico`), verifica la firma de la
  respuesta (CA emisora o respondedor delegado con EKU OCSPSigning), su
  vigencia y número de serie, y cachea el resultado. Con `AUDITORIA_OCSP=1` la
  fuente de verdad agrega el hecho `revocacion_certificado` (autoridad `ocsp`):
  vigente confirma, revocado contradice con causante emisor y cualquier fallo
  queda `no_verificable`. Pruebas nuevas `engine/pruebas_ocsp.py` (sin red ni
  base) y ampliaciones en `engine/pruebas_webhooks.py` (conciliación automática
  real y REP con worker) y E2E de Auditoría (4 pruebas). Verificado con
  `scripts/verificar.py` (40 pasos). Desplegado en Render y publicado por OTA
  como `escritorio-v0.6.1`.
- **21 dic 2026, versión 0.30.0 (escritorio 0.6.0):** eventos de webhook por
  suscripción. La migración `035_webhooks_eventos.sql` agrega
  `webhooks_salida.eventos text[] NOT NULL DEFAULT ARRAY['factura.auditada']`
  con restricción de lista no vacía y solo eventos válidos
  (`factura.auditada`, `factura.estatus_cambio`); los webhooks existentes
  conservan solo `factura.auditada`. `POST /api/v1/webhooks` acepta `eventos`
  (por omisión ambos para webhooks nuevos), `PATCH` permite editarlos y `GET` los
  devuelve. `webhooks.encolar_estatus` encola `factura.estatus_cambio` cuando
  `POST /api/v1/sat/estatus/{uuid}` cambia `facturas.estatus_sat`, solo a los
  webhooks suscritos, con payload que incluye `estatus_anterior`,
  `estatus_nuevo`, `estado_sat`, `codigo`, `mensaje` y `consulta_id`; no repite
  el aviso si el último estatus notificado ya era el nuevo y sí avisa un cambio
  posterior. El encolado va en un savepoint para no tumbar la consulta de
  estatus. La pantalla **Webhooks** del escritorio `0.6.0` permite elegir los
  eventos al crear o editar (al menos una casilla), muestra los eventos
  suscritos en la tarjeta y en las entregas de estatus muestra
  `anterior → nuevo`. Pruebas nuevas en `engine/pruebas_webhooks.py`
  (validación de eventos, API, evento de estatus con PAC simulado, filtrado por
  suscripción, sin duplicados y segundo cambio) y E2E de Auditoría (4 pruebas).
  Verificado con `scripts/verificar.py` (39 pasos). Desplegado en Render y
  publicado por OTA como `escritorio-v0.6.0`.
- **21 dic 2026, escritorio 0.5.9 (backend 0.29.0):** sección **Webhooks** en el
  escritorio de Auditoría (menú Conexiones, solo administrador y fiscalista):
  lista los webhooks de la empresa con estado, último envío, último código
  HTTP, último error y conteo de entregas; **Nuevo webhook** pide URL y
  descripción y muestra el secreto `whsec_…` una sola vez en un panel
  destacado con botón para copiarlo y **Ya lo guardé**; **Editar** cambia
  descripción, URL y estado (si cambia la URL se muestra el secreto nuevo y se
  avisa que las entregas pendientes se omitieron); **Probar** envía
  `webhook.prueba` y reporta el código HTTP; **Ver entregas** abre una tabla con
  fecha, evento y UUID de la factura, estado, intentos, código y error, con
  **Reintentar** en entregas fallidas u omitidas; **Activar/Desactivar** y
  **Eliminar** con confirmación. E2E de Auditoría en verde (4 pruebas:
  administrador, correo entrante, webhooks y capturista). Backend sin cambios
  (`0.29.0`); publicado por OTA como `escritorio-v0.5.9`.
- **21 dic 2026, versión 0.29.0:** webhooks de salida (M4). La migración
  `034_webhooks_salida.sql` crea `webhooks_salida` (URL, secreto de firma
  cifrado con la bóveda, activo, último envío/código/error) y
  `webhook_entregas` (payload jsonb, estado `pendiente`/`enviando`/`enviado`/
  `fallido`/`omitido`, intentos, próximo intento, código HTTP y error), con RLS
  por empresa y `ENABLE` sin `FORCE` para el despachador. `engine/webhooks.py`
  encola `factura.auditada` dentro de la transacción que guarda la auditoría
  (solo si el resultado cambia; reimportar con el mismo estado no duplica),
  despacha con `red_segura.pedir_http_publica` (HTTPS público, sin
  redirecciones, timeout 10 s, loopback solo con sandbox), firma
  HMAC-SHA256 sobre `<timestamp>.<cuerpo>` en `X-Auditoria-Firma: sha256=…`,
  pasa a `fallido` sin reintentar los 3xx y 4xx salvo 408/425/429, respeta
  `Retry-After` (hasta 24 h) o espera exponencial desde 60 s con tope
  `AUDITORIA_WEBHOOK_MAX_INTENTOS` (8), recupera entregas atascadas en
  `enviando` tras 10 minutos y omite las de webhooks inactivos. API
  `/api/v1/webhooks` (solo Auditoría, administrador o fiscalista): listar,
  crear (secreto `whsec_…` mostrado una sola vez), editar (rota el secreto al
  cambiar la URL), borrar, probar con límite `AUDITORIA_WEBHOOK_PRUEBAS_MAX`
  (10 por hora y webhook), ver entregas y reintentar una fallida u omitida; la
  bitácora registra los eventos sin secreto ni query. El worker despacha en el
  hilo `worker-webhooks`. Pruebas nuevas `engine/pruebas_webhooks.py` (unidad e
  integración con un servidor HTTP local: firma, deduplicación, 500, 429 con
  `Retry-After`, 400 permanente, máximo de intentos, inactivo, prueba y
  reintento manual, entrega atascada y aislamiento entre empresas). Escritorio
  sin cambios (`0.5.8`), backend `0.29.0`. Verificado con
  `scripts/verificar.py` (39 pasos). Desplegado en Render; `/salud` en
  `0.29.0` con worker vivo.
- **21 dic 2026, versión 0.28.0:** verificación criptográfica de sellos para
  CFDI 3.3 además de 4.0. Se agregó la hoja oficial del SAT
  `cadenaoriginal_3_3.xslt` (descargada el 21 dic 2026 de
  `sat.gob.mx/sitio_internet/cfd/3/cadenaoriginal_3_3/cadenaoriginal_3_3.xslt`,
  SHA-256 `2cfd68ff…`), con sus cinco hojas incluidas que faltaban (`ecc11`,
  `consumodecombustibles`, `terceros11`, `Pagos10` y `CartaPorte`), registradas
  en `engine/xslt/procedencia.json`. `sellos.cadena_original_cfdi` elige la hoja
  según `Comprobante@Version` (4.0 o 3.3), `_namespaces_conocidos` y
  `_complementos_desconocidos` usan la hoja de la versión del comprobante, y la
  evidencia cita "Cadena original oficial del CFDI 4.0" o "3.3". Un CFDI 3.3
  ahora confirma certificado, sello del emisor, sello del timbre (TFD 1.1) y
  cadena de confianza; una versión distinta (p. ej. 3.2) o un complemento que
  la hoja de su versión no declara siguen en `no_verificable`, sin acusar.
  `estado_certificados` agrega `xslt_cfdi_33_disponible`. Pruebas nuevas en
  `engine/pruebas_sellos.py` (cadena oficial 3.3 de 300 caracteres con el
  borrador de prueba, CFDI 3.3 firmado con RSA, alteración del total,
  complemento no reconocido y versión 3.2). Sin migraciones ni cambios de
  escritorio (`0.5.8`). Verificado con `scripts/verificar.py` (38 pasos).
  Desplegado en Render y `/salud` en `0.28.0`.
- **21 dic 2026, versión 0.27.0:** el correo entrante interpreta facturas en el
  cuerpo del mensaje cuando no hay adjuntos (o además de ellos). Reconoce XML
  CFDI incrustado en `text/plain` o `text/html` (también escapado como
  `&lt;cfdi:Comprobante&gt;`, conservando el prólogo `<?xml …?>`), y tablas de
  factura en una tabla HTML, en texto CSV/TSV/`;`/`|` o en bloques seguidos de
  `Campo: valor`. Solo acepta filas con forma de factura (UUID válido, o RFC de
  emisor válido con total o subtotal numérico) y columnas reconocidas por alias
  o por la plantilla de mapeo del buzón; descarta prosa, tablas de maquetación
  y filas de totales. Los candidatos se llaman `cuerpo_correo_1.xml`,
  `cuerpo_correo_2.xml`, … y `cuerpo_correo.csv` (encabezados canónicos), pasan
  por las mismas verificaciones de remitente, autenticación, tamaño, extensión
  y `recibir_archivo` que los adjuntos, y el tope
  `AUDITORIA_CORREO_MAX_ADJUNTOS` cuenta adjuntos y cuerpo juntos. El resumen
  de la revisión agrega `cuerpo`; un cuerpo sin facturas legibles sigue en
  cuarentena `correo_sin_adjuntos`. Escritorio `0.5.8` actualiza el texto de la
  sección **Correo entrante** para mencionar el cuerpo. Pruebas nuevas en
  `engine/pruebas_correo.py` (unidad e integración con base y worker, incluida
  tabla con encabezados personalizados usando la plantilla del buzón). Sin
  migraciones. Desplegado en Render y publicado por OTA como
  `escritorio-v0.5.8`.
- **21 dic 2026, versión 0.26.0:** cierre de M4, M6, N8 y U1 de la reauditoría.
  reauditoría. El escritorio Electron se sirve desde el origen propio
  `app://auditoria` o `app://contabilidad` en lugar de `file://`, y CORS deja
  de aceptar `null` (M6): `AUDITORIA_ORIGENES` por omisión incluye los dos
  orígenes `app://` y los de Vite en desarrollo; en Render se captura
  `AUDITORIA_ORIGENES=app://auditoria,app://contabilidad` en ambos servicios.
  Los enlaces de sesión recordada y passkey solo se arman sobre la URL pública
  configurada del servicio (o loopback en desarrollo), nunca sobre un
  `base_url` ajeno (M4). `openExternal`, la ventana de passkey y
  `abrir-navegador` usan una lista blanca de orígenes propios (N8). El
  escritorio de Auditoría agrega la sección **Correo entrante** (U1): listar,
  crear, editar, ver estado, probar conexión, revisar ahora y eliminar buzones
  IMAP; `GET /api/v1/canales/configuracion` expone solo campos no secretos del
  buzón (sin usuario ni contraseña). Escritorio `0.5.7`, backend `0.26.0`.
  Verificado con `scripts/verificar.py` (38 pasos: 34 de backend + typecheck,
  test:ota, test:seguridad y build del escritorio). Desplegado en Render y
  publicado por OTA como `escritorio-v0.5.7`. Sigue pendiente la firma de
  código OTA (N4) y el plan pagado de Render con disco persistente (M9).
- **21 dic 2026, versión 0.25.0:** Bloque 2 y correo endurecido. Técnicos de
  soporte con MFA TOTP obligatorio; login heredado con TOTP cuando el MFA está
  activo; sesión de alta restringida en cuentas base hasta activar MFA o
  passkey; validador anti-SSRF compartido (IPs públicas, HTTPS y sin
  redirecciones en el puente, bloqueo de loopback salvo sandbox explícito).
  IMAP con commit por mensaje antes de `\Seen`, `RFC822.SIZE`, tope de adjuntos,
  SPF/DKIM/DMARC fallidos a cuarentena, STARTTLS y prueba de buzón. Avisos al
  proveedor retenidos en `por_aprobar` hasta aprobación, correo de prueba solo
  a la cuenta propia con límite de frecuencia, fallos permanentes sin reintento,
  `Retry-After`, idempotencia por `Message-ID`/`Idempotency-Key`, `Reply-To` y
  respaldo global solo con `AUDITORIA_CORREO_PERMITIR_GLOBAL=1`. Migraciones
  `032_flujo_aprobacion_idempotencia.sql`, `033_retencion_proveedor_existente.sql` y `003_sesion_segundo_factor.sql`.
  Escritorio `0.5.6` con botón **Aprobar** para el proveedor y avisos de
  contraseña/puerto en el modal de correo. Verificado con
  `scripts/verificar.py` y desplegado en Render; pendiente U1 (pantalla IMAP).
- **21 dic 2026, versión 0.24.0:** avisos por correo en paquetes por responsable.
  El despachador agrupa los pendientes por empresa y responsable y los envía en
  paquetes de `avisos_por_paquete` avisos (25 por omisión, configurable entre 1 y
  100 en el modal de correo). Cada paquete es un solo correo con una tabla en
  texto y HTML y el detalle por factura; la migración
  `031_flujo_avisos_por_paquete.sql` agrega la columna a `flujo_correo_config`.
  El escritorio `0.5.5` agrega el campo de tamaño de paquete. Desplegado en
  Render (`/salud` 200 `ok` en `0.24.0` con worker vivo) y publicado por OTA
  como `escritorio-v0.5.5`.
- **21 dic 2026, versión 0.23.4:** endurecimiento del bloque 1 de la auditoría:
  reimportar un XML preserva el `estatus_sat` consultado (A2); `FORCE ROW LEVEL
  SECURITY` vuelve a `secretos_boveda` y `bitacora` con `sat.encolar_programadas`
  leyendo la e.firma como `rol_app` por empresa (N1); `/salud` devuelve 503
  `degradado` sin latido reciente del worker, con margen configurable por
  `AUDITORIA_WORKER_LATIDO_MARGEN` (M8); pruebas de versión dinámicas y
  `scripts/verificar.py` para correr la suite completa en local (N5); RFC real
  sustituido por uno ficticio en docs (M7). Verificado en local con 33 pruebas
  de backend, `typecheck`, `test:ota` y `build` del escritorio, incluida una
  prueba con dueño no superusuario para `FORCE RLS`; desplegado en Render con
  `/salud` 200 `ok` en ambos servicios y worker vivo.
- **20 dic 2026, versión 0.23.3:** correo saliente por API HTTPS (Resend y
  Brevo) además de SMTP, para salir desde Render plan gratuito sin depender de
  los puertos SMTP bloqueados. La migración `029_flujo_correo_https.sql` agrega
  `proveedor` a `flujo_correo_config`; la clave API se guarda cifrada y nunca
  sale por la API ni la bitácora. En el escritorio `0.5.4`, el modal de correo
  permite elegir SMTP, Resend o Brevo y la barra muestra el proveedor activo.
- **20 dic 2026, versión 0.23.2:** canal OTA público en
  `GET /api/v1/escritorio/actualizacion` (producto, versión y plataforma), que
  lee con caché el manifiesto `ota-escritorio.json` de GitHub Releases y valida
  URLs HTTPS, tamaños y SHA-256. En el escritorio `0.5.3`, botón
  **Actualización OTA** en login y barra lateral, detección automática al abrir,
  enfocar y cada 60 segundos, descarga con progreso, verificación SHA-256 e
  instalación silenciosa con relanzamiento (o reemplazo del portable). La
  release se publica desde el equipo con `escritorio/scripts/publicar_ota_escritorio.ps1`
  y `gh` sobre el repositorio público, sin GitHub Actions ni funciones pagadas
  (el workflow anterior se retiró porque Actions estaba bloqueado por
  facturación). Verificado con `pruebas_ota.py` y seis E2E en Electron (cuatro
  de escritorios y dos de OTA).

- **20 dic 2026, versión 0.23.1:** revisión de seguridad y robustez del flujo:
  la contraseña SMTP no se reutiliza si cambia el destino, no se permite envío
  sin cifrado a un SMTP remoto, el despacho de avisos corre en hilo aparte, los
  fallos de preparación cuentan intentos, los eventos se publican tras el commit
  y la migración `028_flujo_avisos_dedupe.sql` evita avisos vigentes duplicados
  por factura y rol. Escritorio `0.5.1` con animación de fichas corregida.
  `/salud` de ambos servicios responde `0.23.1`.
- **20 dic 2026, versión 0.23.0:** panel
  **Flujo en vivo** en el escritorio de Auditoría (`0.5.0`), avisos por correo a
  los siete responsables y despacho SMTP desde el worker; migración
  `027_flujo_avisos.sql`. El worker en hilo y la migración
  `026_worker_sin_force_rls.sql` de las versiones `0.22.5` y `0.22.6` ya forman
  parte de la misma entrega. `/salud` de ambos servicios responde `0.23.0` con
  el heartbeat del worker vivo.
- **19 dic 2026, versión 0.22.2 (commit `33e6e44`):** migración
  `025_tenant_publico_rls.sql`: `tenants` deja de tener `FORCE ROW LEVEL
  SECURITY` para que `tenant_publico` y `tenant_por_rfc` funcionen con el dueño
  de la tabla en PostgreSQL gestionado sin superusuario; `rol_app` conserva RLS.
  Corrige la empresa recién creada mostrada como eliminada y el falso «ya existe»
  al reintentar el alta. Verificado en producción en ambas bases.
- **19 dic 2026, versión 0.22.1 (commit `05d95dd`):** interfaz de `/soporte/`
  corregida: la columna de cuentas ya no se encima al panel principal con
  correos largos y se apila en una columna en pantallas angostas; CSS y JS con
  `?v=0.22.1`. Verificado de 1692 a 390 px y desplegado en ambos servicios.
- **19 dic 2026, versión 0.22.0 (commit `6506208`):** sesión recordada del
  escritorio con passkey: la PC registra su passkey desde `/recordar/` o el
  móvil de confianza aprueba el acceso con el QR de `/aprobaciones/?escritorio=`.
  El token del equipo recordado se guarda cifrado y no abre sesión por sí solo;
  cerrar sesión, olvidar el equipo o cambiar la contraseña lo revoca. Service
  worker `aprobaciones-v4`; `/salud` en `0.22.0` y frontend nuevo verificados
  en los dos servicios; escritorios `0.4.0` (instalador y portable en
  `escritorio/release/`).
- **19 dic 2026, versión 0.21.0 (commit `9558f7c`):** la PWA de aprobaciones
  permite configurar la cuenta y vincular el teléfono aunque todavía no haya
  una empresa activa: muestra Seguridad (MFA con QR y passkeys) y Dispositivo
  de confianza con generación del enlace y confirmación para vincular con
  biometría o passkey. Service worker `aprobaciones-v3`; verificado en los dos
  servicios con `/salud` en `0.21.0` y el frontend nuevo.
- **19 dic 2026, versión 0.20.0 (commit `289fd5b`):** al activar MFA, Mi
  cuenta y la PWA de aprobaciones muestran un código QR para escanear con la
  app autenticadora (SVG generado por el servidor, sin servicios externos) y
  mantienen la clave manual y el enlace `otpauth://`. Verificado en los dos
  servicios con `/salud` en `0.20.0` y `qr_svg` en el alta de MFA.
- **19 dic 2026, versión 0.19.0 (commit `dd899b3`):** identidad base compartida
  por los dos servicios (`/cuenta/`, cuentas sin empresa, MFA, passkeys y
  teléfono de confianza), alta guiada en `/soporte/` con rol Dev para instalar
  servicios y PWA de aprobaciones con login de cuenta base y vinculación del
  teléfono. Escritorios `0.3.0` con login de cuenta base (instalador y portable
  en `escritorio/release/`). Detalle en `docs/soporte-cli-pwa.md`.
- **19 dic 2026, versión 0.18.0 (commit `5b2b172`):** panel de Soporte técnico
  (`/soporte/`), CLI de agentes y PWA de aprobaciones (`/aprobaciones/`) activos
  en los dos servicios; la migración `023_soporte_agente.sql` se aplicó en ambos.
  El despliegue se lanzó a mano (Manual Deploy → Deploy latest commit) porque el
  push no disparó el auto-deploy. Detalle en `docs/soporte-cli-pwa.md`.

- **Auditoría** está gestionado por el blueprint del repo (commit `f98bd27`).
- **Contabilidad** se creó como servicio web Docker independiente con la misma
  imagen y `AUDITORIA_SERVICIO=contabilidad`; sus logs muestran las 22
  migraciones aplicadas, la API sirviendo y «Worker de Contabilidad CFDI
  escuchando trabajos...». Responde `401` en
  `/api/v1/contabilidad/cuentas` sin sesión.
- **Por qué la base no es otro servidor:** el plan gratuito de Render solo
  permite **una** base PostgreSQL free activa por workspace. La base
  `contabilidad` se creó dentro de la misma instancia gestionada (el usuario
  `auditoria` tiene `CREATEDB`): tablas, RLS, usuarios y respaldos lógicos
  propios, pero mismo servidor de base. Para separar también el servidor hay
  que pasar `auditoria-db` a plan pagado o usar otro proveedor; el bloque para
  hacerlo está comentado en `render.yaml`.
- **Vencimiento:** Render avisa que la base free expira el 17 de enero de 2027
  si no se sube a plan pagado.
- Los escritorios 0.2.0 ya apuntan por omisión a estas dos URLs.
- Los dos servicios aún no tienen empresas creadas en producción; se dan de
  alta con `api_cli.py` desde la consola de cada servicio (ver arriba).

## Límites conocidos

- **La sincronización es manual:** se dispara desde la sección Puente o con
  `POST /api/v1/puente/sincronizar`; todavía no hay una programación automática
  (cron) que sincronice cada noche.
- **Lo que viaja es acotado:** Auditoría no manda los XML completos ni los
  complementos de pago (Contabilidad los obtiene por su propia descarga o
  carga); Contabilidad no manda estados de cuenta bancarios. El paquete de
  Auditoría incluye la verificación de verdad como información.
- **Alertas:** las alertas fiscales se calculan al consultar el periodo y se
  resumen en el paquete contable; no hay todavía envío proactivo por correo o
  notificación.
- **Un solo par por empresa:** cada servicio acepta una conexión activa con su
  par. No hay federación entre varias instancias.
- **Descarga real del SAT:** igual que antes, el adaptador directo con la
  e.firma está implementado y probado contra un SAT simulado; falta validarlo
  con un RFC y una e.firma reales. Ambos servicios exponen su propia bóveda y
  su propio módulo SAT para hacerlo cuando estén las credenciales.


## Cierre y segunda revisión entre servicios (25-dic-2026)

- **Contabilidad → Auditoría**: al cerrar un periodo, Contabilidad pide
  `POST /api/v1/puente/segunda-revision/constancia` (token emitido por
  Auditoría). La constancia es una reserva de corta vida: Auditoría rechaza
  cambios del periodo mientras está vigente. Después del cierre exitoso
  Contabilidad llama `POST /api/v1/puente/segunda-revision/constancia/{id}/usar`
  y `POST /api/v1/puente/cierre/aviso` con estado `cerrado`; al reabrir envía
  `abierto`.
- **Auditoría → Contabilidad**: si Auditoría tiene conexión activa con
  Contabilidad, consulta `GET /api/v1/puente/cierre/estado?anio=&mes=` antes de
  permitir LISTO, deshacer o reproceso. Si no puede consultar con conexión
  configurada, rechaza con `cierre_no_verificable`. Si no hay conexión inversa,
  usa el aviso de cierre recibido de Contabilidad. Sin Contabilidad conectada
  (solo Auditoría) no hay cierre que aplicar.
- El paquete Auditoría → Contabilidad sigue llevando la confirmación vigente
  como espejo de consulta, pero el cierre se valida con la constancia viva, no
  con el espejo.
