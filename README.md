# Auditoría de CFDI

Motor de auditoría de facturas mexicanas (CFDI 4.0) con agentes de IA. Descarga del SAT y del PAC, recalcula impuestos, concilia contra cotización, orden de compra y pago, valida complementos, remedia errores con su causante y entrega al fiscalista con evidencia.

**Regla del proyecto:** los importes se calculan con aritmética exacta en código. La IA interpreta, clasifica y explica. Nunca calcula.

## Dos servicios independientes

El producto se opera como **dos servicios separados y compatibles**: **Auditoría CFDI** (para la empresa: facturas, excepciones, IVA, banco, SAT, fuente de verdad) y **Contabilidad CFDI** (para el fiscalista: catálogo, clasificación, resultados, pólizas, alertas y SAT). Cada uno tiene su propia base PostgreSQL, API, worker y escritorio; ambos usan la e.firma de su bóveda para la descarga masiva y tienen su propia lógica de conciliación y alertas. Se conectan de forma opcional con un **puente** de tokens por empresa: Auditoría comparte facturas verificadas y Contabilidad devuelve la base contable del mes para el cruce de verdad. Todo está en [docs/dos-servicios.md](docs/dos-servicios.md).

```mermaid
flowchart LR
  EA[Empresa] --> A[Auditoría CFDI<br/>API + worker + base]
  F[Fiscalista] --> C[Contabilidad CFDI<br/>API + worker + base]
  A -. facturas verificadas .-> C
  C -. base contable del mes .-> A
```

## Estado

Prototipo funcional del núcleo. Corre y pasa sus pruebas, todavía con datos de ejemplo y sin conexión real al SAT.

