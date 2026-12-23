/* PWA de aprobaciones: cuenta base (correo, MFA o biometría), vinculación del
   teléfono como dispositivo de confianza y aprobación con TOTP o passkey. */
(() => {
  "use strict";

  const CLAVE_TOKEN = "aprobaciones_token";           // sesión de empresa (tenant)
  const CLAVE_CUENTA = "aprobaciones_cuenta_token";   // sesión de la cuenta base
  const CLAVE_EMPRESA = "aprobaciones_empresa";       // última empresa elegida
  const estado = {
    token: localStorage.getItem(CLAVE_TOKEN) || "",
    cuentaToken: localStorage.getItem(CLAVE_CUENTA) || "",
    cuenta: null,
    acceso: null,
    accesos: [],
    yo: null,
    servicio: "",
    pendientes: { solicitudes_agente: [], autorizaciones: [] },
    passkeys: [],
    hoja: null,
    mfa: null,
    vinculo: null,
    vinculoCuenta: null,
    accesoSolicitud: null,
    solicitudesMoviles: [],
    ignoradas: {},
    aprobandoMovil: "",
    errorMovil: null,
    pantalla: "cargando",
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

  const estadoTiempoReal = { fuente: null, temporizador: null, sondeo: null, activo: false, reintentos: 0 };
  let generacionTiempoReal = 0;

  function biometriaDisponible() {
    return !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.get && navigator.credentials.create);
  }

  // ------------------------------------------- avisos en tiempo real (SSE) --
  function nombreServicioPwa(servicio) {
    if (servicio === "auditoria") return "Auditoría CFDI";
    if (servicio === "contabilidad") return "Contabilidad CFDI";
    return servicio || estado.servicio || "CFDI";
  }

  function permisoNotificaciones() {
    if (!("Notification" in window)) return "no-soportado";
    return Notification.permission || "default";
  }

  function detenerTiempoReal() {
    generacionTiempoReal += 1;
    estadoTiempoReal.activo = false;
    if (estadoTiempoReal.fuente) { try { estadoTiempoReal.fuente.close(); } catch (_) { /* ya cerrada */ } estadoTiempoReal.fuente = null; }
    if (estadoTiempoReal.temporizador) { clearTimeout(estadoTiempoReal.temporizador); estadoTiempoReal.temporizador = null; }
    if (estadoTiempoReal.sondeo) { clearInterval(estadoTiempoReal.sondeo); estadoTiempoReal.sondeo = null; }
  }

  function aplicarPendientes(lista) {
    const ahora = Date.now();
    const vigentes = [];
    const nuevas = [];
    for (const s of lista || []) {
      if (!s || !s.codigo || estado.ignoradas[s.codigo]) continue;
      if (s.expira_en && new Date(s.expira_en).getTime() <= ahora) continue;
      vigentes.push(s);
      if (!estado.solicitudesMoviles.some((x) => x.codigo === s.codigo)) nuevas.push(s);
    }
    estado.solicitudesMoviles = vigentes;
    for (const s of nuevas) notificarSolicitudMovil(s);
    if (nuevas.length) render();
  }

  async function refrescarPendientesMovil() {
    if (!estado.cuentaToken) return;
    try {
      const datos = await api("/api/v1/cuenta/eventos/pendientes");
      aplicarPendientes(datos.solicitudes || []);
    } catch (_) { /* sesión de alta o sin red: el canal SSE o el siguiente sondeo lo reintenta */ }
  }

  function agregarSolicitudMovil(s) {
    if (!s || !s.codigo || estado.ignoradas[s.codigo]) return;
    if (s.expira_en && new Date(s.expira_en).getTime() <= Date.now()) return;
    if (!estado.solicitudesMoviles.some((x) => x.codigo === s.codigo)) {
      estado.solicitudesMoviles.push(s);
      notificarSolicitudMovil(s);
      render();
    }
  }

  function quitarSolicitudMovil(codigo) {
    const antes = estado.solicitudesMoviles.length;
    estado.solicitudesMoviles = estado.solicitudesMoviles.filter((s) => s.codigo !== codigo);
    if (estado.solicitudesMoviles.length !== antes) render();
  }

  function notificarSolicitudMovil(s) {
    if (permisoNotificaciones() !== "granted") return;
    const titulo = "Solicitud de acceso al escritorio";
    const opciones = {
      body: `${s.nombre_equipo || "Un equipo"} quiere entrar a ${nombreServicioPwa(s.servicio)}. Confirma con tu passkey.`,
      icon: "icon-192.png",
      badge: "icon-192.png",
      tag: "acceso-" + s.codigo,
      data: { url: "./", codigo: s.codigo },
    };
    const porPagina = () => {
      try {
        const n = new Notification(titulo, opciones);
        n.onclick = () => { try { window.focus(); } catch (_) { /* sin foco */ } n.close(); };
      } catch (_) { /* el navegador no permite notificaciones desde la página */ }
    };
    if (navigator.serviceWorker && navigator.serviceWorker.ready) {
      navigator.serviceWorker.ready
        .then((reg) => (reg && reg.showNotification ? reg.showNotification(titulo, opciones) : Promise.reject(new Error("sin sw"))))
        .catch(porPagina);
      return;
    }
    porPagina();
  }

  async function pedirNotificaciones() {
    if (!("Notification" in window)) { toast("Este navegador no permite notificaciones.", "error"); return; }
    try {
      const r = await Notification.requestPermission();
      toast(r === "granted" ? "Avisos activados en este teléfono." : r === "denied" ? "El navegador bloqueó los avisos; actívalos en los ajustes del sitio." : "No se activaron los avisos.", r === "granted" ? "ok" : "error");
    } catch (_) {
      toast("No se pudieron activar los avisos en este navegador.", "error");
    }
    render();
  }

  function programarReconexion(gen) {
    if (gen !== generacionTiempoReal || !estadoTiempoReal.activo) return;
    if (estadoTiempoReal.temporizador) clearTimeout(estadoTiempoReal.temporizador);
    estadoTiempoReal.reintentos = Math.min(estadoTiempoReal.reintentos + 1, 6);
    const espera = Math.min(30000, 1000 * 2 ** (estadoTiempoReal.reintentos - 1));
    estadoTiempoReal.temporizador = setTimeout(() => {
      estadoTiempoReal.temporizador = null;
      void conectarEventos(gen);
    }, espera);
  }

  async function conectarEventos(gen) {
    if (gen !== generacionTiempoReal || !estadoTiempoReal.activo || !estado.cuentaToken) return;
    if (estadoTiempoReal.fuente) { try { estadoTiempoReal.fuente.close(); } catch (_) { /* ya cerrada */ } estadoTiempoReal.fuente = null; }
    if (typeof EventSource === "undefined") return; // queda el sondeo periódico
    let pase = "";
    try {
      const r = await api("/api/v1/cuenta/eventos/pase", { method: "POST" });
      pase = (r && r.pase) || "";
    } catch (_) {
      programarReconexion(gen);
      return;
    }
    if (gen !== generacionTiempoReal || !estadoTiempoReal.activo) return;
    if (!pase) { programarReconexion(gen); return; }
    const fuente = new EventSource("/api/v1/cuenta/eventos?pase=" + encodeURIComponent(pase));
    estadoTiempoReal.fuente = fuente;
    fuente.onopen = () => { if (gen === generacionTiempoReal) estadoTiempoReal.reintentos = 0; };
    fuente.addEventListener("pendientes", (ev) => {
      if (gen !== generacionTiempoReal) return;
      try { aplicarPendientes((JSON.parse(ev.data) || {}).solicitudes || []); } catch (_) { /* mensaje inválido */ }
    });
    fuente.addEventListener("solicitud", (ev) => {
      if (gen !== generacionTiempoReal) return;
      try { agregarSolicitudMovil(JSON.parse(ev.data)); } catch (_) { /* mensaje inválido */ }
    });
    fuente.addEventListener("resuelta", (ev) => {
      if (gen !== generacionTiempoReal) return;
      try { quitarSolicitudMovil((JSON.parse(ev.data) || {}).codigo); } catch (_) { /* mensaje inválido */ }
    });
    fuente.onerror = () => {
      try { fuente.close(); } catch (_) { /* ya cerrada */ }
      if (estadoTiempoReal.fuente === fuente) estadoTiempoReal.fuente = null;
      if (gen === generacionTiempoReal && estadoTiempoReal.activo) programarReconexion(gen);
    };
  }

  async function iniciarTiempoReal() {
    detenerTiempoReal();
    if (!estado.cuentaToken) return;
    const gen = generacionTiempoReal;
    estadoTiempoReal.activo = true;
    estadoTiempoReal.reintentos = 0;
    await refrescarPendientesMovil();
    if (gen !== generacionTiempoReal || !estadoTiempoReal.activo) return;
    estadoTiempoReal.sondeo = setInterval(() => {
      if (document.visibilityState === "visible") void refrescarPendientesMovil();
    }, 20000);
    await conectarEventos(gen);
  }

  let renovandoEmpresa = false;

  function textoErrorPasskey(error) {
    const nombre = error && error.name ? error.name : "";
    if (nombre === "NotAllowedError" || nombre === "AbortError") return "No se confirmó la passkey en este dispositivo. Intenta de nuevo o entra con correo y contraseña.";
    if (nombre === "InvalidStateError") return "Esta passkey ya está registrada en este dispositivo.";
    if (nombre === "SecurityError") return "Este dominio no permite passkeys. Abre la PWA por HTTPS o localhost.";
    return error && error.message ? error.message : String(error);
  }

  async function api(ruta, opciones = {}, reintento = true) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    const publica = ruta.startsWith("/api/v1/cuenta/sesiones") || ruta.startsWith("/api/v1/cuenta/vinculaciones") || ruta.startsWith("/api/v1/cuenta/escritorio/solicitudes/");
    const usaCuenta = ruta.startsWith("/api/v1/cuenta/") && !ruta.startsWith("/api/v1/cuenta/vinculaciones") && !ruta.startsWith("/api/v1/cuenta/escritorio/solicitudes/");
    const token = usaCuenta ? estado.cuentaToken : estado.token;
    if (token && !publica) headers.Authorization = "Bearer " + token;
    const resp = await fetch(ruta, { ...opciones, headers });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      if (resp.status === 401 && !publica) {
        if (usaCuenta) {
          estado.cuentaToken = ""; localStorage.removeItem(CLAVE_CUENTA);
          estado.cuenta = null; estado.yo = null; estado.acceso = null; estado.accesos = [];
          estado.solicitudesMoviles = []; estado.ignoradas = {}; estado.aprobandoMovil = ""; estado.errorMovil = null;
          if (typeof detenerTiempoReal === "function") detenerTiempoReal();
          estado.pantalla = "login"; estado.error = "Tu sesión expiró. Vuelve a entrar con tu passkey o contraseña.";
          render();
        } else if (estado.cuentaToken) {
          // La sesión de empresa vence antes que la de la cuenta: se canjea otra
          // con la sesión persistente y se repite la llamada una sola vez.
          const rfc = (estado.acceso && estado.acceso.empresa && estado.acceso.empresa.rfc) || localStorage.getItem(CLAVE_EMPRESA) || "";
          if (reintento && rfc && !renovandoEmpresa) {
            renovandoEmpresa = true;
            try {
              await canjearEmpresa(rfc, false);
              return await api(ruta, opciones, false);
            } catch (e) {
              if (!estado.cuentaToken) throw e;
            } finally {
              renovandoEmpresa = false;
            }
          }
          if (!estado.cuentaToken) {
            estado.token = ""; localStorage.removeItem(CLAVE_TOKEN); estado.yo = null;
            estado.pantalla = "login"; estado.error = "Tu sesión expiró. Vuelve a entrar.";
            render();
          }
        } else {
          estado.token = ""; localStorage.removeItem(CLAVE_TOKEN); estado.yo = null;
          estado.pantalla = "login"; estado.error = "Tu sesión expiró. Vuelve a entrar.";
          render();
        }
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

  async function crearPasskeyConOpciones(pk) {
    if (!biometriaDisponible()) throw new Error("Este navegador o contexto no permite passkeys (se necesita HTTPS o localhost).");
    const opciones = {
      ...pk,
      challenge: b64urlABytes(pk.challenge),
      user: { ...pk.user, id: b64urlABytes(pk.user.id) },
      excludeCredentials: (pk.excludeCredentials || []).map((c) => ({ ...c, id: b64urlABytes(c.id) })),
    };
    const cred = await navigator.credentials.create({ publicKey: opciones });
    if (!cred) throw new Error("No se creó la passkey.");
    return {
      id: cred.id,
      rawId: bytesAB64url(cred.rawId),
      type: cred.type,
      response: {
        clientDataJSON: bytesAB64url(cred.response.clientDataJSON),
        attestationObject: bytesAB64url(cred.response.attestationObject),
      },
    };
  }

  async function registrarPasskey(nombre) {
    const inicio = await api("/api/v1/cuenta/yo/passkeys/registro", { method: "POST" });
    const credential = await crearPasskeyConOpciones(inicio.publicKey);
    await api("/api/v1/cuenta/yo/passkeys/registro/confirmar", { method: "POST", body: JSON.stringify({ nombre: nombre || "Este dispositivo", credential }) });
  }

  async function firmarPasskey(publicKey) {
    if (!biometriaDisponible()) throw new Error("Este navegador no permite passkeys.");
    const opciones = { ...publicKey, challenge: b64urlABytes(publicKey.challenge) };
    if (publicKey.allowCredentials && publicKey.allowCredentials.length) {
      opciones.allowCredentials = publicKey.allowCredentials.map((c) => ({ ...c, id: b64urlABytes(c.id) }));
    } else {
      delete opciones.allowCredentials;
    }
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
    const biom = biometriaDisponible();
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-logo"><img src="icon-192.png" alt=""></div>
          <h1>Aprobaciones</h1>
          <p class="bajada">Llave de acceso para autorizar operaciones sensibles${estado.servicio ? ` · <span class="servicio">${esc(estado.servicio)}</span>` : ""}.</p>
          <div id="login-error">${avisoHtml("error", estado.error)}</div>
          ${biom ? `
            <button type="button" class="boton boton-primario boton-ancho boton-passkey" data-accion="passkey-login">Entrar con passkey</button>
            <p class="biometria-nota" style="margin:8px 0 0;text-align:center">Usa la huella, el rostro o el PIN de este dispositivo. No hace falta escribir tu correo.</p>
            <p class="separador-login"><span>o entra con correo y contraseña</span></p>
          ` : ""}
          <form id="form-login" novalidate>
            <label class="campo"><span>Correo de tu cuenta base</span>
              <input name="email" type="email" autocapitalize="none" autocomplete="username" placeholder="ana@empresa.mx" required>
            </label>
            <label class="campo"><span>Contraseña</span>
              <input name="password" type="password" autocomplete="current-password" placeholder="Tu contraseña" required>
            </label>
            <label class="campo"><span>Código de tu app autenticadora (si tienes MFA)</span>
              <input name="codigo" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="123456">
            </label>
            <label class="campo-casilla"><input name="recordar" type="checkbox" checked><span>Mantener la sesión iniciada en este dispositivo</span></label>
            <button class="boton ${biom ? "boton-borde" : "boton-primario"} boton-ancho" type="submit">Entrar con correo</button>
          </form>
          <p class="pie-login">Entra con tu <strong>cuenta base</strong> (sin RFC). La primera vez usa correo y contraseña; después puedes entrar solo con tu passkey. Si un técnico te dio un enlace para vincular este teléfono, ábrelo directamente en este dispositivo.</p>
        </div>
      </div>`;
  }

  function vistaVinculo() {
    const v = estado.vinculo || {};
    const info = v.info;
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-logo"><img src="icon-192.png" alt=""></div>
          <h1>Vincular este teléfono</h1>
          <p class="bajada">Dispositivo de confianza para aprobar operaciones.</p>
          ${avisoHtml("error", v.error || estado.error)}
          ${info ? `
            <div class="aviso aviso-info">
              <strong>${esc(info.dispositivo)}</strong><br>
              Cuenta: ${esc(info.cuenta.nombre)} · ${esc(info.cuenta.email)}<br>
              Servicio: <strong>${esc(info.servicio === "auditoria" ? "Auditoría CFDI" : "Contabilidad CFDI")}</strong><br>
              El enlace vence el ${esc(fmtHora(info.expira_en))} y sirve una sola vez.
            </div>
            <p class="pie-login" style="text-align:left;margin:0 0 14px">Al continuar, este teléfono pedirá tu huella, rostro o PIN para crear una passkey. Esa passkey será tu llave para aprobar en esta PWA y quedará ligada a tu cuenta base.</p>
            <button type="button" class="boton boton-primario boton-ancho" data-accion="vincular-passkey" ${biometriaDisponible() ? "" : "disabled"}>Vincular con biometría o passkey</button>
            ${biometriaDisponible() ? "" : '<p class="biometria-nota" style="margin-top:10px">Este navegador o dirección no permite passkeys. Abre el enlace por HTTPS (o localhost) en el teléfono.</p>'}
          ` : (v.cargando ? '<p class="vacio">Revisando el enlace…</p>' : "")}
          <p class="pie-login" style="margin-top:16px"><button type="button" class="boton boton-borde boton-pequeno" data-accion="cancelar-vinculo">Entrar con mi cuenta sin vincular</button></p>
        </div>
      </div>`;
  }

  function vistaAccesoEscritorio() {
    const a = estado.accesoSolicitud || {};
    const info = a.info;
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-logo"><img src="icon-192.png" alt=""></div>
          <h1>Aprobar acceso en el escritorio</h1>
          <p class="bajada">Passkey del móvil de confianza.</p>
          ${avisoHtml("error", a.error || estado.error)}
          ${a.listo ? `
            <div class="aviso aviso-info">
              <strong>Listo. Acceso aprobado.</strong><br>
              Ya puedes volver a tu escritorio; la app está entrando con tu cuenta.
            </div>
            <p class="biometria-nota">Puedes cerrar esta pantalla.</p>
          ` : info ? `
            <div class="aviso aviso-info">
              <strong>${esc(info.nombre_equipo)}</strong><br>
              Cuenta: ${esc(info.cuenta.nombre)} · ${esc(info.cuenta.email)}<br>
              Servicio: <strong>${esc(info.servicio === "auditoria" ? "Auditoría CFDI" : "Contabilidad CFDI")}</strong><br>
              Este enlace vence el ${esc(fmtHora(info.expira_en))} y sirve una sola vez.
            </div>
            <p class="pie-login" style="text-align:left;margin:0 0 14px">Al continuar, este teléfono pedirá tu huella, rostro o PIN para usar la passkey de tu dispositivo de confianza y autorizar la entrada.</p>
            <button type="button" class="boton boton-primario boton-ancho" data-accion="aprobar-acceso-escritorio" ${biometriaDisponible() && !a.ocupado ? "" : "disabled"}>${a.ocupado ? "Esperando tu confirmación…" : "Aprobar con biometría o passkey"}</button>
            ${biometriaDisponible() ? "" : '<p class="biometria-nota" style="margin-top:10px">Este navegador o dirección no permite passkeys. Abre el enlace por HTTPS (o localhost) en tu teléfono de confianza.</p>'}
          ` : (a.cargando ? '<p class="vacio">Revisando el enlace…</p>' : "")}
          <p class="pie-login" style="margin-top:16px"><button type="button" class="boton boton-borde boton-pequeno" data-accion="cancelar-acceso-escritorio">Cerrar</button></p>
        </div>
      </div>`;
  }

  function vistaElegirEmpresa() {
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-logo"><img src="icon-192.png" alt=""></div>
          <h1>Elige la empresa</h1>
          <p class="bajada">Tu cuenta tiene varias empresas habilitadas en este servicio.</p>
          ${avisoHtml("error", estado.error)}
          <div style="display:grid;gap:8px">
            ${estado.accesos.map((a) => `
              <button type="button" class="empresa-item" data-accion="elegir-empresa" data-rfc="${esc(a.empresa.rfc)}">
                <span><strong>${esc(a.empresa.nombre)}</strong><small>RFC ${esc(a.empresa.rfc)} · ${esc(a.rol)}</small></span>
                <span class="conteo">Entrar</span>
              </button>`).join("")}
          </div>
          <p class="pie-login" style="margin-top:16px"><button type="button" class="boton boton-borde boton-pequeno" data-accion="cerrar-sesion">Salir</button></p>
        </div>
      </div>`;
  }

  function vistaSinAcceso() {
    const c = estado.cuenta ? estado.cuenta.cuenta : null;
    const servicios = (estado.cuenta && estado.cuenta.servicios) || [];
    const membresias = (estado.cuenta && estado.cuenta.membresias) || [];
    return `
      <header class="cabecera">
        <div class="cabecera-fila">
          <div class="cabecera-marca"><img src="icon-192.png" alt=""><div><strong>Aprobaciones</strong><small>${esc(estado.servicio || "CFDI")}</small></div></div>
          <button type="button" class="boton boton-borde" data-accion="cerrar-sesion">Salir</button>
        </div>
        <div class="cabecera-saludo">
          <h1>Hola, ${esc(c ? c.nombre : "")}</h1>
          <p>${esc(c ? c.email : "")} · cuenta base</p>
        </div>
      </header>
      <main class="contenido">
        ${avisoHtml("error", estado.error)}
        ${vistaSolicitudesMoviles()}
        <section class="tarjeta">
          <h2>Este servicio aún no está habilitado para tu cuenta</h2>
          <p class="subtitulo">Tu cuenta base existe, pero todavía no hay una empresa con la operación activa en ${esc(estado.servicio || "este servicio")}. El orden es: cuenta base → autenticación y teléfono de confianza → servicio instalado por un técnico con rol Dev → empresa y datos fiscales → activar operación.</p>
          ${servicios.length ? `<p class="subtitulo"><strong>Servicios instalados:</strong> ${servicios.map((s) => `${esc(s.servicio)} (${s.estado === "operativo" ? "operación activa" : "en configuración"})`).join(" · ")}</p>` : ""}
          ${membresias.length ? `<p class="subtitulo"><strong>Empresas vinculadas:</strong> ${membresias.map((m) => esc(m.servicio) + (m.empresa ? " · " + esc(m.empresa.nombre) : "")).join(" · ")}</p>` : ""}
          <p><button type="button" class="boton boton-petroleo boton-pequeno" data-accion="reintentar-acceso">Ya me activaron: reintentar</button></p>
          <p class="biometria-nota">Mientras tanto ya puedes configurar tu cuenta aquí abajo: activa tu MFA, vincula este teléfono como dispositivo de confianza y registra tu biometría o passkey.</p>
        </section>
        ${usaCuentaBase() ? vistaSeguridad() + vistaDispositivoCuenta() : ""}
      </main>`;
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

  function origenSolicitudMovil(s) {
    if (s.origen === "recordar") return "Entrar con la sesión recordada del equipo";
    if (s.origen === "mfa") return "Activar el segundo factor";
    return "Iniciar sesión en el escritorio";
  }

  function tarjetaSolicitudMovil(s) {
    const servicioNombre = nombreServicioPwa(s.servicio);
    const ocupada = estado.aprobandoMovil === s.codigo;
    const error = estado.errorMovil && estado.errorMovil.codigo === s.codigo ? avisoHtml("error", estado.errorMovil.texto) : "";
    return `
      <article class="solicitud movil-solicitud" data-codigo="${esc(s.codigo)}">
        <div class="solicitud-top">
          <span class="insignia agente">Acceso al escritorio</span>
          <span class="insignia">Vence ${esc(fmtHora(s.expira_en))}</span>
        </div>
        <h3 class="solicitud-titulo">${esc(s.nombre_equipo || "Un equipo")} quiere entrar a ${esc(servicioNombre)}</h3>
        <div class="solicitud-datos">
          <div>Origen: <strong>${esc(origenSolicitudMovil(s))}</strong></div>
          ${s.cuenta && s.cuenta.email ? `<div>Cuenta: ${esc(s.cuenta.email)}</div>` : ""}
          <div>Servicio: <strong>${esc(servicioNombre)}</strong></div>
        </div>
        ${error}
        <div class="solicitud-acciones">
          <button type="button" class="boton boton-primario" data-accion="aprobar-movil-realtime" data-codigo="${esc(s.codigo)}" ${ocupada || !biometriaDisponible() ? "disabled" : ""}>${ocupada ? "Esperando tu confirmación…" : "Aprobar con biometría o passkey"}</button>
          <button type="button" class="boton boton-borde" data-accion="ignorar-movil-realtime" data-codigo="${esc(s.codigo)}" ${ocupada ? "disabled" : ""}>Ignorar</button>
        </div>
        ${biometriaDisponible() ? "" : '<p class="biometria-nota">Este dispositivo o dirección no permite passkeys; abre la PWA por HTTPS en tu teléfono de confianza.</p>'}
      </article>`;
  }

  function vistaSolicitudesMoviles() {
    const lista = (estado.solicitudesMoviles || []).filter((s) => s && s.codigo);
    const permiso = permisoNotificaciones();
    const botonAvisos = permiso === "default"
      ? `<p style="margin:0 0 10px"><button type="button" class="boton boton-petroleo boton-pequeno" data-accion="pedir-notificaciones">Activar avisos en este teléfono</button></p>`
      : "";
    if (!lista.length) {
      if (!botonAvisos) return "";
      return `
        <section class="tarjeta">
          ${botonAvisos}
          <p class="subtitulo" style="margin:0">Con los avisos activos, esta PWA te muestra una notificación al instante cuando un escritorio pida tu passkey (sin escanear el QR).</p>
        </section>`;
    }
    return `
      <section class="tarjeta tarjeta-movil" aria-live="polite">
        <h2>Te piden entrar con tu passkey${lista.length > 1 ? ` (${lista.length})` : ""}</h2>
        ${botonAvisos}
        <p class="subtitulo">Llegó en tiempo real desde el escritorio; no necesitas escanear el QR. Pulsa aprobar y confirma con tu huella, rostro o PIN.</p>
        ${lista.map(tarjetaSolicitudMovil).join("")}
      </section>`;
  }

  function usaCuentaBase() { return !!estado.cuentaToken && !!estado.cuenta; }

  function vistaSeguridad() {
    const usuario = estado.yo ? estado.yo.usuario : null;
    const base = usaCuentaBase();
    const mfa = base ? estado.cuenta.cuenta.mfa_activo : !!(usuario && usuario.mfa_activo);
    const passkeys = estado.passkeys;
    return `
      <section class="tarjeta">
        <h2>Seguridad de tu cuenta</h2>
        <p class="subtitulo">Tu sesión pide contraseña; para aprobar, este dispositivo pide además tu biometría o un código temporal. Esta configuración es de tu cuenta base y sirve para los dos servicios.</p>
        <div class="seguridad-fila">
          <div><strong>MFA con app autenticadora</strong><small>${mfa ? "Activo: se pide un código TOTP al entrar y al aprobar." : "Sin activar: actívalo para aprobar con código de 6 dígitos."}</small></div>
          ${mfa ? '<span class="etiqueta-ok">Activo</span>' : `<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="mfa-iniciar">Activar MFA</button>`}
        </div>
        ${estado.mfa ? `
          <div class="mfa-caja">
            <strong>1. Escanea este código QR con tu app de códigos</strong>
            ${estado.mfa.qr_svg ? `<div class="mfa-qr" role="img" aria-label="Código QR para agregar la cuenta a tu app autenticadora">${estado.mfa.qr_svg}</div>` : ""}
            <small class="mfa-ayuda">¿No puedes escanear? Escribe esta clave en la app:</small>
            <span class="secreto">${esc(estado.mfa.secreto)}</span>
            <a href="${esc(estado.mfa.otpauth)}">Abrir en la app autenticadora</a>
            <form id="form-mfa" class="form-linea" novalidate>
              <input name="codigo" inputmode="numeric" maxlength="6" placeholder="Código de 6 dígitos" autocomplete="one-time-code" required>
              <button class="boton boton-primario" type="submit">Activar</button>
            </form>
          </div>` : ""}
        <div class="seguridad-fila">
          <div><strong>Passkeys (biometría o PIN del dispositivo)</strong><small>${passkeys.length ? passkeys.map((p) => esc(p.nombre) + (p.dispositivo ? " (dispositivo)" : "")).join(", ") : "Aún no hay passkeys registradas en este servicio."}</small></div>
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

  function codigoDeEnlace(enlace) {
    try { return new URL(enlace, window.location.origin).searchParams.get("vincular") || ""; } catch (_) { return ""; }
  }

  function vistaDispositivoCuenta() {
    const cuenta = estado.cuenta || {};
    const dispositivos = cuenta.dispositivos || [];
    const v = estado.vinculoCuenta;
    const servicioActual = cuenta.servicio || "";
    const nombres = { auditoria: "Auditoría CFDI", contabilidad: "Contabilidad CFDI" };
    const enlaces = v && v.enlaces ? Object.entries(v.enlaces) : [];
    return `
      <section class="tarjeta">
        <h2>Dispositivo de confianza</h2>
        <p class="subtitulo">Vincula este teléfono para aprobar con tu biometría o passkey. El enlace vence en 15 minutos y sirve una sola vez; si tu cuenta usa los dos servicios, cada uno pide su propio enlace.</p>
        ${v ? `
          <div class="dispositivo-caja">
            <strong>Enlace listo para «${esc(v.dispositivo || "este teléfono")}»</strong>
            <small>Continúa en este teléfono antes de que venza.</small>
            ${enlaces.map(([servicio, enlace]) => {
              const codigo = codigoDeEnlace(enlace);
              const esActual = servicio === servicioActual;
              return `
                <div class="dispositivo-fila">
                  <div><strong>${esc(nombres[servicio] || servicio)}</strong><small>${esActual ? "Puedes vincularlo ahora aquí mismo." : "Ábrelo en la PWA de ese servicio."}</small></div>
                  ${esActual && codigo
                    ? `<button type="button" class="boton boton-primario boton-pequeno" data-accion="abrir-vinculo-cuenta" data-codigo="${esc(codigo)}">Vincular con biometría o passkey</button>`
                    : `<button type="button" class="boton boton-borde boton-pequeno" data-accion="copiar-enlace" data-texto="${esc(enlace)}">Copiar enlace</button>`}
                </div>
                ${esActual ? "" : `<code>${esc(enlace)}</code>`}`;
            }).join("")}
          </div>` : ""}
        <form id="form-dispositivo-cuenta" class="form-linea" novalidate>
          <input name="nombre" maxlength="80" placeholder="Nombre de este teléfono (ej. Teléfono de Ana)" required>
          <button class="boton boton-petroleo" type="submit">Generar enlace</button>
        </form>
        <div style="margin-top:12px">
          ${dispositivos.length ? dispositivos.map((d) => {
            const pendientes = (d.servicios_requeridos || []).filter((s) => !(d.servicios && d.servicios[s] && d.servicios[s].vinculado));
            return `
              <div class="dispositivo-fila">
                <div>
                  <strong>${esc(d.nombre)} ${d.confiable ? '<span class="etiqueta-ok">Confiable</span>' : '<span class="insignia">Vinculación pendiente</span>'}</strong>
                  <small>${d.vinculado_en ? "Vinculado " + esc(fmtHora(d.vinculado_en)) : "Esperando vinculación en el teléfono"}${pendientes.length ? " · Falta " + pendientes.map((s) => esc(nombres[s] || s)).join(", ") : ""}</small>
                  ${pendientes.map((s) => `<button type="button" class="boton boton-borde boton-pequeno" style="margin-top:6px" data-accion="vincular-faltante-cuenta" data-id="${esc(d.id)}" data-servicio="${esc(s)}">Generar enlace de ${esc(nombres[s] || s)}</button>`).join(" ")}
                </div>
              </div>`;
          }).join("") : '<p class="vacio">Todavía no has vinculado este teléfono.</p>'}
        </div>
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
          ${!usaPasskey ? `<p class="biometria-nota">${estado.passkeys.length ? "Registra una passkey en este dispositivo para aprobar con biometría." : "Para aprobar con biometría, vincula este teléfono desde tu cuenta o registra una passkey en Seguridad."}</p>` : ""}
        </div>
      </div>`;
  }

  function vistaApp() {
    const usuario = estado.yo.usuario;
    const empresa = estado.yo.empresa;
    const esAdmin = usuario.rol === "administrador";
    const pendientes = estado.pendientes;
    const total = pendientes.solicitudes_agente.length + pendientes.autorizaciones.length;
    const base = usaCuentaBase();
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
          ${base && estado.cuenta ? `<p style="margin-top:6px;font-size:12px;opacity:.85">Cuenta base: ${esc(estado.cuenta.cuenta.email)}</p>` : ""}
        </div>
      </header>
      <main class="contenido">
        ${avisoHtml("error", estado.error)}
        ${vistaSolicitudesMoviles()}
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
            <p class="subtitulo">Tu rol (${esc(usuario.rol)}) no puede aprobar solicitudes. Aquí puedes configurar tu MFA y registrar la biometría de este dispositivo.</p>
          </section>`}
        ${vistaSeguridad()}
        ${base ? vistaDispositivoCuenta() : ""}
        <div class="instalar">
          <div>Instala esta app en tu pantalla de inicio para abrirla como llave de acceso.</div>
          ${estado.antesDeInstalar ? '<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="instalar">Instalar app</button>' : ""}
        </div>
      </main>
      ${vistaHoja()}`;
  }

  function render() {
    if (estado.pantalla === "vinculo") { app.innerHTML = vistaVinculo(); return; }
    if (estado.pantalla === "escritorio") { app.innerHTML = vistaAccesoEscritorio(); return; }
    if (estado.pantalla === "elegir") { app.innerHTML = vistaElegirEmpresa(); return; }
    if (estado.pantalla === "sin_acceso") { app.innerHTML = vistaSinAcceso(); return; }
    if (estado.pantalla === "app" && estado.yo) { app.innerHTML = vistaApp(); return; }
    if (estado.pantalla === "login") { app.innerHTML = vistaLogin(); return; }
    app.innerHTML = '<div class="cargando">Cargando…</div>';
  }

  // ---------------------------------------------------------------- datos ----
  async function cargarCuentaBase() {
    estado.cuenta = await api("/api/v1/cuenta/yo");
    estado.passkeys = estado.cuenta.passkeys || [];
  }

  async function cargarDatos(reintento = true) {
    estado.yo = await api("/api/v1/yo", {}, reintento);
    if (usaCuentaBase()) {
      await cargarCuentaBase();
      estado.acceso = (estado.cuenta.accesos || []).find((a) => a.empresa.rfc === estado.yo.empresa.rfc) || { empresa: estado.yo.empresa, rol: estado.yo.usuario.rol };
    } else {
      estado.passkeys = (await api("/api/v1/yo/passkeys", {}, reintento)).passkeys || [];
    }
    if (estado.yo.usuario.rol === "administrador") {
      estado.pendientes = await api("/api/v1/aprobaciones/pendientes", {}, reintento);
    } else {
      estado.pendientes = { solicitudes_agente: [], autorizaciones: [] };
    }
  }

  async function canjearEmpresa(rfc, reintento = true) {
    const ses = await api("/api/v1/cuenta/acceso", { method: "POST", body: JSON.stringify({ empresa: rfc }) });
    estado.token = ses.token;
    localStorage.setItem(CLAVE_TOKEN, ses.token);
    localStorage.setItem(CLAVE_EMPRESA, rfc);
    await cargarDatos(reintento);
    estado.acceso = null;
    estado.pantalla = "app";
  }

  async function iniciarConCuenta() {
    estado.error = "";
    await cargarCuentaBase();
    const r = await api("/api/v1/cuenta/accesos");
    estado.accesos = r.accesos || [];
    void iniciarTiempoReal();
    if (!estado.accesos.length) { estado.yo = null; estado.pantalla = "sin_acceso"; return; }
    const guardada = localStorage.getItem(CLAVE_EMPRESA) || "";
    let elegida = estado.accesos.find((a) => a.empresa.rfc === guardada);
    if (!elegida && estado.accesos.length === 1) elegida = estado.accesos[0];
    if (!elegida) { estado.yo = null; estado.pantalla = "elegir"; return; }
    await canjearEmpresa(elegida.empresa.rfc);
  }

  async function recargarPendientes() {
    if (estado.yo && estado.yo.usuario.rol === "administrador") {
      estado.pendientes = await api("/api/v1/aprobaciones/pendientes");
    }
  }
  async function recargarPasskeys() {
    if (usaCuentaBase()) {
      await cargarCuentaBase();
    } else {
      estado.passkeys = (await api("/api/v1/yo/passkeys")).passkeys || [];
    }
  }

  async function abrirAccesoEscritorio(codigo) {
    estado.pantalla = "escritorio";
    estado.accesoSolicitud = { codigo, info: null, error: "", cargando: true, ocupado: false, listo: false };
    render();
    try {
      estado.accesoSolicitud.info = await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo));
    } catch (e) {
      estado.accesoSolicitud.error = e && e.message ? e.message : String(e);
    }
    estado.accesoSolicitud.cargando = false;
    render();
  }

  function limpiarUrlEscritorio() {
    try {
      const url = new URL(window.location.href);
      url.searchParams.delete("escritorio");
      window.history.replaceState({}, "", url.pathname + (url.search ? url.search : ""));
    } catch (_) { /* sin History API */ }
  }

  async function abrirVinculo(codigo) {
    estado.pantalla = "vinculo";
    estado.vinculo = { codigo, info: null, error: "", cargando: true };
    render();
    try {
      estado.vinculo.info = await api("/api/v1/cuenta/vinculaciones/" + encodeURIComponent(codigo));
    } catch (e) {
      estado.vinculo.error = e && e.message ? e.message : String(e);
    }
    estado.vinculo.cargando = false;
    render();
  }

  function limpiarUrlVinculo() {
    try {
      const url = new URL(window.location.href);
      url.searchParams.delete("vincular");
      window.history.replaceState({}, "", url.pathname + (url.search ? url.search : ""));
    } catch (_) { /* sin History API */ }
  }

  async function cerrarSesion() {
    detenerTiempoReal();
    try { if (estado.cuentaToken) await api("/api/v1/cuenta/sesiones/actual", { method: "DELETE" }); } catch (_) { /* vencida */ }
    try { if (estado.token) await api("/api/v1/sesiones/actual", { method: "DELETE" }); } catch (_) { /* vencida */ }
    estado.token = ""; estado.cuentaToken = ""; estado.cuenta = null; estado.yo = null; estado.acceso = null;
    estado.accesos = []; estado.hoja = null; estado.mfa = null; estado.error = ""; estado.vinculo = null; estado.vinculoCuenta = null; estado.accesoSolicitud = null; estado.pantalla = "login";
    estado.solicitudesMoviles = []; estado.ignoradas = {}; estado.aprobandoMovil = ""; estado.errorMovil = null;
    localStorage.removeItem(CLAVE_TOKEN); localStorage.removeItem(CLAVE_CUENTA); localStorage.removeItem(CLAVE_EMPRESA);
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
    const texto = textoErrorPasskey(e);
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
        email: String(datos.get("email") || "").trim(),
        password: String(datos.get("password") || ""),
        recordar: datos.get("recordar") === "on",
      };
      const codigo = String(datos.get("codigo") || "").trim();
      if (codigo) cuerpo.codigo = codigo;
      const r = await api("/api/v1/cuenta/sesiones", { method: "POST", body: JSON.stringify(cuerpo) });
      estado.cuentaToken = r.token; localStorage.setItem(CLAVE_CUENTA, r.token);
      estado.error = "";
      await iniciarConCuenta();
      render();
      return;
    }
    if (form.id === "form-aprobar") {
      const h = estado.hoja;
      if (!h) return;
      const codigo = String(datos.get("codigo") || "").trim();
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
      return;
    }
    if (form.id === "form-mfa") {
      const codigo = String(datos.get("codigo") || "").trim();
      if (usaCuentaBase()) {
        await api("/api/v1/cuenta/mfa/activar", { method: "POST", body: JSON.stringify({ codigo }) });
        await cargarCuentaBase();
      } else {
        await api("/api/v1/yo/mfa/activar", { method: "POST", body: JSON.stringify({ codigo }) });
        estado.yo.usuario.mfa_activo = true;
      }
      estado.mfa = null;
      toast("MFA activado. Ya puedes aprobar con códigos de tu app autenticadora.");
      render();
      return;
    }
    if (form.id === "form-passkey") {
      const nombre = String(datos.get("nombre") || "").trim() || "Este dispositivo";
      if (usaCuentaBase()) {
        await registrarPasskey(nombre);
      } else {
        const inicio = await api("/api/v1/yo/passkeys/registro", { method: "POST" });
        const credential = await crearPasskeyConOpciones(inicio.publicKey);
        await api("/api/v1/yo/passkeys/registro/confirmar", { method: "POST", body: JSON.stringify({ nombre, credential }) });
      }
      await recargarPasskeys();
      toast("Passkey registrada en este dispositivo.");
      render();
      return;
    }
    if (form.id === "form-dispositivo-cuenta") {
      const nombre = String(datos.get("nombre") || "").trim();
      if (!nombre) throw new Error("Escribe un nombre para el teléfono.");
      estado.vinculoCuenta = await api("/api/v1/cuenta/dispositivos", {
        method: "POST",
        body: JSON.stringify({ nombre, plataforma: navigator.platform || null }),
      });
      await cargarCuentaBase();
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
      if (accion === "cerrar-sesion") { await cerrarSesion(); render(); return; }
      if (accion === "cancelar-vinculo") {
        limpiarUrlVinculo(); estado.vinculo = null;
        if (estado.cuentaToken) { await iniciarConCuenta(); } else { estado.pantalla = estado.token ? "cargando" : "login"; if (estado.token) { await cargarDatos(); estado.pantalla = "app"; } }
        render(); return;
      }
      if (accion === "abrir-vinculo-cuenta") {
        const codigo = boton.dataset.codigo || "";
        if (codigo) await abrirVinculo(codigo);
        return;
      }
      if (accion === "copiar-enlace") {
        try { await navigator.clipboard.writeText(boton.dataset.texto || ""); toast("Enlace copiado."); }
        catch (_) { toast("Selecciona y copia el enlace a mano.", "error"); }
        return;
      }
      if (accion === "vincular-faltante-cuenta") {
        boton.disabled = true;
        estado.vinculoCuenta = await api("/api/v1/cuenta/dispositivos/" + encodeURIComponent(boton.dataset.id) + "/vinculaciones", {
          method: "POST", body: JSON.stringify({ servicios: [boton.dataset.servicio] }),
        });
        await cargarCuentaBase();
        render(); return;
      }
      if (accion === "passkey-login") {
        const form = document.getElementById("form-login");
        const email = form ? String(new FormData(form).get("email") || "").trim() : "";
        const casilla = form ? form.querySelector('input[name="recordar"]') : null;
        const recordar = casilla ? casilla.checked : true;
        const textoBoton = boton.textContent;
        estado.error = "";
        const cajaError = document.getElementById("login-error");
        if (cajaError) cajaError.innerHTML = "";
        boton.disabled = true;
        boton.textContent = "Esperando tu passkey…";
        try {
          // Sin correo se pide una passkey descubrible: el dispositivo muestra
          // sus passkeys y el servidor identifica la cuenta por la credencial.
          const des = await api("/api/v1/cuenta/sesiones/passkey/desafio", { method: "POST", body: JSON.stringify(email ? { email } : {}) });
          const credential = await firmarPasskey(des.publicKey);
          const cuerpo = { credential, recordar };
          if (email) cuerpo.email = email;
          const r = await api("/api/v1/cuenta/sesiones/passkey", { method: "POST", body: JSON.stringify(cuerpo) });
          estado.cuentaToken = r.token; localStorage.setItem(CLAVE_CUENTA, r.token);
          estado.error = "";
          await iniciarConCuenta(); render(); return;
        } catch (e) {
          boton.disabled = false;
          boton.textContent = textoBoton;
          estado.error = textoErrorPasskey(e);
          const el = document.getElementById("login-error");
          if (el) el.innerHTML = avisoHtml("error", estado.error);
          return;
        }
      }
      if (accion === "pedir-notificaciones") {
        await pedirNotificaciones(); return;
      }
      if (accion === "aprobar-movil-realtime") {
        const codigo = boton.dataset.codigo || "";
        if (!codigo || !estado.solicitudesMoviles.some((s) => s.codigo === codigo)) return;
        estado.errorMovil = null;
        estado.aprobandoMovil = codigo;
        render();
        try {
          const des = await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo) + "/passkey/desafio", { method: "POST" });
          const credential = await firmarPasskey(des.publicKey);
          await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo) + "/passkey", { method: "POST", body: JSON.stringify({ credential }) });
          estado.aprobandoMovil = "";
          estado.solicitudesMoviles = estado.solicitudesMoviles.filter((s) => s.codigo !== codigo);
          toast("Acceso aprobado. El escritorio ya puede entrar.");
          render();
        } catch (e) {
          estado.aprobandoMovil = "";
          estado.errorMovil = { codigo, texto: e && e.message ? e.message : String(e) };
          render();
        }
        return;
      }
      if (accion === "ignorar-movil-realtime") {
        const codigo = boton.dataset.codigo || "";
        if (codigo) {
          estado.ignoradas[codigo] = true;
          estado.solicitudesMoviles = estado.solicitudesMoviles.filter((s) => s.codigo !== codigo);
          if (estado.errorMovil && estado.errorMovil.codigo === codigo) estado.errorMovil = null;
        }
        render(); return;
      }
      if (accion === "cancelar-acceso-escritorio") {
        limpiarUrlEscritorio(); estado.accesoSolicitud = null;
        estado.pantalla = (estado.cuentaToken || estado.token) ? "cargando" : "login";
        if (estado.cuentaToken) { await iniciarConCuenta(); } else if (estado.token) { await cargarDatos(); estado.pantalla = "app"; }
        render(); return;
      }
      if (accion === "aprobar-acceso-escritorio") {
        const a = estado.accesoSolicitud; if (!a || !a.info) return;
        boton.disabled = true; a.error = ""; a.ocupado = true; render();
        try {
          const des = await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(a.codigo) + "/passkey/desafio", { method: "POST" });
          const credential = await firmarPasskey(des.publicKey);
          await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(a.codigo) + "/passkey", {
            method: "POST", body: JSON.stringify({ credential }),
          });
          a.listo = true;
          estado.solicitudesMoviles = estado.solicitudesMoviles.filter((s) => s.codigo !== a.codigo);
        } catch (e) {
          a.error = e && e.message ? e.message : String(e);
        } finally {
          a.ocupado = false; render();
        }
        return;
      }
      if (accion === "vincular-passkey") {
        const v = estado.vinculo; if (!v || !v.info) return;
        boton.disabled = true; v.error = "";
        const des = await api("/api/v1/cuenta/vinculaciones/" + encodeURIComponent(v.codigo) + "/passkey/desafio", { method: "POST" });
        const credential = await crearPasskeyConOpciones(des.publicKey);
        const r = await api("/api/v1/cuenta/vinculaciones/" + encodeURIComponent(v.codigo) + "/confirmar", {
          method: "POST", body: JSON.stringify({ credential, nombre: v.info.dispositivo }),
        });
        estado.cuentaToken = r.token; localStorage.setItem(CLAVE_CUENTA, r.token);
        estado.vinculo = null; estado.vinculoCuenta = null; limpiarUrlVinculo();
        toast("Teléfono vinculado como dispositivo de confianza.");
        await iniciarConCuenta(); render(); return;
      }
      if (accion === "elegir-empresa") {
        boton.disabled = true; estado.error = "";
        await canjearEmpresa(boton.dataset.rfc); render(); return;
      }
      if (accion === "reintentar-acceso") {
        boton.disabled = true; estado.error = "";
        await iniciarConCuenta(); render(); return;
      }
      if (accion === "abrir-aprobacion") {
        estado.hoja = { tipo: boton.dataset.tipo, id: boton.dataset.id, error: "" };
        render(); return;
      }
      if (accion === "cerrar-hoja") { estado.hoja = null; render(); return; }
      if (accion === "recargar") {
        boton.disabled = true; estado.error = "";
        if (usaCuentaBase()) { await cargarDatos(); } else { await recargarPendientes(); await recargarPasskeys(); }
        toast("Lista actualizada."); render(); return;
      }
      if (accion === "instalar" && estado.antesDeInstalar) {
        estado.antesDeInstalar.prompt(); estado.antesDeInstalar = null; return;
      }
      if (accion === "mfa-iniciar") {
        boton.disabled = true;
        estado.mfa = await api(usaCuentaBase() ? "/api/v1/cuenta/mfa/iniciar" : "/api/v1/yo/mfa/iniciar", { method: "POST" });
        render(); return;
      }
      if (accion === "passkey-borrar") {
        if (!window.confirm("¿Borrar la passkey «" + boton.dataset.nombre + "»?")) return;
        const ruta = usaCuentaBase() ? "/api/v1/cuenta/yo/passkeys/" : "/api/v1/yo/passkeys/";
        await api(ruta + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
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
      const texto = textoErrorPasskey(e);
      if (estado.vinculo) estado.vinculo.error = texto;
      estado.error = texto;
      toast(texto, "error");
      render();
    }
  });

  // ------------------------------------------------------------- arranque ----
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => { /* sin SW: la app sigue funcionando */ });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || !estadoTiempoReal.activo) return;
    void refrescarPendientesMovil();
    if (!estadoTiempoReal.fuente && !estadoTiempoReal.temporizador) void conectarEventos(generacionTiempoReal);
  });
  window.addEventListener("beforeinstallprompt", (evento) => {
    evento.preventDefault();
    estado.antesDeInstalar = evento;
    if (estado.pantalla === "app" || estado.pantalla === "sin_acceso") render();
  });

  (async function iniciar() {
    fetch("/salud").then((r) => r.json()).then((d) => { estado.servicio = d.nombre || ""; if (estado.pantalla === "login") render(); }).catch(() => {});
    let codigo = "";
    let codigoEscritorio = "";
    try {
      const busqueda = new URLSearchParams(window.location.search);
      codigo = busqueda.get("vincular") || "";
      codigoEscritorio = busqueda.get("escritorio") || "";
    } catch (_) { codigo = ""; codigoEscritorio = ""; }
    if (codigo) { await abrirVinculo(codigo); return; }
    if (codigoEscritorio) {
      if (estado.cuentaToken) void iniciarTiempoReal();
      await abrirAccesoEscritorio(codigoEscritorio);
      return;
    }
    estado.pantalla = "cargando"; render();
    if (estado.cuentaToken) {
      try {
        await iniciarConCuenta();
      } catch (e) {
        if (estado.cuentaToken) {
          estado.error = e && e.message ? e.message : "No se pudo iniciar con tu cuenta.";
          estado.yo = null; estado.acceso = null;
          estado.pantalla = estado.cuenta && (estado.cuenta.accesos || []).length ? "sin_acceso" : "login";
        }
      }
      render();
      return;
    }
    if (estado.token) {
      try {
        await cargarDatos();
        estado.pantalla = "app";
      } catch (e) {
        if (estado.token) { estado.error = e && e.message ? e.message : "No se pudo cargar la información."; estado.pantalla = "app"; }
      }
      render();
      return;
    }
    estado.pantalla = "login";
    render();
  })();
})();
