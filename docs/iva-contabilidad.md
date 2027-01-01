# Libro de IVA en Contabilidad (inicio de Entrega 2)

Rama `feat/iva-contabilidad-6a78431`, salida de `6a78431` y combinada con
`9bd48a6` (merge `bf50aa0`). Solo rama; sin PR, merge, deploy ni migraciones
aplicadas en producción. 1A y 1B quedan congeladas en
`fix/contabilidad-reimportacion-158c492` (`8b52338`/`6a78431`).

## Qué se programó

- **Un solo cálculo:** `engine/iva.py` sigue calculando el Libro en Auditoría.
  Contabilidad no recalcula: su backend pide el libro por la ruta de servicio
  del puente y lo devuelve íntegro, con procedencia.
- **Validación y concurrencia:** antes de guardar, `iva_contabilidad` valida tipos y presencia de periodo (incluido que `empresa_rfc` coincida con la empresa del token y que `desde`/`hasta` sean exactamente el primer y último día del mes pedido), empresa, bloques, totales decimales de 2 decimales, `por_tasa`, `filas`, `pendiente_ppd`, `pendiente_pue`, `pendiente_ppd_iva`, `pendiente_pue_iva`, `notas_ppd_aplicadas`, `reclasificados`, `excluidas`, `avisos` y `cuadre`. Una respuesta remota malformada o de otro periodo/empresa se rechaza y se sirve la copia atrasada o 503, nunca 500 ni una copia truncada. El guardado usa `INSERT ... ON CONFLICT ... WHERE generado_en <= EXCLUDED.generado_en RETURNING`; si no devuelve fila por una carrera, relee la copia nueva y la sirve atrasada con `hash_comparado: false`.
- **Ruta de servicio de Auditoría:** `GET /api/v1/puente/iva/libro?anio=&mes=`
  (`api_iva.crear_router_puente`). Exige `Authorization: Bearer` con un token
  de enlace emitido por Auditoría; resuelve el tenant con
  `puente.resolver_clave` (hash en `puente_claves`), no usa `sesion_actual` de
  usuario y solo se monta en el servicio de Auditoría. Devuelve
  `servicio`, `empresa`, `periodo`, `libro` y `procedencia`.
- **Lectura en Contabilidad:** `GET /api/v1/contabilidad/iva/libro?anio=&mes=`
  (`api_contabilidad` → `iva_contabilidad.obtener_libro`). Requiere sesión de
  usuario del tenant, llama a Auditoría con la conexión cifrada del puente y
  devuelve el libro con `procedencia` de Contabilidad y `contexto_contable`.
  Si Auditoría no responde, sirve la última copia local de esa empresa marcada
  `estado_datos: atrasado`, `hash_comparado: false`, `servido_desde:
  copia_local` y con la fecha del último dato; si no hay copia responde 503 y
  no inventa cifras. Solo marca `al_dia`/`hash_comparado: true` cuando
  Auditoría respondió y se comparó la huella en esa consulta.
- **Huella `hash_entradas`:** `engine/iva_huella.py` serializa en JSON UTF-8
  canónico (claves ordenadas, separadores compactos, decimales como cadena,
  fechas ISO) las entradas guardadas de la empresa: facturas, conceptos,
  complementos/doctos con su estatus, tratamientos de IVA y todos los datos
  bancarios (existencia de movimientos, extractos con su hash, movimientos y
  conciliaciones con fecha, importe y diferencia). SHA-256 de esa
  serialización. `iva.libro_iva` devuelve `procedencia.hash_entradas`,
  `procedencia.generado_en` y `procedencia.base_fiscal` (`h1f2-20261227` en H1-F2; antes `ec4edb8`; cambió
  desde `54310c1` al corregir N5, una sola tolerancia de redondeo por
  concepto para notas PPD el 24-dic-2026; antes `99b4208` con N4, `b8e5f31`
  con O6, `4c9d2a7` con N3, `675a406` con N1, `c4a7e21` con H1–H4 y `9bd48a6`).
