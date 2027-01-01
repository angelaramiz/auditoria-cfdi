export type Usuario = { id: string; email: string; nombre: string; rol: string; mfa_activo: boolean };
export type Empresa = { id: string; nombre: string; rfc: string };

export type Recordado = {
  id: string;
  token: string;
  nombre_equipo: string;
  servicio: string;
  email: string;
  nombre: string;
  servidor?: string;
  expira_en?: string;
};

export type RegresoRevision = {
  id?: string | null;
  origen: "automatico" | "manual" | string;
  desde: string | null;
  estado_anterior: string;
  bloqueos_detalle: Array<{
    gate?: string | null;
    codigo?: string | null;
    mensaje?: string | null;
    esperado?: string | null;
    encontrado?: string | null;
  }>;
  auditoria_id?: string | null;
  ajuste_id?: string | null;
  aviso?: string;
}

export type SegundaRevision = {
  id: string;
  factura_uuid?: string | null;
  origen: "usuario" | "sistema" | string;
  otorgado_por: { id: string | null; email: string | null; nombre: string | null };
  otorgado_en: string | null;
  motivo: string | null;
  estado: string;
  huella_resultado?: string | null;
  huella_factura?: string | null;
  auditoria_sistema_id?: string | null;
  sistema_version_reglas?: string | null;
  sistema_ejecutada_en?: string | null;
  sistema_resultado?: string | null;
};

export type AuditoriaSistemaSegunda = {
  id: string;
  auditoria_id?: string | null;
  ejecutada_en: string | null;
  version_reglas: string;
  resultado: string;
  resultado_efectivo?: string | null;
  hallazgos: Array<{ gate: string; codigo: string; gravedad: string; mensaje: string }>;
  bloqueos: Array<{ gate: string; codigo: string; gravedad?: string; mensaje: string }>;
  estado: string;
};

export type CalendarioCierre = {
  periodo: { anio: number; mes: number };
  fecha_prevista: string;
  origen_fecha: string;
  dias_habiles: number;
  inicio_segunda_revision: string;
  hoy: string;
  dias_restantes: number;
  segunda_revision_iniciada: boolean;
  cierre_vencido: boolean;
};

export type FacturaProgresoSegunda = {
  id: string;
  uuid_cfdi: string;
  rfc_emisor: string;
  nombre_emisor: string;
  fecha: string | null;
  total: string | null;
  moneda: string;
  estado_efectivo: string;
  fuente_estado: string;
  segunda_revision: SegundaRevision | null;
  auditoria_sistema?: AuditoriaSistemaSegunda | null;
  primer_listo?: {
    origen: string;
    usuario?: { id: string | null; email: string | null; nombre: string | null } | null;
    motivo?: string | null;
  } | null;
  requiere_motivo_confirmacion?: boolean;
  lista_para_confirmar?: boolean;
  misma_persona_que_primero?: boolean;
  puede_confirmar?: boolean;
  bloqueos_pendientes?: number;
  falta: boolean;
  motivo: string | null;
  atrasada?: boolean;
};

export type ExcluidaSegunda = {
  id: string;
  uuid_cfdi: string;
  rfc_emisor: string;
  nombre_emisor: string;
  fecha: string | null;
  total: string | null;
  moneda: string;
  estado_efectivo: string;
  motivo_exclusion: "cancelada" | "traslado" | string;
};

export type ProgresoSegundaRevision = {
  periodo: { anio: number; mes: number };
  total: number;
  total_facturas?: number;
  con_segunda_revision: number;
  faltan: number;
  porcentaje: number;
  pendientes_confirmar?: number;
  listas_para_confirmar?: number;
  en_revision?: number;
  atrasadas?: number;
  excluidas?: ExcluidaSegunda[];
  numero_excluidas?: number;
  calendario?: CalendarioCierre;
  dias_restantes?: number;
  fecha_prevista?: string;
  inicio_segunda_revision?: string;
  segunda_revision_iniciada?: boolean;
  solo_faltan: boolean;
  puede_controlar: boolean;
  pagina?: number;
  limite?: number;
  paginas?: number;
  total_filtrado?: number;
  paginacion?: {
    pagina: number;
    limite: number;
    total: number;
    paginas: number;
    desde: number;
    hasta: number;
  };
  facturas: FacturaProgresoSegunda[];
};

