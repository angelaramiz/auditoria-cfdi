import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { pedir } from "./api";
import { mensajeDe } from "./comun";

type ArchivoFiel = {
  nombre: string;
  tamano: number;
  contenido_base64: string;
};

type MetaFiel = {
  nombre: string;
  huella_sha256: string;
  tamano: number;
  rfc: string | null;
  titular: string | null;
  numero_certificado: string | null;
  vigente_desde: string | null;
  vigente_hasta: string | null;
  cargado_desde?: string;
  actualizado_en: string | null;
};

type SolicitudFiel = {
  id: string;
  estado: "pendiente" | "espera_aprobacion" | "aprobada" | "emitida" | "usada" | "rechazada" | string;
  huella: string | null;
  proposito: string | null;
  solicitante: { id: string | null; email: string | null; nombre: string | null };
  aprobador: { id: string | null; email: string | null; nombre: string | null } | null;
  creada_en: string | null;
  expira_en: string | null;
  aprobada_en: string | null;
  es_propia: boolean;
  puede_aprobar: boolean;
};

function bytesDesdeBase64(texto: string): Uint8Array {
  const binario = atob(texto);
  const salida = new Uint8Array(binario.length);
  for (let i = 0; i < binario.length; i += 1) salida[i] = binario.charCodeAt(i);
  return salida;
}

