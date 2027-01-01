-- H7-F1.5 Base contable: bitácora append-only.
--
-- La bitácora encadenada y firmada (migraciones 012 y 030) sólo admite altas.
-- rol_app pierde UPDATE/DELETE y un trigger rechaza cualquier intento de
-- modificación o borrado incluso para el dueño de la tabla, conservando la
-- cadena y los eventos ya registrados. La única excepción es la cascada al
-- eliminar una empresa completa (la fila padre ya no existe), que conserva
-- la limpieza administrativa de tenants.
--
-- Reversa sin datos:
--   DROP TRIGGER IF EXISTS bitacora_solo_agrega_truncado_trg ON bitacora;
--   DROP TRIGGER IF EXISTS bitacora_solo_agrega_fila_trg ON bitacora;
--   DROP FUNCTION IF EXISTS bitacora_solo_agrega_fn();
--   GRANT UPDATE, DELETE ON bitacora TO rol_app;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '053_bitacora_append_only.sql';
--
-- Reversa con datos: NUNCA se habilitan UPDATE/DELETE sobre la bitácora. Se
-- conserva el trigger, los permisos de sólo lectura/alta y la cadena firmada;
-- si se pidiera retirar la función se exporta primero un respaldo verificable
-- (JSON/SQL con conteos y SHA-256) sin modificar ningún evento.

REVOKE UPDATE, DELETE, TRUNCATE ON bitacora FROM rol_app;
GRANT SELECT, INSERT ON bitacora TO rol_app;

CREATE OR REPLACE FUNCTION bitacora_solo_agrega_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- La cascada de borrado de una empresa ya eliminó la fila padre de tenants;
    -- cualquier otro DELETE (directo o por otra FK) se rechaza.
    IF TG_OP = 'DELETE' AND NOT EXISTS (
        SELECT 1 FROM tenants WHERE id = OLD.tenant_id
    ) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'La bitácora es de solo agregar: no se permite % en %', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

DROP TRIGGER IF EXISTS bitacora_solo_agrega_fila_trg ON bitacora;
CREATE TRIGGER bitacora_solo_agrega_fila_trg
    BEFORE UPDATE OR DELETE ON bitacora
    FOR EACH ROW EXECUTE FUNCTION bitacora_solo_agrega_fn();

DROP TRIGGER IF EXISTS bitacora_solo_agrega_truncado_trg ON bitacora;
CREATE TRIGGER bitacora_solo_agrega_truncado_trg
    BEFORE TRUNCATE ON bitacora
    FOR EACH STATEMENT EXECUTE FUNCTION bitacora_solo_agrega_fn();
