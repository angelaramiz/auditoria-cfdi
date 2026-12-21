# Fuente de verdad y evidencia

Capa que responde **qué afirmamos de cada factura, con qué fuente se contrasta,
quién manda cuando dos fuentes no coinciden y si una diferencia es un hallazgo
real o un falso positivo**. Está implementada en `engine/verdad.py`, expuesta en
`/api/v1/verdad` y persiste por empresa con RLS en las tablas `verdad_*`
(migración `020_verdad.sql`).

**Una precisión honesta:** el sistema no crea verdad por sí mismo. La verdad se
ancla fuera de él: la firma criptográfica del emisor y del timbre con las
cadenas originales oficiales del SAT, el XML original timbrado guardado con su
huella SHA-256, el recálculo aritmético determinista, el esquema oficial del
SAT, la consulta de estatus ante el SAT, los complementos de pago timbrados, el
estado de cuenta bancario, la orden de compra, el libro de IVA y la contabilidad
del mes. Este módulo fija qué fuente manda sobre cada hecho, muestra la
evidencia de ambas partes y se niega a acusar cuando falta la fuente.

## Jerarquía de fuentes

Mayor rango manda cuando dos fuentes discrepan sobre el mismo hecho. La copia
local es solo una afirmación derivada, nunca una autoridad.

| Orden | Autoridad (`autoridad`) | Rango | Qué decide |
|---|---|---|---|
| 1 | `sat_estatus` | 100 | Si el CFDI está vigente, cancelado o no encontrado ante el SAT |
| 2 | `criptografia` | 95 | Que el XML fue sellado con la llave privada del certificado del emisor y que el timbre fue sellado por el certificado de timbrado del SAT/PAC; autenticidad e integridad |
| 3 | `xml_original` | 90 | Contenido del comprobante: UUID, RFC, fecha, moneda, método y forma de pago, subtotal, descuento, impuestos y total; validez del XML y del XSD |
| 4 | `recalculo` | 80 | Cuadre aritmético desde los conceptos: subtotal, IVA, IEPS, retenciones y total |
| 5 | `rep` | 70 | Pagos documentados en complementos de pago (parcialidades y saldo) |
| 5 | `banco` | 70 | Movimientos bancarios conciliados que respaldan la factura PUE o el REP de una PPD |
| 6 | `orden_compra` | 60 | Total y aprobación de la orden de compra registrada |
| 7 | `iva_libro` | 50 | Base e IVA que el libro de IVA del mes registra para la factura, contrastados con el XML |
| 8 | `contabilidad` | 45 | Base con signo que las pólizas contables del mes registran para la factura, contrastada con el XML |
| 9 | `copia_local` | 10 | Lo que la base de datos afirma; se contrasta, no decide |

`GET /api/v1/verdad/fuentes` devuelve esta jerarquía, los causantes vigentes y
el estado de los certificados públicos y hojas oficiales cargadas
(`certificados_sat`).

## Hechos y veredictos

Cada factura tiene un **expediente** con un hecho por cada dato verificable. Un
hecho guarda `valor_afirmado` (lo local), `valor_verdad` (lo que dice la fuente),
`autoridad`, `causante`, `motivo`, `evidencia` y, si hay contradicción, una
huella SHA-256 de esa contradicción concreta.

| Veredicto del hecho | Significado |
|---|---|
| `confirmado` | La fuente de mayor autoridad disponible coincide con lo afirmado |
| `consistente` | Hay evidencia suficiente y no contradice, aunque no cierra el 100 % (p. ej. un pago parcial documentado con REP) |
| `contradicho` | Dos fuentes reales no coinciden: es un hallazgo real, con causante |
| `no_verificable` | Falta la fuente o está caducada: es un dato faltante, no una acusación |
| `descartado` | Una persona revisó la contradicción y la descartó como falso positivo con motivo |

Causantes de una contradicción: `sistema` (la copia local o un dato derivado
falla), `emisor` (el comprobante o REP de origen no cuadra), `interno` (un
registro o acto de la propia empresa: OC sin aprobar, conciliación bancaria que
no cubre el total) y `dato_faltante` (falta fuente; se usa en
`no_verificable`).

### Hechos que se construyen por factura

