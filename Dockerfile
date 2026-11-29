FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml README.md LICENSE COMMERCIAL_LICENSE.md server.json ./
COPY src ./src

RUN uv pip install --system --no-cache .

ENTRYPOINT ["filedashboard-mcp"]
