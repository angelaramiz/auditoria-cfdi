import { test, expect } from "@playwright/test";
import { _electron as electron, type ElectronApplication, type Page } from "playwright";
import { spawnSync } from "node:child_process";
import { createHmac } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const ESCRITORIO = path.resolve(__dirname, "..");
const REPO = path.resolve(ESCRITORIO, "..");
const COL = {
  fecha: 0,
  tipo: 1,
  emisor: 2,
  cliente: 3,
  rfcEmisor: 4,
  lado: 5,
  uuid: 6,
  subtotal: 7,
  iva: 8,
  total: 9,
  moneda: 10,
  metodoPago: 11,
  cuenta: 12,
  estatusSat: 13,
  estado: 14,
  fuente: 15,
  verdad: 16,
  bloqueos: 17,
  hallazgos: 18,
  segundaRevision: 19,
  aviso: 20,
} as const;
const SERVIDOR = process.env.AUDITORIA_E2E_SERVIDOR || "http://127.0.0.1:8080";
const PYTHON =
  process.env.AUDITORIA_PYTHON ||
  (process.platform === "win32"
    ? path.join(REPO, ".venv", "Scripts", "python.exe")
    : path.join(REPO, ".venv", "bin", "python"));

type FilaSembrada = {
  uuid: string;
  fecha: string;
  tipo: string;
  emisor: string;
  rfc_emisor: string;
  moneda: string;
  total: string;
  estado: string;
};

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

let datos: DatosPrueba;
let perfilTemporal: string;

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
  const alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  let sufijo = "";
  for (let i = 0; i < 2; i += 1) sufijo += alfabeto[Math.floor(Math.random() * alfabeto.length)];
  sufijo += String(Math.floor(Math.random() * 10));
  return `ZZA${aa}${mm}${dd}${sufijo}`;
}

function centavos(valor: string): number {
  return Math.round(Number(valor) * 100);
}

function sumaCentavos(valores: string[]): number {
  return valores.reduce((total, valor) => total + centavos(valor), 0);
}

function formatearCentavos(valor: number): string {
  const signo = valor < 0 ? "-" : "";
  const absoluto = Math.abs(valor);
  return `${signo}${Math.floor(absoluto / 100)}.${String(absoluto % 100).padStart(2, "0")}`;
}

async function entrar(page: Page, email: string, password: string): Promise<void> {
  await expect(page.getByRole("button", { name: "Entrar", exact: true })).toBeVisible({ timeout: 20_000 });
  const campoServidor = page.getByLabel("Servidor");
  if (!(await campoServidor.isVisible())) {
    await page.locator("summary", { hasText: "Soporte técnico" }).click();
  }
  await campoServidor.fill(SERVIDOR);
  await page.getByLabel("Correo de tu cuenta base").fill(email);
  await page.getByLabel("Contraseña").fill(password);
  await page.getByLabel("Código MFA").fill(codigoTotp(secretoMfa(email)));
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.locator("h1")).toHaveText("Bandeja de facturas", { timeout: 20_000 });
}

async function irASeccion(page: Page, etiquetaNav: string, titulo: string): Promise<void> {
  await page.locator("nav.nav button.nav-item", { hasText: etiquetaNav }).click();
  await expect(page.locator(".principal header h1")).toHaveText(titulo, { timeout: 15_000 });
}

async function revisarPieMovil(page: Page, selectorEnvoltura: string) {
  return page.evaluate((selector) => {
    const envoltura = document.querySelector(selector) as HTMLElement;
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
  }, selectorEnvoltura);
}

function esperarPieMovilLegible(revisado: Awaited<ReturnType<typeof revisarPieMovil>>): void {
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
    throw new Error(`La API no responde en ${SERVIDOR}. Levanta los servicios locales antes de las E2E.`);
  }
  if (!fs.existsSync(PYTHON)) {
    throw new Error(`No se encontro el Python del proyecto en ${PYTHON}. Configura AUDITORIA_PYTHON.`);
  }
  perfilTemporal = fs.mkdtempSync(path.join(os.tmpdir(), "auditoria-h4f2-e2e-"));
  const rfc = rfcUnico();
  datos = python("preparar", [
    "--rfc", rfc,
    "--nombre", `Prueba E2E H4-F2 ${rfc}`,
    "--fixture", path.join(perfilTemporal, "pue_h4f2.xml"),
  ]) as DatosPrueba;
});

test.afterAll(async () => {
  try {
    if (datos?.rfc) python("limpiar", ["--rfc", datos.rfc]);
  } catch (error) {
    console.error(`No se pudo limpiar la empresa E2E ${datos?.rfc}: ${String(error)}`);
  }
  if (perfilTemporal) fs.rmSync(perfilTemporal, { recursive: true, force: true });
});