| Hecho (`clave`) | Fuente que decide | Cuándo se confirma | Cuándo es contradicción | Cuándo es dato faltante |
|---|---|---|---|---|
| `huella_xml` | XML original | SHA-256 del archivo guardado igual a `facturas.xml_hash` | La huella no coincide (`sistema`) | No se encontró el XML original en el almacén |
| `uuid_cfdi`, `rfc_emisor`, `rfc_receptor`, `fecha`, `moneda`, `tipo_cambio`, `metodo_pago`, `forma_pago`, `subtotal`, `descuento`, `total`, `iva_trasladado`, `iva_retenido`, `isr_retenido`, `ieps` | XML original | El campo de la base coincide con el re-leído del XML, normalizado (dinero a 2 decimales, tipo de cambio a 6) | El campo difiere (`sistema`) | Solo aparecen si el XML se pudo leer; sin archivo no se inventan |
| `validez_xml` | XML original | El parser no reporta bloqueos (estructura, timbre, RFC, conceptos, objeto de impuesto) | Hay al menos un bloqueo del parser | — |
| `esquema_xsd` | XML original | El XML cumple los XSD oficiales del SAT (CFDI 4.0, timbre, pagos) | El SAT/XSD lo marca inválido (`emisor`) | Los esquemas no están disponibles o la clave no está en el catálogo local: **no se marca inválido por catálogo desactualizado** |
| `cuadre_aritmetico` | Recálculo | El recálculo desde conceptos coincide con subtotal, impuestos y total declarados | Tasa de IVA inválida, total o IVA que no cuadran, tipo de cambio 1 en moneda extranjera, nota de crédito sin origen, sin conceptos (`emisor`) | — |
| `estatus_sat` | SAT | La última consulta al SAT es reciente (≤ `AUDITORIA_VERDAD_DIAS_ESTATUS`, 30 días por omisión) y coincide con `facturas.estatus_sat` | La copia local dice un estatus y el SAT informa otro (`sistema`) | Nunca se ha consultado o la última consulta está caducada |
| `pagos_rep` | REP | Solo facturas PPD o con doctos: la suma de `ImpPagado` de sus REP es exactamente el total | Los REP suman más que el total (`emisor`) | Sin REP registrados (puede estar pendiente), o hay pagos en moneda distinta y no se suman sin conversión |
| `respaldo_bancario` | Banco | PUE: lo respaldado por conciliaciones de factura es igual al total al centavo. PPD: todos los REP que abonan a la factura tienen movimiento conciliado con diferencia cero | PUE: lo respaldado cubre menos o más que el total (`interno`). PPD: algún REP tiene movimiento conciliado con diferencia (`interno`) | PUE sin conciliación bancaria (no se afirma impago). PPD sin REP o con REP sin conciliar |
| `orden_compra` | Orden de compra | Solo si hay fila en `cotizaciones`: existe una OC aprobada con el mismo total al centavo | Ninguna OC aprobada coincide o la OC no está aprobada (`interno`) | La factura es en moneda extranjera (la OC no guarda moneda) |
| `certificado_emisor` | Criptografía | El `Certificado` es X.509, su número coincide con `NoCertificado`, el RFC del titular coincide con el del emisor y estaba vigente a la fecha de emisión | Número, RFC o vigencia no corresponden (`emisor`) | El certificado no viene o no se puede leer como X.509 (XML de ejemplo o incompleto) |
| `revocacion_certificado` | OCSP (opcional, `AUDITORIA_OCSP=1`) | El respondedor OCSP del certificado confirma que no está revocado (respuesta firmada por la CA emisora o por un respondedor delegado con EKU OCSPSigning, vigente y con el número de serie correcto) | El respondedor OCSP informa que el certificado del emisor fue revocado (`emisor`) | No se activó `AUDITORIA_OCSP`, el certificado no trae URL OCSP (AIA), la CA emisora no está entre las raíces/AC cargadas, el respondedor no responde, la respuesta está vencida o su firma no es válida (`dato_faltante`) |
| `sello_emisor` | Criptografía | La firma RSA-SHA256 del `Sello` verifica sobre la cadena original oficial del CFDI (hoja XSLT del SAT de su versión 4.0 o 3.3) con el certificado del emisor | La firma no corresponde a la cadena original: el XML pudo alterarse después de sellarse (`emisor`) | Falta sello o certificado legible, la versión no es 4.0 ni 3.3, o el XML trae un complemento que las hojas locales de su versión no reconocen |
| `sello_sat` | Criptografía | El `SelloSAT` verifica con el certificado de timbrado del `NoCertificadoSAT` sobre la cadena original oficial del timbre 1.1; `SelloCFD` es igual al `Sello` del comprobante y el certificado estaba vigente al timbrado | `SelloCFD` distinto del sello del comprobante, firma inválida, certificado de timbrado vencido al timbrado (`emisor`) | Falta timbre o sello, o no está cargado el certificado público de timbrado de ese PAC/SAT |
| `cadena_confianza` | Criptografía | El certificado del emisor fue emitido por una autoridad certificadora del SAT de los certificados raíz de producción cargados | La firma de la autoridad emisora sobre el certificado no es válida (`emisor`) | La autoridad emisora no está entre las raíces cargadas o no hay certificado legible |
| `iva_libro` | Libro de IVA / XML | Emitida: el libro causado del mes suma la misma base e IVA firmados que declara el XML. Recibida PUE o nota: el libro acreditable o no acreditable coincide. PPD: el libro registra el IVA total a través de los pagos REP (confirmado) o una parte proporcional a los pagos con el resto pendiente (consistente) | El libro registra otra base u otro IVA, no registra la factura, o el pendiente PPD no cuadra (`sistema`) | Factura cancelada, en moneda extranjera o fuera del alcance del libro; PPD sin pagos (IVA pendiente, consistente); PPD marcada no acreditable |
| `contabilidad` | Contabilidad / XML | Las pólizas del mes registran para la factura la misma base con signo (+ tipo I, − tipo E) que declara el XML; puede haber renglones SIN-CLASIFICAR en el borrador | Las pólizas registran otra base o no existe póliza para la factura (`sistema`) | Factura cancelada o en moneda extranjera (la contabilidad solo procesa MXN) |

