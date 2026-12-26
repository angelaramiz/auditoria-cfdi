# Hoja de ruta: hitos y fases

**Fecha de partida:** 16 de diciembre de 2026.
**Avance al 26 de diciembre de 2026 (rama, sin merge ni deploy):** H4-F1
v4 aprobada; H4-F2 y H4-F3 en corrección auditada (H4-F3 con dictamen APTA
con observaciones no bloqueantes en `ead94ef`); H4-F4 en corrección por
F4-1 (copia con permiso y registro incluso con foco fuera, menú o arrastre),
F4-2 (fórmulas neutralizadas en CSV de pólizas/balanza y «Copiar hoja») y F4-3
(por decisión de Ángel D-1, «Descargar CSV» de Banco en Contabilidad solo para
administrador, fiscalista y auditor, con registro por descarga y sin archivo si
el registro falla; «Copiar plantilla» de Conciliación manual queda como está).
Solo Aqua cierra fases; nada se publica sin orden expresa de Ángel.
**Avance al 18 de diciembre de 2026 (dos servicios):** el producto se separó en
**Auditoría CFDI** y **Contabilidad CFDI**, dos servicios independientes con la
misma imagen y código: cada uno con su base PostgreSQL, su API (filtrada por
`AUDITORIA_SERVICIO`), su worker, su bóveda/SAT con e.firma y su escritorio
instalable. El worker de Contabilidad prepara la cola de dudas al importar; el
de Auditoría conserva la verdad. Se agregó el **puente** opcional con tokens de
enlace: Auditoría comparte facturas verificadas y Contabilidad devuelve la base
contable del mes, que Auditoría usa en el hecho `contabilidad` de la fuente de
verdad (migración `022_puente.sql`). Pruebas: `pruebas_puente.py` con dos
servidores y dos bases; E2E de ambos escritorios en verde; paquetes 0.2.0 de
Auditoría y Contabilidad. Detalle en [dos-servicios.md](dos-servicios.md).
**Avance al 17 de diciembre de 2026:** M1 cerrado (passkeys, bloqueo por
intentos, recuperación, bóveda híbrida y firma post-cuántica). M2 entregado en
código: API de facturas, excepciones, carga y cola con worker; app Electron v1.
M3: imagen única API+worker, Compose con TLS interno opcional, guía de VPS y
respaldo cifrado con restauración probada; **Render ya está desplegado** en
https://auditoria-cfdi.onrender.com con el blueprint en plan gratuito (worker
dentro del contenedor, prueba de humo en verde). Falta la prueba en un VPS real
y validar el adaptador directo del SAT con un RFC y una e.firma reales, además
de M9 (piloto). De M4 ya están
dos rebanadas: claves de canal, API y webhook firmados, deduplicación,
cuarentena y configuración cifrada; plantillas de mapeo para Excel/CSV con
vista previa; y worker de correo IMAP/OAuth2 (Gmail y Microsoft 365) que
alimenta el mismo contrato de ingesta. De M5 ya están la bóveda de
FIEL/CIEC/PAC con autorización temporal y la bitácora encadenada y firmada en
híbrido. De M7 ya están dos rebanadas: el libro de IVA (causado y acreditable
por tasa, PUE y PPD con pagos REP al centavo, tratamiento no acreditable con
motivo y cuadre con evidencia) y la conciliación bancaria (lectura de estados
de cuenta en Excel, CSV y PDF con capa de texto y tabla de columnas, cuadre de
saldos, cruce exacto contra facturas PUE y REP, conciliación manual con
diferencia visible, reparto 1:N de un movimiento entre varios documentos cuando
la suma cuadra al centavo con sugerencias y confirmación humana, y respaldo
bancario del pago PPD en el libro). De M8 está
entregada en código la clasificación contable por
empresa: catálogo de cuentas, reglas con prioridad, cola de dudas de
clasificación y contexto de vehículo, estado de resultados con detalle hasta
factura y concepto, exportación de pólizas y balanza, y alertas fiscales con
evidencia (no deducibles sin justificar, presupuesto, combustible, horario,
consumo atípico, vigilancia y RFC genérico). M8 tiene API, base de datos,
pruebas, documentación y pantallas de escritorio para resultados, cola,
alertas, catálogo, reglas, parámetros y exportación. De M6 está la primera
rebanada en código: solicitudes de descarga de emitidas y recibidas por mes
persistidas por empresa y encoladas con reintentos y espera exponencial,
descarga de paquetes ZIP e ingesta por el contrato único (facturas, REP y XML
rechazados con motivo), cancelación, reintento manual y consulta de estatus
con historial y actualización de la factura. Además programa por empresa la
descarga automática mensual del mes anterior (día y hora local, sin repetir
periodo), el barrido del worker recupera trabajos atorados en `procesando` y
la app de escritorio ya tiene pantallas de SAT, libro de IVA, conciliación
bancaria y contabilidad con cola de dudas y alertas. La descarga masiva directa
del SAT con la e.firma de la bóveda está implementada en modo
`AUDITORIA_PAC_MODO=sat` y probada contra un SAT falso con firmas XMLDSig; falta
validarla con un RFC y una e.firma reales. El PAC simulado sigue disponible para
pruebas. Además hay una capa de fuente de verdad y evidencia por factura
(`engine/verdad.py`, `/api/v1/verdad`): verifica criptográficamente el
certificado y el sello del emisor y el sello del timbre con las hojas oficiales
del SAT (CFDI 4.0 y 3.3, y timbre 1.1) y certificados públicos, contrasta el XML
original con la copia local, el recálculo, el XSD, el estatus SAT (con vigencia
de 30 días), los REP, la conciliación bancaria, la orden de compra, el libro de
IVA y la contabilidad del mes; distingue contradicción real de dato faltante,
permite descartar falsos positivos con motivo (venciendo el descarte si cambia
la evidencia) y tiene pantalla de escritorio para expedientes, evidencias y
descartes. Faltan el cierre de M6 (prueba real con RFC y e.firma), el piloto con
cliente real (M9), la prueba en un VPS real (Render ya está desplegado), y cargar los certificados
públicos de timbrado de los PAC que se usen además del incluido; la cadena
original local cubre CFDI 4.0 y 3.3 y la revocación OCSP es opcional con
`AUDITORIA_OCSP=1`. El escritorio tiene un
tema inspirado en Odoo con paleta corporativa (ciruela profunda, petróleo y
champagne) y pruebas de extremo a extremo en Electron con Playwright
(`npm run e2e` en `escritorio/`).
**Supuesto:** un desarrollador con agentes de IA, sin bloqueos externos. Las
fechas son estimadas y se recalculan al cerrar cada hito. Un mes de calendario
equivale a unas cuatro semanas de trabajo efectivo.

