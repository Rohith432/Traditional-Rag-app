# Research report

Reviewed 1 January 2027. The structured record, with URLs and limits for each source, is
`devkit/memory/research_index.json`; search it with `python devkit/orchestrator.py research "<topic>"`.

**How sources were read.** R01 to R07 were read for method, results and limitations through a page-extraction
tool, not line by line. R08, R10 and R11 were read as abstracts and excerpts, and R09 for its first two thirds.
Those four support decisions here but should not settle one alone.

## What the evidence says

### Retrieval
- Hybrid search plus reranking had the best published result of those reviewed: Recall@5 of 0.816, against 0.695
  for hybrid, 0.644 for BM25 and 0.587 for dense [R03]. That study used whole finance documents and commercial models.
- BM25 is not reliably better or worse than dense. It won in R03 and on SQuAD [R02], lost on Natural Questions
  [R02], and came last in R07. It has to be measured on our own documents.
- HyDE and corrective RAG both scored below plain hybrid in R03, so staying with traditional RAG costs nothing there.
- Weighted score fusion slightly beat reciprocal rank fusion (0.726 against 0.716 at k=10) [R03]. It needs tuning
  data, so RRF is the starting point and weighted fusion is an experiment.

### Chunking
- Simple structure-based chunks matched or beat semantic and LLM-guided ones for search across a collection [R04],
  and semantic chunking's gains did not consistently justify its cost [R05].
- R11 appears to disagree, but its weak baseline cuts by character. R04 and R05 cut by token or sentence.
- Size depends on the question: 64 to 128 tokens for short facts, 512 to 1024 for long or technical answers [R06].
- Overlap is disputed: 25% helped clearly in R07, one sentence did not in R05. It is an ablation here.

### Document parsing
- pdfplumber was best on tables; pypdfium2 and PyMuPDF were several hundred times faster than Unstructured [R07].
- In R03, 73 of 100 sampled retrieval failures came from table structure, so tables get their own handling.
- PyMuPDF is AGPL or commercial. pypdfium2 is BSD/Apache, so it is the safer default.

### Generation
- Retrieval makes models more accurate but not reliably willing to decline [R08, R09].
- More context has a price: going from 5 to 10 chunks lowered correct abstention from 56.8% to 51.7% [R09].
- Strict "context only" prompts also cause refusals of answerable questions [R09], so both error types are measured.

### Embedding models
The first version uses cloud embeddings. For later local use, bge-small-en-v1.5 averaged 53.9 on BEIR and e5-small-v2 48.5 [R10].
Published averages only shortlist models; experiment E2 picks one.

## Existing skills

Several public RAG skills exist, including `rag-architect` (borghei/Claude-Skills, alirezarezvani/claude-skills) and
`rag-engineer` (sickn33/agentic-awesome-skills, MIT). They were assessed from registry listings, not full source.
None was installed: they are third-party instructions that would run with repository access, their listed guidance
overlaps this report, and one recommends semantic chunking as a fix, which R04 and R05 do not support. The useful
shared principle, that a design without retrieval numbers is only a hypothesis, is adopted.

## Gaps
- No headless browser was used: the workspace cannot reach research sites from its shell. Search and page-reading tools were used.
- Not yet covered: OCR quality, multilingual retrieval, context ordering, and RAGAS validity.
- No finding here has been reproduced on our own data yet.

## Bibliography

- **R01** [Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks (Lewis et al.)](https://arxiv.org/abs/2005.11401), 2020-05. Read: methods and results.
- **R02** [Dense Passage Retrieval for Open-Domain Question Answering (Karpukhin et al.)](https://arxiv.org/abs/2004.04906), 2020-04. Read: methods and results.
- **R03** [From BM25 to Corrective RAG: Benchmarking Retrieval Strategies for Text-and-Table Documents](https://arxiv.org/abs/2604.01733), 2026-04. Read: methods and results.
- **R04** [Beyond Chunk-Then-Embed: taxonomy and evaluation of chunking strategies](https://arxiv.org/abs/2602.16974), 2026-02. Read: methods and results.
- **R05** [Is Semantic Chunking Worth the Computational Cost?](https://arxiv.org/abs/2410.13070), 2024-10. Read: methods and results.
- **R06** [Rethinking Chunk Size for Long-Document Retrieval](https://arxiv.org/abs/2505.21700), 2025-05. Read: methods and results.
- **R07** [Empirical Evaluation of PDF Parsing and Chunking for Financial QA with RAG](https://arxiv.org/abs/2604.12047), 2026-04. Read: methods and results.
- **R08** [Sufficient Context: A New Lens on RAG Systems (ICLR 2025)](https://arxiv.org/abs/2411.06037), 2024-11. Read: abstract and excerpts.
- **R09** [DeclineCraft: A RAG Abstention Benchmark](https://arxiv.org/abs/2610.28340), 2026-10. Read: first two thirds of paper.
- **R10** [Granite Embedding R2 Models](https://arxiv.org/abs/2508.21085), 2025-08. Read: results excerpt.
- **R11** [A Systematic Investigation of Document Chunking Strategies and Embedding Sensitivity](https://arxiv.org/abs/2603.06976), 2026-03. Read: abstract and excerpts.
- **R12** [Gemini API: OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), checked 2027-01. Read: reference page.
- **R13** [Claude docs: embeddings](https://platform.claude.com/docs/en/build-with-claude/embeddings), checked 2027-01. Read: reference page.
- **R14** [OpenRouter: rerank endpoint](https://openrouter.ai/docs/api/api-reference/rerank/create-rerank.md), checked 2027-01. Read: reference page.
- **R15** [OpenAI: create chat completion](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/index.html), checked 2027-01. Read: reference page.
