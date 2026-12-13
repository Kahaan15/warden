"""Health-check target allowlist tests (§17.2).

``check_dependency_health`` is the only tool that reaches outside the Docker
socket, so the ``target_`` container-prefix allowlist that constrains every
other tool does not apply to it. It is also a *read* tool, which means it runs
autonomously with no approval gate, on a URL chosen by the Planner — a component
whose context includes untrusted container log content.

That combination is the classic SSRF path: a crafted log line steers the agent
into probing an internal endpoint, and the response body comes back into the
model's context as ``body_snippet``.
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.tools.read.health import (
    CheckDependencyHealthInput,
    CheckDependencyHealthTool,
    DependencyNotAllowedError,
    validate_health_check_url,
)

ALLOWED = ("localhost", "target_backend-api", "target_postgres")


def test_allowlisted_host_is_permitted() -> None:
    """A declared dependency passes validation."""
    validate_health_check_url("http://target_backend-api:8080/health", ALLOWED)


def test_https_is_permitted() -> None:
    """HTTPS is a valid scheme."""
    validate_health_check_url("https://localhost/health", ALLOWED)


@pytest.mark.parametrize(
    "url",
    [
        "http://evil.example.com/",
        "http://10.0.0.5:22/",
        "http://192.168.1.1/admin",
    ],
)
def test_hosts_outside_the_allowlist_are_refused(url: str) -> None:
    """Any host the operator did not declare is refused."""
    with pytest.raises(DependencyNotAllowedError, match="allowlist"):
        validate_health_check_url(url, ALLOWED)


def test_cloud_metadata_endpoint_is_refused() -> None:
    """The link-local metadata address is not reachable through this tool."""
    with pytest.raises(DependencyNotAllowedError):
        validate_health_check_url("http://169.254.169.254/latest/meta-data/", ALLOWED)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://localhost:11211/",
        "ftp://localhost/secrets",
    ],
)
def test_non_http_schemes_are_refused(url: str) -> None:
    """Only http and https may be probed."""
    with pytest.raises(DependencyNotAllowedError, match="scheme"):
        validate_health_check_url(url, ALLOWED)


def test_url_without_a_host_is_refused() -> None:
    """A URL with no host component cannot be validated, so it is refused."""
    with pytest.raises(DependencyNotAllowedError, match="no host"):
        validate_health_check_url("http:///health", ALLOWED)


def test_empty_allowlist_refuses_everything() -> None:
    """An empty allowlist is closed, not open."""
    with pytest.raises(DependencyNotAllowedError):
        validate_health_check_url("http://localhost/health", ())


@pytest.mark.anyio
async def test_tool_refuses_disallowed_target_without_making_a_request() -> None:
    """The tool fails closed, and the no-network guard confirms nothing was sent."""
    tool = CheckDependencyHealthTool()

    result = await tool.run(
        CheckDependencyHealthInput(url="http://169.254.169.254/latest/meta-data/")
    )

    assert result.success is False
    assert "not permitted" in (result.error or "")


def test_default_allowlist_covers_the_target_stack() -> None:
    """The shipped default permits the toy stack and nothing broader."""
    hosts = get_settings().allowed_health_hosts

    assert "target_backend-api" in hosts
    assert "169.254.169.254" not in hosts
    assert all(not h.startswith("*") for h in hosts), "wildcards would defeat the allowlist"
