# Technology choices

Checked 1 January 2027. Versions and licences come from each package's record at `https://pypi.org/pypi/<name>/json`. Source ids such as R07
are in [RESEARCH.md](RESEARCH.md). "Judgement" marks a reason that rests on neither a source nor a measurement.

## Summary

| Part | Chosen | Main reason |
|---|---|---|
| Framework | FastAPI and plain modules | A dozen steps, each swappable and measurable (ADR-6) |
| Vector store | SQLite with sqlite-vec | One file, one transaction for deletes; 44.9 ms at 100,000 chunks |
| Parsers | pypdfium2, pdfplumber, Tesseract | Speed, tables and permissive licences |
| Keyword index | SQLite FTS5 | Already in the same database |
| Embeddings | Cloud, any provider | Owner's decision (ADR-5); model not yet chosen |
| Evaluation | Our own Python metrics | LLM judges are unreliable on single answers |
| Frontend | Plain HTML, CSS and JavaScript | Three files, no build step |

## Framework

| Option | Version, licence | Verdict |
|---|---|---|
| **FastAPI** | 0.170.9, MIT | Chosen for the API. Each pipeline step stays in our own code |
| LangChain | 1.7.1, MIT | Not used. Judgement: it would hide the steps we need to measure |
| LlamaIndex | 0.14.26, MIT | Not used, for the same reason |
| Haystack | 3.6.0, Apache-2.0 | Not used, for the same reason; 21 direct dependencies |

We would reconsider if we had to rewrite integrations that a framework already has.

## Vector store

| Option | Version, licence | Verdict |
|---|---|---|
| **sqlite-vec** | 0.1.9, MIT or Apache-2.0 | Chosen. Text, permissions, keywords and vectors are deleted together. Risk: not yet 1.0 |
| FAISS (CPU) | 1.16.1, MIT | 3 to 5 times faster in our test (13.6 ms at 100,000), but needs extra code to stay in step with the database |
| Qdrant (client) | 1.21.0, Apache-2.0 | The next step beyond about 250,000 chunks per owner, or with several writers. That limit is extrapolated. Needs its own server |
| pgvector (Python client) | 0.5.1, MIT | Not tested. Judgement: sensible if the app already ran on PostgreSQL |
| Chroma | 1.5.9, Apache | Not tested. 28 direct dependencies |
| LanceDB | 0.42.1, Apache | Not tested |

Timings are medians on a 2-core machine with random 384-dimension vectors; see [ARCHITECTURE.md](ARCHITECTURE.md).

## Parsers

| Option | Version, licence | Verdict |
|---|---|---|
| **pypdfium2** | 5.16.1, BSD-3-Clause and Apache-2.0 | Chosen for PDF text: 0.003 to 0.004 seconds a page, as fast as PyMuPDF (R07) |
| **pdfplumber** | 0.11.11, MIT | Chosen for tables: ranked first overall and on tables (R07) |
| **Tesseract** (via pytesseract) | 0.3.13, Apache-2.0 (wrapper) | Chosen for pages without text. Runs locally. Neither OCR study we read tested it (R16, R17) |
| PyMuPDF | 2.3, AGPL-3.0 or commercial | Rejected as default because of its licence |
| Unstructured | 0.27.40, Apache-2.0 | Rejected: about 1.9 seconds a page (R07) and 25 direct dependencies |
| Docling | 2.159.2, MIT | Not tested. Worth trying if tables or scans fail on real files |

Other formats use python-docx 1.2.0 (MIT), python-pptx, openpyxl and Beautiful Soup 4.15.0 (MIT).

## Keyword index

| Option | Version, licence | Verdict |
|---|---|---|
| **SQLite FTS5** | Part of SQLite (3.55.0 here) | Chosen. Its ranking matched BM25 with k1=1.2 and b=0.75 in our check, inside the usual range (R27) |
| bm25s | 0.3.18, MIT | Not needed: a second index to keep in step |
| rank-bm25 | 0.2.2, Apache-2.0 | Rejected: last release February 2022 |
| Tantivy (Python) | 0.27.0, MIT | Not tested. An option if language support becomes the priority |

**Known weakness:** with the current tokenizer, Chinese sentences are indexed as one term and Hindi words break into fragments. See RESEARCH.md.

## Embeddings

| Option | Evidence | Verdict |
|---|---|---|
| **Cloud, through one interface** | Most vendors share the OpenAI format (R12, R14); Anthropic has no embedding model (R13) | Chosen by the owner. Experiment E2 picks the model |
| bge-small-en-v1.5, local | BEIR average 51.7 (R10) | Shortlisted for offline English use |
| e5-small-v2, local | BEIR average 49.0 (R10) | Behind bge-small on that average |
| granite-embedding-english-r2, local | BEIR average 53.1, 8,192 tokens of input, Apache-2.0 (R10, vendor figures) | Shortlisted if chunks grow past 512 tokens |

The three local models are for English. Other languages need a multilingual model, especially when question and document languages differ (R19).
Running models locally would add sentence-transformers (6.3.0, Apache-2.0) or a local server such as Ollama, which already fits the interface.

## Evaluation tools

| Option | Version, licence | Verdict |
|---|---|---|
| **Our own metrics** (`eval/run.py`) | In this repository | Chosen as the gate: recall, MRR and nDCG against labelled passages, repeatable and free (ADR-8) |
| RAGAS | 0.4.4, Apache-2.0 | Second opinion only. An older version ranked systems well, but got 21 to 44% of context labels right (R23) |
| DeepEval | 4.3.7, Apache-2.0 | Not tested. Judgement: also relies on LLM judges, so the same caution applies |

## Frontend

| Option | Version, licence | Verdict |
|---|---|---|
| **Plain HTML, CSS and JavaScript** | In `web/` | Chosen. No build step or packages, and a strict content policy is simple to keep |
| Streamlit | 1.69.0, Apache-2.0 | Not used. Judgement: quick for demos, but a second server beside the API |
| Gradio | 6.34.0, Apache-2.0 | Not used, for the same reason; 28 direct dependencies |
| React or similar | Not checked | Not used. Judgement: a build step is not justified for two screens |

Dependency counts are the direct, non-optional requirements listed on PyPI.
