-- Regla de Angel (25-dic-2026): todo LISTO que después tenga un bloqueo
-- regresa a revisión (EXCEPCION) hasta que un rol autorizado lo revise y lo
-- vuelva a marcar LISTO con motivo. Aplica al LISTO automático y al manual.
--
-- * flujo_regresos_revision guarda el regreso vigente por factura, con el
--   bloqueo que lo causó, su origen (automático o manual), la fecha desde la
--   que está en revisión y el ajuste manual anterior si lo hubo. Al volver a
--   marcar LISTO con motivo el regreso pasa a 'revisado'; al deshacer el
--   ajuste relacionado pasa a 'anulado'. El historial no se borra.
-- * El índice funcional sobre lower(uuid_cfdi) permite abrir, reprocesar y
--   ajustar facturas cuyo folio se guardó en mayúsculas o mixto sin cambiar
--   el folio guardado (A1).
--
-- Migración aditiva. Reversa:
-- DROP INDEX IF EXISTS facturas_tenant_uuid_lower_idx;
-- DROP TABLE IF EXISTS flujo_regresos_revision;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '048_regresos_revision_uuid.sql';

CREATE TABLE IF NOT EXISTS flujo_regresos_revision (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id            uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid          text NOT NULL,
    origen                text NOT NULL CHECK (origen IN ('automatico', 'manual')),
    ajuste_id             uuid REFERENCES flujo_ajustes_manuales(id) ON DELETE SET NULL,
    auditoria_id          uuid REFERENCES auditorias(id) ON DELETE SET NULL,
    estado_anterior       text NOT NULL DEFAULT 'LISTO',
    bloqueos_detalle      jsonb NOT NULL DEFAULT '[]'::jsonb,
    desde                 timestamptz NOT NULL DEFAULT now(),
    estado                text NOT NULL DEFAULT 'vigente'
                          CHECK (estado IN ('vigente', 'revisado', 'anulado')),
    revisado_por          uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    revisado_en           timestamptz,
    ajuste_revision_id    uuid REFERENCES flujo_ajustes_manuales(id) ON DELETE SET NULL,
    motivo_revision       text
);
CREATE INDEX IF NOT EXISTS flujo_regresos_tenant_factura_idx
    ON flujo_regresos_revision (tenant_id, factura_id, desde DESC);
CREATE UNIQUE INDEX IF NOT EXISTS flujo_regresos_un_vigente_por_factura_idx
    ON flujo_regresos_revision (tenant_id, factura_id)
    WHERE estado = 'vigente';

ALTER TABLE flujo_regresos_revision ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_regresos_revision FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_regresos_revision;
CREATE POLICY aislamiento_tenant ON flujo_regresos_revision
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_regresos_revision TO rol_app;

CREATE INDEX IF NOT EXISTS facturas_tenant_uuid_lower_idx
    ON facturas (tenant_id, lower(uuid_cfdi));
