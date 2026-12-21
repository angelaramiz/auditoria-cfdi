import { FormEvent, useEffect, useState } from "react";
import { pedir } from "./api";
import { mensajeDe } from "./comun";
import "./flujo.css";

type Entrega = {
  id: string;
  webhook_id: string;
  evento: string;
  recurso_id: string;
  estado: "pendiente" | "enviando" | "enviado" | "fallido" | "omitido";
  intentos: number;
  proximo_intento_en: string | null;
  ultimo_codigo_http: number | null;
  ultimo_error: string | null;
  creado_en: string | null;
  enviado_en: string | null;
  payload: Record<string, unknown> | null;
};

type Webhook = {
  id: string;
  url: string;
  descripcion: string;
  activo: boolean;
  eventos: string[];
  creado_en: string | null;
  actualizado_en: string | null;
  ultimo_envio_en: string | null;
  ultimo_codigo_http: number | null;
  ultimo_error: string | null;
  entregas: { pendientes: number; enviadas: number; fallidas: number };
};

type SecretoNuevo = { id: string; url: string; secreto: string; aviso: string };
type ModalEntregas = { webhook: Webhook; entregas: Entrega[]; cargando: boolean };

type Props = { servidor: string; token: string; rol: string; recarga: number };

function fechaHoraCorta(iso: string | null | undefined): string {
  if (!iso) return "—";
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return iso;
  return fecha.toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" });
}

function claseEntrega(estado: string): string {
  if (estado === "enviado") return "chip chip-ok";
  if (estado === "pendiente" || estado === "enviando") return "chip chip-warn";
  if (estado === "fallido") return "chip chip-bad";
  return "chip chip-muted";
}

function estadoLegible(estado: string): string {
  if (estado === "enviado") return "Enviado";
  if (estado === "enviando") return "Enviando";
  if (estado === "pendiente") return "Pendiente";
  if (estado === "fallido") return "Fallido";
  if (estado === "omitido") return "Omitido";
  return estado;
}

function etiquetaEvento(evento: string): string {
  if (evento === "factura.auditada") return "Factura auditada";
  if (evento === "factura.estatus_cambio") return "Cambio de estatus SAT";
  if (evento === "factura.conciliada") return "Factura conciliada";
  if (evento === "complemento_pago.registrado") return "Complemento de pago (REP)";
  return evento;
}

function datosFactura(entrega: Entrega): { uuid: string; detalle: string } {
  const payload = entrega.payload && typeof entrega.payload === "object" ? entrega.payload : null;
  const datos = payload && payload.datos && typeof payload.datos === "object" ? (payload.datos as Record<string, unknown>) : null;
  const anterior = datos && datos.estatus_anterior ? String(datos.estatus_anterior) : "";
  const nuevo = datos && datos.estatus_nuevo ? String(datos.estatus_nuevo) : "";
  let detalle = String((datos && datos.estado_auditoria) || "");
  if (nuevo) {
    detalle = `${anterior || "—"} → ${nuevo}`;
  } else if (entrega.evento === "factura.conciliada") {
    const movimiento = String((datos && datos.movimiento_id) || "");
    const importe = String((datos && datos.importe) || "");
    const moneda = String((datos && datos.moneda) || "");
    detalle = `${movimiento ? `Movimiento ${movimiento.slice(0, 8)}…` : "Movimiento"}${importe ? ` · ${importe} ${moneda}` : ""}`;
  } else if (entrega.evento === "complemento_pago.registrado") {
    const fecha = String((datos && datos.fecha_pago) || "");
    const monto = String((datos && datos.monto_total_pagos) || "");
    const moneda = String((datos && datos.moneda) || "");
    detalle = `Pago ${fecha || "sin fecha"}${monto ? ` · ${monto} ${moneda}` : ""}`;
  }
  return {
    uuid: String((datos && datos.uuid_cfdi) || (datos && datos.uuid_rep) || entrega.recurso_id || "—"),
    detalle,
  };
}

