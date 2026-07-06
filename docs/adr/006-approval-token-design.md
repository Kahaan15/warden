# ADR 006: Cryptographic Parameter-Scoped Approval Token Design

## Context

Warden (§1.3.2) dictates that "read is free, write requires approval." Any tool that mutates state (restarts, pruning, git changes) must require human confirmation. In a multi-agent or stateless web architecture:
1. **Replay attacks**: A user approving action A (e.g. `restart backend-api`) must not be replayable to execute action B (e.g. `restart database`).
2. **Double-spend/Reuse**: Once approved and executed, the same token must never be accepted again.
3. **Session expiry**: Approvals must have a short Time-To-Live (TTL) to prevent stale approvals from executing when infrastructure state has changed.
4. **Resilience**: The proposed parameters must survive database process restarts so the orchestrator can execute the exact action when approved.

## Decision

We designed a parameter-scoped cryptographic token system:
1. **Approval Table**: A dedicated `approvals` table.
2. **Parameters Hashing**: During fix proposals, we deterministically serialize the proposed parameter dictionary and hash it: `params_hash = SHA256(tool_name + sorted_parameters)`.
3. **Parameters Storage**: We serialize the raw parameter dictionary to `params_json` within the `Approval` record to ensure persistence across orchestrator instance restarts.
4. **Token Generation**: Generates cryptographically secure random tokens (`apr_<32 hex digits>`) stored with expiration times (default 15 minutes).
5. **Atomic Validation**: Token validation uses `with_for_update()` row-level locks. The check verifies matching tool, matching parameter hash, expiry, and that `decision` is currently `None`. Upon validation, it atomically marks `decision = "approved"` (or `"invalid_scope"`, `"expired"`) to prevent double-spending.

## Consequences

1. **Safety Enforced**: Bypassing or tampering with parameters for approved actions causes a hash mismatch and raises an `ApprovalRequiredError`.
2. **Crash Resilience**: Because `params_json` is stored alongside the token, the orchestrator can resume and execute the proposed write tool correctly from a stateless API request or after a process crash.
3. **Audit Trail**: Every approval/rejection decision is logged in the `approvals` table with timestamps, providing a clear trail for security auditing.
