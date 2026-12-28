# Cierre de mes contable con foto inmutable (Entrega 4)

Rama `feat/cierre-mes-d3bb321`, salida de `d3bb321` (Entrega 3 congelada).
Solo rama; sin PR, merge, deploy ni migraciones aplicadas en producción. La
migración aditiva es `044_cierre_mes_contable.sql` (la `042_rep_estatus.sql`
se usa desde H1-F2 para el estatus de REP y el vínculo manual de notas);
no se tocó `engine/iva.py` ni los cálculos de IVA o resultados de meses
abiertos.

## Qué guarda el cierre

Cerrar un mes guarda una **foto** JSON con:

- `estado_resultados` del mes (ingresos, costos, gastos, pendientes, cuadre,
  estado de clasificación y detalle por factura, concepto, regla, justificación
  y, en clasificaciones manuales, quién y cuándo);
- `polizas` y `balanza` generadas del mismo estado, con sus totales;
- `libro_iva` íntegro pedido a Auditoría al cerrar, con su procedencia y
  huella, o la marca explícita `iva = {incluido: false, etiqueta: "IVA no
  incluido", motivo}` y `libro_iva: null` cuando se confirma cerrar sin IVA;
- `alertas` del periodo;

más la versión, el hash SHA-256 sobre el JSON canónico (llaves ordenadas,
importes como texto, sin espacios), el usuario que cerró y la fecha/hora.

El hash es reproducible: `sha256(json.dumps(foto, sort_keys=True,
separators=(",", ":"), ensure_ascii=False))` con decimales normalizados a
texto. Al consultar una versión se recalcula y se expone `hash_verificado`.

## Reglas de operación

- **Mes incompleto:** cerrar responde `409` con el motivo, los renglones
  pendientes y las preguntas abiertas; no crea versión.
- **Libro de IVA:** al cerrar se pide a Auditoría **fuera de la transacción**
  (sin candados abiertos). Si no se obtiene, no es válido o solo hay una copia
  atrasada, responde `409` con el motivo. Si el Libro sí está vigente y se pide
  `sin_iva: true`, responde `409` (`iva_disponible`): nunca omite el IVA en
  silencio. Solo cuando el Libro no está disponible y hay confirmación
  explícita (`sin_iva: true` o `confirmar_sin_iva: true`) se cierra sin IVA; la
  foto dice «IVA no incluido», nunca ceros ni una copia vieja como actual. En
  un cierre sin IVA, `GET /api/v1/contabilidad/iva/libro` de ese mes responde
  `409`.
- **Facturas del periodo:** antes de guardar la foto se comparan las facturas
  del periodo en el Libro de Auditoría (filas con momento `factura`) contra las
  de Contabilidad (emitidas y recibidas PUE o notas de crédito) por lado, UUID,
  base e IVA: las emitidas contra `causado` y las recibidas contra `acreditable`
  más `no_acreditable` (una factura puede repartirse entre ambos). Una
  autofactura (empresa emisora y receptora) se espera en los dos lados; si es
  PPD, en la recibida no se espera hasta el pago. Si falta alguna de un lado o
  la base/IVA difiere, responde `409` (`libro_desactualizado`) con
  `faltan_en_contabilidad`, `faltan_en_libro` o `importes_distintos` y los UUID
  en el mensaje. Las exclusiones legítimas del Libro que no aplican a MXN (como
  moneda extranjera) no comparan importes, pero deben seguir vigentes en
  Contabilidad: si allí están canceladas o ausentes, salen en
  `faltan_en_contabilidad`. Una factura cancelada en un lado y vigente en el
  otro da `409`, y los pagos PPD de facturas de otro mes no son discrepancia.
  La base de Contabilidad es `subtotal - descuento` y el IVA es
  `iva_trasladado`, con signo negativo en notas de crédito `E`.
- **Roles:** solo `administrador` y `fiscalista` cierran y reabren; `auditor` y
  `capturista` reciben `403`. Otra empresa no ve ni opera cierres ajenos (RLS
  forzado).
- **Reabrir:** exige motivo; deja el periodo abierto como borrador sin borrar
  la foto. Volver a cerrar crea la versión siguiente (2, 3…); las anteriores
  se conservan consultables con su hash. Cerrar, reabrir y cada versión quedan
  en bitácora (`contabilidad_periodo_cerrado`, `contabilidad_periodo_reabierto`)
  y en `cierres_contables_eventos`.
