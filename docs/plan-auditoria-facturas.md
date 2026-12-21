# Plan de proyecto: Flujo de agentes IA para auditoría de facturas (CFDI / SAT)

**Versión:** 0.4 (añade complementos, remediación, arquitectura de producto, modelo de aprobación y bóveda de secretos)
**Objetivo:** que las facturas que se descargan del SAT lleguen a los fiscalistas ya verificadas: datos correctos, importes e IVA recalculados, conciliadas contra cotización/OC/pago y correctamente categorizadas, con evidencia de cada validación.

---

## 1. Principio rector

> El dinero se calcula con código determinista. La IA interpreta, clasifica y explica. Nunca al revés.

Un LLM que "calcula" IVA es un pasivo fiscal. Todo importe, impuesto y total se recalcula con aritmética exacta (decimal, no float) y el agente solo decide qué hacer con el resultado.

---

## 2. Arquitectura del flujo

```mermaid
flowchart TD
    SAT[("SAT<br/>Descarga Masiva")] --> A1

    A1["A1 · Ingesta<br/>solicita y baja XML + metadata"] --> G1{"G1 · Integridad<br/>XML válido, sello, UUID único"}
    G1 -->|falla| EXC
    G1 -->|pasa| A2["A2 · Extracción<br/>emisor, receptor, conceptos, impuestos"]

    A2 --> G2{"G2 · Vigencia<br/>estatus SAT: vigente / cancelado"}
    G2 -->|cancelado| EXC
    G2 -->|vigente| A3["A3 · Motor fiscal<br/>recalcula subtotal, IVA, IEPS, retenciones"]

    A1 --> A8["A8 · Complementos<br/>REP, nómina, carta porte"]
    A8 --> G8{"G8 · Complemento<br/>ligado y con saldo"}
    G8 -->|falla| EXC
    G8 -->|pasa| A4

    A3 --> G3{"G3 · Cuadre aritmético<br/>diferencia ≤ $0.01"}
    G3 -->|no cuadra| EXC
    G3 -->|cuadra| A4["A4 · Conciliación 3 vías<br/>cotización / OC vs factura vs pago"]

    A4 --> G4{"G4 · Match<br/>dentro de tolerancia"}
    G4 -->|no| EXC
    G4 -->|sí| A5["A5 · Categorización<br/>cuenta, centro de costo, deducibilidad"]

    A5 --> G5{"G5 · Regla contable<br/>cuenta válida y asignada"}
    G5 -->|no| EXC
    G5 -->|sí| A6["A6 · Empaquetado y formato<br/>layout, totales, lote"]

    A6 --> G6{"G6 · Pre-flight<br/>sumas del lote = suma de partidas"}
    G6 -->|no| EXC
    G6 -->|sí| ENT["Entrega a fiscalistas<br/>XML + reporte + bitácora"]

    EXC["Bandeja de excepciones<br/>error clasificado por causante"] --> A9["A9 · Remediación<br/>solicitud con evidencia y SLA"]
    A9 --> HUM["Causante corrige<br/>o fiscalista decide"]
    HUM --> A5

    ENT --> A7["A7 · Auditor de cierre<br/>muestreo, KPIs, aprendizajes"]
```

**Regla dura:** sin pasar el gate, no avanza. Nada llega al fiscalista "por si acaso".

---

## 3. Catálogo de agentes

| Agente | Qué hace | Qué NO hace | Salida |
|---|---|---|---|
| **A0 Orquestador** | Enruta cada factura, controla gates, reintentos, bitácora | No valida ni calcula | Estado por factura y traza completa |
| **A1 Ingesta SAT** | Solicita descarga masiva (FIEL/CIEC), baja paquetes, reintenta, controla límites del SAT | No interpreta contenido | XML crudo + acuse + hash |
| **A2 Extracción** | Parsea CFDI 4.0 (y 3.3 legado), normaliza RFC, moneda, tipo de cambio, conceptos | No decide si es deducible | JSON canónico por factura |
| **A3 Motor fiscal** | Recalcula aritmética completa y compara con lo declarado en el XML | No opina sobre negocio | Diferencias exactas por concepto |
| **A4 Conciliación** | Cruza cotización/OC ↔ factura ↔ pago/REP/estado de cuenta | No inventa documentos faltantes | Match, parcial o huérfana |
| **A5 Categorización** | Propone cuenta contable, centro de costo, clasificación de gasto y deducibilidad | No cambia la cuenta sin regla o aprobación | Propuesta + nivel de confianza + motivo |
| **A6 Empaquetado** | Arma el lote en el formato que usan los fiscalistas, valida layout y sumas | No envía si el pre-flight falla | Paquete listo + reporte de lote |
| **A7 Auditor de cierre** | Muestreo post-entrega, mide precisión, detecta deriva | No corrige en silencio | KPIs y backlog de reglas |
| **A8 Complementos** | Valida REP (pago 2.0), nómina, carta porte, comercio exterior, impuestos locales, retenciones y notas de crédito | No inventa pagos ni complementos faltantes | Cada complemento atado a su UUID padre, con saldo y plazo |
| **A9 Remediación** | Clasifica la causa del error, identifica al causante y arma el paquete correctivo | No envía nada sin aprobación cuando el destinatario es externo | Borrador de solicitud + evidencia + SLA de seguimiento |

---

## 4. Reglas de validación (el corazón del sistema)

### 4.1 Cuadre aritmético (G3)

