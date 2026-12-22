-- Correo entrante visible: un registro por cada mensaje que el worker revisa
-- en un buzón IMAP, con su remitente, asunto, adjuntos y resultado (facturas
-- encoladas o motivo de cuarentena). No guarda el cuerpo del correo: solo los
-- metadatos necesarios para mostrarlo en la bandeja de "Correo entrante".

CREATE TABLE correo_mensajes (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    config_id      uuid NOT NULL REFERENCES canales_config(id) ON DELETE CASCADE,
    carpeta        text NOT NULL DEFAULT 'INBOX',
    uid            text NOT NULL,
    message_id     text,
    remitente      text,
    asunto         text,
    fecha_correo   timestamptz,
    tamano         integer,
    estado         text NOT NULL CHECK (estado IN ('procesado', 'cuarentena')),
    motivo         text,
    detalle        text,
    adjuntos       jsonb NOT NULL DEFAULT '[]'::jsonb,
    encolados      integer NOT NULL DEFAULT 0,
    duplicados     integer NOT NULL DEFAULT 0,
    rechazados     integer NOT NULL DEFAULT 0,
    facturas       jsonb NOT NULL DEFAULT '[]'::jsonb,
    rechazos       jsonb NOT NULL DEFAULT '[]'::jsonb,
    revisado_en    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (config_id, carpeta, uid)
);
CREATE INDEX correo_mensajes_tenant_fecha_idx ON correo_mensajes (tenant_id, revisado_en DESC);
CREATE INDEX correo_mensajes_config_fecha_idx ON correo_mensajes (config_id, revisado_en DESC);

ALTER TABLE correo_mensajes ENABLE ROW LEVEL SECURITY;
ALTER TABLE correo_mensajes FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON correo_mensajes
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON correo_mensajes TO rol_app;
