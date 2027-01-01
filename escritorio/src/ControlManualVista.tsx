import { FormEvent, useCallback, useEffect, useState } from "react";
import { pedir, ProgresoSegundaRevision, SegundaRevision } from "./api";
import { ETIQUETAS_ESTADO, horaLocal, textoError } from "./panelesComun";
import "./paneles.css";

type TrabajoReproceso = {
  id: string;
  estado: string;
  parametros: { uuid_cfdi?: string; desde_etapa?: string; motivo?: string };
  error: string | null;
  creado_en: string | null;
  terminado_en: string | null;
};

type Ajuste = {
  id: string;
  factura_uuid: string;
  tipo: string;
  campo: string;
  valor_anterior: string | null;
  valor_nuevo: string;
  motivo: string;
  estado: string;
  creado_en: string | null;
  creado_por?: { email: string | null; nombre: string | null };
  motivo_anulacion?: string | null;
  anulado_en?: string | null;
};

type Control = {
  pausado: boolean;
  motivo: string | null;
  actualizado_por: { email: string | null } | null;
  actualizado_en: string | null;
  parametros: { umbral_etapa_minutos: number; umbral_worker_segundos: number };
  puede_controlar: boolean;
  reprocesos: TrabajoReproceso[];
  ajustes_recientes: Ajuste[];
};

type DetalleFactura = {
  factura: {
    uuid_cfdi: string;
    rfc_emisor: string;
    nombre_emisor: string;
    fecha: string | null;
    total: string | null;
    moneda: string;
  };
  resultado_automatico: null | {
    auditoria_id: string;
    estado: string;
    cuenta: string | null;
    ejecutada_en: string | null;
    bloqueos: number;
    alertas: number;
    hallazgos: Array<{ id: number; gate: string; codigo: string; gravedad: string; mensaje: string; estado: string }>;
  };
  ajustes: Ajuste[];
  resultado_efectivo: {
    estado: string;
    cuenta: string | null;
    fuente_estado: string;
    fuente_cuenta: string;
    vigente: string;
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
    regreso_revision?: {
      origen: string;
      desde: string | null;
      estado_anterior: string;
      bloqueos_detalle: Array<{
        gate?: string | null;
        codigo?: string | null;
        mensaje?: string | null;
        esperado?: string | null;
        encontrado?: string | null;
      }>;
      aviso?: string;
    } | null;
  };
  periodo_cerrado: null | { anio: number; mes: number; version: number };
  periodo_cierre?: { estado: string; verificable: boolean; anio: number | null; mes: number | null; mensaje: string | null };
  segunda_revision?: SegundaRevision | null;
  auditoria_sistema?: {
    id: string;
    ejecutada_en: string | null;
    version_reglas: string;
    resultado: string;
    resultado_efectivo?: string | null;
    estado: string;
  } | null;
  motivo_exclusion?: string | null;
  puede_controlar: boolean;
};

const ETAPAS = ["recepcion", "lectura", "g1", "g2", "g3", "g4", "g5", "g6", "dictamen"];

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

