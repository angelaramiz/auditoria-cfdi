# App de escritorio: módulos SAT, IVA, banco, contabilidad y verdad

La app Electron + React de `escritorio/` amplía su mesa de trabajo con cinco
secciones nuevas además de **Facturas**, **Excepciones** y **Cargar archivos**:
**SAT / PAC**, **Libro de IVA**, **Banco**, **Contabilidad** y **Fuente de
verdad**. Auditoría agrega **Flujo en vivo** y **Actualización OTA** (versión `0.5.3`): mapa de nueve
nodos con el avance real de cada factura, siete responsables y avisos por
correo con envío SMTP desde el worker; el detalle está en
[flujo-en-vivo.md](flujo-en-vivo.md). El botón OTA del login y de la barra
lateral descarga, verifica e instala la versión nueva publicada en GitHub
Releases; el detalle está en [ota-escritorio.md](ota-escritorio.md). Todas usan el servidor configurado en el login, respetan los roles de
la sesión y muestran lo que el backend ya calculó; la app no recalcula
impuestos, conciliaciones, sellos ni cruces contables.

**Dos productos desde el mismo código (versión 0.2.0):** con `VITE_PRODUCTO`
(o `PRODUCTO=auditoria|contabilidad` al compilar con Vite) se generan dos
escritorios. **Auditoría CFDI** muestra Facturas, Excepciones, Cargar archivo,
Fuente de verdad, Libro de IVA, Banco, SAT / PAC y Puente. **Contabilidad
CFDI** muestra Resultados (estado de resultados, cola de dudas, catálogo,
reglas, alertas y exportación), Cargar archivo, SAT / PAC y Puente. La sección
**Puente** permite al administrador generar tokens de enlace, guardar la URL y
el token del servicio par, sincronizar un mes y ver el último resultado; los
demás roles la consultan en solo lectura. Los instaladores y portables salen en
`release/auditoria/` y `release/contabilidad/`; el detalle de la arquitectura
de dos servicios está en [dos-servicios.md](dos-servicios.md).

## Aspecto visual y navegación

La mesa de trabajo usa un tema inspirado en Odoo con una paleta corporativa
sobria:

- **Barra lateral ciruela profunda** con el menú agrupado por la rutina de un
  contador: «Día a día» (Facturas, Excepciones, Cargar archivo y Fuente de
  verdad), «Cierre mensual» (Libro de IVA, Banco y Contabilidad) y «SAT»
  (SAT / PAC). Cada sección tiene un icono de línea, un globo de ayuda con su
  descripción al pasar el cursor, la activa se marca con una tarjeta marfil y
  una barra champagne, y al pie se ven la empresa, el usuario con sus iniciales
  y el servidor.
- **Menú flexible:** el botón de chevrón junto al logotipo contrae la barra a
  una columna de iconos (de 256 a 80 px) para dar más espacio a las tablas, y
  la vuelve a expandir. La preferencia se recuerda en el equipo; en modo
  compacto cada icono conserva su etiqueta accesible y su globo de ayuda, y las
  acciones de verificar, descartar o filtrar no cambian.
- **Superficies marfil y tarjetas blancas** con borde y sombra suaves. Las
  acciones principales usan petróleo profundo; el champagne aparece en el foco,
  en la selección de texto, en los acentos de la marca y en el expediente
  activo. Los estados usan verde, ámbar y rojo desaturados.
- **Cabecera fija** con migas de pan («Auditoría CFDI / Mesa de trabajo /
  sección»), título, descripción y botón **Actualizar**; el contenido se
  desplaza por debajo con un fondo casi opaco.
- **Fluidez:** los paneles aparecen con un movimiento corto, el panel lateral
  de detalle entra desde la derecha, las filas, botones y tarjetas tienen
  transiciones breves y el foco de teclado es visible. Todo el movimiento se
  desactiva si el sistema pide reducir movimiento.

## Cómo se construye y corre

```bash
cd escritorio
npm install
npm run build       # tsc --noEmit && vite build
npm run dev         # Vite en 5173 + Electron
npm run e2e         # compila y corre las pruebas E2E de Electron con Playwright
npm run empaquetar  # instalador NSIS y portable para Windows x64 en release/
```

### Empaquetado para Windows

`npm run empaquetar` usa `electron-builder` y deja en `escritorio/release/` dos
ejecutables x64:

- `Auditoria-CFDI-Setup-0.5.3.exe`: instalador NSIS asistido, con selección de
  carpeta, acceso directo en escritorio y menú Inicio, y desinstalador.
