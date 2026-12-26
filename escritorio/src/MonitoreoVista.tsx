import { useCallback, useEffect, useRef, useState } from "react";
import { descargarArchivo, pedir, registrarCopiaHoja } from "./api";
import { EtiquetaEstado, mensajeDe } from "./comun";
import { duracion, horaLocal, horasTexto, textoError } from "./panelesComun";
import HojaCalculo, { type CeldaPie, type ColumnaHoja, type EstadoExportacionHoja, type FilaHoja, type OrdenHoja } from "./HojaCalculo";
import TotalesGrupos, { type TotalesBase } from "./TotalesGrupos";
import "./paneles.css";

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];
const LIMITE_CFDI = 100;
const ETAPAS_ORDEN = ["recepcion", "lectura", "g1", "g2", "g3", "g4", "g5", "g6", "dictamen"];

type EtapaMetrica = {
  etapa: string;
  nombre: string;
  en_espera: number;
  en_proceso: number;
  terminadas: number;
  con_alerta: number;
  con_error: number;
  tiempo_promedio_seg: number | null;
  mas_atrasada: null | {
    uuid_cfdi: string;
    etapa_actual: string;
    estado_actual: string;
    desde: string;
    horas: number;
    nombre_emisor: string;
    rfc_emisor: string;
    total: string;
    moneda: string;
  };
};

type Alerta = {
  codigo: string;
  gravedad: string;
  etapa: string | null;
  uuid_cfdi?: string;
  mensaje: string;
  desde: string | null;
};

type Monitoreo = {
  servidor_ahora: string;
  parametros: { umbral_etapa_minutos: number; umbral_worker_segundos: number };
  worker: {
    servicio: string;
    latido_en: string | null;
    edad_segundos: number | null;
    reportando: boolean;
    umbral_segundos: number;
  };
  datos_recientes: boolean;
  ultimo_evento_en: string | null;
  estado_general: string;
  alertas: Alerta[];
  etapas: EtapaMetrica[];
  resumen: {
    total_facturas: number;
    en_proceso: number;
    terminadas: number;
    con_alerta: number;
    con_error: number;
    trabajos_pendientes: number;
    trabajos_procesando: number;
  };
};

type CfdiMonitoreo = {
  uuid_cfdi: string;
  tipo: string;
  fecha: string;
  nombre_emisor: string;
  rfc_emisor: string;
  rfc_receptor: string;
  lado: "emitidas" | "recibidas" | "sin_lado";
  lado_etiqueta?: string;
  total: string;
  moneda: string;
  estatus_sat_visible: "sin_consultar" | "vigente" | "cancelada" | "no_encontrada";
  sat_consultado_en: string | null;
  etapa_actual: string;
  etapa_nombre: string;
  estado_etapa: string;
  estado_etiqueta: string;
  etiqueta: string;
  detalle: string;
  ultimo_evento_en: string | null;
  horas_atraso: number | null;
  atrasada: boolean;
  terminada: boolean;
  estado_paso: string;
  estado_paso_etiqueta: string;
  ultimo_evento_paso_en: string | null;
};

type TotalesCfdi = TotalesBase & {
  cfdi: number;
  por_etapa: Record<string, number>;
  con_alerta: number;
  con_error: number;
  atrasadas: number;
};

type RespuestaCfdi = {
  servidor_ahora: string;
  cfdi: CfdiMonitoreo[];
  total: number;
  pagina: number;
  limite: number;
  paginas: number;
  orden: OrdenHoja;
  totales: TotalesCfdi;
};

type EventoRecorrido = {
  id: number;
  etapa: string;
  estado: string;
  etiqueta: string | null;
  detalle: string | null;
  hora: string | null;
  resultado: string;
  motivo: string | null;
};

type Recorrido = {
  factura: {
    uuid_cfdi: string;
    rfc_emisor: string;
    nombre_emisor: string;
    fecha: string | null;
    total: string | null;
    moneda: string;
  };
  recorrido: EventoRecorrido[];
  resultado_automatico: null | { estado: string; cuenta: string | null; ejecutada_en: string | null; bloqueos: number; alertas: number };
  resultado_efectivo: {
    estado: string;
    cuenta: string | null;
    fuente_estado: string;
    fuente_cuenta: string;
    vigente: string;
  };
};

const NOMBRES_ETAPA: Record<string, string> = {
  recepcion: "Recepción",
  lectura: "Lectura",
  g1: "G1 Integridad",
  g2: "G2 Vigencia",
  g3: "G3 Cuadre",
  g4: "G4 Conciliación",
  g5: "G5 Categorización",
  g6: "G6 Pre-flight",
  dictamen: "Dictamen",
};

function fechaDiaMesAnio(iso: string | null | undefined): string {
  if (!iso) return "—";
  const partes = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!partes) return iso;
  return `${partes[3]}/${partes[2]}/${partes[1]}`;
}

function fechaHoraLocalDdMmAaaa(iso: string | null | undefined): string {
  if (!iso) return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  const dos = (valor: number) => String(valor).padStart(2, "0");
  return `${dos(fecha.getDate())}/${dos(fecha.getMonth() + 1)}/${fecha.getFullYear()} ${dos(fecha.getHours())}:${dos(fecha.getMinutes())}`;
}

function etiquetaEstatusSat(visible: string | null | undefined): string {
  if (visible === "vigente") return "Vigente";
  if (visible === "cancelada") return "Cancelada";
  if (visible === "no_encontrada") return "No encontrada";
  return "Sin consultar";
}

function etiquetaLado(f: { lado?: string; lado_etiqueta?: string }): string {
  if (f.lado_etiqueta) return f.lado_etiqueta;
  if (f.lado === "emitidas") return "Emitida";
  if (f.lado === "recibidas") return "Recibida";
  return "Sin lado";
}

