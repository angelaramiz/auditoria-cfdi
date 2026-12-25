-- Pendientes de reauditoría por cierre (hallazgos A, B y C del dictamen 53a3eda).
--
-- Un complemento que afecta a una factura LISTO puede llegar:
--   * durante un cierre en curso (hay constancia vigente en Auditoría), o
--   * con el mes ya cerrado (o con un aviso local "cerrado" atrasado).
-- En ambos casos no se altera la factura, ni el mes, ni la segunda revisión:
-- se guarda aquí un pendiente persistente. El ciclo lo ejecuta cuando
-- Contabilidad confirma que el periodo está abierto; mientras exista un
-- pendiente para el periodo, Auditoría no otorga constancia ni permite usar
-- una constancia para cerrar ese mes.
--
-- Migración aditiva. Reversa:
-- DROP TABLE IF EXISTS flujo_pendientes_cierre;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '050b_paneles_pendientes_cierre.sql';

CREATE TABLE IF NOT EXISTS flujo_pendientes_cierre (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid    text NOT NULL,
    tipo            text NOT NULL DEFAULT 'reauditoria_complemento'
                    CHECK (tipo IN ('reauditoria_complemento')),
    periodo_anio    integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes     integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    estado          text NOT NULL DEFAULT 'pendiente'
                    CHECK (estado IN ('pendiente', 'resuelto')),
    motivo          text,
    intentos        integer NOT NULL DEFAULT 0 CHECK (intentos >= 0),
    ultimo_error    text,
    creado_en       timestamptz NOT NULL DEFAULT now(),
    actualizado_en  timestamptz NOT NULL DEFAULT now(),
    resuelto_en     timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS flujo_pendientes_cierre_un_pendiente_idx
    ON flujo_pendientes_cierre (tenant_id, factura_id, tipo)
    WHERE estado = 'pendiente';
CREATE INDEX IF NOT EXISTS flujo_pendientes_cierre_periodo_idx
    ON flujo_pendientes_cierre (tenant_id, periodo_anio, periodo_mes, estado);

ALTER TABLE flujo_pendientes_cierre ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_pendientes_cierre FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_pendientes_cierre;
CREATE POLICY aislamiento_tenant ON flujo_pendientes_cierre
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
REVOKE ALL ON flujo_pendientes_cierre FROM rol_app;
GRANT SELECT, INSERT, UPDATE ON flujo_pendientes_cierre TO rol_app;
