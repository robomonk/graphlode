# syntax=docker/dockerfile:1
# Stage 1: Build wheel artifact without leaving build tooling in the runtime stage
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml /build/pyproject.toml
COPY graphlode/ /build/graphlode/
COPY sql/migrations/ /build/sql/migrations/
COPY sql/functions/ /build/sql/functions/

RUN pip wheel --no-cache-dir --no-deps /build -w /wheels

# Stage 2: Hardened non-root runtime with hash-pinned wheels and zero compilers/VCS/build tools
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bsdutils=1:2.38.1-5+deb12u4 \
        libblkid1=2.38.1-5+deb12u4 \
        libc-bin=2.36-9+deb12u15 \
        libc6=2.36-9+deb12u15 \
        libmount1=2.38.1-5+deb12u4 \
        libpam-modules=1.5.2-6+deb12u3 \
        libpam-modules-bin=1.5.2-6+deb12u3 \
        libpam-runtime=1.5.2-6+deb12u3 \
        libpam0g=1.5.2-6+deb12u3 \
        libsmartcols1=2.38.1-5+deb12u4 \
        libuuid1=2.38.1-5+deb12u4 \
        libzstd1=1.5.4+dfsg2-5+deb12u1 \
        login=1:4.13.1+dfsg1-0+deb12u1 \
        mount=2.38.1-5+deb12u4 \
        passwd=1:4.13.1+dfsg1-0+deb12u1 \
        util-linux=2.38.1-5+deb12u4 \
        util-linux-extra=2.38.1-5+deb12u4 \
        zlib1g=1:1.2.13.dfsg-1+deb12u1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 --system graphlode \
    && useradd --uid 10001 --gid 10001 --system --create-home --home-dir /app graphlode \
    && mkdir -p /app/sql/migrations /app/sql/functions \
    && mkdir -p -m 0700 /var/lib/graphlode \
    && chown graphlode:graphlode /var/lib/graphlode

WORKDIR /app

COPY requirements.lock /app/requirements.lock
COPY sql/migrations/ /app/sql/migrations/
COPY sql/functions/ /app/sql/functions/
COPY --from=builder /wheels/*.whl /tmp/wheels/

RUN pip install --no-cache-dir --require-hashes --no-deps -r /app/requirements.lock \
    && pip install --no-cache-dir --no-deps /tmp/wheels/*.whl \
    && rm -rf /tmp/wheels /app/requirements.lock \
    && chown -R graphlode:graphlode /app \
    && for bin in gcc g++ clang cc ld make bison flex git; do \
         if command -v "${bin}" >/dev/null 2>&1; then \
           echo "FATAL: disallowed binary ${bin} present in app runtime stage" >&2; \
           exit 1; \
         fi; \
       done

USER graphlode

CMD ["graphlode-migrate"]
