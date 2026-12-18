import { defineConfig } from "@playwright/test";

// Pruebas de extremo a extremo del escritorio Electron contra la API real.
// Requieren el backend y el worker levantados (docker compose up -d api worker)
// y el paquete dist/ compilado (npm run build, o lo hace el script npm run e2e).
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