export default function WebhooksVista({ servidor, token, rol, recarga }: Props) {
  const puedeAdministrar = rol === "administrador" || rol === "fiscalista";
  const [webhooks, setWebhooks] = useState<Webhook[]>([]);
  const [cargado, setCargado] = useState(false);
  const [cargando, setCargando] = useState(false);
  const [ocupado, setOcupado] = useState("");
  const [mensaje, setMensaje] = useState<{ tipo: "ok" | "error"; texto: string } | null>(null);
  const [confirmarId, setConfirmarId] = useState("");
  const [secretoNuevo, setSecretoNuevo] = useState<SecretoNuevo | null>(null);
  const [modal, setModal] = useState(false);
  const [editando, setEditando] = useState<Webhook | null>(null);
  const [form, setForm] = useState({
    url: "",
    descripcion: "",
    activo: true,
    eventoAuditoria: true,
    eventoEstatus: true,
    eventoConciliacion: true,
    eventoRep: true,
  });
  const [guardando, setGuardando] = useState(false);
  const [errorForm, setErrorForm] = useState("");
  const [entregasModal, setEntregasModal] = useState<ModalEntregas | null>(null);

  function avisar(texto: string, tipo: "ok" | "error" = "ok") {
    setMensaje({ tipo, texto });
  }

  async function cargar() {
    setCargando(true);
    try {
      const datos = await pedir<{ webhooks: Webhook[] }>(servidor, token, "/api/v1/webhooks");
      setWebhooks(datos.webhooks || []);
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setCargado(true);
      setCargando(false);
    }
  }

  useEffect(() => {
    void cargar();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [servidor, token, recarga]);

  function abrirNuevo() {
    setEditando(null);
    setForm({
      url: "",
      descripcion: "",
      activo: true,
      eventoAuditoria: true,
      eventoEstatus: true,
      eventoConciliacion: true,
      eventoRep: true,
    });
    setErrorForm("");
    setModal(true);
  }

  function abrirEditar(webhook: Webhook) {
    const eventos = webhook.eventos || [];
    setEditando(webhook);
    setForm({
      url: webhook.url,
      descripcion: webhook.descripcion || "",
      activo: webhook.activo,
      eventoAuditoria: eventos.includes("factura.auditada"),
      eventoEstatus: eventos.includes("factura.estatus_cambio"),
      eventoConciliacion: eventos.includes("factura.conciliada"),
      eventoRep: eventos.includes("complemento_pago.registrado"),
    });
    setErrorForm("");
    setModal(true);
  }

  async function copiarSecreto() {
    if (!secretoNuevo) return;
    try {
      await navigator.clipboard.writeText(secretoNuevo.secreto);
      avisar("Secreto copiado al portapapeles.");
    } catch {
      avisar("No se pudo copiar automáticamente. Selecciona el secreto y cópialo a mano.", "error");
    }
  }

  async function guardar(evento: FormEvent) {
    evento.preventDefault();
    if (!puedeAdministrar) return;
    const url = form.url.trim();
    if (!/^https?:\/\//i.test(url)) {
      setErrorForm("La URL debe empezar con https:// (o http:// solo para un servidor local de pruebas).");
      return;
    }
    const eventos = [
      ...(form.eventoAuditoria ? ["factura.auditada"] : []),
      ...(form.eventoEstatus ? ["factura.estatus_cambio"] : []),
      ...(form.eventoConciliacion ? ["factura.conciliada"] : []),
      ...(form.eventoRep ? ["complemento_pago.registrado"] : []),
    ];
    if (eventos.length === 0) {
      setErrorForm("Selecciona al menos un evento para el webhook.");
      return;
    }
    setGuardando(true);
    setErrorForm("");
    try {
      if (editando) {
        const cuerpo: Record<string, unknown> = {
          descripcion: form.descripcion.trim(),
          activo: form.activo,
          eventos,
        };
        if (url !== editando.url) cuerpo.url = url;
        const r = await pedir<{ webhook: Webhook; secreto?: string; aviso?: string }>(
          servidor,
          token,
          `/api/v1/webhooks/${editando.id}`,
          { method: "PATCH", body: JSON.stringify(cuerpo) },
        );
        setModal(false);
        if (r.secreto) {
          setSecretoNuevo({
            id: r.webhook.id,
            url: r.webhook.url,
            secreto: r.secreto,
            aviso: r.aviso || "La URL cambió: se generó un secreto nuevo y las entregas pendientes se omitieron.",
          });
          avisar("Webhook actualizado. La URL cambió y se generó un secreto nuevo.");
        } else {
          avisar("Webhook actualizado.");
        }
      } else {
        const r = await pedir<{ webhook: Webhook; secreto: string; aviso?: string }>(servidor, token, "/api/v1/webhooks", {
          method: "POST",
          body: JSON.stringify({ url, descripcion: form.descripcion.trim(), eventos }),
        });
        setModal(false);
        setSecretoNuevo({
          id: r.webhook.id,
          url: r.webhook.url,
          secreto: r.secreto,
          aviso: r.aviso || "Cópialo ahora: no se vuelve a mostrar.",
        });
        avisar("Webhook guardado. Copia el secreto de firma: no se vuelve a mostrar.");
      }
      await cargar();
    } catch (e) {
      setErrorForm(mensajeDe(e));
    } finally {
      setGuardando(false);
    }
  }

  async function probar(webhook: Webhook) {
    if (!puedeAdministrar) return;
    setOcupado(`probar-${webhook.id}`);
    setConfirmarId("");
    try {
      const r = await pedir<{ ok: boolean; codigo_http: number | null; error: string | null }>(
        servidor,
        token,
        `/api/v1/webhooks/${webhook.id}/probar`,
        { method: "POST" },
      );
      if (r.ok) {
        avisar(`Prueba enviada a ${webhook.url}: el destino respondió HTTP ${r.codigo_http}.`);
      } else {
        avisar(`La prueba a ${webhook.url} falló: ${r.error || "sin respuesta del destino"}`, "error");
      }
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function alternarActivo(webhook: Webhook) {
    if (!puedeAdministrar) return;
    setOcupado(`estado-${webhook.id}`);
    setConfirmarId("");
    try {
      await pedir(servidor, token, `/api/v1/webhooks/${webhook.id}`, {
        method: "PATCH",
        body: JSON.stringify({ activo: !webhook.activo }),
      });
      avisar(webhook.activo ? `Webhook desactivado: ${webhook.url}` : `Webhook activado: ${webhook.url}`);
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function eliminar(webhook: Webhook) {
    if (!puedeAdministrar) return;
    setOcupado(`borrar-${webhook.id}`);
    try {
      await pedir(servidor, token, `/api/v1/webhooks/${webhook.id}`, { method: "DELETE" });
      setConfirmarId("");
      if (secretoNuevo && secretoNuevo.id === webhook.id) setSecretoNuevo(null);
      avisar(`Webhook eliminado: ${webhook.descripcion || webhook.url}`);
      await cargar();
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  async function abrirEntregas(webhook: Webhook) {
    if (!puedeAdministrar) return;
    setConfirmarId("");
    setEntregasModal({ webhook, entregas: [], cargando: true });
    try {
      const r = await pedir<{ entregas: Entrega[] }>(servidor, token, `/api/v1/webhooks/${webhook.id}/entregas?limite=50`);
      setEntregasModal({ webhook, entregas: r.entregas || [], cargando: false });
    } catch (e) {
      setEntregasModal(null);
      avisar(mensajeDe(e), "error");
    }
  }

  async function reintentar(entrega: Entrega) {
    if (!puedeAdministrar || !entregasModal) return;
    setOcupado(`reintentar-${entrega.id}`);
    try {
      await pedir(servidor, token, `/api/v1/webhooks/entregas/${entrega.id}/reintentar`, { method: "POST" });
      avisar("Entrega devuelta a la cola. El worker la enviará en los próximos segundos.");
      await cargar();
      const r = await pedir<{ entregas: Entrega[] }>(
        servidor,
        token,
        `/api/v1/webhooks/${entregasModal.webhook.id}/entregas?limite=50`,
      );
      setEntregasModal((actual) => (actual ? { ...actual, entregas: r.entregas || [], cargando: false } : actual));
    } catch (e) {
      avisar(mensajeDe(e), "error");
    } finally {
      setOcupado("");
    }
  }

  if (!cargado && cargando) {
    return (
      <section className="panel">
        <div className="vacio"><strong>Cargando webhooks de salida.</strong></div>
      </section>
    );
  }

  return (
    <>
      <section className="panel">
        <p className="nota sin-margen">
          Los <strong>webhooks de salida</strong> avisan a tu ERP con un <strong>POST HTTPS</strong> firmado. Eventos
          disponibles: <span className="mono">factura.auditada</span> (factura LISTA o con EXCEPCIONES, con UUID, emisor, total
          y hallazgos), <span className="mono">factura.estatus_cambio</span> (por ejemplo a <strong>cancelada</strong>),{" "}
          <span className="mono">factura.conciliada</span> (un movimiento bancario enlazado a la factura) y{" "}
          <span className="mono">complemento_pago.registrado</span> (entra un REP con sus documentos). Cada webhook elige a
          qué eventos suscribirse. La firma va en <span className="mono">X-Auditoria-Firma</span> (HMAC-SHA256 sobre{" "}
          <span className="mono">timestamp.cuerpo</span>); usa el secreto del webhook para verificarla.
        </p>
        <p className="nota">
          La URL debe ser pública y con <span className="mono">https://</span>; el servidor no sigue redirecciones. Los fallos
          transitorios se reintentan con espera creciente y los permanentes quedan como <strong>Fallido</strong> para que los
          revises aquí. El secreto se muestra una sola vez y se guarda cifrado.
        </p>
        {!puedeAdministrar && (
          <p className="nota">Tu rol es de solo lectura: solo administrador o fiscalista administran los webhooks.</p>
        )}
        {puedeAdministrar && (
          <div className="acciones-fila espacio-arriba">
            <button type="button" className="boton boton-primario" onClick={abrirNuevo} disabled={ocupado !== ""}>
              Nuevo webhook
            </button>
            <button type="button" className="boton boton-secundario" onClick={() => void cargar()} disabled={cargando || ocupado !== ""}>
              {cargando ? "Actualizando…" : "Actualizar estado"}
            </button>
          </div>
        )}
      </section>

      {mensaje && (
        <div className={mensaje.tipo === "error" ? "aviso aviso-error" : "aviso aviso-info"} role="status">
          {mensaje.texto}
        </div>
      )}

      {secretoNuevo && (
        <section className="panel webhook-secreto" role="status" aria-label="Secreto del webhook">
          <div className="webhook-secreto-cab">
            <div>
              <h3 className="subtitulo sin-margen">Secreto de firma de {secretoNuevo.url}</h3>
              <p className="nota sin-margen">{secretoNuevo.aviso || "Se muestra una sola vez; guárdalo en tu ERP para verificar las firmas."}</p>
            </div>
            <button type="button" className="boton boton-fantasma" onClick={() => setSecretoNuevo(null)}>
              Ya lo guardé
            </button>
          </div>
          <div className="webhook-secreto-fila">
            <code className="mono webhook-secreto-codigo">{secretoNuevo.secreto}</code>
            <button type="button" className="boton boton-secundario" onClick={() => void copiarSecreto()}>
              Copiar secreto
            </button>
          </div>
        </section>
      )}

      {webhooks.length === 0 ? (
        <section className="panel separado">
          <div className="vacio">
            <strong>Sin webhooks configurados.</strong>
            <span>Registra la URL de tu ERP para recibir un POST firmado por cada factura auditada.</span>
          </div>
        </section>
      ) : (
        webhooks.map((webhook) => {
          const probando = ocupado === `probar-${webhook.id}`;
          const cambiandoEstado = ocupado === `estado-${webhook.id}`;
          const borrando = ocupado === `borrar-${webhook.id}`;
          const confirmando = confirmarId === webhook.id;
          return (
            <section className="panel separado" key={webhook.id} aria-label={`Webhook ${webhook.descripcion || webhook.url}`}>
              <div className="correo-cab">
                <div>
                  <h3 className="subtitulo sin-margen">{webhook.descripcion || "Webhook sin descripción"}</h3>
                  <p className="nota sin-margen webhook-url"><span className="mono">{webhook.url}</span></p>
                </div>
                <span className={webhook.activo ? "chip chip-ok" : "chip chip-muted"}>
                  {webhook.activo ? "Activo" : "Inactivo"}
                </span>
              </div>
              <div className="correo-datos">
                <span>
                  <strong>Eventos:</strong> {(webhook.eventos && webhook.eventos.length > 0 ? webhook.eventos : ["factura.auditada"])
                    .map(etiquetaEvento)
                    .join(" · ")}
                </span>
                <span>
                  <strong>Último envío:</strong>{" "}
                  {webhook.ultimo_envio_en ? fechaHoraCorta(webhook.ultimo_envio_en) : "Todavía no se envía"}
                </span>
                {webhook.ultimo_codigo_http != null && (
                  <span><strong>Último código HTTP:</strong> {webhook.ultimo_codigo_http}</span>
                )}
                <span>
                  <strong>Entregas:</strong> {webhook.entregas.enviadas} enviadas · {webhook.entregas.pendientes} pendientes ·{" "}
                  {webhook.entregas.fallidas} fallidas
                </span>
              </div>
              {webhook.ultimo_error && (
                <div className="aviso aviso-error espacio-arriba">
                  <strong>Último error:</strong> {webhook.ultimo_error}
                </div>
              )}
              {puedeAdministrar && (
                <div className="acciones-fila espacio-arriba">
                  <button
                    type="button"
                    className="boton boton-secundario"
                    onClick={() => void probar(webhook)}
                    disabled={ocupado !== ""}
                    title="Enviar un webhook.prueba firmado a esta URL"
                  >
                    {probando ? "Probando…" : "Probar"}
                  </button>
                  <button
                    type="button"
                    className="boton boton-secundario"
                    onClick={() => void abrirEntregas(webhook)}
                    disabled={ocupado !== ""}
                  >
                    Ver entregas
                  </button>
                  <button
                    type="button"
                    className="boton boton-secundario"
                    onClick={() => abrirEditar(webhook)}
                    disabled={ocupado !== ""}
                  >
                    Editar
                  </button>
                  <button
                    type="button"
                    className="boton boton-fantasma"
                    onClick={() => void alternarActivo(webhook)}
                    disabled={ocupado !== ""}
                  >
                    {cambiandoEstado ? "Guardando…" : webhook.activo ? "Desactivar" : "Activar"}
                  </button>
                  {confirmando ? (
                    <>
                      <button
                        type="button"
                        className="boton boton-primario"
                        onClick={() => void eliminar(webhook)}
                        disabled={ocupado !== ""}
                      >
                        {borrando ? "Eliminando…" : "Confirmar eliminación"}
                      </button>
                      <button
                        type="button"
                        className="boton boton-fantasma"
                        onClick={() => setConfirmarId("")}
                        disabled={ocupado !== ""}
                      >
                        Cancelar
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="boton boton-fantasma"
                      onClick={() => setConfirmarId(webhook.id)}
                      disabled={ocupado !== ""}
                    >
                      Eliminar
                    </button>
                  )}
                </div>
              )}
            </section>
          );
        })
      )}

      {modal && (
        <div
          className="flujo-modal-fondo"
          role="dialog"
          aria-modal="true"
          aria-labelledby="webhook-form-titulo"
          onClick={() => {
            if (!guardando) setModal(false);
          }}
        >
          <div className="flujo-modal" onClick={(evento) => evento.stopPropagation()}>
            <div className="flujo-modal-cab">
              <div>
                <h2 id="webhook-form-titulo">{editando ? "Editar webhook" : "Nuevo webhook"}</h2>
                <p>URL del ERP que recibirá el aviso firmado cuando una factura quede auditada.</p>
              </div>
              <button
                type="button"
                className="flujo-modal-cerrar"
                onClick={() => setModal(false)}
                aria-label="Cerrar configuración del webhook"
                disabled={guardando}
              >
                ×
              </button>
            </div>
            <form className="flujo-correo-form" onSubmit={(evento) => void guardar(evento)}>
              <div className="flujo-form-grid">
                <label className="flujo-ancho">
                  URL del webhook
                  <input
                    value={form.url}
                    onChange={(evento) => setForm({ ...form, url: evento.target.value })}
                    placeholder="https://erp.tuempresa.mx/webhooks/auditoria"
                    maxLength={500}
                    spellCheck={false}
                    required
                    disabled={guardando}
                  />
                </label>
                <label className="flujo-ancho">
                  Descripción
                  <input
                    value={form.descripcion}
                    onChange={(evento) => setForm({ ...form, descripcion: evento.target.value })}
                    placeholder="Ej. ERP de contabilidad"
                    maxLength={120}
                    disabled={guardando}
                  />
                </label>
              </div>
              <div className="webhook-eventos">
                <span className="webhook-eventos-titulo">Eventos que envía</span>
                <label className="flujo-check">
                  <input
                    type="checkbox"
                    checked={form.eventoAuditoria}
                    onChange={(evento) => setForm({ ...form, eventoAuditoria: evento.target.checked })}
                    disabled={guardando}
                  />
                  Factura auditada (factura.auditada): al quedar lista o con excepciones
                </label>
                <label className="flujo-check">
                  <input
                    type="checkbox"
                    checked={form.eventoEstatus}
                    onChange={(evento) => setForm({ ...form, eventoEstatus: evento.target.checked })}
                    disabled={guardando}
                  />
                  Cambio de estatus en el SAT (factura.estatus_cambio): vigente, cancelada o no encontrada
                </label>
                <label className="flujo-check">
                  <input
                    type="checkbox"
                    checked={form.eventoConciliacion}
                    onChange={(evento) => setForm({ ...form, eventoConciliacion: evento.target.checked })}
                    disabled={guardando}
                  />
                  Factura conciliada (factura.conciliada): un movimiento bancario enlazado a la factura o a su REP
                </label>
                <label className="flujo-check">
                  <input
                    type="checkbox"
                    checked={form.eventoRep}
                    onChange={(evento) => setForm({ ...form, eventoRep: evento.target.checked })}
                    disabled={guardando}
                  />
                  Complemento de pago recibido (complemento_pago.registrado): entra un REP con sus documentos
                </label>
              </div>
              <label className="flujo-check">
                <input
                  type="checkbox"
                  checked={form.activo}
                  onChange={(evento) => setForm({ ...form, activo: evento.target.checked })}
                  disabled={guardando}
                />
                Activo: enviar los avisos de facturas auditadas
              </label>
              <p className="flujo-modal-nota">
                Solo se aceptan URLs <span className="mono">https://</span> públicas; el servidor no sigue redirecciones. Si cambias
                la URL se generará un secreto de firma nuevo (se muestra una sola vez) y las entregas pendientes se omitirán.
                {editando ? "" : " Al guardar se muestra el secreto para verificar la firma HMAC-SHA256 en tu ERP."}
              </p>
              {errorForm && (
                <div className="aviso aviso-error" role="alert">
                  {errorForm}
                </div>
              )}
              <div className="flujo-modal-acciones">
                <span className="flujo-modal-nota">Máximo 10 webhooks por empresa.</span>
                <div className="flujo-modal-derecha">
                  <button type="button" className="boton boton-secundario" onClick={() => setModal(false)} disabled={guardando}>
                    Cancelar
                  </button>
                  <button type="submit" className="boton boton-primario" disabled={guardando}>
                    {guardando ? "Guardando…" : editando ? "Guardar cambios" : "Guardar webhook"}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {entregasModal && (
        <div
          className="flujo-modal-fondo"
          role="dialog"
          aria-modal="true"
          aria-labelledby="webhook-entregas-titulo"
          onClick={() => setEntregasModal(null)}
        >
          <div className="flujo-modal" onClick={(evento) => evento.stopPropagation()}>
            <div className="flujo-modal-cab">
              <div>
                <h2 id="webhook-entregas-titulo">Entregas del webhook</h2>
                <p>{entregasModal.webhook.descripcion || entregasModal.webhook.url}</p>
              </div>
              <button
                type="button"
                className="flujo-modal-cerrar"
                onClick={() => setEntregasModal(null)}
                aria-label="Cerrar entregas del webhook"
              >
                ×
              </button>
            </div>
            {entregasModal.cargando ? (
              <p className="nota">Cargando entregas…</p>
            ) : entregasModal.entregas.length === 0 ? (
              <div className="vacio">
                <strong>Todavía no hay entregas.</strong>
                <span>Cuando una factura quede auditada verás aquí el envío, sus intentos y el código HTTP.</span>
              </div>
            ) : (
              <div className="tabla-envoltura">
                <table className="tabla tabla-compacta">
                  <thead>
                    <tr>
                      <th>Creada</th>
                      <th>Factura / evento</th>
                      <th>Estado</th>
                      <th>Intentos</th>
                      <th>HTTP</th>
                      <th>Error</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {entregasModal.entregas.map((entrega) => {
                      const { uuid, detalle } = datosFactura(entrega);
                      const reintentando = ocupado === `reintentar-${entrega.id}`;
                      return (
                        <tr key={entrega.id}>
                          <td>{fechaHoraCorta(entrega.creado_en)}</td>
                          <td>
                            <strong>{entrega.evento}</strong>
                            <div className="mono webhook-url">{uuid.length > 18 ? `${uuid.slice(0, 8)}…${uuid.slice(-4)}` : uuid}</div>
                            {detalle && <div className="nota sin-margen">{detalle}</div>}
                          </td>
                          <td><span className={claseEntrega(entrega.estado)}>{estadoLegible(entrega.estado)}</span></td>
                          <td>{entrega.intentos}</td>
                          <td>{entrega.ultimo_codigo_http != null ? entrega.ultimo_codigo_http : "—"}</td>
                          <td>{entrega.ultimo_error || "—"}</td>
                          <td className="der">
                            {(entrega.estado === "fallido" || entrega.estado === "omitido") && (
                              <button
                                type="button"
                                className="boton boton-secundario"
                                onClick={() => void reintentar(entrega)}
                                disabled={ocupado !== ""}
                              >
                                {reintentando ? "Reintentando…" : "Reintentar"}
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            <div className="flujo-modal-acciones">
              <span className="flujo-modal-nota">
                Si el webhook está activo, el worker envía las entregas pendientes en los próximos segundos.
              </span>
              <div className="flujo-modal-derecha">
                <button type="button" className="boton boton-secundario" onClick={() => setEntregasModal(null)}>
                  Cerrar
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
