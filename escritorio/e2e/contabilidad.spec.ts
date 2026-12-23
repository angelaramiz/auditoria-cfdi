import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Page } from "playwright";
import { spawnSync } from "node:child_process";
import { createHmac } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const ESCRITORIO = path.resolve(__dirname, "..");
const REPO = path.resolve(ESCRITORIO, "..");
const SERVIDOR = process.env.AUDITORIA_E2E_SERVIDOR_CONTABILIDAD || "http://127.0.0.1:8081";
const PYTHON =
  process.env.AUDITORIA_PYTHON ||
  (process.platform === "win32"
    ? path.join(REPO, ".venv", "Scripts", "python.exe")
    : path.join(REPO, ".venv", "bin", "python"));
const CONSERVAR = process.env.AUDITORIA_E2E_CONSERVAR === "1";

function dsnContabilidad(): string {
  if (process.env.AUDITORIA_E2E_DSN_CONTABILIDAD) return process.env.AUDITORIA_E2E_DSN_CONTABILIDAD;
  const env = path.join(REPO, ".env");
  if (fs.existsSync(env)) {
    for (const linea of fs.readFileSync(env, "utf8").split(/\r?\n/)) {
      if (linea.startsWith("POSTGRES_PASSWORD=")) {
        const clave = linea.slice("POSTGRES_PASSWORD=".length).trim().replace(/^["']|["']$/g, "");
        if (clave) return `postgresql://auditoria:${clave}@127.0.0.1:5434/contabilidad`;
      }
    }
  }
  throw new Error("Falta .env (POSTGRES_PASSWORD) o AUDITORIA_E2E_DSN_CONTABILIDAD para las E2E de Contabilidad.");
}

const DSN_CONTABILIDAD = dsnContabilidad();

type DatosPrueba = {
  rfc: string;
  empresa: string;
  password: string;
  usuarios: Record<string, string>;
  mfa: Record<string, string>;
  fixture: { ruta: string; nombre: string; uuid: string; anio: number; mes: number; dia: number };
};

function codigoTotp(secretoBase32: string): string {
  const alfabeto = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  const limpio = secretoBase32.replace(/=+$/g, "").replace(/\s+/g, "").toUpperCase();
  let bits = "";
  for (const caracter of limpio) {
    const valor = alfabeto.indexOf(caracter);
    if (valor < 0) throw new Error("Secreto TOTP inválido en los datos E2E");
    bits += valor.toString(2).padStart(5, "0");
  }
  const bytes: number[] = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
  const contador = Math.floor(Date.now() / 1000 / 30);
  const mensaje = Buffer.alloc(8);
  mensaje.writeUInt32BE(Math.floor(contador / 0x100000000), 0);
  mensaje.writeUInt32BE(contador >>> 0, 4);
  const digest = createHmac("sha1", Buffer.from(bytes)).update(mensaje).digest();
  const desplazamiento = digest[digest.length - 1] & 0x0f;
  const numero = (digest.readUInt32BE(desplazamiento) & 0x7fffffff) % 1_000_000;
  return String(numero).padStart(6, "0");
}

function secretoMfa(email: string): string {
  const rol = Object.keys(datos.usuarios).find((clave) => datos.usuarios[clave] === email);
  const secreto = rol ? datos.mfa?.[rol] : "";
  if (!secreto) throw new Error(`No hay secreto MFA de prueba para ${email}`);
  return secreto;
}

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];

let datos: DatosPrueba;
let perfilTemporal: string;
let appAdmin: ElectronApplication | null = null;
let paginaActual: Page | null = null;

function python(orden: string, args: string[]): any {
  const resultado = spawnSync(PYTHON, [path.join(ESCRITORIO, "e2e", "preparar.py"), orden, ...args], {
    cwd: REPO,
    encoding: "utf8",
    env: {
      ...process.env,
      DATABASE_URL: DSN_CONTABILIDAD,
      PYTHONIOENCODING: "utf-8",
      PYTHONUTF8: "1",
    },
  });
  if (resultado.error) throw new Error(`No se pudo ejecutar Python (${PYTHON}): ${resultado.error.message}`);
  if (resultado.status !== 0) {
    throw new Error(`preparar.py ${orden} fallo (código ${resultado.status}): ${resultado.stderr || resultado.stdout}`);
  }
  const lineas = (resultado.stdout || "").trim().split(/\r?\n/).filter(Boolean);
  return JSON.parse(lineas[lineas.length - 1] || "{}");
}

function rfcUnico(): string {
  const hoy = new Date();
  const aa = String(hoy.getFullYear()).slice(-2);
  const mm = String(hoy.getMonth() + 1).padStart(2, "0");
  const dd = String(hoy.getDate()).padStart(2, "0");
  const alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  let sufijo = "";
  for (let i = 0; i < 2; i += 1) sufijo += alfabeto[Math.floor(Math.random() * alfabeto.length)];
  sufijo += String(Math.floor(Math.random() * 10));
  return `ZZA${aa}${mm}${dd}${sufijo}`;
}

async function abrirApp(nombrePerfil: string): Promise<{ app: ElectronApplication; page: Page }> {
  const perfil = path.join(perfilTemporal, nombrePerfil);
  fs.mkdirSync(perfil, { recursive: true });
  const app = await electron.launch({
    args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "contabilidad" },
    timeout: 60_000,
  });
  const page = await app.firstWindow({ timeout: 30_000 });
  paginaActual = page;
  return { app, page };
}

