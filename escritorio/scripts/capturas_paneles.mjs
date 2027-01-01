// Capturas de evidencia de los paneles de Auditoría.
// Sirve el build dist-auditoria y responde la API con datos de ejemplo en la
// misma máquina; no toca bases reales ni producción.
// Uso: node scripts/capturas_paneles.mjs [carpeta_salida]

import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const aqui = path.dirname(fileURLToPath(import.meta.url));
const escritorio = path.resolve(aqui, "..");
const dist = path.join(escritorio, "dist-auditoria");
const salida = path.resolve(process.argv[2] || path.join(escritorio, "..", "docs", "capturas-paneles"));
fs.mkdirSync(salida, { recursive: true });

const tipos = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2" };
const servidor = http.createServer((req, res) => {
  const url = new URL(req.url || "/", "http://127.0.0.1");
  let ruta = path.join(dist, decodeURIComponent(url.pathname));
  if (!ruta.startsWith(dist) || !fs.existsSync(ruta) || fs.statSync(ruta).isDirectory()) ruta = path.join(dist, "index.html");
  res.writeHead(200, { "Content-Type": tipos[path.extname(ruta)] || "application/octet-stream" });
  fs.createReadStream(ruta).pipe(res);
});
await new Promise((resolve) => servidor.listen(0, "127.0.0.1", resolve));
const puerto = servidor.address().port;
const base = `http://127.0.0.1:${puerto}`;

