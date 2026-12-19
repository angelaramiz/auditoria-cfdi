-- Soporte técnico, agentes CLI y aprobaciones desde el móvil (PWA).
--
-- Tres piezas nuevas, sin tocar la identidad existente:
--   * tecnicos_soporte / sesiones_soporte: cuentas del equipo de soporte
--     (ámbito proveedor, sin empresa) que dan de alta empresas, usuarios,
--     e.firma en la bóveda y claves de agente. El usuario final solo inicia
--     sesión con lo que el técnico dejó configurado.
--   * agentes_api: claves de API por empresa para agentes/CLI. La clave se
--     muestra una vez; aquí solo queda su SHA-256. Los permisos acotados son
--     'lectura' y 'solicitar' (pedir acciones que un humano aprueba).
--   * agentes_solicitudes y desafios_aprobacion: acciones propuestas por un
--     agente que un responsable humano (administrador) aprueba o rechaza
--     desde la PWA con TOTP o passkey (biometría). La ejecución consume la
--     solicitud una sola vez.

-- --- Soporte técnico --------------------------------------------------------
CREATE TABLE tecnicos_soporte (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email             text NOT NULL UNIQUE CHECK (email = lower(email)),
    nombre            text NOT NULL,
    password_hash     text NOT NULL,
    mfa_secreto       text,
    mfa_activo        boolean NOT NULL DEFAULT false,
    mfa_ultimo_paso   bigint,
    activo            boolean NOT NULL DEFAULT true,
    intentos_fallidos integer NOT NULL DEFAULT 0,
    bloqueado_hasta   timestamptz,
    creado_en         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sesiones_soporte (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tecnico_id       uuid NOT NULL REFERENCES tecnicos_soporte(id) ON DELETE CASCADE,
    token_hash       char(64) NOT NULL UNIQUE,
    creada_en        timestamptz NOT NULL DEFAULT now(),
    expira_en        timestamptz NOT NULL,
    revocada_en      timestamptz,
    ultima_actividad timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sesiones_soporte_tecnico_idx ON sesiones_soporte (tecnico_id);

-- --- Agentes CLI ------------------------------------------------------------
CREATE TABLE agentes_api (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id            uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    nombre               text NOT NULL,
    descripcion          text,
    permisos             text[] NOT NULL DEFAULT ARRAY['lectura', 'solicitar']::text[],
    token_hash           char(64) NOT NULL UNIQUE,
    activo               boolean NOT NULL DEFAULT true,
    creado_por_tecnico   uuid REFERENCES tecnicos_soporte(id) ON DELETE SET NULL,
    creado_en            timestamptz NOT NULL DEFAULT now(),
    revocado_en          timestamptz,
    ultimo_uso_en        timestamptz,
    UNIQUE (tenant_id, nombre),
    CHECK (permisos <@ ARRAY['lectura', 'solicitar']::text[])
);
CREATE INDEX agentes_api_tenant_idx ON agentes_api (tenant_id);

CREATE TABLE agentes_solicitudes (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    agente_id       uuid NOT NULL REFERENCES agentes_api(id) ON DELETE CASCADE,
    accion          text NOT NULL,
    recurso         text NOT NULL,
    descripcion     text,
    datos           jsonb NOT NULL DEFAULT '{}'::jsonb,
    estado          text NOT NULL DEFAULT 'pendiente'
                    CHECK (estado IN ('pendiente', 'aprobada', 'rechazada', 'usada', 'expirada', 'revocada')),
    aprobada_por    uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    aprobada_en     timestamptz,
    metodo          text,
    motivo_rechazo  text,
    expira_en       timestamptz NOT NULL,
    usada_en        timestamptz,
    creada_en       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX agentes_solicitudes_tenant_estado_idx
    ON agentes_solicitudes (tenant_id, estado, creada_en DESC);

CREATE TABLE desafios_aprobacion (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id   uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    solicitud_id uuid NOT NULL REFERENCES agentes_solicitudes(id) ON DELETE CASCADE,
    challenge    text NOT NULL,
    expira_en    timestamptz NOT NULL,
    usado_en     timestamptz,
    creado_en    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX desafios_aprobacion_solicitud_idx ON desafios_aprobacion (solicitud_id);

-- --- Aislamiento por empresa (RLS forzado) ---------------------------------
DO $$
DECLARE
    tabla text;
BEGIN
    FOREACH tabla IN ARRAY ARRAY['agentes_api', 'agentes_solicitudes', 'desafios_aprobacion']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tabla);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tabla);
        EXECUTE format($f$
            CREATE POLICY aislamiento_tenant ON %I
                USING (tenant_id = tenant_actual())
                WITH CHECK (tenant_id = tenant_actual())
        $f$, tabla);
    END LOOP;
END
$$;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    tecnicos_soporte, sesiones_soporte, agentes_api, agentes_solicitudes, desafios_aprobacion
TO rol_app;

-- Resuelve la empresa de un agente por el hash de su clave (lookup previo a
-- fijar app.tenant_id). Solo devuelve el UUID de la empresa.
CREATE OR REPLACE FUNCTION agente_tenant_por_token(p_hash text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT tenant_id FROM agentes_api
    WHERE token_hash = p_hash AND activo AND revocado_en IS NULL
    LIMIT 1
$$;
REVOKE ALL ON FUNCTION agente_tenant_por_token(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agente_tenant_por_token(text) TO rol_app;

-- Listado de empresas para el panel de soporte (ámbito proveedor).
CREATE OR REPLACE FUNCTION soporte_empresas()
RETURNS TABLE (
    id         uuid,
    nombre     text,
    rfc        text,
    creado_en  timestamptz,
    usuarios   bigint,
    agentes    bigint
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT t.id, t.nombre, t.rfc, t.creado_en,
           (SELECT count(*) FROM usuarios u WHERE u.tenant_id = t.id),
           (SELECT count(*) FROM agentes_api a WHERE a.tenant_id = t.id AND a.revocado_en IS NULL)
    FROM tenants t
    ORDER BY t.creado_en DESC, t.nombre
$$;
REVOKE ALL ON FUNCTION soporte_empresas() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION soporte_empresas() TO rol_app;
