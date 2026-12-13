# Diagrams

Source-of-truth Mermaid diagrams, extracted from the Project Bible so they can
be rendered independently and kept under review like any other source file.

| File | Bible section | What it shows |
|---|---|---|
| `01-component-architecture.mmd` | §4.1 | Every component, and the Tool Registry sitting between every agent and the real world |
| `02-request-lifecycle.mmd` | §4.3 | The full request sequence, including the loop-back edge from verification failure |
| `03-incident-state-machine.mmd` | §12.1 | The incident lifecycle, with `ESCALATED` as a first-class terminal state |

Render locally with the Mermaid CLI:

```bash
npx -y @mermaid-js/mermaid-cli -i 01-component-architecture.mmd -o 01-component-architecture.svg
```

GitHub renders `.mmd` contents inline when pasted into a fenced ```mermaid block,
which is how they appear in the Bible and the README.