- `Auditoria-CFDI-Portable-0.5.3.exe`: se abre sin instalar; se descomprime en
  una carpeta temporal mientras corre.
- Equivalentes `Contabilidad-CFDI-Setup-0.5.3.exe` y
  `Contabilidad-CFDI-Portable-0.5.3.exe` en `release/contabilidad/`.

Reglas del ejecutable:

- **Servidor por omisión:** cuando la app está empaquetada (`app.isPackaged`)
  apunta a `https://auditoria-cfdi.onrender.com`. Sin empaquetar (desarrollo y
  E2E) sigue usando `http://127.0.0.1:8000`. Se puede forzar otro valor con la
  variable `AUDITORIA_SERVIDOR_INICIAL` al lanzar el proceso.
- **Login sin datos técnicos:** el campo **Servidor** queda oculto dentro del
  desplegable discreto **Soporte técnico**, pensado para soporte o desarrollo.
- **Registro una sola vez:** en el primer acceso se capturan RFC de la empresa,
  correo y contraseña. Al entrar se guarda la conexión; al cerrar sesión el
  login muestra la **tarjeta de la empresa** (nombre, RFC y correo) y solo pide
  la contraseña. Con varias empresas se elige la tarjeta; **Agregar otra
  empresa** vuelve a mostrar RFC y correo.
- **Conexiones y token:** se guardan en `config.json` dentro de
  `app.getPath("userData")`; el token se cifra con `safeStorage` cuando el
  sistema lo permite.
- **Actualización OTA:** el botón **Actualización OTA** del login y de la barra
  lateral consulta `/api/v1/escritorio/actualizacion`, detecta una release nueva
  al arrancar, al enfocar la ventana y cada 60 segundos, descarga el instalador
  o portable desde GitHub Releases, verifica tamaño y SHA-256, y lo aplica tras
  confirmar. La publicación se hace desde el equipo con
  `escritorio/scripts/publicar_ota_escritorio.ps1` y `gh` sobre el repositorio
  público (sin GitHub Actions ni funciones pagadas); el detalle está en
  [ota-escritorio.md](ota-escritorio.md).
- **Pendientes del empaquetado:** no hay icono propio (usa el de Electron) ni
  firma de código (Windows puede mostrar advertencia de editor desconocido). La
  app instalada ocupa unos 190 MB más el instalador de ~88 MB y el portable de
  ~80 MB.

Las E2E (`escritorio/e2e/escritorio.spec.ts`, `contabilidad.spec.ts` y
`ota.spec.ts`, configuración en `escritorio/playwright.config.ts`) se ejecutan
contra la API real y el worker levantados (`docker compose up -d api worker
api-contabilidad worker-contabilidad`); `ota.spec.ts` usa un servidor simulado y
no necesita backends. Antes de empezar las suites de escritorio crean una
empresa aislada con RFC único por corrida usando `escritorio/e2e/preparar.py`
(que lee `DATABASE_URL` o `POSTGRES_PASSWORD` de `.env`, usa la identidad
compartida en 5433 y el Python de `.venv`), suben una copia del CFDI 4.0 de ejemplo con el RFC receptor cambiado
a esa empresa y la borran al terminar. El servidor se puede cambiar con
`AUDITORIA_E2E_SERVIDOR` y el intérprete con `AUDITORIA_PYTHON`; para conservar
la empresa al fallar se usa `AUDITORIA_E2E_CONSERVAR=1`.

El cliente de escritorio no guarda contraseñas: si se marca **Recordar sesión
en este equipo**, guarda cifrado con el almacén seguro del sistema el token del
equipo recordado, y al reabrir pide una passkey de la PC o del móvil de
confianza antes de crear una sesión nueva. Sin esa casilla no persiste la
sesión. Si el servidor no responde o el rol es de solo lectura (auditor,
capturista), la pantalla lo indica y oculta o deshabilita las acciones de
escritura.

## SAT / PAC

Pantalla `SAT / PAC` (`escritorio/src/SatVista.tsx`):

- **Estado de la descarga:** chip con `pac_modo` (`simulado`, `sat`,
  `no_configurado`, `no_soportado`) y aviso cuando no está listo. Con `sat` se
  usa la descarga masiva directa del SAT con la e.firma guardada en la bóveda;
  con `simulado`, el proveedor de pruebas. Si el servicio no está configurado se
  deshabilitan las altas y la consulta; la lista y el historial se siguen
  pudiendo leer.
