# Módulo SAT/PAC (M6, primera rebanada)

Descarga los CFDI **emitidos** y **recibidos** de una empresa para un mes del
calendario, consulta el estatus de una factura y alimenta el mismo contrato
único de ingesta que usan el escritorio, el correo y la API de canales. Todo
queda por empresa con RLS de PostgreSQL, cola con reintentos y bitácora.

**Estado de esta rebanada:** la máquina de estados, la API, la cola, la
ingesta, el historial de estatus y las pruebas están hechos en código, pero
el proveedor incluido es un **PAC simulado** para desarrollo y pruebas. El
adaptador real del SAT (descarga masiva con e.firma o CIEC) todavía no está
implementado: hace falta un RFC de prueba con credenciales reales y validar
contra el SAT antes de usarlo en producción.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `POST /api/v1/sat/descargas` | administrador, fiscalista | Crea una solicitud de descarga de un mes (`tipo`: `emitidas` o `recibidas`, `anio`, `mes`) y encola su primer paso |
| `GET /api/v1/sat/descargas` | cualquier sesión de la empresa | Lista las solicitudes; filtros `estado`, `tipo`, `anio`, `mes`, `limite` (1 a 200, por omisión 50); incluye `pac_modo` |
| `GET /api/v1/sat/descargas/{id}` | cualquier sesión de la empresa | Detalle de una solicitud |
| `POST /api/v1/sat/descargas/{id}/reintentar` | administrador, fiscalista | Reinicia una solicitud en `error`, `rechazada` o `vencida` y la encola de nuevo |
| `POST /api/v1/sat/descargas/{id}/cancelar` | administrador, fiscalista | Marca `cancelada` una solicitud activa |
| `POST /api/v1/sat/estatus/{uuid_cfdi}` | administrador, fiscalista | Consulta el estatus del CFDI con el PAC, actualiza la factura local y guarda historial |
| `GET /api/v1/sat/estatus/{uuid_cfdi}` | cualquier sesión de la empresa | Estatus local de la factura y últimas 20 consultas de estatus |

Códigos de error:

| Código | Cuándo |
|---|---|
| `400` | Cuerpo o filtros inválidos, UUID de CFDI mal formado, error permanente del PAC en la consulta de estatus |
| `401` | Sin sesión |
| `403` | Rol sin permiso de escritura (auditor y capturista solo leen) |
| `404` | Solicitud o factura inexistente o de otra empresa (RLS) |
| `409` | Ya hay una descarga activa del mismo tipo y periodo; la solicitud no está en estado válido para reintentar o cancelar |
| `502` | El PAC devolvió una respuesta o un estatus de CFDI inválido |
| `503` | PAC no configurado (o modo no soportado), o falla transitoria al consultar estatus |

La empresa sale del RFC de la sesión. La API nunca devuelve secretos: las
credenciales reales, cuando exista el adaptador, viven cifradas en la bóveda
(`fiel`, `ciec`, `pac_llaves`) y no en estas tablas.

## Configuración del PAC

| Variable | Valor | Uso |
|---|---|---|
| `AUDITORIA_PAC_MODO` | vacío, `simulado` u otro | Sin definir: PAC no configurado. `simulado`: usa el PAC de pruebas. Cualquier otro valor se reporta como `no_soportado` y responde `503` |
| `AUDITORIA_PAC_SIMULADO_DIR` | ruta de carpeta | Obligatoria en modo `simulado` |
| `AUDITORIA_SAT_REVISION_SEGUNDOS` | entero 1 a 3600, por omisión `30` | Base de la espera exponencial entre consultas y reintentos |
| `AUDITORIA_SAT_MAX_REINTENTOS` | entero 1 a 50, por omisión `5` | Fallas transitorias consecutivas permitidas antes de pasar a `error` |
| `AUDITORIA_SAT_MAX_PAQUETE_MB` | entero 1 a 2048, por omisión `200` | Tamaño máximo descomprimido de un paquete ZIP |
| `AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE` | entero 1 a 100000, por omisión `5000` | Máximo de archivos dentro de un paquete ZIP |

`GET /api/v1/sat/descargas` informa el modo en `pac_modo`: `simulado`,
`no_configurado` o `no_soportado`. Sin un PAC listo, `POST /descargas` y
`POST /estatus/{uuid}` responden `503` con el motivo y no crean solicitudes.

## Solicitud de descarga y máquina de estados

