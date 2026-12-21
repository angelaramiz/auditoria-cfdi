-- Restaura FORCE ROW LEVEL SECURITY en secretos_boveda y bitacora.
--
-- La migración 026 lo quitó en seis tablas para que el worker pudiera recorrer
-- todas las empresas con la conexión de su dueño. El worker solo necesita eso
-- en trabajos, canales_config, sat_solicitudes y sat_programacion. La bóveda ya
-- se lee con rol_app y app.tenant_id fijado (sat.encolar_programadas) y la
-- bitácora se escribe con rol_app y tenant (worker, correo y flujo), así que el
-- dueño de estas dos tablas vuelve a quedar sujeto a RLS.
ALTER TABLE secretos_boveda FORCE ROW LEVEL SECURITY;
ALTER TABLE bitacora FORCE ROW LEVEL SECURITY;
