"""The grader accepts correct diagnoses in any wording and rejects wrong or vague ones."""

import pytest

from tests.failure_injection.grading import _RULES, names_fault
from tests.failure_injection.scenarios import get_scenario

RIGHT = [
    # Warden's own words, from nightly run 12: correct, but scored 0.534 by embeddings.
    (
        "disk_pressure",
        "The backend issue is due to insufficient disk space in the target_backend-api container, "
        "causing write operations to fail.",
    ),
    ("disk_pressure", "The /data volume is full: no space left on device."),
    ("disk_pressure", "The container has run out of storage."),
    # From a recorded investigation.
    (
        "dependency_outage",
        "The backend failure might be due to issues with the 'target_backend-api' container. The "
        "'target_postgres' container is exited and unhealthy, which could impact the API.",
    ),
    ("dependency_outage", "The backend cannot connect to PostgreSQL."),
    ("dependency_outage", "The database is not running."),
    ("dependency_outage", "The backend is running but its database is unreachable."),
    ("oom_kill", "The backend was OOMKilled."),
    ("oom_kill", "The backend container exceeded its memory limit and was killed."),
    ("bad_deploy", "The backend fails on startup with a RuntimeError in release 2.0."),
    ("bad_deploy", "A recent deployment introduced a crash."),
    ("slow_death", "The health endpoint is responding slowly."),
    ("slow_death", "Health checks are timing out."),
]

WRONG = [
    # The vague guess the old disk scenario produced.
    *((name, "Container failure or recent deployment.") for name in _RULES),
    *(
        (name, "The backend failure could be due to one or more containers not running.")
        for name in _RULES
    ),
    *(
        (
            name,
            "It could be a full disk, or an out of memory kill, or the database is down, "
            "or a failed deployment, or high latency.",
        )
        for name in _RULES
    ),
    ("disk_pressure", "Disk space is sufficient."),
    ("disk_pressure", "There is no evidence of a full disk."),
    ("disk_pressure", "The backend failed because the database is down."),
    ("dependency_outage", "The database is healthy but the backend is down."),
    ("dependency_outage", "The backend container has crashed."),
    ("dependency_outage", "The backend fails even though it reads the database."),
    ("oom_kill", "Memory usage is normal."),
    ("oom_kill", "The backend was not killed for running out of memory."),
    ("bad_deploy", "The backend container has crashed."),
    ("bad_deploy", "There was no recent deployment failure."),
    ("slow_death", "The backend is down."),
    ("slow_death", "The backend has database connection timeouts."),
]


@pytest.mark.parametrize(("scenario", "diagnosis"), RIGHT)
def test_correct_diagnosis_is_accepted(scenario: str, diagnosis: str) -> None:
    """Wording varies between runs; meaning is what counts."""
    assert names_fault(scenario, diagnosis)


@pytest.mark.parametrize(("scenario", "diagnosis"), WRONG)
def test_wrong_or_vague_diagnosis_is_rejected(scenario: str, diagnosis: str) -> None:
    """Mentioning the right words is not enough."""
    assert not names_fault(scenario, diagnosis)


@pytest.mark.parametrize("scenario", _RULES)
def test_each_expected_cause_matches_only_its_own_scenario(scenario: str) -> None:
    """The scenarios' reference answers do not satisfy each other's rules."""
    expected = get_scenario(scenario).expected_root_cause
    assert [name for name in _RULES if names_fault(name, expected)] == [scenario]