Se recalcula y se compara contra el XML:

- `subtotal = Σ(cantidad × valor unitario) − descuentos de partida`
- `total = subtotal − descuento global + IVA trasladado + IEPS − IVA retenido − ISR retenido`
- IVA por tasa del concepto: 16%, 8% (frontera), 0%, exento, y objeto de impuesto "no aplica"
- Redondeo a 2 decimales, modo half-up, sin tolerancia salvo `±0.01` configurable
- Moneda extranjera: tipo de cambio del XML vs tipo de cambio DOF del día de emisión (bandera si difiere)
- Retenciones de honorarios de persona física a persona moral: ISR 10% (612 y 621) o 1.25% (RESICO 626), IVA retenido como 2/3 exactos del IVA trasladado (16% → 10.6667%; 8% → 5.3333%), omisión de retenciones obligatorias y cuadre entre las retenciones por concepto y la cabecera. Documentos sin conceptos: solo coherencia contra base e IVA, sin inventar régimen. Detalle en [retenciones-honorarios.md](retenciones-honorarios.md)

**Cada regla devuelve:** `pasa / falla / no aplica`, valor esperado, valor encontrado, y la línea del XML que lo sustenta.

### 4.2 Concordancia de datos (G1–G2)

- RFC emisor y receptor contra catálogo de proveedores/clientes
- Nombre y régimen fiscal del receptor vs constancia de situación fiscal
- UUID no repetido (deduplicación global, no solo por lote)
- Estatus en SAT: vigente / cancelado / en proceso de cancelación
- Fecha de emisión dentro del periodo, folio y serie consistentes
- CFDI con complemento de pago (REP): que el pago referencie el UUID correcto

### 4.3 Conciliación de 3 vías (G4)

| Vía | Fuente | Qué se compara |
|---|---|---|
| 1. Compromiso | Cotización aprobada / OC | Conceptos, cantidad, precio unitario, moneda |
| 2. Factura | CFDI del SAT | Mismos conceptos, importes, IVA |
| 3. Pago | REP, estado de cuenta, ERP | Monto pagado, fecha, forma de pago (PUE/PPD) |

Reglas de tolerancia por tipo de gasto (ejemplo inicial, ajustable):

- Servicios recurrentes: 0% de desviación en precio unitario
- Materiales: ±2% por redondeo o flete
- Diferencias de cantidad: siempre excepción, nunca automático
- Factura sin OC: excepción, salvo categoría marcada como "sin OC permitida"

### 4.4 Categorización (G5)

- Cuenta contable por regla determinista (proveedor + tipo de gasto + centro de costo)
- LLM solo cuando no hay regla: lee descripción del concepto y propone, con umbral de confianza
- Bajo el umbral → excepción, no adivinanza
- Marca de deducibilidad: forma de pago (PUE obligatorio para deducir en el mes), requisitos del comprobante, gasto no deducible, nómina, inversión

### 4.5 Pre-flight del lote (G6)

- Suma de partidas del reporte = suma de XML del lote
- Cero facturas duplicadas dentro del lote
- Cero facturas canceladas
- Columnas obligatorias completas (sin celdas vacías en campos críticos)
- Formato de fecha, RFC y montos según el layout destino

---

### 4.6 Complementos (A8)

Un CFDI no es una factura suelta: es un árbol. Auditar el XML padre sin su complemento es auditar la mitad del documento.

| Complemento | Qué se valida | Error típico | Quién corrige |
|---|---|---|---|
| **Pago 2.0 (REP)** | UUID padre existe, es PPD y está vigente; RFC emisor/receptor coinciden; suma de `ImpPagado` ≤ saldo del documento; `NumParcialidad` incremental; `ImpSaldoInsoluto` = saldo anterior − pago; moneda y tipo de cambio contra el DOF; `MontoTotalPagos` cuadra con partidas + IVA del pago | REP por un pago que no existe, parcialidad mal numerada, pago en USD con tipo de cambio inventado, REP sobre factura cancelada | Proveedor emisor |
| **Nómina 1.2** | Percepciones, deducciones, otros pagos, ISR e IMSS calculados contra la tabla del periodo; RFC y CURP del empleado; días pagados vs periodo | Sueldo fuera de tabulador, ISR mal retenido, empleado dado de baja | Nómina interna |
| **Carta Porte 3.x** | Ubicaciones origen/destino, clave de producto, peso y unidad, placa y aseguradora del autotransporte, figura de transporte | Peso volumétrico inconsistente, placa vencida, destino fuera de ruta | Proveedor de transporte |
| **Comercio exterior 2.0** | RFC del receptor extranjero, domicilio, fracción arancelaria, unidad aduanera, tipo de cambio | Receptor extranjero sin RFC válido, fracción que no corresponde | Proveedor o agente aduanal |
| **Impuestos locales** | Tasa y base por entidad, entero a la autoridad | Tasa estatal desactualizada | Proveedor |
| **Retenciones e información de pagos** | Tipo de retención, monto, ejercicio, periodo | Retención de IVA aplicada a quien no es persona moral | Proveedor |
| **Nota de crédito (Egreso)** | UUID relacionado al CFDI original, motivo, monto ≤ factura original, efecto fiscal | Devolución sin nota, nota que excede el original | Proveedor |

**Reglas de oro del REP:**

