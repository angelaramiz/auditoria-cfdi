-- Cada webhook elige a qué eventos suscribirse. Los webhooks que ya existían
-- siguen recibiendo solo factura.auditada; los nuevos pueden suscribirse
-- también a factura.estatus_cambio (cuando cambia el estatus en el SAT).

ALTER TABLE webhooks_salida
    ADD COLUMN eventos text[] NOT NULL DEFAULT ARRAY['factura.auditada']::text[];

ALTER TABLE webhooks_salida
    ADD CONSTRAINT webhooks_eventos_validos
    CHECK (
        cardinality(eventos) > 0
        AND eventos <@ ARRAY['factura.auditada', 'factura.estatus_cambio']::text[]
    );
