import { ErrorApi } from "./api";

export function textoError(error: unknown): string {
  if (error instanceof ErrorApi || error instanceof Error) return error.message;
  return "No se pudo completar la operación.";
}

const SOLO_FECHA = /^(\d{4})-(\d{2})-(\d{2})$/;

export function horaLocal(valor?: string | null): string {
  if (!valor) return "—";
  const soloFecha = SOLO_FECHA.exec(valor);
  if (soloFecha) {
    const fecha = new Date(Number(soloFecha[1]), Number(soloFecha[2]) - 1, Number(soloFecha[3]), 12);
    if (Number.isNaN(fecha.getTime())) return "—";
    return fecha.toLocaleDateString("es-MX", { day: "2-digit", month: "short" });
  }
  const fecha = new Date(valor);
  if (Number.isNaN(fecha.getTime())) return "—";
  return fecha.toLocaleString("es-MX", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
}

export function duracion(segundos?: number | null): string {
  if (segundos === null || segundos === undefined) return "Sin datos";
  if (segundos < 60) return `${segundos.toFixed(1)} s`;
  const minutos = segundos / 60;
  if (minutos < 60) return `${minutos.toFixed(1)} min`;
  return `${(minutos / 60).toFixed(1)} h`;
}

export function horasTexto(horas?: number | null): string {
  if (horas === null || horas === undefined) return "—";
  if (horas < 1) return `${Math.round(horas * 60)} min`;
  return `${horas.toFixed(1)} h`;
}

export const ETIQUETAS_ESTADO: Record<string, string> = {
  ok: "Terminada",
  alerta: "Con alerta",
  bloqueo: "Con bloqueo",
  excepcion: "Excepción",
  omitido: "Omitida",
  error: "Error",
  pendiente: "Pendiente",
  procesando: "En proceso",
  terminado: "Terminado",
  fallido: "Fallido",
  LISTO: "Listo",
  EXCEPCION: "Excepción",
  SIN_AUDITORIA: "Sin auditoría",
};
