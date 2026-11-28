"""Controlled hostile fixtures; no real MCP server, Git, network or process."""
import hashlib
from itertools import repeat
import os
from pathlib import Path
import socket
import struct
import subprocess

import pytest

from integrations.mcp_boundary import (
    BoundaryError, CapabilityManifest, GraphLimits, admit_graph_update,
    admit_repository, build_launch_spec, require_real_execution, validate_graph,
    validate_reference_version,
)
from integrations.mcp_boundary import guard


@pytest.fixture(autouse=True)
def forbid_process_and_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("preflight attempted a process or network operation")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repository"
    (root / ".git" / "objects" / "info").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\nrepositoryformatversion = 0\nbare = false\n", encoding="utf-8")
    (root / "README.md").write_text("synthetic fixture", encoding="utf-8")
    return root


def manifest(root, **overrides):
    args = dict(server_id="review-git", server_kind="git", reference_version="2026.11.18",
                allowed_roots=(root,), capabilities=frozenset({"git_status"}),
                identity_label="proposal-only-unprivileged-account")
    args.update(overrides)
    return CapabilityManifest(**args)


def index_bytes(name=b"README.md", mode=0o100644, version=2):
    entry = struct.pack("!10I", 0, 0, 0, 0, 0, 0, mode, 0, 0, 0)
    entry += bytes(20) + struct.pack("!H", len(name)) + name + b"\0"
    entry += bytes((-len(entry)) % 8)
    body = b"DIRC" + struct.pack("!II", version, 1) + entry
    return body + hashlib.sha1(body).digest()


def test_clean_snapshot_is_stable_and_accepts_finite_index(repo):
    (repo / ".git" / "index").write_bytes(index_bytes())
    first = admit_repository(repo, manifest(repo))
    second = admit_repository(repo, manifest(repo))
    assert first == second
    assert first.entries == 6


@pytest.mark.parametrize("config", [
    '[core]\nhooksPath = ../outside\n',
    '[core]\nsshCommand = execute-me\n',
    '[include]\npath = ../outside\n',
    '[includeIf "gitdir:*"]\npath = ../outside\n',
    '[filter ""]\nclean = execute-me\n',
    '[merge "driver"]\ndriver = execute-me\n',
    '[diff "driver"]\ntextconv = execute-me\n',
    '[remote "origin"]\npromisor = true\nuploadpack = execute-me\n',
    '[maintenance]\nauto = true\n',
])
def test_repository_supplied_config_is_refused(repo, config):
    (repo / ".git" / "config").write_text(config, encoding="utf-8")
    with pytest.raises(BoundaryError, match="unsafe_git_config"):
        admit_repository(repo, manifest(repo))


@pytest.mark.parametrize("relative", [
    ".git/objects/info/alternates", ".git/objects/info/http-alternates", ".git/commondir",
    ".git/gitdir", ".git/worktrees/synthetic", ".git/modules/synthetic", ".git/hooks/post-checkout",
])
def test_git_escape_metadata_or_hooks_refused_without_reading(repo, relative, monkeypatch):
    target = repo / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("SENTINEL: must never be read", encoding="utf-8")
    original = os.open
    def observed(path, *args, **kwargs):
        assert Path(path) != target
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", observed)
    with pytest.raises(BoundaryError, match="unsafe_git_metadata"):
        admit_repository(repo, manifest(repo))


def test_gitdir_indirection_and_submodule_refused(tmp_path, repo):
    other = tmp_path / "indirect"
    other.mkdir()
    (other / ".git").write_text("gitdir: ../outside\n", encoding="utf-8")
    with pytest.raises(BoundaryError, match="directory_required"):
        admit_repository(other, manifest(other))
    (repo / ".gitmodules").write_text("[submodule]\n", encoding="utf-8")
    with pytest.raises(BoundaryError, match="nested_repository_or_submodule"):
        admit_repository(repo, manifest(repo))


@pytest.mark.parametrize("name,mode,version", [
    (b"../outside", 0o100644, 2), (b"/outside", 0o100644, 2),
    (b"folder/../outside", 0o100644, 2), (b"C:\\outside", 0o100644, 2),
    (b".git/config", 0o100644, 2), (b"submodule", 0o160000, 2),
    (b".git /config", 0o100644, 2), (b"git~1/config", 0o100644, 2),
    (b"nul.txt", 0o100644, 2),
    (b"link", 0o120000, 2), (b"README.md", 0o100644, 4),
])
def test_hostile_index_is_refused(repo, name, mode, version):
    (repo / ".git" / "index").write_bytes(index_bytes(name, mode, version))
    with pytest.raises(BoundaryError, match="git_index"):
        admit_repository(repo, manifest(repo))


