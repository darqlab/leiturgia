FROM python:3.11-slim

WORKDIR /app

# ffmpeg: yt-dlp needs it to merge separate video/audio streams.
# Own layer so a later apt-get autoremove can never touch it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# deno: yt-dlp needs a JS runtime (deno >= 2.3.0) to solve YouTube challenges.
# Pinned version and per-arch pinned sha256; the build fails on any mismatch.
ARG DENO_VERSION=2.9.8
ARG DENO_SHA256_AMD64=e890975bc2549807bbcc0b584ffafda72cc7c93349dd99c80483dd784f6c4609
ARG DENO_SHA256_ARM64=d49596c20b9788cf8f5d8ddf644103d4bde56ed239753f0bdb92ba9361d51905
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl unzip; \
    case "$(dpkg --print-architecture)" in \
      amd64) TARGET=x86_64-unknown-linux-gnu;  EXPECTED="${DENO_SHA256_AMD64}" ;; \
      arm64) TARGET=aarch64-unknown-linux-gnu; EXPECTED="${DENO_SHA256_ARM64}" ;; \
      *) echo "unsupported architecture: $(dpkg --print-architecture)" >&2; exit 1 ;; \
    esac; \
    BASE="https://github.com/denoland/deno/releases/download/v${DENO_VERSION}"; \
    cd "$(mktemp -d)"; \
    curl -fsSL -O "${BASE}/deno-${TARGET}.zip"; \
    curl -fsSL -O "${BASE}/deno-${TARGET}.zip.sha256sum"; \
    echo "${EXPECTED}  deno-${TARGET}.zip" | sha256sum -c -; \
    [ "$(cut -d' ' -f1 "deno-${TARGET}.zip.sha256sum")" = "${EXPECTED}" ]; \
    unzip -q "deno-${TARGET}.zip" deno; \
    install -m 755 deno /usr/local/bin/deno; \
    cd /; \
    apt-get purge -y --auto-remove curl unzip; \
    rm -rf /var/lib/apt/lists/*

# Install dependencies first for layer caching
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --quiet --upgrade 'yt-dlp[default]'

# Copy application source (see .dockerignore for exclusions)
COPY . /app

EXPOSE 5000

CMD ["python", "app.py"]
