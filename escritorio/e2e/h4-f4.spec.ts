import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Locator, type Page } from "playwright";
import { spawnSync } from "node:child_process";
import { createHmac } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const ESCRITORIO = path.resolve(__dirname, "..");
const REPO = path.resolve(ESCRITORIO, "..");
const SERVIDOR = process.env.AUDITORIA_E2E_SERVIDOR || "http://127.0.0.1:8080";
const PYTHON =
  process.env.AUDITORIA_PYTHON ||
  (process.platform === "win32"
    ? path.join(REPO, ".venv", "Scripts", "python.exe")
    : path.join(REPO, ".venv", "bin", "python"));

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

let datos: DatosPrueba;
let perfilTemporal: string;

function python(orden: string, args: string[]): any {
  const resultado = spawnSync(PYTHON, [path.join(ESCRITORIO, "e2e", "preparar.py"), orden, ...args], {
    cwd: REPO,
    encoding: "utf8",
    env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
  });
  if (resultado.error) throw new Error(`No se pudo ejecutar Python: ${resultado.error.message}`);
  if (resultado.status !== 0) {
    throw new Error(`preparar.py ${orden} falló (${resultado.status}): ${resultado.stderr || resultado.stdout}`);
  }
  const lineas = (resultado.stdout || "").trim().split(/\r?\n/).filter(Boolean);
  return JSON.parse(lineas[lineas.length - 1] || "{}");
}

async function entrar(page: Page, email: string): Promise<void> {
  await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
  const campoServidor = page.getByLabel("Servidor");
  if (!(await campoServidor.isVisible())) await page.locator("summary", { hasText: "Soporte técnico" }).click();
  await campoServidor.fill(SERVIDOR);
  await page.getByLabel("Correo de tu cuenta base").fill(email);
  await page.getByLabel("Contraseña").fill(datos.password);
  await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(email)));
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.locator("h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
}

async function abrirApp(nombrePerfil: string): Promise<{ app: ElectronApplication; page: Page }> {
  const perfil = path.join(perfilTemporal, nombrePerfil);
  fs.mkdirSync(perfil, { recursive: true });
  const app = await electron.launch({
    args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
    timeout: 60_000,
  });
  await app.evaluate(({ session }, destino) => {
    (globalThis as any).__descargas = [];
    session.defaultSession.on("will-download", (_evento: any, item: any) => {
      const ruta = `${destino}/dl-${item.getFilename()}`;
      (globalThis as any).__descargas.push(ruta);
      item.setSavePath(ruta);
    });
  }, perfilTemporal);
  const page = await app.firstWindow({ timeout: 30_000 });
  return { app, page };
}

async function descargarAlHacer(
  page: Page,
  parteUrl: string,
  accion: () => Promise<void>,
): Promise<{ nombre: string; archivo: string; tamano: number }> {
  const [respuesta] = await Promise.all([
    page.waitForResponse((r) => r.url().includes(parteUrl) && r.status() === 200, { timeout: 20_000 }),
    accion(),
  ]);
  const disposicion = respuesta.headers()["content-disposition"] || "";
  const nombre = /filename="?([^";]+)"?/i.exec(disposicion)?.[1] || "";
  // El navegador de Electron avisa la respuesta; el archivo lo guarda el
  // manejador will-download que la prueba instala sobre la sesión.
  for (let intento = 0; intento < 100; intento += 1) {
    const archivo = path.join(perfilTemporal, `dl-${nombre}`);
    if (fs.existsSync(archivo)) {
      const bytes = fs.readFileSync(archivo);
      if (bytes.length > 0) return { nombre, archivo, tamano: bytes.length };
    }
    await page.waitForTimeout(50);
  }
  const vistos = await page.evaluate(() => (window as any).__descargas || []);
  const textos = await page.evaluate(() => Array.from(document.querySelectorAll(".aviso, .hoja-barra-estado, .hoja-cargando")).map((e) => e.textContent));
  throw new Error(`No se guardó el archivo ${nombre}; respuesta ${respuesta.status()} vistos=${JSON.stringify(vistos)} textos=${JSON.stringify(textos)}`);
}

