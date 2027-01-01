# Evaluation

`eval/questions.json` has 90 questions in 14 categories: 45 for tuning (`dev`) and 45 held out (`test`), 12 of them unanswerable. They
cover 46 fictional documents, about 28,000 words, in Markdown, HTML, CSV, text, Word and PDF, with Spanish and Hindi passages, near
duplicates, superseded policies and two documents with hidden instructions for an AI.

```bash
python -m eval.run --help
python -m eval.run --strategies recursive parent_child --sizes 256 512     # compare settings, no model needed
python -m eval.run --embedder standin-lsa --modes keyword hybrid           # exercise vector search offline
python -m eval.run --answers                                               # real models; costs money
```

## How it scores
- A passage counts as found once the results together cover all of it. Part of a passage earns nothing.
- `recall_1000_tokens` and similar measure what fits in the same amount of context. Use these to compare chunk sizes.
- Intervals are 95% bootstrap. Differences are paired by question against a named baseline.
- The runner allows at most two configurations on the test split, to discourage tuning on it.
- Answer checks look for expected figures and a citation that supports them. They are strict on wording, so read the failures.

## Intent rules

Run `python -m eval.intents`. An AI wrote and labelled the questions without seeing the rules. No person has checked them.

| Questions | Old rules | New rules |
|---|---|---|
| `intents_final.json`, 150, never used to write the rules | 88 (59%) | **111 (74%)** |
| `intents.json`, 200, used to write the rules | 128 (64%) | 198 (99%) |

Only the first row says how the rules do on new questions. There, 34 of the 39 misses were read as a plain question and searched normally,
and 5 got a wrong special form. It was scored twice: 112 when the rules were written, and 111 after a review made the summary rules stricter. Lists were found in 15 of 25 cases, steps in 16 of 20, summaries in 7 of 12 and comparisons in 9 of 20.

The second look after the search was not part of this score.

## Limits
- Written by an AI and not reviewed by a person. About three quarters of the new text is generated filler.
- 39 answerable questions per split show only large differences.
- A few older questions are vague enough to have other valid answers that are not labelled.
- RAGAS and other model-judged scores are not used. They need a real model, and the research shows only partial agreement with people.
