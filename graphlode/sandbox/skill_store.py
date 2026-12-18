"""Zero-git plain-text .graphlode/skills/<tenant_id>/<rule_slug>.md projection & DB reconciler."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict

from graphlode.db.errors import map_psycopg_error
from graphlode.sandbox.models import CandidateRuleSpec
from graphlode.sandbox.outbox import validate_tenant_slug

_RULE_SLUG_RE = re.compile(r"^[a-z0-9_]{3,64}$")
_SPEC_BEGIN = "<!-- graphlode:rule_spec:begin -->"
_SPEC_END = "<!-- graphlode:rule_spec:end -->"


class ProjectedSkill(BaseModel):
    """Parsed and SHA-256-verified on-disk skill projection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    rule_slug: str
    entity_uid: UUID
    revision_sha256: str
    schema_version: str
    markdown_doc: str
    rule_spec: CandidateRuleSpec
    path: Path


def _validate_rule_slug(rule_slug: str) -> str:
    if not _RULE_SLUG_RE.match(rule_slug):
        raise ValueError(f"Invalid rule_slug {rule_slug!r}: must match ^[a-z0-9_]{{3,64}}$")
    return rule_slug


def compute_rule_revision_sha256(rule: CandidateRuleSpec) -> str:
    """Compute content-addressed SHA-256 digest of a CandidateRuleSpec (entity_uid-independent)."""
    canonical = {
        "markdown_doc": rule.markdown_doc,
        "rule_slug": rule.rule_slug,
        "rule_spec": rule.model_dump(mode="json", exclude={"markdown_doc"}),
        "schema_version": rule.schema_version,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def parse_rule_from_domain_payload(
    payload: dict[str, Any],
    *,
    schema_version: str = "1.0.0",
    fallback_slug: str | None = None,
) -> CandidateRuleSpec:
    """Reconstruct CandidateRuleSpec from a domain_entities.canonical_payload JSON object."""
    raw_spec = payload.get("rule_spec")
    if isinstance(raw_spec, dict):
        merged: dict[str, Any] = dict(raw_spec)
        merged["markdown_doc"] = str(payload.get("markdown_doc", merged.get("markdown_doc", "")))
        merged.setdefault("schema_version", schema_version)
        if fallback_slug is not None:
            merged.setdefault("rule_slug", fallback_slug)
        return CandidateRuleSpec.model_validate(merged)

    direct = dict(payload)
    direct.setdefault("schema_version", schema_version)
    if fallback_slug is not None:
        direct.setdefault("rule_slug", fallback_slug)
    return CandidateRuleSpec.model_validate(direct)


class SkillProjectionStore:
    """Projects DB-authoritative rule_revision rows to .graphlode/skills/<tenant_id>/<slug>.md."""

    def __init__(self, runtime_dir: Path) -> None:
        self._runtime_dir = runtime_dir
        self._locks_guard = threading.Lock()
        self._path_locks: dict[tuple[str, str], threading.Lock] = {}

    def _get_path_lock(self, tenant_id: str, rule_slug: str) -> threading.Lock:
        key = (tenant_id, rule_slug)
        with self._locks_guard:
            lock = self._path_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._path_locks[key] = lock
            return lock

    @property
    def runtime_dir(self) -> Path:
        return self._runtime_dir

    def tenant_skills_dir(self, tenant_id: str) -> Path:
        tid = validate_tenant_slug(tenant_id)
        return self._runtime_dir / ".graphlode" / "skills" / tid

    def skill_path(self, tenant_id: str, rule_slug: str) -> Path:
        tid = validate_tenant_slug(tenant_id)
        slug = _validate_rule_slug(rule_slug)
        return self._runtime_dir / ".graphlode" / "skills" / tid / f"{slug}.md"

    @staticmethod
    def _render_markdown(
        *,
        entity_uid: UUID,
        rule: CandidateRuleSpec,
        revision_sha256: str,
    ) -> str:
        spec_dict = rule.model_dump(mode="json", exclude={"markdown_doc"})
        spec_json = json.dumps(spec_dict, indent=2, sort_keys=True)
        return (
            "---\n"
            f"rule_slug: {rule.rule_slug}\n"
            f"entity_uid: {entity_uid}\n"
            f"revision_sha256: {revision_sha256}\n"
            f"schema_version: {rule.schema_version}\n"
            "---\n\n"
            f"{rule.markdown_doc}\n"
            f"{_SPEC_BEGIN}\n"
            "```json\n"
            f"{spec_json}\n"
            "```\n"
            f"{_SPEC_END}\n"
        )

    def project_skill_md(
        self,
        *,
        tenant_id: str,
        entity_uid: UUID,
        rule: CandidateRuleSpec,
        revision_sha256: str | None = None,
    ) -> Path:
        """Atomically materialize <rule_slug>.md (0600) inside a 0700 tenant skill directory."""
        tid = validate_tenant_slug(tenant_id)
        _validate_rule_slug(rule.rule_slug)
        computed_sha = compute_rule_revision_sha256(rule)
        if revision_sha256 is not None and revision_sha256 != computed_sha:
            raise ValueError(
                f"Provided revision_sha256 {revision_sha256} != computed {computed_sha}"
            )

        t_dir = self.tenant_skills_dir(tid)
        t_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(t_dir, 0o700)

        target = t_dir / f"{rule.rule_slug}.md"
        rendered = self._render_markdown(
            entity_uid=entity_uid,
            rule=rule,
            revision_sha256=computed_sha,
        ).encode("utf-8")

        with self._get_path_lock(tid, rule.rule_slug):
            tmp_file = t_dir / f".{rule.rule_slug}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(tmp_file, flags, 0o600)
            try:
                os.fchmod(fd, 0o600)
                view = memoryview(rendered)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write while materializing skill projection")
                    written += n
                os.fsync(fd)
            except Exception:
                os.close(fd)
                tmp_file.unlink(missing_ok=True)
                raise
            else:
                os.close(fd)

            os.replace(tmp_file, target)
            os.chmod(target, 0o600)
        return target

    def project_brain_markdown(self, tenant_id: str, markdown: str) -> Path:
        """Atomically materialize `<skills>/<tenant_id>/brain/company_brain_skill.md` (0600)."""
        tid = validate_tenant_slug(tenant_id)
        t_dir = self.tenant_skills_dir(tid)
        t_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(t_dir, 0o700)
        brain_dir = t_dir / "brain"
        brain_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(brain_dir, 0o700)

        target = brain_dir / "company_brain_skill.md"
        rendered = markdown.encode("utf-8")
        with self._get_path_lock(tid, "__company_brain__"):
            tmp_file = brain_dir / f".company_brain_skill.{os.getpid()}.{secrets.token_hex(8)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(tmp_file, flags, 0o600)
            try:
                os.fchmod(fd, 0o600)
                view = memoryview(rendered)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write while materializing brain skill projection")
                    written += n
                os.fsync(fd)
            except BaseException:
                os.close(fd)
                tmp_file.unlink(missing_ok=True)
                raise
            else:
                os.close(fd)

            os.replace(tmp_file, target)
            os.chmod(target, 0o600)
        return target

    def remove_skill_md(self, tenant_id: str, rule_slug: str) -> bool:
        """Remove a projected <rule_slug>.md file if present."""
        tid = validate_tenant_slug(tenant_id)
        slug = _validate_rule_slug(rule_slug)
        path = self.skill_path(tid, slug)
        with self._get_path_lock(tid, slug):
            if path.exists():
                path.unlink(missing_ok=True)
                return True
        return False

    def read_projected_skill(self, tenant_id: str, rule_slug: str) -> ProjectedSkill | None:
        """Read and verify SHA-256 integrity of a projected <rule_slug>.md file."""
        tid = validate_tenant_slug(tenant_id)
        slug = _validate_rule_slug(rule_slug)
        path = self.skill_path(tid, slug)
        if not path.exists():
            return None

        raw = path.read_text(encoding="utf-8")
        if not raw.startswith("---\n"):
            raise ValueError(f"Corrupt skill markdown frontmatter in {path}")
        fm_end = raw.find("\n---\n\n", 4)
        if fm_end == -1:
            raise ValueError(f"Missing closing frontmatter delimiter in {path}")

        headers: dict[str, str] = {}
        for line in raw[4:fm_end].splitlines():
            if ":" not in line:
                raise ValueError(f"Malformed frontmatter line in {path}: {line!r}")
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()

        body = raw[fm_end + len("\n---\n\n") :]
        begin_marker = f"\n{_SPEC_BEGIN}\n```json\n"
        end_marker = f"\n```\n{_SPEC_END}\n"
        b_idx = body.find(begin_marker)
        e_idx = body.rfind(end_marker)
        if b_idx == -1 or e_idx == -1 or e_idx < b_idx:
            raise ValueError(f"Missing rule_spec JSON block in {path}")

        markdown_doc = body[:b_idx]
        spec_raw = body[b_idx + len(begin_marker) : e_idx]
        spec_obj = json.loads(spec_raw)
        if not isinstance(spec_obj, dict):
            raise ValueError(f"Expected JSON object in rule_spec block of {path}")

        spec_obj["markdown_doc"] = markdown_doc
        rule = CandidateRuleSpec.model_validate(spec_obj)
        actual_sha = compute_rule_revision_sha256(rule)

        header_sha = headers.get("revision_sha256", "")
        header_slug = headers.get("rule_slug", "")
        header_ver = headers.get("schema_version", "")
        header_uid = UUID(headers["entity_uid"])
        if actual_sha != header_sha or rule.rule_slug != slug or header_slug != slug:
            raise ValueError(
                f"Skill projection revision_sha256 mismatch for {slug}: "
                f"header={header_sha} actual={actual_sha}"
            )
        if header_ver != rule.schema_version:
            raise ValueError(
                f"Skill projection schema_version mismatch for {slug}: "
                f"header={header_ver} actual={rule.schema_version}"
            )

        return ProjectedSkill(
            tenant_id=tid,
            rule_slug=slug,
            entity_uid=header_uid,
            revision_sha256=actual_sha,
            schema_version=rule.schema_version,
            markdown_doc=markdown_doc,
            rule_spec=rule,
            path=path,
        )

    def reconcile_tenant_skills(
        self,
        conn: psycopg.Connection[Any],
        tenant_id: str,
    ) -> list[Path]:
        """Regenerate active tenant .md projections from domain_entities and prune stale ones."""
        tid = validate_tenant_slug(tenant_id)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT entity_uid, external_entity_ref, schema_version, canonical_payload
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND entity_type = 'rule_revision'
                       AND tx_superseded_at IS NULL
                     ORDER BY external_entity_ref ASC;
                    """,
                    (tid,),
                )
                rows = cur.fetchall()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        active_paths: list[Path] = []
        active_slugs: set[str] = set()

        for raw_uid, raw_slug, raw_ver, raw_payload in rows:
            ent_uid = raw_uid if isinstance(raw_uid, UUID) else UUID(str(raw_uid))
            slug = str(raw_slug)
            ver = str(raw_ver)
            payload: dict[str, Any] = (
                raw_payload if isinstance(raw_payload, dict) else json.loads(str(raw_payload))
            )
            rule = parse_rule_from_domain_payload(
                payload,
                schema_version=ver,
                fallback_slug=slug,
            )
            expected_sha = compute_rule_revision_sha256(rule)
            active_slugs.add(rule.rule_slug)

            needs_write = True
            try:
                existing = self.read_projected_skill(tid, rule.rule_slug)
                if (
                    existing is not None
                    and existing.entity_uid == ent_uid
                    and existing.revision_sha256 == expected_sha
                ):
                    needs_write = False
            except ValueError:
                needs_write = True

            if needs_write:
                written = self.project_skill_md(
                    tenant_id=tid,
                    entity_uid=ent_uid,
                    rule=rule,
                    revision_sha256=expected_sha,
                )
                active_paths.append(written)
            else:
                active_paths.append(self.skill_path(tid, rule.rule_slug))

        t_dir = self.tenant_skills_dir(tid)
        if t_dir.exists():
            for md_file in sorted(t_dir.glob("*.md")):
                if md_file.stem not in active_slugs:
                    md_file.unlink(missing_ok=True)

        return active_paths

    def get_active_skill(
        self,
        conn: psycopg.Connection[Any],
        tenant_id: str,
        rule_slug: str,
    ) -> ProjectedSkill | None:
        """Fetch active skill for (tenant_id, rule_slug), healing missing/tampered .md lazily."""
        tid = validate_tenant_slug(tenant_id)
        slug = _validate_rule_slug(rule_slug)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT entity_uid, schema_version, canonical_payload
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND entity_type = 'rule_revision'
                       AND external_entity_ref = %s
                       AND tx_superseded_at IS NULL
                     LIMIT 1;
                    """,
                    (tid, slug),
                )
                row = cur.fetchone()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        if row is None:
            self.remove_skill_md(tid, slug)
            return None

        ent_uid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
        ver = str(row[1])
        payload: dict[str, Any] = row[2] if isinstance(row[2], dict) else json.loads(str(row[2]))
        rule = parse_rule_from_domain_payload(payload, schema_version=ver, fallback_slug=slug)
        expected_sha = compute_rule_revision_sha256(rule)

        try:
            projected = self.read_projected_skill(tid, slug)
            if (
                projected is not None
                and projected.entity_uid == ent_uid
                and projected.revision_sha256 == expected_sha
            ):
                return projected
        except ValueError:
            pass

        self.project_skill_md(
            tenant_id=tid,
            entity_uid=ent_uid,
            rule=rule,
            revision_sha256=expected_sha,
        )
        healed = self.read_projected_skill(tid, slug)
        assert healed is not None
        return healed
