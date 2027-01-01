import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Locator, type Page } from "playwright";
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

async function revisarPieMovilDePanel(panel: Locator) {
  return panel.evaluate((seccion) => {
    const envoltura = seccion.querySelector(".hoja-envoltura") as HTMLElement;
    const revisar = () => {
      const marco = envoltura.getBoundingClientRect();
      const pie = envoltura.querySelector("tfoot .hoja-pie-contenido") as HTMLElement;
      const r = pie.getBoundingClientRect();
      const textos = Array.from(pie.querySelectorAll("*"))
        .filter((el) => (el.textContent || "").trim() !== "")
        .map((el) => el.getBoundingClientRect())
        .filter((rect) => rect.width > 0 && rect.height > 0);
      return {
        izquierda: r.left,
        derecha: r.right,
        arriba: r.top,
        abajo: r.bottom,
        marcoIzquierda: marco.left,
        marcoDerecha: marco.right,
        marcoArriba: marco.top,
        marcoAbajo: marco.bottom,
        desborda: pie.scrollWidth > pie.clientWidth + 1,
        textosFuera: textos.filter((rect) => rect.left < marco.left - 1 || rect.right > marco.right + 1).length,
      };
    };
    envoltura.scrollTop = envoltura.scrollHeight;
    envoltura.scrollLeft = 0;
    const inicio = revisar();
    envoltura.scrollLeft = envoltura.scrollWidth;
    const derecha = revisar();
    envoltura.scrollLeft = 0;
    envoltura.scrollTop = 0;
    return { inicio, derecha };
  });
}

