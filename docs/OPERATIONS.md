# Graphlode Operations & Deployment Runbook (`v0.2.1`)

This runbook covers Day-1 installation, `private-vlan` TLS/proxy deployment, schema & function upgrades, backup/restore disaster recovery (`DR`), secret rotation, background worker management, dead-letter triage, tenant offboarding, and the Customer Shared-Responsibility (`CUEC`) matrix.

---

## 1. Deployment Profiles & Service Topology

Graphlode ships two container images (`graphlode-db:${GRAPHLODE_VERSION:-latest}` and `graphlode-app:${GRAPHLODE_VERSION:-latest}`) running under two mutually exclusive Docker Compose profiles in [docker-compose.yml](../docker-compose.yml):

| Profile | Services | Network Mode | Privilege Separation | Intended Use |
| :--- | :--- | :--- | :--- | :--- |
| **`archive-pov`** | `db-archive`, `migrator-archive`, `sandbox-archive` | Literal `network_mode: "none"` (`AF_UNIX` `0770` sockets) | `sandbox-archive` holds `graphlode_app` + `graphlode_control` strictly inside the air-gapped container for offline archive ingestion | Offline 90-day retrospective archive PoV diagnostics (`0` egress). |
| **`private-vlan`** | `db-vlan`, `migrator-vlan`, `sandbox-vlan`, `worker-vlan` (+ optional `ingress-tls-vlan` via override) | Core `graphlode_internal` (`internal: true`, `0` host ports) + optional `graphlode_lan_ingress` & allowlisted `graphlode_vlan_egress` | `sandbox-vlan` holds `graphlode_app` only (zero control credentials); `worker-vlan` holds `graphlode_control` | Production live External-Odoo sync, Node 2 `vLLM`, and LAN SDM Workbench. |

### Container Security & Resource Defaults
- Non-root runtime UID/GID `10001:10001` (`graphlode`) on `graphlode-app`; `postgres` (`999`) + shared `graphlode` group (`10001`) on `graphlode-db` (`unix_socket_permissions = 0770`).
- `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `restart: unless-stopped`, `shm_size: 512m` on DB services, `stop_grace_period: 30s` (DB) / `20s` (App).
- PostgreSQL TLS certificates persist under the dedicated `graphlode_tls_archive` / `graphlode_tls_vlan` volumes (`/var/lib/postgresql/tls`) with `SAN=DNS:db-vlan,DNS:localhost,IP:127.0.0.1` so `sslmode=verify-full` works cleanly across restarts.

---

## 2. Day-1 Installation (`private-vlan` with Customer CA TLS & LAN Reverse Proxy)

Core [docker-compose.yml](../docker-compose.yml) intentionally publishes **zero host ports** and attaches **zero egress bridges**. For production customer LAN deployment:

1. **Prepare `.env` (mode `0600`) or Docker/Swarm `*_FILE` secret mounts:**
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
   Every secret (`POSTGRES_PASSWORD`, `GRAPHLODE_CONTROL_PASSWORD`, `GRAPHLODE_APP_PASSWORD`, `GRAPHLODE_INTERNAL_RPC_TOKEN`, `GRAPHLODE_WORKBENCH_SESSION_SECRET`, `GRAPHLODE_WORKBENCH_ADMIN_PASSWORD` / `GRAPHLODE_WORKBENCH_OPERATORS_JSON`, `GRAPHLODE_ODOO_API_KEY`, `GRAPHLODE_VLLM_API_KEY`) must be `>= 32` bytes of CSPRNG entropy (`openssl rand -hex 32`) and accepts a `<VAR>_FILE` path so secrets never live in plaintext environment variables.

2. **Provision Customer-CA Certificates (`./certs/`):**
   - `./certs/ca.crt` — Customer internal CA root certificate.
   - `./certs/db-server.crt` & `./certs/db-server.key` (`0600`, owned by UID `999` or readable by `postgres`) — Signed for `SAN=DNS:db-vlan`. Mounted `:ro` into `db-vlan`; `init_tls_and_config.sh` detects read-only certs and skips `chmod`/`chown`.
   - `./certs/workbench.crt` & `./certs/workbench.key` — LAN TLS cert for `ingress-tls-vlan` (Caddy, Apache-2.0, configured via [docker/caddy/Caddyfile.private-vlan.example](../docker/caddy/Caddyfile.private-vlan.example)).

3. **Apply the Official Override Template:**
   ```bash
   cp docker-compose.private-vlan.override.yml.example docker-compose.override.yml
   # Edit 10.10.20.10 -> Node 1's private VLAN interface IP (NEVER 0.0.0.0)
   ```
   Verify your host `nftables` / firewall restricts `graphlode_vlan_egress` strictly to:
   - Customer External-Odoo IP (`TCP/443`, `https://` enforced unless `GRAPHLODE_ALLOW_INSECURE_HTTP=1`)
   - Node 2 `vLLM` IP (private VLAN port)
   - Explicit `DROP` on `0.0.0.0/0` internet egress.

