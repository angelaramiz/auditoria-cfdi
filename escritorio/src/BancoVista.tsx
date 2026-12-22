import { FormEvent, useEffect, useState } from "react";
import { fechaCorta, fechaHora, pedir } from "./api";
import { claseEstado, dosDigitos, mensajeDe, periodoAnterior } from "./comun";
import HojaCalculo, { type ColumnaHoja, type FilaHoja } from "./HojaCalculo";

type CuentaBanco = {
  id: string;
  banco: string;
  nombre: string;
  cuenta: string;
  moneda: string;
  mapeo: unknown | null;
  activa: boolean;
};

type Extracto = {
  id: string;
  cuenta_id: string;
  archivo: string;
  moneda: string;
  periodo_desde: string;
  periodo_hasta: string;
  saldo_inicial: string | null;
  saldo_final: string | null;
  movimientos_nuevos: number;
  movimientos_duplicados: number;
  cuadre_saldo: null | { verificable?: boolean; cuadra?: boolean | null; motivo?: string };
  importado_en: string;
  banco?: string;
  cuenta?: string;
  cuenta_nombre?: string;
};

type Movimiento = {
  id: string;
  cuenta_id: string;
  banco: string;
  cuenta: string;
  cuenta_nombre: string;
  fecha: string;
  tipo: string;
  importe: string;
  moneda: string;
  descripcion: string;
  referencia?: string | null;
  saldo?: string | null;
};

type Objetivo = null | {
  tipo?: string;
  uuid?: string;
  direccion?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  fecha?: string;
  importe?: string;
  moneda?: string;
  metodo_pago?: string;
  forma_pago?: string;
  estado?: string;
  facturas?: Array<{ factura_uuid: string; num_parcialidad: number | string; imp_pagado: string }>;
};

type EnlaceBanco = {
  id: string;
  tipo_objetivo: string;
  origen: string;
  importe_objetivo: string;
  diferencia: string;
  conciliado_en: string;
  objetivo?: Objetivo;
};

type Conciliado = {
  movimiento: Movimiento;
  conciliacion: EnlaceBanco | null;
  conciliaciones: EnlaceBanco[];
  reparto?: boolean;
};

type RepartoObjetivo = {
  tipo_objetivo: string;
  objetivo_uuid: string;
  importe: string;
  fecha: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
};

type RepartoSugerido = {
  importe_total: string;
  moneda: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  objetivos: RepartoObjetivo[];
};

type Sugerencia = {
  tipo_objetivo: string;
  objetivo_uuid: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  fecha: string;
  importe: string;
  moneda: string;
  coincide_importe: boolean;
  motivos: string[];
};

type SinConciliar = { movimiento: Movimiento; sugerencias: Sugerencia[]; repartos_sugeridos?: RepartoSugerido[] };

type DocSinRespaldo = {
  tipo_objetivo?: string;
  uuid?: string;
  direccion?: string;
  fecha?: string;
  importe?: string;
  moneda?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  forma_pago?: string;
  metodo_pago?: string;
  movimientos_parecidos?: Array<{ movimiento_id: string; fecha: string; importe: string; moneda: string; banco: string; cuenta_nombre: string }>;
};

type ReporteBanco = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre?: string };
  cuentas: Array<{ id: string; banco: string; nombre: string; cuenta: string; moneda: string }>;
  resumen: {
    movimientos: number;
    conciliados: number;
    sin_conciliar: number;
    por_moneda: Record<string, {
      abonos: { count: number; importe: string };
      cargos: { count: number; importe: string };
      conciliados: number;
      sin_conciliar: number;
      conciliados_importe: string;
      sin_conciliar_importe: string;
      diferencia_absoluta: string;
      conciliado_al_centavo: boolean;
    }>;
  };
  conciliados: Conciliado[];
  sin_conciliar: SinConciliar[];
  rep_sin_respaldo: DocSinRespaldo[];
  facturas_pue_sin_respaldo: DocSinRespaldo[];
  nota_facturas_pue?: string;
  estados: Extracto[];
  estados_con_diferencia_saldo: string[];
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

// Misma ventana que aplica el servidor en banco.py (_en_ventana): el movimiento
// bancario puede ser hasta N días posterior al documento o hasta M días anterior.
const VENTANA_BANCO: Record<string, { bancoDespues: number; bancoAntes: number }> = {
  factura: { bancoDespues: 15, bancoAntes: 3 },
  rep: { bancoDespues: 10, bancoAntes: 2 },
};

function aCentavos(valor: string | null | undefined): number {
  const texto = String(valor ?? "").trim().replace(/,/g, "");
  if (!texto) return 0;
  const negativo = texto.startsWith("-");
  const limpio = texto.replace(/^[+-]/, "");
  const [entero = "0", fraccion = ""] = limpio.split(".");
  const centavos = Number(entero || "0") * 100 + Number((fraccion + "00").slice(0, 2));
  return negativo ? -centavos : centavos;
}

