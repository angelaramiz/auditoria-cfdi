# Imagen única del backend: API + worker + migraciones al arranque.
# Construye igual con Docker y Podman:
#   docker build -t auditoria-cfdi:0.2.0 -f Containerfile .
#   docker run --rm -p 8080:8080 --env-file .env auditoria-cfdi:0.2.0 api
#   docker run --rm --env-file .env auditoria-cfdi:0.2.0 worker
#
# Usa python:3.12-slim + ruedas precompiladas de cryptography/lxml/psycopg.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/engine \
    PORT=8080 \
    AUDITORIA_ARCHIVOS=/datos/archivos

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY engine/ /app/engine/
COPY db/ /app/db/

# Los XSD oficiales del SAT no viven en el repositorio: se descargan y verifican
# por su SHA-256 durante la construcción, para que la imagen los lleve dentro.
RUN python /app/engine/esquemas.py

# Usuario sin privilegios; el volumen de archivos debe ser escribible por él.
RUN groupadd --system app \
 && useradd --system --gid app --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /datos/archivos \
 && chown -R app:app /app /datos

USER app

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=4s --start-period=20s --retries=3 \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/salud', timeout=3).status==200 else 1)"

ENTRYPOINT ["python", "/app/engine/arranque.py"]
CMD ["api"]
