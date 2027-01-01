-- H7-F1.5 Base contable: catálogo ampliado, jerarquía y configuración.
--
-- 1) cuentas_contables admite los tipos de balance (activo, pasivo, capital)
--    además de ingreso, costo y gasto; agrega naturaleza, padre, nivel,
--    código agrupador SAT y marca de cuenta de agrupación. La jerarquía se
--    valida con trigger y las cuentas de agrupación no pueden recibir reglas
--    ni clasificaciones (los asientos de póliza se validan en H7-F2).
-- 2) configuracion_contable guarda por empresa la fecha de arranque
--    (primer día de mes, obligatoria, con motivo y bitácora) y la cuenta de
--    tránsito nullable de H7-F2; no crea tablas de pólizas ni de periodos.
--    Sólo fiscalista/administrador pueden fijarla (app.rol de la sesión) y
--    la fecha queda inmutable cuando exista una apertura o póliza.
--
-- Reversa sin datos (sólo si no hay cuentas nuevas ni configuración):
--   DROP TRIGGER IF EXISTS cuentas_contables_protege_uso_trg ON cuentas_contables;
--   DROP TRIGGER IF EXISTS cuentas_contables_jerarquia_trg ON cuentas_contables;
--   DROP FUNCTION IF EXISTS cuentas_contables_protege_uso_fn();
--   DROP FUNCTION IF EXISTS cuentas_contables_jerarquia_fn();
--   DROP TRIGGER IF EXISTS reglas_contables_cuenta_asiento_trg ON reglas_contables;
--   DROP TRIGGER IF EXISTS clasificaciones_manuales_cuenta_asiento_trg ON clasificaciones_manuales;
--   DROP FUNCTION IF EXISTS cuenta_contable_para_asiento_fn();
--   DROP TABLE IF EXISTS configuracion_contable;
--   DROP TRIGGER IF EXISTS configuracion_contable_validar_trg ON configuracion_contable;
--   DROP FUNCTION IF EXISTS configuracion_contable_validar_fn();
--   DROP FUNCTION IF EXISTS contabilidad_hay_apertura_o_poliza(uuid);
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_padre_fk;
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_codigo_agrupador_sat_check;
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_nivel_check;
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_naturaleza_check;
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_tipo_check;
--   ALTER TABLE cuentas_contables ADD CONSTRAINT cuentas_contables_tipo_check
--       CHECK (tipo IN ('ingreso', 'costo', 'gasto'));
--   ALTER TABLE cuentas_contables
--       DROP COLUMN IF EXISTS naturaleza, DROP COLUMN IF EXISTS padre_id,
--       DROP COLUMN IF EXISTS nivel, DROP COLUMN IF EXISTS codigo_agrupador_sat,
--       DROP COLUMN IF EXISTS es_agrupacion;
--   ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_tenant_id_id_uidx;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '051_catalogo_cuentas_ampliado.sql';
--
-- Reversa con datos: NO se ejecuta DROP. Se conserva el CHECK nuevo, las
-- columnas, la jerarquía, configuración y triggers; se apaga la creación de
-- cuentas nuevas y la edición de configuración (revocando escritura a rol_app)
-- y se exporta un respaldo verificable (JSON/SQL con conteos y SHA-256) de
-- cuentas, configuración y triggers antes de cualquier retiro.

-- Clave compuesta para FKs por (tenant_id, id) sin IDs cruzados entre empresas.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'cuentas_contables_tenant_id_id_uidx'
           AND conrelid = 'cuentas_contables'::regclass
    ) THEN
        ALTER TABLE cuentas_contables
            ADD CONSTRAINT cuentas_contables_tenant_id_id_uidx UNIQUE (tenant_id, id);
    END IF;
END
$$;

-- Tipos de balance además de los de resultados.
ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_tipo_check;
ALTER TABLE cuentas_contables
    ADD CONSTRAINT cuentas_contables_tipo_check
    CHECK (tipo IN ('ingreso', 'costo', 'gasto', 'activo', 'pasivo', 'capital'));

ALTER TABLE cuentas_contables
    ADD COLUMN IF NOT EXISTS naturaleza text,
    ADD COLUMN IF NOT EXISTS padre_id uuid,
    ADD COLUMN IF NOT EXISTS nivel integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS codigo_agrupador_sat text,
    ADD COLUMN IF NOT EXISTS es_agrupacion boolean NOT NULL DEFAULT false;

-- El dueño de las tablas en producción no es superusuario ni tiene BYPASSRLS
-- y cuentas_contables tiene FORCE ROW LEVEL SECURITY. Sin empresa fijada el
-- dueño no ve filas; se apaga FORCE sólo mientras se llenan las columnas y se
-- restaura en la misma transacción antes de terminar la migración.
ALTER TABLE cuentas_contables NO FORCE ROW LEVEL SECURITY;

