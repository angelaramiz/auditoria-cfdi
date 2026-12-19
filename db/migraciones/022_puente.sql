-- Puente entre los servicios independientes de Auditoría y Contabilidad.
--
-- Cada servicio conserva su propia base y sigue operando solo. El puente
-- permite compartir datos cuando una empresa contrata los dos:
--
--   * puente_claves: tokens que ESTE servicio emite (solo guarda su hash)
--     para que el otro consulte los datos de la empresa.
--   * puente_conexiones: URL y token cifrado del servicio remoto al que este
--     servicio le jala datos (la conexión es siempre entre pares).
--   * puente_contabilidad: base contable por factura que Auditoría recibe de
--     Contabilidad para contrastar el hecho ``contabilidad`` de la verdad.

CREATE TABLE puente_claves (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    servicio    text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    etiqueta    text NOT NULL DEFAULT '',
    token_hash  char(64) NOT NULL UNIQUE,
    activo      boolean NOT NULL DEFAULT true,
    creado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en   timestamptz NOT NULL DEFAULT now(),
    usado_en    timestamptz
);
CREATE INDEX puente_claves_tenant_idx ON puente_claves (tenant_id, creado_en DESC);

CREATE TABLE puente_conexiones (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    servicio_remoto  text NOT NULL CHECK (servicio_remoto IN ('auditoria', 'contabilidad')),
    url              text NOT NULL,
    token_cifrado    text NOT NULL,
    activo           boolean NOT NULL DEFAULT true,
    sincronizado_en  timestamptz,
    ultimo_resultado jsonb,
    creado_por       uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en        timestamptz NOT NULL DEFAULT now(),
    actualizado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, servicio_remoto)
);

CREATE TABLE puente_contabilidad (
    id             bigserial PRIMARY KEY,
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_uuid   text NOT NULL,
    periodo_anio   integer NOT NULL,
    periodo_mes    integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    base_centavos  bigint NOT NULL,
    lineas         integer NOT NULL DEFAULT 0,
    cuentas        text[] NOT NULL DEFAULT '{}',
    sin_clasificar integer NOT NULL DEFAULT 0,
    origen         text NOT NULL DEFAULT 'contabilidad',
    importado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_uuid)
);
CREATE INDEX puente_contabilidad_periodo_idx
    ON puente_contabilidad (tenant_id, periodo_anio, periodo_mes);

ALTER TABLE puente_claves ENABLE ROW LEVEL SECURITY;
ALTER TABLE puente_claves FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON puente_claves
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE puente_conexiones ENABLE ROW LEVEL SECURITY;
ALTER TABLE puente_conexiones FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON puente_conexiones
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE puente_contabilidad ENABLE ROW LEVEL SECURITY;
ALTER TABLE puente_contabilidad FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON puente_contabilidad
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON puente_claves, puente_conexiones, puente_contabilidad TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE puente_contabilidad_id_seq TO rol_app;

-- Resuelve empresa y servicio de un token de enlace antes de fijar el tenant
-- en la conexión (mismo patrón que tenant_por_rfc para el login).
CREATE OR REPLACE FUNCTION puente_resolver_clave(p_hash text)
RETURNS TABLE (tenant_id uuid, servicio text, clave_id uuid, activo boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT c.tenant_id, c.servicio, c.id, c.activo
      FROM puente_claves c
     WHERE c.token_hash = p_hash
     LIMIT 1
$$;
REVOKE ALL ON FUNCTION puente_resolver_clave(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION puente_resolver_clave(text) TO rol_app;
