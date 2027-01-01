import { FormEvent, useEffect, useRef, useState } from "react";
import { descargarArchivo, ErrorApi, pedir, registrarCopiaHoja } from "./api";
import { claseEstado, dosDigitos, EtiquetaEstado, mensajeDe, periodoAnterior } from "./comun";
import ContabilidadConfig from "./ContabilidadConfig";
import HojaCalculo, { type ColumnaHoja, type EstadoExportacionHoja, type FilaHoja } from "./HojaCalculo";

type ReglaEstado = { id?: string; tipo?: string; patron?: string; prioridad?: number | null } | null;

type FilaDetalleEstado = {
  factura_uuid: string;
  tipo_cfdi: string;
  fecha: string;
  ambito: string;
  rfc_contraparte: string;
  nombre_contraparte: string;
  concepto_id?: string | null;
  item_clave: string;
  origen_item?: string;
  clave_prod_serv?: string;
  descripcion?: string;
  signo?: number;
  importe: string;
  origen_clasificacion?: "regla" | "manual";
  regla?: ReglaEstado;
  justificacion?: string | null;
  pregunta_id?: string | null;
  motivo?: string;
  clave_pregunta?: string;
};

type CuentaEstado = {
  cuenta_id: string;
  codigo: string;
  nombre: string;
  tipo: string;
  deducible: boolean;
  contexto: string | null;
  presupuesto_mensual: string | null;
  importe: string;
  conceptos: number;
  facturas: number;
  filas: FilaDetalleEstado[];
};

type FilaCuentaHoja = {
  grupo: string;
  clave: string;
  codigo: string;
  nombre: string;
  importe: string;
  conceptos: number | string;
  facturas: number | string;
  atributos: string;
  resumen: boolean;
};

type BloqueEstado = { cuentas: CuentaEstado[]; total: string };

type DiferenciaCierre = {
  tipo?: string;
  factura_uuid?: string;
  item_clave?: string;
  descripcion?: string | null;
  antes?: string | null;
  ahora?: string | null;
  cuenta_antes?: string | null;
  cuenta_ahora?: string | null;
  importe?: string | null;
  importe_antes?: string | null;
  importe_ahora?: string | null;
  periodo_foto?: string;
  periodo_actual?: string;
  bloque?: string;
  grupo?: string;
  campo?: string;
};

type EstadoResultados = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre: string };
  estado?: string;
  completo: boolean;
  polizas?: { completa: boolean; etiqueta: string; exportable: boolean; contabilizable?: boolean };
  cerrado?: boolean;
  version?: number | null;
  usuario?: string | null;
  usuario_nombre?: string | null;
  fecha?: string | null;
  hash?: string | null;
  numero_diferencias?: number;
  diferencias?: DiferenciaCierre[];
  diferencias_iva?: DiferenciaCierre[];
  avisos_iva?: string[];
  estado_cierre?: string;
  borrador?: boolean;
  aviso_iva?: string | null;
  libro_iva_incluido?: boolean;
  iva_incluido?: boolean;
  iva_etiqueta?: string | null;
  iva_motivo?: string | null;
  catalogo?: { cuentas: number; activas: number };
  ingresos: BloqueEstado;
  costos: BloqueEstado;
  gastos: BloqueEstado;
  utilidad_bruta: string;
  utilidad_operativa: string;
  resultado: string;
  pendientes: { importe: string; emitidas_importe: string; recibidas_importe: string; filas: FilaDetalleEstado[] };
  cuadre: {
    base_total: string;
    base_clasificada: string;
    base_sin_clasificar: string;
    base_facturas: string;
    diferencia_vs_facturas: string;
    cuadra: boolean;
    facturas_incluidas: number;
    facturas_excluidas: number;
  };
  excluidas: Array<{ factura_uuid?: string; motivo?: string; [k: string]: unknown }>;
  estado_clasificacion: {
    completo: boolean;
    cola_en_cero: boolean;
    pendientes: number;
    por_regla: number;
    manuales: number;
    preguntas_abiertas: number;
    preguntas_abiertas_clasificacion: number;
    preguntas_abiertas_contexto: number;
  };
};

type PolizaFila = {
  cuenta_codigo: string;
  cuenta_nombre: string;
  tipo_cuenta: string;
  fecha: string;
  tipo_cfdi: string;
  ambito: string;
  factura_uuid: string;
  contraparte_rfc: string;
  contraparte_nombre: string;
  item_clave: string;
  clave_prod_serv: string;
  descripcion: string;
  debe: string;
  haber: string;
  origen_clasificacion: string;
  regla: string;
  justificacion: string;
  registrado_por?: string;
  registrado_en?: string;
};

type PolizasRespuesta = {
  tipo: string;
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc?: string; empresa_nombre?: string };
  completo: boolean;
  polizas?: { completa: boolean; etiqueta: string; exportable: boolean; contabilizable?: boolean };
  cola_en_cero: boolean;
  cuadre: EstadoResultados["cuadre"];
  columnas: string[];
  filas: PolizaFila[];
  totales: { filas: number; debe: string; haber: string };
  pendientes: { importe: string; filas: number };
};

function etiquetaOrigenPoliza(origen: string): string {
  if (origen === "regla") return "Regla";
  if (origen === "manual") return "Manual";
  if (origen === "sin_clasificar") return "Sin clasificar";
  return origen || "-";
}

function claseOrigenPoliza(origen: string): string {
  if (origen === "regla") return "chip chip-ok";
  if (origen === "sin_clasificar") return "chip chip-warn";
  return "chip chip-muted";
}

type CuentaContable = {
  id: string;
  codigo: string;
  nombre: string;
  tipo: string;
  deducible: boolean;
  contexto: string | null;
  presupuesto_mensual: string | null;
  activa: boolean;
};

type OpcionPregunta = {
  cuenta_id?: string;
  cuenta_codigo?: string;
  cuenta_nombre?: string;
  [k: string]: unknown;
};

type PreguntaContable = {
  id: string;
  clave: string;
  tipo: string;
  estado: string;
  periodo_anio: number;
  periodo_mes: number;
  factura_uuid?: string | null;
  item_clave?: string | null;
  ambito?: string | null;
  rfc_contraparte?: string | null;
  nombre_contraparte?: string | null;
  clave_prod_serv?: string | null;
  descripcion?: string | null;
  importe?: string | null;
  signo?: number | null;
  motivo?: string | null;
  opciones?: OpcionPregunta[];
  pregunta: string;
  creada_en?: string;
};

type AlertaContable = {
  id: string;
  tipo: string;
  gravedad: string;
  titulo?: string;
  mensaje: string;
  importe?: string | null;
  factura_uuid?: string | null;
  concepto_id?: string | null;
  evidencia?: unknown;
  sugerencia?: string | null;
};

type RespuestaAlertas = {
  alertas: AlertaContable[];
  resumen?: { total?: number };
  nota?: string;
};

type ContextoFacturaGuardado = {
  id?: string | null;
  unidad: string;
  placas: string;
  uso: string;
  kilometraje?: string | null;
  responsable?: string;
  nota?: string;
  completo?: boolean;
};

type FilaContextoFactura = {
  factura_uuid: string;
  fecha: string;
  rfc_contraparte: string;
  nombre_contraparte: string;
  cuenta_codigo: string;
  cuentas?: Array<{ codigo: string; nombre: string }>;
  importe: string;
  conceptos: number;
  descripcion: string;
  contexto: ContextoFacturaGuardado | null;
  completo: boolean;
};

type RespuestaContextosFactura = {
  periodo?: { anio: number; mes: number };
  contextos: FilaContextoFactura[];
};

type RespuestaClasif = { cuentaId: string; justificacion: string; recordar: boolean };
type RespuestaContexto = { unidad: string; placas: string; uso: string; responsable: string; nota: string };
type RespuestaContextoFactura = { unidad: string; placas: string; uso: string; kilometraje: string; responsable: string; nota: string };
type RespuestaDuplicado = { decision: "" | "gasto_distinto" | "duplicado"; motivo: string };

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

const CLASIF_VACIA: RespuestaClasif = { cuentaId: "", justificacion: "", recordar: false };
const CONTEXTO_VACIO: RespuestaContexto = { unidad: "", placas: "", uso: "", responsable: "", nota: "" };
const CONTEXTO_FACTURA_VACIO: RespuestaContextoFactura = { unidad: "", placas: "", uso: "", kilometraje: "", responsable: "", nota: "" };
const DUPLICADO_VACIO: RespuestaDuplicado = { decision: "", motivo: "" };

function contextoFacturaValor(fila: FilaContextoFactura | undefined): RespuestaContextoFactura {
  const ctx = fila?.contexto;
  if (!ctx) return CONTEXTO_FACTURA_VACIO;
  return {
    unidad: ctx.unidad || "",
    placas: ctx.placas || "",
    uso: ctx.uso || "",
    kilometraje: ctx.kilometraje || "",
    responsable: ctx.responsable || "",
    nota: ctx.nota || "",
  };
}

