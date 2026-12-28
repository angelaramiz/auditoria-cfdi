-- H7-F2: pólizas de doble entrada, hechos con generaciones, apertura y
-- confirmaciones de PUE pendiente.
--
-- Migración aditiva 056. No toca 051–053 ni el Libro de IVA. Reglas de
-- integridad en la base (con rol_app y RLS forzado):
--   * toda póliza pertenece a un hecho contable con secuencia y una sola
--     póliza activa; una reversa libera el hecho para una nueva generación;
--   * una póliza aprobada es inmutable y sus líneas también;
--   * al aprobar se exige al menos dos líneas, cargos = abonos al centavo y
--     cuentas activas no agrupadoras de la misma empresa;
--   * ninguna póliza puede tener fecha anterior a configuracion_contable.
--     fecha_arranque ni caer en un mes cerrado;
--   * la aprobación automática por sistema exige doble LISTO en el snapshot;
--     la aprobación humana exige rol fiscalista/administrador y persona
--     distinta de quien capturó (D4);
--   * una sola reversa activa por póliza y prohibido reversar una reversa.
--
-- Reversa sin datos:
--   DROP TRIGGER IF EXISTS polizas_contables_validar_trg ON polizas;
--   DROP TRIGGER IF EXISTS polizas_borrado_trg ON polizas;
--   DROP TRIGGER IF EXISTS polizas_lineas_validar_trg ON polizas_lineas;
--   DROP TRIGGER IF EXISTS polizas_lineas_cuenta_trg ON polizas_lineas;
--   DROP TRIGGER IF EXISTS cuentas_contables_protege_polizas_trg ON cuentas_contables;
--   DROP FUNCTION IF EXISTS polizas_contables_validar_fn();
--   DROP FUNCTION IF EXISTS polizas_borrado_fn();
--   DROP FUNCTION IF EXISTS polizas_lineas_validar_fn();
--   DROP FUNCTION IF EXISTS polizas_linea_cuenta_valida_fn();
--   DROP FUNCTION IF EXISTS cuentas_contables_protege_polizas_fn();
--   DROP TABLE IF EXISTS confirmaciones_pue_pendiente;
--   DROP TABLE IF EXISTS apertura_saldos;
--   DROP TABLE IF EXISTS polizas_lineas;
--   ALTER TABLE hechos_contables DROP CONSTRAINT IF EXISTS hechos_poliza_activa_fk;
--   DROP TABLE IF EXISTS polizas;
--   DROP TABLE IF EXISTS hechos_contables;
--   DELETE FROM migraciones_aplicadas WHERE nombre = '056_polizas_contables.sql';
--
-- Reversa con datos: NO se hace DROP. Se exporta respaldo verificable de
-- hechos, pólizas, líneas, apertura y confirmaciones; se revoca escritura a
-- rol_app y se deja la lectura para consulta histórica.

-- Hechos contables: clave estable por empresa (factura, pago, cobro, manual…).
CREATE TABLE IF NOT EXISTS hechos_contables (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    hecho_tipo         text NOT NULL CHECK (char_length(btrim(hecho_tipo)) BETWEEN 1 AND 40),
    hecho_clave        text NOT NULL CHECK (char_length(btrim(hecho_clave)) BETWEEN 1 AND 240),
    secuencia_actual   integer NOT NULL DEFAULT 1 CHECK (secuencia_actual >= 1),
    poliza_activa_id   uuid,
    creado_en          timestamptz NOT NULL DEFAULT now(),
    actualizado_en     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, hecho_tipo, hecho_clave),
    UNIQUE (tenant_id, id)
);

