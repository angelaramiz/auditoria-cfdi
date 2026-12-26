import { FormEvent, useEffect, useRef, useState } from "react";
import { Factura, fechaHora, pedir } from "./api";
import { EtiquetaEstado, mensajeDe } from "./comun";
import HojaCalculo, { type CeldaPie, type ColumnaHoja, type FilaHoja, type OrdenHoja } from "./HojaCalculo";

const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];
const LIMITE = 100;

type TotalesFacturas = {
  facturas: number;
  importe_mxn: string;
  facturas_mxn: number;
  facturas_otra_moneda: number;
  por_moneda: Record<string, number>;
  por_estado: Record<string, number>;
  por_fuente: Record<string, number>;
  con_bloqueos: number;
  bloqueos_abiertos: number;
  hallazgos: number;
};

type RespuestaFacturas = {
  facturas: Factura[];
  total: number;
  limite: number;
  offset: number;
  paginas: number;
  pagina: number;
  totales: TotalesFacturas;
  orden: OrdenHoja;
};

type Props = {
  servidor: string;
  token: string;
  recarga: number;
  alAbrirDetalle: (uuid: string) => void;
  alCambiarTotal?: (total: number) => void;
};

function fechaDiaMesAnio(iso: string | null | undefined): string {
  if (!iso) return "—";
  const partes = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!partes) return iso;
  return `${partes[3]}/${partes[2]}/${partes[1]}`;
}

function etiquetaFuente(fuente: string | undefined): string {
  if (fuente === "manual") return "Manual";
  if (fuente === "revision") return "Revisión";
  if (fuente === "automatico") return "Automático";
  return "Sin auditoría";
}

function etiquetaEstadoFactura(estado: string): string {
  if (estado === "LISTO") return "Listo";
  if (estado === "EXCEPCION") return "Excepción";
  if (estado === "SIN_AUDITORIA") return "Sin auditoría";
  return estado;
}

function tonoFuente(fuente: string | undefined): "info" | "neutro" | "alerta" {
  if (fuente === "manual") return "info";
  if (fuente === "revision") return "alerta";
  return "neutro";
}

function etiquetaEstatusSat(estatus: string | null | undefined): string {
  const valor = (estatus || "sin_consultar").toLowerCase();
  if (valor === "vigente") return "Vigente";
  if (valor === "cancelado") return "Cancelado";
  return "Sin consultar";
}

function tonoEstatusSat(estatus: string | null | undefined): "ok" | "peligro" | "neutro" {
  const valor = (estatus || "sin_consultar").toLowerCase();
  if (valor === "vigente") return "ok";
  if (valor === "cancelado") return "peligro";
  return "neutro";
}

function textoAviso(f: FilaHoja): string {
  if (f.regreso_revision) return "Regresó a revisión";
  if (f.cambio_despues_ajuste) return "Cambio después del ajuste";
  return "Sin aviso";
}

function tituloManual(f: FilaHoja): string | undefined {
  if (f.fuente_estado !== "manual") return undefined;
  if (!f.ajuste_manual) return "Resultado manual vigente";
  return `Manual: ${f.ajuste_manual.motivo} · ${f.ajuste_manual.creado_por?.email || f.ajuste_manual.creado_por?.nombre || "usuario"} · ${fechaHora(f.ajuste_manual.creado_en)}`;
}

