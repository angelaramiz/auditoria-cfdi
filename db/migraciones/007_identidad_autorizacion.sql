-- Identidad, sesiones, MFA y autorizaciones temporales.
--
-- Todo nace con tenant_id y RLS forzado, igual que el resto del esquema.
-- En sesiones y autorizaciones solo se guarda el hash SHA-256 del token.

CREATE TABLE usuarios (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    email            text NOT NULL CHECK (email = lower(email)),
    nombre           text NOT NULL,
    rol              text NOT NULL CHECK (rol IN ('administrador', 'fiscalista', 'auditor', 'capturista')),
    password_hash    text NOT NULL,
    mfa_secreto      text,
    mfa_activo       boolean NOT NULL DEFAULT false,
    mfa_ultimo_paso  bigint,
    activo           boolean NOT NULL DEFAULT true,
    creado_en        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, email)
);

CREATE TABLE sesiones (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id        uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    token_hash        char(64) NOT NULL UNIQUE,
    creada_en         timestamptz NOT NULL DEFAULT now(),
    expira_en         timestamptz NOT NULL,
    revocada_en       timestamptz,
    ultima_actividad  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sesiones_usuario_idx ON sesiones (usuario_id);

CREATE TABLE autorizaciones (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id         uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    sesion_id          uuid NOT NULL REFERENCES sesiones(id) ON DELETE CASCADE,
    accion             text NOT NULL,
    recurso            text,
    huella             char(64),
    proposito          text,
    estado             text NOT NULL DEFAULT 'pendiente'
                       CHECK (estado IN ('pendiente', 'espera_aprobacion', 'aprobada',
                                          'emitida', 'usada', 'rechazada', 'expirada', 'revocada')),
    token_hash         char(64) UNIQUE,
    requiere_aprobador boolean NOT NULL,
    aprobada_por       uuid REFERENCES usuarios(id),
    aprobada_en        timestamptz,
    expira_en          timestamptz NOT NULL,
    emitida_en         timestamptz,
    usada_en           timestamptz,
    creada_en          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX autorizaciones_sesion_idx ON autorizaciones (sesion_id);

CREATE TABLE bitacora (
    id          bigserial PRIMARY KEY,
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    evento      text NOT NULL,
    detalle     jsonb NOT NULL DEFAULT '{}'::jsonb,
    creado_en   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX bitacora_tenant_fecha_idx ON bitacora (tenant_id, creado_en DESC);

ALTER TABLE usuarios ENABLE ROW LEVEL SECURITY;
ALTER TABLE usuarios FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON usuarios
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE sesiones ENABLE ROW LEVEL SECURITY;
ALTER TABLE sesiones FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON sesiones
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE autorizaciones ENABLE ROW LEVEL SECURITY;
ALTER TABLE autorizaciones FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON autorizaciones
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE bitacora ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitacora FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON bitacora
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON usuarios, sesiones, autorizaciones, bitacora TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE bitacora_id_seq TO rol_app;

-- Resuelve el UUID de una empresa por RFC para el login. Solo devuelve el id.
-- SECURITY DEFINER para leer tenants antes de que exista tenant en la sesión.
CREATE OR REPLACE FUNCTION tenant_por_rfc(p_rfc text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT id FROM tenants WHERE upper(rfc) = upper(trim(p_rfc)) LIMIT 1
$$;
REVOKE ALL ON FUNCTION tenant_por_rfc(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenant_por_rfc(text) TO rol_app;
