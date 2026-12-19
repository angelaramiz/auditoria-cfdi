module.exports = {
  appId: "com.contabilidadcfdi.escritorio",
  productName: "Contabilidad CFDI",
  asar: true,
  directories: { output: "release/contabilidad" },
  files: ["dist-contabilidad/**/*", "electron/**/*", "package.json"],
  extraMetadata: { name: "contabilidad-cfdi-escritorio", producto: "contabilidad" },
  win: {
    target: [
      { target: "nsis", arch: ["x64"] },
      { target: "portable", arch: ["x64"] },
    ],
  },
  nsis: {
    artifactName: "Contabilidad-CFDI-Setup-${version}.${ext}",
    oneClick: false,
    perMachine: false,
    allowToChangeInstallationDirectory: true,
    createDesktopShortcut: true,
    createStartMenuShortcut: true,
    shortcutName: "Contabilidad CFDI",
    uninstallDisplayName: "Contabilidad CFDI",
  },
  portable: {
    artifactName: "Contabilidad-CFDI-Portable-${version}.${ext}",
  },
};
