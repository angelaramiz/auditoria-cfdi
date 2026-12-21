import { FormEvent, useEffect, useRef, useState } from "react";
import { pedir } from "./api";
import { mensajeDe } from "./comun";
import FlujoMapa, { ConteoEtapa, EtapaId, NODOS_FLUJO, TokenMapa } from "./FlujoMapa";
import "./flujo.css";

type EventoFlujo = {
  id: number;
  uuid_cfdi: string | null;
  etapa: EtapaId;
  estado: string;
  etiqueta: string | null;
  detalle: string | null;
  datos: Record<string, unknown>;
  trabajo_id: string | null;
  creado_en: string;
};

type FacturaFlujo = {
  uuid_cfdi: string;
  nombre_emisor: string;
  rfc_emisor: string;
  total: string;
  moneda: string;
  fecha: string;
  etapa: EtapaId;
  estado: string;
  detalle: string | null;
  etiqueta: string | null;
  trabajo_id: string | null;
  actualizado_en: string;
};

type HallazgoAviso = {
  gate: string;
  codigo: string;
  gravedad: string;
  mensaje: string;
  accion?: string;
};

type Aviso = {
  id: number;
  uuid_cfdi: string;
  rol: string;
  destinatario: string;
  remitente: string | null;
  asunto: string;
  estado: "pendiente" | "enviando" | "por_aprobar" | "enviado" | "fallido" | "omitido";
  intentos: number;
  ultimo_error: string | null;
  hallazgos: HallazgoAviso[];
  nombre_emisor: string;
  total: string;
  moneda: string;
  creado_en: string;
  actualizado_en: string;
  enviado_en: string | null;
};

type Responsable = {
  rol: string;
  nombre: string;
  email: string;
  descripcion: string;
  activo: boolean;
  es_ejemplo: boolean;
  cuenta_guardada?: boolean;
  conteos: { enviados: number; pendientes: number; por_aprobar: number; fallidos: number; omitidos: number; total: number };
  ultimo_aviso_en: string | null;
};

type ProveedorCorreo = "smtp" | "resend" | "brevo";

type CorreoConfig = {
  configurado: boolean;
  origen: string | null;
  proveedor: ProveedorCorreo;
  host: string;
  puerto: number;
  usuario: string;
  password_configurada: boolean;
  remitente_nombre: string;
  remitente_email: string;
  seguridad: "ssl" | "starttls" | "ninguna";
  activo: boolean;
  sandbox_local: boolean;
  avisos_por_paquete: number;
  actualizado_en: string | null;
};

type TrabajoActivo = {
  id: string;
  estado: string;
  progreso: number;
  nombre: string;
  creado_en: string;
  iniciado_en: string | null;
};

type Snapshot = {
  servidor_ahora: string;
  ultimo_evento_id: number;
  etapas: Record<string, ConteoEtapa>;
  facturas: FacturaFlujo[];
  eventos: EventoFlujo[];
  resumen: {
    recientes: number;
    en_proceso: number;
    listas: number;
    excepciones: number;
    errores: number;
    omitidas: number;
    avisos_enviados: number;
    avisos_pendientes: number;
    avisos_por_aprobar: number;
    avisos_fallidos: number;
    avisos_omitidos: number;
  };
  avisos: Aviso[];
  responsables: Responsable[];
  correo: CorreoConfig;
  trabajos_activos: TrabajoActivo[];
};

type TokenInterno = TokenMapa & { clave: string; terminal: boolean; expiraEn: number | null };
type Tono = "ok" | "alerta" | "peligro" | "teal" | "muted";

type FormCorreo = {
  proveedor: ProveedorCorreo;
  host: string;
  puerto: string;
  seguridad: "ssl" | "starttls" | "ninguna";
  usuario: string;
  password: string;
  remitente_nombre: string;
  remitente_email: string;
  activo: boolean;
  avisos_por_paquete: string;
};

const CORREO_VACIO: FormCorreo = {
  proveedor: "smtp",
  host: "",
  puerto: "465",
  seguridad: "ssl",
  usuario: "",
  password: "",
  remitente_nombre: "Auditoría CFDI",
  remitente_email: "",
  activo: true,
  avisos_por_paquete: "25",
};

