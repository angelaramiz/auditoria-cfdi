import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Page } from "playwright";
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
const CONSERVAR = process.env.AUDITORIA_E2E_CONSERVAR === "1";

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
let paginaAdmin: Page | null = null;
let paginaActual: Page | null = null;

function python(orden: string, args: string[]): any {
  const resultado = spawnSync(PYTHON, [path.join(ESCRITORIO, "e2e", "preparar.py"), orden, ...args], {
    cwd: REPO,
    encoding: "utf8",
    env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
  });
  if (resultado.error) throw new Error(`No se pudo ejecutar Python (${PYTHON}): ${resultado.error.message}`);
  if (resultado.status !== 0) {
    throw new Error(`preparar.py ${orden} fallo (codigo ${resultado.status}): ${resultado.stderr || resultado.stdout}`);
  }
  const lineas = (resultado.stdout || "").trim().split(/\r?\n/).filter(Boolean);
  return JSON.parse(lineas[lineas.length - 1] || "{}");
}

function rfcUnico(): string {
  const hoy = new Date();
  const aa = String(hoy.getFullYear()).slice(-2);
  const mm = String(hoy.getMonth() + 1).padStart(2, "0");
  const dd = String(hoy.getDate()).padStart(2, "0");
  // El RFC moral del SAT es 3 letras + AAMMDD + 2 alfanumericos + 1 digito o A.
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
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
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
  await expect(page.locator("h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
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

async function irAFuenteDeVerdad(page: Page, anio: number, mes: number): Promise<void> {
  await irASeccion(page, "Facturas", "Bandeja de facturas");
  const panel = page.locator("details.fuente-verdad-periodo");
  if (!(await panel.evaluate((elemento) => (elemento as HTMLDetailsElement).open))) {
    await panel.locator(":scope > summary").click();
  }
  const filtros = page.locator("section.facturas-panel .facturas-filtros");
  await filtros.getByLabel("Mes").selectOption(String(mes));
  await filtros.getByLabel("Año").fill(String(anio));
  const periodo = `${String(mes).padStart(2, "0")}/${anio}`;
  await expect(panel.locator(".integrada-cuerpo").filter({ hasText: `Periodo ${periodo}` })).toBeVisible({ timeout: 20_000 });
}

async function abrirFacturaEnBandeja(page: Page): Promise<void> {
  const fila = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click").first();
  await expect(fila).toBeVisible({ timeout: 20_000 });
  await fila.click();
  await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".comprobaciones-verdad")).toBeVisible({ timeout: 20_000 });
}

async function cerrarDetalleFactura(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Cerrar detalle" }).click();
  await expect(page.locator(".drawer")).toHaveCount(0);
}

function tarjetaResumen(page: Page, etiqueta: string) {
  const panel = page.locator("details.fuente-verdad-periodo");
  return panel.locator(".resumen-factura > div").filter({ hasText: etiqueta }).locator("strong");
}

function tarjetaHecho(page: Page, clave: string) {
  return page.locator("article.hecho-verdad").filter({
    has: page.locator(".hecho-cabecera span.mono", { hasText: new RegExp(`^\\s*·\\s*${clave}\\s*$`) }),
  });
}

async function verificarPeriodo(page: Page): Promise<void> {
  const panel = page.locator("details.fuente-verdad-periodo");
  if (!(await panel.evaluate((elemento) => (elemento as HTMLDetailsElement).open))) {
    await panel.locator(":scope > summary").click();
  }
  await panel.getByRole("button", { name: "Verificar periodo" }).click();
  await expect(panel.locator(".aviso-info").filter({ hasText: "verificado contra las fuentes disponibles" })).toBeVisible({ timeout: 30_000 });
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  const salud = await fetch(`${SERVIDOR}/salud`).catch(() => null);
  if (!salud || !salud.ok) {
    throw new Error(
      `La API no responde en ${SERVIDOR}. Levanta el backend y el worker (docker compose up -d api worker) antes de correr las E2E.`,
    );
  }
  if (!fs.existsSync(PYTHON)) {
    throw new Error(`No se encontro el Python del proyecto en ${PYTHON}. Configura AUDITORIA_PYTHON.`);
  }
  const dist = path.join(ESCRITORIO, "dist-auditoria", "index.html");
  if (!fs.existsSync(dist)) {
    throw new Error("Falta escritorio/dist-auditoria/index.html. Corre npm run build antes de las E2E.");
  }
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "auditoria-e2e-"));
  const rfc = rfcUnico();
  const config = python("preparar", [
    "--rfc", rfc,
    "--nombre", `Prueba E2E ${rfc}`,
    "--fixture", path.join(perfilTemporal, "pue_e2e.xml"),
  ]);
  datos = config as DatosPrueba;
  console.log(`Empresa E2E ${datos.rfc}; CFDI ${datos.fixture.uuid}; periodo ${datos.fixture.mes}/${datos.fixture.anio}`);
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
  const archivo = path.join(carpeta, `${testInfo.title.replace(/[^a-z0-9]+/gi, "-").slice(0, 60)}.png`);
  await page.screenshot({ path: archivo, fullPage: true }).catch(() => undefined);
  await testInfo.attach("captura-fallo", { path: archivo, contentType: "image/png" }).catch(() => undefined);
  await appAdmin?.close().catch(() => undefined);
  appAdmin = null;
});

