FROM python:3.10-slim

ENV DEBIAN_FRONTEND=noninteractive

ARG UBOL_VERSION=2026.1228.1533
ARG SPONSORBLOCK_VERSION=6.1.7

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    xvfb \
    ffmpeg \
    fonts-liberation \
    fonts-dejavu-core \
    fonts-noto-color-emoji \
    ca-certificates \
    curl \
    unzip \
    dbus \
    procps \
    && rm -rf /var/lib/apt/lists/*

# Pre-install official Manifest V3 extensions (uBlock Origin Lite + SponsorBlock)
RUN mkdir -p /opt/extensions/ubol /opt/extensions/sponsorblock \
    && curl -fsSL "https://github.com/uBlockOrigin/uBOL-home/releases/download/${UBOL_VERSION}/uBOLite_${UBOL_VERSION}.chromium.zip" -o /tmp/ubol.zip \
    && unzip -q /tmp/ubol.zip -d /opt/extensions/ubol \
    && rm -f /tmp/ubol.zip \
    && curl -fsSL "https://github.com/ajayyy/SponsorBlock/releases/download/${SPONSORBLOCK_VERSION}/ChromeExtension.zip" -o /tmp/sb.zip \
    && unzip -q /tmp/sb.zip -d /opt/extensions/sponsorblock \
    && rm -f /tmp/sb.zip

RUN pip install --no-cache-dir aiohttp==3.10.11

WORKDIR /app
COPY entrypoint.sh /app/entrypoint.sh
COPY server.py /app/server.py
COPY apps.default.json /app/apps.default.json
COPY web /app/web

RUN chmod +x /app/entrypoint.sh && mkdir -p /data/chrome-profile

EXPOSE 8690

ENTRYPOINT ["/app/entrypoint.sh"]
