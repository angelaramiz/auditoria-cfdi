import type { ExplicacionEstado } from "./api";
import { EtiquetaEstado } from "./comun";

/**
 * «Por qué quedó así»: explicación en palabras de contador armada con lo que
 * decide el estado efectivo. No usa contradicciones de Fuente de verdad como
 * causa; ésas viven en Comprobaciones.
 */
export default function ExplicacionEstadoBloque({
  explicacion,
}: {
  explicacion?: ExplicacionEstado;
}) {
  const estado = explicacion?.estado || "SIN_AUDITORIA";
  const tono = estado === "LISTO" ? "ok" : estado === "EXCEPCION" ? "peligro" : "neutro";
  const etiqueta = estado === "LISTO" ? "Listo" : estado === "EXCEPCION" ? "Excepción" : "Sin auditoría";
  const items = explicacion?.items || [];

  return (
    <section className={`porque-caso porque-estado-${tono}`} aria-label="Por qué quedó así">
      <div className="porque-cabecera">
        <div>
          <h3>Por qué quedó así</h3>
          <p className="nota">Causas que deciden el estado efectivo, en orden. Sin texto generado por IA.</p>
        </div>
        <EtiquetaEstado valor={estado} tono={tono} etiqueta={etiqueta} />
      </div>
      {items.length === 0 ? (
        <p className="aviso">Falta la explicación del estado; no se inventa una causa.</p>
      ) : (
        <ol className="porque-items">
          {items.map((item, indice) => (
            <li key={`${item.tipo}-${item.codigo || indice}`} className={`porque-item porque-${item.tipo}`}>
              <strong>{item.titulo}</strong>
              <p>{item.texto}</p>
              {item.detalles && Object.keys(item.detalles).length > 0 && (
                <dl className="porque-detalles">
                  {Object.entries(item.detalles).map(([clave, valor]) => (
                    <div key={clave}>
                      <dt>{clave}</dt>
                      <dd>{valor}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
