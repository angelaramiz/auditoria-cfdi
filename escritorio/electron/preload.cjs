const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("escritorio", {
  esElectron: true,
  leerConfig: () => ipcRenderer.invoke("config:leer"),
  guardarConfig: (datos) => ipcRenderer.invoke("config:guardar", datos),
  abrirPasskey: (url) => ipcRenderer.invoke("auth:abrir-passkey", url),
  abrirNavegador: (url) => ipcRenderer.invoke("auth:abrir-navegador", url),
});
