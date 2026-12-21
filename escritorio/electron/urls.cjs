// Reglas de navegación del escritorio: origen propio `app://<producto>` y
// lista blanca de destinos que pueden abrirse en el navegador del sistema.
const path = require("node:path");

const ESQUEMA_APP = "app";
const HOSTS_LOOPBACK = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

function esLoopback(hostname) {
  return HOSTS_LOOPBACK.has(String(hostname || "").toLowerCase());
}

// Origen normalizado de un servidor configurado (solo https o http local).
function origenDe(crudo) {
  try {
    const url = new URL(String(crudo || "").trim());
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    if (url.username || url.password) return null;
    if (url.protocol === "http:" && !esLoopback(url.hostname)) return null;
    return url.origin.toLowerCase();
  } catch {
    return null;
  }
}

function origenesPermitidos(crudos) {
  const salida = new Set();
  for (const crudo of crudos || []) {
    const origen = origenDe(crudo);
    if (origen) salida.add(origen);
  }
  return salida;
}

// Devuelve la URL si puede abrirse fuera de la app: http(s), sin credenciales,
// https salvo loopback, y siempre dentro de los orígenes permitidos.
function urlExternaPermitida(crudo, permitidos) {
  const texto = String(crudo == null ? "" : crudo).trim();
  if (!texto || texto.length > 2048) return null;
  let url;
  try {
    url = new URL(texto);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  if (url.username || url.password) return null;
  if (url.protocol === "http:" && !esLoopback(url.hostname)) return null;
  const lista = permitidos instanceof Set ? permitidos : new Set(permitidos || []);
  const origen = url.origin.toLowerCase();
  const permitido = Array.from(lista).some((candidato) => String(candidato).toLowerCase() === origen);
  return permitido ? url : null;
}

// Traduce app://<producto>/<ruta> a un archivo dentro de dist-<producto>.
function resolverArchivoApp(urlCrudo, producto, distDir) {
  let url;
  try {
    url = new URL(String(urlCrudo || ""));
  } catch {
    return null;
  }
  if (url.protocol !== `${ESQUEMA_APP}:`) return null;
  if (String(url.hostname || "").toLowerCase() !== String(producto || "").toLowerCase()) return null;
  let ruta;
  try {
    ruta = decodeURIComponent(url.pathname || "/");
  } catch {
    return null;
  }
  if (!ruta || ruta === "/") ruta = "/index.html";
  if (ruta.includes("\0") || ruta.includes("\\") || ruta.includes(":")) return null;
  const raiz = path.resolve(distDir);
  const archivo = path.resolve(raiz, "." + ruta);
  const relativa = path.relative(raiz, archivo);
  if (!relativa || relativa.startsWith("..") || path.isAbsolute(relativa)) return null;
  return archivo;
}

module.exports = {
  ESQUEMA_APP,
  esLoopback,
  origenDe,
  origenesPermitidos,
  urlExternaPermitida,
  resolverArchivoApp,
};
