# Actualización OTA del escritorio

Botón **Actualización OTA** de las apps de escritorio **Auditoría CFDI** y
**Contabilidad CFDI** (versión `0.6.9`, backend `0.37.0`). La app consulta el
canal del servidor, descarga el instalador o portable publicado en GitHub
Releases, verifica su SHA-256 y aplica la actualización sin reinstalar a mano.

```mermaid
flowchart LR
  W[Publicación local<br/>npm run empaquetar + script] -->|publica con gh| R[GitHub Release<br/>ota-escritorio.json + 4 .exe]
  A[Backend /api/v1/escritorio/actualizacion] -->|lee y cachea 60 s| R
  D[Escritorio · botón OTA] -->|consulta al arrancar, al enfocar y cada 60 s| A
  D -->|descarga HTTPS| R
  D -->|verifica tamaño y SHA-256| V[Archivo verificado]
  V -->|NSIS /S o reemplazo del portable| N[App actualizada y relanzada]
```

## Qué ve el usuario

- **Botón OTA en el login y dentro de la tarjeta Cuenta y sesión de la barra
  lateral** (también accesible con el menú contraído). Muestra el estado:
  `Buscando actualización…`, `Al día · v0.6.9`,
  `Nueva versión 0.6.9 disponible`, `Descargando…`, `Aplicando…` o
  `No se pudo revisar`.
- **Detección automática:** al abrir la app, al recuperar foco o volver a la
  pestaña, y cada 60 segundos. Cuando hay una release nueva, el botón se marca
  con un punto dorado y el texto de la versión disponible.
- **Instalación con confirmación:** al pulsar el botón se abre el modal
  **Actualización OTA** con las notas, el tamaño y el botón **Instalar y
  reiniciar**. El modal se dibuja sobre toda la ventana (también en el login,
  sin quedar recortado por la tarjeta de inicio de sesión) y se adapta al ancho
  y alto disponibles, con desplazamiento interno si la ventana es baja. La app
  no se cierra hasta que la descarga y la verificación
  terminan bien y el asistente de instalación confirma que ya está listo. Al
  volver a abrirse hay que iniciar sesión de nuevo; los datos no se pierden.
- **Errores claros:** si el servidor no responde, si el archivo cambia de
  tamaño, si el SHA-256 no coincide o si el archivo no está publicado, el modal
  explica el motivo y permite **Reintentar**. Un archivo parcial nunca se
  ejecuta y se borra al fallar. Si el instalador falla después de cerrar la
  app, el asistente vuelve a abrir la versión anterior y deja el motivo en la
  bitácora local.

## Seguridad

- Solo se aceptan instaladores HTTPS de la ruta exacta
  `github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v<versión>/<archivo>.exe`;
  las redirecciones solo pueden ir a `github.com`, `objects.githubusercontent.com`
  o `release-assets.githubusercontent.com`. En pruebas locales de desarrollo se
  permite HTTP únicamente en `127.0.0.1`/`localhost`; una app empaquetada ignora
  esa bandera y siempre consulta su servidor oficial.
- El manifiesto declara `nombre`, `url`, `tamano` y `sha256`; Electron comprueba
  el tamaño y el SHA-256 antes de continuar, y el asistente vuelve a calcular el
  SHA-256 justo antes de ejecutar o copiar el archivo. La descarga tiene un tope
  de 512 MB y un tiempo máximo para evitar archivos gigantes o descargas colgadas.
- El instalador NSIS se ejecuta en modo silencioso (`/S`) después de que la app
  se cierra, y luego se relanza el ejecutable actualizado. La instalación es
  por usuario (`perMachine: false`), así que no pide permisos de administrador.
- En el portable se descarga el `.exe` portable nuevo y se reemplaza el archivo
  original cuando la app ya se cerró.
- La instalación usa una sola instancia de la app, una carpeta temporal única
  por descarga y un asistente estático de PowerShell que recibe las rutas por
  variables de entorno (sin interpolar nombres en el código). Su bitácora está
  en `%APPDATA%/<producto>/ota/ota-instalacion.log` (según
  `app.getPath("userData")`).
- Las apps aún no están firmadas con un certificado de código; Windows puede
  mostrar advertencia de editor desconocido al ejecutar un instalador descargado
  manualmente. La firma de código sigue pendiente.

## Canal de actualización

`GET /api/v1/escritorio/actualizacion?producto=auditoria|contabilidad&version=0.6.9&plataforma=win32`

Es público, de solo lectura y no requiere sesión. Ejemplo de respuesta cuando
hay versión nueva:

```json
{
  "producto": "auditoria",
  "version_actual": "0.6.8",
  "version_disponible": "0.6.9",
  "hay_actualizacion": true,
  "notas": "Para la conciliación manual: nueva mesa con el buscador del estado de cuenta junto a las facturas y complementos de pago (REP)...",
  "publicado_en": "2026-12-22T11:08:03Z",
  "instalador": {
    "nombre": "Auditoria-CFDI-Setup-0.6.9.exe",
    "url": "https://github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v0.6.9/Auditoria-CFDI-Setup-0.6.9.exe",
    "tamano": 88091140,
    "sha256": "<64 caracteres hexadecimales>"
  },
  "portable": {
    "nombre": "Auditoria-CFDI-Portable-0.6.9.exe",
    "url": "https://github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v0.6.9/Auditoria-CFDI-Portable-0.6.9.exe",
    "tamano": 80494257,
    "sha256": "<64 caracteres hexadecimales>"
  }
}
```

- Si la versión publicada es igual o menor que la instalada, responde
  `hay_actualizacion: false` y no devuelve instaladores.