function tonoEstatusSat(visible: string | null | undefined): "ok" | "peligro" | "neutro" {
  if (visible === "vigente") return "ok";
  if (visible === "cancelada" || visible === "no_encontrada") return "peligro";
  return "neutro";
}

function tonoEstadoEtapa(estado: string): "ok" | "info" | "alerta" | "peligro" | "neutro" {
  const valor = (estado || "").toLowerCase();
  if (valor === "ok" || valor === "terminado" || valor === "terminada") return "ok";
  if (valor === "error" || valor === "bloqueo" || valor === "excepcion") return "peligro";
  if (valor === "alerta") return "alerta";
  if (valor === "procesando" || valor === "en_proceso") return "info";
  return "neutro";
}

type Props = { servidor: string; token: string; rol: string; recarga: number };

function periodoMonitoreo(anio: string, mes: string): string {
  const anioLimpio = anio.trim();
  const mesLimpio = mes.trim();
  if (anioLimpio && mesLimpio) return `${anioLimpio}-${mesLimpio.padStart(2, "0")}`;
  if (anioLimpio) return anioLimpio;
  if (mesLimpio) return `mes-${mesLimpio.padStart(2, "0")}`;
  return "todos";
}

export default function MonitoreoVista({ servidor, token, rol, recarga }: Props) {
  const [datos, setDatos] = useState<Monitoreo | null>(null);
  const [error, setError] = useState("");
  const [cargando, setCargando] = useState(false);
  const [pestana, setPestana] = useState<"etapas" | "cfdi">("etapas");
  const [uuidAbierto, setUuidAbierto] = useState<string | null>(null);
  const [recorrido, setRecorrido] = useState<Recorrido | null>(null);
  const [errorDetalle, setErrorDetalle] = useState("");

  const [cfdi, setCfdi] = useState<CfdiMonitoreo[]>([]);
  const [totalesCfdi, setTotalesCfdi] = useState<TotalesCfdi | null>(null);
  const [totalCfdi, setTotalCfdi] = useState(0);
  const [paginaCfdi, setPaginaCfdi] = useState(1);
  const [paginasCfdi, setPaginasCfdi] = useState(1);
  const [cargandoCfdi, setCargandoCfdi] = useState(false);
  const [errorCfdi, setErrorCfdi] = useState("");
  const [reintentoCfdi, setReintentoCfdi] = useState(0);
  const [filtroEtapa, setFiltroEtapa] = useState("");
  const [filtroEtapaPaso, setFiltroEtapaPaso] = useState("");
  const [filtroEstado, setFiltroEstado] = useState("");
  const [texto, setTexto] = useState("");
  const [textoAplicado, setTextoAplicado] = useState("");
  const [anioC, setAnioC] = useState("");
  const [mesC, setMesC] = useState("");
  const [soloAtrasadas, setSoloAtrasadas] = useState(false);
  const [filtrosColumna, setFiltrosColumna] = useState<Record<string, string>>({});
  const [filtrosAplicados, setFiltrosAplicados] = useState<Record<string, string>>({});
  const [ordenCfdi, setOrdenCfdi] = useState<OrdenHoja>({ clave: "ultimo_evento", direccion: "desc" });
  const solicitudCfdiRef = useRef(0);
  const puedeExportar = ["administrador", "fiscalista", "auditor"].includes(rol);
  const [exportandoHoja, setExportandoHoja] = useState<"" | "etapas" | "cfdi">("");
  const [mensajeExportacion, setMensajeExportacion] = useState("");
  const [mensajeExportacionTipo, setMensajeExportacionTipo] = useState<"info" | "error">("info");

  async function exportarEtapas(estadoHoja: EstadoExportacionHoja) {
    if (!puedeExportar || exportandoHoja !== "") return;
    setMensajeExportacion("");
    if (cargando) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion("Espera a que termine la consulta de etapas para descargar el mismo estado.");
      return;
    }
    const params = new URLSearchParams();
    if (estadoHoja.busqueda.trim()) params.set("q", estadoHoja.busqueda.trim());
    if (estadoHoja.orden) {
      params.set("orden_clave", estadoHoja.orden.clave);
      params.set("orden_direccion", estadoHoja.orden.direccion);
    }
    for (const [clave, valor] of Object.entries(estadoHoja.filtros)) {
      if (valor.trim() && clave !== "abrir") params.set(`col_${clave}`, valor.trim());
    }
    setExportandoHoja("etapas");
    try {
      const datos = await descargarArchivo(
        servidor, token, `/api/v1/paneles/monitoreo/etapas/exportacion?${params.toString()}`,
      );
      setMensajeExportacionTipo("info");
      setMensajeExportacion(`Descarga lista: ${datos.nombre} (${datos.tamano} bytes).`);
    } catch (errorDescarga) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion(mensajeDe(errorDescarga));
    } finally {
      setExportandoHoja("");
    }
  }

  async function exportarCfdi() {
    if (!puedeExportar || exportandoHoja !== "") return;
    setMensajeExportacion("");
    const anioLimpio = anioC.trim();
    if (anioLimpio && !/^(19|20|21)\d{2}$/.test(anioLimpio)) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion("El año debe tener cuatro dígitos, por ejemplo 2026.");
      return;
    }
    if (cargandoCfdi) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion("Espera a que termine la consulta de CFDI para descargar el mismo filtro.");
      return;
    }
    const params = new URLSearchParams();
    params.set("orden", ordenCfdi.clave);
    params.set("direccion", ordenCfdi.direccion);
    const huso = Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Mexico_City";
    params.set("huso", huso);
    if (filtroEtapa) params.set("etapa", filtroEtapa);
    if (filtroEtapaPaso) params.set("etapa_paso", filtroEtapaPaso);
    if (filtroEstado) params.set("estado", filtroEstado);
    if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
    if (anioLimpio) params.set("anio", anioLimpio);
    if (mesC) params.set("mes", mesC);
    if (soloAtrasadas) params.set("solo_atrasadas", "true");
    for (const [clave, valor] of Object.entries(filtrosAplicados)) {
      if (valor.trim() && clave !== "abrir") params.set(`col_${clave}`, valor.trim());
    }
    setExportandoHoja("cfdi");
    try {
      const datos = await descargarArchivo(
        servidor, token, `/api/v1/paneles/monitoreo/cfdi/exportacion?${params.toString()}`,
      );
      setMensajeExportacionTipo("info");
      setMensajeExportacion(`Descarga lista: ${datos.nombre} (${datos.tamano} bytes).`);
    } catch (errorDescarga) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion(mensajeDe(errorDescarga));
    } finally {
      setExportandoHoja("");
    }
  }

  useEffect(() => {
    const temporizador = window.setTimeout(() => setFiltrosAplicados(filtrosColumna), 300);
    return () => window.clearTimeout(temporizador);
  }, [filtrosColumna]);

  const cargar = useCallback(async () => {
    setCargando(true);
    try {
      const respuesta = await pedir<Monitoreo>(servidor, token, "/api/v1/paneles/monitoreo");
      setDatos(respuesta);
      setError("");
    } catch (fallo) {
      setError(textoError(fallo));
    } finally {
      setCargando(false);
    }
  }, [servidor, token]);

  useEffect(() => {
    void cargar();
    const timer = window.setInterval(() => void cargar(), 8000);
    return () => window.clearInterval(timer);
  }, [cargar, recarga]);

  useEffect(() => {
    if (pestana !== "cfdi") {
      setCargandoCfdi(false);
      return;
    }
    const solicitud = solicitudCfdiRef.current + 1;
    solicitudCfdiRef.current = solicitud;
    let activo = true;
    const anioLimpio = anioC.trim();
    if (anioLimpio && !/^(19|20|21)\d{2}$/.test(anioLimpio)) {
      setErrorCfdi("El año debe tener cuatro dígitos, por ejemplo 2026.");
      setCfdi([]);
      setTotalesCfdi(null);
      setTotalCfdi(0);
      setPaginasCfdi(1);
      setCargandoCfdi(false);
      return () => {
        activo = false;
      };
    }
    setCargandoCfdi(true);
    setErrorCfdi("");
    const params = new URLSearchParams();
    params.set("pagina", String(paginaCfdi));
    params.set("limite", String(LIMITE_CFDI));
    params.set("orden", ordenCfdi.clave);
    params.set("direccion", ordenCfdi.direccion);
    const huso = Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Mexico_City";
    params.set("huso", huso);
    if (filtroEtapa) params.set("etapa", filtroEtapa);
    if (filtroEtapaPaso) params.set("etapa_paso", filtroEtapaPaso);
    if (filtroEstado) params.set("estado", filtroEstado);
    if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
    if (anioLimpio) params.set("anio", anioLimpio);
    if (mesC) params.set("mes", mesC);
    if (soloAtrasadas) params.set("solo_atrasadas", "true");
    for (const [clave, valor] of Object.entries(filtrosAplicados)) {
      if (valor.trim() && clave !== "abrir") params.set(`col_${clave}`, valor.trim());
    }
    const control = new AbortController();
    let vencido = false;
    const temporizador = window.setTimeout(() => {
      vencido = true;
      control.abort();
    }, 30000);
    pedir<RespuestaCfdi>(servidor, token, `/api/v1/paneles/monitoreo/cfdi?${params.toString()}`, { signal: control.signal })
      .then((respuesta) => {
        if (!activo || solicitudCfdiRef.current !== solicitud) return;
        setCfdi(respuesta.cfdi);
        setTotalesCfdi(respuesta.totales);
        setTotalCfdi(respuesta.total);
        setPaginasCfdi(respuesta.paginas || 1);
      })
      .catch((fallo) => {
        if (!activo || solicitudCfdiRef.current !== solicitud) return;
        setCfdi([]);
        setTotalesCfdi(null);
        setTotalCfdi(0);
        setPaginasCfdi(1);
        if (vencido) {
          setErrorCfdi("La lista de CFDI tardó más de 30 segundos en responder. Revisa la conexión e inténtalo de nuevo.");
        } else {
          setErrorCfdi(mensajeDe(fallo));
        }
      })
      .finally(() => {
        window.clearTimeout(temporizador);
        if (activo && solicitudCfdiRef.current === solicitud) setCargandoCfdi(false);
      });
    return () => {
      activo = false;
      window.clearTimeout(temporizador);
      control.abort();
    };
  }, [pestana, servidor, token, recarga, reintentoCfdi, paginaCfdi, ordenCfdi, filtroEtapa, filtroEtapaPaso, filtroEstado, textoAplicado, anioC, mesC, soloAtrasadas, filtrosAplicados]);

  async function abrirFactura(uuid: string) {
    setUuidAbierto(uuid);
    setRecorrido(null);
    setErrorDetalle("");
    try {
      const respuesta = await pedir<Recorrido>(servidor, token, `/api/v1/paneles/monitoreo/facturas/${encodeURIComponent(uuid)}`);
      setRecorrido(respuesta);
    } catch (fallo) {
      setErrorDetalle(textoError(fallo));
    }
  }

  function abrirEtapa(etapa: string) {
    // B-3: "Ver CFDI" de una etapa lista las que pasaron por esa etapa, no sólo
    // las que tienen esa etapa como actual.
    setFiltroEtapaPaso(etapa);
    setFiltroEtapa("");
    setFiltroEstado("");
    setTexto("");
    setTextoAplicado("");
    setAnioC("");
    setMesC("");
    setSoloAtrasadas(false);
    setFiltrosColumna({});
    setFiltrosAplicados({});
    setPaginaCfdi(1);
    setPestana("cfdi");
  }

  function limpiarFiltrosCfdi() {
    setPaginaCfdi(1);
    setFiltroEtapa("");
    setFiltroEtapaPaso("");
    setFiltroEstado("");
    setTexto("");
    setTextoAplicado("");
    setAnioC("");
    setMesC("");
    setSoloAtrasadas(false);
    setFiltrosColumna({});
    setFiltrosAplicados({});
  }

  if (!datos) {
    return (
      <section className="panel-vista">
        <div className="aviso">{error || (cargando ? "Consultando el monitoreo…" : "Sin datos del monitoreo.")}</div>
        {error && <button className="boton boton-secundario" onClick={() => void cargar()}>Reintentar</button>}
      </section>
    );
  }

  const alertas = datos.alertas || [];
  const hayFiltrosCfdi =
    filtroEtapa !== "" ||
    filtroEtapaPaso !== "" ||
    filtroEstado !== "" ||
    texto !== "" ||
    textoAplicado !== "" ||
    anioC.trim() !== "" ||
    mesC !== "" ||
    soloAtrasadas ||
    Object.values(filtrosColumna).some((valor) => valor.trim() !== "");

  const columnasEtapas: ColumnaHoja[] = [
    {
      clave: "nombre",
      etiqueta: "Etapa",
      ancho: 160,
      ordenarValor: (f) => ETAPAS_ORDEN.indexOf(f.etapa as string),
      valor: (f) => f.nombre,
      render: (f) => <strong>{f.nombre}</strong>,
    },
    { clave: "en_espera", etiqueta: "En espera", ancho: 88, alinear: "der", tipo: "numero" },
    { clave: "en_proceso", etiqueta: "En proceso", ancho: 90, alinear: "der", tipo: "numero" },
    { clave: "terminadas", etiqueta: "Terminadas", ancho: 96, alinear: "der", tipo: "numero" },
    {
      clave: "con_alerta",
      etiqueta: "Con alerta",
      ancho: 96,
      alinear: "der",
      tipo: "numero",
      valor: (f) => String(f.con_alerta),
      render: (f) =>
        f.con_alerta > 0 ? (
          <EtiquetaEstado valor="ALERTA" tono="alerta" etiqueta={String(f.con_alerta)} titulo={`${f.con_alerta} CFDI con alerta`} />
        ) : (
          "0"
        ),
    },
    {
      clave: "con_error",
      etiqueta: "Con error",
      ancho: 92,
      alinear: "der",
      tipo: "numero",
      valor: (f) => String(f.con_error),
      render: (f) =>
        f.con_error > 0 ? (
          <EtiquetaEstado valor="ERROR" tono="peligro" etiqueta={String(f.con_error)} titulo={`${f.con_error} CFDI con error`} />
        ) : (
          "0"
        ),
    },
    {
      clave: "tiempo_promedio_seg",
      etiqueta: "Promedio",
      ancho: 94,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => f.tiempo_promedio_seg,
      filtrarValor: (f) => duracion(f.tiempo_promedio_seg),
      valor: (f) => duracion(f.tiempo_promedio_seg),
    },
    {
      clave: "mas_atrasada",
      etiqueta: "Más atrasada",
      ancho: 250,
      envolver: true,
      tipo: "numero",
      ordenarValor: (f) => f.mas_atrasada?.horas ?? null,
      filtrarValor: (f) =>
        f.mas_atrasada ? `${horasTexto(f.mas_atrasada.horas)} ${f.mas_atrasada.nombre_emisor} ${f.mas_atrasada.rfc_emisor}` : "Sin pendientes",
      valor: (f) => (f.mas_atrasada ? `${horasTexto(f.mas_atrasada.horas)} · ${f.mas_atrasada.nombre_emisor || f.mas_atrasada.uuid_cfdi.slice(0, 8)}` : "Sin pendientes"),
      render: (f) =>
        f.mas_atrasada ? (
          <>
            <EtiquetaEstado valor="ATRASADA" tono="alerta" etiqueta={horasTexto(f.mas_atrasada.horas)} />
            <span className="subtexto">{f.mas_atrasada.nombre_emisor || f.mas_atrasada.uuid_cfdi.slice(0, 8)}</span>
          </>
        ) : (
          <span className="subtexto">Sin pendientes</span>
        ),
    },
    {
      clave: "abrir",
      etiqueta: "Abrir CFDI",
      ancho: 122,
      ordenable: false,
      filtrable: false,
      valor: () => "",
      render: (f) => (
        <button
          type="button"
          className="enlace"
          onClick={(evento) => {
            evento.stopPropagation();
            abrirEtapa(f.etapa as string);
          }}
        >
          Ver CFDI →
        </button>
      ),
    },
  ];

  const resumenServidor = datos.resumen;
  const pieEtapas: CeldaPie[] = [
    {
      contenido: (
        <span>
          CFDI monitoreadas <strong>{resumenServidor.total_facturas}</strong> · Pendientes{" "}
          <strong>{resumenServidor.en_proceso}</strong> (en espera + en proceso) · Terminadas{" "}
          <strong>{resumenServidor.terminadas}</strong> · Con alerta <strong>{resumenServidor.con_alerta}</strong> · Con error{" "}
          <strong>{resumenServidor.con_error}</strong> · Trabajos en cola <strong>{resumenServidor.trabajos_pendientes}</strong> ·
          Procesando <strong>{resumenServidor.trabajos_procesando}</strong>
        </span>
      ),
      colSpan: columnasEtapas.length,
    },
  ];

  const esVistaPaso = filtroEtapaPaso !== "";
  const estadoEtiquetaFila = (f: FilaHoja): string =>
    esVistaPaso
      ? (f.estado_paso ? String(f.estado_paso_etiqueta || f.estado_paso) : "Sin registro en la etapa")
      : String(f.estado_etiqueta || f.estado_etapa || "");
  const estadoRawFila = (f: FilaHoja): string =>
    esVistaPaso ? String(f.estado_paso || "") : String(f.estado_etapa || "");
  const ultimoEventoFila = (f: FilaHoja): string | null =>
    esVistaPaso ? (f.ultimo_evento_paso_en || null) : (f.ultimo_evento_en || null);

  const columnasCfdi: ColumnaHoja[] = [
    {
      clave: "fecha",
      etiqueta: "Fecha",
      ancho: 100,
      tipo: "fecha",
      ordenarValor: (f) => f.fecha || "",
      filtrarValor: (f) => `${fechaDiaMesAnio(f.fecha)} ${f.fecha || ""}`,
      valor: (f) => fechaDiaMesAnio(f.fecha),
      render: (f) => fechaDiaMesAnio(f.fecha),
    },
    {
      clave: "emisor",
      etiqueta: "Emisor",
      ancho: 240,
      envolver: true,
      ordenarValor: (f) => f.nombre_emisor || "",
      filtrarValor: (f) => f.nombre_emisor || "",
      valor: (f) => f.nombre_emisor || "",
      render: (f) => <strong>{f.nombre_emisor || "—"}</strong>,
    },
    { clave: "rfc_emisor", etiqueta: "RFC emisor", ancho: 124, ordenarValor: (f) => f.rfc_emisor || "", valor: (f) => f.rfc_emisor || "" },
    {
      clave: "lado",
      etiqueta: "Lado",
      ancho: 96,
      opcionesFiltro: ["Emitida", "Recibida", "Sin lado"],
      ordenarValor: (f) => etiquetaLado(f),
      filtrarValor: (f) => etiquetaLado(f),
      valor: (f) => etiquetaLado(f),
      render: (f) => <span>{etiquetaLado(f)}</span>,
    },
    {
      clave: "uuid",
      etiqueta: "UUID",
      ancho: 142,
      ordenarValor: (f) => f.uuid_cfdi || "",
      valor: (f) => f.uuid_cfdi || "",
      render: (f) => <span className="mono" title={f.uuid_cfdi}>{String(f.uuid_cfdi || "").slice(0, 8)}…</span>,
    },
    {
      clave: "total",
      etiqueta: "Total",
      ancho: 118,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.total || 0),
      valor: (f) => f.total || "0.00",
      render: (f) => f.total || "0.00",
    },
    { clave: "moneda", etiqueta: "Moneda", ancho: 80, ordenarValor: (f) => f.moneda || "", valor: (f) => f.moneda || "" },
    {
      clave: "estatus_sat",
      etiqueta: "Estatus SAT",
      ancho: 160,
      opcionesFiltro: ["Vigente", "Cancelada", "No encontrada", "Sin consultar"],
      ordenarValor: (f) => etiquetaEstatusSat(f.estatus_sat_visible as string),
      filtrarValor: (f) =>
        `${etiquetaEstatusSat(f.estatus_sat_visible as string)} ${fechaHoraLocalDdMmAaaa(f.sat_consultado_en as string)}`.trim(),
      valor: (f) => etiquetaEstatusSat(f.estatus_sat_visible as string),
      render: (f) => (
        <div className="estatus-sat-celda">
          <EtiquetaEstado
            valor={String(f.estatus_sat_visible || "sin_consultar")}
            tono={tonoEstatusSat(f.estatus_sat_visible as string)}
            etiqueta={etiquetaEstatusSat(f.estatus_sat_visible as string)}
          />
          <span className="subtexto">
            {f.sat_consultado_en
              ? `Consulta ${fechaHoraLocalDdMmAaaa(f.sat_consultado_en as string)}`
              : "Sin consulta al SAT"}
          </span>
        </div>
      ),
    },
    {
      clave: "etapa",
      etiqueta: "Etapa actual",
      ancho: 140,
      ordenarValor: (f) => ETAPAS_ORDEN.indexOf(String(f.etapa_actual || "")),
      valor: (f) => f.etapa_nombre || f.etapa_actual,
    },
    {
      clave: "estado",
      etiqueta: "Estado en etapa",
      ancho: 136,
      ordenarValor: (f) => estadoEtiquetaFila(f),
      filtrarValor: (f) => `${estadoRawFila(f)} ${estadoEtiquetaFila(f)} ${esVistaPaso ? (f.detalle_paso || "") : (f.detalle || "")}`,
      valor: (f) => estadoEtiquetaFila(f),
      render: (f) => (
        <EtiquetaEstado
          valor={estadoRawFila(f) || estadoEtiquetaFila(f)}
          tono={tonoEstadoEtapa(estadoRawFila(f))}
          etiqueta={estadoEtiquetaFila(f)}
          titulo={
            (esVistaPaso ? String(f.detalle_paso || f.etiqueta_paso || "") : String(f.detalle || f.etiqueta || "")) || undefined
          }
        />
      ),
    },
    {
      clave: "ultimo_evento",
      etiqueta: "Último evento",
      ancho: 158,
      tipo: "fecha",
      ordenarValor: (f) => ultimoEventoFila(f) || "",
      filtrarValor: (f) => `${fechaHoraLocalDdMmAaaa(ultimoEventoFila(f))} ${ultimoEventoFila(f) || ""}`,
      valor: (f) => (ultimoEventoFila(f) ? fechaHoraLocalDdMmAaaa(ultimoEventoFila(f)) : "—"),
    },
    {
      clave: "atraso",
      etiqueta: "Atraso",
      ancho: 122,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => f.horas_atraso,
      filtrarValor: (f) =>
        f.horas_atraso === null || f.horas_atraso === undefined
          ? "—"
          : `${f.atrasada ? "Atrasada" : f.terminada ? "Terminada" : "Al día"} ${horasTexto(f.horas_atraso)} ${Number(f.horas_atraso).toFixed(1).replace(/\.0$/, "")} h`,
      valor: (f) => (f.horas_atraso === null || f.horas_atraso === undefined ? "—" : horasTexto(f.horas_atraso)),
      render: (f) =>
        f.atrasada ? (
          <EtiquetaEstado valor="ATRASADA" tono="alerta" etiqueta={`Atrasada · ${horasTexto(f.horas_atraso)}`} />
        ) : f.horas_atraso === null || f.horas_atraso === undefined ? (
          <span className="subtexto">—</span>
        ) : (
          horasTexto(f.horas_atraso)
        ),
    },
    {
      clave: "abrir",
      etiqueta: "Abrir",
      ancho: 118,
      ordenable: false,
      filtrable: false,
      valor: () => "",
      render: (f) => (
        <button
          type="button"
          className="enlace"
          onClick={(evento) => {
            evento.stopPropagation();
            void abrirFactura(f.uuid_cfdi as string);
          }}
        >
          Abrir recorrido →
        </button>
      ),
    },
  ];

  const pieCfdi: CeldaPie[] = [
    {
      contenido: (
        <div>
          <div className="totales-resumen-linea">
            <strong>Totales filtrados: {totalesCfdi?.cfdi ?? totalCfdi} CFDI</strong>
            <span>Con alerta <strong>{totalesCfdi?.con_alerta ?? 0}</strong></span>
            <span>Con error <strong>{totalesCfdi?.con_error ?? 0}</strong></span>
            <span>Atrasadas <strong>{totalesCfdi?.atrasadas ?? 0}</strong></span>
          </div>
          <TotalesGrupos totales={totalesCfdi} compacto />
        </div>
      ),
      colSpan: columnasCfdi.length,
    },
  ];

  const inicioCfdi = totalCfdi === 0 ? 0 : (paginaCfdi - 1) * LIMITE_CFDI + 1;
  const finCfdi = totalCfdi === 0 ? 0 : Math.min(totalCfdi, (paginaCfdi - 1) * LIMITE_CFDI + cfdi.length);

  return (
    <section className="panel-vista monitoreo-vista">
      <div className="panel-barra">
        <div className={`panel-estado panel-estado-${datos.worker.reportando && datos.datos_recientes ? "ok" : "alerta"}`}>
          <strong>{datos.worker.reportando ? "Worker reportando" : "Worker sin latido"}</strong>
          <span>
            {datos.worker.latido_en
              ? `Último latido ${horaLocal(datos.worker.latido_en)}${datos.worker.edad_segundos !== null ? ` (hace ${duracion(datos.worker.edad_segundos)})` : ""}`
              : "Sin latido registrado"}
          </span>
        </div>
        <div className={`panel-estado panel-estado-${datos.datos_recientes ? "ok" : "alerta"}`}>
          <strong>{datos.datos_recientes ? "Datos recientes" : "Sin datos recientes"}</strong>
          <span>Último evento: {horaLocal(datos.ultimo_evento_en)}</span>
        </div>
        <div className="panel-barra-acciones">
          <span className="panel-nota">Se actualiza cada 8 s. {rol === "auditor" || rol === "capturista" ? "Vista de solo lectura." : "Umbral de etapa: " + datos.parametros.umbral_etapa_minutos + " min."}</span>
          <button className="boton boton-secundario" onClick={() => void cargar()} disabled={cargando}>{cargando ? "Actualizando…" : "Actualizar"}</button>
        </div>
      </div>

      {error && <div className="aviso aviso-error" role="alert">{error}</div>}
      {alertas.length > 0 && (
        <div className="panel-alertas" role="alert">
          <div className="panel-titulo-fila">
            <h3>Alertas activas</h3>
            <span className="panel-chip panel-chip-peligro">{alertas.length}</span>
          </div>
          <ul>
            {alertas.map((alerta, indice) => (
              <li key={`${alerta.codigo}-${alerta.etapa || "global"}-${indice}`} className={`panel-alerta panel-alerta-${alerta.gravedad}`}>
                <strong>{alerta.codigo === "worker_sin_latido" ? "Worker sin reportar" : alerta.codigo === "etapa_atorada" ? "Etapa atorada" : "Datos insuficientes"}</strong>
                <span>{alerta.mensaje}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {alertas.length === 0 && datos.datos_recientes && (
        <div className="panel-ok" role="status">Sin atrasos ni alertas con los datos recientes del servidor.</div>
      )}

      <div className="panel-kpis">
        <div className="panel-kpi"><span>Facturas monitoreadas</span><strong>{datos.resumen.total_facturas}</strong></div>
        <div className="panel-kpi"><span>En proceso</span><strong>{datos.resumen.en_proceso}</strong></div>
        <div className="panel-kpi"><span>Terminadas</span><strong>{datos.resumen.terminadas}</strong></div>
        <div className="panel-kpi"><span>Con alerta / excepción</span><strong>{datos.resumen.con_alerta}</strong></div>
        <div className="panel-kpi"><span>Con error</span><strong>{datos.resumen.con_error}</strong></div>
        <div className="panel-kpi"><span>Trabajos en cola</span><strong>{datos.resumen.trabajos_pendientes + datos.resumen.trabajos_procesando}</strong></div>
      </div>

      {mensajeExportacion && (
        <div className={`aviso ${mensajeExportacionTipo === "error" ? "aviso-error" : "aviso-info"}`} role="status">
          {mensajeExportacion}
        </div>
      )}

      <div className="grupo-chips espacio-abajo" role="tablist" aria-label="Hojas de monitoreo">
        <button
          type="button"
          role="tab"
          aria-selected={pestana === "etapas"}
          className={pestana === "etapas" ? "chip-filtro activo" : "chip-filtro"}
          onClick={() => setPestana("etapas")}
        >
          Etapas
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={pestana === "cfdi"}
          className={pestana === "cfdi" ? "chip-filtro activo" : "chip-filtro"}
          onClick={() => setPestana("cfdi")}
        >
          CFDI en etapa
        </button>
      </div>

      {pestana === "etapas" ? (
        <>
          <div className="panel-titulo-fila">
            <h3>Monitoreo por etapa</h3>
            <span className="panel-nota">Haz clic en una fila o en «Ver CFDI» para abrir la lista plana filtrada por esa etapa.</span>
          </div>
          <HojaCalculo
            titulo="Etapas del flujo"
            descripcion="Ordena y filtra por cualquier columna; los totales del servidor quedan fijos al pie."
            columnas={columnasEtapas}
            filas={datos.etapas as unknown as FilaHoja[]}
            filaClave={(fila) => String(fila.etapa)}
            pie={pieEtapas}
            alturaMaxima={360}
            alAbrirFila={(fila) => abrirEtapa(String(fila.etapa))}
            puedeCopiar={puedeExportar}
            alCopiarHoja={async (filas, columnas) => {
              await registrarCopiaHoja(servidor, token, {
                hoja: "monitoreo_etapas", periodo: "todos", filas, columnas,
              });
            }}
            puedeExportar={puedeExportar}
            exportando={exportandoHoja === "etapas"}
            alExportar={(estadoHoja) => void exportarEtapas(estadoHoja)}
            textoVacio="Sin etapas de flujo registradas."
          />
          <div className="monitoreo-etapas">
            {datos.etapas.map((etapa) => (
              <article
                key={etapa.etapa}
                className={`monitoreo-etapa${etapa.en_proceso > 0 ? " en-proceso" : ""}${etapa.con_error > 0 ? " con-error" : ""}`}
              >
                <button type="button" className="monitoreo-etapa-cabecera" onClick={() => abrirEtapa(etapa.etapa)} aria-label={`Abrir etapa ${etapa.nombre}`}>
                  <strong>{etapa.nombre}</strong>
                  <span>{etapa.terminadas} terminadas · {etapa.en_proceso} en proceso · {etapa.en_espera} en espera</span>
                </button>
                <div className="monitoreo-etapa-cifras">
                  <span className={etapa.con_alerta > 0 ? "cifra-alerta" : ""}><b>{etapa.con_alerta}</b> alerta</span>
                  <span className={etapa.con_error > 0 ? "cifra-error" : ""}><b>{etapa.con_error}</b> error</span>
                  <span><b>{duracion(etapa.tiempo_promedio_seg)}</b> prom.</span>
                </div>
                <p className="monitoreo-atrasada">
                  {etapa.mas_atrasada
                    ? <>Más atrasada: <strong>{horasTexto(etapa.mas_atrasada.horas)}</strong> · {etapa.mas_atrasada.nombre_emisor || etapa.mas_atrasada.uuid_cfdi.slice(0, 8)}</>
                    : "Sin facturas pendientes en esta etapa."}
                </p>
                <button type="button" className="enlace" onClick={() => abrirEtapa(etapa.etapa)}>Ver CFDI de la etapa →</button>
              </article>
            ))}
          </div>
        </>
      ) : (
        <>
          <div className="filtros facturas-filtros">
            <label className="filtro-compacto">
              Pasó por la etapa
              <select value={filtroEtapaPaso} onChange={(evento) => { setPaginaCfdi(1); setFiltroEtapaPaso(evento.target.value); }}>
                <option value="">Todas</option>
                {ETAPAS_ORDEN.map((etapa) => (
                  <option key={etapa} value={etapa}>{NOMBRES_ETAPA[etapa] || etapa}</option>
                ))}
              </select>
            </label>
            <label className="filtro-compacto">
              Etapa actual
              <select value={filtroEtapa} onChange={(evento) => { setPaginaCfdi(1); setFiltroEtapa(evento.target.value); }}>
                <option value="">Todas</option>
                {ETAPAS_ORDEN.map((etapa) => (
                  <option key={etapa} value={etapa}>{NOMBRES_ETAPA[etapa] || etapa}</option>
                ))}
              </select>
            </label>
            <label className="filtro-compacto">
              Estado en etapa
              <select value={filtroEstado} onChange={(evento) => { setPaginaCfdi(1); setFiltroEstado(evento.target.value); }}>
                <option value="">Todos</option>
                <option value="ok">Terminada</option>
                <option value="alerta">Con alerta</option>
                <option value="error">Error</option>
                <option value="bloqueo">Con bloqueo</option>
                <option value="excepcion">Excepción</option>
                <option value="procesando">En proceso</option>
                <option value="pendiente">Pendiente</option>
              </select>
            </label>
            <form
              className="buscador"
              onSubmit={(evento) => {
                evento.preventDefault();
                setPaginaCfdi(1);
                setTextoAplicado(texto);
              }}
            >
              <input
                value={texto}
                onChange={(evento) => setTexto(evento.target.value)}
                placeholder="Buscar por emisor, RFC o UUID"
                aria-label="Buscar CFDI por emisor, RFC o UUID"
              />
              <button className="boton boton-secundario" type="submit">Buscar</button>
            </form>
            <label className="filtro-compacto">
              Mes
              <select value={mesC} onChange={(evento) => { setPaginaCfdi(1); setMesC(evento.target.value); }}>
                <option value="">Todos</option>
                {MESES.map((nombre, indice) => (
                  <option key={nombre} value={indice + 1}>{nombre}</option>
                ))}
              </select>
            </label>
            <label className="filtro-compacto">
              Año
              <input
                type="number"
                min={2000}
                max={2100}
                placeholder="Todos"
                value={anioC}
                onChange={(evento) => { setPaginaCfdi(1); setAnioC(evento.target.value); }}
              />
            </label>
            <label className="check-filtro">
              <input type="checkbox" checked={soloAtrasadas} onChange={(evento) => { setPaginaCfdi(1); setSoloAtrasadas(evento.target.checked); }} />
              Sólo atrasadas
            </label>
            {hayFiltrosCfdi && (
              <button type="button" className="boton boton-secundario boton-pequeno" onClick={limpiarFiltrosCfdi}>
                Limpiar filtros
              </button>
            )}
          </div>

          {errorCfdi && (
            <div className="aviso aviso-error" role="alert">
              {errorCfdi}{" "}
              <button type="button" className="boton boton-secundario" onClick={() => setReintentoCfdi((valor) => valor + 1)}>
                Reintentar
              </button>
            </div>
          )}

          <div className="hoja-resumen-totales" role="status" aria-live="polite">
            <div className="totales-resumen-linea">
              <span><strong>Total filtrado:</strong> {totalCfdi} CFDI</span>
              <span><strong>Mostrando:</strong> {inicioCfdi}–{finCfdi}</span>
              <span><strong>Con alerta:</strong> {totalesCfdi?.con_alerta ?? 0}</span>
              <span><strong>Con error:</strong> {totalesCfdi?.con_error ?? 0}</span>
              <span><strong>Atrasadas:</strong> {totalesCfdi?.atrasadas ?? 0}</span>
              {cargandoCfdi && <span className="hoja-cargando">Actualizando…</span>}
            </div>
            <TotalesGrupos totales={totalesCfdi} />
          </div>

          <HojaCalculo
            titulo={esVistaPaso ? `CFDI que pasaron por ${NOMBRES_ETAPA[filtroEtapaPaso] || filtroEtapaPaso}` : "CFDI monitoreados"}
            descripcion={
              esVistaPaso
                ? "Lista de los CFDI que pasaron por la etapa elegida, con su estado en esa etapa. Clic en un encabezado ordena en servidor; usa los filtros de columna o de la barra superior."
                : "Lista plana de CFDI monitoreados. Clic en un encabezado ordena en servidor; los filtros de columna y la búsqueda se aplican antes de paginar."
            }
            columnas={columnasCfdi}
            filas={cfdi as unknown as FilaHoja[]}
            filaClave={(fila) => String(fila.uuid_cfdi)}
            ordenExterno={ordenCfdi}
            alCambiarOrden={(nuevo) => {
              setPaginaCfdi(1);
              setOrdenCfdi(nuevo);
            }}
            filtrosExternos={filtrosColumna}
            alCambiarFiltroColumna={(clave, valor) => {
              setPaginaCfdi(1);
              setFiltrosColumna((actuales) => ({ ...actuales, [clave]: valor }));
            }}
            numeracionInicio={(paginaCfdi - 1) * LIMITE_CFDI}
            textoDimensiones={`${inicioCfdi}–${finCfdi} de ${totalCfdi} CFDI · ${columnasCfdi.length} columna(s)`}
            buscador={false}
            pie={pieCfdi}
            alturaMaxima={520}
            congelarPrimeraColumna
            clavesMovil={["fecha", "emisor", "total", "etapa", "estado", "atraso"]}
            puedeCopiar={puedeExportar}
            alCopiarHoja={async (filas, columnas) => {
              await registrarCopiaHoja(servidor, token, {
                hoja: "monitoreo_cfdi",
                periodo: periodoMonitoreo(anioC, mesC),
                filas,
                columnas,
              });
            }}
            puedeExportar={puedeExportar}
            exportando={exportandoHoja === "cfdi"}
            alExportar={() => void exportarCfdi()}
            textoVacio="Sin CFDI con estos filtros."
            alAbrirFila={(fila) => void abrirFactura(String(fila.uuid_cfdi))}
          />

          <div className="paginacion-hoja">
            <button
              type="button"
              className="boton boton-secundario boton-pequeno"
              disabled={paginaCfdi <= 1 || cargandoCfdi}
              onClick={() => setPaginaCfdi((valor) => Math.max(1, valor - 1))}
            >
              Anterior
            </button>
            <span className="subtexto">Página {paginaCfdi} de {paginasCfdi || 1} · {totalCfdi} CFDI</span>
            <button
              type="button"
              className="boton boton-secundario boton-pequeno"
              disabled={paginaCfdi >= paginasCfdi || cargandoCfdi}
              onClick={() => setPaginaCfdi((valor) => valor + 1)}
            >
              Siguiente
            </button>
          </div>
        </>
      )}

      {uuidAbierto && (
        <div className="panel-cajon panel-recorrido">
          <div className="panel-titulo-fila">
            <h3>Recorrido completo del CFDI</h3>
            <button type="button" className="boton boton-secundario" onClick={() => { setUuidAbierto(null); setRecorrido(null); }}>Cerrar</button>
          </div>
          {errorDetalle && <div className="aviso aviso-error" role="alert">{errorDetalle}</div>}
          {!recorrido && !errorDetalle && <div className="aviso">Cargando recorrido…</div>}
          {recorrido && (
            <>
              <div className="panel-ficha">
                <div><small>UUID</small><strong>{recorrido.factura.uuid_cfdi}</strong></div>
                <div><small>Emisor</small><strong>{recorrido.factura.nombre_emisor} · {recorrido.factura.rfc_emisor}</strong></div>
                <div><small>Total</small><strong>{recorrido.factura.total} {recorrido.factura.moneda}</strong></div>
                <div><small>Resultado vigente</small><strong>{recorrido.resultado_efectivo.estado} ({recorrido.resultado_efectivo.fuente_estado})</strong></div>
                <div><small>Resultado automático</small><strong>{recorrido.resultado_automatico ? recorrido.resultado_automatico.estado : "Sin auditoría"}</strong></div>
              </div>
              <ol className="linea-tiempo">
                {recorrido.recorrido.map((evento) => (
                  <li key={evento.id} className={`linea-evento linea-${evento.estado}`}>
                    <span className="linea-hora">{horaLocal(evento.hora)}</span>
                    <div>
                      <strong>{NOMBRES_ETAPA[evento.etapa] || evento.etapa} · {evento.etiqueta || evento.resultado}</strong>
                      <p>{evento.detalle || evento.motivo || "Sin motivo registrado"}</p>
                    </div>
                  </li>
                ))}
              </ol>
            </>
          )}
        </div>
      )}
    </section>
  );
}
