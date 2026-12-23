# Conjunto de referencia fiscal (borrador interno)

Esta carpeta guarda el borrador del conjunto sintético v1 para medir la
exactitud del resultado fiscal de `auditoria-cfdi`. **No es un conjunto
validado por un fiscalista, no usa CFDI reales ni de clientes y no certifica
la exactitud del resultado.** El inventario de reglas, códigos y huecos está en
[`docs/referencia-fiscal.md`](../../docs/referencia-fiscal.md).

## Archivos

- `manifiesto_v0.json` (versión `0.4-borrador-interno`): los 47 casos
  sintéticos del tablero base (43 originales y los 4 de IVA S-044 a S-047: 1A,
  1B, 1C y 4, con nota de criterio pendiente del fiscalista), cada uno con
  `fundamento`, más 11 huecos declarados como `no_cubiertos` (`iva_tasa_cero`
  se retira porque 1A ya cubre tasa 0 %), notas para fiscalista y
  `semilla_base: 0`. Es solo para el tablero base: las semillas 7, 19 y 42 no
  se evalúan con este manifiesto.
- `iva_libro_escenarios_v0.json` (versión `0.1-borrador-interno`): escenarios
  sintéticos del Libro de IVA con facturas, conceptos, REP y esperados por mes
  (causado, acreditable, bases, pendiente y pendiente de causar). Activos:
  `LIBRO-2A`, `LIBRO-2B` (caso 2, PPD recibida) y `LIBRO-NC-PPD3` (norma
  clara); los demás (caso 3, PPD emitidas y NC-PPD1/2/4) quedan inactivos
  hasta el fiscalista o un cambio de cálculo.
- `../referencia_eval.py`: calificador de FP/FN por caso, regla y puerta.
- `../iva_libro_eval.py`: evaluador aparte de los escenarios del libro contra
  una base local de prueba (transacción revertida), con invariantes de suma y
  no negatividad; no toca el cálculo del libro ni el calificador por factura.
- `../pruebas_referencia_eval.py` y `../pruebas_iva_libro_eval.py`: pruebas
  del calificador y del evaluador de escenarios.

## Agregar un caso

1. Preferir datos sintéticos propios o anonimizados con autorización explícita
   de Angel. Nunca datos de clientes sin permiso.
2. Agregar el caso con `id`, `origen`, `categoria`, `descripcion`,
   `resultado_id`, `fundamento` (ley, artículo o guía) y `esperado` (`estado`,
   `hallazgos` con `codigo`, `gravedad` y `causante`, y `evidencia` opcional
   con cifras exactas). Si requiere revisión especial, agregar
   `nota_fiscalista`, `limites` o `naturaleza`, y el punto en
   `revision_fiscalista`.
3. El esperado lo valida un fiscalista (nombre/rol, fecha y criterio) antes de
   quitar la etiqueta de borrador interno.
4. Correr el simulador y el calificador:

```bash
cd engine
python simulador.py --json /tmp/simulacion.json
python referencia_eval.py --manifiesto referencia/manifiesto_v0.json \
  --resultados /tmp/simulacion.json
python pruebas_referencia_eval.py
python iva_libro_eval.py --escenarios referencia/iva_libro_escenarios_v0.json
python pruebas_iva_libro_eval.py
```

Un hallazgo esperado que no aparece es un falso negativo (FN). Un hallazgo que
aparece y no se esperaba es un falso positivo (FP). Los huecos de
`no_cubiertos` no se cuentan como acierto ni como FN, pero se listan siempre
en el resultado (JSON con `tema` y `motivo`, y texto del calificador).

**47/47 con 0 FP y 0 FN es base de regresión, no exactitud fiscal:** los casos
salen del mismo simulador y los esperados los escribió el proyecto. El
calificador lo repite en cada reporte para que nadie lo lea como validación
fiscal; falta un fiscalista y CFDI reales autorizados.

El calificador **falla cerrado**: manifiesto vacío, ids o `resultado_id`
repetidos, falta de alguno de los 47 casos del tablero, un caso excluido (no hay
exclusiones aprobadas), `cobertura: "no_cubierto"` dentro de un caso, huella
de esperados distinta de la aprobada, hallazgos observados duplicados o sin
`codigo`, resultados duplicados o extra, hallazgo esperado sin gravedad o
causante, evidencia o metadatos distintos, y `no_cubiertos` ausente o con
temas distintos de la lista fija de 11 dejan `cumple_criterio_interno` en
falso, reportan el error y devuelven código distinto de 0. La huella cubre
también el `fundamento` de cada caso y el `motivo` de cada no cubierto. Los 11
no cubiertos se listan siempre en JSON y texto.

`scripts/verificar.py` corre además el simulador base y este calificador como
paso explícito `referencia_fiscal`, y los escenarios del libro como paso
aparte `libro_iva_escenarios`; con `--solo referencia_fiscal` o `--solo
libro_iva_escenarios` corre el paso correspondiente y falla si falla. Un filtro
que no selecciona ningún paso o de solo espacios sale con código distinto de
cero.

El plan de los casos de IVA 1 a 6 y el anexo de PPD emitidas y notas de
crédito están en [`docs/referencia-iva-plan.md`](../../docs/referencia-iva-plan.md):
los casos de norma clara ya están activos como regresión y el cálculo del
motor y del libro sigue sin cambios.