4. **Start & Verify:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.override.yml --profile private-vlan up -d
   docker compose --profile private-vlan ps
   docker compose --profile private-vlan logs --tail=50 migrator-vlan sandbox-vlan worker-vlan
   ```

### Multi-Tenant PostgreSQL Memory Sizing (`pgvector` HNSW + AGE)
- Default `docker/db/postgresql.conf` sets conservative defaults suitable for `<= 25` tenants on 8 vCPU / 32 GB RAM (`shm_size: 512m`).
- For `100–300` tenants (`> 50k` runbook/clause embeddings), increase `shm_size` in your override (e.g. `2g`–`4g`) and tune `shared_buffers` (~25% host RAM) and `maintenance_work_mem` (`512MB`–`1GB`) so HNSW graph builds stay in RAM without spilling to `tmpfs`.

---

## 3. Operator Identity, RBAC & Workbench Authentication

Workbench authentication (`ESC-05`) is decoupled from inter-service RPC authentication:

- **Named Operators (`GRAPHLODE_WORKBENCH_OPERATORS_JSON` / `*_FILE`):** JSON array of `{"username": "alice@msp.local", "password_sha256": "<64-hex>", "role": "SDM_ADMIN" | "AUDITOR"}`.
  - `SDM_ADMIN`: Full read + mutating Workbench access (agreements, riders, SOP predicates, triage resolution, undo, outbox drain). Server enforces `actor = identity.actor` on every mutation (ignoring client-supplied `actor` strings).
  - `AUDITOR`: Read-only access to Scorecards, QBR exports, Onboarding views, and Triage views (`403 Forbidden` on any mutating route).
- **Dedicated Session Signing Key:** Set `GRAPHLODE_WORKBENCH_SESSION_SECRET` (`>= 32` bytes) so Workbench cookie HMAC keys are independent of `GRAPHLODE_INTERNAL_RPC_TOKEN`. Set `GRAPHLODE_WORKBENCH_DISABLE_RPC_TOKEN_LOGIN=1` in production to reject legacy raw RPC-token browser logins.
- **Brute-Force Protection & DB-Backed Revocation:** `POST /rpc/v1/workbench/session` enforces per-IP sliding-window rate limiting (`429 Too Many Requests` + `Retry-After`). Session logouts write `jti` entries to `graphlode_ops.wb_revoked_sessions` and advance `graphlode_ops.wb_session_watermark`; session validation fails closed (`401`) if PostgreSQL is unreachable.

---

## 4. Schema & Function Upgrades (`graphlode-migrate`)

Migrations are packaged directly inside the `graphlode` wheel (`graphlode/_sql/migrations` and `graphlode/_sql/functions` — no host bind-mounts required).

1. **Take a verified pre-upgrade snapshot** (Section 5).
2. **Pin the target release tag:** Set `GRAPHLODE_VERSION=<new_tag>` in `.env` and build/load the new images.
3. **Run the migrator:**
   ```bash
   docker compose --profile private-vlan up --abort-on-container-exit migrator-vlan
   ```
   `graphlode-migrate` automatically:
   - Acquires a PostgreSQL session advisory lock (preventing concurrent migrator races).
   - Verifies SHA-256 checksums of every previously applied migration **before** executing any pending SQL.
   - Rejects **downgrades** (if the database contains migration versions absent from disk, migrator aborts with non-zero exit so an older container cannot silently corrupt a newer schema).
   - Applies pending `sql/migrations/*.sql` DDL with `SET LOCAL statement_timeout = '0'` and explicit `lock_timeout`.
   - Re-applies only changed repeatable `sql/functions/*.sql` modules tracked in `graphlode_ops.schema_functions`.
4. **Restart `sandbox-vlan` and `worker-vlan`:**
   ```bash
   docker compose --profile private-vlan up -d sandbox-vlan worker-vlan
   ```

---

## 5. Backup, Snapshot & Disaster Recovery (`backup_restore_verify.sh`)

[scripts/backup_restore_verify.sh](../scripts/backup_restore_verify.sh) provides three production-tested modes:

### Take an Atomic Verified Snapshot
```bash
./scripts/backup_restore_verify.sh --snapshot /var/backups/graphlode/snap-$(date -u +%Y%m%dT%H%M%SZ) \
  --db-container graphlode-db-vlan-1
```
Produces an atomic directory containing:
- `roles.sql` (`pg_dumpall --roles-only`)
- `graphlode.dump` (PostgreSQL custom-format archive)
- `SHA256SUMS` (verified before rename into place)

> **Encryption at Rest (CUEC):** Encrypt snapshot directories off-box using your organization's KMS / `age` / `gpg` key before transferring to immutable offsite storage.

### Restore onto a Fresh PostgreSQL 17 Container (with Collision-Safe Apache AGE OID Remap)
```bash
./scripts/backup_restore_verify.sh --restore /var/backups/graphlode/snap-20261215T120000Z \
  --db-container graphlode-db-vlan-1
```
`--restore` verifies `SHA256SUMS`, sets `statement_timeout = 0`, restores `roles.sql` + `graphlode.dump`, grants `graphlode_graph_writer` permissions, and executes two-phase collision-safe `ag_catalog.ag_label` / `ag_catalog.ag_graph` OID remapping across every tenant graph.

### Automated DR Drill (`--verify-roundtrip`)
Run quarterly (and in CI) to verify end-to-end backup, restore, Apache AGE graph traversal, `FORCE RLS`, and `GL001`–`GL010` trigger preservation inside a clean ephemeral `graphlode-db` + `graphlode-app` pair using [scripts/_backup_verify_runtime.py](../scripts/_backup_verify_runtime.py):
```bash
./scripts/backup_restore_verify.sh --verify-roundtrip
```

---

## 6. Secret Rotation Runbook

1. **Workbench Session Secret (`GRAPHLODE_WORKBENCH_SESSION_SECRET`):**
   - Generate a new 32-byte hex secret, update `.env` or secret file, and restart `sandbox-vlan`. All existing browser cookies immediately become invalid and SDMs re-authenticate.
2. **Internal RPC Token (`GRAPHLODE_INTERNAL_RPC_TOKEN`):**
   - Update `.env` or secret file and restart `sandbox-vlan` + any internal callers together during a brief maintenance window.
3. **Database Role Passwords (`POSTGRES_PASSWORD`, `GRAPHLODE_CONTROL_PASSWORD`, `GRAPHLODE_APP_PASSWORD`):**
   - Rotate role passwords inside PostgreSQL (`ALTER ROLE graphlode_app WITH PASSWORD '...';`, etc.) via `db-vlan`, immediately update `.env` / `*_FILE` secrets, and recreate `sandbox-vlan` and `worker-vlan`.
4. **TLS Certificates (`./certs/*.crt`, `./certs/*.key`):**
   - Replace files in `./certs/`, reload PostgreSQL (`SELECT pg_reload_conf();`) and restart `ingress-tls-vlan`.

---

## 7. Background Worker, Dead-Letter Recovery & Tenant Offboarding

### Outbox Worker (`worker-vlan` / `graphlode-worker`)
- Polls `graphlode_ops.outbox_queue` every `GRAPHLODE_WORKER_POLL_SECONDS` (default `5s`, batch `25`) across active tenants, claiming due rows with a `>= 45s` `IN_FLIGHT` lease (`>= 2x` Odoo RPC timeout) and bounded exponential retry backoff (`least(attempt_count, 10)`).
- Crash-interrupted `[60-Second Undo]` requests flag `IN_FLIGHT` rows as `UNDO_REQUESTED` so the worker reconciles `[graphlode-outbox:<id>]` against Odoo and posts deterministic retractions rather than leaking stale notes.

### Dead-Letter Inspection & Recovery
Items that exhaust retry attempts transition to `DEAD_LETTER`. Operators can inspect, requeue, or dismiss them via internal RPC (with `X-Graphlode-Internal-Token`):
- `GET /rpc/v1/sandbox/outbox/dead_letters?tenant_id=<tid>&limit=50`
- `POST /rpc/v1/sandbox/outbox/dead_letters/{outbox_id}/requeue`
- `POST /rpc/v1/sandbox/outbox/dead_letters/{outbox_id}/dismiss`

### Zero-SSH Tenant Offboarding
Remove a departed client's tenant graph, relational data, and all on-disk runtime artifacts (`.graphlode/skills/<tid>`, `.graphlode/runtime/trajectories/<tid>`, `.graphlode/runtime/outbox_spool/<tid>`, `.graphlode/runtime/staging_archives/<tid>` via `purge_tenant_runtime_artifacts`) cleanly via either:
- **CLI (on `worker-vlan`):**
  ```bash
  docker compose --profile private-vlan exec worker-vlan \
    graphlode-offboard <tenant_id>
  ```
- **Admin RPC (when `GRAPHLODE_CONTROL_DSN` is wired to an admin endpoint):**
  `POST /rpc/v1/admin/tenants/{tenant_id}/offboard` with optional confirmation payload `{"confirm_tenant_id": "<tenant_id>", "actor": "<operator>"}`.

---

## 8. Observability, Health Checks & Bounded Disk Storage

- **Structured JSON Logging:** `graphlode` emits single-line JSON logs to `stderr` (`ts`, `level`, `logger`, `event`, `request_id`, plus domain fields such as `tenant_id`, `actor`, `role`, `outbox_id`) without ever logging secret values or raw PII.
- **Request Correlation:** Every HTTP response carries `X-Request-ID`; unhandled server errors return sanitized JSON `500` responses referencing `request_id` (zero stack traces to clients). Transient lock/timeout DB errors (`55P03`, `40P01`, `57014`) return `503 Service Unavailable` with `Retry-After`.
- **Health Endpoints:**
  - `GET /healthz` — Unauthenticated liveness probe (`200 OK`).
  - `GET /rpc/v1/sandbox/health?tenant_id=<tid>&verify_chain=false` — Authenticated readiness/chain probe returning `503` on DB outage, `O(Delta)` checkpoint-anchored chain check by default (`verify_chain=true` for tail verification), and `last_outbox_error` filtered strictly to active `PENDING`/`DEAD_LETTER` items.
- **Bounded Disk Rotation:** `LocalSpoolTransport` and `TrajectorySink` use `fcntl.flock` cross-process file locking, looped `os.write`, and bounded file rotation (`GRAPHLODE_TRAJECTORY_MAX_BYTES` / `GRAPHLODE_TRAJECTORY_MAX_FILES` and `GRAPHLODE_OUTBOX_SPOOL_MAX_BYTES` / `GRAPHLODE_OUTBOX_SPOOL_MAX_FILES`) so runtime volumes cannot fill disks at 300+ tenants.

---

## 9. Customer Shared-Responsibility (`CUEC`) Matrix

| Control Domain | Graphlode Appliance Responsibility | Customer MSP / MSSP Responsibility (CUEC) |
| :--- | :--- | :--- |
| **Tenant Data Isolation** | `FORCE RLS` (`GL007`), per-tenant `ag_<tenant_id>` graphs, role separation (`app` vs `control` vs `graph_writer`). | Host OS hardening, disk encryption (LUKS/BitLocker/VPC KMS), restricted SSH/Docker daemon access. |
| **Network Isolation & Egress** | Core Compose `internal: true` (`0` host ports) & `archive-pov` `network_mode: "none"`; DNS-pinned SSRF & cleartext HTTP guards. | VLAN segmentation, host `nftables`/firewall allowlist on `graphlode_vlan_egress` blocking `0.0.0.0/0`, LAN TLS cert lifecycle. |
| **Authentication & RBAC** | `SDM_ADMIN`/`AUDITOR` RBAC, server-bound `actor`, login rate limits, DB-backed session revocation, `*_FILE` secret loading. | Strong `>= 32`-byte secret generation, operator onboarding/offboarding, scheduled credential rotation, MFA/VPN to LAN VLAN. |
| **Backup & Disaster Recovery** | Atomic `SHA256SUMS` `--snapshot`, collision-safe AGE OID-remapping `--restore`, `--verify-roundtrip` drill script. | Scheduled backup cron/timer, offsite encrypted snapshot storage, quarterly restore drills. |
| **External-Odoo Integrity** | `GL009` internal-only `mail.mt_note` enforcement, `fields_get` schema intersection, `IN_FLIGHT`/`UNDO_REQUESTED` crash recovery. | Scoped Odoo API service user with least-privilege ACLs (no portal invite or admin-install rights). |
| **Vulnerability & SBOM Hygiene** | `<25` pinned runtime packages, `--require-hashes` lockfile, `@sha256:` base images, `verify_sbom.sh` Trivy/Syft gates (`0` fixable HIGH/CRIT). | Timely deployment of Graphlode patch releases and host OS/Docker kernel security updates. |