- **Solicitar descarga de un mes:** formulario con sentido (`recibidas` o
  `emitidas`), mes y año. Crea la solicitud por `POST /api/v1/sat/descargas` y
  muestra el resultado o el motivo del error (`400`, `409`, `503`).
- **Descarga automática mensual:** casilla activa, día del mes (1 a 28) y hora
  local; guarda por `PUT /api/v1/sat/programacion` y muestra zona horaria y
  próxima ejecución. Solo administrador y fiscalista pueden guardar.
- **Solicitudes:** tabla con periodo, sentido, estado, origen (`manual` o
  `programada`), resumen de archivos/encolados/duplicados, pasos, próxima
  revisión, último error y acciones **Cancelar** o **Reintentar** según el
  estado. Mientras hay solicitudes activas la tabla se refresca cada 4 segundos.
- **Estatus de un CFDI:** campo para el UUID, **Ver historial** (cualquier rol)
  y **Consultar con PAC** (administrador o fiscalista). Muestra el estatus
  local de la factura y la tabla de consultas con fecha, estado, estado
  anterior, código y mensaje.

## Libro de IVA

Pantalla `Libro de IVA` (`escritorio/src/IvaVista.tsx`):

- Selector de mes y año; consulta `GET /api/v1/iva/libro`.
- Tarjetas con causado (base e IVA), acreditable (base e IVA), no acreditable
  (IVA), pendiente PPD (IVA), chip de cuadre y nota con periodo, respaldo
  bancario de pagos PPD y conteos de excluidas y pendientes.
- Pestañas para **causado**, **acreditable** y **no acreditable**; tabla de
  tasas (base, IVA, facturas, filas) y detalle de filas con factura, fecha,
  contraparte, grupo, origen, base, IVA y avisos de revisión.
- Administrador y fiscalista pueden escribir el motivo y marcar una factura
  como **no acreditable** (`PUT /api/v1/iva/facturas/{uuid}/tratamiento`) o
  **restablecerla** (`DELETE`). La justificación es obligatoria al marcar.

## Banco

Pantalla `Banco` (`escritorio/src/BancoVista.tsx`):

- Selector de mes, año y cuenta; consulta cuentas, extractos y
  `GET /api/v1/banco/conciliacion`.
- Tarjetas del mes (movimientos, conciliados, sin conciliar, documentos sin
  respaldo), tabla por moneda con abonos, cargos, conciliado, sin conciliar,
  diferencia y si cuadra al centavo.
- Lista de cuentas bancarias y tabla de extractos importados con saldos,
  movimientos nuevos/duplicados y chip de cuadre de saldo.
- **Mapeo de columnas por cuenta:** botón **Editar mapeo** que abre un editor
  JSON con el mapeo guardado y lo envía por
  `PUT /api/v1/banco/cuentas/{id}/mapeo`; **Quitar mapeo** lo borra. El cliente
  valida que sea JSON antes de enviar y muestra el error del servidor si el
  mapeo no cumple la estructura.
- **Importar estado de cuenta:** elige cuenta y archivo Excel (`.xlsx`), CSV o
  PDF con capa de texto y tabla de columnas y lo envía por
  `POST /api/v1/banco/estados`; al guardar corre la conciliación automática y
  se muestra cuántos movimientos nuevos y conciliados hubo. Un PDF escaneado o
  sin columnas reconocibles se rechaza con el mensaje del servidor.
- **Nueva cuenta bancaria:** formulario con banco, nombre, cuenta y moneda
  (`POST /api/v1/banco/cuentas`).
- **Conciliación del mes:** botón **Conciliar automática**
  (`POST /api/v1/banco/conciliacion/automatica`), movimientos sin conciliar con
  sus sugerencias y botón **Conciliar** por sugerencia
  (`POST /api/v1/banco/movimientos/{id}/conciliar`), botón **Abrir en la mesa
  manual** por movimiento (lleva el movimiento al buscador del estado de cuenta)
  y **Quitar enlace** (`DELETE`).
