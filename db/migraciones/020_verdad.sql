-- Fuente de verdad y evidencia: qué afirma el sistema de cada factura, con
-- qué fuente se contrasta, qué autoridad decide y si una contradicción es un
-- hallazgo real o un falso positivo revisado por una persona. Todo queda por
-- empresa con RLS forzado.
--
-- Los expedientes, hechos y descartes son derivados: se recalculan desde las
-- fuentes (XML original, SAT, REP, banco, orden de compra y recálculo). El
-- descarte guarda la huella exacta de la contradicción que se revisó: si la
-- evidencia cambia, el descarte deja de aplicar y el hecho vuelve a abrirse.

CREATE TABLE verdad_expedientes (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id        uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid      text NOT NULL,
    veredicto         text NOT NULL
                      CHECK (veredicto IN ('verificado', 'parcial', 'con_contradicciones', 'no_verificable')),
    total_hechos      integer NOT NULL DEFAULT 0,
    confirmados       integer NOT NULL DEFAULT 0,
    consistentes      integer NOT NULL DEFAULT 0,
    contradictorios   integer NOT NULL DEFAULT 0,
    no_verificables   integer NOT NULL DEFAULT 0,
    descartados       integer NOT NULL DEFAULT 0,
    resumen           jsonb NOT NULL DEFAULT '{}'::jsonb,
    calculado_en      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id)
);
CREATE INDEX verdad_expedientes_tenant_idx ON verdad_expedientes (tenant_id, veredicto);

CREATE TABLE verdad_hechos (
    id                   bigserial PRIMARY KEY,
    tenant_id            uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id           uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    clave                text NOT NULL,
    etiqueta             text NOT NULL,
    valor_afirmado       text,
    valor_verdad         text,
    veredicto            text NOT NULL
                         CHECK (veredicto IN ('confirmado', 'consistente', 'contradicho', 'no_verificable', 'descartado')),
    autoridad            text,
    causante             text,
    motivo               text NOT NULL DEFAULT '',
    evidencia            jsonb NOT NULL DEFAULT '[]'::jsonb,
    huella_contradiccion char(64),
    actualizado_en       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id, clave)
);
CREATE INDEX verdad_hechos_veredicto_idx ON verdad_hechos (tenant_id, veredicto);

CREATE TABLE verdad_descartes (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id            uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id           uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    clave                text NOT NULL,
    huella_contradiccion char(64) NOT NULL,
    valor_afirmado       text,
    valor_verdad         text,
    motivo               text NOT NULL CHECK (char_length(motivo) BETWEEN 10 AND 500),
    activo               boolean NOT NULL DEFAULT true,
    descartado_por       uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    descartado_en        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, factura_id, clave)
);
CREATE INDEX verdad_descartes_activo_idx ON verdad_descartes (tenant_id, factura_id) WHERE activo;

ALTER TABLE verdad_expedientes ENABLE ROW LEVEL SECURITY;
ALTER TABLE verdad_expedientes FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON verdad_expedientes
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE verdad_hechos ENABLE ROW LEVEL SECURITY;
ALTER TABLE verdad_hechos FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON verdad_hechos
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

ALTER TABLE verdad_descartes ENABLE ROW LEVEL SECURITY;
ALTER TABLE verdad_descartes FORCE ROW LEVEL SECURITY;
CREATE POLICY aislamiento_tenant ON verdad_descartes
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());

GRANT SELECT, INSERT, UPDATE, DELETE ON verdad_expedientes, verdad_hechos, verdad_descartes TO rol_app;
GRANT USAGE, SELECT ON SEQUENCE verdad_hechos_id_seq TO rol_app;