const uuid1 = "11111111-1111-1111-1111-111111111111";
const uuid2 = "22222222-2222-2222-2222-222222222222";
const etapas = [
  ["recepcion", "Recepción del archivo"],
  ["lectura", "Lectura del CFDI"],
  ["g1", "G1 · Integridad"],
  ["g2", "G2 · Vigencia"],
  ["g3", "G3 · Cuadre aritmético"],
  ["g4", "G4 · Conciliación y complementos"],
  ["g5", "G5 · Categorización"],
  ["g6", "G6 · Pre-flight"],
  ["dictamen", "Dictamen de la factura"],
];
const monitoreo = {
  servidor_ahora: new Date().toISOString(),
  parametros: { umbral_etapa_minutos: 30, umbral_worker_segundos: 120 },
  worker: { servicio: "auditoria", latido_en: new Date(Date.now() - 8000).toISOString(), edad_segundos: 8, reportando: true, umbral_segundos: 120 },
  datos_recientes: true,
  ultimo_evento_en: new Date(Date.now() - 15000).toISOString(),
  estado_general: "alerta",
  alertas: [{ codigo: "etapa_atorada", gravedad: "media", etapa: "g4", uuid_cfdi: uuid2, mensaje: "G4 · Conciliación y complementos tiene una factura detenida hace 1.4 h (umbral 30 min).", desde: new Date(Date.now() - 5000000).toISOString() }],
  etapas: etapas.map(([etapa, nombre], indice) => ({
    etapa, nombre,
    en_espera: indice === 8 ? 1 : 0,
    en_proceso: etapa === "g4" ? 1 : 0,
    terminadas: etapa === "g4" ? 11 : indice === 8 ? 11 : 12,
    con_alerta: ["g2", "g4", "dictamen"].includes(etapa) ? 2 : 0,
    con_error: etapa === "lectura" ? 1 : 0,
    tiempo_promedio_seg: [0.8, 1.4, 0.6, 1.1, 0.5, 2.3, 1.6, 0.9, 1.2][indice],
    mas_atrasada: etapa === "g4" ? { uuid_cfdi: uuid2, etapa_actual: "g4", estado_actual: "ok", desde: new Date(Date.now() - 5000000).toISOString(), horas: 1.4, nombre_emisor: "Lácteos del Bajío, S.A.", rfc_emisor: "LAC850101AB1", total: "3480.00", moneda: "MXN" } : null,
  })),
  resumen: { total_facturas: 13, en_proceso: 1, terminadas: 12, con_alerta: 2, con_error: 0, trabajos_pendientes: 1, trabajos_procesando: 0 },
};
const facturaEtapa = [
  { uuid_cfdi: uuid1, estado_etapa: "ok", etiqueta: "Dictamen", detalle: "LISTO · 0 bloqueo(s), 0 alerta(s)", etapa_actual: "dictamen", estado_actual: "ok", ultimo_evento_en: new Date(Date.now() - 60000).toISOString(), es_etapa_actual: true, nombre_emisor: "NDI Servicios, S.A.", rfc_emisor: "NDI150203K21", total_factura: "1160.00", moneda: "MXN", fecha: "2026-11-20" },
  { uuid_cfdi: uuid2, estado_etapa: "alerta", etiqueta: "Dictamen", detalle: "EXCEPCION · 1 bloqueo(s), 1 alerta(s)", etapa_actual: "dictamen", estado_actual: "excepcion", ultimo_evento_en: new Date(Date.now() - 120000).toISOString(), es_etapa_actual: true, nombre_emisor: "Lácteos del Bajío, S.A.", rfc_emisor: "LAC850101AB1", total_factura: "3480.00", moneda: "MXN", fecha: "2026-11-21" },
];
const recorrido = {
  factura: { uuid_cfdi: uuid1, rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", fecha: "2026-11-20", total: "1160.00", moneda: "MXN" },
  recorrido: etapas.map(([etapa, nombre], indice) => ({
    id: indice + 1, etapa, estado: "ok", etiqueta: nombre,
    detalle: indice === 8 ? "LISTO · 0 bloqueo(s), 0 alerta(s)" : indice === 4 ? "Sin observaciones" : "Etapa completada",
    hora: new Date(Date.now() - (9 - indice) * 1500).toISOString(), resultado: "ok", motivo: indice === 8 ? "LISTO · 0 bloqueo(s), 0 alerta(s)" : "Sin observaciones",
  })),
  resultado_automatico: { auditoria_id: "aud-1", estado: "EXCEPCION", cuenta: "610.01 Servicios", ejecutada_en: new Date(Date.now() - 3600000).toISOString(), bloqueos: 1, alertas: 1, hallazgos: [{ id: 1, gate: "G3", codigo: "FISCAL_IVA", gravedad: "BLOQUEO", mensaje: "El IVA trasladado no coincide con la suma de conceptos.", estado: "abierto" }] },
  resultado_efectivo: { estado: "LISTO", cuenta: "610.01 Servicios", fuente_estado: "manual", fuente_cuenta: "automatico", vigente: "manual" },
};
const progresoSegunda = {
  periodo: { anio: 2026, mes: 11 },
  total: 11,
  total_facturas: 13,
  con_segunda_revision: 9,
  faltan: 2,
  porcentaje: 81.82,
  pendientes_confirmar: 1,
  listas_para_confirmar: 1,
  en_revision: 0,
  atrasadas: 0,
  numero_excluidas: 2,
  excluidas: [
    { id: "f-90", uuid_cfdi: "fd000001-0000-4000-8000-000000000001", rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", fecha: "2026-11-10", total: "580.00", moneda: "MXN", estado_efectivo: "EXCEPCION", motivo_exclusion: "cancelada" },
    { id: "f-91", uuid_cfdi: "fd000001-0000-4000-8000-000000000002", rfc_emisor: "LAC850101AB1", nombre_emisor: "Traslado de mercancía, S.A.", fecha: "2026-11-12", total: "0.00", moneda: "MXN", estado_efectivo: "LISTO", motivo_exclusion: "traslado" },
  ],
  calendario: {
    periodo: { anio: 2026, mes: 11 },
    fecha_prevista: "2026-11-30",
    origen_fecha: "configurada",
    dias_habiles: 5,
    inicio_segunda_revision: "2026-11-23",
    hoy: "2026-11-25",
    dias_restantes: 5,
    segunda_revision_iniciada: true,
    cierre_vencido: false,
  },
  dias_restantes: 5,
  fecha_prevista: "2026-11-30",
  inicio_segunda_revision: "2026-11-23",
  segunda_revision_iniciada: true,
  solo_faltan: false,
  puede_controlar: true,
  facturas: [
    { id: "f-1", uuid_cfdi: uuid1, rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", fecha: "2026-11-20", total: "1160.00", moneda: "MXN", estado_efectivo: "LISTO", fuente_estado: "manual", auditoria_sistema: { id: "as-1", ejecutada_en: new Date(Date.now() - 7200000).toISOString(), version_reglas: "2026-12-25.2", resultado: "LISTO", resultado_efectivo: "LISTO", hallazgos: [], bloqueos: [], estado: "vigente" }, segunda_revision: { id: "sr-1", origen: "usuario", otorgado_por: { id: "u-1", email: "fiscal@empresa.mx", nombre: "Fiscal" }, otorgado_en: new Date(Date.now() - 3600000).toISOString(), motivo: "Revisada la tasa contra el XML", estado: "vigente" }, falta: false, motivo: null },
    { id: "f-2", uuid_cfdi: uuid2, rfc_emisor: "LAC850101AB1", nombre_emisor: "Lácteos del Bajío, S.A.", fecha: "2026-11-21", total: "3480.00", moneda: "MXN", estado_efectivo: "LISTO", fuente_estado: "manual", auditoria_sistema: { id: "as-2", ejecutada_en: new Date(Date.now() - 5400000).toISOString(), version_reglas: "2026-12-25.2", resultado: "LISTO", resultado_efectivo: "LISTO", hallazgos: [], bloqueos: [], estado: "vigente" }, segunda_revision: null, primer_listo: { origen: "usuario", usuario: { id: "u-1", email: "fiscal@empresa.mx", nombre: "Fiscal" }, motivo: "Aceptada diferencia de OC" }, requiere_motivo_confirmacion: true, lista_para_confirmar: true, misma_persona_que_primero: false, puede_confirmar: true, falta: true, motivo: "sin_confirmacion" },
  ],
};
const control = {
  pausado: false, motivo: null, actualizado_por: null, actualizado_en: null,
  parametros: { umbral_etapa_minutos: 30, umbral_worker_segundos: 120 },
  puede_controlar: true,
  reprocesos: [{ id: "tr-1", estado: "terminado", parametros: { uuid_cfdi: uuid1, desde_etapa: "g3", motivo: "revisar cuadre aritmético" }, error: null, creado_en: new Date(Date.now() - 4000000).toISOString(), terminado_en: new Date(Date.now() - 3900000).toISOString() }],
  ajustes_recientes: [{ id: "aj-1", factura_uuid: uuid1, tipo: "resultado", campo: "estado", valor_anterior: "EXCEPCION", valor_nuevo: "LISTO", motivo: "fiscalista revisó la tasa manualmente", estado: "vigente", creado_en: new Date(Date.now() - 3000000).toISOString(), creado_por: { email: "fiscal@empresa.mx", nombre: "Fiscal" } }],
};
const detalleControl = {
  factura: { uuid_cfdi: uuid1, rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", fecha: "2026-11-20", total: "1160.00", moneda: "MXN" },
  resultado_automatico: recorrido.resultado_automatico,
  ajustes: [{ id: "aj-1", factura_uuid: uuid1, tipo: "resultado", campo: "estado", valor_anterior: "EXCEPCION", valor_nuevo: "LISTO", motivo: "fiscalista revisó la tasa manualmente", estado: "vigente", creado_en: new Date(Date.now() - 3000000).toISOString(), creado_por: { email: "fiscal@empresa.mx", nombre: "Fiscal" } }],
  resultado_efectivo: recorrido.resultado_efectivo,
  periodo_cerrado: null, puede_controlar: true,
};
const analisis = {
  empresa: { id: "emp-1", nombre: "Empresa Demostración, S.A. de C.V.", rfc: "DEMO010101AA1" },
  periodo: { anio: 2026, mes: 11, desde: "2026-11-01", hasta: "2026-12-01" },
  volumen: 13, monto_total: "184920.40",
  figuras: [
    { clave: "volumen", etiqueta: "Volumen", total: 13, grupo: "volumen" },
    { clave: "aprobados", etiqueta: "Aprobados", total: 8, grupo: "aprobados" },
    { clave: "alertas", etiqueta: "Con alertas", total: 2, grupo: "alertas" },
    { clave: "bloqueos", etiqueta: "Con bloqueos", total: 3, grupo: "bloqueos" },
    { clave: "sin_auditoria", etiqueta: "Sin auditoría", total: 0, grupo: "sin_auditoria" },
  ],
  causas: [
    { codigo: "CONC_SIN_OC", gate: "G4", gravedad: "BLOQUEO", mensaje: "La factura no tiene cotización u orden de compra asociada.", total: 3 },
    { codigo: "FISCAL_IVA", gate: "G3", gravedad: "BLOQUEO", mensaje: "El IVA trasladado no coincide con la suma de conceptos.", total: 1 },
    { codigo: "CAT_SIN_REGLA", gate: "G5", gravedad: "ALERTA", mensaje: "Sin regla contable para el concepto.", total: 2 },
    { codigo: "CONC_PUE_SIN_PAGO", gate: "G4", gravedad: "ALERTA", mensaje: "PUE sin pago registrado.", total: 2 },
  ],
  proveedores: [
    { rfc_emisor: "LAC850101AB1", nombre_emisor: "Lácteos del Bajío, S.A.", total_facturas: 4, incidencias: 2, bloqueos: 1, alertas: 1, monto: "58400.00" },
    { rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", total_facturas: 5, incidencias: 1, bloqueos: 1, alertas: 0, monto: "71200.00" },
    { rfc_emisor: "AGA180912Q34", nombre_emisor: "Agregados del Norte, S.A.", total_facturas: 4, incidencias: 0, bloqueos: 0, alertas: 0, monto: "55320.40" },
  ],
  resolucion: { solo: 8, a_mano: 2, pendientes: 3, total: 13, porcentaje_solo: 61.54, porcentaje_a_mano: 15.38, porcentaje_pendientes: 23.08 },
};
const listaAnalisis = {
  periodo: [2026, 11], grupo: "aprobados", total: 8,
  facturas: [
    { uuid_cfdi: uuid1, rfc_emisor: "NDI150203K21", nombre_emisor: "NDI Servicios, S.A.", fecha: "2026-11-20", total: "1160.00", moneda: "MXN", categoria: "aprobados", resolucion: "a_mano", tiene_ajuste: true, estado_automatico: "EXCEPCION", cuenta_automatica: "610.01 Servicios", estado_efectivo: "LISTO", cuenta_efectiva: "610.01 Servicios", fuente_estado: "manual", fuente_cuenta: "automatico" },
    { uuid_cfdi: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", rfc_emisor: "AGA180912Q34", nombre_emisor: "Agregados del Norte, S.A.", fecha: "2026-11-18", total: "23200.00", moneda: "MXN", categoria: "aprobados", resolucion: "solo", tiene_ajuste: false, estado_automatico: "LISTO", cuenta_automatica: "610.01 Servicios", estado_efectivo: "LISTO", cuenta_efectiva: "610.01 Servicios", fuente_estado: "automatico", fuente_cuenta: "automatico" },
  ],
};

const navegador = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
const contexto = await navegador.newContext({ viewport: { width: 1500, height: 1050 }, deviceScaleFactor: 1 });
const pagina = await contexto.newPage();
await pagina.addInitScript((servidorUrl) => {
  localStorage.setItem("auditoria.config", JSON.stringify({ servidor: servidorUrl, conexiones: [], token: "token-demo-capturas", recordado: null }));
}, base);
await pagina.route("**/api/v1/**", async (route) => {
  const url = new URL(route.request().url());
  const ruta = url.pathname;
  const metodo = route.request().method();
  const json = (cuerpo, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(cuerpo) });
  if (ruta === "/api/v1/yo") return json({ usuario: { id: "u-1", email: "admin@empresa.mx", nombre: "Ana Administradora", rol: "administrador", mfa_activo: false }, empresa: { id: "emp-1", nombre: "Empresa Demostración, S.A. de C.V.", rfc: "DEMO010101AA1" } });
  if (ruta === "/api/v1/facturas") return json({ facturas: [], total: 0, limite: 100, offset: 0 });
  if (ruta === "/api/v1/paneles/monitoreo") return json(monitoreo);
  if (ruta.startsWith("/api/v1/paneles/monitoreo/etapas/")) return json({ etapa: "dictamen", nombre: "Dictamen de la factura", total: 2, facturas: facturaEtapa });
  if (ruta.startsWith("/api/v1/paneles/monitoreo/facturas/")) return json(recorrido);
  if (ruta === "/api/v1/paneles/control" && metodo === "GET") return json(control);
  if (ruta === "/api/v1/paneles/control/segunda-revision") return json(progresoSegunda);
  if (ruta.startsWith("/api/v1/paneles/control/facturas/")) return json(detalleControl);
  if (ruta === "/api/v1/paneles/control/ajustes" || ruta.includes("/ajustes")) return json({ ajustes: control.ajustes_recientes });
  if (ruta === "/api/v1/paneles/analisis") return json(analisis);
  if (ruta === "/api/v1/paneles/analisis/facturas") return json(listaAnalisis);
  if (metodo !== "GET") return json({ ok: true });
  return json({});
});

async function captura(nombre) {
  await pagina.waitForTimeout(350);
  await pagina.screenshot({ path: path.join(salida, nombre), fullPage: true });
  console.log("captura", nombre);
}

try {
  await pagina.goto(base, { waitUntil: "networkidle" });
  await pagina.getByRole("button", { name: "Monitoreo por etapa", exact: true }).click();
  await pagina.getByRole("heading", { name: "Monitoreo por etapa", level: 1 }).waitFor();
  await captura("01-monitoreo-por-etapa.png");

  await pagina.getByRole("button", { name: /Abrir etapa Dictamen de la factura/i }).click();
  await pagina.getByRole("heading", { name: /CFDI en Dictamen de la factura/i }).waitFor();
  await pagina.getByRole("button", { name: /11111111/ }).click();
  await pagina.getByRole("heading", { name: /Recorrido completo del CFDI/i }).waitFor();
  await captura("02-recorrido-cfdi.png");

  await pagina.getByRole("button", { name: "Control manual", exact: true }).click();
  await pagina.getByRole("heading", { name: "Control manual", level: 1 }).waitFor();
  await pagina.getByPlaceholder("UUID del CFDI").fill(uuid1);
  await pagina.getByRole("button", { name: "Abrir CFDI" }).click();
  await pagina.getByText("Resultado del CFDI").waitFor();
  await captura("03-control-manual.png");

  await pagina.getByRole("button", { name: "Análisis", exact: true }).click();
  await pagina.getByRole("heading", { name: "Análisis por empresa y periodo", level: 1 }).waitFor();
  await pagina.getByLabel("Año del análisis").fill("2026");
  await pagina.getByLabel("Mes del análisis").fill("11");
  await pagina.getByRole("button", { name: "Aplicar periodo" }).click();
  await pagina.getByRole("button", { name: /Abrir Aprobados: 8 CFDI/i }).waitFor();
  await pagina.getByRole("button", { name: /Abrir Aprobados: 8 CFDI/i }).click();
  await pagina.getByRole("heading", { name: "Aprobados" }).waitFor();
  await captura("04-analisis-por-periodo.png");
} finally {
  await navegador.close();
  servidor.close();
}
