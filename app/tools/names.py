"""Canonical tool-name constants — the single source of truth for agent schemas.

The registry is a static allowlist (§10.2): tools are registered explicitly at
startup and there is no dynamic loading. That makes it safe — and correct — to
express the permitted tool names as ``Literal`` types, so an agent that names a
tool outside its allowed set fails Pydantic validation rather than reaching the
Executor.

``tests/unit/test_registry.py`` asserts these stay in sync with what
``create_registry()`` actually registers, so the duplication cannot silently rot.
"""

from typing import Literal, get_args

# Read tools — the only tools a Planner investigation step or a Verifier
# diagnostic step may name (§8.1, §8.3).
ReadToolName = Literal[
    "list_containers",
    "get_container_logs",
    "get_container_stats",
    "check_dependency_health",
    "get_recent_deploys",
    "get_disk_usage",
]

# Write tools — may only appear in a ProposedFix, never in an investigation
# or verification step (§1.3.2).
WriteToolName = Literal[
    "restart_container",
    "restart_service",
    "docker_prune",
    "git_pull",
]

READ_TOOL_NAMES: tuple[str, ...] = get_args(ReadToolName)
WRITE_TOOL_NAMES: tuple[str, ...] = get_args(WriteToolName)
