/* Panel de Soporte técnico: alta guiada en el orden correcto.
   Cuenta base → autenticación y teléfono de confianza → servicios (rol Dev) →
   empresa y datos fiscales → activar operación. JavaScript sin dependencias. */
(() => {
  "use strict";

  const CLAVE_TOKEN = "soporte_token";
  const ROLES = ["administrador", "fiscalista", "auditor", "capturista"];
  const SERVICIOS = [
    { id: "auditoria", nombre: "Auditoría CFDI", desc: "Facturas, excepciones, IVA, banco, fuente de verdad y puente." },
    { id: "contabilidad", nombre: "Contabilidad CFDI", desc: "Catálogo de cuentas, clasificación, pólizas, resultados y alertas." },
  ];
  const NOMBRES_SERVICIO = { auditoria: "Auditoría CFDI", contabilidad: "Contabilidad CFDI" };
  const ROL_TECNICO = { soporte: "Soporte", dev: "Dev", admin: "Admin (soporte + dev)" };
  const PASOS = [
    ["cuenta", "1. Cuenta base"],
    ["acceso", "2. Acceso y teléfono"],
    ["servicios", "3. Servicios"],
    ["empresa", "4. Empresa y e.firma"],
    ["operacion", "5. Operación"],
  ];
  const estado = {
    token: sessionStorage.getItem(CLAVE_TOKEN) || "",
    tecnico: null,
    puedeInstalar: false,
    cuentas: [],
    cuentaId: "",
    detalle: null,
    paso: "cuenta",
    subTab: "fiel",
    empresaRfc: "",
    usuarios: [],
    boveda: [],
    agentes: [],
    vinculo: null,
    mensaje: null,
    claveNueva: null,
    actualizadoEn: null,
    empresasExistentes: [],
  };
  const app = document.getElementById("app");

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtFecha = (iso) => { try { return new Date(iso).toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" }); } catch (_) { return iso || ""; } };
  const fmtHora = (fecha) => { try { return (fecha instanceof Date ? fecha : new Date(fecha)).toLocaleTimeString("es-MX", { hour: "2-digit", minute: "2-digit", second: "2-digit" }); } catch (_) { return ""; } };
  const srvActual = () => (estado.detalle && estado.detalle.servicio_actual) || "auditoria";
  const empresaSeleccionada = () => {
    if (!estado.detalle) return null;
    const m = (estado.detalle.membresias || []).find((x) => x.servicio === srvActual() && x.empresa && x.empresa.rfc === estado.empresaRfc);
    return m ? { nombre: m.empresa.nombre, rfc: m.empresa.rfc } : null;
  };

  function aviso() {
    if (!estado.mensaje) return "";
    return `<div class="aviso aviso-${estado.mensaje.tipo}">${esc(estado.mensaje.texto)}</div>`;
  }
  function ponerMensaje(tipo, texto) { estado.mensaje = texto ? { tipo, texto } : null; }

  async function api(ruta, opciones = {}) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    if (estado.token) headers.Authorization = "Bearer " + estado.token;
    const resp = await fetch(ruta, { ...opciones, cache: opciones.cache || "no-store", headers });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      if (resp.status === 401 && !ruta.endsWith("/api/v1/soporte/sesiones")) {
        estado.token = ""; sessionStorage.removeItem(CLAVE_TOKEN); estado.tecnico = null; estado.detalle = null; estado.cuentaId = "";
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
              <p>Alta guiada: cuenta base, teléfono de confianza, servicios, empresa y operación</p>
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
          <p class="pie-panel">La cuenta de técnico se crea desde la consola con <code>api_cli.py tecnico --rol soporte|dev|admin</code>. Solo <strong>Dev</strong> o <strong>Admin</strong> instalan servicios.</p>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------- principal ---
  function listaCuentas() {
    if (!estado.cuentas.length) return `<p class="vacio">Aún no hay cuentas base. Crea la primera con nombre, correo y contraseña.</p>`;
    return `<div class="lista-empresas">${estado.cuentas.map((c) => {
      const servs = (c.servicios || []).map((s) => {
        const [id, est] = String(s).split(":");
        return `<span class="etiqueta ${est === "operativo" ? "petroleo" : "apagada"}">${esc(NOMBRES_SERVICIO[id] || id)}${est === "operativo" ? " ✓" : ""}</span>`;
      }).join(" ");
      return `
      <button type="button" class="empresa-item ${c.id === estado.cuentaId ? "activa" : ""}" data-accion="seleccionar-cuenta" data-id="${esc(c.id)}">
        <span><strong>${esc(c.nombre)}</strong><small>${esc(c.email)}</small><small style="margin-top:3px;display:flex;flex-wrap:wrap;gap:4px">${servs || "Sin servicios"}</small></span>
        <span class="conteo">${c.activo ? "Activa" : "Inactiva"}</span>
      </button>`;
    }).join("")}</div>`;
  }

  function vistaPrincipal() {
    app.innerHTML = `
      <header class="barra">
        <div class="barra-marca">
          <div class="barra-logo">S</div>
          <div><strong>Soporte técnico</strong><small>Cuenta base → acceso → servicio → empresa → operación</small></div>
        </div>
        <div class="barra-derecha">
          <div class="tecnico"><strong>${esc(estado.tecnico.nombre)}</strong><br>${esc(estado.tecnico.email)} · ${esc(ROL_TECNICO[estado.tecnico.rol] || estado.tecnico.rol)}</div>
          <button type="button" class="boton boton-borde boton-pequeno" data-accion="cerrar-sesion">Salir</button>
        </div>
      </header>
      <div class="disposicion">
        <aside class="lateral">
          ${aviso()}
          <section class="tarjeta">
            <h2>Cuentas base</h2>
            <p class="subtitulo">La persona primero; sin empresa ni datos fiscales. Elige una cuenta para continuar su alta.</p>
            ${listaCuentas()}
          </section>
          <section class="tarjeta">
            <h3>Nueva cuenta base</h3>
            <form id="form-cuenta" novalidate>
              <label class="campo"><span>Nombre completo</span><input name="nombre" maxlength="200" placeholder="Ana Pérez" required></label>
              <label class="campo"><span>Correo</span><input name="email" type="email" maxlength="320" placeholder="ana@empresa.mx" required></label>
              <label class="campo"><span>Contraseña inicial</span>
                <span style="display:flex;gap:6px"><input name="password" id="nueva-password" minlength="8" maxlength="256" placeholder="Mínimo 8 caracteres" autocomplete="off" required>
                <button type="button" class="boton boton-borde boton-pequeno" data-accion="generar-password" title="Generar contraseña">Generar</button></span>
              </label>
              <button class="boton boton-petroleo boton-ancho" type="submit">Crear cuenta base</button>
            </form>
            <p class="pie-panel" style="text-align:left;margin-top:10px">La persona puede configurar su MFA, passkeys y teléfono en <a href="/cuenta/" target="_blank" rel="noopener">Mi cuenta</a>.</p>
          </section>
        </aside>
        <main>${estado.detalle ? vistaCuenta(estado.detalle) : vistaBienvenida()}</main>
      </div>`;
  }

  function vistaBienvenida() {
    return `
      <section class="tarjeta">
        <h2>Bienvenido, ${esc(estado.tecnico.nombre)}</h2>
        <p class="subtitulo">Este es el orden correcto del alta. No empieces por la empresa: primero la persona, su acceso y su teléfono de confianza.</p>
        <ol class="pasos-lista">
          <li><span class="num">1</span><span><strong>Cuenta base.</strong> Nombre, correo y contraseña. Sin RFC ni datos de empresa. La persona configura su MFA y passkeys en <em>Mi cuenta</em>.</span></li>
          <li><span class="num">2</span><span><strong>Dispositivo de confianza.</strong> Genera un enlace de un solo uso; el responsable lo abre en su teléfono y activa la biometría. Ese teléfono quedará dado de alta en las PWAs de aprobaciones de los servicios instalados.</span></li>
          <li><span class="num">3</span><span><strong>Servicios (rol Dev).</strong> Un técnico con rol <strong>Dev</strong> o <strong>Admin</strong> instala Auditoría y/o Contabilidad para esa cuenta y le entrega el instalador del escritorio.</span></li>
          <li><span class="num">4</span><span><strong>Empresa y datos fiscales.</strong> Con el servicio instalado se crea la empresa (RFC), se vincula la cuenta con su rol y se sube la e.firma a la bóveda cifrada.</span></li>
          <li><span class="num">5</span><span><strong>Operación.</strong> Cuando la lista de verificación está completa se activa el servicio y el usuario empieza a trabajar en el escritorio y en la PWA.</span></li>
        </ol>
        <p class="vacio" style="margin-top:14px">Selecciona una cuenta de la izquierda o crea la primera. Tu rol actual: <strong>${esc(ROL_TECNICO[estado.tecnico.rol] || estado.tecnico.rol)}</strong>${estado.puedeInstalar ? " (puedes instalar servicios)." : " (no puedes instalar servicios; pide apoyo a un Dev)."}</p>
      </section>`;
  }

  function botonPaso(id, texto, hecho, activo) {
    return `<button type="button" class="paso-btn ${activo ? "activo" : ""} ${hecho ? "hecho" : ""}" data-accion="paso" data-paso="${id}">
      <span class="num">${hecho ? "✓" : texto.split(".")[0]}</span><span>${esc(texto.replace(/^\d+\.\s*/, ""))}</span></button>`;
  }

  function vistaCuenta(d) {
    const c = d.cuenta;
    const cl = d.checklist || { pasos: {} };
    const p = cl.pasos || {};
    const servicios = d.servicios || [];
    const tieneActual = servicios.some((s) => s.servicio === d.servicio_actual);
    const pasosHtml = [
      botonPaso("cuenta", "1. Cuenta base", true, estado.paso === "cuenta"),
      botonPaso("acceso", "2. Acceso y teléfono", p.autenticacion && p.autenticacion.ok && p.dispositivo_confiable && p.dispositivo_confiable.ok, estado.paso === "acceso"),
      botonPaso("servicios", "3. Servicios", servicios.length > 0, estado.paso === "servicios"),
      botonPaso("empresa", "4. Empresa y e.firma", p.empresa_vinculada && p.empresa_vinculada.ok && p.datos_fiscales && p.datos_fiscales.ok, estado.paso === "empresa"),
      botonPaso("operacion", "5. Operación", d.operativo === true, estado.paso === "operacion"),
    ].join("");
    return `
      <section class="tarjeta">
        <div class="cabecera-empresa">
          <div>
            <h2>${esc(c.nombre)} <span class="rfc">${esc(c.email)}</span></h2>
            <p class="subtitulo" style="margin:4px 0 0">Cuenta base ${c.activo ? "activa" : "desactivada"} · creada ${esc(fmtFecha(c.creado_en))} · ${d.operativo ? '<strong style="color:var(--ok)">Operación activa en ' + esc(d.nombre_servicio) + "</strong>" : "Setup en curso"}</p>
          </div>
          <div style="display:flex;flex-direction:column;align-items:flex-end;gap:6px">
            <span class="etiqueta ${c.activo ? "petroleo" : "apagada"}">${c.activo ? "Cuenta activa" : "Cuenta desactivada"}</span>
            <button type="button" class="boton boton-borde boton-pequeno" data-accion="actualizar" title="Volver a consultar el estado de esta cuenta">Actualizar datos</button>
            <small class="subtitulo" style="margin:0">${estado.actualizadoEn ? "Actualizado " + esc(fmtHora(estado.actualizadoEn)) : ""}</small>
          </div>
        </div>
        <div class="progreso" role="tablist">${pasosHtml}</div>
        ${estado.paso === "cuenta" ? panelCuenta(d) : estado.paso === "acceso" ? panelAcceso(d) : estado.paso === "servicios" ? panelServicios(d) : estado.paso === "empresa" ? panelEmpresa(d) : panelOperacion(d)}
      </section>`;
  }

  function panelCuenta(d) {
    const c = d.cuenta;
    return `
      <div class="bloque">
        <h3>Datos de la cuenta base</h3>
        <p class="subtitulo">Estos son los únicos datos que existen antes de instalar un servicio y dar de alta una empresa. La persona inicia sesión con su correo, contraseña y segundo factor; no se piden RFC ni datos de empresa en el acceso.</p>
        <div class="detalle-fiel">
          <div><span>Nombre</span><strong>${esc(c.nombre)}</strong></div>
          <div><span>Correo</span><strong>${esc(c.email)}</strong></div>
          <div><span>MFA</span><strong>${c.mfa_activo ? "Activo (TOTP)" : "Sin activar"}</strong></div>
          <div><span>Passkeys y dispositivos</span><strong>${c.credenciales} credencial(es)</strong></div>
          <div><span>Creada</span><strong>${esc(fmtFecha(c.creado_en))}</strong></div>
        </div>
        <div class="acciones-fila" style="margin-top:14px">
          <button type="button" class="boton boton-borde boton-pequeno" data-accion="cuenta-password" data-email="${esc(c.email)}">Restablecer contraseña</button>
          <button type="button" class="boton boton-borde boton-pequeno" data-accion="cuenta-activo" data-activo="${c.activo ? "1" : "0"}">${c.activo ? "Desactivar cuenta" : "Activar cuenta"}</button>
          ${estado.tecnico && estado.tecnico.rol === "admin" ? `<button type="button" class="boton boton-peligro boton-pequeno" data-accion="cuenta-eliminar" data-email="${esc(c.email)}">Eliminar cuenta</button>` : ""}
          <a class="boton boton-borde boton-pequeno" href="/cuenta/" target="_blank" rel="noopener">Abrir Mi cuenta</a>
        </div>
        <p class="biometria-nota" style="margin-top:12px">Eliminar la cuenta borra su acceso, MFA, passkeys y sesiones. Las empresas, su e.firma y sus agentes no se borran: quedan libres para vincularlas a otra cuenta.</p>
        <p class="biometria-nota" style="margin-top:12px">El MFA y las passkeys se configuran en la cuenta base (el usuario desde <strong>Mi cuenta</strong>, o tú restableciendo su contraseña y pidiéndole que entre). El backend exige el segundo factor al entrar y al aprobar.</p>
      </div>
      <div class="acciones-fila">
        <button type="button" class="boton boton-primario" data-accion="paso" data-paso="acceso">Siguiente: acceso y teléfono →</button>
      </div>`;
  }

  function panelAcceso(d) {
    const p = d.checklist.pasos;
    const servicios = d.servicios || [];
    const dispositivos = d.dispositivos || [];
    const v = estado.vinculo;
    const etiqueta = (ok, txtOk, txtNo) => ok ? `<span class="etiqueta petroleo">${esc(txtOk)}</span>` : `<span class="etiqueta apagada">${esc(txtNo)}</span>`;
    return `
      <div class="bloque">
        <h3>Autenticación de la cuenta</h3>
        <div class="seguridad-fila">
          <div><strong>MFA con app autenticadora ${etiqueta(d.cuenta.mfa_activo, "Activo", "Sin activar")}</strong><small>${esc(p.autenticacion.detalle)}</small></div>
          ${d.cuenta.mfa_activo ? "" : `<a class="boton boton-borde boton-pequeno" href="/cuenta/" target="_blank" rel="noopener">${d.cuenta.credenciales > 0 ? "Activar MFA en Mi cuenta" : "Configurar en Mi cuenta"}</a>`}
        </div>
        <div class="seguridad-fila">
          <div><strong>Passkeys y dispositivos de confianza</strong><small>${d.cuenta.credenciales} credencial(es) registradas en cuentas base.</small></div>
        </div>
        ${!d.cuenta.mfa_activo && d.cuenta.credenciales > 0 ? `<p class="biometria-nota">El paso ya está en verde por la passkey; el MFA con app es independiente. Si acabas de activarlo con QR y aquí sigue «Sin activar», confirma que entraste con <strong>${esc(d.cuenta.email)}</strong> en Mi cuenta o en la PWA y pulsa <strong>Actualizar datos</strong>.</p>` : ""}
      </div>
      <div class="bloque">
        <h3>Dispositivo de confianza (teléfono del responsable)</h3>
        <p class="subtitulo">Da de alta el teléfono que aprobará en las PWAs. Se vincula con un enlace de un solo uso que vence en 15 minutos; al abrirlo en el teléfono se registra su biometría o passkey. Un mismo teléfono puede cubrir Auditoría y Contabilidad: se genera un enlace por cada servicio instalado.</p>
        ${servicios.length === 0 ? `<div class="aviso aviso-info">Aún no hay servicios instalados para esta cuenta. Puedes vincular el teléfono ahora para ${esc(NOMBRES_SERVICIO[srvActual()])}; cuando instales el otro servicio podrás generar el enlace faltante para el mismo teléfono.</div>` : ""}
        <form id="form-vinculo" class="form-linea" novalidate>
          <input name="nombre" maxlength="80" value="Teléfono del responsable" placeholder="Nombre del teléfono" required>
          <button class="boton boton-primario" type="submit">Generar enlaces de vinculación</button>
        </form>
        ${v ? `
          <div class="clave-nueva" style="margin-top:12px">
            <strong>Enlaces para «${esc(v.dispositivo)}»</strong>
            <p>Envíalos o ábrelos en el mismo teléfono, uno por cada servicio. Vencen el ${esc(fmtFecha(v.expira_en))} y sirven una sola vez.</p>
            ${Object.entries(v.enlaces).map(([servicio, enlace]) => `
              <div class="enlace-caja">
                <code>${esc(enlace)}</code>
                <button type="button" class="boton boton-petroleo boton-pequeno" data-accion="copiar-texto" data-texto="${esc(enlace)}">Copiar</button>
                <span class="etiqueta">${esc(NOMBRES_SERVICIO[servicio] || servicio)}</span>
              </div>`).join("")}
            <p style="margin:8px 0 0;font-size:12.5px">${esc(v.instrucciones || "")}</p>
          </div>` : ""}
        <div style="margin-top:14px">
          ${dispositivos.length ? dispositivos.map((disp) => `
            <div class="seguridad-fila">
              <div>
                <strong>${esc(disp.nombre)} ${disp.confiable ? '<span class="etiqueta petroleo">Confiable</span>' : '<span class="etiqueta apagada">Vinculación incompleta</span>'}</strong>
                <small>${disp.vinculado_en ? "Vinculado " + esc(fmtFecha(disp.vinculado_en)) : "Esperando que se abra el enlace en el teléfono"}${disp.ultimo_uso_en ? " · último uso " + esc(fmtFecha(disp.ultimo_uso_en)) : ""}</small>
                <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">
                  ${(disp.servicios_requeridos || []).map((s) => {
                    const cubierto = disp.servicios && disp.servicios[s] && disp.servicios[s].vinculado;
                    return `<span style="display:inline-flex;gap:6px;align-items:center">${cubierto ? `<span class="etiqueta petroleo">${esc(NOMBRES_SERVICIO[s] || s)} ✓</span>` : `<span class="etiqueta apagada">${esc(NOMBRES_SERVICIO[s] || s)} pendiente</span><button type="button" class="boton boton-borde boton-pequeno" data-accion="vinculo-faltante" data-id="${esc(disp.id)}" data-servicio="${esc(s)}">Generar enlace</button>`}</span>`;
                  }).join("")}
                </div>
              </div>
              <button type="button" class="boton boton-peligro boton-pequeno" data-accion="revocar-dispositivo" data-id="${esc(disp.id)}" data-nombre="${esc(disp.nombre)}">Revocar</button>
            </div>`).join("") : '<p class="vacio">Todavía no hay un teléfono de confianza vinculado para esta cuenta.</p>'}
        </div>
      </div>
      <div class="acciones-fila">
        <button type="button" class="boton boton-borde" data-accion="paso" data-paso="cuenta">← Cuenta base</button>
        <button type="button" class="boton boton-primario" data-accion="paso" data-paso="servicios">Siguiente: servicios →</button>
      </div>`;
  }

  function panelServicios(d) {
    const instalados = Object.fromEntries((d.servicios || []).map((s) => [s.servicio, s]));
    const puede = estado.puedeInstalar;
    const tarjetas = SERVICIOS.map((s) => {
      const inst = instalados[s.id];
      const esActual = s.id === d.servicio_actual;
      return `
        <div class="servicio-card ${inst ? "instalado" : ""}">
          <div class="servicio-card-top">
            <h3>${esc(s.nombre)}</h3>
            ${!inst ? '<span class="etiqueta apagada">No instalado</span>' : inst.estado === "operativo" ? '<span class="etiqueta petroleo">Operación activa</span>' : '<span class="etiqueta champan">Instalado, en configuración</span>'}
          </div>
          <p class="subtitulo">${esc(s.desc)}</p>
          ${esActual ? '<p class="biometria-nota" style="margin:0 0 8px">Este es el servicio de este panel: aquí se capturan empresa, e.firma y se activa la operación.</p>' : `<p class="biometria-nota" style="margin:0 0 8px">El otro servicio: su empresa, e.firma y activación se capturan en su propio panel.</p>`}
          ${inst ? `
            <div class="detalle-fiel">
              <div><span>Instalado por</span><strong>${esc(inst.instalado_por || "—")}</strong></div>
              <div><span>Instalado el</span><strong>${esc(fmtFecha(inst.instalado_en))}</strong></div>
              ${inst.estado === "operativo" ? `<div><span>Operación activa desde</span><strong>${esc(fmtFecha(inst.operativo_en))}</strong></div><div><span>Activó</span><strong>${esc(inst.operativo_por || "—")}</strong></div>` : ""}
            </div>` : ""}
          <div class="acciones-fila" style="margin-top:12px">
            ${!inst ? `<button type="button" class="boton boton-primario boton-pequeno" data-accion="instalar-servicio" data-servicio="${s.id}" ${puede ? "" : "disabled title=\"Necesitas rol Dev o Admin\""}>Instalar ${esc(s.nombre)}</button>` : ""}
            ${inst && esActual ? `<button type="button" class="boton boton-petroleo boton-pequeno" data-accion="paso" data-paso="empresa">Empresa y datos fiscales →</button>` : ""}
            ${inst && !esActual && inst.panel_url ? `<a class="boton boton-petroleo boton-pequeno" href="${esc(inst.panel_url)}" target="_blank" rel="noopener">Continuar en panel de ${esc(s.nombre)}</a>` : ""}
            ${inst && inst.instalador_url ? `<a class="boton boton-borde boton-pequeno" href="${esc(inst.instalador_url)}" target="_blank" rel="noopener">Descargar instalador</a>` : ""}
            ${inst ? `<button type="button" class="boton boton-peligro boton-pequeno" data-accion="quitar-servicio" data-servicio="${s.id}" ${puede ? "" : "disabled title=\"Necesitas rol Dev o Admin\""}>Quitar servicio</button>` : ""}
          </div>
        </div>`;
    }).join("");
    return `
      <div class="bloque">
        <h3>Servicios de la cuenta</h3>
        <p class="subtitulo">Instalar un servicio es habilitarlo para esta cuenta y entregarle al cliente el instalador de su escritorio. Solo un técnico con rol <strong>Dev</strong> o <strong>Admin</strong> puede instalar o quitar servicios; el resto del equipo da soporte sin ese permiso.</p>
        ${!puede ? `<div class="aviso aviso-alerta">Tu rol es <strong>${esc(ROL_TECNICO[estado.tecnico.rol] || estado.tecnico.rol)}</strong>: puedes dar soporte, pero no instalar ni quitar servicios. Pide a un Dev que los instale.</div>` : ""}
        <div class="rejilla-servicios">${tarjetas}</div>
        <p class="biometria-nota" style="margin-top:10px">El instalador de escritorio (Windows) se entrega desde la carpeta <code>escritorio/release</code> del equipo de soporte; si configuras <code>AUDITORIA_INSTALADOR_AUDITORIA</code> o <code>AUDITORIA_INSTALADOR_CONTABILIDAD</code>, aquí aparece el botón de descarga.</p>
      </div>
      <div class="acciones-fila">
        <button type="button" class="boton boton-borde" data-accion="paso" data-paso="acceso">← Acceso y teléfono</button>
        <button type="button" class="boton boton-primario" data-accion="paso" data-paso="empresa">Siguiente: empresa y e.firma →</button>
      </div>`;
  }

  function panelEmpresa(d) {
    const srv = srvActual();
    const nombreSrv = NOMBRES_SERVICIO[srv] || srv;
    const instalado = (d.servicios || []).some((s) => s.servicio === srv);
    if (!instalado) {
      return `
        <div class="bloque">
          <h3>Empresa y datos fiscales de ${esc(nombreSrv)}</h3>
          <div class="aviso aviso-alerta">Primero instala <strong>${esc(nombreSrv)}</strong> para esta cuenta (paso 3, requiere rol Dev). Hasta entonces no se puede dar de alta la empresa en este servicio.</div>
          <button type="button" class="boton boton-primario" data-accion="paso" data-paso="servicios">Ir a servicios</button>
        </div>`;
    }
    const membresias = (d.membresias || []).filter((m) => m.servicio === srv);
    const emp = empresaSeleccionada();
    const otros = (d.servicios || []).filter((s) => s.servicio !== srv);
    const disponibles = (estado.empresasExistentes || []).filter((e) => !membresias.some((m) => m.empresa && m.empresa.rfc === e.rfc));
    return `
      <div class="bloque">
        <h3>Empresas de esta cuenta en ${esc(nombreSrv)}</h3>
        <p class="subtitulo">Con el servicio ya instalado, se da de alta la empresa (RFC) y se vincula esta cuenta base con su rol. El usuario local nace ligado a la cuenta base: entra con su correo, contraseña y segundo factor.</p>
        ${membresias.length ? `<div class="tabla-envoltura"><table>
          <thead><tr><th>Empresa</th><th>RFC</th><th>Rol de la cuenta</th><th>e.firma</th><th>Estado</th><th>Acciones</th></tr></thead>
          <tbody>${membresias.map((m) => `<tr>
            <td><strong>${esc(m.empresa ? m.empresa.nombre : "(empresa eliminada)")}</strong></td>
            <td class="mono">${esc(m.empresa ? m.empresa.rfc : "—")}</td>
            <td><span class="etiqueta">${esc(m.rol)}</span></td>
            <td>${m.tiene_fiel ? '<span class="etiqueta petroleo">Cargada</span>' : '<span class="etiqueta apagada">Falta</span>'}</td>
            <td>${m.activo && m.usuario_activo ? '<span class="etiqueta petroleo">Vinculada</span>' : '<span class="etiqueta apagada">Inactiva</span>'}</td>
            <td><div class="acciones-fila">
              ${m.empresa ? `<button type="button" class="boton boton-borde boton-pequeno" data-accion="seleccionar-empresa" data-rfc="${esc(m.empresa.rfc)}">${m.empresa.rfc === estado.empresaRfc ? "Seleccionada" : "Abrir e.firma y agentes"}</button>` : ""}
              ${m.empresa ? `<button type="button" class="boton boton-peligro boton-pequeno" data-accion="desvincular-empresa" data-rfc="${esc(m.empresa.rfc)}" data-nombre="${esc(m.empresa.nombre)}">Desvincular</button>` : ""}
            </div></td>
          </tr>`).join("")}</tbody></table></div>` : `<p class="vacio">Esta cuenta todavía no tiene una empresa en ${esc(nombreSrv)}.</p>`}
        <form id="form-empresa-cuenta" class="formulario-rejilla" style="margin-top:14px" novalidate>
          <label class="campo"><span>Nombre o razón social</span><input name="nombre" maxlength="200" placeholder="Empresa de ejemplo SA de CV" required></label>
          <label class="campo"><span>RFC</span><input name="rfc" maxlength="13" placeholder="AAA010101AA1" autocapitalize="characters" required></label>
          <label class="campo"><span>Rol de la cuenta en la empresa</span><select name="rol">${ROLES.map((r) => `<option value="${r}">${r[0].toUpperCase() + r.slice(1)}</option>`).join("")}</select></label>
          <div class="campo-ancho formulario-acciones"><button class="boton boton-petroleo" type="submit">Crear empresa y vincular cuenta</button></div>
        </form>
        ${disponibles.length ? `
          <div style="border-top:1px solid var(--borde);margin-top:16px;padding-top:14px">
            <h3>Vincular una empresa existente</h3>
            <p class="subtitulo">Si la empresa ya se creó antes (por ejemplo, en una cuenta de prueba), vincúlala a esta cuenta sin duplicar el RFC. Conserva su e.firma en la bóveda, sus agentes y sus usuarios.</p>
            <form id="form-vincular-empresa" class="formulario-rejilla" novalidate>
              <label class="campo"><span>Empresa existente</span><select name="rfc" required>${disponibles.map((e) => `<option value="${esc(e.rfc)}">${esc(e.nombre)} · ${esc(e.rfc)}</option>`).join("")}</select></label>
              <label class="campo"><span>Rol de la cuenta en la empresa</span><select name="rol">${ROLES.map((r) => `<option value="${r}">${r[0].toUpperCase() + r.slice(1)}</option>`).join("")}</select></label>
              <div class="campo-ancho formulario-acciones"><button class="boton boton-petroleo" type="submit">Vincular empresa existente</button></div>
            </form>
          </div>` : ""}
      </div>
      ${emp ? `
        <div class="bloque">
          <div class="cabecera-empresa">
            <h2>${esc(emp.nombre)} <span class="rfc">${esc(emp.rfc)}</span></h2>
          </div>
          <div class="pestanas" role="tablist">
            ${[["fiel", "e.firma y bóveda"], ["agentes", "Agentes CLI"], ["usuarios", "Usuarios de la empresa"]].map(([id, txt]) =>
              `<button type="button" role="tab" aria-selected="${estado.subTab === id}" class="pestana ${estado.subTab === id ? "activa" : ""}" data-accion="subtab" data-tab="${id}">${txt}</button>`).join("")}
          </div>
          ${estado.subTab === "fiel" ? panelFiel(emp) : estado.subTab === "agentes" ? panelAgentes(emp) : panelUsuariosEmpresa()}
        </div>` : ""}
      ${otros.length ? `<div class="bloque"><h3>Otros servicios instalados</h3>${otros.map((s) => `
        <div class="aviso aviso-info">${esc(NOMBRES_SERVICIO[s.servicio] || s.servicio)}: ${s.estado === "operativo" ? "operación activa" : "instalado"}. El alta de su empresa y su e.firma se hace en su propio panel: <a href="${esc(s.panel_url)}" target="_blank" rel="noopener">${esc(s.panel_url)}</a></div>`).join("")}</div>` : ""}
      <div class="acciones-fila">
        <button type="button" class="boton boton-borde" data-accion="paso" data-paso="servicios">← Servicios</button>
        <button type="button" class="boton boton-primario" data-accion="paso" data-paso="operacion">Siguiente: operación →</button>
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

  function panelUsuariosEmpresa() {
    return `
      <div class="bloque">
        <h3>Usuarios locales de la empresa</h3>
        <p class="subtitulo">Los usuarios ligados a una cuenta base inician sesión con su cuenta (correo, contraseña y segundo factor). Aquí puedes cambiar su rol o desactivarlos; el alta de nuevas personas se hace desde la cuenta base y se vincula aquí.</p>
        ${estado.usuarios.length ? `<div class="tabla-envoltura"><table>
          <thead><tr><th>Correo</th><th>Nombre</th><th>Rol</th><th>Cuenta base</th><th>Estado</th><th>Acciones</th></tr></thead>
          <tbody>${estado.usuarios.map((u) => `<tr>
            <td>${esc(u.email)}</td><td>${esc(u.nombre)}</td>
            <td><span class="etiqueta">${esc(u.rol)}</span></td>
            <td>${u.cuenta_id ? '<span class="etiqueta petroleo">Ligado</span>' : '<span class="etiqueta apagada">Local (legado)</span>'}</td>
            <td>${u.activo ? '<span class="etiqueta petroleo">Activo</span>' : '<span class="etiqueta apagada">Inactivo</span>'}</td>
            <td><button type="button" class="boton boton-borde boton-pequeno" data-accion="alternar-usuario" data-id="${esc(u.id)}" data-activo="${u.activo ? "1" : "0"}">${u.activo ? "Desactivar" : "Activar"}</button></td>
          </tr>`).join("")}</tbody></table></div>` : `<p class="vacio">Sin usuarios locales.</p>`}
      </div>`;
  }

  function panelOperacion(d) {
    const cl = d.checklist;
    const srv = d.servicio_actual;
    const act = (d.servicios || []).find((s) => s.servicio === srv);
    const otros = (d.servicios || []).filter((s) => s.servicio !== srv);
    const icono = (ok) => ok ? '<span class="check-ico ok">✓</span>' : '<span class="check-ico no">•</span>';
    return `
      <div class="bloque">
        <h3>Setup de ${esc(d.nombre_servicio)}</h3>
        <p class="subtitulo">La operación se activa solo cuando todos los pasos están completos. Mientras falte uno, el escritorio y la PWA no habilitan el acceso del cliente.</p>
        <ul class="checklist">
          ${Object.values(cl.pasos).map((p) => `<li class="check-item ${p.ok ? "ok" : "pendiente"}">${icono(p.ok)}<div><strong>${esc(p.titulo)}</strong><small>${esc(p.detalle)}</small></div>${p.ok ? "" : `<button type="button" class="boton boton-borde boton-pequeno" data-accion="ir-a-paso" data-destino="${destinoDePaso(p.titulo)}">Ir</button>`}</li>`).join("")}
        </ul>
      </div>
      <div class="bloque">
        ${act && act.estado === "operativo" ? `
          <div class="aviso aviso-ok"><strong>Operación activa en ${esc(d.nombre_servicio)}</strong> desde ${esc(fmtFecha(act.operativo_en))}, activada por ${esc(act.operativo_por || "—")}. El usuario ya puede entrar al escritorio con su cuenta base y aprobar desde su teléfono de confianza.</div>
          <button type="button" class="boton boton-peligro" data-accion="pausar-operacion">Pausar operación</button>` : `
          <button type="button" class="boton boton-primario" data-accion="activar-operacion" ${cl.listo ? "" : "disabled"}>${cl.listo ? "Activar operación de " + esc(d.nombre_servicio) : "Completa el setup para activar"}</button>
          ${cl.listo ? "" : '<span class="biometria-nota" style="margin-left:10px">Faltan pasos por completar.</span>'}`}
      </div>
      ${otros.length ? `<div class="bloque"><h3>Otros servicios</h3>${otros.map((s) => `
        <div class="aviso aviso-info">${esc(NOMBRES_SERVICIO[s.servicio] || s.servicio)}: ${s.estado === "operativo" ? "operación activa" : "instalado, pendiente de configurar y activar"}. ${s.estado === "operativo" ? "" : `Continúa en <a href="${esc(s.panel_url)}" target="_blank" rel="noopener">${esc(s.panel_url)}</a>.`}</div>`).join("")}</div>` : ""}
      <div class="acciones-fila">
        <button type="button" class="boton boton-borde" data-accion="paso" data-paso="empresa">← Empresa y e.firma</button>
      </div>`;
  }

  function destinoDePaso(titulo) {
    const t = String(titulo || "").toLowerCase();
    if (t.includes("cuenta")) return "cuenta";
    if (t.includes("autenticación") || t.includes("dispositivo")) return "acceso";
    if (t.includes("servicio")) return "servicios";
    if (t.includes("empresa") || t.includes("fiscales")) return "empresa";
    return "operacion";
  }

  function render() {
    if (!estado.tecnico) { vistaLogin(); return; }
    vistaPrincipal();
  }

  // ---------------------------------------------------------------- datos ----
  async function cargarCuentas() {
    const datos = await api("/api/v1/soporte/cuentas");
    estado.cuentas = datos.cuentas || [];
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
  async function cargarEmpresasExistentes() {
    try {
      const datos = await api("/api/v1/soporte/empresas");
      estado.empresasExistentes = datos.empresas || [];
    } catch (_) { estado.empresasExistentes = []; }
  }
  function pasoInicial(d) {
    const p = d.checklist.pasos;
    if (!(d.servicios || []).length) return "servicios";
    if (!p.autenticacion.ok || !p.dispositivo_confiable.ok) return "acceso";
    if (!p.empresa_vinculada.ok || !p.datos_fiscales.ok) return "empresa";
    return "operacion";
  }
  async function seleccionarCuenta(id, conservarPaso = false) {
    estado.cuentaId = id;
    estado.vinculo = null;
    estado.claveNueva = null;
    ponerMensaje(null, "");
    try {
      estado.detalle = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(id));
      estado.actualizadoEn = new Date();
      await cargarEmpresasExistentes();
      if (!conservarPaso) {
        estado.paso = pasoInicial(estado.detalle);
        estado.empresaRfc = "";
        estado.subTab = "fiel";
      }
      if (estado.empresaRfc) {
        try { await cargarEmpresa(estado.empresaRfc); } catch (_) { estado.empresaRfc = ""; }
      }
    } catch (e) { ponerMensaje("error", e.message); }
    render();
  }
  async function refrescarDetalle() {
    if (!estado.cuentaId) return;
    estado.detalle = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId));
    estado.actualizadoEn = new Date();
    if (estado.empresaRfc) {
      const sigue = (estado.detalle.membresias || []).some((m) => m.servicio === srvActual() && m.empresa && m.empresa.rfc === estado.empresaRfc);
      if (sigue) await cargarEmpresa(estado.empresaRfc); else { estado.empresaRfc = ""; estado.usuarios = []; estado.boveda = []; estado.agentes = []; }
    }
    await Promise.all([cargarCuentas(), cargarEmpresasExistentes()]);
  }
  function hayBorrador() {
    const activo = document.activeElement;
    if (activo && ["INPUT", "TEXTAREA", "SELECT"].includes(activo.tagName)) return true;
    return Array.from(app.querySelectorAll("input, textarea, select")).some((el) => {
      if (el.type === "file") return !!(el.files && el.files.length);
      if (el.tagName === "SELECT") return Array.from(el.options || []).some((o) => o.selected !== o.defaultSelected);
      if (el.type === "checkbox" || el.type === "radio") return el.checked !== el.defaultChecked;
      return String(el.value || "") !== String(el.defaultValue || "");
    });
  }
  let ultimoAutoRefresco = 0;
  async function refrescarEnSegundoPlano() {
    if (!estado.token || !estado.cuentaId || document.visibilityState === "hidden") return;
    if (hayBorrador()) return;
    const ahora = Date.now();
    if (ahora - ultimoAutoRefresco < 1500) return;
    ultimoAutoRefresco = ahora;
    try { await refrescarDetalle(); } catch (e) { ponerMensaje("error", e.message); }
    render();
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refrescarEnSegundoPlano(); });
  window.addEventListener("focus", () => { refrescarEnSegundoPlano(); });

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
      const yo = await api("/api/v1/soporte/yo");
      estado.puedeInstalar = !!yo.puede_instalar_servicios;
      await cargarCuentas();
      estado.cuentaId = ""; estado.detalle = null;
      render();
      return;
    }
    if (form.id === "form-cuenta") {
      const r = await api("/api/v1/soporte/cuentas", {
        method: "POST",
        body: JSON.stringify({
          nombre: String(datos.get("nombre") || "").trim(),
          email: String(datos.get("email") || "").trim(),
          password: String(datos.get("password") || ""),
        }),
      });
      await cargarCuentas();
      await seleccionarCuenta(r.cuenta.id);
      ponerMensaje("ok", "Cuenta base creada (sin empresa). Sigue con el acceso, el teléfono de confianza y los servicios.");
      render();
      return;
    }
    if (form.id === "form-vinculo") {
      const nombre = String(datos.get("nombre") || "").trim() || "Teléfono del responsable";
      estado.vinculo = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/dispositivos", {
        method: "POST", body: JSON.stringify({ nombre }),
      });
      await refrescarDetalle();
      ponerMensaje("ok", "Enlaces de vinculación generados. Ábrelos en el teléfono del responsable antes de que venzan.");
      render();
      return;
    }
    if (form.id === "form-empresa-cuenta") {
      const r = await api("/api/v1/soporte/empresas", {
        method: "POST",
        body: JSON.stringify({
          nombre: String(datos.get("nombre") || "").trim(),
          rfc: String(datos.get("rfc") || "").trim().toUpperCase(),
          rol: String(datos.get("rol") || "administrador"),
          cuenta_id: estado.cuentaId,
        }),
      });
      estado.empresaRfc = r.empresa.rfc;
      estado.subTab = "fiel";
      await refrescarDetalle();
      ponerMensaje("ok", "Empresa creada y cuenta vinculada. Ahora sube su e.firma a la bóveda.");
      render();
      return;
    }
    if (form.id === "form-vincular-empresa") {
      const rfc = String(datos.get("rfc") || "").trim().toUpperCase();
      const rol = String(datos.get("rol") || "administrador");
      if (!rfc) throw new Error("Elige la empresa existente que quieres vincular.");
      const r = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/empresas", {
        method: "POST",
        body: JSON.stringify({ rfc, rol }),
      });
      estado.empresaRfc = r.empresa.rfc;
      estado.subTab = "fiel";
      await refrescarDetalle();
      ponerMensaje("ok", "Empresa existente vinculada a la cuenta. Conserva su e.firma y su bóveda; revisa el checklist y activa la operación.");
      render();
      return;
    }
    if (form.id === "form-fiel") {
      const cer = form.querySelector('input[name="cer"]').files[0];
      const key = form.querySelector('input[name="key"]').files[0];
      const password = String(datos.get("password") || "");
      if (!cer || !key || !password) throw new Error("Elige el .cer, el .key y escribe la contraseña de la e.firma.");
      const [cerBuf, keyBuf] = await Promise.all([cer.arrayBuffer(), key.arrayBuffer()]);
      await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.empresaRfc) + "/boveda/fiel", {
        method: "PUT",
        body: JSON.stringify({ cer_base64: aBase64(cerBuf), key_base64: aBase64(keyBuf), password }),
      });
      await refrescarDetalle();
      ponerMensaje("ok", "e.firma validada y guardada cifrada en la bóveda de la empresa.");
      render();
      return;
    }
    if (form.id === "form-agente") {
      const r = await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.empresaRfc) + "/agentes", {
        method: "POST",
        body: JSON.stringify({ nombre: String(datos.get("nombre") || "").trim(), descripcion: String(datos.get("descripcion") || "").trim() || null }),
      });
      estado.claveNueva = { nombre: r.agente.nombre, clave: r.clave };
      await refrescarDetalle();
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
      if (accion === "seleccionar-cuenta") { await seleccionarCuenta(boton.dataset.id); return; }
      if (accion === "actualizar") {
        if (!estado.cuentaId) return;
        boton.disabled = true;
        await refrescarDetalle();
        ponerMensaje("ok", "Datos actualizados desde el servidor.");
        render(); return;
      }
      if (accion === "paso" || accion === "ir-a-paso") {
        estado.paso = accion === "ir-a-paso" ? boton.dataset.destino : boton.dataset.paso;
        ponerMensaje(null, ""); estado.vinculo = null; render();
        if (estado.cuentaId && !hayBorrador()) {
          try { await refrescarDetalle(); } catch (e) { ponerMensaje("error", e.message); }
          render();
        }
        return;
      }
      if (accion === "subtab") { estado.subTab = boton.dataset.tab; ponerMensaje(null, ""); render(); return; }
      if (accion === "cerrar-sesion") {
        try { await api("/api/v1/soporte/sesiones/actual", { method: "DELETE" }); } catch (_) { /* sesión ya vencida */ }
        estado.token = ""; sessionStorage.removeItem(CLAVE_TOKEN); estado.tecnico = null; estado.cuentaId = ""; estado.detalle = null; ponerMensaje(null, "");
        render(); return;
      }
      if (accion === "generar-password") {
        const input = document.getElementById("nueva-password");
        if (input) { input.value = passwordAleatoria(); input.focus(); }
        return;
      }
      if (accion === "cuenta-password") {
        let pwd = window.prompt("Nueva contraseña para la cuenta base " + boton.dataset.email + " (mínimo 8 caracteres).\nDéjala vacía para generar una automáticamente:", "");
        if (pwd === null) return;
        pwd = pwd.trim();
        let generada = false;
        if (!pwd) { pwd = passwordAleatoria(); generada = true; }
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/password", { method: "POST", body: JSON.stringify({ password: pwd }) });
        if (generada) window.alert("Contraseña nueva para " + boton.dataset.email + ":\n\n" + pwd + "\n\nCópiala ahora; no se volverá a mostrar.");
        await refrescarDetalle();
        ponerMensaje("ok", "Contraseña de la cuenta base restablecida; sus sesiones abiertas se cerraron.");
        render(); return;
      }
      if (accion === "cuenta-activo") {
        const activo = boton.dataset.activo === "1";
        if (activo && !window.confirm("¿Desactivar la cuenta base? Se cerrarán sus sesiones y no podrá entrar hasta reactivarla.")) return;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId), { method: "PATCH", body: JSON.stringify({ activo: !activo }) });
        await refrescarDetalle();
        ponerMensaje("ok", activo ? "Cuenta base desactivada." : "Cuenta base activada.");
        render(); return;
      }
      if (accion === "cuenta-eliminar") {
        const email = boton.dataset.email || "";
        if (!window.confirm("¿Eliminar la cuenta base " + email + "? Se borrarán su acceso, MFA, passkeys y sesiones. Las empresas y su e.firma se conservan para vincularlas a otra cuenta.")) return;
        const texto = window.prompt("Para confirmar, escribe ELIMINAR (en mayúsculas):", "");
        if (texto === null) return;
        if (texto.trim().toUpperCase() !== "ELIMINAR") { ponerMensaje("error", "No se eliminó la cuenta: la confirmación no coincide."); render(); return; }
        boton.disabled = true;
        const r = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId), { method: "DELETE" });
        estado.cuentaId = ""; estado.detalle = null; estado.empresaRfc = ""; estado.vinculo = null; estado.claveNueva = null;
        await cargarCuentas();
        await cargarEmpresasExistentes();
        ponerMensaje("ok", "Cuenta base " + (r.cuenta && r.cuenta.email ? r.cuenta.email : email) + " eliminada. Sus empresas y e.firma se conservan para vincularlas a otra cuenta.");
        render(); return;
      }
      if (accion === "copiar-texto") {
        try { await navigator.clipboard.writeText(boton.dataset.texto || ""); ponerMensaje("ok", "Enlace copiado. Ábrelo en el teléfono del responsable."); }
        catch (_) { ponerMensaje("info", "No se pudo copiar solo; selecciónalo y cópialo a mano."); }
        render(); return;
      }
      if (accion === "vinculo-faltante") {
        boton.disabled = true;
        estado.vinculo = await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/dispositivos", {
          method: "POST", body: JSON.stringify({ dispositivo_id: boton.dataset.id, servicios: [boton.dataset.servicio] }),
        });
        await refrescarDetalle();
        ponerMensaje("ok", "Enlace generado para completar la vinculación en " + (NOMBRES_SERVICIO[boton.dataset.servicio] || boton.dataset.servicio) + ".");
        render(); return;
      }
      if (accion === "revocar-dispositivo") {
        if (!window.confirm("¿Revocar el dispositivo «" + boton.dataset.nombre + "»? Sus passkeys dejarán de servir para aprobar. Esta acción cerrará las sesiones ligadas al dispositivo y también las de contraseña y TOTP de la cuenta, incluida la actual si entraste así; los demás equipos tendrán que volver a entrar.")) return;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/dispositivos/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        await refrescarDetalle();
        ponerMensaje("ok", "Dispositivo revocado.");
        render(); return;
      }
      if (accion === "instalar-servicio") {
        boton.disabled = true;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/servicios", { method: "POST", body: JSON.stringify({ servicio: boton.dataset.servicio }) });
        await refrescarDetalle();
        ponerMensaje("ok", (NOMBRES_SERVICIO[boton.dataset.servicio] || boton.dataset.servicio) + " instalado para la cuenta. Entrega el instalador y sigue con la empresa y sus datos fiscales.");
        render(); return;
      }
      if (accion === "quitar-servicio") {
        if (!window.confirm("¿Quitar " + (NOMBRES_SERVICIO[boton.dataset.servicio] || boton.dataset.servicio) + " de esta cuenta? Solo se puede si no tiene empresas vinculadas.")) return;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/servicios/" + encodeURIComponent(boton.dataset.servicio), { method: "DELETE" });
        await refrescarDetalle();
        ponerMensaje("ok", "Servicio quitado de la cuenta.");
        render(); return;
      }
      if (accion === "seleccionar-empresa") {
        estado.empresaRfc = boton.dataset.rfc; estado.subTab = "fiel"; ponerMensaje(null, "");
        await refrescarDetalle(); render(); return;
      }
      if (accion === "desvincular-empresa") {
        if (!window.confirm("¿Desvincular «" + boton.dataset.nombre + "» de esta cuenta? El usuario local se desactiva y se pausa la operación.")) return;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/membresias/" + encodeURIComponent(srvActual()) + "/" + encodeURIComponent(boton.dataset.rfc), { method: "DELETE" });
        estado.empresaRfc = "";
        await refrescarDetalle();
        ponerMensaje("ok", "Empresa desvinculada de la cuenta base.");
        render(); return;
      }
      if (accion === "alternar-usuario") {
        const activo = boton.dataset.activo === "1";
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.empresaRfc) + "/usuarios/" + encodeURIComponent(boton.dataset.id), {
          method: "PATCH", body: JSON.stringify({ activo: !activo }),
        });
        await refrescarDetalle();
        ponerMensaje("ok", activo ? "Usuario desactivado; sus sesiones quedaron cerradas." : "Usuario activado.");
        render(); return;
      }
      if (accion === "borrar-fiel") {
        if (!window.confirm("¿Borrar la e.firma de la bóveda de esta empresa? El SAT dejará de poder usarla hasta que se cargue otra.")) return;
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.empresaRfc) + "/boveda/fiel", { method: "DELETE" });
        await refrescarDetalle();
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
        await api("/api/v1/soporte/empresas/" + encodeURIComponent(estado.empresaRfc) + "/agentes/" + encodeURIComponent(boton.dataset.id), { method: "DELETE" });
        await refrescarDetalle();
        ponerMensaje("ok", "Agente revocado. Su clave ya no sirve.");
        render(); return;
      }
      if (accion === "activar-operacion") {
        boton.disabled = true;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/servicios/" + encodeURIComponent(srvActual()) + "/activar", { method: "POST" });
        await refrescarDetalle();
        ponerMensaje("ok", "Operación activa. El cliente ya puede entrar al escritorio y aprobar desde su teléfono de confianza.");
        render(); return;
      }
      if (accion === "pausar-operacion") {
        if (!window.confirm("¿Pausar la operación? El cliente dejará de poder entrar a este servicio hasta reactivarla.")) return;
        await api("/api/v1/soporte/cuentas/" + encodeURIComponent(estado.cuentaId) + "/servicios/" + encodeURIComponent(srvActual()) + "/pausar", { method: "POST" });
        await refrescarDetalle();
        ponerMensaje("ok", "Operación pausada. El acceso del cliente quedó en espera.");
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
      estado.puedeInstalar = !!yo.puede_instalar_servicios;
      await cargarCuentas();
      render();
    } catch (_) {
      estado.token = ""; sessionStorage.removeItem(CLAVE_TOKEN); estado.tecnico = null;
      render();
    }
  })();
})();