Para `pagos_rep`, un pago parcial con REP queda `consistente` con el saldo
pendiente visible; no es una contradicción. Para `iva_libro`, un PPD sin pagos
o con pagos parciales también queda `consistente` (el IVA se acredita conforme
se paga); no es una contradicción. Un PPD marcado como no acreditable registra
sus pagos en el bloque no acreditable y es `consistente`.

### Cómo se verifica criptográficamente un CFDI

`engine/sellos.py` hace la verificación sin tocar la base de datos:

1. **Certificado del emisor.** Lee `Comprobante@Certificado` (X.509 en base64
   DER), deriva el número de certificado como lo hace el SAT (serial en
   hexadecimal leído como ASCII), lo compara con `NoCertificado`, extrae el RFC
   de la autoridad (`2.5.4.45`, formato `RFC / CURP`) y revisa la vigencia por
   fecha contra `Comprobante@Fecha`.
2. **Cadena original y sello del emisor.** Genera la cadena original con la
   hoja XSLT oficial del SAT (`engine/xslt/cadenaoriginal_4_0.xslt` y sus
   utilerías, descargadas de `sat.gob.mx`; la procedencia y el SHA-256 están en
   `engine/xslt/procedencia.json`) y verifica `Comprobante@Sello` con RSA
   PKCS#1 v1.5 y SHA-256 usando la llave pública del certificado.
3. **Sello del SAT/PAC.** Toma el `TimbreFiscalDigital`, comprueba que
   `SelloCFD` sea el mismo `Sello` del comprobante, genera su cadena original
   con `cadenaoriginal_TFD_1_1.xslt` y verifica `SelloSAT` con el certificado
   de timbrado cuyo número coincide con `NoCertificadoSAT`
   (`engine/certificados_sat/timbrado/` más los directorios de
   `AUDITORIA_CERTIFICADOS_SAT`).
4. **Cadena de confianza.** Valida que el certificado del emisor esté firmado
   por alguna de las autoridades certificadoras del SAT de producción
   (`engine/certificados_sat/raices_prod/`, tomadas de `Cert_Prod.zip` oficial;
   procedencia en `engine/certificados_sat/procedencia.json`).

La evidencia de cada sello guarda algoritmo, sello observado, longitud y
SHA-256 de la cadena original (y su inicio), huella del certificado y, en el
timbre, UUID, fecha de timbrado y proveedor. No se guarda el XML ni el sello
completo en la evidencia.

