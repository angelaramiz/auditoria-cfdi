-- Webhooks de salida: avisan al ERP de la empresa cuando una factura queda auditada.
--
-- webhooks_salida guarda por empresa la URL destino y el secreto de firma cifrado.
-- webhook_entregas es la cola de entregas: una por evento, webhook y resultado de
-- la factura; el worker la reclama, firma el cuerpo con HMAC-SHA256 y reintenta
-- los fallos transitorios con espera exponencial. rol_app queda aislado por
-- empresa; el despachador del worker usa la conexión de su dueño (ENABLE sin
-- FORCE), igual que flujo_avisos y la cola de trabajos.

CREATE TABLE webhooks_salida (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    url                 text NOT NULL,
    descripcion         text NOT NULL DEFAULT '',
    secreto_cifrado     text NOT NULL,
    activo              boolean NOT NULL DEFAULT true,
    creado_por          uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    ultimo_envio_en     timestamptz,
    ultimo_codigo_http  integer,
    ultimo_error        text
);
CREATE INDEX webhooks_salida_tenant_idx ON webhooks_salida (tenant_id, creado_en DESC);

ALTER TABLE webhooks_salida ENABLE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON webhooks_salida
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON webhooks_salida TO rol_app;

CREATE TABLE webhook_entregas (
    id                  uuid PRIMARY KEY,
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    webhook_id          uuid NOT NULL REFERENCES webhooks_salida(id) ON DELETE CASCADE,
    evento              text NOT NULL,
    recurso_id          text NOT NULL,
    dedupe_clave        text NOT NULL,
    payload             jsonb NOT NULL,
    estado              text NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN ('pendiente', 'enviando', 'enviado', 'fallido', 'omitido')),
    intentos            integer NOT NULL DEFAULT 0,
    proximo_intento_en  timestamptz NOT NULL DEFAULT now(),
    reclamado_en        timestamptz,
    ultimo_codigo_http  integer,
    ultimo_error        text,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    enviado_en          timestamptz,
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (webhook_id, dedupe_clave)
);
CREATE INDEX webhook_entregas_pendientes_idx ON webhook_entregas (estado, proximo_intento_en, creado_en)
    WHERE estado IN ('pendiente', 'enviando');
CREATE INDEX webhook_entregas_tenant_idx ON webhook_entregas (tenant_id, creado_en DESC);
CREATE INDEX webhook_entregas_webhook_idx ON webhook_entregas (webhook_id, creado_en DESC);

ALTER TABLE webhook_entregas ENABLE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON webhook_entregas
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_entregas TO rol_app;