test("administrador: login, carga de CFDI, secciones, verdad, descarte y reapertura", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin");
  appAdmin = app;
  paginaAdmin = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));

  await test.step("login rechaza contrasena incorrecta y entra con la correcta", async () => {
    await llenarLogin(page, datos.usuarios.administrador, "contrasena-equivocada");
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.locator(".aviso-error")).toContainText(/incorrect/i);

    await page.getByLabel("Contraseña").fill(datos.password);
    await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(datos.usuarios.administrador)));
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
    await expect(page.locator(".lateral-pie .cuenta-tarjeta")).toContainText("administrador");
    const dialogoCuenta = await abrirCuenta(page);
    await expect(dialogoCuenta.locator(".empresa-chip")).toContainText(datos.rfc);
    await expect(dialogoCuenta.locator(".usuario-chip")).toContainText("administrador");
    await expect(dialogoCuenta.locator(".servidor-chip")).toContainText(SERVIDOR.replace(/^https?:\/\//, ""));
    await expect(dialogoCuenta.locator(".ota-boton")).toBeVisible();
    await dialogoCuenta.getByRole("button", { name: "Cerrar cuenta y sesión" }).click();
    await expect(page.getByRole("dialog", { name: "Cuenta y sesión" })).toHaveCount(0);
  });

  await test.step("el menu se organiza por grupos y se contrae o expande sin perder la seccion", async () => {
    await expect(page.locator("nav.nav .nav-grupo")).toHaveText(["Paneles", "Día a día", "Cierre mensual", "SAT", "Conexiones"]);
    await expect(page.getByRole("button", { name: "Facturas", exact: true })).toHaveAttribute("title", /Bandeja de facturas/);
    await expect(page.getByRole("button", { name: "Contabilidad", exact: true })).toHaveCount(0);

    await page.getByRole("button", { name: "Contraer menú" }).click();
    await expect(page.locator(".app")).toHaveClass(/menu-colapsado/);
    await expect(page.getByRole("button", { name: "Expandir menú" })).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator(".nav-item-texto").first()).toBeHidden();

    await expect(page.getByRole("button", { name: "Excepciones", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Fuente de verdad", exact: true })).toHaveCount(0);
    await irASeccion(page, "Facturas", "Bandeja de facturas");
    await expect(page.getByRole("button", { name: /^Excepciones por atender/ })).toBeVisible();
    await expect(page.locator("details.fuente-verdad-periodo > summary")).toContainText("Fuente de verdad del periodo");

    await page.getByRole("button", { name: "Expandir menú" }).click();
    await expect(page.locator(".app")).not.toHaveClass(/menu-colapsado/);
    await expect(page.locator(".nav-item-texto").first()).toBeVisible();
  });

  await test.step("la barra lateral llena el alto de la ventana y no deja franjas vacias abajo", async () => {
    const tamanoOriginal = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].getContentSize());
    try {
      // 680 es el alto mínimo que acepta la ventana (minHeight de BrowserWindow);
      // pedir 640 hacía que Windows la recortara y la espera nunca coincidía.
      for (const [ancho, alto] of [[1280, 820], [1120, 720], [1040, 680]] as const) {
        await app.evaluate(
          ({ BrowserWindow }, tamano) => {
            BrowserWindow.getAllWindows()[0].setContentSize(tamano[0], tamano[1]);
          },
          [ancho, alto] as [number, number],
        );
        await expect
          .poll(async () => page.evaluate((objetivo) => Math.abs(window.innerHeight - objetivo) <= 2, alto), { timeout: 5_000 })
          .toBe(true);
        const medidas = await page.evaluate(() => {
          const lateral = document.querySelector(".lateral")!.getBoundingClientRect();
          const barra = document.querySelector(".app")!.getBoundingClientRect();
          return {
            altoVista: window.innerHeight,
            altoDocumento: document.documentElement.scrollHeight,
            desplazamiento: window.scrollY,
            lateralArriba: Math.round(lateral.top),
            lateralAbajo: Math.round(lateral.bottom),
            barraAlto: Math.round(barra.height),
          };
        });
        expect(medidas.altoDocumento, `la ventana no debe desbordarse a ${ancho}x${alto}`).toBe(medidas.altoVista);
        expect(medidas.lateralArriba).toBe(0);
        expect(medidas.lateralAbajo).toBe(medidas.altoVista);
        expect(medidas.barraAlto).toBe(medidas.altoVista);
        expect(medidas.desplazamiento).toBe(0);

        const pie = await page.evaluate(() => {
          const lateral = document.querySelector(".lateral") as HTMLElement;
          lateral.scrollTop = lateral.scrollHeight;
          const tarjeta = document.querySelector(".lateral-pie .cuenta-tarjeta")!.getBoundingClientRect();
          const fondo = lateral.getBoundingClientRect();
          return {
            tarjetaAbajo: Math.round(tarjeta.bottom),
            fondoAbajo: Math.round(fondo.bottom),
            altoVista: window.innerHeight,
            altoDocumento: document.documentElement.scrollHeight,
          };
        });
        expect(pie.tarjetaAbajo, `el pie de la barra debe quedar accesible a ${ancho}x${alto}`).toBeLessThanOrEqual(pie.altoVista);
        expect(pie.fondoAbajo).toBe(pie.altoVista);
        expect(pie.altoDocumento).toBe(pie.altoVista);
        await page.evaluate(() => {
          (document.querySelector(".lateral") as HTMLElement).scrollTop = 0;
        });
      }
    } finally {
      await app.evaluate(
        ({ BrowserWindow }, tamano) => {
          BrowserWindow.getAllWindows()[0].setContentSize(tamano[0], tamano[1]);
        },
        tamanoOriginal as [number, number],
      );
    }
  });

  await test.step("las secciones de Auditoría abren con su título", async () => {
    await irASeccion(page, "Facturas", "Bandeja de facturas");
    await irASeccion(page, "Flujo en vivo", "Flujo en vivo");
    await irASeccion(page, "Monitoreo por etapa", "Monitoreo por etapa");
    await irASeccion(page, "Control manual", "Control manual");
    await irASeccion(page, "Análisis", "Análisis por empresa y periodo");
    await irASeccion(page, "SAT / PAC", "Módulo SAT / PAC");
    await irASeccion(page, "Libro de IVA", "Libro de IVA");
    await irASeccion(page, "Banco", "Conciliación bancaria");
    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    await irASeccion(page, "Puente", "Puente entre servicios");
  });

  await test.step("el puente de Auditoría muestra su par Contabilidad y genera tokens de enlace", async () => {
    await irASeccion(page, "Puente", "Puente entre servicios");
    await expect(page.locator(".principal")).toContainText("Su servicio par es Contabilidad CFDI");
    await page.getByLabel("Etiqueta").fill("Prueba E2E Auditoría");
    await page.getByRole("button", { name: "Generar token de enlace" }).click();
    await expect(page.locator(".token-enlace")).toBeVisible({ timeout: 15_000 });
    expect(((await page.locator(".token-enlace").textContent()) || "").trim().length).toBeGreaterThan(30);
    const filaToken = page.locator("tr", { hasText: "Prueba E2E Auditoría" });
    await expect(filaToken.locator(".chip")).toHaveText("Activa");
    await filaToken.getByRole("button", { name: "Revocar" }).click();
    await expect(filaToken.locator(".chip")).toHaveText("Revocada", { timeout: 15_000 });
  });

  await test.step("carga un XML, el worker lo procesa y la factura aparece en la bandeja", async () => {
    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
    await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
    await expect(tarjeta).toBeVisible({ timeout: 15_000 });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
    await expect(tarjeta).toContainText("1 factura(s)");
    await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
    const fila = page.locator("tr.fila-click").filter({ hasText: "NUBE DIGITAL SA DE CV" });
    await expect(fila).toBeVisible({ timeout: 20_000 });
    await fila.click();
    await expect(page.locator(".drawer")).toBeVisible();
    await expect(page.locator(".drawer")).toContainText(datos.fixture.uuid);
    const puertaG2 = page.locator(".drawer .puerta").filter({ hasText: "G2" });
    await expect(puertaG2).toContainText("Sin verificar");
    await expect(puertaG2).not.toHaveClass(/puerta-pasa/);
    await expect(puertaG2.locator(".chip")).not.toHaveClass(/chip-ok/);
    await page.getByRole("button", { name: "Cerrar detalle" }).click();
    await expect(page.locator(".drawer")).toHaveCount(0);
  });

  await test.step("el flujo en vivo muestra la factura, los nueve nodos y los responsables", async () => {
    await irASeccion(page, "Flujo en vivo", "Flujo en vivo");
    await expect(page.locator(".flujo-mapa-svg")).toBeVisible();
    await expect(page.locator(".flujo-nodo")).toHaveCount(9);
    const filaFlujo = page.locator(".flujo-factura-fila").filter({ hasText: "NUBE DIGITAL SA DE CV" });
    await expect(filaFlujo.first()).toBeVisible({ timeout: 25_000 });
    await expect(filaFlujo.first()).toContainText("Dictamen");

    await expect(page.locator(".flujo-resp-card")).toHaveCount(7);
    await expect(page.locator(".flujo-resp-card").filter({ hasText: "Logística / Almacén" })).toBeVisible();
    const tarjetaProveedor = page.locator(".flujo-resp-card.rol-proveedor");
    await expect(tarjetaProveedor).toContainText("Ejemplo");
    await expect(page.locator(".flujo-aviso-card").first()).toBeVisible({ timeout: 25_000 });
    await expect(page.locator(".flujo-aviso-card").first()).toContainText("[Auditoría CFDI]");

    await page.getByRole("button", { name: "Configurar correo" }).click();
    await expect(page.getByRole("heading", { name: "Correo saliente" })).toBeVisible();
    await expect(page.getByLabel("Proveedor de envío")).toHaveValue("smtp");
    await expect(page.getByLabel("Avisos por correo (paquete)")).toHaveValue("25");
    await page.getByLabel("Proveedor de envío").selectOption("resend");
    await expect(page.getByLabel("Clave API de Resend")).toBeVisible();
    await expect(page.getByLabel("Servidor SMTP")).toHaveCount(0);
    await page.getByLabel("Proveedor de envío").selectOption("smtp");
    await expect(page.getByLabel("Servidor SMTP")).toBeVisible();
    await page.getByRole("button", { name: "Cerrar", exact: true }).click();
    await expect(page.locator(".flujo-modal")).toHaveCount(0);

    await tarjetaProveedor.getByRole("button", { name: "Editar" }).click();
    await page.getByLabel("Correo de Proveedor").fill("proveedor@empresa-e2e.mx");
    await tarjetaProveedor.getByRole("button", { name: "Guardar" }).click();
    await expect(tarjetaProveedor.locator(".flujo-resp-correo")).toContainText("proveedor@empresa-e2e.mx", { timeout: 15_000 });
    await expect(tarjetaProveedor.locator(".flujo-resp-correo")).not.toContainText("Ejemplo");

    await filaFlujo.first().click();
    await expect(page.locator(".drawer")).toBeVisible();
    await expect(page.locator(".drawer")).toContainText(datos.fixture.uuid);
    await page.getByRole("button", { name: "Cerrar detalle" }).click();
    await expect(page.locator(".drawer")).toHaveCount(0);
  });

  await test.step("Excepciones está integrada en Facturas y permite abrir la factura o marcarla en revisión", async () => {
    await irASeccion(page, "Facturas", "Bandeja de facturas");
    await expect(page.locator("nav.nav").getByRole("button", { name: "Excepciones", exact: true })).toHaveCount(0);
    const panel = page.locator("section.excepciones-embebidas");
    const botonContador = panel.locator(".integrada-cabecera > button");
    await expect(botonContador).toHaveText(/Excepciones por atender \(\d+\)/);
    await expect(panel.locator(".solo-lectores")).toHaveText(/\d+ excepciones? abiertas?\./);
    await botonContador.click();
    await expect(panel.locator("article.excepcion-card").first()).toBeVisible({ timeout: 20_000 });
    const tarjeta = panel.locator("article.excepcion-card").filter({ hasText: "NUBE DIGITAL SA DE CV" }).first();
    await expect(tarjeta).toBeVisible();
    await tarjeta.getByLabel(/Nota para la excepción/).fill("Revisión de prueba E2E");
    const guardado = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/excepciones/") && respuesta.request().method() === "PATCH");
    await tarjeta.getByRole("button", { name: "En revisión", exact: true }).click();
    expect((await guardado).status()).toBe(200);
    await expect(panel.locator(".aviso-info").filter({ hasText: "Excepción actualizada." })).toBeVisible();
    const respuestaRevision = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/excepciones?") && respuesta.url().includes("estado=en_revision"));
    await panel.locator(".excepciones-filtros").getByRole("button", { name: "En revisión", exact: true }).click();
    await respuestaRevision;
    const tarjetaEnRevision = panel.locator("article.excepcion-card").filter({ hasText: "Revisión de prueba E2E" }).first();
    await expect(tarjetaEnRevision).toContainText(/en revision/i, { timeout: 20_000 });
    await expect(tarjetaEnRevision).toContainText("NUBE DIGITAL SA DE CV");
    await tarjetaEnRevision.getByRole("button", { name: /Abrir factura/ }).click();
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(".drawer")).toContainText(datos.fixture.uuid);
    await cerrarDetalleFactura(page);
    await botonContador.click();
    await expect(panel.locator("article.excepcion-card")).toHaveCount(0);
    await expect(botonContador).toContainText(/Excepciones por atender \(\d+\)/);
    const falloContador = (ruta: { request: () => { url: () => string }; fulfill: (args: any) => Promise<void>; continue: () => Promise<void> }) => {
      const url = ruta.request().url();
      if (url.includes("estado=abierto") && url.includes("limite=1")) {
        return ruta.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Fallo sintético del contador" }) });
      }
      return ruta.continue();
    };
    await page.route("**/api/v1/excepciones?**", falloContador);
    await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
    await expect(botonContador).toContainText("Excepciones: no se pudo consultar");
    await expect(botonContador).toHaveAccessibleName(/no se pudo consultar/);
    await expect(panel.locator(".solo-lectores")).toHaveText("No se pudo consultar el número de excepciones abiertas.");
    await page.unroute("**/api/v1/excepciones?**", falloContador);
    await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
    await expect(botonContador).toContainText(/Excepciones por atender \(\d+\)/);
  });

  await test.step("fuente de verdad integrada muestra el resumen del periodo y las comprobaciones del expediente", async () => {
    await irAFuenteDeVerdad(page, datos.fixture.anio, datos.fixture.mes);
    await expect(tarjetaResumen(page, "Facturas del mes")).toHaveText("1", { timeout: 20_000 });
    const chipParcial = page.locator(".fuente-verdad-periodo .fuente-verdad-chip").filter({ hasText: "Parcial 1" });
    await expect(chipParcial).toBeVisible({ timeout: 20_000 });
    const filasFacturas = page.locator("section.facturas-panel tbody tr.fila-click");
    await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });

    const urlFacturas = (url: string, texto: string) => {
      try {
        return url.includes("/api/v1/facturas?") && decodeURIComponent(url.replace(/\+/g, " ")).includes(texto);
      } catch {
        return false;
      }
    };
    // M-2: los conteos filtran la hoja por el mismo veredicto; con 0 lo dice la hoja.
    const respuestaParcial = page.waitForResponse((respuesta) => urlFacturas(respuesta.url(), "col_verdad=Parcial"));
    await chipParcial.click();
    await respuestaParcial;
    await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
    await expect(page.locator("section.facturas-panel .hoja-resumen-totales")).toContainText("de 1");
    const chipContradicciones = page.locator(".fuente-verdad-periodo .fuente-verdad-chip").filter({ hasText: "Con contradicciones 0" });
    await expect(chipContradicciones).toBeVisible();
    const respuestaContrad = page.waitForResponse((respuesta) => urlFacturas(respuesta.url(), "col_verdad=Con contradicciones"));
    await chipContradicciones.click();
    await respuestaContrad;
    await expect(filasFacturas).toHaveCount(0, { timeout: 20_000 });
    await expect(page.locator("section.facturas-panel tbody tr.hoja-vacia")).toContainText("No hay facturas con Fuente de verdad «Con contradicciones»");
    const respuestaParcialOtraVez = page.waitForResponse((respuesta) => urlFacturas(respuesta.url(), "col_verdad=Parcial"));
    await chipParcial.click();
    await respuestaParcialOtraVez;
    await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
    const respuestaSinVerdad = page.waitForResponse((respuesta) => {
      try {
        return respuesta.url().includes("/api/v1/facturas?") && !decodeURIComponent(respuesta.url().replace(/\+/g, " ")).includes("col_verdad=");
      } catch {
        return false;
      }
    });
    await chipParcial.click();
    await respuestaSinVerdad;
    await expect(page.getByLabel("Filtrar por Fuente de verdad")).toHaveValue("");
    await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });

    await abrirFacturaEnBandeja(page);
    await expect(page.getByRole("heading", { name: new RegExp(`Expediente\\s*${datos.fixture.uuid}`) })).toBeVisible({ timeout: 20_000 });
    const hechos = page.locator(".comprobaciones-verdad article.hecho-verdad");
    expect(await hechos.count()).toBeGreaterThanOrEqual(20);

    const total = tarjetaHecho(page, "total");
    await expect(total).toBeVisible();
    await expect(total).toContainText("Confirmado");
    await expect(total).toContainText("Total");

    const selloEmisor = tarjetaHecho(page, "sello_emisor");
    await expect(selloEmisor).toBeVisible();
    await expect(selloEmisor).toContainText("Sello digital del emisor");
    await expect(selloEmisor).toContainText("No verificable");

    const evidencia = total.locator("details.hecho-evidencia");
    await evidencia.locator("summary").click();
    await expect(evidencia.locator("pre")).toContainText('"fuente"');

    await page.locator(".comprobaciones-verdad").getByRole("button", { name: "Verificar factura" }).click();
    await expect(page.locator(".comprobaciones-verdad .aviso-info").filter({ hasText: "Expediente recalculado: Parcial" })).toBeVisible({ timeout: 30_000 });

    await cerrarDetalleFactura(page);
    await page.locator("details.fuentes-jerarquia summary").click();
    const panelFuentes = page.locator("details.fuente-verdad-periodo");
    await expect(panelFuentes).toContainText(/CFDI 4\.0 sí, timbre 1\.1 sí/);
    await expect(panelFuentes).toContainText("30001000000400002495");
    await expect(panelFuentes).toContainText("autoridades raíz del SAT: 18");

    await verificarPeriodo(page);
    await expect(tarjetaResumen(page, "Facturas del mes")).toHaveText("1");
    await expect(page.locator("details.fuente-verdad-periodo")).toContainText("mes completo");
  });

  await test.step("una copia local alterada se vuelve contradiccion del sistema y se descarta o reabre", async () => {
    python("alterar", ["--rfc", datos.rfc, "--uuid", datos.fixture.uuid]);
    await verificarPeriodo(page);
    await abrirFacturaEnBandeja(page);
    const veredicto = page.locator(".comprobaciones-veredicto");
    await expect(veredicto).toContainText("Con contradicciones", { timeout: 20_000 });

    const tarjetaIva = tarjetaHecho(page, "iva_libro");
    await expect(tarjetaIva).toHaveClass(/hecho-contradicho/, { timeout: 20_000 });
    await expect(tarjetaIva).toContainText("Sistema (copia local o registro derivado)");
    await expect(tarjetaIva).toContainText("Lo que dice la fuente de mayor autoridad");

    const motivo = tarjetaIva.getByLabel("Motivo para descartar iva_libro");
    const botonDescartar = tarjetaIva.getByRole("button", { name: "Descartar como falso positivo" });
    await motivo.fill("corto");
    await botonDescartar.click();
    await expect(page.locator(".comprobaciones-verdad .aviso-error").filter({ hasText: "al menos 10 caracteres" })).toBeVisible();

    await motivo.fill("Diferencia provocada por la prueba E2E en la copia local");
    await botonDescartar.click();
    await expect(page.locator(".comprobaciones-verdad .aviso-info").filter({ hasText: "Contradicción descartada con motivo" })).toBeVisible({ timeout: 20_000 });
    await expect(tarjetaIva).toHaveClass(/hecho-descartado/);
    await expect(tarjetaIva.locator(".hecho-descarte")).toContainText("Diferencia provocada por la prueba E2E en la copia local");
    await expect(tarjetaResumen(page, "Descartados (falsos positivos)")).toHaveText("1", { timeout: 20_000 });
    await expect(veredicto).toContainText("Con contradicciones");

    // El IVA trasladado de la copia local tambien quedo contradicho: se descarta para que la factura vuelva a parcial.
    const tarjetaIvaTrasladado = tarjetaHecho(page, "iva_trasladado");
    await expect(tarjetaIvaTrasladado).toHaveClass(/hecho-contradicho/);
    await tarjetaIvaTrasladado.getByLabel("Motivo para descartar iva_trasladado").fill("Mismo desfase de la copia local en la prueba E2E");
    await tarjetaIvaTrasladado.getByRole("button", { name: "Descartar como falso positivo" }).click();
    await expect(tarjetaIvaTrasladado).toHaveClass(/hecho-descartado/);
    await expect(tarjetaResumen(page, "Descartados (falsos positivos)")).toHaveText("2", { timeout: 20_000 });
    await expect(tarjetaResumen(page, "Contradicciones abiertas")).toHaveText("0", { timeout: 20_000 });
    await expect(veredicto).toContainText("Parcial", { timeout: 20_000 });
    await expect(veredicto).not.toContainText("Con contradicciones");

    await tarjetaIva.getByRole("button", { name: "Reabrir contradicción" }).click();
    await expect(page.locator(".comprobaciones-verdad .aviso-info").filter({ hasText: "Contradicción reabierta" })).toBeVisible({ timeout: 20_000 });
    await expect(tarjetaIva).toHaveClass(/hecho-contradicho/);
    await expect(tarjetaResumen(page, "Descartados (falsos positivos)")).toHaveText("1", { timeout: 20_000 });
    await expect(veredicto).toContainText("Con contradicciones");

    await cerrarDetalleFactura(page);
    python("restaurar", ["--rfc", datos.rfc, "--uuid", datos.fixture.uuid]);
    await verificarPeriodo(page);
    await expect(tarjetaResumen(page, "Contradicciones abiertas")).toHaveText("0", { timeout: 20_000 });
    await expect(tarjetaResumen(page, "Descartados (falsos positivos)")).toHaveText("0", { timeout: 20_000 });
    await abrirFacturaEnBandeja(page);
    await expect(page.locator(".comprobaciones-veredicto")).toContainText("Parcial", { timeout: 20_000 });
    // H1-F2: sin estado de cuenta del mes la PUE recibida queda pendiente de comprobar pago (consistente, no confirmada).
    await expect(tarjetaIva).toHaveClass(/hecho-consistente/);
    await expect(tarjetaIva).toContainText("pendiente de comprobar pago");
    await cerrarDetalleFactura(page);
  });

  await test.step("banco: crea cuenta, importa un estado y muestra la comparación del movimiento conciliado", async () => {
    await irASeccion(page, "Banco", "Conciliación bancaria");

    const formCuenta = page.locator("form").filter({ hasText: "Nueva cuenta bancaria" });
    await formCuenta.getByLabel("Banco").fill("BBVA");
    await formCuenta.getByLabel("Nombre").fill("Cuenta operativa E2E");
    await formCuenta.getByLabel("Cuenta", { exact: true }).fill("0123456789");
    await formCuenta.getByRole("button", { name: "Crear cuenta" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Cuenta creada: BBVA" })).toBeVisible({ timeout: 15_000 });

    const dia = String(datos.fixture.dia).padStart(2, "0");
    const mes = String(datos.fixture.mes).padStart(2, "0");
    const fecha = `${dia}/${mes}/${datos.fixture.anio}`;
    const extracto = [
      "Fecha,Descripcion,Referencia,Cargo,Abono,Saldo",
      ',SALDO ANTERIOR,,,,"$10,000.00"',
      `${fecha},PAGO NUBE DIGITAL,SPEI 001,"$1,160.00",,"$8,840.00"`,
      `${fecha},RETIRO CAJERO,ATM-1,"$500.00",,"$8,340.00"`,
    ].join("\n");
    const importar = page.locator("form").filter({ hasText: "Importar estado de cuenta" });
    const selectorCuenta = importar.getByLabel("Cuenta");
    await expect(selectorCuenta.locator("option", { hasText: "BBVA · Cuenta operativa E2E" })).toHaveCount(1, { timeout: 15_000 });
    await selectorCuenta.selectOption({ label: "BBVA · Cuenta operativa E2E" });
    await importar.locator('input[type="file"]').setInputFiles({
      name: "extracto-e2e.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(extracto, "utf8"),
    });
    await importar.getByRole("button", { name: "Importar estado" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Extracto importado" })).toContainText("1 conciliado(s) automáticamente", { timeout: 20_000 });

    const filtro = page.locator(".filtro-periodo").first();
    await filtro.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtro.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(page.locator(".nota").filter({ hasText: `Periodo ${mes}/${datos.fixture.anio} (` }).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(".filtros .chip").filter({ hasText: "1 conciliado(s)" }).first()).toBeVisible();
    await expect(page.locator(".filtros .chip").filter({ hasText: "1 sin conciliar" }).first()).toBeVisible();

    const conciliado = page.locator("article.conciliado-card");
    await expect(conciliado).toHaveCount(1);
    await expect(conciliado).toContainText("Coincide al centavo");
    await expect(conciliado).toContainText("1160.00 MXN");
    await expect(conciliado).toContainText("PAGO NUBE DIGITAL");
    await expect(conciliado).toContainText("Factura PUE");
    await expect(conciliado).toContainText("NUBE DIGITAL SA DE CV");
    await expect(conciliado).toContainText(datos.fixture.uuid);
    await expect(conciliado).toContainText("Origen: Automática");
    await expect(conciliado).toContainText("coincide al centavo");
    await expect(conciliado).toContainText("dentro de la ventana automática");
    await expect(conciliado).toContainText("mismo día del documento");

    const sinConciliar = page.locator("article.trabajo-card").filter({ hasText: "RETIRO CAJERO" });
    await expect(sinConciliar).toContainText("Sin sugerencias exactas");
    await expect(sinConciliar).toContainText("sin conciliar");

    // La conciliación detallada se muestra como hoja de cálculo: enlace, documento, importes y diferencia.
    const panelDetalleBanco = page.locator("section.panel").filter({ hasText: "Detalle de conciliación (hoja de cálculo)" });
    const hojaBanco = panelDetalleBanco.locator("table.hoja-calculo");
    await expect(hojaBanco).toBeVisible();
    await expect(hojaBanco.locator("thead tr.hoja-etiquetas")).toContainText("UUID documento");
    await expect(hojaBanco.locator("tbody tr")).toHaveCount(2);
    const filaPago = hojaBanco.locator("tbody tr").filter({ hasText: "PAGO NUBE DIGITAL" });
    await expect(filaPago).toContainText("Factura PUE");
    await expect(filaPago).toContainText("NUBE DIGITAL SA DE CV");
    await expect(filaPago).toContainText(datos.fixture.uuid);
    await expect(filaPago).toContainText("1160.00");
    await expect(filaPago).toContainText("Conciliado");
    await expect(filaPago).toContainText("Sí");
    await expect(filaPago).toContainText("dentro de la ventana automática");
    const filaRetiro = hojaBanco.locator("tbody tr").filter({ hasText: "RETIRO CAJERO" });
    await expect(filaRetiro).toContainText("Sin conciliar");
    await expect(filaRetiro).toContainText("Sin sugerencias exactas");
    await filaRetiro.locator("td").nth(6).click();
    await expect(panelDetalleBanco.locator(".hoja-barra-estado")).toContainText("Celda G");
    await expect(panelDetalleBanco.locator(".hoja-barra-estado")).toContainText("RETIRO CAJERO");

    // Mesa de conciliación manual: buscador del estado de cuenta junto a las facturas con claves del SAT.
    const mesa = page.locator(".mesa-manual");
    await expect(mesa).toBeVisible();
    await expect(mesa.getByRole("heading", { name: "Mesa de conciliación manual" })).toBeVisible();
    const buscarMov = mesa.getByLabel("Buscar en el estado de cuenta");
    const buscarDoc = mesa.getByLabel("Buscar factura o REP");
    await expect(buscarMov).toBeVisible();
    await expect(buscarDoc).toBeVisible();
    const listaMov = mesa.getByRole("listbox", { name: "Movimientos del estado de cuenta" });
    const listaDocs = mesa.getByRole("listbox", { name: "Facturas y complementos de pago" });
    const itemFactura = listaDocs.getByRole("option").filter({ hasText: "NUBE DIGITAL" });
    await expect(itemFactura).toContainText("Factura PUE");
    await expect(itemFactura).toContainText("1160.00 MXN");
    await expect(itemFactura).toContainText("PUE · 03 Transferencia electrónica de fondos · Uso G03 · Rég. 601");
    await expect(itemFactura).toContainText("Ya conciliado");

    await buscarMov.fill("RETIRO CAJERO");
    await expect(listaMov.getByRole("option")).toHaveCount(1, { timeout: 15_000 });
    await expect(listaMov).toContainText("RETIRO CAJERO");
    await buscarMov.fill("");
    await expect(listaMov.getByRole("option")).toHaveCount(1, { timeout: 15_000 });
    await expect(listaMov).toContainText("RETIRO CAJERO");
    await expect(listaMov).not.toContainText("PAGO NUBE DIGITAL");

    // Quitar el enlace automático para probar la conciliación manual completa desde la mesa.
    await conciliado.getByRole("button", { name: "Quitar enlace" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Enlace de conciliación eliminado" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("article.conciliado-card")).toHaveCount(0, { timeout: 15_000 });
    await expect(listaMov.getByRole("option").filter({ hasText: "PAGO NUBE DIGITAL" })).toHaveCount(1, { timeout: 15_000 });
    await expect(listaMov.getByRole("option").filter({ hasText: "RETIRO CAJERO" })).toHaveCount(1);
    await expect(itemFactura).toContainText("Disponible", { timeout: 15_000 });

    // La búsqueda de facturas y el filtro de sentido/moneda del movimiento seleccionado.
    await listaMov.getByRole("option").filter({ hasText: "RETIRO CAJERO" }).click();
    await expect(itemFactura).toBeVisible();
    await buscarDoc.fill("sin coincidencias xyz");
    await expect(listaDocs).toContainText("Ningún documento coincide con la búsqueda.", { timeout: 15_000 });
    await buscarDoc.fill("NUBE DIGITAL");
    await expect(listaDocs.getByRole("option")).toHaveCount(1, { timeout: 15_000 });
    await listaDocs.getByRole("option").first().click();

    // La plantilla muestra todos los detalles y las claves del SAT, y señala la diferencia de importe.
    const plantilla = mesa.locator(".plantilla-conciliacion");
    await expect(plantilla).toContainText("Plantilla de conciliación manual");
    await expect(plantilla).toContainText("Factura PUE");
    await expect(plantilla).toContainText(datos.fixture.uuid);
    await expect(plantilla).toContainText("NUBE DIGITAL SA DE CV");
    await expect(plantilla).toContainText("PUE · Pago en una sola exhibición");
    await expect(plantilla).toContainText("03 · Transferencia electrónica de fondos");
    await expect(plantilla).toContainText("G03 · Gastos en general");
    await expect(plantilla).toContainText("601 · General de Ley Personas Morales");
    await expect(plantilla).toContainText("01 · No aplica");
    await expect(plantilla).toContainText("Clave SAT 81111500");
    await expect(plantilla).toContainText("Unidad E48");
    await expect(plantilla).toContainText("Objeto 02 · Sí objeto de impuesto");
    await expect(plantilla).toContainText("diferencia +660.00 MXN");
    await expect(plantilla).toContainText("Revisa las diferencias");

    // Con el movimiento correcto la plantilla cambia a coincidencia exacta y se concilia.
    await listaMov.getByRole("option").filter({ hasText: "PAGO NUBE DIGITAL" }).click();
    await expect(plantilla).toContainText("coincide al centavo", { timeout: 15_000 });
    await expect(plantilla).toContainText("dentro de la ventana automática");
    await expect(plantilla).toContainText("el movimiento es el mismo día del documento");
    await expect(plantilla).toContainText("Coincide: listo para conciliar");
    await plantilla.getByRole("button", { name: "Copiar plantilla" }).click();
    await expect(plantilla).toContainText("Plantilla copiada al portapapeles");
    await plantilla.getByRole("button", { name: "Conciliar movimiento con este documento" }).click();
    await expect(page.locator(".aviso-info").filter({ hasText: "Movimiento conciliado manualmente con la factura" })).toBeVisible({ timeout: 20_000 });
    const conciliadoManual = page.locator("article.conciliado-card");
    await expect(conciliadoManual).toHaveCount(1, { timeout: 15_000 });
    await expect(conciliadoManual).toContainText("Origen: Manual");
    await expect(conciliadoManual).toContainText("Coincide al centavo");
    await expect(conciliadoManual).toContainText("PAGO NUBE DIGITAL");
    await expect(conciliadoManual).toContainText("NUBE DIGITAL SA DE CV");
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
    await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
    await cerrarSesionDesdeCuenta(page);
    await expect(page.getByLabel("Correo de tu cuenta base")).toBeVisible();
    await expect(page.getByLabel("Correo de tu cuenta base")).toHaveValue(datos.usuarios.administrador);
    await expect(page.locator(".tarjeta-empresa")).toHaveCount(0);

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
    await app.close();
    appAdmin = null;
    paginaAdmin = null;
  });
});

test("administrador: correo entrante IMAP se crea, se edita conservando la contraseña y se elimina", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-correo");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await irASeccion(page, "Correo entrante", "Correo entrante");
    await expect(page.locator(".principal")).toContainText("Sin buzones IMAP configurados");

    await page.getByRole("button", { name: "Nuevo buzón" }).click();
    const dialogo = page.getByRole("dialog");
    await expect(dialogo.getByRole("heading", { name: "Nuevo buzón IMAP" })).toBeVisible();
    await dialogo.getByLabel("Nombre del buzón").fill("Compras E2E");
    await dialogo.getByLabel("Servidor IMAP").fill("imap.ejemplo.mx");
    await dialogo.getByLabel("Usuario (dirección del buzón)").fill("compras@ejemplo.mx");
    await dialogo.getByLabel("Contraseña", { exact: true }).fill("Clave-Imap-E2E");
    await dialogo.getByLabel("Remitentes o dominios permitidos (separados por coma)").fill("proveedor.mx, facturas@otro.mx");
    await dialogo.getByRole("button", { name: "Guardar buzón" }).click();
    await expect(dialogo).toHaveCount(0);
    await expect(page.locator(".aviso-info")).toContainText("Buzón “Compras E2E” guardado");

    const tarjeta = page.locator("section.panel").filter({ hasText: "Compras E2E" });
    await expect(tarjeta).toContainText("imap.ejemplo.mx:993");
    await expect(tarjeta).toContainText("SSL/TLS");
    await expect(tarjeta).toContainText("proveedor.mx, facturas@otro.mx");
    await expect(tarjeta).toContainText("Contraseña");
    await expect(tarjeta).not.toContainText("Clave-Imap-E2E");
    await expect(tarjeta).not.toContainText("compras@ejemplo.mx");

    python("mensaje", [
      "--rfc", datos.rfc, "--buzon", "Compras E2E", "--uid", "e2e-1",
      "--remitente", "facturas@proveedor.mx", "--asunto", "Facturas de noviembre",
      "--estado", "procesado", "--adjuntos", "factura_01.xml,macro.xlsm",
      "--encolados", "1", "--rechazados", "1",
      "--facturas", JSON.stringify([{ nombre: "factura_01.xml", duplicado: false, trabajo_id: "t-e2e-1", uuid: "11111111-1111-1111-1111-111111111111" }]),
      "--rechazos", JSON.stringify([{ nombre: "macro.xlsm", motivo: "adjunto_peligroso", detalle: "macro" }]),
      "--fecha", "2026-12-21T10:00:00+00:00", "--message-id", "<facturas-e2e@proveedor.mx>",
    ]);
    python("mensaje", [
      "--rfc", datos.rfc, "--buzon", "Compras E2E", "--uid", "e2e-2",
      "--remitente", "spam@ajeno.mx", "--asunto", "XML de regalo",
      "--estado", "cuarentena", "--motivo", "remitente_desconocido",
      "--detalle", "El remitente no está en la lista de permitidos del buzón.",
      "--adjuntos", "exento.xml", "--fecha", "2026-12-21T11:30:00+00:00",
    ]);
    const bandeja = page.locator('section[aria-label="Correos recibidos"]');
    await expect(bandeja.getByRole("heading", { name: "Correos recibidos" })).toBeVisible();
    await expect(bandeja).toContainText("Todavía no hay correos revisados en este buzón");
    await bandeja.getByRole("button", { name: "Actualizar bandeja" }).click();
    await expect(bandeja.locator("details.correo-mensaje")).toHaveCount(2);
    await expect(bandeja).toContainText("2 correos revisados en la bandeja");
    const mensajeProcesado = bandeja.locator("details.correo-mensaje").filter({ hasText: "Facturas de noviembre" });
    await expect(mensajeProcesado).toContainText("facturas@proveedor.mx");
    await expect(mensajeProcesado).toContainText("Procesado con rechazos");
    await expect(mensajeProcesado).toContainText("1 factura encolada · 1 archivo rechazado");
    await mensajeProcesado.locator("summary").click();
    await expect(mensajeProcesado).toContainText("factura_01.xml: encolada para auditoría · UUID 11111111-1111-1111-1111-111111111111");
    await expect(mensajeProcesado).toContainText("macro.xlsm: adjunto peligroso (macro o ejecutable) (macro)");
    const mensajeCuarentena = bandeja.locator("details.correo-mensaje").filter({ hasText: "XML de regalo" });
    await expect(mensajeCuarentena).toContainText("spam@ajeno.mx");
    await expect(mensajeCuarentena.locator("summary")).toContainText("En cuarentena");
    await expect(mensajeCuarentena.locator("summary")).toContainText("el remitente no está en la lista de permitidos del buzón");
    await mensajeCuarentena.locator("summary").click();
    await expect(mensajeCuarentena).toContainText("Adjuntos: exento.xml");

    await tarjeta.getByRole("button", { name: "Editar" }).click();
    const edicion = page.getByRole("dialog");
    await expect(edicion.getByRole("heading", { name: "Editar buzón IMAP" })).toBeVisible();
    await expect(edicion.getByLabel("Servidor IMAP")).toHaveValue("imap.ejemplo.mx");
    await expect(edicion.getByLabel("Usuario (dirección del buzón)")).toHaveValue("");
    await expect(edicion.getByLabel("Contraseña", { exact: true })).toHaveAttribute("placeholder", /conservar/);
    await edicion.getByLabel("Nombre del buzón").fill("Compras E2E renombrada");
    await edicion.getByLabel("Usuario (dirección del buzón)").fill("compras@ejemplo.mx");
    await edicion.getByLabel("Remitentes o dominios permitidos (separados por coma)").fill("proveedor.mx");
    await edicion.getByRole("button", { name: "Guardar cambios" }).click();
    await expect(edicion).toHaveCount(0);
    await expect(page.locator('section[aria-label="Buzón Compras E2E renombrada"]')).toHaveCount(1);
    await expect(page.locator('section[aria-label="Buzón Compras E2E"]')).toHaveCount(0);
    await expect(tarjeta).not.toContainText("facturas@otro.mx");
    await expect(tarjeta).toContainText("proveedor.mx");

    python("revision-correo", [
      "--rfc", datos.rfc, "--buzon", "Compras E2E renombrada",
      "--mensajes", "3", "--encolados", "1", "--cuarentena", "1",
    ]);
    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    const tarjetaRevision = page.locator(".trabajo-card").filter({ hasText: "Revisión de correo · Compras E2E renombrada" });
    await expect(tarjetaRevision).toBeVisible({ timeout: 15_000 });
    await expect(tarjetaRevision).toContainText("3 mensaje(s) revisado(s)");
    await expect(tarjetaRevision).toContainText("1 factura(s) encolada(s)");
    await expect(tarjetaRevision).not.toContainText("Archivo");
    await expect(tarjetaRevision).not.toContainText("0 factura(s)");
    await expect(tarjetaRevision).not.toContainText("auditoría(s)");
    await expect(tarjetaRevision).not.toContainText("hallazgo(s)");
    await irASeccion(page, "Correo entrante", "Correo entrante");

    await test.step("cambiar de buzón rápido no muestra los correos del anterior", async () => {
      await page.getByRole("button", { name: "Nuevo buzón" }).click();
      const dialogoB = page.getByRole("dialog");
      await dialogoB.getByLabel("Nombre del buzón").fill("Compras E2E B");
      await dialogoB.getByLabel("Servidor IMAP").fill("imap.ejemplo.mx");
      await dialogoB.getByLabel("Usuario (dirección del buzón)").fill("comprasb@ejemplo.mx");
      await dialogoB.getByLabel("Contraseña", { exact: true }).fill("Clave-Imap-B");
      await dialogoB.getByLabel("Remitentes o dominios permitidos (separados por coma)").fill("proveedor.mx");
      await dialogoB.getByRole("button", { name: "Guardar buzón" }).click();
      await expect(dialogoB).toHaveCount(0);
      const selectorBuzon = page.getByLabel("Buzón de la bandeja");
      await expect(selectorBuzon.locator("option")).toHaveCount(2, { timeout: 15_000 });
      const idA = await selectorBuzon.locator("option", { hasText: "Compras E2E renombrada" }).getAttribute("value");
      const idB = await selectorBuzon.locator("option", { hasText: "Compras E2E B" }).getAttribute("value");
      expect(idA).toBeTruthy();
      expect(idB).toBeTruthy();
      await selectorBuzon.selectOption(idA as string);
      await expect(bandeja.locator("details.correo-mensaje")).toHaveCount(2, { timeout: 15_000 });
      await expect(bandeja).toContainText("Facturas de noviembre");
      await selectorBuzon.selectOption(idB as string);
      // Los correos del buzón A desaparecen de inmediato y no aparecen en B.
      await expect(bandeja.locator("details.correo-mensaje")).toHaveCount(0, { timeout: 5_000 });
      await expect(bandeja).toContainText("Todavía no hay correos revisados en este buzón", { timeout: 15_000 });
      await expect(bandeja).not.toContainText("Facturas de noviembre");
      await selectorBuzon.selectOption(idA as string);
      await expect(bandeja.locator("details.correo-mensaje")).toHaveCount(2, { timeout: 15_000 });
      const tarjetaB = page.locator("section.panel").filter({ hasText: "Compras E2E B" });
      await tarjetaB.getByRole("button", { name: "Eliminar" }).click();
      await tarjetaB.getByRole("button", { name: "Confirmar eliminación" }).click();
      await expect(page.locator(".aviso-info")).toContainText("Buzón “Compras E2E B” eliminado");
      await expect(tarjetaB).toHaveCount(0);
    });

    await tarjeta.getByRole("button", { name: "Eliminar" }).click();
    await tarjeta.getByRole("button", { name: "Confirmar eliminación" }).click();
    await expect(page.locator(".aviso-info")).toContainText("Buzón “Compras E2E renombrada” eliminado");
    await expect(page.locator(".principal")).toContainText("Sin buzones IMAP configurados");
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("administrador: webhooks de salida se crean, muestran el secreto una vez y se eliminan", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-webhooks");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    await irASeccion(page, "Webhooks", "Webhooks de salida");
    await expect(page.locator(".principal")).toContainText("Sin webhooks configurados");

    await page.getByRole("button", { name: "Nuevo webhook" }).click();
    const dialogo = page.getByRole("dialog");
    await expect(dialogo.getByRole("heading", { name: "Nuevo webhook" })).toBeVisible();
    const checkAuditada = dialogo.getByLabel(/Factura auditada \(factura\.auditada\)/);
    const checkEstatus = dialogo.getByLabel(/Cambio de estatus en el SAT \(factura\.estatus_cambio\)/);
    const checkConciliacion = dialogo.getByLabel(/Factura conciliada \(factura\.conciliada\)/);
    const checkRep = dialogo.getByLabel(/Complemento de pago recibido \(complemento_pago\.registrado\)/);
    await expect(checkAuditada).toBeChecked();
    await expect(checkEstatus).toBeChecked();
    await expect(checkConciliacion).toBeChecked();
    await expect(checkRep).toBeChecked();
    await checkEstatus.uncheck();
    await checkConciliacion.uncheck();
    await checkRep.uncheck();
    // IP pública literal: evita que la prueba dependa de que el DNS del runner
    // resuelva un dominio externo; la validación de URL pública no consulta red.
    const urlWebhook = "https://93.184.216.34/webhook";
    await dialogo.getByLabel("URL del webhook").fill(urlWebhook);
    await dialogo.getByLabel("Descripción").fill("ERP de pruebas E2E");
    await dialogo.getByRole("button", { name: "Guardar webhook" }).click();
    await expect(dialogo).toHaveCount(0);
    await expect(page.locator(".aviso-info")).toContainText("Webhook guardado");
    const panelSecreto = page.locator(".webhook-secreto");
    await expect(panelSecreto).toBeVisible();
    await expect(panelSecreto).toContainText("whsec_");
    const secreto = (await panelSecreto.locator(".webhook-secreto-codigo").innerText()).trim();
    expect(secreto.startsWith("whsec_")).toBe(true);

    const tarjeta = page.locator("section.panel").filter({ hasText: "ERP de pruebas E2E" });
    await expect(tarjeta).toContainText("93.184.216.34/webhook");
    await expect(tarjeta).not.toContainText("whsec_");
    await expect(tarjeta).toContainText("Activo");
    await expect(tarjeta).toContainText("Factura auditada");
    await expect(tarjeta).not.toContainText("Cambio de estatus SAT");
    await expect(tarjeta).not.toContainText("Factura conciliada");
    await expect(tarjeta).not.toContainText("Complemento de pago");
    await page.getByRole("button", { name: "Ya lo guardé" }).click();
    await expect(page.locator(".webhook-secreto")).toHaveCount(0);

    await tarjeta.getByRole("button", { name: "Editar" }).click();
    const edicion = page.getByRole("dialog");
    await expect(edicion.getByRole("heading", { name: "Editar webhook" })).toBeVisible();
    await expect(edicion.getByLabel("URL del webhook")).toHaveValue(urlWebhook);
    const editarAuditada = edicion.getByLabel(/Factura auditada \(factura\.auditada\)/);
    const editarEstatus = edicion.getByLabel(/Cambio de estatus en el SAT \(factura\.estatus_cambio\)/);
    const editarConciliacion = edicion.getByLabel(/Factura conciliada \(factura\.conciliada\)/);
    const editarRep = edicion.getByLabel(/Complemento de pago recibido \(complemento_pago\.registrado\)/);
    await expect(editarAuditada).toBeChecked();
    await expect(editarEstatus).not.toBeChecked();
    await expect(editarConciliacion).not.toBeChecked();
    await expect(editarRep).not.toBeChecked();
    await editarAuditada.uncheck();
    await edicion.getByLabel("Descripción").fill("ERP producción");
    await edicion.getByRole("button", { name: "Guardar cambios" }).click();
    await expect(edicion.locator(".aviso-error")).toContainText("Selecciona al menos un evento");
    await editarAuditada.check();
    await editarEstatus.check();
    await edicion.getByRole("button", { name: "Guardar cambios" }).click();
    await expect(edicion).toHaveCount(0);
    const tarjeta2 = page.locator("section.panel").filter({ hasText: "ERP producción" });
    await expect(tarjeta2).toBeVisible();
    await expect(tarjeta2).toContainText("93.184.216.34/webhook");
    await expect(tarjeta2).toContainText("Factura auditada");
    await expect(tarjeta2).toContainText("Cambio de estatus SAT");

    await tarjeta2.getByRole("button", { name: "Desactivar" }).click();
    await expect(tarjeta2).toContainText("Inactivo");
    await tarjeta2.getByRole("button", { name: "Activar" }).click();
    await expect(tarjeta2).toContainText("Activo");

    await tarjeta2.getByRole("button", { name: "Ver entregas" }).click();
    const modalEntregas = page.getByRole("dialog");
    await expect(modalEntregas.getByRole("heading", { name: "Entregas del webhook" })).toBeVisible();
    await expect(modalEntregas).toContainText("Todavía no hay entregas");
    await modalEntregas.getByRole("button", { name: "Cerrar", exact: true }).click();
    await expect(modalEntregas).toHaveCount(0);

    await tarjeta2.getByRole("button", { name: "Eliminar" }).click();
    await tarjeta2.getByRole("button", { name: "Confirmar eliminación" }).click();
    await expect(page.locator(".aviso-info")).toContainText("Webhook eliminado");
    await expect(page.locator(".principal")).toContainText("Sin webhooks configurados");
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("cuenta sin MFA: el login pide activar el segundo factor, activa MFA con QR y entra", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("sin-mfa");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
    const campoServidor = page.getByLabel("Servidor");
    if (!(await campoServidor.isVisible())) {
      await page.locator("summary", { hasText: "Soporte técnico" }).click();
    }
    await campoServidor.fill(SERVIDOR);
    await page.getByLabel("Correo de tu cuenta base").fill(datos.usuarios.sinmfa);
    await page.getByLabel("Contraseña").fill(datos.password);
    // Aunque escriba un código, la cuenta no tiene MFA activo: debe ofrecer activarlo.
    await page.getByLabel("Código MFA").fill("123456");
    await page.getByRole("button", { name: "Entrar", exact: true }).click();
    await expect(page.getByText("Protege tu cuenta para continuar")).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(".aviso-error")).toHaveCount(0);

    // Sin móvil de confianza, la opción móvil explica el motivo y deja continuar con MFA.
    await page.getByRole("button", { name: "Autorizar con la passkey de mi móvil" }).click();
    await expect(page.locator(".aviso-error")).toContainText("móvil de confianza", { timeout: 15_000 });
    await page.getByRole("button", { name: "Activar MFA con app autenticadora" }).click();
    await expect(page.locator(".mfa-qr svg")).toBeVisible({ timeout: 15_000 });
    const secreto = (await page.locator(".mfa-secreto").innerText()).trim();
    expect(secreto.length).toBeGreaterThan(10);
    await page.getByLabel("Código de 6 dígitos de tu app").fill(codigoTotp(secreto));
    await page.getByRole("button", { name: "Activar MFA y entrar" }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
    await expect(page.locator(".lateral-pie .cuenta-tarjeta")).toContainText("capturista");
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("login con passkey del móvil: muestra el QR con un móvil de confianza y explica si la cuenta no tiene", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("login-movil-passkey");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
    const campoServidor = page.getByLabel("Servidor");
    if (!(await campoServidor.isVisible())) {
      await page.locator("summary", { hasText: "Soporte técnico" }).click();
    }
    await campoServidor.fill(SERVIDOR);
    const botonMovil = page.getByRole("button", { name: "Entrar con la passkey de mi móvil" });

    // Sin correo, lo pide antes de llamar al servidor.
    await botonMovil.click();
    await expect(page.locator(".aviso-error")).toContainText("Escribe el correo de tu cuenta base");

    // Cuenta sin móvil de confianza: explicación clara y se puede seguir con contraseña.
    await page.getByLabel("Correo de tu cuenta base").fill(datos.usuarios.sinmfa);
    await botonMovil.click();
    await expect(page.locator(".aviso-error")).toContainText("móvil de confianza", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible();

    // Cuenta con móvil de confianza: si la red tropieza una vez, la app reintenta
    // sola y muestra el QR, el enlace a la PWA y la espera de la aprobación.
    let cortesSolicitud = 0;
    await page.route("**/api/v1/cuenta/escritorio/solicitud-movil", async (route) => {
      if (cortesSolicitud === 0) {
        cortesSolicitud += 1;
        await route.abort("connectionreset");
        return;
      }
      await route.continue();
    });
    let cortesResultado = 0;
    await page.route("**/api/v1/cuenta/escritorio/solicitudes/*/resultado", async (route) => {
      if (cortesResultado === 0) {
        cortesResultado += 1;
        await route.abort("connectionreset");
        return;
      }
      await route.continue();
    });
    await page.getByLabel("Correo de tu cuenta base").fill(datos.usuarios.capturista);
    await botonMovil.click();
    await expect(page.locator(".recordado-qr")).toBeVisible({ timeout: 20_000 });
    expect(cortesSolicitud, "la app reintentó la solicitud tras el corte de red").toBe(1);
    await expect(page.locator(".recordado-url")).toContainText("/aprobaciones/?escritorio=");
    await expect(page.locator(".aviso-error")).toHaveCount(0);
    await expect(page.locator(".aviso-reintento")).toContainText("Reintentando", { timeout: 15_000 });
    await expect(page.getByText("Esperando tu autorización…")).toBeVisible({ timeout: 15_000 });
    expect(cortesResultado, "la app siguió consultando tras el corte de red").toBe(1);

    // Cancelar vuelve al formulario sin error y sin entrar.
    await page.getByRole("button", { name: "Cancelar solicitud" }).click();
    await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible();
    await expect(page.locator(".aviso-error")).toHaveCount(0);
    await expect(page.locator(".principal header h1")).toHaveCount(0);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("capturista: consulta la fuente de verdad en solo lectura", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("capturista");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  try {
    await entrar(page, datos.usuarios.capturista, datos.password);
    await expect(page.locator(".lateral-pie .cuenta-tarjeta")).toContainText("capturista");
    await expect(page.locator("nav.nav button.nav-item", { hasText: "Correo entrante" })).toHaveCount(0);
    await expect(page.locator("nav.nav button.nav-item", { hasText: "Webhooks" })).toHaveCount(0);

    await irASeccion(page, "Flujo en vivo", "Flujo en vivo");
    await expect(page.locator(".flujo-mapa-svg")).toBeVisible();
    await expect(page.locator(".flujo-resp-card")).toHaveCount(7);
    await expect(page.getByRole("button", { name: /Configurar correo|Editar correo|Editar|Reintentar/ })).toHaveCount(0);

    await irAFuenteDeVerdad(page, datos.fixture.anio, datos.fixture.mes);
    // No depende del orden: otras pruebas pueden haber cargado más facturas en
    // el mismo mes; basta que exista al menos una y abrir la del fixture.
    await expect(tarjetaResumen(page, "Facturas del mes")).toHaveText(/^[1-9]\d*$/, { timeout: 20_000 });
    const fila = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click")
      .filter({ hasText: "NUBE DIGITAL SA DE CV" });
    await expect(fila).toHaveCount(1);
    await fila.click();
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole("heading", { name: new RegExp(`Expediente\\s*${datos.fixture.uuid}`) })).toBeVisible({ timeout: 20_000 });
    await expect(tarjetaHecho(page, "total")).toBeVisible();

    await expect(page.locator("details.fuente-verdad-periodo").getByRole("button", { name: "Verificar periodo" })).toHaveCount(0);
    const comprobaciones = page.locator(".comprobaciones-verdad");
    await expect(comprobaciones.getByRole("button", { name: "Verificar factura" })).toBeDisabled();
    await expect(comprobaciones.locator(".nota").filter({ hasText: "Tu rol es de solo lectura: no puedes verificar ni descartar contradicciones." })).toBeVisible();
    await expect(comprobaciones.getByRole("button", { name: "Descartar como falso positivo" })).toHaveCount(0);
    await cerrarDetalleFactura(page);
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
  }
});

test("retenciones de honorarios: un CFDI con ISR retenido al 5% se bloquea en G3 y muestra la evidencia", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-retenciones");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  const carpeta = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-retenciones-"));
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);

    // Copia del CFDI de honorarios (PF 612 -> PM) a nombre de la empresa E2E:
    // base $10,000.00, IVA $1,600.00, ISR retenido $500.00 (5% en vez de 10%),
    // IVA retenido $1,066.67 y total ajustado $10,033.33.
    const original = fs.readFileSync(
      path.join(REPO, "engine", "fixtures_retenciones", "02_isr_cinco_porciento.xml"),
      "utf8",
    );
    const xml = original.replaceAll("GHA180912Q34", datos.rfc);
    expect(xml).not.toContain("GHA180912Q34");
    const ruta = path.join(carpeta, "honorarios_isr_5_porciento.xml");
    fs.writeFileSync(ruta, xml, "utf8");

    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    await page.locator('input[type="file"]').setInputFiles(ruta);
    await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: "honorarios_isr_5_porciento.xml" });
    await expect(tarjeta).toBeVisible({ timeout: 15_000 });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
    await expect(tarjeta).toContainText("1 factura(s)");
    await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();

    await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
    const fila = page.locator("tr.fila-click").filter({ hasText: "RAMIREZ LOPEZ ANGEL" });
    await expect(fila).toBeVisible({ timeout: 20_000 });
    await expect(fila).toContainText(/excepci/i);
    await fila.click();

    const drawer = page.locator(".drawer");
    await expect(drawer).toBeVisible();
    await expect(drawer).toContainText("77777777-7777-4777-8777-777777777702");
    await expect(drawer).toContainText("Puertas de auditoría");
    const puertaG3 = drawer.locator(".puerta").filter({ hasText: "G3" });
    await expect(puertaG3).toContainText("FALLA");
    const hallazgoTasa = puertaG3.locator(".hallazgo").filter({ hasText: "FISCAL_RET_ISR_TASA" });
    await expect(hallazgoTasa).toContainText("Esperado");
    await expect(hallazgoTasa).toContainText("10%");
    await expect(hallazgoTasa).toContainText("Encontrado");
    await expect(hallazgoTasa).toContainText("5%");
    const hallazgoImporte = puertaG3.locator(".hallazgo").filter({ hasText: "FISCAL_RET_ISR_IMPORTE" });
    await expect(hallazgoImporte).toContainText("$1,000.00");
    await expect(hallazgoImporte).toContainText("$500.00");
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
    fs.rmSync(carpeta, { recursive: true, force: true });
  }
});