**Certificado de timbrado incluido:** `30001000000400002495.crt` (PAC
`SPR190613I52`) es público y se incluyó desde las pruebas de CfdiUtils; en las
pruebas se comprobó que verifica un `SelloSAT` real de ejemplo público. Cada
PAC usa su propio certificado: si un CFDI trae un `NoCertificadoSAT` que no está
cargado, `sello_sat` queda `no_verificable` con el número exacto que falta y la
indicación de agregar su `.cer`/`.crt` público a la carpeta de certificados, sin
acusar al comprobante.

### Cómo se cruza con el libro de IVA y la contabilidad

- **Libro de IVA (`iva_libro`).** Se calcula el libro del mes de la factura con
  el mismo módulo del libro (`iva.libro_iva`) y se suman las filas de esa
  factura. Emitidas: bloque causado con signo (+ ingreso, − nota de crédito).
  Recibidas PUE o notas: bloque acreditable más no acreditable con signo. PPD:
  se recorren los meses con pagos registrados en REP y se suman las filas
  `pago_ppd`; además se revisa que el pendiente PPD del mes de la factura
  reporte el IVA total del XML y que acumulado más pendiente cuadren. Si la
  factura está cancelada, en moneda extranjera o excluida por el libro, el
  hecho es `no_verificable` con el motivo, no una contradicción.
- **Contabilidad (`contabilidad`).** Se calcula el estado de resultados del mes
  con `cola_contable.estado_resultados`, se generan las pólizas con
  `resultados.generar_polizas` y se suman las líneas de la factura: los
  ingresos nacen al haber, los costos y gastos al debe, y las notas de crédito
  invierten la naturaleza. El resultado es la base con signo, que debe ser
  igual a la base declarada en el XML (`SubTotal − Descuento`). Los renglones
  sin clasificar (`SIN-CLASIFICAR`) no impiden confirmar la base, pero se
  informan en el motivo.
- **Caché por periodo.** Al verificar un mes completo (`POST
  /periodo/verificar`), el libro de IVA y el estado de resultados de cada mes
  se calculan una sola vez y se reutilizan para todas las facturas de esa
  corrida; no se guarda caché entre peticiones.

### Veredicto del expediente

| Veredicto | Regla |
|---|---|
| `con_contradicciones` | Hay al menos un hecho `contradicho` (no descartado) |
| `verificado` | Ningún `contradicho` y ningún `no_verificable`, con al menos un `confirmado` |
| `parcial` | Sin contradicciones abiertas, con algo confirmado o consistente y datos faltantes |
| `no_verificable` | No hay nada confirmado ni consistente |

## Cómo se evita el falso positivo

- **Sin fuente no hay acusación.** Si no hay consulta al SAT, la factura no se
  da por vigente ni por cancelada: el hecho es `no_verificable`. Si no hay
  movimiento bancario conciliado, no se acusa impago: es `no_verificable`.
- **Tolerancia cero al ruido de centavos.** Los importes se comparan en
  centavos exactos; un centavo de diferencia sí es una contradicción real y se
  muestra con su valor y su diferencia.
- **Catálogo local desactualizado no es XML inválido.** Si el XSD local no
  reconoce una clave, el hecho queda `no_verificable`, no `contradicho`.
- **Lo que no se puede leer no se acusa.** Un XML de ejemplo sin certificado
  X.509 legible deja los 4 hechos criptográficos como `no_verificable`. Un
  complemento que las hojas locales del SAT no reconocen deja el sello del
  emisor `no_verificable` en lugar de generar una cadena incompleta y acusar en
  falso. Un CFDI 4.0 o 3.3 usa la hoja oficial de su versión; una versión sin
  hoja local (por ejemplo 3.2) confirma su certificado pero deja el sello
  `no_verificable`. Un PAC sin certificado cargado deja el sello del timbre
  `no_verificable` con el número faltante.
- **El libro manda en lo suyo, pero no tapa al XML.** Si el libro de IVA o la
  contabilidad registran otra base u otro IVA que el XML, la contradicción tiene
  causante `sistema` y autoridad `xml_original`: el fallo es de la copia local o
  del registro derivado, no del emisor. Si la factura queda fuera del alcance
  del libro o de la contabilidad (cancelada, moneda extranjera), el hecho es
  `no_verificable` con el motivo. Un borrador contable con renglones
  `SIN-CLASIFICAR` no contradice la base.