function importeConMiles(centavos: number): string {
  const negativo = centavos < 0;
  const absoluto = Math.abs(centavos);
  const entero = Math.floor(absoluto / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const decimales = String(absoluto % 100).padStart(2, "0");
  return `${negativo ? "-" : ""}${entero}.${decimales}`;
}

function centavosDeImporte(valor: unknown): number {
  const limpio = String(valor ?? "").replace(/,/g, "").replace(/−/g, "-").trim();
  if (!limpio) return 0;
  const numero = Number(limpio);
  return Number.isFinite(numero) ? Math.round(numero * 100) : 0;
}

function textoImportePlano(centavos: number): string {
  const signo = centavos < 0 ? "-" : "";
  const absoluto = Math.abs(centavos);
  return `${signo}${Math.floor(absoluto / 100)}.${String(absoluto % 100).padStart(2, "0")}`;
}

function renderImporteResultado(valor: unknown, esUtilidad = false) {
  const texto = String(valor ?? "");
  if (esUtilidad && (texto.startsWith("-") || texto.startsWith("−"))) {
    return (
      <span className="importe-resultado">
        <span className="importe-negativo">{texto}</span>
        <span className="subtexto"> pérdida</span>
      </span>
    );
  }
  return <span className="importe-resultado">{texto}</span>;
}

function subtotalesPorSeccion(filas: FilaHoja[], campo: "grupo" | "seccion") {
  const importes: Record<string, number> = { Ingresos: 0, Costos: 0, Gastos: 0 };
  const facturas = new Set<string>();
  let pendientes = 0;
  let pendientesImporte = 0;
  for (const fila of filas) {
    const seccion = String(fila[campo] || "");
    if (seccion === "Pendiente") {
      pendientes += 1;
      pendientesImporte += centavosDeImporte(fila.importe);
      continue;
    }
    if (seccion in importes) importes[seccion] += centavosDeImporte(fila.importe);
    if (fila.factura_uuid) facturas.add(String(fila.factura_uuid));
  }
  return {
    ingresos: importes.Ingresos,
    costos: importes.Costos,
    gastos: importes.Gastos,
    resultado: importes.Ingresos - importes.Costos - importes.Gastos,
    pendientes,
    pendientesImporte,
    facturasUnicas: facturas.size,
  };
}

function ResumenTotalesResultados({
  estado,
  subtotales,
  facturasUnicas,
  esParcial = false,
  renglones,
  manuales,
  reglas,
}: {
  estado: EstadoResultados;
  subtotales: ReturnType<typeof subtotalesPorSeccion>;
  facturasUnicas?: number | null;
  esParcial?: boolean;
  renglones?: number;
  manuales?: number;
  reglas?: number;
}) {
  const resultadoFiltrado = subtotales.resultado;
  const etiquetaResultado = esParcial
    ? "Resultado parcial de lo filtrado (ingresos − costos − gastos)"
    : "Resultado de lo filtrado (ingresos − costos − gastos)";
  const pendientesMes = `${estado.pendientes.importe} (${estado.pendientes.filas?.length ?? 0} renglón(es))`;
  const cuadreMes = estado.cuadre.cuadra
    ? "cuadra al centavo"
    : `no cuadra (diferencia ${estado.cuadre.diferencia_vs_facturas})`;
  return (
    <div className="resultados-totales">
      <div>
        <strong>Del mes completo (no cambia con filtros):</strong> Ingresos {estado.ingresos.total} · Costos {estado.costos.total} · Gastos{" "}
        {estado.gastos.total} · Utilidad bruta {estado.utilidad_bruta} · Resultado {estado.resultado} · Pendientes {pendientesMes} ·
        Cuadre: {cuadreMes}
      </div>
      <div>
        <strong>Subtotales de lo filtrado:</strong> Ingresos {textoImportePlano(subtotales.ingresos)} · Costos{" "}
        {textoImportePlano(subtotales.costos)} · Gastos {textoImportePlano(subtotales.gastos)} · {etiquetaResultado}:{" "}
        {textoImportePlano(resultadoFiltrado)}
        {!esParcial && resultadoFiltrado < 0 ? " (pérdida)" : ""}
        {esParcial ? " (parcial: el filtro oculta renglones; no es el resultado del mes)" : ""}
        {subtotales.pendientes > 0
          ? ` · Pendientes fuera de la suma: ${subtotales.pendientes} (${textoImportePlano(subtotales.pendientesImporte)})`
          : ""}
        {facturasUnicas !== null && facturasUnicas !== undefined
          ? ` · Facturas únicas visibles: ${facturasUnicas}`
          : ` · Facturas únicas del mes: ${estado.cuadre.facturas_incluidas}`}
      </div>
      {renglones !== undefined && (
        <div>
          <strong>Renglones clasificados visibles:</strong> {renglones} · Manual {manuales ?? 0} · Regla {reglas ?? 0}
        </div>
      )}
    </div>
  );
}

const ETIQUETAS_TIPO_ALERTA: Record<string, string> = {
  no_deducible_sin_justificar: "No deducible sin justificar",
  presupuesto_excedido: "Presupuesto excedido",
  fuera_de_horario: "Fuera de horario",
  consumo_atipico: "Consumo atípico",
  proveedor_en_vigilancia: "Proveedor en vigilancia",
  proveedor_rfc_generico: "Proveedor con RFC genérico",
  combustible_sin_contexto: "Combustible sin contexto",
  posible_duplicado: "Posible duplicado",
};

function etiquetaTipoAlerta(tipo: string): string {
  return ETIQUETAS_TIPO_ALERTA[tipo] || "Alerta fiscal";
}

export default function ContabilidadVista({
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
  const puedeExportar = ["administrador", "fiscalista", "auditor"].includes(rol);
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [estado, setEstado] = useState<EstadoResultados | null>(null);
  const [preguntas, setPreguntas] = useState<PreguntaContable[]>([]);
  const [alertas, setAlertas] = useState<RespuestaAlertas | null>(null);
  const [contextosFacturas, setContextosFacturas] = useState<FilaContextoFactura[]>([]);
  const [contextoFactura, setContextoFactura] = useState<Record<string, RespuestaContextoFactura>>({});
  const [guardandoContexto, setGuardandoContexto] = useState("");
  const [duplicadosResp, setDuplicadosResp] = useState<Record<string, RespuestaDuplicado>>({});
  const [cuentas, setCuentas] = useState<CuentaContable[]>([]);
  const [cargando, setCargando] = useState(false);
  const [preparando, setPreparando] = useState(false);
  const [cerrando, setCerrando] = useState(false);
  const [reabriendo, setReabriendo] = useState(false);
  const [confirmarSinIva, setConfirmarSinIva] = useState(false);
  const [puedeCerrarSinIva, setPuedeCerrarSinIva] = useState(false);
  const [motivoSinIva, setMotivoSinIva] = useState("");
  const [motivoReapertura, setMotivoReapertura] = useState("");
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [faltantesSegunda, setFaltantesSegunda] = useState<Array<{ uuid_cfdi: string; motivo: string }>>([]);
  const [version, setVersion] = useState(0);
  const preparandoRef = useRef(false);
  const cerrandoRef = useRef(false);
  const reabriendoRef = useRef(false);
  const periodoRef = useRef({ anio, mes });
  const [clasif, setClasif] = useState<Record<string, RespuestaClasif>>({});
  const [contexto, setContexto] = useState<Record<string, RespuestaContexto>>({});
  const [guardandoId, setGuardandoId] = useState("");
  const [pestana, setPestana] = useState<"resultados" | "polizas" | "configuracion">("resultados");
  const [exportando, setExportando] = useState("");
  const [polizas, setPolizas] = useState<PolizasRespuesta | null>(null);
  const [cargandoPolizas, setCargandoPolizas] = useState(false);
  const [filtroPoliza, setFiltroPoliza] = useState("");
  const [origenPoliza, setOrigenPoliza] = useState("todos");

  async function exportarCsv(tipo: "polizas" | "balanza") {
    if (!puedeExportar) {
      informar("Solo administrador, fiscalista o auditor pueden descargar exportaciones.", "error");
      return;
    }
    setExportando(tipo);
    setMensaje("");
    try {
      const datos = await descargarArchivo(
        servidor, token, `/api/v1/contabilidad/exportacion?anio=${anio}&mes=${mes}&tipo=${tipo}&formato=csv`,
      );
      informar(`Descarga lista: ${datos.nombre} (${datos.tamano} bytes).`);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setExportando("");
    }
  }

  async function exportarResultados(hoja: "cuentas" | "detalle", estadoHoja?: EstadoExportacionHoja) {
    if (!puedeExportar) {
      informar("Solo administrador, fiscalista o auditor pueden descargar exportaciones.", "error");
      return;
    }
    setExportando(hoja);
    setMensaje("");
    const params = new URLSearchParams({ anio: String(anio), mes: String(mes), hoja });
    if (estadoHoja?.busqueda.trim()) params.set("q", estadoHoja.busqueda.trim());
    if (estadoHoja?.orden) {
      params.set("orden_clave", estadoHoja.orden.clave);
      params.set("orden_direccion", estadoHoja.orden.direccion);
    }
    for (const [clave, valor] of Object.entries(estadoHoja?.filtros || {})) {
      if (valor.trim()) params.set(`col_${clave}`, valor.trim());
    }
    try {
      const datos = await descargarArchivo(
        servidor, token, `/api/v1/contabilidad/resultados/exportacion?${params.toString()}`,
      );
      informar(`Descarga lista: ${datos.nombre} (${datos.tamano} bytes).`);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setExportando("");
    }
  }

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  function coincidePeriodo(actual: EstadoResultados | null, ano: number, mesNumero: number): boolean {
    return !!actual && actual.periodo?.anio === ano && actual.periodo?.mes === mesNumero;
  }

  function cambiarPeriodo(nuevoAnio: number, nuevoMes: number) {
    if (!Number.isFinite(nuevoAnio) || !Number.isFinite(nuevoMes)) return;
    if (nuevoAnio === anio && nuevoMes === mes) return;
    periodoRef.current = { anio: nuevoAnio, mes: nuevoMes };
    setAnio(nuevoAnio);
    setMes(nuevoMes);
    // Limpia los datos y acciones del mes anterior de inmediato: nada de lo que
    // estaba visible puede accionarse contra el mes nuevo mientras carga.
    setEstado(null);
    setPolizas(null);
    setPreguntas([]);
    setAlertas(null);
    setContextosFacturas([]);
    setContextoFactura({});
    setDuplicadosResp({});
    setConfirmarSinIva(false);
    setPuedeCerrarSinIva(false);
    setMotivoSinIva("");
    setMotivoReapertura("");
    setFaltantesSegunda([]);
    setMensaje("");
    setMensajeTipo("info");
    setCargando(true);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    Promise.all([
      pedir<EstadoResultados>(servidor, token, `/api/v1/contabilidad/estado-resultados?anio=${anio}&mes=${mes}`),
      pedir<{ preguntas: PreguntaContable[] }>(servidor, token, `/api/v1/contabilidad/preguntas?estado=abierta&anio=${anio}&mes=${mes}`),
      pedir<RespuestaAlertas>(servidor, token, `/api/v1/contabilidad/alertas?anio=${anio}&mes=${mes}`),
      pedir<{ cuentas: CuentaContable[] }>(servidor, token, "/api/v1/contabilidad/cuentas"),
      pedir<RespuestaContextosFactura>(servidor, token, `/api/v1/contabilidad/contextos-gastos?anio=${anio}&mes=${mes}`),
    ])
      .then(([e, p, a, c, ctx]) => {
        if (!activo || !coincidePeriodo(e, anio, mes)) return;
        setEstado(e);
        setPreguntas(p.preguntas);
        setAlertas(a);
        setCuentas(c.cuentas);
        setContextosFacturas(ctx.contextos || []);
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
    // `pestana` refresca cuentas, preguntas y alertas al volver de la configuración
    // (por ejemplo, después de cargar el catálogo sugerido o editar reglas).
  }, [servidor, token, anio, mes, recarga, version, pestana]);

  useEffect(() => {
    if (pestana !== "polizas") return;
    let activo = true;
    setPolizas(null);
    setMensaje("");
    setMensajeTipo("info");
    setCargandoPolizas(true);
    pedir<PolizasRespuesta>(
      servidor, token, `/api/v1/contabilidad/exportacion?anio=${anio}&mes=${mes}&tipo=polizas&formato=json`,
    )
      .then((r) => {
        if (activo && r.periodo?.anio === anio && r.periodo?.mes === mes) setPolizas(r);
      })
      .catch((e) => {
        if (!activo) return;
        setPolizas(null);
        informar(mensajeDe(e), "error");
      })
      .finally(() => activo && setCargandoPolizas(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga, version, pestana]);

  async function prepararPeriodo() {
    if (preparandoRef.current || cargando || !coincidePeriodo(estado, anio, mes)) return;
    const anioPeticion = anio;
    const mesPeticion = mes;
    const periodoVigente = () => periodoRef.current.anio === anioPeticion && periodoRef.current.mes === mesPeticion;
    preparandoRef.current = true;
    setPreparando(true);
    setMensaje("");
    try {
      const datos = await pedir<{ resumen: { creadas: number; actualizadas: number; reabiertas: number; cerradas: number }; pendientes: number; cola_en_cero: boolean }>(
        servidor, token, `/api/v1/contabilidad/periodos/${anioPeticion}/${mesPeticion}/preparar`, { method: "POST" },
      );
      if (!periodoVigente()) return;
      informar(
        `Periodo preparado: ${datos.resumen.creadas} pregunta(s) nueva(s), ${datos.resumen.actualizadas} actualizada(s), ${datos.resumen.reabiertas} reabierta(s), ${datos.resumen.cerradas} cerrada(s). ${datos.pendientes} pendiente(s).`,
      );
      setVersion((v) => v + 1);
    } catch (e) {
      if (!periodoVigente()) return;
      informar(mensajeDe(e), "error");
    } finally {
      preparandoRef.current = false;
      setPreparando(false);
    }
  }

  async function cerrarMes() {
    if (cerrandoRef.current || cargando || !coincidePeriodo(estado, anio, mes)) return;
    const anioPeticion = anio;
    const mesPeticion = mes;
    const periodoVigente = () => periodoRef.current.anio === anioPeticion && periodoRef.current.mes === mesPeticion;
    cerrandoRef.current = true;
    setCerrando(true);
    setMensaje("");
    setPuedeCerrarSinIva(false);
    setFaltantesSegunda([]);
    const confirmaSinIva = confirmarSinIva;
    const motivo = motivoSinIva;
    try {
      const cuerpo = confirmaSinIva
        ? { sin_iva: true, motivo_sin_iva: motivo.trim() || "Cierre sin IVA confirmado desde la pantalla." }
        : {};
      const datos = await pedir<{ version: number }>(
        servidor, token, `/api/v1/contabilidad/periodos/${anioPeticion}/${mesPeticion}/cerrar`, {
          method: "POST",
          body: JSON.stringify(cuerpo),
        },
      );
      if (!periodoVigente()) return;
      informar(`Mes cerrado: versión ${datos.version} guardada con su foto inmutable.`);
      setEstado(null);
      setCargando(true);
      setVersion((v) => v + 1);
    } catch (e) {
      if (!periodoVigente()) return;
      if (
        e instanceof ErrorApi && e.status === 409
        && (e.codigo === "iva_no_disponible" || e.codigo === "iva_no_vigente"
          || (e.codigo === undefined && /Libro de IVA/i.test(e.message)))
      ) {
        setPuedeCerrarSinIva(true);
      }
      let faltantesDelCierre = 0;
      if (e instanceof ErrorApi && e.detalles && Array.isArray(e.detalles.faltantes)) {
        const faltantes = (e.detalles.faltantes as Array<{ uuid_cfdi?: unknown; motivo?: unknown }>).map((f) => ({
          uuid_cfdi: String(f.uuid_cfdi || ""),
          motivo: String(f.motivo || ""),
        }));
        faltantesDelCierre = faltantes.length;
        setFaltantesSegunda(faltantes);
      }
      informar(
        faltantesDelCierre > 0
          ? "No se puede cerrar el mes: faltan revisiones por completar. Revisa la lista de abajo."
          : mensajeDe(e),
        "error",
      );
    } finally {
      setConfirmarSinIva(false);
      setMotivoSinIva("");
      cerrandoRef.current = false;
      setCerrando(false);
    }
  }

  async function reabrirMes() {
    if (reabriendoRef.current || cargando || !coincidePeriodo(estado, anio, mes)) return;
    const motivo = motivoReapertura.trim();
    if (!motivo) {
      informar("Escribe el motivo de la reapertura.", "error");
      return;
    }
    const anioPeticion = anio;
    const mesPeticion = mes;
    const periodoVigente = () => periodoRef.current.anio === anioPeticion && periodoRef.current.mes === mesPeticion;
    reabriendoRef.current = true;
    setReabriendo(true);
    setMensaje("");
    try {
      const datos = await pedir<{ version_reabierta?: number }>(
        servidor, token, `/api/v1/contabilidad/periodos/${anioPeticion}/${mesPeticion}/reabrir`, {
          method: "POST",
          body: JSON.stringify({ motivo }),
        },
      );
      if (!periodoVigente()) return;
      const versionTexto = datos.version_reabierta ? ` la versión ${datos.version_reabierta} se conserva y` : "";
      informar(`Mes reabierto:${versionTexto} el periodo queda como borrador.`);
      setMotivoReapertura("");
      setEstado(null);
      setCargando(true);
      setVersion((v) => v + 1);
    } catch (e) {
      if (!periodoVigente()) return;
      informar(mensajeDe(e), "error");
    } finally {
      reabriendoRef.current = false;
      setReabriendo(false);
    }
  }

  function cuentasCompatibles(p: PreguntaContable): CuentaContable[] {
    const activas = cuentas.filter((c) => c.activa !== false);
    if (p.ambito === "emitida") return activas.filter((c) => c.tipo === "ingreso");
    return activas.filter((c) => c.tipo === "costo" || c.tipo === "gasto");
  }

  async function responder(evento: FormEvent, p: PreguntaContable) {
    evento.preventDefault();
    let cuerpo: Record<string, unknown>;
    if (p.tipo === "duplicado") {
      const r = duplicadosResp[p.id] || DUPLICADO_VACIO;
      if (!r.decision) {
        informar("Elige si es un gasto distinto o un duplicado.", "error");
        return;
      }
      if (r.decision === "gasto_distinto" && !r.motivo.trim()) {
        informar("Explica por qué es un gasto distinto.", "error");
        return;
      }
      cuerpo = { decision: r.decision, motivo: r.motivo.trim() };
    } else if (p.tipo === "contexto") {
      const r = contexto[p.id] || CONTEXTO_VACIO;
      if (!r.unidad.trim() || !r.placas.trim() || !r.uso.trim()) {
        informar("Completa unidad, placas y uso para responder el contexto del vehículo.", "error");
        return;
      }
      cuerpo = {
        unidad: r.unidad.trim(),
        placas: r.placas.trim(),
        uso: r.uso.trim(),
        responsable: r.responsable.trim(),
        nota: r.nota.trim(),
      };
    } else {
      const r = clasif[p.id] || CLASIF_VACIA;
      if (!r.cuentaId) {
        informar("Elige la cuenta contable para responder la pregunta.", "error");
        return;
      }
      cuerpo = {
        cuenta_id: r.cuentaId,
        justificacion: r.justificacion.trim(),
        recordar: r.recordar,
      };
    }
    setGuardandoId(p.id);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/preguntas/${p.id}/responder`, {
        method: "POST",
        body: JSON.stringify(cuerpo),
      });
      informar(
        p.tipo === "duplicado"
          ? "Respuesta de posible duplicado guardada."
          : "Pregunta respondida y clasificación guardada.",
      );
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoId("");
    }
  }

  async function guardarContextoFactura(evento: FormEvent, fila: FilaContextoFactura) {
    evento.preventDefault();
    if (!puedeEditar || estado?.cerrado) return;
    const r = contextoFactura[fila.factura_uuid] || contextoFacturaValor(fila);
    if (!r.unidad.trim() || !r.placas.trim() || !r.uso.trim()) {
      informar("Completa unidad, placas y uso para el contexto de la factura.", "error");
      return;
    }
    setGuardandoContexto(fila.factura_uuid);
    setMensaje("");
    try {
      const cuerpo: Record<string, unknown> = {
        unidad: r.unidad.trim(),
        placas: r.placas.trim().toUpperCase(),
        uso: r.uso.trim(),
        responsable: r.responsable.trim(),
        nota: r.nota.trim(),
      };
      if (r.kilometraje.trim()) cuerpo.kilometraje = r.kilometraje.trim();
      await pedir(servidor, token, `/api/v1/contabilidad/contextos-gastos/${fila.factura_uuid}`, {
        method: "PUT",
        body: JSON.stringify(cuerpo),
      });
      informar("Contexto por factura guardado.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoContexto("");
    }
  }

  function textoOpciones(opciones: OpcionPregunta[] | undefined): string {
    if (!opciones || opciones.length === 0) return "";
    return opciones
      .map((o) => o.cuenta_codigo ? `${o.cuenta_codigo} ${o.cuenta_nombre || ""}`.trim() : JSON.stringify(o))
      .join(" · ");
  }

  const filasPoliza = (polizas?.filas || []).filter((f) => {
    if (origenPoliza !== "todos" && f.origen_clasificacion !== origenPoliza) return false;
    const q = filtroPoliza.trim().toLowerCase();
    if (!q) return true;
    return [
      f.cuenta_codigo, f.cuenta_nombre, f.contraparte_nombre, f.contraparte_rfc,
      f.factura_uuid, f.descripcion, f.regla, f.justificacion,
    ].some((valor) => (valor || "").toLowerCase().includes(q));
  });

  const gruposEstado: Array<[string, BloqueEstado]> = estado
    ? [["Ingresos", estado.ingresos], ["Costos", estado.costos], ["Gastos", estado.gastos]]
    : [];
  const cuentasConMovimiento = estado
    ? estado.ingresos.cuentas.length + estado.costos.cuentas.length + estado.gastos.cuentas.length
    : 0;
  const filasEstadoCuentas: FilaCuentaHoja[] = [];
  const filasDetalleEstado: FilaHoja[] = [];
  if (estado) {
    for (const [grupo, bloque] of gruposEstado) {
      for (const c of bloque.cuentas) {
        filasEstadoCuentas.push({
          grupo,
          clave: `cuenta-${grupo}-${c.cuenta_id}`,
          codigo: c.codigo,
          nombre: c.nombre,
          importe: c.importe,
          conceptos: c.conceptos,
          facturas: c.facturas,
          atributos: [
            !c.deducible ? "no deducible" : "",
            c.contexto ? `contexto ${c.contexto}` : "",
            c.presupuesto_mensual ? `presupuesto ${c.presupuesto_mensual}` : "",
          ].filter(Boolean).join(" · "),
          resumen: false,
        });
        for (const f of c.filas || []) {
          filasDetalleEstado.push({
            seccion: grupo,
            cuenta_codigo: c.codigo,
            cuenta_nombre: c.nombre,
            fecha: f.fecha,
            tipo_cfdi: f.tipo_cfdi,
            ambito: f.ambito,
            factura_uuid: f.factura_uuid,
            nombre_contraparte: f.nombre_contraparte,
            rfc_contraparte: f.rfc_contraparte,
            descripcion: f.descripcion || "",
            clave_prod_serv: f.clave_prod_serv || "",
            item_clave: f.item_clave || "",
            importe: f.importe,
            origen: f.origen_clasificacion === "manual" ? "Manual" : "Regla",
            evidencia: f.regla
              ? `${f.regla.tipo || "regla"}:${f.regla.patron || ""} (prioridad ${f.regla.prioridad ?? "-"})`
              : "",
            justificacion: f.justificacion || "",
          });
        }
      }
      filasEstadoCuentas.push({
        grupo,
        clave: `total-${grupo}`,
        codigo: "",
        nombre: `Total ${grupo.toLowerCase()}`,
        importe: bloque.total,
        conceptos: bloque.cuentas.reduce((s, c) => s + c.conceptos, 0),
        facturas: bloque.cuentas.reduce((s, c) => s + c.facturas, 0),
        atributos: "",
        resumen: true,
      });
    }
    filasEstadoCuentas.push(
      {
        grupo: "Resultado",
        clave: "utilidad-bruta",
        codigo: "",
        nombre: "Utilidad bruta",
        importe: estado.utilidad_bruta,
        conceptos: "",
        facturas: "",
        atributos: "Ingresos − costos",
        resumen: true,
      },
      {
        grupo: "Resultado",
        clave: "utilidad-operativa",
        codigo: "",
        nombre: "Utilidad operativa (resultado)",
        importe: estado.resultado,
        conceptos: "",
        facturas: "",
        atributos: "Utilidad bruta − gastos",
        resumen: true,
      },
    );
    for (const f of estado.pendientes.filas || []) {
      filasDetalleEstado.push({
        seccion: "Pendiente",
        cuenta_codigo: "SIN-CLASIFICAR",
        cuenta_nombre: "Pendiente de clasificar",
        fecha: f.fecha,
        tipo_cfdi: f.tipo_cfdi,
        ambito: f.ambito,
        factura_uuid: f.factura_uuid,
        nombre_contraparte: f.nombre_contraparte,
        rfc_contraparte: f.rfc_contraparte,
        descripcion: f.descripcion || "",
        clave_prod_serv: f.clave_prod_serv || "",
        item_clave: f.item_clave || "",
        importe: f.importe,
        origen: "Pendiente",
        evidencia: "",
        justificacion: f.motivo === "regla_ambigua"
          ? "Regla ambigua: elige la cuenta en la cola de dudas."
          : "Sin regla que coincida: responde la duda o crea una regla.",
      });
    }
  }

  const columnasEstadoCuentas: ColumnaHoja[] = [
    { clave: "grupo", etiqueta: "Sección", ancho: 92 },
    { clave: "codigo", etiqueta: "Código", ancho: 88 },
    { clave: "nombre", etiqueta: "Cuenta o concepto", ancho: 260, envolver: true },
    { clave: "importe", etiqueta: "Importe", ancho: 126, alinear: "der", tipo: "numero", render: (f) => renderImporteResultado(f.importe, Boolean(f.resumen)) },
    { clave: "conceptos", etiqueta: "Conceptos", ancho: 86, alinear: "der", tipo: "numero" },
    { clave: "facturas", etiqueta: "Facturas", ancho: 80, alinear: "der", tipo: "numero" },
    { clave: "atributos", etiqueta: "Atributos", ancho: 190, envolver: true },
  ];

  const columnasDetalleEstado: ColumnaHoja[] = [
    { clave: "seccion", etiqueta: "Sección", ancho: 90 },
    {
      clave: "cuenta_codigo", etiqueta: "Cuenta", ancho: 220, envolver: true,
      valor: (f) => `${f.cuenta_codigo} ${f.cuenta_nombre}`,
      render: (f) => (<><strong className="mono">{f.cuenta_codigo}</strong><span className="subtexto">{f.cuenta_nombre}</span></>),
    },
    { clave: "fecha", etiqueta: "Fecha", ancho: 92, tipo: "fecha" },
    { clave: "tipo_cfdi", etiqueta: "Tipo", ancho: 52, alinear: "centro" },
    { clave: "ambito", etiqueta: "Ámbito", ancho: 80 },
    {
      clave: "factura_uuid", etiqueta: "Factura (UUID)", ancho: 265,
      render: (f) => <span className="mono" title={f.factura_uuid}>{f.factura_uuid || "-"}</span>,
    },
    {
      clave: "nombre_contraparte", etiqueta: "Contraparte", ancho: 215, envolver: true,
      valor: (f) => `${f.nombre_contraparte || ""} ${f.rfc_contraparte || ""}`.trim(),
      render: (f) => (<>{f.nombre_contraparte || "-"}<span className="subtexto mono">{f.rfc_contraparte || "-"}</span></>),
    },
    { clave: "descripcion", etiqueta: "Descripción", ancho: 280, envolver: true },
    { clave: "clave_prod_serv", etiqueta: "Clave SAT", ancho: 86 },
    { clave: "item_clave", etiqueta: "Renglón", ancho: 120, envolver: true },
    { clave: "importe", etiqueta: "Importe", ancho: 126, alinear: "der", tipo: "numero", render: (f) => renderImporteResultado(f.importe, false) },
    {
      clave: "origen", etiqueta: "Origen", ancho: 108,
      render: (f) => (
        <EtiquetaEstado
          valor={f.origen}
          tono={f.origen === "Manual" ? "info" : f.origen === "Regla" ? "neutro" : "alerta"}
          etiqueta={f.origen}
        />
      ),
    },
    {
      clave: "evidencia", etiqueta: "Regla o justificación", ancho: 300, envolver: true,
      valor: (f) => `${f.evidencia || ""} ${f.justificacion || ""}`.trim(),
      render: (f) => (<>{f.evidencia ? <span>{f.evidencia}</span> : null}{f.justificacion ? <span className="subtexto">{f.justificacion}</span> : null}{!f.evidencia && !f.justificacion ? "-" : null}</>),
    },
  ];

  const columnasPolizas: ColumnaHoja[] = [
    { clave: "fecha", etiqueta: "Fecha", ancho: 92 },
    {
      clave: "cuenta_codigo", etiqueta: "Cuenta", ancho: 220, envolver: true,
      valor: (f) => `${f.cuenta_codigo} ${f.cuenta_nombre}`,
      render: (f) => (<><strong className="mono">{f.cuenta_codigo}</strong><span className="subtexto">{f.cuenta_nombre}</span></>),
    },
    { clave: "tipo_cfdi", etiqueta: "Tipo", ancho: 54, alinear: "centro", valor: (f) => f.tipo_cfdi || "-", render: (f) => f.tipo_cfdi || "-" },
    { clave: "ambito", etiqueta: "Ámbito", ancho: 84 },
    {
      clave: "contraparte_nombre", etiqueta: "Contraparte", ancho: 210, envolver: true,
      valor: (f) => `${f.contraparte_nombre || ""} ${f.contraparte_rfc || ""}`.trim(),
      render: (f) => (<>{f.contraparte_nombre || "-"}<span className="subtexto mono">{f.contraparte_rfc || "-"}</span></>),
    },
    {
      clave: "factura_uuid", etiqueta: "Factura y concepto", ancho: 280, envolver: true,
      valor: (f) => `${f.factura_uuid} ${f.descripcion}`.trim(),
      render: (f) => (<><span className="mono" title={f.factura_uuid}>{f.factura_uuid ? `${f.factura_uuid.slice(0, 8)}.` : "-"}</span><span className="subtexto">{f.descripcion || "-"}</span></>),
    },
    { clave: "debe", etiqueta: "Debe", ancho: 104, alinear: "der", tipo: "numero" },
    { clave: "haber", etiqueta: "Haber", ancho: 104, alinear: "der", tipo: "numero" },
    {
      clave: "origen_clasificacion", etiqueta: "Origen", ancho: 104,
      valor: (f) => etiquetaOrigenPoliza(f.origen_clasificacion),
      render: (f) => <span className={claseOrigenPoliza(f.origen_clasificacion)}>{etiquetaOrigenPoliza(f.origen_clasificacion)}</span>,
    },
    {
      clave: "regla", etiqueta: "Regla o justificación", ancho: 300, envolver: true,
      valor: (f) => `${f.regla || ""} ${f.justificacion || ""}`.trim(),
      render: (f) => (<>{f.regla ? <span className="subtexto">{f.regla}</span> : null}{f.justificacion ? <span>{f.justificacion}</span> : null}{!f.regla && !f.justificacion ? <span className="subtexto">-</span> : null}</>),
    },
    {
      clave: "registrado_por", etiqueta: "Clasificó", ancho: 150, envolver: true,
      valor: (f) => f.registrado_por || "",
      render: (f) => f.registrado_por ? <span>{f.registrado_por}</span> : <span className="subtexto">-</span>,
    },
    {
      clave: "registrado_en", etiqueta: "Cuándo", ancho: 160, envolver: true,
      valor: (f) => f.registrado_en || "",
      render: (f) => f.registrado_en ? <span className="mono">{f.registrado_en}</span> : <span className="subtexto">-</span>,
    },
  ];

  const diferenciasCierre = estado?.diferencias || [];
  const diferenciasIva = estado?.diferencias_iva || [];
  const avisosIva = estado?.avisos_iva || [];
  const preguntasClasificacion = preguntas.filter((p) => p.tipo !== "duplicado");
  const preguntasDuplicado = preguntas.filter((p) => p.tipo === "duplicado");
  const contextosSinContexto = contextosFacturas.filter((f) => !f.completo).length;
  const contextosCompletos = contextosFacturas.length - contextosSinContexto;
  const resumenUnidades: Record<string, number> = {};
  for (const fila of contextosFacturas) {
    if (fila.contexto?.unidad) {
      const actual = resumenUnidades[fila.contexto.unidad] || 0;
      resumenUnidades[fila.contexto.unidad] = actual + Math.round(Number(fila.importe || 0) * 100);
    }
  }
  const resumenUnidadesTexto = Object.entries(resumenUnidades)
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([unidad, centavos]) => `${importeConMiles(centavos)} en ${unidad}`);

  return (
    <>
      <div className="grupo-chips espacio-abajo">
        <button className={pestana === "resultados" ? "chip-filtro activo" : "chip-filtro"} onClick={() => setPestana("resultados")}>
          Estado de resultados, cola y alertas
        </button>
        <button className={pestana === "polizas" ? "chip-filtro activo" : "chip-filtro"} onClick={() => setPestana("polizas")}>
          Pólizas del mes
        </button>
        <button className={pestana === "configuracion" ? "chip-filtro activo" : "chip-filtro"} onClick={() => setPestana("configuracion")}>
          Catálogo, reglas y parámetros
        </button>
      </div>
      {pestana === "configuracion" ? (
        <ContabilidadConfig servidor={servidor} token={token} rol={rol} recarga={recarga} />
      ) : pestana === "polizas" ? (
        <section className="panel">
          <div className="filtros">
            <div className="fila-tres filtro-periodo">
              <label>
                Mes
                <select value={mes} onChange={(e) => cambiarPeriodo(anio, Number(e.target.value))}>
                  {MESES.map((nombre, i) => (
                    <option key={nombre} value={i + 1}>{nombre}</option>
                  ))}
                </select>
              </label>
              <label>
                Año
                <input type="number" min={2000} max={2100} value={anio} onChange={(e) => cambiarPeriodo(Number(e.target.value), mes)} />
              </label>
              <label>
                Origen
                <select value={origenPoliza} onChange={(e) => setOrigenPoliza(e.target.value)}>
                  <option value="todos">Todos</option>
                  <option value="regla">Por regla</option>
                  <option value="manual">Manual</option>
                  <option value="sin_clasificar">Sin clasificar</option>
                </select>
              </label>
              <label>
                Buscar
                <input value={filtroPoliza} onChange={(e) => setFiltroPoliza(e.target.value)} placeholder="Cuenta, proveedor, UUID o concepto" />
              </label>
            </div>
            <div className="acciones-fila">
              {polizas && (
                <>
                  <span className="chip chip-muted">{polizas.totales.filas} renglón(es)</span>
                  <span className="chip chip-muted">Debe {polizas.totales.debe}</span>
                  <span className="chip chip-muted">Haber {polizas.totales.haber}</span>
                  <span className={polizas.pendientes.filas === 0 ? "chip chip-ok" : "chip chip-warn"}>
                    {polizas.pendientes.filas === 0 ? "Sin pendientes" : `Pendientes ${polizas.pendientes.importe} (${polizas.pendientes.filas})`}
                  </span>
                  {!polizas.completo && (
                    <span className="chip chip-bad">Incompleta, no contabilizar</span>
                  )}
                </>
              )}
              <button
                className="boton boton-secundario"
                onClick={() => void exportarCsv("polizas")}
                disabled={!puedeExportar || exportando !== "" || !polizas?.completo}
                title={
                  !puedeExportar
                    ? "Solo administrador, fiscalista o auditor pueden descargar exportaciones."
                    : polizas && !polizas.completo
                      ? "Pólizas incompletas, no contabilizar: responde las dudas pendientes."
                      : undefined
                }
              >
                {exportando === "polizas" ? "Descargando." : "Descargar pólizas CSV"}
              </button>
            </div>
          </div>
          {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
          <p className="nota">
            Póliza de resultados del mes: un renglón por cada concepto clasificado, con debe o haber según la naturaleza de la cuenta (gastos y costos al debe; ingresos al haber) y evidencia de la regla o de la respuesta manual. No es una póliza de doble entrada con cuentas de balance (bancos, clientes, proveedores o impuestos); el cruce bancario se consulta en la app Auditoría CFDI.
          </p>
          {cargandoPolizas && !polizas && <div className="vacio"><strong>Cargando pólizas del mes.</strong></div>}
          {polizas && (
            <>
              <div className="espacio-arriba">
                {filasPoliza.length > 0 && (
                  <HojaCalculo
                    className="tabla-polizas"
                    titulo="Póliza de resultados del mes"
                    descripcion="Hoja de cálculo: un renglón por concepto clasificado, con debe/haber, origen y evidencia. Selecciona una celda para ver su referencia o copia la hoja en TSV para Excel."
                    columnas={columnasPolizas}
                    filas={filasPoliza as unknown as FilaHoja[]}
                    filaClave={(f, i) => `${f.factura_uuid}-${f.item_clave}-${i}`}
                    pie={[
                      { contenido: <strong>Totales del periodo ({polizas.totales.filas} renglón(es))</strong>, colSpan: 6 },
                      { contenido: <strong>{polizas.totales.debe}</strong>, alinear: "der" },
                      { contenido: <strong>{polizas.totales.haber}</strong>, alinear: "der" },
                      { contenido: "", colSpan: 2 },
                    ]}
                    buscador={false}
                    alturaMaxima={520}
                    puedeCopiar={puedeExportar}
                    alCopiarHoja={async (filas, columnas) => {
                      await registrarCopiaHoja(servidor, token, {
                        hoja: "polizas",
                        periodo: `${anio}-${dosDigitos(mes)}`,
                        filas,
                        columnas,
                      });
                    }}
                  />
                )}
                {polizas.filas.length === 0 && (
                  <div className="vacio">
                    <strong>No hay pólizas en este periodo.</strong>
                    <span>Descarga o carga facturas del periodo, carga el catálogo de cuentas y prepara el periodo para clasificarlas.</span>
                  </div>
                )}
                {polizas.filas.length > 0 && filasPoliza.length === 0 && (
                  <div className="vacio">
                    <strong>Ningún renglón coincide con el filtro.</strong>
                    <span>Cambia el origen o limpia la búsqueda.</span>
                  </div>
                )}
              </div>
              <p className="nota espacio-arriba">
                Periodo {dosDigitos(polizas.periodo.mes)}/{polizas.periodo.anio} ({polizas.periodo.desde} a {polizas.periodo.hasta}) · {polizas.completo ? (polizas.polizas?.etiqueta || "clasificación completa (póliza de resultados, un solo lado)") : "incompleta, no contabilizar"} · {polizas.cuadre.cuadra ? "cuadre al centavo" : "cuadre con diferencia"}.
                {polizas.completo
                  ? " Es una póliza de resultados de una sola parte (sin cuentas de balance, IVA, retenciones ni proveedores); el cruce bancario se consulta en Auditoría CFDI."
                  : " Responde las dudas pendientes para completar la clasificación; mientras tanto no se exporta ni se contabiliza."}
              </p>
            </>
          )}
        </section>
      ) : (
        <>
      <section className="panel">
        <h3 className="subtitulo">Estado de resultados del mes</h3>
        <div className="filtros">
          <div className="fila-tres filtro-periodo">
            <label>
              Mes
              <select value={mes} onChange={(e) => cambiarPeriodo(anio, Number(e.target.value))}>
                {MESES.map((nombre, i) => (
                  <option key={nombre} value={i + 1}>{nombre}</option>
                ))}
              </select>
            </label>
            <label>
              Año
              <input type="number" min={2000} max={2100} value={anio} onChange={(e) => cambiarPeriodo(Number(e.target.value), mes)} />
            </label>
          </div>
          <div className="acciones-fila">
            {estado && (
              <>
                <span className={estado.completo ? "chip chip-ok" : "chip chip-warn"}>{estado.completo ? "Estado completo" : "Borrador con pendientes"}</span>
                {!estado.completo && <span className="chip chip-bad">Incompleta, no contabilizar</span>}
                {estado.cerrado ? (
                  <span className="chip chip-ok chip-cierre">Cerrado v{estado.version}{estado.usuario ? ` · ${estado.usuario}` : ""}{estado.fecha ? ` · ${estado.fecha}` : ""}</span>
                ) : (
                  <span className="chip chip-warn">Borrador</span>
                )}
                {estado.cerrado && estado.iva_incluido === false && (
                  <span className="chip chip-warn">IVA no incluido</span>
                )}
                {!!estado.numero_diferencias && (
                  <span className="chip chip-warn">{estado.numero_diferencias} diferencia(s) contra la foto</span>
                )}
                <span className={estado.cuadre.cuadra ? "chip chip-ok" : "chip chip-bad"}>{estado.cuadre.cuadra ? "Cuadre al centavo" : "No cuadra"}</span>
              </>
            )}
            <button
              className="boton boton-secundario"
              onClick={() => void exportarCsv("polizas")}
              disabled={!puedeExportar || exportando !== "" || !estado?.completo}
              title={
                !puedeExportar
                  ? "Solo administrador, fiscalista o auditor pueden descargar exportaciones."
                  : estado && !estado.completo
                    ? "Pólizas incompletas, no contabilizar: responde las dudas pendientes."
                    : undefined
              }
            >
              {exportando === "polizas" ? "Descargando." : "Pólizas CSV"}
            </button>
            <button
              className="boton boton-secundario"
              onClick={() => void exportarCsv("balanza")}
              disabled={!puedeExportar || exportando !== "" || !estado?.completo}
              title={
                !puedeExportar
                  ? "Solo administrador, fiscalista o auditor pueden descargar exportaciones."
                  : estado && !estado.completo
                    ? "Pólizas incompletas, no contabilizar: responde las dudas pendientes."
                    : undefined
              }
            >
              {exportando === "balanza" ? "Descargando." : "Balanza CSV"}
            </button>
            {estado && puedeEditar && !estado.cerrado && (
              <>
                {puedeCerrarSinIva && (
                  <>
                    <label className="campo-check">
                      <input
                        type="checkbox"
                        checked={confirmarSinIva}
                        onChange={(e) => setConfirmarSinIva(e.target.checked)}
                        disabled={cerrando || cargando}
                      />
                      Confirmar cierre sin IVA si falta el Libro
                    </label>
                    {confirmarSinIva && (
                      <label>
                        Motivo sin IVA
                        <input
                          value={motivoSinIva}
                          onChange={(e) => setMotivoSinIva(e.target.value)}
                          placeholder="Ej. Libro de IVA no disponible"
                          disabled={cerrando || cargando}
                        />
                      </label>
                    )}
                  </>
                )}
                <button className="boton boton-primario" onClick={() => void cerrarMes()} disabled={cerrando || cargando}>
                  {cerrando ? "Cerrando." : "Cerrar mes"}
                </button>
              </>
            )}
            {estado && puedeEditar && estado.cerrado && (
              <>
                <label>
                  Motivo de reapertura
                  <input
                    value={motivoReapertura}
                    onChange={(e) => setMotivoReapertura(e.target.value)}
                    placeholder="Ej. Reclasificar un gasto"
                    disabled={reabriendo || cargando}
                  />
                </label>
                <button className="boton boton-secundario" onClick={() => void reabrirMes()} disabled={reabriendo || cargando}>
                  {reabriendo ? "Reabriendo." : "Reabrir mes"}
                </button>
              </>
            )}
            {estado && puedeEditar && !estado.cerrado && (
              <button className="boton boton-primario" onClick={() => void prepararPeriodo()} disabled={preparando || cargando}>
                {preparando ? "Preparando." : "Preparar periodo"}
              </button>
            )}
          </div>
        </div>
        {estado?.cerrado && (
          <p className="nota">
            Mes cerrado en la versión {estado.version}{estado.fecha ? ` (${estado.fecha})` : ""}. Las cifras, pólizas, exportaciones, Libro de IVA, alertas y paquete del puente salen de la foto; para clasificar o preparar de nuevo hay que reabrirlo con motivo.
          </p>
        )}
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {faltantesSegunda.length > 0 && (
          <div className="aviso aviso-error" role="alert">
            <strong>Estas facturas impiden cerrar el mes por su segunda revisión:</strong>
            <ul>
              {faltantesSegunda.map((f) => (
                <li key={f.uuid_cfdi}><span className="mono">{f.uuid_cfdi}</span> · {f.motivo === "sin_segunda_revision" ? "falta su segunda revisión completa" : f.motivo === "sin_auditoria_sistema" ? "falta la nueva auditoría del sistema" : f.motivo === "sin_confirmacion" ? "falta la confirmación de otra persona" : f.motivo === "excepcion" ? "está en excepción" : f.motivo === "en_revision" ? "está en revisión por un bloqueo posterior" : f.motivo === "sin_auditoria" ? "sin auditoría o sin terminar" : "requiere revisión"}</li>
              ))}
            </ul>
          </div>
        )}
        {cargando && !estado && <div className="vacio"><strong>Cargando estado de resultados.</strong></div>}
        {estado && (
          <>
            <div className="resumen-factura">
              <div><span>Ingresos</span><strong>{estado.ingresos.total}</strong></div>
              <div><span>Costos</span><strong>{estado.costos.total}</strong></div>
              <div><span>Gastos</span><strong>{estado.gastos.total}</strong></div>
              <div><span>Utilidad bruta</span><strong>{estado.utilidad_bruta}</strong></div>
              <div><span>Utilidad operativa</span><strong>{estado.utilidad_operativa}</strong></div>
              <div><span>Resultado</span><strong>{estado.resultado}</strong></div>
              <div><span>Pendiente de clasificar</span><strong>{estado.pendientes.importe}</strong></div>
              <div><span>Base clasificada</span><strong>{estado.cuadre.base_clasificada}</strong></div>
              <div><span>Cola de dudas</span><strong>{estado.estado_clasificacion.pendientes} pendiente(s)</strong></div>
            </div>
            <p className="nota espacio-arriba">
              {estado.periodo.empresa_nombre} ({estado.periodo.empresa_rfc}) · {dosDigitos(estado.periodo.mes)}/{estado.periodo.anio} ({estado.periodo.desde} a {estado.periodo.hasta}).
              Base total {estado.cuadre.base_total}, base facturas {estado.cuadre.base_facturas}, diferencia {estado.cuadre.diferencia_vs_facturas}.
              Facturas incluidas {estado.cuadre.facturas_incluidas}, excluidas {estado.cuadre.facturas_excluidas}; pendientes emitidas {estado.pendientes.emitidas_importe} y recibidas {estado.pendientes.recibidas_importe}.
              {estado.excluidas.length > 0 ? ` Excluidas: ${estado.excluidas.slice(0, 3).map((x) => x.motivo || x.factura_uuid || "sin motivo").join("; ")}.` : ""}
            </p>
          </>
        )}
      </section>

      {estado?.cerrado && ((estado.numero_diferencias || 0) > 0 || avisosIva.length > 0) && (
        <section className="panel separado">
          <div className="filtros">
            <h3 className="subtitulo">Diferencias y avisos del cierre</h3>
            <span className={(estado.numero_diferencias || 0) > 0 ? "chip chip-warn" : "chip chip-muted"}>
              {estado.numero_diferencias || 0} diferencia(s) contra la foto
            </span>
          </div>
          {avisosIva.map((aviso, i) => (
            <div key={`aviso-iva-${i}`} className="aviso aviso-info">{aviso}</div>
          ))}
          {diferenciasCierre.length > 0 && (
            <div className="tabla-envoltura">
              <table className="tabla tabla-compacta">
                <thead>
                  <tr>
                    <th>Tipo</th><th>Factura</th><th>Renglón</th><th>Descripción</th>
                    <th>Antes</th><th>Ahora</th><th className="der">Importe</th>
                  </tr>
                </thead>
                <tbody>
                  {diferenciasCierre.map((d, i) => (
                    <tr key={`dif-${i}`}>
                      <td>{d.tipo || "-"}</td>
                      <td className="mono" title={d.factura_uuid || ""}>{d.factura_uuid || "-"}</td>
                      <td>{d.item_clave || "-"}</td>
                      <td>{d.descripcion || "-"}</td>
                      <td>{d.antes || d.cuenta_antes || "-"}{d.importe_antes ? ` · ${d.importe_antes}` : ""}</td>
                      <td>{d.ahora || d.cuenta_ahora || "-"}{d.importe_ahora ? ` · ${d.importe_ahora}` : ""}</td>
                      <td className="der">{d.importe || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {diferenciasIva.length > 0 && (
            <ul>
              {diferenciasIva.map((d, i) => (
                <li key={`dif-iva-${i}`}>
                  IVA {d.bloque || ""}{d.grupo ? ` tasa ${d.grupo}` : ""} · {d.campo || "cambio"}: {d.antes ?? "-"} → {d.ahora ?? "-"}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {estado && (
        <section className="panel separado">
          <div className="filtros">
            <h3 className="subtitulo">Cuentas con movimiento</h3>
            <span className="chip chip-muted">{cuentasConMovimiento} renglón(es)</span>
          </div>
          {cuentasConMovimiento === 0 ? (
            <div className="vacio">
              <strong>Sin cuentas con movimiento en el mes.</strong>
              <span>Descarga o carga facturas del periodo y prepara el periodo.</span>
            </div>
          ) : (
            <>
              <p className="nota">
                Estado de resultados en hoja de cálculo: cuentas con movimiento por sección, totales y resultado. Cada importe es base contable sin IVA.
              </p>
              <HojaCalculo
                titulo="Estado de resultados por cuenta"
                descripcion="Haz clic en una celda para ver su referencia; flechas para moverte y Ctrl+C para copiar. «Copiar hoja» lleva las celdas visibles a Excel o Google Sheets."
                columnas={columnasEstadoCuentas}
                filas={filasEstadoCuentas as unknown as FilaHoja[]}
                filaClave={(f) => f.clave}
                claseFila={(f) => (f.resumen ? "hoja-fila-total" : "")}
                congelarPrimeraColumna
                clavesMovil={["grupo", "nombre", "importe"]}
                pie={(visibles) => {
                  const cuentas = visibles.filter((fila) => !fila.resumen);
                  const subtotales = subtotalesPorSeccion(cuentas, "grupo");
                  return [
                    {
                      contenido: (
                        <ResumenTotalesResultados
                          estado={estado}
                          subtotales={subtotales}
                          facturasUnicas={null}
                          esParcial={visibles.length !== filasEstadoCuentas.length}
                        />
                      ),
                      colSpan: columnasEstadoCuentas.length,
                    },
                  ];
                }}
                alturaMaxima={380}
                puedeCopiar={puedeExportar}
                alCopiarHoja={async (filas, columnas) => {
                  await registrarCopiaHoja(servidor, token, {
                    hoja: "resultados_cuentas",
                    periodo: `${anio}-${dosDigitos(mes)}`,
                    filas,
                    columnas,
                  });
                }}
                puedeExportar={puedeExportar}
                exportando={exportando === "cuentas"}
                alExportar={(estadoHoja) => void exportarResultados("cuentas", estadoHoja)}
                textoVacio="Sin cuentas con movimiento en el mes."
              />
            </>
          )}
        </section>
      )}

      {estado && cuentasConMovimiento > 0 && (
        <section className="panel separado">
          <div className="filtros">
            <h3 className="subtitulo">Detalle por factura y concepto</h3>
            <span className="chip chip-muted">{filasDetalleEstado.length} renglón(es)</span>
            {estado.pendientes.filas.length > 0 && (
              <span className="chip chip-warn">
                {estado.pendientes.filas.length} pendiente(s) · {estado.pendientes.importe}
              </span>
            )}
          </div>
          <p className="nota">
            Un renglón por cada concepto clasificado del periodo, con cuenta, factura, contraparte, importe, regla o justificación; los renglones pendientes de clasificar aparecen al final para ver qué falta.
          </p>
          <HojaCalculo
            titulo="Detalle del estado de resultados"
            descripcion="Escribe en Buscar o usa la fila de filtros para acotar por cuenta, contraparte, UUID, concepto o regla; haz clic en un encabezado para ordenar. Copia la hoja en TSV para pegarla en Excel."
            columnas={columnasDetalleEstado}
            filas={filasDetalleEstado}
            filaClave={(_f, i) => `detalle-${i}`}
            congelarPrimeraColumna
            clavesMovil={["seccion", "cuenta_codigo", "importe", "origen"]}
            pie={(visibles) => {
              const subtotales = subtotalesPorSeccion(visibles, "seccion");
              const clasificados = visibles.filter((fila) => fila.seccion !== "Pendiente");
              const manuales = clasificados.filter((fila) => fila.origen === "Manual").length;
              const reglas = clasificados.filter((fila) => fila.origen === "Regla").length;
              return [
                {
                  contenido: (
                    <ResumenTotalesResultados
                      estado={estado}
                      subtotales={subtotales}
                      facturasUnicas={subtotales.facturasUnicas}
                      esParcial={visibles.length !== filasDetalleEstado.length}
                      renglones={clasificados.length}
                      manuales={manuales}
                      reglas={reglas}
                    />
                  ),
                  colSpan: columnasDetalleEstado.length,
                },
              ];
            }}
            alturaMaxima={480}
            puedeCopiar={puedeExportar}
            alCopiarHoja={async (filas, columnas) => {
              await registrarCopiaHoja(servidor, token, {
                hoja: "resultados_detalle",
                periodo: `${anio}-${dosDigitos(mes)}`,
                filas,
                columnas,
              });
            }}
            puedeExportar={puedeExportar}
            exportando={exportando === "detalle"}
            alExportar={(estadoHoja) => void exportarResultados("detalle", estadoHoja)}
            textoVacio="Sin renglones clasificados en el periodo."
          />
        </section>
      )}

      {contextosFacturas.length > 0 && (
        <section className="panel separado">
          <div className="filtros">
            <h3 className="subtitulo">Contexto de vehículo por factura ({contextosFacturas.length})</h3>
            {contextosSinContexto > 0 ? (
              <span className="chip chip-warn">{contextosSinContexto} sin contexto</span>
            ) : (
              <span className="chip chip-ok">{contextosCompletos} de {contextosFacturas.length} con contexto</span>
            )}
            {contextosSinContexto > 0 && contextosCompletos > 0 && (
              <span className="chip chip-muted">{contextosCompletos} de {contextosFacturas.length} con contexto</span>
            )}
          </div>
          <p className="nota">
            Unidad, placas y uso por factura de combustible o vehículo. La pregunta mensual de contexto queda como resumen;
            la alerta se apaga cuando todas las facturas tienen su contexto completo.
          </p>
          {resumenUnidadesTexto.length > 0 && (
            <p className="nota"><strong>Por unidad:</strong> {resumenUnidadesTexto.join(" · ")}</p>
          )}
          <div className="lista-tarjetas">
            {contextosFacturas.map((fila) => {
              const rt = contextoFactura[fila.factura_uuid] || contextoFacturaValor(fila);
              const bloqueado = !puedeEditar || !!estado?.cerrado || guardandoContexto === fila.factura_uuid;
              const actualizar = (campo: keyof RespuestaContextoFactura, valor: string) => {
                setContextoFactura((prev) => ({
                  ...prev,
                  [fila.factura_uuid]: {
                    ...(prev[fila.factura_uuid] || contextoFacturaValor(fila)),
                    [campo]: campo === "placas" ? valor.toUpperCase() : valor,
                  },
                }));
              };
              return (
                <form
                  key={fila.factura_uuid}
                  className="trabajo-card contexto-factura"
                  data-factura-uuid={fila.factura_uuid}
                  onSubmit={(e) => void guardarContextoFactura(e, fila)}
                >
                  <div className="trabajo-fila">
                    <div>
                      <span className={fila.completo ? "chip chip-ok" : "chip chip-warn"}>
                        {fila.completo ? "contexto completo" : "sin contexto"}
                      </span>{" "}
                      <strong>{fila.descripcion || "Gasto de vehículo"}</strong>
                      <div className="subtexto">
                        {fila.fecha} · {fila.nombre_contraparte || fila.rfc_contraparte || "sin contraparte"} · {fila.factura_uuid}
                      </div>
                      {fila.contexto && (
                        <div className="subtexto">
                          {fila.contexto.unidad} · {fila.contexto.placas} · {fila.contexto.uso}
                          {fila.contexto.responsable ? ` · ${fila.contexto.responsable}` : ""}
                        </div>
                      )}
                    </div>
                    <strong className="importe">{fila.importe}</strong>
                  </div>
                  <div className="fila-tres">
                    <label>Unidad<input value={rt.unidad} onChange={(e) => actualizar("unidad", e.target.value)} disabled={bloqueado} /></label>
                    <label>Placas<input value={rt.placas} onChange={(e) => actualizar("placas", e.target.value)} disabled={bloqueado} /></label>
                    <label>Uso<input value={rt.uso} onChange={(e) => actualizar("uso", e.target.value)} disabled={bloqueado} /></label>
                    <label>Kilometraje (opcional)<input type="number" min="0" step="0.1" value={rt.kilometraje} onChange={(e) => actualizar("kilometraje", e.target.value)} disabled={bloqueado} /></label>
                    <label>Responsable<input value={rt.responsable} onChange={(e) => actualizar("responsable", e.target.value)} disabled={bloqueado} /></label>
                  </div>
                  {puedeEditar && !estado?.cerrado ? (
                    <div className="acciones-fila">
                      <button className="boton boton-primario" type="submit" disabled={guardandoContexto === fila.factura_uuid}>
                        {guardandoContexto === fila.factura_uuid ? "Guardando." : "Guardar contexto"}
                      </button>
                    </div>
                  ) : (
                    <p className="nota">
                      {estado?.cerrado
                        ? "Mes cerrado: el contexto por factura es de solo lectura."
                        : "Tu rol es de solo lectura: no puedes registrar contexto."}
                    </p>
                  )}
                </form>
              );
            })}
          </div>
        </section>
      )}

      {preguntasDuplicado.length > 0 && (
        <section className="panel separado">
          <div className="filtros">
            <h3 className="subtitulo">Posible duplicado de facturas ({preguntasDuplicado.length})</h3>
            <span className="chip chip-warn">alerta no bloqueante</span>
          </div>
          <p className="nota">
            Facturas del mismo RFC, fecha, moneda, total e IVA con UUID distinto. Responde si es un gasto distinto
            (con motivo) o un duplicado; el sistema no excluye ninguna factura automáticamente.
          </p>
          <div className="lista-tarjetas">
            {preguntasDuplicado.map((p) => {
              const rd = duplicadosResp[p.id] || DUPLICADO_VACIO;
              const bloqueado = !puedeEditar || !!estado?.cerrado || guardandoId === p.id;
              return (
                <form key={p.id} className="trabajo-card pregunta-duplicado" onSubmit={(e) => void responder(e, p)}>
                  <div className="trabajo-fila">
                    <div>
                      <span className="chip chip-warn">duplicado</span>{" "}
                      <strong>{p.descripcion || p.clave}</strong>
                      <div className="subtexto">
                        {p.rfc_contraparte || "sin RFC"}
                        {p.factura_uuid ? ` · ${p.factura_uuid.slice(0, 8)}.` : ""}
                      </div>
                    </div>
                    {p.importe && <strong className="importe">{p.importe}</strong>}
                  </div>
                  <p className="nota">{p.pregunta}</p>
                  <div className="fila-tres">
                    <label>
                      Decisión
                      <select
                        value={rd.decision}
                        onChange={(e) => setDuplicadosResp((prev) => ({
                          ...prev,
                          [p.id]: { ...(prev[p.id] || DUPLICADO_VACIO), decision: e.target.value as RespuestaDuplicado["decision"] },
                        }))}
                        disabled={bloqueado}
                      >
                        <option value="">Elige una opción</option>
                        <option value="gasto_distinto">Es un gasto distinto</option>
                        <option value="duplicado">Es duplicado, excluir (revisión manual)</option>
                      </select>
                    </label>
                    <label>
                      Motivo
                      <input
                        value={rd.motivo}
                        onChange={(e) => setDuplicadosResp((prev) => ({
                          ...prev,
                          [p.id]: { ...(prev[p.id] || DUPLICADO_VACIO), motivo: e.target.value },
                        }))}
                        placeholder={rd.decision === "gasto_distinto" ? "Explica por qué es un gasto distinto" : "Documenta la revisión"}
                        disabled={bloqueado}
                      />
                    </label>
                  </div>
                  <p className="nota">
                    La respuesta queda como evidencia; si indicas que es un gasto distinto con motivo, la alerta se apaga.
                    Si confirmas duplicado, la alerta sigue visible y ninguna factura se elimina sola.
                  </p>
                  {puedeEditar && !estado?.cerrado ? (
                    <div className="acciones-fila">
                      <button className="boton boton-primario" type="submit" disabled={guardandoId === p.id}>
                        {guardandoId === p.id ? "Respondiendo." : "Responder"}
                      </button>
                    </div>
                  ) : (
                    <p className="nota">
                      {estado?.cerrado
                        ? "Mes cerrado: la revisión de posibles duplicados es de solo lectura."
                        : "Tu rol es de solo lectura: no puedes responder preguntas."}
                    </p>
                  )}
                </form>
              );
            })}
          </div>
        </section>
      )}

      <section className="panel separado">
        <div className="filtros">
          <h3 className="subtitulo">Cola de dudas para el fiscalista ({preguntasClasificacion.length})</h3>
          {estado && (
            <span className={estado.estado_clasificacion.cola_en_cero ? "chip chip-ok" : "chip chip-warn"}>
              {estado.estado_clasificacion.cola_en_cero ? "cola en cero" : `${estado.estado_clasificacion.preguntas_abiertas} pregunta(s) abierta(s)`}
            </span>
          )}
        </div>
        {preguntasClasificacion.length === 0 && (
          <div className="vacio">
            <strong>No hay preguntas abiertas en este periodo.</strong>
            <span>Si hay facturas nuevas o reglas borradas, usa «Preparar periodo» para sincronizar la cola.</span>
          </div>
        )}
        <div className="lista-tarjetas">
          {preguntasClasificacion.map((p) => {
            const rc = clasif[p.id] || CLASIF_VACIA;
            const rt = contexto[p.id] || CONTEXTO_VACIO;
            const opciones = textoOpciones(p.opciones);
            return (
              <form key={p.id} className="trabajo-card" onSubmit={(e) => void responder(e, p)}>
                <div className="trabajo-fila">
                  <div>
                    <span className={p.tipo === "contexto" ? "chip chip-warn" : "chip chip-muted"}>{p.tipo}</span>{" "}
                    <strong>{p.descripcion || p.clave}</strong>
                    <div className="subtexto">
                      {p.ambito ? `${p.ambito} · ` : ""}{p.nombre_contraparte || p.rfc_contraparte || "sin contraparte"}
                      {p.factura_uuid ? ` · ${p.factura_uuid.slice(0, 8)}.` : ""}
                      {p.item_clave ? ` · renglón ${p.item_clave}` : ""}
                    </div>
                  </div>
                  {p.importe && <strong className="importe">{p.importe}</strong>}
                </div>
                <p className="nota">{p.pregunta}</p>
                {opciones && <p className="nota">Opciones: {opciones}</p>}
                {p.tipo === "contexto" ? (
                  <>
                    <div className="fila-tres">
                      <label>Unidad<input value={rt.unidad} onChange={(e) => setContexto((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CONTEXTO_VACIO), unidad: e.target.value } }))} disabled={!puedeEditar || guardandoId === p.id} /></label>
                      <label>Placas<input value={rt.placas} onChange={(e) => setContexto((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CONTEXTO_VACIO), placas: e.target.value.toUpperCase() } }))} disabled={!puedeEditar || guardandoId === p.id} /></label>
                      <label>Uso<input value={rt.uso} onChange={(e) => setContexto((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CONTEXTO_VACIO), uso: e.target.value } }))} disabled={!puedeEditar || guardandoId === p.id} /></label>
                      <label>Responsable<input value={rt.responsable} onChange={(e) => setContexto((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CONTEXTO_VACIO), responsable: e.target.value } }))} disabled={!puedeEditar || guardandoId === p.id} /></label>
                      <label>Nota<input value={rt.nota} onChange={(e) => setContexto((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CONTEXTO_VACIO), nota: e.target.value } }))} disabled={!puedeEditar || guardandoId === p.id} /></label>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="fila-tres">
                      <label>
                        Cuenta contable
                        <select
                          value={rc.cuentaId}
                          onChange={(e) => setClasif((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CLASIF_VACIA), cuentaId: e.target.value } }))}
                          disabled={!puedeEditar || guardandoId === p.id}
                        >
                          <option value="">Elige una cuenta</option>
                          {cuentasCompatibles(p).map((c) => (
                            <option key={c.id} value={c.id}>{c.codigo} · {c.nombre}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Justificación
                        <input
                          value={rc.justificacion}
                          onChange={(e) => setClasif((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CLASIF_VACIA), justificacion: e.target.value } }))}
                          placeholder="Explica por qué corresponde a esa cuenta"
                          disabled={!puedeEditar || guardandoId === p.id}
                        />
                      </label>
                      <label className="campo-check">
                        <input
                          type="checkbox"
                          checked={rc.recordar}
                          onChange={(e) => setClasif((prev) => ({ ...prev, [p.id]: { ...(prev[p.id] || CLASIF_VACIA), recordar: e.target.checked } }))}
                          disabled={!puedeEditar || guardandoId === p.id}
                        />
                        Recordar regla
                      </label>
                    </div>
                  </>
                )}
                {puedeEditar ? (
                  <div className="acciones-fila">
                    <button className="boton boton-primario" type="submit" disabled={guardandoId === p.id}>
                      {guardandoId === p.id ? "Respondiendo." : "Responder"}
                    </button>
                  </div>
                ) : (
                  <p className="nota">Tu rol es de solo lectura: no puedes responder preguntas.</p>
                )}
              </form>
            );
          })}
        </div>
      </section>

      <section className="panel separado">
        <div className="filtros">
          <h3 className="subtitulo">Alertas fiscales del mes</h3>
          {alertas?.resumen && <span className="chip chip-muted">{alertas.resumen.total ?? alertas.alertas.length} alerta(s)</span>}
        </div>
        <p className="nota">{alertas?.nota || "Las alertas son señales para revisar con evidencia; no sustituyen el juicio del fiscalista."}</p>
        {alertas && alertas.alertas.length === 0 && (
          <div className="vacio">
            <strong>Sin alertas en este periodo.</strong>
            <span>No hay señales fiscales con la configuración actual.</span>
          </div>
        )}
        <div className="lista-tarjetas">
          {(alertas?.alertas || []).map((a) => (
            <article key={a.id} className="trabajo-card">
              <div className="trabajo-fila">
                <div className="acciones-fila">
                  <span className={claseEstado(a.gravedad)}>{a.gravedad}</span>
                  <strong>{a.titulo || etiquetaTipoAlerta(a.tipo)}</strong>
                  <span className="chip chip-muted">{etiquetaTipoAlerta(a.tipo)}</span>
                </div>
                {a.importe && <strong className="importe">{a.importe}</strong>}
              </div>
              <p className="nota">{a.mensaje}</p>
              {a.sugerencia && <div className="subtexto">Sugerencia: {a.sugerencia}</div>}
              {a.factura_uuid && <div className="subtexto mono">Factura {a.factura_uuid}</div>}
              {a.evidencia != null && (
                <details>
                  <summary className="subtexto">Ver evidencia</summary>
                  <pre className="evidencia-json">{JSON.stringify(a.evidencia, null, 2)}</pre>
                </details>
              )}
            </article>
          ))}
        </div>
      </section>
        </>
      )}
    </>
  );
}
