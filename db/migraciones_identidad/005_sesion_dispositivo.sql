-- Sesiones de cuenta ligadas al dispositivo y a la passkey que las originaron.
--
-- Permite que al revocar un dispositivo o una passkey se cierren de inmediato
-- las sesiones abiertas con ellos, incluida la sesión persistente de la PWA.
-- Las sesiones anteriores a esta migración quedan con ambas columnas nulas y
-- siguen venciendo por inactividad y por la vida máxima absoluta (M1).
ALTER TABLE cuentas_sesiones
    ADD COLUMN IF NOT EXISTS dispositivo_id uuid REFERENCES cuentas_dispositivos(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS credencial_id uuid REFERENCES cuentas_credenciales(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS cuentas_sesiones_dispositivo_idx
    ON cuentas_sesiones (dispositivo_id) WHERE revocada_en IS NULL;

CREATE INDEX IF NOT EXISTS cuentas_sesiones_credencial_idx
    ON cuentas_sesiones (credencial_id) WHERE revocada_en IS NULL;

-- La sesion que recibe el escritorio cuando el movil aprueba su acceso o login
-- tambien queda ligada a la passkey y al dispositivo que la aprobaron.
ALTER TABLE cuentas_recordar_solicitudes
    ADD COLUMN IF NOT EXISTS aprobado_credencial_id uuid REFERENCES cuentas_credenciales(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS aprobado_dispositivo_id uuid REFERENCES cuentas_dispositivos(id) ON DELETE SET NULL;
