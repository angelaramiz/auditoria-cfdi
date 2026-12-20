// Genera el manifiesto OTA a partir de los instaladores ya empaquetados.
// Uso:
//   OTA_BASE_URL="https://github.com/usuario/repo/releases/download/escritorio-v0.5.2" \
//   node scripts/generar_ota_manifest.cjs
// Variables opcionales: OTA_NOTAS, OTA_PUBLICADO_EN, OTA_SALIDA.

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const ESCRITORIO = path.resolve(__dirname, "..");
const paquete = JSON.parse(fs.readFileSync(path.join(ESCRITORIO, "package.json"), "utf8"));
const version = String(paquete.version || "").trim();
const baseUrl = String(process.env.OTA_BASE_URL || "").trim().replace(/\/+$/, "");
const salida = path.resolve(ESCRITORIO, process.env.OTA_SALIDA || "release/ota-escritorio.json");

if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(version)) {
  throw new Error(`Versión del escritorio inválida: ${version}.`);
}
let urlBase;
try {
  urlBase = new URL(baseUrl);
} catch {
  throw new Error("Falta OTA_BASE_URL con la URL base de descarga de la release.");
}
if (urlBase.protocol !== "https:" || urlBase.username || urlBase.password) {
  throw new Error("OTA_BASE_URL debe usar HTTPS.");
}

function artefacto(rutaRelativa) {
  const ruta = path.join(ESCRITORIO, rutaRelativa);
  if (!fs.existsSync(ruta)) throw new Error(`No existe el artefacto empaquetado: ${rutaRelativa}. Corre npm run empaquetar.`);
  const datos = fs.readFileSync(ruta);
  if (datos.length <= 0) throw new Error(`El artefacto está vacío: ${rutaRelativa}.`);
  const nombre = path.basename(ruta);
  return {
    nombre,
    url: `${baseUrl}/${encodeURIComponent(nombre)}`,
    tamano: datos.length,
    sha256: crypto.createHash("sha256").update(datos).digest("hex"),
  };
}

const manifiesto = {
  version,
  publicado_en: process.env.OTA_PUBLICADO_EN || new Date().toISOString(),
  notas: (process.env.OTA_NOTAS || "Actualización del escritorio.").trim(),
  productos: {
    auditoria: {
      instalador: artefacto(`release/auditoria/Auditoria-CFDI-Setup-${version}.exe`),
      portable: artefacto(`release/auditoria/Auditoria-CFDI-Portable-${version}.exe`),
    },
    contabilidad: {
      instalador: artefacto(`release/contabilidad/Contabilidad-CFDI-Setup-${version}.exe`),
      portable: artefacto(`release/contabilidad/Contabilidad-CFDI-Portable-${version}.exe`),
    },
  },
};

fs.mkdirSync(path.dirname(salida), { recursive: true });
fs.writeFileSync(salida, `${JSON.stringify(manifiesto, null, 2)}\n`, "utf8");
console.log(`Manifiesto OTA ${version} escrito en ${path.relative(ESCRITORIO, salida)}`);
for (const [producto, datos] of Object.entries(manifiesto.productos)) {
  for (const [tipo, archivo] of Object.entries(datos)) {
    console.log(`  ${producto}/${tipo}: ${archivo.nombre} (${archivo.tamano} bytes, sha256 ${archivo.sha256.slice(0, 12)}...)`);
  }
}
