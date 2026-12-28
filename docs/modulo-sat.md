# Módulo SAT de descarga masiva (M6)

Descarga los CFDI **emitidos** y **recibidos** de una empresa para un mes del
calendario, consulta el estatus de una factura y alimenta el mismo contrato
único de ingesta que usan el escritorio, el correo y la API de canales. Todo
queda por empresa con RLS de PostgreSQL, cola con reintentos y bitácora.

**Estado de esta rebanada:** la máquina de estados, la API, la cola, la
ingesta, el historial de estatus y las pruebas están hechos en código. La
descarga masiva directa del SAT con la e.firma del contribuyente está
implementada en `engine/sat_directo.py` (modo `AUDITORIA_PAC_MODO=sat`) y se
probó contra un SAT falso que valida las firmas XMLDSig; falta validarla con un
RFC y una e.firma reales antes de usarla en producción. El **PAC simulado**
sigue disponible para desarrollo y pruebas sin credenciales.

La descarga de facturas no requiere un PAC de timbrado: el SAT ofrece la
descarga masiva directo con la e.firma del RFC. El nombre histórico `pac.py` y
la variable `AUDITORIA_PAC_MODO` se conservan por compatibilidad.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `POST /api/v1/sat/descargas` | administrador, fiscalista | Crea una solicitud de descarga de un mes (`tipo`: `emitidas` o `recibidas`, `anio`, `mes`) y encola su primer paso |
| `GET /api/v1/sat/descargas` | cualquier sesión de la empresa | Lista las solicitudes; filtros `estado`, `tipo`, `anio`, `mes`, `limite` (1 a 200, por omisión 50); incluye `pac_modo` |
| `GET /api/v1/sat/descargas/{id}` | cualquier sesión de la empresa | Detalle de una solicitud |
| `POST /api/v1/sat/descargas/{id}/reintentar` | administrador, fiscalista | Reinicia una solicitud en `error`, `rechazada` o `vencida` y la encola de nuevo |
| `POST /api/v1/sat/descargas/{id}/cancelar` | administrador, fiscalista | Marca `cancelada` una solicitud activa |
| `GET /api/v1/sat/programacion` | cualquier sesión de la empresa | Devuelve la programación de la descarga automática mensual (guardada o por defecto) |
| `PUT /api/v1/sat/programacion` | administrador, fiscalista | Guarda `activa`, `dia_mes` (1 a 28) y `hora` (`HH:MM`) de la descarga automática mensual |
| `POST /api/v1/sat/estatus/{uuid_cfdi}` | administrador, fiscalista | Consulta el estatus del CFDI con el SAT (o proveedor simulado), actualiza la factura local y guarda historial |
| `GET /api/v1/sat/estatus/{uuid_cfdi}` | cualquier sesión de la empresa | Estatus local de la factura y últimas 20 consultas de estatus |

Códigos de error:

| Código | Cuándo |
|---|---|
| `400` | Cuerpo o filtros inválidos, UUID de CFDI mal formado, error permanente del SAT o de la consulta de estatus |
| `401` | Sin sesión |
| `403` | Rol sin permiso de escritura (auditor y capturista solo leen) |
| `404` | Solicitud o factura inexistente o de otra empresa (RLS) |
| `409` | Ya hay una descarga activa del mismo tipo y periodo; la solicitud no está en estado válido para reintentar o cancelar |
| `502` | El proveedor devolvió una respuesta o un estatus de CFDI inválido |
| `503` | Descarga no configurada, falta la e.firma en la bóveda (modo `sat`), o falla transitoria al consultar estatus |

La empresa sale del RFC de la sesión. La API nunca devuelve secretos: la
e.firma del modo `sat` vive cifrada en la bóveda (`fiel`) y no en estas tablas.

## Configuración de la descarga

