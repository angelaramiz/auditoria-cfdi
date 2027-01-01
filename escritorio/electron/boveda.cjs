// Lectura segura de archivos de e.firma elegidos con el diálogo nativo.
// Sólo el proceso principal llama esta función con una ruta que devolvió
// dialog.showOpenDialog; el renderer nunca envía rutas ni rutas arbitrarias.
const fs = require("node:fs");
const path = require("node:path");

const MAX_BYTES_FIEL = 512 * 1024;

function leerArchivoFiel(ruta) {
  if (typeof ruta !== "string" || !ruta.trim()) {
    return { ok: false, error: "No se seleccionó ningún archivo." };
  }
  const extension = path.extname(ruta).toLowerCase();
  if (extension !== ".cer" && extension !== ".key") {
    return { ok: false, error: "Selecciona un archivo con extensión .cer o .key." };
  }
  let datos;
  try {
    datos = fs.readFileSync(ruta);
  } catch {
    return { ok: false, error: "No se pudo leer el archivo seleccionado." };
  }
  if (!datos.length) {
    return { ok: false, error: "El archivo seleccionado está vacío." };
  }
  if (datos.length > MAX_BYTES_FIEL) {
    return { ok: false, error: "El archivo supera el tamaño máximo de 512 KB." };
  }
  return {
    ok: true,
    cancelado: false,
    tipo: extension === ".cer" ? "cer" : "key",
    nombre: path.basename(ruta),
    tamano: datos.length,
    contenido_base64: datos.toString("base64"),
  };
}

module.exports = { leerArchivoFiel, MAX_BYTES_FIEL };
