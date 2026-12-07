ARG PYTHON_BASE_IMAGE=python:3.12-slim
ARG RUST_BASE_IMAGE=rust:1.75.0-bookworm
FROM ${RUST_BASE_IMAGE} AS uiii-build
WORKDIR /build
COPY uiii-core/ ./uiii-core/
RUN cargo test --manifest-path uiii-core/Cargo.toml --locked --offline \
    && cargo build --manifest-path uiii-core/Cargo.toml --release --locked --offline

FROM ${PYTHON_BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    APP_PROFILE=api \
    API_HOST=0.0.0.0 \
    API_PORT=8000 \
    HEALTH_HOST=0.0.0.0 \
    TELEGRAM_HEALTH_PORT=8088 \
    EVOLUTION_HEALTH_PORT=8087 \
    BAIOS_REQUIRE_TRANSITIVE_DEPENDENCY_LOCK=1

WORKDIR /app

COPY requirements.release.lock.txt ./
RUN python -m pip install --upgrade pip \
    && pip install --require-hashes -r requirements.release.lock.txt

COPY . .
COPY --from=uiii-build /build/uiii-core/target/release/libuiii_core.so /opt/businesaios/lib/libuiii_core.so
ENV BAIOS_UIII_ANALYTICS_LIBRARY=/opt/businesaios/lib/libuiii_core.so
RUN python -c "from interfaces.uiii.native_analytics import diagnostics; assert diagnostics()['status'] == 'native_verified'"

EXPOSE 8000 8087 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python docker/healthcheck.py

CMD ["python", "docker/run_profile.py"]
