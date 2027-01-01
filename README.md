# Traditional RAG app

A document question-answering system built as classic two-step RAG: retrieve, then generate, with citations.

**Status: research and design are written. The application itself is not built yet.**

| Read | For |
|---|---|
| [docs/RESEARCH.md](docs/RESEARCH.md) | What the papers say, and where they disagree |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design, configurations A to H, decisions |
| [docs/AGENT_ARCHITECTURE.md](docs/AGENT_ARCHITECTURE.md) | How development work is divided |
| [docs/TOKEN_OPTIMIZATION.md](docs/TOKEN_OPTIMIZATION.md) | Environment and token strategy |
| [TODO.md](TODO.md) | What is next and what is blocked |

## Development toolkit

Needs Python 3.10 or newer; tests need `pytest`.

```bash
python devkit/orchestrator.py validate      # check the plan
python devkit/orchestrator.py ready         # tasks that can start now
python devkit/orchestrator.py context T03   # context for one task
python -m pytest devkit/tests
```
