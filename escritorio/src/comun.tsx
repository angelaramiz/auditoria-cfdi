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

export type TonoEstado = "ok" | "info" | "alerta" | "peligro" | "neutro";

const TONOS_ESTADO: Record<string, TonoEstado> = {
  LISTO: "ok",
  TERMINADO: "ok",
  TERMINADA: "ok",
  ACEPTADO: "ok",
  ACEPTADA: "ok",
  RESUELTO: "ok",
  RESUELTA: "ok",
  CONCILIADO: "ok",
  COMPLETO: "ok",
  VIGENTE: "ok",
  ACREDITABLE: "ok",
  OK: "ok",
  CONSISTENTE: "info",
  EN_PROCESO: "info",
  PROCESANDO: "info",
  MANUAL: "info",
  AUTOMATICO: "neutro",
  AUTOMÁTICO: "neutro",
  BORRADOR: "info",
  EXCEPCION: "peligro",
  BLOQUEO: "peligro",
  ERROR: "peligro",
  FALLIDO: "peligro",
  RECHAZADO: "peligro",
  RECHAZADA: "peligro",
  CANCELADO: "peligro",
  CONTRADICHO: "peligro",
  ALERTA: "alerta",
  EN_REVISION: "alerta",
  REVISION: "alerta",
  REVISIÓN: "alerta",
  SIN_VERIFICAR: "alerta",
  ATRASADA: "alerta",
  PARCIAL: "alerta",
  PENDIENTE: "alerta",
  NO_VERIFICABLE: "alerta",
  VENCIDA: "alerta",
  SIN_AUDITORIA: "neutro",
  SIN_CONSULTAR: "neutro",
  OMITIDO: "neutro",
  OMITIDA: "neutro",
  DESCARTADO: "neutro",
};

const ETIQUETAS_ESTADO_COMUN: Record<string, string> = {
  LISTO: "Listo",
  EXCEPCION: "Excepción",
  SIN_AUDITORIA: "Sin auditoría",
  manual: "Manual",
  automatico: "Automático",
  revision: "Revisión",
  sin_auditoria: "Sin auditoría",
  vigente: "Vigente",
  cancelado: "Cancelado",
  sin_consultar: "Sin consultar",
  ok: "Terminada",
  alerta: "Con alerta",
  bloqueo: "Con bloqueo",
  excepcion: "Excepción",
  omitido: "Omitido",
  error: "Error",
  pendiente: "Pendiente",
  procesando: "En proceso",
  terminado: "Terminado",
  fallido: "Fallido",
};

const SIMBOLOS_TONO: Record<TonoEstado, string> = {
  ok: "✓",
  info: "•",
  alerta: "!",
  peligro: "×",
  neutro: "–",
};

const CLASES_TONO: Record<TonoEstado, string> = {
  ok: "chip-ok",
  info: "chip-info",
  alerta: "chip-warn",
  peligro: "chip-bad",
  neutro: "chip-muted",
};

export function tonoEstado(valor: string): TonoEstado {
  const clave = (valor || "").trim();
  return TONOS_ESTADO[clave.toUpperCase()] || TONOS_ESTADO[clave] || "neutro";
}

export function etiquetaEstado(valor: string): string {
  const clave = (valor || "").trim();
  return ETIQUETAS_ESTADO_COMUN[clave] || ETIQUETAS_ESTADO_COMUN[clave.toLowerCase()] || clave.replace(/_/g, " ");
}

export function simboloTono(tono: TonoEstado): string {
  return SIMBOLOS_TONO[tono];
}

/**
 * Etiqueta de estado que nunca depende solo del color: lleva símbolo y
 * palabra visibles, además del tono semántico.
 */
export function EtiquetaEstado({
  valor,
  etiqueta,
  tono,
  titulo,
}: {
  valor: string;
  etiqueta?: string;
  tono?: TonoEstado;
  titulo?: string;
}) {
  const tonoFinal = tono || tonoEstado(valor);
  const texto = etiqueta ?? etiquetaEstado(valor);
  return (
    <span
      className={`chip ${CLASES_TONO[tonoFinal]}`}
      data-tono={tonoFinal}
      title={titulo}
    >
      <span className="chip-simbolo" aria-hidden="true">{SIMBOLOS_TONO[tonoFinal]}</span>
      {texto}
    </span>
  );
}

export function periodoAnterior(): { anio: number; mes: number } {
  const hoy = new Date();
  const fecha = new Date(hoy.getFullYear(), hoy.getMonth() - 1, 1);
  return { anio: fecha.getFullYear(), mes: fecha.getMonth() + 1 };
}

export function dosDigitos(valor: number): string {
  return String(valor).padStart(2, "0");
}
