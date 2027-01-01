import { CSSProperties, FocusEvent, Fragment, KeyboardEvent, ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import "./hoja.css";

export type FilaHoja = Record<string, any>;

export type ColumnaHoja = {
  clave: string;
  etiqueta: string;
  alinear?: "izq" | "der" | "centro";
  ancho?: number;
  envolver?: boolean;
  render?: (fila: FilaHoja, indice: number) => ReactNode;
  valor?: (fila: FilaHoja, indice: number) => string;
  /** Tipo de dato para ordenar; por omisión texto. */
  tipo?: "texto" | "numero" | "fecha" | "booleano";
  /** Valor numérico, fecha ISO o texto que se usa al ordenar. */
  ordenarValor?: (fila: FilaHoja, indice: number) => string | number | null | undefined;
  /** Texto sobre el que actúa el filtro de la columna. */
  filtrarValor?: (fila: FilaHoja, indice: number) => string;
  /** Opciones del filtro de la columna; si se omiten se usa texto libre. */
  opcionesFiltro?: Array<string | { valor: string; etiqueta: string }>;
  ordenable?: boolean;
  filtrable?: boolean;
};

export type CeldaPie = {
  contenido: ReactNode;
  colSpan?: number;
  alinear?: "izq" | "der" | "centro";
} | null;

export type PieHoja = CeldaPie[] | ((filasVisibles: FilaHoja[]) => CeldaPie[]);

export type OrdenHoja = { clave: string; direccion: "asc" | "desc" };

const INICIO_FORMULA = /^(?:\s*[=+\-@]|[\t\r\n])/;
const NUMERO_SIMPLE = /^-?\d+(?:\.\d+)?$/;

function neutralizarFormula(texto: string): string {
  return INICIO_FORMULA.test(texto) ? `'${texto}` : texto;
}

function neutralizarCelda(columna: ColumnaHoja, texto: string): string {
  const cadena = String(texto ?? "");
  if (columna.tipo === "numero" && NUMERO_SIMPLE.test(cadena.trim())) return cadena;
  return neutralizarFormula(cadena);
}

function celdaTsv(columna: ColumnaHoja, texto: string): string {
  return neutralizarCelda(columna, String(texto ?? "")).replace(/[\t\r\n]+/g, " ");
}

function neutralizarTextoSeleccion(texto: string): string {
  return texto
    .split("\n")
    .map((linea) =>
      linea
        .split("\t")
        .map((celda) => {
          const sinRetorno = celda.replace(/\r$/, "");
          if (NUMERO_SIMPLE.test(sinRetorno.trim())) return sinRetorno;
          return neutralizarFormula(sinRetorno);
        })
        .join("\t"),
    )
    .join("\n");
}

function elementoDe(nodo: EventTarget | Node | null): Element | null {
  if (!nodo) return null;
  if ("nodeType" in nodo) {
    const comoNodo = nodo as Node;
    return comoNodo.nodeType === 1 ? (comoNodo as Element) : comoNodo.parentElement;
  }
  return nodo instanceof Element ? nodo : null;
}

const TIPOS_INPUT_NO_TEXTO = new Set([
  "checkbox",
  "radio",
  "button",
  "submit",
  "reset",
  "image",
  "file",
  "range",
  "color",
  "hidden",
]);

function esEditable(nodo: EventTarget | Node | null): boolean {
  const elemento = elementoDe(nodo);
  if (!elemento) return false;
  const campo = elemento.closest("input, textarea, select, [contenteditable='true']");
  if (!campo) return false;
  const etiqueta = campo.tagName.toLowerCase();
  if (etiqueta === "select") return false;
  if (etiqueta === "input") {
    const tipo = (campo.getAttribute("type") || "text").toLowerCase();
    return !TIPOS_INPUT_NO_TEXTO.has(tipo);
  }
  return true;
}

function seleccionIntersecta(seleccion: Selection, raiz: HTMLElement): boolean {
  for (let i = 0; i < seleccion.rangeCount; i += 1) {
    const rango = seleccion.getRangeAt(i);
    if (!rango.collapsed && rango.intersectsNode(raiz)) return true;
  }
  return false;
}

function dimensionesSeleccion(seleccion: Selection, raiz: HTMLElement): { filas: number; columnas: number } {
  const filas = new Set<string>();
  const columnas = new Set<string>();
  raiz.querySelectorAll<HTMLElement>("td[data-celda]").forEach((celda) => {
    let toca = false;
    for (let i = 0; i < seleccion.rangeCount; i += 1) {
      if (seleccion.getRangeAt(i).intersectsNode(celda)) {
        toca = true;
        break;
      }
    }
    if (!toca) return;
    const coincidencia = /^([A-Z]+)(\d+)$/.exec(celda.getAttribute("data-celda") || "");
    if (coincidencia) {
      columnas.add(coincidencia[1]);
      filas.add(coincidencia[2]);
    }
  });
  return { filas: filas.size, columnas: columnas.size };
}

export type EstadoExportacionHoja = {
  busqueda: string;
  filtros: Record<string, string>;
  orden: OrdenHoja | null;
  filasVisibles: number;
  columnas: number;
};

type Props = {
  columnas: ColumnaHoja[];
  filas: FilaHoja[];
  filaClave: (fila: FilaHoja, indice: number) => string;
  titulo?: string;
  descripcion?: ReactNode;
  className?: string;
  pie?: PieHoja;
  buscador?: boolean;
  textoVacio?: ReactNode;
  alturaMaxima?: number;
  claseFila?: (fila: FilaHoja, indice: number) => string;
  /** Orden inicial en modo local. */
  ordenInicial?: OrdenHoja | null;
  /** Orden vigente cuando el orden lo controla el servidor. */
  ordenExterno?: OrdenHoja | null;
  alCambiarOrden?: (orden: OrdenHoja) => void;
  /** Filtros por columna controlados por el servidor. */
  filtrosExternos?: Record<string, string>;
  alCambiarFiltroColumna?: (clave: string, valor: string) => void;
  busquedaExterna?: string;
  alCambiarBusquedaExterna?: (valor: string) => void;
  /** Muestra u oculta la fila de filtros por columna (visible por omisión). */
  filtrosColumna?: boolean;
  /** Número que recibe la primera fila visible (paginación en servidor). */
  numeracionInicio?: number;
  /** Texto propio para el contador de dimensiones (paginación en servidor). */
  textoDimensiones?: string;
  /** Mantiene fija la primera columna de datos al desplazarse en horizontal. */
  congelarPrimeraColumna?: boolean;
  /**
   * Columnas que se conservan visibles hasta 720 px. Las demás se ocultan en
   * celular y se muestran en un panel desplegable por fila.
   */
  clavesMovil?: string[];
  alAbrirFila?: (fila: FilaHoja, indice: number) => void;
  /** Permiso para copiar la hoja; si es falso el botón queda deshabilitado. */
  puedeCopiar?: boolean;
  /** Registra la copia en el servidor antes de escribir al portapapeles. */
  alCopiarHoja?: (filasVisibles: number, columnas: number) => Promise<void> | void;
  /** Permiso para descargar la hoja en Excel. */
  puedeExportar?: boolean;
  exportando?: boolean;
  /** Descarga el .xlsx con el estado visible de filtros, búsqueda y orden. */
  alExportar?: (estado: EstadoExportacionHoja) => Promise<void> | void;
};

type DatosCopiaHoja = {
  puedeCopiar: boolean;
  alCopiarHoja?: (filasVisibles: number, columnas: number) => Promise<void> | void;
  sel: { f: number; c: number } | null;
  filaSel: { fila: FilaHoja; i: number } | null;
  columnas: ColumnaHoja[];
  avisar: (texto: string) => void;
};

async function registrarYCopiar(
  datos: DatosCopiaHoja,
  filas: number,
  columnas: number,
  texto: string,
  avisoOk: string,
): Promise<void> {
  try {
    if (datos.alCopiarHoja) await datos.alCopiarHoja(filas, columnas);
    const ok = await copiarTexto(texto);
    datos.avisar(ok ? avisoOk : "No se pudo copiar.");
  } catch (error) {
    const detalle = error instanceof Error && error.message ? `: ${error.message}` : "";
    datos.avisar(`No se pudo registrar la copia en la bitácora${detalle}`);
  }
}

function letraColumna(indice: number): string {
  let n = indice;
  let letra = "";
  while (n >= 0) {
    letra = String.fromCharCode(65 + (n % 26)) + letra;
    n = Math.floor(n / 26) - 1;
  }
  return letra;
}

function normalizarTexto(texto: string): string {
  return texto.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

function valorCelda(columna: ColumnaHoja, fila: FilaHoja, indice: number): string {
  if (columna.valor) return columna.valor(fila, indice) || "";
  const valor = fila[columna.clave];
  if (valor === null || valor === undefined) return "";
  return typeof valor === "string" ? valor : String(valor);
}

function valorFiltro(columna: ColumnaHoja, fila: FilaHoja, indice: number): string {
  if (columna.filtrarValor) return columna.filtrarValor(fila, indice) || "";
  return valorCelda(columna, fila, indice);
}

function numeroDeTexto(valor: unknown): number | null {
  if (typeof valor === "number") return Number.isFinite(valor) ? valor : null;
  if (valor === null || valor === undefined) return null;
  const limpio = String(valor).replace(/[\s,$]/g, "").replace(/−/g, "-");
  if (!limpio) return null;
  const numero = Number(limpio);
  return Number.isFinite(numero) ? numero : null;
}

function valorOrden(columna: ColumnaHoja, fila: FilaHoja, indice: number): string | number | null {
  const bruto = columna.ordenarValor ? columna.ordenarValor(fila, indice) : valorCelda(columna, fila, indice);
  if (columna.tipo === "numero") return numeroDeTexto(bruto);
  if (bruto === null || bruto === undefined) return null;
  return String(bruto);
}

function compararValores(a: string | number | null, b: string | number | null): number {
  const vacioA = a === null || a === "";
  const vacioB = b === null || b === "";
  if (vacioA || vacioB) {
    if (vacioA && vacioB) return 0;
    return vacioA ? 1 : -1;
  }
  if (typeof a === "number" && typeof b === "number") return a - b;
  const ta = normalizarTexto(String(a));
  const tb = normalizarTexto(String(b));
  if (ta === tb) return 0;
  return ta < tb ? -1 : 1;
}

async function copiarTexto(texto: string): Promise<boolean> {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(texto);
      return true;
    }
  } catch {
    // Se intenta el respaldo con textarea.
  }
  try {
    const area = document.createElement("textarea");
    area.value = texto;
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

/**
 * Hoja de cálculo ligera para mostrar tablas de detalle contable como una
 * cuadrícula tipo Excel: letras de columna, números de fila, encabezado y
 * totales fijos, orden y filtro por columna, selección con flechas, búsqueda
 * y copia en TSV para pegar en Excel. También acepta orden, filtros y
 * búsqueda controlados por el servidor para listas paginadas.
 */
export default function HojaCalculo({
  columnas,
  filas,
  filaClave,
  titulo,
  descripcion,
  className,
  pie,
  buscador = true,
  textoVacio,
  alturaMaxima = 520,
  claseFila,
  ordenInicial = null,
  ordenExterno = null,
  alCambiarOrden,
  filtrosExternos,
  alCambiarFiltroColumna,
  busquedaExterna,
  alCambiarBusquedaExterna,
  filtrosColumna = true,
  numeracionInicio = 0,
  textoDimensiones,
  congelarPrimeraColumna = false,
  clavesMovil,
  alAbrirFila,
  puedeCopiar = false,
  alCopiarHoja,
  puedeExportar = false,
  exportando = false,
  alExportar,
}: Props) {
  const [busquedaInterna, setBusquedaInterna] = useState("");
  const [copiando, setCopiando] = useState(false);
  const [seleccion, setSeleccion] = useState<{ f: number; c: number } | null>(null);
  const [esMovil, setEsMovil] = useState(false);
  const seleccionRef = useRef<{ f: number; c: number } | null>(null);
  const punteroEnGrillaRef = useRef(false);
  const copiaRef = useRef<DatosCopiaHoja | null>(null);
  const [aviso, setAviso] = useState("");
  const [ordenInterno, setOrdenInterno] = useState<OrdenHoja | null>(ordenInicial);
  const [filtrosInternos, setFiltrosInternos] = useState<Record<string, string>>({});
  const envolturaRef = useRef<HTMLDivElement | null>(null);
  const [anchoNumero, setAnchoNumero] = useState(40);
  const [anchoVisible, setAnchoVisible] = useState(0);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const consulta = window.matchMedia("(max-width: 720px)");
    const actualizar = () => setEsMovil(consulta.matches);
    actualizar();
    consulta.addEventListener?.("change", actualizar);
    return () => consulta.removeEventListener?.("change", actualizar);
  }, []);

  useEffect(() => {
    // Si se presionó dentro y se soltó fuera, o llega una tecla antes del
    // clic, la marca no debe quedar encendida y bloquear Tab o las flechas.
    const alPulsarTecla = () => {
      punteroEnGrillaRef.current = false;
    };
    window.addEventListener("keydown", alPulsarTecla, true);
    return () => window.removeEventListener("keydown", alPulsarTecla, true);
  }, []);

  useEffect(() => {
    const envoltura = envolturaRef.current;
    if (!envoltura) return;
    const medir = () => {
      const numero = envoltura.querySelector(
        "tbody th.hoja-num, thead tr.hoja-etiquetas th.hoja-esquina, thead tr.hoja-letras th.hoja-esquina",
      ) as HTMLElement | null;
      const ancho = numero?.getBoundingClientRect().width || 40;
      setAnchoNumero((actual) => (Math.abs(actual - ancho) > 0.5 ? ancho : actual));
      const visible = envoltura.clientWidth || 0;
      setAnchoVisible((actual) => (Math.abs(actual - visible) > 0.5 ? visible : actual));
    };
    medir();
    const observador = typeof ResizeObserver !== "undefined" ? new ResizeObserver(medir) : null;
    observador?.observe(envoltura);
    const tabla = envoltura.querySelector("table");
    if (tabla) observador?.observe(tabla);
    window.addEventListener("resize", medir);
    return () => {
      observador?.disconnect();
      window.removeEventListener("resize", medir);
    };
  }, [columnas.length, filas.length, congelarPrimeraColumna]);

  const ordenExternoActivo = Boolean(alCambiarOrden);
  const filtroExternoActivo = Boolean(alCambiarFiltroColumna);
  const busquedaExternaActiva = Boolean(alCambiarBusquedaExterna);
  const ordenActual = ordenExternoActivo ? ordenExterno : ordenInterno;
  const filtrosActuales = filtroExternoActivo ? filtrosExternos || {} : filtrosInternos;
  const busqueda = busquedaExternaActiva ? busquedaExterna || "" : busquedaInterna;
  const consulta = normalizarTexto(busqueda.trim());

  const letras = columnas.map((_, i) => letraColumna(i));
  const usaColumnasMovil = Boolean(clavesMovil && clavesMovil.length > 0);
  const esSecundariaMovil = (columna: ColumnaHoja) =>
    usaColumnasMovil && !clavesMovil!.includes(columna.clave);
  const ocultarMovil = esMovil && usaColumnasMovil;
  const indicesNavegables = columnas
    .map((_, indice) => indice)
    .filter((indice) => !ocultarMovil || clavesMovil!.includes(columnas[indice].clave));
  const columnasSecundarias = columnas.filter(esSecundariaMovil);
  const filtrosActivos = Object.entries(filtrosActuales).filter(([, valor]) => (valor || "").trim() !== "");

  let visibles = filas.map((fila, i) => ({ fila, i }));
  if (!busquedaExternaActiva && consulta) {
    visibles = visibles.filter(({ fila, i }) =>
      columnas.some((columna) => normalizarTexto(valorCelda(columna, fila, i)).includes(consulta)),
    );
  }
  if (!filtroExternoActivo && filtrosActivos.length > 0) {
    const activos = filtrosActivos.map(([clave, valor]) => [clave, normalizarTexto(valor.trim())] as const);
    visibles = visibles.filter(({ fila, i }) =>
      activos.every(([clave, buscado]) => {
        const columna = columnas.find((c) => c.clave === clave);
        if (!columna || columna.filtrable === false) return true;
        return normalizarTexto(valorFiltro(columna, fila, i)).includes(buscado);
      }),
    );
  }
  if (!ordenExternoActivo && ordenActual) {
    const columnaOrden = columnas.find((c) => c.clave === ordenActual.clave);
    if (columnaOrden) {
      const factor = ordenActual.direccion === "desc" ? -1 : 1;
      visibles = [...visibles].sort((a, b) => {
        const va = valorOrden(columnaOrden, a.fila, a.i);
        const vb = valorOrden(columnaOrden, b.fila, b.i);
        return compararValores(va, vb) * factor;
      });
    }
  }

  const sel = seleccion && seleccion.f < visibles.length && seleccion.c < columnas.length ? seleccion : null;
  const filaSel = sel ? visibles[sel.f] : null;
  const pieResuelto = typeof pie === "function" ? pie(visibles.map((v) => v.fila)) : pie;
  copiaRef.current = {
    puedeCopiar,
    alCopiarHoja,
    sel,
    filaSel,
    columnas,
    avisar: setAviso,
  };

  // F4-1: toda copia que toque la hoja pasa por permiso y registro, también
  // Ctrl+A/C con el foco fuera, el menú Copiar, arrastrar o copiar una celda.
  useEffect(() => {
    if (typeof document === "undefined") return;
    const alCopiarDocumento = (evento: ClipboardEvent) => {
      const envoltura = envolturaRef.current;
      const datos = copiaRef.current;
      if (!envoltura || !datos) return;
      if (esEditable(evento.target) || esEditable(document.activeElement)) return;
      const seleccion = window.getSelection();
      if (seleccion && (esEditable(seleccion.anchorNode) || esEditable(seleccion.focusNode))) return;
      const activo = document.activeElement;
      const activoEnHoja = Boolean(activo && (activo === envoltura || envoltura.contains(activo)));
      const seleccionEnHoja = seleccion ? seleccionIntersecta(seleccion, envoltura) : false;
      const celdaActiva = Boolean(datos.sel && datos.filaSel && activoEnHoja);
      if (!seleccionEnHoja && !celdaActiva) return;

      evento.preventDefault();
      evento.stopImmediatePropagation();
      if (!datos.puedeCopiar) {
        datos.avisar("Tu rol no puede copiar datos de la hoja.");
        return;
      }
      const textoSeleccion = seleccion ? seleccion.toString() : "";
      if (seleccionEnHoja && textoSeleccion.trim() !== "") {
        const dimensiones = dimensionesSeleccion(seleccion!, envoltura);
        const filas = Math.max(1, dimensiones.filas);
        const columnasSeleccion = Math.max(1, dimensiones.columnas);
        void registrarYCopiar(
          datos,
          filas,
          columnasSeleccion,
          neutralizarTextoSeleccion(textoSeleccion),
          `Selección copiada: ${filas} fila(s) × ${columnasSeleccion} columna(s).`,
        );
        return;
      }
      const seleccionActual = datos.sel;
      const filaActual = datos.filaSel;
      if (!seleccionActual || !filaActual) return;
      const columna = datos.columnas[seleccionActual.c];
      if (!columna) return;
      const texto = neutralizarCelda(columna, valorCelda(columna, filaActual.fila, filaActual.i));
      const referencia = `${letraColumna(seleccionActual.c)}${seleccionActual.f + 1}`;
      void registrarYCopiar(datos, 1, 1, texto, `Celda ${referencia} copiada.`);
    };
    const alArrastrarDocumento = (evento: DragEvent) => {
      const envoltura = envolturaRef.current;
      if (!envoltura) return;
      if (esEditable(evento.target)) return;
      const seleccion = window.getSelection();
      if (seleccion && seleccionIntersecta(seleccion, envoltura)) {
        evento.preventDefault();
      }
    };
    document.addEventListener("copy", alCopiarDocumento, true);
    document.addEventListener("dragstart", alArrastrarDocumento, true);
    return () => {
      document.removeEventListener("copy", alCopiarDocumento, true);
      document.removeEventListener("dragstart", alArrastrarDocumento, true);
    };
  }, []);

  // F-2: al mover la celda activa con teclado o clic, mantenerla completa a la
  // vista dentro de la hoja (encabezado y pie fijos, columnas congeladas y
  // scrollbar) y también dentro de la ventana o del panel desplazable.
  useLayoutEffect(() => {
    if (!sel) return;
    const envoltura = envolturaRef.current;
    if (!envoltura) return;
    const celda = envoltura.querySelector<HTMLElement>(
      `td[data-celda="${letras[sel.c]}${sel.f + 1}"]`,
    );
    if (!celda) return;
    const disposicion = envoltura.getBoundingClientRect();
    const rect = celda.getBoundingClientRect();
    const bordeIzq = disposicion.left + envoltura.clientLeft;
    const bordeDer = bordeIzq + envoltura.clientWidth;
    const bordeSup = disposicion.top + envoltura.clientTop;
    const bordeInf = bordeSup + envoltura.clientHeight;
    const fila = celda.closest("tr");
    let izquierda = bordeIzq;
    const numero = fila?.querySelector<HTMLElement>("th.hoja-num");
    if (numero) izquierda = Math.max(izquierda, numero.getBoundingClientRect().right);
    const fija = fila?.querySelector<HTMLElement>("td.hoja-col-fija");
    if (
      fija && fija !== celda
      && typeof window !== "undefined"
      && window.getComputedStyle(fija).position === "sticky"
    ) {
      izquierda = Math.max(izquierda, fija.getBoundingClientRect().right);
    }
    // La última fila fija del encabezado es la de filtros si existe; si no,
    // la de etiquetas. Se toma el borde inferior máximo de las esquinas fijas.
    let arriba = bordeSup;
    envoltura
      .querySelectorAll<HTMLElement>(
        "thead tr.hoja-letras th.hoja-esquina, thead tr.hoja-etiquetas th.hoja-esquina, thead tr.hoja-filtros th.hoja-esquina",
      )
      .forEach((esquina) => {
        arriba = Math.max(arriba, esquina.getBoundingClientRect().bottom);
      });
    const celdaPie = envoltura.querySelector<HTMLElement>("tfoot td, tfoot th");
    const abajo = Math.min(bordeInf, celdaPie ? celdaPie.getBoundingClientRect().top : bordeInf);
    const margen = 3;
    const esCeldaFija = celda.classList.contains("hoja-col-fija")
      && typeof window !== "undefined"
      && window.getComputedStyle(celda).position === "sticky";
    const margenIzq = esCeldaFija ? 0 : margen;
    if (rect.left < izquierda + margenIzq) {
      envoltura.scrollLeft -= izquierda + margenIzq - rect.left;
    } else if (rect.right > bordeDer - margen) {
      envoltura.scrollLeft += rect.right - (bordeDer - margen);
    }
    if (rect.top < arriba + margen) {
      envoltura.scrollTop -= arriba + margen - rect.top;
    } else if (rect.bottom > abajo - margen) {
      envoltura.scrollTop += rect.bottom - (abajo - margen);
    }
    // En ventanas bajas o celular, además de la hoja se mueve el panel
    // desplazable o la página para que la celda quede dentro de la ventana.
    const acercarAlAncestro = (ancestro: HTMLElement) => {
      const estilo = window.getComputedStyle(ancestro);
      if (!/(auto|scroll)/.test(estilo.overflowY) || ancestro.scrollHeight <= ancestro.clientHeight + 1) return;
      const caja = ancestro.getBoundingClientRect();
      const arribaAncestro = caja.top + ancestro.clientTop;
      const abajoAncestro = arribaAncestro + ancestro.clientHeight;
      const r = celda.getBoundingClientRect();
      let delta = 0;
      if (r.top < arribaAncestro + margen) {
        delta = -(arribaAncestro + margen - r.top);
      } else if (r.bottom > abajoAncestro - margen) {
        delta = r.bottom - (abajoAncestro - margen);
      }
      if (delta !== 0) {
        // El panel usa scroll-behavior:smooth; para teclado hay que moverlo
        // de inmediato, no dejar la celda fuera de vista durante la animación.
        const previo = ancestro.style.scrollBehavior;
        ancestro.style.scrollBehavior = "auto";
        ancestro.scrollTop += delta;
        ancestro.style.scrollBehavior = previo;
      }
    };
    let ancestro = envoltura.parentElement;
    while (ancestro && ancestro !== document.documentElement && ancestro !== document.body) {
      acercarAlAncestro(ancestro);
      ancestro = ancestro.parentElement;
    }
    const trasAncestros = celda.getBoundingClientRect();
    if (trasAncestros.top < margen) {
      window.scrollBy(0, trasAncestros.top - margen);
    } else if (trasAncestros.bottom > window.innerHeight - margen) {
      window.scrollBy(0, trasAncestros.bottom - (window.innerHeight - margen));
    }
  }, [sel, esMovil, anchoVisible, visibles.length]);

  const hayFiltrosLocales =
    !busquedaExternaActiva &&
    !filtroExternoActivo &&
    (busquedaInterna.trim() !== "" || Object.values(filtrosInternos).some((valor) => (valor || "").trim() !== ""));

  function aplicarSeleccion(valor: { f: number; c: number } | null) {
    seleccionRef.current = valor;
    setSeleccion(valor);
  }

  function seleccionar(f: number, c: number) {
    aplicarSeleccion({ f, c });
    setAviso("");
    envolturaRef.current?.focus({ preventScroll: true });
  }

  function alternarOrden(columna: ColumnaHoja) {
    if (columna.ordenable === false) return;
    const direccion = ordenActual?.clave === columna.clave && ordenActual.direccion === "asc" ? "desc" : "asc";
    const nuevo: OrdenHoja = { clave: columna.clave, direccion };
    aplicarSeleccion(null);
    if (alCambiarOrden) alCambiarOrden(nuevo);
    else setOrdenInterno(nuevo);
  }

  function cambiarFiltroColumna(clave: string, valor: string) {
    aplicarSeleccion(null);
    setAviso("");
    if (alCambiarFiltroColumna) alCambiarFiltroColumna(clave, valor);
    else setFiltrosInternos((actuales) => ({ ...actuales, [clave]: valor }));
  }

  function cambiarBusqueda(valor: string) {
    aplicarSeleccion(null);
    setAviso("");
    if (alCambiarBusquedaExterna) alCambiarBusquedaExterna(valor);
    else setBusquedaInterna(valor);
  }

  function quitarFiltrosLocales() {
    setBusquedaInterna("");
    setFiltrosInternos({});
    aplicarSeleccion(null);
    setAviso("");
  }

  async function copiarHoja() {
    if (!puedeCopiar || copiando) return;
    setCopiando(true);
    try {
      if (alCopiarHoja) await alCopiarHoja(visibles.length, columnas.length);
      const encabezado = columnas
        .map((c) => neutralizarFormula(c.etiqueta.replace(/[\t\r\n]+/g, " ")))
        .join("\t");
      const lineas = visibles.map(({ fila, i }) =>
        columnas.map((c) => celdaTsv(c, valorCelda(c, fila, i))).join("\t"),
      );
      const ok = await copiarTexto([encabezado, ...lineas].join("\n"));
      setAviso(ok ? `Hoja copiada: ${visibles.length} fila(s) × ${columnas.length} columna(s) en TSV.` : "No se pudo copiar la hoja.");
    } catch (error) {
      const detalle = error instanceof Error && error.message ? `: ${error.message}` : "";
      setAviso(`No se pudo registrar la copia en la bitácora${detalle}`);
    } finally {
      setCopiando(false);
    }
  }

  async function exportarHoja() {
    if (!puedeExportar || !alExportar || exportando) return;
    try {
      await alExportar({
        busqueda,
        filtros: { ...filtrosActuales },
        orden: ordenActual,
        filasVisibles: visibles.length,
        columnas: columnas.length,
      });
    } catch (error) {
      const detalle = error instanceof Error && error.message ? `: ${error.message}` : "";
      setAviso(`No se pudo descargar el Excel${detalle}`);
    }
  }

  function alTeclado(evento: KeyboardEvent<HTMLDivElement>) {
    const objetivo = evento.target as HTMLElement | null;
    if (
      objetivo && objetivo !== envolturaRef.current
      && objetivo.closest("button, summary, a, input, select, textarea, [contenteditable='true']")
    ) {
      return;
    }
    if (!sel) return;
    if (evento.key === "Enter" && alAbrirFila && filaSel) {
      evento.preventDefault();
      alAbrirFila(filaSel.fila, filaSel.i);
      return;
    }
    if (evento.key === "Escape") {
      aplicarSeleccion(null);
      return;
    }
    const movimientoVertical: Record<string, number> = { ArrowUp: -1, ArrowDown: 1 };
    if (evento.key in movimientoVertical) {
      evento.preventDefault();
      const f = Math.min(visibles.length - 1, Math.max(0, sel.f + movimientoVertical[evento.key]));
      const c = indicesNavegables.includes(sel.c) ? sel.c : (indicesNavegables[0] ?? sel.c);
      aplicarSeleccion({ f, c });
      setAviso("");
      return;
    }
    if (indicesNavegables.length === 0) return;
    const posicion = Math.max(0, indicesNavegables.indexOf(sel.c));
    let destinoColumna: number | null = null;
    if (evento.key === "ArrowLeft") destinoColumna = indicesNavegables[Math.max(0, posicion - 1)];
    else if (evento.key === "ArrowRight") destinoColumna = indicesNavegables[Math.min(indicesNavegables.length - 1, posicion + 1)];
    else if (evento.key === "Home") destinoColumna = indicesNavegables[0];
    else if (evento.key === "End") destinoColumna = indicesNavegables[indicesNavegables.length - 1];
    if (destinoColumna === null) return;
    evento.preventDefault();
    aplicarSeleccion({ f: sel.f, c: destinoColumna });
    setAviso("");
  }

  function alEnfocarGrilla(evento: FocusEvent<HTMLDivElement>) {
    // Tab entra a la cuadrícula y deja activa la primera celda; si el foco
    // viene de un clic o toque (que seleccionará su propia celda) o de un
    // control interno, no lo pisa ni desplaza la hoja antes del clic.
    if (evento.target !== evento.currentTarget) return;
    if (punteroEnGrillaRef.current) return;
    if (seleccionRef.current) return;
    if (visibles.length === 0 || indicesNavegables.length === 0) return;
    aplicarSeleccion({ f: 0, c: indicesNavegables[0] });
  }

  const variablesHoja = {
    "--hoja-num-ancho": `${anchoNumero}px`,
    "--hoja-ancho-visible": `${anchoVisible || 720}px`,
  } as CSSProperties;

  function estiloAncho(columna: ColumnaHoja, fija: boolean): CSSProperties | undefined {
    if (!columna.ancho) return undefined;
    if (fija) {
      return {
        width: `${columna.ancho}px`,
        minWidth: `${columna.ancho}px`,
        maxWidth: `${columna.ancho}px`,
      };
    }
    return { minWidth: `${columna.ancho}px` };
  }

  return (
    <div className="hoja-bloque">
      <div className="hoja-barra">
        <div className="hoja-titulo">
          {titulo && <strong>{titulo}</strong>}
          {descripcion && <span className="hoja-descripcion">{descripcion}</span>}
        </div>
        <div className="hoja-acciones">
          {buscador && (
            <input
              className="hoja-buscar"
              value={busqueda}
              onChange={(evento) => cambiarBusqueda(evento.target.value)}
              placeholder="Buscar en la hoja…"
              aria-label="Buscar en la hoja"
            />
          )}
          {hayFiltrosLocales && (
            <button type="button" className="boton boton-secundario boton-pequeno" onClick={quitarFiltrosLocales}>
              Quitar filtros
            </button>
          )}
          <span className="hoja-dimensiones" aria-live="polite">
            {textoDimensiones
              ? textoDimensiones
              : visibles.length === filas.length
                ? `${filas.length} fila(s) × ${columnas.length} columna(s)`
                : `${visibles.length} de ${filas.length} fila(s) × ${columnas.length} columna(s)`}
          </span>
          {alExportar && (
            <button
              type="button"
              className="boton boton-secundario boton-pequeno"
              onClick={() => void exportarHoja()}
              disabled={!puedeExportar || exportando || visibles.length === 0}
              title={
                puedeExportar
                  ? "Descarga un archivo .xlsx con las filas visibles, el orden actual y los totales"
                  : "Solo administrador, fiscalista o auditor pueden descargar hojas"
              }
            >
              {exportando ? "Descargando…" : "Descargar Excel"}
            </button>
          )}
          <button
            type="button"
            className="boton boton-secundario boton-pequeno"
            onClick={() => void copiarHoja()}
            disabled={visibles.length === 0 || !puedeCopiar || copiando}
            title={
              puedeCopiar
                ? "Copia las celdas visibles en formato TSV para pegarlas en Excel o Google Sheets"
                : "Solo administrador, fiscalista o auditor pueden copiar hojas"
            }
          >
            Copiar hoja
          </button>
        </div>
      </div>

      <div
        className={`hoja-envoltura${puedeCopiar ? "" : " hoja-sin-copia"}`}
        ref={envolturaRef}
        tabIndex={0}
        onFocus={alEnfocarGrilla}
        onPointerDown={() => { punteroEnGrillaRef.current = true; }}
        onPointerCancel={() => { punteroEnGrillaRef.current = false; }}
        onKeyDown={alTeclado}
        role="region"
        aria-label={titulo || "Hoja de cálculo"}
        style={{ maxHeight: alturaMaxima }}
      >
        <table
          className={`hoja-calculo${congelarPrimeraColumna ? " hoja-congela-primera" : ""}${className ? ` ${className}` : ""}`}
          style={variablesHoja}
          role="grid"
          aria-label={titulo || "Hoja de cálculo"}
          onClickCapture={() => { punteroEnGrillaRef.current = false; }}
        >
          <thead>
            <tr className="hoja-letras" aria-hidden="true">
              <th className="hoja-esquina"></th>
              {columnas.map((columna, indice) => (
                <th
                  key={letraColumna(indice)}
                  className={[
                    congelarPrimeraColumna && indice === 0 ? "hoja-col-fija" : "",
                    esSecundariaMovil(columna) ? "hoja-col-secundaria" : "",
                  ].filter(Boolean).join(" ") || undefined}
                >
                  {letraColumna(indice)}
                </th>
              ))}
            </tr>
            <tr className="hoja-etiquetas">
              <th className="hoja-esquina" scope="col" title="Número de fila">
                #
              </th>
              {columnas.map((columna, indice) => {
                const activo = ordenActual?.clave === columna.clave;
                const direccion = activo ? ordenActual?.direccion : undefined;
                return (
                  <th
                    key={columna.clave}
                    scope="col"
                    className={[
                      columna.alinear === "der" ? "der" : columna.alinear === "centro" ? "centro" : "",
                      congelarPrimeraColumna && indice === 0 ? "hoja-col-fija" : "",
                      esSecundariaMovil(columna) ? "hoja-col-secundaria" : "",
                    ].filter(Boolean).join(" ") || undefined}
                    style={estiloAncho(columna, congelarPrimeraColumna && indice === 0)}
                    title={columna.etiqueta}
                    aria-sort={activo ? (direccion === "asc" ? "ascending" : "descending") : "none"}
                  >
                    {columna.ordenable === false ? (
                      columna.etiqueta
                    ) : (
                      <button
                        type="button"
                        className={`hoja-orden${activo ? " activo" : ""}`}
                        onClick={() => alternarOrden(columna)}
                        aria-label={`Ordenar por ${columna.etiqueta}`}
                        title={`Ordenar por ${columna.etiqueta}`}
                      >
                        <span>{columna.etiqueta}</span>
                        <span className="hoja-orden-flecha" aria-hidden="true">
                          {activo ? (direccion === "asc" ? "↑" : "↓") : "↕"}
                        </span>
                      </button>
                    )}
                  </th>
                );
              })}
            </tr>
            {filtrosColumna && (
              <tr className="hoja-filtros">
                <th className="hoja-esquina" aria-hidden="true"></th>
                {columnas.map((columna, indiceColumna) => {
                  const valor = filtrosActuales[columna.clave] || "";
                  const claseFija = [
                    congelarPrimeraColumna && indiceColumna === 0 ? "hoja-col-fija" : "",
                    esSecundariaMovil(columna) ? "hoja-col-secundaria" : "",
                  ].filter(Boolean).join(" ") || undefined;
                  if (columna.filtrable === false) {
                    return <th key={columna.clave} className={claseFija} />;
                  }
                  if (columna.opcionesFiltro && columna.opcionesFiltro.length > 0) {
                    const opciones = columna.opcionesFiltro.map((opcion) =>
                      typeof opcion === "string" ? { valor: opcion, etiqueta: opcion } : opcion,
                    );
                    const faltaActual = valor && !opciones.some((opcion) => opcion.valor === valor);
                    return (
                      <th key={columna.clave} className={claseFija}>
                        <select
                          className="hoja-filtro-control"
                          aria-label={`Filtrar por ${columna.etiqueta}`}
                          value={valor}
                          onChange={(evento) => cambiarFiltroColumna(columna.clave, evento.target.value)}
                        >
                          <option value="">Todos</option>
                          {faltaActual && <option value={valor}>{valor}</option>}
                          {opciones.map((opcion) => (
                            <option key={opcion.valor} value={opcion.valor}>
                              {opcion.etiqueta}
                            </option>
                          ))}
                        </select>
                      </th>
                    );
                  }
                  return (
                    <th key={columna.clave} className={claseFija}>
                      <input
                        className="hoja-filtro-control"
                        aria-label={`Filtrar por ${columna.etiqueta}`}
                        value={valor}
                        onChange={(evento) => cambiarFiltroColumna(columna.clave, evento.target.value)}
                        placeholder="Filtrar…"
                      />
                    </th>
                  );
                })}
              </tr>
            )}
          </thead>
          <tbody>
            {visibles.length === 0 ? (
              <tr className="hoja-vacia">
                <td colSpan={columnas.length + 1}>
                  {filas.length === 0 ? textoVacio || "Sin datos para mostrar." : "Ningún renglón coincide con la búsqueda."}
                </td>
              </tr>
            ) : (
              visibles.map(({ fila, i }, fv) => {
                const clase = claseFila ? claseFila(fila, i) : "";
                const clasesFila = [clase, alAbrirFila ? "fila-click" : ""].filter(Boolean).join(" ");
                return (
                  <Fragment key={filaClave(fila, i)}>
                  <tr
                    className={clasesFila || undefined}
                    onClick={(evento) => {
                      if (!alAbrirFila) return;
                      if ((evento.target as HTMLElement).closest("button, a, input, select")) return;
                      alAbrirFila(fila, i);
                    }}
                  >
                    <th scope="row" className="hoja-num">
                      {numeracionInicio + fv + 1}
                    </th>
                    {columnas.map((columna, ci) => {
                      const esSel = sel !== null && sel.f === fv && sel.c === ci;
                      const contenido = columna.render ? columna.render(fila, i) : valorCelda(columna, fila, i);
                      const clases = [
                        columna.alinear === "der" ? "der" : columna.alinear === "centro" ? "centro" : "",
                        columna.envolver ? "hoja-envuelve" : "",
                        congelarPrimeraColumna && ci === 0 ? "hoja-col-fija" : "",
                        esSecundariaMovil(columna) ? "hoja-col-secundaria" : "",
                        esSel ? "hoja-celda-sel" : "",
                      ]
                        .filter(Boolean)
                        .join(" ");
                      return (
                        <td
                          key={columna.clave}
                          className={clases || undefined}
                          style={estiloAncho(columna, congelarPrimeraColumna && ci === 0)}
                          data-celda={`${letras[ci]}${fv + 1}`}
                          aria-selected={esSel || undefined}
                          onClick={() => seleccionar(fv, ci)}
                        >
                          {contenido === null || contenido === undefined || contenido === "" ? null : contenido}
                        </td>
                      );
                    })}
                  </tr>
                  {esMovil && usaColumnasMovil && columnasSecundarias.length > 0 && (
                    <tr className="hoja-fila-detalle-movil">
                      <td colSpan={columnas.length + 1}>
                        <details className="hoja-mas-datos">
                          <summary>Más datos de la fila</summary>
                          <dl>
                            {columnasSecundarias.map((columna) => {
                              const contenido = columna.render ? columna.render(fila, i) : valorCelda(columna, fila, i);
                              return (
                                <div key={columna.clave}>
                                  <dt>{columna.etiqueta}</dt>
                                  <dd>{contenido === null || contenido === undefined || contenido === "" ? "—" : contenido}</dd>
                                </div>
                              );
                            })}
                          </dl>
                        </details>
                      </td>
                    </tr>
                  )}
                  </Fragment>
                );
              })
            )}
          </tbody>
          {pieResuelto && pieResuelto.length > 0 && (
            <tfoot>
              <tr className="hoja-totales">
                <th className="hoja-num" aria-hidden="true"></th>
                {pieResuelto.map((celda, i) =>
                  celda ? (
                    <td
                      key={`pie-${i}`}
                      colSpan={celda.colSpan || 1}
                      className={celda.alinear === "der" ? "der" : celda.alinear === "centro" ? "centro" : undefined}
                    >
                      <div className="hoja-pie-contenido">{celda.contenido}</div>
                    </td>
                  ) : null,
                )}
              </tr>
            </tfoot>
          )}
        </table>
      </div>

      <div className="hoja-barra-estado" role="status" aria-live="polite">
        {aviso ? (
          <span>{aviso}</span>
        ) : sel && filaSel ? (
          <>
            <span className="hoja-referencia">
              Celda {letras[sel.c]}
              {sel.f + 1}
            </span>
            <span className="hoja-valor" title={valorCelda(columnas[sel.c], filaSel.fila, filaSel.i)}>
              {valorCelda(columnas[sel.c], filaSel.fila, filaSel.i) || "(vacía)"}
            </span>
          </>
        ) : (
          <span>Haz clic en una celda para ver su referencia; flechas para moverte y Ctrl+C para copiar.</span>
        )}
      </div>
    </div>
  );
}
