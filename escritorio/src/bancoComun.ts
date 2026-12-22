// Utilidades compartidas de la pantalla Banco y de la mesa de conciliación manual.

export type Movimiento = {
  id: string;
  cuenta_id: string;
  banco: string;
  cuenta: string;
  cuenta_nombre: string;
  fecha: string;
  tipo: string;
  importe: string;
  moneda: string;
  descripcion: string;
  referencia?: string | null;
  saldo?: string | null;
  fecha_valor?: string | null;
  conciliacion?: unknown | null;
  conciliaciones?: unknown[];
};

export type ConceptoDocumento = {
  clave_prod_serv: string;
  clave_unidad: string;
  objeto_imp: string;
  objeto_imp_desc: string;
  descripcion: string;
  cantidad: string;
  valor_unitario: string;
  descuento: string;
  tasa_iva: string;
  iva_exento: boolean;
  tasa_ieps: string;
  importe: string;
};

export type DoctoRep = {
  uuid_factura: string;
  num_parcialidad: number | string;
  imp_pagado: string;
  saldo_anterior: string;
  saldo_insoluto: string;
  moneda_dr: string;
  equivalencia: string;
};

export type ConciliacionDocumento = {
  movimiento_id: string;
  fecha: string;
  tipo: string;
  importe: string;
  moneda: string;
  banco: string;
  cuenta_nombre: string;
  cuenta: string;
  descripcion: string;
  referencia?: string | null;
  origen: string;
  diferencia: string;
  conciliado_en?: string | null;
};

export type DocumentoBanco = {
  tipo_objetivo: "factura" | "rep";
  objetivo_uuid: string;
  direccion: "cobro" | "pago";
  fecha: string;
  moneda: string;
  tipo_cambio: string;
  importe: string;
  contraparte_rfc: string | null;
  contraparte_nombre: string | null;
  metodo_pago: string;
  metodo_pago_desc: string;
  forma_pago: string;
  forma_pago_desc: string;
  uso_cfdi: string;
  uso_cfdi_desc: string;
  exportacion: string;
  exportacion_desc: string;
  regimen_emisor: string;
  regimen_emisor_desc: string;
  regimen_receptor: string;
  regimen_receptor_desc: string;
  tipo_comprobante: string;
  tipo_comprobante_desc: string;
  estatus_sat: string;
  subtotal: string | null;
  descuento: string | null;
  iva_trasladado: string | null;
  iva_retenido: string | null;
  isr_retenido: string | null;
  ieps: string | null;
  elegible: boolean;
  motivo_no_elegible: string;
  descripcion: string;
  conceptos: ConceptoDocumento[];
  doctos: DoctoRep[];
  conciliado: boolean;
  conciliacion: ConciliacionDocumento | null;
};

export type RespuestaDocumentos = {
  total: number;
  limite: number;
  offset: number;
  documentos: DocumentoBanco[];
};

export type RespuestaMovimientos = {
  total: number;
  limite: number;
  offset: number;
  movimientos: Movimiento[];
};

// Misma ventana que aplica el servidor en banco.py (_en_ventana): el movimiento
// bancario puede ser hasta N días posterior al documento o hasta M días anterior.
export const VENTANA_BANCO: Record<string, { bancoDespues: number; bancoAntes: number }> = {
  factura: { bancoDespues: 15, bancoAntes: 3 },
  rep: { bancoDespues: 10, bancoAntes: 2 },
};

export function aCentavos(valor: string | null | undefined): number {
  const texto = String(valor ?? "").trim().replace(/,/g, "");
  if (!texto) return 0;
  const negativo = texto.startsWith("-");
  const limpio = texto.replace(/^[+-]/, "");
  const [entero = "0", fraccion = ""] = limpio.split(".");
  const centavos = Number(entero || "0") * 100 + Number((fraccion + "00").slice(0, 2));
  return negativo ? -centavos : centavos;
}

export function fmtCentavos(centavos: number): string {
  const signo = centavos < 0 ? "-" : "";
  const abs = Math.abs(centavos);
  return `${signo}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

export function fmtDiferencia(centavos: number): string {
  return centavos > 0 ? `+${fmtCentavos(centavos)}` : fmtCentavos(centavos);
}

export function diasEntre(desde: string, hasta: string): number {
  const [a1, m1, d1] = desde.slice(0, 10).split("-").map(Number);
  const [a2, m2, d2] = hasta.slice(0, 10).split("-").map(Number);
  return Math.round((Date.UTC(a2, m2 - 1, d2) - Date.UTC(a1, m1 - 1, d1)) / 86_400_000);
}

export function textoFechaBanco(fechaMovimiento: string, fechaDocumento?: string): string {
  if (!fechaDocumento) return "la fecha del documento no está disponible";
  const dias = diasEntre(fechaDocumento, fechaMovimiento);
  if (dias === 0) return "el movimiento es el mismo día del documento";
  if (dias > 0) return `el movimiento es ${dias} día${dias === 1 ? "" : "s"} después del documento`;
  const antes = Math.abs(dias);
  return `el movimiento es ${antes} día${antes === 1 ? "" : "s"} antes del documento`;
}

export function enVentanaAutomatica(tipo: string | undefined, fechaMovimiento: string, fechaDocumento?: string): boolean | null {
  if (!fechaDocumento) return null;
  const regla = VENTANA_BANCO[tipo || "factura"] || VENTANA_BANCO.factura;
  const dias = diasEntre(fechaDocumento, fechaMovimiento);
  return dias >= -regla.bancoAntes && dias <= regla.bancoDespues;
}

export function textoVentana(tipo: string | undefined): string {
  const regla = VENTANA_BANCO[tipo || "factura"] || VENTANA_BANCO.factura;
  return `ventana automática: hasta ${regla.bancoDespues} días después del documento o ${regla.bancoAntes} días antes`;
}

export function etiquetaDocumento(tipo?: string): string {
  return tipo === "rep" ? "Complemento de pago (REP)" : "Factura PUE";
}

export function etiquetaOrigen(origen: string | undefined): string {
  if (origen === "automatica") return "Automática";
  if (origen === "manual") return "Manual";
  return origen || "Manual";
}

export function textoMotivo(motivo: string): string {
  if (motivo === "importe_y_fecha") return "mismo importe y fecha dentro de la ventana";
  if (motivo === "referencia") return "la referencia o el UUID aparece en la descripción del movimiento";
  return motivo;
}

export function textoVentanaResultado(ventana: boolean | null): string {
  if (ventana === true) return "dentro de la ventana automática";
  if (ventana === false) return "fuera de la ventana automática";
  return "sin fecha del documento";
}
