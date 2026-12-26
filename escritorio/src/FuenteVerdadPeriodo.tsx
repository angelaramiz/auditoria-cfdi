import { useEffect, useState } from "react";
import { pedir } from "./api";
import { dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type Resumen = {
  periodo: { anio: number; mes: number; desde: string; hasta: string };
  facturas: number;
  veredictos: Record<string, number>;
  hechos: { total: number; confirmados: number; consistentes: number; contradictorios: number; no_verificables: number; descartados: number };
  faltantes_por_clave: Record<string, number>;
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

/**
 * Resumen de Fuente de verdad del periodo dentro de Facturas. No repite la
 * lista de facturas: cada factura abre sus comprobaciones desde la hoja.
 */
export default function FuenteVerdadPeriodo({
  servidor,
  token,
  rol,
  recarga,
  alActualizar,
}: {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
  alActualizar?: () => void;
}) {
  const inicial = periodoAnterior();
  const puedeVerificar = rol === "administrador" || rol === "fiscalista" || rol === "auditor";
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [resumen, setResumen] = useState<Resumen | null>(null);
  const [fuentes, setFuentes] = useState<Fuentes | null>(null);
  const [cargando, setCargando] = useState(false);
  const [verificando, setVerificando] = useState(false);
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
      .catch((fallo) => {
        if (!activo) return;
        setResumen(null);
        setMensajeTipo("error");
        setMensaje(mensajeDe(fallo));
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga, version]);

  async function verificarPeriodo() {
    setVerificando(true);
    setMensaje("");
    try {
      const datos = await pedir<Resumen>(servidor, token, "/api/v1/verdad/periodo/verificar", {
        method: "POST",
        body: JSON.stringify({ anio, mes }),
      });
      setResumen(datos);
      setMensajeTipo("info");
      setMensaje(`Periodo ${dosDigitos(mes)}/${anio} verificado contra las fuentes disponibles: ${datos.facturas} factura(s).`);
      setVersion((valor) => valor + 1);
      alActualizar?.();
    } catch (fallo) {
      setMensajeTipo("error");
      setMensaje(mensajeDe(fallo));
    } finally {
      setVerificando(false);
    }
  }

  const faltantes = Object.entries(resumen?.faltantes_por_clave || {}).sort((a, b) => b[1] - a[1]);

  return (
    <details className="panel fuente-verdad-periodo">
      <summary>
        <strong>Fuente de verdad del periodo</strong>
        {resumen ? (
          <span className="fuente-verdad-chips">
            <span className="chip chip-ok">Verificadas {resumen.veredictos.verificado || 0}</span>
            <span className="chip chip-warn">Parciales {resumen.veredictos.parcial || 0}</span>
            <span className="chip chip-bad">Con contradicciones {resumen.veredictos.con_contradicciones || 0}</span>
            <span className="chip chip-muted">No verificables {resumen.veredictos.no_verificable || 0}</span>
          </span>
        ) : (
          <span className="subtexto">{cargando ? "Consultando…" : "Abre para revisar el resumen"}</span>
        )}
      </summary>
      <div className="integrada-cuerpo">
        <div className="filtros">
          <div className="fila-tres filtro-periodo">
            <label>
              Mes
              <select value={mes} onChange={(evento) => { setMes(Number(evento.target.value)); setMensaje(""); }}>
                {MESES.map((nombre, indice) => (
                  <option key={nombre} value={indice + 1}>{nombre}</option>
                ))}
              </select>
            </label>
            <label>
              Año
              <input type="number" min={2000} max={2100} value={anio} onChange={(evento) => { setAnio(Number(evento.target.value)); setMensaje(""); }} />
            </label>
          </div>
          {puedeVerificar && (
            <button type="button" className="boton boton-primario" onClick={() => void verificarPeriodo()} disabled={verificando || cargando}>
              {verificando ? "Verificando…" : "Verificar periodo"}
            </button>
          )}
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {resumen && (
          <>
            <div className="resumen-factura">
              <div><span>Facturas del mes</span><strong>{resumen.facturas}</strong></div>
              <div><span>Hechos confirmados</span><strong>{resumen.hechos.confirmados}</strong></div>
              <div><span>Hechos consistentes</span><strong>{resumen.hechos.consistentes}</strong></div>
              <div><span>Contradicciones abiertas</span><strong>{resumen.hechos.contradictorios}</strong></div>
              <div><span>No verificables</span><strong>{resumen.hechos.no_verificables}</strong></div>
              <div><span>Descartados (falsos positivos)</span><strong>{resumen.hechos.descartados}</strong></div>
            </div>
            <p className="nota">
              Periodo {dosDigitos(resumen.periodo.mes)}/{resumen.periodo.anio} ({resumen.periodo.desde} a {resumen.periodo.hasta}).
              Un hecho «no verificable» significa que falta una fuente o no se pudo comprobar; no es una acusación.
              El causante dice de quién es la falla cuando sí hay contradicción. Para revisar una factura, ábrela desde la hoja.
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
        {fuentes && (
          <details className="fuentes-jerarquia">
            <summary>Jerarquía de fuentes de verdad y certificados cargados</summary>
            <div className="tabla-envoltura espacio-arriba">
              <table className="tabla tabla-compacta">
                <thead>
                  <tr><th>Orden</th><th>Fuente</th><th>Qué decide</th></tr>
                </thead>
                <tbody>
                  {fuentes.autoridades.map((autoridad, indice) => (
                    <tr key={autoridad.clave}>
                      <td>{indice + 1}</td>
                      <td><strong>{autoridad.nombre}</strong> <span className="mono subtexto">{autoridad.clave}</span></td>
                      <td>Rango {autoridad.rango}: cuando dos fuentes discrepan sobre el mismo hecho, manda la de mayor rango.</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {fuentes.certificados_sat && (
              <p className="nota">
                Hojas oficiales del SAT cargadas: CFDI 4.0 {fuentes.certificados_sat.xslt_cfdi_disponible ? "sí" : "no"}, timbre 1.1 {fuentes.certificados_sat.xslt_tfd_disponible ? "sí" : "no"}.
                Certificados públicos de timbrado cargados: {Object.keys(fuentes.certificados_sat.certificados_timbrado).join(", ") || "ninguno"};
                autoridades raíz del SAT: {fuentes.certificados_sat.raices_sat}.
              </p>
            )}
          </details>
        )}
      </div>
    </details>
  );
}
