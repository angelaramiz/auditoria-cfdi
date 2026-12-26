import { useEffect, useState } from "react";
import { pedir, registrarDescargaCsvBanco } from "./api";
import { dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type PeriodoBanco = {
  anio: number;
  mes: number;
  desde: string;
  hasta: string;
  empresa_rfc?: string;
  empresa_nombre?: string;
};

type MovimientoBanco = {
  id: string;
  cuenta_id?: string;
  banco: string;
  cuenta: string;
  cuenta_nombre?: string;
  fecha: string;
  fecha_valor?: string | null;
  tipo: string;
  importe: string;
  moneda: string;
  descripcion?: string;
  referencia?: string;
  saldo?: string | null;
};

type ObjetivoBanco = {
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
  facturas?: Array<{ factura_uuid?: string; num_parcialidad?: number | string; imp_pagado?: string }>;
};

type EnContabilidad = {
  uuid?: string;
  estado?: string;
  etiqueta?: string;
  detalle?: string;
  total_contabilidad?: string | null;
  moneda_contabilidad?: string | null;
};

type EnlaceBanco = {
  id: string;
  tipo_objetivo: string;
  origen?: string;
  importe_objetivo?: string;
  diferencia?: string;
  conciliado_en?: string;
  objetivo?: ObjetivoBanco | null;
  en_contabilidad?: EnContabilidad | null;
};

type ConciliadoBanco = {
  movimiento: MovimientoBanco;
  conciliacion?: EnlaceBanco | null;
  conciliaciones?: EnlaceBanco[];
  reparto?: boolean;
};

type RepartoObjetivo = {
  tipo_objetivo?: string;
  objetivo_uuid?: string;
  importe?: string;
  fecha?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
};

type RepartoSugerido = {
  importe_total?: string;
  moneda?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  objetivos?: RepartoObjetivo[];
};

type SugerenciaBanco = {
  tipo_objetivo?: string;
  objetivo_uuid?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  fecha?: string;
  importe?: string;
  moneda?: string;
  coincide_importe?: boolean;
  motivos?: string[];
};

type SinConciliarBanco = {
  movimiento: MovimientoBanco;
  sugerencias?: SugerenciaBanco[];
  repartos_sugeridos?: RepartoSugerido[];
};

type DocumentoSinRespaldo = {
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
  movimientos_parecidos?: Array<{
    movimiento_id?: string;
    fecha?: string;
    tipo?: string;
    importe?: string;
    moneda?: string;
    banco?: string;
    cuenta?: string;
    cuenta_nombre?: string;
    descripcion?: string;
  }>;
};

type ExtractoBanco = {
  id: string;
  cuenta_id?: string;
  archivo?: string;
  moneda?: string;
  periodo_desde?: string;
  periodo_hasta?: string;
  saldo_inicial?: string | null;
  saldo_final?: string | null;
  total_abonos?: string;
  total_cargos?: string;
  cuadre_saldo?: null | { verificable?: boolean; cuadra?: boolean | null; motivo?: string };
  importado_en?: string;
  banco?: string;
  cuenta?: string;
  cuenta_nombre?: string;
};

type ResumenMoneda = {
  abonos: { count: number; importe: string };
  cargos: { count: number; importe: string };
  conciliados: number;
  sin_conciliar: number;
  conciliados_importe: string;
  sin_conciliar_importe: string;
  diferencia_absoluta: string;
  conciliado_al_centavo: boolean;
};

type ReporteBanco = {
  periodo: PeriodoBanco;
  cuentas: Array<{ id: string; banco: string; nombre?: string; cuenta: string; moneda: string }>;
  resumen: {
    movimientos: number;
    conciliados: number;
    sin_conciliar: number;
    por_moneda: Record<string, ResumenMoneda>;
  };
  conciliados: ConciliadoBanco[];
  sin_conciliar: SinConciliarBanco[];
  rep_sin_respaldo: DocumentoSinRespaldo[];
  facturas_pue_sin_respaldo: DocumentoSinRespaldo[];
  nota_facturas_pue?: string;
  estados: ExtractoBanco[];
  estados_con_diferencia_saldo: string[];
};

type RespuestaBanco = {
  disponible: boolean;
  servicio?: string;
  version?: number;
  empresa?: { rfc?: string; nombre?: string };
  periodo?: { anio?: number; mes?: number; desde?: string; hasta?: string };
  generado_en?: string;
  consultado_en?: string;
  se_concilia_en?: string;
  texto_fijo?: string;
  mes_cerrado?: boolean;
  aviso_cierre?: string | null;
  motivo?: string;
  detail?: string;
  reporte?: ReporteBanco;
};

export type FilaDetalleBanco = {
  clave: string;
  grupo: "conciliado" | "sin_conciliar";
  fecha: string;
  tipo: string;
  estado: string;
  banco: string;
  cuenta: string;
  descripcion: string;
  referencia: string;
  importe: string;
  moneda: string;
  documento: string;
  uuid_doc: string;
  contraparte: string;
  fecha_doc: string;
  importe_doc: string;
  diferencia: string;
  en_contabilidad_estado: string;
  en_contabilidad_etiqueta: string;
  en_contabilidad_detalle: string;
  sugerencias: string;
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

const MAX_FILAS_VISIBLES = 300;

function tipoDocumento(tipo?: string): string {
  if (tipo === "factura") return "Factura";
  if (tipo === "rep") return "REP";
  return tipo || "Documento";
}

function textoMovimientoTipo(tipo?: string): string {
  if (tipo === "abono") return "Abono (cobro)";
  if (tipo === "cargo") return "Cargo (pago)";
  return tipo || "Movimiento";
}

function construirFilas(reporte: ReporteBanco): FilaDetalleBanco[] {
  const filas: FilaDetalleBanco[] = [];
  for (const item of reporte.conciliados) {
    const m = item.movimiento;
    const enlaces = item.conciliaciones?.length
      ? item.conciliaciones
      : item.conciliacion
        ? [item.conciliacion]
        : [];
    const reparto = enlaces.length > 1 || Boolean(item.reparto);
    const estado = reparto ? `Conciliado (reparto 1:${enlaces.length})` : "Conciliado";
    const base = {
      clave: `c-${m.id}`,
      grupo: "conciliado" as const,
      fecha: m.fecha || "",
      tipo: textoMovimientoTipo(m.tipo),
      estado,
      banco: m.banco || "",
      cuenta: m.cuenta || "",
      descripcion: m.descripcion || "",
      referencia: m.referencia || "",
      importe: m.importe || "",
      moneda: m.moneda || "",
      sugerencias: "",
    };
    if (enlaces.length === 0) {
      filas.push({
        ...base,
        clave: `c-${m.id}-sin-enlace`,
        documento: "Sin enlace visible",
        uuid_doc: "",
        contraparte: "",
        fecha_doc: "",
        importe_doc: "",
        diferencia: "",
        en_contabilidad_estado: "no_aplica",
        en_contabilidad_etiqueta: "—",
        en_contabilidad_detalle: "",
      });
      continue;
    }
    enlaces.forEach((enlace, indice) => {
      const objetivo: ObjetivoBanco = enlace.objetivo || {};
      let etiqueta = "—";
      let estadoCont = "no_aplica";
      let detalleCont = "";
      if (enlace.tipo_objetivo === "factura") {
        etiqueta = enlace.en_contabilidad?.etiqueta || "Sin revisar";
        estadoCont = enlace.en_contabilidad?.estado || "sin_dato";
        detalleCont = enlace.en_contabilidad?.detalle || "";
      } else if (enlace.tipo_objetivo === "rep") {
        etiqueta = "No aplica (REP)";
        detalleCont = "El estado en Contabilidad se revisa por factura enlazada; este enlace corresponde a un complemento de pago.";
      }
      filas.push({
        ...base,
        clave: `c-${m.id}-${enlace.id || indice}`,
        documento: tipoDocumento(enlace.tipo_objetivo),
        uuid_doc: objetivo.uuid || "",
        contraparte: [objetivo.contraparte_nombre, objetivo.contraparte_rfc].filter(Boolean).join(" · "),
        fecha_doc: objetivo.fecha || "",
        importe_doc: enlace.importe_objetivo || objetivo.importe || "",
        diferencia: enlace.diferencia || "",
        en_contabilidad_estado: estadoCont,
        en_contabilidad_etiqueta: etiqueta,
        en_contabilidad_detalle: detalleCont,
      });
    });
  }
  for (const item of reporte.sin_conciliar) {
    const m = item.movimiento;
    const sugerencias: string[] = [];
    for (const rep of item.repartos_sugeridos || []) {
      const objetivos = (rep.objetivos || [])
        .map((o) => `${tipoDocumento(o.tipo_objetivo)} ${(o.objetivo_uuid || "").slice(0, 8)}. por ${o.importe || ""}`)
        .join(" + ");
      sugerencias.push(
        `Reparto: ${objetivos} = ${rep.importe_total || ""} ${rep.moneda || ""} · ${rep.contraparte_nombre || rep.contraparte_rfc || "sin contraparte"}`,
      );
    }
    for (const s of item.sugerencias || []) {
      sugerencias.push(
        `${tipoDocumento(s.tipo_objetivo)} ${s.importe || ""} ${s.moneda || ""} · ${s.contraparte_nombre || s.contraparte_rfc || "sin contraparte"} · fecha ${s.fecha || "-"} · ${s.coincide_importe ? "coincide importe" : "importe distinto"} · ${(s.motivos || []).join("; ")}`,
      );
    }
    filas.push({
      clave: `s-${m.id}`,
      grupo: "sin_conciliar",
      fecha: m.fecha || "",
      tipo: textoMovimientoTipo(m.tipo),
      estado: "Sin conciliar",
      banco: m.banco || "",
      cuenta: m.cuenta || "",
      descripcion: m.descripcion || "",
      referencia: m.referencia || "",
      importe: m.importe || "",
      moneda: m.moneda || "",
      documento: "—",
      uuid_doc: "",
      contraparte: "",
      fecha_doc: "",
      importe_doc: "",
      diferencia: "",
      en_contabilidad_estado: "no_aplica",
      en_contabilidad_etiqueta: "—",
      en_contabilidad_detalle: "",
      sugerencias: sugerencias.length ? sugerencias.join(" | ") : "Sin sugerencias exactas",
    });
  }
  filas.sort(
    (a, b) =>
      a.fecha.localeCompare(b.fecha) ||
      a.banco.localeCompare(b.banco) ||
      a.descripcion.localeCompare(b.descripcion) ||
      a.clave.localeCompare(b.clave),
  );
  return filas;
}

function celdaCsv(valor: string | number | null | undefined, numerico = false): string {
  let texto = String(valor ?? "").replace(/\r\n|\r|\n/g, " ");
  if (/^[\t\r ]*[=+\-@\t]/.test(texto) && !(numerico && /^-?\d+(\.\d+)?$/.test(texto))) {
    texto = "'" + texto;
  }
  return `"${texto.replace(/"/g, '""')}"`;
}

export function construirCsvBanco(filas: FilaDetalleBanco[]): string {
  const encabezados = [
    "Fecha", "Tipo", "Estado", "Banco", "Cuenta", "Descripcion", "Referencia",
    "Importe", "Moneda", "Documento", "UUID documento", "Contraparte",
    "Fecha documento", "Importe documento", "Diferencia", "En Contabilidad",
    "Detalle En Contabilidad", "Sugerencias",
  ];
  const lineas = [encabezados.map((h) => celdaCsv(h)).join(",")];
  for (const f of filas) {
    const celdas = [
      celdaCsv(f.fecha), celdaCsv(f.tipo), celdaCsv(f.estado), celdaCsv(f.banco),
      celdaCsv(f.cuenta), celdaCsv(f.descripcion), celdaCsv(f.referencia),
      celdaCsv(f.importe, true), celdaCsv(f.moneda), celdaCsv(f.documento),
      celdaCsv(f.uuid_doc), celdaCsv(f.contraparte), celdaCsv(f.fecha_doc),
      celdaCsv(f.importe_doc, true), celdaCsv(f.diferencia, true),
      celdaCsv(f.en_contabilidad_etiqueta), celdaCsv(f.en_contabilidad_detalle),
      celdaCsv(f.sugerencias),
    ];
    lineas.push(celdas.join(","));
  }
  return lineas.join("\r\n");
}

function claseEnContabilidad(estado: string): string {
  if (estado === "coincide") return "chip chip-ok";
  if (estado === "cancelada") return "chip chip-bad";
  if (estado === "no_existe" || estado === "importe_distinto" || estado === "sin_dato") return "chip chip-warn";
  return "chip chip-muted";
}

function claseCuadre(estado: ExtractoBanco): { texto: string; clase: string } {
  const cuadre = estado.cuadre_saldo;
  if (!cuadre || cuadre.cuadra === null || cuadre.cuadra === undefined) {
    return { texto: "Sin verificar", clase: "chip chip-muted" };
  }
  if (cuadre.cuadra === false) return { texto: "Diferencia de saldo", clase: "chip chip-bad" };
  return { texto: "Cuadra", clase: "chip chip-ok" };
}

export default function BancoContabilidadVista({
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
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [datos, setDatos] = useState<RespuestaBanco | null>(null);
  const [noDisponible, setNoDisponible] = useState("");
  const [cargando, setCargando] = useState(false);
  const [buscar, setBuscar] = useState("");
  const [estadoFiltro, setEstadoFiltro] = useState<"todos" | "conciliado" | "sin_conciliar">("todos");
  const [monedaFiltro, setMonedaFiltro] = useState("todas");
  const [descargandoCsv, setDescargandoCsv] = useState(false);
  const [errorCsv, setErrorCsv] = useState("");
  const puedeExportar = ["administrador", "fiscalista", "auditor"].includes(rol);

  useEffect(() => {
    let activo = true;
    setCargando(true);
    setDatos(null);
    setNoDisponible("");
    pedir<RespuestaBanco>(servidor, token, `/api/v1/contabilidad/banco/conciliacion?anio=${anio}&mes=${mes}`)
      .then((respuesta) => {
        if (!activo) return;
        if (respuesta.disponible === false || !respuesta.reporte) {
          setNoDisponible(respuesta.motivo || respuesta.detail || "Auditoría no devolvió la conciliación bancaria.");
          return;
        }
        setDatos(respuesta);
      })
      .catch((error) => {
        if (!activo) return;
        setNoDisponible(mensajeDe(error));
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga]);

  function cambiarPeriodo(nuevoAnio: number, nuevoMes: number) {
    if (nuevoAnio === anio && nuevoMes === mes) return;
    setDatos(null);
    setNoDisponible("");
    setErrorCsv("");
    setBuscar("");
    setEstadoFiltro("todos");
    setMonedaFiltro("todas");
    setAnio(nuevoAnio);
    setMes(nuevoMes);
  }

  const reporte = datos && datos.disponible && datos.reporte ? datos.reporte : null;
  const filasDetalle = reporte ? construirFilas(reporte) : [];
  const monedas = Array.from(new Set(filasDetalle.map((f) => f.moneda).filter(Boolean))).sort();
  const textoBusqueda = buscar.trim().toLowerCase();
  const filasFiltradas = filasDetalle.filter((fila) => {
    if (estadoFiltro === "conciliado" && fila.grupo !== "conciliado") return false;
    if (estadoFiltro === "sin_conciliar" && fila.grupo !== "sin_conciliar") return false;
    if (monedaFiltro !== "todas" && fila.moneda !== monedaFiltro) return false;
    if (!textoBusqueda) return true;
    const texto = [
      fila.fecha, fila.tipo, fila.estado, fila.banco, fila.cuenta, fila.descripcion,
      fila.referencia, fila.importe, fila.moneda, fila.documento, fila.uuid_doc,
      fila.contraparte, fila.importe_doc, fila.en_contabilidad_etiqueta,
      fila.en_contabilidad_detalle, fila.sugerencias,
    ].join(" ").toLowerCase();
    return texto.includes(textoBusqueda);
  });
  const filasVisibles = filasFiltradas.slice(0, MAX_FILAS_VISIBLES);
  const sinEstados = reporte ? reporte.estados.length === 0 : false;
  const docsSinRespaldo = reporte
    ? [...reporte.facturas_pue_sin_respaldo, ...reporte.rep_sin_respaldo].length
    : 0;
  const estadoGeneral = sinEstados
    ? "Sin estados cargados"
    : reporte && reporte.resumen.movimientos === 0
      ? "Sin movimientos en el mes"
      : reporte && reporte.resumen.sin_conciliar > 0
        ? "Pendiente de conciliar"
        : "Todo conciliado";

  async function descargarCsv() {
    if (!puedeExportar || descargandoCsv) return;
    setDescargandoCsv(true);
    setErrorCsv("");
    try {
      await registrarDescargaCsvBanco(servidor, token, {
        anio,
        mes,
        filas: filasFiltradas.length,
        columnas: 18,
        estado: estadoFiltro,
        moneda: monedaFiltro,
        con_busqueda: buscar.trim() !== "",
      });
      const csv = construirCsvBanco(filasFiltradas);
      const blob = new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const enlace = document.createElement("a");
      enlace.href = url;
      enlace.download = `conciliacion_banco_${anio}_${dosDigitos(mes)}.csv`;
      document.body.appendChild(enlace);
      enlace.click();
      enlace.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setErrorCsv(`No se pudo descargar el CSV: ${mensajeDe(error)}`);
    } finally {
      setDescargandoCsv(false);
    }
  }

  return (
    <div className="banco-contabilidad">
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
              <input
                type="number"
                min={2000}
                max={2100}
                value={anio}
                onChange={(e) => cambiarPeriodo(Number(e.target.value), mes)}
              />
            </label>
          </div>
          <div className="acciones-fila">
            <span className="chip chip-ok">Se concilia en Auditoría</span>
            <span className="chip chip-muted">Solo lectura</span>
          </div>
        </div>
        {noDisponible && (
          <div className="aviso aviso-error" role="alert">
            <strong>No disponible</strong>
            <div>{noDisponible}</div>
            <div className="subtexto">No se muestran ceros ni listas vacías como si el mes estuviera conciliado.</div>
          </div>
        )}
        {cargando && !datos && !noDisponible && (
          <div className="vacio"><strong>Cargando conciliación bancaria desde Auditoría.</strong></div>
        )}
        {datos && datos.disponible && reporte && (
          <>
            {datos.mes_cerrado && (
              <div className="aviso aviso-warn espacio-arriba" role="status">
                <strong>Mes cerrado en Contabilidad</strong>
                <div>{datos.aviso_cierre || "El banco es información actual de Auditoría y no forma parte de la foto ni del hash del cierre."}</div>
              </div>
            )}
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(reporte.periodo.mes)}/{reporte.periodo.anio} ({reporte.periodo.desde} a {reporte.periodo.hasta}) ·
              empresa {reporte.periodo.empresa_rfc || datos.empresa?.rfc || "-"}
              {reporte.periodo.empresa_nombre ? ` (${reporte.periodo.empresa_nombre})` : ""}.
              Datos generados en Auditoría: {datos.generado_en || "-"} · consultados: {datos.consultado_en || "-"}.
            </p>
            <p className="nota">
              Esta pantalla es de solo lectura: <strong>Se concilia en Auditoría.</strong> Desde Contabilidad no se concilia,
              no se reparte y no se quita ningún enlace. El mes cerrado conserva su foto; el banco es información actual y no forma parte de ella.
            </p>
            <div className="resumen-factura">
              <div><span>Movimientos del mes</span><strong>{reporte.resumen.movimientos}</strong></div>
              <div><span>Conciliados</span><strong>{reporte.resumen.conciliados}</strong></div>
              <div><span>Sin conciliar</span><strong>{reporte.resumen.sin_conciliar}</strong></div>
              <div><span>Documentos sin respaldo</span><strong>{docsSinRespaldo}</strong></div>
              <div><span>Estados cargados</span><strong>{reporte.estados.length}</strong></div>
              <div><span>Estados con diferencia de saldo</span><strong>{reporte.estados_con_diferencia_saldo.length}</strong></div>
            </div>
            <div className="acciones-fila espacio-arriba">
              <span className={sinEstados ? "chip chip-warn" : reporte.resumen.sin_conciliar > 0 ? "chip chip-warn" : "chip chip-ok"}>
                {estadoGeneral}
              </span>
              <span className="chip chip-muted">{reporte.cuentas.length} cuenta(s)</span>
            </div>
            {sinEstados && (
              <div className="vacio">
                <strong>Sin estados cargados.</strong>
                <span>No hay estados de cuenta cargados para este mes en Auditoría; no significa que todo esté conciliado.</span>
              </div>
            )}
          </>
        )}
      </section>

      {reporte && (
        <>
          <section className="panel separado">
            <div className="filtros">
              <h3 className="subtitulo">Resumen por moneda</h3>
            </div>
            {Object.keys(reporte.resumen.por_moneda).length === 0 ? (
              <div className="vacio"><strong>Sin movimientos por moneda en el periodo.</strong><span>No hay movimientos bancarios en el mes.</span></div>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Moneda</th>
                      <th className="der">Abonos</th>
                      <th className="der">Cargos</th>
                      <th className="der">Conciliados</th>
                      <th className="der">Sin conciliar</th>
                      <th className="der">Diferencia</th>
                      <th>Al centavo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(reporte.resumen.por_moneda).map(([moneda, resumen]) => (
                      <tr key={moneda}>
                        <td><strong>{moneda}</strong></td>
                        <td className="der">{resumen.abonos.count} · {resumen.abonos.importe}</td>
                        <td className="der">{resumen.cargos.count} · {resumen.cargos.importe}</td>
                        <td className="der">{resumen.conciliados} · {resumen.conciliados_importe}</td>
                        <td className="der">{resumen.sin_conciliar} · {resumen.sin_conciliar_importe}</td>
                        <td className="der">{resumen.diferencia_absoluta}</td>
                        <td>
                          <span className={resumen.conciliado_al_centavo ? "chip chip-ok" : "chip chip-warn"}>
                            {resumen.conciliado_al_centavo ? "Sí" : "No"}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel separado">
            <div className="filtros">
              <h3 className="subtitulo">Movimientos conciliados y sin conciliar</h3>
            </div>
            <div className="filtros">
              <div className="fila-tres filtro-periodo">
                <label>
                  Buscar
                  <input
                    value={buscar}
                    onChange={(e) => setBuscar(e.target.value)}
                    placeholder="Descripción, referencia, UUID, contraparte o cuenta"
                  />
                </label>
                <label>
                  Estado
                  <select value={estadoFiltro} onChange={(e) => setEstadoFiltro(e.target.value as "todos" | "conciliado" | "sin_conciliar")}>
                    <option value="todos">Todos</option>
                    <option value="conciliado">Conciliados</option>
                    <option value="sin_conciliar">Sin conciliar</option>
                  </select>
                </label>
                <label>
                  Moneda
                  <select value={monedaFiltro} onChange={(e) => setMonedaFiltro(e.target.value)}>
                    <option value="todas">Todas</option>
                    {monedas.map((moneda) => (
                      <option key={moneda} value={moneda}>{moneda}</option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="acciones-fila">
                <span className="chip chip-muted">{filasFiltradas.length} de {filasDetalle.length} movimiento(s)</span>
                <button
                  type="button"
                  className="boton boton-secundario"
                  onClick={() => void descargarCsv()}
                  disabled={!puedeExportar || descargandoCsv}
                  title={
                    puedeExportar
                      ? "Descarga las filas filtradas en CSV; la descarga queda registrada en bitácora"
                      : "Solo administrador, fiscalista o auditor pueden descargar el CSV de Banco"
                  }
                >
                  {descargandoCsv ? "Descargando…" : "Descargar CSV"}
                </button>
              </div>
            </div>
            {errorCsv && (
              <div className="aviso aviso-error" role="alert">{errorCsv}</div>
            )}
            {filasFiltradas.length === 0 ? (
              <div className="vacio">
                <strong>Sin movimientos que coincidan con los filtros.</strong>
                <span>Cambia la búsqueda, el estado o la moneda.</span>
              </div>
            ) : (
              <>
                <div className="tabla-envoltura">
                  <table className="tabla tabla-compacta tabla-detalle-banco">
                    <thead>
                      <tr>
                        <th>Fecha</th>
                        <th>Tipo / estado</th>
                        <th className="der">Importe</th>
                        <th>Moneda</th>
                        <th>Banco / cuenta</th>
                        <th>Descripción / referencia</th>
                        <th>Documento / UUID</th>
                        <th>Contraparte</th>
                        <th className="der">Importe doc.</th>
                        <th className="der">Diferencia</th>
                        <th>En Contabilidad</th>
                        <th>Sugerencias</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filasVisibles.map((fila) => (
                        <tr key={fila.clave}>
                          <td>{fila.fecha || "—"}</td>
                          <td>
                            <div>{fila.tipo}</div>
                            <span className={fila.grupo === "conciliado" ? "chip chip-ok" : "chip chip-warn"}>{fila.estado}</span>
                          </td>
                          <td className="der">{fila.importe}</td>
                          <td>{fila.moneda}</td>
                          <td>
                            <div>{fila.banco}</div>
                            <div className="subtexto mono">{fila.cuenta || "—"}</div>
                          </td>
                          <td>
                            <div>{fila.descripcion || "—"}</div>
                            <div className="subtexto">{fila.referencia || "—"}</div>
                          </td>
                          <td>
                            <div>{fila.documento}</div>
                            {fila.uuid_doc && <div className="subtexto mono">{fila.uuid_doc}</div>}
                            {fila.contraparte && <div className="subtexto">{fila.contraparte}</div>}
                            {fila.importe_doc && <div className="subtexto">Doc. {fila.importe_doc} · {fila.fecha_doc || "sin fecha"}</div>}
                          </td>
                          <td>{fila.contraparte || "—"}</td>
                          <td className="der">{fila.importe_doc || "—"}</td>
                          <td className="der">{fila.diferencia || "—"}</td>
                          <td>
                            {fila.grupo === "conciliado" && fila.documento === "Factura" ? (
                              <>
                                <span className={`${claseEnContabilidad(fila.en_contabilidad_estado)} chip-en-contabilidad`}>
                                  {fila.en_contabilidad_etiqueta}
                                </span>
                                {fila.en_contabilidad_detalle && <div className="subtexto">{fila.en_contabilidad_detalle}</div>}
                              </>
                            ) : fila.documento === "REP" ? (
                              <span className="chip chip-muted" title={fila.en_contabilidad_detalle}>No aplica (REP)</span>
                            ) : (
                              <span className="chip chip-muted">—</span>
                            )}
                          </td>
                          <td>{fila.sugerencias || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {filasFiltradas.length > filasVisibles.length && (
                  <p className="nota espacio-arriba">
                    Mostrando {filasVisibles.length} de {filasFiltradas.length} movimiento(s); el CSV incluye todos los filtrados.
                  </p>
                )}
              </>
            )}
          </section>

          <section className="panel separado">
            <div className="filtros">
              <h3 className="subtitulo">Documentos sin respaldo bancario</h3>
            </div>
            <h4>Facturas PUE sin respaldo ({reporte.facturas_pue_sin_respaldo.length})</h4>
            {reporte.facturas_pue_sin_respaldo.length === 0 ? (
              <div className="vacio"><strong>Sin facturas PUE sin respaldo en el periodo.</strong></div>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Fecha</th><th>UUID</th><th>Dirección</th><th>Contraparte</th>
                      <th className="der">Importe</th><th>Moneda</th><th>Movimientos parecidos</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reporte.facturas_pue_sin_respaldo.map((doc, i) => (
                      <tr key={`pue-${doc.uuid || i}`}>
                        <td>{doc.fecha || "—"}</td>
                        <td className="mono">{doc.uuid || "—"}</td>
                        <td>{doc.direccion || "—"}</td>
                        <td>{[doc.contraparte_nombre, doc.contraparte_rfc].filter(Boolean).join(" · ") || "—"}</td>
                        <td className="der">{doc.importe || "—"}</td>
                        <td>{doc.moneda || "—"}</td>
                        <td>
                          {(doc.movimientos_parecidos || []).length === 0 ? "—" : (doc.movimientos_parecidos || []).map((m) => (
                            <div key={`${m.movimiento_id || m.fecha}-${m.importe}`}>
                              {m.fecha} · {m.banco} {m.cuenta} · {m.importe} {m.moneda} · {m.descripcion || "sin descripción"}
                            </div>
                          ))}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {reporte.nota_facturas_pue && <p className="nota espacio-arriba">{reporte.nota_facturas_pue}</p>}
            <h4 className="espacio-arriba">REP sin respaldo ({reporte.rep_sin_respaldo.length})</h4>
            {reporte.rep_sin_respaldo.length === 0 ? (
              <div className="vacio"><strong>Sin REP sin respaldo en el periodo.</strong></div>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Fecha</th><th>UUID REP</th><th>Dirección</th><th>Contraparte</th>
                      <th className="der">Importe</th><th>Moneda</th><th>Forma de pago</th><th>Movimientos parecidos</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reporte.rep_sin_respaldo.map((doc, i) => (
                      <tr key={`rep-${doc.uuid || i}`}>
                        <td>{doc.fecha || "—"}</td>
                        <td className="mono">{doc.uuid || "—"}</td>
                        <td>{doc.direccion || "—"}</td>
                        <td>{[doc.contraparte_nombre, doc.contraparte_rfc].filter(Boolean).join(" · ") || "—"}</td>
                        <td className="der">{doc.importe || "—"}</td>
                        <td>{doc.moneda || "—"}</td>
                        <td>{doc.forma_pago || "—"}</td>
                        <td>
                          {(doc.movimientos_parecidos || []).length === 0 ? "—" : (doc.movimientos_parecidos || []).map((m) => (
                            <div key={`${m.movimiento_id || m.fecha}-${m.importe}`}>
                              {m.fecha} · {m.banco} {m.cuenta} · {m.importe} {m.moneda} · {m.descripcion || "sin descripción"}
                            </div>
                          ))}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel separado">
            <div className="filtros">
              <h3 className="subtitulo">Estados de cuenta y diferencia de saldo</h3>
            </div>
            {reporte.estados_con_diferencia_saldo.length > 0 && (
              <div className="aviso aviso-warn" role="status">
                <strong>Estados con diferencia de saldo</strong>
                <div>{reporte.estados_con_diferencia_saldo.length} estado(s) de cuenta no cuadran su saldo; revisa la diferencia en la tabla.</div>
              </div>
            )}
            {reporte.estados.length === 0 ? (
              <div className="vacio">
                <strong>No hay estados de cuenta cargados en el periodo.</strong>
                <span>No hay extractos bancarios cargados para este mes en Auditoría.</span>
              </div>
            ) : (
              <div className="tabla-envoltura espacio-arriba">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Archivo</th><th>Banco / cuenta</th><th>Moneda</th><th>Periodo</th>
                      <th className="der">Saldo inicial</th><th className="der">Saldo final</th>
                      <th className="der">Abonos</th><th className="der">Cargos</th><th>Cuadre de saldo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reporte.estados.map((estado) => {
                      const cuadre = claseCuadre(estado);
                      const conDiferencia = reporte.estados_con_diferencia_saldo.includes(estado.id);
                      return (
                        <tr key={estado.id}>
                          <td>{estado.archivo || "—"}</td>
                          <td>{estado.banco || "—"} · <span className="mono">{estado.cuenta || "—"}</span>{estado.cuenta_nombre ? ` · ${estado.cuenta_nombre}` : ""}</td>
                          <td>{estado.moneda || "—"}</td>
                          <td>{estado.periodo_desde || "—"} a {estado.periodo_hasta || "—"}</td>
                          <td className="der">{estado.saldo_inicial ?? "—"}</td>
                          <td className="der">{estado.saldo_final ?? "—"}</td>
                          <td className="der">{estado.total_abonos ?? "—"}</td>
                          <td className="der">{estado.total_cargos ?? "—"}</td>
                          <td>
                            <span className={conDiferencia ? "chip chip-bad" : cuadre.clase}>{cuadre.texto}</span>
                            {estado.cuadre_saldo?.motivo && <div className="subtexto">{estado.cuadre_saldo.motivo}</div>}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel separado">
            <div className="filtros">
              <h3 className="subtitulo">Cuentas bancarias consultadas</h3>
            </div>
            {reporte.cuentas.length === 0 ? (
              <div className="vacio"><strong>Sin cuentas bancarias en Auditoría.</strong></div>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr><th>Banco</th><th>Nombre</th><th>Cuenta</th><th>Moneda</th></tr>
                  </thead>
                  <tbody>
                    {reporte.cuentas.map((cuenta) => (
                      <tr key={cuenta.id}>
                        <td>{cuenta.banco}</td>
                        <td>{cuenta.nombre || "—"}</td>
                        <td className="mono">{cuenta.cuenta}</td>
                        <td>{cuenta.moneda}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
