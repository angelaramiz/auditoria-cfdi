-- Desglose de impuestos y retenciones declarado por concepto.
--
-- Guarda cada traslado y cada retención tal como viene en el XML del concepto:
-- tipo, impuesto, base, tipo de factor, tasa o cuota e importe. No recalcula ni
-- redondea lo declarado. Los conceptos Exento llevan tasa_o_cuota e importe
-- NULL (no cero).
--
-- La marca facturas.desglose_impuestos indica si el origen trajo desglose por
-- concepto. Las facturas históricas y los paquetes viejos del puente quedan en
-- false ("sin desglose"); la migración no rellena facturas históricas.
--
-- Migración aditiva 043; la 042 sigue reservada. No cambia cifras del Libro de
-- IVA ni del estado de resultados.

ALTER TABLE facturas
    ADD COLUMN IF NOT EXISTS desglose_impuestos boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS concepto_impuestos (
    id            bigserial PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id    uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    concepto_id   bigint NOT NULL REFERENCES conceptos(id) ON DELETE CASCADE,
    orden         integer NOT NULL DEFAULT 0,
    tipo          text NOT NULL CHECK (tipo IN ('traslado', 'retencion')),
    impuesto      text NOT NULL CHECK (impuesto <> ''),
    base          numeric(24,6) NOT NULL,
    tipo_factor   text NOT NULL CHECK (tipo_factor IN ('Tasa', 'Cuota', 'Exento')),
    tasa_o_cuota  numeric(24,6),
    importe       numeric(24,6),
    CHECK (tipo_factor <> 'Exento' OR (tasa_o_cuota IS NULL AND importe IS NULL))
);

CREATE INDEX IF NOT EXISTS concepto_impuestos_factura_idx
    ON concepto_impuestos (tenant_id, factura_id);
CREATE INDEX IF NOT EXISTS concepto_impuestos_concepto_idx
    ON concepto_impuestos (concepto_id);

ALTER TABLE concepto_impuestos ENABLE ROW LEVEL SECURITY;
ALTER TABLE concepto_impuestos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON concepto_impuestos;
CREATE POLICY aislamiento_tenant ON concepto_impuestos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON concepto_impuestos TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE concepto_impuestos_id_seq TO rol_app;

-- Reversión (solo si se revierte la función; pierde el desglose por concepto):
-- DROP TABLE IF EXISTS concepto_impuestos;
-- ALTER TABLE facturas DROP COLUMN IF EXISTS desglose_impuestos;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '043_desglose_impuestos_concepto.sql';
