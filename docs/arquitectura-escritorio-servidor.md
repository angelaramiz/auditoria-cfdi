# Arquitectura: app de escritorio y backend desplegable

Decisión: **un solo backend en Python y un cliente de escritorio delgado**. El
mismo backend corre en el servidor de la empresa, en Render o en un VPS; la app
solo cambia la dirección del servidor en el primer arranque.

```
┌─────────────────────────┐       HTTPS / JSON        ┌──────────────────────────────┐
│ App de escritorio       │ ────────────────────────▶ │ Backend API (Python)         │
│ login, bandejas,        │ ◀──────────────────────── │ auth y permisos por empresa  │
│ reportes, preguntas     │   trabajos y avisos       │ ingesta, motor, cola         │
└─────────────────────────┘                           └──────────────┬───────────────┘
                                                                     │
                                                        ┌────────────▼──────────────┐
                                                        │ PostgreSQL + archivos     │
                                                        │ XML/PDF por empresa       │
                                                        └───────────────────────────┘
```

## Reglas de la casa

- **El cliente no calcula ni decide.** La app es vitrina: muestra, captura y
  pregunta. Toda regla fiscal, permiso y cálculo vive en el backend.
- **Mismo código en los tres modos.** Lo único que cambia son variables de
  entorno: base de datos, almacenamiento, destino del modelo de visión y llaves.
- **La llave privada de la e.firma y la CIEC viven cifradas en el servidor y
  nunca se descargan al escritorio.** La CIEC se captura en el servidor. La
  e.firma puede seleccionarse desde el escritorio para cargarla o reemplazarla
  (H5-F5) en memoria con el diálogo nativo de Electron (sin escribirla en
  disco, configuración ni almacenamiento local), y se envía sólo por HTTPS
  (HTTP únicamente local) con autorización de dos personas y validación previa
  del certificado, llave, contraseña, vigencia, tamaño y RFC de la empresa.
- **La empresa sale del token de sesión**, nunca de un dato que mande la app.
- **Lo sensible pide permiso aparte:** cambios de e.firma, CIEC, permisos o
  exportaciones masivas exigen segundo factor fresco y un token temporal de un
  solo uso; el transporte y los datos guardados usan criptografía híbrida
  post-cuántica. Detalle en [seguridad-pqc-mfa.md](seguridad-pqc-mfa.md).
- **Varias puertas, un mismo motor:** correo, API, webhooks, Excel, carpetas
  compartidas y la app entran por un contrato único de ingesta. Detalle en
  [canales-integraciones.md](canales-integraciones.md).

## Backend

| Pieza | Elección | Nota |
|---|---|---|
| API | FastAPI, rutas `/api/v1` con documentación OpenAPI | Reemplaza al `servidor.py` de demostración, que hoy usa datos en memoria |
| Base de datos | PostgreSQL con las migraciones y RLS ya existentes | Cada tabla nueva nace con `tenant_id` |
| Trabajos largos | Tabla `trabajos` y un proceso worker con la misma imagen | Bajar del SAT, OCR, conciliación y reportes no bloquean la app |
| Canales | Correo, API, webhooks, Excel, carpetas y Drive entran por el mismo cargador | Credenciales de cada canal en la bóveda, nunca en el escritorio |
| Archivos | Interfaz de almacenamiento: disco local cifrado o S3 compatible | Render no guarda archivos en su disco efímero |
| Sesión | Usuario y contraseña con hash fuerte; token de acceso corto y refresco; token temporal con MFA para operaciones sensibles | Guardado en el llavero del sistema operativo |
| Permisos | Administrador, fiscalista, auditor o CEO (solo lectura con detalle) | El auditor ve todo el detalle, no puede modificar |
| Bitácora | Registro de quién vio, subió o cambió qué y cuándo | Exportable para el cliente |

## App de escritorio

Recomendación: **Electron con React y TypeScript** si se quiere reutilizar lo
que el equipo ya sabe (HTML, CSS y JavaScript del panel). Alternativa más
liviana: **Flutter**. Tauri queda fuera porque su cascarón usa Rust.

| Opción | Ventaja | Costo |
|---|---|---|
| Electron | Se reutiliza el equipo y el código web; actualización automática madura | Aplicación pesada (más de 100 MB) |
| Flutter | Liviana, rápida, Windows, macOS y Linux | Un lenguaje nuevo, Dart |
| PySide6 | Mismo lenguaje del backend | Empaquetado pesado y UI más artesanal |

Qué debe tener la primera versión:

1. **Varias conexiones guardadas:** nombre, dirección del servidor y recuerdo de
   sesión. Útil para despachos que atienden a varios clientes.
