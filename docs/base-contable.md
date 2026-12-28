# Base contable H7-F1.5

Fase **H7-F1.5 «Base contable»** del plan de Contabilidad con Kardia como
referencia. Es estructura y permisos previos a las pólizas: no crea pólizas,
saldos, IVA, pagos ni bancos nuevos, y no toca el cálculo actual de resultados.

## Migraciones

| Migración | Qué agrega |
|---|---|
| `051_catalogo_cuentas_ampliado.sql` | `cuentas_contables` admite tipos `activo`, `pasivo` y `capital` además de `ingreso`, `costo` y `gasto`; agrega `naturaleza` (`deudora`/`acreedora`), `padre_id`, `nivel`, `codigo_agrupador_sat` y `es_agrupacion`; crea `configuracion_contable` con `fecha_arranque` (primer día de mes), motivo, cuenta de tránsito nullable y actores. Al llenar columnas existentes apaga `FORCE ROW LEVEL SECURITY` de forma temporal y lo restaura en la misma transacción, para que el dueño sin `BYPASSRLS` de producción pueda migrar catálogos con cuentas previas. |
| `052_terceros_contables.sql` | Crea `contabilidad_terceros` por empresa: RFC normalizado único, nombre, régimen opcional, marcas `es_cliente`, `es_proveedor`, `es_otro`, `es_generico` y `activo`. |
| `053_bitacora_append_only.sql` | Quita UPDATE/DELETE a `rol_app` en `bitacora` y agrega trigger append-only; sólo permite la cascada de borrado de una empresa completa. |

Todas son aditivas y llevan en su encabezado las dos reversas (sin datos y con
datos): con datos no se borran cuentas, configuración, terceros ni eventos; se
exporta un respaldo verificable y se apaga la escritura. Las tres se pueden
reaplicar sin error; las pruebas lo comprueban dentro de una transacción.

## Catálogo y jerarquía

- Los tipos nuevos son cuentas de balance y **no entran** al estado de
  resultados ni a sus reglas. Los reportes actuales siguen calculando sólo
  `ingreso`, `costo` y `gasto`.
- `naturaleza` se deriva del tipo si no se envía: deudora para activo, costo y
  gasto; acreedora para pasivo, capital e ingreso. Se puede indicar otra para
  cuentas de contrapartida.
- `padre_id` apunta a una cuenta de la misma empresa; `nivel` se calcula en la
  base (raíz = 1, hija = padre + 1, máximo 32) y no se aceptan ciclos. Una
  cuenta con subcuentas no se puede reparentar ni quedar sin padre; los
  cambios de jerarquía de una empresa se serializan con un candado en la base.
- `codigo_agrupador_sat` queda nullable hasta que David/fiscalista defina el
  catálogo y D31; el contenido no se supone. H7-F7 detendrá la generación si
  falta.
- `es_agrupacion` marca cuentas que no reciben reglas ni clasificaciones; el
  trigger correspondiente también rechaza reglas sobre cuentas de balance. Las
  lecturas y escrituras simultáneas de cuentas y reglas se serializan con un
  candado del mismo `pg_advisory_xact_lock` y `FOR SHARE`, de modo que una
  edición concurrente con el alta de una subcuenta o el cruce de padres no
  termina en error 500 y los rechazos llegan como 409.
- Una cuenta usada por reglas o clasificaciones no puede cambiar tipo,
  naturaleza, padre ni marca de agrupación; se desactiva y se crea otra.
- El catálogo inicial sigue siendo el de 12 cuentas de resultados, sin sembrar
  cuentas de balance ni códigos SAT que dependan de decisión del contador.

## Configuración contable

`configuracion_contable` es una fila por empresa. `fecha_arranque` debe ser el
primer día de un mes; el motivo es obligatorio y cada cambio queda en bitácora.
`cuenta_transito_id` es nullable y puede apuntar a una cuenta activa no
agrupadora de la misma empresa; vive en 051 para que H7-F2 configure la cuenta
de tránsito sin esperar a H7-F5.

La fecha se puede corregir antes de que exista una apertura o póliza; el
trigger llama a `contabilidad_hay_apertura_o_poliza` y la vuelve inmutable
cuando aparezcan `hechos_contables`, `polizas` o `apertura_saldos` con filas
de la empresa. Sólo fiscalista o administrador pueden fijarla, tanto en la API
como por `app.rol` en la base. El actor se toma de `app.usuario_id` de la
sesión.

