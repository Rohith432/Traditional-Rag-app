# Review

**Status after fixes, 1 January 2027.** Each fixed item has a test. Everything below is fixed except:
- **H5, partly:** if text recognition finds nothing in a large picture, there is no warning.
- **M1, partly:** the figure check catches many mistakes, not all. Calculated or rounded figures are flagged; a figure taken from the question is not.
- **L7, partly:** Excel fractions, phone formats and scaled numbers keep the raw value.

Found while fixing, still open: automatic clause numbers in Word, pictures inside Office files, Excel text boxes and small PDF pictures are
not read and give no warning.

The rest of this page is the review as written, before the fixes.

**Date:** 1 January 2027. **Code:** branch `finish-brief`, commit `0f6ed56`.
**Scope:** `app/`, `eval/run.py`, `eval/match.py`, `web/app.js`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`.
All 308 tests passed before the review. Every finding below was reproduced. No provider or outside network was used.

To repeat the short checks, run `.venv/bin/python` in the repository and start with:

```python
from app.ingestion.parsers import parse
from app.chunking.chunkers import chunk_blocks
from app.generation.generator import check, generate
from app.retrieval.pipeline import fuse_weighted
from app.config import load_settings
from app.interfaces import *
```

## High

| # | Where | Problem and how to reproduce | Suggested fix |
|---|---|---|---|
| H1 | `app/api/main.py:84-89` | **The upload limit can be bypassed, even without a key.** Run uvicorn with `max_upload_mb=1`. On a raw socket, POST to `/api/documents` with both `Content-Length: 100` and `Transfer-Encoding: chunked`, and send 30 MB in chunks. With a key: 202, and a 31,457,280-byte file is stored. Without a key: all 30 MB is accepted before the 401. Nothing caps the size, so a stranger can fill the disk. | Refuse requests with `Transfer-Encoding`. Count bytes as they arrive and stop at the limit. Check the key before the body is read. |
| H2 | `app/chunking/chunkers.py:155` | **Many short paragraphs stall ingestion.** `units[n + 1:]` copies the rest of the document for each paragraph. `chunk_blocks([Block("ab\n\n" * 100_000 + "x")])` (0.4 MB) takes 16 s, and 0.8 MB takes 109 s. Uploads may be 25 MB. This runs in the server, so `PARSE_TIMEOUT` does not stop it: with a limit of 5 s, the 0.4 MB upload still took 17 s, and the median status request took 0.19 s meanwhile. | Loop over indexes instead of a slice. Add a speed test with many short paragraphs. |
| H3 | `app/ingestion/parsers.py:198-213` | **Word text is lost with no warning.** A tracked insertion (`w:ins`) turned "The penalty is 5,000 euros per day" into "The penalty is". Content controls (`w:sdt`) and tables inside table cells also vanish. | Read the text from the XML, including `w:ins`, `w:sdt` and nested tables. Warn about anything skipped. |
| H4 | `app/ingestion/parsers.py:253-261` | **Excel rows and values are lost with no warning.** With `<dimension ref="A1"/>` in the sheet XML, only cell A1 of a 4-row sheet is read. Formulas without a saved result become empty cells. | Call `sheet.reset_dimensions()` before reading. Warn when a formula has no saved value. |
| H5 | `app/ingestion/parsers.py:144`, `387-394` | **Scanned text is lost with no warning.** A scanned page with a 20-character typed footer skips text recognition: a page image reading "Invoice total 4827 dollars" left only "Scanned with ScanApp on 2026-01-02". In a two-page TIFF, page 2 is never read. | Also run recognition when an image covers much of the page. Read every TIFF frame, or warn. |
| H6 | `app/ingestion/parsers.py:143`, `93` | **Words split at a line end in PDFs are corrupted.** The PDF reader returns `emer\ufffegency`, which the hyphen rule does not match. Draw "Keep the emer-" and "gency exit clear" on two lines: searching "emergency" finds nothing, "exit" works. No warning. | Replace `\ufffe` at a line-end hyphen before cleaning. Test with a real PDF. |
| H7 | `app/generation/generator.py:73`, `108`; `web/app.js:250-255` | **Parent-child citations can name the wrong page.** The model gets the whole parent, but the source is labelled with the matched passage's page. With a parent over pages 1 to 4, a hit on page 1 and the answer on page 4, the source says "page 1" and the passage shown lacks the figure. `check` gives no warning. With a shared parent, citing the wrong passage also passes. | Store the parent's page range and show it. Check figures against the cited passage first, and say when a figure is only in the surrounding text. |
| H8 | `app/ingestion/parsers.py:302-305` | **Web page text is joined, which changes numbers.** `<div>Price 5<p>6 units left</p></div>` becomes "Price 56 units left". `<dt>Pressure</dt><dd>12 bar</dd>` becomes "Pressure12 bar". No warning. | Add a line break before and after every block element, including `dt`, `dd`, `option`, `header`, `footer` and `figcaption`. |

## Medium

| # | Where | Problem and how to reproduce | Suggested fix |
|---|---|---|---|
| M1 | `app/generation/generator.py:108-117` | **The number check misses wrong figures.** No warning for: "8 bar" when the source says 5 (single digits are skipped); "125" for "12,5"; "12 bar" when 12 is only the page number; 2031 when it is only in the file name; an answer of "450." at the start of a line; KP300 for KP110; a figure cited to [1] that is only in [2]. | Check each sentence against its own citations. Leave file name and page out of the evidence. Include single digits and codes. Describe the check as partial in the user guide. |
| M2 | `eval/run.py:177-179`, `198` | **Scores flatter parent-child.** When a parent does not fit the budget, only the small passage is sent, but the whole parent is scored. Counting only text sent, recall at 1,000 tokens falls from 0.812 to 0.774 (size 128) and from 0.791 to 0.752 (size 512). The default scores 0.726. Results at 2,000 and 4,000 did not change. `docs/EXPERIMENTS.md` uses the higher figures. | In `spans`, use the parent only if `h.parent_text` is set, as `check_answers` does. Rerun and correct the table. |
| M3 | `app/chunking/chunkers.py:64-65`, `76` | **Fixed chunks carry the wrong section.** Every chunk in a run gets the first block's section. Two blocks in "Leave" then two in "Pumps": all pump chunks say "Leave", in citations and in searched text. This also handicaps `fixed` in experiments. | Take the section from the chunk's own first unit. |
| M4 | `app/storage/sqlite.py:288` | **Keyword scores reveal other users' words.** Word rarity is counted over everyone's text. Ann's score for "zenith" rose from 1.17 to 1.32 when Bob added an unrelated file, and fell to 0.86 when Bob added one containing "zenith". No text leaks, but a user can test whether a word is in someone else's files. Other users' files also change ranking. | Keep one keyword index per owner, or compute rarity per owner. Hiding the scores alone leaves the ranking effect. |
| M5 | `app/retrieval/pipeline.py:54`, `85-90` | **Repeated passages push out other results.** Duplicates are removed after the 30 candidates are chosen. With 35 files sharing one passage and one different match, search returns 1 result of 2. | Fetch more until there are enough different passages, or remove duplicates in the query. |
| M6 | `app/retrieval/pipeline.py:86` | **Duplicate removal hides different parents.** Two policies share a first paragraph but say 10 and 30 days in the next. In parent-child mode only the 2023 policy is returned, so the conflict is not seen. | Include the parent's text in the duplicate key. |
| M7 | `app/ingestion/parsers.py:163-165`, `182-195` | **Real last lines are removed from PDFs.** Digits are ignored when comparing lines. Five statements ending "Balance due: 1,234.56 euros", with different amounts, lose every balance. The warning only says headers or footers were left out. | Ignore digits only in page-number patterns. Quote the removed line in the warning. |
| M8 | `app/ingestion/parsers.py:230-247`, `130-179`, `284-296`, `353-367` | **Other silent losses.** PowerPoint chart labels and values; filled PDF form fields; HTML table captions ("Limits in PSI, not bar") and `nav` text; the first of two equal JSON keys. JSON numbers also change: `1.10` to `1.1`, `1e400` to `inf`. | Read them or warn. For JSON, use `object_pairs_hook`, and keep numbers as text with `parse_float=str`. |
| M9 | `app/ingestion/parsers.py:271` | **CSV columns can shift.** If the first 4,096 characters have no doubled quotes, later ones are misread: `"he said ""stop, now"" ok",77` becomes two columns. No warning. | Use only the detected delimiter, with `doublequote=True`. |
| M10 | `app/ingestion/parsers.py:93`, `295` | **Hyphens and table cells are altered.** In text files, "well-\nknown" becomes "wellknown" and "re-\nsign" becomes "resign". In HTML tables, `KP<b>110</b>` becomes "KP 110" and `1,<i>500</i>` becomes "1, 500". | Join hyphens only in PDFs. Put no space around inline tags in cells. |
| M11 | `app/config.py:78-122` | **Wrong settings are accepted.** `CANDIDATES=5000` makes vector search fail (the limit is 4,096). `MIN_SIMILARITY=5` or `nan` removes every vector result. `LLM_TEMPERATURE=abc` fails only when a question is asked. `CONTEXT_TOKENS=10` is ignored for the first source. In `RAG_API_KEYS`, `ann: key` with a space always gives 401. | Check ranges and types at start. Strip spaces around keys. |
| M12 | `eval/run.py:220-221` | **Answer checks are generous.** Any text containing "24" is correct, so "240 days, or 2024 days" passes. All 12 unanswerable questions count as `citation_ok`, even with an invented, cited answer. | Match whole numbers. Report `citation_ok` over answerable questions only. |

## Low

| # | Where | Problem and how to reproduce | Suggested fix |
|---|---|---|---|
| L1 | `app/retrieval/pipeline.py:42` | A single weak keyword match gets full marks: `fuse_weighted([(1,.9),(2,.88),(3,.2)], [(9,.001)], .5)` ties item 9 with the best vector match. With weight 1, keyword-only matches stay in the list with score 0. | Limit the score of a one-item list. Drop a list whose weight is 0. |
| L2 | `app/storage/sqlite.py:56`, `app/api/main.py:226` | Half of a Unicode pair (`"\ud800"`) in a JSON file fails the whole file with "Unexpected error". In a question it returns 500. | Replace such characters, and return 422 for questions. |
| L3 | `app/generation/generator.py:125-127` | The reply `NOT_IN_DOCUMENTS [1]` is shown as an answer whose text is "[1]". | Remove citations before comparing. |
| L4 | `app/generation/generator.py:130` | Sentences without a citation are not flagged if any other sentence has one: "Fee is 300 [1]. Smoking is allowed in the lab." gives no warning. | Warn about uncited sentences. |
| L5 | `app/ingestion/parsers.py:341` | A heading with a long run of spaces takes quadratic time: 2,000, 4,000 and 8,000 spaces take 0.02, 0.09 and 0.38 s. The parsing timeout limits it. `## Using C#` also gives the section "Using C". | Strip the line first, and remove closing `#` only after a space. |
| L6 | `app/providers.py:150` | Two `custom` servers with the same model name get the same signature, so changing `EMBEDDING_BASE_URL` mixes vectors that may not match. | Add the base address to the signature for `custom` and `ollama`. |
| L7 | `app/ingestion/parsers.py:257` | Excel formats are dropped: a cell shown as 5% is stored as 0.05. | Apply percent formats, or warn. |

