# Graphlode Design Documents Sitemap

| Document | Date | Author | Status | Components | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [01_substrate_and_ledger.md](./01_substrate_and_ledger.md) | 2026-12-08 | rsabawi | Approved | `graphlode-db`, `docker-compose`, `sql/migrations`, `graphlode/db`, `scripts` | Sovereign PostgreSQL 17 substrate (`Apache AGE v1.7.0` + `pgvector v0.8.0` & `btree_gist` in `extensions`), profile-scoped Compose isolation (`archive-pov` Unix-socket `network_mode: "none"` / `private-vlan` `internal: true`), 4-role privilege split (`graphlode_control`), 6 `FORCE RLS` tables, per-tenant `ag_<tenant_id>` graphs via UUID-nonce `exec_cypher`, `GL001`–`GL008` conservation triggers, ANZ/UAE/KSA `STABLE` SQL calendars, and zero-ORM `psycopg3` migrations. |
