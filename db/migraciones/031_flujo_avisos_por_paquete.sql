-- Tamaño de paquete de avisos por correo para cada empresa.
--
-- El despachador agrupa por empresa y responsable hasta esta cantidad de avisos
-- en un solo correo con una tabla. Si hay más pendientes, los manda en varios
-- paquetes del mismo tamaño. El escritorio permite ajustarlo entre 1 y 100;
-- 25 es el valor por omisión.
ALTER TABLE flujo_correo_config
    ADD COLUMN avisos_por_paquete integer NOT NULL DEFAULT 25
        CHECK (avisos_por_paquete BETWEEN 1 AND 100);
