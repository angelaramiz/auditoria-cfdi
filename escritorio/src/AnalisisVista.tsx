import { FormEvent, useCallback, useEffect, useState } from "react";
import { pedir } from "./api";
import { ETIQUETAS_ESTADO, textoError } from "./panelesComun";
import "./paneles.css";

type Figura = { clave: string; etiqueta: string; total: number; grupo: string };
type Causa = { codigo: string; gate: string; gravedad: string; mensaje: string; total: number };
type Proveedor = { rfc_emisor: string; nombre_emisor: string; total_facturas: number; incidencias: number; bloqueos: number; alertas: number; monto: string };
type Analisis = {
  empresa: { id: string; nombre: string; rfc: string };
  periodo: null | { anio: number; mes: number; desde: string; hasta: string };
  volumen: number;
  monto_total: string;
  moneda_monto_total?: string;
  montos_por_moneda?: Record<string, string>;
  figuras: Figura[];
  causas: Causa[];
  proveedores: Proveedor[];
  resolucion: {
    solo: number;
    a_mano: number;
    pendientes: number;
    total: number;
    porcentaje_solo: number;
    porcentaje_a_mano: number;
    porcentaje_pendientes: number;
  };
};

type FacturaAnalisis = {
  uuid_cfdi: string;
  rfc_emisor: string;
  nombre_emisor: string;
  fecha: string | null;
  total: string | null;
  moneda: string;
  categoria: string;
  resolucion: string;
  tiene_ajuste: boolean;
  estado_automatico: string | null;
  cuenta_automatica: string | null;
  estado_efectivo: string;
  cuenta_efectiva: string | null;
  fuente_estado: string;
  fuente_cuenta: string;
};

type Lista = {
  total: number;
  facturas: FacturaAnalisis[];
  grupo: string | null;
  codigo?: string | null;
  gate?: string | null;
  rfc_emisor?: string | null;
  resolucion?: string | null;
};

type Consulta = { grupo?: string; codigo?: string; gate?: string; rfc_emisor?: string; resolucion?: string };
type Props = { servidor: string; token: string; recarga: number };

const NOMBRES_CATEGORIA: Record<string, string> = {
  volumen: "Volumen",
  aprobados: "Aprobados",
  alertas: "Con alertas",
  bloqueos: "Con bloqueos",
  sin_auditoria: "Sin auditoría",
  solo: "Resuelto solo",
  a_mano: "Resuelto a mano",
  pendientes: "Pendiente",
  proveedor: "Proveedor con incidencias",
};

