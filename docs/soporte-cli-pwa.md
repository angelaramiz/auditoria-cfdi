# Identidad base, Soporte técnico, CLI de agentes y PWA de aprobaciones

El alta quedó ordenada como debe ser: **primero la persona, luego su teléfono
de confianza, después el servicio (rol Dev), después la empresa y sus datos
fiscales, y al final se activa la operación.** La cuenta base no tiene RFC ni
datos de empresa y es compartida por Auditoría CFDI y Contabilidad CFDI.

```text
  /cuenta/  (cuenta base, sin empresa)          /soporte/  (equipo técnico)
  ────────────────────────────────────          ──────────────────────────────
   registro: nombre, correo, contraseña          1. Cuenta base (sin empresa)
   MFA TOTP + passkeys                            2. Autenticación y teléfono
   vincular teléfono ──► /aprobaciones/              de confianza (enlaces)
     ?vincular=<código>  (un enlace por          3. Servicios: solo rol Dev
     servicio; registra passkey del móvil)          instala Auditoría/Contabilidad
                                                  4. Empresa (RFC) + membresía
                                                     + e.firma en la bóveda
                                                  5. Checklist completo →
                                                     activar operación
        │                                               │
        ▼                                               ▼
  Escritorio / PWA: login con correo, contraseña y segundo factor
  (la PWA también entra solo con passkey, sin correo ni contraseña)
  → /api/v1/cuenta/accesos → elige empresa → /api/v1/cuenta/acceso
  → sesión de empresa (los endpoints y RLS existentes no cambian)
```

## 1. Identidad base compartida (`identidad.py` + `/api/v1/cuenta/*`)

Vive en su propia base PostgreSQL, por omisión `identidad` en la misma
instancia que los servicios. Se configura con `AUDITORIA_IDENTIDAD_URL`; si no
se define, se deriva de `DATABASE_URL` cambiando el nombre de la base por
`identidad` y se crea sola si el usuario tiene permiso (`CREATEDB`). En
`compose.yaml` ambos servicios apuntan a la misma `identidad`; en Render ambos
comparten la instancia `auditoria-db`, así que la derivación también coincide.

| Tabla | Para qué |
|---|---|
| `cuentas` | Personas: correo, nombre, hash de contraseña, MFA TOTP, bloqueo por intentos |
| `cuentas_sesiones` | Sesiones opacas de la cuenta base (solo hash SHA-256); `persistente` marca las que se renuevan con la actividad (30 días de inactividad por omisión, `AUDITORIA_SESION_PERSISTENTE_DIAS`) |
| `cuentas_desafios` | Desafíos WebAuthn de un solo uso (registro, acceso con o sin correo, vinculación, aprobación); los de acceso descubrible llevan `cuenta_id` nulo y se ligan a la cuenta al verificar la credencial |
| `cuentas_dispositivos` | Teléfonos/dispositivos de confianza y si cubren los servicios habilitados |
| `cuentas_credenciales` | Passkeys de la cuenta (una por dominio/servicio; también del navegador y la passkey de una PC recordada) |
| `cuentas_vinculaciones` | Códigos de un solo uso para vincular el teléfono (vencen en 15 minutos) |
| `cuentas_recordados` | Equipos de escritorio que recuerdan la cuenta; guardan solo el hash del token de larga vida |
| `cuentas_recordar_solicitudes` | Solicitudes de un solo uso para entrar o registrar la passkey de la PC (vencen en 5 minutos) |
| `cuentas_servicios` | Servicios instalados por un Dev: `instalado` u `operativo` |
| `cuentas_membresias` | Cuenta ↔ empresa (tenant) de un servicio, con rol |
| `tecnicos`, `tecnicos_sesiones` | Técnicos globales con rol `soporte`, `dev` o `admin` |
| `identidad_eventos` | Bitácora global de identidad (altas, accesos, vínculos, servicios) |

