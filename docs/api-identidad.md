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
| `POST /api/v1/sesiones` | Público | Login con RFC de empresa, correo y contraseña; devuelve token opaco |
| `DELETE /api/v1/sesiones/actual` | Sesión | Revoca la sesión actual |
| `GET /api/v1/yo` | Sesión | Perfil, rol, MFA activo y empresa |
| `POST /api/v1/yo/mfa/iniciar` | Sesión | Genera secreto TOTP y enlace `otpauth://` (una vez) |
| `POST /api/v1/yo/mfa/activar` | Sesión | Activa MFA con un código de 6 dígitos |
| `POST /api/v1/autorizaciones` | Sesión con MFA | Crea solicitud de acción sensible (vigencia 15 min) |
| `POST /api/v1/autorizaciones/{id}/confirmar` | Solicitante | Confirma con su código MFA |
| `POST /api/v1/autorizaciones/{id}/aprobar` | Otro administrador | Segundo MFA para acciones de cuatro ojos |
| `POST /api/v1/autorizaciones/{id}/token` | Solicitante | Emite el token temporal de un solo uso |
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

- Contraseñas con scrypt, sal aleatoria por usuario y comparación en tiempo
  constante.
- Tokens de sesión y de autorización opacos (256 bits aleatorios); en la base
  solo se guarda su SHA-256. El token de sesión lleva delante el UUID de la
  empresa para resolver el tenant; ese UUID no es secreto.
- RLS activado y forzado en usuarios, sesiones, autorizaciones y bitácora;
  sin empresa en la sesión no se devuelve ninguna fila.
- MFA TOTP de 6 dígitos, paso de 30 segundos, ventana ±1 y rechazo de pasos
  anteriores al último usado.
- Toda sesión, MFA y autorización deja evento en la bitácora.

## Pendiente de M1 y M5

- Passkeys o WebAuthn como primer factor de step-up (hoy solo TOTP).
- Cifrado del secreto TOTP en reposo con la bóveda (hoy vive en la columna
  `mfa_secreto`; la base debe estar cifrada en disco hasta M5).
- Recuperación de contraseña y bloqueo por intentos fallidos.
- Reemplazar el contenedor de demostración por esta API (M2 y M3).

## Pruebas

```powershell
..\.venv\Scripts\python.exe pruebas_seguridad.py   # sin base ni red
..\.venv\Scripts\python.exe pruebas_api.py         # integración con PostgreSQL
```
