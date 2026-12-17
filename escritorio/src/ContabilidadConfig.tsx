import { FormEvent, Fragment, useEffect, useState } from "react";
import { fechaHora, pedir } from "./api";
import { mensajeDe } from "./comun";

type CuentaContable = {
  id: string;
  codigo: string;
  nombre: string;
  tipo: string;
  deducible: boolean;
  contexto: string | null;
  presupuesto_mensual: string | null;
  activa: boolean;
};

type ReglaContable = {
  id: string;
  ambito: string;
  tipo: string;
  patron: string;
  prioridad: number;
  cuenta_id: string;
  cuenta_codigo: string | null;
  cuenta_nombre: string | null;
  cuenta_tipo: string | null;
  activa: boolean;
  nota: string;
};

type ParametrosContables = {
  hora_inicio: string;
  hora_fin: string;
  dias_laborales: number[];
  factor_atipico: string;
  meses_historial: number;
  minimo_facturas_historial: number;
  origen: string;
  actualizado_en: string | null;
};

type ProveedorVigilancia = {
  id: string;
  rfc: string;
  motivo: string;
  fuente: string;
  agregado_en: string;
};

type CuentaEdicion = {
  codigo: string;
  nombre: string;
  tipo: string;
  deducible: boolean;
  contexto: string;
  presupuesto_mensual: string;
  activa: boolean;
};

type ReglaEdicion = {
  ambito: string;
  tipo: string;
  patron: string;
  cuenta_id: string;
  prioridad: number;
  nota: string;
  activa: boolean;
};

const DIAS_SEMANA: Array<[number, string]> = [
  [1, "Lun"], [2, "Mar"], [3, "Mié"], [4, "Jue"], [5, "Vie"], [6, "Sáb"], [7, "Dom"],
];

const TIPOS_CUENTA = [
  ["gasto", "Gasto"],
  ["costo", "Costo"],
  ["ingreso", "Ingreso"],
];

const TIPOS_REGLA = [
  ["clave_prod_serv", "Clave de producto o servicio"],
  ["descripcion", "Texto en la descripción"],
  ["rfc_contraparte", "RFC de la contraparte"],
];

