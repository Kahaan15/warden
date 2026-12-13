"""Regenerate constraints.txt from Warden's installed dependency closure.

pyproject.toml declares ranges so the package stays installable across
environments; constraints.txt records the exact versions the suite was
verified against, so a reviewer can reproduce them::

    pip install -e ".[dev]" -c constraints.txt

Walks the requirement graph from the declared dependencies rather than
freezing the whole interpreter, which would pin unrelated packages.
"""

import importlib.metadata as md
import pathlib
import tomllib

from packaging.requirements import Requirement

data = tomllib.loads(pathlib.Path("pyproject.toml").read_text(encoding="utf-8"))
roots = data["project"]["dependencies"] + data["project"]["optional-dependencies"]["dev"]

seen: dict[str, str] = {}
queue = [Requirement(r).name for r in roots]

while queue:
    name = queue.pop()
    key = name.lower().replace("_", "-")
    if key in seen:
        continue
    try:
        dist = md.distribution(name)
        seen[key] = dist.version
    except md.PackageNotFoundError:
        continue
    for raw in dist.requires or []:
        req = Requirement(raw)
        # skip optional extras we do not install
        if req.marker and not req.marker.evaluate({"extra": ""}):
            continue
        queue.append(req.name)

header = (
    "# Exact versions this project was verified against.\n"
    "#\n"
    "# pyproject.toml carries ranges so the package stays installable; this file\n"
    "# reproduces the environment the test suite and ADR-012's structured-output\n"
    "# behaviour were confirmed on. It covers only Warden's dependency closure,\n"
    "# not whatever else happens to be in the interpreter.\n"
    "#\n"
    '#   pip install -e ".[dev]" -c constraints.txt\n'
    "#\n"
    "# Regenerate with: python scripts/gen_constraints.py\n"
    "\n"
)
lines = [f"{name}=={version}" for name, version in sorted(seen.items())]
pathlib.Path("constraints.txt").write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
print(f"wrote {len(lines)} pinned packages")