async function llenarLogin(page: Page, email: string, password: string): Promise<void> {
  await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
  const campoServidor = page.getByLabel("Servidor");
  if (!(await campoServidor.isVisible())) {
    await page.locator("summary", { hasText: "Soporte técnico" }).click();
  }
  await campoServidor.fill(SERVIDOR);
  await page.getByLabel("Correo de tu cuenta base").fill(email);
  await page.getByLabel("Contraseña").fill(password);
  await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(email)));
}

async function entrar(page: Page, email: string, password: string): Promise<void> {
  await llenarLogin(page, email, password);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.locator(".principal header h1")).toHaveText("Contabilidad y resultados", { timeout: 20_000 });
}

async function abrirCuenta(page: Page) {
  await page.locator(".lateral-pie .cuenta-tarjeta").click();
  const dialogo = page.getByRole("dialog", { name: "Cuenta y sesión" });
  await expect(dialogo).toBeVisible();
  return dialogo;
}

async function cerrarSesionDesdeCuenta(page: Page): Promise<void> {
  const dialogo = await abrirCuenta(page);
  await dialogo.getByRole("button", { name: "Cerrar sesión" }).click();
}

async function irASeccion(page: Page, etiquetaNav: string, titulo: string): Promise<void> {
  await page.locator("nav.nav button.nav-item", { hasText: etiquetaNav }).click();
  await expect(page.locator(".principal header h1")).toHaveText(titulo, { timeout: 15_000 });
}

async function fijarPeriodo(page: Page, anio: number, mes: number): Promise<void> {
  const filtro = page.locator(".filtro-periodo").first();
  await filtro.locator("select").selectOption(String(mes));
  await filtro.locator("input[type='number']").fill(String(anio));
  const periodo = `${String(mes).padStart(2, "0")}/${anio}`;
  await expect(page.locator(".nota").filter({ hasText: `${periodo} (` }).first()).toBeVisible({ timeout: 20_000 });
}

function tarjetaResumen(page: Page, etiqueta: string) {
  return page.locator(".resumen-factura > div").filter({ hasText: etiqueta }).locator("strong");
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  const salud = await fetch(`${SERVIDOR}/salud`).catch(() => null);
  if (!salud || !salud.ok) {
    throw new Error(
      `El servicio de Contabilidad no responde en ${SERVIDOR}. Levanta el backend con docker compose up -d api-contabilidad worker-contabilidad antes de correr las E2E.`,
    );
  }
  const cuerpo = (await salud.json()) as { servicio?: string };
  if (cuerpo.servicio !== "contabilidad") {
    throw new Error(`${SERVIDOR} no es el servicio de Contabilidad (servicio=${cuerpo.servicio}).`);
  }
  if (!fs.existsSync(PYTHON)) {
    throw new Error(`No se encontró el Python del proyecto en ${PYTHON}. Configura AUDITORIA_PYTHON.`);
  }
  const dist = path.join(ESCRITORIO, "dist-contabilidad", "index.html");
  if (!fs.existsSync(dist)) {
    throw new Error("Falta escritorio/dist-contabilidad/index.html. Corre npm run build antes de las E2E.");
  }
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "contabilidad-e2e-"));
  const rfc = rfcUnico();
  const config = python("preparar", [
    "--rfc", rfc,
    "--nombre", `Prueba Contable E2E ${rfc}`,
    "--fixture", path.join(perfilTemporal, "pue_contabilidad_e2e.xml"),
  ]);
  datos = config as DatosPrueba;
  console.log(`Empresa contable E2E ${datos.rfc}; CFDI ${datos.fixture.uuid}; periodo ${datos.fixture.mes}/${datos.fixture.anio}`);
});

