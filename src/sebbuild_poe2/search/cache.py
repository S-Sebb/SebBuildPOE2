"""Persistent code-versioned SQLite evaluation cache and incremental in-process caches."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import random
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Self

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import progression as prog

_PKG_DIR = Path(__file__).resolve().parents[1]


@functools.lru_cache(maxsize=1)
def code_version_hash() -> str:
    """Return a short SHA-256 digest covering all package sources, snapshots, and PoE2 data files."""
    return compute_code_version_hash(P.REPO_ROOT, pkg_dir=_PKG_DIR)


def _hash_file(h: Any, label: str, fp: Path) -> None:
    h.update(label.encode("utf-8"))
    h.update(b"\0")
    h.update(fp.read_bytes())
    h.update(b"\0")


def compute_code_version_hash(root: Path, *, pkg_dir: Path | None = None) -> str:
    """Compute a deterministic 20-hex SHA-256 fingerprint for all code and data under ``root``.

    Falls back to ``pkg_dir`` (the installed ``sebbuild_poe2`` package directory) when running
    from a non-editable install where ``root/src/sebbuild_poe2`` does not exist, always hashing
    actual file contents rather than filenames alone.
    """
    h = hashlib.sha256()
    ver_fp = root / "VERSION"
    if ver_fp.is_file():
        _hash_file(h, "VERSION", ver_fp)

    src_pkg = root / "src" / "sebbuild_poe2"
    code_root = src_pkg if src_pkg.is_dir() else (pkg_dir if (pkg_dir is not None and pkg_dir.is_dir()) else None)
    if code_root is not None:
        for fp in sorted(p for p in code_root.rglob("*.py") if p.is_file() and "__pycache__" not in p.parts):
            _hash_file(h, "pkg/" + fp.relative_to(code_root).as_posix(), fp)
        for rel_cpp in ("search/_tree_knapsack.cpp", "maa_sword/_impale_stream_accel.cpp", "invoker/_combat_accel.cpp"):
            cpp_fp = code_root / rel_cpp
            if cpp_fp.is_file():
                _hash_file(h, f"pkg/{rel_cpp}", cpp_fp)
        inv_dir = code_root / "invoker"
        if inv_dir.is_dir():
            for fp in sorted(inv_dir.glob("economy_snapshot_*.json")):
                if fp.is_file():
                    _hash_file(h, "pkg/" + fp.relative_to(code_root).as_posix(), fp)

    ref_dir = root / "data" / "reference"
    if ref_dir.is_dir():
        for fp in sorted(p for p in ref_dir.rglob("*") if p.is_file()):
            _hash_file(h, fp.relative_to(root).as_posix(), fp)

    poe2db_dir = root / "data" / "poe2db_1.0"
    if poe2db_dir.is_dir():
        for fp in sorted(p for p in poe2db_dir.rglob("*") if p.is_file() and p.suffix in (".txt", ".json")):
            _hash_file(h, fp.relative_to(root).as_posix(), fp)

    results_dir = root / "data" / "results"
    if results_dir.is_dir():
        for fp in sorted(results_dir.glob("*.json")):
            if fp.is_file():
                _hash_file(h, fp.relative_to(root).as_posix(), fp)

    return h.hexdigest()[:20]


def default_scratch_dir() -> Path:
    env = os.environ.get("SEBBUILD_SCRATCH_DIR")
    if env:
        return Path(env)
    return Path.home() / "scratch" / "SebBuildPOE2"


def default_cache_path() -> Path:
    env = os.environ.get("SEBBUILD_SEARCH_CACHE")
    if env:
        return Path(env)
    return default_scratch_dir() / "cache" / "eval_cache.sqlite"


def canonical_signature(payload: Mapping[str, Any], *, version: str | None = None) -> str:
    """Compute a deterministic SHA-256 key from a canonicalized candidate descriptor."""
    ver = version if version is not None else code_version_hash()
    blob = json.dumps({"v": ver, "p": payload}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("ascii")).hexdigest()


class EvalCache:
    """WAL-mode SQLite evaluation cache safe for concurrent multi-process reads/writes."""

    def __init__(self, db_path: Path | str | None = None, *, batch_size: int = 32) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_cache_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.batch_size = max(1, int(batch_size))
        self._mem: dict[str, dict[str, Any] | None] = {}
        self._pending: list[tuple[str, str, int, str, str]] = []
        self.hits = 0
        self.misses = 0
        self.version = code_version_hash()
        self._conn = self._open()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=60.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=60000;")
        for attempt in range(8):
            try:
                mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
                if not mode_row or str(mode_row[0]).lower() != "wal":
                    conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS evals (
                        sig TEXT PRIMARY KEY,
                        build TEXT NOT NULL,
                        stage INTEGER NOT NULL,
                        mode TEXT NOT NULL,
                        payload TEXT NOT NULL
                    )
                    """
                )
                return conn
            except sqlite3.OperationalError:
                if attempt == 7:
                    raise
                time.sleep(0.05 * (attempt + 1) + random.uniform(0.0, 0.05))
        return conn

    def get(self, sig: str) -> tuple[bool, dict[str, Any] | None]:
        """Return ``(found, value)``."""
        if sig in self._mem:
            self.hits += 1
            return True, self._mem[sig]
        row = self._conn.execute("SELECT payload FROM evals WHERE sig = ?", (sig,)).fetchone()
        if row is not None:
            val = json.loads(row[0])
            if len(self._mem) < 131072:
                self._mem[sig] = val
            self.hits += 1
            return True, val
        self.misses += 1
        return False, None

    def put(self, sig: str, build: str, stage: int, mode: str, value: dict[str, Any] | None) -> None:
        if len(self._mem) < 131072:
            self._mem[sig] = value
        self._pending.append((sig, build, int(stage), mode, json.dumps(value, separators=(",", ":"))))
        if len(self._pending) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._pending:
            return
        max_attempts = 6
        for attempt in range(max_attempts):
            try:
                self._conn.execute("BEGIN IMMEDIATE;")
                self._conn.executemany(
                    "INSERT OR REPLACE INTO evals (sig, build, stage, mode, payload) VALUES (?, ?, ?, ?, ?)",
                    self._pending,
                )
                self._conn.execute("COMMIT;")
                self._pending.clear()
                return
            except sqlite3.OperationalError as exc:
                try:
                    self._conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                msg = str(exc).lower()
                is_transient = "locked" in msg or "busy" in msg
                if not is_transient or attempt == max_attempts - 1:
                    raise
                time.sleep(0.05 * (attempt + 1) + random.uniform(0.0, 0.05))
            except sqlite3.Error:
                try:
                    self._conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise

    def close(self) -> None:
        self.flush()
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def stats(self) -> dict[str, Any]:
        tot = self.hits + self.misses
        return {
            "db_path": str(self.db_path),
            "version": self.version,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / tot, 4) if tot else 0.0,
        }