async function copiarTextoDeCampo(
  campo: Locator,
  texto: string,
  leerPortapapeles: () => Promise<string>,
): Promise<void> {
  await campo.fill(texto);
  await campo.press("Control+A");
  await campo.press("Control+C");
  await expect.poll(leerPortapapeles, { timeout: 5_000 }).toBe(texto);
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  const salud = await fetch(`${SERVIDOR}/salud`).catch(() => null);
  if (!salud || !salud.ok) throw new Error(`La API no responde en ${SERVIDOR}. Levanta los servicios locales antes de las E2E.`);
  if (!fs.existsSync(PYTHON)) throw new Error(`No se encontró el Python del proyecto en ${PYTHON}.`);
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "auditoria-h4f4-e2e-"));
  const rfc = rfcUnico();
  datos = python("preparar", [
    "--rfc", rfc,
    "--nombre", `Prueba E2E H4-F4 ${rfc}`,
    "--fixture", path.join(perfilTemporal, "pue_h4f4.xml"),
    "--roles-extra", "fiscalista,auditor",
  ]);
});

test.afterAll(async () => {
  try {
    if (datos?.rfc) python("limpiar", ["--rfc", datos.rfc]);
  } catch (error) {
    console.error(`No se pudo limpiar la empresa E2E ${datos?.rfc}: ${String(error)}`);
  }
  if (perfilTemporal) fs.rmSync(perfilTemporal, { recursive: true, force: true });
});

test("H4-F4 administrador: descarga .xlsx de Facturas y Monitoreo y copia hoja con registro", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin");
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.administrador);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator("nav.nav button.nav-item", { hasText: "Cargar archivo" }).click();
    await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
    await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();
    await expect(page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click")).toHaveCount(1, { timeout: 20_000 });
    python("ajustar-factura", [
      "--rfc", datos.rfc,
      "--uuid", datos.fixture.uuid,
      "--emisor", "=1+1",
      "--total", "-150.00",
    ]);
    python("sembrar-hoja", ["--rfc", datos.rfc, "--base-uuid", datos.fixture.uuid, "--cantidad", "18"]);
    await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });

    const filtros = page.locator("section.facturas-panel .facturas-filtros");
    await filtros.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtros.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    const botonExcel = page.locator("section.facturas-panel").getByRole("button", { name: "Descargar Excel", exact: true });
    await expect(botonExcel).toBeEnabled();
    const descargaFacturas = await descargarAlHacer(page, "/api/v1/facturas/exportacion", async () => {
      await botonExcel.click();
    });
    expect(descargaFacturas.nombre).toBe(`facturas_${datos.fixture.anio}-${String(datos.fixture.mes).padStart(2, "0")}.xlsx`);
    expect(descargaFacturas.tamano).toBeGreaterThan(1000);
    await expect(page.locator("section.facturas-panel .aviso-info").filter({ hasText: descargaFacturas.nombre })).toBeVisible({ timeout: 10_000 });

    const copiar = page.locator("section.facturas-panel").getByRole("button", { name: "Copiar hoja", exact: true });
    await copiar.click();
    await expect(page.locator("section.facturas-panel .hoja-barra-estado")).toContainText("Hoja copiada: 1 fila(s) × 21 columna(s)");

    await page.locator("nav.nav button.nav-item", { hasText: "Monitoreo por etapa" }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
    const etapasExcel = page.locator(".monitoreo-vista").getByRole("button", { name: "Descargar Excel", exact: true }).first();
    await expect(etapasExcel).toBeEnabled();
    const descargaEtapas = await descargarAlHacer(page, "/api/v1/paneles/monitoreo/etapas/exportacion", async () => {
      await etapasExcel.click();
    });
    expect(descargaEtapas.nombre).toBe("monitoreo_etapas_todos.xlsx");
    await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
    const hojaCfdi = page.locator(".monitoreo-vista table.hoja-calculo");
    await expect(hojaCfdi.locator("tbody tr.fila-click")).toHaveCount(19, { timeout: 20_000 });
    await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    const cfdiFiltros = page.locator(".monitoreo-vista .facturas-filtros");
    await cfdiFiltros.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await cfdiFiltros.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(hojaCfdi.locator("tbody tr.fila-click")).toHaveCount(1, { timeout: 20_000 });
    await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    const cfdiExcel = page.locator(".monitoreo-vista").getByRole("button", { name: "Descargar Excel", exact: true });
    const descargaCfdi = await descargarAlHacer(page, "/api/v1/paneles/monitoreo/cfdi/exportacion", async () => {
      await cfdiExcel.click();
    });
    expect(descargaCfdi.nombre).toBe(`monitoreo_cfdi_${datos.fixture.anio}-${String(datos.fixture.mes).padStart(2, "0")}.xlsx`);
    expect(descargaCfdi.tamano).toBeGreaterThan(1000);
    await expect(page.locator(".monitoreo-vista .aviso-info").filter({ hasText: descargaCfdi.nombre })).toBeVisible({ timeout: 10_000 });
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
  }
});

