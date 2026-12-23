import { useEffect, useState } from "react";
import { pedir } from "./api";
import { dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type FilaIva = {
  factura_uuid: string;
  tipo?: string;
  fecha_factura?: string;
  metodo_pago?: string;
  rfc_contraparte?: string;
  grupo?: string;
  tasa?: string;
  descripcion?: string;
  base: string;
  iva: string;
  origen?: string;
  revisar?: boolean;
  motivo?: string | null;
  pago?: { uuid_rep?: string; fecha_pago?: string; num_parcialidad?: number } | null;
};

type BloqueIva = {
  total_base: string;
  total_iva: string;
  por_tasa: Record<string, { base: string; iva: string; facturas: number; filas: number }>;
  filas: FilaIva[];
};

type DecisionPendiente = { clave: string; titulo: string; detalle: string };

type LibroIvaContabilidad = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre?: string };
  causado: BloqueIva;
  acreditable: BloqueIva;
  no_acreditable: BloqueIva;
  pendiente_ppd: Array<{ factura_uuid?: string; uuid?: string; iva_pendiente?: string; [k: string]: unknown }>;
  pendiente_ppd_iva: string;
  pagos_excluidos?: Array<{ factura_uuid?: string; uuid_rep?: string; fecha_pago?: string; imp_pagado?: string; motivo?: string }>;
  excluidas: Array<{ factura_uuid: string; fecha?: string; moneda?: string; importe?: string; motivo: string }>;
  avisos?: Array<{ tipo?: string; factura_uuid?: string; mensaje?: string }>;
  cuadre: { cuadra: boolean; [k: string]: unknown };
  procedencia?: {
    servicio?: string;
    motor?: string;
    base_fiscal?: string;
    generado_en?: string;
    recibido_en?: string;
    consultado_en?: string;
    hash_entradas?: string;
    estado_datos?: string;
    servido_desde?: string;
    hash_comparado?: boolean;
    aviso?: string | null;
  };
  contexto_contable?: {
    disponible?: boolean;
    mes_completo?: boolean | null;
    pendientes?: number | null;
    preguntas_abiertas?: number | null;
    etiqueta?: string;
    decisiones_pendientes?: DecisionPendiente[];
  };
};

type BloqueNombre = "causado" | "acreditable" | "no_acreditable";

