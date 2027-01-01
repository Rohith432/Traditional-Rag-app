# Architecture

Status: built as a first version with cloud models. Choices marked *provisional* are settled by the experiments below, not by this document.

## Runtime

```mermaid
flowchart LR
  subgraph Ingestion
    F[Files] --> P[Parse + OCR] --> C[Clean] --> K[Chunk] --> M[Metadata] --> E[Embed] --> S[(SQLite: text, FTS5, vectors)]
  end
  subgraph Query
    Q[Question] --> QE[Embed query] --> V[Vector search]
    Q --> B[BM25]
    V --> R[Rank fusion]
    B --> R
    R --> X[Rerank] --> CT[Build context] --> L[LLM] --> A[Answer + checked citations]
  end
  S --> V
  S --> B
```

One retrieval pass and one answer per question. A follow-up in a conversation may first use one small model call, which only makes the
question complete. There are no loops, no tool use and no model deciding whether to search again. Too little evidence leads to an explicit "not in the documents" answer.

## Configurations compared

Accuracy figures are published ones and come from different datasets, so they are not comparable across rows.
Cost columns are expected, not measured. Our own measurements so far use keyword search or a stand-in embedder, so they cannot fill
this table honestly; see [EXPERIMENTS.md](EXPERIMENTS.md).

| | Configuration | Published evidence | Main weakness | Extra query cost |
|---|---|---|---|---|
| A | Fixed chunks + vector | Recall@5 0.587 (R03, whole documents) | Misses exact names and codes | None (baseline) |
| B | Recursive chunks + vector | Paragraph nDCG@10 0.500 vs fixed 0.486 (R04) | Needs usable structure | None |
| C | Semantic chunks + vector | nDCG@10 0.481, below fixed (R04) | Slower indexing for uncertain gain | None |
| D | BM25 + vector | Recall@5 0.695 (R03) | Fusion needs tuning | Keyword lookup, small |
| E | Vector + reranking | No isolated figure reviewed | Cannot recover what vector search missed | One paid call |
| F | Hybrid + reranking | Recall@5 0.816 (R03) | Slowest, and a third paid call | As E, plus keyword lookup |
| G | F + metadata filters | No isolated figure reviewed | Wrong metadata hides answers | Small |
| H | Parent-child | No isolated figure reviewed | Larger prompts | Parent lookup, more tokens |

**Leading candidate: F** (*provisional*, built and used by default), with owner filtering always on for access control. If reranking adds
less than it costs in latency, D is the fallback.

## Decisions

| ID | Decision | Why | Would reverse it |
|---|---|---|---|
| ADR-1 | Keep A as baseline; F leads | R03; BM25 and dense fail on different questions (R02) | E3, E4 show no held-out gain |
| ADR-2 | Structure-aware recursive chunks, 512-token cap to start | R04, R05, R06 | E1 |
| ADR-3 | SQLite with FTS5 and sqlite-vec | One file, atomic deletes, fast enough (below) | More than ~250,000 chunks per owner, or several writers; then Qdrant |
| ADR-4 | pypdfium2 text, pdfplumber tables, Tesseract OCR | R07; permissive licences | Parser tests on real files |
| ADR-5 | Cloud models first, any provider, chosen in settings | Owner's decision; most vendors share the OpenAI format (R12, R14) | Cost, privacy or offline use; local servers already fit the same interface |
| ADR-6 | FastAPI and plain modules, no RAG framework | The pipeline is a dozen steps; each must be swappable and measurable | Integrations we would otherwise rewrite |
| ADR-7 | One LLM call; citations checked in code; abstention allowed | R08, R09 | Generation experiments |
| ADR-9 | Each file is parsed in a separate, limited process | PDFium crashed the server when two PDFs were read at once; hostile files | A faster safe parser |
| ADR-10 | Complete follow-ups before the single search; earlier answers are never evidence | Recall@5 rose from 0.39 to 0.52 on questions that need context, in one benchmark | A retriever trained on conversations |
| ADR-11 | Cache exact repeats only, per user | Near-match caches gave 4.7 to 34% wrong answers in one study | Proof of a safe method on our data |
| ADR-12 | The model writes cited text; code builds JSON and the reading layout | One provider refuses both together; works with every provider | A provider-neutral citation format |
| ADR-13 | Rules find the intent. It can widen the search, limit a summary or comparison to named documents, change the format, or skip the search for a greeting or an empty request. When unsure, search normally | Misrouting "no search" is the least reliable choice | A labelled set showing a model does better |
| ADR-14 | After the one search, rules look at the passages again. They can turn a plain question into a list or steps, use more passages of the same search, and suggest questions to tap. They never search again or call a model | A second search would make this corrective RAG, which the brief rules out | Reclassifying by model measured to do better |
| ADR-15 | Show the draft while it is written, then replace it with the checked answer | Checks need the whole answer; hiding the draft makes people wait | Checks that work sentence by sentence |
| ADR-8 | Python retrieval metrics are the gate; RAGAS is secondary | LLM judges can be wrong | Agreement with human labels |

### Measured: storage spike

2-core cloud machine, 384-dimension random unit vectors, 30 queries, top 20, 1 January 2027.

| Chunks | sqlite-vec median | FAISS flat median | Same top 20 |
|---|---|---|---|
| 10,000 | 3.7 ms | 0.7 ms | 100% |
| 50,000 | 22.5 ms | 4.5 ms | 100% |
| 100,000 | 44.9 ms | 13.6 ms | 100% |

FAISS is 3 to 5 times faster, but needs separate code to keep text, permissions and deletes in step. The
~250,000 limit extrapolates this line to about 110 ms. Risk: sqlite-vec is still pre-1.0 (0.1.9).

## Modules

`app/` holds `ingestion`, `chunking`, `storage`, `retrieval`, `generation`, `api` and `providers.py`; `web/` is the
interface and `eval/` the benchmark. Embedder, Reranker and LLM are typed interfaces in `app/interfaces.py`, chosen by
settings. Vectors are stored per embedding model, so switching models never mixes incompatible vectors.

## Experiments

| ID | Varies | Held fixed |
|---|---|---|
| E1 | 256, 512, 768, 1024, 1536 tokens; 0, 12, 25% overlap; fixed, recursive, semantic, parent-child | Dense retrieval, one embedder |
| E2 | Embedding models | Best chunking from E1 |
| E3 | Dense, BM25, RRF at k=10 and 60, weighted fusion; top-k; threshold | E1, E2 winners |
| E4 | No reranker and two or more rerankers; 10, 20, 50 candidates | E3 winner |
| E5 | Prompt (version 1 against 2), context order, context limit, follow-up completion | E4 winner |
| E6 | Ablations, one component removed at a time | Final configuration |

Most small embedding models stop at 512 tokens, so larger sizes in E1 need a long-context model; otherwise the
extra text is silently cut. Tuning uses a development split, and final numbers come from a held-out split.