| Componente | Estado |
|---|---|
| Modelo de dominio | Hecho |
| Motor fiscal (IVA 16/8/0, exento, descuentos, retenciones) | Hecho |
| Validación de complemento de pago (REP) | Hecho |
| Conciliación de tres vías | Hecho |
| Categorización por reglas | Hecho |
| Cadena de 6 puertas | Hecho |
| Herramientas y bucle de agente | Hecho, con planificador de reglas |
| Harness fiscal con evals | Hecho, 15/15 |
| Esquema PostgreSQL con RLS por empresa | Hecho, aislamiento verificado |
| Repositorio de datos | Hecho: facturas, conceptos, complementos e importaciones |
| Parser CFDI real | Hecho: 4.0 con XSD oficial, 3.3 en lectura |
| Entrada de PDF, Excel y CSV | Hecho: cabecera sin timbre, el XML manda |
| API de identidad (Fase 1) | Hecho: cuenta base sin empresa compartida por los dos servicios (registro, login, MFA TOTP, passkeys y teléfono de confianza), roles de técnico (soporte, dev, admin), onboarding guiado cuenta → acceso y teléfono → servicio (Dev) → empresa y e.firma → operación, más sesiones, roles, bloqueo, recuperación y autorizaciones temporales con cuatro ojos por empresa |
| API de facturas y excepciones (M2) | Hecho: carga por API, cola de trabajos, worker, bandeja, detalle trazable y gestión de excepciones |
| App de escritorio (M2 y módulos) | Hecho: Electron + React + TypeScript; conexiones guardadas, login, bandeja, detalle, excepciones, carga y pantallas de SAT/PAC (descargas, programación mensual y estatus), libro de IVA, conciliación bancaria (mapeo de columnas, conciliación manual y reparto 1:N), contabilidad con cola de dudas, alertas, catálogo, reglas, parámetros y exportación CSV, y fuente de verdad (expedientes del mes, hechos con evidencia y descarte o reapertura de falsos positivos); tema inspirado en Odoo con paleta corporativa (ciruela profunda, petróleo y champagne) y pruebas E2E en Electron con Playwright |
| Flujo en vivo, responsables y avisos por correo | Hecho en backend (`0.25.0`), worker y escritorio (`0.5.6`): cada factura registra sus nueve etapas reales, el mapa SVG avanza con consultas cada segundo, siete áreas responsables reciben avisos agrupados y firmados por Auditoría (los del proveedor quedan retenidos hasta aprobación de administrador o fiscalista), el despachador arma paquetes de hasta 25 avisos por responsable (configurable entre 1 y 100) y envía un solo correo por paquete con una tabla en texto y HTML, sale por SMTP o por la API HTTPS de Resend o Brevo (necesaria en Render plan gratuito, que bloquea SMTP), separa fallos permanentes de transitorios, respeta `Retry-After`, reintenta con espera exponencial e idempotencia por `Message-ID`, valida que los destinos sean públicos (anti-SSRF) y la configuración se captura cifrada desde el panel. Las direcciones `.example.mx` se bloquean en cualquier envío real y solo se permiten en un sandbox local SMTP (`127.0.0.1`/`localhost`). Detalle en [docs/flujo-en-vivo.md](docs/flujo-en-vivo.md) |
| Actualización OTA del escritorio | Hecho: botón **Actualización OTA** en el login y en la barra lateral; el escritorio consulta `/api/v1/escritorio/actualizacion`, detecta la release publicada en GitHub Releases, descarga el instalador o portable, verifica tamaño y SHA-256 y se actualiza y relanza. La publicación se hace desde el equipo con `escritorio/scripts/publicar_ota_escritorio.ps1` y `gh` sobre el repositorio público, sin GitHub Actions ni funciones pagadas. Detalle en [docs/ota-escritorio.md](docs/ota-escritorio.md) |
| Imagen única API + worker (M3) | Hecho: `Containerfile`, `arranque.py`, migraciones con candado y Compose con TLS interno opcional |
| Respaldos cifrados y restauración (M3) | Hecho y probado en local: `scripts/respaldo.py` y `scripts/restaurar.py` con sobre híbrido post-cuántico; `scripts/respaldo_directo.py` para bases fuera de Docker |
| Render / VPS | Dos servicios desplegados en Render (plan gratuito): Auditoría en https://auditoria-cfdi.onrender.com (blueprint) y Contabilidad en https://contabilidad-cfdi.onrender.com (servicio Docker independiente con la misma imagen); ambos `/salud` en `0.25.0` con su worker en hilo dentro de la API y latido visible, identidad base compartida y Mi cuenta en `/cuenta/` (alta de MFA con código QR para escanear), panel de soporte guiado en `/soporte/` (cuenta → acceso y teléfono → servicios con rol Dev → empresa y e.firma → operación; todo técnico nace y entra con MFA obligatorio), PWA de aprobaciones en `/aprobaciones/` (MFA con QR, registro de passkeys, vinculación del teléfono desde la propia PWA y aprobación del acceso al escritorio), flujo en vivo con avisos por SMTP o API HTTPS en Auditoría, actualización OTA del escritorio `0.5.6` y sesión recordada protegida solo con passkey de esta PC (`/recordar/`) o del móvil de confianza (QR). Las bases `auditoria_hutk`, `contabilidad` e `identidad` son bases lógicas separadas dentro de la única instancia PostgreSQL free del workspace; el aviso de Render dice que la base free vence el 17 de enero de 2027. VPS pendiente |
| Canales API, webhook, correo y mapeo (M4) | Hecho en código: claves por empresa, firma HMAC, deduplicación, cuarentena, configuración cifrada, plantillas de mapeo Excel/CSV y worker IMAP con contraseña de aplicación u OAuth2 (Gmail/Microsoft 365). Faltan pruebas contra buzones reales, carpetas/Drive y webhooks de salida |
| Bóveda y bitácora firmada (M5) | Hecho primera rebanada: FIEL/CIEC/PAC cifradas con sobre híbrido y autorización de cuatro ojos; bitácora encadenada y firmada Ed25519+ML-DSA-65; faltan KMS externo y TLS híbrido verificado |
| Módulo SAT (M6) | Hecho en API y worker: descarga masiva directa del SAT con la e.firma de la bóveda (autenticación WS-Security, solicitud de emitidas y recibidas por mes, verificación, descarga de paquetes ZIP y consulta pública de estatus; modo `AUDITORIA_PAC_MODO=sat`) más PAC simulado para pruebas. Solicitudes en cola con reintentos y espera exponencial, ingesta por el contrato único (incluye complementos de pago y deduplicación por SHA y por UUID del CFDI), cancelación, reintento manual, descarga automática mensual por empresa, recuperación de trabajos atorados y pantalla SAT en escritorio. Falta validar el adaptador directo con un RFC y una e.firma reales |
| Libro de IVA (M7) | Hecho: causado y acreditable por tasa, PUE/PPD con pagos REP al centavo, pendiente por acreditar, tratamiento no acreditable con motivo, excluidas por moneda, cuadre con evidencia y respaldo bancario del pago PPD |
| Conciliación bancaria (M7) | Hecho en API y escritorio: cuentas por empresa, lectura de estados de cuenta en Excel, CSV y PDF con capa de texto (tabla de columnas reconocible y cuadre de saldos), mapeo por cuenta, cruce exacto contra facturas PUE y REP, conciliación manual y por sugerencia con diferencia visible, reporte del mes y sugerencias, y reparto 1:N de un movimiento entre varios documentos con suma exacta al centavo (sugerido o manual); no hace OCR de PDF escaneados ni reparte movimientos con diferencia |
| Contabilidad y resultados (M8) | Hecho en API y escritorio: catálogo de cuentas y reglas por empresa con prioridad, cola de dudas de clasificación y contexto de vehículo con reglas recordadas, estado de resultados con detalle hasta factura y concepto, justificaciones escritas y exportación de pólizas y balanza en CSV/JSON (descarga desde la app); faltan formatos propietarios de ERP |
| Alertas fiscales (M8) | Hecho en API: no deducibles sin justificar, presupuesto excedido, combustible sin contexto de vehículo, facturas fuera de horario, consumo atípico por proveedor, proveedores en lista de vigilancia y RFC genérico; son señales con evidencia para revisar, con parámetros por empresa |
| Fuente de verdad y evidencia | Hecho en API, worker y escritorio: expediente por factura con jerarquía de fuentes (SAT, verificación criptográfica de sellos, XML original, recálculo, REP, banco, orden de compra, libro de IVA y contabilidad), veredictos confirmado/consistente/contradicho/no verificable/descartado, huella del XML, estatus con vigencia de 30 días, descarte de falsos positivos con motivo y vencimiento automático si cambia la evidencia, resumen mensual, verificación automática al importar, refresco al consultar estatus o conciliar banco, y pantalla de escritorio para expedientes, evidencias y descartes. La verificación criptográfica usa las hojas XSLT oficiales del SAT (cadena original CFDI 4.0 y timbre 1.1), certificados raíz de producción y el certificado público de timbrado 30001000000400002495; los sellos de otros PAC quedan no verificables hasta cargar su certificado público. Limitaciones: solo CFDI 4.0, sin revocación OCSP, la descarga SAT real sigue pendiente de validar con RFC y e.firma reales |
| Aprobación y envío de requerimientos | Pendiente |

