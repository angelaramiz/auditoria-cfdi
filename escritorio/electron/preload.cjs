const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("escritorio", {
  esElectron: true,
  leerConfig: () => ipcRenderer.invoke("config:leer"),
  guardarConfig: (datos) => ipcRenderer.invoke("config:guardar", datos),
});
