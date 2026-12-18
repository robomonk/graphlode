#!/usr/bin/env bash
set -euo pipefail

TLS_DIR="/var/lib/postgresql/tls"
CERT_FILE="${TLS_DIR}/server.crt"
KEY_FILE="${TLS_DIR}/server.key"

ensure_tls_certs() {
    mkdir -p /var/run/postgresql

    # If customer pre-mounted :ro TLS certs at /var/lib/postgresql/tls, do NOT chmod/chown them (C-M15).
    if [[ -s "${CERT_FILE}" && -s "${KEY_FILE}" ]]; then
        if [[ -w "${TLS_DIR}" && -w "${KEY_FILE}" ]]; then
            chmod 0600 "${KEY_FILE}" 2>/dev/null || true
            chmod 0644 "${CERT_FILE}" 2>/dev/null || true
            if [[ "$(id -u)" -eq 0 ]]; then
                chown postgres:postgres "${KEY_FILE}" "${CERT_FILE}" 2>/dev/null || true
            fi
        fi
    else
        mkdir -p "${TLS_DIR}"
        # Self-signed cert persisted via dedicated /var/lib/postgresql/tls named volume with SAN=DNS:db-vlan (C-B03).
        openssl req -new -x509 -days 3650 -nodes \
            -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
            -subj "/CN=db-vlan" \
            -addext "subjectAltName=DNS:db-vlan,DNS:db-archive,DNS:graphlode-db.internal,DNS:localhost,IP:127.0.0.1" \
            -keyout "${KEY_FILE}" \
            -out "${CERT_FILE}" >/dev/null 2>&1
        chmod 0600 "${KEY_FILE}"
        chmod 0644 "${CERT_FILE}"
        if [[ "$(id -u)" -eq 0 ]]; then
            chown -R postgres:postgres "${TLS_DIR}"
        fi
    fi

    if [[ "$(id -u)" -eq 0 ]]; then
        if [[ "${GRAPHLODE_HOST_DEV_SOCKET:-0}" == "1" ]]; then
            chown postgres:graphlode /var/run/postgresql
            chmod 1777 /var/run/postgresql
        else
            chown postgres:graphlode /var/run/postgresql
            chmod 0770 /var/run/postgresql
        fi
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
    if [[ -z "${pg_pw}" && -n "${POSTGRES_PASSWORD_FILE:-}" && -f "${POSTGRES_PASSWORD_FILE}" ]]; then
        pg_pw="$(cat "${POSTGRES_PASSWORD_FILE}")"
    fi
    if [[ -z "${pg_pw}" ]]; then
        echo "FATAL: POSTGRES_PASSWORD (or POSTGRES_PASSWORD_FILE) must be explicitly configured (fail-closed startup)." >&2
        exit 2
    fi
    case "${pg_pw}" in
        graphlode_dev_*_pw|*change_me_*)
            echo "FATAL: POSTGRES_PASSWORD uses a prohibited development placeholder." >&2
            exit 2
            ;;
    esac
fi

if [[ "${GRAPHLODE_HOST_DEV_SOCKET:-0}" == "1" && ( $# -eq 0 || "${1:-}" == "postgres" ) ]]; then
    exec /usr/local/bin/docker-entrypoint.sh "$@" -c unix_socket_permissions=0777
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
