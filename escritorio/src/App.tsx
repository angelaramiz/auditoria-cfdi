import { FormEvent, Fragment, ReactElement, useEffect, useState } from "react";
import {
  Config,
  DetalleFactura,
  Empresa,
  Excepcion,
  Factura,
  Trabajo,
  Usuario,
  fechaCorta,
  fechaHora,
  guardarConfig,
  leerConfig,
  pedir,
} from "./api";
import { claseEstado, mensajeDe } from "./comun";
import SatVista from "./SatVista";
import IvaVista from "./IvaVista";
import BancoVista from "./BancoVista";
import ContabilidadVista from "./ContabilidadVista";
import VerdadVista from "./VerdadVista";
import PuenteVista from "./PuenteVista";
import { ES_AUDITORIA, MARCA } from "./producto";

type Vista = "facturas" | "excepciones" | "carga" | "sat" | "iva" | "banco" | "contabilidad" | "verdad" | "puente";

const VISTA_INICIAL: Vista = ES_AUDITORIA ? "facturas" : "contabilidad";
const SERVIDOR_INICIAL = MARCA.servidorLocal;

const ICONOS_NAV: Record<Vista, ReactElement> = {
  facturas: (
    <>
      <path d="M7 3h7l4 4v14H7z" />
      <path d="M14 3v4h4" />
      <path d="M9.5 12h5M9.5 16h5" />
    </>
  ),
  excepciones: (
    <>
      <path d="M12 4l9 16H3z" />
      <path d="M12 10v4" />
      <circle cx="12" cy="17" r=".8" fill="currentColor" stroke="none" />
    </>
  ),
  carga: (
    <>
      <path d="M12 16V5" />
      <path d="M8 9l4-4 4 4" />
      <path d="M4 16v3h16v-3" />
    </>
  ),
  sat: (
    <>
      <path d="M4 21h16" />
      <path d="M5 10h14" />
      <path d="M6 10V7l6-3 6 3v3" />
      <path d="M8 10v8M12 10v8M16 10v8" />
    </>
  ),
  iva: (
    <>
      <path d="M6 18L18 6" />
      <circle cx="7.5" cy="7.5" r="2.5" />
      <circle cx="16.5" cy="16.5" r="2.5" />
    </>
  ),
  banco: (
    <>
      <path d="M3 10l9-5 9 5" />
      <path d="M5 10v8M9.5 10v8M14.5 10v8M19 10v8" />
      <path d="M3 20h18" />
    </>
  ),
  contabilidad: (
    <>
      <path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z" />
      <path d="M5 17a3 3 0 0 1 3-3h11" />
      <path d="M9 8h6M9 11h4" />
    </>
  ),
  verdad: (
    <>
      <path d="M12 3l8 3v6c0 4.5-3.2 7.6-8 9-4.8-1.4-8-4.5-8-9V6z" />
      <path d="M8.5 12.2l2.4 2.4 4.6-4.8" />
    </>
  ),
  puente: (
    <>
      <circle cx="6" cy="12" r="2.5" />
      <circle cx="18" cy="12" r="2.5" />
      <path d="M8.5 12h7" />
      <path d="M11.5 9.5L14 12l-2.5 2.5" />
    </>
  ),
};

function IconoNav({ vista }: { vista: Vista }) {
  return (
    <svg
      className="nav-icono"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {ICONOS_NAV[vista]}
    </svg>
  );
}

function iniciales(nombre: string): string {
  const partes = (nombre || "").trim().split(/\s+/).filter(Boolean);
  if (partes.length === 0) return "AC";
  return partes.slice(0, 2).map((parte) => parte[0]?.toUpperCase() || "").join("");
}

function Importe({ valor, moneda }: { valor: string; moneda: string }) {
  return (
    <span className="importe">
      <small>{moneda}</small> {valor}
    </span>
  );
}

