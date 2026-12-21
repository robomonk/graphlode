#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

# Isolate Compose verification project so running verify_sbom.sh NEVER touches live stacks (C-B02).
export COMPOSE_PROJECT_NAME="graphlode-sbom-verify-$$"
IMAGE_TAG="${GRAPHLODE_VERSION:-latest}"
DB_IMAGE="graphlode-db:${IMAGE_TAG}"
APP_IMAGE="graphlode-app:${IMAGE_TAG}"

mkdir -p artifacts/sbom

echo "[1/5] Checking pyproject.toml top-level ==-pinned runtime dependency count (<25)..."
python3 - <<'PY'
import tomllib
from pathlib import Path

data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
deps = data.get("project", {}).get("dependencies", [])
count = len(deps)
print(f"Top-level runtime dependencies ({count}/24 max): {deps}")
if count >= 25:
    raise SystemExit(f"FAIL: dependency ceiling exceeded ({count} >= 25)")
for dep in deps:
    if "==" not in dep:
        raise SystemExit(f"FAIL: unpinned runtime dependency {dep!r} (exact == version required)")
    lowered = dep.lower()
    for banned in ("odoo", "n8n", "neo4j", "falkordb", "sqlalchemy", "alembic"):
        if lowered.startswith(banned):
            raise SystemExit(f"FAIL: prohibited runtime dependency {dep}")
PY

echo "[2/5] Verifying zero C/LLVM compiler, zero git binaries, and non-root UID 10001 in runtime images..."
for img in "${DB_IMAGE}" "${APP_IMAGE}"; do
    docker image inspect "${img}" >/dev/null
    docker run --rm --entrypoint /bin/sh "${img}" -c '
        for bin in gcc g++ clang cc ld make bison flex; do
            if command -v "${bin}" >/dev/null 2>&1; then
                echo "FAIL: compiler/linker ${bin} found in image" >&2
                exit 1
            fi
        done
    '
    echo "  OK: ${img} contains zero compiler/linker toolchains."
done
docker run --rm --entrypoint /bin/sh "${APP_IMAGE}" -c '
    if command -v git >/dev/null 2>&1; then
        echo "FAIL: disallowed GPL git binary found in ${APP_IMAGE}" >&2
        exit 1
    fi
    uid="$(id -u)"
    if [ "${uid}" != "10001" ]; then
        echo "FAIL: ${APP_IMAGE} runs as uid=${uid}, expected 10001" >&2
        exit 1
    fi
'
docker run --rm --network none --entrypoint python "${APP_IMAGE}" -c '
import importlib.util
from pathlib import Path
assert importlib.util.find_spec("scripts") is None, "Offline eval scripts leaked into Core image"
assert not Path("/app/scripts").exists(), "/app/scripts must not exist in Core image"
'
echo "  OK: ${APP_IMAGE} contains zero git binaries, zero offline eval scripts, and executes as UID 10001."

run_syft() {
    local image="$1"
    local out_file="$2"
    if command -v syft >/dev/null 2>&1; then
        syft "docker:${image}" -o spdx-json >"${out_file}"
    else
        docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
            anchore/syft:v1.21.0 "docker:${image}" -o spdx-json >"${out_file}"
    fi
}

run_trivy() {
    local image="$1"
    local advisory_out="$2"
    if command -v trivy >/dev/null 2>&1; then
        trivy image --quiet --scanners vuln --severity HIGH,CRITICAL --format json -o "${advisory_out}" "${image}" || true
        trivy image --quiet --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1 "${image}"
    else
        docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
            -v "${ROOT_DIR}/artifacts/trivy-cache:/root/.cache/" \
            -v "${ROOT_DIR}/artifacts/sbom:/out" \
            aquasec/trivy:0.61.0 image --quiet --scanners vuln --severity HIGH,CRITICAL --format json -o "/out/$(basename "${advisory_out}")" "${image}" || true
        docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
            -v "${ROOT_DIR}/artifacts/trivy-cache:/root/.cache/" \
            aquasec/trivy:0.61.0 image --quiet --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1 "${image}"
    fi
}

