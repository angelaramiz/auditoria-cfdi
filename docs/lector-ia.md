# Lector con modelo de visión

Para las facturas que ningún parser puede leer: un PDF escaneado, una foto del
celular, la captura de pantalla que mandó el proveedor por WhatsApp.

## El orden no se negocia

```mermaid
flowchart TD
    A["Archivo que llega"] --> B{"¿Es XML?"}
    B -->|sí| C["Parser + XSD + timbre<br/>exacto, gratis"]
    B -->|no| D{"¿PDF con XML<br/>adjunto?"}
    D -->|sí| C
    D -->|no| E{"¿PDF con capa<br/>de texto?"}
    E -->|sí| F["Extractor determinista<br/>exacto, gratis"]
    E -->|no| G["Modelo de visión<br/>hipótesis, con costo"]
    G --> H{"¿La aritmética<br/>cierra?"}
    H -->|sí| I["Factura marcada<br/>procedencia ocr"]
    H -->|no| J["Bloqueo"]
```

Cuatro capas, de la más exacta a la menos. El modelo está al final porque cada
paso hacia abajo cambia una fuente verificable por una aproximación.

**Nunca se manda al modelo lo que ya se puede leer.** Hay pruebas que fallan si
el XML o un PDF con texto despiertan al modelo, porque eso sería pagar por
empeorar el dato.

## El XML no se toca, se busca

La pregunta natural es qué pasa con el XML de una factura escaneada. La
respuesta: ese XML existe en el SAT, y el OCR sirve para encontrarlo.

```mermaid
sequenceDiagram
    participant F as Foto de la factura
    participant L as Lector de visión
    participant P as PAC (solo lectura)
    participant M as Motor
    F->>L: imagen
    L->>L: lee el UUID
    L->>P: ¿tienes este UUID?
    P-->>M: XML timbrado
    M->>M: audita conceptos, impuestos, complementos
    Note over L,M: la lectura queda como copia descartada
```

Ese es el uso correcto: el modelo aporta la llave, el XML aporta la verdad. El
cargador ya sabe descartar la copia cuando el mismo UUID llega en XML, y si los
totales no coinciden lo reporta como bloqueo.

Mientras el conector del PAC no exista, el UUID leído sirve para buscarlo a mano
en el portal del proveedor o en la verificación de comprobantes del SAT.

## Los dos modelos

| Modelo | Recibe | Precio por millón | Costo por página |
|---|---|---|---|
| `gpt-6-luna` | PDF completo | $0.10 entrada / $0.50 salida | ~$0.0003 |
| `hy4-flash` | Imagen, audio, video | $0.07 entrada / $0.281 salida | ~$0.0002 |

Mil facturas escaneadas al mes cuestan menos de medio dólar. El costo no es el
argumento para ahorrarlos: el argumento es que un modelo generalista lee peor
que un parser exacto.

`hy4-flash` se usa sin razonamiento: para transcribir, pensar sólo agrega
latencia y ruido.

## Qué queda registrado

Cada lectura deja un hallazgo `DOC_LEIDO_POR_MODELO` con el modelo, los tokens
y el costo. Una factura leída así lleva:

- `procedencia = "ocr"` y `confianza` calculada como cualquier otra copia.
- `DOC_SIN_TIMBRE` siempre a la vista: no hay timbre, hay una lectura.
- `DOC_SIN_DESGLOSE`: se verificó la cabecera, no los conceptos.

Eso permite que el fiscalista vea de un golpe qué facturas no tienen respaldo
fiscal y cuáles sí.

## Las puertas que no dependen del modelo

1. **Aritmética de cabecera.** Subtotal menos descuento, más IVA e IEPS, menos
   retenciones tiene que dar el total. Si no cierra, `DOC_ARITMETICA_NO_CIERRA`
   y bloqueo. Un dígito mal leído casi siempre rompe esta cuenta.
2. **Estructura del UUID y del RFC.** Se validan con expresión regular y dígito
   verificador; un UUID inventado no pasa.
3. **Fecha futura.** Una fecha posterior a hoy es bloqueo, no alerta.
4. **Comparación contra el XML** cuando aparezca, con el total como prueba.

## Configuración

```bash
# la llave vive en el entorno, nunca en el repo
$env:OPENCODE_API_KEY = "..."

# sin la bandera, el sistema no manda nada a ningún proveedor
python engine/cfdi.py lote/ --tenant RFC
python engine/cfdi.py lote/ --ia --tenant RFC
```

El endpoint por omisión es `https://opencode.ai/inference/go/openai/v1`,
compatible con la API de chat de OpenAI. Se puede cambiar sin tocar código:

| Variable | Para qué |
|---|---|
| `OPENCODE_API_KEY` | Llave del proveedor. No hace falta si el endpoint es local |
| `OPENCODE_BASE_URL` | Endpoint compatible con OpenAI (p. ej. `http://127.0.0.1:11434/v1`) |
| `OPENCODE_MODELO_PDF` | Modelo para PDF escaneado |
| `OPENCODE_MODELO_IMAGEN` | Modelo para imágenes |

- **Destino local** (`localhost`, `127.0.0.1`, `::1`): no requiere llave, no
  manda cabecera de autorización y el documento no sale del equipo.
- **Destino externo**: debe ser `https`; en `http` el lector responde
  `IA_DESTINO_INSEGURO` sin enviar nada.
- Antes de correr con `--ia`, la consola avisa si el destino es local o externo.
- Detalle de manejo de datos en [confidencialidad.md](confidencialidad.md).

El módulo usa sólo la biblioteca estándar.

## Límites, dichos sin adornos

- **Un generalista no es un OCR especialista.** En pruebas públicas, un modelo
  generalista saca cerca de 65 donde un especialista de documento saca 80. Para
  dígitos, esa diferencia se paga.
- **No hay garantía con manuscritos ni con fotos torcidas.** Se leen, con
  confianza baja, y la aritmética decide.
- **El proveedor ve el documento.** Con datos fiscales de clientes eso obliga a
  revisar el aviso de privacidad y el contrato de encargado antes de encender
  la bandera en producción.
- **El formato del PDF se negocia.** Hay dos formas habituales de mandar un
  archivo a una API compatible; el lector prueba la primera y, si el proveedor
  la rechaza con 400, usa la segunda y recuerda cuál funcionó.
- **Sin llave no hay lectura**, pero tampoco hay caída: el documento se rechaza
  con `IA_SIN_LLAVE` y el resto del lote sigue.
