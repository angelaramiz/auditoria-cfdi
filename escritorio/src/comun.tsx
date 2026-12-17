import { ErrorApi } from "./api";

export function mensajeDe(error: unknown): string {
  if (error instanceof ErrorApi || error instanceof Error) return error.message;
  return "Ocurrió un error inesperado.";
}

export function claseEstado(estado: string): string {
  const e = (estado || "").toUpperCase();
  if (["LISTO", "TERMINADO", "ACEPTADO", "RESUELTO", "TERMINADA", "CONCILIADO", "COMPLETO", "VIGENTE", "ACREDITABLE"].includes(e)) {
    return "chip chip-ok";
  }
  if (["EXCEPCION", "ALERTA", "EN_REVISION", "PENDIENTE", "PROCESANDO", "EN_PROCESO", "REVISAR", "SIN_CONCILIAR", "PARCIAL"].includes(e)) {
    return "chip chip-warn";
  }
  if (["BLOQUEO", "FALLIDO", "RECHAZADO", "RECHAZADA", "VENCIDA", "ERROR", "CANCELADA", "NO_ACREDITABLE"].includes(e)) {
    return "chip chip-bad";
  }
  return "chip chip-muted";
}

export function periodoAnterior(): { anio: number; mes: number } {
  const hoy = new Date();
  const fecha = new Date(hoy.getFullYear(), hoy.getMonth() - 1, 1);
  return { anio: fecha.getFullYear(), mes: fecha.getMonth() + 1 };
}

export function dosDigitos(valor: number): string {
  return String(valor).padStart(2, "0");
}
