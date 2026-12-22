import { KeyboardEvent, ReactNode, useRef, useState } from "react";
import "./hoja.css";

export type FilaHoja = Record<string, any>;

export type ColumnaHoja = {
  clave: string;
  etiqueta: string;
  alinear?: "izq" | "der" | "centro";
  ancho?: number;
  envolver?: boolean;
  render?: (fila: FilaHoja, indice: number) => ReactNode;
  valor?: (fila: FilaHoja, indice: number) => string;
};

export type CeldaPie = {
  contenido: ReactNode;
  colSpan?: number;
  alinear?: "izq" | "der" | "centro";
} | null;

type Props = {
  columnas: ColumnaHoja[];
  filas: FilaHoja[];
  filaClave: (fila: FilaHoja, indice: number) => string;
  titulo?: string;
  descripcion?: ReactNode;
  className?: string;
  pie?: CeldaPie[];
  buscador?: boolean;
  textoVacio?: ReactNode;
  alturaMaxima?: number;
  claseFila?: (fila: FilaHoja, indice: number) => string;
};

function letraColumna(indice: number): string {
  let n = indice;
  let letra = "";
  while (n >= 0) {
    letra = String.fromCharCode(65 + (n % 26)) + letra;
    n = Math.floor(n / 26) - 1;
  }
  return letra;
}