run_trivy_fs_secrets() {
    if command -v trivy >/dev/null 2>&1; then
        trivy fs --quiet --scanners secret --skip-dirs .git,.venv,artifacts --exit-code 1 "${ROOT_DIR}"
    else
        docker run --rm \
            -v "${ROOT_DIR}:/src:ro" \
            -v "${ROOT_DIR}/artifacts/trivy-cache:/root/.cache/" \
            aquasec/trivy:0.61.0 fs --quiet --scanners secret --skip-dirs .git,.venv,artifacts --exit-code 1 /src
    fi
}

echo "[3/5] Generating SPDX SBOMs via syft and enforcing strict permissive Python license allowlist..."
PY_META_LICENSES="$(docker run --rm --network none --entrypoint python "${APP_IMAGE}" -c '
import importlib.metadata as md, json
out = {}
for dist in md.distributions():
    name = (dist.metadata["Name"] or "").lower().replace("_", "-")
    expr = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").strip()
    classifiers = [c for c in (dist.metadata.get_all("Classifier") or []) if c.startswith("License ::")]
    out[name] = {"expr": expr, "classifiers": classifiers}
print(json.dumps(out))
')"
for tag in db app; do
    img="graphlode-${tag}:${IMAGE_TAG}"
    sbom_path="artifacts/sbom/graphlode-${tag}.spdx.json"
    run_syft "${img}" "${sbom_path}"
    python3 - "${sbom_path}" "${img}" "${PY_META_LICENSES}" "${APP_IMAGE}" <<'PY'
import json
import re
import sys
from pathlib import Path

sbom = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
image_name = sys.argv[2]
py_meta = json.loads(sys.argv[3]) if sys.argv[2] == sys.argv[4] else {}
packages = sbom.get("packages", [])

# Approved ESC-03 narrow carve-out for PostgreSQL dynamic client driver (`psycopg*` LGPL-3.0-only)
ALLOWLISTED_PYTHON_LGPL = {"psycopg", "psycopg-binary", "psycopg-c", "psycopg-pool"}
ALLOWED_PERMISSIVE_TOKENS = {
    "MIT",
    "APACHE-2.0",
    "BSD-2-CLAUSE",
    "BSD-3-CLAUSE",
    "ISC",
    "PSF-2.0",
    "POSTGRESQL",
    "0BSD",
    "UNLICENSE",
    "CC0-1.0",
    "ZLIB",
    "MPL-2.0",
}
ALLOWED_CLASSIFIER_MAP = {
    "License :: OSI Approved :: BSD License": "BSD-3-CLAUSE",
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Apache Software License": "APACHE-2.0",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
}
BANNED_NAMES = ("odoo", "n8n", "neo4j", "falkordb", "sqlalchemy", "alembic")
BANNED_LICENSE_SUBSTRINGS = ("AGPL", "SSPL", "SUSTAINABLE")

