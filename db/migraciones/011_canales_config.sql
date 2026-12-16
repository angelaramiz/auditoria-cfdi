-- M4: complemento de canales. Origen del trabajo y configuración cifrada
-- (IMAP, mapeo de Excel, webhooks) por empresa.

ALTER TABLE trabajos ADD COLUMN origen text NOT NULL DEFAULT 'escritorio';

CREATE TABLE canales_config (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    tipo            text NOT NULL CHECK (tipo IN ('imap', 'excel_mapeo', 'webhook')),
    nombre          text NOT NULL,
    config_cifrada  text NOT NULL,
    activo          boolean NOT NULL DEFAULT true,
    actualizado_en  timestamptz NOT NULL DEFAULT now(),
    creado_en       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, tipo, nombre)
);

ALTER TABLE canales_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE canales_config FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON canales_config
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON canales_config TO rol_app;
