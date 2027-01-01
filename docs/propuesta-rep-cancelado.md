# Propuesta: REP cancelado (sin cambio de esquema en esta entrega)

**Problema:** `complementos_pago` no guarda el estatus del complemento de pago.
Una PPD pagada con un REP que después se cancela sigue acreditando su IVA; con
el caso de prueba de 1 160.00 (IVA 160.00) el libro sigue acreditando 160.00
aunque el REP esté cancelado. No se cambia el esquema todavía.

## Dónde guardar el estatus

Migración **aditiva** en la tabla `complementos_pago`:

```sql
ALTER TABLE complementos_pago
    ADD COLUMN IF NOT EXISTS estatus_sat text NOT NULL DEFAULT 'vigente',
    ADD COLUMN IF NOT EXISTS estatus_consultado_en timestamptz,
    ADD COLUMN IF NOT EXISTS estatus_motivo_cancelacion text;
```

- `estatus_sat`: `'vigente'`, `'cancelado'` (o el valor normalizado que use la
  consulta al SAT; en el libro se compara con prefijo `cancelad`).
- `estatus_consultado_en`: cuándo se supo el estatus (para distinguir dato local
  de consulta real y aplicar la misma vigencia de estatus que las facturas).
- `estatus_motivo_cancelacion`: motivo devuelto por el SAT, opcional.

No se toca `doctos_pago`: el estatus es del complemento completo, no de cada
documento relacionado. La migración es idempotente y tiene valor por omisión
para no romper filas existentes.

## Cómo consultarlo

- En la ingesta de REP (misma ruta que hoy guarda `complementos_pago`), guardar
  el estatus local del XML/descarga y, si se consulta al SAT, actualizar
  `estatus_sat`, `estatus_consultado_en` y el motivo.
- En `engine/iva.py`, al leer `complementos_pago` para pagos PPD:
  - excluir del cálculo los REP con `estatus_sat` que empiece con `cancelad`;
  - si un REP está cancelado, el docto no suma al pagado acumulado ni al IVA
    acreditable del periodo;
  - listar la exclusión en `excluidas` (o en una lista de pagos excluidos) con
    factura, UUID del REP, fecha de pago, importe e IVA y motivo «REP cancelado
    ante el SAT»;
  - la PPD vuelve a quedar pendiente por la parte no pagada con REP vigente.
- En `engine/verdad.py`, el hecho de pagos/IVA debe tratar un REP cancelado
  como respaldo no válido: no confirmar el pago ni el `iva_libro` por ese REP;
  dejarlo como no verificable o contradicho según el importe conciliado.
- En los avisos de PUE no aplica (los avisos son de facturas PUE, no de REP).
- En pruebas: caso PPD 1 160.00 (IVA 160.00) con REP vigente acredita 160.00;
  al marcar el mismo REP como cancelado deja de acreditar, el pendiente sube
  a 160.00 y la exclusión aparece con motivo e importe; al restaurarlo vuelve
  a 160.00. Probar también una PPD con dos REP donde solo uno se cancela.

## Alcance

Esta propuesta no se implementa en la entrega de recorrido v02. Queda para una
migración aditiva posterior con OK de Angel; no se ejecuta SQL en producción.
