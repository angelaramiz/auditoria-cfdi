import { useEffect, useState } from "react";
import { pedir } from "./api";
import { dosDigitos, mensajeDe } from "./comun";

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

const OPCIONES_VEREDICTO: Array<{ etiqueta: string; clave: string; tono: string }> = [
  { etiqueta: "Verificado", clave: "verificado", tono: "ok" },
  { etiqueta: "Parcial", clave: "parcial", tono: "alerta" },
  { etiqueta: "Con contradicciones", clave: "con_contradicciones", tono: "peligro" },
  { etiqueta: "No verificable", clave: "no_verificable", tono: "neutro" },
  { etiqueta: "Sin verificar", clave: "sin_verificar", tono: "neutro" },
];

const SIMBOLO_TONO: Record<string, string> = {
  ok: "✓",
  alerta: "!",
  peligro: "×",
  neutro: "–",
};

/**
 * Resumen de Fuente de verdad del mismo periodo elegido en la hoja de
 * Facturas. Cada conteo filtra la hoja por ese veredicto; el botón de la
 * hoja y el panel usan el mismo criterio del servidor.
 */
export default function FuenteVerdadPeriodo({
  servidor,
  token,
  rol,
  recarga,
  alActualizar,
  anio,
  mes,
  filtroVerdad,
  alElegirVerdad,
}: {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
  alActualizar?: () => void;
  anio: string;
  mes: string;
  filtroVerdad: string;
  alElegirVerdad: (etiqueta: string) => void;
}) {
  const puedeVerificar = rol === "administrador" || rol === "fiscalista" || rol === "auditor";
  const anioLimpio = anio.trim();
  const mesNumero = mes ? Number(mes) : NaN;
  const periodoValido =
    /^(19|20|21)\d{2}$/.test(anioLimpio) && Number.isInteger(mesNumero) && mesNumero >= 1 && mesNumero <= 12;
  const anioNumero = Number(anioLimpio);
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
    if (!periodoValido) {
      setResumen(null);
      setCargando(false);
      setMensaje("");
      return;
    }
    let activo = true;
    setCargando(true);
    pedir<Resumen>(servidor, token, `/api/v1/verdad/resumen?anio=${anioNumero}&mes=${mesNumero}`)
      .then((datos) => {
        if (!activo) return;
        setResumen(datos);
        setMensajeTipo("info");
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
  }, [servidor, token, periodoValido, anioNumero, mesNumero, recarga, version]);

  async function verificarPeriodo() {
    if (!periodoValido) return;
    setVerificando(true);
    setMensaje("");
    try {
      const datos = await pedir<Resumen>(servidor, token, "/api/v1/verdad/periodo/verificar", {
        method: "POST",
        body: JSON.stringify({ anio: anioNumero, mes: mesNumero }),
      });
      setResumen(datos);
      setMensajeTipo("info");
      setMensaje(`Periodo ${dosDigitos(mesNumero)}/${anioNumero} verificado contra las fuentes disponibles: ${datos.facturas} factura(s).`);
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
  const filtroNormalizado = filtroVerdad.trim().toLowerCase();

  return (
    <details className="panel fuente-verdad-periodo">
      <summary>
        <strong>Fuente de verdad del periodo</strong>
        {!periodoValido ? (
          <span className="subtexto">Elige Mes y Año en los filtros de arriba</span>
        ) : resumen ? (
          <span className="fuente-verdad-chips">
            {OPCIONES_VEREDICTO.map((opcion) => {
              const cantidad = resumen.veredictos[opcion.clave] || 0;
              const activo = filtroNormalizado === opcion.etiqueta.toLowerCase();
              return (
                <button
                  key={opcion.clave}
                  type="button"
                  className={`chip chip-${opcion.tono === "peligro" ? "bad" : opcion.tono === "alerta" ? "warn" : opcion.tono === "ok" ? "ok" : "muted"} fuente-verdad-chip${activo ? " activo" : ""}`}
                  aria-pressed={activo}
                  title={`Conteo del mes completo; al pulsar filtra la hoja por Fuente de verdad: ${opcion.etiqueta}`}
                  onClick={(evento) => {
                    evento.preventDefault();
                    evento.stopPropagation();
                    alElegirVerdad(opcion.etiqueta);
                  }}
                >
                  <span aria-hidden="true">{SIMBOLO_TONO[opcion.tono]}</span> {opcion.etiqueta} {cantidad}
                </button>
              );
            })}
          </span>
        ) : (
          <span className="subtexto">{cargando ? "Consultando…" : "Abre para revisar el resumen"}</span>
        )}
      </summary>
      <div className="integrada-cuerpo">
        {!periodoValido ? (
          <p className="nota">
            Elige Mes y Año en los filtros de la hoja para consultar la Fuente de verdad del mismo periodo.
          </p>
        ) : (
          <>
            <div className="filtros">
              <span className="chip chip-muted">Periodo {dosDigitos(mesNumero)}/{anioNumero}</span>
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
                  Los conteos de arriba son del <strong>mes completo</strong> elegido en la hoja; al pulsar uno se suma a los demás filtros activos de la hoja, por eso lo visible puede ser menos que el conteo.
                  Un hecho «no verificable» significa que falta una fuente o no se pudo comprobar; no es una acusación.
                  Para revisar una factura, ábrela desde la hoja.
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
                Si un sello del timbre queda «no verificable» por un PAC sin certificado, agrega su archivo público .cer a la carpeta de certificados SAT.
              </p>
            )}
          </details>
        )}
      </div>
    </details>
  );
}