- **Estatus caducado no verifica.** Una consulta al SAT con más de 30 días
  vuelve a dejar el hecho como `no_verificable` hasta actualizarla.
- **Cada contradicción dice de quién es la culpa.** Un fallo de la copia local
  (`sistema`) no se presenta como error del emisor; el XML original y su
  recálculo siguen confirmados.
- **Descarte humano, con motivo y atado a la evidencia.** Solo administrador o
  fiscalista pueden descartar una contradicción como falso positivo, con motivo
  de 10 a 500 caracteres y queda en la bitácora firmada. El descarte guarda la
  huella de la contradicción exacta: si cambia el valor local, la fuente o la
  autoridad, el descarte vence, el hecho vuelve a `contradicho` y el descarte
  viejo queda inactivo. Se puede reabrir a mano en cualquier momento.
- **No se descarta lo que no es contradicción.** Un hecho confirmado, no
  verificable o consistente no se puede marcar como falso positivo.

## API

Todas las rutas exigen sesión y respetan la empresa de la sesión (RLS). Sin
sesión responden `401`.

| Método y ruta | Rol | Uso |
|---|---|---|
| `GET /api/v1/verdad/fuentes` | cualquier rol | Jerarquía de autoridades, causantes y veredictos, días de vigencia del estatus y certificados públicos cargados |
| `GET /api/v1/verdad/facturas/{uuid_cfdi}` | cualquier rol | Recalcula desde las fuentes y devuelve el expediente persistido de la factura |
| `POST /api/v1/verdad/facturas/{uuid_cfdi}/verificar` | cualquier rol | Igual que GET, explícito para forzar la verificación |
| `POST /api/v1/verdad/facturas/{uuid_cfdi}/hechos/{clave}/descartar` | administrador, fiscalista | Cuerpo `{"motivo": "..."}`: marca la contradicción como falso positivo revisado |
| `DELETE /api/v1/verdad/facturas/{uuid_cfdi}/hechos/{clave}/descarte` | administrador, fiscalista | Reabre la contradicción quitando el descarte activo |
| `POST /api/v1/verdad/periodo/verificar` | administrador, fiscalista, auditor | Cuerpo `{"anio": 2026, "mes": 11}`: verifica todas las facturas del mes y devuelve el resumen |
| `GET /api/v1/verdad/resumen?anio=2026&mes=11` | cualquier rol | Resumen del mes con los expedientes persistidos |

Respuesta de `GET /verdad/facturas/{uuid}`:

```json
{
  "factura_id": "…", "factura_uuid": "11111111-1111-1111-1111-111111111111",
  "veredicto": "parcial", "total_hechos": 27,
  "confirmados": 21, "consistentes": 0, "contradictorios": 0,
  "no_verificables": 6, "descartados": 0, "calculado_en": "2026-12-17T…",
  "hechos": [
    {
      "clave": "total", "etiqueta": "Total", "valor_afirmado": "1160.00",
      "valor_verdad": "1160.00", "veredicto": "confirmado",
      "autoridad": "xml_original", "autoridad_nombre": "XML original timbrado",
      "causante": null, "motivo": "La copia local coincide con el XML original.",
      "evidencia": [ { "fuente": "copia_local", "valor": "1160.00", "referencia": "facturas.total" },
                     { "fuente": "xml_original", "valor": "1160.00", "referencia": "01_pue_correcta.xml" } ],
      "huella_contradiccion": null
    }
  ]
}
```

Un hecho `descartado` agrega `descarte: {"motivo", "descartado_por",
"descartado_en"}`. Cada hecho `contradicho` trae `huella_contradiccion`.

Errores: `400` UUID o clave mal formados, motivo inválido, intento de descartar
un hecho que no es contradicción; `403` rol sin permiso; `404` factura, hecho o
descarte inexistente o de otra empresa; `422` cuerpo inválido.

