import { FormEvent, useEffect, useRef, useState } from "react";
import { descargarArchivo, Factura, fechaHora, pedir, registrarCopiaHoja } from "./api";
import { EtiquetaEstado, mensajeDe } from "./comun";
import HojaCalculo, { type CeldaPie, type ColumnaHoja, type FilaHoja, type OrdenHoja } from "./HojaCalculo";
import TotalesGrupos, { type TotalesBase } from "./TotalesGrupos";
import ExcepcionesPanel from "./ExcepcionesPanel";
import FuenteVerdadPeriodo from "./FuenteVerdadPeriodo";

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];
const LIMITE = 100;

type TotalesFacturas = TotalesBase & {
  por_estado: Record<string, number>;
  por_fuente: Record<string, number>;
  por_segunda_revision?: Record<string, number>;
  con_bloqueos: number;
  bloqueos_abiertos: number;
  hallazgos: number;
};

type RespuestaFacturas = {
  facturas: Factura[];
  total: number;
  limite: number;
  offset: number;
  paginas: number;
  pagina: number;
  totales: TotalesFacturas;
  orden: OrdenHoja;
};

type Props = {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
  alAbrirDetalle: (uuid: string) => void;
  alCambiarTotal?: (total: number) => void;
  alActualizar?: () => void;
};

function fechaDiaMesAnio(iso: string | null | undefined): string {
  if (!iso) return "—";
  const partes = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!partes) return iso;
  return `${partes[3]}/${partes[2]}/${partes[1]}`;
}

function etiquetaFuente(fuente: string | undefined): string {
  if (fuente === "manual") return "Manual";
  if (fuente === "revision") return "Revisión";
  if (fuente === "automatico") return "Automático";
  return "Sin auditoría";
}

function etiquetaEstadoFactura(estado: string): string {
  if (estado === "LISTO") return "Listo";
  if (estado === "EXCEPCION") return "Excepción";
  if (estado === "SIN_AUDITORIA") return "Sin auditoría";
  return estado;
}

function tonoFuente(fuente: string | undefined): "info" | "neutro" | "alerta" | "peligro" {
  if (fuente === "manual") return "info";
  if (fuente === "revision") return "peligro";
  return "neutro";
}

function etiquetaVerdad(valor: string | undefined): string {
  if (valor === "verificado") return "Verificado";
  if (valor === "parcial") return "Parcial";
  if (valor === "con_contradicciones") return "Con contradicciones";
  if (valor === "no_verificable") return "No verificable";
  return "Sin verificar";
}

function tonoVerdad(valor: string | undefined): "ok" | "alerta" | "peligro" | "neutro" {
  if (valor === "verificado") return "ok";
  if (valor === "parcial") return "alerta";
  if (valor === "con_contradicciones") return "peligro";
  return "neutro";
}

function textoMetodoPago(valor: string | undefined): string {
  return (valor || "").trim() || "—";
}

function etiquetaEstatusSat(estatusVisible: string | null | undefined): string {
  const valor = (estatusVisible || "sin_consultar").toLowerCase();
  if (valor === "vigente") return "Vigente";
  if (valor === "cancelada") return "Cancelada";
  if (valor === "no_encontrada") return "No encontrada";
  return "Sin consultar";
}

function periodoHoja(anio: string, mes: string): string {
  const anioLimpio = anio.trim();
  const mesLimpio = mes.trim();
  if (anioLimpio && mesLimpio) return `${anioLimpio}-${mesLimpio.padStart(2, "0")}`;
  if (anioLimpio) return anioLimpio;
  if (mesLimpio) return `mes-${mesLimpio.padStart(2, "0")}`;
  return "todos";
}

function tonoEstatusSat(estatusVisible: string | null | undefined): "ok" | "peligro" | "neutro" {
  const valor = (estatusVisible || "sin_consultar").toLowerCase();
  if (valor === "vigente") return "ok";
  if (valor === "cancelada" || valor === "no_encontrada") return "peligro";
  return "neutro";
}

