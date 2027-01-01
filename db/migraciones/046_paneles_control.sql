-- Paneles de monitoreo por etapa, análisis y control manual (solo Auditoría).
--
-- Migración aditiva. No toca XML, auditorías automáticas ni cierres:
--   * control_automatico_empresa: pausa/reanudación del proceso automático.
--   * parametros_panel: umbrales seguros de monitoreo (sin interruptores
--     fiscales; los criterios pendientes no se saltan desde aquí).
--   * flujo_ajustes_manuales: correcciones manuales con motivo, valor anterior
--     y nuevo, resultado automático conservado y deshacer por anulación.
--   * flujo_worker_latido: último latido del worker para avisar si no reporta.
--
-- Reversa (solo si se revierte la función; pierde los ajustes manuales):
-- DROP TABLE IF EXISTS flujo_ajustes_manuales;
-- DROP TABLE IF EXISTS parametros_panel;
-- DROP TABLE IF EXISTS control_automatico_empresa;
-- DROP TABLE IF EXISTS flujo_worker_latido;
-- DELETE FROM migraciones_aplicadas WHERE nombre = '046_paneles_control.sql';

CREATE TABLE IF NOT EXISTS control_automatico_empresa (
    tenant_id        uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    pausado          boolean NOT NULL DEFAULT false,
    motivo           text,
    actualizado_por  uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en   timestamptz NOT NULL DEFAULT now()
);
-- El worker reclama trabajos de todas las empresas con el dueño de la base;
-- la API entra como rol_app con app.tenant_id y queda aislada por la política.
ALTER TABLE control_automatico_empresa ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON control_automatico_empresa;
CREATE POLICY aislamiento_tenant ON control_automatico_empresa
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON control_automatico_empresa TO rol_app;

CREATE TABLE IF NOT EXISTS parametros_panel (
    tenant_id               uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    umbral_etapa_minutos    integer NOT NULL DEFAULT 30
                            CHECK (umbral_etapa_minutos BETWEEN 5 AND 1440),
    umbral_worker_segundos  integer NOT NULL DEFAULT 120
                            CHECK (umbral_worker_segundos BETWEEN 15 AND 3600),
    actualizado_por         uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    actualizado_en          timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE parametros_panel ENABLE ROW LEVEL SECURITY;
ALTER TABLE parametros_panel FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON parametros_panel;
CREATE POLICY aislamiento_tenant ON parametros_panel
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON parametros_panel TO rol_app;

CREATE TABLE IF NOT EXISTS flujo_ajustes_manuales (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    factura_id            uuid NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    factura_uuid          text NOT NULL,
    tipo                  text NOT NULL CHECK (tipo IN ('resultado', 'clasificacion')),
    campo                 text NOT NULL CHECK (campo IN ('estado', 'cuenta')),
    valor_anterior        text,
    valor_nuevo           text NOT NULL,
    resultado_automatico  jsonb NOT NULL DEFAULT '{}'::jsonb,
    motivo                text NOT NULL CHECK (char_length(btrim(motivo)) >= 5),
    estado                text NOT NULL DEFAULT 'vigente'
                          CHECK (estado IN ('vigente', 'anulado', 'reemplazado')),
    reemplaza_id          uuid REFERENCES flujo_ajustes_manuales(id) ON DELETE SET NULL,
    creado_por            uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en             timestamptz NOT NULL DEFAULT now(),
    anulado_por           uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    anulado_en            timestamptz,
    motivo_anulacion      text
);
CREATE INDEX IF NOT EXISTS flujo_ajustes_tenant_factura_idx
    ON flujo_ajustes_manuales (tenant_id, factura_id, creado_en DESC);
CREATE UNIQUE INDEX IF NOT EXISTS flujo_ajustes_un_vigente_por_tipo_idx
    ON flujo_ajustes_manuales (tenant_id, factura_id, tipo)
    WHERE estado = 'vigente';

ALTER TABLE flujo_ajustes_manuales ENABLE ROW LEVEL SECURITY;
ALTER TABLE flujo_ajustes_manuales FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS aislamiento_tenant ON flujo_ajustes_manuales;
CREATE POLICY aislamiento_tenant ON flujo_ajustes_manuales
    USING (tenant_id = tenant_actual()) WITH CHECK (tenant_id = tenant_actual());
GRANT SELECT, INSERT, UPDATE, DELETE ON flujo_ajustes_manuales TO rol_app;

-- Latido global por servicio (no lleva datos de empresa). Lo escribe el worker
-- con el dueño de la base y lo lee la API como rol_app para el panel.
CREATE TABLE IF NOT EXISTS flujo_worker_latido (
    servicio        text PRIMARY KEY,
    latido          timestamptz NOT NULL DEFAULT now(),
    actualizado_en  timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT, UPDATE ON flujo_worker_latido TO rol_app;
