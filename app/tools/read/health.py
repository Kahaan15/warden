import ipaddress
import socket
import time
import typing
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from app.config import get_settings
from app.tools.base import BaseTool, ToolKind, ToolSpec


class DependencyNotAllowedError(ValueError):
    """Raised when a health-check target falls outside the permitted scope."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"Health-check target '{url}' is not permitted: {reason}")
        self.url = url
        self.reason = reason


# Link-local range used by cloud instance-metadata services. Reaching this from a
# tool whose parameters are chosen by an LLM reading untrusted logs is the classic
# SSRF-to-credential-theft path, so it is refused outright.
_METADATA_NETWORK = ipaddress.ip_network("169.254.0.0/16")


def _resolve_host(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve a hostname to the IP addresses it points at.

    Args:
        host: Hostname or literal address from the requested URL.

    Returns:
        Every address the host resolves to, or an empty list if it cannot be
        resolved (an unresolvable host cannot be reached either).
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return []
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    return addresses


def validate_health_check_url(url: str, allowed_hosts: tuple[str, ...]) -> None:
    """Enforce the health-check target allowlist (§17.2).

    ``check_dependency_health`` is the only tool that reaches outside the Docker
    socket, so the container-prefix allowlist that protects every other tool does
    not cover it. It is also a read tool, meaning it runs autonomously with no
    approval, on parameters chosen by a Planner that reads untrusted log content.

    Args:
        url: The requested target URL.
        allowed_hosts: Hostnames the operator has permitted.

    Raises:
        DependencyNotAllowedError: If the scheme, host, or resolved address is
            outside the permitted scope.
    """
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise DependencyNotAllowedError(url, f"scheme '{parsed.scheme}' is not http or https")

    host = parsed.hostname
    if not host:
        raise DependencyNotAllowedError(url, "no host component")

    if host not in allowed_hosts:
        raise DependencyNotAllowedError(
            url,
            f"host '{host}' is not in the configured allowlist "
            f"({', '.join(allowed_hosts) or 'empty'})",
        )

    # An allowlisted name must still not resolve into the metadata range: a
    # compromised DNS answer would otherwise walk straight through the allowlist.
    for address in _resolve_host(host):
        if address.version == 4 and address in _METADATA_NETWORK:
            raise DependencyNotAllowedError(
                url, f"host resolves to link-local metadata address {address}"
            )


def _describe_failure(error: Exception, timeout_seconds: int) -> str:
    """Explain a failed probe. httpx timeouts have an empty message of their own."""
    if isinstance(error, httpx.ConnectTimeout):
        return f"timed out: could not connect within {timeout_seconds}s"
    if isinstance(error, httpx.TimeoutException):
        return f"timed out: connected, but no response within {timeout_seconds}s"
    return f"{type(error).__name__}: {error}"


class CheckDependencyHealthInput(BaseModel):
    """Input parameters for check_dependency_health tool."""

    url: str = Field(description="HTTP/HTTPS URL of the dependency to health-check")
    timeout_seconds: int = Field(
        default=5, description="Timeout in seconds for the health-check call"
    )


class CheckDependencyHealthTool(BaseTool):
    """Perform HTTP health-check queries against allowlisted service endpoints."""

    spec = ToolSpec(
        name="check_dependency_health",
        kind=ToolKind.READ,
        description=(
            "Perform an HTTP GET request to check the health and response latency of a "
            "declared service dependency. Only allowlisted hosts may be targeted."
        ),
        input_schema=CheckDependencyHealthInput,
        requires_approval=False,
    )

    async def run_impl(self, params: CheckDependencyHealthInput) -> dict[str, typing.Any]:
        """Probe a permitted dependency and report reachability and latency."""
        settings = get_settings()
        validate_health_check_url(params.url, settings.allowed_health_hosts)

        start_time = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=params.timeout_seconds) as client:
                response = await client.get(params.url)
            latency_ms = int((time.perf_counter() - start_time) * 1000)

            return {
                "url": params.url,
                "reachable": True,
                "status_code": response.status_code,
                "latency_ms": latency_ms,
                "body_snippet": response.text[:500],
            }
        except Exception as e:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            return {
                "url": params.url,
                "reachable": False,
                "status_code": None,
                "latency_ms": latency_ms,
                "error": _describe_failure(e, params.timeout_seconds),
            }
