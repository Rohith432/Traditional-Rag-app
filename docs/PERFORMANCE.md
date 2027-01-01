# Performance

Measured on 1 January 2027 on a cloud machine with 2 CPU cores and 7.8 GB of memory, by `python -m bench.run`. Fake models answer instantly,
so **real use adds the provider's time**, usually the largest part. Load came from the same machine, which lowers these figures.

## Adding documents

| Files | Seconds | Server memory after |
|---|---|---|
| 50 text files, 2,000 words each | 2.1 | 111 MB |
| 5 PDFs, 20 pages each | 3.0 | 114 MB |
| 1 text file, 20 MB | 4.6 | 270 MB |

Each file is read in its own process, which adds roughly 65 to 300 ms. Two files are processed at a time.

## Questions

1,024-number vectors, 150 requests per row. The database also holds the files above.

| Chunks searched | At once | Requests a second | Median | 95th percentile |
|---|---|---|---|---|
| 1,000 | 1 | 93.0 | 10 ms | 14 ms |
| 1,000 | 8 | 123.8 | 61 ms | 91 ms |
| 1,000 | 32 | 84.2 | 291 ms | 882 ms |
| 10,000 | 1 | 30.0 | 32 ms | 41 ms |
| 10,000 | 8 | 48.3 | 163 ms | 227 ms |
| 10,000 | 32 | 45.7 | 684 ms | 954 ms |
| 50,000 | 1 | 9.3 | 99 ms | 163 ms |
| 50,000 | 8 | 12.7 | 634 ms | 716 ms |
| 50,000 | 32 | 11.2 | 3016 ms | 3586 ms |

No request failed. The database reached 627 MB and the server 454 MB of memory.

## Reading this
- One user with up to 50,000 chunks gets results in about a tenth of a second, before the model answers.
- Many people searching a large library at once is the limit: 32 at a time over 50,000 chunks wait about 3 seconds. Every search reads all
  of that user's vectors. Beyond this, use more cores or move vectors to Qdrant.

## Problems this testing found, now fixed
- Two PDFs processed together crashed the server.
- A 20 MB file with very long lines took hours to split. It now takes under 5 seconds.