test("H4-F4 F4-1 administrador: Ctrl+A/C fuera, menú, arrastre, celda y filtro", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-f41");
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.administrador);
    await page.setViewportSize({ width: 1440, height: 900 });
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
    const copias: number[] = [];
    page.on("response", (respuesta) => {
      if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
    });
    const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
    const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
    const estadoHoja = page.locator("section.facturas-panel .hoja-barra-estado");

    // F4-1: Ctrl+A/C con el foco fuera de la hoja.
    await page.locator(".principal header h1").click();
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await escribirPortapapeles("SENTINELA");
    await page.keyboard.press("Control+A");
    await page.keyboard.press("Control+C");
    await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(1);
    const copiaSeleccion = await leerPortapapeles();
    expect(copiaSeleccion).toContain("'=1+1");
    expect(copias).toEqual([201]);

    // Menú Copiar con la selección sobre la hoja.
    await escribirPortapapeles("SENTINELA");
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.copy());
    await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(2);
    expect(await leerPortapapeles()).toContain("'=1+1");
    expect(copias).toEqual([201, 201]);

    // Arrastre que empieza fuera de la hoja y termina dentro.
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
    const filtrosF41 = page.locator("section.facturas-panel .facturas-filtros");
    await filtrosF41.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtrosF41.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    await page.locator("section.facturas-panel .hoja-bloque").first().scrollIntoViewIfNeeded();
    await page.waitForTimeout(450);
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    const celdaDrag = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
    const cabeceraHoja = await page.locator(".principal header h1").boundingBox();
    const celdaDestino = await celdaDrag.boundingBox();
    expect(cabeceraHoja).not.toBeNull();
    expect(celdaDestino).not.toBeNull();
    await page.mouse.move(cabeceraHoja!.x + 2, cabeceraHoja!.y + cabeceraHoja!.height / 2);
    await page.mouse.down();
    await page.mouse.move(celdaDestino!.x + celdaDestino!.width / 2, celdaDestino!.y + celdaDestino!.height / 2, { steps: 8 });
    await page.mouse.up();
    await escribirPortapapeles("SENTINELA");
    await page.keyboard.press("Control+C");
    await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(3);
    expect(await leerPortapapeles()).toContain("'=1+1");
    expect(copias).toEqual([201, 201, 201]);

    // Una celda copiada con Ctrl+C también registra y neutraliza.
    const celdaEmisor = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
    await celdaEmisor.click();
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 10_000 });
    await expect(page.locator(".drawer")).toBeFocused({ timeout: 5_000 });
    await page.keyboard.press("Escape");
    await expect(page.locator(".drawer")).toHaveCount(0);
    await expect(page.locator("section.facturas-panel .hoja-envoltura")).toBeFocused();
    await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "C1");
    await escribirPortapapeles("SENTINELA");
    await page.keyboard.press("Control+C");
    await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(4);
    expect(await leerPortapapeles()).toBe("'=1+1");
    expect(copias).toEqual([201, 201, 201, 201]);

    // Si falla el registro de una celda, el portapapeles no cambia.
    await page.route("**/api/v1/exportaciones/copia-hoja", (ruta) =>
      ruta.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Fallo simulado de bitácora" }) }),
    );
    await escribirPortapapeles("SENTINELA-FALLO");
    await page.keyboard.press("Control+C");
    await expect(estadoHoja).toContainText("No se pudo registrar la copia en la bitácora", { timeout: 10_000 });
    expect(await leerPortapapeles()).toBe("SENTINELA-FALLO");
    await page.unroute("**/api/v1/exportaciones/copia-hoja");

    // Copiar texto dentro de un campo de filtro sigue funcionando y no registra hoja.
    const antesFiltro = copias.length;
    const filtroHoja = page.locator("section.facturas-panel input.hoja-filtro-control").first();
    await escribirPortapapeles("SENTINELA-FILTRO");
    await filtroHoja.fill("COPIA-FILTRO");
    await filtroHoja.press("Control+A");
    await filtroHoja.press("Control+C");
    await expect.poll(leerPortapapeles, { timeout: 5_000 }).toBe("COPIA-FILTRO");
    expect(copias.length).toBe(antesFiltro);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
  }
});

