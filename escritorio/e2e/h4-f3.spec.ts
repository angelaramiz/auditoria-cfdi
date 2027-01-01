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

async function entrar(page: Page): Promise<void> {
  await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
  const campoServidor = page.getByLabel("Servidor");
  if (!(await campoServidor.isVisible())) await page.locator("summary", { hasText: "Soporte técnico" }).click();
  await campoServidor.fill(SERVIDOR);
  await page.getByLabel("Correo de tu cuenta base").fill(datos.usuarios.administrador);
  await page.getByLabel("Contraseña").fill(datos.password);
  await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(datos.usuarios.administrador)));
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.locator("h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
}

async function asegurarDatosBase(page: Page): Promise<void> {
  const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
  await page.locator("nav.nav button.nav-item", { hasText: "Facturas" }).click();
  await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
  await page.waitForTimeout(500);
  if ((await filas.count()) >= 19) return;
  if ((await filas.count()) === 0) {
    await page.locator("nav.nav button.nav-item", { hasText: "Cargar archivo" }).click();
    await expect(page.locator(".principal header h1")).toHaveText("Cargar archivos");
    await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
    const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
    await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
    await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();
    await expect(filas).toHaveCount(1, { timeout: 20_000 });
  }
  if ((await filas.count()) < 19) {
    python("sembrar-hoja", ["--rfc", datos.rfc, "--base-uuid", datos.fixture.uuid, "--cantidad", "18"]);
    await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
  }
}

async function esperarScrollQuieto(page: Page): Promise<void> {
  await page.evaluate(() => new Promise<void>((resolve) => {
    let ultimo = "";
    let estable = 0;
    let vueltas = 0;
    const revisar = () => {
      const principal = document.querySelector(".principal") as HTMLElement | null;
      const actual = `${principal?.scrollTop ?? 0}:${window.scrollY}`;
      estable = actual === ultimo ? estable + 1 : 0;
      ultimo = actual;
      vueltas += 1;
      if (estable >= 4 || vueltas > 90) resolve();
      else requestAnimationFrame(revisar);
    };
    requestAnimationFrame(revisar);
  }));
}

async function prepararCeldaVisible(page: Page) {
  return page.evaluate(() => {
    const w = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
    w.scrollTop = 240;
    w.scrollLeft = 340;
    const cont = w.getBoundingClientRect();
    const left = cont.left + w.clientLeft;
    const right = left + w.clientWidth;
    const top = cont.top + w.clientTop;
    const bottom = top + w.clientHeight;
    const esquina = Array.from(w.querySelectorAll("thead th.hoja-esquina")).reduce(
      (max, th) => Math.max(max, th.getBoundingClientRect().bottom), top,
    );
    const celdas = Array.from(w.querySelectorAll("tbody tr.fila-click td[data-celda]")) as HTMLElement[];
    const visibles = celdas.filter((td) => {
      if (td.classList.contains("hoja-col-secundaria")) return false;
      const r = td.getBoundingClientRect();
      return r.width > 24 && r.height > 10 && r.left >= left + 8 && r.right <= right - 8
        && r.top >= esquina + 8 && r.bottom <= bottom - 8;
    });
    const td = visibles.find((el) => !el.classList.contains("hoja-col-fija") && !String(el.getAttribute("data-celda")).match(/^[A-Z]1$/)) || visibles[0];
    if (!td) return null;
    const r = td.getBoundingClientRect();
    const fila = td.closest("tr") as HTMLElement;
    return {
      dataCelda: td.getAttribute("data-celda") as string,
      x: r.left + r.width / 2,
      y: r.top + r.height / 2,
      emisor: (fila.querySelector("td[data-celda$='1']")?.textContent || "").trim(),
      scrollTop: w.scrollTop,
      scrollLeft: w.scrollLeft,
    };
  });
}

async function scrollActual(page: Page) {
  return page.evaluate(() => {
    const w = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
    return { top: w.scrollTop, left: w.scrollLeft };
  });
}

async function resetGrillaFacturas(page: Page): Promise<void> {
  const w = page.locator("section.facturas-panel .hoja-envoltura");
  await w.focus();
  await page.keyboard.press("Escape");
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.waitForTimeout(100);
  await page.evaluate(() => {
    const el = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
    el.blur();
    el.focus();
  });
  await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "A1");
  await page.keyboard.press("Escape");
  await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveCount(0);
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await esperarScrollQuieto(page);
}

