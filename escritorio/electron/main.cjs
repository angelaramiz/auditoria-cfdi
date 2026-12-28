const { app, BrowserWindow, ipcMain, safeStorage, shell, protocol, net, dialog } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { registrarOta } = require("./ota.cjs");
const urls = require("./urls.cjs");
const { leerArchivoFiel } = require("./boveda.cjs");

let ventana = null;
let ventanaPasskey = null;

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

// La app se sirve desde app://<producto> en lugar de file://: así su origen es
// explícito (app://auditoria o app://contabilidad) y el servidor puede dejar de
// aceptar el origen opaco `null`.
protocol.registerSchemesAsPrivileged([
  {
    scheme: urls.ESQUEMA_APP,
    privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true },
  },
]);

function registrarProtocoloApp() {
  const distDir = path.join(__dirname, "..", `dist-${PRODUCTO}`);
  protocol.handle(urls.ESQUEMA_APP, (solicitud) => {
    const archivo = urls.resolverArchivoApp(solicitud.url, PRODUCTO, distDir);
    if (!archivo || !fs.existsSync(archivo)) {
      return new Response("No encontrado", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
    }
    return net.fetch(pathToFileURL(archivo).toString());
  });
}

// Solo se abre en el navegador del sistema el propio servicio (el configurado
// o el de Render) y, en desarrollo, su servidor local. Cualquier otro dominio
// se rechaza aunque el renderer lo pida.
function origenesExternos() {
  const actual = leerConfig();
  return urls.origenesPermitidos([
    MARCA.servidorRender,
    MARCA.servidorLocal,
    actual.servidor,
    actual.recordado && actual.recordado.servidor,
  ]);
}

function abrirExternoSiPermitido(crudo) {
  const destino = urls.urlExternaPermitida(crudo, origenesExternos());
  if (!destino) return false;
  void shell.openExternal(destino.toString()).catch(() => {});
  return true;
}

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
    let recordado = null;
    if (
      crudo.recordado &&
      typeof crudo.recordado === "object" &&
      typeof crudo.recordado_token_cifrado === "string" &&
      safeStorage.isEncryptionAvailable()
    ) {
      try {
        const tokenRecordado = safeStorage.decryptString(Buffer.from(crudo.recordado_token_cifrado, "base64"));
        if (tokenRecordado) {
          recordado = {
            id: String(crudo.recordado.id || ""),
            token: tokenRecordado,
            nombre_equipo: String(crudo.recordado.nombre_equipo || "Este equipo"),
            servicio: String(crudo.recordado.servicio || ""),
            email: String(crudo.recordado.email || ""),
            nombre: String(crudo.recordado.nombre || ""),
            servidor: typeof crudo.recordado.servidor === "string" ? crudo.recordado.servidor : undefined,
            expira_en: typeof crudo.recordado.expira_en === "string" ? crudo.recordado.expira_en : undefined,
          };
        }
      } catch {
        recordado = null;
      }
    }
    return {
      servidor: typeof crudo.servidor === "string" ? crudo.servidor : servidorPorOmision(),
      conexiones: Array.isArray(crudo.conexiones) ? crudo.conexiones : [],
      token,
      recordado,
    };
  } catch {
    return { servidor: servidorPorOmision(), conexiones: [], token: null, recordado: null };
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
  const rec = datos?.recordado;
  if (rec && typeof rec === "object" && typeof rec.token === "string" && rec.token && safeStorage.isEncryptionAvailable()) {
    salida.recordado = {
      id: String(rec.id || ""),
      nombre_equipo: String(rec.nombre_equipo || "Este equipo"),
      servicio: String(rec.servicio || ""),
      email: String(rec.email || ""),
      nombre: String(rec.nombre || ""),
      servidor: typeof rec.servidor === "string" ? rec.servidor : salida.servidor,
      expira_en: typeof rec.expira_en === "string" ? rec.expira_en : undefined,
    };
    salida.recordado_token_cifrado = safeStorage.encryptString(rec.token).toString("base64");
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
    ventana.loadURL(`app://${PRODUCTO}/index.html`);
  }
  ventana.webContents.setWindowOpenHandler(({ url }) => {
    abrirExternoSiPermitido(url);
    return { action: "deny" };
  });
  ventana.webContents.on("will-navigate", (evento, url) => {
    if (urlDev && url.startsWith(urlDev)) return;
    evento.preventDefault();
  });
}