function fechaHoraConsulta(iso: string | null | undefined): string {
  if (!iso) return "";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return fechaDiaMesAnio(iso);
  return fecha.toLocaleString("es-MX", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function textoAviso(f: FilaHoja): string {
  if (f.regreso_revision) return "Regresó a revisión";
  if (f.cambio_despues_ajuste) return "Cambio después del ajuste";
  return "Sin aviso";
}

function etiquetaLado(f: FilaHoja): string {
  if (f.lado_etiqueta) return String(f.lado_etiqueta);
  if (f.lado === "emitidas") return "Emitida";
  if (f.lado === "recibidas") return "Recibida";
  return "Sin lado";
}

function etiquetaSegundaRevision(f: FilaHoja): string {
  if (f.segunda_revision_etiqueta) return String(f.segunda_revision_etiqueta);
  if (f.segunda_revision_estado === "si") return "Sí";
  if (f.segunda_revision_estado === "pendiente") return "Pendiente";
  if (f.segunda_revision_estado === "excluida") return "Excluida";
  return "No";
}

function tonoSegundaRevision(f: FilaHoja): "ok" | "alerta" | "peligro" | "neutro" {
  if (f.segunda_revision_estado === "si") return "ok";
  if (f.segunda_revision_estado === "pendiente") return "alerta";
  if (f.segunda_revision_estado === "no") return "peligro";
  return "neutro";
}

function tituloManual(f: FilaHoja): string | undefined {
  if (f.fuente_estado !== "manual") return undefined;
  if (!f.ajuste_manual) return "Resultado manual vigente";
  return `Manual: ${f.ajuste_manual.motivo} · ${f.ajuste_manual.creado_por?.email || f.ajuste_manual.creado_por?.nombre || "usuario"} · ${fechaHora(f.ajuste_manual.creado_en)}`;
}

export default function FacturasVista({ servidor, token, rol, recarga, alAbrirDetalle, alCambiarTotal, alActualizar }: Props) {
  const [facturas, setFacturas] = useState<Factura[]>([]);
  const [total, setTotal] = useState(0);
  const [paginas, setPaginas] = useState(1);
  const [totales, setTotales] = useState<TotalesFacturas | null>(null);
  const [estado, setEstado] = useState("");
  const [texto, setTexto] = useState("");
  const [textoAplicado, setTextoAplicado] = useState("");
  const [anio, setAnio] = useState("");
  const [mes, setMes] = useState("");
  const [conBloqueos, setConBloqueos] = useState(false);
  const [conHallazgos, setConHallazgos] = useState(false);
  const [filtrosColumna, setFiltrosColumna] = useState<Record<string, string>>({});
  const [filtrosAplicados, setFiltrosAplicados] = useState<Record<string, string>>({});
  const [orden, setOrden] = useState<OrdenHoja>({ clave: "fecha", direccion: "desc" });
  const [offset, setOffset] = useState(0);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState("");
  const [reintento, setReintento] = useState(0);
  const [exportando, setExportando] = useState(false);
  const [mensajeExportacion, setMensajeExportacion] = useState("");
  const [mensajeExportacionTipo, setMensajeExportacionTipo] = useState<"info" | "error">("info");
  const puedeExportar = ["administrador", "fiscalista", "auditor"].includes(rol);
  const alCambiarTotalRef = useRef(alCambiarTotal);
  alCambiarTotalRef.current = alCambiarTotal;
  const solicitudRef = useRef(0);

  useEffect(() => {
    const temporizador = window.setTimeout(() => setFiltrosAplicados(filtrosColumna), 300);
    return () => window.clearTimeout(temporizador);
  }, [filtrosColumna]);

  useEffect(() => {
    const solicitud = solicitudRef.current + 1;
    solicitudRef.current = solicitud;
    let activo = true;
    setCargando(true);
    setError("");
    const anioLimpio = anio.trim();
    if (anioLimpio && !/^(19|20|21)\d{2}$/.test(anioLimpio)) {
      setError("El año debe tener cuatro dígitos, por ejemplo 2026.");
      setFacturas([]);
      setTotales(null);
      setTotal(0);
      setPaginas(1);
      alCambiarTotalRef.current?.(0);
      setCargando(false);
      return () => {
        activo = false;
      };
    }
    const params = new URLSearchParams();
    params.set("limite", String(LIMITE));
    params.set("offset", String(offset));
    params.set("orden", orden.clave);
    params.set("direccion", orden.direccion);
    params.set("huso", Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Mexico_City");
    if (estado) params.set("estado", estado);
    if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
    if (anioLimpio) params.set("anio", anioLimpio);
    if (mes) params.set("mes", mes);
    if (conBloqueos) params.set("con_bloqueos", "true");
    if (conHallazgos) params.set("con_hallazgos", "true");
    for (const [clave, valor] of Object.entries(filtrosAplicados)) {
      if (valor.trim()) params.set(`col_${clave}`, valor.trim());
    }
    const control = new AbortController();
    let vencido = false;
    const temporizador = window.setTimeout(() => {
      vencido = true;
      control.abort();
    }, 30000);
    pedir<RespuestaFacturas>(servidor, token, `/api/v1/facturas?${params.toString()}`, { signal: control.signal })
      .then((datos) => {
        if (!activo || solicitudRef.current !== solicitud) return;
        setFacturas(datos.facturas);
        setTotal(datos.total);
        setPaginas(datos.paginas || 1);
        setTotales(datos.totales);
        alCambiarTotalRef.current?.(datos.total);
      })
      .catch((fallo) => {
        if (!activo || solicitudRef.current !== solicitud) return;
        // Si la consulta falla no se dejan filas ni totales del filtro
        // anterior como si fueran la respuesta del filtro vigente.
        setFacturas([]);
        setTotales(null);
        setTotal(0);
        setPaginas(1);
        alCambiarTotalRef.current?.(0);
        if (vencido) {
          setError("La bandeja de facturas tardó más de 30 segundos en responder. Revisa la conexión e inténtalo de nuevo.");
        } else {
          setError(mensajeDe(fallo));
        }
      })
      .finally(() => {
        window.clearTimeout(temporizador);
        if (activo && solicitudRef.current === solicitud) setCargando(false);
      });
    return () => {
      activo = false;
      window.clearTimeout(temporizador);
      control.abort();
    };
  }, [servidor, token, recarga, reintento, estado, textoAplicado, anio, mes, conBloqueos, conHallazgos, filtrosAplicados, orden, offset]);

  function cambiarEstado(valor: string) {
    setOffset(0);
    setEstado(valor);
  }

  function limpiarFiltros() {
    setOffset(0);
    setEstado("");
    setTexto("");
    setTextoAplicado("");
    setAnio("");
    setMes("");
    setConBloqueos(false);
    setConHallazgos(false);
    setFiltrosColumna({});
    setFiltrosAplicados({});
  }

  async function exportarExcel() {
    if (!puedeExportar || exportando) return;
    setMensajeExportacion("");
    const anioLimpio = anio.trim();
    if (anioLimpio && !/^(19|20|21)\d{2}$/.test(anioLimpio)) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion("El año debe tener cuatro dígitos, por ejemplo 2026.");
      return;
    }
    if (cargando) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion("Espera a que termine la consulta de la hoja para descargar el mismo filtro.");
      return;
    }
    const params = new URLSearchParams();
    params.set("orden", orden.clave);
    params.set("direccion", orden.direccion);
    params.set("huso", Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Mexico_City");
    if (estado) params.set("estado", estado);
    if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
    if (anioLimpio) params.set("anio", anioLimpio);
    if (mes) params.set("mes", mes);
    if (conBloqueos) params.set("con_bloqueos", "true");
    if (conHallazgos) params.set("con_hallazgos", "true");
    for (const [clave, valor] of Object.entries(filtrosAplicados)) {
      if (valor.trim()) params.set(`col_${clave}`, valor.trim());
    }
    setExportando(true);
    try {
      const datos = await descargarArchivo(servidor, token, `/api/v1/facturas/exportacion?${params.toString()}`);
      setMensajeExportacionTipo("info");
      setMensajeExportacion(`Descarga lista: ${datos.nombre} (${datos.tamano} bytes).`);
    } catch (errorDescarga) {
      setMensajeExportacionTipo("error");
      setMensajeExportacion(mensajeDe(errorDescarga));
    } finally {
      setExportando(false);
    }
  }

  const hayFiltros =
    estado !== "" ||
    texto !== "" ||
    textoAplicado !== "" ||
    anio.trim() !== "" ||
    mes !== "" ||
    conBloqueos ||
    conHallazgos ||
    Object.values(filtrosColumna).some((valor) => valor.trim() !== "");

  const monedas = Array.from(new Set(["MXN", "USD", ...Object.keys(totales?.por_moneda || {})]));
  const listas = totales?.por_estado?.LISTO ?? 0;
  const excepciones = totales?.por_estado?.EXCEPCION ?? 0;
  const sinAuditar = totales?.por_estado?.SIN_AUDITORIA ?? 0;

  const columnas: ColumnaHoja[] = [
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
    { clave: "tipo", etiqueta: "Tipo", ancho: 58, alinear: "centro", opcionesFiltro: ["I", "E", "P", "N", "T"] },
    {
      clave: "emisor",
      etiqueta: "Emisor / Proveedor",
      ancho: 250,
      envolver: true,
      filtrarValor: (f) => f.nombre_emisor || "",
      valor: (f) => f.nombre_emisor || "",
      render: (f) => <strong>{f.nombre_emisor}</strong>,
    },
    {
      clave: "cliente",
      etiqueta: "Cliente",
      ancho: 230,
      envolver: true,
      filtrarValor: (f) => `${f.nombre_receptor || f.rfc_receptor || ""} ${f.rfc_receptor || ""}`.trim(),
      ordenarValor: (f) => f.nombre_receptor || f.rfc_receptor || "",
      valor: (f) => f.nombre_receptor || f.rfc_receptor || "",
      render: (f) => (
        <div>
          <strong>{f.nombre_receptor || f.rfc_receptor}</strong>
          {f.nombre_receptor && f.rfc_receptor && <div className="subtexto mono">{f.rfc_receptor}</div>}
        </div>
      ),
    },
    { clave: "rfc_emisor", etiqueta: "RFC emisor", ancho: 124, valor: (f) => f.rfc_emisor || "" },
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
      valor: (f) => f.uuid_cfdi,
      render: (f) => <span className="mono" title={f.uuid_cfdi}>{f.uuid_cfdi.slice(0, 8)}…</span>,
    },
    {
      clave: "subtotal",
      etiqueta: "Subtotal",
      ancho: 110,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.subtotal ?? 0),
      valor: (f) => f.subtotal ?? "0.00",
      render: (f) => <span>{f.subtotal ?? "0.00"}</span>,
    },
    {
      clave: "iva",
      etiqueta: "IVA trasladado",
      ancho: 124,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.iva_trasladado ?? 0),
      valor: (f) => f.iva_trasladado ?? "0.00",
      render: (f) => <span title="IVA trasladado en el CFDI">{f.iva_trasladado ?? "0.00"}</span>,
    },
    {
      clave: "total",
      etiqueta: "Total",
      ancho: 120,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.total),
      valor: (f) => f.total,
      render: (f) => <span>{f.total}</span>,
    },
    { clave: "moneda", etiqueta: "Moneda", ancho: 86, opcionesFiltro: monedas, valor: (f) => f.moneda },
    {
      clave: "metodo_pago",
      etiqueta: "Método de pago",
      ancho: 118,
      alinear: "centro",
      opcionesFiltro: ["PUE", "PPD", "—"],
      ordenarValor: (f) => {
        const metodo = textoMetodoPago(f.metodo_pago);
        return metodo === "—" ? "" : metodo.toUpperCase();
      },
      filtrarValor: (f) => textoMetodoPago(f.metodo_pago),
      valor: (f) => textoMetodoPago(f.metodo_pago),
      render: (f) => {
        const metodo = textoMetodoPago(f.metodo_pago);
        return (
          <span title={metodo === "PUE" ? "Pago en una sola exhibición" : metodo === "PPD" ? "Pago en parcialidades o diferido" : undefined}>
            {metodo}
          </span>
        );
      },
    },
    {
      clave: "cuenta",
      etiqueta: "Cuenta (auditoría)",
      ancho: 168,
      envolver: true,
      filtrarValor: (f) => f.cuenta || "Sin asignar",
      valor: (f) => f.cuenta || "Sin asignar",
      render: (f) => (
        <span className={f.cuenta ? "mono" : "subtexto"} title={f.ajuste_clasificacion ? "Clasificación manual vigente" : undefined}>
          {f.cuenta || "Sin asignar"}
        </span>
      ),
    },
    {
      clave: "estatus_sat",
      etiqueta: "Estatus SAT",
      ancho: 158,
      opcionesFiltro: ["Vigente", "Cancelada", "No encontrada", "Sin consultar"],
      ordenarValor: (f) => etiquetaEstatusSat(f.estatus_sat_visible),
      filtrarValor: (f) =>
        `${etiquetaEstatusSat(f.estatus_sat_visible)} ${fechaHoraConsulta(f.sat_consultado_en)}`.trim(),
      valor: (f) => etiquetaEstatusSat(f.estatus_sat_visible),
      render: (f) => (
        <div className="estatus-sat-celda">
          <EtiquetaEstado
            valor={f.estatus_sat_visible || "sin_consultar"}
            tono={tonoEstatusSat(f.estatus_sat_visible)}
            etiqueta={etiquetaEstatusSat(f.estatus_sat_visible)}
          />
          <span className="subtexto">
            {f.sat_consultado_en ? `Consulta ${fechaHoraConsulta(f.sat_consultado_en)}` : "Sin consulta al SAT"}
          </span>
        </div>
      ),
    },
    {
      clave: "estado",
      etiqueta: "Estado",
      ancho: 126,
      filtrarValor: (f) => `${f.estado_auditoria} ${etiquetaEstadoFactura(f.estado_auditoria)}`,
      ordenarValor: (f) => f.estado_auditoria,
      valor: (f) => etiquetaEstadoFactura(f.estado_auditoria),
      render: (f) => <EtiquetaEstado valor={f.estado_auditoria} etiqueta={etiquetaEstadoFactura(f.estado_auditoria)} />,
    },
    {
      clave: "fuente",
      etiqueta: "Fuente",
      ancho: 116,
      opcionesFiltro: ["Automático", "Manual", "Revisión", "Sin auditoría"],
      filtrarValor: (f) => etiquetaFuente(f.fuente_estado),
      ordenarValor: (f) => etiquetaFuente(f.fuente_estado),
      valor: (f) => etiquetaFuente(f.fuente_estado),
      render: (f) => (
        <EtiquetaEstado
          valor={f.fuente_estado || "sin_auditoria"}
          tono={tonoFuente(f.fuente_estado)}
          etiqueta={etiquetaFuente(f.fuente_estado)}
          titulo={tituloManual(f) || (f.fuente_estado === "revision" ? f.regreso_revision?.aviso : undefined)}
        />
      ),
    },
    {
      clave: "verdad",
      etiqueta: "Fuente de verdad",
      ancho: 168,
      envolver: true,
      opcionesFiltro: ["Verificado", "Parcial", "Con contradicciones", "No verificable", "Sin verificar"],
      ordenarValor: (f) => etiquetaVerdad(f.verdad_veredicto),
      filtrarValor: (f) => etiquetaVerdad(f.verdad_veredicto),
      valor: (f) => etiquetaVerdad(f.verdad_veredicto),
      render: (f) => (
        <EtiquetaEstado
          valor={`VERDAD_${f.verdad_veredicto || "sin_verificar"}`}
          tono={tonoVerdad(f.verdad_veredicto)}
          etiqueta={etiquetaVerdad(f.verdad_veredicto)}
          titulo={f.verdad_calculado_en ? `Última verificación: ${fechaHoraConsulta(f.verdad_calculado_en)}` : "Sin expediente de Fuente de verdad guardado"}
        />
      ),
    },
    {
      clave: "bloqueos",
      etiqueta: "Bloqueos",
      ancho: 90,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.bloqueos_abiertos || 0),
      filtrarValor: (f) => String(f.bloqueos_abiertos || 0),
      valor: (f) => String(f.bloqueos_abiertos || 0),
      render: (f) =>
        (f.bloqueos_abiertos || 0) > 0 ? (
          <EtiquetaEstado
            valor="BLOQUEO"
            tono="peligro"
            etiqueta={`${f.bloqueos_abiertos} abierto(s)`}
            titulo={`${f.bloqueos_abiertos} bloqueo(s) abierto(s)`}
          />
        ) : (
          <EtiquetaEstado valor="OK" tono="ok" etiqueta="0" />
        ),
    },
    {
      clave: "hallazgos",
      etiqueta: "Hallazgos",
      ancho: 90,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.hallazgos || 0),
      filtrarValor: (f) => String(f.hallazgos || 0),
      valor: (f) => String(f.hallazgos || 0),
      render: (f) =>
        (f.hallazgos || 0) > 0 ? (
          <EtiquetaEstado valor="ALERTA" tono="alerta" etiqueta={String(f.hallazgos)} titulo={`${f.hallazgos} hallazgo(s)`} />
        ) : (
          "0"
        ),
    },
    {
      clave: "segunda_revision",
      etiqueta: "Segunda revisión",
      ancho: 176,
      envolver: true,
      opcionesFiltro: ["Sí", "No", "Pendiente", "Excluida"],
      ordenarValor: (f) => etiquetaSegundaRevision(f),
      filtrarValor: (f) =>
        `${etiquetaSegundaRevision(f)} ${f.segunda_revision_motivo || ""}`.trim(),
      valor: (f) => etiquetaSegundaRevision(f),
      render: (f) => (
        <div className="segunda-revision-celda">
          <EtiquetaEstado
            valor={`SEGUNDA_${f.segunda_revision_estado || "no"}`}
            tono={tonoSegundaRevision(f)}
            etiqueta={etiquetaSegundaRevision(f)}
            titulo={f.segunda_revision_motivo || undefined}
          />
          {f.segunda_revision_motivo && (
            <span className="subtexto">{f.segunda_revision_motivo}</span>
          )}
        </div>
      ),
    },
    {
      clave: "aviso",
      etiqueta: "Aviso",
      ancho: 190,
      envolver: true,
      filtrarValor: (f) => textoAviso(f),
      ordenarValor: (f) => textoAviso(f),
      valor: (f) => textoAviso(f),
      render: (f) => {
        if (f.regreso_revision) {
          return (
            <EtiquetaEstado
              valor="REVISION"
              tono="peligro"
              etiqueta="Regresó a revisión"
              titulo={f.regreso_revision.aviso || "Regresó a revisión por un bloqueo posterior"}
            />
          );
        }
        if (f.cambio_despues_ajuste) {
          const cambioBloquea =
            Number(f.bloqueos_nuevos_despues_ajuste || 0) > 0 || f.estado_auditoria === "EXCEPCION";
          return (
            <EtiquetaEstado
              valor="ALERTA"
              tono={cambioBloquea ? "peligro" : "alerta"}
              etiqueta="Cambio después del ajuste"
              titulo={f.aviso_cambio_ajuste || "Cambió después del ajuste manual"}
            />
          );
        }
        return <span className="subtexto">Sin aviso</span>;
      },
    },
  ];

  const pie: CeldaPie[] = [
    {
      contenido: <TotalesGrupos totales={totales} compacto />,
      colSpan: columnas.length,
    },
  ];

  const paginaActual = Math.min(paginas || 1, Math.floor(offset / LIMITE) + 1);
  const inicioMostrado = facturas.length === 0 ? 0 : offset + 1;
  const finMostrado = facturas.length === 0 ? 0 : offset + facturas.length;

  return (
    <section className="panel facturas-panel">
      <div className="filtros facturas-filtros">
        <div className="grupo-chips">
          {[
            ["", "Todas"],
            ["EXCEPCION", "Con excepción"],
            ["LISTO", "Listas"],
            ["SIN_AUDITORIA", "Sin auditar"],
          ].map(([valor, etiqueta]) => (
            <button
              key={valor}
              type="button"
              className={estado === valor ? "chip-filtro activo" : "chip-filtro"}
              onClick={() => cambiarEstado(valor)}
            >
              {etiqueta}
            </button>
          ))}
        </div>
        <form
          className="buscador"
          onSubmit={(evento: FormEvent) => {
            evento.preventDefault();
            setOffset(0);
            setTextoAplicado(texto);
          }}
        >
          <input
            value={texto}
            onChange={(evento) => setTexto(evento.target.value)}
            placeholder="Buscar por emisor, cliente, RFC o UUID"
            aria-label="Buscar facturas por emisor, cliente, RFC o UUID"
          />
          <button className="boton boton-secundario" type="submit">Buscar</button>
        </form>
        <label className="filtro-compacto">
          Mes
          <select value={mes} onChange={(evento) => { setOffset(0); setMes(evento.target.value); }}>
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
            value={anio}
            onChange={(evento) => { setOffset(0); setAnio(evento.target.value); }}
          />
        </label>
        <label className="check-filtro">
          <input type="checkbox" checked={conBloqueos} onChange={(evento) => { setOffset(0); setConBloqueos(evento.target.checked); }} />
          Sólo con bloqueos
        </label>
        <label className="check-filtro">
          <input type="checkbox" checked={conHallazgos} onChange={(evento) => { setOffset(0); setConHallazgos(evento.target.checked); }} />
          Sólo con hallazgos
        </label>
        {hayFiltros && (
          <button type="button" className="boton boton-secundario boton-pequeno" onClick={limpiarFiltros}>
            Limpiar filtros
          </button>
        )}
      </div>

      {error && (
        <div className="aviso aviso-error espacio-arriba" role="alert">
          {error}{" "}
          <button type="button" className="boton boton-secundario" onClick={() => setReintento((valor) => valor + 1)}>
            Reintentar
          </button>
        </div>
      )}
      {mensajeExportacion && (
        <div className={`aviso ${mensajeExportacionTipo === "error" ? "aviso-error" : "aviso-info"} espacio-arriba`} role="status">
          {mensajeExportacion}
        </div>
      )}

      <div className="hoja-resumen-totales" role="status" aria-live="polite">
        <div className="totales-resumen-linea">
          <span><strong>Mostrando:</strong> {inicioMostrado}–{finMostrado} de {total}</span>
          <EtiquetaEstado valor="LISTO" etiqueta={`Listas ${listas}`} />
          <EtiquetaEstado valor="EXCEPCION" etiqueta={`Excepción ${excepciones}`} />
          <EtiquetaEstado valor="SIN_AUDITORIA" etiqueta={`Sin auditar ${sinAuditar}`} />
          {(totales?.bloqueos_abiertos ?? 0) > 0 && (
            <EtiquetaEstado valor="BLOQUEO" etiqueta={`Bloqueos abiertos ${totales?.bloqueos_abiertos}`} />
          )}
          <span><strong>Hallazgos:</strong> {totales?.hallazgos ?? 0}</span>
          <span>
            <strong>Segunda revisión:</strong> Sí {totales?.por_segunda_revision?.si ?? 0} · No{" "}
            {totales?.por_segunda_revision?.no ?? 0} · Pendiente {totales?.por_segunda_revision?.pendiente ?? 0} · Excluida{" "}
            {totales?.por_segunda_revision?.excluida ?? 0}
          </span>
          {cargando && <span className="hoja-cargando">Actualizando…</span>}
        </div>
        <TotalesGrupos totales={totales} />
      </div>

      <div className="facturas-integradas">
        <ExcepcionesPanel
          servidor={servidor}
          token={token}
          rol={rol}
          recarga={recarga}
          alAbrirFactura={alAbrirDetalle}
          alActualizar={alActualizar}
        />
        <FuenteVerdadPeriodo
          servidor={servidor}
          token={token}
          rol={rol}
          recarga={recarga}
          alActualizar={alActualizar}
          anio={anio}
          mes={mes}
          filtroVerdad={filtrosColumna.verdad || ""}
          alElegirVerdad={(etiqueta) => {
            setOffset(0);
            setFiltrosColumna((actuales) => ({
              ...actuales,
              verdad: actuales.verdad === etiqueta ? "" : etiqueta,
            }));
          }}
        />
      </div>

      <HojaCalculo
        titulo="Facturas del periodo"
        descripcion="Haz clic en un encabezado para ordenar por esa columna; usa la fila de filtros para acotar. Clic en una fila abre el detalle de la factura."
        columnas={columnas}
        filas={facturas as unknown as FilaHoja[]}
        filaClave={(fila) => String(fila.uuid_cfdi)}
        ordenExterno={orden}
        alCambiarOrden={(nuevo) => {
          setOffset(0);
          setOrden(nuevo);
        }}
        filtrosExternos={filtrosColumna}
        alCambiarFiltroColumna={(clave, valor) => {
          setOffset(0);
          setFiltrosColumna((actuales) => ({ ...actuales, [clave]: valor }));
        }}
        numeracionInicio={offset}
        textoDimensiones={`${facturas.length === 0 ? "0" : `${inicioMostrado}–${finMostrado}`} de ${total} factura(s) · ${columnas.length} columna(s)`}
        buscador={false}
        pie={pie}
        alturaMaxima={520}
        congelarPrimeraColumna
        clavesMovil={["fecha", "emisor", "total", "estado", "bloqueos", "aviso"]}
        puedeCopiar={puedeExportar}
        alCopiarHoja={async (filas, columnas) => {
          await registrarCopiaHoja(servidor, token, {
            hoja: "facturas",
            periodo: periodoHoja(anio, mes),
            filas,
            columnas,
          });
        }}
        puedeExportar={puedeExportar}
        exportando={exportando}
        alExportar={() => void exportarExcel()}
        textoVacio={
          (filtrosColumna.verdad || "").trim()
            ? `No hay facturas con Fuente de verdad «${filtrosColumna.verdad.trim()}» en este filtro.`
            : "No hay facturas con este filtro."
        }
        alAbrirFila={(fila) => alAbrirDetalle(String(fila.uuid_cfdi))}
      />

      {cargando && facturas.length === 0 && !error && (
        <div className="vacio">
          <strong>Consultando las facturas de este filtro.</strong>
        </div>
      )}

      <div className="paginacion-hoja">
        <button
          type="button"
          className="boton boton-secundario boton-pequeno"
          disabled={offset <= 0 || cargando}
          onClick={() => setOffset(Math.max(0, offset - LIMITE))}
        >
          Anterior
        </button>
        <span className="subtexto">
          Página {paginaActual} de {paginas || 1} · {total} factura(s)
        </span>
        <button
          type="button"
          className="boton boton-secundario boton-pequeno"
          disabled={offset + LIMITE >= total || cargando}
          onClick={() => setOffset(offset + LIMITE)}
        >
          Siguiente
        </button>
      </div>
    </section>
  );
}