function esperarPieMovilLegible(revisado: Awaited<ReturnType<typeof revisarPieMovilDePanel>>): void {
  for (const posicion of [revisado.inicio, revisado.derecha]) {
    expect(posicion.izquierda).toBeGreaterThanOrEqual(posicion.marcoIzquierda - 1);
    expect(posicion.derecha).toBeLessThanOrEqual(posicion.marcoDerecha + 1);
    expect(posicion.arriba).toBeGreaterThanOrEqual(posicion.marcoArriba - 1);
    expect(posicion.abajo).toBeLessThanOrEqual(posicion.marcoAbajo + 1);
    expect(posicion.desborda).toBe(false);
    expect(posicion.textosFuera).toBe(0);
  }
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
    "--roles-extra", "fiscalista,auditor",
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

test("O-2: respuesta tardía de cierre de otro periodo no pinta faltantes, avisos ni opción sin IVA", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-o2");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  const anio = datos.fixture.anio;
  const mesCierre = 12;
  const mesOtro = 11;
  const uuidAjeno = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
  let respuestaCerrar: { status: number; body: Record<string, unknown> } | null = null;
  let retrasoCerrar = 0;
  let postsCerrar = 0;
  await page.route("**/api/v1/contabilidad/periodos/*/*/cerrar", async (route) => {
    postsCerrar += 1;
    const simulada = respuestaCerrar;
    await new Promise((resolve) => setTimeout(resolve, retrasoCerrar));
    if (simulada) {
      await route.fulfill({
        status: simulada.status,
        contentType: "application/json",
        body: JSON.stringify(simulada.body),
      });
      return;
    }
    await route.continue();
  });
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await fijarPeriodo(page, anio, mesCierre);
    const cerrar = page.getByRole("button", { name: "Cerrar mes", exact: true });
    await expect(cerrar).toBeVisible({ timeout: 20_000 });

    respuestaCerrar = {
      status: 409,
      body: {
        detail: "No se puede cerrar el mes: faltan revisiones por completar.",
        motivo: "No se puede cerrar el mes: faltan revisiones por completar.",
        codigo: "iva_no_disponible",
        faltantes: [{ uuid_cfdi: uuidAjeno, motivo: "sin_confirmacion" }],
      },
    };
    retrasoCerrar = 2500;
    await cerrar.click();
    await page.locator(".filtro-periodo select").first().selectOption(String(mesOtro));
    await expect(page.locator(".nota").filter({ hasText: `${String(mesOtro).padStart(2, "0")}/${anio} (` }).first()).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(2800);
    await expect(page.getByText(uuidAjeno)).toHaveCount(0);
    await expect(page.locator(".aviso-error")).toHaveCount(0);
    await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toHaveCount(0);
    await expect(page.getByText("Estas facturas impiden cerrar el mes por su segunda revisión")).toHaveCount(0);
    await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    expect(postsCerrar).toBe(1);

    respuestaCerrar = { status: 200, body: { version: 99 } };
    await cerrar.click();
    await page.locator(".filtro-periodo select").first().selectOption(String(mesCierre));
    await expect(page.locator(".nota").filter({ hasText: `${String(mesCierre).padStart(2, "0")}/${anio} (` }).first()).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(2800);
    await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toHaveCount(0);
    await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Cerrar mes", exact: true })).toBeEnabled();
    expect(postsCerrar).toBe(2);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    appAdmin = null;
    paginaActual = null;
  }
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
    for (const etiqueta of ["Resultados", "Libro de IVA", "Banco", "Cargar archivo", "SAT / PAC", "Puente"]) {
      await expect(page.locator("nav.nav button.nav-item").filter({ hasText: etiqueta })).toHaveCount(1);
    }
    for (const etiqueta of ["Facturas", "Excepciones", "Fuente de verdad"]) {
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
    // H4-F2: filtros por columna, orden y totales fijos en las hojas de resultados.
    await expect(hojaCuentas.locator("tfoot")).toContainText("Del mes completo (no cambia con filtros):");
    await expect(hojaCuentas.locator("tfoot")).toContainText("Subtotales de lo filtrado:");
    await expect(hojaCuentas.locator("tfoot")).toContainText("Gastos 1000.00");
    await expect(hojaCuentas.locator("tfoot")).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): -1000.00 (pérdida)");
    await expect(hojaCuentas.locator("tfoot")).toContainText("Facturas únicas del mes: 1");
    await expect(hojaCuentas.locator("tfoot")).not.toContainText("2900.00");
    await expect(hojaDetalle.locator("tfoot")).toContainText("Subtotales de lo filtrado:");
    await expect(hojaDetalle.locator("tfoot")).toContainText("Gastos 1000.00");
    await expect(hojaDetalle.locator("tfoot")).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): -1000.00 (pérdida)");
    await expect(hojaDetalle.locator("tfoot")).toContainText("Facturas únicas visibles: 1");
    await expect(hojaDetalle.locator("tfoot")).not.toContainText("2900.00");
    expect(await hojaDetalle.locator("thead tr.hoja-etiquetas th").nth(1).evaluate((el) => getComputedStyle(el).position)).toBe("sticky");
    expect(await hojaDetalle.locator("tfoot td").first().evaluate((el) => getComputedStyle(el).position)).toBe("sticky");
    await panelDetalle.getByLabel("Filtrar por Cuenta").fill("no-existe-xyz");
    await expect(hojaDetalle).toContainText("Ningún renglón coincide con la búsqueda.");
    await expect(panelDetalle.getByRole("button", { name: "Quitar filtros", exact: true })).toBeVisible();
    await panelDetalle.getByRole("button", { name: "Quitar filtros", exact: true }).click();
    await expect(hojaDetalle.locator("tbody tr")).toHaveCount(1);
    await panelDetalle.getByRole("button", { name: "Ordenar por Importe", exact: true }).click();
    await expect(hojaDetalle.locator("thead th[aria-sort='ascending']")).toContainText("Importe");
    // H4-F4: el botón Descargar Excel pide el .xlsx real con filtros/orden aplicados y muestra el nombre con hoja y periodo.
    const botonExcelDetalle = panelDetalle.getByRole("button", { name: "Descargar Excel", exact: true });
    await expect(botonExcelDetalle).toBeEnabled();
    const [respuestaExcel] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/v1/contabilidad/resultados/exportacion") && r.status() === 200, { timeout: 20_000 }),
      botonExcelDetalle.click(),
    ]);
    const periodoExcel = `${datos.fixture.anio}-${String(datos.fixture.mes).padStart(2, "0")}`;
    expect(respuestaExcel.headers()["content-disposition"]).toContain(`resultados_detalle_${periodoExcel}.xlsx`);
    await expect(page.locator(".aviso-info").filter({ hasText: "Descarga lista:" })).toContainText(`resultados_detalle_${periodoExcel}.xlsx`);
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

  await test.step("cambiar a un mes con pólizas incompletas limpia la tabla y el mensaje al volver", async () => {
    const filtro = page.locator(".filtro-periodo").first();
    const otroMes = datos.fixture.mes === 12 ? 11 : datos.fixture.mes + 1;
    const ruta = "**/api/v1/contabilidad/exportacion**";
    await page.route(ruta, async (route) => {
      const url = route.request().url();
      if (url.includes(`mes=${otroMes}`) && url.includes("tipo=polizas")) {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Las pólizas están incompletas, no se contabilizan: hay 1.00 pendiente(s)." }),
        });
      } else {
        await route.continue();
      }
    });
    try {
      await filtro.getByLabel("Mes").selectOption(String(otroMes));
      const panel = page.locator("section.panel").filter({ hasText: "Póliza de resultados del mes" });
      await expect(panel.locator(".aviso-error")).toContainText("incompletas", { timeout: 15_000 });
      await expect(panel.locator("table.tabla-polizas")).toHaveCount(0);
      await expect(panel).not.toContainText("renglón(es)");
      await filtro.getByLabel("Mes").selectOption(String(datos.fixture.mes));
      await expect(panel.locator(".aviso-error")).toHaveCount(0, { timeout: 15_000 });
      await expect(panel.locator("table.tabla-polizas")).toHaveCount(1, { timeout: 20_000 });
    } finally {
      await page.unroute(ruta);
    }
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
    await expect(page.getByRole("button", { name: "Pólizas CSV", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Balanza CSV", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Descargar Excel", exact: true }).first()).toBeDisabled();
    await expect(page.getByRole("button", { name: "Copiar hoja", exact: true }).first()).toBeDisabled();
    await page.getByRole("button", { name: "Pólizas del mes" }).click();
    await expect(page.getByRole("button", { name: "Descargar pólizas CSV", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Copiar hoja", exact: true }).first()).toBeDisabled();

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

test("contexto de vehículo por factura y posible duplicado: captura, motivo, alerta que se apaga y responsive", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-contexto-duplicado");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));

  const uuidGas1 = "a1000000-0000-4000-8000-000000000021";
  const uuidGas2 = "a1000000-0000-4000-8000-000000000022";
  const uuidGas3 = "a1000000-0000-4000-8000-000000000023";
  const uuidDup1 = "d1000000-0000-4000-8000-000000000021";
  const uuidDup2 = "d1000000-0000-4000-8000-000000000022";

  type ContextoFila = {
    factura_uuid: string;
    fecha: string;
    rfc_contraparte: string;
    nombre_contraparte: string;
    cuenta_codigo: string;
    cuentas: Array<{ codigo: string; nombre: string }>;
    importe: string;
    conceptos: number;
    descripcion: string;
    contexto: null | {
      unidad: string;
      placas: string;
      uso: string;
      responsable: string;
      kilometraje: string | null;
      nota: string;
      completo: boolean;
    };
    completo: boolean;
  };

  const contextos: ContextoFila[] = [
    {
      factura_uuid: uuidGas1, fecha: "2026-11-05", rfc_contraparte: "GAS990101AB1",
      nombre_contraparte: "Gasolinera del Norte", cuenta_codigo: "608-001",
      cuentas: [{ codigo: "608-001", nombre: "Gasolina y combustible" }],
      importe: "1500.00", conceptos: 1, descripcion: "Gasolina Magna 45 litros", contexto: null, completo: false,
    },
    {
      factura_uuid: uuidGas2, fecha: "2026-11-06", rfc_contraparte: "GAS990101AB1",
      nombre_contraparte: "Gasolinera del Norte", cuenta_codigo: "608-001",
      cuentas: [{ codigo: "608-001", nombre: "Gasolina y combustible" }],
      importe: "900.00", conceptos: 1, descripcion: "Gasolina Premium 30 litros", contexto: null, completo: false,
    },
    {
      factura_uuid: uuidGas3, fecha: "2026-11-07", rfc_contraparte: "GAS990101AB1",
      nombre_contraparte: "Gasolinera del Norte", cuenta_codigo: "608-001",
      cuentas: [{ codigo: "608-001", nombre: "Gasolina y combustible" }],
      importe: "600.00", conceptos: 1, descripcion: "Gasolina Magna 20 litros", contexto: null, completo: false,
    },
  ];
  const solicitudesContexto: Array<Record<string, unknown>> = [];
  const solicitudesDuplicado: Array<Record<string, unknown>> = [];
  let duplicadoRespondido = false;
  let forzarCerrado = false;
  let retrasoContextoMes: number | null = null;
  let retrasoPreguntasMes: number | null = null;

  function periodoMock(anio: number, mes: number) {
    const mm = String(mes).padStart(2, "0");
    const ultimo = new Date(anio, mes, 0).getDate();
    return { anio, mes, desde: `${anio}-${mm}-01`, hasta: `${anio}-${mm}-${String(ultimo).padStart(2, "0")}` };
  }

  function preguntaDuplicado(anio: number, mes: number) {
    return {
      id: "q-dup-e2e",
      clave: "duplicado:e2e",
      tipo: "duplicado",
      estado: "abierta",
      periodo_anio: anio,
      periodo_mes: mes,
      factura_uuid: uuidDup1,
      item_clave: null,
      ambito: "recibida",
      rfc_contraparte: "DUP990101AB1",
      nombre_contraparte: "Papelería Duplicada SA",
      descripcion: "Posible duplicado: Papelería Duplicada SA · 2026-11-20 · $1160.00",
      importe: "1160.00",
      signo: 1,
      motivo: "posible_duplicado",
      opciones: [
        { valor: "gasto_distinto", etiqueta: "Es un gasto distinto", requiere_motivo: true },
        { valor: "duplicado", etiqueta: "Es duplicado, excluir", requiere_motivo: false },
      ],
      pregunta: `Hay 2 facturas de Papelería Duplicada SA del 2026-11-20 por $1160.00 con mismo RFC, fecha, total e IVA y UUID distinto (${uuidDup1}, ${uuidDup2}). ¿Son gastos distintos o una es duplicado?`,
      creada_en: "2026-12-01T10:00:00+00:00",
    };
  }

  function alertasMock() {
    const alertas: Array<Record<string, unknown>> = [];
    const sinContexto = contextos.filter((c) => !c.completo);
    if (sinContexto.length > 0) {
      alertas.push({
        id: "combustible_sin_contexto:vehiculo",
        tipo: "combustible_sin_contexto",
        gravedad: "REVISAR",
        titulo: "Gastos de combustible sin contexto del vehículo",
        mensaje: `Hay ${sinContexto.length} factura(s) de combustible sin unidad, placas y uso registrados por factura.`,
        importe: sinContexto.reduce((suma, c) => suma + Math.round(Number(c.importe) * 100), 0) / 100 + "",
        factura_uuid: null,
        evidencia: { facturas: sinContexto.length, pendientes: sinContexto.map((c) => ({ factura_uuid: c.factura_uuid })) },
        sugerencia: "Registra unidad, placas y uso por factura.",
      });
    }
    if (!duplicadoRespondido) {
      alertas.push({
        id: "posible_duplicado:e2e",
        tipo: "posible_duplicado",
        gravedad: "REVISAR",
        titulo: "Posible duplicado de factura",
        mensaje: "La factura de Papelería Duplicada SA por $1160.00 tiene posible duplicado con otro UUID.",
        importe: "1160.00",
        factura_uuid: null,
        evidencia: {
          facturas: [
            { factura_uuid: uuidDup1, total: "1160.00", iva_trasladado: "160.00" },
            { factura_uuid: uuidDup2, total: "1160.00", iva_trasladado: "160.00" },
          ],
        },
        sugerencia: "Confirma si es un gasto distinto o un duplicado; el sistema no excluye facturas automáticamente.",
      });
    }
    return { alertas, resumen: { total: alertas.length }, nota: "Las alertas son señales para revisar con evidencia." };
  }

  await page.route("**/api/v1/contabilidad/contextos-gastos**", async (route) => {
    const url = new URL(route.request().url());
    const anio = Number(url.searchParams.get("anio") || datos.fixture.anio);
    const mes = Number(url.searchParams.get("mes") || datos.fixture.mes);
    if (route.request().method() === "PUT") {
      const facturaUuid = url.pathname.split("/").pop() || "";
      const cuerpo = route.request().postDataJSON() as Record<string, unknown>;
      solicitudesContexto.push({ factura_uuid: facturaUuid, ...cuerpo });
      const fila = contextos.find((c) => c.factura_uuid === facturaUuid);
      const contexto = {
        unidad: String(cuerpo.unidad || "").trim(),
        placas: String(cuerpo.placas || "").trim().toUpperCase(),
        uso: String(cuerpo.uso || "").trim(),
        responsable: String(cuerpo.responsable || "").trim(),
        kilometraje: cuerpo.kilometraje ? String(cuerpo.kilometraje) : null,
        nota: String(cuerpo.nota || "").trim(),
        completo: true,
      };
      if (fila) {
        fila.contexto = contexto;
        fila.completo = true;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ factura_uuid: facturaUuid, contexto, periodo: periodoMock(anio, mes) }),
      });
      return;
    }
    if (route.request().method() === "GET") {
      if (retrasoContextoMes === mes) {
        await new Promise((resolve) => setTimeout(resolve, retrasoContextoMes));
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          periodo: periodoMock(anio, mes),
          contextos: mes === datos.fixture.mes ? contextos : [],
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ periodo: periodoMock(anio, mes), contextos: mes === datos.fixture.mes ? contextos : [] }),
    });
  });

  await page.route("**/api/v1/contabilidad/preguntas**", async (route) => {
    const url = new URL(route.request().url());
    const anio = Number(url.searchParams.get("anio") || datos.fixture.anio);
    const mes = Number(url.searchParams.get("mes") || datos.fixture.mes);
    if (route.request().method() === "POST") {
      const cuerpo = route.request().postDataJSON() as Record<string, unknown>;
      solicitudesDuplicado.push(cuerpo);
      duplicadoRespondido = true;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          pregunta: { ...preguntaDuplicado(anio, mes), estado: "respondida", respuesta: cuerpo },
          regla: null,
        }),
      });
      return;
    }
    if (retrasoPreguntasMes === mes) {
      await new Promise((resolve) => setTimeout(resolve, retrasoPreguntasMes));
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        preguntas: duplicadoRespondido || mes !== datos.fixture.mes ? [] : [preguntaDuplicado(anio, mes)],
      }),
    });
  });

  await page.route("**/api/v1/contabilidad/alertas*", async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(alertasMock()) });
  });

  await page.route("**/api/v1/contabilidad/estado-resultados*", async (route) => {
    const respuesta = await route.fetch();
    const cuerpo = (await respuesta.json()) as Record<string, unknown>;
    if (forzarCerrado) {
      cuerpo.cerrado = true;
      cuerpo.estado = "cerrado";
      cuerpo.estado_cierre = "cerrado";
      cuerpo.version = cuerpo.version ?? 1;
      cuerpo.fecha = cuerpo.fecha ?? "2026-11-30";
    }
    await route.fulfill({ response: respuesta, json: cuerpo });
  });

  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);

    await test.step("contexto por factura: tres facturas, 2,100.00 Unidad 04 y 900.00 Unidad 07", async () => {
      const panel = page.locator("section.panel").filter({ hasText: "Contexto de vehículo por factura" });
      await expect(panel).toBeVisible({ timeout: 20_000 });
      await expect(panel).toContainText("3 sin contexto");
      await expect(panel.locator("form.contexto-factura")).toHaveCount(3);
      await expect(panel).toContainText("1500.00");
      await expect(panel).toContainText("900.00");
      await expect(panel).toContainText("600.00");
      await expect(page.locator("section.panel").filter({ hasText: "Alertas fiscales del mes" })).toContainText("Gastos de combustible sin contexto del vehículo");
      const panelAlertas = page.locator("section.panel").filter({ hasText: "Alertas fiscales del mes" });
      await expect(panelAlertas.locator(".chip").filter({ hasText: /^Combustible sin contexto$/ })).toBeVisible();
      await expect(panelAlertas.locator(".chip").filter({ hasText: /^Posible duplicado$/ })).toBeVisible();
      expect((await panelAlertas.locator(".chip").allInnerTexts()).join(" | ")).not.toContain("_");

      const guardar = async (uuid: string, unidad: string, placas: string, uso: string) => {
        const forma = panel.locator("form.contexto-factura").filter({ hasText: uuid });
        await forma.getByLabel("Unidad", { exact: true }).fill(unidad);
        await forma.getByLabel("Placas", { exact: true }).fill(placas);
        await forma.getByLabel("Uso", { exact: true }).fill(uso);
        await forma.getByRole("button", { name: "Guardar contexto", exact: true }).click();
        await expect(page.locator(".aviso-info").filter({ hasText: "Contexto por factura guardado" })).toBeVisible({ timeout: 15_000 });
      };
      await guardar(uuidGas1, "Unidad 04", "abc-123-d", "Reparto");
      await guardar(uuidGas2, "Unidad 07", "xyz-789-a", "Ventas");
      await guardar(uuidGas3, "Unidad 04", "abc-123-d", "Reparto");

      await expect(panel).toContainText("3 de 3 con contexto");
      await expect(panel).toContainText("2,100.00 en Unidad 04");
      await expect(panel).toContainText("900.00 en Unidad 07");
      await expect(panel).toContainText("Unidad 07");
      await expect(page.locator("section.panel").filter({ hasText: "Alertas fiscales del mes" })).not.toContainText("Gastos de combustible sin contexto del vehículo");
      expect(solicitudesContexto).toHaveLength(3);
      expect(solicitudesContexto.map((s) => s.placas)).toEqual(["ABC-123-D", "XYZ-789-A", "ABC-123-D"]);
    });

    await test.step("con el mes cerrado, contexto y posible duplicado quedan en solo lectura", async () => {
      forzarCerrado = true;
      await page.getByRole("button", { name: "Pólizas del mes" }).click();
      await page.getByRole("button", { name: "Estado de resultados, cola y alertas" }).click();

      const panelContexto = page.locator("section.panel").filter({ hasText: "Contexto de vehículo por factura" });
      await expect(panelContexto).toContainText("Mes cerrado: el contexto por factura es de solo lectura.", { timeout: 20_000 });
      await expect(panelContexto.locator("form.contexto-factura input:enabled")).toHaveCount(0);
      await expect(panelContexto.getByRole("button", { name: "Guardar contexto", exact: true })).toHaveCount(0);

      const panelDuplicado = page.locator("section.panel").filter({ hasText: "Posible duplicado de facturas" });
      await expect(panelDuplicado).toBeVisible({ timeout: 20_000 });
      await expect(panelDuplicado).toContainText("Mes cerrado: la revisión de posibles duplicados es de solo lectura.");
      const forma = panelDuplicado.locator("form.pregunta-duplicado");
      await expect(forma).toHaveCount(1);
      await expect(forma.locator("select")).toBeDisabled();
      await expect(forma.locator("input")).toBeDisabled();
      await expect(forma.getByRole("button", { name: "Responder", exact: true })).toHaveCount(0);

      forzarCerrado = false;
      await page.getByRole("button", { name: "Pólizas del mes" }).click();
      await page.getByRole("button", { name: "Estado de resultados, cola y alertas" }).click();
      await expect(panelDuplicado).toBeVisible({ timeout: 20_000 });
      await expect(panelDuplicado.locator("form.pregunta-duplicado select")).toBeEnabled();
      await expect(panelDuplicado.locator("form.pregunta-duplicado input")).toBeEnabled();
      await expect(panelDuplicado.getByRole("button", { name: "Responder", exact: true })).toBeVisible();
    });

    await test.step("cambiar de mes rápido no pinta contexto ni duplicado del periodo anterior", async () => {
      const filtro = page.locator(".filtro-periodo").first();
      const otroMes = datos.fixture.mes === 1 ? 2 : datos.fixture.mes - 1;
      const panelContexto = page.locator("section.panel").filter({ hasText: "Contexto de vehículo por factura" });
      const panelDuplicado = page.locator("section.panel").filter({ hasText: "Posible duplicado de facturas" });
      await expect(panelContexto).toContainText("3 de 3 con contexto", { timeout: 20_000 });
      await expect(panelDuplicado).toBeVisible({ timeout: 20_000 });
      retrasoContextoMes = otroMes;
      retrasoPreguntasMes = otroMes;
      try {
        await filtro.locator("select").selectOption(String(otroMes));
        // Al cambiar de mes la tabla y los avisos anteriores se limpian de inmediato.
        await expect(page.getByText("Unidad 04", { exact: true })).toHaveCount(0, { timeout: 800 });
        await expect(page.getByText(uuidDup1)).toHaveCount(0);
        // Volver antes de que lleguen las respuestas viejas: al llegar tarde no deben pisar el mes actual.
        await filtro.locator("select").selectOption(String(datos.fixture.mes));
        await page.waitForTimeout(1500);
        await expect(panelContexto).toContainText("3 de 3 con contexto", { timeout: 20_000 });
        await expect(panelContexto).toContainText("2,100.00 en Unidad 04");
        await expect(panelDuplicado).toBeVisible({ timeout: 20_000 });
        await expect(panelDuplicado).toContainText(uuidDup1);
        await expect(page.locator("section.panel").filter({ hasText: "Contexto de vehículo por factura" })).not.toContainText("0 de 3 con contexto");
      } finally {
        retrasoContextoMes = null;
        retrasoPreguntasMes = null;
      }
    });

    await test.step("posible duplicado: sin elegir decisión o motivo no avanza; gasto distinto con motivo apaga la alerta sin excluir", async () => {
      const panel = page.locator("section.panel").filter({ hasText: "Posible duplicado de facturas" });
      await expect(panel).toBeVisible({ timeout: 20_000 });
      await expect(panel).toContainText(uuidDup1);
      await expect(panel).toContainText(uuidDup2);
      const forma = panel.locator("form.pregunta-duplicado");
      await expect(forma).toHaveCount(1);
      await forma.getByRole("button", { name: "Responder", exact: true }).click();
      await expect(page.locator(".aviso-error")).toContainText("Elige si es un gasto distinto o un duplicado");
      await forma.getByLabel("Decisión").selectOption("gasto_distinto");
      await forma.getByRole("button", { name: "Responder", exact: true }).click();
      await expect(page.locator(".aviso-error")).toContainText("Explica por qué es un gasto distinto");
      await forma.getByLabel("Motivo", { exact: true }).fill("Compras de dos sucursales distintas");
      await forma.getByRole("button", { name: "Responder", exact: true }).click();
      await expect(page.locator(".aviso-info").filter({ hasText: "Respuesta de posible duplicado guardada" })).toBeVisible({ timeout: 15_000 });
      await expect(panel).toHaveCount(0);
      await expect(page.locator("section.panel").filter({ hasText: "Alertas fiscales del mes" })).not.toContainText("Posible duplicado de factura");
      expect(solicitudesDuplicado).toEqual([{ decision: "gasto_distinto", motivo: "Compras de dos sucursales distintas" }]);
      for (const nombre of [/excluir factura/i, /eliminar factura/i, /bloquear/i]) {
        await expect(page.getByRole("button", { name: nombre })).toHaveCount(0);
      }
    });

    await test.step("responsive sin desbordamiento a 1280 y 430 px", async () => {
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForTimeout(150);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await page.setViewportSize({ width: 430, height: 900 });
      await page.waitForTimeout(200);
      const doc = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, visible: window.innerWidth }));
      expect(doc.scroll).toBeLessThanOrEqual(doc.visible + 1);
      await expect(page.locator("section.panel").filter({ hasText: "Contexto de vehículo por factura" })).toBeVisible();
      await page.setViewportSize({ width: 1280, height: 900 });
    });

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    appAdmin = null;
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

    await test.step("sin segundo LISTO completo el cierre sin IVA se rechaza y sigue en borrador", async () => {
      await page.getByLabel("Confirmar cierre sin IVA si falta el Libro").check();
      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      const aviso = page.locator('[role="alert"]').filter({ hasText: "Estas facturas impiden cerrar el mes por su segunda revisión" });
      await expect(aviso).toContainText(datos.fixture.uuid, { timeout: 20_000 });
      await expect(aviso).toContainText("está en excepción");
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes cerrado" })).toHaveCount(0);
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
      await expect(page.getByLabel("Confirmar cierre sin IVA si falta el Libro")).toHaveCount(0);
    });

    await test.step("con la segunda revisión completa (sistema y otra persona) el cierre sin IVA crea la versión 1", async () => {
      const revision = python("segunda-revision", ["--rfc", datos.rfc, "--uuid", datos.fixture.uuid]);
      expect(revision.segunda_revision_completa).toBe(true);
      expect(revision.primer_listo_por).toBe(datos.usuarios.administrador);
      expect(revision.confirmada_por).toBe("fiscalista@e2e.mx");
      expect(revision.auditoria_sistema_id).toBeTruthy();
      expect(revision.segunda_revision_id).toBeTruthy();

      await page.getByRole("button", { name: "Cerrar mes", exact: true }).click();
      await expect(page.locator(".aviso-error")).toContainText(/IVA/i, { timeout: 20_000 });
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

test("O-3: respuestas tardías de Preparar periodo y Reabrir mes no pintan avisos en otro mes", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-o3");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  const anio = datos.fixture.anio;
  const mesCierre = datos.fixture.mes;
  const otroMes = mesCierre === 1 ? 12 : mesCierre - 1;
  const periodoOtro = `${String(otroMes).padStart(2, "0")}/${anio}`;
  const periodoCierre = `${String(mesCierre).padStart(2, "0")}/${anio}`;
  type Simulada = { status: number; body: Record<string, unknown> };
  let respuestaReabrir: Simulada | null = null;
  let retrasoReabrir = 0;
  let postsReabrir = 0;
  let respuestaPreparar: Simulada | null = null;
  let retrasoPreparar = 0;
  let postsPreparar = 0;
  await page.route("**/api/v1/contabilidad/periodos/*/*/reabrir", async (route) => {
    postsReabrir += 1;
    const simulada = respuestaReabrir;
    await new Promise((resolve) => setTimeout(resolve, retrasoReabrir));
    if (simulada) {
      await route.fulfill({ status: simulada.status, contentType: "application/json", body: JSON.stringify(simulada.body) });
      return;
    }
    await route.continue();
  });
  await page.route("**/api/v1/contabilidad/periodos/*/*/preparar", async (route) => {
    postsPreparar += 1;
    const simulada = respuestaPreparar;
    await new Promise((resolve) => setTimeout(resolve, retrasoPreparar));
    if (simulada) {
      await route.fulfill({ status: simulada.status, contentType: "application/json", body: JSON.stringify(simulada.body) });
      return;
    }
    await route.continue();
  });
  const filtroMes = () => page.locator(".filtro-periodo select").first();
  const esperarPeriodo = async (periodo: string) => {
    await expect(page.locator(".nota").filter({ hasText: `${periodo} (` }).first()).toBeVisible({ timeout: 20_000 });
  };
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await fijarPeriodo(page, anio, mesCierre);
    await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
    const reabrir = page.getByRole("button", { name: "Reabrir mes", exact: true });
    const motivo = page.getByLabel("Motivo de reapertura");

    await test.step("Reabrir mes: éxito retrasado y cambio de mes no pinta el aviso en el mes nuevo", async () => {
      respuestaReabrir = { status: 200, body: { version_reabierta: 99 } };
      retrasoReabrir = 2500;
      await motivo.fill("O-3 reabrir");
      await reabrir.click();
      await filtroMes().selectOption(String(otroMes));
      await esperarPeriodo(periodoOtro);
      await page.waitForTimeout(2800);
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes reabierto" })).toHaveCount(0);
      await expect(page.getByText("versión 99")).toHaveCount(0);
      await expect(page.locator(".aviso-error")).toHaveCount(0);
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible();
      await expect(page.getByRole("button", { name: "Reabrir mes", exact: true })).toHaveCount(0);
      expect(postsReabrir).toBe(1);
    });

    await test.step("Reabrir mes: error retrasado y cambio de mes no pinta el error en el mes nuevo", async () => {
      await fijarPeriodo(page, anio, mesCierre);
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
      respuestaReabrir = { status: 409, body: { detail: "No se puede reabrir el periodo de prueba." } };
      await motivo.fill("O-3 reabrir con error");
      await reabrir.click();
      await filtroMes().selectOption(String(otroMes));
      await esperarPeriodo(periodoOtro);
      await page.waitForTimeout(2800);
      await expect(page.locator(".aviso-error")).toHaveCount(0);
      await expect(page.getByText("No se puede reabrir el periodo de prueba.")).toHaveCount(0);
      await expect(page.locator(".aviso-info").filter({ hasText: "Mes reabierto" })).toHaveCount(0);
      expect(postsReabrir).toBe(2);
    });

    await test.step("Reabrir mes: sin cambio de mes el aviso sí llega a su mes", async () => {
      await fijarPeriodo(page, anio, mesCierre);
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
      respuestaReabrir = { status: 409, body: { detail: "No se puede reabrir el periodo de prueba." } };
      retrasoReabrir = 300;
      await motivo.fill("O-3 reabrir mismo mes");
      await reabrir.click();
      await expect(page.locator(".aviso-error")).toContainText("No se puede reabrir el periodo de prueba.", { timeout: 20_000 });
      expect(postsReabrir).toBe(3);
    });

    await test.step("Preparar periodo: éxito y error retrasados con cambio de mes no dejan avisos ajenos", async () => {
      await fijarPeriodo(page, anio, otroMes);
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 20_000 });
      const preparar = page.getByRole("button", { name: "Preparar periodo", exact: true });
      respuestaPreparar = {
        status: 200,
        body: { resumen: { creadas: 2, actualizadas: 1, reabiertas: 0, cerradas: 0 }, pendientes: 3, cola_en_cero: true },
      };
      retrasoPreparar = 2500;
      await preparar.click();
      await filtroMes().selectOption(String(mesCierre));
      await esperarPeriodo(periodoCierre);
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible({ timeout: 20_000 });
      await page.waitForTimeout(2800);
      await expect(page.locator(".aviso-info").filter({ hasText: "Periodo preparado" })).toHaveCount(0);
      await expect(page.locator(".aviso-error")).toHaveCount(0);
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible();
      expect(postsPreparar).toBe(1);

      await fijarPeriodo(page, anio, otroMes);
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 20_000 });
      respuestaPreparar = { status: 500, body: { detail: "Fallo de prueba al preparar el periodo." } };
      await preparar.click();
      await filtroMes().selectOption(String(mesCierre));
      await esperarPeriodo(periodoCierre);
      await page.waitForTimeout(2800);
      await expect(page.locator(".aviso-error")).toHaveCount(0);
      await expect(page.getByText("Fallo de prueba al preparar el periodo.")).toHaveCount(0);
      await expect(page.locator(".aviso-info").filter({ hasText: "Periodo preparado" })).toHaveCount(0);
      await expect(page.locator(".chip").filter({ hasText: "Cerrado v2" })).toBeVisible();
      expect(postsPreparar).toBe(2);
    });

    await test.step("Preparar periodo: sin cambio de mes el aviso sí llega a su mes", async () => {
      await fijarPeriodo(page, anio, otroMes);
      await expect(page.locator(".chip").filter({ hasText: /^Borrador$/ })).toBeVisible({ timeout: 20_000 });
      respuestaPreparar = {
        status: 200,
        body: { resumen: { creadas: 2, actualizadas: 1, reabiertas: 0, cerradas: 0 }, pendientes: 3, cola_en_cero: true },
      };
      retrasoPreparar = 300;
      await page.getByRole("button", { name: "Preparar periodo", exact: true }).click();
      await expect(page.locator(".aviso-info").filter({ hasText: "Periodo preparado" })).toContainText("2 pregunta(s) nueva(s)", { timeout: 20_000 });
      expect(postsPreparar).toBe(3);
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

test("F4-3: CSV de Banco solo para administrador, fiscalista y auditor, con registro y sin archivo si falla", async () => {
  const anio = datos.fixture.anio;
  const mes = datos.fixture.mes;
  const mm = String(mes).padStart(2, "0");
  const ultimo = new Date(anio, mes, 0).getDate();

  function reporteF43() {
    const periodo = {
      anio, mes, desde: `${anio}-${mm}-01`, hasta: `${anio}-${mm}-${String(ultimo).padStart(2, "0")}`,
      empresa_rfc: datos.rfc, empresa_nombre: "Prueba F4-3",
    };
    const movimiento = (id: string, descripcion: string, referencia: string) => ({
      id, cuenta_id: "cta-f43", banco: "Banco Prueba", cuenta: "****3456", cuenta_nombre: "Operativa",
      fecha: `${anio}-${mm}-20`, fecha_valor: null, tipo: "cargo", importe: "150.00", moneda: "MXN",
      descripcion, referencia, saldo: null,
    });
    const sinConciliar = [
      ["m1", '=HYPERLINK("http://ejemplo.invalid","Ver") NUBE', "REF-1"],
      ["m2", "+SUMA NUBE", "+REF-2"],
      ["m3", "-RESTA NUBE", "-REF-3"],
      ["m4", "@ARROBA NUBE", "@REF-4"],
      ["m5", "PAGO NUBE DIGITAL", "REF-5"],
    ].map(([id, descripcion, referencia]) => ({
      movimiento: movimiento(id, descripcion, referencia),
      sugerencias: [],
      repartos_sugeridos: [],
    }));
    const reporte = {
      periodo,
      cuentas: [{ id: "cta-f43", banco: "Banco Prueba", nombre: "Operativa", cuenta: "****3456", moneda: "MXN" }],
      resumen: {
        movimientos: 5, conciliados: 0, sin_conciliar: 5,
        por_moneda: {
          MXN: {
            abonos: { count: 0, importe: "0.00" }, cargos: { count: 5, importe: "750.00" },
            conciliados: 0, sin_conciliar: 5, conciliados_importe: "0.00",
            sin_conciliar_importe: "750.00", diferencia_absoluta: "0.00", conciliado_al_centavo: true,
          },
        },
      },
      conciliados: [],
      sin_conciliar: sinConciliar,
      rep_sin_respaldo: [],
      facturas_pue_sin_respaldo: [],
      estados: [{
        id: "estado-f43", cuenta_id: "cta-f43", archivo: "estado_f43.csv", moneda: "MXN",
        periodo_desde: periodo.desde, periodo_hasta: periodo.hasta, saldo_inicial: "1000.00",
        saldo_final: "250.00", total_abonos: "0.00", total_cargos: "750.00",
        cuadre_saldo: { verificable: true, cuadra: true }, importado_en: "2026-11-30T18:00:00+00:00",
        banco: "Banco Prueba", cuenta: "****3456", cuenta_nombre: "Operativa",
      }],
      estados_con_diferencia_saldo: [],
    };
    return {
      disponible: true, servicio: "contabilidad", version: 1,
      empresa: { rfc: datos.rfc, nombre: "Prueba F4-3" }, periodo,
      generado_en: "2026-12-01T10:00:00+00:00", consultado_en: "2026-12-01T10:00:05+00:00",
      se_concilia_en: "Auditoría", texto_fijo: "Se concilia en Auditoría",
      mes_cerrado: false, aviso_cierre: null, reporte,
    };
  }

  async function abrirBanco(perfil: string, email: string) {
    const carpeta = fs.mkdtempSync(path.join(perfilTemporal, `f43-${perfil}-`));
    const { app, page } = await abrirApp(perfil);
    await app.evaluate(({ session }, destino) => {
      const g = globalThis as unknown as { __descargasF43?: Array<{ nombre: string; ruta: string }> };
      g.__descargasF43 = [];
      session.defaultSession.on("will-download", (_evento: any, item: any) => {
        const nombre = item.getFilename();
        const ruta = `${destino}/${nombre}`;
        g.__descargasF43!.push({ nombre, ruta });
        item.setSavePath(ruta);
      });
    }, carpeta);
    const estado = { fallarExport: false };
    await page.route("**/api/v1/contabilidad/banco/conciliacion**", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith("/exportacion")) {
        if (estado.fallarExport) {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({ detail: "Fallo simulado de bitácora" }),
          });
        } else {
          await route.continue();
        }
        return;
      }
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(reporteF43()) });
    });
    await entrar(page, email, datos.password);
    await irASeccion(page, "Banco", "Conciliación bancaria");
    // La vista abre en el mes anterior a hoy; la prueba usa el periodo de sus datos.
    const periodoBanco = page.locator(".filtro-periodo").first();
    await periodoBanco.locator("select").first().selectOption(String(mes));
    await periodoBanco.locator("input[type='number']").fill(String(anio));
    const boton = page.getByRole("button", { name: "Descargar CSV", exact: true });
    await expect(boton).toBeVisible({ timeout: 15_000 });
    return { app, page, boton, carpeta, estado };
  }

  try {
    // Capturista: el botón queda deshabilitado en pantalla.
    const cap = await abrirBanco("capturista-f43", datos.usuarios.capturista);
    try {
      await expect(cap.boton).toBeDisabled();
      await expect(cap.page.locator("table.tabla-detalle-banco tbody tr")).toHaveCount(5);
    } finally {
      await cap.app.close().catch(() => undefined);
    }

    // Fiscalista y auditor: descargan, registran (201) y el archivo conserva filas, orden, importes y textos seguros.
    for (const rol of ["fiscalista", "auditor"] as const) {
      const abierta = await abrirBanco(`${rol}-f43`, datos.usuarios[rol]);
      try {
        const { app, page, boton } = abierta;
        const cuerpos: Array<Record<string, unknown>> = [];
        const respuestas: number[] = [];
        page.on("request", (peticion) => {
          if (peticion.method() === "POST" && peticion.url().includes("/banco/conciliacion/exportacion")) {
            cuerpos.push(JSON.parse(peticion.postData() || "{}"));
          }
        });
        page.on("response", (respuesta) => {
          if (respuesta.url().includes("/banco/conciliacion/exportacion")) respuestas.push(respuesta.status());
        });
        await page.getByLabel("Buscar").fill("NUBE");
        const filasTabla = page.locator("table.tabla-detalle-banco tbody tr");
        await expect(filasTabla).toHaveCount(5);
        const ordenPantalla = await filasTabla.evaluateAll((filas) =>
          filas.map((fila) => (fila.querySelectorAll("td")[5]?.querySelector("div")?.textContent || "").trim()),
        );
        expect(ordenPantalla).toHaveLength(5);
        await boton.click();
        await expect.poll(() => respuestas.length, { timeout: 15_000 }).toBe(1);
        expect(respuestas).toEqual([201]);
        await expect.poll(() => app.evaluate(() => (globalThis as unknown as { __descargasF43?: unknown[] }).__descargasF43?.length || 0), { timeout: 15_000 }).toBe(1);
        const descargas = await app.evaluate(() => (globalThis as unknown as { __descargasF43: Array<{ nombre: string; ruta: string }> }).__descargasF43);
        expect(descargas[0].nombre).toBe(`conciliacion_banco_${anio}_${mm}.csv`);
        await expect.poll(() => fs.existsSync(descargas[0].ruta) && fs.statSync(descargas[0].ruta).size > 0, { timeout: 10_000 }).toBe(true);
        const csv = fs.readFileSync(descargas[0].ruta, "utf8");
        const posiciones = ordenPantalla.map((texto) => csv.indexOf(texto.replace(/"/g, '""')));
        expect(posiciones.every((posicion) => posicion >= 0), "el CSV conserva las filas y sus textos").toBe(true);
        expect([...posiciones].sort((a, b) => a - b)).toEqual(posiciones);
        expect(csv).toContain("'+SUMA NUBE");
        expect(csv).toContain("'-RESTA NUBE");
        expect(csv).toContain("\"'=HYPERLINK");
        expect(csv).toContain("'@ARROBA NUBE");
        expect(csv).not.toMatch(/(^|\n|,)"?[=+\-@]/);
        expect((csv.match(/150\.00/g) || []).length).toBe(5);
        expect(cuerpos).toHaveLength(1);
        expect(cuerpos[0]).toMatchObject({
          anio, mes, filas: 5, estado: "todos", moneda: "todas", con_busqueda: true,
        });
        const cuerpoTxt = JSON.stringify(cuerpos[0]);
        for (const sensible of ["NUBE", "NDI", "0123456789", "11111111-1111-1111-1111-111111111111", datos.rfc]) {
          expect(cuerpoTxt).not.toContain(sensible);
        }
      } finally {
        await abierta.app.close().catch(() => undefined);
      }
    }

    // Si falla el registro, no se entrega archivo; al reintentar sí descarga.
    const fallo = await abrirBanco("admin-f43-fallo", datos.usuarios.administrador);
    try {
      const { app, page, boton, estado } = fallo;
      estado.fallarExport = true;
      await boton.click();
      await expect(page.locator(".aviso-error")).toContainText("No se pudo descargar el CSV", { timeout: 10_000 });
      await page.waitForTimeout(500);
      expect(await app.evaluate(() => (globalThis as unknown as { __descargasF43?: unknown[] }).__descargasF43?.length || 0)).toBe(0);
      estado.fallarExport = false;
      await boton.click();
      await expect.poll(() => app.evaluate(() => (globalThis as unknown as { __descargasF43?: unknown[] }).__descargasF43?.length || 0), { timeout: 15_000 }).toBe(1);
      expect(await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length)).toBeGreaterThan(0);
    } finally {
      await fallo.app.close().catch(() => undefined);
    }
  } finally {
    // Las aplicaciones se cierran en cada bloque; no se toca «Copiar plantilla».
  }
});

test("banco en Contabilidad: consulta de solo lectura, estados, CSV seguro, no disponible y responsive 1280/430", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-banco");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  let escenario: "lleno" | "no_disponible" | "sin_estados" = "lleno";

  function fechas(anio: number, mes: number) {
    const mm = String(mes).padStart(2, "0");
    const ultimo = new Date(anio, mes, 0).getDate();
    return { desde: `${anio}-${mm}-01`, hasta: `${anio}-${mm}-${String(ultimo).padStart(2, "0")}` };
  }

  function reporteVacio(anio: number, mes: number) {
    const periodo = { anio, mes, ...fechas(anio, mes), empresa_rfc: datos.rfc, empresa_nombre: "Prueba Banco" };
    return {
      periodo,
      cuentas: [],
      resumen: { movimientos: 0, conciliados: 0, sin_conciliar: 0, por_moneda: {} },
      conciliados: [],
      sin_conciliar: [],
      rep_sin_respaldo: [],
      facturas_pue_sin_respaldo: [],
      nota_facturas_pue: "Las facturas PUE sin respaldo son una señal para revisar.",
      estados: [],
      estados_con_diferencia_saldo: [],
    };
  }

  function sobreLleno(anio: number, mes: number) {
    const periodo = { anio, mes, ...fechas(anio, mes), empresa_rfc: datos.rfc, empresa_nombre: "Prueba Banco" };
    const mov = (id: string, tipo: string, importe: string, moneda: string, descripcion: string, cuenta: string) => ({
      id, cuenta_id: moneda === "USD" ? "cuenta-usd" : "cuenta-mxn",
      banco: moneda === "USD" ? "Banco USD" : "Banco MXN",
      cuenta, cuenta_nombre: moneda === "USD" ? "Dólares" : "Operativa",
      fecha: "2026-11-20", fecha_valor: null, tipo, importe, moneda, descripcion,
      referencia: `REF-${id}`, saldo: null,
    });
    const objetivoFactura = (uuid: string, importe: string, contraparte: string) => ({
      tipo: "factura", uuid, direccion: "pago", contraparte_rfc: "NUBE010101AB1",
      contraparte_nombre: contraparte, fecha: "2026-11-20", moneda: "MXN",
      importe, metodo_pago: "PUE", estado: "vigente",
    });
    const enlaceFactura = (id: string, uuid: string, importe: string, contraparte: string, estado: Record<string, unknown>) => ({
      id, tipo_objetivo: "factura", origen: "manual", importe_objetivo: importe, diferencia: "0.00",
      conciliado_en: "2026-11-21T10:00:00+00:00", objetivo: objetivoFactura(uuid, importe, contraparte),
      en_contabilidad: estado,
    });
    const m1 = mov("m1", "cargo", "300.00", "MXN", "PAGO REPARTIDO TRES FACTURAS", "****3456");
    const m2 = mov("m2", "cargo", "120.00", "MXN", "PAGO REP PPD", "****3456");
    const m3 = mov("m3", "cargo", "1500.00", "MXN", "PAGO FACTURA CON DIFERENCIA", "****3456");
    const m4 = mov("m4", "cargo", "1000.00", "MXN", '=HYPERLINK("http://malo.mx","clic")', "****3456");
    const m5 = mov(
      "m5", "abono", "250.00", "MXN",
      "TRANSF A TERCERO CTA ****6789 PAGO TARJETA ****1234 AMEX ****0005 " +
        "CLABE ****4321 FACT ****1234 " +
        "UUID aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa RASTREO MBAN0101260000000012345678 " +
        "FECHA 2026-11-20 DEPOSITO REF 123456789",
      "****3456",
    );
    m5.referencia = "REF ****7890";
    const m6 = mov("m6", "cargo", "25.00", "USD", "CARGO USD SIN CONCILIAR", "****6677");
    const m7 = mov("m7", "abono", "10.00", "USD", "ABONO USD SIN CONCILIAR", "****6677");
    const m8 = mov("m8", "cargo", "999.99", "MXN", "COMISION BANCARIA", "****3456");
    const conciliadoReparto = {
      movimiento: m1,
      conciliacion: null,
      conciliaciones: [
        enlaceFactura("e1", "aaaa0000-0000-4000-8000-000000000001", "100.00", "Proveedor Uno", {
          estado: "coincide", etiqueta: "Está", detalle: "Está en Contabilidad con el mismo total y moneda.",
        }),
        enlaceFactura("e2", "aaaa0000-0000-4000-8000-000000000002", "100.00", "Proveedor Dos", {
          estado: "no_existe", etiqueta: "No está", detalle: "No está en Contabilidad.",
        }),
        enlaceFactura("e3", "aaaa0000-0000-4000-8000-000000000003", "100.00", "Proveedor Tres", {
          estado: "cancelada", etiqueta: "Cancelada", detalle: "Está cancelada en Contabilidad.",
        }),
      ],
      reparto: true,
    };
    const conciliacionRep = {
      id: "e4", tipo_objetivo: "rep", origen: "manual", importe_objetivo: "120.00", diferencia: "0.00",
      conciliado_en: "2026-11-21T11:00:00+00:00",
      objetivo: {
        tipo: "rep", uuid: "bbbb0000-0000-4000-8000-000000000004", direccion: "pago",
        contraparte_rfc: "NUBE010101AB1", contraparte_nombre: "Nube Digital", fecha: "2026-11-20",
        moneda: "MXN", importe: "120.00", forma_pago: "03",
        facturas: [{ factura_uuid: "aaaa0000-0000-4000-8000-000000000004", num_parcialidad: 1, imp_pagado: "120.00" }],
      },
      en_contabilidad: null,
    };
    const conciliadoRep = {
      movimiento: m2,
      conciliacion: conciliacionRep,
      conciliaciones: [conciliacionRep],
      reparto: false,
    };
    const conciliacionDistinto = enlaceFactura("e5", "aaaa0000-0000-4000-8000-000000000005", "1500.00", "Proveedor Cinco", {
      estado: "importe_distinto", etiqueta: "Importe distinto",
      detalle: "En Contabilidad tiene 1500.01 MXN y en Auditoría 1500.00 MXN.",
    });
    const conciliadoDistinto = {
      movimiento: m3,
      conciliacion: conciliacionDistinto,
      conciliaciones: [conciliacionDistinto],
      reparto: false,
    };
    return {
      disponible: true,
      servicio: "contabilidad",
      version: 1,
      empresa: { rfc: datos.rfc, nombre: "Prueba Banco" },
      periodo: { anio, mes, desde: periodo.desde, hasta: periodo.hasta },
      generado_en: "2026-12-01T10:00:00+00:00",
      consultado_en: "2026-12-01T10:00:05+00:00",
      se_concilia_en: "Auditoría",
      texto_fijo: "Se concilia en Auditoría",
      mes_cerrado: true,
      aviso_cierre: "El mes está cerrado en Contabilidad: la conciliación bancaria es información actual de Auditoría y no forma parte de la foto ni del hash del cierre.",
      reporte: {
        periodo,
        cuentas: [
          { id: "cuenta-mxn", banco: "Banco MXN", nombre: "Operativa", cuenta: "****3456", moneda: "MXN" },
          { id: "cuenta-usd", banco: "Banco USD", nombre: "Dólares", cuenta: "****6677", moneda: "USD" },
        ],
        resumen: {
          movimientos: 8,
          conciliados: 3,
          sin_conciliar: 5,
          por_moneda: {
            MXN: {
              abonos: { count: 1, importe: "250.00" }, cargos: { count: 5, importe: "3919.99" },
              conciliados: 3, sin_conciliar: 3, conciliados_importe: "1920.00",
              sin_conciliar_importe: "2249.99", diferencia_absoluta: "0.00", conciliado_al_centavo: true,
            },
            USD: {
              abonos: { count: 1, importe: "10.00" }, cargos: { count: 1, importe: "25.00" },
              conciliados: 0, sin_conciliar: 2, conciliados_importe: "0.00",
              sin_conciliar_importe: "35.00", diferencia_absoluta: "0.00", conciliado_al_centavo: true,
            },
          },
        },
        conciliados: [conciliadoReparto, conciliadoRep, conciliadoDistinto],
        sin_conciliar: [
          { movimiento: m4, sugerencias: [], repartos_sugeridos: [] },
          { movimiento: m5, sugerencias: [], repartos_sugeridos: [] },
          { movimiento: m6, sugerencias: [], repartos_sugeridos: [] },
          { movimiento: m7, sugerencias: [], repartos_sugeridos: [] },
          { movimiento: m8, sugerencias: [], repartos_sugeridos: [] },
        ],
        rep_sin_respaldo: [{
          tipo_objetivo: "rep", uuid: "cccc0000-0000-4000-8000-000000000006", direccion: "pago",
          fecha: "2026-11-22", importe: "80.00", moneda: "MXN",
          contraparte_rfc: "NUBE010101AB1", forma_pago: "03", movimientos_parecidos: [],
        }],
        facturas_pue_sin_respaldo: [{
          tipo_objetivo: "factura", uuid: "dddd0000-0000-4000-8000-000000000007", direccion: "pago",
          fecha: "2026-11-23", importe: "500.00", moneda: "MXN",
          contraparte_rfc: "NUBE010101AB1", contraparte_nombre: "Nube Digital", metodo_pago: "PUE",
          movimientos_parecidos: [{
            movimiento_id: "m8", fecha: "2026-11-23", tipo: "cargo", importe: "500.00", moneda: "MXN",
            banco: "Banco MXN", cuenta: "****3456", cuenta_nombre: "Operativa", descripcion: "POSIBLE PAGO",
          }],
        }],
        nota_facturas_pue: "Las facturas PUE sin respaldo pueden haberse pagado por otro medio. Es una señal para revisar, no un error.",
        estados: [
          {
            id: "estado-mxn", cuenta_id: "cuenta-mxn", archivo: "estado_mxn_nov.csv", moneda: "MXN",
            periodo_desde: "2026-11-01", periodo_hasta: "2026-11-30", saldo_inicial: "10000.00",
            saldo_final: "7000.00", total_abonos: "250.00", total_cargos: "3250.00",
            cuadre_saldo: { verificable: true, cuadra: true }, importado_en: "2026-11-30T18:00:00+00:00",
            banco: "Banco MXN", cuenta: "****3456", cuenta_nombre: "Operativa",
          },
          {
            id: "estado-usd", cuenta_id: "cuenta-usd", archivo: "estado_usd_nov.csv", moneda: "USD",
            periodo_desde: "2026-11-01", periodo_hasta: "2026-11-30", saldo_inicial: "100.00",
            saldo_final: "120.00", total_abonos: "10.00", total_cargos: "25.00",
            cuadre_saldo: { verificable: true, cuadra: false, diferencias: [{ fila: 2, diferencia: "-35.00" }] },
            importado_en: "2026-11-30T18:05:00+00:00",
            banco: "Banco USD", cuenta: "****6677", cuenta_nombre: "Dólares",
          },
        ],
        estados_con_diferencia_saldo: ["estado-usd"],
      },
    };
  }

  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await page.route("**/api/v1/contabilidad/banco/conciliacion*", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith("/exportacion")) {
        await route.continue();
        return;
      }
      const anio = Number(url.searchParams.get("anio") || 2026);
      const mes = Number(url.searchParams.get("mes") || 11);
      if (escenario === "no_disponible") {
        const motivo = "No se pudo consultar la conciliación bancaria en Auditoría: Auditoría rechazó el token de enlace. Revisa que sea la clave correcta y que siga activa.";
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ disponible: false, motivo, detail: motivo }),
        });
        return;
      }
      if (escenario === "sin_estados") {
        const periodo = { anio, mes, ...fechas(anio, mes) };
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            disponible: true, servicio: "contabilidad", version: 1,
            empresa: { rfc: datos.rfc, nombre: "Prueba Banco" }, periodo,
            generado_en: "2026-12-01T10:00:00+00:00", consultado_en: "2026-12-01T10:00:05+00:00",
            se_concilia_en: "Auditoría", texto_fijo: "Se concilia en Auditoría",
            mes_cerrado: false, aviso_cierre: null, reporte: reporteVacio(anio, mes),
          }),
        });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(sobreLleno(anio, mes)),
      });
    });
    await irASeccion(page, "Banco", "Conciliación bancaria");
    // Periodo fijo: la vista abre en el mes anterior a hoy y más abajo se cambia a diciembre.
    await page.locator(".filtro-periodo select").first().selectOption("11");
    await page.locator(".filtro-periodo input[type='number']").first().fill("2026");
    await expect(page.getByText("Se concilia en Auditoría").first()).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText("Solo lectura", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("no forma parte de la foto").first()).toBeVisible();
    for (const nombre of [/conciliar/i, /repartir/i, /quitar enlace/i, /desconciliar/i]) {
      await expect(page.getByRole("button", { name: nombre })).toHaveCount(0);
    }

    await test.step("resumen por moneda, conciliados con reparto y REP, sin conciliar y avisos", async () => {
      const panelMonedas = page.locator("section.panel").filter({ hasText: "Resumen por moneda" });
      const filasMoneda = panelMonedas.locator("tbody tr");
      await expect(filasMoneda).toHaveCount(2);
      await expect(filasMoneda.filter({ hasText: "MXN" })).toContainText("3919.99");
      await expect(filasMoneda.filter({ hasText: "USD" })).toContainText("25.00");
      await expect(page.locator(".principal")).not.toContainText("1525.00");
      await expect(page.getByText("Conciliado (reparto 1:3)").first()).toBeVisible();
      await expect(page.getByText("No aplica (REP)").first()).toBeVisible();
      const estadosContabilidad = await page.locator(".chip-en-contabilidad").allTextContents();
      for (const esperado of ["Está", "No está", "Cancelada", "Importe distinto"]) {
        expect(estadosContabilidad).toContain(esperado);
      }
      await expect(page.locator(".principal")).toContainText("COMISION");
      await expect(page.getByText("Estados con diferencia de saldo").first()).toBeVisible();
      await expect(page.getByText("estado_usd_nov.csv").first()).toBeVisible();
      await expect(page.getByText("Facturas PUE sin respaldo").first()).toBeVisible();
      await expect(page.getByText("REP sin respaldo").first()).toBeVisible();
      await expect(page.getByText("dddd0000-0000-4000-8000-000000000007").first()).toBeVisible();
      await expect(page.getByText("****3456").first()).toBeVisible();
      const principal = page.locator(".principal");
      for (const numero of [
        "0123456789", "01234567890", "4152313412341234", "378282246310005",
        "00098765432", "032 180 00098765432 1", "12345678901234",
      ]) {
        await expect(principal).not.toContainText(numero);
      }
      for (const visible of [
        "CTA ****6789", "TARJETA ****1234", "AMEX ****0005", "CLABE ****4321",
        "FACT ****1234", "DEPOSITO REF 123456789", "FECHA 2026-11-20",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "MBAN0101260000000012345678",
        "REF ****7890",
      ]) {
        await expect(principal).toContainText(visible);
      }
    });

    await test.step("volver a elegir el mismo mes conserva el panel cargado", async () => {
      const mesActual = await page.locator(".filtro-periodo select").first().inputValue();
      await page.locator(".filtro-periodo select").first().selectOption(mesActual);
      await expect(page.locator(".resumen-factura").first()).toBeVisible();
      await expect(page.getByText("Resumen por moneda").first()).toBeVisible();
      await expect(page.locator("table.tabla-detalle-banco tbody tr").first()).toBeVisible();
      await expect(page.locator(".aviso-error")).toHaveCount(0);
    });

    await test.step("filtros y CSV sin fórmulas ejecutables", async () => {
      const tabla = page.locator("table.tabla-detalle-banco");
      await expect(tabla.locator("tbody tr").first()).toBeVisible();
      await page.getByLabel("Buscar").fill("HYPERLINK");
      await expect(tabla.locator("tbody tr")).toHaveCount(1);
      await expect(tabla).toContainText('=HYPERLINK("http://malo.mx","clic")');
      await page.getByLabel("Buscar").fill("");
      await page.getByLabel("Estado").selectOption("sin_conciliar");
      await expect(tabla).toContainText("CARGO USD SIN CONCILIAR");
      await expect(tabla).not.toContainText("PAGO REPARTIDO TRES FACTURAS");
      await page.getByLabel("Moneda").selectOption("USD");
      await expect(tabla).toContainText("25.00");
      await expect(tabla).not.toContainText("PAGO FACTURA CON DIFERENCIA");
      await page.getByLabel("Estado").selectOption("todos");
      await page.getByLabel("Moneda").selectOption("todas");
      const rutaDescarga = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "e2e-csv-")), "conciliacion.csv");
      await app.evaluate(({ BrowserWindow }, ruta) => {
        const g = globalThis as unknown as { __descargaCsv?: Promise<string> };
        g.__descargaCsv = new Promise<string>((resolver) => {
          BrowserWindow.getAllWindows()[0].webContents.session.once("will-download", (_evento, item) => {
            item.setSavePath(ruta);
            item.once("done", (_fin, estado) => resolver(estado));
          });
        });
      }, rutaDescarga);
      const promesaRespuestaCsv = page.waitForResponse(
        (respuesta) => respuesta.url().includes("/api/v1/contabilidad/banco/conciliacion/exportacion"),
        { timeout: 15_000 },
      );
      await page.getByRole("button", { name: "Descargar CSV", exact: true }).click();
      expect((await promesaRespuestaCsv).status()).toBe(201);
      const estadoDescarga = await app.evaluate(
        () => (globalThis as unknown as { __descargaCsv?: Promise<string> }).__descargaCsv,
      );
      expect(estadoDescarga).toBe("completed");
      const csv = fs.readFileSync(rutaDescarga as string, "utf8");
      expect(csv).toContain("'=HYPERLINK");
      expect(csv).not.toMatch(/(^|\n)"?=HYPERLINK/);
      expect(csv).not.toContain("9876543210123456");
      for (const numero of [
        "0123456789", "01234567890", "4152313412341234", "378282246310005",
        "00098765432", "032 180 00098765432 1", "12345678901234",
      ]) {
        expect(csv).not.toContain(numero);
      }
      for (const visible of [
        "CTA ****6789", "TARJETA ****1234", "AMEX ****0005", "CLABE ****4321",
        "FACT ****1234", "DEPOSITO REF 123456789", "FECHA 2026-11-20",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "MBAN0101260000000012345678",
        "REF ****7890",
      ]) {
        expect(csv).toContain(visible);
      }
    });

    await test.step("responsive sin desbordamiento a 1280 y 430 px", async () => {
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForTimeout(150);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await expect(page.getByRole("button", { name: "Descargar CSV", exact: true })).toBeVisible();
      await page.setViewportSize({ width: 430, height: 900 });
      await page.waitForTimeout(200);
      const doc = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, visible: window.innerWidth }));
      expect(doc.scroll).toBeLessThanOrEqual(doc.visible + 1);
      const boton = page.getByRole("button", { name: "Descargar CSV", exact: true });
      await expect(boton).toBeVisible();
      const caja = await boton.boundingBox();
      expect(caja).not.toBeNull();
      expect(caja!.x).toBeGreaterThanOrEqual(0);
      expect(caja!.x + caja!.width).toBeLessThanOrEqual(430);
      await expect(page.getByText("Se concilia en Auditoría").first()).toBeVisible();
      await page.setViewportSize({ width: 1280, height: 900 });
    });

    await test.step("no disponible con motivo, nunca ceros ni listas vacías; mes sin estados distinto", async () => {
      escenario = "no_disponible";
      await page.locator(".filtro-periodo select").first().selectOption("12");
      await expect(page.locator(".aviso-error")).toContainText("No disponible", { timeout: 15_000 });
      await expect(page.locator(".aviso-error")).toContainText("token de enlace");
      await expect(page.locator(".resumen-factura")).toHaveCount(0);
      await expect(page.locator("table.tabla-detalle-banco")).toHaveCount(0);
      await expect(page.getByText("Sin estados cargados")).toHaveCount(0);
      await expect(page.getByText("Todo conciliado")).toHaveCount(0);

      escenario = "sin_estados";
      await page.locator(".filtro-periodo select").first().selectOption("10");
      await expect(page.locator(".vacio").filter({ hasText: "Sin estados cargados" })).toBeVisible({ timeout: 15_000 });
      await expect(page.getByText("Todo conciliado")).toHaveCount(0);
      await expect(page.locator(".aviso-error")).toHaveCount(0);
      await expect(page.getByText("Sin estados cargados").first()).toBeVisible();
    });

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    appAdmin = null;
    paginaActual = null;
  }
});