- **Mes abierto:** recalcula como antes y las respuestas lo marcan como
  borrador (`cerrado: false`, `estado_cierre: "borrador"`, `borrador: true`).
- **Mes cerrado:** la pantalla (estado de resultados), las exportaciones, el
  Libro, las alertas y el paquete del puente salen de la foto. Conservan la
  forma de respuesta anterior y agregan `cerrado`, `version`, `usuario`,
  `usuario_id`, `usuario_nombre`, `fecha`, `hash`, `numero_diferencias`,
  `diferencias`, `avisos_iva`, `estado_cierre` y `borrador`.
- **Después del cierre:** editar reglas o cuentas, recargar XML, recibir
  paquetes del puente y cambiar el estatus SAT se acepta, pero no mueve la
  foto. Preparar periodo, responder preguntas, clasificar o quitar una
  clasificación manual en un mes cerrado responde `409` pidiendo reabrir.
- **Diferencias:** se comparan las pólizas de la foto contra el cálculo vivo
  por factura y renglón, con `antes` (cuenta anterior), `ahora` (cuenta
  actual), `cuenta_antes`, `cuenta_ahora`, `cuenta_nombre_antes`,
  `cuenta_nombre_ahora`, `campos_cambiados`, `importe`, `importe_antes` e
  `importe_ahora`. Un renombre de cuenta se lista como `cambio_nombre_cuenta`
  con los nombres anterior y nuevo. Incluye facturas nuevas, facturas que ya no
  están, cambios de cuenta o importe y facturas que cambiaron de mes (en el mes
  de la foto y, si el otro mes también está cerrado, en ambos con
  `periodo_foto` y `periodo_actual`). Si el contenido del Libro de IVA actual
  difiere del de la foto, se agregan `diferencias_iva` y `avisos_iva` sin tocar
  la foto; la huella global de entradas (que abarca todos los meses) no decide
  esa comparación.
- **Clasificaciones manuales:** los renglones clasificados a mano muestran
  `registrado_por`, `registrado_por_id` y `registrado_en`. En CSV las columnas
  nuevas van solo al final: `registrado_por`, `registrado_en` después de
  `justificacion`.
- **Pantalla:** en Estado de resultados el administrador o fiscalista ve
  **Cerrar mes** mientras está en borrador y **Reabrir mes** con motivo
  obligatorio cuando está cerrado; los avisos de error muestran el motivo del
  `409`. La casilla «Confirmar cierre sin IVA si falta el Libro» aparece solo
  después de un `409` por falta de Libro, desmarcada; se limpia al cambiar de
  mes y después de cada intento de cierre. Al cambiar de mes se limpian de
  inmediato datos, acciones y mensajes del mes anterior; no se muestran acciones
  hasta que el estado cargado corresponde al mes elegido y se ignoran respuestas
  tardías. Un doble clic en Cerrar o Reabrir envía una sola petición. El chip
  indica `Estado completo` o `Borrador con pendientes` y, además, `Cerrado vN`,
  `IVA no incluido` o `Borrador`; si hay cambios contra la foto o avisos de IVA
  aparece el panel **Diferencias y avisos del cierre**.
- **Atomicidad y concurrencia:** el cierre corre en una transacción
  `REPEATABLE READ`, de modo que todas las lecturas de la foto son una misma
  instantánea y una ingesta concurrente no deja la foto mezclada. El Libro se
  pide antes, sin transacción ni candados abiertos. Un candado asesor de sesión
  por empresa y periodo serializa cierres y reaperturas del mismo mes sin
  bloquear a otras empresas; además se usa `FOR UPDATE` en el estado del
  periodo y reabrir también corre en `REPEATABLE READ`. Si PostgreSQL detecta
  una carrera (`SerializationFailure`, SQLSTATE 40001), cerrar y reabrir
  responden `409` (`cierre_concurrente`), nunca `500`. Si algo falla no queda
  foto ni estado a medias y la API responde un error controlado (`500` con
  `detail`, `codigo: error_cierre_interno`). La API nunca sirve ni exporta una
  foto cuyo hash no verifica: las rutas que la devuelven, exportan o comparan
  responden `409` (`foto_invalida`). El listado `/cierres/{anio}/{mes}/versiones`
  devuelve solo metadatos (sin foto) y no valida el hash; la foto y su
  verificación se consultan en `/versiones/{version}` y en las rutas que la
  sirven.

## Endpoints

