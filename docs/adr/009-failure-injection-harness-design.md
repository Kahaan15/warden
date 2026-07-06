# ADR 009: Failure Injection (Chaos) Harness Design

## Status
Approved

## Context
As an agentic ops pipeline, Warden's resilience and capability to diagnose complex SRE failures must be verifiable programmatically. Manual, off-camera failure injection is insufficient to establish trust. We need a scriptable, repeatable failure-injection harness that integration tests can target to verify that Warden can analyze, resolve, and verify system restoration under specific failure modes.

## Decision
We make the following decisions:
1. **Scriptable Scenarios Engine**:
   - Create a modular scenarios library implementing a common interface (`inject()` and `clean()`) for 5 core failure modes: OOM Kill, Dependency Outage, Bad Deploy, Disk Pressure, and Slow Death.
   - Decouple scenario actions from the target stacks so they can target live Docker environments or programmatic mocks transparently.
2. **Double-Duty Automated Verification**:
   - Integration tests in `tests/failure_injection/` dynamically check if Docker is accessible.
   - If a live Docker host is present, the harness runs full Docker compose start/stop/restart operations and container filesystem modifications, executing real chaos-engineering tests.
   - If run in a restricted CI environment without a live Docker host, the harness executes in Mock Mode, programmatically verifying Warden's orchestrator transitions, reporting, and vector similarity comparisons.
3. **CLI Interface for Demos**:
   - Provide a standalone CLI wrapper `scripts/inject_failure.py` to trigger or clean failure modes on demand for user demonstrations.

## Consequences
- **Testing Rigor**: Standardized, automated integration verification of all 5 chaos outage modes.
- **Portability**: Test suites run successfully in headless/CI pipelines without requiring full Docker daemon permissions, while offering live chaos testing in local developers' workspaces.
