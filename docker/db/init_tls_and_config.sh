#!/usr/bin/env bash
set -euo pipefail

TLS_DIR="/var/lib/postgresql/tls"
CERT_FILE="${TLS_DIR}/server.crt"
KEY_FILE="${TLS_DIR}/server.key"

ensure_tls_certs() {
    mkdir -p "${TLS_DIR}" /var/run/postgresql
    if [[ ! -s "${CERT_FILE}" || ! -s "${KEY_FILE}" ]]; then
        openssl req -new -x509 -days 3650 -nodes \
            -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
            -subj "/CN=graphlode-db.internal" \
            -keyout "${KEY_FILE}" \
            -out "${CERT_FILE}" >/dev/null 2>&1
    fi
    chmod 0600 "${KEY_FILE}"
    chmod 0644 "${CERT_FILE}"
    if [[ "$(id -u)" -eq 0 ]]; then
        chown -R postgres:postgres "${TLS_DIR}" /var/run/postgresql
        chmod 1777 /var/run/postgresql
    fi
}

ensure_tls_certs

# When invoked via /docker-entrypoint-initdb.d/, return cleanly; otherwise hand off to official entrypoint.
if [[ "${0}" == *"/docker-entrypoint-initdb.d/"* ]]; then
    exit 0
fi

# Fail closed when starting PostgreSQL with empty or placeholder credentials (Advisory #1).
if [[ $# -eq 0 || "${1:-}" == "postgres" || "${1#-}" != "${1:-}" ]]; then
    pg_pw="${POSTGRES_PASSWORD:-}"
    if [[ -z "${pg_pw}" ]]; then
        echo "FATAL: POSTGRES_PASSWORD must be explicitly configured (fail-closed startup)." >&2
        exit 2
    fi
    case "${pg_pw}" in
        graphlode_dev_*_pw|*change_me_*)
            echo "FATAL: POSTGRES_PASSWORD uses a prohibited development placeholder." >&2
            exit 2
            ;;
    esac
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
