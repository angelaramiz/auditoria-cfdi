-- M7: tratamiento de IVA por factura (acreditable por omisión o no acreditable
-- con motivo). Lo captura el fiscalista o el administrador; el libro de IVA lo
-- usa para separar el IVA acreditable del que no lo es. Por omisión toda
-- factura recibida es acreditable.

CREATE TABLE iva_tratamiento_factura (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    tratamiento     text NOT NULL CHECK (tratamiento IN ('acreditable', 'no_acreditable')),
    motivo          text NOT NULL DEFAULT '',
    actualizado_por uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id)
);

ALTER TABLE iva_tratamiento_factura ENABLE ROW LEVEL SECURITY;
ALTER TABLE iva_tratamiento_factura FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON iva_tratamiento_factura
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON iva_tratamiento_factura TO rol_app;