| Método y ruta | Quién | Qué hace |
|---|---|---|
| `POST /api/v1/contabilidad/periodos/{anio}/{mes}/cerrar` | administrador, fiscalista | Cierra y crea la versión siguiente. Cuerpo opcional `{sin_iva, confirmar_sin_iva, motivo_sin_iva}` |
| `POST /api/v1/contabilidad/periodos/{anio}/{mes}/reabrir` | administrador, fiscalista | Reabre con `{motivo}` obligatorio; conserva versiones |
| `GET /api/v1/contabilidad/periodos/{anio}/{mes}/cierre` | cualquier sesión de la empresa | Metadatos y foto de la versión vigente o `?version=N` |
| `GET /api/v1/contabilidad/cierres/{anio}/{mes}` | cualquier sesión de la empresa | Igual que el anterior (`?version=N`) |
| `GET /api/v1/contabilidad/cierres/{anio}/{mes}/versiones` | cualquier sesión de la empresa | Versiones y eventos (solo metadatos, sin foto ni validación de hash) |
| `GET /api/v1/contabilidad/cierres/{anio}/{mes}/versiones/{version}` | cualquier sesión de la empresa | Foto, hash verificado y metadatos de una versión concreta |
| `GET /api/v1/contabilidad/cierres/{anio}/{mes}/diferencias` | cualquier sesión de la empresa | Diferencias por factura y renglón y avisos de IVA de un mes cerrado |

Las respuestas de negocio del cierre usan `409` (incompleto, ya cerrado, IVA
no disponible, mes cerrado, Libro no incluido, libro desactualizado o cierre
concurrente), `404` (versión inexistente), `400` (motivo inválido) y `403`
(rol sin permiso). Los `409` de cierre incluyen `detail`, `motivo`, `codigo` y,
cuando aplica, `pendientes`, `numero_pendientes`, `preguntas_abiertas`,
`faltan_en_contabilidad`, `faltan_en_libro` e `importes_distintos`.

## Migración 044

`db/migraciones/044_cierre_mes_contable.sql` crea de forma aditiva:

1. `cierres_contables`: una fila por versión (`tenant_id`, año, mes, `version`
   única, `foto jsonb`, `hash char(64)` con CHECK hexadecimal, `iva_incluido`,
   `motivo_sin_iva`, usuario, fecha). RLS habilitado y forzado. A `rol_app` se
   le revocan `UPDATE`, `DELETE` y `TRUNCATE`; solo puede leer e insertar, así
   que la foto no se edita ni se borra desde la aplicación.
2. `cierres_contables_estado`: estado vivo por empresa y periodo
   (`abierto`/`cerrado`, `version_actual`, `version_ultima`, reapertura y
   motivo), RLS forzado.
3. `cierres_contables_eventos`: bitácora propia del cierre y reapertura por
   versión, RLS forzado, solo lectura e inserción para `rol_app`.

Además, la base protege la integridad: un trigger `BEFORE INSERT` en
`cierres_contables` exige versión consecutiva (1, 2, 3…), y un trigger
diferido en `cierres_contables_estado` exige que el cierre o la reapertura
tengan su foto y su evento creados en la misma transacción. Si no, el commit
se rechaza.

Reversión documentada al pie de la migración (elimina las fotos).

## Pruebas

Método TDD + E2E de la entrega: primero se escribió la prueba E2E del flujo
de usuario (commit de prueba `6d6e72a`, que falla contra la pantalla anterior
porque aún no existían los botones ni el panel de avisos), después la
implementación mínima en pantalla y al final se conservaron las pruebas
unitarias y de integración de la foto, versiones y diferencias.

- `engine/pruebas_cierre_mes.py` (unitaria, corre sin PostgreSQL): JSON
  canónico, hash reproducible, campos nuevos de cierre y detección de cambios
  del Libro de IVA por total y por tasa.
- `engine/pruebas_contabilidad.py`: integración con PostgreSQL/API de cierre
  sin IVA confirmado, `409` sin Libro o con mes ya cerrado, campos nuevos y
  forma de respuesta, exportación CSV desde la foto con columnas nuevas al
  final, paquete del puente desde la foto, `409` en preparar/responder/
  clasificar/quitar en mes cerrado, edición de regla posterior que no mueve la
  foto y sí lista diferencias, `403` por rol, aislamiento RLS, rechazo de
  `UPDATE`/`DELETE` como `rol_app`, reapertura con motivo y versión 2
  conservando la 1 y sus eventos en bitácora.
