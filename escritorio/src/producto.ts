export type Producto = "auditoria" | "contabilidad";

// El producto se fija al compilar (VITE_PRODUCTO). Cada escritorio usa el mismo
// código pero muestra solo su menú y apunta a su propio servicio.
export const PRODUCTO: Producto = import.meta.env.VITE_PRODUCTO === "contabilidad" ? "contabilidad" : "auditoria";
export const ES_AUDITORIA = PRODUCTO === "auditoria";

type Marca = {
  nombre: string;
  subtitulo: string;
  iniciales: string;
  servidorLocal: string;
  servidorRender: string;
  bajadaLogin: string;
  pieLogin: string;
  cargando: string;
};

const MARCAS: Record<Producto, Marca> = {
  auditoria: {
    nombre: "Auditoría CFDI",
    subtitulo: "Mesa de trabajo",
    iniciales: "AC",
    servidorLocal: "http://127.0.0.1:8000",
    servidorRender: "https://auditoria-cfdi.onrender.com",
    bajadaLogin: "Facturas, excepciones, IVA, banco y fuente de verdad",
    pieLogin: "La app solo muestra lo que el servidor ya calculó y auditó. Los importes y reglas viven en el backend.",
    cargando: "Cargando mesa de trabajo…",
  },
  contabilidad: {
    nombre: "Contabilidad CFDI",
    subtitulo: "Resultados y clasificación",
    iniciales: "CC",
    servidorLocal: "http://127.0.0.1:8081",
    servidorRender: "https://contabilidad-cfdi.onrender.com",
    bajadaLogin: "Descarga con e.firma, clasificación, resultados y alertas fiscales",
    pieLogin: "La app solo muestra lo que el servidor contable ya calculó. Los importes, reglas y pólizas viven en el backend.",
    cargando: "Cargando mesa contable…",
  },
};

export const MARCA = MARCAS[PRODUCTO];

// El título de la ventana y de la barra de tareas lleva el nombre del producto.
if (typeof document !== "undefined") document.title = MARCA.nombre;
