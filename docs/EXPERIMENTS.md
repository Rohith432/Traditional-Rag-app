# Experiments

Every run is a row in `experiments/registry.jsonl`. Use rows from commit `f4d98a2` on: a review found that earlier
parent-child and fixed scores were wrong, and the tables here are from the corrected reruns. All results below use the dev split: 39 answerable questions, 46 documents.
The held-out test split has not been used. It is kept for the final check with real models.

**No real embedding model, reranker or answer model has been run.** "Stand-in" means `standin-lsa`, simple word statistics that let
vector search run offline. Its results do not predict real models. With 39 questions, intervals are wide: about 0.15 either side.

## E1: chunking, keyword search

Recall within the same amount of text sent to the model. Brackets show the 95% interval of the difference from the default.

| Strategy, 12% overlap | 1,000 tokens | 2,000 tokens | 4,000 tokens |
|---|---|---|---|
| Recursive 512 (default) | 0.727 | 0.773 | 0.799 |
| Recursive 128 | 0.773 [0.00, 0.11] | 0.799 [0.00, 0.08] | 0.833 [0.00, 0.08] |
| Recursive 256 | 0.748 [-0.06, 0.10] | 0.799 [0.00, 0.08] | 0.799 [0.00, 0.00] |
| Recursive 1024 | 0.714 [-0.09, 0.06] | 0.812 [0.00, 0.10] | 0.838 [-0.05, 0.13] |
| Fixed 512 | 0.675 [-0.12, 0.00] | 0.761 [-0.04, 0.00] | 0.850 [0.00, 0.13] |
| Parent-child 128 | 0.773 [0.00, 0.11] | 0.838 [0.00, 0.14] | 0.838 [-0.05, 0.13] |
| Parent-child 512 | 0.752 [0.00, 0.08] | 0.838 [0.00, 0.14] | 0.863 [0.00, 0.14] |

- **Counting chunks is misleading.** By recall in the top 6, fixed chunks look better (0.81 against 0.76), and in the top 3 far better. They hold about twice
  the text each, because recursive chunks stop at section ends. With equal text, the advantage goes.
- **Parent-child is the best candidate to replace the default**, but most intervals touch zero. Test it with real embeddings.
- **Overlap made no clear difference** at 0, 12 or 25%, for sizes from 128 to 1,024.
- **Semantic chunking did not help** with the stand-in: top-6 recall for keyword search was 0.643 at 512 tokens, against 0.758.

## E3: search and fusion, stand-in embedder

| Setting | Top-6 recall |
|---|---|
| Keyword only | 0.758 |
| Hybrid, weighted, 30% vector | 0.701 |
| Hybrid, weighted, 50% vector | 0.662 |
| Hybrid, RRF k=10 | 0.637 |
| Hybrid, RRF k=60 (default) | 0.586 |
| Vector only | 0.444 |

A weak embedder drags hybrid search down, and RRF k=60 protects least against that. This matches the published evidence that k=60 is a
poor fit for two lists. Once a real model is available, compare k=10 and weighted fusion before anything else.

## E6: ablations, stand-in hybrid, top-6 recall 0.586

| Removed | Recall | Reading |
|---|---|---|
| Section and table headings in searched text | 0.586 | No effect here, but at 4,000 tokens recall falls from 0.799 to 0.688. **Keep them** |
| Overlap | 0.650 | Interval includes zero |
| Duplicate removal | 0.586 | No exact duplicates were near the top |
| Vector search | 0.758 | The stand-in hurts |
| Keyword search | 0.444 | Keyword search carries the result |

## Not run: needs real models

E2 (embedding models), E4 (rerankers and candidate counts), E5 (prompts, context order, abstention), and vector or hybrid conclusions.
Defaults stay as they are until then.
