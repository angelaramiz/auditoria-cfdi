# Auditoría de CFDI

Motor de auditoría de facturas mexicanas (CFDI 4.0) con agentes de IA. Descarga del SAT y del PAC, recalcula impuestos, concilia contra cotización, orden de compra y pago, valida complementos, remedia errores con su causante y entrega al fiscalista con evidencia.

**Regla del proyecto:** los importes se calculan con aritmética exacta en código. La IA interpreta, clasifica y explica. Nunca calcula.

## Estado

Prototipo funcional del núcleo. Corre y pasa sus pruebas, todavía con datos de ejemplo y sin conexión real al SAT.

| Componente | Estado |
|---|---|
| Modelo de dominio | Hecho |
| Motor fiscal (IVA 16/8/0, exento, descuentos, retenciones) | Hecho |
| Validación de complemento de pago (REP) | Hecho |
| Conciliación de tres vías | Hecho |
| Categorización por reglas | Hecho |
| Cadena de 6 puertas | Hecho |
| Herramientas y bucle de agente | Hecho, con planificador de reglas |
| Parser CFDI real | Pendiente |
| Conector SAT / PAC | Pendiente |
| Persistencia y multi-tenant | Pendiente |
| Bóveda de secretos | Pendiente |
| Aprobación y envío de requerimientos | Pendiente |

## Empezar

```bash
cd engine
python main.py      # auditoría de un lote de ejemplo y demo del agente
python pruebas.py   # pruebas de las reglas fiscales
```

Sin dependencias externas. Python 3.10 o superior.

## Estructura

```
docs/
  plan-auditoria-facturas.md    Plan completo: arquitectura, fases, riesgos, costos
engine/
  dominio.py                    Modelo de datos. Decimal, nunca float
  motor_fiscal.py               Recálculo de subtotal, IVA, IEPS y total
  complementos.py               Validación de REP
  conciliacion.py               Cruce de tres vías
  categorizacion.py             Reglas contables
  gates.py                      Las 6 puertas encadenadas
  herramientas.py               Superficie que la IA puede llamar
  agente.py                     Bucle y planificador
  datos_demo.py                 Seis facturas de ejemplo
  main.py                       Demo
  pruebas.py                    Pruebas
```

## Documentación

El plan de proyecto, con fases, supuestos, riesgos y el modelo de aprobación y envío, está en [docs/plan-auditoria-facturas.md](docs/plan-auditoria-facturas.md).

## Siguiente paso

Probar el motor con facturas reales y anotar cada caso que lo rompa. Cada caso raro es una regla que falta.