| Variable | Valor | Uso |
|---|---|---|
| `AUDITORIA_PAC_MODO` | vacío, `simulado`, `sat` u otro | Sin definir: descarga no configurada. `simulado`: PAC de pruebas. `sat`: descarga masiva directa del SAT con la e.firma de la bóveda. Cualquier otro valor se reporta como `no_soportado` y responde `503` |
| `AUDITORIA_PAC_SIMULADO_DIR` | ruta de carpeta | Obligatoria en modo `simulado` |
| `AUDITORIA_SAT_TIMEOUT` | segundos, por omisión `30` | Timeout de cada llamada HTTP al SAT en modo `sat` |
| `AUDITORIA_SAT_VERIFICAR_TLS` | `1`/`0`, por omisión `1` | Verificación TLS de los servicios del SAT; no la desactives en producción |
| `AUDITORIA_SAT_REVISION_SEGUNDOS` | entero 1 a 3600, por omisión `30` | Base de la espera exponencial entre consultas y reintentos |
| `AUDITORIA_SAT_MAX_REINTENTOS` | entero 1 a 50, por omisión `5` | Fallas transitorias consecutivas permitidas antes de pasar a `error` |
| `AUDITORIA_SAT_MAX_PAQUETE_MB` | entero 1 a 2048, por omisión `200` | Tamaño máximo descomprimido de un paquete ZIP |
| `AUDITORIA_SAT_MAX_ARCHIVOS_PAQUETE` | entero 1 a 100000, por omisión `5000` | Máximo de archivos dentro de un paquete ZIP |
| `AUDITORIA_SAT_ZONA` | zona horaria, por omisión `America/Mexico_City` | Zona para interpretar el día y la hora de la descarga automática mensual |
| `AUDITORIA_TRABAJO_TIMEOUT_SEGUNDOS` | entero 1 a 86400, por omisión `900` | Segundos con los que se considera atorado un trabajo en `procesando` |
| `AUDITORIA_TRABAJO_MAX_INTENTOS` | entero 1 a 50, por omisión `3` | Intentos máximos antes de marcar `fallido` un trabajo atorado |

`GET /api/v1/sat/descargas` informa el modo en `pac_modo`: `simulado`, `sat`,
`no_configurado` o `no_soportado`. Sin descarga lista, `POST /descargas` y
`POST /estatus/{uuid}` responden `503` con el motivo y no crean solicitudes.

## Descarga directa del SAT con e.firma (modo `sat`)

Implementada en `engine/sat_directo.py` y `engine/fiel.py`. No usa un PAC de
timbrado: habla con los servicios web de Descarga Masiva v1.5 del SAT usando
la e.firma del contribuyente.

| Servicio | URL | Uso |
|---|---|---|
| Autenticación | `.../Autenticacion/Autenticacion.svc` | WS-Security con Timestamp, certificado y firma RSA-SHA1; devuelve un token de ~5 minutos que se manda como `Authorization: WRAP access_token="…"` |
| Solicitud | `.../SolicitaDescargaService.svc` | `SolicitaDescargaEmitidos` o `SolicitaDescargaRecibidos` para el mes completo (día 1 00:00:00 al último día 23:59:59), `TipoSolicitud=CFDI`, `EstadoComprobante=Vigente` |
| Verificación | `.../VerificaSolicitudDescargaService.svc` | Consulta `EstadoSolicitud` (1 aceptada, 2 en proceso, 3 terminada, 4 error, 5 rechazada, 6 vencida) y los `IdsPaquetes` |
| Descarga | `cfdidescargamasiva.clouda.sat.gob.mx/DescargaMasivaService.svc` | Baja cada paquete en base64 y lo devuelve como ZIP en memoria |
| Estatus CFDI | `consultaqr.facturaelectronica.sat.gob.mx/ConsultaCFDIService.svc` | Servicio público de consulta con la expresión `?re=…&rr=…&tt=…&id=…`; devuelve vigente, cancelado o no encontrado |

Cada sobre SOAP de solicitud, verificación y descarga va firmado con XMLDSig
(RSA-SHA1, SHA-1, canonicalización C14N con transformada enveloped-signature) y
el certificado de la e.firma en `KeyInfo`. La autenticación firma el `Timestamp`
con C14N exclusiva. Los códigos de rechazo del SAT (`5002`, `5003`, `5005`,
`5012`, …) se guardan tal cual en la solicitud; `5004` (sin información)
termina la descarga con cero paquetes; `404` y los HTTP 5xx, 429, timeouts y
errores de red son reintentables con la espera exponencial existente. Si el
SAT responde `401`/`403` con token, se renueva el token y se reintenta una vez.

### Cargar la e.firma en la bóveda

La bóveda guarda un solo secreto tipo `fiel` por empresa. Su contenido es un
JSON en bytes (se guarda cifrado en sobre híbrido) con:

```json
{
  "version": 1,
  "rfc": "GHA180912Q34",
  "cer_base64": "<bytes del archivo .cer en base64>",
  "key_base64": "<bytes del archivo .key cifrado en base64>",
  "password": "<contraseña de la llave .key>"
}
```

