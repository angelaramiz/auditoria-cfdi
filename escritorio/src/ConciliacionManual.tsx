import { useEffect, useRef, useState, type ReactNode } from "react";
import { fechaCorta, pedir } from "./api";
import { dosDigitos, mensajeDe } from "./comun";
import {
  aCentavos, enVentanaAutomatica, fmtDiferencia, textoFechaBanco, textoVentana, textoVentanaResultado,
  type ConceptoDocumento, type DocumentoBanco, type Movimiento, type RespuestaDocumentos, type RespuestaMovimientos,
} from "./bancoComun";

type Props = {
  servidor: string;
  token: string;
  puedeEditar: boolean;
  anio: number;
  mes: number;
  recarga: number;
  movimientoInicial: { movimiento: Movimiento; nonce: number } | null;
  onConciliado: (texto: string) => void;
  onError: (texto: string) => void;
};

function primerDia(anio: number, mes: number): string {
  return `${anio}-${dosDigitos(mes)}-01`;
}

function ultimoDia(anio: number, mes: number): string {
  const dia = new Date(Date.UTC(anio, mes, 0)).getUTCDate();
  return `${anio}-${dosDigitos(mes)}-${dosDigitos(dia)}`;
}

function claveDoc(doc: DocumentoBanco): string {
  return `${doc.tipo_objetivo}:${doc.objetivo_uuid}`;
}

function normalizar(texto: string): string {
  return texto.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase();
}

function pistaReferencia(mov: Movimiento, doc: DocumentoBanco): "" | "uuid" | "rfc" {
  const texto = normalizar(`${mov.descripcion || ""} ${mov.referencia || ""}`);
  const textos = texto.replace(/-/g, " ");
  const uuid = (doc.objetivo_uuid || "").toUpperCase();
  if (uuid && (texto.includes(uuid) || textos.includes(uuid.replace(/-/g, " ")) || (uuid.length >= 8 && texto.includes(uuid.slice(0, 8))))) {
    return "uuid";
  }
  for (const docto of doc.doctos) {
    const relacionado = (docto.uuid_factura || "").toUpperCase();
    if (relacionado && (texto.includes(relacionado) || textos.includes(relacionado.replace(/-/g, " ")) || texto.includes(relacionado.slice(0, 8)))) {
      return "uuid";
    }
  }
  const rfc = (doc.contraparte_rfc || "").toUpperCase();
  if (rfc && texto.includes(rfc)) return "rfc";
  return "";
}

function textoClave(codigo: string | null | undefined, descripcion: string | null | undefined): string {
  const clave = (codigo || "").trim();
  if (!clave) return "—";
  const desc = (descripcion || "").trim();
  return desc ? `${clave} · ${desc}` : clave;
}

function etiquetaTipoDoc(doc: DocumentoBanco): string {
  if (doc.tipo_objetivo === "rep") return "Complemento de pago (REP)";
  if (doc.metodo_pago === "PPD") return "Factura PPD";
  return "Factura PUE";
}

function porcentajeIva(c: ConceptoDocumento): string {
  if (c.iva_exento) return "Exento";
  const tasa = Number(c.tasa_iva || 0);
  if (!Number.isFinite(tasa) || tasa === 0) return "0%";
  return `${(tasa * 100).toLocaleString("es-MX", { maximumFractionDigits: 4 })}%`;
}