- **Mesa de conciliación manual** (`escritorio/src/ConciliacionManual.tsx`,
  dentro de Conciliación del mes): dos buscadores lado a lado. El paso 1
  (**Estado de cuenta**) consulta `GET /api/v1/banco/movimientos` con búsqueda
  por descripción, referencia, importe o fecha y filtros **Solo sin conciliar**
  (activo por omisión), **Todo el historial** (si no, el mes elegido en la
  pantalla) y selección de un movimiento. El paso 2 (**Facturas y
  complementos**) consulta `GET /api/v1/banco/documentos` con búsqueda por UUID,
  RFC, nombre, concepto o importe, filtros de tipo (facturas y REP, solo
  facturas, solo REP), **Solo disponibles** y **Mismo sentido y moneda** (activo
  por omisión al elegir un movimiento); cada tarjeta muestra tipo de documento,
  dirección, fecha, contraparte, importe, claves del SAT (método PUE/PPD, forma
  de pago, uso de CFDI, régimen) y estado (Disponible, Ya conciliado, PPD: usar
  REP, No elegible). Debajo, la **Plantilla de conciliación manual** muestra
  lado a lado todos los detalles del movimiento y del documento: UUID,
  dirección, fecha, contraparte y RFC, importe, tipo de cambio, tipo de
  comprobante, estatus SAT, método de pago, forma de pago, uso de CFDI,
  exportación, regímenes fiscales emisor y receptor con su descripción oficial
  del SAT, subtotal, descuento, IVA trasladado, IVA retenido, ISR retenido,
  IEPS, conceptos (clave SAT de producto/servicio, clave de unidad, objeto de
  impuesto, cantidad, valor unitario, IVA e importe) o, en un REP, los
  documentos que paga con parcialidad, importe pagado y saldo insoluto. La
  lista de comprobaciones marca dirección, moneda, importe al centavo o su
  diferencia, fecha contra la ventana automática y pista de UUID/RFC en la
  referencia; **Conciliar movimiento con este documento** llama al mismo
  `POST /api/v1/banco/movimientos/{id}/conciliar` (solo administrador o
  fiscalista) y **Copiar plantilla** copia la ficha en TSV para Excel o Google
  Sheets. Las facturas PPD, canceladas o ya conciliadas se muestran con su
  motivo y no se pueden enlazar; los roles de solo lectura ven la plantilla pero
  no el botón de conciliar. Por decisión de Ángel (D-1, 26-dic-2026),
  **Copiar plantilla no se restringe**: sigue disponible como estaba y no
  registra en bitácora.
- **Detalle de conciliación (hoja de cálculo):** arriba de las tarjetas, la hoja
  `HojaCalculo` (`escritorio/src/HojaCalculo.tsx`, estilos `hoja.css`) muestra
  todo el mes como cuadrícula tipo Excel: una fila por cada enlace
  movimiento-documento (o una fila si el movimiento no tiene enlace visible) y
  una fila por movimiento sin conciliar con sus sugerencias. Columnas: fecha del
  movimiento, tipo (abono/cobro o cargo/pago), importe y moneda, banco, cuenta,
  descripción, referencia, estado (conciliado, reparto 1:N o sin conciliar),
  origen, documento (factura PUE o REP), UUID del documento, contraparte, fecha
  e importe del documento, diferencia, si coincide al centavo, ventana de fecha,
  método/forma/estado del documento, sugerencias del movimiento sin conciliar y
  fecha de conciliación. Tiene letras de columna, números de fila, encabezado y
  pie fijos, búsqueda, selección de celda con flechas y referencia (por ejemplo
  `Celda G2`), **Copiar hoja** en TSV para pegarla en Excel o Google Sheets y
  hasta 440 px de alto con desplazamiento; las tarjetas de abajo conservan las
  acciones de conciliar, repartir y quitar enlace.
- **Resultado de la comparación:** cada movimiento conciliado se muestra como
  una tarjeta con el movimiento bancario a la izquierda y el documento
  conciliado a la derecha (tipo, contraparte y RFC, fecha, método o forma de
  pago, estado, UUID completo y, en REP, las facturas y parcialidades que
  aplica). Debajo lista el veredicto con viñetas: importe del documento contra
  importe del movimiento y diferencia (o suma de documentos en un reparto),
  moneda, dirección (abono = cobro, cargo = pago) y fecha contra la ventana
  automática (factura PUE: hasta 15 días después o 3 antes; REP: hasta 10
  después o 2 antes). El chip superior dice **Coincide al centavo** o
  **Diferencia X**, y se muestra el origen (**Automática** o **Manual**), la
  fecha de conciliación y el botón **Quitar enlace**. Las sugerencias de los
  movimientos sin conciliar también comparan importe y fecha, indican si el
  importe coincide o su diferencia y traducen el motivo (`importe_y_fecha` o
  `referencia`). La nota de la sección aclara que este cruce no genera pólizas
  contables: las pólizas y el estado de resultados viven en la app Contabilidad
  CFDI. Solo administrador y fiscalista pueden escribir.