El resumen del periodo devuelve `facturas`, `veredictos` (incluye
`sin_verificar`), `hechos` (totales), `contradicciones`, `falsos_positivos`,
`faltantes_por_clave`, `sin_verificar` y `expedientes` (uuid, veredicto y
conteos por factura, para listar el periodo en el escritorio).

## Integración automática

- **Worker:** al terminar una importación verifica las facturas creadas por ese
  trabajo (`verdad.verificar_importacion`). Si el trabajo importó un XML de
  factura, su expediente existe sin pedir nada. Un error al verificar no tumba
  la importación: se anota en `resultado["verdad_error"]` del trabajo.
- **Consulta de estatus SAT:** `POST /api/v1/sat/estatus/{uuid}` refresca el
  expediente de la factura en la misma transacción; el hecho `estatus_sat` pasa
  de `no_verificable` a `confirmado` (o a `contradicho` si la copia local no
  coincide).
- **Conciliación bancaria:** importar un estado, conciliar automático o manual,
  repartir y desconciliar refresca las facturas o REP afectados; el hecho
  `respaldo_bancario` refleja el cambio de inmediato.
- **A demanda:** `GET /facturas/{uuid}` siempre recalcula; para un mes completo
  se usa `POST /periodo/verificar`, y `GET /resumen` lee lo persistido.
- **Escritorio:** la pantalla **Fuente de verdad** (`escritorio/src/VerdadVista.tsx`)
  lista los expedientes del mes, muestra cada hecho con su valor afirmado, el
  valor de la fuente, el causante, el motivo y la evidencia en JSON, permite
  verificar una factura o el periodo completo y, para administrador o
  fiscalista, descartar una contradicción con motivo o reabrirla. Auditor puede
  verificar; capturista solo consulta.

## Base de datos

Migración `020_verdad.sql`. Las tres tablas tienen RLS habilitado y forzado con
política `tenant_id = tenant_actual()` y permisos para `rol_app`.

| Tabla | Contenido |
|---|---|
| `verdad_expedientes` | Un registro por factura: veredicto, conteos por veredicto, resumen y fecha de cálculo |
| `verdad_hechos` | Un registro por hecho de la factura: valores, veredicto, autoridad, causante, motivo, evidencia JSON y huella de contradicción |
| `verdad_descartes` | Descarte activo o histórico por hecho: huella de la contradicción descartada, valores, motivo, autor y fecha |

Los expedientes y hechos son derivados: se reemplazan al recalcular. Si un
hecho deja de aplicar (por ejemplo, falta el XML original), se borra de
`verdad_hechos` para no dejar evidencia vieja.

## Configuración

| Variable | Valor | Uso |
|---|---|---|
| `AUDITORIA_VERDAD_DIAS_ESTATUS` | entero, por omisión `30` | Días máximos de antigüedad de la última consulta al SAT para considerarla vigente; una consulta más vieja deja el estatus como `no_verificable` |
| `AUDITORIA_CERTIFICADOS_SAT` | rutas separadas por `;` (o el separador del sistema), opcional | Directorios adicionales con certificados públicos de timbrado (`.crt`, `.cer`, `.pem`) para verificar el `SelloSAT` de otros PAC/SAT |
| `AUDITORIA_CERTIFICADOS_SAT_RAICES` | rutas separadas por `;`, opcional | Directorios adicionales con autoridades certificadoras del SAT para la cadena de confianza |
| `AUDITORIA_OCSP` | `1` para activar, apagado por omisión | Agrega el hecho `revocacion_certificado` consultando el respondedor OCSP del certificado del emisor |
| `AUDITORIA_OCSP_TIMEOUT_SEG` | entero 1..30, por omisión `6` | Tiempo máximo de espera del respondedor OCSP |
| `AUDITORIA_OCSP_CACHE_SEG` | entero 60..86400, por omisión `21600` (6 h) | Vigencia en memoria de la última respuesta OCSP por certificado |

## Limitaciones de esta rebanada

- **Verificación criptográfica CFDI 4.0 y 3.3, y timbre 1.1.** Cada versión usa
  su hoja oficial del SAT (`cadenaoriginal_4_0.xslt` o
  `cadenaoriginal_3_3.xslt`). Un CFDI 3.3 confirma formato, certificado y
  sello; una versión distinta de 4.0 o 3.3 deja el sello `no_verificable`. Si
  el XML trae un complemento que la hoja local de su versión no declara, el
  sello también queda `no_verificable` para no acusar en falso.
