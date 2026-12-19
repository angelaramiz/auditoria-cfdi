-- Identidad base compartida por Auditoría y Contabilidad.
--
-- Vive en su propia base (por omisión `identidad`, en la misma instancia
-- PostgreSQL que los servicios). No tiene datos de empresa: una persona se
-- registra, configura su autenticación y vincula su teléfono de confianza
-- antes de que Soporte le instale un servicio y le dé de alta una empresa.
--
-- Aquí no hay RLS por empresa: el aislamiento es por `cuenta_id` (el que sale
-- del token de sesión) y las membresías solo dicen qué cuenta pertenece a qué
-- empresa de qué servicio; los datos fiscales siguen en la base de cada
-- servicio, protegidos por RLS.

-- --- Cuentas base -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS cuentas (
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
    creado_en         timestamptz NOT NULL DEFAULT now(),
    actualizado_en    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cuentas_sesiones (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id        uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    token_hash       char(64) NOT NULL UNIQUE,
    creada_en        timestamptz NOT NULL DEFAULT now(),
    expira_en        timestamptz NOT NULL,
    revocada_en      timestamptz,
    ultima_actividad timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cuentas_sesiones_cuenta_idx ON cuentas_sesiones (cuenta_id);

-- Desafíos WebAuthn de la cuenta (registro, acceso, vinculación y aprobación).
CREATE TABLE IF NOT EXISTS cuentas_desafios (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id    uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    servicio     text NOT NULL DEFAULT 'auditoria' CHECK (servicio IN ('auditoria', 'contabilidad')),
    proposito    text NOT NULL CHECK (proposito IN ('registro', 'acceso', 'vinculacion', 'aprobacion')),
    referencia   text,
    challenge    text NOT NULL,
    expira_en    timestamptz NOT NULL,
    usado_en     timestamptz,
    creado_en    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cuentas_desafios_cuenta_idx ON cuentas_desafios (cuenta_id, proposito, creado_en DESC);

-- --- Dispositivo de confianza ----------------------------------------------
-- Un dispositivo (por omisión el teléfono del responsable) con una credencial
-- WebAuthn por cada PWA donde se vinculó. Como una passkey pertenece a su
-- dominio, el mismo teléfono se vincula una vez en cada servicio que use.
CREATE TABLE IF NOT EXISTS cuentas_dispositivos (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id      uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    nombre         text NOT NULL,
    plataforma     text,
    estado         text NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente', 'vinculado', 'revocado')),
    confiable      boolean NOT NULL DEFAULT false,
    vinculado_en   timestamptz,
    ultimo_uso_en  timestamptz,
    revocado_en    timestamptz,
    creado_en      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cuentas_dispositivos_cuenta_idx ON cuentas_dispositivos (cuenta_id);

CREATE TABLE IF NOT EXISTS cuentas_credenciales (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id      uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    dispositivo_id uuid REFERENCES cuentas_dispositivos(id) ON DELETE CASCADE,
    servicio       text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    nombre         text NOT NULL DEFAULT 'Passkey',
    credential_id  text NOT NULL UNIQUE,
    public_key     text NOT NULL,
    sign_count     bigint NOT NULL DEFAULT 0,
    creado_en      timestamptz NOT NULL DEFAULT now(),
    ultimo_uso_en  timestamptz,
    revocado_en    timestamptz
);
CREATE INDEX IF NOT EXISTS cuentas_credenciales_cuenta_idx ON cuentas_credenciales (cuenta_id, servicio);

-- Códigos de un solo uso para vincular el teléfono desde la PWA de un servicio.
CREATE TABLE IF NOT EXISTS cuentas_vinculaciones (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id      uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    dispositivo_id uuid NOT NULL REFERENCES cuentas_dispositivos(id) ON DELETE CASCADE,
    servicio       text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    codigo_hash    char(64) NOT NULL UNIQUE,
    expira_en      timestamptz NOT NULL,
    usado_en       timestamptz,
    creado_en      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cuentas_vinculaciones_dispositivo_idx ON cuentas_vinculaciones (dispositivo_id);

-- --- Servicios instalados por el rol Dev ------------------------------------
CREATE TABLE IF NOT EXISTS cuentas_servicios (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id     uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    servicio      text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    estado        text NOT NULL DEFAULT 'instalado' CHECK (estado IN ('instalado', 'operativo')),
    notas         text,
    instalado_por text,
    instalado_en  timestamptz NOT NULL DEFAULT now(),
    operativo_por text,
    operativo_en  timestamptz,
    actualizado_en timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cuenta_id, servicio)
);

-- Vínculo entre una cuenta base y una empresa (tenant) de un servicio.
-- `tenant_id` y `usuario_local_id` viven en la base del servicio, por eso no
-- llevan llave foránea aquí.
CREATE TABLE IF NOT EXISTS cuentas_membresias (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id        uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    servicio         text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    tenant_id        uuid NOT NULL,
    usuario_local_id uuid NOT NULL,
    rol              text NOT NULL CHECK (rol IN ('administrador', 'fiscalista', 'auditor', 'capturista')),
    activo           boolean NOT NULL DEFAULT true,
    creado_por       text,
    creado_en        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cuenta_id, servicio, tenant_id)
);
CREATE INDEX IF NOT EXISTS cuentas_membresias_tenant_idx ON cuentas_membresias (servicio, tenant_id);

-- --- Técnicos de soporte (globales, con rol) --------------------------------
CREATE TABLE IF NOT EXISTS tecnicos (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email             text NOT NULL UNIQUE CHECK (email = lower(email)),
    nombre            text NOT NULL,
    password_hash     text NOT NULL,
    rol               text NOT NULL DEFAULT 'soporte' CHECK (rol IN ('soporte', 'dev', 'admin')),
    mfa_secreto       text,
    mfa_activo        boolean NOT NULL DEFAULT false,
    mfa_ultimo_paso   bigint,
    activo            boolean NOT NULL DEFAULT true,
    intentos_fallidos integer NOT NULL DEFAULT 0,
    bloqueado_hasta   timestamptz,
    creado_en         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tecnicos_sesiones (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tecnico_id       uuid NOT NULL REFERENCES tecnicos(id) ON DELETE CASCADE,
    token_hash       char(64) NOT NULL UNIQUE,
    creada_en        timestamptz NOT NULL DEFAULT now(),
    expira_en        timestamptz NOT NULL,
    revocada_en      timestamptz,
    ultima_actividad timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tecnicos_sesiones_tecnico_idx ON tecnicos_sesiones (tecnico_id);

-- --- Bitácora global de identidad -------------------------------------------
CREATE TABLE IF NOT EXISTS identidad_eventos (
    id         bigserial PRIMARY KEY,
    cuenta_id  uuid REFERENCES cuentas(id) ON DELETE SET NULL,
    tecnico_id uuid REFERENCES tecnicos(id) ON DELETE SET NULL,
    servicio   text,
    evento     text NOT NULL,
    detalle    jsonb NOT NULL DEFAULT '{}'::jsonb,
    creado_en  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS identidad_eventos_cuenta_idx ON identidad_eventos (cuenta_id, creado_en DESC);
