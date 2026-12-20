-- El worker recorre todas las empresas con la conexión de su dueño (usuario
-- auditoria) para reclamar trabajos, encolar correos y descargas SAT, recuperar
-- trabajos atorados y escribir en la bitácora. En PostgreSQL gestionado sin
-- superusuario, FORCE ROW LEVEL SECURITY también somete al dueño: sin
-- app.tenant_id fijado, sus SELECT sobre trabajos devuelven cero filas y los
-- INSERT fallan, así que los trabajos quedaban pendientes aunque el worker
-- estuviera vivo.
--
-- Estas tablas son el directorio de trabajo del worker. Se quita FORCE (no
-- ENABLE): el dueño que usan migraciones y worker puede ver todas las empresas;
-- rol_app, que es el rol con el que atiende la API cada petición, sigue sujeto
-- a RLS y solo ve la empresa de su sesión. Las tablas de datos fiscales,
-- bancarios y contables conservan FORCE.
ALTER TABLE trabajos NO FORCE ROW LEVEL SECURITY;
ALTER TABLE canales_config NO FORCE ROW LEVEL SECURITY;
ALTER TABLE sat_solicitudes NO FORCE ROW LEVEL SECURITY;
ALTER TABLE sat_programacion NO FORCE ROW LEVEL SECURITY;
ALTER TABLE secretos_boveda NO FORCE ROW LEVEL SECURITY;
ALTER TABLE bitacora NO FORCE ROW LEVEL SECURITY;