export default function FacturasVista({ servidor, token, recarga, alAbrirDetalle, alCambiarTotal }: Props) {
  const [facturas, setFacturas] = useState<Factura[]>([]);
  const [total, setTotal] = useState(0);
  const [paginas, setPaginas] = useState(1);
  const [totales, setTotales] = useState<TotalesFacturas | null>(null);
  const [estado, setEstado] = useState("");
  const [texto, setTexto] = useState("");
  const [textoAplicado, setTextoAplicado] = useState("");
  const [anio, setAnio] = useState("");
  const [mes, setMes] = useState("");
  const [conBloqueos, setConBloqueos] = useState(false);
  const [conHallazgos, setConHallazgos] = useState(false);
  const [filtrosColumna, setFiltrosColumna] = useState<Record<string, string>>({});
  const [orden, setOrden] = useState<OrdenHoja>({ clave: "fecha", direccion: "desc" });
  const [offset, setOffset] = useState(0);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState("");
  const [reintento, setReintento] = useState(0);
  const alCambiarTotalRef = useRef(alCambiarTotal);
  alCambiarTotalRef.current = alCambiarTotal;

  useEffect(() => {
    let activo = true;
    setCargando(true);
    setError("");
    const anioLimpio = anio.trim();
    if (anioLimpio && !/^(19|20|21)\d{2}$/.test(anioLimpio)) {
      setError("El año debe tener cuatro dígitos, por ejemplo 2026.");
      setCargando(false);
      return () => {
        activo = false;
      };
    }
    const params = new URLSearchParams();
    params.set("limite", String(LIMITE));
    params.set("offset", String(offset));
    params.set("orden", orden.clave);
    params.set("direccion", orden.direccion);
    if (estado) params.set("estado", estado);
    if (textoAplicado.trim()) params.set("texto", textoAplicado.trim());
    if (anioLimpio) params.set("anio", anioLimpio);
    if (mes) params.set("mes", mes);
    if (conBloqueos) params.set("con_bloqueos", "true");
    if (conHallazgos) params.set("con_hallazgos", "true");
    for (const [clave, valor] of Object.entries(filtrosColumna)) {
      if (valor.trim()) params.set(`col_${clave}`, valor.trim());
    }
    const control = new AbortController();
    let vencido = false;
    const temporizador = window.setTimeout(() => {
      vencido = true;
      control.abort();
    }, 30000);
    pedir<RespuestaFacturas>(servidor, token, `/api/v1/facturas?${params.toString()}`, { signal: control.signal })
      .then((datos) => {
        if (!activo) return;
        setFacturas(datos.facturas);
        setTotal(datos.total);
        setPaginas(datos.paginas || 1);
        setTotales(datos.totales);
        alCambiarTotalRef.current?.(datos.total);
      })
      .catch((fallo) => {
        if (!activo) return;
        if (vencido) {
          setError("La bandeja de facturas tardó más de 30 segundos en responder. Revisa la conexión e inténtalo de nuevo.");
        } else {
          setError(mensajeDe(fallo));
        }
      })
      .finally(() => {
        window.clearTimeout(temporizador);
        if (activo) setCargando(false);
      });
    return () => {
      activo = false;
      window.clearTimeout(temporizador);
      control.abort();
    };
  }, [servidor, token, recarga, reintento, estado, textoAplicado, anio, mes, conBloqueos, conHallazgos, filtrosColumna, orden, offset]);

  function cambiarEstado(valor: string) {
    setOffset(0);
    setEstado(valor);
  }

  function limpiarFiltros() {
    setOffset(0);
    setEstado("");
    setTexto("");
    setTextoAplicado("");
    setAnio("");
    setMes("");
    setConBloqueos(false);
    setConHallazgos(false);
    setFiltrosColumna({});
  }

  const hayFiltros =
    estado !== "" ||
    texto !== "" ||
    textoAplicado !== "" ||
    anio.trim() !== "" ||
    mes !== "" ||
    conBloqueos ||
    conHallazgos ||
    Object.values(filtrosColumna).some((valor) => valor.trim() !== "");

  const monedas = Array.from(new Set(["MXN", "USD", ...Object.keys(totales?.por_moneda || {})]));
  const listas = totales?.por_estado?.LISTO ?? 0;
  const excepciones = totales?.por_estado?.EXCEPCION ?? 0;
  const sinAuditar = totales?.por_estado?.SIN_AUDITORIA ?? 0;
  const otrasMonedas = totales?.facturas_otra_moneda ?? 0;

  const columnas: ColumnaHoja[] = [
    {
      clave: "fecha",
      etiqueta: "Fecha",
      ancho: 100,
      tipo: "fecha",
      ordenarValor: (f) => f.fecha || "",
      filtrarValor: (f) => `${fechaDiaMesAnio(f.fecha)} ${f.fecha || ""}`,
      valor: (f) => fechaDiaMesAnio(f.fecha),
      render: (f) => fechaDiaMesAnio(f.fecha),
    },
    { clave: "tipo", etiqueta: "Tipo", ancho: 58, alinear: "centro", opcionesFiltro: ["I", "E", "P", "N", "T"] },
    {
      clave: "emisor",
      etiqueta: "Emisor / Proveedor",
      ancho: 250,
      envolver: true,
      filtrarValor: (f) => f.nombre_emisor || "",
      valor: (f) => f.nombre_emisor || "",
      render: (f) => <strong>{f.nombre_emisor}</strong>,
    },
    { clave: "rfc_emisor", etiqueta: "RFC emisor", ancho: 124, valor: (f) => f.rfc_emisor || "" },
    {
      clave: "uuid",
      etiqueta: "UUID",
      ancho: 142,
      valor: (f) => f.uuid_cfdi,
      render: (f) => <span className="mono" title={f.uuid_cfdi}>{f.uuid_cfdi.slice(0, 8)}…</span>,
    },
    {
      clave: "total",
      etiqueta: "Total",
      ancho: 120,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.total),
      valor: (f) => f.total,
      render: (f) => <span>{f.total}</span>,
    },
    { clave: "moneda", etiqueta: "Moneda", ancho: 86, opcionesFiltro: monedas, valor: (f) => f.moneda },
    {
      clave: "estatus_sat",
      etiqueta: "Estatus SAT",
      ancho: 116,
      filtrarValor: (f) => etiquetaEstatusSat(f.estatus_sat),
      valor: (f) => etiquetaEstatusSat(f.estatus_sat),
      render: (f) => (
        <EtiquetaEstado
          valor={f.estatus_sat || "sin_consultar"}
          tono={tonoEstatusSat(f.estatus_sat)}
          etiqueta={etiquetaEstatusSat(f.estatus_sat)}
        />
      ),
    },
    {
      clave: "estado",
      etiqueta: "Estado",
      ancho: 126,
      filtrarValor: (f) => `${f.estado_auditoria} ${etiquetaEstadoFactura(f.estado_auditoria)}`,
      ordenarValor: (f) => f.estado_auditoria,
      valor: (f) => etiquetaEstadoFactura(f.estado_auditoria),
      render: (f) => <EtiquetaEstado valor={f.estado_auditoria} etiqueta={etiquetaEstadoFactura(f.estado_auditoria)} />,
    },
    {
      clave: "fuente",
      etiqueta: "Fuente",
      ancho: 116,
      opcionesFiltro: ["Automático", "Manual", "Revisión", "Sin auditoría"],
      filtrarValor: (f) => etiquetaFuente(f.fuente_estado),
      ordenarValor: (f) => etiquetaFuente(f.fuente_estado),
      valor: (f) => etiquetaFuente(f.fuente_estado),
      render: (f) => (
        <EtiquetaEstado
          valor={f.fuente_estado || "sin_auditoria"}
          tono={tonoFuente(f.fuente_estado)}
          etiqueta={etiquetaFuente(f.fuente_estado)}
          titulo={tituloManual(f) || (f.fuente_estado === "revision" ? f.regreso_revision?.aviso : undefined)}
        />
      ),
    },
    {
      clave: "bloqueos",
      etiqueta: "Bloqueos",
      ancho: 90,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.bloqueos_abiertos || 0),
      filtrarValor: (f) => String(f.bloqueos_abiertos || 0),
      valor: (f) => String(f.bloqueos_abiertos || 0),
      render: (f) =>
        (f.bloqueos_abiertos || 0) > 0 ? (
          <EtiquetaEstado
            valor="BLOQUEO"
            tono="peligro"
            etiqueta={`${f.bloqueos_abiertos} abierto(s)`}
            titulo={`${f.bloqueos_abiertos} bloqueo(s) abierto(s)`}
          />
        ) : (
          <EtiquetaEstado valor="OK" tono="ok" etiqueta="0" />
        ),
    },
    {
      clave: "hallazgos",
      etiqueta: "Hallazgos",
      ancho: 90,
      alinear: "der",
      tipo: "numero",
      ordenarValor: (f) => Number(f.hallazgos || 0),
      filtrarValor: (f) => String(f.hallazgos || 0),
      valor: (f) => String(f.hallazgos || 0),
      render: (f) =>
        (f.hallazgos || 0) > 0 ? (
          <EtiquetaEstado valor="ALERTA" tono="alerta" etiqueta={String(f.hallazgos)} titulo={`${f.hallazgos} hallazgo(s)`} />
        ) : (
          "0"
        ),
    },
    {
      clave: "aviso",
      etiqueta: "Aviso",
      ancho: 190,
      envolver: true,
      filtrarValor: (f) => textoAviso(f),
      ordenarValor: (f) => textoAviso(f),
      valor: (f) => textoAviso(f),
      render: (f) => {
        if (f.regreso_revision) {
          return (
            <EtiquetaEstado
              valor="REVISION"
              tono="alerta"
              etiqueta="Regresó a revisión"
              titulo={f.regreso_revision.aviso || "Regresó a revisión por un bloqueo posterior"}
            />
          );
        }
        if (f.cambio_despues_ajuste) {
          return (
            <EtiquetaEstado
              valor="ALERTA"
              tono="alerta"
              etiqueta="Cambio tras ajuste"
              titulo={f.aviso_cambio_ajuste || "Cambió después del ajuste manual"}
            />
          );
        }
        return <span className="subtexto">Sin aviso</span>;
      },
    },
  ];

  const pie: CeldaPie[] = [
    { contenido: <strong>Totales ({totales?.facturas ?? total} factura(s))</strong>, colSpan: 5 },
    { contenido: <strong>{totales?.importe_mxn ?? "0.00"}</strong>, alinear: "der" },
    {
      contenido: (
        <span className="subtexto">
          MXN {totales?.facturas_mxn ?? 0}
          {otrasMonedas > 0 ? ` · ${otrasMonedas} otra(s)` : ""}
        </span>
      ),
    },
    { contenido: "" },
    { contenido: <span className="subtexto">Listas {listas} · Excepción {excepciones} · Sin auditar {sinAuditar}</span> },
    { contenido: "" },
    { contenido: <strong>{totales?.bloqueos_abiertos ?? 0}</strong>, alinear: "der" },
    { contenido: <strong>{totales?.hallazgos ?? 0}</strong>, alinear: "der" },
    { contenido: otrasMonedas > 0 ? <span className="subtexto">{otrasMonedas} en otra moneda (no suman en MXN)</span> : "" },
  ];

  const paginaActual = Math.min(paginas || 1, Math.floor(offset / LIMITE) + 1);
  const inicioMostrado = facturas.length === 0 ? 0 : offset + 1;
  const finMostrado = facturas.length === 0 ? 0 : offset + facturas.length;

  return (
    <section className="panel facturas-panel">
      <div className="filtros facturas-filtros">
        <div className="grupo-chips">
          {[
            ["", "Todas"],
            ["EXCEPCION", "Con excepción"],
            ["LISTO", "Listas"],
            ["SIN_AUDITORIA", "Sin auditar"],
          ].map(([valor, etiqueta]) => (
            <button
              key={valor}
              type="button"
              className={estado === valor ? "chip-filtro activo" : "chip-filtro"}
              onClick={() => cambiarEstado(valor)}
            >
              {etiqueta}
            </button>
          ))}
        </div>
        <form
          className="buscador"
          onSubmit={(evento: FormEvent) => {
            evento.preventDefault();
            setOffset(0);
            setTextoAplicado(texto);
          }}
        >
          <input
            value={texto}
            onChange={(evento) => setTexto(evento.target.value)}
            placeholder="Buscar por emisor, RFC o UUID"
            aria-label="Buscar facturas por emisor, RFC o UUID"
          />
          <button className="boton boton-secundario" type="submit">Buscar</button>
        </form>
        <label className="filtro-compacto">
          Mes
          <select value={mes} onChange={(evento) => { setOffset(0); setMes(evento.target.value); }}>
            <option value="">Todos</option>
            {MESES.map((nombre, indice) => (
              <option key={nombre} value={indice + 1}>{nombre}</option>
            ))}
          </select>
        </label>
        <label className="filtro-compacto">
          Año
          <input
            type="number"
            min={2000}
            max={2100}
            placeholder="Todos"
            value={anio}
            onChange={(evento) => { setOffset(0); setAnio(evento.target.value); }}
          />
        </label>
        <label className="check-filtro">
          <input type="checkbox" checked={conBloqueos} onChange={(evento) => { setOffset(0); setConBloqueos(evento.target.checked); }} />
          Sólo con bloqueos
        </label>
        <label className="check-filtro">
          <input type="checkbox" checked={conHallazgos} onChange={(evento) => { setOffset(0); setConHallazgos(evento.target.checked); }} />
          Sólo con hallazgos
        </label>
        {hayFiltros && (
          <button type="button" className="boton boton-secundario boton-pequeno" onClick={limpiarFiltros}>
            Limpiar filtros
          </button>
        )}
      </div>

      {error && (
        <div className="aviso aviso-error espacio-arriba" role="alert">
          {error}{" "}
          <button type="button" className="boton boton-secundario" onClick={() => setReintento((valor) => valor + 1)}>
            Reintentar
          </button>
        </div>
      )}

      <div className="hoja-resumen-totales" role="status" aria-live="polite">
        <span><strong>Total MXN:</strong> {totales?.importe_mxn ?? "0.00"}</span>
        <span><strong>Mostrando:</strong> {inicioMostrado}–{finMostrado} de {total}</span>
        <span><strong>MXN:</strong> {totales?.facturas_mxn ?? 0}</span>
        {otrasMonedas > 0 && <span>{otrasMonedas} en otra moneda (no suman en MXN)</span>}
        <EtiquetaEstado valor="LISTO" etiqueta={`Listas ${listas}`} />
        <EtiquetaEstado valor="EXCEPCION" etiqueta={`Excepción ${excepciones}`} />
        <EtiquetaEstado valor="SIN_AUDITORIA" etiqueta={`Sin auditar ${sinAuditar}`} />
        {(totales?.bloqueos_abiertos ?? 0) > 0 && (
          <EtiquetaEstado valor="BLOQUEO" etiqueta={`Bloqueos abiertos ${totales?.bloqueos_abiertos}`} />
        )}
        <span><strong>Hallazgos:</strong> {totales?.hallazgos ?? 0}</span>
        {cargando && <span className="hoja-cargando">Actualizando…</span>}
      </div>

      <HojaCalculo
        titulo="Facturas del periodo"
        descripcion="Haz clic en un encabezado para ordenar por esa columna; usa la fila de filtros para acotar. Clic en una fila abre el detalle de la factura."
        columnas={columnas}
        filas={facturas as unknown as FilaHoja[]}
        filaClave={(fila) => String(fila.uuid_cfdi)}
        ordenExterno={orden}
        alCambiarOrden={(nuevo) => {
          setOffset(0);
          setOrden(nuevo);
        }}
        filtrosExternos={filtrosColumna}
        alCambiarFiltroColumna={(clave, valor) => {
          setOffset(0);
          setFiltrosColumna((actuales) => ({ ...actuales, [clave]: valor }));
        }}
        numeracionInicio={offset}
        textoDimensiones={`${facturas.length === 0 ? "0" : `${inicioMostrado}–${finMostrado}`} de ${total} factura(s) · ${columnas.length} columna(s)`}
        buscador={false}
        pie={pie}
        alturaMaxima={520}
        textoVacio="No hay facturas con este filtro."
        alAbrirFila={(fila) => alAbrirDetalle(String(fila.uuid_cfdi))}
      />

      {cargando && facturas.length === 0 && !error && (
        <div className="vacio">
          <strong>Consultando las facturas de este filtro.</strong>
        </div>
      )}

      <div className="paginacion-hoja">
        <button
          type="button"
          className="boton boton-secundario boton-pequeno"
          disabled={offset <= 0 || cargando}
          onClick={() => setOffset(Math.max(0, offset - LIMITE))}
        >
          Anterior
        </button>
        <span className="subtexto">
          Página {paginaActual} de {paginas || 1} · {total} factura(s)
        </span>
        <button
          type="button"
          className="boton boton-secundario boton-pequeno"
          disabled={offset + LIMITE >= total || cargando}
          onClick={() => setOffset(offset + LIMITE)}
        >
          Siguiente
        </button>
      </div>
    </section>
  );
}
