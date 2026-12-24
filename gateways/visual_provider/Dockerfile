FROM python:3.12-slim

ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="BusinesAIOS Visual Provider Gateway" \
      org.opencontainers.image.description="Provider-neutral visual generation adapter boundary for BusinesAIOS" \
      org.opencontainers.image.revision="$VCS_REF" \
      org.opencontainers.image.source="https://github.com/mailsvb2-bot/businesaios"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VISUAL_GATEWAY_HOST=0.0.0.0 \
    VISUAL_GATEWAY_PORT=8097

WORKDIR /app
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg openssl \
 && rm -rf /var/lib/apt/lists/*
COPY gateways/visual_provider/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY gateways/visual_provider /app/gateways/visual_provider

CMD ["python", "-m", "gateways.visual_provider.run"]
