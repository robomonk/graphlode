"""Lossless tenant-partitioned DFSDT JSONL trajectory sink and offboarding artifact purge."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import threading
from datetime import UTC
from pathlib import Path

from graphlode.sandbox.models import TrajectoryRecord
from graphlode.sandbox.outbox import validate_tenant_slug

_SEG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.(\d+)\.jsonl$")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(data)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("Short write (0 bytes) while appending trajectory record")
        written += n


class TrajectorySink:
    """Thread- & multi-process-safe per-tenant JSONL ring buffer for DFSDT episode trajectories."""

    def __init__(
        self,
        runtime_dir: Path,
        *,
        max_bytes_per_file: int | None = None,
        max_rotated_files_per_tenant: int | None = None,
    ) -> None:
        raw_mb = os.environ.get("GRAPHLODE_TRAJECTORY_MAX_BYTES", "").strip()
        raw_mf = os.environ.get("GRAPHLODE_TRAJECTORY_MAX_FILES", "").strip()
        eff_max_bytes = (
            max_bytes_per_file
            if max_bytes_per_file is not None
            else (int(raw_mb) if raw_mb else 16 * 1024 * 1024)
        )
        eff_max_files = (
            max_rotated_files_per_tenant
            if max_rotated_files_per_tenant is not None
            else (int(raw_mf) if raw_mf else 8)
        )
        if eff_max_bytes < 256:
            raise ValueError("max_bytes_per_file must be >= 256 bytes")
        if eff_max_files < 1:
            raise ValueError("max_rotated_files_per_tenant must be >= 1")
        self._runtime_dir = runtime_dir
        self._max_bytes = eff_max_bytes
        self._max_files = eff_max_files
        self._guard = threading.Lock()
        self._tenant_locks: dict[str, threading.Lock] = {}
        self._initialized_dirs: set[str] = set()

    @property
    def runtime_dir(self) -> Path:
        return self._runtime_dir

    def _lock_for(self, tenant_id: str) -> threading.Lock:
        with self._guard:
            lock = self._tenant_locks.get(tenant_id)
            if lock is None:
                lock = threading.Lock()
                self._tenant_locks[tenant_id] = lock
            return lock

    def _tenant_dir(self, tenant_id: str) -> Path:
        tid = validate_tenant_slug(tenant_id)
        return self._runtime_dir / ".graphlode" / "runtime" / "trajectories" / tid

    @staticmethod
    def _sort_key(path: Path) -> tuple[str, int, float]:
        m = _SEG_RE.match(path.name)
        if m:
            return (m.group(1), int(m.group(2)), 0.0)
        return ("0000-00-00", 0, path.stat().st_mtime)

    def _resolve_target_file(self, t_dir: Path, payload_len: int, date_str: str) -> Path:
        existing_today: list[tuple[int, Path]] = []
        for p in t_dir.glob(f"{date_str}.*.jsonl"):
            m = _SEG_RE.match(p.name)
            if m:
                existing_today.append((int(m.group(2)), p))

        if not existing_today:
            target = t_dir / f"{date_str}.0.jsonl"
        else:
            existing_today.sort(key=lambda item: item[0])
            last_seq, last_path = existing_today[-1]
            cur_size = last_path.stat().st_size if last_path.exists() else 0
            if cur_size > 0 and (cur_size + payload_len) > self._max_bytes:
                target = t_dir / f"{date_str}.{last_seq + 1}.jsonl"
            else:
                target = last_path
        return target

    def _prune_excess_files(self, t_dir: Path) -> None:
        all_files = sorted(t_dir.glob("*.jsonl"), key=self._sort_key)
        excess = len(all_files) - self._max_files
        if excess > 0:
            for stale in all_files[:excess]:
                stale.unlink(missing_ok=True)

    def append(self, record: TrajectoryRecord) -> Path:
        """Append a TrajectoryRecord atomically under the tenant's rotation lock."""
        tid = validate_tenant_slug(record.tenant_id)
        lock = self._lock_for(tid)
        line_bytes = (record.model_dump_json() + "\n").encode("utf-8")
        date_str = record.recorded_at.astimezone(UTC).strftime("%Y-%m-%d")

        with lock:
            t_dir = self._tenant_dir(tid)
            if tid not in self._initialized_dirs or not t_dir.exists():
                t_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(t_dir, 0o700)
                self._initialized_dirs.add(tid)

            lock_path = t_dir / ".trajectory.lock"
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                os.fchmod(lock_fd, 0o600)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                target = self._resolve_target_file(t_dir, len(line_bytes), date_str)
                is_new = not target.exists()

                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    if is_new:
                        os.fchmod(fd, 0o600)
                    _write_all(fd, line_bytes)
                    if record.committed:
                        os.fsync(fd)
                finally:
                    os.close(fd)

                if is_new:
                    self._prune_excess_files(t_dir)
                return target
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)

    def read_episode(self, tenant_id: str, episode_id: str) -> list[TrajectoryRecord]:
        """Read all retained TrajectoryRecord attempts for (tenant_id, episode_id)."""
        tid = validate_tenant_slug(tenant_id)
        lock = self._lock_for(tid)
        with lock:
            t_dir = self._tenant_dir(tid)
            if not t_dir.exists():
                return []
            matches: list[TrajectoryRecord] = []
            for fpath in sorted(t_dir.glob("*.jsonl"), key=self._sort_key):
                for raw_line in fpath.read_text(encoding="utf-8").splitlines():
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    rec = TrajectoryRecord.model_validate_json(stripped)
                    if rec.episode_id == episode_id:
                        matches.append(rec)
            matches.sort(key=lambda r: r.attempt_index)
            return matches


def purge_tenant_runtime_artifacts(runtime_dir: Path, tenant_id: str) -> None:
    """Erase trajectories, outbox_spool, staging_archives, and skills for an offboarded tenant."""
    tid = validate_tenant_slug(tenant_id)
    targets = (
        runtime_dir / ".graphlode" / "runtime" / "trajectories" / tid,
        runtime_dir / ".graphlode" / "runtime" / "outbox_spool" / tid,
        runtime_dir / ".graphlode" / "runtime" / "staging_archives" / tid,
        runtime_dir / ".graphlode" / "skills" / tid,
    )
    for path in targets:
        if path.exists():
            shutil.rmtree(path)
