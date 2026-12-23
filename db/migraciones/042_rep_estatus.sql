-- Estatus del complemento de pago (REP) para el Libro de IVA.
--
-- complementos_pago no tenía estatus SAT propio. Para excluir un REP cancelado
-- del IVA acreditable sin deducirlo de la ausencia de pago, se guarda el
-- estatus normalizado (vigente/cancelado; el libro compara el prefijo
-- 'cancelad'), cuándo se consultó y el motivo de cancelación. La ingesta de un
-- REP existente no pisa estos campos: solo actualiza monto y fecha de pago.
-- Migración aditiva y reversible; las filas existentes quedan como vigentes.

ALTER TABLE complementos_pago
    ADD COLUMN IF NOT EXISTS estatus_sat text NOT NULL DEFAULT 'vigente',
    ADD COLUMN IF NOT EXISTS estatus_consultado_en timestamptz,
    ADD COLUMN IF NOT EXISTS estatus_motivo_cancelacion text;

-- Reversión (implica perder el estatus de REP guardado; respaldar primero):
-- ALTER TABLE complementos_pago
--     DROP COLUMN IF EXISTS estatus_motivo_cancelacion,
--     DROP COLUMN IF EXISTS estatus_consultado_en,
--     DROP COLUMN IF EXISTS estatus_sat;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '042_rep_estatus.sql';
