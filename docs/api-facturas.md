# API de facturas, excepciones y carga (M2)

Continúa [api-identidad.md](api-identidad.md). Todos los endpoints piden
`Authorization: Bearer <token>`; la empresa sale del token y RLS filtra el
resto. El cliente no calcula importes ni reglas.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `POST /api/v1/archivos` | administrador, fiscalista, capturista | Sube un archivo (multipart `archivo`) y crea un trabajo `pendiente`; devuelve 202 |
| `GET /api/v1/trabajos` | todos | Lista los últimos trabajos de la empresa (`estado`, `limite`) |
| `GET /api/v1/trabajos/{id}` | todos | Estado, progreso, resultado o error del trabajo |
| `POST /api/v1/trabajos/{id}/reintentar` | administrador, fiscalista, capturista | Vuelve a encolar un trabajo `fallido` |
| `GET /api/v1/facturas` | todos | Bandeja con última auditoría, cuenta, hallazgos y bloqueos abiertos (`estado`, `texto`, `limite`, `offset`) |
| `GET /api/v1/facturas/{uuid}` | todos | Detalle: factura, conceptos, seis puertas con hallazgos y trazabilidad de importación |
| `GET /api/v1/hallazgos` | todos | Hallazgos de la última auditoría de cada factura (`gravedad`, `estado`, `causante`) |
| `GET /api/v1/excepciones` | todos | Bloqueos y alertas de la última auditoría; por omisión `estado=abierto`; `estado=todos` los muestra todos |
| `PATCH /api/v1/excepciones/{id}` | administrador, fiscalista | Cambia estado (`abierto`, `en_revision`, `resuelto`, `aceptado`) y guarda nota |
| `GET /api/v1/archivos/limites` | todos | Tamaño máximo y formatos aceptados |

El auditor es solo lectura: puede consultar todo, pero no cargar ni modificar
excepciones. El capturista carga archivos y consulta; no modifica excepciones.

## Bandeja y ajuste manual vigente

`GET /api/v1/facturas` y `GET /api/v1/facturas/{uuid}` devuelven el resultado vigente: si hay un ajuste
manual vigente en `flujo_ajustes_manuales`, `estado_auditoria` (y `cuenta` cuando es clasificación) es el
valor manual y `fuente_estado`/`fuente_cuenta` indican `manual`; el resultado automático se conserva en
`estado_automatico`, `cuenta_automatica` y en `auditoria`. Cada factura trae `ajuste_manual` con motivo,
autor (`creado_por.email`) y fecha (`creado_en`).

Campos de M5 (bloqueos nuevos después de un LISTO manual):

| Campo | Significado |
|---|---|
| `cambio_despues_ajuste` | `true` si la auditoría automática actual tiene bloqueos que no estaban al crear el ajuste LISTO vigente |
| `bloqueos_nuevos_despues_ajuste` | Cuántos bloqueos nuevos o distintos aparecieron; se suman a `bloqueos_abiertos` aunque el estado vigente siga siendo LISTO manual |
| `bloqueos_nuevos_detalle` | Lista de esos bloqueos (gate, código, mensaje, esperado, encontrado) |
| `aviso_cambio_ajuste` | Texto para mostrar el aviso «Cambio después del ajuste»; `null` si no hay cambios |

`GET /api/v1/excepciones` y `/api/v1/hallazgos` marcan cada hallazgo con `factura_listo_manual`,
`factura_estado_efectivo`, `factura_estado_automatico` y `factura_fuente_estado`. Los endpoints de agente
(`/api/v1/agente/facturas` y `/api/v1/agente/facturas/{uuid}`) devuelven `estado_auditoria` efectivo,
`estado_automatico` y `fuente_estado`.

## Regreso a revisión por bloqueo posterior

Todo LISTO (automático o manual) que después reciba un bloqueo regresa a `EXCEPCION`. Campos de
`GET /api/v1/facturas` y del detalle:

| Campo | Significado |
|---|---|
| `regreso_revision` | Objeto con `origen` (`automatico` o `manual`), `desde`, `estado_anterior`, `bloqueos_detalle` y `aviso`; `null` si no está en revisión |
| `en_revision_por_bloqueo` | `true` cuando el estado efectivo es `EXCEPCION` por un bloqueo posterior a un LISTO |
| `regresada_en` | Fecha y hora en que regresó a revisión |
| `fuente_estado` | `manual`, `automatico`, `revision` o `sin_auditoria` |

