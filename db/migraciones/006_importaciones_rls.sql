-- Aislamiento de las tablas nuevas, con el mismo criterio que el resto:
-- FORCE para que aplique también al dueño y fail closed si no hay tenant.

DO $$
DECLARE
    tabla text;
BEGIN
    FOREACH tabla IN ARRAY ARRAY['importaciones', 'importacion_archivos']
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
