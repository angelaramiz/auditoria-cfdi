-- Enlace del usuario local de una empresa con su cuenta base de identidad.
-- La cuenta (correo, contraseña, MFA, passkeys y dispositivos de confianza)
-- vive en la base de identidad compartida; aquí solo se guarda su UUID para
-- saber qué fila de `usuarios` le corresponde cuando entra a un servicio.

ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS cuenta_id uuid;
CREATE INDEX IF NOT EXISTS usuarios_cuenta_idx ON usuarios (cuenta_id);

-- Datos públicos mínimos de una empresa por su id (para que la API de cuenta
-- muestre el nombre y RFC de las empresas a las que pertenece una cuenta).
CREATE OR REPLACE FUNCTION tenant_publico(p_id uuid)
RETURNS TABLE (id uuid, nombre text, rfc text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT t.id, t.nombre, t.rfc FROM tenants t WHERE t.id = p_id
$$;
REVOKE ALL ON FUNCTION tenant_publico(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenant_publico(uuid) TO rol_app;