UPDATE cuentas_contables
   SET naturaleza = CASE
           WHEN tipo IN ('ingreso', 'pasivo', 'capital') THEN 'acreedora'
           ELSE 'deudora'
       END
 WHERE naturaleza IS NULL OR btrim(naturaleza) = '';

UPDATE cuentas_contables
   SET nivel = 1
 WHERE nivel IS NULL OR nivel < 1;

ALTER TABLE cuentas_contables FORCE ROW LEVEL SECURITY;

ALTER TABLE cuentas_contables ALTER COLUMN naturaleza SET NOT NULL;

ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_naturaleza_check;
ALTER TABLE cuentas_contables
    ADD CONSTRAINT cuentas_contables_naturaleza_check
    CHECK (naturaleza IN ('deudora', 'acreedora'));

ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_nivel_check;
ALTER TABLE cuentas_contables
    ADD CONSTRAINT cuentas_contables_nivel_check
    CHECK (nivel BETWEEN 1 AND 32);

ALTER TABLE cuentas_contables DROP CONSTRAINT IF EXISTS cuentas_contables_codigo_agrupador_sat_check;
ALTER TABLE cuentas_contables
    ADD CONSTRAINT cuentas_contables_codigo_agrupador_sat_check
    CHECK (
        codigo_agrupador_sat IS NULL OR (
            char_length(codigo_agrupador_sat) BETWEEN 1 AND 20
            AND btrim(codigo_agrupador_sat) = codigo_agrupador_sat
        )
    );

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'cuentas_contables_padre_fk'
           AND conrelid = 'cuentas_contables'::regclass
    ) THEN
        ALTER TABLE cuentas_contables
            ADD CONSTRAINT cuentas_contables_padre_fk
            FOREIGN KEY (tenant_id, padre_id)
            REFERENCES cuentas_contables (tenant_id, id)
            ON DELETE RESTRICT;
    END IF;
END
$$;

CREATE OR REPLACE FUNCTION cuentas_contables_jerarquia_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    padre cuentas_contables%ROWTYPE;
    nivel_calc integer;
    hay_ciclo boolean := false;
    hay_hijos boolean := false;
BEGIN
    -- Serializa los cambios de jerarquía de una misma empresa para que dos
    -- transacciones cruzadas no puedan dejar un ciclo entre cuentas.
    PERFORM pg_advisory_xact_lock(742028, hashtext(NEW.tenant_id::text));

    -- La naturaleza por omisión depende del tipo; si llega vacía se completa.
    IF NEW.naturaleza IS NULL OR btrim(NEW.naturaleza) = '' THEN
        NEW.naturaleza := CASE
            WHEN NEW.tipo IN ('ingreso', 'pasivo', 'capital') THEN 'acreedora'
            ELSE 'deudora'
        END;
    ELSE
        NEW.naturaleza := lower(btrim(NEW.naturaleza));
    END IF;

    -- Cualquier cambio de padre (incluso quitarlo) revisa que no haya hijas,
    -- porque de otro modo las subcuentas conservarían un nivel viejo.
    IF TG_OP = 'UPDATE' AND OLD.padre_id IS DISTINCT FROM NEW.padre_id THEN
        SELECT EXISTS (
            SELECT 1 FROM cuentas_contables
             WHERE tenant_id = NEW.tenant_id AND padre_id = OLD.id
        ) INTO hay_hijos;
        IF hay_hijos THEN
            RAISE EXCEPTION 'La cuenta tiene subcuentas; no se puede cambiar de padre'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF NEW.padre_id IS NULL THEN
        nivel_calc := 1;
    ELSE
        IF NEW.id IS NOT NULL AND NEW.padre_id = NEW.id THEN
            RAISE EXCEPTION 'Una cuenta no puede ser su propia cuenta padre'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT * INTO padre
          FROM cuentas_contables
         WHERE tenant_id = NEW.tenant_id AND id = NEW.padre_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'La cuenta padre no existe en la empresa'
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        IF NEW.id IS NOT NULL THEN
            WITH RECURSIVE ancestros AS (
                SELECT id, padre_id
                  FROM cuentas_contables
                 WHERE tenant_id = NEW.tenant_id AND id = NEW.padre_id
                UNION
                SELECT c.id, c.padre_id
                  FROM cuentas_contables c
                  JOIN ancestros a
                    ON c.tenant_id = NEW.tenant_id AND c.id = a.padre_id
            )
            SELECT EXISTS (SELECT 1 FROM ancestros WHERE id = NEW.id) INTO hay_ciclo;
            IF hay_ciclo THEN
                RAISE EXCEPTION 'La jerarquía de cuentas no puede tener ciclos'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        nivel_calc := padre.nivel + 1;
    END IF;

    IF nivel_calc > 32 THEN
        RAISE EXCEPTION 'La jerarquía de cuentas supera el nivel máximo (32)'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.nivel := nivel_calc;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS cuentas_contables_jerarquia_trg ON cuentas_contables;
