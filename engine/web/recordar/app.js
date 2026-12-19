/* Ventana de passkey del escritorio: registra la passkey de este equipo o
   confirma el acceso recordado usando la passkey de esta PC. La página vive
   en el origen del servicio para que WebAuthn tenga el mismo dominio que la
   cuenta; el escritorio solo espera el resultado de la solicitud. */
(() => {
  "use strict";

  const app = document.getElementById("app");
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nombres = { auditoria: "Auditoría CFDI", contabilidad: "Contabilidad CFDI" };
  const params = new URLSearchParams(window.location.search);
  const codigo = params.get("solicitud") || params.get("registro") || "";
  let info = null;
  let estado = { cargando: true, ocupado: false, listo: false, error: "" };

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
  function biometriaDisponible() {
    return !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.create && navigator.credentials.get);
  }

  async function api(ruta, opciones = {}) {
    const headers = { ...(opciones.headers || {}) };
    if (opciones.body && typeof opciones.body === "string") headers["Content-Type"] = "application/json";
    const resp = await fetch(ruta, { ...opciones, headers });
    let datos = null;
    try { datos = await resp.json(); } catch (_) { datos = null; }
    if (!resp.ok) {
      const d = datos && datos.detail;
      const msg = typeof d === "string" ? d : "Error " + resp.status;
      throw new Error(msg);
    }
    return datos;
  }

  async function crearPasskey(publicKey) {
    const opciones = {
      ...publicKey,
      challenge: b64urlABytes(publicKey.challenge),
      user: { ...publicKey.user, id: b64urlABytes(publicKey.user.id) },
      excludeCredentials: (publicKey.excludeCredentials || []).map((c) => ({ ...c, id: b64urlABytes(c.id) })),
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

  async function firmarPasskey(publicKey) {
    const opciones = {
      ...publicKey,
      challenge: b64urlABytes(publicKey.challenge),
      allowCredentials: (publicKey.allowCredentials || []).map((c) => ({ ...c, id: b64urlABytes(c.id) })),
    };
    const cred = await navigator.credentials.get({ publicKey: opciones });
    if (!cred) throw new Error("No se confirmó con la passkey.");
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

  function mensajeDeError(error) {
    const nombre = error && error.name ? error.name : "";
    if (nombre === "NotAllowedError") return "No se completó la passkey. Puedes intentarlo de nuevo o cerrar esta ventana.";
    if (nombre === "InvalidStateError") return "Ya existe una passkey de esta cuenta en este equipo. Cierra esta ventana y usa esa passkey para entrar.";
    if (nombre === "NotSupportedError") return "Este equipo no tiene un autenticador de passkey disponible (Windows Hello, Touch ID o PIN).";
    if (nombre === "SecurityError") return "La dirección de este servicio no está autorizada para passkeys.";
    if (nombre === "AbortError") return "Se canceló la confirmación de la passkey.";
    return error && error.message ? error.message : String(error);
  }

  function render() {
    if (estado.cargando) {
      app.innerHTML = '<div class="marca"><div class="marca-logo">CF</div><div><strong>CFDI</strong><small>Passkey del escritorio</small></div></div><div class="cargando">Preparando tu passkey…</div>';
      return;
    }
    if (!info) {
      app.innerHTML = `
        <div class="marca"><div class="marca-logo">CF</div><div><strong>CFDI</strong><small>Passkey del escritorio</small></div></div>
        <h1>No se pudo abrir la solicitud</h1>
        <div class="aviso aviso-error">${esc(estado.error || "El enlace no es válido o ya venció.")}</div>
        <button type="button" class="boton boton-borde" id="cerrar">Cerrar esta ventana</button>`;
      return;
    }
    const esRegistro = info.tipo === "registro";
    const titulo = esRegistro
      ? "Passkey de esta PC"
      : (info.metodo === "movil" ? "Aprobar acceso en el escritorio" : "Entrar con la passkey de esta PC");
    const bajada = esRegistro
      ? `Crea la passkey de este equipo para <strong>${esc(info.cuenta.nombre)}</strong> y recordar la sesión del escritorio <strong>${esc(info.nombre_equipo)}</strong>.`
      : `Confirma con tu huella, rostro o PIN para entrar como <strong>${esc(info.cuenta.nombre)}</strong> en <strong>${esc(info.nombre_equipo)}</strong>.`;
    const accion = esRegistro
      ? "Crear passkey de esta PC"
      : (info.metodo === "movil" ? "Aprobar con biometría o passkey" : "Usar passkey de esta PC");
    let cuerpo;
    if (estado.listo) {
      cuerpo = `
        <div class="aviso aviso-ok">
          <strong>${esRegistro ? "Passkey de esta PC lista." : "Passkey confirmada."}</strong><br>
          ${esRegistro ? "Ya puedes volver al escritorio; la próxima vez entrarás solo con ella." : "El escritorio está entrando. Puedes cerrar esta ventana."}
        </div>
        <button type="button" class="boton boton-primario" id="cerrar">Cerrar esta ventana</button>`;
      setTimeout(() => { try { window.close(); } catch (_) { /* la ventana sigue abierta */ } }, 1400);
    } else {
      cuerpo = `
        <div class="aviso aviso-info">
          <strong>${esc(info.cuenta.nombre)}</strong>
          <small>${esc(info.cuenta.email)} · ${esc(nombres[info.servicio] || info.servicio)}</small>
          <small>Equipo: ${esc(info.nombre_equipo)}</small>
        </div>
        ${estado.error ? `<div class="aviso aviso-error">${esc(estado.error)}</div>` : ""}
        <button type="button" class="boton boton-primario" id="continuar" ${estado.ocupado || !biometriaDisponible() ? "disabled" : ""}>
          ${estado.ocupado ? "Esperando tu confirmación…" : esc(accion)}
        </button>
        ${!biometriaDisponible() ? '<p class="nota">Esta ventana no permite passkeys. Abre el servicio en tu navegador o usa tu móvil de confianza desde el escritorio.</p>' : ""}
        <p class="nota">${esRegistro
          ? "Windows Hello, Touch ID o el PIN de este equipo guarda la llave. Aquí no se escribe ni se guarda tu contraseña."
          : "La llave privada nunca sale de tu equipo; el servicio solo recibe la confirmación firmada."}</p>
        <button type="button" class="boton boton-borde" id="cerrar" style="margin-top:10px">Cerrar esta ventana</button>`;
    }
    app.innerHTML = `
      <div class="marca"><div class="marca-logo">CF</div><div><strong>${esc(nombres[info.servicio] || "CFDI")}</strong><small>Passkey del escritorio</small></div></div>
      <h1>${esc(titulo)}</h1>
      <p class="bajada">${bajada}</p>
      ${cuerpo}`;
  }

  async function continuar() {
    if (!info || estado.ocupado || estado.listo) return;
    estado.ocupado = true;
    estado.error = "";
    render();
    try {
      if (!biometriaDisponible()) throw new Error("Esta ventana no permite passkeys.");
      const des = await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo) + "/passkey/desafio", { method: "POST" });
      const credential = des.tipo === "registro" ? await crearPasskey(des.publicKey) : await firmarPasskey(des.publicKey);
      await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo) + "/passkey", {
        method: "POST",
        body: JSON.stringify({ credential }),
      });
      estado.listo = true;
    } catch (e) {
      estado.error = mensajeDeError(e);
    } finally {
      estado.ocupado = false;
      render();
    }
  }

  app.addEventListener("click", (evento) => {
    const boton = evento.target.closest("button");
    if (!boton) return;
    if (boton.id === "cerrar") { window.close(); return; }
    if (boton.id === "continuar") { continuar(); return; }
  });

  (async function iniciar() {
    render();
    if (!codigo) {
      estado.cargando = false;
      estado.error = "Falta el código de la solicitud. Vuelve al escritorio e inténtalo de nuevo.";
      render();
      return;
    }
    try {
      info = await api("/api/v1/cuenta/escritorio/solicitudes/" + encodeURIComponent(codigo));
      estado.cargando = false;
      render();
    } catch (e) {
      estado.cargando = false;
      estado.error = e && e.message ? e.message : String(e);
      render();
    }
  })();
})();