La cuenta de tránsito configurada queda protegida: mientras sea la cuenta de
tránsito de la empresa no se puede desactivar, marcar como agrupación ni
cambiar de tipo o naturaleza; la API responde 409 y el trigger de la base
rechaza el cambio directo. Para reutilizarla primero se cambia la
configuración a otra cuenta o se quita la cuenta de tránsito. Un `null`
explícito en las marcas booleanas (`activo`, `es_cliente`, `es_proveedor`,
`es_otro`, `es_agrupacion`, `activa`, `deducible`) se trata como campo no
enviado y no borra marcas ni desactiva en silencio.

## Terceros

- El RFC se normaliza a mayúsculas y sin espacios; si falta o no tiene formato
  de 12 o 13 caracteres se rechaza. El índice único es por empresa y RFC: la
  misma empresa no duplica y dos empresas pueden tener el mismo RFC sin verse.
- Un tercero puede ser cliente y proveedor a la vez. `XAXX010101000` y
  `XEXX010101000` se marcan automáticamente `es_generico`; no se consolidan
  con terceros reales.
- Los errores de negocio no muestran el RFC ni el nombre en la respuesta ni en
  la bitácora; la bitácora guarda sólo el ID interno, los nombres de campos
  cambiados y las marcas booleanas/presentación, nunca los valores de RFC o
  nombre. Los errores de validación del esquema (por ejemplo, un RFC de más de
  20 caracteres) pueden incluir en el detalle de FastAPI el valor enviado por
  quien hizo la petición; ese detalle no se registra en bitácora.
- La lista pagina desde el inicio (`pagina`, `limite` de 1 a 500, `total`,
  `paginas` y rango `desde`/`hasta`), ordenada por nombre y RFC normalizado.

## Endpoints nuevos (servicio Contabilidad)

- `GET /api/v1/contabilidad/configuracion`
- `PUT /api/v1/contabilidad/configuracion`
  `{fecha_arranque, motivo, cuenta_transito_id?}`; sólo administrador o
  fiscalista.
- `GET /api/v1/contabilidad/terceros?solo_activos=&pagina=&limite=`
- `POST /api/v1/contabilidad/terceros`
  `{rfc, nombre, regimen_fiscal?, es_cliente?, es_proveedor?, es_otro?, activo?}`
- `PUT /api/v1/contabilidad/terceros/{tercero_id}`; sólo administrador o
  fiscalista para escribir.
- `POST/PUT /api/v1/contabilidad/cuentas` aceptan los campos nuevos del
  catálogo además de los existentes; las lecturas devuelven todos.

La bitácora registra `contabilidad_configuracion_guardada`,
`contabilidad_tercero_creado` y `contabilidad_tercero_editado`; las altas y
ediciones del catálogo conservan sus eventos previos. La matriz de permisos
para pólizas manuales queda definida en `contabilidad_base.py`
(`puede_capturar_borrador`, `puede_aprobar_manual`) para que H7-F2 la aplique
en sus endpoints: capturista captura borradores y nunca aprueba; aprueba un
fiscalista o administrador distinto de quien capturó.

## Permisos y bitácora

La aplicación conecta como `rol_app` con RLS forzado por `app.tenant_id`. La
bitácora es append-only: `rol_app` ya no tiene UPDATE/DELETE y un trigger
rechaza cualquier edición o borrado, incluido el dueño, salvo la cascada
administrativa al eliminar una empresa completa. La cadena firmada existente
se conserva y se verifica en `GET /api/v1/bitacora/verificar`.

Los usuarios que ya tienen eventos en la bitácora no se borran: intentar
eliminarlos choca con la llave `ON DELETE SET NULL` de la bitácora, porque ese
UPDATE también queda prohibido por el trigger append-only. Para retirar un
acceso se desactiva la cuenta o se elimina la empresa completa, que conserva
la excepción de cascada documentada en la 053. Borrar una empresa completa sí
funciona con jerarquía, configuración y eventos.

## Pruebas

`python engine/pruebas_base_contable.py` cubre esquema, RLS, catálogo de
balance sin cambiar resultados, jerarquía y agrupación, configuración con
roles e inmutabilidad, terceros duplicados/genéricos/aislamiento, paginación,
bitácora append-only, cadena firmada y reaplicación de 051–053.

**No incluido en esta fase:** pólizas, hechos contables, apertura, saldos,
asientos, IVA para pólizas, pagos, bancos y emisión SAT. El contenido final del
catálogo y los códigos agrupadores quedan para David/fiscalista y D2/D31.
