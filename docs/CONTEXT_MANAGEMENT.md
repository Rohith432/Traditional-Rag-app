# Context management

| Tier | Contents | Rule |
|---|---|---|
| 1 | Task, acceptance criteria, constraints, input files | Always included; too large means split the task |
| 2 | Decisions with matching tags, up to 4 matching findings | Added while the budget lasts |
| 3 | Past experiments | Only with `tier3=True` |

Anything left out is listed by name, so an agent knows what it did not see. Likely secrets are redacted, and research
text is labelled untrusted. Each fact lives in one JSON file under `devkit/memory/`; documents point to it.

`python devkit/orchestrator.py checkpoint` writes `CHECKPOINT.md`, which is enough to resume in a new session.
