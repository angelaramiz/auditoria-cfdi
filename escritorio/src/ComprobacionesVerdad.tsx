import { useEffect, useRef, useState } from "react";
import { fechaHora, pedir } from "./api";
import { mensajeDe } from "./comun";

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

/**
 * Comprobaciones (Fuente de verdad) integradas en el expediente de Facturas.
 * Contrasta cada hecho con la fuente de mayor autoridad y permite verificar,
 * descartar como falso positivo o reabrir según el rol.
 */
export default function ComprobacionesVerdad({
  servidor,
  token,
  rol,
  uuid,
  recarga,
  alActualizar,
  veredictoLista,
  alAvisar,
}: {
  servidor: string;
  token: string;
  rol: string;
  uuid: string;
  recarga: number;
  alActualizar?: () => void;
  veredictoLista?: string;
  alAvisar?: (texto: string) => void;
}) {
  const puedeRevisar = rol === "administrador" || rol === "fiscalista";
  const puedeVerificar = puedeRevisar || rol === "auditor";
  const [expediente, setExpediente] = useState<Expediente | null>(null);
  const [filtro, setFiltro] = useState("");
  const [cargando, setCargando] = useState(false);
  const [verificando, setVerificando] = useState("");
  const [motivos, setMotivos] = useState<Record<string, string>>({});
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [avisoCambio, setAvisoCambio] = useState("");
  const [version, setVersion] = useState(0);
  const avisosCambioRef = useRef<Set<string>>(new Set());
  const alActualizarRef = useRef(alActualizar);
  const alAvisarRef = useRef(alAvisar);
  const veredictoListaRef = useRef(veredictoLista);
  alActualizarRef.current = alActualizar;
  alAvisarRef.current = alAvisar;
  veredictoListaRef.current = veredictoLista;

  useEffect(() => {
    setMensaje("");
    setMensajeTipo("info");
    setAvisoCambio("");
    setFiltro("");
    setMotivos({});
  }, [uuid]);

  useEffect(() => {
    let activo = true;
    setCargando(true);
    pedir<Expediente>(servidor, token, `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}`)
      .then((datos) => {
        if (!activo) return;
        setExpediente(datos);
        const previo = veredictoListaRef.current || "sin_verificar";
        if (datos.veredicto !== previo) {
          const marca = `${uuid}:${previo}->${datos.veredicto}`;
          if (!avisosCambioRef.current.has(marca)) {
            avisosCambioRef.current.add(marca);
            const etiquetaPrevia = NOMBRE_VEREDICTO[previo] || previo;
            const etiquetaNueva = NOMBRE_VEREDICTO[datos.veredicto] || datos.veredicto;
            const texto = `El resultado de Fuente de verdad cambió de ${etiquetaPrevia} a ${etiquetaNueva}. La lista y los conteos se actualizaron.`;
            setAvisoCambio(texto);
            alAvisarRef.current?.(`La factura ${uuid.slice(0, 8)}… cambió de resultado en Fuente de verdad; la lista y los conteos se actualizaron.`);
            alActualizarRef.current?.();
          }
        }
      })
      .catch((fallo) => {
        if (!activo) return;
        setExpediente(null);
        setMensajeTipo("error");
        setMensaje(mensajeDe(fallo));
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, uuid, recarga, version]);

  async function verificarFactura() {
    setVerificando("factura");
    setMensaje("");
    try {
      const datos = await pedir<Expediente>(
        servidor,
        token,
        `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/verificar`,
        { method: "POST" },
      );
      setExpediente(datos);
      setMensajeTipo("info");
      setMensaje(`Expediente recalculado: ${NOMBRE_VEREDICTO[datos.veredicto] || datos.veredicto}.`);
      alActualizar?.();
    } catch (fallo) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(fallo));
    } finally {
      setVerificando("");
    }
  }

  async function descartar(clave: string) {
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
        servidor,
        token,
        `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/hechos/${encodeURIComponent(clave)}/descartar`,
        { method: "POST", body: JSON.stringify({ motivo }) },
      );
      setExpediente(datos.expediente);
      setMotivos((actual) => ({ ...actual, [clave]: "" }));
      setMensajeTipo("info");
      setMensaje("Contradicción descartada con motivo; queda en la bitácora firmada y vence si cambia la evidencia.");
      alActualizar?.();
    } catch (fallo) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(fallo));
    } finally {
      setVerificando("");
    }
  }

  async function reabrir(clave: string) {
    setVerificando(`reabrir:${clave}`);
    setMensaje("");
    try {
      const datos = await pedir<{ expediente: Expediente; hecho: Hecho }>(
        servidor,
        token,
        `/api/v1/verdad/facturas/${encodeURIComponent(uuid)}/hechos/${encodeURIComponent(clave)}/descarte`,
        { method: "DELETE" },
      );
      setExpediente(datos.expediente);
      setMensajeTipo("info");
      setMensaje("Contradicción reabierta: el descarte quedó inactivo.");
      alActualizar?.();
    } catch (fallo) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(fallo));
    } finally {
      setVerificando("");
    }
  }

  const hechosVisibles = (expediente?.hechos || []).filter((hecho) => !filtro || hecho.veredicto === filtro);

  return (
    <section className="comprobaciones-verdad" aria-label="Comprobaciones de Fuente de verdad">
      <div className="comprobaciones-cabecera">
        <div>
          <h3>Comprobaciones (Fuente de verdad)</h3>
          <p className="nota">
            Contrasta cada hecho con la fuente de mayor autoridad. No decide por sí sola Listo o Excepción.
          </p>
        </div>
        {expediente && (
          <button
            type="button"
            className="boton boton-secundario boton-pequeno"
            onClick={() => void verificarFactura()}
            disabled={verificando === "factura" || !puedeVerificar}
            title={!puedeVerificar ? "Tu rol es de solo lectura" : "Vuelve a contrastar los hechos de esta factura"}
          >
            {verificando === "factura" ? "Verificando…" : "Verificar factura"}
          </button>
        )}
      </div>

      {avisoCambio && <div className="aviso aviso-info" role="status">{avisoCambio}</div>}
      {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}

      {cargando && !expediente && <div className="vacio"><strong>Cargando expediente de verdad…</strong></div>}

      {expediente && (
        <>
          <div className="comprobaciones-resumen">
            <div>
              <h4 className="subtitulo sin-margen">
                Expediente <span className="mono">{expediente.factura_uuid}</span>
              </h4>
              <div className="comprobaciones-veredicto">
                <span className={claseVeredicto(expediente.veredicto)}>
                  {NOMBRE_VEREDICTO[expediente.veredicto] || expediente.veredicto}
                </span>
                <span className="subtexto">
                  {expediente.total_hechos} hechos · calculado {fechaHora(expediente.calculado_en)}
                </span>
              </div>
            </div>
            <div className="grupo-chips">
              {[
                ["", `Todos (${expediente.hechos.length})`],
                ["contradicho", `Contradichos (${expediente.contradictorios})`],
                ["no_verificable", `No verificables (${expediente.no_verificables})`],
                ["confirmado", `Confirmados (${expediente.confirmados})`],
                ["consistente", `Consistentes (${expediente.consistentes})`],
                ["descartado", `Descartados (${expediente.descartados})`],
              ].map(([valor, etiqueta]) => (
                <button
                  key={valor}
                  type="button"
                  className={filtro === valor ? "chip-filtro activo" : "chip-filtro"}
                  onClick={() => setFiltro(valor)}
                >
                  {etiqueta}
                </button>
              ))}
            </div>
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
                      onChange={(evento) => setMotivos((actual) => ({ ...actual, [hecho.clave]: evento.target.value }))}
                      placeholder="Motivo del descarte como falso positivo (10 a 500 caracteres)"
                      aria-label={`Motivo para descartar ${hecho.clave}`}
                    />
                    <button
                      type="button"
                      className="boton boton-secundario"
                      onClick={() => void descartar(hecho.clave)}
                      disabled={verificando === `descarte:${hecho.clave}`}
                    >
                      {verificando === `descarte:${hecho.clave}` ? "Guardando…" : "Descartar como falso positivo"}
                    </button>
                  </div>
                )}
                {hecho.veredicto === "descartado" && puedeRevisar && (
                  <div className="verdad-descarte">
                    <button
                      type="button"
                      className="boton boton-fantasma"
                      onClick={() => void reabrir(hecho.clave)}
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
            <p className="nota">
              {puedeVerificar
                ? "Tu rol es de solo lectura: puedes verificar, pero solo administrador o fiscalista descartan contradicciones."
                : "Tu rol es de solo lectura: no puedes verificar ni descartar contradicciones."}
            </p>
          )}
        </>
      )}
    </section>
  );
}
