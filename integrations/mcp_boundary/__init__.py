"""Offline MCP admission checks. This package never starts a server."""

from .guard import (
    BoundaryError,
    CapabilityManifest,
    GraphLimits,
    LaunchSpec,
    RepositorySnapshot,
    admit_graph_update,
    admit_repository,
    build_launch_spec,
    require_real_execution,
    validate_graph,
    validate_reference_version,
)

__all__ = [
    "BoundaryError", "CapabilityManifest", "GraphLimits", "LaunchSpec",
    "RepositorySnapshot", "admit_graph_update", "admit_repository",
    "build_launch_spec", "require_real_execution", "validate_graph",
    "validate_reference_version",
]
