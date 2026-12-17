# syntax=docker/dockerfile:1
# One Dockerfile, three stages: shared base -> test (lint/pytest/selenium) -> runtime (what ships).

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

FROM base AS test
COPY requirements-dev.txt setup.cfg ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
CMD ["pytest", "tests/unit", "-q"]

FROM base AS runtime
RUN useradd --create-home --uid 10001 helpdesk && mkdir /data && chown helpdesk /data
USER helpdesk
ENV DB_PATH=/data/helpdesk.db
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=2)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