async function sha256Hex(datos: Uint8Array): Promise<string> {
  const copia = new Uint8Array(datos.length);
  copia.set(datos);
  const digest = await crypto.subtle.digest("SHA-256", copia.buffer);
  return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function huellaArchivos(cerBase64: string, keyBase64: string): Promise<string> {
  const cer = bytesDesdeBase64(cerBase64);
  const key = bytesDesdeBase64(keyBase64);
  const juntos = new Uint8Array(cer.length + 1 + key.length);
  juntos.set(cer, 0);
  juntos[cer.length] = 0;
  juntos.set(key, cer.length + 1);
  return sha256Hex(juntos);
}

function tamanoLegible(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

function huellaCorta(huella: string | null): string {
  if (!huella) return "sin huella";
  return `${huella.slice(0, 12)}…${huella.slice(-8)}`;
}

function estadoSolicitud(estado: string): string {
  const mapa: Record<string, string> = {
    pendiente: "Falta confirmar al solicitante",
    espera_aprobacion: "Esperando aprobación de otro administrador",
    aprobada: "Aprobada; lista para cargar la e.firma",
    emitida: "Token emitido; falta cargar la e.firma",
    usada: "Usada",
    rechazada: "Rechazada",
  };
  return mapa[estado] || estado;
}

export default function EfirmaVista({
  servidor,
  token,
  rol,
  usuarioEmail,
  recarga,
}: {
  servidor: string;
  token: string;
  rol: string;
  usuarioEmail: string;
  recarga: number;
}) {
  const puedeCargar = rol === "administrador" || rol === "fiscalista";
  const esAdmin = rol === "administrador";
  const tienePuente = Boolean(window.escritorio?.elegirArchivoEfirma);
  const [meta, setMeta] = useState<MetaFiel | null>(null);
  const [solicitudes, setSolicitudes] = useState<SolicitudFiel[]>([]);
  const [archivoCer, setArchivoCer] = useState<ArchivoFiel | null>(null);
  const [archivoKey, setArchivoKey] = useState<ArchivoFiel | null>(null);
  const [password, setPassword] = useState("");
  const [codigoSolicitante, setCodigoSolicitante] = useState("");
  const [codigosAprobador, setCodigosAprobador] = useState<Record<string, string>>({});
  const [huella, setHuella] = useState("");
  const [solicitudId, setSolicitudId] = useState("");
  const [cargando, setCargando] = useState(false);
  const [eligiendo, setEligiendo] = useState<"cer" | "key" | "">("");
  const [solicitando, setSolicitando] = useState(false);
  const [aprobandoId, setAprobandoId] = useState("");
  const [enviando, setEnviando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [error, setError] = useState("");
  const montado = useRef(true);

  function limpiarSecretos() {
    setArchivoCer(null);
    setArchivoKey(null);
    setPassword("");
    setCodigoSolicitante("");
    setCodigosAprobador({});
    setHuella("");
  }

  function informar(texto: string, esError = false) {
    if (esError) {
      setError(texto);
      setMensaje("");
    } else {
      setMensaje(texto);
      setError("");
    }
  }

  async function cargar(silencioso = false) {
    if (!puedeCargar) return;
    if (!silencioso) setCargando(true);
    try {
      const [fiel, lista] = await Promise.all([
        pedir<{ fiel: MetaFiel | null; puede_cargar: boolean }>(servidor, token, "/api/v1/boveda/fiel"),
        pedir<{ solicitudes: SolicitudFiel[] }>(servidor, token, "/api/v1/boveda/fiel/solicitudes"),
      ]);
      if (!montado.current) return;
      setMeta(fiel.fiel);
      setSolicitudes(lista.solicitudes);
    } catch (e) {
      if (!silencioso && montado.current) informar(mensajeDe(e), true);
    } finally {
      if (!silencioso && montado.current) setCargando(false);
    }
  }

  useEffect(() => {
    montado.current = true;
    if (puedeCargar) void cargar();
    return () => {
      montado.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [servidor, token, puedeCargar, recarga]);

  useEffect(() => {
    if (!puedeCargar) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void cargar(true);
    }, 4000);
    return () => {
      window.clearInterval(timer);
      // Al desmontar (cerrar sesión, cambiar de empresa o salir de la vista)
      // los secretos en memoria se descartan.
      setArchivoCer(null);
      setArchivoKey(null);
      setPassword("");
      setCodigoSolicitante("");
      setCodigosAprobador({});
      setHuella("");
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [servidor, token, puedeCargar]);

  useEffect(() => {
    if (!archivoCer || !archivoKey) {
      setHuella("");
      return;
    }
    let vigente = true;
    huellaArchivos(archivoCer.contenido_base64, archivoKey.contenido_base64)
      .then((valor) => {
        if (vigente) setHuella(valor);
      })
      .catch(() => {
        if (vigente) {
          setHuella("");
          informar("No se pudo calcular la huella de los archivos en este equipo.", true);
        }
      });
    return () => {
      vigente = false;
    };
  }, [archivoCer, archivoKey]);

  const solicitudPropia = useMemo(
    () => solicitudes.find((s) => s.id === solicitudId && s.es_propia) || null,
    [solicitudes, solicitudId],
  );
  const pendientesAprobar = useMemo(
    () => solicitudes.filter((s) => s.puede_aprobar && !s.es_propia),
    [solicitudes],
  );

  async function elegirArchivo(tipo: "cer" | "key") {
    setError("");
    setMensaje("");
    if (!window.escritorio?.elegirArchivoEfirma) {
      informar("La carga de e.firma desde archivos está disponible en la app de escritorio.", true);
      return;
    }
    setEligiendo(tipo);
    try {
      const resultado = await window.escritorio.elegirArchivoEfirma();
      if (!resultado.ok) {
        if (!resultado.cancelado) {
          limpiarSecretos();
          informar(resultado.error || "No se pudo leer el archivo seleccionado.", true);
        }
        return;
      }
      if (resultado.cancelado || !resultado.contenido_base64 || !resultado.nombre) return;
      if (resultado.tipo !== tipo) {
        limpiarSecretos();
        informar(tipo === "cer" ? "Selecciona el certificado .cer." : "Selecciona la llave privada .key.", true);
        return;
      }
      if (tipo === "cer") setArchivoCer({ nombre: resultado.nombre, tamano: resultado.tamano || 0, contenido_base64: resultado.contenido_base64 });
      else setArchivoKey({ nombre: resultado.nombre, tamano: resultado.tamano || 0, contenido_base64: resultado.contenido_base64 });
      setSolicitudId("");
      setCodigoSolicitante("");
    } catch (e) {
      limpiarSecretos();
      informar(mensajeDe(e), true);
    } finally {
      setEligiendo("");
    }
  }

  async function solicitar(evento: FormEvent) {
    evento.preventDefault();
    setError("");
    setMensaje("");
    if (!archivoCer || !archivoKey) {
      informar("Selecciona el certificado .cer y la llave privada .key.", true);
      return;
    }
    if (!password) {
      informar("Escribe la contraseña de la llave privada .key.", true);
      return;
    }
    if (!huella) {
      informar("Espera a que se calcule la huella de los archivos.", true);
      return;
    }
    setSolicitando(true);
    try {
      const autorizacion = await pedir<{ id: string; estado: string }>(servidor, token, "/api/v1/autorizaciones", {
        method: "POST",
        body: JSON.stringify({
          accion: "fiel:reemplazar",
          recurso: "boveda:fiel",
          huella,
          proposito: "Carga o reemplazo de e.firma desde el escritorio",
        }),
      });
      setSolicitudId(autorizacion.id);
      if (!codigoSolicitante) {
        setSolicitando(false);
        informar("Solicitud creada. Escribe tu código MFA para confirmarla.");
        await cargar(true);
        return;
      }
      await pedir(servidor, token, `/api/v1/autorizaciones/${autorizacion.id}/confirmar`, {
        method: "POST",
        body: JSON.stringify({ codigo: codigoSolicitante.trim() }),
      });
      setCodigoSolicitante("");
      informar("Solicitud confirmada. Otro administrador debe aprobarla desde su sesión.");
      await cargar(true);
    } catch (e) {
      limpiarSecretos();
      setSolicitudId("");
      informar(mensajeDe(e), true);
    } finally {
      setSolicitando(false);
    }
  }

  async function confirmarSolicitud() {
    if (!solicitudPropia || solicitudPropia.estado !== "pendiente") return;
    setError("");
    setMensaje("");
    if (!codigoSolicitante.trim()) {
      informar("Escribe tu código MFA para confirmar la solicitud.", true);
      return;
    }
    setSolicitando(true);
    try {
      await pedir(servidor, token, `/api/v1/autorizaciones/${solicitudPropia.id}/confirmar`, {
        method: "POST",
        body: JSON.stringify({ codigo: codigoSolicitante.trim() }),
      });
      setCodigoSolicitante("");
      informar("Solicitud confirmada. Otro administrador debe aprobarla desde su sesión.");
      await cargar(true);
    } catch (e) {
      limpiarSecretos();
      informar(mensajeDe(e), true);
    } finally {
      setSolicitando(false);
    }
  }

  async function aprobar(solicitud: SolicitudFiel) {
    setError("");
    setMensaje("");
    const codigo = (codigosAprobador[solicitud.id] || "").trim();
    if (!codigo) {
      informar("Escribe tu código MFA para aprobar la solicitud.", true);
      return;
    }
    setAprobandoId(solicitud.id);
    try {
      await pedir(servidor, token, `/api/v1/autorizaciones/${solicitud.id}/aprobar`, {
        method: "POST",
        body: JSON.stringify({ codigo }),
      });
      setCodigosAprobador((actual) => {
        const copia = { ...actual };
        delete copia[solicitud.id];
        return copia;
      });
      informar("Solicitud aprobada. La persona solicitante ya puede cargar la e.firma.");
      await cargar(true);
    } catch (e) {
      limpiarSecretos();
      informar(mensajeDe(e), true);
    } finally {
      setAprobandoId("");
    }
  }

  async function cargarEfirma() {
    setError("");
    setMensaje("");
    if (!solicitudPropia || solicitudPropia.estado !== "aprobada") {
      informar("La solicitud aún no está aprobada por otro administrador.", true);
      return;
    }
    if (!archivoCer || !archivoKey || !password) {
      informar("Vuelve a seleccionar .cer y .key y escribe la contraseña; por seguridad no se conservan tras un cambio o error.", true);
      return;
    }
    setEnviando(true);
    try {
      const emitida = await pedir<{ token: string }>(servidor, token, `/api/v1/autorizaciones/${solicitudPropia.id}/token`, {
        method: "POST",
      });
      const respuesta = await pedir<{ fiel: MetaFiel }>(servidor, token, "/api/v1/boveda/fiel", {
        method: "PUT",
        headers: { "X-Autorizacion": emitida.token },
        body: JSON.stringify({
          cer_base64: archivoCer.contenido_base64,
          key_base64: archivoKey.contenido_base64,
          password,
        }),
      });
      limpiarSecretos();
      setSolicitudId("");
      setMeta(respuesta.fiel);
      informar("e.firma cifrada y guardada en la bóveda. El formulario se limpió.");
      await cargar(true);
    } catch (e) {
      limpiarSecretos();
      setSolicitudId("");
      informar(mensajeDe(e), true);
    } finally {
      setEnviando(false);
    }
  }

  function cancelar() {
    limpiarSecretos();
    setSolicitudId("");
    setError("");
    setMensaje("Formulario limpio. Si ya habías enviado una solicitud, vence sola en pocos minutos.");
  }

  if (!puedeCargar) {
    return (
      <section className="panel">
        <h2>Bóveda de e.firma</h2>
        <p>La carga y el reemplazo de la e.firma requieren rol administrador o fiscalista. La consulta de metadatos está disponible para auditoría.</p>
        {error && <p className="aviso aviso-error">{error}</p>}
      </section>
    );
  }

  return (
    <div>
      <section className="panel">
        <div className="cabecera-panel">
          <div>
            <h2>e.firma de la empresa</h2>
            <p className="subtitulo">
              La e.firma se valida en el servidor antes de guardarla cifrada. La llave privada y la contraseña solo viven en memoria mientras completas el trámite.
            </p>
          </div>
          <button type="button" className="boton boton-secundario" onClick={() => void cargar()} disabled={cargando}>
            {cargando ? "Actualizando…" : "Actualizar"}
          </button>
        </div>
        {meta ? (
          <dl className="datos-fiel">
            <div><dt>RFC</dt><dd>{meta.rfc || "—"}</dd></div>
            <div><dt>Titular</dt><dd>{meta.titular || "—"}</dd></div>
            <div><dt>Vigente hasta</dt><dd>{meta.vigente_hasta ? meta.vigente_hasta.slice(0, 10) : "—"}</dd></div>
            <div><dt>Huella SHA-256</dt><dd className="mono">{meta.huella_sha256}</dd></div>
            <div><dt>Última carga</dt><dd>{meta.actualizado_en ? meta.actualizado_en.replace("T", " ").slice(0, 19) : "—"}</dd></div>
          </dl>
        ) : (
          <p className="aviso aviso-info">Esta empresa todavía no tiene e.firma guardada en la bóveda.</p>
        )}
        {mensaje && <p className="aviso aviso-info" role="status">{mensaje}</p>}
        {error && <p className="aviso aviso-error" role="alert">{error}</p>}
      </section>

      <section className="panel separado">
        <h2>Solicitar cambio de e.firma</h2>
        <p className="subtitulo">
          Una persona con rol administrador o fiscalista solicita y confirma con su MFA; otro administrador distinto aprueba con su propio MFA. La autorización vence en 5 minutos y solo sirve para estos archivos.
        </p>
        {!tienePuente && (
          <p className="aviso aviso-warn">Abre esta pantalla en la app de escritorio para seleccionar los archivos .cer y .key sin usar el navegador.</p>
        )}
        <form className="tarjeta-form" onSubmit={solicitar}>
          <div className="fila-dos">
            <div>
              <label>Certificado .cer</label>
              <button type="button" className="boton boton-secundario" onClick={() => void elegirArchivo("cer")} disabled={!tienePuente || Boolean(eligiendo) || solicitando || enviando}>
                {eligiendo === "cer" ? "Abriendo…" : archivoCer ? "Cambiar .cer" : "Elegir .cer"}
              </button>
              {archivoCer && <p className="nota">{archivoCer.nombre} · {tamanoLegible(archivoCer.tamano)}</p>}
            </div>
            <div>
              <label>Llave privada .key</label>
              <button type="button" className="boton boton-secundario" onClick={() => void elegirArchivo("key")} disabled={!tienePuente || Boolean(eligiendo) || solicitando || enviando}>
                {eligiendo === "key" ? "Abriendo…" : archivoKey ? "Cambiar .key" : "Elegir .key"}
              </button>
              {archivoKey && <p className="nota">{archivoKey.nombre} · {tamanoLegible(archivoKey.tamano)}</p>}
            </div>
          </div>
          <div>
            <label htmlFor="fiel-password">Contraseña de la llave .key</label>
            <input
              id="fiel-password"
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={password}
              onChange={(evento) => setPassword(evento.target.value)}
              onCopy={(evento) => evento.preventDefault()}
              onCut={(evento) => evento.preventDefault()}
              disabled={solicitando || enviando}
            />
          </div>
          {huella && (
            <p className="nota">Huella de los archivos: <span className="mono">{huellaCorta(huella)}</span></p>
          )}
          {!solicitudPropia ? (
            <button type="submit" className="boton boton-primario" disabled={!archivoCer || !archivoKey || !password || !huella || solicitando || enviando}>
              {solicitando ? "Creando solicitud…" : "Solicitar autorización"}
            </button>
          ) : solicitudPropia.estado === "pendiente" ? (
            <div>
              <label htmlFor="fiel-codigo-solicitante">Tu código MFA para confirmar la solicitud</label>
              <input
                id="fiel-codigo-solicitante"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={codigoSolicitante}
                onChange={(evento) => setCodigoSolicitante(evento.target.value.replace(/\D/g, "").slice(0, 6))}
              />
              <button type="button" className="boton boton-primario" onClick={() => void confirmarSolicitud()} disabled={solicitando || codigoSolicitante.length !== 6}>
                {solicitando ? "Confirmando…" : "Confirmar mi solicitud"}
              </button>
            </div>
          ) : (
            <div>
              <p className="aviso aviso-info">
                Estado de tu solicitud: <strong>{estadoSolicitud(solicitudPropia.estado)}</strong>.
                {solicitudPropia.estado === "aprobada" && " Ya puedes cargar la e.firma."}
              </p>
              {solicitudPropia.estado === "aprobada" && (
                <button type="button" className="boton boton-primario" onClick={() => void cargarEfirma()} disabled={enviando || !archivoCer || !archivoKey || !password}>
                  {enviando ? "Validando y guardando…" : "Cargar e.firma"}
                </button>
              )}
            </div>
          )}
          <div>
            <button type="button" className="boton boton-fantasma" onClick={cancelar} disabled={solicitando || enviando}>
              Cancelar y limpiar
            </button>
          </div>
        </form>
      </section>

      {esAdmin && (
        <section className="panel separado">
          <div className="cabecera-panel">
            <div>
              <h2>Aprobaciones de e.firma pendientes</h2>
              <p className="subtitulo">Solo otro administrador distinto de quien solicitó puede aprobar, con su propio código MFA.</p>
            </div>
            <button type="button" className="boton boton-secundario" onClick={() => void cargar()} disabled={cargando}>
              Actualizar
            </button>
          </div>
          {pendientesAprobar.length === 0 ? (
            <p className="aviso aviso-info">No hay solicitudes de otra persona esperando tu aprobación.</p>
          ) : (
            <ul className="lista-tarjetas">
              {pendientesAprobar.map((solicitud) => (
                <li key={solicitud.id} className="tarjeta-form">
                  <p>
                    <strong>{solicitud.solicitante.nombre || solicitud.solicitante.email}</strong> ({solicitud.solicitante.email}) solicita cambiar la e.firma.
                  </p>
                  <p className="nota">
                    Huella de los archivos: <span className="mono">{huellaCorta(solicitud.huella)}</span> · vence {solicitud.expira_en ? solicitud.expira_en.replace("T", " ").slice(0, 19) : "pronto"}
                  </p>
                  <div>
                    <label htmlFor={`aprobar-${solicitud.id}`}>Tu código MFA para aprobar</label>
                    <input
                      id={`aprobar-${solicitud.id}`}
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      maxLength={6}
                      value={codigosAprobador[solicitud.id] || ""}
                      onChange={(evento) => {
                        const valor = evento.target.value.replace(/\D/g, "").slice(0, 6);
                        setCodigosAprobador((actual) => ({ ...actual, [solicitud.id]: valor }));
                      }}
                    />
                    <button
                      type="button"
                      className="boton boton-primario"
                      onClick={() => void aprobar(solicitud)}
                      disabled={aprobandoId === solicitud.id || (codigosAprobador[solicitud.id] || "").length !== 6}
                    >
                      {aprobandoId === solicitud.id ? "Aprobando…" : "Aprobar con mi MFA"}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section className="panel separado">
        <h2>Solicitudes recientes</h2>
        {solicitudes.length === 0 ? (
          <p className="aviso aviso-info">Sin solicitudes de e.firma en las últimas 24 horas.</p>
        ) : (
          <ul className="lista-tarjetas">
            {solicitudes.map((solicitud) => (
              <li key={solicitud.id} className="tarjeta-form">
                <p>
                  <strong>{solicitud.solicitante.nombre || solicitud.solicitante.email}</strong> · {estadoSolicitud(solicitud.estado)}
                  {solicitud.es_propia ? " · tu solicitud" : ""}
                </p>
                <p className="nota">
                  Huella <span className="mono">{huellaCorta(solicitud.huella)}</span>
                  {solicitud.aprobador?.email ? ` · aprobó ${solicitud.aprobador.email}` : ""}
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
