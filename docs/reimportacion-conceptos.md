# Reimportación de conceptos y meses incompletos (Entrega 1)

Rama `fix/contabilidad-reimportacion-158c492`, partiendo de `158c492`. No
incluye merge, deploy, SQL en producción ni aplicación de migraciones.

## 1A. Clasificaciones manuales al recargar XML

El problema estaba en dos caminos que reescribían conceptos:

- `engine/ingesta.py::_guardar_conceptos` borraba e insertaba todos los
  conceptos al guardar un XML.
- `engine/puente.py::importar_paquete_auditoria` actualizaba por posición si
  el número de conceptos era igual y borraba todo si cambiaba. Un XML con los
  mismos conceptos en otro orden podía dejar una clasificación en otro
  concepto.

Ahora ambos usan `engine/conceptos.py::sincronizar_conceptos`:

- Empareja por **contenido completo** guardado: clave de producto/servicio,
  clave de unidad, objeto de impuesto, descripción, cantidad, valor unitario,
  descuento, importe, tasa de IVA, exento y tasa de IEPS. No empareja solo por
  posición. Para comparar la descripción se ignoran espacios al inicio, al
  final y repetidos; el texto guardado no se normaliza ni se cambia.
- Los conceptos idénticos conservan su `id`; los renglones idénticos se
  emparejan en orden estable para que dos conceptos iguales con
  clasificaciones manuales distintas conserven cada uno la suya al recargar el
  mismo XML. Un cambio real de texto en la descripción sigue siendo concepto
  distinto.
- Un concepto cambiado (incluido un importe distinto) se inserta como fila
  nueva y la fila anterior se elimina; **nunca** se reutiliza el `id` anterior
  para asignarle en silencio la clasificación de otro contenido.
- Al eliminar una fila existente se elimina su clasificación manual
  (`clasificaciones_manuales.item_clave = id`) y se cierra su pregunta de
  clasificación (`preguntas_contables`) con motivo `concepto_cambiado` o
  `concepto_eliminado`. Los conceptos nuevos vuelven a la cola de dudas al
  preparar el periodo (`cola_contable.preparar_periodo`).
- La función no abre transacciones: corre dentro de la transacción de la
  factura (ingesta) o de la importación del paquete (puente). Un error a media
  carga revierte conceptos, clasificaciones y preguntas.

No hay una FK desde `clasificaciones_manuales` ni desde
`preguntas_contables` al `id` del concepto; por eso la limpieza se hace en la
misma función. La bitácora no guarda ids de concepto y el contexto de vehículo
es por mes, no por concepto. Las clasificaciones que ya estaban sueltas antes
de esta corrección **no se reparan ni se borran**: se cuenta con la consulta
de solo lectura `db/consultas/respuestas_manuales_sueltas.sql`.

Pruebas: `engine/pruebas_conceptos.py` (regla pura) y los casos de integración
en `engine/pruebas_ingesta.py` y `engine/pruebas_puente.py`: mismo XML dos
veces, cuatro conceptos clasificados a mano, orden cambiado, uno agregado, uno
quitado, uno con importe distinto, dos idénticos con clasificación distinta,
error a media carga, aislamiento entre empresas y estado de resultados sin
cambios al recargar el mismo XML.

## 1B. Meses incompletos (opción A)

- `puente.paquete_contabilidad` sigue respondiendo 200 para un mes con
  pendientes, pero agrega en el paquete y en `resumen`:
  `completo`, `incompleto`, `exportable`, `pendientes`, `sin_clasificar` y
  `motivo_incompleto`. El mes completo lo calcula Contabilidad y viaja
  explícito; `pendientes` es el mismo conteo que ya traía
  `resumen.pendientes` (`estado_clasificacion.pendientes`, renglones sin
  clasificar) y `sin_clasificar` cuenta las líneas con cuenta
  `SIN-CLASIFICAR` generadas por esos renglones.
