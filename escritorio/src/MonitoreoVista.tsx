import { useCallback, useEffect, useState } from "react";
import { pedir } from "./api";
import { ETIQUETAS_ESTADO, duracion, horaLocal, horasTexto, textoError } from "./panelesComun";
import "./paneles.css";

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

type FacturaEtapa = {
  uuid_cfdi: string;
  estado_etapa: string;
  etiqueta: string | null;
  detalle: string | null;
  etapa_actual: string;
  estado_actual: string;
  ultimo_evento_en: string | null;
  es_etapa_actual: boolean;
  nombre_emisor: string;
  rfc_emisor: string;
  total_factura: string;
  moneda: string;
  fecha: string | null;
};

type EtapaDetalle = { etapa: string; nombre: string; total: number; facturas: FacturaEtapa[] };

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

type Props = { servidor: string; token: string; rol: string; recarga: number };

export default function MonitoreoVista({ servidor, token, rol, recarga }: Props) {
  const [datos, setDatos] = useState<Monitoreo | null>(null);
  const [error, setError] = useState("");
  const [cargando, setCargando] = useState(false);
  const [etapaAbierta, setEtapaAbierta] = useState<string | null>(null);
  const [etapaDetalle, setEtapaDetalle] = useState<EtapaDetalle | null>(null);
  const [cargandoEtapa, setCargandoEtapa] = useState(false);
  const [uuidAbierto, setUuidAbierto] = useState<string | null>(null);
  const [recorrido, setRecorrido] = useState<Recorrido | null>(null);
  const [errorDetalle, setErrorDetalle] = useState("");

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

  async function abrirEtapa(etapa: string) {
    setEtapaAbierta(etapa);
    setEtapaDetalle(null);
    setErrorDetalle("");
    setCargandoEtapa(true);
    try {
      const respuesta = await pedir<EtapaDetalle>(servidor, token, `/api/v1/paneles/monitoreo/etapas/${etapa}/facturas`);
      setEtapaDetalle(respuesta);
    } catch (fallo) {
      setErrorDetalle(textoError(fallo));
    } finally {
      setCargandoEtapa(false);
    }
  }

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

  if (!datos) {
    return (
      <section className="panel-vista">
        <div className="aviso">{error || (cargando ? "Consultando el monitoreo…" : "Sin datos del monitoreo.")}</div>
        {error && <button className="boton boton-secundario" onClick={() => void cargar()}>Reintentar</button>}
      </section>
    );
  }

  const alertas = datos.alertas || [];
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

      <div className="panel-titulo-fila">
        <h3>Monitoreo por etapa</h3>
        <span className="panel-nota">Abre una etapa para ver sus CFDI; abre un CFDI para ver su recorrido completo.</span>
      </div>
      <div className="monitoreo-etapas">
        {datos.etapas.map((etapa) => (
          <article
            key={etapa.etapa}
            className={`monitoreo-etapa${etapaAbierta === etapa.etapa ? " activa" : ""}${etapa.en_proceso > 0 ? " en-proceso" : ""}${etapa.con_error > 0 ? " con-error" : ""}`}
          >
            <button type="button" className="monitoreo-etapa-cabecera" onClick={() => void abrirEtapa(etapa.etapa)} aria-label={`Abrir etapa ${etapa.nombre}`}>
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
            <button type="button" className="enlace" onClick={() => void abrirEtapa(etapa.etapa)}>Ver CFDI de la etapa →</button>
          </article>
        ))}
      </div>

      {etapaAbierta && (
        <div className="panel-cajon">
          <div className="panel-titulo-fila">
            <h3>CFDI en {etapaDetalle?.nombre || NOMBRES_ETAPA[etapaAbierta] || etapaAbierta}</h3>
            <button type="button" className="boton boton-secundario" onClick={() => { setEtapaAbierta(null); setEtapaDetalle(null); }}>Cerrar</button>
          </div>
          {cargandoEtapa && <div className="aviso">Cargando CFDI de la etapa…</div>}
          {errorDetalle && <div className="aviso aviso-error" role="alert">{errorDetalle}</div>}
          {etapaDetalle && etapaDetalle.facturas.length === 0 && <div className="aviso">Todavía no hay CFDI registrados en esta etapa.</div>}
          {etapaDetalle && etapaDetalle.facturas.length > 0 && (
            <div className="tabla-scroll">
              <table className="tabla">
                <thead>
                  <tr><th>CFDI</th><th>Emisor</th><th>Resultado en la etapa</th><th>Motivo</th><th>Hora</th><th>Etapa actual</th></tr>
                </thead>
                <tbody>
                  {etapaDetalle.facturas.map((f) => (
                    <tr key={f.uuid_cfdi}>
                      <td>
                        <button type="button" className="enlace" onClick={() => void abrirFactura(f.uuid_cfdi)}>{f.uuid_cfdi.slice(0, 8)}…</button>
                      </td>
                      <td>{f.nombre_emisor || f.rfc_emisor}<br /><small>{f.rfc_emisor}</small></td>
                      <td><span className={`panel-chip panel-chip-${f.estado_etapa === "ok" ? "ok" : f.estado_etapa === "error" ? "peligro" : "alerta"}`}>{ETIQUETAS_ESTADO[f.estado_etapa] || f.estado_etapa}</span></td>
                      <td>{f.detalle || "Sin observaciones"}</td>
                      <td>{horaLocal(f.ultimo_evento_en)}</td>
                      <td>{NOMBRES_ETAPA[f.etapa_actual] || f.etapa_actual}{f.es_etapa_actual ? " (actual)" : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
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
                <div><small>Resultado vigente</small><strong>{ETIQUETAS_ESTADO[recorrido.resultado_efectivo.estado] || recorrido.resultado_efectivo.estado} ({recorrido.resultado_efectivo.fuente_estado})</strong></div>
                <div><small>Resultado automático</small><strong>{recorrido.resultado_automatico ? (ETIQUETAS_ESTADO[recorrido.resultado_automatico.estado] || recorrido.resultado_automatico.estado) : "Sin auditoría"}</strong></div>
              </div>
              <ol className="linea-tiempo">
                {recorrido.recorrido.map((evento) => (
                  <li key={evento.id} className={`linea-evento linea-${evento.estado}`}>
                    <span className="linea-hora">{horaLocal(evento.hora)}</span>
                    <div>
                      <strong>{NOMBRES_ETAPA[evento.etapa] || evento.etapa} · {ETIQUETAS_ESTADO[evento.resultado] || evento.resultado}</strong>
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
