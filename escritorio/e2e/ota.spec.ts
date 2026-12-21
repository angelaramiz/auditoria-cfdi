import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Page } from "playwright";
import { createHash } from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const ESCRITORIO = path.resolve(__dirname, "..");
const VERSION_PRUEBA = "9.9.9";
const NOMBRE_INSTALADOR = `Auditoria-CFDI-Setup-${VERSION_PRUEBA}.exe`;
const CONTENIDO_BUENO = Buffer.alloc(1400 * 1024, 0x5a);
const SHA_BUENO = createHash("sha256").update(CONTENIDO_BUENO).digest("hex");
const CONTENIDO_MALO = Buffer.alloc(CONTENIDO_BUENO.length, 0x41);

let servidor: http.Server;
let baseUrl = "";
let corrupto = false;
let peticionesManifiesto = 0;
let app: ElectronApplication | null = null;
let page: Page | null = null;
let perfilTemporal = "";

function manifiesto() {
  return {
    producto: "auditoria",
    version_actual: "0.5.2",
    version_disponible: VERSION_PRUEBA,
    hay_actualizacion: true,
    notas: "Incluye el botón OTA y mejora el aviso de responsables.",
    publicado_en: "2026-12-21T12:00:00Z",
    instalador: {
      nombre: NOMBRE_INSTALADOR,
      url: `${baseUrl}/assets/${NOMBRE_INSTALADOR}`,
      tamano: CONTENIDO_BUENO.length,
      sha256: SHA_BUENO,
    },
    portable: null,
  };
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  servidor = http.createServer((peticion, respuesta) => {
    const ruta = (peticion.url || "").split("?")[0];
    if (ruta === "/api/v1/escritorio/actualizacion") {
      peticionesManifiesto += 1;
      const cuerpo = JSON.stringify(manifiesto());
      respuesta.writeHead(200, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(cuerpo) });
      respuesta.end(cuerpo);
      return;
    }
    if (ruta === `/assets/${NOMBRE_INSTALADOR}`) {
      const datos = corrupto ? CONTENIDO_MALO : CONTENIDO_BUENO;
      respuesta.writeHead(200, {
        "Content-Type": "application/octet-stream",
        "Content-Length": datos.length,
        "Content-Disposition": `attachment; filename="${NOMBRE_INSTALADOR}"`,
      });
      // Enviamos por bloques para que la barra de progreso tenga varios avances.
      let pos = 0;
      const enviarBloque = () => {
        if (pos >= datos.length) {
          respuesta.end();
          return;
        }
        const fin = Math.min(pos + 96 * 1024, datos.length);
        respuesta.write(datos.subarray(pos, fin));
        pos = fin;
        setTimeout(enviarBloque, 8);
      };
      enviarBloque();
      return;
    }
    respuesta.writeHead(404, { "Content-Type": "application/json" });
    respuesta.end(JSON.stringify({ detail: "No encontrado" }));
  });
  await new Promise<void>((resolve) => servidor.listen(0, "127.0.0.1", () => resolve()));
  const direccion = servidor.address();
  if (!direccion || typeof direccion === "string") throw new Error("No se obtuvo el puerto del servidor OTA falso.");
  baseUrl = `http://127.0.0.1:${direccion.port}`;
});

function archivosBajo(carpeta: string, sufijo: string): string[] {
  if (!fs.existsSync(carpeta)) return [];
  const salida: string[] = [];
  for (const entrada of fs.readdirSync(carpeta, { withFileTypes: true })) {
    const ruta = path.join(carpeta, entrada.name);
    if (entrada.isDirectory()) salida.push(...archivosBajo(ruta, sufijo));
    else if (entrada.name.toLowerCase().endsWith(sufijo)) salida.push(ruta);
  }
  return salida;
}

test.afterAll(async () => {
  if (app) await app.close().catch(() => undefined);
  servidor.closeAllConnections?.();
  await new Promise<void>((resolve) => servidor.close(() => resolve()));
});

test.afterEach(async () => {
  if (app) await app.close().catch(() => undefined);
  app = null;
  page = null;
  if (perfilTemporal) fs.rmSync(perfilTemporal, { recursive: true, force: true, maxRetries: 8, retryDelay: 100 });
  perfilTemporal = "";
});

async function abrirEscritorio(): Promise<{ app: ElectronApplication; page: Page; perfil: string }> {
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "ota-e2e-"));
  const electronApp = await electron.launch({
    args: [`--user-data-dir=${perfilTemporal}`, "electron/main.cjs"],
    cwd: ESCRITORIO,
    env: {
      ...process.env,
      AUDITORIA_E2E: "1",
      AUDITORIA_PRODUCTO: "auditoria",
      AUDITORIA_E2E_OTA_SERVIDOR: baseUrl,
      AUDITORIA_OTA_PERMITIR_HTTP: "1",
      AUDITORIA_E2E_OTA_SIMULAR_INSTALACION: "1",
    },
    timeout: 60_000,
  });
  const ventana = await electronApp.firstWindow({ timeout: 30_000 });
  app = electronApp;
  page = ventana;
  return { app: electronApp, page: ventana, perfil: perfilTemporal };
}