## Empezar

```bash
cd engine
python main.py      # auditoría de un lote de ejemplo y demo del agente
python pruebas.py   # pruebas de las reglas fiscales
```

Antes de publicar, desde la raíz y con el Python del proyecto:

```powershell
.venv\Scripts\python.exe scripts\verificar.py   # 36 pruebas de backend + typecheck, test:ota, test:seguridad y build del escritorio
```

Sin dependencias externas para el motor. Python 3.10 o superior.

## Escritorio

```bash
cd escritorio
npm install
npm run build             # compila los dos escritorios: dist-auditoria/ y dist-contabilidad/
npm run build:auditoria
npm run build:contabilidad
npm run e2e               # recorre ambos escritorios contra ambos servicios (Playwright + Electron)
npm run empaquetar        # 2 instaladores NSIS y 2 portables en release/auditoria y release/contabilidad
```

Genera cuatro binarios para Windows x64: `release/auditoria/Auditoria-CFDI-Setup-0.5.6.exe` y `Auditoria-CFDI-Portable-0.5.6.exe`, y `release/contabilidad/Contabilidad-CFDI-Setup-0.5.6.exe` y `Contabilidad-CFDI-Portable-0.5.6.exe`. Cada ejecutable empaquetado apunta por omisión a su API de Render (`https://auditoria-cfdi.onrender.com` y `https://contabilidad-cfdi.onrender.com`); en desarrollo usan `http://127.0.0.1:8000` y `http://127.0.0.1:8081`. El login pide **correo de la cuenta base, contraseña y código MFA (si la cuenta lo pide)**, sin RFC ni datos de empresa: la cuenta base se registra y configura en `/cuenta/`, y si tiene varias empresas operativas en ese servicio se muestra una tarjeta por empresa para elegir. La dirección del servidor solo se muestra dentro de **Soporte técnico** en el login. Cada producto tiene su menú (Auditoría: Facturas, Flujo en vivo, Excepciones, Cargar archivo, Fuente de verdad, Libro de IVA, Banco, SAT/PAC y Puente; Contabilidad: Resultados, Cargar archivo, SAT/PAC y Puente). El botón **Actualización OTA** consulta el canal del servidor y aplica la release publicada en GitHub Releases tras verificar su SHA-256; se detalla en [docs/ota-escritorio.md](docs/ota-escritorio.md). Los binarios aún usan el icono de Electron y no están firmados con certificado de código.

