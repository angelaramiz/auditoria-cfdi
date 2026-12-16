-- M4: estado del sondeo de buzones de correo (IMAP/OAuth2) por empresa.
-- El worker deja aquí la última revisión y el último error visible sin abrir
-- la configuración cifrada.

ALTER TABLE canales_config
    ADD COLUMN ultimo_sondeo_en timestamptz,
    ADD COLUMN ultimo_error text,
    ADD COLUMN ultimos_mensajes integer NOT NULL DEFAULT 0;