export interface Factura {
  id: string;
  uuid_cfdi: string;
  tipo: string;
  rfc_emisor: string;
  nombre_emisor: string;
  rfc_receptor: string;
  nombre_receptor?: string;
  lado?: "emitidas" | "recibidas" | "sin_lado";
  lado_etiqueta?: string;
  fecha: string;
  moneda: string;
  metodo_pago: string;
  subtotal?: string;
  iva_trasladado?: string;
  total: string;
  estado_auditoria: "LISTO" | "EXCEPCION" | "SIN_AUDITORIA";
  estado_automatico?: "LISTO" | "EXCEPCION" | "SIN_AUDITORIA";
  cuenta_automatica?: string | null;
  fuente_estado?: "manual" | "automatico" | "revision" | "sin_auditoria";
  verdad_veredicto?: "verificado" | "parcial" | "con_contradicciones" | "no_verificable" | "sin_verificar";
  verdad_calculado_en?: string | null;
  ajuste_manual?: null | {
    id: string;
    valor_anterior: string | null;
    valor_nuevo: string;
    motivo: string;
    creado_en: string | null;
    creado_por: { id: string | null; email: string | null; nombre: string | null };
  };
  ajuste_clasificacion?: string | null;
  cuenta: string | null;
  hallazgos: number;
  bloqueos: number;
  alertas: number;
  bloqueos_abiertos: number;
  bloqueos_abiertos_automaticos?: number;
  cambio_despues_ajuste?: boolean;
  bloqueos_nuevos_despues_ajuste?: number;
  bloqueos_nuevos_detalle?: Array<{
    gate: string | null;
    codigo: string | null;
    mensaje: string | null;
    esperado: string | null;
    encontrado: string | null;
  }>;
  aviso_cambio_ajuste?: string | null;
  regreso_revision?: RegresoRevision | null;
  segunda_revision?: SegundaRevision | null;
  segunda_revision_estado?: "si" | "no" | "pendiente" | "excluida";
  segunda_revision_etiqueta?: string;
  segunda_revision_motivo?: string | null;
  en_revision_por_bloqueo?: boolean;
  regresada_en?: string | null;
  estatus_sat: string;
  estatus_sat_visible?: "sin_consultar" | "vigente" | "cancelada" | "no_encontrada";
  sat_consultado_en?: string | null;
  sat_estado?: string | null;
  desglose_impuestos?: boolean;
};

export type ImpuestoConcepto = {
  id: string;
  tipo: "traslado" | "retencion";
  impuesto: string;
  impuesto_nombre: string;
  base: string;
  tipo_factor: "Tasa" | "Cuota" | "Exento";
  tasa_o_cuota: string | null;
  importe: string | null;
};

export type RetencionesResumen = {
  cabecera: { isr_retenido: string; iva_retenido: string };
  concepto: { isr_retenido: string; iva_retenido: string };
  diferencia: { isr_retenido: string; iva_retenido: string };
  coincide: boolean;
};

export type HallazgoFactura = {
  id: number;
  gravedad: string;
  codigo: string;
  mensaje: string;
  esperado: string | null;
  encontrado: string | null;
  causante: string | null;
  accion: string | null;
  estado: string;
  nota: string | null;
};

export type Gate = { codigo: string; nombre: string; estado: "PASA" | "FALLA" | "SIN_VERIFICAR"; hallazgos: HallazgoFactura[] };

export type ExplicacionEstadoItem = {
  tipo: string;
  titulo: string;
  texto: string;
  desde?: string | null;
  gate?: string | null;
  codigo?: string | null;
  estado?: string;
  detalles?: Record<string, string>;
  bloqueos?: Array<{ gate?: string | null; codigo?: string | null; mensaje?: string | null }>;
};

export type ExplicacionEstado = {
  estado: string;
  estado_etiqueta: string;
  items: ExplicacionEstadoItem[];
  texto: string;
};

