-- Esquema base. Multi-empresa desde la primera tabla.
-- Cada tabla de negocio lleva tenant_id aunque se pueda deducir del padre:
-- así la política de aislamiento es una comparación simple y no un join.

CREATE TABLE tenants (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    nombre      text NOT NULL,
    rfc         text NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (rfc)
);

CREATE TABLE facturas (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    uuid_cfdi       text NOT NULL,
    tipo            char(1) NOT NULL DEFAULT 'I',
    rfc_emisor      text NOT NULL,
    nombre_emisor   text NOT NULL,
    rfc_receptor    text NOT NULL,
    fecha           date NOT NULL,
    moneda          char(3) NOT NULL DEFAULT 'MXN',
    tipo_cambio     numeric(18,6) NOT NULL DEFAULT 1,
    metodo_pago     char(3) NOT NULL,
    forma_pago      char(2) NOT NULL,
    subtotal        numeric(18,2) NOT NULL,
    descuento       numeric(18,2) NOT NULL DEFAULT 0,
    total           numeric(18,2) NOT NULL,
    iva_trasladado  numeric(18,2) NOT NULL DEFAULT 0,
    iva_retenido    numeric(18,2) NOT NULL DEFAULT 0,
    isr_retenido    numeric(18,2) NOT NULL DEFAULT 0,
    ieps            numeric(18,2) NOT NULL DEFAULT 0,
    estatus_sat     text NOT NULL DEFAULT 'vigente',
    uuid_relacionado text,
    xml_hash        text,
    creado_en       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, uuid_cfdi)
);

CREATE TABLE conceptos (
    id              bigserial PRIMARY KEY,
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id      uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    clave_prod_serv text NOT NULL,
    descripcion     text NOT NULL,
    cantidad        numeric(18,4) NOT NULL,
    valor_unitario  numeric(18,4) NOT NULL,
    descuento       numeric(18,2) NOT NULL DEFAULT 0,
    tasa_iva        numeric(6,4) NOT NULL DEFAULT 0.1600,
    iva_exento      boolean NOT NULL DEFAULT false,
    tasa_ieps       numeric(6,4) NOT NULL DEFAULT 0,
    importe         numeric(18,2) NOT NULL
);

CREATE TABLE complementos_pago (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    uuid_rep    text NOT NULL,
    rfc_emisor  text NOT NULL,
    rfc_receptor text NOT NULL,
    fecha_pago  date NOT NULL,
    forma_pago  char(2) NOT NULL,
    moneda      char(3) NOT NULL,
    tipo_cambio numeric(18,6) NOT NULL DEFAULT 1,
    monto_total numeric(18,2) NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, uuid_rep)
);

CREATE TABLE doctos_pago (
    id              bigserial PRIMARY KEY,
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    complemento_id  uuid NOT NULL REFERENCES complementos_pago(id) ON DELETE CASCADE,
    uuid_factura    text NOT NULL,
    moneda_dr       char(3) NOT NULL,
    equivalencia    numeric(18,6) NOT NULL DEFAULT 1,
    num_parcialidad integer NOT NULL,
    imp_pagado      numeric(18,2) NOT NULL,
    saldo_anterior  numeric(18,2) NOT NULL,
    saldo_insoluto  numeric(18,2) NOT NULL
);

CREATE TABLE cotizaciones (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    uuid_factura text NOT NULL,
    folio       text NOT NULL,
    rfc_proveedor text NOT NULL,
    monto       numeric(18,2) NOT NULL,
    aprobada    boolean NOT NULL DEFAULT false
);

CREATE TABLE pagos (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    uuid_factura text NOT NULL,
    monto       numeric(18,2) NOT NULL,
    fecha       date NOT NULL,
    referencia  text
);

CREATE TABLE auditorias (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id  uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    estado      text NOT NULL,
    cuenta      text,
    total       numeric(18,2) NOT NULL,
    ejecutada_en timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hallazgos (
    id          bigserial PRIMARY KEY,
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    auditoria_id uuid NOT NULL REFERENCES auditorias(id) ON DELETE CASCADE,
    gate        char(2) NOT NULL,
    codigo      text NOT NULL,
    gravedad    text NOT NULL,
    mensaje     text NOT NULL,
    esperado    text,
    encontrado  text,
    causante    text,
    accion      text,
    estado      text NOT NULL DEFAULT 'abierto'
);

CREATE INDEX idx_facturas_tenant_fecha  ON facturas (tenant_id, fecha DESC);
CREATE INDEX idx_facturas_tenant_emisor ON facturas (tenant_id, rfc_emisor);
CREATE INDEX idx_conceptos_factura      ON conceptos (factura_id);
CREATE INDEX idx_doctos_complemento     ON doctos_pago (complemento_id);
CREATE INDEX idx_doctos_uuid            ON doctos_pago (tenant_id, uuid_factura);
CREATE INDEX idx_hallazgos_auditoria    ON hallazgos (auditoria_id);