- El backend lee el manifiesto de
  `https://github.com/angelaramiz/auditoria-cfdi/releases/download/canal-ota/ota-escritorio.json`,
  una release estable `canal-ota` que el script de publicación actualiza al
  final con la versión más reciente, con caché de 60 segundos. Se puede cambiar
  con la variable `AUDITORIA_OTA_MANIFEST_URL` (útil para pruebas o para un
  canal propio).
- Producto desconocido o plataforma distinta de Windows responde `404`; si
  GitHub falla, `503` con un mensaje claro.

## Cómo se publica una versión nueva

La publicación es local, con el CLI gratuito `gh` (`gh auth login`) y el
repositorio público; no usa GitHub Actions, minutos de CI, runners ni funciones
de pago de GitHub. La release `escritorio-v0.5.2` se publicó a mano porque
Actions estaba bloqueado por facturación; el workflow se retiró.

1. Sube la versión del escritorio en `escritorio/package.json` y
   `package-lock.json`:
   ```bash
   cd escritorio
   npm version 0.6.9 --no-git-tag-version
   ```
2. Haz commit y push a `master`. Render despliega el backend de la misma rama;
   no hay Actions que empaqueten ni publiquen.
3. En el equipo que publica, ejecuta las pruebas y empaqueta:
   ```powershell
   cd escritorio
   npm ci
   npm run typecheck
   npm run test:ota
   npm run test:seguridad
   npm run empaquetar
   ```
4. Genera el manifiesto con los tamaños y SHA-256 reales:
   ```powershell
   $env:OTA_BASE_URL = "https://github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v0.6.9"
   $env:OTA_NOTAS = "Resumen de la actualización"
   node scripts/generar_ota_manifest.cjs
   ```
5. Revisa el plan sin crear ni subir nada:
   ```powershell
   pwsh -File scripts/publicar_ota_escritorio.ps1 -Config ota.config.json -Simular
   ```
6. Publica:
   ```powershell
   pwsh -File scripts/publicar_ota_escritorio.ps1 -Config ota.config.json
   ```
   El script valida el manifiesto contra los cuatro ejecutables (nombre, URL,
   tamaño y SHA-256), crea la release `escritorio-v<versión>` con los
   ejecutables y el manifiesto, comprueba los tamaños publicados, actualiza
   `canal-ota` al final y descarga el manifiesto del canal para comparar su
   SHA-256. Si la verificación de la release falla, intenta borrar la release
   incompleta y no toca el canal. Se niega a usar un repositorio privado o una
   release que ya exista.
7. Verifica Render (`/salud` en `0.37.0` o superior) y que el endpoint OTA
   devuelva `hay_actualizacion: true` para la versión anterior y `false` para
   la nueva. Los escritorios abiertos muestran la versión nueva en menos de un
   minuto (o al volver a enfocar la ventana).

- Si la release de esa versión ya existe, el script aborta: las releases son
  inmutables. Para publicar otro cambio del escritorio hay que subir la versión;
  si solo se cambia código sin cambiar la versión, no se publica release OTA.
- La configuración de publicación vive en `escritorio/ota.config.json`
  (repositorio, patrones de los cuatro ejecutables y manifiesto). El repo debe
  seguir público para que las apps descarguen sin token y las Releases sigan
  siendo gratuitas; si se vuelve privado, hay que publicar los artefactos en un
  hosting HTTPS propio.

## Pruebas

- `python engine/pruebas_ota.py`: comparación de versiones, validación del
  manifiesto (HTTPS, SHA-256, tamaño, nombres), caché, single-flight y endpoint
  real.
- `npm run test:ota` en `escritorio/`: pruebas unitarias de URLs oficiales,
  redirecciones, artefactos y versiones.
- `npm run test:seguridad` en `escritorio/`: pruebas unitarias de la lista
  blanca de enlaces externos (`openExternal`, ventana de passkey y
  `abrir-navegador`), el rechazo de `file://`, `javascript:`, credenciales en
  la URL y orígenes ajenos, y la resolución segura de archivos del origen
  propio `app://<producto>`.
- `npx playwright test e2e/ota.spec.ts` en `escritorio/`: Electron real con un
  servidor OTA simulado; comprueba la detección automática, el modal (que cubra
  toda la ventana y quepa en ella sin recortes), la descarga con progreso, la
  verificación SHA-256, el rechazo de un archivo alterado y el reintento.
- `npm run e2e` en `escritorio/`: incluye las dos pruebas OTA además de las de
  Auditoría y Contabilidad.
- El simulador de descarga solo se activa en una app sin empaquetar con
  `AUDITORIA_E2E=1` y `AUDITORIA_E2E_OTA_SIMULAR_INSTALACION=1`; una app
  empaquetada ignora esas banderas y aplica la instalación real.
- Prueba manual recomendada antes de anunciar una versión: instalar la versión
  anterior en una carpeta temporal, abrirla contra producción, pulsar
  **Actualización OTA → Instalar y reiniciar** y confirmar que la app vuelve a
  abrirse con la versión nueva.

## Límites conocidos

- Solo Windows x64 por ahora; la API responde `404` para otras plataformas.
- Los binarios no tienen firma de código ni icono propio.
- Si el equipo está apagado o la app cerrada, la actualización se detecta y
  aplica la próxima vez que se abra.
- La app no fuerza la instalación sin confirmación del usuario para no cerrar
  una carga de archivos o una edición a medias.
- La publicación es local con `gh` autenticado; no hay Actions que empaqueten o
  publiquen solos. El repositorio debe seguir público para descargar Releases
  sin token y sin costo; si se vuelve privado, hay que publicar los artefactos
  en un hosting HTTPS propio.
