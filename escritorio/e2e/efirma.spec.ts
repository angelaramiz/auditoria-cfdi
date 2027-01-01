import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Page } from "playwright";
import { spawnSync } from "node:child_process";
import { createHmac, randomBytes } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// H5-F5: flujo de e.firma desde el escritorio con dos personas y MFA, sobre las
// apps Electron empaquetadas y el backend real de cada producto. Contabilidad
// usa el servicio y la base de Contabilidad, no los de Auditoría. Los
// certificados son inventados, con el formato del SAT, y se generan en una
// carpeta temporal en cada corrida; nunca se escriben en el repo.
const ESCRITORIO = path.resolve(__dirname, "..");
const REPO = path.resolve(ESCRITORIO, "..");
const PYTHON = process.env.AUDITORIA_PYTHON || path.join(REPO, ".venv", "bin", "python");
const SERVIDOR_AUDITORIA = process.env.AUDITORIA_E2E_SERVIDOR_AUDITORIA || "http://127.0.0.1:8080";
const SERVIDOR_CONTABILIDAD = process.env.AUDITORIA_E2E_SERVIDOR_CONTABILIDAD || "http://127.0.0.1:8081";

type Producto = "auditoria" | "contabilidad";

function clavePostgres(): string {
  const env = path.join(REPO, ".env");
  if (fs.existsSync(env)) {
    for (const linea of fs.readFileSync(env, "utf8").split(/\r?\n/)) {
      if (linea.startsWith("POSTGRES_PASSWORD=")) {
        const clave = linea.slice("POSTGRES_PASSWORD=".length).trim().replace(/^["']|["']$/g, "");
        if (clave) return clave;
      }
    }
  }
  throw new Error("Falta POSTGRES_PASSWORD en .env para la E2E H5-F5.");
}

function dsnAuditoria(): string {
  if (process.env.AUDITORIA_E2E_DSN_AUDITORIA) return process.env.AUDITORIA_E2E_DSN_AUDITORIA;
  if (process.env.DATABASE_URL) return process.env.DATABASE_URL;
  return `postgresql://auditoria:${clavePostgres()}@127.0.0.1:5433/auditoria`;
}

function dsnContabilidad(): string {
  if (process.env.AUDITORIA_E2E_DSN_CONTABILIDAD) return process.env.AUDITORIA_E2E_DSN_CONTABILIDAD;
  return `postgresql://auditoria:${clavePostgres()}@127.0.0.1:5434/contabilidad`;
}

function dsnDe(producto: Producto): string {
  return producto === "contabilidad" ? dsnContabilidad() : dsnAuditoria();
}

function servidorDe(producto: Producto): string {
  return producto === "contabilidad" ? SERVIDOR_CONTABILIDAD : SERVIDOR_AUDITORIA;
}

type DatosE2E = {
  rfc: string;
  empresa: string;
  password: string;
  usuarios: Record<string, string>;
  mfa: Record<string, string>;
};

let perfilTemporal: string;
let app1: ElectronApplication | null = null;
let app2: ElectronApplication | null = null;

function codigoTotp(secretoBase32: string): string {
  const alfabeto = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  const limpio = secretoBase32.replace(/=+$/g, "").replace(/\s+/g, "").toUpperCase();
  let bits = "";
  for (const caracter of limpio) {
    const valor = alfabeto.indexOf(caracter);
    if (valor < 0) throw new Error("Secreto TOTP inválido en E2E");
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

function secretoMfa(datos: DatosE2E, email: string): string {
  const rol = Object.keys(datos.usuarios).find((clave) => datos.usuarios[clave] === email);
  const secreto = rol ? datos.mfa?.[rol] : "";
  if (!secreto) throw new Error(`No hay secreto MFA de prueba para ${email}`);
  return secreto;
}

function python(orden: string, args: string[], producto: Producto): any {
  const resultado = spawnSync(PYTHON, [path.join(ESCRITORIO, "e2e", "preparar.py"), orden, ...args], {
    cwd: REPO,
    encoding: "utf8",
    env: {
      ...process.env,
      DATABASE_URL: dsnDe(producto),
      AUDITORIA_SERVICIO: producto,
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
  const alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ";
  let sufijo = "";
  for (let i = 0; i < 2; i += 1) sufijo += alfabeto[Math.floor(Math.random() * alfabeto.length)];
  sufijo += String(Math.floor(Math.random() * 10));
  return `HFF${aa}${mm}${dd}${sufijo}`;
}

function prepararProducto(producto: Producto): DatosE2E {
  const rfc = rfcUnico();
  const config = python("preparar", [
    "--rfc", rfc,
    "--nombre", `Prueba E2E e.firma ${producto} ${rfc}`,
    "--fixture", path.join(perfilTemporal, `fixture-${producto}.xml`),
    "--roles-extra", "fiscalista,auditor,administrador2",
  ], producto);
  return config as DatosE2E;
}

function generarCertificados(rfc: string, password: string, carpeta: string, titular = "TITULAR E2E PRUEBA H5F5"): { cer: string; key: string } {
  const cer = path.join(carpeta, "empresa_prueba.cer");
  const key = path.join(carpeta, "empresa_prueba.key");
  const script = `
import sys
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
rfc, password, cer_path, key_path, titular = sys.argv[1:6]
llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
# Formato SAT: 2.5.4.45 = "RFC empresa / RFC representante"; 2.5.4.5 = CURP.
sujeto = x509.Name([
    x509.NameAttribute(NameOID.COMMON_NAME, titular),
    x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{rfc} / REPA260101AA1"),
    x509.NameAttribute(NameOID.SERIAL_NUMBER, "HFA260101HDFXXX01"),
])
ahora = datetime.now(timezone.utc)
cert = (x509.CertificateBuilder()
    .subject_name(sujeto).issuer_name(sujeto).public_key(llave.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(ahora - timedelta(days=1))
    .not_valid_after(ahora + timedelta(days=365))
    .sign(llave, hashes.SHA256()))
open(cer_path, "wb").write(cert.public_bytes(serialization.Encoding.DER))
open(key_path, "wb").write(llave.private_bytes(
    serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
    serialization.BestAvailableEncryption(password.encode("utf-8"))))
`;
  const resultado = spawnSync(PYTHON, ["-c", script, rfc, password, cer, key, titular], { encoding: "utf8" });
  if (resultado.status !== 0) throw new Error(`No se generó el certificado sintético: ${resultado.stderr}`);
  return { cer, key };
}

async function verificarServicio(servidor: string, producto: Producto): Promise<void> {
  const respuesta = await fetch(`${servidor}/salud`);
  if (!respuesta.ok) throw new Error(`No responde /salud en ${servidor}: ${respuesta.status}`);
  const salud = (await respuesta.json()) as { servicio?: string };
  if (salud.servicio !== producto) {
    throw new Error(`El servidor ${servidor} es ${salud.servicio ?? "desconocido"}, se esperaba ${producto}.`);
  }
}

async function abrirApp(nombrePerfil: string, producto: Producto): Promise<{ app: ElectronApplication; page: Page }> {
  const perfil = path.join(perfilTemporal, nombrePerfil);
  fs.mkdirSync(perfil, { recursive: true });
  const empaquetada = producto === "auditoria"
    ? process.env.AUDITORIA_E2E_EMPAQUETADA_AUDITORIA
    : process.env.AUDITORIA_E2E_EMPAQUETADA_CONTABILIDAD;
  const app = empaquetada
    ? await electron.launch({
        executablePath: empaquetada,
        args: [`--user-data-dir=${perfil}`],
        cwd: path.dirname(empaquetada),
        env: { ...process.env, AUDITORIA_E2E: "1" },
        timeout: 60_000,
      })
    : await electron.launch({
        args: [`--user-data-dir=${perfil}`, "electron/main.cjs"],
        cwd: ESCRITORIO,
        env: { ...process.env, AUDITORIA_E2E: "1", AUDITORIA_PRODUCTO: producto },
        timeout: 60_000,
      });
  const page = await app.firstWindow({ timeout: 30_000 });
  return { app, page };
}

async function entrar(page: Page, email: string, password: string, servidor: string, datos: DatosE2E): Promise<void> {
  await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
  const campoServidor = page.getByLabel("Servidor");
  if (!(await campoServidor.isVisible())) {
    await page.locator("summary", { hasText: "Soporte técnico" }).click();
  }
  await campoServidor.fill(servidor);
  await page.getByLabel("Correo de tu cuenta base").fill(email);
  await page.getByLabel("Contraseña").fill(password);
  await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(datos, email)));
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.locator("nav.nav")).toBeVisible({ timeout: 20_000 });
}

async function irABoveda(page: Page): Promise<void> {
  await page.locator("nav.nav button.nav-item", { hasText: "Bóveda e.firma" }).click();
  await expect(page.locator(".principal header h1")).toHaveText("Bóveda de e.firma", { timeout: 15_000 });
}

async function simularDialogo(app: ElectronApplication, archivo: string): Promise<void> {
  await app.evaluate(({ dialog }, ruta) => {
    (dialog as unknown as { showOpenDialog: () => Promise<unknown> }).showOpenDialog = async () => ({
      canceled: false,
      filePaths: [ruta],
    });
  }, archivo);
}

async function cerrarApps(): Promise<void> {
  if (app1) {
    await app1.close().catch(() => undefined);
    app1 = null;
  }
  if (app2) {
    await app2.close().catch(() => undefined);
    app2 = null;
  }
}

test.beforeAll(() => {
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "h5f5-e2e-"));
});

test("H5-F5: Contabilidad CFDI también carga y reemplaza la e.firma desde el escritorio", async () => {
  const producto: Producto = "contabilidad";
  const servidor = servidorDe(producto);
  await verificarServicio(servidor, producto);
  const datos = prepararProducto(producto);
  const password = randomBytes(12).toString("hex");
  const titular = "TITULAR CONTABILIDAD H5F5";
  const certs = generarCertificados(datos.rfc, password, perfilTemporal, titular);
  try {
    const primera = await abrirApp("contab-fiscalista", producto);
    app1 = primera.app;
    const page1 = primera.page;
    await entrar(page1, datos.usuarios.fiscalista, datos.password, servidor, datos);
    await irABoveda(page1);
    await expect(page1.getByRole("button", { name: "Elegir .cer", exact: true })).toBeVisible();

    await simularDialogo(app1, certs.cer);
    await page1.getByRole("button", { name: "Elegir .cer", exact: true }).click();
    await simularDialogo(app1, certs.key);
    await page1.getByRole("button", { name: "Elegir .key", exact: true }).click();
    await page1.getByLabel("Contraseña de la llave .key").fill(password);
    await expect(page1.getByText(/Huella de los archivos:/)).toBeVisible();
    await page1.getByRole("button", { name: "Solicitar autorización", exact: true }).click();
    await expect(page1.getByText("Solicitud creada. Escribe tu código MFA para confirmarla.")).toBeVisible();
    await page1.getByLabel("Tu código MFA para confirmar la solicitud").fill(codigoTotp(secretoMfa(datos, datos.usuarios.fiscalista)));
    await page1.getByRole("button", { name: "Confirmar mi solicitud", exact: true }).click();
    await expect(page1.getByText("Esperando aprobación de otro administrador", { exact: true })).toBeVisible({ timeout: 15_000 });

    const segunda = await abrirApp("contab-admin2", producto);
    app2 = segunda.app;
    const page2 = segunda.page;
    await entrar(page2, datos.usuarios.administrador2, datos.password, servidor, datos);
    await irABoveda(page2);
    await expect(page2.getByText("Aprobaciones de e.firma pendientes")).toBeVisible();
    await page2.getByLabel("Tu código MFA para aprobar").fill(codigoTotp(secretoMfa(datos, datos.usuarios.administrador2)));
    await page2.getByRole("button", { name: "Aprobar con mi MFA", exact: true }).click();
    await expect(page2.getByText("Solicitud aprobada. La persona solicitante ya puede cargar la e.firma.")).toBeVisible({ timeout: 15_000 });
    await segunda.app.close().catch(() => undefined);
    app2 = null;

    await expect(page1.getByText("Aprobada; lista para cargar la e.firma", { exact: false }).first()).toBeVisible({ timeout: 20_000 });
    await page1.getByRole("button", { name: "Cargar e.firma", exact: true }).click();
    await expect(page1.getByText("e.firma cifrada y guardada en la bóveda. El formulario se limpió.")).toBeVisible({ timeout: 20_000 });
    await expect(page1.getByText(titular, { exact: true })).toBeVisible();
    await expect(page1.getByLabel("Contraseña de la llave .key")).toHaveValue("");

    const carpetaResultados = path.join(ESCRITORIO, "e2e", "resultados");
    fs.mkdirSync(carpetaResultados, { recursive: true });
    await page1.screenshot({ path: path.join(carpetaResultados, "h5-f5-efirma-contabilidad.png"), fullPage: true });
  } finally {
    await cerrarApps();
    try {
      python("limpiar", ["--rfc", datos.rfc], producto);
    } catch {
      /* limpieza best-effort */
    }
  }
});

test("H5-F5: dos personas cargan la e.firma desde el escritorio y el formulario se limpia", async () => {
  const producto: Producto = "auditoria";
  const servidor = servidorDe(producto);
  await verificarServicio(servidor, producto);
  const datos = prepararProducto(producto);
  const password = randomBytes(12).toString("hex");
  const certs = generarCertificados(datos.rfc, password, perfilTemporal);
  try {
    const primera = await abrirApp("fiscalista", producto);
    app1 = primera.app;
    const page1 = primera.page;
    await entrar(page1, datos.usuarios.fiscalista, datos.password, servidor, datos);
    await irABoveda(page1);

    await expect(page1.getByRole("button", { name: "Elegir .cer", exact: true })).toBeVisible();

    await simularDialogo(app1, certs.cer);
    await page1.getByRole("button", { name: "Elegir .cer", exact: true }).click();
    await expect(page1.getByText("empresa_prueba.cer", { exact: false })).toBeVisible();
    await simularDialogo(app1, certs.key);
    await page1.getByRole("button", { name: "Elegir .key", exact: true }).click();
    await expect(page1.getByText("empresa_prueba.key", { exact: false })).toBeVisible();

    const campoPassword = page1.getByLabel("Contraseña de la llave .key");
    await expect(campoPassword).toHaveAttribute("type", "password");
    await campoPassword.fill(password);
    await expect(page1.getByText(/Huella de los archivos:/)).toBeVisible();

    // La contraseña y los archivos no se escriben en almacenamiento local.
    const almacenamiento = await page1.evaluate(() => JSON.stringify(window.localStorage));
    expect(almacenamiento).not.toContain(password);
    const configJson = fs.readFileSync(path.join(perfilTemporal, "fiscalista", "config.json"), "utf8");
    expect(configJson).not.toContain(password);

    await page1.getByRole("button", { name: "Solicitar autorización", exact: true }).click();
    await expect(page1.getByText("Solicitud creada. Escribe tu código MFA para confirmarla.")).toBeVisible();
    const campoSolicitante = page1.getByLabel("Tu código MFA para confirmar la solicitud");
    await campoSolicitante.fill(codigoTotp(secretoMfa(datos, datos.usuarios.fiscalista)));
    await page1.getByRole("button", { name: "Confirmar mi solicitud", exact: true }).click();
    await expect(page1.getByText("Esperando aprobación de otro administrador", { exact: true })).toBeVisible({ timeout: 15_000 });

    // Otra persona administradora, en su propia sesión y perfil, aprueba con MFA.
    const segunda = await abrirApp("admin2", producto);
    app2 = segunda.app;
    const page2 = segunda.page;
    await entrar(page2, datos.usuarios.administrador2, datos.password, servidor, datos);
    await irABoveda(page2);
    await expect(page2.getByText("Aprobaciones de e.firma pendientes")).toBeVisible();
    await expect(page2.getByText(datos.usuarios.fiscalista, { exact: false }).first()).toBeVisible();
    const campoAprobador = page2.getByLabel("Tu código MFA para aprobar");
    await campoAprobador.fill(codigoTotp(secretoMfa(datos, datos.usuarios.administrador2)));
    await page2.getByRole("button", { name: "Aprobar con mi MFA", exact: true }).click();
    await expect(page2.getByText("Solicitud aprobada. La persona solicitante ya puede cargar la e.firma.")).toBeVisible({ timeout: 15_000 });
    await segunda.app.close().catch(() => undefined);
    app2 = null;

    // La primera sesión detecta la aprobación y carga la e.firma.
    await expect(page1.getByText("Aprobada; lista para cargar la e.firma", { exact: false }).first()).toBeVisible({ timeout: 20_000 });
    await page1.getByRole("button", { name: "Cargar e.firma", exact: true }).click();
    await expect(page1.getByText("e.firma cifrada y guardada en la bóveda. El formulario se limpió.")).toBeVisible({ timeout: 20_000 });
    await expect(page1.getByText(datos.rfc, { exact: true })).toBeVisible();
    await expect(page1.getByText("TITULAR E2E PRUEBA H5F5", { exact: true })).toBeVisible();
    await expect(page1.getByLabel("Contraseña de la llave .key")).toHaveValue("");
    await expect(page1.getByRole("button", { name: "Elegir .cer", exact: true })).toBeVisible();
    await expect(page1.getByRole("button", { name: "Elegir .key", exact: true })).toBeVisible();

    const confDespues = fs.readFileSync(path.join(perfilTemporal, "fiscalista", "config.json"), "utf8");
    expect(confDespues).not.toContain(password);
    expect(confDespues).not.toContain(certs.cer);
    const almacenamientoDespues = await page1.evaluate(() => JSON.stringify(window.localStorage));
    expect(almacenamientoDespues).not.toContain(password);

    const carpetaResultados = path.join(ESCRITORIO, "e2e", "resultados");
    fs.mkdirSync(carpetaResultados, { recursive: true });
    await page1.screenshot({ path: path.join(carpetaResultados, "h5-f5-efirma-escritorio.png"), fullPage: true });

    // Cancelar limpia los archivos y la contraseña en memoria.
    await simularDialogo(app1, certs.cer);
    await page1.getByRole("button", { name: "Elegir .cer", exact: true }).click();
    await simularDialogo(app1, certs.key);
    await page1.getByRole("button", { name: "Elegir .key", exact: true }).click();
    await page1.getByLabel("Contraseña de la llave .key").fill(randomBytes(9).toString("hex"));
    await page1.getByRole("button", { name: "Cancelar y limpiar", exact: true }).click();
    await expect(page1.getByLabel("Contraseña de la llave .key")).toHaveValue("");
    await expect(page1.getByRole("button", { name: "Elegir .cer", exact: true })).toBeVisible();
    await expect(page1.getByRole("button", { name: "Elegir .key", exact: true })).toBeVisible();
  } finally {
    await cerrarApps();
    try {
      python("limpiar", ["--rfc", datos.rfc], producto);
    } catch {
      /* limpieza best-effort */
    }
  }
});

test.afterAll(() => {
  try {
    if (app1) app1.close().catch(() => undefined);
    if (app2) app2.close().catch(() => undefined);
  } finally {
    if (perfilTemporal) fs.rmSync(perfilTemporal, { recursive: true, force: true });
  }
});
