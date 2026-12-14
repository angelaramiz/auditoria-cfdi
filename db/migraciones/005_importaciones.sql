-- Rastro de cada lote importado.
--
-- Sin esto, cuando el fiscalista pregunta "¿por qué no está esta factura?",
-- no hay forma de saber si nunca llegó, si se rechazó o si se descartó por
-- duplicada. La respuesta tiene que estar en la base, no en un log que rota.

CREATE TABLE importaciones (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    origen      text NOT NULL,
    archivos    integer NOT NULL DEFAULT 0,
    aceptados   integer NOT NULL DEFAULT 0,
    observados  integer NOT NULL DEFAULT 0,
    bloqueados  integer NOT NULL DEFAULT 0,
    rechazados  integer NOT NULL DEFAULT 0,
    creado_en   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE importacion_archivos (
    id            bigserial PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    importacion_id uuid NOT NULL REFERENCES importaciones(id) ON DELETE CASCADE,
    nombre        text NOT NULL,
    sha256        char(64) NOT NULL,
    estado        text NOT NULL,
    uuid_cfdi     text,
    codigos       text[] NOT NULL DEFAULT '{}',
    motivo        text,
    creado_en     timestamptz NOT NULL DEFAULT now()
);

-- El mismo XML puede llegar dos veces en lotes distintos: se permite, pero se
-- puede contar cuántas veces entró una factura y con qué huella.
CREATE INDEX idx_importacion_archivos_lote ON importacion_archivos (importacion_id);
CREATE INDEX idx_importacion_archivos_uuid ON importacion_archivos (tenant_id, uuid_cfdi);
CREATE INDEX idx_importaciones_tenant     ON importaciones (tenant_id, creado_en DESC);