async function copiarTexto(texto: string): Promise<boolean> {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(texto);
      return true;
    }
  } catch {
    // Se intenta el respaldo con textarea.
  }
  try {
    const area = document.createElement("textarea");
    area.value = texto;
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

function Dato({ etiqueta, children }: { etiqueta: string; children: ReactNode }) {
  return (
    <>
      <dt>{etiqueta}</dt>
      <dd>{children}</dd>
    </>
  );
}

export default function ConciliacionManual({
  servidor,
  token,
  puedeEditar,
  anio,
  mes,
  recarga,
  movimientoInicial,
  onConciliado,
  onError,
}: Props) {
  const [textoMov, setTextoMov] = useState("");
  const [textoMovAplicado, setTextoMovAplicado] = useState("");
  const [alcanceTodo, setAlcanceTodo] = useState(false);
  const [soloPendientes, setSoloPendientes] = useState(true);
  const [movimientos, setMovimientos] = useState<Movimiento[]>([]);
  const [totalMov, setTotalMov] = useState(0);
  const [cargandoMov, setCargandoMov] = useState(false);
  const [errorMov, setErrorMov] = useState("");
  const [movSeleccionado, setMovSeleccionado] = useState<Movimiento | null>(null);

  const [textoDoc, setTextoDoc] = useState("");
  const [textoDocAplicado, setTextoDocAplicado] = useState("");
  const [tipoDoc, setTipoDoc] = useState("todos");
  const [soloDisponibles, setSoloDisponibles] = useState(false);
  const [mismoSentido, setMismoSentido] = useState(true);
  const [documentos, setDocumentos] = useState<DocumentoBanco[]>([]);
  const [totalDocs, setTotalDocs] = useState(0);
  const [cargandoDocs, setCargandoDocs] = useState(false);
  const [errorDocs, setErrorDocs] = useState("");
  const [docSeleccionado, setDocSeleccionado] = useState<DocumentoBanco | null>(null);

  const [conciliando, setConciliando] = useState(false);
  const [avisoLocal, setAvisoLocal] = useState("");
  const [refrescar, setRefrescar] = useState(0);
  const raizRef = useRef<HTMLDivElement | null>(null);
  const nonceVisto = useRef(0);

  useEffect(() => {
    const t = window.setTimeout(() => setTextoMovAplicado(textoMov.trim()), 250);
    return () => window.clearTimeout(t);
  }, [textoMov]);

  useEffect(() => {
    const t = window.setTimeout(() => setTextoDocAplicado(textoDoc.trim()), 250);
    return () => window.clearTimeout(t);
  }, [textoDoc]);

  useEffect(() => {
    if (!movimientoInicial || movimientoInicial.nonce === nonceVisto.current) return;
    nonceVisto.current = movimientoInicial.nonce;
    setMovSeleccionado(movimientoInicial.movimiento);
    setDocSeleccionado(null);
    setTextoMov("");
    setTextoMovAplicado("");
    setAlcanceTodo(false);
    setSoloPendientes(true);
    setAvisoLocal("");
    raizRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [movimientoInicial]);

  useEffect(() => {
    let activo = true;
    setCargandoMov(true);
    setErrorMov("");
    const parametros = new URLSearchParams({ limite: "200" });
    if (!alcanceTodo) {
      parametros.set("desde", primerDia(anio, mes));
      parametros.set("hasta", ultimoDia(anio, mes));
    }
    if (soloPendientes) parametros.set("estado", "sin_conciliar");
    if (textoMovAplicado) parametros.set("texto", textoMovAplicado);
    pedir<RespuestaMovimientos>(servidor, token, `/api/v1/banco/movimientos?${parametros.toString()}`)
      .then((r) => {
        if (!activo) return;
        setMovimientos(r.movimientos);
        setTotalMov(r.total);
      })
      .catch((e) => {
        if (!activo) return;
        setMovimientos([]);
        setTotalMov(0);
        setErrorMov(mensajeDe(e));
      })
      .finally(() => {
        if (activo) setCargandoMov(false);
      });
    return () => {
      activo = false;
    };
  }, [servidor, token, anio, mes, alcanceTodo, soloPendientes, textoMovAplicado, recarga, refrescar]);

  useEffect(() => {
    let activo = true;
    setCargandoDocs(true);
    setErrorDocs("");
    const parametros = new URLSearchParams({ limite: "100" });
    if (textoDocAplicado) parametros.set("texto", textoDocAplicado);
    if (tipoDoc !== "todos") parametros.set("tipo", tipoDoc);
    if (soloDisponibles) parametros.set("disponible", "true");
    if (mismoSentido && movSeleccionado) {
      parametros.set("direccion", movSeleccionado.tipo === "abono" ? "cobro" : "pago");
      parametros.set("moneda", movSeleccionado.moneda);
    }
    pedir<RespuestaDocumentos>(servidor, token, `/api/v1/banco/documentos?${parametros.toString()}`)
      .then((r) => {
        if (!activo) return;
        setDocumentos(r.documentos);
        setTotalDocs(r.total);
      })
      .catch((e) => {
        if (!activo) return;
        setDocumentos([]);
        setTotalDocs(0);
        setErrorDocs(mensajeDe(e));
      })
      .finally(() => {
        if (activo) setCargandoDocs(false);
      });
    return () => {
      activo = false;
    };
  }, [servidor, token, textoDocAplicado, tipoDoc, soloDisponibles, mismoSentido, movSeleccionado, recarga, refrescar]);

  const comparacion = movSeleccionado && docSeleccionado ? (() => {
    const movC = aCentavos(movSeleccionado.importe);
    const docC = aCentavos(docSeleccionado.importe);
    const difC = docC - movC;
    const direccionEsperada = movSeleccionado.tipo === "abono" ? "cobro" : "pago";
    return {
      difC,
      direccionEsperada,
      direccionOk: docSeleccionado.direccion === direccionEsperada,
      monedaOk: (docSeleccionado.moneda || "").toUpperCase() === (movSeleccionado.moneda || "").toUpperCase(),
      importeOk: difC === 0,
      ventana: enVentanaAutomatica(docSeleccionado.tipo_objetivo, movSeleccionado.fecha, docSeleccionado.fecha),
      pista: pistaReferencia(movSeleccionado, docSeleccionado),
    };
  })() : null;

  const movimientoYaConciliado = Boolean(
    movSeleccionado && (movSeleccionado.conciliacion || (movSeleccionado.conciliaciones?.length ?? 0) > 0),
  );
  const motivoBloqueo = !movSeleccionado || !docSeleccionado
    ? "Elige un movimiento y un documento para conciliar."
    : !puedeEditar
      ? "Tu rol es de solo lectura: no puedes conciliar."
      : docSeleccionado.conciliado
        ? "Ese documento ya está conciliado con otro movimiento."
        : !docSeleccionado.elegible
          ? docSeleccionado.motivo_no_elegible || "Ese documento no se puede conciliar."
          : movimientoYaConciliado
            ? "El movimiento ya está conciliado; quita el enlace antes de reasignarlo."
            : "";
  const faltanClavesFactura = Boolean(
    docSeleccionado && docSeleccionado.tipo_objetivo === "factura"
    && (!docSeleccionado.uso_cfdi || !docSeleccionado.regimen_emisor || !docSeleccionado.regimen_receptor),
  );

  function limpiarSeleccion() {
    setMovSeleccionado(null);
    setDocSeleccionado(null);
    setAvisoLocal("");
  }

  async function conciliar() {
    if (!movSeleccionado || !docSeleccionado || motivoBloqueo) return;
    setConciliando(true);
    setAvisoLocal("");
    try {
      await pedir(servidor, token, `/api/v1/banco/movimientos/${movSeleccionado.id}/conciliar`, {
        method: "POST",
        body: JSON.stringify({ tipo_objetivo: docSeleccionado.tipo_objetivo, objetivo_uuid: docSeleccionado.objetivo_uuid }),
      });
      const referencia = `${docSeleccionado.tipo_objetivo === "rep" ? "el complemento REP" : "la factura"} ${docSeleccionado.objetivo_uuid.slice(0, 8)}…`;
      onConciliado(`Movimiento conciliado manualmente con ${referencia}.`);
      setMovSeleccionado(null);
      setDocSeleccionado(null);
      setRefrescar((v) => v + 1);
    } catch (e) {
      onError(mensajeDe(e));
    } finally {
      setConciliando(false);
    }
  }

  async function copiarPlantilla() {
    if (!movSeleccionado && !docSeleccionado) return;
    const lineas: string[] = ["Campo\tValor"];
    if (movSeleccionado) {
      const m = movSeleccionado;
      lineas.push(
        `Movimiento bancario\t${m.fecha} · ${m.tipo === "abono" ? "abono (cobro)" : "cargo (pago)"} · ${m.importe} ${m.moneda}`,
        `Banco y cuenta\t${m.banco} · ${m.cuenta_nombre || m.cuenta} · ${m.cuenta}`,
        `Descripción del movimiento\t${m.descripcion || ""}`,
        `Referencia del movimiento\t${m.referencia || ""}`,
      );
    }
    if (docSeleccionado) {
      const d = docSeleccionado;
      lineas.push(
        `Documento\t${etiquetaTipoDoc(d)} · ${d.tipo_comprobante} ${d.tipo_comprobante_desc} · UUID ${d.objetivo_uuid}`,
        `Dirección\t${d.direccion}`,
        `Fecha del documento\t${d.fecha}`,
        `Contraparte\t${d.contraparte_nombre || ""} · ${d.contraparte_rfc || ""}`,
        `Importe\t${d.importe} ${d.moneda} · tipo de cambio ${d.tipo_cambio || ""}`,
        `Método de pago\t${textoClave(d.metodo_pago, d.metodo_pago_desc)}`,
        `Forma de pago\t${textoClave(d.forma_pago, d.forma_pago_desc)}`,
        `Uso de CFDI\t${textoClave(d.uso_cfdi, d.uso_cfdi_desc)}`,
        `Exportación\t${textoClave(d.exportacion, d.exportacion_desc)}`,
        `Régimen fiscal emisor\t${textoClave(d.regimen_emisor, d.regimen_emisor_desc)}`,
        `Régimen fiscal receptor\t${textoClave(d.regimen_receptor, d.regimen_receptor_desc)}`,
        `Estatus SAT\t${d.estatus_sat}`,
      );
      if (d.tipo_objetivo === "factura") {
        lineas.push(
          `Subtotal\t${d.subtotal ?? ""}`,
          `Descuento\t${d.descuento ?? ""}`,
          `IVA trasladado\t${d.iva_trasladado ?? ""}`,
          `IVA retenido\t${d.iva_retenido ?? ""}`,
          `ISR retenido\t${d.isr_retenido ?? ""}`,
          `IEPS\t${d.ieps ?? ""}`,
        );
        for (const [i, c] of d.conceptos.entries()) {
          lineas.push(
            `Concepto ${i + 1}\t${c.clave_prod_serv} · Unidad ${c.clave_unidad} · Objeto ${textoClave(c.objeto_imp, c.objeto_imp_desc)} · ${c.descripcion} · ${c.cantidad} × ${c.valor_unitario} · IVA ${porcentajeIva(c)} · ${c.importe}`,
          );
        }
      } else {
        for (const [i, x] of d.doctos.entries()) {
          lineas.push(
            `Documento relacionado ${i + 1}\t${x.uuid_factura} · parcialidad ${x.num_parcialidad} · pagado ${x.imp_pagado} ${x.moneda_dr} · saldo insoluto ${x.saldo_insoluto}`,
          );
        }
      }
    }
    if (comparacion && movSeleccionado && docSeleccionado) {
      lineas.push(
        `Coincidencia de dirección\t${comparacion.direccionOk ? "sí" : "no"}`,
        `Coincidencia de moneda\t${comparacion.monedaOk ? "sí" : "no"}`,
        `Diferencia de importe\t${fmtDiferencia(comparacion.difC)} ${movSeleccionado.moneda}`,
        `Ventana de fecha\t${textoVentanaResultado(comparacion.ventana)}`,
        `Pista de referencia\t${comparacion.pista || "ninguna"}`,
      );
    }
    const ok = await copiarTexto(lineas.join("\n"));
    setAvisoLocal(ok ? "Plantilla copiada al portapapeles (TSV para Excel o Google Sheets)." : "No se pudo copiar la plantilla.");
  }

  return (
    <div className="mesa-manual" ref={raizRef}>
      <div className="mesa-cabecera">
        <div>
          <h4 className="subtitulo">Mesa de conciliación manual</h4>
          <p className="nota">
            Busca el movimiento en el estado de cuenta y la factura PUE o el complemento de pago (REP) con todas sus claves del SAT.
            La plantilla compara importe, moneda, dirección, fecha y referencia con aritmética exacta; la IA no decide nada y tú confirmas el enlace.
          </p>
        </div>
        {(movSeleccionado || docSeleccionado) && (
          <button className="boton boton-fantasma" type="button" onClick={limpiarSeleccion}>Limpiar selección</button>
        )}
      </div>

      <div className="mesa-buscadores">
        <div className="mesa-buscador" aria-label="Buscador del estado de cuenta">
          <div className="mesa-paso">
            <span className="mesa-numero">1</span>
            <strong>Estado de cuenta</strong>
            <span className="subtexto">{cargandoMov ? "Buscando." : `${totalMov} movimiento(s)`}</span>
          </div>
          <label className="mesa-buscar">
            Buscar en el estado de cuenta
            <input
              type="search"
              value={textoMov}
              onChange={(e) => setTextoMov(e.target.value)}
              placeholder="Descripción, referencia, importe o fecha"
            />
          </label>
          <div className="mesa-opciones">
            <label className="mesa-check">
              <input type="checkbox" checked={soloPendientes} onChange={(e) => setSoloPendientes(e.target.checked)} />
              Solo sin conciliar
            </label>
            <label className="mesa-check">
              <input type="checkbox" checked={alcanceTodo} onChange={(e) => setAlcanceTodo(e.target.checked)} />
              Todo el historial
            </label>
            {!alcanceTodo && <span className="subtexto">Mes {dosDigitos(mes)}/{anio}</span>}
          </div>
          {errorMov && <div className="aviso aviso-error">{errorMov}</div>}
          <div className="mesa-lista" role="listbox" aria-label="Movimientos del estado de cuenta">
            {movimientos.map((mov) => {
              const activo = movSeleccionado?.id === mov.id;
              const conciliado = Boolean(mov.conciliacion) || (mov.conciliaciones?.length ?? 0) > 0;
              return (
                <button
                  key={mov.id}
                  type="button"
                  role="option"
                  aria-selected={activo}
                  className={`mesa-item${activo ? " activo" : ""}`}
                  onClick={() => { setMovSeleccionado(mov); setAvisoLocal(""); }}
                >
                  <span className="mesa-item-fila">
                    <span><strong>{fechaCorta(mov.fecha)}</strong> · {mov.tipo === "abono" ? "abono (cobro)" : "cargo (pago)"}</span>
                    <strong className="mesa-importe">{mov.importe} {mov.moneda}</strong>
                  </span>
                  <span className="mesa-item-desc">
                    {mov.descripcion || "(sin descripción)"}{mov.referencia ? ` · ref. ${mov.referencia}` : ""}
                  </span>
                  <span className="mesa-item-fila mesa-item-pie">
                    <span className="subtexto">{mov.banco} · {mov.cuenta_nombre || mov.cuenta}</span>
                    <span className={conciliado ? "chip chip-ok" : "chip chip-warn"}>{conciliado ? "Conciliado" : "Sin conciliar"}</span>
                  </span>
                </button>
              );
            })}
            {!cargandoMov && movimientos.length === 0 && (
              <div className="mesa-vacio">
                {errorMov ? "No se pudieron cargar los movimientos." : textoMovAplicado ? "Ningún movimiento coincide con la búsqueda." : "No hay movimientos con estos filtros."}
              </div>
            )}
            {cargandoMov && movimientos.length === 0 && <div className="mesa-vacio">Cargando movimientos.</div>}
          </div>
          {totalMov > movimientos.length && (
            <span className="subtexto">Se muestran {movimientos.length} de {totalMov}; afina la búsqueda o cambia el mes.</span>
          )}
        </div>

        <div className="mesa-buscador" aria-label="Facturas y complementos de pago">
          <div className="mesa-paso">
            <span className="mesa-numero">2</span>
            <strong>Facturas y complementos</strong>
            <span className="subtexto">{cargandoDocs ? "Buscando." : `${totalDocs} documento(s)`}</span>
          </div>
          <label className="mesa-buscar">
            Buscar factura o REP
            <input
              type="search"
              value={textoDoc}
              onChange={(e) => setTextoDoc(e.target.value)}
              placeholder="UUID, RFC, nombre, concepto o importe"
            />
          </label>
          <div className="mesa-opciones">
            <label className="mesa-check">
              Tipo
              <select value={tipoDoc} onChange={(e) => setTipoDoc(e.target.value)}>
                <option value="todos">Facturas y REP</option>
                <option value="factura">Solo facturas</option>
                <option value="rep">Solo complementos (REP)</option>
              </select>
            </label>
            <label className="mesa-check">
              <input type="checkbox" checked={soloDisponibles} onChange={(e) => setSoloDisponibles(e.target.checked)} />
              Solo disponibles
            </label>
            <label
              className="mesa-check"
              title="Filtra por el sentido y la moneda del movimiento seleccionado"
            >
              <input
                type="checkbox"
                checked={mismoSentido}
                disabled={!movSeleccionado}
                onChange={(e) => setMismoSentido(e.target.checked)}
              />
              Mismo sentido y moneda
            </label>
          </div>
          <p className="subtexto mesa-ayuda">
            {movSeleccionado && mismoSentido
              ? `Mostrando documentos de ${movSeleccionado.tipo === "abono" ? "cobro" : "pago"} en ${movSeleccionado.moneda}.`
              : "Elige un movimiento para filtrar por sentido y moneda, o desmarca la casilla para ver todos."}
          </p>
          {errorDocs && <div className="aviso aviso-error">{errorDocs}</div>}
          <div className="mesa-lista" role="listbox" aria-label="Facturas y complementos de pago">
            {documentos.map((doc) => {
              const activo = docSeleccionado ? claveDoc(docSeleccionado) === claveDoc(doc) : false;
              const estado = doc.conciliado
                ? { texto: "Ya conciliado", clase: "chip chip-ok" }
                : !doc.elegible
                  ? { texto: doc.metodo_pago === "PPD" ? "PPD: usar REP" : "No elegible", clase: "chip chip-bad" }
                  : { texto: "Disponible", clase: "chip chip-muted" };
              const claves = doc.tipo_objetivo === "factura"
                ? [
                    doc.metodo_pago ? `${doc.metodo_pago}` : "",
                    doc.forma_pago ? `${doc.forma_pago} ${doc.forma_pago_desc}` : "",
                    doc.uso_cfdi ? `Uso ${doc.uso_cfdi}` : "",
                    doc.regimen_receptor ? `Rég. ${doc.regimen_receptor}` : "",
                  ].filter(Boolean).join(" · ")
                : [doc.forma_pago ? `${doc.forma_pago} ${doc.forma_pago_desc}` : "", "REP"].filter(Boolean).join(" · ");
              return (
                <button
                  key={claveDoc(doc)}
                  type="button"
                  role="option"
                  aria-selected={activo}
                  className={`mesa-item${activo ? " activo" : ""}`}
                  onClick={() => { setDocSeleccionado(doc); setAvisoLocal(""); }}
                >
                  <span className="mesa-item-fila">
                    <span>
                      <strong>{etiquetaTipoDoc(doc)}</strong> · {doc.direccion === "cobro" ? "cobro" : "pago"} · {fechaCorta(doc.fecha)}
                    </span>
                    <strong className="mesa-importe">{doc.importe} {doc.moneda}</strong>
                  </span>
                  <span className="mesa-item-desc">
                    {doc.contraparte_nombre || "Sin nombre de contraparte"} · {doc.contraparte_rfc || "—"}
                  </span>
                  <span className="mesa-item-claves">{claves || "Sin claves de pago"}</span>
                  <span className="mesa-item-fila mesa-item-pie">
                    <span className="subtexto mesa-uuid" title={doc.objetivo_uuid}>
                      UUID {doc.objetivo_uuid.slice(0, 8)}…{doc.objetivo_uuid.slice(-4)}
                    </span>
                    <span className={estado.clase}>{estado.texto}</span>
                  </span>
                </button>
              );
            })}
            {!cargandoDocs && documentos.length === 0 && (
              <div className="mesa-vacio">
                {errorDocs ? "No se pudieron cargar los documentos." : textoDocAplicado ? "Ningún documento coincide con la búsqueda." : "No hay documentos con estos filtros."}
              </div>
            )}
            {cargandoDocs && documentos.length === 0 && <div className="mesa-vacio">Cargando documentos.</div>}
          </div>
          {totalDocs > documentos.length && (
            <span className="subtexto">Se muestran {documentos.length} de {totalDocs}; afina la búsqueda.</span>
          )}
        </div>
      </div>

      <div className="plantilla-conciliacion" aria-label="Plantilla de conciliación manual">
        <div className="plantilla-cabecera">
          <div>
            <strong>Plantilla de conciliación manual</strong>
            <div className="subtexto">Ficha con todos los detalles y claves del SAT del movimiento y del documento elegidos.</div>
          </div>
          {comparacion && movSeleccionado && docSeleccionado && (
            <span className={comparacion.direccionOk && comparacion.monedaOk && comparacion.importeOk && !motivoBloqueo ? "chip chip-ok" : "chip chip-warn"}>
              {comparacion.direccionOk && comparacion.monedaOk && comparacion.importeOk
                ? motivoBloqueo ? "Coincide, pero no se puede conciliar" : "Coincide: listo para conciliar"
                : "Revisa las diferencias"}
            </span>
          )}
        </div>

        <div className="comparacion-banco plantilla-par">
          <div className="comparacion-lado">
            <span className="comparacion-titulo">Movimiento bancario</span>
            {movSeleccionado ? (
              <dl className="plantilla-datos">
                <Dato etiqueta="Fecha"><span>{fechaCorta(movSeleccionado.fecha)}</span></Dato>
                <Dato etiqueta="Tipo">{movSeleccionado.tipo === "abono" ? "Abono: entra dinero (cobro)" : "Cargo: sale dinero (pago)"}</Dato>
                <Dato etiqueta="Importe"><strong>{movSeleccionado.importe} {movSeleccionado.moneda}</strong></Dato>
                <Dato etiqueta="Banco">{movSeleccionado.banco} · {movSeleccionado.cuenta_nombre || movSeleccionado.cuenta}</Dato>
                <Dato etiqueta="Cuenta"><span className="mono">{movSeleccionado.cuenta}</span></Dato>
                <Dato etiqueta="Descripción">{movSeleccionado.descripcion || "—"}</Dato>
                <Dato etiqueta="Referencia">{movSeleccionado.referencia || "—"}</Dato>
                {movSeleccionado.saldo && <Dato etiqueta="Saldo">{movSeleccionado.saldo}</Dato>}
              </dl>
            ) : (
              <span className="subtexto">Elige un movimiento en el buscador del estado de cuenta (paso 1).</span>
            )}
          </div>
          <div className="comparacion-vs" aria-hidden="true">se cruza con</div>
          <div className="comparacion-lado">
            <span className="comparacion-titulo">{docSeleccionado ? etiquetaTipoDoc(docSeleccionado) : "Factura PUE o REP"}</span>
            {docSeleccionado ? (
              <>
                <dl className="plantilla-datos">
                  <Dato etiqueta="UUID"><span className="mono">{docSeleccionado.objetivo_uuid}</span></Dato>
                  <Dato etiqueta="Dirección">{docSeleccionado.direccion === "cobro" ? "Cobro: a favor de la empresa" : "Pago: a cargo de la empresa"}</Dato>
                  <Dato etiqueta="Fecha">{fechaCorta(docSeleccionado.fecha)}</Dato>
                  <Dato etiqueta="Contraparte">{docSeleccionado.contraparte_nombre || "Sin nombre"} · {docSeleccionado.contraparte_rfc || "—"}</Dato>
                  <Dato etiqueta="Importe"><strong>{docSeleccionado.importe} {docSeleccionado.moneda}</strong> · tipo de cambio {docSeleccionado.tipo_cambio || "—"}</Dato>
                  <Dato etiqueta="Tipo de comprobante">{textoClave(docSeleccionado.tipo_comprobante, docSeleccionado.tipo_comprobante_desc)}</Dato>
                  <Dato etiqueta="Estatus SAT">{docSeleccionado.estatus_sat || "—"}</Dato>
                  {docSeleccionado.tipo_objetivo === "factura" && (
                    <>
                      <Dato etiqueta="Método de pago">{textoClave(docSeleccionado.metodo_pago, docSeleccionado.metodo_pago_desc)}</Dato>
                      <Dato etiqueta="Forma de pago">{textoClave(docSeleccionado.forma_pago, docSeleccionado.forma_pago_desc)}</Dato>
                      <Dato etiqueta="Uso de CFDI">{textoClave(docSeleccionado.uso_cfdi, docSeleccionado.uso_cfdi_desc)}</Dato>
                      <Dato etiqueta="Exportación">{textoClave(docSeleccionado.exportacion, docSeleccionado.exportacion_desc)}</Dato>
                      <Dato etiqueta="Régimen fiscal emisor">{textoClave(docSeleccionado.regimen_emisor, docSeleccionado.regimen_emisor_desc)}</Dato>
                      <Dato etiqueta="Régimen fiscal receptor">{textoClave(docSeleccionado.regimen_receptor, docSeleccionado.regimen_receptor_desc)}</Dato>
                      <Dato etiqueta="Subtotal">{docSeleccionado.subtotal ?? "—"}</Dato>
                      <Dato etiqueta="Descuento">{docSeleccionado.descuento ?? "—"}</Dato>
                      <Dato etiqueta="IVA trasladado">{docSeleccionado.iva_trasladado ?? "—"}</Dato>
                      <Dato etiqueta="IVA retenido">{docSeleccionado.iva_retenido ?? "—"}</Dato>
                      <Dato etiqueta="ISR retenido">{docSeleccionado.isr_retenido ?? "—"}</Dato>
                      <Dato etiqueta="IEPS">{docSeleccionado.ieps ?? "—"}</Dato>
                    </>
                  )}
                  {docSeleccionado.tipo_objetivo === "rep" && (
                    <Dato etiqueta="Forma de pago">{textoClave(docSeleccionado.forma_pago, docSeleccionado.forma_pago_desc)}</Dato>
                  )}
                </dl>
                {faltanClavesFactura && (
                  <span className="subtexto">Las claves marcadas con — no estaban guardadas en esta factura; se capturan al reimportar su XML.</span>
                )}
                {docSeleccionado.tipo_objetivo === "factura" && (
                  <div className="plantilla-conceptos">
                    <span className="plantilla-subtitulo">Conceptos ({docSeleccionado.conceptos.length})</span>
                    {docSeleccionado.conceptos.map((c, i) => (
                      <div key={`${c.clave_prod_serv}-${i}`} className="plantilla-concepto">
                        <div className="plantilla-concepto-desc">{c.descripcion}</div>
                        <div className="subtexto">
                          Clave SAT {c.clave_prod_serv || "—"} · Unidad {c.clave_unidad || "—"} · Objeto {textoClave(c.objeto_imp, c.objeto_imp_desc)} ·{" "}
                          {c.cantidad} × {c.valor_unitario} · IVA {porcentajeIva(c)} · Importe {c.importe}
                        </div>
                      </div>
                    ))}
                    {docSeleccionado.conceptos.length === 0 && <span className="subtexto">Sin conceptos capturados.</span>}
                  </div>
                )}
                {docSeleccionado.tipo_objetivo === "rep" && (
                  <div className="plantilla-conceptos">
                    <span className="plantilla-subtitulo">Documentos que paga ({docSeleccionado.doctos.length})</span>
                    {docSeleccionado.doctos.map((x, i) => (
                      <div key={`${x.uuid_factura}-${i}`} className="plantilla-concepto">
                        <div className="mono">{x.uuid_factura}</div>
                        <div className="subtexto">
                          Parcialidad {x.num_parcialidad} · pagado {x.imp_pagado} {x.moneda_dr} · saldo anterior {x.saldo_anterior} · saldo insoluto {x.saldo_insoluto} · equivalencia {x.equivalencia}
                        </div>
                      </div>
                    ))}
                    {docSeleccionado.doctos.length === 0 && <span className="subtexto">Sin documentos relacionados.</span>}
                  </div>
                )}
                {docSeleccionado.conciliado && docSeleccionado.conciliacion && (
                  <div className="aviso aviso-info plantilla-aviso">
                    Ya está conciliado con el movimiento del {fechaCorta(docSeleccionado.conciliacion.fecha)} por {docSeleccionado.conciliacion.importe} {docSeleccionado.conciliacion.moneda} ({docSeleccionado.conciliacion.banco} · {docSeleccionado.conciliacion.descripcion}).
                  </div>
                )}
                {!docSeleccionado.elegible && docSeleccionado.motivo_no_elegible && (
                  <div className="aviso aviso-error plantilla-aviso">{docSeleccionado.motivo_no_elegible}</div>
                )}
              </>
            ) : (
              <span className="subtexto">Elige una factura o complemento en la lista de la derecha (paso 2).</span>
            )}
          </div>
        </div>

        {comparacion && movSeleccionado && docSeleccionado && (
          <>
            <div className="comparacion-hechos plantilla-hechos" aria-label="Coincidencias">
              <span className={comparacion.direccionOk ? "hecho-ok" : "hecho-alerta"}>
                Dirección: el movimiento es {movSeleccionado.tipo === "abono" ? "abono (cobro)" : "cargo (pago)"} y el documento es de {docSeleccionado.direccion} → {comparacion.direccionOk ? "coincide" : "no corresponde"}
              </span>
              <span className={comparacion.monedaOk ? "hecho-ok" : "hecho-alerta"}>
                Moneda: movimiento {movSeleccionado.moneda} vs documento {docSeleccionado.moneda} → {comparacion.monedaOk ? "coincide" : "no coincide"}
              </span>
              <span className={comparacion.importeOk ? "hecho-ok" : "hecho-alerta"}>
                Importe: documento {docSeleccionado.importe} vs movimiento {movSeleccionado.importe} → {comparacion.importeOk ? "coincide al centavo" : `diferencia ${fmtDiferencia(comparacion.difC)} ${movSeleccionado.moneda}`}
              </span>
              <span className={comparacion.ventana === false ? "hecho-alerta" : "hecho-ok"}>
                Fecha: {textoFechaBanco(movSeleccionado.fecha, docSeleccionado.fecha)} ({textoVentanaResultado(comparacion.ventana)}; {textoVentana(docSeleccionado.tipo_objetivo)})
              </span>
              <span className={comparacion.pista ? "hecho-ok" : ""}>
                {comparacion.pista === "uuid"
                  ? "Referencia: el UUID del documento aparece en la descripción o referencia del movimiento"
                  : comparacion.pista === "rfc"
                    ? "Referencia: el RFC de la contraparte aparece en la descripción o referencia del movimiento"
                    : "Referencia: el UUID o RFC del documento no aparecen en el movimiento (puede ser normal)"}
              </span>
              {movimientoYaConciliado && (
                <span className="hecho-alerta">El movimiento seleccionado ya está conciliado; quita el enlace para reasignarlo.</span>
              )}
            </div>
            <div className="plantilla-acciones">
              {puedeEditar ? (
                <button
                  className="boton boton-primario"
                  type="button"
                  disabled={conciliando || Boolean(motivoBloqueo)}
                  onClick={() => void conciliar()}
                >
                  {conciliando ? "Conciliando." : "Conciliar movimiento con este documento"}
                </button>
              ) : (
                <span className="chip chip-muted">Solo lectura</span>
              )}
              <span className="subtexto plantilla-nota">
                {motivoBloqueo || (comparacion.importeOk
                  ? "Importe exacto al centavo. Al confirmar se enlaza el movimiento con el documento."
                  : `Se guardará una diferencia de ${fmtDiferencia(comparacion.difC)} ${movSeleccionado.moneda}; el servidor valida dirección, moneda y que el documento esté libre.`)}
              </span>
              <button className="boton boton-fantasma" type="button" onClick={() => void copiarPlantilla()}>
                Copiar plantilla
              </button>
            </div>
          </>
        )}

        {(!movSeleccionado || !docSeleccionado) && (movSeleccionado || docSeleccionado) && (
          <div className="plantilla-acciones">
            <span className="subtexto plantilla-nota">
              {!movSeleccionado ? "Falta elegir el movimiento bancario en el paso 1." : "Falta elegir la factura o el REP en el paso 2."}
            </span>
            <button className="boton boton-fantasma" type="button" onClick={() => void copiarPlantilla()}>
              Copiar plantilla
            </button>
          </div>
        )}

        {avisoLocal && <div className="aviso aviso-info">{avisoLocal}</div>}
      </div>
    </div>
  );
}