Las pruebas E2E necesitan los dos servicios y sus workers levantados (`docker compose up -d api worker api-contabilidad worker-contabilidad`); cada suite crea su propia empresa aislada en su base y la borra al terminar. `escritorio/e2e/ota.spec.ts` usa un servidor OTA simulado y no necesita los backends.

## Facturas reales

El parser lee CFDI 4.0 y lo valida contra los XSD oficiales del SAT.

```bash
# 1. esquemas oficiales, una sola vez (necesita lxml)
python engine/esquemas.py

# 2. revisar un lote: carpeta, XML suelto o ZIP de la descarga masiva
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34

# 3. con auditoría completa y los datos que no vienen en el XML (OC y pagos)
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34 \
    --auditar --datos engine/fixtures_datos.json

# 4. guardar el lote en la base
python engine/cfdi.py engine/fixtures_cfdi --tenant GHA180912Q34 --guardar <uuid-empresa>
```

Salida de ejemplo:

```
ARCHIVO                       FUENTE ESTADO      TIPO  UUID      EMISOR                    TOTAL
01_pue_correcta.xml           XML    ACEPTADO    I     11111111  NUBE DIGITAL SA DE CV  $1,160.00
02_iva_tasa_invalida.xml      XML    ACEPTADO    I     22222222  NUBE DIGITAL SA DE CV  $1,150.00
05_usd_sin_tipo_cambio.xml    XML    BLOQUEADO   I     55555555  CLOUD SERVICES LLC     $1,160.00
11_entidad_externa.xml        XML    RECHAZADO   -     -         (sin emisor legible)           -
```

El detalle de cada decisión, y lo que el parser todavía no cubre, está en [docs/parser-cfdi.md](docs/parser-cfdi.md).

## Excel, PDF y CSV

No siempre hay XML a mano. El mismo comando acepta una hoja de cálculo, un PDF
impreso o un CSV, y dice con claridad qué pudo verificar y qué no.

```bash
python engine/cfdi.py ejemplos --tenant GHA180912Q34 --auditar --datos ejemplos/datos.json
```

| Entra | Se obtiene |
|---|---|
| XML | Todo: timbre, conceptos, impuestos, complementos |
| PDF con XML adjunto | Todo, se audita el XML |
| PDF de texto | Cabecera: UUID, RFC, fecha, subtotal, IVA, total |
| XLSX o CSV | Una factura por fila, con columnas reconocidas por alias |

Tres reglas que no se negocian:

- **El XML manda.** Si el mismo UUID llega en XML y en Excel, se audita el XML y la copia queda marcada como descartada. Si los totales no coinciden, es bloqueo.
- **No se inventan conceptos.** Con un PDF solo se verifica la cabecera: subtotal más impuestos menos retenciones debe dar el total, y el IVA implícito debe ser una tasa legal.
- **Un escaneo se rechaza.** Sin capa de texto no se adivinan dígitos; se pide el XML o un OCR.

El detalle, los alias de columnas y los límites están en [docs/ingesta-documentos.md](docs/ingesta-documentos.md).

## Facturas escaneadas (modelo de visión)

Un PDF sin capa de texto o una foto no se pueden parsear. Con `--ia` se leen
con un modelo de visión del catálogo de OpenCode Go: el PDF completo con
`gpt-6-luna` y la imagen con `hy4-flash`.

```bash
$env:OPENCODE_API_KEY = "..."          # o guarda la llave en la bóveda
python engine/cfdi.py lote/ --ia --tenant GHA180912Q34
```

