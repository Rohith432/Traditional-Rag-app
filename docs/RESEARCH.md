# Research report

Reviewed 1 January 2027. The structured record, with URLs and limits for each source, is
`devkit/memory/research_index.json`; search it with `python devkit/orchestrator.py research "<topic>"`.

**How sources were read.** R01 to R11 and R16 to R28 were read for method, results and limits through a
page-extraction tool that answers questions about a page. That is not line-by-line reading: figures drawn as charts
were not seen, and some pages were stored copies. R09 was read in two parts. R12 to R15 are vendor reference pages.

## What this means for our defaults

None of these values has been tested on our own documents with real models. "Keep" means no evidence here
justifies changing it before an experiment does.

| Default | Verdict | Why | Test |
|---|---|---|---|
| `top_k` 6 | Keep | Going from 5 to 10 chunks cost 5.1 points of correct abstention [R09]. Accuracy gains from more were small: 1.7 points from 5 to 10 in one setup [R21], 1 to 1.5 from 20 to 50 [R20]. Nothing singles out 6 over 5 or 8. | E3: 4, 6, 8, 10 |
| 4,000 context tokens | Keep; it rarely applies | Six full 512-token chunks come to about 3,300 by our own estimate, so `top_k` is the real limit. With 1,536-token parents, only two full ones fit. | E5, with parent-child |
| Best-first order | Keep | Middle positions were weakest in controlled tests [R20], but with real retrieval no order reliably beat shuffling [R21]. At six chunks, reordering is not worth the code. | E5: best-first and best-last |
| RRF k=60 | Weakest default; test first | It was tuned for fusing 30 systems [R28]. With two lists, k=10 scored 0.716 against 0.695, and equal-weight score fusion 0.726 [R03]. | E3: k=10, 60; weighted 0.5 |
| 512-token chunks | Keep | Inside the range that suited longer answers; 64 to 128 suited short facts [R06]. Splitting on structure has better support than any one size [R04, R11]. | E1 |
| 64 overlap (12.5%) | Unsettled | 25% helped clearly in R07; one sentence did not in R05. | E1: 0, 12, 25% |

**Why k=60 may not suit two short lists.** This is our arithmetic, not a published result. We fuse two lists of 30.
At k=60, a chunk ranked last in both scores 2/90 = 0.022, which beats a chunk ranked first in only one
(1/61 = 0.016). Any overlap therefore outranks every single-list winner, including an exact product code that only
keyword search found. At k=10 the order reverses (0.050 against 0.091). `RRF_K` is a constant in
`app/retrieval/pipeline.py`, so testing it needs a small code change. A reranker would hide much of the effect.

**`candidates` 30 is also open.** R03 found 20 too few to rerank and 100 better than 50. R24 found that very deep
reranking often ends up worse than none. Test 30, 50 and 100 in E4.

## What the evidence says

### Retrieval
- Hybrid search plus reranking had the best published result in R03: Recall@5 of 0.816, against 0.695 for hybrid,
  0.644 for BM25 and 0.587 for dense. That study used whole finance documents and commercial models.
- BM25 is not reliably better or worse than dense. It won in R03 and on SQuAD [R02], lost on Natural Questions
  [R02], and came last in R07. It has to be measured on our own documents.
- BM25's usual settings are k1 from 1.2 to 2 and b from 0.5 to 0.8, and the best values depend on the collection [R27].
  SQLite's built-in ranking matches k1=1.2, b=0.75 exactly in our check (200 random documents, SQLite 3.55.0).
  FTS5's ranking function takes column weights, not these two values, so tuning them would need other code.
- HyDE and corrective RAG both scored below plain hybrid in R03, so staying with traditional RAG costs nothing there.
- Weighted score fusion does not need tuning to be competitive: equal weights were the best fusion in R03 and raised
  the 18-language average from 0.415 (dense) to 0.578 in R18. Neither shows that it beats RRF on chunks like ours.

### Reranking: quality against latency
- The gain varies a lot: 0.695 to 0.816 Recall@5 in R03, but only 53.1 to 55.4 or 56.1 BEIR nDCG@10 in R10.
- It is not guaranteed. Several smaller rerankers failed to beat a strong fused run [R19], and depth can hurt [R24].
- No source reviewed gives a latency per query for a hosted reranker. We must measure it ourselves in E4.

### Chunking
- Simple structure-based chunks matched or beat semantic and LLM-guided ones for search across a collection [R04],
  and semantic chunking's gains did not consistently justify its cost [R05].
- R11 agrees on structure: two-paragraph groups came first and were cheap. Its very poor fixed-size result says
  little about our fixed option, because those chunks were only 100 characters long.
- Size depends on the question: 64 to 128 tokens for short facts, 512 to 1024 for long or technical answers [R06].

