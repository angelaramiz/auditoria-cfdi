import { useEffect, useState } from "react";
import { pedir } from "./api";
import { claseEstado, dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type FilaIva = {
  factura_uuid: string;
  tipo: string;
  signo?: number;
  fecha_factura?: string;
  metodo_pago?: string;
  rfc_contraparte?: string;
  grupo?: string;
  tasa?: string;
  clave_prod_serv?: string;
  descripcion?: string;
  base: string;
  iva: string;
  origen: string;
  revisar?: boolean;
  motivo?: string | null;
  tratamiento?: string;
  pago?: { uuid_rep?: string; fecha_pago?: string; num_parcialidad?: number } | null;
};

type BloqueIva = {
  total_base: string;
  total_iva: string;
  por_tasa: Record<string, { base: string; iva: string; facturas: number; filas: number }>;
  filas: FilaIva[];
};

type LibroIva = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre?: string };
  causado: BloqueIva;
  acreditable: BloqueIva;
  no_acreditable: BloqueIva;
  pendiente_ppd: Array<{ factura_uuid?: string; uuid?: string; iva_pendiente?: string; [k: string]: unknown }>;
  pendiente_ppd_iva: string;
  pendiente_pue?: Array<{ factura_uuid?: string; iva_pendiente?: string; base_total?: string; iva_total?: string; fecha_factura?: string; nombre_emisor?: string; [k: string]: unknown }>;
  pendiente_pue_iva?: string;
  notas_ppd_aplicadas?: Array<{ factura_uuid?: string; uuid_relacionado?: string; fecha?: string; base?: string; iva?: string; total?: string; motivo?: string }>;
  excluidas: Array<{
    factura_uuid: string;
    fecha: string;
    tipo?: string;
    moneda: string;
    importe: string;
    motivo: string;
  }>;
  avisos?: Array<{
    tipo: string;
    factura_uuid: string;
    direccion?: string;
    fecha_factura?: string;
    fecha_pago?: string;
    fecha_corte?: string;
    importe_movimiento?: string;
    diferencia?: string;
    coincide_monto?: boolean;
    total?: string;
    mensaje?: string;
  }>;
  cuadre: {
    cuadra: boolean;
    diferencias: string;
    conceptos_no_cuadran?: unknown[];
    ppd_pagos_con_respaldo_bancario?: number;
    ppd_pagos_sin_respaldo_bancario?: number;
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

export default function IvaVista({
  servidor,
  token,
  rol,
  recarga,
}: {
  servidor: string;
  token: string;
  rol: string;
  recarga: number;
}) {
  const inicial = periodoAnterior();
  const puedeEditar = rol === "administrador" || rol === "fiscalista";
  const [anio, setAnio] = useState(inicial.anio);
  const [mes, setMes] = useState(inicial.mes);
  const [libro, setLibro] = useState<LibroIva | null>(null);
  const [bloque, setBloque] = useState<BloqueNombre>("causado");
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [motivo, setMotivo] = useState("");
  const [version, setVersion] = useState(0);
  const [guardando, setGuardando] = useState("");

  useEffect(() => {
    let activo = true;
    setCargando(true);
    pedir<LibroIva>(servidor, token, `/api/v1/iva/libro?anio=${anio}&mes=${mes}`)
      .then((datos) => {
        if (!activo) return;
        setLibro(datos);
        setMensaje("");
      })
      .catch((e) => {
        if (!activo) return;
        setLibro(null);
        setMensaje(mensajeDe(e));
        setMensajeTipo("error");
      })
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, recarga, version]);

  async function marcarNoAcreditable(uuid: string) {
    const texto = motivo.trim();
    if (!texto) {
      setMensaje("Escribe el motivo antes de marcar una factura como no acreditable.");
      setMensajeTipo("error");
      return;
    }
    setGuardando(uuid);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/iva/facturas/${encodeURIComponent(uuid)}/tratamiento`, {
        method: "PUT",
        body: JSON.stringify({ tratamiento: "no_acreditable", motivo: texto }),
      });
      setMensaje("Factura marcada como no acreditable con su motivo.");
      setMensajeTipo("info");
      setVersion((v) => v + 1);
    } catch (e) {
      setMensaje(mensajeDe(e));
      setMensajeTipo("error");
    } finally {
      setGuardando("");
    }
  }

  async function restablecer(uuid: string) {
    setGuardando(uuid);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/iva/facturas/${encodeURIComponent(uuid)}/tratamiento`, { method: "DELETE" });
      setMensaje("Factura restablecida como acreditable.");
      setMensajeTipo("info");
      setVersion((v) => v + 1);
    } catch (e) {
      setMensaje(mensajeDe(e));
      setMensajeTipo("error");
    } finally {
      setGuardando("");
    }
  }

  const activo = libro ? libro[bloque] : null;
  const tasas = activo ? Object.entries(activo.por_tasa) : [];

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
          {libro && (
            <span className={libro.cuadre.cuadra ? "chip chip-ok" : "chip chip-bad"}>
              {libro.cuadre.cuadra ? "Libro cuadrado" : `Diferencia ${libro.cuadre.diferencias}`}
            </span>
          )}
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {cargando && !libro && <div className="vacio"><strong>Cargando libro de IVA.</strong></div>}
        {libro && (
          <>
            <div className="resumen-factura">
              <div><span>Causado · base</span><strong>{libro.causado.total_base}</strong></div>
              <div><span>Causado · IVA</span><strong>{libro.causado.total_iva}</strong></div>
              <div><span>Acreditable · base</span><strong>{libro.acreditable.total_base}</strong></div>
              <div><span>Acreditable · IVA</span><strong>{libro.acreditable.total_iva}</strong></div>
              <div><span>No acreditable · IVA</span><strong>{libro.no_acreditable.total_iva}</strong></div>
              <div><span>Pendiente PPD · IVA</span><strong>{libro.pendiente_ppd_iva}</strong></div>
              <div><span>Pendiente PUE · IVA</span><strong>{libro.pendiente_pue_iva ?? "0.00"}</strong></div>
            </div>
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(libro.periodo.mes)}/{libro.periodo.anio} ({libro.periodo.desde} a {libro.periodo.hasta}) · empresa {libro.periodo.empresa_rfc}.
              Pagos PPD con respaldo bancario: {libro.cuadre.ppd_pagos_con_respaldo_bancario ?? 0}; sin respaldo: {libro.cuadre.ppd_pagos_sin_respaldo_bancario ?? 0}.
              Excluidas: {libro.excluidas.length}; pendientes PPD: {libro.pendiente_ppd.length}; pendientes PUE: {libro.pendiente_pue?.length ?? 0}; avisos: {libro.avisos?.length ?? 0}.
            </p>
            {(libro.avisos?.length ?? 0) > 0 && (
              <div className="aviso aviso-info espacio-arriba" role="status">
                <strong>Avisos del libro de IVA</strong>
                <ul>
                  {libro.avisos!.map((a, i) => (
                    <li key={`${a.tipo}-${a.factura_uuid}-${i}`}>
                      {a.mensaje || a.tipo}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {libro.excluidas.length > 0 && (
              <>
                <div className="aviso aviso-warn espacio-arriba" role="status">
                  <strong>El total de este libro está incompleto.</strong>{" "}
                  {libro.excluidas.length === 1
                    ? "Hay 1 factura excluida que no suma en el IVA causado, acreditable ni en el cuadre."
                    : `Hay ${libro.excluidas.length} facturas excluidas que no suman en el IVA causado, acreditable ni en el cuadre.`}
                </div>
                <div className="tabla-envoltura espacio-arriba">
                  <table className="tabla tabla-compacta">
                    <thead>
                      <tr>
                        <th>Factura excluida / fecha</th>
                        <th>Moneda</th>
                        <th className="der">Importe</th>
                        <th>Motivo</th>
                      </tr>
                    </thead>
                    <tbody>
                      {libro.excluidas.map((e, i) => (
                        <tr key={`${e.factura_uuid}-${i}`}>
                          <td>
                            <span className="mono">{e.factura_uuid}</span>
                            <div className="subtexto">{e.fecha}{e.tipo ? ` · tipo ${e.tipo}` : ""}</div>
                          </td>
                          <td>{e.moneda}</td>
                          <td className="der">{e.importe}</td>
                          <td>{e.motivo}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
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

          {puedeEditar && (bloque === "acreditable" || bloque === "no_acreditable") && (
            <div className="filtros">
              <div className="buscador">
                <input
                  value={motivo}
                  onChange={(e) => setMotivo(e.target.value)}
                  placeholder="Motivo para marcar una factura como no acreditable"
                />
              </div>
              <span className="subtexto">El motivo es obligatorio al marcar; queda en la bitácora.</span>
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
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {activo.filas.map((f, i) => (
                  <tr key={`${f.factura_uuid}-${f.origen}-${i}`}>
                    <td>
                      <span className="mono">{f.factura_uuid.slice(0, 8)}.</span>
                      <div className="subtexto">{f.fecha_factura || "-"} · {f.tipo}{f.metodo_pago ? ` · ${f.metodo_pago}` : ""}</div>
                      {f.descripcion && <div className="subtexto">{f.descripcion}</div>}
                    </td>
                    <td className="mono">{f.rfc_contraparte || "-"}</td>
                    <td>
                      {f.grupo || f.tasa || "-"}
                      {f.revisar && <span className="chip chip-warn espacio-izq">revisar</span>}
                      {f.motivo && <div className="subtexto">{f.motivo}</div>}
                    </td>
                    <td>
                      {f.origen}
                      {f.pago?.uuid_rep && <div className="subtexto mono">{String(f.pago.uuid_rep).slice(0, 8)}.</div>}
                    </td>
                    <td className="der">{f.base}</td>
                    <td className="der">{f.iva}</td>
                    <td>
                      {puedeEditar && bloque === "acreditable" && (
                        <button className="boton boton-fantasma" disabled={guardando === f.factura_uuid} onClick={() => void marcarNoAcreditable(f.factura_uuid)}>
                          No acreditable
                        </button>
                      )}
                      {puedeEditar && bloque === "no_acreditable" && (
                        <button className="boton boton-secundario" disabled={guardando === f.factura_uuid} onClick={() => void restablecer(f.factura_uuid)}>
                          Restablecer
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {activo.filas.length === 0 && (
              <div className="vacio">
                <strong>Sin movimientos en este bloque.</strong>
                <span>Cambia el periodo o carga facturas y complementos de pago.</span>
              </div>
            )}
          </div>
          {!puedeEditar && <p className="nota espacio-arriba">Tu rol es de solo lectura: no puedes cambiar el tratamiento de IVA.</p>}
        </section>
      )}
      {libro && (libro.pendiente_pue?.length ?? 0) > 0 && (
        <section className="panel separado">
          <h3 className="subtitulo">Pendiente PUE por comprobar pago</h3>
          <p className="nota">IVA pendiente de comprobar contra banco en PUE recibidas: {libro.pendiente_pue_iva ?? "0.00"}. No se manda a no acreditable.</p>
          <div className="tabla-envoltura">
            <table className="tabla tabla-compacta">
              <thead><tr><th>Factura</th><th>Fecha</th><th className="der">Base</th><th className="der">IVA</th><th className="der">Pendiente</th></tr></thead>
              <tbody>
                {libro.pendiente_pue!.map((p, i) => (
                  <tr key={`${p.factura_uuid || "pue"}-${i}`}>
                    <td className="mono">{String(p.factura_uuid || "-")}</td>
                    <td>{String(p.fecha_factura ?? "-")}</td>
                    <td className="der">{String(p.base_total ?? "-")}</td>
                    <td className="der">{String(p.iva_total ?? "-")}</td>
                    <td className="der">{String(p.iva_pendiente ?? "-")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {libro && (libro.notas_ppd_aplicadas?.length ?? 0) > 0 && (
        <section className="panel separado">
          <h3 className="subtitulo">Notas de crédito aplicadas al saldo de PPD</h3>
          <p className="nota">Reducen el saldo pendiente de la PPD relacionada y no se restan dos veces.</p>
          <div className="tabla-envoltura">
            <table className="tabla tabla-compacta">
              <thead><tr><th>Nota</th><th>PPD relacionada</th><th>Fecha</th><th className="der">IVA</th></tr></thead>
              <tbody>
                {libro.notas_ppd_aplicadas!.map((n, i) => (
                  <tr key={`${n.factura_uuid || "nota"}-${i}`}>
                    <td className="mono">{String(n.factura_uuid || "-")}</td>
                    <td className="mono">{String(n.uuid_relacionado || "-")}</td>
                    <td>{String(n.fecha ?? "-")}</td>
                    <td className="der">{String(n.iva ?? "-")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

    </>
  );
}