| Documento | Quién lo lee | Costo por página |
|---|---|---|
| XML | Parser, con timbre | $0 |
| PDF con XML adjunto | Parser, con timbre | $0 |
| PDF con capa de texto | Extractor determinista | $0 |
| PDF escaneado | `gpt-6-luna` | ~$0.0003 |
| Foto o imagen | `hy4-flash` | ~$0.0002 |

- **La IA es la última opción, no la primera.** Sale apagada por omisión: mandar
  una factura a un proveedor externo es decisión de quien la usa.
- **Nunca se manda lo que ya se puede leer.** Si hay XML o texto, el modelo no
  se despierta. Hay una prueba que falla si eso pasa.
- **La aritmética manda sobre el modelo.** Si subtotal e impuestos no dan el
  total, hay bloqueo aunque el modelo se vea seguro.
- **El OCR sirve para encontrar el XML.** El UUID leído permite buscarlo en el
  PAC; cuando llega el XML, la lectura queda descartada como copia.

El detalle está en [docs/lector-ia.md](docs/lector-ia.md).

## Simulador de auditoría

47 facturas de prueba con la respuesta correcta escrita a mano: 10 controles
limpios y 37 casos con defectos o alertas deliberadas (43 originales más 4 de IVA). Sirve para saber si el
auditor detecta lo que debe, si respeta el Setup y si no inventa hallazgos
donde no los hay. Con `--semilla N` se generan tableros reproducibles con otras
facturas, montos, tipos de cambio y cantidad de casos (por ejemplo, semilla 7
trae 51). El panel web permite cambiar entre Base, semilla 7, 19 y 42.

```bash
python engine/simulador.py
python engine/simulador.py --semilla 7
python engine/simulador.py --semilla 7 --json simulacion.json
python engine/simulador.py --expedientes salida/
```

| Se espera | Casos | Qué cubre |
|---|---|---|
| LISTO sin hallazgos | 7 | Controles: servicio, honorarios con retenciones, exento, nota de crédito, factura USD contra OC y pago en pesos |
| LISTO con alerta | 4 | Tolerancias dentro del límite, PUE con pago parcial, PUE sin pago |
| EXCEPCION | 32 | Integridad, vigencia, IVA, tasa, total, OC, pagos, REP, parcialidades, tolerancias, monedas, Setup, categorización |
| Aviso a responsable | 41 | Proveedor, compras y tesorería, fiscalista, administrador del Setup |

- **La verdad está escrita a mano**, no calculada con el mismo código que se prueba.
- **Un hallazgo de más reprueba** igual que uno de menos.
- **La conciliación se mide al centavo**: diferencia, tolerancia y pagos contra REP se comparan con cifras escritas a mano.
- **Cada caso lleva su Setup**: moneda base, fuente de tipos de cambio y tolerancias se fijan antes de auditar.
- **Cada hallazgo genera un aviso** al causante correcto, con lo esperado, lo encontrado y la acción.

El detalle está en [docs/simulador.md](docs/simulador.md).

## Base de datos

PostgreSQL 17 en contenedor, con aislamiento por empresa a nivel de motor, no de aplicación.

```bash
# 1. secreto local (el archivo .env no se versiona)
echo "POSTGRES_PASSWORD=$(openssl rand -hex 20)" > .env   # o cualquier cadena larga

# 2. levantar la base
docker compose up -d db

# 3. dependencias del cliente
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 4. aplicar migraciones
$env:DATABASE_URL="postgresql://auditoria:TU_CLAVE@127.0.0.1:5433/auditoria"
python db/aplicar.py

# 5. verificar el aislamiento
python engine/pruebas_db.py
```

Dos decisiones que hacen que el aislamiento sea real:

- **`FORCE ROW LEVEL SECURITY`**: aplica también al dueño de la tabla.
- **Rol `rol_app` sin privilegios de superusuario**: un superusuario ignora RLS aunque esté forzado. El repositorio cambia a ese rol en cada sesión.

Sin empresa en la sesión, las consultas devuelven cero filas. Falla cerrado, no abierto.

## API

```bash
python engine/servidor.py     # escucha en el puerto 8080
```

