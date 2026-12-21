-- Correo saliente por API HTTPS ademas de SMTP.
--
-- El plan gratuito de Render bloquea las salidas SMTP (25, 465 y 587), asi que
-- el envio de avisos necesita un proveedor por HTTPS (Resend o Brevo). La
-- columna proveedor distingue el transporte; para HTTPS, host y puerto guardan
-- el endpoint fijo del proveedor y la clave API viaja cifrada en
-- password_cifrado. Las filas existentes siguen siendo SMTP.

ALTER TABLE flujo_correo_config
    ADD COLUMN proveedor text NOT NULL DEFAULT 'smtp'
        CHECK (proveedor IN ('smtp', 'resend', 'brevo'));
