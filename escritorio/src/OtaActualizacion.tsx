import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { fechaHora, OTA_INICIAL, type OtaEstado } from "./api";
import "./ota.css";

type Props = {
  servidor: string;
  variante?: "lateral" | "login" | "login-recordado";
};

const BLOQUEADO = new Set(["descargando", "verificando", "lista", "instalando"]);

function megabytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function IconoOta({ estado }: { estado: string }) {
  if (estado === "actualizado") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M20 6L9 17l-5-5" />
      </svg>
    );
  }
  if (estado === "error") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 9v4" />
        <path d="M12 17h.01" />
        <path d="M10.3 3.9L2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
      </svg>
    );
  }
  if (["descargando", "verificando", "instalando", "disponible", "inactivo", "lista"].includes(estado)) {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 3v12" />
        <path d="M7 10l5 5 5-5" />
        <path d="M4 19h16" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 11a8 8 0 1 0-2.34 5.66" />
      <path d="M20 4v7h-7" />
    </svg>
  );
}

function resumenBoton(estado: OtaEstado, revisando: boolean): { titulo: string; detalle: string; tono: string } {
  if (revisando || estado.estado === "inactivo") {
    return { titulo: "Actualización OTA", detalle: "Buscando actualización…", tono: "revisando" };
  }
  if (estado.estado === "disponible") {
    return {
      titulo: "Actualización OTA",
      detalle: `Nueva versión ${estado.version_disponible} disponible`,
      tono: "nueva",
    };
  }
  if (estado.estado === "descargando") {
    return { titulo: "Actualización OTA", detalle: `Descargando… ${estado.progreso}%`, tono: "descargando" };
  }
  if (estado.estado === "verificando") {
    return { titulo: "Actualización OTA", detalle: "Verificando integridad…", tono: "descargando" };
  }
  if (estado.estado === "lista" || estado.estado === "instalando") {
    return { titulo: "Actualización OTA", detalle: "Aplicando actualización…", tono: "descargando" };
  }
  if (estado.estado === "error") {
    return { titulo: "Actualización OTA", detalle: "No se pudo revisar", tono: "error" };
  }
  return {
    titulo: "Actualización OTA",
    detalle: `Al día · v${estado.version_actual || "—"}`,
    tono: "al-dia",
  };
}

