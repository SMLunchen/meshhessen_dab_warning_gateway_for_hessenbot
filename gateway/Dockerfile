# syntax=docker/dockerfile:1
#
# Gateway core: state machine, storage, outbox, API and web interface.
# Build context is the repository root (the contracts are part of the image):
#   docker build -f gateway/Dockerfile -t meshhessen/dab-gateway .

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY gateway/requirements.txt /tmp/requirements.txt
# Hash-locked wheels only: nothing is compiled and nothing unpinned gets in.
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --only-binary=:all: -r /tmp/requirements.txt

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="meshhessen-dab-gateway" \
      org.opencontainers.image.description="MeshHessen DAB+ Warning Gateway core"
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin dabgw \
    && mkdir -p /data /config /control && chown 10001:10001 /data /control
COPY --from=build /opt/venv /opt/venv
COPY gateway/dabgw /app/dabgw
COPY contracts /app/contracts
ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DABGW_DATA_DIR=/data \
    DABGW_CONTRACTS_DIR=/app/contracts \
    DABGW_CONFIG=/config/gateway.toml
USER 10001
WORKDIR /app
EXPOSE 8080
VOLUME ["/data"]
# Healthy means: the processing loop is running and the database is intact - not merely
# "the port answers". Reception state is reported in the body, it does not fail the check.
HEALTHCHECK --interval=30s --timeout=6s --start-period=40s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"]
ENTRYPOINT ["python", "-m", "dabgw"]
