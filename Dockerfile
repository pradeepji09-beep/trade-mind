FROM python:3.12-slim

ARG BROKER_EXTRA=""

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY pyproject.toml requirements.txt README.md ./
COPY trade_mind/ ./trade_mind/

RUN pip install --no-cache-dir --upgrade pip && \
    if [ -n "$BROKER_EXTRA" ]; then \
      pip install --no-cache-dir ".[$BROKER_EXTRA]"; \
    else \
      pip install --no-cache-dir .; \
    fi

RUN mkdir -p /app/config /app/state /app/logs

CMD ["trade-mind", "run", "--config", "/app/config/config.yaml"]