export default function OtaActualizacion({ servidor, variante = "lateral" }: Props) {
  const [estado, setEstado] = useState<OtaEstado>(OTA_INICIAL);
  const [modal, setModal] = useState(false);
  const [buscandoManual, setBuscandoManual] = useState(false);
  const [instalandoClick, setInstalandoClick] = useState(false);
  const [servidorEstable, setServidorEstable] = useState(servidor);
  const disponible = typeof window !== "undefined" && Boolean(window.escritorio?.otaBuscar);

  useEffect(() => {
    const timer = window.setTimeout(() => setServidorEstable(servidor), 650);
    return () => window.clearTimeout(timer);
  }, [servidor]);

  useEffect(() => {
    if (!disponible) return;
    let activo = true;
    const puente = window.escritorio;
    puente?.otaEstado?.()
      .then((actual) => {
        if (activo && actual) setEstado(actual);
      })
      .catch(() => {
        /* el botón seguirá funcionando con el reintento manual */
      });
    const desuscribir = puente?.otaSuscribir?.((actual) => {
      if (activo && actual) setEstado(actual);
    });
    return () => {
      activo = false;
      if (typeof desuscribir === "function") desuscribir();
    };
  }, [disponible]);

  useEffect(() => {
    if (!disponible) return;
    let activo = true;
    const revisar = () => {
      if (!activo) return;
      window.escritorio?.otaBuscar?.(servidorEstable, false)
        .then((actual) => {
          if (activo && actual) setEstado(actual);
        })
        .catch(() => {
          /* el estado de error también llega por el evento ota:estado */
        });
    };
    const arranque = window.setTimeout(revisar, 250);
    const intervalo = window.setInterval(revisar, 60_000);
    const alEnfocar = () => revisar();
    const alCambiarVisibilidad = () => {
      if (document.visibilityState === "visible") revisar();
    };
    window.addEventListener("focus", alEnfocar);
    document.addEventListener("visibilitychange", alCambiarVisibilidad);
    return () => {
      activo = false;
      window.clearTimeout(arranque);
      window.clearInterval(intervalo);
      window.removeEventListener("focus", alEnfocar);
      document.removeEventListener("visibilitychange", alCambiarVisibilidad);
    };
  }, [disponible, servidorEstable]);

  const buscarAhora = useCallback(async () => {
    if (!window.escritorio?.otaBuscar) return;
    setBuscandoManual(true);
    try {
      const actual = (await window.escritorio.otaEstado?.()) || estado;
      if (actual && !BLOQUEADO.has(actual.estado)) {
        const siguiente = await window.escritorio.otaBuscar(servidor, true);
        if (siguiente) setEstado(siguiente);
      }
    } catch {
      setEstado((previo) => ({
        ...previo,
        estado: "error",
        revisando: false,
        error: "No se pudo consultar la actualización. Inténtalo de nuevo.",
      }));
    } finally {
      setBuscandoManual(false);
    }
  }, [estado, servidor]);

  const abrir = useCallback(async () => {
    if (!disponible) return;
    setModal(true);
    if (buscandoManual) return;
    let actual: OtaEstado | undefined;
    try {
      actual = await window.escritorio?.otaEstado?.();
    } catch {
      actual = undefined;
    }
    if (actual) setEstado(actual);
    if (actual && BLOQUEADO.has(actual.estado)) return;
    await buscarAhora();
  }, [buscarAhora, buscandoManual, disponible]);

  const instalar = useCallback(async () => {
    if (!window.escritorio?.otaDescargarInstalar) return;
    setInstalandoClick(true);
    try {
      const siguiente = await window.escritorio.otaDescargarInstalar();
      if (siguiente) setEstado(siguiente);
    } catch {
      setEstado((previo) => ({
        ...previo,
        estado: "error",
        revisando: false,
        error: "No se pudo iniciar la instalación de la actualización. Inténtalo de nuevo.",
      }));
    } finally {
      setInstalandoClick(false);
    }
  }, []);

  const ocupado = estado.revisando || buscandoManual;
  const bloqueado = BLOQUEADO.has(estado.estado) || instalandoClick;
  const cerrar = useCallback(() => {
    if (!bloqueado) setModal(false);
  }, [bloqueado]);

  useEffect(() => {
    if (!modal) return;
    const alTeclear = (evento: KeyboardEvent) => {
      if (evento.key === "Escape") cerrar();
    };
    window.addEventListener("keydown", alTeclear);
    return () => window.removeEventListener("keydown", alTeclear);
  }, [modal, cerrar]);

  if (!disponible) return null;

  const resumen = resumenBoton(estado, ocupado);
  const versionVisible = estado.version_actual || "—";
  const progreso = Math.max(0, Math.min(100, estado.progreso || 0));

  return (
    <>
      <button
        type="button"
        className={`ota-boton ota-boton-${variante} ota-tono-${resumen.tono}`}
        onClick={abrir}
        aria-label={`${resumen.titulo}: ${resumen.detalle}. Versión ${versionVisible}`}
        title={`${resumen.titulo} · ${resumen.detalle}`}
        data-ota-estado={estado.estado}
      >
        <span className="ota-boton-icono">
          <IconoOta estado={estado.estado} />
          {resumen.tono === "nueva" && <span className="ota-punto" aria-hidden="true" />}
        </span>
        <span className="ota-boton-texto">
          <strong>{resumen.titulo}</strong>
          <span>{resumen.detalle}</span>
        </span>
        {variante !== "lateral" && <em>v{versionVisible}</em>}
      </button>

      {modal &&
        createPortal(
          <div className="ota-modal-fondo" role="presentation" onClick={cerrar}>
            <section
              className="ota-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="ota-modal-titulo"
              onClick={(evento) => evento.stopPropagation()}
            >
            <header className="ota-modal-cab">
              <div className="ota-modal-marca">
                <span className="ota-modal-icono">
                  <IconoOta estado={estado.estado} />
                </span>
                <div>
                  <h2 id="ota-modal-titulo">Actualización OTA</h2>
                  <p>
                    {estado.estado === "disponible" || BLOQUEADO.has(estado.estado)
                      ? `Versión ${versionVisible} instalada · nueva ${estado.version_disponible || ""}`.trim()
                      : `Versión instalada ${versionVisible}`}
                  </p>
                </div>
              </div>
              <button
                type="button"
                className="ota-modal-cerrar"
                onClick={cerrar}
                disabled={bloqueado}
                aria-label="Cerrar actualización"
              >
                ×
              </button>
            </header>

            {ocupado && !BLOQUEADO.has(estado.estado) && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-spinner" aria-hidden="true" />
                <h3>Buscando actualización…</h3>
                <p>Consultando el canal de actualizaciones del servidor.</p>
              </div>
            )}

            {!ocupado && estado.estado === "actualizado" && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-sello ota-sello-ok" aria-hidden="true">✓</span>
                <h3>Estás al día</h3>
                <p>
                  Tienes la versión más reciente: <strong>v{versionVisible}</strong>.
                </p>
                {estado.ultima_consulta && <small>Última revisión: {fechaHora(estado.ultima_consulta)}</small>}
                <div className="ota-acciones">
                  <button type="button" className="boton boton-secundario" onClick={buscarAhora} disabled={ocupado}>
                    Buscar de nuevo
                  </button>
                  <button type="button" className="boton boton-primario" onClick={cerrar}>
                    Cerrar
                  </button>
                </div>
              </div>
            )}

            {!ocupado && estado.estado === "disponible" && (
              <div className="ota-cuerpo" aria-live="polite">
                <div className="ota-nueva">
                  <div>
                    <span className="ota-etiqueta">Nueva versión</span>
                    <h3>v{estado.version_disponible} lista para instalar</h3>
                    <p>Tu escritorio tiene la v{versionVisible}.</p>
                  </div>
                  <span className="ota-peso">
                    {estado.es_portable ? "Portable" : "Instalador"} · {megabytes(estado.tamano)}
                  </span>
                </div>
                {estado.notas && (
                  <div className="ota-notas">
                    <strong>Qué incluye</strong>
                    <p>{estado.notas}</p>
                  </div>
                )}
                <p className="ota-aviso">
                  La app descargará el archivo, comprobará su integridad y se cerrará un momento para instalarlo. Volverá a abrirse ya actualizada; tus datos no se pierden, aunque tendrás que iniciar sesión de nuevo.
                </p>
                <div className="ota-acciones">
                  <button type="button" className="boton boton-secundario" onClick={cerrar} disabled={instalandoClick}>
                    Más tarde
                  </button>
                  <button type="button" className="boton boton-primario" onClick={instalar} disabled={instalandoClick}>
                    {instalandoClick ? "Preparando descarga…" : "Instalar y reiniciar"}
                  </button>
                </div>
              </div>
            )}

            {!ocupado && estado.estado === "descargando" && (
              <div className="ota-cuerpo" aria-live="polite">
                <h3>Descargando la versión {estado.version_disponible}…</h3>
                <p>No cierres la aplicación mientras se descarga la actualización.</p>
                <div className="ota-progreso" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progreso}>
                  <span style={{ width: `${progreso}%` }} />
                </div>
                <div className="ota-progreso-datos">
                  <strong>{progreso}%</strong>
                  <span>
                    {megabytes(estado.bytes_descargados)} de {megabytes(estado.total_bytes || estado.tamano)}
                  </span>
                </div>
              </div>
            )}

            {!ocupado && estado.estado === "verificando" && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-spinner" aria-hidden="true" />
                <h3>Verificando integridad…</h3>
                <p>Comprobando el tamaño y la huella SHA-256 del archivo descargado.</p>
              </div>
            )}

            {!ocupado && estado.estado === "lista" && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-sello ota-sello-ok" aria-hidden="true">✓</span>
                <h3>Actualización lista</h3>
                <p>
                  {estado.simulada
                    ? `La versión ${estado.version_disponible} se descargó y verificó correctamente. En una instalación real, la app se cerraría para aplicarla.`
                    : `La versión ${estado.version_disponible} se descargó y verificó. La aplicación se cerrará para instalarla y volverá a abrirse actualizada.`}
                </p>
                <div className="ota-progreso ota-progreso-completo" aria-hidden="true">
                  <span style={{ width: "100%" }} />
                </div>
              </div>
            )}

            {!ocupado && estado.estado === "instalando" && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-spinner" aria-hidden="true" />
                <h3>Aplicando la actualización…</h3>
                <p>La aplicación se está cerrando y volverá a abrirse con la versión {estado.version_disponible} en unos segundos.</p>
              </div>
            )}

            {!ocupado && estado.estado === "error" && (
              <div className="ota-cuerpo ota-cuerpo-centrado" aria-live="polite">
                <span className="ota-sello ota-sello-error" aria-hidden="true">!</span>
                <h3>No se pudo actualizar</h3>
                <p>{estado.error || "Ocurrió un problema al consultar o descargar la actualización."}</p>
                <div className="ota-acciones">
                  <button type="button" className="boton boton-secundario" onClick={cerrar}>
                    Cerrar
                  </button>
                  <button type="button" className="boton boton-primario" onClick={buscarAhora} disabled={ocupado}>
                    Reintentar
                  </button>
                </div>
              </div>
            )}
            </section>
          </div>,
          document.body,
        )}
    </>
  );
}
