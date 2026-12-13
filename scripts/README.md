# Scripts

| Script | Purpose |
|---|---|
| `inject_failure.py` | Inject or clean up a failure scenario in the target stack: `--scenario <name> [--clean]` |
| `record_agent_responses.py` | Record a real investigation against a live model, for the test replay layer |
| `gen_constraints.py` | Regenerate `constraints.txt`, the exact dependency versions the tests were verified on |
| `harnesses/` | One script per roadmap milestone (weeks 3–10), each demonstrating it end to end |

Run everything from the repository root, e.g. `python scripts/harnesses/week6_harness.py`.
