import { useEffect, useState } from "react";
import { fechaHora, pedir } from "./api";
import { dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type VeredictoHecho = "confirmado" | "consistente" | "contradicho" | "no_verificable" | "descartado";
type VeredictoExpediente = "verificado" | "parcial" | "con_contradicciones" | "no_verificable" | "sin_verificar";

type Hecho = {
  clave: string;
  etiqueta: string;
  valor_afirmado: string | null;
  valor_verdad: string | null;
  veredicto: VeredictoHecho;
  autoridad: string | null;
  autoridad_nombre: string | null;
  causante: string | null;
  motivo: string;
  evidencia: Array<Record<string, unknown>>;
  huella_contradiccion: string | null;
  descarte?: { motivo: string; descartado_por: string | null; descartado_en: string | null };
};

type Expediente = {
  factura_id: string;
  factura_uuid: string;
  veredicto: VeredictoExpediente;
  total_hechos: number;
  confirmados: number;
  consistentes: number;
  contradictorios: number;
  no_verificables: number;
  descartados: number;
  calculado_en: string | null;
  hechos: Hecho[];
};

type ResumenExpediente = {
  factura_uuid: string;
  veredicto: VeredictoExpediente;
  total_hechos: number;
  confirmados: number;
  consistentes: number;
  contradictorios: number;
  no_verificables: number;
  descartados: number;
  calculado_en: string | null;
};

type Resumen = {
  periodo: { anio: number; mes: number; desde: string; hasta: string };
  facturas: number;
  veredictos: Record<string, number>;
  hechos: { total: number; confirmados: number; consistentes: number; contradictorios: number; no_verificables: number; descartados: number };
  contradicciones: Array<{ factura_uuid: string; clave: string; etiqueta: string; valor_afirmado: string | null; valor_verdad: string | null; autoridad: string | null; causante: string | null; motivo: string }>;
  falsos_positivos: Array<{ factura_uuid: string; clave: string; etiqueta: string; motivo_descarte: string | null; descartado_en: string | null }>;
  faltantes_por_clave: Record<string, number>;
  sin_verificar: string[];
  expedientes: ResumenExpediente[];
};

type Fuentes = {
  autoridades: Array<{ clave: string; nombre: string; rango: number }>;
  certificados_sat?: {
    xslt_cfdi_disponible: boolean;
    xslt_tfd_disponible: boolean;
    certificados_timbrado: Record<string, Array<{ titular: string; vigente_desde: string; vigente_hasta: string }>>;
    raices_sat: number;
  };
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

const NOMBRE_VEREDICTO: Record<string, string> = {
  verificado: "Verificado",
  parcial: "Parcial",
  con_contradicciones: "Con contradicciones",
  no_verificable: "No verificable",
  sin_verificar: "Sin verificar",
  confirmado: "Confirmado",
  consistente: "Consistente",
  contradicho: "Contradicho",
  descartado: "Descartado (falso positivo)",
};

const NOMBRE_CAUSANTE: Record<string, string> = {
  sistema: "Sistema (copia local o registro derivado)",
  emisor: "Emisor del comprobante",
  interno: "Proceso interno",
  dato_faltante: "Dato faltante (no es acusación)",
};

function claseVeredicto(veredicto: string): string {
  if (veredicto === "verificado" || veredicto === "confirmado") return "chip chip-ok";
  if (veredicto === "parcial" || veredicto === "consistente" || veredicto === "sin_verificar") return "chip chip-warn";
  if (veredicto === "con_contradicciones" || veredicto === "contradicho") return "chip chip-bad";
  return "chip chip-muted";
}

export default function VerdadVista({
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
  const puedeRevisar = rol === "administrador" || rol === "fiscalista";
  const puedeVerificar = puedeRevisar || rol === "auditor";
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [resumen, setResumen] = useState<Resumen | null>(null);
  const [fuentes, setFuentes] = useState<Fuentes | null>(null);
  const [seleccionada, setSeleccionada] = useState<string | null>(null);
  const [expediente, setExpediente] = useState<Expediente | null>(null);
  const [filtro, setFiltro] = useState<string>("");
  const [filtroHecho, setFiltroHecho] = useState<string>("");
  const [cargando, setCargando] = useState(false);
  const [cargandoExpediente, setCargandoExpediente] = useState(false);
  const [verificando, setVerificando] = useState("");
  const [motivos, setMotivos] = useState<Record<string, string>>({});
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let activo = true;
    pedir<Fuentes>(servidor, token, "/api/v1/verdad/fuentes")
      .then((datos) => activo && setFuentes(datos))
      .catch(() => activo && setFuentes(null));
    return () => {
      activo = false;
    };
  }, [servidor, token]);

  useEffect(() => {
    let activo = true;
    setCargando(true);
    pedir<Resumen>(servidor, token, `/api/v1/verdad/resumen?anio=${anio}&mes=${mes}`)
      .then((datos) => {
        if (!activo) return;
        setResumen(datos);
      })
      .catch((e) => {
        if (!activo) return;
        setResumen(null);
        setMensaje(mensajeDe(e));
        setMensajeTipo("error");
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga, version]);

  useEffect(() => {
    if (!seleccionada) {
      setExpediente(null);
      return;
    }
    let activo = true;
    setCargandoExpediente(true);
    pedir<Expediente>(servidor, token, `/api/v1/verdad/facturas/${encodeURIComponent(seleccionada)}`)
      .then((datos) => {
        if (!activo) return;
        setExpediente(datos);
        setFiltroHecho("");
      })
      .catch((e) => {
        if (!activo) return;
        setExpediente(null);
        setMensaje(mensajeDe(e));
        setMensajeTipo("error");
      })
      .finally(() => activo && setCargandoExpediente(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, seleccionada, version]);

  async function verificarPeriodo() {
    setVerificando("periodo");
    setMensaje("");
    try {
      const datos = await pedir<Resumen>(servidor, token, "/api/v1/verdad/periodo/verificar", {
        method: "POST",
        body: JSON.stringify({ anio, mes }),
      });
      setResumen(datos);
      setMensajeTipo("info");
      setMensaje(`Periodo ${dosDigitos(mes)}/${anio} verificado contra las fuentes disponibles: ${datos.facturas} factura(s).`);
      if (seleccionada) {
        const actualizado = await pedir<Expediente>(servidor, token, `/api/v1/verdad/facturas/${encodeURIComponent(seleccionada)}`);
        setExpediente(actualizado);
      }
    } catch (e) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(e));
    } finally {
      setVerificando("");
    }
  }

  async function verificarFactura(uuid: string) {
    setVerificando(uuid);
    setMensaje("");
    try {
      const datos = await pedir<Expediente>(servidor, token, `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/verificar`, { method: "POST" });
      setExpediente(datos);
      setMensajeTipo("info");
      setMensaje(`Expediente recalculado: ${NOMBRE_VEREDICTO[datos.veredicto] || datos.veredicto}.`);
      setVersion((v) => v + 1);
    } catch (e) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(e));
    } finally {
      setVerificando("");
    }
  }

  async function descartar(uuid: string, clave: string) {
    const motivo = (motivos[clave] || "").trim();
    if (motivo.length < 10) {
      setMensajeTipo("error");
      setMensaje("Escribe un motivo de al menos 10 caracteres para descartar la contradicción como falso positivo.");
      return;
    }
    setVerificando(`descarte:${clave}`);
    setMensaje("");
    try {
      const datos = await pedir<{ expediente: Expediente; hecho: Hecho }>(
        servidor, token,
        `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/hechos/${encodeURIComponent(clave)}/descartar`,
        { method: "POST", body: JSON.stringify({ motivo }) },
      );
      setExpediente(datos.expediente);
      setMotivos((actual) => ({ ...actual, [clave]: "" }));
      setMensajeTipo("info");
      setMensaje("Contradicción descartada con motivo; queda en la bitácora firmada y vence si cambia la evidencia.");
      setVersion((v) => v + 1);
    } catch (e) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(e));
    } finally {
      setVerificando("");
    }
  }

  async function reabrir(uuid: string, clave: string) {
    setVerificando(`reabrir:${clave}`);
    setMensaje("");
    try {
      const datos = await pedir<{ expediente: Expediente; hecho: Hecho }>(
        servidor, token,
        `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/hechos/${encodeURIComponent(clave)}/descarte`,
        { method: "DELETE" },
      );
      setExpediente(datos.expediente);
      setMensajeTipo("info");
      setMensaje("Contradicción reabierta: el descarte quedó inactivo.");
      setVersion((v) => v + 1);
    } catch (e) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(e));
    } finally {
      setVerificando("");
    }
  }

  const expedientes = resumen?.expedientes || [];
  const visibles = expedientes.filter((e) => !filtro || e.veredicto === filtro);
  const hechosVisibles = (expediente?.hechos || []).filter((h) => !filtroHecho || h.veredicto === filtroHecho);
  const faltantes = Object.entries(resumen?.faltantes_por_clave || {}).sort((a, b) => b[1] - a[1]);

  return (
    <>
      <section className="panel">
        <div className="filtros">
          <div className="fila-tres filtro-periodo">
            <label>
              Mes
              <select value={mes} onChange={(e) => { setMes(Number(e.target.value)); setMensaje(""); }}>
                {MESES.map((nombre, i) => (
                  <option key={nombre} value={i + 1}>{nombre}</option>
                ))}
              </select>
            </label>
            <label>
              Año
              <input type="number" min={2000} max={2100} value={anio} onChange={(e) => { setAnio(Number(e.target.value)); setMensaje(""); }} />
            </label>
          </div>
          <div className="grupo-chips">
            {resumen && (
              <>
                <span className="chip chip-ok">Verificadas {resumen.veredictos.verificado || 0}</span>
                <span className="chip chip-warn">Parciales {resumen.veredictos.parcial || 0}</span>
                <span className="chip chip-bad">Con contradicciones {resumen.veredictos.con_contradicciones || 0}</span>
                <span className="chip chip-muted">No verificables {resumen.veredictos.no_verificable || 0}</span>
              </>
            )}
            {puedeVerificar && (
              <button className="boton boton-primario" onClick={() => void verificarPeriodo()} disabled={verificando === "periodo" || cargando}>
                {verificando === "periodo" ? "Verificando…" : "Verificar periodo"}
              </button>
            )}
          </div>
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {cargando && !resumen && <div className="vacio"><strong>Cargando expedientes de verdad.</strong></div>}
        {resumen && (
          <>
            <div className="resumen-factura espacio-arriba">
              <div><span>Facturas del mes</span><strong>{resumen.facturas}</strong></div>
              <div><span>Hechos confirmados</span><strong>{resumen.hechos.confirmados}</strong></div>
              <div><span>Hechos consistentes</span><strong>{resumen.hechos.consistentes}</strong></div>
              <div><span>Contradicciones abiertas</span><strong>{resumen.hechos.contradictorios}</strong></div>
              <div><span>No verificables</span><strong>{resumen.hechos.no_verificables}</strong></div>
              <div><span>Descartados (falsos positivos)</span><strong>{resumen.hechos.descartados}</strong></div>
            </div>
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(resumen.periodo.mes)}/{resumen.periodo.anio} ({resumen.periodo.desde} a {resumen.periodo.hasta}).
              Un hecho «no verificable» significa que falta una fuente o no se pudo comprobar; no es una acusación.
              El causante dice de quién es la falla cuando sí hay contradicción.
            </p>
            {faltantes.length > 0 && (
              <div className="verdad-faltantes">
                <span className="subtexto">Datos que faltaron por hecho:</span>
                {faltantes.map(([clave, total]) => (
                  <span key={clave} className="chip chip-muted">{clave}: {total}</span>
                ))}
              </div>
            )}
          </>
        )}
      </section>

      <div className="verdad-grid separado">
        <section className="panel verdad-columna">
          <div className="filtros">
            <h3 className="subtitulo sin-margen">Facturas del periodo</h3>
            <div className="grupo-chips">
              {[
                ["", "Todas"],
                ["con_contradicciones", "Con contradicciones"],
                ["parcial", "Parciales"],
                ["verificado", "Verificadas"],
                ["no_verificable", "No verificables"],
              ].map(([valor, etiqueta]) => (
                <button key={valor} className={filtro === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltro(valor)}>
                  {etiqueta}
                </button>
              ))}
            </div>
          </div>
          {resumen && visibles.length === 0 && (
            <div className="vacio">
              <strong>No hay facturas con ese veredicto en el periodo.</strong>
              <span>Cambia el mes o el filtro; si acabas de importar, usa «Verificar periodo».</span>
            </div>
          )}
          <div className="lista-expedientes">
            {visibles.map((item) => (
              <button
                key={item.factura_uuid}
                className={seleccionada === item.factura_uuid ? "expediente-item activo" : "expediente-item"}
                onClick={() => setSeleccionada(item.factura_uuid)}
              >
                <div className="expediente-item-fila">
                  <span className="mono">{item.factura_uuid.slice(0, 8)}.</span>
                  <span className={claseVeredicto(item.veredicto)}>{NOMBRE_VEREDICTO[item.veredicto] || item.veredicto}</span>
                </div>
                <div className="subtexto">
                  {item.confirmados} confirmados · {item.consistentes} consistentes · {item.contradictorios} contradichos · {item.no_verificables} sin verificar
                  {item.descartados > 0 ? ` · ${item.descartados} descartados` : ""}
                </div>
              </button>
            ))}
          </div>
        </section>

        <section className="panel verdad-columna">
          {!seleccionada && (
            <div className="vacio">
              <strong>Elige una factura para ver su expediente.</strong>
              <span>Verás cada hecho contrastado con su fuente, quién tiene la razón y la evidencia para volver a leerla.</span>
            </div>
          )}
          {seleccionada && cargandoExpediente && !expediente && (
            <div className="vacio"><strong>Cargando expediente…</strong></div>
          )}
          {seleccionada && expediente && (
            <>
              <div className="filtros">
                <div>
                  <h3 className="subtitulo sin-margen">Expediente <span className="mono">{expediente.factura_uuid}</span></h3>
                  <span className={claseVeredicto(expediente.veredicto)}>{NOMBRE_VEREDICTO[expediente.veredicto] || expediente.veredicto}</span>
                  <span className="subtexto espacio-izq">
                    {expediente.total_hechos} hechos · calculado {fechaHora(expediente.calculado_en)}
                  </span>
                </div>
                <button className="boton boton-secundario" onClick={() => void verificarFactura(expediente.factura_uuid)} disabled={verificando === expediente.factura_uuid || !puedeVerificar}>
                  {verificando === expediente.factura_uuid ? "Verificando…" : "Verificar factura"}
                </button>
              </div>
              <div className="grupo-chips espacio-arriba">
                {[
                  ["", `Todos (${expediente.hechos.length})`],
                  ["contradicho", `Contradichos (${expediente.contradictorios})`],
                  ["no_verificable", `No verificables (${expediente.no_verificables})`],
                  ["confirmado", `Confirmados (${expediente.confirmados})`],
                  ["consistente", `Consistentes (${expediente.consistentes})`],
                  ["descartado", `Descartados (${expediente.descartados})`],
                ].map(([valor, etiqueta]) => (
                  <button key={valor} className={filtroHecho === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltroHecho(valor)}>
                    {etiqueta}
                  </button>
                ))}
              </div>

              <div className="hechos-verdad">
                {hechosVisibles.map((hecho) => (
                  <article key={hecho.clave} className={`hecho-verdad hecho-${hecho.veredicto}`}>
                    <div className="hecho-cabecera">
                      <div>
                        <strong>{hecho.etiqueta}</strong>
                        <span className="mono subtexto"> · {hecho.clave}</span>
                      </div>
                      <span className={claseVeredicto(hecho.veredicto)}>{NOMBRE_VEREDICTO[hecho.veredicto] || hecho.veredicto}</span>
                    </div>
                    <div className="hecho-valores">
                      <div><span>Lo que afirma el sistema</span><strong>{hecho.valor_afirmado || "—"}</strong></div>
                      <div><span>Lo que dice la fuente de mayor autoridad</span><strong>{hecho.valor_verdad || "—"}</strong></div>
                    </div>
                    <p className="hecho-motivo">{hecho.motivo}</p>
                    <div className="hecho-pie">
                      {hecho.autoridad_nombre && <span className="chip chip-muted">Fuente: {hecho.autoridad_nombre}</span>}
                      {hecho.causante && <span className="chip chip-muted">Causante: {NOMBRE_CAUSANTE[hecho.causante] || hecho.causante}</span>}
                    </div>
                    {hecho.descarte && (
                      <div className="hecho-descarte">
                        <strong>Descartado como falso positivo:</strong> {hecho.descarte.motivo}
                        <span className="subtexto"> · {fechaHora(hecho.descarte.descartado_en)}</span>
                      </div>
                    )}
                    {hecho.evidencia.length > 0 && (
                      <details className="hecho-evidencia">
                        <summary>Ver evidencia ({hecho.evidencia.length})</summary>
                        <pre>{JSON.stringify(hecho.evidencia, null, 2)}</pre>
                      </details>
                    )}
                    {hecho.veredicto === "contradicho" && puedeRevisar && (
                      <div className="verdad-descarte">
                        <input
                          value={motivos[hecho.clave] || ""}
                          onChange={(e) => setMotivos((actual) => ({ ...actual, [hecho.clave]: e.target.value }))}
                          placeholder="Motivo del descarte como falso positivo (10 a 500 caracteres)"
                          aria-label={`Motivo para descartar ${hecho.clave}`}
                        />
                        <button
                          className="boton boton-secundario"
                          onClick={() => void descartar(expediente.factura_uuid, hecho.clave)}
                          disabled={verificando === `descarte:${hecho.clave}`}
                        >
                          {verificando === `descarte:${hecho.clave}` ? "Guardando…" : "Descartar como falso positivo"}
                        </button>
                      </div>
                    )}
                    {hecho.veredicto === "descartado" && puedeRevisar && (
                      <div className="verdad-descarte">
                        <button
                          className="boton boton-fantasma"
                          onClick={() => void reabrir(expediente.factura_uuid, hecho.clave)}
                          disabled={verificando === `reabrir:${hecho.clave}`}
                        >
                          {verificando === `reabrir:${hecho.clave}` ? "Reabriendo…" : "Reabrir contradicción"}
                        </button>
                      </div>
                    )}
                  </article>
                ))}
                {hechosVisibles.length === 0 && (
                  <div className="vacio"><strong>No hay hechos con ese veredicto en esta factura.</strong></div>
                )}
              </div>
              {!puedeRevisar && (
                <p className="nota espacio-arriba">
                  {puedeVerificar
                    ? "Tu rol es de solo lectura: puedes verificar, pero solo administrador o fiscalista descartan contradicciones."
                    : "Tu rol es de solo lectura: no puedes verificar ni descartar contradicciones."}
                </p>
              )}
            </>
          )}
        </section>
      </div>

      {fuentes && (
        <section className="panel separado">
          <details>
            <summary className="subtitulo sin-margen">Jerarquía de fuentes de verdad y certificados cargados</summary>
            <div className="tabla-envoltura espacio-arriba">
              <table className="tabla tabla-compacta">
                <thead>
                  <tr><th>Orden</th><th>Fuente</th><th>Qué decide</th></tr>
                </thead>
                <tbody>
                  {fuentes.autoridades.map((a, i) => (
                    <tr key={a.clave}>
                      <td>{i + 1}</td>
                      <td><strong>{a.nombre}</strong> <span className="mono subtexto">{a.clave}</span></td>
                      <td>Rango {a.rango}: cuando dos fuentes discrepan sobre el mismo hecho, manda la de mayor rango.</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {fuentes.certificados_sat && (
              <p className="nota espacio-arriba">
                Hojas oficiales del SAT cargadas: CFDI 4.0 {fuentes.certificados_sat.xslt_cfdi_disponible ? "sí" : "no"}, timbre 1.1 {fuentes.certificados_sat.xslt_tfd_disponible ? "sí" : "no"}.
                Certificados públicos de timbrado cargados: {Object.keys(fuentes.certificados_sat.certificados_timbrado).join(", ") || "ninguno"};
                autoridades raíz del SAT: {fuentes.certificados_sat.raices_sat}.
                Si un sello del timbre queda «no verificable» por un PAC sin certificado, agrega su archivo público .cer a la carpeta de certificados SAT.
              </p>
            )}
          </details>
        </section>
      )}
    </>
  );
}
