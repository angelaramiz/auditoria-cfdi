# Paneles de monitoreo, análisis y control manual (Auditoría)

Rama `feat/paneles-control-d0a44a4` desde `d0a44a4ec54a863ee059ddc12d704e8e3b77304d`, separada de
`fix/criterios-iva-70a04d6`. Sin PR, merge, deploy, SQL en producción ni datos de producción.
Migración aditiva `db/migraciones/046_paneles_control.sql` (incluye reversa en comentarios).

## Paso 1. Inventario: qué cubre ya cada punto y qué faltaba

| Punto | Lo que ya existía | Lo que faltaba | Dónde quedó |
|---|---|---|---|
| A. Monitoreo por etapa | «Flujo en vivo» con las 9 etapas reales (`flujo.ETAPAS`), conteo por estado en `GET /api/v1/flujo`, mapa `FlujoMapa.tsx`, ficha y avisos en `FlujoVista.tsx`, eventos en `flujo_eventos` (`engine/flujo.py`, `engine/api_flujo.py`) | En espera, en proceso, terminadas, alerta y error por etapa; tiempo promedio; la más atrasada; aviso por etapa atorada y por worker sin latido; lista de CFDI por etapa y recorrido completo con hora, resultado y motivo; no mostrar «todo bien» sin datos recientes | `engine/paneles_monitoreo.py`, `engine/api_paneles.py`, `engine/paneles.py`, `escritorio/src/MonitoreoVista.tsx`, latido en `engine/worker.py` |
| B. Análisis | Bandeja y detalle de facturas con filtros (`api_negocio.py`), excepciones y hallazgos, resumen del flujo; Contabilidad tiene su estado de resultados y su cierre | Por empresa y periodo: volumen, aprobados, alertas, bloqueos, causas frecuentes, proveedores con más incidencias y resolución automática/manual; cada cifra abre exactamente los CFDI que la forman | `engine/paneles_analisis.py`, `engine/api_paneles.py`, `escritorio/src/AnalisisVista.tsx` |
| C. Control manual | Reintento de trabajos fallidos (`POST /api/v1/trabajos/{id}/reintentar`), cambio de estado de hallazgos/excepciones, clasificación manual y parámetros de Contabilidad, descartes de Fuente de verdad, cierre y reapertura de mes en Contabilidad | Pausa/reanudación del proceso automático por empresa; parámetros seguros con anterior/nuevo; ajuste manual de resultado o clasificación con motivo, conservando automático y manual con vigente visible; deshacer; reproceso de un CFDI desde una etapa; bitácora de todo; bloqueo en mes cerrado | `engine/paneles_control.py`, `engine/api_paneles.py`, `db/migraciones/046_paneles_control.sql`, `escritorio/src/ControlManualVista.tsx` |

## Decisiones de implementación

- **Permisos en servidor:** cualquier rol autenticado (administrador, fiscalista, auditor, capturista) consulta
  monitoreo y análisis dentro de su empresa. Solo **administrador y fiscalista** pausan, cambian parámetros,
  ajustan, deshacen o reprocesan. La RLS y el `tenant_id` de la sesión aíslan cada empresa; otra empresa recibe
  404 o listas vacías.
- **Recomendación para Angel (decisión pendiente):** mantener esa regla: administrador y fiscalista ajustan;
  auditor y capturista solo consultan. Si Angel prefiere otro reparto, se cambia solo `ROLES_CONTROL` y la
  comprobación de `api_paneles.py`, sin tocar los datos guardados.
- **Pausa:** el worker deja de reclamar trabajos automáticos de la empresa (importaciones, correo, SAT) mientras
  esté pausada. Los reprocesos manuales encolados desde el panel sí se ejecutan; la pausa no modifica trabajos
  ya en curso.
