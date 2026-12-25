import { FormEvent, Fragment, ReactElement, useEffect, useState } from "react";
import {
  Config,
  DetalleFactura,
  Empresa,
  ErrorApi,
  Excepcion,
  Factura,
  Recordado,
  Trabajo,
  Usuario,
  fechaCorta,
  fechaHora,
  guardarConfig,
  leerConfig,
  pedir,
} from "./api";
import { claseEstado, mensajeDe } from "./comun";
import SatVista from "./SatVista";
import IvaVista from "./IvaVista";
import IvaContabilidadVista from "./IvaContabilidadVista";
import BancoVista from "./BancoVista";
import BancoContabilidadVista from "./BancoContabilidadVista";
import ContabilidadVista from "./ContabilidadVista";
import VerdadVista from "./VerdadVista";
import PuenteVista from "./PuenteVista";
import FlujoVista from "./FlujoVista";
import CorreoEntranteVista from "./CorreoEntranteVista";
import WebhooksVista from "./WebhooksVista";
import MonitoreoVista from "./MonitoreoVista";
import ControlManualVista from "./ControlManualVista";
import AnalisisVista from "./AnalisisVista";
import OtaActualizacion from "./OtaActualizacion";
import { ES_AUDITORIA, MARCA } from "./producto";

type Vista = "facturas" | "flujo" | "excepciones" | "carga" | "sat" | "iva" | "banco" | "contabilidad" | "verdad" | "puente" | "correo" | "webhooks" | "monitoreo" | "control" | "analisis";

const VISTA_INICIAL: Vista = ES_AUDITORIA ? "facturas" : "contabilidad";
const SERVIDOR_INICIAL = MARCA.servidorLocal;

const ICONOS_NAV: Record<Vista, ReactElement> = {
  facturas: (
    <>
      <path d="M7 3h7l4 4v14H7z" />
      <path d="M14 3v4h4" />
      <path d="M9.5 12h5M9.5 16h5" />
    </>
  ),
  flujo: (
    <>
      <circle cx="5" cy="12" r="2.2" />
      <circle cx="12" cy="6" r="2.2" />
      <circle cx="12" cy="18" r="2.2" />
      <circle cx="19" cy="12" r="2.2" />
      <path d="M7.1 11.1l2.8-3.2M7.1 12.9l2.8 3.2M14.1 7.2l2.8 3.7M14.1 16.8l2.8-3.7" />
    </>
  ),
  excepciones: (
    <>
      <path d="M12 4l9 16H3z" />
      <path d="M12 10v4" />
      <circle cx="12" cy="17" r=".8" fill="currentColor" stroke="none" />
    </>
  ),
  carga: (
    <>
      <path d="M12 16V5" />
      <path d="M8 9l4-4 4 4" />
      <path d="M4 16v3h16v-3" />
    </>
  ),
  sat: (
    <>
      <path d="M4 21h16" />
      <path d="M5 10h14" />
      <path d="M6 10V7l6-3 6 3v3" />
      <path d="M8 10v8M12 10v8M16 10v8" />
    </>
  ),
  iva: (
    <>
      <path d="M6 18L18 6" />
      <circle cx="7.5" cy="7.5" r="2.5" />
      <circle cx="16.5" cy="16.5" r="2.5" />
    </>
  ),
  banco: (
    <>
      <path d="M3 10l9-5 9 5" />
      <path d="M5 10v8M9.5 10v8M14.5 10v8M19 10v8" />
      <path d="M3 20h18" />
    </>
  ),
  contabilidad: (
    <>
      <path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z" />
      <path d="M5 17a3 3 0 0 1 3-3h11" />
      <path d="M9 8h6M9 11h4" />
    </>
  ),
  verdad: (
    <>
      <path d="M12 3l8 3v6c0 4.5-3.2 7.6-8 9-4.8-1.4-8-4.5-8-9V6z" />
      <path d="M8.5 12.2l2.4 2.4 4.6-4.8" />
    </>
  ),
  correo: (
    <>
      <path d="M4 6h16v12H4z" />
      <path d="M4 7l8 6 8-6" />
    </>
  ),
  webhooks: (
    <>
      <circle cx="12" cy="12" r="2" />
      <path d="M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6" />
      <path d="M5.3 5.3a9.5 9.5 0 0 0 0 13.4M18.7 5.3a9.5 9.5 0 0 1 0 13.4" />
    </>
  ),
  monitoreo: (
    <>
      <rect x="3" y="4" width="18" height="13" rx="2" />
      <path d="M6 12l2.5-3 2.5 4 2.5-2.5L16 13" />
      <path d="M8 21h8M12 17v4" />
    </>
  ),
  control: (
    <>
      <path d="M4 7h10M18 7h2M4 17h2M10 17h10" />
      <circle cx="16" cy="7" r="2.2" />
      <circle cx="8" cy="17" r="2.2" />
      <path d="M4 12h16" />
    </>
  ),
  analisis: (
    <>
      <path d="M4 20V4" />
      <path d="M4 20h16" />
      <path d="M8 16v-4M12 16V8M16 16v-6M20 16V6" />
    </>
  ),
  puente: (
    <>
      <circle cx="6" cy="12" r="2.5" />
      <circle cx="18" cy="12" r="2.5" />
      <path d="M8.5 12h7" />
      <path d="M11.5 9.5L14 12l-2.5 2.5" />
    </>
  ),
};

function IconoNav({ vista }: { vista: Vista }) {
  return (
    <svg
      className="nav-icono"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {ICONOS_NAV[vista]}
    </svg>
  );
}

function iniciales(nombre: string): string {
  const partes = (nombre || "").trim().split(/\s+/).filter(Boolean);
  if (partes.length === 0) return "AC";
  return partes.slice(0, 2).map((parte) => parte[0]?.toUpperCase() || "").join("");
}

function Importe({ valor, moneda }: { valor: string; moneda: string }) {
  return (
    <span className="importe">
      <small>{moneda}</small> {valor}
    </span>
  );
}

type EstadoRecordado = {
  recordado: {
    id: string;
    nombre_equipo: string;
    servicio: string;
    expira_en: string;
    cuenta: { nombre: string; email: string };
  };
  tiene_pc: boolean;
  tiene_movil: boolean;
  passkeys_pc: number;
  passkeys_movil: number;
  moviles: string[];
};

type SolicitudRecordado = {
  solicitud_id: string;
  codigo: string;
  secreto: string;
  metodo: "pc" | "movil";
  expira_en: string;
  url_pc: string | null;
  url_movil: string | null;
  qr_svg: string | null;
  nombre_equipo: string;
  servicio: string;
  cuenta: { nombre: string; email: string };
};

type AccesoEmpresa = { empresa: Empresa; rol: string; servicio: string };

type MfaAlta = { secreto: string; otpauth: string; qr_svg: string };

type SolicitudMovilLogin = {
  codigo: string;
  secreto: string;
  url_movil: string;
  qr_svg: string | null;
  expira_en: string;
};

type SegundoFactorPendiente = {
  limpio: string;
  token: string;
  nombre: string;
  email: string;
  mfa?: MfaAlta;
};

type PasoRegistro = {
  recordado: Recordado;
  limpio: string;
  tokenBase: string;
  accesos: AccesoEmpresa[];
  tiene_pc: boolean;
  tiene_movil: boolean;
  codigo?: string;
  secreto?: string;
  url?: string;
  passkeyLista?: boolean;
  esperando?: boolean;
  error?: string;
};

function nombreDeEsteEquipo(): string {
  const plataforma = navigator.platform || "";
  if (/Win/i.test(plataforma)) return "PC con Windows";
  if (/Mac/i.test(plataforma)) return "Mac";
  if (/Linux/i.test(plataforma)) return "PC con Linux";
  return "Este equipo";
}

// Para pasos que el usuario no puede reintentar a mano con comodidad: si la
// red falla antes de llegar al servidor, se intenta de nuevo con una pausa corta.
async function pedirConReintento<T>(
  servidor: string,
  token: string | null,
  ruta: string,
  opciones: RequestInit = {},
  intentos = 3,
): Promise<T> {
  let ultimoError: unknown;
  for (let intento = 0; intento < intentos; intento += 1) {
    try {
      return await pedir<T>(servidor, token, ruta, opciones);
    } catch (e) {
      ultimoError = e;
      const sinRed = e instanceof ErrorApi && e.status === 0;
      if (!sinRed || intento === intentos - 1) throw e;
      await new Promise((resolver) => window.setTimeout(resolver, 1200 * (intento + 1)));
    }
  }
  throw ultimoError;
}

