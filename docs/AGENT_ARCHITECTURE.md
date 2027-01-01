# Agent architecture

Agents build the software. They never run inside the RAG application.

```mermaid
flowchart TD
  O[Orchestrator] --> RQ[Research] --> AR[Architecture] --> I[Interfaces frozen]
  I --> IN[Ingestion] & CH[Chunking + embedding] & RT[Retrieval] & GE[Generation]
  AR --> EV[Evaluation set]
  IN & RT & GE --> BE[Backend] --> FE[Frontend]
  CH & RT & EV --> EX[Experiments]
  BE --> SE[Security] & PF[Performance]
  FE --> QA[QA]
```

The 12 roles and the files each may edit are in `devkit/memory/agent_registry.json`; tasks and dependencies are in
`task_registry.json`. `validate` rejects unknown agents, cycles and outputs outside an agent's files. `ready` holds
back tasks that would write the same file. These checks cover the plan; the diff is still reviewed before merging.

A role is a scope, not always a separate agent. The orchestrator does small or tightly linked tasks itself, because
each new agent pays again to load its context. Separate agents are for independent work and for review of work
by someone who did not write it.
