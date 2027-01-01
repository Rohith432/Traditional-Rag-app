# Experiments

| ID | Date | Configuration | Data | Result | Decision |
|---|---|---|---|---|---|
| X1 | 2027-01-01 | Keyword only, 512 and 128 token chunks, k=3 | Dev split, 13 questions | Identical: 28 chunks, recall 1.0, MRR 0.91 | None: sections are shorter than either size |
| S1 | 2027-01-01 | sqlite-vec against FAISS flat | Random vectors | See ARCHITECTURE.md | sqlite-vec |

E1 to E6 in [ARCHITECTURE.md](ARCHITECTURE.md) have not been run. Hybrid search is the default because of published evidence, not our own.
