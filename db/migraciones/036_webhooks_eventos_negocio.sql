-- Amplía los eventos válidos de webhooks de salida con dos eventos de negocio:
-- factura.conciliada (un movimiento bancario se enlaza a una factura PUE o a
-- las facturas de un REP) y complemento_pago.registrado (entra un REP por
-- cualquier canal). Los webhooks existentes conservan su lista actual.

ALTER TABLE webhooks_salida DROP CONSTRAINT webhooks_eventos_validos;

ALTER TABLE webhooks_salida
    ADD CONSTRAINT webhooks_eventos_validos
    CHECK (
        cardinality(eventos) > 0
        AND eventos <@ ARRAY[
            'factura.auditada',
            'factura.estatus_cambio',
            'factura.conciliada',
            'complemento_pago.registrado'
        ]::text[]
    );
