// Pruebas unitarias de navegación segura del escritorio: origen app:// y
// lista blanca de enlaces externos (N8) y resolución de archivos del build.
const assert = require("node:assert/strict");
const path = require("node:path");
const urls = require("../electron/urls.cjs");

let fallos = 0;
function revisar(nombre, fn) {
  try {
    fn();
    console.log(`  ok    ${nombre}`);
  } catch (error) {
    fallos += 1;
    console.log(`  FALLA ${nombre}: ${error.message}`);
  }
}

const DIST = path.resolve(__dirname, "..", "dist-auditoria");
const RENDER = "https://auditoria-cfdi.onrender.com";
const PERMITIDOS = urls.origenesPermitidos([RENDER, "http://127.0.0.1:8000/", "http://192.168.1.20:8080", "javascript:alert(1)", "https://u:p@auditoria-cfdi.onrender.com"]);

console.log("Orígenes permitidos");
revisar("incluye el servicio HTTPS", () => assert.ok(PERMITIDOS.has(RENDER)));
revisar("incluye el servidor local loopback sin ruta", () => assert.ok(PERMITIDOS.has("http://127.0.0.1:8000")));
revisar("rechaza HTTP remoto", () => assert.ok(!Array.from(PERMITIDOS).some((o) => o.includes("192.168.1.20"))));
revisar("rechaza esquemas que no son http(s)", () => assert.ok(!Array.from(PERMITIDOS).some((o) => o.includes("javascript"))));
revisar("rechaza URLs con credenciales", () => assert.equal(urls.origenesPermitidos(["https://u:p@auditoria-cfdi.onrender.com"]).size, 0));

console.log("Lista blanca de enlaces externos");
revisar("acepta el propio servicio (passkey y PWA)", () => {
  assert.equal(urls.urlExternaPermitida(`${RENDER}/recordar/?solicitud=abc`, PERMITIDOS).toString(), `${RENDER}/recordar/?solicitud=abc`);
});
revisar("acepta el servidor local permitido", () => {
  assert.equal(urls.urlExternaPermitida("http://127.0.0.1:8000/recordar/", PERMITIDOS).toString(), "http://127.0.0.1:8000/recordar/");
});
revisar("rechaza otro dominio", () => assert.equal(urls.urlExternaPermitida("https://evil.example/recordar/", PERMITIDOS), null));
revisar("rechaza un subdominio falso del servicio", () => assert.equal(urls.urlExternaPermitida(`${RENDER}.evil.example/`, PERMITIDOS), null));
revisar("rechaza usuario incrustado antes del dominio real", () => assert.equal(urls.urlExternaPermitida("https://auditoria-cfdi.onrender.com@evil.example/", PERMITIDOS), null));
revisar("rechaza credenciales en la URL", () => assert.equal(urls.urlExternaPermitida("https://u:p@auditoria-cfdi.onrender.com/", PERMITIDOS), null));
revisar("rechaza HTTP remoto", () => assert.equal(urls.urlExternaPermitida("http://auditoria-cfdi.onrender.com/", PERMITIDOS), null));
revisar("rechaza file://", () => assert.equal(urls.urlExternaPermitida("file:///C:/Windows/win.ini", PERMITIDOS), null));
revisar("rechaza javascript:", () => assert.equal(urls.urlExternaPermitida("javascript:alert(1)", PERMITIDOS), null));
revisar("rechaza mailto:", () => assert.equal(urls.urlExternaPermitida("mailto:alguien@example.mx", PERMITIDOS), null));
revisar("rechaza URL vacía o gigante", () => {
  assert.equal(urls.urlExternaPermitida("", PERMITIDOS), null);
  assert.equal(urls.urlExternaPermitida(`https://auditoria-cfdi.onrender.com/${"a".repeat(2100)}`, PERMITIDOS), null);
});

console.log("Archivos del origen app://");
revisar("sirve index.html desde la raíz", () => assert.equal(urls.resolverArchivoApp("app://auditoria/index.html", "auditoria", DIST), path.join(DIST, "index.html")));
revisar("sirve index.html para la ruta raíz", () => assert.equal(urls.resolverArchivoApp("app://auditoria/", "auditoria", DIST), path.join(DIST, "index.html")));
revisar("sirve archivos de assets", () => assert.equal(urls.resolverArchivoApp("app://auditoria/assets/app.js", "auditoria", DIST), path.join(DIST, "assets", "app.js")));
revisar("ignora la query string", () => assert.equal(urls.resolverArchivoApp("app://auditoria/assets/app.js?v=1", "auditoria", DIST), path.join(DIST, "assets", "app.js")));
revisar("rechaza otro producto en el host", () => assert.equal(urls.resolverArchivoApp("app://contabilidad/index.html", "auditoria", DIST), null));
revisar("rechaza otro esquema", () => assert.equal(urls.resolverArchivoApp("https://auditoria/index.html", "auditoria", DIST), null));
revisar("neutraliza .. sin salir del directorio", () => {
  const resuelto = urls.resolverArchivoApp("app://auditoria/../secreto.txt", "auditoria", DIST);
  assert.ok(resuelto === null || resuelto.startsWith(DIST + path.sep));
});
revisar("rechaza .. codificado con barra escapada", () => assert.equal(urls.resolverArchivoApp("app://auditoria/assets/%2e%2e%2f%2e%2e%2f%2e%2e%2fsecreto.txt", "auditoria", DIST), null));
revisar("rechaza .. en cualquier posición sin salir del directorio", () => {
  const resuelto = urls.resolverArchivoApp("app://auditoria/assets/%2e%2e/%2e%2e/%2e%2e/secreto.txt", "auditoria", DIST);
  assert.ok(resuelto === null || resuelto.startsWith(DIST + path.sep));
});
revisar("rechaza barra invertida codificada", () => assert.equal(urls.resolverArchivoApp("app://auditoria/..%5csecreto.txt", "auditoria", DIST), null));
revisar("rechaza dos puntos en la ruta", () => assert.equal(urls.resolverArchivoApp("app://auditoria/C:/Windows/win.ini", "auditoria", DIST), null));
revisar("rechaza URL inválida", () => assert.equal(urls.resolverArchivoApp("no es una url", "auditoria", DIST), null));