| Método | Ruta | Para qué |
|---|---|---|
| GET | `/salud` | Estado del servicio, para el healthcheck |
| GET | `/lote` | Resumen de auditoría de todas las facturas |
| GET | `/excepciones` | Facturas que no pasaron, con el motivo |
| GET | `/herramientas` | Catálogo que puede llamar el agente |
| POST | `/auditar` | `{"uuid": "..."}` audita una factura |
| POST | `/agente` | `{"pregunta": "..."}` pregunta en lenguaje natural |

La API todavía sirve el lote de ejemplo en memoria. Leer de la base es el siguiente paso del servidor; el parser y la ingesta ya escriben ahí.

```bash
curl -s localhost:8080/salud
curl -s -X POST localhost:8080/auditar \
  -H "Content-Type: application/json" \
  -d "{\"uuid\":\"22222222-2222-2222-2222-222222222222\"}"
```

## Contenedor

La imagen es OCI estándar y el `Containerfile` no cambia según el runtime. Probado con Kiri y con Docker.

| Runtime | Instalación | Demonio | Nota |
|---|---|---|---|
| Kiri | MSI por usuario, sin administrador | Propio, en Rust | Lo que usa este equipo |
| Podman | Instalador pide administrador en Windows | Ninguno | Alternativa sin root |
| Docker Desktop | Requiere administrador | `dockerd` + containerd | Licencia de pago para empresas grandes |

### Kiri

```powershell
# una sola vez, desde github.com/libracoder/kiri/releases
msiexec /i Kiri-0.3.2-x86_64.msi /qn /norestart

# al terminar la instalación, apuntar docker a Kiri
kiri setup --use        # equivale a: docker context use kiri

# comprobar que docker ya no va a Docker Desktop
docker info --format "{{.Name}}"   # debe decir kiri
```

```bash
docker build -t auditoria-cfdi:0.1.0 -f Containerfile .
docker run -d --name auditoria-cfdi -p 8080:8080 \
  --read-only --tmpfs /tmp --cap-drop=all \
  --security-opt no-new-privileges \
  auditoria-cfdi:0.1.0
```

Para volver a Docker Desktop: `docker context use desktop-linux`.

En este equipo el contexto `kiri` queda como predeterminado y Docker Desktop está apagado. El servicio se levanta con `docker compose up -d` y no necesita nada más.

### Podman y Docker

```bash
podman build -t auditoria-cfdi:0.1.0 -f Containerfile .
docker compose up -d
```

En Windows, Podman necesita su máquina virtual una sola vez:

```powershell
podman machine init
podman machine start
```

La imagen corre como usuario sin privilegios, con sistema de archivos de solo lectura, sin capacidades y con healthcheck. Pesa cerca de 180 MB porque no lleva ninguna dependencia de terceros.


## Estructura

