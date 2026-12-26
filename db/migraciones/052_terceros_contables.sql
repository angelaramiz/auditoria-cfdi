-- H7-F1.5 Base contable: terceros (clientes, proveedores y otros).
--
-- Un tercero se identifica por empresa y RFC normalizado (mayúsculas, sin
-- espacios); puede ser cliente y proveedor a la vez. Los RFC genéricos del
-- SAT se marcan es_generico y se muestran separados; no se consolidan con
-- terceros reales. No guarda movimientos ni saldos (eso llega en H7-F2/F3).
--
-- Reversa sin datos:
--   DROP TABLE IF EXISTS contabilidad_terceros;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '052_terceros_contables.sql';
--
-- Reversa con datos: NO se ejecuta DROP. Se exporta un respaldo verificable
-- (JSON/SQL con conteos y SHA-256), se conserva la tabla y se revoca toda
-- escritura a rol_app (sólo lectura) para impedir altas o cambios posteriores.

CREATE TABLE IF NOT EXISTS contabilidad_terceros (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    rfc_normalizado   text NOT NULL
                      CHECK (
                          rfc_normalizado = upper(rfc_normalizado)
                          AND rfc_normalizado !~ '[[:space:]]'
                          AND char_length(rfc_normalizado) BETWEEN 12 AND 13
                      ),
    nombre            text NOT NULL
                      CHECK (char_length(btrim(nombre)) BETWEEN 1 AND 200),
    regimen_fiscal    text
                      CHECK (regimen_fiscal IS NULL OR char_length(btrim(regimen_fiscal)) BETWEEN 1 AND 20),
    es_cliente        boolean NOT NULL DEFAULT false,
    es_proveedor      boolean NOT NULL DEFAULT false,
    es_otro           boolean NOT NULL DEFAULT false,
    es_generico       boolean NOT NULL DEFAULT false,
    activo            boolean NOT NULL DEFAULT true,
    creado_en         timestamptz NOT NULL DEFAULT now(),
    actualizado_en    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, rfc_normalizado),
    UNIQUE (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS contabilidad_terceros_nombre_idx
    ON contabilidad_terceros (tenant_id, activo, nombre);

ALTER TABLE contabilidad_terceros ENABLE ROW LEVEL SECURITY;
ALTER TABLE contabilidad_terceros FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON contabilidad_terceros;
CREATE POLICY aislamiento_tenant ON contabilidad_terceros
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

REVOKE ALL ON contabilidad_terceros FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON contabilidad_terceros TO rol_app;
