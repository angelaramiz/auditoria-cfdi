-- Bandeja de facturas: la última auditoría de cada factura se consulta con un
-- LATERAL que ordena por factura_id, ejecutada_en DESC, id DESC. Sin este
-- índice, cada factura recorre la tabla completa de auditorías.
-- Migración lista para aplicar; en producción solo con OK de Angel.

CREATE INDEX IF NOT EXISTS auditorias_factura_ejecutada_idx
    ON auditorias (factura_id, ejecutada_en DESC, id DESC);