console.log("H5-F5: archivos de e.firma leídos por el proceso principal");
const fs = require("node:fs");
const os = require("node:os");
const boveda = require("../electron/boveda.cjs");
const tmpFiel = fs.mkdtempSync(path.join(os.tmpdir(), "h5f5-"));
try {
  const cer = path.join(tmpFiel, "prueba.cer");
  const key = path.join(tmpFiel, "prueba.KEY");
  const txt = path.join(tmpFiel, "notas.txt");
  const vacio = path.join(tmpFiel, "vacio.cer");
  const grande = path.join(tmpFiel, "grande.cer");
  fs.writeFileSync(cer, Buffer.from([1, 2, 3, 0, 255]));
  fs.writeFileSync(key, Buffer.from([9, 8, 7]));
  fs.writeFileSync(txt, "no es e.firma");
  fs.writeFileSync(vacio, Buffer.alloc(0));
  fs.writeFileSync(grande, Buffer.alloc(boveda.MAX_BYTES_FIEL + 1, 65));
  const leidoCer = boveda.leerArchivoFiel(cer);
  revisar("lee un .cer válido y devuelve base64", () => {
    assert.equal(leidoCer.ok, true);
    assert.equal(leidoCer.tipo, "cer");
    assert.equal(leidoCer.nombre, "prueba.cer");
    assert.equal(leidoCer.contenido_base64, Buffer.from([1, 2, 3, 0, 255]).toString("base64"));
  });
  revisar("acepta extensión .KEY sin distinguir mayúsculas", () => assert.equal(boveda.leerArchivoFiel(key).tipo, "key"));
  revisar("rechaza extensiones que no son .cer o .key", () => assert.equal(boveda.leerArchivoFiel(txt).ok, false));
  revisar("rechaza archivo vacío", () => assert.equal(boveda.leerArchivoFiel(vacio).ok, false));
  revisar("rechaza archivo mayor a 512 KB", () => assert.equal(boveda.leerArchivoFiel(grande).ok, false));
  revisar("rechaza ruta inexistente o vacía", () => {
    assert.equal(boveda.leerArchivoFiel(path.join(tmpFiel, "no-existe.cer")).ok, false);
    assert.equal(boveda.leerArchivoFiel("").ok, false);
  });
} finally {
  fs.rmSync(tmpFiel, { recursive: true, force: true });
}

console.log("H5-F5: puente acotado, HTTPS y memoria");
const mainCjs = fs.readFileSync(path.resolve(__dirname, "..", "electron", "main.cjs"), "utf8");
const preloadCjs = fs.readFileSync(path.resolve(__dirname, "..", "electron", "preload.cjs"), "utf8");
const apiTs = fs.readFileSync(path.resolve(__dirname, "..", "src", "api.ts"), "utf8");
const efirmaTsx = fs.readFileSync(path.resolve(__dirname, "..", "src", "EfirmaVista.tsx"), "utf8");
revisar("el IPC de e.firma no acepta rutas del renderer", () => {
  assert.match(mainCjs, /ipcMain\.handle\("boveda:elegir-archivos", async \(\) =>/);
  assert.match(mainCjs, /dialog\.showOpenDialog\(ventana/);
});
revisar("se conservan contextIsolation, sandbox y nodeIntegration apagado", () => {
  assert.match(mainCjs, /contextIsolation:\s*true/);
  assert.match(mainCjs, /nodeIntegration:\s*false/);
  assert.match(mainCjs, /sandbox:\s*true/);
});
revisar("preload expone elegirArchivoEfirma sin parámetros", () => {
  assert.match(preloadCjs, /elegirArchivoEfirma:\s*\(\)\s*=>\s*ipcRenderer\.invoke\("boveda:elegir-archivos"\)/);
});
revisar("api.ts exige HTTPS o HTTP local y no sigue redirecciones", () => {
  assert.match(apiTs, /origenServidorSeguro/);
  assert.match(apiTs, /url\.protocol !== "https:"/);
  assert.match(apiTs, /redirect:\s*"error"/);
  assert.match(apiTs, /El servidor debe usar HTTPS/);
});
revisar("el formulario de e.firma no usa almacenamiento, portapapeles ni fs", () => {
  assert.ok(!/localStorage|sessionStorage|clipboard\.writeText|writeFile|readFile/.test(efirmaTsx));
});
revisar("el formulario de e.firma limpia secretos y protege la contraseña", () => {
  assert.match(efirmaTsx, /function limpiarSecretos\(\)/);
  assert.match(efirmaTsx, /type="password"/);
  assert.match(efirmaTsx, /autoComplete="off"/);
  assert.match(efirmaTsx, /onCopy=/);
  assert.match(efirmaTsx, /setPassword\(""\)/);
});

if (fallos) {
  console.log(`\n${fallos} prueba(s) fallaron.`);
  process.exit(1);
}
console.log("\nTodas las pruebas de navegación segura pasan");
