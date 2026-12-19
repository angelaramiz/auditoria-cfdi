module.exports = {
  appId: "com.auditoriacfdi.escritorio",
  productName: "Auditoría CFDI",
  asar: true,
  directories: { output: "release/auditoria" },
  files: ["dist-auditoria/**/*", "electron/**/*", "package.json"],
  extraMetadata: { name: "auditoria-cfdi-escritorio", producto: "auditoria" },
  win: {
    target: [
      { target: "nsis", arch: ["x64"] },
      { target: "portable", arch: ["x64"] },
    ],
  },
  nsis: {
    artifactName: "Auditoria-CFDI-Setup-${version}.${ext}",
    oneClick: false,
    perMachine: false,
    allowToChangeInstallationDirectory: true,
    createDesktopShortcut: true,
    createStartMenuShortcut: true,
    shortcutName: "Auditoría CFDI",
    uninstallDisplayName: "Auditoría CFDI",
  },
  portable: {
    artifactName: "Auditoria-CFDI-Portable-${version}.${ext}",
  },
};