python_pkgs = []
for pkg in packages:
    name = str(pkg.get("name", ""))
    low_name = name.lower().replace("_", "-")
    lic = str(pkg.get("licenseDeclared") or pkg.get("licenseConcluded") or "NOASSERTION").strip().upper()
    refs = json.dumps(pkg.get("externalRefs", []))
    is_python = "purl" in refs and "pkg:pypi/" in refs
    for banned in BANNED_NAMES:
        if low_name == banned or low_name.startswith(banned + "-") or low_name.startswith(banned + "_"):
            raise SystemExit(f"FAIL [{image_name}]: prohibited package {name} detected in SBOM")
    for bad in BANNED_LICENSE_SUBSTRINGS:
        if bad in lic:
            raise SystemExit(f"FAIL [{image_name}]: prohibited license {lic} on package {name}")
    if is_python:
        if lic in ("", "NOASSERTION", "NONE") and low_name in py_meta:
            meta_info = py_meta[low_name]
            meta_expr = str(meta_info.get("expr") or "").strip().upper()
            if meta_expr and meta_expr not in ("UNKNOWN", "NONE"):
                lic = meta_expr
            else:
                mapped = [
                    ALLOWED_CLASSIFIER_MAP[c]
                    for c in meta_info.get("classifiers", [])
                    if c in ALLOWED_CLASSIFIER_MAP
                ]
                if mapped:
                    lic = " AND ".join(sorted(set(mapped)))
        python_pkgs.append((name, lic))
        if low_name in ALLOWLISTED_PYTHON_LGPL:
            if "LGPL-3.0" not in lic:
                raise SystemExit(f"FAIL [{image_name}]: unexpected license {lic} on allowlisted psycopg package {name}")
            continue
        if lic in ("", "NOASSERTION", "NONE"):
            raise SystemExit(f"FAIL [{image_name}]: Python package {name} has undeclared/NOASSERTION license")
        if "GPL" in lic:
            raise SystemExit(f"FAIL [{image_name}]: prohibited copyleft Python package {name} ({lic})")
        tokens = [t for t in re.split(r"[\s()]+", lic) if t and t not in ("AND", "OR", "WITH")]
        if not tokens or any(tok not in ALLOWED_PERMISSIVE_TOKENS for tok in tokens):
            raise SystemExit(f"FAIL [{image_name}]: non-allowlisted Python license expression {lic!r} on {name}")

print(f"  OK [{image_name}]: {len(packages)} total SPDX entries, {len(python_pkgs)} Python packages verified.")
PY
done

echo "[4/5] Running trivy fixable HIGH/CRITICAL CVE gate (plus full unfixed advisory report) and secret scan..."
for tag in db app; do
    img="graphlode-${tag}:${IMAGE_TAG}"
    adv_out="artifacts/sbom/trivy-${tag}-all-high-crit.json"
    run_trivy "${img}" "${adv_out}"
    echo "  OK: ${img} passed fixable HIGH/CRITICAL CVE gate (full report written to ${adv_out})."
done
run_trivy_fs_secrets
echo "  OK: repository passed trivy secret scan (0 findings)."

echo "[5/5] Verifying fail-closed startup, Compose archive-pov (NetworkMode=='none' + UDS) & private-vlan (Internal==true + worker-vlan + 401/404)..."
EPHEMERAL_ENV="$(mktemp "${ROOT_DIR}/artifacts/sbom/ephemeral-compose-XXXXXX.env")"
chmod 0600 "${EPHEMERAL_ENV}"
python3 - "${EPHEMERAL_ENV}" <<'PY'
import secrets
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
lines = [
    f"POSTGRES_PASSWORD=m@:{secrets.token_hex(24)}",
    f"GRAPHLODE_APP_PASSWORD=a@:/?%#{secrets.token_hex(24)}",
    f"GRAPHLODE_CONTROL_PASSWORD=c@:{secrets.token_hex(24)}",
    f"GRAPHLODE_INTERNAL_RPC_TOKEN={secrets.token_hex(32)}",
    f"GRAPHLODE_INGEST_SIDECAR_TOKEN={secrets.token_hex(32)}",
    "GRAPHLODE_INGEST_SIDECAR_TOKEN_FILE=",
]
env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

cleanup_compose() {
    if [[ -n "${EPHEMERAL_ENV:-}" && -f "${EPHEMERAL_ENV}" ]]; then
        docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov down -v --remove-orphans >/dev/null 2>&1 || true
        docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan down -v --remove-orphans >/dev/null 2>&1 || true
        rm -f "${EPHEMERAL_ENV}" >/dev/null 2>&1 || true
    fi
}
trap cleanup_compose EXIT
docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov down -v --remove-orphans >/dev/null 2>&1 || true
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan down -v --remove-orphans >/dev/null 2>&1 || true

# Verify fail-closed rejection when POSTGRES_PASSWORD or GRAPHLODE_INTERNAL_RPC_TOKEN is empty
if docker run --rm --network none -e POSTGRES_PASSWORD="" "${DB_IMAGE}" postgres >/dev/null 2>&1; then
    echo "FAIL: ${DB_IMAGE} booted with empty POSTGRES_PASSWORD" >&2
    exit 1
