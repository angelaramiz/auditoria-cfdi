import { FormEvent, useEffect, useState } from "react";
import { descargarArchivo, pedir } from "./api";
import { claseEstado, dosDigitos, mensajeDe, periodoAnterior } from "./comun";
import ContabilidadConfig from "./ContabilidadConfig";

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
  filas: unknown[];
};

type BloqueEstado = { cuentas: CuentaEstado[]; total: string };

type EstadoResultados = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre: string };
  estado?: string;
  completo: boolean;
  catalogo?: { cuentas: number; activas: number };
  ingresos: BloqueEstado;
  costos: BloqueEstado;
  gastos: BloqueEstado;
  utilidad_bruta: string;
  utilidad_operativa: string;
  resultado: string;
  pendientes: { importe: string; emitidas_importe: string; recibidas_importe: string; filas: unknown[] };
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
};

type PolizasRespuesta = {
  tipo: string;
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc?: string; empresa_nombre?: string };
  completo: boolean;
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

type RespuestaClasif = { cuentaId: string; justificacion: string; recordar: boolean };
type RespuestaContexto = { unidad: string; placas: string; uso: string; responsable: string; nota: string };

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

const CLASIF_VACIA: RespuestaClasif = { cuentaId: "", justificacion: "", recordar: false };
const CONTEXTO_VACIO: RespuestaContexto = { unidad: "", placas: "", uso: "", responsable: "", nota: "" };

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
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [estado, setEstado] = useState<EstadoResultados | null>(null);
  const [preguntas, setPreguntas] = useState<PreguntaContable[]>([]);
  const [alertas, setAlertas] = useState<RespuestaAlertas | null>(null);
  const [cuentas, setCuentas] = useState<CuentaContable[]>([]);
  const [cargando, setCargando] = useState(false);
  const [preparando, setPreparando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [version, setVersion] = useState(0);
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

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    Promise.all([
      pedir<EstadoResultados>(servidor, token, `/api/v1/contabilidad/estado-resultados?anio=${anio}&mes=${mes}`),
      pedir<{ preguntas: PreguntaContable[] }>(servidor, token, `/api/v1/contabilidad/preguntas?estado=abierta&anio=${anio}&mes=${mes}`),
      pedir<RespuestaAlertas>(servidor, token, `/api/v1/contabilidad/alertas?anio=${anio}&mes=${mes}`),
      pedir<{ cuentas: CuentaContable[] }>(servidor, token, "/api/v1/contabilidad/cuentas"),
    ])
      .then(([e, p, a, c]) => {
        if (!activo) return;
        setEstado(e);
        setPreguntas(p.preguntas);
        setAlertas(a);
        setCuentas(c.cuentas);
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
    setCargandoPolizas(true);
    pedir<PolizasRespuesta>(
      servidor, token, `/api/v1/contabilidad/exportacion?anio=${anio}&mes=${mes}&tipo=polizas&formato=json`,
    )
      .then((r) => {
        if (activo) setPolizas(r);
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargandoPolizas(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga, version, pestana]);

  async function prepararPeriodo() {
    setPreparando(true);
    setMensaje("");
    try {
      const datos = await pedir<{ resumen: { creadas: number; actualizadas: number; reabiertas: number; cerradas: number }; pendientes: number; cola_en_cero: boolean }>(
        servidor, token, `/api/v1/contabilidad/periodos/${anio}/${mes}/preparar`, { method: "POST" },
      );
      informar(
        `Periodo preparado: ${datos.resumen.creadas} pregunta(s) nueva(s), ${datos.resumen.actualizadas} actualizada(s), ${datos.resumen.reabiertas} reabierta(s), ${datos.resumen.cerradas} cerrada(s). ${datos.pendientes} pendiente(s).`,
      );
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setPreparando(false);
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
    if (p.tipo === "contexto") {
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
      informar("Pregunta respondida y clasificación guardada.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoId("");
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
                </>
              )}
              <button className="boton boton-secundario" onClick={() => void exportarCsv("polizas")} disabled={exportando !== ""}>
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
              <div className="tabla-envoltura espacio-arriba">
                <table className="tabla tabla-compacta tabla-polizas">
                  <thead>
                    <tr>
                      <th>Fecha</th><th>Cuenta</th><th>Tipo</th><th>Ámbito</th><th>Contraparte</th>
                      <th>Factura y concepto</th><th className="der">Debe</th><th className="der">Haber</th>
                      <th>Origen</th><th>Regla o justificación</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filasPoliza.map((f, i) => (
                      <tr key={`${f.factura_uuid}-${f.item_clave}-${i}`}>
                        <td>{f.fecha}</td>
                        <td><strong className="mono">{f.cuenta_codigo}</strong><div className="subtexto">{f.cuenta_nombre}</div></td>
                        <td>{f.tipo_cfdi || "-"}</td>
                        <td>{f.ambito}</td>
                        <td>{f.contraparte_nombre || "-"}<div className="subtexto mono">{f.contraparte_rfc || "-"}</div></td>
                        <td>
                          <span className="mono" title={f.factura_uuid}>{f.factura_uuid ? `${f.factura_uuid.slice(0, 8)}.` : "-"}</span>
                          <div className="subtexto">{f.descripcion || "-"}</div>
                        </td>
                        <td className="der">{f.debe}</td>
                        <td className="der">{f.haber}</td>
                        <td><span className={claseOrigenPoliza(f.origen_clasificacion)}>{etiquetaOrigenPoliza(f.origen_clasificacion)}</span></td>
                        <td>
                          {f.regla && <div className="subtexto">{f.regla}</div>}
                          {f.justificacion && <div>{f.justificacion}</div>}
                          {!f.regla && !f.justificacion && <span className="subtexto">-</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                  {filasPoliza.length > 0 && (
                    <tfoot>
                      <tr>
                        <td colSpan={6}><strong>Totales del periodo ({polizas.totales.filas} renglón(es))</strong></td>
                        <td className="der"><strong>{polizas.totales.debe}</strong></td>
                        <td className="der"><strong>{polizas.totales.haber}</strong></td>
                        <td colSpan={2}></td>
                      </tr>
                    </tfoot>
                  )}
                </table>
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
                Periodo {dosDigitos(polizas.periodo.mes)}/{polizas.periodo.anio} ({polizas.periodo.desde} a {polizas.periodo.hasta}) · {polizas.completo ? "estado completo" : "borrador con pendientes"} · {polizas.cuadre.cuadra ? "cuadre al centavo" : "cuadre con diferencia"}.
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
          </div>
          <div className="acciones-fila">
            {estado && (
              <>
                <span className={estado.completo ? "chip chip-ok" : "chip chip-warn"}>{estado.completo ? "Estado completo" : "Borrador con pendientes"}</span>
                <span className={estado.cuadre.cuadra ? "chip chip-ok" : "chip chip-bad"}>{estado.cuadre.cuadra ? "Cuadre al centavo" : "No cuadra"}</span>
              </>
            )}
            <button className="boton boton-secundario" onClick={() => void exportarCsv("polizas")} disabled={exportando !== ""}>
              {exportando === "polizas" ? "Descargando." : "Pólizas CSV"}
            </button>
            <button className="boton boton-secundario" onClick={() => void exportarCsv("balanza")} disabled={exportando !== ""}>
              {exportando === "balanza" ? "Descargando." : "Balanza CSV"}
            </button>
            {puedeEditar && (
              <button className="boton boton-primario" onClick={() => void prepararPeriodo()} disabled={preparando}>
                {preparando ? "Preparando." : "Preparar periodo"}
              </button>
            )}
          </div>
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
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

      {estado && (
        <section className="panel separado">
          <h3 className="subtitulo">Cuentas con movimiento</h3>
          <div className="tabla-envoltura">
            <table className="tabla tabla-compacta">
              <thead>
                <tr><th>Tipo</th><th>Código</th><th>Cuenta</th><th className="der">Importe</th><th className="der">Conceptos</th><th className="der">Facturas</th><th>Atributos</th></tr>
              </thead>
              <tbody>
                {([
                  ["Ingresos", estado.ingresos],
                  ["Costos", estado.costos],
                  ["Gastos", estado.gastos],
                ] as Array<[string, BloqueEstado]>).flatMap(([grupo, bloque]) =>
                  bloque.cuentas.map((c) => (
                    <tr key={`${grupo}-${c.cuenta_id}`}>
                      <td>{grupo}</td>
                      <td className="mono">{c.codigo}</td>
                      <td><strong>{c.nombre}</strong></td>
                      <td className="der">{c.importe}</td>
                      <td className="der">{c.conceptos}</td>
                      <td className="der">{c.facturas}</td>
                      <td>
                        {!c.deducible && <span className="chip chip-warn">no deducible</span>}{" "}
                        {c.contexto && <span className="chip chip-muted">contexto {c.contexto}</span>}{" "}
                        {c.presupuesto_mensual && <span className="chip chip-muted">presupuesto {c.presupuesto_mensual}</span>}
                      </td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
            {estado.ingresos.cuentas.length + estado.costos.cuentas.length + estado.gastos.cuentas.length === 0 && (
              <div className="vacio">
                <strong>Sin cuentas con movimiento en el mes.</strong>
                <span>Descarga o carga facturas del periodo y prepara el periodo.</span>
              </div>
            )}
          </div>
        </section>
      )}

      <section className="panel separado">
        <div className="filtros">
          <h3 className="subtitulo">Cola de dudas para el fiscalista ({preguntas.length})</h3>
          {estado && (
            <span className={estado.estado_clasificacion.cola_en_cero ? "chip chip-ok" : "chip chip-warn"}>
              {estado.estado_clasificacion.cola_en_cero ? "cola en cero" : `${estado.estado_clasificacion.preguntas_abiertas} pregunta(s) abierta(s)`}
            </span>
          )}
        </div>
        {preguntas.length === 0 && (
          <div className="vacio">
            <strong>No hay preguntas abiertas en este periodo.</strong>
            <span>Si hay facturas nuevas o reglas borradas, usa «Preparar periodo» para sincronizar la cola.</span>
          </div>
        )}
        <div className="lista-tarjetas">
          {preguntas.map((p) => {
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
                  <strong>{a.titulo || a.tipo}</strong>
                  <span className="chip chip-muted">{a.tipo}</span>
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