- PPD sin REP = gasto no acreditado y probablemente no deducible en el mes. Se marca como bloqueado, no como "pendiente".
- Plazo: el REP debe emitirse dentro del mes siguiente al pago. El plazo exacto se toma de la RMF vigente como regla configurable, no del código duro.
- Si el REP se cancela, la factura original regresa automáticamente a "impaga" y el saldo se restaura.
- Un REP con importe mayor al saldo insoluto es error grave: puede esconder un segundo pago no registrado o un pago duplicado.
- La cadena completa que se guarda es: factura → pagos → REP → saldo → deducción. Si un eslabón falta, el fiscalista lo ve marcado en el reporte.

### 4.7 Remediación: no solo avisar, actuar (A9)

El sistema no debe terminar en "hay un error". Debe terminar en "esto se está corrigiendo con quien lo causó".

```mermaid
flowchart TD
    E["Error detectado<br/>en cualquier gate"] --> C{"¿Quién lo causó?"}
    C -->|Proveedor| P["Solicitud de corrección<br/>cancelación y sustitución"]
    C -->|Personal interno| I["Tarea con evidencia<br/>OC, comprobante, centro de costo"]
    C -->|Fiscalista| F["Cola de criterio<br/>caso que requiere decisión"]
    C -->|Sistema o PAC| S["Reintento automático<br/>y alerta técnica"]

    P --> D["Borrador con evidencia<br/>qué, cuánto, qué se espera"]
    I --> D
    D --> AP{"¿Destinatario externo?"}
    AP -->|Sí| HU["Aprobación humana<br/>un clic"]
    AP -->|No, interno| AUTO["Envío automático<br/>según política"]
    HU --> ENV["Enviado con folio<br/>y acuse"]
    AUTO --> ENV
    ENV --> SLA["Seguimiento con plazo<br/>3, 5 o 10 días hábiles"]
    SLA --> ESC{"¿Respondió?"}
    ESC -->|No| ESC2["Escalamiento<br/>al responsable del área"]
    ESC -->|Sí, corregido| RE["Re-validación<br/>misma cadena de gates"]
    ESC2 --> RE
    RE --> OK["Cerrado con evidencia<br/>de la corrección"]
```

**Matriz de remediación**

| Error | Causante | Acción correctiva | Plazo | ¿Auto-envío? |
|---|---|---|---|---|
| Datos fiscales incorrectos (RFC, régimen, nombre) | Proveedor | Solicitar cancelación con motivo 01 y sustitución | 3 días | No, aprobación |
| Importe o IVA mal calculado | Proveedor | Solicitud con desglose esperado vs recibido | 3 días | No, aprobación |
| REP faltante o fuera de plazo | Proveedor | Requerimiento de complemento con UUID y monto | 5 días | No, aprobación |
| REP con saldo incorrecto | Proveedor | Solicitud de sustitución del REP | 5 días | No, aprobación |
| Factura sin OC o cotización | Personal interno | Tarea a quien originó la compra | 2 días | Sí, interno |
| Falta comprobante de pago o viático | Personal interno | Tarea al solicitante del gasto | 3 días | Sí, interno |
| Centro de costo o cuenta mal asignada | Personal interno | Tarea al dueño del presupuesto | 2 días | Sí, interno |
| Categoría dudosa o gasto no deducible | Fiscalista | Cola de criterio, sin mensaje automático | Sin plazo | Nunca |
| Timeout o caída del SAT/PAC | Sistema | Reintento con backoff y alerta técnica | 1 hora | Sí, técnico |

**Controles sobre el envío**

- **Aprobación por lote, no por factura:** un solo clic aprueba 40 requerimientos al mismo proveedor. Sin eso, el sistema genera trabajo en vez de quitarlo.
- **Evidencia obligatoria:** cada solicitud incluye UUID, concepto, monto esperado, monto recibido, regla incumplida y el XML como adjunto. Un proveedor puede pelear una solicitud sin evidencia, y con razón.
- **Canal oficial y trazable:** correo desde el dominio de la empresa con acuse, nunca WhatsApp personal ni un script sin registro.
- **Anti-abuso:** límite de solicitudes por proveedor al mes; si un proveedor acumula 5 errores en el trimestre, se escala a compras y no se le sigue escribiendo factura por factura.
- **Nunca pedir cancelación sin motivo fiscal válido.** Cancelar una factura con motivo equivocado es un problema del proveedor y del receptor.
- **El proveedor corrige, el sistema re-valida.** Al llegar la sustitución, se corre la cadena completa otra vez. Si vuelve a fallar, cuenta como reincidencia y no se cierra el ticket.

## 5. Fases, entregables y criterios de aceptación

