-- Correcciones de la revisión intermedia de paneles (M1, B13).
--
-- 1) facturas.procedencia conserva el origen real del documento (xml, excel, csv,
--    pdf). Antes la procedencia se deducía de desglose_impuestos y un XML sin
--    conceptos se trataba como Excel al reprocesar. Las filas históricas quedan
--    en NULL y el código conserva el criterio anterior como respaldo.
-- 2) flujo_worker_latido deja de ser escribible por rol_app: el latido lo
--    publica el worker con el dueño de la base; la API solo lo lee.
--
-- Reversa:
-- ALTER TABLE facturas DROP COLUMN IF EXISTS procedencia;
-- GRANT INSERT, UPDATE ON flujo_worker_latido TO rol_app;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '047_paneles_procedencia_latido.sql';

ALTER TABLE facturas
    ADD COLUMN IF NOT EXISTS procedencia text;

REVOKE INSERT, UPDATE, DELETE ON flujo_worker_latido FROM rol_app;
GRANT SELECT ON flujo_worker_latido TO rol_app;
