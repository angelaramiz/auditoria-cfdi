-- M5: bóveda de secretos por empresa (FIEL, CIEC, llaves de PAC) y cadena
-- firmada de la bitácora. El contenido de la bóveda solo se guarda cifrado
-- con el sobre híbrido post-cuántico; la API nunca lo devuelve.

CREATE TABLE secretos_boveda (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    tipo                text NOT NULL CHECK (tipo IN ('fiel', 'ciec', 'pac_llaves')),
    nombre              text NOT NULL,
    huella_sha256       char(64) NOT NULL,
    tamano              integer NOT NULL,
    contenido_cifrado   text NOT NULL,
    metadata            jsonb NOT NULL DEFAULT '{}'::jsonb,
    creado_por          uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, tipo)
);

ALTER TABLE secretos_boveda ENABLE ROW LEVEL SECURITY;
ALTER TABLE secretos_boveda FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON secretos_boveda
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON secretos_boveda TO rol_app;

ALTER TABLE bitacora
    ADD COLUMN hash_previo char(64),
    ADD COLUMN hash char(64),
    ADD COLUMN firma text;
CREATE INDEX bitacora_hash_idx ON bitacora (tenant_id, id);
