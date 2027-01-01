# Token optimization

## Environment, checked 1 January 2027

| Item | Found |
|---|---|
| Hardware | 2 CPU cores, 7.8 GB RAM, no GPU |
| Tools | Python 3.13, Node 22, Docker client, Tesseract, LibreOffice, Playwright (no browser installed) |
| Reachable | PyPI, npm, GitHub repository, web search and page reading |
| Blocked from the shell | huggingface.co, arxiv.org |
| Agents | Native subagents, parallel runs, file system, terminal |
| Application LLM key | None available |
| Token counts, prompt-cache hits and pricing | Not exposed to this project by the session |

## What saves the most here, in order

1. Do work in code rather than a model: metrics, validation, parsing.
2. Send each agent only its own task context.
3. Start fewer agents. Small, linked tasks stay with the orchestrator.
4. Save research once with its limits, and search that before the web.
5. Retry with the specific error, and stop at once on access or size errors.

## For the RAG application

Parsing and keyword search run locally. Embedding, optional reranking and the answer are paid calls. Unchanged text is
not embedded again on re-index or replace, and nothing is sent to the answer model when no passage matches. Top-k and context size are tuned for accuracy first: a cheaper setting is kept only if held-out recall,
correctness and citation accuracy do not drop.
