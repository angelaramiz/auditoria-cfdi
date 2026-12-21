-- Avisos a proveedores con aprobacion previa e idempotencia de envio.
--
-- Los avisos al area proveedor nacen en 'por_aprobar' y no salen hasta que
-- un administrador o fiscalista los aprueba. Cada paquete guarda el
-- Message-ID determinista con el que se envia y el identificador devuelto por
-- el proveedor, para que el rescate tras una caida no duplique el correo.
ALTER TABLE flujo_avisos DROP CONSTRAINT IF EXISTS flujo_avisos_estado_check;
ALTER TABLE flujo_avisos
    ADD CONSTRAINT flujo_avisos_estado_check
    CHECK (estado IN ('pendiente', 'enviando', 'enviado', 'fallido', 'omitido', 'por_aprobar'));
ALTER TABLE flujo_avisos ADD COLUMN IF NOT EXISTS mensaje_id text;
ALTER TABLE flujo_avisos ADD COLUMN IF NOT EXISTS proveedor_id text;