Se sube con `PUT /api/v1/boveda/fiel` desde la pantalla **Bóveda e.firma** de
las dos apps de escritorio (H5-F5): una persona administradora o fiscalista
solicita con su MFA, otra administradora distinta aprueba con su MFA y la
autorización temporal `X-Autorizacion` de la acción `fiel:reemplazar` queda
atada a la huella SHA-256 de los archivos `.cer` y `.key`. El servidor valida
pareja, contraseña, vigencia, tamaño y RFC de la empresa antes de cifrar y
guardar; el RFC se lee del campo 2.5.4.45 en formato SAT (lo anterior a `/`) y
2.5.4.5 sólo se usa si contiene un RFC completo; un certificado sin RFC se
rechaza aunque se indique uno. `fiel.cargar_fiel(...)` y
`fiel.cargar_fiel_boveda(tenant_id)` siguen siendo la validación de referencia.
Nunca se registra la contraseña ni la llave en bitácora. La ruta de soporte técnico para e.firma conserva su carga
sin segundo aprobador como excepción documentada en
[seguridad-pqc-mfa.md](seguridad-pqc-mfa.md).

Para activar el modo real:

```bash
AUDITORIA_PAC_MODO=sat
# opcionales: AUDITORIA_SAT_TIMEOUT=30 y AUDITORIA_SAT_VERIFICAR_TLS=1
```

La e.firma se sube una vez por empresa desde el escritorio o con
`scripts/cargar_fiel.py` (pide la contraseña de la llave por consola y usa
`AUDITORIA_SESION` y `AUDITORIA_AUTORIZACION` del entorno); el script valida
la pareja `.cer/.key` y la vigencia antes de enviarla por
`PUT /api/v1/boveda/fiel` y también acepta `--solo-validar`.

Sin e.firma en la bóveda, `POST /api/v1/sat/descargas` y
`POST /api/v1/sat/estatus/{uuid}` responden `503` con la explicación. La
descarga automática mensual en modo `sat` solo encola empresas que tienen
e.firma guardada. El worker lee la e.firma de la bóveda en cada paso y no la
manda a la API ni al escritorio.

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
  "origen": "manual",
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
- `origen` es `manual` cuando la pidió una persona por la API y `programada`
  cuando la creó el barrido de la descarga automática mensual. El detalle de la
  programación y de los trabajos atorados está en las dos secciones siguientes.

## Descarga automática mensual

Cada empresa puede programar que el worker pida automáticamente el mes anterior
completo, tanto `emitidas` como `recibidas`, con día y hora local. La
programación se guarda por empresa en `sat_programacion`; sin fila guardada
rige la de defecto: inactiva, día 1 a las 08:00.

`GET /api/v1/sat/programacion` (cualquier sesión):

```json
{
  "programacion": {
    "activa": true,
    "dia_mes": 1,
    "hora": "08:00",
    "zona_horaria": "America/Mexico_City",
    "origen": "guardado",
    "actualizado_en": "2026-12-16T…",
    "proxima_ejecucion": "2027-01-01T08:00:00-06:00"
  },
  "pac_modo": "simulado"
}
```

`PUT /api/v1/sat/programacion` con `{"activa": true, "dia_mes": 1, "hora": "08:00"}`
(administrador o fiscalista). `dia_mes` va de 1 a 28 para que exista en todos
los meses; `hora` es `HH:MM` de 24 horas. Si está inactiva,
`proxima_ejecucion` es `null`. Con la programación activa, al llegar el día y
la hora (hora local de `zona_horaria`), el barrido del worker crea las
solicitudes del mes calendario anterior. `GET` y `PUT` devuelven además
`pac_modo` para saber si el PAC está listo.

- **Cuándo toca:** el barrido compara la fecha y hora local actuales con la
  fecha programada de ese mes; si ya pasó, el periodo objetivo es el mes
  calendario anterior. Si el worker estaba apagado el día programado, al
  volver retoma la descarga pendiente de ese mes.
- **Sin duplicados:** no crea solicitud si ya existe cualquier solicitud de esa
  empresa, tipo y periodo (manual o programada), y un índice único parcial
  impide dos programadas del mismo periodo aunque haya dos workers. Volver a
  programar el mismo mes no repite la descarga.
- **PAC no configurado:** si no hay PAC listo (`AUDITORIA_PAC_MODO` vacío o no
  soportado), el barrido no crea solicitudes programadas; se crearán cuando el
  PAC esté configurado y el barrido vuelva a pasar.
