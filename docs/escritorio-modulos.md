# App de escritorio: módulos SAT, IVA, banco y contabilidad

La app Electron + React de `escritorio/` amplía su mesa de trabajo con cuatro
secciones nuevas además de **Facturas**, **Excepciones** y **Cargar archivos**:
**SAT / PAC**, **Libro de IVA**, **Banco** y **Contabilidad**. Todas usan el
servidor configurado en el login, respetan los roles de la sesión y muestran lo
que el backend ya calculó; la app no recalcula impuestos ni conciliaciones.

## Cómo se construye y corre

```bash
cd escritorio
npm install
npm run build      # tsc --noEmit && vite build
npm run dev        # Vite en 5173 + Electron
```

El cliente de escritorio no guarda contraseñas ni secretos: reutiliza el
servidor y el token de sesión guardados por la app. Si el servidor no responde
o el rol es de solo lectura (auditor, capturista), la pantalla lo indica y
oculta o deshabilita las acciones de escritura.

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
  (`POST /api/v1/banco/movimientos/{id}/conciliar`), formulario **Conciliar
  manual** por movimiento (tipo factura PUE o REP y UUID), tabla de conciliados
  con **Quitar enlace** (`DELETE`) y documentos sin respaldo bancario con sus
  movimientos parecidos. Solo administrador y fiscalista pueden escribir.
- **Reparto 1:N:** cuando la suma de varios documentos del mismo tercero cuadra
  al centavo con un movimiento, la tarjeta del movimiento sin conciliar muestra
  una fila **Reparto exacto** con sus documentos, importes y botón **Repartir**
  (`POST /api/v1/banco/movimientos/{id}/repartir`). También se puede abrir
  **Repartir entre varios documentos (suma exacta)**, escribir un documento por
  línea (`factura UUID` o `rep UUID`) y pulsar **Repartir manual**; el servidor
  rechaza con la diferencia si la suma no cuadra. La tabla de conciliados marca
  el chip **reparto**, lista todos los documentos con su importe y **Quitar
  enlace** elimina todos los enlaces del movimiento.

## Contabilidad y resultados

Pantalla `Contabilidad` (`escritorio/src/ContabilidadVista.tsx` y
`escritorio/src/ContabilidadConfig.tsx`) con dos pestañas:

### Estado de resultados, cola y alertas

- Selector de mes y año; consulta estado de resultados, preguntas abiertas,
  alertas y catálogo de cuentas.
- Tarjetas con ingresos, costos, gastos, utilidad bruta, utilidad operativa,
  resultado, pendiente de clasificar, base clasificada y pendientes de la cola;
  chips de estado completo/borrador y cuadre; nota con base total, base de
  facturas, diferencia, facturas incluidas/excluidas y pendientes por ámbito.
- Botón **Preparar periodo** (`POST /api/v1/contabilidad/periodos/{anio}/{mes}/preparar`)
  para administrador y fiscalista; muestra el resumen de preguntas creadas,
  actualizadas, reabiertas y cerradas.
- **Exportar:** botones **Pólizas CSV** y **Balanza CSV** que descargan con el
  token de la sesión desde `GET /api/v1/contabilidad/exportacion` y muestran el
  nombre y tamaño del archivo generado. Cualquier rol puede exportar.
- Tabla de cuentas con movimiento por grupo (ingresos, costos, gastos) con
  importe, conceptos, facturas y atributos (no deducible, contexto, presupuesto).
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
  `simulado` o `sat`. No incluye pantalla para cargar la e.firma ni otros
  secretos de la bóveda, que se administran por API con autorización temporal.
- La fuente de verdad por factura (`/api/v1/verdad`) todavía no tiene pantalla
  en el escritorio: se consulta por API y el worker mantiene los expedientes al
  importar, consultar estatus SAT y conciliar banco.
- La app se validó con `npm run build` (TypeScript y Vite); no tiene pruebas
  automáticas de interfaz en este repositorio.