- **Documentos sin respaldo bancario:** se muestran con sus movimientos
  parecidos para revisar.
- **Reparto 1:N:** cuando la suma de varios documentos del mismo tercero cuadra
  al centavo con un movimiento, la tarjeta del movimiento sin conciliar muestra
  una fila **Reparto exacto** con sus documentos, importes y botón **Repartir**
  (`POST /api/v1/banco/movimientos/{id}/repartir`). También se puede abrir
  **Repartir entre varios documentos (suma exacta)**, escribir un documento por
  línea (`factura UUID` o `rep UUID`) y pulsar **Repartir manual**; el servidor
  rechaza con la diferencia si la suma no cuadra. La tabla de conciliados marca
  el chip **reparto**, lista todos los documentos con su importe y **Quitar
  enlace** elimina todos los enlaces del movimiento.

## Banco en Contabilidad

Pantalla `Banco` de Contabilidad (`escritorio/src/BancoContabilidadVista.tsx`):

- Menú **Cierre mensual → Banco**. Selector de mes y año, sin cuenta editable:
  consulta `GET /api/v1/contabilidad/banco/conciliacion?anio=&mes=`.
  Volver a elegir el mismo mes no vacía el panel ya cargado.
- Texto fijo **«Se concilia en Auditoría»** y chip **Solo lectura**; no hay
  botones ni endpoints para conciliar, repartir, conciliar automáticamente ni
  quitar enlaces.
- Si la consulta responde `503` o `disponible: false`, muestra **«No
  disponible»** con el motivo y no dibuja ceros, tarjetas ni listas vacías.
- Si el reporte no trae estados de cuenta, muestra **«Sin estados cargados»**,
  distinto de **«Todo conciliado»**; si el mes está cerrado en Contabilidad,
  avisa que el banco es información actual y no forma parte de la foto.
- Resumen por moneda (MXN, USD u otras por separado, nunca sumadas): abonos,
  cargos, conciliados, sin conciliar, diferencia y al centavo; tarjetas de
  movimientos, conciliados, sin conciliar, documentos sin respaldo y estados.
- Tabla de movimientos conciliados y sin conciliar: emite una fila por enlace
  (un reparto 1:N se marca `Conciliado (reparto 1:N)`), muestra banco/cuenta
  enmascarada, documento, UUID, contraparte, importes, diferencia y la columna
  **En Contabilidad** con chip **Está**, **No está**, **Cancelada** o
  **Importe distinto** (o **No aplica (REP)** en enlaces a complemento de pago).
- Filtros por texto (descripción, referencia, UUID, contraparte o cuenta),
  estado (todos, conciliados, sin conciliar) y moneda; botón **Descargar CSV**
  con las filas filtradas. Por la decisión D-1 (26-dic-2026), solo
  administrador, fiscalista y auditor pueden descargarlo; el capturista ve el
  botón deshabilitado y la API de registro responde 403. Antes de generar el
  archivo la app llama a `POST /api/v1/contabilidad/banco/conciliacion/exportacion`;
  si el registro (201) falla, muestra el error y no entrega archivo. Cada
  descarga queda en bitácora como `exportacion_csv` con hoja
  `banco_conciliacion`, periodo, filtros de catálogo (`estado`, `moneda` y
  búsqueda como `<omitido>`) y filas, sin RFC, nombres, UUID ni número de
  cuenta; el nombre `conciliacion_banco_AAAA_MM.csv` tampoco los lleva. Las
  celdas que inician con `=`, `+`, `-`, `@` o tabulador se neutralizan con
  apóstrofo salvo importes numéricos, para evitar fórmulas ejecutables en hoja
  de cálculo. La descripción y la referencia que llegan del puente ya vienen
  saneadas: los números de 10 o más dígitos solo muestran `****` y los últimos
  4, mientras UUID, claves de rastreo, fechas y folios de hasta 9 dígitos quedan
  visibles; pantalla y CSV usan esos mismos textos sin volver a exponer los
  números completos.
- Tablas de **Facturas PUE sin respaldo** y **REP sin respaldo** con sus
  movimientos parecidos (cuenta enmascarada), y de **Estados de cuenta y
  diferencia de saldo** con chip **Diferencia de saldo** cuando
  `cuadre_saldo.cuadra` es falso. También lista las cuentas bancarias
  consultadas con cuenta enmascarada.
