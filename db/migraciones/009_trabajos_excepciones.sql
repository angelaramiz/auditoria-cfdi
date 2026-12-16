-- M2: trabajos en cola y seguimiento de excepciones.
--
-- La cola vive en la base para que la API y el worker compartan la misma
-- imagen y el mismo estado. El worker reclama con FOR UPDATE SKIP LOCKED.

CREATE TABLE trabajos (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id   uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    tipo         text NOT NULL DEFAULT 'importacion',
    estado       text NOT NULL DEFAULT 'pendiente'
                 CHECK (estado IN ('pendiente', 'procesando', 'terminado', 'fallido')),
    progreso     integer NOT NULL DEFAULT 0 CHECK (progreso BETWEEN 0 AND 100),
    parametros   jsonb NOT NULL DEFAULT '{}'::jsonb,
    resultado    jsonb,
    error        text,
    intentos     integer NOT NULL DEFAULT 0,
    creado_en    timestamptz NOT NULL DEFAULT now(),
    iniciado_en  timestamptz,
    terminado_en timestamptz
);
CREATE INDEX trabajos_tenant_estado_idx ON trabajos (tenant_id, estado, creado_en);
CREATE INDEX trabajos_cola_idx ON trabajos (estado, creado_en) WHERE estado = 'pendiente';

ALTER TABLE trabajos ENABLE ROW LEVEL SECURITY;
ALTER TABLE trabajos FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON trabajos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON trabajos TO rol_app;

-- Nota y trazabilidad al marcar una excepción (hallazgo) como revisada o resuelta.
ALTER TABLE hallazgos
    ADD COLUMN nota text,
    ADD COLUMN actualizado_en timestamptz,
    ADD COLUMN actualizado_por uuid REFERENCES usuarios(id) ON DELETE SET NULL;
