-- Correcciones N1-N7 y segunda revisión obligatoria antes de cerrar el mes.
--
-- 1) flujo_segunda_revision: segundo LISTO separado del primero, con quién o
--    qué lo dio, cuándo, motivo y huella del resultado. No sustituye al primer
--    LISTO ni toca el XML. Solo hay una revisión vigente por factura; al
--    invalidarse se conserva el historial como 'anulada'.
-- 2) flujo_pasadas_panel: marca de pasadas posteriores a migraciones (por
--    ejemplo la reauditoría única de facturas LISTO históricas).
-- 3) Índice del historial SAT por factura para la bandeja y el análisis (N1).
--    Se consulta la última consulta con factura_id en vez de lower(uuid_cfdi).
-- 4) rol_app ya no puede borrar filas del historial de regresos ni cambiar
--    sus datos originales; la API solo necesita insertar y marcar los campos
--    de revisión o anulación.
--
-- Migración aditiva. Reversa:
-- GRANT DELETE, UPDATE ON flujo_regresos_revision TO rol_app;
-- DROP INDEX IF EXISTS sat_estatus_cfdi_factura_idx;
-- DROP TABLE IF EXISTS flujo_pasadas_panel;
-- DROP TABLE IF EXISTS flujo_segunda_revision;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '049_paneles_revision_cierre.sql';

CREATE TABLE IF NOT EXISTS flujo_segunda_revision (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id            uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid          text NOT NULL,
    origen                text NOT NULL DEFAULT 'usuario'
                          CHECK (origen IN ('usuario', 'sistema')),
    otorgado_por          uuid,
    otorgado_por_email    text,
    otorgado_por_nombre   text,
    otorgado_en           timestamptz NOT NULL DEFAULT now(),
    motivo                text,
    huella_resultado      text NOT NULL,
    estado                text NOT NULL DEFAULT 'vigente'
                          CHECK (estado IN ('vigente', 'anulada')),
    anulado_por           uuid,
    anulado_por_email     text,
    anulado_en            timestamptz,
    motivo_anulacion      text
);
CREATE INDEX IF NOT EXISTS flujo_segunda_revision_tenant_factura_idx
    ON flujo_segunda_revision (tenant_id, factura_id, otorgado_en DESC);
CREATE UNIQUE INDEX IF NOT EXISTS flujo_segunda_revision_un_vigente_idx
    ON flujo_segunda_revision (tenant_id, factura_id)
    WHERE estado = 'vigente';

ALTER TABLE flujo_segunda_revision ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_segunda_revision FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_segunda_revision;
CREATE POLICY aislamiento_tenant ON flujo_segunda_revision
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_segunda_revision FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_segunda_revision TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_pasadas_panel (
    clave          text PRIMARY KEY,
    completada_en  timestamptz NOT NULL DEFAULT now(),
    detalle        jsonb NOT NULL DEFAULT '{}'::jsonb
);
REVOKE ALL ON flujo_pasadas_panel FROM rol_app;

CREATE INDEX IF NOT EXISTS sat_estatus_cfdi_factura_idx
    ON sat_estatus_cfdi (tenant_id, factura_id, consultado_en DESC, id DESC);

REVOKE DELETE, UPDATE ON flujo_regresos_revision FROM rol_app;
GRANT UPDATE (
    estado, revisado_por, revisado_en, ajuste_revision_id, motivo_revision
) ON flujo_regresos_revision TO rol_app;
