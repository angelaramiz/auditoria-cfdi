-- Endurecimiento de identidad (cierre de M1).
--
-- - Bloqueo temporal tras intentos fallidos de contraseña.
-- - Passkeys / WebAuthn para step-up (confirmar y aprobar autorizaciones).
-- - Recuperación de contraseña con token de un solo uso emitido en consola.
-- - Secretos TOTP cifrados en reposo por la bóveda (misma columna, sobre cifrado).

ALTER TABLE usuarios
    ADD COLUMN intentos_fallidos integer NOT NULL DEFAULT 0,
    ADD COLUMN bloqueado_hasta timestamptz;

CREATE TABLE passkeys (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id     uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    nombre         text NOT NULL DEFAULT 'Passkey',
    credential_id  text NOT NULL UNIQUE,
    public_key     text NOT NULL,
    sign_count     bigint NOT NULL DEFAULT 0,
    creado_en      timestamptz NOT NULL DEFAULT now(),
    ultimo_uso_en  timestamptz,
    UNIQUE (tenant_id, credential_id)
);
CREATE INDEX passkeys_usuario_idx ON passkeys (usuario_id);

CREATE TABLE desafios_webauthn (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id       uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    proposito        text NOT NULL CHECK (proposito IN ('registro', 'confirmacion', 'aprobacion')),
    autorizacion_id  uuid REFERENCES autorizaciones(id) ON DELETE CASCADE,
    challenge        text NOT NULL,
    expira_en        timestamptz NOT NULL,
    usado_en         timestamptz,
    creado_en        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX desafios_usuario_idx ON desafios_webauthn (usuario_id, proposito, creado_en DESC);

CREATE TABLE recuperaciones_password (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    usuario_id  uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    token_hash  char(64) NOT NULL UNIQUE,
    expira_en   timestamptz NOT NULL,
    usada_en    timestamptz,
    creada_en   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX recuperaciones_usuario_idx ON recuperaciones_password (usuario_id);

DO $$
DECLARE
    tabla text;
BEGIN
    FOREACH tabla IN ARRAY ARRAY['passkeys', 'desafios_webauthn', 'recuperaciones_password']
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

GRANT SELECT, INSERT, UPDATE, DELETE ON passkeys, desafios_webauthn, recuperaciones_password TO rol_app;
