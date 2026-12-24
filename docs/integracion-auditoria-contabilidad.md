# Publicación y reversa de la integración Auditoría + Contabilidad (158c492)

Fecha: 24-dic-2026. Rama local de integración: `integracion/auditoria-contabilidad-158c492`.
Esta guía es un plan: **no se aplicó ninguna migración ni publicación en producción**.

## Alcance de la integración

La rama parte de `feat/contexto-duplicados-07ee2e5` (`14b0d3b`, las seis entregas)
y suma:

- Seguridad `31969dd` (`fix/seguridad-158c492`), con migraciones de identidad
  `005_sesion_dispositivo.sql` y `006_aprobacion_escritorio_vinculo.sql`.
- Filtros `a6e9739` (`fix/bandeja-filtros-contabilidad-158c492`), con la
  migración de negocio `039_auditoria_factura_indice.sql` y los ajustes de
  exportación 409, limpieza de periodo/buzón y guardas de UI.

Referencia fiscal `9bd48a6` ya es ancestro de `14b0d3b`. El recorrido `774c0c6`
no comparte ancestro directo, pero sus 851 líneas añadidas en sus 16 archivos
están presentes en `14b0d3b` (verificado línea por línea); no se volvió a
fusionar para no introducir conflictos falsos.

## Orden de publicación

**Auditoría CFDI y Contabilidad CFDI se publican juntas, desde el mismo commit
de la rama integrada.** No publicar solo una de las dos.

1. **Aviso y respaldo.** Programar ventana breve. Respaldar las tres bases:
   la de Auditoría, la de Contabilidad y la base compartida `identidad`
   (`pg_dump` o el respaldo administrado del proveedor). Resguardar también la
   llave de la bóveda (`AUDITORIA_BOVEDA_LLAVE`) fuera del respaldo.
2. **Aplicar migraciones de negocio.** En cada base de servicio (Auditoría y
   Contabilidad) ejecutar `python db/aplicar.py` con su `DATABASE_URL`, o dejar
   que el arranque de la imagen las aplique. Se aplican en orden las 6 nuevas:
   `039`, `040`, `041`, `043`, `044`, `045` (la `042` sigue reservada y no
   existe). Las 38 migraciones previas ya deben estar aplicadas.
3. **Migraciones de identidad.** Al arrancar se ejecuta `identidad.asegurar()`:
   aplica `005` y `006` sobre la base `identidad` compartida. La `006` usa
   `SET LOCAL lock_timeout = '5s'`: si hay una lectura larga sobre
   `cuentas_recordar_solicitudes`, la migración falla rápido y el arranque debe
   reintentarse; no hay que saltarla ni editarla.
4. **Publicar APIs y workers de ambos servicios con el mismo commit.** Volver a
   arrancar los cuatro procesos (API y worker de Auditoría; API y worker de
   Contabilidad). En Render, comprobar que ambos servicios quedaron en el
   commit nuevo; si no autodesplegaron, hacer Manual Deploy → Deploy latest
   commit en los dos.
5. **Verificación mínima tras publicar.**
   - `GET /salud` responde 200 `estado: ok` en ambos servicios, con worker vivo.
   - Login con segundo factor de una cuenta base en ambos servicios y acceso a
     empresa; probar que una sesión revocada deja de servir.
   - En Contabilidad: abrir un periodo completo, exportar pólizas, consultar
     Libro de IVA y banco (si el puente está configurado), y en un borrador
     incompleto confirmar que la exportación responde 409 con el mensaje de
     pólizas incompletas.
   - En Auditoría: bandeja de facturas, un webhook de salida y una carga de
     archivo de prueba.

### Compatibilidad de esquema

- Si una base de desarrollo o QA ya tiene aplicada la versión anterior de la
  `045` (FK simple), **hay que recrearla**: `CREATE TABLE IF NOT EXISTS` no
  cambia una FK existente. La `045` de esta rama ata `contextos_gastos` con la
  FK compuesta `(tenant_id, factura_id)` y RLS forzado. En producción la `045`
  anterior no está aplicada.
