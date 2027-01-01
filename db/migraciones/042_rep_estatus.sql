-- 042: estatus de REP ante el SAT, vínculo manual de notas a PPD y lugar de
-- expedición del emisor (para el control de tasa 8% de región fronteriza).
--
-- Migración aditiva e idempotente. La 042 estaba reservada para el estatus del
-- REP; se aprueba como parte de H1-F2 (criterios REP-1 a REP-5, A6 y caso 12).
-- No modifica importes por sí sola: el Libro de IVA (engine/iva.py) usa estos
-- datos para aplicar los criterios aprobados por Ángel el 27-dic-2026.

ALTER TABLE facturas
    ADD COLUMN IF NOT EXISTS lugar_expedicion varchar(5) NOT NULL DEFAULT '';

ALTER TABLE complementos_pago
    ADD COLUMN IF NOT EXISTS estatus_sat text,
    ADD COLUMN IF NOT EXISTS estatus_consultado_en timestamptz,
    ADD COLUMN IF NOT EXISTS estatus_motivo_cancelacion text;

-- Historial de consultas de estatus de un REP. El estatus vigente también se
-- copia en complementos_pago.estatus_sat; el historial permite aplicar REP-4
-- (un "no encontrado" solo impide acreditar si se repite en segunda consulta
-- en otra fecha y no está vigente/cancelado).
CREATE TABLE IF NOT EXISTS sat_estatus_rep (
    id              bigserial PRIMARY KEY,
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    complemento_id  uuid NOT NULL REFERENCES complementos_pago(id) ON DELETE CASCADE,
    uuid_rep        text NOT NULL,
    estado          text NOT NULL CHECK (estado IN ('vigente', 'cancelado', 'no_encontrado')),
    codigo          text,
    mensaje         text,
    consultado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    consultado_en   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sat_estatus_rep_idx
    ON sat_estatus_rep (tenant_id, complemento_id, consultado_en DESC);

ALTER TABLE sat_estatus_rep ENABLE ROW LEVEL SECURITY;
ALTER TABLE sat_estatus_rep FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON sat_estatus_rep;
CREATE POLICY aislamiento_tenant ON sat_estatus_rep
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON sat_estatus_rep TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE sat_estatus_rep_id_seq TO rol_app;

-- Vínculo manual de una nota de crédito recibida con una PPD recibida (A6).
-- El Libro la trata como relacionada aunque el CFDI no traiga uuid_relacionado.
CREATE TABLE IF NOT EXISTS iva_nota_vinculos (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    nota_id         uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    creado_por      uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, nota_id),
    CHECK (nota_id <> factura_id)
);
CREATE INDEX IF NOT EXISTS iva_nota_vinculos_factura_idx
    ON iva_nota_vinculos (tenant_id, factura_id);

ALTER TABLE iva_nota_vinculos ENABLE ROW LEVEL SECURITY;
ALTER TABLE iva_nota_vinculos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON iva_nota_vinculos;
CREATE POLICY aislamiento_tenant ON iva_nota_vinculos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON iva_nota_vinculos TO rol_app;

-- Reversión (solo si se revierte la función; pierde vínculos e historial):
-- DROP TABLE IF EXISTS iva_nota_vinculos;
-- DROP TABLE IF EXISTS sat_estatus_rep;
-- ALTER TABLE complementos_pago DROP COLUMN IF EXISTS estatus_motivo_cancelacion,
--     DROP COLUMN IF EXISTS estatus_consultado_en, DROP COLUMN IF EXISTS estatus_sat;
-- ALTER TABLE facturas DROP COLUMN IF EXISTS lugar_expedicion;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '042_rep_estatus.sql';
