# Research and result cache

Before any new search, run `python devkit/orchestrator.py research "<topic>"`. Update an existing entry rather than
adding a second one for the same source.

Computed results use `Cache`. A key is the SHA-256 of the content, the producer's version and its settings, so changing
any of them gives a new key. `max_age` is for web results, which go stale without changing. Damaged entries are
recomputed, and values that look like secrets are never written. The cache lives in `devkit/.state/`, outside git.
