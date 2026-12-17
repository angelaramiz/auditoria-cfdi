-- M7: reparto 1:N de un movimiento bancario entre varios documentos.
-- Un mismo movimiento puede respaldar varias facturas PUE o complementos de
-- pago (reparto manual) solo cuando la suma de los documentos cuadra al
-- centavo con el importe del movimiento. Cada documento sigue teniendo un
-- solo movimiento de respaldo.

ALTER TABLE conciliaciones_bancarias
    DROP CONSTRAINT conciliaciones_bancarias_tenant_id_movimiento_id_key;

ALTER TABLE conciliaciones_bancarias
    ADD CONSTRAINT conciliaciones_bancarias_movimiento_objetivo_key
    UNIQUE (tenant_id, movimiento_id, tipo_objetivo, objetivo_id);

CREATE INDEX conciliaciones_bancarias_movimiento
    ON conciliaciones_bancarias (tenant_id, movimiento_id);
