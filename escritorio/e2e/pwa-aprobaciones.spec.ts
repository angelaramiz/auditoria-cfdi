import { test, expect, chromium } from "@playwright/test";
import { createHmac } from "node:crypto";
import { spawnSync } from "node:child_process";
import path from "node:path";

const ESCRITORIO = path.resolve(__dirname, "..");
const REPO = path.resolve(ESCRITORIO, "..");
const BASE = process.env.AUDITORIA_PWA_BASE || "http://localhost:8080";
const PYTHON =
  process.env.AUDITORIA_PYTHON ||
  (process.platform === "win32"
    ? path.join(REPO, ".venv", "Scripts", "python.exe")
    : path.join(REPO, ".venv", "bin", "python"));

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

async function api(
  ruta: string,
  opciones: { method?: string; body?: unknown; token?: string } = {},
): Promise<{ status: number; data: any }> {
  const headers: Record<string, string> = {};
  if (opciones.body !== undefined) headers["Content-Type"] = "application/json";
  if (opciones.token) headers.Authorization = "Bearer " + opciones.token;
  const resp = await fetch(BASE + ruta, {
    method: opciones.method || "GET",
    headers,
    body: opciones.body !== undefined ? JSON.stringify(opciones.body) : undefined,
  });
  let data: any = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  return { status: resp.status, data };
}