test.afterAll(async () => {
  try {
    if (appAdmin) await appAdmin.close().catch(() => undefined);
  } finally {
    if (datos && !CONSERVAR) {
      try {
        python("limpiar", ["--rfc", datos.rfc]);
      } catch (error) {
        console.error(`No se pudo limpiar la empresa E2E ${datos.rfc}: ${String(error)}`);
      }
    }
    if (perfilTemporal) fs.rmSync(perfilTemporal, { recursive: true, force: true });
  }
});

test.afterEach(async ({}, testInfo) => {
  if (testInfo.status === testInfo.expectedStatus) return;
  const page = paginaActual;
  if (!page || page.isClosed()) return;
  const carpeta = path.join(ESCRITORIO, "e2e", "resultados");
  fs.mkdirSync(carpeta, { recursive: true });
  const archivo = path.join(carpeta, `${testInfo.title.replace(/[^a-z0-9]+/gi, "-").slice(0, 60)}-contabilidad.png`);
  await page.screenshot({ path: archivo, fullPage: true }).catch(() => undefined);
  await testInfo.attach("captura-fallo", { path: archivo, contentType: "image/png" }).catch(() => undefined);
  await appAdmin?.close().catch(() => undefined);
  appAdmin = null;
});

test("contabilidad: login, carga con e.firma/XML, cola de dudas, clasificación, puente y tarjeta de empresa", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));

  await test.step("login rechaza contraseña incorrecta y entra al menú contable", async () => {
    await expect(page.locator(".login-marca h1")).toHaveText("Contabilidad CFDI");
    await llenarLogin(page, datos.usuarios.administrador, "contrasena-equivocada");
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.locator(".aviso-error")).toContainText(/incorrect/i);

    await page.getByLabel("Contraseña").fill(datos.password);
    await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(datos.usuarios.administrador)));
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Contabilidad y resultados", { timeout: 20_000 });
    await expect(page.locator(".marca-texto strong")).toHaveText("Contabilidad CFDI");
    await expect(page.locator(".lateral-pie .cuenta-tarjeta")).toContainText("administrador");
    const dialogoCuenta = await abrirCuenta(page);
    await expect(dialogoCuenta.locator(".empresa-chip")).toContainText(datos.rfc);
    await expect(dialogoCuenta.locator(".usuario-chip")).toContainText("administrador");
    await expect(dialogoCuenta.locator(".servidor-chip")).toContainText(SERVIDOR.replace(/^https?:\/\//, ""));
    await expect(dialogoCuenta.locator(".ota-boton")).toBeVisible();
    await dialogoCuenta.getByRole("button", { name: "Cerrar cuenta y sesión" }).click();
    await expect(page.getByRole("dialog", { name: "Cuenta y sesión" })).toHaveCount(0);
    await expect(page.locator(".migas")).toContainText("Contabilidad CFDI / Resultados y clasificación");
  });

  await test.step("el menú contable solo muestra las secciones de Contabilidad", async () => {
    await expect(page.locator("nav.nav .nav-grupo")).toHaveText(["Cierre mensual", "Día a día", "SAT", "Conexiones"]);
    for (const etiqueta of ["Resultados", "Libro de IVA", "Cargar archivo", "SAT / PAC", "Puente"]) {
      await expect(page.locator("nav.nav button.nav-item").filter({ hasText: etiqueta })).toHaveCount(1);
    }
    for (const etiqueta of ["Facturas", "Excepciones", "Banco", "Fuente de verdad"]) {
      await expect(page.getByRole("button", { name: etiqueta, exact: true })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Contraer menú" }).click();
    await expect(page.locator(".app")).toHaveClass(/menu-colapsado/);
    await page.getByRole("button", { name: "Expandir menú" }).click();
    await expect(page.locator(".app")).not.toHaveClass(/menu-colapsado/);
  });

  await test.step("estado de resultados vacío del periodo", async () => {
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);
    await expect(tarjetaResumen(page, "Base clasificada")).toHaveText("0.00", { timeout: 20_000 });
    await expect(tarjetaResumen(page, "Cola de dudas")).toHaveText("0 pendiente(s)");
    await expect(page.locator("section.panel").filter({ hasText: "Cola de dudas para el fiscalista" })).toContainText("No hay preguntas abiertas en este periodo.");
  });

  await test.step("carga un XML y el worker de Contabilidad prepara la cola de dudas del mes", async () => {
    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
    await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
    await expect(tarjeta).toBeVisible({ timeout: 15_000 });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
    const periodo = `${String(datos.fixture.mes).padStart(2, "0")}/${datos.fixture.anio}`;
    await expect(tarjeta).toContainText("1 factura(s)");
    await expect(tarjeta).toContainText("1 duda(s)");
    await expect(tarjeta).toContainText("1 pendiente(s)");
    await expect(tarjeta).toContainText(periodo);
    await expect(tarjeta).not.toContainText("hallazgo(s)");
    await tarjeta.getByRole("button", { name: /Ver resultados/ }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Contabilidad y resultados");
  });

  await test.step("el periodo queda en borrador con una duda para el fiscalista", async () => {
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);
    await expect(tarjetaResumen(page, "Base clasificada")).toHaveText("0.00", { timeout: 20_000 });
    await expect(tarjetaResumen(page, "Pendiente de clasificar")).toHaveText("1000.00");
    await expect(tarjetaResumen(page, "Cola de dudas")).toHaveText("1 pendiente(s)");
    await expect(page.locator(".chip").filter({ hasText: "Borrador con pendientes" })).toBeVisible();
    await expect(page.locator(".chip").filter({ hasText: "Cuadre al centavo" })).toBeVisible();
    await expect(page.locator(".chip").filter({ hasText: "1 pregunta(s) abierta(s)" })).toBeVisible();
    const cola = page.locator("section.panel").filter({ hasText: "Cola de dudas para el fiscalista" });
    await expect(cola).toContainText("Cola de dudas para el fiscalista (1)");
    await expect(cola.locator("form.trabajo-card")).toHaveCount(1);
    await expect(cola.locator("form.trabajo-card")).toContainText("Licencia anual de software de nomina");
    await expect(page.locator("section.panel").filter({ hasText: "Cuentas con movimiento" })).toContainText("Sin cuentas con movimiento en el mes.");
    await expect(page.locator("section.panel").filter({ hasText: "Alertas fiscales del mes" })).toBeVisible();
  });

  await test.step("carga el catálogo sugerido y responde la duda con una regla recordada", async () => {
    await page.getByRole("button", { name: "Catálogo, reglas y parámetros" }).click();
    await expect(page.locator("h3.subtitulo").filter({ hasText: "Catálogo de cuentas" })).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Cargar cuentas sugeridas" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Catálogo sugerido cargado" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("h3.subtitulo").filter({ hasText: "Reglas contables" })).toBeVisible();

    await page.getByRole("button", { name: "Estado de resultados, cola y alertas" }).click();
    const formulario = page.locator("section.panel").filter({ hasText: "Cola de dudas para el fiscalista" }).locator("form.trabajo-card");
    await expect(formulario).toHaveCount(1, { timeout: 15_000 });
    const selectorCuenta = formulario.getByLabel("Cuenta contable");
    const valorSoftware = await selectorCuenta.locator("option").filter({ hasText: "601-001" }).first().getAttribute("value");
    expect(valorSoftware, "la cuenta 601-001 debe existir en el selector").toBeTruthy();
    await selectorCuenta.selectOption(valorSoftware as string);
    await formulario.getByLabel("Justificación").fill("Prueba E2E: licencia de software de nómina del periodo");
    await formulario.getByLabel("Recordar regla").check();
    await formulario.getByRole("button", { name: "Responder" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Pregunta respondida y clasificación guardada" })).toBeVisible({ timeout: 20_000 });

    await expect(page.locator(".chip").filter({ hasText: "Estado completo" })).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(".chip").filter({ hasText: "Cuadre al centavo" })).toBeVisible();
    await expect(tarjetaResumen(page, "Pendiente de clasificar")).toHaveText("0.00");
    await expect(tarjetaResumen(page, "Base clasificada")).toHaveText("1000.00");
    await expect(tarjetaResumen(page, "Gastos")).toHaveText("1000.00");
    await expect(tarjetaResumen(page, "Utilidad operativa")).toHaveText("-1000.00");
    await expect(tarjetaResumen(page, "Cola de dudas")).toHaveText("0 pendiente(s)");
    const cuentasMovimiento = page.locator("section.panel").filter({ hasText: "Cuentas con movimiento" });
    await expect(cuentasMovimiento.locator("tr").filter({ hasText: "601-001" })).toContainText("1000.00");
    // Estado de resultados como hoja de cálculo: encabezado, totales y detalle por factura/concepto.
    const hojaCuentas = cuentasMovimiento.locator("table.hoja-calculo");
    await expect(hojaCuentas).toBeVisible();
    await expect(hojaCuentas.locator("thead tr.hoja-letras")).toContainText("A");
    await expect(hojaCuentas.locator("thead tr.hoja-etiquetas")).toContainText("Importe");
    await expect(hojaCuentas.locator("tbody tr").filter({ hasText: "601-001" })).toContainText("Desarrollo de software");
    await expect(hojaCuentas.locator("tbody tr.hoja-fila-total").filter({ hasText: "Utilidad operativa" })).toContainText("-1000.00");
    const panelDetalle = page.locator("section.panel").filter({ hasText: "Detalle por factura y concepto" });
    const hojaDetalle = panelDetalle.locator("table.hoja-calculo");
    await expect(hojaDetalle).toBeVisible();
    const filaDetalle = hojaDetalle.locator("tbody tr").filter({ hasText: "601-001" });
    await expect(filaDetalle).toContainText("NUBE DIGITAL SA DE CV");
    await expect(filaDetalle).toContainText("1000.00");
    await expect(filaDetalle).toContainText("Manual");
    await expect(filaDetalle).toContainText("Prueba E2E: licencia de software de nómina del periodo");
    await filaDetalle.locator("td").filter({ hasText: "1000.00" }).first().click();
    await expect(panelDetalle.locator(".hoja-barra-estado")).toContainText("Celda ");
    await expect(panelDetalle.locator(".hoja-barra-estado")).toContainText("1000.00");
    const buscarHoja = panelDetalle.getByLabel("Buscar en la hoja");
    await buscarHoja.fill("sin coincidencias xyz");
    await expect(panelDetalle.locator(".hoja-dimensiones")).toContainText("0 de 1 fila(s)");
    await expect(hojaDetalle).toContainText("Ningún renglón coincide con la búsqueda.");
    await buscarHoja.fill("NUBE DIGITAL");
    await expect(hojaDetalle.locator("tbody tr")).toHaveCount(1);
    await buscarHoja.fill("");
    await expect(panelDetalle.locator(".hoja-dimensiones")).toContainText("1 fila(s) × 13 columna(s)");
    await expect(page.locator("section.panel").filter({ hasText: "Cola de dudas para el fiscalista" })).toContainText("No hay preguntas abiertas en este periodo.");
    await expect(page.locator(".chip").filter({ hasText: "0 pregunta(s) abierta(s)" })).toHaveCount(0);
  });

  await test.step("pólizas del mes muestra la póliza de resultados con su evidencia y totales", async () => {
    await page.getByRole("button", { name: "Pólizas del mes" }).click();
    const panel = page.locator("section.panel").filter({ hasText: "Póliza de resultados del mes" });
    await expect(panel).toContainText("No es una póliza de doble entrada", { timeout: 15_000 });
    const tabla = panel.locator("table.tabla-polizas");
    const fila = tabla.locator("tbody tr").filter({ hasText: "601-001" });
    await expect(fila).toHaveCount(1, { timeout: 20_000 });
    await expect(fila).toContainText("Desarrollo de software");
    await expect(fila).toContainText("Licencia anual de software de nomina");
    await expect(fila).toContainText("NUBE DIGITAL SA DE CV");
    await expect(fila.locator("td").nth(6)).toHaveText("1000.00");
    await expect(fila.locator("td").nth(7)).toHaveText("0.00");
    await expect(fila).toContainText("Manual");
    await expect(fila).toContainText("Prueba E2E: licencia de software de nómina del periodo");
    await expect(tabla.locator("tfoot")).toContainText("Totales del periodo (1 renglón(es))");
    await expect(tabla.locator("tfoot td").nth(1)).toHaveText("1000.00");
    await expect(tabla.locator("tfoot td").nth(2)).toHaveText("0.00");
    await expect(panel.locator(".chip").filter({ hasText: "1 renglón(es)" })).toBeVisible();
    await expect(panel.locator(".chip").filter({ hasText: "Sin pendientes" })).toBeVisible();
    // La póliza se ve como hoja de cálculo: letras de columna, selección con referencia y copia en TSV.
    await expect(tabla).toHaveClass(/hoja-calculo/);
    await expect(tabla.locator("thead tr.hoja-letras")).toContainText("A");
    await expect(tabla.locator("thead tr.hoja-etiquetas")).toContainText("Debe");
    await fila.locator("td").nth(6).click();
    await expect(panel.locator(".hoja-barra-estado")).toContainText("Celda G1");
    await expect(panel.locator(".hoja-barra-estado")).toContainText("1000.00");
    await panel.getByRole("button", { name: "Copiar hoja" }).click();
    await expect(panel.locator(".hoja-barra-estado")).toContainText("Hoja copiada: 1 fila(s) × 12 columna(s)");
  });

  await test.step("el puente de Contabilidad muestra su par Auditoría y genera tokens", async () => {
    await irASeccion(page, "Puente", "Puente entre servicios");
    await expect(page.locator(".principal")).toContainText("Su servicio par es Auditoría CFDI");
    await page.getByLabel("Etiqueta").fill("Prueba E2E Contabilidad");
    await page.getByRole("button", { name: "Generar token de enlace" }).click();
    await expect(page.locator(".token-enlace")).toBeVisible({ timeout: 15_000 });
    const token = ((await page.locator(".token-enlace").textContent()) || "").trim();
    expect(token.length).toBeGreaterThan(30);
    const fila = page.locator("tr", { hasText: "Prueba E2E Contabilidad" });
    await expect(fila.locator(".chip")).toHaveText("Activa");
    await fila.getByRole("button", { name: "Revocar" }).click();
    await expect(fila.locator(".chip")).toHaveText("Revocada", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Guardar conexión" })).toBeVisible();
    await expect(page.getByText("Sin conectar")).toBeVisible();
  });

  await test.step("cerrar sesión regresa al login de la cuenta base (sin RFC) y permite entrar de nuevo", async () => {
    await cerrarSesionDesdeCuenta(page);
    await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible();
    await expect(page.locator(".tarjeta-empresa")).toHaveCount(0);
    await expect(page.getByLabel("RFC de la empresa")).toHaveCount(0);
    await expect(page.getByLabel("Correo de tu cuenta base")).toHaveValue(datos.usuarios.administrador);
    await page.getByLabel("Contraseña").fill(datos.password);
    await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(datos.usuarios.administrador)));
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Contabilidad y resultados", { timeout: 20_000 });
    await cerrarSesionDesdeCuenta(page);
    await expect(page.getByLabel("Correo de tu cuenta base")).toBeVisible();
    await expect(page.getByLabel("Correo de tu cuenta base")).toHaveValue(datos.usuarios.administrador);
    await expect(page.locator(".tarjeta-empresa")).toHaveCount(0);

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
    await app.close();
    appAdmin = null;
    paginaActual = null;
  });
});

