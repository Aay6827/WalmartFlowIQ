# One image for all eight services; compose picks the service with `command`.
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=100 \
    PIP_RETRIES=10
RUN useradd --uid 10001 --create-home app \
 && mkdir -p /app /data /models \
 && chown app:app /data /models
WORKDIR /app
COPY libs ./libs
COPY services ./services
# Editable installs, in one pip call so local packages (flowiq-common, allocation-service)
# resolve from the checkout instead of PyPI.
# The pip cache is a BuildKit cache mount, so a retry resumes instead of re-downloading.
RUN --mount=type=cache,target=/root/.cache/pip \
    set -e; args=""; \
    for d in libs/* services/*; do \
      if [ -f "$d/pyproject.toml" ]; then args="$args -e $d"; fi; \
    done; \
    for attempt in 1 2 3 4 5 6; do \
      pip install --timeout 60 --retries 10 $args && exit 0; \
      echo "pip attempt $attempt failed, retrying in 5s"; sleep 5; \
    done; exit 1
COPY scripts ./scripts
COPY docker/healthcheck.py ./docker/healthcheck.py
USER app

# Training job image: the same code plus an MLflow client pinned to the server version.
FROM app AS trainer
USER root
RUN --mount=type=cache,target=/root/.cache/pip \
    for attempt in 1 2 3 4 5 6; do \
      pip install --timeout 60 --retries 10 "mlflow==2.22.0" "sqlalchemy>=2.0,<2.1" && exit 0; \
      echo "pip attempt $attempt failed, retrying in 5s"; sleep 5; \
    done; exit 1
USER app
