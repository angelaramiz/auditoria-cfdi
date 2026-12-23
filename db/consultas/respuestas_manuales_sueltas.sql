-- Consulta SOLO DE LECTURA: cuenta por empresa las respuestas manuales que
-- quedaron sueltas porque apuntan a un concepto que ya no existe en su factura.
--
-- Contexto: antes de la reconciliación por contenido, reimportar un XML
-- borraba e insertaba los conceptos con ids nuevos y las clasificaciones
-- manuales (item_clave = id viejo del concepto) quedaban huérfanas. Esta
-- consulta únicamente cuenta el daño histórico; no repara ni borra nada.
--
-- "cabecera" y "ajuste" no son ids de concepto y no cuentan como sueltas.
-- Para ver todas las empresas con RLS forzado, ejecutar como superusuario o
-- dueño con BYPASSRLS (por ejemplo postgres); con rol_app solo se ve la empresa
-- fijada en app.tenant_id.

WITH marcas AS (
    SELECT
        cm.tenant_id,
        count(*) AS total_respuestas_manuales,
        count(*) FILTER (
            WHERE cm.item_clave NOT IN ('cabecera', 'ajuste')
              AND NOT EXISTS (
                  SELECT 1
                    FROM conceptos c
                   WHERE c.tenant_id = cm.tenant_id
                     AND c.factura_id = cm.factura_id
                     AND c.id::text = cm.item_clave
              )
        ) AS respuestas_manuales_sueltas
      FROM clasificaciones_manuales cm
     GROUP BY cm.tenant_id
)
SELECT
    t.id AS empresa_id,
    t.rfc,
    t.nombre,
    COALESCE(m.respuestas_manuales_sueltas, 0) AS respuestas_manuales_sueltas,
    COALESCE(m.total_respuestas_manuales, 0) AS total_respuestas_manuales
  FROM tenants t
  LEFT JOIN marcas m ON m.tenant_id = t.id
 ORDER BY t.rfc, t.id;
