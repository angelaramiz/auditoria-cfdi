import { FormEvent, useEffect, useRef, useState } from "react";
import { pedir } from "./api";
import { mensajeDe } from "./comun";
import "./flujo.css";

type Seguridad = "ssl" | "starttls" | "ninguna";
type Autenticacion = "password" | "oauth2";
type ProveedorOauth = "gmail" | "microsoft365";

type ConfigPublica = {
  host?: string;
  puerto?: number;
  seguridad?: Seguridad;
  usuario?: string;
  autenticacion?: Autenticacion;
  carpeta?: string;
  remitentes_permitidos?: string[];
  mapeo?: string | null;
  intervalo_segundos?: number;
  max_mensajes?: number;
  oauth2_proveedor?: string;
  password_configurada?: boolean;
  oauth_configurado?: boolean;
};

type Buzon = {
  id: string;
  tipo: string;
  nombre: string;
  activo: boolean;
  ultimo_sondeo_en: string | null;
  ultimo_error: string | null;
  ultimos_mensajes: number;
  creado_en: string;
  actualizado_en: string;
  config: ConfigPublica | null;
};

type FormBuzon = {
  nombre: string;
  host: string;
  puerto: string;
  seguridad: Seguridad;
  usuario: string;
  password: string;
  autenticacion: Autenticacion;
  oauthProveedor: ProveedorOauth;
  oauthClientId: string;
  oauthClientSecret: string;
  oauthRefreshToken: string;
  oauthAccessToken: string;
  carpeta: string;
  remitentes: string;
  maxMensajes: string;
  intervalo: string;
  mapeo: string;
};

type MensajeCorreo = {
  id: string;
  uid: string;
  message_id: string | null;
  remitente: string | null;
  asunto: string | null;
  fecha_correo: string | null;
  tamano: number | null;
  estado: "procesado" | "cuarentena";
  motivo: string | null;
  detalle: string | null;
  adjuntos: string[];
  encolados: number;
  duplicados: number;
  rechazados: number;
  facturas: Array<{ nombre: string; duplicado: boolean; trabajo_id?: string | null; uuid?: string | null; via?: string | null }>;
  rechazos: Array<{ nombre: string; motivo: string; detalle?: string | null }>;
  revisado_en: string;
};

const MOTIVOS_CORREO: Record<string, string> = {
  mensaje_grande: "pesa más que el límite permitido",
  remitente_no_autenticado: "el remitente no pasó la autenticación (SPF/DKIM/DMARC)",
  remitente_desconocido: "el remitente no está en la lista de permitidos del buzón",
  demasiados_adjuntos: "trae más archivos que el máximo por correo",
  correo_sin_adjuntos: "no trae XML adjunto ni datos de factura en el cuerpo",
  adjunto_peligroso: "adjunto peligroso (macro o ejecutable)",
  adjunto_no_soportado: "extensión de adjunto no soportada",
  adjunto_grande: "adjunto más grande que el límite",
  adjunto_invalido: "adjunto que no se pudo leer como factura",
};

function motivoLegible(codigo: string | null): string {
  if (!codigo) return "sin motivo";
  return MOTIVOS_CORREO[codigo] || codigo;
}

function plural(n: number, singular: string, plural_: string): string {
  return `${n} ${n === 1 ? singular : plural_}`;
}

function resumenMensaje(m: MensajeCorreo): string {
  if (m.estado === "cuarentena") return `Motivo: ${motivoLegible(m.motivo)}`;
  const partes: string[] = [];
  if (m.encolados) partes.push(plural(m.encolados, "factura encolada", "facturas encoladas"));
  if (m.duplicados) partes.push(plural(m.duplicados, "duplicada", "duplicadas"));
  if (m.rechazados) partes.push(plural(m.rechazados, "archivo rechazado", "archivos rechazados"));
  return partes.length ? partes.join(" · ") : "Revisado sin archivos nuevos";
}

