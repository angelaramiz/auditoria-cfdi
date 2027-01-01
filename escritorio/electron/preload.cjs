const { contextBridge, ipcRenderer } = require("electron");

const oyentesOta = new Set();
ipcRenderer.on("ota:estado", (_evento, estado) => {
  for (const oyente of Array.from(oyentesOta)) {
    try {
      oyente(estado);
    } catch {
      /* un oyente cerrado no debe romper a los demás */
    }
  }
});

contextBridge.exposeInMainWorld("escritorio", {
  esElectron: true,
  leerConfig: () => ipcRenderer.invoke("config:leer"),
  guardarConfig: (datos) => ipcRenderer.invoke("config:guardar", datos),
  abrirPasskey: (url) => ipcRenderer.invoke("auth:abrir-passkey", url),
  abrirNavegador: (url) => ipcRenderer.invoke("auth:abrir-navegador", url),
  elegirArchivoEfirma: () => ipcRenderer.invoke("boveda:elegir-archivos"),
  otaEstado: () => ipcRenderer.invoke("ota:estado"),
  otaBuscar: (servidor, forzar = false) => ipcRenderer.invoke("ota:buscar", servidor, forzar),
  otaDescargarInstalar: () => ipcRenderer.invoke("ota:descargar-instalar"),
  otaSuscribir: (callback) => {
    if (typeof callback !== "function") return () => {};
    oyentesOta.add(callback);
    return () => {
      oyentesOta.delete(callback);
    };
  },
});