- Responsive revisado a 1280 y 430 px: las tablas anchas se desplazan dentro
  de su contenedor, el documento no gana ancho horizontal y el botón CSV queda
  visible.

## Contabilidad y resultados

Pantalla `Contabilidad` (`escritorio/src/ContabilidadVista.tsx` y
`escritorio/src/ContabilidadConfig.tsx`) con tres pestañas: **Estado de
resultados, cola y alertas**, **Pólizas del mes** y **Catálogo, reglas y
parámetros**.

### Pólizas del mes

- Pestaña **Pólizas del mes**: consulta
  `GET /api/v1/contabilidad/exportacion?anio=&mes=&tipo=polizas&formato=json`
  y muestra la póliza de resultados dentro de la app, sin necesidad de
  descargar el CSV.
- Chips con número de renglones, totales de **Debe** y **Haber** del periodo y
  chip **Sin pendientes** o **Pendientes X (N)**. Botón **Descargar pólizas
  CSV** con el mismo endpoint en `formato=csv`.
- Filtros por origen (**Todos**, **Por regla**, **Manual**, **Sin clasificar**)
  y búsqueda por cuenta, contraparte, UUID, concepto, regla o justificación.
- La tabla `tabla-polizas` es una hoja de cálculo (`HojaCalculo`): letras de
  columna, números de fila, encabezado fijo, selección de celda con flechas y
  referencia en la barra de estado, **Copiar hoja** en TSV para Excel/Google
  Sheets, desplazamiento horizontal y vertical dentro de la hoja. Columnas:
  fecha, cuenta (código y nombre), tipo de CFDI, ámbito (emitida o recibida),
  contraparte y RFC, UUID corto y descripción del concepto, Debe y Haber, chip
  de origen y la regla o justificación que respalda la clasificación. Totales
  del periodo fijos al pie.
- Nota visible: es una póliza de resultados de un renglón por concepto
  clasificado (no una póliza de doble entrada con cuentas de balance como
  bancos, clientes, proveedores o impuestos); el cruce bancario se consulta en
  la app Auditoría CFDI.

### Estado de resultados, cola y alertas

- Selector de mes y año; consulta estado de resultados, preguntas abiertas,
  alertas, catálogo de cuentas y contexto de vehículo por factura.
- Tarjetas con ingresos, costos, gastos, utilidad bruta, utilidad operativa,
  resultado, pendiente de clasificar, base clasificada y pendientes de la cola;
  chips de estado completo/borrador y cuadre; nota con base total, base de
  facturas, diferencia, facturas incluidas/excluidas y pendientes por ámbito.
- Botón **Preparar periodo** (`POST /api/v1/contabilidad/periodos/{anio}/{mes}/preparar`)
  para administrador y fiscalista; muestra el resumen de preguntas creadas,
  actualizadas, reabiertas y cerradas.
- **Exportar:** botones **Pólizas CSV**, **Balanza CSV** y **Descargar Excel**
  que descargan con el token de la sesión desde `GET /api/v1/contabilidad/exportacion`
  (o `/resultados/exportacion` para las hojas de resultados) y muestran el
  nombre y tamaño del archivo. Solo administrador, fiscalista y auditor pueden
  exportar; el capturista ve los botones deshabilitados y conserva la lectura
  JSON de pólizas para la pantalla. Cada descarga queda registrada en bitácora,
  y los textos con `=`, `+`, `-`, `@` o tabulador se neutralizan en CSV y
  «Copiar hoja»; los importes negativos siguen numéricos.
- **Cuentas con movimiento como hoja de cálculo:** el estado de resultados se
  muestra en una hoja tipo Excel por sección (ingresos, costos, gastos) con
  código, cuenta, importe, conceptos, facturas y atributos (no deducible,
  contexto, presupuesto), más filas de totales y de utilidad bruta, utilidad
  operativa y resultado.
- **Detalle por factura y concepto:** segunda hoja con un renglón por cada
  concepto clasificado del periodo —sección, cuenta, fecha, tipo y ámbito del
  CFDI, UUID completo de la factura, contraparte y RFC, descripción, clave SAT,
  renglón, importe, origen (regla o manual) y regla o justificación— y los
  renglones pendientes de clasificar al final (cuenta `SIN-CLASIFICAR` y motivo).
  Ambas hojas comparten el componente `HojaCalculo` (letras de columna, números
  de fila, encabezado fijo, búsqueda en la hoja, selección de celda con flechas
  y barra de estado con la referencia, **Copiar hoja** en TSV y **Ctrl+C** para
  copiar la celda seleccionada). Toda copia que toque una hoja (botón, Ctrl+C,
  Ctrl+A/C con el foco fuera, en una lista, casilla o botón, menú Copiar o
  arrastre) exige rol autorizado, registra primero en bitácora y neutraliza
  fórmulas; el capturista no puede seleccionar ni copiar el texto de la hoja,
  pero sí sus campos de texto. Arrastrar una selección que toque la hoja se
  cancela.
