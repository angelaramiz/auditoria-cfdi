-- H7-F2: bloqueos persistentes de pólizas y estado del paquete de pagos v2.
--
-- Migración aditiva 057. Los casos que H7-F2 deja bloqueados por decisión
-- pendiente (D8–D11, D16, D27 y otros controles) se guardan en
-- ``polizas_bloqueos`` para que la bandeja y el cierre los muestren sin crear
-- pólizas parciales. ``puente_pagos_estado`` y ``eventos_puente`` quedan listos
-- para el transporte v2 de pagos por pago de H7-F1.6; con D27 abierta no se
-- procesan complementos con pagos en fechas distintas.
--
-- Reversa sin datos:
--   DROP TABLE IF EXISTS eventos_puente;
--   DROP TABLE IF EXISTS puente_pagos_estado;
--   DROP TABLE IF EXISTS polizas_bloqueos;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '057_puente_pagos_v2.sql';
-- Reversa con datos: exportar y revocar escritura a rol_app; no borrar.

CREATE TABLE IF NOT EXISTS polizas_bloqueos (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio     integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes      integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    origen_tipo      text NOT NULL CHECK (origen_tipo IN ('factura', 'complemento', 'manual', 'retencion')),
    origen_clave     text NOT NULL,
    factura_uuid     text,
    codigo           text NOT NULL,
    motivo           text NOT NULL,
    detalle          jsonb NOT NULL DEFAULT '{}'::jsonb,
    estado           text NOT NULL DEFAULT 'abierto' CHECK (estado IN ('abierto', 'resuelto')),
    creado_en        timestamptz NOT NULL DEFAULT now(),
    actualizado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, periodo_anio, periodo_mes, origen_tipo, origen_clave, codigo)
);
CREATE INDEX IF NOT EXISTS polizas_bloqueos_periodo_idx
    ON polizas_bloqueos (tenant_id, periodo_anio, periodo_mes, estado);

CREATE TABLE IF NOT EXISTS puente_pagos_estado (
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio     integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes      integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    version_paquete  integer NOT NULL CHECK (version_paquete >= 1),
    pagos_estado     text NOT NULL DEFAULT 'no_incluidos'
                     CHECK (pagos_estado IN ('incluidos', 'no_incluidos')),
    actualizado_en   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, periodo_anio, periodo_mes)
);

CREATE TABLE IF NOT EXISTS eventos_puente (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    evento_id        text NOT NULL,
    direccion        text NOT NULL CHECK (direccion IN ('salida', 'entrada')),
    tipo             text NOT NULL,
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    periodo_destino_anio integer CHECK (periodo_destino_anio BETWEEN 2000 AND 2100),
    periodo_destino_mes  integer CHECK (periodo_destino_mes BETWEEN 1 AND 12),
    estado           text NOT NULL DEFAULT 'pendiente'
                     CHECK (estado IN ('pendiente', 'entregado', 'error')),
    intentos         integer NOT NULL DEFAULT 0 CHECK (intentos >= 0),
    creado_en        timestamptz NOT NULL DEFAULT now(),
    actualizado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, evento_id, direccion)
);
CREATE INDEX IF NOT EXISTS eventos_puente_pendientes_idx
    ON eventos_puente (tenant_id, direccion, estado, creado_en);

ALTER TABLE polizas_bloqueos ENABLE ROW LEVEL SECURITY;
ALTER TABLE polizas_bloqueos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON polizas_bloqueos;
CREATE POLICY aislamiento_tenant ON polizas_bloqueos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE puente_pagos_estado ENABLE ROW LEVEL SECURITY;
ALTER TABLE puente_pagos_estado FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON puente_pagos_estado;
CREATE POLICY aislamiento_tenant ON puente_pagos_estado
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE eventos_puente ENABLE ROW LEVEL SECURITY;
ALTER TABLE eventos_puente FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON eventos_puente;
CREATE POLICY aislamiento_tenant ON eventos_puente
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

REVOKE ALL ON polizas_bloqueos, puente_pagos_estado, eventos_puente FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON polizas_bloqueos, puente_pagos_estado, eventos_puente TO rol_app;