test("Libro de IVA: la factura en USD excluida se lista con importe y motivo, y avisa que el total está incompleto", async () => {
  const erroresPagina: string[] = [];
  const { app, page } = await abrirApp("admin-iva-usd");
  paginaActual = page;
  page.on("pageerror", (error) => erroresPagina.push(String(error)));
  const carpeta = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-iva-usd-"));
  try {
    await entrar(page, datos.usuarios.administrador, datos.password);
    const original = fs.readFileSync(
      path.join(REPO, "engine", "fixtures_cfdi", "05_usd_sin_tipo_cambio.xml"),
      "utf8",
    );
    const xml = original.replaceAll("GHA180912Q34", datos.rfc);
    const ruta = path.join(carpeta, "factura_usd_sin_tipo_cambio.xml");
    fs.writeFileSync(ruta, xml, "utf8");

    await irASeccion(page, "Cargar archivo", "Cargar archivos");
    await page.locator('input[type="file"]').setInputFiles(ruta);
    await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: "factura_usd_sin_tipo_cambio.xml" });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });

    await irASeccion(page, "Libro de IVA", "Libro de IVA");
    const filtroIva = page.locator(".filtro-periodo").first();
    await filtroIva.getByLabel("Mes").selectOption(String(datos.fixture.mes));
    await filtroIva.getByLabel("Año").fill(String(datos.fixture.anio));
    await expect(page.getByText("55555555-5555-5555-5555-555555555555")).toBeVisible({ timeout: 20_000 });
    const panel = page.locator("section.panel").first();
    await expect(panel.locator(".aviso-warn")).toContainText("El total de este libro está incompleto");
    const fila = panel.locator("tr").filter({ hasText: "55555555-5555-5555-5555-555555555555" });
    await expect(fila).toContainText("2026-11-23");
    await expect(fila).toContainText("USD");
    await expect(fila).toContainText("1160.00");
    await expect(fila).toContainText("moneda extranjera");
    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
    paginaActual = null;
    fs.rmSync(carpeta, { recursive: true, force: true });
  }
});
