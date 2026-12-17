import { FormEvent, useEffect, useState } from "react";
import { fechaCorta, fechaHora, pedir } from "./api";
import { claseEstado, dosDigitos, mensajeDe, periodoAnterior } from "./comun";

type CuentaBanco = {
  id: string;
  banco: string;
  nombre: string;
  cuenta: string;
  moneda: string;
  mapeo: unknown | null;
  activa: boolean;
};

type Extracto = {
  id: string;
  cuenta_id: string;
  archivo: string;
  moneda: string;
  periodo_desde: string;
  periodo_hasta: string;
  saldo_inicial: string | null;
  saldo_final: string | null;
  movimientos_nuevos: number;
  movimientos_duplicados: number;
  cuadre_saldo: null | { verificable?: boolean; cuadra?: boolean | null; motivo?: string };
  importado_en: string;
  banco?: string;
  cuenta?: string;
  cuenta_nombre?: string;
};

type Movimiento = {
  id: string;
  cuenta_id: string;
  banco: string;
  cuenta: string;
  cuenta_nombre: string;
  fecha: string;
  tipo: string;
  importe: string;
  moneda: string;
  descripcion: string;
  referencia?: string | null;
  saldo?: string | null;
};

type Objetivo = null | {
  tipo?: string;
  uuid?: string;
  direccion?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  fecha?: string;
  importe?: string;
  moneda?: string;
  metodo_pago?: string;
  forma_pago?: string;
  estado?: string;
};

type EnlaceBanco = {
  id: string;
  tipo_objetivo: string;
  origen: string;
  importe_objetivo: string;
  diferencia: string;
  conciliado_en: string;
  objetivo?: Objetivo;
};

type Conciliado = {
  movimiento: Movimiento;
  conciliacion: EnlaceBanco | null;
  conciliaciones: EnlaceBanco[];
  reparto?: boolean;
};

type RepartoObjetivo = {
  tipo_objetivo: string;
  objetivo_uuid: string;
  importe: string;
  fecha: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
};

type RepartoSugerido = {
  importe_total: string;
  moneda: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  objetivos: RepartoObjetivo[];
};

type Sugerencia = {
  tipo_objetivo: string;
  objetivo_uuid: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  fecha: string;
  importe: string;
  moneda: string;
  coincide_importe: boolean;
  motivos: string[];
};

type SinConciliar = { movimiento: Movimiento; sugerencias: Sugerencia[]; repartos_sugeridos?: RepartoSugerido[] };

type DocSinRespaldo = {
  tipo_objetivo?: string;
  uuid?: string;
  direccion?: string;
  fecha?: string;
  importe?: string;
  moneda?: string;
  contraparte_rfc?: string | null;
  contraparte_nombre?: string | null;
  forma_pago?: string;
  metodo_pago?: string;
  movimientos_parecidos?: Array<{ movimiento_id: string; fecha: string; importe: string; moneda: string; banco: string; cuenta_nombre: string }>;
};

type ReporteBanco = {
  periodo: { anio: number; mes: number; desde: string; hasta: string; empresa_rfc: string; empresa_nombre?: string };
  cuentas: Array<{ id: string; banco: string; nombre: string; cuenta: string; moneda: string }>;
  resumen: {
    movimientos: number;
    conciliados: number;
    sin_conciliar: number;
    por_moneda: Record<string, {
      abonos: { count: number; importe: string };
      cargos: { count: number; importe: string };
      conciliados: number;
      sin_conciliar: number;
      conciliados_importe: string;
      sin_conciliar_importe: string;
      diferencia_absoluta: string;
      conciliado_al_centavo: boolean;
    }>;
  };
  conciliados: Conciliado[];
  sin_conciliar: SinConciliar[];
  rep_sin_respaldo: DocSinRespaldo[];
  facturas_pue_sin_respaldo: DocSinRespaldo[];
  nota_facturas_pue?: string;
  estados: Extracto[];
  estados_con_diferencia_saldo: string[];
};

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