- **Reintentos:** cada solicitud programada sigue la misma máquina de estados
  y reintentos que una manual. Si una programada queda en `error`, `rechazada`
  o `vencida`, no se vuelve a crear otra del mismo periodo; se reintenta o
  corrige desde la API con `POST /descargas/{id}/reintentar`.
- **Pausa:** `PUT` con `activa: false` detiene las creaciones futuras; las
  solicitudes ya creadas siguen su curso.

## Recuperación de trabajos atorados

Si el worker muere con un trabajo en `procesando`, el barrido periódico lo
recupera:

- Un trabajo que lleva más de `AUDITORIA_TRABAJO_TIMEOUT_SEGUNDOS` (900 por
  omisión) en `procesando` vuelve a `pendiente` con `iniciado_en: null`,
  `progreso: 0` y la nota `Recuperado tras interrupción del worker.` en su
  `error`; otro worker lo reclama y lo termina. Aplica a trabajos de
  importación, correo y `sat_descarga`.
- Si el trabajo ya alcanzó `AUDITORIA_TRABAJO_MAX_INTENTOS` (3 por omisión),
  pasa a `fallido` con el error `Trabajo abandonado: superó N intento(s) sin
  terminar.` y queda visible para reintento manual. Un trabajo recién iniciado
  no se toca.
- Si el trabajo abandonado era `sat_descarga`, la solicitud sigue activa y el
  siguiente barrido encola un paso nuevo, salvo que ya esté en estado terminal.
- Cada recuperación y cada abandono deja un evento en la bitácora:
  `trabajo_recuperado` o `trabajo_abandonado`, con `trabajo_id`, `tipo` e
  `intentos`.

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
- **Sin duplicados por UUID:** en archivos con origen `sat`, antes de crear el
  trabajo se extrae el UUID del timbre (`TimbreFiscalDigital`). Si ya existe
  una factura con ese `uuid_cfdi`, un complemento con ese `uuid_rep` o un
  trabajo de importación con ese UUID, el archivo cuenta como duplicado aunque
  sus bytes sean distintos (otro paquete, otros espacios o comentarios). La
  bitácora lo registra con `motivo: "uuid_cfdi"`. En la base, la llave natural
  es el UUID por empresa: `UNIQUE (tenant_id, uuid_cfdi)` en `facturas` y
  `UNIQUE (tenant_id, uuid_rep)` en `complementos_pago`; un mismo CFDI puede
  existir en dos empresas distintas (emisora y receptora) sin chocar.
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
existir; si no, `404`) y pide el estatus al proveedor configurado usando UUID,
RFC emisor, RFC receptor y total. En modo `sat` usa el servicio público
`ConsultaCFDIService` del SAT con la expresión impresa; en modo `simulado` lee
`estatus.json`. Después:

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
| `sat_descarga_solicitada` | La API crea la solicitud manual y encola su primer paso |
| `sat_descarga_programada` | El barrido crea una solicitud automática del mes anterior (incluye día, hora y trabajo) |
| `sat_programacion_guardada` | La API guarda la programación mensual de la empresa (activa, día y hora) |
| `sat_descarga_actualizada` | El worker registra hitos: `solicitud_creada`, paso a `en_proceso`, `terminada` (con resumen o `sin_cfdi`), `rechazada`, `vencida`, `reintento` (con número y próxima revisión) y `error` |
| `sat_descarga_reintentada` | La API reinicia una solicitud desde `error`, `rechazada` o `vencida` |
| `sat_descarga_cancelada` | La API cancela una solicitud activa |
| `sat_estatus_consultado` | La API guarda el resultado de una consulta de estatus |
| `trabajo_recuperado` / `trabajo_abandonado` | El barrido devuelve a la cola un trabajo atorado o lo marca fallido tras agotar intentos |
| `archivo_canal` / `archivo_canal_duplicado` | El contrato único registra cada XML entregado por el PAC |

Las consultas repetidas que solo responden `en_proceso` sin cambiar de estado
no generan un evento por cada sondeo: el avance queda en la solicitud
(`intentos`, `proxima_revision_en`, `actualizado_en`). La cadena firmada de la
bitácora se verifica con `GET /api/v1/bitacora/verificar`.

## Base de datos

Migración `db/migraciones/017_sat_pac.sql`:

- Migración `db/migraciones/017_sat_pac.sql`: tablas `sat_solicitudes` y
  `sat_estatus_cfdi`.
- Migración `db/migraciones/018_sat_programacion.sql`: columna `origen`
  (`manual` o `programada`) en `sat_solicitudes` con índice único parcial para
  una sola programada por empresa, tipo y periodo, y tabla `sat_programacion`
  por empresa con RLS.