export default function AnalisisVista({ servidor, token, recarga }: Props) {
  const hoy = new Date();
  const [anio, setAnio] = useState(String(hoy.getFullYear()));
  const [mes, setMes] = useState(String(hoy.getMonth() + 1).padStart(2, "0"));
  const [datos, setDatos] = useState<Analisis | null>(null);
  const [error, setError] = useState("");
  const [cargando, setCargando] = useState(false);
  const [consulta, setConsulta] = useState<Consulta | null>(null);
  const [lista, setLista] = useState<Lista | null>(null);
  const [errorLista, setErrorLista] = useState("");
  const [cargandoLista, setCargandoLista] = useState(false);

  const cargar = useCallback(async (anioObjetivo = anio, mesObjetivo = mes) => {
    setCargando(true);
    setError("");
    try {
      const parametros = new URLSearchParams();
      if (anioObjetivo.trim()) parametros.set("anio", anioObjetivo.trim());
      if (mesObjetivo.trim()) parametros.set("mes", mesObjetivo.trim());
      const respuesta = await pedir<Analisis>(servidor, token, `/api/v1/paneles/analisis?${parametros.toString()}`);
      setDatos(respuesta);
    } catch (fallo) {
      setError(textoError(fallo));
      setDatos(null);
    } finally {
      setCargando(false);
    }
  }, [anio, mes, servidor, token]);

  useEffect(() => {
    void cargar();
  }, [cargar, recarga]);

  async function abrir(nueva: Consulta) {
    setConsulta(nueva);
    setLista(null);
    setErrorLista("");
    setCargandoLista(true);
    try {
      const parametros = new URLSearchParams();
      if (anio.trim()) parametros.set("anio", anio.trim());
      if (mes.trim()) parametros.set("mes", mes.trim());
      Object.entries(nueva).forEach(([clave, valor]) => {
        if (valor) parametros.set(clave, valor);
      });
      const respuesta = await pedir<Lista>(servidor, token, `/api/v1/paneles/analisis/facturas?${parametros.toString()}`);
      setLista(respuesta);
    } catch (fallo) {
      setErrorLista(textoError(fallo));
    } finally {
      setCargandoLista(false);
    }
  }

  function enviarPeriodo(evento: FormEvent) {
    evento.preventDefault();
    setConsulta(null);
    setLista(null);
    void cargar();
  }

  function tituloConsulta(c: Consulta): string {
    if (c.codigo) return `Causa ${c.codigo}${c.gate ? ` (${c.gate})` : ""}`;
    if (c.grupo === "proveedor") return `Proveedor ${c.rfc_emisor || ""}`;
    return NOMBRES_CATEGORIA[c.grupo || ""] || c.resolucion || "Detalle";
  }

  return (
    <section className="panel-vista analisis-vista">
      <form className="panel-tarjeta panel-filtros" onSubmit={enviarPeriodo}>
        <label className="campo">
          <span>Año</span>
          <input type="number" min={2000} max={2100} value={anio} onChange={(e) => setAnio(e.target.value)} aria-label="Año del análisis" />
        </label>
        <label className="campo">
          <span>Mes</span>
          <input type="number" min={1} max={12} value={mes} onChange={(e) => setMes(e.target.value)} aria-label="Mes del análisis" />
        </label>
        <button type="submit" className="boton boton-petroleo" disabled={cargando}>{cargando ? "Calculando…" : "Aplicar periodo"}</button>
        {datos && <span className="panel-nota">{datos.empresa.nombre} · {datos.empresa.rfc} · {datos.periodo ? `${String(datos.periodo.mes).padStart(2, "0")}/${datos.periodo.anio}` : "Todos los periodos"}</span>}
      </form>

      {error && <div className="aviso aviso-error" role="alert">{error}</div>}
      {!datos && !error && <div className="aviso">Cargando análisis…</div>}

      {datos && (
        <>
          <div className="panel-kpis">
            {datos.figuras.map((figura) => (
              <button
                key={figura.clave}
                type="button"
                className={`panel-kpi panel-kpi-boton${consulta?.grupo === figura.grupo && !consulta.codigo ? " activo" : ""}`}
                onClick={() => void abrir({ grupo: figura.grupo })}
                aria-label={`Abrir ${figura.etiqueta}: ${figura.total} CFDI`}
              >
                <span>{figura.etiqueta}</span>
                <strong>{figura.etiqueta === "Volumen" ? datos.volumen : figura.total}</strong>
                <small>Abrir CFDI →</small>
              </button>
            ))}
          </div>

          <div className="panel-tarjeta">
            <div className="panel-titulo-fila">
              <h3>Resolución: automático o a mano</h3>
              <span className="panel-nota">
                Monto del periodo (ingresos vigentes en {datos.moneda_monto_total || "MXN"}): {datos.monto_total}
                {datos.montos_por_moneda && Object.keys(datos.montos_por_moneda).length > 1
                  ? ` · Otras monedas sin mezclar: ${Object.entries(datos.montos_por_moneda).filter(([m]) => m !== (datos.moneda_monto_total || "MXN")).map(([m, v]) => `${v} ${m}`).join(", ")}`
                  : ""}
              </span>
            </div>
            <div className="panel-kpis">
              {([
                ["solo", "Resuelto solo", datos.resolucion.solo, datos.resolucion.porcentaje_solo],
                ["a_mano", "Resuelto a mano", datos.resolucion.a_mano, datos.resolucion.porcentaje_a_mano],
                ["pendientes", "Pendiente", datos.resolucion.pendientes, datos.resolucion.porcentaje_pendientes],
              ] as Array<[string, string, number, number]>).map(([clave, etiqueta, total, porcentaje]) => (
                <button
                  key={clave}
                  type="button"
                  className={`panel-kpi panel-kpi-boton${consulta?.grupo === clave ? " activo" : ""}`}
                  onClick={() => void abrir({ grupo: clave })}
                  aria-label={`Abrir ${etiqueta}: ${total} CFDI`}
                >
                  <span>{etiqueta}</span>
                  <strong>{total}</strong>
                  <small>{porcentaje.toFixed(1)} % del volumen · Abrir CFDI →</small>
                </button>
              ))}
            </div>
          </div>

          <div className="panel-rejilla-dos">
            <div className="panel-tarjeta">
              <div className="panel-titulo-fila">
                <h3>Causas más frecuentes</h3>
                <span className="panel-nota">Cuenta CFDI distintos; cada fila abre los suyos.</span>
              </div>
              {datos.causas.length === 0 && <p className="panel-nota">Sin hallazgos automáticos en el periodo.</p>}
              {datos.causas.length > 0 && (
                <div className="tabla-scroll">
                  <table className="tabla">
                    <thead><tr><th>Código</th><th>Puerta</th><th>Gravedad</th><th>CFDI</th><th /></tr></thead>
                    <tbody>
                      {datos.causas.map((causa) => (
                        <tr key={`${causa.codigo}-${causa.gate}-${causa.gravedad}`} className={consulta?.codigo === causa.codigo && consulta?.gate === causa.gate ? "fila-activa" : ""}>
                          <td>{causa.codigo}<br /><small>{causa.mensaje}</small></td>
                          <td>{causa.gate}</td>
                          <td><span className={`panel-chip panel-chip-${causa.gravedad === "BLOQUEO" ? "peligro" : "alerta"}`}>{causa.gravedad}</span></td>
                          <td><strong>{causa.total}</strong></td>
                          <td><button type="button" className="enlace" onClick={() => void abrir({ codigo: causa.codigo, gate: causa.gate })}>Abrir CFDI →</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="panel-tarjeta">
              <div className="panel-titulo-fila">
                <h3>Proveedores con más incidencias</h3>
                <span className="panel-nota">La cifra abre sus CFDI con alerta o bloqueo.</span>
              </div>
              {datos.proveedores.length === 0 && <p className="panel-nota">Sin proveedores en el periodo.</p>}
              {datos.proveedores.length > 0 && (
                <div className="tabla-scroll">
                  <table className="tabla">
                    <thead><tr><th>Proveedor</th><th>CFDI</th><th>Incidencias</th><th>Monto MXN</th><th /></tr></thead>
                    <tbody>
                      {datos.proveedores.map((prov) => (
                        <tr key={prov.rfc_emisor} className={consulta?.grupo === "proveedor" && consulta?.rfc_emisor === prov.rfc_emisor ? "fila-activa" : ""}>
                          <td>{prov.nombre_emisor}<br /><small>{prov.rfc_emisor}</small></td>
                          <td>{prov.total_facturas}</td>
                          <td><strong>{prov.incidencias}</strong><br /><small>{prov.bloqueos} bloqueo(s), {prov.alertas} alerta(s)</small></td>
                          <td>{prov.monto}</td>
                          <td>{prov.incidencias > 0 ? <button type="button" className="enlace" onClick={() => void abrir({ grupo: "proveedor", rfc_emisor: prov.rfc_emisor })}>Abrir CFDI →</button> : <span className="panel-nota">Sin incidencias</span>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          {consulta && (
            <div className="panel-cajon">
              <div className="panel-titulo-fila">
                <h3>{tituloConsulta(consulta)}</h3>
                <button type="button" className="boton boton-secundario" onClick={() => { setConsulta(null); setLista(null); }}>Cerrar</button>
              </div>
              {cargandoLista && <div className="aviso">Cargando CFDI de la cifra…</div>}
              {errorLista && <div className="aviso aviso-error" role="alert">{errorLista}</div>}
              {lista && <p className="panel-nota"><strong>{lista.total}</strong> CFDI forman esta cifra; la lista coincide con el total mostrado.</p>}
              {lista && lista.facturas.length === 0 && <div className="aviso">Ningún CFDI coincide con esta cifra.</div>}
              {lista && lista.facturas.length > 0 && (
                <div className="tabla-scroll">
                  <table className="tabla">
                    <thead><tr><th>CFDI</th><th>Emisor</th><th>Fecha</th><th>Total</th><th>Resultado vigente</th><th>Fuente</th><th>Clasificación vigente</th></tr></thead>
                    <tbody>
                      {lista.facturas.map((f) => (
                        <tr key={f.uuid_cfdi}>
                          <td className="mono">{f.uuid_cfdi.slice(0, 8)}…</td>
                          <td>{f.nombre_emisor}<br /><small>{f.rfc_emisor}</small></td>
                          <td>{f.fecha || "—"}</td>
                          <td>{f.total} {f.moneda}</td>
                          <td><span className={`panel-chip ${f.estado_efectivo === "LISTO" ? "panel-chip-ok" : "panel-chip-alerta"}`}>{ETIQUETAS_ESTADO[f.estado_efectivo] || f.estado_efectivo}</span></td>
                          <td>{f.fuente_estado === "manual" ? "Manual" : f.fuente_estado === "automatico" ? "Automático" : "Sin auditoría"}</td>
                          <td>{f.cuenta_efectiva || "Sin asignar"} <small>({f.fuente_cuenta})</small></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