class IncrementalStatCache:
    """Cache additive node-stat aggregates and compute neighbor sums incrementally from deltas.

    Note: for bit-exact full simulation, always pass candidate node lists to the simulator directly;
    use this cache for fast analytic pre-screening and tree-stat heuristic deltas.
    """

    def __init__(self, node_stats: Mapping[str, Mapping[str, float]], *, max_entries: int = 8192) -> None:
        self._node_stats = node_stats
        self._max = max_entries
        self._cache: dict[frozenset[str], dict[str, float]] = {}

    def aggregate(self, nodes: frozenset[str], *, parent: frozenset[str] | None = None) -> dict[str, float]:
        hit = self._cache.get(nodes)
        if hit is not None:
            return hit
        if parent is not None and parent in self._cache:
            base = dict(self._cache[parent])
            for rem in parent - nodes:
                st = self._node_stats.get(rem)
                if st:
                    for k, v in st.items():
                        nv = base.get(k, 0.0) - float(v)
                        if abs(nv) < 1e-12:
                            base.pop(k, None)
                        else:
                            base[k] = nv
            for add in nodes - parent:
                st = self._node_stats.get(add)
                if st:
                    for k, v in st.items():
                        nv = base.get(k, 0.0) + float(v)
                        if abs(nv) < 1e-12:
                            base.pop(k, None)
                        else:
                            base[k] = nv
            out = base
        else:
            out = {}
            for nid in nodes:
                st = self._node_stats.get(nid)
                if st:
                    for k, v in st.items():
                        out[k] = out.get(k, 0.0) + float(v)
        if len(self._cache) >= self._max:
            self._cache.clear()
        self._cache[nodes] = out
        return out


class ConnectivityCache:
    """Bounded LRU cache for connectivity and cleanliness checks on a fixed passive graph."""

    def __init__(
        self,
        root: str,
        adj: Mapping[str, Iterable[str]],
        clean_fn: Callable[[frozenset[str]], bool] | None = None,
        *,
        maxsize: int = 65536,
    ) -> None:
        self._root = root
        self._adj = adj
        self._clean_fn = clean_fn
        self._conn_cached = functools.lru_cache(maxsize=maxsize)(self._is_conn)
        self._clean_cached = functools.lru_cache(maxsize=maxsize)(self._is_clean)

    def _is_conn(self, nodes: frozenset[str]) -> bool:
        return prog.verify_connected(nodes, self._root, self._adj)

    def _is_clean(self, nodes: frozenset[str]) -> bool:
        if self._clean_fn is None:
            return True
        return bool(self._clean_fn(nodes))

    def is_connected(self, nodes: Iterable[str]) -> bool:
        return self._conn_cached(frozenset(nodes))

    def is_clean(self, nodes: Iterable[str]) -> bool:
        return self._clean_cached(frozenset(nodes))
