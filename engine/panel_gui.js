/* Panel en vivo del simulador: reproduce la corrida real paso a paso. */
(function () {
  "use strict";

  const P = JSON.parse(document.getElementById("datos-panel").textContent);
  const NS = "http://www.w3.org/2000/svg";
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (m) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[m]));

  const LINEAS = P.lineas;
  const CLAVES_AGENTE = ["prov", "teso", "fisc", "sist"];
  const ETQ_PILL = { limpia: "Limpia · pasa", alerta: "Alerta · pasa", bloqueo: "No pasa · bloqueo" };
  const ETQ_FEED = { limpia: "Limpia", alerta: "Alerta", bloqueo: "Bloquea" };

  function fmt(seg) {
    const s = Math.max(0, seg == null ? 0 : seg);
    const m = Math.floor(s / 60);
    const r = Math.floor(s % 60);
    return String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0");
  }

  /* ---------- Geometria y tiempos ---------- */
  const rutas = {};
  $$("path.ruta").forEach((p) => { rutas[p.dataset.linea] = p; });
  const muestras = {};
  function muestrasDe(linea) {
    if (muestras[linea]) return muestras[linea];
    const path = rutas[linea];
    const largo = path.getTotalLength();
    const arr = [];
    for (let s = 0; s <= largo; s += 1) {
      const pt = path.getPointAtLength(s);
      arr.push({ s: s, y: pt.y });
    }
    muestras[linea] = arr;
    return arr;
  }
  function distanciaHastaY(linea, y) {
    const arr = muestrasDe(linea);
    for (let i = 0; i < arr.length; i++) {
      if (arr[i].y >= y) return arr[i].s;
    }
    return arr[arr.length - 1].s;
  }

  const CASOS = P.casos.map((c, i) => {
    const emision = i * P.ritmo.intervalo;
    const distancia = c.linea === "ctrl" ? rutas.ctrl.getTotalLength() : distanciaHastaY(c.linea, c.y);
    const duracion = distancia / P.ritmo.velocidad;
    return Object.assign({}, c, {
      idx: i, emision: emision, distancia: distancia, duracion: duracion, llegada: emision + duracion
    });
  });
  const POR_ID = {};
  CASOS.forEach((c) => { POR_ID[c.id] = c; });
  const TOTAL = Math.max.apply(null, CASOS.map((c) => c.llegada)) + 0.9;

  const EVENTOS = [];
  CASOS.forEach((c) => {
    EVENTOS.push({ t: c.emision, tipo: "emite", id: c.id });
    EVENTOS.push({ t: c.llegada, tipo: "clasifica", id: c.id });
  });
  EVENTOS.sort((a, b) => (a.t - b.t) || (a.tipo === "clasifica" ? -1 : 1));

  const TOTAL_AVISOS = CLAVES_AGENTE.reduce((s, k) => s + LINEAS[k].avisos, 0);

  /* ---------- Estado ---------- */
  let tActual = 0;
  let jugando = false;
  let velocidad = 1;
  let seleccion = null;
  let ultimoTS = null;
  let ultimoFeedKey = null;
  let ultimoDetalleKey = null;
  let ultimoTickerKey = null;
  const trenesDOM = new Map();
  const capaTrenes = $("#capa-trenes");
  const cacheTxt = {};

  function setTxt(el, valor) {
    if (!el) return;
    const clave = el.id || el;
    if (cacheTxt[clave] !== valor) {
      cacheTxt[clave] = valor;
      el.textContent = valor;
    }
  }

  /* ---------- Fragmentos HTML ---------- */
  function avisoHtml(a) {
    const clase = a.gravedad === "BLOQUEO" ? "bloqueo" : "alerta";
    const accion = a.accion ? '<div class="accion"><b>Acción:</b> ' + esc(a.accion) + "</div>" : "";
    return '<div class="aviso"><div class="aviso-top"><span class="pill mini ' + clase + '">' +
      esc(a.gravedad) + '</span><span class="codigo">' + esc(a.codigo) + "</span></div><p>" +
      esc(a.texto) + "</p>" + accion + "</div>";
  }

  function htmlDetalle(caso, seguimiento) {
    const L = LINEAS[caso.linea];
    const cab = '<div class="caja-tit"><span>' + (seguimiento ? "Última clasificada" : "Caso seleccionado") + "</span>" +
      (seguimiento ? "" : '<button class="link-btn" type="button" data-volver="1">Volver al seguimiento</button>') + "</div>";
    const n = caso.avisos.length;
    const destino = caso.linea === "ctrl" ? "Vía expresa · pasa a contabilizar" : L.nombre + " (" + L.agente + ")";
    const meta = n
      ? esc(caso.sector) + " · " + n + (n === 1 ? " aviso" : " avisos") + " · Destino: " + esc(destino)
      : "Sin hallazgos · Destino: contabilizar";
    const avisos = n
      ? caso.avisos.map(avisoHtml).join("")
      : '<div class="aviso"><p>Sin hallazgos. La factura pasa directo a contabilizar.</p></div>';
    const nota = caso.pendiente
      ? '<div class="det-nota"><b>Ajuste pendiente:</b> ' + esc(caso.pendiente) + "</div>"
      : "";
    return cab +
      '<div class="det-cab" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
      '<span class="det-id" style="--lc:' + L.color + '"><span class="det-linea-dot"></span>' + esc(caso.id) + "</span>" +
      '<span class="pill ' + caso.categoria + '">' + ETQ_PILL[caso.categoria] + "</span></div>" +
      '<h3 class="det-titulo">' + esc(caso.titulo) + "</h3>" +
      '<p class="det-meta">' + meta + "</p>" + avisos + nota +
      '<div class="det-pie"><span>El auditor acertó: esperado ' + esc(caso.esperadoEstado) +
      ", obtuvo " + esc(caso.estado) + " · veredicto PASA</span></div>";
  }

  function pintarDetalle(llegadasOrden) {
    const cont = $("#detalle");
    if (seleccion) {
      cont.innerHTML = htmlDetalle(POR_ID[seleccion], false);
    } else if (llegadasOrden.length) {
      cont.innerHTML = htmlDetalle(llegadasOrden[llegadasOrden.length - 1], true);
    } else {
      cont.innerHTML = '<div class="caja-tit"><span>Última clasificada</span></div>' +
        '<div class="vacio">El tren aún no llega a la primera estación. En cuanto se clasifique una factura verás aquí su detalle.</div>';
    }
  }

  function pintarFeed(llegadasOrden) {
    const cont = $("#feed-lista");
    if (!llegadasOrden.length) {
      cont.innerHTML = '<div class="vacio">El tren aún no llega a la primera estación…</div>';
      return;
    }
    cont.innerHTML = llegadasOrden.slice().reverse().map((c) => {
      const destino = c.linea === "ctrl" ? "Pasa limpia" : LINEAS[c.linea].agente;
      return '<button class="feed-item' + (seleccion === c.id ? " activo" : "") + '" type="button" data-caso="' + esc(c.id) + '">' +
        '<span class="feed-hora">' + fmt(c.llegada) + "</span>" +
        '<span class="feed-tit"><b>' + esc(c.id) + "</b> " + esc(c.titulo) + "</span>" +
        '<span class="feed-sub"><span class="pill mini ' + c.categoria + '">' + ETQ_FEED[c.categoria] +
        "</span><span>→ " + esc(destino) + "</span></span></button>";
    }).join("");
  }

  function pintarTicker(ultima) {
    const cont = $("#ticker");
    if (!ultima) {
      cont.innerHTML = '<span class="tick-etq"><i></i>En vivo</span><span class="tick-txt">Esperando la primera factura…</span>';
      return;
    }
    const destino = ultima.linea === "ctrl" ? "Pasa limpia a contabilizar" : LINEAS[ultima.linea].agente;
    cont.innerHTML = '<span class="tick-etq"><i></i>En vivo</span>' +
      '<span class="tick-hora">' + fmt(ultima.llegada) + "</span>" +
      '<span class="tick-txt"><b>' + esc(ultima.id) + "</b> " + esc(ultima.tituloMapa) + "</span>" +
      '<span class="pill mini ' + ultima.categoria + '">' + ETQ_FEED[ultima.categoria] + "</span>" +
      "<span>→ " + esc(destino) + "</span>";
  }

  /* ---------- Pintado por tiempo ---------- */
  function render(t) {
    const generadas = [];
    const llegadas = [];
    for (let i = 0; i < CASOS.length; i++) {
      const c = CASOS[i];
      if (c.emision <= t + 1e-9) generadas.push(c);
      if (c.llegada <= t + 1e-9) llegadas.push(c);
    }
    const llegadasOrden = llegadas.slice().sort((a, b) => a.llegada - b.llegada);
    const nLleg = llegadas.length;

    let limpias = 0, alertas = 0, bloqueos = 0, avisos = 0;
    const avisosLinea = { prov: 0, teso: 0, fisc: 0, sist: 0, ctrl: 0 };
    for (let i = 0; i < llegadas.length; i++) {
      const c = llegadas[i];
      if (c.categoria === "limpia") limpias++;
      else if (c.categoria === "alerta") alertas++;
      else bloqueos++;
      avisos += c.avisos.length;
      avisosLinea[c.linea] = (avisosLinea[c.linea] || 0) + c.avisos.length;
    }

    /* Estaciones */
    for (let i = 0; i < CASOS.length; i++) {
      const c = CASOS[i];
      if (c.linea === "ctrl") continue;
      const el = document.getElementById("est-" + c.id);
      if (!el) continue;
      const visitada = c.llegada <= t + 1e-9;
      el.classList.toggle("visitada", visitada);
      const desde = t - c.llegada;
      el.classList.toggle("flash", visitada && desde >= 0 && desde < 0.7);
    }

    /* Trenes */
    for (let i = 0; i < CASOS.length; i++) {
      const c = CASOS[i];
      const activo = c.emision <= t + 1e-9 && t + 1e-9 < c.llegada;
      let el = trenesDOM.get(c.id);
      if (activo) {
        if (!el) {
          el = document.createElementNS(NS, "g");
          el.setAttribute("class", "tren " + c.linea);
          const halo = document.createElementNS(NS, "circle");
          halo.setAttribute("r", "8.6");
          halo.setAttribute("class", "tren-halo");
          const dot = document.createElementNS(NS, "circle");
          dot.setAttribute("r", "5.6");
          dot.setAttribute("class", "tren-dot");
          el.appendChild(halo);
          el.appendChild(dot);
          capaTrenes.appendChild(el);
          trenesDOM.set(c.id, el);
        }
        const frac = c.duracion > 0 ? Math.min(1, Math.max(0, (t - c.emision) / c.duracion)) : 1;
        const pt = rutas[c.linea].getPointAtLength(c.distancia * frac);
        el.setAttribute("transform", "translate(" + pt.x.toFixed(1) + " " + pt.y.toFixed(1) + ")");
      } else if (el) {
        el.remove();
        trenesDOM.delete(c.id);
      }
    }

    /* Metricas */
    setTxt($("#m-gen"), String(generadas.length));
    setTxt($("#m-cla"), String(nLleg));
    setTxt($("#m-lim"), String(limpias));
    setTxt($("#m-ale"), String(alertas));
    setTxt($("#m-blo"), String(bloqueos));
    setTxt($("#m-avi"), String(avisos));

    /* Hub */
    setTxt($("#hub-motor"), "MOTOR · UBICA Y CLASIFICA · " + nLleg + "/" + CASOS.length);

    /* Terminales */
    setTxt($("#term-ctrl-n"), String(limpias));
    CLAVES_AGENTE.forEach((k) => {
      setTxt($("#term-" + k + "-n"), String(avisosLinea[k] || 0));
      setTxt($("#bandeja-" + k + "-n"), (avisosLinea[k] || 0) + " / " + LINEAS[k].avisos);
      const barra = $("#barra-" + k);
      if (barra) {
        const pct = LINEAS[k].avisos ? ((avisosLinea[k] || 0) / LINEAS[k].avisos) * 100 : 0;
        const w = pct.toFixed(1) + "%";
        if (barra.dataset.w !== w) {
          barra.dataset.w = w;
          barra.style.width = w;
        }
      }
    });
    setTxt($("#bandejas-tot"), avisos + " de " + TOTAL_AVISOS + " avisos");

    /* Feed */
    setTxt($("#feed-cuenta"), nLleg + " de " + CASOS.length + " facturas");
    const feedKey = llegadasOrden.map((c) => c.id).join(",") + "|" + (seleccion || "");
    if (feedKey !== ultimoFeedKey) {
      ultimoFeedKey = feedKey;
      pintarFeed(llegadasOrden);
    }

    /* Detalle */
    const ultima = llegadasOrden.length ? llegadasOrden[llegadasOrden.length - 1] : null;
    const detKey = seleccion ? "sel:" + seleccion : (ultima ? "auto:" + ultima.id : "vacio");
    if (detKey !== ultimoDetalleKey) {
      ultimoDetalleKey = detKey;
      pintarDetalle(llegadasOrden);
    }

    /* Ticker */
    const tickKey = ultima ? ultima.id : "vacio";
    if (tickKey !== ultimoTickerKey) {
      ultimoTickerKey = tickKey;
      pintarTicker(ultima);
    }

    /* Controles */
    const slider = $("#tiempo");
    if (slider && Math.abs(Number(slider.value) - t) > 0.03) slider.value = t.toFixed(2);
    setTxt($("#reloj"), fmt(t) + " / " + fmt(TOTAL));
    let estado;
    if (t >= TOTAL - 1e-6) estado = "Recorrido completo · " + nLleg + " de " + CASOS.length + " facturas clasificadas";
    else if (jugando) estado = "Recorriendo el pipeline · " + nLleg + " de " + CASOS.length + " clasificadas";
    else if (t <= 1e-6) estado = "En pausa · listo para iniciar";
    else estado = "En pausa · " + nLleg + " de " + CASOS.length + " clasificadas";
    setTxt($("#estado-repro"), estado);
    document.getElementById("panel").dataset.estado = t >= TOTAL - 1e-6 ? "completo" : (jugando ? "jugando" : "pausa");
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
  function alternarSeleccion(id) {
    if (!POR_ID[id]) return;
    seleccion = seleccion === id ? null : id;
    ultimoDetalleKey = null;
    ultimoFeedKey = null;
    render(tActual);
  }

  const svg = $("#mapa");
  if (svg) {
    svg.addEventListener("click", (ev) => {
      const g = ev.target.closest ? ev.target.closest("[data-caso]") : null;
      if (g) alternarSeleccion(g.dataset.caso);
    });
    svg.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      const g = ev.target.closest ? ev.target.closest("[data-caso]") : null;
      if (g) {
        ev.preventDefault();
        alternarSeleccion(g.dataset.caso);
      }
    });
  }

  const feedLista = $("#feed-lista");
  if (feedLista) {
    feedLista.addEventListener("click", (ev) => {
      const b = ev.target.closest ? ev.target.closest("button[data-caso]") : null;
      if (b) alternarSeleccion(b.dataset.caso);
    });
  }

  const detalle = $("#detalle");
  if (detalle) {
    detalle.addEventListener("click", (ev) => {
      const b = ev.target.closest ? ev.target.closest("[data-volver]") : null;
      if (b) {
        seleccion = null;
        ultimoDetalleKey = null;
        ultimoFeedKey = null;
        render(tActual);
      }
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
      tActual = siguiente ? siguiente.t : TOTAL;
      if (tActual > TOTAL) tActual = TOTAL;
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

  /* ---------- Arranque ---------- */
  const mapaScroll = $(".mapa-scroll");
  function centrarMapa() {
    if (mapaScroll && mapaScroll.scrollWidth > mapaScroll.clientWidth + 4) {
      mapaScroll.scrollLeft = (mapaScroll.scrollWidth - mapaScroll.clientWidth) / 2;
    }
  }
  centrarMapa();
  window.addEventListener("resize", centrarMapa);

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
})();
