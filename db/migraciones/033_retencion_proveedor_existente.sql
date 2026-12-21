-- Retiene los avisos al proveedor que ya estaban en cola antes de la
-- aprobacion previa. Los que ya salieron (enviado/omitido/fallido) no se tocan.
UPDATE flujo_avisos
   SET estado = 'por_aprobar',
       reclamado_en = NULL,
       proximo_intento_en = NULL,
       ultimo_error = 'Requiere aprobación de Administración o Fiscalía antes de enviarse al proveedor.',
       actualizado_en = now()
 WHERE rol = 'proveedor' AND estado IN ('pendiente', 'enviando');
