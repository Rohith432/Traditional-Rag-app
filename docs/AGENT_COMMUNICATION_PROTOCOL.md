# Agent communication protocol

Agents exchange task records and files, not conversation history.

**Input:** the output of `python devkit/orchestrator.py context <task id>`.

**Result:** every task returns only this:

```json
{"task_id": "", "status": "done|blocked", "changed_files": [], "decisions": [], "tests": "", "results": "", "blockers": [], "next": ""}
```

The orchestrator reads the diff, runs the tests itself, then updates `task_registry.json`. A claim of passing tests
is not accepted without that run. Anything already in shared memory is referenced by ID, not repeated.