function Login({
  config,
  alEntrar,
}: {
  config: Config;
  alEntrar: (servidor: string, sesion: { token: string; usuario: Usuario; empresa: Empresa }, email: string) => Promise<void>;
}) {
  const [servidor, setServidor] = useState(config.servidor || SERVIDOR_INICIAL);
  const [email, setEmail] = useState(config.conexiones[0]?.email || "");
  const [password, setPassword] = useState("");
  const [codigo, setCodigo] = useState("");
  const [accesos, setAccesos] = useState<Array<{ empresa: Empresa; rol: string; servicio: string }>>([]);
  const [cuentaToken, setCuentaToken] = useState<string | null>(null);
  const [cuentaNombre, setCuentaNombre] = useState("");
  const [error, setError] = useState("");
  const [cargando, setCargando] = useState(false);

  useEffect(() => {
    setServidor(config.servidor || SERVIDOR_INICIAL);
  }, [config.servidor]);

  async function canjear(limpio: string, tokenCuenta: string, rfc: string) {
    const s = await pedir<{ token: string; usuario: Usuario; empresa: Empresa }>(limpio, tokenCuenta, "/api/v1/cuenta/acceso", {
      method: "POST",
      body: JSON.stringify({ empresa: rfc }),
    });
    setPassword("");
    setCodigo("");
    setAccesos([]);
    setCuentaToken(null);
    await alEntrar(limpio, s, email.trim().toLowerCase());
  }

  async function enviar(evento: FormEvent) {
    evento.preventDefault();
    setError("");
    const limpio = servidor.trim().replace(/\/+$/, "");
    if (!limpio) {
      setError("Falta la dirección del servidor. Revísala en Soporte técnico.");
      return;
    }
    if (!email.trim()) {
      setError("Escribe el correo de tu cuenta base.");
      return;
    }
    if (!password) {
      setError("Escribe tu contraseña.");
      return;
    }
    setCargando(true);
    try {
      const cuerpo: Record<string, string> = { email: email.trim().toLowerCase(), password };
      if (codigo.trim()) cuerpo.codigo = codigo.trim();
      const r = await pedir<{ token: string; cuenta: { nombre: string; email: string; mfa_activo: boolean } }>(
        limpio,
        null,
        "/api/v1/cuenta/sesiones",
        { method: "POST", body: JSON.stringify(cuerpo) },
      );
      setCuentaNombre(r.cuenta.nombre);
      const acc = await pedir<{ accesos: Array<{ empresa: Empresa; rol: string; servicio: string }> }>(
        limpio,
        r.token,
        "/api/v1/cuenta/accesos",
      );
      if (!acc.accesos.length) {
        setError(
          "Tu cuenta base existe, pero este servicio todavía no tiene una empresa con la operación activa. Soporte técnico debe instalar el servicio (rol Dev), registrar tu empresa y subir tus datos fiscales.",
        );
        return;
      }
      if (acc.accesos.length === 1) {
        await canjear(limpio, r.token, acc.accesos[0].empresa.rfc);
        return;
      }
      setCuentaToken(r.token);
      setAccesos(acc.accesos);
      setPassword("");
      setCodigo("");
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  async function elegirEmpresa(rfc: string) {
    if (!cuentaToken) return;
    setError("");
    setCargando(true);
    try {
      await canjear(servidor.trim().replace(/\/+$/, ""), cuentaToken, rfc);
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setCargando(false);
    }
  }

  return (
    <div className="login-fondo">
      <div className="login-panel">
        <div className="login-marca">
          <div className="logo">{MARCA.iniciales}</div>
          <div>
            <h1>{MARCA.nombre}</h1>
            <p>{MARCA.bajadaLogin}</p>
          </div>
        </div>
        {accesos.length > 0 ? (
          <div className="formulario">
            <div className="login-empresas">
              <div className="etiqueta-seccion">Elige la empresa · {cuentaNombre || email}</div>
              <div className="tarjetas-empresa">
                {accesos.map((a) => (
                  <button
                    key={a.empresa.rfc}
                    type="button"
                    className="tarjeta-empresa"
                    onClick={() => elegirEmpresa(a.empresa.rfc)}
                    disabled={cargando}
                  >
                    <span className="tarjeta-empresa-icono" aria-hidden="true">
                      {a.empresa.nombre.charAt(0).toUpperCase() || "E"}
                    </span>
                    <span className="tarjeta-empresa-texto">
                      <strong>{a.empresa.nombre}</strong>
                      <small>RFC {a.empresa.rfc}</small>
                      <small>Tu rol: {a.rol}</small>
                    </span>
                  </button>
                ))}
              </div>
            </div>
            {error && <div className="aviso aviso-error">{error}</div>}
            <button
              type="button"
              className="boton-enlace"
              onClick={() => {
                setAccesos([]);
                setCuentaToken(null);
                setError("");
              }}
            >
              Volver al inicio de sesión
            </button>
          </div>
        ) : (
          <form onSubmit={enviar} className="formulario">
            <label>
              Correo de tu cuenta base
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="ana@empresa.mx"
                autoComplete="username"
                spellCheck={false}
              />
            </label>
            <label>
              Contraseña
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Tu contraseña"
                autoComplete="current-password"
              />
            </label>
            <label>
              Código MFA (si tu cuenta lo pide)
              <input
                value={codigo}
                onChange={(e) => setCodigo(e.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="123456"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
              />
            </label>
            <p className="login-registro-nota">
              Entras con tu cuenta base: sin RFC ni datos de empresa. Si tu cuenta tiene MFA activo, escribe el código de 6 dígitos de tu app autenticadora. Si aún no tienes una empresa activa en este servicio, Soporte técnico termina la configuración.
            </p>
            {error && <div className="aviso aviso-error">{error}</div>}
            <button className="boton boton-primario boton-ancho" type="submit" disabled={cargando}>
              {cargando ? "Entrando…" : "Entrar"}
            </button>
          </form>
        )}
        <details className="soporte-tecnico">
          <summary>Soporte técnico</summary>
          <label>
            Servidor
            <input
              value={servidor}
              onChange={(e) => setServidor(e.target.value)}
              placeholder={MARCA.servidorRender}
              autoComplete="url"
              spellCheck={false}
            />
          </label>
          <p>Opción para soporte o desarrollo. Si no sabes qué dirección poner, no la cambies.</p>
        </details>
        <p className="nota-pie">
          {MARCA.pieLogin}
        </p>
      </div>
    </div>
  );
}

function DetalleDrawer({
  servidor,
  token,
  detalle,
  rol,
  alCerrar,
  alActualizar,
}: {
  servidor: string;
  token: string;
  detalle: DetalleFactura;
  rol: string;
  alCerrar: () => void;
  alActualizar: () => void;
}) {
  const [notas, setNotas] = useState<Record<number, string>>({});
  const [guardando, setGuardando] = useState<number | null>(null);
  const [error, setError] = useState("");
  const puedeEditar = rol === "administrador" || rol === "fiscalista";
  const f = detalle.factura;

  async function cambiarEstado(id: number, estado: string) {
    setGuardando(id);
    setError("");
    try {
      const nota = (notas[id] || "").trim();
      await pedir(servidor, token, `/api/v1/excepciones/${id}`, {
        method: "PATCH",
        body: JSON.stringify(nota ? { estado, nota } : { estado }),
      });
      alActualizar();
    } catch (e) {
      setError(mensajeDe(e));
    } finally {
      setGuardando(null);
    }
  }

  return (
    <div className="drawer-fondo" onClick={alCerrar}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-cabecera">
          <div>
            <div className="etiqueta-seccion">Detalle trazable</div>
            <h2>{f.nombre_emisor}</h2>
            <div className="mono">{f.uuid_cfdi}</div>
          </div>
          <button className="boton boton-fantasma" onClick={alCerrar} aria-label="Cerrar detalle">
            Cerrar ✕
          </button>
        </div>
        <div className="drawer-cuerpo">
          <div className="resumen-factura">
            <div><span>Estado</span><strong className={claseEstado(f.estado_auditoria)}>{f.estado_auditoria}</strong></div>
            <div><span>Total</span><strong><Importe valor={f.total} moneda={f.moneda} /></strong></div>
            <div><span>Fecha</span><strong>{fechaCorta(f.fecha)}</strong></div>
            <div><span>Emisor</span><strong>{f.rfc_emisor}</strong></div>
            <div><span>Receptor</span><strong>{f.rfc_receptor}</strong></div>
            <div><span>Cuenta</span><strong>{f.cuenta || "Sin asignar"}</strong></div>
          </div>

          {detalle.auditoria ? (
            <section>
              <h3>Puertas de auditoría</h3>
              <p className="nota">
                Última corrida: {fechaHora(detalle.auditoria.ejecutada_en)}. Sin pasar una puerta, la factura no avanza.
              </p>
              <div className="puertas">
                {detalle.auditoria.gates.map((gate) => (
                  <div key={gate.codigo} className={`puerta ${gate.estado === "FALLA" ? "puerta-falla" : "puerta-pasa"}`}>
                    <div className="puerta-cabecera">
                      <span className="puerta-codigo">{gate.codigo}</span>
                      <strong>{gate.nombre}</strong>
                      <span className={gate.estado === "FALLA" ? "chip chip-bad" : "chip chip-ok"}>{gate.estado}</span>
                    </div>
                    {gate.hallazgos.length === 0 ? (
                      <div className="puerta-vacia">Sin hallazgos en esta puerta.</div>
                    ) : (
                      <div className="hallazgos">
                        {gate.hallazgos.map((h) => (
                          <div key={h.id} className="hallazgo">
                            <div className="hallazgo-top">
                              <span className={claseEstado(h.gravedad)}>{h.gravedad}</span>
                              <strong className="mono">{h.codigo}</strong>
                              <span className="hallazgo-estado">{h.estado}</span>
                            </div>
                            <p>{h.mensaje}</p>
                            <dl>
                              <div><dt>Esperado</dt><dd>{h.esperado || "—"}</dd></div>
                              <div><dt>Encontrado</dt><dd>{h.encontrado || "—"}</dd></div>
                              <div><dt>Causante</dt><dd>{h.causante || "—"}</dd></div>
                              {h.accion && <div><dt>Acción</dt><dd>{h.accion}</dd></div>}
                              {h.nota && <div><dt>Nota</dt><dd>{h.nota}</dd></div>}
                            </dl>
                            {puedeEditar && h.gravedad !== "INFO" && (
                              <div className="acciones-excepcion">
                                <input
                                  placeholder="Nota para el expediente (opcional)"
                                  value={notas[h.id] || ""}
                                  onChange={(e) => setNotas({ ...notas, [h.id]: e.target.value })}
                                />
                                <button className="boton boton-secundario" disabled={guardando === h.id} onClick={() => cambiarEstado(h.id, "en_revision")}>
                                  En revisión
                                </button>
                                <button className="boton boton-primario" disabled={guardando === h.id} onClick={() => cambiarEstado(h.id, "resuelto")}>
                                  Resolver
                                </button>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
              {error && <div className="aviso aviso-error">{error}</div>}
            </section>
          ) : (
            <div className="aviso">Esta factura todavía no tiene auditoría.</div>
          )}

          <section>
            <h3>Conceptos</h3>
            <table className="tabla tabla-compacta">
              <thead>
                <tr><th>Descripción</th><th>Cant.</th><th>Val. unitario</th><th>IVA</th><th>Importe</th></tr>
              </thead>
              <tbody>
                {detalle.conceptos.map((c, i) => (
                  <tr key={`${c.clave_prod_serv}-${i}`}>
                    <td>{c.descripcion}<div className="mono subtexto">{c.clave_prod_serv}</div></td>
                    <td>{c.cantidad}</td>
                    <td>{c.valor_unitario}</td>
                    <td>{c.iva_exento ? "Exento" : `${(Number(c.tasa_iva) * 100).toFixed(0)}%`}</td>
                    <td><Importe valor={c.importe} moneda={f.moneda} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section>
            <h3>Trazabilidad</h3>
            {detalle.trazabilidad.length === 0 ? (
              <p className="nota">Sin archivo de importación asociado.</p>
            ) : (
              <ul className="trazas">
                {detalle.trazabilidad.map((t, i) => (
                  <li key={`${t.importacion_id}-${i}`}>
                    <strong>{t.nombre}</strong> · {t.estado} · {fechaHora(t.creado_en)}
                    <div className="mono subtexto">{t.origen}</div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}

export default function App() {
  const [config, setConfig] = useState<Config>({ servidor: SERVIDOR_INICIAL, conexiones: [], token: null });
  const [listo, setListo] = useState(false);
  const [sesion, setSesion] = useState<{ token: string; usuario: Usuario; empresa: Empresa } | null>(null);
  const [vista, setVista] = useState<Vista>(VISTA_INICIAL);
  const [facturas, setFacturas] = useState<Factura[]>([]);
  const [totalFacturas, setTotalFacturas] = useState(0);
  const [filtroEstado, setFiltroEstado] = useState("");
  const [texto, setTexto] = useState("");
  const [textoAplicado, setTextoAplicado] = useState("");
  const [excepciones, setExcepciones] = useState<Excepcion[]>([]);
  const [filtroExcEstado, setFiltroExcEstado] = useState("abierto");
  const [filtroCausante, setFiltroCausante] = useState("");
  const [trabajos, setTrabajos] = useState<Trabajo[]>([]);
  const [detalle, setDetalle] = useState<DetalleFactura | null>(null);
  const [recarga, setRecarga] = useState(0);
  const [recargaTrabajos, setRecargaTrabajos] = useState(0);
  const [aviso, setAviso] = useState("");
  const [cargando, setCargando] = useState(false);
  const [subiendo, setSubiendo] = useState(false);
  const [notas, setNotas] = useState<Record<number, string>>({});
  const [guardandoExc, setGuardandoExc] = useState<number | null>(null);
  const [menuColapsado, setMenuColapsado] = useState(false);

  useEffect(() => {
    try {
      setMenuColapsado(window.localStorage.getItem("auditoria.menu.colapsado") === "1");
    } catch {
      /* almacenamiento local no disponible */
    }
  }, []);

  function alternarMenu() {
    setMenuColapsado((actual) => {
      const nuevo = !actual;
      try {
        window.localStorage.setItem("auditoria.menu.colapsado", nuevo ? "1" : "0");
      } catch {
        /* sin persistencia: el menú sigue funcionando en memoria */
      }
      return nuevo;
    });
  }

  useEffect(() => {
    let activo = true;
    (async () => {
      const cargada = await leerConfig();
      if (!activo) return;
      setConfig(cargada);
      const token = cargada.token;
      if (token) {
        try {
          const yo = await pedir<{ usuario: Usuario; empresa: Empresa }>(cargada.servidor, token, "/api/v1/yo");
          if (activo) setSesion({ token, usuario: yo.usuario, empresa: yo.empresa });
        } catch {
          const limpia = { ...cargada, token: null };
          setConfig(limpia);
          await guardarConfig(limpia);
        }
      }
      if (activo) setListo(true);
    })();
    return () => {
      activo = false;
    };
  }, []);

  async function entrar(servidor: string, s: { token: string; usuario: Usuario; empresa: Empresa }, email: string) {
    const limpio = servidor.replace(/\/+$/, "");
    const conexion = {
      servidor: limpio,
      empresa: s.empresa.rfc,
      email,
      alias: s.empresa.nombre,
      nombre_empresa: s.empresa.nombre,
    };
    const conexiones = [conexion, ...config.conexiones.filter((c) => !(c.servidor === limpio && c.empresa === conexion.empresa && c.email === conexion.email && c.alias === conexion.alias))].slice(0, 8);
    const nueva: Config = { ...config, servidor: limpio, conexiones, token: s.token };
    setConfig(nueva);
    await guardarConfig(nueva);
    setSesion({ token: s.token, usuario: s.usuario, empresa: s.empresa });
    setVista(VISTA_INICIAL);
    setDetalle(null);
    setAviso("");
  }

  async function salir() {
    if (sesion) {
      try {
        await pedir(config.servidor, sesion.token, "/api/v1/sesiones/actual", { method: "DELETE" });
      } catch {
        /* la sesión local se limpia igual */
      }
    }
    const nueva: Config = { ...config, token: null };
    setConfig(nueva);
    await guardarConfig(nueva);
    setSesion(null);
    setDetalle(null);
    setFacturas([]);
    setExcepciones([]);
    setTrabajos([]);
  }

  useEffect(() => {
    if (!sesion) return;
    let activo = true;
    setAviso("");
    if (vista === "facturas") {
      setCargando(true);
      const params = new URLSearchParams();
      if (filtroEstado) params.set("estado", filtroEstado);
      if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
      pedir<{ facturas: Factura[]; total: number }>(config.servidor, sesion.token, `/api/v1/facturas?${params.toString()}`)
        .then((datos) => {
          if (!activo) return;
          setFacturas(datos.facturas);
          setTotalFacturas(datos.total);
        })
        .catch((e) => activo && setAviso(mensajeDe(e)))
        .finally(() => activo && setCargando(false));
    } else if (vista === "excepciones") {
      setCargando(true);
      const params = new URLSearchParams();
      if (filtroExcEstado !== "todos") params.set("estado", filtroExcEstado);
      if (filtroCausante) params.set("causante", filtroCausante);
      pedir<{ excepciones: Excepcion[] }>(config.servidor, sesion.token, `/api/v1/excepciones?${params.toString()}`)
        .then((datos) => activo && setExcepciones(datos.excepciones))
        .catch((e) => activo && setAviso(mensajeDe(e)))
        .finally(() => activo && setCargando(false));
    }
    return () => {
      activo = false;
    };
  }, [sesion, vista, filtroEstado, textoAplicado, filtroExcEstado, filtroCausante, recarga, config.servidor]);

  useEffect(() => {
    if (!sesion || vista !== "carga") return;
    let activo = true;
    const cargar = () => {
      pedir<{ trabajos: Trabajo[] }>(config.servidor, sesion.token, "/api/v1/trabajos?limite=12")
        .then((datos) => activo && setTrabajos(datos.trabajos))
        .catch((e) => activo && setAviso(mensajeDe(e)));
    };
    cargar();
    const timer = window.setInterval(cargar, 1800);
    return () => {
      activo = false;
      window.clearInterval(timer);
    };
  }, [sesion, vista, config.servidor, recargaTrabajos]);

  async function abrirDetalle(uuid: string) {
    if (!sesion) return;
    try {
      const datos = await pedir<DetalleFactura>(config.servidor, sesion.token, `/api/v1/facturas/${uuid}`);
      setDetalle(datos);
    } catch (e) {
      setAviso(mensajeDe(e));
    }
  }

  async function actualizarExcepcion(id: number, estado: string) {
    if (!sesion) return;
    setGuardandoExc(id);
    try {
      const nota = (notas[id] || "").trim();
      await pedir(config.servidor, sesion.token, `/api/v1/excepciones/${id}`, {
        method: "PATCH",
        body: JSON.stringify(nota ? { estado, nota } : { estado }),
      });
      setRecarga((r) => r + 1);
      setAviso("Excepción actualizada.");
    } catch (e) {
      setAviso(mensajeDe(e));
    } finally {
      setGuardandoExc(null);
    }
  }

  async function subirArchivos(archivos: FileList | null) {
    if (!sesion || !archivos || archivos.length === 0) return;
    setSubiendo(true);
    setAviso("");
    let subidos = 0;
    try {
      for (const archivo of Array.from(archivos)) {
        const cuerpo = new FormData();
        cuerpo.append("archivo", archivo, archivo.name);
        await pedir(config.servidor, sesion.token, "/api/v1/archivos", { method: "POST", body: cuerpo });
        subidos += 1;
      }
      setRecargaTrabajos((r) => r + 1);
      setAviso(`${subidos} archivo(s) en cola. El worker los procesa en segundo plano.`);
    } catch (e) {
      setAviso(subidos > 0 ? `Se subieron ${subidos} archivo(s), pero falló el siguiente: ${mensajeDe(e)}` : mensajeDe(e));
      setRecargaTrabajos((r) => r + 1);
    } finally {
      setSubiendo(false);
    }
  }

  if (!listo) {
    return <div className="cargando-pantalla">{MARCA.cargando}</div>;
  }

  if (!sesion) {
    return <Login config={config} alEntrar={entrar} />;
  }

  const puedeEditar = sesion.usuario.rol === "administrador" || sesion.usuario.rol === "fiscalista";
  const titulos: Record<Vista, { titulo: string; sub: string }> = {
    facturas: { titulo: "Bandeja de facturas", sub: "Facturas recibidas y su resultado en las seis puertas." },
    excepciones: { titulo: "Excepciones", sub: "Bloqueos y alertas que necesitan a alguien del equipo." },
    carga: { titulo: "Cargar archivos", sub: "XML, ZIP, PDF, Excel o CSV; el servidor decide y procesa." },
    sat: { titulo: "Módulo SAT / PAC", sub: "Descargas de CFDI emitidos y recibidos con e.firma, programación mensual y estatus." },
    iva: { titulo: "Libro de IVA", sub: "IVA causado, acreditable y no acreditable del mes con evidencia." },
    banco: { titulo: "Conciliación bancaria", sub: "Cuentas, estados de cuenta, movimientos y cruce contra facturas y REP." },
    contabilidad: { titulo: "Contabilidad y resultados", sub: "Estado de resultados, cola de dudas, catálogo, reglas y alertas fiscales del mes." },
    verdad: { titulo: "Fuente de verdad", sub: "Expediente por factura: sello, XML, SAT, pagos, banco, IVA y contabilidad; descarta falsos positivos con motivo." },
    puente: { titulo: "Puente entre servicios", sub: "Enlace con el servicio par: comparte facturas verificadas y la base contable del mes." },
  };
  const navegacionAuditoria: Array<{ grupo: string; clave: Vista; etiqueta: string; descripcion: string; contador: string | number }> = [
    { grupo: "Día a día", clave: "facturas", etiqueta: "Facturas", descripcion: "Bandeja de facturas recibidas y su resultado", contador: vista === "facturas" ? totalFacturas : "→" },
    { grupo: "Día a día", clave: "excepciones", etiqueta: "Excepciones", descripcion: "Bloqueos y alertas por resolver", contador: vista === "excepciones" ? excepciones.length : "→" },
    { grupo: "Día a día", clave: "carga", etiqueta: "Cargar archivo", descripcion: "Subir XML, ZIP, PDF, Excel o CSV", contador: "↑" },
    { grupo: "Día a día", clave: "verdad", etiqueta: "Fuente de verdad", descripcion: "Expediente por factura, evidencia y descartes", contador: "" },
    { grupo: "Cierre mensual", clave: "iva", etiqueta: "Libro de IVA", descripcion: "IVA causado, acreditable y no acreditable", contador: "" },
    { grupo: "Cierre mensual", clave: "banco", etiqueta: "Banco", descripcion: "Conciliación bancaria de pagos", contador: "" },
    { grupo: "SAT", clave: "sat", etiqueta: "SAT / PAC", descripcion: "Descargas con e.firma, programación mensual y estatus", contador: "" },
    { grupo: "Conexiones", clave: "puente", etiqueta: "Puente", descripcion: "Enlace con el servicio de Contabilidad", contador: "" },
  ];
  const navegacionContabilidad: Array<{ grupo: string; clave: Vista; etiqueta: string; descripcion: string; contador: string | number }> = [
    { grupo: "Cierre mensual", clave: "contabilidad", etiqueta: "Resultados", descripcion: "Estado de resultados, cola de dudas, catálogo, reglas y alertas", contador: "" },
    { grupo: "Día a día", clave: "carga", etiqueta: "Cargar archivo", descripcion: "Subir XML, ZIP o CSV de facturas", contador: "↑" },
    { grupo: "SAT", clave: "sat", etiqueta: "SAT / PAC", descripcion: "Descarga masiva con e.firma, programación mensual y estatus", contador: "" },
    { grupo: "Conexiones", clave: "puente", etiqueta: "Puente", descripcion: "Enlace con el servicio de Auditoría", contador: "" },
  ];
  const navegacion = ES_AUDITORIA ? navegacionAuditoria : navegacionContabilidad;

  return (
    <div className={menuColapsado ? "app menu-colapsado" : "app"}>
      <aside className="lateral">
        <div className="lateral-cabecera">
          <div className="marca">
            <div className="logo">{MARCA.iniciales}</div>
            <div className="marca-texto">
              <strong>{MARCA.nombre}</strong>
              <span>{MARCA.subtitulo}</span>
            </div>
          </div>
          <button
            type="button"
            className="menu-toggle"
            onClick={alternarMenu}
            aria-label={menuColapsado ? "Expandir menú" : "Contraer menú"}
            aria-expanded={!menuColapsado}
            title={menuColapsado ? "Expandir menú" : "Contraer menú"}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              {menuColapsado ? <path d="M9 6l6 6-6 6" /> : <path d="M15 6l-6 6 6 6" />}
            </svg>
          </button>
        </div>
        <nav className="nav" aria-label="Secciones de la mesa de trabajo">
          {navegacion.map((item, indice) => (
            <Fragment key={item.clave}>
              {(indice === 0 || navegacion[indice - 1].grupo !== item.grupo) && (
                <span className="nav-grupo">{item.grupo}</span>
              )}
              <button
                className={vista === item.clave ? "nav-item activo" : "nav-item"}
                onClick={() => setVista(item.clave)}
                aria-label={item.etiqueta}
                title={item.descripcion}
                aria-current={vista === item.clave ? "page" : undefined}
              >
                <IconoNav vista={item.clave} />
                <span className="nav-item-texto">{item.etiqueta}</span>
                <em>{item.contador}</em>
              </button>
            </Fragment>
          ))}
        </nav>
        <div className="lateral-pie">
          <div className="empresa-chip" title={`${sesion.empresa.nombre} · ${sesion.empresa.rfc}`}>
            <strong>{sesion.empresa.nombre}</strong>
            <span className="mono">{sesion.empresa.rfc}</span>
          </div>
          <div className="usuario-chip" title={`${sesion.usuario.nombre} · ${sesion.usuario.rol}`}>
            <div className="usuario-avatar" aria-hidden="true">{iniciales(sesion.usuario.nombre)}</div>
            <div className="usuario-texto">
              <strong>{sesion.usuario.nombre}</strong>
              <span>{sesion.usuario.email} · {sesion.usuario.rol}</span>
            </div>
          </div>
          <div className="servidor-chip" title={config.servidor}>{config.servidor.replace(/^https?:\/\//, "")}</div>
          <button className="boton boton-fantasma boton-ancho boton-salir" onClick={salir} aria-label="Cerrar sesión" title="Cerrar sesión">
            <svg className="boton-icono" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M10 5H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h4" />
              <path d="M15 8l4 4-4 4" />
              <path d="M19 12H9" />
            </svg>
            <span className="boton-texto">Cerrar sesión</span>
          </button>
        </div>
      </aside>

      <main className="principal">
        <header className="cabecera">
          <div>
            <span className="migas">{MARCA.nombre} / {MARCA.subtitulo} / {titulos[vista].titulo}</span>
            <h1>{titulos[vista].titulo}</h1>
            <p>{titulos[vista].sub}</p>
          </div>
          <button className="boton boton-secundario" onClick={() => (vista === "carga" ? setRecargaTrabajos((r) => r + 1) : setRecarga((r) => r + 1))} disabled={cargando}>
            {cargando ? "Actualizando…" : "Actualizar"}
          </button>
        </header>

        {aviso && <div className="aviso aviso-info">{aviso}</div>}

        {vista === "facturas" && (
          <section className="panel">
            <div className="filtros">
              <div className="grupo-chips">
                {[
                  ["", "Todas"],
                  ["EXCEPCION", "Con excepción"],
                  ["LISTO", "Listas"],
                  ["SIN_AUDITORIA", "Sin auditar"],
                ].map(([valor, etiqueta]) => (
                  <button key={valor} className={filtroEstado === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltroEstado(valor)}>
                    {etiqueta}
                  </button>
                ))}
              </div>
              <form
                className="buscador"
                onSubmit={(e) => {
                  e.preventDefault();
                  setTextoAplicado(texto);
                }}
              >
                <input value={texto} onChange={(e) => setTexto(e.target.value)} placeholder="Buscar por emisor, RFC o UUID" />
                <button className="boton boton-secundario" type="submit">Buscar</button>
              </form>
            </div>
            <div className="tabla-envoltura">
              <table className="tabla">
                <thead>
                  <tr>
                    <th>Fecha</th>
                    <th>Proveedor</th>
                    <th>UUID</th>
                    <th className="der">Total</th>
                    <th>Estado</th>
                    <th className="der">Bloqueos</th>
                    <th className="der">Hallazgos</th>
                  </tr>
                </thead>
                <tbody>
                  {facturas.map((f) => (
                    <tr key={f.uuid_cfdi} className="fila-click" onClick={() => abrirDetalle(f.uuid_cfdi)}>
                      <td>{fechaCorta(f.fecha)}</td>
                      <td>
                        <strong>{f.nombre_emisor}</strong>
                        <div className="mono subtexto">{f.rfc_emisor}</div>
                      </td>
                      <td className="mono">{f.uuid_cfdi.slice(0, 8)}…</td>
                      <td className="der"><Importe valor={f.total} moneda={f.moneda} /></td>
                      <td><span className={claseEstado(f.estado_auditoria)}>{f.estado_auditoria.replace("_", " ")}</span></td>
                      <td className="der">{f.bloqueos_abiertos > 0 ? <span className="chip chip-bad">{f.bloqueos_abiertos}</span> : <span className="chip chip-ok">0</span>}</td>
                      <td className="der">{f.hallazgos}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!cargando && facturas.length === 0 && (
                <div className="vacio">
                  <strong>No hay facturas con este filtro.</strong>
                  <span>Sube un XML o ZIP desde «Cargar archivo» para empezar.</span>
                </div>
              )}
            </div>
          </section>
        )}

        {vista === "excepciones" && (
          <section className="panel">
            <div className="filtros">
              <div className="grupo-chips">
                {[
                  ["abierto", "Abiertas"],
                  ["en_revision", "En revisión"],
                  ["resuelto", "Resueltas"],
                  ["aceptado", "Aceptadas"],
                  ["todos", "Todas"],
                ].map(([valor, etiqueta]) => (
                  <button key={valor} className={filtroExcEstado === valor ? "chip-filtro activo" : "chip-filtro"} onClick={() => setFiltroExcEstado(valor)}>
                    {etiqueta}
                  </button>
                ))}
              </div>
              <select value={filtroCausante} onChange={(e) => setFiltroCausante(e.target.value)} className="select">
                <option value="">Todos los responsables</option>
                <option value="proveedor">Proveedor</option>
                <option value="interno">Interno</option>
                <option value="fiscalista">Fiscalista</option>
                <option value="sistema">Sistema</option>
              </select>
            </div>
            {!cargando && excepciones.length === 0 && (
              <div className="vacio">
                <strong>Sin excepciones en este estado.</strong>
                <span>Buen momento para revisar la bandeja o tomar un café.</span>
              </div>
            )}
            <div className="excepciones">
              {excepciones.map((x) => (
                <article key={x.id} className="excepcion-card">
                  <div className="excepcion-cabecera">
                    <div className="excepcion-titulo">
                      <span className={claseEstado(x.gravedad)}>{x.gravedad}</span>
                      <strong className="mono">{x.codigo}</strong>
                      <span className="chip chip-muted">{x.gate}</span>
                      <span className={claseEstado(x.estado)}>{x.estado.replace("_", " ")}</span>
                    </div>
                    <button className="boton boton-fantasma" onClick={() => abrirDetalle(x.factura.uuid_cfdi)}>
                      Abrir factura →
                    </button>
                  </div>
                  <p className="excepcion-mensaje">{x.mensaje}</p>
                  <div className="excepcion-factura">
                    <span><strong>{x.factura.nombre_emisor}</strong> · {x.factura.uuid_cfdi.slice(0, 8)}… · {fechaCorta(x.factura.fecha)}</span>
                    <Importe valor={x.factura.total} moneda={x.factura.moneda} />
                  </div>
                  <dl className="excepcion-datos">
                    <div><dt>Esperado</dt><dd>{x.esperado || "—"}</dd></div>
                    <div><dt>Encontrado</dt><dd>{x.encontrado || "—"}</dd></div>
                    <div><dt>Causante</dt><dd>{x.causante || "—"}</dd></div>
                    {x.accion && <div><dt>Acción</dt><dd>{x.accion}</dd></div>}
                    {x.nota && <div><dt>Nota</dt><dd>{x.nota}</dd></div>}
                  </dl>
                  {puedeEditar && (
                    <div className="acciones-excepcion">
                      <input
                        placeholder="Nota para el expediente (opcional)"
                        value={notas[x.id] || ""}
                        onChange={(e) => setNotas({ ...notas, [x.id]: e.target.value })}
                      />
                      <button className="boton boton-secundario" disabled={guardandoExc === x.id} onClick={() => actualizarExcepcion(x.id, "en_revision")}>
                        En revisión
                      </button>
                      <button className="boton boton-primario" disabled={guardandoExc === x.id} onClick={() => actualizarExcepcion(x.id, "resuelto")}>
                        Resolver
                      </button>
                    </div>
                  )}
                </article>
              ))}
            </div>
          </section>
        )}

        {vista === "carga" && (
          <section className="panel">
            <label className={subiendo ? "dropzone dropzone-ocupada" : "dropzone"}>
              <input
                type="file"
                multiple
                accept=".xml,.zip,.pdf,.xlsx,.xlsm,.csv,.tsv"
                disabled={subiendo}
                onChange={(e) => {
                  void subirArchivos(e.target.files);
                  e.target.value = "";
                }}
              />
              <div className="dropzone-icono">↑</div>
              <strong>{subiendo ? "Subiendo archivos…" : "Arrastra o elige archivos para cargar"}</strong>
              <span>XML, ZIP de descarga masiva, PDF, Excel o CSV. Tamaño máximo configurable en el servidor.</span>
            </label>
            <div className="nota-worker">
              El archivo se guarda por empresa y entra a la cola. El <strong>worker</strong> lo procesa y aquí verás el resultado; luego podrás abrirlo en la bandeja.
            </div>
            <h3 className="subtitulo">Trabajos recientes</h3>
            {trabajos.length === 0 && (
              <div className="vacio">
                <strong>Todavía no hay trabajos.</strong>
                <span>Sube tu primer XML para verlo auditado.</span>
              </div>
            )}
            <div className="trabajos">
              {trabajos.map((t) => (
                <article key={t.id} className="trabajo-card">
                  <div className="trabajo-fila">
                    <div>
                      <strong>{t.parametros.nombre_original || "Archivo"}</strong>
                      <span className="subtexto"> · {fechaHora(t.creado_en)}</span>
                    </div>
                    <span className={claseEstado(t.estado)}>{t.estado}</span>
                  </div>
                  {(t.estado === "pendiente" || t.estado === "procesando") && (
                    <div className="barra"><div className="barra-relleno" style={{ width: `${Math.max(6, t.progreso)}%` }} /></div>
                  )}
                  {t.estado === "terminado" && t.resultado && (
                    <div className="trabajo-resultado">
                      <span><strong>{t.resultado.facturas_guardadas}</strong> factura(s)</span>
                      {ES_AUDITORIA ? (
                        <>
                          <span><strong>{t.resultado.auditorias_guardadas}</strong> auditoría(s)</span>
                          <span><strong>{t.resultado.hallazgos_guardados}</strong> hallazgo(s)</span>
                        </>
                      ) : (
                        (t.resultado.contabilidad || []).slice(0, 2).map((p) => (
                          <span key={`${p.anio}-${p.mes}`}>
                            <strong>{p.preguntas_abiertas ?? 0}</strong> duda(s) · <strong>{p.pendientes ?? 0}</strong> pendiente(s) · {String(p.mes).padStart(2, "0")}/{p.anio}
                          </span>
                        ))
                      )}
                      {t.resultado.omitidos?.length > 0 && <span className="chip chip-warn">{t.resultado.omitidos.length} omitido(s)</span>}
                      {t.resultado.facturas_guardadas > 0 && (
                        <button
                          className="boton boton-secundario"
                          onClick={() => {
                            setVista(ES_AUDITORIA ? "facturas" : "contabilidad");
                            setRecarga((r) => r + 1);
                          }}
                        >
                          {ES_AUDITORIA ? "Ver en bandeja →" : "Ver resultados →"}
                        </button>
                      )}
                    </div>
                  )}
                  {t.estado === "fallido" && <div className="aviso aviso-error">{t.error || "El trabajo falló sin detalle."}</div>}
                  {t.estado === "terminado" && t.resultado?.omitidos?.slice(0, 3).map((m, i) => (
                    <div key={i} className="nota">Omitido: {m}</div>
                  ))}
                </article>
              ))}
            </div>
          </section>
        )}

        {vista === "sat" && <SatVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "iva" && <IvaVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "banco" && <BancoVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "contabilidad" && <ContabilidadVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "verdad" && <VerdadVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
        {vista === "puente" && <PuenteVista servidor={config.servidor} token={sesion.token} rol={sesion.usuario.rol} recarga={recarga} />}
      </main>

      {detalle && (
        <DetalleDrawer
          servidor={config.servidor}
          token={sesion.token}
          detalle={detalle}
          rol={sesion.usuario.rol}
          alCerrar={() => {
            setDetalle(null);
            setRecarga((r) => r + 1);
          }}
          alActualizar={() => {
            setRecarga((r) => r + 1);
            void abrirDetalle(detalle.factura.uuid_cfdi);
          }}
        />
      )}
    </div>
  );
}
