/* Mi cuenta CFDI: cuenta base (sin empresa), autenticación y dispositivo de confianza. */
(() => {
  "use strict";

  const NOMBRES = { auditoria: "Auditoría CFDI", contabilidad: "Contabilidad CFDI" };
  // El token de cuenta vive en una cookie HttpOnly; no se guarda en localStorage.
  try { localStorage.removeItem("cuenta_token"); } catch (_) { /* almacenamiento no disponible */ }
  const estado = {
    vista: "login",
    resumen: null,
    passkeys: [],
    mfa: null,
    vinculo: null,
    error: "",
    ok: "",
  };
  const app = document.getElementById("app");

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtFecha = (iso) => { try { return new Date(iso).toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" }); } catch (_) { return iso || ""; } };
  const aviso = () => (estado.error ? `<div class="aviso aviso-error">${esc(estado.error)}</div>` : "") + (estado.ok ? `<div class="aviso aviso-ok">${esc(estado.ok)}</div>` : "");
  const poner = (tipo, texto) => { estado.error = tipo === "error" ? texto : ""; estado.ok = tipo === "ok" ? texto : ""; };

  function biometriaDisponible() {
    return !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.get && navigator.credentials.create);
  }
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

  async function api(ruta, opciones = {}) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    const resp = await fetch(ruta, { ...opciones, headers, credentials: "same-origin" });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      const publicas = ruta.includes("/sesiones") || ruta.endsWith("/registro");
      if (resp.status === 401 && !publicas) {
        estado.resumen = null; estado.vista = "login";
        estado.error = "Tu sesión expiró. Vuelve a entrar.";
        render();
      }
      const d = datos && datos.detail;
      const msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg || JSON.stringify(x)).join("; ") : "Error " + resp.status;
      throw new Error(msg);
    }
    return datos;
  }

  async function registrarPasskey(nombre, rutaInicio = "/api/v1/cuenta/yo/passkeys/registro", rutaFin = "/api/v1/cuenta/yo/passkeys/registro/confirmar") {
    if (!biometriaDisponible()) throw new Error("Este navegador o contexto no permite passkeys (se necesita HTTPS o localhost).");
    const inicio = await api(rutaInicio, { method: "POST" });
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
        id: cred.id, rawId: bytesAB64url(cred.rawId), type: cred.type,
        response: { clientDataJSON: bytesAB64url(cred.response.clientDataJSON), attestationObject: bytesAB64url(cred.response.attestationObject) },
      },
    };
    return api(rutaFin, { method: "POST", body: JSON.stringify(cuerpo) });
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
      id: cred.id, rawId: bytesAB64url(cred.rawId), type: cred.type,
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
          <div class="login-marca">
            <div class="login-logo">C</div>
            <div><h1>Mi cuenta CFDI</h1><p>Tu cuenta base: acceso, autenticación y teléfono de confianza</p></div>
          </div>
          ${aviso()}
          <form id="form-login" novalidate>
            <label class="campo"><span>Correo</span><input name="email" type="email" autocomplete="username" placeholder="ana@empresa.mx" required></label>
            <label class="campo"><span>Contraseña</span><input name="password" type="password" autocomplete="current-password" placeholder="Tu contraseña" required></label>
            <label class="campo"><span>Código de tu app autenticadora (si tienes MFA)</span><input name="codigo" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="123456"></label>
            <button class="boton boton-primario boton-ancho" type="submit">Entrar</button>
          </form>
          ${biometriaDisponible() ? '<p style="margin:12px 0 0"><button type="button" class="boton boton-petroleo boton-ancho" data-accion="passkey-login">Entrar con biometría o passkey</button></p>' : ""}
          <p class="pie-panel">¿Primera vez? <button type="button" class="boton-enlace" data-accion="ir-registro" style="background:none;border:none;color:var(--petroleo);font-weight:700;cursor:pointer;text-decoration:underline">Crea tu cuenta base</button>. No pide RFC ni datos de empresa.</p>
        </div>
      </div>`;
  }

  function vistaRegistro() {
    return `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-marca">
            <div class="login-logo">C</div>
            <div><h1>Crear cuenta base</h1><p>Sin empresa ni datos fiscales: eso lo agrega Soporte después</p></div>
          </div>
          ${aviso()}
          <form id="form-registro" novalidate>
            <label class="campo"><span>Nombre completo</span><input name="nombre" maxlength="200" autocomplete="name" placeholder="Ana Pérez" required></label>
            <label class="campo"><span>Correo</span><input name="email" type="email" autocomplete="email" placeholder="ana@empresa.mx" required></label>
            <label class="campo"><span>Contraseña (mínimo 8 caracteres)</span><input name="password" type="password" minlength="8" autocomplete="new-password" required></label>
            <label class="campo"><span>Repite la contraseña</span><input name="password2" type="password" minlength="8" autocomplete="new-password" required></label>
            <button class="boton boton-primario boton-ancho" type="submit">Crear mi cuenta</button>
          </form>
          <p class="pie-panel"><button type="button" class="boton-enlace" data-accion="ir-login" style="background:none;border:none;color:var(--petroleo);font-weight:700;cursor:pointer;text-decoration:underline">Ya tengo cuenta: entrar</button></p>
        </div>
      </div>`;
  }

  function badge(texto, clase) {
    return `<span class="etiqueta ${clase || ""}">${esc(texto)}</span>`;
  }

  function vistaSeguridad() {
    const c = estado.resumen.cuenta;
    const passkeys = estado.passkeys;
    return `
      <section class="tarjeta">
        <h2>Seguridad</h2>
        <p class="subtitulo">Protege tu cuenta base. Este segundo factor es el mismo que usarás para aprobar en las PWAs.</p>
        <div class="seguridad-fila">
          <div><strong>MFA con app autenticadora</strong><small>${c.mfa_activo ? "Activo: se pide un código de 6 dígitos al entrar y al aprobar." : "Sin activar: actívalo para proteger tu cuenta y poder aprobar con código."}</small></div>
          ${c.mfa_activo ? badge("Activo", "petroleo") : '<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="mfa-iniciar">Activar MFA</button>'}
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
              <button class="boton boton-primario" type="submit">Activar MFA</button>
            </form>
          </div>` : ""}
        <div class="seguridad-fila">
          <div><strong>Passkeys (biometría o PIN de este dispositivo)</strong><small>${passkeys.length ? "Registradas en este servicio: " + passkeys.length : "Aún no hay passkeys registradas."}</small></div>
          ${biometriaDisponible() ? "" : '<span class="etiqueta etiqueta-espera">Requiere HTTPS</span>'}
        </div>
        ${passkeys.map((p) => `
          <div class="seguridad-fila">
            <div><strong>${esc(p.nombre)}</strong><small>${p.dispositivo ? "Dispositivo de confianza · " + esc(p.dispositivo) + " · " : ""}Registrada ${esc(fmtFecha(p.creado_en))}${p.ultimo_uso_en ? ` · último uso ${esc(fmtFecha(p.ultimo_uso_en))}` : ""}</small></div>
            <button type="button" class="boton boton-peligro boton-pequeno" data-accion="passkey-borrar" data-id="${esc(p.id)}" data-nombre="${esc(p.nombre)}">Borrar</button>
          </div>`).join("")}
        ${biometriaDisponible() ? `
          <form id="form-passkey" class="form-linea" style="margin-top:10px" novalidate>
            <input name="nombre" maxlength="80" placeholder="Nombre de este dispositivo (ej. Mi laptop)" required>
            <button class="boton boton-petroleo" type="submit">Registrar passkey aquí</button>
          </form>` : '<p class="biometria-nota">Las passkeys necesitan HTTPS (o localhost). En una dirección local por HTTP usa TOTP.</p>'}
      </section>`;
  }

  function vistaDispositivo() {
    const dispositivos = estado.resumen.dispositivos || [];
    const v = estado.vinculo;
    return `
      <section class="tarjeta">
        <h2>Dispositivo de confianza</h2>
        <p class="subtitulo">Da de alta el teléfono que usará el responsable para aprobar en las PWAs de aprobaciones. Cada enlace se abre en el teléfono, vence en 15 minutos y sirve una sola vez; la biometría del teléfono queda registrada como llave de acceso.</p>
        <form id="form-dispositivo" class="form-linea" novalidate>
          <input name="nombre" maxlength="80" placeholder="Nombre del teléfono (ej. Teléfono de Ana)" required>
          <button class="boton boton-primario" type="submit">Generar enlaces de vinculación</button>
        </form>
        ${v ? `
          <div class="enlace-servicio">
            <strong>Enlaces para «${esc(v.dispositivo)}»</strong>
            <small>Ábrelos en el mismo teléfono, uno por cada servicio instalado. Vencen el ${esc(fmtFecha(v.expira_en))}.</small>
            ${Object.entries(v.enlaces).map(([servicio, enlace]) => `
              <div class="enlace-caja">
                <code>${esc(enlace)}</code>
                <button type="button" class="boton boton-petroleo boton-pequeno" data-accion="copiar" data-texto="${esc(enlace)}">Copiar</button>
                <span class="etiqueta">${esc(NOMBRES[servicio] || servicio)}</span>
              </div>`).join("")}
          </div>` : ""}
        <div style="margin-top:16px">
          ${dispositivos.length ? dispositivos.map((d) => `
            <div class="seguridad-fila">
              <div>
                <strong>${esc(d.nombre)} ${d.confiable ? badge("Confiable", "petroleo") : badge("Vinculación incompleta", "etiqueta-espera")}</strong>
                <small>${d.vinculado_en ? "Vinculado " + esc(fmtFecha(d.vinculado_en)) : "Esperando vinculación en el teléfono"}${d.ultimo_uso_en ? " · último uso " + esc(fmtFecha(d.ultimo_uso_en)) : ""}</small>
                <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">
                  ${(d.servicios_requeridos || []).map((s) => {
                    const cubierto = d.servicios && d.servicios[s] && d.servicios[s].vinculado;
                    return `<span style="display:inline-flex;gap:6px;align-items:center">${badge((NOMBRES[s] || s) + (cubierto ? " ✓" : " pendiente"), cubierto ? "petroleo" : "etiqueta-espera")}
                      ${cubierto ? "" : `<button type="button" class="boton boton-borde boton-pequeno" data-accion="vincular-faltante" data-id="${esc(d.id)}" data-servicio="${esc(s)}">Generar enlace</button>`}</span>`;
                  }).join("")}
                </div>
              </div>
              <button type="button" class="boton boton-peligro boton-pequeno" data-accion="revocar-dispositivo" data-id="${esc(d.id)}" data-nombre="${esc(d.nombre)}">Revocar</button>
            </div>`).join("") : '<p class="vacio">Todavía no has vinculado ningún teléfono.</p>'}
        </div>
      </section>`;
  }

  function vistaServicios() {
    const r = estado.resumen;
    const servicios = r.servicios || [];
    const membresias = r.membresias || [];
    return `
      <section class="tarjeta">
        <h2>Servicios y empresas</h2>
        <p class="subtitulo">El técnico con rol Dev instala los servicios; Soporte registra tu empresa y sube tus datos fiscales; cuando el setup queda completo se activa la operación.</p>
        ${servicios.length ? servicios.map((s) => {
          const empresa = membresias.find((m) => m.servicio === s.servicio && m.empresa);
          const estadoTxt = s.estado === "operativo" ? "Operación activa" : "Instalado, en configuración";
          return `
            <div class="seguridad-fila">
              <div>
                <strong>${esc(NOMBRES[s.servicio] || s.servicio)} ${badge(estadoTxt, s.estado === "operativo" ? "petroleo" : "etiqueta-espera")}</strong>
                <small>${empresa ? `Empresa: ${esc(empresa.empresa.nombre)} · RFC ${esc(empresa.empresa.rfc)} · rol ${esc(empresa.rol)}` : "Sin empresa vinculada todavía"}</small>
                <div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:8px">
                  <a href="${esc(s.pwa_url)}" target="_blank" rel="noopener">PWA de aprobaciones</a>
                  ${s.estado === "operativo" ? "" : `<a href="${esc(s.panel_url)}" target="_blank" rel="noopener">Panel de soporte</a>`}
                </div>
              </div>
            </div>`;
        }).join("") : `
          <div class="aviso aviso-info"><strong>Aún no tienes servicios instalados.</strong> Comparte tu correo (<strong>${esc(r.cuenta.email)}</strong>) con Soporte técnico: un técnico con rol Dev instalará Auditoría y/o Contabilidad para tu cuenta, después registrará tu empresa con su RFC y subirá tu e.firma.</div>
          <ol class="pasos-lista">
            <li><span class="num">1</span><span><strong>Cuenta base lista.</strong> Ya puedes configurar tu MFA y vincular tu teléfono.</span></li>
            <li><span class="num">2</span><span><strong>Servicio instalado por un Dev.</strong> Te entregan el instalador del escritorio y habilitan Auditoría y/o Contabilidad.</span></li>
            <li><span class="num">3</span><span><strong>Empresa y datos fiscales.</strong> Soporte crea tu empresa y guarda tu e.firma en la bóveda cifrada.</span></li>
            <li><span class="num">4</span><span><strong>Operación activa.</strong> Entras al escritorio con tu correo, contraseña y segundo factor; apruebas desde la PWA.</span></li>
          </ol>`}
        <details style="margin-top:14px"><summary style="cursor:pointer;color:var(--petroleo);font-weight:600">Cambiar contraseña de la cuenta base</summary>
          <form id="form-password" class="formulario-rejilla" style="margin-top:10px" novalidate>
            <label class="campo"><span>Contraseña actual</span><input name="actual" type="password" autocomplete="current-password" required></label>
            <label class="campo"><span>Contraseña nueva</span><input name="nueva" type="password" minlength="8" autocomplete="new-password" required></label>
            <div class="campo-ancho formulario-acciones"><button class="boton boton-primario boton-pequeno" type="submit">Cambiar contraseña</button></div>
          </form>
        </details>
      </section>`;
  }

  function vistaPanel() {
    const r = estado.resumen;
    const c = r.cuenta;
    return `
      <header class="barra">
        <div class="barra-marca">
          <div class="barra-logo">C</div>
          <div><strong>Mi cuenta CFDI</strong><small>Cuenta base · ${esc(r.nombre_servicio || "CFDI")}</small></div>
        </div>
        <div class="barra-derecha">
          <div class="tecnico"><strong>${esc(c.nombre)}</strong><br>${esc(c.email)}</div>
          <button type="button" class="boton boton-borde boton-pequeno" data-accion="salir">Salir</button>
        </div>
      </header>
      <div class="cuenta-envoltura">
        ${aviso()}
        <section class="tarjeta">
          <div class="cuenta-cabecera">
            <div><h2>${esc(c.nombre)}</h2><p>${esc(c.email)} · cuenta base sin datos de empresa · creada ${esc(fmtFecha(c.creado_en))}</p></div>
            <span class="etiqueta ${c.activo ? "petroleo" : "apagada"}">${c.activo ? "Cuenta activa" : "Cuenta desactivada"}</span>
          </div>
        </section>
        ${vistaSeguridad()}
        ${vistaDispositivo()}
        ${vistaServicios()}
        <p class="pie-cuenta">Esta cuenta es independiente de las empresas: sirve para Auditoría CFDI y Contabilidad CFDI.</p>
      </div>`;
  }

  function render() {
    if (estado.vista === "login") { app.innerHTML = vistaLogin(); return; }
    if (estado.vista === "registro") { app.innerHTML = vistaRegistro(); return; }
    if (!estado.resumen) { app.innerHTML = '<div class="cargando-pantalla">Cargando tu cuenta…</div>'; return; }
    app.innerHTML = vistaPanel();
  }

  // -------------------------------------------------------------- datos -----
  async function cargar() {
    estado.resumen = await api("/api/v1/cuenta/yo");
    estado.passkeys = (await api("/api/v1/cuenta/yo/passkeys")).passkeys || [];
    estado.vista = "panel";
  }
  // ------------------------------------------------------------- eventos ----
  app.addEventListener("submit", async (evento) => {
    const form = evento.target.closest("form");
    if (!form) return;
    evento.preventDefault();
    const boton = form.querySelector('button[type="submit"]');
    if (boton) boton.disabled = true;
    try {
      await manejarFormulario(form);
    } catch (e) {
      poner("error", e && e.message ? e.message : String(e));
      render();
    } finally {
      if (boton) boton.disabled = false;
    }
  });

  async function manejarFormulario(form) {
    const datos = new FormData(form);
    if (form.id === "form-login") {
      const cuerpo = {
        email: String(datos.get("email") || "").trim(),
        password: String(datos.get("password") || ""),
      };
      const codigo = String(datos.get("codigo") || "").trim();
      if (codigo) cuerpo.codigo = codigo;
      const r = await api("/api/v1/cuenta/sesiones", { method: "POST", body: JSON.stringify(cuerpo) });
      poner(null, ""); await cargar(); render(); return;
    }
    if (form.id === "form-registro") {
      const p1 = String(datos.get("password") || "");
      const p2 = String(datos.get("password2") || "");
      if (p1 !== p2) throw new Error("Las contraseñas no coinciden.");
      const r = await api("/api/v1/cuenta/registro", { method: "POST", body: JSON.stringify({
        nombre: String(datos.get("nombre") || "").trim(), email: String(datos.get("email") || "").trim(), password: p1,
      }) });
      poner("ok", "Cuenta base creada. Ahora configura tu MFA y vincula tu teléfono."); estado.vista = "panel"; await cargar(); render(); return;
    }
    if (form.id === "form-mfa") {
      const codigo = String(datos.get("codigo") || "").trim();
      await api("/api/v1/cuenta/mfa/activar", { method: "POST", body: JSON.stringify({ codigo }) });
      estado.mfa = null; poner("ok", "MFA activado. Ya puedes entrar y aprobar con códigos de tu app."); await cargar(); render(); return;
    }
    if (form.id === "form-passkey") {
      const nombre = String(datos.get("nombre") || "").trim() || "Este dispositivo";
      await registrarPasskey(nombre);
      poner("ok", "Passkey registrada en este dispositivo."); await cargar(); render(); return;
    }
    if (form.id === "form-password") {
      await api("/api/v1/cuenta/yo/password", { method: "POST", body: JSON.stringify({
        actual: String(datos.get("actual") || ""), nueva: String(datos.get("nueva") || ""),
      }) });
      poner("ok", "Contraseña actualizada. Las demás sesiones se cerraron."); render(); return;
    }
    if (form.id === "form-dispositivo") {
      const nombre = String(datos.get("nombre") || "").trim();
      if (!nombre) throw new Error("Escribe un nombre para el teléfono.");
      estado.vinculo = await api("/api/v1/cuenta/dispositivos", { method: "POST", body: JSON.stringify({ nombre, plataforma: navigator.platform || null }) });
      poner("ok", "Enlaces generados. Ábrelos en el teléfono que será el dispositivo de confianza."); await cargar(); render(); return;
    }
  }

  app.addEventListener("click", async (evento) => {
    const boton = evento.target.closest("[data-accion]");
    if (!boton) return;
    const accion = boton.dataset.accion;
    try {
      if (accion === "ir-registro") { estado.vista = "registro"; poner(null, ""); render(); return; }
      if (accion === "ir-login") { estado.vista = "login"; poner(null, ""); render(); return; }
      if (accion === "salir") {
        try { await api("/api/v1/cuenta/sesiones/actual", { method: "DELETE" }); } catch (_) { /* sesión vencida */ }
        estado.resumen = null; estado.vista = "login"; estado.mfa = null; estado.vinculo = null; poner(null, ""); render(); return;
      }
      if (accion === "passkey-login") {
        const form = document.getElementById("form-login");
        const email = form ? String(new FormData(form).get("email") || "").trim() : "";
        if (!email) throw new Error("Escribe tu correo arriba para usar tu passkey.");
        boton.disabled = true;
        const des = await api("/api/v1/cuenta/sesiones/passkey/desafio", { method: "POST", body: JSON.stringify({ email }) });
        const credential = await firmarPasskey(des.publicKey);
        const r = await api("/api/v1/cuenta/sesiones/passkey", { method: "POST", body: JSON.stringify({ email, credential }) });
        poner(null, ""); await cargar(); render(); return;
      }
      if (accion === "mfa-iniciar") {
        boton.disabled = true;
        estado.mfa = await api("/api/v1/cuenta/mfa/iniciar", { method: "POST" });
        poner(null, ""); render(); return;
      }
      if (accion === "passkey-borrar") {
        if (!window.confirm("¿Borrar la passkey «" + boton.dataset.nombre + "»? Esta acción cerrará también las sesiones de contraseña y TOTP de la cuenta, incluida la actual si entraste así; los demás equipos tendrán que volver a entrar.")) return;
        await api("/api/v1/cuenta/yo/passkeys/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        poner("ok", "Passkey borrada."); await cargar(); render(); return;
      }
      if (accion === "copiar") {
        try { await navigator.clipboard.writeText(boton.dataset.texto || ""); poner("ok", "Enlace copiado. Envíalo o ábrelo en el teléfono del responsable."); }
        catch (_) { poner("error", "No se pudo copiar solo; selecciona el enlace y cópialo a mano."); }
        render(); return;
      }
      if (accion === "vincular-faltante") {
        boton.disabled = true;
        const r = await api("/api/v1/cuenta/dispositivos/" + encodeURIComponent(boton.dataset.id) + "/vinculaciones", {
          method: "POST", body: JSON.stringify({ servicios: [boton.dataset.servicio] }),
        });
        estado.vinculo = r; poner("ok", "Enlace generado para completar la vinculación en " + (NOMBRES[boton.dataset.servicio] || boton.dataset.servicio) + "."); await cargar(); render(); return;
      }
      if (accion === "revocar-dispositivo") {
        if (!window.confirm("¿Revocar el dispositivo «" + boton.dataset.nombre + "»? Sus passkeys dejarán de servir para aprobar. Esta acción cerrará las sesiones ligadas al dispositivo y también las de contraseña y TOTP de la cuenta, incluida la actual si entraste así; los demás equipos tendrán que volver a entrar.")) return;
        await api("/api/v1/cuenta/dispositivos/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        poner("ok", "Dispositivo revocado."); await cargar(); render(); return;
      }
    } catch (e) {
      poner("error", e && e.message ? e.message : String(e));
      render();
    }
  });

  // ----------------------------------------------------------- arranque -----
  (async function iniciar() {
    try {
      await cargar();
    } catch (e) {
      if (estado.vista === "login") {
        estado.error = "";
      } else {
        estado.error = e && e.message ? e.message : "No se pudo cargar la cuenta.";
        estado.vista = "login";
      }
    }
    render();
  })();
})();
