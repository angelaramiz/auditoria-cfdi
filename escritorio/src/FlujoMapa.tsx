export type EtapaId =
  | "recepcion"
  | "lectura"
  | "g1"
  | "g2"
  | "g3"
  | "g4"
  | "g5"
  | "g6"
  | "dictamen";

export type ConteoEtapa = {
  total: number;
  ok: number;
  alerta: number;
  bloqueo: number;
  excepcion: number;
  omitido: number;
  error: number;
};

export type TokenMapa = {
  uuid: string;
  etapa: EtapaId;
  estado: string;
  etiqueta: string;
  monto: string;
};

type NodoDef = {
  id: EtapaId;
  codigo: string;
  lineas: string[];
  nombre: string;
};

export const NODOS_FLUJO: NodoDef[] = [
  { id: "recepcion", codigo: "Entrada", lineas: ["Recepción"], nombre: "Recepción del archivo" },
  { id: "lectura", codigo: "Lectura", lineas: ["Lectura", "CFDI"], nombre: "Lectura del CFDI" },
  { id: "g1", codigo: "G1", lineas: ["Integridad"], nombre: "G1 · Integridad" },
  { id: "g2", codigo: "G2", lineas: ["Vigencia"], nombre: "G2 · Vigencia" },
  { id: "g3", codigo: "G3", lineas: ["Cuadre", "aritmético"], nombre: "G3 · Cuadre aritmético" },
  { id: "g4", codigo: "G4", lineas: ["Conciliación", "y complementos"], nombre: "G4 · Conciliación y complementos" },
  { id: "g5", codigo: "G5", lineas: ["Categorización"], nombre: "G5 · Categorización" },
  { id: "g6", codigo: "G6", lineas: ["Pre-flight"], nombre: "G6 · Pre-flight" },
  { id: "dictamen", codigo: "Salida", lineas: ["Dictamen"], nombre: "Dictamen de la factura" },
];

const VIEW_W = 1220;
const VIEW_H = 236;
const NODO_W = 114;
const NODO_H = 98;
const NODO_Y = 28;
const PASO = 134;
const X0 = 18;
const LANE_Y = 170;

function centroX(indice: number): number {
  return X0 + indice * PASO + NODO_W / 2;
}

function tonoNodo(id: EtapaId, c: ConteoEtapa | undefined): "vacio" | "ok" | "alerta" | "peligro" | "error" {
  if (!c || c.total === 0) return "vacio";
  if (id === "dictamen") {
    if (c.excepcion > 0) return "peligro";
    if (c.error > 0) return "error";
    if (c.alerta > 0) return "alerta";
    return "ok";
  }
  if (c.bloqueo > 0) return "peligro";
  if (c.alerta > 0) return "alerta";
  if ((c.error > 0 || c.omitido > 0) && c.ok === 0) return "error";
  return "ok";
}

function pieNodo(id: EtapaId, c: ConteoEtapa | undefined): string {
  if (!c || c.total === 0) return "Sin facturas";
  if (id === "recepcion") return `${c.total} recibida${c.total === 1 ? "" : "s"}`;
  if (id === "lectura") {
    const incidencias = c.error + c.omitido + c.bloqueo;
    return incidencias > 0 ? `${c.ok} leída${c.ok === 1 ? "" : "s"} · ${incidencias} con aviso` : `${c.total} leída${c.total === 1 ? "" : "s"}`;
  }
  if (id === "dictamen") {
    const listas = c.ok + c.alerta;
    if (c.excepcion > 0) return `${listas} lista${listas === 1 ? "" : "s"} · ${c.excepcion} excepción${c.excepcion === 1 ? "" : "es"}`;
    if (c.error > 0) return `${c.error} con error`;
    return `${listas} lista${listas === 1 ? "" : "s"}`;
  }
  if (c.bloqueo > 0) return `${c.bloqueo} con bloqueo`;
  if (c.alerta > 0) return `${c.alerta} con alerta`;
  return `${c.ok} sin hallazgos`;
}

type Props = {
  conteos: Record<string, ConteoEtapa>;
  tokens: TokenMapa[];
  activo: boolean;
};

