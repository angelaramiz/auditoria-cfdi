-- Las funciones SECURITY DEFINER tenant_publico y tenant_por_rfc se ejecutan
-- como dueño de la tabla (el usuario que migra). Con FORCE ROW LEVEL SECURITY,
-- en PostgreSQL gestionado sin superusuario ese dueño también queda sujeto a
-- RLS: sin app.tenant_id fijado, devuelven vacío y las empresas recién creadas
-- aparecen como "(empresa eliminada)" y el login viejo por RFC no las encuentra.
-- Sin FORCE, el dueño puede usar las funciones; las conexiones de la app siguen
-- entrando como rol_app (no dueño), así que el aislamiento por empresa se
-- mantiene para todo el tráfico de la aplicación.
ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY;
