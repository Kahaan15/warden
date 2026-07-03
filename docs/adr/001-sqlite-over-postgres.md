# ADR 001: SQLite over Postgres for Incident State & Memory Storage

## Status
Accepted

## Context
Warden is an autonomous AI SRE designed for Docker infrastructure in homelab environments. It needs to store:
- Incident lifecycles and states
- A detailed and append-only tool execution audit log
- Precedent memory embeddings for similarity lookup

We evaluated using a separate Postgres instance (with pgvector) versus an embedded SQLite database.

## Decision
We chose SQLite as the default database for Phase 1.

## Consequences
- **Operational Simplicity**: No external database service is required to run Warden. Warden boots as a single process (or simple Docker Compose service) without orchestrating a database server.
- **Episodic Memory**: Since we cannot use pgvector natively with SQLite without compilation overhead, memory embeddings will be stored as binary BLOBs, and cosine similarity scoring will be computed in Python (numpy) at query time. For the scale of a homelab (hundreds or low thousands of incidents), this is extremely fast and has near-zero overhead.
- **Portability**: The SQLite schema is written to be Postgres-compatible so that migration to Postgres is straightforward if required.
- **Audit Trace**: The SQLite database file can be easily copied or shared as a single file, making it convenient for debugging and showing full audit logs of an investigation.
