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
| Harness fiscal con evals | Hecho, 15/15 |
| Esquema PostgreSQL con RLS por empresa | Hecho, aislamiento verificado |
| Repositorio de datos | Parcial: empresas y facturas |
| Parser CFDI real | Pendiente |
| Conector SAT / PAC | Pendiente |
| Bóveda de secretos | Pendiente |
| Aprobación y envío de requerimientos | Pendiente |

## Empezar

```bash
cd engine
python main.py      # auditoría de un lote de ejemplo y demo del agente
python pruebas.py   # pruebas de las reglas fiscales
```

Sin dependencias externas. Python 3.10 o superior.

## Base de datos

PostgreSQL 17 en contenedor, con aislamiento por empresa a nivel de motor, no de aplicación.

```bash
# 1. secreto local (el archivo .env no se versiona)
echo "POSTGRES_PASSWORD=$(openssl rand -hex 20)" > .env   # o cualquier cadena larga

# 2. levantar la base
docker compose up -d db

# 3. dependencias del cliente
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 4. aplicar migraciones
$env:DATABASE_URL="postgresql://auditoria:TU_CLAVE@127.0.0.1:5433/auditoria"
python db/aplicar.py

# 5. verificar el aislamiento
python engine/pruebas_db.py
```

Dos decisiones que hacen que el aislamiento sea real:

- **`FORCE ROW LEVEL SECURITY`**: aplica también al dueño de la tabla.
- **Rol `rol_app` sin privilegios de superusuario**: un superusuario ignora RLS aunque esté forzado. El repositorio cambia a ese rol en cada sesión.

Sin empresa en la sesión, las consultas devuelven cero filas. Falla cerrado, no abierto.

## API

```bash
python engine/servidor.py     # escucha en el puerto 8080
```

| Método | Ruta | Para qué |
|---|---|---|
| GET | `/salud` | Estado del servicio, para el healthcheck |
| GET | `/lote` | Resumen de auditoría de todas las facturas |
| GET | `/excepciones` | Facturas que no pasaron, con el motivo |
| GET | `/herramientas` | Catálogo que puede llamar el agente |
| POST | `/auditar` | `{"uuid": "..."}` audita una factura |
| POST | `/agente` | `{"pregunta": "..."}` pregunta en lenguaje natural |

```bash
curl -s localhost:8080/salud
curl -s -X POST localhost:8080/auditar \
  -H "Content-Type: application/json" \
  -d "{\"uuid\":\"22222222-2222-2222-2222-222222222222\"}"
```

## Contenedor

La imagen es OCI estándar y el `Containerfile` no cambia según el runtime. Probado con Kiri y con Docker.

| Runtime | Instalación | Demonio | Nota |
|---|---|---|---|
| Kiri | MSI por usuario, sin administrador | Propio, en Rust | Lo que usa este equipo |
| Podman | Instalador pide administrador en Windows | Ninguno | Alternativa sin root |
| Docker Desktop | Requiere administrador | `dockerd` + containerd | Licencia de pago para empresas grandes |

### Kiri

```powershell
# una sola vez, desde github.com/libracoder/kiri/releases
msiexec /i Kiri-0.3.2-x86_64.msi /qn /norestart

# al terminar la instalación, apuntar docker a Kiri
kiri setup --use        # equivale a: docker context use kiri

# comprobar que docker ya no va a Docker Desktop
docker info --format "{{.Name}}"   # debe decir kiri
```

```bash
docker build -t auditoria-cfdi:0.1.0 -f Containerfile .
docker run -d --name auditoria-cfdi -p 8080:8080 \
  --read-only --tmpfs /tmp --cap-drop=all \
  --security-opt no-new-privileges \
  auditoria-cfdi:0.1.0
```

Para volver a Docker Desktop: `docker context use desktop-linux`.

En este equipo el contexto `kiri` queda como predeterminado y Docker Desktop está apagado. El servicio se levanta con `docker compose up -d` y no necesita nada más.

### Podman y Docker

```bash
podman build -t auditoria-cfdi:0.1.0 -f Containerfile .
docker compose up -d
```

En Windows, Podman necesita su máquina virtual una sola vez:

```powershell
podman machine init
podman machine start
```

La imagen corre como usuario sin privilegios, con sistema de archivos de solo lectura, sin capacidades y con healthcheck. Pesa cerca de 180 MB porque no lleva ninguna dependencia de terceros.


## Estructura

```
docs/
  plan-auditoria-facturas.md    Plan completo: arquitectura, fases, riesgos, costos
  harness-fiscal.md             Contrato del agente, política de error y evals
db/
  aplicar.py                    Aplica migraciones pendientes, una sola vez
  migraciones/                  Esquema, RLS, empresas y rol de aplicación
engine/
  dominio.py                    Modelo de datos. Decimal, nunca float
  motor_fiscal.py               Recálculo de subtotal, IVA, IEPS y total
  complementos.py               Validación de REP
  conciliacion.py               Cruce de tres vías
  categorizacion.py             Reglas contables
  gates.py                      Las 6 puertas encadenadas
  herramientas.py               Superficie que la IA puede llamar
  harness.py                    Contrato, observación, riesgo y recuperación
  repositorio.py                Acceso a datos con tenant y RLS
  agente.py                     Bucle y planificador
  datos_demo.py                 Seis facturas de ejemplo
  servidor.py                   API HTTP, solo librería estándar
  main.py                       Demo por consola
  pruebas.py                    Pruebas del motor
  evals.py                      Evals del harness
  pruebas_db.py                 Pruebas de aislamiento entre empresas
Containerfile                   Imagen OCI, compatible Podman y Docker
compose.yaml                    Motor y base de datos
```

## Documentación

El plan de proyecto, con fases, supuestos, riesgos y el modelo de aprobación y envío, está en [docs/plan-auditoria-facturas.md](docs/plan-auditoria-facturas.md).

## Siguiente paso

Probar el motor con facturas reales y anotar cada caso que lo rompa. Cada caso raro es una regla que falta.
