# Image used by every node container and by the load-generator container.
# The research code itself is NOT copied in: it is mounted read-only at /app,
# so the exact code version of each run is the git commit recorded by the runner.
FROM python:3.12-slim

# cryptography: Ed25519 signatures. iproute2: provides `tc netem`, used only
# in fault experiments to add network delay/loss inside a container.
RUN pip install --no-cache-dir cryptography==45.0.4 \
 && apt-get update \
 && apt-get install -y --no-install-recommends iproute2 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