test("H4-F2: hojas con encabezado y totales fijos, filtros, orden y colores con texto", async () => {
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
    await entrar(page, datos.usuarios.administrador, datos.password);

    let sembradas: FilaSembrada[] = [];
    await test.step("carga la factura base y siembra filas sintéticas variadas", async () => {
      await irASeccion(page, "Cargar archivo", "Cargar archivos");
      await page.locator('input[type="file"]').setInputFiles(datos.fixture.ruta);
      await expect(page.locator(".aviso-info").filter({ hasText: "1 archivo(s) en cola" })).toBeVisible({ timeout: 15_000 });
      const tarjeta = page.locator(".trabajo-card").filter({ hasText: datos.fixture.nombre });
      await expect(tarjeta).toBeVisible({ timeout: 15_000 });
      await expect(tarjeta.getByText("terminado", { exact: true })).toBeVisible({ timeout: 90_000 });
      await tarjeta.getByRole("button", { name: /Ver en bandeja/ }).click();
      await expect(page.locator(".principal header h1")).toHaveText("Bandeja de facturas");
      const filas = page.locator("section.facturas-panel table.hoja-calculo tbody tr");
      await expect(filas.filter({ hasText: "NUBE DIGITAL SA DE CV" })).toBeVisible({ timeout: 20_000 });
      await expect(page.locator(".hoja-resumen-totales")).toContainText("Ingresos (I): 1160.00");
      await expect(page.locator("nav.nav").getByRole("button", { name: "Excepciones", exact: true })).toHaveCount(0);
      await expect(page.locator("nav.nav").getByRole("button", { name: "Fuente de verdad", exact: true })).toHaveCount(0);
      await expect(page.getByRole("button", { name: /^Excepciones por atender/ })).toBeVisible();
      await expect(page.locator("details.fuente-verdad-periodo > summary")).toContainText("Fuente de verdad del periodo");

      const sembrar = python("sembrar-hoja", [
        "--rfc", datos.rfc,
        "--base-uuid", datos.fixture.uuid,
        "--cantidad", "18",
      ]);
      sembradas = sembrar.filas as FilaSembrada[];
      await page.locator(".principal header").getByRole("button", { name: "Actualizar" }).click();
      await expect(filas).toHaveCount(19, { timeout: 20_000 });
    });

    const filasEsperadas = (estadoFiltro?: string, monedaFiltro?: string) => {
      const base = [{ tipo: "I", moneda: "MXN", total: "1160.00", estado: "EXCEPCION" }];
      const clones = sembradas.map((fila) => ({ tipo: fila.tipo, moneda: fila.moneda, total: fila.total, estado: fila.estado }));
      return [...base, ...clones].filter(
        (fila) => (!estadoFiltro || fila.estado === estadoFiltro) && (!monedaFiltro || fila.moneda === monedaFiltro),
      );
    };
    const montoMxnCategoria = (tipo: "I" | "E", estadoFiltro?: string) =>
      formatearCentavos(
        sumaCentavos(
          filasEsperadas(estadoFiltro)
            .filter((fila) => fila.tipo === tipo && fila.moneda === "MXN")
            .map((fila) => fila.total),
        ),
      );

    const filasFacturas = page.locator("section.facturas-panel table.hoja-calculo tbody tr");
    const totalesResumen = page.locator("section.facturas-panel .hoja-resumen-totales");

    await test.step("encabezado, filtros y totales quedan fijos al hacer scroll", async () => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.waitForTimeout(200);
      await expect(page.locator("section.facturas-panel thead tr.hoja-etiquetas")).toContainText("Lado");
      await expect(page.locator("section.facturas-panel thead tr.hoja-etiquetas")).toContainText("Segunda revisión");
      for (const visible of ["Cliente", "Subtotal", "IVA", "Método de pago", "Cuenta", "Fuente de verdad"]) {
        await expect(page.locator("section.facturas-panel thead tr.hoja-etiquetas")).toContainText(visible);
      }
      const filaBaseColumnas = filasFacturas.filter({ hasText: "NUBE DIGITAL SA DE CV" }).first();
      await expect(filaBaseColumnas.locator("td").nth(COL.cliente)).toContainText("GRUPO HALCON SA DE CV");
      await expect(filaBaseColumnas.locator("td").nth(COL.subtotal)).toHaveText("1000.00");
      await expect(filaBaseColumnas.locator("td").nth(COL.iva)).toHaveText("160.00");
      await expect(filaBaseColumnas.locator("td").nth(COL.total)).toHaveText("1160.00");
      await expect(filaBaseColumnas.locator("td").nth(COL.metodoPago)).toHaveText("PUE");
      await expect(filaBaseColumnas.locator("td").nth(COL.cuenta)).not.toBeEmpty();
      await expect(totalesResumen).toContainText("Segunda revisión: Sí");
      await expect(totalesResumen).toContainText("Recibidas por la empresa");
      await expect(totalesResumen).toContainText(`Ingresos (I): ${montoMxnCategoria("I")}`);
      await expect(totalesResumen).toContainText(`Notas de crédito (E): ${montoMxnCategoria("E")}`);
      await expect(totalesResumen).toContainText("no hay una cifra neta única");
      await expect(totalesResumen).toContainText("4 factura(s) en otra moneda se cuentan aparte");
      await expect(totalesResumen).not.toContainText("Total MXN:");
      const pegado = await page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        const etiqueta = envoltura.querySelector("thead tr.hoja-etiquetas th:nth-child(2)") as HTMLElement;
        const filtro = envoltura.querySelector("thead tr.hoja-filtros input") as HTMLElement;
        const pie = envoltura.querySelector("tfoot td") as HTMLElement;
        const fija = envoltura.querySelector("tbody td.hoja-col-fija") as HTMLElement;
        const numero = envoltura.querySelector("thead tr.hoja-etiquetas th.hoja-esquina") as HTMLElement;
        envoltura.scrollTop = envoltura.scrollHeight;
        const marco = envoltura.getBoundingClientRect();
        const cabecera = etiqueta.getBoundingClientRect();
        const control = filtro.getBoundingClientRect();
        const totales = pie.getBoundingClientRect();
        const posicionFija = getComputedStyle(fija).position;
        envoltura.scrollLeft = envoltura.scrollWidth;
        const fijaDespues = fija.getBoundingClientRect();
        const numeroDespues = numero.getBoundingClientRect();
        const etiquetaDespues = etiqueta.getBoundingClientRect();
        const marcoHorizontal = envoltura.getBoundingClientRect();
        const desplazamientoHorizontal = envoltura.scrollLeft;
        const textoFecha = etiqueta.textContent || "";
        const anchoFecha = etiquetaDespues.width;
        envoltura.scrollLeft = 0;
        return {
          desplazado: envoltura.scrollTop,
          recorrible: envoltura.scrollHeight > envoltura.clientHeight,
          marcoArriba: marco.top,
          marcoAbajo: marco.bottom,
          cabeceraArriba: cabecera.top,
          cabeceraAbajo: cabecera.bottom,
          controlArriba: control.top,
          controlAbajo: control.bottom,
          totalesArriba: totales.top,
          totalesAbajo: totales.bottom,
          posicionCabecera: getComputedStyle(etiqueta).position,
          posicionFiltro: getComputedStyle(filtro.closest("th") as HTMLElement).position,
          posicionTotales: getComputedStyle(pie).position,
          posicionFija,
          fijaIzquierda: fijaDespues.left - marcoHorizontal.left,
          numeroDerecha: numeroDespues.right - marcoHorizontal.left,
          fechaIzquierda: etiquetaDespues.left - marcoHorizontal.left,
          fechaAncho: anchoFecha,
          textoFecha,
          desplazamientoHorizontal,
        };
      });
      expect(pegado.recorrible).toBe(true);
      expect(pegado.desplazado).toBeGreaterThan(0);
      expect(pegado.posicionCabecera).toBe("sticky");
      expect(pegado.posicionFiltro).toBe("sticky");
      expect(pegado.posicionTotales).toBe("sticky");
      expect(pegado.posicionFija).toBe("sticky");
      expect(pegado.cabeceraArriba).toBeGreaterThanOrEqual(pegado.marcoArriba - 1);
      expect(pegado.cabeceraAbajo).toBeLessThanOrEqual(pegado.marcoAbajo);
      expect(pegado.controlArriba).toBeGreaterThanOrEqual(pegado.marcoArriba - 1);
      expect(pegado.controlAbajo).toBeLessThanOrEqual(pegado.marcoAbajo);
      expect(pegado.totalesArriba).toBeGreaterThanOrEqual(pegado.marcoArriba - 1);
      expect(pegado.totalesAbajo).toBeLessThanOrEqual(pegado.marcoAbajo + 1);
      expect(pegado.desplazamientoHorizontal).toBeGreaterThan(0);
      expect(pegado.numeroDerecha).toBeGreaterThan(30);
      expect(pegado.fechaIzquierda).toBeGreaterThanOrEqual(pegado.numeroDerecha - 1);
      expect(pegado.fijaIzquierda).toBeGreaterThanOrEqual(pegado.numeroDerecha - 1);
      expect(pegado.fechaAncho).toBeGreaterThanOrEqual(80);
      expect(pegado.fechaAncho).toBeLessThanOrEqual(150);
      expect(pegado.textoFecha).toContain("Fecha");
      await page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        envoltura.scrollTop = 0;
        envoltura.scrollLeft = 0;
      });
    });

    await test.step("el pie fijo mantiene todos los totales dentro del ancho visible al inicio y al final del recorrido", async () => {
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForTimeout(200);
      const revisarPie = async () => page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        const marco = envoltura.getBoundingClientRect();
        const pie = envoltura.querySelector("tfoot .hoja-pie-contenido") as HTMLElement;
        const pieMarco = pie.getBoundingClientRect();
        const categorias = Array.from(pie.querySelectorAll(".totales-categoria")).map((el) => {
          const r = el.getBoundingClientRect();
          return { texto: (el.textContent || "").trim(), izquierda: r.left, derecha: r.right };
        });
        return {
          marcoIzquierda: marco.left,
          marcoDerecha: marco.right,
          pieIzquierdo: pieMarco.left,
          pieDerecho: pieMarco.right,
          categorias,
        };
      });
      await page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        envoltura.scrollLeft = 0;
      });
      const pieInicio = await revisarPie();
      await page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        envoltura.scrollLeft = envoltura.scrollWidth;
      });
      await page.waitForTimeout(100);
      const pieFinal = await revisarPie();
      await page.evaluate(() => {
        const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
        envoltura.scrollLeft = 0;
      });
      for (const medicion of [pieInicio, pieFinal]) {
        expect(medicion.pieIzquierdo).toBeGreaterThanOrEqual(medicion.marcoIzquierda - 1);
        expect(medicion.pieDerecho).toBeLessThanOrEqual(medicion.marcoDerecha + 1);
        expect(medicion.categorias.length).toBeGreaterThanOrEqual(2);
        for (const categoria of medicion.categorias) {
          expect(categoria.izquierda, categoria.texto).toBeGreaterThanOrEqual(medicion.marcoIzquierda - 1);
          expect(categoria.derecha, categoria.texto).toBeLessThanOrEqual(medicion.marcoDerecha + 1);
        }
      }
    });

    await test.step("los estados llevan símbolo y palabra y el estatus SAT no inventa vigencia", async () => {
      const filaBase = filasFacturas.filter({ hasText: "NUBE DIGITAL SA DE CV" }).first();
      const chipBase = filaBase.locator("td").nth(COL.estado).locator(".chip");
      await expect(chipBase).toHaveAttribute("data-tono", "peligro");
      await expect(chipBase.locator(".chip-simbolo")).toHaveText("×");
      await expect(chipBase).toContainText("Excepción");
      const chipSatBase = filaBase.locator("td").nth(COL.estatusSat).locator(".chip");
      await expect(chipSatBase).toHaveAttribute("data-tono", "neutro");
      await expect(chipSatBase.locator(".chip-simbolo")).toHaveText("–");
      await expect(chipSatBase).toContainText("Sin consultar");
      await expect(filaBase.locator("td").nth(COL.estatusSat)).toContainText("Sin consulta al SAT");

      const filaLista = filasFacturas.filter({ hasText: "EMISOR HOJA 01 SA DE CV" });
      const chipLista = filaLista.locator("td").nth(COL.estado).locator(".chip");
      await expect(chipLista).toHaveAttribute("data-tono", "ok");
      await expect(chipLista.locator(".chip-simbolo")).toHaveText("✓");
      await expect(chipLista).toContainText("Listo");

      const filaSin = filasFacturas.filter({ hasText: "EMISOR HOJA 03 SA DE CV" });
      const chipSin = filaSin.locator("td").nth(COL.estado).locator(".chip");
      await expect(chipSin).toHaveAttribute("data-tono", "neutro");
      await expect(chipSin.locator(".chip-simbolo")).toHaveText("–");
      await expect(chipSin).toContainText("Sin auditoría");
    });

    await test.step("filtrar por columna recalcula filas y totales del servidor", async () => {
      await page.getByLabel("Filtrar por Estado").fill("Listo");
      await expect(filasFacturas).toHaveCount(6, { timeout: 20_000 });
      await expect(totalesResumen).toContainText(`Ingresos (I): ${montoMxnCategoria("I", "LISTO")}`);
      await expect(totalesResumen).toContainText(`Notas de crédito (E): ${montoMxnCategoria("E", "LISTO")}`);
      await expect(filasFacturas.first().locator("td").nth(COL.estado).locator(".chip")).toContainText("Listo");
      await page.getByLabel("Filtrar por Estatus SAT").selectOption("Sin consultar");
      await expect(filasFacturas).toHaveCount(6, { timeout: 20_000 });

      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      await page.getByLabel("Filtrar por Moneda").selectOption("USD");
      await expect(filasFacturas).toHaveCount(4, { timeout: 20_000 });
      await expect(totalesResumen).toContainText("Ingresos (I): 0.00");
      await expect(totalesResumen).toContainText("Notas de crédito (E): 0.00");
      await expect(totalesResumen).toContainText("4 factura(s) en otra moneda se cuentan aparte");
      await expect(totalesResumen).not.toContainText("Total MXN:");
      await expect(filasFacturas.first().locator("td").nth(COL.moneda)).toHaveText("USD");

      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      const respuestaPue = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && respuesta.url().includes("col_metodo_pago=PUE"));
      await page.getByLabel("Filtrar por Método de pago").selectOption("PUE");
      await respuestaPue;
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
      for (const texto of await filasFacturas.locator(`td:nth-child(${COL.metodoPago + 2})`).allTextContents()) {
        expect(texto.trim()).toBe("PUE");
      }
      const respuestaPpd = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && respuesta.url().includes("col_metodo_pago=PPD"));
      await page.getByLabel("Filtrar por Método de pago").selectOption("PPD");
      await respuestaPpd;
      await expect(page.locator("section.facturas-panel tbody tr.hoja-vacia")).toContainText("No hay facturas con este filtro.", { timeout: 20_000 });
      const respuestaTodosMetodos = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && !respuesta.url().includes("col_metodo_pago="));
      await page.getByLabel("Filtrar por Método de pago").selectOption("");
      await respuestaTodosMetodos;
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
      const respuestaCliente = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && respuesta.url().includes("col_cliente=GRUPO"));
      await page.getByLabel("Filtrar por Cliente").fill("GRUPO HALCON");
      await respuestaCliente;
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
      const respuestaClienteLimpio = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && !respuesta.url().includes("col_cliente="));
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await respuestaClienteLimpio;
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      const respuestaVerdadParcial = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && respuesta.url().includes("col_verdad=Parcial"));
      await page.getByLabel("Filtrar por Fuente de verdad").selectOption("Parcial");
      await respuestaVerdadParcial;
      await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
      await expect(filasFacturas.first()).toContainText("NUBE DIGITAL SA DE CV");
      await expect(filasFacturas.first().locator("td").nth(COL.verdad).locator(".chip")).toContainText("Parcial");
      const respuestaVerdadContrad = page.waitForResponse((respuesta) => respuesta.url().includes("/api/v1/facturas?") && respuesta.url().includes("col_verdad=Con"));
      await page.getByLabel("Filtrar por Fuente de verdad").selectOption("Con contradicciones");
      await respuestaVerdadContrad;
      await expect(page.locator("section.facturas-panel tbody tr.hoja-vacia")).toContainText("No hay facturas con Fuente de verdad «Con contradicciones»", { timeout: 20_000 });
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      await page.getByLabel("Filtrar por Lado").selectOption("Recibida");
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
      await expect(filasFacturas.first().locator("td").nth(COL.lado)).toHaveText("Recibida");
      await page.getByLabel("Filtrar por Segunda revisión").selectOption("Pendiente");
      await expect(filasFacturas.first().locator("td").nth(COL.segundaRevision)).toContainText("Pendiente", { timeout: 20_000 });
      const textosSegunda = await filasFacturas.locator(`td:nth-child(${COL.segundaRevision + 2})`).allTextContents();
      expect(textosSegunda.length).toBeGreaterThan(0);
      expect(textosSegunda.length).toBeLessThan(19);
      expect(textosSegunda.every((texto) => texto.includes("Pendiente"))).toBe(true);
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      await page.getByLabel("Filtrar por Emisor / Proveedor").fill("EMISOR HOJA 07");
      await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
      await expect(filasFacturas.first()).toContainText("EMISOR HOJA 07 SA DE CV");
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("una ráfaga de teclas en el filtro se agrupa en una consulta", async () => {
      let consultas = 0;
      const escuchar = (peticion: { url: () => string }) => {
        if (peticion.url().includes("/api/v1/facturas?")) consultas += 1;
      };
      page.on("request", escuchar);
      const campo = page.getByLabel("Filtrar por Emisor / Proveedor");
      await campo.click();
      await campo.pressSequentially("EMISOR HOJA 07", { delay: 20 });
      await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
      await page.waitForTimeout(400);
      page.off("request", escuchar);
      expect(consultas).toBeLessThanOrEqual(2);
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("si falla la consulta no quedan filas ni totales del filtro anterior", async () => {
      await page.route("**/api/v1/facturas?*", async (route) => {
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Fallo sintético de prueba" }),
        });
      });
      await page.getByLabel("Filtrar por Emisor / Proveedor").fill("fallo-simulado");
      await expect(page.locator("section.facturas-panel .aviso-error")).toBeVisible({ timeout: 20_000 });
      await expect(totalesResumen).toContainText("Sin totales para este filtro.");
      await expect(page.locator("section.facturas-panel table.hoja-calculo tbody tr.hoja-vacia")).toBeVisible();
      await page.unroute("**/api/v1/facturas?*");
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("la búsqueda y los chips de estado filtran y conservan totales", async () => {


      await page.locator("section.facturas-panel .buscador input").fill("NUBE");
      await page.locator("section.facturas-panel .buscador").getByRole("button", { name: "Buscar", exact: true }).click();
      await expect(filasFacturas).toHaveCount(1, { timeout: 20_000 });
      await expect(filasFacturas.first()).toContainText("NUBE DIGITAL SA DE CV");
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });

      await page.locator("section.facturas-panel .facturas-filtros").getByRole("button", { name: "Con excepción", exact: true }).click();
      await expect(filasFacturas).toHaveCount(7, { timeout: 20_000 });
      await expect(totalesResumen).toContainText(`Ingresos (I): ${montoMxnCategoria("I", "EXCEPCION")}`);
      await expect(totalesResumen).toContainText(`Notas de crédito (E): ${montoMxnCategoria("E", "EXCEPCION")}`);
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("ordenar por cualquier encabezado cambia el orden en servidor", async () => {
      await page.getByRole("button", { name: "Ordenar por Total", exact: true }).click();
      await expect(filasFacturas.first().locator("td").nth(COL.total)).toHaveText("10.00", { timeout: 20_000 });
      const importesAsc = await filasFacturas.locator(`td:nth-child(${COL.total + 2})`).allTextContents();
      const numerosAsc = importesAsc.map((valor) => Number(valor.replace(/,/g, "")));
      expect([...numerosAsc].sort((a, b) => a - b)).toEqual(numerosAsc);

      await page.getByRole("button", { name: "Ordenar por Total", exact: true }).click();
      await expect(filasFacturas.first().locator("td").nth(COL.total)).toHaveText("1800.00", { timeout: 20_000 });
      const importesDesc = await filasFacturas.locator(`td:nth-child(${COL.total + 2})`).allTextContents();
      const numerosDesc = importesDesc.map((valor) => Number(valor.replace(/,/g, "")));
      expect([...numerosDesc].sort((a, b) => b - a)).toEqual(numerosDesc);

      await page.getByRole("button", { name: "Ordenar por Emisor / Proveedor", exact: true }).click();
      await expect(page.locator("table.hoja-calculo thead th[aria-sort='ascending']")).toContainText("Emisor / Proveedor");
      await page.getByRole("button", { name: "Ordenar por Fecha", exact: true }).click();
      await expect(page.locator("table.hoja-calculo thead th[aria-sort='ascending']")).toContainText("Fecha");
      await page.getByRole("button", { name: "Ordenar por Fecha", exact: true }).click();
      await expect(page.locator("table.hoja-calculo thead th[aria-sort='descending']")).toContainText("Fecha");
    });

    await test.step("una fila abre el detalle de la factura y se cierra", async () => {
      await page.locator("section.facturas-panel table.hoja-calculo tbody tr.fila-click")
        .filter({ hasText: "EMISOR HOJA 01 SA DE CV" }).click();
      await expect(page.locator(".drawer")).toBeVisible({ timeout: 15_000 });
      await expect(page.locator(".drawer")).toContainText(sembradas.find((fila) => fila.emisor === "EMISOR HOJA 01 SA DE CV")!.uuid);
      await page.getByRole("button", { name: "Cerrar detalle" }).click();
      await expect(page.locator(".drawer")).toHaveCount(0);
    });

    await test.step("M-1: Regresó a revisión pinta Estado, Fuente y Aviso en rojo en la lista", async () => {
      const manejador = async (route: any) => {
        const respuesta = await route.fetch();
        const json = await respuesta.json();
        const fila = (json.facturas || []).find((f: any) => f.nombre_emisor === "EMISOR HOJA 01 SA DE CV");
        if (fila) {
          fila.estado_auditoria = "EXCEPCION";
          fila.fuente_estado = "revision";
          fila.en_revision_por_bloqueo = true;
          fila.regreso_revision = {
            id: "regreso-prueba",
            origen: "automatico",
            desde: "2026-12-26T12:00:00+00:00",
            estado_anterior: "LISTO",
            bloqueos_detalle: [{ gate: "G3", codigo: "PRUEBA", mensaje: "Bloqueo posterior al LISTO" }],
            aviso: "Regresó a revisión (EXCEPCION) por 1 bloqueo posterior al LISTO.",
          };
        }
        await route.fulfill({ response: respuesta, json });
      };
      await page.route("**/api/v1/facturas?*", manejador);
      await page.getByLabel("Filtrar por Emisor / Proveedor").fill("EMISOR HOJA 01");
      const filaRegreso = filasFacturas.filter({ hasText: "EMISOR HOJA 01 SA DE CV" });
      await expect(filaRegreso).toHaveCount(1, { timeout: 20_000 });
      for (const clave of ["estado", "fuente", "aviso"] as const) {
        const chip = filaRegreso.locator("td").nth(COL[clave]).locator(".chip");
        await expect(chip).toHaveAttribute("data-tono", "peligro");
      }
      await expect(filaRegreso.locator("td").nth(COL.estado)).toContainText("Excepción");
      await expect(filaRegreso.locator("td").nth(COL.fuente)).toContainText("Revisión");
      await expect(filaRegreso.locator("td").nth(COL.aviso)).toContainText("Regresó a revisión");
      await page.unroute("**/api/v1/facturas?*", manejador);
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("O-1: Cambio después del ajuste con bloqueo nuevo y sin regreso sale en rojo en la lista", async () => {
      const manejador = async (route: any) => {
        const respuesta = await route.fetch();
        const json = await respuesta.json();
        const fila = (json.facturas || []).find((f: any) => f.nombre_emisor === "NUBE DIGITAL SA DE CV");
        if (fila) {
          fila.estado_auditoria = "LISTO";
          fila.estado_automatico = "LISTO";
          fila.fuente_estado = "manual";
          fila.regreso_revision = null;
          fila.en_revision_por_bloqueo = false;
          fila.cambio_despues_ajuste = true;
          fila.bloqueos_nuevos_despues_ajuste = 1;
          fila.bloqueos_nuevos_detalle = [{ gate: "G3", codigo: "NUEVO", mensaje: "Bloqueo nuevo posterior al ajuste manual" }];
          fila.aviso_cambio_ajuste = "Hay 1 bloqueo nuevo después del LISTO manual.";
        }
        await route.fulfill({ response: respuesta, json });
      };
      await page.route("**/api/v1/facturas?*", manejador);
      await page.getByLabel("Filtrar por Emisor / Proveedor").fill("NUBE DIGITAL");
      const filaAjuste = filasFacturas.filter({ hasText: "NUBE DIGITAL SA DE CV" });
      await expect(filaAjuste).toHaveCount(1, { timeout: 20_000 });
      const chipAviso = filaAjuste.locator("td").nth(COL.aviso).locator(".chip");
      await expect(chipAviso).toHaveAttribute("data-tono", "peligro");
      await expect(chipAviso).toContainText("Cambio después del ajuste");
      await page.unroute("**/api/v1/facturas?*", manejador);
      await page.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(filasFacturas).toHaveCount(19, { timeout: 20_000 });
    });

    await test.step("responsive 1280 y 430/390 px sin desbordar y con al menos la mitad de la hoja libre", async () => {
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForTimeout(150);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      for (const ancho of [430, 390]) {
        await page.setViewportSize({ width: ancho, height: 900 });
        await page.waitForTimeout(250);
        const medidas = await page.evaluate(() => {
          const envoltura = document.querySelector("section.facturas-panel .hoja-envoltura") as HTMLElement;
          const numero = envoltura.querySelector("thead tr.hoja-etiquetas th.hoja-esquina") as HTMLElement;
          const fija = envoltura.querySelector("tbody td.hoja-col-fija") as HTMLElement;
          const encabezadoFecha = envoltura.querySelector("thead tr.hoja-etiquetas th.hoja-col-fija") as HTMLElement;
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
            tablaScroll: envoltura.scrollWidth,
            tablaVisible: envoltura.clientWidth,
            numeroAncho: numeroMarco.right - marco.left,
            posicionFija: getComputedStyle(fija).position,
            leftCabeceraFecha: getComputedStyle(encabezadoFecha).left,
            pieFijo,
            alturaVisible,
            libreAlto,
          };
        });
        expect(medidas.documento).toBeLessThanOrEqual(medidas.vista + 1);
        expect(medidas.tablaScroll).toBeGreaterThan(medidas.tablaVisible);
        expect(medidas.tablaVisible - medidas.numeroAncho).toBeGreaterThanOrEqual(medidas.tablaVisible / 2);
        expect(medidas.posicionFija).toBe("static");
        expect(medidas.leftCabeceraFecha).toBe("auto");
        expect(medidas.pieFijo).toBe(false);
        expect(medidas.libreAlto).toBeGreaterThanOrEqual(medidas.alturaVisible / 2);
        esperarPieMovilLegible(await revisarPieMovil(page, "section.facturas-panel .hoja-envoltura"));
        await expect(page.locator("section.facturas-panel .hoja-filtros input").first()).toBeVisible();
      }
      await page.setViewportSize({ width: 1280, height: 900 });
    });

    await test.step("Monitoreo: hojas Etapas y CFDI con filtros, orden, totales y recorrido", async () => {
      await irASeccion(page, "Monitoreo por etapa", "Monitoreo por etapa");
      const vista = page.locator(".monitoreo-vista");
      await expect(vista.getByRole("tab", { name: "Etapas", exact: true })).toBeVisible({ timeout: 20_000 });
      const hojaEtapas = vista.locator("table.hoja-calculo");
      await expect(hojaEtapas.locator("tbody tr")).toHaveCount(9, { timeout: 20_000 });
      await expect(hojaEtapas.locator("tfoot")).toContainText("CFDI monitoreadas 19");
      await expect(hojaEtapas.locator("thead tr.hoja-filtros")).toBeVisible();
      await expect(hojaEtapas.locator("thead tr.hoja-etiquetas")).toContainText("Más atrasada");
      await expect(vista.locator(".monitoreo-etapa")).toHaveCount(9);

      await vista.getByRole("tab", { name: "CFDI en etapa", exact: true }).click();
      const hojaCfdi = vista.locator("table.hoja-calculo");
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(19, { timeout: 20_000 });
      await expect(hojaCfdi.locator("thead tr.hoja-etiquetas")).toContainText("Lado");
      await expect(vista.locator(".hoja-resumen-totales")).toContainText("Total filtrado: 19 CFDI");
      await expect(vista.locator(".hoja-resumen-totales")).toContainText("Recibidas por la empresa");
      await expect(vista.locator(".hoja-resumen-totales")).toContainText("no hay una cifra neta única");
      await expect(vista.locator(".hoja-resumen-totales")).toContainText("4 factura(s) en otra moneda se cuentan aparte");

      await vista.locator(".filtros select").nth(1).selectOption("g2");
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(3, { timeout: 20_000 });
      await expect(hojaCfdi.locator("tbody tr").first()).toContainText("G2");
      await expect(hojaCfdi.locator("tbody tr").first().locator(".chip").filter({ hasText: "Atrasada" })).toBeVisible();
      await vista.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(19, { timeout: 20_000 });

      await expect(hojaCfdi.locator("tbody tr").filter({ hasText: "NUBE DIGITAL SA DE CV" }).first().locator("td").nth(7).locator(".chip")).toContainText("Sin consultar");

      await vista.getByLabel("Filtrar por Emisor").fill("EMISOR HOJA 03");
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(1, { timeout: 20_000 });
      const chipTerminada = hojaCfdi.locator("tbody tr").first().locator("td").nth(9).locator(".chip");
      await expect(chipTerminada).toContainText("Terminada");
      await expect(chipTerminada.locator(".chip-simbolo")).toHaveText("✓");
      await expect(chipTerminada).toHaveAttribute("data-tono", "ok");
      await vista.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(19, { timeout: 20_000 });

      await vista.getByRole("button", { name: "Ordenar por Total", exact: true }).click();
      await expect(hojaCfdi.locator("tbody tr").first().locator("td").nth(5)).toHaveText("10.00", { timeout: 20_000 });
      await hojaCfdi.locator("tbody tr").filter({ hasText: "EMISOR HOJA 02 SA DE CV" }).click();
      await expect(vista.locator(".panel-recorrido")).toBeVisible({ timeout: 20_000 });
      await expect(vista.locator(".panel-recorrido")).toContainText(sembradas.find((fila) => fila.emisor === "EMISOR HOJA 02 SA DE CV")!.uuid);
      await vista.locator(".panel-recorrido").getByRole("button", { name: "Cerrar", exact: true }).click();
      await expect(vista.locator(".panel-recorrido")).toHaveCount(0);

      // B-3: desde Etapas, "Ver CFDI" lista las que pasaron por la etapa (no una lista vacía).
      await vista.getByRole("tab", { name: "Etapas", exact: true }).click();
      const tarjetaG2 = vista.locator(".monitoreo-etapa").filter({ has: page.getByRole("button", { name: "Abrir etapa G2 · Vigencia" }) });
      await tarjetaG2.getByRole("button", { name: /Ver CFDI de la etapa/ }).click();
      await expect(vista.getByRole("tab", { name: "CFDI en etapa", exact: true })).toHaveAttribute("aria-selected", "true");
      await expect(vista.locator(".hoja-titulo")).toContainText("CFDI que pasaron por G2");
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(19, { timeout: 20_000 });
      await expect(vista.locator(".filtros select").first()).toHaveValue("g2");
      await vista.getByRole("button", { name: "Limpiar filtros", exact: true }).click();
      await expect(hojaCfdi.locator("tbody tr")).toHaveCount(19, { timeout: 20_000 });

      for (const ancho of [430, 390]) {
        await page.setViewportSize({ width: ancho, height: 900 });
        await page.waitForTimeout(250);
        const movil = await page.evaluate(() => {
          const envoltura = document.querySelector(".monitoreo-vista .hoja-envoltura") as HTMLElement;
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
            tablaScroll: envoltura.scrollWidth,
            tablaVisible: envoltura.clientWidth,
            numeroAncho: numeroMarco.right - marco.left,
            posicionFija: getComputedStyle(fija).position,
            pieFijo,
            alturaVisible,
            libreAlto,
          };
        });
        expect(movil.documento).toBeLessThanOrEqual(movil.vista + 1);
        expect(movil.tablaScroll).toBeGreaterThan(movil.tablaVisible);
        expect(movil.tablaVisible - movil.numeroAncho).toBeGreaterThanOrEqual(movil.tablaVisible / 2);
        expect(movil.posicionFija).toBe("static");
        expect(movil.pieFijo).toBe(false);
        expect(movil.libreAlto).toBeGreaterThanOrEqual(movil.alturaVisible / 2);
        esperarPieMovilLegible(await revisarPieMovil(page, ".monitoreo-vista .hoja-envoltura"));
      }
      await page.setViewportSize({ width: 1280, height: 900 });
    });

    expect(erroresPagina, "sin errores no capturados en la interfaz").toEqual([]);
  } finally {
    await app?.close().catch(() => undefined);
  }
});