export default function BancoVista({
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
  const [cuentaFiltro, setCuentaFiltro] = useState("");
  const [cuentas, setCuentas] = useState<CuentaBanco[]>([]);
  const [extractos, setExtractos] = useState<Extracto[]>([]);
  const [reporte, setReporte] = useState<ReporteBanco | null>(null);
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [version, setVersion] = useState(0);
  const [accionando, setAccionando] = useState("");
  const [archivo, setArchivo] = useState<File | null>(null);
  const [cuentaImportar, setCuentaImportar] = useState("");
  const [importando, setImportando] = useState(false);
  const [nuevoBanco, setNuevoBanco] = useState("");
  const [nuevoNombre, setNuevoNombre] = useState("");
  const [nuevoCuenta, setNuevoCuenta] = useState("");
  const [nuevoMoneda, setNuevoMoneda] = useState("MXN");
  const [creandoCuenta, setCreandoCuenta] = useState(false);
  const [mapeoCuentaId, setMapeoCuentaId] = useState("");
  const [mapeoTexto, setMapeoTexto] = useState("");
  const [guardandoMapeo, setGuardandoMapeo] = useState(false);
  const [manualTipo, setManualTipo] = useState<Record<string, string>>({});
  const [manualUuid, setManualUuid] = useState<Record<string, string>>({});
  const [repartoTexto, setRepartoTexto] = useState<Record<string, string>>({});

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    const parametros = new URLSearchParams({ anio: String(anio), mes: String(mes) });
    if (cuentaFiltro) parametros.set("cuenta_id", cuentaFiltro);
    Promise.all([
      pedir<{ cuentas: CuentaBanco[] }>(servidor, token, "/api/v1/banco/cuentas"),
      pedir<{ extractos: Extracto[] }>(servidor, token, "/api/v1/banco/estados"),
      pedir<ReporteBanco>(servidor, token, `/api/v1/banco/conciliacion?${parametros.toString()}`),
    ])
      .then(([c, e, r]) => {
        if (!activo) return;
        setCuentas(c.cuentas);
        setExtractos(e.extractos);
        setReporte(r);
        setCuentaImportar((actual) => actual || c.cuentas[0]?.id || "");
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, cuentaFiltro, recarga, version]);

  async function conciliarAutomatica() {
    setAccionando("automatica");
    setMensaje("");
    try {
      const datos = await pedir<{ conciliados?: number; ambiguos?: number }>(servidor, token, "/api/v1/banco/conciliacion/automatica", { method: "POST" });
      informar(`Conciliación automática ejecutada: ${datos.conciliados ?? 0} movimiento(s) conciliado(s).`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function conciliarManual(movimientoId: string, sugerencia: Sugerencia) {
    setAccionando(`${movimientoId}-${sugerencia.objetivo_uuid}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, {
        method: "POST",
        body: JSON.stringify({ tipo_objetivo: sugerencia.tipo_objetivo, objetivo_uuid: sugerencia.objetivo_uuid }),
      });
      informar("Movimiento conciliado con el documento sugerido.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function conciliarLibre(movimientoId: string) {
    const tipoObjetivo = manualTipo[movimientoId] || "factura";
    const uuid = (manualUuid[movimientoId] || "").trim();
    if (!uuid) {
      informar("Escribe el UUID de la factura o del complemento de pago para conciliar.", "error");
      return;
    }
    setAccionando(`${movimientoId}-manual`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, {
        method: "POST",
        body: JSON.stringify({ tipo_objetivo: tipoObjetivo, objetivo_uuid: uuid }),
      });
      informar("Movimiento conciliado manualmente.");
      setManualUuid((prev) => ({ ...prev, [movimientoId]: "" }));
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function ejecutarReparto(
    movimientoId: string,
    objetivos: Array<{ tipo_objetivo: string; objetivo_uuid: string }>,
    limpiar?: () => void,
  ) {
    if (objetivos.length < 2) {
      informar("Un reparto necesita al menos dos documentos.", "error");
      return;
    }
    setAccionando(`${movimientoId}-reparto`);
    setMensaje("");
    try {
      const datos = await pedir<{ reparto: { enlaces?: unknown[]; importe_objetivo_total?: string; importe_movimiento?: string } }>(
        servidor,
        token,
        `/api/v1/banco/movimientos/${movimientoId}/repartir`,
        { method: "POST", body: JSON.stringify({ objetivos }) },
      );
      informar(
        `Movimiento repartido entre ${datos.reparto.enlaces?.length ?? objetivos.length} documento(s): ` +
          `${datos.reparto.importe_objetivo_total ?? ""} contra ${datos.reparto.importe_movimiento ?? ""}, al centavo.`,
      );
      limpiar?.();
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function repartirLibre(movimientoId: string) {
    const lineas = (repartoTexto[movimientoId] || "")
      .split(/\r?\n/)
      .map((linea) => linea.trim())
      .filter(Boolean);
    if (lineas.length < 2) {
      informar("Escribe al menos dos documentos, uno por línea: factura UUID o rep UUID.", "error");
      return;
    }
    const objetivos = lineas.map((linea) => {
      const partes = linea.split(/\s+/);
      const primero = (partes[0] || "").toLowerCase();
      const uuid = (partes[1] || partes[0] || "").replace(/[;,]/g, "");
      if (partes.length >= 2 && (primero === "factura" || primero === "rep")) {
        return { tipo_objetivo: primero, objetivo_uuid: uuid };
      }
      return { tipo_objetivo: "factura", objetivo_uuid: uuid };
    });
    await ejecutarReparto(movimientoId, objetivos, () => setRepartoTexto((prev) => ({ ...prev, [movimientoId]: "" })));
  }

  function abrirMapeo(cuenta: CuentaBanco) {
    setMapeoCuentaId(cuenta.id);
    setMapeoTexto(cuenta.mapeo ? JSON.stringify(cuenta.mapeo, null, 2) : "");
    setMensaje("");
  }

  async function guardarMapeo(cuentaId: string, quitar = false) {
    let mapeo: unknown = null;
    if (!quitar) {
      const texto = mapeoTexto.trim();
      if (texto) {
        try {
          mapeo = JSON.parse(texto);
        } catch {
          informar("El mapeo no es JSON válido. Corrige la sintaxis antes de guardar.", "error");
          return;
        }
      }
    }
    setGuardandoMapeo(true);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/cuentas/${cuentaId}/mapeo`, {
        method: "PUT",
        body: JSON.stringify({ mapeo }),
      });
      informar(quitar || mapeo === null ? "Mapeo de columnas eliminado." : "Mapeo de columnas guardado.");
      setMapeoCuentaId("");
      setMapeoTexto("");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setGuardandoMapeo(false);
    }
  }

  async function quitarEnlace(movimientoId: string) {
    setAccionando(movimientoId);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movimientoId}/conciliar`, { method: "DELETE" });
      informar("Enlace de conciliación eliminado.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setAccionando("");
    }
  }

  async function importarEstado(evento: FormEvent) {
    evento.preventDefault();
    if (!archivo) {
      informar("Elige un estado de cuenta en Excel, CSV o PDF con capa de texto.", "error");
      return;
    }
    if (!cuentaImportar) {
      informar("Primero crea o elige una cuenta bancaria.", "error");
      return;
    }
    setImportando(true);
    setMensaje("");
    try {
      const cuerpo = new FormData();
      cuerpo.append("archivo", archivo, archivo.name);
      cuerpo.append("cuenta_id", cuentaImportar);
      const datos = await pedir<{ extracto: Extracto; duplicado: boolean; auto_conciliacion?: { conciliados?: number } }>(
        servidor, token, "/api/v1/banco/estados", { method: "POST", body: cuerpo },
      );
      informar(
        datos.duplicado
          ? `El extracto ${datos.extracto.archivo} ya estaba importado en esa cuenta.`
          : `Extracto importado: ${datos.extracto.movimientos_nuevos} movimiento(s) nuevo(s), ${datos.extracto.movimientos_duplicados} duplicado(s); ${datos.auto_conciliacion?.conciliados ?? 0} conciliado(s) automáticamente.`,
      );
      setArchivo(null);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setImportando(false);
    }
  }

  async function crearCuenta(evento: FormEvent) {
    evento.preventDefault();
    setCreandoCuenta(true);
    setMensaje("");
    try {
      const datos = await pedir<{ cuenta: CuentaBanco }>(servidor, token, "/api/v1/banco/cuentas", {
        method: "POST",
        body: JSON.stringify({ banco: nuevoBanco, nombre: nuevoNombre, cuenta: nuevoCuenta, moneda: nuevoMoneda }),
      });
      informar(`Cuenta creada: ${datos.cuenta.banco} ${datos.cuenta.cuenta}.`);
      setNuevoBanco("");
      setNuevoNombre("");
      setNuevoCuenta("");
      setNuevoMoneda("MXN");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setCreandoCuenta(false);
    }
  }

  const totalSinConciliar = reporte?.sin_conciliar.length ?? 0;
  const docsSinRespaldo = [...(reporte?.facturas_pue_sin_respaldo ?? []), ...(reporte?.rep_sin_respaldo ?? [])];
  const cuentaMapeo = cuentas.find((c) => c.id === mapeoCuentaId) || null;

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
            <label>
              Cuenta
              <select value={cuentaFiltro} onChange={(e) => setCuentaFiltro(e.target.value)}>
                <option value="">Todas las cuentas</option>
                {cuentas.map((c) => (
                  <option key={c.id} value={c.id}>{c.banco} · {c.nombre || c.cuenta} ({c.moneda})</option>
                ))}
              </select>
            </label>
          </div>
          {reporte && (
            <div className="acciones-fila">
              <span className="chip chip-muted">{reporte.resumen.movimientos} movimiento(s)</span>
              <span className="chip chip-ok">{reporte.resumen.conciliados} conciliado(s)</span>
              <span className={totalSinConciliar > 0 ? "chip chip-warn" : "chip chip-ok"}>{totalSinConciliar} sin conciliar</span>
            </div>
          )}
        </div>
        {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error" : "aviso aviso-info"}>{mensaje}</div>}
        {cargando && !reporte && <div className="vacio"><strong>Cargando conciliación bancaria.</strong></div>}
        {reporte && (
          <>
            <div className="resumen-factura">
              <div><span>Movimientos del mes</span><strong>{reporte.resumen.movimientos}</strong></div>
              <div><span>Conciliados</span><strong>{reporte.resumen.conciliados}</strong></div>
              <div><span>Sin conciliar</span><strong>{reporte.resumen.sin_conciliar}</strong></div>
              <div><span>Docs sin respaldo</span><strong>{docsSinRespaldo.length}</strong></div>
            </div>
            {Object.keys(reporte.resumen.por_moneda).length > 0 && (
              <div className="tabla-envoltura espacio-arriba">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Moneda</th>
                      <th className="der">Abonos</th>
                      <th className="der">Cargos</th>
                      <th className="der">Conciliado</th>
                      <th className="der">Sin conciliar</th>
                      <th className="der">Diferencia</th>
                      <th>Al centavo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(reporte.resumen.por_moneda).map(([moneda, datos]) => (
                      <tr key={moneda}>
                        <td><strong>{moneda}</strong></td>
                        <td className="der">{datos.abonos.count} · {datos.abonos.importe}</td>
                        <td className="der">{datos.cargos.count} · {datos.cargos.importe}</td>
                        <td className="der">{datos.conciliados} · {datos.conciliados_importe}</td>
                        <td className="der">{datos.sin_conciliar} · {datos.sin_conciliar_importe}</td>
                        <td className="der">{datos.diferencia_absoluta}</td>
                        <td><span className={datos.conciliado_al_centavo ? "chip chip-ok" : "chip chip-warn"}>{datos.conciliado_al_centavo ? "Sí" : "Revisar"}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="nota espacio-arriba">
              Periodo {dosDigitos(reporte.periodo.mes)}/{reporte.periodo.anio} ({reporte.periodo.desde} a {reporte.periodo.hasta}) · empresa {reporte.periodo.empresa_rfc}.
              {reporte.estados_con_diferencia_saldo.length > 0 ? ` Extractos con saldo que no cuadra: ${reporte.estados_con_diferencia_saldo.length}.` : " Sin diferencias de saldo en extractos del periodo."}
            </p>
          </>
        )}
      </section>

      <section className="panel separado">
        <div className="filtros">
          <h3 className="subtitulo">Cuentas bancarias y extractos</h3>
          {puedeEditar && (
            <button className="boton boton-secundario" onClick={() => void conciliarAutomatica()} disabled={accionando !== ""}>
              {accionando === "automatica" ? "Conciliando." : "Conciliar automática"}
            </button>
          )}
        </div>
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr><th>Banco</th><th>Nombre</th><th>Cuenta</th><th>Moneda</th><th>Mapeo de columnas</th><th></th></tr>
            </thead>
            <tbody>
              {cuentas.map((c) => (
                <tr key={c.id}>
                  <td><strong>{c.banco}</strong></td>
                  <td>{c.nombre || "-"}</td>
                  <td className="mono">{c.cuenta}</td>
                  <td>{c.moneda}</td>
                  <td><span className={c.mapeo ? "chip chip-ok" : "chip chip-muted"}>{c.mapeo ? "guardado" : "sin mapeo"}</span></td>
                  <td>
                    {puedeEditar && (
                      <button className="boton boton-fantasma" onClick={() => abrirMapeo(c)}>Editar mapeo</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {cuentas.length === 0 && (
            <div className="vacio">
              <strong>No hay cuentas bancarias.</strong>
              <span>Crea la primera abajo para poder importar estados de cuenta.</span>
            </div>
          )}
        </div>

        {cuentaMapeo && (
          <form
            className="tarjeta-form espacio-arriba"
            onSubmit={(e) => {
              e.preventDefault();
              void guardarMapeo(cuentaMapeo.id);
            }}
          >
            <div className="filtros">
              <h4 className="subtitulo">Mapeo de columnas · {cuentaMapeo.banco} {cuentaMapeo.cuenta}</h4>
              <button className="boton boton-fantasma" type="button" onClick={() => setMapeoCuentaId("")}>Cerrar</button>
            </div>
            <p className="nota">
              JSON con hoja, fila_cabecera, formato_fecha y columnas (fecha, descripcion, monto o cargo/abono, tipo, saldo).
              Déjalo vacío o usa «Quitar mapeo» para que la cuenta vuelva a detectar encabezados automáticamente.
            </p>
            <textarea
              className="textarea-json"
              value={mapeoTexto}
              onChange={(e) => setMapeoTexto(e.target.value)}
              placeholder={'{"columnas":{"fecha":"Día","descripcion":"Mov","monto":"Cuánto","tipo":"Naturaleza"}}'}
              disabled={guardandoMapeo}
            />
            <div className="acciones-fila">
              <button className="boton boton-primario" type="submit" disabled={guardandoMapeo}>
                {guardandoMapeo ? "Guardando." : "Guardar mapeo"}
              </button>
              <button className="boton boton-secundario" type="button" disabled={guardandoMapeo} onClick={() => void guardarMapeo(cuentaMapeo.id, true)}>
                Quitar mapeo
              </button>
            </div>
          </form>
        )}

        <div className="rejilla-dos espacio-arriba">
          <form className="tarjeta-form" onSubmit={importarEstado}>
            <h4 className="subtitulo">Importar estado de cuenta</h4>
            <p className="nota">Excel (.xlsx), CSV o PDF con capa de texto y tabla de columnas del banco. Un PDF escaneado o sin columnas reconocibles se rechaza con explicación. Se concilia automáticamente al guardar.</p>
            <div className="fila-tres">
              <label>
                Cuenta
                <select value={cuentaImportar} onChange={(e) => setCuentaImportar(e.target.value)} disabled={!puedeEditar || importando}>
                  <option value="">Elige cuenta</option>
                  {cuentas.map((c) => (
                    <option key={c.id} value={c.id}>{c.banco} · {c.nombre || c.cuenta}</option>
                  ))}
                </select>
              </label>
              <label>
                Archivo
                <input type="file" accept=".xlsx,.csv,.tsv,.txt,.pdf,application/pdf" disabled={!puedeEditar || importando} onChange={(e) => setArchivo(e.target.files?.[0] || null)} />
              </label>
            </div>
            <button className="boton boton-primario" type="submit" disabled={!puedeEditar || importando || cuentas.length === 0}>
              {importando ? "Importando." : "Importar estado"}
            </button>
            {!puedeEditar && <p className="nota">Tu rol es de solo lectura: no puedes importar estados ni conciliar.</p>}
          </form>

          <form className="tarjeta-form" onSubmit={crearCuenta}>
            <h4 className="subtitulo">Nueva cuenta bancaria</h4>
            <p className="nota">El mapeo de columnas especiales se guarda por API en la cuenta; aquí se capturan los datos básicos.</p>
            <div className="fila-tres">
              <label>
                Banco
                <input value={nuevoBanco} onChange={(e) => setNuevoBanco(e.target.value)} placeholder="BBVA" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Nombre
                <input value={nuevoNombre} onChange={(e) => setNuevoNombre(e.target.value)} placeholder="Cuenta operativa" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Cuenta
                <input value={nuevoCuenta} onChange={(e) => setNuevoCuenta(e.target.value)} placeholder="0123456789" disabled={!puedeEditar || creandoCuenta} />
              </label>
              <label>
                Moneda
                <input value={nuevoMoneda} onChange={(e) => setNuevoMoneda(e.target.value.toUpperCase())} maxLength={3} disabled={!puedeEditar || creandoCuenta} />
              </label>
            </div>
            <button className="boton boton-secundario" type="submit" disabled={!puedeEditar || creandoCuenta}>
              {creandoCuenta ? "Creando." : "Crear cuenta"}
            </button>
          </form>
        </div>

        <h4 className="subtitulo espacio-arriba">Extractos importados</h4>
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr>
                <th>Archivo</th><th>Cuenta</th><th>Periodo</th>
                <th className="der">Saldo inicial</th><th className="der">Saldo final</th>
                <th className="der">Nuevos</th><th>Cuadre de saldo</th><th>Importado</th>
              </tr>
            </thead>
            <tbody>
              {extractos.map((e) => {
                const cuadre = e.cuadre_saldo;
                const textoCuadre = cuadre ? (cuadre.cuadra === true ? "cuadra" : cuadre.cuadra === false ? "no cuadra" : "no verificable") : "sin saldo";
                const claseCuadre = cuadre && cuadre.cuadra === true ? "chip chip-ok" : cuadre && cuadre.cuadra === false ? "chip chip-bad" : "chip chip-muted";
                return (
                  <tr key={e.id}>
                    <td><strong>{e.archivo}</strong><div className="subtexto">{e.moneda}</div></td>
                    <td>{e.banco || "-"}<div className="subtexto">{e.cuenta_nombre || e.cuenta || "-"}</div></td>
                    <td>{fechaCorta(e.periodo_desde)} a {fechaCorta(e.periodo_hasta)}</td>
                    <td className="der">{e.saldo_inicial ?? "-"}</td>
                    <td className="der">{e.saldo_final ?? "-"}</td>
                    <td className="der">{e.movimientos_nuevos}<div className="subtexto">{e.movimientos_duplicados} dup.</div></td>
                    <td><span className={claseCuadre}>{textoCuadre}</span></td>
                    <td>{fechaHora(e.importado_en)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {extractos.length === 0 && <div className="vacio"><strong>Sin extractos importados.</strong><span>Sube un Excel, CSV o PDF con texto del banco.</span></div>}
        </div>
      </section>

      {reporte && (
        <section className="panel separado">
          <h3 className="subtitulo">Conciliación del mes</h3>
          {reporte.conciliados.length === 0 && reporte.sin_conciliar.length === 0 && (
            <div className="vacio"><strong>No hay movimientos bancarios en este periodo.</strong><span>Importa un estado de cuenta o cambia el mes.</span></div>
          )}
          {reporte.sin_conciliar.length > 0 && (
            <>
              <h4 className="subtitulo">Movimientos sin conciliar ({reporte.sin_conciliar.length})</h4>
              <div className="lista-tarjetas">
                {reporte.sin_conciliar.map((item) => {
                  const m = item.movimiento;
                  return (
                    <article key={m.id} className="trabajo-card">
                      <div className="trabajo-fila">
                        <div>
                          <strong>{fechaCorta(m.fecha)} · {m.tipo} · {m.importe} {m.moneda}</strong>
                          <div className="subtexto">{m.banco} · {m.cuenta_nombre} · {m.cuenta}</div>
                        </div>
                        <span className="chip chip-warn">sin conciliar</span>
                      </div>
                      <div className="subtexto">{m.descripcion}{m.referencia ? ` · ref. ${m.referencia}` : ""}</div>
                      {item.sugerencias.length === 0 ? (
                        <div className="nota">Sin sugerencias exactas; revisa importe, fecha o referencia, o concilia a mano con el UUID.</div>
                      ) : (
                        <div className="lista-sugerencias">
                          {item.sugerencias.map((s) => (
                            <div key={`${s.tipo_objetivo}-${s.objetivo_uuid}`} className="acciones-fila">
                              <span className="subtexto">
                                {s.tipo_objetivo} · <span className="mono">{s.objetivo_uuid.slice(0, 8)}.</span> · {s.contraparte_rfc || "-"} · {s.fecha} · {s.importe} {s.moneda} · {s.motivos.join(", ")}
                              </span>
                              {puedeEditar && (
                                <button
                                  className="boton boton-secundario"
                                  disabled={accionando !== ""}
                                  onClick={() => void conciliarManual(m.id, s)}
                                >
                                  {accionando === `${m.id}-${s.objetivo_uuid}` ? "Conciliando." : "Conciliar"}
                                </button>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                      {(item.repartos_sugeridos ?? []).length > 0 && (
                        <div className="lista-sugerencias">
                          {(item.repartos_sugeridos ?? []).map((rep, i) => (
                            <div key={`${m.id}-rep-${i}`} className="acciones-fila">
                              <span className="subtexto">
                                <span className="chip chip-ok">reparto exacto</span>{" "}
                                {rep.objetivos
                                  .map((o) => `${o.tipo_objetivo === "rep" ? "REP" : "factura"} ${o.objetivo_uuid.slice(0, 8)}. (${o.importe})`)
                                  .join(" + ")}{" "}
                                = {rep.importe_total} {rep.moneda} · {rep.contraparte_rfc || "-"}
                              </span>
                              {puedeEditar && (
                                <button
                                  className="boton boton-secundario"
                                  disabled={accionando !== ""}
                                  onClick={() =>
                                    void ejecutarReparto(
                                      m.id,
                                      rep.objetivos.map((o) => ({ tipo_objetivo: o.tipo_objetivo, objetivo_uuid: o.objetivo_uuid })),
                                    )
                                  }
                                >
                                  {accionando === `${m.id}-reparto` ? "Repartiendo." : "Repartir"}
                                </button>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                      {puedeEditar && (
                        <div className="acciones-fila conciliacion-manual">
                          <select
                            value={manualTipo[m.id] || "factura"}
                            onChange={(e) => setManualTipo((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            disabled={accionando !== ""}
                          >
                            <option value="factura">Factura PUE</option>
                            <option value="rep">Complemento REP</option>
                          </select>
                          <input
                            className="mono"
                            value={manualUuid[m.id] || ""}
                            onChange={(e) => setManualUuid((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            placeholder="UUID de la factura o del REP"
                            disabled={accionando !== ""}
                          />
                          <button className="boton boton-primario" type="button" disabled={accionando !== ""} onClick={() => void conciliarLibre(m.id)}>
                            {accionando === `${m.id}-manual` ? "Conciliando." : "Conciliar manual"}
                          </button>
                        </div>
                      )}
                      {puedeEditar && (
                        <details className="reparto-manual">
                          <summary>Repartir entre varios documentos (suma exacta)</summary>
                          <p className="nota">
                            Un documento por línea: <code>factura UUID</code> o <code>rep UUID</code>. La suma de los importes
                            debe ser igual al movimiento; si no cuadra al centavo, el servidor lo rechaza y explica la diferencia.
                          </p>
                          <textarea
                            className="textarea-json"
                            value={repartoTexto[m.id] || ""}
                            onChange={(e) => setRepartoTexto((prev) => ({ ...prev, [m.id]: e.target.value }))}
                            placeholder={"factura 11111111-1111-1111-1111-111111111111\nfactura 22222222-2222-2222-2222-222222222222"}
                            disabled={accionando !== ""}
                          />
                          <div className="acciones-fila">
                            <button
                              className="boton boton-secundario"
                              type="button"
                              disabled={accionando !== ""}
                              onClick={() => void repartirLibre(m.id)}
                            >
                              {accionando === `${m.id}-reparto` ? "Repartiendo." : "Repartir manual"}
                            </button>
                          </div>
                        </details>
                      )}
                    </article>
                  );
                })}
              </div>
            </>
          )}

          {reporte.conciliados.length > 0 && (
            <>
              <h4 className="subtitulo espacio-arriba">Movimientos conciliados ({reporte.conciliados.length})</h4>
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Fecha</th><th>Cuenta</th><th>Movimiento</th><th className="der">Importe</th>
                      <th>Objetivo</th><th className="der">Diferencia</th><th>Origen</th><th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {reporte.conciliados.map((item) => {
                      const m = item.movimiento;
                      const enlaces = item.conciliaciones?.length ? item.conciliaciones : item.conciliacion ? [item.conciliacion] : [];
                      const origen = item.conciliacion ? item.conciliacion.origen : enlaces[0]?.origen || "manual";
                      return (
                        <tr key={m.id}>
                          <td>{fechaCorta(m.fecha)}</td>
                          <td>{m.banco}<div className="subtexto">{m.cuenta_nombre}</div></td>
                          <td>{m.tipo} · {m.descripcion}</td>
                          <td className="der">{m.importe} {m.moneda}</td>
                          <td>
                            {item.reparto && <span className="chip chip-ok">reparto</span>}{" "}
                            {enlaces.length === 0 && <span className="subtexto">sin objetivo visible</span>}
                            {enlaces.map((e) => (
                              <div key={e.id}>
                                <span className="chip chip-muted">{e.tipo_objetivo}</span>{" "}
                                <span className="mono">{e.objetivo?.uuid ? `${e.objetivo.uuid.slice(0, 8)}.` : "-"}</span>{" "}
                                <span className="subtexto">{e.importe_objetivo} {e.objetivo?.moneda || ""}</span>
                                <div className="subtexto">{e.objetivo?.contraparte_nombre || e.objetivo?.contraparte_rfc || e.objetivo?.direccion || ""}</div>
                              </div>
                            ))}
                          </td>
                          <td className="der">{item.conciliacion ? item.conciliacion.diferencia : "0.00"}</td>
                          <td>{origen}</td>
                          <td>
                            {puedeEditar && (
                              <button className="boton boton-fantasma" disabled={accionando !== ""} onClick={() => void quitarEnlace(m.id)}>
                                {accionando === m.id ? "Quitando." : "Quitar enlace"}
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {docsSinRespaldo.length > 0 && (
            <>
              <h4 className="subtitulo espacio-arriba">Documentos sin respaldo bancario ({docsSinRespaldo.length})</h4>
              <p className="nota">{reporte.nota_facturas_pue || "Señales para revisar, no errores."}</p>
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr><th>Tipo</th><th>UUID</th><th>Dirección</th><th>Fecha</th><th className="der">Importe</th><th>Contraparte</th><th>Movimientos parecidos</th></tr>
                  </thead>
                  <tbody>
                    {docsSinRespaldo.slice(0, 60).map((d, i) => (
                      <tr key={`${d.tipo_objetivo}-${d.uuid}-${i}`}>
                        <td>{d.tipo_objetivo || "-"}</td>
                        <td className="mono">{d.uuid ? `${d.uuid.slice(0, 8)}.` : "-"}</td>
                        <td>{d.direccion || "-"}</td>
                        <td>{d.fecha ? fechaCorta(d.fecha) : "-"}</td>
                        <td className="der">{d.importe} {d.moneda}</td>
                        <td>{d.contraparte_nombre || d.contraparte_rfc || "-"}</td>
                        <td>
                          {(d.movimientos_parecidos || []).length === 0
                            ? "ninguno"
                            : `${(d.movimientos_parecidos || []).length} parecido(s): ${(d.movimientos_parecidos || []).slice(0, 2).map((x) => `${x.fecha} ${x.importe} ${x.moneda} ${x.banco}`).join("; ")}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      )}
    </>
  );
}
