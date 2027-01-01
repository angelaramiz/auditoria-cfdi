# API de identidad, MFA y autorizaciones temporales

Primera rebanada de la Fase 1 (M1). Reemplaza poco a poco al `servidor.py` de
demostración para todo lo que no sea salud.

## Arranque local

```powershell
cd engine

# 1. Variables (la cadena real sale de .env y del puerto del compose)
$env:DATABASE_URL = "postgresql://auditoria:<clave>@127.0.0.1:5433/auditoria"

# 2. Aplicar migraciones (crea usuarios, sesiones, autorizaciones y bitácora)
..\.venv\Scripts\python.exe ..\db\aplicar.py

# 3. Dar de alta empresa, usuario administrador y su MFA
..\.venv\Scripts\python.exe api_cli.py empresa --nombre "Constructora Halcón" --rfc GHA180912Q34
..\.venv\Scripts\python.exe api_cli.py usuario --empresa GHA180912Q34 --email ana@halcon.mx --nombre "Ana" --rol administrador
..\.venv\Scripts\python.exe api_cli.py mfa --empresa GHA180912Q34 --email ana@halcon.mx

# 4. Levantar la API
..\.venv\Scripts\python.exe -m uvicorn api:aplicacion --host 127.0.0.1 --port 8000
```

Documentación interactiva en `http://127.0.0.1:8000/docs`.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `GET /salud` | Público | Estado y versión |
| `POST /api/v1/sesiones` | Público | Login con RFC de empresa, correo, contraseña y `codigo` TOTP (obligatorio si el usuario tiene MFA activo); devuelve token opaco |
| `DELETE /api/v1/sesiones/actual` | Sesión | Revoca la sesión actual |
| `GET /api/v1/yo` | Sesión | Perfil, rol, MFA activo y empresa |
| `POST /api/v1/yo/mfa/iniciar` | Sesión | Genera secreto TOTP cifrado en sobre híbrido, enlace `otpauth://` y QR en SVG `qr_svg` (una vez) |
| `POST /api/v1/yo/mfa/activar` | Sesión | Activa MFA con un código de 6 dígitos |
| `POST /api/v1/recuperacion` | Público | Canjea token de consola por contraseña nueva (un uso, 30 min) |
| `POST /api/v1/yo/password` | Sesión | Cambia la contraseña propia y revoca las otras sesiones |
| `GET /api/v1/yo/passkeys` | Sesión | Lista las passkeys del usuario |
| `POST /api/v1/yo/passkeys/registro` | Sesión | Opciones WebAuthn para registrar una passkey (ES256) |
| `POST /api/v1/yo/passkeys/registro/confirmar` | Sesión | Verifica y guarda la passkey |
| `DELETE /api/v1/yo/passkeys/{id}` | Sesión | Borra una passkey propia |
| `POST /api/v1/autorizaciones/{id}/passkey/desafio` | Solicitante o aprobador | Desafío WebAuthn atado a la autorización |
| `POST /api/v1/autorizaciones` | Sesión con MFA | Crea solicitud de acción sensible (vigencia 15 min) |
| `POST /api/v1/autorizaciones/{id}/confirmar` | Solicitante | Confirma con código TOTP o aserción de passkey |
| `POST /api/v1/autorizaciones/{id}/aprobar` | Otro administrador | Segundo factor (TOTP o passkey) para acciones de cuatro ojos |
| `POST /api/v1/autorizaciones/{id}/token` | Solicitante | Emite el token temporal de un solo uso |
| `GET /api/v1/cuenta/escritorio/*` | Público según ruta | Solicitudes de la PWA y de la ventana de passkey: info, desafío, confirmación y resultado |
| `POST /api/v1/cuenta/sesiones` | Público | Login de cuenta base; acepta `recordar: true` para una sesión persistente que se renueva con el uso (`AUDITORIA_SESION_PERSISTENTE_DIAS`, 30 días de inactividad por omisión); la respuesta trae `persistente`, `expira_en` y `requiere_configurar_segundo_factor` cuando la sesión solo sirve para activar MFA o registrar/confirmar una passkey (solo ocurre si la cuenta aún no tiene ningún factor; con TOTP activo o alguna passkey vigente, la contraseña sola da 401) |
| `POST /api/v1/cuenta/sesiones/passkey/desafio` | Público | Desafío WebAuthn de acceso. Con `email` limita a las passkeys de esa cuenta (`allowCredentials`); con cuerpo vacío o sin `email` emite un desafío descubrible (`descubrible: true`, sin `allowCredentials`) para que el dispositivo elija la passkey |
| `POST /api/v1/cuenta/sesiones/passkey` | Público | Entra con la aserción de la passkey. Sin `email` identifica la cuenta por la credencial descubrible y valida `userHandle` si viene; con `email` usa el flujo ligado a esa cuenta. Acepta `recordar: true` para sesión persistente |
| `GET /api/v1/cuenta/sesiones` | Sesión de cuenta completa | Lista las sesiones activas de la cuenta (fecha de creación, vencimiento, última actividad, si es persistente, dispositivo y cuál es la actual), sin tokens |
| `DELETE /api/v1/cuenta/sesiones` | Sesión de cuenta completa | Cierra todas las sesiones activas de la cuenta, incluida la actual |
| `POST /api/v1/cuenta/escritorio/solicitud-movil` | Público | Pide la passkey de un móvil de confianza desde el login con solo el correo (sin contraseña); responde igual si la cuenta no existe o no tiene móvil de confianza, no revela el nombre y limita a 10 solicitudes por cuenta y servicio cada 10 minutos |
| `POST /api/v1/cuenta/escritorio/autorizar-movil` | Sesión de cuenta (también la de alta) | Crea la sesión recordada del equipo y una solicitud de acceso con la passkey de un móvil/dispositivo de confianza; devuelve enlace `/aprobaciones/?escritorio=...`, QR y token recordado |
| `POST /api/v1/cuenta/eventos/pase` | Sesión de cuenta completa | Pase temporal (10 min, en memoria) para abrir el canal SSE de la cuenta en este servicio |
| `GET /api/v1/cuenta/eventos/pendientes` | Sesión de cuenta completa | Solicitudes de acceso al escritorio abiertas para la cuenta (equipo, origen, servicio, vencimiento y código; sin secreto ni sesión recordada) |
| `GET /api/v1/cuenta/eventos?pase=...` | Pase temporal | Canal SSE de la cuenta: saludo `pendientes` y eventos `solicitud` y `resuelta` en tiempo real (latido cada 15 s) |
| `GET /api/v1/acciones-sensibles` | Sesión | Catálogo de acciones, vigencia y si exigen aprobador |
| `GET /api/v1/usuarios` | Administrador | Lista usuarios de su empresa |
| `PATCH /api/v1/usuarios/{id}/rol` | Administrador con token | Operación sensible de ejemplo: exige `X-Autorizacion` |
| `GET /api/v1/bitacora` | Administrador o auditor | Últimos eventos de la empresa |