Rutas principales de `/api/v1/cuenta` (las sirve cualquiera de los dos
servicios; la sesión base se manda como `Authorization: Bearer <token>`):

- **Registro y acceso:** `POST /registro` (correo, nombre, contraseña; sin
  empresa), `POST /sesiones` (correo, contraseña y `codigo` TOTP o `passkey`;
  `recordar: true` para sesión persistente), `POST /sesiones/passkey/desafio`
  (con `email` o vacío para passkey descubrible), `POST /sesiones/passkey`
  (sin `email` entra solo con la passkey y valida el `userHandle`; con
  `email` usa el flujo ligado a esa cuenta; ambos aceptan `recordar`),
  `DELETE /sesiones/actual`, `GET/PATCH /yo`, `POST /yo/password`.
  La migración `004_sesion_persistente_passkey.sql` agrega
  `cuentas_sesiones.persistente`, permite `cuenta_id` nulo en
  `cuentas_desafios` y crea el índice de desafíos descubribles. Las passkeys
  nuevas se registran con `residentKey: "required"` y
  `userVerification: "required"` para que el dispositivo pueda elegirlas sin
  correo; las ya registradas siguen funcionando con el flujo por correo.
- **Autenticación:** `POST /mfa/iniciar` (devuelve `secreto`, `otpauth` y
  `qr_svg`), `/mfa/activar`, `/mfa/desactivar`;
  `GET /yo/passkeys`, `POST /yo/passkeys/registro` y `/registro/confirmar`,
  `DELETE /yo/passkeys/{id}`.
- **Dispositivo de confianza:** `POST /dispositivos` (crea el dispositivo y un
  enlace por servicio habilitado; si aún no hay servicios, uno para el servicio
  actual), `POST /dispositivos/{id}/vinculaciones` (completa el enlace de otro
  servicio para el mismo teléfono), `DELETE /dispositivos/{id}`.
  Públicas con el código: `GET /vinculaciones/{codigo}`,
  `POST /vinculaciones/{codigo}/passkey/desafio`, `POST /vinculaciones/{codigo}/confirmar`.
- **Operación:** `GET /accesos` (empresas con servicio `operativo` y usuario
  local activo) y `POST /acceso` `{empresa: RFC}` que canjea la sesión base por
  una sesión de empresa normal (tabla `sesiones`). El escritorio, la PWA y todos
  los endpoints existentes siguen usando esa sesión de empresa.
- **Sesión recordada del escritorio:** `POST /escritorio/recordar` (con sesión
  de cuenta) crea el equipo recordado y devuelve su token de larga vida;
  `POST /escritorio/recordar/estado` y `/revocar` consultan o revocan ese token;
  `POST /escritorio/recordar/acceso` `{token, metodo: "pc"|"movil", base_url}`
  crea una solicitud de un solo uso y, si es para el móvil, devuelve el enlace
  `/aprobaciones/?escritorio=<código>` y su `qr_svg`; `POST
  /escritorio/recordar/registro` (con sesión de cuenta) emite el ticket para
  registrar la passkey de la PC. Las solicitudes públicas son `GET
  /escritorio/solicitudes/{codigo}`, `POST .../passkey/desafio`, `POST
  .../passkey` y `POST .../resultado` `{secreto}` (entrega una sola vez la
  sesión de cuenta cuando ya se aprobó). El token recordado por sí solo nunca
  abre sesión: solo permite pedir una passkey de esta PC o de un móvil de
  confianza.

Una passkey pertenece a su dominio (WebAuthn), por eso el mismo teléfono se
vincula una vez por cada servicio que use: el dispositivo queda `confiable`
cuando tiene credencial activa para todos los servicios habilitados de la
cuenta. El código de vinculación es de un solo uso, vence en 15 minutos y el
servicio que lo abre debe coincidir con el del enlace.

## 2. Cuenta base en la web: `/cuenta/`

Página pública servida por ambos servicios:

