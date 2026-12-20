-- Flujo de facturas en tiempo real, directorio de responsables y avisos por correo.
--
-- flujo_eventos guarda cada etapa real del procesamiento de una factura para que
-- el escritorio pueda dibujar su recorrido por los nodos sin recalcular nada.
-- flujo_avisos es la bandeja de salida: un aviso por factura auditada y área
-- responsable. El worker lo envía por SMTP y deja rastro de intentos y errores.
-- La contraseña del buzón saliente se guarda cifrada; la API nunca la devuelve.

CREATE TABLE flujo_responsables (
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    rol              text NOT NULL CHECK (rol IN ('proveedor', 'fiscalista', 'tesoreria', 'compras', 'rh', 'direccion', 'logistica')),
    nombre           text NOT NULL,
    email            text NOT NULL,
    activo           boolean NOT NULL DEFAULT true,
    actualizado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, rol)
);

ALTER TABLE flujo_responsables ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_responsables FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON flujo_responsables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_responsables TO rol_app;

CREATE TABLE flujo_eventos (
    id           bigserial PRIMARY KEY,
    tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    trabajo_id   uuid REFERENCES trabajos(id) ON DELETE SET NULL,
    uuid_cfdi    text,
    etapa        text NOT NULL CHECK (etapa IN ('recepcion', 'lectura', 'g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'dictamen')),
    estado       text NOT NULL,
    etiqueta     text,
    detalle      text,
    datos        jsonb NOT NULL DEFAULT '{}'::jsonb,
    creado_en    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX flujo_eventos_tenant_idx ON flujo_eventos (tenant_id, id DESC);
CREATE INDEX flujo_eventos_factura_idx ON flujo_eventos (tenant_id, uuid_cfdi, id DESC);
CREATE INDEX flujo_eventos_trabajo_idx ON flujo_eventos (tenant_id, trabajo_id);

ALTER TABLE flujo_eventos ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_eventos FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON flujo_eventos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_eventos TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE flujo_eventos_id_seq TO rol_app;

CREATE TABLE flujo_avisos (
    id                  bigserial PRIMARY KEY,
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    auditoria_id        uuid NOT NULL REFERENCES auditorias(id) ON DELETE CASCADE,
    uuid_cfdi           text NOT NULL,
    rol                 text NOT NULL CHECK (rol IN ('proveedor', 'fiscalista', 'tesoreria', 'compras', 'rh', 'direccion', 'logistica')),
    destinatario        text NOT NULL,
    remitente           text,
    asunto              text NOT NULL,
    cuerpo              text NOT NULL,
    hallazgos           jsonb NOT NULL DEFAULT '[]'::jsonb,
    estado              text NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN ('pendiente', 'enviando', 'enviado', 'fallido', 'omitido')),
    intentos            integer NOT NULL DEFAULT 0,
    ultimo_error        text,
    proximo_intento_en  timestamptz,
    reclamado_en        timestamptz,
    enviado_en          timestamptz,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, auditoria_id, rol)
);
CREATE INDEX flujo_avisos_tenant_idx ON flujo_avisos (tenant_id, id DESC);
CREATE INDEX flujo_avisos_pendientes_idx ON flujo_avisos (estado, proximo_intento_en, id)
    WHERE estado IN ('pendiente', 'enviando');

-- El despachador del worker reclama avisos de todas las empresas usando la
-- conexión de su dueño, igual que la cola de trabajos. Se deja ENABLE sin FORCE:
-- rol_app (la API, siempre con app.tenant_id) sí queda aislado por empresa.
ALTER TABLE flujo_avisos ENABLE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON flujo_avisos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_avisos TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE flujo_avisos_id_seq TO rol_app;

CREATE TABLE flujo_correo_config (
    tenant_id          uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    host               text NOT NULL,
    puerto             integer NOT NULL CHECK (puerto BETWEEN 1 AND 65535),
    usuario            text,
    password_cifrado   text,
    remitente_nombre   text NOT NULL DEFAULT 'Auditoría CFDI',
    remitente_email    text NOT NULL,
    seguridad          text NOT NULL DEFAULT 'ssl' CHECK (seguridad IN ('ssl', 'starttls', 'ninguna')),
    activo             boolean NOT NULL DEFAULT true,
    actualizado_por    uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en     timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE flujo_correo_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_correo_config FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON flujo_correo_config
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_correo_config TO rol_app;