Una solicitud cubre un solo mes calendario (`anio`, `mes`) y un sentido
(`emitidas` o `recibidas`). Solo puede haber una solicitud activa por empresa,
tipo y periodo; una solicitud terminada permite pedir el periodo otra vez y la
deduplicación evita duplicar facturas.

```
POST /descargas
      |
      v
  pendiente --(worker: solicitar_descarga)--> pendiente / en_proceso
                                                    |
                              (worker: consultar_solicitud, con espera)
                                                    |
                         +--------------------------+--------------------------+
                         v                          v                          v
                    en_proceso                 terminada                  rechazada / vencida
                  (vuelve a esperar)     descarga paquetes ZIP
                         |                          |
                         | paquete ok y faltan     +--> estado: terminada
                         | (se encola de inmediato)
                         v
                    en_proceso
                         |
        falla transitoria del PAC o del paquete
                         |
                         v
               sigue activa con reintentos_error + 1 y
               próxima revisión con espera exponencial
               (el trabajo queda fallido con el motivo visible)
                         |
            reintentos_error > máximo
                         v
                       error  --> POST /reintentar --> pendiente (nuevo intento)
```

- **Estados:** `pendiente`, `en_proceso`, `terminada`, `rechazada`, `vencida`,
  `error`, `cancelada`. Los cinco últimos son terminales salvo que se reintente
  desde la API cuando aplica (`error`, `rechazada`, `vencida`).
- **Cola:** cada paso es un trabajo en `trabajos` con `tipo: "sat_descarga"` y
  `origen: "sat"`, con `parametros: {"solicitud_id": "…"}`. El worker ejecuta
  un paso por trabajo. El barrido periódico del worker (`encolar_sat`) encola
  las solicitudes activas cuya `proxima_revision_en` ya venció, sin duplicar
  trabajos pendientes o en proceso.
- **Espera exponencial:** la base es `AUDITORIA_SAT_REVISION_SEGUNDOS`; el paso
  `n` espera `base × 2^(n-1)` con tope de una hora (3600 segundos). Aplica a la
  revisión de solicitudes en proceso y a los reintentos por falla.
- **Reintentos:** una falla transitoria (`ErrorPacReintentable`, paquete
  inválido, etc.) conserva la solicitud activa, suma `reintentos_error` y
  `intentos`, guarda `ultimo_error` y programa la próxima revisión. El trabajo
  de ese paso queda `fallido` con el motivo, para que sea visible en la cola.
  Cuando el PAC vuelve a responder bien, `reintentos_error` y `ultimo_error` se
  limpian; los trabajos fallidos anteriores quedan como historial. Si
  `reintentos_error` supera el máximo, la solicitud pasa a `error` con
  `terminado_en` y ya no se encola sola.
- **Reintento manual:** `POST /descargas/{id}/reintentar` acepta `error`,
  `rechazada` o `vencida`. Limpia `id_solicitud_pac`, `codigo`, `mensaje`,
  `intentos`, `reintentos_error`, `ultimo_error`, `paquetes_procesados`,
  `resumen` y `terminado_en`, deja la solicitud `pendiente` y encola un trabajo
  nuevo. En `pendiente` o `en_proceso` responde `409`; en `terminada` o
  `cancelada` también `409` (para repetir el periodo se crea una descarga
  nueva).
- **Cancelación:** `POST /descargas/{id}/cancelar` solo aplica a solicitudes
  activas. Las marca `cancelada` con `terminado_en`; un trabajo ya encolado
  que encuentre la solicitud cancelada termina sin tocar nada. No se llama al
  PAC para cancelar y los paquetes ya procesados antes de cancelar conservan
  sus trabajos de importación encolados.
- **Respuesta de una solicitud:**

```json
{
  "id": "…",
  "tipo": "recibidas",
  "anio": 2026,
  "mes": 11,
  "estado": "terminada",
  "id_solicitud_pac": "SIM-R2611-0001",
  "codigo": "SAT-TERMINADA",
  "mensaje": "12 CFDI en 3 paquete(s).",
  "intentos": 5,
  "reintentos_error": 0,
  "ultimo_error": null,
  "paquetes_procesados": ["SIM-R2611-0001-P001", "SIM-R2611-0001-P002", "SIM-R2611-0001-P003"],
  "resumen": {
    "paquetes": 3, "paquetes_totales": 3, "archivos": 12, "encolados": 12,
    "duplicados": 0, "ignorados": 0, "ignorados_detalle": []
  },
  "proxima_revision_en": null,
  "creado_por": "…",
  "creado_en": "2026-12-16T…",
  "actualizado_en": "2026-12-16T…",
  "terminado_en": "2026-12-16T…"
}
```