### Parent-child retrieval
- Merging children into parents added 3.4 points of evidence recall where answers span much text, but moved general
  long-document scores by 0.3 points or less, in both directions [R25].
- R26 uses parent-child search but never compares it with flat chunks, so it is not evidence of a gain.
- It stays an option, not the default. Test it on questions whose answers span several paragraphs.

### Document parsing and OCR
- pdfplumber was best on tables; pypdfium2 and PyMuPDF were several hundred times faster than Unstructured [R07].
- In R03, 73 of 100 sampled retrieval failures came from table structure, so tables get their own handling.
- PyMuPDF is AGPL or commercial. pypdfium2 is BSD/Apache, so it is the safer default.
- OCR loses retrieval quality even with strong tools: 70.0 with perfect text, 59.2 with the best system tested [R16].
  Wrong characters do most of the damage. So embedded PDF text is used first, and OCR only when there is none.
- Character accuracy alone is a poor check. Meaning carried by strikethrough or similar styling is lost [R17].
- Neither study tested Tesseract, which we use. Our warning to check numbers on scanned pages should stay.

### Languages other than English
- Hybrid helped most here: it beat both BM25 and dense in Spanish and in Hindi, and which one came second differed [R18].
- Keyword search cannot match a question in one language to a document in another. R19 had to translate the documents
  first. Across languages we depend on a multilingual embedding model.
- **Problem in our index.** Checked in SQLite 3.55.0 with our tokenizer setting, `porter unicode61`: a Chinese sentence becomes
  one single term, so words inside it cannot be found, and Hindi words break into consonant fragments. Spanish is split
  correctly, but stemmed with English rules. Until that changes, Chinese and Hindi need an embedding model.

### Generation and context
- The sources disagree on whether retrieval helps a model decline. It lowered abstention in R08 (Gemini 1.5 Pro from 100%
  to 18.6%) and raised correct abstention in R09 (17.1% to 56.4%). R09 counts only unanswerable questions. Neither
  result is good enough to trust the model alone, so "not found" is checked in evaluation.
- More context has a price: going from 5 to 10 chunks lowered correct abstention from 56.8% to 51.7% [R09]. Over 60% of
  questions had a strongly misleading passage in the dense top 10 [R21].
- A context-only prompt declined 93 to 99% of unanswerable questions, but also 33 to 78% of answerable ones [R09]. Ours
  is context-only, on purpose. Wrong refusals must therefore be reported next to wrong answers.

### LLM judges and RAGAS
- RAGAS ordered whole systems much as reference labels did (Kendall tau 0.73 to 0.87), but its individual context labels were
  right only 21 to 44% of the time [R23]. Those authors built a competing tool and tested a 2023 version.
- GPT-4o matched people on citation support 56% of the time, or 72.1% when people started from its labels [R22].
- Judges can also do well: in R09 the judge agreed with people (kappa 0.74) more than people agreed with each other (0.57).
- So ADR-8 holds. Use judges to compare systems, check a sample by hand, and never use them as the gate.

### Embedding models
The first version uses cloud embeddings. For later local use, bge-small-en-v1.5 averaged 51.7 on BEIR and e5-small-v2 49.0 [R10].
Published averages only shortlist models; experiment E2 picks one.

## Corrections to earlier versions

- **R10:** 53.9, 48.5 and 55.7 were labelled BEIR averages. They belong to a different 10-task benchmark (MTEB-v2 retrieval).
  The BEIR averages are 51.7, 49.0 and 52.3. The order of the three models is the same.
- **R11:** the weak baseline was blamed on cutting by character. Its size, 100 characters, matters at least as much.
  Its token-based versions were also tiny, at 50 tokens. 0.244 is that baseline's average, not an upper limit.
- **R08:** the earlier entry missed that retrieval lowered abstention, and that the 2 to 10% gain did not appear everywhere.
- **R03:** the earlier text said weighted fusion needs tuning data. Equal weights gave its best result. The RRF score of 0.716
  was for k=10, not the k=60 we use. Its reranking depth results are now recorded.

## Existing skills

Two public RAG skills were reviewed again; see [SKILLS.md](SKILLS.md). Neither was adopted.