-- Pólizas de doble entrada. Centavos enteros (bigint), nunca float.
CREATE TABLE IF NOT EXISTS polizas (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    hecho_id               uuid NOT NULL,
    secuencia              integer NOT NULL CHECK (secuencia >= 1),
    tipo                   text NOT NULL CHECK (tipo IN (
                               'factura', 'pago', 'cobro', 'nota', 'manual',
                               'apertura', 'reversa', 'retencion', 'ajuste'
                           )),
    estado                 text NOT NULL DEFAULT 'borrador'
                           CHECK (estado IN ('borrador', 'propuesta', 'aprobada', 'anulada')),
    fecha                  date NOT NULL,
    concepto               text NOT NULL CHECK (char_length(btrim(concepto)) BETWEEN 1 AND 500),
    moneda                 char(3) NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    total_debe_centavos    bigint NOT NULL DEFAULT 0 CHECK (total_debe_centavos >= 0),
    total_haber_centavos   bigint NOT NULL DEFAULT 0 CHECK (total_haber_centavos >= 0),
    cuadra                 boolean NOT NULL DEFAULT false,
    origen                 text NOT NULL DEFAULT 'sistema' CHECK (origen IN ('sistema', 'usuario')),
    aprobado_por_tipo      text CHECK (aprobado_por_tipo IN ('sistema', 'usuario')),
    aprobado_por           uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    aprobada_en            timestamptz,
    creado_por             uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en              timestamptz NOT NULL DEFAULT now(),
    actualizado_en         timestamptz NOT NULL DEFAULT now(),
    reversa_de_id          uuid,
    motivo                 text,
    motivo_anulacion       text,
    factura_id             uuid,
    factura_uuid           text,
    xml_hash               text,
    doble_listo_snapshot   jsonb,
    libro_hash_entradas    text,
    libro_base_fiscal      text,
    libro_generado_en      timestamptz,
    libro_origen           text,
    documento_ref          text,
    rep_uuid               text,
    docto_id               bigint,
    num_parcialidad        integer,
    metadata               jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, hecho_id, secuencia),
    CONSTRAINT polizas_hecho_fk FOREIGN KEY (tenant_id, hecho_id)
        REFERENCES hechos_contables (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT polizas_reversa_fk FOREIGN KEY (tenant_id, reversa_de_id)
        REFERENCES polizas (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT polizas_reversa_tipo_check CHECK (reversa_de_id IS NULL OR tipo = 'reversa'),
    CONSTRAINT polizas_factura_fk FOREIGN KEY (tenant_id, factura_id)
        REFERENCES facturas (tenant_id, id) ON DELETE SET NULL,
    CONSTRAINT polizas_aprobacion_coherente CHECK (
        (estado IN ('borrador', 'propuesta', 'anulada')
         AND aprobado_por_tipo IS NULL AND aprobado_por IS NULL AND aprobada_en IS NULL)
        OR
        (estado = 'aprobada' AND aprobado_por_tipo IS NOT NULL AND aprobada_en IS NOT NULL
         AND ((aprobado_por_tipo = 'sistema' AND aprobado_por IS NULL)
              OR (aprobado_por_tipo = 'usuario' AND aprobado_por IS NOT NULL)))
    )
);
CREATE INDEX IF NOT EXISTS polizas_tenant_fecha_idx ON polizas (tenant_id, fecha, estado);
CREATE INDEX IF NOT EXISTS polizas_tenant_hecho_idx ON polizas (tenant_id, hecho_id, secuencia);
CREATE INDEX IF NOT EXISTS polizas_tenant_factura_idx ON polizas (tenant_id, factura_uuid);
CREATE UNIQUE INDEX IF NOT EXISTS polizas_reversa_activa_uidx
    ON polizas (tenant_id, reversa_de_id)
    WHERE reversa_de_id IS NOT NULL AND estado IN ('borrador', 'propuesta', 'aprobada');

ALTER TABLE hechos_contables
    DROP CONSTRAINT IF EXISTS hechos_poliza_activa_fk;
ALTER TABLE hechos_contables
    ADD CONSTRAINT hechos_poliza_activa_fk FOREIGN KEY (tenant_id, poliza_activa_id)
        REFERENCES polizas (tenant_id, id) ON DELETE SET NULL;

-- Líneas de la póliza: un cargo o un abono positivo por línea, nunca ambos.
CREATE TABLE IF NOT EXISTS polizas_lineas (
    id                bigserial PRIMARY KEY,
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    poliza_id         uuid NOT NULL,
    orden             integer NOT NULL DEFAULT 0 CHECK (orden >= 0),
    cuenta_id         uuid NOT NULL,
    tercero_id        uuid,
    debe_centavos     bigint NOT NULL DEFAULT 0 CHECK (debe_centavos >= 0),
    haber_centavos    bigint NOT NULL DEFAULT 0 CHECK (haber_centavos >= 0),
    descripcion       text NOT NULL DEFAULT '',
    origen_tipo       text NOT NULL DEFAULT 'manual',
    origen_clave      text,
    tasa_iva          numeric(6,4),
    bloque_iva        text,
    documento_ref     text,
    metadata          jsonb NOT NULL DEFAULT '{}'::jsonb,
    CHECK ((debe_centavos > 0 AND haber_centavos = 0)
           OR (haber_centavos > 0 AND debe_centavos = 0)),
    CONSTRAINT polizas_lineas_poliza_fk FOREIGN KEY (tenant_id, poliza_id)
        REFERENCES polizas (tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT polizas_lineas_cuenta_fk FOREIGN KEY (tenant_id, cuenta_id)
        REFERENCES cuentas_contables (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT polizas_lineas_tercero_fk FOREIGN KEY (tenant_id, tercero_id)
        REFERENCES contabilidad_terceros (tenant_id, id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS polizas_lineas_poliza_idx ON polizas_lineas (tenant_id, poliza_id, orden);
CREATE INDEX IF NOT EXISTS polizas_lineas_cuenta_idx ON polizas_lineas (tenant_id, cuenta_id);

-- Saldos de apertura por documento (W1). H7-F3 los captura; H7-F2 sólo los
-- consulta para limitar pagos/cobros de facturas anteriores al arranque.
CREATE TABLE IF NOT EXISTS apertura_saldos (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    documento_ref       text NOT NULL CHECK (char_length(btrim(documento_ref)) BETWEEN 1 AND 240),
    factura_uuid        text,
    factura_id          uuid,
    cuenta_id           uuid NOT NULL,
    tercero_id          uuid,
    tipo_saldo          text NOT NULL DEFAULT 'cliente'
                        CHECK (tipo_saldo IN ('cliente', 'proveedor', 'iva_pendiente', 'otro')),
    saldo_centavos      bigint NOT NULL CHECK (saldo_centavos >= 0),
    moneda              char(3) NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    creado_en           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, documento_ref, cuenta_id, tipo_saldo),
    CONSTRAINT apertura_saldos_cuenta_fk FOREIGN KEY (tenant_id, cuenta_id)
        REFERENCES cuentas_contables (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT apertura_saldos_tercero_fk FOREIGN KEY (tenant_id, tercero_id)
        REFERENCES contabilidad_terceros (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT apertura_saldos_factura_fk FOREIGN KEY (tenant_id, factura_id)
        REFERENCES facturas (tenant_id, id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS apertura_saldos_factura_idx ON apertura_saldos (tenant_id, factura_uuid);

-- Confirmación de PUE que sigue pendiente al cierre (rol fiscalista o admin).
CREATE TABLE IF NOT EXISTS confirmaciones_pue_pendiente (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id       uuid NOT NULL,
    factura_uuid     text NOT NULL,
    periodo_anio     integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes      integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    direccion        text NOT NULL CHECK (direccion IN ('cobro', 'pago')),
    importe_centavos bigint NOT NULL CHECK (importe_centavos > 0),
    motivo           text NOT NULL CHECK (char_length(btrim(motivo)) BETWEEN 5 AND 500),
    confirmado_por   uuid NOT NULL REFERENCES usuarios(id) ON DELETE RESTRICT,
    confirmado_en    timestamptz NOT NULL DEFAULT now(),
    estado           text NOT NULL DEFAULT 'vigente' CHECK (estado IN ('vigente', 'anulada')),
    anulada_por      uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    anulada_en       timestamptz,
    UNIQUE (tenant_id, factura_id, periodo_anio, periodo_mes, direccion),
    CONSTRAINT confirmaciones_pue_factura_fk FOREIGN KEY (tenant_id, factura_id)
        REFERENCES facturas (tenant_id, id) ON DELETE CASCADE
);

-- RLS y permisos para las cinco tablas nuevas.
ALTER TABLE hechos_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE hechos_contables FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON hechos_contables;
CREATE POLICY aislamiento_tenant ON hechos_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE polizas ENABLE ROW LEVEL SECURITY;
ALTER TABLE polizas FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON polizas;
CREATE POLICY aislamiento_tenant ON polizas
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE polizas_lineas ENABLE ROW LEVEL SECURITY;
ALTER TABLE polizas_lineas FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON polizas_lineas;
CREATE POLICY aislamiento_tenant ON polizas_lineas
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE apertura_saldos ENABLE ROW LEVEL SECURITY;
ALTER TABLE apertura_saldos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON apertura_saldos;
CREATE POLICY aislamiento_tenant ON apertura_saldos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE confirmaciones_pue_pendiente ENABLE ROW LEVEL SECURITY;
ALTER TABLE confirmaciones_pue_pendiente FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON confirmaciones_pue_pendiente;
CREATE POLICY aislamiento_tenant ON confirmaciones_pue_pendiente
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

REVOKE ALL ON hechos_contables, polizas, polizas_lineas, apertura_saldos, confirmaciones_pue_pendiente FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON hechos_contables TO rol_app;
GRANT SELECT, INSERT, UPDATE ON polizas TO rol_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON polizas_lineas TO rol_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON apertura_saldos TO rol_app;
GRANT SELECT, INSERT, UPDATE ON confirmaciones_pue_pendiente TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE polizas_lineas_id_seq TO rol_app;

-- Función auxiliar: la cuenta de una línea debe ser de la misma empresa, estar
-- activa y no ser de agrupación. Se usa como trigger además de la FK compuesta.
CREATE OR REPLACE FUNCTION polizas_linea_cuenta_valida_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    cuenta cuentas_contables%ROWTYPE;
BEGIN
    SELECT * INTO cuenta
      FROM cuentas_contables
     WHERE tenant_id = NEW.tenant_id AND id = NEW.cuenta_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La cuenta contable de la línea no existe en la empresa'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF NOT cuenta.activa THEN
        RAISE EXCEPTION 'La cuenta contable % está inactiva y no recibe pólizas', cuenta.codigo
            USING ERRCODE = 'check_violation';
    END IF;
    IF cuenta.es_agrupacion THEN
        RAISE EXCEPTION 'La cuenta contable % es de agrupación y no recibe pólizas', cuenta.codigo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS polizas_lineas_cuenta_trg ON polizas_lineas;
CREATE TRIGGER polizas_lineas_cuenta_trg
    BEFORE INSERT OR UPDATE OF cuenta_id, tenant_id ON polizas_lineas
    FOR EACH ROW EXECUTE FUNCTION polizas_linea_cuenta_valida_fn();

-- Líneas inmutables cuando la póliza ya está aprobada o anulada.
CREATE OR REPLACE FUNCTION polizas_lineas_validar_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    estado_poliza text;
BEGIN
    SELECT estado INTO estado_poliza
      FROM polizas
     WHERE tenant_id = COALESCE(NEW.tenant_id, OLD.tenant_id)
       AND id = COALESCE(NEW.poliza_id, OLD.poliza_id);
    -- La cascada de borrado de una empresa o de un borrador ya eliminó la
    -- póliza padre; ese DELETE administrativo se permite.
    IF estado_poliza IS NULL AND TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF estado_poliza IS NULL THEN
        RAISE EXCEPTION 'La póliza de la línea no existe'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF estado_poliza IN ('aprobada', 'anulada') THEN
        RAISE EXCEPTION 'Las líneas de una póliza % son inmutables', estado_poliza
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
        RAISE EXCEPTION 'La empresa de una línea de póliza no se puede cambiar'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;

DROP TRIGGER IF EXISTS polizas_lineas_validar_trg ON polizas_lineas;
CREATE TRIGGER polizas_lineas_validar_trg
    BEFORE INSERT OR UPDATE OR DELETE ON polizas_lineas
    FOR EACH ROW EXECUTE FUNCTION polizas_lineas_validar_fn();

-- Validación de la cabecera y de la aprobación.
CREATE OR REPLACE FUNCTION polizas_contables_validar_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    arranque date;
    cerrado boolean := false;
    rol_actual text;
    actor uuid;
    hecho hechos_contables%ROWTYPE;
    suma_debe bigint := 0;
    suma_haber bigint := 0;
    num_lineas integer := 0;
    original polizas%ROWTYPE;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado NOT IN ('borrador', 'propuesta') THEN
            RAISE EXCEPTION 'Una póliza nace en borrador o propuesta y se aprueba después'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.aprobado_por_tipo IS NOT NULL OR NEW.aprobado_por IS NOT NULL OR NEW.aprobada_en IS NOT NULL THEN
            RAISE EXCEPTION 'Una póliza sin aprobar no puede llevar datos de aprobación'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
           OR NEW.hecho_id IS DISTINCT FROM OLD.hecho_id
           OR NEW.secuencia IS DISTINCT FROM OLD.secuencia THEN
            RAISE EXCEPTION 'La empresa, el hecho y la secuencia de una póliza no se pueden cambiar'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.estado IN ('aprobada', 'anulada') THEN
            RAISE EXCEPTION 'Una póliza % es inmutable y no se puede modificar', OLD.estado
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.estado = 'aprobada' AND OLD.estado NOT IN ('borrador', 'propuesta') THEN
            RAISE EXCEPTION 'Sólo una póliza en borrador o propuesta puede aprobarse'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.estado = 'borrador' AND OLD.estado = 'propuesta' THEN
            RAISE EXCEPTION 'Una propuesta no regresa a borrador'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    -- Fecha de arranque obligatoria y sin pólizas anteriores (W1).
    SELECT fecha_arranque INTO arranque
      FROM configuracion_contable
     WHERE tenant_id = NEW.tenant_id;
    IF arranque IS NULL THEN
        RAISE EXCEPTION 'Falta fecha_arranque en la configuración contable'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.fecha < arranque THEN
        RAISE EXCEPTION 'La fecha % es anterior a la fecha de arranque %', NEW.fecha, arranque
            USING ERRCODE = 'check_violation';
    END IF;

    -- Un mes cerrado no admite altas, cambios ni aprobaciones de pólizas.
    SELECT EXISTS (
        SELECT 1 FROM cierres_contables_estado
         WHERE tenant_id = NEW.tenant_id
           AND periodo_anio = EXTRACT(YEAR FROM NEW.fecha)::integer
           AND periodo_mes = EXTRACT(MONTH FROM NEW.fecha)::integer
           AND estado = 'cerrado'
    ) INTO cerrado;
    IF cerrado THEN
        RAISE EXCEPTION 'El periodo de la póliza está cerrado y no admite cambios'
            USING ERRCODE = 'check_violation';
    END IF;

    IF TG_OP = 'UPDATE' AND NEW.estado = 'aprobada' AND OLD.estado <> 'aprobada' THEN
        SELECT count(*), COALESCE(SUM(debe_centavos), 0), COALESCE(SUM(haber_centavos), 0)
          INTO num_lineas, suma_debe, suma_haber
          FROM polizas_lineas
         WHERE tenant_id = NEW.tenant_id AND poliza_id = NEW.id;
        IF num_lineas < 2 THEN
            RAISE EXCEPTION 'Una póliza necesita al menos dos líneas para aprobarse'
                USING ERRCODE = 'check_violation';
        END IF;
        IF suma_debe <= 0 OR suma_debe <> suma_haber THEN
            RAISE EXCEPTION 'La póliza no cuadra al centavo: cargos % y abonos %', suma_debe, suma_haber
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.total_debe_centavos := suma_debe;
        NEW.total_haber_centavos := suma_haber;
        NEW.cuadra := true;
        NEW.aprobada_en := now();

        IF NEW.aprobado_por_tipo = 'sistema' THEN
            IF NEW.aprobado_por IS NOT NULL THEN
                RAISE EXCEPTION 'La aprobación por sistema no lleva usuario aprobador'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF COALESCE(NEW.doble_listo_snapshot->>'primero', '') <> 'LISTO'
               OR COALESCE(NEW.doble_listo_snapshot->>'segundo', '') <> 'LISTO' THEN
                RAISE EXCEPTION 'La aprobación automática exige doble LISTO vigente en el snapshot'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.aprobado_por_tipo = 'usuario' THEN
            rol_actual := lower(COALESCE(NULLIF(current_setting('app.rol', true), ''), ''));
            actor := NULLIF(current_setting('app.usuario_id', true), '')::uuid;
            IF rol_actual NOT IN ('fiscalista', 'administrador') THEN
                RAISE EXCEPTION 'Sólo fiscalista o administrador pueden aprobar una póliza'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF NEW.aprobado_por IS NULL OR actor IS NULL OR NEW.aprobado_por <> actor THEN
                RAISE EXCEPTION 'El aprobador debe ser el usuario de la sesión'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF NEW.creado_por IS NOT NULL AND NEW.creado_por = NEW.aprobado_por THEN
                RAISE EXCEPTION 'Quien capturó la póliza no puede aprobarla; se requiere otra persona'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSE
            RAISE EXCEPTION 'La aprobación debe indicar si es por sistema o por usuario'
                USING ERRCODE = 'check_violation';
        END IF;

        SELECT * INTO hecho
          FROM hechos_contables
         WHERE tenant_id = NEW.tenant_id AND id = NEW.hecho_id
         FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'El hecho contable de la póliza no existe'
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        IF hecho.poliza_activa_id IS NOT NULL AND hecho.poliza_activa_id <> NEW.id THEN
            RAISE EXCEPTION 'El hecho ya tiene una póliza activa; reversa primero la anterior'
                USING ERRCODE = 'unique_violation';
        END IF;

        IF NEW.tipo = 'reversa' THEN
            IF NEW.reversa_de_id IS NULL THEN
                RAISE EXCEPTION 'Una póliza de reversa debe indicar la póliza original'
                    USING ERRCODE = 'check_violation';
            END IF;
            SELECT * INTO original
              FROM polizas
             WHERE tenant_id = NEW.tenant_id AND id = NEW.reversa_de_id
             FOR UPDATE;
            IF NOT FOUND OR original.estado <> 'aprobada' THEN
                RAISE EXCEPTION 'Sólo se puede reversar una póliza aprobada'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF original.tipo = 'reversa' THEN
                RAISE EXCEPTION 'No se puede reversar una reversa'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF EXISTS (
                SELECT 1 FROM polizas r
                 WHERE r.tenant_id = NEW.tenant_id
                   AND r.reversa_de_id = NEW.reversa_de_id
                   AND r.id <> NEW.id
                   AND r.estado IN ('borrador', 'propuesta', 'aprobada')
            ) THEN
                RAISE EXCEPTION 'Ya existe una reversa activa para esa póliza'
                    USING ERRCODE = 'unique_violation';
            END IF;
            -- Libera el hecho original para una nueva generación; la original
            -- sigue aprobada y el espejo también cuenta en saldos.
            UPDATE hechos_contables
               SET poliza_activa_id = NULL,
                   secuencia_actual = GREATEST(secuencia_actual, original.secuencia + 1),
                   actualizado_en = now()
             WHERE tenant_id = NEW.tenant_id AND id = original.hecho_id;
        END IF;

        UPDATE hechos_contables
           SET poliza_activa_id = NEW.id,
               actualizado_en = now()
         WHERE tenant_id = NEW.tenant_id AND id = NEW.hecho_id;
    END IF;

    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.estado <> 'aprobada') THEN
        NEW.actualizado_en := now();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS polizas_contables_validar_trg ON polizas;
CREATE TRIGGER polizas_contables_validar_trg
    BEFORE INSERT OR UPDATE ON polizas
    FOR EACH ROW EXECUTE FUNCTION polizas_contables_validar_fn();

-- Cuando se anula una póliza en borrador/propuesta no hay nada que liberar;
-- cuando se aprueba una reversa el trigger ya liberó el hecho original.
-- El borrado de una póliza sólo se permite en borrador (nunca aprobada).
CREATE OR REPLACE FUNCTION polizas_borrado_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- La cascada de borrado de una empresa completa ya eliminó la fila padre
    -- de tenants; se conserva esa limpieza administrativa.
    IF NOT EXISTS (SELECT 1 FROM tenants WHERE id = OLD.tenant_id) THEN
        RETURN OLD;
    END IF;
    IF OLD.estado IN ('aprobada', 'propuesta') THEN
        RAISE EXCEPTION 'No se puede borrar una póliza en estado %', OLD.estado
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END;
$$;
DROP TRIGGER IF EXISTS polizas_borrado_trg ON polizas;
CREATE TRIGGER polizas_borrado_trg
    BEFORE DELETE ON polizas
    FOR EACH ROW EXECUTE FUNCTION polizas_borrado_fn();

-- Una cuenta usada por líneas de póliza no se desactiva ni cambia de tipo,
-- naturaleza, padre o marca de agrupación: se crea otra cuenta y se desactiva
-- la anterior cuando ya no tenga movimientos.
CREATE OR REPLACE FUNCTION cuentas_contables_protege_polizas_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    usada boolean := false;
BEGIN
    IF TG_OP = 'UPDATE' AND (
        OLD.tipo IS DISTINCT FROM NEW.tipo
        OR OLD.naturaleza IS DISTINCT FROM NEW.naturaleza
        OR OLD.padre_id IS DISTINCT FROM NEW.padre_id
        OR OLD.es_agrupacion IS DISTINCT FROM NEW.es_agrupacion
        OR (OLD.activa AND NOT NEW.activa)
    ) THEN
        SELECT EXISTS (
            SELECT 1 FROM polizas_lineas
             WHERE tenant_id = OLD.tenant_id AND cuenta_id = OLD.id
        ) INTO usada;
        IF usada THEN
            RAISE EXCEPTION 'La cuenta % tiene movimientos en pólizas; no se puede desactivar ni cambiar de tipo, naturaleza, padre o agrupación', OLD.codigo
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS cuentas_contables_protege_polizas_trg ON cuentas_contables;
CREATE TRIGGER cuentas_contables_protege_polizas_trg
    BEFORE UPDATE ON cuentas_contables
    FOR EACH ROW EXECUTE FUNCTION cuentas_contables_protege_polizas_fn();
