# Development

## Set up

Python 3.11 or newer. Tesseract is needed for scans and LibreOffice for old `.doc` files; without them, those files fail with a clear
message and everything else works.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # set RAG_API_KEYS; model settings can stay empty
set -a; . ./.env; set +a
uvicorn --factory app.api.main:create_app --reload
```

With no models set, search works by keyword and asking is off. The interactive API reference is at `/docs`.

## Where things are

| Path | What it does |
|---|---|
| `app/interfaces.py` | The types passed between modules, and the Embedder, Reranker and LLM interfaces |
| `app/config.py` | Every setting, read from the environment and checked at start |
| `app/providers.py` | Model providers over HTTPS |
| `app/ingestion/parsers.py` | File to text blocks, with page and section |
| `app/ingestion/numbering.py` | Works out Word's automatic clause numbers |
| `app/ingestion/pictures.py` | Text recognition, its time limit and its warnings |
| `app/scripts.py` | Keyword search for languages written without spaces |
| `app/ingestion/sandbox.py` | Runs the parser in a separate, limited process; optional malware scan |
| `app/ingestion/pipeline.py` | Background work: parse, chunk, embed, store |
| `app/chunking/chunkers.py` | Blocks to chunks |
| `app/storage/sqlite.py` | All database access |
| `app/retrieval/pipeline.py` | Vector and keyword search, fusion, reranking |
| `app/generation/checks.py` | Checks citations and figures in an answer |
| `app/generation/generator.py` | Prompt, one model call, citation checks |
| `app/api/main.py` | HTTP API, sign-in and limits |
| `web/` | The interface: plain HTML, CSS and JavaScript, no build step |

A question goes through one search and at most one answer model call. Design reasons are in [ARCHITECTURE.md](ARCHITECTURE.md).

## Add a provider

If it speaks the OpenAI format, add one line to `PROVIDERS` in `app/providers.py`: base address, the name of its key variable, and the
roles it supports (`llm`, `embedding`, `rerank`). `Provider` has fields for the usual differences, such as the name of the token limit.

If it uses another format:

1. Write a class with a `signature` and the method from the matching interface in `app/interfaces.py`. Use `Http` for requests: it
   handles retries and keeps the key out of errors.
2. Give the provider its own `wire` value and choose your class in `make_llm`, `make_embedder` or `make_reranker`.
3. Raise `ProviderError` for failures. Its message is shown to users.

An embedder's `signature` must change whenever its vectors stop being comparable. Add tests to `tests/unit/test_providers.py`, which uses
a simulated server. Add the provider and key to `.env.example`.

## Add a parser

In `app/ingestion/parsers.py`:

1. Add the extension to `SUPPORTED`, and its first bytes to `magic` in `check_type` if it is a binary format.
2. Write a function that returns `Parsed(blocks, warnings)`. Keep blocks in reading order. Set `page` and `section` when the file has
   them, and `kind` to `text`, `table` or `code`. Give a table its `header`.
3. Call it from `parse`.
4. Raise `ParseError` with a message a user can act on. Add a warning for anything left out.
5. Raise `VERSION` when existing output changes. It is stored with each document; documents are not re-indexed by themselves.

Files are untrusted: set limits, and never run macros or load outside content. To let the interface open a type, it must be safe to
show and listed in both `SAFE_VIEW` in `app/api/main.py` and `VIEWABLE` in `web/app.js`. Never add HTML or SVG.

## Add a chunking strategy

`CHUNK_STRATEGY` accepts `recursive` (the default), `fixed`, `semantic` and `parent_child`. To add one:

1. Handle it in `chunk_blocks` in `app/chunking/chunkers.py`.
2. Add its name to the check in `load_settings` in `app/config.py`.
3. Keep `chunk.text == document_text[chunk.start:chunk.end]`. Citations depend on it. Extra words for search go in `context`.
4. Test it in `tests/unit/test_strategies.py`, and compare it using `python -m eval.run`.

`semantic` needs an embedding model and embeds sentences while indexing. `parent_child` searches small chunks and gives the model the
wider text around them. A new strategy applies to a document only after it is re-indexed.

## Change the interface

- Create elements with `el()` in `web/app.js`, which sets text and never parses HTML. File names, passages and answers are untrusted.
- The content policy blocks inline scripts, inline styles and outside resources. Use classes and the colour variables in `style.css`.
- Call `announce()` or `tell()` when something changes, so screen readers hear it.
- Check 375 px, 1280 px, dark mode and the keyboard.

## Tests

```bash
python -m pytest              # fake models, no network or keys
python -m tests.e2e_ui        # the interface in Chromium; first run: playwright install chromium
python -m eval.run            # retrieval quality
```

Fake models and the `api` fixture are in `tests/conftest.py`. `python -m tests.e2e_ui <chromium path> <folder>` uses your own browser and
saves screenshots to an existing folder. `eval.run` uses real providers, which may cost money, if they are set in the environment.

The test browser has no PDF viewer, so the browser check confirms which PDF is handed to the new tab, not how it looks there.

## Database

Everything is in `DATA_DIR`: `rag.db` (SQLite) and `files/` (the originals). Back up both together, with the server stopped.

- `documents`, `chunks` and `audit` are ordinary tables. Each user has their own keyword index, listed in
  `keyword_tables`, so one user's files never affect another's scores.
- Each embedding model has its own vector table, listed in `vector_tables`. After a model change, old documents are found by keyword
  only until they are re-indexed.
- Every read for a user filters by `owner` inside the SQL. Keep it that way in new queries.
- New content replaces old content in one transaction, so a failed re-index leaves the old version searchable.
- Documents left unfinished by a restart are picked up at the next start.
- Tables are created at start if missing. To add a column, put it in `SCHEMA` and in `ADDED`, which updates older databases. There is no
  other migration system.

Run one server process. Rate limits and the indexing queue are kept in its memory.