## Flujo de autorización temporal

```text
1. POST /api/v1/autorizaciones      {accion, recurso, huella?, proposito?}
2. POST /api/v1/autorizaciones/{id}/confirmar   {codigo: "123456"}   (solicitante)
3. POST /api/v1/autorizaciones/{id}/aprobar     {codigo: "654321"}   (otro admin, si aplica)
4. POST /api/v1/autorizaciones/{id}/token       -> token de un solo uso
5. PATCH /api/v1/usuarios/{id}/rol  con cabecera X-Autorizacion: <token>
```

- El token queda atado a usuario, sesión, empresa, acción y recurso exacto;
  si se emite con `huella`, también al SHA-256 del contenido propuesto.
- Se consume de forma atómica: la segunda vez responde 403.
- La vigencia la fija la acción: 5 minutos para e.firma, CIEC, roles y borrado;
  10 minutos para Setup y reglas.

## Seguridad de esta rebanada

- El login heredado `POST /api/v1/sesiones` pide `codigo` TOTP cuando el usuario
  tiene MFA activo; sin código o con código incorrecto cuenta como intento
  fallido y no emite sesión. Los usuarios sin MFA aún pueden entrar para darse
  de alta el segundo factor; las operaciones sensibles ya lo exigían.
- En la cuenta base, una sesión creada solo con contraseña (registro o login
  sin TOTP/passkey) es una **sesión de alta**: solo existe para cuentas que
  todavía no tienen ningún segundo factor y solo puede consultar `/cuenta/yo`
  y configurar MFA o passkeys. Activar MFA o confirmar una passkey promueve esa
  misma sesión a completa; hasta entonces `/cuenta/accesos`, `/cuenta/acceso`,
  dispositivos y equipos recordados responden 403. Si la cuenta ya tiene
  cualquier segundo factor (TOTP activo o al menos una passkey vigente), la
  contraseña sola responde 401 y no emite sesión; una sesión de alta anterior
  deja de servir para registrar factores u operar (403). La recuperación
  cuando se pierde el teléfono o el único factor la hace Soporte con
  `POST /api/v1/soporte/cuentas/{id}/segundo-factor/restablecer`, que revoca
  passkeys, dispositivos, TOTP y sesiones y deja la cuenta lista para un alta
  (un `id` que no es UUID responde 404, no 500)
  inicial nueva; queda en la bitácora de identidad.
