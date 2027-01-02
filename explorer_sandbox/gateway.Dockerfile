# The gateway: the sandbox's only way out. Standard library only.
FROM python:3.12-slim-bookworm
COPY explorer_sandbox/certs/ /usr/local/share/ca-certificates/
RUN update-ca-certificates && useradd --system gateway
WORKDIR /app
COPY backend/core/__init__.py backend/core/guard.py backend/core/gateway.py core/
ENV PYTHONUNBUFFERED=1 GATEWAY_HOST=0.0.0.0 SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
USER gateway
CMD ["python", "-m", "core.gateway"]
