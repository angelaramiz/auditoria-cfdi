# Motor de auditoría de CFDI (walking skeleton)

Prototipo ejecutable del flujo descrito en el plan. No es una maqueta de pantallas: es la parte difícil, funcionando.

**La regla que sostiene todo:** los importes, el IVA y los saldos se calculan con `Decimal` en código. La IA no calcula nada, solo elige herramientas y explica resultados.

## Cómo correrlo

Sin dependencias, Python 3.10 o superior.

```bash
python main.py                    # auditoría del lote y demo del agente
python pruebas.py                 # pruebas de las reglas fiscales
python pruebas_conciliacion.py    # conciliación exacta, Setup y casos aleatorios
python cfdi.py lote/ --auditar --setup setup.json
python simulador.py               # 43 facturas de prueba contra el auditor
python panel_simulador.py         # panel web con diagrama de flujo en vivo
python pruebas_panel.py           # pruebas del panel
```

## Qué demuestra

| Factura | Caso | Resultado |
|---|---|---|
| 11111111 | Todo correcto, PUE | Pasa las 6 puertas |
| 22222222 | IVA declarado 150 cuando son 160 | Bloqueo con diferencia exacta |
| 33333333 | PPD con complemento de pago correcto | Pasa, saldo 13,200 |
| 44444444 | REP con saldo insoluto mal calculado | Bloqueo, detecta pago no registrado |
| 55555555 | Factura sin orden de compra | Bloqueo, causante interno |
| 66666666 | Cancelada en el SAT | Bloqueo, no se contabiliza |

## Estructura

```
dominio.py         Modelo de datos. Todo Decimal, nada de float.
dinero.py          Centavos enteros, ROUND_HALF_UP, fracciones exactas.
configuracion.py   Setup inmutable: moneda base, tipos de cambio, tolerancias.
motor_fiscal.py    Recálculo de subtotal, IVA, IEPS, retenciones y total.
complementos.py    Validación de REP y cadena de saldos entre parcialidades.
conciliacion.py    Cruce de tres vías con fórmulas exactas y evidencia numérica.
categorizacion.py  Reglas primero. Sin regla, va al fiscalista.
gates.py           Las 6 puertas encadenadas. Sin pasar, no avanza.
tabular.py         Lector de .xlsx y CSV, sin dependencias.
pdf.py             Texto y XML incrustado de un PDF.
documentos.py      PDF, Excel o CSV a factura, con procedencia y confianza.
muestras.py        Genera un .xlsx y un .pdf de ejemplo.
herramientas.py    Superficie que la IA puede llamar. Nada más.
agente.py          Bucle pregunta, herramienta, respuesta.
datos_demo.py      Seis facturas de ejemplo.
main.py            Demo completa.
pruebas.py         Pruebas de las reglas fiscales.
pruebas_conciliacion.py  Conciliación exacta, Setup y propiedades aleatorias.
```

## Dónde entra la IA (y dónde no)

Entra en `agente.py`, como **planificador**: convierte una pregunta en llamadas a `herramientas.py`.

`PlanificadorReglas` es un sustituto determinista. Cumple el mismo contrato que un modelo real, así que se reemplaza sin tocar el motor:

```python
class PlanificadorLLM:
    def __init__(self, cliente):  # cliente de OpenAI, Anthropic o local
        self.cliente = cliente

    def planificar(self, pregunta):
        return self.cliente.chat(
            messages=[{"role": "user", "content": pregunta}],
            tools=herramientas.catalogo(),   # mismo catálogo de este repo
        ).tool_calls
```

Lo que el modelo **nunca** recibe: la FIEL, credenciales, XML completos con datos personales, ni la posibilidad de escribir importes. Solo lee resultados ya calculados.

## Qué falta para el prototipo real

1. Parser de CFDI 4.0 real con validación contra el XSD.
2. Conector de descarga (PAC y SAT directo) con cola y reintentos.
3. Persistencia en PostgreSQL con `tenant_id` y RLS.
4. Bóveda para FIEL, CIAC y llaves del PAC.
5. Módulo de aprobación y envío de requerimientos.
6. Perfiles de salida, incluida la pre-póliza contable.

## Decisiones que el código ya toma por ti

- Tolerancia de un centavo en aritmética, cero en servicios.
- Un solo objeto `Hallazgo` con causante y acción, para que la remediación sea automática.
- Bloqueo y alerta separados: lo que impide deducir bloquea, lo que solo pide revisión alerta.
- El agente no tiene acceso a escritura. Propone, no ejecuta.
