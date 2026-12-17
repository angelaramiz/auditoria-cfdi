-- M6: descarga automática mensual. Cada empresa configura si el worker pide
-- cada mes las descargas de emitidas y recibidas del mes anterior, con día y
-- hora local. El origen distingue las solicitudes programadas de las manuales
-- y evita repetirlas para el mismo periodo.

ALTER TABLE sat_solicitudes
    ADD COLUMN origen text NOT NULL DEFAULT 'manual'
    CHECK (origen IN ('manual', 'programada'));

CREATE UNIQUE INDEX sat_solicitudes_programada_idx
    ON sat_solicitudes (tenant_id, tipo, anio, mes)
    WHERE origen = 'programada';

CREATE TABLE sat_programacion (
    tenant_id       uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    activa          boolean NOT NULL DEFAULT false,
    dia_mes         integer NOT NULL DEFAULT 1 CHECK (dia_mes BETWEEN 1 AND 28),
    hora            text NOT NULL DEFAULT '08:00' CHECK (hora ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    actualizado_por uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en  timestamptz NOT NULL DEFAULT now(),
    creado_en       timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE sat_programacion ENABLE ROW LEVEL SECURITY;
ALTER TABLE sat_programacion FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON sat_programacion
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON sat_programacion TO rol_app;
