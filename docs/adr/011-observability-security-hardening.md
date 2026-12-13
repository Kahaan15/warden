# ADR 011: Observability and Security Hardening Design

## Status
Approved

## Context
Warden acts as an autonomous administrator capable of executing changes (restarts, pruning) on host infrastructure. Measuring the agent's performance, resource utilization, and decision correctness is vital for SRE visibility. Simultaneously, exposing mutating actions without verification, and failing to secure public REST API endpoints, presents significant security risks. Week 10 requirements specify introducing structured metrics, exposing a Prometheus scraper interface, and securing API endpoints.

## Decision
We make the following design decisions:
1. **API Token Bearer Authentication**:
   - Secure all mutating endpoints (`POST /incidents` and `POST /incidents/{incident_id}/approve`) with standard Bearer Token Authentication via FastAPI's `HTTPBearer` security middleware.
   - Read token authorization from the `WARDEN_API_TOKEN` environment variable. Bypassing or accessing write operations without this token is blocked.
2. **Standard Prometheus Client Instrumentation**:
   - Utilize the official `prometheus-client` Python package directly for metrics tracking to keep dependencies minimal.
   - Define and instrument six metrics:
     - `warden_incidents_total{state}`: Transition counter, including the initial `RECEIVED` state when an incident is created.
     - `warden_investigation_duration_seconds`: Histogram measuring incident resolution lifecycles.
     - `warden_tool_calls_total{tool, kind, success}`: Counter tracking executed tools, their kinds (read/write), and success status.
     - `warden_tool_call_duration_seconds{tool, kind}`: Histogram charting tool latencies.
     - `warden_llm_tokens_total{agent, direction}`: Counter monitoring prompt (in) and completion (out) LLM tokens per agent role.
     - `warden_verifications_total{outcome}`: Counter tracking verifier loops pass/fail results.
3. **ASGI `/metrics/` Mount**:
   - Mount the standard ASGI app (`make_asgi_app()`) to `/metrics/` inside `app/main.py`. This isolates the scraper payload generation inside the prometheus-client library while making it served directly over the main FastAPI port.
4. **Mock-Safe Metrics Logging**:
   - Enforce explicit type-checking assertions (`isinstance(..., (int, float))`) on LLM token counts returned from model runs. This prevents Prometheus counter increments from failing or crashing during integration testing where mock responses utilize MagicMock objects that act as truthy properties.
5. **Verifier Log Injection Safeguards**:
   - Wrap diagnostic observations in an XML-style `<tool_output>` tag block inside the Verifier prompt templates, accompanied by strict constraints instructing the LLM to ignore nested commands, matching the Planner's defenses against log injection.

## Consequences
- **High Visibility**: SRE metrics are collected natively and ready to be scraped, enabling rich Grafana dashboard configurations.
- **Robust Security**: Mutating paths require authorization, and untrusted log values are cleanly compartmentalized to prevent prompt injection.
- **Resilient Test Suite**: Safe type validations ensure integration testing and mock harnesses run cleanly without metric crashes.
