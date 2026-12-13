"""Background investigation runner — the in-process worker of §5.2.

An investigation takes minutes: several tool calls and a model round-trip after
each one. No HTTP or MCP client should hold a request open for that, so both
transports hand the work to this runner and return at once with an incident ID.
The caller then follows progress through ``GET /incidents/{id}``, the SSE stream,
or ``get_incident_status``.

One runner serves one process. It also owns two pieces of lifecycle the
transports would otherwise each reinvent:

- **Loop-back.** When verification fails, the state machine returns the incident
  to INVESTIGATING (§12.1). Something has to drive that investigation; the runner
  resumes it.
- **Restart survival** (§19.2). An investigation interrupted by a shutdown stays
  in INVESTIGATING in the database. On startup the runner resumes every incident
  left there, from the last persisted state.
"""

from __future__ import annotations

import asyncio
import functools
import json
import typing

from app.db import crud
from app.observability.logging import clear_context, get_logger
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState

if typing.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.tools.registry import ToolRegistry

logger = get_logger(__name__)

# States in which an incident is owed an investigation that is not running.
RESUMABLE_STATES: frozenset[str] = frozenset(
    {IncidentState.RECEIVED.value, IncidentState.INVESTIGATING.value}
)


class InvestigationRunner:
    """Runs investigations as background tasks, at most one per incident."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        registry: ToolRegistry,
    ) -> None:
        """Initialize the runner.

        Args:
            session_factory: Opens the sessions each investigation runs in. A
                request's own session cannot be borrowed: it closes when the
                request ends, long before the investigation does.
            registry: The tool registry investigations execute against.
        """
        self._session_factory = session_factory
        self._registry = registry
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def is_running(self, incident_id: str) -> bool:
        """Return True if an investigation for this incident is in flight."""
        task = self._tasks.get(incident_id)
        return task is not None and not task.done()

    def start(
        self,
        incident_id: str,
        goal: str,
        context: dict[str, typing.Any] | None = None,
    ) -> bool:
        """Start (or resume) the investigation of an existing incident.

        Args:
            incident_id: An incident already committed to the database.
            goal: The incident's goal.
            context: Optional caller-supplied context.

        Returns:
            True if a task was started, False if one was already running.
        """
        if self.is_running(incident_id):
            logger.info("runner.already_running", incident_id=incident_id)
            return False

        task = asyncio.create_task(
            self._run(incident_id, goal, context), name=f"investigation:{incident_id}"
        )
        # Holding the reference matters: an unreferenced task can be garbage
        # collected mid-flight, silently cancelling the investigation.
        self._tasks[incident_id] = task
        task.add_done_callback(functools.partial(self._forget, incident_id))
        logger.info("runner.started", incident_id=incident_id)
        return True

    def _forget(self, incident_id: str, task: asyncio.Task[None]) -> None:
        """Drop a finished task, unless it was already replaced."""
        if self._tasks.get(incident_id) is task:
            del self._tasks[incident_id]

    async def _run(
        self,
        incident_id: str,
        goal: str,
        context: dict[str, typing.Any] | None,
    ) -> None:
        """Drive one investigation to its next resting state."""
        try:
            async with self._session_factory() as session:
                orchestrator = Orchestrator(session, self._registry)
                state = await orchestrator.investigate(
                    goal=goal, context=context, incident_id=incident_id
                )
                await session.commit()
                logger.info("runner.finished", incident_id=incident_id, state=state.value)
        except asyncio.CancelledError:
            # Shutdown. The incident stays in INVESTIGATING and is resumed on
            # the next start-up from its last persisted state (§19.2).
            logger.warning("runner.cancelled", incident_id=incident_id)
            raise
        except Exception as e:
            logger.error(
                "runner.investigation_failed",
                incident_id=incident_id,
                error=str(e),
                error_type=type(e).__name__,
            )
        finally:
            # Long-lived process: never leak one incident's log context into
            # the next (§15.2).
            clear_context()

    async def resume_incident(self, incident_id: str) -> bool:
        """Resume the investigation of a stored incident, loading its goal.

        Args:
            incident_id: The incident to resume.

        Returns:
            True if a task was started.
        """
        async with self._session_factory() as session:
            incident = await crud.get_incident(session, incident_id)
            if incident is None or incident.state not in RESUMABLE_STATES:
                return False
            goal = incident.goal
            context = json.loads(incident.context_json) if incident.context_json else None
        return self.start(incident_id, goal, context)

    async def resume_interrupted(self) -> list[str]:
        """Resume every incident a previous process left mid-investigation.

        Returns:
            The IDs of the incidents resumed.
        """
        async with self._session_factory() as session:
            pending = [
                (inc.id, inc.goal, inc.context_json)
                for inc in await crud.list_incidents_in_states(session, RESUMABLE_STATES)
            ]

        resumed = []
        for incident_id, goal, context_json in pending:
            context = json.loads(context_json) if context_json else None
            if self.start(incident_id, goal, context):
                resumed.append(incident_id)
        if resumed:
            logger.info("runner.resumed_interrupted", incident_ids=resumed)
        return resumed

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Cancel in-flight investigations and wait for them to stop.

        Args:
            timeout: Seconds to wait for tasks to acknowledge cancellation.
        """
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
            logger.info("runner.shutdown", cancelled=len(tasks))
        self._tasks.clear()

    async def wait_idle(self, timeout: float | None = None) -> None:
        """Wait for every in-flight investigation to finish. Test and harness support.

        Args:
            timeout: Optional limit in seconds.
        """
        tasks = [t for t in self._tasks.values() if not t.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
