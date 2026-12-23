-- Entrega 4: cierre de mes contable con foto inmutable y versionada.
--
-- La foto de un mes cerrado guarda el estado de resultados, las pólizas, la
-- balanza y el Libro de IVA con su procedencia (o la marca explícita de que no
-- se incluyó IVA). Cada versión es una fila inmutable de cierres_contables:
-- rol_app solo puede leer e insertar, nunca editar ni borrar. El estado vivo
-- del periodo (cerrado o abierto, versión vigente) vive en
-- cierres_contables_estado y cada cierre o reapertura queda también en
-- cierres_contables_eventos.
--
-- Migración aditiva. La 042 sigue reservada y esta es la 044.

CREATE TABLE IF NOT EXISTS cierres_contables (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio      integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes       integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    version           integer NOT NULL CHECK (version >= 1),
    foto              jsonb NOT NULL CHECK (jsonb_typeof(foto) = 'object'),
    hash              char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    iva_incluido      boolean NOT NULL DEFAULT true,
    motivo_sin_iva    text,
    usuario_id        uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    usuario_email     text NOT NULL,
    usuario_nombre    text NOT NULL DEFAULT '',
    cerrado_en        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, periodo_anio, periodo_mes, version),
    CHECK (iva_incluido OR (motivo_sin_iva IS NOT NULL AND char_length(btrim(motivo_sin_iva)) > 0))
);
CREATE INDEX IF NOT EXISTS cierres_contables_periodo_idx
    ON cierres_contables (tenant_id, periodo_anio, periodo_mes, version DESC);

CREATE TABLE IF NOT EXISTS cierres_contables_estado (
    tenant_id          uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio       integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes        integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    estado             text NOT NULL DEFAULT 'abierto' CHECK (estado IN ('abierto', 'cerrado')),
    version_actual     integer,
    version_ultima     integer NOT NULL DEFAULT 0 CHECK (version_ultima >= 0),
    reabierto_por      uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    reabierto_en       timestamptz,
    motivo_reapertura  text,
    actualizado_en     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, periodo_anio, periodo_mes),
    CHECK (
        (estado = 'cerrado' AND version_actual IS NOT NULL AND version_actual >= 1)
        OR (estado = 'abierto' AND version_actual IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS cierres_contables_eventos (
    id            bigserial PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio  integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes   integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    version       integer NOT NULL CHECK (version >= 1),
    evento        text NOT NULL CHECK (evento IN ('cerrado', 'reabierto')),
    usuario_id    uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    usuario_email text NOT NULL DEFAULT '',
    motivo        text,
    detalle       jsonb NOT NULL DEFAULT '{}'::jsonb,
    creado_en     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cierres_contables_eventos_periodo_idx
    ON cierres_contables_eventos (tenant_id, periodo_anio, periodo_mes, id);

ALTER TABLE cierres_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE cierres_contables FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON cierres_contables;
CREATE POLICY aislamiento_tenant ON cierres_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE cierres_contables_estado ENABLE ROW LEVEL SECURITY;
ALTER TABLE cierres_contables_estado FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON cierres_contables_estado;
CREATE POLICY aislamiento_tenant ON cierres_contables_estado
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE cierres_contables_eventos ENABLE ROW LEVEL SECURITY;
ALTER TABLE cierres_contables_eventos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON cierres_contables_eventos;
CREATE POLICY aislamiento_tenant ON cierres_contables_eventos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

-- La foto es inmutable para la aplicación: sin UPDATE ni DELETE para rol_app,
-- además de RLS sin políticas de modificación. Los dueños/administradores de
-- base pueden mantener el esquema, pero la API nunca modifica una foto.
REVOKE UPDATE, DELETE, TRUNCATE ON cierres_contables FROM rol_app;
REVOKE UPDATE, DELETE, TRUNCATE ON cierres_contables_eventos FROM rol_app;
REVOKE DELETE, TRUNCATE ON cierres_contables_estado FROM rol_app;
GRANT SELECT, INSERT ON cierres_contables TO rol_app;
GRANT SELECT, INSERT ON cierres_contables_eventos TO rol_app;
GRANT SELECT, INSERT, UPDATE ON cierres_contables_estado TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE cierres_contables_eventos_id_seq TO rol_app;

-- Reversión (solo si se revierte la función; pierde las fotos de cierre):
-- DROP TABLE IF EXISTS cierres_contables_eventos;
-- DROP TABLE IF EXISTS cierres_contables_estado;
-- DROP TABLE IF EXISTS cierres_contables;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '044_cierre_mes_contable.sql';
