"""Unit tests for the SRE episodic memory precedent system (§11, Week 7)."""

import struct
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import get_settings
from app.db import crud
from app.db.models import Incident
from app.memory import retrieval


def test_fallback_embedding_generation() -> None:
    """Fallback embedding generator returns normalized float list of size 128."""
    text = "The backend-api service has failed."
    emb = retrieval.generate_fallback_embedding(text)

    assert isinstance(emb, list)
    assert len(emb) == 128
    assert all(isinstance(x, float) for x in emb)

    # Check normalization: sum of squares should be close to 1
    sq_sum = sum(x * x for x in emb)
    assert abs(sq_sum - 1.0) < 1e-5


def test_cosine_similarity() -> None:
    """Cosine similarity calculations correspond to vector direction overlap."""
    v1 = [1.0, 0.0, 0.0]
    v2 = [1.0, 0.0, 0.0]
    assert abs(retrieval.cosine_similarity(v1, v2) - 1.0) < 1e-5

    v3 = [0.0, 1.0, 0.0]
    assert abs(retrieval.cosine_similarity(v1, v3) - 0.0) < 1e-5

    v4 = [1.0, 1.0, 0.0]  # 45 degrees
    assert abs(retrieval.cosine_similarity(v1, v4) - 0.7071) < 1e-3


@pytest.mark.anyio
async def test_embed_text_falls_back_on_error() -> None:
    """embed_text returns fallback vector when the API call fails or raises exception."""
    settings = get_settings()

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.side_effect = Exception("Connection refused")
        emb = await retrieval.embed_text("OOM kill in target stack", settings)

        assert len(emb) == 128
        # Normalized check
        assert abs(sum(x * x for x in emb) - 1.0) < 1e-5


@pytest.mark.anyio
async def test_store_and_retrieve_memory(test_engine: AsyncEngine) -> None:
    """Incident memories can be saved to DB and searched via similarity ranking."""
    settings = get_settings()

    async with AsyncSession(test_engine) as session:
        # Seed parent incident
        incident = Incident(
            id="inc_mem_test_1",
            goal="database connection issue",
            state="RESOLVED",
            created_at="2026-07-06T10:00:00Z",
            updated_at="2026-07-06T10:15:00Z",
        )
        session.add(incident)
        await session.commit()

        # Seed memory directly with specific embedding (fallback bucket hashing)
        # Goal: "database connection issue"
        emb = retrieval.generate_fallback_embedding("database connection issue")
        emb_bytes = struct.pack(f"{len(emb)}f", *emb)
        await crud.create_memory(
            session=session,
            incident_id="inc_mem_test_1",
            embedding=emb_bytes,
            embedding_model=settings.llm_model,
            summary="Postgres container crashed due to shared memory limits",
        )
        await session.commit()

        # Query memory with exact match
        results = await retrieval.retrieve_similar_incidents(
            session=session,
            goal="database connection issue",
            settings=settings,
            similarity_threshold=0.8,
        )

        assert len(results) == 1
        assert results[0]["incident_id"] == "inc_mem_test_1"
        assert results[0]["summary"] == "Postgres container crashed due to shared memory limits"
        assert results[0]["similarity"] > 0.99

        # Query memory with completely different goal
        results_diff = await retrieval.retrieve_similar_incidents(
            session=session,
            goal="nginx proxy routing config",
            settings=settings,
            similarity_threshold=0.8,
        )
        assert len(results_diff) == 0
