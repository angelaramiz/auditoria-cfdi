import { useEffect, useState } from "react";
import { Excepcion, fechaCorta, pedir } from "./api";
import { claseEstado, mensajeDe } from "./comun";

function Importe({ valor, moneda }: { valor: string; moneda: string }) {
  return (
    <span className="importe">
      <small>{moneda}</small> {valor}
    </span>
  );
}

/**
 * Excepciones integradas en Facturas: la bandeja conserva sus filtros, notas
 * y acciones sin vivir como sección aparte del menú.
 */
export default function ExcepcionesPanel({
  servidor,
  token,
  rol,
  recarga,
  alAbrirFactura,
  alActualizar,
}: {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
  alAbrirFactura: (uuid: string) => void;
  alActualizar?: () => void;
}) {
  const [abierto, setAbierto] = useState(false);
  const [filtroEstado, setFiltroEstado] = useState("abierto");
  const [filtroCausante, setFiltroCausante] = useState("");
  const [excepciones, setExcepciones] = useState<Excepcion[]>([]);
  const [totalLista, setTotalLista] = useState(0);
  const [totalAbiertas, setTotalAbiertas] = useState<number | null>(null);
  const [errorAbiertas, setErrorAbiertas] = useState(false);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState("");
  const [avisoOk, setAvisoOk] = useState("");
  const [version, setVersion] = useState(0);
  const [notas, setNotas] = useState<Record<number, string>>({});
  const [guardando, setGuardando] = useState<number | null>(null);
  const puedeEditar = rol === "administrador" || rol === "fiscalista";

  useEffect(() => {
    let activo = true;
    setCargando(true);
    setError("");
    const params = new URLSearchParams();
    if (filtroEstado !== "todos") params.set("estado", filtroEstado);
    if (filtroCausante) params.set("causante", filtroCausante);
    pedir<{ excepciones: Excepcion[]; total?: number }>(servidor, token, `/api/v1/excepciones?${params.toString()}`)
      .then((datos) => {
        if (!activo) return;
        setExcepciones(datos.excepciones);
        setTotalLista(typeof datos.total === "number" ? datos.total : datos.excepciones.length);
      })
      .catch((fallo) => {
        if (!activo) return;
        setExcepciones([]);
        setTotalLista(0);
        setError(mensajeDe(fallo));
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, filtroEstado, filtroCausante, recarga, version]);

  useEffect(() => {
    // El contador del botón siempre cuenta las abiertas con el total del
    // servidor, sin depender del filtro que esté viendo el panel.
    let activo = true;
    pedir<{ excepciones: Excepcion[]; total?: number }>(servidor, token, "/api/v1/excepciones?estado=abierto&limite=1")
      .then((datos) => {
        if (!activo) return;
        setTotalAbiertas(typeof datos.total === "number" ? datos.total : datos.excepciones.length);
        setErrorAbiertas(false);
      })
      .catch(() => {
        if (!activo) return;
        setTotalAbiertas(null);
        setErrorAbiertas(true);
      });
    return () => {
      activo = false;
    };
  }, [servidor, token, recarga, version]);

  async function actualizarExcepcion(id: number, estado: string) {
    setGuardando(id);
    setError("");
    setAvisoOk("");
    try {
      const nota = (notas[id] || "").trim();
      await pedir(servidor, token, `/api/v1/excepciones/${id}`, {
        method: "PATCH",
        body: JSON.stringify(nota ? { estado, nota } : { estado }),
      });
      setAvisoOk("Excepción actualizada.");
      setVersion((valor) => valor + 1);
      alActualizar?.();
    } catch (fallo) {
      setError(mensajeDe(fallo));
    } finally {
      setGuardando(null);
    }
  }

  const etiquetaContador = errorAbiertas
    ? "Excepciones: no se pudo consultar"
    : `Excepciones por atender (${totalAbiertas === null ? "…" : totalAbiertas})`;
  const textoLectura = errorAbiertas
    ? "No se pudo consultar el número de excepciones abiertas."
    : totalAbiertas === null
      ? "Consultando el número de excepciones abiertas."
      : `${totalAbiertas} ${totalAbiertas === 1 ? "excepción abierta" : "excepciones abiertas"}.`;

  return (
    <section className={`panel excepciones-embebidas${abierto ? " abierto" : ""}`} aria-label="Excepciones integradas en Facturas">
      <div className="integrada-cabecera">
        <div>
          <h3>Excepciones</h3>
          <p className="subtexto">Bloqueos y alertas por atender, revisar o resolver, dentro de Facturas.</p>
        </div>
        <button
          type="button"
          className="boton boton-secundario boton-pequeno"
          aria-expanded={abierto}
          title={etiquetaContador}
          onClick={() => setAbierto((valor) => !valor)}
        >
          {abierto ? "Ocultar excepciones" : etiquetaContador}
        </button>
      </div>
      <span className="solo-lectores" role="status" aria-live="polite">{textoLectura}</span>

      {abierto && (
        <div className="integrada-cuerpo">
          {avisoOk && <div className="aviso aviso-info" role="status">{avisoOk}</div>}
          <div className="filtros excepciones-filtros">
            <div className="grupo-chips">
              {[
                ["abierto", "Abiertas"],
                ["en_revision", "En revisión"],
                ["resuelto", "Resueltas"],
                ["aceptado", "Aceptadas"],
                ["todos", "Todas"],
              ].map(([valor, etiqueta]) => (
                <button
                  key={valor}
                  type="button"
                  className={filtroEstado === valor ? "chip-filtro activo" : "chip-filtro"}
                  onClick={() => setFiltroEstado(valor)}
                >
                  {etiqueta}
                </button>
              ))}
            </div>
            <select
              value={filtroCausante}
              onChange={(evento) => setFiltroCausante(evento.target.value)}
              className="select"
              aria-label="Filtrar excepciones por responsable"
            >
              <option value="">Todos los responsables</option>
              <option value="proveedor">Proveedor</option>
              <option value="interno">Interno</option>
              <option value="fiscalista">Fiscalista</option>
              <option value="sistema">Sistema</option>
            </select>
          </div>
          {error && <div className="aviso aviso-error" role="alert">{error}</div>}
          {totalLista > excepciones.length && (
            <p className="subtexto">
              Mostrando {excepciones.length} de {totalLista} excepción(es); acota con los filtros o el responsable.
            </p>
          )}
          {cargando && excepciones.length === 0 && !error && (
            <div className="vacio"><strong>Consultando excepciones…</strong></div>
          )}
          {!cargando && !error && excepciones.length === 0 && (
            <div className="vacio">
              <strong>Sin excepciones en este estado.</strong>
              <span>Buen momento para revisar la bandeja o tomar un café.</span>
            </div>
          )}
          <div className="excepciones">
            {excepciones.map((x) => (
              <article key={x.id} className="excepcion-card">
                <div className="excepcion-cabecera">
                  <div className="excepcion-titulo">
                    <span className={claseEstado(x.gravedad)}>{x.gravedad}</span>
                    <strong className="mono">{x.codigo}</strong>
                    <span className="chip chip-muted">{x.gate}</span>
                    <span className={claseEstado(x.estado)}>{x.estado.replace("_", " ")}</span>
                  </div>
                  <button type="button" className="boton boton-fantasma" onClick={() => alAbrirFactura(x.factura.uuid_cfdi)}>
                    Abrir factura →
                  </button>
                </div>
                <p className="excepcion-mensaje">{x.mensaje}</p>
                <div className="excepcion-factura">
                  <span><strong>{x.factura.nombre_emisor}</strong> · {x.factura.uuid_cfdi.slice(0, 8)}… · {fechaCorta(x.factura.fecha)}</span>
                  <Importe valor={x.factura.total} moneda={x.factura.moneda} />
                </div>
                <dl className="excepcion-datos">
                  <div><dt>Esperado</dt><dd>{x.esperado || "—"}</dd></div>
                  <div><dt>Encontrado</dt><dd>{x.encontrado || "—"}</dd></div>
                  <div><dt>Causante</dt><dd>{x.causante || "—"}</dd></div>
                  {x.accion && <div><dt>Acción</dt><dd>{x.accion}</dd></div>}
                  {x.nota && <div><dt>Nota</dt><dd>{x.nota}</dd></div>}
                </dl>
                {puedeEditar && (
                  <div className="acciones-excepcion">
                    <input
                      placeholder="Nota para el expediente (opcional)"
                      aria-label={`Nota para la excepción ${x.codigo}`}
                      value={notas[x.id] || ""}
                      onChange={(evento) => setNotas({ ...notas, [x.id]: evento.target.value })}
                    />
                    <button type="button" className="boton boton-secundario" disabled={guardando === x.id} onClick={() => void actualizarExcepcion(x.id, "en_revision")}>
                      En revisión
                    </button>
                    <button type="button" className="boton boton-primario" disabled={guardando === x.id} onClick={() => void actualizarExcepcion(x.id, "resuelto")}>
                      Resolver
                    </button>
                  </div>
                )}
              </article>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
