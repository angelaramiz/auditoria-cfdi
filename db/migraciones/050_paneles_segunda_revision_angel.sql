-- Segunda revisión según la decisión de Angel (25-dic-2026, 2:26-2:37 AM):
-- 1) La segunda revisión son dos pasos: nueva auditoría del sistema y después
--    confirmación de una persona distinta de quien dio el primer LISTO.
-- 2) Fecha prevista de cierre por empresa y mes; la segunda revisión inicia
--    5 días hábiles antes (configurable por empresa), con historial de cambios.
-- 3) Constancias de cierre en Auditoría y aviso de cierre de Contabilidad para
--    que Auditoría verifique el mes en bases separadas y rechace cambios si el
--    periodo está cerrado o no se puede verificar.
--
-- Migración aditiva. Reversa:
-- DROP TABLE IF EXISTS flujo_cierre_constancias;
-- DROP TABLE IF EXISTS flujo_cierre_contabilidad_aviso;
-- DROP TABLE IF EXISTS flujo_cierre_calendario_historial;
-- DROP TABLE IF EXISTS flujo_cierre_fechas;
-- DROP TABLE IF EXISTS flujo_cierre_parametros;
-- ALTER TABLE flujo_segunda_revision
--     DROP COLUMN IF EXISTS auditoria_sistema_id,
--     DROP COLUMN IF EXISTS huella_factura,
--     DROP COLUMN IF EXISTS sistema_version_reglas,
--     DROP COLUMN IF EXISTS sistema_ejecutada_en,
--     DROP COLUMN IF EXISTS sistema_resultado;
-- DROP TABLE IF EXISTS flujo_segunda_revision_auditoria;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '050_paneles_segunda_revision_angel.sql';

CREATE TABLE IF NOT EXISTS flujo_segunda_revision_auditoria (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id            uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid          text NOT NULL,
    auditoria_id          uuid,
    ejecutada_en          timestamptz NOT NULL DEFAULT now(),
    version_reglas        text NOT NULL,
    resultado             text NOT NULL,
    resultado_efectivo    text,
    hallazgos             jsonb NOT NULL DEFAULT '[]'::jsonb,
    bloqueos              jsonb NOT NULL DEFAULT '[]'::jsonb,
    huella_resultado      text NOT NULL,
    huella_factura        text NOT NULL,
    estado                text NOT NULL DEFAULT 'vigente'
                          CHECK (estado IN ('vigente', 'anulada', 'bloqueada')),
    anulada_por           uuid,
    anulada_en            timestamptz,
    motivo_anulacion      text
);
CREATE INDEX IF NOT EXISTS flujo_segunda_revision_auditoria_tenant_factura_idx
    ON flujo_segunda_revision_auditoria (tenant_id, factura_id, ejecutada_en DESC);
CREATE UNIQUE INDEX IF NOT EXISTS flujo_segunda_revision_auditoria_un_vigente_idx
    ON flujo_segunda_revision_auditoria (tenant_id, factura_id)
    WHERE estado = 'vigente';
ALTER TABLE flujo_segunda_revision_auditoria ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_segunda_revision_auditoria FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_segunda_revision_auditoria;
CREATE POLICY aislamiento_tenant ON flujo_segunda_revision_auditoria
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_segunda_revision_auditoria FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_segunda_revision_auditoria TO rol_app;

ALTER TABLE flujo_segunda_revision
    ADD COLUMN IF NOT EXISTS auditoria_sistema_id uuid REFERENCES flujo_segunda_revision_auditoria(id),
    ADD COLUMN IF NOT EXISTS huella_factura text,
    ADD COLUMN IF NOT EXISTS sistema_version_reglas text,
    ADD COLUMN IF NOT EXISTS sistema_ejecutada_en timestamptz,
    ADD COLUMN IF NOT EXISTS sistema_resultado text;

CREATE TABLE IF NOT EXISTS flujo_cierre_parametros (
    tenant_id                       uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    dias_habiles_segunda_revision   integer NOT NULL DEFAULT 5 CHECK (dias_habiles_segunda_revision BETWEEN 1 AND 30),
    actualizado_por                 uuid,
    actualizado_en                  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE flujo_cierre_parametros ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_cierre_parametros FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_cierre_parametros;
CREATE POLICY aislamiento_tenant ON flujo_cierre_parametros
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_cierre_parametros FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_cierre_parametros TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_cierre_fechas (
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    anio              integer NOT NULL CHECK (anio BETWEEN 2000 AND 2100),
    mes               integer NOT NULL CHECK (mes BETWEEN 1 AND 12),
    fecha_prevista    date NOT NULL,
    motivo            text,
    actualizado_por   uuid,
    actualizado_en    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, anio, mes)
);
ALTER TABLE flujo_cierre_fechas ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_cierre_fechas FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_cierre_fechas;
CREATE POLICY aislamiento_tenant ON flujo_cierre_fechas
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_cierre_fechas FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_cierre_fechas TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_cierre_calendario_historial (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    anio           integer,
    mes            integer,
    campo          text NOT NULL CHECK (campo IN ('fecha_prevista', 'dias_habiles')),
    valor_anterior text,
    valor_nuevo    text NOT NULL,
    motivo         text NOT NULL,
    usuario_id     uuid,
    usuario_email  text,
    creado_en      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS flujo_cierre_calendario_historial_tenant_idx
    ON flujo_cierre_calendario_historial (tenant_id, creado_en DESC);
ALTER TABLE flujo_cierre_calendario_historial ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_cierre_calendario_historial FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_cierre_calendario_historial;
CREATE POLICY aislamiento_tenant ON flujo_cierre_calendario_historial
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_cierre_calendario_historial FROM rol_app;
GRANT SELECT, INSERT ON flujo_cierre_calendario_historial TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_cierre_constancias (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    anio           integer NOT NULL CHECK (anio BETWEEN 2000 AND 2100),
    mes            integer NOT NULL CHECK (mes BETWEEN 1 AND 12),
    estado         text NOT NULL DEFAULT 'vigente'
                   CHECK (estado IN ('vigente', 'usada', 'liberada', 'vencida')),
    creada_en      timestamptz NOT NULL DEFAULT now(),
    expira_en      timestamptz NOT NULL,
    usada_en       timestamptz,
    liberada_en    timestamptz,
    resumen        jsonb NOT NULL,
    huella         text NOT NULL
);
CREATE INDEX IF NOT EXISTS flujo_cierre_constancias_tenant_periodo_idx
    ON flujo_cierre_constancias (tenant_id, anio, mes, estado);
ALTER TABLE flujo_cierre_constancias ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_cierre_constancias FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_cierre_constancias;
CREATE POLICY aislamiento_tenant ON flujo_cierre_constancias
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_cierre_constancias FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_cierre_constancias TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_cierre_contabilidad_aviso (
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    anio           integer NOT NULL CHECK (anio BETWEEN 2000 AND 2100),
    mes            integer NOT NULL CHECK (mes BETWEEN 1 AND 12),
    estado         text NOT NULL CHECK (estado IN ('abierto', 'cerrado')),
    version        integer,
    actualizado_en timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, anio, mes)
);
ALTER TABLE flujo_cierre_contabilidad_aviso ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_cierre_contabilidad_aviso FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_cierre_contabilidad_aviso;
CREATE POLICY aislamiento_tenant ON flujo_cierre_contabilidad_aviso
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_cierre_contabilidad_aviso FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_cierre_contabilidad_aviso TO rol_app;