- **Certificados de timbrado de PAC.** Solo se incluye el certificado público
  `30001000000400002495` (PAC `SPR190613I52`, proveniente de las pruebas de
  CfdiUtils y comprobado contra un `SelloSAT` real de ejemplo público). Cada PAC
  puede usar otro número: si falta su certificado, `sello_sat` queda
  `no_verificable` con el número faltante; hay que agregar su `.cer`/`.crt`
  público a `engine/certificados_sat/timbrado/` o a un directorio de
  `AUDITORIA_CERTIFICADOS_SAT`.
- **Revocación OCSP opcional.** Con `AUDITORIA_OCSP=1` se consulta el
  respondedor OCSP que indica el certificado del emisor (extensión AIA) y se
  agrega el hecho `revocacion_certificado` con autoridad `ocsp`; la respuesta se
  verifica criptográficamente (CA emisora o respondedor delegado con EKU
  OCSPSigning), su vigencia (`nextUpdate`) y que el número de serie coincida, y
  se cachea en memoria por `AUDITORIA_OCSP_CACHE_SEG` (6 h por omisión). Para
  OCSP se permite `http://` a IPs públicas con IP fijada y sin redirecciones
  (`red_segura.pedir_http_publica(..., permitir_http_publico=True)`), porque la
  petición no lleva secretos y la respuesta va firmada; nunca se permiten IPs
  privadas. Sin la bandera no se agrega el hecho. Si el respondedor no
  responde, no hay CA cargada o la respuesta no es válida, el hecho queda
  `no_verificable`, nunca `contradicho`. No se consultan listas CRL ni la
  vigencia actual del certificado (solo a la fecha de emisión o timbrado).
- **Complementos no reconocidos.** Si el XML trae un complemento cuya
  namespace no está en la hoja oficial local, el sello del emisor queda
  `no_verificable` para no generar una cadena incompleta y acusar en falso. La
  cadena del timbre no depende de complementos.
- **El estatus SAT real sigue sin validarse.** El estatus se consulta con el
  servicio público de estatus del SAT (o el PAC simulado en pruebas); el
  adaptador directo de descarga masiva aún no se valida con un RFC y e.firma
  reales.
- **La verdad es la evidencia disponible.** Si el SAT no ha sido consultado o
  el banco no está conciliado, el hecho es `no_verificable`; no es una
  afirmación de que el estatus sea vigente ni de que la factura esté impaga.
- **Orden de compra solo si está registrada.** Si no hay fila en
  `cotizaciones` no se crea un hecho de OC (la política de OC obligatoria vive
  en las puertas G4). La OC no guarda moneda: las facturas en moneda extranjera
  no se comparan. La comparación es al centavo, consistente con la tolerancia
  cero por omisión de servicios en la conciliación.
- **REP en moneda distinta.** Si los doctos vienen en una moneda distinta a la
  de la factura, el hecho es `no_verificable`; no se suman importes sin
  conversión.
- **Facturas sin XML.** Facturas capturadas solo desde PDF o Excel no tienen
  XML original en el almacén: sus hechos de campos, recálculo, criptografía,
  IVA y contabilidad no existen y la huella queda `no_verificable`.
- **El cruce contable es de base, no de doble entrada.** Contrasta la base con
  signo de las pólizas de resultados del mes contra el XML; no valida un
  balance general ni pólizas de doble entrada con IVA y bancos, porque el módulo
  contable actual es de resultados. En IVA, el cruce usa el mes de la factura y
  los meses con pagos REP registrados; no inventa periodos sin pagos ni compara
  contra declaraciones del SAT.
- **XML de ejemplo.** Los XML sintéticos de las pruebas no traen un certificado
  X.509 legible; sus 4 hechos criptográficos quedan `no_verificable`. Eso hace
  que una factura de ejemplo no pueda llegar a `verificado` aunque el resto
  confirme: es intencional y evita dar por auténtico un sello de prueba.

## Pruebas

`python engine/pruebas_sellos.py` (sin base de datos) cubre la verificación
criptográfica:

