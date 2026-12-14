-- Rol de aplicación SIN privilegios de superusuario.
--
-- Un superusuario ignora RLS aunque la tabla tenga FORCE. Para que el
-- aislamiento sea real, la aplicación cambia a este rol al abrir cada sesión.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rol_app') THEN
        CREATE ROLE rol_app NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO rol_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rol_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO rol_app;

-- Lo que se cree después también queda accesible al rol.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rol_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO rol_app;