function MensajeCorreoItem({ mensaje: m }: { mensaje: MensajeCorreo }) {
  const conRechazos = m.estado === "procesado" && m.rechazados > 0;
  const etiqueta = m.estado === "cuarentena" ? "En cuarentena" : conRechazos && m.encolados + m.duplicados === 0 ? "Con rechazos" : conRechazos ? "Procesado con rechazos" : "Procesado";
  const tono = m.estado === "cuarentena" ? "chip chip-bad" : conRechazos && m.encolados + m.duplicados === 0 ? "chip chip-warn" : "chip chip-ok";
  return (
    <li>
      <details className="correo-mensaje">
        <summary className="correo-mensaje-resumen">
          <span className="correo-mensaje-principal">
            <span className="correo-mensaje-remitente">{m.remitente || "Remitente desconocido"}</span>
            <span className={tono}>{etiqueta}</span>
          </span>
          <span className="correo-mensaje-asunto">{m.asunto || "(sin asunto)"}</span>
          <span className="correo-mensaje-meta">
            {m.fecha_correo ? fechaHoraCorta(m.fecha_correo) : fechaHoraCorta(m.revisado_en)} · {resumenMensaje(m)}
          </span>
        </summary>
        <div className="correo-mensaje-detalle">
          {m.estado === "cuarentena" ? (
            <p className="sin-margen">
              <strong>Motivo:</strong> {m.detalle || motivoLegible(m.motivo)}
            </p>
          ) : (
            <>
              {m.facturas.length > 0 && (
                <div>
                  <strong>Facturas del correo</strong>
                  <ul>
                    {m.facturas.map((f, i) => (
                      <li key={`${f.trabajo_id || f.nombre}-${i}`}>
                        {f.nombre}: {f.duplicado ? "ya estaba en la bandeja (duplicada)" : "encolada para auditoría"}
                        {f.uuid ? ` · UUID ${f.uuid}` : ""}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {m.rechazos.length > 0 && (
                <div>
                  <strong>Archivos rechazados</strong>
                  <ul>
                    {m.rechazos.map((r, i) => (
                      <li key={`${r.nombre}-${i}`}>
                        {r.nombre}: {motivoLegible(r.motivo)}
                        {r.detalle ? ` (${r.detalle})` : ""}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {m.facturas.length === 0 && m.rechazos.length === 0 && (
                <p className="sin-margen">El correo se revisó pero no produjo archivos nuevos.</p>
              )}
            </>
          )}
          {m.estado === "cuarentena" && m.adjuntos.length > 0 && (
            <p className="sin-margen">
              <strong>Adjuntos:</strong> {m.adjuntos.join(", ")}
            </p>
          )}
          <p className="sin-margen">
            <strong>Revisado:</strong> {fechaHoraCorta(m.revisado_en)}
            {m.tamano ? ` · ${Math.max(1, Math.round(m.tamano / 1024))} KB` : ""}
          </p>
        </div>
      </details>
    </li>
  );
}

type Props = { servidor: string; token: string; rol: string; recarga: number };

function formVacio(): FormBuzon {
  return {
    nombre: "",
    host: "",
    puerto: "993",
    seguridad: "ssl",
    usuario: "",
    password: "",
    autenticacion: "password",
    oauthProveedor: "gmail",
    oauthClientId: "",
    oauthClientSecret: "",
    oauthRefreshToken: "",
    oauthAccessToken: "",
    carpeta: "INBOX",
    remitentes: "",
    maxMensajes: "50",
    intervalo: "300",
    mapeo: "",
  };
}

function puertoHabitual(seguridad: Seguridad): number {
  if (seguridad === "ssl") return 993;
  if (seguridad === "starttls") return 143;
  return 1143;
}

function seguridadLegible(seguridad?: string): string {
  if (seguridad === "starttls") return "STARTTLS";
  if (seguridad === "ninguna") return "sin cifrado (local)";
  return "SSL/TLS";
}

function fechaHoraCorta(iso: string | null): string {
  if (!iso) return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  return fecha.toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" });
}

function listaRemitentes(texto: string): string[] {
  const vistos = new Set<string>();
  const salida: string[] = [];
  for (const parte of texto.split(/[\s,;]+/)) {
    const valor = parte.trim().toLowerCase();
    if (valor && !vistos.has(valor)) {
      vistos.add(valor);
      salida.push(valor);
    }
  }
  return salida;
}

export default function CorreoEntranteVista({ servidor, token, rol, recarga }: Props) {
  const puedeAdministrar = rol === "administrador" || rol === "fiscalista";
  const [buzones, setBuzones] = useState<Buzon[]>([]);
  const [cargado, setCargado] = useState(false);
  const [cargando, setCargando] = useState(false);
  const [ocupado, setOcupado] = useState("");
  const [mensaje, setMensaje] = useState<{ tipo: "ok" | "error"; texto: string } | null>(null);
  const [confirmarId, setConfirmarId] = useState("");
  const [modal, setModal] = useState(false);
  const [editando, setEditando] = useState<Buzon | null>(null);
  const [form, setForm] = useState<FormBuzon>(formVacio);
  const [guardando, setGuardando] = useState(false);
  const [errorForm, setErrorForm] = useState("");
  const [mensajes, setMensajes] = useState<MensajeCorreo[]>([]);
  const [totalMensajes, setTotalMensajes] = useState(0);
  const [buzonBandeja, setBuzonBandeja] = useState("");
  const [cargandoMensajes, setCargandoMensajes] = useState(false);
  const [errorMensajes, setErrorMensajes] = useState("");
  const seleccionRef = useRef("");
  const peticionMensajesRef = useRef<AbortController | null>(null);

  function avisar(texto: string, tipo: "ok" | "error" = "ok") {
    setMensaje({ tipo, texto });
  }

  async function cargar() {
    setCargando(true);
    try {
      const datos = await pedir<{ configuraciones: Buzon[] }>(servidor, token, "/api/v1/canales/configuracion");
      const imap = (datos.configuraciones || []).filter((c) => c.tipo === "imap");
      setBuzones(imap);
      setBuzonBandeja((previo) => {
        const elegido = imap.some((b) => b.id === previo) ? previo : imap[0]?.id || "";
        seleccionRef.current = elegido;
        return elegido;
      });
      if (imap.length === 0) {
        setMensajes([]);
        setTotalMensajes(0);
      }
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setCargado(true);
      setCargando(false);
    }
  }

  async function cargarMensajes(id: string) {
    peticionMensajesRef.current?.abort();
    if (!id) {
      peticionMensajesRef.current = null;
      setMensajes([]);
      setTotalMensajes(0);
      setCargandoMensajes(false);
      setErrorMensajes("");
      return;
    }
    const control = new AbortController();
    peticionMensajesRef.current = control;
    // Al cambiar de buzón no se muestran los correos del anterior mientras carga.
    setMensajes([]);
    setTotalMensajes(0);
    let vencido = false;
    const limite = window.setTimeout(() => {
      vencido = true;
      control.abort();
    }, 30000);
    setCargandoMensajes(true);
    setErrorMensajes("");
    try {
      const datos = await pedir<{ total: number; mensajes: MensajeCorreo[] }>(
        servidor,
        token,
        `/api/v1/canales/correo/${id}/mensajes?limite=50`,
        { signal: control.signal },
      );
      if (seleccionRef.current !== id || peticionMensajesRef.current !== control) return;
      setMensajes(datos.mensajes || []);
      setTotalMensajes(datos.total || 0);
    } catch (e) {
      if (seleccionRef.current !== id || peticionMensajesRef.current !== control) return;
      setErrorMensajes(
        vencido
          ? "La bandeja de correos tardó más de 30 segundos en responder. Revisa la conexión e inténtalo de nuevo."
          : mensajeDe(e),
      );
    } finally {
      window.clearTimeout(limite);
      if (peticionMensajesRef.current === control) {
        setCargandoMensajes(false);
      }
    }
  }

  function elegirBuzon(id: string) {
    seleccionRef.current = id;
    setBuzonBandeja(id);
  }

  async function actualizarTodo() {
    await cargar();
    if (seleccionRef.current) await cargarMensajes(seleccionRef.current);
  }

  useEffect(() => {
    void cargar();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [servidor, token, recarga]);

  useEffect(() => {
    if (buzonBandeja) void cargarMensajes(buzonBandeja);
    return () => {
      const actual = peticionMensajesRef.current;
      peticionMensajesRef.current = null;
      actual?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buzonBandeja, servidor, token, recarga]);

  function abrirNuevo() {
    setEditando(null);
    setForm(formVacio());
    setErrorForm("");
    setModal(true);
  }

  function abrirEditar(buzon: Buzon) {
    const c = buzon.config || {};
    const seguridad: Seguridad = c.seguridad === "starttls" || c.seguridad === "ninguna" ? c.seguridad : "ssl";
    setForm({
      nombre: buzon.nombre,
      host: c.host || "",
      puerto: String(c.puerto || puertoHabitual(seguridad)),
      seguridad,
      usuario: "",
      password: "",
      autenticacion: c.autenticacion === "oauth2" ? "oauth2" : "password",
      oauthProveedor: c.oauth2_proveedor === "microsoft365" ? "microsoft365" : "gmail",
      oauthClientId: "",
      oauthClientSecret: "",
      oauthRefreshToken: "",
      oauthAccessToken: "",
      carpeta: c.carpeta || "INBOX",
      remitentes: (c.remitentes_permitidos || []).join(", "),
      maxMensajes: String(c.max_mensajes || 50),
      intervalo: String(c.intervalo_segundos || 300),
      mapeo: c.mapeo || "",
    });
    setEditando(buzon);
    setErrorForm("");
    setModal(true);
  }

  async function guardar(evento: FormEvent) {
    evento.preventDefault();
    if (!puedeAdministrar) return;
    const remitentes = listaRemitentes(form.remitentes);
    if (remitentes.length === 0) {
      setErrorForm("Indica al menos un remitente o dominio permitido (por ejemplo facturas@proveedor.mx o proveedor.mx).");
      return;
    }
    if (form.autenticacion === "password" && !editando && !form.password) {
      setErrorForm("Escribe la contraseña o contraseña de aplicación del buzón.");
      return;
    }
    if (form.autenticacion === "oauth2" && !form.oauthRefreshToken && !form.oauthAccessToken) {
      setErrorForm("OAuth2 requiere un refresh token o un access token.");
      return;
    }
    if (form.autenticacion === "oauth2" && form.oauthRefreshToken && !form.oauthClientId) {
      setErrorForm("Para renovar con refresh token indica también el client_id de la aplicación.");
      return;
    }
    const config: Record<string, unknown> = {
      host: form.host.trim(),
      puerto: Number(form.puerto),
      seguridad: form.seguridad,
      usuario: form.usuario.trim(),
      autenticacion: form.autenticacion,
      carpeta: form.carpeta.trim() || "INBOX",
      remitentes_permitidos: remitentes,
      max_mensajes: Number(form.maxMensajes),
      intervalo_segundos: Number(form.intervalo),
    };
    if (form.mapeo.trim()) config.mapeo = form.mapeo.trim();
    if (form.autenticacion === "password") {
      if (form.password) config.password = form.password;
    } else {
      const oauth: Record<string, string> = { proveedor: form.oauthProveedor };
      if (form.oauthClientId.trim()) oauth.client_id = form.oauthClientId.trim();
      if (form.oauthClientSecret.trim()) oauth.client_secret = form.oauthClientSecret.trim();
      if (form.oauthRefreshToken.trim()) oauth.refresh_token = form.oauthRefreshToken.trim();
      if (form.oauthAccessToken.trim()) oauth.access_token = form.oauthAccessToken.trim();
      config.oauth2 = oauth;
    }
    const conservar = Boolean(editando && form.autenticacion === "password" && !form.password);
    setGuardando(true);
    setErrorForm("");
    try {
      await pedir(servidor, token, "/api/v1/canales/configuracion", {
        method: "PUT",
        body: JSON.stringify({
          ...(editando ? { id: editando.id } : {}),
          tipo: "imap",
          nombre: form.nombre.trim(),
          config,
          conservar_password: conservar,
        }),
      });
      setModal(false);
      avisar(`Buzón “${form.nombre.trim()}” guardado.`);
      await cargar();
    } catch (e) {
      setErrorForm(mensajeDe(e));
    } finally {
      setGuardando(false);
    }
  }

  async function probar(buzon: Buzon) {
    if (!puedeAdministrar) return;
    setOcupado(`probar-${buzon.id}`);
    setConfirmarId("");
    try {
      const r = await pedir<{ ok: boolean; mensajes_no_leidos: number }>(
        servidor,
        token,
        `/api/v1/canales/correo/${buzon.id}/probar`,
        { method: "POST" },
      );
      avisar(`Conexión correcta con “${buzon.nombre}”. Mensajes sin leer: ${r.mensajes_no_leidos}.`);
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function revisar(buzon: Buzon) {
    if (!puedeAdministrar) return;
    setOcupado(`revisar-${buzon.id}`);
    setConfirmarId("");
    try {
      const r = await pedir<{ duplicado: boolean }>(servidor, token, `/api/v1/canales/correo/${buzon.id}/revisar`, {
        method: "POST",
      });
      avisar(
        r.duplicado
          ? `Ya hay una revisión en curso para “${buzon.nombre}”.`
          : `Revisión de “${buzon.nombre}” encolada. El worker la procesará en breve; pulsa «Actualizar bandeja» para ver el resultado.`,
      );
      await cargar();
      if (buzon.id === seleccionRef.current) {
        window.setTimeout(() => {
          if (seleccionRef.current === buzon.id) void cargarMensajes(buzon.id);
        }, 4000);
      }
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function eliminar(buzon: Buzon) {
    if (!puedeAdministrar) return;
    setOcupado(`borrar-${buzon.id}`);
    try {
      await pedir(servidor, token, `/api/v1/canales/configuracion/${buzon.id}`, { method: "DELETE" });
      setConfirmarId("");
      avisar(`Buzón “${buzon.nombre}” eliminado.`);
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  if (!cargado && cargando) {
    return (
      <section className="panel">
        <div className="vacio"><strong>Cargando buzones de correo entrante.</strong></div>
      </section>
    );
  }

  const puertoIncompatible = Number(form.puerto) !== puertoHabitual(form.seguridad);
  const guardadaPassword = Boolean(editando?.config?.password_configurada);
  const guardadoOauth = Boolean(editando?.config?.oauth_configurado);

  return (
    <>
      <section className="panel">
        <p className="nota sin-margen">
          Los buzones <strong>IMAP</strong> son las cuentas de correo donde la empresa recibe XML y adjuntos de CFDI.
          El worker revisa cada buzón, carga los archivos a la ingesta y manda a cuarentena lo que no cumple las reglas
          (remitente no permitido, SPF/DKIM/DMARC fallidos, mensaje demasiado grande o con demasiados adjuntos). Lo que el
          worker ya revisó se ve abajo, en «Correos recibidos», con su resultado. Si un
          correo no trae adjuntos, busca en el cuerpo un XML incrustado o una tabla con los datos de la factura (UUID y
          RFC emisor con importe); la prosa y las tablas de maquetación se ignoran.
        </p>
        <p className="nota">
          La contraseña o los tokens se guardan cifrados en el servidor y nunca se muestran de vuelta. Gmail y Microsoft 365
          piden contraseña de aplicación o acceso OAuth2; el buzón se conecta por SSL en el puerto 993 o por STARTTLS en el 143.
        </p>
        {!puedeAdministrar && (
          <p className="nota">Tu rol es de solo lectura: solo administrador o fiscalista configuran y prueban buzones.</p>
        )}
        {puedeAdministrar && (
          <div className="acciones-fila espacio-arriba">
            <button type="button" className="boton boton-primario" onClick={abrirNuevo} disabled={ocupado !== ""}>
              Nuevo buzón
            </button>
            <button type="button" className="boton boton-secundario" onClick={() => void actualizarTodo()} disabled={cargando || ocupado !== ""}>
              {cargando ? "Actualizando…" : "Actualizar estado"}
            </button>
          </div>
        )}
      </section>

      {mensaje && (
        <div className={mensaje.tipo === "error" ? "aviso aviso-error" : "aviso aviso-info"} role="status">
          {mensaje.texto}
        </div>
      )}

      {buzones.length === 0 ? (
        <section className="panel separado">
          <div className="vacio">
            <strong>Sin buzones IMAP configurados.</strong>
            <span>Agrega el primero para que el worker revise el correo y cargue los CFDI adjuntos.</span>
          </div>
        </section>
      ) : (
        buzones.map((buzon) => {
          const c = buzon.config || {};
          const probando = ocupado === `probar-${buzon.id}`;
          const revisando = ocupado === `revisar-${buzon.id}`;
          const borrando = ocupado === `borrar-${buzon.id}`;
          const confirmando = confirmarId === buzon.id;
          return (
            <section className="panel separado" key={buzon.id} aria-label={`Buzón ${buzon.nombre}`}>
              <div className="correo-cab">
                <div>
                  <h3 className="subtitulo sin-margen">{buzon.nombre}</h3>
                  <p className="nota sin-margen">
                    {c.host || "Sin servidor"}
                    {c.puerto ? `:${c.puerto}` : ""} · {seguridadLegible(c.seguridad)}
                    {c.carpeta ? ` · carpeta ${c.carpeta}` : ""}
                  </p>
                </div>
                <span className={buzon.activo ? "chip chip-ok" : "chip chip-muted"}>
                  {buzon.activo ? "Activo" : "Inactivo"}
                </span>
              </div>
              <div className="correo-datos">
                <span>
                  <strong>Último sondeo:</strong>{" "}
                  {buzon.ultimo_sondeo_en ? fechaHoraCorta(buzon.ultimo_sondeo_en) : "Todavía no se revisa"}
                </span>
                <span><strong>Mensajes procesados:</strong> {buzon.ultimos_mensajes}</span>
                <span><strong>Autenticación:</strong> {c.autenticacion === "oauth2" ? "OAuth2" : "Contraseña"}</span>
                {(c.remitentes_permitidos || []).length > 0 && (
                  <span><strong>Remitentes permitidos:</strong> {(c.remitentes_permitidos || []).join(", ")}</span>
                )}
                <span><strong>Revisión automática cada:</strong> {c.intervalo_segundos || 300} s</span>
              </div>
              {buzon.ultimo_error && (
                <div className="aviso aviso-error espacio-arriba">
                  <strong>Último error:</strong> {buzon.ultimo_error}
                </div>
              )}
              {puedeAdministrar && (
                <div className="acciones-fila espacio-arriba">
                  <button
                    type="button"
                    className="boton boton-secundario"
                    onClick={() => void probar(buzon)}
                    disabled={ocupado !== ""}
                    title="Conectar, negociar TLS y autenticar sin leer mensajes"
                  >
                    {probando ? "Probando…" : "Probar conexión"}
                  </button>
                  <button
                    type="button"
                    className="boton boton-primario"
                    onClick={() => void revisar(buzon)}
                    disabled={ocupado !== "" || !buzon.activo}
                    title="Encolar una revisión del buzón ahora"
                  >
                    {revisando ? "Encolando…" : "Revisar ahora"}
                  </button>
                  <button
                    type="button"
                    className="boton boton-secundario"
                    onClick={() => abrirEditar(buzon)}
                    disabled={ocupado !== ""}
                  >
                    Editar
                  </button>
                  {confirmando ? (
                    <>
                      <button
                        type="button"
                        className="boton boton-primario"
                        onClick={() => void eliminar(buzon)}
                        disabled={ocupado !== ""}
                      >
                        {borrando ? "Eliminando…" : "Confirmar eliminación"}
                      </button>
                      <button
                        type="button"
                        className="boton boton-fantasma"
                        onClick={() => setConfirmarId("")}
                        disabled={ocupado !== ""}
                      >
                        Cancelar
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="boton boton-fantasma"
                      onClick={() => setConfirmarId(buzon.id)}
                      disabled={ocupado !== ""}
                    >
                      Eliminar
                    </button>
                  )}
                </div>
              )}
            </section>
          );
        })
      )}

      {buzones.length > 0 && (
        <section className="panel separado" aria-label="Correos recibidos">
          <div className="correo-cab">
            <div>
              <h3 className="subtitulo sin-margen">Correos recibidos</h3>
              <p className="nota sin-margen">
                Lo que el worker ya revisó en el buzón: remitente, asunto, adjuntos y qué pasó con cada uno. Despliega un
                correo para ver el detalle. El cuerpo del correo no se guarda.
              </p>
            </div>
            <div className="acciones-fila">
              {buzones.length > 1 && (
                <select
                  aria-label="Buzón de la bandeja"
                  value={buzonBandeja}
                  onChange={(evento) => elegirBuzon(evento.target.value)}
                  disabled={cargandoMensajes || ocupado !== ""}
                >
                  {buzones.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.nombre}
                    </option>
                  ))}
                </select>
              )}
              <button
                type="button"
                className="boton boton-secundario"
                onClick={() => void cargarMensajes(buzonBandeja)}
                disabled={!buzonBandeja || cargandoMensajes || ocupado !== ""}
              >
                {cargandoMensajes ? "Actualizando…" : "Actualizar bandeja"}
              </button>
            </div>
          </div>
          {errorMensajes && (
            <div className="aviso aviso-error espacio-arriba" role="alert">
              {errorMensajes}{" "}
              <button
                type="button"
                className="boton boton-secundario"
                onClick={() => void cargarMensajes(buzonBandeja)}
                disabled={!buzonBandeja || cargandoMensajes}
              >
                Reintentar
              </button>
            </div>
          )}
          {!errorMensajes && (cargandoMensajes && mensajes.length === 0 ? (
            <p className="nota espacio-arriba">Cargando correos revisados…</p>
          ) : mensajes.length === 0 ? (
            <div className="vacio espacio-arriba">
              <strong>Todavía no hay correos revisados en este buzón.</strong>
              <span>
                Cuando el worker lea un correo nuevo (o pulses «Revisar ahora») aparecerá aquí con su remitente, asunto y
                resultado.
              </span>
            </div>
          ) : (
            <>
              <p className="nota espacio-arriba">
                {totalMensajes > mensajes.length
                  ? `Mostrando los ${mensajes.length} correos más recientes de ${totalMensajes}.`
                  : `${plural(totalMensajes, "correo revisado", "correos revisados")} en la bandeja.`}
              </p>
              <ul className="correo-bandeja">
                {mensajes.map((m) => (
                  <MensajeCorreoItem key={m.id} mensaje={m} />
                ))}
              </ul>
            </>
          ))}
        </section>
      )}

      {modal && (
        <div
          className="flujo-modal-fondo"
          role="dialog"
          aria-modal="true"
          aria-labelledby="correo-buzon-titulo"
          onClick={() => {
            if (!guardando) setModal(false);
          }}
        >
          <div className="flujo-modal" onClick={(evento) => evento.stopPropagation()}>
            <div className="flujo-modal-cab">
              <div>
                <h2 id="correo-buzon-titulo">{editando ? "Editar buzón IMAP" : "Nuevo buzón IMAP"}</h2>
                <p>Cuenta de correo entrante de la que se descargan los CFDI adjuntos para la ingesta.</p>
              </div>
              <button
                type="button"
                className="flujo-modal-cerrar"
                onClick={() => setModal(false)}
                aria-label="Cerrar configuración del buzón"
                disabled={guardando}
              >
                ×
              </button>
            </div>
            <form className="flujo-correo-form" onSubmit={(evento) => void guardar(evento)}>
              <div className="flujo-form-grid">
                <label className="flujo-ancho">
                  Nombre del buzón
                  <input
                    value={form.nombre}
                    onChange={(evento) => setForm({ ...form, nombre: evento.target.value })}
                    placeholder="Ej. Compras y proveedores"
                    maxLength={80}
                    required
                    disabled={guardando}
                  />
                </label>
                <label>
                  Servidor IMAP
                  <input
                    value={form.host}
                    onChange={(evento) => setForm({ ...form, host: evento.target.value })}
                    placeholder="imap.gmail.com"
                    maxLength={253}
                    spellCheck={false}
                    required
                    disabled={guardando}
                  />
                </label>
                <label>
                  Puerto
                  <input
                    type="number"
                    min={1}
                    max={65535}
                    value={form.puerto}
                    onChange={(evento) => setForm({ ...form, puerto: evento.target.value })}
                    required
                    disabled={guardando}
                  />
                </label>
                <label>
                  Seguridad
                  <select
                    value={form.seguridad}
                    onChange={(evento) => {
                      const seguridad = evento.target.value as Seguridad;
                      setForm({ ...form, seguridad, puerto: String(puertoHabitual(seguridad)) });
                    }}
                    disabled={guardando}
                  >
                    <option value="ssl">SSL/TLS (993)</option>
                    <option value="starttls">STARTTLS (143)</option>
                    <option value="ninguna">Sin cifrado (solo local)</option>
                  </select>
                  {puertoIncompatible && (
                    <span className="flujo-resp-aviso" role="status">
                      El puerto {form.puerto || "?"} no es el habitual para {seguridadLegible(form.seguridad)} (
                      {puertoHabitual(form.seguridad)}). Verifica que coincida con tu proveedor.
                    </span>
                  )}
                </label>
                <label>
                  Autenticación
                  <select
                    value={form.autenticacion}
                    onChange={(evento) => setForm({ ...form, autenticacion: evento.target.value as Autenticacion })}
                    disabled={guardando}
                  >
                    <option value="password">Contraseña o contraseña de aplicación</option>
                    <option value="oauth2">OAuth2 (Gmail o Microsoft 365)</option>
                  </select>
                </label>
                <label className="flujo-ancho">
                  Usuario (dirección del buzón)
                  <input
                    value={form.usuario}
                    onChange={(evento) => setForm({ ...form, usuario: evento.target.value })}
                    placeholder={editando ? "Escribe de nuevo el buzón (no se muestra por seguridad)" : "compras@tuempresa.mx"}
                    maxLength={320}
                    autoComplete="off"
                    required
                    disabled={guardando}
                  />
                </label>
                {form.autenticacion === "password" ? (
                  <label className="flujo-ancho">
                    Contraseña
                    <input
                      type="password"
                      value={form.password}
                      onChange={(evento) => setForm({ ...form, password: evento.target.value })}
                      placeholder={guardadaPassword ? "Guardada · deja vacío para conservar" : "Contraseña o contraseña de aplicación"}
                      maxLength={500}
                      autoComplete="new-password"
                      disabled={guardando}
                    />
                  </label>
                ) : (
                  <>
                    <label>
                      Proveedor OAuth2
                      <select
                        value={form.oauthProveedor}
                        onChange={(evento) => setForm({ ...form, oauthProveedor: evento.target.value as ProveedorOauth })}
                        disabled={guardando}
                      >
                        <option value="gmail">Gmail</option>
                        <option value="microsoft365">Microsoft 365</option>
                      </select>
                    </label>
                    <label>
                      client_id
                      <input
                        value={form.oauthClientId}
                        onChange={(evento) => setForm({ ...form, oauthClientId: evento.target.value })}
                        maxLength={300}
                        autoComplete="off"
                        disabled={guardando}
                      />
                    </label>
                    <label>
                      client_secret (opcional)
                      <input
                        type="password"
                        value={form.oauthClientSecret}
                        onChange={(evento) => setForm({ ...form, oauthClientSecret: evento.target.value })}
                        maxLength={500}
                        autoComplete="new-password"
                        disabled={guardando}
                      />
                    </label>
                    <label className="flujo-ancho">
                      Refresh token
                      <input
                        type="password"
                        value={form.oauthRefreshToken}
                        onChange={(evento) => setForm({ ...form, oauthRefreshToken: evento.target.value })}
                        placeholder={guardadoOauth ? "Guardado en el servidor · vuelve a capturarlo para cambiar" : ""}
                        maxLength={4096}
                        autoComplete="new-password"
                        disabled={guardando}
                      />
                    </label>
                    <label className="flujo-ancho">
                      Access token (opcional si hay refresh token)
                      <input
                        type="password"
                        value={form.oauthAccessToken}
                        onChange={(evento) => setForm({ ...form, oauthAccessToken: evento.target.value })}
                        maxLength={4096}
                        autoComplete="new-password"
                        disabled={guardando}
                      />
                    </label>
                  </>
                )}
                <label>
                  Carpeta
                  <input
                    value={form.carpeta}
                    onChange={(evento) => setForm({ ...form, carpeta: evento.target.value })}
                    placeholder="INBOX"
                    maxLength={200}
                    disabled={guardando}
                  />
                </label>
                <label>
                  Máximo de mensajes por revisión
                  <input
                    type="number"
                    min={1}
                    max={200}
                    value={form.maxMensajes}
                    onChange={(evento) => setForm({ ...form, maxMensajes: evento.target.value })}
                    required
                    disabled={guardando}
                  />
                </label>
                <label>
                  Revisión automática (segundos)
                  <input
                    type="number"
                    min={60}
                    max={86400}
                    value={form.intervalo}
                    onChange={(evento) => setForm({ ...form, intervalo: evento.target.value })}
                    required
                    disabled={guardando}
                  />
                </label>
                <label className="flujo-ancho">
                  Remitentes o dominios permitidos (separados por coma)
                  <input
                    value={form.remitentes}
                    onChange={(evento) => setForm({ ...form, remitentes: evento.target.value })}
                    placeholder="facturas@proveedor.mx, miempresa.mx"
                    maxLength={2000}
                    spellCheck={false}
                    required
                    disabled={guardando}
                  />
                </label>
                <label>
                  Plantilla de mapeo (opcional)
                  <input
                    value={form.mapeo}
                    onChange={(evento) => setForm({ ...form, mapeo: evento.target.value })}
                    placeholder="Nombre de una plantilla guardada"
                    maxLength={80}
                    disabled={guardando}
                  />
                </label>
              </div>
              <p className="flujo-modal-nota">
                Por seguridad el usuario del buzón y la contraseña o tokens no se muestran al editar: vuelve a escribir el
                usuario y, si cambias servidor, puerto, seguridad o usuario, también la contraseña.{" "}
                {form.autenticacion === "password" ? (
                  <>
                    La contraseña se guarda cifrada en el servidor y nunca se muestra. Con Gmail usa una contraseña de
                    aplicación, no tu contraseña normal. «Sin cifrado» solo funciona con un servidor local de pruebas.
                    {guardadaPassword
                      ? " Ya hay una contraseña guardada: si dejas el campo vacío se conserva; si cambias servidor, puerto, usuario o seguridad, vuelve a escribirla."
                      : ""}
                  </>
                ) : (
                  <>
                    OAuth2 usa el proveedor elegido con su client_id, refresh token y, si aplica, client_secret. Los
                    tokens no se muestran al editar: vuelve a capturarlos para guardar cambios.
                    {guardadoOauth ? " Este buzón ya tiene credenciales OAuth2 guardadas." : ""}
                  </>
                )}{" "}
                El servidor y la carpeta deben aceptar conexiones desde Render; con SMTP bloqueado, IMAP en 993 o 143 suele
                funcionar.
              </p>
              {errorForm && (
                <div className="aviso aviso-error" role="alert">
                  {errorForm}
                </div>
              )}
              <div className="flujo-modal-acciones">
                <span className="flujo-modal-nota">Los datos se guardan cifrados por empresa.</span>
                <div className="flujo-modal-derecha">
                  <button type="button" className="boton boton-secundario" onClick={() => setModal(false)} disabled={guardando}>
                    Cancelar
                  </button>
                  <button type="submit" className="boton boton-primario" disabled={guardando}>
                    {guardando ? "Guardando…" : editando ? "Guardar cambios" : "Guardar buzón"}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}
    </>
  );
}
