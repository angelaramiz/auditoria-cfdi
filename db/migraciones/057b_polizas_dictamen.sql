-- H7-F2: ajustes del dictamen (P-6 D27 y P-11 inmutabilidad de líneas).
--
-- 1) complementos_pago.fechas_pago guarda la fecha de cada nodo Pago del REP
--    (JSON con fechas AAAA-MM-DD). La fecha_pago de cabecera se conserva como
--    resumen del primer pago. Los complementos previos quedan en NULL y la
--    generación los revisa desde su XML original cuando está disponible.
-- 2) polizas_lineas_validar_fn también protege la póliza de ORIGEN cuando se
--    intenta mover una línea a otra póliza o borrarla. Una póliza aprobada o
--    anulada conserva todas sus líneas; el borrado administrativo de una
--    empresa sigue permitido.
--
-- Reversa sin datos:
--   DROP TRIGGER IF EXISTS polizas_lineas_validar_trg ON polizas_lineas;
--   CREATE TRIGGER polizas_lineas_validar_trg
--       BEFORE INSERT OR UPDATE OR DELETE ON polizas_lineas
--       FOR EACH ROW EXECUTE FUNCTION polizas_lineas_validar_fn();
--   -- restaurar polizas_lineas_validar_fn de 056_polizas_contables.sql
--   ALTER TABLE complementos_pago DROP COLUMN IF EXISTS fechas_pago;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '057b_polizas_dictamen.sql';
-- Reversa con datos: conservar la columna y la función endurecida; no se borra
-- evidencia de pólizas ni fechas de pagos ya guardadas.

ALTER TABLE complementos_pago
    ADD COLUMN IF NOT EXISTS fechas_pago jsonb;

CREATE OR REPLACE FUNCTION polizas_lineas_validar_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    estado_origen text;
    estado_destino text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        SELECT estado INTO estado_origen
          FROM polizas
         WHERE tenant_id = OLD.tenant_id AND id = OLD.poliza_id;
        -- La cascada de borrado de una empresa o de un borrador ya eliminó la
        -- póliza padre; ese DELETE administrativo se permite.
        IF estado_origen IS NULL THEN
            RETURN OLD;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM tenants WHERE id = OLD.tenant_id) THEN
            RETURN OLD;
        END IF;
        IF estado_origen IN ('aprobada', 'anulada') THEN
            RAISE EXCEPTION 'Las líneas de una póliza % son inmutables', estado_origen
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;

    SELECT estado INTO estado_destino
      FROM polizas
     WHERE tenant_id = NEW.tenant_id AND id = NEW.poliza_id;
    IF estado_destino IS NULL THEN
        RAISE EXCEPTION 'La póliza de la línea no existe'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF estado_destino IN ('aprobada', 'anulada') THEN
        RAISE EXCEPTION 'Las líneas de una póliza % son inmutables', estado_destino
            USING ERRCODE = 'check_violation';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
            RAISE EXCEPTION 'La empresa de una línea de póliza no se puede cambiar'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.poliza_id IS DISTINCT FROM OLD.poliza_id THEN
            SELECT estado INTO estado_origen
              FROM polizas
             WHERE tenant_id = OLD.tenant_id AND id = OLD.poliza_id;
            IF estado_origen IN ('aprobada', 'anulada') THEN
                RAISE EXCEPTION 'No se puede sacar una línea de una póliza %', estado_origen
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS polizas_lineas_validar_trg ON polizas_lineas;
CREATE TRIGGER polizas_lineas_validar_trg
    BEFORE INSERT OR UPDATE OR DELETE ON polizas_lineas
    FOR EACH ROW EXECUTE FUNCTION polizas_lineas_validar_fn();
