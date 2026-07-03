import time
import typing

import httpx
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec


class CheckDependencyHealthInput(BaseModel):
    """Input parameters for check_dependency_health tool."""

    url: str = Field(description="HTTP/HTTPS URL of the dependency to health-check")
    timeout_seconds: int = Field(
        default=5, description="Timeout in seconds for the health-check call"
    )


class CheckDependencyHealthTool(BaseTool):
    """Perform HTTP health-check queries against external endpoints/services."""

    spec = ToolSpec(
        name="check_dependency_health",
        kind=ToolKind.READ,
        description=(
            "Perform an HTTP GET request to check the health and response "
            "latency of a service."
        ),
        input_schema=CheckDependencyHealthInput,
        requires_approval=False,
    )

    async def run_impl(self, params: CheckDependencyHealthInput) -> dict[str, typing.Any]:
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
                "error": str(e),
            }