| Fase | Duración | Entregable | Se acepta cuando |
|---|---|---|---|
| **F0 · Descubrimiento y reglas** | Semana 1 | Mapa de fuentes, catálogo de 40–60 reglas fiscales, muestra de 50 facturas reales anonimizadas | El fiscalista valida el catálogo de reglas |
| **F1 · Ingesta y validez** | Semanas 2–3 | Descarga desde SAT, parser CFDI 4.0/3.3, deduplicación, estatus | 100% de la muestra se descarga y clasifica sin intervención |
| **F2 · Motor fiscal** | Semanas 4–5 | Recálculo aritmético completo + reporte de diferencias | Cero falsos negativos en 200 facturas de prueba; toda diferencia explicada |
| **F3 · Conciliación 3 vías** | Semanas 6–7 | Cruce con cotizaciones, OC y pagos, tolerancias configurables | 90% de match automático en facturas con OC |
| **F4 · Complementos** | Semanas 8–9 | REP, nómina, carta porte, comercio exterior, notas de crédito, árbol factura→pago→saldo | 100% de REP atados a su UUID y con saldo correcto; cero REP huérfanos |
| **F5 · Categorización** | Semana 10 | Reglas contables + clasificador con umbral de confianza | ≥85% de acierto contra categorización manual previa |
| **F6 · Remediación** | Semanas 11–12 | Clasificador de causante, generador de solicitudes con evidencia, seguimiento con SLA, escalamiento, re-validación | Un error real de proveedor se corrige y se cierra sin que nadie lo persiga a mano |
| **F7 · Entrega y pre-flight** | Semana 13 | Paquete en formato de fiscalistas + bandeja de excepciones | Un lote real cierra sin retrabajo manual de formato |
| **F8 · Piloto y ajuste** | Semana 14 | Corrida en paralelo con el proceso actual, KPIs, backlog | 2 cierres consecutivos con menos horas que el proceso manual |

**Duración total estimada:** 14 semanas de núcleo funcional, 16–18 semanas con la capa de producto (API, multi-tenant, canales, perfiles de salida) detallada en la sección 10. Complementos y remediación son los dos módulos que más tiempo agregan y los que más valor entregan: sin ellos el sistema avisa, pero no resuelve. Las 14 semanas aplican a un solo RFC/empresa en un despliegue dedicado.

---

## 6. Métricas de éxito

| KPI | Meta MVP | Meta 6 meses |
|---|---|---|
| Facturas que llegan al fiscalista sin retrabajo | 70% | 90% |
| Diferencias detectadas antes del pago | 100% de las de la muestra | 100% |
| Falsos positivos (excepciones que no eran problema) | <10% | <3% |
| Horas de revisión manual por cierre | −40% | −70% |
| Tiempo de cierre mensual | −1 día | −3 días |
| REP conciliados sin intervención | 95% | 99% |
| Días promedio para que un proveedor corrija | 4 días | 2 días |
| Errores cerrados sin escalar a un humano | 60% | 85% |

---

## 7. Riesgos y controles

| Riesgo | Impacto | Control |
|---|---|---|
| Manejo de e.firma / CIEC | Crítico, legal | Guardar en bóveda cifrada (HSM o secret manager), acceso por rol, nunca en prompts ni en logs, rotación y auditoría de uso |
| Límites y caídas del SAT | Medio | Reintentos con backoff, cola persistente, ventana de descarga anticipada, alerta si un periodo queda incompleto |
| Facturas canceladas después de la entrega | Alto | Re-chequeo de estatus en el cierre y en el día de pago |
| REP faltantes en PPD | Alto | Detección de pago sin complemento y bloqueo de deducción |
| Tipo de cambio y moneda extranjera | Medio | Comparación contra DOF y bandera explicable |
| Falsos positivos que harten al fiscalista | Alto (adopción) | Excepciones con razón clara y evidencia, no solo "error"; revisión semanal de reglas ruidosas |
| Deriva del clasificador | Medio | Muestreo mensual del auditor de cierre y recalibración de umbrales |
| Sin OC para muchos gastos | Medio | Categorías con política explícita "sin OC permitida" y límite de monto |
| Un correo de requerimiento sale con datos equivocados | Alto (relación con proveedor) | Aprobación por lote con vista previa; plantillas con campos validados; nunca envío libre generado por el modelo |
| Proveedor disputa la solicitud o se molesta | Medio | Evidencia adjunta siempre; tono neutral de plantilla; escalamiento a compras tras reincidencia |
| Suplantación de la empresa hacia proveedores | Medio | Dominio oficial, firma en el correo, folio de requerimiento verificable |
| REP fuera de plazo destruye la deducción | Alto | Alerta a 10 días del vencimiento del mes siguiente y bloqueo visible en el reporte |
| Reincidencia del mismo proveedor | Medio | Contador de errores por proveedor y regla de escalamiento automático a compras |

**Cumplimiento:** conservación de XML por 5 años (CFF art. 30), aviso de privacidad y minimización de datos personales (LFPDPPP), bitácora inmutable de quién aprobó qué.

---

## 8. Stack sugerido (reversible)

- **Orquestación:** Python + FastAPI con cola (o n8n si el equipo prefiere visual; el cálculo igual va en código)
- **Parser CFDI:** validación contra XSD oficial + librería propia o de confianza
- **Datos:** PostgreSQL con esquema por factura, partidas, eventos y evidencia
- **Artefactos:** almacenamiento de objetos para XML/PDF con hash y retención
- **LLM:** solo para lectura de cotizaciones/PDF no estructurados y propuesta de categoría; salida siempre estructurada y con umbral
- **Entrega:** carpeta compartida o API al sistema contable, según lo que ya usen los fiscalistas

**Fuente de descarga:** dos caminos reales. Directo al SAT con FIEL (control total, más mantenimiento y límites) o vía PAC/proveedor autorizado (más simple, costo mensual). La decisión cambia F1 y el modelo de riesgos.

---

## 9. Decisiones que necesito de ti

