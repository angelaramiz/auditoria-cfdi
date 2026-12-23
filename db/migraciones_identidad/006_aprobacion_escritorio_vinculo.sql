-- La sesion que recibe el escritorio cuando el movil aprueba su acceso o login
-- tambien queda ligada a la passkey y al dispositivo que la aprobaron.
--
-- Va en migracion aparte de la 005 para que tambien se aplique en bases donde
-- la 005 ya estaba registrada como aplicada.
--
-- El ALTER necesita ACCESS EXCLUSIVE: si hay un lector largo abierto, preferimos
-- que la migracion falle rapido (y se reintente al arrancar) a esperar sin limite.
SET LOCAL lock_timeout = '5s';
ALTER TABLE cuentas_recordar_solicitudes
    ADD COLUMN IF NOT EXISTS aprobado_credencial_id uuid REFERENCES cuentas_credenciales(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS aprobado_dispositivo_id uuid REFERENCES cuentas_dispositivos(id) ON DELETE SET NULL;