export type DetalleFactura = {
  factura: Factura;
  explicacion_estado?: ExplicacionEstado;
  conceptos: Array<{
    clave_prod_serv: string;
    descripcion: string;
    cantidad: string;
    valor_unitario: string;
    descuento: string;
    tasa_iva: string;
    iva_exento: boolean;
    tasa_ieps?: string;
    importe: string;
    clave_unidad?: string;
    objeto_imp?: string;
    impuestos: ImpuestoConcepto[];
  }>;
  desglose_impuestos: boolean;
  retenciones: RetencionesResumen;
  resultado_efectivo?: {
    estado: string;
    cuenta: string | null;
    fuente_estado: string;
    fuente_cuenta: string;
    ajuste_manual: Factura["ajuste_manual"];
    cambio_despues_ajuste?: boolean;
    bloqueos_nuevos_despues_ajuste?: number;
    bloqueos_nuevos_detalle?: Factura["bloqueos_nuevos_detalle"];
    aviso_cambio_ajuste?: string | null;
    regreso_revision?: RegresoRevision | null;
  };
  segunda_revision?: SegundaRevision | null;
  auditoria: null | {
    id: string;
    estado: string;
    cuenta: string | null;
    ejecutada_en: string | null;
    verificado_sat_en?: string | null;
    gates: Gate[];
  };
  trazabilidad: Array<{ importacion_id: string; origen: string; creado_en: string | null; nombre: string; estado: string; motivo: string | null }>;
};

export type Excepcion = {
  id: number;
  gate: string;
  codigo: string;
  gravedad: string;
  mensaje: string;
  esperado: string | null;
  encontrado: string | null;
  causante: string | null;
  accion: string | null;
  estado: string;
  nota: string | null;
  actualizado_en: string | null;
  factura: { uuid_cfdi: string; rfc_emisor: string; nombre_emisor: string; fecha: string; total: string; moneda: string };
};

export type Trabajo = {
  id: string;
  tipo?: string;
  origen?: string;
  estado: "pendiente" | "procesando" | "terminado" | "fallido";
  progreso: number;
  parametros: { nombre_original?: string; bytes?: number; config_id?: string };
  resultado: null | {
    importacion_id: string;
    archivos: number;
    aceptados: number;
    observados: number;
    bloqueados: number;
    rechazados: number;
    facturas_guardadas: number;
    auditorias_guardadas: number;
    hallazgos_guardados: number;
    omitidos: string[];
    tardias?: Array<{
      nombre: string;
      uuid_cfdi: string;
      fecha: string;
      codigo: string;
      motivo: string;
    }>;
    contabilidad?: Array<{
      anio: number;
      mes: number;
      pendientes?: number;
      preguntas_abiertas?: number;
      cola_en_cero?: boolean;
      error?: string;
    }>;
    correo_config_id?: string;
    nombre?: string;
    mensajes?: number;
    adjuntos?: number;
    cuerpo?: number;
    encolados?: number;
    duplicados?: number;
    cuarentena?: number;
  };
  error: string | null;
  creado_en: string | null;
  terminado_en: string | null;
};

export type OtaEstado = {
  estado: "inactivo" | "actualizado" | "disponible" | "descargando" | "verificando" | "lista" | "instalando" | "error";
  revisando: boolean;
  version_actual: string;
  version_disponible: string | null;
  notas: string;
  publicado_en: string | null;
  tamano: number;
  nombre_archivo: string | null;
  progreso: number;
  bytes_descargados: number;
  total_bytes: number;
  error: string | null;
  ultima_consulta: string | null;
  simulada?: boolean;
  es_portable?: boolean;
  es_electron?: boolean;
};

export const OTA_INICIAL: OtaEstado = {
  estado: "inactivo",
  revisando: false,
  version_actual: "",
  version_disponible: null,
  notas: "",
  publicado_en: null,
  tamano: 0,
  nombre_archivo: null,
  progreso: 0,
  bytes_descargados: 0,
  total_bytes: 0,
  error: null,
  ultima_consulta: null,
};

export type Config = {
  servidor: string;
  conexiones: Array<{ servidor: string; empresa: string; email: string; alias: string; nombre_empresa?: string }>;
  token: string | null;
  recordado: Recordado | null;
};