## Documentation that does not match the code

- `docs/SECURITY.md` lists the upload size limit as tested protection. See H1.
- `docs/SECURITY.md` says "Per-user rate limit". Reads are not limited: with a limit of 5, 50 document list requests all returned 200.
- `docs/ARCHITECTURE.md` says switching models never mixes incompatible vectors. See L6.
- `app/ingestion/parsers.py:1` says anything lost is a warning. See H3 to H8 and M8 to M10.
- `docs/USER_GUIDE.md` says scans are read as English only. `OCR_LANGUAGES` can change that.

## Checked and found sound

- **Access between users:** reading, downloading, deleting, re-indexing and filtering by another user's document all failed. 74 searches
  during mixed use by two users returned none of the other's text, parent text included. M4 is the exception.
- **Races:** 8 threads mixed upload, replace, re-index, delete, search and download. There were no server errors, orphaned rows or files,
  or missing files. Chunk, keyword and vector counts matched.
- **Offsets:** every chunk was an exact slice of its document, in that test and for very long lines, text without spaces, Hindi and large tables.
- **Speed:** those inputs, at 0.5 to 1 million characters, were split in under 0.5 s.
- **Prompt tags (read, not attacked):** names are random for each question, and file names and sections cannot contain angle brackets or quotes.
- **Provider errors:** a key repeated in a simulated provider error was hidden.

## Not checked

- Real providers, real models, and how well prompts resist injection.
- The interface in a browser. `web/app.js` was only read.
- Old `.doc` files, a real malware scanner, Docker, macOS and Windows.
- Escape from the parsing process, and its memory limits.
- Stopping the server in the middle of a write, a full disk, and upgrading an older database.
- PDFs with columns, rotation or right-to-left text, and the quality of text recognition.
- Semantic chunking quality, rerankers, and whether the evaluation labels are correct.
- Uncommitted work by others: `docs/PERFORMANCE.md` and edits to three other documents.
