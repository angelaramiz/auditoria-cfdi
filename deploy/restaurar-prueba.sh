#!/usr/bin/env bash
# Prueba de restauración: descifra un respaldo, lo restaura en una base temporal
# y cuenta facturas y usuarios. No toca la base de producción.
#
#   export RESPALDO_CLAVE='la misma frase usada al respaldar'
#   ./deploy/restaurar-prueba.sh respaldos/auditoria-AAAAMMDD-HHMMSS.dump.enc
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

ARCHIVO="${1:?Uso: ./deploy/restaurar-prueba.sh <respaldo.dump.enc>}"
: "${RESPALDO_CLAVE:?Define RESPALDO_CLAVE (la misma con la que cifraste el respaldo).}"
BASE="auditoria_restauracion_$(date +%s)"

echo "Creando base temporal $BASE..."
docker compose exec -T db psql -U auditoria -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $BASE"

limpiar() {
  docker compose exec -T db psql -U auditoria -d postgres -c "DROP DATABASE IF EXISTS $BASE" >/dev/null 2>&1 || true
}
trap limpiar EXIT

echo "Descifrando y restaurando..."
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:RESPALDO_CLAVE -in "$ARCHIVO" \
  | docker compose exec -T db pg_restore -U auditoria -d "$BASE" --no-owner --exit-on-error

echo "Conteo en la base restaurada:"
docker compose exec -T db psql -U auditoria -d "$BASE" -c \
  "SELECT (SELECT count(*) FROM facturas) AS facturas, (SELECT count(*) FROM usuarios) AS usuarios, (SELECT count(*) FROM auditorias) AS auditorias, (SELECT count(*) FROM hallazgos) AS hallazgos;"
echo "Restauración de prueba verificada; la base temporal se elimina al salir."