test("H4-F4 F4-2: «Copiar hoja» y celda neutralizan fórmulas y conservan negativos", async () => {
  const { app, page } = await abrirApp("admin-f42");
  try {
    await entrar(page, datos.usuarios.administrador);
    await page.setViewportSize({ width: 1440, height: 900 });
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
    const filtros = page.locator("section.facturas-panel .facturas-filtros");
    await filtros.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtros.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    const copias: number[] = [];
    page.on("response", (respuesta) => {
      if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
    });
    const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
    const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
    const copiar = page.locator("section.facturas-panel").getByRole("button", { name: "Copiar hoja", exact: true });
    await escribirPortapapeles("SENTINELA");
    await copiar.click();
    await expect(page.locator("section.facturas-panel .hoja-barra-estado")).toContainText("Hoja copiada: 1 fila(s) × 21 columna(s)");
    await expect.poll(() => copias.length, { timeout: 10_000 }).toBe(1);
    expect(copias).toEqual([201]);
    const tsv = (await leerPortapapeles()).split(/\r?\n/);
    const encabezados = tsv[0].split("\t");
    const celdas = tsv[1].split("\t");
    expect(celdas[encabezados.indexOf("Emisor / Proveedor")], "texto con = sale neutralizado en «Copiar hoja»").toBe("'=1+1");
    expect(celdas[encabezados.indexOf("Total")], "importe negativo sigue numérico en «Copiar hoja»").toBe("-150.00");

    const celdaEmisor = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
    await celdaEmisor.click();
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 10_000 });
    await expect(page.locator(".drawer")).toBeFocused({ timeout: 5_000 });
    await page.keyboard.press("Escape");
    await expect(page.locator(".drawer")).toHaveCount(0);
    await expect(page.locator("section.facturas-panel .hoja-envoltura")).toBeFocused();
    await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "C1");
    await escribirPortapapeles("SENTINELA");
    await page.keyboard.press("Control+C");
    await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(2);
    expect(await leerPortapapeles()).toBe("'=1+1");
    expect(copias).toEqual([201, 201]);
  } finally {
    await app.close().catch(() => undefined);
  }
});

test("H4-F4 capturista: Copiar hoja y Excel deshabilitados en Facturas y Monitoreo", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("capturista");
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.capturista);
    await page.setViewportSize({ width: 1440, height: 900 });
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
    await expect(page.locator("section.facturas-panel").getByRole("button", { name: "Descargar Excel", exact: true })).toBeDisabled();
    const copiar = page.locator("section.facturas-panel").getByRole("button", { name: "Copiar hoja", exact: true });
    await expect(copiar).toBeDisabled();
    const copias: number[] = [];
    page.on("response", (respuesta) => {
      if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
    });
    const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
    const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
    const estadoHoja = page.locator("section.facturas-panel .hoja-barra-estado");

    // F4-1: con el foco fuera de la hoja, Ctrl+A y Ctrl+C no sacan datos.
    await page.locator(".principal header h1").click();
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await escribirPortapapeles("SENTINELA");
    await page.keyboard.press("Control+A");
    await page.keyboard.press("Control+C");
    await expect(estadoHoja).toContainText("Tu rol no puede copiar datos de la hoja.");
    expect(await leerPortapapeles()).toBe("SENTINELA");

    // Menú Copiar con la selección sobre la hoja.
    await escribirPortapapeles("SENTINELA-MENU");
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.copy());
    await page.waitForTimeout(300);
    expect(await leerPortapapeles()).toBe("SENTINELA-MENU");

    // Arrastrar desde fuera de la hoja hasta dentro de una celda.
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
    const filtrosCapt = page.locator("section.facturas-panel .facturas-filtros");
    await filtrosCapt.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtrosCapt.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    await page.locator("section.facturas-panel .hoja-bloque").first().scrollIntoViewIfNeeded();
    await page.waitForTimeout(450);
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    const celdaArrastre = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
    const cabeceraHoja = await page.locator(".principal header h1").boundingBox();
    const celdaDestino = await celdaArrastre.boundingBox();
    expect(cabeceraHoja).not.toBeNull();
    expect(celdaDestino).not.toBeNull();
    await page.mouse.move(cabeceraHoja!.x + 2, cabeceraHoja!.y + cabeceraHoja!.height / 2);
    await page.mouse.down();
    await page.mouse.move(celdaDestino!.x + celdaDestino!.width / 2, celdaDestino!.y + celdaDestino!.height / 2, { steps: 10 });
    await page.mouse.up();
    await escribirPortapapeles("SENTINELA-ARRASTRE");
    await page.keyboard.press("Control+C");
    await expect(estadoHoja).toContainText("Tu rol no puede copiar datos de la hoja.");
    const trasArrastre = await leerPortapapeles();
    expect(trasArrastre).not.toContain("EMISOR HOJA");
    expect(trasArrastre).not.toContain("=1+1");
    expect(trasArrastre).toBe("SENTINELA-ARRASTRE");

    // Ctrl+C con una celda seleccionada.
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
    const celdaEmisor = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
    await celdaEmisor.click();
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 10_000 });
    await expect(page.locator(".drawer")).toBeFocused({ timeout: 5_000 });
    await page.keyboard.press("Escape");
    await expect(page.locator(".drawer")).toHaveCount(0);
    await expect(page.locator("section.facturas-panel .hoja-envoltura")).toBeFocused();
    await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "C1");
    await escribirPortapapeles("SENTINELA-CELDA");
    await page.keyboard.press("Control+C");
    await expect(estadoHoja).toContainText("Tu rol no puede copiar datos de la hoja.");
    expect(await leerPortapapeles()).toBe("SENTINELA-CELDA");

    // Copiar texto dentro de un campo de filtro sí funciona para el capturista.
    const filtroHoja = page.locator("section.facturas-panel input.hoja-filtro-control").first();
    await filtroHoja.fill("COPIA-CAPTURISTA");
    await filtroHoja.press("Control+A");
    await filtroHoja.press("Control+C");
    await expect.poll(leerPortapapeles, { timeout: 5_000 }).toBe("COPIA-CAPTURISTA");
    expect(copias).toEqual([]);
    await filtroHoja.fill("");
    await page.locator("section.facturas-panel .hoja-envoltura").focus();
    await page.keyboard.press("Control+C");
    await expect(estadoHoja).toContainText("Tu rol no puede copiar datos de la hoja.");
    await page.locator("nav.nav button.nav-item", { hasText: "Monitoreo por etapa" }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
    await expect(page.locator(".monitoreo-vista").getByRole("button", { name: "Descargar Excel", exact: true }).first()).toBeDisabled();
    await expect(page.locator(".monitoreo-vista").getByRole("button", { name: "Copiar hoja", exact: true }).first()).toBeDisabled();
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
  }
});

