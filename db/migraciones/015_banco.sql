-- M7: conciliación bancaria. Cuentas por empresa, extractos cargados
-- (CSV/XLSX), movimientos normalizados y su enlace contra facturas PUE y
-- complementos de pago (REP). Todo con RLS forzado por empresa.

CREATE TABLE cuentas_bancarias (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    banco          text NOT NULL,
    nombre         text NOT NULL DEFAULT '',
    cuenta         text NOT NULL,
    clabe          text NOT NULL DEFAULT '',
    moneda         char(3) NOT NULL DEFAULT 'MXN',
    mapeo          jsonb,
    activa         boolean NOT NULL DEFAULT true,
    creado_en      timestamptz NOT NULL DEFAULT now(),
    actualizado_en timestamptz NOT NULL DEFAULT now(),
    CHECK (moneda ~ '^[A-Z]{3}$'),
    CHECK (char_length(cuenta) BETWEEN 4 AND 34),
    UNIQUE (tenant_id, banco, cuenta)
);

CREATE TABLE extractos_bancarios (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    cuenta_id              uuid NOT NULL REFERENCES cuentas_bancarias(id) ON DELETE CASCADE,
    archivo                text NOT NULL,
    sha256                 char(64) NOT NULL,
    moneda                 char(3) NOT NULL DEFAULT 'MXN',
    periodo_desde          date NOT NULL,
    periodo_hasta          date NOT NULL,
    saldo_inicial          numeric(18,2),
    saldo_final            numeric(18,2),
    total_abonos           numeric(18,2) NOT NULL DEFAULT 0,
    total_cargos           numeric(18,2) NOT NULL DEFAULT 0,
    filas_leidas           integer NOT NULL DEFAULT 0,
    movimientos_nuevos     integer NOT NULL DEFAULT 0,
    movimientos_duplicados integer NOT NULL DEFAULT 0,
    filas_ignoradas        jsonb NOT NULL DEFAULT '[]'::jsonb,
    cuadre_saldo           jsonb,
    importado_por          uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    importado_en           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, cuenta_id, sha256)
);
CREATE INDEX extractos_bancarios_periodo ON extractos_bancarios (tenant_id, cuenta_id, periodo_desde);

CREATE TABLE movimientos_bancarios (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    cuenta_id   uuid NOT NULL REFERENCES cuentas_bancarias(id) ON DELETE CASCADE,
    extracto_id uuid NOT NULL REFERENCES extractos_bancarios(id) ON DELETE CASCADE,
    fecha       date NOT NULL,
    fecha_valor date,
    tipo        text NOT NULL CHECK (tipo IN ('cargo', 'abono')),
    importe     numeric(18,2) NOT NULL CHECK (importe > 0),
    moneda      char(3) NOT NULL,
    descripcion text NOT NULL DEFAULT '',
    referencia  text NOT NULL DEFAULT '',
    saldo       numeric(18,2),
    huella      char(64) NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, cuenta_id, huella)
);
CREATE INDEX movimientos_bancarios_periodo ON movimientos_bancarios (tenant_id, cuenta_id, fecha);
CREATE INDEX movimientos_bancarios_extracto ON movimientos_bancarios (extracto_id);

-- objetivo_id apunta a facturas.id cuando tipo_objetivo = 'factura' y a
-- complementos_pago.id cuando tipo_objetivo = 'rep'. Un movimiento respalda a
-- lo sumo un objetivo y un objetivo a lo sumo un movimiento: las parcialidades
-- PPD se enlazan por REP, no por factura.
CREATE TABLE conciliaciones_bancarias (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    movimiento_id    uuid NOT NULL REFERENCES movimientos_bancarios(id) ON DELETE CASCADE,
    tipo_objetivo    text NOT NULL CHECK (tipo_objetivo IN ('factura', 'rep')),
    objetivo_id      uuid NOT NULL,
    origen           text NOT NULL CHECK (origen IN ('automatica', 'manual')),
    importe_objetivo numeric(18,2) NOT NULL,
    diferencia       numeric(18,2) NOT NULL DEFAULT 0,
    conciliado_por   uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    conciliado_en    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, movimiento_id),
    UNIQUE (tenant_id, tipo_objetivo, objetivo_id)
);
CREATE INDEX conciliaciones_bancarias_objetivo ON conciliaciones_bancarias (tenant_id, tipo_objetivo, objetivo_id);

ALTER TABLE cuentas_bancarias ENABLE ROW LEVEL SECURITY;
ALTER TABLE cuentas_bancarias FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON cuentas_bancarias
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE extractos_bancarios ENABLE ROW LEVEL SECURITY;
ALTER TABLE extractos_bancarios FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON extractos_bancarios
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE movimientos_bancarios ENABLE ROW LEVEL SECURITY;
ALTER TABLE movimientos_bancarios FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON movimientos_bancarios
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE conciliaciones_bancarias ENABLE ROW LEVEL SECURITY;
ALTER TABLE conciliaciones_bancarias FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON conciliaciones_bancarias
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON cuentas_bancarias, extractos_bancarios,
    movimientos_bancarios, conciliaciones_bancarias TO rol_app;
