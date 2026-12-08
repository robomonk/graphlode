# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 --system graphlode \
    && useradd --uid 10001 --gid 10001 --system --create-home --home-dir /app graphlode \
    && mkdir -p /app/sql/migrations \
    && mkdir -p -m 0700 /var/lib/graphlode \
    && chown graphlode:graphlode /var/lib/graphlode

WORKDIR /app

COPY pyproject.toml /app/pyproject.toml
COPY graphlode/ /app/graphlode/
COPY sql/migrations/ /app/sql/migrations/

RUN pip install --no-cache-dir /app \
    && chown -R graphlode:graphlode /app \
    && for bin in gcc g++ clang make bison flex git; do \
         if command -v "${bin}" >/dev/null 2>&1; then \
           echo "FATAL: disallowed binary ${bin} present in app runtime stage" >&2; \
           exit 1; \
         fi; \
       done

USER graphlode

CMD ["python", "-m", "graphlode.db.migrate"]
