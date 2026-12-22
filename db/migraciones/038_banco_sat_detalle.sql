-- Claves del SAT y detalle del receptor del CFDI para la conciliación manual.
--
-- El parser ya leía UsoCFDI, Exportacion, regimenes y ClaveUnidad/ObjetoImp,
-- pero solo vivían en memoria durante la auditoría. Ahora se guardan para
-- mostrarlos en la plantilla de conciliación junto con el nombre del receptor
-- (el cliente, en las facturas emitidas) y las claves de cada concepto.
-- Las facturas importadas antes de esta migración quedan con cadena vacía;
-- se llenan al reimportar su XML.

ALTER TABLE facturas ADD COLUMN IF NOT EXISTS nombre_receptor text NOT NULL DEFAULT '';
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS uso_cfdi varchar(4) NOT NULL DEFAULT '';
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS exportacion varchar(2) NOT NULL DEFAULT '';
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS regimen_emisor varchar(3) NOT NULL DEFAULT '';
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS regimen_receptor varchar(3) NOT NULL DEFAULT '';

ALTER TABLE conceptos ADD COLUMN IF NOT EXISTS clave_unidad varchar(20) NOT NULL DEFAULT '';
ALTER TABLE conceptos ADD COLUMN IF NOT EXISTS objeto_imp varchar(2) NOT NULL DEFAULT '';