test.beforeAll(async () => {
  const salud = await fetch(`${SERVIDOR}/salud`).catch(() => null);
  if (!salud || !salud.ok) throw new Error(`La API no responde en ${SERVIDOR}. Levanta los servicios locales antes de las E2E.`);
  if (!fs.existsSync(PYTHON)) throw new Error(`No se encontró el Python del proyecto en ${PYTHON}.`);
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "auditoria-h4f3-e2e-"));
  const rfc = rfcUnico();
  datos = python("preparar", [
    "--rfc",
    rfc,
    "--nombre",
    `Prueba E2E H4-F3 ${rfc}`,
    "--fixture",
    path.join(perfilTemporal, "pue_h4f3.xml"),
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

test("H4-F3: Por qué quedó así, teclado, colores, cajón y columnas de celular", async () => {
  const erroresPagina: string[] = [];
  const perfil = path.join(perfilTemporal, "admin");
  fs.mkdirSync(perfil, { recursive: true });
  let app: ElectronApplication | null = null;
  let page: Page | null = null;
  try {
    app = await electron.launch({
      args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
      cwd: ESCRITORIO,
      env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
      timeout: 60_000,
    });
    page = await app.firstWindow({ timeout: 30_000 });
    page.on("pageerror", (error) => erroresPagina.push(String(error)));
    await entrar(page);
    await page.setViewportSize({ width: 1440, height: 900 });

    await test.step("carga la factura base y siembra filas sintéticas", async () => {
      await page.locator("nav.nav button.nav-item", { hasText: "Cargar archivo" }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Cargar archivos");
      await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
      await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
      const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
      await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
      await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
      const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
      await expect(filas.filter({ hasText: "NUBE DIGITAL SA DE CV" })).toBeVisible({ timeout: 20_000 });
      python("sembrar-hoja", ["--rfc", datos.rfc, "--base-uuid", datos.fixture.uuid, "--cantidad", "18"]);
      await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("Tab entra a la grilla, flechas/Home/End mueven la celda activa y Enter abre el expediente", async () => {
      const botonCopiar = page.getByRole("button", { name: "Copiar hoja" });
      await botonCopiar.focus();
      await page.keyboard.press("Tab");
      const focoGrilla = await page.evaluate(() => ({
        clase: document.activeElement?.className || "",
        activa: document.querySelector("section.facturas-panel .hoja-celda-sel")?.getAttribute("data-celda"),
      }));
      expect(focoGrilla.clase).toContain("hoja-envoltura");
      expect(focoGrilla.activa).toBe("A1");
      await expect(page.locator("section.facturas-panel .hoja-barra-estado")).toContainText("Celda A1");
      await page.keyboard.press("ArrowRight");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "B1");
      await page.keyboard.press("ArrowDown");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "B2");
      await page.keyboard.press("Home");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "A2");
      await page.keyboard.press("End");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "U2");
      await page.keyboard.press("Home");
      await page.keyboard.press("ArrowUp");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "A1");
      await page.keyboard.press("Enter");
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
      await expect(page.locator(".drawer-cuerpo > .porque-caso")).toBeVisible();
      await expect(page.locator(".drawer-cuerpo h3").first()).toHaveText("Por qué quedó así");
    });

    await test.step("Escape cierra el expediente y devuelve el foco a la celda activa", async () => {
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
      const foco = await page.evaluate(() => ({
        clase: document.activeElement?.className || "",
        activa: document.querySelector("section.facturas-panel .hoja-celda-sel")?.getAttribute("data-celda"),
      }));
      expect(foco.clase).toContain("hoja-envoltura");
      expect(foco.activa).toBe("A1");
    });

    await test.step("Por qué quedó así va primero, Comprobaciones después y la Excepción es roja en lista y expediente", async () => {
      await page.locator("section.facturas-panel .buscador input").fill("NUBE");
      await page.locator("section.facturas-panel .buscador").getByRole("button", { name: "Buscar", exact: true }).click();
      await expect(page.locator("section.facturas-panel .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      const filaBase = page.locator("section.facturas-panel tbody tr.fila-click").filter({ hasText: "NUBE DIGITAL SA DE CV" });
      await expect(filaBase).toHaveCount(1, { timeout: 20_000 });
      const chipLista = filaBase.locator("td").nth(14).locator(".chip");
      await expect(chipLista).toHaveAttribute("data-tono", "peligro");
      await filaBase.click();
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });

      const cuerpo = page.locator(".drawer-cuerpo");
      const titulos = await cuerpo.locator("h3").allTextContents();
      expect(titulos[0]).toBe("Por qué quedó así");
      expect(titulos[1]).toContain("Comprobaciones (Fuente de verdad)");

      const explicacion = cuerpo.locator("> .porque-caso");
      await expect(explicacion).toBeVisible();
      await expect(explicacion.getByRole("heading", { name: "Por qué quedó así" })).toBeVisible();
      const chipExpediente = explicacion.locator(".porque-cabecera .chip");
      await expect(chipExpediente).toHaveAttribute("data-tono", "peligro");
      await expect(chipExpediente).toContainText("Excepción");

      const colorLista = await chipLista.evaluate((elemento) => getComputedStyle(elemento).backgroundColor);
      const colorExpediente = await chipExpediente.evaluate((elemento) => getComputedStyle(elemento).backgroundColor);
      expect(colorExpediente).toBe(colorLista);

      const bloques = explicacion.locator(".porque-item.porque-bloqueo");
      expect(await bloques.count()).toBeGreaterThan(0);
      await expect(bloques.first()).toContainText(/G\d/);
      const textoBloques = await bloques.allTextContents();
      expect(textoBloques.join(" ")).toMatch(/G3|G4|G5/);
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveCount(1);
      expect(await page.evaluate(() => document.activeElement?.className || "")).toContain("hoja-envoltura");
    });

    await test.step("O-4: aviso breve si al abrir una factura cambia su resultado de Fuente de verdad", async () => {
      let cambioVerad = false;
      const rutaVerdad = async (route: any) => {
        if (cambioVerad) return route.continue();
        cambioVerad = true;
        const respuesta = await route.fetch();
        const json = await respuesta.json();
        if (json.factura_uuid === datos.fixture.uuid && json.veredicto) {
          json.veredicto = json.veredicto === "parcial" ? "con_contradicciones" : "parcial";
        }
        await route.fulfill({ response: respuesta, json });
      };
      await page.route("**/api/v1/verdad/facturas/*", rutaVerdad);
      const filaBase = page.locator("section.facturas-panel tbody tr.fila-click").filter({ hasText: "NUBE DIGITAL SA DE CV" });
      await expect(filaBase).toHaveCount(1);
      await filaBase.click();
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
      await expect(page.locator(".comprobaciones-verdad .aviso-info").filter({ hasText: "cambió de" })).toBeVisible({ timeout: 20_000 });
      await expect(page.locator(".comprobaciones-verdad .aviso-info").filter({ hasText: "La lista y los conteos se actualizaron" })).toBeVisible();
      await expect(page.locator(".principal > .aviso-info").filter({ hasText: "cambió de resultado en Fuente de verdad" })).toHaveCount(1);
      await page.unroute("**/api/v1/verdad/facturas/*", rutaVerdad);
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
    });


    await test.step("F-2: flechas mantienen la celda activa completa a la vista y Enter respeta botones", async () => {
      const buscar = page.locator("section.facturas-panel .buscador input");
      await buscar.fill("");
      await page.locator("section.facturas-panel .buscador").getByRole("button", { name: "Buscar", exact: true }).click();
      await expect(page.locator("section.facturas-panel .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      const filas = page.locator("section.facturas-panel tbody tr.fila-click");
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
      const envoltura = page.locator("section.facturas-panel .hoja-envoltura");
      await envoltura.focus();
      await page.keyboard.press("Home");
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "A1");

      const celdaVisible = async () => page.evaluate(() => {
        const contenedor = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement | null;
        const celda = document.querySelector("section.facturas-panel .hoja-celda-sel") as HTMLElement | null;
        if (!contenedor || !celda) return { ok: false, motivo: "sin celda o contenedor" };
        const cont = contenedor.getBoundingClientRect();
        const r = celda.getBoundingClientRect();
        const esquina = contenedor.querySelector("thead tr.hoja-filtros th.hoja-esquina, thead tr.hoja-etiquetas th.hoja-esquina") as HTMLElement | null;
        const pie = contenedor.querySelector("tfoot td, tfoot th") as HTMLElement | null;
        const fila = celda.closest("tr");
        const num = fila?.querySelector("th.hoja-num") as HTMLElement | null;
        const fija = fila?.querySelector("td.hoja-col-fija") as HTMLElement | null;
        const leftClip = Math.max(
          cont.left,
          num ? num.getBoundingClientRect().right : cont.left,
          fija && fija !== celda && getComputedStyle(fija).position === "sticky" ? fija.getBoundingClientRect().right : cont.left,
        );
        const topClip = esquina ? esquina.getBoundingClientRect().bottom : cont.top;
        const bottomClip = pie ? pie.getBoundingClientRect().top : cont.bottom;
        return {
          ok: r.left >= leftClip - 1 && r.right <= cont.right + 1 && r.top >= topClip - 1 && r.bottom <= bottomClip + 1,
          celda: celda.getAttribute("data-celda"),
          rect: { left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom) },
          clip: { left: Math.round(leftClip), right: Math.round(cont.right), top: Math.round(topClip), bottom: Math.round(bottomClip) },
          scrollLeft: contenedor.scrollLeft,
          scrollTop: contenedor.scrollTop,
        };
      });

      for (let paso = 1; paso <= 20; paso += 1) {
        await page.keyboard.press("ArrowRight");
        const estado = await celdaVisible();
        expect(estado.ok, `derecha ${paso}: ${JSON.stringify(estado)}`).toBe(true);
      }
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "U1");
      expect((await celdaVisible()).scrollLeft).toBeGreaterThan(0);
      for (let paso = 1; paso <= 15; paso += 1) {
        await page.keyboard.press("ArrowDown");
        const estado = await celdaVisible();
        expect(estado.ok, `abajo ${paso}: ${JSON.stringify(estado)}`).toBe(true);
      }
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", "U16");
      expect((await celdaVisible()).scrollTop).toBeGreaterThan(0);

      const ordenarTotal = page.locator("section.facturas-panel").getByRole("button", { name: "Ordenar por Total", exact: true });
      await ordenarTotal.focus();
      await page.keyboard.press("Enter");
      await expect(page.locator(".drawer")).toHaveCount(0);
      await expect(page.locator("section.facturas-panel thead th[aria-sort='ascending']")).toContainText("Total");
      await expect(page.locator("section.facturas-panel .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    });

    await test.step("Monitoreo: el refresco de 8 s conserva filtro, orden, scroll, foco y no repite el anuncio si no cambia", async () => {
      await page.locator("nav.nav button.nav-item", { hasText: "Monitoreo por etapa" }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
      await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
      const hojaCfdi = page.locator(".monitoreo-vista table.hoja-calculo");
      await expect(hojaCfdi.locator("tbody tr.fila-click")).toHaveCount(19, { timeout: 20_000 });
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      await page.getByLabel("Filtrar por Moneda").fill("MXN");
      await expect(hojaCfdi.locator("tbody tr.fila-click")).toHaveCount(15, { timeout: 20_000 });
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      await page.getByRole("button", { name: "Ordenar por Total", exact: true }).click();
      await expect(page.locator(".monitoreo-vista thead th[aria-sort='ascending']")).toContainText("Total");
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      await page.locator(".monitoreo-vista .hoja-envoltura").focus();
      await page.keyboard.press("ArrowRight");
      await page.keyboard.press("ArrowDown");
      const antes = await page.evaluate(() => {
        const envoltura = document.querySelector(".monitoreo-vista .hoja-envoltura") as HTMLElement;
        envoltura.scrollTop = 140;
        return {
          scroll: envoltura.scrollTop,
          activa: document.querySelector(".monitoreo-vista .hoja-celda-sel")?.getAttribute("data-celda"),
          primera: document.querySelector(".monitoreo-vista tbody tr.fila-click td")?.textContent || "",
          orden: document.querySelector(".monitoreo-vista thead th[aria-sort='ascending']")?.textContent || "",
        };
      });
      expect(antes.scroll).toBeGreaterThan(0);
      await page.evaluate(() => {
        const resumen = document.querySelector(".monitoreo-vista .hoja-resumen-totales") as HTMLElement;
        (window as any).__mutacionesResumen = 0;
        const observador = new MutationObserver((lista) => {
          (window as any).__mutacionesResumen += lista.length;
        });
        observador.observe(resumen, { childList: true, characterData: true, subtree: true });
        (window as any).__observadorResumen = observador;
      });
      await page.waitForTimeout(8700);
      const despues = await page.evaluate(() => {
        const envoltura = document.querySelector(".monitoreo-vista .hoja-envoltura") as HTMLElement;
        (window as any).__observadorResumen?.disconnect();
        return {
          scroll: envoltura.scrollTop,
          activa: document.querySelector(".monitoreo-vista .hoja-celda-sel")?.getAttribute("data-celda"),
          primera: document.querySelector(".monitoreo-vista tbody tr.fila-click td")?.textContent || "",
          orden: document.querySelector(".monitoreo-vista thead th[aria-sort='ascending']")?.textContent || "",
          focoGrilla: document.activeElement?.className || "",
          mutaciones: (window as any).__mutacionesResumen,
          filtroLado: (document.querySelector('.monitoreo-vista input[aria-label="Filtrar por Moneda"]') as HTMLInputElement | null)?.value,
          filasFiltradas: document.querySelectorAll(".monitoreo-vista tbody tr.fila-click").length,
        };
      });
      expect(despues.primera).toBe(antes.primera);
      expect(despues.orden).toBe(antes.orden);
      expect(despues.activa).toBe(antes.activa);
      expect(despues.scroll).toBe(antes.scroll);
      expect(despues.focoGrilla).toContain("hoja-envoltura");
      expect(despues.mutaciones).toBe(0);
      expect(despues.filtroLado).toBe("MXN");
      expect(despues.filasFiltradas).toBe(15);
      await page.locator("nav.nav button.nav-item", { hasText: "Facturas" }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
    });

    await test.step("celular 430: cajón de menú, columnas adaptadas y panel desplegable por fila con objetivos de 44 px", async () => {
      await page.setViewportSize({ width: 430, height: 900 });
      await page.waitForTimeout(300);
      await expect(page.locator("aside.lateral")).not.toHaveClass(/lateral-movil-abierta/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      const abrirMenu = page.getByRole("button", { name: "Abrir menú" });
      await expect(abrirMenu).toBeVisible();
      expect((await abrirMenu.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await abrirMenu.click();
      await expect(page.locator("aside.lateral")).toHaveClass(/lateral-movil-abierta/);
      await expect(page.locator("aside.lateral").getByRole("button", { name: "Facturas", exact: true })).toBeVisible();
      await expect(page.locator("aside.lateral").getByRole("button", { name: "Monitoreo por etapa", exact: true })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      const cerrar = page.locator("aside.lateral").getByRole("button", { name: "Cerrar menú" });
      expect((await cerrar.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await cerrar.click();
      await expect(page.locator("aside.lateral")).not.toHaveClass(/lateral-movil-abierta/);

      const encabezadosVisibles = (await page.locator("section.facturas-panel thead tr.hoja-etiquetas th:visible").allTextContents())
        .map((texto) => texto.trim().replace(/[↕↑↓]/g, "").trim());
      for (const columna of ["Fecha", "Emisor / Proveedor", "Total", "Estado", "Bloqueos", "Aviso"]) {
        expect(encabezadosVisibles.some((texto) => texto.includes(columna)), `Facturas móvil debe mostrar ${columna}`).toBe(true);
      }
      expect(encabezadosVisibles.some((texto) => texto.includes("Cliente"))).toBe(false);
      expect(encabezadosVisibles.some((texto) => texto.includes("Subtotal"))).toBe(false);

      const primerPanel = page.locator("section.facturas-panel tr.hoja-fila-detalle-movil details.hoja-mas-datos").first();
      const resumenPanel = primerPanel.locator("summary");
      await expect(resumenPanel).toBeVisible();
      expect((await resumenPanel.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await resumenPanel.focus();
      await page.keyboard.press("Enter");
      await expect(page.locator(".drawer")).toHaveCount(0);
      await expect(primerPanel).toHaveText(/Cliente/);
      await expect(primerPanel).toHaveText(/Subtotal/);
      await expect(primerPanel).toHaveText(/IVA/);
      await expect(primerPanel).toHaveText(/Método de pago/);
      await expect(primerPanel).toHaveText(/Cuenta/);
      await expect(primerPanel).toHaveText(/GRUPO HALCON SA DE CV/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);

      // Abrir detalle desde la hoja en celular y cerrar con Escape.
      await page.locator("section.facturas-panel tr.fila-click").first().click();
      await expect(page.locator(".drawer")).toBeVisible();
      await expect(page.locator(".porque-caso")).toBeVisible();
      const medidasDrawer = await page.evaluate(() => {
        const drawer = document.querySelector(".drawer") as HTMLElement;
        const cuerpo = document.querySelector(".drawer-cuerpo") as HTMLElement;
        const estiloCuerpo = getComputedStyle(cuerpo);
        const borde = cuerpo.getBoundingClientRect().right - parseFloat(estiloCuerpo.paddingRight || "0") - (cuerpo.offsetWidth - cuerpo.clientWidth);
        const fuera = Array.from(cuerpo.querySelectorAll("*"))
          .map((el) => ({ el, r: el.getBoundingClientRect() }))
          .filter(({ r }) => r.width > 0 && r.right > borde + 1)
          .slice(0, 8)
          .map(({ el, r }) => `${el.tagName}.${(el.getAttribute("class") || "").slice(0, 60)} right=${Math.round(r.right)} ancho=${Math.round(r.width)}`);
        return {
          anchoDrawer: drawer.getBoundingClientRect().width,
          vista: window.innerWidth,
          cuerpoScroll: cuerpo.scrollWidth,
          cuerpoCliente: cuerpo.clientWidth,
          documento: document.documentElement.scrollWidth,
          fuera,
        };
      });
      expect(medidasDrawer.anchoDrawer).toBeLessThanOrEqual(medidasDrawer.vista + 1);
      expect(medidasDrawer.fuera, JSON.stringify(medidasDrawer.fuera)).toEqual([]);
      expect(medidasDrawer.cuerpoScroll, JSON.stringify(medidasDrawer.fuera)).toBeLessThanOrEqual(medidasDrawer.cuerpoCliente + 2);
      expect(medidasDrawer.documento).toBeLessThanOrEqual(medidasDrawer.vista + 1);
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
    });

    await test.step("celular 430: Monitoreo conserva sus columnas clave y abre el resto por fila", async () => {
      await page.getByRole("button", { name: "Abrir menú" }).click();
      await page.locator("aside.lateral").getByRole("button", { name: "Monitoreo por etapa", exact: true }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
      await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
      const hojaCfdi = page.locator(".monitoreo-vista table.hoja-calculo");
      await expect(hojaCfdi.locator("tbody tr.fila-click")).toHaveCount(19, { timeout: 20_000 });
      const encabezados = (await hojaCfdi.locator("thead tr.hoja-etiquetas th:visible").allTextContents())
        .map((texto) => texto.trim().replace(/[↕↑↓]/g, "").trim());
      for (const columna of ["Fecha", "Emisor", "Total", "Etapa actual", "Estado en etapa", "Atraso"]) {
        expect(encabezados.some((texto) => texto.includes(columna)), `Monitoreo móvil debe mostrar ${columna}`).toBe(true);
      }
      expect(encabezados.some((texto) => texto.includes("Etapa actual") || texto.includes("Estado en etapa"))).toBe(true);
      expect(encabezados.some((texto) => texto.includes("UUID"))).toBe(false);
      const panelFila = hojaCfdi.locator("tr.hoja-fila-detalle-movil details.hoja-mas-datos").first();
      await panelFila.locator("summary").click();
      await expect(panelFila).toHaveText(/Lado/);
      await expect(panelFila).toHaveText(/Estatus SAT/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    });

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app?.close().catch(() => undefined);
  }
});
test("H4-F3 R-1: el primer clic real en una hoja recorrida marca esa celda y abre la factura", async () => {
  const perfil = path.join(perfilTemporal, "r1");
  fs.mkdirSync(perfil, { recursive: true });
  const app = await electron.launch({
    args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
    timeout: 60_000,
  });
  const page = await app.firstWindow({ timeout: 30_000 });
  try {
    await entrar(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await asegurarDatosBase(page);
    const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
    await expect(filas).toHaveCount(19, { timeout: 20_000 });
    const envoltura = page.locator("section.facturas-panel .hoja-envoltura");
    const seleccion = page.locator("section.facturas-panel .hoja-celda-sel");

    // Tab/foco entra a la grilla y marca la primera celda; Escape limpia la selección.
    await envoltura.focus();
    await expect(seleccion).toHaveAttribute("data-celda", "A1");
    await page.keyboard.press("Escape");
    await expect(seleccion).toHaveCount(0);
    // Simular que el foco está fuera de la hoja (llegar a la pantalla): el clic
    // sobre una celda debe enfocar y seleccionar esa celda sin saltar a A1.
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());

    await esperarScrollQuieto(page);
    const objetivo = await prepararCeldaVisible(page);
    expect(objetivo, "debe haber una celda visible tras recorrer la hoja").not.toBeNull();
    const antes = await scrollActual(page);
    await page.mouse.click(objetivo!.x, objetivo!.y);
    await expect(seleccion).toHaveAttribute("data-celda", objetivo!.dataCelda);
    const despues = await scrollActual(page);
    expect(Math.abs(despues.top - antes.top)).toBeLessThanOrEqual(1);
    expect(Math.abs(despues.left - antes.left)).toBeLessThanOrEqual(1);
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(".drawer h2")).toContainText("EMISOR HOJA");
    await page.keyboard.press("Escape");
    await expect(page.locator(".drawer")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(seleccion).toHaveCount(0);

    // Después de ordenar: sin celda activa, clic real en la hoja recorrida.
    await page.locator("section.facturas-panel").getByRole("button", { name: "Ordenar por Total", exact: true }).click();
    await expect(page.locator("section.facturas-panel thead th[aria-sort='ascending']")).toContainText("Total");
    await expect(page.locator("section.facturas-panel .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
    await expect(seleccion).toHaveCount(0);
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await esperarScrollQuieto(page);
    const objetivo2 = await prepararCeldaVisible(page);
    expect(objetivo2, "debe haber una celda visible tras ordenar").not.toBeNull();
    const antes2 = await scrollActual(page);
    await page.mouse.click(objetivo2!.x, objetivo2!.y);
    await expect(seleccion).toHaveAttribute("data-celda", objetivo2!.dataCelda);
    const despues2 = await scrollActual(page);
    expect(Math.abs(despues2.top - antes2.top)).toBeLessThanOrEqual(1);
    expect(Math.abs(despues2.left - antes2.left)).toBeLessThanOrEqual(1);
    await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(".drawer h2")).toContainText("EMISOR HOJA");
    await page.keyboard.press("Escape");
    await expect(page.locator(".drawer")).toHaveCount(0);
  } finally {
    await app.close().catch(() => undefined);
  }
});

test("H4-F3 F-2: bajar y subir 18 filas mantiene la celda completa a la vista en tres ventanas", async () => {
  const perfil = path.join(perfilTemporal, "f2");
  fs.mkdirSync(perfil, { recursive: true });
  const app = await electron.launch({
    args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
    timeout: 60_000,
  });
  const page = await app.firstWindow({ timeout: 30_000 });
  try {
    await entrar(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await asegurarDatosBase(page);
    const irA = async (etiqueta: string, ancho: number) => {
      if (ancho <= 720) {
        await page.getByRole("button", { name: "Abrir menú" }).click();
        await page.locator("aside.lateral").getByRole("button", { name: etiqueta, exact: true }).click();
      } else {
        await page.locator("nav.nav button.nav-item", { hasText: etiqueta }).click();
      }
    };
    const medirCelda = async (vista: "facturas" | "monitoreo") => page.evaluate((cual) => {
      const raiz = cual === "facturas" ? "section.facturas-panel" : ".monitoreo-vista";
      const w = document.querySelector(`${raiz} .hoja-envoltura`) as HTMLElement | null;
      const celda = document.querySelector(`${raiz} .hoja-celda-sel`) as HTMLElement | null;
      if (!w || !celda) return { ok: false, motivo: "sin celda o contenedor" };
      const cont = w.getBoundingClientRect();
      const r = celda.getBoundingClientRect();
      const interior = {
        left: cont.left + w.clientLeft,
        right: cont.left + w.clientLeft + w.clientWidth,
        top: cont.top + w.clientTop,
        bottom: cont.top + w.clientTop + w.clientHeight,
      };
      const puntos: Array<[number, number]> = [
        [r.left + 1, r.top + 1],
        [r.right - 1, r.top + 1],
        [r.left + 1, r.bottom - 1],
        [r.right - 1, r.bottom - 1],
      ];
      const esquinas = puntos.map(([x, y]) => {
        const el = document.elementFromPoint(x, y) as HTMLElement | null;
        return {
          x: Math.round(x), y: Math.round(y),
          visible: !!el && (el === celda || celda.contains(el)),
          tag: el?.tagName || null,
          cls: (el?.className || "").toString().slice(0, 60),
        };
      });
      const ventana = r.left >= -0.5 && r.top >= -0.5
        && r.right <= window.innerWidth + 0.5 && r.bottom <= window.innerHeight + 0.5;
      const dentro = r.left >= interior.left - 0.5 && r.right <= interior.right + 0.5
        && r.top >= interior.top - 0.5 && r.bottom <= interior.bottom + 0.5;
      return {
        ok: ventana && dentro && esquinas.every((e) => e.visible),
        dataCelda: celda.getAttribute("data-celda"),
        rect: { left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom) },
        interior: { left: Math.round(interior.left), right: Math.round(interior.right), top: Math.round(interior.top), bottom: Math.round(interior.bottom) },
        ventana, ventanaSize: { w: window.innerWidth, h: window.innerHeight },
        dentro, esquinas,
      };
    }, vista);
    const resetGrilla = async (vista: "facturas" | "monitoreo") => {
      const raiz = vista === "facturas" ? "section.facturas-panel" : ".monitoreo-vista";
      const w = page.locator(`${raiz} .hoja-envoltura`);
      await w.focus();
      await page.keyboard.press("Escape");
      await page.evaluate((selector) => {
        const el = document.querySelector(selector) as HTMLElement;
        el.blur();
        el.focus();
      }, `${raiz} .hoja-envoltura`);
      await expect(page.locator(`${raiz} .hoja-celda-sel`)).toHaveAttribute("data-celda", "A1");
    };
    const recorrer = async (vista: "facturas" | "monitoreo", viewport: string, fallos: any[]) => {
      await resetGrilla(vista);
      for (let paso = 1; paso <= 18; paso += 1) {
        await page.keyboard.press("ArrowDown");
        const estado = await medirCelda(vista);
        if (!estado.ok) fallos.push({ vista, viewport, direccion: "abajo", paso, ...estado });
      }
      for (let paso = 1; paso <= 18; paso += 1) {
        await page.keyboard.press("ArrowUp");
        const estado = await medirCelda(vista);
        if (!estado.ok) fallos.push({ vista, viewport, direccion: "arriba", paso, ...estado });
      }
    };

    const fallos: any[] = [];
    for (const [ancho, alto] of [[1440, 1100], [1280, 720], [430, 900]]) {
      const viewport = `${ancho}x${alto}`;
      await page.setViewportSize({ width: ancho, height: alto });
      await page.waitForTimeout(350);
      await irA("Facturas", ancho);
      await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
      await expect(page.locator("section.facturas-panel tbody tr.fila-click")).toHaveCount(19, { timeout: 20_000 });
      await recorrer("facturas", viewport, fallos);

      await irA("Monitoreo por etapa", ancho);
      await expect(page.locator(".principal header h1")).toHaveText("Monitoreo por etapa");
      await page.locator(".monitoreo-vista").getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
      await expect(page.locator(".monitoreo-vista tbody tr.fila-click")).toHaveCount(19, { timeout: 20_000 });
      await expect(page.locator(".monitoreo-vista .hoja-cargando")).toHaveCount(0, { timeout: 20_000 });
      await recorrer("monitoreo", viewport, fallos);
    }
    expect(fallos.slice(0, 16), `${fallos.length} paso(s) con la celda activa fuera de vista: ${JSON.stringify(fallos.slice(0, 4))}`).toEqual([]);
  } finally {
    await app.close().catch(() => undefined);
  }
});
test("H4-F3 R-1 dedo: un toque real en hoja recorrida marca esa celda, no mueve la hoja y abre la factura", async () => {
  const perfil = path.join(perfilTemporal, "touch");
  fs.mkdirSync(perfil, { recursive: true });
  const app = await electron.launch({
    args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: "auditoria" },
    timeout: 60_000,
  });
  const page = await app.firstWindow({ timeout: 30_000 });
  try {
    await entrar(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await asegurarDatosBase(page);
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
    for (const [ancho, alto] of [[1440, 900], [1280, 720], [430, 900]]) {
      await page.setViewportSize({ width: ancho, height: alto });
      await page.waitForTimeout(350);
      if (ancho <= 720) {
        await page.getByRole("button", { name: "Abrir menú" }).click();
        await page.locator("aside.lateral").getByRole("button", { name: "Facturas", exact: true }).click();
      } else {
        await page.locator("nav.nav button.nav-item", { hasText: "Facturas" }).click();
      }
      await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
      const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click");
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
      await resetGrillaFacturas(page);
      const objetivo = await prepararCeldaVisible(page);
      expect(objetivo, `toque ${ancho}px: debe haber una celda visible`).not.toBeNull();
      const antes = await scrollActual(page);
      await cdp.send("Input.dispatchTouchEvent", {
        type: "touchStart",
        touchPoints: [{ x: objetivo!.x, y: objetivo!.y, id: 1, radiusX: 2, radiusY: 2, force: 1 }],
      });
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
      await expect(page.locator("section.facturas-panel .hoja-celda-sel")).toHaveAttribute("data-celda", objetivo!.dataCelda);
      const despues = await scrollActual(page);
      expect(Math.abs(despues.top - antes.top), `toque ${ancho}px: no debe mover scrollTop`).toBeLessThanOrEqual(1);
      expect(Math.abs(despues.left - antes.left), `toque ${ancho}px: no debe mover scrollLeft`).toBeLessThanOrEqual(1);
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
      await expect(page.locator(".drawer h2")).toContainText("EMISOR HOJA");
      await page.keyboard.press("Escape");
      await expect(page.locator(".drawer")).toHaveCount(0);
    }
  } finally {
    await app.close().catch(() => undefined);
  }
});