- `resumen` cuenta lo que pasó al entregar los paquetes al contrato único:
  `paquetes` procesados, `paquetes_totales` informados por el PAC, `archivos`
  XML encontrados, `encolados` XML nuevos que crearon trabajo de importación,
  `duplicados` XML que ya existían por su SHA-256 (en `trabajos` o
  `importacion_archivos`) e `ignorados` entradas del ZIP que no eran XML (se
  listan hasta 50 nombres en `ignorados_detalle`). No espera a que la
  auditoría termine: el resultado final de cada XML queda en los trabajos de
  importación, `importaciones`, `importacion_archivos` y `facturas`.
- `id_solicitud_pac` es el identificador del lado del PAC; en el simulado
  empieza con `SIM-…`. En una solicitud rechazada al pedirla puede ser `null`.

## Ingesta de los paquetes

Cada paquete se descarga como ZIP, se lee en memoria y se entrega al contrato
único (`contrato_ingesta.recibir_archivo`) con origen `sat` y contexto
`{"sat_solicitud_id": "…", "paquete": "…"}`:

- Solo se aceptan entradas `.xml`; se ignoran directorios, archivos de otro
  tipo y metadatos de macOS (`__MACOSX`, `._*`). Los nombres se reducen a su
  nombre base.
- Se aplican límites de seguridad: máximo de archivos y tamaño descomprimido
  (variables de la tabla anterior). Un ZIP que no sea válido o exceda límites
  se trata como fallo transitorio del paquete hasta agotar reintentos.
- Cada XML nuevo se guarda en el almacén de la empresa, se registra en la
  bitácora como `archivo_canal` y crea un trabajo de importación con
  `origen: "sat"`, igual que si hubiera llegado por escritorio, correo o API.
  Un XML repetido se registra como `archivo_canal_duplicado` y no crea trabajo.
- Los **complementos de pago (REP)** que vienen en los paquetes de recibidas se
  guardan en `complementos_pago` y `doctos_pago` al procesarse la importación,
  con los mismos controles que cualquier otro REP.
- Los XML mal formados o sin timbre no tumban la descarga: los trabajos de
  importación terminan y el rechazo queda con su motivo en
  `importacion_archivos` (estados `RECHAZADO` o `BLOQUEADO`).
- `paquetes_procesados` y `resumen` se guardan después de cada paquete. Si una
  descarga falla a mitad, el reintento se salta los paquetes ya procesados y
  no vuelve a encolarlos.

## Consulta de estatus de un CFDI

`POST /api/v1/sat/estatus/{uuid_cfdi}` busca la factura en la empresa (debe
existir; si no, `404`) y pide al PAC el estatus usando UUID, RFC emisor, RFC
receptor y total. Después:

- Actualiza `facturas.estatus_sat` con esta equivalencia:
  `vigente` → `vigente`, `cancelado` → `cancelada`, `no_encontrado` →
  `no_encontrada`. Los filtros actuales de IVA, contabilidad y conciliación
  bancaria excluyen `cancelada`; `no_encontrada` se conserva como estatus
  distinto para revisión manual.
- Inserta una fila en `sat_estatus_cfdi` con UUID, RFCs, total, estado,
  `estado_anterior`, código, mensaje, quién consultó y cuándo. El historial no
  se borra ni se sobreescribe; la respuesta de `GET /estatus/{uuid_cfdi}` lista
  las últimas 20 consultas de la más reciente a la más vieja.
- Registra `sat_estatus_consultado` en la bitácora.

```json
{
  "uuid_cfdi": "11111111-1111-1111-1111-111111111111",
  "estado": "cancelado",
  "estado_anterior": "vigente",
  "estatus_factura": "cancelada",
  "codigo": "SAT-CANCELADO",
  "mensaje": "El CFDI está cancelado.",
  "consulta_id": "…",
  "consultado_en": "2026-12-16T…"
}
```

`GET /api/v1/sat/estatus/{uuid_cfdi}` devuelve `uuid_cfdi`, `estatus_sat` y
`consultas` (cada una con `id`, `estado`, `estado_anterior`, `codigo`,
`mensaje`, `consultado_por` y `consultado_en`). También funciona sin PAC
configurado porque solo lee lo guardado.

## PAC simulado para desarrollo y pruebas

