# Token usage report

**Measured usage: none.** This session does not expose token counts, so no usage or cost is claimed.

## Estimated context sent per task

`python experiments/context_size.py`, 4 characters per token, over the 13 tasks open at the time:

```
A full project: mean 8307, total 107992 over 13 tasks
B compact project: mean 692, total 8998 over 13 tasks
C task-specific: mean 402, total 5230 over 13 tasks
```

This compares the size of what would be sent, nothing more. The controlled A/B/C trial, which needs completion rate,
quality, time and cost from real agent runs, **has not been run**. Until it is, the claim that smaller context keeps
quality is unproven. C will also grow as tasks gain input files.

Once a provider reports usage, `Ledger` records it and `orchestrator.py usage agent|phase|model|task` totals it,
keeping measured and estimated figures apart.
