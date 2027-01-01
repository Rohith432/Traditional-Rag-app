# Traditional RAG app

Ask questions about your own documents and get answers with checked citations. Classic two-step RAG: one search, then one answer.
Follow-up questions, saved conversations, and answers in two forms: JSON for programs and a reading layout for people.

Works with OpenAI, Anthropic, Google, xAI (Grok), Groq and OpenRouter, or any server that speaks the OpenAI format, including
local ones such as Ollama. Changing provider means changing settings, not code.

**Status:** complete apart from testing with real models. Provider formats are tested against simulated servers only, and answer quality has
not been measured.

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

PDF, DOCX, DOC, PPTX, XLSX, CSV, TXT, Markdown, HTML, JSON, XML, code and images. Scans are read with Tesseract (English by default; set `OCR_LANGUAGES` for others).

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
| `POST /api/ask` | Answer with sources. `format` is `machine`, `human` or `both`; `conversation_id` is `new` or a saved one; `"debug": true` shows every step |
| `POST /api/ask/stream` | The same answer, with the draft in pieces first (server-sent events) |
| `GET /api/conversations` | Saved conversations; add `/{id}` to open, rename (`PATCH`) or `DELETE` one |
| `GET /api/schemas` | JSON Schemas of both answer forms and of errors |

## Develop

```bash
pip install -r requirements-dev.txt
python -m pytest              # no network or keys needed
python -m eval.run            # retrieval quality
```

More: [output schemas](docs/OUTPUT_SCHEMAS.md), [user guide](docs/USER_GUIDE.md), [development](docs/DEVELOPMENT.md), [experiments](docs/EXPERIMENTS.md),
[performance](docs/PERFORMANCE.md), [technology](docs/TECHNOLOGY.md), [review](docs/REVIEW.md), [architecture](docs/ARCHITECTURE.md), [research](docs/RESEARCH.md), [evaluation](docs/EVALUATION.md),
[security](docs/SECURITY.md), [agents](docs/AGENT_ARCHITECTURE.md), [to do](TODO.md).
