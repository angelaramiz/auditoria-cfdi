const { app, BrowserWindow, ipcMain, safeStorage, shell } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

let ventana = null;

// Un solo código, dos escritorios: Auditoría CFDI y Contabilidad CFDI.
// El producto se fija al compilar (cada paquete lleva solo su carpeta dist) y
// en desarrollo se elige con AUDITORIA_PRODUCTO.
const PRODUCTOS = {
  auditoria: {
    nombre: "Auditoría CFDI",
    servidorRender: "https://auditoria-cfdi.onrender.com",
    servidorLocal: "http://127.0.0.1:8000",
  },
  contabilidad: {
    nombre: "Contabilidad CFDI",
    servidorRender: "https://contabilidad-cfdi.onrender.com",
    servidorLocal: "http://127.0.0.1:8081",
  },
};

function productoResuelto() {
  const pedido = String(process.env.AUDITORIA_PRODUCTO || "").trim().toLowerCase();
  if (PRODUCTOS[pedido]) return pedido;
  const base = path.join(__dirname, "..");
  const hayContabilidad = fs.existsSync(path.join(base, "dist-contabilidad", "index.html"));
  const hayAuditoria = fs.existsSync(path.join(base, "dist-auditoria", "index.html"));
  if (hayContabilidad && !hayAuditoria) return "contabilidad";
  return "auditoria";
}

const PRODUCTO = productoResuelto();
const MARCA = PRODUCTOS[PRODUCTO];

// El ejecutable instalado apunta por omisión a su API desplegada en Render.
// En desarrollo (sin empaquetar) usa su servidor local (8080 Auditoría, 8081 Contabilidad).
function servidorPorOmision() {
  if (process.env.AUDITORIA_SERVIDOR_INICIAL) return process.env.AUDITORIA_SERVIDOR_INICIAL;
  return app.isPackaged ? MARCA.servidorRender : MARCA.servidorLocal;
}

function archivoConfig() {
  return path.join(app.getPath("userData"), "config.json");
}

function leerConfig() {
  try {
    const crudo = JSON.parse(fs.readFileSync(archivoConfig(), "utf8"));
    let token = null;
    if (crudo.token_cifrado && safeStorage.isEncryptionAvailable()) {
      try {
        token = safeStorage.decryptString(Buffer.from(crudo.token_cifrado, "base64"));
      } catch {
        token = null;
      }
    }
    return {
      servidor: typeof crudo.servidor === "string" ? crudo.servidor : servidorPorOmision(),
      conexiones: Array.isArray(crudo.conexiones) ? crudo.conexiones : [],
      token,
    };
  } catch {
    return { servidor: servidorPorOmision(), conexiones: [], token: null };
  }
}

function guardarConfig(datos) {
  const salida = {
    servidor: typeof datos?.servidor === "string" ? datos.servidor : servidorPorOmision(),
    conexiones: Array.isArray(datos?.conexiones) ? datos.conexiones.slice(0, 20) : [],
  };
  if (typeof datos?.token === "string" && datos.token && safeStorage.isEncryptionAvailable()) {
    salida.token_cifrado = safeStorage.encryptString(datos.token).toString("base64");
  }
  fs.mkdirSync(path.dirname(archivoConfig()), { recursive: true });
  fs.writeFileSync(archivoConfig(), JSON.stringify(salida, null, 2), { encoding: "utf8", mode: 0o600 });
  return true;
}

function crearVentana() {
  ventana = new BrowserWindow({
    width: 1320,
    height: 860,
    minWidth: 1040,
    minHeight: 680,
    backgroundColor: "#f5f2ec",
    title: MARCA.nombre,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  ventana.setMenuBarVisibility(false);
  const urlDev = process.env.VITE_DEV_SERVER_URL;
  if (urlDev) {
    ventana.loadURL(urlDev);
  } else {
    ventana.loadFile(path.join(__dirname, "..", `dist-${PRODUCTO}`, "index.html"));
  }
  ventana.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://") || url.startsWith("http://")) shell.openExternal(url);
    return { action: "deny" };
  });
  ventana.webContents.on("will-navigate", (evento, url) => {
    if (urlDev && url.startsWith(urlDev)) return;
    evento.preventDefault();
  });
}

ipcMain.handle("config:leer", () => leerConfig());
ipcMain.handle("config:guardar", (_evento, datos) => guardarConfig(datos));

app.whenReady().then(() => {
  crearVentana();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) crearVentana();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
