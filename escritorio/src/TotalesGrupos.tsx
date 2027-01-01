export type TotalesCategoria = {
  facturas: number;
  facturas_mxn: number;
  facturas_otra_moneda: number;
  importe_mxn: string;
};

export type TotalesGrupo = {
  facturas: number;
  facturas_mxn: number;
  facturas_otra_moneda: number;
  por_moneda: Record<string, number>;
  categorias: Record<string, TotalesCategoria>;
};

export type TotalesBase = {
  facturas: number;
  facturas_mxn: number;
  facturas_otra_moneda: number;
  por_moneda: Record<string, number>;
  por_estatus_sat: Record<string, number>;
  grupos: Record<string, TotalesGrupo>;
  etiquetas?: {
    grupos?: Record<string, string>;
    categorias?: Record<string, string>;
    estatus_sat?: Record<string, string>;
  };
};

const GRUPOS = ["emitidas", "recibidas", "sin_lado"];
const CATEGORIAS = ["ingresos", "notas_credito", "otros_tipos", "canceladas", "no_encontradas"];
const ETIQUETAS_GRUPO: Record<string, string> = {
  emitidas: "Emitidas por la empresa",
  recibidas: "Recibidas por la empresa",
  sin_lado: "Sin lado identificado",
};
const ETIQUETAS_CATEGORIA: Record<string, string> = {
  ingresos: "Ingresos (I)",
  notas_credito: "Notas de crédito (E)",
  otros_tipos: "Otros comprobantes",
  canceladas: "Canceladas",
  no_encontradas: "No encontradas",
};
const ETIQUETAS_SAT: Record<string, string> = {
  sin_consultar: "Sin consultar",
  vigente: "Vigente",
  cancelada: "Cancelada",
  no_encontrada: "No encontrada",
};

export default function TotalesGrupos({
  totales,
  compacto = false,
}: {
  totales: TotalesBase | null | undefined;
  compacto?: boolean;
}) {
  if (!totales || !totales.grupos) {
    return <span className="totales-vacio">Sin totales para este filtro.</span>;
  }
  const etiquetasGrupo = { ...ETIQUETAS_GRUPO, ...(totales.etiquetas?.grupos || {}) };
  const etiquetasCategoria = { ...ETIQUETAS_CATEGORIA, ...(totales.etiquetas?.categorias || {}) };
  const etiquetasSat = { ...ETIQUETAS_SAT, ...(totales.etiquetas?.estatus_sat || {}) };
  const gruposConDatos = GRUPOS.filter((grupo) => (totales.grupos[grupo]?.facturas || 0) > 0);
  const estatus = totales.por_estatus_sat || {};
  return (
    <div className={`totales-grupos${compacto ? " compacto" : ""}`}>
      {gruposConDatos.length === 0 && <span className="totales-vacio">Sin facturas que sumar en este filtro.</span>}
      {gruposConDatos.map((grupoClave) => {
        const grupo = totales.grupos[grupoClave];
        const categorias = CATEGORIAS.filter((clave) => (grupo.categorias[clave]?.facturas || 0) > 0);
        return (
          <div className="totales-grupo" key={grupoClave}>
            <strong>{etiquetasGrupo[grupoClave] || grupoClave}</strong>
            {categorias.map((clave) => {
              const categoria = grupo.categorias[clave];
              return (
                <span className="totales-categoria" key={clave}>
                  {etiquetasCategoria[clave] || clave}: <b>{categoria.importe_mxn}</b>{" "}
                  <small>
                    ({categoria.facturas} factura(s): MXN {categoria.facturas_mxn}
                    {categoria.facturas_otra_moneda > 0 ? ` · ${categoria.facturas_otra_moneda} en otra moneda, no suman en MXN` : ""})
                  </small>
                </span>
              );
            })}
          </div>
        );
      })}
      <span className="totales-nota">
        Sumas separadas sólo en MXN por lado y categoría; no hay una cifra neta única.
        {totales.facturas_otra_moneda > 0 ? ` ${totales.facturas_otra_moneda} factura(s) en otra moneda se cuentan aparte.` : ""}
      </span>
      {!compacto && (
        <span className="totales-sat">
          Estatus SAT:{" "}
          {Object.keys(ETIQUETAS_SAT)
            .map((clave) => `${etiquetasSat[clave] || clave} ${estatus[clave] || 0}`)
            .join(" · ")}
        </span>
      )}
      {compacto && totales.facturas_otra_moneda > 0 && (
        <span className="totales-sat">Otra moneda contada aparte: {totales.facturas_otra_moneda}</span>
      )}
    </div>
  );
}