- **Crear cuenta base** (nombre, correo, contraseña) o entrar con correo,
  contraseña y, si está activo, código TOTP; también botón **Entrar con
  biometría o passkey** si el navegador lo permite.
- **Seguridad:** activar MFA TOTP mostrando un código QR para escanear con la
  app autenticadora (el QR se genera en el servidor como SVG, sin servicios
  externos); como alternativa quedan la clave manual, el enlace `otpauth://`
  y se muestran una sola vez. También registrar o borrar passkeys y cambiar
  contraseña.
- **Dispositivo de confianza:** generar los enlaces de vinculación para el
  teléfono, ver los dispositivos con el estado por servicio, generar el enlace
  faltante del otro servicio y revocar dispositivos.
- **Servicios y empresas:** estado de cada servicio y empresa vinculada; si aún
  no hay servicios explica los cinco pasos del alta.

## 3. Técnicos de soporte y roles

Los técnicos viven en la identidad base (sirven para los dos servicios) y se
crean desde la consola del servidor; no hay autorregistro:

```powershell
.venv\Scripts\python.exe engine\api_cli.py tecnico --email soporte@tuempresa.mx --nombre "Ana Soporte"
.venv\Scripts\python.exe engine\api_cli.py tecnico --email dev@tuempresa.mx --nombre "Dev Uno" --rol dev
```

- **MFA obligatorio:** todo técnico nace con TOTP activo y el secreto se muestra
  una sola vez (la bandera `--mfa` se conserva por compatibilidad, pero ya no
  es opcional). Un técnico heredado con `mfa_activo = false` no puede iniciar
  sesión ni usar una sesión anterior; un Admin debe regenerar su alta con el
  comando anterior.

- `--rol soporte` (por omisión): altas de cuentas, empresas, usuarios, e.firma,
  agentes y activación de la operación. **No** puede instalar ni quitar
  servicios.
- `--rol dev`: además instala o quita servicios para una cuenta y entrega el
  instalador del escritorio. Es el rol que exige el paso 3.
- `--rol admin`: ambos permisos.

Los técnicos entran en `/soporte/` con correo, contraseña y TOTP, siempre
obligatorio. En Render hay que crear al menos un técnico en la consola Shell de
cualquiera de los dos servicios: la identidad es compartida y el mismo técnico
entra a los dos paneles.

## 4. Panel de Soporte técnico: `/soporte/` (alta guiada)

- **Local:** `http://localhost:8080/soporte/` y `http://localhost:8081/soporte/`.
- **En línea:** `https://auditoria-cfdi.onrender.com/soporte/` y `https://contabilidad-cfdi.onrender.com/soporte/`.

La columna izquierda lista las **cuentas base** (no las empresas) y permite
crear una cuenta nueva sin datos de empresa. Al elegir una cuenta se abre el
asistente de cinco pasos:

1. **Cuenta base:** datos, restablecer contraseña, activar/desactivar, estado
   de MFA y credenciales, acceso a `Mi cuenta`. Solo un técnico **Admin** ve
   **Eliminar cuenta** (confirmación escribiendo `ELIMINAR`): borra la cuenta
   base con sus sesiones, MFA, passkeys, servicios y membresías, y desactiva su
   usuario local; las empresas, su e.firma y sus agentes se conservan para
   vincularlas a otra cuenta.
2. **Acceso y teléfono:** estado de MFA y de passkeys por separado (el paso se
   marca en verde con cualquiera de los dos; si solo hay passkey se muestra
   «Passkey registrada; MFA sin activar»), lista de dispositivos de confianza con
   su cobertura por servicio (confiable o vinculación incompleta), generación
   de enlaces de vinculación (uno por servicio instalado), enlace faltante para
   un dispositivo existente y revocación. El panel consulta con `cache:
   "no-store"`, vuelve a pedir el detalle al cambiar de pestaña o al regresar a
   la ventana (sin pisar formularios con cambios sin guardar) y tiene un botón
   **Actualizar datos** con la hora de la última consulta; así refleja el MFA o
   una passkey activados en Mi cuenta o en la PWA desde otra pestaña.