function Login({
  config,
  alEntrar,
  alOlvidarRecordado,
}: {
  config: Config;
  alEntrar: (
    servidor: string,
    sesion: { token: string; usuario: Usuario; empresa: Empresa },
    email: string,
    opciones: { recordado: Recordado | null },
  ) => Promise<void>;
  alOlvidarRecordado: () => Promise<void>;
}) {
  const [servidor, setServidor] = useState(config.servidor || SERVIDOR_INICIAL);
  const [email, setEmail] = useState(config.conexiones[0]?.email || config.recordado?.email || "");
  const [password, setPassword] = useState("");
  const [codigo, setCodigo] = useState("");
  const [recordar, setRecordar] = useState(false);
  const [accesos, setAccesos] = useState<AccesoEmpresa[]>([]);
  const [cuentaToken, setCuentaToken] = useState<string | null>(null);
  const [cuentaNombre, setCuentaNombre] = useState("");
  const [recordadoDestino, setRecordadoDestino] = useState<Recordado | null>(null);
  const [pasoRegistro, setPasoRegistro] = useState<PasoRegistro | null>(null);
  const [segundoFactor, setSegundoFactor] = useState<SegundoFactorPendiente | null>(null);
  const [movilSolicitud, setMovilSolicitud] = useState<SolicitudMovilLogin | null>(null);
  const [movilContexto, setMovilContexto] = useState<{
    limpio: string;
    nombre: string;
    email: string;
    origen: "login" | "alta";
  } | null>(null);
  const [movilEsperando, setMovilEsperando] = useState(false);
  const [movilRecordado, setMovilRecordado] = useState<Recordado | null>(null);
  const [movilAviso, setMovilAviso] = useState("");
  const [error, setError] = useState("");
  const [cargando, setCargando] = useState(false);
  const [recEstado, setRecEstado] = useState<EstadoRecordado | null>(null);
  const [recCargando, setRecCargando] = useState(false);
  const [recError, setRecError] = useState("");
  const [recSolicitud, setRecSolicitud] = useState<SolicitudRecordado | null>(null);
  const [recEsperando, setRecEsperando] = useState(false);

  useEffect(() => {
    setServidor(config.servidor || SERVIDOR_INICIAL);
  }, [config.servidor]);

  useEffect(() => {
    let activo = true;
    async function cargar() {
      if (!config.recordado) {
        setRecEstado(null);
        setRecSolicitud(null);
        setRecCargando(false);
        return;
      }
      setRecCargando(true);
      setRecError("");
      setRecSolicitud(null);
      const base = (config.recordado.servidor || config.servidor || SERVIDOR_INICIAL).trim().replace(/\/+$/, "");
      try {
        const datos = await pedir<EstadoRecordado>(base, null, "/api/v1/cuenta/escritorio/recordar/estado", {
          method: "POST",
          body: JSON.stringify({ token: config.recordado.token }),
        });
        if (!activo) return;
        setRecEstado(datos);
        setEmail(datos.recordado.cuenta.email);
      } catch (e) {
        if (!activo) return;
        const mensaje = mensajeDe(e);
        await alOlvidarRecordado();
        if (activo) {
          setError(/expirada|encontrada|recordada/i.test(mensaje) ? "La sesión recordada expiró o se revocó. Entra con tu contraseña." : mensaje);
        }
      } finally {
        if (activo) setRecCargando(false);
      }
    }
    cargar();
    return () => {
      activo = false;
    };
  }, [config.recordado?.token]);

  useEffect(() => {
    if (!recSolicitud || !config.recordado) return;
    let activo = true;
    let timer = 0;
    const base = (config.recordado.servidor || config.servidor || SERVIDOR_INICIAL).trim().replace(/\/+$/, "");
    async function consultar() {
      try {
        const r = await pedir<{ estado: string; token?: string; cuenta?: { nombre: string; email: string } }>(
          base,
          null,
          `/api/v1/cuenta/escritorio/solicitudes/${encodeURIComponent(recSolicitud!.codigo)}/resultado`,
          { method: "POST", body: JSON.stringify({ secreto: recSolicitud!.secreto }) },
        );
        if (!activo) return;
        if (r.estado === "aprobado" && r.token) {
          setCargando(true);
          try {
            const acc = await pedir<{ accesos: AccesoEmpresa[] }>(base, r.token, "/api/v1/cuenta/accesos");
            if (!activo) return;
            const rec = config.recordado;
            if (!rec) throw new Error("La sesión recordada cambió. Intenta de nuevo.");
            await continuarConAccesos(base, r.token, r.cuenta?.nombre || rec.nombre, acc.accesos, rec);
            if (activo) {
              setRecSolicitud(null);
              setRecEsperando(false);
            }
          } catch (e) {
            if (activo) {
              setRecSolicitud(null);
              setRecEsperando(false);
              setRecError(mensajeDe(e));
            }
          } finally {
            if (activo) setCargando(false);
          }
          return;
        }
        if (r.estado === "expirado") {
          setRecSolicitud(null);
          setRecEsperando(false);
          setRecError("La solicitud venció. Genera una nueva.");
          return;
        }
        timer = window.setTimeout(consultar, 1500);
      } catch (e) {
        if (!activo) return;
        setRecSolicitud(null);
        setRecEsperando(false);
        setRecError(mensajeDe(e));
      }
    }
    timer = window.setTimeout(consultar, 900);
    return () => {
      activo = false;
      window.clearTimeout(timer);
    };
  }, [recSolicitud?.codigo, recSolicitud?.secreto, config.recordado?.token]);

  useEffect(() => {
    if (!pasoRegistro || !pasoRegistro.codigo || !pasoRegistro.secreto || pasoRegistro.passkeyLista) return;
    let activo = true;
    let timer = 0;
    const p = pasoRegistro;
    async function consultar() {
      try {
        const r = await pedir<{ estado: string }>(
          p.limpio,
          null,
          `/api/v1/cuenta/escritorio/solicitudes/${encodeURIComponent(p.codigo!)}/resultado`,
          { method: "POST", body: JSON.stringify({ secreto: p.secreto }) },
        );
        if (!activo) return;
        if (r.estado === "aprobado") {
          setPasoRegistro((prev) => (prev ? { ...prev, passkeyLista: true, esperando: false, error: "" } : prev));
          return;
        }
        if (r.estado === "expirado") {
          setPasoRegistro((prev) =>
            prev ? { ...prev, esperando: false, error: "La ventana venció. Genera otra passkey o continúa." } : prev,
          );
          return;
        }
        timer = window.setTimeout(consultar, 1500);
      } catch (e) {
        if (activo) {
          setPasoRegistro((prev) => (prev ? { ...prev, esperando: false, error: mensajeDe(e) } : prev));
        }
      }
    }
    timer = window.setTimeout(consultar, 1100);
    return () => {
      activo = false;
      window.clearTimeout(timer);
    };
  }, [pasoRegistro?.codigo, pasoRegistro?.secreto, pasoRegistro?.passkeyLista]);

  useEffect(() => {
    if (!movilSolicitud || !movilContexto) return;
    let activo = true;
    let timer = 0;
    const ctx = movilContexto;
    const sol = movilSolicitud;
    const rec = movilRecordado;
    function limpiarMovil() {
      setMovilSolicitud(null);
      setMovilContexto(null);
      setMovilEsperando(false);
      setMovilRecordado(null);
      setMovilAviso("");
    }
    async function consultar() {
      try {
        const r = await pedir<{ estado: string; token?: string; cuenta?: { nombre: string; email: string } }>(
          ctx.limpio,
          null,
          `/api/v1/cuenta/escritorio/solicitudes/${encodeURIComponent(sol.codigo)}/resultado`,
          { method: "POST", body: JSON.stringify({ secreto: sol.secreto }) },
        );
        if (!activo) return;
        if (r.estado === "aprobado" && r.token) {
          setCargando(true);
          try {
            const acc = await pedir<{ accesos: AccesoEmpresa[] }>(ctx.limpio, r.token, "/api/v1/cuenta/accesos");
            if (!activo) return;
            limpiarMovil();
            setSegundoFactor(null);
            if (!acc.accesos.length) {
              setError(
                "Tu cuenta base existe, pero este servicio todavía no tiene una empresa con la operación activa. Soporte técnico debe instalar el servicio (rol Dev), registrar tu empresa y subir tus datos fiscales.",
              );
              return;
            }
            // Autorizar con el móvil siempre deja recordada la sesión: es lo que
            // permite volver a pedir la passkey del dispositivo en la próxima apertura.
            await continuarConAccesos(ctx.limpio, r.token, r.cuenta?.nombre || ctx.nombre, acc.accesos, rec);
          } catch (e) {
            if (activo) {
              limpiarMovil();
              setError(mensajeDe(e));
            }
          } finally {
            if (activo) setCargando(false);
          }
          return;
        }
        if (r.estado === "expirado") {
          limpiarMovil();
          setError("La solicitud venció. Genera una nueva.");
          return;
        }
        setMovilAviso("");
        timer = window.setTimeout(consultar, 1500);
      } catch (e) {
        if (!activo) return;
        // Un tropiezo momentáneo de red no cancela la solicitud: se sigue
        // consultando hasta que el móvil apruebe o venza el tiempo.
        if (e instanceof ErrorApi && e.status === 0) {
          setMovilAviso("Se perdió la conexión. Reintentando…");
          timer = window.setTimeout(consultar, 2500);
          return;
        }
        limpiarMovil();
        setError(mensajeDe(e));
      }
    }
    timer = window.setTimeout(consultar, 1200);
    return () => {
      activo = false;
      window.clearTimeout(timer);
    };
  }, [movilSolicitud?.codigo, movilSolicitud?.secreto, movilContexto?.limpio, movilRecordado]);

  async function abrirVentanaPasskey(url: string) {
    if (window.escritorio?.abrirPasskey) {
      const r = await window.escritorio.abrirPasskey(url);
      if (!r.ok) throw new Error(r.error || "No se pudo abrir la ventana de passkey.");
      return;
    }
    window.open(url, "_blank", "width=540,height=760");
  }

  async function abrirEnNavegador(url: string) {
    if (window.escritorio?.abrirNavegador) {
      const r = await window.escritorio.abrirNavegador(url);
      if (!r.ok) throw new Error(r.error || "No se pudo abrir el navegador.");
      return;
    }
    window.open(url, "_blank", "width=540,height=760");
  }

  async function canjear(limpio: string, tokenCuenta: string, rfc: string, recordadoNuevo: Recordado | null) {
    const s = await pedir<{ token: string; usuario: Usuario; empresa: Empresa }>(limpio, tokenCuenta, "/api/v1/cuenta/acceso", {
      method: "POST",
      body: JSON.stringify({ empresa: rfc }),
    });
    setPassword("");
    setCodigo("");
    setAccesos([]);
    setCuentaToken(null);
    setRecordadoDestino(null);
    setPasoRegistro(null);
    await alEntrar(limpio, s, email.trim().toLowerCase(), { recordado: recordadoNuevo });
  }

  async function continuarConAccesos(
    limpio: string,
    tokenBase: string,
    nombreCuenta: string,
    listaAccesos: AccesoEmpresa[],
    recordadoNuevo: Recordado | null,
  ) {
    setCuentaNombre(nombreCuenta);
    if (!listaAccesos.length) {
      throw new Error(
        "Tu cuenta base existe, pero este servicio todavía no tiene una empresa con la operación activa. Soporte técnico debe instalar el servicio (rol Dev), registrar tu empresa y subir tus datos fiscales.",
      );
    }
    if (listaAccesos.length === 1) {
      await canjear(limpio, tokenBase, listaAccesos[0].empresa.rfc, recordadoNuevo);
      return;
    }
    setCuentaToken(tokenBase);
    setAccesos(listaAccesos);
    setRecordadoDestino(recordadoNuevo);
    setPassword("");
    setCodigo("");
    setPasoRegistro(null);
  }

  async function completarInicioCuenta(limpio: string, token: string, nombre: string, quiereRecordar: boolean) {
    setCuentaNombre(nombre);
    let respuestaAccesos: { accesos: AccesoEmpresa[] };
    try {
      respuestaAccesos = await pedir<{ accesos: AccesoEmpresa[] }>(limpio, token, "/api/v1/cuenta/accesos");
    } catch (e) {
      if (e instanceof ErrorApi && e.status === 403 && /segundo factor|Activa MFA/i.test(e.message)) {
        setSegundoFactor({ limpio, token, nombre, email: email.trim().toLowerCase() });
        setMovilSolicitud(null);
        setMovilContexto(null);
        setMovilEsperando(false);
        setMovilRecordado(null);
        setMovilAviso("");
        setPassword("");
        setCodigo("");
        setError("");
        return;
      }
      throw e;
    }
    const accesosCuenta = respuestaAccesos.accesos;
    if (!accesosCuenta.length) {
      setError(
        "Tu cuenta base existe, pero este servicio todavía no tiene una empresa con la operación activa. Soporte técnico debe instalar el servicio (rol Dev), registrar tu empresa y subir tus datos fiscales.",
      );
      return;
    }
    if (quiereRecordar) {
      const recData = await pedir<{
        id: string;
        token: string;
        nombre_equipo: string;
        servicio: string;
        expira_en: string;
        cuenta: { nombre: string; email: string };
        tiene_pc: boolean;
        tiene_movil: boolean;
      }>(limpio, token, "/api/v1/cuenta/escritorio/recordar", {
        method: "POST",
        body: JSON.stringify({ nombre_equipo: nombreDeEsteEquipo(), plataforma: navigator.platform || null }),
      });
      const rec: Recordado = {
        id: recData.id,
        token: recData.token,
        nombre_equipo: recData.nombre_equipo,
        servicio: recData.servicio,
        email: recData.cuenta.email,
        nombre: recData.cuenta.nombre,
        servidor: limpio,
        expira_en: recData.expira_en,
      };
      setPasoRegistro({
        recordado: rec,
        limpio,
        tokenBase: token,
        accesos: accesosCuenta,
        tiene_pc: recData.tiene_pc,
        tiene_movil: recData.tiene_movil,
      });
      setPassword("");
      setCodigo("");
      return;
    }
    await continuarConAccesos(limpio, token, nombre, accesosCuenta, null);
  }

  async function iniciarMfaPendiente() {
    const p = segundoFactor;
    if (!p) return;
    setError("");
    setMovilSolicitud(null);
    setMovilContexto(null);
    setMovilEsperando(false);
    setMovilRecordado(null);
    setMovilAviso("");
    setCargando(true);
    try {
      const mfa = await pedirConReintento<MfaAlta>(p.limpio, p.token, "/api/v1/cuenta/mfa/iniciar", { method: "POST" });
      setSegundoFactor({ ...p, mfa });
      setCodigo("");
    } catch (e) {
      if (e instanceof ErrorApi && e.status === 409) {
        setError(
          "Tu cuenta ya tiene MFA activo. Pulsa «Volver al inicio de sesión» y entra con tu contraseña y el código de 6 dígitos de tu app autenticadora, o pide la passkey a tu móvil de confianza.",
        );
      } else {
        setError(mensajeDe(e));
      }
    } finally {
      setCargando(false);
    }
  }

  type RespuestaSolicitudMovil = {
    codigo: string;
    secreto: string;
    url_movil: string;
    qr_svg: string | null;
    expira_en: string;
    cuenta?: { nombre: string; email: string } | null;
    recordado?: { id: string; token: string; nombre_equipo: string; servicio: string; expira_en: string } | null;
  };

  function armarRecordadoMovil(
    r: RespuestaSolicitudMovil,
    limpio: string,
    correo: string,
    nombre: string,
  ): Recordado | null {
    if (!r.recordado) return null;
    return {
      id: r.recordado.id,
      token: r.recordado.token,
      nombre_equipo: r.recordado.nombre_equipo,
      servicio: r.recordado.servicio,
      email: r.cuenta?.email || correo,
      nombre: r.cuenta?.nombre || nombre,
      servidor: limpio,
      expira_en: r.recordado.expira_en,
    };
  }

  function mostrarSolicitudMovil(
    r: RespuestaSolicitudMovil,
    ctx: { limpio: string; nombre: string; email: string; origen: "login" | "alta" },
    rec: Recordado | null,
  ) {
    setMovilRecordado(rec);
    setMovilContexto(ctx);
    setMovilAviso("");
    setMovilSolicitud({
      codigo: r.codigo,
      secreto: r.secreto,
      url_movil: r.url_movil,
      qr_svg: r.qr_svg,
      expira_en: r.expira_en,
    });
    setMovilEsperando(true);
  }

  async function iniciarAutorizacionMovil() {
    const p = segundoFactor;
    if (!p) return;
    setError("");
    setCargando(true);
    try {
      const r = await pedirConReintento<RespuestaSolicitudMovil>(
        p.limpio,
        p.token,
        "/api/v1/cuenta/escritorio/autorizar-movil",
        {
          method: "POST",
          body: JSON.stringify({
            nombre_equipo: nombreDeEsteEquipo(),
            plataforma: navigator.platform || null,
            base_url: p.limpio,
          }),
        },
      );
      const rec = armarRecordadoMovil(r, p.limpio, p.email, p.nombre);
      setSegundoFactor({ ...p, mfa: undefined });
      mostrarSolicitudMovil(r, { limpio: p.limpio, nombre: p.nombre, email: p.email, origen: "alta" }, rec);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  async function iniciarLoginMovil() {
    const correo = email.trim().toLowerCase();
    if (!correo) {
      setError("Escribe el correo de tu cuenta base para pedir la passkey a tu móvil.");
      return;
    }
    const limpio = servidor.trim().replace(/\/+$/, "");
    if (!limpio) {
      setError("Falta la dirección del servidor. Revísala en Soporte técnico.");
      return;
    }
    setError("");
    setCargando(true);
    try {
      const r = await pedirConReintento<RespuestaSolicitudMovil>(
        limpio,
        null,
        "/api/v1/cuenta/escritorio/solicitud-movil",
        {
          method: "POST",
          body: JSON.stringify({
            email: correo,
            nombre_equipo: nombreDeEsteEquipo(),
            plataforma: navigator.platform || null,
            base_url: limpio,
          }),
        },
      );
      const rec = armarRecordadoMovil(r, limpio, correo, correo);
      mostrarSolicitudMovil(r, { limpio, nombre: correo, email: correo, origen: "login" }, rec);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  function cancelarAutorizacionMovil() {
    if (movilContexto?.origen === "login" && movilRecordado) {
      void pedir(movilContexto.limpio, null, "/api/v1/cuenta/escritorio/recordar/revocar", {
        method: "POST",
        body: JSON.stringify({ token: movilRecordado.token }),
      }).catch(() => undefined);
    }
    setMovilSolicitud(null);
    setMovilContexto(null);
    setMovilEsperando(false);
    setMovilRecordado(null);
    setMovilAviso("");
    setError("");
  }

  async function activarMfaPendiente(evento: FormEvent) {
    evento.preventDefault();
    const p = segundoFactor;
    if (!p || !p.mfa) return;
    if (codigo.length !== 6) {
      setError("Escribe el código de 6 dígitos que muestra tu app autenticadora.");
      return;
    }
    setError("");
    setCargando(true);
    try {
      await pedir(p.limpio, p.token, "/api/v1/cuenta/mfa/activar", {
        method: "POST",
        body: JSON.stringify({ codigo }),
      });
      setSegundoFactor(null);
      setMovilSolicitud(null);
      setMovilContexto(null);
      setMovilEsperando(false);
      setMovilRecordado(null);
      setMovilAviso("");
      setCodigo("");
      setPassword("");
      await completarInicioCuenta(p.limpio, p.token, p.nombre, recordar);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  function volverAlLogin() {
    const p = segundoFactor;
    setSegundoFactor(null);
    setMovilSolicitud(null);
    setMovilContexto(null);
    setMovilEsperando(false);
    setMovilRecordado(null);
    setMovilAviso("");
    setError("");
    setCodigo("");
    setPassword("");
    if (p) {
      void pedir(p.limpio, p.token, "/api/v1/cuenta/sesiones/actual", { method: "DELETE" }).catch(() => undefined);
    }
  }

  async function enviar(evento: FormEvent) {
    evento.preventDefault();
    setError("");
    const limpio = servidor.trim().replace(/\/+$/, "");
    if (!limpio) {
      setError("Falta la dirección del servidor. Revísala en Soporte técnico.");
      return;
    }
    if (!email.trim()) {
      setError("Escribe el correo de tu cuenta base.");
      return;
    }
    if (!password) {
      setError("Escribe tu contraseña.");
      return;
    }
    setCargando(true);
    try {
      const cuerpo: Record<string, string> = { email: email.trim().toLowerCase(), password };
      if (codigo.trim()) cuerpo.codigo = codigo.trim();
      const r = await pedir<{
        token: string;
        cuenta: { nombre: string; email: string; mfa_activo: boolean };
        requiere_configurar_segundo_factor?: boolean;
      }>(limpio, null, "/api/v1/cuenta/sesiones", { method: "POST", body: JSON.stringify(cuerpo) });
      setCuentaNombre(r.cuenta.nombre);
      const requiereSegundo = r.requiere_configurar_segundo_factor ?? !r.cuenta.mfa_activo;
      if (requiereSegundo) {
        setSegundoFactor({
          limpio,
          token: r.token,
          nombre: r.cuenta.nombre,
          email: r.cuenta.email || email.trim().toLowerCase(),
        });
        setMovilSolicitud(null);
        setMovilContexto(null);
        setMovilEsperando(false);
        setMovilRecordado(null);
        setMovilAviso("");
        setPassword("");
        setCodigo("");
        return;
      }
      await completarInicioCuenta(limpio, r.token, r.cuenta.nombre, recordar);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  async function elegirEmpresa(rfc: string) {
    if (!cuentaToken) return;
    setError("");
    setCargando(true);
    try {
      const limpio = (recordadoDestino?.servidor || servidor).trim().replace(/\/+$/, "");
      await canjear(limpio, cuentaToken, rfc, recordadoDestino);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  async function iniciarAccesoRecordado(metodo: "pc" | "movil") {
    const rec = config.recordado;
    if (!rec || !recEstado) return;
    const base = (rec.servidor || config.servidor || SERVIDOR_INICIAL).trim().replace(/\/+$/, "");
    setRecError("");
    setRecEsperando(true);
    try {
      const sol = await pedir<SolicitudRecordado>(base, null, "/api/v1/cuenta/escritorio/recordar/acceso", {
        method: "POST",
        body: JSON.stringify({ token: rec.token, metodo, base_url: base }),
      });
      setRecSolicitud(sol);
      if (metodo === "pc" && sol.url_pc) await abrirVentanaPasskey(sol.url_pc);
    } catch (e) {
      setRecEsperando(false);
      setRecError(mensajeDe(e));
    }
  }

  async function reintentarVentanaPc() {
    const sol = recSolicitud;
    if (!sol || !sol.url_pc) return;
    setRecError("");
    try {
      await abrirVentanaPasskey(sol.url_pc);
    } catch (e) {
      setRecError(mensajeDe(e));
    }
  }

  async function abrirPcEnNavegador() {
    const sol = recSolicitud;
    if (!sol || !sol.url_pc) return;
    setRecError("");
    try {
      await abrirEnNavegador(sol.url_pc);
    } catch (e) {
      setRecError(mensajeDe(e));
    }
  }

  function cancelarSolicitudRecordada() {
    setRecSolicitud(null);
    setRecEsperando(false);
    setRecError("");
  }

  async function olvidarRecordado() {
    setRecError("");
    setRecSolicitud(null);
    setRecEsperando(false);
    await alOlvidarRecordado();
  }

  async function iniciarRegistroPasskey() {
    const p = pasoRegistro;
    if (!p) return;
    if (p.codigo && p.url && p.esperando) {
      try {
        setPasoRegistro({ ...p, error: "" });
        await abrirVentanaPasskey(p.url);
      } catch (e) {
        setPasoRegistro({ ...p, esperando: false, error: mensajeDe(e) });
      }
      return;
    }
    setPasoRegistro({ ...p, error: "", esperando: true });
    try {
      const r = await pedir<{ codigo: string; secreto: string; url_registro: string }>(
        p.limpio,
        p.tokenBase,
        "/api/v1/cuenta/escritorio/recordar/registro",
        { method: "POST", body: JSON.stringify({ recordado_id: p.recordado.id, base_url: p.limpio }) },
      );
      setPasoRegistro((prev) =>
        prev
          ? { ...prev, codigo: r.codigo, secreto: r.secreto, url: r.url_registro, esperando: true, error: "", passkeyLista: false }
          : prev,
      );
      await abrirVentanaPasskey(r.url_registro);
    } catch (e) {
      setPasoRegistro((prev) => (prev ? { ...prev, esperando: false, error: mensajeDe(e) } : prev));
    }
  }

  async function completarPaso(conservarRecordado: boolean) {
    const p = pasoRegistro;
    if (!p) return;
    setCargando(true);
    setError("");
    try {
      if (!conservarRecordado) {
        try {
          await pedir(p.limpio, null, "/api/v1/cuenta/escritorio/recordar/revocar", {
            method: "POST",
            body: JSON.stringify({ token: p.recordado.token }),
          });
        } catch {
          /* si no se pudo revocar, la sesión recordada no se guarda igual */
        }
        setRecordar(false);
      }
      setPasoRegistro(null);
      await continuarConAccesos(p.limpio, p.tokenBase, p.recordado.nombre, p.accesos, conservarRecordado ? p.recordado : null);
    } catch (e) {
      setError(mensajeDe(e));
      setPasoRegistro(p);
    } finally {
      setCargando(false);
    }
  }

  const marca = (
    <div className="login-marca">
      <div className="logo">{MARCA.iniciales}</div>
      <div>
        <h1>{MARCA.nombre}</h1>
        <p>{MARCA.bajadaLogin}</p>
      </div>
    </div>
  );

  function bloqueQrMovil() {
    if (!movilSolicitud) return null;
    return (
      <div className="recordado-solicitud">
        <div className="etiqueta-seccion">Autoriza el acceso desde tu móvil de confianza</div>
        {movilSolicitud.qr_svg && (
          <img
            className="recordado-qr"
            alt="Código QR para autorizar el acceso desde tu móvil de confianza"
            src={"data:image/svg+xml;charset=utf-8," + encodeURIComponent(movilSolicitud.qr_svg)}
          />
        )}
        <p className="login-registro-nota">
          Si tienes abierta la PWA de Aprobaciones en tu teléfono, la solicitud te llega al instante: pulsa «Aprobar con
          biometría o passkey». También puedes escanear el QR o abrir este enlace donde tengas tu passkey:
        </p>
        <code className="recordado-url">{movilSolicitud.url_movil}</code>
        <p className="login-registro-nota">
          En el teléfono confirma con tu biometría o passkey. El escritorio entra solo al aprobar.
        </p>
        {movilEsperando && (
          <p className={movilAviso ? "login-registro-nota aviso-reintento" : "login-registro-nota"} role="status">
            {movilAviso || "Esperando tu autorización…"}
          </p>
        )}
        <button type="button" className="boton boton-borde boton-ancho" onClick={cancelarAutorizacionMovil}>
          Cancelar solicitud
        </button>
      </div>
    );
  }

  if (config.recordado && recEstado && accesos.length === 0) {
    const qrSrc = recSolicitud?.qr_svg
      ? "data:image/svg+xml;charset=utf-8," + encodeURIComponent(recSolicitud.qr_svg)
      : "";
    return (
      <div className="login-fondo">
        <div className="login-panel">
          {marca}
          <div className="formulario">
            <div className="recordado-cabecera">
              <div className="recordado-avatar" aria-hidden="true">{iniciales(recEstado.recordado.cuenta.nombre)}</div>
              <div>
                <strong>Hola, {recEstado.recordado.cuenta.nombre}</strong>
                <small>{recEstado.recordado.cuenta.email}</small>
                <small>Sesión recordada en {recEstado.recordado.nombre_equipo}</small>
              </div>
            </div>
            <p className="login-registro-nota">
              Esta sesión está recordada en este equipo. Para entrar solo pide tu passkey; no hace falta contraseña.
            </p>
            {recError && <div className="aviso aviso-error">{recError}</div>}
            {recSolicitud ? (
              <div className="recordado-solicitud">
                {recSolicitud.metodo === "movil" ? (
                  <>
                    <div className="etiqueta-seccion">Pide la passkey a tu móvil de confianza</div>
                    <img className="recordado-qr" alt="Código QR para aprobar el acceso desde el móvil de confianza" src={qrSrc} />
                    <p className="login-registro-nota">
                      Si tienes abierta la PWA de Aprobaciones en tu teléfono de confianza, la solicitud te llega al
                      instante. También puedes escanear el QR o abrir este enlace en él:
                    </p>
                    <code className="recordado-url">{recSolicitud.url_movil}</code>
                    <p className="login-registro-nota">
                      En el teléfono confirma con tu biometría o passkey. El escritorio entra solo al aprobar.
                    </p>
                  </>
                ) : (
                  <>
                    <div className="etiqueta-seccion">Passkey de esta PC</div>
                    <p className="login-registro-nota">
                      Se abrió una ventana para confirmar tu passkey en esta PC. Termina la confirmación ahí; el escritorio entra solo al aprobar.
                    </p>
                    {(recSolicitud.url_pc && (
                      <div className="recordado-acciones">
                        <button type="button" className="boton boton-primario boton-ancho" onClick={reintentarVentanaPc}>
                          Volver a abrir la ventana
                        </button>
                        <button type="button" className="boton boton-borde boton-ancho" onClick={abrirPcEnNavegador}>
                          Abrir en mi navegador
                        </button>
                      </div>
                    ))}
                  </>
                )}
                <button type="button" className="boton boton-borde boton-ancho" onClick={cancelarSolicitudRecordada}>
                  Cancelar
                </button>
              </div>
            ) : (
              <>
                {recEsperando && <p className="login-registro-nota">Preparando la solicitud de passkey…</p>}
                {!recEstado.tiene_pc && (
                  <p className="login-registro-nota">
                    No hay una passkey de esta PC registrada en tu cuenta. Puedes pedirla a tu móvil de confianza o usar contraseña para crear una.
                  </p>
                )}
                {!recEstado.tiene_movil && (
                  <p className="login-registro-nota">
                    No tienes un móvil de confianza cubriendo este servicio. Puedes usar la passkey de esta PC o entrar con contraseña.
                  </p>
                )}
                <div className="recordado-acciones">
                  <button
                    type="button"
                    className="boton boton-primario boton-ancho"
                    disabled={!recEstado.tiene_pc || recEsperando || cargando}
                    onClick={() => iniciarAccesoRecordado("pc")}
                  >
                    Entrar con la passkey de esta PC
                  </button>
                  <button
                    type="button"
                    className="boton boton-petroleo boton-ancho"
                    disabled={!recEstado.tiene_movil || recEsperando || cargando}
                    onClick={() => iniciarAccesoRecordado("movil")}
                  >
                    Pedir passkey al móvil de confianza
                  </button>
                </div>
              </>
            )}
            <button type="button" className="boton-enlace" onClick={olvidarRecordado} disabled={cargando}>
              Usar contraseña en este equipo
            </button>
          </div>
          <OtaActualizacion servidor={servidor} variante="login-recordado" />
          <p className="nota-pie">{MARCA.pieLogin}</p>
        </div>
      </div>
    );
  }

  if (config.recordado && recCargando && !recEstado && accesos.length === 0) {
    return (
      <div className="login-fondo">
        <div className="login-panel">
          {marca}
          <p className="login-registro-nota">Comprobando tu sesión recordada…</p>
        </div>
      </div>
    );
  }

  if (segundoFactor) {
    const p = segundoFactor;
    return (
      <div className="login-fondo">
        <div className="login-panel">
          {marca}
          <div className="formulario segundo-factor">
            <div className="etiqueta-seccion">Protege tu cuenta para continuar</div>
            <p className="login-registro-nota">
              Hola, {p.nombre}. Tu contraseña es correcta, pero esta cuenta aún no tiene activo un segundo factor para entrar desde este equipo. Autoriza el acceso con la passkey de tu móvil de confianza o activa la app autenticadora.
            </p>
            {movilSolicitud ? (
              bloqueQrMovil()
            ) : p.mfa ? (
              <form className="mfa-alta" onSubmit={activarMfaPendiente}>
                <p className="login-registro-nota">
                  Escanea este código QR con Google Authenticator, Microsoft Authenticator, 1Password o tu app de códigos.
                </p>
                <div
                  className="mfa-qr"
                  role="img"
                  aria-label="Código QR para agregar la cuenta a tu app autenticadora"
                  dangerouslySetInnerHTML={{ __html: p.mfa.qr_svg }}
                />
                <p className="login-registro-nota">
                  ¿No puedes escanear? Escribe esta clave en la app: <code className="mfa-secreto">{p.mfa.secreto}</code>
                </p>
                <label>
                  Código de 6 dígitos de tu app
                  <input
                    value={codigo}
                    onChange={(e) => setCodigo(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    placeholder="123456"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={6}
                    autoFocus
                  />
                </label>
                <button className="boton boton-primario boton-ancho" type="submit" disabled={cargando || codigo.length !== 6}>
                  {cargando ? "Activando…" : "Activar MFA y entrar"}
                </button>
                <button
                  type="button"
                  className="boton-enlace"
                  onClick={() => setSegundoFactor({ ...p, mfa: undefined })}
                  disabled={cargando}
                >
                  Elegir otra forma de entrar
                </button>
              </form>
            ) : (
              <>
                <button
                  type="button"
                  className="boton boton-primario boton-ancho"
                  onClick={iniciarAutorizacionMovil}
                  disabled={cargando}
                >
                  {cargando ? "Preparando solicitud…" : "Autorizar con la passkey de mi móvil"}
                </button>
                <button
                  type="button"
                  className="boton boton-borde boton-ancho"
                  onClick={iniciarMfaPendiente}
                  disabled={cargando}
                >
                  {cargando ? "Preparando código QR…" : "Activar MFA con app autenticadora"}
                </button>
                <p className="login-registro-nota">
                  La opción del móvil pide tu passkey de confianza y recuerda este equipo. La app autenticadora te da un código de 6 dígitos; escanea el QR y actívala en el mismo paso.
                </p>
              </>
            )}
            {error && <div className="aviso aviso-error">{error}</div>}
            {!movilSolicitud && (
              <button type="button" className="boton-enlace" onClick={volverAlLogin} disabled={cargando}>
                Volver al inicio de sesión
              </button>
            )}
          </div>
          <OtaActualizacion servidor={p.limpio || servidor} variante="login" />
          <p className="nota-pie">{MARCA.pieLogin}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="login-fondo">
      <div className="login-panel">
        {marca}
        {pasoRegistro ? (
          <div className="formulario">
            <div className="etiqueta-seccion">Sesión recordada</div>
            <p className="login-registro-nota">
              La próxima vez que abras el escritorio te pediremos solo una passkey, ya sea la de esta PC o la de tu móvil de confianza. Tu contraseña no se guarda.
            </p>
            {pasoRegistro.passkeyLista ? (
              <div className="aviso aviso-info">Passkey de esta PC lista. Ya puedes entrar.</div>
            ) : (
              <>
                <p className="login-registro-nota">
                  {pasoRegistro.tiene_pc
                    ? "Ya tienes una passkey de cuenta para esta PC; puedes usar esa o registrar una nueva para este equipo."
                    : "Aún no tienes una passkey de esta PC registrada en tu cuenta."}{" "}
                  {pasoRegistro.tiene_movil
                    ? "También tienes un móvil de confianza para desbloquearla."
                    : "Todavía no tienes un móvil de confianza vinculado a este servicio."}
                </p>
                {pasoRegistro.error && <div className="aviso aviso-error">{pasoRegistro.error}</div>}
                <button
                  type="button"
                  className="boton boton-petroleo boton-ancho"
                  disabled={pasoRegistro.esperando && !pasoRegistro.url}
                  onClick={iniciarRegistroPasskey}
                >
                  {pasoRegistro.codigo && pasoRegistro.esperando
                    ? "Volver a abrir la ventana de passkey"
                    : "Crear passkey de esta PC"}
                </button>
                {pasoRegistro.esperando && (
                  <p className="login-registro-nota">
                    Termina la confirmación en la ventana de passkey. Si la cierras, puedes volver a abrirla o continuar y usar tu móvil de confianza.
                  </p>
                )}
              </>
            )}
            {error && <div className="aviso aviso-error">{error}</div>}
            <button
              type="button"
              className="boton boton-primario boton-ancho"
              disabled={cargando}
              onClick={() => completarPaso(true)}
            >
              {cargando ? "Entrando…" : pasoRegistro.passkeyLista ? "Entrar" : "Continuar"}
            </button>
            <button type="button" className="boton-enlace" onClick={() => completarPaso(false)} disabled={cargando}>
              Entrar sin recordar la sesión
            </button>
          </div>
        ) : accesos.length > 0 ? (
          <div className="formulario">
            <div className="login-empresas">
              <div className="etiqueta-seccion">Elige la empresa · {cuentaNombre || email}</div>
              <div className="tarjetas-empresa">
                {accesos.map((a) => (
                  <button
                    key={a.empresa.rfc}
                    type="button"
                    className="tarjeta-empresa"
                    onClick={() => elegirEmpresa(a.empresa.rfc)}
                    disabled={cargando}
                  >
                    <span className="tarjeta-empresa-icono" aria-hidden="true">
                      {a.empresa.nombre.charAt(0).toUpperCase() || "E"}
                    </span>
                    <span className="tarjeta-empresa-texto">
                      <strong>{a.empresa.nombre}</strong>
                      <small>RFC {a.empresa.rfc}</small>
                      <small>Tu rol: {a.rol}</small>
                    </span>
                  </button>
                ))}
              </div>
            </div>
            {error && <div className="aviso aviso-error">{error}</div>}
            <button
              type="button"
              className="boton-enlace"
              onClick={() => {
                setAccesos([]);
                setCuentaToken(null);
                setRecordadoDestino(null);
                setError("");
              }}
            >
              Volver al inicio de sesión
            </button>
          </div>
        ) : movilSolicitud && movilContexto?.origen === "login" ? (
          <div className="formulario segundo-factor">
            <div className="etiqueta-seccion">Entrar con passkey desde tu móvil</div>
            <p className="login-registro-nota">
              Pide a tu móvil de confianza que autorice la entrada a este equipo. No hace falta escribir contraseña ni código.
            </p>
            {bloqueQrMovil()}
            {error && <div className="aviso aviso-error">{error}</div>}
          </div>
        ) : (
          <form onSubmit={enviar} className="formulario">
            <label>
              Correo de tu cuenta base
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="ana@empresa.mx"
                autoComplete="username"
                spellCheck={false}
              />
            </label>
            <label>
              Contraseña
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Tu contraseña"
                autoComplete="current-password"
              />
            </label>
            <label>
              Código MFA (si tu cuenta lo pide)
              <input
                value={codigo}
                onChange={(e) => setCodigo(e.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="123456"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
              />
            </label>
            <label className="login-recordar">
              <input
                type="checkbox"
                checked={recordar}
                onChange={(e) => setRecordar(e.target.checked)}
              />
              <span>
                <strong>Recordar sesión en este equipo</strong>
                <small>La próxima vez entrarás solo con passkey, de esta PC o de tu móvil de confianza. No se guardan datos de acceso.</small>
              </span>
            </label>
            <p className="login-registro-nota">
              Entras con tu cuenta base: sin RFC ni datos de empresa. Si tu cuenta tiene MFA activo, escribe el código de 6 dígitos de tu app autenticadora. Si aún no tienes una empresa activa en este servicio, Soporte técnico termina la configuración.
            </p>
            {error && <div className="aviso aviso-error">{error}</div>}
            <button className="boton boton-primario boton-ancho" type="submit" disabled={cargando}>
              {cargando ? "Entrando…" : "Entrar"}
            </button>
            <button type="button" className="boton boton-petroleo boton-ancho" onClick={iniciarLoginMovil} disabled={cargando}>
              Entrar con la passkey de mi móvil
            </button>
          </form>
        )}
        <details className="soporte-tecnico">
          <summary>Soporte técnico</summary>
          <label>
            Servidor
            <input
              value={servidor}
              onChange={(e) => setServidor(e.target.value)}
              placeholder={MARCA.servidorRender}
              autoComplete="url"
              spellCheck={false}
            />
          </label>
          <p>Opción para soporte o desarrollo. Si no sabes qué dirección poner, no la cambies.</p>
        </details>
        <OtaActualizacion servidor={servidor} variante="login" />
        <p className="nota-pie">
          {MARCA.pieLogin}
        </p>
      </div>
    </div>
  );
}


function DetalleDrawer({
  servidor,
  token,
  detalle,
  rol,
  alCerrar,
  alActualizar,
}: {
  servidor: string;
  token: string;
  detalle: DetalleFactura;
  rol: string;
  alCerrar: () => void;
  alActualizar: () => void;
}) {
  const [notas, setNotas] = useState<Record<number, string>>({});
  const [guardando, setGuardando] = useState<number | null>(null);
  const [error, setError] = useState("");
  const puedeEditar = rol === "administrador" || rol === "fiscalista";
  const f = detalle.factura;

  async function cambiarEstado(id: number, estado: string) {
    setGuardando(id);
    setError("");
    try {
      const nota = (notas[id] || "").trim();
      await pedir(servidor, token, `/api/v1/excepciones/${id}`, {
        method: "PATCH",
        body: JSON.stringify(nota ? { estado, nota } : { estado }),
      });
      alActualizar();
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setGuardando(null);
    }
  }

  return (
    <div className="drawer-fondo" onClick={alCerrar}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-cabecera">
          <div>
            <div className="etiqueta-seccion">Detalle trazable</div>
            <h2>{f.nombre_emisor}</h2>
            <div className="mono">{f.uuid_cfdi}</div>
          </div>
          <button className="boton boton-fantasma" onClick={alCerrar} aria-label="Cerrar detalle">
            Cerrar ✕
          </button>
        </div>
        <div className="drawer-cuerpo">
          <div className="resumen-factura">
            <div><span>Estado</span><strong className={claseEstado(f.estado_auditoria)}>{f.estado_auditoria}{f.fuente_estado === "manual" ? " · manual" : ""}</strong></div>
            <div><span>Total</span><strong><Importe valor={f.total} moneda={f.moneda} /></strong></div>
            <div><span>Fecha</span><strong>{fechaCorta(f.fecha)}</strong></div>
            <div><span>Emisor</span><strong>{f.rfc_emisor}</strong></div>
            <div><span>Receptor</span><strong>{f.rfc_receptor}</strong></div>
            <div><span>Cuenta</span><strong>{f.cuenta || "Sin asignar"}{f.ajuste_clasificacion ? " · manual" : ""}</strong></div>
          </div>

          {f.regreso_revision && (
            <div className="aviso aviso-error" role="alert">
              <strong>Regresó a revisión (EXCEPCIÓN).</strong>{" "}
              {f.regreso_revision.aviso || `Desde ${fechaHora(f.regreso_revision.desde)} por un bloqueo posterior al LISTO.`}
              {(f.regreso_revision.bloqueos_detalle || []).length > 0 && (
                <ul>
                  {(f.regreso_revision.bloqueos_detalle || []).map((h, i) => (
                    <li key={`${h.codigo}-${i}`}>{h.gate} · {h.codigo}: {h.mensaje}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {f.cambio_despues_ajuste && !f.regreso_revision && (
            <div className="aviso aviso-error" role="alert">
              <strong>Cambio después del ajuste.</strong>{" "}
              {f.aviso_cambio_ajuste || `Hay ${f.bloqueos_nuevos_despues_ajuste || 0} bloqueo(s) nuevo(s) después del LISTO manual.`}
              {(f.bloqueos_nuevos_detalle || []).length > 0 && (
                <ul>
                  {(f.bloqueos_nuevos_detalle || []).map((h, i) => (
                    <li key={`${h.codigo}-${i}`}>{h.gate} · {h.codigo}: {h.mensaje}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {f.ajuste_manual && (
            <div className="aviso" role="status">
              <strong>Resultado vigente: {f.ajuste_manual.valor_nuevo} (manual).</strong>{" "}
              {f.ajuste_manual.valor_anterior || f.estado_automatico || "sin auditoría"} → {f.ajuste_manual.valor_nuevo} · Motivo: {f.ajuste_manual.motivo} ·{" "}
              {f.ajuste_manual.creado_por?.email || f.ajuste_manual.creado_por?.nombre || "usuario"} · {fechaHora(f.ajuste_manual.creado_en)}.
              El resultado automático se conserva ({f.estado_automatico}) y el XML no se modifica.
            </div>
          )}

          {detalle.auditoria ? (
            <section>
              <h3>Puertas de auditoría (resultado automático: {detalle.auditoria.estado})</h3>
              <p className="nota">
                Última corrida: {fechaHora(detalle.auditoria.ejecutada_en)}. Sin pasar una puerta, la factura no avanza.
              </p>
              <div className="puertas">
                {detalle.auditoria.gates.map((gate) => (
                  <div key={gate.codigo} className={`puerta ${gate.estado === "FALLA" ? "puerta-falla" : gate.estado === "SIN_VERIFICAR" ? "puerta-sin-verificar" : "puerta-pasa"}`}>
                    <div className="puerta-cabecera">
                      <span className="puerta-codigo">{gate.codigo}</span>
                      <strong>{gate.nombre}</strong>
                      <span className={gate.estado === "FALLA" ? "chip chip-bad" : gate.estado === "SIN_VERIFICAR" ? "chip chip-warn" : "chip chip-ok"}>
                        {gate.estado === "SIN_VERIFICAR" ? "Sin verificar" : gate.estado}
                      </span>
                    </div>
                    {gate.hallazgos.length === 0 ? (
                      <div className="puerta-vacia">Sin hallazgos en esta puerta.</div>
                    ) : (
                      <div className="hallazgos">
                        {gate.hallazgos.map((h) => (
                          <div key={h.id} className="hallazgo">
                            <div className="hallazgo-top">
                              <span className={claseEstado(h.gravedad)}>{h.gravedad}</span>
                              <strong className="mono">{h.codigo}</strong>
                              <span className="hallazgo-estado">{h.estado}</span>
                            </div>
                            <p>{h.mensaje}</p>
                            <dl>
                              <div><dt>Esperado</dt><dd>{h.esperado || "—"}</dd></div>
                              <div><dt>Encontrado</dt><dd>{h.encontrado || "—"}</dd></div>
                              <div><dt>Causante</dt><dd>{h.causante || "—"}</dd></div>
                              {h.accion && <div><dt>Acción</dt><dd>{h.accion}</dd></div>}
                              {h.nota && <div><dt>Nota</dt><dd>{h.nota}</dd></div>}
                            </dl>
                            {puedeEditar && h.gravedad !== "INFO" && (
                              <div className="acciones-excepcion">
                                <input
                                  placeholder="Nota para el expediente (opcional)"
                                  value={notas[h.id] || ""}
                                  onChange={(e) => setNotas({ ...notas, [h.id]: e.target.value })}
                                />
                                <button className="boton boton-secundario" disabled={guardando === h.id} onClick={() => cambiarEstado(h.id, "en_revision")}>
                                  En revisión
                                </button>
                                <button className="boton boton-primario" disabled={guardando === h.id} onClick={() => cambiarEstado(h.id, "resuelto")}>
                                  Resolver
                                </button>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
              {error && <div className="aviso aviso-error">{error}</div>}
            </section>
          ) : (
            <div className="aviso">Esta factura todavía no tiene auditoría.</div>
          )}

          <section>
            <h3>Conceptos</h3>
            {!detalle.desglose_impuestos && (
              <p className="nota">Sin desglose de impuestos por concepto en este origen.</p>
            )}
            <table className="tabla tabla-compacta">
              <thead>
                <tr><th>Descripción</th><th>Cant.</th><th>Val. unitario</th><th>IVA</th><th>Importe</th></tr>
              </thead>
              <tbody>
                {detalle.conceptos.map((c, i) => (
                  <Fragment key={`${c.clave_prod_serv}-${i}`}>
                    <tr>
                      <td>{c.descripcion}<div className="mono subtexto">{c.clave_prod_serv}</div></td>
                      <td>{c.cantidad}</td>
                      <td>{c.valor_unitario}</td>
                      <td>{c.iva_exento ? "Exento" : `${(Number(c.tasa_iva) * 100).toFixed(0)}%`}</td>
                      <td><Importe valor={c.importe} moneda={f.moneda} /></td>
                    </tr>
                    <tr>
                      <td colSpan={5}>
                        {(c.impuestos || []).length === 0 ? (
                          <span className="subtexto">Sin impuestos declarados en el concepto.</span>
                        ) : (
                          <ul className="impuestos-concepto">
                            {c.impuestos.map((imp) => (
                              <li key={imp.id}>
                                <strong>{imp.tipo === "retencion" ? "Retención" : "Traslado"} {imp.impuesto_nombre}</strong>
                                {" · "}base {imp.base}
                                {" · "}{imp.tipo_factor}
                                {imp.tasa_o_cuota !== null ? ` · tasa/cuota ${imp.tasa_o_cuota}` : ""}
                                {" · "}importe {imp.importe !== null ? imp.importe : "—"}
                              </li>
                            ))}
                          </ul>
                        )}
                      </td>
                    </tr>
                  </Fragment>
                ))}
              </tbody>
            </table>
          </section>

          <section>
            <h3>Retenciones por concepto y cabecera</h3>
            {!detalle.desglose_impuestos ? (
              <p className="nota">Sin desglose por concepto: no se comparan retenciones ni se inventan importes.</p>
            ) : (
              <>
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr><th>Retención</th><th>Cabecera</th><th>Por concepto</th><th>Diferencia (cabecera − concepto)</th></tr>
                  </thead>
                  <tbody>
                    <tr><td>ISR</td><td>{detalle.retenciones.cabecera.isr_retenido}</td><td>{detalle.retenciones.concepto.isr_retenido}</td><td>{detalle.retenciones.diferencia.isr_retenido}</td></tr>
                    <tr><td>IVA</td><td>{detalle.retenciones.cabecera.iva_retenido}</td><td>{detalle.retenciones.concepto.iva_retenido}</td><td>{detalle.retenciones.diferencia.iva_retenido}</td></tr>
                  </tbody>
                </table>
                {!detalle.retenciones.coincide && (
                  <p className="nota">Las retenciones por concepto y las de cabecera difieren; se muestran ambas sin elegir una.</p>
                )}
              </>
            )}
          </section>

          <section>
            <h3>Trazabilidad</h3>
            {detalle.trazabilidad.length === 0 ? (
              <p className="nota">Sin archivo de importación asociado.</p>
            ) : (
              <ul className="trazas">
                {detalle.trazabilidad.map((t, i) => (
                  <li key={`${t.importacion_id}-${i}`}>
                    <strong>{t.nombre}</strong> · {t.estado} · {fechaHora(t.creado_en)}
                    <div className="mono subtexto">{t.origen}</div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}

export default function App() {
  const [config, setConfig] = useState<Config>({ servidor: SERVIDOR_INICIAL, conexiones: [], token: null, recordado: null });
  const [listo, setListo] = useState(false);
  const [sesion, setSesion] = useState<{ token: string; usuario: Usuario; empresa: Empresa } | null>(null);
  const [vista, setVista] = useState<Vista>(VISTA_INICIAL);
  const [facturas, setFacturas] = useState<Factura[]>([]);
  const [totalFacturas, setTotalFacturas] = useState(0);
  const [filtroEstado, setFiltroEstado] = useState("");
  const [texto, setTexto] = useState("");
  const [textoAplicado, setTextoAplicado] = useState("");
  const [excepciones, setExcepciones] = useState<Excepcion[]>([]);
  const [filtroExcEstado, setFiltroExcEstado] = useState("abierto");
  const [filtroCausante, setFiltroCausante] = useState("");
  const [trabajos, setTrabajos] = useState<Trabajo[]>([]);
  const [detalle, setDetalle] = useState<DetalleFactura | null>(null);
  const [recarga, setRecarga] = useState(0);
  const [recargaTrabajos, setRecargaTrabajos] = useState(0);
  const [aviso, setAviso] = useState("");
  const [errorBandeja, setErrorBandeja] = useState("");
  const [cargando, setCargando] = useState(false);
  const [subiendo, setSubiendo] = useState(false);
  const [notas, setNotas] = useState<Record<number, string>>({});
  const [guardandoExc, setGuardandoExc] = useState<number | null>(null);
  const [menuColapsado, setMenuColapsado] = useState(false);
  const [cuentaAbierta, setCuentaAbierta] = useState(false);

  useEffect(() => {
    try {
      setMenuColapsado(window.localStorage.getItem("auditoria.menu.colapsado") === "1");
    } catch {
      /* almacenamiento local no disponible */
    }
  }, []);

  useEffect(() => {
    if (!cuentaAbierta) return;
    const alTeclear = (evento: KeyboardEvent) => {
      // Si la ventana de actualización OTA está encima, Escape cierra solo esa.
      if (evento.key === "Escape" && !document.querySelector(".ota-modal")) setCuentaAbierta(false);
    };
    window.addEventListener("keydown", alTeclear);
    return () => window.removeEventListener("keydown", alTeclear);
  }, [cuentaAbierta]);

  function alternarMenu() {
    setMenuColapsado((actual) => {
      const nuevo = !actual;
      try {
        window.localStorage.setItem("auditoria.menu.colapsado", nuevo ? "1" : "0");
      } catch {
        /* sin persistencia: el menú sigue funcionando en memoria */
      }
      return nuevo;
    });
  }

  useEffect(() => {
    let activo = true;
    (async () => {
      const cargada = await leerConfig();
      if (!activo) return;
      setConfig(cargada);
      if (cargada.recordado) {
        // La sesión recordada siempre se desbloquea con passkey; nunca se
        // reanuda sola con un token guardado.
        if (activo) setListo(true);
        return;
      }
      const token = cargada.token;
      if (token) {
        try {
          const yo = await pedir<{ usuario: Usuario; empresa: Empresa }>(cargada.servidor, token, "/api/v1/yo");
          if (activo) setSesion({ token, usuario: yo.usuario, empresa: yo.empresa });
        } catch {
          const limpia = { ...cargada, token: null };
          setConfig(limpia);
          await guardarConfig(limpia);
        }
      }
      if (activo) setListo(true);
    })();
    return () => {
      activo = false;
    };
  }, []);

  async function entrar(
    servidor: string,
    s: { token: string; usuario: Usuario; empresa: Empresa },
    email: string,
    opciones: { recordado: Recordado | null },
  ) {
    const limpio = servidor.replace(/\/+$/, "");
    const conexion = {
      servidor: limpio,
      empresa: s.empresa.rfc,
      email,
      alias: s.empresa.nombre,
      nombre_empresa: s.empresa.nombre,
    };
    const conexiones = [conexion, ...config.conexiones.filter((c) => !(c.servidor === limpio && c.empresa === conexion.empresa && c.email === conexion.email && c.alias === conexion.alias))].slice(0, 8);
    const nueva: Config = { ...config, servidor: limpio, conexiones, token: null, recordado: opciones.recordado };
    setConfig(nueva);
    await guardarConfig(nueva);
    setSesion({ token: s.token, usuario: s.usuario, empresa: s.empresa });
    setVista(VISTA_INICIAL);
    setDetalle(null);
    setAviso("");
  }

  async function olvidarRecordado() {
    const rec = config.recordado;
    if (rec) {
      try {
        await pedir(rec.servidor || config.servidor, null, "/api/v1/cuenta/escritorio/recordar/revocar", {
          method: "POST",
          body: JSON.stringify({ token: rec.token }),
        });
      } catch {
        /* si el servidor no responde, se borra igual del equipo */
      }
    }
    const nueva: Config = { ...config, token: null, recordado: null };
    setConfig(nueva);
    await guardarConfig(nueva);
  }

  async function salir() {
    if (sesion) {
      try {
        await pedir(config.servidor, sesion.token, "/api/v1/sesiones/actual", { method: "DELETE" });
      } catch {
        /* la sesión local se limpia igual */
      }
    }
    if (config.recordado) {
      try {
        await pedir(config.recordado.servidor || config.servidor, null, "/api/v1/cuenta/escritorio/recordar/revocar", {
          method: "POST",
          body: JSON.stringify({ token: config.recordado.token }),
        });
      } catch {
        /* la sesión recordada local se limpia igual */
      }
    }
    const nueva: Config = { ...config, token: null, recordado: null };
    setConfig(nueva);
    await guardarConfig(nueva);
    setSesion(null);
    setDetalle(null);
    setFacturas([]);
    setTotalFacturas(0);
    setErrorBandeja("");
    setExcepciones([]);
    setTrabajos([]);
  }

  useEffect(() => {
    if (!sesion) return;
    let activo = true;
    setAviso("");
    if (vista === "facturas") {
      setCargando(true);
      setAviso("");
      setErrorBandeja("");
      // Al cambiar de filtro no se muestran las filas del filtro anterior:
      // se limpia la tabla y se muestra «Cargando…» hasta que llegue la respuesta.
      setFacturas([]);
      setTotalFacturas(0);
      const control = new AbortController();
      let vencido = false;
      const limite = window.setTimeout(() => {
        vencido = true;
        control.abort();
      }, 30000);
      const params = new URLSearchParams();
      if (filtroEstado) params.set("estado", filtroEstado);
      if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
      pedir<{ facturas: Factura[]; total: number }>(
        config.servidor,
        sesion.token,
        `/api/v1/facturas?${params.toString()}`,
        { signal: control.signal },
      )
        .then((datos) => {
          if (!activo) return;
          setFacturas(datos.facturas);
          setTotalFacturas(datos.total);
        })
        .catch((e) => {
          if (!activo) return;
          if (vencido) {
            setErrorBandeja("La bandeja de facturas tardó más de 30 segundos en responder. Revisa la conexión e inténtalo de nuevo.");
          } else {
            setErrorBandeja(mensajeDe(e));
          }
        })
        .finally(() => {
          window.clearTimeout(limite);
          if (activo) setCargando(false);
        });
      return () => {
        activo = false;
        window.clearTimeout(limite);
        control.abort();
      };
    } else if (vista === "excepciones") {
      setCargando(true);
      const params = new URLSearchParams();
      if (filtroExcEstado !== "todos") params.set("estado", filtroExcEstado);
      if (filtroCausante) params.set("causante", filtroCausante);
      pedir<{ excepciones: Excepcion[] }>(config.servidor, sesion.token, `/api/v1/excepciones?${params.toString()}`)
        .then((datos) => activo && setExcepciones(datos.excepciones))
        .catch((e) => activo && setAviso(mensajeDe(e)))
        .finally(() => activo && setCargando(false));
    }
    return () => {
      activo = false;
    };
  }, [sesion, vista, filtroEstado, textoAplicado, filtroExcEstado, filtroCausante, recarga, config.servidor]);

  useEffect(() => {
    if (!sesion || vista !== "carga") return;
    let activo = true;
    const cargar = () => {
      pedir<{ trabajos: Trabajo[] }>(config.servidor, sesion.token, "/api/v1/trabajos?limite=12")
        .then((datos) => activo && setTrabajos(datos.trabajos))
        .catch((e) => activo && setAviso(mensajeDe(e)));
    };
    cargar();
    const timer = window.setInterval(cargar, 1800);
    return () => {
      activo = false;
      window.clearInterval(timer);
    };
  }, [sesion, vista, config.servidor, recargaTrabajos]);

  async function abrirDetalle(uuid: string) {
    if (!sesion) return;
    try {
      const datos = await pedir<DetalleFactura>(config.servidor, sesion.token, `/api/v1/facturas/${uuid}`);
      setDetalle(datos);
    } catch (e) {
      setAviso(mensajeDe(e));
    }
  }

  async function actualizarExcepcion(id: number, estado: string) {
    if (!sesion) return;
    setGuardandoExc(id);
    try {
      const nota = (notas[id] || "").trim();
      await pedir(config.servidor, sesion.token, `/api/v1/excepciones/${id}`, {
        method: "PATCH",
        body: JSON.stringify(nota ? { estado, nota } : { estado }),
      });
      setRecarga((r) => r + 1);
      setAviso("Excepción actualizada.");
    } catch (e) {
      setAviso(mensajeDe(e));
    } finally {
      setGuardandoExc(null);
    }
  }

  async function subirArchivos(archivos: FileList | null) {
    if (!sesion || !archivos || archivos.length === 0) return;
    setSubiendo(true);
    setAviso("");
    let subidos = 0;
    try {
      let avisoPausa = "";
      for (const archivo of Array.from(archivos)) {
        const cuerpo = new FormData();
        cuerpo.append("archivo", archivo, archivo.name);
        const respuesta = await pedir<{ aviso_pausa?: string | null }>(config.servidor, sesion.token, "/api/v1/archivos", { method: "POST", body: cuerpo });
        if (respuesta?.aviso_pausa) avisoPausa = respuesta.aviso_pausa;
        subidos += 1;
      }
      setRecargaTrabajos((r) => r + 1);
      setAviso(avisoPausa || `${subidos} archivo(s) en cola. El worker los procesa en segundo plano.`);
    } catch (e) {
      setAviso(subidos > 0 ? `Se subieron ${subidos} archivo(s), pero falló el siguiente: ${mensajeDe(e)}` : mensajeDe(e));
      setRecargaTrabajos((r) => r + 1);
    } finally {
      setSubiendo(false);
    }
  }

  if (!listo) {
    return <div className="cargando-pantalla">{MARCA.cargando}</div>;
  }

  if (!sesion) {
    return <Login config={config} alEntrar={entrar} alOlvidarRecordado={olvidarRecordado} />;
  }

  const puedeEditar = sesion.usuario.rol === "administrador" || sesion.usuario.rol === "fiscalista";
  const titulos: Record<Vista, { titulo: string; sub: string }> = {
    facturas: { titulo: "Bandeja de facturas", sub: "Facturas recibidas y su resultado en las seis puertas." },
    flujo: { titulo: "Flujo en vivo", sub: "Cómo avanza cada factura por las etapas y a qué responsable se avisa en tiempo real." },
    monitoreo: { titulo: "Monitoreo por etapa", sub: "En espera, en proceso, terminadas, alertas, errores, tiempos y CFDI atrasados de cada etapa." },
    control: { titulo: "Control manual", sub: "Pausa por empresa, parámetros seguros, ajustes con motivo, deshacer y reproceso sin pisar el XML." },
    analisis: { titulo: "Análisis por empresa y periodo", sub: "Volumen, aprobados, alertas, bloqueos, causas, proveedores y resolución automática o manual." },
    excepciones: { titulo: "Excepciones", sub: "Bloqueos y alertas que necesitan a alguien del equipo." },
    carga: { titulo: "Cargar archivos", sub: "XML, ZIP, PDF, Excel o CSV; el servidor decide y procesa." },
    sat: { titulo: "Módulo SAT / PAC", sub: "Descargas de CFDI emitidos y recibidos con e.firma, programación mensual y estatus." },
    iva: { titulo: "Libro de IVA", sub: "IVA causado, acreditable y no acreditable del mes con evidencia." },
    banco: ES_AUDITORIA
      ? { titulo: "Conciliación bancaria", sub: "Cuentas, estados de cuenta y comparación del cruce bancario contra facturas y REP." }
      : { titulo: "Conciliación bancaria", sub: "Consulta de solo lectura de la conciliación bancaria calculada en Auditoría." },
    contabilidad: { titulo: "Contabilidad y resultados", sub: "Estado de resultados, pólizas del mes, cola de dudas, catálogo, reglas y alertas fiscales del mes." },
    verdad: { titulo: "Fuente de verdad", sub: "Expediente por factura: sello, XML, SAT, pagos, banco, IVA y contabilidad; descarta falsos positivos con motivo." },
    puente: { titulo: "Puente entre servicios", sub: "Enlace con el servicio par: comparte facturas verificadas y la base contable del mes." },
    correo: { titulo: "Correo entrante", sub: "Buzones IMAP que reciben CFDI: configurar, revisar el estado y probar la conexión." },
    webhooks: { titulo: "Webhooks de salida", sub: "Avisa a tu ERP cuando una factura queda auditada: URLs, firma HMAC, prueba y entregas." },
  };
  const navegacionAuditoria: Array<{ grupo: string; clave: Vista; etiqueta: string; descripcion: string; contador: string | number }> = [
    { grupo: "Paneles", clave: "monitoreo", etiqueta: "Monitoreo por etapa", descripcion: "Etapas, atrasos, alertas y recorrido de cada CFDI", contador: "●" },
    { grupo: "Paneles", clave: "control", etiqueta: "Control manual", descripcion: "Pausa, parámetros seguros, ajustes con motivo y reproceso", contador: "⚙" },
    { grupo: "Paneles", clave: "analisis", etiqueta: "Análisis", descripcion: "Cifras por empresa y periodo que abren sus CFDI", contador: "▤" },
    { grupo: "Día a día", clave: "facturas", etiqueta: "Facturas", descripcion: "Bandeja de facturas recibidas y su resultado", contador: vista === "facturas" ? totalFacturas : "→" },
    { grupo: "Día a día", clave: "flujo", etiqueta: "Flujo en vivo", descripcion: "Facturas recorriendo las etapas y avisos a responsables en tiempo real", contador: "●" },
    { grupo: "Día a día", clave: "excepciones", etiqueta: "Excepciones", descripcion: "Bloqueos y alertas por resolver", contador: vista === "excepciones" ? excepciones.length : "→" },
    { grupo: "Día a día", clave: "carga", etiqueta: "Cargar archivo", descripcion: "Subir XML, ZIP, PDF, Excel o CSV", contador: "↑" },
    { grupo: "Día a día", clave: "verdad", etiqueta: "Fuente de verdad", descripcion: "Expediente por factura, evidencia y descartes", contador: "" },
    { grupo: "Cierre mensual", clave: "iva", etiqueta: "Libro de IVA", descripcion: "IVA causado, acreditable y no acreditable", contador: "" },
    { grupo: "Cierre mensual", clave: "banco", etiqueta: "Banco", descripcion: "Conciliación bancaria de pagos", contador: "" },
    { grupo: "SAT", clave: "sat", etiqueta: "SAT / PAC", descripcion: "Descargas con e.firma, programación mensual y estatus", contador: "" },
    { grupo: "Conexiones", clave: "puente", etiqueta: "Puente", descripcion: "Enlace con el servicio de Contabilidad", contador: "" },
    ...(puedeEditar
      ? [
          { grupo: "Conexiones", clave: "correo" as Vista, etiqueta: "Correo entrante", descripcion: "Buzones IMAP, estado de la revisión y prueba de conexión", contador: "" },
          { grupo: "Conexiones", clave: "webhooks" as Vista, etiqueta: "Webhooks", descripcion: "Avisos firmados al ERP, prueba y entregas", contador: "" },
        ]
      : []),
  ];
  const navegacionContabilidad: Array<{ grupo: string; clave: Vista; etiqueta: string; descripcion: string; contador: string | number }> = [
    { grupo: "Cierre mensual", clave: "contabilidad", etiqueta: "Resultados", descripcion: "Estado de resultados, pólizas, cola de dudas, catálogo, reglas y alertas", contador: "" },
    { grupo: "Cierre mensual", clave: "iva", etiqueta: "Libro de IVA", descripcion: "Libro de IVA calculado en Auditoría, con su huella y avisos", contador: "" },
    { grupo: "Cierre mensual", clave: "banco", etiqueta: "Banco", descripcion: "Conciliación bancaria de solo lectura calculada en Auditoría", contador: "" },
    { grupo: "Día a día", clave: "carga", etiqueta: "Cargar archivo", descripcion: "Subir XML, ZIP o CSV de facturas", contador: "↑" },
    { grupo: "SAT", clave: "sat", etiqueta: "SAT / PAC", descripcion: "Descarga masiva con e.firma, programación mensual y estatus", contador: "" },
    { grupo: "Conexiones", clave: "puente", etiqueta: "Puente", descripcion: "Enlace con el servicio de Auditoría", contador: "" },
  ];
  const navegacion = ES_AUDITORIA ? navegacionAuditoria : navegacionContabilidad;

  return (
    <div className={menuColapsado ? "app menu-colapsado" : "app"}>
      <aside className="lateral">
        <div className="lateral-cabecera">
          <div className="marca">
            <div className="logo">{MARCA.iniciales}</div>
            <div className="marca-texto">
              <strong>{MARCA.nombre}</strong>
              <span>{MARCA.subtitulo}</span>
            </div>
          </div>
          <button
            type="button"
            className="menu-toggle"
            onClick={alternarMenu}
            aria-label={menuColapsado ? "Expandir menú" : "Contraer menú"}
            aria-expanded={!menuColapsado}
            title={menuColapsado ? "Expandir menú" : "Contraer menú"}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              {menuColapsado ? <path d="M9 6l6 6-6 6" /> : <path d="M15 6l-6 6 6 6" />}
            </svg>
          </button>
        </div>
        <nav className="nav" aria-label="Secciones de la mesa de trabajo">
          {navegacion.map((item, indice) => (
            <Fragment key={item.clave}>
              {(indice === 0 || navegacion[indice - 1].grupo !== item.grupo) && (
                <span className="nav-grupo">{item.grupo}</span>
              )}
              <button
                className={vista === item.clave ? "nav-item activo" : "nav-item"}
                onClick={() => setVista(item.clave)}
                aria-label={item.etiqueta}
                title={item.descripcion}
                aria-current={vista === item.clave ? "page" : undefined}
              >
                <IconoNav vista={item.clave} />
                <span className="nav-item-texto">{item.etiqueta}</span>
                <em>{item.contador}</em>
              </button>
            </Fragment>
          ))}
        </nav>
        <div className="lateral-pie">
          <button
            type="button"
            className="cuenta-tarjeta"
            onClick={() => setCuentaAbierta(true)}
            aria-haspopup="dialog"
            aria-expanded={cuentaAbierta}
            aria-label={`Cuenta y sesión de ${sesion.usuario.nombre}`}
            title="Ver cuenta y sesión"
          >
            <span className="usuario-avatar" aria-hidden="true">{iniciales(sesion.usuario.nombre)}</span>
            <span className="cuenta-tarjeta-texto">
              <strong>{sesion.usuario.nombre}</strong>
              <span>{sesion.usuario.rol} · Cuenta y sesión</span>
            </span>
            <svg className="cuenta-tarjeta-flecha" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M9 6l6 6-6 6" />
            </svg>
          </button>
        </div>
      </aside>

      {cuentaAbierta && (
        <div className="cuenta-modal-fondo" role="presentation" onClick={() => setCuentaAbierta(false)}>
          <section
            className="cuenta-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="cuenta-modal-titulo"
            onClick={(evento) => evento.stopPropagation()}
          >
            <header className="cuenta-modal-cab">
              <div>
                <h2 id="cuenta-modal-titulo">Cuenta y sesión</h2>
                <p>Empresa, usuario, servidor y actualización de la app.</p>
              </div>
              <button type="button" className="cuenta-modal-cerrar" onClick={() => setCuentaAbierta(false)} aria-label="Cerrar cuenta y sesión">
                ×
              </button>
            </header>
            <div className="cuenta-panel">
              <div className="empresa-chip" title={`${sesion.empresa.nombre} · ${sesion.empresa.rfc}`}>
                <strong>{sesion.empresa.nombre}</strong>
                <span className="mono">{sesion.empresa.rfc}</span>
              </div>
              <div className="usuario-chip" title={`${sesion.usuario.nombre} · ${sesion.usuario.rol}`}>
                <div className="usuario-avatar" aria-hidden="true">{iniciales(sesion.usuario.nombre)}</div>
                <div className="usuario-texto">
                  <strong>{sesion.usuario.nombre}</strong>
                  <span>{sesion.usuario.email} · {sesion.usuario.rol}</span>
                </div>
              </div>
              <div className="servidor-chip" title={config.servidor}>{config.servidor.replace(/^https?:\/\//, "")}</div>
              <OtaActualizacion servidor={config.servidor} variante="login" />
              <button
                className="boton boton-fantasma boton-ancho boton-salir"
                onClick={() => {
                  setCuentaAbierta(false);
                  void salir();
                }}
                aria-label="Cerrar sesión"
                title="Cerrar sesión"
              >
                <svg className="boton-icono" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M10 5H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h4" />
                  <path d="M15 8l4 4-4 4" />
                  <path d="M19 12H9" />
                </svg>
                <span className="boton-texto">Cerrar sesión</span>
              </button>
            </div>
          </section>
        </div>
      )}

      <main className="principal">
        <header className="cabecera">
          <div>
            <span className="migas">{MARCA.nombre} / {MARCA.subtitulo} / {titulos[vista].titulo}</span>
            <h1>{titulos[vista].titulo}</h1>
            <p>{titulos[vista].sub}</p>
          </div>
          <button className="boton boton-secundario" onClick={() => (vista === "carga" ? setRecargaTrabajos((r) => r + 1) : setRecarga((r) => r + 1))} disabled={cargando}>
            {cargando ? "Actualizando…" : "Actualizar"}
          </button>
        </header>

        {aviso && <div className="aviso aviso-info">{aviso}</div>}

        {vista === "facturas" && (
          <section className="panel">
            <div className="filtros">
              <div className="grupo-chips">
                {[
                  ["", "Todas"],
                  ["EXCEPCION", "Con excepción"],
                  ["LISTO", "Listas"],
                  ["SIN_AUDITORIA", "Sin auditar"],
                ].map(([valor, etiqueta]) => (
                  <button key={valor} className={filtroEstado === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltroEstado(valor)}>
                    {etiqueta}
                  </button>
                ))}
              </div>
              <form
                className="buscador"
                onSubmit={(e) => {
                  e.preventDefault();
                  setTextoAplicado(texto);
                }}
              >
                <input value={texto} onChange={(e) => setTexto(e.target.value)} placeholder="Buscar por emisor, RFC o UUID" />
                <button className="boton boton-secundario" type="submit">Buscar</button>
              </form>
            </div>
            {errorBandeja && (
              <div className="aviso aviso-error espacio-arriba" role="alert">
                {errorBandeja}{" "}
                <button type="button" className="boton boton-secundario" onClick={() => setRecarga((r) => r + 1)}>
                  Reintentar
                </button>
              </div>
            )}
            <div className="tabla-envoltura">
              <table className="tabla">
                <thead>
                  <tr>
                    <th>Fecha</th>
                    <th>Proveedor</th>
                    <th>UUID</th>
                    <th className="der">Total</th>
                    <th>Estado</th>
                    <th className="der">Bloqueos</th>
                    <th className="der">Hallazgos</th>
                  </tr>
                </thead>
                <tbody>
                  {facturas.map((f) => (
                    <tr key={f.uuid_cfdi} className="fila-click" onClick={() => abrirDetalle(f.uuid_cfdi)}>
                      <td>{fechaCorta(f.fecha)}</td>
                      <td>
                        <strong>{f.nombre_emisor}</strong>
                        <div className="mono subtexto">{f.rfc_emisor}</div>
                      </td>
                      <td className="mono">{f.uuid_cfdi.slice(0, 8)}…</td>
                      <td className="der"><Importe valor={f.total} moneda={f.moneda} /></td>
                      <td>
                        <span className={claseEstado(f.estado_auditoria)}>{f.estado_auditoria.replace("_", " ")}</span>
                        {f.fuente_estado === "manual" && (
                          <> <span className="chip chip-warn" title={f.ajuste_manual ? `Manual: ${f.ajuste_manual.motivo} · ${f.ajuste_manual.creado_por?.email || "usuario"} · ${fechaHora(f.ajuste_manual.creado_en)}` : "Resultado manual"}>manual</span></>
                        )}
                        {f.regreso_revision && (
                          <> <span className="chip chip-bad" title={f.regreso_revision.aviso || "Regresó a revisión por un bloqueo posterior"}>revisión</span></>
                        )}
                        {f.cambio_despues_ajuste && !f.regreso_revision && (
                          <> <span className="chip chip-bad" title={f.aviso_cambio_ajuste || "Cambio después del ajuste manual"}>cambio tras ajuste</span></>
                        )}
                      </td>
                      <td className="der">{f.bloqueos_abiertos > 0 ? <span className="chip chip-bad">{f.bloqueos_abiertos}</span> : <span className="chip chip-ok">0</span>}</td>
                      <td className="der">{f.hallazgos}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {cargando && facturas.length === 0 && !errorBandeja && (
                <div className="vacio">
                  <strong>Cargando…</strong>
                  <span>Consultando las facturas de este filtro.</span>
                </div>
              )}
              {!cargando && !errorBandeja && facturas.length === 0 && (
                <div className="vacio">
                  <strong>No hay facturas con este filtro.</strong>
                  <span>Sube un XML o ZIP desde «Cargar archivo» para empezar.</span>
                </div>
              )}
            </div>
          </section>
        )}

        {vista === "excepciones" && (
          <section className="panel">
            <div className="filtros">
              <div className="grupo-chips">
                {[
                  ["abierto", "Abiertas"],
                  ["en_revision", "En revisión"],
                  ["resuelto", "Resueltas"],
                  ["aceptado", "Aceptadas"],
                  ["todos", "Todas"],
                ].map(([valor, etiqueta]) => (
                  <button key={valor} className={filtroExcEstado === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltroExcEstado(valor)}>
                    {etiqueta}
                  </button>
                ))}
              </div>
              <select value={filtroCausante} onChange={(e) => setFiltroCausante(e.target.value)} className="select">
                <option value="">Todos los responsables</option>
                <option value="proveedor">Proveedor</option>
                <option value="interno">Interno</option>
                <option value="fiscalista">Fiscalista</option>
                <option value="sistema">Sistema</option>
              </select>
            </div>
            {!cargando && excepciones.length === 0 && (
              <div className="vacio">
                <strong>Sin excepciones en este estado.</strong>
                <span>Buen momento para revisar la bandeja o tomar un café.</span>
              </div>
            )}
            <div className="excepciones">
              {excepciones.map((x) => (
                <article key={x.id} className="excepcion-card">
                  <div className="excepcion-cabecera">
                    <div className="excepcion-titulo">
                      <span className={claseEstado(x.gravedad)}>{x.gravedad}</span>
                      <strong className="mono">{x.codigo}</strong>
                      <span className="chip chip-muted">{x.gate}</span>
                      <span className={claseEstado(x.estado)}>{x.estado.replace("_", " ")}</span>
                    </div>
                    <button className="boton boton-fantasma" onClick={() => abrirDetalle(x.factura.uuid_cfdi)}>
                      Abrir factura →
                    </button>
                  </div>
                  <p className="excepcion-mensaje">{x.mensaje}</p>
                  <div className="excepcion-factura">
                    <span><strong>{x.factura.nombre_emisor}</strong> · {x.factura.uuid_cfdi.slice(0, 8)}… · {fechaCorta(x.factura.fecha)}</span>
                    <Importe valor={x.factura.total} moneda={x.factura.moneda} />
                  </div>
                  <dl className="excepcion-datos">
                    <div><dt>Esperado</dt><dd>{x.esperado || "—"}</dd></div>
                    <div><dt>Encontrado</dt><dd>{x.encontrado || "—"}</dd></div>
                    <div><dt>Causante</dt><dd>{x.causante || "—"}</dd></div>
                    {x.accion && <div><dt>Acción</dt><dd>{x.accion}</dd></div>}
                    {x.nota && <div><dt>Nota</dt><dd>{x.nota}</dd></div>}
                  </dl>
                  {puedeEditar && (
                    <div className="acciones-excepcion">
                      <input
                        placeholder="Nota para el expediente (opcional)"
                        value={notas[x.id] || ""}
                        onChange={(e) => setNotas({ ...notas, [x.id]: e.target.value })}
                      />
                      <button className="boton boton-secundario" disabled={guardandoExc === x.id} onClick={() => actualizarExcepcion(x.id, "en_revision")}>
                        En revisión
                      </button>
                      <button className="boton boton-primario" disabled={guardandoExc === x.id} onClick={() => actualizarExcepcion(x.id, "resuelto")}>
                        Resolver
                      </button>
                    </div>
                  )}
                </article>
              ))}
            </div>
          </section>
        )}

        {vista === "carga" && (
          <section className="panel">
            <label className={subiendo ? "dropzone dropzone-ocupada" : "dropzone"}>
              <input
                type="file"
                multiple
                accept=".xml,.zip,.pdf,.xlsx,.xlsm,.csv,.tsv"
                disabled={subiendo}
                onChange={(e) => {
                  void subirArchivos(e.target.files);
                  e.target.value = "";
                }}
              />
              <div className="dropzone-icono">↑</div>
              <strong>{subiendo ? "Subiendo archivos…" : "Arrastra o elige archivos para cargar"}</strong>
              <span>XML, ZIP de descarga masiva, PDF, Excel o CSV. Tamaño máximo configurable en el servidor.</span>
            </label>
            <div className="nota-worker">
              El archivo se guarda por empresa y entra a la cola. El <strong>worker</strong> lo procesa y aquí verás el resultado; luego podrás abrirlo en la bandeja.
            </div>
            <h3 className="subtitulo">Trabajos recientes</h3>
            {trabajos.length === 0 && (
              <div className="vacio">
                <strong>Todavía no hay trabajos.</strong>
                <span>Sube tu primer XML para verlo auditado.</span>
              </div>
            )}
            <div className="trabajos">
              {trabajos.map((t) => {
                const esRevisionCorreo = t.tipo === "correo" || Boolean(t.resultado?.correo_config_id);
                const tituloTrabajo = esRevisionCorreo
                  ? `Revisión de correo · ${t.resultado?.nombre || "buzón"}`
                  : t.parametros.nombre_original || "Archivo";
                return (
                  <article key={t.id} className="trabajo-card">
                    <div className="trabajo-fila">
                      <div>
                        <strong>{tituloTrabajo}</strong>
                        <span className="subtexto"> · {fechaHora(t.creado_en)}</span>
                      </div>
                      <span className={claseEstado(t.estado)}>{t.estado}</span>
                    </div>
                    {(t.estado === "pendiente" || t.estado === "procesando") && (
                      <div className="barra"><div className="barra-relleno" style={{ width: `${Math.max(6, t.progreso)}%` }} /></div>
                    )}
                    {t.estado === "terminado" && t.resultado && (
                      <div className="trabajo-resultado">
                        {esRevisionCorreo ? (
                          <>
                            <span><strong>{t.resultado.mensajes ?? 0}</strong> mensaje(s) revisado(s)</span>
                            {(t.resultado.encolados ?? 0) > 0 && <span><strong>{t.resultado.encolados}</strong> factura(s) encolada(s)</span>}
                            {(t.resultado.cuarentena ?? 0) > 0 && <span><strong>{t.resultado.cuarentena}</strong> en cuarentena</span>}
                          </>
                        ) : (
                          <>
                            <span><strong>{t.resultado.facturas_guardadas}</strong> factura(s)</span>
                            {ES_AUDITORIA ? (
                              <>
                                <span><strong>{t.resultado.auditorias_guardadas}</strong> auditoría(s)</span>
                                <span><strong>{t.resultado.hallazgos_guardados}</strong> hallazgo(s)</span>
                              </>
                            ) : (
                              (t.resultado.contabilidad || []).slice(0, 2).map((p) => (
                                <span key={`${p.anio}-${p.mes}`}>
                                  <strong>{p.preguntas_abiertas ?? 0}</strong> duda(s) · <strong>{p.pendientes ?? 0}</strong> pendiente(s) · {String(p.mes).padStart(2, "0")}/{p.anio}
                                </span>
                              ))
                            )}
                            {t.resultado.omitidos?.length > 0 && <span className="chip chip-warn">{t.resultado.omitidos.length} omitido(s)</span>}
                            {(t.resultado.tardias?.length ?? 0) > 0 && <span className="chip chip-warn">{t.resultado.tardias?.length} tardía(s) de un periodo cerrado</span>}
                            {t.resultado.facturas_guardadas > 0 && (
                              <button
                                className="boton boton-secundario"
                                onClick={() => {
                                  setVista(ES_AUDITORIA ? "facturas" : "contabilidad");
                                  setRecarga((r) => r + 1);
                                }}
                              >
                                {ES_AUDITORIA ? "Ver en bandeja →" : "Ver resultados →"}
                              </button>
                            )}
                          </>
                        )}
                      </div>
                    )}
                    {t.estado === "fallido" && <div className="aviso aviso-error">{t.error || "El trabajo falló sin detalle."}</div>}
                    {t.estado === "terminado" && t.resultado?.omitidos?.slice(0, 3).map((m, i) => (
                      <div key={i} className="nota">Omitido: {m}</div>
                    ))}
                    {t.estado === "terminado" && t.resultado?.tardias?.slice(0, 5).map((x, i) => (
                      <div key={`tard-${i}`} className="nota">
                        Tardía: {x.nombre} · {x.uuid_cfdi} · {x.motivo}
                      </div>
                    ))}
                  </article>
                );
              })}
            </div>
          </section>
        )}

        {vista === "flujo" && (
          <FlujoVista
            servidor={config.servidor}
            token={sesion.token}
            rol={sesion.usuario.rol}
            emailUsuario={sesion.usuario.email}
            recarga={recarga}
            alAbrirFactura={abrirDetalle}
          />
        )}
        {vista === "monitoreo" && ES_AUDITORIA && (
          <MonitoreoVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
        )}
        {vista === "control" && ES_AUDITORIA && (
          <ControlManualVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
        )}
        {vista === "analisis" && ES_AUDITORIA && (
          <AnalisisVista servidor={config.servidor} token={sesion.token} recarga={recarga} />
        )}
        {vista === "sat" && <SatVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "iva" && (ES_AUDITORIA
          ? <IvaVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
          : <IvaContabilidadVista servidor={config.servidor} token={sesion.token} recarga={recarga} />)}
        {vista === "banco" && (ES_AUDITORIA
          ? <BancoVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
          : <BancoContabilidadVista servidor={config.servidor} token={sesion.token} recarga={recarga} />)}
        {vista === "contabilidad" && <ContabilidadVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "verdad" && <VerdadVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "puente" && <PuenteVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "correo" && ES_AUDITORIA && (
          <CorreoEntranteVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
        )}
        {vista === "webhooks" && ES_AUDITORIA && (
          <WebhooksVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />
        )}
      </main>

      {detalle && (
        <DetalleDrawer
          servidor={config.servidor}
          token={sesion.token}
          detalle={detalle}
          rol={sesion.usuario.rol}
          alCerrar={() => {
            setDetalle(null);
            setRecarga((r) => r + 1);
          }}
          alActualizar={() => {
            setRecarga((r) => r + 1);
            void abrirDetalle(detalle.factura.uuid_cfdi);
          }}
        />
      )}
    </div>
  );
}