- `engine/pruebas_puente.py` conserva sus pruebas de puente y añade los campos
  de cierre al paquete de Contabilidad cuando aplique; las pruebas de IVA con
  ambos servicios pueden cerrar con Libro real al estar conectados.
- `escritorio/e2e/contabilidad.spec.ts`: E2E de Electron del flujo de cierre.
  El administrador ve el mes como Borrador, intenta cerrar sin Libro y la
  pantalla muestra el `409` de IVA sin mover el estado; confirma el cierre sin
  IVA y ve `Cerrado v1`, el chip `IVA no incluido` y el aviso de que la foto no
  incluye el Libro; consulta las pólizas del mes cerrado desde la foto con las
  columnas `Clasificó` y `Cuándo`; intenta reabrir sin motivo y la pantalla lo
  exige; reabre con motivo, ve Borrador, intenta cerrar sin confirmar y vuelve
  a recibir `409`, y al confirmar cierra la versión 2 con `Cerrado v2`. El
  capturista no ve los botones de cerrar ni reabrir. La pantalla también
  muestra el panel **Diferencias y avisos del cierre** cuando el cálculo vivo
  difiere de la foto o cuando el cierre se hizo sin IVA.

No se ejecutaron aquí las pruebas con PostgreSQL/API ni Node/Electron por
faltar esas dependencias en esta VM; quedan para `grokbot`.


## Segunda revisión obligatoria antes de cerrar (25-dic-2026)

- Todas las facturas del mes deben tener un segundo LISTO vigente en
  `flujo_segunda_revision` (ver `docs/paneles-control.md`).
- La comprobación se hace dentro de la transacción de `cerrar_periodo`, después
  de las validaciones existentes, y devuelve 409 `segunda_revision_faltante`
  con `faltantes`, `total_facturas`, `con_segunda_revision` y `numero_faltantes`.
- En la API de cierre la transacción usa aislamiento SERIALIZABLE para que una
  carga o bloqueo concurrente no quede fuera de la comprobación.
- Un mes ya cerrado antes del cambio permanece cerrado y no recibe segundas
  revisiones retroactivas. Tras reabrir, lo que cambió requiere nuevo segundo
  LISTO antes de volver a cerrar.
- El puente Auditoría -> Contabilidad sincroniza la segunda revisión vigente en
  el espejo local de Contabilidad; si Auditoría la anula o reemplaza, el espejo
  se anula o reemplaza con el siguiente paquete.


## Segunda revisión en dos pasos, constancia viva y concurrencia (25-dic-2026)

- La comprobación de cierre exige la segunda revisión completa: auditoría
  vigente del sistema y confirmación vigente de una persona distinta de quien
  dio el primer LISTO. Los meses ya cerrados antes del cambio siguen cerrados
  y no reciben segundas revisiones retroactivas.
- Con bases separadas, Contabilidad no confía en el espejo local: pide a
  Auditoría una constancia viva justo antes de abrir la transacción de cierre.
  La constancia vence a los 5 minutos y se contrasta dentro de la transacción
  con la hora de la base (`segunda_revision_dato_vencido` si es vieja o
  vencida). Si Auditoría no responde o rechaza el enlace, el cierre se rechaza
  con `segunda_revision_no_disponible`. Esto aplica también cuando el cierre es
  sin IVA.
- Mientras la constancia está vigente, Auditoría bloquea cambios del periodo
  (`cierre_en_curso`). Al cerrar se marca usada; si el cierre falla, se libera.
- Las cargas de facturas en Contabilidad (archivo por worker y sincronización
  del puente) toman candados compartidos por periodo con
  `bloquear_lectura_cierre`; cerrar y reabrir toman el candado exclusivo de
  sesión con la misma clave. Una carga espera a que termine el cierre y el
  cierre espera a las cargas activas; esto cubre también `sin_iva`.
- Al cerrar o reabrir, Contabilidad envía un aviso a Auditoría; Auditoría
  consulta además el estado vivo en Contabilidad si tiene conexión inversa y,
  si esa consulta falla con conexión configurada, bloquea ajustes y reprocesos
  con `cierre_no_verificable` en lugar de suponer abierto.
- Las canceladas y los traslados (tipo T) que no están pendientes de revisión
  no bloquean: se listan en `excluidas`. El resto de facturas del periodo debe
  tener segunda revisión completa.