- **REP sin estatus SAT:** la Entrega 2 no incluía la 042. H1-F2 (27-dic-2026)
  ya agregó `042_rep_estatus.sql` e implementó REP-1 a REP-5 en Auditoría:
  `iva.libro_iva` emite `rep_estatus_sin_consultar` cuando el REP no tiene
  estatus, `rep_cancelado`/`rep_no_encontrado_reiterado` cuando el pago deja de
  contar y `rep_no_encontrado_primera` como alerta. Contabilidad sigue siendo
  copia fiel del libro de Auditoría y muestra los avisos tal cual.
- **Interfaz:** `escritorio/src/IvaContabilidadVista.tsx` muestra el Libro en
  Contabilidad en solo lectura, con estado de frescura, huella, base fiscal,
  aviso de copia atrasada, pendiente PPD, pendiente PUE por comprobar pago,
  notas de crédito aplicadas, pagos excluidos y la lista visible de
  decisiones pendientes del contador/fiscalista. `IvaVista.tsx` muestra lo
  mismo en Auditoría. No hay controles de edición de IVA en Contabilidad.
- **Decisiones no asumidas:** retenciones, mes de las notas fuera del caso 4,
  PPD por fecha de pago, moneda extranjera, mes incompleto y antigüedad máxima
  se exponen como pendientes en `contexto_contable.decisiones_pendientes` y en
  pantalla; no cambian las cifras del Libro.

## Migración nueva (solo rama; avisada en `c-my0j00uc-76ae`)

1. `041_iva_contabilidad_libro.sql`: tabla `contabilidad_iva_libro` con PK por
   `(tenant_id, periodo_anio, periodo_mes)`, `payload`, `hash_entradas`
   (`CHECK` de 64 hexadecimales), `base_fiscal`, `generado_en`, `recibido_en`,
   `periodo_mes` entre 1 y 12, RLS forzado, política `aislamiento_tenant` y
   GRANT a `rol_app`. Reversión: `DROP TABLE IF EXISTS contabilidad_iva_libro;`
   y borrar su fila de `migraciones_aplicadas`.
   `generado_en` es la hora de Auditoría y `recibido_en` la de Contabilidad; una
   respuesta de Auditoría con `generado_en` más viejo que la copia guardada no
   la pisa. La copia solo se usa para mostrar el Libro, no para declarar ni
   cerrar un periodo.
2. `042_rep_estatus.sql`: se retiró de la Entrega 2 y se aprobó en H1-F2
   (27-dic-2026) para REP-1 a REP-5 y A6: `complementos_pago.estatus_sat` sin
   DEFAULT (NULL = sin consultar), `estatus_consultado_en`,
   `estatus_motivo_cancelacion`, historial `sat_estatus_rep`,
   `iva_nota_vinculos` y `facturas.lugar_expedicion`. El Libro de Auditoría ya
   calcula con esos datos y Contabilidad guarda la copia íntegra.

No toca `039` ni `040`; `db/aplicar.py` la aplica en orden junto con las
existentes.

## Pruebas añadidas

- `engine/pruebas_iva.py`: unitaria de serialización canónica; integración de
  la advertencia «Estatus del REP sin consultar en el SAT» sin cambiar cifras;
  huella estable y cambios al cargar/editar/borrar extracto, y al cambiar
  fecha, importe o diferencia de un movimiento conciliado.
- `engine/pruebas_puente.py`: superficies y auth de la ruta de servicio;
  igualdad al centavo entre el Libro de Contabilidad y Auditoría; frescura
  (`al_dia` solo con hash comparado); fallback a copia atrasada y 503 sin
  copia; grupos 16/8/0/exento/no objeto y no acreditable; PPD sin REP, con REP
  vigente y con REP sin estatus mostrando la advertencia sin revertir el IVA;
  aislamiento de la copia y endpoint entre dos empresas.
- Lo que no se pudo correr en esta VM por falta de PostgreSQL, psycopg,
  FastAPI, lxml/cryptography/cbor2 y Node queda para `grokbot`; aquí solo
  corrieron `py_compile`, `pruebas_conceptos.py` y la parte unitaria de
  `pruebas_iva.py`.
