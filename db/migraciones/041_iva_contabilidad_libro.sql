-- Copia local del Libro de IVA en Contabilidad, aislada por empresa y periodo.
--
-- Auditoría sigue siendo la única fuente de cálculo. Contabilidad guarda aquí
-- la última copia íntegra recibida por el puente para poder mostrarla como
-- atrasada si Auditoría no responde; nunca se marca al día sin comparar la
-- huella con Auditoría en la consulta. Cada empresa solo ve y modifica su
-- propia copia (RLS forzado).

CREATE TABLE IF NOT EXISTS contabilidad_iva_libro (
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio     integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes      integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    payload          jsonb NOT NULL,
    hash_entradas    char(64) NOT NULL,
    base_fiscal      text NOT NULL,
    generado_en      timestamptz NOT NULL,
    recibido_en      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, periodo_anio, periodo_mes)
);

-- Idempotente también sobre una tabla creada por la versión anterior de la
-- 041: CREATE TABLE IF NOT EXISTS no agrega constraints nuevos.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conrelid = 'contabilidad_iva_libro'::regclass
           AND conname = 'contabilidad_iva_libro_hash_hex'
    ) THEN
        ALTER TABLE contabilidad_iva_libro
            ADD CONSTRAINT contabilidad_iva_libro_hash_hex
            CHECK (hash_entradas ~ '^[0-9a-f]{64}$');
    END IF;
END
$$;

ALTER TABLE contabilidad_iva_libro ENABLE ROW LEVEL SECURITY;
ALTER TABLE contabilidad_iva_libro FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON contabilidad_iva_libro;
CREATE POLICY aislamiento_tenant ON contabilidad_iva_libro
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON contabilidad_iva_libro TO rol_app;

-- Reversión (solo si se revierte la función; pierde la copia local):
-- DROP TABLE IF EXISTS contabilidad_iva_libro;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '041_iva_contabilidad_libro.sql';
