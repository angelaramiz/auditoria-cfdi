# Confidencialidad en el sistema actual (Python)

Guía corta para trabajar con empresas bajo acuerdo de confidencialidad sin
cambiar de lenguaje ni de motor. Separar tres preguntas: qué datos hay, a
dónde pueden viajar y quién puede verlos.

## 1. Qué datos existen y dónde viven

| Dato | Dónde está hoy | Sale del equipo |
|---|---|---|
| XML del CFDI | Carpeta o ZIP que se revisa; PostgreSQL si se guarda | No |
| PDF con XML adjunto | Se extrae el XML y se audita | No |
| PDF con texto | Se lee localmente (cabecera) | No |
| PDF escaneado o foto | Se manda al modelo de visión **solo con `--ia`** | Sí, salvo endpoint local |
| Contraseñas del SAT, PAC o API | Variables de entorno o archivo `.env` ignorado por git | No |
| Resultados y hallazgos | Consola, JSON o PostgreSQL | No |

## 2. Qué sale a un proveedor externo

- **Nada**, mientras no se use `--ia`. Sin esa bandera una imagen se rechaza
  como no leída y un PDF escaneado queda pendiente de XML.
- Con `--ia` y el endpoint por omisión (`opencode.ai`), **el documento completo**
  (PDF o imagen en base64) viaja al proveedor de visión. No es solo la cabecera.
- La consola avisa antes de empezar: `AVISO IA EXTERNA` con el destino. Si el
  endpoint es local, dice `IA LOCAL`.
- Cada lectura deja un hallazgo `DOC_LEIDO_POR_MODELO` con modelo, tokens,
  costo y **destino**, para que quede rastro de a dónde se envió.

Para un cliente con confidencialidad estricta, la opción es **modelo local**:
un servidor compatible con la API de chat de OpenAI (Ollama, vLLM, etc.) que
corra en la misma máquina o en la red del cliente. El lector ya lo permite sin
tocar código:

```bash
# Endpoint local: no requiere llave y no sale a internet
$env:OPENCODE_BASE_URL = "http://127.0.0.1:11434/v1"
$env:OPENCODE_MODELO_PDF = "nombre-del-modelo-de-vision"
$env:OPENCODE_MODELO_IMAGEN = "nombre-del-modelo-de-vision"

python engine/cfdi.py lote/ --ia --tenant RFC
```

Reglas que ya aplica el lector:

- Solo acepta `http` en `localhost`, `127.0.0.1` o `::1`; un destino externo
  debe ser `https`, si no devuelve `IA_DESTINO_INSEGURO` sin mandar nada.
- Archivos de más de 20 MB no se envían.
- Lo que un parser puede leer (XML, PDF con XML o PDF con texto) nunca despierta
  al modelo, aunque `--ia` esté activo.

## 3. Aislamiento entre empresas

- PostgreSQL tiene Row Level Security activado y forzado en facturas, conceptos,
  complementos, auditorías, hallazgos e importaciones.
- La política falla cerrada: sin empresa en la sesión no devuelve filas.
- Las pruebas de aislamiento están en `engine/pruebas_ingesta.py` (requieren el
  PostgreSQL local).

## 4. Secretos

- `.gitignore` excluye `.env`, `.env.*`, `*.key`, `*.cer`, `*.pem`, `secrets/` y
  `vault/`. Ninguno está versionado.
- La llave del modelo se lee de `OPENCODE_API_KEY`; no se imprime ni se guarda.
- El archivo `.env` existe solo en la máquina de trabajo y no se sube.

## 5. Lo que todavía falta para un cliente con confidencialidad estricta

1. **OCR o modelo local instalado y probado** con facturas escaneadas reales.
   El interruptor ya existe; falta correr un modelo y medir su precisión.
2. **Bóveda de secretos** para contraseñas del SAT y del PAC (diseño en la
   sección 12 del plan). Hoy viven en variables de entorno.
3. **Cifrado en reposo** de la base y de los respaldos con llave por cliente.
4. **Bitácora de accesos** exportable por cliente (quién vio qué factura).
5. **Instancia o espacio dedicado por cliente** cuando el contrato lo exija.