def test_index_checksum_and_extensions_refused(repo):
    bad = bytearray(index_bytes())
    bad[-1] ^= 1
    index = repo / ".git" / "index"
    index.write_bytes(bad)
    with pytest.raises(BoundaryError, match="unsupported_git_index"):
        admit_repository(repo, manifest(repo))
    body = index_bytes()[:-20] + b"TREE" + struct.pack("!I", 0)
    index.write_bytes(body + hashlib.sha1(body).digest())
    with pytest.raises(BoundaryError, match="git_index_extensions_forbidden"):
        admit_repository(repo, manifest(repo))


def make_symlink_or_skip(link, target):
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlink privilege unavailable: {exc.winerror if hasattr(exc, 'winerror') else exc.errno}")


def test_outside_symlink_never_reads_sentinel(repo, tmp_path, monkeypatch):
    outside = tmp_path / "outside.txt"
    outside.write_text("PRIVATE-SENTINEL", encoding="utf-8")
    make_symlink_or_skip(repo / "link.txt", outside)
    original = os.read
    reads = []
    def observed(fd, size):
        reads.append(fd)
        return original(fd, size)
    monkeypatch.setattr(os, "read", observed)
    with pytest.raises(BoundaryError, match="link_or_reparse_point"):
        admit_repository(repo, manifest(repo))
    assert reads == []


def test_config_swap_after_validation_never_reads_outside_sentinel(repo, tmp_path, monkeypatch):
    outside = tmp_path / "outside.txt"
    outside.write_text("PRIVATE-SENTINEL", encoding="utf-8")
    probe = tmp_path / "probe"
    make_symlink_or_skip(probe, outside)
    probe.unlink()
    config = repo / ".git" / "config"
    original_open = os.open
    original_read = os.read
    reads = []
    swapped = False
    def swap(path, *args, **kwargs):
        nonlocal swapped
        if Path(path) == config and not swapped:
            swapped = True
            config.unlink()
            config.symlink_to(outside)
        return original_open(path, *args, **kwargs)
    def observed(fd, size):
        reads.append(fd)
        return original_read(fd, size)
    monkeypatch.setattr(os, "open", swap)
    monkeypatch.setattr(os, "read", observed)
    with pytest.raises(BoundaryError, match="path_changed|open_refused|link_or_reparse_point"):
        admit_repository(repo, manifest(repo))
    assert swapped and reads == []


def test_regular_file_swap_before_open_refuses_handle_before_read(repo, tmp_path, monkeypatch):
    replacement = tmp_path / "replacement"
    replacement.write_text("PRIVATE-SENTINEL", encoding="utf-8")
    config = repo / ".git" / "config"
    original_open = os.open
    reads = []
    swapped = False
    def swap(path, *args, **kwargs):
        nonlocal swapped
        if Path(path) == config and not swapped:
            swapped = True
            os.replace(replacement, config)
        return original_open(path, *args, **kwargs)
    def no_read(fd, size):
        reads.append(fd)
        pytest.fail("changed handle was read")
    monkeypatch.setattr(os, "open", swap)
    monkeypatch.setattr(os, "read", no_read)
    with pytest.raises(BoundaryError, match="path_changed"):
        admit_repository(repo, manifest(repo))
    assert swapped and reads == []


def test_reparse_directory_is_refused_without_following_target():
    from types import SimpleNamespace
    import stat
    info = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
    with pytest.raises(BoundaryError, match="link_or_reparse_point"):
        guard._plain(info)


def test_outside_root_and_count_bound(repo, tmp_path):
    with pytest.raises(BoundaryError, match="outside_allowed_roots"):
        admit_repository(tmp_path, manifest(repo))
    with pytest.raises(BoundaryError, match="repository_entry_limit"):
        admit_repository(repo, manifest(repo), max_entries=1)


@pytest.mark.parametrize("kind,version", [
    ("git", "2026.11.17"), ("filesystem", "2.3.0"),
    ("filesystem", "2026.11.1"), ("everything", "2.3.0"),
    ("everything", "2.3.1-beta"), ("git", "2026.99.99"),
])
def test_old_and_unverified_reference_versions_refused(kind, version):
    with pytest.raises(BoundaryError):
        validate_reference_version(kind, version)


