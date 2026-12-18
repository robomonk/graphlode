# syntax=docker/dockerfile:1
# Stage 1: Compile Apache AGE v1.7.0 (PG17) and pgvector v0.8.0 against PostgreSQL 17 headers
FROM postgres:17-bookworm@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03 AS builder

ARG AGE_URL="https://archive.apache.org/dist/age/PG17/1.7.0/apache-age-1.7.0-src.tar.gz"
ARG AGE_SHA256="6b39e23af697f9c7806ca76c8d1247e3091bb5220c8d5634c228bf3c1f8e188c"
ARG PGVECTOR_URL="https://github.com/pgvector/pgvector/archive/refs/tags/v0.8.0.tar.gz"
ARG PGVECTOR_SHA256="867a2c328d4928a5a9d6f052cd3bc78c7d60228a9b914ad32aa3db88e9de27b0"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bison \
        build-essential \
        ca-certificates \
        curl \
        flex \
        postgresql-server-dev-17 \
    && mkdir -p /tmp/src /opt/pg-ext

WORKDIR /tmp/src

RUN curl -fsSL "${AGE_URL}" -o apache-age.tar.gz \
    && echo "${AGE_SHA256}  apache-age.tar.gz" | sha256sum -c - \
    && mkdir -p age \
    && tar -xzf apache-age.tar.gz -C age --strip-components=1 \
    && make -C age -j"$(nproc)" PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config \
    && make -C age PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config DESTDIR=/opt/pg-ext install

RUN curl -fsSL "${PGVECTOR_URL}" -o pgvector.tar.gz \
    && echo "${PGVECTOR_SHA256}  pgvector.tar.gz" | sha256sum -c - \
    && mkdir -p pgvector \
    && tar -xzf pgvector.tar.gz -C pgvector --strip-components=1 \
    && make -C pgvector -j"$(nproc)" PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config OPTFLAGS="" \
    && make -C pgvector PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config DESTDIR=/opt/pg-ext install

# Stage 2: Hardened PostgreSQL 17 runtime with zero compiler toolchains (pinned digest + pinned CVE patches)
FROM postgres:17-bookworm@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03 AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bsdutils=1:2.38.1-5+deb12u4 \
        libblkid1=2.38.1-5+deb12u4 \
        libc-bin=2.36-9+deb12u15 \
        libc-l10n=2.36-9+deb12u15 \
        libc6=2.36-9+deb12u15 \
        libfdisk1=2.38.1-5+deb12u4 \
        libmount1=2.38.1-5+deb12u4 \
        libpam-modules=1.5.2-6+deb12u3 \
        libpam-modules-bin=1.5.2-6+deb12u3 \
        libpam-runtime=1.5.2-6+deb12u3 \
        libpam0g=1.5.2-6+deb12u3 \
        libsmartcols1=2.38.1-5+deb12u4 \
        libuuid1=2.38.1-5+deb12u4 \
        libzstd1=1.5.4+dfsg2-5+deb12u1 \
        locales=2.36-9+deb12u15 \
        login=1:4.13.1+dfsg1-0+deb12u1 \
        mount=2.38.1-5+deb12u4 \
        passwd=1:4.13.1+dfsg1-0+deb12u1 \
        util-linux=2.38.1-5+deb12u4 \
        util-linux-extra=2.38.1-5+deb12u4 \
        zlib1g=1:1.2.13.dfsg-1+deb12u1 \
        zstd=1.5.4+dfsg2-5+deb12u1 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/local/bin/gosu \
    && groupadd --gid 10001 --system graphlode \
    && usermod -aG graphlode postgres \
    && printf '%s\n' \
        '#!/bin/sh' \
        'set -eu' \
        'spec="$1"; shift' \
        'user="${spec%%:*}"; group="${spec#*:}"' \
        'export HOME="$(getent passwd "$user" | cut -d: -f6)"' \
        'if [ "$group" = "$spec" ]; then' \
        '  exec /usr/bin/setpriv --reuid="$user" --regid="$(id -gn "$user")" --init-groups -- "$@"' \
        'else' \
        '  exec /usr/bin/setpriv --reuid="$user" --regid="$group" --clear-groups -- "$@"' \
        'fi' \
        >/usr/local/bin/pg_drop_privs \
    && chmod 0755 /usr/local/bin/pg_drop_privs \
    && sed -i 's|exec gosu |exec /usr/local/bin/pg_drop_privs |g' /usr/local/bin/docker-entrypoint.sh \
    && grep -q '/usr/local/bin/pg_drop_privs' /usr/local/bin/docker-entrypoint.sh \
    && ! grep -q '\bgosu\b' /usr/local/bin/docker-entrypoint.sh \
    && mkdir -p /etc/postgresql /var/lib/postgresql/tls /var/run/postgresql \
    && chown -R postgres:postgres /etc/postgresql /var/lib/postgresql/tls \
    && chown postgres:graphlode /var/run/postgresql \
    && chmod 0770 /var/run/postgresql

COPY --from=builder /opt/pg-ext/ /
COPY docker/db/postgresql.conf /etc/postgresql/postgresql.conf
COPY docker/db/pg_hba.conf /etc/postgresql/pg_hba.conf
COPY docker/db/init_tls_and_config.sh /usr/local/bin/init_tls_and_config.sh

RUN chmod 0644 /etc/postgresql/postgresql.conf /etc/postgresql/pg_hba.conf \
    && chmod 0755 /usr/local/bin/init_tls_and_config.sh \
    && ln -s /usr/local/bin/init_tls_and_config.sh /docker-entrypoint-initdb.d/00_init_tls_and_config.sh \
    && for bin in gcc g++ clang cc ld make bison flex; do \
         if command -v "${bin}" >/dev/null 2>&1; then \
           echo "FATAL: compiler binary ${bin} present in runtime stage" >&2; \
           exit 1; \
         fi; \
       done

ENTRYPOINT ["/usr/local/bin/init_tls_and_config.sh"]
CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf", "-c", "hba_file=/etc/postgresql/pg_hba.conf"]
