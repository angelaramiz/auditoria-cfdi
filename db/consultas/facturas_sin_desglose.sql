-- Consulta SOLO DE LECTURA: cuenta por empresa las facturas sin desglose de
-- impuestos por concepto.
--
-- "Sin desglose" es una factura histórica anterior a la migración 043 o una
-- factura importada desde un paquete viejo del puente que no traía el desglose
-- declarado. La consulta no rellena ni modifica nada.
--
-- Para ver todas las empresas con RLS forzado, ejecutar como superusuario o
-- dueño con BYPASSRLS (por ejemplo postgres); con rol_app solo se ve la empresa
-- fijada en app.tenant_id.
SELECT
    t.id AS empresa_id,
    t.rfc,
    t.nombre,
    count(f.id) FILTER (WHERE NOT f.desglose_impuestos) AS facturas_sin_desglose,
    count(f.id) AS total_facturas
  FROM tenants t
  LEFT JOIN facturas f ON f.tenant_id = t.id
 GROUP BY t.id, t.rfc, t.nombre
 ORDER BY t.rfc, t.id;