- Contraseñas con scrypt, sal aleatoria por usuario y comparación en tiempo
  constante. Tras 5 intentos fallidos la cuenta se bloquea 15 minutos (429).
- Tokens de sesión y de autorización opacos (256 bits aleatorios); en la base
  solo se guarda su SHA-256. El token de sesión lleva delante el UUID de la
  empresa para resolver el tenant; ese UUID no es secreto.
- Recuperación de contraseña con token de un solo uso emitido desde consola
  (`python api_cli.py recuperar --empresa RFC --email ...`), válido 30 minutos;
  al canjearlo se limpia el bloqueo y se revocan las sesiones.
- MFA TOTP de 6 dígitos, paso de 30 segundos, ventana ±1 y rechazo de pasos
  anteriores al último usado. El secreto se guarda cifrado con la bóveda
  híbrida post-cuántica (X25519 + ML-KEM-768 + AES-256-GCM, ver `cripto.py`).
- Passkeys WebAuthn ES256 como step-up alterno al TOTP: registro con
  atestación `none`, desafío de un solo uso de 5 minutos, validación de origen,
  `rpIdHash`, firma y contador. El servidor exige que el autenticador confirme
  presencia (`UP`) **y verificación del usuario (`UV`: PIN, huella o rostro)**
  tanto al registrar como al autenticar; una passkey con `UP=1` y `UV=0` se
  rechaza. El desafío queda atado a la autorización exacta.
  Las passkeys descubribles piden `residentKey: "required"` y
  `userVerification: "required"`; el acceso sin correo identifica la cuenta por
  la credencial registrada, comprueba el `userHandle` si el autenticador lo
  envía y consume el desafío una sola vez.
- Las sesiones de cuenta con `persistente: true` (las que guarda la PWA) se
  renuevan con cada uso hasta `AUDITORIA_SESION_PERSISTENTE_DIAS` días de
  inactividad; sin esa marca conservan `AUDITORIA_SESION_HORAS`. Además tienen
  una vigencia máxima absoluta de `AUDITORIA_SESION_PERSISTENTE_MAX_DIAS` días
  desde su creación (90 por omisión): al llegar a ella la sesión responde 401
  aunque se haya usado hace poco y hay que volver a entrar con la passkey.
  Cerrar sesión las revoca de inmediato y cambiar la contraseña revoca las demás.
- Las sesiones creadas al entrar con una passkey, al vincular el teléfono y
  las del escritorio aprobadas por el móvil quedan ligadas a su dispositivo y
  credencial (`cuentas_sesiones.dispositivo_id` y `credencial_id`; en las
  solicitudes de escritorio la migración `006` guarda quién las aprobó).
  Revocar el dispositivo o borrar la passkey cierra de inmediato las sesiones
  abiertas con ellos, incluida la persistente. La cuenta puede revisar sus
  sesiones activas y cerrar todas. Las sesiones anteriores a la migración
  `005` no tienen ese vínculo; no se cierran al migrar, pero se revocan en
  cuanto la cuenta revoca cualquier passkey o dispositivo. La revocación cierra
  **todas** las sesiones sin vínculo de la cuenta: también las de contraseña y
  TOTP vigentes (incluidas las persistentes) y la propia sesión que hace la
  revocación si entró así. Es deliberado, para que un móvil perdido no deje una
  sesión abierta; el dueño vuelve a entrar con TOTP o con otra passkey. Las
  sesiones abiertas con **otra passkey** de la misma cuenta no se cierran: la
  revocación solo alcanza a las ligadas a lo revocado y a las de contraseña y
  TOTP. La interfaz de `/cuenta/`, `/aprobaciones/` y `/soporte/` avisa antes de
  confirmar con ese alcance exacto.
