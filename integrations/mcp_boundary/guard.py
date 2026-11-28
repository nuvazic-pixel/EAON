"""Strict, finite offline preflight; deliberately no subprocess/network launcher.

Path and handle checks reduce accidental reads during inspection. They do not
provide an OS boundary or defeat all concurrent Windows namespace changes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
from typing import Iterable, Mapping


class BoundaryError(ValueError):
    """Stable error code without embedding repository content or secret paths."""


_CAPABILITIES = frozenset({"read_file", "list_directory", "git_status", "git_diff", "graph_read"})
_KINDS = frozenset({"git", "filesystem", "everything", "memory"})
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_MAX_FILE = 16 * 1024 * 1024


def _fail(code: str) -> None:
    raise BoundaryError(code)


def validate_reference_version(kind: str, version: str) -> None:
    """Reject unverified/prerelease/date-ranked npm versions conservatively."""
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,2}\.[0-9]{1,2}", version):
        _fail("unsupported_reference_version")
    parts = tuple(map(int, version.split(".")))
    if kind == "git":
        try:
            parsed = date(*parts)
        except ValueError:
            _fail("unsupported_reference_version")
        if parsed < date(2026, 11, 18):
            _fail("reference_version_too_old")
    elif kind in {"filesystem", "everything", "memory"}:
        # Published date-style npm releases sort above 2.x but are not fixes.
        minimum = {"filesystem": (2, 4, 0), "everything": (2, 3, 1), "memory": (2, 2, 1)}[kind]
        if parts[0] >= 2000 or parts < minimum:
            _fail("reference_version_too_old")
    else:
        _fail("unsupported_server_kind")


@dataclass(frozen=True)
class CapabilityManifest:
    server_id: str
    server_kind: str
    reference_version: str
    allowed_roots: tuple[Path, ...]
    capabilities: frozenset[str]
    identity_label: str
    network: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.server_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", self.server_id):
            _fail("invalid_server_id")
        if self.server_kind not in _KINDS:
            _fail("unsupported_server_kind")
        validate_reference_version(self.server_kind, self.reference_version)
        if self.network is not False:
            _fail("network_forbidden")
        if not isinstance(self.identity_label, str) or not self.identity_label.strip() or len(self.identity_label) > 120:
            _fail("identity_label_required")
        if not isinstance(self.capabilities, frozenset) or not self.capabilities or not self.capabilities <= _CAPABILITIES:
            _fail("unsupported_capability")
        by_kind = {
            "git": {"git_status", "git_diff"},
            "filesystem": {"read_file", "list_directory"},
            "everything": {"read_file", "list_directory"},
            "memory": {"graph_read"},
        }
        if not self.capabilities <= by_kind[self.server_kind]:
            _fail("capability_kind_mismatch")
        if not isinstance(self.allowed_roots, tuple) or not 1 <= len(self.allowed_roots) <= 8:
            _fail("explicit_roots_required")
        for root in self.allowed_roots:
            if not isinstance(root, Path) or not root.is_absolute() or ".." in root.parts:
                _fail("absolute_roots_required")
            _plain_chain(root, directory=True)


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _plain(info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE:
        _fail("link_or_reparse_point")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        _fail("special_file_forbidden")
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        _fail("hardlink_forbidden")


def _plain_chain(path: Path, *, directory: bool = False) -> os.stat_result:
    """No resolve(): inspecting a link target would itself cross admission roots."""
    if not path.is_absolute() or ".." in path.parts:
        _fail("invalid_path")
    try:
        for parent in reversed(path.parents):
            _plain(parent.lstat())
        info = path.lstat()
        _plain(info)
    except OSError as exc:
        raise BoundaryError("unreadable_path") from exc
    if directory and not stat.S_ISDIR(info.st_mode):
        _fail("directory_required")
    return info


def _inside(path: Path, roots: tuple[Path, ...]) -> None:
    if not path.is_absolute() or ".." in path.parts or not any(path.is_relative_to(root) for root in roots):
        _fail("outside_allowed_roots")


def _checked_read(path: Path, *, limit: int) -> bytes:
    before = _plain_chain(path)
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        _fail("file_size_limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise BoundaryError("open_refused") from exc
    try:
        handle = os.fstat(fd)
        _plain(handle)
        if _identity(before) != _identity(handle) or _identity(_plain_chain(path)) != _identity(handle):
            _fail("path_changed")
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(fd, min(65536, limit + 1 - total))
            if not block:
                break
            total += len(block)
            if total > limit:
                _fail("file_size_limit")
            chunks.append(block)
        if _identity(os.fstat(fd)) != _identity(before) or _identity(_plain_chain(path)) != _identity(before):
            _fail("path_changed")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _safe_config(data: bytes) -> None:
    """Accept only a finite inert core config, not Git's rich include language."""
    try:
        content = data.decode("utf-8")
    except UnicodeError:
        _fail("unsupported_git_config")
    section = None
    permitted = {"repositoryformatversion": {"0"}, "bare": {"false"},
                 "filemode": {"true", "false"}, "logallrefupdates": {"true", "false"},
                 "ignorecase": {"true", "false"}, "precomposeunicode": {"true", "false"},
                 "protectntfs": {"true"}, "protecthfs": {"true"}}
    seen: set[str] = set()
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.lower() == "[core]":
            section = "core"
            continue
        if line.startswith("[") or section != "core" or "=" not in line:
            _fail("unsafe_git_config")
        key, value = (part.strip().lower() for part in line.split("=", 1))
        if key in seen or key not in permitted or value not in permitted[key]:
            _fail("unsafe_git_config")
        seen.add(key)