`PacSimulado` implementa el mismo contrato que usará el adaptador real:
`solicitar_descarga`, `consultar_solicitud`, `descargar_paquete` y
`consultar_estatus`. Se activa con:

```bash
AUDITORIA_PAC_MODO=simulado
AUDITORIA_PAC_SIMULADO_DIR=C:/ruta/a/pac_simulado
```

Estructura del directorio:

```
<pac_simulado>/
  NDI150203K21/
    emitidas/2026-11/*.xml
    recibidas/2026-11/*.xml
  GHA180912Q34/
    recibidas/2026-11/*.xml
  estatus.json                 # opcional
  _simulado_control.json       # opcional
  _simulado_estado.json        # lo crea el simulado; no editar a mano
```

- Para una solicitud de `RFC`, `tipo` y periodo `AAAA-MM`, el simulado toma
  los `.xml` de `<RFC>/<tipo>/<AAAA-MM>/` en orden de nombre. Si la carpeta no
  existe o está vacía, la solicitud termina con cero paquetes y el mensaje «La
  solicitud terminó sin CFDI en el periodo.».
- `estatus.json` es un objeto `UUID → "vigente" | "cancelado" | "no_encontrado"`
  o `UUID → {"estado", "codigo", "mensaje"}`. Un UUID ausente queda `vigente`.
- `_simulado_control.json` permite simular latencia, rechazos y fallas:

| Clave | Efecto |
|---|---|
| `consultas_en_proceso` | Número de consultas que responden `en_proceso` antes de `terminada` (1 por omisión) |
| `tamano_paquete` | XML por paquete ZIP (50 por omisión). Divide el lote en varios paquetes |
| `rechazar_solicitud` | `true` hace que `solicitar_descarga` responda `rechazada` |
| `rechazo_codigo`, `rechazo_mensaje` | Código y texto del rechazo (`SAT-403` y un mensaje por omisión) |
| `vencida` | `true` hace que la consulta responda `vencida` |
| `fallar_solicitar`, `fallar_consultar`, `fallar_paquetes`, `fallar_estatus` | Número acumulado de fallas transitorias que se consumen antes de responder bien; súbelo para provocar más fallas |

Ejemplo de flujo completo por API (con `TOKEN` de administrador o fiscalista
de la empresa y el PAC simulado configurado):

```bash
# 1. Pedir la descarga de recibidas de noviembre de 2026
curl -X POST http://127.0.0.1:8080/api/v1/sat/descargas \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"tipo":"recibidas","anio":2026,"mes":11}'

# 2. El worker avanza la solicitud; el barrido la reencola cuando vence la espera
curl "http://127.0.0.1:8080/api/v1/sat/descargas?tipo=recibidas&anio=2026&mes=11" \
  -H "Authorization: Bearer $TOKEN"

# 3. Al terminar, los XML quedan como trabajos de importación y facturas
curl "http://127.0.0.1:8080/api/v1/trabajos?limite=50" -H "Authorization: Bearer $TOKEN"

# 4. Consultar el estatus de una factura descargada
curl -X POST http://127.0.0.1:8080/api/v1/sat/estatus/11111111-1111-1111-1111-111111111111 \
  -H "Authorization: Bearer $TOKEN"

# 5. Reintentar una solicitud con error o cancelar una activa
curl -X POST http://127.0.0.1:8080/api/v1/sat/descargas/$SOLICITUD_ID/reintentar \
  -H "Authorization: Bearer $TOKEN"
curl -X POST http://127.0.0.1:8080/api/v1/sat/descargas/$SOLICITUD_ID/cancelar \
  -H "Authorization: Bearer $TOKEN"
```

## Bitácora

| Evento | Cuándo |
|---|---|
| `sat_descarga_solicitada` | La API crea la solicitud y encola su primer paso |
| `sat_descarga_actualizada` | El worker registra hitos: `solicitud_creada`, paso a `en_proceso`, `terminada` (con resumen o `sin_cfdi`), `rechazada`, `vencida`, `reintento` (con número y próxima revisión) y `error` |
| `sat_descarga_reintentada` | La API reinicia una solicitud desde `error`, `rechazada` o `vencida` |
| `sat_descarga_cancelada` | La API cancela una solicitud activa |
| `sat_estatus_consultado` | La API guarda el resultado de una consulta de estatus |
| `archivo_canal` / `archivo_canal_duplicado` | El contrato único registra cada XML entregado por el PAC |