1. **Fuente:** ¿descarga directa del SAT con su e.firma, o ya trabajan con un PAC/proveedor de facturación?
2. **Escala:** ¿cuántas facturas al mes y cuántos RFC? ¿Una empresa o varias (despacho)?
3. **Sistemas:** ¿qué usan hoy para contabilidad y para OC/pagos? ¿Hay API o habrá que leer archivos?
4. **Entrada de compromisos:** ¿las cotizaciones llegan por correo, PDF, WhatsApp, ERP?
5. **Salida:** ¿el fiscalista recibe Excel, PDF, XML en carpeta, o carga en un sistema?
6. **Envío a causantes:** ¿desde qué correo u oficina salen los requerimientos a proveedores? ¿Quién firma y quién aprueba?
7. **Auto-envío:** ¿qué tipos de error internos quieres que se manden solos, y cuáles siempre con aprobación? Mi recomendación: externos siempre con un clic, internos automáticos salvo gasto above un monto que tú definas.

**Siguen abiertas:** correo y firma de los requerimientos, política de auto-envío a internos, nivel de aislamiento entre empresas y si el motor se vende también a despachos externos.

---

## 10. Ajustes por tus respuestas (v0.2)

### 10.1 Lo que cambia el panorama

Estás construyendo tu propio sistema contable tipo Contalink/Odoo. Eso convierte este flujo de "herramienta interna" en **módulo de producto**.

Consecuencia directa: **API-first desde el día 1**, multi-tenant desde el diseño y perfiles de salida configurables. Si se construye como herramienta interna y después se intenta convertir en módulo, el costo de adaptación ronda el 40% del proyecto otra vez.

Y una advertencia de amigo: son dos productos difíciles al mismo tiempo. Un sistema contable completo y un motor de auditoría fiscal con IA no comparten equipo ni prioridades con facilidad. Recomiendo construir el motor como **servicio independiente con API**, que puede salir antes que el sistema contable y hasta venderse aparte.

### 10.2 Supuestos confirmados

| Dimensión | Decisión | Implicación técnica |
|---|---|---|
| Descarga | Híbrida: PAC + SAT directo | Doble fuente, reconciliación por UUID, el SAT como verdad |
| Volumen | Hasta 5,000 facturas/mes por empresa | 250 por día hábil. No es un problema de cómputo |
| Empresas | Multi-empresa, y también una sola | Aislamiento por tenant desde el esquema de datos |
| Contabilidad | Sistema propio en construcción | Integración por API, sin adaptadores a ERP ajenos |
| Entrada | Multicanal, se define en el setup | Framework de conectores + normalizador de documentos |
| Salida | Según cómo trabaje cada fiscalista | Perfiles de salida + pre-póliza contable |

### 10.3 Descarga híbrida: cómo se usa de verdad

El híbrido no es "las dos por si una falla". Es una **verificación cruzada**:

- **PAC como fuente primaria programada:** pull diario paginado, con reintentos y acuse por lote.
- **SAT directo con FIEL como verificador semanal:** recorre el mismo periodo y detecta lo que el PAC no entregó.
- **Conciliación por UUID entre ambas fuentes.** Si el SAT tiene una factura que el PAC no trajo, eso no es una factura faltante: es un incidente con el proveedor. Alerta distinta, dueño distinto.
- **El SAT manda en estatus, cancelaciones y sustituciones.** El PAC puede tener retraso; el SAT no.
- **Continuidad real:** si el PAC cae, el flujo sigue por SAT directo. Si el SAT limita, se respalda en el PAC. Ese es el valor.
- **FIEL por tenant, cifrada con KMS**, usada solo por el worker de descarga. El orquestador de agentes nunca la ve, ni en prompt ni en log.

### 10.4 Multi-tenant sin dolor

- `tenant_id` en todas las tablas + **Row Level Security en PostgreSQL**. Más simple que un esquema por cliente y suficiente hasta ~200 empresas.
- Un **catálogo de reglas versionado por tenant**: tolerancias, cuentas, políticas de OC y umbrales son de cada empresa, no del producto.
- Credenciales: un secreto por tenant, rotación programada, registro de cada uso.
- **Aislamiento de LLM:** sin contexto compartido entre empresas, sin caché común de documentos, sin ejemplos de un cliente en el prompt de otro.
- Almacenamiento por prefijo y cifrado por tenant, con retención de 5 años configurable.

### 10.5 Multicanal configurable

| Canal | Conector | Qué entrega |
|---|---|---|
| Correo | IMAP o Microsoft Graph, por buzón o regla | XML, PDF, cotizaciones |
| WhatsApp Business | API, lectura de adjuntos | PDF, fotos de facturas |
| Carpeta o Drive | vigilancia de carpeta | Lotes XML/PDF |
| Carga manual | Interfaz | Archivo suelto |
| API / sistema propio | Webhook | XML directo |

Cada canal produce un **sobre normalizado**. Antes de la cadena de gates, un clasificador decide qué es: factura, REP, nota de crédito, cotización, comprobante de pago u otro. Sin esa clasificación, el multicanal se convierte en basura entrando rápido.

### 10.6 Perfiles de salida

"Según cómo trabaje el fiscalista" se resuelve con perfiles configurables, no con un formato único:

- **Lista de trabajo:** Excel con columnas mapeables por cliente.
- **Pre-póliza:** asiento sugerido con cuenta, subcuenta, referencia, concepto, cargo, abono, IVA y retención. Es el formato que más tiempo ahorra, porque el fiscalista deja de capturar.
- **Paquete de auditoría:** PDF de lote + XML + bitácora de validaciones.
- **API:** JSON al sistema propio, para que la contabilidad se alimente sola.

### 10.7 Capacidad y costo