Tras revisar, `POST /api/v1/paneles/control/facturas/{uuid}/ajustes` con `tipo=resultado`,
`valor=LISTO` y motivo cierra el regreso y respeta el LISTO con motivo. `GET /api/v1/facturas/{uuid}`
y los endpoints de control, monitoreo y agente aceptan el UUID con cualquier combinación de
mayúsculas/minúsculas y `urn:uuid:` sin cambiar el folio guardado. La lista de ajustes expone el
historial con `estado` (`reemplazado`/`anulado`) y el detalle de control incluye `regresos`.

## Flujo de carga y cola

```text
Escritorio / cliente
   │  POST /api/v1/archivos  (multipart)
   ▼
API guarda el archivo en <AUDITORIA_ARCHIVOS>/<empresa>/<trabajo>/<nombre>
   │  INSERT INTO trabajos (pendiente)
   ▼
Worker  python worker.py
   │  SELECT ... FOR UPDATE SKIP LOCKED   -> procesando
   │  cargador.cargar() -> ingesta.guardar_lote() + auditoría de 6 puertas
   ▼
trabajos.estado = terminado (resultado JSON)  ó  fallido (error)
   │
   ▼
GET /api/v1/facturas y /api/v1/excepciones ya muestran la evidencia
```

Cada importación guarda `importaciones` e `importacion_archivos`, actualiza la
factura por `(empresa, UUID)` y agrega una nueva foto en `auditorias` y
`hallazgos`. Reimportar el mismo XML no duplica la factura: deja otra foto de
auditoría, lo cual permite comparar corridas.

### Worker

- Corre en la misma imagen que la API con otro comando (`python worker.py`).
- En desarrollo: `$env:DATABASE_URL=...; python worker.py` o `--una` para un
  solo trabajo.
- El reclamo de la cola necesita un usuario de base con `BYPASSRLS` o el dueño
  de las tablas (en Docker Compose el usuario de `POSTGRES_USER`). El
  procesamiento de cada empresa sí usa `rol_app` con RLS fijado.

### Variables nuevas

| Variable | Uso | Omisión |
|---|---|---|
| `AUDITORIA_ARCHIVOS` | Carpeta raíz del almacén local | `datos/archivos` en la raíz del repo |
| `AUDITORIA_MAX_ARCHIVO_MB` | Tamaño máximo por archivo | `200` |

## App de escritorio

`escritorio/` es Electron + React + TypeScript (Vite). La app es vitrina:

- Guarda conexiones por servidor, empresa y correo; el token se cifra con el
  llavero del sistema cuando Electron lo permite.
- Login contra `/api/v1/sesiones`, bandeja con filtros y búsqueda, detalle
  trazable por factura, bandeja de excepciones con notas y cambio de estado, y
  carga de archivos con seguimiento de trabajos.
- No contiene reglas fiscales ni aritmética: todo lo que muestra viene del
  backend.

```powershell
cd escritorio
npm install
npm run dev      # Vite en 127.0.0.1:5173 + Electron
npm run build    # verifica TypeScript y genera dist/
npm start        # Electron con dist/ ya compilado
npm run e2e      # compila y corre pruebas E2E de Electron (requiere API y worker arriba)
```

La API debe escuchar en la dirección indicada en el login y permitir el origen
de Electron (`null` para archivos locales, o `http://localhost:5173` en
desarrollo); por omisión ya están permitidos.

## Pruebas

```powershell
..\.venv\Scripts\python.exe pruebas_m2.py
```


## Segunda revisión obligatoria y cierre

- `GET /api/v1/paneles/control/segunda-revision?anio=2026&mes=11` devuelve
  `total`, `con_segunda_revision`, `faltan`, `porcentaje` y `facturas`; con
  `solo_faltan=true` lista solo las pendientes. Cada factura trae
  `segunda_revision` (`id`, `origen`, `otorgado_por`, `otorgado_en`, `motivo`) y
  `motivo` de falta si aplica.
- `POST /api/v1/paneles/control/facturas/{uuid}/segunda-revision` con
  `{"motivo": "..."}` opcional registra el segundo LISTO. Solo sobre factura
  LISTO, sin bloqueo posterior sin revisar y con rol administrador o fiscalista.
- El cierre de mes (`POST /api/v1/contabilidad/periodos/{anio}/{mes}/cerrar`)
  responde 409 `segunda_revision_faltante` con `faltantes: [{uuid_cfdi, motivo}]`
  si alguna factura del periodo no tiene segunda revisión vigente o está en
  revisión. La comprobación ocurre en la misma transacción del cierre.