## Mapa de hitos

| Hito | Fecha objetivo | Qué queda funcionando | Cómo se acepta |
|---|---|---|---|
| **M0 Hecho** | 16 dic 2026 | Motor de auditoría, parser, conciliación exacta, RLS, simulador, panel, arquitectura y seguridad documentadas | Suites en verde y revisiones de responsables del tablero base |
| **M1 Identidad y API** | 30 dic 2026 | API FastAPI sobre PostgreSQL: login por empresa, sesiones, roles, MFA, autorizaciones temporales con cuatro ojos, bitácora | Pruebas de integración: acceso cruzado bloqueado, token de un solo uso, operación sensible sin MFA rechazada |
| **M2 Facturas y escritorio** | 20 ene 2027 | Endpoints de facturas, hallazgos y excepciones; carga de archivos por API; cola de trabajos; app de escritorio v1 | Demo de punta a punta: entrar, subir XML, ver bandeja y abrir detalle hasta la regla |
| **M3 Tres despliegues** | 3 feb 2027 | Imagen Docker con API y worker, modo empresa con TLS, blueprint de Render y guía de VPS; respaldos probados | Los tres modos levantan con la misma imagen y pasan la prueba de humo |
| **M4 Canales** | 24 feb 2027 | Ingesta única con bitácora de origen; API y webhook firmado; correo OAuth2 e IMAP; Excel con mapeo guardado | Un XML por correo y otro por API dan el mismo resultado; duplicado detectado |
| **M5 Bóveda y cifrado** | 17 mar 2027 | Bóveda de FIEL y CIEC; cifrado en sobre por empresa; TLS híbrido post-cuántico donde el stack lo permita; bitácora firmada | Acceso cruzado prohibido, borrar llave deja datos ilegibles, restauración probada |
| **M6 Módulo SAT** | 14 abr 2027 | Descarga masiva con FIEL o CIEC, estatus, complementos de pago, cola con reintentos | Un RFC de prueba descarga un mes completo sin intervención manual |
| **M7 IVA y banco** | 12 may 2027 | Libro de IVA causado y acreditable por tasa y deducibilidad; estados de cuenta; PUE, PPD y REP | Cada cifra del libro abre hasta su factura; conciliación bancaria al centavo |
| **M8 Resultados y alertas** | 9 jun 2027 | Clasificación contable por empresa, estado de resultados con detalle, preguntas de contexto, exportación contable, alertas fiscales | Un fiscalista cierra un mes con la cola de dudas en cero y sin retrabajo de formato |
| **M9 Piloto real** | 7 jul 2027 | Un cliente con un RFC y un mes de operación en paralelo | Cierre mensual con menos horas que el proceso manual y hallazgos confirmados por el cliente |

## Fases en detalle

### Fase 1. Identidad y API base (2 semanas) - M1

- API con FastAPI y PostgreSQL, sesiones opacas revocables, roles
  (administrador, fiscalista, auditor, capturista).
- Aislamiento por empresa en tablas nuevas, bitácora de eventos.
- MFA con códigos temporales (TOTP) y autorizaciones temporales atadas a
  acción, recurso y huella, con segundo aprobador en operaciones críticas.