const NOMBRES_BLOQUE: Record<BloqueNombre, string> = {
  causado: "IVA causado (emitidas)",
  acreditable: "IVA acreditable (recibidas)",
  no_acreditable: "No acreditable",
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

export default function IvaContabilidadVista({
  servidor,
  token,
  recarga,
}: {
  servidor: string;
  token: string;
  recarga: number;
}) {
  const inicial = periodoAnterior();
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [libro, setLibro] = useState<LibroIvaContabilidad | null>(null);
  const [bloque, setBloque] = useState<BloqueNombre>("acreditable");
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");

  useEffect(() => {
    let activo = true;
    setCargando(true);
    setMensaje("");
    pedir<LibroIvaContabilidad>(servidor, token, `/api/v1/contabilidad/iva/libro?anio=${anio}&mes=${mes}`)
      .then((datos) => {
        if (!activo) return;
        setLibro(datos);
        setMensaje("");
      })
      .catch((e) => {
        if (!activo) return;
        setLibro(null);
        setMensaje(mensajeDe(e));
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga]);

  const activo = libro ? libro[bloque] : null;
  const tasas = activo ? Object.entries(activo.por_tasa) : [];
  const procedencia = libro?.procedencia;
  const contexto = libro?.contexto_contable;
  const atrasado = procedencia?.estado_datos && procedencia.estado_datos !== "al_dia";

  return (
    <>
      <section className="panel">
        <div className="filtros">
          <div className="fila-tres filtro-periodo">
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
          {procedencia && (
            <span className={atrasado ? "chip chip-warn" : "chip chip-ok"}>
              {atrasado ? "Datos atrasados" : "Datos al día"}
            </span>
          )}
        </div>
        {mensaje && <div className="aviso aviso-error">{mensaje}</div>}
        {cargando && !libro && <div className="vacio"><strong>Cargando Libro de IVA desde Auditoría.</strong></div>}
        {!cargando && !libro && !mensaje && (
          <div className="vacio"><strong>Sin Libro de IVA disponible.</strong><span>No se muestran cifras inventadas ni parciales.</span></div>
        )}
        {libro && procedencia && (
          <div className={atrasado ? "aviso aviso-warn espacio-arriba" : "aviso aviso-info espacio-arriba"} role="status">
            <strong>
              {atrasado
                ? "Este Libro no está al día: no se pudo comparar la huella con Auditoría en esta consulta."
                : "Libro calculado por Auditoría y comparado con su huella en esta consulta."}
            </strong>
            {procedencia.aviso && <div>{procedencia.aviso}</div>}
            <div className="subtexto">
              Datos generados: {procedencia.generado_en || "-"} · recibidos: {procedencia.recibido_en || "-"}
              {procedencia.consultado_en ? ` · consultado: ${procedencia.consultado_en}` : ""}
            </div>
            <div className="subtexto mono">
              Base fiscal: {procedencia.base_fiscal || "-"} · huella: {procedencia.hash_entradas || "-"}
            </div>
          </div>
        )}
        {libro && (
          <>
            <div className="resumen-factura">
              <div><span>Causado · base</span><strong>{libro.causado.total_base}</strong></div>
              <div><span>Causado · IVA</span><strong>{libro.causado.total_iva}</strong></div>
              <div><span>Acreditable · base</span><strong>{libro.acreditable.total_base}</strong></div>
              <div><span>Acreditable · IVA</span><strong>{libro.acreditable.total_iva}</strong></div>
              <div><span>No acreditable · IVA</span><strong>{libro.no_acreditable.total_iva}</strong></div>
              <div><span>Pendiente PPD · IVA</span><strong>{libro.pendiente_ppd_iva}</strong></div>
            </div>
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(libro.periodo.mes)}/{libro.periodo.anio} ({libro.periodo.desde} a {libro.periodo.hasta}) · empresa {libro.periodo.empresa_rfc}.
              Excluidas: {libro.excluidas.length}; pendientes PPD: {libro.pendiente_ppd.length}; avisos: {libro.avisos?.length ?? 0}.
            </p>
            {contexto?.etiqueta && (
              <div className={contexto.mes_completo === false ? "aviso aviso-warn espacio-arriba" : "nota"}>
                {contexto.etiqueta}
              </div>
            )}
            {(libro.avisos?.length ?? 0) > 0 && (
              <div className="aviso aviso-info espacio-arriba" role="status">
                <strong>Avisos del Libro de IVA</strong>
                <ul>
                  {libro.avisos!.map((a, i) => (
                    <li key={`${a.tipo}-${a.factura_uuid}-${i}`}>{a.mensaje || a.tipo}</li>
                  ))}
                </ul>
              </div>
            )}
            {libro.excluidas.length > 0 && (
              <div className="tabla-envoltura espacio-arriba">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr><th>Factura excluida / fecha</th><th>Moneda</th><th className="der">Importe</th><th>Motivo</th></tr>
                  </thead>
                  <tbody>
                    {libro.excluidas.map((e, i) => (
                      <tr key={`${e.factura_uuid}-${i}`}>
                        <td><span className="mono">{e.factura_uuid}</span><div className="subtexto">{e.fecha || "-"}</div></td>
                        <td>{e.moneda || "-"}</td>
                        <td className="der">{e.importe || "-"}</td>
                        <td>{e.motivo}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </section>

      {libro && activo && (
        <section className="panel separado">
          <div className="filtros">
            <div className="grupo-chips">
              {(Object.keys(NOMBRES_BLOQUE) as BloqueNombre[]).map((nombre) => (
                <button key={nombre} className={bloque === nombre ? "chip-filtro activo" : "chip-filtro"} onClick={() => setBloque(nombre)}>
                  {NOMBRES_BLOQUE[nombre]} ({libro[nombre].filas.length})
                </button>
              ))}
            </div>
          </div>
          {tasas.length > 0 && (
            <div className="tabla-envoltura espacio-abajo">
              <table className="tabla tabla-compacta">
                <thead>
                  <tr><th>Tasa</th><th className="der">Base</th><th className="der">IVA</th><th className="der">Facturas</th><th className="der">Filas</th></tr>
                </thead>
                <tbody>
                  {tasas.map(([tasa, datos]) => (
                    <tr key={tasa}>
                      <td><strong>{tasa}</strong></td>
                      <td className="der">{datos.base}</td>
                      <td className="der">{datos.iva}</td>
                      <td className="der">{datos.facturas}</td>
                      <td className="der">{datos.filas}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="tabla-envoltura">
            <table className="tabla">
              <thead>
                <tr>
                  <th>Factura / fecha</th>
                  <th>Contraparte</th>
                  <th>Grupo</th>
                  <th>Origen</th>
                  <th className="der">Base</th>
                  <th className="der">IVA</th>
                </tr>
              </thead>
              <tbody>
                {activo.filas.map((f, i) => (
                  <tr key={`${f.factura_uuid}-${f.origen}-${i}`}>
                    <td>
                      <span className="mono">{f.factura_uuid.slice(0, 8)}.</span>
                      <div className="subtexto">{f.fecha_factura || "-"} · {f.tipo || "-"}{f.metodo_pago ? ` · ${f.metodo_pago}` : ""}</div>
                      {f.descripcion && <div className="subtexto">{f.descripcion}</div>}
                    </td>
                    <td className="mono">{f.rfc_contraparte || "-"}</td>
                    <td>
                      {f.grupo || f.tasa || "-"}
                      {f.revisar && <span className="chip chip-warn espacio-izq">revisar</span>}
                      {f.motivo && <div className="subtexto">{f.motivo}</div>}
                    </td>
                    <td>
                      {f.origen || "-"}
                      {f.pago?.uuid_rep && <div className="subtexto mono">{String(f.pago.uuid_rep).slice(0, 8)}.</div>}
                    </td>
                    <td className="der">{f.base}</td>
                    <td className="der">{f.iva}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {activo.filas.length === 0 && (
              <div className="vacio">
                <strong>Sin movimientos en este bloque.</strong>
                <span>Cambia el periodo para consultar otro mes.</span>
              </div>
            )}
          </div>
          <p className="nota espacio-arriba">Solo lectura: el Libro se calcula en Auditoría; Contabilidad no recalcula el IVA.</p>
        </section>
      )}

      {libro && (libro.pendiente_ppd.length > 0 || (libro.pagos_excluidos?.length ?? 0) > 0) && (
        <section className="panel separado">
          <h3 className="subtitulo">Pendiente PPD y pagos excluidos</h3>
          {libro.pendiente_ppd.length > 0 && (
            <>
              <p className="nota">IVA pendiente de acreditar en PPD: {libro.pendiente_ppd_iva}. No es el campo legado pendiente_causar_iva.</p>
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead><tr><th>Factura</th><th className="der">IVA total</th><th className="der">Acreditado</th><th className="der">Pendiente</th></tr></thead>
                  <tbody>
                    {libro.pendiente_ppd.map((p, i) => (
                      <tr key={`${p.factura_uuid || p.uuid || "ppd"}-${i}`}>
                        <td className="mono">{String(p.factura_uuid || p.uuid || "-")}</td>
                        <td className="der">{String(p.iva_total ?? "-")}</td>
                        <td className="der">{String(p.iva_acreditable_acumulado ?? "-")}</td>
                        <td className="der">{String(p.iva_pendiente ?? "-")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {(libro.pagos_excluidos?.length ?? 0) > 0 && (
            <div className="tabla-envoltura espacio-arriba">
              <table className="tabla tabla-compacta">
                <thead><tr><th>Factura</th><th>REP</th><th>Fecha pago</th><th className="der">Pagado</th><th>Motivo</th></tr></thead>
                <tbody>
                  {libro.pagos_excluidos!.map((p, i) => (
                    <tr key={`${p.uuid_rep || "rep"}-${i}`}>
                      <td className="mono">{p.factura_uuid || "-"}</td>
                      <td className="mono">{p.uuid_rep || "-"}</td>
                      <td>{p.fecha_pago || "-"}</td>
                      <td className="der">{p.imp_pagado || "-"}</td>
                      <td>{p.motivo || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {contexto?.decisiones_pendientes && contexto.decisiones_pendientes.length > 0 && (
        <section className="panel separado">
          <h3 className="subtitulo">Decisiones pendientes del contador o fiscalista</h3>
          <p className="nota">Se muestran visibles pero no cambian las cifras del Libro.</p>
          <div className="lista-tarjetas">
            {contexto.decisiones_pendientes.map((d) => (
              <article key={d.clave} className="trabajo-card">
                <div className="trabajo-fila">
                  <strong>{d.titulo}</strong>
                  <span className="chip chip-warn">pendiente</span>
                </div>
                <p className="nota">{d.detalle}</p>
              </article>
            ))}
          </div>
        </section>
      )}
    </>
  );
}
