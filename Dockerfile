FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY samples ./samples

RUN uv pip install --system --no-cache .

RUN mkdir -p /app/data /app/output

ENTRYPOINT ["sheets-report"]
CMD ["run-now", "--source", "samples/weekly_sales.csv", "--dry-run"]