test("OTA: el botón detecta la versión nueva, descarga, verifica el SHA-256 y queda lista", async () => {
  corrupto = false;
  const { page: vista, perfil } = await abrirEscritorio();
  const boton = vista.locator(".ota-boton-login");
  await expect(boton).toBeVisible({ timeout: 20_000 });
  await expect(boton).toContainText("Nueva versión 9.9.9 disponible", { timeout: 15_000 });
  await expect(boton).toHaveAttribute("data-ota-estado", "disponible");
  expect(peticionesManifiesto).toBeGreaterThanOrEqual(1);

  await boton.click();
  const modal = vista.locator(".ota-modal");
  await expect(modal).toBeVisible();
  await expect(modal.locator("h2")).toHaveText("Actualización OTA");
  await expect(modal).toContainText("v9.9.9 lista para instalar");
  await expect(modal).toContainText("Incluye el botón OTA");
  await expect(modal).toContainText("Instalador · 1.4 MB");

  // El aviso debe cubrir toda la ventana y caber en ella, no quedar recortado
  // dentro de la tarjeta de inicio de sesión.
  const medidas = await vista.evaluate(() => ({ ancho: window.innerWidth, alto: window.innerHeight }));
  const fondo = await vista.locator(".ota-modal-fondo").boundingBox();
  expect(fondo).not.toBeNull();
  expect(fondo!.x).toBeLessThanOrEqual(1);
  expect(fondo!.y).toBeLessThanOrEqual(1);
  expect(fondo!.width).toBeGreaterThanOrEqual(medidas.ancho - 1);
  expect(fondo!.height).toBeGreaterThanOrEqual(medidas.alto - 1);
  const cajaModal = await modal.boundingBox();
  expect(cajaModal).not.toBeNull();
  expect(cajaModal!.x).toBeGreaterThanOrEqual(0);
  expect(cajaModal!.y).toBeGreaterThanOrEqual(0);
  expect(cajaModal!.x + cajaModal!.width).toBeLessThanOrEqual(medidas.ancho + 1);
  expect(cajaModal!.y + cajaModal!.height).toBeLessThanOrEqual(medidas.alto + 1);
  expect(await modal.evaluate((elemento) => elemento.scrollWidth <= elemento.clientWidth + 1)).toBe(true);
  const botonInstalar = modal.getByRole("button", { name: "Instalar y reiniciar" });
  const cajaInstalar = await botonInstalar.boundingBox();
  expect(cajaInstalar).not.toBeNull();
  expect(cajaInstalar!.x + cajaInstalar!.width).toBeLessThanOrEqual(medidas.ancho + 1);

  await modal.getByRole("button", { name: "Instalar y reiniciar" }).click();
  await expect(modal).toContainText("Actualización lista", { timeout: 20_000 });
  await expect(modal).toContainText("se descargó y verificó correctamente");
  await expect(modal.locator(".ota-progreso-completo")).toBeVisible();

  const carpetaOta = path.join(perfil, "ota");
  await expect.poll(() => archivosBajo(carpetaOta, NOMBRE_INSTALADOR.toLowerCase())).toHaveLength(1);
  const [archivo] = archivosBajo(carpetaOta, NOMBRE_INSTALADOR.toLowerCase());
  expect(fs.statSync(archivo).size).toBe(CONTENIDO_BUENO.length);
  expect(createHash("sha256").update(fs.readFileSync(archivo)).digest("hex")).toBe(SHA_BUENO);
  expect(archivosBajo(carpetaOta, ".part")).toEqual([]);
});

test("OTA: si el archivo no coincide con el SHA-256 no se instala y permite reintentar", async () => {
  corrupto = true;
  const { page: vista, perfil } = await abrirEscritorio();
  const boton = vista.locator(".ota-boton-login");
  await expect(boton).toContainText("Nueva versión 9.9.9 disponible", { timeout: 15_000 });
  await boton.click();

  const modal = vista.locator(".ota-modal");
  await expect(modal).toBeVisible();
  await modal.getByRole("button", { name: "Instalar y reiniciar" }).click();
  await expect(modal).toContainText("No se pudo actualizar", { timeout: 20_000 });
  await expect(modal).toContainText("La verificación de integridad falló");
  const carpetaOta = path.join(perfil, "ota");
  await expect.poll(() => archivosBajo(carpetaOta, NOMBRE_INSTALADOR.toLowerCase())).toEqual([]);
  await expect.poll(() => archivosBajo(carpetaOta, ".part")).toEqual([]);
  await expect(modal.getByRole("button", { name: "Reintentar" })).toBeVisible();

  corrupto = false;
  await modal.getByRole("button", { name: "Reintentar" }).click();
  await expect(modal).toContainText("v9.9.9 lista para instalar", { timeout: 15_000 });
  await modal.getByRole("button", { name: "Instalar y reiniciar" }).click();
  await expect(modal).toContainText("Actualización lista", { timeout: 20_000 });
  expect(archivosBajo(carpetaOta, NOMBRE_INSTALADOR.toLowerCase())).toHaveLength(1);
});