test("H4-F4 F4-1 fiscalista y auditor: Ctrl+A/C, celda y filtro registran cada copia", async () => {
  for (const rol of ["fiscalista", "auditor"] as const) {
    const erroresPagina: string[] = [];
    const { app, page } = await abrirApp(rol);
    page.on("pageerror", (error) => erroresPagina.push(String(error)));
    try {
      await entrar(page, datos.usuarios[rol]);
      await page.setViewportSize({ width: 1440, height: 900 });
      const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
      const copias: number[] = [];
      page.on("response", (respuesta) => {
        if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
      });
      const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
      const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
      await page.locator(".principal header h1").click();
      await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
      await escribirPortapapeles("SENTINELA");
      await page.keyboard.press("Control+A");
      await page.keyboard.press("Control+C");
      await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(1);
      expect(copias).toEqual([201]);
      expect(await leerPortapapeles()).toContain("'=1+1");

      await page.evaluate(() => window.getSelection()?.removeAllRanges());
      const filtrosRol = page.locator("section.facturas-panel .facturas-filtros");
      await filtrosRol.getByLabel("Mes").selectOption(String(datos.fixture.mes));
      await filtrosRol.getByLabel("Año").fill(String(datos.fixture.anio));
      await expect(filas).toHaveCount(1, { timeout: 20_000 });
      const celdaEmisor = page.locator("section.facturas-panel td[data-celda]").filter({ hasText: "=1+1" }).first();
      await celdaEmisor.click();
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 10_000 });
      await expect(page.locator(".drawer")).toBeFocused({ timeout: 5_000 });
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
      await expect(page.locator("section.facturas-panel .hoja-envoltura")).toBeFocused();
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "C1");
      await escribirPortapapeles("SENTINELA-CELDA");
      await page.keyboard.press("Control+C");
      await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(2);
      expect(copias).toEqual([201, 201]);
      expect(await leerPortapapeles()).toBe("'=1+1");

      const filtroHoja = page.locator("section.facturas-panel input.hoja-filtro-control").first();
      await filtroHoja.fill(`COPIA-${rol}`);
      await filtroHoja.press("Control+A");
      await filtroHoja.press("Control+C");
      await expect.poll(leerPortapapeles, { timeout: 5_000 }).toBe(`COPIA-${rol}`);
      expect(copias).toEqual([201, 201]);
      await filtroHoja.fill("");
      expect(erroresPagina, `sin errores no capturados como ${rol}`).toEqual([]);
    } finally {
      await app.close().catch(() => undefined);
    }
  }
});

