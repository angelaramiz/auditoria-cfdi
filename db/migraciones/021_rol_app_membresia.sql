-- En PostgreSQL 16 o superior, quien crea un rol recibe ADMIN sobre él, pero
-- ADMIN no permite hacer SET ROLE: hace falta ser miembro con SET.
-- Las bases gestionadas (Render, PostgreSQL 18) conectan con un usuario sin
-- superusuario, así que hay que otorgar la membresía al usuario que migra.
-- En un superusuario (Postgres local de Compose) la sentencia es inocua.
GRANT rol_app TO CURRENT_USER;