- Herramienta de línea de comandos para dar de alta empresa, usuario y MFA.

**Aceptación:** pruebas de integración contra PostgreSQL con dos empresas;
ninguna ve datos de la otra; un token no se reutiliza; la operación sensible
sin autorización responde 403.

### Fase 2. Facturas, trabajos y escritorio v1 (2.5 semanas) - M2

- Endpoints de facturas, hallazgos, excepciones y detalle trazable.
- Carga de archivos por API con el cargador actual y almacenamiento por empresa.
- Cola de trabajos en tabla con worker en la misma imagen.
- App de escritorio Electron con React y TypeScript: conexiones guardadas,
  login, bandeja, detalle y carga de archivos.

**Aceptación:** subir un XML desde el escritorio y verlo auditado con sus
puertas y avisos, sin tocar la consola.

### Fase 3. Tres modos de despliegue (1.5 semanas) - M3

- Imagen con API, worker y migraciones al arranque.
- Modo empresa con Compose y proxy TLS; blueprint para Render; guía de VPS.
- Respaldo nocturno cifrado y prueba de restauración documentada.

**Aceptación:** la misma imagen corre en los tres modos y pasa la prueba de
humo; un respaldo restaurado contiene las facturas de prueba.

### Fase 4. Canales e integraciones (2.5 semanas) - M4

- Contrato único de ingesta con origen y huella por archivo.
- API de entrada con clave por empresa y webhooks firmados.
- Correo por empresa con OAuth2 (Gmail y Microsoft 365) e IMAP; cuarentena.
- Excel y CSV con plantillas de mapeo por empresa.

**Aceptación:** el mismo XML por dos canales se procesa una vez; un remitente
desconocido queda en cuarentena; un Excel mapeado genera facturas auditadas.

### Fase 5. Bóveda y criptografía (2.5 semanas) - M5

- Bóveda de secretos: FIEL, CIEC y llaves del PAC separadas de la base.
- Cifrado en sobre por empresa con llave maestra y borrado por destrucción de
  llave.
- TLS con intercambio híbrido post-cuántico donde el proxy y la app lo
  soporten; firma híbrida de bitácora y actualizaciones.
- Pruebas de seguridad de aceptación de la sección 12 del plan.

**Aceptación:** inspección de secretos en repositorio e historial sin
hallazgos; acceso cruzado siempre rechazado; restauración de bóveda probada.

### Fase 6. Módulo SAT (3.5 semanas) - M6

- Descarga masiva de CFDI emitidos y recibidos con e.firma o CIEC.
- Consulta de estatus y complementos de pago; guardado del XML como fuente de
  verdad; cola con reintentos y límites del SAT.
- Prueba controlada con un RFC.

**Aceptación:** un mes de facturas emitidas y recibidas descargado y auditado;
los XML ilegibles o rechazados explican el motivo.

### Fase 7. Libro de IVA y conciliación bancaria (3.5 semanas) - M7

- IVA causado y acreditable por tasa (16%, 8%, 0%, exento) y tratamiento no
  acreditable, con la factura y el concepto que originan cada cifra.
- Lectura de estados de cuenta bancarios y cruce contra facturas y REP.
- Reglas de PUE, PPD y parcialidades para saber qué IVA es acreditable y
  cuándo.

**Aceptación:** el libro de IVA de un mes cuadra al centavo contra las facturas
y pagos cargados, y cada número abre su evidencia.

### Fase 8. Clasificación, resultados y alertas (3.5 semanas) - M8

- Catálogo de cuentas y reglas por empresa; cola de dudas para el fiscalista.
- Estado de resultados con detalle hasta factura y concepto.
- Preguntas de contexto: unidades, vehículos, placas y uso de gastos como
  gasolina; reglas recordadas.
- Exportación de pólizas o balanza al sistema del despacho.
- Alertas fiscales: no deducibles sin justificar, consumos atípicos, facturas
  fuera de horario o presupuesto, proveedores de riesgo.

**Aceptación:** un mes de prueba se clasifica con la cola de dudas resuelta y
cualquier línea del estado se puede explicar al CEO o al auditor.

### Fase 9. Piloto con cliente real (4 semanas, solapa con M6 a M8) - M9

- Un RFC real, un mes en paralelo con el proceso actual.
- Métricas: horas de cierre, facturas sin retrabajo, diferencias detectadas
  antes del pago, avisos confirmados como procedentes.

**Aceptación:** el cliente firma que el cierre fue más rápido y con menos
errores que su proceso manual.

## En paralelo desde la semana 1

- Buscar un cliente piloto con acuerdo de confidencialidad y un RFC de prueba.
- Revisión de seguridad al cerrar M1, M3 y M5.
- Pruebas y documentación como parte de cada entregable, no al final.

## Fuera de alcance por ahora

- Declaración anual y trámites ante el SAT en nombre del contribuyente.
- Nómina y Carta Porte completos (se detectan y se apartan, no se auditan aún).
- Sustituir por completo a un ERP o al contador en el corto plazo.