- `sat_solicitudes`: solicitud por empresa, tipo, año, mes, estado, `origen`,
  id del PAC, código/mensaje, `intentos`, `reintentos_error`, `ultimo_error`,
  `paquetes_procesados` (jsonb), `resumen` (jsonb), `proxima_revision_en`,
  `creado_por`, fechas. Índice único parcial para una sola solicitud activa
  por empresa, tipo y periodo; índice único por `(tenant_id, id_solicitud_pac)`;
  RLS forzado por empresa.
- `sat_estatus_cfdi`: historial de consultas de estatus por factura, con RFCs,
  total, estado, `estado_anterior`, código, mensaje, autor y fecha; RLS forzado
  por empresa.
- `sat_programacion`: una fila por empresa con `activa`, `dia_mes` (1 a 28),
  `hora` (HH:MM), quién la actualizó y cuándo; RLS forzado por empresa.

## Limitaciones de esta rebanada

- **Adaptador real sin validar contra el SAT.** `sat_directo.py` habla con los
  servicios de Descarga Masiva v1.5 y de consulta de estatus, y se probó con un
  SAT falso que valida las firmas XMLDSig; falta una prueba con un RFC y una
  e.firma reales antes de considerarlo cerrado. No usa CIEC ni llaves de un PAC:
  solo e.firma en la bóveda. No firma ni timbra CFDI.
- **Solo comprobantes vigentes y por mes calendario.** La solicitud pide
  `EstadoComprobante=Vigente` y `TipoSolicitud=CFDI` para todos los tipos de
  comprobante; los cancelados se detectan con la consulta de estatus. No hay
  descargas por día o rango, de retenciones, por folio ni de metadatos.
- **Pantalla de escritorio SAT.** La app Electron incluye la sección `SAT /
  PAC` con alta de descargas, tabla de solicitudes con cancelar/reintentar,
  programación mensual y consulta de estatus con historial (detalle en
  [escritorio-modulos.md](escritorio-modulos.md)). Habilita las acciones con
  `pac_modo` `simulado` o `sat`. La descarga automática usa el horario local
  de `AUDITORIA_SAT_ZONA` y no avisa por correo cuando termina o falla.
- **Cancelación local.** Cancelar no cancela ante el SAT; los paquetes ya
  procesados antes de cancelar dejan sus trabajos de importación encolados y
  esos trabajos siguen su curso.
- **Reintento manual desde cero.** Reiniciar una solicitud pide un nuevo
  identificador al SAT (o al simulador) y vuelve a recorrer los paquetes; la
  deduplicación por SHA y por UUID evita duplicar facturas, pero los XML ya
  descargados se vuelven a entregar al contrato y cuentan como `duplicados`.
- **Recuperación acotada al proceso.** El barrido recupera trabajos atorados
  por caída del worker, pero no repara el SAT o la base caídos: esos casos
  siguen la espera exponencial de la solicitud y, si se agotan los reintentos,
  requieren `POST /reintentar`. Las descargas programadas no se crean mientras
  no haya descarga configurada; en modo `sat` además se omiten las empresas
  sin e.firma en la bóveda.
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
  vencida, fallas transitorias agotables, consulta de estatus, validación de
  la programación mensual y cálculo de la próxima ejecución en hora de México.
- **Integración:** descarga completa de recibidas de GHA con 12 XML en 3
  paquetes (10 facturas, 2 REP con `doctos_pago`), descarga de emitidas de NDI
  con XML mal formado y sin timbre rechazados con motivo visible, segunda
  descarga del mismo periodo con los XML alterados (mismos UUID, otros bytes)
  reconocida como 9 duplicados por UUID y sin nuevas facturas, periodo
  vacío, reintentos con espera exponencial y trabajos fallidos visibles,
  agotamiento de reintentos y reintento manual, rechazo del PAC, cancelación,
  consulta de estatus con historial y cambio de `estatus_sat`; recuperación de
  trabajos atorados (importación reciente, importación que agota intentos,
  trabajo recién iniciado que no se toca y `sat_descarga` atorado que termina);
  programación mensual con permisos, validaciones, hora local, creación de
  emitidas y recibidas del mes anterior sin repetir periodo, descarga e
  ingesta del XML nuevo, pausa; permisos por rol, aislamiento entre empresas,
  modo de PAC no configurado y verificación de la cadena firmada de la
  bitácora.
