"""Decide whether a diagnosis names the injected fault.

Embedding similarity was used first and proved unusable as a pass mark: "insufficient
disk space in the target_backend-api container, causing write operations to fail"
scored 0.534 against "High disk space pressure on container storage volume partition",
below the 0.55 threshold and close to the ~0.43 of unrelated text. Each rule here says
in words what a correct answer must contain, so a verdict can be read and argued with.
"""

import re

# Every pattern of a fault must match within one clause: "the database is healthy but
# the backend is down" mentions a database and an outage, but not a database outage.
_CLAUSE = re.compile(
    r"[.;]\s+|\b(?:but|however|although|though|while|whereas|or|and not|rather than|instead of)\b",
    re.IGNORECASE,
)

# Phrases containing "not" or "no" that describe a fault rather than rule one out.
_DOWN = (
    r"\b(?:down|outage|stopped|exited|offline|unavailab\w+|unreachable|inaccessible|unresponsive|crashed"
    r"|terminated|(?:not|isn't) (?:running|reachable|responding|available|accessible|up)"
    r"|(?:cannot|can't|could not|unable to|fail\w* to) (?:connect|reach)"
    r"|connect\w* (?:refused|failures?|errors?|issues?|problems?|failed)"
    r"|(?:postgres\w*|database|db)\b[^.]{0,30}\bfail\w*)\b"
)
_NO_SPACE = (
    r"\b(?:no (?:free |more |available )?(?:disk |storage )?space|not enough|insufficient|full"
    r"|filled|exhaust\w+|pressure|(?:ran|run|runs|running) out|out of|lack\w*"
    r"|low|shortage|limit\w*|capacity)\b"
)

_RULES: dict[str, tuple[str, ...]] = {
    "dependency_outage": (r"\b(?:target_)?postgres\w*|\bdatabase\b|\bdb\b", _DOWN),
    "oom_kill": (
        r"\bout[- ]of[- ]memory\b|\boom\w*|\bmemory (?:leak\w*|exhaust\w+|pressure|limits?)\b"
        r"|\b(?:insufficient|excessive|high|exceed\w*)\b[^.]{0,30}\bmemory\b",
    ),
    "bad_deploy": (
        r"\b(?:deploy\w*|release|start-?up|start(?:ing|s)? up|initiali[sz]\w*|syntax"
        r"|runtimeerror|exception)\b",
        r"\b(?:crash\w*|fail\w*|errors?|exception|bugs?|bad|broken|faulty|runtimeerror)\b",
    ),
    "disk_pressure": (r"\b(?:disk|storage|volume|partition|filesystem|space)\b", _NO_SPACE),
    "slow_death": (
        r"\blatency\b|\bslow\w*|\bdegrad\w+|\b(?:response|health[- ]?checks?|requests?|endpoint)\b"
        r"[^.]{0,40}\b(?:time[- ]?outs?|timed out|timing out|delay\w*|too long)\b",
    ),
}

# What is left of a clause after the fault wording is removed must not rule the fault out.
_DENIED = re.compile(
    r"\b(?:not|no|never|without|unlikely|normal|healthy|sufficient|ruled out)\b|n't\b",
    re.IGNORECASE,
)

# Listing every possible cause is not a diagnosis.
MAX_FAULTS_NAMED = 2


def faults_named(diagnosis: str) -> set[str]:
    """Return every scenario whose fault the text asserts.

    Args:
        diagnosis: A hypothesis summary written by the Planner.

    Returns:
        Names of the matching scenarios, possibly empty.
    """
    named = set()
    for clause in _CLAUSE.split(diagnosis):
        for scenario, patterns in _RULES.items():
            if not all(re.search(p, clause, re.IGNORECASE) for p in patterns):
                continue
            rest = clause
            for pattern in reversed(patterns):  # the state first: it may contain the subject
                rest = re.sub(pattern, " ", rest, flags=re.IGNORECASE)
            if not _DENIED.search(rest):
                named.add(scenario)
    return named


def names_fault(scenario_name: str, diagnosis: str) -> bool:
    """Return True if the diagnosis names this scenario's fault, without naming them all."""
    named = faults_named(diagnosis)
    return scenario_name in named and len(named) <= MAX_FAULTS_NAMED
