-- M4: canales de entrada. Claves por empresa para API/webhooks, configuración
-- cifrada de canales y cuarentena de envíos con firma inválida o remitente
-- desconocido.

ALTER TABLE trabajos ADD COLUMN sha256 char(64);
CREATE INDEX trabajos_tenant_sha_idx ON trabajos (tenant_id, sha256);

CREATE TABLE claves_canal (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    nombre        text NOT NULL,
    prefijo       text NOT NULL,
    clave_hash    char(64) NOT NULL UNIQUE,
    activa        boolean NOT NULL DEFAULT true,
    creada_por    uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en     timestamptz NOT NULL DEFAULT now(),
    ultimo_uso_en timestamptz,
    UNIQUE (tenant_id, prefijo)
);
CREATE INDEX claves_canal_prefijo_idx ON claves_canal (prefijo);
ALTER TABLE claves_canal ENABLE ROW LEVEL SECURITY;
ALTER TABLE claves_canal FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON claves_canal
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON claves_canal TO rol_app;

-- Cuarentena: tabla solo accesible por funciones SECURITY DEFINER. Un envío
-- desconocido no tiene empresa, por eso tenant_id puede ser NULL y solo el
-- operador de la base lo ve; los administradores de una empresa ven lo suyo.
CREATE TABLE cuarentena_canal (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid REFERENCES tenants(id) ON DELETE CASCADE,
    prefijo        text,
    motivo         text NOT NULL,
    nombre_archivo text,
    sha256         char(64),
    bytes          integer,
    origen         text,
    recibido_en    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX cuarentena_tenant_fecha_idx ON cuarentena_canal (tenant_id, recibido_en DESC);

CREATE OR REPLACE FUNCTION resolver_clave_canal(p_prefijo text, p_hash text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT tenant_id FROM claves_canal
     WHERE prefijo = p_prefijo AND clave_hash = p_hash AND activa
     LIMIT 1
$$;
REVOKE ALL ON FUNCTION resolver_clave_canal(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolver_clave_canal(text, text) TO rol_app;

CREATE OR REPLACE FUNCTION registrar_cuarentena(
    p_tenant uuid, p_prefijo text, p_motivo text, p_nombre text,
    p_sha256 text, p_bytes integer, p_origen text
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE v_id uuid;
BEGIN
    INSERT INTO cuarentena_canal (tenant_id, prefijo, motivo, nombre_archivo, sha256, bytes, origen)
    VALUES (p_tenant, left(p_prefijo, 80), left(p_motivo, 200), left(p_nombre, 200),
            left(p_sha256, 64), p_bytes, left(p_origen, 40))
    RETURNING id INTO v_id;
    RETURN v_id;
END
$$;
REVOKE ALL ON FUNCTION registrar_cuarentena(uuid, text, text, text, text, integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION registrar_cuarentena(uuid, text, text, text, text, integer, text) TO rol_app;

CREATE OR REPLACE FUNCTION listar_cuarentena(p_tenant uuid)
RETURNS TABLE (
    id uuid, prefijo text, motivo text, nombre_archivo text,
    sha256 char(64), bytes integer, origen text, recibido_en timestamptz
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT id, prefijo, motivo, nombre_archivo, sha256, bytes, origen, recibido_en
      FROM cuarentena_canal
     WHERE tenant_id = p_tenant
     ORDER BY recibido_en DESC
     LIMIT 100
$$;
REVOKE ALL ON FUNCTION listar_cuarentena(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION listar_cuarentena(uuid) TO rol_app;