test("H4-F4 F4-1b roles autorizados: foco en lista o casilla registra, neutraliza y no copia si falla la bitácora", async () => {
  for (const rol of ["administrador", "fiscalista", "auditor"] as const) {
    const erroresPagina: string[] = [];
    const { app, page } = await abrirApp(`f41b-${rol}`);
    page.on("pageerror", (error) => erroresPagina.push(String(error)));
    try {
      await entrar(page, datos.usuarios[rol]);
      await page.setViewportSize({ width: 1440, height: 900 });
      const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
      const copias: number[] = [];
      page.on("response", (respuesta) => {
        if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
      });
      const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
      const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
      const copiarConFoco = async (objetivo: Locator, etiqueta: string) => {
        await objetivo.focus();
        await expect(objetivo, `${rol}: foco en ${etiqueta}`).toBeFocused();
        await escribirPortapapeles("SENTINELA");
        const antes = copias.length;
        await page.keyboard.press("Control+A");
        await page.keyboard.press("Control+C");
        await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(antes + 1);
        expect(copias[copias.length - 1], `${rol}: ${etiqueta} registra 201`).toBe(201);
        const portapapeles = await leerPortapapeles();
        expect(portapapeles, `${rol}: ${etiqueta} neutraliza =1+1`).toContain("'=1+1");
        expect(portapapeles, `${rol}: ${etiqueta} no deja la fórmula activa`).not.toContain("\n=1+1");
      };

      const filtrosFacturas = page.locator("section.facturas-panel .facturas-filtros");
      const selMes = filtrosFacturas.getByLabel("Mes");
      const selFiltroHoja = page.locator("section.facturas-panel tr.hoja-filtros select").first();
      const casilla = filtrosFacturas.locator('input[type="checkbox"]').first();
      const estadoFacturas = page.locator("section.facturas-panel .hoja-barra-estado");
      await selMes.selectOption(String(datos.fixture.mes));
      await expect(filas).toHaveCount(1, { timeout: 20_000 });

      await copiarConFoco(selMes, "lista Mes de Facturas");
      await copiarConFoco(selFiltroHoja, "lista de filtros de la hoja");
      await copiarConFoco(casilla, "casilla de filtros de Facturas");
      expect(copias).toEqual([201, 201, 201]);

      // Si falla la bitácora con el foco en una lista o casilla, el portapapeles no cambia.
      await page.route("**/api/v1/exportaciones/copia-hoja", (ruta) =>
        ruta.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Fallo simulado de bitácora" }) }),
      );
      for (const [objetivo, etiqueta] of [
        [selFiltroHoja, "lista de filtros"],
        [casilla, "casilla"],
      ] as const) {
        await objetivo.focus();
        await expect(objetivo).toBeFocused();
        await escribirPortapapeles(`SENTINELA-FALLO-${etiqueta}`);
        const antes = copias.length;
        await page.keyboard.press("Control+A");
        await page.keyboard.press("Control+C");
        await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(antes + 1);
        expect(copias[copias.length - 1]).toBe(500);
        await expect(estadoFacturas).toContainText("No se pudo registrar la copia en la bitácora", { timeout: 10_000 });
        expect(await leerPortapapeles()).toBe(`SENTINELA-FALLO-${etiqueta}`);
      }
      await page.unroute("**/api/v1/exportaciones/copia-hoja");

      // Copiar texto escrito en Buscar, Año y el filtro de texto sigue funcionando sin registro.
      const totalTrasFallos = copias.length;
      await copiarTextoDeCampo(
        filtrosFacturas.getByLabel("Buscar facturas por emisor, cliente, RFC o UUID"),
        `COPIA-BUSCAR-${rol}`,
        leerPortapapeles,
      );
      expect(copias.length).toBe(totalTrasFallos);
      await copiarTextoDeCampo(
        filtrosFacturas.getByLabel("Año"),
        String(datos.fixture.anio),
        leerPortapapeles,
      );
      expect(copias.length).toBe(totalTrasFallos);
      const filtroTexto = page.locator("section.facturas-panel input.hoja-filtro-control").first();
      await copiarTextoDeCampo(filtroTexto, `COPIA-FILTRO-${rol}`, leerPortapapeles);
      expect(copias.length).toBe(totalTrasFallos);
      await filtroTexto.fill("");
      await expect(filas).toHaveCount(1, { timeout: 20_000 });

      // O-18: arrastrar la selección que toca la hoja se cancela.
      await selFiltroHoja.focus();
      await page.keyboard.press("Control+A");
      const arrastreCancelado = await page.evaluate(() => {
        const celda = document.querySelector("section.facturas-panel td[data-celda]") as HTMLElement | null;
        if (!celda) return false;
        const evento = new DragEvent("dragstart", { bubbles: true, cancelable: true });
        celda.dispatchEvent(evento);
        return evento.defaultPrevented;
      });
      expect(arrastreCancelado, `${rol}: dragstart de selección de la hoja se cancela`).toBe(true);

      // Lo mismo en Monitoreo (pestaña CFDI en etapa).
      await page.locator("nav.nav button.nav-item", { hasText: "Monitoreo por etapa" }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
      await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
      const filasMon = page.locator(".monitoreo-vista table.hoja-calculo tbody tr.fila-click");
      await expect(filasMon).toHaveCount(19, { timeout: 20_000 });
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      const filtrosMon = page.locator(".monitoreo-vista .facturas-filtros");
      const selMesMon = filtrosMon.getByLabel("Mes");
      const selFiltroMon = page.locator(".monitoreo-vista tr.hoja-filtros select").first();
      const casillaMon = filtrosMon.locator('input[type="checkbox"]').first();
      const estadoMon = page.locator(".monitoreo-vista .hoja-barra-estado").first();
      await selMesMon.selectOption(String(datos.fixture.mes));
      await filtrosMon.getByLabel("Año").fill(String(datos.fixture.anio));
      await expect(filasMon).toHaveCount(1, { timeout: 20_000 });
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });

      const antesMon = copias.length;
      await copiarConFoco(selMesMon, "lista Mes de Monitoreo");
      await copiarConFoco(selFiltroMon, "lista de filtros de la hoja de Monitoreo");
      await copiarConFoco(casillaMon, "casilla de Monitoreo");
      expect(copias.slice(antesMon)).toEqual([201, 201, 201]);

      await page.route("**/api/v1/exportaciones/copia-hoja", (ruta) =>
        ruta.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Fallo simulado de bitácora" }) }),
      );
      await selMesMon.focus();
      await expect(selMesMon).toBeFocused();
      await escribirPortapapeles("SENTINELA-MON-FALLO");
      const antesFalloMon = copias.length;
      await page.keyboard.press("Control+A");
      await page.keyboard.press("Control+C");
      await expect.poll(() => copias.length, { timeout: 5_000 }).toBe(antesFalloMon + 1);
      expect(copias[copias.length - 1]).toBe(500);
      await expect(estadoMon).toContainText("No se pudo registrar la copia en la bitácora", { timeout: 10_000 });
      expect(await leerPortapapeles()).toBe("SENTINELA-MON-FALLO");
      await page.unroute("**/api/v1/exportaciones/copia-hoja");

      const totalTrasFallosMon = copias.length;
      await copiarTextoDeCampo(
        filtrosMon.getByLabel("Buscar CFDI por emisor, RFC o UUID"),
        `COPIA-MON-BUSCAR-${rol}`,
        leerPortapapeles,
      );
      expect(copias.length).toBe(totalTrasFallosMon);
      await copiarTextoDeCampo(
        filtrosMon.getByLabel("Año"),
        String(datos.fixture.anio),
        leerPortapapeles,
      );
      expect(copias.length).toBe(totalTrasFallosMon);
      const filtroTextoMon = page.locator(".monitoreo-vista input.hoja-filtro-control").first();
      await copiarTextoDeCampo(filtroTextoMon, `COPIA-MON-FILTRO-${rol}`, leerPortapapeles);
      expect(copias.length).toBe(totalTrasFallosMon);
      await filtroTextoMon.fill("");
      await expect(filasMon).toHaveCount(1, { timeout: 20_000 });
      expect(erroresPagina, `sin errores no capturados como ${rol}`).toEqual([]);
    } finally {
      await app.close().catch(() => undefined);
    }
  }
});