- **Contexto de vehículo por factura:** lista las facturas con gasto de
  vehículo y permite capturar unidad, placas, uso, kilometraje opcional y
  responsable por factura con `PUT /api/v1/contabilidad/contextos-gastos/{factura_uuid}`.
  Muestra resumen por unidad (por ejemplo 2,100.00 en Unidad 04 y 900.00 en
  Unidad 07), cuántas facturas tienen contexto y son de solo lectura para
  roles sin edición o meses cerrados. La pregunta mensual de contexto se
  conserva como resumen.
- **Posible duplicado de facturas:** tarjetas con los dos UUID, RFC, fecha,
  total e IVA; el fiscalista elige **Es un gasto distinto** (con motivo) o
  **Es duplicado, excluir (revisión manual)** y responde por
  `POST /api/v1/contabilidad/preguntas/{id}/responder`. Es una alerta no
  bloqueante y la interfaz no tiene botones para excluir facturas
  automáticamente; el resultado y motivo quedan como evidencia. Con el mes
  cerrado, el formulario queda en solo lectura, con controles deshabilitados y
  sin botón **Responder**, igual que el contexto por factura.
- **Cola de dudas:** una tarjeta por pregunta abierta. En preguntas de
  clasificación se elige una cuenta compatible con el ámbito, se escribe la
  justificación y se marca si se recuerda la regla; en la pregunta de contexto
  de vehículo se capturan unidad, placas, uso, responsable y nota. Se responde
  por `POST /api/v1/contabilidad/preguntas/{id}/responder`. Los roles de solo
  lectura ven la cola pero no pueden responder.
- **Alertas fiscales:** lista con gravedad, tipo, mensaje, importe, factura,
  sugerencia y evidencia JSON desplegable; recuerda que son señales para
  revisar con evidencia y no dictámenes.

### Catálogo, reglas y parámetros

- **Catálogo de cuentas:** botón **Cargar cuentas sugeridas**
  (`POST /api/v1/contabilidad/cuentas/iniciales`), formulario para crear una
  cuenta (código, nombre, tipo, contexto de vehículo, presupuesto mensual y
  deducible) y tabla con todas las cuentas; administrador y fiscalista pueden
  activar o desactivar una cuenta con `PUT /api/v1/contabilidad/cuentas/{id}`.
  El botón **Editar** abre un formulario en sitio debajo de la cuenta para
  cambiar código, nombre, tipo, contexto, presupuesto, deducible y el estado
  activa, con **Guardar cuenta** (`PUT` con todos los campos) y **Cancelar**;
  un cambio de tipo rechazado por tener reglas o clasificaciones (409) se
  muestra con el mensaje del servidor.
- **Reglas contables:** formulario para crear una regla (ámbito, tipo de
  coincidencia, patrón, cuenta compatible, prioridad, nota y activa), tabla de
  reglas y acciones para activar/desactivar o eliminar con confirmación. El
  botón **Editar** abre un formulario en sitio debajo de la regla para cambiar
  ámbito, tipo, patrón, cuenta, prioridad, nota y activa, con **Guardar regla**
  (`PUT /api/v1/contabilidad/reglas/{id}`) y **Cancelar**; al cambiar el ámbito
  se elige de nuevo la cuenta para no mezclar ingresos con costos o gastos.
- **Parámetros de alertas:** edición de hora de inicio y fin, días laborales
  (lunes a domingo), factor atípico, meses de historial y mínimo de facturas
  del historial; **Guardar parámetros** hace `PUT` parcial con todos los campos
  y **Descartar cambios** vuelve a lo guardado.
- **Proveedores en vigilancia:** formulario para agregar RFC con motivo y
  fuente, tabla de la lista interna y botón para quitar cada RFC.

Solo administrador y fiscalista pueden modificar la configuración; el resto de
los roles la consulta en modo lectura.

## Fuente de verdad

Pantalla `Fuente de verdad` (`escritorio/src/VerdadVista.tsx`):

