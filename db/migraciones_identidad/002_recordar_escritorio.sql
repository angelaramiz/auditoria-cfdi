-- Sesiones recordadas del escritorio protegidas solo con passkey.
--
-- Un equipo recordado guarda un token opaco de larga vida (solo su hash) que
-- identifica a la cuenta y al servicio, pero no abre sesión por sí solo: para
-- entrar hay que completar una passkey de esta PC o de un móvil de confianza.
-- Las solicitudes de acceso y los tickets de registro de passkey son de un solo
-- uso y vencen en minutos.

CREATE TABLE IF NOT EXISTS cuentas_recordados (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cuenta_id      uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    servicio       text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    nombre_equipo  text NOT NULL,
    plataforma     text,
    token_hash     char(64) NOT NULL UNIQUE,
    creado_en      timestamptz NOT NULL DEFAULT now(),
    ultimo_uso_en  timestamptz NOT NULL DEFAULT now(),
    expira_en      timestamptz NOT NULL,
    revocado_en    timestamptz
);
CREATE INDEX IF NOT EXISTS cuentas_recordados_cuenta_idx ON cuentas_recordados (cuenta_id);

ALTER TABLE cuentas_credenciales
    ADD COLUMN IF NOT EXISTS recordado_id uuid REFERENCES cuentas_recordados(id) ON DELETE SET NULL;

-- metodo: 'pc' o 'movil' para acceso; 'registro' para crear la passkey de este equipo.
CREATE TABLE IF NOT EXISTS cuentas_recordar_solicitudes (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    recordado_id   uuid NOT NULL REFERENCES cuentas_recordados(id) ON DELETE CASCADE,
    cuenta_id      uuid NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    servicio       text NOT NULL CHECK (servicio IN ('auditoria', 'contabilidad')),
    metodo         text NOT NULL CHECK (metodo IN ('pc', 'movil', 'registro')),
    codigo_hash    char(64) NOT NULL UNIQUE,
    secreto_hash   char(64) NOT NULL,
    challenge      text NOT NULL,
    nombre_equipo  text NOT NULL,
    expira_en      timestamptz NOT NULL,
    aprobado_en    timestamptz,
    usado_en       timestamptz,
    entregado_en   timestamptz,
    creado_en      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cuentas_recordar_solicitudes_recordado_idx
    ON cuentas_recordar_solicitudes (recordado_id, creado_en DESC);
