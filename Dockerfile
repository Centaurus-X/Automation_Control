# Automation Frontend Control (AFC) V0.001 - container image
# Build:  docker build -t afc:0.0.1 .
# Run:    docker run --rm -p 8080:8080 -p 8081:8081 afc:0.0.1
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AFC_AFC__DATA_DIR=/data

RUN useradd --system --uid 10001 --create-home afc \
 && mkdir -p /app /data \
 && chown -R afc:afc /app /data

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=afc:afc afc.py /app/afc.py
COPY --chown=afc:afc src /app/src
COPY --chown=afc:afc cfg /app/cfg
COPY --chown=afc:afc tools /app/tools

USER afc
EXPOSE 8080 8081
VOLUME ["/data"]
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health/ready', timeout=2).status == 200 else 1)"

ENTRYPOINT ["python", "afc.py"]
CMD ["--config", "cfg/afc_config.yaml"]
