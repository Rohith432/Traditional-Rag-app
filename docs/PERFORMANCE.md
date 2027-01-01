# Performance

Measured on 1 January 2027 on a cloud machine with 2 CPU cores and 7.8 GB of memory, by `python -m bench.run`. Fake models answer instantly,
so **real use adds the provider's time**, usually the largest part. Load came from the same machine, which lowers these figures.

## Adding documents

| Files | Seconds | Server memory after |
|---|---|---|
| 50 text files, 2,000 words each | 2.3 | 111 MB |
| 5 PDFs, 20 pages each | 3.2 | 114 MB |
| 1 text file, 20 MB | 4.5 | 459 MB |

Each file is read in its own process, which adds roughly 65 to 300 ms. Two files are processed at a time.

## Questions

1,024-number vectors, 150 requests per row. The database also holds the files above.

| Chunks searched | At once | Requests a second | Median | 95th percentile |
|---|---|---|---|---|
| 1,000 | 1 | 97.9 | 10 ms | 12 ms |
| 1,000 | 8 | 126.6 | 60 ms | 102 ms |
| 1,000 | 32 | 79.7 | 300 ms | 877 ms |
| 10,000 | 1 | 36.0 | 27 ms | 34 ms |
| 10,000 | 8 | 51.2 | 153 ms | 232 ms |
| 10,000 | 32 | 45.1 | 634 ms | 1102 ms |
| 50,000 | 1 | 10.4 | 91 ms | 137 ms |
| 50,000 | 8 | 11.6 | 665 ms | 892 ms |
| 50,000 | 32 | 10.9 | 3054 ms | 3581 ms |

No request failed. The database reached 627 MB and the server 459 MB of memory at most.

## Reading this
- One user with up to 50,000 chunks gets results in about a tenth of a second, before the model answers.
- Many people searching a large library at once is the limit: 32 at a time over 50,000 chunks wait about 3 seconds. Every search reads all
  of that user's vectors. Beyond this, use more cores or move vectors to Qdrant.

## Problems this testing found, now fixed
- Two PDFs processed together crashed the server.
- A 20 MB file with very long lines took hours to split. It now takes under 5 seconds.
- Many very short paragraphs made splitting slow: 16 seconds for 0.4 MB. It now takes 0.2 seconds.

## Deleting

With about 50,000 passages, deleting a small document takes about 1 second, and a 1,000-passage document about 6. It was faster before, but words of
deleted documents stayed in the file. Other changes wait while a delete runs; searches do not.
