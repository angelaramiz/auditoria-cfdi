import { FormEvent, useEffect, useState } from "react";
import { fechaHora, pedir } from "./api";
import { claseEstado, dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type SolicitudSat = {
  id: string;
  tipo: string;
  anio: number;
  mes: number;
  estado: string;
  origen: string;
  id_solicitud_pac: string | null;
  codigo: string | null;
  mensaje: string | null;
  intentos: number;
  reintentos_error: number;
  ultimo_error: string | null;
  paquetes_procesados: string[];
  resumen: null | {
    paquetes: number;
    paquetes_totales: number;
    archivos: number;
    encolados: number;
    duplicados: number;
    ignorados: number;
  };
  proxima_revision_en: string | null;
  creado_en: string | null;
  actualizado_en: string | null;
  terminado_en: string | null;
};

type ProgramacionSat = {
  activa: boolean;
  dia_mes: number;
  hora: string;
  zona_horaria: string;
  origen: string;
  actualizado_en: string | null;
  proxima_ejecucion: string | null;
};

type ConsultaEstatus = {
  id: string;
  estado: string;
  estado_anterior: string | null;
  codigo: string | null;
  mensaje: string | null;
  consultado_por: string | null;
  consultado_en: string;
};

type HistorialEstatus = {
  uuid_cfdi: string;
  estatus_sat: string;
  consultas: ConsultaEstatus[];
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

function etiquetaPeriodo(mes: number, anio: number): string {
  return `${MESES[mes - 1] || mes} ${anio}`;
}

export default function SatVista({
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
  const [version, setVersion] = useState(0);
  const [solicitudes, setSolicitudes] = useState<SolicitudSat[]>([]);
  const [pacModo, setPacModo] = useState("no_configurado");
  const [programacion, setProgramacion] = useState<ProgramacionSat | null>(null);
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [tipo, setTipo] = useState("recibidas");
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [creando, setCreando] = useState(false);
  const [accionandoId, setAccionandoId] = useState("");
  const [progActiva, setProgActiva] = useState(false);
  const [progDia, setProgDia] = useState(1);
  const [progHora, setProgHora] = useState("08:00");
  const [guardandoProg, setGuardandoProg] = useState(false);
  const [uuidEstatus, setUuidEstatus] = useState("");
  const [historial, setHistorial] = useState<HistorialEstatus | null>(null);
  const [consultando, setConsultando] = useState(false);

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    Promise.all([
      pedir<{ solicitudes: SolicitudSat[]; pac_modo: string }>(servidor, token, "/api/v1/sat/descargas?limite=100"),
      pedir<{ programacion: ProgramacionSat; pac_modo: string }>(servidor, token, "/api/v1/sat/programacion"),
    ])
      .then(([descargas, prog]) => {
        if (!activo) return;
        setSolicitudes(descargas.solicitudes);
        setPacModo(prog.pac_modo || descargas.pac_modo);
        setProgramacion(prog.programacion);
        setProgActiva(prog.programacion.activa);
        setProgDia(prog.programacion.dia_mes);
        setProgHora(prog.programacion.hora);
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, recarga, version]);

  const hayActivas = solicitudes.some((s) => s.estado === "pendiente" || s.estado === "en_proceso");
  useEffect(() => {
    if (!hayActivas) return;
    let activo = true;
    const timer = window.setInterval(() => {
      pedir<{ solicitudes: SolicitudSat[]; pac_modo: string }>(servidor, token, "/api/v1/sat/descargas?limite=100")
        .then((datos) => {
          if (!activo) return;
          setSolicitudes(datos.solicitudes);
          setPacModo(datos.pac_modo);
        })
        .catch(() => undefined);
    }, 4000);
    return () => {
      activo = false;
      window.clearInterval(timer);
    };
  }, [hayActivas, servidor, token]);

  const pacListo = pacModo === "simulado" || pacModo === "sat";

  async function crearDescarga(evento: FormEvent) {
    evento.preventDefault();
    setCreando(true);
    setMensaje("");
    try {
      const datos = await pedir<{ solicitud: SolicitudSat }>(servidor, token, "/api/v1/sat/descargas", {
        method: "POST",
        body: JSON.stringify({ tipo, anio: Number(anio), mes: Number(mes) }),
      });
      informar(`Descarga solicitada: ${datos.solicitud.tipo} de ${etiquetaPeriodo(datos.solicitud.mes, datos.solicitud.anio)}. El worker la procesa en segundo plano.`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setCreando(false);
    }
  }

  async function ejecutarAccion(solicitudId: string, accion: "reintentar" | "cancelar", exito: string) {
    setAccionandoId(`${solicitudId}-${accion}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/sat/descargas/${solicitudId}/${accion}`, { method: "POST" });
      informar(exito);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionandoId("");
    }
  }

  async function guardarProgramacion(evento: FormEvent) {
    evento.preventDefault();
    setGuardandoProg(true);
    setMensaje("");
    try {
      const datos = await pedir<{ programacion: ProgramacionSat }>(servidor, token, "/api/v1/sat/programacion", {
        method: "PUT",
        body: JSON.stringify({ activa: progActiva, dia_mes: Number(progDia), hora: progHora }),
      });
      setProgramacion(datos.programacion);
      setProgActiva(datos.programacion.activa);
      setProgDia(datos.programacion.dia_mes);
      setProgHora(datos.programacion.hora);
      informar(
        datos.programacion.activa
          ? `Descarga automática activada: día ${datos.programacion.dia_mes} a las ${datos.programacion.hora} (${datos.programacion.zona_horaria}).`
          : "Descarga automática mensual pausada.",
      );
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoProg(false);
    }
  }

  async function verHistorial() {
    const uuid = uuidEstatus.trim();
    if (!uuid) {
      informar("Escribe el UUID del CFDI para consultar su estatus.", "error");
      return;
    }
    setConsultando(true);
    setMensaje("");
    try {
      const datos = await pedir<HistorialEstatus>(servidor, token, `/api/v1/sat/estatus/${encodeURIComponent(uuid)}`);
      setHistorial(datos);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setConsultando(false);
    }
  }

  async function consultarEstatus() {
    const uuid = uuidEstatus.trim();
    if (!uuid) {
      informar("Escribe el UUID del CFDI para consultar su estatus.", "error");
      return;
    }
    setConsultando(true);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/sat/estatus/${encodeURIComponent(uuid)}`, { method: "POST" });
      const datos = await pedir<HistorialEstatus>(servidor, token, `/api/v1/sat/estatus/${encodeURIComponent(uuid)}`);
      setHistorial(datos);
      informar(`Estatus consultado con el PAC: ${datos.estatus_sat}.`);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setConsultando(false);
    }
  }

  return (
    <>
      <section className="panel">
        <div className="filtros">
          <div className="acciones-fila">
            <strong>Descarga SAT</strong>
            <span className={pacListo ? "chip chip-ok" : "chip chip-warn"}>
              {pacModo === "sat" ? "SAT directo (e.firma)" : pacModo.replace("_", " ")}
            </span>
            <span className="subtexto">
              {pacModo === "sat"
                ? "Descarga masiva directa del SAT con la e.firma de la empresa guardada en la bóveda."
                : pacModo === "simulado"
                  ? "Proveedor simulado para desarrollo y pruebas; el modo real es AUDITORIA_PAC_MODO=sat."
                  : "El servicio de descarga no está listo. Configura AUDITORIA_PAC_MODO=simulado o sat."}
            </span>
          </div>
          <button className="boton boton-secundario" onClick={() => setVersion((v) => v + 1)} disabled={cargando}>
            {cargando ? "Actualizando." : "Refrescar SAT"}
          </button>
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        <div className="rejilla-dos">
          <form className="tarjeta-form" onSubmit={crearDescarga}>
            <h3 className="subtitulo">Solicitar descarga de un mes</h3>
            <p className="nota">Pide al SAT los CFDI emitidos o recibidos de un mes calendario. El worker consulta y descarga los paquetes; las facturas ya descargadas no se duplican por UUID.</p>
            <div className="fila-tres">
              <label>
                Sentido
                <select value={tipo} onChange={(e) => setTipo(e.target.value)}>
                  <option value="recibidas">Recibidas</option>
                  <option value="emitidas">Emitidas</option>
                </select>
              </label>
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
            {!puedeEditar && <p className="nota">Tu rol es de solo lectura: no puedes solicitar descargas.</p>}
            <button className="boton boton-primario" type="submit" disabled={!puedeEditar || !pacListo || creando}>
              {creando ? "Solicitando." : "Solicitar descarga"}
            </button>
          </form>

          <form className="tarjeta-form" onSubmit={guardarProgramacion}>
            <h3 className="subtitulo">Descarga automática mensual</h3>
            <p className="nota">Cada mes, en la fecha y hora local elegidas, el worker pide el mes anterior completo (emitidas y recibidas).</p>
            <div className="fila-tres">
              <label className="campo-check">
                <input type="checkbox" checked={progActiva} disabled={!puedeEditar || guardandoProg} onChange={(e) => setProgActiva(e.target.checked)} />
                Activa
              </label>
              <label>
                Día del mes
                <select value={progDia} disabled={!puedeEditar || guardandoProg} onChange={(e) => setProgDia(Number(e.target.value))}>
                  {Array.from({ length: 28 }, (_, i) => i + 1).map((dia) => (
                    <option key={dia} value={dia}>{dia}</option>
                  ))}
                </select>
              </label>
              <label>
                Hora local
                <input type="time" value={progHora} disabled={!puedeEditar || guardandoProg} onChange={(e) => setProgHora(e.target.value)} />
              </label>
            </div>
            <p className="nota">
              Zona: <strong>{programacion?.zona_horaria || "America/Mexico_City"}</strong>.{" "}
              {programacion?.activa && programacion.proxima_ejecucion
                ? `Próxima ejecución: ${fechaHora(programacion.proxima_ejecucion)}.`
                : "Sin próxima ejecución mientras esté inactiva."}
            </p>
            <button className="boton boton-secundario" type="submit" disabled={!puedeEditar || guardandoProg}>
              {guardandoProg ? "Guardando." : "Guardar programación"}
            </button>
          </form>
        </div>
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">Solicitudes de descarga</h3>
        <div className="tabla-envoltura">
          <table className="tabla">
            <thead>
              <tr>
                <th>Periodo</th>
                <th>Sentido</th>
                <th>Estado</th>
                <th>Origen</th>
                <th>Resultado</th>
                <th>Actualizado</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {solicitudes.map((s) => (
                <tr key={s.id}>
                  <td><strong>{etiquetaPeriodo(s.mes, s.anio)}</strong><div className="mono subtexto">{s.id_solicitud_pac || "sin id PAC"}</div></td>
                  <td>{s.tipo}</td>
                  <td>
                    <span className={claseEstado(s.estado)}>{s.estado.replace("_", " ")}</span>
                    {s.reintentos_error > 0 && <div className="subtexto">{s.reintentos_error} reintento(s)</div>}
                  </td>
                  <td><span className={s.origen === "programada" ? "chip chip-warn" : "chip chip-muted"}>{s.origen}</span></td>
                  <td>
                    {s.resumen ? (
                      <span className="subtexto">
                        {s.resumen.archivos} archivo(s) · {s.resumen.encolados} encolado(s) · {s.resumen.duplicados} duplicado(s)
                        {s.resumen.ignorados > 0 ? ` · ${s.resumen.ignorados} ignorado(s)` : ""}
                      </span>
                    ) : s.mensaje ? (
                      <span className="subtexto">{s.mensaje}</span>
                    ) : null}
                    {s.ultimo_error && <div className="aviso aviso-error aviso-mini">{s.ultimo_error}</div>}
                    <div className="subtexto">{s.intentos} paso(s)</div>
                  </td>
                  <td>
                    {fechaHora(s.actualizado_en || s.creado_en)}
                    {s.proxima_revision_en && <div className="subtexto">Próxima: {fechaHora(s.proxima_revision_en)}</div>}
                  </td>
                  <td>
                    {puedeEditar && (s.estado === "pendiente" || s.estado === "en_proceso") && (
                      <button
                        className="boton boton-fantasma"
                        disabled={accionandoId !== ""}
                        onClick={() => ejecutarAccion(s.id, "cancelar", "Descarga cancelada.")}
                      >
                        {accionandoId === `${s.id}-cancelar` ? "Cancelando." : "Cancelar"}
                      </button>
                    )}
                    {puedeEditar && (s.estado === "error" || s.estado === "rechazada" || s.estado === "vencida") && (
                      <button
                        className="boton boton-secundario"
                        disabled={accionandoId !== ""}
                        onClick={() => ejecutarAccion(s.id, "reintentar", "Descarga reencolada para reintento.")}
                      >
                        {accionandoId === `${s.id}-reintentar` ? "Reintentando." : "Reintentar"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!cargando && solicitudes.length === 0 && (
            <div className="vacio">
              <strong>No hay descargas todavía.</strong>
              <span>Solicita un mes arriba o activa la descarga automática mensual.</span>
            </div>
          )}
        </div>
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">Estatus de un CFDI</h3>
        <p className="nota">Consulta el estatus de una factura ya descargada en la empresa. Cada consulta queda en el historial y actualiza el estatus local.</p>
        <div className="filtros">
          <div className="buscador">
            <input
              value={uuidEstatus}
              onChange={(e) => setUuidEstatus(e.target.value)}
              placeholder="UUID del CFDI, por ejemplo 11111111-1111-1111-1111-111111111111"
              className="mono"
            />
          </div>
          <div className="acciones-fila">
            <button className="boton boton-secundario" onClick={() => void verHistorial()} disabled={consultando}>
              Ver historial
            </button>
            {puedeEditar && (
              <button className="boton boton-primario" onClick={() => void consultarEstatus()} disabled={consultando || !pacListo}>
                {consultando ? "Consultando." : "Consultar con PAC"}
              </button>
            )}
          </div>
        </div>
        {historial && (
          <div className="bloque-estatus">
            <div className="acciones-fila">
              <span className="mono">{historial.uuid_cfdi}</span>
              <span className={claseEstado(historial.estatus_sat)}>{historial.estatus_sat}</span>
            </div>
            {historial.consultas.length === 0 ? (
              <p className="nota">Sin consultas al PAC para esta factura.</p>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Consultado</th>
                      <th>Estado</th>
                      <th>Anterior</th>
                      <th>Código</th>
                      <th>Mensaje</th>
                    </tr>
                  </thead>
                  <tbody>
                    {historial.consultas.map((c) => (
                      <tr key={c.id}>
                        <td>{fechaHora(c.consultado_en)}</td>
                        <td><span className={claseEstado(c.estado)}>{c.estado.replace("_", " ")}</span></td>
                        <td>{c.estado_anterior || "-"}</td>
                        <td className="mono">{c.codigo || "-"}</td>
                        <td>{c.mensaje || "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
        {!puedeEditar && <p className="nota">Tu rol es de solo lectura: puedes ver el historial, pero no consultar con el PAC.</p>}
      </section>
    </>
  );
}