```
docs/
  plan-auditoria-facturas.md    Plan completo: arquitectura, fases, riesgos, costos
  harness-fiscal.md             Contrato del agente, política de error y evals
  parser-cfdi.md                Decisiones del parser y lo que todavía no cubre
  ingesta-documentos.md         PDF, Excel y CSV: qué se lee y qué se rechaza
  lector-ia.md                  Facturas escaneadas: modelo de visión y sus puertas
  simulador.md                  Facturas de prueba con defectos conocidos y avisos
  conciliacion.md               Fórmulas exactas, Setup y límites de la conciliación
db/
  aplicar.py                    Aplica migraciones pendientes, una sola vez
  migraciones/                  Esquema, RLS, empresas, rol de aplicación, importaciones
engine/
  dominio.py                    Modelo de datos. Decimal, nunca float
  dinero.py                     Aritmética exacta: centavos enteros, half-up, fracciones
  configuracion.py              Setup inmutable: moneda base, tipos de cambio, tolerancias
  motor_fiscal.py               Recálculo de subtotal, IVA, IEPS y total
  complementos.py               Validación de REP y cadena de saldos entre parcialidades
  conciliacion.py               Cruce de tres vías con fórmulas exactas y evidencia numérica
  categorizacion.py             Reglas contables
  gates.py                      Las 6 puertas encadenadas
  parser_cfdi.py                XML del SAT a dominio, con hallazgos
  esquemas.py                   Descarga y validación de los XSD oficiales
  tabular.py                    Lector de .xlsx y CSV sin dependencias
  pdf.py                        Texto y XML incrustado de un PDF
  documentos.py                 Documento a factura, con procedencia y confianza
  muestras.py                   Genera un .xlsx y un .pdf de ejemplo
  cargador.py                   Lotes: carpeta, ZIP, duplicados, sustituciones
  ingesta.py                    Lote parseado a PostgreSQL, con rastro
  cfdi.py                       Consola para revisar un lote
  herramientas.py               Superficie que la IA puede llamar
  harness.py                    Contrato, observación, riesgo y recuperación
  repositorio.py                Acceso a datos con tenant y RLS
  servicio.py                   Servicio de la instancia: auditoria o contabilidad
  puente.py                     Puente entre servicios: claves, paquetes y sincronización
  api_puente.py                 Rutas del puente (administración y datos con token)
  agente.py                     Bucle y planificador
  datos_demo.py                 Seis facturas de ejemplo
  servidor.py                   API HTTP, solo librería estándar
  main.py                       Demo por consola
  pruebas.py                    Pruebas del motor
  pruebas_puente.py             Dos servicios independientes y puente (bases separadas)
  pruebas_conciliacion.py       Pruebas de conciliación exacta, Setup y casos aleatorios
  pruebas_cfdi.py               Pruebas del parser
  pruebas_documentos.py         Pruebas de Excel, CSV y PDF
  simulador.py                  Tablero base de 47 casos y variantes con semilla
  simulador_base.py             Helpers, Caso y Setup de prueba
  simulador_conciliacion.py     Casos de tolerancia, moneda, pagos y Setup
  simulador_semillas.py         Recetas reproducibles para --semilla N
  simulador_expedientes.py      Expedientes por responsable para revisión real
  actores.py                    Avisos por hallazgo y verificación de bandejas
  pruebas_simulador.py          Pruebas del tablero y de sus expedientes
  pruebas_ingesta.py            Pruebas de parser más base de datos
  evals.py                      Evals del harness
  pruebas_db.py                 Pruebas de aislamiento entre empresas
  fixtures_cfdi/                16 XML de casos reales
  fixtures_datos.json           OC y pagos para el lote de prueba
ejemplos/                       Lote mixto: xlsx, pdf, csv y xml
Containerfile                   Imagen OCI, compatible Podman y Docker
compose.yaml                    Motor y base de datos
```

## Documentación

El plan de proyecto, con fases, supuestos, riesgos y el modelo de aprobación y envío, está en [docs/plan-auditoria-facturas.md](docs/plan-auditoria-facturas.md).

Las guías de M6, M7, M8, la fuente de verdad y las pantallas de escritorio están en [docs/modulo-sat.md](docs/modulo-sat.md), [docs/libro-iva.md](docs/libro-iva.md), [docs/conciliacion-bancaria.md](docs/conciliacion-bancaria.md), [docs/contabilidad-resultados.md](docs/contabilidad-resultados.md), [docs/fuente-de-verdad.md](docs/fuente-de-verdad.md) y [docs/escritorio-modulos.md](docs/escritorio-modulos.md). La arquitectura de los dos servicios independientes, su puente y sus escritorios está en [docs/dos-servicios.md](docs/dos-servicios.md). La identidad base y Mi cuenta (`/cuenta/`), el panel de Soporte técnico (`/soporte/`), la CLI de agentes (`cli/agente.py`) y la PWA de aprobaciones (`/aprobaciones/`) están en [docs/soporte-cli-pwa.md](docs/soporte-cli-pwa.md).

## Siguiente paso

La descarga masiva directa del SAT con la e.firma ya está implementada en código (modo `AUDITORIA_PAC_MODO=sat`) y probada contra un SAT falso que valida las firmas XMLDSig; falta validarla con un RFC y una e.firma reales. El PAC simulado sigue disponible para pruebas sin credenciales. La fuente de verdad por factura ya verifica criptográficamente los sellos con las hojas oficiales del SAT, confirma el sello del emisor, el certificado y la cadena de confianza contra las autoridades de producción, cruza el IVA y la contabilidad del mes contra el XML, y tiene pantalla de escritorio para expedientes y descartes. Para los sellos del timbre de PAC distintos al 30001000000400002495 hay que cargar su certificado público; después sigue el piloto M9 con un cliente real y un mes de operación.
