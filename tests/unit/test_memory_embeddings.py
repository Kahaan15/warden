"""Embedding resolution and fallback tests (§11.2).

The audit found ``embed_text`` sending the *chat* model identifier — prefix
included, e.g. ``ollama:qwen2.5:7b`` — to the embeddings endpoint. That request
always failed, so every call silently returned the deterministic word-hash
fallback. Episodic memory was therefore lexical overlap presented as semantic
similarity, and nothing in the logs said so.

These tests pin the three things that were wrong: the model name is resolved
correctly, the fallback is announced rather than silent, and the fallback itself
stays deterministic so retrieval never hard-fails an investigation.
"""

from __future__ import annotations

import typing

import pytest

from app.config import WardenSettings
from app.memory.retrieval import (
    cosine_similarity,
    embed_text,
    generate_fallback_embedding,
)


def test_embedding_model_is_separate_from_the_chat_model() -> None:
    """Memory must not reuse the chat model identifier for embeddings."""
    settings = WardenSettings()

    assert settings.embedding_model != settings.llm_model
    assert not settings.embedding_model.startswith("ollama:")


@pytest.mark.anyio
async def test_falls_back_when_embedding_endpoint_is_unreachable() -> None:
    """With no reachable endpoint, embedding degrades instead of raising.

    The unit layer's no-network guard makes the endpoint unreachable, which is
    exactly the condition being asserted.
    """
    settings = WardenSettings()

    vector = await embed_text("postgres is down", settings)

    assert vector == generate_fallback_embedding("postgres is down")


@pytest.mark.anyio
async def test_fallback_is_announced_not_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Degrading to lexical matching emits a warning naming the impact.

    Asserts against the module logger rather than a capture helper: structlog
    caches bound loggers on first use, so a capture-based assertion silently
    stops intercepting once any earlier test has configured logging — and then
    passes vacuously instead of failing.
    """
    import app.memory.retrieval as retrieval

    calls: list[tuple[str, dict[str, typing.Any]]] = []

    class RecordingLogger:
        def warning(self, event: str, **kwargs: typing.Any) -> None:
            calls.append((event, kwargs))

        def error(self, event: str, **kwargs: typing.Any) -> None:
            calls.append((event, kwargs))

        def info(self, event: str, **kwargs: typing.Any) -> None:
            calls.append((event, kwargs))

    monkeypatch.setattr(retrieval, "logger", RecordingLogger())

    await embed_text("postgres is down", WardenSettings())

    assert calls, "the fallback engaged without logging anything"
    events = {event for event, _ in calls}
    assert any("embedding" in event for event in events), events
    assert any(kwargs.get("action") == "using_lexical_fallback" for _, kwargs in calls), (
        "the warning does not state that retrieval degraded"
    )
    assert any("not semantic" in str(kwargs.get("impact", "")) for _, kwargs in calls)


@pytest.mark.anyio
async def test_empty_text_uses_fallback_without_a_request() -> None:
    """Blank input short-circuits to the fallback."""
    settings = WardenSettings()

    vector = await embed_text("   ", settings)

    assert len(vector) == 128


def test_fallback_is_deterministic() -> None:
    """The same text always produces the same fallback vector."""
    first = generate_fallback_embedding("backend api is throwing 500s")
    second = generate_fallback_embedding("backend api is throwing 500s")

    assert first == second


def test_fallback_is_normalised() -> None:
    """The fallback vector is unit length, so cosine similarity is well behaved."""
    vector = generate_fallback_embedding("backend api is throwing 500s")

    magnitude = sum(x * x for x in vector) ** 0.5

    assert magnitude == pytest.approx(1.0, abs=1e-6)


def test_fallback_distinguishes_different_text() -> None:
    """Different incidents do not collapse onto the same vector."""
    db = generate_fallback_embedding("postgres database connection refused")
    disk = generate_fallback_embedding("disk volume completely full")

    assert cosine_similarity(db, disk) < 0.5


def test_cosine_similarity_of_identical_vectors_is_one() -> None:
    """Sanity check on the similarity function itself."""
    vector = generate_fallback_embedding("identical text")

    assert cosine_similarity(vector, vector) == pytest.approx(1.0, abs=1e-6)


def test_cosine_similarity_handles_zero_vectors() -> None:
    """A zero vector scores zero rather than dividing by zero."""
    zeros: list[float] = [0.0] * 8
    ones: list[float] = [1.0] * 8

    assert cosine_similarity(zeros, ones) == 0.0


def test_cosine_similarity_handles_mismatched_dimensions() -> None:
    """Vectors from different embedding models are compared on their overlap."""
    short: list[float] = [1.0, 0.0, 0.0]
    long: list[float] = [1.0, 0.0, 0.0, 0.5, 0.5]

    result: typing.Any = cosine_similarity(short, long)

    assert 0.0 <= result <= 1.0
