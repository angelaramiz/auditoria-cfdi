-- M6: conector SAT/PAC. Solicitudes de descarga masiva por empresa con su
-- estado, reintentos y paquetes procesados; historial de consultas de estatus
-- por CFDI. Las credenciales (FIEL/CIEC/llaves del PAC) siguen en la bóveda y
-- no se guardan aquí.

CREATE TABLE sat_solicitudes (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id               uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    tipo                    text NOT NULL CHECK (tipo IN ('emitidas', 'recibidas')),
    anio                    integer NOT NULL CHECK (anio BETWEEN 2000 AND 2100),
    mes                     integer NOT NULL CHECK (mes BETWEEN 1 AND 12),
    estado                  text NOT NULL DEFAULT 'pendiente'
                            CHECK (estado IN ('pendiente', 'en_proceso', 'terminada', 'rechazada', 'vencida', 'error', 'cancelada')),
    id_solicitud_pac        text,
    codigo                  text,
    mensaje                 text,
    intentos                integer NOT NULL DEFAULT 0,
    reintentos_error        integer NOT NULL DEFAULT 0,
    ultimo_error            text,
    paquetes_procesados     jsonb NOT NULL DEFAULT '[]'::jsonb,
    resumen                 jsonb,
    proxima_revision_en     timestamptz,
    creado_por              uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en               timestamptz NOT NULL DEFAULT now(),
    actualizado_en          timestamptz NOT NULL DEFAULT now(),
    terminado_en            timestamptz
);

-- Una sola descarga activa por empresa, tipo y periodo.
CREATE UNIQUE INDEX sat_solicitudes_activa_idx
    ON sat_solicitudes (tenant_id, tipo, anio, mes)
    WHERE estado IN ('pendiente', 'en_proceso');
CREATE UNIQUE INDEX sat_solicitudes_pac_idx
    ON sat_solicitudes (tenant_id, id_solicitud_pac)
    WHERE id_solicitud_pac IS NOT NULL;
CREATE INDEX sat_solicitudes_cola_idx
    ON sat_solicitudes (estado, proxima_revision_en);
CREATE INDEX sat_solicitudes_tenant_fecha_idx
    ON sat_solicitudes (tenant_id, creado_en DESC);

ALTER TABLE sat_solicitudes ENABLE ROW LEVEL SECURITY;
ALTER TABLE sat_solicitudes FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON sat_solicitudes
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

CREATE TABLE sat_estatus_cfdi (
    id              bigserial PRIMARY KEY,
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    uuid_cfdi       text NOT NULL,
    rfc_emisor      text NOT NULL,
    rfc_receptor    text NOT NULL,
    total           numeric(18,2) NOT NULL,
    estado          text NOT NULL CHECK (estado IN ('vigente', 'cancelado', 'no_encontrado')),
    estado_anterior text,
    codigo          text,
    mensaje         text,
    consultado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    consultado_en   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sat_estatus_cfdi_uuid_idx
    ON sat_estatus_cfdi (tenant_id, uuid_cfdi, consultado_en DESC);

ALTER TABLE sat_estatus_cfdi ENABLE ROW LEVEL SECURITY;
ALTER TABLE sat_estatus_cfdi FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON sat_estatus_cfdi
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON sat_solicitudes TO rol_app;
GRANT SELECT, INSERT ON sat_estatus_cfdi TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE sat_estatus_cfdi_id_seq TO rol_app;