3. **Servicios:** tarjetas de Auditoría CFDI y Contabilidad CFDI con botones
   **Instalar** / **Quitar** (deshabilitados si el técnico no es Dev/Admin) y
   acceso al panel del otro servicio para continuar ahí su empresa. Si se
   configura `AUDITORIA_INSTALADOR_AUDITORIA` o
   `AUDITORIA_INSTALADOR_CONTABILIDAD` aparece el botón de descarga del
   instalador de escritorio.
4. **Empresa y e.firma (del servicio de este panel):** alta de la empresa con
   nombre, RFC y rol de la cuenta (crea el tenant, el usuario local ligado a la
   cuenta base y la membresía) o **Vincular empresa existente** para asociar a
   la cuenta una empresa ya creada (por ejemplo, desde una cuenta de prueba)
   sin duplicar el RFC y conservando su e.firma, bóveda, agentes y usuarios
   (`POST /api/v1/soporte/cuentas/{id}/empresas` con `{rfc, rol}`); al abrir
   una empresa de la cuenta se cargan e.firma y bóveda, agentes CLI y usuarios
   locales.
   Desvincular una empresa desactiva su usuario local, revoca sus sesiones y
   pausa la operación.
5. **Operación:** checklist de seis requisitos (cuenta base, autenticación,
   dispositivo de confianza, servicio instalado, empresa vinculada y e.firma en
   la bóveda). **Activar operación** se habilita solo con el checklist completo
   y marca el servicio como `operativo`; **Pausar operación** lo devuelve a
   `instalado` y bloquea el acceso del cliente hasta reactivarlo. El otro
   servicio se activa desde su propio panel.

Rutas nuevas de soporte (además de las de empresas, usuarios, bóveda y
agentes que ya existían): `GET/POST /api/v1/soporte/cuentas`,
`GET/PATCH/DELETE /api/v1/soporte/cuentas/{id}` (`DELETE` solo rol Admin),
`POST /api/v1/soporte/cuentas/{id}/password`,
`POST/DELETE /api/v1/soporte/cuentas/{id}/dispositivos[/{dispositivo_id}]`,
`POST/DELETE /api/v1/soporte/cuentas/{id}/servicios[/{servicio}]`,
`POST /api/v1/soporte/cuentas/{id}/servicios/{servicio}/activar|pausar`,
`DELETE /api/v1/soporte/cuentas/{id}/membresias/{servicio}/{rfc}`.
`POST /api/v1/soporte/empresas` acepta ahora `cuenta_id` y `rol` opcionales
para crear la empresa ya vinculada a la cuenta base (exige el servicio
instalado); sin `cuenta_id` sigue creando la empresa sola como antes.

En la base de cada servicio, la migración `024_identidad_base.sql` agrega
`usuarios.cuenta_id` y la función `tenant_publico(id)`. Los usuarios locales
ligados a una cuenta base **no pueden** entrar por el login viejo de empresa
(`POST /api/v1/sesiones` responde 401 y remite a la cuenta base), para que el
MFA de la cuenta no se pueda saltar. Los usuarios locales sin cuenta (legado)
conservan todas sus rutas.

## 5. PWA de aprobaciones: `/aprobaciones/`

- **Local:** `http://localhost:8080/aprobaciones/` y `http://localhost:8081/aprobaciones/`.
- **En línea:** `https://auditoria-cfdi.onrender.com/aprobaciones/` y `https://contabilidad-cfdi.onrender.com/aprobaciones/`.
- Instalable en el móvil (manifest + service worker + iconos propios).

Flujo:

1. **Vincular el teléfono (dispositivo de confianza):** el técnico o la propia
   persona genera enlaces desde `/soporte/` o `/cuenta/`. Al abrir
   `.../aprobaciones/?vincular=<código>` en el teléfono, la PWA muestra la
   cuenta, el dispositivo y el servicio; el botón **Vincular con biometría o
   passkey** crea la passkey del dominio (WebAuthn ES256), marca el dispositivo
   como vinculado y deja la sesión base iniciada. Si hay dos servicios
   instalados se abren los dos enlaces en el mismo teléfono.
