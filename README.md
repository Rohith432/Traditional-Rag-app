# Traditional RAG app

Ask questions about your own documents and get answers with checked citations. Classic two-step RAG: search, then one model call.

Works with OpenAI, Anthropic, Google, xAI (Grok), Groq and OpenRouter, or any server that speaks the OpenAI format, including
local ones such as Ollama. Changing provider means changing settings, not code.

**Status:** working first version. Provider formats are tested against simulated servers; no real provider has been called yet.

## Run

```bash
cp .env.example .env     # choose providers, add keys
docker compose up --build
```

Open http://localhost:8000 and enter your access key. Without Docker (Python 3.11+, plus Tesseract for scans):

```bash
pip install -r requirements.txt
set -a; . ./.env; set +a
uvicorn --factory app.api.main:create_app
```

## Choosing models

| Job | Providers | Required |
|---|---|---|
| Answers | openai, anthropic, google, xai, groq, openrouter, ollama, custom | For answers; search works without it |
| Embeddings | openai, google, voyage, openrouter, ollama, custom | No; without it, search is by keyword |
| Reranking | openrouter, custom | No |

Anthropic has no embedding model, so pair it with another provider. Each job can use a different one. After changing the embedding
model, re-index documents; until then they are found by keyword only.

To add an OpenAI-compatible provider, add one line to `PROVIDERS` in `app/providers.py`.

## Files

PDF, DOCX, DOC, PPTX, XLSX, CSV, TXT, Markdown, HTML, JSON, XML, code and images. Scans are read with Tesseract (English by default).

## API

Interactive reference at `/docs`. Send `Authorization: Bearer <key>`.

| | |
|---|---|
| `POST /api/documents` | Upload up to 20 files |
| `GET /api/documents` | List with status |
| `PUT`, `DELETE /api/documents/{id}` | Replace or delete |
| `POST /api/documents/{id}/reindex` | Process again |
| `GET /api/documents/{id}/file` | Original file |
| `POST /api/search` | Passages only |
| `POST /api/ask` | Answer with sources; `"debug": true` shows every step |

## Develop

```bash
pip install -r requirements-dev.txt
python -m pytest              # no network or keys needed
python -m eval.run            # retrieval quality
```

To try real models without a computer, add keys under Settings > Secrets and variables > Actions, then run **Live evaluation**
from the Actions tab.

More: [architecture](docs/ARCHITECTURE.md), [research](docs/RESEARCH.md), [evaluation](docs/EVALUATION.md),
[security](docs/SECURITY.md), [agents](docs/AGENT_ARCHITECTURE.md), [to do](TODO.md).