fi
if docker run --rm --network none \
    -e GRAPHLODE_APP_DSN="postgresql://graphlode_app:$(openssl rand -hex 16)@db-vlan:5432/graphlode" \
    -e GRAPHLODE_INTERNAL_RPC_TOKEN="" \
    "${APP_IMAGE}" graphlode-api --host 127.0.0.1 --port 8000 >/dev/null 2>&1; then
    echo "FAIL: ${APP_IMAGE} booted in TCP mode with empty GRAPHLODE_INTERNAL_RPC_TOKEN" >&2
    exit 1
fi
echo "  OK: empty POSTGRES_PASSWORD and empty GRAPHLODE_INTERNAL_RPC_TOKEN fail closed at container startup."

docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov up -d --wait sandbox-archive
for svc in db-archive sandbox-archive; do
    CID="$(docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov ps -q "${svc}")"
    NET_MODE="$(docker inspect -f '{{.HostConfig.NetworkMode}}' "${CID}")"
    if [[ "${NET_MODE}" != "none" ]]; then
        echo "FAIL: archive-pov ${svc} NetworkMode=${NET_MODE} (expected 'none')" >&2
        exit 1
    fi
done
ARC_SBX_CID="$(docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov ps -q sandbox-archive)"
ARC_RO="$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "${ARC_SBX_CID}")"
ARC_CAP="$(docker inspect -f '{{json .HostConfig.CapDrop}}' "${ARC_SBX_CID}")"
ARC_SEC="$(docker inspect -f '{{json .HostConfig.SecurityOpt}}' "${ARC_SBX_CID}")"
if [[ "${ARC_RO}" != "true" || "${ARC_CAP}" != '["ALL"]' || "${ARC_SEC}" != *"no-new-privileges:true"* ]]; then
    echo "FAIL: sandbox-archive ReadonlyRootfs=${ARC_RO} CapDrop=${ARC_CAP} SecurityOpt=${ARC_SEC}" >&2
    exit 1
fi
docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov exec -T sandbox-archive \
    graphlode-api --check-health --uds /var/lib/graphlode/sandbox.sock
echo "  OK: archive-pov verified under NetworkMode=='none', ReadonlyRootfs==true, CapDrop==['ALL'], NoNewPrivileges, and UDS health."
docker compose --env-file "${EPHEMERAL_ENV}" --profile archive-pov down -v >/dev/null 2>&1

docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan up -d --wait sandbox-vlan worker-vlan
for svc in db-vlan sandbox-vlan worker-vlan; do
    VLAN_CID="$(docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan ps -q "${svc}")"
    VLAN_PORTS="$(docker inspect -f '{{json .NetworkSettings.Ports}}' "${VLAN_CID}")"
    VLAN_NET_ID="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$v.NetworkID}}{{end}}' "${VLAN_CID}")"
    VLAN_INTERNAL="$(docker network inspect -f '{{.Internal}}' "${VLAN_NET_ID}")"
    if [[ "${VLAN_INTERNAL}" != "true" ]]; then
        echo "FAIL: private-vlan ${svc} network Internal=${VLAN_INTERNAL} (expected 'true')" >&2
        exit 1
    fi
    HostPortBindings="$(python3 -c "import json,sys; p=json.loads(sys.argv[1]); print(sum(1 for v in p.values() if v))" "${VLAN_PORTS}")"
    if [[ "${HostPortBindings}" != "0" ]]; then
        echo "FAIL: private-vlan ${svc} exposes host port bindings: ${VLAN_PORTS}" >&2
        exit 1
    fi
done
for svc in sandbox-vlan worker-vlan; do
    CID="$(docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan ps -q "${svc}")"
    V_RO="$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "${CID}")"
    V_CAP="$(docker inspect -f '{{json .HostConfig.CapDrop}}' "${CID}")"
    V_SEC="$(docker inspect -f '{{json .HostConfig.SecurityOpt}}' "${CID}")"
    if [[ "${V_RO}" != "true" || "${V_CAP}" != '["ALL"]' || "${V_SEC}" != *"no-new-privileges:true"* ]]; then
        echo "FAIL: ${svc} ReadonlyRootfs=${V_RO} CapDrop=${V_CAP} SecurityOpt=${V_SEC}" >&2
        exit 1
    fi