export default function ControlManualVista({ servidor, token, recarga }: Props) {
  const [control, setControl] = useState<Control | null>(null);
  const [error, setError] = useState("");
  const [aviso, setAviso] = useState("");
  const [ocupado, setOcupado] = useState(false);
  const [motivoPausa, setMotivoPausa] = useState("");
  const [umbralEtapa, setUmbralEtapa] = useState("30");
  const [umbralWorker, setUmbralWorker] = useState("120");
  const [uuid, setUuid] = useState("");
  const [detalle, setDetalle] = useState<DetalleFactura | null>(null);
  const [errorDetalle, setErrorDetalle] = useState("");
  const [desdeEtapa, setDesdeEtapa] = useState("g3");
  const [motivoReproceso, setMotivoReproceso] = useState("");
  const [valorResultado, setValorResultado] = useState("LISTO");
  const [motivoResultado, setMotivoResultado] = useState("");
  const [valorClasificacion, setValorClasificacion] = useState("");
  const [motivoClasificacion, setMotivoClasificacion] = useState("");
  const [motivosDeshacer, setMotivosDeshacer] = useState<Record<string, string>>({});
  const [ajustesHistorial, setAjustesHistorial] = useState<Ajuste[]>([]);
  const hoy = new Date();
  const [anioRevision, setAnioRevision] = useState(String(hoy.getFullYear()));
  const [mesRevision, setMesRevision] = useState(String(hoy.getMonth() + 1));
  const [soloFaltan, setSoloFaltan] = useState(false);
  const [progresoRevision, setProgresoRevision] = useState<ProgresoSegundaRevision | null>(null);
  const [errorRevision, setErrorRevision] = useState("");
  const [motivosSegunda, setMotivosSegunda] = useState<Record<string, string>>({});
  const [motivosSistema, setMotivosSistema] = useState<Record<string, string>>({});
  const [fechaPrevista, setFechaPrevista] = useState("");
  const [diasHabiles, setDiasHabiles] = useState("5");
  const [motivoCalendario, setMotivoCalendario] = useState("");
  const [versionRevision, setVersionRevision] = useState(0);
  const [paginaRevision, setPaginaRevision] = useState(1);

  const cargarControl = useCallback(async () => {
    try {
      const respuesta = await pedir<Control>(servidor, token, "/api/v1/paneles/control");
      setControl(respuesta);
      setUmbralEtapa(String(respuesta.parametros.umbral_etapa_minutos));
      setUmbralWorker(String(respuesta.parametros.umbral_worker_segundos));
      setAjustesHistorial(respuesta.ajustes_recientes || []);
      setError("");
    } catch (fallo) {
      setError(textoError(fallo));
    }
  }, [servidor, token]);

  useEffect(() => {
    void cargarControl();
  }, [cargarControl, recarga]);

  useEffect(() => {
    setPaginaRevision(1);
  }, [anioRevision, mesRevision, soloFaltan]);

  useEffect(() => {
    let activo = true;
    async function cargarRevision() {
      try {
        const consulta = new URLSearchParams({
          anio: anioRevision,
          mes: mesRevision,
          pagina: String(paginaRevision),
          limite: "100",
        });
        if (soloFaltan) consulta.set("solo_faltan", "true");
        const respuesta = await pedir<ProgresoSegundaRevision>(
          servidor, token, `/api/v1/paneles/control/segunda-revision?${consulta.toString()}`,
        );
        if (activo) {
          setProgresoRevision(respuesta);
          setErrorRevision("");
          if (respuesta.calendario) {
            setFechaPrevista(respuesta.calendario.fecha_prevista);
            setDiasHabiles(String(respuesta.calendario.dias_habiles));
          }
        }
      } catch (fallo) {
        if (activo) { setProgresoRevision(null); setErrorRevision(textoError(fallo)); }
      }
    }
    void cargarRevision();
    return () => { activo = false; };
  }, [servidor, token, anioRevision, mesRevision, soloFaltan, paginaRevision, recarga, versionRevision]);

  async function buscarFactura(uuidObjetivo = uuid) {
    const limpio = uuidObjetivo.trim();
    if (!limpio) {
      setErrorDetalle("Escribe el UUID del CFDI que quieres revisar.");
      return;
    }
    setOcupado(true);
    setErrorDetalle("");
    try {
      const respuesta = await pedir<DetalleFactura>(servidor, token, `/api/v1/paneles/control/facturas/${encodeURIComponent(limpio)}`);
      setDetalle(respuesta);
      setUuid(limpio);
      setAviso("");
    } catch (fallo) {
      setDetalle(null);
      setErrorDetalle(textoError(fallo));
    } finally {
      setOcupado(false);
    }
  }

  async function ejecutar(accion: () => Promise<unknown>, mensaje: string) {
    setOcupado(true);
    setError("");
    setAviso("");
    try {
      await accion();
      setAviso(mensaje);
      await cargarControl();
      setVersionRevision((v) => v + 1);
      if (detalle) await buscarFactura(detalle.factura.uuid_cfdi);
    } catch (fallo) {
      setError(textoError(fallo));
    } finally {
      setOcupado(false);
    }
  }

  async function alternarPausa(evento: FormEvent) {
    evento.preventDefault();
    if (!control) return;
    await ejecutar(
      () => pedir(servidor, token, "/api/v1/paneles/control/automatico", {
        method: "PUT",
        body: JSON.stringify({ pausado: !control.pausado, motivo: motivoPausa }),
      }),
      control.pausado ? "Proceso automático y cargas manuales reanudados." : "Proceso automático y cargas manuales pausados; los reprocesos de facturas siguen disponibles.",
    );
    setMotivoPausa("");
  }

  async function guardarParametros(evento: FormEvent) {
    evento.preventDefault();
    await ejecutar(
      () => pedir(servidor, token, "/api/v1/paneles/control/parametros", {
        method: "PUT",
        body: JSON.stringify({ umbral_etapa_minutos: Number(umbralEtapa), umbral_worker_segundos: Number(umbralWorker) }),
      }),
      "Parámetros de monitoreo actualizados y registrados en bitácora.",
    );
  }

  async function reprocesar(evento: FormEvent) {
    evento.preventDefault();
    if (!detalle) return;
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/facturas/${encodeURIComponent(detalle.factura.uuid_cfdi)}/reprocesar`, {
        method: "POST",
        body: JSON.stringify({ desde_etapa: desdeEtapa, motivo: motivoReproceso }),
      }),
      "Reproceso encolado. El ajuste manual vigente y el XML no se tocan.",
    );
    setMotivoReproceso("");
  }

  async function ajustar(evento: FormEvent, tipo: "resultado" | "clasificacion") {
    evento.preventDefault();
    if (!detalle) return;
    const valor = tipo === "resultado" ? valorResultado : valorClasificacion;
    const motivo = tipo === "resultado" ? motivoResultado : motivoClasificacion;
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/facturas/${encodeURIComponent(detalle.factura.uuid_cfdi)}/ajustes`, {
        method: "POST",
        body: JSON.stringify({ tipo, valor, motivo }),
      }),
      tipo === "resultado" ? "Resultado manual registrado; el automático se conserva." : "Clasificación manual registrada; la automática se conserva.",
    );
    if (tipo === "resultado") setMotivoResultado("");
    else { setMotivoClasificacion(""); setValorClasificacion(""); }
  }

  async function deshacer(ajusteId: string) {
    const motivo = motivosDeshacer[ajusteId] || "";
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/ajustes/${ajusteId}/deshacer`, {
        method: "POST",
        body: JSON.stringify({ motivo }),
      }),
      "Ajuste deshecho; vuelve a quedar vigente el resultado automático.",
    );
    setMotivosDeshacer((actual) => ({ ...actual, [ajusteId]: "" }));
  }

  async function guardarCalendario(evento: FormEvent) {
    evento.preventDefault();
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/calendario-cierre/${anioRevision}/${mesRevision}`, {
        method: "PUT",
        body: JSON.stringify({
          fecha_prevista: fechaPrevista || null,
          dias_habiles: Number(diasHabiles),
          motivo: motivoCalendario,
        }),
      }),
      "Calendario de cierre actualizado y registrado con su historial.",
    );
    setMotivoCalendario("");
  }

  async function reauditarSistema(uuidObjetivo: string) {
    const motivo = (motivosSistema[uuidObjetivo] || "").trim();
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/facturas/${encodeURIComponent(uuidObjetivo)}/segunda-revision/sistema`, {
        method: "POST",
        body: JSON.stringify({ motivo }),
      }),
      "El sistema reauditó la factura; ahora puede confirmarla otra persona autorizada.",
    );
    setMotivosSistema((actual) => ({ ...actual, [uuidObjetivo]: "" }));
  }

  async function darSegundaRevision(uuidObjetivo: string) {
    const motivo = (motivosSegunda[uuidObjetivo] || "").trim();
    await ejecutar(
      () => pedir(servidor, token, `/api/v1/paneles/control/facturas/${encodeURIComponent(uuidObjetivo)}/segunda-revision`, {
        method: "POST",
        body: JSON.stringify({ motivo }),
      }),
      "Segunda revisión confirmada; queda separada del primer LISTO y no toca el XML.",
    );
    setMotivosSegunda((actual) => ({ ...actual, [uuidObjetivo]: "" }));
  }

  if (!control) {
    return (
      <section className="panel-vista">
        <div className="aviso">{error || "Cargando el panel de control…"}</div>
        {error && <button className="boton boton-secundario" onClick={() => void cargarControl()}>Reintentar</button>}
      </section>
    );
  }

  const puede = control.puede_controlar;
  const vigentes = detalle?.ajustes.filter((a) => a.estado === "vigente") || [];

  return (
    <section className="panel-vista control-vista">
      {error && <div className="aviso aviso-error" role="alert">{error}</div>}
      {aviso && <div className="aviso aviso-ok" role="status">{aviso}</div>}

      <div className="panel-rejilla-dos">
        <form className="panel-tarjeta" onSubmit={(e) => void alternarPausa(e)}>
          <div className="panel-titulo-fila">
            <h3>Proceso automático</h3>
            <span className={`panel-chip ${control.pausado ? "panel-chip-peligro" : "panel-chip-ok"}`}>{control.pausado ? "Pausado" : "Activo"}</span>
          </div>
          <p className="panel-nota">
            {control.pausado
              ? `Pausado por ${control.actualizado_por?.email || "un usuario"} el ${horaLocal(control.actualizado_en)}: ${control.motivo || "sin motivo"}. Mientras dure la pausa, el worker no toma trabajos automáticos ni cargas manuales nuevas (importaciones); los reprocesos de facturas encolados desde este panel sí se ejecutan.`
              : "El worker sigue reclamando trabajos automáticos y cargas manuales de esta empresa. Los reprocesos de facturas siempre se permiten. Al pausar, también se detienen las cargas manuales nuevas."}
          </p>
          <label className="campo">
            <span>Motivo de {control.pausado ? "reanudar" : "pausar"}</span>
            <input value={motivoPausa} onChange={(e) => setMotivoPausa(e.target.value)} placeholder="Mínimo 3 caracteres" disabled={!puede || ocupado} maxLength={500} />
          </label>
          <button type="submit" className={`boton ${control.pausado ? "boton-petroleo" : "boton-peligro"}`} disabled={!puede || ocupado || motivoPausa.trim().length < 3}>
            {control.pausado ? "Reanudar proceso automático" : "Pausar proceso automático"}
          </button>
          {!puede && <p className="panel-nota">Tu rol es de solo lectura: solo administrador o fiscalista pueden pausar.</p>}
        </form>

        <form className="panel-tarjeta" onSubmit={(e) => void guardarParametros(e)}>
          <div className="panel-titulo-fila">
            <h3>Parámetros seguros de monitoreo</h3>
            <span className="panel-chip">Bitácora</span>
          </div>
          <p className="panel-nota">Solo umbrales de aviso. Los criterios fiscales pendientes no son interruptores de este panel.</p>
          <div className="panel-rejilla-dos">
            <label className="campo">
              <span>Etapa atorada tras (minutos)</span>
              <input type="number" min={5} max={1440} value={umbralEtapa} onChange={(e) => setUmbralEtapa(e.target.value)} disabled={!puede || ocupado} />
            </label>
            <label className="campo">
              <span>Worker sin latido tras (segundos)</span>
              <input type="number" min={15} max={3600} value={umbralWorker} onChange={(e) => setUmbralWorker(e.target.value)} disabled={!puede || ocupado} />
            </label>
          </div>
          <button type="submit" className="boton boton-secundario" disabled={!puede || ocupado}>Guardar parámetros</button>
        </form>
      </div>

      <div className="panel-tarjeta">
        <div className="panel-titulo-fila">
          <h3>Segunda revisión obligatoria antes de cerrar el mes</h3>
          <span className={`panel-chip ${progresoRevision && progresoRevision.faltan === 0 ? "panel-chip-ok" : "panel-chip-alerta"}`}>
            {progresoRevision ? `${progresoRevision.con_segunda_revision} de ${progresoRevision.total}` : "…"}
          </span>
        </div>
        <p className="panel-nota">
          La segunda revisión son dos pasos: el sistema vuelve a auditar la factura y después la confirma una persona distinta de quien dio el primer LISTO.
          Si la factura cambia después de la auditoría del sistema, se repiten los dos pasos. Canceladas y traslados salen aparte y no detienen el cierre.
        </p>
        {progresoRevision?.calendario && (
          <div className="panel-rejilla-dos">
            <div className="panel-tarjeta">
              <strong>Calendario de cierre</strong>
              <p className="panel-nota">
                Fecha prevista: {progresoRevision.calendario.fecha_prevista} · inicia segunda revisión: {progresoRevision.calendario.inicio_segunda_revision} ·
                {" "}{Number(progresoRevision.dias_restantes) < 0 ? `venció hace ${Math.abs(Number(progresoRevision.dias_restantes))} día(s)` : `faltan ${progresoRevision.dias_restantes} día(s)`} · {progresoRevision.calendario.segunda_revision_iniciada ? "ventana abierta" : "ventana aún no abierta"}
                {progresoRevision.calendario.cierre_vencido ? " · cierre vencido con faltantes" : ""}
              </p>
              <p className="panel-nota">
                Por confirmar: {progresoRevision.pendientes_confirmar ?? 0} · en revisión: {progresoRevision.en_revision ?? 0} ·
                {" "}atrasadas: {progresoRevision.atrasadas ?? 0} · excluidas: {progresoRevision.numero_excluidas ?? 0}
              </p>
            </div>
            {puede && (
              <form className="panel-tarjeta" onSubmit={(e) => void guardarCalendario(e)}>
                <strong>Ajustar calendario de este mes</strong>
                <div className="panel-fila-form panel-calendario-form">
                  <label className="campo">
                    <span>Fecha prevista de cierre</span>
                    <input type="date" value={fechaPrevista} onChange={(e) => setFechaPrevista(e.target.value)} disabled={ocupado} />
                  </label>
                  <label className="campo">
                    <span>Días hábiles antes (empresa)</span>
                    <input type="number" min={1} max={30} value={diasHabiles} onChange={(e) => setDiasHabiles(e.target.value)} disabled={ocupado} />
                  </label>
                  <label className="campo">
                    <span>Motivo del cambio</span>
                    <input value={motivoCalendario} onChange={(e) => setMotivoCalendario(e.target.value)} placeholder="Mínimo 5 caracteres" maxLength={500} disabled={ocupado} />
                  </label>
                  <button type="submit" className="boton boton-secundario" disabled={ocupado || motivoCalendario.trim().length < 5}>Guardar calendario</button>
                </div>
                {progresoRevision.calendario && progresoRevision.calendario.segunda_revision_iniciada === false && (
                  <p className="panel-nota">Si mueves la fecha, la ventana se recalcula; nunca hay cierre forzado.</p>
                )}
              </form>
            )}
          </div>
        )}
        <div className="panel-fila-form">
          <label className="campo">
            <span>Año</span>
            <input type="number" min={2000} max={2100} value={anioRevision} onChange={(e) => setAnioRevision(e.target.value)} />
          </label>
          <label className="campo">
            <span>Mes</span>
            <input type="number" min={1} max={12} value={mesRevision} onChange={(e) => setMesRevision(e.target.value)} />
          </label>
          <label className="campo-check">
            <input type="checkbox" checked={soloFaltan} onChange={(e) => setSoloFaltan(e.target.checked)} />
            Solo faltantes
          </label>
        </div>
        {errorRevision && <div className="aviso aviso-error" role="alert">{errorRevision}</div>}
        {progresoRevision && progresoRevision.facturas.length === 0 && (
          <p className="panel-nota">{soloFaltan ? "No faltan segundas revisiones en este periodo." : "No hay facturas en este periodo."}</p>
        )}
        {progresoRevision && progresoRevision.facturas.length > 0 && (
          <div className="tabla-scroll">
            <table className="tabla">
              <thead><tr><th>CFDI</th><th>Fecha</th><th>Estado</th><th>Sistema</th><th>Confirmación</th><th>Motivo de falta</th><th>Acción</th></tr></thead>
              <tbody>
                {progresoRevision.facturas.map((f) => (
                  <tr key={f.uuid_cfdi}>
                    <td><strong>{f.nombre_emisor}</strong><div className="mono subtexto">{f.uuid_cfdi.slice(0, 8)}…</div></td>
                    <td>{horaLocal(f.fecha)}</td>
                    <td><span className={`panel-chip ${f.estado_efectivo === "LISTO" ? "panel-chip-ok" : "panel-chip-alerta"}`}>{ETIQUETAS_ESTADO[f.estado_efectivo] || f.estado_efectivo}</span></td>
                    <td>
                      {f.auditoria_sistema ? (
                        <span title={`Reglas ${f.auditoria_sistema.version_reglas}`}>
                          <span className={`panel-chip ${f.auditoria_sistema.resultado_efectivo === "LISTO" ? "panel-chip-ok" : "panel-chip-alerta"}`}>
                            {f.auditoria_sistema.resultado_efectivo === "LISTO" ? "reauditada" : "bloqueada"}
                          </span>
                          <div className="subtexto">{horaLocal(f.auditoria_sistema.ejecutada_en)} · {f.auditoria_sistema.version_reglas}</div>
                        </span>
                      ) : <span className="panel-chip panel-chip-alerta">falta</span>}
                    </td>
                    <td>
                      {f.segunda_revision ? (
                        <span title={f.segunda_revision.motivo || ""}>
                          <span className="panel-chip panel-chip-ok">corroborada</span>
                          <div className="subtexto">{f.segunda_revision.otorgado_por?.email || f.segunda_revision.origen} · {horaLocal(f.segunda_revision.otorgado_en)}</div>
                        </span>
                      ) : <span className="panel-chip panel-chip-alerta">falta</span>}
                    </td>
                    <td>{f.motivo ? ({
                      sin_auditoria_sistema: "Falta la nueva auditoría del sistema",
                      sin_confirmacion: "Falta la confirmación de otra persona",
                      sin_segunda_revision: "Falta su segundo LISTO",
                      excepcion: "Está en EXCEPCIÓN",
                      en_revision: "En revisión por bloqueo posterior",
                      sin_auditoria: "Sin auditoría o sin terminar",
                    }[f.motivo] || f.motivo) : "—"}</td>
                    <td>
                      {f.falta && f.estado_efectivo === "LISTO" && puede ? (
                        <div className="panel-fila-form">
                          {!f.auditoria_sistema && (
                            <>
                              <input value={motivosSistema[f.uuid_cfdi] || ""} onChange={(e) => setMotivosSistema((m) => ({ ...m, [f.uuid_cfdi]: e.target.value }))} placeholder="Motivo para el sistema (opcional)" aria-label="Motivo de reauditoría" disabled={ocupado} maxLength={500} />
                              <button type="button" className="boton boton-secundario" disabled={ocupado} onClick={() => void reauditarSistema(f.uuid_cfdi)}>Reauditar con el sistema</button>
                            </>
                          )}
                          {f.lista_para_confirmar && f.puede_confirmar && (
                            <>
                              <input value={motivosSegunda[f.uuid_cfdi] || ""} onChange={(e) => setMotivosSegunda((m) => ({ ...m, [f.uuid_cfdi]: e.target.value }))} placeholder={f.requiere_motivo_confirmacion ? "Motivo propio de la segunda persona (obligatorio)" : "Motivo (opcional)"} aria-label="Motivo de segunda revisión" disabled={ocupado} maxLength={500} />
                              <button type="button" className="boton boton-petroleo" disabled={ocupado} onClick={() => void darSegundaRevision(f.uuid_cfdi)}>Confirmar segunda revisión</button>
                            </>
                          )}
                          {f.lista_para_confirmar && !f.puede_confirmar && f.misma_persona_que_primero && (
                            <small>La confirmación debe hacerla otra persona distinta de quien dio el primer LISTO. Si eres la única persona autorizada, el mes no se podrá cerrar hasta que haya otra.</small>
                          )}
                          {f.auditoria_sistema && !f.lista_para_confirmar && <small>La factura cambió o tiene un bloqueo nuevo; el sistema debe reauditarla.</small>}
                        </div>
                      ) : f.falta ? <small>Primero revisa o corrige la factura</small> : <span className="panel-nota">Lista</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {progresoRevision && (progresoRevision.paginas || 0) > 1 && (
              <div className="panel-fila-form">
                <span className="panel-nota">
                  Página {progresoRevision.pagina || 1} de {progresoRevision.paginas}
                  {progresoRevision.paginacion
                    ? ` · mostrando ${progresoRevision.paginacion.desde}–${progresoRevision.paginacion.hasta} de ${progresoRevision.paginacion.total}`
                    : ""}
                </span>
                <button
                  type="button"
                  className="boton boton-secundario"
                  disabled={ocupado || (progresoRevision.pagina || 1) <= 1}
                  onClick={() => setPaginaRevision(Math.max(1, (progresoRevision.pagina || 1) - 1))}
                >Anterior</button>
                <button
                  type="button"
                  className="boton boton-secundario"
                  disabled={ocupado || (progresoRevision.pagina || 1) >= (progresoRevision.paginas || 1)}
                  onClick={() => setPaginaRevision((progresoRevision.pagina || 1) + 1)}
                >Siguiente</button>
              </div>
            )}
          </div>
        )}
        {progresoRevision && (progresoRevision.numero_excluidas || progresoRevision.excluidas?.length || 0) > 0 && (
          <div className="panel-tarjeta">
            <div className="panel-titulo-fila">
              <h3>Excluidas de la segunda revisión</h3>
              <span className="panel-chip">{progresoRevision.numero_excluidas ?? progresoRevision.excluidas?.length}</span>
            </div>
            <p className="panel-nota">Canceladas y traslados no detienen el cierre; salen en esta lista aparte con su motivo.</p>
            <div className="tabla-scroll">
              <table className="tabla">
                <thead><tr><th>CFDI</th><th>Fecha</th><th>Motivo</th></tr></thead>
                <tbody>
                  {(progresoRevision.excluidas || []).map((f) => (
                    <tr key={f.uuid_cfdi}>
                      <td><strong>{f.nombre_emisor}</strong><div className="mono subtexto">{f.uuid_cfdi.slice(0, 8)}…</div></td>
                      <td>{horaLocal(f.fecha)}</td>
                      <td>{f.motivo_exclusion === "cancelada" ? "Cancelada en el SAT" : f.motivo_exclusion === "traslado" ? "Traslado (comprobante T)" : f.motivo_exclusion}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      <div className="panel-tarjeta">
        <div className="panel-titulo-fila">
          <h3>Buscar CFDI para control manual</h3>
          <span className="panel-nota">Se valida en el servidor por empresa y rol.</span>
        </div>
        <form className="panel-fila-form" onSubmit={(e) => { e.preventDefault(); void buscarFactura(); }}>
          <input value={uuid} onChange={(e) => setUuid(e.target.value)} placeholder="UUID del CFDI" aria-label="UUID del CFDI" />
          <button type="submit" className="boton boton-petroleo" disabled={ocupado}>{ocupado ? "Buscando…" : "Abrir CFDI"}</button>
        </form>
        {errorDetalle && <div className="aviso aviso-error" role="alert">{errorDetalle}</div>}
      </div>

      {detalle && (
        <>
          <div className="panel-tarjeta">
            <div className="panel-titulo-fila">
              <h3>Resultado del CFDI</h3>
              <span className="panel-nota">{detalle.factura.nombre_emisor} · {detalle.factura.rfc_emisor} · {detalle.factura.total} {detalle.factura.moneda}</span>
            </div>
            {detalle.periodo_cerrado && (
              <div className="aviso aviso-error" role="alert">
                Periodo {String(detalle.periodo_cerrado.mes).padStart(2, "0")}/{detalle.periodo_cerrado.anio} cerrado (versión {detalle.periodo_cerrado.version}). Reábrelo antes de ajustar o reprocesar.
              </div>
            )}
            {detalle.periodo_cierre?.estado === "no_verificable" && (
              <div className="aviso" role="status">
                <strong>Cierre del periodo: no verificable aquí.</strong> {detalle.periodo_cierre.mensaje || "Confirma en Contabilidad antes de ajustar o reprocesar."}
              </div>
            )}
            {detalle.resultado_efectivo.fuente_estado === "manual" && detalle.resultado_efectivo.estado === "LISTO" && detalle.resultado_automatico?.estado === "EXCEPCION" && (
              <div className="aviso" role="status">
                <strong>LISTO manual:</strong> cuenta como listo en la bandeja y en los paneles, con quién, cuándo y motivo. El resultado automático se conserva como EXCEPCIÓN, el XML no se modifica y, al deshacer el ajuste, el CFDI vuelve a su estado anterior y los conteos se corrigen.
              </div>
            )}
            {detalle.resultado_efectivo.regreso_revision && (
              <div className="aviso aviso-error" role="alert">
                <strong>Regresó a revisión (EXCEPCIÓN).</strong>{" "}
                {detalle.resultado_efectivo.regreso_revision.aviso || "Un bloqueo posterior al LISTO requiere revisión."}
                {(detalle.resultado_efectivo.regreso_revision.bloqueos_detalle || []).length > 0 && (
                  <ul>
                    {(detalle.resultado_efectivo.regreso_revision.bloqueos_detalle || []).map((h, i) => (
                      <li key={`${h.codigo}-${i}`}>{h.gate} · {h.codigo}: {h.mensaje}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            {detalle.resultado_efectivo.cambio_despues_ajuste && !detalle.resultado_efectivo.regreso_revision && (
              <div className="aviso aviso-error" role="alert">
                <strong>Cambio después del ajuste.</strong>{" "}
                {detalle.resultado_efectivo.aviso_cambio_ajuste || `Hay ${detalle.resultado_efectivo.bloqueos_nuevos_despues_ajuste || 0} bloqueo(s) nuevo(s) después del LISTO manual.`}
                {(detalle.resultado_efectivo.bloqueos_nuevos_detalle || []).length > 0 && (
                  <ul>
                    {(detalle.resultado_efectivo.bloqueos_nuevos_detalle || []).map((h, i) => (
                      <li key={`${h.codigo}-${i}`}>{h.gate} · {h.codigo}: {h.mensaje}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            <div className="panel-rejilla-dos">
              <div className="panel-resultado">
                <h4>Resultado automático <span className="panel-chip">Se conserva</span></h4>
                <p><strong>{ETIQUETAS_ESTADO[detalle.resultado_automatico?.estado || "SIN_AUDITORIA"] || detalle.resultado_automatico?.estado || "Sin auditoría"}</strong> · Cuenta: {detalle.resultado_automatico?.cuenta || "Sin asignar"}</p>
                <p className="panel-nota">Ejecutada: {horaLocal(detalle.resultado_automatico?.ejecutada_en)} · {detalle.resultado_automatico?.bloqueos ?? 0} bloqueo(s), {detalle.resultado_automatico?.alertas ?? 0} alerta(s)</p>
              </div>
              <div className="panel-resultado panel-resultado-vigente">
                <h4>Resultado vigente <span className="panel-chip panel-chip-ok">{detalle.resultado_efectivo.vigente === "manual" ? "Manual" : "Automático"}</span></h4>
                <p><strong>{ETIQUETAS_ESTADO[detalle.resultado_efectivo.estado] || detalle.resultado_efectivo.estado}</strong> <small>(fuente: {detalle.resultado_efectivo.fuente_estado})</small></p>
                <p>Cuenta: <strong>{detalle.resultado_efectivo.cuenta || "Sin asignar"}</strong> <small>(fuente: {detalle.resultado_efectivo.fuente_cuenta})</small>{detalle.resultado_efectivo.fuente_cuenta === "manual" && <> <span className="panel-chip panel-chip-alerta">manual</span></>}</p>
              </div>
            </div>
            {detalle.resultado_automatico && detalle.resultado_automatico.hallazgos.length > 0 && (
              <details className="panel-detalle">
                <summary>Ver {detalle.resultado_automatico.hallazgos.length} hallazgo(s) automático(s)</summary>
                <ul className="panel-lista-hallazgos">
                  {detalle.resultado_automatico.hallazgos.map((h) => (
                    <li key={h.id}><span className={`panel-chip panel-chip-${h.gravedad === "BLOQUEO" ? "peligro" : "alerta"}`}>{h.gate} · {h.gravedad}</span> {h.codigo}: {h.mensaje}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>

          {detalle.auditoria_sistema && (
            <div className="aviso">
              <strong>Auditoría del sistema para la segunda revisión:</strong>{" "}
              {detalle.auditoria_sistema.resultado_efectivo || detalle.auditoria_sistema.resultado} · {horaLocal(detalle.auditoria_sistema.ejecutada_en)} · reglas {detalle.auditoria_sistema.version_reglas} · {detalle.auditoria_sistema.estado}
            </div>
          )}
          {detalle.segunda_revision && (
            <div className="aviso aviso-ok">
              <strong>Segundo LISTO vigente:</strong> {detalle.segunda_revision.otorgado_por?.email || detalle.segunda_revision.origen} · {horaLocal(detalle.segunda_revision.otorgado_en)}
              {detalle.segunda_revision.motivo ? ` · ${detalle.segunda_revision.motivo}` : ""}
            </div>
          )}

          {vigentes.length > 0 && (
            <div className="panel-tarjeta">
              <div className="panel-titulo-fila"><h3>Ajustes manuales vigentes</h3><span className="panel-chip panel-chip-ok">{vigentes.length}</span></div>
              {vigentes.map((a) => (
                <div key={a.id} className="panel-ajuste-vigente">
                  <div>
                    <strong>{a.tipo === "resultado" ? "Resultado" : "Clasificación"}: {a.valor_anterior || "—"} → {a.valor_nuevo}</strong>
                    <p className="panel-nota">Motivo: {a.motivo} · {a.creado_por?.email || "usuario"} · {horaLocal(a.creado_en)}</p>
                  </div>
                  <div className="panel-fila-form">
                    <input value={motivosDeshacer[a.id] || ""} onChange={(e) => setMotivosDeshacer((m) => ({ ...m, [a.id]: e.target.value }))} placeholder="Motivo para deshacer" aria-label="Motivo para deshacer" disabled={!puede || ocupado} />
                    <button type="button" className="boton boton-secundario" disabled={!puede || ocupado || (motivosDeshacer[a.id] || "").trim().length < 5} onClick={() => void deshacer(a.id)}>Deshacer</button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="panel-rejilla-dos">
            <form className="panel-tarjeta" onSubmit={(e) => void ajustar(e, "resultado")}>
              <h3>Ajustar resultado a mano</h3>
              <p className="panel-nota">No modifica el XML ni borra la auditoría automática; queda en bitácora con motivo.</p>
              <label className="campo">
                <span>Resultado vigente</span>
                <select value={valorResultado} onChange={(e) => setValorResultado(e.target.value)} disabled={!puede || ocupado}>
                  <option value="LISTO">LISTO</option>
                  <option value="EXCEPCION">EXCEPCION</option>
                </select>
              </label>
              <label className="campo">
                <span>Motivo obligatorio</span>
                <input value={motivoResultado} onChange={(e) => setMotivoResultado(e.target.value)} placeholder="Explica por qué cambia el resultado" disabled={!puede || ocupado} maxLength={500} />
              </label>
              <button type="submit" className="boton boton-petroleo" disabled={!puede || ocupado || motivoResultado.trim().length < 5}>Guardar ajuste de resultado</button>
            </form>

            <form className="panel-tarjeta" onSubmit={(e) => void ajustar(e, "clasificacion")}>
              <h3>Ajustar clasificación a mano</h3>
              <p className="panel-nota">Se guarda la clasificación automática y la manual; se muestra cuál está vigente.</p>
              <label className="campo">
                <span>Cuenta o clasificación manual</span>
                <input value={valorClasificacion} onChange={(e) => setValorClasificacion(e.target.value)} placeholder="Ej. 610.01 Servicios" disabled={!puede || ocupado} maxLength={120} />
              </label>
              <label className="campo">
                <span>Motivo obligatorio</span>
                <input value={motivoClasificacion} onChange={(e) => setMotivoClasificacion(e.target.value)} placeholder="Explica la clasificación manual" disabled={!puede || ocupado} maxLength={500} />
              </label>
              <button type="submit" className="boton boton-petroleo" disabled={!puede || ocupado || motivoClasificacion.trim().length < 5 || !valorClasificacion.trim()}>Guardar ajuste de clasificación</button>
            </form>
          </div>

          <form className="panel-tarjeta" onSubmit={(e) => void reprocesar(e)}>
            <div className="panel-titulo-fila">
              <h3>Reprocesar CFDI desde una etapa</h3>
              <span className="panel-chip">No pisa ajustes manuales</span>
            </div>
            <p className="panel-nota">Vuelve a auditar la factura desde la etapa elegida; conserva el XML y el ajuste manual vigente.</p>
            <div className="panel-rejilla-dos">
              <label className="campo">
                <span>Desde la etapa</span>
                <select value={desdeEtapa} onChange={(e) => setDesdeEtapa(e.target.value)} disabled={!puede || ocupado}>
                  {ETAPAS.map((etapa) => <option key={etapa} value={etapa}>{NOMBRES_ETAPA[etapa] || etapa}</option>)}
                </select>
              </label>
              <label className="campo">
                <span>Motivo obligatorio</span>
                <input value={motivoReproceso} onChange={(e) => setMotivoReproceso(e.target.value)} placeholder="Mínimo 5 caracteres" disabled={!puede || ocupado} maxLength={500} />
              </label>
            </div>
            <button type="submit" className="boton boton-petroleo" disabled={!puede || ocupado || motivoReproceso.trim().length < 5}>Encolar reproceso</button>
          </form>
        </>
      )}

      <div className="panel-tarjeta">
        <div className="panel-titulo-fila"><h3>Reprocesos recientes</h3><span className="panel-nota">Los ejecuta el worker.</span></div>
        {control.reprocesos.length === 0 && <p className="panel-nota">Todavía no hay reprocesos encolados.</p>}
        {control.reprocesos.length > 0 && (
          <div className="tabla-scroll">
            <table className="tabla">
              <thead><tr><th>CFDI</th><th>Desde</th><th>Estado</th><th>Motivo</th><th>Creado</th></tr></thead>
              <tbody>
                {control.reprocesos.map((t) => (
                  <tr key={t.id}>
                    <td className="mono">{(t.parametros.uuid_cfdi || "").slice(0, 8)}…</td>
                    <td>{NOMBRES_ETAPA[t.parametros.desde_etapa || ""] || t.parametros.desde_etapa}</td>
                    <td><span className={`panel-chip ${t.estado === "terminado" ? "panel-chip-ok" : t.estado === "fallido" ? "panel-chip-peligro" : "panel-chip-alerta"}`}>{ETIQUETAS_ESTADO[t.estado] || t.estado}</span>{t.error && <small> · {t.error}</small>}</td>
                    <td>{t.parametros.motivo}</td>
                    <td>{horaLocal(t.creado_en)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel-tarjeta">
        <div className="panel-titulo-fila"><h3>Últimos ajustes manuales</h3><span className="panel-nota">Con quién, cuándo, antes, después y motivo.</span></div>
        {ajustesHistorial.length === 0 && <p className="panel-nota">Todavía no hay ajustes manuales registrados.</p>}
        {ajustesHistorial.length > 0 && (
          <div className="tabla-scroll">
            <table className="tabla">
              <thead><tr><th>CFDI</th><th>Tipo</th><th>Antes → después</th><th>Estado</th><th>Motivo</th><th>Cuándo</th></tr></thead>
              <tbody>
                {ajustesHistorial.map((a) => (
                  <tr key={a.id}>
                    <td className="mono">{a.factura_uuid.slice(0, 8)}…</td>
                    <td>{a.tipo}</td>
                    <td>{a.valor_anterior || "—"} → {a.valor_nuevo}</td>
                    <td><span className={`panel-chip ${a.estado === "vigente" ? "panel-chip-ok" : "panel-chip"}`}>{a.estado}</span></td>
                    <td>{a.motivo}</td>
                    <td>{horaLocal(a.creado_en)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