ipcMain.handle("config:leer", () => leerConfig());
ipcMain.handle("config:guardar", (_evento, datos) => guardarConfig(datos));
ipcMain.handle("auth:abrir-passkey", (_evento, url) => {
  if (!ventana || ventana.isDestroyed()) return { ok: false, error: "La ventana principal no está disponible." };
  const destino = urls.urlExternaPermitida(url, origenesExternos());
  if (!destino) return { ok: false, error: "La dirección de passkey no está permitida." };
  if (ventanaPasskey && !ventanaPasskey.isDestroyed()) {
    ventanaPasskey.focus();
    return { ok: true };
  }
  ventanaPasskey = new BrowserWindow({
    parent: ventana,
    modal: true,
    width: 540,
    height: 760,
    minWidth: 420,
    minHeight: 620,
    backgroundColor: "#f5f2ec",
    title: "Passkey",
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  ventanaPasskey.setMenuBarVisibility(false);
  ventanaPasskey.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  ventanaPasskey.webContents.on("will-navigate", (evento, siguiente) => {
    try {
      if (new URL(siguiente).origin !== destino.origin) evento.preventDefault();
    } catch {
      evento.preventDefault();
    }
  });
  ventanaPasskey.on("closed", () => {
    ventanaPasskey = null;
  });
  ventanaPasskey.loadURL(destino.toString()).catch(() => { /* el usuario puede reintentar */ });
  return { ok: true };
});
// H5-F5: el diálogo nativo lo abre el proceso principal y lee el archivo
// elegido por la persona. El renderer no manda rutas ni rutas arbitrarias:
// sólo recibe el contenido en memoria para subirlo cifrado al servidor.
ipcMain.handle("boveda:elegir-archivos", async () => {
  if (!ventana || ventana.isDestroyed()) {
    return { ok: false, error: "La ventana principal no está disponible." };
  }
  let seleccion;
  try {
    seleccion = await dialog.showOpenDialog(ventana, {
      title: "Seleccionar archivo de e.firma",
      properties: ["openFile"],
      filters: [
        { name: "e.firma (.cer o .key)", extensions: ["cer", "key"] },
        { name: "Todos los archivos", extensions: ["*"] },
      ],
    });
  } catch {
    return { ok: false, error: "No se pudo abrir el selector de archivos." };
  }
  if (!seleccion || seleccion.canceled || !Array.isArray(seleccion.filePaths) || seleccion.filePaths.length !== 1) {
    return { ok: true, cancelado: true };
  }
  return leerArchivoFiel(seleccion.filePaths[0]);
});
ipcMain.handle("auth:abrir-navegador", async (_evento, url) => {
  const destino = urls.urlExternaPermitida(url, origenesExternos());
  if (!destino) return { ok: false, error: "La dirección no está permitida." };
  try {
    await shell.openExternal(destino.toString());
    return { ok: true };
  } catch {
    return { ok: false, error: "No se pudo abrir el navegador." };
  }
});

const bloqueoInstancia = app.requestSingleInstanceLock();

if (!bloqueoInstancia) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (ventana && !ventana.isDestroyed()) {
      if (ventana.isMinimized()) ventana.restore();
      ventana.show();
      ventana.focus();
    }
  });

  app.whenReady().then(() => {
    registrarProtocoloApp();
    registrarOta({
      app,
      ipcMain,
      obtenerVentana: () => ventana,
      producto: PRODUCTO,
      marca: MARCA,
      servidorPorOmision,
    });
    crearVentana();
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) crearVentana();
    });
  });
}

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