function normalizarTexto(texto: string): string {
  return texto.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

function valorCelda(columna: ColumnaHoja, fila: FilaHoja, indice: number): string {
  if (columna.valor) return columna.valor(fila, indice) || "";
  const valor = fila[columna.clave];
  if (valor === null || valor === undefined) return "";
  return typeof valor === "string" ? valor : String(valor);
}

async function copiarTexto(texto: string): Promise<boolean> {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(texto);
      return true;
    }
  } catch {
    // Se intenta el respaldo con textarea.
  }
  try {
    const area = document.createElement("textarea");
    area.value = texto;
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

/**
 * Hoja de cálculo ligera para mostrar tablas de detalle contable como una
 * cuadrícula tipo Excel: letras de columna, números de fila, encabezado fijo,
 * selección de celda con flechas, búsqueda y copia en TSV para pegar en Excel.
 */
export default function HojaCalculo({
  columnas,
  filas,
  filaClave,
  titulo,
  descripcion,
  className,
  pie,
  buscador = true,
  textoVacio,
  alturaMaxima = 520,
  claseFila,
}: Props) {
  const [busqueda, setBusqueda] = useState("");
  const [seleccion, setSeleccion] = useState<{ f: number; c: number } | null>(null);
  const [aviso, setAviso] = useState("");
  const envolturaRef = useRef<HTMLDivElement | null>(null);

  const letras = columnas.map((_, i) => letraColumna(i));
  const consulta = normalizarTexto(busqueda.trim());
  const visibles = filas
    .map((fila, i) => ({ fila, i }))
    .filter(({ fila, i }) => {
      if (!consulta) return true;
      return columnas.some((columna) => normalizarTexto(valorCelda(columna, fila, i)).includes(consulta));
    });
  const sel = seleccion && seleccion.f < visibles.length && seleccion.c < columnas.length ? seleccion : null;
  const filaSel = sel ? visibles[sel.f] : null;

  function seleccionar(f: number, c: number) {
    setSeleccion({ f, c });
    setAviso("");
    envolturaRef.current?.focus({ preventScroll: true });
  }

  async function copiarHoja() {
    const encabezado = columnas.map((c) => c.etiqueta.replace(/[\t\n]+/g, " ")).join("\t");
    const lineas = visibles.map(({ fila, i }) =>
      columnas.map((c) => valorCelda(c, fila, i).replace(/[\t\n]+/g, " ")).join("\t"),
    );
    const ok = await copiarTexto([encabezado, ...lineas].join("\n"));
    setAviso(ok ? `Hoja copiada: ${visibles.length} fila(s) × ${columnas.length} columna(s) en TSV.` : "No se pudo copiar la hoja.");
  }

  function alTeclado(evento: KeyboardEvent<HTMLDivElement>) {
    if ((evento.ctrlKey || evento.metaKey) && evento.key.toLowerCase() === "c") {
      if (!sel || !filaSel) return;
      evento.preventDefault();
      const valor = valorCelda(columnas[sel.c], filaSel.fila, filaSel.i);
      void copiarTexto(valor).then((ok) => setAviso(ok ? `Celda ${letras[sel.c]}${sel.f + 1} copiada.` : "No se pudo copiar la celda."));
      return;
    }
    if (!sel) return;
    const movimiento: Record<string, [number, number]> = {
      ArrowUp: [-1, 0],
      ArrowDown: [1, 0],
      ArrowLeft: [0, -1],
      ArrowRight: [0, 1],
    };
    const paso = movimiento[evento.key];
    if (!paso) return;
    evento.preventDefault();
    const f = Math.min(visibles.length - 1, Math.max(0, sel.f + paso[0]));
    const c = Math.min(columnas.length - 1, Math.max(0, sel.c + paso[1]));
    setSeleccion({ f, c });
    setAviso("");
  }

  return (
    <div className="hoja-bloque">
      <div className="hoja-barra">
        <div className="hoja-titulo">
          {titulo && <strong>{titulo}</strong>}
          {descripcion && <span className="hoja-descripcion">{descripcion}</span>}
        </div>
        <div className="hoja-acciones">
          {buscador && (
            <input
              className="hoja-buscar"
              value={busqueda}
              onChange={(evento) => {
                setBusqueda(evento.target.value);
                setSeleccion(null);
                setAviso("");
              }}
              placeholder="Buscar en la hoja…"
              aria-label="Buscar en la hoja"
            />
          )}
          <span className="hoja-dimensiones" aria-live="polite">
            {visibles.length === filas.length
              ? `${filas.length} fila(s) × ${columnas.length} columna(s)`
              : `${visibles.length} de ${filas.length} fila(s) × ${columnas.length} columna(s)`}
          </span>
          <button
            type="button"
            className="boton boton-secundario boton-pequeno"
            onClick={() => void copiarHoja()}
            disabled={visibles.length === 0}
            title="Copia las celdas visibles en formato TSV para pegarlas en Excel o Google Sheets"
          >
            Copiar hoja
          </button>
        </div>
      </div>

      <div
        className="hoja-envoltura"
        ref={envolturaRef}
        tabIndex={0}
        onKeyDown={alTeclado}
        role="region"
        aria-label={titulo || "Hoja de cálculo"}
        style={{ maxHeight: alturaMaxima }}
      >
        <table className={className ? `hoja-calculo ${className}` : "hoja-calculo"} role="grid" aria-label={titulo || "Hoja de cálculo"}>
          <thead>
            <tr className="hoja-letras" aria-hidden="true">
              <th className="hoja-esquina"></th>
              {letras.map((letra) => (
                <th key={letra}>{letra}</th>
              ))}
            </tr>
            <tr className="hoja-etiquetas">
              <th className="hoja-esquina" scope="col" title="Número de fila">
                #
              </th>
              {columnas.map((columna) => (
                <th
                  key={columna.clave}
                  scope="col"
                  className={columna.alinear === "der" ? "der" : columna.alinear === "centro" ? "centro" : undefined}
                  style={columna.ancho ? { minWidth: `${columna.ancho}px` } : undefined}
                  title={columna.etiqueta}
                >
                  {columna.etiqueta}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visibles.length === 0 ? (
              <tr className="hoja-vacia">
                <td colSpan={columnas.length + 1}>
                  {filas.length === 0 ? textoVacio || "Sin datos para mostrar." : "Ningún renglón coincide con la búsqueda."}
                </td>
              </tr>
            ) : (
              visibles.map(({ fila, i }, fv) => {
                const clase = claseFila ? claseFila(fila, i) : "";
                return (
                  <tr key={filaClave(fila, i)} className={clase || undefined}>
                    <th scope="row" className="hoja-num">
                      {fv + 1}
                    </th>
                    {columnas.map((columna, ci) => {
                      const esSel = sel !== null && sel.f === fv && sel.c === ci;
                      const contenido = columna.render ? columna.render(fila, i) : valorCelda(columna, fila, i);
                      const clases = [
                        columna.alinear === "der" ? "der" : columna.alinear === "centro" ? "centro" : "",
                        columna.envolver ? "hoja-envuelve" : "",
                        esSel ? "hoja-celda-sel" : "",
                      ]
                        .filter(Boolean)
                        .join(" ");
                      return (
                        <td
                          key={columna.clave}
                          className={clases || undefined}
                          style={columna.ancho ? { minWidth: `${columna.ancho}px` } : undefined}
                          data-celda={`${letras[ci]}${fv + 1}`}
                          onClick={() => seleccionar(fv, ci)}
                        >
                          {contenido === null || contenido === undefined || contenido === "" ? null : contenido}
                        </td>
                      );
                    })}
                  </tr>
                );
              })
            )}
          </tbody>
          {pie && pie.length > 0 && (
            <tfoot>
              <tr>
                <th className="hoja-num" aria-hidden="true"></th>
                {pie.map((celda, i) =>
                  celda ? (
                    <td
                      key={`pie-${i}`}
                      colSpan={celda.colSpan || 1}
                      className={celda.alinear === "der" ? "der" : celda.alinear === "centro" ? "centro" : undefined}
                    >
                      {celda.contenido}
                    </td>
                  ) : null,
                )}
              </tr>
            </tfoot>
          )}
        </table>
      </div>

      <div className="hoja-barra-estado" role="status" aria-live="polite">
        {aviso ? (
          <span>{aviso}</span>
        ) : sel && filaSel ? (
          <>
            <span className="hoja-referencia">
              Celda {letras[sel.c]}
              {sel.f + 1}
            </span>
            <span className="hoja-valor" title={valorCelda(columnas[sel.c], filaSel.fila, filaSel.i)}>
              {valorCelda(columnas[sel.c], filaSel.fila, filaSel.i) || "(vacía)"}
            </span>
          </>
        ) : (
          <span>Haz clic en una celda para ver su referencia; flechas para moverte y Ctrl+C para copiar.</span>
        )}
      </div>
    </div>
  );
}