test("capturista: consulta Contabilidad en solo lectura", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("capturista");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.capturista, datos.password);
    await expect(page.locator(".lateral-pie .cuenta-tarjeta")).toContainText("capturista");
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);
    await expect(tarjetaResumen(page, "Base clasificada")).toHaveText("1000.00", { timeout: 20_000 });
    await expect(page.getByRole("button", { name: "Preparar periodo" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Cerrar mes", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Reabrir mes", exact: true })).toHaveCount(0);

    await irASeccion(page, "Puente", "Puente entre servicios");
    await expect(page.locator(".principal")).toContainText("Tu rol es de solo lectura");
    await expect(page.getByRole("button", { name: "Generar token de enlace" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Guardar conexión" })).toHaveCount(0);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("cierre de mes: cerrar sin IVA confirmado, consultar desde la foto, reabrir con motivo y cerrar versión 2", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-cierre");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));

  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);
    await expect(tarjetaResumen(page, "Base clasificada")).toHaveText("1000.00", { timeout: 20_000 });
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
    await expect(page.locator(".chip").filter({ hasText: /^Cerrado/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Reabrir mes", exact: true })).toHaveCount(0);

    await test.step("sin Libro de IVA el cierre sin confirmar responde 409 y sigue en borrador", async () => {
      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      await expect(page.locator(".aviso-error")).toContainText(/IVA/i, { timeout: 20_000 });
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
    });

    await test.step("confirmar cierre sin IVA crea la versión 1 y muestra la foto con su aviso", async () => {
      await page.getByLabel("Confirmar cierre sin IVA si falta el Libro").check();
      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toContainText("versión 1", { timeout: 20_000 });
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v1" })).toBeVisible();
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toHaveCount(0);
      await expect(page.locator(".chip").filter({ hasText: "IVA no incluido" })).toBeVisible();
      const panelCierre = page.locator("section.panel").filter({ hasText: "Diferencias y avisos del cierre" });
      await expect(panelCierre).toContainText("La foto de este cierre no incluye el Libro de IVA.");
      await expect(tarjetaResumen(page, "Gastos")).toHaveText("1000.00");
      await expect(tarjetaResumen(page, "Resultado")).toHaveText("-1000.00");
      await expect(page.getByRole("button", { name: "Cerrar mes", exact: true })).toHaveCount(0);
    });

    await test.step("pólizas del mes cerrado salen de la foto con columnas Clasificó y Cuándo", async () => {
      await page.getByRole("button", { name: "Pólizas del mes" }).click();
      const panel = page.locator("section.panel").filter({ hasText: "Póliza de resultados del mes" });
      const tabla = panel.locator("table.tabla-polizas");
      const fila = tabla.locator("tbody tr").filter({ hasText: "601-001" });
      await expect(fila).toHaveCount(1, { timeout: 20_000 });
      await expect(fila).toContainText("1000.00");
      await expect(fila).toContainText("Manual");
      await expect(fila).toContainText("Admin E2E");
      await expect(tabla.locator("thead tr.hoja-etiquetas")).toContainText("Clasificó");
      await expect(tabla.locator("thead tr.hoja-etiquetas")).toContainText("Cuándo");
      await expect(tabla.locator("tfoot")).toContainText("Totales del periodo (1 renglón(es))");
    });

    await test.step("reabrir exige motivo; reabrir deja borrador y volver a cerrar crea la versión 2", async () => {
      await page.getByRole("button", { name: "Estado de resultados, cola y alertas" }).click();
      const reabrir = page.getByRole("button", { name: "Reabrir mes", exact: true });
      await expect(reabrir).toBeVisible({ timeout: 20_000 });
      await reabrir.click();
      await expect(page.locator(".aviso-error")).toContainText("motivo de la reapertura");
      await page.getByLabel("Motivo de reapertura").fill("Reclasificar prueba E2E");
      await reabrir.click();
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes reabierto" })).toContainText("versión 1", { timeout: 20_000 });
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
      await expect(page.locator(".chip").filter({ hasText: /^Cerrado/ })).toHaveCount(0);

      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      await expect(page.locator(".aviso-error")).toContainText(/IVA/i, { timeout: 20_000 });
      await page.getByLabel("Confirmar cierre sin IVA si falta el Libro").check();
      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toContainText("versión 2", { timeout: 20_000 });
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible();
      await expect(page.locator(".chip").filter({ hasText: "IVA no incluido" })).toBeVisible();
      await expect(page.locator("section.panel").filter({ hasText: "Diferencias y avisos del cierre" })).toContainText(
        "La foto de este cierre no incluye el Libro de IVA.",
      );
      await expect(tarjetaResumen(page, "Resultado")).toHaveText("-1000.00");
    });

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    appAdmin = null;
    paginaActual = null;
  }
});