2. **Inicio de sesión** y selección de empresa cuando el usuario tenga varias.
3. **Bandeja de excepciones y avisos** con filtros por responsable y gravedad.
4. **Detalle trazable:** de la línea del estado o del IVA a la factura, el
   concepto, el XML y la regla aplicada.
5. **Carga de archivos:** XML, ZIP, PDF, Excel o estado de cuenta bancario.
6. **Preguntas al fiscalista** y reportes descargables en Excel y PDF.
7. **Actualización automática firmada** y modo sin conexión solo de lectura
   sobre lo último consultado.

## Tres modos de despliegue, una sola imagen

| Modo | Dónde corre | Base de datos | Archivos | HTTPS | Ideal para |
|---|---|---|---|---|---|
| Empresa | Mini servidor o VM en la empresa, con Docker Compose | Contenedor PostgreSQL | Volumen cifrado | Proxy interno o VPN | Clientes con confidencialidad estricta |
| Render | Servicio web con la imagen Docker, worker y PostgreSQL gestionado | Gestionada | Disco persistente o S3 | Automático | Arrancar rápido sin administrador de sistemas |
| VPS | Docker Compose en un servidor propio | Contenedor o gestionada | Volumen cifrado con respaldo | Proxy con certificados automáticos | Control de costo, región y datos |

Notas por modo:

- **Render:** el disco del contenedor es efímero; usar disco persistente o
  almacenamiento S3 y un worker aparte. Evitar el plan gratuito por el apagado
  por inactividad. Revisar en qué región queda la información.
- **Empresa:** funciona sin internet público; el escritorio debe alcanzar la
  dirección del servidor en la red o por VPN. Entregar paquete de instalación,
  respaldo y actualización.
- **VPS:** hay que operar el sistema operativo, cortafuegos, parches y
  respaldos. Conviene un proxy con TLS automático y acceso solo por llave.

En los tres: `/salud` para vigilancia, respaldo nocturno cifrado de base y
archivos, y prueba de restauración antes de venderlo como respaldo.

## Lo que ya existe y lo que falta

| Pieza | Estado |
|---|---|
| Motor de auditoría, gating y pruebas | Hecho |
| PostgreSQL con tablas y RLS por empresa (migraciones 001 a 020) | Hecho |
| `Containerfile` y `compose.yaml` con base, API y worker | Hecho; TLS interno opcional en Compose |
| `engine/servidor.py` | Demostración histórica con datos en memoria y sin login; la API real es `engine/api.py` |
| `engine/api.py` | Hecho: FastAPI sobre PostgreSQL con identidad, MFA, autorizaciones, bitácora, facturas, canales, bóveda, IVA, banco, contabilidad y descarga SAT directa con e.firma (pendiente de validar con el SAT real) o simulada |
| Cola de trabajos, worker y almacenamiento de archivos | Hecho, con recuperación de trabajos atorados |
| App de escritorio | Hecho: bandeja, detalle, carga, excepciones y pantallas de SAT/PAC, IVA, banco y contabilidad (configuración y exportación incluidas) |
| Recetas de despliegue para los tres modos | Blueprint de Render, Compose con TLS y guía de VPS listos; faltan pruebas en Render y VPS reales |
| Conector SAT directo con e.firma | Implementado en código (`sat_directo.py`, `fiel.py`): descarga masiva v1.5, firma XMLDSig y consulta de estatus; probado con un SAT falso. Falta validarlo con un RFC y una e.firma reales |
| Fuente de verdad y evidencia | Hecho en código (`verdad.py`, `api_verdad.py`): expediente por factura con jerarquía de fuentes, veredictos, descarte de falsos positivos con motivo y resumen mensual; integrado al worker, al estatus SAT y a la conciliación bancaria. Faltan verificación criptográfica de sellos, pantalla de escritorio y cruce con IVA/contabilidad |
| Formatos propietarios de ERP y OCR de PDF bancario escaneado | Pendientes; la exportación actual es CSV/JSON documentada y el PDF bancario se lee solo con capa de texto y tabla de columnas |

## Orden propuesto

1. **API real mínima:** login, empresas y usuarios, listar facturas y
   hallazgos, subir archivos, trabajos. Empaquetada en Docker.
2. **Primer modo completo: servidor de la empresa** con el `compose.yaml`
   actual; después Render y VPS con la misma imagen.
3. **Escritorio v1:** login, bandeja, detalle trazable, carga de archivos y
   reportes.
4. **Operación:** respaldos, bitácora, actualización automática y multiempresa.
5. **Módulos de negocio:** conector SAT, libro de IVA, conciliación bancaria y
   estado de resultados con detalle.
