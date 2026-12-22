# syntax=docker/dockerfile:1
#
# DAB+ decoder: welle-cli (headless welle.io) built from a pinned commit.
#
# The gateway decodes all ASA/EWS signalling itself from the /fic stream, so an
# unmodified upstream welle-cli is sufficient. To additionally get Journaline
# objects, build the WarnBridge fork instead (it adds /journaline.json):
#   WELLE_REPO=https://github.com/TogeriX-hub/dab-warnings-meshcore.git
#   WELLE_COMMIT=<commit>  WELLE_SUBDIR=welle.io
# See docs/phase0-machbarkeit.md for the assessment and docs/lizenzen.md for the
# obligations when distributing the resulting image (GPL-2.0-or-later).

ARG DEBIAN_IMAGE=debian:bookworm-slim

# ---------------------------------------------------------------- build
FROM ${DEBIAN_IMAGE} AS build
ARG WELLE_REPO=https://github.com/AlbrechtL/welle.io.git
ARG WELLE_COMMIT=13563f4c022ed515ef0587927ca7d89d77ab5ca2
ARG WELLE_SUBDIR=.
# Optional: a different librtlsdr, e.g. the RTL-SDR Blog driver needed by V4 sticks
# (R828D tuner). Leave empty to use the Debian package.
ARG RTLSDR_REPO=
ARG RTLSDR_COMMIT=

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates git build-essential cmake pkg-config xxd \
        libfaad-dev libmpg123-dev libfftw3-dev libmp3lame-dev libusb-1.0-0-dev librtlsdr-dev \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/rtlsdr && if [ -n "$RTLSDR_REPO" ]; then \
        test -n "$RTLSDR_COMMIT" || { echo "RTLSDR_COMMIT must be pinned"; exit 1; } ; \
        git init -q /src/rtlsdr && cd /src/rtlsdr && git remote add origin "$RTLSDR_REPO" \
        && git fetch -q --depth 1 origin "$RTLSDR_COMMIT" && git checkout -q FETCH_HEAD \
        && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/opt/rtlsdr \
                 -DINSTALL_UDEV_RULES=OFF -DDETACH_KERNEL_DRIVER=ON \
        && cmake --build build -j"$(nproc)" && cmake --install build ; \
    fi

RUN git init -q /src/welle && cd /src/welle && git remote add origin "$WELLE_REPO" \
    && git fetch -q --depth 1 origin "$WELLE_COMMIT" && git checkout -q FETCH_HEAD \
    && git rev-parse HEAD > /opt/welle.commit
RUN cd "/src/welle/$WELLE_SUBDIR" \
    && cmake -S . -B build -Wno-dev -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/opt/welle \
             -DCMAKE_PREFIX_PATH=/opt/rtlsdr \
             -DGIT_DESCRIBE="pinned-$(cut -c1-12 /opt/welle.commit)" \
             -DBUILD_WELLE_IO=OFF -DBUILD_WELLE_CLI=ON -DRTLSDR=ON -DAIRSPY=OFF -DSOAPYSDR=OFF -DV4L2_SDR=OFF \
    && cmake --build build -j"$(nproc)" --target welle-cli \
    && install -D -m 0755 build/welle-cli /opt/welle/bin/welle-cli \
    && install -D -m 0644 COPYING /opt/welle/share/COPYING \
    && cp /opt/welle.commit /opt/welle/share/commit

# ---------------------------------------------------------------- runtime
FROM ${DEBIAN_IMAGE}
ARG WELLE_REPO=https://github.com/AlbrechtL/welle.io.git
ARG WELLE_COMMIT=13563f4c022ed515ef0587927ca7d89d77ab5ca2
LABEL org.opencontainers.image.title="meshhessen-dab-decoder" \
      org.opencontainers.image.description="welle-cli with supervisor for the MeshHessen DAB+ Warning Gateway" \
      org.opencontainers.image.licenses="GPL-2.0-or-later" \
      org.opencontainers.image.source="${WELLE_REPO}" \
      org.opencontainers.image.revision="${WELLE_COMMIT}"

RUN apt-get update && apt-get install -y --no-install-recommends \
        libfaad2 libmpg123-0 libfftw3-single3 libmp3lame0 libusb-1.0-0 librtlsdr0 rtl-sdr python3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10003 --no-create-home --shell /usr/sbin/nologin decoder

COPY --from=build /opt/welle /opt/welle
COPY --from=build /opt/rtlsdr /opt/rtlsdr
COPY supervisor.py /opt/decoder/supervisor.py

# A self-built librtlsdr (if any) takes precedence over the packaged one.
ENV LD_LIBRARY_PATH=/opt/rtlsdr/lib \
    PATH=/opt/rtlsdr/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    DECODER_PORT=7979 \
    DECODER_CHANNEL=5C \
    DECODER_GAIN=auto \
    PYTHONUNBUFFERED=1

USER 10003
EXPOSE 7979
# Process level only. Whether data actually flows is watched by the gateway
# (FIC stream) and by the supervisor (web interface), which restart the receiver.
HEALTHCHECK --interval=30s --timeout=8s --start-period=60s --retries=3 \
    CMD ["python3", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7979/mux.json', timeout=6).status == 200 else 1)"]
ENTRYPOINT ["python3", "/opt/decoder/supervisor.py"]