Con 5,000 facturas al mes, el cómputo es trivial. El cuello de botella es la **cola de excepciones**, no el servidor.

| Concepto | Estimado mensual (5,000 facturas) |
|---|---|
| Infraestructura (app, base, almacenamiento) | $60–120 USD |
| PAC | $30–100 USD |
| LLM (solo documentos no estructurados) | $10–40 USD |
| KMS y gestión de secretos | $5–20 USD |
| **Total operativo** | **$105–280 USD** |

Cifras estimadas, a validar con cotizaciones reales de PAC y nube.

**Matemática de la operación:** 5,000 al mes son 250 por día hábil, y en cierre se concentra quizá el 60% en tres días (~1,000 diarias). Una máquina pequeña lo procesa sin sudar. Pero si la tasa de excepción es 12%, son 600 casos al mes, 30 al día. Eso sí es trabajo humano, y por eso la calidad de la bandeja de excepciones decide si el producto se usa o se abandona.

### 10.8 Cronograma (16–18 semanas)

```mermaid
gantt
    title Ruta del proyecto 2027
    dateFormat YYYY-MM-DD
    section Núcleo
    F0 Descubrimiento y reglas      :2027-01-11, 2027-01-22
    F1 Ingesta híbrida y parser     :2027-01-25, 2027-02-05
    F2 Motor fiscal                 :2027-02-08, 2027-02-19
    F3 Conciliación 3 vías          :2027-02-22, 2027-03-05
    F4 Complementos                 :2027-03-08, 2027-03-19
    F5 Categorización               :2027-03-22, 2027-04-02
    F6 Remediación                  :2027-04-05, 2027-04-16
    section Producto
    F7 API, multi-tenant, canales   :2027-04-19, 2027-04-30
    F8 Perfiles de salida           :2027-05-03, 2027-05-07
    section Piloto
    F9 Piloto con fiscalistas       :2027-05-10, 2027-05-21
```

**Equipo mínimo:** 1 desarrollador backend de tiempo completo, 0.4 de un especialista fiscal, 0.2 de QA, 0.2 de PM. Aproximadamente 25–28 semanas-persona.

**Atajo recomendado:** si necesitas demostrar valor antes de mayo, entrega F1–F3 (ingesta, motor fiscal y conciliación) como servicio con API y una salida en Excel. Eso ya elimina la mayor parte del trabajo manual y no requiere la capa multi-tenant.

### 10.9 Riesgo principal de esta versión

| Riesgo | Por qué duele | Mitigación |
|---|---|---|
| Dos productos en paralelo | El sistema contable y el motor compiten por el mismo equipo | Motor como servicio separado, contrato de API desde la semana 1 |
| Custodia de FIEL de terceros | Si vendes a despachos, custodias su firma electrónica: responsabilidad legal alta | Contrato de encargado de tratamiento, cifrado por tenant, auditoría de accesos, y opción de que el cliente use su propio PAC sin entregar FIEL |
| Multi-tenant a medias | Una fuga entre empresas termina el producto | RLS desde la primera tabla, pruebas de aislamiento en cada release |
| Canal WhatsApp | Adjuntos de baja calidad, muchos no son facturas | Clasificador antes de la cadena y cuarentena de documentos dudosos |
| Salida "según el fiscalista" | Se convierte en 20 formatos distintos | 4 perfiles base y mapeo de columnas, no desarrollo por cliente |

---

## 11. Modelo de envío y aprobación (v0.3)

Decisiones tomadas: **el requerimiento sale a nombre del fiscalista que procesa la factura**, los errores internos **se envían todos sin aprobación**, y los externos **pasan por aprobación del rol responsable asignado**.

### 11.1 Quién envía, y sus consecuencias

Enviar a nombre del fiscalista es lo correcto para la relación con el proveedor: el proveedor reconoce a quién le escribió. Trae tres consecuencias técnicas:

- **Autenticación delegada por persona** (OAuth de Microsoft 365 o Google Workspace), con permiso de envío revocable en un clic.
- **Entregabilidad:** un correo "en nombre de" un buzón compartido suele caer en spam o levantar sospecha. Hay que configurar SPF, DKIM y DMARC del dominio y monitorear rebotes. Si el proveedor reporta que no le llega, se cambia a buzón de servicio con Reply-To al fiscalista.
- **Bajas de personal:** al desactivar a un fiscalista, sus hilos abiertos se reasignan y el historial de conversación queda con el tenant, no con la persona.

### 11.2 Quién aprueba

| Tipo de error | Ruta | Aprobación |
|---|---|---|
| Interno (OC, comprobante, centro de costo) | Directo al responsable del área | Ninguna, auto-envío |
| Externo (proveedor) | Al rol responsable asignado | Obligatoria, un clic por lote |
| Criterio fiscal (deducibilidad, categoría dudosa) | Cola del fiscalista | Nunca se envía |
| Técnico (SAT, PAC) | Alerta al equipo técnico | Auto |

**La regla que evita el desastre:** la aprobación cubre el **contenido exacto**. Si después de aprobar cambia el monto, el destinatario o una línea del texto, se vuelve a pedir. Se guarda el hash del mensaje aprobado junto con quién aprobó y cuándo.

### 11.3 Agrupamiento: la diferencia entre útil y plaga