- La `041` también es idempotente sobre una tabla creada por su versión previa:
  añade la restricción de hash que falte mediante un bloque `DO`. **Aviso:** esa
  restricción (`contabilidad_iva_libro_hash_hex`, `CHECK (hash_entradas ~
  '^[0-9a-f]{64}$')`) valida las filas existentes; si una base de desarrollo o
  QA tiene filas previas de la versión `8947d93` con hashes cortos o no
  hexadecimales, la `041` falla con `CheckViolation` en
  `contabilidad_iva_libro_hash_hex`. En ese caso hay que vaciar o recrear
  `contabilidad_iva_libro` antes de aplicar la `041`. No aplica a producción
  porque la `041` nunca se ha aplicado allí.

## Tiempos medidos y candados

Medición local con PostgreSQL 16.16 (los servicios usan PostgreSQL 17 en
contenedores), base `mig_vacia` y base creada con el código `158c492` más
1,200 facturas, 1,200 conceptos, 50 clasificaciones manuales, 100 eventos de
bitácora, 1 pregunta y 6,000 auditorías. Tiempos en milisegundos por migración:

| Migración | Base vacía | Base `158c492` con datos |
|---|---:|---:|
| `039_auditoria_factura_indice.sql` | 7.8 ms | 11.9 ms |
| `040_puente_contabilidad_marca.sql` | 9.2 ms | 8.5 ms |
| `041_iva_contabilidad_libro.sql` | 14.3 ms | 12.4 ms |
| `043_desglose_impuestos_concepto.sql` | 36.2 ms | 35.0 ms |
| `044_cierre_mes_contable.sql` | 49.3 ms | 44.0 ms |
| `045_contexto_gastos_duplicados.sql` | 25.0 ms | 24.9 ms |
| `005_sesion_dispositivo.sql` (identidad) | n/a | 13.4 ms |
| `006_aprobacion_escritorio_vinculo.sql` (identidad) | n/a | 3.0 ms |

- Base vacía: `python db/aplicar.py` aplicó las 44 migraciones en 1,614.1 ms
  totales. La suma por migración es aproximada por el costo de abrir cada
  transacción.
- Base `158c492` con datos: las 38 migraciones viejas se aplicaron en
  1,723.7 ms; la actualización a la rama aplicó las 6 nuevas en 136.7 ms
  (suma de la columna derecha). Una segunda corrida de `db/aplicar.py` en
  ambas bases respondió `Nada pendiente.` La segunda corrida de identidad
  conservó 6 migraciones registradas.
- **Candado de la `039`:** `CREATE INDEX IF NOT EXISTS` sin `CONCURRENTLY`
  toma **`ShareLock` sobre `public.auditorias`** (comprobado en `pg_locks`
  dentro de una transacción revertida). Ese candado permite lecturas pero
  bloquea escrituras sobre `auditorias` mientras dura la creación del índice;
  el tiempo crece con el tamaño de la tabla. En esta prueba con 6,000
  auditorías fueron 11.9 ms; en una tabla grande conviene aplicarla en una
  ventana de mantenimiento o, si se autoriza, cambiar a `CONCURRENTLY`
  (requiere editar la migración, hoy no autorizado).
- La `043` también crea índices únicos en `facturas` y `conceptos` y añade una
  columna nullable con default `false`; toma candados `ShareLock` sobre
  `facturas` y `conceptos` durante la creación de índices (bloquea escrituras
  brevemente). La `044` crea tablas, funciones y triggers; la `045` crea
  `contextos_gastos` y reemplaza la restricción `CHECK` de
  `preguntas_contables.tipo`. Todos son cambios DDL breves sobre tablas
  pequeñas.

### Integridad comprobada en la actualización

- Antes y después de pasar de `158c492` a la rama se compararon huellas
  SHA-256 de todas las filas (columnas originales) de `facturas` (1,200),
  `conceptos` (1,200), `clasificaciones_manuales` (50), `bitacora` (100),
  `preguntas_contables` (1) y `cuentas`/dispositivos/credenciales/sesiones/
  recordados de identidad: **idénticas**.
