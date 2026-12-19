/* Panel de Soporte técnico. JavaScript sin dependencias, servido por la API. */
(() => {
  "use strict";

  const CLAVE_TOKEN = "soporte_token";
  const ROLES = ["administrador", "fiscalista", "auditor", "capturista"];
  const estado = {
    token: sessionStorage.getItem(CLAVE_TOKEN) || "",
    tecnico: null,
    empresas: [],
    rfc: "",
    tab: "usuarios",
    usuarios: [],
    boveda: [],
    agentes: [],
    mensaje: null,
    claveNueva: null,
  };
  const app = document.getElementById("app");

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtFecha = (iso) => { try { return new Date(iso).toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" }); } catch (_) { return iso || ""; } };
  const empresaActual = () => estado.empresas.find((e) => e.rfc === estado.rfc) || null;

  function aviso() {
    if (!estado.mensaje) return "";
    return `<div class="aviso aviso-${estado.mensaje.tipo}">${esc(estado.mensaje.texto)}</div>`;
  }
  function ponerMensaje(tipo, texto) { estado.mensaje = texto ? { tipo, texto } : null; }

  async function api(ruta, opciones = {}) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    if (estado.token) headers.Authorization = "Bearer " + estado.token;
    const resp = await fetch(ruta, { ...opciones, headers });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      if (resp.status === 401 && !ruta.endsWith("/api/v1/soporte/sesiones")) {
        estado.token = "";
        sessionStorage.removeItem(CLAVE_TOKEN);
        estado.tecnico = null;
        ponerMensaje("info", "Tu sesión de soporte expiró. Vuelve a entrar.");
        render();
      }
      const d = datos && datos.detail;
      const msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg || JSON.stringify(x)).join("; ") : "Error " + resp.status;
      throw new Error(msg);
    }
    return datos;
  }

  function aBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let bin = "";
    const paso = 0x8000;
    for (let i = 0; i < bytes.length; i += paso) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + paso));
    return btoa(bin);
  }
  function passwordAleatoria() {
    const alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%";
    const azar = new Uint32Array(18);
    crypto.getRandomValues(azar);
    return Array.from(azar, (n) => alfabeto[n % alfabeto.length]).join("");
  }

  // ---------------------------------------------------------------- login ----
  function vistaLogin() {
    app.innerHTML = `
      <div class="login-fondo">
        <div class="login-panel">
          <div class="login-marca">
            <div class="login-logo">S</div>
            <div>
              <h1>Soporte técnico</h1>
              <p>Alta de empresas, usuarios, e.firma y claves de agente</p>
            </div>
          </div>
          <div id="login-aviso">${aviso()}</div>
          <form id="form-login" novalidate>
            <label class="campo"><span>Correo del técnico</span>
              <input type="email" name="email" autocomplete="username" placeholder="soporte@empresa.mx" required>
            </label>
            <label class="campo"><span>Contraseña</span>
              <input type="password" name="password" autocomplete="current-password" placeholder="Tu contraseña" required>
            </label>
            <label class="campo"><span>Código MFA (si tu cuenta lo pide)</span>
              <input type="text" name="codigo" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="123456">
            </label>
            <button class="boton boton-primario boton-ancho" type="submit">Entrar</button>
          </form>
          <p class="pie-panel">La cuenta de técnico se crea desde la consola con <code>api_cli.py tecnico</code>.</p>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------- principal ---
  function listaEmpresas() {
    if (!estado.empresas.length) return `<p class="vacio">Aún no hay empresas. Crea la primera con su nombre y RFC.</p>`;
    return `<div class="lista-empresas">${estado.empresas.map((e) => `
      <button type="button" class="empresa-item ${e.rfc === estado.rfc ? "activa" : ""}" data-accion="seleccionar-empresa" data-rfc="${esc(e.rfc)}">
        <span><strong>${esc(e.nombre)}</strong><small>RFC ${esc(e.rfc)}</small></span>
        <span class="conteo">${e.usuarios} usu.</span>
      </button>`).join("")}</div>`;
  }

  function vistaPrincipal() {
    const emp = empresaActual();
    app.innerHTML = `
      <header class="barra">
        <div class="barra-marca">
          <div class="barra-logo">S</div>
          <div><strong>Soporte técnico</strong><small>Panel de aprovisionamiento</small></div>
        </div>
        <div class="barra-derecha">
          <div class="tecnico"><strong>${esc(estado.tecnico.nombre)}</strong><br>${esc(estado.tecnico.email)}</div>
          <button type="button" class="boton boton-borde boton-pequeno" data-accion="cerrar-sesion">Salir</button>
        </div>
      </header>
      <div class="disposicion">
        <aside class="lateral">
          ${aviso()}
          <section class="tarjeta">
            <h2>Empresas</h2>
            <p class="subtitulo">Elige una empresa para configurarla o crea una nueva.</p>
            ${listaEmpresas()}
          </section>
          <section class="tarjeta">
            <h3>Nueva empresa</h3>
            <form id="form-empresa" novalidate>
              <label class="campo"><span>Nombre o razón social</span><input name="nombre" maxlength="200" placeholder="Empresa de ejemplo SA de CV" required></label>
              <label class="campo"><span>RFC</span><input name="rfc" maxlength="13" placeholder="AAA010101AA1" autocapitalize="characters" required></label>
              <button class="boton boton-petroleo boton-ancho" type="submit">Crear empresa</button>
            </form>
          </section>
        </aside>
        <main>${emp ? vistaEmpresa(emp) : `<section class="tarjeta"><h2>Bienvenido, ${esc(estado.tecnico.nombre)}</h2>
          <p class="subtitulo">Selecciona una empresa de la izquierda o crea una nueva. El usuario final solo abrirá el escritorio e iniciará sesión con lo que dejes configurado aquí.</p>
          <p class="vacio">Aquí se dan de alta usuarios, se guarda la e.firma en la bóveda y se generan claves para agentes CLI.</p></section>`}</main>
      </div>`;
  }

  function vistaEmpresa(emp) {
    return `
      <section class="tarjeta">
        <div class="cabecera-empresa">
          <h2>${esc(emp.nombre)} <span class="rfc">${esc(emp.rfc)}</span></h2>
        </div>
        <div class="pestanas" role="tablist">
          ${[["usuarios", "Usuarios"], ["fiel", "e.firma y bóveda"], ["agentes", "Agentes CLI"]].map(([id, txt]) =>
            `<button type="button" role="tab" aria-selected="${estado.tab === id}" class="pestana ${estado.tab === id ? "activa" : ""}" data-accion="tab" data-tab="${id}">${txt}</button>`).join("")}
        </div>
        ${estado.tab === "usuarios" ? panelUsuarios() : estado.tab === "fiel" ? panelFiel(emp) : panelAgentes(emp)}
      </section>`;
  }

  function panelUsuarios() {
    return `
      <div class="bloque">
        <h3>Nuevo usuario</h3>
        <form id="form-usuario" class="formulario-rejilla" novalidate>
          <label class="campo"><span>Correo</span><input name="email" type="email" placeholder="ana@empresa.mx" required></label>
          <label class="campo"><span>Nombre</span><input name="nombre" maxlength="200" placeholder="Ana Pérez" required></label>
          <label class="campo"><span>Rol</span><select name="rol">${ROLES.map((r) => `<option value="${r}">${r[0].toUpperCase() + r.slice(1)}</option>`).join("")}</select></label>
          <label class="campo"><span>Contraseña inicial</span>
            <span style="display:flex;gap:6px"><input name="password" id="nuevo-password" minlength="8" maxlength="256" placeholder="Mínimo 8 caracteres" autocomplete="off" required>
            <button type="button" class="boton boton-borde boton-pequeno" data-accion="generar-password" title="Generar contraseña">Generar</button></span>
          </label>
          <div class="campo-ancho formulario-acciones"><button class="boton boton-primario" type="submit">Crear usuario</button></div>
        </form>
      </div>
      <div class="bloque">
        <h3>Usuarios de la empresa</h3>
        ${estado.usuarios.length ? `<div class="tabla-envoltura"><table>
          <thead><tr><th>Correo</th><th>Nombre</th><th>Rol</th><th>MFA</th><th>Estado</th><th>Acciones</th></tr></thead>
          <tbody>${estado.usuarios.map((u) => `<tr>
            <td>${esc(u.email)}</td><td>${esc(u.nombre)}</td>
            <td><span class="etiqueta">${esc(u.rol)}</span></td>
            <td>${u.mfa_activo ? '<span class="etiqueta petroleo">Activo</span>' : '<span class="etiqueta apagada">Sin MFA</span>'}</td>
            <td>${u.activo ? '<span class="etiqueta petroleo">Activo</span>' : '<span class="etiqueta apagada">Inactivo</span>'}</td>
            <td><div class="acciones-fila">
              <button type="button" class="boton boton-borde boton-pequeno" data-accion="restablecer" data-id="${esc(u.id)}" data-email="${esc(u.email)}">Restablecer contraseña</button>
              <button type="button" class="boton boton-borde boton-pequeno" data-accion="alternar-usuario" data-id="${esc(u.id)}" data-activo="${u.activo ? "1" : "0"}">${u.activo ? "Desactivar" : "Activar"}</button>
            </div></td>
          </tr>`).join("")}</tbody></table></div>` : `<p class="vacio">Todavía no hay usuarios en esta empresa.</p>`}
      </div>`;
  }

  function panelFiel(emp) {
    const fiel = estado.boveda.find((s) => s.tipo === "fiel");
    const otros = estado.boveda.filter((s) => s.tipo !== "fiel");
    const meta = (fiel && fiel.metadata) || {};
    return `
      <div class="bloque">
        <h3>e.firma de la empresa</h3>
        <p class="subtitulo">Sube el certificado (.cer), la llave privada (.key) y su contraseña. Se valida contra el RFC ${esc(emp.rfc)} y se guarda cifrada en la bóveda; la contraseña nunca se guarda en la bitácora ni se vuelve a mostrar.</p>
        ${fiel ? `<div class="aviso aviso-ok">e.firma cargada: <strong>${esc(fiel.nombre)}</strong>, huella ${esc(String(fiel.huella_sha256).slice(0, 16))}…</div>
          <div class="detalle-fiel">
            <div><span>Titular</span><strong>${esc(meta.titular || "—")}</strong></div>
            <div><span>RFC</span><strong>${esc(meta.rfc || emp.rfc)}</strong></div>
            <div><span>Número de certificado</span><strong>${esc(meta.numero_certificado || "—")}</strong></div>
            <div><span>Vigente hasta</span><strong>${esc(fmtFecha(meta.vigente_hasta))}</strong></div>
            <div><span>Cargada el</span><strong>${esc(fmtFecha(fiel.actualizado_en))}</strong></div>
          </div>` : `<p class="vacio">Esta empresa aún no tiene e.firma en la bóveda.</p>`}
      </div>
      <div class="bloque">
        <h3>${fiel ? "Reemplazar e.firma" : "Cargar e.firma"}</h3>
        <form id="form-fiel" class="formulario-rejilla" novalidate>
          <label class="campo"><span>Certificado (.cer)</span><input type="file" name="cer" accept=".cer,.der,.pem" required></label>
          <label class="campo"><span>Llave privada (.key)</span><input type="file" name="key" accept=".key,.pem" required></label>
          <label class="campo"><span>Contraseña de la llave</span><input type="password" name="password" autocomplete="off" placeholder="Contraseña de la e.firma" required></label>
          <div class="campo-ancho formulario-acciones">
            <button class="boton boton-primario" type="submit">${fiel ? "Reemplazar e.firma" : "Guardar e.firma en la bóveda"}</button>
            ${fiel ? `<button class="boton boton-peligro" type="button" data-accion="borrar-fiel">Borrar e.firma</button>` : ""}
          </div>
        </form>
      </div>
      ${otros.length ? `<div class="bloque"><h3>Otros secretos en la bóveda</h3>
        <div class="tabla-envoltura"><table><thead><tr><th>Tipo</th><th>Nombre</th><th>Actualizado</th></tr></thead>
        <tbody>${otros.map((s) => `<tr><td><span class="etiqueta champan">${esc(s.tipo)}</span></td><td>${esc(s.nombre)}</td><td>${esc(fmtFecha(s.actualizado_en))}</td></tr>`).join("")}</tbody></table></div></div>` : ""}`;
  }

  function panelAgentes(emp) {
    const nueva = estado.claveNueva;
    return `
      ${nueva ? `<div class="clave-nueva">
        <strong>Clave del agente «${esc(nueva.nombre)}»</strong>
        <p>Esta clave se muestra una sola vez. Cópiala y entrégala al agente o guárdala en tu gestor de secretos; no se puede recuperar después.</p>
        <div class="clave-caja"><code id="clave-agente">${esc(nueva.clave)}</code>
        <button type="button" class="boton boton-petroleo boton-pequeno" data-accion="copiar-clave">Copiar</button></div>
      </div>` : ""}
      <div class="bloque">
        <h3>Nueva clave de agente CLI</h3>
        <p class="subtitulo">Un agente con esta clave puede leer facturas y verdad de ${esc(emp.nombre)} y pedir acciones que un responsable humano debe aprobar desde la app de aprobaciones.</p>
        <form id="form-agente" class="formulario-rejilla" novalidate>
          <label class="campo"><span>Nombre del agente</span><input name="nombre" maxlength="120" placeholder="Agente de compras" required></label>
          <label class="campo"><span>Descripción (opcional)</span><input name="descripcion" maxlength="500" placeholder="Para qué lo usa el equipo"></label>
          <div class="campo-ancho formulario-acciones"><button class="boton boton-primario" type="submit">Generar clave</button></div>
        </form>
      </div>
      <div class="bloque">
        <h3>Agentes de la empresa</h3>
        ${estado.agentes.length ? `<div class="tabla-envoltura"><table>
          <thead><tr><th>Nombre</th><th>Descripción</th><th>Estado</th><th>Último uso</th><th>Acciones</th></tr></thead>
          <tbody>${estado.agentes.map((a) => `<tr>
            <td><strong>${esc(a.nombre)}</strong></td>
            <td>${esc(a.descripcion || "—")}</td>
            <td>${a.revocado_en ? '<span class="etiqueta apagada">Revocado</span>' : '<span class="etiqueta petroleo">Activo</span>'}</td>
            <td>${a.ultimo_uso_en ? esc(fmtFecha(a.ultimo_uso_en)) : "Nunca"}</td>
            <td>${a.revocado_en ? "" : `<button type="button" class="boton boton-peligro boton-pequeno" data-accion="revocar-agente" data-id="${esc(a.id)}" data-nombre="${esc(a.nombre)}">Revocar</button>`}</td>
          </tr>`).join("")}</tbody></table></div>` : `<p class="vacio">Todavía no hay claves de agente para esta empresa.</p>`}
      </div>`;
  }

  function render() {
    if (!estado.tecnico) { vistaLogin(); return; }
    vistaPrincipal();
  }

  // ---------------------------------------------------------------- datos ----
  async function cargarEmpresas() {
    const datos = await api("/api/v1/soporte/empresas");
    estado.empresas = datos.empresas || [];
  }
  async function cargarEmpresa(rfc) {
    const base = "/api/v1/soporte/empresas/" + encodeURIComponent(rfc);
    const [usuarios, boveda, agentes] = await Promise.all([
      api(base + "/usuarios"),
      api(base + "/boveda"),
      api(base + "/agentes"),
    ]);
    estado.usuarios = usuarios.usuarios || [];
    estado.boveda = boveda.secretos || [];
    estado.agentes = agentes.agentes || [];
  }
  async function seleccionarEmpresa(rfc) {
    estado.rfc = rfc;
    estado.claveNueva = null;
    estado.tab = "usuarios";
    ponerMensaje(null, "");
    try { await cargarEmpresa(rfc); } catch (e) { ponerMensaje("error", e.message); }
    render();
  }
  async function refrescarEmpresaActual() {
    if (estado.rfc) await cargarEmpresa(estado.rfc);
    await cargarEmpresas();
  }

  // -------------------------------------------------------------- eventos ----
  app.addEventListener("submit", async (evento) => {
    const form = evento.target.closest("form");
    if (!form) return;
    evento.preventDefault();
    const boton = form.querySelector('button[type="submit"]');
    if (boton) boton.disabled = true;
    try {
      await manejarFormulario(form);
    } catch (e) {
      ponerMensaje("error", e.message);
      const avisoLogin = document.getElementById("login-aviso");
      if (form.id === "form-login" && avisoLogin) avisoLogin.innerHTML = aviso();
      else render();
    } finally {
      if (boton) boton.disabled = false;
    }
  });

  async function manejarFormulario(form) {
    const datos = new FormData(form);
    if (form.id === "form-login") {
      const cuerpo = { email: String(datos.get("email") || "").trim(), password: String(datos.get("password") || "") };
      const codigo = String(datos.get("codigo") || "").trim();
      if (codigo) cuerpo.codigo = codigo;
      const r = await api("/api/v1/soporte/sesiones", { method: "POST", body: JSON.stringify(cuerpo) });
      estado.token = r.token;
      sessionStorage.setItem(CLAVE_TOKEN, r.token);
      estado.tecnico = r.tecnico;
      ponerMensaje(null, "");
      await cargarEmpresas();
      render();
      return;
    }
    if (form.id === "form-empresa") {
      const r = await api("/api/v1/soporte/empresas", { method: "POST", body: JSON.stringify({ nombre: String(datos.get("nombre") || "").trim(), rfc: String(datos.get("rfc") || "").trim().toUpperCase() }) });
      await cargarEmpresas();
      await seleccionarEmpresa(r.empresa.rfc);
      ponerMensaje("ok", "Empresa creada. Ahora crea sus usuarios y sube su e.firma.");
      render();
      return;
    }
    if (form.id === "form-usuario") {
      const rfc = estado.rfc;
      await api("/api/v1/soporte/empresas/" + encodeURIComponent(rfc) + "/usuarios", {
        method: "POST",
        body: JSON.stringify({
          email: String(datos.get("email") || "").trim(),
          nombre: String(datos.get("nombre") || "").trim(),
          rol: String(datos.get("rol") || ""),
          password: String(datos.get("password") || ""),
        }),
      });
      await refrescarEmpresaActual();
      ponerMensaje("ok", "Usuario creado. Ya puede iniciar sesión con su correo y esa contraseña.");
      render();
      return;
    }
    if (form.id === "form-fiel") {
      const cer = form.querySelector('input[name="cer"]').files[0];
      const key = form.querySelector('input[name="key"]').files[0];
      const password = String(datos.get("password") || "");
      if (!cer || !key || !password) throw new Error("Elige el .cer, el .key y escribe la contraseña de la e.firma.");
      const [cerBuf, keyBuf] = await Promise.all([cer.arrayBuffer(), key.arrayBuffer()]);
      await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/boveda/fiel", {
        method: "PUT",
        body: JSON.stringify({ cer_base64: aBase64(cerBuf), key_base64: aBase64(keyBuf), password }),
      });
      await refrescarEmpresaActual();
      ponerMensaje("ok", "e.firma validada y guardada cifrada en la bóveda de la empresa.");
      render();
      return;
    }
    if (form.id === "form-agente") {
      const r = await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/agentes", {
        method: "POST",
        body: JSON.stringify({ nombre: String(datos.get("nombre") || "").trim(), descripcion: String(datos.get("descripcion") || "").trim() || null }),
      });
      estado.claveNueva = { nombre: r.agente.nombre, clave: r.clave };
      await refrescarEmpresaActual();
      ponerMensaje("ok", "Clave de agente generada.");
      render();
      return;
    }
  }

  app.addEventListener("click", async (evento) => {
    const boton = evento.target.closest("[data-accion]");
    if (!boton) return;
    const accion = boton.dataset.accion;
    try {
      if (accion === "seleccionar-empresa") { await seleccionarEmpresa(boton.dataset.rfc); return; }
      if (accion === "tab") { estado.tab = boton.dataset.tab; ponerMensaje(null, ""); render(); return; }
      if (accion === "cerrar-sesion") {
        try { await api("/api/v1/soporte/sesiones/actual", { method: "DELETE" }); } catch (_) { /* sesión ya vencida */ }
        estado.token = ""; sessionStorage.removeItem(CLAVE_TOKEN); estado.tecnico = null; estado.rfc = ""; ponerMensaje(null, "");
        render(); return;
      }
      if (accion === "generar-password") {
        const input = document.getElementById("nuevo-password");
        if (input) { input.value = passwordAleatoria(); input.focus(); }
        return;
      }
      if (accion === "alternar-usuario") {
        const activo = boton.dataset.activo === "1";
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/usuarios/" + encodeURIComponent(boton.dataset.id), {
          method: "PATCH", body: JSON.stringify({ activo: !activo }),
        });
        await refrescarEmpresaActual();
        ponerMensaje("ok", activo ? "Usuario desactivado; sus sesiones quedaron cerradas." : "Usuario activado.");
        render(); return;
      }
      if (accion === "restablecer") {
        let pwd = window.prompt("Nueva contraseña para " + boton.dataset.email + " (mínimo 8 caracteres).\nDéjala vacía para generar una automáticamente:", "");
        if (pwd === null) return;
        pwd = pwd.trim();
        let generada = false;
        if (!pwd) { pwd = passwordAleatoria(); generada = true; }
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/usuarios/" + encodeURIComponent(boton.dataset.id) + "/password", {
          method: "POST", body: JSON.stringify({ password: pwd }),
        });
        if (generada) window.alert("Contraseña nueva para " + boton.dataset.email + ":\n\n" + pwd + "\n\nCópiala ahora; no se volverá a mostrar.");
        ponerMensaje("ok", "Contraseña restablecida; las sesiones abiertas de ese usuario se cerraron.");
        render(); return;
      }
      if (accion === "borrar-fiel") {
        if (!window.confirm("¿Borrar la e.firma de la bóveda de esta empresa? El SAT dejará de poder usarla hasta que se cargue otra.")) return;
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/boveda/fiel", { method: "DELETE" });
        await refrescarEmpresaActual();
        ponerMensaje("ok", "e.firma borrada de la bóveda.");
        render(); return;
      }
      if (accion === "copiar-clave") {
        const texto = estado.claveNueva ? estado.claveNueva.clave : "";
        try { await navigator.clipboard.writeText(texto); ponerMensaje("ok", "Clave copiada al portapapeles. Entrégala al agente por un canal seguro."); }
        catch (_) { ponerMensaje("info", "No se pudo copiar sola; selecciónala y cópiala a mano."); }
        render(); return;
      }
      if (accion === "revocar-agente") {
        if (!window.confirm("¿Revocar la clave del agente «" + boton.dataset.nombre + "»? Sus solicitudes pendientes también se revocan.")) return;
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.rfc) + "/agentes/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        await refrescarEmpresaActual();
        ponerMensaje("ok", "Agente revocado. Su clave ya no sirve.");
        render(); return;
      }
    } catch (e) {
      ponerMensaje("error", e.message);
      render();
    }
  });

  // ------------------------------------------------------------- arranque ----
  (async function iniciar() {
    if (!estado.token) { render(); return; }
    try {
      const yo = await api("/api/v1/soporte/yo");
      estado.tecnico = yo.tecnico;
      await cargarEmpresas();
      render();
    } catch (_) {
      estado.token = ""; sessionStorage.removeItem(CLAVE_TOKEN); estado.tecnico = null;
      render();
    }
  })();
})();
