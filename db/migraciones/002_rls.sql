-- Aislamiento por empresa con Row Level Security.
--
-- Dos decisiones que evitan fugas:
--   FORCE: aplica la política también al dueño de la tabla. Sin esto, el usuario
--          de la aplicación, que es dueño, vería todo.
--   Fail closed: si no hay tenant en la sesión, no devuelve filas.

DO $$
DECLARE
    tabla text;
BEGIN
    FOREACH tabla IN ARRAY ARRAY[
        'facturas', 'conceptos', 'complementos_pago', 'doctos_pago',
        'cotizaciones', 'pagos', 'auditorias', 'hallazgos'
    ]
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tabla);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tabla);
        EXECUTE format($f$
            CREATE POLICY aislamiento_tenant ON %I
            USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
        $f$, tabla);
    END LOOP;
END
$$;

-- La tabla de empresas solo se lee para resolver el tenant actual.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;

CREATE POLICY ver_solo_su_empresa ON tenants
    USING (id = nullif(current_setting('app.tenant_id', true), '')::uuid);
