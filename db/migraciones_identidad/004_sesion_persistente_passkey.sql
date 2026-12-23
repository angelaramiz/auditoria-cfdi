-- Sesión persistente de la PWA y entrada con passkey sin escribir el correo.
--
-- `persistente` marca las sesiones de cuenta que se renuevan solas con la
-- actividad (hasta AUDITORIA_SESION_PERSISTENTE_DIAS días de inactividad) y
-- que se guardan en el teléfono hasta pulsar Salir.
ALTER TABLE cuentas_sesiones
    ADD COLUMN IF NOT EXISTS persistente boolean NOT NULL DEFAULT false;

-- Los desafíos de acceso descubrible (sin correo) no conocen la cuenta hasta
-- que el autenticador devuelve la credencial; por eso `cuenta_id` puede ser
-- nulo y la verificación liga la credencial con su cuenta dueña.
ALTER TABLE cuentas_desafios
    ALTER COLUMN cuenta_id DROP NOT NULL;

CREATE INDEX IF NOT EXISTS cuentas_desafios_descubrible_idx
    ON cuentas_desafios (challenge, servicio, proposito)
    WHERE usado_en IS NULL;