2. **Entrar:** primero el botón **Entrar con passkey**, que pide la huella, el
   rostro o el PIN del dispositivo y no necesita escribir correo ni contraseña
   (passkey descubrible: el servidor identifica la cuenta por la credencial y
   valida el `userHandle`). Debajo queda el formulario con correo de la cuenta
   base, contraseña y código TOTP/MFA, con la casilla **Mantener la sesión
   iniciada en este dispositivo** marcada por omisión. La sesión persistente se
   guarda en el teléfono y se renueva con cada uso (30 días de inactividad por
   omisión); la sesión de empresa se vuelve a canjear sola si vence. **Salir**
   revoca la sesión. Ya no se pide RFC de empresa. Si la passkey registrada es
   anterior a la versión `0.38.0` y el dispositivo no la ofrece sin correo,
   escribe el correo y pulsa el mismo botón para usar el flujo ligado a esa
   cuenta.
3. **Elegir empresa:** la PWA consulta `/api/v1/cuenta/accesos`; si hay una
   sola empresa operativa entra directo, si hay varias muestra tarjetas, y si
   no hay ninguna explica que falta terminar el setup. Canjea la sesión base
   por la sesión de empresa del servicio.
4. **Aprobar o rechazar:** las solicitudes de agentes y las autorizaciones de
   usuarios se listan y aprueban igual que antes, pero el TOTP y la passkey se
   validan contra la cuenta base (MFA y credenciales de la cuenta) y quedan
   ligados al servicio actual. Una passkey de otro servicio no aprueba aquí.
5. **Seguridad:** MFA (al activarlo muestra el código QR para escanear con la
   app autenticadora), passkeys y dispositivos se administran sobre la cuenta
   base; los cambios se reflejan en las dos PWAs.
6. **Aprobar acceso al escritorio:** al abrir `.../aprobaciones/?escritorio=<código>`
   (el enlace del QR que muestra el escritorio), la PWA pide la passkey del
   móvil de confianza para autorizar esa entrada; muestra la cuenta, el equipo y
   el servicio antes de confirmar. La passkey de la PC no sirve en este paso.
7. **Aviso en tiempo real (sin escanear el QR):** desde el backend `0.36.0`,
   cuando el escritorio pide la passkey del móvil (`solicitud-movil`, el login
   de alta con `autorizar-movil` o la sesión recordada con método móvil), el
   servidor publica la solicitud a las PWAs abiertas de esa cuenta en el
   servicio. La PWA escucha por Server-Sent Events con un pase temporal
   (`POST /api/v1/cuenta/eventos/pase` → `GET /api/v1/cuenta/eventos?pase=...`),
   consulta las abiertas con `GET /api/v1/cuenta/eventos/pendientes` (al abrir,
   al volver a la pestaña y cada 20 s como respaldo) y muestra arriba la
   tarjeta **Te piden entrar con tu passkey** con el equipo, el origen y el
   servicio; **Aprobar con biometría o passkey** firma el desafío y el
   escritorio recibe su sesión. Si se conceden notificaciones del navegador
   (**Activar avisos en este teléfono**), la PWA muestra además una
   notificación del sistema al llegar la solicitud y al tocarla vuelve a la
   PWA. La aprobación por el enlace `?escritorio=` del QR sigue disponible como
   respaldo. El canal y los pases viven en memoria del proceso de la API (un
   proceso por servicio en Render); si la PWA estaba cerrada, al abrirla dentro
   de los 5 minutos de vigencia ve la solicitud en la lista de pendientes. No
   hay Web Push con la PWA cerrada (requeriría VAPID y suscripción push del
   navegador).

