# Soporte técnico, CLI de agentes y PWA de aprobaciones

Tres piezas que se apoyan en la identidad que ya existía (usuarios, MFA TOTP,
passkeys WebAuthn y autorizaciones con segundo aprobador). La misma API y la
misma imagen sirven a Auditoría y a Contabilidad; cada servicio tiene su propia
base, sus técnicos, sus empresas y sus claves de agente.

```text
 Técnico de soporte            Usuario final                     Responsable humano (móvil)
 ──────────────────            ─────────────                     ──────────────────────────
 /soporte/  ──► empresa        Escritorio / API                  PWA /aprobaciones/
                usuarios      solo inicia sesión                passkey (biometría) o TOTP
                e.firma       (lo que el técnico dejó)                 ▲
                clave ag_...                                         │ aprueba / rechaza
                     │                                               │
                     ▼                                               │
              CLI del agente ──► lee facturas/verdad ──► pide acción ─┘──► ejecuta (un solo uso)
```

## 1. Cuenta de técnico de soporte

Los técnicos viven en `tecnicos_soporte` (ámbito proveedor, sin empresa) y se
crean desde la consola del servidor; no hay autorregistro en el panel.

```powershell
$env:DATABASE_URL = "postgresql://auditoria:<clave>@127.0.0.1:5433/auditoria"
.venv\Scripts\python.exe engine\api_cli.py tecnico --email soporte@tuempresa.mx --nombre "Ana Soporte" --mfa
```

- `--mfa` activa TOTP de una vez y muestra el secreto y el enlace `otpauth://`
  una sola vez. Sin `--mfa`, el técnico entra solo con contraseña (útil en
  desarrollo; en producción usa `--mfa`).
- Volver a ejecutar el comando con el mismo correo actualiza nombre, contraseña
  y (si se pasa `--mfa`) reinicia el TOTP.
- En Render, cada servicio tiene su propia base: crea el técnico en la consola
  Shell de `auditoria-cfdi` y, si vendes Contabilidad aparte, otro en la de
  `contabilidad-cfdi`.
- Tras 5 intentos fallidos la cuenta se bloquea 15 minutos (configurable con
  `AUDITORIA_MAX_INTENTOS` y `AUDITORIA_BLOQUEO_MIN`, igual que los usuarios).

## 2. Panel de Soporte técnico: `/soporte/`

Se abre en el navegador del mismo dominio del servicio:

- Local: `http://localhost:8080/soporte/` (Auditoría) y `http://localhost:8081/soporte/` (Contabilidad).
- En línea: `https://auditoria-cfdi.onrender.com/soporte/` y `https://contabilidad-cfdi.onrender.com/soporte/`.

El técnico inicia sesión con su correo, contraseña y código TOTP (si lo tiene
activo). Desde el panel puede:

- **Empresas:** listar y crear una empresa con su nombre y RFC.
- **Usuarios:** crear usuarios con correo, nombre, rol (`administrador`,
  `fiscalista`, `auditor`, `capturista`) y contraseña inicial; restablecer la
  contraseña (revoca sus sesiones abiertas); activar o desactivar (desactivar
  revoca sus sesiones). El botón «Generar» propone una contraseña aleatoria.
- **e.firma y bóveda:** subir el `.cer`, el `.key` y la contraseña de la
  e.firma. El servidor los valida contra el RFC de la empresa con el mismo
  módulo que usa el SAT directo, arma el paquete y lo guarda cifrado en
  `secretos_boveda` (la contraseña de la llave no aparece en la bitácora ni en
  respuestas). También muestra los metadatos (titular, certificado, vigencia) y
  permite reemplazar o borrar la e.firma.
- **Agentes CLI:** crear claves de agente por empresa y revocarlas. La clave
  `ag_...` se muestra **una sola vez**; en la base solo queda su SHA-256. Al
  revocar un agente, su clave deja de servir y sus solicitudes pendientes pasan
  a `revocadas`.

Cada acción del técnico queda en la bitácora de la empresa (`soporte_*`) con su
correo en el detalle. El panel usa `api_cli` por dentro para crear empresas y
usuarios, así que respeta las mismas reglas y el aislamiento por RLS.

**Lo que ve el usuario final no cambia:** el escritorio sigue mostrando su
pantalla de inicio de sesión (tarjeta de empresa o RFC/correo la primera vez y
contraseña). La diferencia es que nadie tiene que entrar a una consola: el
técnico dejó la empresa, el usuario, la contraseña y la e.firma listos.

Rutas del panel: `/api/v1/soporte/sesiones`, `/api/v1/soporte/yo`,
`/api/v1/soporte/empresas`, `/api/v1/soporte/empresas/{rfc}/usuarios`,
`/api/v1/soporte/empresas/{rfc}/usuarios/{id}/password`,
`/api/v1/soporte/empresas/{rfc}/boveda`, `/api/v1/soporte/empresas/{rfc}/boveda/fiel`,
`/api/v1/soporte/empresas/{rfc}/agentes`. Documentación interactiva en `/docs`.

## 3. CLI de agentes: `cli/agente.py`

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
  dato `motivo` de 10 a 500 caracteres). Nuevas acciones se agregan en
  `engine/api_agente.py` (`AGENTE_ACCIONES` y su ejecutor).
- La clave de agente no es un usuario: no tiene contraseña, no inicia sesión y
  no puede aprobar sus propias solicitudes. Quien aprueba es siempre un humano
  con rol `administrador`.

