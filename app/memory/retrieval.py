"""Episodic memory system for precedent retrieval (§11, Week 7 deliverable).

Persists and retrieves similar past incidents using SQLite and cosine similarity.
"""

import math
import re
import struct
import typing

import httpx

from app.config import WardenSettings
from app.db import crud
from app.observability.logging import get_logger

if typing.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


def generate_fallback_embedding(text: str) -> list[float]:
    """Generate a deterministic character/word hashing vector of size 128 in pure Python.

    Used when the external LLM embedding endpoint is offline or fails.
    """
    words = re.findall(r"\w+", text.lower())
    vector = [0.0] * 128
    for w in words:
        # FNV-1a style hash
        h = 5381
        for c in w:
            h = ((h << 5) + h) + ord(c)
        idx = (h & 0xFFFFFFFF) % 128
        vector[idx] += 1.0

    # Normalize
    sq_sum = sum(x * x for x in vector)
    if sq_sum == 0.0:
        # If no words found, populate a single element to avoid division by zero
        vector[0] = 1.0
        return vector
    mag = math.sqrt(sq_sum)
    return [x / mag for x in vector]


async def embed_text(text: str, settings: WardenSettings) -> list[float]:
    """Generate a float vector embedding of the input text.

    Tries the OpenAI-compatible embeddings endpoint first, then Ollama's native
    endpoint, then falls back to a deterministic local keyword vector.

    The fallback exists so memory never hard-fails an investigation, but it is a
    real degradation: it makes retrieval lexical rather than semantic, so two
    incidents described in different words will not match. It is logged at
    WARNING for exactly that reason — the audit found it engaging silently on
    every single call.

    Args:
        text: Text to embed.
        settings: Warden settings supplying the embedding model and base URL.

    Returns:
        The embedding vector.
    """
    if not text.strip():
        return generate_fallback_embedding(text)

    # Strip any provider prefix: the API wants a bare model name.
    model = (
        settings.embedding_model.split(":", 1)[-1]
        if settings.embedding_model.startswith(("ollama:", "openai:"))
        else settings.embedding_model
    )

    base = settings.llm_base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=float(settings.llm_timeout)) as client:
            # 1. OpenAI-compatible /v1/embeddings
            response = await client.post(f"{base}/embeddings", json={"input": text, "model": model})
            if response.status_code == 200:
                emb = response.json().get("data", [{}])[0].get("embedding")
                if emb and isinstance(emb, list):
                    return [float(x) for x in emb]

            # 2. Ollama's native endpoint
            ollama_base = base.replace("/v1", "").rstrip("/")
            response = await client.post(
                f"{ollama_base}/api/embeddings", json={"prompt": text, "model": model}
            )
            if response.status_code == 200:
                emb = response.json().get("embedding")
                if emb and isinstance(emb, list):
                    return [float(x) for x in emb]

            logger.warning(
                "memory.embedding_unavailable",
                model=model,
                status_code=response.status_code,
                action="using_lexical_fallback",
                impact="retrieval is keyword-based, not semantic",
            )
    except Exception as e:
        logger.warning(
            "memory.embedding_failed",
            model=model,
            error=str(e),
            action="using_lexical_fallback",
            impact="retrieval is keyword-based, not semantic",
        )

    return generate_fallback_embedding(text)


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Calculate the cosine similarity between two float vectors in pure Python."""
    if len(v1) != len(v2):
        # Handle mismatch gracefully by padding or truncation
        size = min(len(v1), len(v2))
        v1 = v1[:size]
        v2 = v2[:size]

    dot_product = sum(a * b for a, b in zip(v1, v2, strict=True))
    magnitude1 = math.sqrt(sum(a * a for a in v1))
    magnitude2 = math.sqrt(sum(b * b for b in v2))

    if magnitude1 == 0.0 or magnitude2 == 0.0:
        return 0.0

    return dot_product / (magnitude1 * magnitude2)


async def store_incident_memory(
    session: "AsyncSession",
    incident_id: str,
    summary: str,
    goal: str,
    settings: WardenSettings,
) -> None:
    """Generate embedding of target goal and persist memory record to SQLite."""
    try:
        embedding = await embed_text(goal, settings)
        # Pack to bytes float32
        emb_bytes = struct.pack(f"{len(embedding)}f", *embedding)

        await crud.create_memory(
            session=session,
            incident_id=incident_id,
            embedding=emb_bytes,
            # Record the model that actually produced the vector, so a future
            # change of embedding model is detectable instead of silently
            # comparing vectors from different spaces.
            embedding_model=settings.embedding_model,
            summary=summary,
        )
        logger.info(
            "memory.stored",
            incident_id=incident_id,
            model=settings.embedding_model,
            dimensions=len(embedding),
        )
    except Exception as e:
        logger.error("memory.store_failed", incident_id=incident_id, error=str(e))


async def retrieve_similar_incidents(
    session: "AsyncSession",
    goal: str,
    settings: WardenSettings,
    k: int = 3,
    similarity_threshold: float = 0.3,
) -> list[dict[str, typing.Any]]:
    """Retrieve up to k incidents similar to the goal, ranked by cosine similarity."""
    try:
        query_emb = await embed_text(goal, settings)
        memories = await crud.get_all_memories(session)

        scored = []
        skipped = 0
        for mem in memories:
            if not mem.embedding:
                continue
            # Unpack float32 bytes
            num_floats = len(mem.embedding) // 4
            if num_floats != len(query_emb):
                # Different dimensions means a different embedding space — a
                # semantic vector against the lexical fallback, or a model
                # change. Truncating one to fit the other yields a number, but
                # not a similarity, so these are skipped rather than scored.
                skipped += 1
                continue
            mem_emb = list(struct.unpack(f"{num_floats}f", mem.embedding))

            score = cosine_similarity(query_emb, mem_emb)
            if score >= similarity_threshold:
                # Fetch target goal from database
                inc = await crud.get_incident(session, mem.incident_id)
                inc_goal = inc.goal if inc else goal

                # Also search for report details / fix applied
                report = await crud.get_report(session, mem.incident_id)
                fix_applied = "unknown"
                if report:
                    try:
                        import json

                        js = json.loads(report.json_summary)
                        fix_applied = js.get("fix_applied", "unknown")
                    except Exception:
                        pass

                scored.append(
                    {
                        "incident_id": mem.incident_id,
                        "goal": inc_goal,
                        "summary": mem.summary,
                        "fix_applied": fix_applied,
                        "similarity": score,
                    }
                )

        if skipped:
            logger.warning(
                "memory.incomparable_embeddings_skipped",
                skipped=skipped,
                query_dimensions=len(query_emb),
            )

        scored.sort(key=lambda x: typing.cast("float", x["similarity"]), reverse=True)
        return scored[:k]

    except Exception as e:
        logger.error("memory.retrieval_failed", goal=goal, error=str(e))
        return []


def format_memory_context(memories: list[dict[str, typing.Any]]) -> str:
    """Format retrieval results as SRE incident summaries for the Planner prompt context."""
    if not memories:
        return "No past similar incidents found in memory."

    lines = ["Here are past similar incidents and the fixes that resolved them:"]
    for i, m in enumerate(memories, 1):
        lines.append(
            f"Precedent #{i}:\n"
            f"  Incident ID: {m['incident_id']}\n"
            f"  User Goal: {m['goal']}\n"
            f"  Root Cause Summary: {m['summary']}\n"
            f"  Resolution Fix: {m['fix_applied']}\n"
            f"  Semantic Similarity: {m['similarity']:.2f}"
        )
    return "\n".join(lines)