Si la cuenta todavía no tiene una empresa con la operación activa, la PWA
muestra el aviso de servicio no habilitado pero conserva las tarjetas
**Seguridad de tu cuenta** y **Dispositivo de confianza**. Desde ahí la persona
activa su MFA con QR, registra passkeys y genera el enlace para vincular ese
mismo teléfono con **Vincular con biometría o passkey** (o copia el enlace del
otro servicio si ya hay dos instalados). Al vincular, la cuenta refresca la
lista de dispositivos y el teléfono queda como confiable; cuando el técnico Dev
instale el servicio y Soporte active la empresa, **Ya me activaron: reintentar**
recarga los accesos.

Las passkeys necesitan HTTPS o `localhost`. Configuración WebAuthn:
`AUDITORIA_WEBAUTHN_RP_ID` es el dominio del servicio y
`AUDITORIA_WEBAUTHN_ORIGENES` incluye su origen.

## 6. Escritorio: login con cuenta base

El login ya no pide RFC ni datos de empresa. Pide **correo de tu cuenta base**,
**contraseña** y **código MFA** (si la cuenta lo pide). Si la cuenta tiene una
sola empresa operativa en ese servicio, entra directo; si tiene varias, muestra
tarjetas para elegir; si no tiene ninguna, explica que falta que Soporte
instale el servicio, registre la empresa y active la operación. La dirección
del servidor sigue dentro de **Soporte técnico**, colapsada.

En el formulario hay una casilla **Recordar sesión en este equipo**. Si se
marca, la app guarda cifrado con el almacén seguro del sistema solo un token
del equipo recordado, que identifica a la cuenta y al servicio pero **no abre
sesión por sí solo**. Al marcarla, el escritorio ofrece **Crear passkey de esta
PC**: abre una ventana del propio servicio (`/recordar/?registro=<código>`) en
la que WebAuthn tiene el dominio correcto y registra la passkey de plataforma
(Windows Hello, Touch ID o PIN) ligada a ese equipo recordado; si el equipo no
la soporta, se puede continuar y usar el móvil de confianza o abrir el enlace
en el navegador. La contraseña no se guarda.

La próxima vez que se abra el escritorio no se reanuda la sesión con un token
guardado: aparece una pantalla de bloqueo con **Hola, nombre** y dos opciones
para entrar sin contraseña:

- **Entrar con la passkey de esta PC**, que abre `/recordar/?solicitud=<código>`
  en una ventana del servicio (o en el navegador como respaldo) y valida la
  passkey de plataforma de la PC;
- **Pedir passkey al móvil de confianza**, que muestra un código QR y el enlace
  `/aprobaciones/?escritorio=<código>`; en el teléfono se confirma con la
  passkey del dispositivo de confianza y el escritorio entra solo al aprobar.

La solicitud vence a los 5 minutos, se entrega una sola vez y el resultado
exige el secreto que solo tiene el escritorio. Si se marca **Usar contraseña en
este equipo** o **Cerrar sesión**, se revoca el equipo recordado; cambiar o
restablecer la contraseña también revoca todos los equipos recordados. Una
sesión normal sin la casilla no se guarda entre aperturas. Los instaladores
`0.4.0` incluyen este flujo; el servidor conserva el login viejo solo para
usuarios locales de legado.

Desde la versión `0.6.4`, si el correo y la contraseña son correctos pero la
cuenta no tiene un segundo factor activo (MFA apagado o reiniciado por
Soporte), el escritorio no se queda en el aviso de sesión restringida:
muestra **Protege tu cuenta para continuar** con dos salidas. **Autorizar con
la passkey de mi móvil** crea la sesión recordada de este equipo y muestra el
QR y el enlace `/aprobaciones/?escritorio=<código>` (el mismo flujo de
aprobación con la passkey del dispositivo de confianza); al aprobar, la
sesión queda completa y recordada en este equipo. **Activar MFA con app
autenticadora** muestra el QR y la clave, pide el código de 6 dígitos y activa
MFA en el mismo paso. Si la cuenta no tiene un dispositivo de confianza con
passkey en ese servicio, la opción del móvil lo explica y se usa MFA.