- **Ajuste manual:** vive en `flujo_ajustes_manuales`; no toca el XML ni borra `auditorias`/`hallazgos`. Se
  guarda el resultado automático en el ajuste y la pantalla muestra ambos con su fuente (`automatico`/`manual`).
  Un ajuste nuevo del mismo tipo reemplaza al anterior (queda como `reemplazado`); deshacer lo anula y vuelve
  a quedar vigente el automático. Todo queda en `bitacora` con quién, cuándo, valor anterior, valor nuevo y motivo.
- **Reproceso:** se encola en `trabajos` con tipo `reproceso_factura`; el worker reconstruye la factura y su
  contexto desde la base, corre la cadena de puertas y guarda una auditoría nueva (nunca modifica la anterior
  ni el XML). Registra eventos de flujo solo desde la etapa elegida hasta dictamen y no pisa ajustes manuales.
- **Mes cerrado:** antes de ajustar, deshacer o reprocesar se consulta `cierres_contables_estado` por la fecha
  de la factura y se responde 409 con el aviso de reabrir. En instalaciones donde Contabilidad vive en otra base
  lógica, esa tabla puede no tener filas en la base de Auditoría; la foto cerrada de Contabilidad sigue siendo
  inmutable y su edición se bloquea en su propio servicio. Queda anotado como límite de despliegue.
- **Parámetros seguros:** solo `umbral_etapa_minutos` (5 a 1440) y `umbral_worker_segundos` (15 a 3600). No
  existe ningún interruptor para P1, P2 ni otros criterios fiscales pendientes.
- **Monitoreo:** usa los eventos de `flujo_eventos` y un latido global por servicio en
  `flujo_worker_latido`. Sin latido reciente o sin eventos recientes, `datos_recientes` es falso y se muestra
  alerta; nunca se pinta «todo bien» sin datos frescos. Las duraciones son la diferencia entre eventos
  consecutivos de la misma factura.
- **Análisis:** las categorías son excluyentes (aprobados, alertas, bloqueos, sin auditoría) y siguen el
  resultado vigente; un ajuste manual de resultado mueve la factura entre categorías. Causas y proveedores
  cuentan CFDI distintos y sus enlaces usan el mismo cálculo que las cifras. Resolución: `solo` (aprobado sin
  ajuste), `a_mano` (tiene ajuste vigente), `pendientes` (resto).

## Endpoints (solo servicio Auditoría)

- `GET /api/v1/paneles/monitoreo`
- `GET /api/v1/paneles/monitoreo/etapas/{etapa}/facturas`
- `GET /api/v1/paneles/monitoreo/facturas/{uuid_cfdi}`
- `GET /api/v1/paneles/analisis?anio=&mes=`
- `GET /api/v1/paneles/analisis/facturas?anio=&mes=&grupo=&codigo=&gate=&rfc_emisor=&resolucion=`
- `GET /api/v1/paneles/control`
- `PUT /api/v1/paneles/control/automatico` `{ pausado, motivo }`
- `PUT /api/v1/paneles/control/parametros` `{ umbral_etapa_minutos?, umbral_worker_segundos? }`
- `GET /api/v1/paneles/control/ajustes?uuid_cfdi=`
- `GET /api/v1/paneles/control/facturas/{uuid_cfdi}`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/ajustes` `{ tipo, valor, motivo }`
- `POST /api/v1/paneles/control/ajustes/{id}/deshacer` `{ motivo }`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/reprocesar` `{ desde_etapa, motivo }`
- `POST /api/v1/paneles/control/facturas/{uuid_cfdi}/reintentar` (alias; por omisión desde `recepcion`)

## Pruebas y capturas

- `python engine/pruebas_paneles.py`: integración con PostgreSQL local; cubre monitoreo, atraso, worker sin
  latido, permisos, aislamiento, parámetros, pausa, ajuste/deshacer, reproceso desde g3, XML intacto, mes
  cerrado y cifras de análisis contra sus listas.
- Capturas de ejemplo (build del escritorio con API simulada en el navegador, sin datos reales) en
  `docs/capturas-paneles/`: monitoreo, recorrido, control manual y análisis. Script reproducible:
  `node escritorio/scripts/capturas_paneles.mjs`.
