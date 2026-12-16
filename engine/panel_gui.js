/* Panel en vivo del simulador: diagrama de flujo de la auditoría. */
(function () {
  "use strict";

  let generacionPanel = 0;

  function iniciarPanel(P) {
    const miGeneracion = ++generacionPanel;
    const NS = "http://www.w3.org/2000/svg";
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (m) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[m]));

  const LINEAS = P.lineas;
  const REVISION = P.revision;
  const GEOM = P.geom;
  const RITMO = P.ritmo;
  const GATES = P.gates;
  const GATE_IDS = GATES.map((g) => g.id);
  const GATE_POR_ID = {};
  GATES.forEach((g) => { GATE_POR_ID[g.id] = g; });
  const CLAVES_AGENTE = ["prov", "teso", "fisc", "sist"];
  const ETQ_PILL = { limpia: "Limpia · pasa", alerta: "Alerta · pasa", bloqueo: "No pasa · bloqueo" };
  const ETQ_FEED = { limpia: "Limpia", alerta: "Alerta", bloqueo: "Bloquea" };
  const ETQ_SALIDA = { limpia: "Pasa limpia", alerta: "Bandeja de alertas", bloqueo: "Bandeja de rechazados" };
  const COLOR_SALIDA = { limpia: "var(--c-ctrl)", alerta: "var(--c-alerta)", bloqueo: "var(--c-bloqueo)" };
  const CASOS = P.casos;
  const POR_ID = {};
  CASOS.forEach((c) => { POR_ID[c.id] = c; });

  function fmt(seg) {
    const s = Math.max(0, seg == null ? 0 : seg);
    const m = Math.floor(s / 60);
    const r = Math.floor(s % 60);
    return String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0");
  }

  /* ---------- Rutas y tiempos (escenario) ---------- */
  const EJE = GEOM.eje;
  const X_INICIO = GEOM.inicio_x;
  const VEL = RITMO.velocidad;
  const SEP = RITMO.separacion;

  function rutaDePuntos(pts) {
    const acum = [0];
    for (let i = 1; i < pts.length; i++) {
      acum.push(acum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    }
    return { pts: pts, acum: acum, largo: acum[acum.length - 1] };
  }

  function rutaDe(cat) {
    return rutaDePuntos(GEOM.rutas[cat]);
  }

  // El aviso sigue el trazo dibujado: baja de la puerta al reparto, cruza el
  // reparto hasta la columna de su bandeja y baja al área del responsable.
  function rutaAviso(gateId, clave) {
    const g = GEOM.puertas[gateId];
    const b = GEOM.bandejas[clave];
    const r = GEOM.reparto;
    const xEntrada = Math.min(g.centro_x, r.x + r.w - 30);
    const yPuerta = g.y + g.alto;
    const yCarril = r.y + r.h - 10;
    const pts = [[g.centro_x, yPuerta]];
    if (xEntrada === g.centro_x) {
      pts.push([g.centro_x, yCarril]);
    } else {
      const codo = yPuerta + 30;
      pts.push([g.centro_x, codo], [xEntrada, codo], [xEntrada, yCarril]);
    }
    pts.push([b.cx, yCarril], [b.cx, b.y - 7]);
    return rutaDePuntos(pts);
  }

  function puntoEn(ruta, s) {
    if (s <= 0) return ruta.pts[0];
    if (s >= ruta.largo) return ruta.pts[ruta.pts.length - 1];
    let i = 1;
    while (i < ruta.acum.length && ruta.acum[i] < s) i++;
    const a = ruta.pts[i - 1], b = ruta.pts[i];
    const tramo = ruta.acum[i] - ruta.acum[i - 1];
    const f = tramo > 0 ? (s - ruta.acum[i - 1]) / tramo : 1;
    return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
  }

  CASOS.forEach((c, i) => {
    c.idx = i;
    c.ruta = rutaDe(c.categoria);
    c.tEmite = (i * SEP) / VEL;
    c.tSalida = c.tEmite + c.ruta.largo / VEL;
    c.tPuerta = {};
    GATE_IDS.forEach((gid) => {
      c.tPuerta[gid] = c.tEmite + (GEOM.columnas[gid] - X_INICIO) / VEL;
    });
    c.tD1 = c.tEmite + (GEOM.d1_x - X_INICIO) / VEL;
    c.tD2 = c.tEmite + (GEOM.d2_x - X_INICIO) / VEL;
    c.envios = [];
    let k = 0;
    c.pasos.forEach((paso) => {
      let n = 0;
      paso.hallazgos.forEach(() => {
        const aviso = c.avisos[k];
        const tLanza = c.tPuerta[paso.gate] + RITMO.pausa_aviso + n * RITMO.paso_aviso;
        const ruta = rutaAviso(paso.gate, aviso.linea);
        const vuelo = Math.min(1.8, Math.max(0.55, ruta.largo / 520));
        c.envios.push({
          aviso: aviso, gate: paso.gate, indice: k, clave: c.id + ":" + k,
          ruta: ruta, tLanza: tLanza, tLlega: tLanza + vuelo
        });
        k++;
        n++;
      });
    });
    c.avisosLlegan = c.envios.reduce((m, e) => Math.max(m, e.tLlega), 0);
  });

  const EVENTOS = [];
  CASOS.forEach((c) => {
    GATE_IDS.forEach((gid) => EVENTOS.push({ t: c.tPuerta[gid], tipo: "puerta", caso: c, gate: gid }));
    EVENTOS.push({ t: c.tSalida, tipo: "salida", caso: c });
  });
  EVENTOS.sort((a, b) => (a.t - b.t) || (a.tipo === "salida" ? 1 : -1));

  const TOTAL = Math.max(
    CASOS.reduce((m, c) => Math.max(m, c.tSalida), 0),
    CASOS.reduce((m, c) => Math.max(m, c.avisosLlegan || 0), 0)
  ) + RITMO.margen;

  /* ---------- DOM ---------- */
  const capaFichas = $("#capa-fichas");
  const capaAvisos = $("#capa-avisos");
  const chips = {};
  $$(".chip-caso", $("#mapa")).forEach((el) => { chips[el.dataset.caso] = el; });

  const puertasDom = {};
  GATE_IDS.forEach((gid) => {
    puertasDom[gid] = {
      el: document.getElementById("gate-" + gid),
      rec: document.getElementById("gate-" + gid + "-rec"),
      hall: document.getElementById("gate-" + gid + "-hall"),
      av: document.getElementById("gate-" + gid + "-av"),
      pill: document.getElementById("gate-" + gid + "-pill")
    };
  });

  const dom = {
    repartoN: $("#reparto-n"),
    d1si: $("#d1-si"), d1no: $("#d1-no"),
    d2si: $("#d2-si"), d2no: $("#d2-no"),
    outLimpia: $("#out-limpia-n"), outAlerta: $("#out-alerta-n"), outBloqueo: $("#out-bloqueo-n"),
    salidaLimpia: $("#salida-limpia"), salidaAlerta: $("#salida-alerta"), salidaBloqueo: $("#salida-bloqueo"),
    bandejas: {}
  };
  CLAVES_AGENTE.forEach((k) => {
    dom.bandejas[k] = {
      el: document.getElementById("bandeja-" + k),
      n: document.getElementById("bandeja-" + k + "-n"),
      barra: document.getElementById("barra-" + k)
    };
  });
  const ANCHO_BARRA = GEOM.bandejas.prov.w - 44;

  /* ---------- Estado ---------- */
  let tActual = 0;
  let jugando = false;
  let velocidad = 1;
  let seleccion = null;
  let ultimoTS = null;
  let ultimoFeedKey = null;
  let ultimoDetalleKey = null;
  let ultimoTickerKey = null;
  let ultimaLlegada = null;
  const fichasDOM = new Map();
  const particulasDOM = new Map();
  const cacheTxt = new WeakMap();

  function setTxt(el, valor) {
    if (!el) return;
    if (cacheTxt.get(el) !== valor) {
      cacheTxt.set(el, valor);
      el.textContent = valor;
    }
  }

  /* ---------- Fragmentos HTML del panel lateral ---------- */
  function avisoHtml(a) {
    const clase = a.gravedad === "BLOQUEO" ? "bloqueo" : "alerta";
    const accion = a.accion ? '<div class="accion"><b>Acción:</b> ' + esc(a.accion) + "</div>" : "";
    const gate = a.gate ? '<span class="gate-mini">' + esc(a.gate) + "</span>" : "";
    return '<div class="aviso"><div class="aviso-top"><span class="pill mini ' + clase + '">' +
      esc(a.gravedad) + "</span>" + gate + '<span class="codigo">' + esc(a.codigo) + "</span></div><p>" +
      esc(a.texto) + "</p>" + accion + "</div>";
  }

  function rutaCasoHtml(caso) {
    return '<div class="ruta-caso" aria-label="Puertas recorridas">' + caso.pasos.map((p) => {
      const n = p.hallazgos.length;
      const hayB = p.hallazgos.some((h) => h.gravedad === "BLOQUEO");
      let clase = "pasa", marca = "✓", detalle = "sin hallazgos";
      if (n) {
        clase = hayB ? "falla" : "alerta";
        marca = (hayB ? "×" : "!") + (n > 1 ? " " + n : "");
        detalle = p.hallazgos.map((h) => h.codigo).join(", ");
      }
      const titulo = p.gate + " · " + p.nombre + ": " + detalle;
      return '<span class="paso-caso ' + clase + '" title="' + esc(titulo) + '"><b>' + esc(p.gate) +
        "</b><i>" + esc(marca) + "</i></span>";
    }).join('<span class="paso-flecha">›</span>') + "</div>";
  }

  function cabecera(titulo, conVolver) {
    return '<div class="caja-tit"><span>' + esc(titulo) + "</span>" +
      (conVolver ? '<button class="link-btn" type="button" data-volver="1">Volver al seguimiento</button>' : "") +
      "</div>";
  }

  function htmlDetalleCaso(caso, seguimiento) {
    const n = caso.avisos.length;
    const cab = cabecera(seguimiento ? "Última clasificada" : "Caso seleccionado", !seguimiento);
    const meta = n
      ? esc(caso.sector) + " · " + n + (n === 1 ? " aviso" : " avisos") + " · Salida: " + esc(ETQ_SALIDA[caso.categoria])
      : "Sin hallazgos · Salida: contabilizar";
    const avisos = n
      ? caso.avisos.map(avisoHtml).join("")
      : '<div class="aviso"><p>Sin hallazgos. Pasó las seis puertas y va directo a contabilizar.</p></div>';
    const nota = caso.pendiente ? '<div class="det-nota"><b>Ajuste pendiente:</b> ' + esc(caso.pendiente) + "</div>" : "";
    return cab + '<div class="det-cuerpo">' +
      '<div class="det-cab" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
      '<span class="det-id" style="--lc:' + COLOR_SALIDA[caso.categoria] + '"><span class="det-linea-dot"></span>' +
      esc(caso.id) + "</span>" +
      '<span class="pill ' + caso.categoria + '">' + ETQ_PILL[caso.categoria] + "</span></div>" +
      '<h3 class="det-titulo">' + esc(caso.titulo) + "</h3>" +
      '<p class="det-meta">' + meta + "</p>" +
      '<div class="ruta-caso-etq">Recorrido por las 6 puertas</div>' + rutaCasoHtml(caso) +
      avisos + nota +
      '<div class="det-pie"><span>El auditor acertó: esperado ' + esc(caso.esperadoEstado) +
      ", obtuvo " + esc(caso.estado) + " · veredicto " + esc(caso.veredicto) + "</span></div>" +
      "</div>";
  }

  function filaCaso(caso, sub) {
    return '<button class="fila-caso" type="button" data-caso="' + esc(caso.id) + '">' +
      '<span class="fila-id">' + esc(caso.id) + "</span>" +
      '<span class="fila-txt"><b>' + esc(caso.titulo) + "</b>" +
      (sub ? "<em>" + esc(sub) + "</em>" : "") + "</span></button>";
  }

  function htmlDetalleGate(gid) {
    const gate = GATE_POR_ID[gid];
    let filas = "";
    CASOS.forEach((caso) => {
      const paso = caso.pasos.find((p) => p.gate === gid);
      if (!paso || !paso.hallazgos.length) return;
      const nb = paso.hallazgos.filter((h) => h.gravedad === "BLOQUEO").length;
      const na = paso.hallazgos.length - nb;
      const partes = [];
      if (nb) partes.push(nb + (nb === 1 ? " bloqueo" : " bloqueos"));
      if (na) partes.push(na + (na === 1 ? " alerta" : " alertas"));
      const sub = partes.join(" · ") + " · " + paso.hallazgos.map((h) => h.codigo).join(", ");
      filas += filaCaso(caso, sub);
    });
    return cabecera("Puerta " + gid, true) + '<div class="det-cuerpo">' +
      '<div class="det-cab-fila"><span class="gate-mini">' + esc(gid) + '</span><span class="pill neutra">Etapa del motor</span></div>' +
      '<h3 class="det-titulo">' + esc(gate.nombre) + "</h3>" +
      '<p class="det-meta">' + esc(gate.sub) + "</p>" +
      '<div class="det-bloque">Recibidas: <b>' + gate.recibidas + "</b> · Con hallazgo: <b>" + gate.con_hallazgo +
      "</b> · Avisos: <b>" + gate.avisos + "</b> (" + gate.bloqueos + (gate.bloqueos === 1 ? " bloqueo, " : " bloqueos, ") +
      gate.alertas + (gate.alertas === 1 ? " alerta)" : " alertas)") + "</div>" +
      '<div class="det-bloque">Todas las facturas pasan por esta puerta, aunque ya traigan un bloqueo de una puerta anterior. ' +
      "Si hay hallazgo, el aviso cae al reparto y al área del responsable; la factura sigue su recorrido.</div>" +
      "<div>" + filas + "</div></div>";
  }

  function htmlDetalleActor(clave) {
    const L = LINEAS[clave];
    const rev = REVISION[clave];
    let bloques = "";
    CASOS.forEach((caso) => {
      const avs = caso.avisos.filter((a) => a.linea === clave);
      if (!avs.length) return;
      bloques += '<div class="det-grupo">' +
        filaCaso(caso, avs.length + (avs.length === 1 ? " aviso" : " avisos") + " para " + L.agente) +
        avs.map(avisoHtml).join("") + "</div>";
    });
    const nota = clave === "teso"
      ? '<div class="det-nota"><b>Ajustes por decidir:</b> ' + esc(P.pendientes.M04) + " " + esc(P.pendientes.D05) + "</div>"
      : "";
    return cabecera("Bandeja de " + L.nombre, true) + '<div class="det-cuerpo">' +
      '<div class="det-cab-fila"><span class="det-id" style="--lc:' + L.color + '"><span class="det-linea-dot"></span>' +
      esc(L.nombre) + "</span></div>" +
      '<p class="det-meta">' + esc(L.subtitulo) + "</p>" +
      '<div class="det-cab-fila"><span class="revision-badge">' +
      (rev.revisada ? "✓ Revisión: " : "") + esc(rev.texto) +
      '</span><span class="pill neutra">' + L.avisos + " avisos · " + L.casos +
      (L.casos === 1 ? " caso" : " casos") + "</span></div>" +
      nota + bloques + "</div>";
  }

  function htmlDetalleOutcome(cat) {
    const info = P.salidas[cat];
    const textos = {
      limpia: "Sin hallazgos en las seis puertas: se contabiliza sin avisos.",
      alerta: "Sin bloqueos, pero con al menos una alerta: se contabiliza y el aviso ya llegó al responsable.",
      bloqueo: "Con al menos un bloqueo: no se contabiliza hasta corregir. Los avisos ya llegaron a su responsable."
    };
    let filas = "";
    info.casos.forEach((id) => {
      const caso = POR_ID[id];
      const n = caso.avisos.length;
      filas += filaCaso(caso, n + (n === 1 ? " aviso" : " avisos") + " · " + ETQ_SALIDA[cat]);
    });
    return cabecera("Salida del flujo", true) + '<div class="det-cuerpo">' +
      '<div class="det-cab"><span class="det-id" style="--lc:' + COLOR_SALIDA[cat] +
      '"><span class="det-linea-dot"></span>' + esc(info.titulo) + "</span></div>" +
      '<p class="det-meta">' + info.n + " de " + CASOS.length + " facturas · " + esc(textos[cat]) + "</p>" +
      "<div>" + filas + "</div></div>";
  }

  function pintarDetalle() {
    const cont = $("#detalle");
    if (!cont) return;
    if (seleccion) {
      const corte = seleccion.indexOf(":");
      const tipo = seleccion.slice(0, corte), id = seleccion.slice(corte + 1);
      if (tipo === "caso" && POR_ID[id]) cont.innerHTML = htmlDetalleCaso(POR_ID[id], false);
      else if (tipo === "gate") cont.innerHTML = htmlDetalleGate(id);
      else if (tipo === "actor") cont.innerHTML = htmlDetalleActor(id);
      else if (tipo === "outcome") cont.innerHTML = htmlDetalleOutcome(id);
    } else if (ultimaLlegada) {
      cont.innerHTML = htmlDetalleCaso(ultimaLlegada, true);
    } else {
      cont.innerHTML = cabecera("Última clasificada", false) +
        '<div class="det-cuerpo"><div class="vacio">Ninguna factura ha terminado su recorrido. ' +
        "En cuanto cruce las seis puertas verás aquí su detalle.</div></div>";
    }
  }

  function pintarFeed(llegadas) {
    const cont = $("#feed-lista");
    if (!cont) return;
    if (!llegadas.length) {
      cont.innerHTML = '<div class="vacio">Todavía no termina ninguna factura su recorrido…</div>';
      return;
    }
    cont.innerHTML = llegadas.slice().reverse().map((c) => {
      const activo = seleccion === "caso:" + c.id ? " activo" : "";
      return '<button class="feed-item' + activo + '" type="button" data-caso="' + esc(c.id) + '">' +
        '<span class="feed-hora">' + fmt(c.tSalida) + "</span>" +
        '<span class="feed-tit"><b>' + esc(c.id) + "</b> " + esc(c.titulo) + "</span>" +
        '<span class="feed-sub"><span class="pill mini ' + c.categoria + '">' + ETQ_FEED[c.categoria] +
        "</span><span>→ " + esc(ETQ_SALIDA[c.categoria]) + "</span></span></button>";
    }).join("");
  }

  function pintarTicker(ev) {
    const cont = $("#ticker");
    if (!cont) return;
    if (!ev) {
      cont.innerHTML = '<span class="tick-etq"><i></i>En vivo</span><span class="tick-txt">Esperando la primera factura…</span>';
      return;
    }
    const c = ev.caso;
    if (ev.tipo === "salida") {
      cont.innerHTML = '<span class="tick-etq"><i></i>En vivo</span>' +
        '<span class="tick-hora">' + fmt(ev.t) + "</span>" +
        '<span class="tick-txt"><b>' + esc(c.id) + "</b> completa su recorrido</span>" +
        '<span class="pill mini ' + c.categoria + '">' + ETQ_FEED[c.categoria] + "</span>" +
        "<span>→ " + esc(ETQ_SALIDA[c.categoria]) + "</span>";
      return;
    }
    const paso = c.pasos.find((p) => p.gate === ev.gate);
    const gate = GATE_POR_ID[ev.gate];
    let extra;
    if (!paso.hallazgos.length) {
      extra = '<span class="pill mini neutra">Sin hallazgos</span><span>→ sigue a la siguiente puerta</span>';
    } else {
      const nb = paso.hallazgos.filter((h) => h.gravedad === "BLOQUEO").length;
      const na = paso.hallazgos.length - nb;
      const actores = Array.from(new Set(paso.hallazgos.map((h) => LINEAS[h.linea].agente)));
      const pills = (nb ? '<span class="pill mini bloqueo">' + nb + (nb === 1 ? " bloqueo" : " bloqueos") + "</span>" : "") +
        (na ? '<span class="pill mini alerta">' + na + (na === 1 ? " alerta" : " alertas") + "</span>" : "");
      const idx = GATE_IDS.indexOf(ev.gate);
      const sigue = idx === GATE_IDS.length - 1 ? "→ pasa a la decisión final" : "→ sigue a " + GATE_IDS[idx + 1];
      extra = pills + "<span>→ aviso a " + esc(actores.join(" y ")) + " · " + esc(sigue) + "</span>";
    }
    cont.innerHTML = '<span class="tick-etq"><i></i>En vivo</span>' +
      '<span class="tick-hora">' + fmt(ev.t) + "</span>" +
      '<span class="tick-txt"><b>' + esc(c.id) + "</b> entra a " + esc(ev.gate + " · " + gate.nombre) + "</span>" + extra;
  }

  /* ---------- Fichas y avisos en movimiento ---------- */
  function actualizarFicha(c, t, tieneBloqueo, tieneAlerta, todas) {
    const s = (t - c.tEmite) * VEL;
    const activa = s >= 0 && s < c.ruta.largo;
    let el = fichasDOM.get(c.id);
    if (!activa) {
      if (el) {
        el.remove();
        fichasDOM.delete(c.id);
      }
      return;
    }
    if (!el) {
      el = document.createElementNS(NS, "g");
      el.dataset.caso = c.id;
      const rect = document.createElementNS(NS, "rect");
      rect.setAttribute("x", "-24");
      rect.setAttribute("y", "-10");
      rect.setAttribute("width", "48");
      rect.setAttribute("height", "20");
      rect.setAttribute("rx", "5");
      const txt = document.createElementNS(NS, "text");
      txt.setAttribute("text-anchor", "middle");
      txt.setAttribute("y", "3.4");
      txt.textContent = c.id;
      el.appendChild(rect);
      el.appendChild(txt);
      capaFichas.appendChild(el);
      fichasDOM.set(c.id, el);
    }
    const pt = puntoEn(c.ruta, s);
    el.setAttribute("transform", "translate(" + pt[0].toFixed(1) + " " + pt[1].toFixed(1) + ")");
    let est = "neutro";
    if (tieneBloqueo) est = "bloqueo";
    else if (tieneAlerta) est = "alerta";
    else if (c.categoria === "limpia" && todas) est = "limpia";
    const clase = "ficha " + est;
    if (el.getAttribute("class") !== clase) el.setAttribute("class", clase);
  }

  function actualizarParticula(c, e, t) {
    const activa = t + 1e-9 >= e.tLanza && t + 1e-9 < e.tLlega;
    let el = particulasDOM.get(e.clave);
    if (!activa) {
      if (el) {
        el.remove();
        particulasDOM.delete(e.clave);
      }
      return;
    }
    const f = Math.min(1, Math.max(0, (t - e.tLanza) / (e.tLlega - e.tLanza)));
    // El aviso (una insignia con "!", no la ficha de la factura) recorre el
    // ramal dibujado: puerta -> reparto -> columna de su bandeja -> área.
    const pt = puntoEn(e.ruta, f * e.ruta.largo);
    const x = pt[0], y = pt[1];
    if (!el) {
      el = document.createElementNS(NS, "g");
      el.setAttribute("class", "aviso-viaja linea-" + e.aviso.linea + (e.aviso.gravedad === "BLOQUEO" ? " bloqueo" : " alerta"));
      const halo = document.createElementNS(NS, "circle");
      halo.setAttribute("class", "aviso-halo");
      halo.setAttribute("r", "10.5");
      const cuerpo = document.createElementNS(NS, "circle");
      cuerpo.setAttribute("class", "aviso-cuerpo");
      cuerpo.setAttribute("r", "8");
      const txt = document.createElementNS(NS, "text");
      txt.setAttribute("class", "aviso-signo");
      txt.setAttribute("text-anchor", "middle");
      txt.setAttribute("y", "3.6");
      txt.textContent = "!";
      el.appendChild(halo);
      el.appendChild(cuerpo);
      el.appendChild(txt);
      capaAvisos.appendChild(el);
      particulasDOM.set(e.clave, el);
    }
    el.setAttribute("transform", "translate(" + x.toFixed(1) + " " + y.toFixed(1) + ")");
  }

  /* ---------- Pintado por tiempo ---------- */
  function render(t) {
    const eps = 1e-9;
    let generadas = 0, clasificadas = 0, limpias = 0, alertas = 0, bloqueos = 0, avisosLlegados = 0;
    const avisosLinea = { prov: 0, teso: 0, fisc: 0, sist: 0 };
    const gateRec = {}, gateHall = {}, gateAv = {}, ultimoGolpe = {};
    GATE_IDS.forEach((gid) => {
      gateRec[gid] = 0;
      gateHall[gid] = 0;
      gateAv[gid] = 0;
      ultimoGolpe[gid] = -9;
    });
    const ultimoRecibe = { prov: -9, teso: -9, fisc: -9, sist: -9 };
    const ultimaSalida = { limpia: -9, alerta: -9, bloqueo: -9 };
    const salidasN = { limpia: 0, alerta: 0, bloqueo: 0 };
    let d1si = 0, d1no = 0, d2si = 0, d2no = 0;
    const llegadas = [];

    let ultimoEv = null;
    for (let i = 0; i < EVENTOS.length; i++) {
      if (EVENTOS[i].t <= t + eps) ultimoEv = EVENTOS[i];
      else break;
    }

    for (let ci = 0; ci < CASOS.length; ci++) {
      const c = CASOS[ci];
      if (t + eps >= c.tEmite) generadas++;
      let tieneBloqueo = false, tieneAlerta = false, todas = true;
      for (let pi = 0; pi < c.pasos.length; pi++) {
        const paso = c.pasos[pi];
        const tG = c.tPuerta[paso.gate];
        if (t + eps < tG) {
          todas = false;
          continue;
        }
        gateRec[paso.gate]++;
        if (paso.hallazgos.length) {
          gateHall[paso.gate]++;
          gateAv[paso.gate] += paso.hallazgos.length;
          if (tG > ultimoGolpe[paso.gate]) ultimoGolpe[paso.gate] = tG;
          for (let hi = 0; hi < paso.hallazgos.length; hi++) {
            const g = paso.hallazgos[hi].gravedad;
            if (g === "BLOQUEO") tieneBloqueo = true;
            else if (g === "ALERTA") tieneAlerta = true;
          }
        }
      }
      if (t + eps >= c.tD1) {
        if (c.categoria === "bloqueo") d1si++;
        else d1no++;
      }
      if (c.categoria !== "bloqueo" && t + eps >= c.tD2) {
        if (c.categoria === "alerta") d2si++;
        else d2no++;
      }
      for (let ei = 0; ei < c.envios.length; ei++) {
        const e = c.envios[ei];
        if (t + eps >= e.tLlega) {
          avisosLlegados++;
          avisosLinea[e.aviso.linea]++;
          if (e.tLlega > ultimoRecibe[e.aviso.linea]) ultimoRecibe[e.aviso.linea] = e.tLlega;
        }
        actualizarParticula(c, e, t);
      }
      const llego = t + eps >= c.tSalida;
      if (llego) {
        clasificadas++;
        salidasN[c.categoria]++;
        if (c.categoria === "limpia") limpias++;
        else if (c.categoria === "alerta") alertas++;
        else bloqueos++;
        llegadas.push(c);
        if (c.tSalida > ultimaSalida[c.categoria]) ultimaSalida[c.categoria] = c.tSalida;
      }
      const chip = chips[c.id];
      if (chip) chip.classList.toggle("llegada", llego);
      actualizarFicha(c, t, tieneBloqueo, tieneAlerta, todas);
    }

    /* Metricas */
    setTxt($("#m-gen"), String(generadas));
    setTxt($("#m-cla"), String(clasificadas));
    setTxt($("#m-lim"), String(limpias));
    setTxt($("#m-ale"), String(alertas));
    setTxt($("#m-blo"), String(bloqueos));
    setTxt($("#m-avi"), String(avisosLlegados));

    /* Puertas */
    for (const gid of GATE_IDS) {
      const d = puertasDom[gid];
      setTxt(d.rec, String(gateRec[gid]));
      setTxt(d.hall, String(gateHall[gid]));
      setTxt(d.av, String(gateAv[gid]));
      setTxt(d.pill, String(gateAv[gid]));
      if (d.el) {
        const activo = ultimoGolpe[gid] > 0 && t + eps >= ultimoGolpe[gid] && (t - ultimoGolpe[gid]) < 0.42;
        d.el.classList.toggle("golpe", activo);
      }
    }

    /* Reparto, decisiones y salidas */
    setTxt(dom.repartoN, String(avisosLlegados));
    setTxt(dom.d1si, String(d1si));
    setTxt(dom.d1no, String(d1no));
    setTxt(dom.d2si, String(d2si));
    setTxt(dom.d2no, String(d2no));
    setTxt(dom.outLimpia, String(salidasN.limpia));
    setTxt(dom.outAlerta, String(salidasN.alerta));
    setTxt(dom.outBloqueo, String(salidasN.bloqueo));

    /* Bandejas de responsables */
    for (const k of CLAVES_AGENTE) {
      const b = dom.bandejas[k];
      const total = LINEAS[k].avisos;
      setTxt(b.n, String(avisosLinea[k]));
      if (b.barra) {
        const w = total ? (ANCHO_BARRA * avisosLinea[k] / total) : 0;
        b.barra.setAttribute("width", w.toFixed(1));
      }
      if (b.el) {
        const activo = ultimoRecibe[k] > 0 && t + eps >= ultimoRecibe[k] && (t - ultimoRecibe[k]) < 0.5;
        b.el.classList.toggle("recibe", activo);
      }
    }

    const salidasEl = { limpia: dom.salidaLimpia, alerta: dom.salidaAlerta, bloqueo: dom.salidaBloqueo };
    for (const cat of ["limpia", "alerta", "bloqueo"]) {
      const el = salidasEl[cat];
      if (!el) continue;
      const activo = ultimaSalida[cat] > 0 && t + eps >= ultimaSalida[cat] && (t - ultimaSalida[cat]) < 0.5;
      el.classList.toggle("recibe", activo);
    }

    /* Feed, detalle y ticker */
    llegadas.sort((a, b) => a.tSalida - b.tSalida);
    const feedKey = llegadas.map((c) => c.id).join(",") + "|" + (seleccion || "");
    if (feedKey !== ultimoFeedKey) {
      ultimoFeedKey = feedKey;
      pintarFeed(llegadas);
    }
    setTxt($("#feed-cuenta"), clasificadas + " de " + CASOS.length + " facturas");

    ultimaLlegada = llegadas.length ? llegadas[llegadas.length - 1] : null;
    const detKey = seleccion ? "sel:" + seleccion : (ultimaLlegada ? "auto:" + ultimaLlegada.id : "vacio");
    if (detKey !== ultimoDetalleKey) {
      ultimoDetalleKey = detKey;
      pintarDetalle();
    }

    const tickKey = ultimoEv ? (ultimoEv.caso.id + ":" + ultimoEv.tipo + ":" + (ultimoEv.gate || "")) : "vacio";
    if (tickKey !== ultimoTickerKey) {
      ultimoTickerKey = tickKey;
      pintarTicker(ultimoEv);
    }

    /* Controles */
    const slider = $("#tiempo");
    if (slider && Math.abs(Number(slider.value) - t) > 0.03) slider.value = t.toFixed(2);
    setTxt($("#reloj"), fmt(t) + " / " + fmt(TOTAL));
    let estado;
    if (t >= TOTAL - 1e-6) estado = "Recorrido completo · " + clasificadas + " de " + CASOS.length + " facturas clasificadas";
    else if (jugando) estado = "Recorriendo el diagrama · " + clasificadas + " de " + CASOS.length + " clasificadas";
    else if (t <= 1e-6) estado = "En pausa · listo para iniciar";
    else estado = "En pausa · " + clasificadas + " de " + CASOS.length + " clasificadas";
    setTxt($("#estado-repro"), estado);
    const panel = $("#panel");
    if (panel) panel.dataset.estado = t >= TOTAL - 1e-6 ? "completo" : (jugando ? "jugando" : "pausa");
  }

  function actualizarBoton() {
    const btn = $("#btn-play");
    if (!btn) return;
    let txt;
    if (jugando) txt = "❚❚ Pausar";
    else if (tActual >= TOTAL - 0.01) txt = "▶ Repetir";
    else if (tActual <= 0.001) txt = "▶ Iniciar recorrido";
    else txt = "▶ Reanudar";
    btn.textContent = txt;
  }

  function loop(ts) {
    if (miGeneracion !== generacionPanel) return;
    if (ultimoTS == null) ultimoTS = ts;
    const dt = Math.min(0.08, Math.max(0, (ts - ultimoTS) / 1000));
    ultimoTS = ts;
    if (jugando) {
      if (tActual < TOTAL) {
        tActual = Math.min(TOTAL, tActual + dt * velocidad);
        render(tActual);
      }
      if (tActual >= TOTAL - 1e-9) {
        tActual = TOTAL;
        jugando = false;
        render(tActual);
        actualizarBoton();
      }
    }
    window.requestAnimationFrame(loop);
  }

  /* ---------- Eventos ---------- */
  function alternarSeleccion(token) {
    if (!token) return;
    seleccion = seleccion === token ? null : token;
    ultimoDetalleKey = null;
    ultimoFeedKey = null;
    render(tActual);
  }

  function seleccionarCaso(id) {
    if (!POR_ID[id]) return;
    seleccion = seleccion === "caso:" + id ? null : "caso:" + id;
    ultimoDetalleKey = null;
    ultimoFeedKey = null;
    render(tActual);
  }

  const svg = $("#mapa");
  if (svg) {
    svg.addEventListener("click", (ev) => {
      const g = ev.target.closest ? ev.target.closest("[data-sel]") : null;
      if (g) alternarSeleccion(g.dataset.sel);
    });
    svg.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      const g = ev.target.closest ? ev.target.closest("[data-sel]") : null;
      if (g) {
        ev.preventDefault();
        alternarSeleccion(g.dataset.sel);
      }
    });
  }

  const feedLista = $("#feed-lista");
  if (feedLista) {
    feedLista.addEventListener("click", (ev) => {
      const b = ev.target.closest ? ev.target.closest("button[data-caso]") : null;
      if (b) seleccionarCaso(b.dataset.caso);
    });
  }

  const detalle = $("#detalle");
  if (detalle) {
    detalle.addEventListener("click", (ev) => {
      const volver = ev.target.closest ? ev.target.closest("[data-volver]") : null;
      if (volver) {
        seleccion = null;
        ultimoDetalleKey = null;
        ultimoFeedKey = null;
        render(tActual);
        return;
      }
      const fila = ev.target.closest ? ev.target.closest("[data-caso]") : null;
      if (fila) seleccionarCaso(fila.dataset.caso);
    });
  }

  const btnPlay = $("#btn-play");
  if (btnPlay) {
    btnPlay.addEventListener("click", () => {
      if (jugando) {
        jugando = false;
      } else {
        if (tActual >= TOTAL - 1e-6) {
          tActual = 0;
          seleccion = null;
        }
        jugando = true;
        ultimoTS = null;
      }
      render(tActual);
      actualizarBoton();
    });
  }

  const btnStep = $("#btn-step");
  if (btnStep) {
    btnStep.addEventListener("click", () => {
      jugando = false;
      const siguiente = EVENTOS.find((e) => e.t > tActual + 0.002);
      tActual = siguiente ? Math.min(TOTAL, siguiente.t) : TOTAL;
      render(tActual);
      actualizarBoton();
    });
  }

  const btnReset = $("#btn-reset");
  if (btnReset) {
    btnReset.addEventListener("click", () => {
      tActual = 0;
      seleccion = null;
      ultimoTS = null;
      jugando = true;
      render(tActual);
      actualizarBoton();
    });
  }

  const btnAll = $("#btn-all");
  if (btnAll) {
    btnAll.addEventListener("click", () => {
      jugando = false;
      tActual = TOTAL;
      render(tActual);
      actualizarBoton();
    });
  }

  $$(".vel").forEach((b) => {
    b.addEventListener("click", () => {
      velocidad = Number(b.dataset.vel) || 1;
      $$(".vel").forEach((x) => x.classList.toggle("activo", x === b));
    });
  });

  const slider = $("#tiempo");
  if (slider) {
    slider.min = "0";
    slider.max = TOTAL.toFixed(2);
    slider.addEventListener("input", () => {
      jugando = false;
      tActual = Math.max(0, Math.min(TOTAL, parseFloat(slider.value) || 0));
      render(tActual);
      actualizarBoton();
    });
  }

    // El diagrama arranca alineado a la izquierda: en pantallas angostas se
    // desliza de lado a lado, pero siempre se empieza por el inicio del flujo.
    const mapaScroll = $(".mapa-scroll");
    if (mapaScroll) mapaScroll.scrollLeft = 0;

    document.documentElement.classList.add("js");
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      tActual = TOTAL;
      jugando = false;
    } else {
      tActual = 0;
      jugando = true;
    }
    render(tActual);
    actualizarBoton();
    window.requestAnimationFrame(loop);
  }

  /* ---------- Arranque y cambio de semilla ---------- */
  const datosIniciales = JSON.parse(document.getElementById("datos-panel").textContent);
  const panelesSemilla = JSON.parse(document.getElementById("paneles-semilla").textContent || "{}");
  const barraSemillas = document.getElementById("semillas");

  function activarSemilla(clave) {
    if (!barraSemillas || !panelesSemilla[clave]) return false;
    const raiz = document.getElementById("panel-raiz");
    if (!raiz) return false;
    raiz.innerHTML = panelesSemilla[clave].html;
    const scriptDatos = document.getElementById("datos-panel");
    if (scriptDatos) {
      scriptDatos.textContent = JSON.stringify(panelesSemilla[clave].datos).replace(/</g, "\\u003c");
    }
    Array.from(barraSemillas.querySelectorAll("[data-semilla]")).forEach((b) => {
      const activa = b.dataset.semilla === clave;
      b.classList.toggle("activa", activa);
      b.setAttribute("aria-pressed", activa ? "true" : "false");
    });
    iniciarPanel(panelesSemilla[clave].datos);
    return true;
  }

  if (barraSemillas) {
    barraSemillas.addEventListener("click", (ev) => {
      const b = ev.target.closest ? ev.target.closest("button[data-semilla]") : null;
      if (b) activarSemilla(b.dataset.semilla);
    });
  }

  iniciarPanel(datosIniciales);
})();
