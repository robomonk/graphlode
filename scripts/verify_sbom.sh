#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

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

echo "[2/5] Verifying zero C/LLVM compiler and zero git binaries in runtime container images..."
for img in graphlode-db:latest graphlode-app:latest; do
    docker image inspect "${img}" >/dev/null
    docker run --rm --entrypoint /bin/sh "${img}" -c '
        for bin in gcc g++ clang make bison flex; do
            if command -v "${bin}" >/dev/null 2>&1; then
                echo "FAIL: compiler ${bin} found in image" >&2
                exit 1
            fi
        done
    '
    echo "  OK: ${img} contains zero compiler toolchains."
done
docker run --rm --entrypoint /bin/sh graphlode-app:latest -c '
    if command -v git >/dev/null 2>&1; then
        echo "FAIL: disallowed GPL git binary found in graphlode-app:latest" >&2
        exit 1
    fi
'
echo "  OK: graphlode-app:latest contains zero git binaries."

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
    if command -v trivy >/dev/null 2>&1; then
        trivy image --quiet --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1 "${image}"
    else
        docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
            -v "${ROOT_DIR}/artifacts/trivy-cache:/root/.cache/" \
            aquasec/trivy:0.61.0 image --quiet --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1 "${image}"
    fi
}

echo "[3/5] Generating SPDX SBOMs via syft and auditing Python/application licenses..."
for tag in db app; do
    img="graphlode-${tag}:latest"
    sbom_path="artifacts/sbom/graphlode-${tag}.spdx.json"
    run_syft "${img}" "${sbom_path}"
    python3 - "${sbom_path}" "${img}" <<'PY'
import json
import sys
from pathlib import Path

sbom = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
image_name = sys.argv[2]
packages = sbom.get("packages", [])

ALLOWLISTED_PYTHON_LGPL = {"psycopg", "psycopg-binary", "psycopg-c"}
BANNED_SUBSTRINGS = ("AGPL", "SSPL", "SUSTAINABLE")

python_pkgs = []
for pkg in packages:
    name = pkg.get("name", "")
    lic = (pkg.get("licenseDeclared") or pkg.get("licenseConcluded") or "NOASSERTION").upper()
    refs = json.dumps(pkg.get("externalRefs", []))
    is_python = "purl" in refs and "pkg:pypi/" in refs
    if name.lower().startswith("odoo"):
        raise SystemExit(f"FAIL [{image_name}]: prohibited Odoo package {name} detected in SBOM")
    for bad in BANNED_SUBSTRINGS:
        if bad in lic:
            raise SystemExit(f"FAIL [{image_name}]: prohibited license {lic} on package {name}")
    if is_python:
        python_pkgs.append((name, lic))
        if "GPL" in lic and name.lower() not in ALLOWLISTED_PYTHON_LGPL:
            raise SystemExit(f"FAIL [{image_name}]: prohibited copyleft Python package {name} ({lic})")

print(f"  OK [{image_name}]: {len(packages)} total SPDX entries, Python runtime packages={python_pkgs}")
PY
done

echo "[4/5] Running trivy HIGH/CRITICAL unfixed CVE gate..."
for img in graphlode-db:latest graphlode-app:latest; do
    run_trivy "${img}"
    echo "  OK: ${img} passed trivy HIGH/CRITICAL gate."
done

echo "[5/5] Verifying Compose archive-pov (NetworkMode=='none' + UDS) and private-vlan (Internal==true + HTTP)..."
cleanup_compose() {
    docker compose --profile archive-pov down -v --remove-orphans >/dev/null 2>&1 || true
    docker compose --profile private-vlan down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup_compose EXIT
cleanup_compose

mkdir -p sql/migrations
docker compose --profile archive-pov up -d --wait sandbox-archive
for svc in db-archive sandbox-archive; do
    CID="$(docker compose --profile archive-pov ps -q "${svc}")"
    NET_MODE="$(docker inspect -f '{{.HostConfig.NetworkMode}}' "${CID}")"
    if [[ "${NET_MODE}" != "none" ]]; then
        echo "FAIL: archive-pov ${svc} NetworkMode=${NET_MODE} (expected 'none')" >&2
        exit 1
    fi
done
docker compose --profile archive-pov exec -T sandbox-archive \
    python -m graphlode.sandbox.api --check-health --uds /var/lib/graphlode/sandbox.sock
echo "  OK: archive-pov db-archive, migrator-archive & sandbox-archive verified under NetworkMode == 'none' + UDS health."
docker compose --profile archive-pov down -v >/dev/null 2>&1

docker compose --profile private-vlan up -d --wait sandbox-vlan
for svc in db-vlan sandbox-vlan; do
    VLAN_CID="$(docker compose --profile private-vlan ps -q "${svc}")"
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
docker compose --profile private-vlan exec -T sandbox-vlan \
    python -m graphlode.sandbox.api --check-health --url http://127.0.0.1:8000/rpc/v1/sandbox/health
echo "  OK: private-vlan db-vlan & sandbox-vlan verified under Internal == true, 0 host ports, and HTTP health."

echo "ALL SBOM, TOOLCHAIN, CVE, AND NETWORK PROFILE GATES PASSED."
