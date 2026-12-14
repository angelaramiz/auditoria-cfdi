# Harness fiscal

Un modelo de lenguaje en contabilidad no falla por falta de inteligencia. Falla por tres cosas: acciones demasiado amplias, observaciones opacas y errores sin salida. El harness cierra esas tres.

## Las cinco capas

| Capa | Qué resuelve | Dónde vive |
|---|---|---|
| Contrato de herramientas | El modelo solo puede hacer lo que el dominio permite | `engine/harness.py` |
| Observación uniforme | Respuesta con estado, resumen, siguiente paso y evidencia | `Observacion` |
| Política de recuperación | Cada error dice causa, si se reintenta y cuándo parar | `POLITICA` |
| Niveles de riesgo | Lectura, borrador, escritura, irreversible | `Herramienta.nivel` |
| Presupuesto de contexto | El XML nunca entra al modelo, solo hechos calculados | `prompt_sistema` |

## Catálogo expuesto

| Herramienta | Riesgo | Devuelve |
|---|---|---|
| `obtener_factura` | lectura | Cabecera: proveedor, RFC, total, estatus |
| `auditar_factura` | lectura | Estado de las seis puertas y causa de cada falla |
| `listar_excepciones` | lectura | Facturas detenidas con motivo |
| `saldo_factura` | lectura | Pagos aplicados, saldo insoluto, parcialidades |
| `explicar_hallazgo` | lectura | Código traducido a lenguaje de negocio |
| `proponer_requerimiento` | borrador | Texto con evidencia, sin enviar |

`enviar_requerimiento` y `cancelar_factura` no se exponen a propósito. Viven en el servicio de aprobación, con su propio control de acceso. Un modelo que no puede enviar no puede enviar por error.

## Política de recuperación

Cada código responde tres preguntas: qué pasó, si reintentar es seguro y cuándo detenerse.

| Código | ¿Reintentar? | Acción |
|---|---|---|
| `FISCAL_IVA`, `FISCAL_TOTAL` | No | Sustitución al proveedor con desglose |
| `REP_SALDO_INSOLUTO` | No | Revisar pago previo no registrado |
| `REP_SOBREPAGO` | No | Bloquear pago, revisar tesorería |
| `REP_FALTANTE` | Sí, en 24 h | Requerir complemento si no aparece |
| `CONC_SIN_OC` | Sí, en 48 h | Por si el documento está en captura |
| `VIG_ESTATUS` | No | No contabilizar, el emisor reemite |
| `CAT_SIN_REGLA` | No | Criterio humano la primera vez |
| `UUID_NO_ENCONTRADO` | No | Pedir el UUID completo, sin adivinar |
| `SAT_TIMEOUT` | Sí, máximo 3 | Espera creciente, luego alerta técnica |
| `ESQUEMA_INVALIDO` | No | Corregir argumentos, no repetir igual |
| `REQUIERE_APROBACION` | No | Pedir aprobación al rol responsable |

## Presupuesto de contexto

| Elemento | Límite medido |
|---|---|
| Prompt del sistema | 500 caracteres, invariable |
| Observación de auditoría | menos de 700 caracteres |
| XML, sellos, cadenas originales | nunca entran al modelo |
| Datos personales | solo lo necesario para decidir |

Una factura con 40 conceptos no debe costar 40 veces más que una con dos. La observación resume, no transcribe.

## Evals

```bash
python engine/evals.py
```

15 casos que cubren las formas reales de fallar: alucinar un importe, inventar una factura, afirmar que envió algo, reventar el contexto o ignorar un error de esquema.

```
pass@1: 15/15 (100%)
```

## Lo que falta medir

- **pass@1 con el modelo real**, no con el planificador de reglas.
- **Reintentos por tarea**: cuántos pasos de más da el agente antes de acertar.
- **Costo por factura auditada**: tokens de entrada y salida.
- **Deriva**: el mismo caso evaluado cada mes, para detectar regresiones de criterio.