function fmtCentavos(centavos: number): string {
  const signo = centavos < 0 ? "-" : "";
  const abs = Math.abs(centavos);
  return `${signo}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

function fmtDiferencia(centavos: number): string {
  return centavos > 0 ? `+${fmtCentavos(centavos)}` : fmtCentavos(centavos);
}

function diasEntre(desde: string, hasta: string): number {
  const [a1, m1, d1] = desde.slice(0, 10).split("-").map(Number);
  const [a2, m2, d2] = hasta.slice(0, 10).split("-").map(Number);
  return Math.round((Date.UTC(a2, m2 - 1, d2) - Date.UTC(a1, m1 - 1, d1)) / 86_400_000);
}

function textoFechaBanco(fechaMovimiento: string, fechaDocumento?: string): string {
  if (!fechaDocumento) return "la fecha del documento no está disponible";
  const dias = diasEntre(fechaDocumento, fechaMovimiento);
  if (dias === 0) return "el movimiento es el mismo día del documento";
  if (dias > 0) return `el movimiento es ${dias} día${dias === 1 ? "" : "s"} después del documento`;
  const antes = Math.abs(dias);
  return `el movimiento es ${antes} día${antes === 1 ? "" : "s"} antes del documento`;
}

function enVentanaAutomatica(tipo: string | undefined, fechaMovimiento: string, fechaDocumento?: string): boolean | null {
  if (!fechaDocumento) return null;
  const regla = VENTANA_BANCO[tipo || "factura"] || VENTANA_BANCO.factura;
  const dias = diasEntre(fechaDocumento, fechaMovimiento);
  return dias >= -regla.bancoAntes && dias <= regla.bancoDespues;
}

function textoVentana(tipo: string | undefined): string {
  const regla = VENTANA_BANCO[tipo || "factura"] || VENTANA_BANCO.factura;
  return `ventana automática: hasta ${regla.bancoDespues} días después del documento o ${regla.bancoAntes} días antes`;
}

function etiquetaDocumento(tipo?: string): string {
  return tipo === "rep" ? "Complemento de pago (REP)" : "Factura PUE";
}

function etiquetaOrigen(origen: string | undefined): string {
  if (origen === "automatica") return "Automática";
  if (origen === "manual") return "Manual";
  return origen || "Manual";
}

function textoMotivo(motivo: string): string {
  if (motivo === "importe_y_fecha") return "mismo importe y fecha dentro de la ventana";
  if (motivo === "referencia") return "la referencia o el UUID aparece en la descripción del movimiento";
  return motivo;
}

function textoVentanaResultado(ventana: boolean | null): string {
  if (ventana === true) return "dentro de la ventana automática";
  if (ventana === false) return "fuera de la ventana automática";
  return "sin fecha del documento";
}

/** Detalle plano de la conciliación: una fila por enlace movimiento-documento y una por movimiento sin conciliar. */
function construirFilasConciliacion(reporte: ReporteBanco): FilaHoja[] {
  const filas: FilaHoja[] = [];
  for (const item of reporte.conciliados) {
    const m = item.movimiento;
    const enlaces = item.conciliaciones?.length ? item.conciliaciones : item.conciliacion ? [item.conciliacion] : [];
    const importeMovC = aCentavos(m.importe);
    const importeDocsC = enlaces.reduce((suma, e) => suma + aCentavos(e.importe_objetivo), 0);
    const diferenciaC = importeDocsC - importeMovC;
    const origen = enlaces[0]?.origen || item.conciliacion?.origen || "manual";
    const conciliadoEn = enlaces.find((e) => e.conciliado_en)?.conciliado_en;
    const esReparto = enlaces.length > 1 || Boolean(item.reparto);
    const base = {
      fecha: m.fecha,
      tipo: m.tipo === "abono" ? "Abono (cobro)" : "Cargo (pago)",
      importe_mov: m.importe,
      moneda: m.moneda,
      banco: m.banco,
      cuenta: `${m.cuenta_nombre || ""} ${m.cuenta}`.trim(),
      descripcion: m.descripcion || "",
      referencia: m.referencia || "",
      estado: esReparto ? `Conciliado (reparto 1:${enlaces.length})` : "Conciliado",
      origen: etiquetaOrigen(origen),
      diferencia: fmtDiferencia(diferenciaC),
      coincide: diferenciaC === 0 ? "Sí" : "No",
      conciliado_en: conciliadoEn ? fechaHora(conciliadoEn) : "",
      sugerencias: "",
    };
    if (enlaces.length === 0) {
      filas.push({
        ...base,
        documento: "Sin enlace visible",
        uuid_doc: "",
        contraparte: "",
        fecha_doc: "",
        importe_doc: "",
        ventana: "",
        metodo: "",
      });
      continue;
    }
    for (const enlace of enlaces) {
      const ventana = enVentanaAutomatica(enlace.tipo_objetivo, m.fecha, enlace.objetivo?.fecha);
      filas.push({
        ...base,
        documento: etiquetaDocumento(enlace.tipo_objetivo),
        uuid_doc: enlace.objetivo?.uuid || "",
        contraparte: [enlace.objetivo?.contraparte_nombre || "", enlace.objetivo?.contraparte_rfc || ""].filter(Boolean).join(" · "),
        fecha_doc: enlace.objetivo?.fecha || "",
        importe_doc: enlace.importe_objetivo,
        ventana: textoVentanaResultado(ventana),
        metodo: [
          enlace.objetivo?.metodo_pago ? `método ${enlace.objetivo.metodo_pago}` : "",
          enlace.objetivo?.forma_pago ? `forma ${enlace.objetivo.forma_pago}` : "",
          enlace.objetivo?.estado ? `estado ${enlace.objetivo.estado}` : "",
        ].filter(Boolean).join(" · "),
      });
    }
  }
  for (const item of reporte.sin_conciliar) {
    const m = item.movimiento;
    const sugerencias: string[] = [];
    for (const rep of item.repartos_sugeridos ?? []) {
      sugerencias.push(
        `Reparto: ${rep.objetivos
          .map((o) => `${etiquetaDocumento(o.tipo_objetivo)} ${o.objetivo_uuid.slice(0, 8)}. por ${o.importe}`)
          .join(" + ")} = ${rep.importe_total} ${rep.moneda} · ${rep.contraparte_nombre || rep.contraparte_rfc || "sin contraparte"}`,
      );
    }
    for (const s of item.sugerencias) {
      sugerencias.push(
        `${etiquetaDocumento(s.tipo_objetivo)} ${s.importe} ${s.moneda} · ${s.contraparte_nombre || s.contraparte_rfc || "sin contraparte"} · fecha ${s.fecha} · ${s.coincide_importe ? "coincide importe" : "importe distinto"} · ${s.motivos.map(textoMotivo).join("; ")}`,
      );
    }
    filas.push({
      fecha: m.fecha,
      tipo: m.tipo === "abono" ? "Abono (cobro)" : "Cargo (pago)",
      importe_mov: m.importe,
      moneda: m.moneda,
      banco: m.banco,
      cuenta: `${m.cuenta_nombre || ""} ${m.cuenta}`.trim(),
      descripcion: m.descripcion || "",
      referencia: m.referencia || "",
      estado: "Sin conciliar",
      origen: "-",
      documento: "",
      uuid_doc: "",
      contraparte: "",
      fecha_doc: "",
      importe_doc: "",
      diferencia: "",
      coincide: "",
      ventana: "",
      metodo: "",
      sugerencias: sugerencias.length ? sugerencias.join(" | ") : "Sin sugerencias exactas",
      conciliado_en: "",
    });
  }
  filas.sort(
    (a, b) =>
      String(a.fecha).localeCompare(String(b.fecha)) ||
      String(a.banco).localeCompare(String(b.banco)) ||
      String(a.descripcion).localeCompare(String(b.descripcion)),
  );
  return filas;
}

const COLUMNAS_CONCILIACION: ColumnaHoja[] = [
  { clave: "fecha", etiqueta: "Fecha mov.", ancho: 96 },
  { clave: "tipo", etiqueta: "Tipo", ancho: 104 },
  { clave: "importe_mov", etiqueta: "Importe mov.", ancho: 108, alinear: "der" },
  { clave: "moneda", etiqueta: "Moneda", ancho: 66, alinear: "centro" },
  { clave: "banco", etiqueta: "Banco", ancho: 110 },
  { clave: "cuenta", etiqueta: "Cuenta", ancho: 190, envolver: true },
  { clave: "descripcion", etiqueta: "Descripción", ancho: 250, envolver: true },
  { clave: "referencia", etiqueta: "Referencia", ancho: 120 },
  {
    clave: "estado", etiqueta: "Estado", ancho: 175,
    render: (f) => <span className={String(f.estado).startsWith("Conciliado") ? "chip chip-ok" : "chip chip-warn"}>{f.estado}</span>,
  },
  { clave: "origen", etiqueta: "Origen", ancho: 96 },
  { clave: "documento", etiqueta: "Documento", ancho: 112 },
  {
    clave: "uuid_doc", etiqueta: "UUID documento", ancho: 270,
    render: (f) => (f.uuid_doc ? <span className="mono" title={f.uuid_doc}>{f.uuid_doc}</span> : null),
  },
  { clave: "contraparte", etiqueta: "Contraparte", ancho: 220, envolver: true },
  { clave: "fecha_doc", etiqueta: "Fecha doc.", ancho: 94 },
  { clave: "importe_doc", etiqueta: "Importe doc.", ancho: 108, alinear: "der" },
  { clave: "diferencia", etiqueta: "Diferencia", ancho: 104, alinear: "der" },
  {
    clave: "coincide", etiqueta: "Coincide", ancho: 82, alinear: "centro",
    render: (f) => (f.coincide ? <span className={f.coincide === "Sí" ? "chip chip-ok" : "chip chip-warn"}>{f.coincide}</span> : null),
  },
  { clave: "ventana", etiqueta: "Ventana fecha", ancho: 160, envolver: true },
  { clave: "metodo", etiqueta: "Método / forma / estado", ancho: 200, envolver: true },
  { clave: "sugerencias", etiqueta: "Sugerencias (sin conciliar)", ancho: 320, envolver: true },
  { clave: "conciliado_en", etiqueta: "Conciliado en", ancho: 140 },
];

export default function BancoVista({
  servidor,
  token,
  rol,
  recarga,
}: {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
}) {
  const inicial = periodoAnterior();
  const puedeEditar = rol === "administrador" || rol === "fiscalista";
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [cuentaFiltro, setCuentaFiltro] = useState("");
  const [cuentas, setCuentas] = useState<CuentaBanco[]>([]);
  const [extractos, setExtractos] = useState<Extracto[]>([]);
  const [reporte, setReporte] = useState<ReporteBanco | null>(null);
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [version, setVersion] = useState(0);
  const [accionando, setAccionando] = useState("");
  const [archivo, setArchivo] = useState<File | null>(null);
  const [cuentaImportar, setCuentaImportar] = useState("");
  const [importando, setImportando] = useState(false);
  const [nuevoBanco, setNuevoBanco] = useState("");
  const [nuevoNombre, setNuevoNombre] = useState("");
  const [nuevoCuenta, setNuevoCuenta] = useState("");
  const [nuevoMoneda, setNuevoMoneda] = useState("MXN");
  const [creandoCuenta, setCreandoCuenta] = useState(false);
  const [mapeoCuentaId, setMapeoCuentaId] = useState("");
  const [mapeoTexto, setMapeoTexto] = useState("");
  const [guardandoMapeo, setGuardandoMapeo] = useState(false);
  const [manualTipo, setManualTipo] = useState<Record<string, string>>({});
  const [manualUuid, setManualUuid] = useState<Record<string, string>>({});
  const [repartoTexto, setRepartoTexto] = useState<Record<string, string>>({});

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    const parametros = new URLSearchParams({ anio: String(anio), mes: String(mes) });
    if (cuentaFiltro) parametros.set("cuenta_id", cuentaFiltro);
    Promise.all([
      pedir<{ cuentas: CuentaBanco[] }>(servidor, token, "/api/v1/banco/cuentas"),
      pedir<{ extractos: Extracto[] }>(servidor, token, "/api/v1/banco/estados"),
      pedir<ReporteBanco>(servidor, token, `/api/v1/banco/conciliacion?${parametros.toString()}`),
    ])
      .then(([c, e, r]) => {
        if (!activo) return;
        setCuentas(c.cuentas);
        setExtractos(e.extractos);
        setReporte(r);
        setCuentaImportar((actual) => actual || c.cuentas[0]?.id || "");
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, cuentaFiltro, recarga, version]);

  async function conciliarAutomatica() {
    setAccionando("automatica");
    setMensaje("");
    try {
      const datos = await pedir<{ conciliados?: number; ambiguos?: number }>(servidor, token, "/api/v1/banco/conciliacion/automatica", { method: "POST" });
      informar(`Conciliación automática ejecutada: ${datos.conciliados ?? 0} movimiento(s) conciliado(s).`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function conciliarManual(movimientoId: string, sugerencia: Sugerencia) {
    setAccionando(`${movimientoId}-${sugerencia.objetivo_uuid}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, {
        method: "POST",
        body: JSON.stringify({ tipo_objetivo: sugerencia.tipo_objetivo, objetivo_uuid: sugerencia.objetivo_uuid }),
      });
      informar("Movimiento conciliado con el documento sugerido.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function conciliarLibre(movimientoId: string) {
    const tipoObjetivo = manualTipo[movimientoId] || "factura";
    const uuid = (manualUuid[movimientoId] || "").trim();
    if (!uuid) {
      informar("Escribe el UUID de la factura o del complemento de pago para conciliar.", "error");
      return;
    }
    setAccionando(`${movimientoId}-manual`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, {
        method: "POST",
        body: JSON.stringify({ tipo_objetivo: tipoObjetivo, objetivo_uuid: uuid }),
      });
      informar("Movimiento conciliado manualmente.");
      setManualUuid((prev) => ({ ...prev, [movimientoId]: "" }));
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function ejecutarReparto(
    movimientoId: string,
    objetivos: Array<{ tipo_objetivo: string; objetivo_uuid: string }>,
    limpiar?: () => void,
  ) {
    if (objetivos.length < 2) {
      informar("Un reparto necesita al menos dos documentos.", "error");
      return;
    }
    setAccionando(`${movimientoId}-reparto`);
    setMensaje("");
    try {
      const datos = await pedir<{ reparto: { enlaces?: unknown[]; importe_objetivo_total?: string; importe_movimiento?: string } }>(
        servidor,
        token,
        `/api/v1/banco/movimientos/${movimientoId}/repartir`,
        { method: "POST", body: JSON.stringify({ objetivos }) },
      );
      informar(
        `Movimiento repartido entre ${datos.reparto.enlaces?.length ?? objetivos.length} documento(s): ` +
          `${datos.reparto.importe_objetivo_total ?? ""} contra ${datos.reparto.importe_movimiento ?? ""}, al centavo.`,
      );
      limpiar?.();
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function repartirLibre(movimientoId: string) {
    const lineas = (repartoTexto[movimientoId] || "")
      .split(/\r?\n/)
      .map((linea) => linea.trim())
      .filter(Boolean);
    if (lineas.length < 2) {
      informar("Escribe al menos dos documentos, uno por línea: factura UUID o rep UUID.", "error");
      return;
    }
    const objetivos = lineas.map((linea) => {
      const partes = linea.split(/\s+/);
      const primero = (partes[0] || "").toLowerCase();
      const uuid = (partes[1] || partes[0] || "").replace(/[;,]/g, "");
      if (partes.length >= 2 && (primero === "factura" || primero === "rep")) {
        return { tipo_objetivo: primero, objetivo_uuid: uuid };
      }
      return { tipo_objetivo: "factura", objetivo_uuid: uuid };
    });
    await ejecutarReparto(movimientoId, objetivos, () => setRepartoTexto((prev) => ({ ...prev, [movimientoId]: "" })));
  }

  function abrirMapeo(cuenta: CuentaBanco) {
    setMapeoCuentaId(cuenta.id);
    setMapeoTexto(cuenta.mapeo ? JSON.stringify(cuenta.mapeo, null, 2) : "");
    setMensaje("");
  }

  async function guardarMapeo(cuentaId: string, quitar = false) {
    let mapeo: unknown = null;
    if (!quitar) {
      const texto = mapeoTexto.trim();
      if (texto) {
        try {
          mapeo = JSON.parse(texto);
        } catch {
          informar("El mapeo no es JSON válido. Corrige la sintaxis antes de guardar.", "error");
          return;
        }
      }
    }
    setGuardandoMapeo(true);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/cuentas/${cuentaId}/mapeo`, {
        method: "PUT",
        body: JSON.stringify({ mapeo }),
      });
      informar(quitar || mapeo === null ? "Mapeo de columnas eliminado." : "Mapeo de columnas guardado.");
      setMapeoCuentaId("");
      setMapeoTexto("");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoMapeo(false);
    }
  }

  async function quitarEnlace(movimientoId: string) {
    setAccionando(movimientoId);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, { method: "DELETE" });
      informar("Enlace de conciliación eliminado.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function importarEstado(evento: FormEvent) {
    evento.preventDefault();
    if (!archivo) {
      informar("Elige un estado de cuenta en Excel, CSV o PDF con capa de texto.", "error");
      return;
    }
    if (!cuentaImportar) {
      informar("Primero crea o elige una cuenta bancaria.", "error");
      return;
    }
    setImportando(true);
    setMensaje("");
    try {
      const cuerpo = new FormData();
      cuerpo.append("archivo", archivo, archivo.name);
      cuerpo.append("cuenta_id", cuentaImportar);
      const datos = await pedir<{ extracto: Extracto; duplicado: boolean; auto_conciliacion?: { conciliados?: number } }>(
        servidor, token, "/api/v1/banco/estados", { method: "POST", body: cuerpo },
      );
      informar(
        datos.duplicado
          ? `El extracto ${datos.extracto.archivo} ya estaba importado en esa cuenta.`
          : `Extracto importado: ${datos.extracto.movimientos_nuevos} movimiento(s) nuevo(s), ${datos.extracto.movimientos_duplicados} duplicado(s); ${datos.auto_conciliacion?.conciliados ?? 0} conciliado(s) automáticamente.`,
      );
      setArchivo(null);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setImportando(false);
    }
  }

  async function crearCuenta(evento: FormEvent) {
    evento.preventDefault();
    setCreandoCuenta(true);
    setMensaje("");
    try {
      const datos = await pedir<{ cuenta: CuentaBanco }>(servidor, token, "/api/v1/banco/cuentas", {
        method: "POST",
        body: JSON.stringify({ banco: nuevoBanco, nombre: nuevoNombre, cuenta: nuevoCuenta, moneda: nuevoMoneda }),
      });
      informar(`Cuenta creada: ${datos.cuenta.banco} ${datos.cuenta.cuenta}.`);
      setNuevoBanco("");
      setNuevoNombre("");
      setNuevoCuenta("");
      setNuevoMoneda("MXN");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setCreandoCuenta(false);
    }
  }

  const totalSinConciliar = reporte?.sin_conciliar.length ?? 0;
  const docsSinRespaldo = [...(reporte?.facturas_pue_sin_respaldo ?? []), ...(reporte?.rep_sin_respaldo ?? [])];
  const filasConciliacion = reporte ? construirFilasConciliacion(reporte) : [];
  const cuentaMapeo = cuentas.find((c) => c.id === mapeoCuentaId) || null;

  return (
    <>
      <section className="panel">
        <div className="filtros">
          <div className="fila-tres filtro-periodo">
            <label>
              Mes
              <select value={mes} onChange={(e) => setMes(Number(e.target.value))}>
                {MESES.map((nombre, i) => (
                  <option key={nombre} value={i + 1}>{nombre}</option>
                ))}
              </select>
            </label>
            <label>
              Año
              <input type="number" min={2000} max={2100} value={anio} onChange={(e) => setAnio(Number(e.target.value))} />
            </label>
            <label>
              Cuenta
              <select value={cuentaFiltro} onChange={(e) => setCuentaFiltro(e.target.value)}>
                <option value="">Todas las cuentas</option>
                {cuentas.map((c) => (
                  <option key={c.id} value={c.id}>{c.banco} · {c.nombre || c.cuenta} ({c.moneda})</option>
                ))}
              </select>
            </label>
          </div>
          {reporte && (
            <div className="acciones-fila">
              <span className="chip chip-muted">{reporte.resumen.movimientos} movimiento(s)</span>
              <span className="chip chip-ok">{reporte.resumen.conciliados} conciliado(s)</span>
              <span className={totalSinConciliar > 0 ? "chip chip-warn" : "chip chip-ok"}>{totalSinConciliar} sin conciliar</span>
            </div>
          )}
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {cargando && !reporte && <div className="vacio"><strong>Cargando conciliación bancaria.</strong></div>}
        {reporte && (
          <>
            <div className="resumen-factura">
              <div><span>Movimientos del mes</span><strong>{reporte.resumen.movimientos}</strong></div>
              <div><span>Conciliados</span><strong>{reporte.resumen.conciliados}</strong></div>
              <div><span>Sin conciliar</span><strong>{reporte.resumen.sin_conciliar}</strong></div>
              <div><span>Docs sin respaldo</span><strong>{docsSinRespaldo.length}</strong></div>
            </div>
            {Object.keys(reporte.resumen.por_moneda).length > 0 && (
              <div className="tabla-envoltura espacio-arriba">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Moneda</th>
                      <th className="der">Abonos</th>
                      <th className="der">Cargos</th>
                      <th className="der">Conciliado</th>
                      <th className="der">Sin conciliar</th>
                      <th className="der">Diferencia</th>
                      <th>Al centavo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(reporte.resumen.por_moneda).map(([moneda, datos]) => (
                      <tr key={moneda}>
                        <td><strong>{moneda}</strong></td>
                        <td className="der">{datos.abonos.count} · {datos.abonos.importe}</td>
                        <td className="der">{datos.cargos.count} · {datos.cargos.importe}</td>
                        <td className="der">{datos.conciliados} · {datos.conciliados_importe}</td>
                        <td className="der">{datos.sin_conciliar} · {datos.sin_conciliar_importe}</td>
                        <td className="der">{datos.diferencia_absoluta}</td>
                        <td><span className={datos.conciliado_al_centavo ? "chip chip-ok" : "chip chip-warn"}>{datos.conciliado_al_centavo ? "Sí" : "Revisar"}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(reporte.periodo.mes)}/{reporte.periodo.anio} ({reporte.periodo.desde} a {reporte.periodo.hasta}) · empresa {reporte.periodo.empresa_rfc}.
              {reporte.estados_con_diferencia_saldo.length > 0 ? ` Extractos con saldo que no cuadra: ${reporte.estados_con_diferencia_saldo.length}.` : " Sin diferencias de saldo en extractos del periodo."}
            </p>
          </>
        )}
      </section>

      <section className="panel separado">
        <div className="filtros">
          <h3 className="subtitulo">Cuentas bancarias y extractos</h3>
          {puedeEditar && (
            <button className="boton boton-secundario" onClick={() => void conciliarAutomatica()} disabled={accionando !== ""}>
              {accionando === "automatica" ? "Conciliando." : "Conciliar automática"}
            </button>
          )}
        </div>
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr><th>Banco</th><th>Nombre</th><th>Cuenta</th><th>Moneda</th><th>Mapeo de columnas</th><th></th></tr>
            </thead>
            <tbody>
              {cuentas.map((c) => (
                <tr key={c.id}>
                  <td><strong>{c.banco}</strong></td>
                  <td>{c.nombre || "-"}</td>
                  <td className="mono">{c.cuenta}</td>
                  <td>{c.moneda}</td>
                  <td><span className={c.mapeo ? "chip chip-ok" : "chip chip-muted"}>{c.mapeo ? "guardado" : "sin mapeo"}</span></td>
                  <td>
                    {puedeEditar && (
                      <button className="boton boton-fantasma" onClick={() => abrirMapeo(c)}>Editar mapeo</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {cuentas.length === 0 && (
            <div className="vacio">
              <strong>No hay cuentas bancarias.</strong>
              <span>Crea la primera abajo para poder importar estados de cuenta.</span>
            </div>
          )}
        </div>

        {cuentaMapeo && (
          <form
            className="tarjeta-form espacio-arriba"
            onSubmit={(e) => {
              e.preventDefault();
              void guardarMapeo(cuentaMapeo.id);
            }}
          >
            <div className="filtros">
              <h4 className="subtitulo">Mapeo de columnas · {cuentaMapeo.banco} {cuentaMapeo.cuenta}</h4>
              <button className="boton boton-fantasma" type="button" onClick={() => setMapeoCuentaId("")}>Cerrar</button>
            </div>
            <p className="nota">
              JSON con hoja, fila_cabecera, formato_fecha y columnas (fecha, descripcion, monto o cargo/abono, tipo, saldo).
              Déjalo vacío o usa «Quitar mapeo» para que la cuenta vuelva a detectar encabezados automáticamente.
            </p>
            <textarea
              className="textarea-json"
              value={mapeoTexto}
              onChange={(e) => setMapeoTexto(e.target.value)}
              placeholder={'{"columnas":{"fecha":"Día","descripcion":"Mov","monto":"Cuánto","tipo":"Naturaleza"}}'}
              disabled={guardandoMapeo}
            />
            <div className="acciones-fila">
              <button className="boton boton-primario" type="submit" disabled={guardandoMapeo}>
                {guardandoMapeo ? "Guardando." : "Guardar mapeo"}
              </button>
              <button className="boton boton-secundario" type="button" disabled={guardandoMapeo} onClick={() => void guardarMapeo(cuentaMapeo.id, true)}>
                Quitar mapeo
              </button>
            </div>
          </form>
        )}

        <div className="rejilla-dos espacio-arriba">
          <form className="tarjeta-form" onSubmit={importarEstado}>
            <h4 className="subtitulo">Importar estado de cuenta</h4>
            <p className="nota">Excel (.xlsx), CSV o PDF con capa de texto y tabla de columnas del banco. Un PDF escaneado o sin columnas reconocibles se rechaza con explicación. Se concilia automáticamente al guardar.</p>
            <div className="fila-tres">
              <label>
                Cuenta
                <select value={cuentaImportar} onChange={(e) => setCuentaImportar(e.target.value)} disabled={!puedeEditar || importando}>
                  <option value="">Elige cuenta</option>
                  {cuentas.map((c) => (
                    <option key={c.id} value={c.id}>{c.banco} · {c.nombre || c.cuenta}</option>
                  ))}
                </select>
              </label>
              <label>
                Archivo
                <input type="file" accept=".xlsx,.csv,.tsv,.txt,.pdf,application/pdf" disabled={!puedeEditar || importando} onChange={(e) => setArchivo(e.target.files?.[0] || null)} />
              </label>
            </div>
            <button className="boton boton-primario" type="submit" disabled={!puedeEditar || importando || cuentas.length === 0}>
              {importando ? "Importando." : "Importar estado"}
            </button>
            {!puedeEditar && <p className="nota">Tu rol es de solo lectura: no puedes importar estados ni conciliar.</p>}
          </form>

          <form className="tarjeta-form" onSubmit={crearCuenta}>
            <h4 className="subtitulo">Nueva cuenta bancaria</h4>
            <p className="nota">El mapeo de columnas especiales se guarda por API en la cuenta; aquí se capturan los datos básicos.</p>
            <div className="fila-tres">
              <label>
                Banco
                <input value={nuevoBanco} onChange={(e) => setNuevoBanco(e.target.value)} placeholder="BBVA" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Nombre
                <input value={nuevoNombre} onChange={(e) => setNuevoNombre(e.target.value)} placeholder="Cuenta operativa" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Cuenta
                <input value={nuevoCuenta} onChange={(e) => setNuevoCuenta(e.target.value)} placeholder="0123456789" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Moneda
                <input value={nuevoMoneda} onChange={(e) => setNuevoMoneda(e.target.value.toUpperCase())} maxLength={3} disabled={!puedeEditar || creandoCuenta} />
              </label>
            </div>
            <button className="boton boton-secundario" type="submit" disabled={!puedeEditar || creandoCuenta}>
              {creandoCuenta ? "Creando." : "Crear cuenta"}
            </button>
          </form>
        </div>

        <h4 className="subtitulo espacio-arriba">Extractos importados</h4>
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr>
                <th>Archivo</th><th>Cuenta</th><th>Periodo</th>
                <th className="der">Saldo inicial</th><th className="der">Saldo final</th>
                <th className="der">Nuevos</th><th>Cuadre de saldo</th><th>Importado</th>
              </tr>
            </thead>
            <tbody>
              {extractos.map((e) => {
                const cuadre = e.cuadre_saldo;
                const textoCuadre = cuadre ? (cuadre.cuadra === true ? "cuadra" : cuadre.cuadra === false ? "no cuadra" : "no verificable") : "sin saldo";
                const claseCuadre = cuadre && cuadre.cuadra === true ? "chip chip-ok" : cuadre && cuadre.cuadra === false ? "chip chip-bad" : "chip chip-muted";
                return (
                  <tr key={e.id}>
                    <td><strong>{e.archivo}</strong><div className="subtexto">{e.moneda}</div></td>
                    <td>{e.banco || "-"}<div className="subtexto">{e.cuenta_nombre || e.cuenta || "-"}</div></td>
                    <td>{fechaCorta(e.periodo_desde)} a {fechaCorta(e.periodo_hasta)}</td>
                    <td className="der">{e.saldo_inicial ?? "-"}</td>
                    <td className="der">{e.saldo_final ?? "-"}</td>
                    <td className="der">{e.movimientos_nuevos}<div className="subtexto">{e.movimientos_duplicados} dup.</div></td>
                    <td><span className={claseCuadre}>{textoCuadre}</span></td>
                    <td>{fechaHora(e.importado_en)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {extractos.length === 0 && <div className="vacio"><strong>Sin extractos importados.</strong><span>Sube un Excel, CSV o PDF con texto del banco.</span></div>}
        </div>
      </section>

      {reporte && (
        <section className="panel separado">
          <h3 className="subtitulo">Conciliación del mes</h3>
          <p className="nota">
            Cómo se compara: solo se concilia automáticamente cuando hay un único documento candidato con la misma dirección, moneda e importe al centavo y la fecha dentro de la ventana. Con dos o más candidatos, o con un solo indicio, queda como sugerencia para que una persona decida. Esta conciliación enlaza el movimiento bancario con la factura PUE o el REP y muestra la diferencia; no genera pólizas contables. Las pólizas del mes y el estado de resultados se consultan en la app Contabilidad CFDI.
          </p>
          {reporte.conciliados.length === 0 && reporte.sin_conciliar.length === 0 && (
            <div className="vacio"><strong>No hay movimientos bancarios en este periodo.</strong><span>Importa un estado de cuenta o cambia el mes.</span></div>
          )}
          {filasConciliacion.length > 0 && (
            <div className="espacio-arriba espacio-abajo">
              <HojaCalculo
                titulo="Detalle de conciliación (hoja de cálculo)"
                descripcion="Una fila por cada enlace entre movimiento bancario y documento (factura PUE o REP), y una fila por movimiento sin conciliar con sus sugerencias. Busca, selecciona celdas o copia la hoja en TSV para Excel."
                columnas={COLUMNAS_CONCILIACION}
                filas={filasConciliacion}
                filaClave={(_f, i) => `conciliacion-${i}`}
                claseFila={(f) => (String(f.estado).startsWith("Conciliado") ? "" : "hoja-fila-sutil")}
                alturaMaxima={440}
                textoVacio="No hay movimientos bancarios en este periodo."
              />
            </div>
          )}
          {reporte.sin_conciliar.length > 0 && (
            <>
              <h4 className="subtitulo">Movimientos sin conciliar ({reporte.sin_conciliar.length})</h4>
              <div className="lista-tarjetas">
                {reporte.sin_conciliar.map((item) => {
                  const m = item.movimiento;
                  return (
                    <article key={m.id} className="trabajo-card">
                      <div className="trabajo-fila">
                        <div>
                          <strong>{fechaCorta(m.fecha)} · {m.tipo} · {m.importe} {m.moneda}</strong>
                          <div className="subtexto">{m.banco} · {m.cuenta_nombre} · {m.cuenta}</div>
                        </div>
                        <span className="chip chip-warn">sin conciliar</span>
                      </div>
                      <div className="subtexto">{m.descripcion}{m.referencia ? ` · ref. ${m.referencia}` : ""}</div>
                      {item.sugerencias.length === 0 ? (
                        <div className="nota">Sin sugerencias exactas; revisa importe, fecha o referencia, o concilia a mano con el UUID.</div>
                      ) : (
                        <div className="lista-sugerencias">
                          {item.sugerencias.map((s) => {
                            const diferencia = aCentavos(s.importe) - aCentavos(m.importe);
                            const ventana = enVentanaAutomatica(s.tipo_objetivo, m.fecha, s.fecha);
                            return (
                              <div key={`${s.tipo_objetivo}-${s.objetivo_uuid}`} className="sugerencia-comparacion">
                                <div className="trabajo-fila">
                                  <div>
                                    <strong>{etiquetaDocumento(s.tipo_objetivo)} · {s.importe} {s.moneda}</strong>
                                    <div className="subtexto">
                                      {s.contraparte_nombre || s.contraparte_rfc || "contraparte no disponible"}
                                      {s.contraparte_nombre && s.contraparte_rfc ? ` · ${s.contraparte_rfc}` : ""} · fecha {fechaCorta(s.fecha)}
                                    </div>
                                    <div className="subtexto mono">{s.objetivo_uuid}</div>
                                  </div>
                                  {puedeEditar && (
                                    <button
                                      className="boton boton-secundario"
                                      disabled={accionando !== ""}
                                      onClick={() => void conciliarManual(m.id, s)}
                                    >
                                      {accionando === `${m.id}-${s.objetivo_uuid}` ? "Conciliando." : "Conciliar"}
                                    </button>
                                  )}
                                </div>
                                <div className="comparacion-hechos">
                                  <span className={s.coincide_importe ? "hecho-ok" : "hecho-alerta"}>
                                    Importe: movimiento {m.importe} vs documento {s.importe} → {s.coincide_importe ? "coincide" : `no coincide (diferencia ${fmtDiferencia(diferencia)})`}
                                  </span>
                                  <span className={ventana === false ? "hecho-alerta" : "hecho-ok"}>
                                    Fecha: {textoFechaBanco(m.fecha, s.fecha)} ({textoVentanaResultado(ventana)})
                                  </span>
                                  <span>Motivo de la sugerencia: {s.motivos.map(textoMotivo).join("; ")}</span>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                      {(item.repartos_sugeridos ?? []).length > 0 && (
                        <div className="lista-sugerencias">
                          {(item.repartos_sugeridos ?? []).map((rep, i) => (
                            <div key={`${m.id}-rep-${i}`} className="acciones-fila">
                              <span className="subtexto">
                                <span className="chip chip-ok">reparto exacto</span>{" "}
                                {rep.objetivos
                                  .map((o) => `${o.tipo_objetivo === "rep" ? "REP" : "factura"} ${o.objetivo_uuid.slice(0, 8)}. (${o.importe})`)
                                  .join(" + ")}{" "}
                                = {rep.importe_total} {rep.moneda} · {rep.contraparte_rfc || "-"}
                              </span>
                              {puedeEditar && (
                                <button
                                  className="boton boton-secundario"
                                  disabled={accionando !== ""}
                                  onClick={() =>
                                    void ejecutarReparto(
                                      m.id,
                                      rep.objetivos.map((o) => ({ tipo_objetivo: o.tipo_objetivo, objetivo_uuid: o.objetivo_uuid })),
                                    )
                                  }
                                >
                                  {accionando === `${m.id}-reparto` ? "Repartiendo." : "Repartir"}
                                </button>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                      {puedeEditar && (
                        <div className="acciones-fila conciliacion-manual">
                          <select
                            value={manualTipo[m.id] || "factura"}
                            onChange={(e) => setManualTipo((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            disabled={accionando !== ""}
                          >
                            <option value="factura">Factura PUE</option>
                            <option value="rep">Complemento REP</option>
                          </select>
                          <input
                            className="mono"
                            value={manualUuid[m.id] || ""}
                            onChange={(e) => setManualUuid((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            placeholder="UUID de la factura o del REP"
                            disabled={accionando !== ""}
                          />
                          <button className="boton boton-primario" type="button" disabled={accionando !== ""} onClick={() => void conciliarLibre(m.id)}>
                            {accionando === `${m.id}-manual` ? "Conciliando." : "Conciliar manual"}
                          </button>
                        </div>
                      )}
                      {puedeEditar && (
                        <details className="reparto-manual">
                          <summary>Repartir entre varios documentos (suma exacta)</summary>
                          <p className="nota">
                            Un documento por línea: <code>factura UUID</code> o <code>rep UUID</code>. La suma de los importes
                            debe ser igual al movimiento; si no cuadra al centavo, el servidor lo rechaza y explica la diferencia.
                          </p>
                          <textarea
                            className="textarea-json"
                            value={repartoTexto[m.id] || ""}
                            onChange={(e) => setRepartoTexto((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            placeholder={"factura 11111111-1111-1111-1111-111111111111\nfactura 22222222-2222-2222-2222-222222222222"}
                            disabled={accionando !== ""}
                          />
                          <div className="acciones-fila">
                            <button
                              className="boton boton-secundario"
                              type="button"
                              disabled={accionando !== ""}
                              onClick={() => void repartirLibre(m.id)}
                            >
                              {accionando === `${m.id}-reparto` ? "Repartiendo." : "Repartir manual"}
                            </button>
                          </div>
                        </details>
                      )}
                    </article>
                  );
                })}
              </div>
            </>
          )}

          {reporte.conciliados.length > 0 && (
            <>
              <h4 className="subtitulo espacio-arriba">Movimientos conciliados ({reporte.conciliados.length})</h4>
              <div className="lista-tarjetas">
                {reporte.conciliados.map((item) => {
                  const m = item.movimiento;
                  const enlaces = item.conciliaciones?.length ? item.conciliaciones : item.conciliacion ? [item.conciliacion] : [];
                  const importeMovC = aCentavos(m.importe);
                  const importeDocsC = enlaces.reduce((suma, e) => suma + aCentavos(e.importe_objetivo), 0);
                  const diferenciaC = importeDocsC - importeMovC;
                  const alCentavo = enlaces.length > 0 && diferenciaC === 0;
                  const origen = enlaces[0]?.origen || item.conciliacion?.origen || "manual";
                  const direccionEsperada = m.tipo === "abono" ? "cobro" : "pago";
                  const direccionOk = enlaces.length > 0 && enlaces.every((e) => !e.objetivo?.direccion || e.objetivo.direccion === direccionEsperada);
                  const monedas = Array.from(new Set(enlaces.map((e) => e.objetivo?.moneda || "?")));
                  const monedaOk = monedas.length > 0 && monedas.every((moneda) => moneda === m.moneda);
                  const conciliadoEn = enlaces.find((e) => e.conciliado_en)?.conciliado_en;
                  return (
                    <article key={m.id} className="trabajo-card conciliado-card">
                      <div className="trabajo-fila">
                        <div>
                          <strong>{fechaCorta(m.fecha)} · {m.tipo === "abono" ? "abono (cobro)" : "cargo (pago)"} · {m.importe} {m.moneda}</strong>
                          <div className="subtexto">{m.banco} · {m.cuenta_nombre || m.cuenta} · {m.cuenta}</div>
                        </div>
                        <div className="acciones-fila">
                          {item.reparto && <span className="chip chip-ok">Reparto 1:{enlaces.length}</span>}
                          <span className={alCentavo ? "chip chip-ok" : "chip chip-warn"}>
                            {alCentavo ? "Coincide al centavo" : `Diferencia ${fmtDiferencia(diferenciaC)}`}
                          </span>
                        </div>
                      </div>
                      <div className="subtexto">{m.descripcion}{m.referencia ? ` · ref. ${m.referencia}` : ""}</div>

                      <div className="comparacion-banco">
                        <div className="comparacion-lado">
                          <span className="comparacion-titulo">Movimiento bancario</span>
                          <strong>{m.importe} {m.moneda}</strong>
                          <span className="subtexto">{fechaCorta(m.fecha)} · {m.banco} · {m.cuenta_nombre || m.cuenta}</span>
                          <span className="subtexto">{m.tipo === "abono" ? "Abono: entra dinero (cobro)" : "Cargo: sale dinero (pago)"}</span>
                        </div>
                        <div className="comparacion-vs" aria-hidden="true">se cruza con</div>
                        <div className="comparacion-lado">
                          <span className="comparacion-titulo">{enlaces.length > 1 ? `Documentos conciliados (${enlaces.length})` : "Documento conciliado"}</span>
                          {enlaces.length === 0 && <span className="subtexto">El enlace no tiene objetivo visible.</span>}
                          {enlaces.map((e) => (
                            <div key={e.id} className="comparacion-doc">
                              <strong>{etiquetaDocumento(e.tipo_objetivo)} · {e.importe_objetivo} {e.objetivo?.moneda || ""}</strong>
                              <span className="subtexto">
                                {e.objetivo?.contraparte_nombre || e.objetivo?.contraparte_rfc || "contraparte no disponible"}
                                {e.objetivo?.contraparte_nombre && e.objetivo?.contraparte_rfc ? ` · ${e.objetivo.contraparte_rfc}` : ""}
                              </span>
                              <span className="subtexto">
                                Fecha documento {e.objetivo?.fecha ? fechaCorta(e.objetivo.fecha) : "-"}
                                {e.objetivo?.metodo_pago ? ` · método ${e.objetivo.metodo_pago}` : ""}
                                {e.objetivo?.forma_pago ? ` · forma de pago ${e.objetivo.forma_pago}` : ""}
                                {e.objetivo?.estado ? ` · estado ${e.objetivo.estado}` : ""}
                              </span>
                              <span className="subtexto mono">{e.objetivo?.uuid || "UUID no disponible"}</span>
                              {(e.objetivo?.facturas?.length ?? 0) > 0 && (
                                <span className="subtexto">
                                  Aplica a: {(e.objetivo?.facturas || []).map((f) => `parcialidad ${f.num_parcialidad} por ${f.imp_pagado} a factura ${f.factura_uuid.slice(0, 8)}.`).join("; ")}
                                </span>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>

                      <div className="comparacion-hechos">
                        <span className={alCentavo ? "hecho-ok" : "hecho-alerta"}>
                          Importe: {enlaces.length > 1 ? `suma de documentos ${fmtCentavos(importeDocsC)} vs ` : `documento ${fmtCentavos(importeDocsC)} vs `}
                          movimiento {m.importe} {m.moneda} → {alCentavo ? "coincide al centavo" : `diferencia ${fmtDiferencia(diferenciaC)} ${m.moneda}`}
                        </span>
                        <span className={monedaOk ? "hecho-ok" : "hecho-alerta"}>
                          Moneda: movimiento {m.moneda} vs documento {monedas.join(", ") || "?"} → {monedaOk ? "coincide" : "revisar"}
                        </span>
                        <span className={direccionOk ? "hecho-ok" : "hecho-alerta"}>
                          Dirección: {m.tipo === "abono" ? "abono" : "cargo"} = {direccionEsperada} vs documento {enlaces.map((e) => e.objetivo?.direccion || "?").join(", ") || "?"} → {direccionOk ? "coincide" : "revisar"}
                        </span>
                        {enlaces.map((e) => {
                          const ventana = enVentanaAutomatica(e.tipo_objetivo, m.fecha, e.objetivo?.fecha);
                          return (
                            <span key={`fecha-${e.id}`} className={ventana === false ? "hecho-alerta" : "hecho-ok"}>
                              Fecha: {textoFechaBanco(m.fecha, e.objetivo?.fecha)} ({textoVentanaResultado(ventana)}; {textoVentana(e.tipo_objetivo)})
                            </span>
                          );
                        })}
                      </div>

                      <div className="acciones-fila">
                        <span className="chip chip-muted">Origen: {etiquetaOrigen(origen)}</span>
                        {origen === "automatica" && <span className="subtexto">Único candidato con la misma dirección, moneda e importe al centavo dentro de la ventana.</span>}
                        {conciliadoEn && <span className="subtexto">Conciliado {fechaHora(conciliadoEn)}</span>}
                        {puedeEditar && (
                          <button className="boton boton-fantasma" disabled={accionando !== ""} onClick={() => void quitarEnlace(m.id)}>
                            {accionando === m.id ? "Quitando." : "Quitar enlace"}
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            </>
          )}

          {docsSinRespaldo.length > 0 && (
            <>
              <h4 className="subtitulo espacio-arriba">Documentos sin respaldo bancario ({docsSinRespaldo.length})</h4>
              <p className="nota">{reporte.nota_facturas_pue || "Señales para revisar, no errores."}</p>
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr><th>Tipo</th><th>UUID</th><th>Dirección</th><th>Fecha</th><th className="der">Importe</th><th>Contraparte</th><th>Movimientos parecidos</th></tr>
                  </thead>
                  <tbody>
                    {docsSinRespaldo.slice(0, 60).map((d, i) => (
                      <tr key={`${d.tipo_objetivo}-${d.uuid}-${i}`}>
                        <td>{d.tipo_objetivo || "-"}</td>
                        <td className="mono">{d.uuid ? `${d.uuid.slice(0, 8)}.` : "-"}</td>
                        <td>{d.direccion || "-"}</td>
                        <td>{d.fecha ? fechaCorta(d.fecha) : "-"}</td>
                        <td className="der">{d.importe} {d.moneda}</td>
                        <td>{d.contraparte_nombre || d.contraparte_rfc || "-"}</td>
                        <td>
                          {(d.movimientos_parecidos || []).length === 0
                            ? "ninguno"
                            : `${(d.movimientos_parecidos || []).length} parecido(s): ${(d.movimientos_parecidos || []).slice(0, 2).map((x) => `${x.fecha} ${x.importe} ${x.moneda} ${x.banco}`).join("; ")}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      )}
    </>
  );
}