done
# Verify schema_migrations >= 16, schema_functions >= 7, and graphlode_brain FORCE RLS (>= 8 tables) inside private-vlan DB
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan exec -T db-vlan \
    sh -c 'PGPASSWORD="${POSTGRES_PASSWORD}" psql -w -h /var/run/postgresql -U graphlode_migrator -d graphlode -tAc "SELECT count(*) FROM graphlode.schema_migrations;"' \
    | awk '{ if ($1+0 < 16) exit 1; }'
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan exec -T db-vlan \
    sh -c 'PGPASSWORD="${POSTGRES_PASSWORD}" psql -w -h /var/run/postgresql -U graphlode_migrator -d graphlode -tAc "SELECT count(*) FROM graphlode_ops.schema_functions;"' \
    | awk '{ if ($1+0 < 7) exit 1; }'
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan exec -T db-vlan \
    sh -c 'PGPASSWORD="${POSTGRES_PASSWORD}" psql -w -h /var/run/postgresql -U graphlode_migrator -d graphlode -tAc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = '\''graphlode_brain'\'' AND c.relkind = '\''r'\'' AND c.relrowsecurity AND c.relforcerowsecurity;"' \
    | awk '{ if ($1+0 < 8) exit 1; }'
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan exec -T sandbox-vlan \
    python -c '
import os, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
int_tok = os.environ["GRAPHLODE_INTERNAL_RPC_TOKEN"]
side_tok = os.environ["GRAPHLODE_INGEST_SIDECAR_TOKEN"]
assert int_tok and side_tok and int_tok != side_tok
for url, method, headers, expected in (
    ("http://127.0.0.1:8000/docs", "GET", {}, 404),
    ("http://127.0.0.1:8000/openapi.json", "GET", {}, 404),
    ("http://127.0.0.1:8000/rpc/v1/workbench/tenants", "GET", {}, 401),
    ("http://127.0.0.1:8000/rpc/v1/workbench/tenants", "GET", {"X-Graphlode-Internal-Token": side_tok}, 401),
    ("http://127.0.0.1:8000/rpc/v1/sandbox/health", "GET", {}, 401),
    ("http://127.0.0.1:8000/rpc/v1/sandbox/health", "GET", {"X-Graphlode-Internal-Token": side_tok}, 401),
    ("http://127.0.0.1:8000/rpc/v1/brain/verify", "POST", {"Content-Type": "application/json", "X-Graphlode-Internal-Token": side_tok}, 401),
    ("http://127.0.0.1:8000/rpc/v1/brain/ingest", "POST", {"Content-Type": "application/json", "X-Graphlode-Internal-Token": int_tok}, 401),
    ("http://127.0.0.1:8000/rpc/v1/brain/ingest", "POST", {"Content-Type": "application/json", "X-Graphlode-Ingest-Token": side_tok}, 400),
):
    data = b"{}" if method == "POST" else None
    try:
        resp = opener.open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=3.0)
        code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    assert code == expected, f"URL {url} ({method}) returned {code}, expected {expected}"
'
docker compose --env-file "${EPHEMERAL_ENV}" --profile private-vlan exec -T sandbox-vlan \
    graphlode-api --check-health --url http://127.0.0.1:8000/rpc/v1/sandbox/health
echo "  OK: private-vlan verified under Internal==true, 0 host ports, worker-vlan isolation, ReadonlyRootfs==true, CapDrop==['ALL'], schema_migrations>=16, schema_functions>=7, graphlode_brain FORCE RLS>=8, sidecar token isolation, 404 /docs, 401 unauth, and authenticated HTTP health."

echo "ALL SBOM, TOOLCHAIN, CVE, SECRET, FAIL-CLOSED AUTH, AND NETWORK PROFILE GATES PASSED."
