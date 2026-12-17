-- M8: clasificación contable, resultados y alertas.
--
-- Catálogo de cuentas y reglas por empresa, cola de preguntas para el
-- fiscalista (clasificación y contexto), clasificaciones manuales sobre
-- conceptos, parámetros de alertas y proveedores en lista de vigilancia.
-- Todo con RLS forzado por empresa.
--
-- También agrega la hora de emisión del CFDI (atributo Fecha con hora) a
-- facturas, para detectar comprobantes emitidos fuera del horario laboral.
-- Es hora local del comprobante, sin zona horaria; se guarda tal cual.

ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_hora timestamp;

CREATE TABLE cuentas_contables (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    codigo              text NOT NULL CHECK (codigo ~ '^[A-Z0-9][A-Z0-9._-]{0,19}$'),
    nombre              text NOT NULL CHECK (char_length(nombre) BETWEEN 2 AND 120),
    tipo                text NOT NULL CHECK (tipo IN ('ingreso', 'costo', 'gasto')),
    deducible           boolean NOT NULL DEFAULT true,
    contexto            text CHECK (contexto IS NULL OR contexto = 'vehiculo'),
    presupuesto_mensual numeric(18,2) CHECK (presupuesto_mensual IS NULL OR presupuesto_mensual >= 0),
    activa              boolean NOT NULL DEFAULT true,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, codigo)
);

CREATE TABLE reglas_contables (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    ambito            text NOT NULL CHECK (ambito IN ('emitida', 'recibida')),
    tipo              text NOT NULL CHECK (tipo IN ('clave_prod_serv', 'descripcion', 'rfc_contraparte')),
    patron            text NOT NULL,
    patron_normalizado text NOT NULL,
    cuenta_id         uuid NOT NULL REFERENCES cuentas_contables(id) ON DELETE RESTRICT,
    prioridad         integer NOT NULL DEFAULT 100 CHECK (prioridad BETWEEN 0 AND 1000),
    activa            boolean NOT NULL DEFAULT true,
    nota              text NOT NULL DEFAULT '',
    creada_por        uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en         timestamptz NOT NULL DEFAULT now(),
    actualizado_en    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX reglas_contables_unicas
    ON reglas_contables (tenant_id, ambito, tipo, patron_normalizado);
CREATE INDEX reglas_contables_cuenta ON reglas_contables (tenant_id, cuenta_id);

-- Cola de dudas del fiscalista. Una pregunta de clasificación identifica un
-- concepto (o la cabecera/ajuste de una factura sin conceptos) que las reglas
-- no resuelven; una de contexto pide datos del negocio (por ejemplo, unidad,
-- placas y uso del vehículo cuando hay gastos de combustible).
CREATE TABLE preguntas_contables (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    clave               text NOT NULL,
    tipo                text NOT NULL CHECK (tipo IN ('clasificacion', 'contexto')),
    periodo_anio        integer NOT NULL CHECK (periodo_anio BETWEEN 2000 AND 2100),
    periodo_mes         integer NOT NULL CHECK (periodo_mes BETWEEN 1 AND 12),
    estado              text NOT NULL DEFAULT 'abierta' CHECK (estado IN ('abierta', 'respondida', 'cerrada')),
    cierre_motivo       text,
    factura_id          uuid REFERENCES facturas(id) ON DELETE SET NULL,
    factura_uuid        text,
    item_clave          text,
    ambito              text CHECK (ambito IS NULL OR ambito IN ('emitida', 'recibida')),
    rfc_contraparte     text,
    nombre_contraparte  text,
    clave_prod_serv     text,
    descripcion         text,
    importe             numeric(18,2),
    signo               integer,
    motivo              text,
    opciones            jsonb,
    pregunta            text NOT NULL,
    respuesta           jsonb,
    respondida_por      uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    respondida_en       timestamptz,
    creada_en           timestamptz NOT NULL DEFAULT now(),
    actualizado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, clave)
);
CREATE INDEX preguntas_contables_periodo
    ON preguntas_contables (tenant_id, periodo_anio, periodo_mes, estado);

-- Respuesta manual del fiscalista sobre un concepto concreto (o cabecera o
-- ajuste de una factura). Tiene prioridad sobre las reglas. La justificación
-- es la nota escrita que explica la decisión ante el auditor.
CREATE TABLE clasificaciones_manuales (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    item_clave      text NOT NULL,
    cuenta_id       uuid NOT NULL REFERENCES cuentas_contables(id) ON DELETE RESTRICT,
    justificacion   text NOT NULL DEFAULT '',
    pregunta_id     uuid REFERENCES preguntas_contables(id) ON DELETE SET NULL,
    registrado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en       timestamptz NOT NULL DEFAULT now(),
    actualizado_en  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id, item_clave)
);
CREATE INDEX clasificaciones_manuales_cuenta ON clasificaciones_manuales (tenant_id, cuenta_id);

CREATE TABLE parametros_contables (
    tenant_id                  uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    hora_inicio                time NOT NULL DEFAULT '08:00',
    hora_fin                   time NOT NULL DEFAULT '18:00',
    dias_laborales             smallint[] NOT NULL DEFAULT '{1,2,3,4,5}',
    factor_atipico             numeric(6,2) NOT NULL DEFAULT 3.00 CHECK (factor_atipico >= 1),
    meses_historial            smallint NOT NULL DEFAULT 6 CHECK (meses_historial BETWEEN 1 AND 24),
    minimo_facturas_historial  smallint NOT NULL DEFAULT 3 CHECK (minimo_facturas_historial BETWEEN 1 AND 100),
    actualizado_por            uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en             timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE proveedores_vigilancia (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    rfc           text NOT NULL,
    motivo        text NOT NULL,
    fuente        text NOT NULL DEFAULT '',
    agregado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    agregado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, rfc)
);

ALTER TABLE cuentas_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE cuentas_contables FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON cuentas_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE reglas_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE reglas_contables FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON reglas_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE preguntas_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE preguntas_contables FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON preguntas_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE clasificaciones_manuales ENABLE ROW LEVEL SECURITY;
ALTER TABLE clasificaciones_manuales FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON clasificaciones_manuales
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE parametros_contables ENABLE ROW LEVEL SECURITY;
ALTER TABLE parametros_contables FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON parametros_contables
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE proveedores_vigilancia ENABLE ROW LEVEL SECURITY;
ALTER TABLE proveedores_vigilancia FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON proveedores_vigilancia
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON cuentas_contables, reglas_contables,
    preguntas_contables, clasificaciones_manuales, parametros_contables,
    proveedores_vigilancia TO rol_app;
