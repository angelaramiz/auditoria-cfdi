-- Marca de mes completo en el paquete de Contabilidad -> Auditoría (opción A).
--
-- El paquete incluye facturas y el resumen del mes, pero Auditoría necesita
-- saber si el mes estaba completo al sincronizarlo para no confirmar el hecho
-- ``contabilidad`` mientras Contabilidad tenga renglones sin clasificar.
--
-- La marca queda en cada fila de factura (todas las filas del mismo paquete
-- comparten el estado) y también en una tabla por empresa y mes para poder
-- recordar un mes sincronizado aunque el paquete llegue sin facturas.
-- Las columnas son nullable y NO tienen DEFAULT ni relleno: las filas
-- importadas antes de esta migración quedan con NULL, que significa «paquete
-- sin marca» y nunca se trata como completo. Un paquete viejo que llegue
-- después escribe NULL en sus filas y en la tabla de periodos.
--
-- Es una migración aditiva; no toca la 039 (bandeja) ni las de identidad.

ALTER TABLE puente_contabilidad
    ADD COLUMN IF NOT EXISTS paquete_completo boolean,
    ADD COLUMN IF NOT EXISTS paquete_pendientes integer;

CREATE TABLE IF NOT EXISTS puente_contabilidad_periodos (
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    periodo_anio        integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes         integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    paquete_completo    boolean,
    paquete_pendientes  integer,
    importado_en        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, periodo_anio, periodo_mes)
);

ALTER TABLE puente_contabilidad_periodos ENABLE ROW LEVEL SECURITY;
ALTER TABLE puente_contabilidad_periodos FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON puente_contabilidad_periodos;
CREATE POLICY aislamiento_tenant ON puente_contabilidad_periodos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON puente_contabilidad_periodos TO rol_app;
