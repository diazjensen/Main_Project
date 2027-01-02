# The sandbox: browser-use and Chromium, without keys and without access to anything else.
FROM ghcr.io/astral-sh/uv:0.11 AS uv

FROM mcr.microsoft.com/playwright/python:v1.63.0-noble
COPY --from=uv /uv /usr/local/bin/uv
# Extra certificates, if the network needs them. See certs/README.md.
COPY explorer_sandbox/certs/ /usr/local/share/ca-certificates/
RUN update-ca-certificates
WORKDIR /app
COPY explorer_sandbox/pyproject.toml explorer_sandbox/uv.lock ./
RUN SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt uv sync --locked --no-dev --no-cache --compile-bytecode
COPY explorer_sandbox/explore.py explorer_sandbox/serve.py explorer_sandbox/chromium.sh ./
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    ANONYMIZED_TELEMETRY=false \
    BROWSER_USE_AUTO_LOGIN=false \
    BROWSER_PATH=/app/chromium.sh \
    SANDBOX_HOST=0.0.0.0
USER pwuser
CMD ["python", "serve.py"]