Desde el escritorio `0.6.7` (backend `0.36.0`) el formulario de login ofrece
**Entrar con la passkey de mi móvil** directamente: basta escribir el correo y
la app pide al servidor (`POST /api/v1/cuenta/escritorio/solicitud-movil`) el
QR y el enlace a la PWA de aprobaciones; no hace falta contraseña, código ni
una sesión previa. Solo funciona si la cuenta tiene una passkey de un móvil de
confianza para ese servicio; si no, lo explica y se sigue con contraseña y MFA.
El servidor responde lo mismo cuando el correo no tiene cuenta, para no revelar
cuáles existen, y limita a 10 solicitudes por cuenta y servicio cada 10 minutos.
Al aprobar en el teléfono, el escritorio guarda la sesión recordada y en las
próximas aperturas pide esa passkey antes que la contraseña. Si la red tropieza
antes de llegar al servidor, la app reintenta sola hasta tres veces; si falla
una consulta mientras espera la aprobación, muestra «Se perdió la conexión.
Reintentando…» y sigue consultando en lugar de cancelar la solicitud. Si la
cuenta ya tiene MFA activo al pulsar **Activar MFA con app autenticadora**, la
app indica volver al inicio de sesión para entrar con contraseña y código.

## 7. CLI de agentes: `cli/agente.py`

Solo usa la biblioteca estándar de Python. La URL y la clave se toman de
`--url` / `--clave`, de `AUDITORIA_URL` / `AUDITORIA_AGENTE_CLAVE` o del archivo
que guarda `configurar` (`%APPDATA%\auditoria-cfdi\agente.json` en Windows,
`~/.config/auditoria-cfdi/agente.json` en Linux/macOS).

```powershell
# Una vez: guardar URL y clave (el archivo contiene la clave; mantenlo privado)
python cli/agente.py configurar --url https://auditoria-cfdi.onrender.com --clave ag_...

# Lectura
python cli/agente.py perfil
python cli/agente.py facturas --anio 2026 --mes 11
python cli/agente.py factura 11111111-1111-1111-1111-111111111111
python cli/agente.py verdad 11111111-1111-1111-1111-111111111111
python cli/agente.py acciones

# Acción que requiere aprobación humana
python cli/agente.py solicitar verdad:descartar `
  --recurso "11111111-1111-1111-1111-111111111111/total" `
  --descripcion "Descartar contradicción de total revisada" `
  --datos '{"motivo":"Ajuste contable autorizado; se corrige la copia local."}'

