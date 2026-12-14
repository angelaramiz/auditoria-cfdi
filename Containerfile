# Imagen del motor de auditoría de CFDI.
# Construye igual con Podman y con Docker:
#   podman build -t auditoria-cfdi:0.1.0 -f Containerfile .
#   docker build -t auditoria-cfdi:0.1.0 -f Containerfile .

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# Sin dependencias externas: solo la librería estándar.
COPY engine/ /app/engine/

# Usuario sin privilegios y sin shell.
RUN groupadd --system app \
 && useradd --system --gid app --no-create-home --shell /usr/sbin/nologin app \
 && chown -R app:app /app

USER app
WORKDIR /app/engine

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/salud', timeout=2).status==200 else 1)"

ENTRYPOINT ["python", "servidor.py"]