Las consultas repetidas que solo responden `en_proceso` sin cambiar de estado
no generan un evento por cada sondeo: el avance queda en la solicitud
(`intentos`, `proxima_revision_en`, `actualizado_en`). La cadena firmada de la
bitácora se verifica con `GET /api/v1/bitacora/verificar`.

## Base de datos

Migración `db/migraciones/017_sat_pac.sql`:

- `sat_solicitudes`: solicitud por empresa, tipo, año, mes, estado, id del PAC,
  código/mensaje, `intentos`, `reintentos_error`, `ultimo_error`,
  `paquetes_procesados` (jsonb), `resumen` (jsonb), `proxima_revision_en`,
  `creado_por`, fechas. Índice único parcial para una sola solicitud activa
  por empresa, tipo y periodo; índice único por `(tenant_id, id_solicitud_pac)`;
  RLS forzado por empresa.
- `sat_estatus_cfdi`: historial de consultas de estatus por factura, con RFCs,
  total, estado, `estado_anterior`, código, mensaje, autor y fecha; RLS forzado
  por empresa.

## Limitaciones de esta rebanada

- **Sin adaptador real del SAT/PAC.** No hay llamadas SOAP/HTTP al SAT ni al
  PAC, no se firman solicitudes con e.firma ni se usa CIEC o llaves del PAC
  aunque estén en la bóveda. El PAC simulado sirve XML locales y un estatus de
  archivo JSON; no sustituye una prueba contra el SAT ni valida sellos.
- **Sin pantalla de escritorio ni descarga automática mensual.** Las descargas
  se piden por API; no hay cron que solicite cada mes ni pantalla SAT en la app
  Electron. El worker sí reencola las solicitudes activas cuando vencen.
- **Solo por mes calendario y sentido.** No hay descargas por día o rango, de
  retenciones, de folios ni de «relacionados» por separado. Lo que el PAC
  entregue como `recibidas` se ingiere completo; los REP se guardan en sus
  tablas al importarse.
- **Cancelación local.** Cancelar no cancela ante el SAT/PAC; los paquetes ya
  procesados antes de cancelar dejan sus trabajos de importación encolados y
  esos trabajos siguen su curso.
- **Reintento manual desde cero.** Reiniciar una solicitud pide un nuevo
  identificador al PAC y vuelve a recorrer los paquetes; la deduplicación evita
  duplicar facturas, pero los XML ya descargados se vuelven a entregar al
  contrato y cuentan como `duplicados`.
- **Trabajos atorados.** Si el worker muere con un trabajo en `procesando`, no
  hay recuperación automática de trabajos huérfanos en esta rebanada: la
  solicitud no se reencola sola mientras exista ese trabajo activo.
- **Estatus solo de facturas locales.** La consulta de estatus exige que el
  UUID ya exista en las facturas de la empresa; no consulta UUID ajenos no
  descargados. `no_encontrada` no se excluye de los filtros de IVA o
  contabilidad (solo `cancelada`), así que conviene revisarla a mano.
- **Sin bloqueo optimista en estatus.** Dos consultas simultáneas pueden
  guardar dos filas de historial; la última actualiza `estatus_sat`, ambas
  quedan registradas.
- **Resumen inmediato.** `resumen.encolados` cuenta XML aceptados por el
  contrato único, no facturas ya auditadas; el resultado de cada XML aparece
  después en sus trabajos de importación e importaciones.

## Pruebas

`python engine/pruebas_sat.py` (con PostgreSQL levantado y `DATABASE_URL` o
`.env` con `POSTGRES_PASSWORD`). Cubre:

- **Unidad:** validación de solicitudes, espera exponencial, lectura segura de
  ZIP (solo XML, metadatos ignorados, límites de archivos y tamaño), fábrica
  del PAC, PAC simulado con paquetes múltiples, periodo vacío, rechazo,
  vencida, fallas transitorias agotables y consulta de estatus.
- **Integración:** descarga completa de recibidas de GHA con 12 XML en 3
  paquetes (10 facturas, 2 REP con `doctos_pago`), descarga de emitidas de NDI
  con XML mal formado y sin timbre rechazados con motivo visible, segunda
  descarga del mismo periodo con 9 duplicados y sin nuevas facturas, periodo
  vacío, reintentos con espera exponencial y trabajos fallidos visibles,
  agotamiento de reintentos y reintento manual, rechazo del PAC, cancelación,
  consulta de estatus con historial y cambio de `estatus_sat`, permisos por
  rol, aislamiento entre empresas, modo de PAC no configurado y verificación de
  la cadena firmada de la bitácora.
