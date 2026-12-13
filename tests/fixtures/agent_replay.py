"""Record/replay layer for agent responses (§19.1).

Non-deterministic model output and deterministic CI are in tension. The Bible's
answer is not "run it and hope", and it is not a hand-written rule engine that
encodes the expected answers — it is a fixture layer: capture real model
responses once, replay them deterministically afterwards.

``scripts/record_agent_responses.py`` produces the recordings by running a real
investigation against a live model and serialising every agent output in order.
This module replays them.

The distinction that matters: a recording is a *transcript*. It does not inspect
the environment and it does not decide anything. Replaying it exercises the
orchestration, transport and persistence layers deterministically, while leaving
the question of whether the model reasons correctly to the failure-injection
suite, which runs against a live model on purpose.
"""

from __future__ import annotations

import json
import pathlib
import typing
from unittest.mock import MagicMock

from app.agents.planner.schemas import PlannerResponse
from app.agents.reporter.schemas import ReporterResponse
from app.agents.verifier.schemas import VerifierResponse

if typing.TYPE_CHECKING:
    from pydantic import BaseModel


RECORDINGS_DIR = pathlib.Path(__file__).parent / "recordings"

# Output schema name -> Pydantic model, used to rehydrate a recorded turn.
_SCHEMA_BY_NAME: dict[str, type[BaseModel]] = {
    "PlannerResponse": PlannerResponse,
    "VerifierResponse": VerifierResponse,
    "ReporterResponse": ReporterResponse,
}


class RecordingExhaustedError(RuntimeError):
    """Raised when a replay consumes more agent turns than were recorded."""


def load_recording(name: str) -> list[dict[str, typing.Any]]:
    """Load a recorded agent transcript by name.

    Args:
        name: Recording file stem, e.g. ``dependency_outage``.

    Returns:
        The ordered list of recorded turns.

    Raises:
        FileNotFoundError: If no such recording exists.
    """
    path = RECORDINGS_DIR / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(
            f"No recording named '{name}'. Run scripts/record_agent_responses.py "
            f"against a live model to create one."
        )
    data: list[dict[str, typing.Any]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def build_replay(turns: list[dict[str, typing.Any]]) -> typing.Callable[..., typing.Any]:
    """Build an ``Agent.run`` replacement that replays recorded turns in order.

    Args:
        turns: Recorded turns, each with ``output_type`` and ``output``.

    Returns:
        An async callable suitable for patching ``pydantic_ai.Agent.run``.
    """
    remaining = list(turns)

    async def _replay(self: typing.Any, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
        if not remaining:
            raise RecordingExhaustedError(
                "Replay consumed every recorded agent turn. The run diverged from "
                "the recording, or the recording needs regenerating."
            )
        turn = remaining.pop(0)
        schema = _SCHEMA_BY_NAME[turn["output_type"]]

        result = MagicMock()
        result.output = schema.model_validate(turn["output"])
        result.all_messages = lambda: []
        result.usage = None
        return result

    return _replay
