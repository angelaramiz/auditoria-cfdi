-- Contexto de vehículo por factura y preguntas no bloqueantes de posible duplicado.
--
-- Migración aditiva:
-- - ``contextos_gastos`` guarda unidad, placas, uso, kilometraje, responsable y
--   nota por factura (item_clave '' es el contexto de toda la factura; queda
--   preparado para detalle por renglón). La pregunta mensual de contexto se
--   conserva como resumen y la alerta de combustible revisa el contexto por
--   factura.
-- - ``preguntas_contables.tipo`` acepta ``duplicado`` para las revisiones de
--   posible duplicado (mismo RFC, fecha, moneda, total e IVA con UUID distinto).
--   Son no bloqueantes: no cuentan como pendientes de clasificación ni impiden
--   cerrar el periodo, y nunca excluyen facturas automáticamente.
--
-- La 042 sigue reservada; esta es la 045.

CREATE TABLE IF NOT EXISTS contextos_gastos (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id        uuid NOT NULL,
    factura_uuid      text NOT NULL,
    item_clave        text NOT NULL DEFAULT '',
    tipo_contexto     text NOT NULL DEFAULT 'vehiculo'
                      CHECK (tipo_contexto IN ('vehiculo', 'viaje', 'proyecto', 'cliente')),
    unidad            text NOT NULL CHECK (char_length(btrim(unidad)) BETWEEN 1 AND 120),
    placas            text NOT NULL CHECK (char_length(btrim(placas)) BETWEEN 1 AND 30),
    uso               text NOT NULL CHECK (char_length(btrim(uso)) BETWEEN 1 AND 200),
    kilometraje       numeric(12,1) CHECK (kilometraje IS NULL OR kilometraje >= 0),
    responsable       text NOT NULL DEFAULT '',
    nota              text NOT NULL DEFAULT '',
    respondido_por    uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    respondido_en     timestamptz NOT NULL DEFAULT now(),
    actualizado_en    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id, item_clave),
    -- Usa el índice único facturas_tenant_id_id_uidx de la 043 para impedir
    -- que un contexto de una empresa apunte a una factura de otra.
    FOREIGN KEY (tenant_id, factura_id)
        REFERENCES facturas (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS contextos_gastos_factura_idx
    ON contextos_gastos (tenant_id, factura_uuid);
CREATE INDEX IF NOT EXISTS contextos_gastos_tenant_idx
    ON contextos_gastos (tenant_id, actualizado_en DESC);

ALTER TABLE contextos_gastos ENABLE ROW LEVEL SECURITY;
ALTER TABLE contextos_gastos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON contextos_gastos;
CREATE POLICY aislamiento_tenant ON contextos_gastos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON contextos_gastos TO rol_app;

DO $$
DECLARE
    nombre_restriccion text;
BEGIN
    SELECT conname
      INTO nombre_restriccion
      FROM pg_constraint
     WHERE conrelid = 'preguntas_contables'::regclass
       AND contype = 'c'
       AND pg_get_constraintdef(oid) LIKE '%tipo%clasificacion%contexto%';
    IF nombre_restriccion IS NOT NULL THEN
        EXECUTE format('ALTER TABLE preguntas_contables DROP CONSTRAINT %I', nombre_restriccion);
    END IF;
END $$;

ALTER TABLE preguntas_contables
    ADD CONSTRAINT preguntas_contables_tipo_check
    CHECK (tipo IN ('clasificacion', 'contexto', 'duplicado'));