CREATE TRIGGER cuentas_contables_jerarquia_trg
    BEFORE INSERT OR UPDATE ON cuentas_contables
    FOR EACH ROW EXECUTE FUNCTION cuentas_contables_jerarquia_fn();

CREATE OR REPLACE FUNCTION cuentas_contables_protege_uso_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    usada boolean := false;
    es_transito boolean := false;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        SELECT EXISTS (
            SELECT 1 FROM configuracion_contable
             WHERE tenant_id = OLD.tenant_id AND cuenta_transito_id = OLD.id
        ) INTO es_transito;
        IF es_transito AND (
            OLD.tipo IS DISTINCT FROM NEW.tipo
            OR OLD.naturaleza IS DISTINCT FROM NEW.naturaleza
            OR OLD.es_agrupacion IS DISTINCT FROM NEW.es_agrupacion
            OR (OLD.activa AND NOT NEW.activa)
        ) THEN
            RAISE EXCEPTION 'La cuenta es la cuenta de tránsito configurada; no se puede desactivar, agrupar ni cambiar de tipo o naturaleza'
                USING ERRCODE = 'check_violation';
        END IF;

        IF (
            OLD.tipo IS DISTINCT FROM NEW.tipo
            OR OLD.naturaleza IS DISTINCT FROM NEW.naturaleza
            OR OLD.padre_id IS DISTINCT FROM NEW.padre_id
            OR OLD.es_agrupacion IS DISTINCT FROM NEW.es_agrupacion
        ) THEN
            SELECT EXISTS (
                SELECT 1 FROM reglas_contables WHERE tenant_id = OLD.tenant_id AND cuenta_id = OLD.id
                UNION ALL
                SELECT 1 FROM clasificaciones_manuales WHERE tenant_id = OLD.tenant_id AND cuenta_id = OLD.id
            ) INTO usada;
            IF usada THEN
                RAISE EXCEPTION 'La cuenta ya tiene reglas o clasificaciones; no se puede cambiar su tipo, naturaleza, padre ni marca de agrupación'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS cuentas_contables_protege_uso_trg ON cuentas_contables;
CREATE TRIGGER cuentas_contables_protege_uso_trg
    BEFORE UPDATE ON cuentas_contables
    FOR EACH ROW EXECUTE FUNCTION cuentas_contables_protege_uso_fn();

-- Las cuentas de agrupación no reciben reglas ni clasificaciones; las reglas
-- mantienen la correspondencia ámbito/tipo de cuenta de resultados.
CREATE OR REPLACE FUNCTION cuenta_contable_para_asiento_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    cuenta cuentas_contables%ROWTYPE;
BEGIN
    SELECT * INTO cuenta
      FROM cuentas_contables
     WHERE tenant_id = NEW.tenant_id AND id = NEW.cuenta_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La cuenta contable no existe en la empresa'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF cuenta.es_agrupacion THEN
        RAISE EXCEPTION 'La cuenta % es de agrupación y no recibe asientos ni clasificaciones', cuenta.codigo
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'reglas_contables' THEN
        IF NEW.ambito = 'emitida' AND cuenta.tipo <> 'ingreso' THEN
            RAISE EXCEPTION 'Una regla de facturas emitidas debe apuntar a una cuenta de tipo ingreso'
                USING ERRCODE = 'check_violation';
        ELSIF NEW.ambito = 'recibida' AND cuenta.tipo NOT IN ('costo', 'gasto') THEN
            RAISE EXCEPTION 'Una regla de facturas recibidas debe apuntar a una cuenta de tipo costo o gasto'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS reglas_contables_cuenta_asiento_trg ON reglas_contables;
CREATE TRIGGER reglas_contables_cuenta_asiento_trg
    BEFORE INSERT OR UPDATE OF cuenta_id, ambito ON reglas_contables
    FOR EACH ROW EXECUTE FUNCTION cuenta_contable_para_asiento_fn();

DROP TRIGGER IF EXISTS clasificaciones_manuales_cuenta_asiento_trg ON clasificaciones_manuales;
CREATE TRIGGER clasificaciones_manuales_cuenta_asiento_trg
    BEFORE INSERT OR UPDATE OF cuenta_id ON clasificaciones_manuales
    FOR EACH ROW EXECUTE FUNCTION cuenta_contable_para_asiento_fn();

