# ADR 008: Reporter Agent and Memory Precedent System

## Status
Approved

## Context
As Warden resolves SRE incidents, it needs to perform two essential activities at the terminal state:
1. Document findings in a highly professional SRE-grade incident postmortem report that links all factual claims to corresponding read and write tool execution records.
2. Persist semantic memories of the incident lifecycle (original goal, root cause hypothesis, fix applied) to retrieve as context precedents for future planner runs.

However, resolving and retrieving memories requires generating vector embeddings of plain text. Since this project is "free-first" and local-first without requiring heavy python ML packages (like `numpy`, `sentence-transformers`, etc.), we must support embedding generation and ranking without a hard runtime dependency on remote endpoints or compiled C-libraries.

## Decision
We make the following decisions:
1. **Stateless Reporter Agent**:
   - Implement `ReporterAgent` using PydanticAI to dynamically construct a Markdown postmortem report and structured JSON summary.
   - Enforce grounding constraints in the reporter prompt: all timeline and root cause claims must cite the exact `tool_call_id`.
2. **Episodic SQLite Memory with Python Cosine Similarity**:
   - Persist episodic summaries in the `incident_memory` table, serializing float lists to/from standard SQLite `BLOB` fields using Python's built-in `struct.pack` and `struct.unpack` modules (representing float32 arrays).
   - Compute cosine similarity in pure Python, eliminating the need for `numpy`.
3. **Resilient Hybrid Embedding Generation**:
   - Standard `/v1/embeddings` (OpenAI-compatible) and `/api/embeddings` (Ollama native) endpoints are used to call the active local LLM model for embeddings.
   - A zero-dependency deterministic word hashing/bag-of-words generator is implemented as a local fallback when LLM servers are offline or during unit tests.

## Consequences
- **Resilience**: The SRE memory and planning loop will not crash if the LLM provider fails or lacks embedding support.
- **Explainability**: Every incident report is strictly grounded back to audited database rows via tool call ID citations, mitigating AI hallucinations.
- **Portability**: Storing packed float32 arrays in SQLite BLOBs ensures schema compatibility with production-grade engines like PostgreSQL (`pgvector`) or Vector databases in the future.
