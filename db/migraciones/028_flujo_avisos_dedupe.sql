-- Evita avisos duplicados cuando se reimporta la misma factura o se reintenta
-- un trabajo: un área responsable puede tener como máximo un aviso vigente
-- (pendiente, enviando, enviado u omitido) por factura. Si el aviso anterior
-- quedó 'fallido', una nueva auditoría sí puede generar uno nuevo.
CREATE UNIQUE INDEX flujo_avisos_factura_rol_vigente_idx
    ON flujo_avisos (tenant_id, uuid_cfdi, rol)
    WHERE estado <> 'fallido';