- **Internos:** un solo correo diario por persona con todas sus tareas pendientes. Nunca 20 correos por 20 facturas. Eso destruye la adopción en una semana.
- **Externos:** un requerimiento por proveedor y por lote, con tabla de facturas afectadas y un total. No una carta por UUID.
- **Límite de cortesía:** máximo configurable de requerimientos por proveedor al mes. Al llegar al tope, se escala a compras en lugar de seguir escribiendo.

### 11.4 Máquina de estados

```mermaid
stateDiagram-v2
    [*] --> Detectado
    Detectado --> Clasificado: causante identificado
    Clasificado --> AutoEnviado: interno
    Clasificado --> EnAprobacion: externo
    EnAprobacion --> Aprobado: responsable aprueba
    EnAprobacion --> Rechazado: responsable rechaza
    EnAprobacion --> Escalado: sin respuesta 8 h
    Escalado --> Aprobado: aprueba el suplente
    Aprobado --> Enviado
    AutoEnviado --> Enviado
    Enviado --> EsperandoCorreccion
    EsperandoCorreccion --> Revalidando: llega sustituto o REP
    EsperandoCorreccion --> Escalado2: vence el plazo
    Escalado2 --> EsperandoCorreccion: se reasigna
    Revalidando --> Cerrado: pasa los gates
    Revalidando --> EnAprobacion: vuelve a fallar
    Rechazado --> Cerrado: con motivo registrado
```

### 11.5 Permisos

| Rol | Ve | Aprueba externos | Envía internos | Límite |
|---|---|---|---|---|
| Fiscalista | Su cartera de facturas | No | Sí, a nombre propio | Sin límite |
| Responsable de área o compras | Requerimientos de su área o proveedores | Sí | No | Hasta el monto que se le defina |
| Administrador | Todo el tenant | Sí, y delega | No | Configura todo |
| Auditor de cierre | Solo lectura y métricas | No | No | No aplica |

### 11.6 Casos borde que hay que resolver antes de producción

| Caso | Comportamiento |
|---|---|
| Proveedor sin correo registrado | Se detiene y pide alta de contacto, no se inventa destinatario |
| Correo rebota | Reintento una vez, luego tarea para actualizar el contacto del proveedor |
| El aprobador está de vacaciones | Suplente obligatorio configurado por tenant; sin suplente, la cola se congela y se alerta |
| El aprobador no responde en 8 horas | Escala al suplente; a las 24, al jefe del área |
| El proveedor responde por WhatsApp | Se registra la evidencia a mano en el ticket, con captura y fecha |
| El proveedor responde sin corregir | Cuenta como reincidencia y no cierra el ticket |
| La factura se cancela mientras espera | El ticket se cierra solo, con motivo "cancelada por el emisor" |
| El mismo error se repite en 5 facturas del mismo proveedor | Un solo requerimiento consolidado, no cinco |
| Llega la sustitución y vuelve a fallar | Re-validación completa; segundo fallo escala a compras |

### 11.7 Plantillas base

**Requerimiento a proveedor**

> Asunto: Solicitud de corrección CFDI [folio] | [RFC proveedor]
>
> Estimado equipo de [proveedor]:
>
> Al validar el comprobante con UUID [UUID] de fecha [fecha] por $[monto], encontramos lo siguiente:
>
> [Tabla: concepto, valor en el CFDI, valor esperado, regla]
>
> Para poder registrar el gasto, necesitamos que emitan la sustitución correspondiente antes del [fecha límite]. Adjuntamos el XML recibido y el detalle del cálculo.
>
> Cualquier duda, responda a este correo y queda registrada en el folio [folio].
>
> [Nombre], [puesto] | [empresa]

**Tarea interna**

> Asunto: Falta [OC / comprobante / centro de costo] en factura [folio]
>
> [Nombre], necesitamos [acción concreta] para la factura de [proveedor] por $[monto], con vencimiento [fecha].
>
> Es un solo paso: [instrucción de una línea].
>
> Folio [folio]. Si ya está resuelto, ignora este correo.

---

## 12. Bóveda de secretos y datos sensibles (v0.4)

La bóveda no es un candado más: es la única puerta. Si un secreto puede leerse desde dos lugares, no está protegido.

### 12.1 Qué entra y qué no

| Dato | Dónde vive | Quién lo lee | Retención |
|---|---|---|---|
| FIEL (.key y .cer) | Objeto cifrado + llave en bóveda | Solo el worker de descarga | Vigencia del certificado |
| Contraseña de la FIEL | Bóveda, separada del archivo | Solo el worker de descarga | Vigencia del certificado |
| CIEC | Bóveda | Worker de descarga | Rotación anual |
| API keys del PAC | Bóveda | Servicio de ingesta | 90 días |
| Tokens OAuth de correo | Bóveda | Servicio de canales | Se refrescan solos |
| Credenciales de base de datos | Bóveda, dinámicas y de corta vida | Servicios | 1 hora |
| CLABE y datos bancarios del proveedor | Columna cifrada + llave en bóveda | Fiscalista autorizado | 5 años |
| Datos de nómina (CURP, RFC, salario) | Columna cifrada | Nómina y fiscalista | 5 años |
| XML y PDF de facturas | Objetos cifrados | Servicios y fiscalista | 5 años |

**Lo que nunca entra a la bóveda:** facturas, XML, logs, prompts, ni datos de negocio. La bóveda guarda llaves y credenciales, no el contenido. Mezclarlo encarece el acceso y multiplica el riesgo.

**Lo que nunca sale de la bóveda hacia un modelo:** nada. El orquestador de agentes no tiene permiso de lectura sobre secretos, ni siquiera sobre la ruta. Se lo impide la política, no la buena intención.

