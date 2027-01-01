# Desglose de impuestos y retenciones por concepto

Guarda cada traslado y cada retención que el XML declara en cada concepto,
sin recalcular ni redondear lo declarado, y lo muestra en el detalle de la
factura en modo solo lectura. Es la Entrega 3 del punto 3 de la orden
`c-my0fzfi1-1bd8`.

## Esquema (migración aditiva 043)

Archivo: `db/migraciones/043_desglose_impuestos_concepto.sql`. La 042 es de
H1-F2 (`042_rep_estatus.sql`); esta migración no toca migraciones anteriores ni producción.

- `facturas.desglose_impuestos boolean NOT NULL DEFAULT false`: indica si el
  origen trajo desglose por concepto. Las facturas históricas quedan en
  `false` («sin desglose»); no se rellenan.
- Tabla `concepto_impuestos` con `tenant_id`, `factura_id`, `concepto_id`,
  `orden`, `tipo` (`traslado` o `retencion`), `impuesto` (clave del XML, por
  ejemplo `001` ISR, `002` IVA, `003` IEPS), `base numeric(24,6)`,
  `tipo_factor` (`Tasa`, `Cuota` o `Exento`), `tasa_o_cuota numeric(24,6)` e
  `importe numeric(24,6)`.
- `Exento` guarda `tasa_o_cuota` e `importe` en `NULL`, nunca cero. Una
  línea `Tasa` o `Cuota` exige `tasa_o_cuota` e `importe` no nulos (CHECK en la
  base). Al normalizar una línea incompleta no se aborta el lote: la factura y
  el concepto se guardan, se omite solo esa línea en `concepto_impuestos` y el
  motor la reporta como `FISCAL_*_DESGLOSE`; el puente tampoco rechaza el
  paquete completo. Un concepto puede tener varios renglones, incluso del mismo
  impuesto.
- Llaves foráneas compuestas `(tenant_id, factura_id)` hacia `facturas` y
  `(tenant_id, factura_id, concepto_id)` hacia `conceptos`, con índices únicos
  de respaldo: un renglón no puede apuntar a un concepto de otra empresa ni de
  otra factura. RLS forzado por `tenant_actual()` con política
  `aislamiento_tenant` y permisos para `rol_app`.

Reversión: `DROP TABLE IF EXISTS concepto_impuestos;`,
`ALTER TABLE facturas DROP COLUMN IF EXISTS desglose_impuestos;`, borrar los
índices `conceptos_tenant_factura_id_id_uidx` y `facturas_tenant_id_id_uidx`,
además de borrar la fila de control de la 043.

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
  al recargar el mismo XML, y todo dentro de la misma transacción. Lee el id
  devuelto por `RETURNING` tanto si la conexión entrega tuplas (ingesta) como
  diccionarios `dict_row` (puente), así que un concepto nuevo también funciona
  por el puente.
- El paquete de Auditoría a Contabilidad (`puente.paquete_auditoria`) incluye
  `desglose_impuestos` por factura y `impuestos` por concepto cuando la factura
  tiene desglose. `importar_paquete_auditoria` guarda el desglose por el mismo
  camino. Un paquete viejo sin desglose deja una factura nueva en
  `desglose_impuestos=false` y no inventa renglones; si la factura ya tenía
  desglose, conserva la marca `true`, sus renglones y sus ids mientras los
  conceptos sigan siendo los mismos. Si el paquete viejo trae conceptos
  distintos (todos o solo uno de varios), la sincronización reemplaza los
  cambiados y se borran todos los renglones que quedaban de esa factura; la
  marca queda `false` con cero renglones, sin declarar un desglose parcial como
  completo, y el detalle y el paquete regenerado lo muestran sin desglose. Un
  paquete nuevo posterior restaura la marca y los renglones.

## Comparación del motor

`motor_fiscal.calcular` usa el desglose declarado cuando existe:

- Cada línea con `TipoFactor=Tasa` se espera como `base * tasa`; con `Cuota`,
  como `cantidad * cuota`; `Exento` vale cero. Una línea `Tasa` o `Cuota` sin
  tasa/cuota o sin importe también se marca (`FISCAL_*_DESGLOSE`).
- La base declarada del IVA trasladado debe corresponder al importe del
  concepto menos su descuento, más el IEPS trasladado del mismo concepto. Si no
  corresponde se marca `FISCAL_IVA_DESGLOSE` aunque `base * tasa` dé el importe
  declarado; con una sola línea de IVA el esperado se calcula sobre la base
  correcta y por eso también siguen marcándose `FISCAL_IVA` y `FISCAL_TOTAL`
  cuando la cabecera no cuadra. Un descuento de 100 sobre 1,000 con base 900
  no se marca; un concepto de 1,000 con base de IVA 900 sí.
- **Excepción de gasolinas y diésel (art. 2o.-A LIEPS).** Solo para las claves
  `15101505` (diésel), `15101514` (gasolina menor a 91 octanos) y `15101515`
  (gasolina mayor o igual a 91 octanos) con unidad `LTR`, se acepta también
  `base = importe - descuento + IEPS trasladado - litros * cuota 2-A de la fecha`
  y el IVA esperado se calcula sobre esa base. Las cuotas están en la tabla
  `engine/referencia/cuotas_ieps_2a.json` en centavos por litro, con vigencia y
  fuente DOF (2023 a 2027); el código no fija cuotas. Si la fecha no tiene
  cuota publicada en la tabla se emite `FISCAL_IVA_DESGLOSE` con gravedad
  `ALERTA`. Con cuota publicada, una diferencia que no corresponde a la cuota,
  o una clave/unidad que no es gasolina o diésel en litros, sigue en
  `BLOQUEO`. Sin cuota para la fecha, se calcula la cuota implícita
  `(base general - base declarada) / litros` y se compara con la cuota cargada
  más cercana en fecha para la misma clave: si la diferencia es mayor que 0 y
  hasta 1.15 veces esa cuota (constante técnica
  `MARGEN_CUOTA_2A_SIN_VIGENCIA`, no criterio fiscal), respetando la tolerancia
  de redondeo, queda solo la `ALERTA`; si excede el tope, la base declarada
  supera la general o no hay referencia, además del `ALERTA` el IVA esperado se
  calcula sobre la base general para que `FISCAL_IVA` y `FISCAL_TOTAL` sigan
  bloqueando. Una línea de IVA `Exento` no se contrasta contra base.
- El IVA trasladado esperado es la suma de las líneas de IVA del concepto. Por
  eso un concepto con IEPS ordinario calcula el IVA sobre la base declarada que
  ya lo incluye (1,000.00 + IEPS 8% = base IVA 1,080.00; IVA 16% = 172.80; total
  1,252.80); con IVA `Exento` el IEPS no obliga a igualar base y no hay IVA.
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