declare global {
  interface Window {
    escritorio?: {
      esElectron: boolean;
      leerConfig: () => Promise<Config>;
      guardarConfig: (datos: Config) => Promise<boolean>;
      abrirPasskey?: (url: string) => Promise<{ ok: boolean; error?: string }>;
      abrirNavegador?: (url: string) => Promise<{ ok: boolean; error?: string }>;
      elegirArchivoEfirma?: () => Promise<{
        ok: boolean;
        cancelado?: boolean;
        error?: string;
        tipo?: "cer" | "key";
        nombre?: string;
        contenido_base64?: string;
        tamano?: number;
      }>;
      otaEstado?: () => Promise<OtaEstado>;
      otaBuscar?: (servidor: string, forzar?: boolean) => Promise<OtaEstado>;
      otaDescargarInstalar?: () => Promise<OtaEstado>;
      otaSuscribir?: (callback: ((estado: OtaEstado) => void) | null) => (() => void) | void;
    };
  }
}

export class ErrorApi extends Error {
  status: number;
  codigo?: string;
  detalles?: Record<string, unknown>;
  constructor(status: number, mensaje: string, codigo?: string, detalles?: Record<string, unknown>) {
    super(mensaje);
    this.status = status;
    this.codigo = codigo;
    this.detalles = detalles;
  }
}

function normalizar(servidor: string): string {
  return servidor.trim().replace(/\/+$/, "");
}

// H5-F5: sólo HTTPS al servidor permitido; HTTP únicamente en loopback local.
// Las rutas son relativas y nunca pueden cambiar el origen; fetch además no
// sigue redirecciones (una redirección a otro origen se rechaza).
export function origenServidorSeguro(servidor: string): URL {
  const limpio = normalizar(servidor);
  let url: URL;
  try {
    url = new URL(limpio);
  } catch {
    throw new ErrorApi(0, "La dirección del servidor no es válida.");
  }
  const loopback = ["localhost", "127.0.0.1", "::1", "[::1]"].includes(url.hostname.toLowerCase());
  if (url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) {
    throw new ErrorApi(0, "El servidor debe usar HTTPS (solo se permite HTTP en local).");
  }
  if (url.username || url.password) {
    throw new ErrorApi(0, "La dirección del servidor no es válida.");
  }
  return url;
}

export function urlServidorSegura(servidor: string, ruta: string): string {
  const base = origenServidorSeguro(servidor);
  if (typeof ruta !== "string" || !ruta.startsWith("/") || ruta.startsWith("//") || ruta.includes("\\")) {
    throw new ErrorApi(0, "La ruta solicitada no es válida.");
  }
  try {
    const destino = new URL(ruta, base.origin);
    if (destino.origin !== base.origin) throw new Error("origen distinto");
    return `${base.origin}${destino.pathname}${destino.search}`;
  } catch {
    throw new ErrorApi(0, "La ruta solicitada no es válida.");
  }
}

export async function pedir<T>(
  servidor: string,
  token: string | null,
  ruta: string,
  opciones: RequestInit = {},
): Promise<T> {
  const cabeceras = new Headers(opciones.headers || {});
  if (token) cabeceras.set("Authorization", `Bearer ${token}`);
  if (opciones.body && !(opciones.body instanceof FormData) && !cabeceras.has("Content-Type")) {
    cabeceras.set("Content-Type", "application/json");
  }
  const destino = urlServidorSegura(servidor, ruta);
  let respuesta: Response;
  try {
    respuesta = await fetch(destino, { ...opciones, headers: cabeceras, redirect: "error" });
  } catch (error) {
    if (error instanceof ErrorApi) throw error;
    throw new ErrorApi(0, "No se pudo conectar con el servidor. Revisa la dirección y que el servicio esté encendido.");
  }
  const texto = await respuesta.text();
  let datos: unknown = null;
  try {
    datos = texto ? JSON.parse(texto) : null;
  } catch {
    datos = null;
  }
  if (!respuesta.ok) {
    const detalle =
      datos && typeof datos === "object" && "detail" in datos
        ? typeof (datos as { detail: unknown }).detail === "string"
          ? String((datos as { detail: unknown }).detail)
          : JSON.stringify((datos as { detail: unknown }).detail)
        : `Error ${respuesta.status}`;
    const codigo =
      datos && typeof datos === "object" && "codigo" in datos && typeof (datos as { codigo: unknown }).codigo === "string"
        ? String((datos as { codigo: unknown }).codigo)
        : undefined;
    const detalles = datos && typeof datos === "object" ? (datos as Record<string, unknown>) : undefined;
    throw new ErrorApi(respuesta.status, detalle, codigo, detalles);
  }
  return datos as T;
}

