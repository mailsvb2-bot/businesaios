ARG PYTHON_IMAGE=python:3.12.11-slim-bookworm
FROM ${PYTHON_IMAGE}
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="BusinesAIOS Visual Creative Gateway" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.source="https://github.com/mailsvb2-bot/businesaios"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VISUAL_GATEWAY_STATE_DIR=/var/lib/visual-gateway
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg \
      fonts-dejavu-core \
      fonts-lato \
      fonts-liberation2 \
      fonts-noto-core \
 && test -f /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf \
 && test -f /usr/share/fonts/truetype/lato/Lato-Bold.ttf \
 && test -f /usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf \
 && test -f /usr/share/fonts/truetype/liberation2/LiberationSerif-Bold.ttf \
 && test -f /usr/share/fonts/truetype/noto/NotoSans-Regular.ttf \
 && test -f /usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY gateways/visual_render/requirements.txt ./gateways/visual_render/requirements.txt
RUN pip install --no-cache-dir -r gateways/visual_render/requirements.txt
COPY gateways/visual_render ./gateways/visual_render
RUN useradd --system --uid 10001 --create-home gateway \
 && mkdir -p /var/lib/visual-gateway \
 && chown -R gateway:gateway /var/lib/visual-gateway /app
USER gateway
VOLUME ["/var/lib/visual-gateway"]
EXPOSE 8080
CMD ["python", "-m", "gateways.visual_render.server"]
