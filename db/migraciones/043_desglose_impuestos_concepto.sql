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

-- Llaves únicas para que las foráneas compuestas de concepto_impuestos no
-- acepten conceptos de otra empresa ni de otra factura.
CREATE UNIQUE INDEX IF NOT EXISTS facturas_tenant_id_id_uidx
    ON facturas (tenant_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS conceptos_tenant_factura_id_id_uidx
    ON conceptos (tenant_id, factura_id, id);

CREATE TABLE IF NOT EXISTS concepto_impuestos (
    id            bigserial PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id    uuid NOT NULL,
    concepto_id   bigint NOT NULL,
    orden         integer NOT NULL DEFAULT 0,
    tipo          text NOT NULL CHECK (tipo IN ('traslado', 'retencion')),
    impuesto      text NOT NULL CHECK (impuesto <> ''),
    base          numeric(24,6) NOT NULL,
    tipo_factor   text NOT NULL CHECK (tipo_factor IN ('Tasa', 'Cuota', 'Exento')),
    tasa_o_cuota  numeric(24,6),
    importe       numeric(24,6),
    CHECK (
        (tipo_factor = 'Exento' AND tasa_o_cuota IS NULL AND importe IS NULL)
        OR (
            tipo_factor IN ('Tasa', 'Cuota')
            AND tasa_o_cuota IS NOT NULL AND importe IS NOT NULL
        )
    ),
    FOREIGN KEY (tenant_id, factura_id)
        REFERENCES facturas (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, factura_id, concepto_id)
        REFERENCES conceptos (tenant_id, factura_id, id) ON DELETE CASCADE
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
-- DROP INDEX IF EXISTS conceptos_tenant_factura_id_id_uidx;
-- DROP INDEX IF EXISTS facturas_tenant_id_id_uidx;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '043_desglose_impuestos_concepto.sql';