test("H4-F4 F4-1b capturista: foco en lista o casilla avisa y no copia; los campos de texto sí copian", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("capturista-f41b");
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.capturista);
    await page.setViewportSize({ width: 1440, height: 900 });
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
    const copias: number[] = [];
    page.on("response", (respuesta) => {
      if (respuesta.url().includes("/api/v1/exportaciones/copia-hoja")) copias.push(respuesta.status());
    });
    const escribirPortapapeles = (texto: string) => app.evaluate(({ clipboard }, valor) => clipboard.writeText(valor), texto);
    const leerPortapapeles = () => app.evaluate(({ clipboard }) => clipboard.readText());
    const intentarCopia = async (objetivo: Locator, etiqueta: string, estado: Locator) => {
      await objetivo.focus();
      await expect(objetivo, `capturista: foco en ${etiqueta}`).toBeFocused();
      await escribirPortapapeles("SENTINELA");
      await page.keyboard.press("Control+A");
      await page.keyboard.press("Control+C");
      await expect(estado, `capturista: aviso con foco en ${etiqueta}`).toContainText(
        "Tu rol no puede copiar datos de la hoja.",
        { timeout: 5_000 },
      );
      expect(await leerPortapapeles(), `capturista: portapapeles intacto con foco en ${etiqueta}`).toBe("SENTINELA");
    };

    const filtrosFacturas = page.locator("section.facturas-panel .facturas-filtros");
    const selMes = filtrosFacturas.getByLabel("Mes");
    const selFiltroHoja = page.locator("section.facturas-panel tr.hoja-filtros select").first();
    const casilla = filtrosFacturas.locator('input[type="checkbox"]').first();
    const estadoFacturas = page.locator("section.facturas-panel .hoja-barra-estado");
    await selMes.selectOption(String(datos.fixture.mes));
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    await intentarCopia(selMes, "lista Mes de Facturas", estadoFacturas);
    await intentarCopia(selFiltroHoja, "lista de filtros de la hoja", estadoFacturas);
    await intentarCopia(casilla, "casilla de Facturas", estadoFacturas);
    expect(copias).toEqual([]);

    await copiarTextoDeCampo(
      filtrosFacturas.getByLabel("Buscar facturas por emisor, cliente, RFC o UUID"),
      "COPIA-CAPT-BUSCAR",
      leerPortapapeles,
    );
    await copiarTextoDeCampo(
      filtrosFacturas.getByLabel("Año"),
      String(datos.fixture.anio),
      leerPortapapeles,
    );
    const filtroTexto = page.locator("section.facturas-panel input.hoja-filtro-control").first();
    await copiarTextoDeCampo(filtroTexto, "COPIA-CAPT-FILTRO", leerPortapapeles);
    await filtroTexto.fill("");
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
    expect(copias).toEqual([]);

    await page.locator("nav.nav button.nav-item", { hasText: "Monitoreo por etapa" }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
    await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
    const filasMon = page.locator(".monitoreo-vista table.hoja-calculo tbody tr.fila-click");
    await expect(filasMon).toHaveCount(19, { timeout: 20_000 });
    await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    const filtrosMon = page.locator(".monitoreo-vista .facturas-filtros");
    const selMesMon = filtrosMon.getByLabel("Mes");
    const selFiltroMon = page.locator(".monitoreo-vista tr.hoja-filtros select").first();
    const casillaMon = filtrosMon.locator('input[type="checkbox"]').first();
    const estadoMon = page.locator(".monitoreo-vista .hoja-barra-estado").first();
    await selMesMon.selectOption(String(datos.fixture.mes));
    await filtrosMon.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(filasMon).toHaveCount(1, { timeout: 20_000 });
    await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    await intentarCopia(selMesMon, "lista Mes de Monitoreo", estadoMon);
    await intentarCopia(selFiltroMon, "lista de filtros de la hoja de Monitoreo", estadoMon);
    await intentarCopia(casillaMon, "casilla de Monitoreo", estadoMon);
    expect(copias).toEqual([]);

    await copiarTextoDeCampo(
      filtrosMon.getByLabel("Buscar CFDI por emisor, RFC o UUID"),
      "COPIA-CAPT-MON-BUSCAR",
      leerPortapapeles,
    );
    await copiarTextoDeCampo(
      filtrosMon.getByLabel("Año"),
      String(datos.fixture.anio),
      leerPortapapeles,
    );
    const filtroTextoMon = page.locator(".monitoreo-vista input.hoja-filtro-control").first();
    await copiarTextoDeCampo(filtroTextoMon, "COPIA-CAPT-MON-FILTRO", leerPortapapeles);
    await filtroTextoMon.fill("");
    await expect(filasMon).toHaveCount(1, { timeout: 20_000 });
    expect(copias).toEqual([]);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
  }
});