def test_manifest_requires_explicit_roots_and_network_denial(repo):
    with pytest.raises(BoundaryError, match="network_forbidden"):
        manifest(repo, network=True)
    with pytest.raises(BoundaryError, match="explicit_roots_required"):
        manifest(repo, allowed_roots=())
    with pytest.raises(BoundaryError, match="unsupported_capability"):
        manifest(repo, capabilities=frozenset({"shell_exec"}))


def test_spec_drops_inherited_overrides_and_never_enables_execution(repo, tmp_path):
    executable = tmp_path / "trusted-placeholder.exe"
    executable.write_bytes(b"NOT AN EXECUTABLE; specification test only")
    spec = build_launch_spec(manifest(repo), trusted_executable=executable,
                             expected_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(), cwd=repo,
                             environment={"GIT_DIR": "outside", "GIT_WORK_TREE": "outside",
                                          "GIT_INDEX_FILE": "outside", "GIT_CONFIG_COUNT": "9",
                                          "GIT_CONFIG_KEY_0": "core.sshCommand", "GIT_CONFIG_VALUE_0": "evil",
                                          "GIT_CONFIG_GLOBAL": "evil", "HOME": "evil", "PATH": "evil",
                                          "HTTP_PROXY": "evil", "PYTHONPATH": "evil", "LANG": "C"})
    env = dict(spec.environment)
    assert not ({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0",
                 "HOME", "PATH", "HTTP_PROXY", "PYTHONPATH"} & env.keys())
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_COUNT"] == "0" and env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert spec.arguments == ("--repository", str(repo)) and not spec.execution_allowed
    with pytest.raises(BoundaryError, match="real_execution_unsupported"):
        require_real_execution(spec)
    with pytest.raises(BoundaryError, match="executable_hash_mismatch"):
        build_launch_spec(manifest(repo), trusted_executable=executable,
                          expected_sha256="0" * 64, cwd=repo, environment={})


def test_graph_complete_finite_admission_and_atomic_growth_rejection():
    limits = GraphLimits(max_nodes=2, max_edges=1, max_input_bytes=1024)
    graph = validate_graph([{"id": "a"}, {"id": "b"}], [{"source": "a", "target": "b"}], limits)
    with pytest.raises(BoundaryError, match="graph_count_limit"):
        admit_graph_update(graph, nodes=[{"id": "c"}], limits=limits)
    assert len(graph["nodes"]) == 2 and len(graph["edges"]) == 1
    with pytest.raises(BoundaryError, match="graph_count_limit"):
        validate_graph(repeat({"id": "a"}), [], limits)
    with pytest.raises(BoundaryError, match="graph_input_size_limit"):
        validate_graph([{"id": "a", "data": "x" * 2048}], [], limits)


@pytest.mark.parametrize("nodes,edges,error", [
    ([{"id": "a"}, {"id": "a"}], [], "invalid_or_duplicate_node"),
    ([{"id": "a"}], [{"source": "a", "target": "missing"}], "dangling_graph_edge"),
    ([{"id": "a"}], [{"source": "a", "target": "a"}] * 2, "duplicate_graph_edge"),
    ([{"id": "a", "weight": float("nan")}], [], "invalid_graph_value"),
])
def test_invalid_graphs_rejected(nodes, edges, error):
    with pytest.raises(BoundaryError, match=error):
        validate_graph(nodes, edges)


def test_graph_nested_values_and_recursive_input_are_bounded():
    recursive = []
    recursive.append(recursive)
    with pytest.raises(BoundaryError, match="invalid_graph_value"):
        validate_graph([{"id": "a", "data": recursive}], [])
    nested = "value"
    for _ in range(34):
        nested = [nested]
    with pytest.raises(BoundaryError, match="graph_nesting_limit"):
        validate_graph([{"id": "a", "data": nested}], [])
    with pytest.raises(BoundaryError, match="graph_input_size_limit"):
        validate_graph([{"id": "a", "data": ["x"] * 1000}], [], GraphLimits(max_input_bytes=128))


def test_graph_rejects_unbounded_custom_mapping_without_iterating_it():
    from collections.abc import Mapping
    class Endless(Mapping):
        def __iter__(self):
            pytest.fail("custom mapping was iterated")
        def __len__(self):
            return 1
        def __getitem__(self, key):
            return 1
    with pytest.raises(BoundaryError, match="invalid_graph_item"):
        validate_graph([Endless()], [])


def test_admitted_graph_does_not_share_mutable_nested_payloads():
    payload = {"nested": ["small"]}
    admitted = validate_graph([{"id": "a", "payload": payload}], [], GraphLimits(max_input_bytes=128))
    payload["nested"].append("x" * 1000)
    assert admitted["nodes"][0]["payload"] == {"nested": ["small"]}
