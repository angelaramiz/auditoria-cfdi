-- B7: las tablas internas cuarentena_canal y migraciones_aplicadas no deben
-- ser accesibles directamente por rol_app; solo a través de las funciones
-- SECURITY DEFINER listar_cuarentena y registrar_cuarentena.
--
-- 004_rol_app.sql deja privilegios por omisión (SELECT/INSERT/UPDATE/DELETE y
-- secuencias para rol_app) que se aplican a las tablas nuevas de public. Si
-- cuarentena_canal o migraciones_aplicadas se recrean (o en instalaciones
-- nuevas creadas después de 004), rol_app recupera acceso directo. Esta
-- migración repite los REVOKE que se aplicaron a mano en producción el
-- 1-ene-2027 para que no regresen.
--
-- Idempotente: REVOKE ALL puede ejecutarse de nuevo sin error. No toca
-- 004_rol_app.sql ni sus privilegios por omisión para el resto de tablas, ni
-- los EXECUTE de las funciones. Sin reversa: los permisos directos no deben
-- volver; cualquier cambio sería con GRANT explícito y decisión del dueño.
-- Reversa de la bitácora:
-- DELETE FROM migraciones_aplicadas WHERE nombre = '059_revoca_privilegios_tablas_internas.sql';

REVOKE ALL ON TABLE public.cuarentena_canal FROM rol_app;
REVOKE ALL ON TABLE public.cuarentena_canal FROM PUBLIC;
REVOKE ALL ON TABLE public.migraciones_aplicadas FROM rol_app;
REVOKE ALL ON TABLE public.migraciones_aplicadas FROM PUBLIC;