## 4. PWA de aprobaciones: `/aprobaciones/`

Aplicación web instalable en el móvil (manifest + service worker + iconos
propios) para usarla como llave de acceso:

- Local: `http://localhost:8080/aprobaciones/` (Auditoría) y `http://localhost:8081/aprobaciones/` (Contabilidad).
- En línea: `https://auditoria-cfdi.onrender.com/aprobaciones/` y `https://contabilidad-cfdi.onrender.com/aprobaciones/`.
- Se instala desde el navegador («Agregar a la pantalla de inicio» o el botón
  «Instalar app» cuando el navegador lo ofrece). El service worker cachea solo
  el cascarón estático; las llamadas a `/api/` nunca se cachean.

Flujo de uso:

1. El administrador inicia sesión con RFC de la empresa, correo y contraseña
   (los mismos que creó Soporte técnico).
2. En **Seguridad** activa MFA (la app muestra el secreto y el enlace
   `otpauth://` para su app autenticadora) y registra una passkey en el
   dispositivo (biometría o PIN, WebAuthn ES256).
3. En **Por aprobar** ve las solicitudes de agentes y las autorizaciones de
   usuarios que esperan segundo aprobador. Cada tarjeta muestra quién pide, la
   acción, el recurso y el motivo.
4. Aprueba con **biometría/passkey** o con un **código TOTP**; rechaza con un
   motivo opcional. Al aprobar, el agente puede ejecutar una sola vez.

Detalles de seguridad:

- Para aprobar, la sesión de contraseña no basta: el servidor exige TOTP válido
  (con control de último paso usado) o una aserción WebAuthn firmada contra un
  desafío de un solo uso atado a esa solicitud.
- Las passkeys necesitan un contexto seguro (HTTPS o `localhost`). La PWA en
  Render va por HTTPS; en una IP local por HTTP solo funciona TOTP.
- Configuración WebAuthn: `AUDITORIA_WEBAUTHN_RP_ID` debe ser el dominio del
  servicio y `AUDITORIA_WEBAUTHN_ORIGENES` incluir su origen (por ejemplo
  `https://auditoria-cfdi.onrender.com`). En local, `localhost` con los puertos
  5173, 8000, 8080 y 8081 ya vienen por omisión en `compose.yaml`.
- Endpoints: `GET /api/v1/aprobaciones/pendientes`,
  `POST /api/v1/aprobaciones/solicitudes/{id}/passkey/desafio`,
  `POST /api/v1/aprobaciones/solicitudes/{id}/aprobar`,
  `POST /api/v1/aprobaciones/solicitudes/{id}/rechazar`,
  `POST /api/v1/aprobaciones/autorizaciones/{id}/rechazar`. Solo un
  administrador puede listar, aprobar o rechazar; el resto recibe `403`.
- La aprobación de autorizaciones de usuarios usa los endpoints WebAuthn/TOTP
  que ya existían (`/api/v1/autorizaciones/{id}/passkey/desafio`,
  `/aprobar`); la PWA solo agrega el listado y el rechazo.

## 5. Base de datos (migración `023_soporte_agente.sql`)

| Tabla | Para qué |
|---|---|
| `tecnicos_soporte` | Cuentas del equipo de soporte (global, con TOTP opcional) |
| `sesiones_soporte` | Sesiones opacas de los técnicos (hash SHA-256) |
| `agentes_api` | Claves de agente por empresa con RLS (hash, permisos, revocación) |
| `agentes_solicitudes` | Acciones propuestas por agentes y su estado |
| `desafios_aprobacion` | Desafíos WebAuthn de un solo uso para aprobar solicitudes |

Funciones `SECURITY DEFINER` acotadas: `agente_tenant_por_token(hash)` (resuelve
la empresa antes de fijar `app.tenant_id`) y `soporte_empresas()` (lista de
empresas para el panel). Las tablas nuevas por empresa tienen RLS forzado.

## 6. Pruebas

```powershell
.venv\Scripts\python.exe engine\pruebas_soporte_agente.py
```

La prueba cubre: técnico con MFA, alta de empresas y usuarios, activar y
desactivar, restablecer contraseña, bóveda (rechazo de basura), alta y
revocación de claves de agente, lecturas del agente, solicitud, bloqueo sin
aprobación, aprobación por TOTP y por passkey (`AutenticadorFalso`), rechazo,
consumo de un solo uso, listado y rechazo de autorizaciones de usuarios, los
archivos estáticos del panel y de la PWA, y la CLI contra un `uvicorn` real.

La regresión completa son 26 archivos `engine/pruebas*.py` en verde.

## 7. Límites conocidos de esta rebanada

- La sesión de soporte no tiene aún recuperación de contraseña desde el panel;
  se restablece con `api_cli.py tecnico` desde la consola del servidor.
- El panel de soporte sube la e.firma pero no administra CIEC ni llaves del PAC
  (esos secretos siguen cargándose por la API de bóveda existente); la bóveda
  muestra los demás secretos solo como metadatos.
- El catálogo de acciones aprobables por agentes tiene por ahora una acción
  (`verdad:descartar`); las lecturas del agente son de facturas y verdad.
- La PWA no manda notificaciones push: el aprobador abre la app o actualiza.
- Los tokens del técnico vencen según `AUDITORIA_SESION_HORAS` (12 horas por
  omisión), igual que las sesiones de usuario.
