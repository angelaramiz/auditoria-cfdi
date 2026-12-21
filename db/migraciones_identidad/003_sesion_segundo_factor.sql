-- Segundo factor verificado en la sesion de la cuenta base.
-- Las sesiones existentes se consideran ya verificadas; las nuevas se marcan
-- como pendientes cuando solo hubo contrasena (registro o primer alta) y se
-- promueven al activar MFA o registrar una passkey.
ALTER TABLE cuentas_sesiones
    ADD COLUMN IF NOT EXISTS segundo_factor boolean NOT NULL DEFAULT true;
