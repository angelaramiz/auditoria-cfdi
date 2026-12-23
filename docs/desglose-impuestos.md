# Desglose de impuestos y retenciones por concepto

Guarda cada traslado y cada retención que el XML declara en cada concepto,
sin recalcular ni redondear lo declarado, y lo muestra en el detalle de la
factura en modo solo lectura. Es la Entrega 3 del punto 3 de la orden
`c-my0fzfi1-1bd8`.

## Esquema (migración aditiva 043)

Archivo: `db/migraciones/043_desglose_impuestos_concepto.sql`. La 042 sigue
reservada; esta migración no toca migraciones anteriores ni producción.

- `facturas.desglose_impuestos boolean NOT NULL DEFAULT false`: indica si el
  origen trajo desglose por concepto. Las facturas históricas quedan en
  `false` («sin desglose»); no se rellenan.
- Tabla `concepto_impuestos` con `tenant_id`, `factura_id`, `concepto_id`,
  `orden`, `tipo` (`traslado` o `retencion`), `impuesto` (clave del XML, por
  ejemplo `001` ISR, `002` IVA, `003` IEPS), `base numeric(24,6)`,
  `tipo_factor` (`Tasa`, `Cuota` o `Exento`), `tasa_o_cuota numeric(24,6)` e
  `importe numeric(24,6)`.
- `Exento` guarda `tasa_o_cuota` e `importe` en `NULL`, nunca cero. Un
  concepto puede tener varios renglones, incluso del mismo impuesto.
- RLS forzado por `tenant_actual()` con política `aislamiento_tenant` y
  permisos para `rol_app`, igual que las demás tablas de negocio.

Reversión: `DROP TABLE IF EXISTS concepto_impuestos;` y
`ALTER TABLE facturas DROP COLUMN IF EXISTS desglose_impuestos;`, además de
borrar la fila de control de la 043.

## Ingesta y puente

- `parser_cfdi.py` llena `Concepto.impuestos` con los traslados y retenciones
  tal como vienen en el XML. `Concepto.retenciones` y las propiedades
  históricas (`iva`, `ieps`, `tasa_iva`, `tasa_ieps`) se conservan para no
  mover el Libro de IVA ni el estado de resultados.
- `conceptos.sincronizar_conceptos` es la misma función para ingesta y puente.
  Sigue emparejando conceptos por el contenido histórico, sin incluir el
  desglose nuevo en la huella, para que las bases anteriores a la 043 conserven
  ids y clasificaciones al recargar el XML. Después sincroniza
  `concepto_impuestos` conservando los ids de renglones idénticos, sin duplicar
  al recargar el mismo XML, y todo dentro de la misma transacción.
- El paquete de Auditoría a Contabilidad (`puente.paquete_auditoria`) incluye
  `desglose_impuestos` por factura y `impuestos` por concepto cuando la factura
  tiene desglose. `importar_paquete_auditoria` guarda el desglose por el mismo
  camino. Un paquete viejo sin desglose deja la factura marcada
  `desglose_impuestos=false` y no inventa renglones.

## Comparación del motor

`motor_fiscal.calcular` usa el desglose declarado cuando existe:

- Cada línea con `TipoFactor=Tasa` se espera como `base * tasa`; con `Cuota`,
  como `cantidad * cuota`; `Exento` vale cero.
- El IVA trasladado esperado es la suma de las líneas de IVA del concepto. Por
  eso un concepto con IEPS calcula el IVA sobre la base declarada que ya lo
  incluye (1,000.00 + IEPS 8% = base IVA 1,080.00; IVA 16% = 172.80; total
  1,252.80).
- Si una línea declarada no coincide con su base y tasa o cuota se agrega un
  hallazgo de bloqueo (`FISCAL_IVA_DESGLOSE`, `FISCAL_IEPS_DESGLOSE`,
  `FISCAL_RET_DESGLOSE` o `FISCAL_IMPUESTO_DESGLOSE`). Los hallazgos contra la
  cabecera (`FISCAL_IVA`, `FISCAL_IEPS`, `FISCAL_TOTAL`, `FISCAL_RET_CABECERA`)
  siguen activos: no se apagan.
- El total sigue siendo subtotal menos descuento, más IVA e IEPS, menos
  retenciones de cabecera.
- No se cambian las cifras del Libro de IVA ni del estado de resultados. Las
  propiedades históricas del concepto siguen como antes (el caso IEPS del
  Libro sigue en 160.00 al 16% más 12.80 de ajuste a revisar). Tampoco se
  decide acreditamiento de retenciones, IEPS como gasto ni moneda extranjera.

## Detalle de factura y retenciones

`GET /api/v1/facturas/{uuid_cfdi}` agrega:

- `desglose_impuestos`: booleano de la factura.
- En cada concepto, `impuestos`: renglones con `tipo`, `impuesto`,
  `impuesto_nombre`, `base`, `tipo_factor`, `tasa_o_cuota` e `importe` (con
  `null` en Exento).
- `retenciones`: `cabecera`, `concepto`, `diferencia` (cabecera menos
  concepto) y `coincide`. Si las retenciones por concepto y las de cabecera
  difieren, la pantalla muestra las dos y la diferencia, sin elegir una.

La vista de detalle de la factura en el escritorio muestra el desglose por
concepto y la comparación de retenciones en solo lectura. Si la factura es
`sin desglose`, lo indica y no inventa importes.

## Facturas sin desglose

Consulta de solo lectura `db/consultas/facturas_sin_desglose.sql`: cuenta por
empresa las facturas con `desglose_impuestos = false` (históricas o paquetes
viejos). No repara ni rellena nada. Las facturas históricas esperan al cierre
de mes (punto 4).
