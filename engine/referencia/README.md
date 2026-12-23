# Conjunto de referencia fiscal (borrador interno)

Esta carpeta guarda el borrador del conjunto sintético v1 para medir la
exactitud del resultado fiscal de `auditoria-cfdi`. **No es un conjunto
validado por un fiscalista, no usa CFDI reales ni de clientes y no certifica
la exactitud del resultado.** El inventario de reglas, códigos y huecos está en
[`docs/referencia-fiscal.md`](../../docs/referencia-fiscal.md).

## Archivos

- `manifiesto_v0.json`: 17 casos sintéticos de muestra (controles, integridad,
  vigencia, fiscal, conciliación, complementos, categorización y moneda) más
  12 huecos declarados como `no_cubiertos`.
- `../referencia_eval.py`: calificador de FP/FN por caso, regla y puerta.
- `../pruebas_referencia_eval.py`: pruebas del calificador.

## Agregar un caso

1. Preferir datos sintéticos propios o anonimizados con autorización explícita
   de Angel. Nunca datos de clientes sin permiso.
2. Agregar el caso con `id`, `origen`, `categoria`, `descripcion`,
   `resultado_id` y `esperado` (`estado`, `hallazgos` con `codigo`, `gravedad`
   y `causante`, y `evidencia` opcional con cifras exactas).
3. El esperado lo valida un fiscalista (nombre/rol, fecha y criterio) antes de
   quitar la etiqueta de borrador interno.
4. Correr el simulador y el calificador:

```bash
cd engine
python simulador.py --json /tmp/simulacion.json
python referencia_eval.py --manifiesto referencia/manifiesto_v0.json \
  --resultados /tmp/simulacion.json
python pruebas_referencia_eval.py
```

Un hallazgo esperado que no aparece es un falso negativo (FN). Un hallazgo que
aparece y no se esperaba es un falso positivo (FP). Los huecos de
`no_cubiertos` no se cuentan como acierto ni como FN, pero se listan siempre
en el resultado (JSON con `tema` y `motivo`, y texto del calificador).

**17/17 con 0 FP y 0 FN es base de regresión, no exactitud fiscal:** los casos
salen del mismo simulador y los esperados los escribió el proyecto. El
calificador lo repite en cada reporte para que nadie lo lea como validación
fiscal; falta un fiscalista y CFDI reales autorizados.
