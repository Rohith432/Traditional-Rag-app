# Evaluation

`eval/questions.json` has 28 questions in 14 categories over 8 made-up documents, each with the passages that answer it. Half are
for tuning (`dev`) and half are held out (`test`).

```bash
python -m eval.run              # retrieval, free without an embedding provider
python -m eval.run --answers    # also generate answers; uses paid models
```

Recall@k, precision@k, hit rate, MRR and nDCG are computed in code. Answers are checked for the expected figures and for a citation to
a passage that supports them. These checks are strict on wording, so read the listed failures by hand.

## First result

Keyword search only, dev split (13 answerable questions), k=3, 1 January 2027: recall 1.0, MRR 0.91, nDCG 0.933.

**This set is too easy to choose between configurations.** Keyword search already finds every passage, so nothing can beat it on recall.
It catches breakage. Choosing chunk sizes, models and rerankers needs real documents and questions.