- Las siete tablas nuevas de Contabilidad/Auditoría tienen RLS habilitado,
  RLS forzado y una política por empresa:
  `puente_contabilidad_periodos`, `contabilidad_iva_libro`,
  `concepto_impuestos`, `cierres_contables`, `cierres_contables_estado`,
  `cierres_contables_eventos` y `contextos_gastos`.
- **Código `158c492` sobre la base ya migrada:** las pruebas
  `engine/pruebas_api.py`, `engine/pruebas_contabilidad.py` y
  `engine/pruebas_identidad_base.py` del código `158c492` pasaron en verde
  sobre la base migrada y los datos históricos siguieron intactos. El código
  viejo es compatible porque todas las migraciones son aditivas: columnas
  nuevas nullable o con default, tablas nuevas, índices y restricciones
  ampliadas (`preguntas_contables.tipo` acepta además `duplicado`).

## Plan de reversa

### A. Revertir solo el código (base ya migrada) — recomendado si hay que volver atrás

1. Publicar en **ambos** servicios (API y worker de Auditoría y Contabilidad)
   el commit anterior `158c492`. No hace falta deshacer las migraciones.
2. El código `158c492` sigue funcionando sobre la base migrada (comprobado
   arriba): ignora las tablas y columnas nuevas y `db/aplicar.py` viejo
   responde `Nada pendiente.` porque las 039–045 ya constan en
   `migraciones_aplicadas`.
3. Los datos nuevos creados por la rama (fotos de cierre, copia del Libro en
   Contabilidad, contextos por factura, desglose por concepto, periodos del
   puente, etc.) permanecen en las tablas nuevas, aislados y sin afectar al
   código viejo. Al volver a desplegar la rama más adelante, siguen ahí.
4. Las columnas nuevas de identidad (`005`/`006`) son nullable o con default y
   el código `158c492` de identidad también funciona con ellas (comprobado).

### B. Reversa completa de esquema — solo con respaldo y autorización explícita

Si se decide retirar también el esquema nuevo, hacerlo en este orden:

1. Exportar o respaldar todo lo que se quiera conservar de las tablas nuevas
   (fotos de cierre, copia local del Libro, contextos, desglose por concepto).
2. Restaurar el respaldo previo de las bases de Auditoría, Contabilidad e
   `identidad` (opción más segura), o ejecutar a mano el SQL de reversa
   explícito de la subsección siguiente, en orden **estrictamente inverso**
   (`045 → 044 → 043 → 041 → 040 → 039` en negocio y `006 → 005` en
   identidad), borrando también sus nombres de
   `migraciones_aplicadas`/`identidad_migraciones`. Es destructivo: se pierden
   las fotos de cierre y los datos nuevos de esas tablas.
3. No renumerar ni editar migraciones para “cuadrar” una base revertida; si se
   vuelve a desplegar la rama, partir de una base limpia o recrear las tablas
   según el esquema de la rama.
4. Cualquier `DROP`, `DELETE` de control de migraciones o restauración sobre
   producción requiere OK explícito de Angel.

#### SQL de reversa del Plan B (orden inverso obligatorio)

Las migraciones `039`, `040`, `045`, `005` y `006` no traen comentarios de
reversión en su `.sql` y la lista anterior no cubría todas; no se editaron las
migraciones. El orden es obligatorio: la `045` debe revertirse antes que la
`043` porque `contextos_gastos_tenant_id_factura_id_fkey` depende del índice
único `facturas_tenant_id_id_uidx` de la `043`; al revés PostgreSQL falla con
`DependentObjectsStillExist`.

En cada base de servicio (Auditoría y Contabilidad), en una transacción y
conectado con el **usuario dueño de las tablas** (`auditoria` en producción,
que no es superusuario ni tiene `BYPASSRLS`). En la `045`, el `DELETE` de
preguntas de tipo `duplicado` suelta `FORCE` de RLS (sin deshabilitar RLS) y lo
restaura justo después, dentro de la misma transacción; con `FORCE` activo y
sin `app.tenant_id`, el dueño no vería ninguna fila.