test("H4-F2: totales de Resultados separan subtotales por sección y no suman ingresos con gastos", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-totales-resultados");
  appAdmin = app;
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await page.route("**/api/v1/contabilidad/estado-resultados*", async (route) => {
      const respuesta = await route.fetch();
      const estado = await respuesta.json();
      if (estado.periodo?.mes === datos.fixture.mes && estado.periodo?.anio === datos.fixture.anio) {
        const gasto = estado.gastos.cuentas[0];
        const filaGasto = gasto.filas?.[0] || {
          factura_uuid: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
          tipo_cfdi: "I",
          fecha: "2026-11-20",
          ambito: "recibida",
          rfc_contraparte: "PRV010101AB1",
          nombre_contraparte: "Proveedor de prueba",
          descripcion: "Gasto de prueba",
          clave_prod_serv: "81111500",
          item_clave: "1",
          importe: "1400.00",
          origen_clasificacion: "manual",
          justificacion: "Prueba de subtotales",
          regla: null,
        };
        estado.ingresos = {
          total: "1500.00",
          cuentas: [{
            ...gasto,
            cuenta_id: "cuenta-ingreso-prueba",
            codigo: "401-001",
            nombre: "Ingresos de prueba",
            tipo: "ingreso",
            importe: "1500.00",
            conceptos: 1,
            facturas: 1,
            filas: [{
              ...filaGasto,
              factura_uuid: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
              tipo_cfdi: "I",
              ambito: "emitida",
              rfc_contraparte: "CLI010101AB1",
              nombre_contraparte: "Cliente de prueba",
              descripcion: "Servicio de prueba",
              importe: "1500.00",
              origen_clasificacion: "manual",
              justificacion: "Prueba de subtotales de ingreso",
            }],
          }],
        };
        estado.costos = { total: "0.00", cuentas: [] };
        estado.gastos = {
          total: "1400.00",
          cuentas: [{ ...gasto, importe: "1400.00", filas: [{ ...filaGasto, importe: "1400.00" }] }],
        };
        estado.utilidad_bruta = "1500.00";
        estado.utilidad_operativa = "100.00";
        estado.resultado = "100.00";
        estado.cuadre = { ...estado.cuadre, base_clasificada: "2900.00", base_facturas: "2900.00", cuadra: true };
      }
      await route.fulfill({ response: respuesta, json: estado });
    });
    await fijarPeriodo(page, datos.fixture.anio, datos.fixture.mes);
    await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();

    const panelCuentas = page.locator("section.panel").filter({ hasText: "Cuentas con movimiento" });
    await expect(panelCuentas.locator("table.hoja-calculo tbody tr").filter({ hasText: "401-001" })).toBeVisible({ timeout: 20_000 });
    const pieCuentas = panelCuentas.locator("tfoot");
    await expect(pieCuentas).toContainText("Ingresos 1500.00");
    await expect(pieCuentas).toContainText("Costos 0.00");
    await expect(pieCuentas).toContainText("Gastos 1400.00");
    await expect(pieCuentas).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): 100.00");
    await expect(pieCuentas).not.toContainText("2900.00");

    const panelDetalle = page.locator("section.panel").filter({ hasText: "Detalle por factura y concepto" });
    const pieDetalle = panelDetalle.locator("tfoot");
    await expect(panelDetalle.locator("table.hoja-calculo tbody tr")).toHaveCount(2, { timeout: 20_000 });
    await expect(pieDetalle).toContainText("Ingresos 1500.00");
    await expect(pieDetalle).toContainText("Gastos 1400.00");
    await expect(pieDetalle).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): 100.00");
    await expect(pieDetalle).not.toContainText("2900.00");
    await expect(pieDetalle).toContainText("Facturas únicas visibles: 2");
    await expect(pieCuentas).toContainText("Utilidad bruta 1500.00");
    await expect(pieCuentas).toContainText("Pendientes");
    await expect(pieCuentas).toContainText("Cuadre:");
    await expect(pieDetalle).toContainText("Renglones clasificados visibles: 2");
    await expect(pieDetalle).toContainText("Manual 2 · Regla 0");

    // N-2: al filtrar sólo Gastos, el resultado es parcial y no se llama pérdida.
    await panelCuentas.getByLabel("Filtrar por Sección").fill("Gastos");
    await expect(pieCuentas).toContainText("Resultado parcial de lo filtrado (ingresos − costos − gastos): -1400.00", { timeout: 20_000 });
    await expect(pieCuentas).toContainText("parcial: el filtro oculta renglones");
    await expect(pieCuentas).not.toContainText("pérdida");
    await panelCuentas.getByRole("button", { name: "Quitar filtros", exact: true }).click();
    await expect(pieCuentas).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): 100.00", { timeout: 20_000 });

    await panelDetalle.getByLabel("Filtrar por Sección").fill("Gastos");
    await expect(pieDetalle).toContainText("Resultado parcial de lo filtrado (ingresos − costos − gastos): -1400.00", { timeout: 20_000 });
    await expect(pieDetalle).not.toContainText("pérdida");
    await panelDetalle.getByRole("button", { name: "Quitar filtros", exact: true }).click();
    await expect(pieDetalle).toContainText("Resultado de lo filtrado (ingresos − costos − gastos): 100.00", { timeout: 20_000 });

    // N-1: en celular no se congela la primera columna de datos y queda libre al menos la mitad de la hoja.
    for (const ancho of [430, 390]) {
      await page.setViewportSize({ width: ancho, height: 900 });
      await page.waitForTimeout(250);
      for (const caso of [
        {
          panel: panelCuentas,
          visibles: ["Sección", "Cuenta o concepto", "Importe"],
          ocultas: ["Código", "Conceptos", "Facturas", "Atributos"],
          detalle: ["Código", "Conceptos", "Facturas", "Atributos"],
        },
        {
          panel: panelDetalle,
          visibles: ["Sección", "Cuenta", "Importe", "Origen"],
          ocultas: ["Fecha", "Contraparte", "Factura (UUID)", "Descripción"],
          detalle: ["Fecha", "Contraparte", "Factura (UUID)", "Descripción", "Clave SAT"],
        },
      ]) {
        const panel = caso.panel;
        const medidas = await panel.evaluate((seccion) => {
          const envoltura = seccion.querySelector(".hoja-envoltura") as HTMLElement;
          const numero = envoltura.querySelector("thead tr.hoja-etiquetas th.hoja-esquina") as HTMLElement;
          const fija = envoltura.querySelector("tbody td.hoja-col-fija") as HTMLElement;
          const cabecera = envoltura.querySelector("thead") as HTMLElement;
          const pie = envoltura.querySelector("tfoot") as HTMLElement;
          const marco = envoltura.getBoundingClientRect();
          const numeroMarco = numero.getBoundingClientRect();
          const pieFijo = Array.from(pie.querySelectorAll("td, th")).some(
            (celda) => getComputedStyle(celda as HTMLElement).position === "sticky",
          );
          const alturaVisible = envoltura.clientHeight;
          const libreAlto = alturaVisible - cabecera.getBoundingClientRect().height - (pieFijo ? pie.getBoundingClientRect().height : 0);
          return {
            documento: document.documentElement.scrollWidth,
            vista: window.innerWidth,
            visible: envoltura.clientWidth,
            scroll: envoltura.scrollWidth,
            numeroAncho: numeroMarco.right - marco.left,
            posicionFija: getComputedStyle(fija).position,
            pieFijo,
            alturaVisible,
            libreAlto,
          };
        });
        expect(medidas.documento).toBeLessThanOrEqual(medidas.vista + 1);
        expect(medidas.scroll).toBeGreaterThan(medidas.visible);
        expect(medidas.visible - medidas.numeroAncho).toBeGreaterThanOrEqual(medidas.visible / 2);
        expect(medidas.posicionFija).toBe("static");
        expect(medidas.pieFijo).toBe(false);
        expect(medidas.libreAlto).toBeGreaterThanOrEqual(medidas.alturaVisible / 2);
        esperarPieMovilLegible(await revisarPieMovilDePanel(panel));

        const encabezados = (await panel.locator("thead tr.hoja-etiquetas th:visible").allTextContents())
          .map((texto) => texto.trim().replace(/[↕↑↓]/g, "").trim());
        for (const etiqueta of caso.visibles) {
          expect(encabezados.some((texto) => texto.includes(etiqueta)), `${etiqueta} debe seguir visible en ${ancho}px`).toBe(true);
        }
        for (const etiqueta of caso.ocultas) {
          expect(encabezados.some((texto) => texto.includes(etiqueta)), `${etiqueta} pasa al panel por fila en ${ancho}px`).toBe(false);
        }
        const panelFila = panel.locator("tr.hoja-fila-detalle-movil details.hoja-mas-datos").first();
        const resumenFila = panelFila.locator("summary");
        await expect(resumenFila).toBeVisible();
        expect((await resumenFila.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        await resumenFila.click();
        for (const etiqueta of caso.detalle) {
          await expect(panelFila).toContainText(etiqueta);
        }
      }
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await page.unroute("**/api/v1/contabilidad/estado-resultados*").catch(() => undefined);
    await app.close().catch(() => undefined);
    appAdmin = null;
    paginaActual = null;
  }
});
