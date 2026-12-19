import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Cada producto se compila por separado: `PRODUCTO=auditoria|contabilidad vite build`.
// Ambos comparten el código pero cada escritorio lleva su propio menú y marca.
const producto = process.env.PRODUCTO === "contabilidad" ? "contabilidad" : "auditoria";

export default defineConfig({
  plugins: [react()],
  base: "./",
  define: { "import.meta.env.VITE_PRODUCTO": JSON.stringify(producto) },
  server: { host: "127.0.0.1", port: 5173, strictPort: true },
  build: { outDir: `dist-${producto}`, emptyOutDir: true },
});