### 12.2 Arquitectura

```mermaid
flowchart TB
    subgraph APP["Capa de aplicación"]
        ORQ["Orquestador de agentes"]
        WRK["Worker de descarga SAT"]
        CAN["Servicio de canales"]
    end
    subgraph VAULT["Bóveda"]
        POL["Políticas por identidad"]
        SEC["Secretos y llaves"]
        KMS["KMS, llave maestra por tenant"]
        AUD["Registro inmutable"]
    end
    subgraph STORE["Almacenamiento"]
        OBJ["Objetos cifrados<br/>.key, .cer, XML"]
    end
    ORQ -->|"sin permiso de lectura"| POL
    WRK -->|"identidad de servicio"| POL
    CAN -->|"identidad de servicio"| POL
    POL --> SEC
    SEC --> KMS
    WRK -->|"descifra solo en memoria"| OBJ
    WRK -->|"única salida permitida"| SAT["SAT"]
    POL --> AUD
```

**Cifrado en sobre:** cada tenant tiene su llave de datos, y esa llave se protege con la llave maestra del KMS. Una fuga del almacenamiento entrega bytes sin valor. Borrar la llave de un tenant equivale a borrar sus archivos, sin dejar copias legibles en respaldos.

### 12.3 Manejo de la FIEL, paso a paso

1. **Alta:** el cliente sube `.cer` y `.key` por la interfaz, y captura la contraseña en un campo aparte. El archivo va cifrado al almacenamiento, la contraseña va a la bóveda. Nunca viajan juntos en el mismo registro.
2. **Uso:** el worker pide una credencial de corta vida, descifra en memoria, firma la solicitud al SAT y borra la llave de la memoria al terminar.
3. **Prohibido:** escribirla en disco plano, imprimirla en logs, pasarla a un prompt, incluirla en un respaldo sin cifrar o mandarla por correo. Estas cuatro reglas se prueban con tests automáticos, no con un documento.
4. **Baja:** se revoca el acceso, se destruye la llave de datos y se guarda evidencia del borrado. Si el cliente se va, no queda nada legible.
5. **Vigilancia:** alerta si la FIEL se lee fuera de la ventana de descarga, desde una identidad inesperada o más veces de las previstas en el día.

### 12.4 Aislamiento y rotación

- **Una llave maestra por tenant.** El compromiso de una empresa no alcanza a las demás.
- **Identidades de servicio, no personas.** Los humanos no tienen rutas directas a la bóveda.
- **Credenciales dinámicas de base de datos** con vida de una hora, emitidas por la bóveda. Nada de usuario y contraseña fijos en un archivo de configuración.
- **Rotación programada:** PAC cada 90 días, CIEC anual, FIEL según vigencia del certificado. Cada rotación se prueba sin tumbar el servicio.
- **Entornos separados:** desarrollo y pruebas usan credenciales de sandbox. Jamás una FIEL real en una laptop.

### 12.5 Acceso humano y llave de emergencia

A veces hay que entrar. Eso se resuelve con un procedimiento, no con una excepción:

- Solicitud con motivo, aprobada por el administrador del tenant.
- Acceso por tiempo limitado, a una ruta concreta.
- Todo lo que se lee queda registrado y notificado al cliente.
- La llave de emergencia se prueba cada trimestre. Una que nunca se probó no sirve el día que se necesita.

### 12.6 Auditoría

- Registro inmutable de cada lectura: quién, qué, cuándo, desde qué servicio y con qué motivo.
- Alertas: lectura fuera de horario, volumen anómalo, intento desde un tenant distinto, fallos repetidos de descifrado.
- Reporte mensual de accesos exportable, útil también para auditorías del cliente.

### 12.7 Bonus: la bóveda también frena el fraude de cambio de cuenta

El fraude más común en cuentas por pagar no es una factura falsa: es un correo que dice "cambiamos nuestra CLABE, paga aquí". Si el sistema guarda la cuenta bancaria del proveedor en la bóveda y la trata como dato protegido:

- Cambio de CLABE detectado = **bloqueo del pago** y verificación por canal independiente (teléfono registrado, no el del correo).
- Validación de dígito verificador de la CLABE al alta.
- Nunca se acepta una instrucción de cambio de cuenta que llegue adjunta a una factura o a un correo del proveedor.
- Historial de cuentas por proveedor con fecha y quién autorizó el cambio.

Esto convierte un requisito de seguridad en una función que el cliente agradece y que ningún competidor está cobrando.

### 12.8 Pruebas de aceptación de seguridad

| Prueba | Criterio |
|---|---|
| Búsqueda de secretos en el repositorio, historial incluido | Cero hallazgos |
| Revisión de logs en busca de `.key`, contraseñas y tokens | Cero hallazgos |
| Acceso cruzado entre tenants | Siempre 403 |
| Destruir la llave de un tenant | Sus archivos quedan ilegibles |
| Lectura de FIEL fuera de ventana | Genera alerta en menos de un minuto |
| Rotación de credenciales del PAC | Sin interrupción del servicio |
| Restauración de la bóveda desde respaldo | Probada y documentada |
| Revocación de un fiscalista | Sus accesos y tokens mueren en menos de cinco minutos |

**Costo de esta capa:** aproximadamente una semana adicional, que debe empezar en la semana 1 y no al final. Añadir bóveda después obliga a reescribir la capa de acceso a datos.



