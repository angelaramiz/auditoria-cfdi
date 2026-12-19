/* PWA de aprobaciones: passkeys (biometría), TOTP y aprobación de solicitudes. */
(() => {
  "use strict";

  const CLAVE_TOKEN = "aprobaciones_token";
  const estado = {
    token: localStorage.getItem(CLAVE_TOKEN) || "",
    yo: null,
    servicio: "",
    pendientes: { solicitudes_agente: [], autorizaciones: [] },
    passkeys: [],
    hoja: null,
    mfa: null,
    error: "",
    antesDeInstalar: null,
  };
  const app = document.getElementById("app");
  const toastEl = document.getElementById("toast");
  let toastTimer = null;

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtHora = (iso) => { try { return new Date(iso).toLocaleString("es-MX", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }); } catch (_) { return iso || ""; } };

  function toast(texto, tipo = "ok") {
    toastEl.textContent = texto;
    toastEl.className = "toast" + (tipo === "error" ? " error" : "");
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 4200);
  }
  function avisoHtml(tipo, texto) { return texto ? `<div class="aviso aviso-${tipo}">${esc(texto)}</div>` : ""; }

  function biometriaDisponible() {
    return !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.get && navigator.credentials.create);
  }

  async function api(ruta, opciones = {}) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    if (estado.token) headers.Authorization = "Bearer " + estado.token;
    const resp = await fetch(ruta, { ...opciones, headers });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      if (resp.status === 401 && !ruta.endsWith("/api/v1/sesiones")) {
        estado.token = ""; localStorage.removeItem(CLAVE_TOKEN); estado.yo = null;
        estado.error = "Tu sesión expiró. Vuelve a entrar.";
        render();
      }
      const d = datos && datos.detail;
      const msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg || JSON.stringify(x)).join("; ") : "Error " + resp.status;
      throw new Error(msg);
    }
    return datos;
  }

  // ------------------------------------------------------ WebAuthn helpers ---
  function b64urlABytes(texto) {
    const t = String(texto).replace(/-/g, "+").replace(/_/g, "/");
    const bin = atob(t + "=".repeat((4 - (t.length % 4)) % 4));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  }
  function bytesAB64url(bytes) {
    const arr = new Uint8Array(bytes);
    let bin = "";
    const paso = 0x8000;
    for (let i = 0; i < arr.length; i += paso) bin += String.fromCharCode.apply(null, arr.subarray(i, i + paso));
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  async function registrarPasskey(nombre) {
    if (!biometriaDisponible()) throw new Error("Este navegador o contexto no permite passkeys (se necesita HTTPS o localhost).");
    const inicio = await api("/api/v1/yo/passkeys/registro", { method: "POST" });
    const pk = inicio.publicKey;
    const opciones = {
      ...pk,
      challenge: b64urlABytes(pk.challenge),
      user: { ...pk.user, id: b64urlABytes(pk.user.id) },
      excludeCredentials: (pk.excludeCredentials || []).map((c) => ({ ...c, id: b64urlABytes(c.id) })),
    };
    const cred = await navigator.credentials.create({ publicKey: opciones });
    if (!cred) throw new Error("No se creó la passkey.");
    const cuerpo = {
      nombre: nombre || "Este dispositivo",
      credential: {
        id: cred.id,
        rawId: bytesAB64url(cred.rawId),
        type: cred.type,
        response: {
          clientDataJSON: bytesAB64url(cred.response.clientDataJSON),
          attestationObject: bytesAB64url(cred.response.attestationObject),
        },
      },
    };
    await api("/api/v1/yo/passkeys/registro/confirmar", { method: "POST", body: JSON.stringify(cuerpo) });
  }

  async function firmarPasskey(publicKey) {
    if (!biometriaDisponible()) throw new Error("Este navegador no permite passkeys.");
    const opciones = {
      ...publicKey,
      challenge: b64urlABytes(publicKey.challenge),
      allowCredentials: (publicKey.allowCredentials || []).map((c) => ({ ...c, id: b64urlABytes(c.id) })),
    };
    const cred = await navigator.credentials.get({ publicKey: opciones });
    if (!cred) throw new Error("No se firmó con la passkey.");
    return {
      id: cred.id,
      rawId: bytesAB64url(cred.rawId),
      type: cred.type,
      response: {
        clientDataJSON: bytesAB64url(cred.response.clientDataJSON),
        authenticatorData: bytesAB64url(cred.response.authenticatorData),
        signature: bytesAB64url(cred.response.signature),
        userHandle: cred.response.userHandle ? bytesAB64url(cred.response.userHandle) : null,
      },
    };
  }

  // ------------------------------------------------------------- vistas -----
  function vistaLogin() {
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-logo"><img src="icon-192.png" alt=""></div>
          <h1>Aprobaciones</h1>
          <p class="bajada">Llave de acceso para autorizar operaciones sensibles${estado.servicio ? ` · <span class="servicio">${esc(estado.servicio)}</span>` : ""}.</p>
          <div id="login-error">${avisoHtml("error", estado.error)}</div>
          <form id="form-login" novalidate>
            <label class="campo"><span>RFC de la empresa</span>
              <input name="empresa" maxlength="13" autocapitalize="characters" autocomplete="organization" placeholder="AAA010101AA1" required>
            </label>
            <label class="campo"><span>Correo</span>
              <input name="email" type="email" autocomplete="username" placeholder="ana@empresa.mx" required>
            </label>
            <label class="campo"><span>Contraseña</span>
              <input name="password" type="password" autocomplete="current-password" placeholder="Tu contraseña" required>
            </label>
            <button class="boton boton-primario boton-ancho" type="submit">Entrar</button>
          </form>
          <p class="pie-login">Entra con un usuario <strong>administrador</strong> de la empresa. La cuenta la crea Soporte técnico; aquí puedes activar tu MFA y registrar la biometría de este dispositivo.</p>
        </div>
      </div>`;
  }

  function tarjetaAgente(s) {
    const motivo = s.datos && s.datos.motivo ? s.datos.motivo : "";
    return `
      <article class="solicitud">
        <div class="solicitud-top">
          <span class="insignia agente">Agente · ${esc(s.agente.nombre)}</span>
          <span class="insignia">Vence ${esc(fmtHora(s.expira_en))}</span>
        </div>
        <h3 class="solicitud-titulo">${esc(s.descripcion || s.accion)}</h3>
        <div class="solicitud-datos">
          <div>Acción: <strong>${esc(s.accion)}</strong></div>
          <div>Recurso: <code>${esc(s.recurso)}</code></div>
          ${motivo ? `<div>Motivo: <strong>${esc(motivo)}</strong></div>` : ""}
          <div>Solicitud: <code>${esc(s.id)}</code></div>
        </div>
        <div class="solicitud-acciones">
          <button type="button" class="boton boton-primario" data-accion="abrir-aprobacion" data-tipo="agente" data-id="${esc(s.id)}">Aprobar</button>
          <button type="button" class="boton boton-peligro" data-accion="rechazar" data-tipo="agente" data-id="${esc(s.id)}" data-titulo="${esc(s.descripcion || s.accion)}">Rechazar</button>
        </div>
      </article>`;
  }

  function tarjetaAutorizacion(a) {
    return `
      <article class="solicitud">
        <div class="solicitud-top">
          <span class="insignia">Usuario · ${esc(a.solicitante.nombre || a.solicitante.email)}</span>
          <span class="insignia">Vence ${esc(fmtHora(a.expira_en))}</span>
        </div>
        <h3 class="solicitud-titulo">${esc(a.descripcion || a.accion)}</h3>
        <div class="solicitud-datos">
          <div>Acción: <strong>${esc(a.accion)}</strong></div>
          ${a.recurso ? `<div>Recurso: <code>${esc(a.recurso)}</code></div>` : ""}
          ${a.proposito ? `<div>Propósito: <strong>${esc(a.proposito)}</strong></div>` : ""}
          <div>Solicitante: ${esc(a.solicitante.email)}</div>
        </div>
        <div class="solicitud-acciones">
          <button type="button" class="boton boton-primario" data-accion="abrir-aprobacion" data-tipo="usuario" data-id="${esc(a.id)}">Aprobar</button>
          <button type="button" class="boton boton-peligro" data-accion="rechazar" data-tipo="usuario" data-id="${esc(a.id)}" data-titulo="${esc(a.descripcion || a.accion)}">Rechazar</button>
        </div>
      </article>`;
  }

  function vistaSeguridad() {
    const usuario = estado.yo.usuario;
    const mfa = usuario.mfa_activo;
    const passkeys = estado.passkeys;
    return `
      <section class="tarjeta">
        <h2>Seguridad de tu cuenta</h2>
        <p class="subtitulo">Tu sesión pide contraseña; para aprobar, este dispositivo pide además tu biometría o un código temporal.</p>
        <div class="seguridad-fila">
          <div><strong>MFA con app autenticadora</strong><small>${mfa ? "Activo: se pide un código TOTP al aprobar." : "Sin activar: actívalo para aprobar con código de 6 dígitos."}</small></div>
          ${mfa ? '<span class="etiqueta-ok">Activo</span>' : `<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="mfa-iniciar">Activar MFA</button>`}
        </div>
        ${estado.mfa ? `
          <div class="mfa-caja">
            <strong>1. Agrega esta cuenta a tu app de códigos</strong>
            <span class="secreto">${esc(estado.mfa.secreto)}</span>
            <a href="${esc(estado.mfa.otpauth)}">Abrir en la app autenticadora</a>
            <form id="form-mfa" class="form-linea" novalidate>
              <input name="codigo" inputmode="numeric" maxlength="6" placeholder="Código de 6 dígitos" autocomplete="one-time-code" required>
              <button class="boton boton-primario" type="submit">Activar</button>
            </form>
          </div>` : ""}
        <div class="seguridad-fila">
          <div><strong>Passkeys (biometría o PIN del dispositivo)</strong><small>${passkeys.length ? passkeys.map((p) => esc(p.nombre)).join(", ") : "Aún no hay passkeys registradas."}</small></div>
          ${biometriaDisponible() ? "" : '<span class="etiqueta-espera">Requiere HTTPS</span>'}
        </div>
        ${passkeys.length ? passkeys.map((p) => `
          <div class="seguridad-fila">
            <div><strong>${esc(p.nombre)}</strong><small>Registrada ${esc(fmtHora(p.creado_en))}${p.ultimo_uso_en ? ` · último uso ${esc(fmtHora(p.ultimo_uso_en))}` : ""}</small></div>
            <button type="button" class="boton boton-peligro boton-pequeno" data-accion="passkey-borrar" data-id="${esc(p.id)}" data-nombre="${esc(p.nombre)}">Borrar</button>
          </div>`).join("") : ""}
        ${biometriaDisponible() ? `
          <form id="form-passkey" class="form-linea" novalidate>
            <input name="nombre" maxlength="80" placeholder="Nombre del dispositivo (ej. Mi teléfono)" required>
            <button class="boton boton-petroleo" type="submit">Registrar</button>
          </form>` : `<p class="biometria-nota">Las passkeys necesitan HTTPS (o localhost). En la dirección en línea funciona; en una IP local por HTTP usa TOTP.</p>`}
      </section>`;
  }

  function vistaHoja() {
    const h = estado.hoja;
    if (!h) return "";
    let item = null;
    if (h.tipo === "agente") item = estado.pendientes.solicitudes_agente.find((s) => s.id === h.id);
    else item = estado.pendientes.autorizaciones.find((a) => a.id === h.id);
    if (!item) return "";
    const titulo = item.descripcion || item.accion;
    const quien = h.tipo === "agente" ? `Agente ${item.agente.nombre}` : `${item.solicitante.nombre || item.solicitante.email}`;
    const usaPasskey = estado.passkeys.length > 0 && biometriaDisponible();
    return `
      <div class="hoja-fondo" data-accion="fondo-hoja">
        <div class="hoja" role="dialog" aria-modal="true" aria-label="Aprobar solicitud">
          <div class="hoja-cabecera">
            <h2>Aprobar solicitud</h2>
            <button type="button" class="boton boton-borde boton-pequeno" data-accion="cerrar-hoja">Cerrar</button>
          </div>
          <p class="resumen"><strong>${esc(titulo)}</strong><br>${esc(quien)} · Acción <code>${esc(item.accion)}</code>${item.recurso ? `<br>Recurso <code>${esc(item.recurso)}</code>` : ""}</p>
          ${avisoHtml("error", h.error || "")}
          ${usaPasskey ? `
            <button type="button" class="boton boton-primario boton-ancho" data-accion="aprobar-passkey">Aprobar con biometría o passkey</button>
            <div class="hoja-separador">o con código de tu app autenticadora</div>` : ""}
          <form id="form-aprobar" novalidate>
            <label class="campo"><span>Código TOTP de 6 dígitos</span>
              <input name="codigo" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="123456" required>
            </label>
            <button class="boton ${usaPasskey ? "boton-petroleo" : "boton-primario"} boton-ancho" type="submit">Aprobar con código</button>
          </form>
          ${!usaPasskey ? `<p class="biometria-nota">${estado.passkeys.length ? "Registra una passkey en este dispositivo para aprobar con biometría." : "Puedes registrar tu biometría en la sección Seguridad para no escribir códigos."}</p>` : ""}
        </div>
      </div>`;
  }

  function vistaApp() {
    const usuario = estado.yo.usuario;
    const empresa = estado.yo.empresa;
    const esAdmin = usuario.rol === "administrador";
    const pendientes = estado.pendientes;
    const total = pendientes.solicitudes_agente.length + pendientes.autorizaciones.length;
    return `
      <header class="cabecera">
        <div class="cabecera-fila">
          <div class="cabecera-marca">
            <img src="icon-192.png" alt="">
            <div><strong>Aprobaciones</strong><small>${esc(estado.servicio || "CFDI")}</small></div>
          </div>
          <button type="button" class="boton boton-borde" data-accion="cerrar-sesion">Salir</button>
        </div>
        <div class="cabecera-saludo">
          <h1>Hola, ${esc(usuario.nombre)}</h1>
          <p>${esc(empresa.nombre)} · RFC ${esc(empresa.rfc)}</p>
          <span class="rol">${esc(usuario.rol)}</span>
        </div>
      </header>
      <main class="contenido">
        ${avisoHtml("error", estado.error)}
        ${esAdmin ? `
          <section class="tarjeta">
            <h2>Por aprobar${total ? ` (${total})` : ""}</h2>
            <p class="subtitulo">Nada se ejecuta hasta que tú lo apruebas aquí. Al aprobar con biometría o código, la solicitud queda lista para que el agente la ejecute una sola vez.</p>
            <h3>Solicitudes de agentes</h3>
            ${pendientes.solicitudes_agente.length ? pendientes.solicitudes_agente.map(tarjetaAgente).join("") : '<p class="vacio">No hay solicitudes de agentes esperando.</p>'}
            <h3>Autorizaciones de usuarios (segundo aprobador)</h3>
            ${pendientes.autorizaciones.length ? pendientes.autorizaciones.map(tarjetaAutorizacion).join("") : '<p class="vacio">No hay autorizaciones de usuarios esperando tu visto bueno.</p>'}
            <p style="margin:14px 0 0"><button type="button" class="boton boton-borde boton-pequeno" data-accion="recargar">Actualizar</button></p>
          </section>` : `
          <section class="tarjeta">
            <h2>Solo lectura para tu rol</h2>
            <p class="subtitulo">Tu rol (${esc(usuario.rol)}) no puede aprobar solicitudes. Aquí puedes activar tu MFA y registrar la biometría de este dispositivo.</p>
          </section>`}
        ${vistaSeguridad()}
        <div class="instalar">
          <div>Instala esta app en tu pantalla de inicio para abrirla como llave de acceso.</div>
          ${estado.antesDeInstalar ? '<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="instalar">Instalar app</button>' : ""}
        </div>
      </main>
      ${vistaHoja()}`;
  }

  function render() {
    if (!estado.yo) { app.innerHTML = vistaLogin(); return; }
    app.innerHTML = vistaApp();
  }

  // ---------------------------------------------------------------- datos ----
  async function cargarDatos() {
    estado.yo = await api("/api/v1/yo");
    estado.passkeys = (await api("/api/v1/yo/passkeys")).passkeys || [];
    if (estado.yo.usuario.rol === "administrador") {
      estado.pendientes = await api("/api/v1/aprobaciones/pendientes");
    } else {
      estado.pendientes = { solicitudes_agente: [], autorizaciones: [] };
    }
  }
  async function recargarPendientes() {
    if (estado.yo && estado.yo.usuario.rol === "administrador") {
      estado.pendientes = await api("/api/v1/aprobaciones/pendientes");
    }
  }
  async function recargarPasskeys() {
    estado.passkeys = (await api("/api/v1/yo/passkeys")).passkeys || [];
  }

  // --------------------------------------------------------------- eventos ---
  app.addEventListener("submit", async (evento) => {
    const form = evento.target.closest("form");
    if (!form) return;
    evento.preventDefault();
    const boton = form.querySelector('button[type="submit"]');
    if (boton) boton.disabled = true;
    try {
      await manejarFormulario(form);
    } catch (e) {
      await manejarError(e, form);
    } finally {
      if (boton) boton.disabled = false;
    }
  });

  async function manejarError(e, form) {
    const texto = e && e.message ? e.message : String(e);
    if (form && form.id === "form-login") {
      estado.error = texto;
      const el = document.getElementById("login-error");
      if (el) el.innerHTML = avisoHtml("error", texto);
      return;
    }
    if (estado.hoja) estado.hoja.error = texto;
    estado.error = texto;
    toast(texto, "error");
    render();
  }

  async function manejarFormulario(form) {
    const datos = new FormData(form);
    if (form.id === "form-login") {
      const cuerpo = {
        empresa: String(datos.get("empresa") || "").trim().toUpperCase(),
        email: String(datos.get("email") || "").trim(),
        password: String(datos.get("password") || ""),
      };
      const r = await api("/api/v1/sesiones", { method: "POST", body: JSON.stringify(cuerpo) });
      estado.token = r.token;
      localStorage.setItem(CLAVE_TOKEN, r.token);
      estado.error = "";
      await cargarDatos();
      render();
      return;
    }
    if (form.id === "form-aprobar") {
      const h = estado.hoja;
      if (!h) return;
      const codigo = String(datos.get("codigo") || "").trim();
      if (form.id === "form-aprobar") {
        if (!codigo) throw new Error("Escribe el código de 6 dígitos.");
        h.error = "";
        if (h.tipo === "agente") {
          await api(`/api/v1/aprobaciones/solicitudes/${encodeURIComponent(h.id)}/aprobar`, { method: "POST", body: JSON.stringify({ codigo }) });
        } else {
          await api(`/api/v1/autorizaciones/${encodeURIComponent(h.id)}/aprobar`, { method: "POST", body: JSON.stringify({ codigo }) });
        }
        estado.hoja = null;
        await recargarPendientes();
        toast("Aprobado. La acción quedó autorizada.");
        render();
      }
      return;
    }
    if (form.id === "form-mfa") {
      const codigo = String(datos.get("codigo") || "").trim();
      await api("/api/v1/yo/mfa/activar", { method: "POST", body: JSON.stringify({ codigo }) });
      estado.mfa = null;
      estado.yo.usuario.mfa_activo = true;
      toast("MFA activado. Ya puedes aprobar con códigos de tu app autenticadora.");
      render();
      return;
    }
    if (form.id === "form-passkey") {
      const nombre = String(datos.get("nombre") || "").trim() || "Este dispositivo";
      await registrarPasskey(nombre);
      await recargarPasskeys();
      toast("Passkey registrada en este dispositivo.");
      render();
      return;
    }
  }

  app.addEventListener("click", async (evento) => {
    if (evento.target.classList && evento.target.classList.contains("hoja-fondo")) {
      estado.hoja = null; render(); return;
    }
    const boton = evento.target.closest("[data-accion]");
    if (!boton) return;
    const accion = boton.dataset.accion;
    try {
      if (accion === "cerrar-sesion") {
        try { await api("/api/v1/sesiones/actual", { method: "DELETE" }); } catch (_) { /* sesión vencida */ }
        estado.token = ""; localStorage.removeItem(CLAVE_TOKEN); estado.yo = null; estado.hoja = null; estado.mfa = null; estado.error = "";
        render(); return;
      }
      if (accion === "abrir-aprobacion") {
        estado.hoja = { tipo: boton.dataset.tipo, id: boton.dataset.id, error: "" };
        render(); return;
      }
      if (accion === "cerrar-hoja") { estado.hoja = null; render(); return; }
      if (accion === "recargar") {
        boton.disabled = true; estado.error = "";
        await recargarPendientes(); await recargarPasskeys();
        toast("Lista actualizada."); render(); return;
      }
      if (accion === "instalar" && estado.antesDeInstalar) {
        estado.antesDeInstalar.prompt(); estado.antesDeInstalar = null; return;
      }
      if (accion === "mfa-iniciar") {
        boton.disabled = true;
        estado.mfa = await api("/api/v1/yo/mfa/iniciar", { method: "POST" });
        toast("Agrega la cuenta a tu app autenticadora y escribe el código.");
        render(); return;
      }
      if (accion === "passkey-borrar") {
        if (!window.confirm("¿Borrar la passkey «" + boton.dataset.nombre + "»?")) return;
        await api("/api/v1/yo/passkeys/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        await recargarPasskeys();
        toast("Passkey borrada.");
        render(); return;
      }
      if (accion === "aprobar-passkey") {
        const h = estado.hoja; if (!h) return;
        boton.disabled = true; h.error = "";
        let ruta;
        if (h.tipo === "agente") ruta = `/api/v1/aprobaciones/solicitudes/${encodeURIComponent(h.id)}`;
        else ruta = `/api/v1/autorizaciones/${encodeURIComponent(h.id)}`;
        const desafio = await api(ruta + "/passkey/desafio", { method: "POST" });
        const passkey = await firmarPasskey(desafio.publicKey);
        await api(ruta + "/aprobar", { method: "POST", body: JSON.stringify({ passkey }) });
        estado.hoja = null;
        await recargarPendientes();
        toast("Aprobado con tu biometría o passkey.");
        render(); return;
      }
      if (accion === "rechazar") {
        const tipo = boton.dataset.tipo; const id = boton.dataset.id;
        const motivo = window.prompt("¿Rechazar «" + (boton.dataset.titulo || "esta solicitud") + "»?\nMotivo del rechazo (opcional, quedará en la bitácora):", "");
        if (motivo === null) return;
        boton.disabled = true;
        const ruta = tipo === "agente"
          ? `/api/v1/aprobaciones/solicitudes/${encodeURIComponent(id)}/rechazar`
          : `/api/v1/aprobaciones/autorizaciones/${encodeURIComponent(id)}/rechazar`;
        await api(ruta, { method: "POST", body: JSON.stringify({ motivo }) });
        if (estado.hoja) estado.hoja = null;
        await recargarPendientes();
        toast("Solicitud rechazada.");
        render(); return;
      }
    } catch (e) {
      await manejarError(e, null);
    }
  });

  // ------------------------------------------------------------- arranque ----
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => { /* sin SW: la app sigue funcionando */ });
  }
  window.addEventListener("beforeinstallprompt", (evento) => {
    evento.preventDefault();
    estado.antesDeInstalar = evento;
    if (estado.yo) render();
  });

  (async function iniciar() {
    fetch("/salud").then((r) => r.json()).then((d) => { estado.servicio = d.nombre || ""; if (!estado.yo) render(); }).catch(() => {});
    if (!estado.token) { render(); return; }
    try {
      await cargarDatos();
    } catch (e) {
      if (!estado.token) { /* api() ya cerró sesión y renderizó */ return; }
      estado.error = e && e.message ? e.message : "No se pudo cargar la información.";
    }
    render();
  })();
})();
