#!/usr/bin/env bash
# Respaldo nocturno cifrado: base de datos + archivos por empresa.
#
#   export RESPALDO_CLAVE='frase larga y única para cifrar respaldos'
#   ./deploy/respaldo.sh
#
# Usa AES-256-CBC con PBKDF2 (200k iteraciones). Guarda en ./respaldos por
# omisión y conserva 30 días. Programar con cron/systemd o Task Scheduler.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

: "${RESPALDO_CLAVE:?Define RESPALDO_CLAVE antes de respaldar (frase larga; no la guardes en el repositorio).}"
DIR="${RESPALDOS_DIR:-./respaldos}"
mkdir -p "$DIR"
chmod 700 "$DIR" 2>/dev/null || true
FECHA="$(date +%Y%m%d-%H%M%S)"
DB="$DIR/auditoria-$FECHA.dump.enc"
ARCH="$DIR/archivos-$FECHA.tar.gz.enc"

echo "Respaldando base de datos..."
docker compose exec -T db pg_dump -U auditoria -d auditoria --format=custom --no-owner \
  | openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 -pass env:RESPALDO_CLAVE -out "$DB"

echo "Respaldando archivos por empresa..."
docker compose exec -T api tar -czf - -C /datos archivos \
  | openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 -pass env:RESPALDO_CLAVE -out "$ARCH"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$DB" "$ARCH" > "$DIR/auditoria-$FECHA.sha256"
fi

# Retención de 30 días.
find "$DIR" -maxdepth 1 -type f -name '*.enc' -mtime +30 -delete 2>/dev/null || true
find "$DIR" -maxdepth 1 -type f -name '*.sha256' -mtime +30 -delete 2>/dev/null || true

echo "Listo:"
echo "  $DB"
echo "  $ARCH"
echo "Prueba la restauración con: ./deploy/restaurar-prueba.sh \"$DB\""