-- Función de apoyo para H7-F2 y para los triggers de inmutabilidad.
CREATE OR REPLACE FUNCTION contabilidad_hay_apertura_o_poliza(p_tenant uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    hay boolean := false;
BEGIN
    IF to_regclass('public.hechos_contables') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT 1 FROM public.hechos_contables WHERE tenant_id = $1)'
            INTO hay USING p_tenant;
    END IF;
    IF NOT hay AND to_regclass('public.polizas') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT 1 FROM public.polizas WHERE tenant_id = $1)'
            INTO hay USING p_tenant;
    END IF;
    IF NOT hay AND to_regclass('public.apertura_saldos') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT 1 FROM public.apertura_saldos WHERE tenant_id = $1)'
            INTO hay USING p_tenant;
    END IF;
    RETURN hay;
END;
$$;
REVOKE ALL ON FUNCTION contabilidad_hay_apertura_o_poliza(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION contabilidad_hay_apertura_o_poliza(uuid) TO rol_app;

CREATE TABLE IF NOT EXISTS configuracion_contable (
    tenant_id               uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    fecha_arranque          date NOT NULL,
    fecha_arranque_motivo   text NOT NULL
                            CHECK (char_length(btrim(fecha_arranque_motivo)) BETWEEN 1 AND 500),
    cuenta_transito_id      uuid,
    fijada_por              uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    fijada_en               timestamptz NOT NULL DEFAULT now(),
    actualizado_por         uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT configuracion_contable_fecha_primer_dia
        CHECK (EXTRACT(DAY FROM fecha_arranque) = 1),
    CONSTRAINT configuracion_contable_tenant_cuenta_fk
        FOREIGN KEY (tenant_id, cuenta_transito_id)
        REFERENCES cuentas_contables (tenant_id, id)
        ON DELETE RESTRICT
);

ALTER TABLE configuracion_contable ENABLE ROW LEVEL SECURITY;
ALTER TABLE configuracion_contable FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON configuracion_contable;
CREATE POLICY aislamiento_tenant ON configuracion_contable
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

REVOKE ALL ON configuracion_contable FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON configuracion_contable TO rol_app;

CREATE OR REPLACE FUNCTION configuracion_contable_validar_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    rol_actual text;
    actor uuid;
    cuenta cuentas_contables%ROWTYPE;
BEGIN
    rol_actual := lower(COALESCE(NULLIF(current_setting('app.rol', true), ''), ''));
    IF rol_actual NOT IN ('administrador', 'fiscalista') THEN
        RAISE EXCEPTION 'Sólo fiscalista o administrador pueden fijar la configuración contable'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF current_setting('app.usuario_id', true) IS NOT NULL
       AND btrim(current_setting('app.usuario_id', true)) <> '' THEN
        actor := current_setting('app.usuario_id', true)::uuid;
    END IF;

    IF EXTRACT(DAY FROM NEW.fecha_arranque) <> 1 THEN
        RAISE EXCEPTION 'La fecha de arranque debe ser el primer día de un mes'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.cuenta_transito_id IS NOT NULL THEN
        -- Bloquea la fila de la cuenta para que no se desactive, agrupe ni
        -- cambie de tipo mientras se fija como cuenta de tránsito.
        SELECT * INTO cuenta
          FROM cuentas_contables
         WHERE tenant_id = NEW.tenant_id AND id = NEW.cuenta_transito_id
         FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'La cuenta de tránsito no existe en la empresa'
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        IF NOT cuenta.activa THEN
            RAISE EXCEPTION 'La cuenta de tránsito debe estar activa'
                USING ERRCODE = 'check_violation';
        END IF;
        IF cuenta.es_agrupacion THEN
            RAISE EXCEPTION 'La cuenta de tránsito no puede ser de agrupación'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF TG_OP = 'INSERT' THEN
        NEW.fijada_por := COALESCE(actor, NEW.fijada_por);
        NEW.fijada_en := now();
        NEW.actualizado_por := COALESCE(actor, NEW.actualizado_por);
        NEW.actualizado_en := now();
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
            RAISE EXCEPTION 'La empresa de la configuración contable no se puede cambiar'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.fecha_arranque IS DISTINCT FROM OLD.fecha_arranque
           AND contabilidad_hay_apertura_o_poliza(OLD.tenant_id) THEN
            RAISE EXCEPTION 'La fecha de arranque ya no se puede cambiar: existe una apertura o póliza'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.fijada_por := OLD.fijada_por;
        NEW.fijada_en := OLD.fijada_en;
        NEW.actualizado_por := COALESCE(actor, NEW.actualizado_por);
        NEW.actualizado_en := now();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS configuracion_contable_validar_trg ON configuracion_contable;
CREATE TRIGGER configuracion_contable_validar_trg
    BEFORE INSERT OR UPDATE ON configuracion_contable
    FOR EACH ROW EXECUTE FUNCTION configuracion_contable_validar_fn();