- Selector de mes y año. Al cambiar consulta `GET /api/v1/verdad/resumen` y
  muestra tarjetas con facturas del mes, hechos confirmados, consistentes,
  contradicciones abiertas, no verificables y descartados, más chips con los
  datos que faltaron por hecho.
- Botón **Verificar periodo** (`POST /api/v1/verdad/periodo/verificar`;
  administrador, fiscalista o auditor). Recalcula los expedientes del mes y
  actualiza el resumen.
- Lista de facturas del periodo con filtro por veredicto (con contradicciones,
  parciales, verificadas, no verificables). Al elegir una se consulta
  `GET /api/v1/verdad/facturas/{uuid}`.
- Expediente: veredicto, conteos, botón **Verificar factura**, filtro de hechos
  por veredicto y una tarjeta por hecho con el valor afirmado, el valor de la
  fuente de mayor autoridad, el causante, el motivo, la fuente y la evidencia
  en JSON desplegable.
- Para administrador y fiscalista: campo de motivo y botón **Descartar como
  falso positivo** en cada hecho contradicho (`POST
  /api/v1/verdad/facturas/{uuid}/hechos/{clave}/descartar`), y **Reabrir
  contradicción** en los descartados (`DELETE .../descarte`). El motivo exige
  entre 10 y 500 caracteres; la app valida el mínimo y el servidor responde con
  el detalle si algo falla.
- Un panel desplegable muestra la jerarquía de fuentes y el estado de los
  certificados públicos cargados: hojas XSLT oficiales disponibles, certificados
  de timbrado y número de autoridades raíz del SAT.
- Auditor puede verificar; capturista solo consulta. Las acciones de escritura
  se ocultan o deshabilitan según el rol y se indica en pantalla.

## Limitaciones de estas pantallas

- Las cuentas contables y las reglas se editan en sitio con su formulario
  desplegable; las cuentas no se borran desde la pantalla (se desactivan) y el
  cambio de tipo de una cuenta con reglas o clasificaciones se rechaza con el
  mensaje del servidor. No hay edición masiva de varias filas a la vez.
- No hay plantillas de mapeo bancario compartidas por banco; el editor JSON es
  por cuenta. Los estados de cuenta en PDF solo se leen cuando tienen capa de
  texto y una tabla de columnas reconocible; un escaneo se rechaza. El reparto
  1:N solo se guarda con suma exacta al centavo y su búsqueda de sugerencias se
  acota a 12 candidatos por tercero.
- La exportación desde la app es CSV de pólizas y balanza; no genera formatos
  propietarios de ERP ni descarga JSON desde la pantalla.
- La pantalla SAT habilita altas y consulta de estatus cuando `pac_modo` es
  `simulado` o `sat`.
- La pantalla **Bóveda e.firma** (`escritorio/src/EfirmaVista.tsx`, H5-F5) está
  en las dos apps (Auditoría y Contabilidad): selecciona `.cer` y `.key` con el
  diálogo nativo de Electron, captura la contraseña sólo en memoria, pide la
  autorización de dos personas con MFA y carga o reemplaza la e.firma cifrada.
  No administra CIEC, llaves del PAC ni otros secretos de la bóveda, que siguen
  por API con autorización temporal.
- La pantalla de fuente de verdad lista expedientes del mes y permite verificar
  y descartar o reabrir contradicciones con motivo; no edita valores ni muestra
  el XML completo. La evidencia se presenta como JSON desplegable. Los sellos
  del timbre de un PAC cuyo certificado público no está cargado aparecen como
  «no verificable» con el número faltante.
- La app se valida con `npm run build` (TypeScript y Vite) y con pruebas de
  extremo a extremo en Electron (`npm run e2e`, Playwright). Las E2E cubren el
  primer acceso con RFC, correo y contraseña (rechazo con contraseña incorrecta
  y entrada con la correcta), que el campo Servidor esté oculto tras **Soporte
  técnico**, el regreso al login con la tarjeta de la empresa seleccionada y
  entrada solo con contraseña, los grupos del menú y su contracción y expansión,
  la carga de un CFDI procesado por el worker, la apertura de las ocho
  secciones, el expediente de fuente de verdad con evidencia, verificación de
  factura y periodo, el descarte y reapertura de contradicciones con motivo y el
  rol capturista en solo lectura. No cubren todavía las escrituras de SAT,
  banco o contabilidad, la descarga real del SAT ni el segundo factor de
  autenticación en el login.
