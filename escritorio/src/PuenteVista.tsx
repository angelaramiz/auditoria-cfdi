import { FormEvent, useEffect, useState } from "react";
import { pedir } from "./api";
import { dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type Clave = {
  id: string;
  servicio: string;
  etiqueta: string;
  activo: boolean;
  creado_en: string | null;
  usado_en: string | null;
};

type Conexion = {
  id: string;
  servicio_remoto: string;
  url: string;
  activo: boolean;
  sincronizado_en: string | null;
  ultimo_resultado: Record<string, unknown> | null;
  actualizado_en: string | null;
};

type EstadoPuente = {
  servicio: string;
  nombre: string;
  par: string;
  par_nombre: string;
  claves: Clave[];
  conexiones: Conexion[];
};

type Props = { servidor: string; token: string; rol: string; recarga: number };

function fechaHoraCorta(iso: string | null): string {
  if (!iso) return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  return fecha.toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" });
}

function resumenResultado(guardado: Record<string, unknown> | null): string[] {
  if (!guardado) return [];
  const resultado = (guardado.resultado || {}) as Record<string, any>;
  const lineas: string[] = [];
  if (typeof resultado.facturas_nuevas === "number") {
    lineas.push(`Facturas nuevas: ${resultado.facturas_nuevas}`);
    lineas.push(`Facturas actualizadas: ${resultado.facturas_actualizadas ?? 0}`);
    lineas.push(`Conceptos recibidos: ${resultado.conceptos ?? 0}`);
    for (const prep of (resultado.contabilidad || []) as Array<Record<string, any>>) {
      lineas.push(
        `Periodo ${dosDigitos(Number(prep.mes))}/${prep.anio}: ${prep.preguntas_abiertas ?? 0} pregunta(s) abierta(s), ${prep.pendientes ?? 0} pendiente(s)` +
          (prep.cola_en_cero ? " · cola en cero" : ""),
      );
    }
  }
  if (typeof resultado.facturas === "number" && resultado.verdad) {
    const verdad = resultado.verdad as Record<string, any>;
    lineas.push(`Facturas contables recibidas: ${resultado.facturas}`);
    const veredictos = (verdad.veredictos || {}) as Record<string, number>;
    lineas.push(
      `Verdad recalculada en ${verdad.facturas ?? 0} factura(s): ${veredictos.verificado ?? 0} verificadas, ` +
        `${veredictos.parcial ?? 0} parciales, ${veredictos.con_contradicciones ?? 0} con contradicciones`,
    );
  }
  const resumen = (resultado.resumen_contable || resultado.resumen || {}) as Record<string, any>;
  if (typeof resumen.pendientes === "number") lineas.push(`Pendientes contables del mes: ${resumen.pendientes}`);
  if (typeof resumen.alertas === "number") lineas.push(`Alertas fiscales del mes: ${resumen.alertas}`);
  return lineas;
}

export default function PuenteVista({ servidor, token, rol, recarga }: Props) {
  const puedeAdministrar = rol === "administrador";
  const [estado, setEstado] = useState<EstadoPuente | null>(null);
  const [cargando, setCargando] = useState(false);
  const [ocupado, setOcupado] = useState("");
  const [mensaje, setMensaje] = useState("");
  const [esError, setEsError] = useState(false);
  const [etiqueta, setEtiqueta] = useState("");
  const [tokenNuevo, setTokenNuevo] = useState("");
  const [url, setUrl] = useState("");
  const [tokenPar, setTokenPar] = useState("");
  const inicial = periodoAnterior();
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [ultimo, setUltimo] = useState<Record<string, unknown> | null>(null);

  function avisar(texto: string, error = false) {
    setMensaje(texto);
    setEsError(error);
  }

  async function cargar() {
    setCargando(true);
    try {
      const datos = await pedir<EstadoPuente>(servidor, token, "/api/v1/puente/estado");
      setEstado(datos);
      const conexion = datos.conexiones[0];
      if (conexion) {
        setUrl((actual) => actual || conexion.url);
        setUltimo((actual) => actual || conexion.ultimo_resultado || null);
      }
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setCargando(false);
    }
  }

  useEffect(() => {
    void cargar();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [servidor, token, recarga]);

  async function generarClave(evento: FormEvent) {
    evento.preventDefault();
    if (!puedeAdministrar) return;
    setOcupado("clave");
    setTokenNuevo("");
    try {
      const clave = await pedir<{ token: string }>(servidor, token, "/api/v1/puente/claves", {
        method: "POST",
        body: JSON.stringify({ etiqueta: etiqueta.trim() }),
      });
      setTokenNuevo(clave.token);
      setEtiqueta("");
      avisar("Token de enlace generado. Cópialo ahora: no se vuelve a mostrar.");
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setOcupado("");
    }
  }

  async function revocar(id: string) {
    if (!puedeAdministrar) return;
    setOcupado(`revocar-${id}`);
    try {
      await pedir(servidor, token, `/api/v1/puente/claves/${id}`, { method: "DELETE" });
      avisar("Clave de enlace revocada.");
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setOcupado("");
    }
  }

  async function guardarConexion(evento: FormEvent) {
    evento.preventDefault();
    if (!puedeAdministrar || !estado) return;
    setOcupado("conexion");
    try {
      await pedir(servidor, token, "/api/v1/puente/conexiones", {
        method: "PUT",
        body: JSON.stringify({ servicio_remoto: estado.par, url: url.trim(), token: tokenPar.trim() }),
      });
      setTokenPar("");
      avisar(`Conexión con ${estado.par_nombre} guardada.`);
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setOcupado("");
    }
  }

  async function quitarConexion() {
    if (!puedeAdministrar || !estado) return;
    setOcupado("quitar");
    try {
      await pedir(servidor, token, `/api/v1/puente/conexiones/${estado.par}`, { method: "DELETE" });
      setUltimo(null);
      avisar("Conexión eliminada.");
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setOcupado("");
    }
  }

  async function sincronizar() {
    if (!puedeAdministrar || !estado) return;
    setOcupado("sincronizar");
    try {
      const guardado = await pedir<Record<string, unknown>>(servidor, token, "/api/v1/puente/sincronizar", {
        method: "POST",
        body: JSON.stringify({ anio, mes }),
      });
      setUltimo(guardado);
      avisar(`Periodo ${dosDigitos(mes)}/${anio} sincronizado con ${estado.par_nombre}.`);
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), true);
    } finally {
      setOcupado("");
    }
  }

  if (!estado && cargando) {
    return (
      <section className="panel">
        <div className="vacio"><strong>Cargando estado del puente.</strong></div>
      </section>
    );
  }

  if (!estado) {
    return (
      <section className="panel">
        {mensaje && <div className={esError ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        <div className="vacio"><strong>No se pudo leer el estado del puente.</strong></div>
      </section>
    );
  }

  const conexion = estado.conexiones[0] || null;
  const lineasUltimo = resumenResultado(ultimo);

  return (
    <>
      <section className="panel">
        <p className="nota sin-margen">
          <strong>{estado.nombre}</strong> tiene su propia base, su worker y su escritorio. Su servicio par es{" "}
          <strong>{estado.par_nombre}</strong>. El puente es opcional: cada servicio opera solo; cuando se conectan,
          comparten las facturas verificadas y la base contable del mes.
        </p>
        {!puedeAdministrar && (
          <p className="nota">Tu rol es de solo lectura: puedes ver el estado, pero no generar tokens, conectar ni sincronizar.</p>
        )}
      </section>

      {mensaje && <div className={esError ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}

      <section className="panel separado">
        <h3 className="subtitulo">1. Lo que comparte {estado.nombre}</h3>
        <p className="nota">
          Genera un token para esta empresa y pégalo en <strong>{estado.par_nombre}</strong> → Puente → Conexión con{" "}
          {estado.nombre}. El token se muestra una sola vez; aquí solo queda su huella.
        </p>
        {estado.claves.length === 0 ? (
          <div className="vacio">
            <strong>Sin tokens de enlace.</strong>
            <span>Genera el primero para que {estado.par_nombre} pueda leer los datos de esta empresa.</span>
          </div>
        ) : (
          <div className="tabla-envoltura">
            <table className="tabla tabla-compacta">
              <thead>
                <tr><th>Etiqueta</th><th>Creado</th><th>Último uso</th><th>Estado</th><th></th></tr>
              </thead>
              <tbody>
                {estado.claves.map((c) => (
                  <tr key={c.id}>
                    <td><strong>{c.etiqueta}</strong></td>
                    <td>{fechaHoraCorta(c.creado_en)}</td>
                    <td>{c.usado_en ? fechaHoraCorta(c.usado_en) : "Todavía no se usa"}</td>
                    <td>
                      <span className={c.activo ? "chip chip-ok" : "chip chip-muted"}>{c.activo ? "Activa" : "Revocada"}</span>
                    </td>
                    <td className="der">
                      {c.activo && puedeAdministrar && (
                        <button
                          className="boton boton-fantasma"
                          disabled={ocupado !== ""}
                          onClick={() => void revocar(c.id)}
                        >
                          Revocar
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {puedeAdministrar && (
          <form className="filtros espacio-arriba" onSubmit={(e) => void generarClave(e)}>
            <label>
              Etiqueta
              <input
                value={etiqueta}
                onChange={(e) => setEtiqueta(e.target.value)}
                placeholder="Ej. Contabilidad de la empresa"
                maxLength={80}
                disabled={ocupado !== ""}
              />
            </label>
            <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>
              {ocupado === "clave" ? "Generando…" : "Generar token de enlace"}
            </button>
          </form>
        )}
        {tokenNuevo && (
          <div className="aviso aviso-info espacio-arriba">
            <strong>Token de enlace (se muestra una sola vez):</strong>
            <div><code className="mono token-enlace">{tokenNuevo}</code></div>
            <span>
              Cópialo y pégalo en {estado.par_nombre} → Puente → Conexión con {estado.nombre}.
            </span>
          </div>
        )}
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">2. Conexión con {estado.par_nombre}</h3>
        {conexion ? (
          <p className="nota">
            <span className="chip chip-ok">Conectado</span> {conexion.url} · Última sincronización:{" "}
            {fechaHoraCorta(conexion.sincronizado_en)}.
          </p>
        ) : (
          <p className="nota">
            <span className="chip chip-muted">Sin conectar</span> Pega aquí la URL del servicio de {estado.par_nombre} y
            el token que generaste allá.
          </p>
        )}
        {puedeAdministrar && (
          <form className="filtros" onSubmit={(e) => void guardarConexion(e)}>
            <label>
              URL de {estado.par_nombre}
              <input
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://…"
                spellCheck={false}
                disabled={ocupado !== ""}
              />
            </label>
            <label>
              Token de enlace de {estado.par_nombre}
              <input
                type="password"
                value={tokenPar}
                onChange={(e) => setTokenPar(e.target.value)}
                placeholder="Pega el token que generaste allá"
                autoComplete="off"
                disabled={ocupado !== ""}
              />
            </label>
            <div className="acciones-fila">
              <button className="boton boton-primario" type="submit" disabled={ocupado !== "" || !url.trim() || !tokenPar.trim()}>
                {ocupado === "conexion" ? "Guardando…" : "Guardar conexión"}
              </button>
              {conexion && (
                <button className="boton boton-fantasma" type="button" disabled={ocupado !== ""} onClick={() => void quitarConexion()}>
                  Quitar conexión
                </button>
              )}
            </div>
          </form>
        )}

        {conexion && puedeAdministrar && (
          <div className="filtros espacio-arriba">
            <div className="fila-tres filtro-periodo">
              <label>
                Mes
                <select value={mes} onChange={(e) => setMes(Number(e.target.value))} disabled={ocupado !== ""}>
                  {["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"].map(
                    (nombre, i) => (
                      <option key={nombre} value={i + 1}>{nombre}</option>
                    ),
                  )}
                </select>
              </label>
              <label>
                Año
                <input
                  type="number"
                  min={2000}
                  max={2100}
                  value={anio}
                  onChange={(e) => setAnio(Number(e.target.value))}
                  disabled={ocupado !== ""}
                />
              </label>
            </div>
            <button className="boton boton-primario" type="button" disabled={ocupado !== ""} onClick={() => void sincronizar()}>
              {ocupado === "sincronizar" ? "Sincronizando…" : "Sincronizar periodo"}
            </button>
          </div>
        )}

        {ultimo && (
          <>
            <p className="nota espacio-arriba">
              Último resultado: periodo {dosDigitos(Number(ultimo.mes))}/{String(ultimo.anio)} ·{" "}
              {fechaHoraCorta(typeof ultimo.sincronizado_en === "string" ? ultimo.sincronizado_en : null)}
            </p>
            {lineasUltimo.length > 0 ? (
              <ul className="lista-resultado-puente">
                {lineasUltimo.map((linea, i) => (
                  <li key={i}>{linea}</li>
                ))}
              </ul>
            ) : (
              <p className="nota">La última sincronización no devolvió detalle.</p>
            )}
          </>
        )}
      </section>
    </>
  );
}