## Gaps
- No finding here has been reproduced on our own data with real models.
- Not found: Tesseract's effect on retrieval, or the latency of hosted rerankers.
- Not extracted: results shown only in charts (R20 accuracy by position, R24 by depth, R03's other fusion settings),
  R11's parent-child score, and R23's faithfulness comparison.
- The original RAGAS paper was not read; the RAGAS figures come from R23.
- R17, R21, R25 and R26 are recent. R21 and R25 were read as preprints.
- The GitHub source of the public skills could not be opened; see SKILLS.md.

## Bibliography

- **R01** [Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks (Lewis et al.)](https://arxiv.org/abs/2005.11401), 2020-05. Read: methods and results.
- **R02** [Dense Passage Retrieval for Open-Domain Question Answering (Karpukhin et al.)](https://arxiv.org/abs/2004.04906), 2020-04. Read: methods and results.
- **R03** [From BM25 to Corrective RAG: Benchmarking Retrieval Strategies for Text-and-Table Documents](https://arxiv.org/abs/2604.01733), 2026-04. Read: methods and results.
- **R04** [Beyond Chunk-Then-Embed: taxonomy and evaluation of chunking strategies](https://arxiv.org/abs/2602.16974), 2026-02. Read: methods and results.
- **R05** [Is Semantic Chunking Worth the Computational Cost?](https://arxiv.org/abs/2410.13070), 2024-10. Read: methods and results.
- **R06** [Rethinking Chunk Size for Long-Document Retrieval](https://arxiv.org/abs/2505.21700), 2025-05. Read: methods and results.
- **R07** [Empirical Evaluation of PDF Parsing and Chunking for Financial QA with RAG](https://arxiv.org/abs/2604.12047), 2026-04. Read: methods and results.
- **R08** [Sufficient Context: A New Lens on RAG Systems (ICLR 2025)](https://arxiv.org/abs/2411.06037), 2024-11. Read: methods and results.
- **R09** [DeclineCraft: A RAG Abstention Benchmark](https://arxiv.org/abs/2610.28340), 2026-10. Read: methods and results, in two parts.
- **R10** [Granite Embedding R2 Models](https://arxiv.org/abs/2508.21085), 2025-08. Read: methods and results.
- **R11** [A Systematic Investigation of Document Chunking Strategies and Embedding Sensitivity](https://arxiv.org/abs/2603.06976), 2026-03. Read: methods and results.
- **R12** [Gemini API: OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), checked 2027-01. Read: reference page.
- **R13** [Claude docs: embeddings](https://platform.claude.com/docs/en/build-with-claude/embeddings), checked 2027-01. Read: reference page.
- **R14** [OpenRouter: rerank endpoint](https://openrouter.ai/docs/api/api-reference/rerank/create-rerank.md), checked 2027-01. Read: reference page.
- **R15** [OpenAI: create chat completion](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/index.html), checked 2027-01. Read: reference page.
- **R16** [OCR Hinders RAG: Evaluating the Cascading Impact of OCR on RAG (OHRBench, ICCV 2025)](https://arxiv.org/abs/2412.02592), 2024-12. Read: methods and results.
- **R17** [When Good OCR Is Not Enough: Benchmarking OCR Robustness for RAG (ACL 2026 industry track)](https://aclanthology.org/2026.acl-industry.60.pdf), 2026-07. Read: methods and results.
- **R18** [MIRACL: Making a Multilingual Information Retrieval Corpus Across a Continuum of Languages](https://arxiv.org/abs/2210.09984), 2022-10. Read: methods and results.
- **R19** [NeuCLIRBench: evaluation collection for monolingual, cross-language and multilingual retrieval](https://arxiv.org/abs/2511.14758), 2025-11. Read: methods and results.
- **R20** [Lost in the Middle: How Language Models Use Long Contexts (TACL 2024)](https://aclanthology.org/2024.tacl-1.9.pdf), 2024. Read: methods and results.
- **R21** [Do RAG Systems Really Suffer From Positional Bias?](https://arxiv.org/abs/2505.15561), 2025-10. Read: methods and results.
- **R22** [Support Evaluation for the TREC 2024 RAG Track: Comparing Human versus LLM Judges](https://arxiv.org/abs/2504.15205), 2025-04. Read: methods and results.
- **R23** [ARES: An Automated Evaluation Framework for RAG Systems](https://arxiv.org/abs/2311.09476), 2023-11. Read: methods and results.
- **R24** [Drowning in Documents: Consequences of Scaling Reranker Inference (ReNeuIR at SIGIR 2025)](https://arxiv.org/abs/2411.11767), 2024-11. Read: methods and results.
- **R25** [HiChunk: hierarchical chunking with auto-merge retrieval](https://arxiv.org/abs/2509.11552), 2025-09. Read: methods and results.
- **R26** [H-RAG at SemEval-2026 Task 8: Hierarchical Parent-Child Retrieval](https://arxiv.org/abs/2605.00631), 2026-05. Read: methods and results.
- **R27** [The Probabilistic Relevance Framework: BM25 and Beyond (Robertson and Zaragoza)](https://staff.city.ac.uk/~sbrp622/papers/foundations_bm25_review.pdf), 2009. Read: methods and results.
- **R28** [Reciprocal Rank Fusion Outperforms Condorcet and Individual Rank Learning Methods (Cormack, Clarke, Buettcher, SIGIR 2009)](https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf), 2009. Read: methods and results.