def _safe_index(data: bytes, *, max_entries: int) -> None:
    """Admit only bounded SHA1 index v2, no extensions, links or submodules."""
    if len(data) < 32 or data[:4] != b"DIRC":
        _fail("unsupported_git_index")
    version, count = struct.unpack("!II", data[4:12])
    if version != 2 or count > max_entries or hashlib.sha1(data[:-20]).digest() != data[-20:]:
        _fail("unsupported_git_index")
    offset = 12
    names: set[bytes] = set()
    for _ in range(count):
        start = offset
        if offset + 62 >= len(data) - 20:
            _fail("invalid_git_index")
        mode = struct.unpack("!I", data[offset + 24:offset + 28])[0]
        flags = struct.unpack("!H", data[offset + 60:offset + 62])[0]
        if mode not in {0o100644, 0o100755} or flags & 0xF000:
            _fail("unsafe_git_index_mode")
        end = data.find(b"\0", offset + 62, len(data) - 20)
        if end < 0:
            _fail("invalid_git_index")
        name = data[offset + 62:end]
        windows_reserved = {b"con", b"prn", b"aux", b"nul"} | {
            prefix + str(number).encode("ascii") for prefix in (b"com", b"lpt") for number in range(1, 10)
        }
        if (not name or len(name) > 4095 or (flags & 0xFFF) != min(len(name), 0xFFF)
                or name in names or b"\\" in name or b":" in name
                or any(c < 32 or c == 127 for c in name)
                or any(part in {b"", b".", b"..", b".git"} or part.endswith((b".", b" "))
                       or part.split(b".", 1)[0] in windows_reserved or b"~" in part
                       for part in name.lower().split(b"/"))):
            _fail("unsafe_git_index_path")
        names.add(name)
        offset = start + ((end + 1 - start + 7) // 8) * 8
        if offset > len(data) - 20 or any(data[end:offset]):
            _fail("invalid_git_index")
    if offset != len(data) - 20:
        _fail("git_index_extensions_forbidden")


@dataclass(frozen=True)
class RepositorySnapshot:
    root: Path
    digest: str
    entries: int
    root_identity: tuple[int, int, int, int]


def admit_repository(root: Path, manifest: CapabilityManifest, *, max_entries: int = 10000) -> RepositorySnapshot:
    """Inspect only. Never invoke Git, follow links, execute hooks or alter files.

    Normal repositories with remote config/hooks/index extensions are rejected:
    this deliberately strict policy needs a separately prepared clean snapshot.
    """
    if type(max_entries) is not int or not 1 <= max_entries <= 100000:
        _fail("invalid_entry_limit")
    _inside(root, manifest.allowed_roots)
    root_info = _plain_chain(root, directory=True)
    git_dir = root / ".git"
    _plain_chain(git_dir, directory=True)  # no .git indirection/worktree checkout
    forbidden = {"alternates", "http-alternates", "commondir", "gitdir", "worktrees", "modules"}
    digest = hashlib.sha256()
    entries = 0
    stack = [root]
    while stack:
        current = stack.pop()
        directory_info = _plain_chain(current, directory=True)
        try:
            children = []
            with os.scandir(current) as iterator:
                for entry in iterator:
                    entries += 1
                    if entries > max_entries:
                        _fail("repository_entry_limit")
                    children.append(entry)
            children.sort(key=lambda entry: entry.name)
        except OSError as exc:
            raise BoundaryError("unreadable_directory") from exc
        if _identity(_plain_chain(current, directory=True)) != _identity(directory_info):
            _fail("path_changed")
        for entry in children:
            path = Path(entry.path)
            info = _plain_chain(path)
            relative = path.relative_to(root)
            parts = relative.parts
            if entry.name == ".gitmodules" or (entry.name == ".git" and path != git_dir):
                _fail("nested_repository_or_submodule")
            if parts[0] == ".git":
                if entry.name in forbidden or (len(parts) >= 2 and parts[1] == "hooks" and stat.S_ISREG(info.st_mode)):
                    _fail("unsafe_git_metadata")
                if entry.name == "config" and path != git_dir / "config":
                    _fail("unsafe_git_config")
            digest.update(str(relative).encode("utf-8", "surrogatepass"))
            digest.update(repr(_identity(info)).encode("ascii"))
            if stat.S_ISDIR(info.st_mode):
                stack.append(path)
    config = git_dir / "config"
    if config.exists():
        data = _checked_read(config, limit=65536)
        _safe_config(data)
        digest.update(data)
    index = git_dir / "index"
    if index.exists():
        data = _checked_read(index, limit=_MAX_FILE)
        _safe_index(data, max_entries=max_entries)
        digest.update(data)
    if _identity(_plain_chain(root, directory=True)) != _identity(root_info):
        _fail("path_changed")
    return RepositorySnapshot(root, digest.hexdigest(), entries, _identity(root_info))


@dataclass(frozen=True)
class LaunchSpec:
    executable: Path
    executable_sha256: str
    arguments: tuple[str, ...]
    cwd: Path
    environment: tuple[tuple[str, str], ...]
    manifest: CapabilityManifest
    execution_allowed: bool = field(default=False, init=False)
    isolation_requirements: tuple[str, ...] = field(default=(
        "externally_attested_separate_os_identity",
        "externally_attested_filesystem_confinement",
        "externally_attested_hard_network_denial",
    ), init=False)


def build_launch_spec(manifest: CapabilityManifest, *, trusted_executable: Path,
                      expected_sha256: str, cwd: Path,
                      environment: Mapping[str, str]) -> LaunchSpec:
    """Produce a reviewable proposal only. A pinned binary is not an OS sandbox."""
    _inside(cwd, manifest.allowed_roots)
    _plain_chain(cwd, directory=True)
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        _fail("pinned_executable_hash_required")
    actual_hash = hashlib.sha256(_checked_read(trusted_executable, limit=128 * 1024 * 1024)).hexdigest()
    if actual_hash != expected_sha256:
        _fail("executable_hash_mismatch")
    # Do not inherit PATH, HOME, PYTHONPATH, GIT_*, proxy vars or config overrides.
    # This is an explicit environment, never merged with os.environ.
    clean: dict[str, str] = {}
    for key in ("SystemRoot", "WINDIR", "LANG"):
        if key in environment:
            value = environment[key]
            if not isinstance(value, str) or "\0" in value or len(value) > 4096:
                _fail("invalid_environment")
            clean[key] = value
    clean.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": os.devnull,
                  "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "0",
                  "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                  "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "PAGER": "cat",
                  "PYTHONNOUSERSITE": "1"})
    args = (("--repository", str(cwd)) if manifest.server_kind == "git" else
            tuple(str(root) for root in manifest.allowed_roots) if manifest.server_kind == "filesystem" else ())
    return LaunchSpec(trusted_executable, actual_hash, args, cwd, tuple(sorted(clean.items())), manifest)