function horaLocal(valor?: string | null): string {
  if (!valor) return "—";
  const fecha = new Date(valor);
  if (Number.isNaN(fecha.getTime())) return "—";
  return fecha.toLocaleTimeString("es-MX", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function montoCorto(total?: string, moneda?: string): string {
  const numero = Number(total);
  if (!total || !Number.isFinite(numero)) return "";
  try {
    return new Intl.NumberFormat("es-MX", {
      style: "currency",
      currency: (moneda || "MXN").slice(0, 3).toUpperCase(),
      maximumFractionDigits: 0,
    }).format(numero);
  } catch {
    return `${moneda || ""} ${total}`.trim();
  }
}

function inicialesArea(nombre: string): string {
  const limpio = (nombre || "").replace("/", " ").trim();
  if (!limpio) return "?";
  const palabras = limpio.split(/\s+/).filter((p) => /[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]/.test(p));
  if (limpio.length <= 3) return limpio.toUpperCase();
  return palabras
    .slice(0, 2)
    .map((p) => p[0]?.toUpperCase() || "")
    .join("");
}

function nombreEtapa(etapa: EtapaId): string {
  return NODOS_FLUJO.find((nodo) => nodo.id === etapa)?.nombre || etapa;
}

function estadoFactura(factura: Pick<FacturaFlujo, "etapa" | "estado">): { etiqueta: string; tono: Tono } {
  if (factura.etapa === "dictamen") {
    if (factura.estado === "ok") return { etiqueta: "Lista", tono: "ok" };
    if (factura.estado === "alerta") return { etiqueta: "Lista con alerta", tono: "alerta" };
    if (factura.estado === "excepcion") return { etiqueta: "Con excepción", tono: "peligro" };
    return { etiqueta: "Error", tono: "peligro" };
  }
  if (factura.etapa === "lectura" && factura.estado === "omitido") return { etiqueta: "Omitida", tono: "muted" };
  if (factura.etapa === "lectura" && factura.estado === "error") return { etiqueta: "Rechazada", tono: "peligro" };
  return { etiqueta: "En proceso", tono: "teal" };
}

function estadoAviso(aviso: Aviso): { etiqueta: string; tono: Tono; detalle: string } {
  if (aviso.estado === "enviado") {
    return {
      etiqueta: "Enviado",
      tono: "ok",
      detalle: aviso.remitente ? `El servidor de correo lo aceptó desde ${aviso.remitente}.` : "El servidor de correo lo aceptó.",
    };
  }
  if (aviso.estado === "enviando") {
    return { etiqueta: "Enviando", tono: "teal", detalle: "Conectando con el servidor de correo…" };
  }
  if (aviso.estado === "por_aprobar") {
    return { etiqueta: "Por aprobar", tono: "alerta", detalle: "Espera la aprobación de Administración o Fiscalía antes de enviarse al proveedor." };
  }
  if (aviso.estado === "fallido") {
    return { etiqueta: "Falló", tono: "peligro", detalle: aviso.ultimo_error || "No se pudo enviar tras varios intentos." };
  }
  if (aviso.estado === "omitido") {
    return { etiqueta: "Omitido", tono: "alerta", detalle: aviso.ultimo_error || "No se envió." };
  }
  if (aviso.ultimo_error) {
    const sinCorreo = /configurar|correo saliente/i.test(aviso.ultimo_error);
    return { etiqueta: sinCorreo ? "Sin correo" : "Reintentando", tono: "alerta", detalle: aviso.ultimo_error };
  }
  return { etiqueta: "En cola", tono: "teal", detalle: "El worker lo enviará en el siguiente ciclo." };
}

function esTokenTerminal(etapa: EtapaId, estado: string): boolean {
  return etapa === "dictamen" || (etapa === "lectura" && (estado === "omitido" || estado === "error"));
}

function seguridadLegible(valor: string): string {
  if (valor === "starttls") return "STARTTLS";
  if (valor === "ninguna") return "sin cifrado";
  return "SSL/TLS";
}

function nombreProveedor(valor: ProveedorCorreo): string {
  if (valor === "resend") return "Resend";
  if (valor === "brevo") return "Brevo";
  return "SMTP";
}

export default function FlujoVista({
  servidor,
  token,
  rol,
  emailUsuario,
  recarga,
  alAbrirFactura,
}: {
  servidor: string;
  token: string;
  rol: string;
  emailUsuario: string;
  recarga: number;
  alAbrirFactura?: (uuid: string) => void;
}) {
  const puedeConfigurar = rol === "administrador" || rol === "fiscalista";
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [errorConexion, setErrorConexion] = useState("");
  const [cargando, setCargando] = useState(true);
  const [refresco, setRefresco] = useState(0);
  const [tokens, setTokens] = useState<TokenInterno[]>([]);
  const [avisoLocal, setAvisoLocal] = useState<{ tipo: "ok" | "error"; texto: string } | null>(null);
  const [rolFiltro, setRolFiltro] = useState("");
  const [editandoRol, setEditandoRol] = useState<string | null>(null);
  const [formEmail, setFormEmail] = useState("");
  const [formActivo, setFormActivo] = useState(true);
  const [guardandoRol, setGuardandoRol] = useState<string | null>(null);
  const [reintentandoRol, setReintentandoRol] = useState<string | null>(null);
  const [aprobandoRol, setAprobandoRol] = useState<string | null>(null);
  const [modalCorreo, setModalCorreo] = useState(false);
  const [formCorreo, setFormCorreo] = useState<FormCorreo>(CORREO_VACIO);
  const [guardandoCorreo, setGuardandoCorreo] = useState(false);
  const [probandoCorreo, setProbandoCorreo] = useState(false);
  const [mensajeCorreo, setMensajeCorreo] = useState<{ tipo: "ok" | "error"; texto: string } | null>(null);
  const vistosRef = useRef<number | null>(null);
  const colaRef = useRef<EventoFlujo[]>([]);

  useEffect(() => {
    let activo = true;
    let timer: number | undefined;
    const consultar = async () => {
      try {
        const datos = await pedir<Snapshot>(servidor, token, "/api/v1/flujo?limite_eventos=160&limite_facturas=40&limite_avisos=80");
        if (!activo) return;
        setSnapshot(datos);
        setErrorConexion("");
        if (vistosRef.current === null) {
          vistosRef.current = datos.ultimo_evento_id;
          const iniciales: TokenInterno[] = datos.facturas
            .filter((f) => !esTokenTerminal(f.etapa, f.estado))
            .slice(0, 6)
            .map((f) => ({
              clave: f.uuid_cfdi,
              uuid: f.uuid_cfdi,
              etapa: f.etapa,
              estado: f.estado,
              etiqueta: f.nombre_emisor || "Factura",
              monto: montoCorto(f.total, f.moneda),
              terminal: false,
              expiraEn: null,
            }));
          setTokens(iniciales);
        } else if (datos.ultimo_evento_id > vistosRef.current) {
          const desde = vistosRef.current;
          const nuevos = datos.eventos.filter((evento) => evento.id > desde).sort((a, b) => a.id - b.id);
          vistosRef.current = datos.ultimo_evento_id;
          if (nuevos.length > 0) {
            colaRef.current.push(...nuevos);
          }
        } else if (datos.ultimo_evento_id < vistosRef.current) {
          vistosRef.current = datos.ultimo_evento_id;
        }
      } catch (e) {
        if (activo) setErrorConexion(mensajeDe(e));
      } finally {
        if (activo) {
          setCargando(false);
          timer = window.setTimeout(consultar, 1000);
        }
      }
    };
    void consultar();
    return () => {
      activo = false;
      if (timer) window.clearTimeout(timer);
    };
  }, [servidor, token, refresco, recarga]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      const cola = colaRef.current;
      if (!cola.length) return;
      // Con poco tráfico se anima etapa por etapa; si llegó un lote grande se
      // drenan varios eventos por tick para no retrasar el mapa ni descartarlos.
      const cantidad = Math.max(1, Math.min(12, Math.ceil(cola.length / 12)));
      const lote: EventoFlujo[] = [];
      for (let i = 0; i < cantidad; i += 1) {
        const evento = cola.shift();
        if (!evento) break;
        if (evento.uuid_cfdi && NODOS_FLUJO.some((nodo) => nodo.id === evento.etapa)) lote.push(evento);
      }
      if (!lote.length) return;
      setTokens((previos) => {
        let lista = [...previos];
        for (const evento of lote) {
          const datos = evento.datos || {};
          const monto = montoCorto(String(datos.total || ""), String(datos.moneda || "MXN"));
          const etiqueta = String(datos.nombre_emisor || datos.rfc_emisor || datos.archivo || evento.etiqueta || "Factura");
          const terminal = esTokenTerminal(evento.etapa, evento.estado);
          const expiraEn = terminal ? Date.now() + 3400 : null;
          const uuid = evento.uuid_cfdi as string;
          const existente = lista.findIndex((tk) => tk.uuid === uuid);
          if (existente >= 0) {
            lista[existente] = {
              ...lista[existente],
              etapa: evento.etapa,
              estado: evento.estado,
              etiqueta: monto ? etiqueta : lista[existente].etiqueta,
              monto: monto || lista[existente].monto,
              terminal,
              expiraEn,
            };
          } else {
            lista.push({
              clave: uuid,
              uuid,
              etapa: evento.etapa,
              estado: evento.estado,
              etiqueta,
              monto,
              terminal,
              expiraEn,
            });
            if (lista.length > 8) {
              const terminalPrevio = lista.find((tk) => tk.terminal);
              lista = terminalPrevio ? lista.filter((tk) => tk !== terminalPrevio) : lista.slice(1);
            }
          }
        }
        return lista;
      });
    }, 280);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setTokens((previos) => {
        const ahora = Date.now();
        if (!previos.some((tk) => tk.terminal && tk.expiraEn !== null && tk.expiraEn < ahora)) return previos;
        return previos.filter((tk) => !(tk.terminal && tk.expiraEn !== null && tk.expiraEn < ahora));
      });
    }, 500);
    return () => window.clearInterval(timer);
  }, []);

  function iniciarEdicion(resp: Responsable) {
    setAvisoLocal(null);
    setEditandoRol(resp.rol);
    setFormEmail(resp.email);
    setFormActivo(resp.activo);
  }

  async function guardarResponsable(evento: FormEvent, resp: Responsable) {
    evento.preventDefault();
    setAvisoLocal(null);
    setGuardandoRol(resp.rol);
    try {
      await pedir(servidor, token, `/api/v1/flujo/responsables/${resp.rol}`, {
        method: "PATCH",
        body: JSON.stringify({ email: formEmail.trim(), activo: formActivo }),
      });
      setEditandoRol(null);
      setAvisoLocal({ tipo: "ok", texto: `Directorio actualizado para ${resp.nombre}. Los avisos pendientes usarán el correo nuevo.` });
      setRefresco((r) => r + 1);
    } catch (e) {
      setAvisoLocal({ tipo: "error", texto: mensajeDe(e) });
    } finally {
      setGuardandoRol(null);
    }
  }

  async function reintentarAvisos(resp: Responsable) {
    setAvisoLocal(null);
    setReintentandoRol(resp.rol);
    try {
      const datos = await pedir<{ reintentados: number }>(servidor, token, `/api/v1/flujo/responsables/${resp.rol}/reintentar`, {
        method: "POST",
      });
      setAvisoLocal({
        tipo: "ok",
        texto: datos.reintentados > 0 ? `${datos.reintentados} aviso(s) de ${resp.nombre} volvieron a la cola de envío.` : `No había avisos con error para ${resp.nombre}.`,
      });
      setRefresco((r) => r + 1);
    } catch (e) {
      setAvisoLocal({ tipo: "error", texto: mensajeDe(e) });
    } finally {
      setReintentandoRol(null);
    }
  }

  async function aprobarAvisos(resp: Responsable) {
    setAvisoLocal(null);
    setAprobandoRol(resp.rol);
    try {
      const datos = await pedir<{ aprobados: number }>(servidor, token, `/api/v1/flujo/responsables/${resp.rol}/aprobar`, {
        method: "POST",
      });
      setAvisoLocal({
        tipo: "ok",
        texto: datos.aprobados > 0 ? `${datos.aprobados} aviso(s) al proveedor aprobados y enviados a la cola.` : "No había avisos pendientes de aprobación.",
      });
      setRefresco((r) => r + 1);
    } catch (e) {
      setAvisoLocal({ tipo: "error", texto: mensajeDe(e) });
    } finally {
      setAprobandoRol(null);
    }
  }

  function abrirConfigCorreo() {
    const correo = snapshot?.correo;
    setMensajeCorreo(null);
    setFormCorreo({
      proveedor: correo?.proveedor || "smtp",
      host: correo?.host || "",
      puerto: String(correo?.puerto || (correo?.seguridad === "starttls" ? 587 : 465)),
      seguridad: correo?.seguridad || "ssl",
      usuario: correo?.usuario || "",
      password: "",
      remitente_nombre: correo?.remitente_nombre || "Auditoría CFDI",
      remitente_email: correo?.remitente_email || "",
      activo: correo?.origen ? correo.activo : true,
      avisos_por_paquete: String(correo?.avisos_por_paquete || 25),
    });
    setModalCorreo(true);
  }

  async function guardarCorreo(evento: FormEvent) {
    evento.preventDefault();
    setGuardandoCorreo(true);
    setMensajeCorreo(null);
    try {
      const paquete = Math.max(1, Math.min(100, Number(formCorreo.avisos_por_paquete) || 25));
      const cuerpoCorreo =
        formCorreo.proveedor === "smtp"
          ? {
              proveedor: "smtp",
              host: formCorreo.host.trim(),
              puerto: Number(formCorreo.puerto),
              seguridad: formCorreo.seguridad,
              usuario: formCorreo.usuario.trim() || null,
              password: formCorreo.password ? formCorreo.password : null,
              remitente_nombre: formCorreo.remitente_nombre.trim() || "Auditoría CFDI",
              remitente_email: formCorreo.remitente_email.trim(),
              activo: formCorreo.activo,
              avisos_por_paquete: paquete,
            }
          : {
              proveedor: formCorreo.proveedor,
              password: formCorreo.password ? formCorreo.password : null,
              remitente_nombre: formCorreo.remitente_nombre.trim() || "Auditoría CFDI",
              remitente_email: formCorreo.remitente_email.trim(),
              activo: formCorreo.activo,
              avisos_por_paquete: paquete,
            };
      const datos = await pedir<{ ok: boolean; correo: CorreoConfig }>(servidor, token, "/api/v1/flujo/correo", {
        method: "PUT",
        body: JSON.stringify(cuerpoCorreo),
      });
      setSnapshot((previo) => (previo ? { ...previo, correo: datos.correo } : previo));
      setFormCorreo((previo) => ({ ...previo, password: "" }));
      setMensajeCorreo({
        tipo: "ok",
        texto: datos.correo.configurado ? "Correo saliente guardado. Ya puedes enviar una prueba a tu correo." : "Correo saliente guardado, pero está inactivo o incompleto.",
      });
      setRefresco((r) => r + 1);
    } catch (e) {
      setMensajeCorreo({ tipo: "error", texto: mensajeDe(e) });
    } finally {
      setGuardandoCorreo(false);
    }
  }

  async function probarCorreo() {
    setProbandoCorreo(true);
    setMensajeCorreo(null);
    try {
      const datos = await pedir<{ ok: boolean; destinatario: string }>(servidor, token, "/api/v1/flujo/correo/probar", {
        method: "POST",
        body: JSON.stringify({ destinatario: emailUsuario }),
      });
      setMensajeCorreo({ tipo: "ok", texto: `Correo de prueba enviado a ${datos.destinatario}. Revisa tu bandeja de entrada y spam.` });
    } catch (e) {
      setMensajeCorreo({ tipo: "error", texto: mensajeDe(e) });
    } finally {
      setProbandoCorreo(false);
    }
  }

  if (!snapshot) {
    return (
      <section className="panel flujo-espera">
        <div className="flujo-espera-icono" aria-hidden="true">
          <svg viewBox="0 0 48 24" fill="none" stroke="currentColor" strokeWidth="1.8">
            <circle cx="8" cy="12" r="4" />
            <circle cx="24" cy="12" r="4" />
            <circle cx="40" cy="12" r="4" />
            <path d="M12 12h8M28 12h8" strokeDasharray="2 3" />
          </svg>
        </div>
        <strong>{cargando ? "Conectando con el flujo en vivo…" : "No se pudo cargar el flujo."}</strong>
        <span>{errorConexion || (cargando ? "En un segundo verás cada factura recorrer sus etapas y sus avisos." : "Pulsa reintentar para volver a consultar el servidor.")}</span>
        {!cargando && (
          <button
            type="button"
            className="boton boton-secundario"
            onClick={() => {
              setCargando(true);
              setRefresco((r) => r + 1);
            }}
          >
            Reintentar
          </button>
        )}
      </section>
    );
  }

  const { resumen, correo } = snapshot;
  const sandboxLocal = Boolean(correo.sandbox_local);
  const proveedorCorreo: ProveedorCorreo = correo.proveedor || "smtp";
  const esCorreoHttps = formCorreo.proveedor !== "smtp";
  const claveGuardada =
    Boolean(correo.password_configurada) && (correo.proveedor || "smtp") === formCorreo.proveedor;
  const destinoSmtpIgual =
    formCorreo.proveedor === "smtp" &&
    correo.proveedor === "smtp" &&
    formCorreo.host.trim().toLowerCase() === correo.host.trim().toLowerCase() &&
    Number(formCorreo.puerto) === correo.puerto &&
    formCorreo.seguridad === correo.seguridad &&
    formCorreo.usuario.trim() === (correo.usuario || "").trim();
  const puertoNumero = Number(formCorreo.puerto);
  const puertoIncompatible =
    formCorreo.proveedor === "smtp" &&
    ((formCorreo.seguridad === "ssl" && puertoNumero !== 465) ||
      (formCorreo.seguridad === "starttls" && puertoNumero !== 587) ||
      (formCorreo.seguridad === "ninguna" && puertoNumero !== 2525));
  const enMarcha = snapshot.trabajos_activos.length > 0 || tokens.some((tk) => !tk.terminal) || resumen.en_proceso > 0;
  const responsablesPorRol = new Map(snapshot.responsables.map((resp) => [resp.rol, resp]));
  const avisosFiltrados = rolFiltro ? snapshot.avisos.filter((aviso) => aviso.rol === rolFiltro) : snapshot.avisos;
  const nombreFiltro = rolFiltro ? responsablesPorRol.get(rolFiltro)?.nombre || rolFiltro : "";
  const buses = snapshot.responsables.reduce(
    (acumulado, resp) => ({
      porEnviar: acumulado.porEnviar + resp.conteos.pendientes,
      porAprobar: acumulado.porAprobar + resp.conteos.por_aprobar,
      conError: acumulado.conError + resp.conteos.fallidos + resp.conteos.omitidos,
    }),
    { porEnviar: 0, porAprobar: 0, conError: 0 },
  );
  const tarjetas = [
    {
      etiqueta: "En proceso",
      valor: resumen.en_proceso,
      detalle: snapshot.trabajos_activos.length > 0 ? `${snapshot.trabajos_activos.length} archivo(s) en cola` : resumen.en_proceso > 0 ? "Recorriendo las etapas" : "Sin facturas en cola",
      tono: "teal",
    },
    { etiqueta: "Listas", valor: resumen.listas, detalle: "Dictamen sin bloqueo", tono: "ok" },
    {
      etiqueta: "Con excepción",
      valor: resumen.excepciones,
      detalle: resumen.errores > 0 ? `${resumen.errores} con error técnico` : resumen.excepciones > 0 ? "Requieren a un responsable" : "Ninguna bloqueada",
      tono: "peligro",
    },
    {
      etiqueta: "Avisos enviados",
      valor: resumen.avisos_enviados,
      detalle: `${resumen.avisos_pendientes} por enviar · ${resumen.avisos_fallidos + resumen.avisos_omitidos} con error`,
      tono: "morado",
    },
  ];
  const nombresActivos = snapshot.trabajos_activos.slice(0, 2).map((trabajo) => trabajo.nombre).join(", ");
  const textoActivos =
    snapshot.trabajos_activos.length > 0
      ? `Procesando ${nombresActivos}${snapshot.trabajos_activos.length > 2 ? ` y ${snapshot.trabajos_activos.length - 2} más` : ""}`
      : "Sin archivos en cola";

  return (
    <div className="flujo-vista">
      {errorConexion && (
        <div className="aviso aviso-error flujo-aviso-local">
          No se pudo actualizar el flujo: {errorConexion} Se muestran los últimos datos recibidos.
        </div>
      )}
      {avisoLocal && (
        <div className={avisoLocal.tipo === "ok" ? "aviso aviso-info flujo-aviso-local" : "aviso aviso-error flujo-aviso-local"} role="status">
          {avisoLocal.texto}
        </div>
      )}

      <section className="flujo-tarjetas" aria-label="Resumen del flujo">
        {tarjetas.map((tarjeta) => (
          <article key={tarjeta.etiqueta} className={`flujo-tarjeta tono-${tarjeta.tono}`}>
            <span className="flujo-tarjeta-etiqueta">{tarjeta.etiqueta}</span>
            <strong className="flujo-tarjeta-valor">{tarjeta.valor}</strong>
            <span className="flujo-tarjeta-detalle">{tarjeta.detalle}</span>
          </article>
        ))}
      </section>

      <section className="panel flujo-mapa-panel">
        <div className="flujo-cab-seccion">
          <div>
            <div className="flujo-cab-titulo">
              <h2>Recorrido en vivo</h2>
              <span className="flujo-live" title="El panel consulta el servidor cada segundo">
                <span className="flujo-pulso" aria-hidden="true" />
                EN VIVO
              </span>
            </div>
            <p>
              Cada ficha es una factura y avanza al ritmo real en que el worker cruza la recepción, la lectura y las seis puertas hasta el dictamen.
            </p>
          </div>
          <div className="flujo-leyenda" aria-label="Leyenda de estados">
            <span><i className="flujo-punto tono-ok" />Pasa</span>
            <span><i className="flujo-punto tono-alerta" />Alerta</span>
            <span><i className="flujo-punto tono-peligro" />Bloqueo o excepción</span>
          </div>
        </div>
        <FlujoMapa conteos={snapshot.etapas} tokens={tokens} activo={enMarcha} />
        <div className="flujo-pie-mapa">
          <span><strong>{textoActivos}</strong></span>
          <span>Última lectura del servidor: {horaLocal(snapshot.servidor_ahora)} · se actualiza cada segundo</span>
        </div>
      </section>

      <section className="panel flujo-responsables-panel">
        <div className="flujo-cab-seccion compacta">
          <div>
            <h2>Responsables</h2>
            <p>
              Auditoría opera el sistema y firma los avisos. Cada hallazgo se dirige al área que puede resolverlo: los avisos se generan solos y el worker los envía por correo.
            </p>
          </div>
        </div>

        <div className={`flujo-correo-barra ${correo.configurado ? "lista" : "pendiente"}`}>
          <div className="flujo-correo-icono" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
              <rect x="3" y="5" width="18" height="14" rx="3" />
              <path d="M4 7l8 6 8-6" />
            </svg>
          </div>
          <div className="flujo-correo-texto">
            <strong>
              {correo.configurado
                ? "Correo saliente listo"
                : correo.origen === "configuracion" && !correo.activo
                  ? "Correo saliente desactivado"
                  : "Correo saliente sin configurar"}
            </strong>
            <span>
              {correo.configurado
                ? proveedorCorreo !== "smtp"
                  ? `${correo.remitente_nombre} <${correo.remitente_email}> · ${nombreProveedor(proveedorCorreo)} (API HTTPS)`
                  : `${correo.remitente_nombre} <${correo.remitente_email}> · ${correo.host}:${correo.puerto} · ${seguridadLegible(correo.seguridad)}${sandboxLocal ? " · sandbox local" : ""}`
                : correo.origen === "configuracion"
                  ? "El correo saliente está desactivado. Los avisos quedan en espera hasta que lo actives."
                  : "El directorio ya está listo, pero los avisos no saldrán hasta configurar y activar un envío SMTP o por API HTTPS (Resend o Brevo)."}
            </span>
          </div>
          <div className="flujo-correo-acciones">
            {buses.porAprobar > 0 && <span className="flujo-badge-espera">{buses.porAprobar} por aprobar</span>}
            {buses.porEnviar > 0 && <span className="flujo-badge-espera">{buses.porEnviar} por enviar</span>}
            {buses.conError > 0 && <span className="flujo-badge-error">{buses.conError} con error</span>}
            {puedeConfigurar && (
              <button type="button" className="boton boton-secundario flujo-boton-chico" onClick={abrirConfigCorreo}>
                {correo.origen ? "Editar correo" : "Configurar correo"}
              </button>
            )}
          </div>
        </div>

        <div className="flujo-responsables-grid">
          {snapshot.responsables.map((resp) => {
            const editando = editandoRol === resp.rol;
            const errores = resp.conteos.fallidos + resp.conteos.omitidos;
            const ejemploBloqueado = resp.es_ejemplo && !sandboxLocal;
            return (
              <article
                key={resp.rol}
                className={`flujo-resp-card rol-${resp.rol}${rolFiltro === resp.rol ? " seleccionado" : ""}${!resp.activo ? " inactivo" : ""}`}
              >
                <div className="flujo-resp-cab">
                  <div className="flujo-resp-avatar" aria-hidden="true">{inicialesArea(resp.nombre)}</div>
                  <div className="flujo-resp-nombre">
                    <strong>{resp.nombre}</strong>
                    <span>{resp.descripcion}</span>
                  </div>
                  <span className={`flujo-chip flujo-chip-${resp.activo ? "ok" : "muted"}`}>{resp.activo ? "Activo" : "Inactivo"}</span>
                </div>

                {editando ? (
                  <form className="flujo-resp-form" onSubmit={(evento) => void guardarResponsable(evento, resp)}>
                    <label>
                      Correo del área
                      <input
                        type="email"
                        value={formEmail}
                        onChange={(evento) => setFormEmail(evento.target.value)}
                        maxLength={254}
                        required
                        autoFocus
                        aria-label={`Correo de ${resp.nombre}`}
                      />
                    </label>
                    <label className="flujo-check">
                      <input type="checkbox" checked={formActivo} onChange={(evento) => setFormActivo(evento.target.checked)} />
                      Recibir avisos
                    </label>
                    <div className="flujo-resp-form-acciones">
                      <button type="submit" className="boton boton-primario flujo-boton-chico" disabled={guardandoRol === resp.rol}>
                        {guardandoRol === resp.rol ? "Guardando…" : "Guardar"}
                      </button>
                      <button type="button" className="boton boton-secundario flujo-boton-chico" onClick={() => setEditandoRol(null)} disabled={guardandoRol === resp.rol}>
                        Cancelar
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    <div className="flujo-resp-correo">
                      <span className="mono" title={resp.email}>{resp.email}</span>
                      {ejemploBloqueado && (
                        <span className="flujo-chip flujo-chip-alerta" title="Las direcciones .example no reciben correo real. Cambia esta dirección por la del área.">
                          Ejemplo
                        </span>
                      )}
                      {resp.es_ejemplo && sandboxLocal && (
                        <span className="flujo-chip flujo-chip-teal" title="El correo saliente apunta al sandbox local; esta dirección de ejemplo se entregará ahí sin salir a internet.">
                          Sandbox
                        </span>
                      )}
                    </div>
                    {ejemploBloqueado && (
                      <p className="flujo-resp-aviso">Dirección de ejemplo: cámbiala por el correo real para que pueda recibir avisos.</p>
                    )}
                    <div className="flujo-resp-conteos">
                      <div>
                        <strong>{resp.conteos.enviados}</strong>
                        <span>Enviados</span>
                      </div>
                      <div className={resp.conteos.pendientes > 0 ? "conteo-espera" : ""}>
                        <strong>{resp.conteos.pendientes}</strong>
                        <span>Por enviar</span>
                      </div>
                      <div className={errores > 0 ? "conteo-error" : ""}>
                        <strong>{errores}</strong>
                        <span>Con error</span>
                      </div>
                    </div>
                    {resp.conteos.por_aprobar > 0 && (
                      <p className="flujo-resp-aviso">Tiene {resp.conteos.por_aprobar} aviso(s) retenidos: requieren tu aprobación antes de salir al proveedor.</p>
                    )}
                    <div className="flujo-resp-acciones">
                      <button type="button" className="flujo-enlace" onClick={() => setRolFiltro(rolFiltro === resp.rol ? "" : resp.rol)}>
                        {rolFiltro === resp.rol ? "Ver todos los avisos" : "Ver sus avisos"}
                      </button>
                      <div className="flujo-resp-botones">
                        {puedeConfigurar && resp.rol === "proveedor" && resp.conteos.por_aprobar > 0 && (
                          <button
                            type="button"
                            className="boton boton-primario flujo-boton-chico"
                            disabled={aprobandoRol === resp.rol || !resp.activo}
                            title="Autorizar el envío de los avisos retenidos al proveedor."
                            onClick={() => void aprobarAvisos(resp)}
                          >
                            {aprobandoRol === resp.rol ? "Aprobando…" : `Aprobar (${resp.conteos.por_aprobar})`}
                          </button>
                        )}
                        {puedeConfigurar && errores > 0 && (
                          <button
                            type="button"
                            className="boton boton-secundario flujo-boton-chico"
                            disabled={reintentandoRol === resp.rol || ejemploBloqueado || !resp.activo}
                            title={
                              ejemploBloqueado
                                ? "Corrige primero la dirección de ejemplo."
                                : !resp.activo
                                  ? "Activa primero el área responsable."
                                  : "Volver a enviar los avisos fallidos u omitidos."
                            }
                            onClick={() => void reintentarAvisos(resp)}
                          >
                            {reintentandoRol === resp.rol ? "Reintentando…" : `Reintentar (${errores})`}
                          </button>
                        )}
                        {puedeConfigurar && (
                          <button type="button" className="boton boton-secundario flujo-boton-chico" onClick={() => iniciarEdicion(resp)}>
                            Editar
                          </button>
                        )}
                      </div>
                    </div>
                  </>
                )}
              </article>
            );
          })}
        </div>
      </section>

      <div className="flujo-inferior">
        <section className="panel flujo-lista-panel">
          <div className="flujo-cab-seccion compacta">
            <div>
              <h2>Facturas recientes</h2>
              <p>Último estado real de cada factura procesada. Toca una para abrir su detalle.</p>
            </div>
          </div>
          {snapshot.facturas.length === 0 ? (
            <div className="vacio">
              <strong>Aún no hay facturas en el flujo.</strong>
              <span>Sube un XML o ZIP desde «Cargar archivo» y aquí verás su recorrido y sus avisos.</span>
            </div>
          ) : (
            <div className="flujo-facturas">
              {snapshot.facturas.slice(0, 16).map((factura) => {
                const estado = estadoFactura(factura);
                return (
                  <button
                    type="button"
                    key={factura.uuid_cfdi}
                    className="flujo-factura-fila"
                    onClick={() => alAbrirFactura?.(factura.uuid_cfdi)}
                    title="Abrir el detalle de la factura"
                  >
                    <div className="flujo-factura-principal">
                      <strong>{factura.nombre_emisor || factura.rfc_emisor || "Factura"}</strong>
                      <span>
                        <span className="mono">{factura.uuid_cfdi.slice(0, 8)}…</span> · {montoCorto(factura.total, factura.moneda)} · {horaLocal(factura.actualizado_en)}
                      </span>
                    </div>
                    <div className="flujo-factura-etapa">
                      <span className={`flujo-chip flujo-chip-${estado.tono}`}>{estado.etiqueta}</span>
                      <small>{nombreEtapa(factura.etapa)}</small>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        <section className="panel flujo-lista-panel">
          <div className="flujo-cab-seccion compacta">
            <div>
              <h2>Avisos a responsables</h2>
              <p>
                {rolFiltro
                  ? `Mostrando avisos de ${nombreFiltro}.`
                  : "Cada aviso lo firma Auditoría y se dirige al área que puede resolver el hallazgo."}
              </p>
            </div>
            {rolFiltro && (
              <button type="button" className="boton boton-secundario flujo-boton-chico" onClick={() => setRolFiltro("")}>
                Ver todos
              </button>
            )}
          </div>
          {avisosFiltrados.length === 0 ? (
            <div className="vacio">
              <strong>Sin avisos {rolFiltro ? `para ${nombreFiltro}` : "todavía"}.</strong>
              <span>Cuando una factura tenga un hallazgo o una alerta, verás aquí el correo dirigido a su responsable.</span>
            </div>
          ) : (
            <div className="flujo-avisos">
              {avisosFiltrados.slice(0, 30).map((aviso) => {
                const estado = estadoAviso(aviso);
                const destino = responsablesPorRol.get(aviso.rol);
                return (
                  <article key={aviso.id} className="flujo-aviso-card">
                    <div className="flujo-aviso-cab">
                      <div className="flujo-aviso-para">
                        <strong>{destino?.nombre || aviso.rol}</strong>
                        <span className="mono">{aviso.destinatario}</span>
                      </div>
                      <span className={`flujo-chip flujo-chip-${estado.tono}`}>{estado.etiqueta}</span>
                    </div>
                    <div className="flujo-aviso-motivo">
                      {(aviso.hallazgos || []).slice(0, 4).map((hallazgo, indice) => (
                        <span key={`${hallazgo.codigo}-${indice}`} className={`flujo-codigo gravedad-${hallazgo.gravedad}`}>
                          {hallazgo.codigo}
                        </span>
                      ))}
                      {(aviso.hallazgos || []).length > 4 && <span className="flujo-codigo">+{aviso.hallazgos.length - 4}</span>}
                    </div>
                    <p className="flujo-aviso-asunto">{aviso.asunto}</p>
                    <p className="flujo-aviso-detalle">{estado.detalle}</p>
                    <div className="flujo-aviso-pie">
                      <span>
                        <span className="mono">{aviso.uuid_cfdi.slice(0, 8)}…</span> · {aviso.nombre_emisor || "Factura"} · {horaLocal(aviso.creado_en)}
                      </span>
                      {aviso.enviado_en && <span>Entregado {horaLocal(aviso.enviado_en)}</span>}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {modalCorreo && (
        <div
          className="flujo-modal-fondo"
          role="dialog"
          aria-modal="true"
          aria-labelledby="flujo-correo-titulo"
          onClick={() => {
            if (!guardandoCorreo) setModalCorreo(false);
          }}
        >
          <div className="flujo-modal" onClick={(evento) => evento.stopPropagation()}>
            <div className="flujo-modal-cab">
              <div>
                <h2 id="flujo-correo-titulo">Correo saliente</h2>
                <p>Cuenta SMTP o proveedor con API HTTPS (Resend o Brevo) desde la que Auditoría enviará los avisos a los responsables.</p>
              </div>
              <button type="button" className="flujo-modal-cerrar" onClick={() => setModalCorreo(false)} aria-label="Cerrar configuración de correo" disabled={guardandoCorreo}>
                ×
              </button>
            </div>
            <form className="flujo-correo-form" onSubmit={(evento) => void guardarCorreo(evento)}>
              <div className="flujo-form-grid">
                <label className="flujo-ancho">
                  Proveedor de envío
                  <select
                    value={formCorreo.proveedor}
                    onChange={(evento) => {
                      const proveedor = evento.target.value as ProveedorCorreo;
                      setFormCorreo({ ...formCorreo, proveedor, password: "" });
                    }}
                  >
                    <option value="smtp">SMTP (servidor de correo)</option>
                    <option value="resend">Resend (API HTTPS · funciona en Render gratis)</option>
                    <option value="brevo">Brevo (API HTTPS · funciona en Render gratis)</option>
                  </select>
                </label>
                {esCorreoHttps ? (
                  <label className="flujo-ancho">
                    {`Clave API de ${nombreProveedor(formCorreo.proveedor)}`}
                    <input
                      type="password"
                      value={formCorreo.password}
                      onChange={(evento) => setFormCorreo({ ...formCorreo, password: evento.target.value })}
                      placeholder={
                        claveGuardada
                          ? "Guardada · deja vacío para conservar"
                          : formCorreo.proveedor === "resend"
                            ? "re_..."
                            : "xkeysib-..."
                      }
                      maxLength={500}
                      autoComplete="new-password"
                      required={!claveGuardada}
                    />
                  </label>
                ) : (
                  <>
                    <label>
                      Servidor SMTP
                      <input
                        value={formCorreo.host}
                        onChange={(evento) => setFormCorreo({ ...formCorreo, host: evento.target.value })}
                        placeholder="smtp.gmail.com"
                        maxLength={255}
                        required
                      />
                    </label>
                    <label>
                      Puerto
                      <input
                        type="number"
                        min={1}
                        max={65535}
                        value={formCorreo.puerto}
                        onChange={(evento) => setFormCorreo({ ...formCorreo, puerto: evento.target.value })}
                        required
                      />
                    </label>
                    <label>
                      Seguridad
                      <select
                        value={formCorreo.seguridad}
                        onChange={(evento) => setFormCorreo({ ...formCorreo, seguridad: evento.target.value as FormCorreo["seguridad"] })}
                      >
                        <option value="ssl">SSL/TLS (normalmente puerto 465)</option>
                        <option value="starttls">STARTTLS (normalmente puerto 587)</option>
                        <option value="ninguna">Sin cifrado (solo local)</option>
                      </select>
                      {puertoIncompatible && (
                        <span className="flujo-resp-aviso" role="status">
                          El puerto {formCorreo.puerto || "?"} no es el habitual para {seguridadLegible(formCorreo.seguridad)}. Verifica que coincida con tu proveedor.
                        </span>
                      )}
                    </label>
                    <label>
                      Usuario
                      <input
                        value={formCorreo.usuario}
                        onChange={(evento) => setFormCorreo({ ...formCorreo, usuario: evento.target.value })}
                        placeholder="auditoria@tuempresa.mx"
                        maxLength={254}
                        autoComplete="off"
                      />
                    </label>
                    <label>
                      Contraseña
                      <input
                        type="password"
                        value={formCorreo.password}
                        onChange={(evento) => setFormCorreo({ ...formCorreo, password: evento.target.value })}
                        placeholder={correo.password_configurada && destinoSmtpIgual ? "Guardada · deja vacío para conservar" : "Contraseña o contraseña de aplicación"}
                        maxLength={500}
                        autoComplete="new-password"
                      />
                    </label>
                  </>
                )}
                <label>
                  Nombre del remitente
                  <input
                    value={formCorreo.remitente_nombre}
                    onChange={(evento) => setFormCorreo({ ...formCorreo, remitente_nombre: evento.target.value })}
                    placeholder="Auditoría CFDI"
                    maxLength={120}
                  />
                </label>
                <label className="flujo-ancho">
                  Correo remitente
                  <input
                    type="email"
                    value={formCorreo.remitente_email}
                    onChange={(evento) => setFormCorreo({ ...formCorreo, remitente_email: evento.target.value })}
                    placeholder="auditoria@tuempresa.mx"
                    maxLength={254}
                    required
                  />
                </label>
                <label>
                  Avisos por correo (paquete)
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={formCorreo.avisos_por_paquete}
                    onChange={(evento) => setFormCorreo({ ...formCorreo, avisos_por_paquete: evento.target.value })}
                    required
                  />
                </label>
              </div>
              <label className="flujo-check">
                <input type="checkbox" checked={formCorreo.activo} onChange={(evento) => setFormCorreo({ ...formCorreo, activo: evento.target.checked })} />
                Activo: enviar avisos con esta cuenta
              </label>
              <p className="flujo-modal-nota">
                Los avisos de cada responsable se agrupan en paquetes de hasta {formCorreo.avisos_por_paquete || "25"} y se envían en un solo correo con una tabla por paquete.
                {" "}
                {esCorreoHttps ? (
                  <>
                    La clave API se guarda cifrada en el servidor y nunca se muestra. El envío sale por HTTPS al puerto 443,
                    así que funciona en Render plan gratuito. El correo remitente debe estar verificado en{" "}
                    {nombreProveedor(formCorreo.proveedor)}: con dominio propio puedes usar cualquier dirección de ese dominio;
                    en Resend sin dominio verificado solo se envía desde onboarding@resend.dev a la cuenta dueña, y en Brevo
                    debes verificar el remitente.
                    {claveGuardada ? " Ya hay una clave guardada para este proveedor: si dejas el campo vacío, se conserva." : ""}
                  </>
                ) : (
                  <>
                    La contraseña se guarda cifrada en el servidor y nunca se muestra. Con Gmail usa una contraseña de aplicación, no tu contraseña normal.
                    {" "}Si el servidor es local (127.0.0.1 o localhost), puedes usar las direcciones de ejemplo del sandbox sin salir a internet.
                    {correo.password_configurada
                      ? destinoSmtpIgual
                        ? " Ya hay una contraseña guardada: si dejas el campo vacío, se conserva."
                        : " Si cambias servidor, puerto, seguridad o usuario, vuelve a escribir la contraseña."
                      : ""}
                  </>
                )}
              </p>
              {mensajeCorreo && (
                <div className={mensajeCorreo.tipo === "ok" ? "aviso aviso-info" : "aviso aviso-error"} role="status">
                  {mensajeCorreo.texto}
                </div>
              )}
              <div className="flujo-modal-acciones">
                <button
                  type="button"
                  className="boton boton-secundario"
                  onClick={() => void probarCorreo()}
                  disabled={probandoCorreo || !correo.configurado}
                  title={correo.configurado ? "Enviar un correo de prueba a tu propia cuenta" : "Guarda y activa el correo primero"}
                >
                  {probandoCorreo ? "Enviando prueba…" : `Enviar prueba a ${emailUsuario}`}
                </button>
                <div className="flujo-modal-derecha">
                  <button type="button" className="boton boton-secundario" onClick={() => setModalCorreo(false)} disabled={guardandoCorreo}>
                    Cerrar
                  </button>
                  <button type="submit" className="boton boton-primario" disabled={guardandoCorreo}>
                    {guardandoCorreo ? "Guardando…" : "Guardar correo"}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
