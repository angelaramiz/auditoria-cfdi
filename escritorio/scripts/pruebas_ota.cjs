// Pruebas unitarias del canal OTA de Electron (validación de URLs y versiones).
const assert = require("node:assert/strict");
const { _internas: ota } = require("../electron/ota.cjs");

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

const SHA = "a".repeat(64);
const VERSION = "0.5.3";
const NOMBRE = "Auditoria-CFDI-Setup-0.5.3.exe";
const URL_OFICIAL = `https://github.com/angelaramiz/auditoria-cfdi/releases/download/escritorio-v${VERSION}/${NOMBRE}`;
const ARTEFACTO = { nombre: NOMBRE, url: URL_OFICIAL, sha256: SHA, tamano: 88_000_000 };

console.log("Versiones");
revisar("0.5.3 es mayor que 0.5.2", () => assert.equal(ota.compararVersiones("0.5.3", "0.5.2"), 1));
revisar("0.5.2-otatest.1 es menor que 0.5.2", () => assert.equal(ota.compararVersiones("0.5.2-otatest.1", "0.5.2"), -1));
revisar("ordena pre-releases numéricamente", () => assert.equal(ota.compararVersiones("1.0.0-alpha.10", "1.0.0-alpha.2"), 1));
revisar("rechaza versión inválida", () => assert.throws(() => ota.compararVersiones("x.9", "0.5.2")));

console.log("Servidor y URLs");
revisar("acepta HTTPS oficial", () => assert.equal(ota.normalizarServidor("https://auditoria-cfdi.onrender.com/", ""), "https://auditoria-cfdi.onrender.com"));
revisar("acepta HTTP local", () => assert.equal(ota.normalizarServidor("http://127.0.0.1:8080", ""), "http://127.0.0.1:8080"));
revisar("rechaza HTTP remoto", () => assert.throws(() => ota.normalizarServidor("http://192.168.1.20:8080", "")));
revisar("rechaza credenciales en servidor", () => assert.throws(() => ota.normalizarServidor("https://u:p@auditoria-cfdi.onrender.com", "")));

console.log("URL oficial del instalador");
revisar("acepta el release oficial exacto", () => assert.equal(ota.urlDescargaOficial(URL_OFICIAL, VERSION, NOMBRE), true));
revisar("rechaza otro repositorio", () => assert.equal(ota.urlDescargaOficial(URL_OFICIAL.replace("/angelaramiz/auditoria-cfdi/", "/atacante/otro/"), VERSION, NOMBRE), false));
revisar("rechaza raw.githubusercontent", () => assert.equal(ota.urlDescargaOficial("https://raw.githubusercontent.com/atacante/repo/main/malware.exe", VERSION, NOMBRE), false));
revisar("rechaza otra versión en la ruta", () => assert.equal(ota.urlDescargaOficial(URL_OFICIAL.replace("escritorio-v0.5.3", "escritorio-v9.9.9"), VERSION, NOMBRE), false));
revisar("rechaza otro nombre", () => assert.equal(ota.urlDescargaOficial(URL_OFICIAL.replace(NOMBRE, "Otro.exe"), VERSION, NOMBRE), false));
revisar("rechaza query extra", () => assert.equal(ota.urlDescargaOficial(`${URL_OFICIAL}?x=1`, VERSION, NOMBRE), false));
revisar("rechaza HTTP", () => assert.equal(ota.urlDescargaOficial(URL_OFICIAL.replace("https:", "http:"), VERSION, NOMBRE), false));

console.log("Redirecciones");
revisar("acepta github.com", () => assert.equal(ota.urlRedireccionPermitida("https://github.com/a/b", false), true));
revisar("acepta release-assets", () => assert.equal(ota.urlRedireccionPermitida("https://release-assets.githubusercontent.com/x", false), true));
revisar("acepta objects.githubusercontent", () => assert.equal(ota.urlRedireccionPermitida("https://objects.githubusercontent.com/x", false), true));
revisar("rechaza raw.githubusercontent", () => assert.equal(ota.urlRedireccionPermitida("https://raw.githubusercontent.com/a/b", false), false));
revisar("rechaza otro host", () => assert.equal(ota.urlRedireccionPermitida("https://evil.example/x", false), false));
revisar("rechaza HTTP remoto", () => assert.equal(ota.urlRedireccionPermitida("http://github.com/a/b", false), false));
revisar("HTTP local solo con bandera de pruebas", () => {
  assert.equal(ota.urlRedireccionPermitida("http://127.0.0.1:9000/a", false), false);
  assert.equal(ota.urlRedireccionPermitida("http://127.0.0.1:9000/a", true), true);
});

console.log("Validación de artefactos");
revisar("acepta el artefacto oficial", () => assert.deepEqual(ota.validarArtefacto(ARTEFACTO, false, VERSION), ARTEFACTO));
revisar("rechaza URL no oficial en producción", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, url: "https://raw.githubusercontent.com/a/b.exe" }, false, VERSION)));
revisar("rechaza HTTP local sin bandera", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, url: "http://127.0.0.1:9000/a.exe" }, false, VERSION)));
revisar("acepta HTTP local con bandera de pruebas", () => assert.equal(ota.validarArtefacto({ ...ARTEFACTO, url: "http://127.0.0.1:9000/a.exe" }, true, VERSION).url, "http://127.0.0.1:9000/a.exe"));
revisar("rechaza nombre con ruta", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, nombre: "../malware.exe" }, false, VERSION)));
revisar("rechaza SHA inválido", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, sha256: "abc" }, false, VERSION)));
revisar("rechaza tamaño booleano", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, tamano: true }, false, VERSION)));
revisar("rechaza tamaño flotante", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, tamano: 10.5 }, false, VERSION)));
revisar("rechaza tamaño cero", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, tamano: 0 }, false, VERSION)));
revisar("rechaza tamaño excesivo", () => assert.throws(() => ota.validarArtefacto({ ...ARTEFACTO, tamano: 10_000_000_000 }, false, VERSION)));

if (fallos) {
  console.log(`\n${fallos} prueba(s) fallaron.`);
  process.exit(1);
}
console.log("\nTodas las pruebas unitarias OTA pasan");