def require_real_execution(spec: LaunchSpec) -> None:
    """No boolean, identity label or fabricated attestation enables execution."""
    _fail("real_execution_unsupported_external_isolation_required")


@dataclass(frozen=True)
class GraphLimits:
    max_nodes: int = 1000
    max_edges: int = 4000
    max_input_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        for value, ceiling in ((self.max_nodes, 100000), (self.max_edges, 1000000),
                               (self.max_input_bytes, 16 * 1024 * 1024)):
            if type(value) is not int or not 1 <= value <= ceiling:
                _fail("invalid_graph_limit")


def _measure_json(value: object, remaining: int, *, depth: int = 0,
                  active: set[int] | None = None) -> int:
    """Bound plain JSON before copying/encoding a potentially hostile object."""
    if depth > 32:
        _fail("graph_nesting_limit")
    if remaining < 1:
        _fail("graph_input_size_limit")
    kind = type(value)
    if value is None or kind is bool:
        size = len("null" if value is None else str(value).lower())
    elif kind is str:
        if len(value) > remaining:
            _fail("graph_input_size_limit")
        size = len(json.dumps(value, ensure_ascii=True))
    elif kind is int:
        # Avoid expensive conversion of an attacker-supplied enormous integer.
        if value.bit_length() > min(14000, remaining * 4):
            _fail("graph_input_size_limit")
        size = len(str(value))
    elif kind is float:
        if not math.isfinite(value):
            _fail("invalid_graph_value")
        size = len(json.dumps(value, allow_nan=False))
    elif kind in {dict, list}:
        active = set() if active is None else active
        marker = id(value)
        if marker in active:
            _fail("invalid_graph_value")
        # Commas plus delimiters provide a lower bound before iteration.
        size = 2 + max(0, len(value) - 1)
        if size > remaining:
            _fail("graph_input_size_limit")
        active.add(marker)
        try:
            if kind is dict:
                for key, item in value.items():
                    if type(key) is not str:
                        _fail("invalid_graph_value")
                    size += _measure_json(key, remaining - size, depth=depth + 1, active=active) + 1
                    size += _measure_json(item, remaining - size, depth=depth + 1, active=active)
            else:
                for item in value:
                    size += _measure_json(item, remaining - size, depth=depth + 1, active=active)
        finally:
            active.remove(marker)
    else:
        _fail("invalid_graph_value")
    if size > remaining:
        _fail("graph_input_size_limit")
    return size