- La migración de identidad `006` fija `lock_timeout = '5s'` antes del `ALTER`
  para no esperar indefinidamente si hay un lector abierto sobre la tabla; si
  vence, esa petición falla y la siguiente petición que use identidad reintenta
  la migración (no hace falta reiniciar).
- Ni `/aprobaciones/` ni `/cuenta/` guardan tokens en `localStorage`: la
  sesión de la cuenta viaja en una cookie `HttpOnly`, `SameSite=Strict` y
  `Secure` en HTTPS limitada a `/api/v1/cuenta`; el token de empresa vive solo
  en memoria y se renueva con la cookie al recargar. Ambas rutas responden con
  `Content-Security-Policy` estricta (`script-src 'self'`, `frame-ancestors
  'none'`, `base-uri 'none'`, `object-src 'none'`; los estilos en línea del
  propio HTML requieren `style-src 'self' 'unsafe-inline'`), además de
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` y
  `Referrer-Policy: no-referrer`.
- RLS activado y forzado en usuarios, sesiones, autorizaciones, bitácora,
  passkeys, desafíos y recuperaciones; sin empresa en la sesión no se devuelve
  ninguna fila.
- Toda sesión, MFA, passkey, recuperación y autorización deja evento en la
  bitácora.

## Configuración de la bóveda y WebAuthn

| Variable | Para qué | Por omisión |
|---|---|---|
| `AUDITORIA_BOVEDA_LLAVE` | Llave maestra (32 bytes base64 o frase larga); en producción es obligatoria | Derivada de una constante local de desarrollo |
| `AUDITORIA_WEBAUTHN_RP_ID` | Dominio de las passkeys | `localhost` |
| `AUDITORIA_WEBAUTHN_ORIGENES` | Orígenes permitidos separados por coma | `http://localhost:5173`, `http://localhost:8000` y sus `127.0.0.1` |
| `AUDITORIA_MAX_INTENTOS` | Intentos fallidos antes del bloqueo | 5 |
| `AUDITORIA_BLOQUEO_MIN` | Minutos de bloqueo | 15 |
| `AUDITORIA_SESION_HORAS` | Vigencia de sesiones normales de la cuenta base (1 a 168) | 12 |
| `AUDITORIA_SESION_PERSISTENTE_DIAS` | Días de inactividad que dura una sesión persistente de la PWA (1 a 365) | 30 |
| `AUDITORIA_SESION_PERSISTENTE_MAX_DIAS` | Vida máxima absoluta de una sesión persistente desde su creación (1 a 365) | 90 |

La criptografía híbrida está probada en `cripto.py` y `pruebas_cripto.py`:
sobres versionados con `alg` y `kid`, y firmas Ed25519 + ML-DSA-65 para la
bitácora (integración de la firma de bitácora en M5).

## Pendiente de M5

- Bóveda completa de FIEL y CIEC y firma híbrida encadenada de la bitácora.
- TLS con intercambio híbrido en el proxy donde el stack lo permita.

La sesión recordada del escritorio con passkey de la PC o del móvil de
confianza se documenta en `docs/soporte-cli-pwa.md` (sección 6 y endpoints
`/api/v1/cuenta/escritorio/*`).

## Pruebas

```powershell
..\.venv\Scripts\python.exe pruebas_seguridad.py   # sin base ni red
..\.venv\Scripts\python.exe pruebas_cripto.py      # cripto híbrida, bóveda y WebAuthn
..\.venv\Scripts\python.exe pruebas_api.py         # integración con PostgreSQL
```