test("pantalla de cierre: cambio de mes limpia acciones y avisos, sin IVA solo tras 409 y un solo POST por doble clic", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-cierre-pantalla");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  const anioCierre = datos.fixture.anio;
  const mesCierre = datos.fixture.mes;
  const otroAnio = mesCierre === 1 ? anioCierre - 1 : anioCierre;
  const otroMes = mesCierre === 1 ? 12 : mesCierre - 1;
  const periodoOtro = `${String(otroMes).padStart(2, "0")}/${otroAnio}`;
  let retrasoEstado = 0;
  let postsCerrar = 0;
  let postsReabrir = 0;
  await page.route("**/api/v1/contabilidad/estado-resultados*", async (route) => {
    const url = new URL(route.request().url());
    const mesPedido = Number(url.searchParams.get("mes"));
    const anioPedido = Number(url.searchParams.get("anio"));
    if (retrasoEstado > 0 && mesPedido === otroMes && anioPedido === otroAnio) {
      await new Promise((resolve) => setTimeout(resolve, retrasoEstado));
    }
    await route.continue();
  });
  await page.route("**/api/v1/contabilidad/periodos/*/*/cerrar", async (route) => {
    postsCerrar += 1;
    await new Promise((resolve) => setTimeout(resolve, 400));
    await route.continue();
  });
  await page.route("**/api/v1/contabilidad/periodos/*/*/reabrir", async (route) => {
    postsReabrir += 1;
    await new Promise((resolve) => setTimeout(resolve, 400));
    await route.continue();
  });
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await fijarPeriodo(page, anioCierre, mesCierre);
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: "Reabrir mes", exact: true }).click();
    await expect(page.locator(".aviso-error")).toContainText("motivo de la reapertura");
    await page.getByLabel("Motivo de reapertura").fill("Motivo temporal del mes cerrado");
    retrasoEstado = 1200;
    await page.locator(".filtro-periodo select").first().selectOption(String(otroMes));
    await expect(page.getByText("Cargando estado de resultados.")).toBeVisible({ timeout: 800 });
    expect(await page.locator(".chip").filter({ hasText: /^Cerrado/ }).count()).toBe(0);
    expect(await page.getByRole("button", { name: "Reabrir mes", exact: true }).count()).toBe(0);
    expect(await page.getByLabel("Motivo de reapertura").count()).toBe(0);
    expect(await page.locator(".aviso-error").count()).toBe(0);
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 10_000 });
    await expect(page.locator(".nota").filter({ hasText: `${periodoOtro} (` }).first()).toBeVisible({ timeout: 10_000 });
    retrasoEstado = 0;
    await fijarPeriodo(page, anioCierre, mesCierre);
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
    // Una respuesta tardía de otro mes no pisa el estado del mes elegido.
    retrasoEstado = 900;
    await page.locator(".filtro-periodo select").first().selectOption(String(otroMes));
    await page.locator(".filtro-periodo select").first().selectOption(String(mesCierre));
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(1100);
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible();
    expect(await page.locator(".chip").filter({ hasText: /^Borrador$/ }).count()).toBe(0);
    retrasoEstado = 0;
    // P3 reapertura: dos clics seguidos envían un solo POST y no dejan error.
    await page.getByLabel("Motivo de reapertura").fill("Reabrir para probar doble clic");
    const botonReabrir = page.getByRole("button", { name: "Reabrir mes", exact: true });
    await botonReabrir.evaluate((elemento) => {
      const boton = elemento as HTMLButtonElement;
      boton.click();
      boton.disabled = false;
      boton.click();
    });
    await expect(page.locator(".aviso-info").filter({ hasText: "Mes reabierto" })).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
    await page.waitForTimeout(600);
    expect(postsReabrir).toBe(1);
    expect(await page.locator(".aviso-error").count()).toBe(0);
    // P2: la confirmación sin IVA aparece solo tras el 409 por falta de Libro y se limpia al cambiar de mes.
    await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
    await expect(page.locator(".aviso-error")).toContainText(/IVA/i, { timeout: 20_000 });
    const confirmarSinIva = page.getByLabel("Confirmar cierre sin IVA si falta el Libro");
    await expect(confirmarSinIva).toBeVisible();
    await expect(confirmarSinIva).not.toBeChecked();
    await confirmarSinIva.check();
    await expect(confirmarSinIva).toBeChecked();
    await fijarPeriodo(page, otroAnio, otroMes);
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 20_000 });
    await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    await fijarPeriodo(page, anioCierre, mesCierre);
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 20_000 });
    await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    // P2 y P3 cierre: tras el 409 se ofrece desmarcada; el doble clic manda un solo POST.
    await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
    await expect(page.locator(".aviso-error")).toContainText(/IVA/i, { timeout: 20_000 });
    const confirmarSinIva2 = page.getByLabel("Confirmar cierre sin IVA si falta el Libro");
    await expect(confirmarSinIva2).toBeVisible();
    await expect(confirmarSinIva2).not.toBeChecked();
    await confirmarSinIva2.check();
    postsCerrar = 0;
    const botonCerrar = page.getByRole("button", { name: "Cerrar mes", exact: true });
    await botonCerrar.evaluate((elemento) => {
      const boton = elemento as HTMLButtonElement;
      boton.click();
      boton.disabled = false;
      boton.click();
    });
    await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toContainText("versión 3", { timeout: 20_000 });
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v3" })).toBeVisible();
    await expect(page.locator(".chip").filter({ hasText: "IVA no incluido" })).toBeVisible();
    await page.waitForTimeout(600);
    expect(postsCerrar).toBe(1);
    expect(await page.locator(".aviso-error").count()).toBe(0);
    await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    appAdmin = null;
    paginaActual = null;
  }
});
