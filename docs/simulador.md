# Simulador de auditoría

Un auditor que nunca se equivoca no existe; uno que no se puede medir tampoco
sirve. El simulador arma 25 facturas de prueba con la respuesta correcta
escrita a mano y compara lo que hace el motor contra ella.

```bash
cd engine
python simulador.py
python simulador.py --json simulacion.json
python pruebas_simulador.py
```

## Qué mide

| Grupo | Casos | Qué se espera |
|---|---|---|
| Controles | 4 | Factura LISTA y con cero hallazgos |
| Integridad | 5 | UUID, RFC, fecha futura, total en cero |
| Vigencia | 1 | Cancelada ante el SAT |
| Cuadre fiscal | 6 | IVA, tasa, total, conceptos, moneda, descuento |
| Conciliación | 5 | OC ausente, sin aprobar, diferencia, sobrepago, PUE sin pago |
| Complementos | 3 | Saldo insoluto, REP sobre PUE, monto total |
| Contable | 1 | Sin regla de categorización |

La verdad esperada se escribió a mano caso por caso. No se calcula con el
mismo código que se prueba: si se calculara así, todo pasaría siempre y el
tablero no valdría nada.

## Cómo se califica

Un caso pasa cuando se cumplen las tres cosas:

1. El estado es el esperado: `LISTO` o `EXCEPCION`.
2. Los hallazgos son exactamente los esperados. Ni uno de menos (falso
   negativo) ni uno de más (falso positivo).
3. Cada hallazgo produjo un aviso, dirigido a su causante y con texto.

Un control que salga con un bloqueo inventado reprueba. Un defecto que el
auditor deje pasar reprueba. Un hallazgo de más también reprueba, aunque el
estado sea el correcto.

## Los responsables

Cada hallazgo se convierte en un aviso para quien puede resolverlo:

| Causante | Responsable | Ejemplo de aviso |
|---|---|---|
| `proveedor` | Proveedor, emisor de la factura | IVA no cuadra: pedir sustitución |
| `interno` | Compras y tesorería | Pago que excede la factura: revisar duplicado |
| `fiscalista` | Fiscalista | Gasto sin regla contable: clasificar a mano |

En el simulador los responsables son bandejas de salida. Cada aviso lleva el
caso, el UUID, el código del hallazgo, la gravedad, el dato esperado, el
encontrado y la acción. La verificación comprueba que llegue uno solo por
hallazgo, al causante correcto y con texto completo.

Para conectarlo a agentes reales de OpenBot, la estructura ya está: un aviso
por hallazgo, agrupable por responsable.

## Lo que el simulador ya encontró

En la primera corrida, una factura sin conceptos hacía que el auditor
reclamara además "sin regla contable" y "sin cuenta asignada". Eran dos
avisos de ruido encima del bloqueo real, y le mandaban al fiscalista una
tarea que no podía resolver.

Se corrigió en la puerta: sin conceptos no se clasifica. El simulador
encontró lo que las pruebas unitarias no veían, que es exactamente para lo
que sirve.

## Cómo agregar un caso

1. Arma la factura con `_factura` y su contexto con `_contexto`.
2. Escribe en `esperados` la lista exacta de códigos que debe producir.
3. Si el caso es un defecto, espera `EXCEPCION`; si es control, `LISTO`.
4. Corre `python simulador.py`. Si sale "sobró" o "no detectó", decide si el
   error es de la expectativa o del auditor. Las dos respuestas son útiles.

## Pruebas del propio simulador

`pruebas_simulador.py` comprueba que el tablero pasa, que los avisos llegan
bien y, sobre todo, que el tablero **puede reprobar**: un auditor ciego y uno
que inventa hallazgos salen con veredicto `FALLA`.
