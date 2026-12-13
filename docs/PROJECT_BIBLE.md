# Warden — Project Bible

The Project Bible lives at the repository root, alongside its rendered PDF:

- **[`WARDEN_PROJECT_BIBLE.md`](../WARDEN_PROJECT_BIBLE.md)** — the full design
  document: architecture, threat model, database schema, roadmap and rationale.
- **`WARDEN_PROJECT_BIBLE.pdf`** — the same document, rendered.

This file used to be a byte-identical second copy. Two copies of a document
whose whole purpose is to be the single source of truth will drift, and a stale
bible is worse than no bible — so this is a pointer instead.

## Related documents

- **[`PROJECT_STATUS.md`](../PROJECT_STATUS.md)** — a hands-on audit of the
  implementation against the Bible, with everything that was verified by
  execution rather than assertion.
- **[`adr/`](adr/)** — Architecture Decision Records, one per non-trivial
  decision, in the order they were made.
- **[`demo_script.md`](demo_script.md)** — the timed walkthrough (§29).
- **[`diagrams/`](diagrams/)** — rendered architecture, sequence and state
  diagrams (§4, §12).