def validate_graph(nodes: Iterable[Mapping[str, object]], edges: Iterable[Mapping[str, object]],
                   limits: GraphLimits = GraphLimits()) -> dict[str, list[dict[str, object]]]:
    """Validate a bounded complete graph, consuming generators only to the limit."""
    node_list: list[dict[str, object]] = []
    edge_list: list[dict[str, object]] = []
    ids: set[str] = set()
    total = len(b'{"nodes":[],"edges":[]}')
    for source, target, maximum in ((nodes, node_list, limits.max_nodes), (edges, edge_list, limits.max_edges)):
        for item in source:
            if len(target) >= maximum:
                _fail("graph_count_limit")
            # Plain dicts only: arbitrary Mapping.items() may never terminate.
            if type(item) is not dict:
                _fail("invalid_graph_item")
            _measure_json(item, limits.max_input_bytes - total)
            record = dict(item)
            try:
                encoded = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError, RecursionError):
                _fail("invalid_graph_value")
            total += len(encoded.encode("utf-8")) + 1
            if total > limits.max_input_bytes:
                _fail("graph_input_size_limit")
            # The admitted graph must not share nested containers with input.
            target.append(json.loads(encoded))
    for node in node_list:
        identifier = node.get("id")
        if not isinstance(identifier, str) or not identifier or len(identifier) > 200 or identifier in ids:
            _fail("invalid_or_duplicate_node")
        ids.add(identifier)
    seen_edges: set[tuple[str, str]] = set()
    for edge in edge_list:
        source, target = edge.get("source"), edge.get("target")
        if not isinstance(source, str) or not isinstance(target, str) or source not in ids or target not in ids:
            _fail("dangling_graph_edge")
        pair = source, target
        if pair in seen_edges:
            _fail("duplicate_graph_edge")
        seen_edges.add(pair)
    return {"nodes": node_list, "edges": edge_list}


def admit_graph_update(existing: Mapping[str, Iterable[Mapping[str, object]]], *,
                       nodes: Iterable[Mapping[str, object]] = (), edges: Iterable[Mapping[str, object]] = (),
                       limits: GraphLimits = GraphLimits()) -> dict[str, list[dict[str, object]]]:
    from itertools import chain
    return validate_graph(chain(existing.get("nodes", ()), nodes),
                          chain(existing.get("edges", ()), edges), limits)