- Hojas oficiales y certificados públicos cargados, con procedencia documentada.
- Un CFDI 4.0 real de ejemplo público (`engine/fixtures_sellos/real_cfdi40_cfdiutils.xml`,
  tomado de las pruebas de CfdiUtils): la cadena original oficial se reproduce
  (451 caracteres), el sello del emisor y su cadena de confianza hasta
  `AC5_SAT` confirman, y el sello de un PAC sin certificado cargado queda
  `no_verificable`. Además, el certificado público cargado verifica un
  `SelloSAT` real de ejemplo público.
- Un CFDI 4.0 firmado en la prueba con certificados RSA generados: los 4 hechos
  confirman; alterar el total contradice el sello del emisor; alterar el UUID
  del timbre contradice el sello del SAT; un `SelloCFD` distinto, cambiar el
  sello del comprobante, un certificado vencido, un `NoCertificado` o un RFC
  equivocado contradicen; un PAC sin certificado, un complemento desconocido,
  un sello ausente o una versión sin cadena local (3.2) quedan
  `no_verificable`.
- Un CFDI 3.3 firmado en la prueba con certificados RSA generados: la hoja
  oficial 3.3 reproduce la cadena original (300 caracteres), los 4 hechos
  confirman, alterar el total contradice el sello del emisor y un complemento
  que la hoja 3.3 no reconoce deja el sello `no_verificable`.

`python engine/pruebas_ocsp.py` (sin base ni red) genera una CA, certificados y
respuestas OCSP firmadas por la CA o por un respondedor delegado: valida
respuestas GOOD, REVOKED y UNKNOWN, rechaza respondedores sin EKU OCSPSigning,
firmas ajenas, otro número de serie, respuestas vencidas, no exitosas o
ilegibles, prueba la caché, el certificado sin AIA y la caída del respondedor,
la excepción de `red_segura` para http público solo en OCSP y el mapeo del hecho
`revocacion_certificado` de la fuente de verdad (confirmado, contradicho por
revocado y no verificable).

`python engine/pruebas_verdad.py` (con PostgreSQL y `DATABASE_URL` o `.env`
con `POSTGRES_PASSWORD`; recordar detener API y worker de Compose para no
compartir la base). Cubre:

- **Unidad:** jerarquía de fuentes, causantes, huella estable de contradicción
  que cambia con valor o autoridad, conteo de veredictos, normalización de
  importes y meses bisiestos.
- **Integración:** el worker crea 11 expedientes al importar 11 facturas;
  factura PUE correcta con 27 hechos: 21 confirmados (19 base, libro de IVA y
  contabilidad) y 6 no verificables (estatus SAT, respaldo bancario y los 4
  criptográficos del XML de ejemplo); PPD con REP completo confirmado y con pago
  parcial `consistente` con saldo; el libro de IVA confirma el IVA total con REP
  completo, queda `consistente` con pagos parciales o sin pagos (pendiente de
  acreditar), excluye sin acusar la factura en USD o cancelada, y confirma la
  nota de crédito con signo negativo y la factura sin conceptos por cabecera;
  la contabilidad confirma la base, excluye sin acusar la factura en USD o
  cancelada; si la copia local cambia IVA o base, el libro de IVA o las pólizas
  contradicen al XML con causante `sistema` y al corregir vuelven a confirmar;
  un PPD marcado como no acreditable registra su pago parcial como no
  acreditable y queda `consistente`; estatus SAT sin consulta `no_verificable`,
  al consultarlo `confirmado`, copia local contra SAT como `contradicho` con
  causante `sistema`, y consulta de 45 días como `no_verificable`; copia local
  con un centavo de más como contradicción real, descarte con motivo y rol
  autorizado, vencimiento automático del descarte al cambiar la evidencia,
  reapertura manual y bitácora firmada válida; respaldo bancario al centavo
  confirmado, conciliación manual con diferencia como contradicción y
  desconciliación que la resuelve; orden de compra aprobada confirma, con otro
  monto o sin aprobar contradice y en moneda extranjera no se compara; resumen
  del mes (0 verificadas, 7 parciales, 4 con contradicciones y 6 hechos
  contradichos), datos faltantes contados (incluidos los 4 criptográficos en
  las 11 facturas y libro/contabilidad solo en 2), mes vacío y aislamiento por
  empresa y RLS; XML ausente deja el hecho `no_verificable` y borra los hechos
  viejos de la base.