```sql
-- 045_contexto_gastos_duplicados.sql
DROP TABLE IF EXISTS contextos_gastos;
-- Dueño de las tablas en producción (no superusuario ni BYPASSRLS): se suelta
-- FORCE (RLS sigue habilitado) para que el DELETE vea las filas y se restaura.
ALTER TABLE preguntas_contables NO FORCE ROW LEVEL SECURITY;
DELETE FROM preguntas_contables WHERE tipo = 'duplicado';
ALTER TABLE preguntas_contables FORCE ROW LEVEL SECURITY;
ALTER TABLE preguntas_contables DROP CONSTRAINT IF EXISTS preguntas_contables_tipo_check;
ALTER TABLE preguntas_contables
    ADD CONSTRAINT preguntas_contables_tipo_check
    CHECK (tipo IN ('clasificacion', 'contexto'));
DELETE FROM migraciones_aplicadas
 WHERE nombre = '045_contexto_gastos_duplicados.sql';

-- 044_cierre_mes_contable.sql
DROP TRIGGER IF EXISTS cierres_contables_estado_coherente_trg ON cierres_contables_estado;
DROP FUNCTION IF EXISTS cierres_contables_estado_coherente_fn();
DROP TRIGGER IF EXISTS cierres_contables_version_consecutiva_trg ON cierres_contables;
DROP FUNCTION IF EXISTS cierres_contables_version_consecutiva_fn();
DROP TABLE IF EXISTS cierres_contables_eventos;
DROP TABLE IF EXISTS cierres_contables_estado;
DROP TABLE IF EXISTS cierres_contables;
DELETE FROM migraciones_aplicadas WHERE nombre = '044_cierre_mes_contable.sql';

-- 043_desglose_impuestos_concepto.sql
DROP TABLE IF EXISTS concepto_impuestos;
ALTER TABLE facturas DROP COLUMN IF EXISTS desglose_impuestos;
DROP INDEX IF EXISTS conceptos_tenant_factura_id_id_uidx;
DROP INDEX IF EXISTS facturas_tenant_id_id_uidx;
DELETE FROM migraciones_aplicadas WHERE nombre = '043_desglose_impuestos_concepto.sql';

-- 041_iva_contabilidad_libro.sql
DROP TABLE IF EXISTS contabilidad_iva_libro;
DELETE FROM migraciones_aplicadas WHERE nombre = '041_iva_contabilidad_libro.sql';

-- 040_puente_contabilidad_marca.sql
DROP TABLE IF EXISTS puente_contabilidad_periodos;
ALTER TABLE puente_contabilidad
    DROP COLUMN IF EXISTS paquete_completo,
    DROP COLUMN IF EXISTS paquete_pendientes;
DELETE FROM migraciones_aplicadas WHERE nombre = '040_puente_contabilidad_marca.sql';

-- 039_auditoria_factura_indice.sql
DROP INDEX IF EXISTS auditorias_factura_ejecutada_idx;
DELETE FROM migraciones_aplicadas WHERE nombre = '039_auditoria_factura_indice.sql';
```

En la base `identidad`, en una transacción (orden `006 → 005`):

```sql
-- 006_aprobacion_escritorio_vinculo.sql
ALTER TABLE cuentas_recordar_solicitudes
    DROP COLUMN IF EXISTS aprobado_credencial_id,
    DROP COLUMN IF EXISTS aprobado_dispositivo_id;
DELETE FROM identidad_migraciones
 WHERE nombre = '006_aprobacion_escritorio_vinculo.sql';

-- 005_sesion_dispositivo.sql
DROP INDEX IF EXISTS cuentas_sesiones_dispositivo_idx;
DROP INDEX IF EXISTS cuentas_sesiones_credencial_idx;
ALTER TABLE cuentas_sesiones
    DROP COLUMN IF EXISTS dispositivo_id,
    DROP COLUMN IF EXISTS credencial_id;
DELETE FROM identidad_migraciones WHERE nombre = '005_sesion_dispositivo.sql';
```

### Riesgos de mezclar versiones

La rama nueva espera las migraciones aplicadas y el código `158c492` no las
necesita, pero la rama nueva sí necesita las columnas/tablas nuevas. Por eso
el orden correcto es migrar y publicar ambos servicios juntos; si se revierte,
revertir ambos servicios al mismo commit.