- La migración aditiva `db/migraciones/040_puente_contabilidad_marca.sql`
  agrega `puente_contabilidad.paquete_completo` y `paquete_pendientes`
  (nullable, sin DEFAULT y sin relleno de filas viejas; no toca `039` ni
  migraciones de identidad) y la tabla por empresa y mes
  `puente_contabilidad_periodos` (con RLS, FORCE, política y permisos como en
  la 022) para recordar la marca aunque el paquete llegue sin facturas. Las
  filas de la versión anterior quedan con NULL, que significa «paquete sin
  marca» y nunca se trata como completo.
- `puente.importar_paquete_contabilidad` guarda la marca en cada fila y en la
  tabla de periodos. Actualiza las dos columnas también a NULL cuando llega un
  paquete viejo, también en un `ON CONFLICT` cuando una factura cambia de mes.
  Un paquete contradictorio (`completo` con pendientes mayores que cero,
  pendientes negativos, booleanos o inválidos, o marcas `completo` e
  `incompleto` contradictorias) se guarda como incompleto y no como completo. Un paquete
  de la versión anterior sin marca se importa como incompleto
  (`paquete_completo = NULL`, `marca_paquete_presente = false`).
- `verdad._hecho_contabilidad_puente` y el cruce local usan el mismo criterio:
  si la base coincide pero el mes tiene pendientes/SIN-CLASIFICAR, no tiene
  marca o la marca/columnas no son coherentes, el hecho `contabilidad` queda
  en **`consistente`** (estado no verde ya existente en la app, con chip de
  advertencia y motivo claro que dice que no se confirma hasta completar la
  clasificación). Una base distinta sigue siendo **`contradicho`**. Al
  sincronizar el mes completo con la misma base, pasa a **`confirmado`**.
- **Mes sin facturas:** el paquete vacío también deja su marca en
  `puente_contabilidad_periodos`. Si el mes está marcado como sincronizado
  (completo o incompleto) ya no vuelve al cruce local: una factura del XML en
  ese mes sin pólizas en `puente_contabilidad` es `contradicho` («Sin
  pólizas»). Solo si no hay filas ni marca de periodo se considera no
  sincronizado y sigue el cruce local.
- `verdad` y las pruebas de verdad actualizan sus expectativas: el borrador
  local con SIN-CLASIFICAR y el paquete por el puente con pendientes quedan
  consistentes; el borrador local y el paquete completo sin pendientes
  confirman.

Pruebas de integración en `engine/pruebas_puente.py`: paquete con pendientes
(200 + marca), base igual con pendientes (`consistente`), base distinta con y
sin pendientes (`contradicho`), paquete viejo sin marca (`consistente` con
aviso de versión anterior), paso de incompleto a completo (`confirmado`), mes
sin facturas, paquetes contradictorios, factura que cambia de mes, paquete
viejo después de uno nuevo, aislamiento de la marca entre dos empresas y un
INSERT viejo de `puente_contabilidad` sobre una base con la 040. En
`engine/pruebas_verdad.py` se cubre el mes no sincronizado local con y sin
pendientes. `engine/pruebas_migracion_040.py` prueba base nueva, base en 038
con datos, segunda corrida sin cambios y los dos órdenes 039/040 cuando la 039
está en el árbol (en esta rama sola no está; en la combinación con `0bfb7b0`
sí). En esta rama el árbol solo lleva la 040; si el árbol que se publica
también trae la 039, `db/aplicar.py` aplica todas las pendientes del árbol
(039 y 040), no se debe presentar la 040 como publicable sola en ese árbol.

## Diseño de la Entrega 2

La página `docs/diseno-iva-contabilidad.md` responde el diseño solicitado:
Contabilidad muestra el Libro de IVA ya calculado por Auditoría (un solo
cálculo, base fiscal `9bd48a6`), qué datos faltan hoy en el paquete, cómo se
comporta si Auditoría no responde o los datos están atrasados y los criterios
de cruce al centavo por factura, grupo y mes.