export default function ContabilidadConfig({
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
  const puedeEditar = rol === "administrador" || rol === "fiscalista";
  const [version, setVersion] = useState(0);
  const [cuentas, setCuentas] = useState<CuentaContable[]>([]);
  const [reglas, setReglas] = useState<ReglaContable[]>([]);
  const [parametros, setParametros] = useState<ParametrosContables | null>(null);
  const [proveedores, setProveedores] = useState<ProveedorVigilancia[]>([]);
  const [cargando, setCargando] = useState(false);
  const [mensaje, setMensaje] = useState("");
  const [mensajeTipo, setMensajeTipo] = useState<"info" | "error">("info");
  const [ocupado, setOcupado] = useState("");

  const [cuentaCodigo, setCuentaCodigo] = useState("");
  const [cuentaNombre, setCuentaNombre] = useState("");
  const [cuentaTipo, setCuentaTipo] = useState("gasto");
  const [cuentaDeducible, setCuentaDeducible] = useState(true);
  const [cuentaContexto, setCuentaContexto] = useState("");
  const [cuentaPresupuesto, setCuentaPresupuesto] = useState("");

  const [reglaAmbito, setReglaAmbito] = useState("recibida");
  const [reglaTipo, setReglaTipo] = useState("clave_prod_serv");
  const [reglaPatron, setReglaPatron] = useState("");
  const [reglaCuentaId, setReglaCuentaId] = useState("");
  const [reglaPrioridad, setReglaPrioridad] = useState(100);
  const [reglaActiva, setReglaActiva] = useState(true);
  const [reglaNota, setReglaNota] = useState("");

  const [paramEdit, setParamEdit] = useState<ParametrosContables | null>(null);
  const [cuentaEditId, setCuentaEditId] = useState("");
  const [cuentaEdit, setCuentaEdit] = useState<CuentaEdicion | null>(null);
  const [reglaEditId, setReglaEditId] = useState("");
  const [reglaEdit, setReglaEdit] = useState<ReglaEdicion | null>(null);

  const [vigRfc, setVigRfc] = useState("");
  const [vigMotivo, setVigMotivo] = useState("");
  const [vigFuente, setVigFuente] = useState("");

  function informar(texto: string, tipoMensaje: "info" | "error" = "info") {
    setMensaje(texto);
    setMensajeTipo(tipoMensaje);
  }

  useEffect(() => {
    let activo = true;
    setCargando(true);
    Promise.all([
      pedir<{ cuentas: CuentaContable[] }>(servidor, token, "/api/v1/contabilidad/cuentas"),
      pedir<{ reglas: ReglaContable[] }>(servidor, token, "/api/v1/contabilidad/reglas"),
      pedir<{ parametros: ParametrosContables }>(servidor, token, "/api/v1/contabilidad/parametros"),
      pedir<{ proveedores: ProveedorVigilancia[] }>(servidor, token, "/api/v1/contabilidad/vigilancia"),
    ])
      .then(([c, r, p, v]) => {
        if (!activo) return;
        setCuentas(c.cuentas);
        setReglas(r.reglas);
        setParametros(p.parametros);
        setParamEdit(p.parametros);
        setProveedores(v.proveedores);
      })
      .catch((e) => activo && informar(mensajeDe(e), "error"))
      .finally(() => activo && setCargando(false));
    return () => {
      activo = false;
    };
  }, [servidor, token, recarga, version]);

  function cuentasParaAmbito(ambito: string): CuentaContable[] {
    const activas = cuentas.filter((c) => c.activa);
    if (ambito === "emitida") return activas.filter((c) => c.tipo === "ingreso");
    return activas.filter((c) => c.tipo === "costo" || c.tipo === "gasto");
  }

  async function cargarCatalogoInicial() {
    setOcupado("catalogo");
    setMensaje("");
    try {
      const datos = await pedir<{ creadas: unknown[]; existentes: number }>(servidor, token, "/api/v1/contabilidad/cuentas/iniciales", { method: "POST" });
      informar(`Catálogo sugerido cargado: ${datos.creadas.length} cuenta(s) nueva(s), ${datos.existentes} existente(s).`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function crearCuenta(evento: FormEvent) {
    evento.preventDefault();
    setOcupado("cuenta");
    setMensaje("");
    const esIngreso = cuentaTipo === "ingreso";
    try {
      await pedir(servidor, token, "/api/v1/contabilidad/cuentas", {
        method: "POST",
        body: JSON.stringify({
          codigo: cuentaCodigo.trim(),
          nombre: cuentaNombre.trim(),
          tipo: cuentaTipo,
          deducible: esIngreso ? true : cuentaDeducible,
          contexto: esIngreso || !cuentaContexto ? null : cuentaContexto,
          presupuesto_mensual: esIngreso || !cuentaPresupuesto.trim() ? null : cuentaPresupuesto.trim(),
          activa: true,
        }),
      });
      informar(`Cuenta ${cuentaCodigo.trim().toUpperCase()} creada.`);
      setCuentaCodigo("");
      setCuentaNombre("");
      setCuentaPresupuesto("");
      setCuentaContexto("");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  function abrirEdicionCuenta(cuenta: CuentaContable) {
    setCuentaEditId(cuenta.id);
    setCuentaEdit({
      codigo: cuenta.codigo,
      nombre: cuenta.nombre,
      tipo: cuenta.tipo,
      deducible: cuenta.deducible,
      contexto: cuenta.contexto || "",
      presupuesto_mensual: cuenta.presupuesto_mensual || "",
      activa: cuenta.activa,
    });
    setMensaje("");
  }

  async function guardarCuenta(evento: FormEvent) {
    evento.preventDefault();
    if (!cuentaEdit || !cuentaEditId) return;
    const esIngreso = cuentaEdit.tipo === "ingreso";
    setOcupado(`cuenta-${cuentaEditId}-guardar`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/cuentas/${cuentaEditId}`, {
        method: "PUT",
        body: JSON.stringify({
          codigo: cuentaEdit.codigo.trim(),
          nombre: cuentaEdit.nombre.trim(),
          tipo: cuentaEdit.tipo,
          deducible: esIngreso ? true : cuentaEdit.deducible,
          contexto: esIngreso || !cuentaEdit.contexto ? null : cuentaEdit.contexto,
          presupuesto_mensual: esIngreso || !cuentaEdit.presupuesto_mensual.trim() ? null : cuentaEdit.presupuesto_mensual.trim(),
          activa: cuentaEdit.activa,
        }),
      });
      informar(`Cuenta ${cuentaEdit.codigo.trim().toUpperCase()} actualizada.`);
      setCuentaEditId("");
      setCuentaEdit(null);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function alternarCuenta(cuenta: CuentaContable) {
    setOcupado(`cuenta-${cuenta.id}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/cuentas/${cuenta.id}`, {
        method: "PUT",
        body: JSON.stringify({ activa: !cuenta.activa }),
      });
      informar(`Cuenta ${cuenta.codigo} ${cuenta.activa ? "desactivada" : "activada"}.`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function crearRegla(evento: FormEvent) {
    evento.preventDefault();
    if (!reglaCuentaId) {
      informar("Elige la cuenta contable de la regla.", "error");
      return;
    }
    setOcupado("regla");
    setMensaje("");
    try {
      await pedir(servidor, token, "/api/v1/contabilidad/reglas", {
        method: "POST",
        body: JSON.stringify({
          ambito: reglaAmbito,
          tipo: reglaTipo,
          patron: reglaPatron.trim(),
          cuenta_id: reglaCuentaId,
          prioridad: Number.isFinite(Number(reglaPrioridad)) ? Number(reglaPrioridad) : 100,
          activa: reglaActiva,
          nota: reglaNota.trim(),
        }),
      });
      informar("Regla contable creada.");
      setReglaPatron("");
      setReglaNota("");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  function abrirEdicionRegla(regla: ReglaContable) {
    setReglaEditId(regla.id);
    setReglaEdit({
      ambito: regla.ambito,
      tipo: regla.tipo,
      patron: regla.patron,
      cuenta_id: regla.cuenta_id,
      prioridad: regla.prioridad,
      nota: regla.nota || "",
      activa: regla.activa,
    });
    setMensaje("");
  }

  async function guardarRegla(evento: FormEvent) {
    evento.preventDefault();
    if (!reglaEdit || !reglaEditId) return;
    if (!reglaEdit.cuenta_id) {
      informar("Elige la cuenta contable de la regla.", "error");
      return;
    }
    if (!Number.isFinite(Number(reglaEdit.prioridad))) {
      informar("La prioridad debe ser un número entero entre 0 y 1000.", "error");
      return;
    }
    setOcupado(`regla-${reglaEditId}-guardar`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/reglas/${reglaEditId}`, {
        method: "PUT",
        body: JSON.stringify({
          ambito: reglaEdit.ambito,
          tipo: reglaEdit.tipo,
          patron: reglaEdit.patron.trim(),
          cuenta_id: reglaEdit.cuenta_id,
          prioridad: Number(reglaEdit.prioridad),
          activa: reglaEdit.activa,
          nota: reglaEdit.nota.trim(),
        }),
      });
      informar(`Regla ${reglaEdit.patron.trim()} actualizada.`);
      setReglaEditId("");
      setReglaEdit(null);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function alternarRegla(regla: ReglaContable) {
    setOcupado(`regla-${regla.id}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/reglas/${regla.id}`, {
        method: "PUT",
        body: JSON.stringify({ activa: !regla.activa }),
      });
      informar(`Regla ${regla.patron} ${regla.activa ? "desactivada" : "activada"}.`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function eliminarRegla(regla: ReglaContable) {
    if (!window.confirm(`¿Eliminar la regla ${regla.tipo}: ${regla.patron}? Esta acción no se puede deshacer.`)) return;
    setOcupado(`regla-${regla.id}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/reglas/${regla.id}`, { method: "DELETE" });
      informar(`Regla ${regla.patron} eliminada.`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function guardarParametros(evento: FormEvent) {
    evento.preventDefault();
    if (!paramEdit) return;
    setOcupado("parametros");
    setMensaje("");
    try {
      const datos = await pedir<{ parametros: ParametrosContables }>(servidor, token, "/api/v1/contabilidad/parametros", {
        method: "PUT",
        body: JSON.stringify({
          hora_inicio: paramEdit.hora_inicio,
          hora_fin: paramEdit.hora_fin,
          dias_laborales: [...paramEdit.dias_laborales].sort((a, b) => a - b),
          factor_atipico: String(paramEdit.factor_atipico),
          meses_historial: Number(paramEdit.meses_historial),
          minimo_facturas_historial: Number(paramEdit.minimo_facturas_historial),
        }),
      });
      setParametros(datos.parametros);
      setParamEdit(datos.parametros);
      informar("Parámetros de alertas guardados.");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  function alternarDia(dia: number) {
    if (!paramEdit) return;
    const actuales = paramEdit.dias_laborales || [];
    const nuevos = actuales.includes(dia) ? actuales.filter((d) => d !== dia) : [...actuales, dia];
    setParamEdit({ ...paramEdit, dias_laborales: nuevos });
  }

  async function agregarVigilancia(evento: FormEvent) {
    evento.preventDefault();
    setOcupado("vigilancia");
    setMensaje("");
    try {
      await pedir(servidor, token, "/api/v1/contabilidad/vigilancia", {
        method: "POST",
        body: JSON.stringify({ rfc: vigRfc.trim(), motivo: vigMotivo.trim(), fuente: vigFuente.trim() }),
      });
      informar(`RFC ${vigRfc.trim().toUpperCase()} agregado a la lista de vigilancia.`);
      setVigRfc("");
      setVigMotivo("");
      setVigFuente("");
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function quitarVigilancia(proveedor: ProveedorVigilancia) {
    setOcupado(`vig-${proveedor.rfc}`);
    setMensaje("");
    try {
      await pedir(servidor, token, `/api/v1/contabilidad/vigilancia/${encodeURIComponent(proveedor.rfc)}`, { method: "DELETE" });
      informar(`RFC ${proveedor.rfc} quitado de la lista de vigilancia.`);
      setVersion((v) => v + 1);
    } catch (e) {
      informar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  const cuentasRegla = cuentasParaAmbito(reglaAmbito);
  const cuentaReglaActual = reglaEdit ? cuentas.find((c) => c.id === reglaEdit.cuenta_id) : undefined;
  const cuentasReglaEdicion = reglaEdit
    ? cuentasParaAmbito(reglaEdit.ambito).some((c) => c.id === reglaEdit.cuenta_id) || !cuentaReglaActual
      ? cuentasParaAmbito(reglaEdit.ambito)
      : [cuentaReglaActual, ...cuentasParaAmbito(reglaEdit.ambito)]
    : [];

  return (
    <>
      {mensaje && <div className={mensajeTipo === "error" ? "aviso aviso-error espacio-abajo" : "aviso aviso-info espacio-abajo"}>{mensaje}</div>}
      {!puedeEditar && <div className="aviso aviso-info espacio-abajo">Tu rol es de solo lectura: puedes consultar la configuración, pero no modificarla.</div>}
      {cargando && cuentas.length === 0 && !mensaje && <div className="vacio"><strong>Cargando configuración contable.</strong></div>}

      <section className="panel">
        <div className="filtros">
          <h3 className="subtitulo">Catálogo de cuentas ({cuentas.length})</h3>
          {puedeEditar && (
            <button className="boton boton-secundario" onClick={() => void cargarCatalogoInicial()} disabled={ocupado !== ""}>
              {ocupado === "catalogo" ? "Cargando." : "Cargar cuentas sugeridas"}
            </button>
          )}
        </div>
        {puedeEditar && (
          <form className="tarjeta-form espacio-abajo" onSubmit={crearCuenta}>
            <h4 className="subtitulo">Nueva cuenta contable</h4>
            <div className="fila-cuatro">
              <label>Código<input value={cuentaCodigo} onChange={(e) => setCuentaCodigo(e.target.value.toUpperCase())} placeholder="610-001" disabled={ocupado !== ""} /></label>
              <label>Nombre<input value={cuentaNombre} onChange={(e) => setCuentaNombre(e.target.value)} placeholder="Refacciones y consumibles" disabled={ocupado !== ""} /></label>
              <label>
                Tipo
                <select value={cuentaTipo} onChange={(e) => setCuentaTipo(e.target.value)} disabled={ocupado !== ""}>
                  {TIPOS_CUENTA.map(([valor, etiqueta]) => <option key={valor} value={valor}>{etiqueta}</option>)}
                </select>
              </label>
              <label>
                Contexto
                <select value={cuentaContexto} onChange={(e) => setCuentaContexto(e.target.value)} disabled={ocupado !== "" || cuentaTipo === "ingreso"}>
                  <option value="">Ninguno</option>
                  <option value="vehiculo">Vehículo</option>
                </select>
              </label>
              <label>Presupuesto mensual<input value={cuentaPresupuesto} onChange={(e) => setCuentaPresupuesto(e.target.value)} placeholder="Opcional, ej. 800.00" disabled={ocupado !== "" || cuentaTipo === "ingreso"} /></label>
              <label className="campo-check">
                <input type="checkbox" checked={cuentaDeducible} onChange={(e) => setCuentaDeducible(e.target.checked)} disabled={ocupado !== "" || cuentaTipo === "ingreso"} />
                Deducible
              </label>
            </div>
            <div>
              <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>Crear cuenta</button>
            </div>
          </form>
        )}
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr><th>Código</th><th>Nombre</th><th>Tipo</th><th>Atributos</th><th>Estado</th><th></th></tr>
            </thead>
            <tbody>
              {cuentas.map((c) => (
                <Fragment key={c.id}>
                  <tr>
                    <td className="mono"><strong>{c.codigo}</strong></td>
                    <td>{c.nombre}</td>
                    <td>{c.tipo}</td>
                    <td>
                      {c.deducible ? <span className="chip chip-muted">deducible</span> : <span className="chip chip-warn">no deducible</span>}{" "}
                      {c.contexto && <span className="chip chip-muted">contexto {c.contexto}</span>}{" "}
                      {c.presupuesto_mensual && <span className="chip chip-muted">presupuesto {c.presupuesto_mensual}</span>}
                    </td>
                    <td><span className={c.activa ? "chip chip-ok" : "chip chip-muted"}>{c.activa ? "activa" : "inactiva"}</span></td>
                    <td>
                      {puedeEditar && (
                        <div className="acciones-fila">
                          <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => abrirEdicionCuenta(c)}>
                            {cuentaEditId === c.id ? "Editando" : "Editar"}
                          </button>
                          <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => void alternarCuenta(c)}>
                            {ocupado === `cuenta-${c.id}` ? "Guardando." : c.activa ? "Desactivar" : "Activar"}
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                  {puedeEditar && cuentaEditId === c.id && cuentaEdit && (
                    <tr className="fila-edicion">
                      <td colSpan={6}>
                        <form className="tarjeta-form" onSubmit={guardarCuenta}>
                          <div className="fila-cuatro">
                            <label>
                              Código
                              <input value={cuentaEdit.codigo} onChange={(e) => setCuentaEdit({ ...cuentaEdit, codigo: e.target.value.toUpperCase() })} disabled={ocupado !== ""} />
                            </label>
                            <label>
                              Nombre
                              <input value={cuentaEdit.nombre} onChange={(e) => setCuentaEdit({ ...cuentaEdit, nombre: e.target.value })} disabled={ocupado !== ""} />
                            </label>
                            <label>
                              Tipo
                              <select
                                value={cuentaEdit.tipo}
                                onChange={(e) => {
                                  const tipo = e.target.value;
                                  setCuentaEdit({
                                    ...cuentaEdit,
                                    tipo,
                                    contexto: tipo === "ingreso" ? "" : cuentaEdit.contexto,
                                    deducible: tipo === "ingreso" ? true : cuentaEdit.deducible,
                                    presupuesto_mensual: tipo === "ingreso" ? "" : cuentaEdit.presupuesto_mensual,
                                  });
                                }}
                                disabled={ocupado !== ""}
                              >
                                {TIPOS_CUENTA.map(([valor, etiqueta]) => <option key={valor} value={valor}>{etiqueta}</option>)}
                              </select>
                            </label>
                            <label>
                              Contexto
                              <select value={cuentaEdit.contexto} onChange={(e) => setCuentaEdit({ ...cuentaEdit, contexto: e.target.value })} disabled={ocupado !== "" || cuentaEdit.tipo === "ingreso"}>
                                <option value="">Ninguno</option>
                                <option value="vehiculo">Vehículo</option>
                              </select>
                            </label>
                            <label>
                              Presupuesto mensual
                              <input value={cuentaEdit.presupuesto_mensual} onChange={(e) => setCuentaEdit({ ...cuentaEdit, presupuesto_mensual: e.target.value })} placeholder="Opcional, ej. 800.00" disabled={ocupado !== "" || cuentaEdit.tipo === "ingreso"} />
                            </label>
                            <label className="campo-check">
                              <input type="checkbox" checked={cuentaEdit.deducible} onChange={(e) => setCuentaEdit({ ...cuentaEdit, deducible: e.target.checked })} disabled={ocupado !== "" || cuentaEdit.tipo === "ingreso"} />
                              Deducible
                            </label>
                            <label className="campo-check">
                              <input type="checkbox" checked={cuentaEdit.activa} onChange={(e) => setCuentaEdit({ ...cuentaEdit, activa: e.target.checked })} disabled={ocupado !== ""} />
                              Activa
                            </label>
                          </div>
                          <div className="acciones-fila">
                            <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>
                              {ocupado === `cuenta-${c.id}-guardar` ? "Guardando." : "Guardar cuenta"}
                            </button>
                            <button className="boton boton-secundario" type="button" disabled={ocupado !== ""} onClick={() => { setCuentaEditId(""); setCuentaEdit(null); }}>
                              Cancelar
                            </button>
                          </div>
                        </form>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
          {cuentas.length === 0 && <div className="vacio"><strong>Sin cuentas contables.</strong><span>Carga las cuentas sugeridas o crea la primera.</span></div>}
        </div>
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">Reglas contables ({reglas.length})</h3>
        <p className="nota">La prioridad más alta gana. Si dos reglas de la misma prioridad apuntan a cuentas distintas, el renglón queda pendiente como ambiguo.</p>
        {puedeEditar && (
          <form className="tarjeta-form espacio-abajo" onSubmit={crearRegla}>
            <h4 className="subtitulo">Nueva regla</h4>
            <div className="fila-cuatro">
              <label>
                Ámbito
                <select value={reglaAmbito} onChange={(e) => { setReglaAmbito(e.target.value); setReglaCuentaId(""); }} disabled={ocupado !== ""}>
                  <option value="recibida">Recibida (costos y gastos)</option>
                  <option value="emitida">Emitida (ingresos)</option>
                </select>
              </label>
              <label>
                Tipo
                <select value={reglaTipo} onChange={(e) => setReglaTipo(e.target.value)} disabled={ocupado !== ""}>
                  {TIPOS_REGLA.map(([valor, etiqueta]) => <option key={valor} value={valor}>{etiqueta}</option>)}
                </select>
              </label>
              <label>Patrón<input value={reglaPatron} onChange={(e) => setReglaPatron(e.target.value)} placeholder="Ej. 81111500, software, RFC" disabled={ocupado !== ""} /></label>
              <label>
                Cuenta
                <select value={reglaCuentaId} onChange={(e) => setReglaCuentaId(e.target.value)} disabled={ocupado !== ""}>
                  <option value="">Elige una cuenta</option>
                  {cuentasRegla.map((c) => <option key={c.id} value={c.id}>{c.codigo} · {c.nombre}</option>)}
                </select>
              </label>
              <label>Prioridad<input type="number" min={0} max={1000} value={reglaPrioridad} onChange={(e) => setReglaPrioridad(Number(e.target.value))} disabled={ocupado !== ""} /></label>
              <label>Nota<input value={reglaNota} onChange={(e) => setReglaNota(e.target.value)} placeholder="Opcional" disabled={ocupado !== ""} /></label>
              <label className="campo-check">
                <input type="checkbox" checked={reglaActiva} onChange={(e) => setReglaActiva(e.target.checked)} disabled={ocupado !== ""} />
                Activa
              </label>
            </div>
            <div>
              <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>Crear regla</button>
            </div>
          </form>
        )}
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr><th>Ámbito</th><th>Tipo</th><th>Patrón</th><th>Cuenta</th><th className="der">Prioridad</th><th>Estado</th><th>Nota</th><th></th></tr>
            </thead>
            <tbody>
              {reglas.map((r) => (
                <Fragment key={r.id}>
                  <tr>
                    <td>{r.ambito}</td>
                    <td>{r.tipo}</td>
                    <td className="mono">{r.patron}</td>
                    <td>{r.cuenta_codigo || "-"}<div className="subtexto">{r.cuenta_nombre || ""}</div></td>
                    <td className="der">{r.prioridad}</td>
                    <td><span className={r.activa ? "chip chip-ok" : "chip chip-muted"}>{r.activa ? "activa" : "inactiva"}</span></td>
                    <td>{r.nota || "-"}</td>
                    <td>
                      {puedeEditar && (
                        <div className="acciones-fila">
                          <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => abrirEdicionRegla(r)}>
                            {reglaEditId === r.id ? "Editando" : "Editar"}
                          </button>
                          <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => void alternarRegla(r)}>
                            {ocupado === `regla-${r.id}` ? "Guardando." : r.activa ? "Desactivar" : "Activar"}
                          </button>
                          <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => void eliminarRegla(r)}>Eliminar</button>
                        </div>
                      )}
                    </td>
                  </tr>
                  {puedeEditar && reglaEditId === r.id && reglaEdit && (
                    <tr className="fila-edicion">
                      <td colSpan={8}>
                        <form className="tarjeta-form" onSubmit={guardarRegla}>
                          <div className="fila-cuatro">
                            <label>
                              Ámbito
                              <select value={reglaEdit.ambito} onChange={(e) => setReglaEdit({ ...reglaEdit, ambito: e.target.value, cuenta_id: "" })} disabled={ocupado !== ""}>
                                <option value="recibida">Recibida (costos y gastos)</option>
                                <option value="emitida">Emitida (ingresos)</option>
                              </select>
                            </label>
                            <label>
                              Tipo
                              <select value={reglaEdit.tipo} onChange={(e) => setReglaEdit({ ...reglaEdit, tipo: e.target.value })} disabled={ocupado !== ""}>
                                {TIPOS_REGLA.map(([valor, etiqueta]) => <option key={valor} value={valor}>{etiqueta}</option>)}
                              </select>
                            </label>
                            <label>
                              Patrón
                              <input value={reglaEdit.patron} onChange={(e) => setReglaEdit({ ...reglaEdit, patron: e.target.value })} disabled={ocupado !== ""} />
                            </label>
                            <label>
                              Cuenta
                              <select value={reglaEdit.cuenta_id} onChange={(e) => setReglaEdit({ ...reglaEdit, cuenta_id: e.target.value })} disabled={ocupado !== ""}>
                                <option value="">Elige una cuenta</option>
                                {cuentasReglaEdicion.map((c) => (
                                  <option key={c.id} value={c.id}>
                                    {c.codigo} · {c.nombre}{c.activa ? "" : " (inactiva)"}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <label>
                              Prioridad
                              <input type="number" min={0} max={1000} value={reglaEdit.prioridad} onChange={(e) => setReglaEdit({ ...reglaEdit, prioridad: Number(e.target.value) })} disabled={ocupado !== ""} />
                            </label>
                            <label>
                              Nota
                              <input value={reglaEdit.nota} onChange={(e) => setReglaEdit({ ...reglaEdit, nota: e.target.value })} placeholder="Opcional" disabled={ocupado !== ""} />
                            </label>
                            <label className="campo-check">
                              <input type="checkbox" checked={reglaEdit.activa} onChange={(e) => setReglaEdit({ ...reglaEdit, activa: e.target.checked })} disabled={ocupado !== ""} />
                              Activa
                            </label>
                          </div>
                          <div className="acciones-fila">
                            <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>
                              {ocupado === `regla-${r.id}-guardar` ? "Guardando." : "Guardar regla"}
                            </button>
                            <button className="boton boton-secundario" type="button" disabled={ocupado !== ""} onClick={() => { setReglaEditId(""); setReglaEdit(null); }}>
                              Cancelar
                            </button>
                          </div>
                        </form>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
          {reglas.length === 0 && <div className="vacio"><strong>Sin reglas contables.</strong><span>Crea una regla o responde preguntas recordando la regla.</span></div>}
        </div>
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">Parámetros de alertas</h3>
        {parametros && paramEdit && (
          <form className="tarjeta-form" onSubmit={guardarParametros}>
            <p className="nota">
              Origen: <strong>{parametros.origen}</strong>{parametros.actualizado_en ? ` · actualizado ${fechaHora(parametros.actualizado_en)}` : ""}.
              El horario se evalúa en hora local del CFDI.
            </p>
            <div className="fila-cuatro">
              <label>Hora inicio<input type="time" value={paramEdit.hora_inicio} onChange={(e) => setParamEdit({ ...paramEdit, hora_inicio: e.target.value })} disabled={!puedeEditar || ocupado !== ""} /></label>
              <label>Hora fin<input type="time" value={paramEdit.hora_fin} onChange={(e) => setParamEdit({ ...paramEdit, hora_fin: e.target.value })} disabled={!puedeEditar || ocupado !== ""} /></label>
              <label>Factor atípico<input value={paramEdit.factor_atipico} onChange={(e) => setParamEdit({ ...paramEdit, factor_atipico: e.target.value })} disabled={!puedeEditar || ocupado !== ""} /></label>
              <label>Meses de historial<input type="number" min={1} max={24} value={paramEdit.meses_historial} onChange={(e) => setParamEdit({ ...paramEdit, meses_historial: Number(e.target.value) })} disabled={!puedeEditar || ocupado !== ""} /></label>
              <label>Mínimo facturas historial<input type="number" min={1} max={100} value={paramEdit.minimo_facturas_historial} onChange={(e) => setParamEdit({ ...paramEdit, minimo_facturas_historial: Number(e.target.value) })} disabled={!puedeEditar || ocupado !== ""} /></label>
            </div>
            <div className="acciones-fila">
              <strong className="subtexto">Días laborales:</strong>
              {(paramEdit.dias_laborales || []).length === 0 && <span className="subtexto">ninguno seleccionado</span>}
              <div className="grupo-chips">
                {DIAS_SEMANA.map(([dia, etiqueta]) => {
                  const activo = (paramEdit.dias_laborales || []).includes(dia);
                  return (
                    <button
                      key={dia}
                      type="button"
                      className={activo ? "chip-filtro activo" : "chip-filtro"}
                      disabled={!puedeEditar || ocupado !== ""}
                      onClick={() => alternarDia(dia)}
                    >
                      {etiqueta}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="acciones-fila">
              {puedeEditar && <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>Guardar parámetros</button>}
              <button className="boton boton-secundario" type="button" disabled={ocupado !== ""} onClick={() => setParamEdit(parametros)}>Descartar cambios</button>
            </div>
          </form>
        )}
      </section>

      <section className="panel separado">
        <h3 className="subtitulo">Proveedores en vigilancia ({proveedores.length})</h3>
        <p className="nota">Lista interna de la empresa; las alertas de proveedor en vigilancia se levantan contra facturas recibidas de estos RFC.</p>
        {puedeEditar && (
          <form className="tarjeta-form espacio-abajo" onSubmit={agregarVigilancia}>
            <h4 className="subtitulo">Agregar RFC</h4>
            <div className="fila-cuatro">
              <label>RFC<input value={vigRfc} onChange={(e) => setVigRfc(e.target.value.toUpperCase())} placeholder="PAP990101AB1" disabled={ocupado !== ""} /></label>
              <label>Motivo<input value={vigMotivo} onChange={(e) => setVigMotivo(e.target.value)} placeholder="Motivo interno" disabled={ocupado !== ""} /></label>
              <label>Fuente<input value={vigFuente} onChange={(e) => setVigFuente(e.target.value)} placeholder="Fuente o expediente" disabled={ocupado !== ""} /></label>
            </div>
            <div>
              <button className="boton boton-primario" type="submit" disabled={ocupado !== ""}>Agregar a vigilancia</button>
            </div>
          </form>
        )}
        <div className="tabla-envoltura">
          <table className="tabla tabla-compacta">
            <thead>
              <tr><th>RFC</th><th>Motivo</th><th>Fuente</th><th>Agregado</th><th></th></tr>
            </thead>
            <tbody>
              {proveedores.map((p) => (
                <tr key={p.id}>
                  <td className="mono"><strong>{p.rfc}</strong></td>
                  <td>{p.motivo}</td>
                  <td>{p.fuente || "-"}</td>
                  <td>{fechaHora(p.agregado_en)}</td>
                  <td>
                    {puedeEditar && (
                      <button className="boton boton-fantasma" disabled={ocupado !== ""} onClick={() => void quitarVigilancia(p)}>
                        {ocupado === `vig-${p.rfc}` ? "Quitando." : "Quitar"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {proveedores.length === 0 && <div className="vacio"><strong>Sin proveedores en vigilancia.</strong><span>La lista la alimenta la empresa cuando lo necesita.</span></div>}
        </div>
      </section>
    </>
  );
}