export async function registrarCopiaHoja(
  servidor: string,
  token: string | null,
  datos: { hoja: string; periodo: string; filas: number; columnas: number },
): Promise<{ ok: boolean }> {
  return pedir<{ ok: boolean }>(servidor, token, "/api/v1/exportaciones/copia-hoja", {
    method: "POST",
    body: JSON.stringify(datos),
  });
}

export async function registrarDescargaCsvBanco(
  servidor: string,
  token: string | null,
  datos: {
    anio: number;
    mes: number;
    filas: number;
    columnas: number;
    estado: "todos" | "conciliado" | "sin_conciliar";
    moneda: string;
    con_busqueda: boolean;
  },
): Promise<{ ok: boolean }> {
  return pedir<{ ok: boolean }>(servidor, token, "/api/v1/contabilidad/banco/conciliacion/exportacion", {
    method: "POST",
    body: JSON.stringify(datos),
  });
}

export async function descargarArchivo(
  servidor: string,
  token: string | null,
  ruta: string,
): Promise<{ nombre: string; tamano: number }> {
  const cabeceras = new Headers();
  if (token) cabeceras.set("Authorization", `Bearer ${token}`);
  const destino = urlServidorSegura(servidor, ruta);
  let respuesta: Response;
  try {
    respuesta = await fetch(destino, { headers: cabeceras, redirect: "error" });
  } catch {
    throw new ErrorApi(0, "No se pudo conectar con el servidor. Revisa la dirección y que el servicio esté encendido.");
  }
  if (!respuesta.ok) {
    const texto = await respuesta.text();
    let datos: unknown = null;
    try {
      datos = texto ? JSON.parse(texto) : null;
    } catch {
      datos = null;
    }
    const detalle =
      datos && typeof datos === "object" && "detail" in datos
        ? typeof (datos as { detail: unknown }).detail === "string"
          ? String((datos as { detail: unknown }).detail)
          : JSON.stringify((datos as { detail: unknown }).detail)
        : `Error ${respuesta.status}`;
    throw new ErrorApi(respuesta.status, detalle);
  }
  const disposicion = respuesta.headers.get("Content-Disposition") || "";
  const coincidencia = /filename="?([^";]+)"?/i.exec(disposicion);
  const nombre = coincidencia?.[1] || "descarga.csv";
  const blob = await respuesta.blob();
  const url = URL.createObjectURL(blob);
  const enlace = document.createElement("a");
  enlace.href = url;
  enlace.download = nombre;
  document.body.appendChild(enlace);
  enlace.click();
  enlace.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1500);
  return { nombre, tamano: blob.size };
}

export async function leerConfig(): Promise<Config> {
  if (window.escritorio) {
    try {
      return await window.escritorio.leerConfig();
    } catch {
      /* cae a localStorage */
    }
  }
  try {
    const crudo = JSON.parse(localStorage.getItem("auditoria.config") || "{}");
    const rec = crudo.recordado && typeof crudo.recordado === "object" ? crudo.recordado : null;
    return {
      servidor: typeof crudo.servidor === "string" ? crudo.servidor : "http://127.0.0.1:8000",
      conexiones: Array.isArray(crudo.conexiones) ? crudo.conexiones : [],
      token: typeof crudo.token === "string" ? crudo.token : null,
      recordado: rec && typeof rec.token === "string" && rec.token ? (rec as Recordado) : null,
    };
  } catch {
    return { servidor: "http://127.0.0.1:8000", conexiones: [], token: null, recordado: null };
  }
}

export async function guardarConfig(config: Config): Promise<void> {
  if (window.escritorio) {
    await window.escritorio.guardarConfig(config);
    return;
  }
  localStorage.setItem("auditoria.config", JSON.stringify(config));
}

export function fechaCorta(iso: string | null | undefined): string {
  if (!iso) return "—";
  const soloFecha = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (soloFecha) {
    const d = new Date(Number(soloFecha[1]), Number(soloFecha[2]) - 1, Number(soloFecha[3]), 12);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString("es-MX", { year: "numeric", month: "short", day: "2-digit" });
  }
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString("es-MX", { year: "numeric", month: "short", day: "2-digit" });
}

export function fechaHora(iso: string | null | undefined): string {
  if (!iso) return "—";
  if (/^(\d{4})-(\d{2})-(\d{2})$/.test(iso)) return fechaCorta(iso);
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("es-MX", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}
