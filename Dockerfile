FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

COPY pyproject.toml README.md ./
COPY config.py logging_setup.py main.py time_utils.py ./
COPY analytics ./analytics
COPY bot ./bot
COPY db ./db
COPY nlp ./nlp
COPY scheduler ./scheduler
COPY services ./services
COPY srs ./srs

RUN pip install . \
    && useradd --uid 1000 --create-home study \
    && mkdir -p /data \
    && chown -R study:study /app /data

USER study

ENV DATABASE_PATH=/data/study.db

VOLUME ["/data"]

HEALTHCHECK --interval=60s --timeout=15s --start-period=30s --retries=3 \
    CMD ["python", "main.py", "--check"]

CMD ["python", "main.py"]
