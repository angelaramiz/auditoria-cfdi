import { defineConfig } from "@playwright/test";

// Pruebas de extremo a extremo de los escritorios Electron contra las APIs reales.
// Requieren los dos backends y sus workers levantados
// (docker compose up -d api worker api-contabilidad worker-contabilidad)
// y los paquetes dist-auditoria/ y dist-contabilidad/ compilados (npm run build).
export default defineConfig({
  testDir: "./e2e",
  outputDir: "./e2e/resultados",
  timeout: 240_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
});
