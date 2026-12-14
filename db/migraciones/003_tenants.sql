-- Ajuste de la tabla de empresas.
--
-- Lectura restringida a la empresa de la sesión, alta permitida porque el
-- aprovisionamiento ocurre antes de que exista un tenant en la conexión.
-- Insertar una empresa no filtra datos de otras; leerlas sí.

DROP POLICY IF EXISTS ver_solo_su_empresa ON tenants;

CREATE POLICY ver_su_empresa ON tenants
    FOR SELECT
    USING (id = nullif(current_setting('app.tenant_id', true), '')::uuid);

CREATE POLICY alta_de_empresa ON tenants
    FOR INSERT
    WITH CHECK (true);

-- Helper para no repetir el casteo en cada política y consulta.
CREATE OR REPLACE FUNCTION tenant_actual() RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT nullif(current_setting('app.tenant_id', true), '')::uuid
$$;
