# syntax=docker/dockerfile:1
#
# AUX reference processor. Standard library only, unprivileged, no network needs
# beyond answering the gateway.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="meshhessen-aux-processor-example"
RUN useradd --system --uid 10002 --no-create-home --shell /usr/sbin/nologin processor
COPY processor.py /app/processor.py
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PROCESSOR_PORT=8080 PROCESSOR_METHOD=extractive_rules
USER 10002
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"]
ENTRYPOINT ["python", "/app/processor.py"]