# El humano aprueba en la PWA; la CLI espera y luego ejecuta
python cli/agente.py esperar <solicitud_id> --tiempo-limite 300
python cli/agente.py ejecutar <solicitud_id>
```

- Con `--json` la salida es JSON para que la consuma un agente; los códigos de
  salida de `esperar` son `0` aprobada, `3` rechazada/expirada/revocada y `2`
  tiempo agotado.
- **Lecturas:** `GET /api/v1/agente/yo`, `/facturas`, `/facturas/{uuid}`,
  `/verdad/{uuid}`, `/acciones`, `/solicitudes/{id}`. Requieren permiso
  `lectura` (o `solicitar` para las solicitudes).
- **Acciones:** `POST /api/v1/agente/solicitudes` crea la solicitud (vence a los
  30 minutos) y `POST /api/v1/agente/acciones/{accion}` con la cabecera
  `X-Solicitud: <id>` ejecuta la acción aprobada. Sin aprobación responde `409`;
  sin cabecera `403`. La solicitud se marca `usada` antes de ejecutar, así que
  no se puede reutilizar aunque la acción falle después.
- Catálogo actual: `verdad:descartar` (recurso `<uuid_cfdi>/<clave_del_hecho>`,
  dato `motivo` de 10 a 500 caracteres).
- La clave de agente no es un usuario: no puede aprobar sus propias
  solicitudes. Quien aprueba es un humano con rol `administrador` en la
  empresa, con su MFA o su dispositivo de confianza.

## 8. Pruebas

```powershell
$env:PYTHONIOENCODING = "utf-8"
.venv\Scripts\python.exe engine\pruebas_identidad_base.py
.venv\Scripts\python.exe engine\pruebas_soporte_agente.py
```

- `pruebas_identidad_base.py` cubre el flujo corregido completo: registro base
  sin empresa, MFA, passkeys, enlace de vinculación del teléfono, passkey
  ligada al dispositivo, rol Dev (soporte no instala, dev sí), instalación de
  Auditoría y Contabilidad, empresa + membresía + e.firma, checklist,
  activación, canje de sesión base por sesión de empresa, bloqueo del login
  viejo para cuentas ligadas, aprobaciones con TOTP y passkey de la cuenta
  base, rechazo de passkey de otro servicio, revocación, pausa y
  desvinculación.
- `pruebas_soporte_agente.py` conserva la cobertura de técnicos, bóveda,
  agentes CLI, PWA y CLI contra un `uvicorn` real.
- `pruebas_recordar_escritorio.py` cubre el equipo recordado: registro de la
  passkey de esta PC con ticket de un solo uso, acceso con passkey de PC,
  acceso con passkey de móvil de confianza y QR, rechazo de credenciales del
  método equivocado y del otro servicio, revocación al olvidar el equipo y al
  cambiar la contraseña.
- La regresión completa son todos los archivos `engine/pruebas*.py` en verde,
  más las dos suites E2E del escritorio (`escritorio/e2e/escritorio.spec.ts` y
  `contabilidad.spec.ts`, que entran con cuenta base) y las pruebas de UI de
  `/cuenta/`, `/soporte/`, `/aprobaciones/` y de la sesión recordada en
  Electron con passkey de PC y QR del móvil.

## 9. Límites conocidos de esta rebanada

- La recuperación de contraseña de la cuenta base se hace por Soporte
  (`POST /api/v1/soporte/cuentas/{id}/password`) o desde `Mi cuenta` con la
  contraseña actual; no hay correo de recuperación automático.
- La PWA avisa en tiempo real mientras está abierta (SSE, aviso del sistema si
  se permiten notificaciones y lista de pendientes al volver); con la PWA
  cerrada no hay Web Push: el aprobador la abre dentro de los 5 minutos de la
  solicitud o usa el enlace del QR.
- La passkey de la sesión recordada necesita un autenticador de plataforma
  disponible en la PC (Windows Hello, Touch ID o PIN) o un móvil de confianza
  vinculado. Electron carga la ventana de passkey desde el origen del servicio
  (`/recordar/`) porque el `file://` del escritorio no puede usar WebAuthn; si
  la ventana integrada no ofrece el autenticador, el mismo enlace se puede
  abrir en el navegador. El login normal sin casilla de recordar sigue usando
  TOTP, y la biometría/passkey de aprobaciones vive en la PWA y en el navegador.
- El catálogo de acciones aprobables por agentes tiene por ahora una acción
  (`verdad:descartar`); las lecturas del agente son de facturas y verdad.
- El panel de soporte sube la e.firma pero no administra CIEC ni llaves del PAC.
- El botón de descarga del instalador solo aparece si se define
  `AUDITORIA_INSTALADOR_AUDITORIA` / `AUDITORIA_INSTALADOR_CONTABILIDAD`; los
  binarios se generan con `npm run empaquetar` en `escritorio/release/`.
- Si el usuario de PostgreSQL de un despliegue no pudiera crear la base
  `identidad`, la identidad se degrada a la base de cada servicio (cada uno con
  sus propias cuentas); para compartir teléfono y cuenta entre ambos hay que
  darle `CREATEDB` o definir `AUDITORIA_IDENTIDAD_URL` a una base común.
