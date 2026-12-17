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

- **Estado del PAC:** chip con `pac_modo` (`simulado`, `no_configurado`,
  `no_soportado`) y aviso cuando no está listo. Con el PAC no configurado se
  deshabilitan las altas y la consulta con el PAC; la lista y el historial se
  siguen pudiendo leer.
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
- **Importar estado de cuenta:** elige cuenta y archivo Excel (`.xlsx`) o CSV y
  lo envía por `POST /api/v1/banco/estados`; al guardar corre la conciliación
  automática y se muestra cuántos movimientos nuevos y conciliados hubo.
- **Nueva cuenta bancaria:** formulario con banco, nombre, cuenta y moneda
  (`POST /api/v1/banco/cuentas`). El mapeo de columnas especiales se sigue
  administrando por API.
- **Conciliación del mes:** botón **Conciliar automática**
  (`POST /api/v1/banco/conciliacion/automatica`), movimientos sin conciliar con
  sus sugerencias y botón **Conciliar** por sugerencia
  (`POST /api/v1/banco/movimientos/{id}/conciliar`), tabla de conciliados con
  **Quitar enlace** (`DELETE`) y documentos sin respaldo bancario con sus
  movimientos parecidos. Solo administrador y fiscalista pueden escribir.

## Contabilidad y resultados

Pantalla `Contabilidad` (`escritorio/src/ContabilidadVista.tsx`):

- Selector de mes y año; consulta estado de resultados, preguntas abiertas,
  alertas y catálogo de cuentas.
- Tarjetas con ingresos, costos, gastos, utilidad bruta, utilidad operativa,
  resultado, pendiente de clasificar, base clasificada y pendientes de la cola;
  chips de estado completo/borrador y cuadre; nota con base total, base de
  facturas, diferencia, facturas incluidas/excluidas y pendientes por ámbito.
- Botón **Preparar periodo** (`POST /api/v1/contabilidad/periodos/{anio}/{mes}/preparar`)
  para administrador y fiscalista; muestra el resumen de preguntas creadas,
  actualizadas, reabiertas y cerradas.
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

## Limitaciones de estas pantallas

- No hay pantalla de configuración de cuentas contables, reglas, parámetros de
  alertas ni lista de vigilancia; se administran por API.
- No hay pantalla de mapeo de columnas bancarias ni de conciliación manual
  escribiendo un UUID libre: la pantalla usa las sugerencias y la
  conciliación automática. La carga de estados en PDF sigue sin soportarse.
- La exportación de pólizas/balanza y los CSV se descargan por API; la app no
  tiene botón de exportación todavía.
- La pantalla SAT solo habilita altas y consulta de estatus cuando
  `pac_modo` es `simulado`; cuando exista el adaptador real del SAT habrá que
  habilitar su modo. No incluye pantalla para configurar credenciales de la
  bóveda, que se administran por API con autorización temporal.
- La app se validó con `npm run build` (TypeScript y Vite); no tiene pruebas
  automáticas de interfaz en este repositorio.