export default function FlujoMapa({ conteos, tokens, activo }: Props) {
  const visibles = tokens
    .map((token) => ({ token, indice: NODOS_FLUJO.findIndex((nodo) => nodo.id === token.etapa) }))
    .filter((item) => item.indice >= 0);
  const porNodo = new Map<number, typeof visibles>();
  for (const item of visibles) {
    const lista = porNodo.get(item.indice) || [];
    lista.push(item);
    porNodo.set(item.indice, lista);
  }
  const colocados: Array<{ token: TokenMapa; indice: number; x: number; y: number; clave: string }> = [];
  porNodo.forEach((lista, indice) => {
    const recorte = lista.slice(0, 3);
    recorte.forEach((item, posicion) => {
      const desplazamiento = (posicion - (recorte.length - 1) / 2) * 27;
      colocados.push({
        token: item.token,
        indice,
        x: centroX(indice),
        y: LANE_Y + desplazamiento,
        clave: `${item.token.uuid}-${item.indice}`,
      });
    });
  });
  const etapasActivas = new Set(colocados.map((item) => item.indice));

  return (
    <div className="flujo-mapa-scroll">
      <div className="flujo-mapa-lienzo">
        <svg
          className="flujo-mapa-svg"
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          role="img"
          aria-label="Mapa de nodos del procesamiento de facturas: recepción, lectura, puertas G1 a G6 y dictamen."
        >
          <defs>
            <marker id="flujo-flecha" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" className="flujo-flecha-punta" />
            </marker>
            <filter id="flujo-sombra" x="-20%" y="-20%" width="140%" height="150%">
              <feDropShadow dx="0" dy="5" stdDeviation="6" floodColor="#2c1d2a" floodOpacity="0.10" />
            </filter>
          </defs>
          {NODOS_FLUJO.slice(0, -1).map((nodo, indice) => {
            const x1 = X0 + indice * PASO + NODO_W + 1;
            const x2 = X0 + (indice + 1) * PASO - 3;
            const y = NODO_Y + NODO_H / 2;
            return (
              <line
                key={`conector-${nodo.id}`}
                x1={x1}
                y1={y}
                x2={x2}
                y2={y}
                className={activo ? "flujo-conector activo" : "flujo-conector"}
                markerEnd="url(#flujo-flecha)"
              />
            );
          })}
          {NODOS_FLUJO.map((nodo, indice) => {
            const x = X0 + indice * PASO;
            const conteo = conteos[nodo.id];
            const tono = tonoNodo(nodo.id, conteo);
            const activoNodo = etapasActivas.has(indice);
            const total = conteo?.total ?? 0;
            const totalTexto = total > 999 ? "999+" : String(total);
            const cx = x + NODO_W / 2;
            const lineas = nodo.lineas;
            const tituloY = lineas.length > 1 ? [NODO_Y + 42, NODO_Y + 56] : [NODO_Y + 50];
            return (
              <g
                key={nodo.id}
                className={`flujo-nodo tono-${tono}${activoNodo ? " activo" : ""}`}
                aria-label={`${nodo.nombre}: ${pieNodo(nodo.id, conteo)}`}
              >
                <title>{`${nodo.nombre} · ${pieNodo(nodo.id, conteo)} (${total} factura${total === 1 ? "" : "s"})`}</title>
                <rect x={x} y={NODO_Y} width={NODO_W} height={NODO_H} rx={14} className="flujo-nodo-caja" />
                <rect x={x + 9} y={NODO_Y + 9} width={38} height={16} rx={8} className="flujo-nodo-codigo-fondo" />
                <text x={x + 28} y={NODO_Y + 21} textAnchor="middle" className="flujo-nodo-codigo">
                  {nodo.codigo}
                </text>
                <rect x={x + NODO_W - 39} y={NODO_Y + 8} width={30} height={18} rx={9} className="flujo-nodo-contador-fondo" />
                <text x={x + NODO_W - 24} y={NODO_Y + 21} textAnchor="middle" className="flujo-nodo-contador">
                  {totalTexto}
                </text>
                {lineas.map((linea, i) => (
                  <text key={linea} x={cx} y={tituloY[i]} textAnchor="middle" className="flujo-nodo-titulo">
                    {linea}
                  </text>
                ))}
                <text x={cx} y={NODO_Y + 83} textAnchor="middle" className="flujo-nodo-pie">
                  {pieNodo(nodo.id, conteo)}
                </text>
                {activoNodo && (
                  <line
                    x1={cx}
                    y1={NODO_Y + NODO_H + 1}
                    x2={cx}
                    y2={LANE_Y - 15}
                    className="flujo-guia-token"
                  />
                )}
              </g>
            );
          })}
        </svg>
        <div className="flujo-tokens-capa" aria-hidden="true">
          {colocados.map(({ token, x, y, clave }) => {
            const monto = token.monto ? ` · ${token.monto}` : "";
            const etiqueta = `${token.uuid.slice(0, 8)}…${monto}`;
            return (
              <div
                key={clave}
                className={`flujo-token estado-${token.estado}`}
                style={{ left: `${(x / VIEW_W) * 100}%`, top: `${(y / VIEW_H) * 100}%` }}
                title={`${token.etiqueta}: ${token.estado}`}
              >
                <span className="flujo-token-punto" />
                <span className="flujo-token-texto">{etiqueta}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
