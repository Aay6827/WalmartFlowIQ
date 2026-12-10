FROM python:3.12-slim
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=100 PIP_RETRIES=10
RUN --mount=type=cache,target=/root/.cache/pip \
    for attempt in 1 2 3 4 5 6; do \
      pip install --timeout 60 --retries 10 "mlflow==2.22.0" "sqlalchemy>=2.0,<2.1" && break; \
      echo "pip attempt $attempt failed, retrying in 5s"; sleep 5; \
    done \
 && python -c "import mlflow" \
 && useradd --uid 10001 --create-home mlflow \
 && mkdir -p /mlflow && chown mlflow /mlflow
USER mlflow
WORKDIR /mlflow