test("PWA de aprobaciones: la solicitud de login llega en tiempo real y se aprueba con la passkey del teléfono", async () => {
  test.setTimeout(180_000);
  const email = `pwa.${Date.now()}.${Math.floor(Math.random() * 10000)}@e2e.mx`;
  const password = "Prueba-PWA-2026!";

  // 1. Cuenta base con MFA activo y sin empresa: la PWA abre en "sin acceso" con Seguridad y Dispositivo de confianza.
  const reg = await api("/api/v1/cuenta/registro", { method: "POST", body: { email, nombre: "Ana PWA", password } });
  expect(reg.status, JSON.stringify(reg.data)).toBe(201);
  const inicio = await api("/api/v1/cuenta/mfa/iniciar", { method: "POST", token: reg.data.token });
  expect(inicio.status, JSON.stringify(inicio.data)).toBe(200);
  const secretoMfa = String(inicio.data.secreto);
  const activar = await api("/api/v1/cuenta/mfa/activar", {
    method: "POST",
    token: reg.data.token,
    body: { codigo: codigoTotp(secretoMfa) },
  });
  expect(activar.status, JSON.stringify(activar.data)).toBe(200);

  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    const errores: string[] = [];
    page.on("pageerror", (error) => errores.push(String(error)));

    // Autenticador virtual: hace de passkey del teléfono de confianza (huella/PIN simulado).
    const cdp = await context.newCDPSession(page);
    await cdp.send("WebAuthn.enable" as any, {} as any);
    const agregado = (await cdp.send("WebAuthn.addVirtualAuthenticator" as any, {
      options: {
        protocol: "ctap2",
        transport: "internal",
        hasResidentKey: true,
        hasUserVerification: true,
        isUserVerified: true,
        automaticPresenceSimulation: true,
      },
    } as any)) as { authenticatorId: string };
    expect(agregado.authenticatorId).toBeTruthy();

    // 2. Login en la PWA (correo, contraseña y código TOTP) con sesión persistente.
    await page.goto(BASE + "/aprobaciones/");
    await expect(page.getByLabel("Mantener la sesión iniciada en este dispositivo")).toBeChecked();
    await page.getByLabel("Correo de tu cuenta base").fill(email);
    await page.getByLabel("Contraseña").fill(password);
    await page.getByLabel(/Código de tu app autenticadora/).fill(codigoTotp(secretoMfa));
    await page.getByRole("button", { name: "Entrar con correo", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Hola, Ana PWA" })).toBeVisible({ timeout: 15000 });
    await expect(page.getByText("Este servicio aún no está habilitado para tu cuenta")).toBeVisible();

    // 3. Vincular este teléfono como dispositivo de confianza con una passkey real (autenticador virtual).
    await page.getByPlaceholder(/Nombre de este teléfono/).fill("Teléfono PWA E2E");
    await page.getByRole("button", { name: "Generar enlace" }).click();
    await expect(page.getByText("Enlace listo para «Teléfono PWA E2E»")).toBeVisible({ timeout: 10000 });
    // Abre el enlace en esta misma PWA y, ya en la pantalla de vincular, confirma con la passkey.
    await page.getByRole("button", { name: "Vincular con biometría o passkey" }).click();
    await expect(page.getByRole("heading", { name: "Vincular este teléfono" })).toBeVisible({ timeout: 10000 });
    await expect(page.getByText("Teléfono PWA E2E")).toBeVisible();
    await page.getByRole("button", { name: "Vincular con biometría o passkey" }).click();
    await expect(page.getByText("Teléfono vinculado como dispositivo de confianza.")).toBeVisible({ timeout: 15000 });
    await expect(page.getByRole("heading", { name: "Hola, Ana PWA" })).toBeVisible({ timeout: 15000 });

    // 3b. La sesión es persistente: al recargar la PWA entra directo, sin correo ni contraseña.
    await page.reload();
    await expect(page.getByRole("heading", { name: "Hola, Ana PWA" })).toBeVisible({ timeout: 15000 });
    await expect(page.getByLabel("Correo de tu cuenta base")).toHaveCount(0);

    // 3c. Sin cookie de sesión, se entra solo con la passkey descubrible, sin escribir correo ni contraseña.
    await page.context().clearCookies();
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    await expect(page.getByRole("button", { name: "Entrar con passkey" })).toBeVisible({ timeout: 10000 });
    await expect(page.getByLabel("Correo de tu cuenta base")).toHaveValue("");
    await page.getByRole("button", { name: "Entrar con passkey" }).click();
    await expect(page.getByRole("heading", { name: "Hola, Ana PWA" })).toBeVisible({ timeout: 15000 });
    await expect(page.getByLabel("Contraseña")).toHaveCount(0);
    const tokenGuardado = await page.evaluate(() => localStorage.getItem("aprobaciones_cuenta_token"));
    expect(tokenGuardado).toBeNull();
    const tokenEmpresa = await page.evaluate(() => localStorage.getItem("aprobaciones_token"));
    expect(tokenEmpresa).toBeNull();

    // 4. El escritorio pide la passkey del móvil escribiendo solo el correo (flujo sin QR).
    const solicitud = await api("/api/v1/cuenta/escritorio/solicitud-movil", {
      method: "POST",
      body: { email, nombre_equipo: "PC E2E Tiempo Real", plataforma: "Windows", base_url: BASE },
    });
    expect(solicitud.status, JSON.stringify(solicitud.data)).toBe(201);
    const { codigo, secreto } = solicitud.data as { codigo: string; secreto: string };

    // 5. La PWA recibe la solicitud en tiempo real: aparece la tarjeta sin abrir ningún enlace ?escritorio=.
    const tarjeta = page.locator("section.tarjeta-movil");
    await expect(tarjeta).toBeVisible({ timeout: 8000 });
    await expect(tarjeta).toContainText("PC E2E Tiempo Real quiere entrar a Auditoría CFDI");
    await expect(tarjeta).toContainText("Iniciar sesión en el escritorio");
    expect(page.url()).not.toContain("escritorio=");

    // 6. Aprobar en la PWA con la passkey del dispositivo de confianza.
    await tarjeta.getByRole("button", { name: "Aprobar con biometría o passkey" }).click();
    await expect(page.getByText("Acceso aprobado. El escritorio ya puede entrar.")).toBeVisible({ timeout: 15000 });
    await expect(page.locator("section.tarjeta-movil")).toHaveCount(0);

    // 7. El escritorio recoge la sesión aprobada con su secreto.
    const resultado = await api(`/api/v1/cuenta/escritorio/solicitudes/${encodeURIComponent(codigo)}/resultado`, {
      method: "POST",
      body: { secreto },
    });
    expect(resultado.status, JSON.stringify(resultado.data)).toBe(200);
    expect(resultado.data.estado).toBe("aprobado");
    expect(resultado.data.token).toBeTruthy();
    const yo = await api("/api/v1/cuenta/yo", { token: resultado.data.token });
    expect(yo.status).toBe(200);
    expect(yo.data.cuenta.email).toBe(email);

    // 8. La solicitud ya no queda pendiente para otra PWA de la misma cuenta.
    const pend = await api("/api/v1/cuenta/eventos/pendientes", { token: reg.data.token });
    expect(pend.status).toBe(200);
    expect(pend.data.solicitudes.some((s: any) => s.codigo === codigo)).toBe(false);

    // 9. El enlace del QR (?escritorio=) sigue funcionando como respaldo.
    const solicitudQr = await api("/api/v1/cuenta/escritorio/solicitud-movil", {
      method: "POST",
      body: { email, nombre_equipo: "PC E2E Con QR", plataforma: "Windows", base_url: BASE },
    });
    expect(solicitudQr.status, JSON.stringify(solicitudQr.data)).toBe(201);
    await page.goto(`${BASE}/aprobaciones/?escritorio=${encodeURIComponent(solicitudQr.data.codigo)}`);
    await expect(page.getByRole("heading", { name: "Aprobar acceso en el escritorio" })).toBeVisible({ timeout: 10000 });
    await expect(page.getByText("PC E2E Con QR")).toBeVisible();
    await page.getByRole("button", { name: "Aprobar con biometría o passkey" }).click();
    await expect(page.getByText("Listo. Acceso aprobado.")).toBeVisible({ timeout: 15000 });
    const resultadoQr = await api(`/api/v1/cuenta/escritorio/solicitudes/${encodeURIComponent(solicitudQr.data.codigo)}/resultado`, {
      method: "POST",
      body: { secreto: solicitudQr.data.secreto },
    });
    expect(resultadoQr.status, JSON.stringify(resultadoQr.data)).toBe(200);
    expect(resultadoQr.data.estado).toBe("aprobado");

    expect(errores, "sin errores no capturados en la PWA").toEqual([]);
  } finally {
    await browser.close().catch(() => undefined);
    spawnSync(PYTHON, [path.join(ESCRITORIO, "e2e", "preparar.py"), "borrar-cuenta", "--email", email], {
      cwd: REPO,
      encoding: "utf8",
      env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
    });
  }
});
